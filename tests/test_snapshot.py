from incident_agent.snapshot import find_unhealthy, metric_value

HEALTHY_PROBES = {"shop_health": {"ok": True}, "llm_provider": {"ok": True}}
HEALTHY_CONTAINERS = {"shop-api": {"running": True}, "shop-db": {"running": True}}


def test_all_healthy_means_nothing_unhealthy():
    assert find_unhealthy(HEALTHY_PROBES, {"shop_up": 1.0}, HEALTHY_CONTAINERS) == []

def test_db_down_shows_up():
    probes = {**HEALTHY_PROBES, "shop_health": {"ok": False, "status": 500}}
    containers = {**HEALTHY_CONTAINERS, "shop-db": {"running": False, "status": "exited"}}
    bad = find_unhealthy(probes, {"shop_up": 1.0}, containers)
    assert "probe:shop_health" in bad
    assert "container:shop-db" in bad

def test_tool_error_counts_as_unhealthy_not_a_crash():
    probes = {**HEALTHY_PROBES, "llm_provider": {"error": "timed out"}}
    containers = {**HEALTHY_CONTAINERS, "shop-api": {"error": "docker proxy unreachable"}}
    bad = find_unhealthy(probes, {"shop_up": {"error": "prometheus unreachable"}}, containers)
    assert bad == ["probe:llm_provider", "container:shop-api"]

def test_metric_value_picks_number_none_or_error():
    assert metric_value({"series": [{"labels": {}, "value": 0.12}]}) == 0.12
    assert metric_value({"series": []}) is None
    assert metric_value({"error": "bad query"}) == {"error": "bad query"}