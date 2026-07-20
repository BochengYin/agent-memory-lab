"""Production-bound composition for the Codex v3 READY-only check."""

from __future__ import annotations

import re
import tempfile
from pathlib import Path, PurePosixPath

from agent_memory_lab.authentication import (
    AgentProvider,
    CodingTaskGatewayIdentity,
    ContainerCredentialStoreTarget,
    CredentialSecretRegistrar,
    build_provider_credential_plan,
    credential_registration_context_sha256,
)
from agent_memory_lab.authentication.project_oauth_keychain_store import (
    ProjectOAuthKeychainStore,
    ProjectOAuthReadinessReceipt,
)
from agent_memory_lab.execution.container_image_admission import (
    ContainerImageAdmissionError,
    inspect_and_admit_container_image,
)
from agent_memory_lab.execution.oauth_feasibility_live_evidence.codex_ready_reuse import (
    CODEX_READY_REUSE_CODING_TASK_ID,
    CODEX_READY_REUSE_GATEWAY_IDENTITY_ID,
    CodexReadyReuseEvidence,
)
from agent_memory_lab.implementations.authentication.project_oauth_coding_task_credentials import (
    ProjectOAuthCodingTaskCredentialController,
)
from agent_memory_lab.implementations.authentication.project_oauth_materialization import (
    build_project_oauth_materialization_profile,
)
from agent_memory_lab.implementations.authentication.project_oauth_source_runtime import (
    ProjectOAuthSourceRuntimeConfiguration,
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
    CODEX_READY_REUSE_RAW_TOOL_MASK_MOUNT_OPTIONS,
    PINNED_DOCKER_EXECUTABLE,
    _DisposableDeclaredGatewayTopology,
    _verify_docker_client_contract,
)
from .ready_reuse_execution import (
    CodexProjectOAuthReadyReuseLifecycle,
    CodexReadyReusePlan,
    execute_codex_ready_reuse_check,
)
from .ready_reuse_live_evidence import (
    serialize_codex_ready_reuse_live_result,
)
from .ready_reuse_tool_isolation import (
    prove_codex_ready_reuse_tool_isolation,
)

_CONTAINER_ID = re.compile(r"[0-9a-f]{64}\Z")
_BLOCKED_KINDS = frozenset(
    {
        "docker_client_contract_invalid",
        "docker_daemon_unavailable",
        "oauth_runtime_binding_mismatch",
        "production_agent_image_admission_failed",
        "production_tool_isolation_unproven",
    }
)


class CodexReadyReuseRuntimeBlocked(RuntimeError):
    """One fixed, secret-free pre-execution gate."""

    def __init__(self, kind: str) -> None:
        if kind not in _BLOCKED_KINDS:
            raise ValueError("unsupported Codex READY reuse gate")
        self.kind = kind
        super().__init__(kind)


def execute_acknowledged_ready_reuse(
    *,
    source: ProjectOAuthSourceRuntimeConfiguration,
    store: ProjectOAuthKeychainStore,
    readiness: ProjectOAuthReadinessReceipt,
    docker_executable: str,
) -> bytes:
    """Bind the runtime, then own one lease through destroyed-to-READY."""

    if docker_executable != PINNED_DOCKER_EXECUTABLE:
        raise CodexReadyReuseRuntimeBlocked("docker_client_contract_invalid")
    try:
        _verify_docker_client_contract()
    except BaseException:
        raise CodexReadyReuseRuntimeBlocked("docker_client_contract_invalid") from None
    topology: _DisposableDeclaredGatewayTopology | None = None
    controller: ProjectOAuthCodingTaskCredentialController | None = None
    try:
        with tempfile.TemporaryDirectory(prefix="aml-codex-ready-reuse-client-") as directory:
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
                raise CodexReadyReuseRuntimeBlocked("docker_daemon_unavailable")
            agent_request, _evaluator_request = build_production_image_admission_requests()
            try:
                admission = inspect_and_admit_container_image(
                    agent_request,
                    docker_client_root=client_root / "agent-admission",
                )
            except ContainerImageAdmissionError:
                raise CodexReadyReuseRuntimeBlocked(
                    "production_agent_image_admission_failed"
                ) from None
            runtime_binding = build_current_oauth_feasibility_runtime_binding(
                AgentProvider.CODEX,
                project_oauth_source=source,
            )
            if (
                runtime_binding.agent_image_content_id != admission.image_content_id
                or runtime_binding.platform != admission.platform
                or runtime_binding.project_oauth_source != source
            ):
                raise CodexReadyReuseRuntimeBlocked("oauth_runtime_binding_mismatch")

            topology = _DisposableDeclaredGatewayTopology(
                docker,
                agent_image_content_id=admission.image_content_id,
                infrastructure_image_content_id=admission.image_content_id,
                raw_tool_mask_mount_options=(CODEX_READY_REUSE_RAW_TOOL_MASK_MOUNT_OPTIONS),
            )
            topology.open()
            tool_isolation = prove_codex_ready_reuse_tool_isolation(
                docker,
                container_name=topology.agent_container,
            )
            if not tool_isolation.all_proven:
                raise CodexReadyReuseRuntimeBlocked("production_tool_isolation_unproven")
            plan = CodexReadyReusePlan(
                source_runtime_configuration=source,
                readiness=readiness,
                production_agent_image_content_id=admission.image_content_id,
                production_tool_isolation=tool_isolation,
                close_timeout_seconds=30,
                environment_close_timeout_seconds=60,
            )
            agent_container_id = _read_agent_container_id(
                docker,
                topology.agent_container,
            )
            identity = CodingTaskGatewayIdentity(
                identity_id=CODEX_READY_REUSE_GATEWAY_IDENTITY_ID,
                coding_task_id=CODEX_READY_REUSE_CODING_TASK_ID,
                provider=AgentProvider.CODEX,
            )
            target = ContainerCredentialStoreTarget(
                agent_container_id=agent_container_id,
                gateway_identity=identity,
            )
            profile = build_project_oauth_materialization_profile(AgentProvider.CODEX)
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
                lease=store.acquire(AgentProvider.CODEX),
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
            lifecycle = CodexProjectOAuthReadyReuseLifecycle(
                controller=controller,
                readiness=readiness,
                source_runtime_configuration=source,
            )
            evidence: CodexReadyReuseEvidence = execute_codex_ready_reuse_check(
                plan,
                docker,
                topology,
                lifecycle,
            )
            topology = None
        return serialize_codex_ready_reuse_live_result(
            evidence,
            runtime_binding=runtime_binding,
        )
    except BaseException:
        if controller is not None:
            controller.abandon()
        if topology is not None:
            topology.close()
        raise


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
        raise RuntimeError("Codex Agent container identity is unavailable")
    return container_id
