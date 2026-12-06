import pytest
from incident_agent.webhook import handle_alerts

FIRING = {
    "status": "firing",
    "labels": {"alertname": "HighErrorRate", "service": "shop-api"},
    "fingerprint": "abc123",
    "startsAt": "2026-12-05T18:00:00Z",
}

@pytest.mark.asyncio
async def test_same_alert_twice_gives_one_run(conn):
    first = await handle_alerts(conn, {"alerts": [FIRING]})
    second = await handle_alerts(conn, {"alerts": [FIRING]})
    assert first == second                     # same run id back?
    cur = await conn.execute("SELECT count(*) FROM runs")
    assert (await cur.fetchone())[0] == 1 # how many runs should exist?

@pytest.mark.asyncio
async def test_resolved_alert_starts_nothing(conn):
    resolved = {**FIRING, "status": "resolved"}
    assert await handle_alerts(conn, {"alerts": [resolved]}) == []