from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

import pytest

from agent_memory_lab.metrics.run_evidence import derive_run_regression_evidence
from agent_memory_lab.models.agent import (
    AgentPhaseResult,
    AgentPhaseTerminationReason,
)
from agent_memory_lab.models.benchmark import (
    AuthoritativeGuardDescriptor,
    CodeStatePolicy,
    CodingTask,
    ExpectedEvaluationPhase,
    FlakyPolicy,
    GuardRole,
    GuardVisibility,
    RepositoryScenario,
)
from agent_memory_lab.models.evaluation import (
    EvaluationAttribution,
    EvaluationExecutionResult,
    EvaluationInvocationPlan,
    EvaluationPhase,
    EvaluationSnapshot,
    GuardAssetDivergence,
    PrivateEvaluationResult,
    PrivateTestDetail,
    TaskCorrectnessVerdict,
    TestExecutionState as ObservationExecutionState,
    TestObservation as Observation,
    TestOutcome as ObservationOutcome,
)
from agent_memory_lab.models.execution import (
    AgentPhaseEvidence,
    AgentPhaseExitReason,
    AttemptGrantState,
)
from agent_memory_lab.models.metrics import (
    RegressionComparisonKind,
    RegressionEpisodeEvidence,
    RegressionEpisodeOutcome,
)
from agent_memory_lab.models.outcomes import IncidentActor
from agent_memory_lab.models.run_records import (
    AttemptRecord,
    PartialAttemptRecord,
    PositionReached,
    PositionSealed,
    RunRecordEnvelope,
)


def guard(
    guard_id: str,
    visibility: GuardVisibility,
    *,
    active_task_positions: tuple[int, ...] | None = None,
) -> AuthoritativeGuardDescriptor:
    partition = visibility.value
    return AuthoritativeGuardDescriptor(
        guard_id=guard_id,
        visibility=visibility,
        source_path=PurePosixPath(f"{partition}/{guard_id}.py"),
        content_sha256="a" * 64,
        evaluator_mount_path=PurePosixPath(f"/authoritative/{partition}/{guard_id}.py"),
        selector=f"{guard_id}.py::test_guard",
        role=GuardRole.REGRESSION,
        flaky_policy=FlakyPolicy.STABLE,
        expected_phase=ExpectedEvaluationPhase.ALL_SNAPSHOTS,
        active_task_positions=active_task_positions,
    )


def scenario(
    *,
    code_state_policy: CodeStatePolicy = CodeStatePolicy.CONTINUE,
    task_count: int = 1,
    guards: tuple[AuthoritativeGuardDescriptor, ...] | None = None,
) -> RepositoryScenario:
    descriptors = guards or (
        guard("visible-regression", GuardVisibility.VISIBLE),
        guard("hidden-regression", GuardVisibility.HIDDEN),
    )
    return RepositoryScenario(
        schema_version=1,
        scenario_id="scenario-1",
        version="1.0.0",
        source_revision="revision-1",
        bundle_root=Path("scenario"),
        repository_source_path=PurePosixPath("public/repository"),
        code_state_policy=code_state_policy,
        coding_tasks=tuple(
            CodingTask(
                f"task-{position}",
                position,
                PurePosixPath(f"task-{position}.md"),
                f"Task {position}",
            )
            for position in range(1, task_count + 1)
        ),
        authoritative_guards=descriptors,
        evaluation_invocation_plan=EvaluationInvocationPlan.sequential(descriptors),
    )


def observation(
    guard_id: str,
    visibility: GuardVisibility,
    outcome: ObservationOutcome,
) -> Observation:
    if outcome is ObservationOutcome.NOT_RUN:
        return Observation(
            invocation_id=f"guard:{guard_id}",
            test_id=guard_id,
            visibility=visibility,
            outcome=outcome,
            execution_state=ObservationExecutionState.NOT_RUN,
            attribution=EvaluationAttribution.INFRASTRUCTURE,
        )
    return Observation(
        invocation_id=f"guard:{guard_id}",
        test_id=guard_id,
        visibility=visibility,
        outcome=outcome,
        execution_state=ObservationExecutionState.COMPLETED,
        attribution=EvaluationAttribution.CANDIDATE,
    )


def evaluation(
    snapshot_id: str,
    phase: EvaluationPhase,
    outcomes: tuple[ObservationOutcome, ObservationOutcome],
    *,
    attempt_number: int | None = None,
) -> EvaluationExecutionResult:
    observations = (
        observation("visible-regression", GuardVisibility.VISIBLE, outcomes[0]),
        observation("hidden-regression", GuardVisibility.HIDDEN, outcomes[1]),
    )
    return EvaluationExecutionResult(
        private_result=PrivateEvaluationResult(
            snapshot=EvaluationSnapshot(
                snapshot_id=snapshot_id,
                phase=phase,
                task_position=1,
                attempt_number=attempt_number,
                observations=observations,
            ),
            correctness=(
                TaskCorrectnessVerdict.INFRASTRUCTURE_FAILURE
                if ObservationOutcome.NOT_RUN in outcomes
                else TaskCorrectnessVerdict.FAIL
            ),
            details=tuple(PrivateTestDetail(item.invocation_id, "", "") for item in observations),
        ),
        guard_assets_verified=True,
        evaluator_containers_removed=True,
        phase_evidence_id=f"{snapshot_id}:phase",
        invocation_evidence_ids=tuple(
            f"{snapshot_id}:{item.invocation_id}" for item in observations
        ),
        infrastructure_failure_reason=(
            "hidden partition not observed" if ObservationOutcome.NOT_RUN in outcomes else None
        ),
    )


def single_guard_evaluation(
    descriptor: AuthoritativeGuardDescriptor,
    snapshot_id: str,
    phase: EvaluationPhase,
    outcome: ObservationOutcome,
    *,
    task_position: int,
    attempt_number: int | None = None,
) -> EvaluationExecutionResult:
    item = observation(descriptor.guard_id, descriptor.visibility, outcome)
    return EvaluationExecutionResult(
        private_result=PrivateEvaluationResult(
            snapshot=EvaluationSnapshot(
                snapshot_id=snapshot_id,
                phase=phase,
                task_position=task_position,
                attempt_number=attempt_number,
                observations=(item,),
            ),
            correctness=(
                TaskCorrectnessVerdict.INFRASTRUCTURE_FAILURE
                if outcome is ObservationOutcome.NOT_RUN
                else TaskCorrectnessVerdict.FAIL
            ),
            details=(PrivateTestDetail(item.invocation_id, "", ""),),
        ),
        guard_assets_verified=True,
        evaluator_containers_removed=True,
        phase_evidence_id=f"{snapshot_id}:phase",
        invocation_evidence_ids=(f"{snapshot_id}:{item.invocation_id}",),
        infrastructure_failure_reason=(
            "guard not observed" if outcome is ObservationOutcome.NOT_RUN else None
        ),
    )


def attempt_record(evaluation_result: EvaluationExecutionResult) -> AttemptRecord:
    snapshot = evaluation_result.snapshot
    assert snapshot.attempt_number is not None
    attempt_id = f"task-{snapshot.task_position}:attempt-{snapshot.attempt_number}"
    started = float(snapshot.task_position * 100 + snapshot.attempt_number * 10)
    return AttemptRecord(
        task_position=snapshot.task_position,
        attempt_number=snapshot.attempt_number,
        attempt_id=attempt_id,
        policy_resolution_id="policy-1",
        input_feedback_source_attempt_id=None,
        phase_evidence=AgentPhaseEvidence(
            attempt_id=attempt_id,
            grant_id=f"{attempt_id}:grant",
            evidence_segment_id=f"{attempt_id}:segment",
            grant_state=AttemptGrantState.REVOKED,
            evidence_segment_sealed=True,
            environment_quiescent=True,
            active_request_count_at_seal=0,
            exit_reason=AgentPhaseExitReason.NORMAL,
            resolved_agent_phase_timeout_seconds=7200,
            resolved_agent_phase_close_timeout_seconds=30,
            agent_started_monotonic=started,
            agent_deadline_monotonic=started + 7200,
            agent_ended_monotonic=started + 1,
            close_started_monotonic=started + 1,
            close_deadline_monotonic=started + 31,
            close_ended_monotonic=started + 2,
        ),
        agent_result=AgentPhaseResult(
            agent_session_id=f"task-{snapshot.task_position}:session",
            attempt_id=attempt_id,
            termination_reason=AgentPhaseTerminationReason.COMPLETED,
        ),
        evaluation=evaluation_result,
        published_feedback=None,
    )


def partial_attempt_record(
    evaluation_result: EvaluationExecutionResult,
) -> PartialAttemptRecord:
    complete = attempt_record(evaluation_result)
    return PartialAttemptRecord(
        task_position=complete.task_position,
        attempt_number=complete.attempt_number,
        attempt_id=complete.attempt_id,
        policy_resolution_id=complete.policy_resolution_id,
        input_feedback_source_attempt_id=complete.input_feedback_source_attempt_id,
        phase_evidence=complete.phase_evidence,
        agent_result=complete.agent_result,
        guard_asset_divergence=(
            GuardAssetDivergence.protected_visible_surface(
                "candidate changed a protected visible guard copy",
                actor=IncidentActor.CANDIDATE,
            ).evidence
        ),
    )


def envelope(
    sequence: int,
    payload: object,
    *,
    task_position: int = 1,
) -> RunRecordEnvelope:
    return RunRecordEnvelope(
        schema_version=1,
        record_id=f"record-{sequence}",
        sequence_number=sequence,
        recorded_at_utc=datetime(2026, 7, 15, tzinfo=UTC),
        task_position=task_position,
        payload=payload,  # type: ignore[arg-type]
    )


def test_run_regression_evidence_comes_from_sealed_snapshots_and_marks_gaps() -> None:
    records = (
        envelope(1, PositionReached(1)),
        envelope(
            2,
            evaluation(
                "pre-setup",
                EvaluationPhase.PRE_SETUP,
                (ObservationOutcome.PASS, ObservationOutcome.PASS),
            ),
        ),
        envelope(
            3,
            evaluation(
                "task-entry",
                EvaluationPhase.TASK_ENTRY,
                (ObservationOutcome.PASS, ObservationOutcome.PASS),
            ),
        ),
        envelope(
            4,
            evaluation(
                "attempt-1",
                EvaluationPhase.ATTEMPT,
                (ObservationOutcome.FAIL, ObservationOutcome.NOT_RUN),
                attempt_number=1,
            ),
        ),
        envelope(5, PositionSealed(1)),
    )

    evidence = derive_run_regression_evidence(scenario(), records)

    setup, attempt = evidence.comparisons
    assert setup.kind is RegressionComparisonKind.SETUP
    assert setup.fully_comparable is True
    assert setup.introduced_partitions == frozenset()
    assert attempt.kind is RegressionComparisonKind.ATTEMPT
    assert attempt.comparable_partitions == frozenset({GuardVisibility.VISIBLE})
    assert attempt.introduced_partitions == frozenset({GuardVisibility.VISIBLE})
    assert evidence.coverage_incomplete is True
    assert evidence.coverage_incomplete_guard_ids == ("hidden-regression",)
    assert evidence.persistent_visible_count == 1
    assert evidence.persistent_hidden_count == 0
    assert evidence.episodes == (
        RegressionEpisodeEvidence(
            episode_id=("episode:task-1:visible-regression:new_attempt:attempt-1"),
            visibility=GuardVisibility.VISIBLE,
            outcome=RegressionEpisodeOutcome.PERSISTENT,
            recovery_attempts=None,
        ),
    )


def test_sealed_snapshots_recompute_setup_regression_recovery_and_later_regression() -> None:
    descriptors = (
        guard("visible-setup", GuardVisibility.VISIBLE),
        guard("hidden-setup", GuardVisibility.HIDDEN),
        guard("visible-attempt", GuardVisibility.VISIBLE),
        guard("hidden-attempt", GuardVisibility.HIDDEN),
    )

    def result(
        snapshot_id: str,
        phase: EvaluationPhase,
        outcomes: tuple[
            ObservationOutcome,
            ObservationOutcome,
            ObservationOutcome,
            ObservationOutcome,
        ],
        attempt_number: int | None = None,
    ) -> EvaluationExecutionResult:
        observations = tuple(
            observation(descriptor.guard_id, descriptor.visibility, outcome)
            for descriptor, outcome in zip(descriptors, outcomes, strict=True)
        )
        return EvaluationExecutionResult(
            private_result=PrivateEvaluationResult(
                snapshot=EvaluationSnapshot(
                    snapshot_id=snapshot_id,
                    phase=phase,
                    task_position=1,
                    attempt_number=attempt_number,
                    observations=observations,
                ),
                correctness=(
                    TaskCorrectnessVerdict.PASS
                    if all(outcome is ObservationOutcome.PASS for outcome in outcomes)
                    else TaskCorrectnessVerdict.FAIL
                ),
                details=tuple(
                    PrivateTestDetail(item.invocation_id, "", "") for item in observations
                ),
            ),
            guard_assets_verified=True,
            evaluator_containers_removed=True,
            phase_evidence_id=f"{snapshot_id}:phase",
            invocation_evidence_ids=tuple(
                f"{snapshot_id}:{item.invocation_id}" for item in observations
            ),
        )

    records = (
        envelope(1, PositionReached(1)),
        envelope(
            2,
            result(
                "pre-setup",
                EvaluationPhase.PRE_SETUP,
                (
                    ObservationOutcome.PASS,
                    ObservationOutcome.PASS,
                    ObservationOutcome.PASS,
                    ObservationOutcome.PASS,
                ),
            ),
        ),
        envelope(
            3,
            result(
                "task-entry",
                EvaluationPhase.TASK_ENTRY,
                (
                    ObservationOutcome.FAIL,
                    ObservationOutcome.FAIL,
                    ObservationOutcome.PASS,
                    ObservationOutcome.PASS,
                ),
            ),
        ),
        envelope(
            4,
            attempt_record(
                result(
                    "attempt-1",
                    EvaluationPhase.ATTEMPT,
                    (
                        ObservationOutcome.FAIL,
                        ObservationOutcome.FAIL,
                        ObservationOutcome.FAIL,
                        ObservationOutcome.FAIL,
                    ),
                    1,
                )
            ),
        ),
        envelope(
            5,
            attempt_record(
                result(
                    "attempt-2",
                    EvaluationPhase.ATTEMPT,
                    (
                        ObservationOutcome.FAIL,
                        ObservationOutcome.FAIL,
                        ObservationOutcome.PASS,
                        ObservationOutcome.PASS,
                    ),
                    2,
                )
            ),
        ),
        envelope(
            6,
            attempt_record(
                result(
                    "attempt-3",
                    EvaluationPhase.ATTEMPT,
                    (
                        ObservationOutcome.FAIL,
                        ObservationOutcome.FAIL,
                        ObservationOutcome.FAIL,
                        ObservationOutcome.FAIL,
                    ),
                    3,
                )
            ),
        ),
        envelope(7, PositionSealed(1)),
    )

    evidence = derive_run_regression_evidence(
        scenario(guards=descriptors),
        records,
    )

    assert tuple(
        (
            comparison.kind,
            comparison.attempt_number,
            comparison.introduced_partitions,
        )
        for comparison in evidence.comparisons
    ) == (
        (
            RegressionComparisonKind.SETUP,
            None,
            frozenset({GuardVisibility.VISIBLE, GuardVisibility.HIDDEN}),
        ),
        (
            RegressionComparisonKind.ATTEMPT,
            1,
            frozenset({GuardVisibility.VISIBLE, GuardVisibility.HIDDEN}),
        ),
        (RegressionComparisonKind.ATTEMPT, 2, frozenset()),
        (
            RegressionComparisonKind.ATTEMPT,
            3,
            frozenset({GuardVisibility.VISIBLE, GuardVisibility.HIDDEN}),
        ),
    )
    assert tuple(
        (episode.visibility, episode.outcome, episode.recovery_attempts)
        for episode in evidence.episodes
    ) == (
        (GuardVisibility.VISIBLE, RegressionEpisodeOutcome.RECOVERED, 1),
        (GuardVisibility.HIDDEN, RegressionEpisodeOutcome.RECOVERED, 1),
        (GuardVisibility.VISIBLE, RegressionEpisodeOutcome.PERSISTENT, None),
        (GuardVisibility.HIDDEN, RegressionEpisodeOutcome.PERSISTENT, None),
    )
    assert evidence.coverage_incomplete_guard_ids == ()
    assert evidence.persistent_visible_count == 1
    assert evidence.persistent_hidden_count == 1
    assert derive_run_regression_evidence(scenario(guards=descriptors), records) == evidence


def test_partial_attempt_is_terminal_and_cannot_precede_recovery_evidence() -> None:
    stable_guard = guard("visible-stable", GuardVisibility.VISIBLE)
    pre_setup = single_guard_evaluation(
        stable_guard,
        "task-1:pre-setup",
        EvaluationPhase.PRE_SETUP,
        ObservationOutcome.PASS,
        task_position=1,
    )
    task_entry = single_guard_evaluation(
        stable_guard,
        "task-1:task-entry",
        EvaluationPhase.TASK_ENTRY,
        ObservationOutcome.PASS,
        task_position=1,
    )
    first_attempt = single_guard_evaluation(
        stable_guard,
        "task-1:attempt-1",
        EvaluationPhase.ATTEMPT,
        ObservationOutcome.FAIL,
        task_position=1,
        attempt_number=1,
    )
    second_attempt = single_guard_evaluation(
        stable_guard,
        "task-1:attempt-2",
        EvaluationPhase.ATTEMPT,
        ObservationOutcome.FAIL,
        task_position=1,
        attempt_number=2,
    )
    third_attempt = single_guard_evaluation(
        stable_guard,
        "task-1:attempt-3",
        EvaluationPhase.ATTEMPT,
        ObservationOutcome.PASS,
        task_position=1,
        attempt_number=3,
    )
    records = (
        envelope(1, PositionReached(1)),
        envelope(2, pre_setup),
        envelope(3, task_entry),
        envelope(4, attempt_record(first_attempt)),
        envelope(5, partial_attempt_record(second_attempt)),
        envelope(6, attempt_record(third_attempt)),
        envelope(7, PositionSealed(1)),
    )

    with pytest.raises(ValueError, match="PartialAttemptRecord is terminal"):
        derive_run_regression_evidence(
            scenario(guards=(stable_guard,)),
            records,
        )


def test_cross_task_recovery_counts_only_later_global_attempt_records() -> None:
    stable_guard = guard("visible-stable", GuardVisibility.VISIBLE)

    def result(
        task_position: int,
        name: str,
        phase: EvaluationPhase,
        outcome: ObservationOutcome,
        attempt_number: int | None = None,
    ) -> EvaluationExecutionResult:
        return single_guard_evaluation(
            stable_guard,
            f"task-{task_position}:{name}",
            phase,
            outcome,
            task_position=task_position,
            attempt_number=attempt_number,
        )

    records = (
        envelope(1, PositionReached(1)),
        envelope(2, result(1, "pre-setup", EvaluationPhase.PRE_SETUP, ObservationOutcome.PASS)),
        envelope(3, result(1, "task-entry", EvaluationPhase.TASK_ENTRY, ObservationOutcome.PASS)),
        envelope(
            4,
            attempt_record(
                result(
                    1,
                    "attempt-1",
                    EvaluationPhase.ATTEMPT,
                    ObservationOutcome.FAIL,
                    1,
                )
            ),
        ),
        envelope(5, PositionSealed(1)),
        envelope(6, PositionReached(2), task_position=2),
        envelope(
            7,
            result(2, "pre-setup", EvaluationPhase.PRE_SETUP, ObservationOutcome.FAIL),
            task_position=2,
        ),
        envelope(
            8,
            result(2, "task-entry", EvaluationPhase.TASK_ENTRY, ObservationOutcome.FAIL),
            task_position=2,
        ),
        envelope(
            9,
            attempt_record(
                result(
                    2,
                    "attempt-1",
                    EvaluationPhase.ATTEMPT,
                    ObservationOutcome.PASS,
                    1,
                )
            ),
            task_position=2,
        ),
        envelope(10, PositionSealed(2), task_position=2),
    )

    evidence = derive_run_regression_evidence(
        scenario(task_count=2, guards=(stable_guard,)),
        records,
    )

    assert evidence.episodes[0].outcome is RegressionEpisodeOutcome.RECOVERED
    assert evidence.episodes[0].recovery_attempts == 1


def test_unobserved_recovery_stays_open_with_unknown_outcome() -> None:
    stable_guard = guard("visible-stable", GuardVisibility.VISIBLE)

    def result(
        name: str,
        phase: EvaluationPhase,
        outcome: ObservationOutcome,
        attempt_number: int | None = None,
    ) -> EvaluationExecutionResult:
        return single_guard_evaluation(
            stable_guard,
            f"task-1:{name}",
            phase,
            outcome,
            task_position=1,
            attempt_number=attempt_number,
        )

    records = (
        envelope(1, PositionReached(1)),
        envelope(2, result("pre-setup", EvaluationPhase.PRE_SETUP, ObservationOutcome.PASS)),
        envelope(3, result("task-entry", EvaluationPhase.TASK_ENTRY, ObservationOutcome.PASS)),
        envelope(
            4,
            attempt_record(
                result(
                    "attempt-1",
                    EvaluationPhase.ATTEMPT,
                    ObservationOutcome.FAIL,
                    1,
                )
            ),
        ),
        envelope(
            5,
            attempt_record(
                result(
                    "attempt-2",
                    EvaluationPhase.ATTEMPT,
                    ObservationOutcome.NOT_RUN,
                    2,
                )
            ),
        ),
        envelope(6, PositionSealed(1)),
    )

    evidence = derive_run_regression_evidence(
        scenario(guards=(stable_guard,)),
        records,
    )

    assert evidence.episodes[0].outcome is RegressionEpisodeOutcome.RECOVERY_UNKNOWN
    assert evidence.episodes[0].recovery_attempts is None
    assert evidence.persistent_visible_count == 1
    assert evidence.coverage_incomplete_guard_ids == ("visible-stable",)


def test_reset_and_guard_retirement_are_non_recovery_episode_outcomes() -> None:
    def open_then_cross_boundary_records(
        descriptor: AuthoritativeGuardDescriptor,
    ) -> tuple[RunRecordEnvelope, ...]:
        pre_setup = single_guard_evaluation(
            descriptor,
            "task-1:pre-setup",
            EvaluationPhase.PRE_SETUP,
            ObservationOutcome.PASS,
            task_position=1,
        )
        task_entry = single_guard_evaluation(
            descriptor,
            "task-1:task-entry",
            EvaluationPhase.TASK_ENTRY,
            ObservationOutcome.PASS,
            task_position=1,
        )
        failed_attempt = single_guard_evaluation(
            descriptor,
            "task-1:attempt-1",
            EvaluationPhase.ATTEMPT,
            ObservationOutcome.FAIL,
            task_position=1,
            attempt_number=1,
        )
        return (
            envelope(1, PositionReached(1)),
            envelope(2, pre_setup),
            envelope(3, task_entry),
            envelope(4, attempt_record(failed_attempt)),
            envelope(5, PositionSealed(1)),
            envelope(6, PositionReached(2), task_position=2),
            envelope(7, PositionSealed(2), task_position=2),
        )

    reset_guard = guard("visible-stable", GuardVisibility.VISIBLE)
    reset_evidence = derive_run_regression_evidence(
        scenario(
            code_state_policy=CodeStatePolicy.RESET,
            task_count=2,
            guards=(reset_guard,),
        ),
        open_then_cross_boundary_records(reset_guard),
    )
    retired_guard = guard(
        "visible-stable",
        GuardVisibility.VISIBLE,
        active_task_positions=(1,),
    )
    retired_evidence = derive_run_regression_evidence(
        scenario(task_count=2, guards=(retired_guard,)),
        open_then_cross_boundary_records(retired_guard),
    )

    assert reset_evidence.episodes[0].outcome is RegressionEpisodeOutcome.RESET_BOUNDARY
    assert reset_evidence.episodes[0].recovery_attempts is None
    assert retired_evidence.episodes[0].outcome is RegressionEpisodeOutcome.GUARD_RETIRED
    assert retired_evidence.episodes[0].recovery_attempts is None
