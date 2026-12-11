"""Health snapshot: a fixed, no-AI first look at the system before Claude starts."""
from incident_agent.tools import PROBES, SERVICES, inspect_container, query_metrics, run_probe

# Same math as the alert rules in monitoring/alerts.yml, minus the "> threshold" part,
# so we get the actual number instead of true/false.
KEY_METRICS = {
    "shop_up": 'up{job="shop-api"}',
    "error_rate": 'sum(rate(shop_http_requests_total{status=~"5..", path!="/metrics"}[1m]))'
                  ' / sum(rate(shop_http_requests_total{path!="/metrics"}[1m]))',
    "p95_latency_s": 'histogram_quantile(0.95, sum by (le) ('
                     'rate(shop_http_request_duration_seconds_bucket{path!="/metrics"}[1m])))',
    "llm_429_rate": 'sum(rate(shop_llm_calls_total{outcome="rate_limited"}[1m]))',
}

CONTAINER_FIELDS = ("status", "running", "restart_count", "health", "error")


def metric_value(result):
    """query_metrics result -> one number, None (no data), or the {"error"} dict."""
    if "error" in result:
        return result
    series = result.get("series") or []
    return series[0]["value"] if series else None


def find_unhealthy(probes, metrics, containers):
    """Pure logic: list what looks broken. Kept separate so it's easy to test."""
    bad = [f"probe:{name}" for name, r in probes.items() if not r.get("ok")]
    bad += [f"container:{svc}" for svc, c in containers.items() if not c.get("running")]
    if metrics.get("shop_up") == 0:
        bad.append("metric:shop_up")
    return bad


async def health_snapshot():
    """Plain function, NOT a @step. Each tool call inside is its own journaled step.
    Called one after another (no asyncio.gather) so replay order is always the same."""
    probes = {name: await run_probe(name) for name in PROBES}
    metrics = {name: metric_value(await query_metrics(q)) for name, q in KEY_METRICS.items()}
    containers = {}
    for svc in sorted(SERVICES):          # SERVICES is a set; sort it so the order never changes
        info = await inspect_container(svc)
        containers[svc] = {k: info[k] for k in CONTAINER_FIELDS if k in info}

    return {
        "probes": probes,
        "metrics": metrics,
        "containers": containers,
        "unhealthy": find_unhealthy(probes, metrics, containers),
    }