from agent_runtime.approval import require_approval
from agent_runtime.workflow import workflow
import incident_agent.report as reporting
from incident_agent.actions import (
    latest_deploy, plan_action, restart_container, rollback_deploy, verify_probes,
)
from incident_agent.agent import investigate
from incident_agent.snapshot import health_snapshot


@workflow
async def investigate_incident(alerts):
    names = [a["alertname"] for a in alerts]
    snapshot = await health_snapshot()                              # task 9: facts first, no AI
    investigation = await investigate(alerts, snapshot)             # task 10: Claude digs in
    report = await reporting.build_report(investigation, snapshot)  # task 11: plain-code verdict
    remediation = await remediate(names, report, snapshot)          # M4: fix it, only if a human says yes
    return {
        "alerts": names,
        "summary": investigation["conclusion"].splitlines()[0] if investigation["conclusion"] else "no conclusion",
        "report": report,
        "remediation": remediation,
        "investigation": investigation,
        "snapshot": snapshot,
    }


async def remediate(names, report, snapshot):
    action, why_not = plan_action(report)
    if action is None:
        return {"action": None, "reason": why_not}

    header = (f"Incident: {', '.join(names)}\n"
              f"Root cause ({report['confidence']} confidence): {report['root_cause']}\n"
              f"Check: {report['confirmation_check']}\n")

    if action["type"] == "restart":
        approved = await require_approval(header + f"Proposed fix: restart {action['service']}")
        if not approved:
            return {"action": action, "approved": False}
        result = await restart_container(action["service"])
        still_broken, check = await reporting.confirm(report["suspect"])   # did it actually work?
        return {"action": action, "approved": True, "result": result,
                "resolved": result["ok"] and not still_broken, "verify_check": check}

    # rollback
    deploy = await latest_deploy()
    if deploy is None:
        return {"action": None, "reason": "no recent deploy to roll back"}
    action = {"type": "rollback", "deploy_at": deploy["at"], "changes": deploy["changes"]}
    approved = await require_approval(
        header + f"Proposed fix: roll back the deploy at {deploy['at']}: {deploy['changes']}"
    )
    if not approved:
        return {"action": action, "approved": False}
    result = await rollback_deploy(deploy["at"])
    fixed, check = await verify_probes(snapshot)        # symptom gone? (not "is there a deploy")
    return {"action": action, "approved": True, "result": result,
            "resolved": result["ok"] and fixed, "verify_check": check}