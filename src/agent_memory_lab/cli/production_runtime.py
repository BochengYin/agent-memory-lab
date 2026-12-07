"""Fail-closed production composition for the checked core-v1 batch plan."""

from __future__ import annotations

import hashlib
import json
import tempfile
from dataclasses import dataclass, replace
from enum import StrEnum
from pathlib import Path, PurePosixPath
from typing import Any

from agent_memory_lab.authentication import (
    AgentProvider,
    CredentialBootstrapMethod,
    OfficialOAuthMaterializationContract,
)
from agent_memory_lab.benchmark_suite.policy_resolution import resolve_suite_policies
from agent_memory_lab.cli.build_application import (
    ExecutionAgentImageBinding,
    ExecutionEnvironmentConstructionSpec,
    ExecutionEvaluatorBinding,
    ExecutionEvaluatorCatalogBinding,
    FormalRuntimeBindings,
)
from agent_memory_lab.cli.oauth_feasibility_binding import (
    OAuthFeasibilityLiveEnvelope,
    OAuthFeasibilityRuntimeBinding,
    build_oauth_gateway_feasibility_runtime_contract,
    parse_oauth_feasibility_live_envelope,
)
from agent_memory_lab.execution.codex_workspace_write_seccomp import (
    CODEX_WORKSPACE_WRITE_SECCOMP_CONTRACT,
    CodexWorkspaceWriteSeccompError,
)
from agent_memory_lab.execution.container_image_admission import (
    ContainerCliVersion,
    ContainerDependencyVersion,
    ContainerImageAdmissionError,
    ContainerImageAdmissionRequest,
    ContainerImageRole,
    ContainerToolArtifact,
    TrustedContainerImageAdmission,
    inspect_and_admit_container_image,
)
from agent_memory_lab.execution.hook_dispatch_relay import (
    HARNESS_HOOK_RELAY_IMPLEMENTATION_ID,
    HARNESS_HOOK_RELAY_PROFILE_CONTENT_SHA256,
)
from agent_memory_lab.execution.oauth_feasibility_live_evidence import (
    parse_passing_oauth_feasibility_evidence_payload,
)
from agent_memory_lab.execution.provider_hook_live_evidence import (
    ProviderHookProviderEvidence,
    parse_provider_hook_live_result,
)
from agent_memory_lab.execution.tool_mediator import (
    HARNESS_TOOL_MEDIATOR_IMPLEMENTATION_ID,
    HARNESS_TOOL_MEDIATOR_PROFILE_CONTENT_SHA256,
)
from agent_memory_lab.experiment_orchestrator.formal_admission import (
    FormalAgentRuntime,
    FormalEvaluatorCatalog,
    FormalEvaluatorCatalogRoute,
    FormalMemoryMechanismFactory,
)
from agent_memory_lab.experiment_orchestrator.plan_experiment import PlannedExperiment
from agent_memory_lab.implementations.agents.claude_code.agent import ClaudeCodeAgent
from agent_memory_lab.implementations.agents.codex.agent import CodexCodingAgent
from agent_memory_lab.implementations.agents.codex.declared_gateway import (
    CODEX_DECLARED_GATEWAY_INVOCATION_PROFILE_CONTENT_SHA256,
)
from agent_memory_lab.implementations.authentication.project_oauth_materialization import (
    ProjectOAuthMaterializationProfile,
    build_project_oauth_materialization_profile,
)
from agent_memory_lab.implementations.authentication.project_oauth_source_runtime import (
    ProjectOAuthSourceRuntimeConfiguration,
    parse_project_oauth_source_runtime_configuration,
)
from agent_memory_lab.implementations.evaluators.pytest_evaluator import PytestEvaluator
from agent_memory_lab.implementations.evaluators.swebench_evaluator import SWEBenchEvaluator
from agent_memory_lab.implementations.execution.production_docker import (
    ProductionDockerExecutionEnvironmentRuntime,
)
from agent_memory_lab.implementations.memory_mechanisms.ai_wiki_no_router import (
    AIWikiNoRouterMemory,
)
from agent_memory_lab.implementations.memory_mechanisms.none import NoneMemoryMechanism
from agent_memory_lab.implementations.memory_mechanisms.self_improvement_loop import (
    SelfImprovementLoopMemory,
)
from agent_memory_lab.model_gateway.attempt_grant import ModelRuntimeDeclaration
from agent_memory_lab.model_gateway.bootstrap import (
    OAuthBootstrapGatewayPolicy,
    parse_oauth_bootstrap_policy_payload,
)
from agent_memory_lab.model_gateway.policy import (
    AttemptGatewayPolicy,
    parse_attempt_gateway_policy_payload,
)
from agent_memory_lab.model_gateway.production_sidecar import (
    PRODUCTION_GATEWAY_SIDECAR_SOURCE_SHA256,
    build_production_gateway_sidecar_program,
)
from agent_memory_lab.model_gateway.profile import (
    ProductionGatewayProfile,
    production_gateway_profile_content_sha256,
)
from agent_memory_lab.models.experiment import (
    ExecutionEnvironmentRuntimeDeclaration,
    ExecutionNetworkMode,
    ModelRequestParameter,
    RuntimeContractPin,
)
from agent_memory_lab.models.evaluator_catalog import EvaluatorCatalog
from agent_memory_lab.models.hook_dispatch import HookCadenceEffectEvidence
from agent_memory_lab.repository_scenario.evaluator_catalog import (
    load_evaluator_catalog,
    load_evaluator_catalog_metadata,
)
from agent_memory_lab.scheduler.balanced import build_experiment_schedule

DEFAULT_PRODUCTION_RUNTIME_LOCK_PATH = Path(__file__).with_name("core_v1_batch_1.runtime-lock.json")
DEFAULT_LONG_V1_EVALUATOR_CATALOG_PATH = (
    Path(__file__).resolve().parents[3]
    / "benchmarks"
    / "coding_agent_memory_continuity"
    / "suites"
    / "long-v1"
    / "evaluator-catalog.yaml"
)
DEFAULT_LONG_V1_EVALUATOR_IMAGE_BUILD_LOCK_PATH = (
    Path(__file__).resolve().parents[3]
    / "tools"
    / "long_v1_evaluator_images"
    / "image-build.lock.json"
)
LONG_V1_EVALUATOR_CATALOG_CONTENT_SHA256 = (
    "eb25f45917745a4c29b0dea0a3b9e6b3b4f1e6055ec87b5f08940d22ee4a6f74"
)
LONG_V1_EVALUATOR_IMAGE_BUILD_LOCK_CONTENT_SHA256 = (
    "4ef30b653a3ba418bfce790397896065ef6bc6953b9398f437451f64805535da"
)
_RUNTIME_LOCK_SCHEMA_VERSION = "agent-memory-lab.production-runtime-lock/v3"
_GATEWAY_PROFILE_AGGREGATE_SCHEMA_VERSION = (
    "agent-memory-lab.production-gateway-profile-aggregate/v1"
)
_CREDENTIAL_MATERIALIZER_AGGREGATE_SCHEMA_VERSION = (
    "agent-memory-lab.production-credential-materializer-aggregate/v1"
)
_CODEX_NATIVE_OAUTH_EXECUTABLE = PurePosixPath(
    "/usr/local/lib/node_modules/@openai/codex/node_modules/"
    "@openai/codex-linux-arm64/vendor/aarch64-unknown-linux-musl/bin/codex"
)
_CODEX_APP_SERVER_USER_AGENT = (
    "agent-memory-lab/0.144.1 (Debian 12.0.0; aarch64) unknown " "(agent-memory-lab; v8.1)"
)


_REQUIRED_PIN_IDS = (
    "claude-declared-gateways-oauth-refresh",
    "claude-model-configuration",
    "claude-provider-native-hook-cadence-effect",
    "codex-declared-gateways-oauth-refresh",
    "codex-model-configuration",
    "codex-provider-native-hook-cadence-effect",
    "production-agent-image",
    "production-credential-materializer-evidence",
    "production-declared-gateway-image",
    "production-declared-gateway-profile",
    "production-evaluator-image",
    "production-execution-environment",
    "production-project-oauth-source",
)


@dataclass(frozen=True)
class _LockedImage:
    evidence_pin_id: str
    expected_content_id: str
    request: ContainerImageAdmissionRequest


@dataclass(frozen=True)
class _LockedAgent:
    coding_agent_id: str
    provider_id: str
    executable_path: str
    requested_model_id: str
    resolved_model_id: str
    model_request_parameters: tuple[ModelRequestParameter, ...]
    model_evidence_pin_id: str
    hook_evidence: HookCadenceEffectEvidence
    hook_evidence_pin_id: str
    image: _LockedImage


@dataclass(frozen=True)
class _LockedEvaluator:
    evaluator_id: str
    configuration_sha256: str
    image: _LockedImage


@dataclass(frozen=True)
class _LockedMechanism:
    mechanism_id: str
    configuration_sha256: str


@dataclass(frozen=True)
class _LockedGatewayProfile:
    coding_agent_id: str
    provider: AgentProvider
    attempt_gateway_policy: AttemptGatewayPolicy
    oauth_bootstrap_gateway_policy: OAuthBootstrapGatewayPolicy
    model_gateway_contract: RuntimeContractPin
    oauth_gateway_contract: RuntimeContractPin
    credential_materialization_contract: ProjectOAuthMaterializationProfile
    requested_scopes: tuple[str, ...]
    bootstrap_method: CredentialBootstrapMethod
    profile_contract_id: str
    profile_content_sha256: str

    @property
    def credential_materialization_profile(self) -> RuntimeContractPin:
        return RuntimeContractPin(
            self.credential_materialization_contract.profile_contract_id,
            self.credential_materialization_contract.profile_content_sha256,
        )


@dataclass(frozen=True)
class _LockedRuntime:
    agents: tuple[_LockedAgent, ...]
    evaluator: _LockedEvaluator
    mechanisms: tuple[_LockedMechanism, ...]
    gateway_image: _LockedImage
    gateway_profiles: tuple[_LockedGatewayProfile, ...]
    project_oauth_source: ProjectOAuthSourceRuntimeConfiguration
    execution_environment: ExecutionEnvironmentRuntimeDeclaration


class ProductionRuntimeGate(StrEnum):
    """A typed reason production bindings cannot yet be constructed."""

    UNSUPPORTED_PLAN = "unsupported_plan"
    RUNTIME_LOCK_UNAVAILABLE = "runtime_lock_unavailable"
    RUNTIME_LOCK_INVALID = "runtime_lock_invalid"
    FEASIBILITY_EVIDENCE_INCOMPLETE = "feasibility_evidence_incomplete"
    IMAGE_ADMISSION_FAILED = "image_admission_failed"
    ENVIRONMENT_ADAPTER_UNAVAILABLE = "environment_adapter_unavailable"


class _SupportedPlanKind(StrEnum):
    CANONICAL_BATCH = "canonical_batch"
    CLAUDE_D79_FORENSIC = "claude_d79_forensic"
    LONG_V1_BATCH = "long_v1_batch"


class ProductionRuntimeGateError(ValueError):
    """Production composition stopped before any formal run artifact was created."""

    def __init__(
        self,
        gate: ProductionRuntimeGate,
        *,
        missing_evidence_ids: tuple[str, ...] = (),
        detail: str,
    ) -> None:
        if type(gate) is not ProductionRuntimeGate:
            raise TypeError("gate must be a ProductionRuntimeGate")
        if type(missing_evidence_ids) is not tuple or any(
            not isinstance(value, str) or not value for value in missing_evidence_ids
        ):
            raise TypeError("missing_evidence_ids must be a tuple of non-empty strings")
        if not isinstance(detail, str) or not detail:
            raise TypeError("detail must be a non-empty string")
        self.gate = gate
        self.missing_evidence_ids = missing_evidence_ids
        missing = (
            "; missing exact inputs: " + ", ".join(missing_evidence_ids)
            if missing_evidence_ids
            else ""
        )
        super().__init__(f"production runtime gate {gate.value}: {detail}{missing}")


def load_production_formal_runtime(
    planned_experiment: PlannedExperiment,
    *,
    runtime_lock_path: Path = DEFAULT_PRODUCTION_RUNTIME_LOCK_PATH,
) -> FormalRuntimeBindings:
    """Resolve exact production bindings, or stop at a typed feasibility gate."""

    if type(planned_experiment) is not PlannedExperiment:
        raise TypeError("planned_experiment must be a PlannedExperiment")
    if not isinstance(runtime_lock_path, Path):
        raise TypeError("runtime_lock_path must be a Path")
    plan_kind = _require_supported_plan(planned_experiment)
    if not runtime_lock_path.is_file():
        raise ProductionRuntimeGateError(
            ProductionRuntimeGate.RUNTIME_LOCK_UNAVAILABLE,
            missing_evidence_ids=(str(runtime_lock_path),),
            detail="the exact repo-owned runtime lock is unavailable",
        )
    lock = _load_runtime_lock(runtime_lock_path)
    _require_lock_plan(lock["plan"], planned_experiment, plan_kind=plan_kind)
    missing = tuple(
        entry["pin_id"] for entry in lock["required_pins"] if entry["content_sha256"] is None
    )
    if missing:
        raise ProductionRuntimeGateError(
            ProductionRuntimeGate.FEASIBILITY_EVIDENCE_INCOMPLETE,
            missing_evidence_ids=missing,
            detail="exact production inputs are not all pinned",
        )
    pins = {entry["pin_id"]: entry["content_sha256"] for entry in lock["required_pins"]}
    evaluator_catalog = _load_long_v1_evaluator_catalog(planned_experiment, plan_kind)
    try:
        runtime = _select_locked_runtime(
            _parse_locked_runtime(lock["runtime"], pins),
            planned_experiment,
            plan_kind=plan_kind,
        )
    except (KeyError, TypeError, ValueError) as error:
        raise ProductionRuntimeGateError(
            ProductionRuntimeGate.RUNTIME_LOCK_INVALID,
            detail=f"the production runtime declaration is invalid: {error}",
        ) from error
    return _compose_runtime_bindings(runtime, evaluator_catalog=evaluator_catalog)


def load_learning_production_runtime_base(
    planned_experiment: PlannedExperiment,
    *,
    historical_gateway_sidecar_source_sha256: str,
    runtime_lock_path: Path = DEFAULT_PRODUCTION_RUNTIME_LOCK_PATH,
) -> FormalRuntimeBindings:
    """Load frozen static pins while rebinding only the current learning sidecar.

    This does not reuse the historical formal admission for the changed sidecar.
    The returned runtime is only a base for fresh phase-specific learning probes;
    those probes and a new exact production manifest remain mandatory.
    """

    if type(planned_experiment) is not PlannedExperiment:
        raise TypeError("planned_experiment must be a PlannedExperiment")
    if not _is_sha256(historical_gateway_sidecar_source_sha256):
        raise ValueError("historical gateway sidecar digest must be SHA-256")
    if not isinstance(runtime_lock_path, Path):
        raise TypeError("runtime_lock_path must be a Path")
    plan_kind = _require_supported_plan(planned_experiment)
    if plan_kind is not _SupportedPlanKind.LONG_V1_BATCH:
        raise ProductionRuntimeGateError(
            ProductionRuntimeGate.UNSUPPORTED_PLAN,
            detail="learning runtime base requires the frozen long-v1 plan",
        )
    if not runtime_lock_path.is_file():
        raise ProductionRuntimeGateError(
            ProductionRuntimeGate.RUNTIME_LOCK_UNAVAILABLE,
            missing_evidence_ids=(str(runtime_lock_path),),
            detail="the exact repo-owned runtime lock is unavailable",
        )
    lock = _load_runtime_lock(runtime_lock_path)
    _require_lock_plan(lock["plan"], planned_experiment, plan_kind=plan_kind)
    missing = tuple(
        entry["pin_id"]
        for entry in lock["required_pins"]
        if entry["content_sha256"] is None
    )
    if missing:
        raise ProductionRuntimeGateError(
            ProductionRuntimeGate.FEASIBILITY_EVIDENCE_INCOMPLETE,
            missing_evidence_ids=missing,
            detail="exact production inputs are not all pinned",
        )
    pins = {entry["pin_id"]: entry["content_sha256"] for entry in lock["required_pins"]}
    evaluator_catalog = _load_long_v1_evaluator_catalog(planned_experiment, plan_kind)
    try:
        runtime = _select_locked_runtime(
            _parse_locked_runtime(
                lock["runtime"],
                pins,
                provider_hook_sidecar_source_sha256=(
                    historical_gateway_sidecar_source_sha256
                ),
            ),
            planned_experiment,
            plan_kind=plan_kind,
        )
    except (KeyError, TypeError, ValueError) as error:
        raise ProductionRuntimeGateError(
            ProductionRuntimeGate.RUNTIME_LOCK_INVALID,
            detail=f"the learning runtime base declaration is invalid: {error}",
        ) from error
    return _compose_runtime_bindings(
        runtime,
        evaluator_catalog=evaluator_catalog,
        rebind_current_gateway_sidecar=True,
    )


def load_learning_production_runtime_metadata_base(
    *,
    historical_gateway_sidecar_source_sha256: str,
    runtime_lock_path: Path = DEFAULT_PRODUCTION_RUNTIME_LOCK_PATH,
) -> FormalRuntimeBindings:
    """Compose frozen learning inputs without planning or expanding any suite.

    Exact lock-plan metadata and catalog/build-lock bytes retain the frozen
    commitments. Fresh selected-task validation, phase evidence and dispatch
    admission remain the responsibility of their existing callers.
    """
    if not _is_sha256(historical_gateway_sidecar_source_sha256):
        raise ValueError("historical gateway sidecar digest must be SHA-256")
    if not isinstance(runtime_lock_path, Path):
        raise TypeError("runtime_lock_path must be a Path")
    if not runtime_lock_path.is_file():
        raise ProductionRuntimeGateError(
            ProductionRuntimeGate.RUNTIME_LOCK_UNAVAILABLE,
            missing_evidence_ids=(str(runtime_lock_path),),
            detail="the exact repo-owned runtime lock is unavailable",
        )
    lock = _load_runtime_lock(runtime_lock_path)
    if lock["plan"] != _frozen_runtime_lock_plan():
        raise ProductionRuntimeGateError(
            ProductionRuntimeGate.UNSUPPORTED_PLAN,
            detail="the frozen learning runtime lock plan metadata differs",
        )
    missing = tuple(entry["pin_id"] for entry in lock["required_pins"]
                    if entry["content_sha256"] is None)
    if missing:
        raise ProductionRuntimeGateError(
            ProductionRuntimeGate.FEASIBILITY_EVIDENCE_INCOMPLETE,
            missing_evidence_ids=missing,
            detail="exact production inputs are not all pinned",
        )
    pins = {entry["pin_id"]: entry["content_sha256"] for entry in lock["required_pins"]}
    catalog = _load_frozen_long_v1_evaluator_catalog_metadata()
    try:
        runtime = _parse_locked_runtime(
            lock["runtime"], pins,
            provider_hook_sidecar_source_sha256=historical_gateway_sidecar_source_sha256,
        )
    except (KeyError, TypeError, ValueError) as error:
        raise ProductionRuntimeGateError(
            ProductionRuntimeGate.RUNTIME_LOCK_INVALID,
            detail=f"the learning runtime base declaration is invalid: {error}",
        ) from error
    # The original LONG_V1_BATCH runtime selection is the identity operation.
    return _compose_runtime_bindings(
        runtime, evaluator_catalog=catalog, rebind_current_gateway_sidecar=True,
    )


def _load_frozen_long_v1_evaluator_catalog_metadata() -> EvaluatorCatalog:
    try:
        catalog = load_evaluator_catalog_metadata(DEFAULT_LONG_V1_EVALUATOR_CATALOG_PATH)
        build_lock_sha256 = hashlib.sha256(
            DEFAULT_LONG_V1_EVALUATOR_IMAGE_BUILD_LOCK_PATH.read_bytes()
        ).hexdigest()
    except (OSError, ValueError) as error:
        raise ProductionRuntimeGateError(
            ProductionRuntimeGate.RUNTIME_LOCK_INVALID,
            detail=f"the long-v1 evaluator catalog is invalid: {error}",
        ) from error
    _require_frozen_long_v1_evaluator_catalog_identity(catalog, build_lock_sha256)
    return catalog


def _load_long_v1_evaluator_catalog(
    planned: PlannedExperiment,
    plan_kind: _SupportedPlanKind,
) -> EvaluatorCatalog | None:
    if plan_kind is not _SupportedPlanKind.LONG_V1_BATCH:
        return None
    try:
        catalog = load_evaluator_catalog(
            DEFAULT_LONG_V1_EVALUATOR_CATALOG_PATH,
            expanded_suite=planned.expanded_suite,
        )
        observed_build_lock_sha256 = hashlib.sha256(
            DEFAULT_LONG_V1_EVALUATOR_IMAGE_BUILD_LOCK_PATH.read_bytes()
        ).hexdigest()
    except (OSError, ValueError) as error:
        raise ProductionRuntimeGateError(
            ProductionRuntimeGate.RUNTIME_LOCK_INVALID,
            detail=f"the long-v1 evaluator catalog is invalid: {error}",
        ) from error
    _require_frozen_long_v1_evaluator_catalog_identity(catalog, observed_build_lock_sha256)
    return catalog


def _require_frozen_long_v1_evaluator_catalog_identity(
    catalog: EvaluatorCatalog, observed_build_lock_sha256: str,
) -> None:
    if (
        catalog.content_sha256 != LONG_V1_EVALUATOR_CATALOG_CONTENT_SHA256
        or observed_build_lock_sha256
        != LONG_V1_EVALUATOR_IMAGE_BUILD_LOCK_CONTENT_SHA256
        or catalog.catalog_id != "long-v1-evaluators-20260725"
        or catalog.evaluator_id != "swebench"
        or catalog.evaluator_configuration_sha256
        != "168f5a0411cf8ce663b543015f4fceac98c54cbb81978d6da2552285a3a67a70"
        or len(catalog.bindings) != 12
    ):
        raise ProductionRuntimeGateError(
            ProductionRuntimeGate.RUNTIME_LOCK_INVALID,
            detail="the long-v1 evaluator catalog identity differs from the admitted catalog",
        )


def _load_runtime_lock(path: Path) -> dict[str, Any]:
    try:
        encoded = path.read_text(encoding="utf-8")
        value = json.loads(
            encoded,
            object_pairs_hook=_unique_json_object,
            parse_constant=_reject_json_constant,
        )
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as error:
        raise ProductionRuntimeGateError(
            ProductionRuntimeGate.RUNTIME_LOCK_INVALID,
            detail=f"the production runtime lock is invalid: {error}",
        ) from error
    try:
        lock = _mapping_with_fields(
            value,
            "runtime lock",
            {"schema_version", "lock_id", "plan", "required_pins", "runtime"},
        )
        if lock["schema_version"] != _RUNTIME_LOCK_SCHEMA_VERSION:
            raise ValueError("runtime lock schema_version is unsupported")
        if lock["lock_id"] != "core-v1-batch-1-production-v1":
            raise ValueError("runtime lock_id is unsupported")
        lock["plan"] = _mapping_with_fields(
            lock["plan"],
            "runtime lock plan",
            {
                "plan_id",
                "suite_id",
                "suite_version",
                "suite_content_sha256",
                "scenario_ids",
                "coding_agent_ids",
                "mechanism_ids",
            },
        )
        entries = lock["required_pins"]
        if not isinstance(entries, list):
            raise ValueError("required_pins must be a list")
        parsed_entries = []
        for index, value in enumerate(entries):
            entry = _mapping_with_fields(
                value,
                f"required_pins[{index}]",
                {"pin_id", "content_sha256"},
            )
            if not isinstance(entry["pin_id"], str) or not entry["pin_id"]:
                raise ValueError(f"required_pins[{index}].pin_id must be non-empty")
            digest = entry["content_sha256"]
            if digest is not None and not _is_sha256(digest):
                raise ValueError(f"required_pins[{index}].content_sha256 must be null or SHA-256")
            parsed_entries.append(entry)
        if tuple(entry["pin_id"] for entry in parsed_entries) != _REQUIRED_PIN_IDS:
            raise ValueError("required_pins must exactly cover the canonical production inputs")
        lock["required_pins"] = parsed_entries
        return lock
    except (KeyError, TypeError, ValueError) as error:
        raise ProductionRuntimeGateError(
            ProductionRuntimeGate.RUNTIME_LOCK_INVALID,
            detail=f"the production runtime lock is invalid: {error}",
        ) from error


def _parse_locked_runtime(
    value: object,
    pins: dict[str, object],
    *,
    provider_hook_sidecar_source_sha256: str | None = None,
) -> _LockedRuntime:
    runtime = _mapping_with_fields(
        value,
        "runtime",
        {
            "agents",
            "evaluator",
            "gateway_image",
            "gateway_profiles",
            "mechanisms",
            "oauth_feasibility_live_results",
            "execution_environment",
            "provider_hook_live_result",
            "project_oauth_source",
        },
    )
    oauth_live_envelopes = _parse_oauth_feasibility_live_results(
        runtime["oauth_feasibility_live_results"],
        pins,
    )
    encoded_hook_result = json.dumps(
            runtime["provider_hook_live_result"],
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
    hook_result = parse_provider_hook_live_result(
        encoded_hook_result,
        **(
            {}
            if provider_hook_sidecar_source_sha256 is None
            else {
                "expected_production_gateway_sidecar_source_sha256": (
                    provider_hook_sidecar_source_sha256
                )
            }
        ),
    )
    provider_evidence = {item.provider_id: item for item in hook_result.providers}
    agents_raw = _list(runtime["agents"], "runtime.agents")
    agents = tuple(
        _parse_locked_agent(entry, pins, provider_evidence, index)
        for index, entry in enumerate(agents_raw)
    )
    if tuple(agent.coding_agent_id for agent in agents) != ("claude-code", "codex"):
        raise ValueError("runtime.agents must use canonical Claude/Codex order")
    evaluator = _parse_locked_evaluator(runtime["evaluator"], pins)
    mechanisms_raw = _list(runtime["mechanisms"], "runtime.mechanisms")
    mechanisms = tuple(
        _parse_locked_mechanism(entry, index) for index, entry in enumerate(mechanisms_raw)
    )
    if tuple(mechanism.mechanism_id for mechanism in mechanisms) != (
        "none",
        "ai_wiki_no_router@b6607b0-default-v1",
        "pskoett_self_improvement_loop@20e64cec-full-hooks-v1",
    ):
        raise ValueError("runtime.mechanisms must exactly cover core-v1 batch-1")
    project_oauth_source = parse_project_oauth_source_runtime_configuration(
        runtime["project_oauth_source"]
    )
    if pins["production-project-oauth-source"] != project_oauth_source.profile.content_sha256:
        raise ValueError("production project OAuth source pin differs from its declaration")
    if any(
        source.source_runtime_profile_contract_id != project_oauth_source.profile.contract_id
        or source.source_runtime_profile_content_sha256
        != project_oauth_source.profile.content_sha256
        for source in hook_result.project_oauth_sources
    ):
        raise ValueError("provider hook project OAuth lifecycle differs from " "the runtime source")
    environment = _parse_execution_environment(
        runtime["execution_environment"],
        pins,
    )
    if environment.project_oauth_source_profile != project_oauth_source.profile:
        raise ValueError("execution environment does not bind the project OAuth source")
    gateway_image = _parse_locked_image(
        runtime["gateway_image"],
        pins,
        expected_pin_id="production-declared-gateway-image",
        image_role=ContainerImageRole.GATEWAY,
    )
    gateway_profiles = _parse_locked_gateway_profiles(
        runtime["gateway_profiles"],
        pins=pins,
        agents=agents,
        environment=environment,
    )
    _require_locked_oauth_feasibility_bindings(
        envelopes=oauth_live_envelopes,
        agents=agents,
        profiles=gateway_profiles,
        project_oauth_source=project_oauth_source,
        production_gateway_sidecar_source_sha256=(
            PRODUCTION_GATEWAY_SIDECAR_SOURCE_SHA256
            if provider_hook_sidecar_source_sha256 is None
            else provider_hook_sidecar_source_sha256
        ),
    )
    return _LockedRuntime(
        agents=agents,
        evaluator=evaluator,
        mechanisms=mechanisms,
        gateway_image=gateway_image,
        gateway_profiles=gateway_profiles,
        project_oauth_source=project_oauth_source,
        execution_environment=environment,
    )


def _parse_oauth_feasibility_live_results(
    value: object,
    pins: dict[str, object],
) -> tuple[OAuthFeasibilityLiveEnvelope, OAuthFeasibilityLiveEnvelope]:
    raw = _mapping_with_fields(
        value,
        "runtime.oauth_feasibility_live_results",
        {"claude-code", "codex"},
    )
    parsed: list[OAuthFeasibilityLiveEnvelope] = []
    for provider, key, pin_id in (
        (
            AgentProvider.CLAUDE_CODE,
            "claude-code",
            "claude-declared-gateways-oauth-refresh",
        ),
        (
            AgentProvider.CODEX,
            "codex",
            "codex-declared-gateways-oauth-refresh",
        ),
    ):
        payload = raw[key]
        if type(payload) is not dict:
            raise ValueError(f"runtime OAuth feasibility result {key} must be an object")
        serialized = (
            json.dumps(
                payload,
                allow_nan=False,
                ensure_ascii=True,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
            + b"\n"
        )
        envelope = parse_oauth_feasibility_live_envelope(
            serialized,
            expected_provider=provider,
        )
        parse_passing_oauth_feasibility_evidence_payload(
            envelope.evidence,
            expected_provider=provider,
        )
        if pins[pin_id] != hashlib.sha256(serialized).hexdigest():
            raise ValueError(f"runtime OAuth feasibility result {key} differs from its pin")
        parsed.append(envelope)
    return parsed[0], parsed[1]


def _require_locked_oauth_feasibility_bindings(
    *,
    envelopes: tuple[
        OAuthFeasibilityLiveEnvelope,
        OAuthFeasibilityLiveEnvelope,
    ],
    agents: tuple[_LockedAgent, ...],
    profiles: tuple[_LockedGatewayProfile, ...],
    project_oauth_source: ProjectOAuthSourceRuntimeConfiguration,
    production_gateway_sidecar_source_sha256: str,
) -> None:
    if tuple(envelope.runtime_binding.provider for envelope in envelopes) != (
        AgentProvider.CLAUDE_CODE,
        AgentProvider.CODEX,
    ):
        raise ValueError("runtime OAuth feasibility results use noncanonical providers")
    if tuple(profile.provider for profile in profiles) != (
        AgentProvider.CLAUDE_CODE,
        AgentProvider.CODEX,
    ):
        raise ValueError("runtime OAuth feasibility profiles use noncanonical providers")
    bindings = tuple(envelope.runtime_binding for envelope in envelopes)
    if (
        len({value.harness_source_sha256 for value in bindings}) != 1
        or len({value.agent_image_content_id for value in bindings}) != 1
        or len({value.platform for value in bindings}) != 1
    ):
        raise ValueError("provider OAuth feasibility results do not share one image provenance")
    agents_by_id = {agent.coding_agent_id: agent for agent in agents}
    for envelope, profile in zip(envelopes, profiles, strict=True):
        agent = agents_by_id[profile.coding_agent_id]
        cli_id = "claude" if profile.provider is AgentProvider.CLAUDE_CODE else "codex"
        cli_versions = {value.cli_id: value for value in agent.image.request.expected_cli_versions}
        if set(cli_versions) != {"claude", "codex"}:
            raise ValueError("runtime Agent image lacks exact provider CLI identities")
        cli = cli_versions[cli_id]
        binding = envelope.runtime_binding
        materialization = profile.credential_materialization_contract
        expected = OAuthFeasibilityRuntimeBinding(
            provider=profile.provider,
            coding_agent_id=profile.coding_agent_id,
            harness_source_sha256=binding.harness_source_sha256,
            agent_image_content_id=agent.image.expected_content_id,
            platform=agent.image.request.expected_platform,
            cli_id=cli.cli_id,
            cli_version=cli.version,
            cli_executable_path=cli.executable_path,
            gateway_feasibility_contract=(
                build_oauth_gateway_feasibility_runtime_contract(
                    coding_agent_id=profile.coding_agent_id,
                    provider=profile.provider,
                    attempt_gateway_policy=(profile.attempt_gateway_policy),
                    oauth_bootstrap_gateway_policy=(profile.oauth_bootstrap_gateway_policy),
                    model_gateway_contract=(profile.model_gateway_contract),
                    oauth_gateway_contract=(profile.oauth_gateway_contract),
                    credential_materialization_profile=RuntimeContractPin(
                        materialization.profile_contract_id,
                        materialization.profile_content_sha256,
                    ),
                    project_oauth_source_profile=(project_oauth_source.profile),
                    production_gateway_sidecar_source_sha256=(
                        production_gateway_sidecar_source_sha256
                    ),
                )
            ),
            credential_materialization_profile=RuntimeContractPin(
                materialization.profile_contract_id,
                materialization.profile_content_sha256,
            ),
            project_oauth_source=project_oauth_source,
        )
        if binding != expected:
            raise ValueError(
                f"{profile.coding_agent_id} OAuth feasibility binding "
                "differs from the locked formal runtime"
            )


def _parse_locked_agent(
    value: object,
    pins: dict[str, object],
    provider_evidence: dict[str, ProviderHookProviderEvidence],
    index: int,
) -> _LockedAgent:
    label = f"runtime.agents[{index}]"
    raw = _mapping_with_fields(
        value,
        label,
        {
            "coding_agent_id",
            "provider_id",
            "executable_path",
            "requested_model_id",
            "resolved_model_id",
            "model_request_parameters",
            "model_evidence_pin_id",
            "hook_cadence_effect_evidence",
            "image",
        },
    )
    identity = _string(raw["coding_agent_id"], f"{label}.coding_agent_id")
    expected = {
        "claude-code": (
            "claude-code",
            "claude-model-configuration",
            "claude-provider-native-hook-cadence-effect",
            "claude-code-2.1.185-hooks",
            "claude",
        ),
        "codex": (
            "codex",
            "codex-model-configuration",
            "codex-provider-native-hook-cadence-effect",
            "codex-cli-0.144.1-hooks",
            "codex",
        ),
    }.get(identity)
    if expected is None:
        raise ValueError(f"{label}.coding_agent_id is unsupported")
    provider_id, model_pin_id, hook_pin_id, hook_version, cli_id = expected
    if raw["provider_id"] != provider_id or raw["model_evidence_pin_id"] != model_pin_id:
        raise ValueError(f"{label} provider/model evidence identity mismatch")
    executable = _absolute_path_text(raw["executable_path"], f"{label}.executable_path")
    parameters_raw = _list(
        raw["model_request_parameters"],
        f"{label}.model_request_parameters",
    )
    parameters = tuple(
        _parse_model_parameter(parameter, label, parameter_index)
        for parameter_index, parameter in enumerate(parameters_raw)
    )
    if tuple(parameter.name for parameter in parameters) != tuple(
        sorted(parameter.name for parameter in parameters)
    ):
        raise ValueError(f"{label}.model_request_parameters must use canonical order")
    hook_raw = _mapping_with_fields(
        raw["hook_cadence_effect_evidence"],
        f"{label}.hook_cadence_effect_evidence",
        {
            "evidence_id",
            "native_hook_contract_version",
            "content_sha256",
            "evidence_pin_id",
        },
    )
    evidence = provider_evidence.get(provider_id)
    if evidence is None:
        raise ValueError(f"{label} has no complete provider hook live evidence")
    if (
        hook_raw["evidence_pin_id"] != hook_pin_id
        or hook_raw["native_hook_contract_version"] != hook_version
        or evidence.native_hook_contract_version != hook_version
        or hook_raw["content_sha256"] != evidence.hook_cadence_effect_content_sha256
        or pins[hook_pin_id] != evidence.hook_cadence_effect_content_sha256
    ):
        raise ValueError(f"{label} evidence does not match its exact required pin")
    hook_evidence = HookCadenceEffectEvidence(
        evidence_id=_string(hook_raw["evidence_id"], f"{label}.hook evidence_id"),
        provider_id=provider_id,
        native_hook_contract_version=hook_version,
        content_sha256=_sha256(hook_raw["content_sha256"], f"{label}.hook content_sha256"),
    )
    image = _parse_locked_image(
        raw["image"],
        pins,
        expected_pin_id="production-agent-image",
        image_role=ContainerImageRole.AGENT,
    )
    if evidence.resolved_image_content_id != image.expected_content_id:
        raise ValueError(f"{label} live hook evidence image differs from the runtime image")
    cli_paths = {
        candidate.cli_id: str(candidate.executable_path)
        for candidate in image.request.expected_cli_versions
    }
    if cli_paths.get(cli_id) != executable:
        raise ValueError(f"{label}.executable_path is not the admitted provider CLI")
    requested_model_id = _string(raw["requested_model_id"], f"{label}.requested_model_id")
    resolved_model_id = _string(raw["resolved_model_id"], f"{label}.resolved_model_id")
    if (
        requested_model_id != evidence.requested_model_id
        or resolved_model_id != evidence.resolved_model_id
        or parameters != evidence.model_request_parameters
    ):
        raise ValueError(f"{label} model runtime differs from complete live evidence")
    expected_model_pin_payload = {
        "provider_id": provider_id,
        "native_hook_contract_version": evidence.native_hook_contract_version,
        "requested_model_id": requested_model_id,
        "resolved_model_id": resolved_model_id,
        "model_request_parameters": [
            {"name": parameter.name, "value": parameter.value} for parameter in parameters
        ],
        "strategy_evidence_sha256": list(evidence.strategy_evidence_sha256),
    }
    if provider_id == "codex":
        expected_model_pin_payload["declared_gateway_invocation_profile_content_sha256"] = (
            CODEX_DECLARED_GATEWAY_INVOCATION_PROFILE_CONTENT_SHA256
        )
    expected_model_pin = _canonical_content_sha256(expected_model_pin_payload)
    if pins[model_pin_id] != expected_model_pin:
        raise ValueError(f"{label} model pin does not bind exact live model evidence")
    return _LockedAgent(
        coding_agent_id=identity,
        provider_id=provider_id,
        executable_path=executable,
        requested_model_id=requested_model_id,
        resolved_model_id=resolved_model_id,
        model_request_parameters=parameters,
        model_evidence_pin_id=model_pin_id,
        hook_evidence=hook_evidence,
        hook_evidence_pin_id=hook_pin_id,
        image=image,
    )


def _parse_model_parameter(value: object, label: str, index: int) -> ModelRequestParameter:
    raw = _mapping_with_fields(
        value,
        f"{label}.model_request_parameters[{index}]",
        {"name", "value"},
    )
    return ModelRequestParameter(
        name=_string(raw["name"], f"{label}.model_request_parameters[{index}].name"),
        value=raw["value"],
    )


def _parse_locked_evaluator(value: object, pins: dict[str, object]) -> _LockedEvaluator:
    raw = _mapping_with_fields(
        value,
        "runtime.evaluator",
        {"evaluator_id", "configuration_sha256", "image"},
    )
    if raw["evaluator_id"] != "pytest":
        raise ValueError("core-v1 production composition only admits PytestEvaluator")
    return _LockedEvaluator(
        evaluator_id="pytest",
        configuration_sha256=_sha256(
            raw["configuration_sha256"],
            "runtime.evaluator.configuration_sha256",
        ),
        image=_parse_locked_image(
            raw["image"],
            pins,
            expected_pin_id="production-evaluator-image",
            image_role=ContainerImageRole.EVALUATOR,
        ),
    )


def _parse_locked_mechanism(value: object, index: int) -> _LockedMechanism:
    label = f"runtime.mechanisms[{index}]"
    raw = _mapping_with_fields(
        value,
        label,
        {"mechanism_id", "configuration_sha256"},
    )
    return _LockedMechanism(
        mechanism_id=_string(raw["mechanism_id"], f"{label}.mechanism_id"),
        configuration_sha256=_sha256(
            raw["configuration_sha256"],
            f"{label}.configuration_sha256",
        ),
    )


def _parse_locked_gateway_profiles(
    value: object,
    *,
    pins: dict[str, object],
    agents: tuple[_LockedAgent, ...],
    environment: ExecutionEnvironmentRuntimeDeclaration,
) -> tuple[_LockedGatewayProfile, ...]:
    entries = _list(value, "runtime.gateway_profiles")
    if len(entries) != 2:
        raise ValueError("runtime.gateway_profiles must exactly cover Claude and Codex")
    agents_by_id = {agent.coding_agent_id: agent for agent in agents}
    model_contracts = {value.contract_id: value for value in environment.model_gateway_contracts}
    oauth_contracts = {value.contract_id: value for value in environment.oauth_gateway_contracts}
    credential_materialization_profiles = {
        value.contract_id: value for value in environment.credential_materialization_profiles
    }
    profiles = tuple(
        _parse_locked_gateway_profile(
            entry,
            index=index,
            agents_by_id=agents_by_id,
            model_contracts=model_contracts,
            oauth_contracts=oauth_contracts,
            credential_materialization_profiles=(credential_materialization_profiles),
        )
        for index, entry in enumerate(entries)
    )
    if tuple(value.coding_agent_id for value in profiles) != (
        "claude-code",
        "codex",
    ):
        raise ValueError("runtime.gateway_profiles must use canonical Claude/Codex order")
    if (
        tuple(
            sorted(
                (value.model_gateway_contract for value in profiles),
                key=lambda value: value.contract_id,
            )
        )
        != environment.model_gateway_contracts
    ):
        raise ValueError("runtime.gateway_profiles do not exactly cover model gateway contracts")
    if (
        tuple(
            sorted(
                (value.oauth_gateway_contract for value in profiles),
                key=lambda value: value.contract_id,
            )
        )
        != environment.oauth_gateway_contracts
    ):
        raise ValueError("runtime.gateway_profiles do not exactly cover OAuth gateway contracts")
    if (
        tuple(
            sorted(
                (value.credential_materialization_profile for value in profiles),
                key=lambda value: value.contract_id,
            )
        )
        != environment.credential_materialization_profiles
    ):
        raise ValueError(
            "runtime.gateway_profiles do not exactly cover credential materialization profiles"
        )
    expected_profile_contracts = tuple(
        sorted(
            (
                RuntimeContractPin(
                    value.profile_contract_id,
                    value.profile_content_sha256,
                )
                for value in profiles
            ),
            key=lambda value: value.contract_id,
        )
    )
    if expected_profile_contracts != environment.gateway_profile_contracts:
        raise ValueError("runtime.gateway_profiles differ from gateway profile contracts")
    expected_attempt_contracts = tuple(
        sorted(
            (
                RuntimeContractPin(
                    value.attempt_gateway_policy.policy_id,
                    value.attempt_gateway_policy.canonical_sha256,
                )
                for value in profiles
            ),
            key=lambda value: value.contract_id,
        )
    )
    if expected_attempt_contracts != environment.attempt_gateway_policy_contracts:
        raise ValueError("runtime.gateway_profiles differ from Attempt gateway policy contracts")
    expected_bootstrap_contracts = tuple(
        sorted(
            (
                RuntimeContractPin(
                    value.oauth_bootstrap_gateway_policy.policy_id,
                    value.oauth_bootstrap_gateway_policy.canonical_sha256,
                )
                for value in profiles
            ),
            key=lambda value: value.contract_id,
        )
    )
    if expected_bootstrap_contracts != environment.oauth_bootstrap_gateway_policy_contracts:
        raise ValueError("runtime.gateway_profiles differ from OAuth bootstrap policy contracts")
    aggregate_sha256 = _canonical_content_sha256(
        {
            "schema_version": _GATEWAY_PROFILE_AGGREGATE_SCHEMA_VERSION,
            "gateway_profiles": [
                {
                    "coding_agent_id": value.coding_agent_id,
                    "provider": value.provider.value,
                    "profile_contract_id": value.profile_contract_id,
                    "profile_content_sha256": value.profile_content_sha256,
                }
                for value in profiles
            ],
        }
    )
    if pins["production-declared-gateway-profile"] != aggregate_sha256:
        raise ValueError("production declared gateway profile pin does not bind both profiles")
    materializer_aggregate_sha256 = _canonical_content_sha256(
        {
            "schema_version": _CREDENTIAL_MATERIALIZER_AGGREGATE_SCHEMA_VERSION,
            "credential_materialization_profiles": [
                {
                    "coding_agent_id": value.coding_agent_id,
                    "provider": value.provider.value,
                    "contract_id": (value.credential_materialization_profile.contract_id),
                    "profile_content_sha256": (
                        value.credential_materialization_profile.content_sha256
                    ),
                }
                for value in profiles
            ],
        }
    )
    if pins["production-credential-materializer-evidence"] != materializer_aggregate_sha256:
        raise ValueError(
            "production credential materializer pin does not bind both provider profiles"
        )
    return profiles


def _parse_locked_gateway_profile(
    value: object,
    *,
    index: int,
    agents_by_id: dict[str, _LockedAgent],
    model_contracts: dict[str, RuntimeContractPin],
    oauth_contracts: dict[str, RuntimeContractPin],
    credential_materialization_profiles: dict[str, RuntimeContractPin],
) -> _LockedGatewayProfile:
    label = f"runtime.gateway_profiles[{index}]"
    raw = _mapping_with_fields(
        value,
        label,
        {
            "coding_agent_id",
            "provider",
            "attempt_gateway_policy",
            "oauth_bootstrap_gateway_policy",
            "model_gateway_contract_id",
            "oauth_gateway_contract_id",
            "credential_materialization_profile_contract_id",
            "requested_scopes",
            "bootstrap_method",
            "profile_contract_id",
            "profile_content_sha256",
        },
    )
    coding_agent_id = _string(raw["coding_agent_id"], f"{label}.coding_agent_id")
    expected_provider = {
        "claude-code": AgentProvider.CLAUDE_CODE,
        "codex": AgentProvider.CODEX,
    }.get(coding_agent_id)
    if expected_provider is None or coding_agent_id not in agents_by_id:
        raise ValueError(f"{label}.coding_agent_id is unsupported")
    if raw["provider"] != expected_provider.value:
        raise ValueError(f"{label}.provider differs from its CodingAgent")
    model_contract_id = _string(
        raw["model_gateway_contract_id"],
        f"{label}.model_gateway_contract_id",
    )
    oauth_contract_id = _string(
        raw["oauth_gateway_contract_id"],
        f"{label}.oauth_gateway_contract_id",
    )
    credential_profile_contract_id = _string(
        raw["credential_materialization_profile_contract_id"],
        f"{label}.credential_materialization_profile_contract_id",
    )
    try:
        model_contract = model_contracts[model_contract_id]
        oauth_contract = oauth_contracts[oauth_contract_id]
        credential_materialization_profile = credential_materialization_profiles[
            credential_profile_contract_id
        ]
    except KeyError:
        raise ValueError(f"{label} names an undeclared gateway contract") from None
    scopes_raw = _list(raw["requested_scopes"], f"{label}.requested_scopes")
    requested_scopes = tuple(
        _string(scope, f"{label}.requested_scopes[{scope_index}]")
        for scope_index, scope in enumerate(scopes_raw)
    )
    if not requested_scopes or requested_scopes != tuple(sorted(set(requested_scopes))):
        raise ValueError(f"{label}.requested_scopes must use canonical unique order")
    try:
        bootstrap_method = CredentialBootstrapMethod(raw["bootstrap_method"])
    except (TypeError, ValueError):
        raise ValueError(f"{label}.bootstrap_method is unsupported") from None
    materialization_contract = build_project_oauth_materialization_profile(expected_provider)
    if (
        credential_materialization_profile.contract_id
        != materialization_contract.profile_contract_id
        or credential_materialization_profile.content_sha256
        != materialization_contract.profile_content_sha256
        or credential_profile_contract_id != materialization_contract.profile_contract_id
        or requested_scopes != materialization_contract.requested_scopes
        or bootstrap_method is not CredentialBootstrapMethod.APPROVED_PROJECT_OAUTH_SOURCE
    ):
        raise ValueError(
            f"{label} credential materialization profile differs from the "
            "approved project OAuth source"
        )
    return _LockedGatewayProfile(
        coding_agent_id=coding_agent_id,
        provider=expected_provider,
        attempt_gateway_policy=parse_attempt_gateway_policy_payload(raw["attempt_gateway_policy"]),
        oauth_bootstrap_gateway_policy=parse_oauth_bootstrap_policy_payload(
            raw["oauth_bootstrap_gateway_policy"]
        ),
        model_gateway_contract=model_contract,
        oauth_gateway_contract=oauth_contract,
        credential_materialization_contract=materialization_contract,
        requested_scopes=requested_scopes,
        bootstrap_method=bootstrap_method,
        profile_contract_id=_string(raw["profile_contract_id"], f"{label}.profile_contract_id"),
        profile_content_sha256=_sha256(
            raw["profile_content_sha256"], f"{label}.profile_content_sha256"
        ),
    )


def _build_official_oauth_materialization_contract(
    *,
    provider: AgentProvider,
    profile_contract_id: str,
    requested_scopes: tuple[str, ...],
    bootstrap_method: CredentialBootstrapMethod,
) -> OfficialOAuthMaterializationContract:
    contract = build_production_official_oauth_materialization_contract(provider)
    if (
        profile_contract_id != contract.profile_contract_id
        or requested_scopes != contract.requested_scopes
        or bootstrap_method is not contract.bootstrap_method
    ):
        raise ValueError(
            "credential materialization declaration differs from the frozen official OAuth "
            "contract"
        )
    return contract


def build_production_official_oauth_materialization_contract(
    provider: AgentProvider,
) -> OfficialOAuthMaterializationContract:
    """Return the authoritative frozen production OAuth contract for one provider."""

    if type(provider) is not AgentProvider:
        raise ValueError("provider must be an AgentProvider")
    expected = {
        AgentProvider.CLAUDE_CODE: (
            "claude-official-oauth-v1",
            (
                "org:create_api_key",
                "user:file_upload",
                "user:inference",
                "user:mcp_servers",
                "user:profile",
                "user:sessions:claude_code",
            ),
        ),
        AgentProvider.CODEX: (
            "codex-app-server-device-code-v1",
            ("openid", "profile"),
        ),
    }[provider]
    return OfficialOAuthMaterializationContract(
        provider=provider,
        profile_contract_id=expected[0],
        requested_scopes=expected[1],
        bootstrap_method=CredentialBootstrapMethod.OFFICIAL_BROWSER_CODE_ASSISTED,
        codex_native_executable=(
            _CODEX_NATIVE_OAUTH_EXECUTABLE if provider is AgentProvider.CODEX else None
        ),
        codex_app_server_user_agent=(
            _CODEX_APP_SERVER_USER_AGENT if provider is AgentProvider.CODEX else None
        ),
    )


def _parse_locked_image(
    value: object,
    pins: dict[str, object],
    *,
    expected_pin_id: str,
    image_role: ContainerImageRole,
) -> _LockedImage:
    raw = _mapping_with_fields(
        value,
        f"runtime image {expected_pin_id}",
        {
            "evidence_pin_id",
            "reference",
            "content_id",
            "platform",
            "python_version",
            "node_version",
            "cli_versions",
            "dependency_versions",
            "tools",
        },
    )
    if raw["evidence_pin_id"] != expected_pin_id or not _is_sha256(pins[expected_pin_id]):
        raise ValueError(f"runtime image does not bind {expected_pin_id}")
    cli_versions = tuple(
        _parse_cli_version(item, index)
        for index, item in enumerate(_list(raw["cli_versions"], "image.cli_versions"))
    )
    dependencies = tuple(
        _parse_dependency_version(item, index)
        for index, item in enumerate(_list(raw["dependency_versions"], "image.dependency_versions"))
    )
    tools = tuple(
        _parse_tool_artifact(item, index)
        for index, item in enumerate(_list(raw["tools"], "image.tools"))
    )
    if tuple(item.cli_id for item in cli_versions) != tuple(
        sorted(item.cli_id for item in cli_versions)
    ):
        raise ValueError("image.cli_versions must use canonical order")
    if tuple(item.name for item in dependencies) != tuple(
        sorted(item.name for item in dependencies)
    ):
        raise ValueError("image.dependency_versions must use canonical order")
    if tuple(item.executable for item in tools) != tuple(sorted(item.executable for item in tools)):
        raise ValueError("image.tools must use canonical order")
    request = ContainerImageAdmissionRequest(
        image_reference=_string(raw["reference"], "image.reference"),
        expected_platform=_string(raw["platform"], "image.platform"),
        expected_python_version=_string(raw["python_version"], "image.python_version"),
        expected_node_version=(
            None
            if raw["node_version"] is None
            else _string(raw["node_version"], "image.node_version")
        ),
        expected_cli_versions=cli_versions,
        expected_dependency_versions=dependencies,
        expected_tools=tools,
        image_role=image_role,
    )
    expected_content_id = _content_id(raw["content_id"], "image.content_id")
    canonical_image_pin = _canonical_content_sha256(
        {
            "reference": request.image_reference,
            "content_id": expected_content_id,
            "platform": request.expected_platform,
            "python_version": request.expected_python_version,
            "node_version": request.expected_node_version,
            "cli_versions": [
                {
                    "cli_id": item.cli_id,
                    "executable_path": str(item.executable_path),
                    "version": item.version,
                }
                for item in cli_versions
            ],
            "dependency_versions": [
                {"name": item.name, "version": item.version} for item in dependencies
            ],
            "tools": [
                {
                    "executable": item.executable,
                    "container_path": str(item.container_path),
                    "content_sha256": item.content_sha256,
                    "version": item.version,
                    "source_revision": item.source_revision,
                }
                for item in tools
            ],
            "image_role": image_role.value,
        }
    )
    if pins[expected_pin_id] != canonical_image_pin:
        raise ValueError(f"runtime image pin does not bind {expected_pin_id} declaration")
    return _LockedImage(
        evidence_pin_id=expected_pin_id,
        expected_content_id=expected_content_id,
        request=request,
    )


def _parse_cli_version(value: object, index: int) -> ContainerCliVersion:
    label = f"image.cli_versions[{index}]"
    raw = _mapping_with_fields(
        value,
        label,
        {"cli_id", "executable_path", "version"},
    )
    return ContainerCliVersion(
        cli_id=_string(raw["cli_id"], f"{label}.cli_id"),
        executable_path=PurePosixPath(
            _absolute_path_text(raw["executable_path"], f"{label}.executable_path")
        ),
        version=_string(raw["version"], f"{label}.version"),
    )


def _parse_dependency_version(value: object, index: int) -> ContainerDependencyVersion:
    label = f"image.dependency_versions[{index}]"
    raw = _mapping_with_fields(value, label, {"name", "version"})
    return ContainerDependencyVersion(
        name=_string(raw["name"], f"{label}.name"),
        version=_string(raw["version"], f"{label}.version"),
    )


def _parse_tool_artifact(value: object, index: int) -> ContainerToolArtifact:
    label = f"image.tools[{index}]"
    raw = _mapping_with_fields(
        value,
        label,
        {
            "executable",
            "container_path",
            "content_sha256",
            "version",
            "source_revision",
        },
    )
    return ContainerToolArtifact(
        executable=_string(raw["executable"], f"{label}.executable"),
        container_path=PurePosixPath(
            _absolute_path_text(raw["container_path"], f"{label}.container_path")
        ),
        content_sha256=_sha256(raw["content_sha256"], f"{label}.content_sha256"),
        version=_string(raw["version"], f"{label}.version"),
        source_revision=_string(raw["source_revision"], f"{label}.source_revision"),
    )


def _parse_execution_environment(
    value: object,
    pins: dict[str, object],
) -> ExecutionEnvironmentRuntimeDeclaration:
    raw = _mapping_with_fields(
        value,
        "runtime.execution_environment",
        {
            "implementation_id",
            "implementation_version",
            "configuration_sha256",
            "evidence_pin_id",
            "feasibility_pin_ids",
            "agent_network_mode",
            "evaluator_network_mode",
            "model_gateway_contracts",
            "oauth_gateway_contracts",
            "gateway_profile_contracts",
            "attempt_gateway_policy_contracts",
            "oauth_bootstrap_gateway_policy_contracts",
            "credential_materialization_profiles",
            "project_oauth_source_profile",
            "mount_profile",
            "hook_relay_profile",
            "tool_mediator_profile",
            "cleanup_profile",
        },
    )
    if (
        raw["evidence_pin_id"] != "production-execution-environment"
        or not _is_sha256(pins["production-execution-environment"])
        or raw["feasibility_pin_ids"]
        != [
            "claude-declared-gateways-oauth-refresh",
            "codex-declared-gateways-oauth-refresh",
        ]
    ):
        raise ValueError("execution environment evidence coverage is incomplete")
    gateway_pins = tuple(raw["feasibility_pin_ids"])
    if any(not _is_sha256(pins[pin_id]) for pin_id in gateway_pins):
        raise ValueError("execution environment gateway evidence is unavailable")
    agent_network_mode = _network_mode(raw["agent_network_mode"], "agent_network_mode")
    evaluator_network_mode = _network_mode(
        raw["evaluator_network_mode"],
        "evaluator_network_mode",
    )
    if (
        agent_network_mode is not ExecutionNetworkMode.DECLARED_PROVIDER_GATEWAYS_ONLY
        or evaluator_network_mode is not ExecutionNetworkMode.NONE
    ):
        raise ValueError(
            "production agents require declared provider gateways and evaluator network-none"
        )
    model_gateways = _parse_contract_pins(
        raw["model_gateway_contracts"],
        "model_gateway_contracts",
    )
    oauth_gateways = _parse_contract_pins(
        raw["oauth_gateway_contracts"],
        "oauth_gateway_contracts",
    )
    credential_materialization_profiles = _parse_contract_pins(
        raw["credential_materialization_profiles"],
        "credential_materialization_profiles",
    )
    if (
        len(model_gateways) != 2
        or len(oauth_gateways) != 2
        or len(credential_materialization_profiles) != 2
    ):
        raise ValueError(
            "both providers require distinct model, OAuth, and credential materialization "
            "contracts"
        )
    hook_profile = _parse_contract_pin(raw["hook_relay_profile"], "hook_relay_profile")
    tool_profile = _parse_contract_pin(raw["tool_mediator_profile"], "tool_mediator_profile")
    if (
        hook_profile.contract_id != HARNESS_HOOK_RELAY_IMPLEMENTATION_ID
        or hook_profile.content_sha256 != HARNESS_HOOK_RELAY_PROFILE_CONTENT_SHA256
    ):
        raise ValueError("hook relay profile differs from the authoritative harness profile")
    if (
        tool_profile.contract_id != HARNESS_TOOL_MEDIATOR_IMPLEMENTATION_ID
        or tool_profile.content_sha256 != HARNESS_TOOL_MEDIATOR_PROFILE_CONTENT_SHA256
    ):
        raise ValueError("tool mediator profile differs from the authoritative harness profile")
    declaration = ExecutionEnvironmentRuntimeDeclaration(
        implementation_id=_string(raw["implementation_id"], "implementation_id"),
        implementation_version=_string(
            raw["implementation_version"],
            "implementation_version",
        ),
        configuration_sha256=_sha256(
            raw["configuration_sha256"],
            "execution environment configuration_sha256",
        ),
        agent_network_mode=agent_network_mode,
        evaluator_network_mode=evaluator_network_mode,
        model_gateway_contracts=model_gateways,
        oauth_gateway_contracts=oauth_gateways,
        gateway_profile_contracts=_parse_contract_pins(
            raw["gateway_profile_contracts"],
            "gateway_profile_contracts",
        ),
        attempt_gateway_policy_contracts=_parse_contract_pins(
            raw["attempt_gateway_policy_contracts"],
            "attempt_gateway_policy_contracts",
        ),
        oauth_bootstrap_gateway_policy_contracts=_parse_contract_pins(
            raw["oauth_bootstrap_gateway_policy_contracts"],
            "oauth_bootstrap_gateway_policy_contracts",
        ),
        credential_materialization_profiles=credential_materialization_profiles,
        project_oauth_source_profile=_parse_contract_pin(
            raw["project_oauth_source_profile"],
            "project_oauth_source_profile",
        ),
        mount_profile=_parse_contract_pin(raw["mount_profile"], "mount_profile"),
        hook_relay_profile=hook_profile,
        tool_mediator_profile=tool_profile,
        cleanup_profile=_parse_contract_pin(raw["cleanup_profile"], "cleanup_profile"),
    )
    canonical_environment_pin = _canonical_content_sha256(
        {
            "implementation_id": declaration.implementation_id,
            "implementation_version": declaration.implementation_version,
            "agent_network_mode": declaration.agent_network_mode.value,
            "evaluator_network_mode": declaration.evaluator_network_mode.value,
            "model_gateway_contracts": [
                (item.contract_id, item.content_sha256)
                for item in declaration.model_gateway_contracts
            ],
            "oauth_gateway_contracts": [
                (item.contract_id, item.content_sha256)
                for item in declaration.oauth_gateway_contracts
            ],
            "gateway_profile_contracts": [
                (item.contract_id, item.content_sha256)
                for item in declaration.gateway_profile_contracts
            ],
            "attempt_gateway_policy_contracts": [
                (item.contract_id, item.content_sha256)
                for item in declaration.attempt_gateway_policy_contracts
            ],
            "oauth_bootstrap_gateway_policy_contracts": [
                (item.contract_id, item.content_sha256)
                for item in declaration.oauth_bootstrap_gateway_policy_contracts
            ],
            "credential_materialization_profiles": [
                (item.contract_id, item.content_sha256)
                for item in declaration.credential_materialization_profiles
            ],
            "project_oauth_source_profile": (
                declaration.project_oauth_source_profile.contract_id,
                declaration.project_oauth_source_profile.content_sha256,
            ),
            "mount_profile": (
                declaration.mount_profile.contract_id,
                declaration.mount_profile.content_sha256,
            ),
            "hook_relay_profile": (
                declaration.hook_relay_profile.contract_id,
                declaration.hook_relay_profile.content_sha256,
            ),
            "tool_mediator_profile": (
                declaration.tool_mediator_profile.contract_id,
                declaration.tool_mediator_profile.content_sha256,
            ),
            "cleanup_profile": (
                declaration.cleanup_profile.contract_id,
                declaration.cleanup_profile.content_sha256,
            ),
            "codex_workspace_write_seccomp_profile": (CODEX_WORKSPACE_WRITE_SECCOMP_CONTRACT),
            "feasibility_pins": [(pin_id, pins[pin_id]) for pin_id in raw["feasibility_pin_ids"]],
        }
    )
    if (
        declaration.configuration_sha256 != canonical_environment_pin
        or pins["production-execution-environment"] != canonical_environment_pin
    ):
        raise ValueError("execution environment pin does not bind its exact declaration")
    return declaration


def _parse_contract_pins(value: object, label: str) -> tuple[RuntimeContractPin, ...]:
    entries = tuple(
        _parse_contract_pin(item, f"{label}[{index}]")
        for index, item in enumerate(_list(value, label))
    )
    if tuple(entry.contract_id for entry in entries) != tuple(
        sorted(entry.contract_id for entry in entries)
    ):
        raise ValueError(f"{label} must use canonical contract_id order")
    return entries


def _parse_contract_pin(value: object, label: str) -> RuntimeContractPin:
    raw = _mapping_with_fields(value, label, {"contract_id", "content_sha256"})
    return RuntimeContractPin(
        contract_id=_string(raw["contract_id"], f"{label}.contract_id"),
        content_sha256=_sha256(raw["content_sha256"], f"{label}.content_sha256"),
    )


def _select_locked_runtime(
    runtime: _LockedRuntime,
    planned: PlannedExperiment,
    *,
    plan_kind: _SupportedPlanKind,
) -> _LockedRuntime:
    if plan_kind in (
        _SupportedPlanKind.CANONICAL_BATCH,
        _SupportedPlanKind.LONG_V1_BATCH,
    ):
        return runtime
    agent_ids = frozenset(planned.plan.coding_agent_ids)
    mechanism_ids = frozenset(variant.mechanism_id for variant in planned.plan.variants)
    agents = tuple(agent for agent in runtime.agents if agent.coding_agent_id in agent_ids)
    mechanisms = tuple(
        mechanism for mechanism in runtime.mechanisms if mechanism.mechanism_id in mechanism_ids
    )
    gateway_profiles = tuple(
        profile for profile in runtime.gateway_profiles if profile.coding_agent_id in agent_ids
    )
    if (
        tuple(agent.coding_agent_id for agent in agents) != tuple(sorted(agent_ids))
        or {mechanism.mechanism_id for mechanism in mechanisms} != mechanism_ids
        or tuple(profile.coding_agent_id for profile in gateway_profiles)
        != tuple(sorted(agent_ids))
    ):
        raise ProductionRuntimeGateError(
            ProductionRuntimeGate.RUNTIME_LOCK_INVALID,
            detail="the approved forensic runtime subset is unavailable",
        )
    return replace(
        runtime,
        agents=agents,
        mechanisms=mechanisms,
        gateway_profiles=gateway_profiles,
        execution_environment=_derive_subset_execution_environment(
            runtime.execution_environment,
            gateway_profiles,
        ),
    )


def _derive_subset_execution_environment(
    declaration: ExecutionEnvironmentRuntimeDeclaration,
    profiles: tuple[_LockedGatewayProfile, ...],
) -> ExecutionEnvironmentRuntimeDeclaration:
    def canonical_pins(values: tuple[RuntimeContractPin, ...]) -> tuple[RuntimeContractPin, ...]:
        return tuple(sorted(values, key=lambda value: value.contract_id))

    model_gateway_contracts = canonical_pins(
        tuple(profile.model_gateway_contract for profile in profiles)
    )
    oauth_gateway_contracts = canonical_pins(
        tuple(profile.oauth_gateway_contract for profile in profiles)
    )
    gateway_profile_contracts = canonical_pins(
        tuple(
            RuntimeContractPin(
                profile.profile_contract_id,
                profile.profile_content_sha256,
            )
            for profile in profiles
        )
    )
    attempt_gateway_policy_contracts = canonical_pins(
        tuple(
            RuntimeContractPin(
                profile.attempt_gateway_policy.policy_id,
                profile.attempt_gateway_policy.canonical_sha256,
            )
            for profile in profiles
        )
    )
    oauth_bootstrap_gateway_policy_contracts = canonical_pins(
        tuple(
            RuntimeContractPin(
                profile.oauth_bootstrap_gateway_policy.policy_id,
                profile.oauth_bootstrap_gateway_policy.canonical_sha256,
            )
            for profile in profiles
        )
    )
    credential_materialization_profiles = canonical_pins(
        tuple(profile.credential_materialization_profile for profile in profiles)
    )
    configuration_sha256 = _canonical_content_sha256(
        {
            "parent_configuration_sha256": declaration.configuration_sha256,
            "schema_version": "agent-memory-lab.production-runtime-subset/v1",
            "selected_gateway_profile_contracts": [
                (pin.contract_id, pin.content_sha256) for pin in gateway_profile_contracts
            ],
        }
    )
    return replace(
        declaration,
        configuration_sha256=configuration_sha256,
        model_gateway_contracts=model_gateway_contracts,
        oauth_gateway_contracts=oauth_gateway_contracts,
        gateway_profile_contracts=gateway_profile_contracts,
        attempt_gateway_policy_contracts=attempt_gateway_policy_contracts,
        oauth_bootstrap_gateway_policy_contracts=(oauth_bootstrap_gateway_policy_contracts),
        credential_materialization_profiles=credential_materialization_profiles,
    )


def _compose_runtime_bindings(
    runtime: _LockedRuntime,
    *,
    evaluator_catalog: EvaluatorCatalog | None = None,
    rebind_current_gateway_sidecar: bool = False,
) -> FormalRuntimeBindings:
    locked_images = (
        tuple(agent.image for agent in runtime.agents)
        + (() if evaluator_catalog is not None else (runtime.evaluator.image,))
        + (runtime.gateway_image,)
    )
    admissions: dict[_LockedImage, TrustedContainerImageAdmission] = {}
    catalog_admissions: dict[str, TrustedContainerImageAdmission] = {}
    try:
        with tempfile.TemporaryDirectory(prefix="agent-memory-lab-image-admission-") as directory:
            root = Path(directory)
            for index, locked_image in enumerate(locked_images):
                if locked_image in admissions:
                    continue
                admission = inspect_and_admit_container_image(
                    locked_image.request,
                    docker_client_root=root / f"image-{index}",
                )
                if admission.image_content_id != locked_image.expected_content_id:
                    raise ContainerImageAdmissionError(
                        "admitted image content ID differs from the exact runtime lock"
                    )
                admissions[locked_image] = admission
            if evaluator_catalog is not None:
                for index, binding in enumerate(evaluator_catalog.bindings):
                    admission = inspect_and_admit_container_image(
                        ContainerImageAdmissionRequest(
                            image_reference=binding.image_reference,
                            expected_platform=binding.platform,
                            expected_python_version=binding.python_version,
                            expected_node_version=binding.node_version,
                            expected_cli_versions=(),
                            expected_dependency_versions=tuple(
                                ContainerDependencyVersion(
                                    name=value.name,
                                    version=value.version,
                                )
                                for value in binding.dependencies
                            ),
                            expected_tools=(),
                            image_role=ContainerImageRole.EVALUATOR,
                        ),
                        docker_client_root=root / f"catalog-image-{index}",
                    )
                    if admission.image_content_id != binding.image_content_id:
                        raise ContainerImageAdmissionError(
                            "admitted catalog image content ID differs from its exact binding"
                        )
                    catalog_admissions[binding.binding_id] = admission
    except (ContainerImageAdmissionError, OSError) as error:
        raise ProductionRuntimeGateError(
            ProductionRuntimeGate.IMAGE_ADMISSION_FAILED,
            detail=f"exact production image admission failed: {error}",
        ) from error

    agents = tuple(
        FormalAgentRuntime(
            coding_agent_id=locked.coding_agent_id,
            provider_id=locked.provider_id,
            model_id=locked.resolved_model_id,
            model_request_parameters=locked.model_request_parameters,
            agent=_build_agent(locked),
            image=admissions[locked.image],
        )
        for locked in runtime.agents
    )
    mechanism_types = {
        "none": NoneMemoryMechanism,
        "ai_wiki_no_router@b6607b0-default-v1": AIWikiNoRouterMemory,
        ("pskoett_self_improvement_loop@20e64cec-full-hooks-v1"): SelfImprovementLoopMemory,
    }
    mechanisms = tuple(
        FormalMemoryMechanismFactory(
            mechanism_id=locked.mechanism_id,
            configuration_sha256=locked.configuration_sha256,
            create=mechanism_types[locked.mechanism_id],
        )
        for locked in runtime.mechanisms
    )
    if evaluator_catalog is None:
        evaluator = ExecutionEvaluatorBinding(
            evaluator_id=runtime.evaluator.evaluator_id,
            configuration_sha256=runtime.evaluator.configuration_sha256,
            image=admissions[runtime.evaluator.image],
            evaluator=PytestEvaluator(),
        )
    else:
        evaluator = ExecutionEvaluatorCatalogBinding(
            catalog=FormalEvaluatorCatalog(
                catalog_id=evaluator_catalog.catalog_id,
                content_sha256=evaluator_catalog.content_sha256,
                evaluator_id=evaluator_catalog.evaluator_id,
                configuration_sha256=(evaluator_catalog.evaluator_configuration_sha256),
                routes=tuple(
                    FormalEvaluatorCatalogRoute(
                        binding_id=binding.binding_id,
                        scenario_id=binding.scenario_id,
                        repository_revisions=binding.repository_revisions,
                        image=catalog_admissions[binding.binding_id],
                        resources=binding.resources,
                    )
                    for binding in evaluator_catalog.bindings
                ),
            ),
            evaluator=SWEBenchEvaluator(),
        )
    locked_agents = {value.coding_agent_id: value for value in runtime.agents}
    sidecar_program = build_production_gateway_sidecar_program()
    try:
        gateway_profiles = []
        for locked in runtime.gateway_profiles:
            values = {
                "coding_agent_id": locked.coding_agent_id,
                "provider": locked.provider,
                "gateway_image": admissions[runtime.gateway_image],
                "sidecar_program": sidecar_program,
                "model_runtime": ModelRuntimeDeclaration(
                    requested_model_id=locked_agents[locked.coding_agent_id].requested_model_id,
                    resolved_model_id=locked_agents[locked.coding_agent_id].resolved_model_id,
                    model_request_parameters=locked_agents[
                        locked.coding_agent_id
                    ].model_request_parameters,
                ),
                "attempt_gateway_policy": locked.attempt_gateway_policy,
                "oauth_bootstrap_gateway_policy": locked.oauth_bootstrap_gateway_policy,
                "model_gateway_contract": locked.model_gateway_contract,
                "oauth_gateway_contract": locked.oauth_gateway_contract,
                "credential_materialization_profile": (
                    locked.credential_materialization_profile
                ),
                "requested_scopes": locked.requested_scopes,
                "bootstrap_method": locked.bootstrap_method,
                "profile_contract_id": locked.profile_contract_id,
            }
            profile_sha256 = locked.profile_content_sha256
            if rebind_current_gateway_sidecar:
                profile_sha256 = production_gateway_profile_content_sha256(**values)
            gateway_profiles.append(
                ProductionGatewayProfile(
                    **values,
                    profile_content_sha256=profile_sha256,
                )
            )
        gateway_profiles = tuple(gateway_profiles)
    except (KeyError, ValueError) as error:
        raise ProductionRuntimeGateError(
            ProductionRuntimeGate.RUNTIME_LOCK_INVALID,
            detail=f"the production gateway profile is invalid: {error}",
        ) from error
    declaration = runtime.execution_environment
    if rebind_current_gateway_sidecar:
        rebound_profile_contracts = tuple(
            sorted(
                (
                    RuntimeContractPin(
                        profile.profile_contract_id,
                        profile.profile_content_sha256,
                    )
                    for profile in gateway_profiles
                ),
                key=lambda value: value.contract_id,
            )
        )
        declaration = replace(
            declaration,
            configuration_sha256=_canonical_content_sha256(
                {
                    "schema_version": (
                        "agent-memory-lab.learning-current-sidecar-environment/v1"
                    ),
                    "parent_configuration_sha256": declaration.configuration_sha256,
                    "production_gateway_sidecar_source_sha256": (
                        PRODUCTION_GATEWAY_SIDECAR_SOURCE_SHA256
                    ),
                    "gateway_profile_contracts": [
                        (item.contract_id, item.content_sha256)
                        for item in rebound_profile_contracts
                    ],
                    "historical_formal_admission_transferred": False,
                }
            ),
            gateway_profile_contracts=rebound_profile_contracts,
        )
    try:
        construction_spec = ExecutionEnvironmentConstructionSpec(
            declaration=declaration,
            agent_images=tuple(
                ExecutionAgentImageBinding(agent.coding_agent_id, agent.image) for agent in agents
            ),
            evaluator=evaluator,
            gateway_profiles=gateway_profiles,
            project_oauth_source=runtime.project_oauth_source,
        )
        environment = ProductionDockerExecutionEnvironmentRuntime(
            construction_spec=construction_spec,
        )
    except (ValueError, CodexWorkspaceWriteSeccompError) as error:
        raise ProductionRuntimeGateError(
            ProductionRuntimeGate.ENVIRONMENT_ADAPTER_UNAVAILABLE,
            detail=f"the production adapter does not implement the locked topology: {error}",
        ) from error
    return FormalRuntimeBindings(
        agents=agents,
        memory_mechanisms=mechanisms,
        execution_environment_runtime=environment,
    )


def _build_agent(locked: _LockedAgent):
    arguments = {
        "executable": locked.executable_path,
        "model": locked.requested_model_id,
        "externally_sandboxed": True,
        "hook_cadence_effect_evidence": locked.hook_evidence,
    }
    if locked.coding_agent_id == "claude-code":
        return ClaudeCodeAgent(**arguments)
    if locked.coding_agent_id == "codex":
        return CodexCodingAgent(**arguments)
    raise AssertionError(f"unsupported admitted CodingAgent: {locked.coding_agent_id}")


def _require_lock_plan(
    value: dict[str, Any],
    planned: PlannedExperiment,
    *,
    plan_kind: _SupportedPlanKind,
) -> None:
    if plan_kind in (
        _SupportedPlanKind.CLAUDE_D79_FORENSIC,
        _SupportedPlanKind.LONG_V1_BATCH,
    ):
        expected = _frozen_runtime_lock_plan()
    else:
        expected = {
            "plan_id": planned.plan.plan_id,
            "suite_id": planned.plan.suite_id,
            "suite_version": planned.plan.suite_version,
            "suite_content_sha256": planned.plan.suite_content_sha256,
            "scenario_ids": list(planned.plan.scenario_ids),
            "coding_agent_ids": list(planned.plan.coding_agent_ids),
            "mechanism_ids": [variant.mechanism_id for variant in planned.plan.variants],
        }
    if value != expected:
        raise ProductionRuntimeGateError(
            ProductionRuntimeGate.UNSUPPORTED_PLAN,
            detail="the production runtime lock does not exactly bind the planned experiment",
        )


def _frozen_runtime_lock_plan() -> dict[str, Any]:
    """The unchanged static lock metadata shared by long/learning composition."""
    return {
        "plan_id": "core-v1-batch-1-preflight-proposal",
        "suite_id": "core-v1",
        "suite_version": "1.0.0",
        "suite_content_sha256": "7ba29149fe70238a3c70290155a61b88e2184c36287f1039230cca382d21b51b",
        "scenario_ids": ["flask-extension-sequence"],
        "coding_agent_ids": ["claude-code", "codex"],
        "mechanism_ids": [
            "none", "ai_wiki_no_router@b6607b0-default-v1",
            "pskoett_self_improvement_loop@20e64cec-full-hooks-v1",
        ],
    }


def _unique_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    value: dict[str, Any] = {}
    for key, item in pairs:
        if key in value:
            raise ValueError(f"duplicate JSON field: {key}")
        value[key] = item
    return value


def _canonical_content_sha256(value: object) -> str:
    return hashlib.sha256(
        json.dumps(
            value,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()


def _reject_json_constant(_: str) -> object:
    raise ValueError("non-finite JSON number")


def _mapping_with_fields(
    value: object,
    label: str,
    expected_fields: set[str],
) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != expected_fields:
        raise ValueError(f"{label} fields must exactly match the production schema")
    return value


def _list(value: object, label: str) -> list[Any]:
    if not isinstance(value, list):
        raise ValueError(f"{label} must be a list")
    return value


def _string(value: object, label: str) -> str:
    if not isinstance(value, str) or not value or "\x00" in value:
        raise ValueError(f"{label} must be a non-empty string")
    return value


def _absolute_path_text(value: object, label: str) -> str:
    text = _string(value, label)
    path = PurePosixPath(text)
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError(f"{label} must be a normalized absolute container path")
    return text


def _sha256(value: object, label: str) -> str:
    if not _is_sha256(value):
        raise ValueError(f"{label} must be a lowercase SHA-256 digest")
    return value


def _content_id(value: object, label: str) -> str:
    text = _string(value, label)
    if not text.startswith("sha256:") or not _is_sha256(text.removeprefix("sha256:")):
        raise ValueError(f"{label} must be a SHA-256 content ID")
    return text


def _network_mode(value: object, label: str) -> ExecutionNetworkMode:
    try:
        return ExecutionNetworkMode(value)
    except (TypeError, ValueError):
        raise ValueError(f"{label} is not a supported network mode") from None


def _is_sha256(value: object) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(character in "0123456789abcdef" for character in value)
    )


def _require_supported_plan(planned: PlannedExperiment) -> _SupportedPlanKind:
    plan = planned.plan
    expected_schedule = build_experiment_schedule(plan)
    expected_policies = resolve_suite_policies(
        planned.expanded_suite.suite,
        attempt_policy_override=plan.attempt_policy_override,
        phase_deadline_policy_override=plan.phase_deadline_policy_override,
    )
    if planned.schedule != expected_schedule or planned.resolved_policies != expected_policies:
        raise ProductionRuntimeGateError(
            ProductionRuntimeGate.UNSUPPORTED_PLAN,
            detail="the resolved schedule or policies differ from the exact plan and suite",
        )
    canonical_variants = (
        ("none-calibration", "none", "calibration"),
        (
            "ai-wiki-no-router",
            "ai_wiki_no_router@b6607b0-default-v1",
            "production",
        ),
        (
            "self-improvement-loop",
            "pskoett_self_improvement_loop@20e64cec-full-hooks-v1",
            "production",
        ),
    )
    observed_variants = tuple(
        (variant.variant_id, variant.mechanism_id, variant.role.value) for variant in plan.variants
    )
    common = (
        plan.suite_id == "core-v1"
        and plan.suite_version == "1.0.0"
        and plan.suite_content_sha256
        == "7ba29149fe70238a3c70290155a61b88e2184c36287f1039230cca382d21b51b"
        and plan.scenario_ids == ("flask-extension-sequence",)
        and plan.repetitions == 1
        and plan.max_replacement_blocks == 0
        and not plan.policy_overrides_present
    )
    canonical = (
        common
        and plan.plan_id == "core-v1-batch-1-preflight-proposal"
        and plan.coding_agent_ids == ("claude-code", "codex")
        and observed_variants == canonical_variants
        and plan.scheduling_policy.value == "balanced_interleaved"
        and plan.randomization_seed == 731
        and planned.resolved_run_count == 6
    )
    if canonical:
        return _SupportedPlanKind.CANONICAL_BATCH
    forensic_variants = (
        (
            "self-improvement-loop",
            "pskoett_self_improvement_loop@20e64cec-full-hooks-v1",
            "diagnostic",
        ),
        (
            "ai-wiki-no-router",
            "ai_wiki_no_router@b6607b0-default-v1",
            "diagnostic",
        ),
        ("none-calibration", "none", "diagnostic"),
    )
    forensic = (
        common
        and plan.plan_id == "core-v1-claude-d79-forensic-rerun-v1"
        and plan.coding_agent_ids == ("claude-code",)
        and observed_variants == forensic_variants
        and plan.scheduling_policy.value == "sequential_diagnostic"
        and plan.randomization_seed == 79
        and planned.resolved_run_count == 3
        and planned.schedule.comparative is False
    )
    if forensic:
        return _SupportedPlanKind.CLAUDE_D79_FORENSIC
    long_v1 = (
        plan.suite_id == "long-v1"
        and plan.suite_version == "1.0.0"
        and plan.suite_content_sha256
        == "351062e0b21e30979d25dfd40c5196efbbe573646dfe6ab99ebdc3968487c175"
        and plan.scenario_ids
        == (
            "swe-context-django-16",
            "swe-context-sympy-10",
            "swe-context-sphinx-16",
            "featurebench-pandas-large-3",
        )
        and plan.plan_id == "long-v1-batch-1-preflight-proposal"
        and plan.coding_agent_ids == ("claude-code", "codex")
        and observed_variants == canonical_variants
        and plan.repetitions == 1
        and plan.scheduling_policy.value == "balanced_interleaved"
        and plan.randomization_seed == 1731
        and plan.max_replacement_blocks == 0
        and not plan.policy_overrides_present
        and planned.resolved_run_count == 24
        and planned.schedule.comparative is True
    )
    if long_v1:
        return _SupportedPlanKind.LONG_V1_BATCH
    raise ProductionRuntimeGateError(
        ProductionRuntimeGate.UNSUPPORTED_PLAN,
        detail=(
            "only the checked core-v1 batch, exact Claude D79 forensic plan, "
            "or checked long-v1 batch is admitted"
        ),
    )
