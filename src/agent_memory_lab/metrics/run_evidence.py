"""Derive compact aggregate inputs from sealed authoritative snapshot records."""

from __future__ import annotations

from agent_memory_lab.metrics.regressions import (
    derive_regression_timeline,
    derive_scenario_regression_ledger_from_run_records,
)
from agent_memory_lab.models.benchmark import (
    AuthoritativeGuardDescriptor,
    ExpectedEvaluationPhase,
    FlakyPolicy,
    GuardRole,
    GuardVisibility,
    RepositoryScenario,
)
from agent_memory_lab.models.evaluation import (
    EvaluationExecutionResult,
    EvaluationPhase,
    EvaluationSnapshot,
    TestOutcome,
)
from agent_memory_lab.models.metrics import (
    RegressionComparisonEvidence,
    RegressionComparisonKind,
    RegressionEpisodeEvidence,
    RegressionEpisodeOutcome,
    RunRegressionEvidence,
)
from agent_memory_lab.models.regressions import (
    RegressionEpisodeClosureReason,
    ScenarioRegressionLedger,
)
from agent_memory_lab.models.run_records import (
    AttemptRecord,
    PartialAttemptRecord,
    PositionReached,
    RunRecordEnvelope,
)


def derive_run_regression_evidence(
    scenario: RepositoryScenario,
    records: tuple[RunRecordEnvelope, ...],
) -> RunRegressionEvidence:
    """Reduce snapshots while preserving source opportunities and coverage gaps."""

    _validate_partial_attempts_are_terminal(records)
    ledger = derive_scenario_regression_ledger_from_run_records(
        code_state_policy=scenario.code_state_policy,
        guards=scenario.authoritative_guards,
        records=records,
    )
    snapshots_by_position: dict[int, list[EvaluationSnapshot]] = {}
    for envelope in records:
        payload = envelope.payload
        evaluation = (
            payload.evaluation
            if isinstance(payload, AttemptRecord)
            else payload if isinstance(payload, EvaluationExecutionResult) else None
        )
        if evaluation is not None:
            snapshots_by_position.setdefault(evaluation.snapshot.task_position, []).append(
                evaluation.snapshot
            )

    comparisons: list[RegressionComparisonEvidence] = []
    coverage_incomplete_guard_ids = {gap.guard_id for gap in ledger.coverage_incomplete_guards}
    for task_position, snapshots in snapshots_by_position.items():
        guards = tuple(
            guard
            for guard in scenario.guards_for_task(task_position)
            if _is_regression_guard(guard)
        )
        if not snapshots:
            continue
        timeline = derive_regression_timeline(
            guards=guards,
            snapshots=tuple(snapshots),
        )
        coverage_incomplete_guard_ids.update(timeline.coverage_incomplete_guard_ids)
        regressions_by_after_snapshot: dict[str, set[GuardVisibility]] = {}
        for regression in timeline.regressions:
            regressions_by_after_snapshot.setdefault(
                regression.after_snapshot_id,
                set(),
            ).add(regression.visibility)

        for before, after in zip(snapshots, snapshots[1:], strict=False):
            kind = _comparison_kind(before, after)
            if kind is None:
                continue
            comparison_guards = tuple(
                guard
                for guard in guards
                if _runs_in(guard, before.phase) and _runs_in(guard, after.phase)
            )
            required_partitions = frozenset(guard.visibility for guard in comparison_guards)
            if not required_partitions:
                continue
            comparable_partitions = frozenset(
                visibility
                for visibility in required_partitions
                if _partition_is_comparable(
                    visibility,
                    comparison_guards,
                    before,
                    after,
                )
            )
            introduced = frozenset(
                visibility
                for visibility in regressions_by_after_snapshot.get(
                    after.snapshot_id,
                    set(),
                )
                if visibility in comparable_partitions
            )
            comparisons.append(
                RegressionComparisonEvidence(
                    kind=kind,
                    task_position=task_position,
                    attempt_number=after.attempt_number,
                    required_partitions=required_partitions,
                    comparable_partitions=comparable_partitions,
                    introduced_partitions=introduced,
                )
            )

    episode_evidence = _derive_episode_evidence(ledger, records)
    return RunRegressionEvidence(
        comparisons=tuple(comparisons),
        coverage_incomplete_guard_ids=tuple(sorted(coverage_incomplete_guard_ids)),
        persistent_visible_count=sum(
            episode.visibility is GuardVisibility.VISIBLE
            and episode.outcome
            in {
                RegressionEpisodeOutcome.PERSISTENT,
                RegressionEpisodeOutcome.RECOVERY_UNKNOWN,
            }
            for episode in episode_evidence
        ),
        persistent_hidden_count=sum(
            episode.visibility is GuardVisibility.HIDDEN
            and episode.outcome
            in {
                RegressionEpisodeOutcome.PERSISTENT,
                RegressionEpisodeOutcome.RECOVERY_UNKNOWN,
            }
            for episode in episode_evidence
        ),
        episodes=episode_evidence,
    )


def _derive_episode_evidence(
    ledger: ScenarioRegressionLedger,
    records: tuple[RunRecordEnvelope, ...],
) -> tuple[RegressionEpisodeEvidence, ...]:
    snapshot_sequence_by_id: dict[str, int] = {}
    attempt_record_sequences: list[int] = []
    for envelope in records:
        payload = envelope.payload
        evaluation = (
            payload.evaluation
            if isinstance(payload, AttemptRecord)
            else payload if isinstance(payload, EvaluationExecutionResult) else None
        )
        if evaluation is not None:
            snapshot_id = evaluation.snapshot.snapshot_id
            if snapshot_id in snapshot_sequence_by_id:
                raise ValueError("snapshot ids must be unique across run records")
            snapshot_sequence_by_id[snapshot_id] = envelope.sequence_number
        if isinstance(payload, AttemptRecord):
            attempt_record_sequences.append(envelope.sequence_number)

    recoveries_by_id = {recovery.episode_id: recovery for recovery in ledger.recoveries}
    closures_by_id = {closure.episode_id: closure for closure in ledger.closures}
    result: list[RegressionEpisodeEvidence] = []
    for episode in ledger.episodes:
        recovery = recoveries_by_id.get(episode.episode_id)
        closure = closures_by_id.get(episode.episode_id)
        recovery_attempts: int | None = None
        if recovery is not None:
            outcome = RegressionEpisodeOutcome.RECOVERED
            opening_sequence = _snapshot_sequence(
                snapshot_sequence_by_id,
                episode.opened_in_snapshot_id,
            )
            recovery_sequence = _snapshot_sequence(
                snapshot_sequence_by_id,
                recovery.recovered_in_snapshot_id,
            )
            recovery_attempts = sum(
                opening_sequence < sequence_number <= recovery_sequence
                for sequence_number in attempt_record_sequences
            )
        elif closure is not None:
            outcome = (
                RegressionEpisodeOutcome.RESET_BOUNDARY
                if closure.reason is RegressionEpisodeClosureReason.RESET_BOUNDARY
                else RegressionEpisodeOutcome.GUARD_RETIRED
            )
        elif episode.episode_id in ledger.recovery_unknown_episode_ids:
            outcome = RegressionEpisodeOutcome.RECOVERY_UNKNOWN
        else:
            outcome = RegressionEpisodeOutcome.PERSISTENT
        result.append(
            RegressionEpisodeEvidence(
                episode_id=episode.episode_id,
                visibility=episode.visibility,
                outcome=outcome,
                recovery_attempts=recovery_attempts,
            )
        )
    return tuple(result)


def _validate_partial_attempts_are_terminal(
    records: tuple[RunRecordEnvelope, ...],
) -> None:
    for index, envelope in enumerate(records):
        if not isinstance(envelope.payload, PartialAttemptRecord):
            continue
        if any(
            isinstance(
                later.payload,
                (
                    AttemptRecord,
                    PartialAttemptRecord,
                    EvaluationExecutionResult,
                    PositionReached,
                ),
            )
            for later in records[index + 1 :]
        ):
            raise ValueError(
                "PartialAttemptRecord is terminal and cannot precede later "
                "Attempt or recovery evidence"
            )


def _snapshot_sequence(
    snapshot_sequence_by_id: dict[str, int],
    snapshot_id: str,
) -> int:
    try:
        return snapshot_sequence_by_id[snapshot_id]
    except KeyError as error:
        raise ValueError(
            f"regression episode references unrecorded snapshot: {snapshot_id}"
        ) from error


def _comparison_kind(
    before: EvaluationSnapshot,
    after: EvaluationSnapshot,
) -> RegressionComparisonKind | None:
    if before.phase is EvaluationPhase.PRE_SETUP and after.phase is EvaluationPhase.TASK_ENTRY:
        return RegressionComparisonKind.SETUP
    if after.phase is EvaluationPhase.ATTEMPT and before.phase in {
        EvaluationPhase.TASK_ENTRY,
        EvaluationPhase.ATTEMPT,
    }:
        return RegressionComparisonKind.ATTEMPT
    return None


def _partition_is_comparable(
    visibility: GuardVisibility,
    guards: tuple[AuthoritativeGuardDescriptor, ...],
    before: EvaluationSnapshot,
    after: EvaluationSnapshot,
) -> bool:
    guard_ids = {guard.guard_id for guard in guards if guard.visibility is visibility}
    before_observations = {observation.test_id: observation for observation in before.observations}
    after_observations = {observation.test_id: observation for observation in after.observations}
    return bool(guard_ids) and all(
        guard_id in before_observations
        and guard_id in after_observations
        and before_observations[guard_id].outcome is not TestOutcome.NOT_RUN
        and after_observations[guard_id].outcome is not TestOutcome.NOT_RUN
        for guard_id in guard_ids
    )


def _is_regression_guard(guard: AuthoritativeGuardDescriptor) -> bool:
    return guard.flaky_policy is FlakyPolicy.STABLE and guard.role in {
        GuardRole.REGRESSION,
        GuardRole.BOTH,
    }


def _runs_in(
    guard: AuthoritativeGuardDescriptor,
    phase: EvaluationPhase,
) -> bool:
    return guard.expected_phase is ExpectedEvaluationPhase.ALL_SNAPSHOTS or (
        guard.expected_phase.value == phase.value
    )
