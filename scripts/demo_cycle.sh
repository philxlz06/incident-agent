#!/usr/bin/env bash
# One live-demo cycle, run by cron on the server:
#   inject a random fault -> agent investigates -> reject any proposed fix -> heal.
# The agent never acts on the public box; heal always puts things back.
set -euo pipefail
cd "$(dirname "$0")/.."                       # repo root, wherever cron starts us

exec 9>/tmp/demo_cycle.lock                   # never let two cycles overlap
flock -n 9 || { echo "$(date -Is) previous cycle still running, skipping"; exit 0; }

set -a; source .env; set +a                   # ADMIN_API_KEY, COMPOSE_FILE
export PATH="$HOME/.local/bin:$PATH"          # cron's PATH doesn't include uv

trap 'uv run python faults/inject.py heal' EXIT   # heal even if a step below fails

SCENARIOS=(db_down llm_rate_limit llm_slow bad_deploy)
scenario=${SCENARIOS[RANDOM % ${#SCENARIOS[@]}]}

echo "$(date -Is) cycle start: $scenario"
uv run python scripts/reject_pending.py      # leftovers from a slow earlier cycle
uv run python faults/inject.py "$scenario"
sleep 300                                     # alert (30s) + group_wait (30s) + investigation
uv run python scripts/reject_pending.py
echo "$(date -Is) cycle done"