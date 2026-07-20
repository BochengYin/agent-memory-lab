"""Docker adapters for official OAuth bootstrap and post-Agent rotation registration."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import selectors
import signal
import struct
import subprocess
import time
from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass, field
from enum import Enum
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from agent_memory_lab.authentication import (
    AgentProvider,
    ClaudeAuthorizationUrlRejected,
    ContainerCredentialStoreTarget,
    CredentialBootstrapEvidence,
    CredentialBootstrapMethod,
    CredentialMaterializationPlan,
    CredentialMaterializerUnavailable,
    CredentialSecretGeneration,
    CredentialSecretRegistrar,
    DestroyableCredentialSecretOwner,
    OfficialOAuthMaterializationContract,
    ParsedClaudeAuthorizationUrl,
    PreRelayTransientSecretRegistrar,
    build_provider_credential_plan,
    parse_claude_authorization_url,
)
from agent_memory_lab.authentication.official_oauth import (
    CLAUDE_SUBSCRIPTION_SCOPES,
    CODEX_DEVICE_VERIFICATION_URL,
    MAXIMUM_CLAUDE_HANDOFF_BYTES,
    MAXIMUM_OAUTH_IO_BYTES,
    BoundedCredentialSecretRead,
    CredentialRotationObservationPoint,
    CredentialRotationRegistrationRecord,
    DockerOfficialOAuthRequest,
    DockerOfficialOAuthTransport,
    OAuthBootstrapInteractionUnavailable,
    OfficialOAuthBootstrapOperation,
    OfficialOAuthUserInteraction,
    require_contract_for_plan,
    require_contract_for_target,
)
from agent_memory_lab.authentication.project_oauth_keychain_store import (
    MAXIMUM_CLAUDE_GRANTED_SCOPE_COUNT,
    MAXIMUM_CLAUDE_GRANTED_SCOPES_BYTES,
    canonicalize_claude_granted_scopes,
)
from agent_memory_lab.execution.provider_process_control import (
    PROVIDER_PROCESS_CONTROL_CONTRACT_ID,
    PROVIDER_PROCESS_CONTROL_INVOCATION_CONTRACT_ID,
    PROVIDER_PROCESS_CONTROL_INVOCATION_SHA256,
    PROVIDER_PROCESS_CONTROL_SCRIPT,
    PROVIDER_PROCESS_CONTROL_SCRIPT_SHA256,
    PROVIDER_PROCESS_STOP_SILENT_MODE,
    build_provider_process_control_python_arguments,
)

if TYPE_CHECKING:
    from agent_memory_lab.implementations.authentication.project_oauth_materialization import (
        ProjectOAuthMaterializationProfile,
    )

_DEFAULT_DOCKER_EXECUTABLE = PurePosixPath("/usr/local/bin/docker")
REUSABLE_OAUTH_DOCUMENT_PIPE_CONTRACT_ID = "reusable-oauth-document-pipe-v1"
OAUTH_CREDENTIAL_STORE_ROOT_CAPABILITIES = (
    "CHOWN",
    "DAC_READ_SEARCH",
    "KILL",
    "SETGID",
    "SETUID",
)
OFFICIAL_OAUTH_LOGIN_COMPLETION_RESERVE_SECONDS = 30.0
OFFICIAL_OAUTH_USER_INTERACTION_CLEANUP_RESERVE_SECONDS = 2.0
_REUSABLE_PROVIDER_CLEANUP_RESERVE_SECONDS = 2.0
_REUSABLE_PROVIDER_HOST_EXEC_REAP_TIMEOUT_SECONDS = 0.25
_REUSABLE_PROVIDER_STOP_OPERATION_TIMEOUT_SECONDS = 1.5
_REUSABLE_PROVIDER_STOP_HOST_EXEC_REAP_TIMEOUT_SECONDS = 0.25
_SECRET_WIRE_HEADER = b"AML-OAUTH-SECRETS-V1\x00"
_CODEX_LOGIN_ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\Z")
_CODEX_USER_CODE = re.compile(r"[A-Z0-9]{4}-[A-Z0-9]{5}\Z")
_PROVIDER_ENVIRONMENT_NAMES = frozenset(
    {
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_AUTH_TOKEN",
        "CLAUDE_CODE_OAUTH_REFRESH_TOKEN",
        "CLAUDE_CODE_OAUTH_SCOPES",
        "CLAUDE_CODE_OAUTH_TOKEN",
        "OPENAI_API_KEY",
        "OPENAI_ACCESS_TOKEN",
        "CODEX_API_KEY",
    }
)


class OfficialOAuthDockerFailureKind(str, Enum):
    """Closed phase classifications that never contain provider output."""

    CREDENTIAL_STORE_PREPARATION_FAILED = "credential_store_preparation_failed"
    AUTHORIZATION_CHALLENGE_UNAVAILABLE = "authorization_challenge_unavailable"
    CREDENTIAL_CAPTURE_FAILED = "credential_capture_failed"
    OFFICIAL_LOGIN_COMPLETION_FAILED = "official_login_completion_failed"
    CREDENTIAL_SCAN_FAILED = "credential_scan_failed"
    STABLE_SNAPSHOT_EXPORT_FAILED = "stable_snapshot_export_failed"
    UNEXPECTED_INTERNAL_FAILURE = "unexpected_internal_failure"


class OfficialOAuthOperatorDiagnosticKind(str, Enum):
    """Fixed local diagnostics that never derive from provider output."""

    HANDOFF_UI_UNAVAILABLE = "handoff_ui_unavailable"
    HANDOFF_SHAPE_OR_STATE_REJECTED = "handoff_shape_or_state_rejected"
    PROVIDER_STDIN_WRITE_FAILED = "provider_stdin_write_failed"
    PROVIDER_PROCESS_NONZERO = "provider_process_nonzero"
    PROVIDER_COMPLETION_TIMEOUT_OR_TRANSPORT_FAILED = (
        "provider_completion_timeout_or_transport_failed"
    )
    PROVIDER_COMPLETION_SHAPE_REJECTED = "provider_completion_shape_rejected"
    PROVIDER_STDERR_PRESENT = "provider_stderr_present"
    POST_LOGIN_PROCESS_QUIESCENCE_FAILED = "post_login_process_quiescence_failed"
    CREDENTIAL_SCANNER_PROCESS_NONZERO = "credential_scanner_process_nonzero"
    CREDENTIAL_SCANNER_TIMEOUT_OR_TRANSPORT_FAILED = (
        "credential_scanner_timeout_or_transport_failed"
    )
    CREDENTIAL_SCANNER_STDERR_PRESENT = "credential_scanner_stderr_present"
    CREDENTIAL_SCANNER_WIRE_SHAPE_REJECTED = "credential_scanner_wire_shape_rejected"
    LOGIN_CAPTURE_RETAINED_OUTPUT_OVERLAP = "login_capture_retained_output_overlap"
    CREDENTIAL_SCANNER_INVOCATION_OR_ENVIRONMENT_REJECTED = (
        "credential_scanner_invocation_or_environment_rejected"
    )
    CREDENTIAL_SCANNER_DIRECTORY_METADATA_REJECTED = (
        "credential_scanner_directory_metadata_rejected"
    )
    CREDENTIAL_SCANNER_FILE_METADATA_OR_STABILITY_REJECTED = (
        "credential_scanner_file_metadata_or_stability_rejected"
    )
    CREDENTIAL_SCANNER_JSON_REJECTED = "credential_scanner_json_rejected"
    CREDENTIAL_SCANNER_PROVIDER_SEMANTICS_REJECTED = (
        "credential_scanner_provider_semantics_rejected"
    )


_CREDENTIAL_SCAN_OPERATOR_DIAGNOSTIC_KINDS = frozenset(
    {
        OfficialOAuthOperatorDiagnosticKind.CREDENTIAL_SCANNER_PROCESS_NONZERO,
        OfficialOAuthOperatorDiagnosticKind.CREDENTIAL_SCANNER_TIMEOUT_OR_TRANSPORT_FAILED,
        OfficialOAuthOperatorDiagnosticKind.CREDENTIAL_SCANNER_STDERR_PRESENT,
        OfficialOAuthOperatorDiagnosticKind.CREDENTIAL_SCANNER_WIRE_SHAPE_REJECTED,
        OfficialOAuthOperatorDiagnosticKind.LOGIN_CAPTURE_RETAINED_OUTPUT_OVERLAP,
        OfficialOAuthOperatorDiagnosticKind.CREDENTIAL_SCANNER_INVOCATION_OR_ENVIRONMENT_REJECTED,
        OfficialOAuthOperatorDiagnosticKind.CREDENTIAL_SCANNER_DIRECTORY_METADATA_REJECTED,
        (
            OfficialOAuthOperatorDiagnosticKind.CREDENTIAL_SCANNER_FILE_METADATA_OR_STABILITY_REJECTED
        ),
        OfficialOAuthOperatorDiagnosticKind.CREDENTIAL_SCANNER_JSON_REJECTED,
        OfficialOAuthOperatorDiagnosticKind.CREDENTIAL_SCANNER_PROVIDER_SEMANTICS_REJECTED,
    }
)
_CREDENTIAL_SCANNER_EXIT_DIAGNOSTICS = {
    70: OfficialOAuthOperatorDiagnosticKind.CREDENTIAL_SCANNER_INVOCATION_OR_ENVIRONMENT_REJECTED,
    71: OfficialOAuthOperatorDiagnosticKind.CREDENTIAL_SCANNER_DIRECTORY_METADATA_REJECTED,
    72: (
        OfficialOAuthOperatorDiagnosticKind.CREDENTIAL_SCANNER_FILE_METADATA_OR_STABILITY_REJECTED
    ),
    73: OfficialOAuthOperatorDiagnosticKind.CREDENTIAL_SCANNER_JSON_REJECTED,
    74: OfficialOAuthOperatorDiagnosticKind.CREDENTIAL_SCANNER_PROVIDER_SEMANTICS_REJECTED,
}


_CREDENTIAL_STORE_PREPARATION_FAILURE_KINDS = frozenset(
    {OfficialOAuthDockerFailureKind.CREDENTIAL_STORE_PREPARATION_FAILED}
)
_AUTHORIZATION_CHALLENGE_FAILURE_KINDS = frozenset(
    {OfficialOAuthDockerFailureKind.AUTHORIZATION_CHALLENGE_UNAVAILABLE}
)
_OFFICIAL_LOGIN_FAILURE_KINDS = frozenset(
    {
        OfficialOAuthDockerFailureKind.AUTHORIZATION_CHALLENGE_UNAVAILABLE,
        OfficialOAuthDockerFailureKind.OFFICIAL_LOGIN_COMPLETION_FAILED,
    }
)
_OFFICIAL_LOGIN_COMPLETION_FAILURE_KINDS = frozenset(
    {OfficialOAuthDockerFailureKind.OFFICIAL_LOGIN_COMPLETION_FAILED}
)
_CREDENTIAL_SCAN_FAILURE_KINDS = frozenset({OfficialOAuthDockerFailureKind.CREDENTIAL_SCAN_FAILED})
_STABLE_SNAPSHOT_EXPORT_FAILURE_KINDS = frozenset(
    {OfficialOAuthDockerFailureKind.STABLE_SNAPSHOT_EXPORT_FAILED}
)


class OfficialOAuthDockerTransportFailed(CredentialMaterializerUnavailable):
    """A fixed secret-free Docker transport failure."""

    def __init__(
        self,
        kind: OfficialOAuthDockerFailureKind,
        *,
        operator_diagnostic_kind: OfficialOAuthOperatorDiagnosticKind | None = None,
    ) -> None:
        if type(kind) is not OfficialOAuthDockerFailureKind:
            raise TypeError("kind must be an OfficialOAuthDockerFailureKind")
        if (
            operator_diagnostic_kind is not None
            and type(operator_diagnostic_kind) is not OfficialOAuthOperatorDiagnosticKind
        ):
            raise TypeError(
                "operator_diagnostic_kind must be an OfficialOAuthOperatorDiagnosticKind or None"
            )
        if operator_diagnostic_kind is not None:
            if kind is OfficialOAuthDockerFailureKind.CREDENTIAL_SCAN_FAILED:
                if operator_diagnostic_kind not in _CREDENTIAL_SCAN_OPERATOR_DIAGNOSTIC_KINDS:
                    raise ValueError("credential scan failure requires a scanner diagnostic")
            elif (
                kind is not OfficialOAuthDockerFailureKind.OFFICIAL_LOGIN_COMPLETION_FAILED
                or operator_diagnostic_kind in _CREDENTIAL_SCAN_OPERATOR_DIAGNOSTIC_KINDS
            ):
                raise ValueError("operator diagnostic requires its matching official OAuth failure")
        self.kind = kind
        self.operator_diagnostic_kind = operator_diagnostic_kind
        super().__init__(f"official_oauth_docker_{kind.value}")


class _OfficialOAuthUserInteractionFailed(OAuthBootstrapInteractionUnavailable):
    """One fixed operator diagnosis while retaining the public interaction failure."""

    def __init__(self, operator_diagnostic_kind: OfficialOAuthOperatorDiagnosticKind) -> None:
        if operator_diagnostic_kind not in {
            OfficialOAuthOperatorDiagnosticKind.HANDOFF_UI_UNAVAILABLE,
            OfficialOAuthOperatorDiagnosticKind.HANDOFF_SHAPE_OR_STATE_REJECTED,
        }:
            raise ValueError("operator diagnostic is not a user interaction failure")
        self.operator_diagnostic_kind = operator_diagnostic_kind
        super().__init__("official OAuth explicit user interaction failed")


@dataclass
class DockerOAuthProcessCapture:
    """Mutable, bounded command capture cleared by its transport owner."""

    returncode: int
    stdout: bytearray = field(repr=False)
    stderr: bytearray = field(repr=False)
    process_reaped: bool

    def __post_init__(self) -> None:
        if type(self.returncode) is not int:
            raise ValueError("returncode must be an integer")
        if type(self.stdout) is not bytearray or type(self.stderr) is not bytearray:
            raise ValueError("process capture must use mutable bytearrays")
        if len(self.stdout) + len(self.stderr) > MAXIMUM_OAUTH_IO_BYTES:
            raise ValueError("process capture exceeded the OAuth output limit")
        if type(self.process_reaped) is not bool:
            raise ValueError("process_reaped must be a boolean")

    def clear(self) -> None:
        _clear(self.stdout)
        _clear(self.stderr)


@dataclass(frozen=True)
class _ReusableOAuthDockerRequest:
    """Secret-free projection of one approved project-source materialization."""

    plan: CredentialMaterializationPlan = field(repr=False)
    absolute_work_deadline_monotonic: float
    agent_uid: int = 10001
    agent_gid: int = 10001

    def __post_init__(self) -> None:
        if type(self.plan) is not CredentialMaterializationPlan:
            raise TypeError("plan must be a CredentialMaterializationPlan")
        if (
            self.plan.bootstrap_method
            is not CredentialBootstrapMethod.APPROVED_PROJECT_OAUTH_SOURCE
        ):
            raise ValueError("reusable OAuth requires the approved project credential source")
        if (
            self.plan.provider is AgentProvider.CLAUDE_CODE
            and self.plan.requested_scopes != CLAUDE_SUBSCRIPTION_SCOPES
        ):
            raise ValueError("reusable Claude OAuth requires the pinned subscription scopes")
        if (
            self.plan.ambient_provider_credential_source_read is not False
            or self.plan.project_credential_source_read is not True
            or self.plan.host_credential_source_mounted is not False
            or self.plan.project_credential_source_persisted is not True
            or self.plan.raw_credential_values_persisted_in_run_artifacts is not False
        ):
            raise ValueError("reusable OAuth plan contains invalid credential-source facts")
        if (
            isinstance(self.absolute_work_deadline_monotonic, bool)
            or not isinstance(self.absolute_work_deadline_monotonic, (int, float))
            or not math.isfinite(self.absolute_work_deadline_monotonic)
            or self.absolute_work_deadline_monotonic <= 0
        ):
            raise ValueError("absolute work deadline must be positive and finite")
        if self.agent_uid != 10001 or self.agent_gid != 10001:
            raise ValueError("reusable OAuth must run as the admitted Agent identity")

    @property
    def provider(self) -> AgentProvider:
        return self.plan.provider

    @property
    def target(self) -> ContainerCredentialStoreTarget:
        return self.plan.target

    @property
    def requested_scopes(self) -> tuple[str, ...]:
        return self.plan.requested_scopes

    @property
    def credential_file_path(self) -> PurePosixPath:
        filename = (
            ".credentials.json" if self.provider is AgentProvider.CLAUDE_CODE else "auth.json"
        )
        return self.plan.container_credential_root / filename

    @property
    def container_environment(self) -> tuple[tuple[str, str], ...]:
        return _reusable_oauth_container_environment(self.provider)


@dataclass(frozen=True)
class _ReusableProviderDeadlinePartition:
    """Non-overlapping tail ceilings inside one existing materialization deadline."""

    provider_work_deadline: float
    provider_reap_ceiling: float
    stop_operation_ceiling: float
    absolute_deadline: float

    @classmethod
    def from_absolute(
        cls,
        absolute_deadline: float,
    ) -> _ReusableProviderDeadlinePartition:
        if (
            isinstance(absolute_deadline, bool)
            or not isinstance(absolute_deadline, (int, float))
            or not math.isfinite(absolute_deadline)
        ):
            raise ValueError("reusable provider deadline must be finite")
        deadline = float(absolute_deadline)
        provider_work_deadline = deadline - _REUSABLE_PROVIDER_CLEANUP_RESERVE_SECONDS
        provider_reap_ceiling = (
            provider_work_deadline + _REUSABLE_PROVIDER_HOST_EXEC_REAP_TIMEOUT_SECONDS
        )
        stop_operation_ceiling = deadline - _REUSABLE_PROVIDER_STOP_HOST_EXEC_REAP_TIMEOUT_SECONDS
        if not (provider_work_deadline < provider_reap_ceiling < stop_operation_ceiling < deadline):
            raise ValueError("reusable provider deadline partition is invalid")
        return cls(
            provider_work_deadline=provider_work_deadline,
            provider_reap_ceiling=provider_reap_ceiling,
            stop_operation_ceiling=stop_operation_ceiling,
            absolute_deadline=deadline,
        )


class _DockerExecHostProcessReapUnproven(OSError):
    """Private marker preventing any follow-up exec after an unproved host reap."""

    def __init__(self) -> None:
        super().__init__("docker_exec_host_process_reap_unproven")


@dataclass(frozen=True)
class _EnrollmentOAuthDockerRequest:
    """Secret-free projection of one explicit interactive enrollment export."""

    target: ContainerCredentialStoreTarget
    provider: AgentProvider
    credential_file_path: PurePosixPath
    requested_scopes: tuple[str, ...]
    document_pipe_contract_id: str
    document_pipe_contract_sha256: str
    absolute_work_deadline_monotonic: float
    agent_uid: int = 10001
    agent_gid: int = 10001

    def __post_init__(self) -> None:
        if type(self.target) is not ContainerCredentialStoreTarget:
            raise TypeError("target must be a ContainerCredentialStoreTarget")
        if (
            type(self.provider) is not AgentProvider
            or self.target.gateway_identity.provider is not self.provider
        ):
            raise ValueError("enrollment target provider differs from the exact profile")
        expected_root = self.target.container_credential_root
        expected_file = expected_root / (
            ".credentials.json" if self.provider is AgentProvider.CLAUDE_CODE else "auth.json"
        )
        expected_scopes = (
            CLAUDE_SUBSCRIPTION_SCOPES
            if self.provider is AgentProvider.CLAUDE_CODE
            else ("openid", "profile")
        )
        if (
            self.credential_file_path != expected_file
            or self.requested_scopes != expected_scopes
            or self.document_pipe_contract_id != REUSABLE_OAUTH_DOCUMENT_PIPE_CONTRACT_ID
            or self.document_pipe_contract_sha256 != REUSABLE_OAUTH_DOCUMENT_PIPE_CONTENT_SHA256
        ):
            raise ValueError("enrollment export differs from the exact document-pipe profile")
        if (
            isinstance(self.absolute_work_deadline_monotonic, bool)
            or not isinstance(self.absolute_work_deadline_monotonic, (int, float))
            or not math.isfinite(self.absolute_work_deadline_monotonic)
            or self.absolute_work_deadline_monotonic <= 0
        ):
            raise ValueError("absolute work deadline must be positive and finite")
        if self.agent_uid != 10001 or self.agent_gid != 10001:
            raise ValueError("enrollment export must run as the admitted Agent identity")

    @property
    def container_environment(self) -> tuple[tuple[str, str], ...]:
        return _reusable_oauth_container_environment(self.provider)


_ReusableOAuthExportRequest = _ReusableOAuthDockerRequest | _EnrollmentOAuthDockerRequest


class RotationCredentialPayloadOwner:
    """Single-use mutable owner for one exact provider writeback payload."""

    def __init__(self, *, provider: AgentProvider, payload: bytearray) -> None:
        if type(provider) is not AgentProvider:
            raise TypeError("provider must be an AgentProvider")
        if type(payload) is not bytearray or not 1 <= len(payload) <= MAXIMUM_OAUTH_IO_BYTES:
            raise ValueError("rotation payload must be one mutable bounded buffer")
        if provider is AgentProvider.CLAUDE_CODE and (
            len(payload) > 16 * 1024 or any(byte < 0x21 or byte > 0x7E for byte in payload)
        ):
            raise ValueError("Claude rotation payload must be one bounded refresh token")
        self.provider = provider
        self._payload = payload
        self._transferred = False
        self._destroyed = False

    def __repr__(self) -> str:
        state = (
            "transferred"
            if self._transferred
            else ("destroyed" if self._destroyed else "owned-secret-bytes")
        )
        return f"RotationCredentialPayloadOwner(<{state}>)"

    @property
    def transferred(self) -> bool:
        return self._transferred

    @property
    def destroyed(self) -> bool:
        return self._destroyed

    def take(self) -> bytearray:
        """Transfer the mutable payload to the project-store writeback owner."""

        if self._transferred or self._destroyed:
            raise OfficialOAuthDockerTransportFailed(
                OfficialOAuthDockerFailureKind.STABLE_SNAPSHOT_EXPORT_FAILED
            )
        payload = self._payload
        self._payload = bytearray()
        self._transferred = True
        return payload

    def destroy(self) -> None:
        """Zero an untransferred payload on a failed writeback path."""

        if not self._transferred and not self._destroyed:
            _clear(self._payload)
            self._destroyed = True


@dataclass(frozen=True)
class ReusableOAuthRotationExport:
    """Validated secrets plus the exact mutable project-store writeback payload."""

    credential_secret_read: BoundedCredentialSecretRead = field(repr=False)
    rotation_payload_owner: RotationCredentialPayloadOwner = field(repr=False)
    claude_granted_scopes: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if type(self.credential_secret_read) is not BoundedCredentialSecretRead:
            raise TypeError("credential_secret_read must be a BoundedCredentialSecretRead")
        if type(self.rotation_payload_owner) is not RotationCredentialPayloadOwner:
            raise TypeError("rotation_payload_owner must be a RotationCredentialPayloadOwner")
        if self.rotation_payload_owner.provider is AgentProvider.CLAUDE_CODE:
            object.__setattr__(
                self,
                "claude_granted_scopes",
                canonicalize_claude_granted_scopes(self.claude_granted_scopes),
            )
        elif self.claude_granted_scopes != ():
            raise ValueError("Codex reusable OAuth export must have no Claude scopes")


class DockerOAuthProcessRunner:
    """System process seam used by the production Docker transport."""

    def prepare_store(
        self,
        *,
        docker_executable: PurePosixPath,
        request: DockerOfficialOAuthRequest,
    ) -> DockerOAuthProcessCapture:
        raise NotImplementedError

    def run_official_login(
        self,
        *,
        docker_executable: PurePosixPath,
        request: DockerOfficialOAuthRequest,
        interaction: OfficialOAuthUserInteraction,
        transient_secret_registrar: PreRelayTransientSecretRegistrar,
    ) -> DockerOAuthProcessCapture:
        raise NotImplementedError

    def read_credentials(
        self,
        *,
        docker_executable: PurePosixPath,
        request: DockerOfficialOAuthRequest,
    ) -> DockerOAuthProcessCapture:
        raise NotImplementedError


class SubprocessDockerOfficialOAuthTransport:
    """Run official provider login and strict credential scan through Docker exec."""

    def __init__(
        self,
        *,
        docker_executable: PurePosixPath = _DEFAULT_DOCKER_EXECUTABLE,
        process_runner: DockerOAuthProcessRunner | None = None,
    ) -> None:
        if (
            type(docker_executable) is not PurePosixPath
            or not docker_executable.is_absolute()
            or docker_executable.name != "docker"
            or ".." in docker_executable.parts
        ):
            raise ValueError("docker_executable must be one absolute Docker client path")
        if process_runner is not None and not all(
            callable(getattr(process_runner, name, None))
            for name in ("prepare_store", "run_official_login", "read_credentials")
        ):
            raise TypeError("process_runner must implement DockerOAuthProcessRunner")
        self._docker_executable = docker_executable
        self._process_runner = process_runner or SubprocessDockerOAuthProcessRunner()

    def bootstrap(
        self,
        *,
        request: DockerOfficialOAuthRequest,
        interaction: OfficialOAuthUserInteraction,
        transient_secret_registrar: PreRelayTransientSecretRegistrar,
    ) -> BoundedCredentialSecretRead:
        if (
            type(request) is not DockerOfficialOAuthRequest
            or request.operation is not OfficialOAuthBootstrapOperation.INITIAL_BOOTSTRAP
        ):
            raise TypeError("bootstrap requires an initial Docker OAuth request")
        if not _is_interaction(interaction):
            raise OAuthBootstrapInteractionUnavailable(
                "official OAuth bootstrap requires explicit non-TTY user interaction"
            )
        if type(transient_secret_registrar) is not PreRelayTransientSecretRegistrar:
            raise TypeError("transient_secret_registrar must be a PreRelayTransientSecretRegistrar")
        prepare = login = scanner = None
        values: tuple[bytearray, ...] = ()
        transferred = False
        phase_failure_kind = OfficialOAuthDockerFailureKind.CREDENTIAL_STORE_PREPARATION_FAILED
        phase_allowed_failure_kinds = _CREDENTIAL_STORE_PREPARATION_FAILURE_KINDS
        try:
            prepare = _run_docker_phase(
                lambda: self._process_runner.prepare_store(
                    docker_executable=self._docker_executable,
                    request=request,
                ),
                failure_kind=(OfficialOAuthDockerFailureKind.CREDENTIAL_STORE_PREPARATION_FAILED),
                allowed_failure_kinds=(_CREDENTIAL_STORE_PREPARATION_FAILURE_KINDS),
            )
            _require_successful_capture(
                prepare,
                failure_kind=(OfficialOAuthDockerFailureKind.CREDENTIAL_STORE_PREPARATION_FAILED),
            )
            phase_failure_kind = OfficialOAuthDockerFailureKind.OFFICIAL_LOGIN_COMPLETION_FAILED
            phase_allowed_failure_kinds = _OFFICIAL_LOGIN_FAILURE_KINDS
            try:
                login = _run_docker_phase(
                    lambda: self._process_runner.run_official_login(
                        docker_executable=self._docker_executable,
                        request=request,
                        interaction=interaction,
                        transient_secret_registrar=transient_secret_registrar,
                    ),
                    failure_kind=(OfficialOAuthDockerFailureKind.OFFICIAL_LOGIN_COMPLETION_FAILED),
                    allowed_failure_kinds=_OFFICIAL_LOGIN_FAILURE_KINDS,
                )
                _require_successful_capture(
                    login,
                    failure_kind=(OfficialOAuthDockerFailureKind.OFFICIAL_LOGIN_COMPLETION_FAILED),
                )
            except OfficialOAuthDockerTransportFailed as error:
                raise _classify_docker_failure(
                    error,
                    fallback=(OfficialOAuthDockerFailureKind.OFFICIAL_LOGIN_COMPLETION_FAILED),
                    allowed_failure_kinds=_OFFICIAL_LOGIN_FAILURE_KINDS,
                ) from None
            phase_failure_kind = OfficialOAuthDockerFailureKind.CREDENTIAL_SCAN_FAILED
            phase_allowed_failure_kinds = _CREDENTIAL_SCAN_FAILURE_KINDS
            try:
                scanner = self._process_runner.read_credentials(
                    docker_executable=self._docker_executable,
                    request=request,
                )
            except OfficialOAuthDockerTransportFailed as error:
                if (
                    error.kind is OfficialOAuthDockerFailureKind.CREDENTIAL_SCAN_FAILED
                    and error.operator_diagnostic_kind in _CREDENTIAL_SCAN_OPERATOR_DIAGNOSTIC_KINDS
                ):
                    raise
                raise OfficialOAuthDockerTransportFailed(
                    OfficialOAuthDockerFailureKind.CREDENTIAL_SCAN_FAILED,
                    operator_diagnostic_kind=(
                        OfficialOAuthOperatorDiagnosticKind.CREDENTIAL_SCANNER_TIMEOUT_OR_TRANSPORT_FAILED
                    ),
                ) from None
            except (TimeoutError, OSError):
                raise OfficialOAuthDockerTransportFailed(
                    OfficialOAuthDockerFailureKind.CREDENTIAL_SCAN_FAILED,
                    operator_diagnostic_kind=(
                        OfficialOAuthOperatorDiagnosticKind.CREDENTIAL_SCANNER_TIMEOUT_OR_TRANSPORT_FAILED
                    ),
                ) from None
            if type(scanner) is not DockerOAuthProcessCapture or not scanner.process_reaped:
                raise OfficialOAuthDockerTransportFailed(
                    OfficialOAuthDockerFailureKind.CREDENTIAL_SCAN_FAILED,
                    operator_diagnostic_kind=(
                        OfficialOAuthOperatorDiagnosticKind.CREDENTIAL_SCANNER_TIMEOUT_OR_TRANSPORT_FAILED
                    ),
                )
            if scanner.returncode != 0:
                raise OfficialOAuthDockerTransportFailed(
                    OfficialOAuthDockerFailureKind.CREDENTIAL_SCAN_FAILED,
                    operator_diagnostic_kind=_CREDENTIAL_SCANNER_EXIT_DIAGNOSTICS.get(
                        scanner.returncode,
                        OfficialOAuthOperatorDiagnosticKind.CREDENTIAL_SCANNER_PROCESS_NONZERO,
                    ),
                )
            if scanner.stderr:
                raise OfficialOAuthDockerTransportFailed(
                    OfficialOAuthDockerFailureKind.CREDENTIAL_SCAN_FAILED,
                    operator_diagnostic_kind=(
                        OfficialOAuthOperatorDiagnosticKind.CREDENTIAL_SCANNER_STDERR_PRESENT
                    ),
                )
            try:
                values = _parse_secret_wire(scanner.stdout)
            except OfficialOAuthDockerTransportFailed:
                raise OfficialOAuthDockerTransportFailed(
                    OfficialOAuthDockerFailureKind.CREDENTIAL_SCAN_FAILED,
                    operator_diagnostic_kind=(
                        OfficialOAuthOperatorDiagnosticKind.CREDENTIAL_SCANNER_WIRE_SHAPE_REJECTED
                    ),
                ) from None
            if _capture_contains_any(login, values):
                raise OfficialOAuthDockerTransportFailed(
                    OfficialOAuthDockerFailureKind.CREDENTIAL_SCAN_FAILED,
                    operator_diagnostic_kind=(
                        OfficialOAuthOperatorDiagnosticKind.LOGIN_CAPTURE_RETAINED_OUTPUT_OVERLAP
                    ),
                )
            result = BoundedCredentialSecretRead.from_mutable_values(
                values,
                credential_file_validated=True,
                transport_processes_reaped=login.process_reaped,
                provider_output_buffers_cleared=True,
                raw_process_output_persisted=False,
            )
            transferred = True
            return result
        except OfficialOAuthDockerTransportFailed as error:
            raise _classify_docker_failure(
                error,
                fallback=phase_failure_kind,
                allowed_failure_kinds=phase_allowed_failure_kinds,
            ) from None
        finally:
            for capture in (prepare, login, scanner):
                if capture is not None:
                    capture.clear()
            if not transferred:
                for value in values:
                    _clear(value)

    def read_current_credentials(
        self,
        *,
        request: DockerOfficialOAuthRequest,
    ) -> BoundedCredentialSecretRead:
        if (
            type(request) is not DockerOfficialOAuthRequest
            or request.operation is not OfficialOAuthBootstrapOperation.OAUTH_ROTATION
        ):
            raise TypeError("rotation read requires a non-interactive rotation request")
        scanner = None
        values: tuple[bytearray, ...] = ()
        transferred = False
        try:
            scanner = self._process_runner.read_credentials(
                docker_executable=self._docker_executable,
                request=request,
            )
            _require_successful_capture(
                scanner,
                failure_kind=OfficialOAuthDockerFailureKind.CREDENTIAL_SCAN_FAILED,
            )
            if scanner.stderr:
                raise OfficialOAuthDockerTransportFailed(
                    OfficialOAuthDockerFailureKind.CREDENTIAL_SCAN_FAILED
                )
            values = _parse_secret_wire(scanner.stdout)
            result = BoundedCredentialSecretRead.from_mutable_values(
                values,
                credential_file_validated=True,
                transport_processes_reaped=scanner.process_reaped,
                provider_output_buffers_cleared=True,
                raw_process_output_persisted=False,
            )
            transferred = True
            return result
        finally:
            if scanner is not None:
                scanner.clear()
            if not transferred:
                for value in values:
                    _clear(value)


class SubprocessDockerReusableOAuthTransport:
    """Materialize and export project-owned OAuth state only through bounded pipes."""

    def __init__(
        self,
        *,
        docker_executable: PurePosixPath = _DEFAULT_DOCKER_EXECUTABLE,
        process_runner: object | None = None,
        monotonic_clock: Callable[[], float] = time.monotonic,
    ) -> None:
        _require_docker_executable(docker_executable)
        selected_runner = process_runner or SubprocessDockerOAuthProcessRunner(
            monotonic_clock=monotonic_clock
        )
        required_methods = (
            "prepare_store",
            "materialize_codex_auth_json",
            "materialize_claude_refresh_token",
            "stop_reusable_provider_processes",
            "read_credentials",
            "export_rotation_payload",
        )
        if not all(callable(getattr(selected_runner, name, None)) for name in required_methods):
            raise TypeError("process_runner must implement the reusable OAuth document pipe")
        if not callable(monotonic_clock):
            raise TypeError("monotonic_clock must be callable")
        self._docker_executable = docker_executable
        self._process_runner = selected_runner
        self._monotonic_clock = monotonic_clock

    def materialize_codex_auth_json(
        self,
        *,
        plan: CredentialMaterializationPlan,
        auth_json: bytearray,
        timeout_seconds: float | None = None,
        absolute_work_deadline_monotonic: float | None = None,
    ) -> BoundedCredentialSecretRead:
        if type(auth_json) is not bytearray:
            raise TypeError("auth_json must be one mutable buffer")
        try:
            request = self._request(
                plan=plan,
                provider=AgentProvider.CODEX,
                timeout_seconds=timeout_seconds,
                absolute_work_deadline_monotonic=absolute_work_deadline_monotonic,
            )
            if not 1 <= len(auth_json) <= MAXIMUM_OAUTH_IO_BYTES:
                raise ValueError("Codex auth.json exceeded the 64KiB input limit")
            return self._materialize(
                request=request,
                operation=lambda: self._process_runner.materialize_codex_auth_json(
                    docker_executable=self._docker_executable,
                    request=request,
                    auth_json=auth_json,
                ),
            )
        finally:
            _clear(auth_json)

    def materialize_claude_refresh_token(
        self,
        *,
        plan: CredentialMaterializationPlan,
        refresh_token: bytearray,
        granted_scopes: tuple[str, ...],
        timeout_seconds: float | None = None,
        absolute_work_deadline_monotonic: float | None = None,
    ) -> BoundedCredentialSecretRead:
        if type(refresh_token) is not bytearray:
            raise TypeError("refresh_token must be one mutable buffer")
        try:
            request = self._request(
                plan=plan,
                provider=AgentProvider.CLAUDE_CODE,
                timeout_seconds=timeout_seconds,
                absolute_work_deadline_monotonic=absolute_work_deadline_monotonic,
            )
            granted_scopes = canonicalize_claude_granted_scopes(granted_scopes)
            if not 16 <= len(refresh_token) <= 16 * 1024 or any(
                byte < 0x21 or byte > 0x7E for byte in refresh_token
            ):
                raise ValueError("Claude refresh token must be one bounded mutable token")
            return self._materialize(
                request=request,
                operation=lambda: self._process_runner.materialize_claude_refresh_token(
                    docker_executable=self._docker_executable,
                    request=request,
                    refresh_token=refresh_token,
                    granted_scopes=granted_scopes,
                ),
            )
        finally:
            _clear(refresh_token)

    def export_rotation_payload(
        self,
        *,
        plan: CredentialMaterializationPlan,
        timeout_seconds: float | None = None,
        absolute_work_deadline_monotonic: float | None = None,
    ) -> ReusableOAuthRotationExport:
        if type(plan) is not CredentialMaterializationPlan:
            raise TypeError("plan must be a CredentialMaterializationPlan")
        request = self._request(
            plan=plan,
            provider=plan.provider,
            timeout_seconds=timeout_seconds,
            absolute_work_deadline_monotonic=absolute_work_deadline_monotonic,
        )
        return self._export_snapshot(request=request)

    def export_enrollment_payload(
        self,
        *,
        target: ContainerCredentialStoreTarget,
        profile: ProjectOAuthMaterializationProfile,
        timeout_seconds: float | None = None,
        absolute_work_deadline_monotonic: float | None = None,
    ) -> ReusableOAuthRotationExport:
        """Export one already-materialized interactive credential for enrollment."""

        from agent_memory_lab.implementations.authentication.project_oauth_materialization import (
            ProjectOAuthMaterializationProfile,
            build_project_oauth_materialization_profile,
        )

        if type(target) is not ContainerCredentialStoreTarget:
            raise TypeError("target must be a ContainerCredentialStoreTarget")
        if type(profile) is not ProjectOAuthMaterializationProfile:
            raise TypeError("profile must be a ProjectOAuthMaterializationProfile")
        if profile != build_project_oauth_materialization_profile(profile.provider):
            raise ValueError("enrollment export requires the exact materialization profile")
        request = _EnrollmentOAuthDockerRequest(
            target=target,
            provider=profile.provider,
            credential_file_path=profile.credential_file_path,
            requested_scopes=profile.requested_scopes,
            document_pipe_contract_id=profile.document_pipe_contract_id,
            document_pipe_contract_sha256=profile.document_pipe_contract_sha256,
            absolute_work_deadline_monotonic=_resolve_absolute_work_deadline(
                timeout_seconds=timeout_seconds,
                absolute_deadline_monotonic=absolute_work_deadline_monotonic,
                monotonic_clock=self._monotonic_clock,
            ),
        )
        return self._export_snapshot(request=request)

    def _export_snapshot(
        self,
        *,
        request: _ReusableOAuthExportRequest,
    ) -> ReusableOAuthRotationExport:
        values: tuple[bytearray, ...] = ()
        payload: bytearray | None = None
        claude_granted_scopes: tuple[str, ...] = ()
        secret_read = None
        payload_owner = None
        exported = None
        completed = False
        try:
            exported = _run_docker_phase(
                lambda: self._process_runner.export_rotation_payload(
                    docker_executable=self._docker_executable,
                    request=request,
                ),
                failure_kind=(OfficialOAuthDockerFailureKind.STABLE_SNAPSHOT_EXPORT_FAILED),
                allowed_failure_kinds=_STABLE_SNAPSHOT_EXPORT_FAILURE_KINDS,
            )
            _require_successful_capture(
                exported,
                failure_kind=(OfficialOAuthDockerFailureKind.STABLE_SNAPSHOT_EXPORT_FAILED),
            )
            if exported.stderr or not exported.stdout:
                raise OfficialOAuthDockerTransportFailed(
                    OfficialOAuthDockerFailureKind.STABLE_SNAPSHOT_EXPORT_FAILED
                )
            values, payload, claude_granted_scopes = _parse_reusable_oauth_snapshot(
                provider=request.provider,
                snapshot=exported.stdout,
            )
            payload_owner = RotationCredentialPayloadOwner(
                provider=request.provider,
                payload=payload,
            )
            payload = None
            secret_read = BoundedCredentialSecretRead.from_mutable_values(
                values,
                credential_file_validated=True,
                transport_processes_reaped=exported.process_reaped,
                provider_output_buffers_cleared=True,
                raw_process_output_persisted=False,
            )
            values = ()
            result = ReusableOAuthRotationExport(
                credential_secret_read=secret_read,
                rotation_payload_owner=payload_owner,
                claude_granted_scopes=claude_granted_scopes,
            )
            completed = True
            return result
        except OfficialOAuthDockerTransportFailed as error:
            raise _classify_docker_failure(
                error,
                fallback=(OfficialOAuthDockerFailureKind.STABLE_SNAPSHOT_EXPORT_FAILED),
                allowed_failure_kinds=_STABLE_SNAPSHOT_EXPORT_FAILURE_KINDS,
            ) from None
        finally:
            if exported is not None:
                exported.clear()
            for value in values:
                _clear(value)
            if payload is not None:
                _clear(payload)
            if not completed:
                if secret_read is not None:
                    secret_read.owner.destroy()
                if payload_owner is not None:
                    payload_owner.destroy()

    def _request(
        self,
        *,
        plan: CredentialMaterializationPlan,
        provider: AgentProvider | None,
        timeout_seconds: float | None,
        absolute_work_deadline_monotonic: float | None,
    ) -> _ReusableOAuthDockerRequest:
        if type(plan) is not CredentialMaterializationPlan:
            raise TypeError("plan must be a CredentialMaterializationPlan")
        if type(provider) is not AgentProvider or plan.provider is not provider:
            raise ValueError("materialization plan provider differs from the requested operation")
        return _ReusableOAuthDockerRequest(
            plan=plan,
            absolute_work_deadline_monotonic=_resolve_absolute_work_deadline(
                timeout_seconds=timeout_seconds,
                absolute_deadline_monotonic=absolute_work_deadline_monotonic,
                monotonic_clock=self._monotonic_clock,
            ),
        )

    def _materialize(
        self,
        *,
        request: _ReusableOAuthDockerRequest,
        operation: Callable[[], DockerOAuthProcessCapture],
    ) -> BoundedCredentialSecretRead:
        prepare = materialization = cleanup = scanner = None
        values: tuple[bytearray, ...] = ()
        completed = False
        claude_diagnostic = request.provider is AgentProvider.CLAUDE_CODE
        provider_host_exec_reap_unproven = False
        try:
            try:
                prepare = self._process_runner.prepare_store(
                    docker_executable=self._docker_executable,
                    request=request,
                )
            except BaseException:
                if claude_diagnostic:
                    raise OfficialOAuthDockerTransportFailed(
                        OfficialOAuthDockerFailureKind.CREDENTIAL_STORE_PREPARATION_FAILED
                    ) from None
                raise
            _require_empty_successful_capture(
                prepare,
                failure_kind=(OfficialOAuthDockerFailureKind.CREDENTIAL_STORE_PREPARATION_FAILED),
            )
            try:
                try:
                    materialization = operation()
                except _DockerExecHostProcessReapUnproven:
                    provider_host_exec_reap_unproven = True
                    raise
                except BaseException:
                    if claude_diagnostic:
                        raise OfficialOAuthDockerTransportFailed(
                            OfficialOAuthDockerFailureKind.OFFICIAL_LOGIN_COMPLETION_FAILED,
                            operator_diagnostic_kind=(
                                OfficialOAuthOperatorDiagnosticKind.PROVIDER_COMPLETION_TIMEOUT_OR_TRANSPORT_FAILED
                            ),
                        ) from None
                    raise
            finally:
                if provider_host_exec_reap_unproven:
                    raise OfficialOAuthDockerTransportFailed(
                        OfficialOAuthDockerFailureKind.OFFICIAL_LOGIN_COMPLETION_FAILED,
                        operator_diagnostic_kind=(
                            OfficialOAuthOperatorDiagnosticKind.POST_LOGIN_PROCESS_QUIESCENCE_FAILED
                        ),
                    ) from None
                try:
                    cleanup = self._process_runner.stop_reusable_provider_processes(
                        docker_executable=self._docker_executable,
                        request=request,
                    )
                    _require_empty_successful_capture(cleanup)
                except _DockerExecHostProcessReapUnproven:
                    raise OfficialOAuthDockerTransportFailed(
                        OfficialOAuthDockerFailureKind.OFFICIAL_LOGIN_COMPLETION_FAILED,
                        operator_diagnostic_kind=(
                            OfficialOAuthOperatorDiagnosticKind.POST_LOGIN_PROCESS_QUIESCENCE_FAILED
                        ),
                    ) from None
                except BaseException:
                    if claude_diagnostic:
                        raise OfficialOAuthDockerTransportFailed(
                            OfficialOAuthDockerFailureKind.OFFICIAL_LOGIN_COMPLETION_FAILED,
                            operator_diagnostic_kind=(
                                OfficialOAuthOperatorDiagnosticKind.POST_LOGIN_PROCESS_QUIESCENCE_FAILED
                            ),
                        ) from None
                    raise
            if claude_diagnostic:
                if (
                    type(materialization) is not DockerOAuthProcessCapture
                    or not materialization.process_reaped
                ):
                    raise OfficialOAuthDockerTransportFailed(
                        OfficialOAuthDockerFailureKind.OFFICIAL_LOGIN_COMPLETION_FAILED,
                        operator_diagnostic_kind=(
                            OfficialOAuthOperatorDiagnosticKind.PROVIDER_COMPLETION_TIMEOUT_OR_TRANSPORT_FAILED
                        ),
                    )
                if materialization.returncode != 0:
                    raise OfficialOAuthDockerTransportFailed(
                        OfficialOAuthDockerFailureKind.OFFICIAL_LOGIN_COMPLETION_FAILED,
                        operator_diagnostic_kind=(
                            OfficialOAuthOperatorDiagnosticKind.PROVIDER_PROCESS_NONZERO
                        ),
                    )
                if materialization.stderr:
                    raise OfficialOAuthDockerTransportFailed(
                        OfficialOAuthDockerFailureKind.OFFICIAL_LOGIN_COMPLETION_FAILED,
                        operator_diagnostic_kind=(
                            OfficialOAuthOperatorDiagnosticKind.PROVIDER_STDERR_PRESENT
                        ),
                    )
                if materialization.stdout:
                    raise OfficialOAuthDockerTransportFailed(
                        OfficialOAuthDockerFailureKind.OFFICIAL_LOGIN_COMPLETION_FAILED,
                        operator_diagnostic_kind=(
                            OfficialOAuthOperatorDiagnosticKind.PROVIDER_COMPLETION_SHAPE_REJECTED
                        ),
                    )
                try:
                    scanner = self._process_runner.read_credentials(
                        docker_executable=self._docker_executable,
                        request=request,
                    )
                except BaseException:
                    raise OfficialOAuthDockerTransportFailed(
                        OfficialOAuthDockerFailureKind.CREDENTIAL_SCAN_FAILED,
                        operator_diagnostic_kind=(
                            OfficialOAuthOperatorDiagnosticKind.CREDENTIAL_SCANNER_TIMEOUT_OR_TRANSPORT_FAILED
                        ),
                    ) from None
                if type(scanner) is not DockerOAuthProcessCapture or not scanner.process_reaped:
                    raise OfficialOAuthDockerTransportFailed(
                        OfficialOAuthDockerFailureKind.CREDENTIAL_SCAN_FAILED,
                        operator_diagnostic_kind=(
                            OfficialOAuthOperatorDiagnosticKind.CREDENTIAL_SCANNER_TIMEOUT_OR_TRANSPORT_FAILED
                        ),
                    )
                if scanner.returncode != 0:
                    raise OfficialOAuthDockerTransportFailed(
                        OfficialOAuthDockerFailureKind.CREDENTIAL_SCAN_FAILED,
                        operator_diagnostic_kind=_CREDENTIAL_SCANNER_EXIT_DIAGNOSTICS.get(
                            scanner.returncode,
                            OfficialOAuthOperatorDiagnosticKind.CREDENTIAL_SCANNER_PROCESS_NONZERO,
                        ),
                    )
                if scanner.stderr:
                    raise OfficialOAuthDockerTransportFailed(
                        OfficialOAuthDockerFailureKind.CREDENTIAL_SCAN_FAILED,
                        operator_diagnostic_kind=(
                            OfficialOAuthOperatorDiagnosticKind.CREDENTIAL_SCANNER_STDERR_PRESENT
                        ),
                    )
                try:
                    values = _parse_secret_wire(scanner.stdout)
                except OfficialOAuthDockerTransportFailed:
                    raise OfficialOAuthDockerTransportFailed(
                        OfficialOAuthDockerFailureKind.CREDENTIAL_SCAN_FAILED,
                        operator_diagnostic_kind=(
                            OfficialOAuthOperatorDiagnosticKind.CREDENTIAL_SCANNER_WIRE_SHAPE_REJECTED
                        ),
                    ) from None
            else:
                _require_empty_successful_capture(materialization)
                scanner = self._process_runner.read_credentials(
                    docker_executable=self._docker_executable,
                    request=request,
                )
                _require_successful_capture(
                    scanner,
                    failure_kind=OfficialOAuthDockerFailureKind.CREDENTIAL_SCAN_FAILED,
                )
                if scanner.stderr:
                    raise OfficialOAuthDockerTransportFailed(
                        OfficialOAuthDockerFailureKind.CREDENTIAL_SCAN_FAILED
                    )
                values = _parse_secret_wire(scanner.stdout)
            result = BoundedCredentialSecretRead.from_mutable_values(
                values,
                credential_file_validated=True,
                transport_processes_reaped=(
                    prepare.process_reaped
                    and materialization.process_reaped
                    and cleanup.process_reaped
                    and scanner.process_reaped
                ),
                provider_output_buffers_cleared=True,
                raw_process_output_persisted=False,
            )
            completed = True
            return result
        finally:
            for capture in (prepare, materialization, cleanup, scanner):
                if capture is not None:
                    capture.clear()
            if not completed:
                for value in values:
                    _clear(value)


class DockerOfficialOAuthBootstrapExecutor:
    """Register an isolated official-login result before emitting success evidence."""

    def __init__(
        self,
        *,
        contracts: tuple[OfficialOAuthMaterializationContract, ...],
        transport: DockerOfficialOAuthTransport,
        interaction: OfficialOAuthUserInteraction | None = None,
        monotonic_clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if not _is_transport(transport):
            raise TypeError("transport must implement DockerOfficialOAuthTransport")
        if interaction is not None and not _is_interaction(interaction):
            raise TypeError("interaction must implement OfficialOAuthUserInteraction")
        if not callable(monotonic_clock):
            raise TypeError("monotonic_clock must be callable")
        _require_contract_tuple(contracts)
        self._contracts = contracts
        self._transport = transport
        self._interaction = interaction
        self._monotonic_clock = monotonic_clock

    def execute(
        self,
        *,
        target: ContainerCredentialStoreTarget,
        arguments: tuple[str, ...],
        timeout_seconds: float,
        secret_registrar: CredentialSecretRegistrar,
    ) -> CredentialBootstrapEvidence:
        contract = require_contract_for_target(self._contracts, target)
        if arguments != contract.official_cli_arguments:
            raise CredentialMaterializerUnavailable(
                "credential bootstrap arguments differ from the official CLI contract"
            )
        if type(secret_registrar) is not CredentialSecretRegistrar:
            raise TypeError("secret_registrar must be a CredentialSecretRegistrar")
        if self._interaction is None:
            raise OAuthBootstrapInteractionUnavailable(
                "official OAuth bootstrap requires explicit non-TTY user interaction"
            )
        deadline = _absolute_deadline(
            timeout_seconds=timeout_seconds,
            monotonic_clock=self._monotonic_clock,
        )
        request = DockerOfficialOAuthRequest.for_contract(
            contract=contract,
            target=target,
            operation=OfficialOAuthBootstrapOperation.INITIAL_BOOTSTRAP,
            absolute_work_deadline_monotonic=deadline,
        )
        read = self._transport.bootstrap(
            request=request,
            interaction=self._interaction,
            transient_secret_registrar=(secret_registrar.pre_relay_transient_registrar()),
        )
        if type(read) is not BoundedCredentialSecretRead:
            raise CredentialMaterializerUnavailable(
                "official OAuth transport returned invalid credential evidence"
            )
        try:
            registration = secret_registrar.register(
                owner=read.owner,
                generation=CredentialSecretGeneration.INITIAL_BOOTSTRAP,
                generation_id=f"bootstrap-{target.gateway_identity.identity_id}",
            )
            if not read.owner.destroyed:
                raise CredentialMaterializerUnavailable(
                    "credential owner was not cleared after registration"
                )
            plan = build_provider_credential_plan(
                identity=target.gateway_identity,
                target=target,
                profile_contract_id=contract.profile_contract_id,
                profile_content_sha256=contract.profile_content_sha256,
                requested_scopes=contract.requested_scopes,
                bootstrap_method=contract.bootstrap_method,
            )
            return CredentialBootstrapEvidence.registered(
                plan=plan,
                secret_registration=registration,
                credential_materialized_in_isolated_store=(read.credential_file_validated),
                ambient_provider_credential_source_read=False,
                project_credential_source_read=True,
                host_credential_source_mounted=False,
                project_credential_source_persisted=True,
                raw_credential_values_persisted_in_run_artifacts=False,
                raw_process_output_persisted=read.raw_process_output_persisted,
                bounded_secret_buffers_cleared=(
                    read.provider_output_buffers_cleared and read.owner.destroyed
                ),
            )
        finally:
            read.owner.destroy()


class DockerCredentialRotationRegistrar:
    """Rescan and register one current provider generation after stop, before seal."""

    def __init__(
        self,
        *,
        contracts: tuple[OfficialOAuthMaterializationContract, ...],
        transport: DockerOfficialOAuthTransport,
        monotonic_clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if not _is_transport(transport):
            raise TypeError("transport must implement DockerOfficialOAuthTransport")
        if not callable(monotonic_clock):
            raise TypeError("monotonic_clock must be callable")
        _require_contract_tuple(contracts)
        self._contracts = contracts
        self._transport = transport
        self._monotonic_clock = monotonic_clock

    def register_current_generation(
        self,
        *,
        plan: CredentialMaterializationPlan,
        secret_registrar: CredentialSecretRegistrar,
        generation_id: str,
        observation_point: CredentialRotationObservationPoint,
        timeout_seconds: float,
    ) -> CredentialRotationRegistrationRecord:
        contract = require_contract_for_plan(self._contracts, plan)
        if type(secret_registrar) is not CredentialSecretRegistrar:
            raise TypeError("secret_registrar must be a CredentialSecretRegistrar")
        if type(observation_point) is not CredentialRotationObservationPoint:
            raise TypeError("observation_point must be a CredentialRotationObservationPoint")
        if (
            not observation_point.agent_processes_stopped
            or observation_point.agent_phase_seal_started
        ):
            raise ValueError(
                "credential rotation must be observed after Agent stop and before seal"
            )
        deadline = _absolute_deadline(
            timeout_seconds=timeout_seconds,
            monotonic_clock=self._monotonic_clock,
        )
        request = DockerOfficialOAuthRequest.for_contract(
            contract=contract,
            target=plan.target,
            operation=OfficialOAuthBootstrapOperation.OAUTH_ROTATION,
            absolute_work_deadline_monotonic=deadline,
        )
        read = self._transport.read_current_credentials(request=request)
        if type(read) is not BoundedCredentialSecretRead:
            raise CredentialMaterializerUnavailable(
                "official OAuth transport returned invalid rotation evidence"
            )
        try:
            registration = secret_registrar.register(
                owner=read.owner,
                generation=CredentialSecretGeneration.OAUTH_ROTATION,
                generation_id=generation_id,
            )
            return CredentialRotationRegistrationRecord(
                coding_task_id=plan.coding_task_id,
                gateway_identity_id=plan.gateway_identity.identity_id,
                secret_registration=registration,
                after_agent_process_stop=True,
                before_agent_phase_seal=True,
                raw_process_output_persisted=read.raw_process_output_persisted,
                bounded_secret_buffers_cleared=(
                    read.provider_output_buffers_cleared and read.owner.destroyed
                ),
            )
        finally:
            read.owner.destroy()


def _absolute_deadline(
    *,
    timeout_seconds: float,
    monotonic_clock: Callable[[], float],
) -> float:
    if (
        isinstance(timeout_seconds, bool)
        or not isinstance(timeout_seconds, (int, float))
        or not math.isfinite(timeout_seconds)
        or timeout_seconds <= 0
    ):
        raise ValueError("timeout_seconds must be positive and finite")
    started = monotonic_clock()
    if (
        isinstance(started, bool)
        or not isinstance(started, (int, float))
        or not math.isfinite(started)
        or started < 0
    ):
        raise ValueError("monotonic clock returned an invalid value")
    deadline = float(started) + float(timeout_seconds)
    if not math.isfinite(deadline):
        raise ValueError("absolute work deadline is invalid")
    return deadline


def _resolve_absolute_work_deadline(
    *,
    timeout_seconds: float | None,
    absolute_deadline_monotonic: float | None,
    monotonic_clock: Callable[[], float],
) -> float:
    if (timeout_seconds is None) is (absolute_deadline_monotonic is None):
        raise ValueError(
            "provide exactly one of timeout_seconds or absolute_work_deadline_monotonic"
        )
    if timeout_seconds is not None:
        return _absolute_deadline(
            timeout_seconds=timeout_seconds,
            monotonic_clock=monotonic_clock,
        )
    if (
        isinstance(absolute_deadline_monotonic, bool)
        or not isinstance(absolute_deadline_monotonic, (int, float))
        or not math.isfinite(absolute_deadline_monotonic)
        or absolute_deadline_monotonic <= 0
    ):
        raise ValueError("absolute_work_deadline_monotonic must be positive and finite")
    now = monotonic_clock()
    if (
        isinstance(now, bool)
        or not isinstance(now, (int, float))
        or not math.isfinite(now)
        or now < 0
    ):
        raise ValueError("monotonic clock returned an invalid value")
    deadline = float(absolute_deadline_monotonic)
    if deadline <= float(now):
        raise TimeoutError("absolute work deadline expired")
    return deadline


def _is_transport(value: object) -> bool:
    return callable(getattr(value, "bootstrap", None)) and callable(
        getattr(value, "read_current_credentials", None)
    )


def _is_interaction(value: object) -> bool:
    return all(
        callable(getattr(value, name, None))
        for name in (
            "open_official_url",
            "read_claude_one_time_handoff",
            "present_codex_device_code",
        )
    )


def _require_contract_tuple(
    contracts: tuple[OfficialOAuthMaterializationContract, ...],
) -> None:
    if (
        type(contracts) is not tuple
        or not contracts
        or any(type(value) is not OfficialOAuthMaterializationContract for value in contracts)
        or len({value.provider for value in contracts}) != len(contracts)
    ):
        raise ValueError("contracts must contain one exact contract per provider")


def build_official_login_docker_arguments(
    *,
    docker_executable: PurePosixPath,
    request: DockerOfficialOAuthRequest,
) -> tuple[str, ...]:
    """Build the sole admitted non-TTY Docker exec for an official provider CLI."""

    _require_docker_executable(docker_executable)
    if (
        type(request) is not DockerOfficialOAuthRequest
        or request.operation is not OfficialOAuthBootstrapOperation.INITIAL_BOOTSTRAP
    ):
        raise TypeError("request must be an initial Docker OAuth request")
    environment_arguments = tuple(
        item
        for name, value in request.container_environment
        for item in ("--env", f"{name}={value}")
    )
    return (
        str(docker_executable),
        "exec",
        "--interactive",
        "--user",
        f"{request.agent_uid}:{request.agent_gid}",
        *environment_arguments,
        request.target.agent_container_id,
        *request.official_cli_arguments,
    )


def build_reusable_oauth_materialization_docker_arguments(
    *,
    docker_executable: PurePosixPath,
    plan: CredentialMaterializationPlan,
    claude_granted_scopes: tuple[str, ...] = (),
) -> tuple[str, ...]:
    """Build one secret-free ``docker exec -i`` project-source materialization."""

    request = _ReusableOAuthDockerRequest(
        plan=plan,
        absolute_work_deadline_monotonic=1.0,
    )
    return _build_reusable_oauth_materialization_arguments(
        docker_executable=docker_executable,
        request=request,
        claude_granted_scopes=claude_granted_scopes,
    )


def build_reusable_oauth_export_docker_arguments(
    *,
    docker_executable: PurePosixPath,
    plan: CredentialMaterializationPlan,
) -> tuple[str, ...]:
    """Build one secret-free bounded project-source rotation export."""

    request = _ReusableOAuthDockerRequest(
        plan=plan,
        absolute_work_deadline_monotonic=1.0,
    )
    return _build_reusable_oauth_export_arguments(
        docker_executable=docker_executable,
        request=request,
    )


def _build_reusable_oauth_materialization_arguments(
    *,
    docker_executable: PurePosixPath,
    request: _ReusableOAuthDockerRequest,
    claude_granted_scopes: tuple[str, ...],
) -> tuple[str, ...]:
    _require_docker_executable(docker_executable)
    if type(request) is not _ReusableOAuthDockerRequest:
        raise TypeError("request must be a reusable OAuth Docker request")
    if request.provider is AgentProvider.CLAUDE_CODE:
        granted_scopes = canonicalize_claude_granted_scopes(claude_granted_scopes)
    elif claude_granted_scopes == ():
        granted_scopes = ()
    else:
        raise ValueError("Codex reusable OAuth materialization has no Claude scopes")
    return (
        str(docker_executable),
        "exec",
        "--interactive",
        "--user",
        f"{request.agent_uid}:{request.agent_gid}",
        request.target.agent_container_id,
        "/usr/local/bin/python",
        "-I",
        "-c",
        _REUSABLE_CREDENTIAL_MATERIALIZER_SCRIPT,
        request.provider.value,
        str(request.credential_file_path),
        json.dumps(request.container_environment, separators=(",", ":")),
        json.dumps(granted_scopes, separators=(",", ":")),
    )


def _build_reusable_oauth_export_arguments(
    *,
    docker_executable: PurePosixPath,
    request: _ReusableOAuthExportRequest,
) -> tuple[str, ...]:
    _require_docker_executable(docker_executable)
    if type(request) not in (
        _ReusableOAuthDockerRequest,
        _EnrollmentOAuthDockerRequest,
    ):
        raise TypeError("request must be an admitted reusable OAuth export request")
    return (
        str(docker_executable),
        "exec",
        "--interactive",
        "--user",
        f"{request.agent_uid}:{request.agent_gid}",
        request.target.agent_container_id,
        "/usr/local/bin/python",
        "-I",
        "-c",
        _REUSABLE_CREDENTIAL_EXPORT_SCRIPT,
        request.provider.value,
        str(request.credential_file_path),
        json.dumps(request.container_environment, separators=(",", ":")),
    )


def build_credential_scan_docker_arguments(
    *,
    docker_executable: PurePosixPath,
    request: DockerOfficialOAuthRequest | _ReusableOAuthDockerRequest,
) -> tuple[str, ...]:
    """Build the fixed agent-uid credential scanner command."""

    _require_docker_executable(docker_executable)
    if type(request) not in (DockerOfficialOAuthRequest, _ReusableOAuthDockerRequest):
        raise TypeError("request must be an admitted OAuth Docker request")
    return (
        str(docker_executable),
        "exec",
        "--user",
        f"{request.agent_uid}:{request.agent_gid}",
        request.target.agent_container_id,
        "/usr/local/bin/python",
        "-I",
        "-c",
        _CREDENTIAL_SCANNER_SCRIPT,
        request.provider.value,
        str(request.credential_file_path),
        json.dumps(request.container_environment, separators=(",", ":")),
        json.dumps(request.requested_scopes, separators=(",", ":")),
    )


class SubprocessDockerOAuthProcessRunner(DockerOAuthProcessRunner):
    def __init__(
        self,
        *,
        process_factory: Callable[..., subprocess.Popen[bytes]] = subprocess.Popen,
        monotonic_clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if not callable(process_factory) or not callable(monotonic_clock):
            raise TypeError("process_factory and monotonic_clock must be callable")
        self._process_factory = process_factory
        self._monotonic_clock = monotonic_clock
        self._session_factory = _BoundedDockerExecSession

    def prepare_store(
        self,
        *,
        docker_executable: PurePosixPath,
        request: DockerOfficialOAuthRequest,
    ) -> DockerOAuthProcessCapture:
        arguments = (
            str(docker_executable),
            "exec",
            "--user",
            "0:0",
            request.target.agent_container_id,
            "/usr/local/bin/python",
            "-I",
            "-c",
            _PREPARE_STORE_SCRIPT,
            str(request.target.tmpfs_mount_root),
            str(request.credential_file_path.parent),
        )
        return self._run_noninteractive(
            arguments=arguments,
            absolute_deadline=request.absolute_work_deadline_monotonic,
        )

    def run_official_login(
        self,
        *,
        docker_executable: PurePosixPath,
        request: DockerOfficialOAuthRequest,
        interaction: OfficialOAuthUserInteraction,
        transient_secret_registrar: PreRelayTransientSecretRegistrar,
    ) -> DockerOAuthProcessCapture:
        if type(transient_secret_registrar) is not PreRelayTransientSecretRegistrar:
            raise TypeError("transient_secret_registrar must be a PreRelayTransientSecretRegistrar")
        arguments = build_official_login_docker_arguments(
            docker_executable=docker_executable,
            request=request,
        )
        try:
            operation_deadline = self._operation_deadline(request.absolute_work_deadline_monotonic)
            session = _BoundedDockerExecSession(
                arguments=arguments,
                process_factory=self._process_factory,
                host_environment=_isolated_docker_environment(),
                monotonic_clock=self._monotonic_clock,
                construction_reap_deadline=(request.absolute_work_deadline_monotonic),
            )
        except _DockerExecHostProcessReapUnproven:
            raise OfficialOAuthDockerTransportFailed(
                OfficialOAuthDockerFailureKind.OFFICIAL_LOGIN_COMPLETION_FAILED,
                operator_diagnostic_kind=(
                    OfficialOAuthOperatorDiagnosticKind.POST_LOGIN_PROCESS_QUIESCENCE_FAILED
                ),
            ) from None
        except OfficialOAuthDockerTransportFailed as error:
            raise _classify_docker_failure(
                error,
                fallback=(OfficialOAuthDockerFailureKind.AUTHORIZATION_CHALLENGE_UNAVAILABLE),
                allowed_failure_kinds=_AUTHORIZATION_CHALLENGE_FAILURE_KINDS,
            ) from None
        except (TimeoutError, OSError):
            raise OfficialOAuthDockerTransportFailed(
                OfficialOAuthDockerFailureKind.AUTHORIZATION_CHALLENGE_UNAVAILABLE
            ) from None
        provider_stop_attempted = False
        try:
            if request.provider is AgentProvider.CLAUDE_CODE:
                self._drive_claude_login(
                    session=session,
                    interaction=interaction,
                    transient_secret_registrar=transient_secret_registrar,
                    deadline=operation_deadline,
                )
            else:
                self._drive_codex_login(
                    session=session,
                    interaction=interaction,
                    request=request,
                    transient_secret_registrar=transient_secret_registrar,
                    deadline=operation_deadline,
                )
            try:
                provider_stop_attempted = True
                self._stop_provider_processes(
                    docker_executable=docker_executable,
                    request=request,
                )
            except (OfficialOAuthDockerTransportFailed, TimeoutError, OSError):
                raise OfficialOAuthDockerTransportFailed(
                    OfficialOAuthDockerFailureKind.OFFICIAL_LOGIN_COMPLETION_FAILED,
                    operator_diagnostic_kind=(
                        OfficialOAuthOperatorDiagnosticKind.POST_LOGIN_PROCESS_QUIESCENCE_FAILED
                    ),
                ) from None
            try:
                return session.take_capture()
            except (OfficialOAuthDockerTransportFailed, TimeoutError, OSError):
                raise OfficialOAuthDockerTransportFailed(
                    OfficialOAuthDockerFailureKind.OFFICIAL_LOGIN_COMPLETION_FAILED,
                    operator_diagnostic_kind=(
                        OfficialOAuthOperatorDiagnosticKind.PROVIDER_COMPLETION_TIMEOUT_OR_TRANSPORT_FAILED
                    ),
                ) from None
        except BaseException:
            try:
                host_exec_reaped = session.terminate_and_reap(
                    request.absolute_work_deadline_monotonic
                )
            except BaseException:
                host_exec_reaped = False
            if host_exec_reaped is not True:
                raise OfficialOAuthDockerTransportFailed(
                    OfficialOAuthDockerFailureKind.OFFICIAL_LOGIN_COMPLETION_FAILED,
                    operator_diagnostic_kind=(
                        OfficialOAuthOperatorDiagnosticKind.POST_LOGIN_PROCESS_QUIESCENCE_FAILED
                    ),
                ) from None
            if not provider_stop_attempted:
                try:
                    self._stop_provider_processes(
                        docker_executable=docker_executable,
                        request=request,
                    )
                except _DockerExecHostProcessReapUnproven:
                    raise OfficialOAuthDockerTransportFailed(
                        OfficialOAuthDockerFailureKind.OFFICIAL_LOGIN_COMPLETION_FAILED,
                        operator_diagnostic_kind=(
                            OfficialOAuthOperatorDiagnosticKind.POST_LOGIN_PROCESS_QUIESCENCE_FAILED
                        ),
                    ) from None
                except BaseException:
                    pass
            raise

    def read_credentials(
        self,
        *,
        docker_executable: PurePosixPath,
        request: DockerOfficialOAuthRequest,
    ) -> DockerOAuthProcessCapture:
        return self._run_noninteractive(
            arguments=build_credential_scan_docker_arguments(
                docker_executable=docker_executable,
                request=request,
            ),
            absolute_deadline=request.absolute_work_deadline_monotonic,
        )

    def materialize_codex_auth_json(
        self,
        *,
        docker_executable: PurePosixPath,
        request: _ReusableOAuthDockerRequest,
        auth_json: bytearray,
    ) -> DockerOAuthProcessCapture:
        if (
            type(request) is not _ReusableOAuthDockerRequest
            or request.provider is not AgentProvider.CODEX
        ):
            raise TypeError("Codex materialization requires one Codex project-source request")
        if type(auth_json) is not bytearray or not 1 <= len(auth_json) <= MAXIMUM_OAUTH_IO_BYTES:
            raise ValueError("auth_json must be one mutable bounded buffer")
        return self._run_document_input(
            arguments=_build_reusable_oauth_materialization_arguments(
                docker_executable=docker_executable,
                request=request,
                claude_granted_scopes=(),
            ),
            payload=auth_json,
            absolute_deadline=request.absolute_work_deadline_monotonic,
        )

    def materialize_claude_refresh_token(
        self,
        *,
        docker_executable: PurePosixPath,
        request: _ReusableOAuthDockerRequest,
        refresh_token: bytearray,
        granted_scopes: tuple[str, ...],
    ) -> DockerOAuthProcessCapture:
        if (
            type(request) is not _ReusableOAuthDockerRequest
            or request.provider is not AgentProvider.CLAUDE_CODE
        ):
            raise TypeError("Claude materialization requires one Claude project-source request")
        granted_scopes = canonicalize_claude_granted_scopes(granted_scopes)
        if type(refresh_token) is not bytearray or not 16 <= len(refresh_token) <= 16 * 1024:
            raise ValueError("refresh_token must be one mutable bounded buffer")
        return self._run_document_input(
            arguments=_build_reusable_oauth_materialization_arguments(
                docker_executable=docker_executable,
                request=request,
                claude_granted_scopes=granted_scopes,
            ),
            payload=refresh_token,
            absolute_deadline=request.absolute_work_deadline_monotonic,
        )

    def export_rotation_payload(
        self,
        *,
        docker_executable: PurePosixPath,
        request: _ReusableOAuthExportRequest,
    ) -> DockerOAuthProcessCapture:
        if type(request) not in (
            _ReusableOAuthDockerRequest,
            _EnrollmentOAuthDockerRequest,
        ):
            raise TypeError("rotation export requires one admitted export request")
        return self._run_noninteractive(
            arguments=_build_reusable_oauth_export_arguments(
                docker_executable=docker_executable,
                request=request,
            ),
            absolute_deadline=request.absolute_work_deadline_monotonic,
        )

    def stop_reusable_provider_processes(
        self,
        *,
        docker_executable: PurePosixPath,
        request: _ReusableOAuthDockerRequest,
    ) -> DockerOAuthProcessCapture:
        """Kill and prove absence of all Agent-uid provider descendants."""

        if type(request) is not _ReusableOAuthDockerRequest:
            raise TypeError("provider cleanup requires one project-source request")
        deadlines = _ReusableProviderDeadlinePartition.from_absolute(
            request.absolute_work_deadline_monotonic
        )
        now = self._monotonic_clock()
        operation_deadline = min(
            now + _REUSABLE_PROVIDER_STOP_OPERATION_TIMEOUT_SECONDS,
            deadlines.stop_operation_ceiling,
        )
        if (
            not math.isfinite(now)
            or not math.isfinite(operation_deadline)
            or operation_deadline <= now
        ):
            raise TimeoutError("official OAuth work deadline expired")
        return self._run_noninteractive_with_deadlines(
            arguments=(
                str(docker_executable),
                "exec",
                "--user",
                "0:0",
                request.target.agent_container_id,
                *build_provider_process_control_python_arguments(
                    mode=PROVIDER_PROCESS_STOP_SILENT_MODE
                ),
            ),
            operation_deadline=operation_deadline,
            termination_timeout_seconds=(_REUSABLE_PROVIDER_STOP_HOST_EXEC_REAP_TIMEOUT_SECONDS),
            termination_deadline_ceiling=deadlines.absolute_deadline,
        )

    def _run_document_input(
        self,
        *,
        arguments: tuple[str, ...],
        payload: bytearray,
        absolute_deadline: float,
    ) -> DockerOAuthProcessCapture:
        deadlines = _ReusableProviderDeadlinePartition.from_absolute(absolute_deadline)
        now = self._monotonic_clock()
        if not math.isfinite(now) or deadlines.provider_work_deadline <= now:
            raise TimeoutError("official OAuth work deadline expired")
        session = self._session_factory(
            arguments=arguments,
            process_factory=self._process_factory,
            host_environment=_isolated_docker_environment(),
            monotonic_clock=self._monotonic_clock,
            construction_reap_deadline=min(
                now + _REUSABLE_PROVIDER_HOST_EXEC_REAP_TIMEOUT_SECONDS,
                deadlines.provider_reap_ceiling,
            ),
        )
        try:
            session.write_bounded_input(payload, deadlines.provider_work_deadline)
            session.close_input()
            session.wait(deadlines.provider_work_deadline)
            return session.take_capture()
        except BaseException:
            reap_deadline = min(
                self._monotonic_clock() + _REUSABLE_PROVIDER_HOST_EXEC_REAP_TIMEOUT_SECONDS,
                deadlines.provider_reap_ceiling,
            )
            try:
                reaped = session.terminate_and_reap(reap_deadline)
            except BaseException:
                reaped = False
            if reaped is not True:
                raise _DockerExecHostProcessReapUnproven() from None
            raise

    def _run_noninteractive(
        self,
        *,
        arguments: tuple[str, ...],
        absolute_deadline: float,
    ) -> DockerOAuthProcessCapture:
        operation_deadline = self._operation_deadline(absolute_deadline)
        return self._run_noninteractive_with_deadlines(
            arguments=arguments,
            operation_deadline=operation_deadline,
            termination_timeout_seconds=None,
            termination_deadline_ceiling=absolute_deadline,
        )

    def _run_noninteractive_with_deadlines(
        self,
        *,
        arguments: tuple[str, ...],
        operation_deadline: float,
        termination_timeout_seconds: float | None,
        termination_deadline_ceiling: float,
    ) -> DockerOAuthProcessCapture:
        now = self._monotonic_clock()
        if (
            not all(
                math.isfinite(value)
                for value in (
                    now,
                    operation_deadline,
                    termination_deadline_ceiling,
                )
            )
            or operation_deadline <= now
            or termination_deadline_ceiling < operation_deadline
            or (
                termination_timeout_seconds is not None
                and (
                    not math.isfinite(termination_timeout_seconds)
                    or termination_timeout_seconds <= 0
                )
            )
        ):
            raise TimeoutError("official OAuth work deadline expired")
        session = self._session_factory(
            arguments=arguments,
            process_factory=self._process_factory,
            host_environment=_isolated_docker_environment(),
            monotonic_clock=self._monotonic_clock,
            construction_reap_deadline=(
                termination_deadline_ceiling
                if termination_timeout_seconds is None
                else min(
                    now + termination_timeout_seconds,
                    termination_deadline_ceiling,
                )
            ),
        )
        try:
            session.close_input()
            session.wait(operation_deadline)
            return session.take_capture()
        except BaseException:
            termination_deadline = termination_deadline_ceiling
            if termination_timeout_seconds is not None:
                termination_deadline = min(
                    self._monotonic_clock() + termination_timeout_seconds,
                    termination_deadline_ceiling,
                )
            try:
                reaped = session.terminate_and_reap(termination_deadline)
            except BaseException:
                reaped = False
            if reaped is not True:
                raise _DockerExecHostProcessReapUnproven() from None
            raise

    def _drive_claude_login(
        self,
        *,
        session: _BoundedDockerExecSession,
        interaction: OfficialOAuthUserInteraction,
        transient_secret_registrar: PreRelayTransientSecretRegistrar,
        deadline: float,
    ) -> None:
        try:
            authorization = session.wait_for_claude_authorization_url(deadline)
        except OfficialOAuthDockerTransportFailed as error:
            raise _classify_docker_failure(
                error,
                fallback=(OfficialOAuthDockerFailureKind.AUTHORIZATION_CHALLENGE_UNAVAILABLE),
                allowed_failure_kinds=_AUTHORIZATION_CHALLENGE_FAILURE_KINDS,
            ) from None
        except (TimeoutError, OSError):
            raise OfficialOAuthDockerTransportFailed(
                OfficialOAuthDockerFailureKind.AUTHORIZATION_CHALLENGE_UNAVAILABLE
            ) from None
        try:
            if transient_secret_registrar.register(owner=authorization.transient_secret_owner) != 2:
                raise OfficialOAuthDockerTransportFailed(
                    OfficialOAuthDockerFailureKind.UNEXPECTED_INTERNAL_FAILURE
                )
        finally:
            authorization.destroy()
        try:
            official_url_opened = interaction.open_official_url(authorization.authorization_url)
        except Exception:
            raise _OfficialOAuthUserInteractionFailed(
                OfficialOAuthOperatorDiagnosticKind.HANDOFF_UI_UNAVAILABLE
            ) from None
        if official_url_opened is not True:
            raise _OfficialOAuthUserInteractionFailed(
                OfficialOAuthOperatorDiagnosticKind.HANDOFF_UI_UNAVAILABLE
            )
        try:
            handoff = interaction.read_claude_one_time_handoff(
                MAXIMUM_CLAUDE_HANDOFF_BYTES,
                timeout_seconds=self._interaction_timeout_seconds(deadline),
            )
        except Exception:
            raise _OfficialOAuthUserInteractionFailed(
                OfficialOAuthOperatorDiagnosticKind.HANDOFF_UI_UNAVAILABLE
            ) from None
        if type(handoff) is not bytearray:
            raise _OfficialOAuthUserInteractionFailed(
                OfficialOAuthOperatorDiagnosticKind.HANDOFF_SHAPE_OR_STATE_REJECTED
            )
        try:
            try:
                try:
                    handoff_values = _parse_claude_one_time_handoff(
                        handoff,
                        expected_state=authorization.state,
                    )
                except OAuthBootstrapInteractionUnavailable:
                    raise _OfficialOAuthUserInteractionFailed(
                        OfficialOAuthOperatorDiagnosticKind.HANDOFF_SHAPE_OR_STATE_REJECTED
                    ) from None
                _register_transient_values(
                    transient_secret_registrar,
                    handoff_values,
                )
                try:
                    session.write(handoff)
                    session.write(b"\n")
                    session.close_input()
                except (OfficialOAuthDockerTransportFailed, TimeoutError, OSError, ValueError):
                    raise OfficialOAuthDockerTransportFailed(
                        OfficialOAuthDockerFailureKind.OFFICIAL_LOGIN_COMPLETION_FAILED,
                        operator_diagnostic_kind=(
                            OfficialOAuthOperatorDiagnosticKind.PROVIDER_STDIN_WRITE_FAILED
                        ),
                    ) from None
                try:
                    session.wait(deadline)
                except (OfficialOAuthDockerTransportFailed, TimeoutError, OSError):
                    raise OfficialOAuthDockerTransportFailed(
                        OfficialOAuthDockerFailureKind.OFFICIAL_LOGIN_COMPLETION_FAILED,
                        operator_diagnostic_kind=(
                            OfficialOAuthOperatorDiagnosticKind.PROVIDER_COMPLETION_TIMEOUT_OR_TRANSPORT_FAILED
                        ),
                    ) from None
                if session.returncode != 0:
                    raise OfficialOAuthDockerTransportFailed(
                        OfficialOAuthDockerFailureKind.OFFICIAL_LOGIN_COMPLETION_FAILED,
                        operator_diagnostic_kind=(
                            OfficialOAuthOperatorDiagnosticKind.PROVIDER_PROCESS_NONZERO
                        ),
                    )
            except OfficialOAuthDockerTransportFailed as error:
                raise _classify_docker_failure(
                    error,
                    fallback=(OfficialOAuthDockerFailureKind.OFFICIAL_LOGIN_COMPLETION_FAILED),
                    allowed_failure_kinds=(_OFFICIAL_LOGIN_COMPLETION_FAILURE_KINDS),
                ) from None
        finally:
            _clear(handoff)

    def _drive_codex_login(
        self,
        *,
        session: _BoundedDockerExecSession,
        interaction: OfficialOAuthUserInteraction,
        request: DockerOfficialOAuthRequest,
        transient_secret_registrar: PreRelayTransientSecretRegistrar,
        deadline: float,
    ) -> None:
        try:
            session.write(
                _canonical_json_line(
                    {
                        "id": 1,
                        "method": "initialize",
                        "params": {
                            "capabilities": {
                                "optOutNotificationMethods": [
                                    "account/updated",
                                    "configWarning",
                                    "remoteControl/status/changed",
                                ]
                            },
                            "clientInfo": {
                                "name": "agent-memory-lab",
                                "title": "Agent Memory Lab",
                                "version": "v8.1",
                            },
                        },
                    }
                )
            )
            initialized = session.read_strict_json_line(deadline)
            expected_user_agent = request.expected_codex_app_server_user_agent
            if not _valid_codex_initialize(initialized, expected_user_agent):
                raise OfficialOAuthDockerTransportFailed(
                    OfficialOAuthDockerFailureKind.AUTHORIZATION_CHALLENGE_UNAVAILABLE
                )
            session.write(_canonical_json_line({"method": "initialized", "params": {}}))
            session.write(
                _canonical_json_line(
                    {
                        "id": 2,
                        "method": "account/login/start",
                        "params": {"type": "chatgptDeviceCode"},
                    }
                )
            )
            started = session.read_strict_json_line(deadline)
            login_id, user_code = _parse_codex_device_prompt(started)
            _register_transient_values(
                transient_secret_registrar,
                (login_id, user_code),
            )
            if (
                interaction.present_codex_device_code(
                    verification_url=CODEX_DEVICE_VERIFICATION_URL,
                    user_code=user_code,
                    timeout_seconds=self._interaction_timeout_seconds(deadline),
                )
                is not True
            ):
                raise OAuthBootstrapInteractionUnavailable(
                    "Codex official device code was not accepted"
                )
        except OfficialOAuthDockerTransportFailed as error:
            raise _classify_docker_failure(
                error,
                fallback=(OfficialOAuthDockerFailureKind.AUTHORIZATION_CHALLENGE_UNAVAILABLE),
                allowed_failure_kinds=_AUTHORIZATION_CHALLENGE_FAILURE_KINDS,
            ) from None
        except (TimeoutError, OSError):
            raise OfficialOAuthDockerTransportFailed(
                OfficialOAuthDockerFailureKind.AUTHORIZATION_CHALLENGE_UNAVAILABLE
            ) from None
        try:
            completed = session.read_strict_json_line(deadline)
            if not _valid_codex_login_completion(completed, login_id):
                raise OfficialOAuthDockerTransportFailed(
                    OfficialOAuthDockerFailureKind.OFFICIAL_LOGIN_COMPLETION_FAILED,
                    operator_diagnostic_kind=(
                        OfficialOAuthOperatorDiagnosticKind.PROVIDER_COMPLETION_SHAPE_REJECTED
                    ),
                )
            session.close_input()
            session.wait(deadline)
            if session.returncode != 0:
                raise OfficialOAuthDockerTransportFailed(
                    OfficialOAuthDockerFailureKind.OFFICIAL_LOGIN_COMPLETION_FAILED,
                    operator_diagnostic_kind=(
                        OfficialOAuthOperatorDiagnosticKind.PROVIDER_PROCESS_NONZERO
                    ),
                )
            if session.stderr:
                raise OfficialOAuthDockerTransportFailed(
                    OfficialOAuthDockerFailureKind.OFFICIAL_LOGIN_COMPLETION_FAILED,
                    operator_diagnostic_kind=(
                        OfficialOAuthOperatorDiagnosticKind.PROVIDER_STDERR_PRESENT
                    ),
                )
        except OfficialOAuthDockerTransportFailed as error:
            raise _classify_docker_failure(
                error,
                fallback=(OfficialOAuthDockerFailureKind.OFFICIAL_LOGIN_COMPLETION_FAILED),
                allowed_failure_kinds=(_OFFICIAL_LOGIN_COMPLETION_FAILURE_KINDS),
            ) from None
        except (TimeoutError, OSError):
            raise OfficialOAuthDockerTransportFailed(
                OfficialOAuthDockerFailureKind.OFFICIAL_LOGIN_COMPLETION_FAILED,
                operator_diagnostic_kind=(
                    OfficialOAuthOperatorDiagnosticKind.PROVIDER_COMPLETION_TIMEOUT_OR_TRANSPORT_FAILED
                ),
            ) from None

    def _operation_deadline(self, absolute_deadline: float) -> float:
        now = self._monotonic_clock()
        remaining = absolute_deadline - now
        if not math.isfinite(remaining) or remaining <= 0.1:
            raise TimeoutError("official OAuth work deadline expired")
        cleanup_reserve = min(2.0, max(0.1, remaining / 10.0))
        return absolute_deadline - cleanup_reserve

    def _interaction_timeout_seconds(self, operation_deadline: float) -> float:
        now = self._monotonic_clock()
        if isinstance(now, bool) or not isinstance(now, (int, float)) or not math.isfinite(now):
            raise OAuthBootstrapInteractionUnavailable(
                "official OAuth user interaction deadline is unavailable"
            )
        remaining = (
            operation_deadline
            - float(now)
            - OFFICIAL_OAUTH_LOGIN_COMPLETION_RESERVE_SECONDS
            - OFFICIAL_OAUTH_USER_INTERACTION_CLEANUP_RESERVE_SECONDS
        )
        if not math.isfinite(remaining) or remaining <= 0:
            raise OAuthBootstrapInteractionUnavailable(
                "official OAuth user interaction deadline expired"
            )
        return remaining

    def _stop_provider_processes(
        self,
        *,
        docker_executable: PurePosixPath,
        request: DockerOfficialOAuthRequest,
    ) -> None:
        cleanup = self._run_noninteractive(
            arguments=(
                str(docker_executable),
                "exec",
                "--user",
                "0:0",
                request.target.agent_container_id,
                *build_provider_process_control_python_arguments(
                    mode=PROVIDER_PROCESS_STOP_SILENT_MODE
                ),
            ),
            absolute_deadline=request.absolute_work_deadline_monotonic,
        )
        try:
            if cleanup.returncode != 0 or cleanup.stdout or cleanup.stderr:
                raise OfficialOAuthDockerTransportFailed(
                    OfficialOAuthDockerFailureKind.UNEXPECTED_INTERNAL_FAILURE
                )
        finally:
            cleanup.clear()


class _BoundedDockerExecSession:
    def __init__(
        self,
        *,
        arguments: tuple[str, ...],
        process_factory: Callable[..., subprocess.Popen[bytes]],
        host_environment: Mapping[str, str],
        monotonic_clock: Callable[[], float],
        construction_reap_deadline: float,
    ) -> None:
        if (
            isinstance(construction_reap_deadline, bool)
            or not isinstance(construction_reap_deadline, (int, float))
            or not math.isfinite(construction_reap_deadline)
        ):
            raise ValueError("construction_reap_deadline must be finite")
        self._clock = monotonic_clock
        self.stdout = bytearray()
        self.stderr = bytearray()
        self._stdout_line_offset = 0
        self._reaped = False
        self._capture_taken = False
        self._process = process_factory(
            list(arguments),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=dict(host_environment),
            start_new_session=True,
            close_fds=True,
        )
        try:
            if (
                self._process.stdin is None
                or self._process.stdout is None
                or self._process.stderr is None
            ):
                raise OfficialOAuthDockerTransportFailed(
                    OfficialOAuthDockerFailureKind.UNEXPECTED_INTERNAL_FAILURE
                )
            os.set_blocking(self._process.stdout.fileno(), False)
            os.set_blocking(self._process.stderr.fileno(), False)
        except BaseException:
            try:
                reaped = self._kill_and_reap(construction_reap_deadline)
            except BaseException:
                reaped = False
            self.close_input()
            with suppress(BaseException):
                self._close_pipes()
            _clear(self.stdout)
            _clear(self.stderr)
            if reaped is not True:
                raise _DockerExecHostProcessReapUnproven() from None
            raise

    @property
    def returncode(self) -> int | None:
        return self._process.poll()

    def write(self, value: bytes | bytearray) -> None:
        if type(value) not in (bytes, bytearray) or not value:
            raise OfficialOAuthDockerTransportFailed(
                OfficialOAuthDockerFailureKind.UNEXPECTED_INTERNAL_FAILURE
            )
        assert self._process.stdin is not None
        try:
            self._process.stdin.write(value)
            self._process.stdin.flush()
        except (BrokenPipeError, OSError, ValueError):
            raise OfficialOAuthDockerTransportFailed(
                OfficialOAuthDockerFailureKind.UNEXPECTED_INTERNAL_FAILURE
            ) from None

    def write_bounded_input(
        self,
        value: bytes | bytearray,
        deadline: float,
    ) -> None:
        """Pump one bounded document without allowing a blocking stdin write."""

        if type(value) not in (bytes, bytearray) or not 1 <= len(value) <= MAXIMUM_OAUTH_IO_BYTES:
            raise OfficialOAuthDockerTransportFailed(
                OfficialOAuthDockerFailureKind.UNEXPECTED_INTERNAL_FAILURE
            )
        assert self._process.stdin is not None
        assert self._process.stdout is not None
        assert self._process.stderr is not None
        input_descriptor = self._process.stdin.fileno()
        os.set_blocking(input_descriptor, False)
        offset = 0
        with selectors.DefaultSelector() as selector:
            selector.register(
                self._process.stdout,
                selectors.EVENT_READ,
                self.stdout,
            )
            selector.register(
                self._process.stderr,
                selectors.EVENT_READ,
                self.stderr,
            )
            selector.register(self._process.stdin, selectors.EVENT_WRITE, None)
            while offset < len(value):
                remaining = deadline - self._clock()
                if not math.isfinite(remaining) or remaining <= 0:
                    raise TimeoutError("official OAuth work deadline expired")
                if self._process.poll() is not None:
                    self._drain_available()
                    raise OfficialOAuthDockerTransportFailed(
                        OfficialOAuthDockerFailureKind.UNEXPECTED_INTERNAL_FAILURE
                    )
                events = selector.select(min(0.05, remaining))
                for key, mask in events:
                    if key.fileobj is self._process.stdin:
                        if mask & selectors.EVENT_WRITE:
                            try:
                                written = os.write(
                                    input_descriptor,
                                    memoryview(value)[offset:],
                                )
                            except BlockingIOError:
                                continue
                            except (BrokenPipeError, OSError):
                                raise OfficialOAuthDockerTransportFailed(
                                    OfficialOAuthDockerFailureKind.UNEXPECTED_INTERNAL_FAILURE
                                ) from None
                            if written <= 0:
                                raise OfficialOAuthDockerTransportFailed(
                                    OfficialOAuthDockerFailureKind.UNEXPECTED_INTERNAL_FAILURE
                                )
                            offset += written
                        continue
                    self._read_pipe(key.fileobj.fileno(), key.data)

    def close_input(self) -> None:
        stream = self._process.stdin
        if stream is not None and not stream.closed:
            with suppress(BrokenPipeError, OSError, ValueError):
                stream.close()

    def wait_for_claude_authorization_url(
        self,
        deadline: float,
    ) -> ParsedClaudeAuthorizationUrl:
        while True:
            value = _extract_claude_authorization_url(self.stdout, self.stderr)
            if value is not None:
                return value
            if self._process.poll() is not None:
                self._drain_available()
                value = _extract_claude_authorization_url(self.stdout, self.stderr)
                if value is not None:
                    return value
                raise OfficialOAuthDockerTransportFailed(
                    OfficialOAuthDockerFailureKind.AUTHORIZATION_CHALLENGE_UNAVAILABLE
                )
            self._read_once(deadline)

    def read_strict_json_line(self, deadline: float) -> dict[str, object]:
        while True:
            newline = self.stdout.find(b"\n", self._stdout_line_offset)
            if newline >= 0:
                line = self.stdout[self._stdout_line_offset : newline]
                self._stdout_line_offset = newline + 1
                if not line or len(line) > MAXIMUM_OAUTH_IO_BYTES:
                    raise OfficialOAuthDockerTransportFailed(
                        OfficialOAuthDockerFailureKind.UNEXPECTED_INTERNAL_FAILURE
                    )
                return _strict_json_object(line)
            if self._process.poll() is not None:
                self._drain_available()
                newline = self.stdout.find(b"\n", self._stdout_line_offset)
                if newline < 0:
                    raise OfficialOAuthDockerTransportFailed(
                        OfficialOAuthDockerFailureKind.UNEXPECTED_INTERNAL_FAILURE
                    )
                continue
            self._read_once(deadline)

    def wait(self, deadline: float) -> None:
        while self._process.poll() is None:
            self._read_once(deadline)
        self._drain_available()
        try:
            self._process.wait(timeout=0)
        except subprocess.TimeoutExpired:
            raise OfficialOAuthDockerTransportFailed(
                OfficialOAuthDockerFailureKind.UNEXPECTED_INTERNAL_FAILURE
            ) from None
        self._reaped = True
        self._close_pipes()

    def take_capture(self) -> DockerOAuthProcessCapture:
        if self._capture_taken or not self._reaped or self._process.returncode is None:
            raise OfficialOAuthDockerTransportFailed(
                OfficialOAuthDockerFailureKind.UNEXPECTED_INTERNAL_FAILURE
            )
        self._capture_taken = True
        result = DockerOAuthProcessCapture(
            returncode=self._process.returncode,
            stdout=self.stdout,
            stderr=self.stderr,
            process_reaped=True,
        )
        self.stdout = bytearray()
        self.stderr = bytearray()
        return result

    def terminate_and_reap(self, deadline: float) -> bool:
        reaped = self._kill_and_reap(deadline)
        with suppress(BaseException):
            self._drain_available()
        self.close_input()
        self._close_pipes()
        _clear(self.stdout)
        _clear(self.stderr)
        return reaped

    def _kill_and_reap(self, deadline: float) -> bool:
        if self._process.poll() is None:
            with suppress(ProcessLookupError, PermissionError):
                os.killpg(self._process.pid, signal.SIGKILL)
            with suppress(ProcessLookupError):
                self._process.kill()
        remaining = max(0.0, deadline - self._clock())
        try:
            self._process.wait(timeout=remaining)
            self._reaped = True
        except subprocess.TimeoutExpired:
            self._reaped = False
        return self._reaped

    def _read_once(self, deadline: float) -> None:
        remaining = deadline - self._clock()
        if not math.isfinite(remaining) or remaining <= 0:
            raise TimeoutError("official OAuth work deadline expired")
        assert self._process.stdout is not None
        assert self._process.stderr is not None
        with selectors.DefaultSelector() as selector:
            selector.register(self._process.stdout, selectors.EVENT_READ, self.stdout)
            selector.register(self._process.stderr, selectors.EVENT_READ, self.stderr)
            events = selector.select(min(0.05, remaining))
        for key, _mask in events:
            self._read_pipe(key.fileobj.fileno(), key.data)

    def _drain_available(self) -> None:
        assert self._process.stdout is not None
        assert self._process.stderr is not None
        for stream, target in (
            (self._process.stdout, self.stdout),
            (self._process.stderr, self.stderr),
        ):
            while self._read_pipe(stream.fileno(), target):
                pass

    def _read_pipe(self, descriptor: int, target: bytearray) -> bool:
        try:
            chunk = os.read(descriptor, min(64 * 1024, MAXIMUM_OAUTH_IO_BYTES + 1))
        except BlockingIOError:
            return False
        if not chunk:
            return False
        target.extend(chunk)
        if len(self.stdout) + len(self.stderr) > MAXIMUM_OAUTH_IO_BYTES:
            raise OfficialOAuthDockerTransportFailed(
                OfficialOAuthDockerFailureKind.UNEXPECTED_INTERNAL_FAILURE
            )
        return True

    def _close_pipes(self) -> None:
        for stream in (
            self._process.stdin,
            self._process.stdout,
            self._process.stderr,
        ):
            if stream is not None and not stream.closed:
                with suppress(OSError):
                    stream.close()


def _require_successful_capture(
    value: DockerOAuthProcessCapture,
    *,
    failure_kind: OfficialOAuthDockerFailureKind = (
        OfficialOAuthDockerFailureKind.UNEXPECTED_INTERNAL_FAILURE
    ),
) -> None:
    if type(failure_kind) is not OfficialOAuthDockerFailureKind:
        raise TypeError("failure_kind must be an OfficialOAuthDockerFailureKind")
    if type(value) is not DockerOAuthProcessCapture:
        raise OfficialOAuthDockerTransportFailed(failure_kind)
    if not value.process_reaped or value.returncode != 0:
        raise OfficialOAuthDockerTransportFailed(failure_kind)


def _run_docker_phase(
    operation: Callable[[], DockerOAuthProcessCapture],
    *,
    failure_kind: OfficialOAuthDockerFailureKind,
    allowed_failure_kinds: frozenset[OfficialOAuthDockerFailureKind],
) -> DockerOAuthProcessCapture:
    """Close Timeout/OSError plus generic transport failures at one exact phase."""

    if not callable(operation):
        raise TypeError("operation must be callable")
    _require_phase_failure_kinds(
        fallback=failure_kind,
        allowed_failure_kinds=allowed_failure_kinds,
    )
    try:
        return operation()
    except OfficialOAuthDockerTransportFailed as error:
        raise _classify_docker_failure(
            error,
            fallback=failure_kind,
            allowed_failure_kinds=allowed_failure_kinds,
        ) from None
    except (TimeoutError, OSError):
        raise OfficialOAuthDockerTransportFailed(failure_kind) from None


def _classify_docker_failure(
    error: OfficialOAuthDockerTransportFailed,
    *,
    fallback: OfficialOAuthDockerFailureKind,
    allowed_failure_kinds: frozenset[OfficialOAuthDockerFailureKind],
) -> OfficialOAuthDockerTransportFailed:
    """Preserve only a kind admitted by the exact current phase."""

    if type(error) is not OfficialOAuthDockerTransportFailed:
        raise TypeError("error must be an OfficialOAuthDockerTransportFailed")
    _require_phase_failure_kinds(
        fallback=fallback,
        allowed_failure_kinds=allowed_failure_kinds,
    )
    if error.kind in allowed_failure_kinds:
        return error
    return OfficialOAuthDockerTransportFailed(fallback)


def _require_phase_failure_kinds(
    *,
    fallback: OfficialOAuthDockerFailureKind,
    allowed_failure_kinds: frozenset[OfficialOAuthDockerFailureKind],
) -> None:
    if type(fallback) is not OfficialOAuthDockerFailureKind:
        raise TypeError("fallback must be an OfficialOAuthDockerFailureKind")
    if (
        type(allowed_failure_kinds) is not frozenset
        or not allowed_failure_kinds
        or any(type(kind) is not OfficialOAuthDockerFailureKind for kind in allowed_failure_kinds)
        or fallback not in allowed_failure_kinds
        or OfficialOAuthDockerFailureKind.CREDENTIAL_CAPTURE_FAILED in allowed_failure_kinds
    ):
        raise ValueError("allowed failure kinds must be exact for one current phase")


def _require_empty_successful_capture(
    value: DockerOAuthProcessCapture,
    *,
    failure_kind: OfficialOAuthDockerFailureKind = (
        OfficialOAuthDockerFailureKind.UNEXPECTED_INTERNAL_FAILURE
    ),
) -> None:
    _require_successful_capture(value, failure_kind=failure_kind)
    if value.stdout or value.stderr:
        raise OfficialOAuthDockerTransportFailed(failure_kind)


def _parse_secret_wire(value: bytearray) -> tuple[bytearray, ...]:
    if type(value) is not bytearray or not value.startswith(_SECRET_WIRE_HEADER):
        raise OfficialOAuthDockerTransportFailed(
            OfficialOAuthDockerFailureKind.UNEXPECTED_INTERNAL_FAILURE
        )
    offset = len(_SECRET_WIRE_HEADER)
    if len(value) < offset + 2:
        raise OfficialOAuthDockerTransportFailed(
            OfficialOAuthDockerFailureKind.UNEXPECTED_INTERNAL_FAILURE
        )
    count = struct.unpack_from(">H", value, offset)[0]
    offset += 2
    if not 1 <= count <= 8:
        raise OfficialOAuthDockerTransportFailed(
            OfficialOAuthDockerFailureKind.UNEXPECTED_INTERNAL_FAILURE
        )
    result: list[bytearray] = []
    try:
        for _index in range(count):
            if len(value) < offset + 4:
                raise OfficialOAuthDockerTransportFailed(
                    OfficialOAuthDockerFailureKind.UNEXPECTED_INTERNAL_FAILURE
                )
            length = struct.unpack_from(">I", value, offset)[0]
            offset += 4
            if not 1 <= length <= 16 * 1024 or len(value) < offset + length:
                raise OfficialOAuthDockerTransportFailed(
                    OfficialOAuthDockerFailureKind.UNEXPECTED_INTERNAL_FAILURE
                )
            owner = bytearray(memoryview(value)[offset : offset + length])
            try:
                if 0 in owner:
                    raise ValueError
                owner.decode("utf-8", errors="strict")
            except (UnicodeDecodeError, ValueError):
                _clear(owner)
                raise OfficialOAuthDockerTransportFailed(
                    OfficialOAuthDockerFailureKind.UNEXPECTED_INTERNAL_FAILURE
                ) from None
            result.append(owner)
            offset += length
        if offset != len(value) or any(
            item == earlier for index, item in enumerate(result) for earlier in result[:index]
        ):
            raise OfficialOAuthDockerTransportFailed(
                OfficialOAuthDockerFailureKind.UNEXPECTED_INTERNAL_FAILURE
            )
        return tuple(result)
    except BaseException:
        for item in result:
            _clear(item)
        raise


def _parse_reusable_oauth_snapshot(
    *,
    provider: AgentProvider,
    snapshot: bytearray,
) -> tuple[tuple[bytearray, ...], bytearray, tuple[str, ...]]:
    """Derive registration values and writeback from one stable file snapshot."""

    if (
        type(provider) is not AgentProvider
        or type(snapshot) is not bytearray
        or not 1 <= len(snapshot) <= MAXIMUM_OAUTH_IO_BYTES
    ):
        raise OfficialOAuthDockerTransportFailed(
            OfficialOAuthDockerFailureKind.UNEXPECTED_INTERNAL_FAILURE
        )

    def unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
        result: dict[str, object] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError
            result[key] = value
        return result

    try:
        document = json.loads(
            snapshot.decode("utf-8", errors="strict"),
            object_pairs_hook=unique,
            parse_constant=lambda _value: (_ for _ in ()).throw(ValueError()),
        )
    except (UnicodeError, ValueError, json.JSONDecodeError):
        raise OfficialOAuthDockerTransportFailed(
            OfficialOAuthDockerFailureKind.UNEXPECTED_INTERNAL_FAILURE
        ) from None
    if type(document) is not dict:
        raise OfficialOAuthDockerTransportFailed(
            OfficialOAuthDockerFailureKind.UNEXPECTED_INTERNAL_FAILURE
        )

    values: list[bytearray] = []
    payload: bytearray | None = None
    claude_granted_scopes: tuple[str, ...] = ()
    try:
        if provider is AgentProvider.CLAUDE_CODE:
            claude_granted_scopes = _parse_claude_reusable_snapshot(
                document=document,
                values=values,
            )
            payload = bytearray(values[1])
        else:
            _parse_codex_reusable_snapshot(document=document, values=values)
            payload = bytearray(snapshot)
        if not 1 <= len(values) <= 8:
            raise ValueError
        result = (tuple(values), payload, claude_granted_scopes)
        values = []
        payload = None
        return result
    except (UnicodeError, ValueError, TypeError):
        raise OfficialOAuthDockerTransportFailed(
            OfficialOAuthDockerFailureKind.UNEXPECTED_INTERNAL_FAILURE
        ) from None
    finally:
        for value in values:
            _clear(value)
        if payload is not None:
            _clear(payload)


def _parse_codex_reusable_snapshot(
    *,
    document: dict[str, object],
    values: list[bytearray],
) -> None:
    required = {"auth_mode", "OPENAI_API_KEY", "tokens", "last_refresh"}
    if (
        set(document) != required
        or document["OPENAI_API_KEY"] is not None
        or document["auth_mode"] != "chatgpt"
        or type(document["last_refresh"]) is not str
        or not document["last_refresh"]
    ):
        raise ValueError
    tokens = document["tokens"]
    required_tokens = {"access_token", "refresh_token", "id_token"}
    allowed_tokens = required_tokens | {"account_id"}
    if (
        type(tokens) is not dict
        or not required_tokens.issubset(tokens)
        or not set(tokens) <= allowed_tokens
    ):
        raise ValueError
    for name in ("access_token", "refresh_token", "id_token"):
        if not _append_reusable_secret(
            values=values,
            value=tokens[name],
            minimum=16,
            ascii_only=True,
        ):
            raise ValueError
    if "account_id" in tokens and not _append_reusable_secret(
        values=values,
        value=tokens["account_id"],
        minimum=1,
        ascii_only=True,
    ):
        raise ValueError


def _parse_claude_reusable_snapshot(
    *,
    document: dict[str, object],
    values: list[bytearray],
) -> tuple[str, ...]:
    oauth = document.get("claudeAiOauth")
    required = {"accessToken", "refreshToken", "expiresAt", "scopes"}
    optional = {"subscriptionType", "clientId", "rateLimitTier"}
    if type(oauth) is not dict or not required.issubset(oauth):
        raise ValueError
    expires_at = oauth["expiresAt"]
    scopes = oauth["scopes"]
    if (
        isinstance(expires_at, bool)
        or not isinstance(expires_at, (int, float))
        or not math.isfinite(expires_at)
        or expires_at <= 0
        or type(scopes) is not list
    ):
        raise ValueError
    granted_scopes = canonicalize_claude_granted_scopes(tuple(scopes))
    for name in ("accessToken", "refreshToken"):
        if not _append_reusable_secret(
            values=values,
            value=oauth[name],
            minimum=16,
            ascii_only=True,
        ):
            raise ValueError
    for name in sorted(optional):
        if name in oauth:
            _validate_claude_optional_metadata(oauth[name])
    budget = [0]
    for name in sorted(set(document) - {"claudeAiOauth"}):
        _collect_reusable_unknown_strings(
            value=document[name],
            values=values,
            budget=budget,
        )
    for name in sorted(set(oauth) - required - optional):
        _collect_reusable_unknown_strings(
            value=oauth[name],
            values=values,
            budget=budget,
        )
    return granted_scopes


def _append_reusable_secret(
    *,
    values: list[bytearray],
    value: object,
    minimum: int,
    ascii_only: bool,
) -> bool:
    if type(value) is not str:
        raise ValueError
    encoded = bytearray(value, "ascii" if ascii_only else "utf-8")
    try:
        if not minimum <= len(encoded) <= 16 * 1024 or 0 in encoded:
            raise ValueError
        if any(encoded == existing for existing in values):
            return False
        values.append(encoded)
        encoded = bytearray()
        if len(values) > 8:
            raise ValueError
        return True
    finally:
        _clear(encoded)


def _validate_claude_optional_metadata(value: object) -> None:
    if value is None:
        return
    if type(value) is not str:
        raise ValueError
    encoded = bytearray()
    try:
        encoded.extend(value.encode("ascii"))
        if not 1 <= len(encoded) <= 16 * 1024 or 0 in encoded:
            raise ValueError
    except UnicodeError:
        raise ValueError from None
    finally:
        _clear(encoded)


def _collect_reusable_unknown_strings(
    *,
    value: object,
    values: list[bytearray],
    budget: list[int],
    depth: int = 0,
) -> None:
    if depth > 8:
        raise ValueError
    budget[0] += 1
    if budget[0] > 256:
        raise ValueError
    if type(value) is str:
        if value:
            _append_reusable_secret(
                values=values,
                value=value,
                minimum=1,
                ascii_only=False,
            )
        return
    if value is None or type(value) in (bool, int):
        return
    if type(value) is float:
        if not math.isfinite(value):
            raise ValueError
        return
    if type(value) is list:
        for item in value:
            _collect_reusable_unknown_strings(
                value=item,
                values=values,
                budget=budget,
                depth=depth + 1,
            )
        return
    if type(value) is dict:
        for key in sorted(value):
            _collect_reusable_unknown_strings(
                value=value[key],
                values=values,
                budget=budget,
                depth=depth + 1,
            )
        return
    raise ValueError


def _capture_contains_any(
    capture: DockerOAuthProcessCapture,
    values: tuple[bytearray, ...],
) -> bool:
    for value in values:
        if capture.stdout.find(value) >= 0 or capture.stderr.find(value) >= 0:
            return True
    return False


def _canonical_json_line(value: object) -> bytes:
    return (
        json.dumps(
            value,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        + b"\n"
    )


def _strict_json_object(value: bytearray) -> dict[str, object]:
    def unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
        result: dict[str, object] = {}
        for key, item in pairs:
            if key in result:
                raise ValueError
            result[key] = item
        return result

    try:
        decoded = value.decode("utf-8")
        parsed = json.loads(
            decoded,
            object_pairs_hook=unique,
            parse_constant=lambda _value: (_ for _ in ()).throw(ValueError()),
        )
    except (UnicodeError, ValueError, json.JSONDecodeError):
        raise OfficialOAuthDockerTransportFailed(
            OfficialOAuthDockerFailureKind.UNEXPECTED_INTERNAL_FAILURE
        ) from None
    if type(parsed) is not dict:
        raise OfficialOAuthDockerTransportFailed(
            OfficialOAuthDockerFailureKind.UNEXPECTED_INTERNAL_FAILURE
        )
    return parsed


def _valid_codex_initialize(
    value: dict[str, object],
    expected_user_agent: str | None,
) -> bool:
    if set(value) != {"id", "result"} or value.get("id") != 1:
        return False
    result = value.get("result")
    return (
        type(result) is dict
        and set(result) == {"userAgent", "codexHome", "platformFamily", "platformOs"}
        and result.get("userAgent") == expected_user_agent
        and result.get("codexHome") == "/credential-store/.codex"
        and result.get("platformFamily") == "unix"
        and result.get("platformOs") == "linux"
    )


def _parse_codex_device_prompt(value: dict[str, object]) -> tuple[str, str]:
    if set(value) != {"id", "result"} or value.get("id") != 2:
        raise OfficialOAuthDockerTransportFailed(
            OfficialOAuthDockerFailureKind.AUTHORIZATION_CHALLENGE_UNAVAILABLE
        )
    result = value.get("result")
    if type(result) is not dict or set(result) != {
        "type",
        "loginId",
        "verificationUrl",
        "userCode",
    }:
        raise OfficialOAuthDockerTransportFailed(
            OfficialOAuthDockerFailureKind.AUTHORIZATION_CHALLENGE_UNAVAILABLE
        )
    login_id = result.get("loginId")
    user_code = result.get("userCode")
    if (
        result.get("type") != "chatgptDeviceCode"
        or result.get("verificationUrl") != CODEX_DEVICE_VERIFICATION_URL
        or type(login_id) is not str
        or _CODEX_LOGIN_ID.fullmatch(login_id) is None
        or type(user_code) is not str
        or _CODEX_USER_CODE.fullmatch(user_code) is None
    ):
        raise OfficialOAuthDockerTransportFailed(
            OfficialOAuthDockerFailureKind.AUTHORIZATION_CHALLENGE_UNAVAILABLE
        )
    return login_id, user_code


def _valid_codex_login_completion(
    value: dict[str, object],
    login_id: str,
) -> bool:
    if set(value) != {"method", "params"} or value.get("method") != "account/login/completed":
        return False
    params = value.get("params")
    return (
        type(params) is dict
        and set(params) == {"loginId", "success", "error"}
        and params.get("loginId") == login_id
        and params.get("success") is True
        and params.get("error") is None
    )


_CLAUDE_AUTHORIZATION_URL = re.compile(
    rb"(https://claude\.com/cai/oauth/authorize\?[^\s<>\"']{1,8192})(?=\s)"
)
_CLAUDE_ONE_TIME_VALUE = re.compile(r"[A-Za-z0-9._~+/=-]{16,4096}\Z", re.ASCII)


def _extract_claude_authorization_url(
    stdout: bytearray,
    stderr: bytearray,
) -> ParsedClaudeAuthorizationUrl | None:
    matches = [
        match.group(0)
        for content in (stdout, stderr)
        for match in _CLAUDE_AUTHORIZATION_URL.finditer(content)
    ]
    if not matches:
        return None
    if len(matches) != 1:
        raise OfficialOAuthDockerTransportFailed(
            OfficialOAuthDockerFailureKind.AUTHORIZATION_CHALLENGE_UNAVAILABLE
        )
    try:
        value = matches[0].decode("ascii")
        return parse_claude_authorization_url(value)
    except (UnicodeError, ClaudeAuthorizationUrlRejected):
        raise OfficialOAuthDockerTransportFailed(
            OfficialOAuthDockerFailureKind.AUTHORIZATION_CHALLENGE_UNAVAILABLE
        ) from None


def _parse_claude_one_time_handoff(
    handoff: bytearray,
    *,
    expected_state: str,
) -> tuple[str, str]:
    if type(handoff) is not bytearray or not 1 <= len(handoff) <= MAXIMUM_CLAUDE_HANDOFF_BYTES:
        raise OAuthBootstrapInteractionUnavailable("Claude one-time handoff was rejected")
    try:
        value = handoff.decode("ascii")
    except UnicodeError:
        raise OAuthBootstrapInteractionUnavailable("Claude one-time handoff was rejected") from None
    if not value or any(character.isspace() for character in value):
        raise OAuthBootstrapInteractionUnavailable("Claude one-time handoff was rejected")
    pieces = value.split("#")
    if len(pieces) != 2:
        raise OAuthBootstrapInteractionUnavailable("Claude one-time handoff was rejected")
    code, state = pieces
    if (
        _CLAUDE_ONE_TIME_VALUE.fullmatch(code) is None
        or _CLAUDE_ONE_TIME_VALUE.fullmatch(state) is None
        or code == state
        or state != expected_state
    ):
        raise OAuthBootstrapInteractionUnavailable("Claude one-time handoff was rejected")
    return code, state


def _register_transient_values(
    registrar: PreRelayTransientSecretRegistrar,
    values: tuple[str, ...],
) -> None:
    owned_values = tuple(bytearray(value, "ascii") for value in values)
    owner = None
    try:
        owner = DestroyableCredentialSecretOwner(owned_values)
        if registrar.register(owner=owner) != len(owned_values):
            raise OfficialOAuthDockerTransportFailed(
                OfficialOAuthDockerFailureKind.UNEXPECTED_INTERNAL_FAILURE
            )
    finally:
        if owner is not None:
            owner.destroy()
        else:
            for value in owned_values:
                _clear(value)


def _isolated_docker_environment() -> dict[str, str]:
    environment = {
        "DOCKER_CONFIG": "/nonexistent/agent-memory-lab-docker-config",
        "HOME": "/nonexistent/agent-memory-lab-home",
        "LANG": "C",
        "LC_ALL": "C",
        "PATH": os.defpath,
    }
    if _PROVIDER_ENVIRONMENT_NAMES.intersection(environment):
        raise OfficialOAuthDockerTransportFailed(
            OfficialOAuthDockerFailureKind.UNEXPECTED_INTERNAL_FAILURE
        )
    return environment


def _reusable_oauth_container_environment(
    provider: AgentProvider,
) -> tuple[tuple[str, str], ...]:
    if provider is AgentProvider.CLAUDE_CODE:
        return (
            ("CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC", "1"),
            ("CLAUDE_CONFIG_DIR", "/home/agent/.claude"),
            ("CLAUDE_SECURESTORAGE_CONFIG_DIR", "/credential-store/.claude"),
            ("DISABLE_AUTOUPDATER", "1"),
            ("HTTPS_PROXY", "http://oauth:8082"),
            ("HTTP_PROXY", "http://oauth:8082"),
        )
    if provider is AgentProvider.CODEX:
        return (
            ("CODEX_AUTHAPI_BASE_URL", "https://auth.openai.com"),
            ("CODEX_HOME", "/credential-store/.codex"),
            ("HTTPS_PROXY", "http://oauth:8082"),
            ("HTTP_PROXY", "http://oauth:8082"),
        )
    raise TypeError("provider must be an AgentProvider")


def _require_docker_executable(value: PurePosixPath) -> None:
    if (
        type(value) is not PurePosixPath
        or not value.is_absolute()
        or value.name != "docker"
        or ".." in value.parts
    ):
        raise ValueError("docker_executable must be one absolute Docker client path")


def _clear(value: bytearray) -> None:
    for index in range(len(value)):
        value[index] = 0
    value.clear()


_PREPARE_STORE_SCRIPT = r"""
import os
import stat
import sys

def directory(path, uid, gid, mode):
    value = os.lstat(path)
    if (stat.S_ISLNK(value.st_mode) or not stat.S_ISDIR(value.st_mode) or
            value.st_uid != uid or value.st_gid != gid or
            stat.S_IMODE(value.st_mode) != mode):
        raise RuntimeError
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        opened = os.fstat(descriptor)
        after = os.lstat(path)
        fields = ('st_dev', 'st_ino', 'st_mode', 'st_uid', 'st_gid')
        if any(getattr(value, name) != getattr(opened, name) or
               getattr(value, name) != getattr(after, name) for name in fields):
            raise RuntimeError
    finally:
        os.close(descriptor)

try:
    if len(sys.argv) != 3 or os.geteuid() != 0 or os.getegid() != 0:
        raise RuntimeError
    mount_root, provider_root = sys.argv[1:]
    if mount_root != '/credential-store' or provider_root not in (
        '/credential-store/.claude', '/credential-store/.codex'
    ):
        raise RuntimeError
    directory(mount_root, 0, 0, 0o711)
    if os.listdir(mount_root):
        raise RuntimeError
    os.mkdir(provider_root, 0o700)
    os.chmod(provider_root, 0o700)
    os.chown(provider_root, 10001, 10001)
    directory(provider_root, 10001, 10001, 0o700)
    if os.listdir(provider_root):
        raise RuntimeError
    descriptor = os.open(mount_root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
except BaseException:
    raise SystemExit(78)
""".strip()


_STOP_PROVIDER_PROCESSES_SCRIPT = PROVIDER_PROCESS_CONTROL_SCRIPT


_REUSABLE_CREDENTIAL_MATERIALIZER_SCRIPT = r"""
import json
import math
import os
import re
import stat
import sys

MAXIMUM = 64 * 1024
CLAUDE_MAXIMUM = 16 * 1024
CLAUDE_MAXIMUM_SCOPE_COUNT = 64
CLAUDE_MAXIMUM_SCOPES_BYTES = 1024
CLAUDE_SCOPE = re.compile(r'[A-Za-z0-9][A-Za-z0-9:._/-]{0,255}\Z')
PROVIDER_ENVIRONMENT_NAMES = {
    b'ANTHROPIC_API_KEY',
    b'ANTHROPIC_AUTH_TOKEN',
    b'CLAUDE_CODE_OAUTH_REFRESH_TOKEN',
    b'CLAUDE_CODE_OAUTH_SCOPES',
    b'CLAUDE_CODE_OAUTH_TOKEN',
    b'OPENAI_API_KEY',
    b'OPENAI_ACCESS_TOKEN',
    b'CODEX_API_KEY',
}

def unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise RuntimeError
        result[key] = value
    return result

def strict_json(value):
    result = json.loads(value.decode('utf-8'), object_pairs_hook=unique,
                        parse_constant=lambda _value: (_ for _ in ()).throw(RuntimeError()))
    if not isinstance(result, dict):
        raise RuntimeError
    return result

def directory(path, uid, gid, mode):
    before = os.lstat(path)
    if (stat.S_ISLNK(before.st_mode) or not stat.S_ISDIR(before.st_mode) or
            before.st_uid != uid or before.st_gid != gid or
            stat.S_IMODE(before.st_mode) != mode):
        raise RuntimeError
    descriptor = os.open(path, os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        opened = os.fstat(descriptor)
        after = os.lstat(path)
        fields = ('st_dev', 'st_ino', 'st_mode', 'st_uid', 'st_gid')
        if any(getattr(before, name) != getattr(opened, name) or
               getattr(before, name) != getattr(after, name) for name in fields):
            raise RuntimeError
    finally:
        os.close(descriptor)

def read_input(maximum):
    result = bytearray()
    while True:
        chunk = os.read(0, min(8192, maximum + 1 - len(result)))
        if not chunk:
            break
        result.extend(chunk)
        if len(result) > maximum:
            raise RuntimeError
    if not result:
        raise RuntimeError
    return result

def ascii_secret(value, minimum=1):
    if not isinstance(value, str):
        raise RuntimeError
    encoded = value.encode('ascii')
    if not minimum <= len(encoded) <= CLAUDE_MAXIMUM or b'\x00' in encoded:
        raise RuntimeError
    return encoded

def valid_granted_scopes(scopes):
    return (
        isinstance(scopes, list) and scopes and
        len(scopes) <= CLAUDE_MAXIMUM_SCOPE_COUNT and
        all(isinstance(scope, str) and CLAUDE_SCOPE.fullmatch(scope) is not None
            for scope in scopes) and
        len(set(scopes)) == len(scopes) and
        sum(len(scope) for scope in scopes) + len(scopes) - 1 <=
        CLAUDE_MAXIMUM_SCOPES_BYTES
    )

def validate_codex(content):
    document = strict_json(content)
    required = {'auth_mode', 'OPENAI_API_KEY', 'tokens', 'last_refresh'}
    if (set(document) != required or document['OPENAI_API_KEY'] is not None or
            document['auth_mode'] != 'chatgpt' or
            not isinstance(document['last_refresh'], str) or
            not document['last_refresh']):
        raise RuntimeError
    tokens = document['tokens']
    required_tokens = {'access_token', 'refresh_token', 'id_token'}
    allowed_tokens = required_tokens | {'account_id'}
    if (not isinstance(tokens, dict) or not required_tokens.issubset(tokens) or
            not set(tokens) <= allowed_tokens):
        raise RuntimeError
    values = [ascii_secret(tokens[name], 16) for name in
              ('access_token', 'refresh_token', 'id_token')]
    if 'account_id' in tokens:
        values.append(ascii_secret(tokens['account_id']))
    if len(values) != len(set(values)):
        raise RuntimeError

def write_exact(path, content):
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    opened = None
    try:
        os.fchmod(descriptor, 0o600)
        offset = 0
        while offset < len(content):
            written = os.write(descriptor, memoryview(content)[offset:])
            if written <= 0:
                raise RuntimeError
            offset += written
        os.fsync(descriptor)
        opened = os.fstat(descriptor)
        if (not stat.S_ISREG(opened.st_mode) or opened.st_uid != 10001 or
                opened.st_gid != 10001 or stat.S_IMODE(opened.st_mode) != 0o600 or
                opened.st_nlink != 1 or opened.st_size != len(content)):
            raise RuntimeError
    finally:
        os.close(descriptor)
    after = os.lstat(path)
    fields = ('st_dev', 'st_ino', 'st_mode', 'st_uid', 'st_gid', 'st_nlink', 'st_size')
    if opened is None or any(
            getattr(opened, name) != getattr(after, name) for name in fields):
        raise RuntimeError
    parent = os.open(os.path.dirname(path), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(parent)
    finally:
        os.close(parent)

def run_claude(refresh_token, public_environment, granted_scopes):
    if (not 16 <= len(refresh_token) <= CLAUDE_MAXIMUM or
            any(byte < 0x21 or byte > 0x7e for byte in refresh_token)):
        raise RuntimeError
    pid = os.fork()
    if pid == 0:
        try:
            descriptor = os.open('/dev/null', os.O_RDWR | os.O_NOFOLLOW)
            for target in (0, 1, 2):
                os.dup2(descriptor, target)
            if descriptor > 2:
                os.close(descriptor)
            environment = dict(os.environb)
            for name in PROVIDER_ENVIRONMENT_NAMES:
                environment.pop(name, None)
            environment.update({
                name.encode('ascii'): value.encode('ascii')
                for name, value in public_environment.items()
            })
            environment[b'CLAUDE_CODE_OAUTH_REFRESH_TOKEN'] = bytes(refresh_token)
            environment[b'CLAUDE_CODE_OAUTH_SCOPES'] = (
                ' '.join(granted_scopes).encode('ascii')
            )
            os.execvpe(
                b'claude',
                (b'claude', b'auth', b'login', b'--claudeai'),
                environment,
            )
        except BaseException:
            os._exit(78)
    while True:
        try:
            waited, status = os.waitpid(pid, 0)
            break
        except InterruptedError:
            pass
    if waited != pid or not os.WIFEXITED(status) or os.WEXITSTATUS(status) != 0:
        raise RuntimeError

try:
    if len(sys.argv) != 5 or os.geteuid() != 10001 or os.getegid() != 10001:
        raise RuntimeError
    provider, credential_path, environment_json, granted_scopes_json = sys.argv[1:]
    pairs = json.loads(environment_json, object_pairs_hook=unique,
                       parse_constant=lambda _value: (_ for _ in ()).throw(RuntimeError()))
    granted_scopes = json.loads(
        granted_scopes_json,
        object_pairs_hook=unique,
        parse_constant=lambda _value: (_ for _ in ()).throw(RuntimeError()),
    )
    if (not isinstance(pairs, list) or
            any(not isinstance(pair, list) or len(pair) != 2 or
                not all(isinstance(item, str) for item in pair) for pair in pairs) or
            not isinstance(granted_scopes, list)):
        raise RuntimeError
    public_environment = dict(pairs)
    expected_root = '/credential-store/.claude' if provider == 'claude_code' else (
        '/credential-store/.codex' if provider == 'codex' else None
    )
    expected_path = expected_root + ('/.credentials.json' if provider == 'claude_code'
                                     else '/auth.json')
    expected_environment = ({
        'CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC': '1',
        'CLAUDE_CONFIG_DIR': '/home/agent/.claude',
        'CLAUDE_SECURESTORAGE_CONFIG_DIR': '/credential-store/.claude',
        'DISABLE_AUTOUPDATER': '1',
        'HTTPS_PROXY': 'http://oauth:8082',
        'HTTP_PROXY': 'http://oauth:8082',
    } if provider == 'claude_code' else {
        'CODEX_AUTHAPI_BASE_URL': 'https://auth.openai.com',
        'CODEX_HOME': '/credential-store/.codex',
        'HTTPS_PROXY': 'http://oauth:8082',
        'HTTP_PROXY': 'http://oauth:8082',
    })
    if (expected_root is None or credential_path != expected_path or
            public_environment != expected_environment):
        raise RuntimeError
    if (provider == 'claude_code' and
            (not valid_granted_scopes(granted_scopes) or
             granted_scopes != sorted(granted_scopes))):
        raise RuntimeError
    if provider == 'codex' and granted_scopes:
        raise RuntimeError
    directory('/credential-store', 0, 0, 0o711)
    directory(expected_root, 10001, 10001, 0o700)
    if os.listdir(expected_root):
        raise RuntimeError
    content = read_input(CLAUDE_MAXIMUM if provider == 'claude_code' else MAXIMUM)
    try:
        if provider == 'codex':
            validate_codex(content)
            write_exact(credential_path, content)
        else:
            run_claude(content, public_environment, granted_scopes)
            if os.listdir(expected_root) != ['.credentials.json']:
                raise RuntimeError
    finally:
        for index in range(len(content)):
            content[index] = 0
        content.clear()
except BaseException:
    raise SystemExit(78)
""".strip()


def reusable_oauth_document_pipe_content_sha256() -> str:
    """Hash the complete secret-free project-source document-pipe contract."""

    payload = {
        "agent_gid": 10001,
        "agent_uid": 10001,
        "ambient_provider_credential_source_read": False,
        "bootstrap_method": CredentialBootstrapMethod.APPROVED_PROJECT_OAUTH_SOURCE.value,
        "container_python": "/usr/local/bin/python",
        "contract_id": REUSABLE_OAUTH_DOCUMENT_PIPE_CONTRACT_ID,
        "docker_exec": {
            "export_stdin": "closed_pipe",
            "host_environment": "isolated_no_provider_credentials",
            "host_environment_provider_credential_names_absent": tuple(
                sorted(_PROVIDER_ENVIRONMENT_NAMES)
            ),
            "materialization_stdin": ("single_mutable_bounded_deadline_aware_nonblocking_payload"),
            "stdout_and_stderr_maximum_bytes": MAXIMUM_OAUTH_IO_BYTES,
            "uses_interactive_pipe": True,
        },
        "enrollment_export": {
            "already_materialized_interactive_container": True,
            "exact_profile_and_target_pins_required": True,
            "project_source_plan_required": False,
        },
        "host_credential_source_mounted": False,
        "paths": {
            "claude_code": {
                "credential_file": "/credential-store/.claude/.credentials.json",
                "credential_root": "/credential-store/.claude",
            },
            "codex": {
                "credential_file": "/credential-store/.codex/auth.json",
                "credential_root": "/credential-store/.codex",
            },
            "tmpfs_root": "/credential-store",
        },
        "payloads": {
            "claude_code": {
                "authorization_requested_scopes": CLAUDE_SUBSCRIPTION_SCOPES,
                "export": ("exact_mutable_refresh_token_plus_nonsecret_provider_granted_scopes"),
                "input": ("exact_mutable_refresh_token_plus_nonsecret_provider_granted_scopes"),
                "maximum_bytes": 16 * 1024,
                "provider_granted_scopes": (
                    "nonempty_bounded_ascii_provider_scope_names",
                    "unique_sorted_tuple",
                    "passed_to_CLAUDE_CODE_OAUTH_SCOPES_space_delimited",
                    f"maximum_count_{MAXIMUM_CLAUDE_GRANTED_SCOPE_COUNT}",
                    f"maximum_joined_bytes_{MAXIMUM_CLAUDE_GRANTED_SCOPES_BYTES}",
                ),
                "provider_child_environment_only": (
                    "CLAUDE_CODE_OAUTH_REFRESH_TOKEN",
                    "CLAUDE_CODE_OAUTH_SCOPES",
                ),
                "provider_child_official_argv": (
                    "claude",
                    "auth",
                    "login",
                    "--claudeai",
                ),
            },
            "codex": {
                "provider_granted_scopes": (),
                "duplicate_json_keys": "rejected",
                "export": "exact_mutable_auth_json_bytes",
                "input": "exact_mutable_auth_json_bytes",
                "maximum_bytes": MAXIMUM_OAUTH_IO_BYTES,
                "schema": {
                    "OPENAI_API_KEY": "null",
                    "auth_mode": "chatgpt",
                    "tokens_optional": ("account_id",),
                    "tokens_required": (
                        "access_token",
                        "id_token",
                        "refresh_token",
                    ),
                    "top_level_required": (
                        "OPENAI_API_KEY",
                        "auth_mode",
                        "last_refresh",
                        "tokens",
                    ),
                },
            },
        },
        "project_credential_source_persisted": True,
        "project_credential_source_read": True,
        "raw_credential_values_persisted_in_run_artifacts": False,
        "rotation_export": {
            "claude_refresh_token_and_granted_scopes": ("derived_from_same_stable_snapshot"),
            "credential_file_reads": 1,
            "registration_and_writeback_snapshot": "same_stable_inode_snapshot",
            "mutable_single_use_owner": True,
            "owner_failure_paths_zeroed": True,
            "stdout_snapshot": "exact_full_credential_document",
        },
        "provider_process_cleanup": {
            "before_credential_scan": True,
            "deadline_partition_seconds_before_absolute": {
                "provider_host_exec_reap_ceiling": 1.75,
                "provider_work_ceiling": 2.0,
                "stop_host_exec_reap_ceiling": 0.0,
                "stop_operation_ceiling": 0.25,
            },
            "early_failure_cannot_borrow_unused_tail": True,
            "host_exec_reap_required_before_stop_exec": True,
            "identity": "pidfd_stable_reference",
            "materialization_failure_path": True,
            "materialization_success_path": True,
            "process_control_contract_id": PROVIDER_PROCESS_CONTROL_CONTRACT_ID,
            "process_control_content_sha256": PROVIDER_PROCESS_CONTROL_SCRIPT_SHA256,
            "process_control_invocation_contract_id": (
                PROVIDER_PROCESS_CONTROL_INVOCATION_CONTRACT_ID
            ),
            "process_control_invocation_sha256": (PROVIDER_PROCESS_CONTROL_INVOCATION_SHA256),
            "quiescent_agent_uid": 10001,
            "status_snapshot_fields": ("Pid", "State", "Tgid", "Threads", "Uid"),
            "terminated_proof": "pidfd_readable",
            "zombie_leader_with_live_threads": "active_until_pidfd_readable",
        },
        "secret_registration": {
            "fingerprint_input": "exact_utf8_bytes",
            "maximum_value_bytes": 16 * 1024,
            "nul_allowed": False,
            "run_record_index": "decoded_unicode_character_length",
            "wire_encoding": "strict_nonempty_utf8",
        },
        "scripts": {
            "credential_scanner_sha256": hashlib.sha256(
                _CREDENTIAL_SCANNER_SCRIPT.encode("ascii")
            ).hexdigest(),
            "materializer_sha256": hashlib.sha256(
                _REUSABLE_CREDENTIAL_MATERIALIZER_SCRIPT.encode("ascii")
            ).hexdigest(),
            "prepare_store_sha256": hashlib.sha256(
                _PREPARE_STORE_SCRIPT.encode("ascii")
            ).hexdigest(),
            "provider_process_cleanup_sha256": hashlib.sha256(
                _STOP_PROVIDER_PROCESSES_SCRIPT.encode("ascii")
            ).hexdigest(),
            "rotation_export_sha256": hashlib.sha256(
                _REUSABLE_CREDENTIAL_EXPORT_SCRIPT.encode("ascii")
            ).hexdigest(),
        },
        "storage": {
            "credential_file_link_count": 1,
            "credential_file_mode": "0600",
            "credential_file_owner": "10001:10001",
            "credential_root_mode": "0700",
            "credential_root_owner": "10001:10001",
            "fresh_provider_root_required": True,
            "no_follow": True,
            "stable_inode_required": True,
            "tmpfs_root_mode": "0711",
            "tmpfs_root_owner": "0:0",
        },
    }
    return hashlib.sha256(
        json.dumps(
            payload,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()


_REUSABLE_CREDENTIAL_EXPORT_SCRIPT = r"""
import json
import math
import os
import re
import stat
import sys

MAXIMUM = 64 * 1024
CLAUDE_MAXIMUM = 16 * 1024
CLAUDE_MAXIMUM_SCOPE_COUNT = 64
CLAUDE_MAXIMUM_SCOPES_BYTES = 1024
CLAUDE_SCOPE = re.compile(r'[A-Za-z0-9][A-Za-z0-9:._/-]{0,255}\Z')

def unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise RuntimeError
        result[key] = value
    return result

def directory(path, uid, gid, mode):
    before = os.lstat(path)
    if (stat.S_ISLNK(before.st_mode) or not stat.S_ISDIR(before.st_mode) or
            before.st_uid != uid or before.st_gid != gid or
            stat.S_IMODE(before.st_mode) != mode):
        raise RuntimeError
    descriptor = os.open(path, os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        opened = os.fstat(descriptor)
        after = os.lstat(path)
        fields = ('st_dev', 'st_ino', 'st_mode', 'st_uid', 'st_gid')
        if any(getattr(before, name) != getattr(opened, name) or
               getattr(before, name) != getattr(after, name) for name in fields):
            raise RuntimeError
    finally:
        os.close(descriptor)

def stable_file(path):
    before = os.lstat(path)
    if (stat.S_ISLNK(before.st_mode) or not stat.S_ISREG(before.st_mode) or
            before.st_uid != 10001 or before.st_gid != 10001 or
            stat.S_IMODE(before.st_mode) != 0o600 or before.st_nlink != 1 or
            not 1 <= before.st_size <= MAXIMUM):
        raise RuntimeError
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    content = bytearray()
    try:
        opened = os.fstat(descriptor)
        if ((before.st_dev, before.st_ino) != (opened.st_dev, opened.st_ino) or
                opened.st_uid != 10001 or opened.st_gid != 10001 or
                stat.S_IMODE(opened.st_mode) != 0o600 or opened.st_nlink != 1):
            raise RuntimeError
        while True:
            chunk = os.read(descriptor, min(8192, MAXIMUM + 1 - len(content)))
            if not chunk:
                break
            content.extend(chunk)
            if len(content) > MAXIMUM:
                raise RuntimeError
        after_descriptor = os.fstat(descriptor)
        after_path = os.lstat(path)
        fields = ('st_dev', 'st_ino', 'st_mode', 'st_uid', 'st_gid', 'st_nlink',
                  'st_size', 'st_mtime_ns', 'st_ctime_ns')
        if any(getattr(opened, name) != getattr(after_descriptor, name) or
               getattr(opened, name) != getattr(after_path, name) for name in fields):
            raise RuntimeError
        return content
    finally:
        os.close(descriptor)

def strict_document(content):
    result = json.loads(content.decode('utf-8'), object_pairs_hook=unique,
                        parse_constant=lambda _value: (_ for _ in ()).throw(RuntimeError()))
    if not isinstance(result, dict):
        raise RuntimeError
    return result

def ascii_secret(value, minimum=1):
    if not isinstance(value, str):
        raise RuntimeError
    encoded = value.encode('ascii')
    if not minimum <= len(encoded) <= CLAUDE_MAXIMUM or b'\x00' in encoded:
        raise RuntimeError
    return encoded

def valid_granted_scopes(scopes):
    return (
        isinstance(scopes, list) and scopes and
        len(scopes) <= CLAUDE_MAXIMUM_SCOPE_COUNT and
        all(isinstance(scope, str) and CLAUDE_SCOPE.fullmatch(scope) is not None
            for scope in scopes) and
        len(set(scopes)) == len(scopes) and
        sum(len(scope) for scope in scopes) + len(scopes) - 1 <=
        CLAUDE_MAXIMUM_SCOPES_BYTES
    )

def validate_codex(document):
    required = {'auth_mode', 'OPENAI_API_KEY', 'tokens', 'last_refresh'}
    if (set(document) != required or document['OPENAI_API_KEY'] is not None or
            document['auth_mode'] != 'chatgpt' or
            not isinstance(document['last_refresh'], str) or
            not document['last_refresh']):
        raise RuntimeError
    tokens = document['tokens']
    required_tokens = {'access_token', 'refresh_token', 'id_token'}
    allowed_tokens = required_tokens | {'account_id'}
    if (not isinstance(tokens, dict) or not required_tokens.issubset(tokens) or
            not set(tokens) <= allowed_tokens):
        raise RuntimeError
    values = [ascii_secret(tokens[name], 16) for name in
              ('access_token', 'refresh_token', 'id_token')]
    if 'account_id' in tokens:
        values.append(ascii_secret(tokens['account_id']))
    if len(values) != len(set(values)):
        raise RuntimeError

def claude_refresh(document):
    oauth = document.get('claudeAiOauth')
    required = {'accessToken', 'expiresAt', 'refreshToken', 'scopes'}
    if not isinstance(oauth, dict) or not required.issubset(oauth):
        raise RuntimeError
    expires = oauth['expiresAt']
    if (isinstance(expires, bool) or not isinstance(expires, (int, float)) or
            not math.isfinite(expires) or expires <= 0 or
            not valid_granted_scopes(oauth['scopes'])):
        raise RuntimeError
    ascii_secret(oauth['accessToken'], 16)
    return ascii_secret(oauth['refreshToken'], 16)

try:
    if len(sys.argv) != 4 or os.geteuid() != 10001 or os.getegid() != 10001:
        raise RuntimeError
    provider, credential_path, environment_json = sys.argv[1:]
    pairs = json.loads(environment_json, object_pairs_hook=unique,
                       parse_constant=lambda _value: (_ for _ in ()).throw(RuntimeError()))
    if (not isinstance(pairs, list) or
            any(not isinstance(pair, list) or len(pair) != 2 or
                not all(isinstance(item, str) for item in pair) for pair in pairs)):
        raise RuntimeError
    environment = dict(pairs)
    expected_root = '/credential-store/.claude' if provider == 'claude_code' else (
        '/credential-store/.codex' if provider == 'codex' else None
    )
    expected_path = expected_root + ('/.credentials.json' if provider == 'claude_code'
                                     else '/auth.json')
    expected_environment = ({
        'CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC': '1',
        'CLAUDE_CONFIG_DIR': '/home/agent/.claude',
        'CLAUDE_SECURESTORAGE_CONFIG_DIR': '/credential-store/.claude',
        'DISABLE_AUTOUPDATER': '1',
        'HTTPS_PROXY': 'http://oauth:8082',
        'HTTP_PROXY': 'http://oauth:8082',
    } if provider == 'claude_code' else {
        'CODEX_AUTHAPI_BASE_URL': 'https://auth.openai.com',
        'CODEX_HOME': '/credential-store/.codex',
        'HTTPS_PROXY': 'http://oauth:8082',
        'HTTP_PROXY': 'http://oauth:8082',
    })
    if (expected_root is None or credential_path != expected_path or
            environment != expected_environment):
        raise RuntimeError
    directory('/credential-store', 0, 0, 0o711)
    directory(expected_root, 10001, 10001, 0o700)
    content = stable_file(credential_path)
    output = bytearray()
    try:
        document = strict_document(content)
        if provider == 'codex':
            validate_codex(document)
        else:
            claude_refresh(document)
        output = content
        content = bytearray()
        if not 1 <= len(output) <= MAXIMUM:
            raise RuntimeError
        sys.stdout.buffer.write(output)
        sys.stdout.buffer.flush()
    finally:
        for index in range(len(output)):
            output[index] = 0
        output.clear()
        for index in range(len(content)):
            content[index] = 0
        content.clear()
except BaseException:
    raise SystemExit(78)
""".strip()


_CREDENTIAL_SCANNER_SCRIPT = r"""
import json
import math
import os
import stat
import struct
import sys

HEADER = b'AML-OAUTH-SECRETS-V1\x00'
MAXIMUM = 64 * 1024
MAXIMUM_DOCUMENT_DEPTH = 8
MAXIMUM_DOCUMENT_VALUES = 256
MAXIMUM_SECRET_VALUES = 8
CLAUDE_SCOPES = (
    'org:create_api_key',
    'user:file_upload',
    'user:inference',
    'user:mcp_servers',
    'user:profile',
    'user:sessions:claude_code',
)

def unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise RuntimeError
        result[key] = value
    return result

def clear(value):
    for index in range(len(value)):
        value[index] = 0
    value.clear()

def directory(path, uid, gid, mode):
    before = os.lstat(path)
    if (stat.S_ISLNK(before.st_mode) or not stat.S_ISDIR(before.st_mode) or
            before.st_uid != uid or before.st_gid != gid or
            stat.S_IMODE(before.st_mode) != mode):
        raise RuntimeError
    descriptor = os.open(path, os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        opened = os.fstat(descriptor)
        after = os.lstat(path)
        fields = ('st_dev', 'st_ino', 'st_mode', 'st_uid', 'st_gid')
        if any(getattr(before, name) != getattr(opened, name) or
               getattr(before, name) != getattr(after, name) for name in fields):
            raise RuntimeError
    finally:
        os.close(descriptor)

def stable_file(path):
    before = os.lstat(path)
    if (stat.S_ISLNK(before.st_mode) or not stat.S_ISREG(before.st_mode) or
            before.st_uid != 10001 or before.st_gid != 10001 or
            stat.S_IMODE(before.st_mode) != 0o600 or
            before.st_nlink != 1 or not 1 <= before.st_size <= MAXIMUM):
        raise RuntimeError
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    content = bytearray()
    try:
        opened = os.fstat(descriptor)
        if ((before.st_dev, before.st_ino) != (opened.st_dev, opened.st_ino) or
                opened.st_nlink != 1 or opened.st_uid != 10001 or
                opened.st_gid != 10001 or
                stat.S_IMODE(opened.st_mode) != 0o600):
            raise RuntimeError
        while True:
            chunk = os.read(descriptor, min(8192, MAXIMUM + 1 - len(content)))
            if not chunk:
                break
            content.extend(chunk)
            if len(content) > MAXIMUM:
                raise RuntimeError
        after_descriptor = os.fstat(descriptor)
        after_path = os.lstat(path)
        fields = ('st_dev', 'st_ino', 'st_mode', 'st_uid', 'st_gid', 'st_nlink',
                  'st_size', 'st_mtime_ns', 'st_ctime_ns')
        if any(getattr(opened, name) != getattr(after_descriptor, name) or
               getattr(opened, name) != getattr(after_path, name) for name in fields):
            raise RuntimeError
        return content
    except BaseException:
        clear(content)
        raise
    finally:
        os.close(descriptor)

def ascii_secret(value, minimum=1):
    if not isinstance(value, str):
        raise RuntimeError
    encoded = value.encode('ascii')
    if not minimum <= len(encoded) <= 16 * 1024 or b'\x00' in encoded:
        raise RuntimeError
    return encoded

def utf8_secret(value, minimum=1):
    if not isinstance(value, str):
        raise RuntimeError
    encoded = value.encode('utf-8')
    if not minimum <= len(encoded) <= 16 * 1024 or b'\x00' in encoded:
        raise RuntimeError
    return encoded

def append_secret(values, value, minimum=1, use_utf8=False):
    encoded = (utf8_secret(value, minimum) if use_utf8
               else ascii_secret(value, minimum))
    if encoded not in values:
        values.append(encoded)
    if len(values) > MAXIMUM_SECRET_VALUES:
        raise RuntimeError

def collect_unknown_strings(value, values, budget, depth=0):
    if depth > MAXIMUM_DOCUMENT_DEPTH:
        raise RuntimeError
    budget[0] += 1
    if budget[0] > MAXIMUM_DOCUMENT_VALUES:
        raise RuntimeError
    if isinstance(value, str):
        if value:
            append_secret(values, value, use_utf8=True)
        return
    if value is None or isinstance(value, (bool, int)):
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise RuntimeError
        return
    if isinstance(value, list):
        for item in value:
            collect_unknown_strings(item, values, budget, depth + 1)
        return
    if isinstance(value, dict):
        for key in sorted(value):
            if not isinstance(key, str):
                raise RuntimeError
            collect_unknown_strings(value[key], values, budget, depth + 1)
        return
    raise RuntimeError

def claude(document, expected_scopes):
    if not isinstance(document, dict) or 'claudeAiOauth' not in document:
        raise RuntimeError
    oauth = document['claudeAiOauth']
    required = {'accessToken', 'refreshToken', 'expiresAt', 'scopes'}
    optional = {'subscriptionType', 'clientId', 'rateLimitTier'}
    if not isinstance(oauth, dict) or not required.issubset(oauth):
        raise RuntimeError
    if (isinstance(oauth['expiresAt'], bool) or
            not isinstance(oauth['expiresAt'], (int, float)) or
            not math.isfinite(oauth['expiresAt']) or oauth['expiresAt'] <= 0):
        raise RuntimeError
    if (not isinstance(oauth['scopes'], list) or not oauth['scopes'] or
            any(not isinstance(scope, str) or not scope for scope in oauth['scopes'])):
        raise RuntimeError
    values = []
    append_secret(values, oauth['accessToken'], 16)
    append_secret(values, oauth['refreshToken'], 16)
    if len(values) != 2:
        raise RuntimeError
    for field in sorted(optional):
        if field in oauth:
            value = oauth[field]
            if value is not None:
                ascii_secret(value)
    budget = [0]
    for field in sorted(set(document) - {'claudeAiOauth'}):
        collect_unknown_strings(document[field], values, budget)
    for field in sorted(set(oauth) - required - optional):
        collect_unknown_strings(oauth[field], values, budget)
    return values

def codex(document):
    required = {'auth_mode', 'OPENAI_API_KEY', 'tokens', 'last_refresh'}
    if set(document) != required or document['OPENAI_API_KEY'] is not None:
        raise RuntimeError
    if document['auth_mode'] != 'chatgpt':
        raise RuntimeError
    if not isinstance(document['last_refresh'], str) or not document['last_refresh']:
        raise RuntimeError
    tokens = document['tokens']
    required_tokens = {'access_token', 'refresh_token', 'id_token'}
    allowed_tokens = required_tokens | {'account_id'}
    if (not isinstance(tokens, dict) or not required_tokens.issubset(tokens) or
            not set(tokens) <= allowed_tokens):
        raise RuntimeError
    values = [ascii_secret(tokens[name], 16) for name in
              ('access_token', 'refresh_token', 'id_token')]
    if 'account_id' in tokens:
        values.append(ascii_secret(tokens['account_id']))
    return values

try:
    if len(sys.argv) != 5 or os.geteuid() != 10001:
        raise RuntimeError
    provider, credential_path, environment_json, scopes_json = sys.argv[1:]
    environments = json.loads(environment_json, object_pairs_hook=unique,
                              parse_constant=lambda _value: (_ for _ in ()).throw(RuntimeError()))
    expected_scopes = json.loads(scopes_json, object_pairs_hook=unique,
                                parse_constant=lambda _value: (_ for _ in ()).throw(RuntimeError()))
    if not isinstance(environments, list) or not isinstance(expected_scopes, list):
        raise RuntimeError
    expected_root = '/credential-store/.claude' if provider == 'claude_code' else (
        '/credential-store/.codex' if provider == 'codex' else None
    )
    expected_path = expected_root + ('/.credentials.json' if provider == 'claude_code'
                                     else '/auth.json')
    if expected_root is None or credential_path != expected_path:
        raise RuntimeError
    expected_environments = ({
        'CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC': '1',
        'CLAUDE_CONFIG_DIR': '/credential-store/.claude',
        'CLAUDE_SECURESTORAGE_CONFIG_DIR': '/credential-store/.claude',
        'DISABLE_AUTOUPDATER': '1',
        'HTTPS_PROXY': 'http://oauth:8082',
        'HTTP_PROXY': 'http://oauth:8082',
    }, {
        'CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC': '1',
        'CLAUDE_CONFIG_DIR': '/home/agent/.claude',
        'CLAUDE_SECURESTORAGE_CONFIG_DIR': '/credential-store/.claude',
        'DISABLE_AUTOUPDATER': '1',
        'HTTPS_PROXY': 'http://oauth:8082',
        'HTTP_PROXY': 'http://oauth:8082',
    }) if provider == 'claude_code' else ({
        'CODEX_AUTHAPI_BASE_URL': 'https://auth.openai.com',
        'CODEX_HOME': '/credential-store/.codex',
        'HTTPS_PROXY': 'http://oauth:8082',
        'HTTP_PROXY': 'http://oauth:8082',
    },)
    if (dict(environments) not in expected_environments or
            not expected_scopes or
            expected_scopes != sorted(set(expected_scopes)) or
            not all(isinstance(scope, str) and scope for scope in expected_scopes) or
            (provider == 'claude_code' and tuple(expected_scopes) != CLAUDE_SCOPES)):
        raise RuntimeError
except BaseException:
    raise SystemExit(70)

try:
    directory('/credential-store', 0, 0, 0o711)
    directory(expected_root, 10001, 10001, 0o700)
except BaseException:
    raise SystemExit(71)

try:
    content = stable_file(credential_path)
except BaseException:
    raise SystemExit(72)

try:
    try:
        document = json.loads(content.decode('utf-8'), object_pairs_hook=unique,
                              parse_constant=lambda _value: (_ for _ in ()).throw(RuntimeError()))
        if not isinstance(document, dict):
            raise RuntimeError
    except BaseException:
        raise SystemExit(73)
    try:
        if provider == 'claude_code':
            values = claude(document, expected_scopes)
        else:
            values = codex(document)
        if not 1 <= len(values) <= 8 or len(set(values)) != len(values):
            raise RuntimeError
        output = bytearray(HEADER)
        output.extend(struct.pack('>H', len(values)))
        for value in values:
            output.extend(struct.pack('>I', len(value)))
            output.extend(value)
        if len(output) > MAXIMUM:
            raise RuntimeError
        sys.stdout.buffer.write(output)
        sys.stdout.buffer.flush()
    except BaseException:
        raise SystemExit(74)
finally:
    if 'output' in locals():
        clear(output)
    clear(content)
""".strip()


REUSABLE_OAUTH_DOCUMENT_PIPE_CONTENT_SHA256 = reusable_oauth_document_pipe_content_sha256()
