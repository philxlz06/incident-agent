"""Approve or reject the agent's proposed fix for the newest run that's waiting.
Usage: uv run python scripts/approve.py"""
import os

import httpx

API = os.environ.get("RUNTIME_API", "http://localhost:8001")
ADMIN_KEY = os.environ.get("ADMIN_API_KEY", "dev-admin-key")


def main():
    runs = httpx.get(f"{API}/runs", params={"status": "waiting_approval",
                                            "workflow": "investigate_incident", "limit": 1}).json()
    if not runs:
        print("Nothing is waiting for approval.")
        return
    run_id = runs[0]["id"]
    run = httpx.get(f"{API}/runs/{run_id}").json()
    pending = [a for a in run["approvals"] if a["status"] == "pending"]
    if not pending:
        print("No pending approval on that run.")
        return

    approval = pending[0]
    print(f"\nRun {run_id}\n\n{approval['prompt']}\n")
    approved = input("Approve? [y/N] ").strip().lower() in ("y", "yes")

    resp = httpx.post(f"{API}/runs/{run_id}/approvals/{approval['seq']}",
                      json={"approved": approved, "decided_by": os.environ.get("USER", "human")},
                      headers={"X-Admin-Key": ADMIN_KEY})
    resp.raise_for_status()
    print("Approved: the worker will run the fix now." if approved else "Rejected: no action taken.")


if __name__ == "__main__":
    main()