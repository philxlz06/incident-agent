from agent_runtime.step import step
from agent_runtime.workflow import workflow


@step
async def check_service(service):
    """Stub tool for M1: pretends to look at a service. Real tools come in M3."""
    return {"service": service, "status": "not checked yet (stub)"}


@workflow
async def investigate_incident(alerts):
    names = [a["alertname"] for a in alerts]
    finding = await check_service(alerts[0]["service"])
    return {
        "alerts": names,
        "summary": f"Stub investigation of {len(alerts)} alert(s): {', '.join(names)}",
        "findings": [finding],
    }