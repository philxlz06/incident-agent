"""M4: the ONLY things the agent can change. Each one needs a human's approval first.
Writes go through a separate Docker proxy that allows start/restart and nothing else."""
import asyncio
import os

import httpx

from agent_runtime.step import step
from incident_agent.tools import find_container

DOCKER_ACTIONS_URL = os.environ.get("DOCKER_ACTIONS_URL", "http://localhost:2376")
SETTLE_SECONDS = float(os.environ.get("ACTION_SETTLE_SECONDS", "20"))   # let it boot before we re-check

# What the agent may restart. Never fake-llm: it stands in for an external provider we don't own.
RESTARTABLE = {"shop-db", "shop-api"}


def plan_action(report):
    """Pick a fix from a fixed menu. Claude never invents actions; plain code chooses."""
    if report["confidence"] != "high":
        return None, f"confidence is {report['confidence']}: not acting on an unconfirmed diagnosis"
    if report["suspect"] in RESTARTABLE:
        return {"type": "restart", "service": report["suspect"]}, None
    if report["suspect"] == "llm":
        return None, "external LLM provider: nothing of ours to restart; wait it out or fail over"
    return None, f"no safe automatic fix for suspect '{report['suspect']}'"


async def restart(client, service):
    """Restart one allowlisted container. Never raises."""
    if service not in RESTARTABLE:
        return {"service": service, "ok": False, "error": "not allowed to restart this service"}
    try:
        cid = await find_container(client, service)           # read-only proxy: find its id
        if cid is None:
            return {"service": service, "ok": False, "error": "no container found"}
        resp = await client.post(f"{DOCKER_ACTIONS_URL}/containers/{cid}/restart", params={"t": 10})
        if resp.status_code != 204:                          # Docker answers 204 No Content on success
            return {"service": service, "ok": False, "status": resp.status_code, "error": resp.text[:200]}
        return {"service": service, "ok": True}
    except httpx.HTTPError as e:
        return {"service": service, "ok": False, "error": f"docker unreachable: {e}"}


@step(timeout=120)
async def restart_container(service):
    """The one risky step. Journaled, so a replay after a crash won't restart twice
    (unless the crash hit mid-restart; restarting again is harmless)."""
    async with httpx.AsyncClient(timeout=60) as client:
        result = await restart(client, service)
    if result["ok"]:
        await asyncio.sleep(SETTLE_SECONDS)
    return result