from agent_runtime.workflow import workflow
from incident_agent.snapshot import health_snapshot


@workflow
async def investigate_incident(alerts):
    names = [a["alertname"] for a in alerts]
    snapshot = await health_snapshot()          # task 9: facts first, no AI
    # task 10: Claude tool-use loop goes here, starting from alerts + snapshot
    return {
        "alerts": names,
        "summary": f"Snapshot for {', '.join(names)}: unhealthy = {snapshot['unhealthy'] or 'nothing'}",
        "snapshot": snapshot,
    }