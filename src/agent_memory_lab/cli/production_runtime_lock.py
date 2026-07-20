"""Authoritative deterministic serializer for the frozen production runtime lock."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, replace

from agent_memory_lab.authentication import (
    AgentProvider,
    CodingTaskGatewayIdentity,
    CredentialBootstrapMethod,
    OfficialOAuthMaterializationContract,
)
from agent_memory_lab.cli import production_runtime as runtime_schema
from agent_memory_lab.cli.oauth_feasibility_binding import (
    OAuthFeasibilityLiveEnvelope,
    OAuthFeasibilityRuntimeBinding,
    build_oauth_gateway_feasibility_runtime_contract,
    parse_oauth_feasibility_live_envelope,
)
from agent_memory_lab.execution.codex_workspace_write_seccomp import (
    CODEX_WORKSPACE_WRITE_SECCOMP_CONTRACT,
)
from agent_memory_lab.execution.container_image_admission import (
    ContainerImageAdmissionRequest,
    ContainerImageRole,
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
from agent_memory_lab.implementations.agents.codex.declared_gateway import (
    CODEX_DECLARED_GATEWAY_INVOCATION_PROFILE_CONTENT_SHA256,
)
from agent_memory_lab.implementations.authentication.project_oauth_materialization import (
    ProjectOAuthMaterializationProfile,
    build_project_oauth_materialization_profile,
)
from agent_memory_lab.implementations.authentication.project_oauth_source_runtime import (
    ProjectOAuthSourceRuntimeConfiguration,
    project_oauth_source_runtime_configuration_payload,
)
from agent_memory_lab.implementations.execution.production_docker import (
    PRODUCTION_DOCKER_IMPLEMENTATION_ID,
    PRODUCTION_DOCKER_IMPLEMENTATION_VERSION,
)
from agent_memory_lab.implementations.memory_mechanisms.ai_wiki_no_router import (
    AI_WIKI_COMMIT,
    AI_WIKI_PROFILE,
    AI_WIKI_VERSION,
)
from agent_memory_lab.implementations.memory_mechanisms.self_improvement_loop import (
    PRE_FLIGHT_CHECK_TREE,
    SELF_IMPROVEMENT_COMMIT,
    SELF_IMPROVEMENT_FINAL_BUNDLE_SHA256,
    SELF_IMPROVEMENT_TRANSFORM_ID,
    SELF_IMPROVEMENT_TRANSFORM_SHA256,
    SELF_IMPROVEMENT_TREE,
)
from agent_memory_lab.model_gateway.attempt_grant import ModelRuntimeDeclaration
from agent_memory_lab.model_gateway.bootstrap import (
    OAuthBootstrapGatewayPolicy,
    oauth_bootstrap_policy_payload,
)
from agent_memory_lab.model_gateway.policy import (
    AttemptGatewayPolicy,
    FixedWindowRatePolicy,
    RateWindowOrigin,
    attempt_gateway_policy_payload,
    build_subscription_attempt_gateway_policy,
)
from agent_memory_lab.model_gateway.production_sidecar import (
    build_production_gateway_sidecar_program,
)
from agent_memory_lab.model_gateway.profile import (
    production_gateway_profile_content_sha256,
)
from agent_memory_lab.model_gateway.topology import (
    DeclaredGatewayBundle,
    GatewaySurface,
    build_declared_gateway_bundle,
)
from agent_memory_lab.models.experiment import (
    ExecutionEnvironmentRuntimeDeclaration,
    ExecutionNetworkMode,
    RuntimeContractPin,
)

_DIGEST_PINNED_REFERENCE = re.compile(r"[a-z0-9][a-z0-9._:/-]*@sha256:[0-9a-f]{64}\Z")
_CONTENT_ID = re.compile(r"sha256:[0-9a-f]{64}\Z")
_PLAN = {
    "plan_id": "core-v1-batch-1-preflight-proposal",
    "suite_id": "core-v1",
    "suite_version": "1.0.0",
    "suite_content_sha256": ("7ba29149fe70238a3c70290155a61b88e2184c36287f1039230cca382d21b51b"),
    "scenario_ids": ["flask-extension-sequence"],
    "coding_agent_ids": ["claude-code", "codex"],
    "mechanism_ids": [
        "none",
        "ai_wiki_no_router@b6607b0-default-v1",
        "pskoett_self_improvement_loop@20e64cec-full-hooks-v1",
    ],
}
_FEASIBILITY_PIN_IDS = (
    "claude-declared-gateways-oauth-refresh",
    "codex-declared-gateways-oauth-refresh",
)


@dataclass(frozen=True)
class CoreV1Batch1ProductionRuntimeEvidence:
    """Already-validated evidence bytes plus typed authoritative image declarations."""

    claude_declared_gateway_result: bytes
    codex_declared_gateway_result: bytes
    provider_hook_live_result: bytes
    oauth_feasibility_agent_image_content_id: str
    harness_source_sha256: str
    agent_image_request: ContainerImageAdmissionRequest
    agent_image_content_id: str
    evaluator_image_request: ContainerImageAdmissionRequest
    evaluator_image_content_id: str
    project_oauth_source: ProjectOAuthSourceRuntimeConfiguration

    def __post_init__(self) -> None:
        for name in (
            "claude_declared_gateway_result",
            "codex_declared_gateway_result",
            "provider_hook_live_result",
        ):
            value = getattr(self, name)
            if type(value) is not bytes or not value:
                raise ValueError(f"{name} must contain canonical evidence bytes")
        if (
            type(self.oauth_feasibility_agent_image_content_id) is not str
            or _CONTENT_ID.fullmatch(self.oauth_feasibility_agent_image_content_id) is None
        ):
            raise ValueError(
                "oauth_feasibility_agent_image_content_id must be a " "SHA-256 content id"
            )
        if (
            type(self.harness_source_sha256) is not str
            or re.fullmatch(r"[0-9a-f]{64}", self.harness_source_sha256) is None
        ):
            raise ValueError("harness_source_sha256 must be a lowercase SHA-256")
        _require_image_declaration(
            self.agent_image_request,
            self.agent_image_content_id,
            expected_role=ContainerImageRole.AGENT,
        )
        _require_image_declaration(
            self.evaluator_image_request,
            self.evaluator_image_content_id,
            expected_role=ContainerImageRole.EVALUATOR,
        )
        if type(self.project_oauth_source) is not ProjectOAuthSourceRuntimeConfiguration:
            raise TypeError(
                "project_oauth_source must be a " "ProjectOAuthSourceRuntimeConfiguration"
            )


@dataclass(frozen=True)
class _ProfileImageIdentity:
    image_reference: str
    image_content_id: str


@dataclass(frozen=True)
class _BuiltGatewayProfile:
    coding_agent_id: str
    provider: AgentProvider
    provider_evidence: ProviderHookProviderEvidence
    attempt_policy: AttemptGatewayPolicy
    bootstrap_policy: OAuthBootstrapGatewayPolicy
    model_contract: RuntimeContractPin
    oauth_contract: RuntimeContractPin
    credential_contract: ProjectOAuthMaterializationProfile
    feasibility_credential_contract: OfficialOAuthMaterializationContract
    profile_contract_id: str
    profile_content_sha256: str
    raw: dict[str, object]


@dataclass(frozen=True)
class _BuiltGatewayContracts:
    bundle: DeclaredGatewayBundle
    attempt_policy: AttemptGatewayPolicy
    bootstrap_policy: OAuthBootstrapGatewayPolicy
    model_contract: RuntimeContractPin
    oauth_contract: RuntimeContractPin
    credential_contract: ProjectOAuthMaterializationProfile
    feasibility_credential_contract: OfficialOAuthMaterializationContract


def build_oauth_gateway_feasibility_contract(
    provider: AgentProvider,
    *,
    project_oauth_source_profile: RuntimeContractPin,
) -> RuntimeContractPin:
    """Return the exact components exercised by one READY-source live gate."""

    if type(provider) is not AgentProvider:
        raise TypeError("provider must be an AgentProvider")
    if type(project_oauth_source_profile) is not RuntimeContractPin:
        raise TypeError("project_oauth_source_profile must be a RuntimeContractPin")
    coding_agent_id = "claude-code" if provider is AgentProvider.CLAUDE_CODE else "codex"
    contracts = _build_gateway_contracts(
        coding_agent_id=coding_agent_id,
        provider=provider,
        image_reference=("agent-memory-lab-oauth-feasibility@sha256:" + "0" * 64),
    )
    return build_oauth_gateway_feasibility_runtime_contract(
        coding_agent_id=coding_agent_id,
        provider=provider,
        attempt_gateway_policy=contracts.attempt_policy,
        oauth_bootstrap_gateway_policy=contracts.bootstrap_policy,
        model_gateway_contract=contracts.model_contract,
        oauth_gateway_contract=contracts.oauth_contract,
        credential_materialization_profile=RuntimeContractPin(
            contracts.credential_contract.profile_contract_id,
            contracts.credential_contract.profile_content_sha256,
        ),
        project_oauth_source_profile=project_oauth_source_profile,
    )


def serialize_core_v1_batch_1_production_runtime_lock(
    evidence: CoreV1Batch1ProductionRuntimeEvidence,
) -> bytes:
    """Derive every pin and declaration, then require parser round-trip."""

    if type(evidence) is not CoreV1Batch1ProductionRuntimeEvidence:
        raise TypeError("evidence must be CoreV1Batch1ProductionRuntimeEvidence")
    claude_live_envelope = parse_oauth_feasibility_live_envelope(
        evidence.claude_declared_gateway_result,
        expected_provider=AgentProvider.CLAUDE_CODE,
    )
    codex_live_envelope = parse_oauth_feasibility_live_envelope(
        evidence.codex_declared_gateway_result,
        expected_provider=AgentProvider.CODEX,
    )
    parse_passing_oauth_feasibility_evidence_payload(
        claude_live_envelope.evidence,
        expected_provider=AgentProvider.CLAUDE_CODE,
    )
    parse_passing_oauth_feasibility_evidence_payload(
        codex_live_envelope.evidence,
        expected_provider=AgentProvider.CODEX,
    )
    claude_live_payload = _canonical_evidence_object(evidence.claude_declared_gateway_result)
    codex_live_payload = _canonical_evidence_object(evidence.codex_declared_gateway_result)
    hook_result_payload = _canonical_evidence_object(evidence.provider_hook_live_result)
    hook_result = parse_provider_hook_live_result(evidence.provider_hook_live_result)
    project_oauth_source_profile = evidence.project_oauth_source.profile
    if any(
        source.source_runtime_profile_contract_id != project_oauth_source_profile.contract_id
        or source.source_runtime_profile_content_sha256
        != project_oauth_source_profile.content_sha256
        for source in hook_result.project_oauth_sources
    ):
        raise ValueError("provider hook project OAuth lifecycle differs from " "the runtime source")
    providers = {value.provider_id: value for value in hook_result.providers}
    gateway_request = _single_image_topology_gateway_request(
        agent_request=evidence.agent_image_request,
        agent_content_id=evidence.agent_image_content_id,
        provider_evidence=hook_result.providers,
    )

    agent_image = _image_payload(
        "production-agent-image",
        evidence.agent_image_request,
        evidence.agent_image_content_id,
    )
    evaluator_image = _image_payload(
        "production-evaluator-image",
        evidence.evaluator_image_request,
        evidence.evaluator_image_content_id,
    )
    gateway_image = _image_payload(
        "production-declared-gateway-image",
        gateway_request,
        evidence.agent_image_content_id,
    )

    profiles = tuple(
        _build_gateway_profile(
            coding_agent_id=coding_agent_id,
            provider=provider,
            provider_evidence=providers[coding_agent_id],
            gateway_request=gateway_request,
            gateway_content_id=evidence.agent_image_content_id,
        )
        for coding_agent_id, provider in (
            ("claude-code", AgentProvider.CLAUDE_CODE),
            ("codex", AgentProvider.CODEX),
        )
    )
    _require_oauth_feasibility_bindings(
        envelopes=(claude_live_envelope, codex_live_envelope),
        profiles=profiles,
        agent_image_content_id=(evidence.oauth_feasibility_agent_image_content_id),
        harness_source_sha256=evidence.harness_source_sha256,
        agent_image_request=evidence.agent_image_request,
        project_oauth_source=evidence.project_oauth_source,
    )
    agents = [_agent_payload(profile.provider_evidence, agent_image) for profile in profiles]

    pins: dict[str, str] = {
        "claude-declared-gateways-oauth-refresh": hashlib.sha256(
            evidence.claude_declared_gateway_result
        ).hexdigest(),
        "codex-declared-gateways-oauth-refresh": hashlib.sha256(
            evidence.codex_declared_gateway_result
        ).hexdigest(),
        "production-agent-image": _image_pin(
            evidence.agent_image_request,
            evidence.agent_image_content_id,
        ),
        "production-declared-gateway-image": _image_pin(
            gateway_request,
            evidence.agent_image_content_id,
        ),
        "production-evaluator-image": _image_pin(
            evidence.evaluator_image_request,
            evidence.evaluator_image_content_id,
        ),
    }
    for profile in profiles:
        provider_id = profile.provider_evidence.provider_id
        prefix = "claude" if provider_id == "claude-code" else "codex"
        pins[f"{prefix}-model-configuration"] = _model_pin(profile.provider_evidence)
        pins[f"{prefix}-provider-native-hook-cadence-effect"] = (
            profile.provider_evidence.hook_cadence_effect_content_sha256
        )

    gateway_profile_contracts = _sorted_pins(
        RuntimeContractPin(
            value.profile_contract_id,
            value.profile_content_sha256,
        )
        for value in profiles
    )
    attempt_policy_contracts = _sorted_pins(
        RuntimeContractPin(
            value.attempt_policy.policy_id,
            value.attempt_policy.canonical_sha256,
        )
        for value in profiles
    )
    bootstrap_policy_contracts = _sorted_pins(
        RuntimeContractPin(
            value.bootstrap_policy.policy_id,
            value.bootstrap_policy.canonical_sha256,
        )
        for value in profiles
    )
    credential_contracts = _sorted_pins(
        RuntimeContractPin(
            value.credential_contract.profile_contract_id,
            value.credential_contract.profile_content_sha256,
        )
        for value in profiles
    )
    model_contracts = _sorted_pins(value.model_contract for value in profiles)
    oauth_contracts = _sorted_pins(value.oauth_contract for value in profiles)
    mount_profile = _mount_profile()
    cleanup_profile = _cleanup_profile()
    project_oauth_source_profile = evidence.project_oauth_source.profile
    hook_profile = RuntimeContractPin(
        HARNESS_HOOK_RELAY_IMPLEMENTATION_ID,
        HARNESS_HOOK_RELAY_PROFILE_CONTENT_SHA256,
    )
    tool_profile = RuntimeContractPin(
        HARNESS_TOOL_MEDIATOR_IMPLEMENTATION_ID,
        HARNESS_TOOL_MEDIATOR_PROFILE_CONTENT_SHA256,
    )
    environment_pin = _environment_pin(
        model_contracts=model_contracts,
        oauth_contracts=oauth_contracts,
        gateway_profile_contracts=gateway_profile_contracts,
        attempt_policy_contracts=attempt_policy_contracts,
        bootstrap_policy_contracts=bootstrap_policy_contracts,
        credential_contracts=credential_contracts,
        project_oauth_source_profile=project_oauth_source_profile,
        mount_profile=mount_profile,
        hook_profile=hook_profile,
        tool_profile=tool_profile,
        cleanup_profile=cleanup_profile,
        feasibility_pins=tuple((pin_id, pins[pin_id]) for pin_id in _FEASIBILITY_PIN_IDS),
    )
    environment = ExecutionEnvironmentRuntimeDeclaration(
        implementation_id=PRODUCTION_DOCKER_IMPLEMENTATION_ID,
        implementation_version=PRODUCTION_DOCKER_IMPLEMENTATION_VERSION,
        configuration_sha256=environment_pin,
        agent_network_mode=ExecutionNetworkMode.DECLARED_PROVIDER_GATEWAYS_ONLY,
        evaluator_network_mode=ExecutionNetworkMode.NONE,
        model_gateway_contracts=model_contracts,
        oauth_gateway_contracts=oauth_contracts,
        gateway_profile_contracts=gateway_profile_contracts,
        attempt_gateway_policy_contracts=attempt_policy_contracts,
        oauth_bootstrap_gateway_policy_contracts=bootstrap_policy_contracts,
        credential_materialization_profiles=credential_contracts,
        project_oauth_source_profile=project_oauth_source_profile,
        mount_profile=mount_profile,
        hook_relay_profile=hook_profile,
        tool_mediator_profile=tool_profile,
        cleanup_profile=cleanup_profile,
    )
    pins["production-declared-gateway-profile"] = _gateway_profile_aggregate_pin(profiles)
    pins["production-credential-materializer-evidence"] = _credential_materializer_aggregate_pin(
        profiles
    )
    pins["production-execution-environment"] = environment_pin
    pins["production-project-oauth-source"] = project_oauth_source_profile.content_sha256

    runtime = {
        "oauth_feasibility_live_results": {
            "claude-code": claude_live_payload,
            "codex": codex_live_payload,
        },
        "provider_hook_live_result": hook_result_payload,
        "agents": agents,
        "evaluator": {
            "evaluator_id": "pytest",
            "configuration_sha256": _evaluator_configuration_sha256(),
            "image": evaluator_image,
        },
        "mechanisms": _mechanism_payloads(),
        "gateway_image": gateway_image,
        "gateway_profiles": [value.raw for value in profiles],
        "project_oauth_source": (
            project_oauth_source_runtime_configuration_payload(evidence.project_oauth_source)
        ),
        "execution_environment": _environment_payload(
            environment,
            feasibility_pin_ids=list(_FEASIBILITY_PIN_IDS),
        ),
    }
    if tuple(pins) != runtime_schema._REQUIRED_PIN_IDS:
        pins = {pin_id: pins[pin_id] for pin_id in runtime_schema._REQUIRED_PIN_IDS}
    runtime_schema._parse_locked_runtime(runtime, dict(pins))
    lock = {
        "schema_version": runtime_schema._RUNTIME_LOCK_SCHEMA_VERSION,
        "lock_id": "core-v1-batch-1-production-v1",
        "plan": dict(_PLAN),
        "required_pins": [
            {"pin_id": pin_id, "content_sha256": pins[pin_id]}
            for pin_id in runtime_schema._REQUIRED_PIN_IDS
        ],
        "runtime": runtime,
    }
    return _canonical_json(lock) + b"\n"


def _single_image_topology_gateway_request(
    *,
    agent_request: ContainerImageAdmissionRequest,
    agent_content_id: str,
    provider_evidence: tuple[ProviderHookProviderEvidence, ...],
) -> ContainerImageAdmissionRequest:
    """Derive the gateway role only after exact topology-image evidence agrees."""

    if tuple(value.provider_id for value in provider_evidence) != (
        "claude-code",
        "codex",
    ):
        raise ValueError("provider hook evidence must use canonical Claude/Codex order")
    if any(value.resolved_image_content_id != agent_content_id for value in provider_evidence):
        raise ValueError("provider hook topology image differs from the admitted Agent image")
    return replace(agent_request, image_role=ContainerImageRole.GATEWAY)


def _require_oauth_feasibility_bindings(
    *,
    envelopes: tuple[
        OAuthFeasibilityLiveEnvelope,
        OAuthFeasibilityLiveEnvelope,
    ],
    profiles: tuple[_BuiltGatewayProfile, ...],
    agent_image_content_id: str,
    harness_source_sha256: str,
    agent_image_request: ContainerImageAdmissionRequest,
    project_oauth_source: ProjectOAuthSourceRuntimeConfiguration,
) -> None:
    """Cross-bind retained OAuth claims to formal profile components."""

    cli_versions = {value.cli_id: value for value in agent_image_request.expected_cli_versions}
    if set(cli_versions) != {"claude", "codex"}:
        raise ValueError("Agent image must declare exact Claude and Codex CLI identities")
    if tuple(envelope.runtime_binding.provider for envelope in envelopes) != (
        AgentProvider.CLAUDE_CODE,
        AgentProvider.CODEX,
    ):
        raise ValueError("OAuth feasibility results must use canonical provider order")
    if tuple(profile.provider for profile in profiles) != (
        AgentProvider.CLAUDE_CODE,
        AgentProvider.CODEX,
    ):
        raise ValueError("formal gateway profiles must use canonical provider order")
    for envelope, profile in zip(envelopes, profiles, strict=True):
        cli_id = "claude" if profile.provider is AgentProvider.CLAUDE_CODE else "codex"
        cli = cli_versions[cli_id]
        expected = OAuthFeasibilityRuntimeBinding(
            provider=profile.provider,
            coding_agent_id=profile.coding_agent_id,
            harness_source_sha256=harness_source_sha256,
            agent_image_content_id=agent_image_content_id,
            platform=agent_image_request.expected_platform,
            cli_id=cli.cli_id,
            cli_version=cli.version,
            cli_executable_path=cli.executable_path,
            gateway_feasibility_contract=(
                build_oauth_gateway_feasibility_runtime_contract(
                    coding_agent_id=profile.coding_agent_id,
                    provider=profile.provider,
                    attempt_gateway_policy=profile.attempt_policy,
                    oauth_bootstrap_gateway_policy=profile.bootstrap_policy,
                    model_gateway_contract=profile.model_contract,
                    oauth_gateway_contract=profile.oauth_contract,
                    credential_materialization_profile=RuntimeContractPin(
                        profile.credential_contract.profile_contract_id,
                        profile.credential_contract.profile_content_sha256,
                    ),
                    project_oauth_source_profile=(project_oauth_source.profile),
                )
            ),
            credential_materialization_profile=RuntimeContractPin(
                profile.credential_contract.profile_contract_id,
                profile.credential_contract.profile_content_sha256,
            ),
            project_oauth_source=project_oauth_source,
        )
        if envelope.runtime_binding != expected:
            raise ValueError(
                f"{profile.coding_agent_id} OAuth feasibility runtime "
                "binding differs from the formal runtime"
            )


def _build_gateway_profile(
    *,
    coding_agent_id: str,
    provider: AgentProvider,
    provider_evidence: ProviderHookProviderEvidence,
    gateway_request: ContainerImageAdmissionRequest,
    gateway_content_id: str,
) -> _BuiltGatewayProfile:
    contracts = _build_gateway_contracts(
        coding_agent_id=coding_agent_id,
        provider=provider,
        image_reference=gateway_request.image_reference,
    )
    attempt_policy = contracts.attempt_policy
    bootstrap_policy = contracts.bootstrap_policy
    model_contract = contracts.model_contract
    oauth_contract = contracts.oauth_contract
    credential_contract = contracts.credential_contract
    model_runtime = ModelRuntimeDeclaration(
        provider_evidence.requested_model_id,
        provider_evidence.resolved_model_id,
        provider_evidence.model_request_parameters,
    )
    profile_contract_id = f"{coding_agent_id}-declared-gateway-profile-v1"
    profile_values = {
        "coding_agent_id": coding_agent_id,
        "provider": provider,
        "gateway_image": _ProfileImageIdentity(
            gateway_request.image_reference,
            gateway_content_id,
        ),
        "sidecar_program": build_production_gateway_sidecar_program(),
        "model_runtime": model_runtime,
        "attempt_gateway_policy": attempt_policy,
        "oauth_bootstrap_gateway_policy": bootstrap_policy,
        "model_gateway_contract": model_contract,
        "oauth_gateway_contract": oauth_contract,
        "credential_materialization_profile": RuntimeContractPin(
            credential_contract.profile_contract_id,
            credential_contract.profile_content_sha256,
        ),
        "requested_scopes": credential_contract.requested_scopes,
        "bootstrap_method": credential_contract.bootstrap_method,
        "profile_contract_id": profile_contract_id,
    }
    content_sha256 = production_gateway_profile_content_sha256(**profile_values)
    raw = {
        "coding_agent_id": coding_agent_id,
        "provider": provider.value,
        "attempt_gateway_policy": attempt_gateway_policy_payload(attempt_policy),
        "oauth_bootstrap_gateway_policy": oauth_bootstrap_policy_payload(bootstrap_policy),
        "model_gateway_contract_id": model_contract.contract_id,
        "oauth_gateway_contract_id": oauth_contract.contract_id,
        "credential_materialization_profile_contract_id": (credential_contract.profile_contract_id),
        "requested_scopes": list(credential_contract.requested_scopes),
        "bootstrap_method": credential_contract.bootstrap_method.value,
        "profile_contract_id": profile_contract_id,
        "profile_content_sha256": content_sha256,
    }
    return _BuiltGatewayProfile(
        coding_agent_id=coding_agent_id,
        provider=provider,
        provider_evidence=provider_evidence,
        attempt_policy=attempt_policy,
        bootstrap_policy=bootstrap_policy,
        model_contract=model_contract,
        oauth_contract=oauth_contract,
        credential_contract=credential_contract,
        feasibility_credential_contract=(contracts.feasibility_credential_contract),
        profile_contract_id=profile_contract_id,
        profile_content_sha256=content_sha256,
        raw=raw,
    )


def _build_gateway_contracts(
    *,
    coding_agent_id: str,
    provider: AgentProvider,
    image_reference: str,
) -> _BuiltGatewayContracts:
    bundle = _profile_gateway_bundle(provider, image_reference)
    attempt_policy = build_subscription_attempt_gateway_policy(
        policy_id=f"{coding_agent_id}-subscription-attempt-policy-v1",
        gateway_bundle=bundle,
        model_max_provider_requests_per_attempt=100,
        model_max_concurrent_provider_requests=4,
        model_max_provider_requests_per_window=20,
        model_rate_window_seconds=60,
        oauth_max_provider_requests_per_attempt=20,
        oauth_max_concurrent_provider_requests=2,
        oauth_max_provider_requests_per_window=10,
        oauth_rate_window_seconds=60,
    )
    bootstrap_policy = OAuthBootstrapGatewayPolicy(
        policy_id=f"{coding_agent_id}-oauth-bootstrap-policy-v1",
        allowed_oauth_routes=bundle.oauth.allowed_routes,
        max_provider_requests=20,
        max_concurrent_provider_requests=2,
        rate=FixedWindowRatePolicy(
            max_provider_requests=10,
            window_seconds=60,
            window_origin=RateWindowOrigin.BOOTSTRAP_ACTIVATION,
        ),
        work_timeout_seconds=300,
        close_timeout_seconds=30,
    )
    contract_prefix = "anthropic" if provider is AgentProvider.CLAUDE_CODE else "openai"
    model_contract = _gateway_surface_contract(
        contract_id=f"{contract_prefix}-model-gateway-v1",
        provider=provider,
        bundle=bundle,
        surface=GatewaySurface.MODEL,
    )
    oauth_contract = _gateway_surface_contract(
        contract_id=f"{contract_prefix}-oauth-gateway-v1",
        provider=provider,
        bundle=bundle,
        surface=GatewaySurface.OAUTH,
    )
    feasibility_credential_contract = runtime_schema._build_official_oauth_materialization_contract(
        provider=provider,
        profile_contract_id=(
            "claude-official-oauth-v1"
            if provider is AgentProvider.CLAUDE_CODE
            else "codex-app-server-device-code-v1"
        ),
        requested_scopes=(
            (
                "org:create_api_key",
                "user:file_upload",
                "user:inference",
                "user:mcp_servers",
                "user:profile",
                "user:sessions:claude_code",
            )
            if provider is AgentProvider.CLAUDE_CODE
            else ("openid", "profile")
        ),
        bootstrap_method=(CredentialBootstrapMethod.OFFICIAL_BROWSER_CODE_ASSISTED),
    )
    credential_contract = build_project_oauth_materialization_profile(provider)
    return _BuiltGatewayContracts(
        bundle=bundle,
        attempt_policy=attempt_policy,
        bootstrap_policy=bootstrap_policy,
        model_contract=model_contract,
        oauth_contract=oauth_contract,
        credential_contract=credential_contract,
        feasibility_credential_contract=feasibility_credential_contract,
    )


def _profile_gateway_bundle(
    provider: AgentProvider,
    image_reference: str,
) -> DeclaredGatewayBundle:
    return build_declared_gateway_bundle(
        identity=CodingTaskGatewayIdentity(
            identity_id="profile-gateway",
            coding_task_id="profile-task",
            provider=provider,
        ),
        image_ref=image_reference,
        agent_network_name="profile-agent-network",
        egress_network_name="profile-egress-network",
        deployment_container_name="profile-gateway-container",
        model_network_alias="model",
        oauth_network_alias="oauth",
    )


def _gateway_surface_contract(
    *,
    contract_id: str,
    provider: AgentProvider,
    bundle: DeclaredGatewayBundle,
    surface: GatewaySurface,
) -> RuntimeContractPin:
    spec = bundle.model if surface is GatewaySurface.MODEL else bundle.oauth
    deployment = bundle.deployment
    sidecar = build_production_gateway_sidecar_program()
    payload = {
        "schema_version": "agent-memory-lab.production-gateway-surface-contract/v1",
        "provider": provider.value,
        "surface": surface.value,
        "endpoint": {
            "network_alias": spec.endpoint.network_alias,
            "port": spec.endpoint.port,
        },
        "allowed_routes": [
            {
                "surface": route.surface.value,
                "method": route.method.value,
                "target": route.target,
            }
            for route in spec.allowed_routes
        ],
        "upstream_authorities": list(spec.upstream_authorities),
        "direct_provider_route_denied": spec.direct_provider_route_denied,
        "general_proxy_disabled": spec.general_proxy_disabled,
        "control": {
            "port": deployment.control_port,
            "bind_host": deployment.control_bind_host,
            "transport": deployment.control_transport.value,
            "reachable_from_agent_network": (deployment.control_reachable_from_agent_network),
        },
        "read_only_root": deployment.read_only_root,
        "sidecar": {
            "node_executable": str(sidecar.node_executable),
            "source_sha256": sidecar.server_source_sha256,
        },
        "contract_id": contract_id,
    }
    return RuntimeContractPin(
        contract_id,
        runtime_schema._canonical_content_sha256(payload),
    )


def _agent_payload(
    provider: ProviderHookProviderEvidence,
    image: dict[str, object],
) -> dict[str, object]:
    if provider.provider_id == "claude-code":
        identity = (
            "claude-code",
            "/usr/local/bin/claude",
            "claude-model-configuration",
            "claude-provider-native-hook-cadence-effect",
            "claude-live-hooks-v1",
        )
    elif provider.provider_id == "codex":
        identity = (
            "codex",
            "/usr/local/bin/codex",
            "codex-model-configuration",
            "codex-provider-native-hook-cadence-effect",
            "codex-live-hooks-v1",
        )
    else:
        raise ValueError("provider hook evidence names an unsupported provider")
    coding_agent_id, executable, model_pin, hook_pin, evidence_id = identity
    return {
        "coding_agent_id": coding_agent_id,
        "provider_id": provider.provider_id,
        "executable_path": executable,
        "requested_model_id": provider.requested_model_id,
        "resolved_model_id": provider.resolved_model_id,
        "model_request_parameters": [
            {"name": value.name, "value": value.value}
            for value in provider.model_request_parameters
        ],
        "model_evidence_pin_id": model_pin,
        "hook_cadence_effect_evidence": {
            "evidence_id": evidence_id,
            "native_hook_contract_version": (provider.native_hook_contract_version),
            "content_sha256": (provider.hook_cadence_effect_content_sha256),
            "evidence_pin_id": hook_pin,
        },
        "image": image,
    }


def _model_pin(provider: ProviderHookProviderEvidence) -> str:
    payload = {
        "provider_id": provider.provider_id,
        "native_hook_contract_version": (provider.native_hook_contract_version),
        "requested_model_id": provider.requested_model_id,
        "resolved_model_id": provider.resolved_model_id,
        "model_request_parameters": [
            {"name": value.name, "value": value.value}
            for value in provider.model_request_parameters
        ],
        "strategy_evidence_sha256": list(provider.strategy_evidence_sha256),
    }
    if provider.provider_id == "codex":
        payload["declared_gateway_invocation_profile_content_sha256"] = (
            CODEX_DECLARED_GATEWAY_INVOCATION_PROFILE_CONTENT_SHA256
        )
    return runtime_schema._canonical_content_sha256(payload)


def _image_payload(
    evidence_pin_id: str,
    request: ContainerImageAdmissionRequest,
    content_id: str,
) -> dict[str, object]:
    return {
        "evidence_pin_id": evidence_pin_id,
        "reference": request.image_reference,
        "content_id": content_id,
        "platform": request.expected_platform,
        "python_version": request.expected_python_version,
        "node_version": request.expected_node_version,
        "cli_versions": [
            {
                "cli_id": value.cli_id,
                "executable_path": str(value.executable_path),
                "version": value.version,
            }
            for value in request.expected_cli_versions
        ],
        "dependency_versions": [
            {"name": value.name, "version": value.version}
            for value in request.expected_dependency_versions
        ],
        "tools": [
            {
                "executable": value.executable,
                "container_path": str(value.container_path),
                "content_sha256": value.content_sha256,
                "version": value.version,
                "source_revision": value.source_revision,
            }
            for value in request.expected_tools
        ],
    }


def _image_pin(
    request: ContainerImageAdmissionRequest,
    content_id: str,
) -> str:
    payload = _image_payload("unused", request, content_id)
    del payload["evidence_pin_id"]
    payload["image_role"] = request.image_role.value
    return runtime_schema._canonical_content_sha256(payload)


def _gateway_profile_aggregate_pin(
    profiles: tuple[_BuiltGatewayProfile, ...],
) -> str:
    return runtime_schema._canonical_content_sha256(
        {
            "schema_version": (runtime_schema._GATEWAY_PROFILE_AGGREGATE_SCHEMA_VERSION),
            "gateway_profiles": [
                {
                    "coding_agent_id": value.coding_agent_id,
                    "provider": value.provider.value,
                    "profile_contract_id": value.profile_contract_id,
                    "profile_content_sha256": (value.profile_content_sha256),
                }
                for value in profiles
            ],
        }
    )


def _credential_materializer_aggregate_pin(
    profiles: tuple[_BuiltGatewayProfile, ...],
) -> str:
    return runtime_schema._canonical_content_sha256(
        {
            "schema_version": (runtime_schema._CREDENTIAL_MATERIALIZER_AGGREGATE_SCHEMA_VERSION),
            "credential_materialization_profiles": [
                {
                    "coding_agent_id": value.coding_agent_id,
                    "provider": value.provider.value,
                    "contract_id": (value.credential_contract.profile_contract_id),
                    "profile_content_sha256": (value.credential_contract.profile_content_sha256),
                }
                for value in profiles
            ],
        }
    )


def _mount_profile() -> RuntimeContractPin:
    return RuntimeContractPin(
        "production-mounts-v1",
        runtime_schema._canonical_content_sha256(
            {
                "schema_version": "agent-memory-lab.production-mount-profile/v1",
                "agent_root": "read_only",
                "agent_home": "per-coding-task-tmpfs",
                "credential_store": "provider-specific-root-owned-tmpfs",
                "candidate_workspace": "coding-task-scoped",
                "raw_tools": "masked-from-agent",
                "run_recorder": "unmounted",
                "gateway_private_state": "root-owned-tmpfs-unmounted-from-agent",
                "evaluator_candidate_source": "read_only",
            }
        ),
    )


def _cleanup_profile() -> RuntimeContractPin:
    return RuntimeContractPin(
        "bounded-production-cleanup-v1",
        runtime_schema._canonical_content_sha256(
            {
                "schema_version": "agent-memory-lab.production-cleanup-profile/v1",
                "attempt_close_order": [
                    "REVOKING",
                    "stop_agent_processes",
                    "cancel_inflight_requests",
                    "drain_streams",
                    "observe_zero_active_requests",
                    "seal",
                    "REVOKED",
                ],
                "environment_close": "independent-bounded-watchdog",
                "credential_store_destroyed": True,
                "captured_output_drained": True,
                "unknown_late_usage_rejected": True,
            }
        ),
    )


def _environment_pin(
    *,
    model_contracts: tuple[RuntimeContractPin, ...],
    oauth_contracts: tuple[RuntimeContractPin, ...],
    gateway_profile_contracts: tuple[RuntimeContractPin, ...],
    attempt_policy_contracts: tuple[RuntimeContractPin, ...],
    bootstrap_policy_contracts: tuple[RuntimeContractPin, ...],
    credential_contracts: tuple[RuntimeContractPin, ...],
    project_oauth_source_profile: RuntimeContractPin,
    mount_profile: RuntimeContractPin,
    hook_profile: RuntimeContractPin,
    tool_profile: RuntimeContractPin,
    cleanup_profile: RuntimeContractPin,
    feasibility_pins: tuple[tuple[str, str], ...],
) -> str:
    return runtime_schema._canonical_content_sha256(
        {
            "implementation_id": PRODUCTION_DOCKER_IMPLEMENTATION_ID,
            "implementation_version": (PRODUCTION_DOCKER_IMPLEMENTATION_VERSION),
            "agent_network_mode": (ExecutionNetworkMode.DECLARED_PROVIDER_GATEWAYS_ONLY.value),
            "evaluator_network_mode": ExecutionNetworkMode.NONE.value,
            "model_gateway_contracts": _pin_tuples(model_contracts),
            "oauth_gateway_contracts": _pin_tuples(oauth_contracts),
            "gateway_profile_contracts": _pin_tuples(gateway_profile_contracts),
            "attempt_gateway_policy_contracts": _pin_tuples(attempt_policy_contracts),
            "oauth_bootstrap_gateway_policy_contracts": _pin_tuples(bootstrap_policy_contracts),
            "credential_materialization_profiles": _pin_tuples(credential_contracts),
            "project_oauth_source_profile": _pin_tuple(project_oauth_source_profile),
            "mount_profile": _pin_tuple(mount_profile),
            "hook_relay_profile": _pin_tuple(hook_profile),
            "tool_mediator_profile": _pin_tuple(tool_profile),
            "cleanup_profile": _pin_tuple(cleanup_profile),
            "codex_workspace_write_seccomp_profile": (CODEX_WORKSPACE_WRITE_SECCOMP_CONTRACT),
            "feasibility_pins": feasibility_pins,
        }
    )


def _environment_payload(
    declaration: ExecutionEnvironmentRuntimeDeclaration,
    *,
    feasibility_pin_ids: list[str],
) -> dict[str, object]:
    return {
        "implementation_id": declaration.implementation_id,
        "implementation_version": declaration.implementation_version,
        "configuration_sha256": declaration.configuration_sha256,
        "evidence_pin_id": "production-execution-environment",
        "feasibility_pin_ids": feasibility_pin_ids,
        "agent_network_mode": declaration.agent_network_mode.value,
        "evaluator_network_mode": declaration.evaluator_network_mode.value,
        "model_gateway_contracts": _pin_payloads(declaration.model_gateway_contracts),
        "oauth_gateway_contracts": _pin_payloads(declaration.oauth_gateway_contracts),
        "gateway_profile_contracts": _pin_payloads(declaration.gateway_profile_contracts),
        "attempt_gateway_policy_contracts": _pin_payloads(
            declaration.attempt_gateway_policy_contracts
        ),
        "oauth_bootstrap_gateway_policy_contracts": _pin_payloads(
            declaration.oauth_bootstrap_gateway_policy_contracts
        ),
        "credential_materialization_profiles": _pin_payloads(
            declaration.credential_materialization_profiles
        ),
        "project_oauth_source_profile": _pin_payload(declaration.project_oauth_source_profile),
        "mount_profile": _pin_payload(declaration.mount_profile),
        "hook_relay_profile": _pin_payload(declaration.hook_relay_profile),
        "tool_mediator_profile": _pin_payload(declaration.tool_mediator_profile),
        "cleanup_profile": _pin_payload(declaration.cleanup_profile),
    }


def _mechanism_payloads() -> list[dict[str, str]]:
    declarations = (
        (
            "none",
            {
                "schema_version": "agent-memory-lab.mechanism-configuration/v1",
                "mechanism_id": "none",
                "contributions": [],
                "state_scopes": [],
                "audit_policy": "no_external_state",
            },
        ),
        (
            "ai_wiki_no_router@b6607b0-default-v1",
            {
                "schema_version": "agent-memory-lab.mechanism-configuration/v1",
                "mechanism_id": "ai_wiki_no_router@b6607b0-default-v1",
                "source_commit": AI_WIKI_COMMIT,
                "version": AI_WIKI_VERSION,
                "profile": AI_WIKI_PROFILE,
                "allowed_tool_subcommands": [
                    ["record-reuse"],
                    ["record-reuse-check"],
                ],
            },
        ),
        (
            "pskoett_self_improvement_loop@20e64cec-full-hooks-v1",
            {
                "schema_version": "agent-memory-lab.mechanism-configuration/v1",
                "mechanism_id": ("pskoett_self_improvement_loop@20e64cec-full-hooks-v1"),
                "source_commit": SELF_IMPROVEMENT_COMMIT,
                "self_improvement_tree": SELF_IMPROVEMENT_TREE,
                "pre_flight_check_tree": PRE_FLIGHT_CHECK_TREE,
                "transform_id": SELF_IMPROVEMENT_TRANSFORM_ID,
                "transform_sha256": SELF_IMPROVEMENT_TRANSFORM_SHA256,
                "final_bundle_sha256": (SELF_IMPROVEMENT_FINAL_BUNDLE_SHA256),
            },
        ),
    )
    return [
        {
            "mechanism_id": mechanism_id,
            "configuration_sha256": (runtime_schema._canonical_content_sha256(payload)),
        }
        for mechanism_id, payload in declarations
    ]


def _evaluator_configuration_sha256() -> str:
    return runtime_schema._canonical_content_sha256(
        {
            "schema_version": "agent-memory-lab.evaluator-configuration/v1",
            "evaluator_id": "pytest",
            "implementation": "PytestEvaluator",
            "command_prefix": [
                "python",
                "-m",
                "pytest",
                "-q",
                "-p",
                "no:cacheprovider",
            ],
            "candidate_source": "read_only",
            "authoritative_guards": "harness_owned_hash_pinned",
            "network_mode": "none",
        }
    )


def _pin_payload(pin: RuntimeContractPin) -> dict[str, str]:
    return {
        "contract_id": pin.contract_id,
        "content_sha256": pin.content_sha256,
    }


def _pin_payloads(
    pins: tuple[RuntimeContractPin, ...],
) -> list[dict[str, str]]:
    return [_pin_payload(value) for value in pins]


def _pin_tuple(pin: RuntimeContractPin) -> tuple[str, str]:
    return pin.contract_id, pin.content_sha256


def _pin_tuples(
    pins: tuple[RuntimeContractPin, ...],
) -> list[tuple[str, str]]:
    return [_pin_tuple(value) for value in pins]


def _sorted_pins(values) -> tuple[RuntimeContractPin, ...]:
    return tuple(sorted(values, key=lambda value: value.contract_id))


def _canonical_evidence_object(serialized: bytes) -> dict[str, object]:
    try:
        value = json.loads(
            serialized,
            object_pairs_hook=_unique_object,
            parse_constant=_reject_json_constant,
        )
        if type(value) is not dict or serialized != _canonical_json(value) + b"\n":
            raise ValueError
        return value
    except (
        TypeError,
        ValueError,
        UnicodeError,
        OverflowError,
        json.JSONDecodeError,
    ):
        raise ValueError("runtime lock evidence bytes are not canonical") from None


def _require_image_declaration(
    request: ContainerImageAdmissionRequest,
    content_id: str,
    *,
    expected_role: ContainerImageRole,
) -> None:
    if (
        type(request) is not ContainerImageAdmissionRequest
        or request.image_role is not expected_role
        or type(content_id) is not str
        or _CONTENT_ID.fullmatch(content_id) is None
        or _DIGEST_PINNED_REFERENCE.fullmatch(request.image_reference) is None
        or request.image_reference.rsplit("@", maxsplit=1)[1] != content_id
    ):
        raise ValueError(f"{expected_role.value} image declaration is not content-addressed")


def _canonical_json(value: object) -> bytes:
    return json.dumps(
        value,
        allow_nan=False,
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def _unique_object(
    pairs: list[tuple[str, object]],
) -> dict[str, object]:
    value: dict[str, object] = {}
    for key, item in pairs:
        if type(key) is not str or key in value:
            raise ValueError
        value[key] = item
    return value


def _reject_json_constant(_value: str) -> object:
    raise ValueError
