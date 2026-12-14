import httpx
import pytest

from agent_runtime.approval import decide
from agent_runtime.workflow import run_workflow, start_run
from incident_agent import actions, llm
import incident_agent.report as reporting
import incident_agent.workflows  # noqa: F401  (registers investigate_incident)
from fake_claude import FakeClaude, text

ALERTS = [{"alertname": "HighErrorRate", "service": "shop-api", "fingerprint": "fp1"}]


# ---- plan_action: plain-code menu ----

def report(suspect, confidence):
    return {"suspect": suspect, "confidence": confidence}

def test_high_confidence_db_gets_a_restart():
    action, _ = actions.plan_action(report("shop-db", "high"))
    assert action == {"type": "restart", "service": "shop-db"}

def test_no_action_unless_high_confidence():
    action, why = actions.plan_action(report("shop-db", "medium"))
    assert action is None and "medium" in why

def test_never_restart_the_external_llm():
    action, why = actions.plan_action(report("llm", "high"))
    assert action is None and "external" in why


# ---- restart(): the HTTP call, with a fake Docker ----

def fake_docker(restart_status=204):
    def handler(req):
        if req.url.path == "/containers/json":
            return httpx.Response(200, json=[{"Id": "abc123"}])
        if req.method == "POST" and req.url.path == "/containers/abc123/restart":
            return httpx.Response(restart_status)
        return httpx.Response(404)
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))

@pytest.mark.asyncio
async def test_restart_ok():
    async with fake_docker() as client:
        assert (await actions.restart(client, "shop-db"))["ok"] is True

@pytest.mark.asyncio
async def test_restart_refuses_unlisted_service():
    async with fake_docker() as client:
        result = await actions.restart(client, "runtime-db")
    assert result["ok"] is False and "not allowed" in result["error"]

@pytest.mark.asyncio
async def test_restart_failure_is_returned_not_raised():
    async with fake_docker(restart_status=500) as client:
        assert (await actions.restart(client, "shop-db"))["ok"] is False


# ---- the full flow: park → approve → resume → restart → verify ----

@pytest.mark.asyncio
async def test_parks_for_approval_then_fixes_after_yes(conn, monkeypatch):
    state = {"restarted": False}

    async def fake_confirm(suspect):            # broken until restarted
        return (not state["restarted"]), "fake check"

    async def fake_restart(client, service):
        state["restarted"] = True
        return {"service": service, "ok": True}

    fake = FakeClaude([[text("ROOT CAUSE: shop-db is down")]])
    monkeypatch.setattr(llm, "_client", fake)
    monkeypatch.setattr(reporting, "confirm", fake_confirm)
    monkeypatch.setattr(actions, "restart", fake_restart)
    monkeypatch.setattr(actions, "SETTLE_SECONDS", 0)

    run_id = await start_run(conn, "investigate_incident", {"alerts": ALERTS})
    assert await run_workflow(conn, run_id) is None          # parked
    assert state["restarted"] is False                        # nothing touched before approval

    cur = await conn.execute("SELECT seq FROM approvals WHERE run_id = %s", (run_id,))
    (seq,) = await cur.fetchone()
    assert await decide(conn, run_id, seq, approved=True)

    out = await run_workflow(conn, run_id)                    # resume
    assert out["remediation"]["approved"] is True
    assert out["remediation"]["resolved"] is True
    assert len(fake.calls) == 1                               # Claude NOT called again on resume


@pytest.mark.asyncio
async def test_rejected_means_no_restart(conn, monkeypatch):
    state = {"restarted": False}

    async def fake_confirm(suspect):
        return True, "fake check"

    async def fake_restart(client, service):
        state["restarted"] = True
        return {"service": service, "ok": True}

    monkeypatch.setattr(llm, "_client", FakeClaude([[text("ROOT CAUSE: shop-db is down")]]))
    monkeypatch.setattr(reporting, "confirm", fake_confirm)
    monkeypatch.setattr(actions, "restart", fake_restart)

    run_id = await start_run(conn, "investigate_incident", {"alerts": ALERTS})
    await run_workflow(conn, run_id)
    cur = await conn.execute("SELECT seq FROM approvals WHERE run_id = %s", (run_id,))
    (seq,) = await cur.fetchone()
    await decide(conn, run_id, seq, approved=False)

    out = await run_workflow(conn, run_id)
    assert out["remediation"]["approved"] is False
    assert state["restarted"] is False