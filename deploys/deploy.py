"""Deploy a config change to shop-api and record it in the deploy history.
Usage: uv run python deploys/deploy.py KEY=VALUE [KEY=VALUE ...]
"""
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

CONFIG = Path("shop/config.env")
HISTORY = Path("deploys/history.jsonl")


def read_config():
    pairs = {}
    for line in CONFIG.read_text().splitlines():
        if line.strip() and not line.startswith("#"):
            key, value = line.split("=", 1)
            pairs[key.strip()] = value.strip()
    return pairs


def write_config(pairs):
    CONFIG.write_text("".join(f"{k}={v}\n" for k, v in pairs.items()))


def deploy(updates):
    config = read_config()
    changes = {k: {"from": config.get(k), "to": v} for k, v in updates.items() if config.get(k) != v}
    if not changes:
        print("Nothing changed.")
        return
    config.update(updates)
    write_config(config)
    subprocess.run(["docker", "compose", "restart", "shop-api"], check=True)   # mounted config: restart is enough
    record = {"at": datetime.now(timezone.utc).isoformat(), "service": "shop-api", "changes": changes}
    with HISTORY.open("a") as f:
        f.write(json.dumps(record) + "\n")
    print(f"Deployed shop-api: {changes}")


if __name__ == "__main__":
    args = sys.argv[1:]
    if not args or not all("=" in a for a in args):
        print(__doc__)
        sys.exit(1)
    deploy(dict(a.split("=", 1) for a in args))