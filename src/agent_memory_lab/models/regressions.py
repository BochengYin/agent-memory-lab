"""Typed, source-separated behavior regression and recovery evidence."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from agent_memory_lab.models.benchmark import (
    AuthoritativeGuardDescriptor,
    GuardVisibility,
)
from agent_memory_lab.models.evaluation import EvaluationSnapshot


class RegressionKind(str, Enum):
    SETUP = "setup"
    NEW_ATTEMPT = "new_attempt"


@dataclass(frozen=True)
class BehaviorRegression:
    regression_id: str
    task_position: int
    guard_id: str
    visibility: GuardVisibility
    kind: RegressionKind
    before_snapshot_id: str
    after_snapshot_id: str
    introduced_at_attempt: int | None

    def __post_init__(self) -> None:
        if not self.regression_id:
            raise ValueError("regression_id must not be empty")
        if isinstance(self.task_position, bool) or self.task_position <= 0:
            raise ValueError("task_position must be positive")
        if not self.guard_id:
            raise ValueError("guard_id must not be empty")
        if not self.before_snapshot_id or not self.after_snapshot_id:
            raise ValueError("regression snapshot ids must not be empty")
        if self.before_snapshot_id == self.after_snapshot_id:
            raise ValueError("regression requires two different snapshots")
        if self.kind is RegressionKind.SETUP:
            if self.introduced_at_attempt is not None:
                raise ValueError("SetupRegression cannot have an introduced Attempt")
        elif (
            isinstance(self.introduced_at_attempt, bool)
            or self.introduced_at_attempt is None
            or self.introduced_at_attempt <= 0
        ):
            raise ValueError("NewAttemptRegression requires a positive introduced Attempt")


@dataclass(frozen=True)
class RegressionRecovery:
    regression_id: str
    recovered_in_snapshot_id: str
    recovered_at_attempt: int

    def __post_init__(self) -> None:
        if not self.regression_id:
            raise ValueError("regression_id must not be empty")
        if not self.recovered_in_snapshot_id:
            raise ValueError("recovery snapshot id must not be empty")
        if isinstance(self.recovered_at_attempt, bool) or self.recovered_at_attempt <= 0:
            raise ValueError("recovered_at_attempt must be positive")


@dataclass(frozen=True)
class RegressionTimeline:
    regressions: tuple[BehaviorRegression, ...]
    recoveries: tuple[RegressionRecovery, ...]
    open_regression_ids: frozenset[str]
    coverage_incomplete_guard_ids: frozenset[str]

    def __post_init__(self) -> None:
        regression_ids = [regression.regression_id for regression in self.regressions]
        if len(regression_ids) != len(set(regression_ids)):
            raise ValueError("regression ids must be unique")
        regressions_by_id = {
            regression.regression_id: regression for regression in self.regressions
        }
        recovery_ids = [recovery.regression_id for recovery in self.recoveries]
        if len(recovery_ids) != len(set(recovery_ids)):
            raise ValueError("recovery regression ids must be unique")
        for recovery in self.recoveries:
            regression = regressions_by_id.get(recovery.regression_id)
            if regression is None:
                raise ValueError("recovery references an unknown regression")
            if regression.kind is not RegressionKind.NEW_ATTEMPT:
                raise ValueError("only NewAttemptRegression can recover")
            if recovery.recovered_at_attempt <= regression.introduced_at_attempt:
                raise ValueError("recovery must occur after the introducing Attempt")
        unknown_open_ids = self.open_regression_ids.difference(regressions_by_id)
        if unknown_open_ids:
            raise ValueError("open set references an unknown regression")
        if any(
            regressions_by_id[regression_id].kind is not RegressionKind.NEW_ATTEMPT
            for regression_id in self.open_regression_ids
        ):
            raise ValueError("only NewAttemptRegression can remain open")
        recovered_ids = {recovery.regression_id for recovery in self.recoveries}
        if recovered_ids.intersection(self.open_regression_ids):
            raise ValueError("a regression cannot be both recovered and open")
        expected_open_ids = {
            regression.regression_id
            for regression in self.regressions
            if regression.kind is RegressionKind.NEW_ATTEMPT
        }.difference(recovered_ids)
        if self.open_regression_ids != expected_open_ids:
            raise ValueError(
                "open regression ids must be exactly the unrecovered NewAttemptRegressions"
            )


@dataclass(frozen=True)
class CodingTaskRegressionEvidence:
    """One reached CodingTask's ordered snapshots and active guard contract.

    A sealed position may have no snapshots when execution aborts before evaluation.
    """

    task_position: int
    active_guards: tuple[AuthoritativeGuardDescriptor, ...]
    snapshots: tuple[EvaluationSnapshot, ...]

    def __post_init__(self) -> None:
        if (
            isinstance(self.task_position, bool)
            or not isinstance(self.task_position, int)
            or self.task_position <= 0
        ):
            raise ValueError("task_position must be positive")
        guard_ids = [guard.guard_id for guard in self.active_guards]
        if len(guard_ids) != len(set(guard_ids)):
            raise ValueError("active guard ids must be unique within a CodingTask")
        if any(snapshot.task_position != self.task_position for snapshot in self.snapshots):
            raise ValueError("snapshot task_position must match its CodingTask evidence")
        snapshot_ids = [snapshot.snapshot_id for snapshot in self.snapshots]
        if len(snapshot_ids) != len(set(snapshot_ids)):
            raise ValueError("snapshot ids must be unique within a CodingTask")


class RegressionEpisodeClosureReason(str, Enum):
    RESET_BOUNDARY = "reset_boundary"
    GUARD_RETIRED = "guard_retired"


@dataclass(frozen=True)
class RegressionEpisode:
    """A candidate-caused NewAttemptRegression tracked beyond one CodingTask."""

    episode_id: str
    opening_regression_id: str
    guard_id: str
    visibility: GuardVisibility
    opened_in_task_position: int
    opened_in_snapshot_id: str
    opened_at_attempt: int

    def __post_init__(self) -> None:
        for field_name in (
            "episode_id",
            "opening_regression_id",
            "guard_id",
            "opened_in_snapshot_id",
        ):
            if not isinstance(getattr(self, field_name), str) or not getattr(self, field_name):
                raise ValueError(f"{field_name} must be a non-empty string")
        if not isinstance(self.visibility, GuardVisibility):
            raise ValueError("visibility must be a GuardVisibility")
        if (
            isinstance(self.opened_in_task_position, bool)
            or not isinstance(self.opened_in_task_position, int)
            or self.opened_in_task_position <= 0
        ):
            raise ValueError("opened_in_task_position must be positive")
        if (
            isinstance(self.opened_at_attempt, bool)
            or not isinstance(self.opened_at_attempt, int)
            or self.opened_at_attempt <= 0
        ):
            raise ValueError("opened_at_attempt must be positive")


@dataclass(frozen=True)
class RegressionEpisodeRecovery:
    episode_id: str
    recovered_in_task_position: int
    recovered_in_snapshot_id: str
    recovered_at_attempt: int | None

    def __post_init__(self) -> None:
        if not isinstance(self.episode_id, str) or not self.episode_id:
            raise ValueError("episode_id must be a non-empty string")
        if (
            isinstance(self.recovered_in_task_position, bool)
            or not isinstance(self.recovered_in_task_position, int)
            or self.recovered_in_task_position <= 0
        ):
            raise ValueError("recovered_in_task_position must be positive")
        if not isinstance(self.recovered_in_snapshot_id, str) or not self.recovered_in_snapshot_id:
            raise ValueError("recovered_in_snapshot_id must be a non-empty string")
        if self.recovered_at_attempt is not None and (
            isinstance(self.recovered_at_attempt, bool)
            or not isinstance(self.recovered_at_attempt, int)
            or self.recovered_at_attempt <= 0
        ):
            raise ValueError("recovered_at_attempt must be positive when present")


@dataclass(frozen=True)
class RegressionEpisodeClosure:
    episode_id: str
    closed_at_task_position: int
    reason: RegressionEpisodeClosureReason

    def __post_init__(self) -> None:
        if not isinstance(self.episode_id, str) or not self.episode_id:
            raise ValueError("episode_id must be a non-empty string")
        if (
            isinstance(self.closed_at_task_position, bool)
            or not isinstance(self.closed_at_task_position, int)
            or self.closed_at_task_position <= 0
        ):
            raise ValueError("closed_at_task_position must be positive")
        if not isinstance(self.reason, RegressionEpisodeClosureReason):
            raise ValueError("reason must be a RegressionEpisodeClosureReason")


@dataclass(frozen=True)
class RegressionCoverageGap:
    guard_id: str
    visibility: GuardVisibility

    def __post_init__(self) -> None:
        if not isinstance(self.guard_id, str) or not self.guard_id:
            raise ValueError("guard_id must be a non-empty string")
        if not isinstance(self.visibility, GuardVisibility):
            raise ValueError("visibility must be a GuardVisibility")


@dataclass(frozen=True)
class ScenarioRegressionLedger:
    """Immutable run-level episode ledger derived only from recorded snapshots."""

    episodes: tuple[RegressionEpisode, ...]
    recoveries: tuple[RegressionEpisodeRecovery, ...]
    closures: tuple[RegressionEpisodeClosure, ...]
    open_episode_ids: frozenset[str]
    recovery_unknown_episode_ids: frozenset[str]
    coverage_incomplete_guards: tuple[RegressionCoverageGap, ...]

    def __post_init__(self) -> None:
        for name, member_type in (
            ("episodes", RegressionEpisode),
            ("recoveries", RegressionEpisodeRecovery),
            ("closures", RegressionEpisodeClosure),
            ("coverage_incomplete_guards", RegressionCoverageGap),
        ):
            values = getattr(self, name)
            if type(values) is not tuple or any(type(value) is not member_type for value in values):
                raise ValueError(f"{name} must be an immutable tuple of typed evidence")
        for name in ("open_episode_ids", "recovery_unknown_episode_ids"):
            values = getattr(self, name)
            if type(values) is not frozenset or any(
                type(value) is not str or not value for value in values
            ):
                raise ValueError(f"{name} must be a frozenset of non-empty strings")
        episode_ids = [episode.episode_id for episode in self.episodes]
        if len(episode_ids) != len(set(episode_ids)):
            raise ValueError("episode ids must be unique")
        opening_ids = [episode.opening_regression_id for episode in self.episodes]
        if len(opening_ids) != len(set(opening_ids)):
            raise ValueError("opening regression ids must be unique")
        episodes_by_id = {episode.episode_id: episode for episode in self.episodes}

        recovery_ids = [recovery.episode_id for recovery in self.recoveries]
        closure_ids = [closure.episode_id for closure in self.closures]
        if len(recovery_ids) != len(set(recovery_ids)):
            raise ValueError("an episode can recover only once")
        if len(closure_ids) != len(set(closure_ids)):
            raise ValueError("an episode can close only once")
        referenced_ids = set(recovery_ids) | set(closure_ids) | set(self.open_episode_ids)
        unknown_ids = referenced_ids.difference(episodes_by_id)
        if unknown_ids:
            raise ValueError("ledger state references an unknown episode")
        terminal_sets = (set(recovery_ids), set(closure_ids), set(self.open_episode_ids))
        if any(
            left.intersection(right)
            for index, left in enumerate(terminal_sets)
            for right in terminal_sets[index + 1 :]
        ):
            raise ValueError("an episode cannot have more than one terminal state")
        if referenced_ids != set(episodes_by_id):
            raise ValueError("every episode must be recovered, closed, or open")
        if not self.recovery_unknown_episode_ids.issubset(self.open_episode_ids):
            raise ValueError("recovery-unknown episodes must remain open")

        for recovery in self.recoveries:
            episode = episodes_by_id[recovery.episode_id]
            if recovery.recovered_in_task_position < episode.opened_in_task_position:
                raise ValueError("recovery cannot precede its episode")
            if recovery.recovered_in_task_position == episode.opened_in_task_position and (
                recovery.recovered_at_attempt is None
                or recovery.recovered_at_attempt <= episode.opened_at_attempt
            ):
                raise ValueError("same-task recovery must follow the opening Attempt")
        for closure in self.closures:
            episode = episodes_by_id[closure.episode_id]
            if closure.closed_at_task_position <= episode.opened_in_task_position:
                raise ValueError("episode closure must occur at a later CodingTask boundary")

        coverage_guard_ids = [gap.guard_id for gap in self.coverage_incomplete_guards]
        if len(coverage_guard_ids) != len(set(coverage_guard_ids)):
            raise ValueError("coverage-incomplete guards must be unique")
