"""M4: the ONLY things the agent can change. Each one needs a human's approval first.
- restart: through a separate Docker proxy that allows start/restart and nothing else
- rollback: undo the newest config deploy (rewrite shop/config.env, then restart shop-api)"""
import asyncio
import json
import os
from datetime import datetime, timedelta, timezone

import httpx

from agent_runtime.step import step
from incident_agent.tools import find_container, run_probe

DOCKER_ACTIONS_URL = os.environ.get("DOCKER_ACTIONS_URL", "http://localhost:2375")
SETTLE_SECONDS = float(os.environ.get("ACTION_SETTLE_SECONDS", "20"))   # let it boot before we re-check
SHOP_CONFIG = os.environ.get("SHOP_CONFIG", "shop/config.env")
DEPLOY_HISTORY = os.environ.get("DEPLOY_HISTORY", "deploys/history.jsonl")
ROLLBACK_WINDOW_MINUTES = 60

# What the agent may restart. Never fake-llm: it stands in for an external provider we don't own.
RESTARTABLE = {"shop-db", "shop-api"}


def plan_action(report):
    """Pick a fix from a fixed menu. Claude never invents actions; plain code chooses."""
    if report["confidence"] != "high":
        return None, f"confidence is {report['confidence']}: not acting on an unconfirmed diagnosis"
    if report["suspect"] in RESTARTABLE:
        return {"type": "restart", "service": report["suspect"]}, None
    if report["suspect"] == "deploy":
        return {"type": "rollback"}, None
    if report["suspect"] == "llm":
        return None, "external LLM provider: nothing of ours to restart; wait it out or fail over"
    return None, f"no safe automatic fix for suspect '{report['suspect']}'"


# ---------------- restart ----------------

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
    """Journaled, so a replay after a crash won't restart twice
    (unless the crash hit mid-restart; restarting again is harmless)."""
    async with httpx.AsyncClient(timeout=60) as client:
        result = await restart(client, service)
    if result["ok"]:
        await asyncio.sleep(SETTLE_SECONDS)
    return result


# ---------------- rollback ----------------

def read_env_file(path):
    pairs = {}
    with open(path) as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                pairs[key.strip()] = value.strip()
    return pairs


def write_env_file(path, pairs):
    """Rewrite IN PLACE (open with "w"), never write-a-temp-file-and-rename:
    a single-file Docker bind mount keeps pointing at the old file after a rename."""
    with open(path, "w") as f:
        f.write("".join(f"{k}={v}\n" for k, v in pairs.items()))


def read_history():
    try:
        with open(DEPLOY_HISTORY) as f:
            return [json.loads(line) for line in f if line.strip()]
    except FileNotFoundError:
        return []


def pick_deploy(records, now, minutes=ROLLBACK_WINDOW_MINUTES):
    """Newest real deploy (not a rollback, not already rolled back) inside the window."""
    rolled_back = {r["rollback_of"] for r in records if r.get("rollback_of")}
    cutoff = now - timedelta(minutes=minutes)
    for r in reversed(records):
        if r.get("rollback_of") or r["at"] in rolled_back:
            continue
        if datetime.fromisoformat(r["at"]) >= cutoff:
            return r
        return None                     # newest candidate is too old: don't dig further back
    return None


def compute_rollback(deploy, config):
    """Pure logic: the config with this deploy undone. Refuses if a key changed again since."""
    new_config, undo = dict(config), {}
    for key, change in deploy["changes"].items():
        current = config.get(key)
        if current == change["from"]:
            continue                                    # already back (e.g. replay after a crash)
        if current != change["to"]:
            return None, f"{key} changed again since that deploy (now {current!r}); not rolling back blindly"
        if change["from"] is None:
            new_config.pop(key, None)
        else:
            new_config[key] = change["from"]
        undo[key] = {"from": current, "to": change["from"]}
    return {"config": new_config, "undo": undo}, None


@step
async def latest_deploy():
    """Journaled, so the run always targets the SAME deploy, even after a crash or a resume."""
    return pick_deploy(read_history(), datetime.now(timezone.utc))


@step(timeout=120)
async def rollback_deploy(deploy_at):
    """Undo one specific deploy: rewrite config, record it, restart shop-api."""
    records = read_history()
    deploy = next((r for r in records if r["at"] == deploy_at and not r.get("rollback_of")), None)
    if deploy is None:
        return {"ok": False, "error": f"deploy {deploy_at} not found"}

    plan, why_not = compute_rollback(deploy, read_env_file(SHOP_CONFIG))
    if plan is None:
        return {"ok": False, "error": why_not}

    if plan["undo"]:
        write_env_file(SHOP_CONFIG, plan["config"])
    if not any(r.get("rollback_of") == deploy_at for r in records):     # don't log twice on replay
        with open(DEPLOY_HISTORY, "a") as f:
            f.write(json.dumps({
                "at": datetime.now(timezone.utc).isoformat(), "service": "shop-api",
                "changes": plan["undo"], "rollback_of": deploy_at, "by": "incident-agent",
            }) + "\n")

    async with httpx.AsyncClient(timeout=60) as client:
        restarted = await restart(client, "shop-api")      # shop reads config.env at startup
    if restarted["ok"]:
        await asyncio.sleep(SETTLE_SECONDS)
    return {"ok": restarted["ok"], "undo": plan["undo"], "restart": restarted}


async def verify_probes(snapshot):
    """Is the SYMPTOM gone? Re-run every probe that was failing in the snapshot."""
    failing = [name for name, r in snapshot["probes"].items() if not r.get("ok")]
    results = {name: await run_probe(name) for name in failing}
    still_failing = [name for name, r in results.items() if not r.get("ok")]
    return not still_failing, f"still failing: {still_failing}" if still_failing else "all previously failing probes pass now"