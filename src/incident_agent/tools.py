"""Read-only tools the agent can use. Tools never raise: errors come back as
{"error": "..."} so the report can say what it couldn't check."""
import math
import os
import time
import httpx
from agent_runtime.step import step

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