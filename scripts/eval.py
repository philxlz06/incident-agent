"""Eval: break the system once per scenario, let the REAL pipeline handle it
(Prometheus alert -> Alertmanager -> webhook -> agent), and score the agent's suspect
against the known cause. Approvals are rejected: we score the diagnosis, we don't fix.
Usage (stack up, worker running): uv run python scripts/eval.py [--runs N] [scenario ...]"""
import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx

API = os.environ.get("RUNTIME_API", "http://localhost:8001")
ALERTMANAGER = os.environ.get("ALERTMANAGER_URL", "http://localhost:9093")
HEADERS = {"X-Admin-Key": os.environ.get("ADMIN_API_KEY", "dev-admin-key")}
RESULTS = Path("eval/results.jsonl")

# The answer key: which component each fault breaks, in report.py's suspect names.
EXPECTED = {"db_down": "shop-db", "llm_rate_limit": "llm", "llm_slow": "llm", "bad_deploy": "deploy"}
DONE = ("waiting_approval", "completed", "failed")


def sh(*cmd):
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL)


def now():
    return datetime.now(timezone.utc)


def get(url, **params):
    """GET JSON. A brief network blip returns None instead of crashing a 20-minute eval."""
    try:
        return httpx.get(url, params=params, timeout=10).json()
    except httpx.TransportError:
        return None


def wait_for(what, check, timeout, every=2):
    """Call check() until it returns something truthy, or give up after timeout seconds."""
    end = time.time() + timeout
    while time.time() < end:
        result = check()
        if result:
            return result
        time.sleep(every)
    raise TimeoutError(f"timed out after {timeout}s waiting for {what}")


def alerts_quiet():
    return get(f"{ALERTMANAGER}/api/v2/alerts", active="true") == []


def new_run_since(t0):
    runs = get(f"{API}/runs", workflow="investigate_incident", limit=5) or []
    fresh = [r for r in runs if datetime.fromisoformat(r["created_at"]) > t0]
    return fresh[-1] if fresh else None          # newest-first list: last = the outage's first run


def run_in(run_id, statuses):
    run = get(f"{API}/runs/{run_id}")
    return run if run and run["status"] in statuses else None


def reject_pending(run):
    for a in run["approvals"]:
        if a["status"] == "pending":
            httpx.post(f"{API}/runs/{run['id']}/approvals/{a['seq']}", headers=HEADERS, timeout=10,
                       json={"approved": False, "decided_by": "eval"}).raise_for_status()


def run_scenario(scenario):
    print(f"\n== {scenario}: healing, waiting for alerts to clear...")
    sh(sys.executable, "faults/inject.py", "heal")
    wait_for("alerts to clear", alerts_quiet, 600, every=5)
    time.sleep(30)                                # let old errors fall out of the 1-minute rate windows

    t0 = now()
    sh(sys.executable, "faults/inject.py", scenario)
    print("   injected, waiting for the alert to start a run...")
    run = wait_for("an alert-triggered run", lambda: new_run_since(t0), 300)
    started = datetime.fromisoformat(run["created_at"])
    detect_s = (started - t0).total_seconds()

    print(f"   run {run['id']} started after {detect_s:.0f}s, investigating...")
    done = wait_for("the investigation", lambda: run_in(run["id"], DONE), 600)
    diagnose_s = (now() - started).total_seconds()
    if done["status"] == "waiting_approval":      # score the diagnosis, change nothing
        reject_pending(done)
        done = wait_for("the run to close", lambda: run_in(run["id"], ("completed", "failed")), 120)
    sh(sys.executable, "faults/inject.py", "heal")

    out = done.get("output") or {}
    report = out.get("report") or {}
    inv = out.get("investigation") or {}
    got = report.get("suspect")
    return {
        "at": t0.isoformat(), "scenario": scenario, "expected": EXPECTED[scenario], "got": got,
        "correct": got == EXPECTED[scenario], "confidence": report.get("confidence"),
        "root_cause": report.get("root_cause"), "status": done["status"], "error": done.get("error"),
        "turns": sum(1 for s in done["steps"] if s["name"] == "ask_claude"),
        "tools": len(inv.get("tool_calls", [])),
        "tokens_in": (inv.get("tokens") or {}).get("input"),
        "detect_s": round(detect_s), "diagnose_s": round(diagnose_s),
    }


def print_table(results):
    print("\n| scenario | expected | got | correct | confidence | turns | tools | input tokens | detect s | diagnose s |")
    print("|---|---|---|---|---|---|---|---|---|---|")
    for r in results:
        print(f"| {r['scenario']} | {r['expected']} | {r['got']} | {'yes' if r['correct'] else 'NO'} | "
              f"{r['confidence']} | {r['turns']} | {r['tools']} | {r['tokens_in']} | "
              f"{r['detect_s']} | {r['diagnose_s']} |")
    print(f"\nScore: {sum(r['correct'] for r in results)}/{len(results)} correct")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("scenarios", nargs="*", help=f"default: all of {list(EXPECTED)}")
    ap.add_argument("--runs", type=int, default=1, help="repeats per scenario (the LLM isn't deterministic)")
    args = ap.parse_args()
    scenarios = args.scenarios or list(EXPECTED)
    unknown = [s for s in scenarios if s not in EXPECTED]
    if unknown:
        sys.exit(f"unknown scenario(s): {unknown}; pick from {list(EXPECTED)}")

    RESULTS.parent.mkdir(exist_ok=True)
    results = []
    try:
        for scenario in scenarios:
            for _ in range(args.runs):
                r = run_scenario(scenario)
                results.append(r)
                with RESULTS.open("a") as f:
                    f.write(json.dumps(r) + "\n")
                print(f"   -> got {r['got']} ({'correct' if r['correct'] else 'WRONG'}, {r['confidence']} confidence)")
    finally:
        sh(sys.executable, "faults/inject.py", "heal")
        if results:
            print_table(results)


if __name__ == "__main__":
    main()
