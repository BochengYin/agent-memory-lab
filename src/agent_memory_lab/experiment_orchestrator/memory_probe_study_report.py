"""Read-only, coverage-aware reporting for separately frozen probe campaigns.

Campaigns are never pooled or paired with one another. In particular, a failed
calibration is not substituted for a formal baseline. This module reads only
structured artifacts, never private test contents or provider payloads. Memory
prose is not emitted. Run it after experiments, or during a dated snapshot.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import re

from agent_memory_lab.experiment_orchestrator.memory_probe_study import canonical_hash
from agent_memory_lab.experiment_orchestrator.memory_probe_memory import read_memory_card

REPORT_SCHEMA = "memory-probe-v2.campaign-report/v1"
_KINDS = {"formal", "calibration", "external-validation"}
_HEX = re.compile(r"[0-9a-f]{64}\Z")
_IDENTITY = ("scenario_id", "task_id", "arm", "dataset", "repetition", "position", "checkpoint")
_COST_ROLES = ("source_solver", "reader_solver", "online_solver", "writer_capture",
               "writer_transform", "evaluation", "cleanup", "setup")
_TOKEN_FIELDS = ("input_tokens", "output_tokens", "model_request_count", "inference_request_count",
                 "cached_input_tokens", "reasoning_tokens")
_NOT_STARTED = {"not_started", "source_unavailable"}
_TIMING_ARMS = {"task_start", "before_public_check", "after_public_check_failure"}


@dataclass(frozen=True)
class CampaignSpec:
    label: str
    path: Path
    kind: str = "formal"

    def __post_init__(self):
        if not self.label.strip() or self.kind not in _KINDS:
            raise ValueError("campaign label and kind are required")


def _number(value):
    return value if type(value) in (int, float) and math.isfinite(value) and value >= 0 else None


def _bool(value):
    return value if type(value) is bool else None


def _read(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def _inside(root: Path, relative: str) -> Path:
    if not isinstance(relative, str) or not relative or Path(relative).is_absolute():
        raise ValueError("artifact path must be relative")
    candidate = root / relative
    resolved = candidate.resolve()
    if not resolved.is_relative_to(root) or any(part == ".." for part in Path(relative).parts):
        raise ValueError("artifact path escapes campaign")
    if candidate.is_symlink():
        raise ValueError("artifact path cannot be a symlink")
    return resolved


def _metric(values: list, *, unit: str) -> dict:
    known = [value for value in values if _number(value) is not None]
    complete = len(known) == len(values)
    return {"known_sum": sum(known), "known_count": len(known),
            "unknown_count": len(values) - len(known), "complete": complete,
            "total": sum(known) if complete else None, "unit": unit}


def _all_proven(values: list[bool | None]):
    if not values:
        return None
    if False in values:
        return False
    return True if all(value is True for value in values) else None


def _issue(issues: list, code: str, **context):
    issues.append({"code": code, **context})


def _telemetry(root: Path, relative: str, issues: list) -> dict | None:
    try:
        path = _inside(root, relative)
        if not path.exists():
            return None
        value = _read(path)
        if not isinstance(value, dict):
            raise ValueError("telemetry must be an object")
        return value
    except (OSError, ValueError, TypeError) as error:
        _issue(issues, "telemetry_invalid", path=relative, error_type=type(error).__name__)
        return None


def _phase_coverage(row: dict, telemetry: dict | None) -> dict:
    """Lower bounds on executed phases, including work lost before phase_result.

    Counts are inferred only from the task's terminal phase and submitted
    candidates. They are not durations and do not fill missing gateway counters.
    """
    if row.get("status") in _NOT_STARTED:
        return {"observed": {}, "minimum_expected": {}, "missing": {}, "terminal_phase": None}
    observation = telemetry or {}
    phases = [phase for phase in observation.get("phases", []) if isinstance(phase, dict)]
    counts = Counter(phase.get("stage") for phase in phases)
    attempts = [attempt for attempt in observation.get("attempts", []) if isinstance(attempt, dict)]
    terminal = observation.get("terminal_phase") or row.get("terminal_phase")
    if terminal not in {"setup", "diagnostic", "evaluation", "capture", "capture_validation", "close"}:
        terminal = {"setup_failed": "setup", "diagnostic_failed": "diagnostic",
                    "evaluation_failed": "evaluation", "evaluator_infrastructure_failed": "evaluation",
                    "capture_failed": "capture", "capture_validation_failed": "capture_validation",
                    "close_failed": "close"}.get(row.get("failure_reason"))
    if terminal is None:
        for frame in observation.get("exception_frames", []):
            if not isinstance(frame, dict):
                continue
            inferred = {"start_diagnostic_operation": "diagnostic", "start_capture_operation": "capture",
                        "start_evaluation_operation": "evaluation"}.get(frame.get("function"))
            if inferred or frame.get("file") == "learning_diagnostic_supervisor.py":
                terminal = inferred or "diagnostic"
    expected = {"diagnostic": max(len(attempts), 0 if terminal == "setup" else 1),
                "evaluation": sum(bool(attempt.get("evaluation_id")) for attempt in attempts)}
    if terminal == "diagnostic" and (not attempts or all(attempt.get("evaluation_id") for attempt in attempts)):
        # Prior submitted/evaluated candidates belong to earlier attempts; the
        # terminal diagnostic started another solver phase even if not recorded.
        expected["diagnostic"] = len(attempts) + 1
    if terminal == "evaluation":
        expected["evaluation"] = max(1, len(attempts))
    if terminal in {"capture", "capture_validation"}:
        expected["capture"] = 1
    if (row.get("source") is True and attempts and attempts[-1].get("evaluation_id")
            and attempts[-1].get("target_passed") is True and attempts[-1].get("regression_passed") is True
            and attempts[-1].get("infrastructure_failure") is False):
        # A successful source evaluation enters capture. This remains evidence
        # of a possibly missing capture even if close failure overwrites reason.
        expected["capture"] = 1
    if terminal == "close" or observation.get("close_exception_frames") or observation.get("cleanup_proven") is True:
        expected["close"] = 1
    missing = {stage: count - counts[stage] for stage, count in expected.items() if count > counts[stage]}
    return {"observed": dict(counts), "minimum_expected": expected, "missing": missing,
            "terminal_phase": terminal}


def _model_usage(telemetry: dict | None, *, writer_observation=None, phase_coverage=None) -> list[dict]:
    usages = []
    for phase in (telemetry or {}).get("phases", []):
        if not isinstance(phase, dict) or phase.get("stage") not in {"diagnostic", "capture"}:
            continue
        gateway = phase.get("gateway_runtime") or {}
        result = phase.get("result")
        stale_possible = (result is not None and result != {
            "diagnostic": "CandidateCompleted", "capture": "LearningOperationCompleted"}[phase["stage"]])
        raw_usage = {key: _number(gateway.get(key)) for key in _TOKEN_FIELDS}
        usages.append({
            "phase": phase["stage"], "model": gateway.get("resolved_model_id"),
            "gateway_status": gateway.get("status", "unknown"),
            "effort": (gateway.get("parameters") or {}).get("reasoning_effort"),
            "usage_observation_status": "possibly_stale_noncompleted_phase" if stale_possible else "reported",
            "raw_reported_usage": raw_usage,
            **{key: None if stale_possible else value for key, value in raw_usage.items()},
        })
    # A writer's observation repeats gateway counters from its diagnostic phase.
    # Use it only when telemetry did not expose any model phase, never add twice.
    fallback = not usages and isinstance(writer_observation, dict) and bool(writer_observation)
    if fallback:
        usages.append({"phase": "writer-observation", "model": None, "effort": None,
                       "gateway_status": "writer-observation-fallback",
                       **{key: _number(writer_observation.get(key)) for key in _TOKEN_FIELDS}})
    for phase, count in (phase_coverage or {}).get("missing", {}).items():
        if phase not in {"diagnostic", "capture"}:
            continue
        # A writer observation can supply one diagnostic counter observation,
        # but cannot fill later missing phases or claim complete phase timing.
        remaining = count - int(fallback and phase == "diagnostic")
        for _ in range(remaining):
            usages.append({"phase": phase, "model": None, "effort": None,
                           "gateway_status": "unknown", "usage_observation_status": "phase_observation_missing",
                           **dict.fromkeys(_TOKEN_FIELDS)})
    return usages


def _costs(row: dict, telemetry: dict | None, *, independent_writer=False, phase_coverage=None) -> dict:
    started = row.get("status") not in _NOT_STARTED
    elapsed = _number(row.get("elapsed_seconds"))
    diagnostic_role = ("writer_transform" if independent_writer else
                       "source_solver" if row.get("arm") == "source" else
                       "online_solver" if row.get("source") is True else "reader_solver")
    values = {role: [] for role in _COST_ROLES}
    coverage = phase_coverage or _phase_coverage(row, telemetry)
    role_by_stage = {"diagnostic": diagnostic_role, "capture": "writer_capture",
                     "evaluation": "evaluation", "close": "cleanup", "setup": "setup"}
    unknown_phase_names = []
    observed_values = []
    for phase in (telemetry or {}).get("phases", []):
        if not isinstance(phase, dict):
            continue
        stage = phase.get("stage")
        role = role_by_stage.get(stage)
        seconds = _number(phase.get("elapsed_seconds"))
        observed_values.append(seconds)
        if role:
            values[role].append(seconds)
        else:
            unknown_phase_names.append(stage)
    for stage, count in coverage["missing"].items():
        if stage in role_by_stage:
            values[role_by_stage[stage]].extend([None] * count)
    phase_measurements = {}
    for role, samples in values.items():
        if samples:
            pass
        elif not started:
            samples = [0]
        elif role == "setup":
            # The wall-time residual also includes wrapper, serialization and
            # observation overhead, so it is not a measured setup duration.
            samples = [None]
        elif role == diagnostic_role:
            # An exception can escape the supervisor before phase_result is
            # recorded, after real solver time was already spent.
            samples = [None]
        elif telemetry is None and role in {diagnostic_role, "evaluation", "cleanup"}:
            samples = [None]
        elif telemetry is None and row.get("source") is True and role == "writer_capture":
            samples = [None]
        else:
            samples = [0]
        phase_measurements[role] = _metric(samples, unit="seconds")
    observed = _metric(observed_values, unit="seconds")
    residual = None
    if telemetry is not None and elapsed is not None and observed["total"] is not None and not coverage["missing"]:
        difference = elapsed - observed["total"]
        if difference >= -0.001:
            residual = max(0.0, difference)
    return {"cell_elapsed_seconds": elapsed,
            "phase_seconds": {role: value["total"] for role, value in phase_measurements.items()},
            "phase_measurements": phase_measurements, "phase_coverage": coverage,
            "other_overhead_residual_seconds": residual,
            "residual_is_measured_setup": False,
            "residual_may_include_unmeasured_solver": started and bool(coverage["missing"].get("diagnostic")),
            "residual_unknown_due_to_missing_phase": bool(coverage["missing"]) or observed["total"] is None,
            "unknown_phase_names": unknown_phase_names,
            "telemetry_present": telemetry is not None}


def _exposure(row: dict, telemetry: dict | None, issues: list, *, writer=False) -> dict:
    """Keep intervention validity separate from whether forwarding occurred.

    A controller can reject later history after earlier requests already carried
    memory. Conversely a failed observation is not evidence of no forwarding.
    The cell's legacy ``exposed`` field is intentionally not rewritten.
    """
    observation = telemetry or {}
    delivery = observation.get("delivery")
    delivery = delivery if isinstance(delivery, dict) else {}
    status = delivery.get("status")
    timing = (row.get("arm") in _TIMING_ARMS or row.get("stage") == "stage3-timing"
              or "timing" in delivery or "forwarded_injection_request_count" in delivery)
    evidence = {"actual_exposed": None, "delivery_classification": "unknown",
                "exposure_evidence_source": "unknown", "timing_intervention": timing and not writer,
                "raw_telemetry_exposed": observation.get("exposed"),
                "raw_telemetry_exposure_status": observation.get("exposure_status")}
    if writer:
        return {**evidence, "delivery_classification": "not_applicable"}
    if row.get("status") in _NOT_STARTED:
        return {**evidence, "delivery_classification": "not_started"}
    if timing:
        count = _number(delivery.get("forwarded_injection_request_count"))
        sequence = _number(delivery.get("first_exposure_request_sequence"))
        positive = delivery.get("exposed") is True or (count is not None and count > 0) or (
            sequence is not None and sequence > 0)
        negative = (delivery.get("exposed") is False or
                    (count == 0 and "first_exposure_request_sequence" in delivery
                     and delivery["first_exposure_request_sequence"] is None))
        conflict = positive and (delivery.get("exposed") is False or status in {"not_assigned", "not_triggered"})
        conflict = conflict or (status == "forwarded" and negative and not positive)
        if conflict:
            _issue(issues, "delivery_exposure_evidence_conflict", stage=row["stage"], cell_id=row["cell_id"])
        invalid = status == "intervention_error" or bool(delivery.get("error")) or conflict
        classification = ("invalid" if invalid else status if status in {
            "forwarded", "not_triggered", "not_assigned"} else "unknown")
        # Unknown/missing observations cannot certify a negative. Positive
        # forwarding evidence survives a later intervention/observation error.
        actual = True if positive else False if negative and classification != "unknown" else None
        return {**evidence, "actual_exposed": actual, "delivery_classification": classification,
                "exposure_evidence_source": "timing_delivery" if delivery else "unknown"}
    events = observation.get("events") or []
    confirmed = observation.get("exposed") is True or any(
        isinstance(event, dict) and event.get("event_type") == "memory_exposed" for event in events)
    if confirmed:
        return {**evidence, "actual_exposed": True, "delivery_classification": "forwarded",
                "exposure_evidence_source": "runtime_telemetry"}
    runtime_status = observation.get("exposure_status")
    if runtime_status in {"not_assigned", "not_triggered"}:
        return {**evidence, "actual_exposed": False, "delivery_classification": runtime_status,
                "exposure_evidence_source": "runtime_telemetry"}
    if runtime_status is not None:
        return evidence
    # Compatibility with older non-timing completed records only. Failed
    # records with a default false flag cannot establish lack of exposure.
    if row.get("status") == "completed" and type(row.get("exposed")) is bool:
        return {**evidence, "actual_exposed": row["exposed"],
                "delivery_classification": "forwarded" if row["exposed"] else "not_assigned",
                "exposure_evidence_source": "legacy_completed_cell"}
    return evidence


def _attempt_verdict(attempt: dict) -> dict:
    candidate_hash = attempt.get("candidate_snapshot_sha256")
    evaluated_hash = attempt.get("evaluated_snapshot_sha256")
    hashes_present = all(isinstance(value, str) and _HEX.fullmatch(value)
                         for value in (candidate_hash, evaluated_hash))
    reason = ("evaluation_missing" if not attempt.get("evaluation_id") else
              "evaluator_infrastructure_failure" if attempt.get("infrastructure_failure") is True else
              "evaluator_infrastructure_status_unknown" if attempt.get("infrastructure_failure") is not False else
              "verdict_unknown" if not all(type(attempt.get(key)) is bool
                                           for key in ("target_passed", "regression_passed")) else
              "snapshot_identity_unknown" if not hashes_present else
              "evaluated_snapshot_mismatch" if candidate_hash != evaluated_hash else None)
    return {"evaluable": reason is None, "exclusion_reason": reason,
            "attempt_id": attempt.get("attempt_id"), "evaluation_id": attempt.get("evaluation_id"),
            "candidate_snapshot_sha256": candidate_hash, "evaluated_snapshot_sha256": evaluated_hash,
            "target_pass": _bool(attempt.get("target_passed")),
            "regression_pass": _bool(attempt.get("regression_passed")),
            "infrastructure_failure": _bool(attempt.get("infrastructure_failure")),
            "evidence_source": "telemetry.attempts"}


def _last_candidate_patch(attempts: list[dict], *, writer=False) -> dict:
    # Never search backward for a convenient successful evaluated candidate.
    # A later candidate with a missing verdict makes the final patch unknown.
    if not attempts or writer:
        return {"evaluable": False, "exclusion_reason": "not_coding" if writer else "candidate_missing",
                "target_pass": None, "regression_pass": None, "candidate_count": len(attempts),
                "evidence_source": "telemetry.attempts"}
    return {**_attempt_verdict(attempts[-1]), "candidate_count": len(attempts)}


def _assigned_completion(row, telemetry, cleanup, exposure, coverage, *, writer=False):
    """Evidence for completion, including proved model-phase deadline failures."""
    unknown = {"safe_success": None, "classification": "unknown", "reason": "outcome_unobserved"}
    if writer:
        return {**unknown, "reason": "not_coding"}
    if cleanup is not True:
        return {**unknown, "reason": "cleanup_not_proven"}
    if row.get("status") == "completed" and all(type(row.get(key)) is bool
                                                 for key in ("target_pass", "regression_pass")):
        safe = row["target_pass"] and row["regression_pass"]
        return {"safe_success": safe, "classification": "safe_completed" if safe else "completed_unsuccessful",
                "reason": "completed_pipeline_verdict"}
    if row.get("status") != "timeout":
        return {**unknown, "reason": row.get("status", "unknown")}
    expected = {"diagnostic_failed": ("diagnostic", "DiagnosticStopped"),
                "capture_failed": ("capture", "LearningOperationStopped")}.get(row.get("failure_reason"))
    if expected is None:
        return {**unknown, "reason": "timeout_outside_model_phase"}
    observation = telemetry or {}
    phase_name, result_name = expected
    phases = [phase for phase in observation.get("phases", [])
              if isinstance(phase, dict) and phase.get("stage") == phase_name]
    last = phases[-1] if phases else {}
    if last.get("result") != result_name or coverage["missing"].get(phase_name):
        return {**unknown, "reason": "model_deadline_evidence_missing"}
    delivery = observation.get("delivery") or {}
    allowed_failure_types = {None, "NoneType"}
    if phase_name == "diagnostic":
        # Deadline cancellation sets the production operation's pause signal.
        # A fully sealed stop raises this exception too. Its close_error branch
        # has only partial evidence and cannot prove REVOKE, so it cannot yield
        # the DiagnosticStopped result required above. The exception name alone
        # is never enough: typed stop, cleanup and all other guards still apply.
        allowed_failure_types.add("AgentPhasePauseRequested")
    contradictory = (bool(observation.get("exception_type") or observation.get("exception_frames"))
                     or observation.get("diagnostic_failure_type") not in allowed_failure_types
                     or observation.get("infrastructure_failure") is True
                     or last.get("infrastructure_failure") is True
                     or bool(delivery.get("error") or delivery.get("observation_error"))
                     or exposure["delivery_classification"] == "invalid"
                     or (exposure["timing_intervention"] and exposure["delivery_classification"] == "unknown"))
    # Newer telemetry may add richer stop evidence. Contradictions override the
    # type name; old telemetry is not required to have these additional fields.
    if "stop_reason" in last and last["stop_reason"] not in {"absolute_timeout", "no_progress_timeout"}:
        contradictory = True
    for name in ("lifecycle", "stop_lifecycle"):
        if name in last and (not isinstance(last[name], dict) or last[name].get("completed") is not True):
            contradictory = True
    if contradictory:
        return {**unknown, "reason": "contradictory_infrastructure_evidence"}
    return {"safe_success": False, "classification": "model_deadline_noncompletion",
            "reason": phase_name + "_deadline_with_cleanup_proven",
            "standard_stop_exception": observation.get("diagnostic_failure_type")
                if observation.get("diagnostic_failure_type") == "AgentPhasePauseRequested" else None}


def _record(root: Path, row: dict, issues: list, *, writer=False, telemetry_relative=None) -> dict:
    stage, cell_id = row["stage"], row["cell_id"]
    started = row.get("status") not in _NOT_STARTED
    relative = telemetry_relative or f"{stage}/work/{cell_id}/telemetry.json"
    telemetry = _telemetry(root, relative, issues) if started else None
    if started and telemetry is None:
        _issue(issues, "started_cell_telemetry_missing", stage=stage, cell_id=cell_id, path=relative)
    observed_cleanup = [_bool(value) for value in (
        row.get("cleanup_proven"), (telemetry or {}).get("cleanup_proven")) if type(value) is bool]
    if len(set(observed_cleanup)) > 1:
        _issue(issues, "cleanup_evidence_conflict", stage=stage, cell_id=cell_id)
    cleanup = _all_proven(observed_cleanup) if started else None
    observation = row.get("writer_observation") or {}
    sessions = {value for value in ((telemetry or {}).get("session_id"), observation.get("session_id"))
                if isinstance(value, str) and value}
    for attempt in (telemetry or {}).get("attempts", []):
        if isinstance(attempt, dict) and isinstance(attempt.get("agent_session_id"), str):
            sessions.add(attempt["agent_session_id"])
    if len(sessions) > 1:
        _issue(issues, "one_cell_multiple_session_ids", stage=stage, cell_id=cell_id,
               session_ids=sorted(sessions))
    attempts = [attempt for attempt in (telemetry or {}).get("attempts", []) if isinstance(attempt, dict)]
    evaluated_attempts = [attempt for attempt in attempts if _attempt_verdict(attempt)["evaluable"]]
    delivery = (telemetry or {}).get("delivery") or {}
    coverage = _phase_coverage(row, telemetry)
    exposure = _exposure(row, telemetry, issues, writer=writer)
    bank = row.get("bank") or {}
    record = {key: row.get(key) for key in (
        "stage", "cell_id", "run_id", "scenario_id", "task_id", "dataset", "arm", "family",
        "relation", "scope", "repetition", "position", "checkpoint", "status", "source",
        "target_pass", "regression_pass", "exposed", "failure_reason", "memory_content_sha256",
        "memory_proxy_tokens", "bank_before_sha256", "bank_after_sha256",
        "assignment_state", "recorded_status",
    )}
    record.update(started=started, coding_metrics=not writer,
                  cleanup_proven=cleanup, session_ids=sorted(sessions),
                  fresh_session_observed=len(sessions) == 1 if started and sessions else None,
                  telemetry_path=relative, costs=_costs(row, telemetry, independent_writer=writer,
                                                       phase_coverage=coverage),
                  model_usage=_model_usage(telemetry, writer_observation=observation if writer else None,
                                           phase_coverage=coverage),
                  formal_submission_count=sum(bool(attempt.get("evaluation_id")) for attempt in attempts)
                                          if telemetry is not None else None,
                  evaluated_attempt_regressions=sum(attempt["regression_passed"] is False
                                                    for attempt in evaluated_attempts),
                  evaluated_attempt_count=len(evaluated_attempts),
                  last_candidate_patch=_last_candidate_patch(attempts, writer=writer),
                  assigned_completion=_assigned_completion(row, telemetry, cleanup, exposure, coverage, writer=writer),
                  **exposure,
                  bank={key: bank.get(key) for key in (
                      "stored_entries", "eligible_entries", "selected_entries", "proxy_tokens",
                      "ineligible_entries", "capacity_excluded_entries", "selected_ids", "content_sha256",
                  )} if bank else None,
                  delivery={key: delivery.get(key) for key in (
                      "schema_version", "status", "assigned", "exposed", "timing", "operation_id",
                      "pending_marker_count", "executed_marker_count", "failure_marker_count",
                      "observed_request_count", "forwarded_injection_request_count",
                      "first_exposure_request_sequence", "error", "observation_error",
                      "application_status", "marker_source", "injection_channel",
                  )} if delivery else None,
                  runtime_provenance={key: (telemetry or {}).get("provenance", {}).get(key) for key in (
                      "agent_image", "catalog_sha256", "scenario_content_sha256",
                      "requested_model_id", "resolved_model_id", "source_or_reader_effort", "writer_effort",
                  )})
    if row.get("memory_file"):
        try:
            _inside(root, row["memory_file"])
            memory = read_memory_card(root, row["memory_file"])
            record["emitted_memory"] = {"memory_id": memory.memory_id,
                                         "source_task_id": memory.source_task_id,
                                         "source_revision": memory.source_revision,
                                         "content_sha256": memory.content_sha256}
        except (OSError, ValueError, TypeError, KeyError) as error:
            _issue(issues, "emitted_memory_unreadable", stage=stage, cell_id=cell_id,
                   error_type=type(error).__name__)
    return record


def _load_assignments(root: Path, issues: list) -> tuple[list[dict], list[dict]]:
    assignments, plans = [], []
    for path in sorted(root.glob("*/plan.json")):
        relative = path.relative_to(root).as_posix()
        try:
            document = _read(_inside(root, relative))
            config = document["config"]
            seal = document["sha256"]
            valid = canonical_hash(config) == seal
            if not valid:
                _issue(issues, "stage_plan_seal_mismatch", path=relative)
            stage = config["stage"]
            if stage != path.parent.name:
                _issue(issues, "stage_plan_directory_mismatch", path=relative, stage=stage)
            for row in config["assignments"]:
                assignments.append({**row, "stage": stage,
                                    "assignment_state": "sealed" if valid else "invalid_seal"})
            plans.append({"stage": stage, "path": relative, "sha256": seal, "seal_valid": valid,
                          "assigned": len(config["assignments"]), "budget": config.get("budget"),
                          "image": config.get("image"), "notes": config.get("notes", {}),
                          "task_commitments": config.get("task_commitments"),
                          "model_runtime": config.get("model_runtime"),
                          "tokenizer_lock": config.get("tokenizer_lock"),
                          "gateway_profile_sha256": config.get("base_gateway_profile_sha256")})
        except (OSError, ValueError, KeyError, TypeError) as error:
            _issue(issues, "stage_plan_invalid", path=relative, error_type=type(error).__name__)
    return assignments, plans


def _load_writer_records(root: Path, issues: list) -> tuple[list[dict], list[dict]]:
    records, reports = [], []
    for path in sorted(root.glob("*/*/writer-report.json")):
        relative = path.relative_to(root).as_posix()
        try:
            document = _read(_inside(root, relative))
            family = path.parent.name
            stage = path.parent.parent.name
            reports.append({"path": relative, "stage": stage, "family": family,
                            "complete": _bool(document.get("complete")),
                            "source_memory_sha256": document.get("source_memory_sha256"),
                            "source_evidence_sha256": document.get("source_evidence_sha256"),
                            "source_record_scope": document.get("source_record_scope"),
                            "elapsed_seconds": _number(document.get("elapsed_seconds"))})
            for variant in document["variants"]:
                name = variant["variant"]
                row = {"stage": stage, "cell_id": f"{family}/{name}", "task_id": "writer-" + name,
                       "dataset": "source-memory-writing", "arm": name, "family": family,
                       "status": variant.get("status", "unknown"), "source": False,
                       "elapsed_seconds": variant.get("elapsed_seconds"),
                       "cleanup_proven": variant.get("cleanup_proven"),
                       "failure_reason": variant.get("failure_reason"),
                       "writer_observation": variant.get("observation") or {}}
                record = _record(root, row, issues, writer=True,
                    telemetry_relative=f"{stage}/{family}/work/{name}/telemetry.json")
                record["writer_result"] = {
                    "variant": name, "effort": variant.get("effort"),
                    "body_sha256": row["writer_observation"].get("body_sha256"),
                    "proxy_tokens": row["writer_observation"].get("proxy_tokens"),
                    "semantic_faithfulness": row["writer_observation"].get("semantic_faithfulness", "unknown"),
                    "source_evidence_unchanged": row["writer_observation"].get("source_evidence_unchanged"),
                }
                records.append(record)
        except (OSError, ValueError, KeyError, TypeError) as error:
            _issue(issues, "writer_report_invalid", path=relative, error_type=type(error).__name__)
    return records, reports


def _evaluable(row):
    return row.get("status") == "completed" and all(type(row.get(key)) is bool
                                                   for key in ("target_pass", "regression_pass"))


def _safe(row):
    return row.get("target_pass") is True and row.get("regression_pass") is True


def _patch_evaluable(row):
    return (row.get("status") not in {"assignment_mismatch", "provenance_mismatch"}
            and row.get("last_candidate_patch", {}).get("evaluable") is True)


def _patch_safe(row):
    return _safe(row.get("last_candidate_patch", {}))


def _exposure_counts(rows: list[dict], field: str) -> dict:
    return {"confirmed": sum(row.get(field) is True for row in rows),
            "not_exposed": sum(row.get(field) is False for row in rows),
            "unknown": sum(type(row.get(field)) is not bool for row in rows)}


def _completion_value(row):
    if row is None or row.get("status") in {"assignment_mismatch", "provenance_mismatch"}:
        return None
    return row["assigned_completion"]["safe_success"]


def _pair_key(row):
    return (row["stage"], row["dataset"], row.get("scenario_id"), row.get("task_id"),
            row.get("repetition") or 1, row.get("position") or 0, bool(row.get("checkpoint")))


def _effectiveness(records: list[dict], issues: list) -> tuple[list[dict], list[dict]]:
    records = [row for row in records if row.get("assignment_state") == "sealed"]
    groups = defaultdict(list)
    for row in records:
        groups[(row["stage"], row["dataset"], row["arm"], bool(row.get("checkpoint")))].append(row)
    summaries = []
    for (stage, dataset, arm, checkpoint), rows in sorted(groups.items()):
        valid = [row for row in rows if _evaluable(row)]
        counts = Counter(row.get("status", "unknown") for row in rows)
        target = sum(row["target_pass"] for row in valid)
        regression = sum(not row["regression_pass"] for row in valid)
        safe = sum(_safe(row) for row in valid)
        patch_valid = [row for row in rows if _patch_evaluable(row)]
        patch_target = sum(row["last_candidate_patch"]["target_pass"] for row in patch_valid)
        patch_regression = sum(not row["last_candidate_patch"]["regression_pass"] for row in patch_valid)
        patch_safe = sum(_patch_safe(row) for row in patch_valid)
        completion = [_completion_value(row) for row in rows]
        successes = sum(value is True for value in completion)
        failures = sum(value is False for value in completion)
        known = successes + failures
        summaries.append({"stage": stage, "dataset": dataset, "arm": arm, "checkpoint": checkpoint,
            "assigned": len(rows), "evaluable": len(valid), "unevaluable": len(rows) - len(valid),
            "completed_with_unknown_verdict": sum(row.get("status") == "completed" and not _evaluable(row)
                                                  for row in rows),
            "status_counts": dict(sorted(counts.items())), "target_pass_count": target,
            "top_level_verdict_scope": "Completed pipeline cells only; independent final patch metrics are in patch_quality.",
            "target_pass_rate_evaluable": target / len(valid) if valid else None,
            "regression_pass_count": len(valid) - regression, "patch_regression_count": regression,
            "patch_regression_rate_evaluable": regression / len(valid) if valid else None,
            "safe_success_count": safe, "safe_success_rate_evaluable": safe / len(valid) if valid else None,
            "safe_success_rate_assigned": safe / len(rows) if rows else None,
            "assigned_completion": {"assigned": len(rows), "known_outcomes": known,
                "safe_success_count": successes, "known_failure_count": failures,
                "unknown_outcomes": len(rows) - known,
                "safe_success_rate_known_outcomes": successes / known if known else None,
                "safe_success_rate_assigned": successes / len(rows) if known == len(rows) else None,
                "safe_success_rate_bounds_assigned": [successes / len(rows), (len(rows) - failures) / len(rows)],
                "model_deadline_noncompletion_count": sum(
                    _completion_value(row) is False and row["assigned_completion"]["classification"] == "model_deadline_noncompletion"
                    for row in rows),
                "scope": "Completed verdicts plus proved model-phase deadline noncompletion with cleanup; infrastructure and missing outcomes stay unknown."},
            "patch_quality": {"assigned": len(rows), "evaluable": len(patch_valid),
                "missing_or_invalid": len(rows) - len(patch_valid),
                "target_pass_count": patch_target, "regression_pass_count": len(patch_valid) - patch_regression,
                "patch_regression_count": patch_regression,
                "patch_regression_rate_evaluable": patch_regression / len(patch_valid) if patch_valid else None,
                "safe_patch_count": patch_safe,
                "safe_patch_rate_evaluable": patch_safe / len(patch_valid) if patch_valid else None,
                "safe_patch_rate_assigned": patch_safe / len(rows) if rows else None,
                "recovered_from_noncompleted_cells": sum(row["status"] != "completed" for row in patch_valid),
                "scope": "Last submitted candidate with authoritative evaluator evidence, independent of capture/cleanup completion."},
            "exposure_counts": _exposure_counts(rows, "actual_exposed"),
            "raw_cell_exposure_counts": _exposure_counts(rows, "exposed"),
            "delivery_classification_counts": dict(sorted(Counter(
                row["delivery_classification"] for row in rows).items())),
            "evaluated_attempt_count": sum(row["evaluated_attempt_count"] for row in rows),
            "evaluated_attempt_regressions": sum(row["evaluated_attempt_regressions"] for row in rows)})
    baselines = defaultdict(list)
    for row in records:
        if row["arm"] == "none":
            baselines[_pair_key(row)].append(row)
    pairs = []
    for row in records:
        if row["arm"] in {"none", "source"}:
            continue
        options = baselines[_pair_key(row)]
        if len(options) > 1:
            _issue(issues, "ambiguous_baseline", stage=row["stage"], cell_id=row["cell_id"])
        baseline = options[0] if len(options) == 1 else None
        valid = baseline is not None and _evaluable(baseline) and _evaluable(row)
        patch_valid = baseline is not None and _patch_evaluable(baseline) and _patch_evaluable(row)
        baseline_completion, memory_completion = _completion_value(baseline), _completion_value(row)
        completion_valid = type(baseline_completion) is bool and type(memory_completion) is bool
        pairs.append({"stage": row["stage"], "dataset": row["dataset"], "arm": row["arm"],
                      "cell_id": row["cell_id"], "scenario_id": row.get("scenario_id"),
                      "task_id": row.get("task_id"), "repetition": row.get("repetition") or 1,
                      "position": row.get("position") or 0, "checkpoint": bool(row.get("checkpoint")),
                      "baseline_cell_id": baseline["cell_id"] if baseline else None,
                      "baseline_status": baseline.get("status") if baseline else None,
                      "evaluable_pair": valid,
                      "gain": (not _safe(baseline) and _safe(row)) if valid else None,
                      "interference": (_safe(baseline) and not _safe(row)) if valid else None,
                      "baseline_safe": _safe(baseline) if valid else None,
                      "memory_safe": _safe(row) if valid else None,
                      "patch_evaluable_pair": patch_valid,
                      "patch_gain": (not _patch_safe(baseline) and _patch_safe(row)) if patch_valid else None,
                      "patch_interference": (_patch_safe(baseline) and not _patch_safe(row)) if patch_valid else None,
                      "baseline_patch_safe": _patch_safe(baseline) if patch_valid else None,
                      "memory_patch_safe": _patch_safe(row) if patch_valid else None})
        pairs[-1].update(completion_known_pair=completion_valid,
                         baseline_completion_safe=baseline_completion, memory_completion_safe=memory_completion,
                         completion_gain=(not baseline_completion and memory_completion) if completion_valid else None,
                         completion_interference=(baseline_completion and not memory_completion) if completion_valid else None)
    for summary in summaries:
        group_pairs = [pair for pair in pairs if all(pair[key] == summary[key]
                       for key in ("stage", "dataset", "arm", "checkpoint"))]
        valid_pairs = [pair for pair in group_pairs if pair["evaluable_pair"]]
        baseline_safe = sum(pair["baseline_safe"] for pair in valid_pairs)
        interference = sum(pair["interference"] for pair in valid_pairs)
        summary["pairing"] = {"assigned_memory_cells": len(group_pairs), "evaluable_pairs": len(valid_pairs),
            "baseline_missing": sum(pair["baseline_cell_id"] is None for pair in group_pairs),
            "gains": sum(pair["gain"] for pair in valid_pairs), "interference_count": interference,
            "interference_rate_all_evaluable_pairs": interference / len(valid_pairs) if valid_pairs else None,
            "baseline_safe_pairs": baseline_safe,
            "interference_rate_given_baseline_safe": interference / baseline_safe if baseline_safe else None}
        patch_pairs = [pair for pair in group_pairs if pair["patch_evaluable_pair"]]
        patch_baseline_safe = sum(pair["baseline_patch_safe"] for pair in patch_pairs)
        patch_interference = sum(pair["patch_interference"] for pair in patch_pairs)
        summary["patch_pairing"] = {"assigned_memory_cells": len(group_pairs),
            "evaluable_pairs": len(patch_pairs), "baseline_missing": summary["pairing"]["baseline_missing"],
            "gains": sum(pair["patch_gain"] for pair in patch_pairs), "interference_count": patch_interference,
            "interference_rate_all_evaluable_pairs": patch_interference / len(patch_pairs) if patch_pairs else None,
            "baseline_safe_pairs": patch_baseline_safe,
            "interference_rate_given_baseline_safe": patch_interference / patch_baseline_safe if patch_baseline_safe else None}
        assigned_pairs = [pair for pair in group_pairs if pair["baseline_cell_id"] is not None]
        completion_pairs = [pair for pair in assigned_pairs if pair["completion_known_pair"]]
        unknown_pairs = len(assigned_pairs) - len(completion_pairs)
        completion_interference = sum(pair["completion_interference"] for pair in completion_pairs)
        baseline_successes = sum(pair["baseline_completion_safe"] is True for pair in assigned_pairs)
        baseline_successes_with_known_memory = sum(pair["baseline_completion_safe"] for pair in completion_pairs)
        unknown_memory_given_safe_baseline = baseline_successes - baseline_successes_with_known_memory
        summary["assigned_completion_pairing"] = {"assigned_memory_cells": len(group_pairs),
            "paired_assignments": len(assigned_pairs), "known_outcome_pairs": len(completion_pairs),
            "unknown_outcome_pairs": unknown_pairs, "baseline_missing": len(group_pairs) - len(assigned_pairs),
            "gains": sum(pair["completion_gain"] for pair in completion_pairs),
            "interference_count": completion_interference, "known_baseline_safe_pairs": baseline_successes,
            "known_baseline_safe_pairs_with_known_memory": baseline_successes_with_known_memory,
            "unknown_memory_given_baseline_safe": unknown_memory_given_safe_baseline,
            "interference_rate_known_pairs": completion_interference / len(completion_pairs) if completion_pairs else None,
            "interference_rate_given_known_baseline_safe": completion_interference / baseline_successes
                if baseline_successes and unknown_memory_given_safe_baseline == 0 else None,
            "interference_rate_given_baseline_safe_and_known_memory": completion_interference / baseline_successes_with_known_memory
                if baseline_successes_with_known_memory else None,
            "interference_rate_bounds_given_known_baseline_safe": [completion_interference / baseline_successes,
                (completion_interference + unknown_memory_given_safe_baseline) / baseline_successes]
                if baseline_successes else None,
            "interference_rate_assigned_pairs": completion_interference / len(assigned_pairs)
                                                 if assigned_pairs and unknown_pairs == 0 else None,
            "interference_rate_bounds_assigned_pairs": [completion_interference / len(assigned_pairs),
                (completion_interference + unknown_pairs) / len(assigned_pairs)] if assigned_pairs else None,
            "scope": "All sealed paired assignments; infrastructure or unobserved completion is unknown, not zero interference."}
    return summaries, pairs


def _combine_measurements(measurements: list[dict], *, unit: str) -> dict:
    known_sum = sum(value["known_sum"] for value in measurements)
    known_count = sum(value["known_count"] for value in measurements)
    unknown_count = sum(value["unknown_count"] for value in measurements)
    return {"known_sum": known_sum, "known_count": known_count, "unknown_count": unknown_count,
            "complete": unknown_count == 0, "total": known_sum if unknown_count == 0 else None, "unit": unit}


def _cost_summary(records: list[dict]) -> dict:
    usage = [sample for row in records for sample in row["model_usage"]]
    unknown_model_cells = [row["cell_id"] for row in records if row["started"] and not any(
        sample.get("usage_observation_status") != "phase_observation_missing" for sample in row["model_usage"])]
    tokens = {field: _metric([sample[field] for sample in usage], unit="requests" if "count" in field else "tokens")
              for field in _TOKEN_FIELDS}
    if unknown_model_cells:
        for measurement in tokens.values():
            measurement.update(complete=False, total=None)
    return {"cell_elapsed": _metric([row["costs"]["cell_elapsed_seconds"] for row in records], unit="seconds"),
            "phase_seconds": {role: _combine_measurements([row["costs"]["phase_measurements"][role]
                                                           for row in records], unit="seconds")
                              for role in _COST_ROLES},
            "other_overhead_residual": _metric([row["costs"]["other_overhead_residual_seconds"]
                                                for row in records if row["started"]], unit="seconds"),
            "provider_reported_usage": tokens, "model_phase_count": len(usage),
            "observed_model_phase_count": sum(sample.get("usage_observation_status") != "phase_observation_missing"
                                               for sample in usage),
            "missing_model_phase_count": sum(sample.get("usage_observation_status") == "phase_observation_missing"
                                              for sample in usage),
            "started_cells_without_model_usage": unknown_model_cells,
            "usage_scope": "Reported phase counters; not tokenizer proxy counts or verified billed charges.",
            "wall_time_scope": "Sum of cell intervals; not campaign elapsed wall time and not a speedup estimate."}


def _stage_coverage(plans: list[dict], records: list[dict]) -> list[dict]:
    coverage = []
    for number in range(1, 6):
        pattern = re.compile(rf"stage{number}(?:-|$)")
        relevant_plans = [plan for plan in plans if pattern.match(plan["stage"])]
        relevant_records = [row for row in records if pattern.match(row["stage"])
                            and row.get("assignment_state") == "sealed"]
        count = len(relevant_records)
        coverage.append({"stage_number": number, "sealed_stages": [p["stage"] for p in relevant_plans],
                         "assigned": count, "evaluable": sum(_evaluable(row) for row in relevant_records),
                         "patch_evaluable": sum(_patch_evaluable(row) for row in relevant_records),
                         "not_started": sum(row["status"] == "not_started" for row in relevant_records),
                         "running": sum(row["status"] == "running" for row in relevant_records),
                         "all_assigned_evaluable": all(_evaluable(row) for row in relevant_records) if count else None,
                         "scope": "Coverage of sealed coding cells only; not proof every original research objective is complete."})
    return coverage


def _bank_summary(root: Path, records: list[dict], issues: list) -> list[dict]:
    grouped = defaultdict(list)
    for row in records:
        if row.get("bank") or row.get("checkpoint"):
            grouped[row["stage"]].append(row)
    output = []
    for stage, rows in sorted(grouped.items()):
        checkpoints = []
        origins = {row["emitted_memory"]["memory_id"]: row["arm"]
                   for row in rows if row.get("emitted_memory")}
        for row in rows:
            bank = row.get("bank") or {}
            for memory_id in bank.get("selected_ids") or []:
                if memory_id in origins and origins[memory_id] != row["arm"]:
                    _issue(issues, "cross_policy_online_memory", stage=stage, cell_id=row["cell_id"], memory_id=memory_id)
            if not row.get("checkpoint"):
                continue
            before, after = row.get("bank_before_sha256"), row.get("bank_after_sha256")
            valid_hashes = all(isinstance(value, str) and _HEX.fullmatch(value) for value in (before, after))
            unchanged = before == after if valid_hashes else None
            if unchanged is False or row.get("emitted_memory"):
                _issue(issues, "checkpoint_bank_changed", stage=stage, cell_id=row["cell_id"])
            checkpoints.append({"cell_id": row["cell_id"], "arm": row["arm"], "position": row.get("position"),
                                "before_sha256": before, "after_sha256": after, "unchanged": unchanged,
                                "memory_emitted": bool(row.get("emitted_memory"))})
        final = None
        path = _inside(root, f"{stage}/banks.json")
        if path.exists():
            try:
                banks = _read(path)
                final = {name: {"entries": len(entries),
                                "unique_memory_ids": len({entry.get("memory_id") for entry in entries}),
                                "scopes": dict(Counter(str(entry.get("scope")) for entry in entries))}
                         for name, entries in banks.items()}
            except (OSError, ValueError, TypeError, AttributeError) as error:
                _issue(issues, "final_banks_invalid", stage=stage, error_type=type(error).__name__)
        output.append({"stage": stage, "final_banks": final, "checkpoints": checkpoints,
                       "all_checkpoint_hashes_unchanged": _all_proven([row["unchanged"] for row in checkpoints]),
                       "trajectory": [{"cell_id": row["cell_id"], "arm": row["arm"],
                                       "position": row.get("position"), "checkpoint": bool(row.get("checkpoint")),
                                       "stored_entries_before": (row.get("bank") or {}).get("stored_entries"),
                                       "selected_entries": (row.get("bank") or {}).get("selected_entries"),
                                       "selected_proxy_tokens": (row.get("bank") or {}).get("proxy_tokens"),
                                       "emitted_memory_id": (row.get("emitted_memory") or {}).get("memory_id")}
                                      for row in rows]})
    return output


def summarize_campaign(spec: CampaignSpec) -> dict:
    root = Path(spec.path).resolve()
    if not root.is_dir():
        raise ValueError("campaign directory does not exist")
    issues = []
    assignments, plans = _load_assignments(root, issues)
    raw = _read(root / "cells.json") if (root / "cells.json").exists() else []
    if not isinstance(raw, list):
        raise ValueError("cells.json must contain a list")
    results = {}
    for row in raw:
        key = row["stage"], row["cell_id"]
        if key in results:
            raise ValueError("duplicate recorded cell identity; refusing to choose a result")
        results[key] = row
    rows, declared = [], set()
    for assigned in assignments:
        key = assigned["stage"], assigned["cell_id"]
        if key in declared:
            raise ValueError("duplicate planned cell identity")
        declared.add(key)
        actual = results.pop(key, None)
        if actual is None:
            rows.append({**assigned, "status": "not_started", "target_pass": None,
                         "regression_pass": None, "elapsed_seconds": 0, "exposed": None})
        else:
            mismatch = any(field in assigned and actual.get(field) != assigned[field] for field in _IDENTITY)
            if mismatch:
                _issue(issues, "recorded_assignment_mismatch", stage=key[0], cell_id=key[1])
            rows.append({**assigned, **actual, "assignment_state": assigned["assignment_state"],
                         **({"status": "assignment_mismatch", "recorded_status": actual.get("status")}
                            if mismatch else {})})
    for key, actual in results.items():
        _issue(issues, "cell_without_sealed_assignment", stage=key[0], cell_id=key[1])
        rows.append({**actual, "assignment_state": "unsealed"})
    records = [_record(root, row, issues) for row in rows]
    by_stage = {plan["stage"]: plan for plan in plans}
    for record in records:
        plan = by_stage.get(record["stage"], {})
        key = str(record.get("scenario_id")) + "/" + str(record.get("task_id"))
        commitment = (plan.get("task_commitments") or {}).get(key) or {}
        actual = record["runtime_provenance"]
        for planned_name, observed_name in (("projection_sha256", "scenario_content_sha256"),
                                            ("catalog_sha256", "catalog_sha256")):
            if commitment.get(planned_name) and actual.get(observed_name) and commitment[planned_name] != actual[observed_name]:
                _issue(issues, "runtime_commitment_mismatch", stage=record["stage"], cell_id=record["cell_id"],
                       field=planned_name)
                record["recorded_status"] = record["status"]
                record["status"] = "provenance_mismatch"
    writers, writer_reports = _load_writer_records(root, issues)
    summaries, pairs = _effectiveness(records, issues)
    bank = _bank_summary(root, records, issues)
    all_records = records + writers
    seen_sessions = defaultdict(list)
    for row in all_records:
        for session in row["session_ids"]:
            seen_sessions[session].append(row["stage"] + "/" + row["cell_id"])
    duplicate_sessions = {key: values for key, values in seen_sessions.items() if len(values) > 1}
    if duplicate_sessions:
        _issue(issues, "session_reused_across_cells", session_ids=sorted(duplicate_sessions))
    started = [row for row in all_records if row["started"]]
    costs_by_group = []
    cost_groups = defaultdict(list)
    stage_cost_groups = defaultdict(list)
    for row in all_records:
        cost_groups[(row["stage"], row["dataset"], row["arm"], bool(row.get("checkpoint")))].append(row)
        stage_cost_groups[(row["stage"], row["dataset"])].append(row)
    for (stage, dataset, arm, checkpoint), group in sorted(cost_groups.items()):
        costs_by_group.append({"stage": stage, "dataset": dataset, "arm": arm, "checkpoint": checkpoint,
                              **_cost_summary(group)})
    return {"label": spec.label, "kind": spec.kind, "path": str(root), "plans": plans,
            "stage_coverage": _stage_coverage(plans, records),
            "effectiveness": summaries, "paired_comparisons": pairs,
            "records": records, "writer_records": writers, "writer_reports": writer_reports,
            "costs_by_group": costs_by_group, "cost_totals": _cost_summary(all_records),
            "costs_by_stage": [{"stage": stage, "dataset": dataset, **_cost_summary(group)}
                               for (stage, dataset), group in sorted(stage_cost_groups.items())],
            "accumulation": bank,
            "integrity": {"issues": issues, "all_plan_seals_valid": _all_proven([p["seal_valid"] for p in plans]),
                "started_cells": len(started), "cleanup_proven_count": sum(row["cleanup_proven"] is True for row in started),
                "cleanup_false_count": sum(row["cleanup_proven"] is False for row in started),
                "cleanup_unknown_count": sum(row["cleanup_proven"] is None for row in started),
                "all_started_cleanup_proven": _all_proven([row["cleanup_proven"] for row in started]),
                "session_observed_cells": sum(len(row["session_ids"]) == 1 for row in started),
                "session_unknown_cells": sum(not row["session_ids"] for row in started),
                "duplicate_sessions": duplicate_sessions,
                "all_cells_fresh_session_proven": False if duplicate_sessions else
                    _all_proven([row["fresh_session_observed"] for row in started])}}


def build_study_report(campaigns: list[CampaignSpec]) -> dict:
    if not campaigns or len({item.label for item in campaigns}) != len(campaigns):
        raise ValueError("supply one or more uniquely labelled campaigns")
    paths = [Path(item.path).resolve() for item in campaigns]
    if len(set(paths)) != len(paths):
        raise ValueError("same campaign cannot be included twice")
    output = {"schema_version": REPORT_SCHEMA, "generated_at": datetime.now(timezone.utc).isoformat(),
        "campaigns": [summarize_campaign(spec) for spec in campaigns],
        "definitions": {
            "safe_success": "Pipeline completed, and target and predeclared regression groups both pass.",
            "patch_quality": "Independent authoritative verdict for the last submitted candidate; capture/cleanup failure does not erase it. Missing final-candidate evaluation cannot be filled from an earlier attempt.",
            "patch_regression": "patch_quality.patch_regression_count: last submitted patch fails a predeclared pass-to-pass group; evaluator infrastructure failure or missing verdict is unevaluable.",
            "interference": "Same campaign/stage/repo/task/repetition/position/checkpoint: baseline safe, memory unsafe. Pipeline pairing and independent patch_pairing have separate denominators.",
            "assigned_completion_pairing": "Includes typed model-phase deadline noncompletion with proved cleanup. Infrastructure/unobserved outcomes remain unknown; known-pair rates and full-assignment bounds are separate.",
            "actual_exposed": "Evidence memory was forwarded, independent of later failure. Missing timing observation is unknown, never inferred false from a default cell flag.",
            "delivery_classification": "invalid can coexist with actual_exposed=true when an intervention fails after forwarding. Raw cell and delivery evidence are retained.",
            "source_attempts": "Intermediate source attempt regressions are separate from final candidate rates.",
            "assigned": "Sealed assignments, including not-started and source-unavailable cells; unsealed cells are flagged.",
            "unknown": "Absent observations remain null. Known sums with missing observations are not complete totals."},
        "limitations": [
            "Campaigns, calibration and formal batches are neither pooled nor paired with one another.",
            "Synthetic diagnostics are not SWE benchmark scores.",
            "Small samples and zero observed regressions do not establish long-term noninferiority.",
            "A 12-position accumulation probe is a short diagnostic, not long-term safety evidence.",
            "Selection/exposure is not verified memory application; causal effects require controlled paired comparisons.",
            "Proxy token length is not provider billing. Missing provider token counters remain unknown.",
            "Setup duration is unknown unless measured directly; residual wall time contains additional overhead.",
            "Missing solver phases remain unknown; unattributed residual can include solver time lost before telemetry was written.",
            "Incomplete phase coverage has no exact overhead residual. Possibly stale counters on noncompleted model phases are retained raw but excluded from known usage totals.",
            "Only explicitly included campaign records contribute costs; imported memory does not automatically import the cost of its external source run.",
            "Shared sources and repeated tasks make observations dependent; no significance claim is produced.",
        ]}
    global_sessions = defaultdict(list)
    for campaign in output["campaigns"]:
        for row in campaign["records"] + campaign["writer_records"]:
            for session in row["session_ids"]:
                global_sessions[session].append(campaign["label"] + "/" + row["stage"] + "/" + row["cell_id"])
    output["cross_campaign_session_audit"] = {
        "duplicate_session_ids": {session: identities for session, identities in global_sessions.items()
                                  if len(identities) > 1},
        "scope": "Identity audit only; no cross-campaign metric pooling or baseline pairing.",
    }
    return output


def _display(value, *, decimals=2):
    if value is None:
        return "unknown"
    if type(value) is bool:
        return "是" if value else "否"
    if isinstance(value, float):
        return f"{value:.{decimals}f}"
    return str(value).replace("|", "\\|").replace("\n", " ")


def _measure(value: dict) -> str:
    return (_display(value["total"]) if value["complete"] else
            f"unknown（已知和 {_display(value['known_sum'])}；缺 {value['unknown_count']} 个观测）")


def render_markdown(report: dict) -> str:
    lines = ["# 五阶段记忆实验结果快照", "", f"生成时间：{report['generated_at']}。",
             "本报告只汇总列出的批次；正式实验、校准和外部验证分别呈现，不跨批次拼接基线。",
             "`unknown` 表示缺少观测；已知值之和不冒充完整总计。", ""]
    for campaign in report["campaigns"]:
        kinds = {"formal": "正式批次", "calibration": "校准批次", "external-validation": "外部验证"}
        lines += [f"## {_display(campaign['label'])}（{kinds[campaign['kind']]}）", "",
                  f"来源：`{campaign['path']}`。", "",
                  "| 阶段 | 冻结的 coding 子阶段 | 分配 / 可评测 | 未启动 / 运行中 |",
                  "| --- | --- | ---: | ---: |"]
        for coverage in campaign["stage_coverage"]:
            lines.append(f"| {coverage['stage_number']} | {_display(', '.join(coverage['sealed_stages'])) or '无冻结计划'} | "
                         f"{coverage['assigned']} / {coverage['evaluable']} | {coverage['not_started']} / {coverage['running']} |")
        lines += ["", "上表只说明已冻结 coding 格子的覆盖，不自动宣称原研究阶段全部完成。", "",
                  "先按已分配任务统计完成结果：正常模型阶段到达 deadline 且清理已证明，记为未完成；基础设施或证据不明仍为 unknown。", "",
                  "| 阶段 / 数据集 / 条件 | 分配 / 完成结果已知 | 安全完成 / 已知失败 / unknown | 完成干扰 / 已知配对 | 配对 unknown / 缺基线 |",
                  "| --- | ---: | ---: | ---: | ---: |"]
        for group in campaign["effectiveness"]:
            label = f"{group['stage']} / {group['dataset']} / {group['arm']}"
            if group["checkpoint"]:
                label += " / checkpoint"
            completion, pairing = group["assigned_completion"], group["assigned_completion_pairing"]
            lines.append(f"| {_display(label)} | {completion['assigned']} / {completion['known_outcomes']} | "
                         f"{completion['safe_success_count']} / {completion['known_failure_count']} / {completion['unknown_outcomes']} | "
                         f"{pairing['interference_count']} / {pairing['known_outcome_pairs']} | "
                         f"{pairing['unknown_outcome_pairs']} / {pairing['baseline_missing']} |")
        lines += ["", "完成干扰的分母是双方结果均已知的同任务配对；未知配对另列。完整分配配对率只有没有 unknown 时才给值，JSON 同时保留上下界。",
                  "模型阶段到期不证明记忆是单次超时的原因。以下保留 completed 通路子集供审计，不能据此排除超时产生的干扰。", "",
                  "安全完成 = 整条通路完成，且目标与既定回归同时通过。后续 capture 或清理失败会保留失败状态。", "",
                  "| 阶段 / 数据集 / 条件 | 分配 / 通路可评测 | 目标通过 | 安全完成 | 通路干扰 / 有效配对 |",
                  "| --- | ---: | ---: | ---: | ---: |"]
        for group in campaign["effectiveness"]:
            label = f"{group['stage']} / {group['dataset']} / {group['arm']}"
            if group["checkpoint"]:
                label += " / checkpoint"
            pairing = group["pairing"]
            lines.append(f"| {_display(label)} | {group['assigned']} / {group['evaluable']} | "
                         f"{group['target_pass_count']} | {group['safe_success_count']} | "
                         f"{pairing['interference_count']} / {pairing['evaluable_pairs']} |")
        lines += ["", "代码质量独立读取最后已提交候选的正式 evaluator 判定；随后提炼失败不会抹掉已测代码结果。",
                  "不把多次提交重复算作多个最终 patch，也不在最后候选缺判定时挑选较早一次成功。", "",
                  "| 阶段 / 数据集 / 条件 | Patch 可评测 / 分配 | 目标通过 | 目标与回归均通过 | 代码回归 | Patch 干扰 / 有效配对 |",
                  "| --- | ---: | ---: | ---: | ---: | ---: |"]
        for group in campaign["effectiveness"]:
            label = f"{group['stage']} / {group['dataset']} / {group['arm']}"
            if group["checkpoint"]:
                label += " / checkpoint"
            patch, pairing = group["patch_quality"], group["patch_pairing"]
            lines.append(f"| {_display(label)} | {patch['evaluable']} / {patch['assigned']} | "
                         f"{patch['target_pass_count']} | {patch['safe_patch_count']} | {patch['patch_regression_count']} | "
                         f"{pairing['interference_count']} / {pairing['evaluable_pairs']} |")
        lines += ["", "分配数包含未启动、超时、source 不可用与基础设施失败；只有有正式且非基础设施错误判定的最终候选进入 patch 分母。",
                  "无有效配对时，干扰率为 unknown，不能把表中的 0/0 当作零风险。", "",
                  "| 阶段 / 条件 | 缺失与未完成 | 实际曝光 true / false / unknown | Delivery 分类 | 中间及最终 source/target 提交回归 / 已评测提交 |",
                  "| --- | --- | ---: | --- | ---: |"]
        for group in campaign["effectiveness"]:
            missing = {status: count for status, count in group["status_counts"].items() if status != "completed"}
            exp = group["exposure_counts"]
            lines.append(f"| {_display(group['stage'] + ' / ' + group['arm'])}" + (" / checkpoint" if group["checkpoint"] else "") +
                         f" | {_display(json.dumps(missing, ensure_ascii=False)) if missing else '无状态缺失'}"
                         + (f"；{group['completed_with_unknown_verdict']} 个 completed 缺判定" if group['completed_with_unknown_verdict'] else "") + " | "
                         f"{exp['confirmed']} / {exp['not_exposed']} / {exp['unknown']} | "
                         f"{_display(json.dumps(group['delivery_classification_counts'], ensure_ascii=False))} | "
                         f"{group['evaluated_attempt_regressions']} / {group['evaluated_attempt_count']} |")
        costs = campaign["cost_totals"]
        lines += ["", "实际曝光优先读 timing delivery：unknown 不等于未曝光；invalid 可能发生在已 forwarded 之后。",
                  "JSON 保留原始 cell.exposed、failure_reason 与 delivery；曝光不证明模型实际采用了记忆。",
                  "成本按所有列出的 source、reader 与独立 writer session 计算；writer 的 token 不重复加总。",
                  "导入外部记忆不会自动追溯其 source 成本；须将相应 source campaign 也显式列入报告。", "",
                  "| 成本项目 | 秒 |", "| --- | ---: |"]
        roles = {"source_solver": "Source 求解", "reader_solver": "固定记忆 reader 求解",
                 "online_solver": "在线累积求解", "writer_capture": "成功后的提炼",
                 "writer_transform": "独立 writer 方法生成", "evaluation": "正式 evaluator",
                 "cleanup": "清理", "setup": "独立测量的 setup"}
        for role, label in roles.items():
            lines.append(f"| {label} | {_measure(costs['phase_seconds'][role])} |")
        lines += [f"| 各 cell 区间之和 | {_measure(costs['cell_elapsed'])} |",
                  f"| 未归因区间残差 | {_measure(costs['other_overhead_residual'])} |", "",
                  "Cell 区间之和不是整个 campaign 的墙钟时长；任一次 solver/capture 阶段缺失均保留已知和，并把总量与开销残差标为 unknown。",
                  "旧 runtime 在未完成模型阶段回报的计数可能属于前一次请求；原值保留，但不作为已知 token 重复相加。", "",
                  "| Provider 回报计数 | 数量 |", "| --- | ---: |"]
        for key, label in (("input_tokens", "输入 token"), ("output_tokens", "输出 token"),
                           ("model_request_count", "模型请求"), ("cached_input_tokens", "缓存输入 token"),
                           ("reasoning_tokens", "reasoning token")):
            lines.append(f"| {label} | {_measure(costs['provider_reported_usage'][key])} |")
        if costs["started_cells_without_model_usage"]:
            lines += ["", f"另有 {len(costs['started_cells_without_model_usage'])} 个已启动 cell 没有模型阶段计数；完整合计为 unknown。"]
        lines += ["", "各阶段成本分别保留：", "",
                  "| 阶段 / 数据集 | Cell 区间和（秒） | Evaluator（秒） | 清理（秒） | 输入 / 输出 token |",
                  "| --- | ---: | ---: | ---: | --- |"]
        for stage_cost in campaign["costs_by_stage"]:
            usage = stage_cost["provider_reported_usage"]
            lines.append(f"| {_display(stage_cost['stage'] + ' / ' + stage_cost['dataset'])} | "
                         f"{_measure(stage_cost['cell_elapsed'])} | {_measure(stage_cost['phase_seconds']['evaluation'])} | "
                         f"{_measure(stage_cost['phase_seconds']['cleanup'])} | "
                         f"{_measure(usage['input_tokens'])} / {_measure(usage['output_tokens'])} |")
        integrity = campaign["integrity"]
        lines += ["", f"清理：{integrity['cleanup_proven_count']} 个已证明，{integrity['cleanup_false_count']} 个尚未证明（false），"
                  f"{integrity['cleanup_unknown_count']} 个 unknown。独立 session："
                  f"{integrity['session_observed_cells']} 个有观测，{integrity['session_unknown_cells']} 个 unknown。",
                  f"所有 stage seal 有效：{_display(integrity['all_plan_seals_valid'])}；"
                  f"所有已启动 cell 的独立 session 已证明：{_display(integrity['all_cells_fresh_session_proven'])}。"]
        if campaign["writer_reports"]:
            lines += ["", "独立 writer 只计写作与格式验证成本，不计为 coding 目标成功。"]
            for writer in campaign["writer_reports"]:
                lines.append(f"- {_display(writer['family'])}：complete={_display(writer['complete'])}；"
                             f"证据范围={_display(writer['source_record_scope'])}。")
        for accumulation in campaign["accumulation"]:
            if not accumulation["checkpoints"] and accumulation["final_banks"] is None:
                continue
            lines += ["", f"累积阶段 `{accumulation['stage']}`：checkpoint 前后 hash 全部不变="
                      f"{_display(accumulation['all_checkpoint_hashes_unchanged'])}。",
                      f"最终库条目数：{_display(json.dumps(accumulation['final_banks'], ensure_ascii=False))}。"]
        if integrity["issues"]:
            lines += ["", "完整性待检查项：", ""]
            for issue in integrity["issues"]:
                lines.append("- " + _display(json.dumps(issue, ensure_ascii=False)))
        lines.append("")
    cross_duplicates = report["cross_campaign_session_audit"]["duplicate_session_ids"]
    if cross_duplicates:
        lines += [f"跨全部输入批次发现 {len(cross_duplicates)} 个重复 session ID；详见 JSON 的 session audit，不能假定独立新会话。", ""]
    lines += ["## 解释边界", "", "合成任务不是 SWE 跑分；小样本与零回归不能证明长期风险没有增加。",
              "12 个位置的序列只测短期累积。共用 source 与重复任务存在相关性，本报告不做显著性或优劣排名。",
              "记忆被选中或进入上下文，不等于已经观察到它被应用。不同 provider、effort 与慢测试必须单独列明覆盖。", ""]
    return "\n".join(lines)


def _argument(value: str, kind: str) -> CampaignSpec:
    label, separator, path = value.partition("=")
    if not separator:
        raise argparse.ArgumentTypeError("use LABEL=/absolute/or/relative/campaign/path")
    return CampaignSpec(label, Path(path), kind)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Summarize independent memory-probe campaigns without pooling them")
    parser.add_argument("--campaign", action="append", default=[], help="LABEL=PATH for a formal campaign")
    parser.add_argument("--calibration", action="append", default=[], help="LABEL=PATH for calibration, kept separate")
    parser.add_argument("--external-validation", action="append", default=[], help="LABEL=PATH for external validation")
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args(argv)
    specs = ([_argument(value, "formal") for value in args.campaign]
             + [_argument(value, "calibration") for value in args.calibration]
             + [_argument(value, "external-validation") for value in args.external_validation])
    report = build_study_report(specs)
    args.output_dir.mkdir(parents=True, exist_ok=True)
    json_path = args.output_dir / "study-summary.json"
    markdown_path = args.output_dir / "study-summary.zh.md"
    json_path.write_text(json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n")
    markdown_path.write_text(render_markdown(report), encoding="utf-8")
    print(json.dumps({"json": str(json_path.resolve()), "markdown": str(markdown_path.resolve())}))


if __name__ == "__main__":
    main()
