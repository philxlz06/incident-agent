from agent_runtime.workflow import start_run
import psycopg
from fastapi import FastAPI
from agent_runtime.db import DSN


async def handle_alerts(conn, payload):
    """Turn Alertmanager's firing alerts into investigation runs. Same alert, same run."""
    run_ids = []
    for alert in payload["alerts"]:
        if alert["status"] != "firing":           # skip anything that isn't firing
            continue
        labels = alert["labels"]
        incident = {
            "alertname": labels["alertname"],
            "service": labels["service"],                  # the shape investigate_incident expects (check workflows.py)
            "fingerprint": alert["fingerprint"],
        }
        key = f"{alert['fingerprint']}:{alert['startsAt']}"
        run_id = await start_run(conn, "investigate_incident", {"alert": incident}, request_key=key)
        run_ids.append(str(run_id))
    return run_ids


app = FastAPI()

@app.post("/alerts")
async def receive_alerts(payload: dict):
    """Alertmanager POSTs here. Open a DB connection, hand off to the logic, reply."""
    async with await psycopg.AsyncConnection.connect(DSN, autocommit=True) as conn:
        run_ids = await handle_alerts(conn, payload)
    return {"run_ids": run_ids}