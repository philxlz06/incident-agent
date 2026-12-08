"""Read-only tools the agent can use. Tools never raise: errors come back as
{"error": "..."} so the report can say what it couldn't check."""
import math
import os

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