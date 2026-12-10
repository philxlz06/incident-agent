from agent_runtime.workflow import start_run
import psycopg
from fastapi import FastAPI
from agent_runtime.db import DSN


async def handle_alerts(conn, payload):
    """One Alertmanager group = one incident = one run (not one run per alert)."""
    firing = [a for a in payload["alerts"] if a["status"] == "firing"]
    if not firing:                                   # resolved / nothing firing → no run
        return []

    # groupKey alone never changes (group_by: [] = one group forever), so add the
    # earliest start time: same outage → same key, a new outage later → new key.
    earliest = min(a["startsAt"] for a in firing)
    key = f"{payload['groupKey']}:{earliest}"

    alerts = [
        {
            "alertname": a["labels"]["alertname"],
            "service": a["labels"].get("service", "unknown"),
            "fingerprint": a["fingerprint"],
            "startsAt": a["startsAt"],
        }
        for a in firing
    ]
    run_id = await start_run(conn, "investigate_incident", {"alerts": alerts}, request_key=key)
    return [str(run_id)]


app = FastAPI()

@app.post("/alerts")
async def receive_alerts(payload: dict):
    """Alertmanager POSTs here. Open a DB connection, hand off to the logic, reply."""
    async with await psycopg.AsyncConnection.connect(DSN, autocommit=True) as conn:
        run_ids = await handle_alerts(conn, payload)
    return {"run_ids": run_ids}