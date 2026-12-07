"""Suite-owned policy models for evaluation-driven learning."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from enum import Enum

from agent_memory_lab.models.learning_validation import require_positive_integer
from agent_memory_lab.models.policies import PhaseDeadlinePolicy, PolicySource

LEARNING_CAPTURE_PROMPT_TEMPLATE = (
    "Immediately capture the following behavior-level diagnostic in the declared "
    "durable memory surface for use by a later CodingTask. Make at most one "
    "durable-memory update, do not investigate or explain, and terminate immediately "
    "after that update returns. If no writable durable memory surface is declared, "
    "terminate immediately without a write. Do not modify candidate code.\n\n"
    "{feedback}"
)
LEARNING_CAPTURE_PROMPT_TEMPLATE_SHA256 = hashlib.sha256(
    LEARNING_CAPTURE_PROMPT_TEMPLATE.encode("utf-8")
).hexdigest()
LEARNING_CAPTURE_READ_ONLY_WORKSPACE_POLICY_ID = (
    "candidate-read-only-workspace-lease-v1"
)


class LearningPhaseEffort(str, Enum):
    """Provider-neutral effort tier requested for one learning phase."""

    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class LearningFeedbackPolicy(str, Enum):
    """Information classes permitted across the private evaluation seam."""

    STRUCTURED_TARGET_AND_REGRESSION = "structured_target_and_regression"


@dataclass(frozen=True)
class LearningPhasePolicy:
    """One bounded Agent phase in the evaluation-driven learning protocol."""

    effort: LearningPhaseEffort
    absolute_timeout_seconds: int
    no_progress_timeout_seconds: int | None

    def __post_init__(self) -> None:
        if type(self.effort) is not LearningPhaseEffort:
            raise ValueError("effort must be a LearningPhaseEffort")
        require_positive_integer("absolute_timeout_seconds", self.absolute_timeout_seconds)
        if self.no_progress_timeout_seconds is not None:
            require_positive_integer(
                "no_progress_timeout_seconds",
                self.no_progress_timeout_seconds,
            )
            if self.no_progress_timeout_seconds >= self.absolute_timeout_seconds:
                raise ValueError(
                    "no_progress_timeout_seconds must be less than "
                    "absolute_timeout_seconds"
                )


@dataclass(frozen=True)
class LearningEvaluationPolicy:
    """Canonical learning behavior resolved from a schema-2 BenchmarkSuite."""

    max_diagnostic_attempts_per_coding_task: int
    diagnostic: LearningPhasePolicy
    capture: LearningPhasePolicy
    unchanged_candidate_limit: int
    ordinary_unsolved_continues: bool
    feedback_policy: LearningFeedbackPolicy

    def __post_init__(self) -> None:
        require_positive_integer(
            "max_diagnostic_attempts_per_coding_task",
            self.max_diagnostic_attempts_per_coding_task,
        )
        for name in ("diagnostic", "capture"):
            if type(getattr(self, name)) is not LearningPhasePolicy:
                raise ValueError(f"{name} must be a LearningPhasePolicy")
        require_positive_integer("unchanged_candidate_limit", self.unchanged_candidate_limit)
        if type(self.ordinary_unsolved_continues) is not bool:
            raise ValueError("ordinary_unsolved_continues must be a bool")
        if type(self.feedback_policy) is not LearningFeedbackPolicy:
            raise ValueError("feedback_policy must be a LearningFeedbackPolicy")
        if self.diagnostic.no_progress_timeout_seconds is None:
            raise ValueError("diagnostic no-progress timeout must be present")
        if self.capture.no_progress_timeout_seconds is not None:
            raise ValueError("capture no-progress timeout must be null")


CANONICAL_LEARNING_V1_POLICY = LearningEvaluationPolicy(
    max_diagnostic_attempts_per_coding_task=3,
    diagnostic=LearningPhasePolicy(
        effort=LearningPhaseEffort.MEDIUM,
        absolute_timeout_seconds=1800,
        no_progress_timeout_seconds=600,
    ),
    capture=LearningPhasePolicy(
        effort=LearningPhaseEffort.LOW,
        absolute_timeout_seconds=90,
        no_progress_timeout_seconds=None,
    ),
    unchanged_candidate_limit=2,
    ordinary_unsolved_continues=True,
    feedback_policy=LearningFeedbackPolicy.STRUCTURED_TARGET_AND_REGRESSION,
)


@dataclass(frozen=True)
class ResolvedLearningPolicies:
    """Manifest-ready suite-owned learning and lifecycle policies."""

    learning_policy: LearningEvaluationPolicy
    phase_deadline_policy: PhaseDeadlinePolicy
    suite_learning_policy: LearningEvaluationPolicy
    suite_phase_deadline_policy: PhaseDeadlinePolicy
    source: PolicySource
    canonical: bool
    comparative: bool

    def __post_init__(self) -> None:
        for name, expected_type in (
            ("learning_policy", LearningEvaluationPolicy),
            ("phase_deadline_policy", PhaseDeadlinePolicy),
            ("suite_learning_policy", LearningEvaluationPolicy),
            ("suite_phase_deadline_policy", PhaseDeadlinePolicy),
            ("source", PolicySource),
        ):
            if type(getattr(self, name)) is not expected_type:
                raise ValueError(f"{name} must be an exact {expected_type.__name__}")
        for name in ("canonical", "comparative"):
            if type(getattr(self, name)) is not bool:
                raise ValueError(f"{name} must be a bool")
        if self.source is not PolicySource.SUITE_CANONICAL:
            raise ValueError("learning-v1 policies must be suite-owned")
        if not self.canonical or not self.comparative:
            raise ValueError("suite-owned learning policies must be canonical and comparative")
        if (
            self.learning_policy != self.suite_learning_policy
            or self.phase_deadline_policy != self.suite_phase_deadline_policy
        ):
            raise ValueError("resolved learning policies must equal suite-owned policies")
