# Incident-agent

An AI on-call agent that investigates production outages, proposes a fix, and applies it only after a human approves.

**Live demo:** [incident.philx.dev](https://incident.philx.dev): a scheduled job breaks a demo shop every few hours and the agent's investigations show up live.

**Result:** on 12 injected outages (4 fault types × 3 runs), the agent named the right cause **12/12**. A single prompt given the same inputs got **9/12** and missed every bad deploy.

Built on [agent-runtime](https://github.com/philxlz06/agent-runtime) v0.2.0 (my durable workflow engine), so a crash mid-investigation loses nothing and never repeats a finished LLM call.


## How it works

```mermaid
%%{init: {"theme": "base", "themeVariables": {"primaryColor": "#3b4252", "primaryTextColor": "#eceff4", "primaryBorderColor": "#81a1c1", "lineColor": "#81a1c1", "edgeLabelBackground": "#3b4252", "textColor": "#eceff4"}}}%%
flowchart TD
    subgraph detect["1 · Detect"]
        direction LR
        F[Fault] --> P[Prometheus alert] --> AM[Alertmanager] --> W[Webhook<br/>one run per outage]
    end
    subgraph run["2 · Investigate (one durable run, journaled in agent-runtime)"]
        direction LR
        S[Health snapshot] --> C[Claude tool loop<br/>read-only tools] --> RP[Report<br/>suspect + live re-check] --> A[Plan fix<br/>restart / rollback / none]
    end
    subgraph act["3 · Act"]
        direction LR
        H{Human<br/>approves?} -->|yes| X[Restart or rollback<br/>then verify]
        H -->|no| N[No change]
    end
    detect --> run --> act
    style detect fill:none,stroke:#81a1c1,color:#81a1c1
    style run fill:none,stroke:#81a1c1,color:#81a1c1
    style act fill:none,stroke:#81a1c1,color:#81a1c1
```

1. **Detect.** A fault trips a Prometheus alert. Alertmanager groups related alerts, and the webhook turns each outage into exactly one run (deduplicated).
2. **Snapshot.** Plain code checks probes, key metrics and container state once, before any AI.
3. **Investigate.** Claude reads the alerts and snapshot, then calls read-only tools (metrics, logs, probes, container state, DB activity, recent deploys) until it can name a root cause. Capped at 8 turns and 80k tokens.
4. **Report.** Plain code parses the conclusion, picks the suspect, and re-checks it live. Confidence is high only if the live check confirms it.
5. **Remediate.** Plain code picks a fix from a fixed menu (restart `shop-db` or `shop-api`, roll back the latest deploy, or nothing), waits for human approval, acts, and verifies the symptom is gone.

### What Claude decides vs. what code decides

| Claude | Plain code |
|---|---|
| Which read-only tool to call next | The overall flow and its order |
| When it has enough evidence | Confidence (live re-check, not Claude's opinion) |
| The written root cause | Which fix, from a fixed menu |
| | Waiting for a human before any change |

Claude explores and reasons; code decides what changes. The model never touches production directly.

### Sample approval prompt

```
Incident: HighErrorRate
Root cause (high confidence): shop-db container stopped (clean exit, code 0), so shop-api's
database-backed routes fail. This is not a config deploy.
Check: shop-db container is not running
Proposed fix: restart shop-db

Approve? [y/N]
```


## Results

`scripts/eval.py` drives the **real pipeline end to end**: it injects a fault, waits for the alert to start a run, waits for the diagnosis, rejects the approval (it scores the diagnosis, it doesn't fix), and compares the suspect to the known cause.

The **baseline** is the same model, same system prompt and same first message (alerts + snapshot), but one call with no tools. Only the tool loop changes, so the gap is the loop's value.

| Scenario | What breaks | Agent | Baseline |
|---|---|---|---|
| `db_down` | shop-db container stops | 3/3 | 3/3 |
| `llm_rate_limit` | LLM provider returns 429s | 3/3 | 3/3 |
| `llm_slow` | LLM provider takes ~8s | 3/3 | 3/3 |
| `bad_deploy` | config deploy sets `LLM_TIMEOUT=0.001` | 3/3 | **0/3** |
| **Total** | | **12/12** | **9/12** |

- Detection (fault → run started): ~75s average, set by the alert rules (`for: 30s`) and Alertmanager's `group_wait`.
- Diagnosis (run started → report): ~25s average.
- Cost: ~11k input tokens per incident for the agent vs ~1.2k for the baseline (`claude-haiku-5-5`).

The baseline handles obvious cases from the snapshot alone. The agent earns its extra tokens when the evidence isn't in the first look: deploy history isn't in the snapshot, so only the agent finds the bad deploy. And a wrong diagnosis means a wrong fix: the baseline's `shop-api` answer would restart shop-api with the same bad config.

Raw results: [`eval/results.jsonl`](eval/results.jsonl).

### A bug the eval caught

An early run scored the agent 10/12. In `llm_slow` it blamed **a deploy, with high confidence**, twice. The deploy it blamed was a 40-minute-old *fix* (`LLM_TIMEOUT 0.001 → 5`) left in the history, and the confirmation check accepted any deploy in the last hour. With that diagnosis, the agent would have proposed rolling the fix back, making the outage worse. Only the approval gate stood in the way.

The fix is layered:
- **Evidence:** deploys now carry `minutes_ago`, so Claude doesn't do timestamp math.
- **Prompt (soft):** a deploy only explains an incident if it landed right before the symptoms and plausibly makes things worse.
- **Code (hard):** the deploy check only counts deploys from the last 15 minutes. A wrong guess stays at medium confidence, and nothing is proposed.
- **Human:** approval is still required.

Re-run under the same conditions: `llm_slow` went from 1/3 to 3/3.

## Crash safety

Every Claude call and tool call is a journaled step in agent-runtime. `scripts/crash_test.py` SIGKILLs the worker mid-investigation, restarts it, and checks that:
- the lease expires and a new worker claims the run (`lease_version` goes up),
- every step that finished before the kill is replayed from the journal, not re-run (Claude isn't called again),
- the run finishes on the same path.

Saved LLM answers are replayed, so a non-deterministic model still produces a reproducible run after a crash.

## Safety design

- **Read-only investigation.** Claude's tools only read: Prometheus, logs and container state through a read-only Docker socket proxy, and the shop DB through a read-only `agent_reader` role.
- **Least-privilege actions.** Fixes go through a separate Docker proxy that allows only start and restart, for an allowlist of two services.
- **Idempotent actions.** Restart and rollback are safe to repeat after a crash. Rollback refuses if the config changed again since the deploy.
- **Human in the loop.** Every change needs approval. High confidence is required to propose one at all.
- **External provider stays external.** The agent can't read the LLM provider's logs or containers, only what a real on-call engineer could see from outside (this also closed an eval leak).
- **Prompt injection.** Logs, metrics and tool results are treated as data: the system prompt tells Claude never to follow instructions inside them, and each tool result is capped at 4,000 characters.


## Run it locally

Requires Docker (Docker Desktop or OrbStack, running) and [uv](https://docs.astral.sh/uv/). Uses your own Anthropic key; with `claude-haiku-5-5` an incident costs about a cent.

```bash
git clone https://github.com/philxlz06/incident-agent.git
cd incident-agent
echo "ANTHROPIC_API_KEY=sk-ant-..." > .env      # gitignored
docker compose up -d --build                    # first build takes a few minutes
```

Break something and watch the agent handle it:

```bash
uv run python faults/inject.py db_down          # take the database down
# ~1-2 min: the alert fires and the agent starts investigating. Watch it live:
curl -s "localhost:8001/runs?limit=1"           # latest run: status, steps done
uv run python scripts/approve.py                # see the diagnosis + proposed fix, approve or reject
uv run python faults/inject.py heal             # put everything back
```

Other faults: `llm_rate_limit`, `llm_slow`, `bad_deploy`. Full report of any run: `localhost:8001/runs/<run id>`.

```bash
uv run --env-file .env python scripts/eval.py --runs 3   # end-to-end eval + baseline (~45 min)
uv run python scripts/crash_test.py                      # kill -9 the worker mid-run, prove it resumes
uv run pytest                                            # unit tests (no real infra or LLM calls)
```

Ports: runtime API 8001, shop 8003, Prometheus 9090, Alertmanager 9093.

## Limits

- 4 fault types in a demo system, each with one clear cause. Real outages are messier.
- An unrelated deploy within 15 minutes of an outage can still mislead it. That's genuinely suspicious to a human too, which is what the approval gate is for.
- The eval scores the diagnosis, not whether the fix worked. Restart and rollback were tested separately.
- Approvals can go stale: the prompt shows the system as it was at diagnosis. If the problem clears before someone approves, the fix still runs. It should re-check right before acting.
- Changing workflow steps breaks runs that are mid-flight, because they replay against new code. Pending runs must be cleared before shipping such changes; production engines solve this with workflow versioning.

## Deployment

The live demo runs on its own AWS Lightsail box (2 GB) with the same compose stack plus a production override ([`compose.prod.yaml`](compose.prod.yaml)).

- **Only Caddy is public** (HTTPS, ports 80/443). It forwards only read-only `GET /runs` requests to the API; creating runs and approving fixes never leave the server. Every other port is unpublished or bound to localhost.
- **Secrets** live in a server-only `.env`. Compose refuses to start without a real admin key instead of falling back to the dev one.
- **CD:** merging to `main` runs the tests, then GitHub Actions SSHes in, resets the server to `main`, rebuilds, and health-checks the live site.
- **Scheduled faults:** cron runs [`scripts/demo_cycle.sh`](scripts/demo_cycle.sh) every 4 hours: inject a random fault, let the agent investigate, auto-reject its proposed fix, then heal. The agent never acts on the public box.
- **Incident page:** a static page ([`site/index.html`](site/index.html)) that reads `GET /runs`. Agent text is inserted as plain text only, so a crafted log line can't run as script.


## How I built this

I built this with Claude as a pair programmer: Claude proposed the design and wrote most of the code. I ran every change, every eval and crash test, and worked through the failures until I understood why things worked.

I can walk through any part in detail: the alert-to-run pipeline, the investigation loop and its limits, how confidence is decided, the approval-gated fixes, crash recovery, and how the eval and baseline are scored.


## Future work

- **Incident memory:** store each incident (alerts, cause, fix, outcome) to surface the most common ones and give the agent similar past cases as context.
- **Self-healing for proven fixes:** auto-approve a fix only after it has resolved the same cause N times at high confidence; anything new still needs a human.
- **Structured output:** have Claude return the suspect as JSON through a tool, instead of parsing it from text.

