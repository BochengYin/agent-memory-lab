from __future__ import annotations

import hashlib
import json
from dataclasses import fields, replace

import pytest

from agent_memory_lab.execution.learning_diagnostic_supervisor import (
    DiagnosticAgentCloseFailureCategory,
    DiagnosticAgentCloseFailureObservation,
    DiagnosticAgentCloseOperation,
    DiagnosticControlStep,
    DiagnosticControlStepEvidence,
    DiagnosticControlStepStatus,
    DiagnosticStopLifecycleEvidence,
)
from agent_memory_lab.execution.learning_liveness import (
    AgentPhaseStopEvidence,
    AgentPhaseStopReason,
)
from agent_memory_lab.experiment_orchestrator.learning_evaluation import (
    AgentPhaseCloseEvidenceRejectionReason,
    CandidateDiagnosticEvidence,
    DiagnosticEvaluationEvidence,
    LearningActivePositionEvidence,
    LearningAgentPhaseCloseFailureCategory,
    LearningAgentPhaseCloseOperation,
    LearningAttemptEvidence,
    LearningDiagnosticStopIdentity,
    LearningFinalizationFailureReason,
    LearningMemoryCleanupFailureReason,
    LearningPositionCloseEvidence,
    LearningPositionResult,
    LearningPositionStopReason,
    LearningSequenceFinished,
    LearningSequencePartial,
    LearningTaskVerdict,
)
from agent_memory_lab.experiment_orchestrator.learning_evidence_encoder import (
    _close_payload,
    _diagnostic_control_step_payload,
    encode_learning_position_result,
    encode_learning_sequence_partial,
    seal_learning_position_result,
    seal_learning_sequence_finished,
    seal_learning_sequence_partial,
)
from agent_memory_lab.experiment_orchestrator.learning_manifest import (
    EVALUATION_REUSE_POLICY_ID,
    LEARNING_PROTOCOL_MANIFEST_SCHEMA_VERSION,
    TIMING_EVIDENCE_SCHEMA_ID,
    LearningProtocolManifest,
    LearningScheduleScope,
    encode_learning_protocol_manifest,
)
from agent_memory_lab.experiment_orchestrator.learning_status import (
    LearningStatusWireError,
    build_learning_execution_status,
    build_learning_manifest_source_seal,
    decode_learning_execution_status,
    encode_learning_execution_status,
)
from agent_memory_lab.model_gateway import AgentPhaseCloseFailureReason
from agent_memory_lab.models.experiment import (
    FormalExecutionDispatchPolicy,
    FormalExecutionLane,
    FormalExecutionLaneProtocol,
)
from agent_memory_lab.models.learning_evidence import (
    EvaluationSemanticCommitment,
    MeasuredTiming,
    NotRunReasonCode,
    NotRunTiming,
    ReusedTiming,
)
from agent_memory_lab.models.learning_execution import (
    LearningArtifactSeal,
    LearningCompletedRunCommitment,
    LearningExecutionCompleted,
    LearningExecutionPartial,
    LearningNotStartedRunSuffix,
    LearningPartialReason,
    LearningPartialRunCommitment,
    LearningPositionCommitment,
)
from agent_memory_lab.models.learning_plan import (
    LearningPositionPlan,
    LearningRunPlan,
    learning_run_plan_sha256,
)
from agent_memory_lab.models.learning_protocol import (
    CANONICAL_LEARNING_V1_POLICY,
    LEARNING_CAPTURE_PROMPT_TEMPLATE_SHA256,
    LearningPhaseEffort,
)
from agent_memory_lab.models.memory import (
    MemoryCleanupAttribution,
    MemoryCleanupErrnoClass,
    MemoryCleanupFailureKind,
    MemoryCleanupFailureObservation,
    MemoryCleanupFailureOperation,
    MemoryCleanupFailurePoint,
)
from agent_memory_lab.models.policies import PhaseDeadlinePolicy


def _seal(marker: str, byte_count: int) -> LearningArtifactSeal:
    return LearningArtifactSeal(marker * 64, byte_count)


def _completed_run() -> LearningCompletedRunCommitment:
    return LearningCompletedRunCommitment(
        run_id="run-1",
        manifest_ordinal=1,
        completed_positions=(
            LearningPositionCommitment(
                task_position=1,
                evidence=_seal("b", 17),
            ),
        ),
        evidence=_seal("c", 41),
    )


def _semantic_commitment(seed: str) -> EvaluationSemanticCommitment:
    return EvaluationSemanticCommitment(
        evaluator_id="learning-evaluator",
        evaluator_runtime_sha256=seed * 64,
        evaluator_configuration_sha256=seed * 64,
        invocation_plan_sha256=seed * 64,
        authoritative_guard_assets_sha256=seed * 64,
        evaluation_request_context_sha256=seed * 64,
    )


def _run_plan(
    run_id: str,
    ordinal: int,
    *,
    coding_agent_id: str = "codex",
    position_count: int = 1,
) -> LearningRunPlan:
    return LearningRunPlan(
        run_id=run_id,
        planned_ordinal=ordinal,
        scenario_id="scenario-1",
        scenario_content_sha256="9" * 64,
        coding_agent_id=coding_agent_id,
        variant_id="ai-wiki",
        mechanism_id="ai-wiki",
        repetition=ordinal,
        positions=tuple(
            LearningPositionPlan(
                task_position=position,
                coding_task_id=f"task-{run_id}-{position}",
                evaluation_semantic_commitment=_semantic_commitment("abcdef"[position - 1]),
            )
            for position in range(1, position_count + 1)
        ),
    )


def _manifest_bytes(*runs: LearningRunPlan) -> bytes:
    coding_agents = tuple(dict.fromkeys(run.coding_agent_id for run in runs))
    lane_protocol = FormalExecutionLaneProtocol(
        dispatch_policy=FormalExecutionDispatchPolicy.PROVIDER_LANES_FIFO,
        max_concurrent_benchmark_runs=len(coding_agents),
        max_concurrent_per_lane=1,
        strict_serial_per_provider=True,
        lanes=tuple(
            FormalExecutionLane(
                lane_id=f"lane:{agent}:{agent}",
                lane_ordinal=ordinal,
                coding_agent_id=agent,
                provider_id=agent,
                ordered_run_ids=tuple(run.run_id for run in runs if run.coding_agent_id == agent),
            )
            for ordinal, agent in enumerate(coding_agents, start=1)
        ),
    )
    return encode_learning_protocol_manifest(
        LearningProtocolManifest(
            schema_version=LEARNING_PROTOCOL_MANIFEST_SCHEMA_VERSION,
            suite_id="learning-v1",
            suite_version="1.0.0",
            suite_content_sha256="8" * 64,
            scoring_protocol_id="learning-score-v1",
            coding_agent_ids=tuple(sorted({run.coding_agent_id for run in runs})),
            runs=runs,
            lane_protocol=lane_protocol,
            learning_policy=CANONICAL_LEARNING_V1_POLICY,
            phase_deadline_policy=PhaseDeadlinePolicy(2, 2, 2, 4, 2, 2, 2, 2),
            runtime_bindings=(),
            capture_prompt_sha256=LEARNING_CAPTURE_PROMPT_TEMPLATE_SHA256,
            evaluation_reuse_policy_id=EVALUATION_REUSE_POLICY_ID,
            timing_evidence_schema_id=TIMING_EVIDENCE_SCHEMA_ID,
            schedule_scope=LearningScheduleScope.DIAGNOSTIC_SUBSET,
        )
    )


def _timing(evidence_id: str, start: float, duration: float = 1.0) -> MeasuredTiming:
    return MeasuredTiming(
        evidence_id=evidence_id,
        clock_domain_id="status-test-clock",
        started_monotonic=start,
        ended_monotonic=start + duration,
        duration_seconds=duration,
    )


def _candidate(
    plan: LearningRunPlan,
    task_position: int,
    *,
    candidate_tree_sha256: str,
) -> CandidateDiagnosticEvidence:
    attempt_id = f"{plan.run_id}:position-{task_position}:attempt-1"
    return CandidateDiagnosticEvidence(
        attempt_id=attempt_id,
        task_position=task_position,
        attempt_number=1,
        agent_session_id=f"session:{plan.run_id}:position-{task_position}",
        provider_session_generation=task_position,
        memory_state_at_session_start_sha256=(None if task_position == 1 else "f" * 64),
        candidate_evidence_id=f"candidate:{plan.run_id}:position-{task_position}",
        delta_base_tree_sha256="0" * 64,
        evaluator_snapshot_tree_sha256=candidate_tree_sha256,
        candidate_snapshot_frozen=True,
        agent_write_grant_revoked=True,
        semantic_commitment=plan.position(task_position).evaluation_semantic_commitment,
        timing=_timing(f"agent:{plan.run_id}:position-{task_position}", 10.0),
        reasoning_effort=LearningPhaseEffort.MEDIUM,
        absolute_timeout_seconds=1800,
        no_progress_timeout_seconds=600,
    )


def _close(plan: LearningRunPlan, task_position: int) -> LearningPositionCloseEvidence:
    prefix = f"{plan.run_id}:position-{task_position}"
    return LearningPositionCloseEvidence(
        task_position=task_position,
        agent_session_id=f"session:{prefix}",
        terminal_memory_state_sha256="f" * 64,
        agent_phase_close_completed=True,
        agent_write_grant_revoked=True,
        agent_process_stopped=True,
        agent_process_reaped=True,
        agent_streams_drained=True,
        finalization_completed=True,
        finalization_failure_reason=LearningFinalizationFailureReason.NONE,
        memory_cleanup_completed=True,
        environment_closed=True,
        credential_state_destroyed=True,
        isolation_proven=True,
        diagnostic_stop_lifecycle_reused=False,
        timing=_timing(f"close:{prefix}", 100.0, 4.0),
        agent_phase_close_timing=_timing(f"agent-close:{prefix}", 100.0),
        finalization_timing=_timing(f"finalize:{prefix}", 101.0),
        memory_cleanup_timing=_timing(f"memory-cleanup:{prefix}", 102.0),
        environment_close_timing=_timing(f"environment-close:{prefix}", 103.0),
        credential_destruction_evidence_id=f"credential-destroyed:{prefix}",
        isolation_evidence_id=f"isolation:{prefix}",
    )


def test_close_payload_retains_typed_agent_phase_evidence_rejection() -> None:
    close = replace(
        _close(_run_plan("run-close-rejection", 1), 1),
        agent_phase_close_completed=False,
        agent_phase_close_failure_category=(
            LearningAgentPhaseCloseFailureCategory.EVIDENCE_INVALID
        ),
        agent_phase_close_evidence_rejection_reason=(
            AgentPhaseCloseEvidenceRejectionReason.ATTEMPT_ID_MISMATCH
        ),
    )

    assert _close_payload(close)["agent_phase_close_evidence_rejection_reason"] == (
        "attempt_id_mismatch"
    )


def test_close_payload_retains_payload_free_cleanup_operation_and_errno_class() -> None:
    close = replace(
        _close(_run_plan("run-cleanup-operation", 1), 1),
        memory_cleanup_completed=False,
        memory_cleanup_failure_reasons=(
            LearningMemoryCleanupFailureReason.RECONCILIATION_HARNESS_FAILED,
        ),
        memory_cleanup_failure_observations=(
            MemoryCleanupFailureObservation(
                point=MemoryCleanupFailurePoint.DURABLE_STATE,
                kind=MemoryCleanupFailureKind.CONTRIBUTION_EXCEPTION,
                attribution=MemoryCleanupAttribution.HARNESS,
                operation=MemoryCleanupFailureOperation.MOUNT_POINT_REMOVE,
                errno_class=MemoryCleanupErrnoClass.RESOURCE_BUSY,
            ),
        ),
    )

    assert _close_payload(close)["memory_cleanup_failure_observations"] == [
        {
            "point": "durable_state",
            "kind": "contribution_exception",
            "attribution": "harness",
            "occurrence_count": 1,
            "operation": "mount_point_remove",
            "errno_class": "resource_busy",
        }
    ]


def _solved_position(
    plan: LearningRunPlan,
    task_position: int,
    *,
    candidate_tree_sha256: str,
) -> LearningPositionResult:
    candidate = _candidate(
        plan,
        task_position,
        candidate_tree_sha256=candidate_tree_sha256,
    )
    feedback_not_run = NotRunTiming(
        evidence_id=f"feedback-not-run:{plan.run_id}:position-{task_position}",
        reason_code=NotRunReasonCode.TASK_PASSED,
    )
    evaluation = DiagnosticEvaluationEvidence(
        evaluation_id=f"evaluation:{plan.run_id}:position-{task_position}",
        source_attempt_id=candidate.attempt_id,
        task_position=task_position,
        evaluator_snapshot_tree_sha256=candidate_tree_sha256,
        target_passed=True,
        regression_passed=True,
        infrastructure_failure=False,
        semantic_commitment=candidate.semantic_commitment,
        timing=_timing(f"evaluation-timing:{plan.run_id}:position-{task_position}", 20.0),
        feedback_payload=None,
        feedback_projection_timing=feedback_not_run,
    )
    attempt = LearningAttemptEvidence(
        attempt_id=candidate.attempt_id,
        task_position=task_position,
        attempt_number=1,
        candidate=candidate,
        evaluation=evaluation,
        evaluation_reuse=None,
        feedback=None,
        feedback_projection_timing=feedback_not_run,
    )
    return LearningPositionResult(
        task_position=task_position,
        verdict=LearningTaskVerdict.SOLVED,
        attempts=(attempt,),
        first_green_attempt=1,
        capture=None,
        capture_timing=NotRunTiming(
            evidence_id=f"capture-not-run:{plan.run_id}:position-{task_position}",
            reason_code=NotRunReasonCode.TASK_SOLVED,
        ),
        close_evidence=_close(plan, task_position),
        stop_reason=LearningPositionStopReason.TARGET_AND_REGRESSION_PASSED,
    )


def _finished_result(plan: LearningRunPlan) -> LearningSequenceFinished:
    trees = "123456789abcdef"
    return LearningSequenceFinished(
        run_id=plan.run_id,
        run_plan_sha256=learning_run_plan_sha256(plan),
        positions=tuple(
            _solved_position(
                plan,
                task_position,
                candidate_tree_sha256=trees[task_position - 1] * 64,
            )
            for task_position in plan.task_positions
        ),
        learning_traces=(),
    )


def _partial_result(
    plan: LearningRunPlan,
    *,
    active_task_position: int,
    active_candidate_tree_sha256: str,
) -> LearningSequencePartial:
    completed = tuple(
        _solved_position(
            plan,
            task_position,
            candidate_tree_sha256=str(task_position) * 64,
        )
        for task_position in plan.task_positions[: active_task_position - 1]
    )
    return LearningSequencePartial(
        run_id=plan.run_id,
        run_plan_sha256=learning_run_plan_sha256(plan),
        completed_positions=completed,
        active_task_position=active_task_position,
        failure_code=LearningPartialReason.EXECUTION_INTERRUPTED,
        close_evidence=_close(plan, active_task_position),
        active_position_evidence=LearningActivePositionEvidence(
            task_position=active_task_position,
            attempts=(),
            active_candidate=_candidate(
                plan,
                active_task_position,
                candidate_tree_sha256=active_candidate_tree_sha256,
            ),
            diagnostic_stop=None,
            capture=None,
        ),
    )


def test_completed_learning_status_has_canonical_manifest_bound_round_trip() -> None:
    manifest_bytes = _manifest_bytes(_run_plan("run-1", 1))
    status = LearningExecutionCompleted(
        manifest_source=build_learning_manifest_source_seal(manifest_bytes),
        completed_runs=(_completed_run(),),
    )

    encoded = encode_learning_execution_status(status)

    expected_manifest_sha256 = hashlib.sha256(manifest_bytes).hexdigest().encode("ascii")
    expected = (
        b'{"completed_runs":[{"completed_positions":[{"evidence":'
        b'{"byte_count":17,"sha256":"'
        + b"b" * 64
        + b'"},"task_position":1}],"evidence":{"byte_count":41,"sha256":"'
        + b"c" * 64
        + b'"},"manifest_ordinal":1,"run_id":"run-1"}],'
        b'"formal_score_allowed":false,"formal_score_generated":false,'
        b'"manifest_source":{"byte_count":' + str(len(manifest_bytes)).encode("ascii") + b","
        b'"sha256":"'
        + expected_manifest_sha256
        + b'"},"memory_audit_completed":false,"protocol_complete":true,'
        b'"remaining_not_started":[],'
        b'"schema_version":"agent-memory-lab.learning-execution-status/v1",'
        b'"status":"completed","summary_generated":false,'
        b'"workflow":"evaluation_driven_learning"}'
    )
    assert encoded == expected
    decoded = decode_learning_execution_status(
        encoded,
        manifest_bytes=manifest_bytes,
    )
    assert decoded == status
    assert decoded.protocol_complete is True
    assert decoded.memory_audit_completed is False
    assert decoded.summary_generated is False
    assert decoded.formal_score_allowed is False
    assert decoded.formal_score_generated is False
    with pytest.raises(ValueError, match="formal score"):
        replace(status, formal_score_allowed=True)


def test_built_status_projects_payload_free_run_observability() -> None:
    completed_plan = _run_plan("run-1", 1)
    partial_plan = _run_plan("run-2", 2, position_count=2)
    manifest_bytes = _manifest_bytes(completed_plan, partial_plan)
    partial = replace(
        _partial_result(
            partial_plan,
            active_task_position=2,
            active_candidate_tree_sha256="a" * 64,
        ),
        failure_code=LearningPartialReason.EVALUATION_OPERATION_FAILED,
        active_position_evidence=replace(
            _partial_result(
                partial_plan,
                active_task_position=2,
                active_candidate_tree_sha256="a" * 64,
            ).active_position_evidence,
            evaluation_failure_timing=_timing("evaluation-failure:active", 50.0),
        ),
    )

    status = build_learning_execution_status(
        manifest_bytes=manifest_bytes,
        results=(_finished_result(completed_plan), partial),
    )

    assert type(status) is LearningExecutionPartial
    completed_observability = status.completed_runs[0].observability
    partial_observability = status.partial_runs[0].observability
    assert completed_observability is not None
    assert partial_observability is not None
    assert (
        completed_observability.diagnostic_attempt_count,
        completed_observability.fresh_evaluation_count,
        completed_observability.reused_evaluation_count,
        completed_observability.capture_attempt_count,
        completed_observability.memory_write_observed_count,
        completed_observability.n_plus_1_recall_opportunity_count,
        completed_observability.n_plus_1_recall_observed_count,
        completed_observability.n_plus_1_application_opportunity_count,
        completed_observability.n_plus_1_application_observed_count,
    ) == (1, 1, 0, 0, 0, 0, 0, 0, 0)
    assert (
        completed_observability.agent_timing.measured_count,
        completed_observability.agent_timing.measured_seconds,
        completed_observability.evaluation_timing.measured_count,
        completed_observability.evaluation_timing.measured_seconds,
        completed_observability.capture_timing.not_run_count,
        completed_observability.cleanup_timing.measured_count,
        completed_observability.cleanup_timing.measured_seconds,
    ) == (1, 1.0, 1, 1.0, 1, 4, 4.0)
    assert completed_observability.partial_reason is None

    # The active candidate and active close are real observed work even though
    # the position itself cannot be counted as completed.
    assert partial_observability.diagnostic_attempt_count == 2
    assert partial_observability.fresh_evaluation_count == 2
    assert partial_observability.evaluation_timing.measured_count == 2
    assert partial_observability.evaluation_timing.measured_seconds == 2.0
    assert partial_observability.agent_timing.measured_count == 2
    assert partial_observability.agent_timing.measured_seconds == 2.0
    assert partial_observability.cleanup_timing.measured_count == 8
    assert partial_observability.cleanup_timing.measured_seconds == 8.0
    assert partial_observability.partial_reason is LearningPartialReason.EVALUATION_OPERATION_FAILED

    payload = json.loads(encode_learning_execution_status(status))
    assert payload["completed_runs"][0]["observability"]["partial_reason"] is None
    assert payload["partial_runs"][0]["observability"]["partial_reason"] == (
        "evaluation_operation_failed"
    )
    assert set(payload["partial_runs"][0]["observability"]) == {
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
        "partial_subreason",
    }


def test_multiple_partial_run_reasons_survive_aggregate_interruption_status() -> None:
    codex_plan = _run_plan("run-codex", 1, coding_agent_id="codex")
    claude_plan = _run_plan("run-claude", 2, coding_agent_id="claude-code")
    manifest_bytes = _manifest_bytes(codex_plan, claude_plan)
    evaluation_prefix = _partial_result(
        codex_plan,
        active_task_position=1,
        active_candidate_tree_sha256="a" * 64,
    )
    evaluation_partial = replace(
        evaluation_prefix,
        active_position_evidence=replace(
            evaluation_prefix.active_position_evidence,
            evaluation_failure_timing=_timing("evaluation-failure:active", 50.0),
        ),
        failure_code=LearningPartialReason.EVALUATION_OPERATION_FAILED,
    )
    close_partial = replace(
        _partial_result(
            claude_plan,
            active_task_position=1,
            active_candidate_tree_sha256="b" * 64,
        ),
        failure_code=LearningPartialReason.POSITION_CLOSE_UNPROVEN,
        close_evidence=None,
    )

    status = build_learning_execution_status(
        manifest_bytes=manifest_bytes,
        results=(evaluation_partial, close_partial),
    )

    assert type(status) is LearningExecutionPartial
    assert status.reason is LearningPartialReason.EXECUTION_INTERRUPTED
    assert tuple(
        run.observability.partial_reason
        for run in status.partial_runs
        if run.observability is not None
    ) == (
        LearningPartialReason.EVALUATION_OPERATION_FAILED,
        LearningPartialReason.POSITION_CLOSE_UNPROVEN,
    )
    encoded = encode_learning_execution_status(status)
    assert b'"schema_version":"agent-memory-lab.learning-execution-status/v3"' in encoded
    assert (
        decode_learning_execution_status(
            encoded,
            manifest_bytes=manifest_bytes,
        )
        == status
    )


@pytest.mark.parametrize(
    "drift_kind",
    ("candidate_policy", "evaluation_deadline", "close_phase_deadline"),
)
def test_completed_status_rejects_manifest_execution_policy_drift(
    drift_kind: str,
) -> None:
    plan = _run_plan("run-1", 1)
    manifest_bytes = _manifest_bytes(plan)
    result = _finished_result(plan)
    position = result.positions[0]
    if drift_kind == "candidate_policy":
        object.__setattr__(
            position.attempts[0].candidate,
            "absolute_timeout_seconds",
            999_999,
        )
    elif drift_kind == "evaluation_deadline":
        evaluation = position.attempts[0].evaluation
        assert evaluation is not None
        object.__setattr__(
            evaluation.timing,
            "ended_monotonic",
            evaluation.timing.started_monotonic + 5.0,
        )
        object.__setattr__(evaluation.timing, "duration_seconds", 5.0)
    else:
        close = position.close_evidence
        for timing_evidence, started in (
            (close.agent_phase_close_timing, 100.0),
            (close.finalization_timing, 103.0),
            (close.memory_cleanup_timing, 104.0),
            (close.environment_close_timing, 105.0),
        ):
            duration = 3.0 if started == 100.0 else 1.0
            object.__setattr__(timing_evidence, "started_monotonic", started)
            object.__setattr__(
                timing_evidence,
                "ended_monotonic",
                started + duration,
            )
            object.__setattr__(timing_evidence, "duration_seconds", duration)
        object.__setattr__(close.timing, "ended_monotonic", 106.0)
        object.__setattr__(close.timing, "duration_seconds", 6.0)

    with pytest.raises(LearningStatusWireError, match="manifest"):
        build_learning_execution_status(
            manifest_bytes=manifest_bytes,
            results=(result,),
        )


def test_partial_status_rejects_active_candidate_policy_drift() -> None:
    plan = _run_plan("run-1", 1)
    manifest_bytes = _manifest_bytes(plan)
    partial = _partial_result(
        plan,
        active_task_position=1,
        active_candidate_tree_sha256="a" * 64,
    )
    active_candidate = partial.active_position_evidence.active_candidate
    assert active_candidate is not None
    object.__setattr__(
        active_candidate,
        "reasoning_effort",
        LearningPhaseEffort.LOW,
    )

    with pytest.raises(LearningStatusWireError, match="manifest"):
        build_learning_execution_status(
            manifest_bytes=manifest_bytes,
            results=(partial,),
        )


def test_partial_learning_status_is_scoreless_and_retains_exact_not_started_suffix() -> None:
    manifest_bytes = _manifest_bytes(
        _run_plan("run-1", 1),
        _run_plan("run-2", 2, position_count=4),
        _run_plan("run-3", 3, position_count=2),
    )
    status = LearningExecutionPartial(
        manifest_source=build_learning_manifest_source_seal(manifest_bytes),
        completed_runs=(_completed_run(),),
        partial_runs=(
            LearningPartialRunCommitment(
                run_id="run-2",
                manifest_ordinal=2,
                active_task_position=2,
                completed_positions=(LearningPositionCommitment(1, _seal("d", 19)),),
                evidence=_seal("e", 43),
            ),
        ),
        remaining_not_started=(
            LearningNotStartedRunSuffix("run-2", 2, (3, 4)),
            LearningNotStartedRunSuffix("run-3", 3, (1, 2)),
        ),
        reason=LearningPartialReason.POSITION_CLOSE_UNPROVEN,
    )

    encoded = encode_learning_execution_status(status)
    decoded = decode_learning_execution_status(
        encoded,
        manifest_bytes=manifest_bytes,
    )

    assert decoded == status
    assert type(decoded) is LearningExecutionPartial
    assert decoded.remaining_not_started == status.remaining_not_started
    assert decoded.protocol_complete is False
    assert decoded.memory_audit_completed is False
    assert decoded.summary_generated is False
    assert decoded.formal_score_allowed is False
    assert decoded.formal_score_generated is False
    assert b'"formal_score_generated":false' in encoded
    with pytest.raises(ValueError, match="formal score"):
        replace(status, formal_score_generated=True)


@pytest.mark.parametrize("corruption", ("unknown", "duplicate", "noncanonical"))
def test_learning_status_decoder_rejects_noncanonical_or_ambiguous_json(
    corruption: str,
) -> None:
    manifest_bytes = _manifest_bytes(_run_plan("run-1", 1))
    status = LearningExecutionCompleted(
        manifest_source=build_learning_manifest_source_seal(manifest_bytes),
        completed_runs=(_completed_run(),),
    )
    encoded = encode_learning_execution_status(status)
    if corruption == "unknown":
        changed = encoded[:-1] + b',"unexpected":true}'
    elif corruption == "duplicate":
        changed = encoded.replace(
            b'{"completed_runs":',
            b'{"completed_runs":[],"completed_runs":',
            1,
        )
    else:
        changed = b" " + encoded

    with pytest.raises(LearningStatusWireError):
        decode_learning_execution_status(
            changed,
            manifest_bytes=manifest_bytes,
        )


def test_learning_status_decoder_rejects_manifest_byte_drift() -> None:
    manifest_bytes = _manifest_bytes(_run_plan("run-1", 1))
    status = LearningExecutionCompleted(
        manifest_source=build_learning_manifest_source_seal(manifest_bytes),
        completed_runs=(_completed_run(),),
    )

    with pytest.raises(LearningStatusWireError, match="manifest bytes drift"):
        decode_learning_execution_status(
            encode_learning_execution_status(status),
            manifest_bytes=manifest_bytes + b"\n",
        )


def test_all_runs_protocol_complete_stays_nonformal_without_live_admission() -> None:
    manifest_bytes = _manifest_bytes(_run_plan("run-1", 1))
    status = LearningExecutionCompleted(
        manifest_source=build_learning_manifest_source_seal(manifest_bytes),
        completed_runs=(_completed_run(),),
    )

    decoded = decode_learning_execution_status(
        encode_learning_execution_status(status),
        manifest_bytes=manifest_bytes,
    )

    assert decoded == status
    assert decoded.protocol_complete is True
    assert decoded.memory_audit_completed is False
    assert decoded.summary_generated is False
    assert decoded.formal_score_allowed is False
    assert decoded.formal_score_generated is False


def test_pre_run_interruption_preserves_every_run_as_not_started() -> None:
    manifest_bytes = _manifest_bytes(
        _run_plan("run-1", 1, position_count=2),
        _run_plan("run-2", 2, position_count=3),
    )
    status = LearningExecutionPartial(
        manifest_source=build_learning_manifest_source_seal(manifest_bytes),
        completed_runs=(),
        partial_runs=(),
        remaining_not_started=(
            LearningNotStartedRunSuffix("run-1", 1, (1, 2)),
            LearningNotStartedRunSuffix("run-2", 2, (1, 2, 3)),
        ),
        reason=LearningPartialReason.EXECUTION_INTERRUPTED,
    )

    assert (
        decode_learning_execution_status(
            encode_learning_execution_status(status),
            manifest_bytes=manifest_bytes,
        )
        == status
    )


def test_partial_status_surface_is_fixed_to_public_ids_counts_and_hashes() -> None:
    assert tuple(field.name for field in fields(LearningArtifactSeal)) == (
        "sha256",
        "byte_count",
    )
    assert tuple(field.name for field in fields(LearningPositionCommitment)) == (
        "task_position",
        "evidence",
    )
    assert tuple(field.name for field in fields(LearningCompletedRunCommitment)) == (
        "run_id",
        "manifest_ordinal",
        "completed_positions",
        "evidence",
        "observability",
    )
    assert tuple(field.name for field in fields(LearningPartialRunCommitment)) == (
        "run_id",
        "manifest_ordinal",
        "active_task_position",
        "completed_positions",
        "evidence",
        "observability",
    )
    assert tuple(field.name for field in fields(LearningNotStartedRunSuffix)) == (
        "run_id",
        "manifest_ordinal",
        "task_positions",
    )
    assert tuple(field.name for field in fields(LearningExecutionPartial)) == (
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
    )
    assert tuple(field.name for field in fields(LearningExecutionCompleted)) == (
        "manifest_source",
        "completed_runs",
        "protocol_complete",
        "memory_audit_completed",
        "summary_generated",
        "formal_score_allowed",
        "formal_score_generated",
    )


def test_partial_status_rejects_free_form_reason_and_non_manifest_suffix() -> None:
    manifest_bytes = _manifest_bytes(
        _run_plan("run-1", 1),
        _run_plan("run-2", 2, position_count=2),
        _run_plan("run-3", 3, position_count=2),
    )
    status = LearningExecutionPartial(
        manifest_source=build_learning_manifest_source_seal(manifest_bytes),
        completed_runs=(_completed_run(),),
        partial_runs=(
            LearningPartialRunCommitment(
                run_id="run-2",
                manifest_ordinal=2,
                active_task_position=1,
                completed_positions=(),
                evidence=_seal("d", 13),
            ),
        ),
        remaining_not_started=(
            LearningNotStartedRunSuffix("run-2", 2, (2,)),
            LearningNotStartedRunSuffix("run-3", 3, (1, 2)),
        ),
        reason=LearningPartialReason.EXECUTION_INTERRUPTED,
    )

    with pytest.raises(ValueError, match="LearningPartialReason"):
        replace(status, reason="raw-provider-detail")
    with pytest.raises(ValueError, match="protocol complete"):
        replace(status, protocol_complete=True)
    drifted = replace(
        status,
        remaining_not_started=(
            LearningNotStartedRunSuffix("run-2", 2, (2,)),
            LearningNotStartedRunSuffix("run-3", 4, (1, 2)),
        ),
    )
    with pytest.raises(LearningStatusWireError, match="manifest"):
        decode_learning_execution_status(
            encode_learning_execution_status(drifted),
            manifest_bytes=manifest_bytes,
        )


def test_parallel_lanes_allow_later_ordinal_complete_while_peer_is_partial() -> None:
    manifest_bytes = _manifest_bytes(
        _run_plan("run-1", 1, coding_agent_id="codex", position_count=2),
        _run_plan("run-2", 2, coding_agent_id="claude-code"),
    )
    completed_peer = replace(
        _completed_run(),
        run_id="run-2",
        manifest_ordinal=2,
    )
    status = LearningExecutionPartial(
        manifest_source=build_learning_manifest_source_seal(manifest_bytes),
        completed_runs=(completed_peer,),
        partial_runs=(
            LearningPartialRunCommitment(
                run_id="run-1",
                manifest_ordinal=1,
                active_task_position=1,
                completed_positions=(),
                evidence=_seal("d", 13),
            ),
        ),
        remaining_not_started=(LearningNotStartedRunSuffix("run-1", 1, (2,)),),
        reason=LearningPartialReason.EXECUTION_INTERRUPTED,
    )

    assert (
        decode_learning_execution_status(
            encode_learning_execution_status(status),
            manifest_bytes=manifest_bytes,
        )
        == status
    )


def test_parallel_lanes_can_seal_two_partial_runs_without_global_prefix() -> None:
    manifest_bytes = _manifest_bytes(
        _run_plan("run-1", 1, coding_agent_id="codex", position_count=2),
        _run_plan("run-2", 2, coding_agent_id="claude-code", position_count=3),
    )
    status = LearningExecutionPartial(
        manifest_source=build_learning_manifest_source_seal(manifest_bytes),
        completed_runs=(),
        partial_runs=(
            LearningPartialRunCommitment("run-1", 1, 1, (), _seal("d", 13)),
            LearningPartialRunCommitment(
                "run-2", 2, 2, (LearningPositionCommitment(1, _seal("e", 17)),), _seal("f", 19)
            ),
        ),
        remaining_not_started=(
            LearningNotStartedRunSuffix("run-1", 1, (2,)),
            LearningNotStartedRunSuffix("run-2", 2, (3,)),
        ),
        reason=LearningPartialReason.EXECUTION_INTERRUPTED,
    )

    assert (
        decode_learning_execution_status(
            encode_learning_execution_status(status),
            manifest_bytes=manifest_bytes,
        )
        == status
    )


def test_completed_status_rejects_incomplete_manifest_position_coverage() -> None:
    manifest_bytes = _manifest_bytes(_run_plan("run-1", 1, position_count=2))
    status = LearningExecutionCompleted(
        manifest_source=build_learning_manifest_source_seal(manifest_bytes),
        completed_runs=(_completed_run(),),
    )

    with pytest.raises(LearningStatusWireError, match="position coverage"):
        decode_learning_execution_status(
            encode_learning_execution_status(status),
            manifest_bytes=manifest_bytes,
        )


def test_partial_status_rejects_lane_fifo_and_not_started_suffix_drift() -> None:
    manifest_bytes = _manifest_bytes(
        _run_plan("run-1", 1, position_count=2),
        _run_plan("run-2", 2),
    )
    later_completed = replace(_completed_run(), run_id="run-2", manifest_ordinal=2)
    status = LearningExecutionPartial(
        manifest_source=build_learning_manifest_source_seal(manifest_bytes),
        completed_runs=(later_completed,),
        partial_runs=(),
        remaining_not_started=(LearningNotStartedRunSuffix("run-1", 1, (1,)),),
        reason=LearningPartialReason.EXECUTION_INTERRUPTED,
    )

    with pytest.raises(LearningStatusWireError, match="NotStarted suffix"):
        decode_learning_execution_status(
            encode_learning_execution_status(status),
            manifest_bytes=manifest_bytes,
        )

    complete_suffix = replace(
        status,
        remaining_not_started=(LearningNotStartedRunSuffix("run-1", 1, (1, 2)),),
    )
    with pytest.raises(LearningStatusWireError, match="lane order"):
        decode_learning_execution_status(
            encode_learning_execution_status(complete_suffix),
            manifest_bytes=manifest_bytes,
        )


def test_actual_finished_evidence_builds_deterministic_position_and_run_seals() -> None:
    plan = _run_plan("run-1", 1, position_count=2)
    manifest_bytes = _manifest_bytes(plan)
    result = _finished_result(plan)

    first = build_learning_execution_status(
        manifest_bytes=manifest_bytes,
        results=(result,),
    )
    second = build_learning_execution_status(
        manifest_bytes=manifest_bytes,
        results=(result,),
    )

    assert type(first) is LearningExecutionCompleted
    assert first == second
    assert first.completed_runs[0].completed_positions == tuple(
        LearningPositionCommitment(
            position.task_position,
            seal_learning_position_result(position),
        )
        for position in result.positions
    )
    assert first.completed_runs[0].evidence == seal_learning_sequence_finished(result)
    encoded_position = encode_learning_position_result(result.positions[0])
    assert encoded_position == encode_learning_position_result(result.positions[0])
    assert seal_learning_position_result(result.positions[0]) == LearningArtifactSeal(
        hashlib.sha256(encoded_position).hexdigest(),
        len(encoded_position),
    )
    assert first.formal_score_allowed is False
    assert first.formal_score_generated is False


def test_partial_status_seals_actual_active_evidence_and_never_becomes_formal() -> None:
    plan = _run_plan("run-1", 1, position_count=2)
    manifest_bytes = _manifest_bytes(plan)
    partial = _partial_result(
        plan,
        active_task_position=1,
        active_candidate_tree_sha256="a" * 64,
    )

    status = build_learning_execution_status(
        manifest_bytes=manifest_bytes,
        results=(partial,),
    )
    changed_candidate = replace(
        partial.active_position_evidence.active_candidate,
        evaluator_snapshot_tree_sha256="b" * 64,
    )
    assert changed_candidate is not None
    changed = replace(
        partial,
        active_position_evidence=replace(
            partial.active_position_evidence,
            active_candidate=changed_candidate,
        ),
    )
    changed_status = build_learning_execution_status(
        manifest_bytes=manifest_bytes,
        results=(changed,),
    )

    assert type(status) is LearningExecutionPartial
    assert status.partial_runs[0].evidence == seal_learning_sequence_partial(partial)
    assert status.partial_runs[0].evidence != changed_status.partial_runs[0].evidence
    assert status.remaining_not_started == (LearningNotStartedRunSuffix("run-1", 1, (2,)),)
    assert status.reason is LearningPartialReason.EXECUTION_INTERRUPTED
    assert status.protocol_complete is False
    assert status.memory_audit_completed is False
    assert status.summary_generated is False
    assert status.formal_score_allowed is False
    assert status.formal_score_generated is False

    close_failed = replace(
        partial,
        failure_code=LearningPartialReason.POSITION_CLOSE_UNPROVEN,
        close_evidence=None,
    )
    close_failed_status = build_learning_execution_status(
        manifest_bytes=manifest_bytes,
        results=(close_failed,),
    )
    assert type(close_failed_status) is LearningExecutionPartial
    assert close_failed_status.reason is LearningPartialReason.POSITION_CLOSE_UNPROVEN


def test_public_evidence_encoder_has_no_raw_or_private_field_names() -> None:
    plan = _run_plan("run-1", 1, position_count=1)
    position = _finished_result(plan).positions[0]
    partial = _partial_result(
        plan,
        active_task_position=1,
        active_candidate_tree_sha256="a" * 64,
    )
    partial = replace(partial, close_evidence=_close(plan, 1))

    encoded = encode_learning_position_result(position) + encode_learning_sequence_partial(partial)

    assert b'"capture_timing"' in encoded
    assert b'"agent_phase_close_timing"' in encoded
    assert b'"terminal_memory_state_sha256"' in encoded
    for field_name in (
        b'"agent_phase_close_completed"',
        b'"agent_write_grant_revoked"',
        b'"agent_process_stopped"',
        b'"agent_process_reaped"',
        b'"agent_streams_drained"',
    ):
        assert field_name in encoded
    assert b'"credential_destruction_evidence_id"' in encoded
    assert b'"isolation_evidence_id"' in encoded
    for forbidden_name in (
        b"raw_credentials",
        b"provider_payload",
        b"private_evaluator_details",
        b"candidate_patch",
        b"rendered_text",
    ):
        assert forbidden_name not in encoded


def test_public_evidence_encoder_retains_allowlisted_diagnostic_close_failure() -> None:
    payload = _diagnostic_control_step_payload(
        DiagnosticControlStepEvidence(
            step=DiagnosticControlStep.REVOKE,
            status=DiagnosticControlStepStatus.COMPLETION_UNPROVEN,
            started_monotonic=600.0,
            deadline_monotonic=630.0,
            ended_monotonic=602.0,
            agent_close_failure=DiagnosticAgentCloseFailureObservation(
                category=DiagnosticAgentCloseFailureCategory.OPERATION_FAILED,
                failed_operation=DiagnosticAgentCloseOperation.USAGE_SEALED,
                failure_reason=(AgentPhaseCloseFailureReason.MODEL_OBSERVATION_INEXACT),
                completed_operation_count=6,
            ),
        )
    )

    assert payload["agent_close_failure"] == {
        "category": "operation_failed",
        "completed_operation_count": 6,
        "failed_operation": "usage_sealed",
        "failure_reason": "model_observation_inexact",
    }
    assert "raw_credentials" not in str(payload)
    assert "provider_payload" not in str(payload)


def test_public_status_prefers_typed_response_stream_close_failure() -> None:
    plan = _run_plan("run-close-stream-incomplete", 1, position_count=1)
    partial = _partial_result(
        plan,
        active_task_position=1,
        active_candidate_tree_sha256="a" * 64,
    )
    close = replace(
        _close(plan, 1),
        agent_phase_close_completed=False,
        agent_write_grant_revoked=False,
        finalization_completed=False,
        finalization_failure_reason=(
            LearningFinalizationFailureReason.ENVIRONMENT_PHASE_ENTER_FAILED
        ),
        agent_phase_close_failure_category=(
            LearningAgentPhaseCloseFailureCategory.OPERATION_FAILED
        ),
        agent_phase_close_failed_operation=LearningAgentPhaseCloseOperation.USAGE_SEALED,
        agent_phase_close_failure_reason=(
            AgentPhaseCloseFailureReason.RESPONSE_STREAM_INCOMPLETE
        ),
    )
    partial = replace(
        partial,
        failure_code=LearningPartialReason.POSITION_CLOSE_UNPROVEN,
        close_evidence=close,
    )

    status = build_learning_execution_status(
        manifest_bytes=_manifest_bytes(plan),
        results=(partial,),
    )

    assert type(status) is LearningExecutionPartial
    assert status.partial_runs[0].observability is not None
    assert status.partial_runs[0].observability.partial_subreason is not None
    assert status.partial_runs[0].observability.partial_subreason.value == (
        "agent_phase_close_response_stream_incomplete"
    )


def test_position_seal_revalidates_normal_agent_close_completion_facts() -> None:
    plan = _run_plan("run-1", 1, position_count=1)
    position = _finished_result(plan).positions[0]
    object.__setattr__(
        position.close_evidence,
        "agent_process_reaped",
        False,
    )

    with pytest.raises(ValueError, match="continuation-safe close evidence"):
        seal_learning_position_result(position)


def test_builder_partitions_sparse_parallel_lane_results_and_missing_runs_exactly() -> None:
    codex = _run_plan(
        "run-codex",
        1,
        coding_agent_id="codex",
        position_count=3,
    )
    claude = _run_plan(
        "run-claude",
        2,
        coding_agent_id="claude-code",
        position_count=1,
    )
    later_codex = _run_plan(
        "run-codex-later",
        3,
        coding_agent_id="codex",
        position_count=2,
    )
    manifest_bytes = _manifest_bytes(codex, claude, later_codex)
    partial_codex = _partial_result(
        codex,
        active_task_position=2,
        active_candidate_tree_sha256="b" * 64,
    )
    finished_peer = _finished_result(claude)

    status = build_learning_execution_status(
        manifest_bytes=manifest_bytes,
        results=(finished_peer, partial_codex),
    )

    assert type(status) is LearningExecutionPartial
    assert tuple(run.run_id for run in status.completed_runs) == ("run-claude",)
    assert tuple(run.run_id for run in status.partial_runs) == ("run-codex",)
    assert status.remaining_not_started == (
        LearningNotStartedRunSuffix("run-codex", 1, (3,)),
        LearningNotStartedRunSuffix("run-codex-later", 3, (1, 2)),
    )
    assert (
        decode_learning_execution_status(
            encode_learning_execution_status(status),
            manifest_bytes=manifest_bytes,
        )
        == status
    )


def test_builder_only_completes_exact_finished_cover_and_rejects_manifest_drift() -> None:
    first_plan = _run_plan(
        "run-codex",
        1,
        coding_agent_id="codex",
        position_count=1,
    )
    second_plan = _run_plan(
        "run-claude",
        2,
        coding_agent_id="claude-code",
        position_count=1,
    )
    manifest_bytes = _manifest_bytes(first_plan, second_plan)
    first_result = _finished_result(first_plan)
    second_result = _finished_result(second_plan)

    incomplete = build_learning_execution_status(
        manifest_bytes=manifest_bytes,
        results=(second_result,),
    )
    completed = build_learning_execution_status(
        manifest_bytes=manifest_bytes,
        results=(second_result, first_result),
    )

    assert type(incomplete) is LearningExecutionPartial
    assert incomplete.remaining_not_started == (LearningNotStartedRunSuffix("run-codex", 1, (1,)),)
    assert type(completed) is LearningExecutionCompleted
    assert tuple(run.run_id for run in completed.completed_runs) == (
        "run-codex",
        "run-claude",
    )
    with pytest.raises(LearningStatusWireError, match="run-plan commitment"):
        build_learning_execution_status(
            manifest_bytes=manifest_bytes,
            results=(replace(first_result, run_plan_sha256="f" * 64),),
        )
    with pytest.raises(LearningStatusWireError, match="noncanonical"):
        build_learning_execution_status(
            manifest_bytes=manifest_bytes + b"\n",
            results=(),
        )

    two_position_plan = _run_plan("run-two", 1, position_count=2)
    two_position_manifest = _manifest_bytes(two_position_plan)
    full_two_position_result = _finished_result(two_position_plan)
    short_finished = replace(
        full_two_position_result,
        positions=(full_two_position_result.positions[0],),
    )
    with pytest.raises(LearningStatusWireError, match="exactly cover"):
        build_learning_execution_status(
            manifest_bytes=two_position_manifest,
            results=(short_finished,),
        )


def test_bridge_commits_schedule_continuity_liveness_and_lifecycle_evidence() -> None:
    plan = _run_plan("run-1", 1, position_count=2)
    manifest_bytes = _manifest_bytes(plan)
    partial = _partial_result(
        plan,
        active_task_position=2,
        active_candidate_tree_sha256="a" * 64,
    )
    active_candidate = partial.active_position_evidence.active_candidate
    assert active_candidate is not None
    candidate_partial_seal = seal_learning_sequence_partial(partial)
    changed_generation = replace(
        active_candidate,
        provider_session_generation=7,
    )
    changed_timing = replace(
        active_candidate,
        timing=_timing(active_candidate.timing.evidence_id, 10.0, 599.0),
    )
    for changed_candidate in (changed_generation, changed_timing):
        assert (
            seal_learning_sequence_partial(
                replace(
                    partial,
                    active_position_evidence=replace(
                        partial.active_position_evidence,
                        active_candidate=changed_candidate,
                    ),
                )
            )
            != candidate_partial_seal
        )
    with pytest.raises(ValueError, match="durable memory continuity"):
        replace(
            partial,
            active_position_evidence=replace(
                partial.active_position_evidence,
                active_candidate=replace(
                    active_candidate,
                    memory_state_at_session_start_sha256="e" * 64,
                ),
            ),
        )

    diagnostic_stop = AgentPhaseStopEvidence(
        reason=AgentPhaseStopReason.NO_PROGRESS_TIMEOUT,
        started_monotonic=10.0,
        stopped_monotonic=610.0,
        absolute_timeout_seconds=1800,
        no_progress_timeout_seconds=600,
        absolute_deadline_monotonic=1810.0,
        inactivity_deadline_monotonic=610.0,
        last_trusted_progress_sequence_number=None,
        last_trusted_progress_monotonic=10.0,
        last_trusted_progress_kind=None,
    )
    diagnostic_lifecycle = DiagnosticStopLifecycleEvidence(
        tuple(
            DiagnosticControlStepEvidence(
                step=step,
                status=DiagnosticControlStepStatus.COMPLETED,
                started_monotonic=610.0 + (index * 0.4),
                deadline_monotonic=610.5 + (index * 0.4),
                ended_monotonic=610.1 + (index * 0.4),
            )
            for index, step in enumerate(DiagnosticControlStep)
        ),
        "diagnostic-stop-lifecycle:run-1:task-2:attempt-1",
        aggregate_started_monotonic=610.0,
        aggregate_deadline_monotonic=612.0,
    )
    diagnostic_identity = LearningDiagnosticStopIdentity(
        attempt_id="run-1:task-2:attempt-1",
        task_position=2,
        attempt_number=1,
        agent_session_id="session:run-1:position-2",
        provider_session_generation=7,
        memory_state_at_session_start_sha256="f" * 64,
    )
    diagnostic_close = replace(
        partial.close_evidence,
        diagnostic_stop_lifecycle_reused=True,
        timing=replace(
            partial.close_evidence.timing,
            started_monotonic=101.0,
            duration_seconds=3.0,
        ),
        agent_phase_close_timing=ReusedTiming(
            evidence_id="agent-close-reuse:run-1:position-2",
            source_evidence_id=diagnostic_lifecycle.evidence_id,
        ),
    )
    partial = replace(
        partial,
        failure_code=LearningPartialReason.DIAGNOSTIC_LIVENESS_STOPPED,
        close_evidence=diagnostic_close,
        active_position_evidence=replace(
            partial.active_position_evidence,
            active_candidate=None,
            diagnostic_stop=diagnostic_stop,
            diagnostic_stop_lifecycle=diagnostic_lifecycle,
            diagnostic_stop_identity=diagnostic_identity,
        ),
    )

    status = build_learning_execution_status(
        manifest_bytes=manifest_bytes,
        results=(partial,),
    )
    baseline_partial_seal = seal_learning_sequence_partial(partial)
    changed_stop_generation = replace(
        diagnostic_identity,
        provider_session_generation=8,
    )
    changed_stop_memory = replace(
        diagnostic_identity,
        memory_state_at_session_start_sha256="e" * 64,
    )
    changed_stop_session = replace(
        diagnostic_identity,
        agent_session_id="session-position-2-restarted",
    )
    changed_stop = replace(diagnostic_stop, stopped_monotonic=610.05)
    changed_stop_lifecycle = replace(
        diagnostic_lifecycle,
        steps=tuple(
            replace(
                step,
                started_monotonic=step.started_monotonic + 0.05,
                deadline_monotonic=step.deadline_monotonic + 0.05,
                ended_monotonic=step.ended_monotonic + 0.05,
            )
            for step in diagnostic_lifecycle.steps
        ),
        aggregate_started_monotonic=610.05,
        aggregate_deadline_monotonic=612.05,
    )
    changed_lifecycle = replace(
        diagnostic_lifecycle,
        steps=(
            replace(
                diagnostic_lifecycle.steps[0],
                ended_monotonic=610.05,
            ),
            *diagnostic_lifecycle.steps[1:],
        ),
    )
    for changed_active in (
        replace(
            partial.active_position_evidence,
            diagnostic_stop_identity=changed_stop_generation,
        ),
        replace(
            partial.active_position_evidence,
            diagnostic_stop=changed_stop,
            diagnostic_stop_lifecycle=changed_stop_lifecycle,
        ),
        replace(
            partial.active_position_evidence,
            diagnostic_stop_lifecycle=changed_lifecycle,
        ),
    ):
        assert (
            seal_learning_sequence_partial(
                replace(partial, active_position_evidence=changed_active)
            )
            != baseline_partial_seal
        )

    with pytest.raises(ValueError, match="close session"):
        replace(
            partial,
            active_position_evidence=replace(
                partial.active_position_evidence,
                diagnostic_stop_identity=changed_stop_session,
            ),
        )

    with pytest.raises(ValueError, match="durable memory continuity"):
        replace(
            partial,
            active_position_evidence=replace(
                partial.active_position_evidence,
                diagnostic_stop_identity=changed_stop_memory,
            ),
        )

    overlong_lifecycle = replace(
        diagnostic_lifecycle,
        steps=tuple(
            replace(
                step,
                deadline_monotonic=step.started_monotonic + 1000.0,
            )
            for step in diagnostic_lifecycle.steps
        ),
        aggregate_deadline_monotonic=(diagnostic_lifecycle.aggregate_started_monotonic + 4000.0),
    )
    overlong_partial = replace(
        partial,
        active_position_evidence=replace(
            partial.active_position_evidence,
            diagnostic_stop_lifecycle=overlong_lifecycle,
        ),
    )
    with pytest.raises(LearningStatusWireError, match="Agent close deadline"):
        build_learning_execution_status(
            manifest_bytes=manifest_bytes,
            results=(overlong_partial,),
        )

    sealed_position = partial.completed_positions[0]
    changed_close = replace(
        sealed_position.close_evidence,
        finalization_timing=replace(
            sealed_position.close_evidence.finalization_timing,
            evidence_id="changed-finalization-timing",
        ),
    )
    assert seal_learning_position_result(
        replace(sealed_position, close_evidence=changed_close)
    ) != seal_learning_position_result(sealed_position)
    assert type(status) is LearningExecutionPartial
    assert status.manifest_source == build_learning_manifest_source_seal(manifest_bytes)
    assert b'"schedule_scope": "diagnostic_subset"' in manifest_bytes
