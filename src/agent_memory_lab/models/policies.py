"""Suite-owned execution policies."""

from dataclasses import dataclass
from enum import Enum

from agent_memory_lab.models.feedback import FeedbackPolicy


class PolicySource(str, Enum):
    SUITE_CANONICAL = "suite_canonical"
    EXPLICIT_OVERRIDE = "explicit_override"


@dataclass(frozen=True)
class AttemptPolicy:
    """Canonical limits for each CodingTask Attempt."""

    max_attempts_per_coding_task: int = 10
    agent_phase_timeout_seconds: int = 7200

    def __post_init__(self) -> None:
        _require_positive("max_attempts_per_coding_task", self.max_attempts_per_coding_task)
        _require_positive("agent_phase_timeout_seconds", self.agent_phase_timeout_seconds)


@dataclass(frozen=True)
class PhaseDeadlinePolicy:
    """Independent safety ceilings for non-Agent lifecycle phases."""

    agent_phase_close_timeout_seconds: int
    memory_setup_timeout_seconds: int
    evaluation_invocation_timeout_seconds: int
    evaluation_phase_timeout_seconds: int
    evaluation_overhead_margin_seconds: int
    finalization_timeout_seconds: int
    memory_cleanup_timeout_seconds: int
    environment_close_timeout_seconds: int

    def __post_init__(self) -> None:
        for name in (
            "agent_phase_close_timeout_seconds",
            "memory_setup_timeout_seconds",
            "evaluation_invocation_timeout_seconds",
            "evaluation_phase_timeout_seconds",
            "evaluation_overhead_margin_seconds",
            "finalization_timeout_seconds",
            "memory_cleanup_timeout_seconds",
            "environment_close_timeout_seconds",
        ):
            _require_positive(name, getattr(self, name))

    def validate_sequential_evaluation(self, required_invocation_count: int) -> None:
        """Prove that the whole evaluation phase can contain all required invocations."""

        _require_positive("required_invocation_count", required_invocation_count)
        minimum_seconds = (
            required_invocation_count * self.evaluation_invocation_timeout_seconds
            + self.evaluation_overhead_margin_seconds
        )
        if self.evaluation_phase_timeout_seconds < minimum_seconds:
            raise ValueError(
                "evaluation_phase_timeout_seconds must be at least "
                f"{minimum_seconds} for {required_invocation_count} sequential invocations"
            )


@dataclass(frozen=True)
class ResolvedPolicies:
    attempt_policy: AttemptPolicy
    phase_deadline_policy: PhaseDeadlinePolicy
    feedback_policy: FeedbackPolicy
    suite_attempt_policy: AttemptPolicy
    suite_phase_deadline_policy: PhaseDeadlinePolicy
    source: PolicySource
    canonical: bool
    comparative: bool

    def __post_init__(self) -> None:
        for field_name, expected_type in (
            ("attempt_policy", AttemptPolicy),
            ("phase_deadline_policy", PhaseDeadlinePolicy),
            ("feedback_policy", FeedbackPolicy),
            ("suite_attempt_policy", AttemptPolicy),
            ("suite_phase_deadline_policy", PhaseDeadlinePolicy),
            ("source", PolicySource),
        ):
            if type(getattr(self, field_name)) is not expected_type:
                raise ValueError(f"{field_name} must be an exact {expected_type.__name__}")
        for field_name in ("canonical", "comparative"):
            if type(getattr(self, field_name)) is not bool:
                raise ValueError(f"{field_name} must be a bool")
        if self.source is PolicySource.SUITE_CANONICAL:
            if not self.canonical or not self.comparative:
                raise ValueError("suite-owned canonical policies must be canonical and comparative")
            if (
                self.attempt_policy != self.suite_attempt_policy
                or self.phase_deadline_policy != self.suite_phase_deadline_policy
            ):
                raise ValueError("canonical policies must equal suite-owned policies")
            return
        if self.canonical or self.comparative:
            raise ValueError("explicit policy override must be noncanonical and noncomparative")


def _require_positive(name: str, value: int) -> None:
    if type(value) is not int or value <= 0:
        raise ValueError(f"{name} must be a positive integer")
