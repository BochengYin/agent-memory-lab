"""Provider-neutral evaluation plans, observations, and sealed results."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path, PurePosixPath

from agent_memory_lab.models.benchmark import (
    AuthoritativeGuardDescriptor,
    ExpectedEvaluationPhase,
    FlakyPolicy,
    GuardVisibility,
    TaskRepositorySource,
)
from agent_memory_lab.models.learning_evidence import EvaluationSemanticCommitment
from agent_memory_lab.models.learning_feedback import (
    EvaluationPartition,
    EvaluationPartitionStatus,
    EvaluationPartitionVerdict,
)
from agent_memory_lab.models.learning_validation import require_lowercase_sha256
from agent_memory_lab.models.lifecycle import LifecyclePhaseEvidence
from agent_memory_lab.models.memory import validate_stable_identifier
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
    # Transient learning-v1 routing metadata.  `compare=False` deliberately keeps
    # schema-1 RunRecord bytes and resume decoding byte-compatible with historical
    # core-v1/long-v1 records.  Learning evidence persists the derived safe
    # partition verdicts in its own versioned types instead.
    partition: EvaluationPartition | None = field(
        default=None,
        compare=False,
        repr=False,
    )

    def __post_init__(self) -> None:
        if not self.invocation_id or not self.guard_id:
            raise ValueError("invocation_id and guard_id must not be empty")
        if isinstance(self.order, bool) or self.order <= 0:
            raise ValueError("invocation order must be positive")
        if self.partition is not None and type(self.partition) is not EvaluationPartition:
            raise ValueError("partition must be an EvaluationPartition or None")

    def runs_in(self, phase: EvaluationPhase) -> bool:
        return self.expected_phase is ExpectedEvaluationPhase.ALL_SNAPSHOTS or (
            self.expected_phase.value == phase.value
        )


@dataclass(frozen=True)
class EvaluationInvocationPlan:
    invocations: tuple[EvaluationInvocation, ...]
    required_partitions: frozenset[GuardVisibility]

    def __post_init__(self) -> None:
        if type(self.invocations) is not tuple or any(
            type(invocation) is not EvaluationInvocation for invocation in self.invocations
        ):
            raise ValueError("invocations must be a tuple of EvaluationInvocation values")
        if type(self.required_partitions) is not frozenset or any(
            type(partition) is not GuardVisibility for partition in self.required_partitions
        ):
            raise ValueError("required_partitions must be a frozenset of GuardVisibility values")
        invocation_ids = [invocation.invocation_id for invocation in self.invocations]
        guard_partition_ids = [
            (invocation.guard_id, invocation.partition) for invocation in self.invocations
        ]
        if len(invocation_ids) != len(set(invocation_ids)) or len(guard_partition_ids) != len(
            set(guard_partition_ids)
        ):
            raise ValueError("invocation ids and guard ids must be unique within a partition")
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

    @classmethod
    def learning_target_regression(
        cls,
        guards: tuple[AuthoritativeGuardDescriptor, ...],
    ) -> EvaluationInvocationPlan:
        ordered_guards = tuple(
            guard for guard in guards if guard.visibility is GuardVisibility.VISIBLE
        ) + tuple(guard for guard in guards if guard.visibility is GuardVisibility.HIDDEN)
        invocations: list[EvaluationInvocation] = []
        for guard in ordered_guards:
            plan = guard.repository_test
            if plan is None or not plan.fail_to_pass or not plan.pass_to_pass:
                raise ValueError(
                    "learning target/regression plan requires repository tests with "
                    "fail_to_pass and pass_to_pass selectors"
                )
            for partition in (EvaluationPartition.TARGET, EvaluationPartition.REGRESSION):
                invocations.append(
                    EvaluationInvocation(
                        invocation_id=f"guard:{guard.guard_id}:{partition.value}",
                        guard_id=guard.guard_id,
                        visibility=guard.visibility,
                        order=len(invocations) + 1,
                        expected_phase=guard.expected_phase,
                        partition=partition,
                    )
                )
        return cls(
            invocations=tuple(invocations),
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
    # See EvaluationInvocation.partition: this is control-plane routing state,
    # never a new field in the legacy RunRecord schema.
    partition: EvaluationPartition | None = field(
        default=None,
        compare=False,
        repr=False,
    )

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
        if self.partition is not None and type(self.partition) is not EvaluationPartition:
            raise ValueError("partition must be an EvaluationPartition or None")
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
        if type(self.snapshot_id) is not str or not self.snapshot_id:
            raise ValueError("snapshot_id must be a non-empty string")
        if type(self.phase) is not EvaluationPhase:
            raise ValueError("phase must be an EvaluationPhase")
        if type(self.task_position) is not int or self.task_position <= 0:
            raise ValueError("task_position must be a positive integer")
        if type(self.observations) is not tuple or any(
            type(observation) is not TestObservation for observation in self.observations
        ):
            raise ValueError("observations must be a tuple of TestObservation values")
        if self.phase is EvaluationPhase.ATTEMPT:
            if type(self.attempt_number) is not int or self.attempt_number <= 0:
                raise ValueError("attempt_number must be an exact positive integer")
        elif self.attempt_number is not None:
            raise ValueError("only attempt snapshots can have attempt_number")
        invocation_ids = [observation.invocation_id for observation in self.observations]
        if len(invocation_ids) != len(set(invocation_ids)):
            raise ValueError("snapshot invocation ids must be unique")
        test_partition_ids = [
            (observation.test_id, observation.partition)
            for observation in self.observations
        ]
        if len(test_partition_ids) != len(set(test_partition_ids)):
            raise ValueError("snapshot test ids must be unique within each partition")


def derive_evaluation_partition_verdicts(
    observations: tuple[TestObservation, ...],
) -> tuple[EvaluationPartitionVerdict, ...]:
    """Derive safe target/regression verdicts without consulting private details."""
    if type(observations) is not tuple or any(
        type(observation) is not TestObservation for observation in observations
    ):
        raise ValueError("observations must be a tuple of TestObservation values")
    partitioned = tuple(
        observation for observation in observations if observation.partition is not None
    )
    if partitioned and len(partitioned) != len(observations):
        raise ValueError("partitioned evaluation cannot mix unpartitioned observations")
    verdicts: list[EvaluationPartitionVerdict] = []
    for partition in (EvaluationPartition.TARGET, EvaluationPartition.REGRESSION):
        selected = tuple(
            observation
            for observation in partitioned
            if observation.partition is partition
        )
        if not selected:
            continue
        if any(
            observation.attribution is EvaluationAttribution.INFRASTRUCTURE
            or observation.outcome is TestOutcome.NOT_RUN
            for observation in selected
        ):
            status = EvaluationPartitionStatus.INFRASTRUCTURE_FAILURE
        elif all(observation.outcome is TestOutcome.PASS for observation in selected):
            status = EvaluationPartitionStatus.PASS
        else:
            status = EvaluationPartitionStatus.FAIL
        verdicts.append(EvaluationPartitionVerdict(partition, status))
    return tuple(verdicts)


@dataclass(frozen=True)
class EvaluationInvocationScalar:
    """Scalar-only diagnostics; not test identifiers or an alternative verdict."""

    ordinal: int
    partition: EvaluationPartition | None
    execution_state: TestExecutionState
    process_exit_code: int | None
    # No trusted count instrument exists in the current evaluator. Unknown is
    # deliberately not zero. A future instrument needs its own reviewed schema.
    collected_test_count: None = None
    executed_test_count: None = None

    def __post_init__(self) -> None:
        if type(self.ordinal) is not int or self.ordinal <= 0:
            raise ValueError("scalar invocation ordinal must be a positive integer")
        if self.partition is not None and type(self.partition) is not EvaluationPartition:
            raise ValueError("scalar partition must be exact EvaluationPartition or None")
        if type(self.execution_state) is not TestExecutionState:
            raise ValueError("scalar execution_state must be exact TestExecutionState")
        if self.process_exit_code is not None and type(self.process_exit_code) is not int:
            raise ValueError("scalar process exit code must be an integer or unknown")
        if self.collected_test_count is not None or self.executed_test_count is not None:
            raise ValueError("count witnesses are unavailable in this scalar schema")

    def as_dict(self) -> dict[str, object]:
        self.__post_init__()
        return {
            "ordinal": self.ordinal,
            "partition": None if self.partition is None else self.partition.value,
            "execution_state": self.execution_state.value,
            "process_exit_code": self.process_exit_code,
            "process_exit_code_status": (
                "UNKNOWN" if self.process_exit_code is None else "OBSERVED"
            ),
            "collected_test_count": None,
            "executed_test_count": None,
            "count_witness_status": "UNKNOWN_NO_TRUSTED_COUNT_INSTRUMENT",
        }


@dataclass(frozen=True)
class PrivateTestDetail:
    invocation_id: str
    stdout: str
    stderr: str
    # Trusted producer's docker-wait value, never parsed from evaluator prose.
    # Excluded from legacy equality/repr; safe projection selects only this scalar.
    process_exit_code: int | None = field(default=None, compare=False, repr=False)

    def __post_init__(self) -> None:
        if type(self.invocation_id) is not str or not self.invocation_id:
            raise ValueError("invocation_id must be a non-empty string")
        if self.process_exit_code is not None and type(self.process_exit_code) is not int:
            raise ValueError("process exit code must be an integer or unknown")
        for field_name in ("stdout", "stderr"):
            if type(getattr(self, field_name)) is not str:
                raise ValueError(f"{field_name} must be a string")


@dataclass(frozen=True)
class PrivateEvaluationResult:
    snapshot: EvaluationSnapshot
    correctness: TaskCorrectnessVerdict
    details: tuple[PrivateTestDetail, ...]

    def __post_init__(self) -> None:
        if type(self.snapshot) is not EvaluationSnapshot:
            raise ValueError("snapshot must be an EvaluationSnapshot")
        if type(self.correctness) is not TaskCorrectnessVerdict:
            raise ValueError("correctness must be a TaskCorrectnessVerdict")
        if type(self.details) is not tuple or any(
            type(detail) is not PrivateTestDetail for detail in self.details
        ):
            raise ValueError("details must be a tuple of PrivateTestDetail values")


@dataclass(frozen=True)
class EvaluationExecutionResult:
    private_result: PrivateEvaluationResult
    guard_assets_verified: bool
    evaluator_containers_removed: bool
    phase_evidence_id: str
    invocation_evidence_ids: tuple[str, ...]
    infrastructure_failure_reason: str | None = None
    semantic_commitment: EvaluationSemanticCommitment | None = field(
        default=None,
        compare=False,
        repr=False,
    )

    def __post_init__(self) -> None:
        if type(self.private_result) is not PrivateEvaluationResult:
            raise ValueError("private_result must be a PrivateEvaluationResult")
        for field_name in ("guard_assets_verified", "evaluator_containers_removed"):
            if type(getattr(self, field_name)) is not bool:
                raise ValueError(f"{field_name} must be a bool")
        if type(self.phase_evidence_id) is not str or not self.phase_evidence_id:
            raise ValueError("phase_evidence_id must be a non-empty string")
        if type(self.invocation_evidence_ids) is not tuple or any(
            type(evidence_id) is not str or not evidence_id
            for evidence_id in self.invocation_evidence_ids
        ):
            raise ValueError("invocation_evidence_ids must be a tuple of non-empty strings")
        if self.infrastructure_failure_reason is not None and (
            type(self.infrastructure_failure_reason) is not str
            or not self.infrastructure_failure_reason
        ):
            raise ValueError("infrastructure_failure_reason must be a non-empty string or None")
        if self.semantic_commitment is not None and type(
            self.semantic_commitment
        ) is not EvaluationSemanticCommitment:
            raise ValueError(
                "semantic_commitment must be an EvaluationSemanticCommitment or None"
            )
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
class EvaluatorSemanticDescriptor:
    """Safe evaluator identity supplied by the harness on an evaluation request."""

    evaluator_id: str
    evaluator_runtime_sha256: str
    evaluator_configuration_sha256: str

    def __post_init__(self) -> None:
        validate_stable_identifier("evaluator_id", self.evaluator_id)
        require_lowercase_sha256(
            "evaluator_runtime_sha256",
            self.evaluator_runtime_sha256,
        )
        require_lowercase_sha256(
            "evaluator_configuration_sha256",
            self.evaluator_configuration_sha256,
        )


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
    candidate_python_path: PurePosixPath = PurePosixPath(".")
    repository_source: TaskRepositorySource | None = None
    evaluator_semantic_descriptor: EvaluatorSemanticDescriptor | None = field(
        default=None,
        compare=False,
        repr=False,
    )
    cancellation_signal: object | None = field(
        default=None,
        compare=False,
        repr=False,
    )

    def __post_init__(self) -> None:
        if not isinstance(self.policy_resolution_id, str) or not self.policy_resolution_id:
            raise ValueError("policy_resolution_id must be a non-empty string")
        if not isinstance(self.policies, ResolvedPolicies):
            raise ValueError("policies must be ResolvedPolicies")
        if self.evaluator_semantic_descriptor is not None and type(
            self.evaluator_semantic_descriptor
        ) is not EvaluatorSemanticDescriptor:
            raise ValueError(
                "evaluator_semantic_descriptor must be an "
                "EvaluatorSemanticDescriptor or None"
            )
        if self.cancellation_signal is not None and (
            not callable(getattr(self.cancellation_signal, "is_set", None))
            or not callable(getattr(self.cancellation_signal, "set", None))
        ):
            raise ValueError("cancellation_signal must expose callable is_set() and set()")
        if (
            not isinstance(self.candidate_python_path, PurePosixPath)
            or self.candidate_python_path.is_absolute()
            or ".." in self.candidate_python_path.parts
        ):
            raise ValueError("candidate_python_path must be a normalized relative path")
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
        if (
            any(guard.repository_test is not None for guard in self.authoritative_guards)
            and self.repository_source is None
        ):
            raise ValueError("repository-test evaluation requires a task repository source")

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
    test_partition_ids = tuple(
        (observation.test_id, observation.partition) for observation in observations
    )
    if len(test_partition_ids) != len(set(test_partition_ids)):
        raise ValueError("evaluation observation test ids must be unique within each partition")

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
        if observation.partition is not invocation.partition:
            raise ValueError("evaluation observation partition does not match its invocation")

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


class CandidateSurfaceDiagnosticBranch(str, Enum):
    CANDIDATE_ROOT = "candidate_root"
    PRE_SNAPSHOT_SCAN = "pre_snapshot_scan"
    COPY_SPECIAL_FILE = "copy_special_file"
    POST_SNAPSHOT_SCAN = "post_snapshot_scan"
    OVERLAY_BINDING_VALIDATION = "overlay_binding_validation"
    OVERLAY_CANDIDATE_TARGET = "overlay_candidate_target"
    OVERLAY_SNAPSHOT_TARGET = "overlay_snapshot_target"
    OVERLAY_STAGED_SOURCE = "overlay_staged_source"
    OVERLAY_PLACEHOLDER = "overlay_placeholder"
    OVERLAY_PREEXISTING = "overlay_preexisting"
    OVERLAY_CONTENT_HASH = "overlay_content_hash"


class CandidateSurfaceEntryKind(str, Enum):
    SYMLINK = "symlink"
    SPECIAL_FILE = "special_file"
    REGULAR_FILE = "regular_file"
    DIRECTORY = "directory"
    ROOT_NOT_DIRECTORY = "root_not_directory"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class CandidateSurfaceDiagnostic:
    """Safe observation of a check; no path, target, message, or content bytes.

    The digest identifies only a lexical candidate-relative entry. Entry kind
    describes that candidate entry, including when another overlay copy fails.
    """

    branch: CandidateSurfaceDiagnosticBranch
    relative_path_sha256: str | None
    entry_kind: CandidateSurfaceEntryKind

    def __post_init__(self) -> None:
        if type(self.branch) is not CandidateSurfaceDiagnosticBranch:
            raise ValueError("candidate surface branch must be typed")
        if type(self.entry_kind) is not CandidateSurfaceEntryKind:
            raise ValueError("candidate surface entry kind must be typed")
        digest = self.relative_path_sha256
        if digest is not None and (type(digest) is not str or len(digest) != 64
                or any(c not in "0123456789abcdef" for c in digest)):
            raise ValueError("candidate relative path digest must be lowercase SHA256")


def candidate_surface_diagnostic_projection(value: object) -> dict | None:
    """Revalidate even a forged/mutated typed object before exporting facts."""
    if type(value) is not CandidateSurfaceDiagnostic:
        return None
    try:
        checked = CandidateSurfaceDiagnostic(value.branch, value.relative_path_sha256, value.entry_kind)
        return {"branch": checked.branch.value,
            "relative_path_sha256": checked.relative_path_sha256,
            "entry_kind": checked.entry_kind.value}
    except Exception:
        return None


@dataclass(frozen=True)
class GuardAssetDivergenceEvidence:
    reason: str
    origin: GuardAssetDivergenceOrigin
    actor: IncidentActor
    evidence_integrity: bool = True
    candidate_surface_diagnostic: CandidateSurfaceDiagnostic | None = None

    def __post_init__(self) -> None:
        if type(self.reason) is not str or not self.reason:
            raise ValueError("reason must be a non-empty string")
        if type(self.origin) is not GuardAssetDivergenceOrigin:
            raise ValueError("origin must be a GuardAssetDivergenceOrigin")
        if type(self.actor) is not IncidentActor:
            raise ValueError("actor must be an IncidentActor")
        if type(self.evidence_integrity) is not bool:
            raise ValueError("evidence_integrity must be a bool")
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
        if self.candidate_surface_diagnostic is not None and (
            self.origin is not GuardAssetDivergenceOrigin.PROTECTED_CANDIDATE_SURFACE
            or candidate_surface_diagnostic_projection(self.candidate_surface_diagnostic) is None
        ):
            raise ValueError("candidate surface diagnostic requires typed protected candidate evidence")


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
        candidate_surface_diagnostic: CandidateSurfaceDiagnostic | None = None,
    ) -> GuardAssetDivergence:
        safe_diagnostic = (candidate_surface_diagnostic
            if candidate_surface_diagnostic_projection(candidate_surface_diagnostic) is not None else None)
        return cls(
            reason,
            evidence=GuardAssetDivergenceEvidence(
                reason,
                GuardAssetDivergenceOrigin.PROTECTED_CANDIDATE_SURFACE,
                actor,
                candidate_surface_diagnostic=safe_diagnostic,
            ),
            lifecycle_evidence=lifecycle_evidence,
        )
