"""Concrete, image-pinned Docker runtime for formal execution."""

from __future__ import annotations

import hashlib
import json
import math
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar, Protocol

from agent_memory_lab.authentication import (
    AgentProvider,
    CodingTaskGatewayIdentity,
    ContainerCredentialStoreTarget,
    CredentialBootstrapEvidence,
    CredentialBootstrapMethod,
    CredentialMaterializationResult,
    CredentialMaterializer,
    CredentialMaterializerReadinessRequest,
    CredentialMaterializerUnavailable,
    CredentialSecretGeneration,
    CredentialSecretRegistrar,
    FailClosedCredentialMaterializer,
    OwnedSecretRegistryCapability,
    PrivilegedCredentialStoreBootstrap,
    build_provider_credential_plan,
    credential_registration_context_sha256,
)
from agent_memory_lab.authentication.official_oauth import (
    CredentialRotationObservationPoint,
    CredentialRotationRegistrationRecord,
)
from agent_memory_lab.authentication.project_oauth_keychain_store import (
    ProjectOAuthKeychainBackendFailed,
    ProjectOAuthKeychainLeaseBusy,
    ProjectOAuthKeychainState,
    ProjectOAuthKeychainStore,
    ProjectOAuthKeychainStoreFailed,
    ProjectOAuthRotationCommitReceipt,
)
from agent_memory_lab.cli.build_application import (
    ExecutionEnvironmentConstructionSpec,
    ExecutionEvaluatorBinding,
    ExecutionEvaluatorCatalogBinding,
)
from agent_memory_lab.execution.bounded_subprocess import run_bounded_subprocess
from agent_memory_lab.execution.codex_workspace_write_seccomp import (
    codex_workspace_write_seccomp_security_opt,
    staged_codex_workspace_write_seccomp_security_opt,
)
from agent_memory_lab.execution.container_image_admission import (
    TrustedContainerImageAdmission,
)
from agent_memory_lab.execution.environment_cleanup import EnvironmentCleanupCommand
from agent_memory_lab.execution.hook_dispatch_relay import (
    HARNESS_HOOK_RELAY_IMPLEMENTATION_ID,
    HARNESS_HOOK_RELAY_PROFILE_CONTENT_SHA256,
)
from agent_memory_lab.execution.lifecycle_deadline import LifecycleDeadlineTracker
from agent_memory_lab.execution.tool_mediator import (
    HARNESS_TOOL_MEDIATOR_IMPLEMENTATION_ID,
    HARNESS_TOOL_MEDIATOR_IMPLEMENTATION_VERSION,
)
from agent_memory_lab.experiment_orchestrator.execute_run import FormalRunEnvironmentRequest
from agent_memory_lab.experiment_orchestrator.formal_admission import (
    FormalEvaluatorCatalogRoute,
)
from agent_memory_lab.implementations.agents.codex.declared_gateway import (
    build_codex_declared_gateway_global_arguments,
    validate_codex_declared_gateway_process_arguments,
)
from agent_memory_lab.implementations.authentication.macos_project_oauth_keychain import (
    MacOSProjectOAuthKeychainBackend,
)
from agent_memory_lab.implementations.authentication.project_oauth_coding_task_credentials import (
    ProjectOAuthAttemptCredentialRotation,
    ProjectOAuthCodingTaskCredentialController,
)
from agent_memory_lab.implementations.authentication.project_oauth_materialization import (
    build_project_oauth_materialization_profile,
)
from agent_memory_lab.implementations.execution.docker import (
    PRODUCTION_AI_WIKI_ARTIFACT_PATH,
    AgentProcessRunner,
    CommandRunner,
    DockerExecutionEnvironment,
    DockerExecutionError,
    RepositoryRevisionEvaluatorBinding,
    _DockerAgentPhaseLease,
    _DockerCodingTaskEnvironment,
    _LeaseState,
)
from agent_memory_lab.implementations.execution.official_oauth import (
    OAUTH_CREDENTIAL_STORE_ROOT_CAPABILITIES,
    DockerCredentialRotationRegistrar,
    SubprocessDockerReusableOAuthTransport,
)
from agent_memory_lab.interfaces.evaluator import Evaluator
from agent_memory_lab.interfaces.execution_environment import CodingTaskEnvironmentOpenError
from agent_memory_lab.model_gateway.attempt_grant import (
    AgentPhaseCloseDeadlineExceeded,
    AgentPhaseCloseEvidence,
    AgentPhaseCloseOperationFailed,
    AgentPhaseClosePartialEvidence,
    AttemptGrantEvidence,
    GatewayModelRuntimeObservationEvidence,
    gateway_model_runtime_observation_payload,
)
from agent_memory_lab.model_gateway.bootstrap import (
    GatewayBootstrapActivatedEvidence,
    GatewayBootstrapCloseEvidence,
)
from agent_memory_lab.model_gateway.profile import ProductionGatewayProfile
from agent_memory_lab.model_gateway.runtime import (
    AbsoluteDeadlineCommandRunner,
    ActivatedGatewayAttempt,
    GatewayDeploymentCleanupEvidence,
    GatewayDeploymentCleanupUnproven,
    GatewayDeploymentCloseError,
    GatewayDeploymentOpenError,
    ProductionDeclaredGatewayRuntime,
)
from agent_memory_lab.model_gateway.topology import build_declared_gateway_bundle
from agent_memory_lab.models.agent import AgentProcessRequest
from agent_memory_lab.models.execution import (
    AgentPhaseEvidence,
    AgentPhaseExitReason,
    AgentPhaseUsageEvidence,
    AttemptGrantState,
    AuthoritativeGatewayCloseEvidence,
    OpenAgentPhaseRequest,
    OpenCodingTaskEnvironmentRequest,
)
from agent_memory_lab.models.experiment import (
    ExecutionEnvironmentRuntimeDeclaration,
    ExecutionNetworkMode,
    RuntimeContractPin,
)
from agent_memory_lab.models.hook_dispatch import (
    HOOK_DISPATCH_RELAY_ENTRYPOINT,
    HookEffectPolicy,
)
from agent_memory_lab.models.lifecycle import (
    DeadlinePolicyField,
    LifecyclePhaseEvidence,
    LifecycleTerminationReason,
)
from agent_memory_lab.models.lifecycle_execution import EnvironmentCloseResult
from agent_memory_lab.models.outcomes import IncidentActor
from agent_memory_lab.models.run_records import (
    AgentPhaseCloseFailureKind,
    AgentPhaseClosePartialRecord,
    EnvironmentCloseEvidence,
    EnvironmentResourceDisposition,
)
from agent_memory_lab.models.tool_mediator import ToolMediatorDenialPolicy

PRODUCTION_DOCKER_IMPLEMENTATION_ID = "docker-pinned-production"
PRODUCTION_DOCKER_IMPLEMENTATION_VERSION = "1"
PRODUCTION_AI_WIKI_ALLOWED_ARGV_PREFIXES = (
    ("aiwiki-toolkit", "record-reuse"),
    ("aiwiki-toolkit", "record-reuse-check"),
)
_PRODUCTION_DOCKER_COMMAND_OUTPUT_LIMIT_BYTES = 4 * 1024 * 1024
_PRODUCTION_DOCKER_COMMAND_TERMINATION_TIMEOUT_SECONDS = 1.0


def _run_docker_command_at_absolute_deadline(
    arguments: tuple[str, ...],
    absolute_deadline_monotonic: float,
) -> subprocess.CompletedProcess[str]:
    work_deadline_monotonic = (
        absolute_deadline_monotonic
        - _PRODUCTION_DOCKER_COMMAND_TERMINATION_TIMEOUT_SECONDS
    )
    remaining = work_deadline_monotonic - time.monotonic()
    if remaining <= 0:
        raise subprocess.TimeoutExpired(arguments, timeout=0)
    completed = run_bounded_subprocess(
        arguments,
        timeout_seconds=remaining,
        absolute_deadline_monotonic=work_deadline_monotonic,
        termination_timeout_seconds=(
            _PRODUCTION_DOCKER_COMMAND_TERMINATION_TIMEOUT_SECONDS
        ),
        output_limit_bytes=_PRODUCTION_DOCKER_COMMAND_OUTPUT_LIMIT_BYTES,
    )
    return subprocess.CompletedProcess(
        arguments,
        completed.returncode,
        completed.stdout,
        completed.stderr,
    )


class CredentialBootstrapExecutor(Protocol):
    """Provisional privileged seam; implementations must return sanitized evidence."""

    def execute(
        self,
        *,
        target: ContainerCredentialStoreTarget,
        arguments: tuple[str, ...],
        timeout_seconds: float,
        secret_registrar: CredentialSecretRegistrar,
    ) -> CredentialBootstrapEvidence: ...


class FailClosedCredentialBootstrapExecutor:
    """No provider bootstrap is assumed from host state or ambient credentials."""

    def execute(
        self,
        *,
        target: ContainerCredentialStoreTarget,
        arguments: tuple[str, ...],
        timeout_seconds: float,
        secret_registrar: CredentialSecretRegistrar,
    ) -> CredentialBootstrapEvidence:
        del target, arguments, timeout_seconds, secret_registrar
        raise CredentialMaterializerUnavailable(
            "privileged credential bootstrap evidence is unavailable"
        )


class _DockerCredentialStoreBootstrap(PrivilegedCredentialStoreBootstrap):
    def __init__(
        self,
        *,
        target: ContainerCredentialStoreTarget,
        executor: CredentialBootstrapExecutor,
        secret_registrar: CredentialSecretRegistrar,
        work_timeout_seconds: int,
        remaining_work_seconds: Callable[[], float],
    ) -> None:
        self._target = target
        self._executor = executor
        self._secret_registrar = secret_registrar
        if type(work_timeout_seconds) is not int or work_timeout_seconds <= 0:
            raise ValueError("work_timeout_seconds must be a positive integer")
        if not callable(remaining_work_seconds):
            raise ValueError("remaining_work_seconds must be callable")
        self._work_timeout_seconds = work_timeout_seconds
        self._remaining_work_seconds = remaining_work_seconds

    @property
    def target(self) -> ContainerCredentialStoreTarget:
        return self._target

    @property
    def work_timeout_seconds(self) -> int:
        return self._work_timeout_seconds

    def execute(
        self,
        *,
        arguments: tuple[str, ...],
    ) -> CredentialBootstrapEvidence:
        return self._executor.execute(
            target=self._target,
            arguments=arguments,
            timeout_seconds=self._remaining_work_seconds(),
            secret_registrar=self._secret_registrar,
        )


def _model_runtime_content_sha256(
    observation: GatewayModelRuntimeObservationEvidence,
) -> str:
    if type(observation) is not GatewayModelRuntimeObservationEvidence:
        raise ValueError("observation must be GatewayModelRuntimeObservationEvidence")
    runtime_payload = gateway_model_runtime_observation_payload(observation)["model_runtime"]
    return hashlib.sha256(
        json.dumps(
            runtime_payload,
            allow_nan=False,
            ensure_ascii=True,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()


def _project_authoritative_gateway_close(
    *,
    profile: ProductionGatewayProfile,
    grant: AttemptGrantEvidence,
) -> AuthoritativeGatewayCloseEvidence:
    if type(profile) is not ProductionGatewayProfile:
        raise ValueError("profile must be a ProductionGatewayProfile")
    if type(grant) is not AttemptGrantEvidence:
        raise ValueError("grant must be a validated AttemptGrantEvidence")
    policy = grant.attempt_gateway_policy
    if grant.model_runtime != profile.model_runtime:
        raise ValueError("grant model runtime differs from the production gateway profile")
    if policy != profile.attempt_gateway_policy:
        raise ValueError("grant policy differs from the production gateway profile")
    model_runtime_observation = grant.model_runtime_observation
    if (
        model_runtime_observation.provider is not profile.provider
        or model_runtime_observation.model_runtime != grant.model_runtime
        or model_runtime_observation.inference_request_count != grant.model_request_count
        or model_runtime_observation.raw_request_bodies_persisted is not False
    ):
        raise ValueError("grant model runtime observation differs from the production profile")
    policy_evidence = grant.gateway_policy_evidence
    policy_evidence.validate_against(policy)
    policy_json = policy.canonical_bytes.decode("utf-8")
    policy_evidence_json = policy_evidence.canonical_bytes(policy=policy).decode("utf-8")
    return AuthoritativeGatewayCloseEvidence(
        coding_task_id=grant.coding_task_id,
        gateway_identity_id=grant.gateway_identity_id,
        attempt_id=grant.attempt_id,
        grant_id=grant.grant_id,
        provider=profile.provider,
        model_runtime_content_sha256=_model_runtime_content_sha256(model_runtime_observation),
        model_runtime_observation_content_sha256=(model_runtime_observation.canonical_sha256),
        model_runtime_observation_canonical_json=(
            model_runtime_observation.canonical_bytes.decode("utf-8")
        ),
        attempt_gateway_policy_content_sha256=policy.canonical_sha256,
        attempt_gateway_policy_canonical_json=policy_json,
        gateway_policy_evidence_content_sha256=(policy_evidence.canonical_sha256(policy=policy)),
        gateway_policy_evidence_canonical_json=policy_evidence_json,
        gateway_policy_compliant=policy_evidence.policy_compliant,
        model_request_count=grant.model_request_count,
        oauth_request_count=grant.oauth_request_count,
        input_tokens=grant.model_usage.input_tokens,
        output_tokens=grant.model_usage.output_tokens,
        cache_read_input_tokens=grant.model_usage.cache_read_input_tokens,
        cache_creation_input_tokens=grant.model_usage.cache_creation_input_tokens,
        model_cancelled_inflight_request_count=(grant.model_cancelled_inflight_request_count),
        oauth_cancelled_inflight_request_count=(grant.oauth_cancelled_inflight_request_count),
        late_model_usage_event_count=grant.late_model_usage_event_count,
        model_usage_event_count=grant.model_usage_event_count,
        unknown_late_usage_event_count=grant.unknown_late_usage_event_count,
        model_active_request_count_at_seal=(grant.model_gateway_active_request_count_at_seal),
        oauth_active_request_count_at_seal=(grant.oauth_gateway_active_request_count_at_seal),
        process_active_count_at_seal=grant.process_active_count_at_seal,
        agent_process_streams_drained=(grant.stream_drain.agent_process_streams_drained),
        model_gateway_streams_drained=(grant.stream_drain.model_gateway_streams_drained),
        oauth_gateway_streams_drained=(grant.stream_drain.oauth_gateway_streams_drained),
        model_usage_segment_sealed=(grant.gateway_usage_seal.model_usage_segment_sealed),
        oauth_usage_segment_sealed=(grant.gateway_usage_seal.oauth_usage_segment_sealed),
        model_grant_state_transitions=(grant.gateway_usage_seal.model_grant_state_transitions),
        oauth_grant_state_transitions=(grant.gateway_usage_seal.oauth_grant_state_transitions),
    )


def _project_agent_phase_close_partial_record(
    error: AgentPhaseCloseDeadlineExceeded | AgentPhaseCloseOperationFailed,
    *,
    task_position: int,
    policy_resolution_id: str,
) -> AgentPhaseClosePartialRecord:
    """Project only validated gateway safe-prefix evidence into a formal record."""

    if type(error) is AgentPhaseCloseDeadlineExceeded:
        failure_kind = AgentPhaseCloseFailureKind.DEADLINE_EXCEEDED
    elif type(error) is AgentPhaseCloseOperationFailed:
        failure_kind = AgentPhaseCloseFailureKind.OPERATION_FAILED
    else:
        raise TypeError("error must be an Agent phase close barrier failure")
    partial = error.partial_evidence
    if type(partial) is not AgentPhaseClosePartialEvidence:
        raise ValueError("Agent phase close failure did not retain partial evidence")
    binding = partial.agent_phase.binding
    if type(error) is AgentPhaseCloseDeadlineExceeded:
        if (
            error.attempt_id != binding.attempt_id
            or error.grant_id != binding.grant_id
            or error.grant_state is not partial.grant_state
            or error.close_started_monotonic != partial.close_started_monotonic
            or error.close_deadline_monotonic != partial.close_deadline_monotonic
        ):
            raise ValueError("deadline failure identity differs from partial evidence")
    elif error.operation != partial.failed_operation:
        raise ValueError("operation failure differs from partial evidence")
    return AgentPhaseClosePartialRecord(
        task_position=task_position,
        policy_resolution_id=policy_resolution_id,
        failure_kind=failure_kind,
        partial_evidence=partial,
        evidence_segment_sealed=False,
        grant_revoked=False,
        raw_provider_data_persisted=False,
    )


class _ProductionGatewayAgentPhaseLease(_DockerAgentPhaseLease):
    def __init__(
        self,
        *,
        activation: ActivatedGatewayAttempt,
        profile: ProductionGatewayProfile,
        **arguments: object,
    ) -> None:
        self._activation = activation
        self._profile = profile
        super().__init__(**arguments)  # type: ignore[arg-type]

    def execute_agent_process(self, request: AgentProcessRequest):
        if self._profile.provider is AgentProvider.CODEX:
            try:
                validate_codex_declared_gateway_process_arguments(request.arguments)
            except ValueError as error:
                raise DockerExecutionError(
                    "Codex process arguments violate the declared gateway profile"
                ) from error
            request = AgentProcessRequest(
                arguments=(
                    request.arguments[0],
                    *build_codex_declared_gateway_global_arguments("model"),
                    *request.arguments[1:],
                ),
                working_directory=request.working_directory,
                environment=request.environment,
            )
        return super().execute_agent_process(request)

    def seal_authoritative_evidence(
        self,
        *,
        close: AgentPhaseCloseEvidence,
        exit_reason: AgentPhaseExitReason,
        close_ended_monotonic: float,
        credential_rotation_registration: CredentialRotationRegistrationRecord,
    ) -> None:
        if self._evidence is not None:
            raise DockerExecutionError("Agent phase evidence is already sealed")
        transitions, transcript, _unused, streams_drained, process_quiescent = (
            self.sealed_transport_evidence()
        )
        grant = close.grant_evidence
        if (
            type(credential_rotation_registration) is not CredentialRotationRegistrationRecord
            or credential_rotation_registration.coding_task_id != grant.coding_task_id
            or credential_rotation_registration.gateway_identity_id != grant.gateway_identity_id
            or credential_rotation_registration.secret_registration.generation
            is not CredentialSecretGeneration.OAUTH_ROTATION
            or credential_rotation_registration.secret_registration.generation_id
            != f"{grant.attempt_id}:oauth-rotation"
            or credential_rotation_registration.after_agent_process_stop is not True
            or credential_rotation_registration.before_agent_phase_seal is not True
        ):
            raise DockerExecutionError(
                "credential rotation registration differs from the closing Attempt"
            )
        usage = AgentPhaseUsageEvidence(
            model_request_count=grant.model_request_count,
            input_tokens=grant.model_usage.input_tokens,
            output_tokens=grant.model_usage.output_tokens,
            total_tokens=grant.model_usage.input_tokens + grant.model_usage.output_tokens,
            usage_observed=True,
        )
        authoritative = _project_authoritative_gateway_close(
            profile=self._profile,
            grant=grant,
        )
        self._evidence = AgentPhaseEvidence(
            attempt_id=grant.attempt_id,
            grant_id=grant.grant_id,
            evidence_segment_id=f"{grant.grant_id}:evidence",
            grant_state=AttemptGrantState.REVOKED,
            evidence_segment_sealed=True,
            environment_quiescent=process_quiescent,
            active_request_count_at_seal=self.active_request_count,
            exit_reason=exit_reason,
            resolved_agent_phase_timeout_seconds=close.agent_phase.resolved_timeout_seconds,
            resolved_agent_phase_close_timeout_seconds=(close.resolved_close_timeout_seconds),
            agent_started_monotonic=close.agent_phase.started_monotonic,
            agent_deadline_monotonic=close.agent_phase.deadline_monotonic,
            agent_ended_monotonic=close.agent_phase.ended_monotonic,
            close_started_monotonic=close.close_started_monotonic,
            close_deadline_monotonic=close.close_deadline_monotonic,
            close_ended_monotonic=close_ended_monotonic,
            grant_state_transitions=transitions,
            process_transcript=transcript,
            model_usage=usage,
            streams_drained=streams_drained and grant.streams_drained,
            gateway_active_request_count_at_seal=(grant.gateway_active_request_count_at_seal),
            authoritative_gateway_close=authoritative,
            credential_rotation_registration=credential_rotation_registration,
        )


class _ProductionGatewayCodingTaskEnvironment(_DockerCodingTaskEnvironment):
    _OBSERVE_AGENT_PROCESS_COUNT_SCRIPT = """
from pathlib import Path

def parent(pid):
    try:
        line = next(
            value
            for value in (Path('/proc') / str(pid) / 'status').read_text().splitlines()
            if value.startswith('PPid:')
        )
        return int(line.split()[1])
    except (FileNotFoundError, ProcessLookupError, StopIteration):
        return 0

def active(path):
    try:
        state = next(
            line
            for line in (path / 'status').read_text().splitlines()
            if line.startswith('State:')
        )
        return state.split()[1] != 'Z'
    except (FileNotFoundError, ProcessLookupError, StopIteration):
        return False

protected = {1}
pid = __import__('os').getpid()
while pid > 0 and pid not in protected:
    protected.add(pid)
    pid = parent(pid)
print(
    sum(
        1
        for path in Path('/proc').iterdir()
        if path.name.isdigit()
        and int(path.name) not in protected
        and active(path)
    )
)
"""

    def __init__(
        self,
        *,
        gateway_runtime: ProductionDeclaredGatewayRuntime,
        gateway_profile: ProductionGatewayProfile,
        credential_bootstrap_executor: CredentialBootstrapExecutor,
        credential_rotation_registrar: DockerCredentialRotationRegistrar | None,
        project_oauth_keychain_store: ProjectOAuthKeychainStore | None,
        reusable_oauth_transport: SubprocessDockerReusableOAuthTransport | None,
        secret_registry: OwnedSecretRegistryCapability,
        **arguments: object,
    ) -> None:
        self._gateway_runtime = gateway_runtime
        self._gateway_profile = gateway_profile
        self._credential_bootstrap_executor = credential_bootstrap_executor
        self._credential_rotation_registrar = credential_rotation_registrar
        self._project_oauth_keychain_store = project_oauth_keychain_store
        self._reusable_oauth_transport = reusable_oauth_transport
        self._secret_registry = secret_registry
        self._credential_materialization: CredentialMaterializationResult | None = None
        self._project_oauth_credential_controller: (
            ProjectOAuthCodingTaskCredentialController | None
        ) = None
        self._project_oauth_source_uncertain = False
        self._credential_bootstrap_activation: GatewayBootstrapActivatedEvidence | None = None
        self._credential_bootstrap_close: GatewayBootstrapCloseEvidence | None = None
        self._codex_seccomp_security_opt: str | None = None
        if self._gateway_profile.provider is AgentProvider.CODEX:
            with staged_codex_workspace_write_seccomp_security_opt() as security_opt:
                self._codex_seccomp_security_opt = security_opt
                try:
                    super().__init__(**arguments)  # type: ignore[arg-type]
                finally:
                    self._codex_seccomp_security_opt = None
        else:
            super().__init__(**arguments)  # type: ignore[arg-type]

    def materialize_credentials(self, materializer: CredentialMaterializer) -> None:
        target = ContainerCredentialStoreTarget(
            agent_container_id=self._agent_container_id,
            gateway_identity=self._gateway_runtime.gateway_bundle.identity,
        )
        plan = build_provider_credential_plan(
            identity=self._gateway_runtime.gateway_bundle.identity,
            target=target,
            profile_contract_id=(
                self._gateway_profile.credential_materialization_profile.contract_id
            ),
            profile_content_sha256=(
                self._gateway_profile.credential_materialization_profile.content_sha256
            ),
            requested_scopes=self._gateway_profile.requested_scopes,
            bootstrap_method=self._gateway_profile.bootstrap_method,
        )
        registrar = CredentialSecretRegistrar(
            self._secret_registry,
            registration_context_sha256=credential_registration_context_sha256(plan),
        )
        project_source = (
            self._gateway_profile.bootstrap_method
            is CredentialBootstrapMethod.APPROVED_PROJECT_OAUTH_SOURCE
        )
        controller: ProjectOAuthCodingTaskCredentialController | None = None
        if project_source:
            store = self._project_oauth_keychain_store
            transport = self._reusable_oauth_transport
            if (
                type(store) is not ProjectOAuthKeychainStore
                or type(transport) is not SubprocessDockerReusableOAuthTransport
            ):
                raise CredentialMaterializerUnavailable("project OAuth source is unavailable")
            lease = store.acquire(plan.provider)
            try:
                controller = ProjectOAuthCodingTaskCredentialController(
                    lease=lease,
                    plan=plan,
                    transport=transport,
                    secret_registrar=registrar,
                    monotonic_clock=self._monotonic_clock,
                )
            except BaseException:
                self._project_oauth_source_uncertain = True
                with suppress(BaseException):
                    lease.abandon()
                raise
            self._project_oauth_credential_controller = controller

        activation: GatewayBootstrapActivatedEvidence | None = None
        try:
            activation = self._gateway_runtime.open_oauth_bootstrap(
                bootstrap_id=(
                    f"{self._gateway_runtime.gateway_bundle.identity.coding_task_id}:bootstrap"
                ),
            )
            self._credential_bootstrap_activation = activation
            if project_source:
                assert controller is not None
                initial = controller.materialize_and_persist_initial_generation(
                    absolute_work_deadline_monotonic=activation.work_deadline_monotonic,
                )
                result = initial.materialization_result
            else:
                bootstrap = _DockerCredentialStoreBootstrap(
                    target=target,
                    executor=self._credential_bootstrap_executor,
                    secret_registrar=registrar,
                    work_timeout_seconds=(
                        self._gateway_profile.oauth_bootstrap_gateway_policy.work_timeout_seconds
                    ),
                    remaining_work_seconds=(
                        self._gateway_runtime.remaining_oauth_bootstrap_work_seconds
                    ),
                )
                result = materializer.materialize(plan=plan, bootstrap=bootstrap)
            if type(result) is not CredentialMaterializationResult or result.plan != plan:
                raise CredentialMaterializerUnavailable(
                    "credential materializer returned evidence for a different target"
                )
        except BaseException:
            if project_source:
                self._project_oauth_source_uncertain = True
                controller = self._project_oauth_credential_controller
                if controller is not None:
                    controller.abandon()
            raise
        finally:
            if activation is not None:
                try:
                    self._credential_bootstrap_close = (
                        self._gateway_runtime.close_oauth_bootstrap()
                    )
                except BaseException:
                    if project_source:
                        self._project_oauth_source_uncertain = True
                        active_controller = self._project_oauth_credential_controller
                        if active_controller is not None:
                            active_controller.abandon()
                    raise
        self._credential_materialization = result

    def _container_network_arguments(
        self, *, candidate_read_only: bool, initial_environment: bool
    ) -> tuple[str, ...]:
        if not initial_environment or candidate_read_only:
            return super()._container_network_arguments(
                candidate_read_only=candidate_read_only,
                initial_environment=initial_environment,
            )
        return ("--network", self._gateway_runtime.deployment.agent_network_id)

    def _container_extra_arguments(
        self, *, candidate_read_only: bool, initial_environment: bool
    ) -> tuple[str, ...]:
        if not initial_environment or candidate_read_only:
            return ()
        credential_store = (
            *tuple(
                argument
                for capability in OAUTH_CREDENTIAL_STORE_ROOT_CAPABILITIES
                for argument in ("--cap-add", capability)
            ),
            "--tmpfs",
            "/credential-store:rw,nosuid,nodev,noexec,uid=0,gid=0,mode=0711,size=16m",
        )
        if self._gateway_profile.provider is AgentProvider.CLAUDE_CODE:
            return credential_store
        if self._codex_seccomp_security_opt is None:
            raise DockerExecutionError(
                "verified Codex seccomp staging is unavailable during container creation"
            )
        return (
            *credential_store,
            "--security-opt",
            self._codex_seccomp_security_opt,
        )

    def _container_environment_arguments(
        self, *, candidate_read_only: bool, initial_environment: bool
    ) -> tuple[str, ...]:
        if not initial_environment or candidate_read_only:
            return ()
        if self._gateway_profile.provider is AgentProvider.CLAUDE_CODE:
            values = (
                ("CLAUDE_CONFIG_DIR", "/credential-store/.claude"),
                (
                    "CLAUDE_SECURESTORAGE_CONFIG_DIR",
                    "/credential-store/.claude",
                ),
                ("ANTHROPIC_BASE_URL", "http://model:8080"),
                ("HTTPS_PROXY", "http://oauth:8082"),
                ("HTTP_PROXY", "http://oauth:8082"),
                ("NO_PROXY", "model"),
                ("CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC", "1"),
                ("DISABLE_AUTOUPDATER", "1"),
            )
        else:
            values = (
                ("CODEX_HOME", "/credential-store/.codex"),
                ("HTTPS_PROXY", "http://oauth:8082"),
                ("CODEX_AUTHAPI_BASE_URL", "https://auth.openai.com"),
            )
        return tuple(value for name, item in values for value in ("--env", f"{name}={item}"))

    def _open_agent_phase_transport(
        self,
        *,
        request: OpenAgentPhaseRequest,
        resolved_agent_timeout: int,
        resolved_close_timeout: int,
    ) -> tuple[_DockerAgentPhaseLease, float, float]:
        activation = self._gateway_runtime.activate_attempt(
            attempt_id=request.attempt_id,
            grant_id=f"{request.attempt_id}:grant",
            model_runtime=self._gateway_profile.model_runtime,
            attempt_gateway_policy=self._gateway_profile.attempt_gateway_policy,
            agent_phase_timeout_seconds=resolved_agent_timeout,
            control_timeout_seconds=float(resolved_close_timeout),
        )
        return (
            _ProductionGatewayAgentPhaseLease(
                activation=activation,
                profile=self._gateway_profile,
                attempt_id=request.attempt_id,
                container_id=self._agent_container_id,
                timeout_seconds=resolved_agent_timeout,
                close_timeout_seconds=resolved_close_timeout,
                command_runner=self._run_command,
                agent_process_runner=self._run_agent_process,
                agent_process_output_limit_bytes=self._agent_process_output_limit_bytes,
                agent_started_monotonic=activation.agent_started_monotonic,
                monotonic_clock=self._monotonic_clock,
            ),
            activation.agent_started_monotonic,
            activation.agent_deadline_monotonic,
        )

    def _close_agent_phase(
        self,
        transport: _DockerAgentPhaseLease,
        *,
        exit_reason: AgentPhaseExitReason,
        agent_ended_monotonic: float,
        close_timeout_seconds: float,
    ) -> None:
        if type(transport) is not _ProductionGatewayAgentPhaseLease:
            raise DockerExecutionError("production gateway requires its private Agent lease")
        rotation_registration: CredentialRotationRegistrationRecord | None = None
        try:
            transport.begin_revoking()
            self._state = _LeaseState.REVOKING

            def stop_processes(remaining: float) -> int:
                nonlocal rotation_registration
                before = self._observe_agent_process_count(remaining)
                deadline = self._monotonic_clock() + remaining
                self._stop_agent_processes(deadline)
                rotation_registration = self._register_credential_rotation(
                    attempt_id=transport._activation.grant.binding.attempt_id,
                    deadline=deadline,
                )
                self._quiesce_authoritative_tool_mediator(deadline)
                self._quiesce_authoritative_hook_dispatch(deadline)
                return before

            def drain_streams(remaining: float) -> bool:
                transport.wait_until_drained(self._monotonic_clock() + remaining)
                return transport.streams_drained

            def before_usage_seal(_remaining: float) -> bool:
                transport.seal_segments()
                return transport.sealed_streams_drained

            close = self._gateway_runtime.close_attempt(
                grant_id=transport._activation.grant.grant_id,
                agent_ended_monotonic=agent_ended_monotonic,
                close_timeout_seconds=int(close_timeout_seconds),
                stop_agent_processes=stop_processes,
                drain_agent_process_streams=drain_streams,
                observe_agent_process_count=self._observe_agent_process_count,
                before_usage_seal=before_usage_seal,
            )
            if rotation_registration is None:
                raise DockerExecutionError(
                    "Agent phase close omitted credential rotation registration"
                )
            paused = self._run_command(
                ("docker", "pause", self._agent_container_id),
                max(0.001, close.close_deadline_monotonic - self._monotonic_clock()),
            )
            if paused.returncode != 0:
                raise DockerExecutionError("Agent phase close barrier failed")
            self._agent_container_paused = True
            transport.mark_revoked()
            self._state = _LeaseState.REVOKED
            ended = max(self._monotonic_clock(), close.close_ended_monotonic)
            if ended >= close.close_deadline_monotonic:
                raise DockerExecutionError("Agent phase close barrier timed out")
            authoritative_exit_reason = (
                AgentPhaseExitReason.DEADLINE if close.agent_phase.deadline_reached else exit_reason
            )
            if (
                exit_reason is AgentPhaseExitReason.DEADLINE
                and authoritative_exit_reason is not AgentPhaseExitReason.DEADLINE
            ):
                raise DockerExecutionError("Agent deadline observations moved backwards")
            transport.seal_authoritative_evidence(
                close=close,
                exit_reason=authoritative_exit_reason,
                close_ended_monotonic=ended,
                credential_rotation_registration=rotation_registration,
            )
        except BaseException as error:
            result = self._force_close_after_barrier_failure()
            partial_record = None
            partial_record_integrity = True
            if type(error) in {
                AgentPhaseCloseDeadlineExceeded,
                AgentPhaseCloseOperationFailed,
            }:
                try:
                    partial_record = _project_agent_phase_close_partial_record(
                        error,
                        task_position=self._task_position,
                        policy_resolution_id=self._policy_resolution_id,
                    )
                except (TypeError, ValueError):
                    partial_record_integrity = False
            if isinstance(error, DockerExecutionError):
                raise DockerExecutionError(
                    str(error),
                    evidence_integrity=(
                        error.evidence_integrity and result.close_evidence.evidence_integrity
                    ),
                    lifecycle_evidence=(
                        result.phase_evidence,
                        *error.lifecycle_evidence,
                    ),
                    agent_phase_close_partial_record=(error.agent_phase_close_partial_record),
                ) from error
            raise DockerExecutionError(
                "production gateway Agent close failed",
                evidence_integrity=(
                    partial_record_integrity and result.close_evidence.evidence_integrity
                ),
                lifecycle_evidence=(result.phase_evidence,),
                agent_phase_close_partial_record=partial_record,
            ) from error

    def _register_credential_rotation(
        self,
        *,
        attempt_id: str,
        deadline: float,
    ) -> CredentialRotationRegistrationRecord:
        materialization = self._credential_materialization
        controller = self._project_oauth_credential_controller
        if controller is not None:
            if materialization is None:
                raise DockerExecutionError(
                    "project OAuth credential materialization is unavailable"
                )
            plan = materialization.plan
            expected_generation = controller.persisted_generation + 1
            rotation = controller.register_and_persist_attempt_rotation(
                attempt_id=attempt_id,
                observation_point=CredentialRotationObservationPoint(
                    agent_processes_stopped=True,
                    agent_phase_seal_started=False,
                ),
                timeout_seconds=max(
                    0.001,
                    deadline - self._monotonic_clock(),
                ),
            )
            if type(rotation) is not ProjectOAuthAttemptCredentialRotation:
                with suppress(BaseException):
                    controller.abandon()
                self._project_oauth_source_uncertain = True
                raise DockerExecutionError("project OAuth rotation returned mismatched evidence")
            record = rotation.registration_record
            commit = rotation.writeback_commit
            if (
                type(record) is not CredentialRotationRegistrationRecord
                or record.coding_task_id != plan.coding_task_id
                or record.gateway_identity_id != plan.gateway_identity.identity_id
                or record.secret_registration.registration_context_sha256
                != credential_registration_context_sha256(plan)
                or record.secret_registration.generation_id != f"{attempt_id}:oauth-rotation"
                or type(commit) is not ProjectOAuthRotationCommitReceipt
                or commit.provider is not plan.provider
                or commit.state is not ProjectOAuthKeychainState.IN_USE
                or commit.generation != expected_generation
                or commit.generation != controller.persisted_generation
                or commit.rotation_writeback_completed is not True
            ):
                with suppress(BaseException):
                    controller.abandon()
                self._project_oauth_source_uncertain = True
                raise DockerExecutionError("project OAuth rotation returned mismatched evidence")
            return record
        registrar = self._credential_rotation_registrar
        if materialization is None or registrar is None:
            raise DockerExecutionError("credential rotation registrar is unavailable")
        plan = materialization.plan
        secret_registrar = CredentialSecretRegistrar(
            self._secret_registry,
            registration_context_sha256=credential_registration_context_sha256(plan),
        )
        record = registrar.register_current_generation(
            plan=plan,
            secret_registrar=secret_registrar,
            generation_id=f"{attempt_id}:oauth-rotation",
            observation_point=CredentialRotationObservationPoint(
                agent_processes_stopped=True,
                agent_phase_seal_started=False,
            ),
            timeout_seconds=max(
                0.001,
                deadline - self._monotonic_clock(),
            ),
        )
        if (
            type(record) is not CredentialRotationRegistrationRecord
            or record.coding_task_id != plan.coding_task_id
            or record.gateway_identity_id != plan.gateway_identity.identity_id
            or record.secret_registration.registration_context_sha256
            != credential_registration_context_sha256(plan)
            or record.secret_registration.generation_id != f"{attempt_id}:oauth-rotation"
        ):
            raise DockerExecutionError("credential rotation registrar returned mismatched evidence")
        return record

    def _finalize_credential_source_after_agent_container_removal(
        self,
        *,
        agent_container_removed: bool,
        close_deadline: float,
    ) -> bool:
        controller = self._project_oauth_credential_controller
        if controller is None:
            return not self._project_oauth_source_uncertain
        if (
            agent_container_removed is not True
            or self._project_oauth_source_uncertain
            or self._monotonic_clock() >= close_deadline
        ):
            with suppress(BaseException):
                controller.abandon()
            self._project_oauth_source_uncertain = True
            return False
        try:
            controller.release_after_materialization_destroyed(
                destruction_proven=True,
            )
        except BaseException:
            self._project_oauth_source_uncertain = True
            return False
        return self._monotonic_clock() <= close_deadline

    def _observe_agent_process_count(self, remaining: float) -> int:
        observed = self._run_command(
            (
                "docker",
                "exec",
                "--user",
                "0:0",
                self._agent_container_id,
                "python3",
                "-c",
                self._OBSERVE_AGENT_PROCESS_COUNT_SCRIPT,
            ),
            remaining,
        )
        try:
            value = int(observed.stdout.strip())
        except ValueError as error:
            raise DockerExecutionError("Agent process observation was invalid") from error
        if observed.returncode != 0 or value < 0:
            raise DockerExecutionError("Agent process observation failed")
        return value

    def _enter_finalization_isolation(self, finalization_deadline: float) -> None:
        self._gateway_runtime.enter_finalization(
            control_timeout_seconds=max(0.001, finalization_deadline - self._monotonic_clock())
        )

    def _destroy_additional_resources(self, close_deadline: float) -> bool:
        if self._gateway_runtime.deployment_closed:
            return True
        try:
            self._gateway_runtime.close_deployment(
                operation_timeout_seconds=max(0.001, close_deadline - self._monotonic_clock())
            )
        except GatewayDeploymentCloseError:
            return False
        return self._gateway_runtime.deployment_closed


class ProductionDockerExecutionEnvironment(DockerExecutionEnvironment):
    """Docker adapter bound to opaque admissions instead of mutable image tags."""

    def __init__(
        self,
        *,
        run_id: str,
        agent_image: TrustedContainerImageAdmission,
        evaluator_image: TrustedContainerImageAdmission | None = None,
        evaluator: Evaluator | None = None,
        evaluator_catalog_routes: tuple[FormalEvaluatorCatalogRoute, ...] = (),
        command_runner: CommandRunner | None = None,
        absolute_deadline_command_runner: AbsoluteDeadlineCommandRunner | None = None,
        agent_process_runner: AgentProcessRunner | None = None,
        monotonic_clock: Callable[[], float] | None = None,
        gateway_profile: ProductionGatewayProfile | None = None,
        credential_materializer: CredentialMaterializer | None = None,
        credential_bootstrap_executor: CredentialBootstrapExecutor | None = None,
        credential_rotation_registrar: DockerCredentialRotationRegistrar | None = None,
        project_oauth_keychain_store: ProjectOAuthKeychainStore | None = None,
        reusable_oauth_transport: SubprocessDockerReusableOAuthTransport | None = None,
        register_secret_values: Callable[[tuple[str, ...]], None] | None = None,
        register_owned_secret_values: Callable[[tuple[memoryview, ...]], None] | None = None,
        secret_registry: OwnedSecretRegistryCapability | None = None,
    ) -> None:
        self._run_id = run_id
        self._agent_image_admission = agent_image
        self._evaluator_image_admission = evaluator_image
        self._evaluator_catalog_routes = evaluator_catalog_routes
        if evaluator_catalog_routes:
            if evaluator_image is not None or not isinstance(evaluator, Evaluator):
                raise ValueError(
                    "catalog routes require one evaluator and no default evaluator image"
                )
            if any(
                type(route) is not FormalEvaluatorCatalogRoute
                for route in evaluator_catalog_routes
            ):
                raise ValueError(
                    "evaluator_catalog_routes must contain FormalEvaluatorCatalogRoute values"
                )
        elif (
            type(evaluator_image) is not TrustedContainerImageAdmission
            or not isinstance(evaluator, Evaluator)
        ):
            raise ValueError("a default admitted evaluator image and evaluator are required")
        self._gateway_profile = gateway_profile
        self._credential_materializer = (
            credential_materializer or FailClosedCredentialMaterializer()
        )
        self._credential_bootstrap_executor = (
            credential_bootstrap_executor or FailClosedCredentialBootstrapExecutor()
        )
        self._credential_rotation_registrar = credential_rotation_registrar
        self._project_oauth_keychain_store = project_oauth_keychain_store
        self._reusable_oauth_transport = reusable_oauth_transport
        self._register_secret_values = register_secret_values
        self._register_owned_secret_values = register_owned_secret_values
        self._secret_registry = secret_registry
        if (
            absolute_deadline_command_runner is not None
            and not callable(absolute_deadline_command_runner)
        ):
            raise ValueError("absolute_deadline_command_runner must be callable or None")
        if gateway_profile is not None:
            if gateway_profile.coding_agent_id not in ("claude-code", "codex"):
                raise ValueError("gateway profile requires one supported CodingAgent")
            if type(secret_registry) is not OwnedSecretRegistryCapability:
                raise ValueError("declared gateway requires the owned-secret registry capability")
            if (
                gateway_profile.bootstrap_method
                is CredentialBootstrapMethod.APPROVED_PROJECT_OAUTH_SOURCE
            ):
                self._require_project_oauth_gateway_profile(gateway_profile)
                if (
                    type(project_oauth_keychain_store) is not ProjectOAuthKeychainStore
                    or type(reusable_oauth_transport) is not SubprocessDockerReusableOAuthTransport
                ):
                    raise ValueError(
                        "project OAuth gateway requires its admitted source and transport"
                    )
            elif project_oauth_keychain_store is not None or reusable_oauth_transport is not None:
                raise ValueError("project OAuth dependencies require the project-source profile")
        arguments: dict[str, object] = {
            "agent_image": agent_image.image_content_id,
            "production_run_id": run_id,
        }
        if evaluator_catalog_routes:
            arguments["evaluator_bindings"] = tuple(
                RepositoryRevisionEvaluatorBinding(
                    repository_revision=revision,
                    evaluator_image=route.image.image_content_id,
                    evaluator=evaluator,
                    resources=route.resources,
                )
                for route in evaluator_catalog_routes
                for revision in route.repository_revisions
            )
        else:
            assert evaluator_image is not None
            arguments["evaluator_image"] = evaluator_image.image_content_id
            arguments["evaluator"] = evaluator
        if command_runner is not None:
            arguments["command_runner"] = command_runner
        if agent_process_runner is not None:
            arguments["agent_process_runner"] = agent_process_runner
        if monotonic_clock is not None:
            arguments["monotonic_clock"] = monotonic_clock
        super().__init__(**arguments)  # type: ignore[arg-type]
        self._absolute_deadline_command_runner = (
            absolute_deadline_command_runner
            if absolute_deadline_command_runner is not None
            else (
                _run_docker_command_at_absolute_deadline
                if command_runner is None
                else None
            )
        )

    @staticmethod
    def _require_project_oauth_gateway_profile(
        profile: ProductionGatewayProfile,
    ) -> None:
        expected = build_project_oauth_materialization_profile(profile.provider)
        if (
            profile.credential_materialization_profile
            != RuntimeContractPin(
                expected.profile_contract_id,
                expected.profile_content_sha256,
            )
            or profile.requested_scopes != expected.requested_scopes
            or profile.bootstrap_method is not expected.bootstrap_method
        ):
            raise ValueError(
                "project OAuth gateway differs from the canonical materialization profile"
            )

    @property
    def agent_image_content_id(self) -> str:
        return self._agent_image_admission.image_content_id

    @property
    def evaluator_image_content_id(self) -> str:
        if self._evaluator_image_admission is None:
            raise ValueError("catalog-backed runtime has no single evaluator image")
        return self._evaluator_image_admission.image_content_id

    @property
    def evaluator_image_content_ids(self) -> tuple[str, ...]:
        if self._evaluator_catalog_routes:
            return tuple(route.image.image_content_id for route in self._evaluator_catalog_routes)
        assert self._evaluator_image_admission is not None
        return (self._evaluator_image_admission.image_content_id,)

    def _run_gateway_command_at_deadline(
        self,
        arguments: tuple[str, ...],
        absolute_deadline_monotonic: float,
    ) -> subprocess.CompletedProcess[str]:
        exact_runner = self._absolute_deadline_command_runner
        if exact_runner is not None:
            return exact_runner(arguments, absolute_deadline_monotonic)
        remaining = absolute_deadline_monotonic - self._monotonic_clock()
        if remaining <= 0:
            raise subprocess.TimeoutExpired(arguments, timeout=0)
        completed = self._run_command(arguments, remaining)
        if self._monotonic_clock() >= absolute_deadline_monotonic:
            raise subprocess.TimeoutExpired(
                arguments,
                timeout=remaining,
                output=completed.stdout,
                stderr=completed.stderr,
            )
        return completed

    def open_coding_task_environment(self, request: OpenCodingTaskEnvironmentRequest):
        try:
            self._require_credential_source_ready()
        except BaseException as error:
            raise CodingTaskEnvironmentOpenError(
                "credential materializer readiness is not proven",
                resource_disposition=EnvironmentResourceDisposition.NOT_CREATED,
            ) from error
        try:
            self._require_admitted_tool_descriptors(request.authoritative_tool_descriptors)
            self._require_admitted_hook_handlers(request)
        except ValueError as error:
            raise CodingTaskEnvironmentOpenError(
                str(error),
                resource_disposition=EnvironmentResourceDisposition.NOT_CREATED,
            ) from error
        return super().open_coding_task_environment(request)

    def _require_credential_source_ready(self) -> None:
        profile = self._gateway_profile
        if profile is None:
            return
        if profile.bootstrap_method is CredentialBootstrapMethod.APPROVED_PROJECT_OAUTH_SOURCE:
            store = self._project_oauth_keychain_store
            if type(store) is not ProjectOAuthKeychainStore:
                raise CredentialMaterializerUnavailable("project OAuth source is unavailable")
            store.require_ready(profile.provider)
            return
        readiness = CredentialMaterializerReadinessRequest(
            provider=profile.provider,
            profile_contract_id=(profile.credential_materialization_profile.contract_id),
            profile_content_sha256=(profile.credential_materialization_profile.content_sha256),
            requested_scopes=profile.requested_scopes,
            bootstrap_method=profile.bootstrap_method,
        )
        self._credential_materializer.require_ready(readiness)

    def _create_coding_task_environment(
        self,
        *,
        request: OpenCodingTaskEnvironmentRequest,
        candidate_source: Path,
        visible_guard_root: Path | None,
        memory_mount_bindings,
        bind_source_seals,
    ):
        if self._gateway_profile is None:
            return super()._create_coding_task_environment(
                request=request,
                candidate_source=candidate_source,
                visible_guard_root=visible_guard_root,
                memory_mount_bindings=memory_mount_bindings,
                bind_source_seals=bind_source_seals,
            )
        profile = self._gateway_profile
        if request.coding_task_id is None:
            raise CodingTaskEnvironmentOpenError(
                "declared gateway requires an exact coding_task_id",
                resource_disposition=EnvironmentResourceDisposition.NOT_CREATED,
            )
        name_digest = hashlib.sha256(
            f"{self._run_id}\0{request.coding_task_id}\0{profile.provider.value}".encode()
        ).hexdigest()[:20]
        identity = CodingTaskGatewayIdentity(
            identity_id=f"gateway-{name_digest}",
            coding_task_id=request.coding_task_id,
            provider=profile.provider,
        )
        bundle = build_declared_gateway_bundle(
            identity=identity,
            image_ref=profile.gateway_image.image_reference,
            agent_network_name=f"aml-agent-{name_digest}",
            egress_network_name=f"aml-egress-{name_digest}",
            deployment_container_name=f"aml-gateway-{name_digest}",
            model_network_alias="model",
            oauth_network_alias="oauth",
        )
        cleanup_timeout = float(
            request.policies.phase_deadline_policy.environment_close_timeout_seconds
        )
        try:
            gateway_runtime = ProductionDeclaredGatewayRuntime.open_deployment(
                gateway_bundle=bundle,
                sidecar_program=profile.sidecar_program,
                oauth_bootstrap_policy=profile.oauth_bootstrap_gateway_policy,
                cleanup_identity_id=f"cleanup-{name_digest}",
                production_run_id=self._run_id,
                command_runner=self._run_command,
                absolute_deadline_command_runner=(
                    self._run_gateway_command_at_deadline
                ),
                monotonic_clock=self._monotonic_clock,
                operation_timeout_seconds=cleanup_timeout,
                cleanup_timeout_seconds=cleanup_timeout,
            )
        except GatewayDeploymentCleanupUnproven as error:
            close_result = self._gateway_open_cleanup_result(
                request,
                error.cleanup_evidence,
            )
            raise CodingTaskEnvironmentOpenError(
                "declared gateway cleanup is unproven after partial deployment",
                resource_disposition=EnvironmentResourceDisposition.DESTRUCTION_UNPROVEN,
                close_result=close_result,
            ) from error
        except GatewayDeploymentOpenError as error:
            close_result = self._gateway_open_cleanup_result(
                request,
                error.cleanup_evidence,
            )
            raise CodingTaskEnvironmentOpenError(
                "declared gateway deployment failed before Agent creation",
                resource_disposition=close_result.close_evidence.resource_disposition,
                close_result=close_result,
            ) from error
        except Exception as error:
            close_result = self._gateway_open_cleanup_unproven_result(request)
            raise CodingTaskEnvironmentOpenError(
                "declared gateway deployment failed before Agent creation",
                resource_disposition=EnvironmentResourceDisposition.DESTRUCTION_UNPROVEN,
                close_result=close_result,
            ) from error
        try:
            task_environment = _ProductionGatewayCodingTaskEnvironment(
                gateway_runtime=gateway_runtime,
                gateway_profile=profile,
                credential_bootstrap_executor=self._credential_bootstrap_executor,
                credential_rotation_registrar=self._credential_rotation_registrar,
                project_oauth_keychain_store=self._project_oauth_keychain_store,
                reusable_oauth_transport=self._reusable_oauth_transport,
                secret_registry=self._secret_registry,
                candidate_source=candidate_source,
                visible_guard_root=visible_guard_root,
                memory_mount_bindings=memory_mount_bindings,
                bind_source_seals=bind_source_seals,
                image=self._agent_image,
                command_runner=self._run_command,
                agent_process_runner=self._run_agent_process,
                agent_process_output_limit_bytes=self._agent_process_output_limit_bytes,
                monotonic_clock=self._monotonic_clock,
                task_position=request.task_position,
                policy_resolution_id=request.policy_resolution_id,
                policies=request.policies,
                coding_task_id=request.coding_task_id,
                production_run_id=self._production_run_id,
                authoritative_tool_mediator_enabled=bool(request.authoritative_tool_descriptors),
                authoritative_hook_handlers=request.authoritative_hook_handlers,
            )
        except BaseException as error:
            cleanup_proven = gateway_runtime.deployment_closed
            if not cleanup_proven:
                try:
                    gateway_runtime.close_deployment(operation_timeout_seconds=cleanup_timeout)
                    cleanup_proven = gateway_runtime.deployment_closed
                except Exception:
                    cleanup_proven = False
            if isinstance(error, CodingTaskEnvironmentOpenError) and (
                error.close_result is not None
                and error.close_result.close_evidence.evidence_integrity
                and cleanup_proven
            ):
                raise
            raise CodingTaskEnvironmentOpenError(
                (
                    "Agent environment construction failed after gateway deployment"
                    if cleanup_proven
                    else "failed to prove gateway cleanup after Agent construction failure"
                ),
                resource_disposition=(
                    EnvironmentResourceDisposition.DESTROYED
                    if cleanup_proven
                    else EnvironmentResourceDisposition.DESTRUCTION_UNPROVEN
                ),
            ) from error
        try:
            task_environment.materialize_credentials(self._credential_materializer)
        except BaseException as error:
            close_result = task_environment._force_close_after_barrier_failure()
            disposition = (
                EnvironmentResourceDisposition.DESTROYED
                if close_result.close_evidence.evidence_integrity
                else EnvironmentResourceDisposition.DESTRUCTION_UNPROVEN
            )
            raise CodingTaskEnvironmentOpenError(
                "credential materialization failed",
                resource_disposition=disposition,
                close_result=close_result,
            ) from error
        return task_environment

    def _gateway_open_cleanup_result(
        self,
        request: OpenCodingTaskEnvironmentRequest,
        evidence: GatewayDeploymentCleanupEvidence | None,
    ) -> EnvironmentCloseResult:
        if evidence is None:
            return self._gateway_open_cleanup_unproven_result(request)
        resolved_timeout = request.policies.phase_deadline_policy.environment_close_timeout_seconds
        if not math.isclose(
            evidence.cleanup_deadline_monotonic - evidence.cleanup_started_monotonic,
            resolved_timeout,
        ):
            return self._gateway_open_cleanup_unproven_result(request)
        cleanup_succeeded = evidence.cleanup_completed_within_deadline
        termination_reason = (
            LifecycleTerminationReason.COMPLETED
            if cleanup_succeeded
            else (
                LifecycleTerminationReason.DEADLINE
                if evidence.cleanup_ended_monotonic >= evidence.cleanup_deadline_monotonic
                else LifecycleTerminationReason.ERROR
            )
        )
        phase_instance_id = (
            f"position-{request.task_position}:{request.policy_resolution_id}:gateway-open-cleanup"
        )
        phase_evidence = LifecyclePhaseEvidence(
            evidence_id=f"{phase_instance_id}:evidence",
            phase_instance_id=phase_instance_id,
            task_position=request.task_position,
            policy_resolution_id=request.policy_resolution_id,
            policy_source=request.policies.source,
            policy_field=DeadlinePolicyField.ENVIRONMENT_CLOSE,
            resolved_timeout_seconds=resolved_timeout,
            started_monotonic=evidence.cleanup_started_monotonic,
            deadline_monotonic=evidence.cleanup_deadline_monotonic,
            ended_monotonic=evidence.cleanup_ended_monotonic,
            actual_duration_seconds=(
                evidence.cleanup_ended_monotonic - evidence.cleanup_started_monotonic
            ),
            termination_reason=termination_reason,
            attribution=(None if cleanup_succeeded else IncidentActor.INFRASTRUCTURE),
        )
        disposition = (
            EnvironmentResourceDisposition.DESTROYED
            if cleanup_succeeded
            else EnvironmentResourceDisposition.DESTRUCTION_UNPROVEN
        )
        return EnvironmentCloseResult(
            close_evidence=EnvironmentCloseEvidence(
                task_position=request.task_position,
                environment_closed=cleanup_succeeded,
                credential_state_destroyed=True,
                evidence_integrity=cleanup_succeeded,
                phase_evidence_id=phase_evidence.evidence_id,
                resource_disposition=disposition,
            ),
            phase_evidence=phase_evidence,
        )

    def _gateway_open_cleanup_unproven_result(
        self,
        request: OpenCodingTaskEnvironmentRequest,
    ) -> EnvironmentCloseResult:
        phase_instance_id = (
            f"position-{request.task_position}:{request.policy_resolution_id}:gateway-open-cleanup"
        )
        tracker = LifecycleDeadlineTracker(
            evidence_id=f"{phase_instance_id}:evidence",
            phase_instance_id=phase_instance_id,
            task_position=request.task_position,
            policy_resolution_id=request.policy_resolution_id,
            policy_field=DeadlinePolicyField.ENVIRONMENT_CLOSE,
            policies=request.policies,
            monotonic_clock=self._monotonic_clock,
        )
        phase_evidence = tracker.seal_failure(IncidentActor.INFRASTRUCTURE)
        return EnvironmentCloseResult(
            close_evidence=EnvironmentCloseEvidence(
                task_position=request.task_position,
                environment_closed=False,
                credential_state_destroyed=True,
                evidence_integrity=False,
                phase_evidence_id=phase_evidence.evidence_id,
                resource_disposition=(EnvironmentResourceDisposition.DESTRUCTION_UNPROVEN),
            ),
            phase_evidence=phase_evidence,
        )

    @staticmethod
    def _require_admitted_hook_handlers(
        request: OpenCodingTaskEnvironmentRequest,
    ) -> None:
        if not request.authoritative_hook_handlers:
            return
        if request.coding_task_id is None:
            raise ValueError("authoritative hooks require an exact coding_task_id")
        for binding in request.authoritative_hook_handlers:
            descriptor = binding.descriptor
            hook = descriptor.resolved_hook
            if (
                not hook.dispatch_policy.formal_admission_ready
                or hook.dispatch_policy.effect_policy is not HookEffectPolicy.CONTEXT_ONLY_READ_ONLY
                or hook.relay_command
                != (
                    str(HOOK_DISPATCH_RELAY_ENTRYPOINT),
                    "--provider-id",
                    descriptor.provider_id,
                    "--contribution-id",
                    descriptor.contribution_id,
                    "--hook-id",
                    hook.hook_id,
                )
            ):
                raise ValueError("hook handler differs from the admitted production relay profile")

    def _require_admitted_tool_descriptors(self, descriptors) -> None:
        if not descriptors:
            return
        if len(descriptors) != 1:
            raise ValueError("production runtime supports one exact AI Wiki tool descriptor")
        descriptor = descriptors[0]
        matching_artifacts = tuple(
            artifact
            for artifact in self._agent_image_admission.verified_tool_artifacts
            if artifact.evidence_id == descriptor.artifact_evidence_id
        )
        if len(matching_artifacts) != 1:
            raise ValueError("tool descriptor is not bound to the admitted Agent image")
        artifact = matching_artifacts[0]
        if (
            descriptor.public_executable != "aiwiki-toolkit"
            or descriptor.artifact_executable != artifact.executable
            or descriptor.artifact_version != artifact.version
            or descriptor.artifact_source_revision != artifact.source_revision
            or descriptor.artifact_path != artifact.container_path
            or descriptor.artifact_content_sha256 != artifact.content_sha256
            or descriptor.artifact_path != PRODUCTION_AI_WIKI_ARTIFACT_PATH
            or descriptor.allowed_argv_prefixes != PRODUCTION_AI_WIKI_ALLOWED_ARGV_PREFIXES
            or descriptor.mediator_implementation_id != HARNESS_TOOL_MEDIATOR_IMPLEMENTATION_ID
            or descriptor.mediator_implementation_version
            != HARNESS_TOOL_MEDIATOR_IMPLEMENTATION_VERSION
            or descriptor.denial_policy
            is not ToolMediatorDenialPolicy.EXACT_ARGV_PREFIX_FAIL_CLOSED
        ):
            raise ValueError("tool descriptor differs from the admitted production image profile")


@dataclass(frozen=True)
class ProductionDockerExecutionEnvironmentRuntime:
    """Formal factory whose only retained configuration is the authorized spec."""

    implementation_id: ClassVar[str] = PRODUCTION_DOCKER_IMPLEMENTATION_ID
    implementation_version: ClassVar[str] = PRODUCTION_DOCKER_IMPLEMENTATION_VERSION
    construction_spec: ExecutionEnvironmentConstructionSpec

    def __post_init__(self) -> None:
        declaration = self.construction_spec.declaration
        if (
            declaration.implementation_id != self.implementation_id
            or declaration.implementation_version != self.implementation_version
        ):
            raise ValueError("production Docker declaration identity differs from its adapter")
        profiles = self.construction_spec.gateway_profiles
        materialization_contracts = self.construction_spec.credential_materialization_contracts
        project_source = self.construction_spec.project_oauth_source
        for profile in profiles:
            if profile.provider is AgentProvider.CODEX:
                codex_workspace_write_seccomp_security_opt()
        if declaration.evaluator_network_mode is not ExecutionNetworkMode.NONE:
            raise ValueError("production evaluator must remain network-none")
        if declaration.agent_network_mode is ExecutionNetworkMode.NONE:
            if profiles:
                raise ValueError("network-none runtime cannot retain gateway profiles")
            if materialization_contracts:
                raise ValueError(
                    "network-none runtime cannot retain credential materialization contracts"
                )
            if project_source is not None:
                raise ValueError("network-none runtime cannot retain a project OAuth source")
        elif declaration.agent_network_mode is ExecutionNetworkMode.DECLARED_PROVIDER_GATEWAYS_ONLY:
            if project_source is None:
                raise ValueError("declared gateways require the admitted project OAuth source")
            if materialization_contracts:
                raise ValueError(
                    "declared gateways cannot retain legacy OAuth materialization contracts"
                )
            if self.construction_spec.official_oauth_user_interaction is not None:
                raise ValueError("declared gateways cannot retain legacy OAuth user interaction")
            agent_ids = tuple(
                binding.coding_agent_id for binding in self.construction_spec.agent_images
            )
            if tuple(profile.coding_agent_id for profile in profiles) != agent_ids:
                raise ValueError("declared gateway profiles must exactly cover CodingAgents")
            if (
                tuple(
                    sorted(
                        (profile.model_gateway_contract for profile in profiles),
                        key=lambda value: value.contract_id,
                    )
                )
                != declaration.model_gateway_contracts
            ):
                raise ValueError("model gateway contracts differ from construction profiles")
            if (
                tuple(
                    sorted(
                        (profile.oauth_gateway_contract for profile in profiles),
                        key=lambda value: value.contract_id,
                    )
                )
                != declaration.oauth_gateway_contracts
            ):
                raise ValueError("OAuth gateway contracts differ from construction profiles")
            if (
                tuple(
                    sorted(
                        (
                            RuntimeContractPin(
                                profile.profile_contract_id,
                                profile.profile_content_sha256,
                            )
                            for profile in profiles
                        ),
                        key=lambda value: value.contract_id,
                    )
                )
                != declaration.gateway_profile_contracts
            ):
                raise ValueError("gateway profile contracts differ from construction profiles")
            if (
                tuple(
                    sorted(
                        (
                            RuntimeContractPin(
                                profile.attempt_gateway_policy.policy_id,
                                profile.attempt_gateway_policy.canonical_sha256,
                            )
                            for profile in profiles
                        ),
                        key=lambda value: value.contract_id,
                    )
                )
                != declaration.attempt_gateway_policy_contracts
            ):
                raise ValueError(
                    "Attempt gateway policy contracts differ from construction profiles"
                )
            if (
                tuple(
                    sorted(
                        (
                            RuntimeContractPin(
                                profile.oauth_bootstrap_gateway_policy.policy_id,
                                profile.oauth_bootstrap_gateway_policy.canonical_sha256,
                            )
                            for profile in profiles
                        ),
                        key=lambda value: value.contract_id,
                    )
                )
                != declaration.oauth_bootstrap_gateway_policy_contracts
            ):
                raise ValueError(
                    "OAuth bootstrap policy contracts differ from construction profiles"
                )
            if (
                tuple(
                    sorted(
                        (profile.credential_materialization_profile for profile in profiles),
                        key=lambda value: value.contract_id,
                    )
                )
                != declaration.credential_materialization_profiles
            ):
                raise ValueError("credential materialization profiles differ from gateway profiles")
            admitted_materialization_profiles = frozenset(project_source.materialization_profiles)
            for profile in profiles:
                try:
                    ProductionDockerExecutionEnvironment._require_project_oauth_gateway_profile(
                        profile
                    )
                except ValueError as error:
                    raise ValueError(
                        "gateway profile differs from the admitted project OAuth source"
                    ) from error
                if (
                    profile.credential_materialization_profile
                    not in admitted_materialization_profiles
                ):
                    raise ValueError(
                        "project OAuth source does not admit the gateway materialization profile"
                    )
        else:
            raise ValueError("unsupported production Agent network mode")
        hook_profile = declaration.hook_relay_profile
        if (
            hook_profile.contract_id != HARNESS_HOOK_RELAY_IMPLEMENTATION_ID
            or hook_profile.content_sha256 != HARNESS_HOOK_RELAY_PROFILE_CONTENT_SHA256
        ):
            raise ValueError(
                "production Docker runtime requires the exact harness hook relay profile"
            )

    @property
    def declaration(self) -> ExecutionEnvironmentRuntimeDeclaration:
        return self.construction_spec.declaration

    def preflight_before_artifact_creation(self) -> None:
        """Require every formal provider source to be READY without enrollment."""

        providers = tuple(
            dict.fromkeys(profile.provider for profile in self.construction_spec.gateway_profiles)
        )
        if not providers:
            return
        store = self._build_project_oauth_keychain_store()
        try:
            for provider in providers:
                store.require_ready(provider)
        except (
            ProjectOAuthKeychainBackendFailed,
            ProjectOAuthKeychainLeaseBusy,
            ProjectOAuthKeychainStoreFailed,
        ):
            raise ValueError("formal project OAuth source is not READY") from None

    def create(
        self,
        request: FormalRunEnvironmentRequest,
    ) -> ProductionDockerExecutionEnvironment:
        try:
            selected_agent_image = next(
                binding.image
                for binding in self.construction_spec.agent_images
                if binding.coding_agent_id == request.scheduled_run.coding_agent_id
            )
        except StopIteration as error:
            raise ValueError("scheduled CodingAgent has no admitted production image") from error
        if request.agent_image != selected_agent_image:
            raise ValueError("request agent image differs from construction spec")
        evaluator = self.construction_spec.evaluator
        if type(evaluator) is ExecutionEvaluatorBinding:
            if request.evaluator_image != evaluator.image or request.evaluator_catalog is not None:
                raise ValueError("request evaluator image differs from construction spec")
            selected_evaluator_image = evaluator.image
            selected_catalog_routes: tuple[FormalEvaluatorCatalogRoute, ...] = ()
        elif type(evaluator) is ExecutionEvaluatorCatalogBinding:
            if request.evaluator_image is not None or request.evaluator_catalog != evaluator.catalog:
                raise ValueError("request evaluator catalog differs from construction spec")
            selected_catalog_routes = tuple(
                route
                for route in evaluator.catalog.routes
                if route.scenario_id == request.scenario.scenario_id
            )
            if not selected_catalog_routes:
                raise ValueError("scheduled scenario has no evaluator catalog routes")
            selected_evaluator_image = None
        else:
            raise AssertionError("unsupported evaluator construction binding")
        request.register_environment_cleanup(_run_cleanup_command(request.scheduled_run.run_id))
        profile = next(
            (
                value
                for value in self.construction_spec.gateway_profiles
                if value.coding_agent_id == request.scheduled_run.coding_agent_id
            ),
            None,
        )
        credential_materializer = None
        credential_bootstrap_executor = None
        credential_rotation_registrar = None
        project_oauth_keychain_store = None
        reusable_oauth_transport = None
        if profile is not None:
            project_oauth_keychain_store = self._build_project_oauth_keychain_store()
            reusable_oauth_transport = SubprocessDockerReusableOAuthTransport()
        return ProductionDockerExecutionEnvironment(
            run_id=request.scheduled_run.run_id,
            agent_image=selected_agent_image,
            evaluator_image=selected_evaluator_image,
            evaluator=evaluator.evaluator,
            evaluator_catalog_routes=selected_catalog_routes,
            gateway_profile=profile,
            credential_materializer=credential_materializer,
            credential_bootstrap_executor=credential_bootstrap_executor,
            credential_rotation_registrar=credential_rotation_registrar,
            project_oauth_keychain_store=project_oauth_keychain_store,
            reusable_oauth_transport=reusable_oauth_transport,
            register_secret_values=request.register_run_record_secret_values,
            register_owned_secret_values=request.register_run_record_secret_owner,
            secret_registry=request.run_record_secret_registry,
        )

    def _build_project_oauth_keychain_store(
        self,
    ) -> ProjectOAuthKeychainStore:
        source = self.construction_spec.project_oauth_source
        if source is None:
            raise ValueError("declared gateway project OAuth source is unavailable")
        return ProjectOAuthKeychainStore(
            backend=MacOSProjectOAuthKeychainBackend(
                helper_executable=source.helper_executable,
                helper_content_sha256=source.helper_content_sha256,
                lock_root=source.lock_root,
                platform=source.platform,
            )
        )


def _run_cleanup_command(run_id: str) -> EnvironmentCleanupCommand:
    docker = shutil.which("docker", path=os.environ.get("PATH", os.defpath))
    if docker is None:
        raise RuntimeError("Docker executable is unavailable")
    driver = Path(__file__).with_name("production_docker_cleanup.py").resolve()
    return EnvironmentCleanupCommand(
        cleanup_id="production-docker-run-resources",
        arguments=(
            str(Path(sys.executable).resolve()),
            str(driver),
            str(Path(docker).resolve()),
            run_id,
        ),
        maximum_duration_seconds=10.0,
    )
