import pytest

from agent_runtime.workflow import run_workflow, start_run
import incident_agent.workflows  # noqa: F401  (registers investigate_incident)

SAMPLE_ALERTS = [{"alertname": "HighErrorRate", "service": "shop-api", "fingerprint": "abc123"}]


@pytest.mark.asyncio
async def test_investigation_completes_with_a_report(conn):
    run_id = await start_run(conn, "investigate_incident", {"alerts": SAMPLE_ALERTS})

    output = await run_workflow(conn, run_id)

    assert output["alerts"] == ["HighErrorRate"]
    assert "summary" in output

    cur = await conn.execute("SELECT status FROM runs WHERE id = %s", (run_id,))
    (status,) = await cur.fetchone()
    assert status == "completed"

    cur = await conn.execute("SELECT name FROM steps WHERE run_id = %s", (run_id,))
    names = [row[0] for row in await cur.fetchall()]
    assert names[:4] == ["run_probe"] * 4      # snapshot runs probes first
    assert "check_service" not in names