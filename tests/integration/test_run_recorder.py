from __future__ import annotations

import json
import os
import stat
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

import pytest

import agent_memory_lab.run_records.recorder as recorder_module
from agent_memory_lab.model_gateway import (
    AgentPhaseClockEvidence,
    AgentPhaseClosePartialEvidence,
    GatewayAttemptBinding,
    GatewayRevocationStartedEvidence,
)
from agent_memory_lab.models.agent import (
    AgentPhaseResult,
    AgentPhaseTerminationReason,
    CodingTaskSessionSummary,
)
from agent_memory_lab.models.benchmark import GuardVisibility
from agent_memory_lab.models.candidate_evidence import (
    AttemptCandidateEvidence,
    CandidateEvidenceRetention,
    CandidateEvidenceRetentionClass,
    CandidatePatchArtifact,
    CandidateSnapshotArtifact,
)
from agent_memory_lab.models.evaluation import (
    EvaluationExecutionResult,
    EvaluationPhase,
    EvaluationSnapshot,
    GuardAssetDivergence,
    PrivateEvaluationResult,
    TaskCorrectnessVerdict,
)
from agent_memory_lab.models.execution import (
    AgentPhaseEvidence,
    AgentPhaseExitReason,
    AgentProcessTranscriptEntry,
    AttemptGrantState,
    FinalizationEvidence,
)
from agent_memory_lab.models.feedback import FeedbackPolicy, PublicFeedback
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
    MemoryStateScopeView,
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
    FailedAt,
    IncidentKind,
    MechanismFailed,
    MechanismFailurePhase,
    NotReached,
    ProtocolActor,
    RunAbort,
    RunPartialState,
    RunPhase,
)
from agent_memory_lab.models.policies import (
    AttemptPolicy,
    PhaseDeadlinePolicy,
    PolicySource,
    ResolvedPolicies,
)
from agent_memory_lab.models.regressions import (
    RegressionCoverageGap,
    RegressionEpisode,
    ScenarioRegressionLedger,
)
from agent_memory_lab.models.run_records import (
    AgentPhaseCloseFailureKind,
    AgentPhaseClosePartialRecord,
    AttemptRecord,
    EmergencyEnvironmentCleanupEvidence,
    EnvironmentCloseEvidence,
    PartialAttemptRecord,
    PolicyResolutionRecord,
)
from agent_memory_lab.run_records.recorder import (
    CodingTaskPositionJournal,
    PositionJournalSealedError,
    PositionJournalStateError,
    RunRecorder,
    RunRecorderError,
    RunRecordSecretFilteringError,
)
from agent_memory_lab.run_records.secret_filtering import (
    RUN_RECORD_SECRET_REDACTION_MARKER,
    ExactValueRunRecordSecretFilter,
    RejectingExactValueRunRecordSecretFilter,
)

POLICY_RESOLUTION_ID = "test-run:policy-resolution"


def policy_resolution_record(
    *,
    max_attempts: int = 10,
) -> PolicyResolutionRecord:
    attempt_policy = AttemptPolicy(
        max_attempts_per_coding_task=max_attempts,
        agent_phase_timeout_seconds=5,
    )
    deadline_policy = PhaseDeadlinePolicy(2, 2, 2, 6, 2, 2, 2, 2)
    return PolicyResolutionRecord(
        policy_resolution_id=POLICY_RESOLUTION_ID,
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


def recorder_with_resolved_policies(
    root: Path,
    *,
    max_attempts: int = 10,
) -> RunRecorder:
    recorder = RunRecorder(root)
    recorder.record_policy_resolution(policy_resolution_record(max_attempts=max_attempts))
    return recorder


def test_first_record_fsyncs_the_new_jsonl_name_in_its_parent_directory(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fsynced_file_types: list[int] = []
    real_fsync = os.fsync

    def recording_fsync(file_descriptor: int) -> None:
        fsynced_file_types.append(stat.S_IFMT(os.fstat(file_descriptor).st_mode))
        real_fsync(file_descriptor)

    monkeypatch.setattr(recorder_module.os, "fsync", recording_fsync)

    recorder_with_resolved_policies(tmp_path / "run-records")

    first_file_fsync = fsynced_file_types.index(stat.S_IFREG)
    assert stat.S_IFDIR in fsynced_file_types[first_file_fsync + 1 :]


def test_recorder_rejects_preexisting_records_symlink_without_touching_target(
    tmp_path: Path,
) -> None:
    target = tmp_path / "outside.jsonl"
    target.write_bytes(b"")
    root = tmp_path / "run-records"
    root.mkdir()
    (root / "records.jsonl").symlink_to(target)

    with pytest.raises(RunRecorderError, match="symbolic link"):
        RunRecorder(root)

    assert target.read_bytes() == b""


def test_recorder_rejects_records_path_replacement_before_next_append(
    tmp_path: Path,
) -> None:
    root = tmp_path / "run-records"
    recorder = recorder_with_resolved_policies(root)
    original = root / "original-records.jsonl"
    (root / "records.jsonl").rename(original)
    replacement = root / "records.jsonl"
    replacement.write_bytes(b"")

    with pytest.raises(RunRecorderError, match="identity changed"):
        recorder.open_position(1)

    assert replacement.read_bytes() == b""
    assert b"PositionReached" not in original.read_bytes()


def test_recorder_rejects_records_file_mode_drift_before_append(tmp_path: Path) -> None:
    root = tmp_path / "run-records"
    recorder = recorder_with_resolved_policies(root)
    record_file = root / "records.jsonl"
    sealed_mode = stat.S_IMODE(record_file.lstat().st_mode)
    record_file.chmod(sealed_mode ^ stat.S_IXUSR)

    with pytest.raises(RunRecorderError, match="mode changed"):
        recorder.open_position(1)


def test_partial_record_write_irreversibly_poisons_the_recorder(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "run-records"
    recorder = recorder_with_resolved_policies(root)
    real_write = recorder_module.os.write
    write_calls = 0

    def partial_then_fail(file_descriptor: int, payload: bytes | memoryview) -> int:
        nonlocal write_calls
        write_calls += 1
        if write_calls == 1:
            return real_write(file_descriptor, payload[:11])
        raise OSError("synthetic partial write failure")

    monkeypatch.setattr(recorder_module.os, "write", partial_then_fail)
    with pytest.raises(OSError, match="synthetic partial write failure"):
        recorder.open_position(1)

    monkeypatch.setattr(recorder_module.os, "write", real_write)
    with pytest.raises(RunRecorderError, match="persistence failed"):
        recorder.open_position(1)

    assert not recorder.position_reached(1)
    assert len(recorder.envelopes) == 1


def test_recorder_rejects_preexisting_group_or_other_readable_file(
    tmp_path: Path,
) -> None:
    root = tmp_path / "run-records"
    root.mkdir()
    record_file = root / "records.jsonl"
    record_file.write_bytes(b"")
    record_file.chmod(0o644)

    with pytest.raises(RunRecorderError, match="private mode"):
        RunRecorder(root)

    assert record_file.read_bytes() == b""


def test_finalization_evidence_requires_a_finalized_session_summary() -> None:
    with pytest.raises(ValueError, match="finalized session summary"):
        FinalizationEvidence(
            task_position=1,
            session_summary=CodingTaskSessionSummary(
                agent_session_id="session-1",
                coding_task_id="task-1",
                finalized=False,
                model_usage=0,
            ),
            finalize_call_count=1,
            candidate_code_read_only=True,
            network_disabled=True,
            model_gateway_available=False,
            phase_evidence_id="task-1:finalization:evidence",
        )


def empty_setup(task_position: int = 1) -> AppliedMemorySetupRecord:
    return AppliedMemorySetupRecord(
        mechanism_id="none",
        coding_task_id=f"task-{task_position}",
        entries=(),
        setup_status=MemorySetupStatus.COMPLETE,
        phase_evidence_id=f"task-{task_position}:setup:evidence",
    )


def evaluation(
    phase: EvaluationPhase,
    *,
    task_position: int = 1,
    attempt_number: int | None = None,
    passed: bool = True,
) -> EvaluationExecutionResult:
    return EvaluationExecutionResult(
        private_result=PrivateEvaluationResult(
            snapshot=EvaluationSnapshot(
                snapshot_id=(
                    f"task-{task_position}:{phase.value}"
                    if attempt_number is None
                    else f"task-{task_position}:{phase.value}-{attempt_number}"
                ),
                phase=phase,
                task_position=task_position,
                attempt_number=attempt_number,
                observations=(),
            ),
            correctness=(TaskCorrectnessVerdict.PASS if passed else TaskCorrectnessVerdict.FAIL),
            details=(),
        ),
        guard_assets_verified=True,
        evaluator_containers_removed=True,
        phase_evidence_id=(
            f"task-{task_position}:{phase.value}"
            if attempt_number is None
            else f"task-{task_position}:{phase.value}-{attempt_number}"
        )
        + ":phase:evidence",
        invocation_evidence_ids=(),
    )


def finalization(
    *,
    task_position: int = 1,
    coding_task_id: str | None = None,
    agent_session_id: str = "session-1",
) -> FinalizationEvidence:
    return FinalizationEvidence(
        task_position=task_position,
        session_summary=CodingTaskSessionSummary(
            agent_session_id=agent_session_id,
            coding_task_id=coding_task_id or f"task-{task_position}",
            finalized=True,
            model_usage=0,
        ),
        finalize_call_count=1,
        candidate_code_read_only=True,
        network_disabled=True,
        model_gateway_available=False,
        phase_evidence_id=f"task-{task_position}:finalization:evidence",
    )


def lifecycle_evidence(
    position: CodingTaskPositionJournal,
    evidence_id: str,
    policy_field: DeadlinePolicyField,
    *,
    termination_reason: LifecycleTerminationReason = LifecycleTerminationReason.COMPLETED,
    attribution: ProtocolActor | None = None,
) -> LifecyclePhaseEvidence:
    resolution = position._recorder._policy_resolution_record
    assert resolution is not None
    timeout = policy_field.resolve(resolution.policies)
    ended = float(timeout) if termination_reason is LifecycleTerminationReason.DEADLINE else 1.0
    return LifecyclePhaseEvidence(
        evidence_id=evidence_id,
        phase_instance_id=evidence_id.removesuffix(":evidence"),
        task_position=position.task_position,
        policy_resolution_id=resolution.policy_resolution_id,
        policy_source=resolution.policies.source,
        policy_field=policy_field,
        resolved_timeout_seconds=timeout,
        started_monotonic=0.0,
        deadline_monotonic=float(timeout),
        ended_monotonic=ended,
        actual_duration_seconds=ended,
        termination_reason=termination_reason,
        attribution=attribution,
    )


def record_lifecycle_if_needed(
    position: CodingTaskPositionJournal,
    evidence: LifecyclePhaseEvidence,
) -> None:
    if evidence.evidence_id not in position._recorder._lifecycle_evidence:
        position.record_lifecycle_phase(evidence)


def record_evaluation(
    position: CodingTaskPositionJournal,
    result: EvaluationExecutionResult,
) -> None:
    record_lifecycle_if_needed(
        position,
        lifecycle_evidence(
            position,
            result.phase_evidence_id,
            DeadlinePolicyField.EVALUATION_PHASE,
        ),
    )
    CodingTaskPositionJournal.record_evaluation(position, result)


def record_memory_setup(
    position: CodingTaskPositionJournal,
    setup: AppliedMemorySetupRecord,
) -> None:
    record_lifecycle_if_needed(
        position,
        lifecycle_evidence(
            position,
            setup.phase_evidence_id,
            DeadlinePolicyField.MEMORY_SETUP,
        ),
    )
    CodingTaskPositionJournal.record_memory_setup(position, setup)


def record_attempt(position: CodingTaskPositionJournal, attempt: AttemptRecord) -> None:
    record_lifecycle_if_needed(
        position,
        lifecycle_evidence(
            position,
            attempt.evaluation.phase_evidence_id,
            DeadlinePolicyField.EVALUATION_PHASE,
        ),
    )
    CodingTaskPositionJournal.record_attempt(position, attempt)


def record_finalization(
    position: CodingTaskPositionJournal,
    evidence: FinalizationEvidence,
) -> None:
    record_lifecycle_if_needed(
        position,
        lifecycle_evidence(
            position,
            evidence.phase_evidence_id,
            DeadlinePolicyField.FINALIZATION,
        ),
    )
    CodingTaskPositionJournal.record_finalization(position, evidence)


def empty_cleanup(setup: AppliedMemorySetupRecord) -> MemoryCleanupRecord:
    return MemoryCleanupRecord.for_empty_setup(
        setup,
        phase_evidence_id=f"{setup.coding_task_id}:cleanup:evidence",
    )


def record_memory_cleanup(
    position: CodingTaskPositionJournal,
    cleanup: MemoryCleanupRecord,
) -> None:
    failed = cleanup.status is MemoryCleanupStatus.CLEANUP_FAILED
    actor = (
        ProtocolActor.MECHANISM
        if cleanup.attribution is MemoryCleanupAttribution.MECHANISM
        else ProtocolActor.INFRASTRUCTURE
    )
    record_lifecycle_if_needed(
        position,
        lifecycle_evidence(
            position,
            cleanup.phase_evidence_id,
            DeadlinePolicyField.MEMORY_CLEANUP,
            termination_reason=(
                LifecycleTerminationReason.ERROR if failed else LifecycleTerminationReason.COMPLETED
            ),
            attribution=actor if failed else None,
        ),
    )
    CodingTaskPositionJournal.record_memory_cleanup(position, cleanup)


def close_evidence(
    task_position: int,
    environment_closed: bool = True,
    credential_state_destroyed: bool = True,
    evidence_integrity: bool = True,
) -> EnvironmentCloseEvidence:
    return EnvironmentCloseEvidence(
        task_position,
        environment_closed,
        credential_state_destroyed,
        evidence_integrity,
        f"task-{task_position}:close:evidence",
    )


def record_environment_close(
    position: CodingTaskPositionJournal,
    evidence: EnvironmentCloseEvidence,
) -> None:
    succeeded = (
        evidence.environment_closed
        and evidence.credential_state_destroyed
        and evidence.evidence_integrity
    )
    record_lifecycle_if_needed(
        position,
        lifecycle_evidence(
            position,
            evidence.phase_evidence_id,
            DeadlinePolicyField.ENVIRONMENT_CLOSE,
            termination_reason=(
                LifecycleTerminationReason.COMPLETED
                if succeeded
                else LifecycleTerminationReason.ERROR
            ),
            attribution=None if succeeded else ProtocolActor.INFRASTRUCTURE,
        ),
    )
    CodingTaskPositionJournal.record_environment_close(position, evidence)


def attempt_record(
    attempt_number: int = 1,
    *,
    task_position: int = 1,
    passed: bool = True,
    agent_session_id: str = "session-1",
    grant_id: str | None = None,
    input_feedback_source_attempt_id: str | None = None,
    publish_feedback: bool = False,
    policy_resolution_id: str = POLICY_RESOLUTION_ID,
    process_transcript: tuple[AgentProcessTranscriptEntry, ...] = (),
) -> AttemptRecord:
    attempt_id = f"task-{task_position}:attempt-{attempt_number}"
    start = float(attempt_number * 10)
    return AttemptRecord(
        task_position=task_position,
        attempt_number=attempt_number,
        attempt_id=attempt_id,
        policy_resolution_id=policy_resolution_id,
        input_feedback_source_attempt_id=input_feedback_source_attempt_id,
        phase_evidence=AgentPhaseEvidence(
            attempt_id=attempt_id,
            grant_id=grant_id or f"grant-{attempt_number}",
            evidence_segment_id=f"segment-{attempt_number}",
            grant_state=AttemptGrantState.REVOKED,
            evidence_segment_sealed=True,
            environment_quiescent=True,
            active_request_count_at_seal=0,
            exit_reason=AgentPhaseExitReason.NORMAL,
            resolved_agent_phase_timeout_seconds=5,
            resolved_agent_phase_close_timeout_seconds=2,
            agent_started_monotonic=start,
            agent_deadline_monotonic=start + 5,
            agent_ended_monotonic=start + 1,
            close_started_monotonic=start + 1,
            close_deadline_monotonic=start + 3,
            close_ended_monotonic=start + 2,
            process_transcript=process_transcript,
        ),
        agent_result=AgentPhaseResult(
            agent_session_id=agent_session_id,
            attempt_id=attempt_id,
            termination_reason=AgentPhaseTerminationReason.COMPLETED,
        ),
        evaluation=evaluation(
            EvaluationPhase.ATTEMPT,
            task_position=task_position,
            attempt_number=attempt_number,
            passed=passed,
        ),
        published_feedback=(
            PublicFeedback(
                source_attempt_id=attempt_id,
                task_position=task_position,
                task_passed=False,
                visible_failure_count=0,
            )
            if publish_feedback
            else None
        ),
    )


def invented_candidate_evidence(attempt: AttemptRecord) -> AttemptCandidateEvidence:
    baseline_tree = "a" * 64
    evaluator_tree = "b" * 64
    return AttemptCandidateEvidence(
        schema_version=1,
        task_position=attempt.task_position,
        attempt_number=attempt.attempt_number,
        attempt_id=attempt.attempt_id,
        baseline_revision="baseline-revision",
        excluded_control_paths=(PurePosixPath(".git"),),
        retention=CandidateEvidenceRetention(
            retention_class=CandidateEvidenceRetentionClass.FORMAL_INDEFINITE,
            sealed_at_utc=datetime(2026, 7, 25, tzinfo=UTC),
            expires_at_utc=None,
        ),
        task_entry_snapshot=CandidateSnapshotArtifact(
            relative_path=PurePosixPath(
                "private-candidate-evidence/position-1/task-entry.snapshot.json.gz"
            ),
            sha256="c" * 64,
            byte_count=1,
            tree_sha256=baseline_tree,
        ),
        attempt_delta=CandidatePatchArtifact(
            relative_path=PurePosixPath(
                "private-candidate-evidence/position-1/attempt-1/attempt-delta.patch.json.gz"
            ),
            sha256="d" * 64,
            byte_count=1,
            base_tree_sha256=baseline_tree,
            result_tree_sha256=evaluator_tree,
            changed_paths=(PurePosixPath("app.py"),),
        ),
        task_cumulative=CandidatePatchArtifact(
            relative_path=PurePosixPath(
                "private-candidate-evidence/position-1/attempt-1/task-cumulative.patch.json.gz"
            ),
            sha256="e" * 64,
            byte_count=1,
            base_tree_sha256=baseline_tree,
            result_tree_sha256=evaluator_tree,
            changed_paths=(PurePosixPath("app.py"),),
        ),
        evaluator_snapshot_tree_sha256=evaluator_tree,
    )


def test_memory_setup_cannot_precede_pre_setup_evaluation(tmp_path: Path) -> None:
    position = recorder_with_resolved_policies(tmp_path / "records").open_position(1)

    with pytest.raises(PositionJournalStateError, match="PreSetupEvaluation"):
        record_memory_setup(position, empty_setup())


def test_task_entry_evaluation_requires_memory_setup(tmp_path: Path) -> None:
    position = recorder_with_resolved_policies(tmp_path / "records").open_position(1)
    record_evaluation(position, evaluation(EvaluationPhase.PRE_SETUP))

    with pytest.raises(PositionJournalStateError, match="AppliedMemorySetupRecord"):
        record_evaluation(position, evaluation(EvaluationPhase.TASK_ENTRY))


def test_finalization_requires_the_task_entry_evaluation(tmp_path: Path) -> None:
    position = recorder_with_resolved_policies(tmp_path / "records").open_position(1)
    record_evaluation(position, evaluation(EvaluationPhase.PRE_SETUP))
    record_memory_setup(position, empty_setup())

    with pytest.raises(PositionJournalStateError, match="TaskEntryEvaluation"):
        record_finalization(position, finalization())


def test_cleanup_cannot_skip_finalization_on_the_normal_path(tmp_path: Path) -> None:
    position = recorder_with_resolved_policies(tmp_path / "records").open_position(1)
    record_evaluation(position, evaluation(EvaluationPhase.PRE_SETUP))
    record_memory_setup(position, empty_setup())
    record_evaluation(position, evaluation(EvaluationPhase.TASK_ENTRY))

    with pytest.raises(PositionJournalStateError, match="FinalizationEvidence"):
        record_memory_cleanup(position, empty_cleanup(empty_setup()))


def test_environment_close_cannot_precede_memory_cleanup(tmp_path: Path) -> None:
    position = recorder_with_resolved_policies(tmp_path / "records").open_position(1)
    record_evaluation(position, evaluation(EvaluationPhase.PRE_SETUP))
    record_memory_setup(position, empty_setup())
    record_evaluation(position, evaluation(EvaluationPhase.TASK_ENTRY))
    record_finalization(position, finalization())

    with pytest.raises(PositionJournalStateError, match="MemoryCleanupRecord"):
        record_environment_close(position, close_evidence(1))


def test_attempt_cannot_follow_finalization(tmp_path: Path) -> None:
    position = recorder_with_resolved_policies(tmp_path / "records").open_position(1)
    record_evaluation(position, evaluation(EvaluationPhase.PRE_SETUP))
    record_memory_setup(position, empty_setup())
    record_evaluation(position, evaluation(EvaluationPhase.TASK_ENTRY))
    record_finalization(position, finalization())

    with pytest.raises(PositionJournalStateError, match="FinalizationEvidence"):
        record_attempt(position, attempt_record())


def test_finalization_coding_task_identity_must_match_memory_setup(tmp_path: Path) -> None:
    position = recorder_with_resolved_policies(tmp_path / "records").open_position(1)
    record_evaluation(position, evaluation(EvaluationPhase.PRE_SETUP))
    record_memory_setup(position, empty_setup())
    record_evaluation(position, evaluation(EvaluationPhase.TASK_ENTRY))

    with pytest.raises(PositionJournalStateError, match="coding task id"):
        record_finalization(position, finalization(coding_task_id="different-task"))


def test_finalization_session_identity_must_match_attempts(tmp_path: Path) -> None:
    position = recorder_with_resolved_policies(tmp_path / "records").open_position(1)
    record_evaluation(position, evaluation(EvaluationPhase.PRE_SETUP))
    record_memory_setup(position, empty_setup())
    record_evaluation(position, evaluation(EvaluationPhase.TASK_ENTRY))
    record_attempt(position, attempt_record(agent_session_id="attempt-session"))

    with pytest.raises(PositionJournalStateError, match="agent session id"):
        record_finalization(position, finalization(agent_session_id="other-session"))


def test_cleanup_coding_task_identity_must_match_memory_setup(tmp_path: Path) -> None:
    position = recorder_with_resolved_policies(tmp_path / "records").open_position(1)
    record_evaluation(position, evaluation(EvaluationPhase.PRE_SETUP))
    record_memory_setup(position, empty_setup())
    record_evaluation(position, evaluation(EvaluationPhase.TASK_ENTRY))
    record_finalization(position, finalization())
    cleanup = MemoryCleanupRecord(
        mechanism_id="none",
        coding_task_id="different-task",
        status=MemoryCleanupStatus.CLEANED,
        removed_contribution_ids=(),
        attribution=MemoryCleanupAttribution.HARNESS,
        phase_evidence_id="different-task:cleanup:evidence",
    )

    with pytest.raises(PositionJournalStateError, match="coding task id"):
        record_memory_cleanup(position, cleanup)


def test_completed_requires_a_passing_attempt(tmp_path: Path) -> None:
    position = recorder_with_resolved_policies(tmp_path / "records").open_position(1)
    record_evaluation(position, evaluation(EvaluationPhase.PRE_SETUP))
    setup = empty_setup()
    record_memory_setup(position, setup)
    record_evaluation(position, evaluation(EvaluationPhase.TASK_ENTRY))
    record_finalization(position, finalization())
    record_memory_cleanup(position, empty_cleanup(setup))
    record_environment_close(position, close_evidence(1))

    with pytest.raises(PositionJournalStateError, match="passing Attempt"):
        position.record_raw_outcome(CodingTaskResult(1, 1, Completed()))


def test_completed_first_green_must_match_the_first_passing_attempt(tmp_path: Path) -> None:
    position = recorder_with_resolved_policies(tmp_path / "records").open_position(1)
    record_evaluation(position, evaluation(EvaluationPhase.PRE_SETUP))
    setup = empty_setup()
    record_memory_setup(position, setup)
    record_evaluation(position, evaluation(EvaluationPhase.TASK_ENTRY))
    record_attempt(position, attempt_record(attempt_number=1, passed=True))
    record_finalization(position, finalization())
    record_memory_cleanup(position, empty_cleanup(setup))
    record_environment_close(position, close_evidence(1))

    with pytest.raises(PositionJournalStateError, match="first_green_attempt"):
        position.record_raw_outcome(CodingTaskResult(1, 2, Completed()))


@pytest.mark.parametrize("first_green_attempt", [None, 2])
def test_failed_outcome_first_green_must_match_the_first_passing_attempt(
    tmp_path: Path,
    first_green_attempt: int | None,
) -> None:
    position = recorder_with_resolved_policies(tmp_path / "records").open_position(1)
    record_task_entry_and_passing_attempt(position, 1)
    failure = position.record_terminal_failure(
        "finalization-failed",
        MechanismFailed(MechanismFailurePhase.FINALIZATION),
    )
    record_close_evidence(position, 1)

    with pytest.raises(PositionJournalStateError, match="first_green_attempt"):
        position.record_raw_outcome(
            CodingTaskResult(
                1,
                first_green_attempt,
                failure.failure,
                primary_failure_event_id=failure.event_id,
            )
        )


def test_failed_outcome_cannot_invent_first_green_without_a_passing_attempt(
    tmp_path: Path,
) -> None:
    position = recorder_with_resolved_policies(tmp_path / "records").open_position(1)
    record_evaluation(position, evaluation(EvaluationPhase.PRE_SETUP))
    record_memory_setup(position, empty_setup())
    record_evaluation(position, evaluation(EvaluationPhase.TASK_ENTRY))
    record_attempt(position, attempt_record(passed=False))
    failure = position.record_terminal_failure(
        "finalization-failed",
        MechanismFailed(MechanismFailurePhase.FINALIZATION),
    )
    record_close_evidence(position, 1)

    with pytest.raises(PositionJournalStateError, match="first_green_attempt"):
        position.record_raw_outcome(
            CodingTaskResult(
                1,
                1,
                failure.failure,
                primary_failure_event_id=failure.event_id,
            )
        )


def test_terminal_failure_blocks_new_work_but_allows_ordered_teardown(
    tmp_path: Path,
) -> None:
    position = recorder_with_resolved_policies(tmp_path / "records").open_position(1)
    record_evaluation(position, evaluation(EvaluationPhase.PRE_SETUP))
    setup = empty_setup()
    record_memory_setup(position, setup)
    record_evaluation(position, evaluation(EvaluationPhase.TASK_ENTRY))
    record_attempt(position, attempt_record(passed=False))
    position.record_terminal_failure(
        "attempts-exhausted",
        MechanismFailed(MechanismFailurePhase.RUNTIME),
    )

    with pytest.raises(PositionJournalStateError, match="terminal failure"):
        record_evaluation(position, evaluation(EvaluationPhase.TASK_ENTRY))
    with pytest.raises(PositionJournalStateError, match="terminal failure"):
        record_memory_setup(position, setup)
    with pytest.raises(PositionJournalStateError, match="terminal failure"):
        record_attempt(position, attempt_record(attempt_number=2))

    record_finalization(position, finalization())
    position.record_incident(
        BenchmarkRunIncident(
            "secondary-infrastructure",
            IncidentKind.INFRASTRUCTURE,
            "secondary teardown diagnostic",
            ProtocolActor.INFRASTRUCTURE,
            1,
            True,
        )
    )
    record_memory_cleanup(position, empty_cleanup(setup))


def test_completed_requires_successful_finalization_evidence(tmp_path: Path) -> None:
    position = recorder_with_resolved_policies(tmp_path / "records").open_position(1)
    record_evaluation(position, evaluation(EvaluationPhase.PRE_SETUP))
    setup = empty_setup()
    record_memory_setup(position, setup)
    record_evaluation(position, evaluation(EvaluationPhase.TASK_ENTRY))
    record_attempt(position, attempt_record())
    position.record_incident(
        BenchmarkRunIncident(
            incident_id="finalization-missing",
            kind=IncidentKind.INFRASTRUCTURE,
            reason="finalization evidence was unavailable",
            actor=ProtocolActor.INFRASTRUCTURE,
            earliest_affected_task_position=1,
            evidence_integrity=False,
        )
    )
    record_memory_cleanup(position, empty_cleanup(setup))
    record_environment_close(position, close_evidence(1))

    with pytest.raises(PositionJournalStateError, match="FinalizationEvidence"):
        position.record_raw_outcome(CodingTaskResult(1, 1, Completed()))


def test_attempt_cannot_follow_memory_cleanup(tmp_path: Path) -> None:
    position = recorder_with_resolved_policies(tmp_path / "attempt-after-cleanup").open_position(1)
    record_evaluation(position, evaluation(EvaluationPhase.PRE_SETUP))
    setup = empty_setup()
    record_memory_setup(position, setup)
    record_evaluation(position, evaluation(EvaluationPhase.TASK_ENTRY))
    position.record_incident(
        BenchmarkRunIncident(
            "aborted-agent-phase",
            IncidentKind.INFRASTRUCTURE,
            "Agent phase aborted",
            ProtocolActor.INFRASTRUCTURE,
            1,
            False,
        )
    )
    record_memory_cleanup(position, empty_cleanup(setup))

    with pytest.raises(PositionJournalStateError, match="MemoryCleanupRecord"):
        record_attempt(position, attempt_record())


def test_finalization_cannot_follow_memory_cleanup(tmp_path: Path) -> None:
    position = recorder_with_resolved_policies(
        tmp_path / "finalization-after-cleanup"
    ).open_position(1)
    record_evaluation(position, evaluation(EvaluationPhase.PRE_SETUP))
    setup = empty_setup()
    record_memory_setup(position, setup)
    record_evaluation(position, evaluation(EvaluationPhase.TASK_ENTRY))
    position.record_incident(
        BenchmarkRunIncident(
            "aborted-finalization",
            IncidentKind.INFRASTRUCTURE,
            "finalization aborted",
            ProtocolActor.INFRASTRUCTURE,
            1,
            False,
        )
    )
    record_memory_cleanup(position, empty_cleanup(setup))

    with pytest.raises(PositionJournalStateError, match="MemoryCleanupRecord"):
        record_finalization(position, finalization())


def test_attempt_grant_ids_are_unique_across_the_whole_position(tmp_path: Path) -> None:
    position = recorder_with_resolved_policies(tmp_path / "grant-ids").open_position(1)
    record_evaluation(position, evaluation(EvaluationPhase.PRE_SETUP))
    record_memory_setup(position, empty_setup())
    record_evaluation(position, evaluation(EvaluationPhase.TASK_ENTRY))
    first = attempt_record(
        1,
        passed=False,
        grant_id="grant-one",
        publish_feedback=True,
    )
    second = attempt_record(
        2,
        passed=False,
        grant_id="grant-two",
        input_feedback_source_attempt_id=first.attempt_id,
        publish_feedback=True,
    )
    record_attempt(position, first)
    record_attempt(position, second)

    with pytest.raises(PositionJournalStateError, match="new AttemptGrant"):
        record_attempt(
            position,
            attempt_record(
                3,
                grant_id="grant-one",
                input_feedback_source_attempt_id=second.attempt_id,
            ),
        )


def prepared_position(
    tmp_path: Path,
    *,
    max_attempts: int = 10,
) -> CodingTaskPositionJournal:
    recorder = recorder_with_resolved_policies(
        tmp_path / "policy-validation", max_attempts=max_attempts
    )
    position = recorder.open_position(1)
    record_evaluation(position, evaluation(EvaluationPhase.PRE_SETUP))
    record_memory_setup(position, empty_setup())
    record_evaluation(position, evaluation(EvaluationPhase.TASK_ENTRY))
    return position


def agent_phase_close_partial_record(
    *,
    attempt_id: str = "attempt-partial-close",
    grant_id: str = "grant-partial-close",
) -> AgentPhaseClosePartialRecord:
    binding = GatewayAttemptBinding(
        coding_task_id="task-1",
        gateway_identity_id="gateway-1",
        attempt_id=attempt_id,
        grant_id=grant_id,
    )
    return AgentPhaseClosePartialRecord(
        task_position=1,
        policy_resolution_id=POLICY_RESOLUTION_ID,
        failure_kind=AgentPhaseCloseFailureKind.OPERATION_FAILED,
        partial_evidence=AgentPhaseClosePartialEvidence(
            agent_phase=AgentPhaseClockEvidence(
                binding=binding,
                resolved_timeout_seconds=5,
                started_monotonic=0.0,
                deadline_monotonic=5.0,
                ended_monotonic=1.0,
                deadline_reached=False,
            ),
            resolved_close_timeout_seconds=2,
            close_started_monotonic=1.0,
            close_deadline_monotonic=3.0,
            close_ended_monotonic=2.0,
            grant_state=AttemptGrantState.REVOKING,
            operations=("grant_revoke_started",),
            failed_operation="agent_processes_stopped",
            gateway_revocation_started=GatewayRevocationStartedEvidence(
                binding=binding,
                model_grant_state=AttemptGrantState.REVOKING,
                oauth_grant_state=AttemptGrantState.REVOKING,
                model_new_requests_rejected=True,
                oauth_new_requests_rejected=True,
                surfaces_transitioned_atomically=True,
                model_active_request_count_at_revoke=1,
                oauth_active_request_count_at_revoke=0,
                model_cancellation_initiated_request_count=1,
                oauth_cancellation_initiated_request_count=0,
            ),
        ),
    )


def test_partial_agent_close_is_appended_before_incident_and_blocks_scored_attempt(
    tmp_path: Path,
) -> None:
    position = prepared_position(tmp_path)
    record = agent_phase_close_partial_record()

    position.record_agent_phase_close_partial(record)
    position.record_incident(
        BenchmarkRunIncident(
            incident_id="partial-close-infrastructure",
            kind=IncidentKind.INFRASTRUCTURE,
            reason="Agent phase close barrier failed",
            actor=ProtocolActor.INFRASTRUCTURE,
            earliest_affected_task_position=1,
            evidence_integrity=False,
        )
    )

    payloads = tuple(envelope.payload for envelope in position._recorder.envelopes)
    partial_index = payloads.index(record)
    incident_index = next(
        index for index, payload in enumerate(payloads) if isinstance(payload, BenchmarkRunIncident)
    )
    assert partial_index < incident_index
    assert not any(isinstance(payload, AttemptRecord) for payload in payloads)
    assert record.grant_state is AttemptGrantState.REVOKING
    assert record.evidence_segment_sealed is False
    assert record.grant_revoked is False

    with pytest.raises(PositionJournalStateError, match="partial Agent close"):
        record_attempt(position, attempt_record())

    persisted = (position._recorder.root / "records.jsonl").read_text(encoding="utf-8")
    assert '"raw_provider_data_persisted":false' in persisted
    assert '"evidence_segment_sealed":false' in persisted
    assert '"grant_revoked":false' in persisted
    assert '"stdout"' not in persisted
    assert '"stderr"' not in persisted


def test_partial_agent_close_accepts_a_later_attempt_with_fresh_identities(
    tmp_path: Path,
) -> None:
    position = prepared_position(tmp_path)
    first = attempt_record(passed=False, publish_feedback=True)
    record_attempt(position, first)
    partial = agent_phase_close_partial_record(
        attempt_id="task-1:attempt-2",
        grant_id="grant-2",
    )

    position.record_agent_phase_close_partial(partial)

    payloads = tuple(envelope.payload for envelope in position._recorder.envelopes)
    assert payloads.index(first) < payloads.index(partial)


def test_partial_agent_close_cannot_be_backfilled_after_an_incident(tmp_path: Path) -> None:
    position = prepared_position(tmp_path)
    position.record_incident(
        BenchmarkRunIncident(
            incident_id="already-recorded-infrastructure",
            kind=IncidentKind.INFRASTRUCTURE,
            reason="Agent phase close barrier failed",
            actor=ProtocolActor.INFRASTRUCTURE,
            earliest_affected_task_position=1,
            evidence_integrity=False,
        )
    )

    with pytest.raises(PositionJournalStateError, match="before its incident"):
        position.record_agent_phase_close_partial(agent_phase_close_partial_record())

    assert not any(
        isinstance(envelope.payload, AgentPhaseClosePartialRecord)
        for envelope in position._recorder.envelopes
    )


@pytest.mark.parametrize(
    ("attempt_id", "grant_id"),
    (
        ("task-1:attempt-1", "fresh-grant"),
        ("fresh-attempt", "grant-1"),
    ),
)
def test_partial_agent_close_rejects_reused_attempt_or_grant_identity(
    tmp_path: Path,
    attempt_id: str,
    grant_id: str,
) -> None:
    position = prepared_position(tmp_path)
    record_attempt(position, attempt_record(passed=False, publish_feedback=True))

    with pytest.raises(
        PositionJournalStateError,
        match="new Attempt and AttemptGrant",
    ):
        position.record_agent_phase_close_partial(
            agent_phase_close_partial_record(
                attempt_id=attempt_id,
                grant_id=grant_id,
            )
        )


def secret_bearing_transcript(secret: str) -> AgentProcessTranscriptEntry:
    return AgentProcessTranscriptEntry(
        sequence_number=1,
        arguments=("provider-cli", f"--oauth-token={secret}", secret),
        working_directory=PurePosixPath("."),
        started_monotonic=10.0,
        ended_monotonic=11.0,
        exit_code=0,
        stdout=f"provider stdout contained {secret}",
        stderr=f"provider stderr contained {secret}",
    )


def test_recorder_redacts_nested_transport_before_fsync_and_in_memory_retention(
    tmp_path: Path,
) -> None:
    secret = "synthetic-oauth-secret-value"
    root = tmp_path / "redacted-run-records"
    recorder = RunRecorder(
        root,
        secret_filter=ExactValueRunRecordSecretFilter((secret,)),
        record_id_factory=lambda: f"record-{secret}",
    )
    recorder.record_policy_resolution(policy_resolution_record())
    position = recorder.open_position(1)
    record_evaluation(position, evaluation(EvaluationPhase.PRE_SETUP))
    record_memory_setup(position, empty_setup())
    record_evaluation(position, evaluation(EvaluationPhase.TASK_ENTRY))

    record_attempt(
        position,
        attempt_record(process_transcript=(secret_bearing_transcript(secret),)),
    )

    persisted = (root / "records.jsonl").read_text(encoding="utf-8")
    assert secret not in persisted
    assert RUN_RECORD_SECRET_REDACTION_MARKER in persisted
    assert secret not in repr(recorder.envelopes)
    assert recorder.envelopes[0].record_id == f"record-{RUN_RECORD_SECRET_REDACTION_MARKER}"
    attempt = next(
        envelope.payload
        for envelope in recorder.envelopes
        if isinstance(envelope.payload, AttemptRecord)
    )
    transcript = attempt.phase_evidence.process_transcript[0]
    assert transcript.arguments == (
        "provider-cli",
        f"--oauth-token={RUN_RECORD_SECRET_REDACTION_MARKER}",
        RUN_RECORD_SECRET_REDACTION_MARKER,
    )
    assert transcript.stdout == f"provider stdout contained {RUN_RECORD_SECRET_REDACTION_MARKER}"
    assert transcript.stderr == f"provider stderr contained {RUN_RECORD_SECRET_REDACTION_MARKER}"


class FailingRunRecordSecretFilter:
    def __init__(self, rejected_text: str) -> None:
        self._rejected_text = rejected_text

    def filter_text(self, text: str) -> str:
        if self._rejected_text in text:
            raise RuntimeError(f"inspection exposed {self._rejected_text}")
        return text


def test_nested_secret_inspection_failure_preserves_exact_jsonl_prefix(
    tmp_path: Path,
) -> None:
    secret = "synthetic-secret-that-breaks-inspection"
    root = tmp_path / "failed-secret-inspection"
    recorder = RunRecorder(root, secret_filter=FailingRunRecordSecretFilter(secret))
    recorder.record_policy_resolution(policy_resolution_record())
    position = recorder.open_position(1)
    record_evaluation(position, evaluation(EvaluationPhase.PRE_SETUP))
    record_memory_setup(position, empty_setup())
    record_evaluation(position, evaluation(EvaluationPhase.TASK_ENTRY))
    attempt = attempt_record(process_transcript=(secret_bearing_transcript(secret),))
    record_lifecycle_if_needed(
        position,
        lifecycle_evidence(
            position,
            attempt.evaluation.phase_evidence_id,
            DeadlinePolicyField.EVALUATION_PHASE,
        ),
    )
    prefix = (root / "records.jsonl").read_bytes()
    envelope_count = len(recorder.envelopes)

    with pytest.raises(RunRecordSecretFilteringError) as error:
        CodingTaskPositionJournal.record_attempt(position, attempt)

    assert secret not in str(error.value)
    assert error.value.__cause__ is None
    assert error.value.__context__ is None
    assert (root / "records.jsonl").read_bytes() == prefix
    assert len(recorder.envelopes) == envelope_count
    assert secret not in repr(recorder.envelopes)
    with pytest.raises(RunRecorderError, match="persistence failed"):
        position.record_incident(
            BenchmarkRunIncident(
                "post-filter-failure",
                IncidentKind.PROTOCOL,
                "recorder must stay closed",
                ProtocolActor.UNKNOWN,
                1,
                True,
            )
        )


def test_first_record_registered_secret_rejection_happens_before_any_fsync(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    secret = POLICY_RESOLUTION_ID
    fsync_calls: list[int] = []
    monkeypatch.setattr(recorder_module.os, "fsync", fsync_calls.append)
    root = tmp_path / "first-record-filter-failure"
    recorder = RunRecorder(
        root,
        secret_filter=RejectingExactValueRunRecordSecretFilter((secret,)),
    )

    with pytest.raises(RunRecordSecretFilteringError):
        recorder.record_policy_resolution(policy_resolution_record())

    assert fsync_calls == []
    assert recorder.envelopes == ()
    assert (root / "records.jsonl").read_bytes() == b""


def test_registered_exact_secret_rejects_nested_envelope_and_poison_recorder(
    tmp_path: Path,
) -> None:
    credential = "synthetic-runtime-provider-credential"
    gateway_identity = "synthetic-runtime-gateway-identity"
    root = tmp_path / "registered-secret-rejection"
    secret_filter = RejectingExactValueRunRecordSecretFilter((credential,))
    recorder = RunRecorder(root, secret_filter=secret_filter)
    recorder.record_policy_resolution(policy_resolution_record())
    position = recorder.open_position(1)
    record_evaluation(position, evaluation(EvaluationPhase.PRE_SETUP))
    record_memory_setup(position, empty_setup())
    record_evaluation(position, evaluation(EvaluationPhase.TASK_ENTRY))
    attempt = attempt_record(process_transcript=(secret_bearing_transcript(gateway_identity),))
    record_lifecycle_if_needed(
        position,
        lifecycle_evidence(
            position,
            attempt.evaluation.phase_evidence_id,
            DeadlinePolicyField.EVALUATION_PHASE,
        ),
    )
    prefix = (root / "records.jsonl").read_bytes()
    envelope_count = len(recorder.envelopes)
    secret_filter.register_secret_values((gateway_identity,))

    with pytest.raises(RunRecordSecretFilteringError) as error:
        position.record_attempt(attempt)

    assert credential not in repr(secret_filter)
    assert gateway_identity not in repr(secret_filter)
    assert credential not in repr(vars(secret_filter))
    assert gateway_identity not in repr(vars(secret_filter))
    assert credential not in str(error.value)
    assert gateway_identity not in str(error.value)
    assert error.value.__cause__ is None
    assert error.value.__context__ is None
    assert (root / "records.jsonl").read_bytes() == prefix
    assert len(recorder.envelopes) == envelope_count
    with pytest.raises(RunRecorderError, match="persistence failed"):
        position.record_incident(
            BenchmarkRunIncident(
                "registered-secret-poisoned",
                IncidentKind.PROTOCOL,
                "recorder must stay closed",
                ProtocolActor.UNKNOWN,
                1,
                True,
            )
        )


def test_attempt_must_reference_the_run_policy_resolution(tmp_path: Path) -> None:
    position = prepared_position(tmp_path)

    with pytest.raises(PositionJournalStateError, match="policy resolution"):
        record_attempt(position, attempt_record(policy_resolution_id="another-policy"))


def test_attempt_cannot_invent_an_unsealed_candidate_evidence_reference(
    tmp_path: Path,
) -> None:
    position = prepared_position(tmp_path)
    attempt = attempt_record()
    invented = replace(
        attempt,
        candidate_evidence=invented_candidate_evidence(attempt),
    )

    with pytest.raises(PositionJournalStateError, match="not sealed independently"):
        record_attempt(position, invented)


def test_partial_attempt_must_reference_the_run_policy_resolution(tmp_path: Path) -> None:
    position = prepared_position(tmp_path)
    complete = attempt_record()
    partial = PartialAttemptRecord(
        task_position=complete.task_position,
        attempt_number=complete.attempt_number,
        attempt_id=complete.attempt_id,
        policy_resolution_id="another-policy",
        input_feedback_source_attempt_id=complete.input_feedback_source_attempt_id,
        phase_evidence=complete.phase_evidence,
        agent_result=complete.agent_result,
        guard_asset_divergence=GuardAssetDivergence("pristine guard mismatch").evidence,
    )

    with pytest.raises(PositionJournalStateError, match="policy resolution"):
        position.record_partial_attempt(partial)


def test_partial_attempt_cannot_invent_an_unsealed_candidate_evidence_reference(
    tmp_path: Path,
) -> None:
    position = prepared_position(tmp_path)
    complete = attempt_record()
    partial = PartialAttemptRecord(
        task_position=complete.task_position,
        attempt_number=complete.attempt_number,
        attempt_id=complete.attempt_id,
        policy_resolution_id=complete.policy_resolution_id,
        input_feedback_source_attempt_id=complete.input_feedback_source_attempt_id,
        phase_evidence=complete.phase_evidence,
        agent_result=complete.agent_result,
        guard_asset_divergence=GuardAssetDivergence("pristine guard mismatch").evidence,
        candidate_evidence=invented_candidate_evidence(complete),
    )

    with pytest.raises(PositionJournalStateError, match="not sealed independently"):
        position.record_partial_attempt(partial)


@pytest.mark.parametrize(
    ("field_name", "resolved_seconds", "deadline"),
    [
        ("resolved_agent_phase_timeout_seconds", 6, 16.0),
        ("resolved_agent_phase_close_timeout_seconds", 3, 14.0),
    ],
)
def test_attempt_timeouts_must_match_the_run_policy_resolution(
    tmp_path: Path,
    field_name: str,
    resolved_seconds: int,
    deadline: float,
) -> None:
    position = prepared_position(tmp_path)
    attempt = attempt_record()
    deadline_field = (
        "agent_deadline_monotonic"
        if field_name == "resolved_agent_phase_timeout_seconds"
        else "close_deadline_monotonic"
    )
    mismatched_evidence = replace(
        attempt.phase_evidence,
        **{field_name: resolved_seconds, deadline_field: deadline},
    )

    with pytest.raises(PositionJournalStateError, match="resolved timeout"):
        record_attempt(position, replace(attempt, phase_evidence=mismatched_evidence))


def test_attempt_number_cannot_exceed_the_resolved_maximum(tmp_path: Path) -> None:
    position = prepared_position(tmp_path, max_attempts=2)

    with pytest.raises(PositionJournalStateError, match="maximum of 2"):
        record_attempt(position, attempt_record(attempt_number=3))


def record_close_evidence(position: CodingTaskPositionJournal, task_position: int) -> None:
    record_memory_cleanup(
        position,
        MemoryCleanupRecord(
            mechanism_id="none",
            coding_task_id=f"task-{task_position}",
            status=MemoryCleanupStatus.CLEANED,
            removed_contribution_ids=(),
            attribution=MemoryCleanupAttribution.HARNESS,
            phase_evidence_id=f"task-{task_position}:cleanup:evidence",
        ),
    )
    record_environment_close(
        position,
        EnvironmentCloseEvidence(
            task_position=task_position,
            environment_closed=True,
            credential_state_destroyed=True,
            evidence_integrity=True,
            phase_evidence_id=f"task-{task_position}:close:evidence",
        ),
    )


def record_task_entry_and_passing_attempt(
    position: CodingTaskPositionJournal, task_position: int
) -> AppliedMemorySetupRecord:
    record_evaluation(position, evaluation(EvaluationPhase.PRE_SETUP, task_position=task_position))
    setup = empty_setup(task_position)
    record_memory_setup(position, setup)
    record_evaluation(position, evaluation(EvaluationPhase.TASK_ENTRY, task_position=task_position))
    record_attempt(position, attempt_record(task_position=task_position))
    return setup


def record_successful_lifecycle_evidence(
    position: CodingTaskPositionJournal, task_position: int
) -> None:
    setup = record_task_entry_and_passing_attempt(position, task_position)
    record_finalization(
        position, finalization(task_position=task_position, coding_task_id=f"task-{task_position}")
    )
    record_memory_cleanup(position, empty_cleanup(setup))
    record_environment_close(position, close_evidence(task_position))


def record_abort_incident(position: CodingTaskPositionJournal, task_position: int) -> None:
    position.record_incident(
        BenchmarkRunIncident(
            incident_id=f"task-{task_position}:abort",
            kind=IncidentKind.INFRASTRUCTURE,
            reason="phase aborted",
            actor=ProtocolActor.INFRASTRUCTURE,
            earliest_affected_task_position=task_position,
            evidence_integrity=False,
        )
    )


def test_position_markers_are_the_only_reach_truth_and_records_are_append_only(
    tmp_path: Path,
) -> None:
    recorder = recorder_with_resolved_policies(tmp_path / "run-records")

    position = recorder.open_position(1)
    record_successful_lifecycle_evidence(position, 1)
    position.record_raw_outcome(CodingTaskResult(1, 1, Completed()))
    position.seal()

    assert recorder.reached_positions == (1,)
    assert recorder.position_reached(1) is True
    assert recorder.position_reached(2) is False
    assert [type(envelope.payload).__name__ for envelope in recorder.envelopes] == [
        "PolicyResolutionRecord",
        "PositionReached",
        "LifecyclePhaseEvidence",
        "EvaluationExecutionResult",
        "LifecyclePhaseEvidence",
        "AppliedMemorySetupRecord",
        "LifecyclePhaseEvidence",
        "EvaluationExecutionResult",
        "LifecyclePhaseEvidence",
        "AttemptRecord",
        "LifecyclePhaseEvidence",
        "FinalizationEvidence",
        "LifecyclePhaseEvidence",
        "MemoryCleanupRecord",
        "LifecyclePhaseEvidence",
        "EnvironmentCloseEvidence",
        "CodingTaskResult",
        "PositionSealed",
    ]
    with pytest.raises(PositionJournalSealedError):
        position.record_raw_outcome(CodingTaskResult(1, 1, Completed()))

    persisted = [
        json.loads(line)
        for line in (tmp_path / "run-records/records.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
    ]
    assert [record["sequence_number"] for record in persisted] == list(range(1, 19))
    assert [record["payload_type"] for record in persisted] == [
        "PolicyResolutionRecord",
        "PositionReached",
        "LifecyclePhaseEvidence",
        "EvaluationExecutionResult",
        "LifecyclePhaseEvidence",
        "AppliedMemorySetupRecord",
        "LifecyclePhaseEvidence",
        "EvaluationExecutionResult",
        "LifecyclePhaseEvidence",
        "AttemptRecord",
        "LifecyclePhaseEvidence",
        "FinalizationEvidence",
        "LifecyclePhaseEvidence",
        "MemoryCleanupRecord",
        "LifecyclePhaseEvidence",
        "EnvironmentCloseEvidence",
        "CodingTaskResult",
        "PositionSealed",
    ]


def test_boundary_failure_does_not_mark_the_next_position_reached(tmp_path: Path) -> None:
    recorder = recorder_with_resolved_policies(tmp_path / "run-records")
    first = recorder.open_position(1)
    record_successful_lifecycle_evidence(first, 1)
    first.record_raw_outcome(CodingTaskResult(1, 1, Completed()))
    first.seal()
    incident = BenchmarkRunIncident(
        incident_id="incident-1",
        kind=IncidentKind.PROTOCOL,
        reason="stale contribution",
        actor=ProtocolActor.MECHANISM,
        earliest_affected_task_position=1,
        evidence_integrity=True,
    )

    outcome = recorder.record_failed_between_positions(
        after_task_position=1, before_task_position=2, incident=incident
    )

    assert outcome.incident_id == "incident-1"
    assert recorder.reached_positions == (1,)
    assert recorder.position_reached(2) is False


def test_workspace_abort_can_target_next_position_after_completed_prior_task(
    tmp_path: Path,
) -> None:
    recorder = recorder_with_resolved_policies(tmp_path / "run-records")
    first = recorder.open_position(1)
    record_successful_lifecycle_evidence(first, 1)
    first.record_raw_outcome(CodingTaskResult(1, 1, Completed()))
    first.seal()
    abort = RunAbort(
        phase=RunPhase.WORKSPACE_PREPARE,
        target_task_position=2,
        reached_task_position=None,
        partial_state=RunPartialState.NOT_STARTED,
        evidence_integrity=False,
    )

    recorder.record_run_abort(abort)
    recorder.record_disposition(BenchmarkRunDisposition.INFRASTRUCTURE_INVALID)

    assert recorder.reached_positions == (1,)
    assert recorder.position_reached(2) is False
    assert recorder.envelopes[-2].payload is abort
    assert recorder.envelopes[-1].payload is BenchmarkRunDisposition.INFRASTRUCTURE_INVALID


def test_boundary_failure_cannot_claim_an_unreached_earliest_position(
    tmp_path: Path,
) -> None:
    recorder = recorder_with_resolved_policies(tmp_path / "run-records")
    first = recorder.open_position(1)
    record_successful_lifecycle_evidence(first, 1)
    first.record_raw_outcome(CodingTaskResult(1, 1, Completed()))
    first.seal()
    incident = BenchmarkRunIncident(
        incident_id="incident-unreached",
        kind=IncidentKind.PROTOCOL,
        reason="invalid future attribution",
        actor=ProtocolActor.MECHANISM,
        earliest_affected_task_position=2,
        evidence_integrity=True,
    )

    with pytest.raises(PositionJournalStateError, match="already sealed position"):
        recorder.record_failed_between_positions(
            after_task_position=1,
            before_task_position=2,
            incident=incident,
        )

    assert recorder.position_reached(2) is False


def test_position_reached_remains_true_when_pre_setup_evaluation_aborts(tmp_path: Path) -> None:
    recorder = recorder_with_resolved_policies(tmp_path / "run-records")
    position = recorder.open_position(1)
    record_abort_incident(position, 1)
    record_close_evidence(position, 1)
    position.record_run_abort(
        RunAbort(
            phase=RunPhase.PRE_SETUP_EVALUATION,
            target_task_position=1,
            reached_task_position=1,
            partial_state=RunPartialState.POSITION_REACHED,
            evidence_integrity=False,
        )
    )
    position.seal()

    assert recorder.position_reached(1) is True
    assert recorder.position_reached(2) is False
    with pytest.raises(PositionJournalStateError, match="RunAbort"):
        recorder.record_benchmark_run_outcome(CompletedBenchmarkRun())
    with pytest.raises(PositionJournalStateError, match="excluded disposition"):
        recorder.record_disposition(BenchmarkRunDisposition.SCORED)
    recorder.record_disposition(BenchmarkRunDisposition.INFRASTRUCTURE_INVALID)


def test_reached_abort_accepts_emergency_cleanup_after_disposition_before_audit(
    tmp_path: Path,
) -> None:
    recorder = recorder_with_resolved_policies(tmp_path / "run-records")
    position = recorder.open_position(1)
    record_abort_incident(position, 1)
    record_close_evidence(position, 1)
    position.record_run_abort(
        RunAbort(
            phase=RunPhase.AGENT,
            target_task_position=1,
            reached_task_position=1,
            partial_state=RunPartialState.AGENT_PARTIAL,
            evidence_integrity=False,
        )
    )
    position.seal()
    recorder.record_disposition(BenchmarkRunDisposition.INFRASTRUCTURE_INVALID)

    recorder.record_emergency_environment_cleanup(
        EmergencyEnvironmentCleanupEvidence(
            evidence_id="run-1:emergency-environment-cleanup",
            resolved_timeout_seconds=60,
            started_monotonic=10.0,
            deadline_monotonic=70.0,
            ended_monotonic=11.0,
            registered_cleanup_ids=(),
            attempts=(),
            clock_integrity=True,
            resource_cleanup_safe=True,
            batch_continuation_safe=False,
        )
    )

    assert isinstance(
        recorder.envelopes[-1].payload,
        EmergencyEnvironmentCleanupEvidence,
    )


@pytest.mark.parametrize(
    "wrong_disposition",
    (
        BenchmarkRunDisposition.BENCHMARK_INVALID,
        BenchmarkRunDisposition.EXPERIMENT_CONTAMINATED,
    ),
)
def test_reached_abort_requires_the_exact_disposition_of_its_excluded_incident(
    tmp_path: Path,
    wrong_disposition: BenchmarkRunDisposition,
) -> None:
    recorder = recorder_with_resolved_policies(tmp_path / wrong_disposition.value)
    position = recorder.open_position(1)
    record_abort_incident(position, 1)
    record_close_evidence(position, 1)
    position.record_run_abort(
        RunAbort(
            phase=RunPhase.PRE_SETUP_EVALUATION,
            target_task_position=1,
            reached_task_position=1,
            partial_state=RunPartialState.POSITION_REACHED,
            evidence_integrity=False,
        )
    )
    position.seal()

    with pytest.raises(PositionJournalStateError, match="requires InfrastructureInvalid"):
        recorder.record_disposition(wrong_disposition)

    recorder.record_disposition(BenchmarkRunDisposition.INFRASTRUCTURE_INVALID)


def test_reached_position_rejects_not_reached_outcome_and_premature_seal(
    tmp_path: Path,
) -> None:
    recorder = recorder_with_resolved_policies(tmp_path / "run-records")
    position = recorder.open_position(1)

    with pytest.raises(PositionJournalStateError, match="NotReached"):
        position.record_raw_outcome(CodingTaskResult(1, None, NotReached()))

    with pytest.raises(PositionJournalStateError, match="cleanup and environment-close evidence"):
        position.record_raw_outcome(CodingTaskResult(1, 1, Completed()))

    record_successful_lifecycle_evidence(position, 1)
    position.record_raw_outcome(CodingTaskResult(1, 1, Completed()))
    position.seal()


def test_recorder_assigns_terminal_sequence_and_persists_run_outcome_and_disposition(
    tmp_path: Path,
) -> None:
    recorder = recorder_with_resolved_policies(tmp_path / "run-records")
    position = recorder.open_position(1)
    record_task_entry_and_passing_attempt(position, 1)
    failure_event = position.record_terminal_failure(
        "mechanism-1", MechanismFailed(MechanismFailurePhase.FINALIZATION)
    )
    record_close_evidence(position, 1)
    position.record_raw_outcome(
        CodingTaskResult(
            task_position=1,
            first_green_attempt=1,
            outcome=MechanismFailed(MechanismFailurePhase.FINALIZATION),
            primary_failure_event_id="mechanism-1",
        )
    )
    position.seal()
    recorder.record_benchmark_run_outcome(
        FailedAt(1, MechanismFailed(MechanismFailurePhase.FINALIZATION))
    )
    recorder.record_disposition(BenchmarkRunDisposition.SCORED)

    assert failure_event.sequence_number == 11
    assert recorder.envelopes[10].sequence_number == failure_event.sequence_number
    assert [type(envelope.payload).__name__ for envelope in recorder.envelopes[-2:]] == [
        "FailedAt",
        "BenchmarkRunDisposition",
    ]


def test_workspace_prepare_abort_targets_but_does_not_reach_position(tmp_path: Path) -> None:
    recorder = RunRecorder(tmp_path / "run-records")

    recorder.record_run_abort(
        RunAbort(
            phase=RunPhase.WORKSPACE_PREPARE,
            target_task_position=1,
            reached_task_position=None,
            partial_state=RunPartialState.NOT_STARTED,
            evidence_integrity=False,
        )
    )
    recorder.record_disposition(BenchmarkRunDisposition.INFRASTRUCTURE_INVALID)

    assert recorder.position_reached(1) is False
    assert [type(envelope.payload).__name__ for envelope in recorder.envelopes] == [
        "RunAbort",
        "BenchmarkRunDisposition",
    ]


def test_failed_cleanup_cannot_seal_a_stale_completed_outcome(tmp_path: Path) -> None:
    recorder = recorder_with_resolved_policies(tmp_path / "run-records")
    position = recorder.open_position(1)
    record_task_entry_and_passing_attempt(position, 1)
    record_finalization(position, finalization())
    record_memory_cleanup(
        position,
        MemoryCleanupRecord(
            mechanism_id="none",
            coding_task_id="task-1",
            status=MemoryCleanupStatus.CLEANUP_FAILED,
            removed_contribution_ids=(),
            attribution=MemoryCleanupAttribution.MECHANISM,
            phase_evidence_id="task-1:cleanup:evidence",
            reason="cleanup timed out",
        ),
    )
    record_environment_close(position, close_evidence(1))

    with pytest.raises(PositionJournalStateError, match="Completed requires successful cleanup"):
        position.record_raw_outcome(CodingTaskResult(1, 1, Completed()))
    with pytest.raises(PositionJournalStateError, match="before MemoryCleanupRecord"):
        position.record_terminal_failure(
            "cleanup-1", MechanismFailed(MechanismFailurePhase.CLEANUP)
        )


def test_raw_outcome_and_excluded_disposition_remain_orthogonal(tmp_path: Path) -> None:
    recorder = recorder_with_resolved_policies(tmp_path / "run-records")
    position = recorder.open_position(1)
    record_successful_lifecycle_evidence(position, 1)
    position.record_raw_outcome(CodingTaskResult(1, 1, Completed()))
    position.seal()
    recorder.record_benchmark_run_outcome(CompletedBenchmarkRun())

    recorder.record_disposition(BenchmarkRunDisposition.EXPERIMENT_CONTAMINATED)

    assert [type(envelope.payload).__name__ for envelope in recorder.envelopes[-2:]] == [
        "CompletedBenchmarkRun",
        "BenchmarkRunDisposition",
    ]
    assert recorder.envelopes[-1].payload is BenchmarkRunDisposition.EXPERIMENT_CONTAMINATED


def test_completed_raw_run_can_be_infrastructure_invalid_after_post_run_audit(
    tmp_path: Path,
) -> None:
    recorder = recorder_with_resolved_policies(tmp_path / "run-records")
    position = recorder.open_position(1)
    record_successful_lifecycle_evidence(position, 1)
    position.record_raw_outcome(CodingTaskResult(1, 1, Completed()))
    position.seal()
    recorder.record_benchmark_run_outcome(CompletedBenchmarkRun())

    recorder.record_disposition(BenchmarkRunDisposition.INFRASTRUCTURE_INVALID)

    assert recorder.envelopes[-1].payload is BenchmarkRunDisposition.INFRASTRUCTURE_INVALID


def memory_observation_snapshot(
    path: Path,
    *,
    present: bool,
    state_hash: str,
) -> MemorySurfaceSnapshot:
    return MemorySurfaceSnapshot(
        surfaces=(
            MemorySurfaceObservation(
                contribution_id="seed-overlay",
                integration_point=MemoryIntegrationPoint.WORKSPACE_ASSETS,
                path=path,
                present=present,
                kind=(MemorySurfaceKind.REGULAR_FILE if present else MemorySurfaceKind.ABSENT),
                content_sha256="a" * 64 if present else None,
            ),
        ),
        memory_state_view=MemoryStateView(
            scopes=(MemoryStateScopeView("mechanism-state", state_hash),)
        ),
    )


def test_position_journal_records_ordered_append_only_memory_observations(
    tmp_path: Path,
) -> None:
    position = recorder_with_resolved_policies(tmp_path / "run-records").open_position(1)
    record_evaluation(position, evaluation(EvaluationPhase.PRE_SETUP))
    setup = empty_setup()
    record_memory_setup(position, setup)
    after_setup = memory_observation_snapshot(
        tmp_path / "workspace" / "seed.md",
        present=True,
        state_hash="1" * 64,
    )
    setup_evidence = MemoryObservationEvidence(
        task_position=1,
        observation_point=MemoryObservationPoint.AFTER_SETUP,
        snapshot=after_setup,
        compared_to=None,
        diff_from_previous=None,
    )
    position.record_memory_observation(setup_evidence)
    record_evaluation(position, evaluation(EvaluationPhase.TASK_ENTRY))
    record_finalization(position, finalization())

    after_finalization = memory_observation_snapshot(
        tmp_path / "workspace" / "seed.md",
        present=True,
        state_hash="2" * 64,
    )
    finalization_evidence = MemoryObservationEvidence(
        task_position=1,
        observation_point=MemoryObservationPoint.AFTER_FINALIZATION,
        snapshot=after_finalization,
        compared_to=MemoryObservationPoint.AFTER_SETUP,
        diff_from_previous=MemorySurfaceDiff.between(after_setup, after_finalization),
    )
    position.record_memory_observation(finalization_evidence)
    record_memory_cleanup(position, empty_cleanup(setup))

    after_cleanup = memory_observation_snapshot(
        tmp_path / "workspace" / "seed.md",
        present=False,
        state_hash="2" * 64,
    )
    cleanup_evidence = MemoryObservationEvidence(
        task_position=1,
        observation_point=MemoryObservationPoint.AFTER_CLEANUP,
        snapshot=after_cleanup,
        compared_to=MemoryObservationPoint.AFTER_FINALIZATION,
        diff_from_previous=MemorySurfaceDiff.between(after_finalization, after_cleanup),
    )
    position.record_memory_observation(cleanup_evidence)

    observations = [
        envelope
        for envelope in position._recorder.envelopes
        if isinstance(envelope.payload, MemoryObservationEvidence)
    ]
    assert [envelope.payload.observation_point for envelope in observations] == [
        MemoryObservationPoint.AFTER_SETUP,
        MemoryObservationPoint.AFTER_FINALIZATION,
        MemoryObservationPoint.AFTER_CLEANUP,
    ]
    assert observations[0].payload is setup_evidence
    assert observations[0].payload.snapshot == after_setup
    assert observations[1].payload.diff_from_previous.changed_memory_state_scope_ids == (
        "mechanism-state",
    )
    assert observations[2].payload.diff_from_previous.changed_contribution_ids == ("seed-overlay",)
    persisted = [
        json.loads(line)
        for line in (tmp_path / "run-records/records.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
        if json.loads(line)["payload_type"] == "MemoryObservationEvidence"
    ]
    assert persisted[-1]["payload"]["snapshot"]["surfaces"][0]["present"] is False
    assert persisted[-1]["payload"]["diff_from_previous"]["changed_contribution_ids"] == [
        "seed-overlay"
    ]


def test_position_journal_rejects_memory_observation_outside_its_lifecycle_point(
    tmp_path: Path,
) -> None:
    position = recorder_with_resolved_policies(tmp_path / "run-records").open_position(1)
    record_evaluation(position, evaluation(EvaluationPhase.PRE_SETUP))
    setup = empty_setup()
    snapshot = memory_observation_snapshot(
        tmp_path / "workspace" / "seed.md",
        present=True,
        state_hash="1" * 64,
    )
    after_setup = MemoryObservationEvidence(
        task_position=1,
        observation_point=MemoryObservationPoint.AFTER_SETUP,
        snapshot=snapshot,
        compared_to=None,
        diff_from_previous=None,
    )

    with pytest.raises(PositionJournalStateError, match="AppliedMemorySetupRecord"):
        position.record_memory_observation(after_setup)

    record_memory_setup(position, setup)
    record_evaluation(position, evaluation(EvaluationPhase.TASK_ENTRY))
    with pytest.raises(PositionJournalStateError, match="before TaskEntryEvaluation"):
        position.record_memory_observation(after_setup)


def test_position_journal_rejects_skipped_or_mismatched_observer_diff(
    tmp_path: Path,
) -> None:
    position = recorder_with_resolved_policies(tmp_path / "run-records").open_position(1)
    record_evaluation(position, evaluation(EvaluationPhase.PRE_SETUP))
    setup = empty_setup()
    record_memory_setup(position, setup)
    after_setup = memory_observation_snapshot(
        tmp_path / "workspace" / "seed.md",
        present=True,
        state_hash="1" * 64,
    )
    position.record_memory_observation(
        MemoryObservationEvidence(
            task_position=1,
            observation_point=MemoryObservationPoint.AFTER_SETUP,
            snapshot=after_setup,
            compared_to=None,
            diff_from_previous=None,
        )
    )
    record_evaluation(position, evaluation(EvaluationPhase.TASK_ENTRY))
    after_finalization = memory_observation_snapshot(
        tmp_path / "workspace" / "seed.md",
        present=True,
        state_hash="2" * 64,
    )
    finalization_evidence = MemoryObservationEvidence(
        task_position=1,
        observation_point=MemoryObservationPoint.AFTER_FINALIZATION,
        snapshot=after_finalization,
        compared_to=MemoryObservationPoint.AFTER_SETUP,
        diff_from_previous=MemorySurfaceDiff.between(after_setup, after_finalization),
    )

    with pytest.raises(PositionJournalStateError, match="FinalizationEvidence"):
        position.record_memory_observation(finalization_evidence)

    record_finalization(position, finalization())
    other_before = memory_observation_snapshot(
        tmp_path / "workspace" / "seed.md",
        present=True,
        state_hash="3" * 64,
    )
    mismatched = MemoryObservationEvidence(
        task_position=1,
        observation_point=MemoryObservationPoint.AFTER_FINALIZATION,
        snapshot=after_finalization,
        compared_to=MemoryObservationPoint.AFTER_SETUP,
        diff_from_previous=MemorySurfaceDiff.between(other_before, after_finalization),
    )
    with pytest.raises(PositionJournalStateError, match="previous snapshot"):
        position.record_memory_observation(mismatched)

    position.record_memory_observation(finalization_evidence)
    cleanup_snapshot = memory_observation_snapshot(
        tmp_path / "workspace" / "seed.md",
        present=False,
        state_hash="2" * 64,
    )
    cleanup_evidence = MemoryObservationEvidence(
        task_position=1,
        observation_point=MemoryObservationPoint.AFTER_CLEANUP,
        snapshot=cleanup_snapshot,
        compared_to=MemoryObservationPoint.AFTER_FINALIZATION,
        diff_from_previous=MemorySurfaceDiff.between(after_finalization, cleanup_snapshot),
    )
    with pytest.raises(PositionJournalStateError, match="MemoryCleanupRecord"):
        position.record_memory_observation(cleanup_evidence)

    record_memory_cleanup(position, empty_cleanup(setup))
    position.record_memory_observation(cleanup_evidence)
    with pytest.raises(PositionJournalStateError, match="already recorded"):
        position.record_memory_observation(cleanup_evidence)


def test_memory_observation_records_are_isolated_between_runs(tmp_path: Path) -> None:
    observed_path = tmp_path / "workspace" / "seed.md"
    recorders: list[RunRecorder] = []
    for run_name, state_hash in (("run-one", "1" * 64), ("run-two", "2" * 64)):
        recorder = recorder_with_resolved_policies(tmp_path / run_name)
        position = recorder.open_position(1)
        record_evaluation(position, evaluation(EvaluationPhase.PRE_SETUP))
        record_memory_setup(position, empty_setup())
        position.record_memory_observation(
            MemoryObservationEvidence(
                task_position=1,
                observation_point=MemoryObservationPoint.AFTER_SETUP,
                snapshot=memory_observation_snapshot(
                    observed_path,
                    present=True,
                    state_hash=state_hash,
                ),
                compared_to=None,
                diff_from_previous=None,
            )
        )
        recorders.append(recorder)

    first_observation = recorders[0].envelopes[-1].payload
    second_observation = recorders[1].envelopes[-1].payload
    assert isinstance(first_observation, MemoryObservationEvidence)
    assert isinstance(second_observation, MemoryObservationEvidence)
    assert first_observation.snapshot.memory_state_view.scopes[0].content_sha256 == "1" * 64
    assert second_observation.snapshot.memory_state_view.scopes[0].content_sha256 == "2" * 64
    assert (tmp_path / "run-one/records.jsonl").read_text(encoding="utf-8").count(
        "MemoryObservationEvidence"
    ) == 1
    assert (tmp_path / "run-two/records.jsonl").read_text(encoding="utf-8").count(
        "MemoryObservationEvidence"
    ) == 1


def test_scenario_regression_ledger_is_one_append_only_run_record(tmp_path: Path) -> None:
    recorder = recorder_with_resolved_policies(tmp_path / "run-records")
    position = recorder.open_position(1)
    record_successful_lifecycle_evidence(position, 1)
    position.record_raw_outcome(CodingTaskResult(1, 1, Completed()))
    episode = RegressionEpisode(
        episode_id="episode:task-1:guard-1:new_attempt:task-1:attempt-1",
        opening_regression_id="task-1:guard-1:new_attempt:task-1:attempt-1",
        guard_id="guard-1",
        visibility=GuardVisibility.VISIBLE,
        opened_in_task_position=1,
        opened_in_snapshot_id="task-1:attempt-1",
        opened_at_attempt=1,
    )
    ledger = ScenarioRegressionLedger(
        episodes=(episode,),
        recoveries=(),
        closures=(),
        open_episode_ids=frozenset({episode.episode_id}),
        recovery_unknown_episode_ids=frozenset({episode.episode_id}),
        coverage_incomplete_guards=(RegressionCoverageGap("guard-1", GuardVisibility.VISIBLE),),
    )

    with pytest.raises(RunRecorderError, match="every reached position to be sealed"):
        recorder.record_scenario_regression_ledger(ledger)

    position.seal()
    recorder.record_scenario_regression_ledger(ledger)

    assert recorder.envelopes[-1].task_position is None
    assert recorder.envelopes[-1].payload is ledger
    persisted = json.loads(
        (tmp_path / "run-records/records.jsonl").read_text(encoding="utf-8").splitlines()[-1]
    )
    assert persisted["payload_type"] == "ScenarioRegressionLedger"
    assert persisted["payload"]["open_episode_ids"] == [episode.episode_id]
    assert persisted["payload"]["recovery_unknown_episode_ids"] == [episode.episode_id]
    assert persisted["payload"]["coverage_incomplete_guards"] == [
        {"guard_id": "guard-1", "visibility": "visible"}
    ]

    with pytest.raises(RunRecorderError, match="already recorded"):
        recorder.record_scenario_regression_ledger(ledger)
    with pytest.raises(PositionJournalStateError, match="prevents reaching another position"):
        recorder.open_position(2)
