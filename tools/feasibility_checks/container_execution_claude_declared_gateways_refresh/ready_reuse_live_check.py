"""Explicit Claude v5 live gate using only a pre-enrolled project OAuth source."""

from __future__ import annotations

import json
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit
from uuid import uuid4

from agent_memory_lab.authentication import (
    AgentProvider,
    CodingTaskGatewayIdentity,
    ContainerCredentialStoreTarget,
    CredentialSecretRegistrar,
    build_provider_credential_plan,
    credential_registration_context_sha256,
)
from agent_memory_lab.authentication.official_oauth import OAUTH_GATEWAY_URL
from agent_memory_lab.authentication.project_oauth_keychain_store import (
    ProjectOAuthKeychainBackendFailed,
    ProjectOAuthKeychainLeaseBusy,
    ProjectOAuthKeychainStore,
    ProjectOAuthKeychainStoreFailed,
    ProjectOAuthReadinessReceipt,
)
from agent_memory_lab.execution.container_image_admission import (
    ContainerImageAdmissionError,
    inspect_and_admit_container_image,
)
from agent_memory_lab.execution.oauth_feasibility_live_evidence.claude_ready_reuse import (  # noqa: E501
    CLAUDE_READY_REUSE_CODING_TASK_ID,
    CLAUDE_READY_REUSE_GATEWAY_IDENTITY_ID,
)
from agent_memory_lab.implementations.authentication.macos_project_oauth_keychain import (
    MacOSProjectOAuthKeychainBackend,
)
from agent_memory_lab.implementations.authentication.project_oauth_coding_task_credentials import (
    ProjectOAuthCodingTaskCredentialController,
)
from agent_memory_lab.implementations.authentication.project_oauth_materialization import (
    build_project_oauth_materialization_profile,
)
from agent_memory_lab.implementations.authentication.project_oauth_source_runtime import (
    ProjectOAuthSourceRuntimeConfiguration,
    build_project_oauth_source_runtime_configuration,
)
from agent_memory_lab.implementations.execution.official_oauth import (
    SubprocessDockerReusableOAuthTransport,
)
from agent_memory_lab.run_records.secret_filtering import (
    RejectingExactValueRunRecordSecretFilter,
)
from tools.feasibility_checks._support.isolated_docker_client import (
    IsolatedDockerClient,
)
from tools.production_runtime_image.admission import (
    build_production_image_admission_requests,
)
from tools.production_runtime_lock.oauth_binding import (
    build_current_oauth_feasibility_runtime_binding,
)

from .check import (
    CHECK_NAME,
    CLAUDE_RAW_TOOL_MASK_MOUNT_OPTIONS,
)
from .live_capabilities import ClaudeDeclaredGatewaysLiveCapabilities
from .live_environment import ClaudeDeclaredGatewayEnvironment
from .oauth_execution import ClaudeOAuthExecutionFailed
from .ready_reuse_execution import (
    ClaudeProjectOAuthReadyReuseLifecycle,
    ClaudeReadyReuseExecutionFailed,
    _cleanup_control_output_inspection_is_proven,
    _physical_environment_cleanup_is_proven,
    build_claude_ready_reuse_plan,
    execute_claude_ready_reuse_check,
)
from .ready_reuse_live_evidence import (
    CLAUDE_READY_REUSE_LIVE_RESULT_SCHEMA_VERSION,
    serialize_claude_ready_reuse_live_result,
)
from .ready_reuse_tool_isolation import (
    prove_claude_ready_reuse_tool_isolation,
)

LIVE_ACKNOWLEDGEMENT = (
    "--acknowledge-real-claude-two-tool-free-model-turns-with-project-oauth-reuse"
)
PROJECT_OAUTH_HELPER_EXECUTABLE_ARGUMENT = "--project-oauth-helper-executable"
PROJECT_OAUTH_HELPER_CONTENT_SHA256_ARGUMENT = "--project-oauth-helper-content-sha256"
PROJECT_OAUTH_LOCK_ROOT_ARGUMENT = "--project-oauth-lock-root"
LIVE_SCHEMA_VERSION = CLAUDE_READY_REUSE_LIVE_RESULT_SCHEMA_VERSION
_CONTAINER_ID = re.compile(r"[0-9a-f]{64}\Z")


def main(argv: list[str] | None = None) -> int:
    arguments = sys.argv[1:] if argv is None else argv
    try:
        source = parse_live_arguments(arguments)
    except ValueError:
        return _emit_blocked("exact_live_acknowledgement_and_project_oauth_source_required")
    try:
        store = _build_project_store(source)
        readiness = store.require_ready(AgentProvider.CLAUDE_CODE)
    except ProjectOAuthKeychainStoreFailed as error:
        gate = (
            "project_oauth_credential_not_ready"
            if error.reason == "credential_not_enrolled"
            else "project_oauth_credential_state_uncertain"
        )
        return _emit_blocked(gate)
    except (ProjectOAuthKeychainBackendFailed, ProjectOAuthKeychainLeaseBusy):
        return _emit_blocked("project_oauth_ready_preflight_failed")
    except BaseException:
        return _emit_blocked("project_oauth_ready_preflight_failed")

    docker_executable = shutil.which("docker")
    if docker_executable is None or not Path(docker_executable).is_absolute():
        return _emit_blocked("docker_cli_missing")
    return run_acknowledged(
        source=source,
        store=store,
        readiness=readiness,
        docker_executable=docker_executable,
    )


def parse_live_arguments(
    arguments: list[str],
) -> ProjectOAuthSourceRuntimeConfiguration:
    if (
        type(arguments) is not list
        or len(arguments) != 7
        or arguments[0] != LIVE_ACKNOWLEDGEMENT
        or arguments[1] != PROJECT_OAUTH_HELPER_EXECUTABLE_ARGUMENT
        or arguments[3] != PROJECT_OAUTH_HELPER_CONTENT_SHA256_ARGUMENT
        or arguments[5] != PROJECT_OAUTH_LOCK_ROOT_ARGUMENT
        or any(type(value) is not str for value in arguments)
    ):
        raise ValueError("exact live arguments are required")
    try:
        return build_project_oauth_source_runtime_configuration(
            helper_executable=Path(arguments[2]),
            helper_content_sha256=arguments[4],
            lock_root=Path(arguments[6]),
        )
    except (TypeError, ValueError):
        raise ValueError("project OAuth source arguments are invalid") from None


def run_acknowledged(
    *,
    source: ProjectOAuthSourceRuntimeConfiguration,
    store: ProjectOAuthKeychainStore,
    readiness: ProjectOAuthReadinessReceipt,
    docker_executable: str,
) -> int:
    environment: ClaudeDeclaredGatewayEnvironment | None = None
    controller: ProjectOAuthCodingTaskCredentialController | None = None
    try:
        with tempfile.TemporaryDirectory(prefix="aml-claude-ready-reuse-client-") as directory:
            client_root = Path(directory)
            docker = IsolatedDockerClient(
                client_root / "runtime",
                docker_executable=docker_executable,
            )
            daemon = docker.run(
                "version",
                "--format",
                "{{.Server.Version}}",
                check=False,
            )
            if daemon.returncode != 0:
                raise _LiveGateBlocked("docker_daemon_unavailable")
            agent_request, _evaluator_request = build_production_image_admission_requests()
            admission = inspect_and_admit_container_image(
                agent_request,
                docker_client_root=client_root / "agent-admission",
            )
            runtime_binding = build_current_oauth_feasibility_runtime_binding(
                AgentProvider.CLAUDE_CODE,
                project_oauth_source=source,
            )
            if (
                runtime_binding.agent_image_content_id != admission.image_content_id
                or runtime_binding.platform != admission.platform
                or runtime_binding.project_oauth_source != source
            ):
                raise _LiveGateBlocked("oauth_runtime_binding_mismatch")

            suffix = uuid4().hex[:12]
            environment = ClaudeDeclaredGatewayEnvironment(
                docker=docker,
                image_content_id=admission.image_content_id,
                agent_container_name=f"aml-claude-v5-agent-{suffix}",
                gateway_container_name=f"aml-claude-v5-gateway-{suffix}",
                model_gateway_name=f"aml-claude-v5-model-{suffix}",
                oauth_gateway_name=_official_oauth_gateway_network_alias(),
                dns_forwarder_name=f"aml-claude-v5-dns-{suffix}",
                internal_network_name=f"aml-claude-v5-internal-{suffix}",
                egress_network_name=f"aml-claude-v5-egress-{suffix}",
                raw_tool_mask_mount_options=(CLAUDE_RAW_TOOL_MASK_MOUNT_OPTIONS),
            )
            environment.open()
            production_tool_isolation = prove_claude_ready_reuse_tool_isolation(
                docker,
                container_name=environment.agent_container_name,
                raw_tool_mask_mount_exact=(environment.raw_tool_mask_mount_exact),
            )
            if not production_tool_isolation.all_proven:
                raise _LiveGateBlocked("production_tool_isolation_unproven")
            agent_container_id = _read_agent_container_id(
                docker,
                environment.agent_container_name,
            )
            identity = CodingTaskGatewayIdentity(
                identity_id=CLAUDE_READY_REUSE_GATEWAY_IDENTITY_ID,
                coding_task_id=CLAUDE_READY_REUSE_CODING_TASK_ID,
                provider=AgentProvider.CLAUDE_CODE,
            )
            target = ContainerCredentialStoreTarget(
                agent_container_id=agent_container_id,
                gateway_identity=identity,
            )
            profile = build_project_oauth_materialization_profile(AgentProvider.CLAUDE_CODE)
            credential_plan = build_provider_credential_plan(
                identity=identity,
                target=target,
                profile_contract_id=profile.profile_contract_id,
                profile_content_sha256=profile.profile_content_sha256,
                requested_scopes=profile.requested_scopes,
                bootstrap_method=profile.bootstrap_method,
            )
            secret_filter = RejectingExactValueRunRecordSecretFilter()
            controller = ProjectOAuthCodingTaskCredentialController(
                lease=store.acquire(AgentProvider.CLAUDE_CODE),
                plan=credential_plan,
                transport=SubprocessDockerReusableOAuthTransport(
                    docker_executable=PurePosixPath(docker_executable)
                ),
                secret_registrar=CredentialSecretRegistrar(
                    secret_filter.credential_secret_registry_capability(),
                    registration_context_sha256=(
                        credential_registration_context_sha256(credential_plan)
                    ),
                ),
            )
            lifecycle = ClaudeProjectOAuthReadyReuseLifecycle(
                controller=controller,
                readiness=readiness,
                source_runtime_configuration=source,
            )
            capabilities = ClaudeDeclaredGatewaysLiveCapabilities(
                environment=environment,
                browser_relay=_interactive_oauth_forbidden,
                handoff_reader=_interactive_oauth_forbidden,
            )
            evidence = execute_claude_ready_reuse_check(
                build_claude_ready_reuse_plan(
                    container_name=environment.agent_container_name,
                    model_gateway_name=environment.model_gateway_name,
                    oauth_gateway_name=environment.oauth_gateway_name,
                    logical_session_id=uuid4(),
                    context_challenge_id=uuid4(),
                    close_timeout_seconds=120,
                    environment_close_timeout_seconds=60,
                    source_runtime_configuration=source,
                    readiness=readiness,
                    production_tool_isolation=(production_tool_isolation),
                ),
                capabilities,
                lifecycle,
                clock=time.monotonic,
            )
        sys.stdout.write(
            serialize_claude_ready_reuse_live_result(
                evidence,
                runtime_binding=runtime_binding,
            ).decode("utf-8")
        )
        return 0
    except _LiveGateBlocked as error:
        if controller is not None:
            controller.abandon()
        if environment is not None:
            environment.emergency_cleanup()
        return _emit_blocked(error.kind)
    except ContainerImageAdmissionError:
        if controller is not None:
            controller.abandon()
        if environment is not None:
            environment.emergency_cleanup()
        return _emit_blocked("production_agent_image_admission_failed")
    except ClaudeOAuthExecutionFailed as error:
        return _emit(_execution_failure_payload(error), 1)
    except BaseException:
        if controller is not None:
            controller.abandon()
        if environment is not None:
            environment.emergency_cleanup()
        return _emit(
            {
                "schema_version": LIVE_SCHEMA_VERSION,
                "check": CHECK_NAME,
                "status": "failed",
                "gate": "live_execution_failed",
            },
            1,
        )


def _build_project_store(
    source: ProjectOAuthSourceRuntimeConfiguration,
) -> ProjectOAuthKeychainStore:
    return ProjectOAuthKeychainStore(
        backend=MacOSProjectOAuthKeychainBackend(
            helper_executable=source.helper_executable,
            helper_content_sha256=source.helper_content_sha256,
            lock_root=source.lock_root,
            platform=source.platform,
        )
    )


def _read_agent_container_id(
    docker: IsolatedDockerClient,
    container_name: str,
) -> str:
    completed = docker.run(
        "inspect",
        "--format",
        "{{.Id}}",
        container_name,
        check=False,
    )
    container_id = completed.stdout.strip()
    if completed.returncode != 0 or _CONTAINER_ID.fullmatch(container_id) is None:
        raise RuntimeError("Claude Agent container identity is unavailable")
    return container_id


def _interactive_oauth_forbidden(*_args, **_kwargs):
    raise RuntimeError("interactive OAuth is forbidden in Claude v5")


def _official_oauth_gateway_network_alias() -> str:
    parsed = urlsplit(OAUTH_GATEWAY_URL)
    if (
        parsed.scheme != "http"
        or parsed.hostname is None
        or parsed.port != 8082
        or parsed.path
        or parsed.query
        or parsed.fragment
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise RuntimeError("official OAuth gateway URL cannot bind the Claude v5 topology")
    return parsed.hostname


def _execution_failure_payload(
    error: ClaudeOAuthExecutionFailed,
) -> dict[str, object]:
    if not isinstance(error, ClaudeOAuthExecutionFailed):
        raise TypeError("error must be ClaudeOAuthExecutionFailed")
    physical_cleanup_proven = _physical_environment_cleanup_is_proven(
        error.cleanup_evidence,
        error.environment_close_clock,
    )
    cleanup_output_inspection_proven = _cleanup_control_output_inspection_is_proven(
        error.cleanup_evidence
    )
    payload: dict[str, object] = {
        "schema_version": LIVE_SCHEMA_VERSION,
        "check": CHECK_NAME,
        "status": "failed",
        "gate": error.kind,
        "cleanup_proven": (physical_cleanup_proven and cleanup_output_inspection_proven),
        "physical_cleanup_proven": physical_cleanup_proven,
        "cleanup_control_output_inspection_proven": (cleanup_output_inspection_proven),
    }
    if (
        isinstance(error, ClaudeReadyReuseExecutionFailed)
        and error.materialization_subphase is not None
    ):
        payload["materialization_subphase"] = error.materialization_subphase.value
        diagnostic = error.materialization_diagnostic
        if diagnostic is not None:
            observation = diagnostic.observation
            payload.update(
                {
                    "materialization_diagnostic_contract_id": diagnostic.contract_id,
                    "materialization_diagnostic_content_sha256": (diagnostic.content_sha256),
                    "materialization_internal_phase": diagnostic.phase.value,
                    "credential_state_probe_completed": (
                        observation.credential_state_probe_completed
                    ),
                    "credential_file_exists": observation.credential_file_exists,
                    "credential_root_closed": observation.credential_root_closed,
                    "credential_metadata_valid": observation.credential_metadata_valid,
                    "credential_required_fields_present": (
                        observation.credential_required_fields_present
                    ),
                    "credential_scope_nonempty": (observation.credential_scope_nonempty),
                    "credential_scope_contains_user_inference": (
                        observation.credential_scope_contains_user_inference
                    ),
                    "platform_claude_connect_count": (observation.platform_claude_connect_count),
                    "api_anthropic_denied_count": (observation.api_anthropic_denied_count),
                    "other_denied_count": observation.other_denied_count,
                }
            )
    return payload


def _emit_blocked(gate: str) -> int:
    return _emit(
        {
            "schema_version": LIVE_SCHEMA_VERSION,
            "check": CHECK_NAME,
            "status": "blocked",
            "gate": gate,
        },
        2,
    )


def _emit(payload: dict[str, object], exit_code: int) -> int:
    print(json.dumps(payload, separators=(",", ":"), sort_keys=True))
    return exit_code


class _LiveGateBlocked(RuntimeError):
    def __init__(self, kind: str) -> None:
        self.kind = kind
        super().__init__(kind)


if __name__ == "__main__":
    raise SystemExit(main())
