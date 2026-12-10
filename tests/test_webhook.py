import pytest
from incident_agent.webhook import handle_alerts

def alert(name, starts, status="firing"):
    return {
        "status": status,
        "labels": {"alertname": name, "service": "shop-api"},
        "fingerprint": f"fp-{name}",
        "startsAt": starts,
    }

T0 = "2026-12-05T18:00:00Z"
T1 = "2026-12-05T18:00:20Z"
LATER = "2026-12-06T09:00:00Z"

def payload(*alerts, status="firing"):
    return {"status": status, "groupKey": "{}:{}", "alerts": list(alerts)}

async def run_count(conn):
    cur = await conn.execute("SELECT count(*) FROM runs")
    return (await cur.fetchone())[0]


@pytest.mark.asyncio
async def test_three_alerts_one_run(conn):
    ids = await handle_alerts(conn, payload(alert("ShopDown", T0), alert("HighErrorRate", T1), alert("HighLatency", T1)))
    assert len(ids) == 1
    assert await run_count(conn) == 1

@pytest.mark.asyncio
async def test_group_update_reuses_run(conn):
    first = await handle_alerts(conn, payload(alert("ShopDown", T0)))
    second = await handle_alerts(conn, payload(alert("ShopDown", T0), alert("HighErrorRate", T1)))  # new alert joined
    assert first == second
    assert await run_count(conn) == 1

@pytest.mark.asyncio
async def test_resolved_starts_nothing(conn):
    assert await handle_alerts(conn, payload(alert("ShopDown", T0, "resolved"), status="resolved")) == []

@pytest.mark.asyncio
async def test_new_outage_later_gets_new_run(conn):
    first = await handle_alerts(conn, payload(alert("ShopDown", T0)))
    second = await handle_alerts(conn, payload(alert("ShopDown", LATER)))
    assert first != second
    assert await run_count(conn) == 2