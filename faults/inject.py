"""Fault injector: break the demo system on purpose and record the true cause.
Usage: uv run python faults/inject.py <db_down|llm_rate_limit|llm_slow|bad_deployheal>
"""
import json
import subprocess
import sys
from datetime import datetime, timezone

import httpx

FAKE_LLM = "http://localhost:8004"
LOG_FILE = "faults/ground_truth.jsonl"

SCENARIOS = {
    "db_down": "shop-db is down",
    "llm_rate_limit": "LLM provider is rate-limiting the shop (429)",
    "llm_slow": "LLM provider is slow (requests time out)",
    "bad_deploy": "bad config deploy: LLM_TIMEOUT set to 0.001s, so /support times out",

}


def compose(*args):
    """Run a docker compose command, e.g. compose("stop", "shop-db")."""
    subprocess.run(["docker", "compose", *args], check=True)


def set_llm_mode(mode):
    """POST the mode to fake-llm's /admin/mode."""
    resp = httpx.post(f"{FAKE_LLM}/admin/mode", json={"mode": mode})
    resp.raise_for_status()

def deploy(setting):
    """Run deploys/deploy.py KEY=VALUE, exactly like a human deploy (so it lands in history)."""
    subprocess.run([sys.executable, "deploys/deploy.py", setting], check=True)


def record(scenario):
    """Append one JSON line: scenario, true cause, and when it started (UTC)."""
    entry = {
        "scenario": scenario,
        "cause": SCENARIOS[scenario],
        "started_at": datetime.now(timezone.utc).isoformat(),
    }
    with open(LOG_FILE, "a") as f:
        f.write(json.dumps(entry) + "\n")


def inject(scenario):
    """Break the system for one scenario, then record it."""
    if scenario == "db_down":
        compose("stop", "shop-db")
    elif scenario == "llm_rate_limit":
        set_llm_mode("rate_limit")
    elif scenario == "llm_slow":
        set_llm_mode("slow")
    elif scenario == "bad_deploy":
        deploy("LLM_TIMEOUT=0.001")
    record(scenario)
    print(f"Injected {scenario}: {SCENARIOS[scenario]}")


def heal():
    """Put everything back to normal."""
    compose("start", "shop-db")
    set_llm_mode("normal")
    deploy("LLM_TIMEOUT=5")          # prints "Nothing changed." if it's already 5
    print("Healed: shop-db running, fake-llm normal")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print(__doc__)
        sys.exit(1)
    command = sys.argv[1]
    if command == "heal":
        heal()
    elif command in SCENARIOS:
        inject(command)
    else:
        print(f"Unknown: {command}\n{__doc__}")
        sys.exit(1)