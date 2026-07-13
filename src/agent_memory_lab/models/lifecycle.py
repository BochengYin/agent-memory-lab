"""Shared deadline and termination evidence for non-Agent lifecycle phases."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from math import isclose, isfinite

from agent_memory_lab.models.outcomes import IncidentActor
from agent_memory_lab.models.policies import PolicySource, ResolvedPolicies


class DeadlinePolicyField(str, Enum):
    """The PhaseDeadlinePolicy field governing one lifecycle phase."""

    MEMORY_SETUP = "memory_setup_timeout_seconds"
    EVALUATION_INVOCATION = "evaluation_invocation_timeout_seconds"
    EVALUATION_PHASE = "evaluation_phase_timeout_seconds"
    FINALIZATION = "finalization_timeout_seconds"
    MEMORY_CLEANUP = "memory_cleanup_timeout_seconds"
    ENVIRONMENT_CLOSE = "environment_close_timeout_seconds"

    def resolve(self, policies: ResolvedPolicies) -> int:
        return getattr(policies.phase_deadline_policy, self.value)


class LifecycleTerminationReason(str, Enum):
    COMPLETED = "completed"
    DEADLINE = "deadline"
    ERROR = "error"


@dataclass(frozen=True)
class LifecyclePhaseEvidence:
    """One sealed, policy-linked non-Agent phase interval."""

    evidence_id: str
    phase_instance_id: str
    task_position: int
    policy_resolution_id: str
    policy_source: PolicySource
    policy_field: DeadlinePolicyField
    resolved_timeout_seconds: int
    started_monotonic: float
    deadline_monotonic: float
    ended_monotonic: float
    actual_duration_seconds: float
    termination_reason: LifecycleTerminationReason
    attribution: IncidentActor | None
    parent_phase_instance_id: str | None = None
    parent_deadline_monotonic: float | None = None

    def __post_init__(self) -> None:
        for name in ("evidence_id", "phase_instance_id", "policy_resolution_id"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value:
                raise ValueError(f"{name} must be a non-empty string")
        if (
            isinstance(self.task_position, bool)
            or not isinstance(self.task_position, int)
            or self.task_position <= 0
        ):
            raise ValueError("task_position must be positive")
        if not isinstance(self.policy_field, DeadlinePolicyField):
            raise ValueError("policy_field must be a DeadlinePolicyField")
        if not isinstance(self.policy_source, PolicySource):
            raise ValueError("policy_source must be a PolicySource")
        if not isinstance(self.termination_reason, LifecycleTerminationReason):
            raise ValueError("termination_reason must be a LifecycleTerminationReason")
        if self.attribution is not None and not isinstance(self.attribution, IncidentActor):
            raise ValueError("attribution must be an IncidentActor or None")
        if (
            isinstance(self.resolved_timeout_seconds, bool)
            or not isinstance(self.resolved_timeout_seconds, int)
            or self.resolved_timeout_seconds <= 0
        ):
            raise ValueError("resolved_timeout_seconds must be a positive integer")
        for name in (
            "started_monotonic",
            "deadline_monotonic",
            "ended_monotonic",
            "actual_duration_seconds",
        ):
            _require_finite_number(name, getattr(self, name))
        if self.ended_monotonic < self.started_monotonic:
            raise ValueError("lifecycle phase ended before it started")
        if not isclose(
            self.actual_duration_seconds,
            self.ended_monotonic - self.started_monotonic,
        ):
            raise ValueError("actual_duration_seconds must match the recorded interval")

        own_deadline = self.started_monotonic + self.resolved_timeout_seconds
        if self.policy_field is DeadlinePolicyField.EVALUATION_INVOCATION:
            if (
                not isinstance(self.parent_phase_instance_id, str)
                or not self.parent_phase_instance_id
                or self.parent_deadline_monotonic is None
            ):
                raise ValueError("evaluation invocation requires its parent phase deadline")
            _require_finite_number("parent_deadline_monotonic", self.parent_deadline_monotonic)
            if self.parent_phase_instance_id == self.phase_instance_id:
                raise ValueError("evaluation invocation cannot be its own parent phase")
            if self.parent_deadline_monotonic <= self.started_monotonic:
                raise ValueError("parent phase deadline must follow phase start")
            expected_deadline = min(own_deadline, self.parent_deadline_monotonic)
        else:
            if (
                self.parent_phase_instance_id is not None
                or self.parent_deadline_monotonic is not None
            ):
                raise ValueError("only evaluation invocation can have a parent phase deadline")
            expected_deadline = own_deadline
        if not isclose(self.deadline_monotonic, expected_deadline):
            raise ValueError("deadline_monotonic does not match the resolved deadline")

        if (
            self.termination_reason is not LifecycleTerminationReason.DEADLINE
            and self.ended_monotonic > self.deadline_monotonic
        ):
            raise ValueError("non-deadline lifecycle phase cannot exceed its deadline")
        if self.termination_reason is LifecycleTerminationReason.COMPLETED:
            if self.attribution is not None:
                raise ValueError("completed lifecycle phase cannot have failure attribution")
        elif self.attribution is None:
            raise ValueError("non-completed lifecycle phase requires typed attribution")
        if (
            self.termination_reason is LifecycleTerminationReason.DEADLINE
            and self.ended_monotonic < self.deadline_monotonic
        ):
            raise ValueError("deadline termination cannot precede the resolved deadline")

    def validate_against(self, policies: ResolvedPolicies) -> None:
        if self.policy_source is not policies.source:
            raise ValueError("lifecycle evidence policy source does not match resolved policies")
        expected_timeout = self.policy_field.resolve(policies)
        if self.resolved_timeout_seconds != expected_timeout:
            raise ValueError(
                f"{self.policy_field.value} evidence does not match resolved policy value"
            )


def _require_finite_number(name: str, value: object) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value):
        raise ValueError(f"{name} must be a finite number")
