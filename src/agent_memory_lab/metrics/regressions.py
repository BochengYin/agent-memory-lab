"""Rebuild behavior regressions without mutating or trusting final code state."""

from __future__ import annotations

from agent_memory_lab.models.benchmark import (
    AuthoritativeGuardDescriptor,
    ExpectedEvaluationPhase,
    FlakyPolicy,
    GuardRole,
)
from agent_memory_lab.models.evaluation import (
    EvaluationAttribution,
    EvaluationPhase,
    EvaluationSnapshot,
    TestObservation,
    TestOutcome,
)
from agent_memory_lab.models.regressions import (
    BehaviorRegression,
    RegressionKind,
    RegressionRecovery,
    RegressionTimeline,
)


def derive_regression_timeline(
    *,
    guards: tuple[AuthoritativeGuardDescriptor, ...],
    snapshots: tuple[EvaluationSnapshot, ...],
) -> RegressionTimeline:
    """Derive immutable transitions from stable harness-owned guard observations."""

    _validate_snapshot_sequence(snapshots)
    relevant_guards = tuple(
        guard
        for guard in guards
        if guard.flaky_policy is FlakyPolicy.STABLE
        and guard.role in {GuardRole.REGRESSION, GuardRole.BOTH}
    )
    observations_by_snapshot = {
        snapshot.snapshot_id: {
            observation.test_id: observation for observation in snapshot.observations
        }
        for snapshot in snapshots
    }
    coverage_incomplete = {
        guard.guard_id
        for snapshot in snapshots
        for guard in relevant_guards
        if _runs_in(guard, snapshot.phase)
        and _coverage_missing_or_not_run(
            observations_by_snapshot[snapshot.snapshot_id].get(guard.guard_id)
        )
    }
    regressions: list[BehaviorRegression] = []
    recoveries: list[RegressionRecovery] = []
    open_by_guard: dict[str, BehaviorRegression] = {}

    for before, after in zip(snapshots, snapshots[1:], strict=False):
        kind = _transition_kind(before, after)
        if kind is None:
            continue
        before_observations = observations_by_snapshot[before.snapshot_id]
        after_observations = observations_by_snapshot[after.snapshot_id]
        for guard in relevant_guards:
            previous = before_observations.get(guard.guard_id)
            current = after_observations.get(guard.guard_id)
            if previous is None or current is None:
                continue
            open_regression = open_by_guard.get(guard.guard_id)
            if (
                kind is RegressionKind.NEW_ATTEMPT
                and open_regression is not None
                and current.outcome is TestOutcome.PASS
            ):
                if after.attempt_number is None:
                    raise ValueError("NewAttemptRegression recovery requires an Attempt snapshot")
                recoveries.append(
                    RegressionRecovery(
                        regression_id=open_regression.regression_id,
                        recovered_in_snapshot_id=after.snapshot_id,
                        recovered_at_attempt=after.attempt_number,
                    )
                )
                del open_by_guard[guard.guard_id]
                continue
            if not _is_new_regression(previous, current):
                continue
            regression = BehaviorRegression(
                regression_id=(
                    f"task-{after.task_position}:{guard.guard_id}:"
                    f"{kind.value}:{after.snapshot_id}"
                ),
                task_position=after.task_position,
                guard_id=guard.guard_id,
                visibility=guard.visibility,
                kind=kind,
                before_snapshot_id=before.snapshot_id,
                after_snapshot_id=after.snapshot_id,
                introduced_at_attempt=after.attempt_number,
            )
            regressions.append(regression)
            if kind is RegressionKind.NEW_ATTEMPT:
                open_by_guard[guard.guard_id] = regression

    return RegressionTimeline(
        regressions=tuple(regressions),
        recoveries=tuple(recoveries),
        open_regression_ids=frozenset(
            regression.regression_id for regression in open_by_guard.values()
        ),
        coverage_incomplete_guard_ids=frozenset(coverage_incomplete),
    )


def _transition_kind(
    before: EvaluationSnapshot, after: EvaluationSnapshot
) -> RegressionKind | None:
    if before.phase is EvaluationPhase.PRE_SETUP and after.phase is EvaluationPhase.TASK_ENTRY:
        return RegressionKind.SETUP
    if after.phase is EvaluationPhase.ATTEMPT and before.phase in {
        EvaluationPhase.TASK_ENTRY,
        EvaluationPhase.ATTEMPT,
    }:
        return RegressionKind.NEW_ATTEMPT
    return None


def _is_new_regression(previous: TestObservation, current: TestObservation) -> bool:
    return (
        previous.outcome is TestOutcome.PASS
        and current.outcome not in {TestOutcome.PASS, TestOutcome.NOT_RUN}
        and current.attribution is EvaluationAttribution.CANDIDATE
    )


def _coverage_missing_or_not_run(observation: TestObservation | None) -> bool:
    return observation is None or observation.outcome is TestOutcome.NOT_RUN


def _runs_in(guard: AuthoritativeGuardDescriptor, phase: EvaluationPhase) -> bool:
    return guard.expected_phase is ExpectedEvaluationPhase.ALL_SNAPSHOTS or (
        guard.expected_phase.value == phase.value
    )


def _validate_snapshot_sequence(snapshots: tuple[EvaluationSnapshot, ...]) -> None:
    if not snapshots:
        raise ValueError("regression timeline requires at least one snapshot")
    positions = {snapshot.task_position for snapshot in snapshots}
    if len(positions) != 1:
        raise ValueError("one regression timeline cannot mix CodingTask positions")
    snapshot_ids = [snapshot.snapshot_id for snapshot in snapshots]
    if len(snapshot_ids) != len(set(snapshot_ids)):
        raise ValueError("snapshot ids must be unique")
    if snapshots[0].phase is not EvaluationPhase.PRE_SETUP:
        raise ValueError("regression timeline must start with PreSetupEvaluation")
    if len(snapshots) >= 2 and snapshots[1].phase is not EvaluationPhase.TASK_ENTRY:
        raise ValueError("TaskEntryEvaluation must follow PreSetupEvaluation")
    for attempt_number, snapshot in enumerate(snapshots[2:], start=1):
        if (
            snapshot.phase is not EvaluationPhase.ATTEMPT
            or snapshot.attempt_number != attempt_number
        ):
            raise ValueError("Attempt snapshots must be consecutive from one")
