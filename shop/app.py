import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from psycopg_pool import AsyncConnectionPool
from pydantic import BaseModel, Field

import asyncio
import httpx

DATABASE_URL = os.environ.get("DATABASE_URL", "postgresql://shop:shop@localhost:5434/shop")
pool = AsyncConnectionPool(DATABASE_URL, open=False)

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

class SupportIn(BaseModel):
    question: str = Field(min_length=1, max_length=1000)

async def ask_llm(question):
    """Ask the LLM provider. Retries 429/5xx with backoff; gives up cleanly otherwise."""
    payload = {"model": "fake-claude", "max_tokens": 300,
               "messages": [{"role": "user", "content": question}]}
    async with httpx.AsyncClient(timeout=LLM_TIMEOUT) as client:
        for attempt in range(MAX_RETRIES + 1):
            try:
                resp = await client.post(f"{LLM_URL}/v1/messages", json=payload)
            except httpx.TimeoutException:
                raise HTTPException(status_code=504, detail="AI provider timed out")

            if resp.status_code == 200:
                try:
                    return resp.json()["content"][0]["text"]
                except (KeyError, IndexError, TypeError, ValueError):
                    raise HTTPException(status_code=502, detail="AI provider sent a malformed response")

            if resp.status_code == 429 or resp.status_code >= 500:      # "server broke" family
                if attempt == MAX_RETRIES:
                    raise HTTPException(status_code=503, detail="AI provider unavailable, try again later")
                retry_after = float(resp.headers.get("retry-after", 0))          # the header fake-llm sends
                await asyncio.sleep(max(retry_after, BACKOFF_BASE * 2 ** attempt))   # wait doubles each try
                continue

            raise HTTPException(status_code=502, detail=f"AI provider returned {resp.status_code}")

@app.post("/support")
async def support(body: SupportIn):
    return {"answer": await ask_llm(body.question)}