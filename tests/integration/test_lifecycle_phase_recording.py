from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from agent_memory_lab.models.agent import (
    AgentPhaseResult,
    AgentPhaseTerminationReason,
    CodingTaskSessionSummary,
)
from agent_memory_lab.models.benchmark import GuardVisibility
from agent_memory_lab.models.evaluation import (
    EvaluationAttribution,
    EvaluationExecutionResult,
    EvaluationPhase,
    EvaluationSnapshot,
    PrivateEvaluationResult,
    PrivateTestDetail,
    TaskCorrectnessVerdict,
)
from agent_memory_lab.models.evaluation import TestExecutionState as ObservationExecutionState
from agent_memory_lab.models.evaluation import TestObservation as Observation
from agent_memory_lab.models.evaluation import TestOutcome as ObservationOutcome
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
    Exhausted,
    FailedAt,
    IncidentActor,
    IncidentKind,
    MechanismFailed,
    MechanismFailurePhase,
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
    EnvironmentResourceDisposition,
    PolicyResolutionRecord,
)
from agent_memory_lab.run_records.recorder import PositionJournalStateError, RunRecorder

POLICY_ID = "run-1:policy-resolution"


def resolved_policies() -> ResolvedPolicies:
    attempts = AttemptPolicy(max_attempts_per_coding_task=2, agent_phase_timeout_seconds=5)
    deadlines = PhaseDeadlinePolicy(2, 2, 2, 6, 1, 2, 2, 2)
    return ResolvedPolicies(
        attempt_policy=attempts,
        phase_deadline_policy=deadlines,
        feedback_policy=FeedbackPolicy.SANITIZED_FAILURE_FEEDBACK,
        suite_attempt_policy=attempts,
        suite_phase_deadline_policy=deadlines,
        source=PolicySource.SUITE_CANONICAL,
        canonical=True,
        comparative=True,
    )


def open_position(root: Path):
    recorder = RunRecorder(root)
    recorder.record_policy_resolution(PolicyResolutionRecord(POLICY_ID, resolved_policies()))
    return recorder.open_position(1)


def lifecycle_evidence(
    evidence_id: str,
    policy_field: DeadlinePolicyField,
    *,
    phase_instance_id: str | None = None,
    started: float = 0.0,
    ended: float = 1.0,
    termination_reason: LifecycleTerminationReason = LifecycleTerminationReason.COMPLETED,
    attribution: IncidentActor | None = None,
    parent_phase_instance_id: str | None = None,
    parent_deadline_monotonic: float | None = None,
) -> LifecyclePhaseEvidence:
    timeout = policy_field.resolve(resolved_policies())
    deadline = started + timeout
    if parent_deadline_monotonic is not None:
        deadline = min(deadline, parent_deadline_monotonic)
    return LifecyclePhaseEvidence(
        evidence_id=evidence_id,
        phase_instance_id=phase_instance_id or evidence_id.removesuffix(":evidence"),
        task_position=1,
        policy_resolution_id=POLICY_ID,
        policy_source=PolicySource.SUITE_CANONICAL,
        policy_field=policy_field,
        resolved_timeout_seconds=timeout,
        started_monotonic=started,
        deadline_monotonic=deadline,
        ended_monotonic=ended,
        actual_duration_seconds=ended - started,
        termination_reason=termination_reason,
        attribution=attribution,
        parent_phase_instance_id=parent_phase_instance_id,
        parent_deadline_monotonic=parent_deadline_monotonic,
    )


def evaluation_result(
    snapshot_id: str,
    phase: EvaluationPhase,
    *,
    phase_evidence_id: str,
    invocation_evidence_ids: tuple[str, ...],
    outcomes: tuple[ObservationOutcome, ...] = (
        ObservationOutcome.PASS,
        ObservationOutcome.PASS,
    ),
    started_invocation_count: int = 2,
    infrastructure_failure_reason: str | None = None,
    attempt_number: int | None = None,
    passed: bool = True,
) -> EvaluationExecutionResult:
    observations = tuple(
        Observation(
            invocation_id=f"invocation-{index}",
            test_id=f"guard-{index}",
            visibility=(GuardVisibility.VISIBLE if index == 1 else GuardVisibility.HIDDEN),
            outcome=outcome,
            execution_state=(
                ObservationExecutionState.NOT_RUN
                if outcome is ObservationOutcome.NOT_RUN
                else ObservationExecutionState.COMPLETED
            ),
            attribution=(
                EvaluationAttribution.INFRASTRUCTURE
                if outcome is ObservationOutcome.NOT_RUN
                else EvaluationAttribution.CANDIDATE
            ),
        )
        for index, outcome in enumerate(outcomes, start=1)
    )
    return EvaluationExecutionResult(
        private_result=PrivateEvaluationResult(
            snapshot=EvaluationSnapshot(
                snapshot_id,
                phase,
                1,
                attempt_number,
                observations,
            ),
            correctness=(
                TaskCorrectnessVerdict.INFRASTRUCTURE_FAILURE
                if infrastructure_failure_reason is not None
                else (TaskCorrectnessVerdict.PASS if passed else TaskCorrectnessVerdict.FAIL)
            ),
            details=tuple(
                PrivateTestDetail(f"invocation-{index}", "", "")
                for index in range(1, started_invocation_count + 1)
            ),
        ),
        guard_assets_verified=True,
        evaluator_containers_removed=True,
        phase_evidence_id=phase_evidence_id,
        invocation_evidence_ids=invocation_evidence_ids,
        infrastructure_failure_reason=infrastructure_failure_reason,
    )


def record_evaluation_evidence(position, result: EvaluationExecutionResult) -> None:
    parent = lifecycle_evidence(
        result.phase_evidence_id,
        DeadlinePolicyField.EVALUATION_PHASE,
        phase_instance_id=f"{result.snapshot.snapshot_id}:evaluation",
        ended=3.0,
        termination_reason=(
            LifecycleTerminationReason.ERROR
            if result.infrastructure_failure_reason is not None
            else LifecycleTerminationReason.COMPLETED
        ),
        attribution=(
            IncidentActor.INFRASTRUCTURE
            if result.infrastructure_failure_reason is not None
            else None
        ),
    )
    for index, evidence_id in enumerate(result.invocation_evidence_ids, start=1):
        position.record_lifecycle_phase(
            lifecycle_evidence(
                evidence_id,
                DeadlinePolicyField.EVALUATION_INVOCATION,
                phase_instance_id=f"{result.snapshot.snapshot_id}:invocation-{index}",
                started=float(index) / 10,
                ended=float(index) / 10 + 0.1,
                parent_phase_instance_id=parent.phase_instance_id,
                parent_deadline_monotonic=parent.deadline_monotonic,
            )
        )
    position.record_lifecycle_phase(parent)


def record_empty_evaluation(position, snapshot_id: str, phase: EvaluationPhase) -> None:
    result = evaluation_result(
        snapshot_id,
        phase,
        phase_evidence_id=f"{snapshot_id}:phase:evidence",
        invocation_evidence_ids=(),
        outcomes=(),
        started_invocation_count=0,
    )
    record_evaluation_evidence(position, result)
    position.record_evaluation(result)


def record_setup(position) -> AppliedMemorySetupRecord:
    evidence = lifecycle_evidence(
        "task-1:setup:evidence",
        DeadlinePolicyField.MEMORY_SETUP,
    )
    position.record_lifecycle_phase(evidence)
    setup = AppliedMemorySetupRecord(
        mechanism_id="none",
        coding_task_id="task-1",
        entries=(),
        setup_status=MemorySetupStatus.COMPLETE,
        phase_evidence_id=evidence.evidence_id,
    )
    position.record_memory_setup(setup)
    return setup


def record_finalization(position) -> None:
    evidence = lifecycle_evidence(
        "task-1:finalization:evidence",
        DeadlinePolicyField.FINALIZATION,
    )
    position.record_lifecycle_phase(evidence)
    position.record_finalization(
        FinalizationEvidence(
            task_position=1,
            session_summary=CodingTaskSessionSummary("session-1", "task-1", True, 0),
            finalize_call_count=1,
            candidate_code_read_only=True,
            network_disabled=True,
            model_gateway_available=False,
            phase_evidence_id=evidence.evidence_id,
        )
    )


def record_cleanup_and_close(position, setup: AppliedMemorySetupRecord | None = None) -> None:
    cleanup_evidence = lifecycle_evidence(
        "task-1:cleanup:evidence",
        DeadlinePolicyField.MEMORY_CLEANUP,
    )
    position.record_lifecycle_phase(cleanup_evidence)
    cleanup = (
        MemoryCleanupRecord.for_empty_setup(
            setup,
            phase_evidence_id=cleanup_evidence.evidence_id,
        )
        if setup is not None
        else MemoryCleanupRecord(
            "none",
            "task-1",
            MemoryCleanupStatus.CLEANED,
            (),
            MemoryCleanupAttribution.HARNESS,
            cleanup_evidence.evidence_id,
        )
    )
    position.record_memory_cleanup(cleanup)
    close_evidence = lifecycle_evidence(
        "task-1:close:evidence",
        DeadlinePolicyField.ENVIRONMENT_CLOSE,
    )
    position.record_lifecycle_phase(close_evidence)
    position.record_environment_close(
        EnvironmentCloseEvidence(1, True, True, True, close_evidence.evidence_id)
    )


def attempt_record(
    position, attempt_number: int, *, segment_id: str | None = None
) -> AttemptRecord:
    attempt_id = f"attempt-{attempt_number}"
    snapshot_id = f"attempt-{attempt_number}:snapshot"
    evaluation = evaluation_result(
        snapshot_id,
        EvaluationPhase.ATTEMPT,
        phase_evidence_id=f"{snapshot_id}:phase:evidence",
        invocation_evidence_ids=(),
        outcomes=(),
        started_invocation_count=0,
        attempt_number=attempt_number,
        passed=False,
    )
    record_evaluation_evidence(position, evaluation)
    start = float(attempt_number * 10)
    return AttemptRecord(
        task_position=1,
        attempt_number=attempt_number,
        attempt_id=attempt_id,
        policy_resolution_id=POLICY_ID,
        input_feedback_source_attempt_id=(
            None if attempt_number == 1 else f"attempt-{attempt_number - 1}"
        ),
        phase_evidence=AgentPhaseEvidence(
            attempt_id=attempt_id,
            grant_id=f"grant-{attempt_number}",
            evidence_segment_id=segment_id or f"segment-{attempt_number}",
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
            "session-1",
            attempt_id,
            AgentPhaseTerminationReason.COMPLETED,
        ),
        evaluation=evaluation,
        published_feedback=(
            PublicFeedback(attempt_id, 1, False, 0) if attempt_number < 2 else None
        ),
    )


def test_evaluation_requires_recorded_parent_and_invocation_evidence(tmp_path: Path) -> None:
    position = open_position(tmp_path / "records")
    result = evaluation_result(
        "snapshot-1",
        EvaluationPhase.PRE_SETUP,
        phase_evidence_id="snapshot-1:phase:evidence",
        invocation_evidence_ids=("snapshot-1:invocation-1:evidence",),
        outcomes=(ObservationOutcome.PASS,),
        started_invocation_count=1,
    )

    with pytest.raises(PositionJournalStateError, match="not recorded"):
        position.record_evaluation(result)


def test_evaluation_consumes_ordered_child_and_parent_evidence_once(tmp_path: Path) -> None:
    position = open_position(tmp_path / "records")
    result = evaluation_result(
        "snapshot-1",
        EvaluationPhase.PRE_SETUP,
        phase_evidence_id="snapshot-1:phase:evidence",
        invocation_evidence_ids=(
            "snapshot-1:invocation-1:evidence",
            "snapshot-1:invocation-2:evidence",
        ),
    )
    record_evaluation_evidence(position, result)

    position.record_evaluation(result)

    setup = AppliedMemorySetupRecord(
        mechanism_id="none",
        coding_task_id="task-1",
        entries=(),
        setup_status=MemorySetupStatus.COMPLETE,
        phase_evidence_id=result.phase_evidence_id,
    )
    with pytest.raises(PositionJournalStateError, match="already consumed"):
        position.record_memory_setup(setup)


def test_evaluation_rejects_wrong_child_parent_and_non_prefix_evidence(tmp_path: Path) -> None:
    position = open_position(tmp_path / "records")
    result = evaluation_result(
        "snapshot-1",
        EvaluationPhase.PRE_SETUP,
        phase_evidence_id="snapshot-1:phase:evidence",
        invocation_evidence_ids=("snapshot-1:invocation-1:evidence",),
        outcomes=(ObservationOutcome.NOT_RUN, ObservationOutcome.NOT_RUN),
        started_invocation_count=1,
        infrastructure_failure_reason="runner failed",
    )
    parent = lifecycle_evidence(
        result.phase_evidence_id,
        DeadlinePolicyField.EVALUATION_PHASE,
        phase_instance_id="snapshot-1:evaluation",
        ended=3.0,
        termination_reason=LifecycleTerminationReason.ERROR,
        attribution=IncidentActor.INFRASTRUCTURE,
    )
    child = lifecycle_evidence(
        result.invocation_evidence_ids[0],
        DeadlinePolicyField.EVALUATION_INVOCATION,
        phase_instance_id="snapshot-1:invocation-1",
        started=0.1,
        ended=0.2,
        termination_reason=LifecycleTerminationReason.ERROR,
        attribution=IncidentActor.INFRASTRUCTURE,
        parent_phase_instance_id="different-parent",
        parent_deadline_monotonic=parent.deadline_monotonic,
    )
    position.record_lifecycle_phase(child)
    position.record_lifecycle_phase(parent)

    with pytest.raises(PositionJournalStateError, match="parent phase"):
        position.record_evaluation(result)


def test_each_domain_record_requires_the_exact_phase_field(tmp_path: Path) -> None:
    position = open_position(tmp_path / "records")
    pre_setup = evaluation_result(
        "pre-setup",
        EvaluationPhase.PRE_SETUP,
        phase_evidence_id="pre-setup:phase:evidence",
        invocation_evidence_ids=(),
        outcomes=(),
        started_invocation_count=0,
    )
    record_evaluation_evidence(position, pre_setup)
    position.record_evaluation(pre_setup)
    wrong = lifecycle_evidence("wrong:evidence", DeadlinePolicyField.FINALIZATION)
    position.record_lifecycle_phase(wrong)
    setup = AppliedMemorySetupRecord(
        mechanism_id="none",
        coding_task_id="task-1",
        entries=(),
        setup_status=MemorySetupStatus.COMPLETE,
        phase_evidence_id=wrong.evidence_id,
    )

    with pytest.raises(PositionJournalStateError, match="memory_setup_timeout_seconds"):
        position.record_memory_setup(setup)


def test_domain_status_must_match_lifecycle_termination(tmp_path: Path) -> None:
    position = open_position(tmp_path / "setup")
    record_empty_evaluation(position, "pre-setup", EvaluationPhase.PRE_SETUP)
    setup_phase = lifecycle_evidence(
        "task-1:setup:evidence",
        DeadlinePolicyField.MEMORY_SETUP,
    )
    position.record_lifecycle_phase(setup_phase)
    with pytest.raises(PositionJournalStateError, match="status.*termination"):
        position.record_memory_setup(
            AppliedMemorySetupRecord(
                "none",
                "task-1",
                (),
                MemorySetupStatus.PARTIAL_TIMEOUT,
                setup_phase.evidence_id,
            )
        )

    position = open_position(tmp_path / "finalization")
    record_empty_evaluation(position, "pre-setup", EvaluationPhase.PRE_SETUP)
    record_setup(position)
    record_empty_evaluation(position, "task-entry", EvaluationPhase.TASK_ENTRY)
    failed_finalization = lifecycle_evidence(
        "task-1:finalization:evidence",
        DeadlinePolicyField.FINALIZATION,
        termination_reason=LifecycleTerminationReason.ERROR,
        attribution=IncidentActor.INFRASTRUCTURE,
    )
    position.record_lifecycle_phase(failed_finalization)
    with pytest.raises(PositionJournalStateError, match="completed lifecycle evidence"):
        position.record_finalization(
            FinalizationEvidence(
                1,
                CodingTaskSessionSummary("session-1", "task-1", True, 0),
                1,
                True,
                True,
                False,
                failed_finalization.evidence_id,
            )
        )


def test_failed_cleanup_and_close_cannot_consume_completed_phase_evidence(
    tmp_path: Path,
) -> None:
    position = open_position(tmp_path / "records")
    record_empty_evaluation(position, "pre-setup", EvaluationPhase.PRE_SETUP)
    setup = record_setup(position)
    record_empty_evaluation(position, "task-entry", EvaluationPhase.TASK_ENTRY)
    record_finalization(position)
    cleanup_phase = lifecycle_evidence(
        "task-1:cleanup:evidence",
        DeadlinePolicyField.MEMORY_CLEANUP,
    )
    position.record_lifecycle_phase(cleanup_phase)
    with pytest.raises(PositionJournalStateError, match="failed lifecycle evidence"):
        position.record_memory_cleanup(
            MemoryCleanupRecord(
                "none",
                setup.coding_task_id,
                MemoryCleanupStatus.CLEANUP_FAILED,
                (),
                MemoryCleanupAttribution.MECHANISM,
                cleanup_phase.evidence_id,
                "cleanup failed",
            )
        )

    successful_cleanup_phase = replace(
        cleanup_phase,
        evidence_id="task-1:successful-cleanup:evidence",
        phase_instance_id="task-1:successful-cleanup",
    )
    position.record_lifecycle_phase(successful_cleanup_phase)
    position.record_memory_cleanup(
        MemoryCleanupRecord.for_empty_setup(
            setup,
            phase_evidence_id=successful_cleanup_phase.evidence_id,
        )
    )
    close_phase = lifecycle_evidence(
        "task-1:close:evidence",
        DeadlinePolicyField.ENVIRONMENT_CLOSE,
    )
    position.record_lifecycle_phase(close_phase)
    with pytest.raises(PositionJournalStateError, match="failed lifecycle evidence"):
        position.record_environment_close(
            EnvironmentCloseEvidence(
                1,
                False,
                False,
                False,
                close_phase.evidence_id,
                EnvironmentResourceDisposition.DESTRUCTION_UNPROVEN,
            )
        )


def test_domain_models_require_nonempty_evidence_foreign_keys() -> None:
    with pytest.raises(ValueError, match="phase_evidence_id"):
        EnvironmentCloseEvidence(1, True, True, True, "")
    with pytest.raises(ValueError, match="phase_evidence_id"):
        FinalizationEvidence(
            task_position=1,
            session_summary=CodingTaskSessionSummary("session-1", "task-1", True, 0),
            finalize_call_count=1,
            candidate_code_read_only=True,
            network_disabled=True,
            model_gateway_available=False,
            phase_evidence_id="",
        )


def test_successful_domain_records_consume_evidence_before_each_record(tmp_path: Path) -> None:
    position = open_position(tmp_path / "records")
    record_empty_evaluation(position, "pre-setup", EvaluationPhase.PRE_SETUP)
    setup = record_setup(position)
    record_empty_evaluation(position, "task-entry", EvaluationPhase.TASK_ENTRY)
    record_finalization(position)
    record_cleanup_and_close(position, setup)

    payload_types = [type(envelope.payload).__name__ for envelope in position._recorder.envelopes]
    assert payload_types == [
        "PolicyResolutionRecord",
        "PositionReached",
        "LifecyclePhaseEvidence",
        "EvaluationExecutionResult",
        "LifecyclePhaseEvidence",
        "AppliedMemorySetupRecord",
        "LifecyclePhaseEvidence",
        "EvaluationExecutionResult",
        "LifecyclePhaseEvidence",
        "FinalizationEvidence",
        "LifecyclePhaseEvidence",
        "MemoryCleanupRecord",
        "LifecyclePhaseEvidence",
        "EnvironmentCloseEvidence",
    ]


def test_duplicate_attempt_and_agent_evidence_segment_ids_are_rejected(tmp_path: Path) -> None:
    position = open_position(tmp_path / "records")
    record_empty_evaluation(position, "pre-setup", EvaluationPhase.PRE_SETUP)
    record_setup(position)
    record_empty_evaluation(position, "task-entry", EvaluationPhase.TASK_ENTRY)
    first = attempt_record(position, 1, segment_id="shared-segment")
    position.record_attempt(first)

    second = attempt_record(position, 2)
    duplicate_attempt = replace(
        second,
        attempt_id=first.attempt_id,
        phase_evidence=replace(second.phase_evidence, attempt_id=first.attempt_id),
        agent_result=replace(second.agent_result, attempt_id=first.attempt_id),
    )
    with pytest.raises(PositionJournalStateError, match="Attempt id"):
        position.record_attempt(duplicate_attempt)

    duplicate_segment = replace(
        second,
        phase_evidence=replace(
            second.phase_evidence,
            evidence_segment_id="shared-segment",
        ),
    )
    with pytest.raises(PositionJournalStateError, match="segment id"):
        position.record_attempt(duplicate_segment)


def test_duplicate_snapshot_id_is_rejected_across_evaluation_records(tmp_path: Path) -> None:
    position = open_position(tmp_path / "records")
    record_empty_evaluation(position, "shared-snapshot", EvaluationPhase.PRE_SETUP)
    record_setup(position)
    task_entry = evaluation_result(
        "shared-snapshot",
        EvaluationPhase.TASK_ENTRY,
        phase_evidence_id="task-entry:phase:evidence",
        invocation_evidence_ids=(),
        outcomes=(),
        started_invocation_count=0,
    )
    position.record_lifecycle_phase(
        lifecycle_evidence(
            task_entry.phase_evidence_id,
            DeadlinePolicyField.EVALUATION_PHASE,
            phase_instance_id="task-entry:evaluation",
            ended=3.0,
        )
    )

    with pytest.raises(PositionJournalStateError, match="Snapshot id"):
        position.record_evaluation(task_entry)


def test_exhausted_requires_exactly_the_resolved_nonpassing_attempts(tmp_path: Path) -> None:
    position = open_position(tmp_path / "records")
    record_empty_evaluation(position, "pre-setup", EvaluationPhase.PRE_SETUP)
    record_setup(position)
    record_empty_evaluation(position, "task-entry", EvaluationPhase.TASK_ENTRY)
    first = attempt_record(position, 1)
    position.record_attempt(first)

    with pytest.raises(PositionJournalStateError, match="exactly"):
        position.record_terminal_failure("exhausted-early", Exhausted(2))

    second = attempt_record(position, 2)
    position.record_attempt(second)
    event = position.record_terminal_failure("exhausted", Exhausted(2))

    assert event.failure == Exhausted(2)


def test_open_position_rejects_work_after_raw_outcome_or_run_abort(tmp_path: Path) -> None:
    recorder = RunRecorder(tmp_path / "raw-outcome")
    recorder.record_policy_resolution(PolicyResolutionRecord(POLICY_ID, resolved_policies()))
    position = recorder.open_position(1)
    failure = position.record_terminal_failure(
        "mechanism-failed",
        MechanismFailed(MechanismFailurePhase.RUNTIME),
    )
    record_cleanup_and_close(position)
    result = CodingTaskResult(
        1,
        None,
        failure.failure,
        primary_failure_event_id=failure.event_id,
    )
    position.record_raw_outcome(result)
    position.seal()
    recorder.record_benchmark_run_outcome(FailedAt(1, failure.failure))

    with pytest.raises(PositionJournalStateError, match="terminal"):
        recorder.open_position(2)

    aborted = RunRecorder(tmp_path / "run-abort")
    aborted.record_policy_resolution(PolicyResolutionRecord(POLICY_ID, resolved_policies()))
    aborted.record_run_abort(
        RunAbort(
            phase=RunPhase.WORKSPACE_PREPARE,
            target_task_position=1,
            reached_task_position=None,
            partial_state=RunPartialState.NOT_STARTED,
            evidence_integrity=False,
        )
    )
    aborted.record_disposition(BenchmarkRunDisposition.INFRASTRUCTURE_INVALID)

    with pytest.raises(PositionJournalStateError, match="terminal"):
        aborted.open_position(1)


def test_failed_between_positions_requires_a_completed_prior_position(tmp_path: Path) -> None:
    recorder = RunRecorder(tmp_path / "failed-between")
    recorder.record_policy_resolution(PolicyResolutionRecord(POLICY_ID, resolved_policies()))
    position = recorder.open_position(1)
    failure = position.record_terminal_failure(
        "mechanism-failed",
        MechanismFailed(MechanismFailurePhase.RUNTIME),
    )
    record_cleanup_and_close(position)
    position.record_raw_outcome(
        CodingTaskResult(
            1,
            None,
            failure.failure,
            primary_failure_event_id=failure.event_id,
        )
    )
    position.seal()
    with pytest.raises(PositionJournalStateError, match="completed prior position"):
        recorder.record_failed_between_positions(
            after_task_position=1,
            before_task_position=2,
            incident=BenchmarkRunIncident(
                incident_id="boundary-divergence",
                kind=IncidentKind.PROTOCOL,
                reason="stale contribution",
                actor=IncidentActor.MECHANISM,
                earliest_affected_task_position=1,
                evidence_integrity=True,
            ),
        )

    with pytest.raises(PositionJournalStateError, match="completed previous position"):
        recorder.record_run_abort(
            RunAbort(
                phase=RunPhase.WORKSPACE_PREPARE,
                target_task_position=2,
                reached_task_position=None,
                partial_state=RunPartialState.NOT_STARTED,
                evidence_integrity=False,
            )
        )

    assert recorder.position_reached(2) is False


def test_failed_standalone_lifecycle_evidence_remains_append_only(tmp_path: Path) -> None:
    position = open_position(tmp_path / "records")
    failed = lifecycle_evidence(
        "task-1:failed-finalization:evidence",
        DeadlinePolicyField.FINALIZATION,
        ended=2.0,
        termination_reason=LifecycleTerminationReason.DEADLINE,
        attribution=IncidentActor.MECHANISM,
    )

    position.record_lifecycle_phase(failed)
    position.record_terminal_failure(
        "finalization-failed",
        MechanismFailed(MechanismFailurePhase.FINALIZATION),
    )

    assert position._recorder.envelopes[-2].payload is failed
    with pytest.raises(ValueError, match="phase_evidence_id"):
        MemoryCleanupRecord(
            "none",
            "task-1",
            MemoryCleanupStatus.CLEANED,
            (),
            MemoryCleanupAttribution.HARNESS,
            phase_evidence_id="",
        )
