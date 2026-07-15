from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from pathlib import PurePosixPath

import pytest

from agent_memory_lab.metrics.regressions import (
    derive_scenario_regression_ledger,
    derive_scenario_regression_ledger_from_run_records,
)
from agent_memory_lab.models.agent import AgentPhaseResult, AgentPhaseTerminationReason
from agent_memory_lab.models.benchmark import (
    AuthoritativeGuardDescriptor,
    CodeStatePolicy,
    ExpectedEvaluationPhase,
    FlakyPolicy,
    GuardRole,
    GuardVisibility,
)
from agent_memory_lab.models.evaluation import (
    EvaluationAttribution,
    EvaluationExecutionResult,
    EvaluationPhase,
    EvaluationSnapshot,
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
from agent_memory_lab.models.regressions import (
    CodingTaskRegressionEvidence,
    RegressionEpisodeClosureReason,
)
from agent_memory_lab.models.run_records import (
    AttemptRecord,
    PositionReached,
    PositionSealed,
    RunRecordEnvelope,
    RunRecordPayload,
)


def guard(guard_id: str, visibility: GuardVisibility) -> AuthoritativeGuardDescriptor:
    return AuthoritativeGuardDescriptor(
        guard_id=guard_id,
        visibility=visibility,
        source_path=PurePosixPath(f"guards/{guard_id}.py"),
        content_sha256="a" * 64,
        evaluator_mount_path=PurePosixPath(f"/authoritative/{guard_id}.py"),
        selector=f"{guard_id}.py::test_guard",
        role=GuardRole.REGRESSION,
        flaky_policy=FlakyPolicy.STABLE,
        expected_phase=ExpectedEvaluationPhase.ALL_SNAPSHOTS,
    )


def observation(
    descriptor: AuthoritativeGuardDescriptor,
    outcome: ObservationOutcome,
) -> Observation:
    if outcome is ObservationOutcome.NOT_RUN:
        execution_state = ObservationExecutionState.NOT_RUN
        attribution = EvaluationAttribution.INFRASTRUCTURE
    else:
        execution_state = ObservationExecutionState.COMPLETED
        attribution = EvaluationAttribution.CANDIDATE
    return Observation(
        invocation_id=f"guard:{descriptor.guard_id}",
        test_id=descriptor.guard_id,
        visibility=descriptor.visibility,
        outcome=outcome,
        execution_state=execution_state,
        attribution=attribution,
    )


def snapshot(
    *,
    task_position: int,
    name: str,
    phase: EvaluationPhase,
    outcomes: tuple[tuple[AuthoritativeGuardDescriptor, ObservationOutcome], ...],
    attempt_number: int | None = None,
) -> EvaluationSnapshot:
    return EvaluationSnapshot(
        snapshot_id=f"task-{task_position}:{name}",
        phase=phase,
        task_position=task_position,
        attempt_number=attempt_number,
        observations=tuple(observation(descriptor, outcome) for descriptor, outcome in outcomes),
    )


def task_evidence(
    task_position: int,
    active_guards: tuple[AuthoritativeGuardDescriptor, ...],
    outcomes: tuple[tuple[ObservationOutcome, ...], ...],
) -> CodingTaskRegressionEvidence:
    phases = (
        (EvaluationPhase.PRE_SETUP, None, "pre-setup"),
        (EvaluationPhase.TASK_ENTRY, None, "task-entry"),
        *(
            (EvaluationPhase.ATTEMPT, attempt_number, f"attempt-{attempt_number}")
            for attempt_number in range(1, len(outcomes) - 1)
        ),
    )
    return CodingTaskRegressionEvidence(
        task_position=task_position,
        active_guards=active_guards,
        snapshots=tuple(
            snapshot(
                task_position=task_position,
                name=name,
                phase=phase,
                attempt_number=attempt_number,
                outcomes=tuple(zip(active_guards, snapshot_outcomes, strict=True)),
            )
            for (phase, attempt_number, name), snapshot_outcomes in zip(
                phases, outcomes, strict=True
            )
        ),
    )


def execution_result(snapshot: EvaluationSnapshot) -> EvaluationExecutionResult:
    started_observations = tuple(
        observation
        for observation in snapshot.observations
        if observation.outcome is not ObservationOutcome.NOT_RUN
    )
    return EvaluationExecutionResult(
        private_result=PrivateEvaluationResult(
            snapshot=snapshot,
            correctness=TaskCorrectnessVerdict.PASS,
            details=tuple(
                PrivateTestDetail(observation.invocation_id, "", "")
                for observation in started_observations
            ),
        ),
        guard_assets_verified=True,
        evaluator_containers_removed=True,
        phase_evidence_id=f"{snapshot.snapshot_id}:phase",
        invocation_evidence_ids=tuple(
            f"{snapshot.snapshot_id}:{observation.invocation_id}:invocation"
            for observation in started_observations
        ),
    )


def attempt_record(snapshot: EvaluationSnapshot) -> AttemptRecord:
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
        evaluation=execution_result(snapshot),
        published_feedback=None,
    )


def sealed_run_records(
    *evidence_by_position: CodingTaskRegressionEvidence,
) -> tuple[RunRecordEnvelope, ...]:
    payloads: list[tuple[int, RunRecordPayload]] = []
    for evidence in evidence_by_position:
        payloads.append((evidence.task_position, PositionReached(evidence.task_position)))
        payloads.extend(
            (
                evidence.task_position,
                (
                    attempt_record(snapshot)
                    if snapshot.phase is EvaluationPhase.ATTEMPT
                    else execution_result(snapshot)
                ),
            )
            for snapshot in evidence.snapshots
        )
        payloads.append((evidence.task_position, PositionSealed(evidence.task_position)))
    return tuple(
        RunRecordEnvelope(
            schema_version=1,
            record_id=f"record-{sequence_number}",
            sequence_number=sequence_number,
            recorded_at_utc=datetime(2026, 7, 13, tzinfo=UTC),
            task_position=task_position,
            payload=payload,
        )
        for sequence_number, (task_position, payload) in enumerate(payloads, start=1)
    )


def test_continue_keeps_a_failed_episode_open_across_task_entry_until_a_later_pass() -> None:
    stable_guard = guard("visible-stable", GuardVisibility.VISIBLE)

    ledger = derive_scenario_regression_ledger(
        code_state_policy=CodeStatePolicy.CONTINUE,
        task_evidence=(
            task_evidence(
                1,
                (stable_guard,),
                (
                    (ObservationOutcome.PASS,),
                    (ObservationOutcome.PASS,),
                    (ObservationOutcome.FAIL,),
                ),
            ),
            task_evidence(
                2,
                (stable_guard,),
                (
                    (ObservationOutcome.FAIL,),
                    (ObservationOutcome.FAIL,),
                    (ObservationOutcome.PASS,),
                ),
            ),
        ),
    )

    assert len(ledger.episodes) == 1
    assert ledger.episodes[0].opened_in_task_position == 1
    assert ledger.episodes[0].visibility is GuardVisibility.VISIBLE
    assert len(ledger.recoveries) == 1
    assert ledger.recoveries[0].recovered_in_task_position == 2
    assert ledger.recoveries[0].recovered_in_snapshot_id == "task-2:attempt-1"
    assert ledger.recoveries[0].recovered_at_attempt == 1
    assert ledger.closures == ()
    assert ledger.open_episode_ids == frozenset()


def test_sealed_run_records_rebuild_continue_episode_and_later_recovery() -> None:
    stable_guard = guard("visible-stable", GuardVisibility.VISIBLE)
    evidence = (
        task_evidence(
            1,
            (stable_guard,),
            (
                (ObservationOutcome.PASS,),
                (ObservationOutcome.PASS,),
                (ObservationOutcome.FAIL,),
            ),
        ),
        task_evidence(
            2,
            (stable_guard,),
            (
                (ObservationOutcome.FAIL,),
                (ObservationOutcome.FAIL,),
                (ObservationOutcome.PASS,),
            ),
        ),
    )

    ledger = derive_scenario_regression_ledger_from_run_records(
        code_state_policy=CodeStatePolicy.CONTINUE,
        guards=(stable_guard,),
        records=sealed_run_records(*evidence),
    )

    assert len(ledger.episodes) == 1
    assert len(ledger.recoveries) == 1
    assert ledger.recoveries[0].recovered_in_snapshot_id == "task-2:attempt-1"
    assert ledger.open_episode_ids == frozenset()


def test_sealed_run_records_only_require_guards_active_at_each_task_position() -> None:
    first_guard = replace(
        guard("first-visible", GuardVisibility.VISIBLE),
        active_task_positions=(1,),
    )
    second_guard = replace(
        guard("second-visible", GuardVisibility.VISIBLE),
        active_task_positions=(2,),
    )
    first_evidence = task_evidence(
        1,
        (first_guard,),
        ((ObservationOutcome.PASS,), (ObservationOutcome.PASS,)),
    )
    second_evidence = task_evidence(
        2,
        (second_guard,),
        ((ObservationOutcome.PASS,), (ObservationOutcome.PASS,)),
    )

    ledger = derive_scenario_regression_ledger_from_run_records(
        code_state_policy=CodeStatePolicy.CONTINUE,
        guards=(first_guard, second_guard),
        records=sealed_run_records(first_evidence, second_evidence),
    )

    assert ledger.coverage_incomplete_guards == ()
    assert ledger.episodes == ()


def test_sealed_run_records_keep_not_run_recovery_unknown_and_open() -> None:
    stable_guard = guard("hidden-stable", GuardVisibility.HIDDEN)
    evidence = (
        task_evidence(
            1,
            (stable_guard,),
            (
                (ObservationOutcome.PASS,),
                (ObservationOutcome.PASS,),
                (ObservationOutcome.FAIL,),
            ),
        ),
        task_evidence(
            2,
            (stable_guard,),
            (
                (ObservationOutcome.NOT_RUN,),
                (ObservationOutcome.NOT_RUN,),
            ),
        ),
    )

    ledger = derive_scenario_regression_ledger_from_run_records(
        code_state_policy=CodeStatePolicy.CONTINUE,
        guards=(stable_guard,),
        records=sealed_run_records(*evidence),
    )

    episode_id = ledger.episodes[0].episode_id
    assert ledger.recoveries == ()
    assert ledger.open_episode_ids == frozenset({episode_id})
    assert ledger.recovery_unknown_episode_ids == frozenset({episode_id})


def test_sealed_position_without_evaluation_keeps_existing_episode_unknown() -> None:
    stable_guard = guard("hidden-stable", GuardVisibility.HIDDEN)
    first_task = task_evidence(
        1,
        (stable_guard,),
        (
            (ObservationOutcome.PASS,),
            (ObservationOutcome.PASS,),
            (ObservationOutcome.FAIL,),
        ),
    )
    aborted_second_task = CodingTaskRegressionEvidence(
        task_position=2,
        active_guards=(stable_guard,),
        snapshots=(),
    )

    ledger = derive_scenario_regression_ledger_from_run_records(
        code_state_policy=CodeStatePolicy.CONTINUE,
        guards=(stable_guard,),
        records=sealed_run_records(first_task, aborted_second_task),
    )

    episode_id = ledger.episodes[0].episode_id
    assert ledger.recoveries == ()
    assert ledger.open_episode_ids == frozenset({episode_id})
    assert ledger.recovery_unknown_episode_ids == frozenset({episode_id})
    assert tuple(gap.guard_id for gap in ledger.coverage_incomplete_guards) == ("hidden-stable",)


def test_run_record_derivation_rejects_an_unsealed_reached_position() -> None:
    stable_guard = guard("visible-stable", GuardVisibility.VISIBLE)
    evidence = task_evidence(
        1,
        (stable_guard,),
        ((ObservationOutcome.PASS,), (ObservationOutcome.PASS,)),
    )
    records = sealed_run_records(evidence)

    with pytest.raises(ValueError, match="not sealed"):
        derive_scenario_regression_ledger_from_run_records(
            code_state_policy=CodeStatePolicy.CONTINUE,
            guards=(stable_guard,),
            records=records[:-1],
        )


def test_missing_or_not_run_evidence_keeps_recovery_unknown_and_episode_open() -> None:
    stable_guard = guard("hidden-stable", GuardVisibility.HIDDEN)
    first_task = task_evidence(
        1,
        (stable_guard,),
        (
            (ObservationOutcome.PASS,),
            (ObservationOutcome.PASS,),
            (ObservationOutcome.FAIL,),
        ),
    )
    second_task = CodingTaskRegressionEvidence(
        task_position=2,
        active_guards=(stable_guard,),
        snapshots=(
            snapshot(
                task_position=2,
                name="pre-setup",
                phase=EvaluationPhase.PRE_SETUP,
                outcomes=((stable_guard, ObservationOutcome.NOT_RUN),),
            ),
            snapshot(
                task_position=2,
                name="task-entry",
                phase=EvaluationPhase.TASK_ENTRY,
                outcomes=(),
            ),
        ),
    )

    ledger = derive_scenario_regression_ledger(
        code_state_policy=CodeStatePolicy.CONTINUE,
        task_evidence=(first_task, second_task),
    )

    episode_id = ledger.episodes[0].episode_id
    assert ledger.recoveries == ()
    assert ledger.open_episode_ids == frozenset({episode_id})
    assert ledger.recovery_unknown_episode_ids == frozenset({episode_id})
    assert tuple((gap.guard_id, gap.visibility) for gap in ledger.coverage_incomplete_guards) == (
        ("hidden-stable", GuardVisibility.HIDDEN),
    )


def test_missing_required_task_entry_snapshot_keeps_recovery_unknown() -> None:
    stable_guard = guard("visible-stable", GuardVisibility.VISIBLE)
    first_task = task_evidence(
        1,
        (stable_guard,),
        (
            (ObservationOutcome.PASS,),
            (ObservationOutcome.PASS,),
            (ObservationOutcome.FAIL,),
        ),
    )
    second_task = CodingTaskRegressionEvidence(
        task_position=2,
        active_guards=(stable_guard,),
        snapshots=(
            snapshot(
                task_position=2,
                name="pre-setup",
                phase=EvaluationPhase.PRE_SETUP,
                outcomes=((stable_guard, ObservationOutcome.FAIL),),
            ),
        ),
    )

    ledger = derive_scenario_regression_ledger(
        code_state_policy=CodeStatePolicy.CONTINUE,
        task_evidence=(first_task, second_task),
    )

    episode_id = ledger.episodes[0].episode_id
    assert ledger.open_episode_ids == frozenset({episode_id})
    assert ledger.recovery_unknown_episode_ids == frozenset({episode_id})
    assert tuple(gap.guard_id for gap in ledger.coverage_incomplete_guards) == ("visible-stable",)


def test_setup_regression_never_opens_a_cross_task_episode() -> None:
    stable_guard = guard("visible-stable", GuardVisibility.VISIBLE)

    ledger = derive_scenario_regression_ledger(
        code_state_policy=CodeStatePolicy.CONTINUE,
        task_evidence=(
            task_evidence(
                1,
                (stable_guard,),
                (
                    (ObservationOutcome.PASS,),
                    (ObservationOutcome.FAIL,),
                    (ObservationOutcome.FAIL,),
                ),
            ),
        ),
    )

    assert ledger.episodes == ()
    assert ledger.recoveries == ()
    assert ledger.closures == ()


def test_reset_boundary_closes_an_episode_without_recording_recovery() -> None:
    stable_guard = guard("visible-stable", GuardVisibility.VISIBLE)

    ledger = derive_scenario_regression_ledger(
        code_state_policy=CodeStatePolicy.RESET,
        task_evidence=(
            task_evidence(
                1,
                (stable_guard,),
                (
                    (ObservationOutcome.PASS,),
                    (ObservationOutcome.PASS,),
                    (ObservationOutcome.FAIL,),
                ),
            ),
            task_evidence(
                2,
                (stable_guard,),
                ((ObservationOutcome.PASS,), (ObservationOutcome.PASS,)),
            ),
        ),
    )

    assert ledger.recoveries == ()
    assert len(ledger.closures) == 1
    assert ledger.closures[0].reason is RegressionEpisodeClosureReason.RESET_BOUNDARY
    assert ledger.closures[0].closed_at_task_position == 2
    assert ledger.open_episode_ids == frozenset()


def test_guard_retirement_is_an_explicit_non_recovery_closure() -> None:
    stable_guard = guard("visible-stable", GuardVisibility.VISIBLE)

    ledger = derive_scenario_regression_ledger(
        code_state_policy=CodeStatePolicy.CONTINUE,
        task_evidence=(
            task_evidence(
                1,
                (stable_guard,),
                (
                    (ObservationOutcome.PASS,),
                    (ObservationOutcome.PASS,),
                    (ObservationOutcome.FAIL,),
                ),
            ),
            task_evidence(2, (), ((), ())),
        ),
    )

    assert ledger.recoveries == ()
    assert len(ledger.closures) == 1
    assert ledger.closures[0].reason is RegressionEpisodeClosureReason.GUARD_RETIRED
    assert ledger.open_episode_ids == frozenset()


def test_visibility_stays_attached_to_each_episode_and_coverage_gap() -> None:
    visible = guard("visible-stable", GuardVisibility.VISIBLE)
    hidden = guard("hidden-stable", GuardVisibility.HIDDEN)

    ledger = derive_scenario_regression_ledger(
        code_state_policy=CodeStatePolicy.CONTINUE,
        task_evidence=(
            task_evidence(
                1,
                (visible, hidden),
                (
                    (ObservationOutcome.PASS, ObservationOutcome.PASS),
                    (ObservationOutcome.PASS, ObservationOutcome.PASS),
                    (ObservationOutcome.FAIL, ObservationOutcome.FAIL),
                ),
            ),
            task_evidence(
                2,
                (visible, hidden),
                (
                    (ObservationOutcome.NOT_RUN, ObservationOutcome.NOT_RUN),
                    (ObservationOutcome.NOT_RUN, ObservationOutcome.NOT_RUN),
                ),
            ),
        ),
    )

    assert {(episode.guard_id, episode.visibility) for episode in ledger.episodes} == {
        ("visible-stable", GuardVisibility.VISIBLE),
        ("hidden-stable", GuardVisibility.HIDDEN),
    }
    assert {(gap.guard_id, gap.visibility) for gap in ledger.coverage_incomplete_guards} == {
        ("visible-stable", GuardVisibility.VISIBLE),
        ("hidden-stable", GuardVisibility.HIDDEN),
    }


def test_retired_guard_cannot_be_reactivated_under_the_same_identity() -> None:
    stable_guard = guard("visible-stable", GuardVisibility.VISIBLE)
    with pytest.raises(ValueError, match="reactivate retired guard"):
        derive_scenario_regression_ledger(
            code_state_policy=CodeStatePolicy.CONTINUE,
            task_evidence=(
                task_evidence(
                    1,
                    (stable_guard,),
                    ((ObservationOutcome.PASS,), (ObservationOutcome.PASS,)),
                ),
                task_evidence(2, (), ((), ())),
                task_evidence(
                    3,
                    (stable_guard,),
                    ((ObservationOutcome.PASS,), (ObservationOutcome.PASS,)),
                ),
            ),
        )


def test_scenario_ledger_requires_consecutive_task_positions_and_typed_policy() -> None:
    stable_guard = guard("visible-stable", GuardVisibility.VISIBLE)
    evidence = task_evidence(
        2,
        (stable_guard,),
        ((ObservationOutcome.PASS,), (ObservationOutcome.PASS,)),
    )

    with pytest.raises(ValueError, match="consecutive from one"):
        derive_scenario_regression_ledger(
            code_state_policy=CodeStatePolicy.CONTINUE,
            task_evidence=(evidence,),
        )
    with pytest.raises(ValueError, match="CodeStatePolicy"):
        derive_scenario_regression_ledger(
            code_state_policy="continue",  # type: ignore[arg-type]
            task_evidence=(),
        )
