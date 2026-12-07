"""Diagnose source writeback using checked metadata rather than solver output."""

from collections import Counter
import re


OBSERVATION_SCHEMA = "personal-memory/writeback-observation/v1"
DIAGNOSIS_SCHEMA = "personal-memory/writeback-diagnosis/v1"
SUMMARY_SCHEMA = "personal-memory/writeback-summary/v1"
CONDITIONS = {"ACQUIRE_FRESH_HISTORY", "WITH_HISTORY", "NO_HISTORY"}
_CODE = re.compile(r"[a-z][a-z0-9_]{0,95}\Z")
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_RESPONSE_FAILURES = {
    "unexpected_terminal_order", "unexpected_tool_activity", "reply_missing_or_ambiguous",
    "not_completed",
}
_MALFORMED_RESPONSES = {"invalid_json", "reply_exceeds_limit"}


def _object(value, fields, label):
    if type(value) is not dict or value.keys() != fields:
        raise ValueError(f"{label} requires its declared fields")


def _flag(value):
    if value is not None and type(value) is not bool:
        raise ValueError("writeback flags must be booleans or null")


def _code(value):
    if value is not None and (type(value) is not str or not _CODE.fullmatch(value)):
        raise ValueError("writeback observations accept bounded reason codes")


def _valid_sha256(value):
    return type(value) is str and _SHA256.fullmatch(value) is not None


def _validate(observation):
    _object(observation, {
        "schema", "task_id", "attempt_state", "writeback_enabled", "source_stop",
        "formal", "capture", "admission", "persistence",
    }, "writeback observation")
    if observation["schema"] != OBSERVATION_SCHEMA:
        raise ValueError("unsupported writeback observation schema")
    task = observation["task_id"]
    if (type(task) is not str or not task.strip() or len(task) > 512
            or not task.isprintable()):
        raise ValueError("writeback observation requires a bounded task identity")
    attempt = observation["attempt_state"]
    if attempt not in ("not_started", "unverified", "closed"):
        raise ValueError("unsupported source attempt state")
    _flag(observation["writeback_enabled"])
    _code(observation["source_stop"])
    formal, capture, admission, persistence = (
        observation[name] for name in ("formal", "capture", "admission", "persistence")
    )
    if attempt != "closed" and any(value is not None for value in (
        formal, capture, admission, persistence, observation["source_stop"],
    )):
        raise ValueError("source stages require a closed attempt")
    if formal is not None:
        fields = {"target", "regression", "owned_absence"}
        _object(formal, fields, "formal score")
        for name in fields:
            _flag(formal[name])
    if capture is not None:
        flags = {"completed", "stdin_submitted", "owned_absence", "candidate_unchanged"}
        _object(capture, flags | {"response_status", "stop_cause"}, "capture terminal")
        for name in flags:
            _flag(capture[name])
        _code(capture["response_status"])
        _code(capture["stop_cause"])
    if admission is not None:
        _object(admission, {"status", "reason", "card_sha256"}, "capture admission")
        _code(admission["reason"])
        if admission["status"] == "admitted":
            if not _valid_sha256(admission["card_sha256"]):
                raise ValueError("admitted card requires its content SHA-256")
        elif admission["status"] != "abstained" or admission["card_sha256"] is not None:
            raise ValueError("invalid admission outcome")
    if persistence is not None:
        _object(persistence, {"status", "card_sha256", "evidence_kind"}, "card persistence")
        status = persistence["status"]
        _code(persistence["evidence_kind"])
        if status in ("recorded", "verified"):
            if not _valid_sha256(persistence["card_sha256"]) or persistence["evidence_kind"] is None:
                raise ValueError("positive persistence requires a card SHA-256 and evidence kind")
        elif status not in ("missing", "unknown", "failed") or persistence["card_sha256"] is not None:
            raise ValueError("invalid persistence outcome")


def diagnose_writeback(observation: dict) -> dict:
    """Locate the first evidenced source-writeback bottleneck. Never authorize a retry."""
    _validate(observation)
    formal, capture, admission, persistence = (
        observation[name] for name in ("formal", "capture", "admission", "persistence")
    )
    gate = bool(
        observation["attempt_state"] == "closed" and observation["writeback_enabled"] is True
        and formal and formal["target"] is formal["regression"] is formal["owned_absence"] is True
    )

    def finding(stage, reason, next_action, *, detail=None, quality_review=False):
        return {
            "schema": DIAGNOSIS_SCHEMA,
            "task_id": observation["task_id"],
            "stage": stage,
            "reason": reason,
            "detail_code": detail,
            "next_action": next_action,
            "source_stop": observation["source_stop"],
            "target": formal["target"] if formal else None,
            "regression": formal["regression"] if formal else None,
            "capture_gate_proven": gate,
            "capture_observed": capture is not None,
            "capture_quality_review_eligible": quality_review,
        }

    if observation["attempt_state"] == "not_started":
        return finding("source", "source_not_started", "await_source_evidence")
    if observation["attempt_state"] == "unverified":
        return finding("source", "source_evidence_unknown", "inspect_source_evidence")
    if observation["writeback_enabled"] is False:
        return finding("source", "writeback_disabled", "none")
    if observation["writeback_enabled"] is None:
        return finding("source", "writeback_policy_unknown", "inspect_source_evidence")
    if formal is None or formal["target"] is None:
        return finding("source_score", "target_unknown", "inspect_source_evidence")
    if formal["target"] is False:
        return finding("source_score", "target_failed", "review_source_task")
    if formal["regression"] is None:
        return finding("source_score", "regression_unknown", "inspect_source_evidence")
    if formal["regression"] is False:
        return finding("source_score", "regression_failed", "review_source_task")
    if formal["owned_absence"] is not True:
        return finding("source_integrity", "cleanup_missing", "verify_source_cleanup")
    if capture is None:
        return finding("capture", "capture_not_started", "inspect_capture_invocation")
    if capture["owned_absence"] is not True:
        return finding("capture_integrity", "cleanup_missing", "verify_capture_cleanup")
    if capture["candidate_unchanged"] is False:
        return finding("capture_integrity", "capture_changed_candidate", "review_capture_integrity")
    if capture["candidate_unchanged"] is None:
        return finding("capture_integrity", "capture_integrity_unknown", "inspect_capture_evidence")

    response, stop = capture["response_status"], capture["stop_cause"]
    if stop or capture["completed"] is False or capture["stdin_submitted"] is False or response in _RESPONSE_FAILURES:
        return finding("capture", "capture_transport_failed", "review_capture_transport", detail=stop or response)
    if capture["completed"] is None or capture["stdin_submitted"] is None:
        return finding("capture", "capture_evidence_unknown", "inspect_capture_evidence")
    if response in _MALFORMED_RESPONSES:
        return finding("capture", "capture_malformed", "review_capture_quality", detail=response, quality_review=True)
    if response != "json_object":
        return finding("capture", "capture_evidence_unknown", "inspect_capture_evidence", detail=response)
    if admission is None:
        return finding("admission", "admission_evidence_unknown", "inspect_admission_evidence")
    if admission["status"] == "abstained":
        reason = admission["reason"]
        if reason == "capture_insufficient_evidence":
            return finding("admission", "capture_abstained", "record_abstention", detail=reason)
        review = reason in ("capture_invalid_v2", "capture_exceeds_existing_file_limit")
        return finding("admission", "admission_rejected",
                       "review_capture_quality" if review else "inspect_admission_evidence",
                       detail=reason, quality_review=review)
    if persistence is None or persistence["status"] in ("missing", "unknown"):
        return finding("persistence", "persist_missing", "verify_card_persistence")
    if persistence["status"] == "failed":
        return finding("persistence", "persist_failed", "review_storage_failure", detail=persistence["evidence_kind"])
    if persistence["card_sha256"] != admission["card_sha256"]:
        return finding("persistence", "persist_evidence_conflict", "verify_card_persistence")
    return finding("persistence", "written", "none", detail=persistence["evidence_kind"])


def from_history_result(result: dict | None, *, task_id: str, condition: str, not_started: bool = False) -> dict:
    """Project a checked external-history result to the common metadata schema.

    A persisted-card marker in a sealed result is journal evidence. This adapter
    does not open the card file or attest to independent storage readback.
    """
    if type(condition) is not str or condition not in CONDITIONS or type(not_started) is not bool:
        raise ValueError("invalid history condition or registration claim")
    if result is not None and (type(result) is not dict or not_started):
        raise ValueError("an unstarted source cannot have a result")
    observation = {
        "schema": OBSERVATION_SCHEMA, "task_id": task_id,
        "attempt_state": "not_started" if not_started else "unverified",
        "writeback_enabled": condition == "ACQUIRE_FRESH_HISTORY",
        "source_stop": None, "formal": None, "capture": None, "admission": None, "persistence": None,
    }
    if result is not None:
        required = {"formal", "roles", "stop", "capture_unchanged", "admission", "written_card"}
        if not required <= result.keys() or type(result["roles"]) is not dict:
            raise ValueError("history result lacks writeback metadata")
        formal, raw_capture = result["formal"], result["roles"].get("capture")
        raw_admission, written = result["admission"], result["written_card"]
        if any(value is not None and type(value) is not dict for value in (formal, raw_capture, raw_admission, written)):
            raise ValueError("invalid history result writeback stage")
        observation.update(attempt_state="closed", source_stop=result["stop"])
        if formal is not None:
            observation["formal"] = {key: formal.get(key) for key in ("target", "regression", "owned_absence")}
        if raw_capture is not None:
            observation["capture"] = {
                "completed": raw_capture.get("completed"),
                "stdin_submitted": raw_capture.get("stdin_submitted"),
                "owned_absence": raw_capture.get("owned_process_group_absent"),
                "candidate_unchanged": result["capture_unchanged"],
                "response_status": raw_capture.get("response_status"),
                "stop_cause": raw_capture.get("stop_cause"),
            }
        if raw_admission is not None:
            observation["admission"] = {key: raw_admission.get(key) for key in ("status", "reason", "card_sha256")}
        if written is not None:
            if written.get("instance_id") != task_id:
                raise ValueError("written card has a different source task")
            observation["persistence"] = {
                "status": "recorded", "card_sha256": written.get("card_sha256"),
                "evidence_kind": "recorded_history_result",
            }
    _validate(observation)
    return observation


def summarize_writeback(observations) -> dict:
    """Count observations by evidence and denominator without changing eligibility."""
    counts = Counter()
    reasons = Counter()
    stages = Counter()
    for observation in observations:
        item = diagnose_writeback(observation)
        counts["observations"] += 1
        counts["capture_gate_proven"] += item["capture_gate_proven"]
        counts["capture_observed"] += item["capture_observed"]
        counts["capture_quality_review_eligible"] += item["capture_quality_review_eligible"]
        stages[item["stage"]] += 1
        reasons[item["reason"]] += 1
    return {
        "schema": SUMMARY_SCHEMA,
        "observations": counts["observations"],
        "capture_gate_proven": counts["capture_gate_proven"],
        "capture_observed": counts["capture_observed"],
        "capture_quality_review_eligible": counts["capture_quality_review_eligible"],
        "written": reasons["written"],
        "reason_counts": dict(sorted(reasons.items())),
        "stage_counts": dict(sorted(stages.items())),
    }
