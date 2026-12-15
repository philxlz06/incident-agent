"""kill -9 crash test: SIGKILL the worker mid-investigation, prove the run resumes
from the journal WITHOUT re-calling Claude for steps that already finished.
Usage (stack must be up): uv run python scripts/crash_test.py"""
import os
import subprocess
import sys
import time

import httpx

API = os.environ.get("RUNTIME_API", "http://localhost:8001")
ADMIN_KEY = os.environ.get("ADMIN_API_KEY", "dev-admin-key")
HEADERS = {"X-Admin-Key": ADMIN_KEY}
ALERTS = [{"alertname": "ShopDown", "service": "shop-api",
           "fingerprint": "crash-test", "startsAt": "2026-01-01T00:00:00Z"}]
KILL_AFTER = 2                      # kill once this many Claude calls are journaled
FINISHED = ("waiting_approval", "completed", "failed")


def sh(*cmd):
    subprocess.run(cmd, check=True)


def get_run(run_id):
    return httpx.get(f"{API}/runs/{run_id}", timeout=10).json()


def claude_done(run):
    return {s["seq"]: s["completed_at"] for s in run["steps"]
            if s["name"] == "ask_claude" and s["status"] == "completed"}


def finished(run):
    """Every completed step (Claude AND tools) -> when it completed."""
    return {s["seq"]: s["completed_at"] for s in run["steps"] if s["status"] == "completed"}


def wait_for(run_id, pred, timeout, what):
    end = time.time() + timeout
    while time.time() < end:
        try:
            run = get_run(run_id)
        except httpx.TransportError:          # API briefly unreachable (e.g. restarting): retry
            time.sleep(1)
            continue
        if pred(run):
            return run
        time.sleep(0.3)
    sys.exit(f"FAIL: timed out waiting for {what}")


def main():
    sh(sys.executable, "faults/inject.py", "db_down")
    try:
        r = httpx.post(f"{API}/runs", headers=HEADERS, timeout=10,
                       json={"workflow": "investigate_incident", "input": {"alerts": ALERTS}})
        r.raise_for_status()
        run_id = r.json()["id"]
        print(f"run {run_id} started")

        run = wait_for(run_id, lambda x: len(claude_done(x)) >= KILL_AFTER or x["status"] in FINISHED,
                       120, f"{KILL_AFTER} Claude calls")
        if run["status"] in FINISHED:
            sys.exit("FAIL: run finished before we could kill it, rerun the test")

        before = finished(run)
        old_lease = max(s["lease_version"] for s in run["steps"] if s["lease_version"] is not None)
        print(f"journal has {len(before)} finished steps ({len(claude_done(run))} Claude calls), "
              f"lease_version={old_lease}. KILLING worker (SIGKILL)")        
        sh("docker", "compose", "kill", "-s", "KILL", "agent-worker")

        time.sleep(2)
        print("status right after kill:", get_run(run_id)["status"], "(expected: running, lease still held)")

        print("restarting worker, waiting for the 30s lease to expire...")
        sh("docker", "compose", "up", "-d", "--no-deps", "agent-worker")        
        final = wait_for(run_id, lambda x: x["status"] in FINISHED, 240, "run to finish after resume")

        after = finished(final)
        redone = [seq for seq, t in before.items() if after.get(seq) != t]
        new_leases = {s["lease_version"] for s in final["steps"] if s["lease_version"] is not None}

        assert final["status"] in ("waiting_approval", "completed"), f"run failed: {final.get('error')}"     
        assert not redone, f"steps re-run after the crash: {redone}"        
        assert max(new_leases) > old_lease, "no new lease_version, nothing resumed?"
        print(f"PASS: {len(before)} finished steps untouched, resumed on lease_version "
              f"{max(new_leases)}, run ended at {final['status']} "
              f"({len(after)} steps total)")

        for a in final["approvals"]:                     # clean up: reject, don't restart anything
            if a["status"] == "pending":
                httpx.post(f"{API}/runs/{run_id}/approvals/{a['seq']}", headers=HEADERS, timeout=10,
                           json={"approved": False, "decided_by": "crash_test"}).raise_for_status()
    finally:
        sh(sys.executable, "faults/inject.py", "heal")


if __name__ == "__main__":
    main()