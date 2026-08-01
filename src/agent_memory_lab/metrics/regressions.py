"""Rebuild behavior regressions without mutating or trusting final code state."""

from __future__ import annotations

from agent_memory_lab.models.benchmark import (
    AuthoritativeGuardDescriptor,
    CodeStatePolicy,
    ExpectedEvaluationPhase,
    FlakyPolicy,
    GuardRole,
)
from agent_memory_lab.models.evaluation import (
    EvaluationAttribution,
    EvaluationExecutionResult,
    EvaluationPhase,
    EvaluationSnapshot,
    TestObservation,
    TestOutcome,
)
from agent_memory_lab.models.regressions import (
    BehaviorRegression,
    CodingTaskRegressionEvidence,
    RegressionCoverageGap,
    RegressionEpisode,
    RegressionEpisodeClosure,
    RegressionEpisodeClosureReason,
    RegressionEpisodeRecovery,
    RegressionKind,
    RegressionRecovery,
    RegressionTimeline,
    ScenarioRegressionLedger,
)
from agent_memory_lab.models.run_records import (
    AttemptRecord,
    PositionReached,
    PositionSealed,
    RunRecordEnvelope,
)


def derive_regression_timeline(
    *,
    guards: tuple[AuthoritativeGuardDescriptor, ...],
    snapshots: tuple[EvaluationSnapshot, ...],
) -> RegressionTimeline:
    """Derive immutable transitions from stable harness-owned guard observations."""

    if any(
        observation.partition is not None
        for snapshot in snapshots
        for observation in snapshot.observations
    ):
        raise ValueError(
            "partitioned learning snapshots require the learning-v1 reducer"
        )
    _validate_snapshot_sequence(snapshots)
    relevant_guards = _relevant_regression_guards(guards)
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


def derive_scenario_regression_ledger(
    *,
    code_state_policy: CodeStatePolicy,
    task_evidence: tuple[CodingTaskRegressionEvidence, ...],
) -> ScenarioRegressionLedger:
    """Reduce task-local snapshots into cross-CodingTask regression episodes.

    Task-local ``BehaviorRegression`` attribution remains authoritative for opening an
    episode. The scenario reducer only carries candidate-caused NewAttemptRegression
    episodes across task boundaries and records how those episodes terminate.
    """

    if not isinstance(code_state_policy, CodeStatePolicy):
        raise ValueError("code_state_policy must be a CodeStatePolicy")
    _validate_scenario_evidence(task_evidence)

    episodes: list[RegressionEpisode] = []
    recoveries: list[RegressionEpisodeRecovery] = []
    closures: list[RegressionEpisodeClosure] = []
    open_by_guard: dict[str, RegressionEpisode] = {}
    recovery_unknown_ids: set[str] = set()
    coverage_gaps_by_guard: dict[str, RegressionCoverageGap] = {}

    for task_index, evidence in enumerate(task_evidence):
        active_by_guard = {guard.guard_id: guard for guard in evidence.active_guards}
        if task_index:
            for guard_id in tuple(open_by_guard):
                if guard_id not in active_by_guard:
                    episode = open_by_guard.pop(guard_id)
                    closures.append(
                        RegressionEpisodeClosure(
                            episode_id=episode.episode_id,
                            closed_at_task_position=evidence.task_position,
                            reason=RegressionEpisodeClosureReason.GUARD_RETIRED,
                        )
                    )
                    recovery_unknown_ids.discard(episode.episode_id)
            if code_state_policy is CodeStatePolicy.RESET:
                for guard_id, episode in tuple(open_by_guard.items()):
                    closures.append(
                        RegressionEpisodeClosure(
                            episode_id=episode.episode_id,
                            closed_at_task_position=evidence.task_position,
                            reason=RegressionEpisodeClosureReason.RESET_BOUNDARY,
                        )
                    )
                    del open_by_guard[guard_id]
                    recovery_unknown_ids.discard(episode.episode_id)

        if not evidence.snapshots:
            for guard in _relevant_regression_guards(evidence.active_guards):
                coverage_gaps_by_guard.setdefault(
                    guard.guard_id,
                    RegressionCoverageGap(
                        guard_id=guard.guard_id,
                        visibility=guard.visibility,
                    ),
                )
                episode = open_by_guard.get(guard.guard_id)
                if episode is not None:
                    recovery_unknown_ids.add(episode.episode_id)
            continue

        task_timeline = derive_regression_timeline(
            guards=evidence.active_guards,
            snapshots=evidence.snapshots,
        )
        for guard_id in task_timeline.coverage_incomplete_guard_ids:
            descriptor = active_by_guard[guard_id]
            coverage_gaps_by_guard.setdefault(
                guard_id,
                RegressionCoverageGap(
                    guard_id=guard_id,
                    visibility=descriptor.visibility,
                ),
            )
        task_entry_snapshot_missing = not any(
            snapshot.phase is EvaluationPhase.TASK_ENTRY for snapshot in evidence.snapshots
        )
        missing_task_entry_guard_ids = {
            guard.guard_id
            for guard in _relevant_regression_guards(evidence.active_guards)
            if task_entry_snapshot_missing and _runs_in(guard, EvaluationPhase.TASK_ENTRY)
        }
        for guard_id in missing_task_entry_guard_ids:
            descriptor = active_by_guard[guard_id]
            coverage_gaps_by_guard.setdefault(
                guard_id,
                RegressionCoverageGap(
                    guard_id=guard_id,
                    visibility=descriptor.visibility,
                ),
            )
        openings_by_snapshot: dict[str, list[BehaviorRegression]] = {}
        for regression in task_timeline.regressions:
            if regression.kind is RegressionKind.NEW_ATTEMPT:
                openings_by_snapshot.setdefault(regression.after_snapshot_id, []).append(regression)

        for snapshot in evidence.snapshots:
            observations = {
                observation.test_id: observation for observation in snapshot.observations
            }
            for guard_id, episode in tuple(open_by_guard.items()):
                descriptor = active_by_guard[guard_id]
                if not _runs_in(descriptor, snapshot.phase):
                    continue
                current = observations.get(guard_id)
                if _coverage_missing_or_not_run(current):
                    recovery_unknown_ids.add(episode.episode_id)
                    coverage_gaps_by_guard.setdefault(
                        guard_id,
                        RegressionCoverageGap(
                            guard_id=guard_id,
                            visibility=descriptor.visibility,
                        ),
                    )
                elif current is not None and current.outcome is TestOutcome.PASS:
                    recoveries.append(
                        RegressionEpisodeRecovery(
                            episode_id=episode.episode_id,
                            recovered_in_task_position=evidence.task_position,
                            recovered_in_snapshot_id=snapshot.snapshot_id,
                            recovered_at_attempt=snapshot.attempt_number,
                        )
                    )
                    del open_by_guard[guard_id]
                    recovery_unknown_ids.discard(episode.episode_id)

            for regression in openings_by_snapshot.get(snapshot.snapshot_id, ()):
                if regression.guard_id in open_by_guard:
                    continue
                if regression.introduced_at_attempt is None:
                    raise ValueError("NewAttemptRegression must identify its opening Attempt")
                episode = RegressionEpisode(
                    episode_id=f"episode:{regression.regression_id}",
                    opening_regression_id=regression.regression_id,
                    guard_id=regression.guard_id,
                    visibility=regression.visibility,
                    opened_in_task_position=regression.task_position,
                    opened_in_snapshot_id=regression.after_snapshot_id,
                    opened_at_attempt=regression.introduced_at_attempt,
                )
                episodes.append(episode)
                open_by_guard[regression.guard_id] = episode

        for guard_id in missing_task_entry_guard_ids:
            episode = open_by_guard.get(guard_id)
            if episode is not None:
                recovery_unknown_ids.add(episode.episode_id)

    return ScenarioRegressionLedger(
        episodes=tuple(episodes),
        recoveries=tuple(recoveries),
        closures=tuple(closures),
        open_episode_ids=frozenset(episode.episode_id for episode in open_by_guard.values()),
        recovery_unknown_episode_ids=frozenset(recovery_unknown_ids),
        coverage_incomplete_guards=tuple(
            sorted(
                coverage_gaps_by_guard.values(),
                key=lambda gap: (gap.visibility.value, gap.guard_id),
            )
        ),
    )


def derive_scenario_regression_ledger_from_run_records(
    *,
    code_state_policy: CodeStatePolicy,
    guards: tuple[AuthoritativeGuardDescriptor, ...],
    records: tuple[RunRecordEnvelope, ...],
) -> ScenarioRegressionLedger:
    """Rebuild the run-level ledger from position-sealed append-only evidence."""

    task_evidence = _sealed_task_regression_evidence(records=records, guards=guards)
    return derive_scenario_regression_ledger(
        code_state_policy=code_state_policy,
        task_evidence=task_evidence,
    )


def _sealed_task_regression_evidence(
    *,
    records: tuple[RunRecordEnvelope, ...],
    guards: tuple[AuthoritativeGuardDescriptor, ...],
) -> tuple[CodingTaskRegressionEvidence, ...]:
    if not isinstance(records, tuple) or any(
        not isinstance(record, RunRecordEnvelope) for record in records
    ):
        raise ValueError("records must contain RunRecordEnvelope values")
    sequence_numbers = [record.sequence_number for record in records]
    if sequence_numbers != list(range(1, len(records) + 1)):
        raise ValueError("run record sequence numbers must be consecutive from one")

    snapshots_by_position: dict[int, list[EvaluationSnapshot]] = {}
    sealed_positions: set[int] = set()
    for record in records:
        payload = record.payload
        if isinstance(payload, PositionReached):
            position = payload.task_position
            if record.task_position != position:
                raise ValueError("PositionReached envelope position does not match its payload")
            if position != len(snapshots_by_position) + 1:
                raise ValueError("PositionReached markers must be consecutive from one")
            if any(prior not in sealed_positions for prior in snapshots_by_position):
                raise ValueError("a new position cannot be reached before its predecessor seals")
            snapshots_by_position[position] = []
            continue
        if isinstance(payload, PositionSealed):
            position = payload.task_position
            if record.task_position != position:
                raise ValueError("PositionSealed envelope position does not match its payload")
            if position not in snapshots_by_position:
                raise ValueError("PositionSealed requires a prior PositionReached marker")
            if position in sealed_positions:
                raise ValueError("a reached position can be sealed only once")
            sealed_positions.add(position)
            continue

        evaluation = (
            payload.evaluation
            if isinstance(payload, AttemptRecord)
            else payload if isinstance(payload, EvaluationExecutionResult) else None
        )
        if evaluation is None:
            continue
        snapshot = evaluation.snapshot
        position = snapshot.task_position
        if record.task_position != position:
            raise ValueError("evaluation envelope position does not match its snapshot")
        if position not in snapshots_by_position:
            raise ValueError("evaluation evidence requires a prior PositionReached marker")
        if position in sealed_positions:
            raise ValueError("evaluation evidence cannot follow PositionSealed")
        snapshots_by_position[position].append(snapshot)

    unsealed_positions = set(snapshots_by_position).difference(sealed_positions)
    if unsealed_positions:
        positions = ", ".join(str(position) for position in sorted(unsealed_positions))
        raise ValueError(f"reached position is not sealed: {positions}")

    return tuple(
        CodingTaskRegressionEvidence(
            task_position=position,
            active_guards=tuple(guard for guard in guards if guard.is_active_for_task(position)),
            snapshots=tuple(snapshots_by_position[position]),
        )
        for position in snapshots_by_position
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


def _relevant_regression_guards(
    guards: tuple[AuthoritativeGuardDescriptor, ...],
) -> tuple[AuthoritativeGuardDescriptor, ...]:
    return tuple(
        guard
        for guard in guards
        if guard.flaky_policy is FlakyPolicy.STABLE
        and guard.role in {GuardRole.REGRESSION, GuardRole.BOTH}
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


def _validate_scenario_evidence(
    task_evidence: tuple[CodingTaskRegressionEvidence, ...],
) -> None:
    if not isinstance(task_evidence, tuple) or any(
        not isinstance(evidence, CodingTaskRegressionEvidence) for evidence in task_evidence
    ):
        raise ValueError("task_evidence must contain CodingTaskRegressionEvidence")
    positions = [evidence.task_position for evidence in task_evidence]
    if positions != list(range(1, len(task_evidence) + 1)):
        raise ValueError("CodingTask positions must be consecutive from one")

    snapshot_ids = [
        snapshot.snapshot_id for evidence in task_evidence for snapshot in evidence.snapshots
    ]
    if len(snapshot_ids) != len(set(snapshot_ids)):
        raise ValueError("snapshot ids must be unique across the RepositoryScenario")

    descriptors_by_guard: dict[str, AuthoritativeGuardDescriptor] = {}
    retired_guard_ids: set[str] = set()
    previous_active_guard_ids: set[str] = set()
    for task_index, evidence in enumerate(task_evidence):
        active_by_guard = {guard.guard_id: guard for guard in evidence.active_guards}
        active_guard_ids = set(active_by_guard)
        if active_guard_ids.intersection(retired_guard_ids):
            raise ValueError("a RepositoryScenario cannot reactivate retired guard identities")
        if task_index:
            retired_guard_ids.update(previous_active_guard_ids.difference(active_guard_ids))
        for guard_id, descriptor in active_by_guard.items():
            previous_descriptor = descriptors_by_guard.setdefault(guard_id, descriptor)
            if descriptor != previous_descriptor:
                raise ValueError("one guard identity cannot change descriptor across CodingTasks")
        for snapshot in evidence.snapshots:
            for observation in snapshot.observations:
                descriptor = active_by_guard.get(observation.test_id)
                if descriptor is None:
                    raise ValueError("snapshot observations must reference active guards")
                if observation.visibility is not descriptor.visibility:
                    raise ValueError("observation visibility must match its active guard")
        previous_active_guard_ids = active_guard_ids
