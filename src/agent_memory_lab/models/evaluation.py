"""Provider-neutral evaluation plans, observations, and sealed results."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from agent_memory_lab.models.benchmark import (
    AuthoritativeGuardDescriptor,
    ExpectedEvaluationPhase,
    GuardVisibility,
)
from agent_memory_lab.models.policies import PhaseDeadlinePolicy


class EvaluationPhase(str, Enum):
    PRE_SETUP = "pre_setup"
    TASK_ENTRY = "task_entry"
    ATTEMPT = "attempt"


class TestOutcome(str, Enum):
    PASS = "PASS"
    FAIL = "FAIL"
    ERROR = "ERROR"
    TIMEOUT = "TIMEOUT"
    SKIP = "SKIP"
    XFAIL = "XFAIL"
    NOT_COLLECTED = "NOT_COLLECTED"
    NOT_RUN = "NOT_RUN"


class TestExecutionState(str, Enum):
    COMPLETED = "completed"
    TIMED_OUT = "timed_out"
    NOT_RUN = "not_run"


class EvaluationAttribution(str, Enum):
    CANDIDATE = "candidate"
    INFRASTRUCTURE = "infrastructure"


class TaskCorrectnessVerdict(str, Enum):
    PASS = "pass"
    FAIL = "fail"
    INFRASTRUCTURE_FAILURE = "infrastructure_failure"


@dataclass(frozen=True)
class EvaluationInvocation:
    invocation_id: str
    guard_id: str
    visibility: GuardVisibility
    order: int
    expected_phase: ExpectedEvaluationPhase = ExpectedEvaluationPhase.ALL_SNAPSHOTS

    def __post_init__(self) -> None:
        if not self.invocation_id or not self.guard_id:
            raise ValueError("invocation_id and guard_id must not be empty")
        if isinstance(self.order, bool) or self.order <= 0:
            raise ValueError("invocation order must be positive")

    def runs_in(self, phase: EvaluationPhase) -> bool:
        return self.expected_phase is ExpectedEvaluationPhase.ALL_SNAPSHOTS or (
            self.expected_phase.value == phase.value
        )


@dataclass(frozen=True)
class EvaluationInvocationPlan:
    invocations: tuple[EvaluationInvocation, ...]
    required_partitions: frozenset[GuardVisibility]

    def __post_init__(self) -> None:
        invocation_ids = [invocation.invocation_id for invocation in self.invocations]
        guard_ids = [invocation.guard_id for invocation in self.invocations]
        if len(invocation_ids) != len(set(invocation_ids)) or len(guard_ids) != len(set(guard_ids)):
            raise ValueError("invocation ids and guard ids must be unique")
        if [invocation.order for invocation in self.invocations] != list(
            range(1, len(self.invocations) + 1)
        ):
            raise ValueError("invocation order must be consecutive from 1")
        actual_partitions = frozenset(invocation.visibility for invocation in self.invocations)
        if self.required_partitions != actual_partitions:
            raise ValueError("required partitions must match invocation visibility")

    @classmethod
    def sequential(
        cls, guards: tuple[AuthoritativeGuardDescriptor, ...]
    ) -> EvaluationInvocationPlan:
        return cls(
            invocations=tuple(
                EvaluationInvocation(
                    invocation_id=f"guard:{guard.guard_id}",
                    guard_id=guard.guard_id,
                    visibility=guard.visibility,
                    order=order,
                    expected_phase=guard.expected_phase,
                )
                for order, guard in enumerate(guards, start=1)
            ),
            required_partitions=frozenset(guard.visibility for guard in guards),
        )

    @property
    def required_invocation_count(self) -> int:
        return len(self.invocations)

    def invocations_for(self, phase: EvaluationPhase) -> tuple[EvaluationInvocation, ...]:
        return tuple(invocation for invocation in self.invocations if invocation.runs_in(phase))


@dataclass(frozen=True)
class TestObservation:
    invocation_id: str
    test_id: str
    visibility: GuardVisibility
    outcome: TestOutcome
    execution_state: TestExecutionState
    attribution: EvaluationAttribution

    def __post_init__(self) -> None:
        if not self.invocation_id or not self.test_id:
            raise ValueError("invocation_id and test_id must not be empty")
        if self.outcome is TestOutcome.TIMEOUT and (
            self.execution_state is not TestExecutionState.TIMED_OUT
            or self.attribution is not EvaluationAttribution.CANDIDATE
        ):
            raise ValueError("TIMEOUT requires timed_out execution and candidate attribution")
        if self.outcome is TestOutcome.NOT_RUN and (
            self.execution_state is not TestExecutionState.NOT_RUN
            or self.attribution is not EvaluationAttribution.INFRASTRUCTURE
        ):
            raise ValueError("NOT_RUN requires infrastructure attribution and not_run execution")
        if self.outcome not in {TestOutcome.TIMEOUT, TestOutcome.NOT_RUN} and (
            self.execution_state is not TestExecutionState.COMPLETED
        ):
            raise ValueError("completed observations require completed execution state")


@dataclass(frozen=True)
class EvaluationSnapshot:
    snapshot_id: str
    phase: EvaluationPhase
    task_position: int
    attempt_number: int | None
    observations: tuple[TestObservation, ...]

    def __post_init__(self) -> None:
        if not self.snapshot_id:
            raise ValueError("snapshot_id must not be empty")
        if isinstance(self.task_position, bool) or self.task_position <= 0:
            raise ValueError("task_position must be positive")
        if self.phase is EvaluationPhase.ATTEMPT:
            if self.attempt_number is None or self.attempt_number <= 0:
                raise ValueError("attempt snapshot requires a positive attempt_number")
        elif self.attempt_number is not None:
            raise ValueError("only attempt snapshots can have attempt_number")
        ids = [observation.invocation_id for observation in self.observations]
        if len(ids) != len(set(ids)):
            raise ValueError("snapshot invocation ids must be unique")


@dataclass(frozen=True)
class PrivateTestDetail:
    invocation_id: str
    stdout: str
    stderr: str


@dataclass(frozen=True)
class PrivateEvaluationResult:
    snapshot: EvaluationSnapshot
    correctness: TaskCorrectnessVerdict
    details: tuple[PrivateTestDetail, ...]


@dataclass(frozen=True)
class EvaluationExecutionResult:
    private_result: PrivateEvaluationResult
    guard_assets_verified: bool
    evaluator_containers_removed: bool
    infrastructure_failure_reason: str | None = None

    @property
    def snapshot(self) -> EvaluationSnapshot:
        return self.private_result.snapshot

    @property
    def passed(self) -> bool:
        return self.private_result.correctness is TaskCorrectnessVerdict.PASS


@dataclass(frozen=True)
class EvaluationPhaseRequest:
    snapshot_id: str
    phase: EvaluationPhase
    task_position: int
    attempt_number: int | None
    candidate_snapshot: Path
    scenario_bundle_root: Path
    authoritative_guards: tuple[AuthoritativeGuardDescriptor, ...]
    invocation_plan: EvaluationInvocationPlan
    phase_deadline_policy: PhaseDeadlinePolicy

    def __post_init__(self) -> None:
        if self.phase is EvaluationPhase.ATTEMPT and self.attempt_number is None:
            raise ValueError("attempt evaluation requires attempt_number")
        if self.phase is not EvaluationPhase.ATTEMPT and self.attempt_number is not None:
            raise ValueError("non-attempt evaluation cannot have attempt_number")
        guard_ids = {guard.guard_id for guard in self.authoritative_guards}
        plan_guard_ids = {invocation.guard_id for invocation in self.invocation_plan.invocations}
        if guard_ids != plan_guard_ids:
            raise ValueError("invocation plan must cover exactly the authoritative guards")


class GuardAssetDivergence(RuntimeError):
    """A hash-pinned authoritative guard changed after scenario validation."""
