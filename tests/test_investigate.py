import pytest

from agent_runtime.workflow import run_workflow, start_run
from incident_agent import llm
import incident_agent.workflows  # noqa: F401  (registers investigate_incident)
from fake_claude import FakeClaude, text

SAMPLE_ALERTS = [{"alertname": "HighErrorRate", "service": "shop-api", "fingerprint": "abc123"}]


@pytest.mark.asyncio
async def test_investigation_completes_with_a_snapshot(conn, monkeypatch):
    monkeypatch.setattr(llm, "_client", FakeClaude([[text("ROOT CAUSE: test")]]))
    run_id = await start_run(conn, "investigate_incident", {"alerts": SAMPLE_ALERTS})

    output = await run_workflow(conn, run_id)

    assert output["alerts"] == ["HighErrorRate"]
    assert "snapshot" in output and "investigation" in output

    cur = await conn.execute("SELECT status FROM runs WHERE id = %s", (run_id,))
    assert (await cur.fetchone())[0] == "completed"

    cur = await conn.execute("SELECT name FROM steps WHERE run_id = %s ORDER BY seq", (run_id,))
    names = [row[0] for row in await cur.fetchall()]
    assert names[:4] == ["run_probe"] * 4      # snapshot runs probes first
    assert names[-1] == "ask_claude"           # then Claude