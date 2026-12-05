from agent_runtime.step import step
from agent_runtime.workflow import workflow


@step
async def check_service(service):
    """Stub tool for M1: pretends to look at a service. Real tools come in M3."""
    return {"service": service, "status": "not checked yet (stub)"}


@workflow
async def investigate_incident(alert):
    finding = await check_service(alert["service"])
    return {
        "alert": alert["alertname"],
        "summary": f"Stub investigation of {alert['service']}",
        "findings": [finding],
    }