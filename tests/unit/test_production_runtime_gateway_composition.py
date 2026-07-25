from __future__ import annotations

import hashlib
import json
import subprocess
from dataclasses import replace
from pathlib import Path, PurePosixPath

import pytest

from agent_memory_lab.authentication import (
    AgentProvider,
    CodingTaskGatewayIdentity,
)
from agent_memory_lab.cli import production_runtime
from agent_memory_lab.cli.production_runtime import (
    _CREDENTIAL_MATERIALIZER_AGGREGATE_SCHEMA_VERSION,
    _GATEWAY_PROFILE_AGGREGATE_SCHEMA_VERSION,
    ProductionRuntimeGate,
    ProductionRuntimeGateError,
    _canonical_content_sha256,
    _compose_runtime_bindings,
    _LockedAgent,
    _LockedEvaluator,
    _LockedGatewayProfile,
    _LockedImage,
    _LockedMechanism,
    _LockedRuntime,
    _parse_locked_gateway_profiles,
    _SupportedPlanKind,
    load_production_formal_runtime,
)
from agent_memory_lab.execution.codex_workspace_write_seccomp import (
    CodexWorkspaceWriteSeccompError,
)
from agent_memory_lab.execution.container_image_admission import (
    ContainerCliVersion,
    ContainerImageAdmissionRequest,
    ContainerImageRole,
    _inspect_and_admit_container_image,
)
from agent_memory_lab.execution.hook_dispatch_relay import (
    HARNESS_HOOK_RELAY_IMPLEMENTATION_ID,
    HARNESS_HOOK_RELAY_PROFILE_CONTENT_SHA256,
)
from agent_memory_lab.execution.tool_mediator import (
    HARNESS_TOOL_MEDIATOR_IMPLEMENTATION_ID,
    HARNESS_TOOL_MEDIATOR_PROFILE_CONTENT_SHA256,
)
from agent_memory_lab.implementations.authentication.project_oauth_materialization import (
    ProjectOAuthMaterializationProfile,
    build_project_oauth_materialization_profile,
)
from agent_memory_lab.implementations.authentication.project_oauth_source_runtime import (
    build_project_oauth_source_runtime_configuration,
)
from agent_memory_lab.model_gateway.attempt_grant import ModelRuntimeDeclaration
from agent_memory_lab.model_gateway.bootstrap import (
    OAuthBootstrapGatewayPolicy,
    oauth_bootstrap_policy_payload,
)
from agent_memory_lab.model_gateway.policy import (
    FixedWindowRatePolicy,
    RateWindowOrigin,
    attempt_gateway_policy_payload,
    build_subscription_attempt_gateway_policy,
)
from agent_memory_lab.model_gateway.production_sidecar import (
    PRODUCTION_GATEWAY_SIDECAR_SOURCE_SHA256,
    build_production_gateway_sidecar_program,
)
from agent_memory_lab.model_gateway.profile import (
    ProductionGatewayProfile,
    production_gateway_profile_content_sha256,
)
from agent_memory_lab.model_gateway.topology import build_declared_gateway_bundle
from agent_memory_lab.models.experiment import (
    ExecutionEnvironmentRuntimeDeclaration,
    ExecutionNetworkMode,
    RuntimeContractPin,
)
from agent_memory_lab.models.hook_dispatch import HookCadenceEffectEvidence

_PROJECT_OAUTH_SOURCE = build_project_oauth_source_runtime_configuration(
    helper_executable=Path(
        "/Users/test/.agent-memory-lab/oauth/bin/" "agent-memory-lab-oauth-keychain"
    ),
    helper_content_sha256="f" * 64,
    lock_root=Path("/Users/test/.agent-memory-lab/oauth/locks"),
)


class _AdmissionRunner:
    def __init__(self, request: ContainerImageAdmissionRequest, content_id: str) -> None:
        self._content_id = content_id
        self._report = {
            "schema_version": 1,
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
            "dependency_versions": [],
            "tools": [],
        }

    def __call__(self, command: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        arguments = command[1:]
        if arguments[:2] == ["image", "inspect"]:
            return subprocess.CompletedProcess(
                command,
                0,
                f"{self._content_id}\tlinux\tarm64\n",
                "",
            )
        if arguments and arguments[0] == "create":
            return subprocess.CompletedProcess(command, 0, "e" * 64 + "\n", "")
        if arguments[:2] == ["start", "--attach"]:
            return subprocess.CompletedProcess(
                command,
                0,
                json.dumps(self._report, sort_keys=True) + "\n",
                "",
            )
        if arguments[:2] == ["rm", "--force"]:
            return subprocess.CompletedProcess(command, 0, "e" * 64 + "\n", "")
        if arguments and arguments[0] == "ps":
            return subprocess.CompletedProcess(command, 0, "", "")
        raise AssertionError(command)


def _image(
    label: str,
    character: str,
    role: ContainerImageRole,
    *,
    cli_versions: tuple[ContainerCliVersion, ...] = (),
) -> _LockedImage:
    return _LockedImage(
        evidence_pin_id=f"{label}-image",
        expected_content_id="sha256:" + character * 64,
        request=ContainerImageAdmissionRequest(
            image_reference=(
                f"example.invalid/{label}@sha256:" + hashlib.sha256(label.encode()).hexdigest()
            ),
            expected_platform="linux/arm64",
            expected_python_version="3.11.9",
            expected_node_version=None if role is ContainerImageRole.EVALUATOR else "v22.17.0",
            expected_cli_versions=cli_versions,
            expected_dependency_versions=(),
            expected_tools=(),
            image_role=role,
        ),
    )


def _admit(image: _LockedImage, root: Path):
    return _inspect_and_admit_container_image(
        image.request,
        docker_client_root=root,
        command_runner=_AdmissionRunner(image.request, image.expected_content_id),
        container_identity_factory=lambda: ("composition-probe", "composition-owner"),
    )


def test_seccomp_profile_failure_maps_to_the_typed_environment_adapter_gate(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    agent_image = _image(
        "seccomp-agent",
        "a",
        ContainerImageRole.AGENT,
    )
    evaluator_image = _image(
        "seccomp-evaluator",
        "b",
        ContainerImageRole.EVALUATOR,
    )
    gateway_image = _image(
        "seccomp-gateway",
        "c",
        ContainerImageRole.GATEWAY,
    )
    admissions = {
        id(image.request): _admit(image, tmp_path / image.evidence_pin_id)
        for image in (agent_image, evaluator_image, gateway_image)
    }
    monkeypatch.setattr(
        production_runtime,
        "inspect_and_admit_container_image",
        lambda request, *, docker_client_root: admissions[id(request)],
    )
    hook_evidence = HookCadenceEffectEvidence(
        evidence_id="codex-hooks",
        provider_id="codex",
        native_hook_contract_version="codex-cli-0.144.1-hooks",
        content_sha256="9" * 64,
    )
    runtime = _LockedRuntime(
        agents=(
            _LockedAgent(
                coding_agent_id="codex",
                provider_id="codex",
                executable_path="/usr/local/bin/codex",
                requested_model_id="gpt-5.4",
                resolved_model_id="gpt-5.4",
                model_request_parameters=(),
                model_evidence_pin_id="codex-model-configuration",
                hook_evidence=hook_evidence,
                hook_evidence_pin_id=("codex-provider-native-hook-cadence-effect"),
                image=agent_image,
            ),
        ),
        evaluator=_LockedEvaluator(
            "pytest",
            "a" * 64,
            evaluator_image,
        ),
        mechanisms=(),
        gateway_image=gateway_image,
        gateway_profiles=(),
        project_oauth_source=_PROJECT_OAUTH_SOURCE,
        execution_environment=ExecutionEnvironmentRuntimeDeclaration(
            implementation_id="docker-pinned-production",
            implementation_version="1",
            configuration_sha256="7" * 64,
            agent_network_mode=ExecutionNetworkMode.NONE,
            evaluator_network_mode=ExecutionNetworkMode.NONE,
            model_gateway_contracts=(),
            oauth_gateway_contracts=(),
            credential_materialization_profiles=(),
            project_oauth_source_profile=_PROJECT_OAUTH_SOURCE.profile,
            mount_profile=RuntimeContractPin("production-mounts-v1", "8" * 64),
            hook_relay_profile=RuntimeContractPin(
                HARNESS_HOOK_RELAY_IMPLEMENTATION_ID,
                HARNESS_HOOK_RELAY_PROFILE_CONTENT_SHA256,
            ),
            tool_mediator_profile=RuntimeContractPin(
                HARNESS_TOOL_MEDIATOR_IMPLEMENTATION_ID,
                HARNESS_TOOL_MEDIATOR_PROFILE_CONTENT_SHA256,
            ),
            cleanup_profile=RuntimeContractPin(
                "bounded-production-cleanup-v1",
                "a" * 64,
            ),
        ),
    )

    def reject_profile(*, construction_spec):
        del construction_spec
        raise CodexWorkspaceWriteSeccompError("profile verification failed")

    monkeypatch.setattr(
        production_runtime,
        "ProductionDockerExecutionEnvironmentRuntime",
        reject_profile,
    )

    with pytest.raises(ProductionRuntimeGateError) as raised:
        _compose_runtime_bindings(runtime)

    assert raised.value.gate is ProductionRuntimeGate.ENVIRONMENT_ADAPTER_UNAVAILABLE
    assert "profile verification failed" in str(raised.value)


def _profile(
    *,
    coding_agent_id: str,
    provider: AgentProvider,
    gateway_image: _LockedImage,
    model_runtime: ModelRuntimeDeclaration,
    model_contract: RuntimeContractPin,
    oauth_contract: RuntimeContractPin,
    credential_contract: ProjectOAuthMaterializationProfile,
    admitted_gateway_image,
) -> tuple[_LockedGatewayProfile, ProductionGatewayProfile]:
    bundle = build_declared_gateway_bundle(
        identity=CodingTaskGatewayIdentity(
            identity_id="profile-gateway",
            coding_task_id="profile-task",
            provider=provider,
        ),
        image_ref=gateway_image.request.image_reference,
        agent_network_name="profile-agent-network",
        egress_network_name="profile-egress-network",
        deployment_container_name="profile-gateway-container",
        model_network_alias="model",
        oauth_network_alias="oauth",
    )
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
    credential_profile = RuntimeContractPin(
        credential_contract.profile_contract_id,
        credential_contract.profile_content_sha256,
    )
    values = {
        "coding_agent_id": coding_agent_id,
        "provider": provider,
        "gateway_image": admitted_gateway_image,
        "sidecar_program": build_production_gateway_sidecar_program(),
        "model_runtime": model_runtime,
        "attempt_gateway_policy": attempt_policy,
        "oauth_bootstrap_gateway_policy": bootstrap_policy,
        "model_gateway_contract": model_contract,
        "oauth_gateway_contract": oauth_contract,
        "credential_materialization_profile": credential_profile,
        "requested_scopes": credential_contract.requested_scopes,
        "bootstrap_method": credential_contract.bootstrap_method,
        "profile_contract_id": f"{coding_agent_id}-declared-gateway-profile-v1",
    }
    content_sha256 = production_gateway_profile_content_sha256(**values)
    expected = ProductionGatewayProfile(
        **values,
        profile_content_sha256=content_sha256,
    )
    locked = _LockedGatewayProfile(
        coding_agent_id=coding_agent_id,
        provider=provider,
        attempt_gateway_policy=attempt_policy,
        oauth_bootstrap_gateway_policy=bootstrap_policy,
        model_gateway_contract=model_contract,
        oauth_gateway_contract=oauth_contract,
        credential_materialization_contract=credential_contract,
        requested_scopes=credential_contract.requested_scopes,
        bootstrap_method=credential_contract.bootstrap_method,
        profile_contract_id=expected.profile_contract_id,
        profile_content_sha256=expected.profile_content_sha256,
    )
    return locked, expected


def test_composition_admits_one_shared_gateway_image_and_builds_exact_profiles(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    agent_image = _image(
        "production-agent",
        "a",
        ContainerImageRole.AGENT,
        cli_versions=(
            ContainerCliVersion("claude", PurePosixPath("/usr/local/bin/claude"), "2.1.185"),
            ContainerCliVersion("codex", PurePosixPath("/usr/local/bin/codex"), "0.144.1"),
        ),
    )
    evaluator_image = _image("production-evaluator", "b", ContainerImageRole.EVALUATOR)
    gateway_image = _image("production-gateway", "c", ContainerImageRole.GATEWAY)
    admitted_gateway = _admit(gateway_image, tmp_path / "expected-gateway")
    model_contracts = (
        RuntimeContractPin("anthropic-model-gateway-v1", "1" * 64),
        RuntimeContractPin("openai-model-gateway-v1", "2" * 64),
    )
    oauth_contracts = (
        RuntimeContractPin("anthropic-oauth-gateway-v1", "3" * 64),
        RuntimeContractPin("openai-oauth-gateway-v1", "4" * 64),
    )
    materialization_contracts = (
        build_project_oauth_materialization_profile(AgentProvider.CLAUDE_CODE),
        build_project_oauth_materialization_profile(AgentProvider.CODEX),
    )
    credential_contracts = tuple(
        RuntimeContractPin(value.profile_contract_id, value.profile_content_sha256)
        for value in materialization_contracts
    )
    claude_model = ModelRuntimeDeclaration("claude-sonnet", "claude-sonnet-4", ())
    codex_model = ModelRuntimeDeclaration("gpt-5.4", "gpt-5.4-2026-06-01", ())
    claude_profile, expected_claude = _profile(
        coding_agent_id="claude-code",
        provider=AgentProvider.CLAUDE_CODE,
        gateway_image=gateway_image,
        model_runtime=claude_model,
        model_contract=model_contracts[0],
        oauth_contract=oauth_contracts[0],
        credential_contract=materialization_contracts[0],
        admitted_gateway_image=admitted_gateway,
    )
    codex_profile, expected_codex = _profile(
        coding_agent_id="codex",
        provider=AgentProvider.CODEX,
        gateway_image=gateway_image,
        model_runtime=codex_model,
        model_contract=model_contracts[1],
        oauth_contract=oauth_contracts[1],
        credential_contract=materialization_contracts[1],
        admitted_gateway_image=admitted_gateway,
    )
    profiles = (claude_profile, codex_profile)
    declaration = ExecutionEnvironmentRuntimeDeclaration(
        implementation_id="docker-pinned-production",
        implementation_version="1",
        configuration_sha256="7" * 64,
        agent_network_mode=ExecutionNetworkMode.DECLARED_PROVIDER_GATEWAYS_ONLY,
        evaluator_network_mode=ExecutionNetworkMode.NONE,
        model_gateway_contracts=model_contracts,
        oauth_gateway_contracts=oauth_contracts,
        gateway_profile_contracts=tuple(
            RuntimeContractPin(value.profile_contract_id, value.profile_content_sha256)
            for value in profiles
        ),
        attempt_gateway_policy_contracts=tuple(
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
        ),
        oauth_bootstrap_gateway_policy_contracts=tuple(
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
        ),
        credential_materialization_profiles=credential_contracts,
        project_oauth_source_profile=_PROJECT_OAUTH_SOURCE.profile,
        mount_profile=RuntimeContractPin("production-mounts-v1", "8" * 64),
        hook_relay_profile=RuntimeContractPin(
            HARNESS_HOOK_RELAY_IMPLEMENTATION_ID,
            HARNESS_HOOK_RELAY_PROFILE_CONTENT_SHA256,
        ),
        tool_mediator_profile=RuntimeContractPin(
            HARNESS_TOOL_MEDIATOR_IMPLEMENTATION_ID,
            HARNESS_TOOL_MEDIATOR_PROFILE_CONTENT_SHA256,
        ),
        cleanup_profile=RuntimeContractPin("bounded-production-cleanup-v1", "a" * 64),
    )

    def hook(identifier: str, provider: str, version: str) -> HookCadenceEffectEvidence:
        return HookCadenceEffectEvidence(
            evidence_id=identifier,
            provider_id=provider,
            native_hook_contract_version=version,
            content_sha256="9" * 64,
        )

    locked_agents = (
        _LockedAgent(
            "claude-code",
            "claude-code",
            "/usr/local/bin/claude",
            claude_model.requested_model_id,
            claude_model.resolved_model_id,
            (),
            "claude-model-configuration",
            hook("claude-hooks", "claude-code", "claude-code-2.1.185-hooks"),
            "claude-provider-native-hook-cadence-effect",
            agent_image,
        ),
        _LockedAgent(
            "codex",
            "codex",
            "/usr/local/bin/codex",
            codex_model.requested_model_id,
            codex_model.resolved_model_id,
            (),
            "codex-model-configuration",
            hook("codex-hooks", "codex", "codex-cli-0.144.1-hooks"),
            "codex-provider-native-hook-cadence-effect",
            agent_image,
        ),
    )
    runtime = _LockedRuntime(
        agents=locked_agents,
        evaluator=_LockedEvaluator("pytest", "a" * 64, evaluator_image),
        mechanisms=(
            _LockedMechanism("none", "b" * 64),
            _LockedMechanism("ai_wiki_no_router@b6607b0-default-v1", "c" * 64),
            _LockedMechanism("pskoett_self_improvement_loop@20e64cec-full-hooks-v1", "d" * 64),
        ),
        gateway_image=gateway_image,
        gateway_profiles=profiles,
        project_oauth_source=_PROJECT_OAUTH_SOURCE,
        execution_environment=declaration,
    )
    raw_profiles = [
        {
            "coding_agent_id": value.coding_agent_id,
            "provider": value.provider.value,
            "attempt_gateway_policy": attempt_gateway_policy_payload(value.attempt_gateway_policy),
            "oauth_bootstrap_gateway_policy": oauth_bootstrap_policy_payload(
                value.oauth_bootstrap_gateway_policy
            ),
            "model_gateway_contract_id": value.model_gateway_contract.contract_id,
            "oauth_gateway_contract_id": value.oauth_gateway_contract.contract_id,
            "credential_materialization_profile_contract_id": (
                value.credential_materialization_profile.contract_id
            ),
            "requested_scopes": list(value.requested_scopes),
            "bootstrap_method": value.bootstrap_method.value,
            "profile_contract_id": value.profile_contract_id,
            "profile_content_sha256": value.profile_content_sha256,
        }
        for value in profiles
    ]
    gateway_aggregate = _canonical_content_sha256(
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
    materializer_aggregate = _canonical_content_sha256(
        {
            "schema_version": _CREDENTIAL_MATERIALIZER_AGGREGATE_SCHEMA_VERSION,
            "credential_materialization_profiles": [
                {
                    "coding_agent_id": value.coding_agent_id,
                    "provider": value.provider.value,
                    "contract_id": value.credential_materialization_profile.contract_id,
                    "profile_content_sha256": (
                        value.credential_materialization_profile.content_sha256
                    ),
                }
                for value in profiles
            ],
        }
    )
    parser_pins = {
        "production-declared-gateway-profile": gateway_aggregate,
        "production-credential-materializer-evidence": materializer_aggregate,
    }
    assert (
        _parse_locked_gateway_profiles(
            raw_profiles,
            pins=parser_pins,
            agents=locked_agents,
            environment=declaration,
        )
        == profiles
    )
    with pytest.raises(ValueError, match="credential materializer pin"):
        _parse_locked_gateway_profiles(
            raw_profiles,
            pins={
                **parser_pins,
                "production-credential-materializer-evidence": "0" * 64,
            },
            agents=locked_agents,
            environment=declaration,
        )
    admission_roles: list[ContainerImageRole] = []

    def admit(request: ContainerImageAdmissionRequest, *, docker_client_root: Path):
        admission_roles.append(request.image_role)
        content = {
            ContainerImageRole.AGENT: agent_image.expected_content_id,
            ContainerImageRole.EVALUATOR: evaluator_image.expected_content_id,
            ContainerImageRole.GATEWAY: gateway_image.expected_content_id,
        }[request.image_role]
        return _inspect_and_admit_container_image(
            request,
            docker_client_root=docker_client_root,
            command_runner=_AdmissionRunner(request, content),
            container_identity_factory=lambda: (
                f"composition-{request.image_role.value}",
                f"composition-{request.image_role.value}-owner",
            ),
        )

    monkeypatch.setattr(
        "agent_memory_lab.cli.production_runtime.inspect_and_admit_container_image",
        admit,
    )

    bindings = _compose_runtime_bindings(runtime)

    assert admission_roles == [
        ContainerImageRole.AGENT,
        ContainerImageRole.EVALUATOR,
        ContainerImageRole.GATEWAY,
    ]
    actual = bindings.execution_environment_runtime.construction_spec.gateway_profiles
    construction_spec = bindings.execution_environment_runtime.construction_spec
    assert construction_spec.project_oauth_source == _PROJECT_OAUTH_SOURCE
    assert construction_spec.credential_materialization_contracts == ()
    assert construction_spec.official_oauth_user_interaction is None
    assert actual == (expected_claude, expected_codex)
    assert all(value.gateway_image is actual[0].gateway_image for value in actual)
    assert all(
        value.sidecar_program.server_source_sha256 == PRODUCTION_GATEWAY_SIDECAR_SOURCE_SHA256
        for value in actual
    )
    with pytest.raises(ValueError, match="source profile"):
        replace(
            construction_spec,
            project_oauth_source=build_project_oauth_source_runtime_configuration(
                helper_executable=_PROJECT_OAUTH_SOURCE.helper_executable,
                helper_content_sha256="e" * 64,
                lock_root=_PROJECT_OAUTH_SOURCE.lock_root,
            ),
        )

    admission_roles.clear()
    runtime_lock_path = tmp_path / "complete.runtime-lock.json"
    runtime_lock_path.write_text("{}", encoding="utf-8")
    monkeypatch.setattr("agent_memory_lab.cli.production_runtime.PlannedExperiment", object)
    monkeypatch.setattr(
        "agent_memory_lab.cli.production_runtime._require_supported_plan",
        lambda _planned: _SupportedPlanKind.CANONICAL_BATCH,
    )
    monkeypatch.setattr(
        "agent_memory_lab.cli.production_runtime._load_runtime_lock",
        lambda _path: {"plan": {}, "required_pins": [], "runtime": {}},
    )
    monkeypatch.setattr(
        "agent_memory_lab.cli.production_runtime._require_lock_plan",
        lambda _lock_plan, _planned, *, plan_kind: None,
    )
    monkeypatch.setattr(
        "agent_memory_lab.cli.production_runtime._parse_locked_runtime",
        lambda _value, _pins: runtime,
    )
    default_bindings = load_production_formal_runtime(
        object(),  # type: ignore[arg-type]
        runtime_lock_path=runtime_lock_path,
    )
    assert admission_roles == [
        ContainerImageRole.AGENT,
        ContainerImageRole.EVALUATOR,
        ContainerImageRole.GATEWAY,
    ]
    default_spec = default_bindings.execution_environment_runtime.construction_spec
    assert default_spec.project_oauth_source == _PROJECT_OAUTH_SOURCE
    assert default_spec.credential_materialization_contracts == ()
    assert default_spec.official_oauth_user_interaction is None
