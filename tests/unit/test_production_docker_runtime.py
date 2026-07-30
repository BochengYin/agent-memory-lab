from __future__ import annotations

import base64
import hashlib
import json
import multiprocessing
import subprocess
from dataclasses import replace
from pathlib import Path, PurePosixPath

import pytest

from agent_memory_lab.authentication import (
    AgentProvider,
    CodingTaskGatewayIdentity,
    CredentialBootstrapEvidence,
    CredentialBootstrapMethod,
    CredentialMaterializationResult,
    CredentialSecretGeneration,
    DestroyableCredentialSecretOwner,
    build_provider_credential_plan,
    credential_registration_context_sha256,
)
from agent_memory_lab.authentication.official_oauth import (
    CredentialRotationObservationPoint,
    CredentialRotationRegistrationRecord,
)
from agent_memory_lab.cli.build_application import (
    ExecutionAgentImageBinding,
    ExecutionEnvironmentConstructionSpec,
    ExecutionEvaluatorBinding,
    ExecutionEvaluatorCatalogBinding,
)
from agent_memory_lab.cli.production_runtime import (
    build_production_official_oauth_materialization_contract,
)
from agent_memory_lab.execution.bounded_subprocess import BoundedSubprocessResult
from agent_memory_lab.execution.codex_workspace_write_seccomp import (
    CodexWorkspaceWriteSeccompError,
)
from agent_memory_lab.execution.container_image_admission import (
    ContainerImageAdmissionRequest,
    ContainerToolArtifact,
    TrustedContainerImageAdmission,
    _inspect_and_admit_container_image,
)
from agent_memory_lab.execution.hook_dispatch_relay import (
    HARNESS_HOOK_RELAY_IMPLEMENTATION_ID,
    HARNESS_HOOK_RELAY_PROFILE_CONTENT_SHA256,
)
from agent_memory_lab.execution.tool_mediator import build_authoritative_tool_descriptor
from agent_memory_lab.experiment_orchestrator.execute_run import FormalRunEnvironmentRequest
from agent_memory_lab.experiment_orchestrator.formal_admission import (
    FormalEvaluatorCatalog,
    FormalEvaluatorCatalogRoute,
)
from agent_memory_lab.implementations.evaluators.pytest_evaluator import PytestEvaluator
from agent_memory_lab.implementations.evaluators.swebench_evaluator import SWEBenchEvaluator
from agent_memory_lab.implementations.execution import production_docker
from agent_memory_lab.implementations.execution.production_docker import (
    PRODUCTION_AI_WIKI_ARTIFACT_PATH,
    PRODUCTION_DOCKER_IMPLEMENTATION_ID,
    PRODUCTION_DOCKER_IMPLEMENTATION_VERSION,
    ProductionDockerExecutionEnvironment,
    ProductionDockerExecutionEnvironmentRuntime,
)
from agent_memory_lab.interfaces.execution_environment import (
    AgentPhasePauseRequested,
    CodingTaskEnvironmentOpenError,
)
from agent_memory_lab.model_gateway import (
    FixedWindowRatePolicy,
    GatewayDeploymentCleanupEvidence,
    GatewayDeploymentOpenError,
    GatewaySidecarProgram,
    ModelRuntimeDeclaration,
    OAuthBootstrapGatewayPolicy,
    ProductionGatewayProfile,
    RateWindowOrigin,
    build_declared_gateway_bundle,
    build_subscription_attempt_gateway_policy,
    production_gateway_profile_content_sha256,
)
from agent_memory_lab.model_gateway.runtime import GatewayDeploymentCleanupUnproven
from agent_memory_lab.models.agent import AgentProcessRequest
from agent_memory_lab.models.agent_setup import (
    HookHandlerExecutionPolicy,
    ResolvedAgentHook,
)
from agent_memory_lab.models.evaluator_catalog import EvaluatorResourceProfile
from agent_memory_lab.models.execution import (
    AgentPhaseExitReason,
    AgentProcessOutputEvidence,
    AgentProcessStreamCaptureEvidence,
    AttemptGrantState,
    AuthoritativeHookDescriptor,
    HarnessHookHandlerBinding,
    HarnessSourceFileSeal,
    OpenAgentPhaseRequest,
    OpenCodingTaskEnvironmentRequest,
)
from agent_memory_lab.models.experiment import (
    ExecutionEnvironmentRuntimeDeclaration,
    ExecutionNetworkMode,
    RuntimeContractPin,
    ScheduledBenchmarkRun,
)
from agent_memory_lab.models.experiment_execution import PausableOpenAgentPhaseRequest
from agent_memory_lab.models.feedback import FeedbackPolicy
from agent_memory_lab.models.hook_dispatch import (
    HookCadenceEffectEvidence,
    HookDispatchDeduplicationPolicy,
    HookDispatchPolicy,
    HookEffectPolicy,
    HookEventIdentitySource,
)
from agent_memory_lab.models.lifecycle import LifecycleTerminationReason
from agent_memory_lab.models.policies import (
    AttemptPolicy,
    PhaseDeadlinePolicy,
    PolicySource,
    ResolvedPolicies,
)
from agent_memory_lab.models.run_records import EnvironmentResourceDisposition
from agent_memory_lab.run_records.secret_filtering import (
    RejectingExactValueRunRecordSecretFilter,
)


class _ImageAdmissionRunner:
    def __init__(self, *, image_content_id: str, tool: ContainerToolArtifact | None) -> None:
        self._image_content_id = image_content_id
        self._tool = tool

    def __call__(
        self,
        command: list[str],
        **_: object,
    ) -> subprocess.CompletedProcess[str]:
        arguments = command[1:]
        if arguments[:2] == ["image", "inspect"]:
            return subprocess.CompletedProcess(
                command,
                0,
                f"{self._image_content_id}\tlinux\tarm64\n",
                "",
            )
        if arguments and arguments[0] == "create":
            return subprocess.CompletedProcess(command, 0, "c" * 64 + "\n", "")
        if arguments[:2] == ["start", "--attach"]:
            tools = []
            if self._tool is not None:
                tools.append(
                    {
                        "executable": self._tool.executable,
                        "container_path": str(self._tool.container_path),
                        "content_sha256": self._tool.content_sha256,
                        "version": self._tool.version,
                        "source_revision": self._tool.source_revision,
                    }
                )
            return subprocess.CompletedProcess(
                command,
                0,
                json.dumps(
                    {
                        "schema_version": 1,
                        "python_version": "3.11.2",
                        "node_version": "v24.15.0",
                        "cli_versions": [],
                        "dependency_versions": [],
                        "tools": tools,
                    },
                    sort_keys=True,
                )
                + "\n",
                "",
            )
        if arguments[:2] == ["rm", "--force"]:
            return subprocess.CompletedProcess(command, 0, "c" * 64 + "\n", "")
        if arguments and arguments[0] == "ps":
            return subprocess.CompletedProcess(command, 0, "", "")
        raise AssertionError(command)


def _trusted_image(
    tmp_path: Path,
    *,
    label: str,
    content_character: str,
    tool: ContainerToolArtifact | None = None,
) -> TrustedContainerImageAdmission:
    request = ContainerImageAdmissionRequest(
        image_reference=f"example.invalid/{label}@sha256:" + "f" * 64,
        expected_platform="linux/arm64",
        expected_python_version="3.11.2",
        expected_node_version="v24.15.0",
        expected_cli_versions=(),
        expected_dependency_versions=(),
        expected_tools=() if tool is None else (tool,),
    )
    return _inspect_and_admit_container_image(
        request,
        docker_client_root=tmp_path / "admission" / label,
        command_runner=_ImageAdmissionRunner(
            image_content_id="sha256:" + content_character * 64,
            tool=tool,
        ),
        container_identity_factory=lambda: (
            f"production-{label}-probe",
            f"production-{label}-owner",
        ),
    )


def _declaration() -> ExecutionEnvironmentRuntimeDeclaration:
    def pin(identity: str, character: str) -> RuntimeContractPin:
        return RuntimeContractPin(identity, character * 64)

    return ExecutionEnvironmentRuntimeDeclaration(
        implementation_id=PRODUCTION_DOCKER_IMPLEMENTATION_ID,
        implementation_version=PRODUCTION_DOCKER_IMPLEMENTATION_VERSION,
        configuration_sha256="1" * 64,
        agent_network_mode=ExecutionNetworkMode.NONE,
        evaluator_network_mode=ExecutionNetworkMode.NONE,
        model_gateway_contracts=(),
        oauth_gateway_contracts=(),
        credential_materialization_profiles=(),
        mount_profile=pin("production-mounts-v1", "3"),
        hook_relay_profile=RuntimeContractPin(
            HARNESS_HOOK_RELAY_IMPLEMENTATION_ID,
            HARNESS_HOOK_RELAY_PROFILE_CONTENT_SHA256,
        ),
        tool_mediator_profile=pin("tool-mediator-not-exercised", "5"),
        cleanup_profile=pin("bounded-docker-cleanup-v1", "6"),
    )


def _resolved_policies() -> ResolvedPolicies:
    attempt = AttemptPolicy(1, 5)
    deadlines = PhaseDeadlinePolicy(2, 2, 2, 4, 2, 2, 2, 2)
    return ResolvedPolicies(
        attempt,
        deadlines,
        FeedbackPolicy.SANITIZED_FAILURE_FEEDBACK,
        attempt,
        deadlines,
        PolicySource.SUITE_CANONICAL,
        True,
        True,
    )


def _gateway_profile(
    tmp_path: Path,
    *,
    provider: AgentProvider = AgentProvider.CODEX,
    credential_materialization_contract=None,
) -> ProductionGatewayProfile:
    source = "setInterval(() => {}, 1000);"
    identity = CodingTaskGatewayIdentity(
        identity_id="profile-gateway",
        coding_task_id="profile-task",
        provider=provider,
    )
    bundle = build_declared_gateway_bundle(
        identity=identity,
        image_ref="example.invalid/profile-gateway@sha256:" + "f" * 64,
        agent_network_name="profile-agent-network",
        egress_network_name="profile-egress-network",
        deployment_container_name="profile-gateway-container",
        model_network_alias="model",
        oauth_network_alias="oauth",
    )
    values = {
        "coding_agent_id": "codex" if provider is AgentProvider.CODEX else "claude-code",
        "provider": provider,
        "gateway_image": _trusted_image(
            tmp_path,
            label=f"{provider.value}-gateway",
            content_character="c",
        ),
        "sidecar_program": GatewaySidecarProgram(
            node_executable=PurePosixPath("/usr/local/bin/node"),
            server_source=source,
            server_source_sha256=hashlib.sha256(source.encode()).hexdigest(),
        ),
        "model_runtime": ModelRuntimeDeclaration(
            requested_model_id=(
                "gpt-5.4" if provider is AgentProvider.CODEX else "claude-sonnet-4-5"
            ),
            resolved_model_id=(
                "gpt-5.4" if provider is AgentProvider.CODEX else "claude-sonnet-4-5-20250929"
            ),
            model_request_parameters=(),
        ),
        "attempt_gateway_policy": build_subscription_attempt_gateway_policy(
            policy_id=f"{provider.value}-subscription-attempt-policy-v1",
            gateway_bundle=bundle,
            model_max_provider_requests_per_attempt=100,
            model_max_concurrent_provider_requests=4,
            model_max_provider_requests_per_window=20,
            model_rate_window_seconds=60,
            oauth_max_provider_requests_per_attempt=20,
            oauth_max_concurrent_provider_requests=2,
            oauth_max_provider_requests_per_window=10,
            oauth_rate_window_seconds=60,
        ),
        "oauth_bootstrap_gateway_policy": OAuthBootstrapGatewayPolicy(
            policy_id=f"{provider.value}-oauth-bootstrap-policy-v1",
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
        ),
        "model_gateway_contract": RuntimeContractPin("openai-model-gateway-v1", "1" * 64),
        "oauth_gateway_contract": RuntimeContractPin("openai-oauth-gateway-v1", "2" * 64),
        "credential_materialization_profile": (
            RuntimeContractPin("official-oauth-tmpfs-v1", "3" * 64)
            if credential_materialization_contract is None
            else RuntimeContractPin(
                credential_materialization_contract.profile_contract_id,
                credential_materialization_contract.profile_content_sha256,
            )
        ),
        "requested_scopes": (
            ("openid",)
            if credential_materialization_contract is None
            else credential_materialization_contract.requested_scopes
        ),
        "bootstrap_method": CredentialBootstrapMethod.OFFICIAL_BROWSER_CODE_ASSISTED,
        "profile_contract_id": "codex-declared-gateway-profile-v1",
    }
    return ProductionGatewayProfile(
        **values,
        profile_content_sha256=production_gateway_profile_content_sha256(**values),
    )


def test_gateway_profile_hash_binds_the_exact_attempt_gateway_policy(
    tmp_path: Path,
) -> None:
    profile = _gateway_profile(tmp_path)
    changed_rate = replace(
        profile.attempt_gateway_policy.model.rate,
        max_provider_requests=19,
    )
    changed_model = replace(profile.attempt_gateway_policy.model, rate=changed_rate)
    changed_policy = replace(profile.attempt_gateway_policy, model=changed_model)

    with pytest.raises(ValueError, match="profile content hash"):
        replace(profile, attempt_gateway_policy=changed_policy)


def test_gateway_profile_hash_binds_the_distinct_oauth_bootstrap_policy(
    tmp_path: Path,
) -> None:
    profile = _gateway_profile(tmp_path)
    changed_rate = replace(
        profile.oauth_bootstrap_gateway_policy.rate,
        max_provider_requests=9,
    )
    changed_policy = replace(
        profile.oauth_bootstrap_gateway_policy,
        rate=changed_rate,
    )

    with pytest.raises(ValueError, match="profile content hash"):
        replace(profile, oauth_bootstrap_gateway_policy=changed_policy)


@pytest.mark.parametrize(
    "field",
    ("work_timeout_seconds", "close_timeout_seconds"),
)
def test_gateway_profile_hash_binds_each_independent_oauth_bootstrap_clock(
    tmp_path: Path,
    field: str,
) -> None:
    profile = _gateway_profile(tmp_path)

    changed_policy = replace(
        profile.oauth_bootstrap_gateway_policy,
        **{field: getattr(profile.oauth_bootstrap_gateway_policy, field) + 1},
    )

    with pytest.raises(ValueError, match="profile content hash"):
        replace(profile, oauth_bootstrap_gateway_policy=changed_policy)


class _ReadyMaterializer:
    def require_ready(self, request) -> None:
        self.readiness = request

    def materialize(self, *, plan, bootstrap) -> CredentialMaterializationResult:
        return CredentialMaterializationResult.registered(
            plan=plan,
            bootstrap_evidence=bootstrap.execute(
                arguments=("official-bootstrap",),
            ),
        )


class _SafeBootstrapExecutor:
    def __init__(self, profile: ProductionGatewayProfile) -> None:
        self.profile = profile

    def execute(self, *, target, arguments, timeout_seconds, secret_registrar):
        assert arguments == ("official-bootstrap",)
        assert timeout_seconds == float(
            self.profile.oauth_bootstrap_gateway_policy.work_timeout_seconds
        )
        plan = build_provider_credential_plan(
            identity=target.gateway_identity,
            target=target,
            profile_contract_id=self.profile.credential_materialization_profile.contract_id,
            profile_content_sha256=(self.profile.credential_materialization_profile.content_sha256),
            requested_scopes=self.profile.requested_scopes,
            bootstrap_method=self.profile.bootstrap_method,
        )
        receipt = secret_registrar.register(
            owner=DestroyableCredentialSecretOwner((bytearray(b"opaque-test-token"),)),
            generation=CredentialSecretGeneration.INITIAL_BOOTSTRAP,
            generation_id="bootstrap-task-1",
        )
        return CredentialBootstrapEvidence.registered(
            plan=plan,
            secret_registration=receipt,
            credential_materialized_in_isolated_store=True,
            ambient_provider_credential_source_read=False,
            project_credential_source_read=True,
            host_credential_source_mounted=False,
            project_credential_source_persisted=True,
            raw_credential_values_persisted_in_run_artifacts=False,
            raw_process_output_persisted=False,
            bounded_secret_buffers_cleared=True,
        )


class _SafeRotationRegistrar:
    def __init__(self) -> None:
        self.records: list[CredentialRotationRegistrationRecord] = []

    def register_current_generation(
        self,
        *,
        plan,
        secret_registrar,
        generation_id,
        observation_point,
        timeout_seconds,
    ) -> CredentialRotationRegistrationRecord:
        assert observation_point == CredentialRotationObservationPoint(
            agent_processes_stopped=True,
            agent_phase_seal_started=False,
        )
        assert timeout_seconds > 0
        registration = secret_registrar.register(
            owner=DestroyableCredentialSecretOwner((bytearray(b"opaque-rotated-test-token"),)),
            generation=CredentialSecretGeneration.OAUTH_ROTATION,
            generation_id=generation_id,
        )
        assert registration.registration_context_sha256 == (
            credential_registration_context_sha256(plan)
        )
        record = CredentialRotationRegistrationRecord(
            coding_task_id=plan.coding_task_id,
            gateway_identity_id=plan.gateway_identity.identity_id,
            secret_registration=registration,
            after_agent_process_stop=True,
            before_agent_phase_seal=True,
            raw_process_output_persisted=False,
            bounded_secret_buffers_cleared=True,
        )
        self.records.append(record)
        return record


def _production_tool() -> ContainerToolArtifact:
    return ContainerToolArtifact(
        executable="aiwiki-toolkit",
        container_path=PRODUCTION_AI_WIKI_ARTIFACT_PATH,
        content_sha256="7478ed7e49a5699e49488c395c638938a3a52a2014e086f693060e2c41627b47",
        version="0.1.40",
        source_revision="b6607b01140b095481a0aeaf733ae8553fea94e9",
    )


def _exact_descriptor(image: TrustedContainerImageAdmission):
    artifact = image.verified_tool_artifacts[0]
    return build_authoritative_tool_descriptor(
        contribution_id="ai-wiki-local-tools",
        public_executable="aiwiki-toolkit",
        artifact_evidence_id=artifact.evidence_id,
        artifact_version=artifact.version,
        artifact_source_revision=artifact.source_revision,
        artifact_path=artifact.container_path,
        artifact_content_sha256=artifact.content_sha256,
        allowed_subcommands=(("record-reuse",), ("record-reuse-check",)),
    )


class _DockerLifecycleRunner:
    def __init__(self, *, fail_agent_create: bool = False) -> None:
        self.calls: list[tuple[str, ...]] = []
        self.fail_agent_create = fail_agent_create

    def __call__(
        self,
        arguments: tuple[str, ...],
        timeout: float | None,
    ) -> subprocess.CompletedProcess[str]:
        del timeout
        self.calls.append(arguments)
        if arguments[1:3] == ("volume", "create"):
            return subprocess.CompletedProcess(arguments, 0, arguments[-1] + "\n", "")
        if arguments[1] == "create":
            if self.fail_agent_create and "agent-memory-lab.resource-role=agent" in arguments:
                return subprocess.CompletedProcess(arguments, 1, "", "agent create failed")
            return subprocess.CompletedProcess(arguments, 0, "created\n", "")
        if arguments[1] == "start":
            return subprocess.CompletedProcess(arguments, 0, "started\n", "")
        if arguments[1] == "exec":
            return subprocess.CompletedProcess(arguments, 0, "", "")
        if arguments[1] in {"pause", "unpause"}:
            return subprocess.CompletedProcess(arguments, 0, "", "")
        if arguments[1:3] == ("rm", "-f"):
            return subprocess.CompletedProcess(arguments, 0, arguments[-1] + "\n", "")
        if arguments[1:4] == ("volume", "rm", "--force"):
            return subprocess.CompletedProcess(arguments, 0, arguments[-1] + "\n", "")
        if arguments[1:3] == ("volume", "inspect"):
            return subprocess.CompletedProcess(arguments, 1, "", "no such volume")
        raise AssertionError(arguments)


def _hook_handler_binding(tmp_path: Path) -> HarnessHookHandlerBinding:
    handler = tmp_path / "handler.py"
    handler.write_bytes(b"#!/usr/bin/python3\nprint('{}')\n")
    handler.chmod(0o555)
    metadata = handler.stat()
    policy = HookDispatchPolicy(
        provider_id="codex",
        native_hook_contract_version="codex-notify-v1",
        effect_policy=HookEffectPolicy.CONTEXT_ONLY_READ_ONLY,
        identity_source=HookEventIdentitySource.HARNESS_DISPATCH_ID,
        deduplication_policy=(
            HookDispatchDeduplicationPolicy.SAME_DISPATCH_ID_TRANSPORT_RETRY_ONLY
        ),
        cadence_effect_evidence=HookCadenceEffectEvidence(
            evidence_id="codex-hook-cadence",
            provider_id="codex",
            native_hook_contract_version="codex-notify-v1",
            content_sha256="9" * 64,
        ),
    )
    resolved = ResolvedAgentHook(
        hook_id="context",
        native_event="notify",
        native_matcher=None,
        handler_path=PurePosixPath(".codex/hooks/context.py"),
        handler_content_sha256=hashlib.sha256(handler.read_bytes()).hexdigest(),
        handler_execution_policy=HookHandlerExecutionPolicy.LOCAL_ONLY,
        timeout_seconds=5,
        dispatch_policy=policy,
        relay_command=(
            "/opt/agent-memory-lab/bin/hook-dispatch-relay",
            "--provider-id",
            "codex",
            "--contribution-id",
            "self-improvement-loop-hooks",
            "--hook-id",
            "context",
        ),
    )
    return HarnessHookHandlerBinding(
        descriptor=AuthoritativeHookDescriptor(
            contribution_id="self-improvement-loop-hooks",
            provider_id="codex",
            resolved_hook=resolved,
        ),
        host_source=handler,
        source_file_seal=HarnessSourceFileSeal(
            device=metadata.st_dev,
            inode=metadata.st_ino,
            mode=0o555,
            content_sha256=resolved.handler_content_sha256,
        ),
    )


def _codex_declared_gateway_construction_spec(
    tmp_path: Path,
) -> ExecutionEnvironmentConstructionSpec:
    credential_contract = build_production_official_oauth_materialization_contract(
        AgentProvider.CODEX
    )
    profile = _gateway_profile(
        tmp_path,
        provider=AgentProvider.CODEX,
        credential_materialization_contract=credential_contract,
    )
    declaration = ExecutionEnvironmentRuntimeDeclaration(
        implementation_id=PRODUCTION_DOCKER_IMPLEMENTATION_ID,
        implementation_version=PRODUCTION_DOCKER_IMPLEMENTATION_VERSION,
        configuration_sha256="1" * 64,
        agent_network_mode=ExecutionNetworkMode.DECLARED_PROVIDER_GATEWAYS_ONLY,
        evaluator_network_mode=ExecutionNetworkMode.NONE,
        model_gateway_contracts=(profile.model_gateway_contract,),
        oauth_gateway_contracts=(profile.oauth_gateway_contract,),
        credential_materialization_profiles=(profile.credential_materialization_profile,),
        mount_profile=RuntimeContractPin("production-mounts-v1", "3" * 64),
        hook_relay_profile=RuntimeContractPin(
            HARNESS_HOOK_RELAY_IMPLEMENTATION_ID,
            HARNESS_HOOK_RELAY_PROFILE_CONTENT_SHA256,
        ),
        tool_mediator_profile=RuntimeContractPin(
            "tool-mediator-not-exercised",
            "5" * 64,
        ),
        cleanup_profile=RuntimeContractPin("bounded-docker-cleanup-v1", "6" * 64),
        gateway_profile_contracts=(
            RuntimeContractPin(
                profile.profile_contract_id,
                profile.profile_content_sha256,
            ),
        ),
        attempt_gateway_policy_contracts=(
            RuntimeContractPin(
                profile.attempt_gateway_policy.policy_id,
                profile.attempt_gateway_policy.canonical_sha256,
            ),
        ),
        oauth_bootstrap_gateway_policy_contracts=(
            RuntimeContractPin(
                profile.oauth_bootstrap_gateway_policy.policy_id,
                profile.oauth_bootstrap_gateway_policy.canonical_sha256,
            ),
        ),
    )
    return ExecutionEnvironmentConstructionSpec(
        declaration=declaration,
        agent_images=(
            ExecutionAgentImageBinding(
                "codex",
                _trusted_image(
                    tmp_path,
                    label="codex-runtime-agent",
                    content_character="a",
                ),
            ),
        ),
        evaluator=ExecutionEvaluatorBinding(
            evaluator_id="pytest",
            configuration_sha256="e" * 64,
            image=_trusted_image(
                tmp_path,
                label="codex-runtime-evaluator",
                content_character="d",
            ),
            evaluator=PytestEvaluator(),
        ),
        gateway_profiles=(profile,),
        credential_materialization_contracts=(credential_contract,),
    )


def test_formal_runtime_rejects_an_unverified_codex_seccomp_profile(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    construction_spec = _codex_declared_gateway_construction_spec(tmp_path)

    def reject_profile() -> str:
        raise CodexWorkspaceWriteSeccompError("profile verification failed")

    monkeypatch.setattr(
        production_docker,
        "codex_workspace_write_seccomp_security_opt",
        reject_profile,
    )

    with pytest.raises(
        CodexWorkspaceWriteSeccompError,
        match="profile verification failed",
    ):
        ProductionDockerExecutionEnvironmentRuntime(construction_spec=construction_spec)


def test_formal_runtime_selects_the_exact_admitted_images_and_registers_run_cleanup(
    tmp_path: Path,
) -> None:
    selected_agent = _trusted_image(
        tmp_path,
        label="selected-agent",
        content_character="a",
    )
    other_agent = _trusted_image(
        tmp_path,
        label="other-agent",
        content_character="b",
    )
    evaluator_image = _trusted_image(
        tmp_path,
        label="evaluator",
        content_character="d",
    )
    evaluator = PytestEvaluator()
    runtime = ProductionDockerExecutionEnvironmentRuntime(
        construction_spec=ExecutionEnvironmentConstructionSpec(
            declaration=_declaration(),
            agent_images=(
                ExecutionAgentImageBinding("claude-code", other_agent),
                ExecutionAgentImageBinding("codex", selected_agent),
            ),
            evaluator=ExecutionEvaluatorBinding(
                evaluator_id="pytest",
                configuration_sha256="e" * 64,
                image=evaluator_image,
                evaluator=evaluator,
            ),
        )
    )
    cleanup_commands = []

    environment = runtime.create(
        FormalRunEnvironmentRequest(
            scheduled_run=ScheduledBenchmarkRun(
                run_id="run-1",
                block_id="block-1",
                coding_agent_id="codex",
                scenario_id="scenario-1",
                repetition=1,
                variant_id="none",
                planned_ordinal=1,
            ),
            scenario=object(),  # type: ignore[arg-type]
            agent_image=selected_agent,
            evaluator_image=evaluator_image,
            run_root=tmp_path / "run",
            register_run_record_secret_values=lambda _: None,
            register_environment_cleanup=cleanup_commands.append,
        )
    )

    assert runtime.declaration == runtime.construction_spec.declaration
    assert len(cleanup_commands) == 1
    assert cleanup_commands[0].cleanup_id == "production-docker-run-resources"
    assert environment.agent_image_content_id == selected_agent.image_content_id
    assert environment.evaluator_image_content_id == evaluator_image.image_content_id


def test_formal_runtime_selects_only_the_scenario_evaluator_catalog_routes(
    tmp_path: Path,
) -> None:
    selected_agent = _trusted_image(
        tmp_path,
        label="catalog-agent",
        content_character="a",
    )
    selected_evaluator = _trusted_image(
        tmp_path,
        label="catalog-evaluator-selected",
        content_character="d",
    )
    other_evaluator = _trusted_image(
        tmp_path,
        label="catalog-evaluator-other",
        content_character="e",
    )
    catalog = FormalEvaluatorCatalog(
        catalog_id="long-v1-evaluators",
        content_sha256="1" * 64,
        evaluator_id="swebench",
        configuration_sha256="2" * 64,
        routes=(
            FormalEvaluatorCatalogRoute(
                binding_id="selected",
                scenario_id="scenario-1",
                repository_revisions=("3" * 40,),
                image=selected_evaluator,
                resources=EvaluatorResourceProfile(
                    memory="4g",
                    tmpfs_size="1g",
                    pids_limit=512,
                ),
            ),
            FormalEvaluatorCatalogRoute(
                binding_id="other",
                scenario_id="scenario-2",
                repository_revisions=("4" * 40,),
                image=other_evaluator,
                resources=EvaluatorResourceProfile(),
            ),
        ),
    )
    runtime = ProductionDockerExecutionEnvironmentRuntime(
        construction_spec=ExecutionEnvironmentConstructionSpec(
            declaration=_declaration(),
            agent_images=(ExecutionAgentImageBinding("codex", selected_agent),),
            evaluator=ExecutionEvaluatorCatalogBinding(
                catalog=catalog,
                evaluator=SWEBenchEvaluator(),
            ),
        )
    )
    cleanup_commands = []
    scenario = type("Scenario", (), {"scenario_id": "scenario-1"})()

    environment = runtime.create(
        FormalRunEnvironmentRequest(
            scheduled_run=ScheduledBenchmarkRun(
                run_id="run-catalog",
                block_id="block-catalog",
                coding_agent_id="codex",
                scenario_id="scenario-1",
                repetition=1,
                variant_id="none",
                planned_ordinal=1,
            ),
            scenario=scenario,  # type: ignore[arg-type]
            agent_image=selected_agent,
            evaluator_image=None,
            evaluator_catalog=catalog,
            run_root=tmp_path / "run-catalog",
            register_run_record_secret_values=lambda _: None,
            register_environment_cleanup=cleanup_commands.append,
        )
    )

    assert environment.evaluator_image_content_ids == (selected_evaluator.image_content_id,)
    assert len(cleanup_commands) == 1


def test_descriptor_drift_is_rejected_before_any_docker_resource_is_created(
    tmp_path: Path,
) -> None:
    artifact = ContainerToolArtifact(
        executable="aiwiki-toolkit",
        container_path=PRODUCTION_AI_WIKI_ARTIFACT_PATH,
        content_sha256="7" * 64,
        version="0.1.40",
        source_revision="b6607b01140b095481a0aeaf733ae8553fea94e9",
    )
    agent_image = _trusted_image(
        tmp_path,
        label="agent-with-tool",
        content_character="a",
        tool=artifact,
    )
    admitted_artifact = agent_image.verified_tool_artifacts[0]
    drifted_descriptor = build_authoritative_tool_descriptor(
        contribution_id="ai-wiki-local-tools",
        public_executable="aiwiki-toolkit",
        artifact_evidence_id=admitted_artifact.evidence_id,
        artifact_version=admitted_artifact.version,
        artifact_source_revision=admitted_artifact.source_revision,
        artifact_path=admitted_artifact.container_path,
        artifact_content_sha256=admitted_artifact.content_sha256,
        allowed_subcommands=(("route",),),
    )
    docker_calls: list[tuple[str, ...]] = []

    def must_not_run(
        arguments: tuple[str, ...],
        timeout: float | None,
    ) -> subprocess.CompletedProcess[str]:
        del timeout
        docker_calls.append(arguments)
        return subprocess.CompletedProcess(arguments, 0, "unexpected", "")

    candidate = tmp_path / "candidate"
    candidate.mkdir()
    environment = ProductionDockerExecutionEnvironment(
        run_id="run-drift",
        agent_image=agent_image,
        evaluator_image=_trusted_image(
            tmp_path,
            label="drift-evaluator",
            content_character="d",
        ),
        evaluator=PytestEvaluator(),
        command_runner=must_not_run,
    )

    with pytest.raises(CodingTaskEnvironmentOpenError) as raised:
        environment.open_coding_task_environment(
            OpenCodingTaskEnvironmentRequest(
                candidate_source=candidate,
                task_position=1,
                policy_resolution_id="policy-1",
                policies=_resolved_policies(),
                authoritative_tool_descriptors=(drifted_descriptor,),
            )
        )

    assert raised.value.resource_disposition is EnvironmentResourceDisposition.NOT_CREATED
    assert docker_calls == []


def test_declared_gateway_missing_materializer_evidence_fails_before_docker(
    tmp_path: Path,
) -> None:
    calls: list[tuple[str, ...]] = []
    profile = _gateway_profile(tmp_path)
    secret_filter = RejectingExactValueRunRecordSecretFilter()
    candidate = tmp_path / "candidate-gateway-gate"
    candidate.mkdir()

    execution = ProductionDockerExecutionEnvironment(
        run_id="run-gateway-gate",
        agent_image=_trusted_image(
            tmp_path,
            label="gateway-gate-agent",
            content_character="a",
        ),
        evaluator_image=_trusted_image(
            tmp_path,
            label="gateway-gate-evaluator",
            content_character="d",
        ),
        evaluator=PytestEvaluator(),
        gateway_profile=profile,
        register_secret_values=lambda _: None,
        register_owned_secret_values=secret_filter.register_owned_secret_values,
        secret_registry=secret_filter.credential_secret_registry_capability(),
        command_runner=lambda arguments, _timeout: (
            calls.append(arguments) or subprocess.CompletedProcess(arguments, 0, "unexpected", "")
        ),
    )

    with pytest.raises(CodingTaskEnvironmentOpenError) as raised:
        execution.open_coding_task_environment(
            OpenCodingTaskEnvironmentRequest(
                candidate_source=candidate,
                task_position=1,
                policy_resolution_id="policy-1",
                policies=_resolved_policies(),
                coding_task_id="task-1",
            )
        )

    assert raised.value.resource_disposition is EnvironmentResourceDisposition.NOT_CREATED
    assert calls == []


def test_declared_gateway_partial_open_cleanup_unproven_is_not_marked_destroyed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    profile = _gateway_profile(tmp_path)
    secret_filter = RejectingExactValueRunRecordSecretFilter()
    candidate = tmp_path / "candidate-gateway-partial-open"
    candidate.mkdir()

    def fail_open(**_arguments: object):
        evidence = GatewayDeploymentCleanupEvidence(
            cleanup_started_monotonic=100.0,
            cleanup_deadline_monotonic=102.0,
            cleanup_ended_monotonic=101.0,
            known_resources=("unproven-agent-network",),
            unproven_resources=("unproven-agent-network",),
        )
        raise GatewayDeploymentCleanupUnproven(
            ("unproven-agent-network",),
            cleanup_evidence=evidence,
        )

    monkeypatch.setattr(
        "agent_memory_lab.implementations.execution.production_docker."
        "ProductionDeclaredGatewayRuntime.open_deployment",
        fail_open,
    )
    execution = ProductionDockerExecutionEnvironment(
        run_id="run-gateway-partial-open",
        agent_image=_trusted_image(
            tmp_path,
            label="gateway-partial-open-agent",
            content_character="a",
        ),
        evaluator_image=_trusted_image(
            tmp_path,
            label="gateway-partial-open-evaluator",
            content_character="d",
        ),
        evaluator=PytestEvaluator(),
        gateway_profile=profile,
        credential_materializer=_ReadyMaterializer(),
        secret_registry=secret_filter.credential_secret_registry_capability(),
        command_runner=lambda *_arguments: pytest.fail("Docker must not run"),
    )

    with pytest.raises(CodingTaskEnvironmentOpenError) as raised:
        execution.open_coding_task_environment(
            OpenCodingTaskEnvironmentRequest(
                candidate_source=candidate,
                task_position=1,
                policy_resolution_id="policy-1",
                policies=_resolved_policies(),
                coding_task_id="task-1",
            )
        )

    assert raised.value.resource_disposition is EnvironmentResourceDisposition.DESTRUCTION_UNPROVEN
    assert raised.value.close_result is not None
    assert raised.value.close_result.close_evidence.environment_closed is False
    assert raised.value.close_result.close_evidence.credential_state_destroyed is True
    assert raised.value.close_result.close_evidence.evidence_integrity is False
    assert raised.value.close_result.phase_evidence.started_monotonic == 100.0
    assert raised.value.close_result.phase_evidence.deadline_monotonic == 102.0
    assert raised.value.close_result.phase_evidence.ended_monotonic == 101.0
    assert (
        raised.value.close_result.phase_evidence.termination_reason
        is LifecycleTerminationReason.ERROR
    )


def test_declared_gateway_partial_open_proven_cleanup_retains_the_bounded_interval(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    profile = _gateway_profile(tmp_path)
    secret_filter = RejectingExactValueRunRecordSecretFilter()
    candidate = tmp_path / "candidate-gateway-proven-partial-open"
    candidate.mkdir()

    def fail_open(**_arguments: object):
        raise GatewayDeploymentOpenError(
            "declared-gateway deployment did not open atomically",
            cleanup_evidence=GatewayDeploymentCleanupEvidence(
                cleanup_started_monotonic=200.0,
                cleanup_deadline_monotonic=202.0,
                cleanup_ended_monotonic=201.0,
                known_resources=("gateway-container", "agent-network"),
                unproven_resources=(),
            ),
        )

    monkeypatch.setattr(
        "agent_memory_lab.implementations.execution.production_docker."
        "ProductionDeclaredGatewayRuntime.open_deployment",
        fail_open,
    )
    execution = ProductionDockerExecutionEnvironment(
        run_id="run-gateway-proven-partial-open",
        agent_image=_trusted_image(
            tmp_path,
            label="gateway-proven-partial-open-agent",
            content_character="a",
        ),
        evaluator_image=_trusted_image(
            tmp_path,
            label="gateway-proven-partial-open-evaluator",
            content_character="d",
        ),
        evaluator=PytestEvaluator(),
        gateway_profile=profile,
        credential_materializer=_ReadyMaterializer(),
        secret_registry=secret_filter.credential_secret_registry_capability(),
        command_runner=lambda *_arguments: pytest.fail("Docker must not run"),
    )

    with pytest.raises(CodingTaskEnvironmentOpenError) as raised:
        execution.open_coding_task_environment(
            OpenCodingTaskEnvironmentRequest(
                candidate_source=candidate,
                task_position=1,
                policy_resolution_id="policy-1",
                policies=_resolved_policies(),
                coding_task_id="task-1",
            )
        )

    assert raised.value.resource_disposition is EnvironmentResourceDisposition.DESTROYED
    assert raised.value.close_result is not None
    assert raised.value.close_result.close_evidence.environment_closed is True
    assert raised.value.close_result.close_evidence.credential_state_destroyed is True
    assert raised.value.close_result.close_evidence.evidence_integrity is True
    assert raised.value.close_result.phase_evidence.started_monotonic == 200.0
    assert raised.value.close_result.phase_evidence.deadline_monotonic == 202.0
    assert raised.value.close_result.phase_evidence.ended_monotonic == 201.0
    assert (
        raised.value.close_result.phase_evidence.termination_reason
        is LifecycleTerminationReason.COMPLETED
    )


@pytest.mark.parametrize("provider", (AgentProvider.CODEX, AgentProvider.CLAUDE_CODE))
@pytest.mark.parametrize("pause_requested", (False, True))
def test_declared_gateway_agent_uses_only_internal_network_and_rootless_tmpfs(
    tmp_path: Path,
    provider: AgentProvider,
    pause_requested: bool,
) -> None:
    from tests.unit.test_production_gateway_runtime import FakeGatewayControlRunner

    class Runner(FakeGatewayControlRunner):
        def __init__(self) -> None:
            super().__init__()
            self.labels: dict[str, dict[str, str]] = {}
            self.codex_seccomp_path_during_create: Path | None = None

        @staticmethod
        def _labels(arguments: tuple[str, ...]) -> dict[str, str]:
            return {
                value.split("=", 1)[0]: value.split("=", 1)[1]
                for index, value in enumerate(arguments)
                if index and arguments[index - 1] == "--label" and "=" in value
            }

        def _response(
            self,
            command: str,
            request: dict[str, object],
        ) -> dict[str, object]:
            common = {
                "schema_version": "agent-memory-lab.declared-gateway-control/v1",
                "command": command,
            }
            binding = request.get("binding")
            if command == "bootstrap_open":
                return {
                    **common,
                    "binding": binding,
                    "oauth_bootstrap_policy_sha256": request["oauth_bootstrap_policy_sha256"],
                    "state": "bootstrap",
                    "oauth_surface_available": True,
                    "model_surface_available": False,
                    "raw_authorization_material_persisted": False,
                }
            if command == "bootstrap_begin_revoke":
                return {
                    **common,
                    "binding": binding,
                    "state": "bootstrap_revoking",
                    "oauth_new_requests_rejected": True,
                    "model_surface_available": False,
                    "oauth_active_request_count_at_revoke": 0,
                    "oauth_cancellation_initiated_request_count": 0,
                }
            if command == "bootstrap_cancel_inflight":
                return {
                    **common,
                    "binding": binding,
                    "oauth_cancelled_request_count": 0,
                    "cancellation_complete": True,
                }
            if command == "bootstrap_drain_streams":
                return {
                    **common,
                    "binding": binding,
                    "oauth_streams_drained": True,
                }
            if command == "bootstrap_observe_quiescence":
                return {
                    **common,
                    "binding": binding,
                    "oauth_active_request_count": 0,
                }
            if command == "bootstrap_seal":
                return {
                    **common,
                    "binding": binding,
                    "oauth_bootstrap_policy_sha256": (
                        self.attempt_policy_sha256
                        if self.attempt_policy_sha256 is not None
                        else profile.oauth_bootstrap_gateway_policy.canonical_sha256
                    ),
                    "state_transitions": [
                        "bootstrap",
                        "bootstrap_revoking",
                        "none",
                    ],
                    "oauth_received_request_count": 0,
                    "oauth_provider_request_count": 0,
                    "oauth_denied_request_count": 0,
                    "oauth_request_limit_denied_count": 0,
                    "oauth_concurrency_limit_denied_count": 0,
                    "oauth_rate_limit_denied_count": 0,
                    "maximum_observed_concurrent_oauth_provider_requests": 0,
                    "maximum_observed_oauth_provider_requests_in_rate_window": 0,
                    "request_limit_verdict": "within_declared_policy",
                    "concurrency_limit_verdict": "within_declared_policy",
                    "rate_limit_verdict": "within_declared_policy",
                    "model_provider_request_count": 0,
                    "raw_headers_or_bodies_persisted": False,
                    "raw_authorization_material_persisted": False,
                }
            response = super()._response(command, request)
            if command == "seal_usage":
                is_codex = provider is AgentProvider.CODEX
                response["model_runtime_observation"] = {
                    "schema_version": ("agent-memory-lab.gateway-model-runtime-observation/v3"),
                    "provider": provider.value,
                    "model_runtime": request["model_runtime"],
                    "inference_request_count": 1,
                    "request_envelope_observed_count": 1,
                    "response_model_observed_count": (0 if is_codex else 1),
                    "claude_stream_error_response_count": 0,
                    "resolution_source": (
                        "request_model_identity" if is_codex else "response_envelope"
                    ),
                    "requested_model_observed_at_gateway": True,
                    "resolved_model_observed_at_gateway": True,
                    "inference_parameter_capture_complete": True,
                    "raw_request_bodies_persisted": False,
                    "local_catalog_fallback_request_count": 0,
                    "local_catalog_fallback_request_counts_before_inference_request": [0],
                }
            return response

        def __call__(self, arguments, timeout):
            if (
                provider is AgentProvider.CODEX
                and arguments[1] == "create"
                and "agent-memory-lab.resource-role=agent" in arguments
            ):
                security_options = tuple(
                    arguments[index + 1]
                    for index, value in enumerate(arguments[:-1])
                    if value == "--security-opt"
                )
                staged = next(
                    Path(value.removeprefix("seccomp="))
                    for value in security_options
                    if value.startswith("seccomp=")
                )
                assert staged.is_file()
                self.codex_seccomp_path_during_create = staged
            if arguments[1] == "exec" and not arguments[-1].startswith("{"):
                self.calls.append((arguments, timeout))
                output = "0\n" if "Path('/proc')" in arguments[-1] else ""
                return subprocess.CompletedProcess(arguments, 0, output, "")
            if arguments[1] in {"pause", "unpause"}:
                self.calls.append((arguments, timeout))
                return subprocess.CompletedProcess(arguments, 0, "", "")
            if arguments[1:3] == ("network", "create"):
                identity = "1" * 64 if "--internal" in arguments else "2" * 64
                self.labels[identity] = self._labels(arguments)
            elif arguments[1] == "create" and (
                "agent-memory-lab.resource-role=declared-gateway" in arguments
            ):
                self.labels["a" * 64] = self._labels(arguments)
            if (
                arguments[1:4] == ("inspect", "--format", "{{json .Config.Labels}}")
                and arguments[-1] not in self.removed_resources
            ):
                self.calls.append((arguments, timeout))
                return subprocess.CompletedProcess(
                    arguments, 0, json.dumps(self.labels[arguments[-1]]), ""
                )
            if (
                arguments[1:4] == ("network", "inspect", "--format")
                and arguments[-1] not in self.removed_resources
            ):
                self.calls.append((arguments, timeout))
                return subprocess.CompletedProcess(
                    arguments, 0, json.dumps(self.labels[arguments[-1]]), ""
                )
            return super().__call__(arguments, timeout)

    profile = _gateway_profile(tmp_path, provider=provider)
    runner = Runner()
    agent_process_calls: list[tuple[str, ...]] = []

    def run_agent_process(
        arguments: tuple[str, ...],
        timeout: float,
        output_limit_bytes: int,
        termination_timeout_seconds: float,
    ) -> BoundedSubprocessResult:
        assert timeout > 0
        assert termination_timeout_seconds > 0
        agent_process_calls.append(arguments)
        empty_sha256 = hashlib.sha256(b"").hexdigest()
        return BoundedSubprocessResult(
            0,
            "",
            "",
            AgentProcessOutputEvidence(
                output_limit_bytes=output_limit_bytes,
                stdout=AgentProcessStreamCaptureEvidence(
                    0,
                    0,
                    empty_sha256,
                    False,
                ),
                stderr=AgentProcessStreamCaptureEvidence(
                    0,
                    0,
                    empty_sha256,
                    False,
                ),
                output_limit_exceeded=False,
                termination_requested=False,
                process_reaped=True,
                streams_drained=True,
                process_group_quiescent=True,
            ),
        )

    secret_filter = RejectingExactValueRunRecordSecretFilter()
    rotation_registrar = _SafeRotationRegistrar()
    candidate = tmp_path / "candidate-declared-gateway"
    candidate.mkdir()
    execution = ProductionDockerExecutionEnvironment(
        run_id="run-declared-gateway",
        agent_image=_trusted_image(
            tmp_path,
            label="declared-agent",
            content_character="a",
        ),
        evaluator_image=_trusted_image(
            tmp_path,
            label="declared-evaluator",
            content_character="d",
        ),
        evaluator=PytestEvaluator(),
        command_runner=runner,
        agent_process_runner=run_agent_process,
        monotonic_clock=lambda: 0.0,
        gateway_profile=profile,
        credential_materializer=_ReadyMaterializer(),
        credential_bootstrap_executor=_SafeBootstrapExecutor(profile),
        credential_rotation_registrar=rotation_registrar,
        register_secret_values=lambda _: None,
        register_owned_secret_values=secret_filter.register_owned_secret_values,
        secret_registry=secret_filter.credential_secret_registry_capability(),
    )

    task = execution.open_coding_task_environment(
        OpenCodingTaskEnvironmentRequest(
            candidate_source=candidate,
            task_position=1,
            policy_resolution_id="policy-1",
            policies=_resolved_policies(),
            coding_task_id="task-1",
        )
    )

    agent_create = next(
        call
        for call, _ in runner.calls
        if call[1] == "create" and "agent-memory-lab.resource-role=agent" in call
    )
    assert agent_create[agent_create.index("--network") + 1] == "1" * 64
    assert "/credential-store:rw,nosuid,nodev,noexec,uid=0,gid=0,mode=0711,size=16m" in agent_create
    assert agent_create[agent_create.index("--cap-drop") + 1] == "ALL"
    assert tuple(
        agent_create[index + 1]
        for index, value in enumerate(agent_create[:-1])
        if value == "--cap-add"
    ) == ("CHOWN", "DAC_READ_SEARCH", "KILL", "SETGID", "SETUID")
    assert "--privileged" not in agent_create
    assert agent_create[agent_create.index("--user") + 1] == "10001:10001"
    security_opts = tuple(
        agent_create[index + 1]
        for index, value in enumerate(agent_create[:-1])
        if value == "--security-opt"
    )
    if provider is AgentProvider.CLAUDE_CODE:
        assert security_opts == ("no-new-privileges",)
        assert "CLAUDE_CONFIG_DIR=/credential-store/.claude" in agent_create
        assert "CLAUDE_SECURESTORAGE_CONFIG_DIR=/credential-store/.claude" in agent_create
        assert "CODEX_HOME=/credential-store/.codex" not in agent_create
    else:
        assert runner.codex_seccomp_path_during_create is not None
        assert security_opts == (
            f"seccomp={runner.codex_seccomp_path_during_create}",
            "no-new-privileges",
        )
        assert not runner.codex_seccomp_path_during_create.exists()
        assert "seccomp=unconfined" not in security_opts
        assert "ANTHROPIC_BASE_URL=http://model:8080" not in agent_create
        assert "CODEX_HOME=/credential-store/.codex" in agent_create
    policies = _resolved_policies()
    pause_signal = multiprocessing.get_context("fork").Event()
    phase_request = PausableOpenAgentPhaseRequest(
        attempt_id="attempt-1",
        attempt_policy=policies.attempt_policy,
        phase_deadline_policy=policies.phase_deadline_policy,
        pause_signal=pause_signal,
    )
    if pause_requested:
        pause_signal.set()
        with pytest.raises(AgentPhasePauseRequested) as raised:
            with task.agent_phase(phase_request):
                pytest.fail("an already-requested pause must close before yielding")
        phase_evidence = raised.value.evidence
    else:
        with task.agent_phase(phase_request) as lease:
            if provider is AgentProvider.CODEX:
                with pytest.raises(
                    production_docker.DockerExecutionError,
                    match="declared gateway profile",
                ):
                    lease.execute_agent_process(
                        AgentProcessRequest(
                            arguments=(
                                "/usr/local/bin/codex",
                                "--config",
                                'model_provider="other"',
                                "exec",
                                "--model",
                                "gpt-5.6-sol",
                                "--",
                                "prompt",
                            ),
                        )
                    )
                lease.execute_agent_process(
                    AgentProcessRequest(
                        arguments=(
                            "/usr/local/bin/codex",
                            "--ask-for-approval",
                            "never",
                            "--sandbox",
                            "workspace-write",
                            "exec",
                            "--json",
                            "--ignore-user-config",
                            "--skip-git-repo-check",
                            "--model",
                            "gpt-5.6-sol",
                            "--",
                            "prompt",
                        ),
                    )
                )
        phase_evidence = lease.evidence
    if provider is AgentProvider.CODEX:
        assert len(agent_process_calls) == (0 if pause_requested else 1)
    if provider is AgentProvider.CODEX and not pause_requested:
        codex_exec = agent_process_calls[0]
        codex_index = codex_exec.index("/usr/local/bin/codex")
        assert codex_exec[codex_index + 1 : codex_index + 21] == (
            "--disable",
            "plugins",
            "--disable",
            "remote_plugin",
            "--disable",
            "apps",
            "--config",
            'model_provider="aml_local"',
            "--config",
            'model_providers.aml_local.name="AML Local"',
            "--config",
            ('model_providers.aml_local.base_url="http://model:8080/backend-api/codex"'),
            "--config",
            'model_providers.aml_local.wire_api="responses"',
            "--config",
            "model_providers.aml_local.requires_openai_auth=true",
            "--config",
            "model_providers.aml_local.supports_websockets=false",
            "--config",
            'model_reasoning_effort="high"',
        )
        assert all("chatgpt_base_url" not in argument for argument in codex_exec)
    assert len(rotation_registrar.records) == 1
    rotation = phase_evidence.credential_rotation_registration
    assert rotation == rotation_registrar.records[0]
    assert rotation.coding_task_id == "task-1"
    assert rotation.secret_registration.generation_id == "attempt-1:oauth-rotation"
    assert phase_evidence.exit_reason is (
        AgentPhaseExitReason.EXCEPTION if pause_requested else AgentPhaseExitReason.NORMAL
    )
    assert task._credential_materialization is not None
    assert (
        rotation.secret_registration.registration_context_sha256
        == credential_registration_context_sha256(task._credential_materialization.plan)
    )
    assert task.close().close_evidence.environment_closed is True


def test_exact_descriptor_opens_mediator_sidecar_and_masked_agent_then_cleans_both(
    tmp_path: Path,
) -> None:
    agent_image = _trusted_image(
        tmp_path,
        label="exact-agent",
        content_character="a",
        tool=_production_tool(),
    )
    evaluator_image = _trusted_image(
        tmp_path,
        label="exact-evaluator",
        content_character="d",
    )
    runner = _DockerLifecycleRunner()
    candidate = tmp_path / "candidate-exact"
    candidate.mkdir()
    execution = ProductionDockerExecutionEnvironment(
        run_id="run-exact",
        agent_image=agent_image,
        evaluator_image=evaluator_image,
        evaluator=PytestEvaluator(),
        command_runner=runner,
        monotonic_clock=lambda: 0.0,
    )

    task_environment = execution.open_coding_task_environment(
        OpenCodingTaskEnvironmentRequest(
            candidate_source=candidate,
            task_position=1,
            policy_resolution_id="policy-1",
            policies=_resolved_policies(),
            authoritative_tool_descriptors=(_exact_descriptor(agent_image),),
        )
    )

    create_commands = [call for call in runner.calls if call[1] == "create"]
    assert len(create_commands) == 2
    mediator_create, agent_create = create_commands
    assert "agent-memory-lab.resource-role=tool-mediator" in mediator_create
    assert "--user" in mediator_create
    assert mediator_create[mediator_create.index("--user") + 1] == "0:0"
    assert "SETUID" in mediator_create
    assert "SETGID" in mediator_create
    assert agent_image.image_content_id in mediator_create
    assert "agent-memory-lab.resource-role=agent" in agent_create
    assert agent_create[agent_create.index("--user") + 1] == "10001:10001"
    assert "--cap-drop" in agent_create
    assert agent_create[agent_create.index("--cap-drop") + 1] == "ALL"
    assert (
        "type=tmpfs,destination=/opt/agent-memory-lab/raw-tools,"
        "tmpfs-mode=0700,tmpfs-size=64k" in agent_create
    )
    assert any(
        mount.endswith("destination=/run/agent-memory-lab,readonly") for mount in agent_create
    )
    assert agent_image.image_content_id in agent_create

    close_result = task_environment.close()

    assert close_result.close_evidence.environment_closed is True
    assert any(call[1:4] == ("volume", "rm", "--force") for call in runner.calls)


def test_agent_open_failure_removes_the_already_started_mediator_and_socket_volume(
    tmp_path: Path,
) -> None:
    agent_image = _trusted_image(
        tmp_path,
        label="failed-agent",
        content_character="a",
        tool=_production_tool(),
    )
    runner = _DockerLifecycleRunner(fail_agent_create=True)
    candidate = tmp_path / "candidate-failed-open"
    candidate.mkdir()
    execution = ProductionDockerExecutionEnvironment(
        run_id="run-failed-open",
        agent_image=agent_image,
        evaluator_image=_trusted_image(
            tmp_path,
            label="failed-evaluator",
            content_character="d",
        ),
        evaluator=PytestEvaluator(),
        command_runner=runner,
        monotonic_clock=lambda: 0.0,
    )

    with pytest.raises(CodingTaskEnvironmentOpenError) as raised:
        execution.open_coding_task_environment(
            OpenCodingTaskEnvironmentRequest(
                candidate_source=candidate,
                task_position=1,
                policy_resolution_id="policy-1",
                policies=_resolved_policies(),
                authoritative_tool_descriptors=(_exact_descriptor(agent_image),),
            )
        )

    assert raised.value.resource_disposition is EnvironmentResourceDisposition.DESTROYED
    assert raised.value.close_result is not None
    assert raised.value.close_result.close_evidence.environment_closed is True
    removed = [call[-1] for call in runner.calls if call[1:3] == ("rm", "-f")]
    assert any("tool-mediator" in identity for identity in removed)
    assert any(call[1:4] == ("volume", "rm", "--force") for call in runner.calls)


def test_descriptor_free_task_does_not_start_a_mediator(tmp_path: Path) -> None:
    runner = _DockerLifecycleRunner()
    candidate = tmp_path / "candidate-none"
    candidate.mkdir()
    execution = ProductionDockerExecutionEnvironment(
        run_id="run-none",
        agent_image=_trusted_image(
            tmp_path,
            label="none-agent",
            content_character="a",
        ),
        evaluator_image=_trusted_image(
            tmp_path,
            label="none-evaluator",
            content_character="d",
        ),
        evaluator=PytestEvaluator(),
        command_runner=runner,
        monotonic_clock=lambda: 0.0,
    )

    task_environment = execution.open_coding_task_environment(
        OpenCodingTaskEnvironmentRequest(
            candidate_source=candidate,
            task_position=1,
            policy_resolution_id="policy-1",
            policies=_resolved_policies(),
        )
    )

    assert not any(call[1:3] == ("volume", "create") for call in runner.calls)
    assert not any("agent-memory-lab.resource-role=tool-mediator" in call for call in runner.calls)
    task_environment.close()


def test_agent_phase_close_quiesces_the_mediator_before_sealing_revoked(
    tmp_path: Path,
) -> None:
    agent_image = _trusted_image(
        tmp_path,
        label="barrier-agent",
        content_character="a",
        tool=_production_tool(),
    )
    runner = _DockerLifecycleRunner()
    candidate = tmp_path / "candidate-barrier"
    candidate.mkdir()
    task_environment = ProductionDockerExecutionEnvironment(
        run_id="run-barrier",
        agent_image=agent_image,
        evaluator_image=_trusted_image(
            tmp_path,
            label="barrier-evaluator",
            content_character="d",
        ),
        evaluator=PytestEvaluator(),
        command_runner=runner,
        monotonic_clock=lambda: 0.0,
    ).open_coding_task_environment(
        OpenCodingTaskEnvironmentRequest(
            candidate_source=candidate,
            task_position=1,
            policy_resolution_id="policy-1",
            policies=_resolved_policies(),
            authoritative_tool_descriptors=(_exact_descriptor(agent_image),),
        )
    )
    call_boundary = len(runner.calls)
    policies = _resolved_policies()

    with task_environment.agent_phase(
        OpenAgentPhaseRequest(
            attempt_id="attempt-1",
            attempt_policy=policies.attempt_policy,
            phase_deadline_policy=policies.phase_deadline_policy,
        )
    ) as lease:
        pass

    barrier_calls = runner.calls[call_boundary:]
    mediator_stop = next(
        index
        for index, call in enumerate(barrier_calls)
        if call[1] == "exec" and "tool-mediator" in call[4]
    )
    mediator_pause = next(
        index
        for index, call in enumerate(barrier_calls)
        if call[1] == "pause" and "tool-mediator" in call[-1]
    )
    agent_pause = next(
        index
        for index, call in enumerate(barrier_calls)
        if call[1] == "pause" and "tool-mediator" not in call[-1]
    )
    assert mediator_stop < mediator_pause < agent_pause
    assert lease.evidence.grant_state is AttemptGrantState.REVOKED
    task_environment.close()


def test_exact_hook_binding_starts_a_private_hook_sidecar_and_hides_handler_from_agent(
    tmp_path: Path,
) -> None:
    runner = _DockerLifecycleRunner()
    candidate = tmp_path / "candidate-hook"
    candidate.mkdir()
    binding = _hook_handler_binding(tmp_path)
    execution = ProductionDockerExecutionEnvironment(
        run_id="run-hook",
        agent_image=_trusted_image(
            tmp_path,
            label="hook-agent",
            content_character="a",
        ),
        evaluator_image=_trusted_image(
            tmp_path,
            label="hook-evaluator",
            content_character="d",
        ),
        evaluator=PytestEvaluator(),
        command_runner=runner,
        monotonic_clock=lambda: 0.0,
    )

    task_environment = execution.open_coding_task_environment(
        OpenCodingTaskEnvironmentRequest(
            candidate_source=candidate,
            task_position=1,
            policy_resolution_id="policy-1",
            policies=_resolved_policies(),
            coding_task_id="task-1",
            authoritative_hook_handlers=(binding,),
        )
    )

    create_commands = [call for call in runner.calls if call[1] == "create"]
    assert len(create_commands) == 2
    hook_create, agent_create = create_commands
    assert "agent-memory-lab.resource-role=hook-dispatch" in hook_create
    assert "--network" in hook_create
    assert hook_create[hook_create.index("--network") + 1] == "none"
    assert hook_create[hook_create.index("--group-add") + 1] == "10001"
    assert "ALL" in hook_create
    hook_tmpfs = hook_create[hook_create.index("--tmpfs") + 1]
    assert hook_tmpfs.startswith("/run/agent-memory-lab/hook-dispatch:")
    assert "exec" in hook_tmpfs.split(":", 1)[1].split(",")
    assert any(str(binding.host_source) in token for token in hook_create)
    assert all(str(binding.host_source) not in token for token in agent_create)
    assert any(
        mount.endswith("destination=/run/agent-memory-lab,readonly") for mount in agent_create
    )
    encoded_manifest = next(
        token.removeprefix("AGENT_MEMORY_LAB_HOOK_MANIFEST_B64=")
        for token in hook_create
        if token.startswith("AGENT_MEMORY_LAB_HOOK_MANIFEST_B64=")
    )
    manifest = json.loads(base64.b64decode(encoded_manifest, validate=True))
    assert manifest["coding_task_id"] == "task-1"
    assert manifest["handlers"][0]["allowed_exit_codes"] == [0]
    assert manifest["handlers"][0]["private_handler_path"].startswith(
        "/run/agent-memory-lab/hook-dispatch/handlers/"
    )

    close_result = task_environment.close()

    assert close_result.close_evidence.environment_closed is True
    removed = [call[-1] for call in runner.calls if call[1:3] == ("rm", "-f")]
    assert any("hook-dispatch" in identity for identity in removed)


def test_hook_sidecar_is_quiesced_before_agent_phase_seals_revoked(
    tmp_path: Path,
) -> None:
    runner = _DockerLifecycleRunner()
    candidate = tmp_path / "candidate-hook-barrier"
    candidate.mkdir()
    task_environment = ProductionDockerExecutionEnvironment(
        run_id="run-hook-barrier",
        agent_image=_trusted_image(
            tmp_path,
            label="hook-barrier-agent",
            content_character="a",
        ),
        evaluator_image=_trusted_image(
            tmp_path,
            label="hook-barrier-evaluator",
            content_character="d",
        ),
        evaluator=PytestEvaluator(),
        command_runner=runner,
        monotonic_clock=lambda: 0.0,
    ).open_coding_task_environment(
        OpenCodingTaskEnvironmentRequest(
            candidate_source=candidate,
            task_position=1,
            policy_resolution_id="policy-1",
            policies=_resolved_policies(),
            coding_task_id="task-1",
            authoritative_hook_handlers=(_hook_handler_binding(tmp_path),),
        )
    )
    call_boundary = len(runner.calls)
    policies = _resolved_policies()

    with task_environment.agent_phase(
        OpenAgentPhaseRequest(
            attempt_id="attempt-hook",
            attempt_policy=policies.attempt_policy,
            phase_deadline_policy=policies.phase_deadline_policy,
        )
    ) as lease:
        pass

    barrier_calls = runner.calls[call_boundary:]
    hook_stop = next(
        index
        for index, call in enumerate(barrier_calls)
        if call[1] == "exec" and "hook-dispatch" in call[4]
    )
    hook_pause = next(
        index
        for index, call in enumerate(barrier_calls)
        if call[1] == "pause" and "hook-dispatch" in call[-1]
    )
    agent_pause = next(
        index
        for index, call in enumerate(barrier_calls)
        if call[1] == "pause" and "hook-dispatch" not in call[-1]
    )
    assert hook_stop < hook_pause < agent_pause
    assert lease.evidence.grant_state is AttemptGrantState.REVOKED
    task_environment.close()
