from __future__ import annotations

from pathlib import PurePosixPath

import pytest

from agent_memory_lab.metrics.regressions import derive_regression_timeline
from agent_memory_lab.models.benchmark import (
    AuthoritativeGuardDescriptor,
    ExpectedEvaluationPhase,
    FlakyPolicy,
    GuardRole,
    GuardVisibility,
)
from agent_memory_lab.models.evaluation import (
    EvaluationAttribution,
    EvaluationPhase,
    EvaluationSnapshot,
    TestExecutionState as ObservationExecutionState,
    TestObservation as Observation,
    TestOutcome as ObservationOutcome,
)
from agent_memory_lab.models.learning_feedback import EvaluationPartition
from agent_memory_lab.models.regressions import (
    BehaviorRegression,
    RegressionKind,
    RegressionRecovery,
    RegressionTimeline,
)


def guard(guard_id: str, visibility: GuardVisibility) -> AuthoritativeGuardDescriptor:
    return AuthoritativeGuardDescriptor(
        guard_id=guard_id,
        visibility=visibility,
        source_path=PurePosixPath(f"guards/{guard_id}.py"),
        content_sha256="a" * 64,
        evaluator_mount_path=PurePosixPath(f"/authoritative/{visibility.value}/{guard_id}.py"),
        selector=f"{guard_id}.py::test_guard",
        role=GuardRole.REGRESSION,
        flaky_policy=FlakyPolicy.STABLE,
        expected_phase=ExpectedEvaluationPhase.ALL_SNAPSHOTS,
    )


def snapshot(
    snapshot_id: str,
    phase: EvaluationPhase,
    attempt_number: int | None,
    outcome: ObservationOutcome,
) -> EvaluationSnapshot:
    return EvaluationSnapshot(
        snapshot_id=snapshot_id,
        phase=phase,
        task_position=1,
        attempt_number=attempt_number,
        observations=tuple(
            Observation(
                invocation_id=f"guard:{guard_id}",
                test_id=guard_id,
                visibility=visibility,
                outcome=outcome,
                execution_state=ObservationExecutionState.COMPLETED,
                attribution=EvaluationAttribution.CANDIDATE,
            )
            for guard_id, visibility in (
                ("visible-stable", GuardVisibility.VISIBLE),
                ("hidden-stable", GuardVisibility.HIDDEN),
            )
        ),
    )


def test_attempt_recovery_keeps_the_original_source_separated_regressions() -> None:
    guards = (
        guard("visible-stable", GuardVisibility.VISIBLE),
        guard("hidden-stable", GuardVisibility.HIDDEN),
    )
    pre_setup = snapshot("pre-setup", EvaluationPhase.PRE_SETUP, None, ObservationOutcome.PASS)
    task_entry = snapshot("task-entry", EvaluationPhase.TASK_ENTRY, None, ObservationOutcome.PASS)
    attempt_one = snapshot("attempt-1", EvaluationPhase.ATTEMPT, 1, ObservationOutcome.FAIL)

    before_recovery = derive_regression_timeline(
        guards=guards,
        snapshots=(pre_setup, task_entry, attempt_one),
    )
    after_recovery = derive_regression_timeline(
        guards=guards,
        snapshots=(
            pre_setup,
            task_entry,
            attempt_one,
            snapshot("attempt-2", EvaluationPhase.ATTEMPT, 2, ObservationOutcome.PASS),
        ),
    )

    assert [event.kind for event in before_recovery.regressions] == [
        RegressionKind.NEW_ATTEMPT,
        RegressionKind.NEW_ATTEMPT,
    ]
    assert {event.visibility for event in before_recovery.regressions} == {
        GuardVisibility.VISIBLE,
        GuardVisibility.HIDDEN,
    }
    assert after_recovery.regressions == before_recovery.regressions
    assert {recovery.regression_id for recovery in after_recovery.recoveries} == {
        event.regression_id for event in before_recovery.regressions
    }
    assert {recovery.recovered_at_attempt for recovery in after_recovery.recoveries} == {2}
    assert after_recovery.open_regression_ids == frozenset()


def test_infrastructure_not_run_is_coverage_gap_not_regression_or_recovery() -> None:
    stable_guard = guard("visible-stable", GuardVisibility.VISIBLE)
    pre_setup = EvaluationSnapshot(
        "pre-setup",
        EvaluationPhase.PRE_SETUP,
        1,
        None,
        (
            Observation(
                "guard:visible-stable",
                "visible-stable",
                GuardVisibility.VISIBLE,
                ObservationOutcome.PASS,
                ObservationExecutionState.COMPLETED,
                EvaluationAttribution.CANDIDATE,
            ),
        ),
    )
    passing = EvaluationSnapshot(
        "task-entry",
        EvaluationPhase.TASK_ENTRY,
        1,
        None,
        (
            Observation(
                "guard:visible-stable",
                "visible-stable",
                GuardVisibility.VISIBLE,
                ObservationOutcome.PASS,
                ObservationExecutionState.COMPLETED,
                EvaluationAttribution.CANDIDATE,
            ),
        ),
    )
    not_run = EvaluationSnapshot(
        "attempt-1",
        EvaluationPhase.ATTEMPT,
        1,
        1,
        (
            Observation(
                "guard:visible-stable",
                "visible-stable",
                GuardVisibility.VISIBLE,
                ObservationOutcome.NOT_RUN,
                ObservationExecutionState.NOT_RUN,
                EvaluationAttribution.INFRASTRUCTURE,
            ),
        ),
    )

    timeline = derive_regression_timeline(
        guards=(stable_guard,), snapshots=(pre_setup, passing, not_run)
    )

    assert timeline.regressions == ()
    assert timeline.recoveries == ()
    assert timeline.coverage_incomplete_guard_ids == frozenset({"visible-stable"})


def test_legacy_regression_reducer_rejects_partitioned_learning_snapshots() -> None:
    partitioned = EvaluationSnapshot(
        "learning-attempt-1",
        EvaluationPhase.ATTEMPT,
        1,
        1,
        (
            Observation(
                "guard:visible-stable:target",
                "visible-stable",
                GuardVisibility.VISIBLE,
                ObservationOutcome.FAIL,
                ObservationExecutionState.COMPLETED,
                EvaluationAttribution.CANDIDATE,
                EvaluationPartition.TARGET,
            ),
        ),
    )

    with pytest.raises(ValueError, match="learning-v1 reducer"):
        derive_regression_timeline(
            guards=(guard("visible-stable", GuardVisibility.VISIBLE),),
            snapshots=(partitioned,),
        )


@pytest.mark.parametrize(
    "snapshots, message",
    (
        (
            (
                snapshot(
                    "task-entry",
                    EvaluationPhase.TASK_ENTRY,
                    None,
                    ObservationOutcome.PASS,
                ),
            ),
            "PreSetupEvaluation",
        ),
        (
            (
                snapshot(
                    "pre-setup",
                    EvaluationPhase.PRE_SETUP,
                    None,
                    ObservationOutcome.PASS,
                ),
                snapshot(
                    "attempt-1",
                    EvaluationPhase.ATTEMPT,
                    1,
                    ObservationOutcome.PASS,
                ),
            ),
            "TaskEntryEvaluation",
        ),
        (
            (
                snapshot(
                    "duplicate",
                    EvaluationPhase.PRE_SETUP,
                    None,
                    ObservationOutcome.PASS,
                ),
                snapshot(
                    "duplicate",
                    EvaluationPhase.TASK_ENTRY,
                    None,
                    ObservationOutcome.PASS,
                ),
            ),
            "snapshot ids must be unique",
        ),
    ),
)
def test_regression_timeline_requires_canonical_snapshot_sequence(
    snapshots: tuple[EvaluationSnapshot, ...], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        derive_regression_timeline(
            guards=(guard("visible-stable", GuardVisibility.VISIBLE),),
            snapshots=snapshots,
        )


def test_behavior_regression_attempt_identity_must_match_its_kind() -> None:
    with pytest.raises(ValueError, match="SetupRegression"):
        BehaviorRegression(
            regression_id="setup-regression",
            task_position=1,
            guard_id="visible-stable",
            visibility=GuardVisibility.VISIBLE,
            kind=RegressionKind.SETUP,
            before_snapshot_id="pre-setup",
            after_snapshot_id="task-entry",
            introduced_at_attempt=1,
        )

    with pytest.raises(ValueError, match="NewAttemptRegression"):
        BehaviorRegression(
            regression_id="attempt-regression",
            task_position=1,
            guard_id="visible-stable",
            visibility=GuardVisibility.VISIBLE,
            kind=RegressionKind.NEW_ATTEMPT,
            before_snapshot_id="task-entry",
            after_snapshot_id="attempt-1",
            introduced_at_attempt=None,
        )


@pytest.mark.parametrize(
    "overrides, message",
    (
        ({"regression_id": ""}, "regression_id"),
        ({"task_position": 0}, "task_position"),
        ({"guard_id": ""}, "guard_id"),
        ({"before_snapshot_id": ""}, "snapshot ids"),
        ({"after_snapshot_id": "before"}, "different snapshots"),
    ),
)
def test_behavior_regression_requires_valid_identity(
    overrides: dict[str, object], message: str
) -> None:
    values: dict[str, object] = {
        "regression_id": "regression-1",
        "task_position": 1,
        "guard_id": "visible-stable",
        "visibility": GuardVisibility.VISIBLE,
        "kind": RegressionKind.NEW_ATTEMPT,
        "before_snapshot_id": "before",
        "after_snapshot_id": "after",
        "introduced_at_attempt": 1,
    }
    values.update(overrides)

    with pytest.raises(ValueError, match=message):
        BehaviorRegression(**values)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "regression_id, snapshot_id, attempt_number, message",
    (
        ("", "attempt-2", 2, "regression_id"),
        ("regression-1", "", 2, "snapshot id"),
        ("regression-1", "attempt-2", 0, "recovered_at_attempt"),
    ),
)
def test_regression_recovery_requires_valid_identity(
    regression_id: str,
    snapshot_id: str,
    attempt_number: int,
    message: str,
) -> None:
    with pytest.raises(ValueError, match=message):
        RegressionRecovery(regression_id, snapshot_id, attempt_number)


def regression_event(
    regression_id: str = "regression-1",
    *,
    kind: RegressionKind = RegressionKind.NEW_ATTEMPT,
    introduced_at_attempt: int | None = 1,
) -> BehaviorRegression:
    return BehaviorRegression(
        regression_id=regression_id,
        task_position=1,
        guard_id="visible-stable",
        visibility=GuardVisibility.VISIBLE,
        kind=kind,
        before_snapshot_id="before",
        after_snapshot_id="after",
        introduced_at_attempt=introduced_at_attempt,
    )


def test_regression_timeline_requires_unique_regression_ids() -> None:
    event = regression_event()

    with pytest.raises(ValueError, match="regression ids must be unique"):
        RegressionTimeline((event, event), (), frozenset(), frozenset())


def test_regression_timeline_references_only_known_new_attempt_regressions() -> None:
    setup_event = regression_event(
        kind=RegressionKind.SETUP,
        introduced_at_attempt=None,
    )

    with pytest.raises(ValueError, match="unknown regression"):
        RegressionTimeline(
            (),
            (RegressionRecovery("missing", "attempt-2", 2),),
            frozenset(),
            frozenset(),
        )
    with pytest.raises(ValueError, match="NewAttemptRegression"):
        RegressionTimeline(
            (setup_event,),
            (),
            frozenset({setup_event.regression_id}),
            frozenset(),
        )


def test_regression_timeline_cannot_mark_one_regression_recovered_and_open() -> None:
    event = regression_event()
    recovery = RegressionRecovery(event.regression_id, "attempt-2", 2)

    with pytest.raises(ValueError, match="both recovered and open"):
        RegressionTimeline(
            (event,),
            (recovery,),
            frozenset({event.regression_id}),
            frozenset(),
        )


def test_regression_recovery_must_follow_the_introducing_attempt() -> None:
    event = regression_event(introduced_at_attempt=2)

    with pytest.raises(ValueError, match="after the introducing Attempt"):
        RegressionTimeline(
            (event,),
            (RegressionRecovery(event.regression_id, "attempt-2", 2),),
            frozenset(),
            frozenset(),
        )


def test_regression_timeline_allows_only_one_recovery_per_regression() -> None:
    event = regression_event()

    with pytest.raises(ValueError, match="recovery regression ids must be unique"):
        RegressionTimeline(
            (event,),
            (
                RegressionRecovery(event.regression_id, "attempt-2", 2),
                RegressionRecovery(event.regression_id, "attempt-3", 3),
            ),
            frozenset(),
            frozenset(),
        )
