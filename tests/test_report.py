from incident_agent.report import decide_confidence, find_suspect, parse_conclusion

CLAUDE_TEXT = """ROOT CAUSE: shop-db (Postgres) stopped, so shop-api can't reach it.

EVIDENCE:
- shop-db container: exited
- db_activity: reachable=false

RULED OUT:
- Config change: no deploys

COULDN'T CHECK: nothing"""


def test_parse_splits_sections_and_bullets():
    p = parse_conclusion(CLAUDE_TEXT)
    assert p["root_cause"].startswith("shop-db (Postgres) stopped")
    assert p["evidence"] == ["shop-db container: exited", "db_activity: reachable=false"]
    assert p["ruled_out"] == ["Config change: no deploys"]
    assert p["couldnt_check"] == []


def test_parse_handles_missing_format():
    p = parse_conclusion("I think it's probably the database?")
    assert p["root_cause"] == ""


def test_find_suspect():
    assert find_suspect("shop-db stopped") == "shop-db"
    assert find_suspect("LLM provider returning 429s") == "llm"
    assert find_suspect("A config deploy set DB_POOL_SIZE=1, starving the database") == "deploy"
    assert find_suspect("unclear") is None
    assert find_suspect("shop-db stopped, so shop-api can't reach the database. Not caused by a bad deploy.") == "shop-db"


def test_confidence_rules():
    good = {"root_cause": "shop-db stopped"}
    assert decide_confidence("answer", good, "shop-db", True) == "high"
    assert decide_confidence("answer", good, "shop-db", False) == "medium"
    assert decide_confidence("max_turns", good, "shop-db", True) == "low"   # forced answer
    assert decide_confidence("answer", good, None, False) == "low"          # can't tell what it blames
    assert decide_confidence("answer", {"root_cause": ""}, None, False) == "low"