from copy import deepcopy
import json

import pytest

from tools.personal_memory.lifecycle import (
    OBSERVATION_SCHEMA,
    diagnose_writeback,
    from_history_result,
    summarize_writeback,
)


CARD = "a" * 64
TASK = "test__repository-3"
SOURCE = "ACQUIRE_FRESH_HISTORY"


@pytest.fixture
def captured():
    return {
        "schema": OBSERVATION_SCHEMA,
        "task_id": TASK,
        "attempt_state": "closed",
        "writeback_enabled": True,
        "source_stop": None,
        "formal": {"target": True, "regression": True, "owned_absence": True},
        "capture": {"completed": True, "stdin_submitted": True, "owned_absence": True,
                    "candidate_unchanged": True, "response_status": "json_object", "stop_cause": None},
        "admission": {"status": "admitted", "reason": "source_validated_capture", "card_sha256": CARD},
        "persistence": {"status": "verified", "card_sha256": CARD, "evidence_kind": "storage_readback"},
    }


@pytest.mark.parametrize(
    "target, regression, reason",
    [(False, None, "target_failed"), (None, True, "target_unknown"),
     (True, False, "regression_failed"), (True, None, "regression_unknown")],
)
def test_source_scores_are_the_gate_even_when_downstream_metadata_exists(captured, target, regression, reason):
    captured["formal"].update(target=target, regression=regression)
    result = diagnose_writeback(captured)
    assert result["reason"] == reason
    assert result["stage"] == "source_score"
    assert (result["target"], result["regression"]) == (target, regression)
    assert result["capture_gate_proven"] is result["capture_quality_review_eligible"] is False
    assert result["next_action"] in ("review_source_task", "inspect_source_evidence")


def test_observed_unstarted_is_distinct_from_missing_result():
    unstarted = from_history_result(None, task_id=TASK, condition=SOURCE, not_started=True)
    absent = from_history_result(None, task_id=TASK, condition=SOURCE)
    assert diagnose_writeback(unstarted)["reason"] == "source_not_started"
    assert diagnose_writeback(absent)["reason"] == "source_evidence_unknown"


def test_capture_absence_after_a_closed_dual_pass_has_its_own_state(captured):
    captured.update(capture=None, admission=None, persistence=None)
    finding = diagnose_writeback(captured)
    assert finding["reason"] == "capture_not_started"
    assert finding["capture_gate_proven"]
    assert not finding["capture_observed"]
    assert not finding["capture_quality_review_eligible"]


@pytest.mark.parametrize("stage", ["formal", "capture"])
def test_cleanup_must_be_proven_before_assessing_capture_quality(captured, stage):
    captured[stage]["owned_absence"] = None
    finding = diagnose_writeback(captured)
    assert finding["reason"] == "cleanup_missing"
    assert finding["stage"] == ("source_integrity" if stage == "formal" else "capture_integrity")
    assert not finding["capture_quality_review_eligible"]


def test_capture_integrity_overrides_otherwise_valid_card(captured):
    captured["capture"]["candidate_unchanged"] = False
    finding = diagnose_writeback(captured)
    assert finding["reason"] == "capture_changed_candidate"
    assert finding["next_action"] == "review_capture_integrity"


@pytest.mark.parametrize(
    "completed, response, stop, reason, review",
    [(False, "not_completed", "provider_credit_exhausted", "capture_transport_failed", False),
     (False, "not_completed", "deadline", "capture_transport_failed", False),
     (True, "unexpected_terminal_order", None, "capture_transport_failed", False),
     (True, "invalid_json", None, "capture_malformed", True),
     (True, "reply_exceeds_limit", None, "capture_malformed", True),
     (True, None, None, "capture_evidence_unknown", False)],
)
def test_transport_evidence_and_content_failures_remain_separate(captured, completed, response, stop, reason, review):
    captured.update(admission=None, persistence=None)
    captured["capture"].update(completed=completed, response_status=response, stop_cause=stop)
    decision = diagnose_writeback(captured)
    assert decision["reason"] == reason
    assert decision["capture_quality_review_eligible"] is review


def test_legacy_schema_rejection_does_not_invent_intentional_abstention(captured):
    captured.update(admission={"status": "abstained", "reason": "capture_invalid_v2", "card_sha256": None},
                    persistence=None)
    decision = diagnose_writeback(captured)
    assert (decision["reason"], decision["detail_code"]) == ("admission_rejected", "capture_invalid_v2")
    assert decision["capture_quality_review_eligible"]
    captured["admission"]["reason"] = "capture_insufficient_evidence"
    decision = diagnose_writeback(captured)
    assert decision["reason"] == "capture_abstained"
    assert not decision["capture_quality_review_eligible"]


@pytest.mark.parametrize(
    "persistence, reason",
    [(None, "persist_missing"),
     ({"status": "unknown", "card_sha256": None, "evidence_kind": None}, "persist_missing"),
     ({"status": "failed", "card_sha256": None, "evidence_kind": "write_error"}, "persist_failed"),
     ({"status": "verified", "card_sha256": "b" * 64, "evidence_kind": "storage_readback"}, "persist_evidence_conflict"),
     ({"status": "verified", "card_sha256": CARD, "evidence_kind": "storage_readback"}, "written")],
)
def test_only_matching_persistence_evidence_reports_written(captured, persistence, reason):
    captured["persistence"] = persistence
    assert diagnose_writeback(captured)["reason"] == reason


def test_history_projection_keeps_only_payload_free_fields():
    result = {
        "formal": {"target": True, "regression": True, "owned_absence": True, "fixture_private": "not exported"},
        "roles": {"capture": {"completed": True, "stdin_submitted": True, "owned_process_group_absent": True,
                             "response_status": "json_object", "stop_cause": None, "stdout": "not exported"}},
        "stop": None, "capture_unchanged": True,
        "admission": {"status": "admitted", "reason": "source_validated_capture", "card_sha256": CARD,
                      "lesson_text": "not exported"},
        "written_card": {"instance_id": TASK, "card_sha256": CARD, "lesson_text": "not exported"},
    }
    observation = from_history_result(result, task_id=TASK, condition=SOURCE)
    assert "not exported" not in json.dumps(observation)
    assert diagnose_writeback(observation)["detail_code"] == "recorded_history_result"
    assert diagnose_writeback(observation)["reason"] == "written"
    result["written_card"]["instance_id"] = "other_task"
    with pytest.raises(ValueError):
        from_history_result(result, task_id=TASK, condition=SOURCE)


def test_fully_closed_paired_target_is_ineligible_without_relaxing_source_gate(captured):
    captured.update(writeback_enabled=False, capture=None, admission=None, persistence=None)
    assert diagnose_writeback(captured)["reason"] == "writeback_disabled"


@pytest.mark.parametrize("change", [{"schema": "old"}, {"extra": "unvalidated"}, {"attempt_state": "running"}])
def test_observation_requires_declared_fields_and_version(captured, change):
    with pytest.raises(ValueError):
        diagnose_writeback({**captured, **change})


def test_boolean_gates_require_exact_booleans(captured):
    captured["formal"]["target"] = 1
    with pytest.raises(ValueError):
        diagnose_writeback(captured)


def test_aggregate_uses_eligible_capture_denominator(captured):
    failed = deepcopy(captured)
    failed.update(capture=None, admission=None, persistence=None)
    failed["formal"]["target"] = False
    malformed = deepcopy(captured)
    malformed.update(admission=None, persistence=None)
    malformed["capture"]["response_status"] = "invalid_json"
    summary = summarize_writeback(iter((captured, failed, malformed)))
    assert summary["observations"] == 3
    assert summary["capture_gate_proven"] == summary["capture_observed"] == 2
    assert summary["written"] == summary["capture_quality_review_eligible"] == 1
    assert summary["reason_counts"] == {"capture_malformed": 1, "target_failed": 1, "written": 1}
