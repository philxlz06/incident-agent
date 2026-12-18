"""Live demo: reject every pending approval, so the agent never acts on the public box.
A scheduled heal (faults/inject.py heal) fixes the fault instead.
Usage: uv run python scripts/reject_pending.py   (needs ADMIN_API_KEY in the environment)"""
import os

import httpx

API = os.environ.get("RUNTIME_API", "http://localhost:8001")
HEADERS = {"X-Admin-Key": os.environ["ADMIN_API_KEY"]}   # no dev default: fail loudly in prod


def main():
    runs = httpx.get(f"{API}/runs", params={"status": "waiting_approval", "limit": 50},
                     timeout=10).json()
    rejected = 0
    for r in runs:
        run = httpx.get(f"{API}/runs/{r['id']}", timeout=10).json()
        for a in run["approvals"]:
            if a["status"] != "pending":
                continue
            resp = httpx.post(f"{API}/runs/{r['id']}/approvals/{a['seq']}",
                              json={"approved": False, "decided_by": "demo-auto-reject"},
                              headers=HEADERS, timeout=10)
            if resp.status_code == 409:      # already decided by someone else
                continue
            resp.raise_for_status()
            rejected += 1
    print(f"Rejected {rejected} pending approval(s).")


if __name__ == "__main__":
    main()