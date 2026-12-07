"""Canonical, allowlisted encodings for public learning execution evidence.

These encoders intentionally do not use ``asdict`` or a generic object serializer.
Only the typed, provider-data-free fields enumerated below can affect a public
artifact seal.  Adding a field to a source dataclass therefore cannot silently
publish it through the status surface.
"""

from __future__ import annotations

import hashlib
import json

from agent_memory_lab.execution.learning_diagnostic_supervisor import (
    DiagnosticActivityObservation,
    DiagnosticControlStepEvidence,
    DiagnosticStopLifecycleEvidence,
    validate_diagnostic_activity_trace,
)
from agent_memory_lab.execution.learning_liveness import (
    AgentPhaseStopEvidence,
    TrustedProgressEvent,
)
from agent_memory_lab.execution.learning_operation_supervisor import (
    LearningOperationControlStepEvidence,
    LearningOperationStopLifecycleEvidence,
)
from agent_memory_lab.experiment_orchestrator.learning_evaluation import (
    CandidateDiagnosticEvidence,
    DiagnosticEvaluationEvidence,
    LearningActivePositionEvidence,
    LearningAttemptEvidence,
    LearningCaptureEvidence,
    LearningCaptureOperationFailureEvidence,
    LearningDiagnosticFailureEvidence,
    LearningDiagnosticStopIdentity,
    LearningPositionCloseEvidence,
    LearningPositionResult,
    LearningPublishedFeedback,
    LearningSequenceFinished,
    LearningSequencePartial,
    LearningSignalTrace,
    validate_candidate_diagnostic_liveness,
)
from agent_memory_lab.models.learning_evidence import (
    EvaluationReuseEvidence,
    EvaluationSemanticCommitment,
    MeasuredTiming,
    NotRunTiming,
    ReusedTiming,
    TimingEvidence,
)
from agent_memory_lab.models.learning_execution import LearningArtifactSeal
from agent_memory_lab.models.learning_feedback import (
    EvaluationPartitionVerdict,
    StructuredDiagnosticFeedback,
)

LEARNING_POSITION_EVIDENCE_SCHEMA = "agent-memory-lab.learning-position-evidence/v2"
LEARNING_RUN_EVIDENCE_SCHEMA = "agent-memory-lab.learning-run-evidence/v7"


def _revalidate_timing(timing: TimingEvidence) -> None:
    if type(timing) not in (MeasuredTiming, ReusedTiming, NotRunTiming):
        raise ValueError("timing evidence must use an exact typed variant")
    timing.__post_init__()


def _revalidate_structured_feedback(
    feedback: StructuredDiagnosticFeedback,
) -> None:
    feedback.__post_init__()
    for verdict in feedback.partition_verdicts:
        if type(verdict) is not EvaluationPartitionVerdict:
            raise ValueError("feedback partition verdict must use the exact type")
        verdict.__post_init__()
    feedback.__post_init__()


def _revalidate_published_feedback(feedback: LearningPublishedFeedback) -> None:
    feedback.__post_init__()
    _revalidate_structured_feedback(feedback.payload)
    _revalidate_timing(feedback.projection_timing)
    feedback.__post_init__()


def _revalidate_candidate(candidate: CandidateDiagnosticEvidence) -> None:
    candidate.__post_init__()
    candidate.semantic_commitment.__post_init__()
    _revalidate_timing(candidate.timing)
    for event in candidate.trusted_progress_events:
        if type(event) is not TrustedProgressEvent:
            raise ValueError("trusted progress must use exact typed evidence")
        event.__post_init__()
    validate_diagnostic_activity_trace(
        candidate.activity_observations,
        started_monotonic=candidate.timing.started_monotonic,
        ended_monotonic=candidate.timing.ended_monotonic,
        trusted_progress_events=candidate.trusted_progress_events,
    )
    validate_candidate_diagnostic_liveness(candidate)
    candidate.__post_init__()


def _revalidate_evaluation(evaluation: DiagnosticEvaluationEvidence) -> None:
    evaluation.__post_init__()
    evaluation.semantic_commitment.__post_init__()
    _revalidate_timing(evaluation.timing)
    if evaluation.feedback_payload is not None:
        _revalidate_structured_feedback(evaluation.feedback_payload)
    _revalidate_timing(evaluation.feedback_projection_timing)
    evaluation.__post_init__()


def _revalidate_evaluation_reuse(reuse: EvaluationReuseEvidence) -> None:
    reuse.__post_init__()
    reuse.current_semantic_commitment.__post_init__()
    reuse.source_semantic_commitment.__post_init__()
    _revalidate_timing(reuse.timing)
    reuse.__post_init__()


def _revalidate_attempt(attempt: LearningAttemptEvidence) -> None:
    attempt.__post_init__()
    _revalidate_candidate(attempt.candidate)
    if attempt.evaluation is not None:
        _revalidate_evaluation(attempt.evaluation)
    if attempt.evaluation_reuse is not None:
        _revalidate_evaluation_reuse(attempt.evaluation_reuse)
    if attempt.feedback is not None:
        _revalidate_published_feedback(attempt.feedback)
    _revalidate_timing(attempt.feedback_projection_timing)
    attempt.__post_init__()


def _revalidate_capture(capture: LearningCaptureEvidence) -> None:
    capture.__post_init__()
    _revalidate_timing(capture.timing)
    capture.__post_init__()


def _revalidate_close(close: LearningPositionCloseEvidence) -> None:
    close.__post_init__()
    _revalidate_timing(close.timing)
    _revalidate_timing(close.agent_phase_close_timing)
    _revalidate_timing(close.finalization_timing)
    _revalidate_timing(close.memory_cleanup_timing)
    _revalidate_timing(close.environment_close_timing)
    close.__post_init__()


def _revalidate_position(position: LearningPositionResult) -> None:
    position.__post_init__()
    for attempt in position.attempts:
        _revalidate_attempt(attempt)
    if position.capture is not None:
        _revalidate_capture(position.capture)
    _revalidate_timing(position.capture_timing)
    _revalidate_close(position.close_evidence)
    position.__post_init__()


def _revalidate_stop_lifecycle(
    lifecycle: DiagnosticStopLifecycleEvidence,
) -> None:
    lifecycle.__post_init__()
    for step in lifecycle.steps:
        if type(step) is not DiagnosticControlStepEvidence:
            raise ValueError("diagnostic control step must use exact typed evidence")
        step.__post_init__()
    lifecycle.__post_init__()


def _revalidate_active_position(active: LearningActivePositionEvidence) -> None:
    active.__post_init__()
    for attempt in active.attempts:
        _revalidate_attempt(attempt)
    if active.active_candidate is not None:
        _revalidate_candidate(active.active_candidate)
    if active.diagnostic_stop is not None:
        active.diagnostic_stop.__post_init__()
    if active.diagnostic_stop_lifecycle is not None:
        _revalidate_stop_lifecycle(active.diagnostic_stop_lifecycle)
    if active.diagnostic_stop_identity is not None:
        active.diagnostic_stop_identity.__post_init__()
    if active.capture is not None:
        _revalidate_capture(active.capture)
    if active.capture_failure is not None:
        active.capture_failure.__post_init__()
        if active.capture_failure.stop_lifecycle is not None:
            active.capture_failure.stop_lifecycle.__post_init__()
            for step in active.capture_failure.stop_lifecycle.steps:
                step.__post_init__()
        active.capture_failure.__post_init__()
    if active.diagnostic_failure is not None:
        active.diagnostic_failure.__post_init__()
        _revalidate_timing(active.diagnostic_failure.timing)
    if active.evaluation_failure_timing is not None:
        _revalidate_timing(active.evaluation_failure_timing)
    active.__post_init__()


def _revalidate_finished(result: LearningSequenceFinished) -> None:
    result.__post_init__()
    for position in result.positions:
        _revalidate_position(position)
    for trace in result.learning_traces:
        trace.__post_init__()
    result.__post_init__()


def _revalidate_partial(result: LearningSequencePartial) -> None:
    result.__post_init__()
    for position in result.completed_positions:
        _revalidate_position(position)
    _revalidate_active_position(result.active_position_evidence)
    if result.close_evidence is not None:
        _revalidate_close(result.close_evidence)
    result.__post_init__()


def encode_learning_position_result(result: LearningPositionResult) -> bytes:
    """Encode one sealed position using an explicit public-field allowlist."""

    if type(result) is not LearningPositionResult:
        raise TypeError("result must be an exact LearningPositionResult")
    _revalidate_position(result)
    return _canonical_bytes(
        {
            "schema_version": LEARNING_POSITION_EVIDENCE_SCHEMA,
            "artifact_kind": "sealed_position",
            "task_position": result.task_position,
            "verdict": result.verdict.value,
            "attempts": [_attempt_payload(attempt) for attempt in result.attempts],
            "first_green_attempt": result.first_green_attempt,
            "capture": (None if result.capture is None else _capture_payload(result.capture)),
            "capture_timing": _timing_payload(result.capture_timing),
            "close": _close_payload(result.close_evidence),
            "stop_reason": result.stop_reason.value,
        }
    )


def encode_learning_sequence_finished(result: LearningSequenceFinished) -> bytes:
    """Encode a protocol-complete run as position seals plus learning traces."""

    if type(result) is not LearningSequenceFinished:
        raise TypeError("result must be an exact LearningSequenceFinished")
    _revalidate_finished(result)
    return _canonical_bytes(
        {
            "schema_version": LEARNING_RUN_EVIDENCE_SCHEMA,
            "artifact_kind": "finished_run",
            "run_id": result.run_id,
            "run_plan_sha256": result.run_plan_sha256,
            "positions": [_position_reference(position) for position in result.positions],
            "learning_traces": [_learning_trace_payload(trace) for trace in result.learning_traces],
            "protocol_complete": result.protocol_complete,
            "formal_score_allowed": result.formal_score_allowed,
        }
    )


def encode_learning_sequence_partial(result: LearningSequencePartial) -> bytes:
    """Encode a partial run, including its actual active-position evidence."""

    if type(result) is not LearningSequencePartial:
        raise TypeError("result must be an exact LearningSequencePartial")
    _revalidate_partial(result)
    return _canonical_bytes(
        {
            "schema_version": LEARNING_RUN_EVIDENCE_SCHEMA,
            "artifact_kind": "partial_run",
            "run_id": result.run_id,
            "run_plan_sha256": result.run_plan_sha256,
            "completed_positions": [
                _position_reference(position) for position in result.completed_positions
            ],
            "active_task_position": result.active_task_position,
            "failure_code": result.failure_code.value,
            "active_position": _active_position_payload(result.active_position_evidence),
            "close": (
                None if result.close_evidence is None else _close_payload(result.close_evidence)
            ),
            "protocol_complete": result.protocol_complete,
            "formal_score_allowed": result.formal_score_allowed,
        }
    )


def seal_learning_position_result(
    result: LearningPositionResult,
) -> LearningArtifactSeal:
    """Return the public seal for one canonical position encoding."""

    return _seal(encode_learning_position_result(result))


def seal_learning_sequence_finished(
    result: LearningSequenceFinished,
) -> LearningArtifactSeal:
    """Return the public seal for one canonical finished-run encoding."""

    return _seal(encode_learning_sequence_finished(result))


def seal_learning_sequence_partial(
    result: LearningSequencePartial,
) -> LearningArtifactSeal:
    """Return the public seal for one canonical partial-run encoding."""

    return _seal(encode_learning_sequence_partial(result))


def _seal(encoded: bytes) -> LearningArtifactSeal:
    return LearningArtifactSeal(
        sha256=hashlib.sha256(encoded).hexdigest(),
        byte_count=len(encoded),
    )


def _position_reference(result: LearningPositionResult) -> dict[str, object]:
    seal = seal_learning_position_result(result)
    return {
        "task_position": result.task_position,
        "evidence": _seal_payload(seal),
    }


def _attempt_payload(attempt: LearningAttemptEvidence) -> dict[str, object]:
    if type(attempt) is not LearningAttemptEvidence:
        raise TypeError("attempt must be an exact LearningAttemptEvidence")
    return {
        "attempt_id": attempt.attempt_id,
        "task_position": attempt.task_position,
        "attempt_number": attempt.attempt_number,
        "candidate": _candidate_payload(attempt.candidate),
        "evaluation": (
            None if attempt.evaluation is None else _evaluation_payload(attempt.evaluation)
        ),
        "evaluation_reuse": (
            None
            if attempt.evaluation_reuse is None
            else _evaluation_reuse_payload(attempt.evaluation_reuse)
        ),
        "feedback": (
            None if attempt.feedback is None else _published_feedback_payload(attempt.feedback)
        ),
        "feedback_projection_timing": _timing_payload(attempt.feedback_projection_timing),
    }


def _candidate_payload(candidate: CandidateDiagnosticEvidence) -> dict[str, object]:
    if type(candidate) is not CandidateDiagnosticEvidence:
        raise TypeError("candidate must be exact CandidateDiagnosticEvidence")
    return {
        "attempt_id": candidate.attempt_id,
        "task_position": candidate.task_position,
        "attempt_number": candidate.attempt_number,
        "agent_session_id": candidate.agent_session_id,
        "provider_session_generation": candidate.provider_session_generation,
        "memory_state_at_session_start_sha256": (candidate.memory_state_at_session_start_sha256),
        "candidate_evidence_id": candidate.candidate_evidence_id,
        "delta_base_tree_sha256": candidate.delta_base_tree_sha256,
        "evaluator_snapshot_tree_sha256": candidate.evaluator_snapshot_tree_sha256,
        "candidate_snapshot_frozen": candidate.candidate_snapshot_frozen,
        "agent_write_grant_revoked": candidate.agent_write_grant_revoked,
        "semantic_commitment": _semantic_commitment_payload(candidate.semantic_commitment),
        "timing": _timing_payload(candidate.timing),
        "reasoning_effort": candidate.reasoning_effort.value,
        "absolute_timeout_seconds": candidate.absolute_timeout_seconds,
        "no_progress_timeout_seconds": candidate.no_progress_timeout_seconds,
        "trusted_progress_events": [
            _progress_event_payload(event) for event in candidate.trusted_progress_events
        ],
        "activity_observations": [
            _activity_observation_payload(event) for event in candidate.activity_observations
        ],
        "memory_use_observed": candidate.memory_use_observed,
        "recalled_capture_ids": list(candidate.recalled_capture_ids),
        "applied_capture_ids": list(candidate.applied_capture_ids),
    }


def _progress_event_payload(event: TrustedProgressEvent) -> dict[str, object]:
    if type(event) is not TrustedProgressEvent:
        raise TypeError("progress event must be exact TrustedProgressEvent")
    return {
        "sequence_number": event.sequence_number,
        "observed_monotonic": event.observed_monotonic,
        "kind": event.kind.value,
    }


def _activity_observation_payload(
    event: DiagnosticActivityObservation,
) -> dict[str, object]:
    if type(event) is not DiagnosticActivityObservation:
        raise TypeError("activity event must be exact DiagnosticActivityObservation")
    return {
        "sequence_number": event.sequence_number,
        "source_sequence_number": event.source_sequence_number,
        "observed_monotonic": event.observed_monotonic,
        "source": event.source.value,
        "kind": event.kind.value,
        "trusted_progress_sequence_number": (event.trusted_progress_sequence_number),
    }


def _evaluation_payload(
    evaluation: DiagnosticEvaluationEvidence,
) -> dict[str, object]:
    if type(evaluation) is not DiagnosticEvaluationEvidence:
        raise TypeError("evaluation must be exact DiagnosticEvaluationEvidence")
    return {
        "evaluation_id": evaluation.evaluation_id,
        "source_attempt_id": evaluation.source_attempt_id,
        "task_position": evaluation.task_position,
        "evaluator_snapshot_tree_sha256": (evaluation.evaluator_snapshot_tree_sha256),
        "target_passed": evaluation.target_passed,
        "regression_passed": evaluation.regression_passed,
        "infrastructure_failure": evaluation.infrastructure_failure,
        "semantic_commitment": _semantic_commitment_payload(evaluation.semantic_commitment),
        "timing": _timing_payload(evaluation.timing),
        "feedback": (
            None
            if evaluation.feedback_payload is None
            else _structured_feedback_payload(evaluation.feedback_payload)
        ),
        "feedback_projection_timing": _timing_payload(evaluation.feedback_projection_timing),
    }


def _evaluation_reuse_payload(
    reuse: EvaluationReuseEvidence,
) -> dict[str, object]:
    if type(reuse) is not EvaluationReuseEvidence:
        raise TypeError("evaluation reuse must be exact EvaluationReuseEvidence")
    return {
        "evidence_id": reuse.evidence_id,
        "coding_task_id": reuse.coding_task_id,
        "task_position": reuse.task_position,
        "current_attempt_number": reuse.current_attempt_number,
        "current_attempt_id": reuse.current_attempt_id,
        "current_candidate_tree_sha256": reuse.current_candidate_tree_sha256,
        "source_attempt_number": reuse.source_attempt_number,
        "source_attempt_id": reuse.source_attempt_id,
        "source_candidate_tree_sha256": reuse.source_candidate_tree_sha256,
        "source_evaluation_evidence_id": reuse.source_evaluation_evidence_id,
        "current_semantic_commitment": _semantic_commitment_payload(
            reuse.current_semantic_commitment
        ),
        "source_semantic_commitment": _semantic_commitment_payload(
            reuse.source_semantic_commitment
        ),
        "timing": _timing_payload(reuse.timing),
        "source_evaluation_completed": reuse.source_evaluation_completed,
        "source_evaluation_scorable": reuse.source_evaluation_scorable,
        "source_infrastructure_failure": reuse.source_infrastructure_failure,
        "evaluator_not_invoked": reuse.evaluator_not_invoked,
    }


def _published_feedback_payload(
    feedback: LearningPublishedFeedback,
) -> dict[str, object]:
    if type(feedback) is not LearningPublishedFeedback:
        raise TypeError("feedback must be exact LearningPublishedFeedback")
    return {
        "feedback_id": feedback.feedback_id,
        "structured_feedback": _structured_feedback_payload(feedback.payload),
        "projection_timing": _timing_payload(feedback.projection_timing),
    }


def _structured_feedback_payload(
    feedback: StructuredDiagnosticFeedback,
) -> dict[str, object]:
    if type(feedback) is not StructuredDiagnosticFeedback:
        raise TypeError("feedback must be exact StructuredDiagnosticFeedback")
    return {
        "source_attempt_id": feedback.source_attempt_id,
        "task_position": feedback.task_position,
        "partition_verdicts": [
            {
                "partition": verdict.partition.value,
                "status": verdict.status.value,
            }
            for verdict in feedback.partition_verdicts
        ],
    }


def _capture_payload(capture: LearningCaptureEvidence) -> dict[str, object]:
    if type(capture) is not LearningCaptureEvidence:
        raise TypeError("capture must be exact LearningCaptureEvidence")
    return {
        "capture_id": capture.capture_id,
        "task_position": capture.task_position,
        "source_attempt_id": capture.source_attempt_id,
        "source_feedback_id": capture.source_feedback_id,
        "agent_session_id": capture.agent_session_id,
        "read_only_workspace_lease_id": capture.read_only_workspace_lease_id,
        "read_only_workspace_enforcement_evidence_id": (
            capture.read_only_workspace_enforcement_evidence_id
        ),
        "read_only_workspace_lease_activated_before_agent": (
            capture.read_only_workspace_lease_activated_before_agent
        ),
        "candidate_write_capability_absent_throughout": (
            capture.candidate_write_capability_absent_throughout
        ),
        "candidate_write_attempt_count": capture.candidate_write_attempt_count,
        "read_only_workspace_lease_closed": (capture.read_only_workspace_lease_closed),
        "candidate_tree_before_sha256": capture.candidate_tree_before_sha256,
        "candidate_tree_after_sha256": capture.candidate_tree_after_sha256,
        "memory_before_sha256": capture.memory_before_sha256,
        "memory_after_sha256": capture.memory_after_sha256,
        "timing": _timing_payload(capture.timing),
        "reasoning_effort": capture.reasoning_effort.value,
        "absolute_timeout_seconds": capture.absolute_timeout_seconds,
        "grant_revoked": capture.grant_revoked,
        "process_reaped": capture.process_reaped,
        "streams_drained": capture.streams_drained,
        "memory_write_observed": capture.memory_write_observed,
    }


def _close_payload(close: LearningPositionCloseEvidence) -> dict[str, object]:
    if type(close) is not LearningPositionCloseEvidence:
        raise TypeError("close must be exact LearningPositionCloseEvidence")
    return {
        "task_position": close.task_position,
        "agent_session_id": close.agent_session_id,
        "terminal_memory_state_sha256": close.terminal_memory_state_sha256,
        "agent_phase_close_completed": close.agent_phase_close_completed,
        "agent_write_grant_revoked": close.agent_write_grant_revoked,
        "agent_process_stopped": close.agent_process_stopped,
        "agent_process_reaped": close.agent_process_reaped,
        "agent_streams_drained": close.agent_streams_drained,
        "agent_phase_close_failure_category": (
            None
            if close.agent_phase_close_failure_category is None
            else close.agent_phase_close_failure_category.value
        ),
        "agent_phase_close_failed_operation": (
            None
            if close.agent_phase_close_failed_operation is None
            else close.agent_phase_close_failed_operation.value
        ),
        "agent_phase_close_failure_reason": (
            None
            if close.agent_phase_close_failure_reason is None
            else close.agent_phase_close_failure_reason.value
        ),
        "agent_phase_close_evidence_rejection_reason": (
            None
            if close.agent_phase_close_evidence_rejection_reason is None
            else close.agent_phase_close_evidence_rejection_reason.value
        ),
        "finalization_completed": close.finalization_completed,
        "finalization_failure_reason": close.finalization_failure_reason.value,
        "memory_cleanup_completed": close.memory_cleanup_completed,
        "memory_cleanup_failure_reasons": [
            reason.value for reason in close.memory_cleanup_failure_reasons
        ],
        "memory_cleanup_failure_observations": [
            {
                "point": item.point.value,
                "kind": item.kind.value,
                "attribution": item.attribution.value,
                "occurrence_count": item.occurrence_count,
                **(
                    {}
                    if item.operation is None
                    else {
                        "operation": item.operation.value,
                        "errno_class": item.errno_class.value,
                    }
                ),
            }
            for item in close.memory_cleanup_failure_observations
        ],
        "environment_closed": close.environment_closed,
        "credential_state_destroyed": close.credential_state_destroyed,
        "isolation_proven": close.isolation_proven,
        "diagnostic_stop_lifecycle_reused": (close.diagnostic_stop_lifecycle_reused),
        "timing": _timing_payload(close.timing),
        "agent_phase_close_timing": _timing_payload(close.agent_phase_close_timing),
        "finalization_timing": _timing_payload(close.finalization_timing),
        "memory_cleanup_timing": _timing_payload(close.memory_cleanup_timing),
        "environment_close_timing": _timing_payload(close.environment_close_timing),
        "credential_destruction_evidence_id": (close.credential_destruction_evidence_id),
        "isolation_evidence_id": close.isolation_evidence_id,
    }


def _active_position_payload(
    active: LearningActivePositionEvidence,
) -> dict[str, object]:
    if type(active) is not LearningActivePositionEvidence:
        raise TypeError("active evidence must be exact LearningActivePositionEvidence")
    return {
        "task_position": active.task_position,
        "attempts": [_attempt_payload(attempt) for attempt in active.attempts],
        "active_candidate": (
            None if active.active_candidate is None else _candidate_payload(active.active_candidate)
        ),
        "diagnostic_stop": (
            None
            if active.diagnostic_stop is None
            else _diagnostic_stop_payload(active.diagnostic_stop)
        ),
        "diagnostic_stop_lifecycle": (
            None
            if active.diagnostic_stop_lifecycle is None
            else _diagnostic_stop_lifecycle_payload(active.diagnostic_stop_lifecycle)
        ),
        "diagnostic_stop_identity": (
            None
            if active.diagnostic_stop_identity is None
            else _diagnostic_stop_identity_payload(active.diagnostic_stop_identity)
        ),
        "diagnostic_trusted_progress_events": [
            _progress_event_payload(event) for event in active.diagnostic_trusted_progress_events
        ],
        "diagnostic_activity_observations": [
            _activity_observation_payload(event)
            for event in active.diagnostic_activity_observations
        ],
        "candidate_snapshot_failure_reason": (
            None
            if active.candidate_snapshot_failure_reason is None
            else active.candidate_snapshot_failure_reason.value
        ),
        "diagnostic_failure": (
            None
            if active.diagnostic_failure is None
            else _diagnostic_failure_payload(active.diagnostic_failure)
        ),
        "evaluation_failure_timing": (
            None
            if active.evaluation_failure_timing is None
            else _timing_payload(active.evaluation_failure_timing)
        ),
        "position_environment_open_failure_reason": (
            None
            if active.position_environment_open_failure_reason is None
            else active.position_environment_open_failure_reason.value
        ),
        "capture": (None if active.capture is None else _capture_payload(active.capture)),
        "capture_failure": (
            None
            if active.capture_failure is None
            else _capture_failure_payload(active.capture_failure)
        ),
    }


def _diagnostic_failure_payload(
    failure: LearningDiagnosticFailureEvidence,
) -> dict[str, object]:
    if type(failure) is not LearningDiagnosticFailureEvidence:
        raise TypeError("diagnostic failure must be exact typed evidence")
    return {
        "attempt_id": failure.attempt_id,
        "attempt_number": failure.attempt_number,
        "task_position": failure.task_position,
        "failure_kind": failure.failure_kind.value,
        "agent_failure_reason": (
            None if failure.agent_failure_reason is None else failure.agent_failure_reason.value
        ),
        "timing": _timing_payload(failure.timing),
    }


def _capture_failure_payload(
    failure: LearningCaptureOperationFailureEvidence,
) -> dict[str, object]:
    if type(failure) is not LearningCaptureOperationFailureEvidence:
        raise TypeError("capture failure must be exact LearningCaptureOperationFailureEvidence")
    return {
        "capture_id": failure.capture_id,
        "task_position": failure.task_position,
        "source_attempt_id": failure.source_attempt_id,
        "source_feedback_id": failure.source_feedback_id,
        "agent_session_id": failure.agent_session_id,
        "provider_session_generation": failure.provider_session_generation,
        "outcome": failure.outcome.value,
        "timing": _timing_payload(failure.timing),
        "absolute_timeout_seconds": failure.absolute_timeout_seconds,
        "deadline_monotonic": failure.deadline_monotonic,
        "stop_lifecycle": (
            None
            if failure.stop_lifecycle is None
            else _operation_stop_lifecycle_payload(failure.stop_lifecycle)
        ),
        "trusted_progress_events": [
            _progress_event_payload(event) for event in failure.trusted_progress_events
        ],
        "activity_observations": [
            _activity_observation_payload(event) for event in failure.activity_observations
        ],
    }


def _operation_stop_lifecycle_payload(
    lifecycle: LearningOperationStopLifecycleEvidence,
) -> dict[str, object]:
    if type(lifecycle) is not LearningOperationStopLifecycleEvidence:
        raise TypeError("operation lifecycle must be exact LearningOperationStopLifecycleEvidence")
    return {
        "evidence_id": lifecycle.evidence_id,
        "phase": lifecycle.phase.value,
        "completed": lifecycle.completed,
        "aggregate_started_monotonic": lifecycle.aggregate_started_monotonic,
        "aggregate_deadline_monotonic": lifecycle.aggregate_deadline_monotonic,
        "steps": [_operation_control_step_payload(step) for step in lifecycle.steps],
    }


def _operation_control_step_payload(
    evidence: LearningOperationControlStepEvidence,
) -> dict[str, object]:
    if type(evidence) is not LearningOperationControlStepEvidence:
        raise TypeError("operation control step must be exact LearningOperationControlStepEvidence")
    return {
        "step": evidence.step.value,
        "status": evidence.status.value,
        "started_monotonic": evidence.started_monotonic,
        "deadline_monotonic": evidence.deadline_monotonic,
        "ended_monotonic": evidence.ended_monotonic,
    }


def _diagnostic_stop_payload(stop: AgentPhaseStopEvidence) -> dict[str, object]:
    if type(stop) is not AgentPhaseStopEvidence:
        raise TypeError("diagnostic stop must be exact AgentPhaseStopEvidence")
    return {
        "reason": stop.reason.value,
        "started_monotonic": stop.started_monotonic,
        "stopped_monotonic": stop.stopped_monotonic,
        "absolute_timeout_seconds": stop.absolute_timeout_seconds,
        "no_progress_timeout_seconds": stop.no_progress_timeout_seconds,
        "absolute_deadline_monotonic": stop.absolute_deadline_monotonic,
        "inactivity_deadline_monotonic": stop.inactivity_deadline_monotonic,
        "last_trusted_progress_sequence_number": (stop.last_trusted_progress_sequence_number),
        "last_trusted_progress_monotonic": stop.last_trusted_progress_monotonic,
        "last_trusted_progress_kind": (
            None
            if stop.last_trusted_progress_kind is None
            else stop.last_trusted_progress_kind.value
        ),
    }


def _diagnostic_stop_lifecycle_payload(
    lifecycle: DiagnosticStopLifecycleEvidence,
) -> dict[str, object]:
    if type(lifecycle) is not DiagnosticStopLifecycleEvidence:
        raise TypeError("diagnostic lifecycle must be exact DiagnosticStopLifecycleEvidence")
    return {
        "evidence_id": lifecycle.evidence_id,
        "completed": lifecycle.completed,
        "aggregate_started_monotonic": (lifecycle.aggregate_started_monotonic),
        "aggregate_deadline_monotonic": (lifecycle.aggregate_deadline_monotonic),
        "steps": [_diagnostic_control_step_payload(step) for step in lifecycle.steps],
    }


def _diagnostic_stop_identity_payload(
    identity: LearningDiagnosticStopIdentity,
) -> dict[str, object]:
    if type(identity) is not LearningDiagnosticStopIdentity:
        raise TypeError("diagnostic stop identity must be exact LearningDiagnosticStopIdentity")
    return {
        "attempt_id": identity.attempt_id,
        "task_position": identity.task_position,
        "attempt_number": identity.attempt_number,
        "agent_session_id": identity.agent_session_id,
        "provider_session_generation": identity.provider_session_generation,
        "memory_state_at_session_start_sha256": (identity.memory_state_at_session_start_sha256),
    }


def _diagnostic_control_step_payload(
    evidence: DiagnosticControlStepEvidence,
) -> dict[str, object]:
    if type(evidence) is not DiagnosticControlStepEvidence:
        raise TypeError("diagnostic control step must be exact DiagnosticControlStepEvidence")
    payload: dict[str, object] = {
        "step": evidence.step.value,
        "status": evidence.status.value,
        "started_monotonic": evidence.started_monotonic,
        "deadline_monotonic": evidence.deadline_monotonic,
        "ended_monotonic": evidence.ended_monotonic,
    }
    if evidence.agent_close_failure is not None:
        failure = evidence.agent_close_failure
        payload["agent_close_failure"] = {
            "category": failure.category.value,
            "failed_operation": failure.failed_operation.value,
            "failure_reason": (
                None if failure.failure_reason is None else failure.failure_reason.value
            ),
            "completed_operation_count": failure.completed_operation_count,
        }
    return payload


def _learning_trace_payload(trace: LearningSignalTrace) -> dict[str, object]:
    if type(trace) is not LearningSignalTrace:
        raise TypeError("trace must be exact LearningSignalTrace")
    return {
        "source_feedback_id": trace.source_feedback_id,
        "capture_id": trace.capture_id,
        "source_task_position": trace.source_task_position,
        "observed_task_position": trace.observed_task_position,
        "recalled_at_next_position": trace.recalled_at_next_position.value,
        "applied_at_next_position": trace.applied_at_next_position.value,
        "observation_timing_evidence_ids": list(trace.observation_timing_evidence_ids),
    }


def _semantic_commitment_payload(
    commitment: EvaluationSemanticCommitment,
) -> dict[str, object]:
    if type(commitment) is not EvaluationSemanticCommitment:
        raise TypeError("commitment must be exact EvaluationSemanticCommitment")
    return {
        "evaluator_id": commitment.evaluator_id,
        "evaluator_runtime_sha256": commitment.evaluator_runtime_sha256,
        "evaluator_configuration_sha256": (commitment.evaluator_configuration_sha256),
        "invocation_plan_sha256": commitment.invocation_plan_sha256,
        "authoritative_guard_assets_sha256": (commitment.authoritative_guard_assets_sha256),
        "evaluation_request_context_sha256": (commitment.evaluation_request_context_sha256),
    }


def _timing_payload(timing: TimingEvidence) -> dict[str, object]:
    if type(timing) is MeasuredTiming:
        return {
            "kind": "measured",
            "evidence_id": timing.evidence_id,
            "clock_domain_id": timing.clock_domain_id,
            "started_monotonic": timing.started_monotonic,
            "ended_monotonic": timing.ended_monotonic,
            "duration_seconds": timing.duration_seconds,
        }
    if type(timing) is ReusedTiming:
        return {
            "kind": "reused",
            "evidence_id": timing.evidence_id,
            "source_evidence_id": timing.source_evidence_id,
        }
    if type(timing) is NotRunTiming:
        return {
            "kind": "not_run",
            "evidence_id": timing.evidence_id,
            "reason_code": timing.reason_code.value,
        }
    raise TypeError("timing must be exact typed learning timing evidence")


def _seal_payload(seal: LearningArtifactSeal) -> dict[str, object]:
    return {"sha256": seal.sha256, "byte_count": seal.byte_count}


def _canonical_bytes(payload: dict[str, object]) -> bytes:
    return json.dumps(
        payload,
        allow_nan=False,
        ensure_ascii=True,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("ascii")
