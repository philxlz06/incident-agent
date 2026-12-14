import pytest

from agent_runtime.workflow import run_workflow, start_run
from incident_agent import agent, llm
import incident_agent.workflows  # noqa: F401  (registers investigate_incident)
from fake_claude import FakeClaude, text, tool
import incident_agent.report as reporting

ALERTS = [{"alertname": "HighErrorRate", "service": "shop-api", "fingerprint": "fp1"}]


async def run(conn, monkeypatch, replies):
    fake = FakeClaude(replies)
    monkeypatch.setattr(llm, "_client", fake)
    
    async def not_confirmed(suspect):          # don't touch real infra in unit tests
            return False, "test: not checked"
    monkeypatch.setattr(reporting, "confirm", not_confirmed)

    run_id = await start_run(conn, "investigate_incident", {"alerts": ALERTS})
    return await run_workflow(conn, run_id), fake, run_id


@pytest.mark.asyncio
async def test_tool_then_answer(conn, monkeypatch):
    out, fake, _ = await run(conn, monkeypatch, [
        [tool("get_recent_deploys", {"minutes": 30})],
        [text("ROOT CAUSE: shop-db is down\nEVIDENCE: container exited")],
    ])
    inv = out["investigation"]
    assert inv["stopped_by"] == "answer"
    assert inv["tool_calls"] == [{"tool": "get_recent_deploys", "input": {"minutes": 30}}]
    assert out["summary"] == "ROOT CAUSE: shop-db is down"
    # 2nd Claude call must include the tool result Claude asked for
    assert fake.calls[1]["messages"][-1]["content"][0]["type"] == "tool_result"


@pytest.mark.asyncio
async def test_unknown_tool_and_bad_args_dont_crash(conn, monkeypatch):
    out, _, _ = await run(conn, monkeypatch, [
        [tool("rm_rf_everything", {}), tool("run_probe", {"wrong_arg": 1}, id="t2")],
        [text("ROOT CAUSE: unknown")],
    ])
    assert out["investigation"]["stopped_by"] == "answer"


@pytest.mark.asyncio
async def test_max_turns_forces_an_answer(conn, monkeypatch):
    never_done = [[tool("get_recent_deploys", {"minutes": 5})] for _ in range(agent.MAX_TURNS)]
    out, fake, _ = await run(conn, monkeypatch, never_done)
    inv = out["investigation"]
    assert inv["stopped_by"] == "max_turns"
    assert inv["conclusion"] == "ROOT CAUSE: forced guess"
    assert len(fake.calls) == agent.MAX_TURNS + 1


@pytest.mark.asyncio
async def test_claude_calls_are_journaled_steps(conn, monkeypatch):
    _, _, run_id = await run(conn, monkeypatch, [[text("ROOT CAUSE: x")]])
    cur = await conn.execute("SELECT name FROM steps WHERE run_id = %s ORDER BY seq", (run_id,))
    names = [r[0] for r in await cur.fetchall()]
    assert names[-1] == "ask_claude"


def test_cap_truncates_big_results():
    assert agent.cap({"x": "a" * 10_000}).endswith("...[truncated]")