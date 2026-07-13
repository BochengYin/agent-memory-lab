"""Typed, source-separated behavior regression and recovery evidence."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from agent_memory_lab.models.benchmark import GuardVisibility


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
