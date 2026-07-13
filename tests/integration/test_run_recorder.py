from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from agent_memory_lab.models.agent import (
    AgentPhaseResult,
    AgentPhaseTerminationReason,
    CodingTaskSessionSummary,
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
    MemorySetupStatus,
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
from agent_memory_lab.models.run_records import (
    AttemptRecord,
    EnvironmentCloseEvidence,
    PartialAttemptRecord,
    PolicyResolutionRecord,
)
from agent_memory_lab.run_records.recorder import (
    CodingTaskPositionJournal,
    PositionJournalSealedError,
    PositionJournalStateError,
    RunRecorder,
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


def test_attempt_must_reference_the_run_policy_resolution(tmp_path: Path) -> None:
    position = prepared_position(tmp_path)

    with pytest.raises(PositionJournalStateError, match="policy resolution"):
        record_attempt(position, attempt_record(policy_resolution_id="another-policy"))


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
