from datetime import UTC, datetime
from pathlib import Path

import pytest

from agent_memory_lab.memory.audit import MemoryAudit
from agent_memory_lab.models.agent import (
    AgentPhaseResult,
    AgentPhaseTerminationReason,
    CodingTaskSessionSummary,
)
from agent_memory_lab.models.audit import (
    MemoryAuditBoundaryEvidence,
    MemoryAuditEvidenceKind,
    MemoryAuditStatus,
)
from agent_memory_lab.models.evaluation import GuardAssetDivergence
from agent_memory_lab.models.execution import (
    AgentPhaseEvidence,
    AgentPhaseExitReason,
    AttemptGrantState,
    FinalizationEvidence,
)
from agent_memory_lab.models.feedback import FeedbackPolicy
from agent_memory_lab.models.lifecycle import (
    DeadlinePolicyField,
    LifecyclePhaseEvidence,
    LifecycleTerminationReason,
)
from agent_memory_lab.models.memory import (
    AppliedMemorySetupRecord,
    MemoryCleanupAttribution,
    MemoryCleanupRecord,
    MemoryCleanupStatus,
    MemoryIntegrationPoint,
    MemorySetupStatus,
    MemoryStateView,
)
from agent_memory_lab.models.memory_observation import (
    MemoryObservationEvidence,
    MemoryObservationPoint,
    MemorySurfaceDiff,
    MemorySurfaceKind,
    MemorySurfaceObservation,
    MemorySurfaceSnapshot,
)
from agent_memory_lab.models.outcomes import (
    BenchmarkRunDisposition,
    BenchmarkRunIncident,
    CodingTaskResult,
    Completed,
    CompletedBenchmarkRun,
    EffectiveFailedAt,
    FailedAt,
    FailedBetweenPositions,
    IncidentActor,
    IncidentKind,
    NotReached,
    ProtocolFailed,
)
from agent_memory_lab.models.policies import (
    AttemptPolicy,
    PhaseDeadlinePolicy,
    PolicySource,
    ResolvedPolicies,
)
from agent_memory_lab.models.run_records import (
    EnvironmentCloseEvidence,
    PartialAttemptRecord,
    PolicyResolutionRecord,
    PositionReached,
    PositionSealed,
    RunRecordEnvelope,
    RunRecordPayload,
)
from agent_memory_lab.run_records.recorder import RunRecorder


def recorder_with_resolved_policies(root: Path) -> RunRecorder:
    attempt_policy = AttemptPolicy()
    deadline_policy = PhaseDeadlinePolicy(2, 2, 2, 6, 2, 2, 2, 2)
    recorder = RunRecorder(root)
    recorder.record_policy_resolution(
        PolicyResolutionRecord(
            policy_resolution_id="run-1:policy-resolution",
            policies=ResolvedPolicies(
                attempt_policy=attempt_policy,
                phase_deadline_policy=deadline_policy,
                feedback_policy=FeedbackPolicy.SANITIZED_FAILURE_FEEDBACK,
                suite_attempt_policy=attempt_policy,
                suite_phase_deadline_policy=deadline_policy,
                source=PolicySource.SUITE_CANONICAL,
                canonical=True,
                comparative=True,
            ),
        )
    )
    return recorder


def completed_lifecycle_evidence(
    evidence_id: str,
    policy_field: DeadlinePolicyField,
) -> LifecyclePhaseEvidence:
    return LifecyclePhaseEvidence(
        evidence_id=evidence_id,
        phase_instance_id=evidence_id.removesuffix(":evidence"),
        task_position=1,
        policy_resolution_id="run-1:policy-resolution",
        policy_source=PolicySource.SUITE_CANONICAL,
        policy_field=policy_field,
        resolved_timeout_seconds=2,
        started_monotonic=0,
        deadline_monotonic=2,
        ended_monotonic=1,
        actual_duration_seconds=1,
        termination_reason=LifecycleTerminationReason.COMPLETED,
        attribution=None,
    )


def _records_for_position(*payloads: RunRecordPayload) -> tuple[RunRecordEnvelope, ...]:
    all_payloads = (PositionReached(1), *payloads, PositionSealed(1))
    return tuple(
        RunRecordEnvelope(
            schema_version=1,
            record_id=f"record-{sequence_number}",
            sequence_number=sequence_number,
            recorded_at_utc=datetime(2026, 7, 13, tzinfo=UTC),
            task_position=1,
            payload=payload,
        )
        for sequence_number, payload in enumerate(all_payloads, start=1)
    )


def test_clean_memory_audit_preserves_raw_completed_results() -> None:
    raw_results = (CodingTaskResult(1, 1, Completed()),)
    raw_run_outcome = CompletedBenchmarkRun()

    audited = MemoryAudit().audit(
        benchmark_run_id="run-1",
        raw_results=raw_results,
        raw_run_outcome=raw_run_outcome,
        boundary_evidence=(),
    )

    assert audited.verdict.status is MemoryAuditStatus.CLEAN
    assert audited.verdict.disposition is BenchmarkRunDisposition.SCORED
    assert audited.raw_results == raw_results
    assert audited.raw_run_outcome == raw_run_outcome
    assert isinstance(audited.effective_results[0].outcome, Completed)


def test_attributable_memory_violation_changes_only_effective_outcomes() -> None:
    raw_results = (CodingTaskResult(1, 1, Completed()),)
    raw_run_outcome = CompletedBenchmarkRun()
    evidence = MemoryAuditBoundaryEvidence.candidate_violation(
        evidence_id="outside-state-1",
        kind=MemoryAuditEvidenceKind.UNDECLARED_STATE_WRITE,
        reason="candidate wrote outside declared state scopes",
        task_position=1,
    )

    audited = MemoryAudit().audit(
        benchmark_run_id="run-1",
        raw_results=raw_results,
        raw_run_outcome=raw_run_outcome,
        boundary_evidence=(evidence,),
    )

    assert audited.verdict.status is MemoryAuditStatus.PROTOCOL_VIOLATION
    assert audited.verdict.disposition is BenchmarkRunDisposition.SCORED
    assert audited.verdict.earliest_affected_task_position == 1
    assert audited.raw_results == raw_results
    assert audited.raw_run_outcome == raw_run_outcome
    assert isinstance(audited.effective_results[0].outcome, ProtocolFailed)
    assert isinstance(audited.effective_run_outcome, EffectiveFailedAt)


def test_same_position_cross_run_contamination_takes_conservative_precedence() -> None:
    raw_results = (CodingTaskResult(1, 1, Completed()),)
    ordinary_violation = MemoryAuditBoundaryEvidence.candidate_violation(
        evidence_id="ordinary-violation",
        kind=MemoryAuditEvidenceKind.UNDECLARED_STATE_WRITE,
        reason="candidate wrote outside declared state scopes",
        task_position=1,
    )
    contamination = MemoryAuditBoundaryEvidence(
        evidence_id="cross-run-contamination",
        kind=MemoryAuditEvidenceKind.CROSS_RUN_CONTAMINATION,
        actor=IncidentActor.UNKNOWN,
        reason="run state crossed the BenchmarkRun boundary",
        task_position=1,
    )

    audited = MemoryAudit().audit(
        benchmark_run_id="run-1",
        raw_results=raw_results,
        raw_run_outcome=CompletedBenchmarkRun(),
        boundary_evidence=(ordinary_violation, contamination),
    )

    assert audited.verdict.status is MemoryAuditStatus.CONTAMINATED
    assert audited.verdict.disposition is BenchmarkRunDisposition.EXPERIMENT_CONTAMINATED
    assert audited.verdict.earliest_affected_task_position == 1
    assert audited.verdict.reason == contamination.reason


def test_any_cross_run_contamination_overrides_an_earlier_scored_violation() -> None:
    raw_results = (
        CodingTaskResult(1, 1, Completed()),
        CodingTaskResult(2, 1, Completed()),
    )
    ordinary_violation = MemoryAuditBoundaryEvidence.candidate_violation(
        evidence_id="ordinary-violation",
        kind=MemoryAuditEvidenceKind.UNDECLARED_STATE_WRITE,
        reason="ordinary task-local violation",
        task_position=1,
    )
    contamination = MemoryAuditBoundaryEvidence(
        evidence_id="later-cross-run-contamination",
        kind=MemoryAuditEvidenceKind.CROSS_RUN_CONTAMINATION,
        actor=IncidentActor.UNKNOWN,
        reason="cross-run state was detected later",
        task_position=2,
    )

    audited = MemoryAudit().audit(
        benchmark_run_id="run-1",
        raw_results=raw_results,
        raw_run_outcome=CompletedBenchmarkRun(),
        boundary_evidence=(ordinary_violation, contamination),
    )

    assert audited.verdict.status is MemoryAuditStatus.CONTAMINATED
    assert audited.verdict.disposition is BenchmarkRunDisposition.EXPERIMENT_CONTAMINATED
    assert audited.verdict.earliest_affected_task_position == 2


def test_trusted_mechanism_identity_mismatch_is_a_scored_protocol_failure() -> None:
    raw_results = (CodingTaskResult(1, 1, Completed()),)
    raw_run_outcome = CompletedBenchmarkRun()
    records = _records_for_position(
        AppliedMemorySetupRecord(
            mechanism_id="forged-mechanism",
            coding_task_id="task-1",
            entries=(),
            setup_status=MemorySetupStatus.COMPLETE,
            phase_evidence_id="task-1:setup:evidence",
        )
    )

    audited = MemoryAudit().audit(
        benchmark_run_id="run-1",
        raw_results=raw_results,
        raw_run_outcome=raw_run_outcome,
        boundary_evidence=(),
        run_records=records,
        expected_mechanism_id="trusted-mechanism",
    )

    assert audited.verdict.status is MemoryAuditStatus.PROTOCOL_VIOLATION
    assert audited.verdict.actor is IncidentActor.MECHANISM
    assert audited.verdict.disposition is BenchmarkRunDisposition.SCORED
    assert audited.verdict.earliest_affected_task_position == 1
    assert audited.raw_results == raw_results
    assert audited.raw_run_outcome == raw_run_outcome
    assert isinstance(audited.effective_results[0].outcome, ProtocolFailed)
    assert audited.effective_results[0].outcome.actor is IncidentActor.MECHANISM
    assert isinstance(audited.effective_run_outcome, EffectiveFailedAt)


def test_after_cleanup_managed_surface_is_defensively_scored_as_tampering() -> None:
    stale_surface = MemorySurfaceObservation(
        contribution_id="managed-instructions",
        integration_point=MemoryIntegrationPoint.AGENT_INSTRUCTIONS,
        path=Path("/work/.agent-memory/instructions.md"),
        present=True,
        kind=MemorySurfaceKind.REGULAR_FILE,
        content_sha256="a" * 64,
    )
    after_setup = MemorySurfaceSnapshot((stale_surface,), MemoryStateView(()))
    after_cleanup = MemorySurfaceSnapshot((stale_surface,), MemoryStateView(()))
    records = _records_for_position(
        MemoryObservationEvidence(
            task_position=1,
            observation_point=MemoryObservationPoint.AFTER_SETUP,
            snapshot=after_setup,
            compared_to=None,
            diff_from_previous=None,
        ),
        MemoryObservationEvidence(
            task_position=1,
            observation_point=MemoryObservationPoint.AFTER_CLEANUP,
            snapshot=after_cleanup,
            compared_to=MemoryObservationPoint.AFTER_SETUP,
            diff_from_previous=MemorySurfaceDiff.between(after_setup, after_cleanup),
        ),
    )
    raw_results = (CodingTaskResult(1, 1, Completed()),)
    raw_run_outcome = CompletedBenchmarkRun()

    audited = MemoryAudit().audit(
        benchmark_run_id="run-1",
        raw_results=raw_results,
        raw_run_outcome=raw_run_outcome,
        boundary_evidence=(),
        run_records=records,
    )

    assert audited.verdict.status is MemoryAuditStatus.PROTOCOL_VIOLATION
    assert audited.verdict.actor is IncidentActor.UNKNOWN
    assert audited.verdict.disposition is BenchmarkRunDisposition.SCORED
    assert audited.verdict.earliest_affected_task_position == 1
    assert audited.verdict.reason == (
        "managed memory surface 'managed-instructions' remained after cleanup"
    )
    assert audited.raw_results == raw_results
    assert audited.raw_run_outcome == raw_run_outcome
    assert isinstance(audited.effective_results[0].outcome, ProtocolFailed)
    assert audited.effective_results[0].outcome.actor is IncidentActor.UNKNOWN
    assert isinstance(audited.effective_run_outcome, EffectiveFailedAt)


def test_after_cleanup_absent_managed_surface_keeps_a_clean_audit() -> None:
    installed_surface = MemorySurfaceObservation(
        contribution_id="managed-instructions",
        integration_point=MemoryIntegrationPoint.AGENT_INSTRUCTIONS,
        path=Path("/work/.agent-memory/instructions.md"),
        present=True,
        kind=MemorySurfaceKind.REGULAR_FILE,
        content_sha256="a" * 64,
    )
    removed_surface = MemorySurfaceObservation(
        contribution_id=installed_surface.contribution_id,
        integration_point=installed_surface.integration_point,
        path=installed_surface.path,
        present=False,
        kind=MemorySurfaceKind.ABSENT,
        content_sha256=None,
    )
    after_setup = MemorySurfaceSnapshot((installed_surface,), MemoryStateView(()))
    after_cleanup = MemorySurfaceSnapshot((removed_surface,), MemoryStateView(()))
    records = _records_for_position(
        MemoryObservationEvidence(
            task_position=1,
            observation_point=MemoryObservationPoint.AFTER_SETUP,
            snapshot=after_setup,
            compared_to=None,
            diff_from_previous=None,
        ),
        MemoryObservationEvidence(
            task_position=1,
            observation_point=MemoryObservationPoint.AFTER_CLEANUP,
            snapshot=after_cleanup,
            compared_to=MemoryObservationPoint.AFTER_SETUP,
            diff_from_previous=MemorySurfaceDiff.between(after_setup, after_cleanup),
        ),
    )

    audited = MemoryAudit().audit(
        benchmark_run_id="run-1",
        raw_results=(CodingTaskResult(1, 1, Completed()),),
        raw_run_outcome=CompletedBenchmarkRun(),
        boundary_evidence=(),
        run_records=records,
    )

    assert audited.verdict.status is MemoryAuditStatus.CLEAN
    assert audited.verdict.disposition is BenchmarkRunDisposition.SCORED
    assert isinstance(audited.effective_results[0].outcome, Completed)


def test_memory_audit_reads_recorded_boundary_evidence(tmp_path: Path) -> None:
    recorder = recorder_with_resolved_policies(tmp_path / "records")
    position = recorder.open_position(1)
    position.record_memory_audit_evidence(
        MemoryAuditBoundaryEvidence.candidate_violation(
            evidence_id="recorded-leak",
            kind=MemoryAuditEvidenceKind.SENSITIVE_MATERIAL_LEAK,
            reason="transcript contained a private path",
            task_position=1,
        )
    )
    terminal_failure = position.record_terminal_failure(
        "recorded-leak-failure",
        ProtocolFailed(
            IncidentActor.CANDIDATE,
            "transcript contained a private path",
        ),
    )
    cleanup_phase = completed_lifecycle_evidence(
        "task-1:cleanup:evidence",
        DeadlinePolicyField.MEMORY_CLEANUP,
    )
    position.record_lifecycle_phase(cleanup_phase)
    position.record_memory_cleanup(
        MemoryCleanupRecord(
            "none",
            "task-1",
            MemoryCleanupStatus.CLEANED,
            (),
            MemoryCleanupAttribution.HARNESS,
            cleanup_phase.evidence_id,
        )
    )
    close_phase = completed_lifecycle_evidence(
        "task-1:close:evidence",
        DeadlinePolicyField.ENVIRONMENT_CLOSE,
    )
    position.record_lifecycle_phase(close_phase)
    position.record_environment_close(
        EnvironmentCloseEvidence(1, True, True, True, close_phase.evidence_id)
    )
    raw_result = CodingTaskResult(
        1,
        None,
        terminal_failure.failure,
        primary_failure_event_id=terminal_failure.event_id,
    )
    position.record_raw_outcome(raw_result)
    position.seal()
    raw_run_outcome = FailedAt(1, terminal_failure.failure)
    recorder.record_benchmark_run_outcome(raw_run_outcome)
    recorder.record_disposition(BenchmarkRunDisposition.SCORED)

    audited = MemoryAudit().audit(
        benchmark_run_id="run-1",
        raw_results=(raw_result,),
        raw_run_outcome=raw_run_outcome,
        boundary_evidence=(),
        run_records=recorder.envelopes,
    )

    assert audited.verdict.status is MemoryAuditStatus.PROTOCOL_VIOLATION
    assert audited.verdict.earliest_affected_task_position == 1


def test_memory_audit_never_turns_failed_between_positions_into_effective_success() -> None:
    with pytest.raises(ValueError, match="missing incident"):
        MemoryAudit().audit(
            benchmark_run_id="run-1",
            raw_results=(
                CodingTaskResult(1, 1, Completed()),
                CodingTaskResult(2, None, NotReached()),
            ),
            raw_run_outcome=FailedBetweenPositions(1, 2, "missing-incident"),
            boundary_evidence=(),
        )


def test_failed_between_positions_reduces_effective_task_results_from_its_incident() -> None:
    raw_results = (
        CodingTaskResult(1, 1, Completed()),
        CodingTaskResult(2, None, NotReached()),
    )
    incident = BenchmarkRunIncident(
        incident_id="boundary-protocol-failure",
        kind=IncidentKind.PROTOCOL,
        reason="cross-position memory protocol violation",
        actor=IncidentActor.MECHANISM,
        earliest_affected_task_position=1,
        evidence_integrity=True,
    )

    audited = MemoryAudit().audit(
        benchmark_run_id="run-1",
        raw_results=raw_results,
        raw_run_outcome=FailedBetweenPositions(1, 2, incident.incident_id),
        boundary_evidence=(),
        incidents={incident.incident_id: incident},
    )

    assert audited.raw_results == raw_results
    assert isinstance(audited.raw_results[0].outcome, Completed)
    assert isinstance(audited.effective_results[0].outcome, ProtocolFailed)
    assert isinstance(audited.effective_results[1].outcome, NotReached)
    assert isinstance(audited.effective_run_outcome, EffectiveFailedAt)
    assert audited.effective_run_outcome.task_position == 1


def test_memory_audit_checks_partial_attempt_session_against_finalization() -> None:
    attempt_id = "run-1:task-1:attempt-1"
    phase_evidence = AgentPhaseEvidence(
        attempt_id=attempt_id,
        grant_id="grant-1",
        evidence_segment_id="segment-1",
        grant_state=AttemptGrantState.REVOKED,
        evidence_segment_sealed=True,
        environment_quiescent=True,
        active_request_count_at_seal=0,
        exit_reason=AgentPhaseExitReason.NORMAL,
        resolved_agent_phase_timeout_seconds=5,
        resolved_agent_phase_close_timeout_seconds=2,
        agent_started_monotonic=0,
        agent_deadline_monotonic=5,
        agent_ended_monotonic=1,
        close_started_monotonic=1,
        close_deadline_monotonic=3,
        close_ended_monotonic=2,
    )
    partial = PartialAttemptRecord(
        task_position=1,
        attempt_number=1,
        attempt_id=attempt_id,
        policy_resolution_id="run-1:policy-resolution",
        input_feedback_source_attempt_id=None,
        phase_evidence=phase_evidence,
        agent_result=AgentPhaseResult(
            "partial-session",
            attempt_id,
            AgentPhaseTerminationReason.COMPLETED,
        ),
        guard_asset_divergence=GuardAssetDivergence.protected_visible_surface(
            "candidate changed protected guard",
            actor=IncidentActor.CANDIDATE,
        ).evidence,
    )
    finalization_evidence = FinalizationEvidence(
        task_position=1,
        session_summary=CodingTaskSessionSummary(
            "different-session",
            "task-1",
            finalized=True,
            model_usage=0,
        ),
        finalize_call_count=1,
        candidate_code_read_only=True,
        network_disabled=True,
        model_gateway_available=False,
        phase_evidence_id="task-1:finalization:evidence",
    )
    payloads = (
        PositionReached(1),
        partial,
        finalization_evidence,
        PositionSealed(1),
    )
    records = tuple(
        RunRecordEnvelope(
            schema_version=1,
            record_id=f"record-{sequence_number}",
            sequence_number=sequence_number,
            recorded_at_utc=datetime(2026, 7, 13, tzinfo=UTC),
            task_position=1,
            payload=payload,
        )
        for sequence_number, payload in enumerate(payloads, start=1)
    )

    audited = MemoryAudit().audit(
        benchmark_run_id="run-1",
        raw_results=(CodingTaskResult(1, 1, Completed()),),
        raw_run_outcome=CompletedBenchmarkRun(),
        boundary_evidence=(),
        run_records=records,
    )

    assert audited.verdict.status is MemoryAuditStatus.RECORD_INVALID
    assert audited.verdict.reason == (
        "finalization session identity differs from Agent phase evidence"
    )
