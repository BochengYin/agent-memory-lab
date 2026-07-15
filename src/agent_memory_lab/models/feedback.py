"""Typed information that may cross the private-to-Agent feedback seam."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import final


class FeedbackPolicy(str, Enum):
    SANITIZED_FAILURE_FEEDBACK = "sanitized_failure_feedback"


@final
@dataclass(frozen=True)
class PublicFeedback:
    """A deliberately narrow projection with no field for private test details."""

    source_attempt_id: str
    task_position: int
    task_passed: bool
    visible_failure_count: int

    def __post_init__(self) -> None:
        if type(self.source_attempt_id) is not str or not self.source_attempt_id:
            raise ValueError("source_attempt_id must be a non-empty string")
        if (
            isinstance(self.task_position, bool)
            or not isinstance(self.task_position, int)
            or self.task_position <= 0
        ):
            raise ValueError("task_position must be a positive integer")
        if not isinstance(self.task_passed, bool):
            raise ValueError("task_passed must be a bool")
        if (
            isinstance(self.visible_failure_count, bool)
            or not isinstance(self.visible_failure_count, int)
            or self.visible_failure_count < 0
        ):
            raise ValueError("visible_failure_count must be a non-negative integer")
        if self.task_passed and self.visible_failure_count:
            raise ValueError("passing feedback cannot report visible failures")

    @property
    def rendered_text(self) -> str:
        if self.task_passed:
            return "Evaluation passed."
        noun = "guard" if self.visible_failure_count == 1 else "guards"
        return "Evaluation failed; " f"{self.visible_failure_count} visible {noun} did not pass."
