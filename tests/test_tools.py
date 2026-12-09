from incident_agent.tools import summarize_prometheus, probe
import httpx
import pytest
from incident_agent.tools import summarize_activity


def ok(result):
    return {"status": "success", "data": {"resultType": "vector", "result": result}}


def test_success_is_compacted():
    body = ok([{"metric": {"outcome": "rate_limited"}, "value": [1733600000.0, "0.66666"]}])
    assert summarize_prometheus(body) == {
        "series": [{"labels": {"outcome": "rate_limited"}, "value": 0.6667}],
        "truncated": False,
    }


def test_error_is_returned_not_raised():
    body = {"status": "error", "errorType": "bad_data", "error": "parse error"}
    assert summarize_prometheus(body) == {"error": "parse error"}


def test_nan_becomes_none():
    body = ok([{"metric": {}, "value": [0, "NaN"]}])
    assert summarize_prometheus(body)["series"][0]["value"] is None


def test_too_many_series_are_truncated():
    body = ok([{"metric": {"i": str(i)}, "value": [0, "1"]} for i in range(25)])
    out = summarize_prometheus(body)
    assert len(out["series"]) == 20
    assert out["truncated"] is True


def fake_client(handler):
    """An httpx client that never touches the network: handler decides every response."""
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


@pytest.mark.asyncio
async def test_healthy_probe():
    async with fake_client(lambda req: httpx.Response(200)) as c:
        out = await probe(c, "shop_health")
    assert out["target"] == "shop_health"
    assert out["ok"] is True
    assert out["status"] == 200


@pytest.mark.asyncio
async def test_failing_probe():
    async with fake_client(lambda req: httpx.Response(500)) as c:
        out = await probe(c, "shop_products")
    assert out["ok"] is False
    assert out["status"] == 500


@pytest.mark.asyncio
async def test_unreachable_is_returned_not_raised():
    def handler(req):
        raise httpx.ConnectError("connection refused")
    async with fake_client(handler) as c:
        out = await probe(c, "shop_health")
    assert out["ok"] is False
    assert "unreachable" in out["error"]


@pytest.mark.asyncio
async def test_unknown_target_is_refused():
    async with fake_client(lambda req: httpx.Response(200)) as c:
        out = await probe(c, "fake_llm_admin")
    assert "error" in out


def test_counts_connections_by_state():
    rows = [("active", 0.1, None, "SELECT 1"), ("idle", None, "Client", ""), ("idle", None, "Client", "")]
    out = summarize_activity(rows, 100)
    assert out["by_state"] == {"active": 1, "idle": 2}
    assert out["total_connections"] == 3
    assert out["max_connections"] == 100


def test_long_running_queries_sorted_slowest_first():
    rows = [
        ("active", 2.0, None, "q2"),
        ("active", 9.5, "Lock", "q9"),
        ("active", 0.2, None, "fast"),
        ("idle", 50.0, None, "old idle"),
    ]
    out = summarize_activity(rows, 100)
    assert [q["query"] for q in out["long_running"]] == ["q9", "q2"]
    assert out["long_running"][0]["waiting_on"] == "Lock"


def test_at_most_five_long_running():
    rows = [("active", float(i + 2), None, f"q{i}") for i in range(8)]
    assert len(summarize_activity(rows, 100)["long_running"]) == 5