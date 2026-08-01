"""Phase-specific runtime binding for evaluation-driven learning."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from agent_memory_lab.models.learning_protocol import (
    LearningEvaluationPolicy,
    LearningPhaseEffort,
)
from agent_memory_lab.models.learning_validation import (
    require_lowercase_sha256,
    require_positive_integer,
)
from agent_memory_lab.models.memory import validate_stable_identifier


class LearningWorkPhase(str, Enum):
    DIAGNOSTIC = "diagnostic"
    CAPTURE = "capture"


@dataclass(frozen=True)
class LearningPhaseRuntimeProfile:
    phase: LearningWorkPhase
    requested_model_id: str
    resolved_model_id: str
    reasoning_effort: LearningPhaseEffort
    absolute_timeout_seconds: int
    no_progress_timeout_seconds: int | None
    invocation_profile_sha256: str
    live_evidence_sha256: str

    def __post_init__(self) -> None:
        if type(self.phase) is not LearningWorkPhase:
            raise ValueError("phase must be a LearningWorkPhase")
        for name in ("requested_model_id", "resolved_model_id"):
            validate_stable_identifier(name, getattr(self, name))
        if type(self.reasoning_effort) is not LearningPhaseEffort:
            raise ValueError("reasoning_effort must be a LearningPhaseEffort")
        require_positive_integer(
            "absolute_timeout_seconds",
            self.absolute_timeout_seconds,
        )
        if self.no_progress_timeout_seconds is not None:
            require_positive_integer(
                "no_progress_timeout_seconds",
                self.no_progress_timeout_seconds,
            )
            if self.no_progress_timeout_seconds >= self.absolute_timeout_seconds:
                raise ValueError("no-progress timeout must be less than absolute timeout")
        for name in ("invocation_profile_sha256", "live_evidence_sha256"):
            require_lowercase_sha256(name, getattr(self, name))


@dataclass(frozen=True)
class LearningRuntimeBinding:
    coding_agent_id: str
    provider_id: str
    profiles: tuple[LearningPhaseRuntimeProfile, ...]

    def __post_init__(self) -> None:
        for name in ("coding_agent_id", "provider_id"):
            validate_stable_identifier(name, getattr(self, name))
        if type(self.profiles) is not tuple or any(
            type(profile) is not LearningPhaseRuntimeProfile for profile in self.profiles
        ):
            raise ValueError("profiles must contain LearningPhaseRuntimeProfile values")
        expected = (LearningWorkPhase.DIAGNOSTIC, LearningWorkPhase.CAPTURE)
        if tuple(profile.phase for profile in self.profiles) != expected:
            raise ValueError("profiles must exactly cover diagnostic then capture")

    def profile_for(self, phase: LearningWorkPhase) -> LearningPhaseRuntimeProfile:
        if type(phase) is not LearningWorkPhase:
            raise ValueError("phase must be a LearningWorkPhase")
        return next(profile for profile in self.profiles if profile.phase is phase)


def admit_learning_runtime(
    policy: LearningEvaluationPolicy,
    binding: LearningRuntimeBinding,
) -> LearningRuntimeBinding:
    """Require fresh phase-specific evidence that exactly implements suite policy."""

    if type(policy) is not LearningEvaluationPolicy:
        raise ValueError("policy must be a LearningEvaluationPolicy")
    if type(binding) is not LearningRuntimeBinding:
        raise ValueError("binding must be a LearningRuntimeBinding")
    for phase, phase_policy in (
        (LearningWorkPhase.DIAGNOSTIC, policy.diagnostic),
        (LearningWorkPhase.CAPTURE, policy.capture),
    ):
        runtime = binding.profile_for(phase)
        if (
            runtime.reasoning_effort is not phase_policy.effort
            or runtime.absolute_timeout_seconds != phase_policy.absolute_timeout_seconds
            or runtime.no_progress_timeout_seconds
            != phase_policy.no_progress_timeout_seconds
        ):
            raise ValueError(f"{phase.value} runtime profile drifted from suite policy")
    return binding
