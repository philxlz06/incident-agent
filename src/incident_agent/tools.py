"""Read-only tools the agent can use. Tools never raise: errors come back as
{"error": "..."} so the report can say what it couldn't check."""
import math
import os
import time
import httpx
from agent_runtime.step import step
import psycopg
import json
import struct
from datetime import datetime, timedelta, timezone


PROMETHEUS_URL = os.environ.get("PROMETHEUS_URL", "http://localhost:9090")
MAX_SERIES = 20


def summarize_prometheus(body):
    """Turn Prometheus's raw JSON answer into a small dict Claude can read cheaply."""
    if body["status"] != "success":
        return {"error": body["error"]}

    result = body["data"]["result"]
    series = []
    for item in result[:MAX_SERIES]:                # [:20] = only the first 20
        number = float(item["value"][1])          # which position holds the number?
        value = round(number, 4) if math.isfinite(number) else None
        series.append({"labels": item["metric"], "value": value})

    return {"series": series, "truncated": len(result) > MAX_SERIES}


@step
async def query_metrics(promql):
    """Run one PromQL query against Prometheus (read-only)."""
    try:
        async with httpx.AsyncClient(timeout=5) as client:
            resp = await client.get(f"{PROMETHEUS_URL}/api/v1/query", params={"query": promql})
        return summarize_prometheus(resp.json())
    except httpx.HTTPError as e:
        return {"error": f"prometheus unreachable: {e}"}


SHOP_URL = os.environ.get("SHOP_URL", "http://localhost:8003")
LLM_PROVIDER_URL = os.environ.get("LLM_PROVIDER_URL", "http://localhost:8004")
PROBE_TIMEOUT = 10

# The only things the agent may probe. (method, url, json body)
PROBES = {
    "shop_health": ("GET", f"{SHOP_URL}/health", None),
    "shop_products": ("GET", f"{SHOP_URL}/products", None),
    "shop_support": ("POST", f"{SHOP_URL}/support", {"question": "health probe"}),
    "llm_provider": ("POST", f"{LLM_PROVIDER_URL}/v1/messages",
                     {"model": "probe", "max_tokens": 10,
                      "messages": [{"role": "user", "content": "ping"}]}),
}


async def probe(client, target):
    """Hit one allowlisted endpoint and report what happened. Never raises."""
    if target not in PROBES:
        return {"error": f"unknown probe target: {target}"}

    method, url, body = PROBES[target]
    start = time.perf_counter()
    try:
        resp = await client.request(method, url, json=body)
    except httpx.TimeoutException:
        return {"target": target, "ok": False, "error": "timed out"}
    except httpx.HTTPError as e:
        return {"target": target, "ok": False, "error": f"unreachable: {e}"}

    return {
        "target": target,
        "ok": 200 <= resp.status_code < 300,          # 2xx means success
        "status": resp.status_code,
        "seconds": round(time.perf_counter() - start, 3),
    }


@step
async def run_probe(target):
    """Probe one allowlisted target (read-only proof of what's broken right now)."""
    async with httpx.AsyncClient(timeout=PROBE_TIMEOUT) as client:
        return await probe(client, target)


SHOP_DB_READER_DSN = os.environ.get(
    "SHOP_DB_READER_DSN", "postgresql://agent_reader:agent_reader@localhost:5434/shop"
)

ACTIVITY_SQL = """
SELECT state,
       EXTRACT(EPOCH FROM now() - query_start)::float AS seconds,
       wait_event_type,
       left(query, 200)
FROM pg_stat_activity
WHERE datname = 'shop' AND pid <> pg_backend_pid()
"""


async def read_db_activity():
    """Connect as the read-only user and summarize what shop-db is doing. Never raises."""
    try:
        async with await psycopg.AsyncConnection.connect(SHOP_DB_READER_DSN, connect_timeout=3) as conn:
            cur = await conn.execute(ACTIVITY_SQL)
            rows = await cur.fetchall()
            cur = await conn.execute("SHOW max_connections")
            max_connections = int((await cur.fetchone())[0])
        return summarize_activity(rows, max_connections)
    except psycopg.Error as e:
        return {"reachable": False, "error": str(e)[:300]}


@step
async def db_activity():
    """Read-only look at shop-db: reachable? connections? slow or stuck queries?"""
    return await read_db_activity()


def summarize_activity(rows, max_connections):
    """Count connections by state and list the slowest active queries (top 5)."""
    by_state = {}
    for state, seconds, waiting_on, query in rows:
        by_state[state] = by_state.get(state, 0) + 1

    long_running = [
        {"seconds": round(seconds, 1), "waiting_on": waiting_on, "query": query}
        for state, seconds, waiting_on, query in rows
        if state == "active" and seconds is not None and seconds > 1
    ]
    long_running.sort(key=lambda q: q["seconds"], reverse=True)

    return {
        "reachable": True,
        "total_connections": len(rows),
        "max_connections": max_connections,
        "by_state": by_state,
        "long_running": long_running[:5],
    }

DOCKER_PROXY_URL = os.environ.get("DOCKER_PROXY_URL", "http://localhost:2375")
COMPOSE_PROJECT = os.environ.get("COMPOSE_PROJECT", "incident-agent")
# The only containers the agent may look at. NOT fake-llm: it stands in for an external
# provider (like Anthropic's API) whose servers a real on-call engineer can't see. The agent
# judges it from outside: shop-api's logs and metrics, and the llm_provider probe.
SERVICES = {"shop-api", "shop-db"}
MAX_LOG_LINES = 30


async def find_container(client, service):
    """Return the container id for a compose service in this project, or None."""
    filters = json.dumps({"label": [
        f"com.docker.compose.service={service}",
        f"com.docker.compose.project={COMPOSE_PROJECT}",
    ]})
    resp = await client.get(f"{DOCKER_PROXY_URL}/containers/json",
                            params={"all": "true", "filters": filters})
    resp.raise_for_status()
    found = resp.json()
    return found[0]["Id"] if found else None


def summarize_container(info):
    """Keep the few fields that matter for an incident."""
    state = info["State"]
    return {
        "status": state["Status"],                    # running / exited / restarting
        "running": state["Running"],
        "restart_count": info.get("RestartCount", 0),
        "exit_code": state.get("ExitCode"),
        "oom_killed": state.get("OOMKilled", False),  # out of memory (M6)
        "started_at": state.get("StartedAt"),
        "finished_at": state.get("FinishedAt"),
        "health": (state.get("Health") or {}).get("Status"),
    }


async def inspect(client, service):
    """Read-only status of one allowlisted container. Never raises."""
    if service not in SERVICES:
        return {"error": f"unknown service: {service}"}
    try:
        cid = await find_container(client, service)
        if cid is None:
            return {"service": service, "error": "no container found"}
        resp = await client.get(f"{DOCKER_PROXY_URL}/containers/{cid}/json")
        resp.raise_for_status()
        return {"service": service, **summarize_container(resp.json())}
    except httpx.HTTPError as e:
        return {"service": service, "error": f"docker proxy unreachable: {e}"}


def demux_docker_logs(raw):
    """Docker sends logs in frames: 8-byte header (stream, 0, 0, 0, 4-byte size) + text. Strip the headers."""
    out, i = [], 0
    while i + 8 <= len(raw):
        size = struct.unpack(">I", raw[i + 4:i + 8])[0]
        out.append(raw[i + 8:i + 8 + size])
        i += 8 + size
    return b"".join(out).decode("utf-8", errors="replace")


def filter_log_lines(text, pattern=None, max_lines=MAX_LOG_LINES):
    """Keep matching lines (case-insensitive), most recent last, each cut to 300 chars."""
    lines = [line for line in text.splitlines() if line.strip()]
    if pattern:
        lines = [line for line in lines if pattern.lower() in line.lower()]
    return [line[:300] for line in lines[-max_lines:]]


async def logs(client, service, pattern=None):
    """Recent log lines from one allowlisted container, optionally filtered. Never raises."""
    if service not in SERVICES:
        return {"error": f"unknown service: {service}"}
    try:
        cid = await find_container(client, service)
        if cid is None:
            return {"service": service, "error": "no container found"}
        resp = await client.get(f"{DOCKER_PROXY_URL}/containers/{cid}/logs",
                                params={"stdout": "1", "stderr": "1", "tail": "300", "timestamps": "1"})
        resp.raise_for_status()
        return {"service": service, "pattern": pattern,
                "lines": filter_log_lines(demux_docker_logs(resp.content), pattern)}
    except httpx.HTTPError as e:
        return {"service": service, "error": f"docker proxy unreachable: {e}"}


@step
async def inspect_container(service):
    async with httpx.AsyncClient(timeout=5) as client:
        return await inspect(client, service)


@step
async def search_logs(service, pattern=None):
    async with httpx.AsyncClient(timeout=5) as client:
        return await logs(client, service, pattern)


DEPLOY_HISTORY = os.environ.get("DEPLOY_HISTORY", "deploys/history.jsonl")
MAX_DEPLOYS = 10


def recent_deploys(lines, now, minutes):
    """From JSONL deploy records, keep those within the last `minutes`, newest first."""
    cutoff = now - timedelta(minutes=minutes)
    found = []
    for line in lines:
        if not line.strip():
            continue
        try:
            record = json.loads(line)
            at = datetime.fromisoformat(record["at"])
        except (ValueError, KeyError):
            continue                       # skip broken lines instead of crashing
        if at >= cutoff:
            # minutes_ago: LLMs are bad at timestamp math, so hand Claude the number directly
            found.append({**record, "minutes_ago": round((now - at).total_seconds() / 60, 1)})
    found.sort(key=lambda r: r["at"], reverse=True)
    return found[:MAX_DEPLOYS]


def read_recent_deploys(minutes=60):
    """Read the deploy history file (read-only). Never raises."""
    try:
        with open(DEPLOY_HISTORY) as f:
            lines = f.readlines()
    except FileNotFoundError:
        return {"window_minutes": minutes, "deploys": []}     # no deploys yet, which is a valid answer
    except OSError as e:
        return {"error": f"couldn't read deploy history: {e}"}
    return {"window_minutes": minutes,
            "deploys": recent_deploys(lines, datetime.now(timezone.utc), minutes)}


@step
async def get_recent_deploys(minutes=60):
    """Deploys in the last N minutes (max 24h), newest first."""
    return read_recent_deploys(min(int(minutes), 24 * 60))