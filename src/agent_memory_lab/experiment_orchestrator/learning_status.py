"""Strict canonical wire contract for learning execution status artifacts."""

from __future__ import annotations

import hashlib
import json
from math import isclose, isfinite
from typing import Any

from agent_memory_lab.experiment_orchestrator.learning_evaluation import (
    CandidateDiagnosticEvidence,
    LearningAttemptEvidence,
    LearningCaptureEvidence,
    LearningPositionCloseEvidence,
    LearningPositionResult,
    LearningSequenceFinished,
    LearningSequencePartial,
    LearningSequenceResult,
    LearningSignalObservation,
)
from agent_memory_lab.experiment_orchestrator.learning_evidence_encoder import (
    seal_learning_position_result,
    seal_learning_sequence_finished,
    seal_learning_sequence_partial,
)
from agent_memory_lab.experiment_orchestrator.learning_manifest import (
    LearningProtocolManifest,
    decode_learning_protocol_manifest,
)
from agent_memory_lab.execution.learning_liveness import AgentPhaseStopReason
from agent_memory_lab.model_gateway import AgentPhaseCloseFailureReason
from agent_memory_lab.models.learning_evidence import (
    EvaluationSemanticCommitment,
    MeasuredTiming,
    NotRunReasonCode,
    NotRunTiming,
    ReusedTiming,
    TimingEvidence,
)
from agent_memory_lab.models.learning_execution import (
    LearningArtifactSeal,
    LearningCompletedRunCommitment,
    LearningExecutionCompleted,
    LearningExecutionPartial,
    LearningExecutionStatus,
    LearningNotStartedRunSuffix,
    LearningPartialReason,
    LearningPartialRunCommitment,
    LearningPartialSubreason,
    LearningPositionCommitment,
    LearningRunObservabilityProjection,
    LearningTimingProjection,
)
from agent_memory_lab.models.learning_plan import LearningRunPlan, learning_run_plan_sha256
from agent_memory_lab.models.learning_protocol import (
    LearningEvaluationPolicy,
    LearningPhasePolicy,
)
from agent_memory_lab.models.policies import PhaseDeadlinePolicy

LEARNING_EXECUTION_STATUS_SCHEMA_VERSION = "agent-memory-lab.learning-execution-status/v3"
_LEARNING_EXECUTION_STATUS_SCHEMA_VERSION_V1 = "agent-memory-lab.learning-execution-status/v1"
_LEARNING_EXECUTION_STATUS_SCHEMA_VERSION_V2 = "agent-memory-lab.learning-execution-status/v2"
LEARNING_EXECUTION_WORKFLOW = "evaluation_driven_learning"
_MAX_CANONICAL_ARTIFACT_BYTES = 1024 * 1024


class LearningStatusWireError(ValueError):
    """A learning status artifact is malformed, noncanonical, or drifted."""


def build_learning_manifest_source_seal(manifest_bytes: bytes) -> LearningArtifactSeal:
    """Commit to the exact non-empty learning manifest bytes."""

    if type(manifest_bytes) is not bytes or not manifest_bytes:
        raise LearningStatusWireError("learning manifest must be non-empty exact bytes")
    return LearningArtifactSeal(
        hashlib.sha256(manifest_bytes).hexdigest(),
        len(manifest_bytes),
    )


def build_learning_position_commitment(
    result: LearningPositionResult,
) -> LearningPositionCommitment:
    """Seal one exact typed position without exposing its evidence on the status wire."""

    if type(result) is not LearningPositionResult:
        raise TypeError("result must be an exact LearningPositionResult")
    return LearningPositionCommitment(
        task_position=result.task_position,
        evidence=seal_learning_position_result(result),
    )


def build_learning_completed_run_commitment(
    result: LearningSequenceFinished,
    *,
    plan: LearningRunPlan,
    learning_policy: LearningEvaluationPolicy,
    phase_deadline_policy: PhaseDeadlinePolicy,
) -> LearningCompletedRunCommitment:
    """Bind one finished runner result to one exact manifest run plan."""

    if type(result) is not LearningSequenceFinished:
        raise TypeError("result must be an exact LearningSequenceFinished")
    if type(learning_policy) is not LearningEvaluationPolicy:
        raise TypeError("learning_policy must be an exact LearningEvaluationPolicy")
    if type(phase_deadline_policy) is not PhaseDeadlinePolicy:
        raise TypeError("phase_deadline_policy must be an exact PhaseDeadlinePolicy")
    _validate_sequence_identity(result, plan)
    if tuple(position.task_position for position in result.positions) != plan.task_positions:
        raise LearningStatusWireError(
            "finished learning result does not exactly cover manifest positions"
        )
    for position, position_plan in zip(result.positions, plan.positions, strict=True):
        _validate_position_manifest_evidence(
            position,
            expected_semantics=position_plan.evaluation_semantic_commitment,
            learning_policy=learning_policy,
            phase_deadline_policy=phase_deadline_policy,
        )
    return LearningCompletedRunCommitment(
        run_id=result.run_id,
        manifest_ordinal=plan.planned_ordinal,
        completed_positions=tuple(
            build_learning_position_commitment(position) for position in result.positions
        ),
        evidence=seal_learning_sequence_finished(result),
        observability=build_learning_run_observability_projection(result),
    )


def build_learning_partial_run_commitment(
    result: LearningSequencePartial,
    *,
    plan: LearningRunPlan,
    learning_policy: LearningEvaluationPolicy,
    phase_deadline_policy: PhaseDeadlinePolicy,
) -> LearningPartialRunCommitment:
    """Bind a partial runner result, including its active evidence, to a run plan."""

    if type(result) is not LearningSequencePartial:
        raise TypeError("result must be an exact LearningSequencePartial")
    if type(learning_policy) is not LearningEvaluationPolicy:
        raise TypeError("learning_policy must be an exact LearningEvaluationPolicy")
    if type(phase_deadline_policy) is not PhaseDeadlinePolicy:
        raise TypeError("phase_deadline_policy must be an exact PhaseDeadlinePolicy")
    _validate_sequence_identity(result, plan)
    if result.active_task_position not in plan.task_positions:
        raise LearningStatusWireError(
            "partial learning result active position is absent from the manifest"
        )
    expected_completed = plan.task_positions[: result.active_task_position - 1]
    if (
        tuple(position.task_position for position in result.completed_positions)
        != expected_completed
    ):
        raise LearningStatusWireError(
            "partial learning result does not match the manifest position prefix"
        )
    for position, position_plan in zip(
        result.completed_positions,
        plan.positions[: result.active_task_position - 1],
        strict=True,
    ):
        _validate_position_manifest_evidence(
            position,
            expected_semantics=position_plan.evaluation_semantic_commitment,
            learning_policy=learning_policy,
            phase_deadline_policy=phase_deadline_policy,
        )
    active_semantics = plan.position(result.active_task_position).evaluation_semantic_commitment
    for attempt in result.active_position_evidence.attempts:
        if attempt.candidate.semantic_commitment != active_semantics:
            raise LearningStatusWireError(
                "partial Attempt evaluator semantics drift from the manifest"
            )
        _validate_attempt_manifest_policy(
            attempt,
            diagnostic_policy=learning_policy.diagnostic,
            phase_deadline_policy=phase_deadline_policy,
        )
    active_candidate = result.active_position_evidence.active_candidate
    if active_candidate is not None and active_candidate.semantic_commitment != active_semantics:
        raise LearningStatusWireError(
            "partial active candidate evaluator semantics drift from the manifest"
        )
    if active_candidate is not None:
        _validate_candidate_manifest_policy(
            active_candidate,
            learning_policy.diagnostic,
        )
    active_capture = result.active_position_evidence.capture
    if active_capture is not None:
        _validate_capture_manifest_policy(
            active_capture,
            learning_policy.capture,
        )
    diagnostic_stop = result.active_position_evidence.diagnostic_stop
    if diagnostic_stop is not None and (
        diagnostic_stop.absolute_timeout_seconds
        != learning_policy.diagnostic.absolute_timeout_seconds
        or diagnostic_stop.no_progress_timeout_seconds
        != learning_policy.diagnostic.no_progress_timeout_seconds
    ):
        raise LearningStatusWireError("diagnostic stop policy drifted from the manifest")
    if result.close_evidence is not None:
        _validate_close_manifest_deadlines(
            result.close_evidence,
            phase_deadline_policy,
        )
    stop_lifecycle = result.active_position_evidence.diagnostic_stop_lifecycle
    if stop_lifecycle is not None and not isclose(
        (stop_lifecycle.aggregate_deadline_monotonic - stop_lifecycle.aggregate_started_monotonic),
        phase_deadline_policy.agent_phase_close_timeout_seconds,
        rel_tol=0.0,
        abs_tol=1e-9,
    ):
        raise LearningStatusWireError(
            "diagnostic lifecycle aggregate drifted from the manifest Agent close deadline"
        )
    return LearningPartialRunCommitment(
        run_id=result.run_id,
        manifest_ordinal=plan.planned_ordinal,
        active_task_position=result.active_task_position,
        completed_positions=tuple(
            build_learning_position_commitment(position) for position in result.completed_positions
        ),
        evidence=seal_learning_sequence_partial(result),
        observability=build_learning_run_observability_projection(result),
    )


def build_learning_run_observability_projection(
    result: LearningSequenceResult,
) -> LearningRunObservabilityProjection:
    """Reduce one sequence to payload-free counts and typed timing aggregates."""

    if type(result) not in (LearningSequenceFinished, LearningSequencePartial):
        raise TypeError("result must be an exact LearningSequenceResult")
    positions = (
        result.positions if type(result) is LearningSequenceFinished else result.completed_positions
    )
    active = None if type(result) is LearningSequenceFinished else result.active_position_evidence
    attempts = tuple(attempt for position in positions for attempt in position.attempts) + (
        () if active is None else active.attempts
    )
    candidates = tuple(attempt.candidate for attempt in attempts)
    if active is not None and active.active_candidate is not None:
        candidates += (active.active_candidate,)

    active_attempt_id = None
    if active is not None:
        if active.diagnostic_failure is not None:
            active_attempt_id = active.diagnostic_failure.attempt_id
        elif active.diagnostic_stop_identity is not None:
            active_attempt_id = active.diagnostic_stop_identity.attempt_id
        elif active.active_candidate is not None:
            active_attempt_id = active.active_candidate.attempt_id

    agent_seconds = tuple(candidate.timing.duration_seconds for candidate in candidates)
    if active is not None and active.diagnostic_stop is not None:
        agent_seconds += (
            active.diagnostic_stop.stopped_monotonic - active.diagnostic_stop.started_monotonic,
        )
    if active is not None and active.diagnostic_failure is not None:
        agent_seconds += (active.diagnostic_failure.timing.duration_seconds,)

    evaluation_timings: tuple[TimingEvidence, ...] = tuple(
        attempt.evaluation.timing
        if attempt.evaluation is not None
        else attempt.evaluation_reuse.timing
        for attempt in attempts
        if attempt.evaluation is not None or attempt.evaluation_reuse is not None
    )
    if active is not None and active.evaluation_failure_timing is not None:
        evaluation_timings += (active.evaluation_failure_timing,)
    elif active_attempt_id is not None:
        evaluation_timings += (
            NotRunTiming(
                evidence_id=f"evaluation-not-run:{active_attempt_id}",
                reason_code=NotRunReasonCode.INFRASTRUCTURE_FAILURE,
            ),
        )
    capture_timings: tuple[TimingEvidence, ...] = tuple(
        position.capture_timing for position in positions
    )
    captures = tuple(position.capture for position in positions if position.capture is not None)
    if active is not None:
        if active.capture is not None:
            capture_timings += (active.capture.timing,)
            captures += (active.capture,)
        elif active.capture_failure is not None:
            capture_timings += (active.capture_failure.timing,)

    closes = tuple(position.close_evidence for position in positions)
    if type(result) is LearningSequencePartial and result.close_evidence is not None:
        closes += (result.close_evidence,)
    cleanup_timings: tuple[TimingEvidence, ...] = tuple(
        timing
        for close in closes
        for timing in (
            close.agent_phase_close_timing,
            close.finalization_timing,
            close.memory_cleanup_timing,
            close.environment_close_timing,
        )
    )

    recall_opportunities, recall_observed, application_observed = _learning_signal_counts(
        result, captures
    )
    return LearningRunObservabilityProjection(
        diagnostic_attempt_count=len(attempts) + (active_attempt_id is not None),
        fresh_evaluation_count=sum(attempt.evaluation is not None for attempt in attempts)
        + (active is not None and active.evaluation_failure_timing is not None),
        reused_evaluation_count=sum(attempt.evaluation_reuse is not None for attempt in attempts),
        capture_attempt_count=sum(type(timing) is MeasuredTiming for timing in capture_timings),
        memory_write_observed_count=sum(capture.memory_write_observed for capture in captures),
        n_plus_1_recall_opportunity_count=recall_opportunities,
        n_plus_1_recall_observed_count=recall_observed,
        n_plus_1_application_opportunity_count=recall_opportunities,
        n_plus_1_application_observed_count=application_observed,
        agent_timing=LearningTimingProjection(
            measured_count=len(agent_seconds),
            measured_seconds=float(sum(agent_seconds)),
            reused_count=0,
            not_run_count=0,
        ),
        evaluation_timing=_timing_projection(evaluation_timings),
        capture_timing=_timing_projection(capture_timings),
        cleanup_timing=_timing_projection(cleanup_timings),
        partial_reason=(None if type(result) is LearningSequenceFinished else result.failure_code),
        partial_subreason=(
            None
            if type(result) is LearningSequenceFinished
            else _learning_partial_subreason(result)
        ),
    )


def _learning_partial_subreason(
    result: LearningSequencePartial,
) -> LearningPartialSubreason | None:
    active = result.active_position_evidence
    close = result.close_evidence
    if (
        result.failure_code is LearningPartialReason.POSITION_CLOSE_UNPROVEN
        and close is not None
        and close.memory_cleanup_failure_reasons
    ):
        return LearningPartialSubreason(close.memory_cleanup_failure_reasons[0].value)
    if (
        result.failure_code is LearningPartialReason.POSITION_CLOSE_UNPROVEN
        and close is not None
        and close.agent_phase_close_failure_reason
        is AgentPhaseCloseFailureReason.RESPONSE_STREAM_INCOMPLETE
    ):
        return LearningPartialSubreason.AGENT_PHASE_CLOSE_RESPONSE_STREAM_INCOMPLETE
    if (
        active.diagnostic_failure is not None
        and active.diagnostic_failure.agent_failure_reason is not None
    ):
        return active.diagnostic_failure.agent_failure_reason
    if active.diagnostic_stop is not None:
        if active.diagnostic_stop.reason is AgentPhaseStopReason.NO_PROGRESS_TIMEOUT:
            return LearningPartialSubreason.DIAGNOSTIC_NO_PROGRESS_TIMEOUT
        if active.diagnostic_stop.reason is AgentPhaseStopReason.ABSOLUTE_TIMEOUT:
            return LearningPartialSubreason.DIAGNOSTIC_ABSOLUTE_TIMEOUT
    if active.position_environment_open_failure_reason is not None:
        return active.position_environment_open_failure_reason
    if active.candidate_snapshot_failure_reason is not None:
        return LearningPartialSubreason(active.candidate_snapshot_failure_reason.value)
    return None


def _timing_projection(
    timings: tuple[TimingEvidence, ...],
) -> LearningTimingProjection:
    return LearningTimingProjection(
        measured_count=sum(type(timing) is MeasuredTiming for timing in timings),
        measured_seconds=sum(
            timing.duration_seconds for timing in timings if type(timing) is MeasuredTiming
        )
        + 0.0,
        reused_count=sum(type(timing) is ReusedTiming for timing in timings),
        not_run_count=sum(type(timing) is NotRunTiming for timing in timings),
    )


def _learning_signal_counts(
    result: LearningSequenceResult,
    captures: tuple[LearningCaptureEvidence, ...],
) -> tuple[int, int, int]:
    written_captures = tuple(capture for capture in captures if capture.memory_write_observed)
    if type(result) is LearningSequenceFinished:
        return (
            sum(trace.observed_task_position is not None for trace in result.learning_traces),
            sum(
                trace.recalled_at_next_position is LearningSignalObservation.OBSERVED
                for trace in result.learning_traces
            ),
            sum(
                trace.applied_at_next_position is LearningSignalObservation.OBSERVED
                for trace in result.learning_traces
            ),
        )

    candidates_by_position = {
        position.task_position: tuple(attempt.candidate for attempt in position.attempts)
        for position in result.completed_positions
    }
    active_candidates = tuple(
        attempt.candidate for attempt in result.active_position_evidence.attempts
    ) + (
        (result.active_position_evidence.active_candidate,)
        if result.active_position_evidence.active_candidate is not None
        else ()
    )
    if active_candidates:
        candidates_by_position[result.active_task_position] = active_candidates
    opportunities = 0
    recalled = 0
    applied = 0
    for capture in written_captures:
        candidates = candidates_by_position.get(capture.task_position + 1, ())
        if not candidates:
            continue
        opportunities += 1
        recalled += any(
            capture.capture_id in candidate.recalled_capture_ids for candidate in candidates
        )
        applied += any(
            capture.capture_id in candidate.applied_capture_ids for candidate in candidates
        )
    return opportunities, recalled, applied


def build_learning_execution_status(
    *,
    manifest_bytes: bytes,
    results: tuple[LearningSequenceResult, ...],
) -> LearningExecutionStatus:
    """Build the manifest partition from actual finished and partial runner evidence.

    Missing runs and the unentered suffix after a partial run remain ``NotStarted``.
    Only an exact full cover of finished runs returns ``LearningExecutionCompleted``;
    every other valid snapshot has the fixed experiment-level interruption reason.
    """

    if type(results) is not tuple or any(
        type(result) not in (LearningSequenceFinished, LearningSequencePartial)
        for result in results
    ):
        raise TypeError("results must contain exact LearningSequenceResult values")
    try:
        manifest = decode_learning_protocol_manifest(manifest_bytes)
    except (TypeError, ValueError) as error:
        raise LearningStatusWireError(
            "learning manifest bytes are invalid or noncanonical"
        ) from error
    plans_by_id = {plan.run_id: plan for plan in manifest.runs}
    results_by_id: dict[str, LearningSequenceResult] = {}
    for result in results:
        if result.run_id not in plans_by_id:
            raise LearningStatusWireError("learning result run id is not present in the manifest")
        if result.run_id in results_by_id:
            raise LearningStatusWireError("learning result run ids must be unique")
        results_by_id[result.run_id] = result

    manifest_source = build_learning_manifest_source_seal(manifest_bytes)
    completed_runs: list[LearningCompletedRunCommitment] = []
    partial_runs: list[LearningPartialRunCommitment] = []
    not_started: list[LearningNotStartedRunSuffix] = []
    for plan in manifest.runs:
        result = results_by_id.get(plan.run_id)
        if type(result) is LearningSequenceFinished:
            completed_runs.append(
                build_learning_completed_run_commitment(
                    result,
                    plan=plan,
                    learning_policy=manifest.learning_policy,
                    phase_deadline_policy=manifest.phase_deadline_policy,
                )
            )
            continue
        if type(result) is LearningSequencePartial:
            partial_runs.append(
                build_learning_partial_run_commitment(
                    result,
                    plan=plan,
                    learning_policy=manifest.learning_policy,
                    phase_deadline_policy=manifest.phase_deadline_policy,
                )
            )
            remaining_positions = plan.task_positions[result.active_task_position :]
            if remaining_positions:
                not_started.append(
                    LearningNotStartedRunSuffix(
                        run_id=plan.run_id,
                        manifest_ordinal=plan.planned_ordinal,
                        task_positions=remaining_positions,
                    )
                )
            continue
        not_started.append(
            LearningNotStartedRunSuffix(
                run_id=plan.run_id,
                manifest_ordinal=plan.planned_ordinal,
                task_positions=plan.task_positions,
            )
        )

    if len(completed_runs) == len(manifest.runs):
        status: LearningExecutionStatus = LearningExecutionCompleted(
            manifest_source=manifest_source,
            completed_runs=tuple(completed_runs),
        )
    else:
        partial_results = tuple(
            result for result in results_by_id.values() if type(result) is LearningSequencePartial
        )
        status = LearningExecutionPartial(
            manifest_source=manifest_source,
            completed_runs=tuple(completed_runs),
            partial_runs=tuple(partial_runs),
            remaining_not_started=tuple(not_started),
            reason=(
                partial_results[0].failure_code
                if len(partial_results) == 1
                else LearningPartialReason.EXECUTION_INTERRUPTED
            ),
        )
    validate_learning_execution_status_for_manifest(
        status,
        manifest_bytes=manifest_bytes,
    )
    return status


def _validate_sequence_identity(
    result: LearningSequenceFinished | LearningSequencePartial,
    plan: LearningRunPlan,
) -> None:
    if type(plan) is not LearningRunPlan:
        raise TypeError("plan must be an exact LearningRunPlan")
    if result.run_id != plan.run_id:
        raise LearningStatusWireError("learning result run id drifted from the manifest")
    if result.run_plan_sha256 != learning_run_plan_sha256(plan):
        raise LearningStatusWireError("learning result run-plan commitment drifted")


def _validate_position_manifest_evidence(
    position: LearningPositionResult,
    *,
    expected_semantics: EvaluationSemanticCommitment,
    learning_policy: LearningEvaluationPolicy,
    phase_deadline_policy: PhaseDeadlinePolicy,
) -> None:
    if any(
        attempt.candidate.semantic_commitment != expected_semantics for attempt in position.attempts
    ):
        raise LearningStatusWireError(
            "completed position evaluator semantics drift from the manifest"
        )
    for attempt in position.attempts:
        _validate_attempt_manifest_policy(
            attempt,
            diagnostic_policy=learning_policy.diagnostic,
            phase_deadline_policy=phase_deadline_policy,
        )
    if position.capture is not None:
        _validate_capture_manifest_policy(
            position.capture,
            learning_policy.capture,
        )
    _validate_close_manifest_deadlines(
        position.close_evidence,
        phase_deadline_policy,
    )


def _validate_attempt_manifest_policy(
    attempt: LearningAttemptEvidence,
    *,
    diagnostic_policy: LearningPhasePolicy,
    phase_deadline_policy: PhaseDeadlinePolicy,
) -> None:
    _validate_candidate_manifest_policy(attempt.candidate, diagnostic_policy)
    if (
        attempt.evaluation is not None
        and attempt.evaluation.timing.duration_seconds
        > phase_deadline_policy.evaluation_phase_timeout_seconds
    ):
        raise LearningStatusWireError("evaluation timing exceeds the manifest phase deadline")


def _validate_candidate_manifest_policy(
    candidate: CandidateDiagnosticEvidence,
    policy: LearningPhasePolicy,
) -> None:
    if (
        candidate.reasoning_effort is not policy.effort
        or candidate.absolute_timeout_seconds != policy.absolute_timeout_seconds
        or candidate.no_progress_timeout_seconds != policy.no_progress_timeout_seconds
    ):
        raise LearningStatusWireError("diagnostic candidate policy drifted from the manifest")


def _validate_capture_manifest_policy(
    capture: LearningCaptureEvidence,
    policy: LearningPhasePolicy,
) -> None:
    if (
        capture.reasoning_effort is not policy.effort
        or capture.absolute_timeout_seconds != policy.absolute_timeout_seconds
    ):
        raise LearningStatusWireError("capture policy drifted from the manifest")
    if capture.timing.duration_seconds > policy.absolute_timeout_seconds:
        raise LearningStatusWireError("capture timing exceeds the manifest absolute timeout")


def _validate_close_manifest_deadlines(
    close: LearningPositionCloseEvidence,
    policy: PhaseDeadlinePolicy,
) -> None:
    phase_deadlines: tuple[tuple[MeasuredTiming, int], ...] = (
        (close.finalization_timing, policy.finalization_timeout_seconds),
        (close.memory_cleanup_timing, policy.memory_cleanup_timeout_seconds),
        (close.environment_close_timing, policy.environment_close_timeout_seconds),
    )
    aggregate_deadline = sum(deadline for _, deadline in phase_deadlines)
    if (
        not close.diagnostic_stop_lifecycle_reused
        and type(close.agent_phase_close_timing) is MeasuredTiming
    ):
        phase_deadlines = (
            (
                close.agent_phase_close_timing,
                policy.agent_phase_close_timeout_seconds,
            ),
            *phase_deadlines,
        )
        aggregate_deadline += policy.agent_phase_close_timeout_seconds
    if close.timing.duration_seconds > aggregate_deadline:
        raise LearningStatusWireError("position close timing exceeds manifest lifecycle deadlines")
    if any(timing.duration_seconds > deadline for timing, deadline in phase_deadlines):
        raise LearningStatusWireError(
            "position lifecycle phase timing exceeds its manifest deadline"
        )


def encode_learning_execution_status(status: LearningExecutionStatus) -> bytes:
    """Return the unique canonical JSON bytes for one learning status."""

    if type(status) not in (LearningExecutionCompleted, LearningExecutionPartial):
        raise TypeError("status must be an exact LearningExecutionStatus")
    schema_version = _status_schema_version(status)
    payload = (
        _completed_payload(status, schema_version=schema_version)
        if type(status) is LearningExecutionCompleted
        else _partial_payload(status, schema_version=schema_version)
    )
    return _canonical_bytes(payload)


def decode_learning_execution_status(
    encoded: bytes,
    *,
    manifest_bytes: bytes,
) -> LearningExecutionStatus:
    """Strictly decode and bind a canonical status to exact manifest bytes."""

    try:
        raw = _strict_canonical_json(encoded)
        schema_version = _require_string(raw.get("schema_version"), "schema_version")
        if schema_version not in (
            _LEARNING_EXECUTION_STATUS_SCHEMA_VERSION_V1,
            _LEARNING_EXECUTION_STATUS_SCHEMA_VERSION_V2,
            LEARNING_EXECUTION_STATUS_SCHEMA_VERSION,
        ):
            raise LearningStatusWireError("learning status schema_version is invalid")
        status_name = _require_string(raw.get("status"), "status")
        if status_name == "completed":
            status = _decode_completed(raw, schema_version=schema_version)
        elif status_name == "partial":
            status = _decode_partial(raw, schema_version=schema_version)
        else:
            raise LearningStatusWireError("learning status has an unexpected schema")
        if status.manifest_source != build_learning_manifest_source_seal(manifest_bytes):
            raise LearningStatusWireError("learning manifest bytes drift from status")
        if (
            schema_version != _LEARNING_EXECUTION_STATUS_SCHEMA_VERSION_V2
            and encode_learning_execution_status(status) != encoded
        ):
            raise LearningStatusWireError("learning status bytes are not canonical")
        validate_learning_execution_status_for_manifest(
            status,
            manifest_bytes=manifest_bytes,
        )
        return status
    except LearningStatusWireError:
        raise
    except (TypeError, ValueError) as error:
        raise LearningStatusWireError(str(error)) from error


def validate_learning_execution_status_for_manifest(
    status: LearningExecutionStatus,
    *,
    manifest_bytes: bytes,
) -> None:
    """Validate an exact run/position partition against the sealed manifest bytes."""

    if type(status) not in (LearningExecutionCompleted, LearningExecutionPartial):
        raise TypeError("status must be an exact LearningExecutionStatus")
    if status.manifest_source != build_learning_manifest_source_seal(manifest_bytes):
        raise LearningStatusWireError("learning manifest bytes drift from status")
    try:
        manifest = decode_learning_protocol_manifest(manifest_bytes)
    except (TypeError, ValueError) as error:
        raise LearningStatusWireError("learning manifest bytes are invalid") from error
    if type(status) is LearningExecutionCompleted:
        _validate_completed_manifest_partition(status, manifest)
    else:
        _validate_partial_manifest_partition(status, manifest)


def _validate_completed_manifest_partition(
    status: LearningExecutionCompleted,
    manifest: LearningProtocolManifest,
) -> None:
    if tuple(run.run_id for run in status.completed_runs) != tuple(
        run.run_id for run in manifest.runs
    ):
        raise LearningStatusWireError("completed status must exactly cover manifest run ids")
    for commitment, plan in zip(status.completed_runs, manifest.runs, strict=True):
        _validate_completed_run_against_plan(commitment, plan)


def _validate_partial_manifest_partition(
    status: LearningExecutionPartial,
    manifest: LearningProtocolManifest,
) -> None:
    plans_by_id = {run.run_id: run for run in manifest.runs}
    completed_by_id = {run.run_id: run for run in status.completed_runs}
    partial_by_id = {run.run_id: run for run in status.partial_runs}
    suffix_by_id = {suffix.run_id: suffix for suffix in status.remaining_not_started}

    for commitments, label in (
        (completed_by_id, "completed run"),
        (partial_by_id, "partial run"),
        (suffix_by_id, "NotStarted suffix"),
    ):
        unexpected = set(commitments) - set(plans_by_id)
        if unexpected:
            raise LearningStatusWireError(f"{label} is not present in the manifest")

    run_state: dict[str, str] = {}
    for plan in manifest.runs:
        completed = completed_by_id.get(plan.run_id)
        partial = partial_by_id.get(plan.run_id)
        suffix = suffix_by_id.get(plan.run_id)
        if completed is not None:
            _validate_completed_run_against_plan(completed, plan)
            if partial is not None or suffix is not None:
                raise LearningStatusWireError(
                    "completed manifest run cannot retain partial or NotStarted state"
                )
            run_state[plan.run_id] = "completed"
            continue
        if partial is not None:
            _validate_partial_run_against_plan(partial, suffix, plan)
            run_state[plan.run_id] = "partial"
            continue
        if suffix is None:
            raise LearningStatusWireError(
                "partial status does not exactly partition every manifest run"
            )
        _validate_suffix_identity(suffix.run_id, suffix.manifest_ordinal, plan)
        if suffix.task_positions != plan.task_positions:
            raise LearningStatusWireError(
                "wholly NotStarted suffix must exactly cover manifest positions"
            )
        run_state[plan.run_id] = "not_started"

    for lane in manifest.lane_protocol.lanes:
        lane_states = tuple(run_state[run_id] for run_id in lane.ordered_run_ids)
        _validate_lane_state_order(lane_states)


def _validate_completed_run_against_plan(
    commitment: LearningCompletedRunCommitment,
    plan: LearningRunPlan,
) -> None:
    _validate_run_identity(commitment.run_id, commitment.manifest_ordinal, plan)
    positions = tuple(position.task_position for position in commitment.completed_positions)
    if positions != plan.task_positions:
        raise LearningStatusWireError("completed run position coverage drifts from the manifest")


def _validate_partial_run_against_plan(
    commitment: LearningPartialRunCommitment,
    suffix: LearningNotStartedRunSuffix | None,
    plan: LearningRunPlan,
) -> None:
    _validate_run_identity(commitment.run_id, commitment.manifest_ordinal, plan)
    if commitment.active_task_position not in plan.task_positions:
        raise LearningStatusWireError("partial run active position is not present in the manifest")
    completed_positions = tuple(
        position.task_position for position in commitment.completed_positions
    )
    expected_completed = plan.task_positions[: commitment.active_task_position - 1]
    if completed_positions != expected_completed:
        raise LearningStatusWireError(
            "partial run completed positions drift from the manifest prefix"
        )
    expected_not_started = plan.task_positions[commitment.active_task_position :]
    if not expected_not_started:
        if suffix is not None:
            raise LearningStatusWireError(
                "partial run at its final position cannot retain a NotStarted suffix"
            )
        return
    if suffix is None:
        raise LearningStatusWireError("partial run is missing its exact manifest NotStarted suffix")
    _validate_suffix_identity(suffix.run_id, suffix.manifest_ordinal, plan)
    if suffix.task_positions != expected_not_started:
        raise LearningStatusWireError(
            "partial run NotStarted suffix drifts from manifest positions"
        )


def _validate_run_identity(
    run_id: str,
    manifest_ordinal: int,
    plan: LearningRunPlan,
) -> None:
    if run_id != plan.run_id or manifest_ordinal != plan.planned_ordinal:
        raise LearningStatusWireError("run identity or ordinal drifts from the manifest")


def _validate_suffix_identity(
    run_id: str,
    manifest_ordinal: int,
    plan: LearningRunPlan,
) -> None:
    if run_id != plan.run_id or manifest_ordinal != plan.planned_ordinal:
        raise LearningStatusWireError(
            "NotStarted suffix identity or ordinal drifts from the manifest"
        )


def _validate_lane_state_order(states: tuple[str, ...]) -> None:
    not_started_seen = False
    for state in states:
        if state == "not_started":
            not_started_seen = True
            continue
        if state not in {"completed", "partial"} or not_started_seen:
            raise LearningStatusWireError("learning status violates manifest lane order")


def _status_schema_version(status: LearningExecutionStatus) -> str:
    commitments = status.completed_runs + (
        () if type(status) is LearningExecutionCompleted else status.partial_runs
    )
    projection_presence = tuple(run.observability is not None for run in commitments)
    if projection_presence and not all(projection_presence):
        if any(projection_presence):
            raise LearningStatusWireError(
                "learning status cannot mix projected and legacy run commitments"
            )
        return _LEARNING_EXECUTION_STATUS_SCHEMA_VERSION_V1
    if projection_presence and not any(projection_presence):
        return _LEARNING_EXECUTION_STATUS_SCHEMA_VERSION_V1
    return LEARNING_EXECUTION_STATUS_SCHEMA_VERSION


def _completed_payload(
    status: LearningExecutionCompleted,
    *,
    schema_version: str,
) -> dict[str, Any]:
    return {
        "schema_version": schema_version,
        "workflow": LEARNING_EXECUTION_WORKFLOW,
        "status": "completed",
        "manifest_source": _seal_payload(status.manifest_source),
        "completed_runs": [
            _completed_run_payload(run, schema_version=schema_version)
            for run in status.completed_runs
        ],
        "remaining_not_started": [],
        "protocol_complete": status.protocol_complete,
        "memory_audit_completed": status.memory_audit_completed,
        "summary_generated": status.summary_generated,
        "formal_score_allowed": status.formal_score_allowed,
        "formal_score_generated": status.formal_score_generated,
    }


def _partial_payload(
    status: LearningExecutionPartial,
    *,
    schema_version: str,
) -> dict[str, Any]:
    return {
        "schema_version": schema_version,
        "workflow": LEARNING_EXECUTION_WORKFLOW,
        "status": "partial",
        "manifest_source": _seal_payload(status.manifest_source),
        "completed_runs": [
            _completed_run_payload(run, schema_version=schema_version)
            for run in status.completed_runs
        ],
        "partial_runs": [
            _partial_run_payload(run, schema_version=schema_version) for run in status.partial_runs
        ],
        "remaining_not_started": [
            {
                "run_id": suffix.run_id,
                "manifest_ordinal": suffix.manifest_ordinal,
                "task_positions": list(suffix.task_positions),
            }
            for suffix in status.remaining_not_started
        ],
        "reason": status.reason.value,
        "protocol_complete": status.protocol_complete,
        "memory_audit_completed": status.memory_audit_completed,
        "summary_generated": status.summary_generated,
        "formal_score_allowed": status.formal_score_allowed,
        "formal_score_generated": status.formal_score_generated,
    }


def _completed_run_payload(
    run: LearningCompletedRunCommitment,
    *,
    schema_version: str,
) -> dict[str, Any]:
    payload = {
        "run_id": run.run_id,
        "manifest_ordinal": run.manifest_ordinal,
        "completed_positions": [
            {
                "task_position": position.task_position,
                "evidence": _seal_payload(position.evidence),
            }
            for position in run.completed_positions
        ],
        "evidence": _seal_payload(run.evidence),
    }
    if schema_version != _LEARNING_EXECUTION_STATUS_SCHEMA_VERSION_V1:
        if run.observability is None:
            raise LearningStatusWireError("projected completed run is missing observability")
        payload["observability"] = learning_run_observability_payload(run.observability)
    return payload


def _partial_run_payload(
    run: LearningPartialRunCommitment,
    *,
    schema_version: str,
) -> dict[str, Any]:
    payload = {
        "run_id": run.run_id,
        "manifest_ordinal": run.manifest_ordinal,
        "active_task_position": run.active_task_position,
        "completed_positions": [
            {
                "task_position": position.task_position,
                "evidence": _seal_payload(position.evidence),
            }
            for position in run.completed_positions
        ],
        "evidence": _seal_payload(run.evidence),
    }
    if schema_version != _LEARNING_EXECUTION_STATUS_SCHEMA_VERSION_V1:
        if run.observability is None:
            raise LearningStatusWireError("projected partial run is missing observability")
        payload["observability"] = learning_run_observability_payload(run.observability)
    return payload


def learning_run_observability_payload(
    observability: LearningRunObservabilityProjection,
) -> dict[str, object]:
    """Return the fixed public JSON projection without evidence identities."""

    if type(observability) is not LearningRunObservabilityProjection:
        raise TypeError("observability must be an exact LearningRunObservabilityProjection")
    return {
        "diagnostic_attempt_count": observability.diagnostic_attempt_count,
        "fresh_evaluation_count": observability.fresh_evaluation_count,
        "reused_evaluation_count": observability.reused_evaluation_count,
        "capture_attempt_count": observability.capture_attempt_count,
        "memory_write_observed_count": observability.memory_write_observed_count,
        "n_plus_1_recall_opportunity_count": (observability.n_plus_1_recall_opportunity_count),
        "n_plus_1_recall_observed_count": (observability.n_plus_1_recall_observed_count),
        "n_plus_1_application_opportunity_count": (
            observability.n_plus_1_application_opportunity_count
        ),
        "n_plus_1_application_observed_count": (observability.n_plus_1_application_observed_count),
        "agent_timing": _timing_projection_payload(observability.agent_timing),
        "evaluation_timing": _timing_projection_payload(observability.evaluation_timing),
        "capture_timing": _timing_projection_payload(observability.capture_timing),
        "cleanup_timing": _timing_projection_payload(observability.cleanup_timing),
        "partial_reason": (
            None if observability.partial_reason is None else observability.partial_reason.value
        ),
        "partial_subreason": (
            None
            if observability.partial_subreason is None
            else observability.partial_subreason.value
        ),
    }


def _timing_projection_payload(
    timing: LearningTimingProjection,
) -> dict[str, int | float]:
    return {
        "measured_count": timing.measured_count,
        "measured_seconds": float(timing.measured_seconds),
        "reused_count": timing.reused_count,
        "not_run_count": timing.not_run_count,
    }


def _seal_payload(seal: LearningArtifactSeal) -> dict[str, object]:
    return {"sha256": seal.sha256, "byte_count": seal.byte_count}


def _decode_completed(
    raw: dict[str, object],
    *,
    schema_version: str,
) -> LearningExecutionCompleted:
    _require_exact_fields(
        raw,
        {
            "schema_version",
            "workflow",
            "status",
            "manifest_source",
            "completed_runs",
            "remaining_not_started",
            "protocol_complete",
            "memory_audit_completed",
            "summary_generated",
            "formal_score_allowed",
            "formal_score_generated",
        },
        "completed learning status",
    )
    _require_header(raw, "completed", schema_version=schema_version)
    if _require_list(raw["remaining_not_started"], "remaining_not_started"):
        raise LearningStatusWireError("completed status cannot retain NotStarted work")
    return LearningExecutionCompleted(
        manifest_source=_decode_seal(raw["manifest_source"], "manifest_source"),
        completed_runs=tuple(
            _decode_completed_run(value, schema_version=schema_version)
            for value in _require_list(raw["completed_runs"], "completed_runs")
        ),
        protocol_complete=_require_boolean(
            raw["protocol_complete"],
            "protocol_complete",
        ),
        memory_audit_completed=_require_boolean(
            raw["memory_audit_completed"],
            "memory_audit_completed",
        ),
        summary_generated=_require_boolean(
            raw["summary_generated"],
            "summary_generated",
        ),
        formal_score_allowed=_require_boolean(
            raw["formal_score_allowed"],
            "formal_score_allowed",
        ),
        formal_score_generated=_require_boolean(
            raw["formal_score_generated"],
            "formal_score_generated",
        ),
    )


def _decode_partial(
    raw: dict[str, object],
    *,
    schema_version: str,
) -> LearningExecutionPartial:
    _require_exact_fields(
        raw,
        {
            "schema_version",
            "workflow",
            "status",
            "manifest_source",
            "completed_runs",
            "partial_runs",
            "remaining_not_started",
            "reason",
            "protocol_complete",
            "memory_audit_completed",
            "summary_generated",
            "formal_score_allowed",
            "formal_score_generated",
        },
        "partial learning status",
    )
    _require_header(raw, "partial", schema_version=schema_version)
    try:
        reason = LearningPartialReason(_require_string(raw["reason"], "reason"))
    except ValueError as error:
        raise LearningStatusWireError("partial learning reason is invalid") from error
    return LearningExecutionPartial(
        manifest_source=_decode_seal(raw["manifest_source"], "manifest_source"),
        completed_runs=tuple(
            _decode_completed_run(value, schema_version=schema_version)
            for value in _require_list(raw["completed_runs"], "completed_runs")
        ),
        partial_runs=tuple(
            _decode_partial_run(value, schema_version=schema_version)
            for value in _require_list(raw["partial_runs"], "partial_runs")
        ),
        remaining_not_started=tuple(
            _decode_not_started_suffix(value)
            for value in _require_list(
                raw["remaining_not_started"],
                "remaining_not_started",
            )
        ),
        reason=reason,
        protocol_complete=_require_boolean(
            raw["protocol_complete"],
            "protocol_complete",
        ),
        memory_audit_completed=_require_boolean(
            raw["memory_audit_completed"],
            "memory_audit_completed",
        ),
        summary_generated=_require_boolean(
            raw["summary_generated"],
            "summary_generated",
        ),
        formal_score_allowed=_require_boolean(
            raw["formal_score_allowed"],
            "formal_score_allowed",
        ),
        formal_score_generated=_require_boolean(
            raw["formal_score_generated"],
            "formal_score_generated",
        ),
    )


def _decode_partial_run(
    value: object,
    *,
    schema_version: str,
) -> LearningPartialRunCommitment:
    raw = _require_mapping(value, "partial run")
    fields = {
        "run_id",
        "manifest_ordinal",
        "active_task_position",
        "completed_positions",
        "evidence",
    }
    if schema_version != _LEARNING_EXECUTION_STATUS_SCHEMA_VERSION_V1:
        fields.add("observability")
    _require_exact_fields(
        raw,
        fields,
        "partial run",
    )
    return LearningPartialRunCommitment(
        run_id=_require_string(raw["run_id"], "partial run id"),
        manifest_ordinal=_require_positive_integer(
            raw["manifest_ordinal"],
            "partial run manifest_ordinal",
        ),
        active_task_position=_require_positive_integer(
            raw["active_task_position"],
            "active_task_position",
        ),
        completed_positions=tuple(
            _decode_position(position)
            for position in _require_list(
                raw["completed_positions"],
                "partial completed_positions",
            )
        ),
        evidence=_decode_seal(raw["evidence"], "partial run evidence"),
        observability=(
            None
            if schema_version == _LEARNING_EXECUTION_STATUS_SCHEMA_VERSION_V1
            else _decode_observability(
                raw["observability"],
                partial=True,
                schema_version=schema_version,
            )
        ),
    )


def _decode_not_started_suffix(value: object) -> LearningNotStartedRunSuffix:
    raw = _require_mapping(value, "NotStarted run suffix")
    _require_exact_fields(
        raw,
        {"run_id", "manifest_ordinal", "task_positions"},
        "NotStarted run suffix",
    )
    return LearningNotStartedRunSuffix(
        run_id=_require_string(raw["run_id"], "NotStarted run id"),
        manifest_ordinal=_require_positive_integer(
            raw["manifest_ordinal"],
            "NotStarted manifest_ordinal",
        ),
        task_positions=tuple(
            _require_positive_integer(position, "NotStarted task_position")
            for position in _require_list(raw["task_positions"], "task_positions")
        ),
    )


def _decode_completed_run(
    value: object,
    *,
    schema_version: str,
) -> LearningCompletedRunCommitment:
    raw = _require_mapping(value, "completed run")
    fields = {
        "run_id",
        "manifest_ordinal",
        "completed_positions",
        "evidence",
    }
    if schema_version != _LEARNING_EXECUTION_STATUS_SCHEMA_VERSION_V1:
        fields.add("observability")
    _require_exact_fields(
        raw,
        fields,
        "completed run",
    )
    return LearningCompletedRunCommitment(
        run_id=_require_string(raw["run_id"], "run_id"),
        manifest_ordinal=_require_positive_integer(
            raw["manifest_ordinal"],
            "manifest_ordinal",
        ),
        completed_positions=tuple(
            _decode_position(position)
            for position in _require_list(
                raw["completed_positions"],
                "completed_positions",
            )
        ),
        evidence=_decode_seal(raw["evidence"], "run evidence"),
        observability=(
            None
            if schema_version == _LEARNING_EXECUTION_STATUS_SCHEMA_VERSION_V1
            else _decode_observability(
                raw["observability"],
                partial=False,
                schema_version=schema_version,
            )
        ),
    )


def _decode_observability(
    value: object,
    *,
    partial: bool,
    schema_version: str,
) -> LearningRunObservabilityProjection:
    raw = _require_mapping(value, "run observability")
    fields = {
        "diagnostic_attempt_count",
        "fresh_evaluation_count",
        "reused_evaluation_count",
        "capture_attempt_count",
        "memory_write_observed_count",
        "n_plus_1_recall_opportunity_count",
        "n_plus_1_recall_observed_count",
        "n_plus_1_application_opportunity_count",
        "n_plus_1_application_observed_count",
        "agent_timing",
        "evaluation_timing",
        "capture_timing",
        "cleanup_timing",
        "partial_reason",
    }
    if schema_version == LEARNING_EXECUTION_STATUS_SCHEMA_VERSION:
        fields.add("partial_subreason")
    _require_exact_fields(
        raw,
        fields,
        "run observability",
    )
    reason_value = raw["partial_reason"]
    if reason_value is None:
        reason = None
    else:
        try:
            reason = LearningPartialReason(
                _require_string(reason_value, "observability partial_reason")
            )
        except ValueError as error:
            raise LearningStatusWireError("observability Partial reason is invalid") from error
    if partial is (reason is None):
        raise LearningStatusWireError("observability Partial reason does not match run state")
    subreason_value = raw.get("partial_subreason")
    if subreason_value is None:
        subreason = None
    else:
        try:
            subreason = LearningPartialSubreason(
                _require_string(
                    subreason_value,
                    "observability partial_subreason",
                )
            )
        except ValueError as error:
            raise LearningStatusWireError("observability Partial subreason is invalid") from error
    return LearningRunObservabilityProjection(
        diagnostic_attempt_count=_require_non_negative_integer(
            raw["diagnostic_attempt_count"],
            "diagnostic_attempt_count",
        ),
        fresh_evaluation_count=_require_non_negative_integer(
            raw["fresh_evaluation_count"],
            "fresh_evaluation_count",
        ),
        reused_evaluation_count=_require_non_negative_integer(
            raw["reused_evaluation_count"],
            "reused_evaluation_count",
        ),
        capture_attempt_count=_require_non_negative_integer(
            raw["capture_attempt_count"],
            "capture_attempt_count",
        ),
        memory_write_observed_count=_require_non_negative_integer(
            raw["memory_write_observed_count"],
            "memory_write_observed_count",
        ),
        n_plus_1_recall_opportunity_count=_require_non_negative_integer(
            raw["n_plus_1_recall_opportunity_count"],
            "n_plus_1_recall_opportunity_count",
        ),
        n_plus_1_recall_observed_count=_require_non_negative_integer(
            raw["n_plus_1_recall_observed_count"],
            "n_plus_1_recall_observed_count",
        ),
        n_plus_1_application_opportunity_count=_require_non_negative_integer(
            raw["n_plus_1_application_opportunity_count"],
            "n_plus_1_application_opportunity_count",
        ),
        n_plus_1_application_observed_count=_require_non_negative_integer(
            raw["n_plus_1_application_observed_count"],
            "n_plus_1_application_observed_count",
        ),
        agent_timing=_decode_timing_projection(raw["agent_timing"], "agent_timing"),
        evaluation_timing=_decode_timing_projection(
            raw["evaluation_timing"],
            "evaluation_timing",
        ),
        capture_timing=_decode_timing_projection(
            raw["capture_timing"],
            "capture_timing",
        ),
        cleanup_timing=_decode_timing_projection(
            raw["cleanup_timing"],
            "cleanup_timing",
        ),
        partial_reason=reason,
        partial_subreason=subreason,
    )


def _decode_timing_projection(
    value: object,
    label: str,
) -> LearningTimingProjection:
    raw = _require_mapping(value, label)
    _require_exact_fields(
        raw,
        {"measured_count", "measured_seconds", "reused_count", "not_run_count"},
        label,
    )
    return LearningTimingProjection(
        measured_count=_require_non_negative_integer(
            raw["measured_count"],
            f"{label}.measured_count",
        ),
        measured_seconds=_require_finite_non_negative_number(
            raw["measured_seconds"],
            f"{label}.measured_seconds",
        ),
        reused_count=_require_non_negative_integer(
            raw["reused_count"],
            f"{label}.reused_count",
        ),
        not_run_count=_require_non_negative_integer(
            raw["not_run_count"],
            f"{label}.not_run_count",
        ),
    )


def _decode_position(value: object) -> LearningPositionCommitment:
    raw = _require_mapping(value, "completed position")
    _require_exact_fields(
        raw,
        {"task_position", "evidence"},
        "completed position",
    )
    return LearningPositionCommitment(
        task_position=_require_positive_integer(
            raw["task_position"],
            "task_position",
        ),
        evidence=_decode_seal(raw["evidence"], "position evidence"),
    )


def _decode_seal(value: object, label: str) -> LearningArtifactSeal:
    raw = _require_mapping(value, label)
    _require_exact_fields(raw, {"sha256", "byte_count"}, label)
    return LearningArtifactSeal(
        sha256=_require_string(raw["sha256"], f"{label}.sha256"),
        byte_count=_require_positive_integer(
            raw["byte_count"],
            f"{label}.byte_count",
        ),
    )


def _require_header(
    raw: dict[str, object],
    status: str,
    *,
    schema_version: str,
) -> None:
    if raw["schema_version"] != schema_version:
        raise LearningStatusWireError("learning status schema_version is invalid")
    if raw["workflow"] != LEARNING_EXECUTION_WORKFLOW:
        raise LearningStatusWireError("learning status workflow is invalid")
    if raw["status"] != status:
        raise LearningStatusWireError("learning status discriminant is invalid")


def _canonical_bytes(value: object) -> bytes:
    return json.dumps(
        value,
        allow_nan=False,
        ensure_ascii=True,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")


def _strict_canonical_json(value: bytes) -> dict[str, object]:
    if type(value) is not bytes or not value:
        raise LearningStatusWireError("learning status must be non-empty exact bytes")
    if len(value) > _MAX_CANONICAL_ARTIFACT_BYTES:
        raise LearningStatusWireError("learning status must be bounded to 1 MiB")
    try:
        decoded = json.loads(
            value.decode("utf-8"),
            object_pairs_hook=_unique_json_object,
            parse_constant=_reject_json_constant,
        )
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as error:
        raise LearningStatusWireError("learning status JSON is invalid") from error
    return _require_mapping(decoded, "learning status")


def _unique_json_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON object key")
        result[key] = value
    return result


def _reject_json_constant(value: str) -> None:
    raise ValueError(f"invalid JSON constant: {value}")


def _require_exact_fields(
    value: dict[str, object],
    fields: set[str],
    label: str,
) -> None:
    if set(value) != fields:
        raise LearningStatusWireError(f"{label} has an unexpected schema")


def _require_mapping(value: object, label: str) -> dict[str, object]:
    if type(value) is not dict or any(type(key) is not str for key in value):
        raise LearningStatusWireError(f"{label} must be an object")
    return value


def _require_list(value: object, label: str) -> list[object]:
    if type(value) is not list:
        raise LearningStatusWireError(f"{label} must be a list")
    return value


def _require_string(value: object, label: str) -> str:
    if type(value) is not str or not value:
        raise LearningStatusWireError(f"{label} must be a non-empty string")
    return value


def _require_boolean(value: object, label: str) -> bool:
    if type(value) is not bool:
        raise LearningStatusWireError(f"{label} must be a bool")
    return value


def _require_positive_integer(value: object, label: str) -> int:
    if type(value) is not int or value <= 0:
        raise LearningStatusWireError(f"{label} must be a positive integer")
    return value


def _require_non_negative_integer(value: object, label: str) -> int:
    if type(value) is not int or value < 0:
        raise LearningStatusWireError(f"{label} must be a non-negative integer")
    return value


def _require_finite_non_negative_number(value: object, label: str) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not isfinite(value)
        or value < 0
    ):
        raise LearningStatusWireError(f"{label} must be a finite non-negative number")
    return float(value)
