from datetime import datetime, timedelta, timezone

from incident_agent.actions import compute_rollback, pick_deploy, plan_action

NOW = datetime(2026, 12, 14, 20, 0, tzinfo=timezone.utc)

def at(minutes_ago):
    return (NOW - timedelta(minutes=minutes_ago)).isoformat()

BAD = {"at": at(5), "service": "shop-api", "changes": {"LLM_TIMEOUT": {"from": "5", "to": "0.001"}}}


def test_high_confidence_deploy_gets_a_rollback():
    action, _ = plan_action({"suspect": "deploy", "confidence": "high"})
    assert action == {"type": "rollback"}


def test_pick_newest_deploy():
    old = {"at": at(30), "service": "shop-api", "changes": {"X": {"from": "1", "to": "2"}}}
    assert pick_deploy([old, BAD], NOW) == BAD


def test_skip_deploys_already_rolled_back():
    rollback = {"at": at(2), "changes": {}, "rollback_of": BAD["at"]}
    assert pick_deploy([BAD, rollback], NOW) is None


def test_ignore_deploys_outside_the_window():
    assert pick_deploy([BAD], NOW, minutes=1) is None


def test_compute_rollback_restores_old_value():
    plan, _ = compute_rollback(BAD, {"LLM_TIMEOUT": "0.001", "LLM_MAX_RETRIES": "3"})
    assert plan["config"] == {"LLM_TIMEOUT": "5", "LLM_MAX_RETRIES": "3"}
    assert plan["undo"] == {"LLM_TIMEOUT": {"from": "0.001", "to": "5"}}


def test_compute_rollback_is_safe_to_repeat():
    plan, _ = compute_rollback(BAD, {"LLM_TIMEOUT": "5"})       # already rolled back
    assert plan["undo"] == {}


def test_refuse_if_someone_changed_it_again():
    plan, why = compute_rollback(BAD, {"LLM_TIMEOUT": "10"})
    assert plan is None and "changed again" in why