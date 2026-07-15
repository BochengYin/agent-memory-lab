"""One-shot construction of policy-linked lifecycle deadline evidence."""

from __future__ import annotations

from collections.abc import Callable
from math import isclose, isfinite

from agent_memory_lab.models.lifecycle import (
    DeadlinePolicyField,
    LifecyclePhaseEvidence,
    LifecycleTerminationReason,
)
from agent_memory_lab.models.outcomes import IncidentActor
from agent_memory_lab.models.policies import ResolvedPolicies


class LifecycleDeadlineTracker:
    """Own one monotonic phase interval without interpreting the phase outcome."""

    def __init__(
        self,
        *,
        evidence_id: str,
        phase_instance_id: str,
        task_position: int,
        policy_resolution_id: str,
        policy_field: DeadlinePolicyField,
        policies: ResolvedPolicies,
        monotonic_clock: Callable[[], float],
        parent_phase_instance_id: str | None = None,
        parent_deadline_monotonic: float | None = None,
    ) -> None:
        for name, value in (
            ("evidence_id", evidence_id),
            ("phase_instance_id", phase_instance_id),
            ("policy_resolution_id", policy_resolution_id),
        ):
            if not isinstance(value, str) or not value:
                raise ValueError(f"{name} must be a non-empty string")
        if (
            isinstance(task_position, bool)
            or not isinstance(task_position, int)
            or task_position <= 0
        ):
            raise ValueError("task_position must be positive")
        if not isinstance(policy_field, DeadlinePolicyField):
            raise ValueError("policy_field must be a DeadlinePolicyField")
        if not callable(monotonic_clock):
            raise ValueError("monotonic_clock must be callable")
        self._evidence_id = evidence_id
        self._phase_instance_id = phase_instance_id
        self._task_position = task_position
        self._policy_resolution_id = policy_resolution_id
        self._policy_source = policies.source
        self._policy_field = policy_field
        self._resolved_timeout_seconds = policy_field.resolve(policies)
        self._clock = monotonic_clock
        self._parent_phase_instance_id = parent_phase_instance_id
        self._parent_deadline_monotonic = parent_deadline_monotonic
        self._started_monotonic = self._read_clock()
        own_deadline = self._started_monotonic + self._resolved_timeout_seconds
        if policy_field is DeadlinePolicyField.EVALUATION_INVOCATION:
            if not parent_phase_instance_id or parent_deadline_monotonic is None:
                raise ValueError("evaluation invocation requires its parent phase deadline")
            if parent_phase_instance_id == phase_instance_id:
                raise ValueError("evaluation invocation cannot be its own parent phase")
            if (
                isinstance(parent_deadline_monotonic, bool)
                or not isinstance(parent_deadline_monotonic, (int, float))
                or not isfinite(parent_deadline_monotonic)
            ):
                raise ValueError("parent_deadline_monotonic must be a finite number")
            if parent_deadline_monotonic <= self._started_monotonic:
                raise ValueError("parent phase deadline has expired")
            self._deadline_monotonic = min(own_deadline, parent_deadline_monotonic)
        else:
            if parent_phase_instance_id is not None or parent_deadline_monotonic is not None:
                raise ValueError("only evaluation invocation can have a parent phase deadline")
            self._deadline_monotonic = own_deadline
        self._sealed = False
        self._resolved_completion: (
            tuple[
                float,
                LifecycleTerminationReason,
                IncidentActor | None,
            ]
            | None
        ) = None

    @property
    def started_monotonic(self) -> float:
        return self._started_monotonic

    @property
    def deadline_monotonic(self) -> float:
        return self._deadline_monotonic

    def remaining_seconds(self) -> float:
        self._ensure_open()
        current = self._read_clock()
        self._require_not_before_start(current)
        return max(0.0, self._deadline_monotonic - current)

    def seal(
        self,
        termination_reason: LifecycleTerminationReason,
        attribution: IncidentActor | None,
    ) -> LifecyclePhaseEvidence:
        self._ensure_open()
        ended_monotonic = self._read_clock()
        return self._seal_at(ended_monotonic, termination_reason, attribution)

    def seal_failure(self, attribution: IncidentActor) -> LifecyclePhaseEvidence:
        """Seal an error or deadline from one authoritative end-time clock read."""

        self._ensure_open()
        self._resolved_completion = None
        ended_monotonic = self._read_clock()
        termination_reason = (
            LifecycleTerminationReason.DEADLINE
            if ended_monotonic >= self._deadline_monotonic
            else LifecycleTerminationReason.ERROR
        )
        return self._seal_at(ended_monotonic, termination_reason, attribution)

    def seal_completed_or_deadline(
        self,
        deadline_attribution: IncidentActor,
    ) -> LifecyclePhaseEvidence:
        """Seal success unless the same authoritative end read reaches the deadline."""

        self._ensure_open()
        ended_monotonic = self._read_clock()
        if ended_monotonic >= self._deadline_monotonic:
            return self._seal_at(
                ended_monotonic,
                LifecycleTerminationReason.DEADLINE,
                deadline_attribution,
            )
        return self._seal_at(
            ended_monotonic,
            LifecycleTerminationReason.COMPLETED,
            None,
        )

    def resolve_completed_or_deadline(
        self,
        deadline_attribution: IncidentActor,
    ) -> LifecycleTerminationReason:
        """Reserve one authoritative end read until its durable record is sealed."""

        self._ensure_open()
        if self._resolved_completion is not None:
            raise RuntimeError("lifecycle completion is already resolved")
        ended_monotonic = self._read_clock()
        if ended_monotonic >= self._deadline_monotonic:
            termination_reason = LifecycleTerminationReason.DEADLINE
            attribution: IncidentActor | None = deadline_attribution
        else:
            termination_reason = LifecycleTerminationReason.COMPLETED
            attribution = None
        self._resolved_completion = (
            ended_monotonic,
            termination_reason,
            attribution,
        )
        return termination_reason

    def seal_resolved_completion(self) -> LifecyclePhaseEvidence:
        """Commit the exact completion/deadline read reserved before durable sealing."""

        self._ensure_open()
        if self._resolved_completion is None:
            raise RuntimeError("lifecycle completion has not been resolved")
        ended_monotonic, termination_reason, attribution = self._resolved_completion
        self._resolved_completion = None
        return self._seal_at(ended_monotonic, termination_reason, attribution)

    def _seal_at(
        self,
        ended_monotonic: float,
        termination_reason: LifecycleTerminationReason,
        attribution: IncidentActor | None,
    ) -> LifecyclePhaseEvidence:
        self._require_not_before_start(ended_monotonic)
        evidence = LifecyclePhaseEvidence(
            evidence_id=self._evidence_id,
            phase_instance_id=self._phase_instance_id,
            task_position=self._task_position,
            policy_resolution_id=self._policy_resolution_id,
            policy_source=self._policy_source,
            policy_field=self._policy_field,
            resolved_timeout_seconds=self._resolved_timeout_seconds,
            started_monotonic=self._started_monotonic,
            deadline_monotonic=self._deadline_monotonic,
            ended_monotonic=ended_monotonic,
            actual_duration_seconds=ended_monotonic - self._started_monotonic,
            termination_reason=termination_reason,
            attribution=attribution,
            parent_phase_instance_id=self._parent_phase_instance_id,
            parent_deadline_monotonic=self._parent_deadline_monotonic,
        )
        self._sealed = True
        return evidence

    def _ensure_open(self) -> None:
        if self._sealed:
            raise RuntimeError("lifecycle deadline tracker is already sealed")

    def _read_clock(self) -> float:
        value = self._clock()
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value):
            raise ValueError("monotonic clock must return a finite number")
        return float(value)

    def _require_not_before_start(self, value: float) -> None:
        if value < self._started_monotonic and not isclose(value, self._started_monotonic):
            raise RuntimeError("monotonic clock moved backwards")
