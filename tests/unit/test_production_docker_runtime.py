from __future__ import annotations

import base64
import hashlib
import json
import multiprocessing
import subprocess
import threading
from dataclasses import replace
from pathlib import Path, PurePosixPath
from types import SimpleNamespace

import pytest

from agent_memory_lab.authentication import (
    AgentProvider,
    CodingTaskGatewayIdentity,
    CredentialBootstrapEvidence,
    CredentialBootstrapMethod,
    CredentialMaterializationResult,
    CredentialSecretGeneration,
    CredentialSecretRegistrar,
    DestroyableCredentialSecretOwner,
    build_provider_credential_plan,
    credential_registration_context_sha256,
)
from agent_memory_lab.authentication.official_oauth import (
    CredentialRotationObservationPoint,
    CredentialRotationRegistrationRecord,
)
from agent_memory_lab.authentication.project_oauth_keychain_store import (
    CLAUDE_PROJECT_OAUTH_KEYCHAIN_LOCATION,
    CODEX_PROJECT_OAUTH_KEYCHAIN_LOCATION,
    ProjectOAuthKeychainState,
    ProjectOAuthRotationCommitReceipt,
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
from agent_memory_lab.execution.agent_session_trace import (
    AgentSessionJsonlProjector,
    AgentSessionProtocol,
)
from agent_memory_lab.execution.bounded_subprocess import (
    BoundedSubprocessOutputStream,
    BoundedSubprocessResult,
)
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
from agent_memory_lab.execution.learning_diagnostic_supervisor import (
    DiagnosticActivityKind,
    DiagnosticActivitySource,
    activity_source_for_kind,
    trusted_progress_kind_for_activity,
)
from agent_memory_lab.execution.learning_operation_supervisor import (
    LearningOperationCompleted,
    LearningOperationPhase,
    LearningOperationSupervisor,
)
from agent_memory_lab.execution.learning_production_adapters import (
    ProductionLearningSessionCloseOperation,
)
from agent_memory_lab.execution.tool_mediator import build_authoritative_tool_descriptor
from agent_memory_lab.experiment_orchestrator.execute_run import FormalRunEnvironmentRequest
from agent_memory_lab.experiment_orchestrator.formal_admission import (
    FormalEvaluatorCatalog,
    FormalEvaluatorCatalogRoute,
)
from agent_memory_lab.experiment_orchestrator.learning_production_runtime import (
    build_learning_gateway_phase_profiles,
)
from agent_memory_lab.implementations.authentication.project_oauth_coding_task_credentials import (
    ProjectOAuthAttemptCredentialRotation,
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
    AgentProcessDeadlineExceeded,
    AgentProcessOutputLimitExceeded,
    CodingTaskEnvironmentOpenError,
)
from agent_memory_lab.model_gateway import (
    FixedWindowRatePolicy,
    GatewayDeploymentCleanupEvidence,
    GatewayDeploymentOpenError,
    GatewayProgressEvent,
    GatewayProgressKind,
    GatewaySidecarProgram,
    LearningGatewayPhaseProfiles,
    ModelRuntimeDeclaration,
    OAuthBootstrapGatewayPolicy,
    ProductionGatewayProfile,
    RateWindowOrigin,
    build_declared_gateway_bundle,
    build_subscription_attempt_gateway_policy,
    production_gateway_profile_content_sha256,
    runtime as gateway_runtime,
)
from agent_memory_lab.model_gateway.attempt_grant import (
    AgentPhaseCloseDiagnosedFailure,
    AgentPhaseCloseFailureReason,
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
    OpenFinalizationPhaseRequest,
)
from agent_memory_lab.models.experiment import (
    ExecutionEnvironmentRuntimeDeclaration,
    ExecutionNetworkMode,
    ModelRequestParameter,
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
from agent_memory_lab.models.learning_production import (
    ExternallySupervisedOpenAgentPhaseRequest,
    LearningOpenCodingTaskEnvironmentRequest,
)
from agent_memory_lab.models.learning_runtime import LearningWorkPhase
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
    learning_phase: LearningWorkPhase | None = None,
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
            model_request_parameters=(
                (
                    ModelRequestParameter(
                        "reasoning_effort",
                        "medium" if learning_phase is LearningWorkPhase.DIAGNOSTIC else "low",
                    ),
                )
                if provider is AgentProvider.CODEX and learning_phase is not None
                else (
                    (
                        ModelRequestParameter(
                            "max_tokens",
                            32000,
                        ),
                        ModelRequestParameter(
                            "thinking_budget_tokens",
                            31999,
                        ),
                    )
                    if provider is AgentProvider.CLAUDE_CODE and learning_phase is not None
                    else ()
                )
            ),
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


def test_learning_gateway_profile_derivation_changes_only_phase_model_runtime(
    tmp_path: Path,
) -> None:
    claude = build_learning_gateway_phase_profiles(
        _gateway_profile(
            tmp_path,
            provider=AgentProvider.CLAUDE_CODE,
            learning_phase=LearningWorkPhase.DIAGNOSTIC,
        )
    )
    codex = build_learning_gateway_phase_profiles(
        _gateway_profile(
            tmp_path,
            provider=AgentProvider.CODEX,
            learning_phase=LearningWorkPhase.DIAGNOSTIC,
        )
    )

    assert claude.diagnostic.model_runtime == claude.capture.model_runtime
    assert {
        item.name: item.value for item in codex.diagnostic.model_runtime.model_request_parameters
    }["reasoning_effort"] == "medium"
    assert {item.name: item.value for item in codex.capture.model_runtime.model_request_parameters}[
        "reasoning_effort"
    ] == "low"
    assert codex.diagnostic.gateway_image == codex.capture.gateway_image
    assert codex.diagnostic.attempt_gateway_policy == codex.capture.attempt_gateway_policy


def test_learning_gateway_progress_bridge_forwards_safe_ordered_activity() -> None:
    observed = []

    class Sink:
        def observe_activity(self, kind, *, source_sequence_number, gateway_request_sequence_number):
            observed.append((kind, source_sequence_number, gateway_request_sequence_number))
            return True

    class Runtime:
        def observe_attempt_progress(self, **arguments):
            assert arguments == {
                "grant_id": "grant-1",
                "after_sequence_number": 0,
                "control_timeout_seconds": 30.0,
            }
            return SimpleNamespace(
                events=(
                    GatewayProgressEvent(
                        1,
                        1,
                        GatewayProgressKind.MODEL_REQUEST_ADMITTED,
                    ),
                    GatewayProgressEvent(
                        2,
                        1,
                        GatewayProgressKind.MODEL_RESPONSE_STARTED,
                    ),
                    GatewayProgressEvent(
                        3,
                        1,
                        GatewayProgressKind.MODEL_RESPONSE_ACTIVITY,
                    ),
                    GatewayProgressEvent(
                        4,
                        1,
                        GatewayProgressKind.MODEL_RESPONSE_COMPLETED,
                    ),
                ),
                latest_sequence_number=4,
            )

    lease = object.__new__(production_docker._ProductionGatewayAgentPhaseLease)
    lease._gateway_runtime = Runtime()
    lease._activation = SimpleNamespace(grant=SimpleNamespace(grant_id="grant-1"))
    lease._diagnostic_event_sink = Sink()
    lease._progress_cursor = 0
    lease._gateway_activity_lock = threading.Lock()
    lease._model_request_admitted_count = 0

    assert lease._observe_gateway_progress_once() is True
    assert observed == [
        (DiagnosticActivityKind.MODEL_REQUEST_ADMITTED, 1, 1),
        (DiagnosticActivityKind.MODEL_RESPONSE_STARTED, 2, 1),
        (DiagnosticActivityKind.MODEL_RESPONSE_ACTIVITY, 3, 1),
        (DiagnosticActivityKind.MODEL_RESPONSE_COMPLETED, 4, 1),
    ]
    assert lease._progress_cursor == 4


def test_learning_process_output_activity_is_rate_limited_and_ordered() -> None:
    observed = []
    clock = iter((10.0, 15.0, 20.0))

    class Sink:
        def observe_activity(self, kind, *, source_sequence_number):
            observed.append((kind, source_sequence_number))
            return True

    lease = object.__new__(production_docker._ProductionGatewayAgentPhaseLease)
    lease._diagnostic_event_sink = Sink()
    lease._monotonic_clock = lambda: next(clock)
    lease._agent_activity_lock = threading.Lock()
    lease._agent_activity_sequence = 0
    lease._last_process_output_activity_monotonic = None

    assert (
        lease._publish_agent_process_activity(DiagnosticActivityKind.AGENT_PROCESS_STARTED) is True
    )
    lease._observe_agent_process_running()
    lease._observe_agent_process_output()
    lease._observe_agent_process_output()
    lease._observe_agent_process_output()
    assert (
        lease._publish_agent_process_activity(DiagnosticActivityKind.AGENT_PROCESS_COMPLETED)
        is True
    )
    assert (
        lease._publish_agent_process_activity(DiagnosticActivityKind.AGENT_PROCESS_FAILED) is True
    )

    assert observed == [
        (DiagnosticActivityKind.AGENT_PROCESS_STARTED, 1),
        (DiagnosticActivityKind.AGENT_PROCESS_RUNNING_OBSERVED, 2),
        (DiagnosticActivityKind.AGENT_PROCESS_OUTPUT_OBSERVED, 3),
        (DiagnosticActivityKind.AGENT_PROCESS_OUTPUT_OBSERVED, 4),
        (DiagnosticActivityKind.AGENT_PROCESS_COMPLETED, 5),
        (DiagnosticActivityKind.AGENT_PROCESS_FAILED, 6),
    ]


def test_learning_process_stream_activity_is_typed_and_rate_limited() -> None:
    observed = []
    clock = iter((10.0, 15.0, 20.0, 25.0))

    class Sink:
        def observe_activity(self, kind, *, source_sequence_number):
            observed.append((kind, source_sequence_number))
            return False

    lease = object.__new__(production_docker._ProductionGatewayAgentPhaseLease)
    lease._diagnostic_event_sink = Sink()
    lease._monotonic_clock = lambda: next(clock)
    lease._agent_activity_lock = threading.Lock()
    lease._agent_activity_sequence = 0
    lease._last_process_stream_activity_monotonic = {}

    lease._observe_agent_process_stream(BoundedSubprocessOutputStream.STDOUT)
    lease._observe_agent_process_stream(BoundedSubprocessOutputStream.STDOUT)
    lease._observe_agent_process_stream(BoundedSubprocessOutputStream.STDERR)
    lease._observe_agent_process_stream(BoundedSubprocessOutputStream.STDOUT)

    assert observed == [
        (DiagnosticActivityKind.AGENT_PROCESS_STDOUT_OBSERVED, 1),
        (DiagnosticActivityKind.AGENT_PROCESS_STDERR_OBSERVED, 2),
        (DiagnosticActivityKind.AGENT_PROCESS_STDOUT_OBSERVED, 3),
    ]


@pytest.mark.parametrize(
    ("process_error", "progress_error", "expected"),
    (
        (None, None, "agent_process_completed"),
        (RuntimeError("process"), None, "agent_process_execution_failed"),
        (None, RuntimeError("observer"), "agent_process_observation_failed"),
        (
            RuntimeError("process"),
            RuntimeError("observer"),
            "agent_process_execution_and_observation_failed",
        ),
    ),
)
def test_learning_process_terminal_activity_has_payload_free_failure_category(
    process_error,
    progress_error,
    expected: str,
) -> None:
    kind = production_docker._agent_process_terminal_activity_kind(
        process_error=process_error,
        progress_error=progress_error,
    )

    assert kind.value == expected


def test_gateway_observation_failure_stages_are_payload_free_untrusted_events() -> None:
    expected = (
        "agent_process_gateway_observer_loop_failed",
        "agent_process_gateway_observer_stop_unproven",
        "agent_process_gateway_final_drain_failed",
        "agent_process_session_projector_finish_failed",
    )

    for value in expected:
        kind = DiagnosticActivityKind(value)
        assert activity_source_for_kind(kind) is DiagnosticActivitySource.AGENT_PROCESS
        assert trusted_progress_kind_for_activity(kind) is None


def test_gateway_control_failure_subtypes_are_payload_free_untrusted_events() -> None:
    expected = (
        "agent_process_gateway_control_transport_timeout",
        "agent_process_gateway_control_transport_invocation_failed",
        "agent_process_gateway_control_transport_nonzero_exit",
        "agent_process_gateway_control_transport_unclassified",
        "agent_process_gateway_control_output_invalid",
        "agent_process_gateway_response_schema_invalid",
        "agent_process_gateway_progress_evidence_unsafe",
        "agent_process_gateway_progress_evidence_invalid",
        "agent_process_gateway_control_protocol_unclassified",
    )

    for value in expected:
        kind = DiagnosticActivityKind(value)
        assert activity_source_for_kind(kind) is DiagnosticActivitySource.AGENT_PROCESS
        assert trusted_progress_kind_for_activity(kind) is None


def test_gateway_model_failure_categories_are_payload_free_untrusted_events() -> None:
    expected = (
        "model_response_failed_authentication",
        "model_response_failed_rate_limited",
        "model_response_failed_client",
        "model_response_failed_server",
        "model_response_failed_upstream_transport",
        "model_response_failed_stream_incomplete",
        "model_response_failed_stream_incomplete_agent_closed",
        "model_response_failed_stream_incomplete_provider_error",
        "model_response_failed_stream_incomplete_provider_closed",
        "model_response_failed_stream_incomplete_unclassified",
        "model_response_failed_provider_stream",
        "model_response_failed_contract_incomplete",
        "model_response_transport_error_connection_reset",
        "model_response_transport_error_connection_timeout",
        "model_response_transport_error_connection_refused",
        "model_response_transport_error_network_unreachable",
        "model_response_transport_error_dns_failed",
        "model_response_transport_error_tls_failed",
        "model_response_transport_error_stream_premature_close",
        "model_response_transport_error_request_aborted",
        "model_response_transport_error_unclassified",
        "model_response_contract_incomplete_empty",
        "model_response_contract_incomplete_unrecognized",
        "model_response_failed_other",
    )

    for value in expected:
        kind = DiagnosticActivityKind(value)
        assert activity_source_for_kind(kind) is DiagnosticActivitySource.MODEL_GATEWAY
        assert trusted_progress_kind_for_activity(kind) is None


@pytest.mark.parametrize(
    ("error", "expected"),
    (
        (
            gateway_runtime.GatewayControlTransportError("private transport detail"),
            "agent_process_gateway_control_transport_failed",
        ),
        (
            gateway_runtime.GatewayControlProtocolError("private protocol detail"),
            "agent_process_gateway_control_protocol_failed",
        ),
        (
            gateway_runtime.GatewayAttemptActivationPoisoned(),
            "agent_process_gateway_activation_poisoned",
        ),
        (
            RuntimeError("private unexpected detail"),
            "agent_process_gateway_observation_unclassified_failed",
        ),
    ),
)
def test_gateway_progress_failure_reason_is_payload_free_untrusted_activity(
    error: BaseException,
    expected: str,
) -> None:
    kind = production_docker._gateway_progress_failure_activity_kind(error)

    assert kind.value == expected
    assert activity_source_for_kind(kind) is DiagnosticActivitySource.AGENT_PROCESS
    assert trusted_progress_kind_for_activity(kind) is None


def test_gateway_progress_failure_records_only_first_payload_free_stage() -> None:
    observed = []
    first = RuntimeError("private first failure")
    later = RuntimeError("private later failure")
    lease = object.__new__(production_docker._ProductionGatewayAgentPhaseLease)
    lease._progress_failure_lock = threading.Lock()
    lease._progress_error = None
    lease._publish_agent_process_activity = lambda kind: observed.append(kind) or True

    assert lease._record_progress_failure(
        first,
        DiagnosticActivityKind.AGENT_PROCESS_GATEWAY_OBSERVER_LOOP_FAILED,
    )
    assert not lease._record_progress_failure(
        later,
        DiagnosticActivityKind.AGENT_PROCESS_GATEWAY_FINAL_DRAIN_FAILED,
    )
    assert lease._progress_error is first
    assert observed == [
        DiagnosticActivityKind.AGENT_PROCESS_GATEWAY_OBSERVER_LOOP_FAILED,
        DiagnosticActivityKind.AGENT_PROCESS_GATEWAY_OBSERVATION_UNCLASSIFIED_FAILED,
    ]


def test_gateway_protocol_failure_records_safe_detail_before_aggregate_reason() -> None:
    observed = []
    error = gateway_runtime.GatewayControlProtocolError(
        "private protocol detail",
        failure_kind=(
            gateway_runtime.GatewayControlProtocolFailureKind.PROGRESS_EVIDENCE_UNSAFE
        ),
    )
    lease = object.__new__(production_docker._ProductionGatewayAgentPhaseLease)
    lease._progress_failure_lock = threading.Lock()
    lease._progress_error = None
    lease._publish_agent_process_activity = lambda kind: observed.append(kind) or True

    assert lease._record_progress_failure(
        error,
        DiagnosticActivityKind.AGENT_PROCESS_GATEWAY_OBSERVER_LOOP_FAILED,
    )
    assert observed == [
        DiagnosticActivityKind.AGENT_PROCESS_GATEWAY_OBSERVER_LOOP_FAILED,
        DiagnosticActivityKind.AGENT_PROCESS_GATEWAY_PROGRESS_EVIDENCE_UNSAFE,
        DiagnosticActivityKind.AGENT_PROCESS_GATEWAY_CONTROL_PROTOCOL_FAILED,
    ]


def test_gateway_activity_sink_failure_is_classified_without_its_payload() -> None:
    class Sink:
        def observe_activity(self, *_args, **_kwargs):
            raise RuntimeError("private sink failure")

    lease = object.__new__(production_docker._ProductionGatewayAgentPhaseLease)
    lease._diagnostic_event_sink = Sink()
    lease._gateway_activity_lock = threading.Lock()
    lease._model_request_admitted_count = 0

    with pytest.raises(production_docker._GatewayProgressActivityProjectionFailed) as raised:
        lease._publish_gateway_activity(
            DiagnosticActivityKind.MODEL_RESPONSE_COMPLETED,
            source_sequence_number=1,
            gateway_request_sequence_number=1,
        )

    kind = production_docker._gateway_progress_failure_activity_kind(raised.value)
    assert kind is (DiagnosticActivityKind.AGENT_PROCESS_GATEWAY_ACTIVITY_PROJECTION_FAILED)
    assert "private" not in str(raised.value)


def test_gateway_progress_read_retries_only_bounded_transport_failures() -> None:
    transport_error_type = getattr(gateway_runtime, "GatewayControlTransportError", None)
    assert transport_error_type is not None
    calls = 0
    observed = []
    control_timeouts = []

    class Runtime:
        def observe_attempt_progress(self, **arguments):
            nonlocal calls
            calls += 1
            control_timeouts.append(arguments["control_timeout_seconds"])
            if calls < 3:
                raise transport_error_type(
                    "private transport detail",
                    failure_kind=gateway_runtime.GatewayControlTransportFailureKind.TIMEOUT,
                )
            return SimpleNamespace(events=(), latest_sequence_number=0)

    lease = object.__new__(production_docker._ProductionGatewayAgentPhaseLease)
    lease._gateway_runtime = Runtime()
    lease._activation = SimpleNamespace(
        grant=SimpleNamespace(grant_id="grant-1"),
        agent_deadline_monotonic=20.0,
    )
    lease._progress_cursor = 0
    lease._monotonic_clock = lambda: 10.0
    lease._publish_agent_process_activity = lambda kind: observed.append(kind) or True

    assert lease._observe_gateway_progress_once_with_transport_retry() is True
    assert calls == 3
    assert control_timeouts == [30.0, 30.0, 30.0]
    assert observed == [
        DiagnosticActivityKind.AGENT_PROCESS_GATEWAY_CONTROL_TRANSPORT_TIMEOUT,
        DiagnosticActivityKind.AGENT_PROCESS_GATEWAY_CONTROL_TRANSPORT_TIMEOUT,
    ]


def test_gateway_progress_retry_stops_after_current_call_when_observer_stops() -> None:
    stop_signal = threading.Event()
    calls = 0
    observed = []

    class Runtime:
        def observe_attempt_progress(self, **arguments):
            nonlocal calls
            calls += 1
            stop_signal.set()
            raise gateway_runtime.GatewayControlTransportError(
                "private transport detail",
                failure_kind=gateway_runtime.GatewayControlTransportFailureKind.TIMEOUT,
            )

    lease = object.__new__(production_docker._ProductionGatewayAgentPhaseLease)
    lease._gateway_runtime = Runtime()
    lease._activation = SimpleNamespace(
        grant=SimpleNamespace(grant_id="grant-1"),
        agent_deadline_monotonic=20.0,
    )
    lease._progress_cursor = 0
    lease._monotonic_clock = lambda: 10.0
    lease._publish_agent_process_activity = lambda kind: observed.append(kind) or True

    assert (
        lease._observe_gateway_progress_once_with_transport_retry(
            stop_signal=stop_signal,
        )
        is False
    )
    assert calls == 1
    assert observed == [
        DiagnosticActivityKind.AGENT_PROCESS_GATEWAY_CONTROL_TRANSPORT_TIMEOUT,
    ]


@pytest.mark.parametrize(
    ("error_factory", "clock", "expected_calls"),
    (
        (
            lambda: gateway_runtime.GatewayControlProtocolError("private evidence detail"),
            lambda: 10.0,
            1,
        ),
        (
            lambda: gateway_runtime.GatewayControlTransportError("private transport detail"),
            lambda: 10.0,
            3,
        ),
        (
            lambda: gateway_runtime.GatewayControlTransportError("private deadline detail"),
            lambda: 20.0,
            1,
        ),
    ),
)
def test_gateway_progress_read_fails_closed_outside_bounded_transport_retry(
    error_factory,
    clock,
    expected_calls: int,
) -> None:
    calls = 0

    class Runtime:
        def observe_attempt_progress(self, **arguments):
            nonlocal calls
            calls += 1
            raise error_factory()

    lease = object.__new__(production_docker._ProductionGatewayAgentPhaseLease)
    lease._gateway_runtime = Runtime()
    lease._activation = SimpleNamespace(
        grant=SimpleNamespace(grant_id="grant-1"),
        agent_deadline_monotonic=20.0,
    )
    lease._progress_cursor = 0
    lease._monotonic_clock = clock

    with pytest.raises(gateway_runtime.GatewayControlProtocolError):
        lease._observe_gateway_progress_once_with_transport_retry()
    assert calls == expected_calls


def test_learning_process_terminal_activity_distinguishes_bounded_resource_stops() -> None:
    empty_sha256 = hashlib.sha256(b"").hexdigest()
    output_evidence = AgentProcessOutputEvidence(
        output_limit_bytes=1,
        stdout=AgentProcessStreamCaptureEvidence(1, 0, empty_sha256, True),
        stderr=AgentProcessStreamCaptureEvidence(0, 0, empty_sha256, False),
        output_limit_exceeded=True,
        termination_requested=True,
        process_reaped=True,
        streams_drained=True,
        process_group_quiescent=True,
    )
    output_limit = AgentProcessOutputLimitExceeded(
        "private output detail",
        partial_stdout="private stdout",
        partial_stderr="private stderr",
        output_evidence=output_evidence,
    )
    deadline = AgentProcessDeadlineExceeded(
        "private deadline detail",
        partial_stdout="private stdout",
    )

    assert (
        production_docker._agent_process_terminal_activity_kind(
            process_error=output_limit,
            progress_error=None,
        ).value
        == "agent_process_output_limit_exceeded"
    )
    assert (
        production_docker._agent_process_terminal_activity_kind(
            process_error=deadline,
            progress_error=None,
        ).value
        == "agent_process_deadline_exceeded"
    )


@pytest.mark.parametrize(
    ("exit_code", "expected"),
    (
        (0, "agent_process_exit_zero_observed"),
        (1, "agent_process_exit_nonzero_observed"),
        (137, "agent_process_exit_nonzero_observed"),
    ),
)
def test_learning_process_exit_class_is_payload_free(
    exit_code: int,
    expected: str,
) -> None:
    kind = production_docker._agent_process_exit_activity_kind(exit_code=exit_code)

    assert kind.value == expected


def test_gateway_progress_observer_shutdown_uses_bounded_independent_close_grace() -> None:
    """A slow bounded control read may finish within the separate close plane."""

    class Observer:
        def __init__(self) -> None:
            self.join_timeout = None

        def join(self, timeout=None) -> None:
            self.join_timeout = timeout

        def is_alive(self) -> bool:
            return self.join_timeout is None or self.join_timeout < 7.0

    observer = Observer()

    stopped = production_docker._stop_gateway_progress_observer(
        observer,
        stop_signal=threading.Event(),
        agent_deadline_monotonic=17.0,
        monotonic_clock=lambda: 10.0,
    )

    assert stopped is True
    assert observer.join_timeout == pytest.approx(30.2)
    assert observer.join_timeout < 120.0


def test_gateway_progress_observer_can_stop_just_after_agent_deadline() -> None:
    """An expired work clock must not collapse the independent close grace to zero."""

    stop_signal = threading.Event()

    def stop_after_observing_signal() -> None:
        assert stop_signal.wait(1.0)
        threading.Event().wait(0.05)

    observer = threading.Thread(target=stop_after_observing_signal, daemon=True)
    observer.start()
    try:
        stopped = production_docker._stop_gateway_progress_observer(
            observer,
            stop_signal=stop_signal,
            agent_deadline_monotonic=10.0,
            monotonic_clock=lambda: 10.0,
        )

        assert stopped is True
    finally:
        stop_signal.set()
        observer.join(1.0)


def test_learning_gateway_bridge_proves_exact_model_request_limit_exhaustion() -> None:
    observed = []

    class Sink:
        def observe_activity(self, kind, *, source_sequence_number, gateway_request_sequence_number):
            observed.append((kind, source_sequence_number, gateway_request_sequence_number))
            return True

    lease = object.__new__(production_docker._ProductionGatewayAgentPhaseLease)
    lease._diagnostic_event_sink = Sink()
    lease._profile = SimpleNamespace(
        attempt_gateway_policy=SimpleNamespace(
            model=SimpleNamespace(max_provider_requests_per_attempt=2)
        )
    )
    lease._gateway_activity_lock = threading.Lock()
    lease._model_request_admitted_count = 0

    assert lease.model_request_limit_exhausted is False
    lease._publish_gateway_activity(
        DiagnosticActivityKind.MODEL_REQUEST_ADMITTED,
        source_sequence_number=1,
        gateway_request_sequence_number=1,
    )
    assert lease.model_request_limit_exhausted is False
    lease._publish_gateway_activity(
        DiagnosticActivityKind.MODEL_REQUEST_ADMITTED,
        source_sequence_number=2,
        gateway_request_sequence_number=2,
    )

    assert lease.model_request_limit_exhausted is True
    assert observed == [
        (DiagnosticActivityKind.MODEL_REQUEST_ADMITTED, 1, 1),
        (DiagnosticActivityKind.MODEL_REQUEST_ADMITTED, 2, 2),
    ]


def test_learning_production_agent_jsonl_has_bounded_coding_workload_headroom() -> None:
    assert (
        production_docker.LEARNING_PRODUCTION_AGENT_PROCESS_OUTPUT_LIMIT_BYTES == 64 * 1024 * 1024
    )


def test_learning_session_jsonl_is_projected_to_payload_free_untrusted_activity() -> None:
    canary = "PRIVATE_SESSION_CONTENT_MUST_NOT_CROSS"
    observed = []

    class Sink:
        def observe_activity(self, kind, *, source_sequence_number):
            observed.append((kind, source_sequence_number))
            return True

    lease = object.__new__(production_docker._ProductionGatewayAgentPhaseLease)
    lease._diagnostic_event_sink = Sink()
    projector = AgentSessionJsonlProjector(
        protocol=AgentSessionProtocol.CODEX_JSONL,
        observer=lease._publish_agent_session_projection,
    )

    projector.observe_stdout_chunk(
        (
            json.dumps({"type": "thread.started", "thread_id": canary})
            + "\n"
            + json.dumps(
                {
                    "type": "item.completed",
                    "item": {
                        "type": "command_execution",
                        "id": canary,
                        "output": canary,
                    },
                }
            )
            + "\n"
            + json.dumps({"type": "turn.completed", "private": canary})
            + "\n"
        ).encode()
    )
    projector.finish()

    assert observed == [
        (DiagnosticActivityKind.AGENT_SESSION_INITIALIZED, 1),
        (DiagnosticActivityKind.AGENT_SESSION_TOOL_ITEM_COMPLETED, 2),
        (DiagnosticActivityKind.AGENT_SESSION_TURN_COMPLETED, 3),
    ]
    assert canary not in repr(observed)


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
    assert raised.value.safe_reason_code == "tool_or_hook_admission_failed"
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
    assert raised.value.safe_reason_code == "credential_source_not_ready"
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
    assert raised.value.safe_reason_code == "gateway_deployment_cleanup_unproven"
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
    assert raised.value.safe_reason_code == "gateway_deployment_failed"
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


@pytest.mark.parametrize(
    ("failing_stage", "expected_reason"),
    (
        (
            "active_container",
            AgentPhaseCloseFailureReason.ACTIVE_AGENT_CONTAINER_UNAVAILABLE,
        ),
        (
            "process_count",
            AgentPhaseCloseFailureReason.AGENT_PROCESS_COUNT_OBSERVATION_FAILED,
        ),
        (
            "process_stop",
            AgentPhaseCloseFailureReason.AGENT_PROCESS_STOP_FAILED,
        ),
        (
            "credential_rotation",
            AgentPhaseCloseFailureReason.CREDENTIAL_ROTATION_REGISTRATION_FAILED,
        ),
        (
            "tool_mediator",
            AgentPhaseCloseFailureReason.TOOL_MEDIATOR_QUIESCENCE_FAILED,
        ),
        (
            "hook_dispatch",
            AgentPhaseCloseFailureReason.HOOK_DISPATCH_QUIESCENCE_FAILED,
        ),
    ),
)
def test_agent_stop_boundary_projects_exact_payload_free_suboperation_reason(
    failing_stage: str,
    expected_reason: AgentPhaseCloseFailureReason,
) -> None:
    calls: list[str] = []

    def stage(name: str, result):
        calls.append(name)
        if name == failing_stage:
            raise RuntimeError("private diagnostic detail")
        return result

    with pytest.raises(AgentPhaseCloseDiagnosedFailure) as captured:
        production_docker._stop_agent_phase_processes(
            attempt_id="attempt-1",
            remaining_seconds=30.0,
            monotonic_clock=lambda: 10.0,
            resolve_active_container=lambda: stage("active_container", "container-1"),
            observe_process_count=lambda remaining: stage("process_count", 1),
            stop_processes=lambda deadline, container_id: stage("process_stop", None),
            register_credential_rotation=lambda attempt_id, deadline: stage(
                "credential_rotation",
                object(),
            ),
            quiesce_tool_mediator=lambda deadline: stage("tool_mediator", None),
            quiesce_hook_dispatch=lambda deadline: stage("hook_dispatch", None),
        )

    assert captured.value.reason is expected_reason
    assert "private diagnostic detail" not in str(captured.value)


@pytest.mark.parametrize(
    ("provider", "probe_effort_value"),
    ((AgentProvider.CODEX, None), (AgentProvider.CLAUDE_CODE, None),
     (AgentProvider.CODEX, "low"), (AgentProvider.CODEX, "medium"),
     (AgentProvider.CODEX, "high"), (AgentProvider.CODEX, "max"),
     (AgentProvider.CODEX, "sol61-medium"), (AgentProvider.CODEX, "sol61-high"),
     (AgentProvider.CODEX, "sol61-xhigh"),
     # Fake shared phase/argv boundary only: this does not qualify a native image/client or capture.
     (AgentProvider.CODEX, "sol61-xhigh-cli01591"),
     (AgentProvider.CODEX, "sol61-max-cli01591"),
     (AgentProvider.CODEX, "astra-max-cli01591"),
     (AgentProvider.CODEX, "terra-medium-cli01591"),
     (AgentProvider.CODEX, "pinned-medium-context01441"),
     (AgentProvider.CODEX, "pinned-high-context01441"),
     (AgentProvider.CODEX, "pinned-xhigh-context01441"),
     (AgentProvider.CLAUDE_CODE, "low"), (AgentProvider.CLAUDE_CODE, "medium")),
)
@pytest.mark.parametrize("pause_requested", (False, True))
def test_declared_gateway_learning_session_switches_to_readonly_capture_container(
    tmp_path: Path,
    provider: AgentProvider,
    probe_effort_value: str | None,
    pause_requested: bool,
) -> None:
    from agent_memory_lab.models.learning_protocol import LearningPhaseEffort
    from tests.unit.test_production_gateway_runtime import FakeGatewayControlRunner

    class Runner(FakeGatewayControlRunner):
        def __init__(self) -> None:
            super().__init__()
            self.labels: dict[str, dict[str, str]] = {}
            self.codex_seccomp_path_during_create: Path | None = None
            self.agent_container_ids: list[str] = []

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
                "schema_version": "agent-memory-lab.declared-gateway-control/v2",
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
                        else diagnostic_profile.oauth_bootstrap_gateway_policy.canonical_sha256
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
            if arguments[1:3] == ("volume", "create"):
                self.calls.append((arguments, timeout))
                return subprocess.CompletedProcess(arguments, 0, arguments[-1] + "\n", "")
            if arguments[1:3] == ("volume", "rm"):
                self.calls.append((arguments, timeout))
                self.removed_resources.add(arguments[-1])
                return subprocess.CompletedProcess(arguments, 0, arguments[-1] + "\n", "")
            if arguments[1:3] == ("volume", "inspect"):
                self.calls.append((arguments, timeout))
                missing = arguments[-1] in self.removed_resources
                return subprocess.CompletedProcess(
                    arguments,
                    1 if missing else 0,
                    "[]\n" if missing else "",
                    "Error: no such volume" if missing else "",
                )
            if (
                provider is AgentProvider.CODEX
                and arguments[1] == "create"
                and "agent-memory-lab.resource-role=agent" in arguments
                and len(self.agent_container_ids) < 2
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
            if arguments[1] == "create" and "agent-memory-lab.resource-role=agent" in arguments:
                self.calls.append((arguments, timeout))
                container_id = ("b" if not self.agent_container_ids else "c") * 64
                self.agent_container_ids.append(container_id)
                return subprocess.CompletedProcess(
                    arguments,
                    0,
                    container_id + "\n",
                    "",
                )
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

    diagnostic_profile = _gateway_profile(
        tmp_path,
        provider=provider,
        learning_phase=LearningWorkPhase.DIAGNOSTIC,
    )
    capture_profile = _gateway_profile(
        tmp_path,
        provider=provider,
        learning_phase=LearningWorkPhase.CAPTURE,
    )
    if provider is AgentProvider.CODEX and probe_effort_value in ("high", "max", "sol61-medium", "sol61-high", "sol61-xhigh", "sol61-xhigh-cli01591", "sol61-max-cli01591", "astra-max-cli01591", "pinned-medium-context01441", "pinned-high-context01441", "pinned-xhigh-context01441", "terra-medium-cli01591"):
        from tests.unit.test_rsi_memory_profiles import _base
        from tools.rsi_memory_study.profiles import build_rsi_profile
        from agent_memory_lab.experiment_orchestrator.learning_production_runtime import (
            build_learning_gateway_phase_profiles,
        )
        extended_id = ("codex-terra-medium-cli01591" if probe_effort_value == "terra-medium-cli01591"
                       else "codex-pinned-xhigh-context01441" if probe_effort_value == "pinned-xhigh-context01441"
                       else "codex-pinned-high-context01441" if probe_effort_value == "pinned-high-context01441"
                       else "codex-pinned-medium-context01441" if probe_effort_value == "pinned-medium-context01441"
                       else "codex-astra-max-cli01591" if probe_effort_value == "astra-max-cli01591"
                       else "codex-sol61-max-cli01591" if probe_effort_value == "sol61-max-cli01591"
                       else "codex-sol61-xhigh-cli01591" if probe_effort_value == "sol61-xhigh-cli01591"
                       else "codex-sol61-xhigh" if probe_effort_value == "sol61-xhigh"
                       else "codex-sol61-high" if probe_effort_value in ("sol61-high", "pinned-high-context01441", "pinned-xhigh-context01441")
                       else "codex-sol61-medium" if probe_effort_value in ("sol61-medium", "pinned-medium-context01441")
                       else "codex-astra-max" if probe_effort_value == "max" else "codex-astra-xhigh")
        extended = build_rsi_profile(_base(tmp_path, "codex-pinned-low"), extended_id)
        phases = build_learning_gateway_phase_profiles(extended.gateway_profile)
        diagnostic_profile, capture_profile = phases.diagnostic, phases.capture
    learning_profiles = LearningGatewayPhaseProfiles(
        diagnostic=diagnostic_profile,
        capture=capture_profile,
    )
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
        learning_gateway_profiles=learning_profiles,
        credential_materializer=_ReadyMaterializer(),
        credential_bootstrap_executor=_SafeBootstrapExecutor(diagnostic_profile),
        credential_rotation_registrar=rotation_registrar,
        register_secret_values=lambda _: None,
        register_owned_secret_values=secret_filter.register_owned_secret_values,
        secret_registry=secret_filter.credential_secret_registry_capability(),
    )

    task = execution.open_coding_task_environment(
        LearningOpenCodingTaskEnvironmentRequest(
            candidate_source=candidate,
            task_position=1,
            policy_resolution_id="policy-1",
            policies=_resolved_policies(),
            coding_task_id="task-1",
        )
    )

    plan = task._credential_materialization.plan
    project_rotation_registrar = _SafeRotationRegistrar()

    class LearningProjectCredentialController:
        def __init__(self) -> None:
            self.persisted_generation = 1
            self.active_target_ids: list[str] = []
            self.released = False

        def register_and_persist_attempt_rotation(
            self,
            *,
            attempt_id,
            observation_point,
            timeout_seconds,
            active_target,
        ):
            self.active_target_ids.append(active_target.agent_container_id)
            record = project_rotation_registrar.register_current_generation(
                plan=plan,
                secret_registrar=CredentialSecretRegistrar(
                    secret_filter.credential_secret_registry_capability(),
                    registration_context_sha256=(credential_registration_context_sha256(plan)),
                ),
                generation_id=f"{attempt_id}:oauth-rotation",
                observation_point=observation_point,
                timeout_seconds=timeout_seconds,
            )
            self.persisted_generation += 1
            location = (
                CODEX_PROJECT_OAUTH_KEYCHAIN_LOCATION
                if provider is AgentProvider.CODEX
                else CLAUDE_PROJECT_OAUTH_KEYCHAIN_LOCATION
            )
            return ProjectOAuthAttemptCredentialRotation(
                registration_record=record,
                writeback_commit=ProjectOAuthRotationCommitReceipt(
                    provider=provider,
                    location=location,
                    state=ProjectOAuthKeychainState.IN_USE,
                    generation=self.persisted_generation,
                    rotation_writeback_completed=True,
                ),
            )

        def release_after_materialization_destroyed(self, *, destruction_proven):
            assert destruction_proven is True
            self.released = True

        def abandon(self) -> None:
            pytest.fail("the healthy learning credential source must not be abandoned")

    learning_project_controller = LearningProjectCredentialController()
    task._project_oauth_credential_controller = learning_project_controller

    initial_create = next(
        call
        for call, _ in runner.calls
        if call[1] == "create" and "agent-memory-lab.resource-role=agent" in call
    )
    assert initial_create[initial_create.index("--network") + 1] == "1" * 64
    initial_mounts = tuple(
        initial_create[index + 1]
        for index, value in enumerate(initial_create[:-1])
        if value == "--mount"
    )
    assert (
        next(value for value in initial_mounts if "dst=/workspace" in value).endswith(",readonly")
        is False
    )
    home_mount = next(value for value in initial_mounts if "destination=/home/agent" in value)
    credential_mount = next(
        value for value in initial_mounts if "destination=/credential-store" in value
    )
    assert home_mount.startswith("type=volume,source=agent-memory-lab-learning-home-state-")
    assert credential_mount.startswith(
        "type=volume,source=agent-memory-lab-learning-credential-state-"
    )
    assert initial_create[initial_create.index("--cap-drop") + 1] == "ALL"
    assert tuple(
        initial_create[index + 1]
        for index, value in enumerate(initial_create[:-1])
        if value == "--cap-add"
    ) == ("CHOWN", "DAC_READ_SEARCH", "KILL", "SETGID", "SETUID")
    assert "--privileged" not in initial_create
    assert initial_create[initial_create.index("--user") + 1] == "10001:10001"

    def assert_provider_security(create: tuple[str, ...]) -> None:
        security_opts = tuple(
            create[index + 1]
            for index, value in enumerate(create[:-1])
            if value == "--security-opt"
        )
        if provider is AgentProvider.CLAUDE_CODE:
            assert security_opts == ("no-new-privileges",)
            assert "CLAUDE_CONFIG_DIR=/credential-store/.claude" in create
            assert "CLAUDE_SECURESTORAGE_CONFIG_DIR=/credential-store/.claude" in create
        else:
            assert runner.codex_seccomp_path_during_create is not None
            assert security_opts[0].startswith("seccomp=")
            assert security_opts[-1] == "no-new-privileges"
            assert "seccomp=unconfined" not in security_opts
            assert "CODEX_HOME=/credential-store/.codex" in create

    assert_provider_security(initial_create)
    policies = _resolved_policies()

    def phase_request(
        attempt_id: str,
        phase: LearningWorkPhase,
        pause_signal,
    ) -> ExternallySupervisedOpenAgentPhaseRequest:
        return ExternallySupervisedOpenAgentPhaseRequest(
            attempt_id=attempt_id,
            attempt_policy=policies.attempt_policy,
            phase_deadline_policy=policies.phase_deadline_policy,
            learning_phase=phase,
            pause_signal=pause_signal,
            probe_effort=(
                LearningPhaseEffort.HIGH
                if provider is AgentProvider.CODEX and probe_effort_value in ("sol61-xhigh", "sol61-xhigh-cli01591", "sol61-max-cli01591", "astra-max-cli01591")
                and phase is LearningWorkPhase.DIAGNOSTIC
                else LearningPhaseEffort.LOW
                if provider is AgentProvider.CODEX and probe_effort_value in ("sol61-xhigh", "sol61-xhigh-cli01591", "sol61-max-cli01591", "astra-max-cli01591")
                and phase is LearningWorkPhase.CAPTURE
                else LearningPhaseEffort.HIGH
                if provider is AgentProvider.CODEX and probe_effort_value in ("sol61-high", "pinned-high-context01441", "pinned-xhigh-context01441")
                and phase is LearningWorkPhase.DIAGNOSTIC
                else LearningPhaseEffort.LOW
                if provider is AgentProvider.CODEX and probe_effort_value in ("sol61-high", "pinned-high-context01441", "pinned-xhigh-context01441")
                and phase is LearningWorkPhase.CAPTURE
                else LearningPhaseEffort.MEDIUM
                if provider is AgentProvider.CODEX and probe_effort_value in ("sol61-medium", "pinned-medium-context01441", "terra-medium-cli01591")
                and phase is LearningWorkPhase.DIAGNOSTIC
                else LearningPhaseEffort.LOW
                if provider is AgentProvider.CODEX and probe_effort_value in ("sol61-medium", "pinned-medium-context01441", "terra-medium-cli01591")
                and phase is LearningWorkPhase.CAPTURE
                else LearningPhaseEffort.LOW
                if provider is AgentProvider.CODEX and probe_effort_value in ("high", "max")
                and phase is LearningWorkPhase.CAPTURE
                else LearningPhaseEffort.HIGH if provider is AgentProvider.CODEX and probe_effort_value == "max"
                else LearningPhaseEffort(probe_effort_value) if probe_effort_value is not None else None
            ),
        )

    def execute_valid_process(lease) -> None:
        if provider is AgentProvider.CODEX:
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
        else:
            lease.execute_agent_process(
                AgentProcessRequest(
                    arguments=("/usr/local/bin/claude", "--print", "--", "prompt"),
                )
            )

    if provider is AgentProvider.CODEX and probe_effort_value in ("high", "max"):
        for index, invalid in enumerate((None, LearningPhaseEffort.LOW, LearningPhaseEffort.MEDIUM)):
            before = len(runner.calls)
            invalid_request = phase_request("invalid-xhigh-" + str(index),
                LearningWorkPhase.DIAGNOSTIC, multiprocessing.get_context("fork").Event())
            invalid_request = replace(invalid_request, probe_effort=invalid)
            with pytest.raises(production_docker.DockerExecutionError, match="diagnostic high or capture low"):
                with task.agent_phase(invalid_request):
                    pytest.fail("an invalid xhigh phase must be rejected before activation")
            assert len(runner.calls) == before

    if provider is AgentProvider.CODEX and probe_effort_value in ("sol61-medium", "pinned-medium-context01441"):
        for index, invalid in enumerate((None, LearningPhaseEffort.LOW, LearningPhaseEffort.HIGH)):
            before_calls = len(runner.calls)
            before_processes = len(agent_process_calls)
            invalid_request = phase_request("invalid-sol61-diagnostic-" + str(index),
                LearningWorkPhase.DIAGNOSTIC, multiprocessing.get_context("fork").Event())
            invalid_request = replace(invalid_request, probe_effort=invalid)
            with pytest.raises(production_docker.DockerExecutionError,
                               match=("raw0.144.1 context phase" if probe_effort_value == "pinned-medium-context01441"
                                      else "diagnostic medium or capture low")):
                with task.agent_phase(invalid_request):
                    pytest.fail("an invalid Sol6.1 phase must be rejected before gateway activation")
            assert len(runner.calls) == before_calls
            assert len(agent_process_calls) == before_processes

    if provider is AgentProvider.CODEX and probe_effort_value in ("pinned-high-context01441", "pinned-xhigh-context01441"):
        invalid_pairs = ((LearningWorkPhase.DIAGNOSTIC, None),
            (LearningWorkPhase.DIAGNOSTIC, LearningPhaseEffort.LOW),
            (LearningWorkPhase.DIAGNOSTIC, LearningPhaseEffort.MEDIUM),
            (LearningWorkPhase.CAPTURE, LearningPhaseEffort.HIGH))
        for index, (invalid_phase, invalid_effort) in enumerate(invalid_pairs):
            before_calls, before_processes = len(runner.calls), len(agent_process_calls)
            invalid_request = replace(phase_request("invalid-context-high-" + str(index),
                invalid_phase, multiprocessing.get_context("fork").Event()), probe_effort=invalid_effort)
            with pytest.raises(production_docker.DockerExecutionError, match=(
                    "learning capture requires a completed diagnostic" if invalid_phase is LearningWorkPhase.CAPTURE
                    else "raw0.144.1 context phase")):
                with task.agent_phase(invalid_request):
                    pytest.fail("invalid HIGH context reached gateway activation")
            assert len(runner.calls) == before_calls and len(agent_process_calls) == before_processes

    if provider is AgentProvider.CODEX and probe_effort_value == "pinned-medium-context01441":
        before_calls, before_processes = len(runner.calls), len(agent_process_calls)
        premature_capture = replace(phase_request("invalid-context-premature-capture",
            LearningWorkPhase.CAPTURE, multiprocessing.get_context("fork").Event()),
            probe_effort=LearningPhaseEffort.HIGH)
        with pytest.raises(production_docker.DockerExecutionError,
                           match="learning capture requires a completed diagnostic"):
            with task.agent_phase(premature_capture):
                pytest.fail("context capture bypassed lifecycle guard")
        assert len(runner.calls) == before_calls and len(agent_process_calls) == before_processes

    if provider is AgentProvider.CODEX and probe_effort_value in ("sol61-high", "sol61-xhigh", "sol61-xhigh-cli01591", "sol61-max-cli01591", "astra-max-cli01591"):
        invalid_pairs = (
            (LearningWorkPhase.DIAGNOSTIC, None),
            (LearningWorkPhase.DIAGNOSTIC, LearningPhaseEffort.LOW),
            (LearningWorkPhase.DIAGNOSTIC, LearningPhaseEffort.MEDIUM),
        )
        if probe_effort_value in ("sol61-xhigh-cli01591", "sol61-max-cli01591", "astra-max-cli01591"):
            invalid_pairs += ((LearningWorkPhase.CAPTURE, LearningPhaseEffort.HIGH),)
        for index, (invalid_phase, invalid_effort) in enumerate(invalid_pairs):
            before_calls, before_processes = len(runner.calls), len(agent_process_calls)
            invalid_request = phase_request("invalid-sol61-high-" + str(index),
                invalid_phase, multiprocessing.get_context("fork").Event())
            invalid_request = replace(invalid_request, probe_effort=invalid_effort)
            expected_error = (
                "learning capture requires a completed diagnostic"
                if invalid_phase is LearningWorkPhase.CAPTURE
                else "diagnostic high or capture low"
            )
            with pytest.raises(production_docker.DockerExecutionError,
                               match=expected_error):
                with task.agent_phase(invalid_request):
                    pytest.fail("invalid Sol6.1 HIGH phase reached gateway activation")
            assert len(runner.calls) == before_calls
            assert len(agent_process_calls) == before_processes

    if provider is AgentProvider.CODEX and probe_effort_value == "astra-max-cli01591":
        before_calls, before_processes = len(runner.calls), len(agent_process_calls)
        with pytest.raises(production_docker.DockerExecutionError, match="diagnostic high or capture low"):
            with task.agent_phase(OpenAgentPhaseRequest(
                attempt_id="invalid-astra-absent-phase",
                attempt_policy=policies.attempt_policy,
                phase_deadline_policy=policies.phase_deadline_policy,
            )):
                pytest.fail("an absent Astra client phase reached gateway activation")
        assert len(runner.calls) == before_calls
        assert len(agent_process_calls) == before_processes

    if provider is AgentProvider.CODEX and probe_effort_value == "terra-medium-cli01591":
        for index, invalid in enumerate((None, LearningPhaseEffort.LOW, LearningPhaseEffort.HIGH)):
            before_calls, before_processes = len(runner.calls), len(agent_process_calls)
            invalid_request = replace(phase_request("invalid-terra-diagnostic-" + str(index),
                LearningWorkPhase.DIAGNOSTIC, multiprocessing.get_context("fork").Event()),
                probe_effort=invalid)
            with pytest.raises(production_docker.DockerExecutionError, match="Terra medium phase"):
                with task.agent_phase(invalid_request):
                    pytest.fail("invalid Terra effort reached gateway activation")
            assert len(runner.calls) == before_calls and len(agent_process_calls) == before_processes
        before_calls, before_processes = len(runner.calls), len(agent_process_calls)
        with pytest.raises(production_docker.DockerExecutionError, match="Terra medium phase"):
            with task.agent_phase(OpenAgentPhaseRequest(attempt_id="invalid-terra-absent-phase",
                attempt_policy=policies.attempt_policy, phase_deadline_policy=policies.phase_deadline_policy)):
                pytest.fail("absent Terra phase reached gateway activation")
        assert len(runner.calls) == before_calls and len(agent_process_calls) == before_processes

    diagnostic_pause = multiprocessing.get_context("fork").Event()
    with task.agent_phase(
        phase_request(
            "diagnostic-1",
            LearningWorkPhase.DIAGNOSTIC,
            diagnostic_pause,
        )
    ) as diagnostic_lease:
        execute_valid_process(diagnostic_lease)
    assert diagnostic_lease.evidence.exit_reason is AgentPhaseExitReason.NORMAL

    if provider is AgentProvider.CODEX and probe_effort_value == "terra-medium-cli01591":
        # Exercise the actual production transport guard directly. The outer
        # lifecycle allocates capture resources first; this check claims only
        # rejection before attempt activation. Backend NONE execution separately
        # rejects capture/source scope before opening the workspace.
        for index, invalid in enumerate((LearningPhaseEffort.LOW, LearningPhaseEffort.HIGH)):
            before_calls, before_processes = len(runner.calls), len(agent_process_calls)
            invalid_request = replace(phase_request("invalid-terra-capture-" + str(index),
                LearningWorkPhase.CAPTURE, multiprocessing.get_context("fork").Event()),
                probe_effort=invalid)
            with pytest.raises(production_docker.DockerExecutionError, match="Terra medium phase"):
                task._open_agent_phase_transport(request=invalid_request,
                    resolved_agent_timeout=policies.attempt_policy.agent_phase_timeout_seconds,
                    resolved_close_timeout=policies.phase_deadline_policy.agent_phase_close_timeout_seconds)
            assert len(runner.calls) == before_calls and len(agent_process_calls) == before_processes
        # The public lifecycle may create a read-only capture container before
        # entering the finite transport guard. Verify rejection and cleanup;
        # preparatory Docker calls are allowed and are not activation evidence.
        activations_before = runner.commands.count("activate")
        processes_before = len(agent_process_calls)
        containers_before = len(runner.agent_container_ids)
        calls_before_public_capture = len(runner.calls)
        public_capture = replace(phase_request("invalid-terra-public-capture-low",
            LearningWorkPhase.CAPTURE, multiprocessing.get_context("fork").Event()),
            probe_effort=LearningPhaseEffort.LOW)
        with pytest.raises(production_docker.DockerExecutionError, match="Terra medium phase"):
            with task.agent_phase(public_capture):
                pytest.fail("public Terra capture reached native execution")
        assert runner.commands.count("activate") == activations_before
        assert len(agent_process_calls) == processes_before
        assert len(runner.agent_container_ids) == containers_before + 1
        capture_creates = [
            arguments
            for arguments, _timeout in runner.calls[calls_before_public_capture:]
            if arguments[1] == "create"
            and "agent-memory-lab.resource-role=agent" in arguments
        ]
        assert len(capture_creates) == 1
        capture_name = capture_creates[0][capture_creates[0].index("--name") + 1]
        assert capture_name in runner.removed_resources
        assert any(
            arguments == ("docker", "rm", "-f", capture_name)
            for arguments, _timeout in runner.calls[calls_before_public_capture:]
        )
        capture_workspace = task.last_learning_capture_workspace_evidence
        assert capture_workspace.candidate_bind_read_only is True
        assert capture_workspace.capture_container_removed is True
        assert capture_workspace.capture_container_id_sha256 == hashlib.sha256(
            capture_name.encode("utf-8")
        ).hexdigest()

        assert len(agent_process_calls) == 1
        invocation = agent_process_calls[0]
        native = invocation[invocation.index("/usr/local/bin/codex"):]
        head = native[:native.index("--")]
        assert head.count("--model") == 1 and head[head.index("--model") + 1] == "gpt-6.1-terra"
        assert head.count('model_reasoning_effort="medium"') == 1
        assert native[-2:] == ("--", "prompt")
        assert len(project_rotation_registrar.records) == 1

        def finalize_terra_in_supervised_close() -> bool:
            with task.finalization_phase(OpenFinalizationPhaseRequest(
                coding_task_id="task-1", task_position=1,
                policy_resolution_id="policy-1", policies=policies)) as finalization_lease:
                finalization_lease.quiesce()
            return True

        finalization = LearningOperationSupervisor().supervise(
            ProductionLearningSessionCloseOperation(
                close_session=finalize_terra_in_supervised_close,
                cancel_session=lambda: True,
                stop_session=lambda timeout_seconds: timeout_seconds > 0,
                session_quiescent=lambda: True),
            phase=LearningOperationPhase.SESSION_CLOSE,
            absolute_timeout_seconds=policies.phase_deadline_policy.finalization_timeout_seconds,
            control_operation_timeout_seconds=0.5,
            stop_lifecycle_evidence_id="learning-finalization-background-thread")
        assert type(finalization) is LearningOperationCompleted and finalization.value is True
        assert task.close().close_evidence.environment_closed is True
        assert learning_project_controller.released is True
        return

    capture_pause = multiprocessing.get_context("fork").Event()
    if pause_requested:
        capture_pause.set()
        with pytest.raises(AgentPhasePauseRequested) as raised:
            with task.agent_phase(
                phase_request("capture-1", LearningWorkPhase.CAPTURE, capture_pause)
            ):
                pytest.fail("an already-requested pause must close before yielding")
        capture_evidence = raised.value.evidence
    else:
        with task.agent_phase(
            phase_request("capture-1", LearningWorkPhase.CAPTURE, capture_pause)
        ) as capture_lease:
            execute_valid_process(capture_lease)
        capture_evidence = capture_lease.evidence

    agent_creates = tuple(
        call
        for call, _ in runner.calls
        if call[1] == "create" and "agent-memory-lab.resource-role=agent" in call
    )
    assert len(agent_creates) == 2
    capture_create = agent_creates[1]
    capture_mounts = tuple(
        capture_create[index + 1]
        for index, value in enumerate(capture_create[:-1])
        if value == "--mount"
    )
    assert next(value for value in capture_mounts if "dst=/workspace" in value).endswith(
        ",readonly"
    )
    assert home_mount in capture_mounts
    assert credential_mount in capture_mounts
    assert capture_create[capture_create.index("--network") + 1] == "1" * 64
    assert_provider_security(capture_create)

    assert len(agent_process_calls) == (1 if pause_requested else 2)
    expected_efforts = (
        (probe_effort_value or "medium",)
        if pause_requested
        else (probe_effort_value or "medium", probe_effort_value or "low")
    )
    if provider is AgentProvider.CODEX and probe_effort_value in ("high", "max"):
        provider_effort = "max" if probe_effort_value == "max" else "xhigh"
        expected_efforts = (provider_effort,) if pause_requested else (provider_effort, "low")
    if provider is AgentProvider.CODEX and probe_effort_value in ("sol61-medium", "pinned-medium-context01441"):
        expected_efforts = ("medium",) if pause_requested else ("medium", "low")
    if provider is AgentProvider.CODEX and probe_effort_value in ("sol61-high", "pinned-high-context01441", "pinned-xhigh-context01441"):
        expected_efforts = ("high",) if pause_requested else ("high", "low")
    if provider is AgentProvider.CODEX and probe_effort_value in ("sol61-xhigh", "sol61-xhigh-cli01591"):
        expected_efforts = ("xhigh",) if pause_requested else ("xhigh", "low")
    if provider is AgentProvider.CODEX and probe_effort_value in ("sol61-max-cli01591", "astra-max-cli01591"):
        expected_efforts = ("max",) if pause_requested else ("max", "low")
    if provider is AgentProvider.CODEX and probe_effort_value == "pinned-xhigh-context01441":
        # Regression for the separate late neutral-HIGH versus actual-xhigh guard.
        expected_efforts = ("xhigh",) if pause_requested else ("xhigh", "low")
    for invocation, effort in zip(agent_process_calls, expected_efforts, strict=True):
        executable = (
            "/usr/local/bin/codex" if provider is AgentProvider.CODEX else "/usr/local/bin/claude"
        )
        index = invocation.index(executable)
        if provider is AgentProvider.CODEX:
            assert f'model_reasoning_effort="{effort}"' in invocation[index:]
            if probe_effort_value in ("pinned-medium-context01441", "pinned-high-context01441", "pinned-xhigh-context01441"):
                native_head = invocation[index:invocation.index("--", index)]
                assert native_head.count("--model") == 1
                assert native_head[native_head.index("--model") + 1] == "gpt-5.6-sol"
                assert native_head.count(f'model_reasoning_effort="{effort}"') == 1
                assert invocation[-2:] == ("--", "prompt")
            if probe_effort_value in ("sol61-medium", "sol61-high", "sol61-xhigh", "sol61-xhigh-cli01591", "sol61-max-cli01591", "astra-max-cli01591"):
                cli_arguments = invocation[index:]
                head = cli_arguments[:cli_arguments.index("--")]
                assert head.count("--model") == 1
                assert head[head.index("--model") + 1] == (
                    "gpt-6-astra" if probe_effort_value == "astra-max-cli01591" else "gpt-6.1-sol")
                assert head.count(f'model_reasoning_effort="{effort}"') == 1
                assert cli_arguments[-2:] == ("--", "prompt")
        else:
            assert invocation[index + 1 : index + 3] == ("--effort", effort)

    assert len(project_rotation_registrar.records) == 2
    assert tuple(
        record.secret_registration.generation_id for record in project_rotation_registrar.records
    ) == ("diagnostic-1:oauth-rotation", "capture-1:oauth-rotation")
    assert learning_project_controller.active_target_ids == [
        create[create.index("--name") + 1] for create in agent_creates
    ]
    assert capture_evidence.exit_reason is (
        AgentPhaseExitReason.EXCEPTION if pause_requested else AgentPhaseExitReason.NORMAL
    )
    workspace_evidence = task.last_learning_capture_workspace_evidence
    assert workspace_evidence.candidate_bind_read_only is True
    assert workspace_evidence.capture_container_removed is True
    credential_volume = next(
        part.removeprefix("source=")
        for part in credential_mount.split(",")
        if part.startswith("source=")
    )

    def finalize_in_supervised_close() -> bool:
        with task.finalization_phase(
            OpenFinalizationPhaseRequest(
                coding_task_id="task-1",
                task_position=1,
                policy_resolution_id="policy-1",
                policies=policies,
            )
        ) as finalization_lease:
            finalization_lease.quiesce()
        return True

    finalization = LearningOperationSupervisor().supervise(
        ProductionLearningSessionCloseOperation(
            close_session=finalize_in_supervised_close,
            cancel_session=lambda: True,
            stop_session=lambda timeout_seconds: timeout_seconds > 0,
            session_quiescent=lambda: True,
        ),
        phase=LearningOperationPhase.SESSION_CLOSE,
        absolute_timeout_seconds=(policies.phase_deadline_policy.finalization_timeout_seconds),
        control_operation_timeout_seconds=0.5,
        stop_lifecycle_evidence_id="learning-finalization-background-thread",
    )
    assert type(finalization) is LearningOperationCompleted
    assert finalization.value is True

    assert task.close().close_evidence.environment_closed is True
    assert learning_project_controller.released is True
    assert any(
        call[:4] == ("docker", "volume", "rm", "--force") and call[-1] == credential_volume
        for call, _timeout in runner.calls
    )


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
