"""Provider-neutral evaluation plans, observations, and sealed results."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from agent_memory_lab.models.benchmark import (
    AuthoritativeGuardDescriptor,
    ExpectedEvaluationPhase,
    FlakyPolicy,
    GuardVisibility,
)
from agent_memory_lab.models.lifecycle import LifecyclePhaseEvidence
from agent_memory_lab.models.outcomes import IncidentActor
from agent_memory_lab.models.policies import PhaseDeadlinePolicy, ResolvedPolicies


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
        hidden_seen = False
        for invocation in self.invocations:
            if invocation.visibility is GuardVisibility.HIDDEN:
                hidden_seen = True
            elif hidden_seen:
                raise ValueError("visible invocations must precede hidden invocations")

    @classmethod
    def sequential(
        cls, guards: tuple[AuthoritativeGuardDescriptor, ...]
    ) -> EvaluationInvocationPlan:
        ordered_guards = tuple(
            guard for guard in guards if guard.visibility is GuardVisibility.VISIBLE
        ) + tuple(guard for guard in guards if guard.visibility is GuardVisibility.HIDDEN)
        return cls(
            invocations=tuple(
                EvaluationInvocation(
                    invocation_id=f"guard:{guard.guard_id}",
                    guard_id=guard.guard_id,
                    visibility=guard.visibility,
                    order=order,
                    expected_phase=guard.expected_phase,
                )
                for order, guard in enumerate(ordered_guards, start=1)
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
        for field_name, value, enum_type in (
            ("visibility", self.visibility, GuardVisibility),
            ("outcome", self.outcome, TestOutcome),
            ("execution_state", self.execution_state, TestExecutionState),
            ("attribution", self.attribution, EvaluationAttribution),
        ):
            if not isinstance(value, enum_type):
                raise ValueError(f"{field_name} must be a {enum_type.__name__}")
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
        invocation_ids = [observation.invocation_id for observation in self.observations]
        if len(invocation_ids) != len(set(invocation_ids)):
            raise ValueError("snapshot invocation ids must be unique")
        test_ids = [observation.test_id for observation in self.observations]
        if len(test_ids) != len(set(test_ids)):
            raise ValueError("snapshot test ids must be unique")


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
    phase_evidence_id: str
    invocation_evidence_ids: tuple[str, ...]
    infrastructure_failure_reason: str | None = None

    def __post_init__(self) -> None:
        for field_name in ("guard_assets_verified", "evaluator_containers_removed"):
            if not isinstance(getattr(self, field_name), bool):
                raise ValueError(f"{field_name} must be a bool")
        if not isinstance(self.phase_evidence_id, str) or not self.phase_evidence_id:
            raise ValueError("phase_evidence_id must be a non-empty string")
        if any(
            not isinstance(evidence_id, str) or not evidence_id
            for evidence_id in self.invocation_evidence_ids
        ):
            raise ValueError("invocation_evidence_ids must contain non-empty strings")
        if len(self.invocation_evidence_ids) != len(set(self.invocation_evidence_ids)):
            raise ValueError("invocation_evidence_ids must be unique")
        if self.phase_evidence_id in self.invocation_evidence_ids:
            raise ValueError("phase_evidence_id must be distinct from invocation_evidence_ids")

        observations = self.private_result.snapshot.observations
        details = self.private_result.details
        if len(details) != len(self.invocation_evidence_ids):
            raise ValueError(
                "invocation evidence must cover exactly the started evaluation invocations"
            )
        if len(details) > len(observations):
            raise ValueError("started evaluation invocations must be an observation prefix")
        if tuple(detail.invocation_id for detail in details) != tuple(
            observation.invocation_id for observation in observations[: len(details)]
        ):
            raise ValueError("private evaluation details must follow the observation prefix")
        started_observations = observations[: len(details)]
        if any(
            observation.outcome is TestOutcome.NOT_RUN for observation in started_observations[:-1]
        ):
            raise ValueError("a started NOT_RUN invocation must end the started prefix")
        if any(
            observation.outcome is not TestOutcome.NOT_RUN
            for observation in observations[len(details) :]
        ):
            raise ValueError("observations without invocation evidence must be NOT_RUN")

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
    policy_resolution_id: str
    policies: ResolvedPolicies

    def __post_init__(self) -> None:
        if not isinstance(self.policy_resolution_id, str) or not self.policy_resolution_id:
            raise ValueError("policy_resolution_id must be a non-empty string")
        if not isinstance(self.policies, ResolvedPolicies):
            raise ValueError("policies must be ResolvedPolicies")
        if (
            isinstance(self.task_position, bool)
            or not isinstance(self.task_position, int)
            or self.task_position <= 0
        ):
            raise ValueError("task_position must be positive")
        if self.phase is EvaluationPhase.ATTEMPT and self.attempt_number is None:
            raise ValueError("attempt evaluation requires attempt_number")
        if self.phase is not EvaluationPhase.ATTEMPT and self.attempt_number is not None:
            raise ValueError("non-attempt evaluation cannot have attempt_number")
        guard_ids = {guard.guard_id for guard in self.authoritative_guards}
        plan_guard_ids = {invocation.guard_id for invocation in self.invocation_plan.invocations}
        if guard_ids != plan_guard_ids:
            raise ValueError("invocation plan must cover exactly the authoritative guards")

    @property
    def phase_deadline_policy(self) -> PhaseDeadlinePolicy:
        return self.policies.phase_deadline_policy


def validate_evaluation_result_for_request(
    result: EvaluationExecutionResult,
    request: EvaluationPhaseRequest,
) -> None:
    """Reject adapter output that cannot be proven to implement the exact phase plan."""
    if not isinstance(result, EvaluationExecutionResult):
        raise ValueError("evaluation result must be an EvaluationExecutionResult")
    snapshot = result.snapshot
    if (
        snapshot.snapshot_id != request.snapshot_id
        or snapshot.phase is not request.phase
        or snapshot.task_position != request.task_position
        or snapshot.attempt_number != request.attempt_number
    ):
        raise ValueError("evaluation result identity does not match its request")

    expected_invocations = request.invocation_plan.invocations_for(request.phase)
    observations = snapshot.observations
    if tuple(observation.invocation_id for observation in observations) != tuple(
        invocation.invocation_id for invocation in expected_invocations
    ):
        raise ValueError(
            "evaluation result observations must exactly match the phase invocation plan"
        )
    test_ids = tuple(observation.test_id for observation in observations)
    if len(test_ids) != len(set(test_ids)):
        raise ValueError("evaluation observation test ids must be unique")

    guards = {guard.guard_id: guard for guard in request.authoritative_guards}
    for observation, invocation in zip(observations, expected_invocations, strict=True):
        if observation.test_id != invocation.guard_id:
            raise ValueError("evaluation observation test id does not match its invocation")
        guard = guards[invocation.guard_id]
        if (
            observation.visibility is not invocation.visibility
            or observation.visibility is not guard.visibility
        ):
            raise ValueError("evaluation observation visibility does not match its guard")

    infrastructure_reason = result.infrastructure_failure_reason
    if infrastructure_reason == "":
        raise ValueError("evaluation infrastructure failure reason must not be empty")
    if infrastructure_reason is None:
        if any(observation.outcome is TestOutcome.NOT_RUN for observation in observations):
            raise ValueError("NOT_RUN observations require an infrastructure failure reason")
        if not result.guard_assets_verified:
            raise ValueError("scored evaluation requires verified guard assets")
        if not result.evaluator_containers_removed:
            raise ValueError("scored evaluation requires proven evaluator container cleanup")
        scored_observations = tuple(
            observation
            for observation in observations
            if guards[observation.test_id].flaky_policy is FlakyPolicy.STABLE
        )
        expected_correctness = (
            TaskCorrectnessVerdict.PASS
            if scored_observations
            and all(observation.outcome is TestOutcome.PASS for observation in scored_observations)
            else TaskCorrectnessVerdict.FAIL
        )
    else:
        expected_correctness = TaskCorrectnessVerdict.INFRASTRUCTURE_FAILURE
    if any(
        observation.execution_state is TestExecutionState.COMPLETED
        and observation.attribution is EvaluationAttribution.INFRASTRUCTURE
        for observation in observations
    ):
        raise ValueError("completed observations cannot have infrastructure attribution")
    if result.private_result.correctness is not expected_correctness:
        raise ValueError("evaluation correctness verdict does not match its sealed evidence")


class GuardAssetDivergenceOrigin(str, Enum):
    PRISTINE_BUNDLE = "pristine_bundle"
    PROTECTED_VISIBLE_SURFACE = "protected_visible_surface"
    PROTECTED_CANDIDATE_SURFACE = "protected_candidate_surface"


@dataclass(frozen=True)
class GuardAssetDivergenceEvidence:
    reason: str
    origin: GuardAssetDivergenceOrigin
    actor: IncidentActor
    evidence_integrity: bool = True

    def __post_init__(self) -> None:
        if not self.reason:
            raise ValueError("guard asset divergence reason must not be empty")
        if self.origin is GuardAssetDivergenceOrigin.PRISTINE_BUNDLE:
            if self.actor is not IncidentActor.BENCHMARK:
                raise ValueError("pristine bundle divergence must be benchmark-attributed")
        elif self.actor not in {
            IncidentActor.CANDIDATE,
            IncidentActor.MECHANISM,
            IncidentActor.UNKNOWN,
        }:
            raise ValueError("protected surface actor must be candidate, mechanism, or unknown")
        if not self.evidence_integrity:
            raise ValueError("guard asset divergence requires trustworthy evidence")


class GuardAssetDivergence(RuntimeError):
    """A typed mismatch in pristine or protected authoritative guard material."""

    def __init__(
        self,
        reason: str,
        *,
        evidence: GuardAssetDivergenceEvidence | None = None,
        lifecycle_evidence: tuple[LifecyclePhaseEvidence, ...] = (),
    ) -> None:
        self.evidence = evidence or GuardAssetDivergenceEvidence(
            reason,
            GuardAssetDivergenceOrigin.PRISTINE_BUNDLE,
            IncidentActor.BENCHMARK,
        )
        if reason != self.evidence.reason:
            raise ValueError("divergence reason must match its typed evidence")
        if not isinstance(lifecycle_evidence, tuple) or any(
            not isinstance(item, LifecyclePhaseEvidence) for item in lifecycle_evidence
        ):
            raise ValueError("lifecycle_evidence must contain LifecyclePhaseEvidence records")
        self.lifecycle_evidence = lifecycle_evidence
        super().__init__(self.evidence.reason)

    @classmethod
    def protected_visible_surface(
        cls,
        reason: str,
        *,
        actor: IncidentActor,
        evidence_integrity: bool = True,
        lifecycle_evidence: tuple[LifecyclePhaseEvidence, ...] = (),
    ) -> GuardAssetDivergence:
        return cls(
            reason,
            evidence=GuardAssetDivergenceEvidence(
                reason,
                GuardAssetDivergenceOrigin.PROTECTED_VISIBLE_SURFACE,
                actor,
                evidence_integrity,
            ),
            lifecycle_evidence=lifecycle_evidence,
        )

    @classmethod
    def protected_candidate_surface(
        cls,
        reason: str,
        *,
        actor: IncidentActor,
        lifecycle_evidence: tuple[LifecyclePhaseEvidence, ...] = (),
    ) -> GuardAssetDivergence:
        return cls(
            reason,
            evidence=GuardAssetDivergenceEvidence(
                reason,
                GuardAssetDivergenceOrigin.PROTECTED_CANDIDATE_SURFACE,
                actor,
            ),
            lifecycle_evidence=lifecycle_evidence,
        )
