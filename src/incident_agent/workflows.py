from agent_runtime.workflow import workflow
from incident_agent.agent import investigate
from incident_agent.report import build_report
from incident_agent.snapshot import health_snapshot


@workflow
async def investigate_incident(alerts):
    names = [a["alertname"] for a in alerts]
    snapshot = await health_snapshot()                       # task 9: facts first, no AI
    investigation = await investigate(alerts, snapshot)      # task 10: Claude digs in
    report = await build_report(investigation, snapshot)     # task 11: plain-code verdict
    return {
        "alerts": names,
        "summary": investigation["conclusion"].splitlines()[0] if investigation["conclusion"] else "no conclusion",
        "report": report,
        "investigation": investigation,
        "snapshot": snapshot,
    }