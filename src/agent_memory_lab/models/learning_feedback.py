"""Versioned feedback types for evaluation-driven learning.

This module is intentionally outside the frozen production harness source closure.
It exposes behavior-level target/regression verdicts, never private evaluator
identifiers, paths, output, or implementation details.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import final


class EvaluationPartition(str, Enum):
    TARGET = "target"
    REGRESSION = "regression"


class EvaluationPartitionStatus(str, Enum):
    PASS = "pass"
    FAIL = "fail"
    INFRASTRUCTURE_FAILURE = "infrastructure_failure"


@final
@dataclass(frozen=True)
class EvaluationPartitionVerdict:
    partition: EvaluationPartition
    status: EvaluationPartitionStatus

    def __post_init__(self) -> None:
        if type(self.partition) is not EvaluationPartition:
            raise ValueError("partition must be an EvaluationPartition")
        if type(self.status) is not EvaluationPartitionStatus:
            raise ValueError("status must be an EvaluationPartitionStatus")


_TARGET_ACTION_HINT = "Revisit the requested behavior and its edge cases."
_REGRESSION_ACTION_HINT = "Preserve existing behavior while applying the requested change."


@final
@dataclass(frozen=True)
class StructuredDiagnosticFeedback:
    """A fixed-vocabulary projection with no private-detail fields."""

    source_attempt_id: str
    task_position: int
    partition_verdicts: tuple[EvaluationPartitionVerdict, ...]

    def __post_init__(self) -> None:
        if type(self.source_attempt_id) is not str or not self.source_attempt_id:
            raise ValueError("source_attempt_id must be a non-empty string")
        if (
            isinstance(self.task_position, bool)
            or not isinstance(self.task_position, int)
            or self.task_position <= 0
        ):
            raise ValueError("task_position must be a positive integer")
        if type(self.partition_verdicts) is not tuple or any(
            type(verdict) is not EvaluationPartitionVerdict
            for verdict in self.partition_verdicts
        ):
            raise ValueError(
                "partition_verdicts must be a tuple of EvaluationPartitionVerdict values"
            )
        if tuple(verdict.partition for verdict in self.partition_verdicts) != (
            EvaluationPartition.TARGET,
            EvaluationPartition.REGRESSION,
        ):
            raise ValueError(
                "structured feedback requires target then regression partition verdicts"
            )
        if any(
            verdict.status is EvaluationPartitionStatus.INFRASTRUCTURE_FAILURE
            for verdict in self.partition_verdicts
        ):
            raise ValueError("infrastructure failure cannot become structured feedback")

    @property
    def task_passed(self) -> bool:
        return all(
            verdict.status is EvaluationPartitionStatus.PASS
            for verdict in self.partition_verdicts
        )

    @property
    def action_hints(self) -> tuple[str, ...]:
        hints = []
        if self.partition_verdicts[0].status is EvaluationPartitionStatus.FAIL:
            hints.append(_TARGET_ACTION_HINT)
        if self.partition_verdicts[1].status is EvaluationPartitionStatus.FAIL:
            hints.append(_REGRESSION_ACTION_HINT)
        return tuple(hints)

    @property
    def rendered_text(self) -> str:
        if self.task_passed:
            return "Evaluation passed."
        target, regression = self.partition_verdicts
        parts = ["Evaluation failed."]
        if target.status is EvaluationPartitionStatus.PASS:
            parts.append("Target checks passed.")
        else:
            parts.extend(("Target checks did not pass.", _TARGET_ACTION_HINT))
        if regression.status is EvaluationPartitionStatus.PASS:
            parts.append("Regression checks passed.")
        else:
            parts.extend(("Regression checks did not pass.", _REGRESSION_ACTION_HINT))
        return " ".join(parts)
