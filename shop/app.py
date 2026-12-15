import os
from contextlib import asynccontextmanager
import logging
import os
from fastapi import FastAPI, HTTPException
from psycopg_pool import AsyncConnectionPool
from pydantic import BaseModel, Field
import time
from fastapi import Request, Response
from fastapi.responses import JSONResponse
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest
import asyncio
import httpx

DATABASE_URL = os.environ.get("DATABASE_URL", "postgresql://shop:shop@localhost:5434/shop")
pool = AsyncConnectionPool(DATABASE_URL, open=False, timeout=3)
RESPECT_RETRY_AFTER = os.environ.get("LLM_RESPECT_RETRY_AFTER", "true").lower() == "true"
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("shop")

def load_config_file(path=os.environ.get("CONFIG_FILE", "/config/config.env")):
    """Read KEY=VALUE lines into the environment at startup.
    The file is mounted (not env_file), so a plain restart picks up a changed config."""
    try:
        with open(path) as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    key, value = line.split("=", 1)
                    os.environ[key.strip()] = value.strip()
    except FileNotFoundError:
        pass


load_config_file()
@asynccontextmanager
async def lifespan(app):
    await pool.open()
    yield
    await pool.close()

app = FastAPI(lifespan=lifespan)

class OrderIn(BaseModel):
    product_id: int
    quantity: int = Field(gt=0)          # same rule as your CHECK in schema.sql

@app.get("/health")
async def health():
    async with pool.connection() as conn:
        await conn.execute("SELECT 1")
    return {"status": "ok"}

@app.get("/products")
async def list_products():
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT id, name, price_cents, stock FROM products ORDER BY id")
        rows = await cur.fetchall()
    return [{"id": r[0], "name": r[1], "price_cents": r[2], "stock": r[3]} for r in rows]

@app.post("/orders", status_code=201)
async def create_order(order: OrderIn):
    async with pool.connection() as conn:
        async with conn.transaction():
            cur = await conn.execute(
                "UPDATE products SET stock = stock - %s "
                "WHERE id = %s AND stock>=%s RETURNING price_cents",       # only if there's enough stock
                (order.quantity, order.product_id, order.quantity),
            )
            row = await cur.fetchone()
            if row is None:
                raise HTTPException(status_code=409, detail="unknown product or not enough stock")
            cur = await conn.execute(
                "INSERT INTO orders (product_id, quantity) VALUES (%s, %s) RETURNING id",
                (order.product_id, order.quantity),
            )
            order_id = (await cur.fetchone())[0]
    return {"order_id": order_id, "total_cents": row[0] * order.quantity}


LLM_URL = os.environ.get("LLM_URL", "http://localhost:8004")
LLM_TIMEOUT = float(os.environ.get("LLM_TIMEOUT", "5"))
MAX_RETRIES = int(os.environ.get("LLM_MAX_RETRIES", "3"))
BACKOFF_BASE = float(os.environ.get("LLM_BACKOFF_BASE", "0.5"))


REQUESTS = Counter("shop_http_requests_total", "HTTP requests", ["method", "path", "status"])
LATENCY = Histogram("shop_http_request_duration_seconds", "HTTP request duration", ["method", "path"])
LLM_CALLS = Counter("shop_llm_calls_total", "Calls to the LLM provider, one per attempt", ["outcome"])
LLM_LATENCY = Histogram("shop_llm_call_duration_seconds", "LLM call duration, one per attempt")


class SupportIn(BaseModel):
    question: str = Field(min_length=1, max_length=1000)


async def ask_llm(question):
    """Ask the LLM provider. Retries 429/5xx with backoff; gives up cleanly otherwise.
    Every failure logs one line with its cause, so whoever reads the logs sees WHY."""
    payload = {"model": "fake-claude", "max_tokens": 300,
               "messages": [{"role": "user", "content": question}]}
    async with httpx.AsyncClient(timeout=LLM_TIMEOUT) as client:
        for attempt in range(MAX_RETRIES + 1):
            try:
                t = time.perf_counter()
                resp = await client.post(f"{LLM_URL}/v1/messages", json=payload)
                LLM_LATENCY.observe(time.perf_counter() - t)
            except httpx.TimeoutException:
                LLM_CALLS.labels(outcome="timeout").inc()
                log.error("LLM call timed out after %ss", LLM_TIMEOUT)
                raise HTTPException(status_code=504, detail="AI provider timed out")

            if resp.status_code == 200:
                try:
                    answer = resp.json()["content"][0]["text"]
                except (KeyError, IndexError, TypeError, ValueError):
                    LLM_CALLS.labels(outcome="malformed").inc()
                    log.error("LLM sent a malformed response")
                    raise HTTPException(status_code=502, detail="AI provider sent a malformed response")
                LLM_CALLS.labels(outcome="ok").inc()
                return answer

            if resp.status_code == 429 or resp.status_code >= 500:
                LLM_CALLS.labels(outcome="rate_limited" if resp.status_code == 429 else "server_error").inc()
                log.warning("LLM returned %d (attempt %d/%d)", resp.status_code, attempt + 1, MAX_RETRIES + 1)
                if attempt == MAX_RETRIES:
                    log.error("LLM unavailable after %d attempts, last status %d", MAX_RETRIES + 1, resp.status_code)
                    raise HTTPException(status_code=503, detail="AI provider unavailable, try again later")
                retry_after = float(resp.headers.get("retry-after", 0)) if RESPECT_RETRY_AFTER else 0
                await asyncio.sleep(max(retry_after, BACKOFF_BASE * 2 ** attempt))
                continue

            LLM_CALLS.labels(outcome="unexpected").inc()
            log.error("LLM returned unexpected status %d", resp.status_code)
            raise HTTPException(status_code=502, detail=f"AI provider returned {resp.status_code}") 
@app.post("/support")
async def support(body: SupportIn):
    return {"answer": await ask_llm(body.question)}


@app.middleware("http")
async def track_requests(request: Request, call_next):
    """Runs around EVERY request: start a timer, let the endpoint run, record the result.
    Anything the endpoint didn't handle (e.g. DB down) becomes ONE log line with its cause,
    instead of a long traceback."""
    start = time.perf_counter()
    status = 500                                   # if the endpoint crashes, count it as a 500
    try:
        response = await call_next(request)
        status = response.status_code
        return response
    except Exception as e:
        log.error("%s %s failed: %s: %s", request.method, request.url.path, type(e).__name__, e)
        return JSONResponse({"detail": "internal error"}, status_code=500)
    finally:
        route = request.scope.get("route")
        path = route.path if route else "unmatched"
        REQUESTS.labels(request.method, path, str(status)).inc()
        LATENCY.labels(request.method, path).observe(time.perf_counter() - start)

        
@app.get("/metrics")
async def metrics():
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)