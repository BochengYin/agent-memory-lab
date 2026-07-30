"""Immutable ExperimentPlan and scheduled BenchmarkRun declarations."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from enum import Enum
from pathlib import PurePosixPath

from agent_memory_lab.models.agent_setup import ResolvedAgentHook
from agent_memory_lab.models.benchmark import CodeStatePolicy
from agent_memory_lab.models.evaluator_catalog import EvaluatorResourceProfile
from agent_memory_lab.models.memory import validate_stable_identifier
from agent_memory_lab.models.policies import (
    AttemptPolicy,
    PhaseDeadlinePolicy,
    ResolvedPolicies,
)
from agent_memory_lab.models.tool_mediator import AuthoritativeToolDescriptor


class SchedulingPolicy(str, Enum):
    BALANCED_INTERLEAVED = "balanced_interleaved"
    SEQUENTIAL_DIAGNOSTIC = "sequential_diagnostic"


class FormalExecutionDispatchPolicy(str, Enum):
    """Manifest-bound ordering policy for formal BenchmarkRun dispatch."""

    PROVIDER_LANES_FIFO = "provider_lanes_fifo"


class VariantRole(str, Enum):
    PRODUCTION = "production"
    CALIBRATION = "calibration"
    DIAGNOSTIC = "diagnostic"


class ExecutionNetworkMode(str, Enum):
    """The only network surfaces an execution role may receive."""

    NONE = "none"
    DECLARED_PROVIDER_GATEWAYS_ONLY = "declared_provider_gateways_only"


@dataclass(frozen=True)
class ExperimentVariant:
    variant_id: str
    mechanism_id: str
    role: VariantRole = VariantRole.PRODUCTION

    def __post_init__(self) -> None:
        validate_stable_identifier("variant_id", self.variant_id)
        validate_stable_identifier("mechanism_id", self.mechanism_id)
        if type(self.role) is not VariantRole:
            raise ValueError("role must be a VariantRole")


@dataclass(frozen=True)
class ExperimentPlan:
    plan_id: str
    suite_id: str
    suite_version: str
    scenario_ids: tuple[str, ...]
    coding_agent_ids: tuple[str, ...]
    variants: tuple[ExperimentVariant, ...]
    repetitions: int
    scheduling_policy: SchedulingPolicy
    randomization_seed: int
    attempt_policy_override: AttemptPolicy | None = None
    phase_deadline_policy_override: PhaseDeadlinePolicy | None = None
    max_replacement_blocks: int = 0
    suite_content_sha256: str | None = None

    def __post_init__(self) -> None:
        for name in ("plan_id", "suite_id", "suite_version"):
            validate_stable_identifier(name, getattr(self, name))
        _validate_identifier_tuple("scenario_ids", self.scenario_ids)
        _validate_identifier_tuple("coding_agent_ids", self.coding_agent_ids)
        if (
            type(self.variants) is not tuple
            or not self.variants
            or any(type(variant) is not ExperimentVariant for variant in self.variants)
        ):
            raise ValueError("variants must be a non-empty tuple of ExperimentVariant values")
        variant_ids = tuple(variant.variant_id for variant in self.variants)
        if len(variant_ids) != len(set(variant_ids)):
            raise ValueError("variant ids must be unique")
        if (
            isinstance(self.repetitions, bool)
            or not isinstance(self.repetitions, int)
            or self.repetitions <= 0
        ):
            raise ValueError("repetitions must be a positive integer")
        if type(self.scheduling_policy) is not SchedulingPolicy:
            raise ValueError("scheduling_policy must be a SchedulingPolicy")
        if (
            isinstance(self.randomization_seed, bool)
            or not isinstance(self.randomization_seed, int)
            or self.randomization_seed < 0
        ):
            raise ValueError("randomization_seed must be a non-negative integer")
        if self.attempt_policy_override is not None and not isinstance(
            self.attempt_policy_override, AttemptPolicy
        ):
            raise ValueError("attempt_policy_override must be an AttemptPolicy or None")
        if self.phase_deadline_policy_override is not None and not isinstance(
            self.phase_deadline_policy_override, PhaseDeadlinePolicy
        ):
            raise ValueError("phase_deadline_policy_override must be a PhaseDeadlinePolicy or None")
        if (
            isinstance(self.max_replacement_blocks, bool)
            or not isinstance(self.max_replacement_blocks, int)
            or self.max_replacement_blocks < 0
        ):
            raise ValueError("max_replacement_blocks must be a non-negative integer")
        if self.suite_content_sha256 is not None and (
            len(self.suite_content_sha256) != 64
            or any(character not in "0123456789abcdef" for character in self.suite_content_sha256)
        ):
            raise ValueError("suite_content_sha256 must be a lowercase SHA-256 digest or None")
        if self.scheduling_policy is SchedulingPolicy.BALANCED_INTERLEAVED:
            if len(self.variants) < 2:
                raise ValueError("balanced comparison requires at least two variants")
            if self.policy_overrides_present:
                raise ValueError("a plan with policy overrides cannot be comparative")

    @property
    def comparative(self) -> bool:
        return self.scheduling_policy is SchedulingPolicy.BALANCED_INTERLEAVED

    @property
    def policy_overrides_present(self) -> bool:
        return (
            self.attempt_policy_override is not None
            or self.phase_deadline_policy_override is not None
        )


@dataclass(frozen=True)
class ScheduledBenchmarkRun:
    run_id: str
    block_id: str
    coding_agent_id: str
    scenario_id: str
    repetition: int
    variant_id: str
    planned_ordinal: int

    def __post_init__(self) -> None:
        for name in (
            "run_id",
            "block_id",
            "coding_agent_id",
            "scenario_id",
            "variant_id",
        ):
            validate_stable_identifier(name, getattr(self, name))
        for name in ("repetition", "planned_ordinal"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ValueError(f"{name} must be a positive integer")


@dataclass(frozen=True)
class ComparisonBlock:
    block_id: str
    coding_agent_id: str
    scenario_id: str
    repetition: int
    planned_block_ordinal: int
    runs: tuple[ScheduledBenchmarkRun, ...]

    def __post_init__(self) -> None:
        for name in ("block_id", "coding_agent_id", "scenario_id"):
            validate_stable_identifier(name, getattr(self, name))
        for name in ("repetition", "planned_block_ordinal"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ValueError(f"{name} must be a positive integer")
        if type(self.runs) is not tuple or not self.runs:
            raise ValueError("runs must be a non-empty tuple")
        if any(
            run.block_id != self.block_id
            or run.coding_agent_id != self.coding_agent_id
            or run.scenario_id != self.scenario_id
            or run.repetition != self.repetition
            for run in self.runs
        ):
            raise ValueError("every run must match its comparison block identity")
        variant_ids = tuple(run.variant_id for run in self.runs)
        if len(variant_ids) != len(set(variant_ids)):
            raise ValueError("a comparison block cannot repeat a variant")


@dataclass(frozen=True)
class ExperimentSchedule:
    plan_id: str
    randomization_seed: int
    comparative: bool
    blocks: tuple[ComparisonBlock, ...]

    def __post_init__(self) -> None:
        validate_stable_identifier("plan_id", self.plan_id)
        if (
            isinstance(self.randomization_seed, bool)
            or not isinstance(self.randomization_seed, int)
            or self.randomization_seed < 0
        ):
            raise ValueError("randomization_seed must be a non-negative integer")
        if type(self.comparative) is not bool:
            raise ValueError("comparative must be a bool")
        if type(self.blocks) is not tuple or not self.blocks:
            raise ValueError("blocks must be a non-empty tuple")
        if tuple(block.planned_block_ordinal for block in self.blocks) != tuple(
            range(1, len(self.blocks) + 1)
        ):
            raise ValueError("comparison block ordinals must be consecutive")
        run_ordinals = tuple(run.planned_ordinal for run in self.runs)
        if run_ordinals != tuple(range(1, len(run_ordinals) + 1)):
            raise ValueError("run ordinals must be consecutive")
        run_ids = tuple(run.run_id for run in self.runs)
        if len(run_ids) != len(set(run_ids)):
            raise ValueError("scheduled run ids must be unique")

    @property
    def runs(self) -> tuple[ScheduledBenchmarkRun, ...]:
        return tuple(run for block in self.blocks for run in block.runs)


@dataclass(frozen=True)
class FormalExecutionLane:
    """One provider-isolated FIFO lane derived from the planned schedule."""

    lane_id: str
    lane_ordinal: int
    coding_agent_id: str
    provider_id: str
    ordered_run_ids: tuple[str, ...]

    def __post_init__(self) -> None:
        for name in ("lane_id", "coding_agent_id", "provider_id"):
            validate_stable_identifier(name, getattr(self, name))
        if (
            isinstance(self.lane_ordinal, bool)
            or not isinstance(self.lane_ordinal, int)
            or self.lane_ordinal <= 0
        ):
            raise ValueError("lane_ordinal must be a positive integer")
        _validate_identifier_tuple("ordered_run_ids", self.ordered_run_ids)
        expected_lane_id = f"lane:{self.provider_id}:{self.coding_agent_id}"
        if self.lane_id != expected_lane_id:
            raise ValueError("lane_id must bind the provider identity and CodingAgent identity")


@dataclass(frozen=True)
class FormalExecutionLaneProtocol:
    """Exact parallelism and FIFO constraints covered by formal authorization."""

    dispatch_policy: FormalExecutionDispatchPolicy
    max_concurrent_benchmark_runs: int
    max_concurrent_per_lane: int
    strict_serial_per_provider: bool
    lanes: tuple[FormalExecutionLane, ...]

    def __post_init__(self) -> None:
        if type(self.dispatch_policy) is not FormalExecutionDispatchPolicy:
            raise ValueError("dispatch_policy must be a FormalExecutionDispatchPolicy")
        if (
            isinstance(self.max_concurrent_benchmark_runs, bool)
            or not isinstance(self.max_concurrent_benchmark_runs, int)
            or not 1 <= self.max_concurrent_benchmark_runs <= 2
        ):
            raise ValueError("max_concurrent_benchmark_runs must be an integer from 1 to 2")
        if self.max_concurrent_per_lane != 1:
            raise ValueError("max_concurrent_per_lane must be exactly 1")
        if self.strict_serial_per_provider is not True:
            raise ValueError("strict_serial_per_provider must be true")
        if (
            type(self.lanes) is not tuple
            or not self.lanes
            or len(self.lanes) > 2
            or any(type(lane) is not FormalExecutionLane for lane in self.lanes)
        ):
            raise ValueError("lanes must contain one or two FormalExecutionLane values")
        if self.max_concurrent_benchmark_runs != len(self.lanes):
            raise ValueError(
                "max_concurrent_benchmark_runs must equal the number of provider lanes"
            )
        if tuple(lane.lane_ordinal for lane in self.lanes) != tuple(range(1, len(self.lanes) + 1)):
            raise ValueError("lane ordinals must be consecutive")
        for name, identities in (
            ("lane", tuple(lane.lane_id for lane in self.lanes)),
            ("CodingAgent", tuple(lane.coding_agent_id for lane in self.lanes)),
            ("provider", tuple(lane.provider_id for lane in self.lanes)),
        ):
            if len(identities) != len(set(identities)):
                raise ValueError(f"{name} identities must be unique across formal lanes")
        run_ids = tuple(run_id for lane in self.lanes for run_id in lane.ordered_run_ids)
        if len(run_ids) != len(set(run_ids)):
            raise ValueError("a BenchmarkRun may belong to only one formal lane")


@dataclass(frozen=True)
class ScenarioContentPin:
    scenario_id: str
    content_sha256: str
    coding_task_count: int
    code_state_policy: CodeStatePolicy
    coding_task_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        validate_stable_identifier("scenario_id", self.scenario_id)
        if len(self.content_sha256) != 64 or any(
            character not in "0123456789abcdef" for character in self.content_sha256
        ):
            raise ValueError("content_sha256 must be a lowercase SHA-256 digest")
        if (
            isinstance(self.coding_task_count, bool)
            or not isinstance(self.coding_task_count, int)
            or self.coding_task_count <= 0
        ):
            raise ValueError("coding_task_count must be positive")
        if type(self.code_state_policy) is not CodeStatePolicy:
            raise ValueError("code_state_policy must be a CodeStatePolicy")
        if self.coding_task_ids:
            _validate_identifier_tuple("coding_task_ids", self.coding_task_ids)
            if len(self.coding_task_ids) != self.coding_task_count:
                raise ValueError("coding_task_ids must match coding_task_count")
        elif type(self.coding_task_ids) is not tuple:
            raise ValueError("coding_task_ids must be a tuple")


RuntimeParameterValue = str | int | float | bool
_SECRET_MODEL_PARAMETER_NAME_MARKERS = (
    "api_key",
    "access_token",
    "authorization",
    "auth_token",
    "bearer_token",
    "cookie",
    "credential",
    "password",
    "refresh_token",
    "secret",
    "session_token",
)


@dataclass(frozen=True, eq=False)
class ModelRequestParameter:
    """One explicit provider request parameter included in formal authorization."""

    name: str
    value: RuntimeParameterValue

    def __post_init__(self) -> None:
        validate_stable_identifier("model request parameter name", self.name)
        if any(marker in self.name.casefold() for marker in _SECRET_MODEL_PARAMETER_NAME_MARKERS):
            raise ValueError("model request parameters cannot contain credential material")
        if type(self.value) not in (str, int, float, bool):
            raise ValueError("model request parameter value must be a JSON scalar")
        if isinstance(self.value, str) and (not self.value or "\x00" in self.value):
            raise ValueError("string model request parameter values must be non-empty")
        if isinstance(self.value, float) and not math.isfinite(self.value):
            raise ValueError("float model request parameter values must be finite")

    def __eq__(self, other: object) -> bool:
        return (
            type(other) is ModelRequestParameter
            and self.name == other.name
            and type(self.value) is type(other.value)
            and self.value == other.value
            and (
                not isinstance(self.value, float)
                or math.copysign(1.0, self.value) == math.copysign(1.0, other.value)
            )
        )

    def __hash__(self) -> int:
        value_identity = (
            type(self.value).__name__,
            self.value,
            math.copysign(1.0, self.value) if isinstance(self.value, float) else None,
        )
        return hash((self.name, value_identity))


@dataclass(frozen=True)
class RuntimeCliVersionPin:
    cli_id: str
    executable_path: str
    version: str

    def __post_init__(self) -> None:
        validate_stable_identifier("cli_id", self.cli_id)
        _validate_absolute_runtime_path("executable_path", self.executable_path)
        _validate_runtime_text("version", self.version)


@dataclass(frozen=True)
class RuntimeDependencyVersionPin:
    name: str
    version: str

    def __post_init__(self) -> None:
        validate_stable_identifier("dependency name", self.name)
        _validate_runtime_text("version", self.version)


@dataclass(frozen=True)
class RuntimeToolPin:
    evidence_id: str
    executable: str
    version: str
    source_revision: str
    container_path: str
    content_sha256: str

    def __post_init__(self) -> None:
        validate_stable_identifier("tool evidence_id", self.evidence_id)
        validate_stable_identifier("tool executable", self.executable)
        _validate_runtime_text("tool version", self.version)
        if re.fullmatch(r"[0-9a-f]{40}", self.source_revision) is None:
            raise ValueError("tool source_revision must be a lowercase Git object id")
        _validate_absolute_runtime_path("tool container_path", self.container_path)
        _validate_sha256("tool content_sha256", self.content_sha256)


@dataclass(frozen=True)
class RuntimeContainerImageDeclaration:
    reference: str
    content_id: str
    platform: str
    python_version: str
    node_version: str | None
    cli_versions: tuple[RuntimeCliVersionPin, ...]
    dependency_versions: tuple[RuntimeDependencyVersionPin, ...]
    tools: tuple[RuntimeToolPin, ...]

    def __post_init__(self) -> None:
        if re.fullmatch(r"[a-z0-9][a-z0-9._:/-]*@sha256:[0-9a-f]{64}", self.reference) is None:
            raise ValueError("runtime image reference must be digest-pinned")
        if re.fullmatch(r"sha256:[0-9a-f]{64}", self.content_id) is None:
            raise ValueError("runtime image content_id must be a SHA-256 content id")
        if re.fullmatch(r"[a-z0-9][a-z0-9._-]*/[a-z0-9][a-z0-9._-]*", self.platform) is None:
            raise ValueError("runtime image platform is invalid")
        _validate_runtime_text("python_version", self.python_version)
        if self.node_version is not None:
            _validate_runtime_text("node_version", self.node_version)
        _validate_unique_sorted_runtime_tuple(
            "cli_versions",
            self.cli_versions,
            RuntimeCliVersionPin,
            lambda value: value.cli_id,
        )
        _validate_unique_sorted_runtime_tuple(
            "dependency_versions",
            self.dependency_versions,
            RuntimeDependencyVersionPin,
            lambda value: value.name,
        )
        _validate_unique_sorted_runtime_tuple(
            "tools",
            self.tools,
            RuntimeToolPin,
            lambda value: value.evidence_id,
        )


@dataclass(frozen=True)
class RuntimeContractPin:
    """A secret-free identity and content hash for one runtime contract/profile."""

    contract_id: str
    content_sha256: str

    def __post_init__(self) -> None:
        validate_stable_identifier("runtime contract_id", self.contract_id)
        _validate_sha256("runtime contract content_sha256", self.content_sha256)


@dataclass(frozen=True)
class ExecutionEnvironmentRuntimeDeclaration:
    """Exact secret-free execution-environment values covered by authorization."""

    implementation_id: str
    implementation_version: str
    configuration_sha256: str
    agent_network_mode: ExecutionNetworkMode
    evaluator_network_mode: ExecutionNetworkMode
    model_gateway_contracts: tuple[RuntimeContractPin, ...]
    oauth_gateway_contracts: tuple[RuntimeContractPin, ...]
    credential_materialization_profiles: tuple[RuntimeContractPin, ...]
    mount_profile: RuntimeContractPin
    hook_relay_profile: RuntimeContractPin
    tool_mediator_profile: RuntimeContractPin
    cleanup_profile: RuntimeContractPin
    gateway_profile_contracts: tuple[RuntimeContractPin, ...] = ()
    attempt_gateway_policy_contracts: tuple[RuntimeContractPin, ...] = ()
    oauth_bootstrap_gateway_policy_contracts: tuple[RuntimeContractPin, ...] = ()
    project_oauth_source_profile: RuntimeContractPin | None = None

    def __post_init__(self) -> None:
        validate_stable_identifier(
            "execution environment implementation_id",
            self.implementation_id,
        )
        validate_stable_identifier(
            "execution environment implementation_version",
            self.implementation_version,
        )
        _validate_sha256(
            "execution environment configuration_sha256",
            self.configuration_sha256,
        )
        if type(self.agent_network_mode) is not ExecutionNetworkMode:
            raise ValueError("agent_network_mode must be an ExecutionNetworkMode")
        if type(self.evaluator_network_mode) is not ExecutionNetworkMode:
            raise ValueError("evaluator_network_mode must be an ExecutionNetworkMode")
        _validate_unique_sorted_runtime_tuple(
            "model_gateway_contracts",
            self.model_gateway_contracts,
            RuntimeContractPin,
            lambda value: value.contract_id,
        )
        _validate_unique_sorted_runtime_tuple(
            "oauth_gateway_contracts",
            self.oauth_gateway_contracts,
            RuntimeContractPin,
            lambda value: value.contract_id,
        )
        _validate_unique_sorted_runtime_tuple(
            "gateway_profile_contracts",
            self.gateway_profile_contracts,
            RuntimeContractPin,
            lambda value: value.contract_id,
        )
        _validate_unique_sorted_runtime_tuple(
            "attempt_gateway_policy_contracts",
            self.attempt_gateway_policy_contracts,
            RuntimeContractPin,
            lambda value: value.contract_id,
        )
        _validate_unique_sorted_runtime_tuple(
            "oauth_bootstrap_gateway_policy_contracts",
            self.oauth_bootstrap_gateway_policy_contracts,
            RuntimeContractPin,
            lambda value: value.contract_id,
        )
        _validate_unique_sorted_runtime_tuple(
            "credential_materialization_profiles",
            self.credential_materialization_profiles,
            RuntimeContractPin,
            lambda value: value.contract_id,
        )
        for name in (
            "mount_profile",
            "hook_relay_profile",
            "tool_mediator_profile",
            "cleanup_profile",
        ):
            if type(getattr(self, name)) is not RuntimeContractPin:
                raise ValueError(f"{name} must be a RuntimeContractPin")
        if (
            self.project_oauth_source_profile is not None
            and type(self.project_oauth_source_profile) is not RuntimeContractPin
        ):
            raise ValueError("project_oauth_source_profile must be a RuntimeContractPin or None")


@dataclass(frozen=True)
class CodingAgentRuntimeDeclaration:
    coding_agent_id: str
    provider_id: str
    model_id: str
    model_request_parameters: tuple[ModelRequestParameter, ...]
    image: RuntimeContainerImageDeclaration

    def __post_init__(self) -> None:
        validate_stable_identifier("coding_agent_id", self.coding_agent_id)
        validate_stable_identifier("provider_id", self.provider_id)
        validate_stable_identifier("model_id", self.model_id)
        _validate_unique_sorted_runtime_tuple(
            "model_request_parameters",
            self.model_request_parameters,
            ModelRequestParameter,
            lambda value: value.name,
        )
        if type(self.image) is not RuntimeContainerImageDeclaration:
            raise ValueError("image must be a RuntimeContainerImageDeclaration")


@dataclass(frozen=True)
class EvaluatorRuntimeDeclaration:
    evaluator_id: str
    configuration_sha256: str
    image: RuntimeContainerImageDeclaration

    def __post_init__(self) -> None:
        validate_stable_identifier("evaluator_id", self.evaluator_id)
        _validate_sha256("evaluator configuration_sha256", self.configuration_sha256)
        if type(self.image) is not RuntimeContainerImageDeclaration:
            raise ValueError("image must be a RuntimeContainerImageDeclaration")


@dataclass(frozen=True)
class EvaluatorCatalogRouteRuntimeDeclaration:
    binding_id: str
    scenario_id: str
    repository_revisions: tuple[str, ...]
    image: RuntimeContainerImageDeclaration
    resources: EvaluatorResourceProfile

    def __post_init__(self) -> None:
        validate_stable_identifier("evaluator catalog binding_id", self.binding_id)
        validate_stable_identifier("evaluator catalog scenario_id", self.scenario_id)
        if (
            type(self.repository_revisions) is not tuple
            or not self.repository_revisions
            or any(
                len(value) != 40 or any(character not in "0123456789abcdef" for character in value)
                for value in self.repository_revisions
            )
            or len(self.repository_revisions) != len(set(self.repository_revisions))
        ):
            raise ValueError(
                "repository_revisions must be unique lowercase 40-character Git object ids"
            )
        if type(self.image) is not RuntimeContainerImageDeclaration:
            raise ValueError("image must be a RuntimeContainerImageDeclaration")
        if type(self.resources) is not EvaluatorResourceProfile:
            raise ValueError("resources must be an EvaluatorResourceProfile")


@dataclass(frozen=True)
class EvaluatorCatalogRuntimeDeclaration:
    catalog_id: str
    content_sha256: str
    evaluator_id: str
    configuration_sha256: str
    routes: tuple[EvaluatorCatalogRouteRuntimeDeclaration, ...]

    def __post_init__(self) -> None:
        validate_stable_identifier("evaluator catalog_id", self.catalog_id)
        validate_stable_identifier("evaluator catalog evaluator_id", self.evaluator_id)
        _validate_sha256("evaluator catalog content_sha256", self.content_sha256)
        _validate_sha256(
            "evaluator catalog configuration_sha256",
            self.configuration_sha256,
        )
        _validate_unique_sorted_runtime_tuple(
            "evaluator catalog routes",
            self.routes,
            EvaluatorCatalogRouteRuntimeDeclaration,
            lambda value: value.binding_id,
            allow_empty=False,
        )
        identities = tuple(
            (route.scenario_id, revision)
            for route in self.routes
            for revision in route.repository_revisions
        )
        if len(identities) != len(set(identities)):
            raise ValueError("evaluator catalog routes must not overlap")


@dataclass(frozen=True)
class MechanismRuntimeDeclaration:
    mechanism_id: str
    configuration_sha256: str

    def __post_init__(self) -> None:
        validate_stable_identifier("mechanism_id", self.mechanism_id)
        _validate_sha256("mechanism configuration_sha256", self.configuration_sha256)


@dataclass(frozen=True)
class VariantRuntimeDeclaration:
    variant_id: str
    mechanism_id: str
    configuration_sha256: str

    def __post_init__(self) -> None:
        validate_stable_identifier("variant_id", self.variant_id)
        validate_stable_identifier("mechanism_id", self.mechanism_id)
        _validate_sha256("variant configuration_sha256", self.configuration_sha256)


@dataclass(frozen=True)
class FormalToolMediatorDeclaration:
    """Task-scoped authoritative tool authorization covered by a formal manifest."""

    run_id: str
    coding_task_id: str
    coding_agent_id: str
    mechanism_id: str
    descriptor: AuthoritativeToolDescriptor

    def __post_init__(self) -> None:
        for name in ("run_id", "coding_task_id", "coding_agent_id", "mechanism_id"):
            validate_stable_identifier(name, getattr(self, name))
        if type(self.descriptor) is not AuthoritativeToolDescriptor:
            raise ValueError("descriptor must be an AuthoritativeToolDescriptor")

    @property
    def identity(self) -> tuple[str, str, str, str, str]:
        return (
            self.run_id,
            self.coding_task_id,
            self.coding_agent_id,
            self.mechanism_id,
            self.descriptor.contribution_id,
        )


@dataclass(frozen=True)
class FormalHookDispatchDeclaration:
    """Task-scoped resolved native-hook authorization covered by a formal manifest."""

    run_id: str
    coding_task_id: str
    coding_agent_id: str
    mechanism_id: str
    contribution_id: str
    resolved_hook: ResolvedAgentHook

    def __post_init__(self) -> None:
        for name in (
            "run_id",
            "coding_task_id",
            "coding_agent_id",
            "mechanism_id",
            "contribution_id",
        ):
            validate_stable_identifier(name, getattr(self, name))
        if type(self.resolved_hook) is not ResolvedAgentHook:
            raise ValueError("resolved_hook must be a ResolvedAgentHook")

    @property
    def identity(self) -> tuple[str, str, str, str, str, str]:
        return (
            self.run_id,
            self.coding_task_id,
            self.coding_agent_id,
            self.mechanism_id,
            self.contribution_id,
            self.resolved_hook.hook_id,
        )


@dataclass(frozen=True)
class FormalRuntimeDeclaration:
    """Exact immutable runtime values covered by formal execution authorization."""

    coding_agents: tuple[CodingAgentRuntimeDeclaration, ...]
    evaluator: EvaluatorRuntimeDeclaration | None
    execution_environment: ExecutionEnvironmentRuntimeDeclaration
    mechanisms: tuple[MechanismRuntimeDeclaration, ...]
    variants: tuple[VariantRuntimeDeclaration, ...]
    hook_dispatches: tuple[FormalHookDispatchDeclaration, ...] = ()
    tool_mediators: tuple[FormalToolMediatorDeclaration, ...] = ()
    evaluator_catalog: EvaluatorCatalogRuntimeDeclaration | None = None

    def __post_init__(self) -> None:
        _validate_unique_sorted_runtime_tuple(
            "coding_agents",
            self.coding_agents,
            CodingAgentRuntimeDeclaration,
            lambda value: value.coding_agent_id,
            allow_empty=False,
        )
        if (self.evaluator is None) == (self.evaluator_catalog is None):
            raise ValueError("formal runtime must declare exactly one evaluator or catalog")
        if self.evaluator is not None and type(self.evaluator) is not EvaluatorRuntimeDeclaration:
            raise ValueError("evaluator must be an EvaluatorRuntimeDeclaration or None")
        if (
            self.evaluator_catalog is not None
            and type(self.evaluator_catalog) is not EvaluatorCatalogRuntimeDeclaration
        ):
            raise ValueError(
                "evaluator_catalog must be an EvaluatorCatalogRuntimeDeclaration or None"
            )
        if type(self.execution_environment) is not ExecutionEnvironmentRuntimeDeclaration:
            raise ValueError(
                "execution_environment must be an ExecutionEnvironmentRuntimeDeclaration"
            )
        _validate_unique_sorted_runtime_tuple(
            "mechanisms",
            self.mechanisms,
            MechanismRuntimeDeclaration,
            lambda value: value.mechanism_id,
            allow_empty=False,
        )
        _validate_unique_sorted_runtime_tuple(
            "variants",
            self.variants,
            VariantRuntimeDeclaration,
            lambda value: value.variant_id,
            allow_empty=False,
        )
        _validate_unique_sorted_runtime_tuple(
            "hook_dispatches",
            self.hook_dispatches,
            FormalHookDispatchDeclaration,
            lambda value: value.identity,
        )
        provider_by_agent_id = {
            agent.coding_agent_id: agent.provider_id for agent in self.coding_agents
        }
        if any(
            declaration.coding_agent_id not in provider_by_agent_id
            or declaration.resolved_hook.dispatch_policy.provider_id
            != provider_by_agent_id[declaration.coding_agent_id]
            for declaration in self.hook_dispatches
        ):
            raise ValueError("resolved hook provider identity must match its CodingAgent runtime")
        _validate_unique_sorted_runtime_tuple(
            "tool_mediators",
            self.tool_mediators,
            FormalToolMediatorDeclaration,
            lambda value: value.identity,
        )


@dataclass(frozen=True)
class ExperimentManifest:
    """Immutable plan resolution, optionally bound to an executable formal runtime."""

    schema_version: int
    plan: ExperimentPlan
    resolved_policies: ResolvedPolicies
    schedule: ExperimentSchedule
    scenario_content_pins: tuple[ScenarioContentPin, ...]
    suite_is_subset: bool
    estimated_max_duration_seconds: int
    runtime_declaration: FormalRuntimeDeclaration | None = None
    execution_lane_protocol: FormalExecutionLaneProtocol | None = None

    def __post_init__(self) -> None:
        if self.schema_version not in (3, 4, 5, 6):
            raise ValueError("ExperimentManifest schema_version must be one of 3, 4, 5, or 6")
        if self.runtime_declaration is not None:
            catalog_bound = self.runtime_declaration.evaluator_catalog is not None
            if self.schema_version in (3, 5) and catalog_bound:
                raise ValueError("schema_version 3 or 5 cannot contain an evaluator catalog")
            if self.schema_version in (4, 6) and not catalog_bound:
                raise ValueError("schema_version 4 or 6 requires an evaluator catalog")
            if self.schema_version in (5, 6):
                if type(self.execution_lane_protocol) is not FormalExecutionLaneProtocol:
                    raise ValueError(
                        "runtime schema_version 5 or 6 requires an execution lane protocol"
                    )
            elif self.execution_lane_protocol is not None:
                raise ValueError(
                    "legacy runtime schema_version 3 or 4 cannot contain an execution lane protocol"
                )
        else:
            if self.schema_version != 3:
                raise ValueError("an execution-neutral manifest must use schema_version 3")
            if self.execution_lane_protocol is not None:
                raise ValueError(
                    "an execution-neutral manifest cannot contain an execution lane protocol"
                )
        if self.schedule.plan_id != self.plan.plan_id:
            raise ValueError("schedule plan id must match ExperimentPlan")
        if self.schedule.randomization_seed != self.plan.randomization_seed:
            raise ValueError("schedule seed must match ExperimentPlan")
        if self.schedule.comparative is not self.plan.comparative:
            raise ValueError("schedule comparison verdict must match ExperimentPlan")
        if self.plan.comparative and not self.resolved_policies.comparative:
            raise ValueError("a comparative ExperimentPlan requires comparative policies")
        if self.plan.suite_content_sha256 is None:
            raise ValueError("ExperimentManifest requires a pinned suite content hash")
        if type(self.scenario_content_pins) is not tuple or not self.scenario_content_pins:
            raise ValueError("scenario_content_pins must be a non-empty tuple")
        if type(self.suite_is_subset) is not bool:
            raise ValueError("suite_is_subset must be a bool")
        pinned_ids = tuple(pin.scenario_id for pin in self.scenario_content_pins)
        if len(pinned_ids) != len(set(pinned_ids)) or set(pinned_ids) != set(
            self.plan.scenario_ids
        ):
            raise ValueError("scenario content pins must exactly cover the selected scenarios")
        variant_ids = {variant.variant_id for variant in self.plan.variants}
        agent_ids = set(self.plan.coding_agent_ids)
        scenario_ids = set(self.plan.scenario_ids)
        if any(run.variant_id not in variant_ids for run in self.schedule.runs):
            raise ValueError("schedule references a variant outside ExperimentPlan")
        if any(run.coding_agent_id not in agent_ids for run in self.schedule.runs):
            raise ValueError("schedule references a CodingAgent outside ExperimentPlan")
        if any(run.scenario_id not in scenario_ids for run in self.schedule.runs):
            raise ValueError("schedule references a scenario outside ExperimentPlan")
        if (
            isinstance(self.estimated_max_duration_seconds, bool)
            or not isinstance(self.estimated_max_duration_seconds, int)
            or self.estimated_max_duration_seconds <= 0
        ):
            raise ValueError("estimated_max_duration_seconds must be positive")
        if self.runtime_declaration is not None:
            if type(self.runtime_declaration) is not FormalRuntimeDeclaration:
                raise ValueError("runtime_declaration must be a FormalRuntimeDeclaration or None")
            _validate_runtime_coverage(
                self.plan,
                self.schedule,
                self.scenario_content_pins,
                self.runtime_declaration,
            )
            if self.execution_lane_protocol is not None:
                _validate_execution_lane_protocol_coverage(
                    self.schedule,
                    self.runtime_declaration,
                    self.execution_lane_protocol,
                )


def _validate_identifier_tuple(name: str, values: object) -> None:
    if type(values) is not tuple or not values or any(type(value) is not str for value in values):
        raise ValueError(f"{name} must be a non-empty tuple of identifiers")
    for value in values:
        validate_stable_identifier(name, value)
    if len(values) != len(set(values)):
        raise ValueError(f"{name} must be unique")


def _validate_runtime_coverage(
    plan: ExperimentPlan,
    schedule: ExperimentSchedule,
    scenario_content_pins: tuple[ScenarioContentPin, ...],
    runtime: FormalRuntimeDeclaration,
) -> None:
    if {agent.coding_agent_id for agent in runtime.coding_agents} != set(plan.coding_agent_ids):
        raise ValueError("runtime CodingAgents must exactly cover ExperimentPlan")
    planned_mechanisms = {variant.mechanism_id for variant in plan.variants}
    if {mechanism.mechanism_id for mechanism in runtime.mechanisms} != planned_mechanisms:
        raise ValueError("runtime mechanisms must exactly cover ExperimentPlan")
    planned_variants = {variant.variant_id: variant for variant in plan.variants}
    runtime_variants = {variant.variant_id: variant for variant in runtime.variants}
    if set(runtime_variants) != set(planned_variants):
        raise ValueError("runtime variants must exactly cover ExperimentPlan")
    if any(
        runtime_variants[variant_id].mechanism_id != planned.mechanism_id
        for variant_id, planned in planned_variants.items()
    ):
        raise ValueError("runtime Variant mechanism identities must match ExperimentPlan")
    scheduled_runs = {run.run_id: run for run in schedule.runs}
    scenario_pins = {pin.scenario_id: pin for pin in scenario_content_pins}
    agent_runtimes = {agent.coding_agent_id: agent for agent in runtime.coding_agents}
    for hook_dispatch in runtime.hook_dispatches:
        scheduled_run = scheduled_runs.get(hook_dispatch.run_id)
        if scheduled_run is None:
            raise ValueError("runtime hook dispatch run_id must exist in ExperimentSchedule")
        planned_variant = planned_variants[scheduled_run.variant_id]
        if (
            hook_dispatch.coding_agent_id != scheduled_run.coding_agent_id
            or hook_dispatch.mechanism_id != planned_variant.mechanism_id
        ):
            raise ValueError(
                "runtime hook dispatch agent and mechanism must match its scheduled run"
            )
        scenario_pin = scenario_pins[scheduled_run.scenario_id]
        if hook_dispatch.coding_task_id not in scenario_pin.coding_task_ids:
            raise ValueError(
                "runtime hook dispatch coding_task_id must exist in its scheduled scenario"
            )
    for mediator in runtime.tool_mediators:
        scheduled_run = scheduled_runs.get(mediator.run_id)
        if scheduled_run is None:
            raise ValueError("runtime tool mediator run_id must exist in ExperimentSchedule")
        planned_variant = planned_variants[scheduled_run.variant_id]
        if (
            mediator.coding_agent_id != scheduled_run.coding_agent_id
            or mediator.mechanism_id != planned_variant.mechanism_id
        ):
            raise ValueError(
                "runtime tool mediator agent and mechanism must match its scheduled run"
            )
        scenario_pin = scenario_pins[scheduled_run.scenario_id]
        if mediator.coding_task_id not in scenario_pin.coding_task_ids:
            raise ValueError(
                "runtime tool mediator coding_task_id must exist in its scheduled scenario"
            )
        descriptor = mediator.descriptor
        agent_image = agent_runtimes[mediator.coding_agent_id].image
        if not any(
            tool.evidence_id == descriptor.artifact_evidence_id
            and tool.executable == descriptor.artifact_executable
            and tool.version == descriptor.artifact_version
            and tool.source_revision == descriptor.artifact_source_revision
            and tool.container_path == str(descriptor.artifact_path)
            and tool.content_sha256 == descriptor.artifact_content_sha256
            for tool in agent_image.tools
        ):
            raise ValueError("runtime tool mediator artifact must belong to its CodingAgent image")


def _validate_execution_lane_protocol_coverage(
    schedule: ExperimentSchedule,
    runtime: FormalRuntimeDeclaration,
    protocol: FormalExecutionLaneProtocol,
) -> None:
    provider_by_agent_id = {
        agent.coding_agent_id: agent.provider_id for agent in runtime.coding_agents
    }
    ordered_agent_ids = tuple(dict.fromkeys(run.coding_agent_id for run in schedule.runs))
    if set(ordered_agent_ids) != set(provider_by_agent_id):
        raise ValueError(
            "execution lanes must exactly cover the scheduled CodingAgent runtime identities"
        )
    expected_lanes = tuple(
        (
            f"lane:{provider_by_agent_id[agent_id]}:{agent_id}",
            ordinal,
            agent_id,
            provider_by_agent_id[agent_id],
            tuple(run.run_id for run in schedule.runs if run.coding_agent_id == agent_id),
        )
        for ordinal, agent_id in enumerate(ordered_agent_ids, start=1)
    )
    observed_lanes = tuple(
        (
            lane.lane_id,
            lane.lane_ordinal,
            lane.coding_agent_id,
            lane.provider_id,
            lane.ordered_run_ids,
        )
        for lane in protocol.lanes
    )
    if observed_lanes != expected_lanes:
        expected_provider_pairs = tuple(
            (agent_id, provider_by_agent_id[agent_id]) for agent_id in ordered_agent_ids
        )
        observed_provider_pairs = tuple(
            (lane.coding_agent_id, lane.provider_id) for lane in protocol.lanes
        )
        if observed_provider_pairs != expected_provider_pairs:
            raise ValueError(
                "execution lane CodingAgent/provider identity must match the runtime declaration"
            )
        raise ValueError(
            "execution lane ordered run ids must exactly preserve the ExperimentSchedule order"
        )


def _validate_runtime_text(name: str, value: object) -> None:
    if (
        not isinstance(value, str)
        or not value
        or len(value) > 255
        or "\x00" in value
        or any(ord(character) < 32 or ord(character) == 127 for character in value)
    ):
        raise ValueError(f"{name} must be non-empty text without control characters")


def _validate_absolute_runtime_path(name: str, value: object) -> None:
    if not isinstance(value, str):
        raise ValueError(f"{name} must be an absolute POSIX path")
    path = PurePosixPath(value)
    if (
        not path.is_absolute()
        or path == PurePosixPath("/")
        or ".." in path.parts
        or "\x00" in value
        or "," in value
    ):
        raise ValueError(f"{name} must be an absolute POSIX path")


def _validate_sha256(name: str, value: object) -> None:
    if (
        not isinstance(value, str)
        or len(value) != 64
        or any(character not in "0123456789abcdef" for character in value)
    ):
        raise ValueError(f"{name} must be a lowercase SHA-256 digest")


def _validate_unique_sorted_runtime_tuple(
    name: str,
    values: object,
    value_type: type,
    identity,
    *,
    allow_empty: bool = True,
) -> None:
    if (
        type(values) is not tuple
        or (not allow_empty and not values)
        or any(type(value) is not value_type for value in values)
    ):
        qualifier = "a tuple" if allow_empty else "a non-empty tuple"
        raise ValueError(f"{name} must be {qualifier} of {value_type.__name__} values")
    identities = tuple(identity(value) for value in values)
    if len(identities) != len(set(identities)):
        raise ValueError(f"{name} identities must be unique")
    if identities != tuple(sorted(identities)):
        raise ValueError(f"{name} must use canonical identity order")
