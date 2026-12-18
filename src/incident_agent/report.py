"""Task 11: turn Claude's text into a structured report, then decide confidence with
plain code (not Claude). "high" only if a fresh check confirms the cause right now."""
import re

from incident_agent.tools import db_activity, get_recent_deploys, inspect_container, run_probe

SECTIONS = {"ROOT CAUSE": "root_cause", "EVIDENCE": "evidence",
            "RULED OUT": "ruled_out", "COULDN'T CHECK": "couldnt_check"}

# Order matters: a deploy that broke the DB is a "deploy" cause, so check deploy first.
SUSPECT_KEYWORDS = [
    ("deploy", ("deploy", "config change", "configuration change", "rollback")),
    ("llm", ("llm", "fake-llm", "rate limit", "rate-limit", "429")),
    ("shop-db", ("shop-db", "database", "postgres")),
    ("shop-api", ("shop-api",)),
]

# A deploy only counts as THE cause if it landed this recently. An alert fires ~1 min after a
# bad deploy and this check runs ~1-2 min later, so 15 min covers a real cause with room to spare,
# while older, unrelated deploys (like a fix from 40 min ago) don't count.
CAUSE_WINDOW_MINUTES = 15

def parse_conclusion(text):
    """Split Claude's answer into its 4 sections. Bullets become lists."""
    out = {"root_cause": "", "evidence": [], "ruled_out": [], "couldnt_check": []}
    current = None
    for line in text.splitlines():
        header = re.match(r"^\s*(ROOT CAUSE|EVIDENCE|RULED OUT|COULDN'T CHECK)\s*:\s*(.*)$", line)
        if header:
            current = SECTIONS[header.group(1)]
            rest = header.group(2).strip()
            if current == "root_cause":
                out["root_cause"] = rest
            elif rest and rest.lower() != "nothing":
                out[current].append(rest.lstrip("-• ").strip())
            continue
        item = line.strip().lstrip("-• ").strip()
        if current and current != "root_cause" and item and item.lower() != "nothing":
            out[current].append(item)
    return out


def find_suspect(root_cause):
    """Which component does the root cause blame? The one mentioned FIRST: Claude names the
    cause up front, and later mentions are often things it ruled out ("not a bad deploy")."""
    text = root_cause.lower()
    best, best_pos = None, len(text)
    for suspect, words in SUSPECT_KEYWORDS:
        for w in words:
            pos = text.find(w)
            if pos != -1 and pos < best_pos:
                best, best_pos = suspect, pos
    return best


async def confirm(suspect):
    """Re-check the suspect RIGHT NOW (fresh steps). Catches 'it healed mid-investigation'."""
    if suspect == "shop-db":
        c = await inspect_container("shop-db")
        if c.get("running") is False:
            return True, "shop-db container is not running"
        a = await db_activity()
        if a.get("reachable") is False:
            return True, "shop-db is unreachable"
        return False, "shop-db is running and reachable now"
    if suspect == "llm":
        p = await run_probe("llm_provider")
        if not p.get("ok") or (p.get("seconds") or 0) > 3:
            return True, f"llm_provider probe unhealthy now (failing or slow): {p}"
        return False, "llm_provider probe is healthy now"
    if suspect == "shop-api":
        p = await run_probe("shop_health")
        if not p.get("ok"):
            return True, f"shop_health probe failing now: {p}"
        return False, "shop_health probe is healthy now"
    if suspect == "deploy":
        d = await get_recent_deploys(CAUSE_WINDOW_MINUTES)
        if d.get("deploys"):
            newest = d["deploys"][0]
            return True, f"deploy {newest['minutes_ago']} min ago: {newest['changes']}"
        return False, f"no deploy in the {CAUSE_WINDOW_MINUTES} min before this check: too old to be the cause"
    return False, "no check for this cause"


def decide_confidence(stopped_by, parsed, suspect, confirmed):
    """The rule. Plain code, so Claude can't talk its way into 'high'."""
    if stopped_by != "answer" or not parsed["root_cause"] or suspect is None:
        return "low"
    return "high" if confirmed else "medium"


async def build_report(investigation, snapshot):
    parsed = parse_conclusion(investigation["conclusion"])
    suspect = find_suspect(parsed["root_cause"])
    confirmed, check = (await confirm(suspect)) if suspect else (False, "no suspect identified")
    confidence = decide_confidence(investigation["stopped_by"], parsed, suspect, confirmed)

    notes = []
    if suspect and not confirmed and snapshot["unhealthy"]:
        notes.append("Snapshot showed problems but the fresh check passed: may have recovered on its own.")
    if investigation["stopped_by"] != "answer":
        notes.append(f"Investigation hit a limit ({investigation['stopped_by']}); answer was forced.")

    return {
        **parsed,
        "suspect": suspect,
        "confirmed": confirmed,
        "confirmation_check": check,
        "confidence": confidence,
        "escalate": confidence == "low",
        "notes": notes,
    }