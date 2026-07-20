"""Explicit one-time OAuth enrollment into the project-owned Keychain source."""

from __future__ import annotations

import hashlib
import json
import math
import time
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum

from agent_memory_lab.authentication import (
    AgentProvider,
    ContainerCredentialStoreTarget,
    CredentialSecretGeneration,
    CredentialSecretRegistrar,
    CredentialSecretRegistrationEvidence,
    OfficialOAuthMaterializationContract,
    OwnedSecretRegistryCapability,
)
from agent_memory_lab.authentication.official_oauth import (
    BoundedCredentialSecretRead,
    DockerOfficialOAuthRequest,
    OfficialOAuthBootstrapOperation,
    OfficialOAuthUserInteraction,
)
from agent_memory_lab.authentication.project_oauth_keychain_store import (
    ClaudeProjectOAuthEnrollment,
    CodexProjectOAuthEnrollment,
    ProjectOAuthEnrollmentReceipt,
    ProjectOAuthKeychainState,
    ProjectOAuthKeychainStore,
)
from agent_memory_lab.implementations.authentication.project_oauth_materialization import (
    ProjectOAuthMaterializationProfile,
    build_project_oauth_materialization_profile,
)
from agent_memory_lab.implementations.execution.official_oauth import (
    OfficialOAuthDockerFailureKind,
    OfficialOAuthDockerTransportFailed,
    ReusableOAuthRotationExport,
)

_ENROLLMENT_CONTEXT_SCHEMA = "agent-memory-lab.project-oauth-enrollment-context/v1"


class ProjectOAuthEnrollmentFailureKind(str, Enum):
    """Closed, secret-free failure vocabulary for explicit enrollment."""

    TOPOLOGY_OPEN_FAILED = "topology_open_failed"
    DECLARED_ROUTES_UNPROVEN = "declared_routes_unproven"
    OAUTH_BOOTSTRAP_ACTIVATION_FAILED = "oauth_bootstrap_activation_failed"
    CREDENTIAL_STORE_PREPARATION_FAILED = "credential_store_preparation_failed"
    AUTHORIZATION_CHALLENGE_UNAVAILABLE = "authorization_challenge_unavailable"
    EXPLICIT_USER_INTERACTION_FAILED = "explicit_user_interaction_failed"
    CREDENTIAL_CAPTURE_FAILED = "credential_capture_failed"
    OFFICIAL_LOGIN_COMPLETION_FAILED = "official_login_completion_failed"
    CREDENTIAL_SCAN_FAILED = "credential_scan_failed"
    STABLE_SNAPSHOT_EXPORT_FAILED = "stable_snapshot_export_failed"
    PROJECT_CREDENTIAL_PERSIST_FAILED = "project_credential_persist_failed"
    REUSABLE_SOURCE_RECORD_UNPROVEN = "reusable_source_record_unproven"
    CLEANUP_UNPROVEN = "cleanup_unproven"
    UNEXPECTED_INTERNAL_FAILURE = "unexpected_internal_failure"


class ProjectOAuthEnrollmentFailed(RuntimeError):
    """A fixed, secret-free failure for an unsafe enrollment terminal state."""

    def __init__(self, reason: str) -> None:
        if reason != "project_oauth_enrollment_container_cleanup_unproven":
            raise ValueError("reason is not a project OAuth enrollment failure")
        self.reason = reason
        super().__init__(reason)


@dataclass(frozen=True)
class ProjectOAuthEnrollmentExecutionReceipt:
    """Secret-free proof of one explicit login, cleanup, and Keychain enrollment."""

    provider: AgentProvider
    official_profile_contract_id: str
    official_profile_content_sha256: str
    project_profile_contract_id: str
    project_profile_content_sha256: str
    login_secret_registration: CredentialSecretRegistrationEvidence
    snapshot_secret_registration: CredentialSecretRegistrationEvidence
    keychain_enrollment: ProjectOAuthEnrollmentReceipt
    explicit_user_interaction: bool
    credential_container_destruction_proven: bool
    ambient_provider_credential_source_read: bool
    host_credential_source_mounted: bool
    project_credential_source_persisted: bool
    raw_credential_values_persisted_in_run_artifacts: bool
    raw_process_output_persisted: bool
    bounded_secret_buffers_cleared: bool

    def __post_init__(self) -> None:
        if type(self.provider) is not AgentProvider:
            raise ValueError("provider must be an AgentProvider")
        if (
            type(self.login_secret_registration) is not CredentialSecretRegistrationEvidence
            or self.login_secret_registration.generation
            is not CredentialSecretGeneration.INITIAL_BOOTSTRAP
            or type(self.snapshot_secret_registration) is not CredentialSecretRegistrationEvidence
            or self.snapshot_secret_registration.generation
            is not CredentialSecretGeneration.OAUTH_ROTATION
            or self.login_secret_registration.registration_context_sha256
            != self.snapshot_secret_registration.registration_context_sha256
        ):
            raise ValueError("enrollment secret registrations are mismatched")
        if (
            type(self.keychain_enrollment) is not ProjectOAuthEnrollmentReceipt
            or self.keychain_enrollment.provider is not self.provider
            or self.keychain_enrollment.state is not ProjectOAuthKeychainState.READY
            or self.keychain_enrollment.generation != 1
        ):
            raise ValueError("Keychain enrollment receipt is mismatched")
        if (
            self.explicit_user_interaction is not True
            or self.credential_container_destruction_proven is not True
            or self.ambient_provider_credential_source_read is not False
            or self.host_credential_source_mounted is not False
            or self.project_credential_source_persisted is not True
            or self.raw_credential_values_persisted_in_run_artifacts is not False
            or self.raw_process_output_persisted is not False
            or self.bounded_secret_buffers_cleared is not True
        ):
            raise ValueError("project OAuth enrollment evidence is incomplete")

    @property
    def state(self) -> ProjectOAuthKeychainState:
        return self.keychain_enrollment.state

    @property
    def generation(self) -> int:
        return self.keychain_enrollment.generation


class ProjectOAuthEnrollmentExecutor:
    """Turn one official interactive login into one reusable project credential."""

    def __init__(
        self,
        *,
        official_contract: OfficialOAuthMaterializationContract,
        project_profile: ProjectOAuthMaterializationProfile,
        official_transport: object,
        enrollment_export_transport: object,
        interaction: OfficialOAuthUserInteraction,
        project_store: ProjectOAuthKeychainStore,
        secret_registry: OwnedSecretRegistryCapability,
        monotonic_clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if type(official_contract) is not OfficialOAuthMaterializationContract:
            raise TypeError("official_contract must be an OfficialOAuthMaterializationContract")
        if type(project_profile) is not ProjectOAuthMaterializationProfile:
            raise TypeError("project_profile must be a ProjectOAuthMaterializationProfile")
        if project_profile != build_project_oauth_materialization_profile(project_profile.provider):
            raise ValueError("project_profile must be the exact project OAuth profile")
        if (
            official_contract.provider is not project_profile.provider
            or official_contract.requested_scopes != project_profile.requested_scopes
        ):
            raise ValueError("official login contract differs from the project profile")
        if not callable(getattr(official_transport, "bootstrap", None)):
            raise TypeError("official_transport must implement official OAuth bootstrap")
        if not callable(getattr(enrollment_export_transport, "export_enrollment_payload", None)):
            raise TypeError("enrollment_export_transport must implement stable snapshot export")
        if not all(
            callable(getattr(interaction, name, None))
            for name in (
                "open_official_url",
                "read_claude_one_time_handoff",
                "present_codex_device_code",
            )
        ):
            raise TypeError("interaction must implement OfficialOAuthUserInteraction")
        if type(project_store) is not ProjectOAuthKeychainStore:
            raise TypeError("project_store must be a ProjectOAuthKeychainStore")
        if type(secret_registry) is not OwnedSecretRegistryCapability:
            raise TypeError("secret_registry must be an OwnedSecretRegistryCapability")
        if not callable(monotonic_clock):
            raise TypeError("monotonic_clock must be callable")
        self._official_contract = official_contract
        self._project_profile = project_profile
        self._official_transport = official_transport
        self._enrollment_export_transport = enrollment_export_transport
        self._interaction = interaction
        self._project_store = project_store
        self._secret_registry = secret_registry
        self._clock = monotonic_clock

    def enroll(
        self,
        *,
        target: ContainerCredentialStoreTarget,
        destroy_credential_container: Callable[[float], bool],
        cleanup_timeout_seconds: float,
        work_timeout_seconds: float | None = None,
        absolute_work_deadline_monotonic: float | None = None,
    ) -> ProjectOAuthEnrollmentExecutionReceipt:
        """Login once, register one stable snapshot, destroy tmpfs, then persist."""

        if type(target) is not ContainerCredentialStoreTarget:
            raise TypeError("target must be a ContainerCredentialStoreTarget")
        if (
            target.gateway_identity.provider is not self._project_profile.provider
            or target.container_credential_root != self._project_profile.container_credential_root
        ):
            raise ValueError("enrollment target differs from the project profile")
        if not callable(destroy_credential_container):
            raise TypeError("destroy_credential_container must be callable")
        _require_timeout(cleanup_timeout_seconds, "cleanup_timeout_seconds")

        registrar = CredentialSecretRegistrar(
            self._secret_registry,
            registration_context_sha256=_registration_context_sha256(
                target=target,
                official_contract=self._official_contract,
                project_profile=self._project_profile,
            ),
        )
        login_read: BoundedCredentialSecretRead | None = None
        exported: ReusableOAuthRotationExport | None = None
        enrollment_payload: bytearray | None = None
        login_registration: CredentialSecretRegistrationEvidence | None = None
        snapshot_registration: CredentialSecretRegistrationEvidence | None = None
        work_error: BaseException | None = None
        cleanup_proven = False
        try:
            deadline = _resolve_absolute_work_deadline(
                timeout_seconds=work_timeout_seconds,
                absolute_deadline_monotonic=absolute_work_deadline_monotonic,
                clock=self._clock,
            )
            request = DockerOfficialOAuthRequest.for_contract(
                contract=self._official_contract,
                target=target,
                operation=OfficialOAuthBootstrapOperation.INITIAL_BOOTSTRAP,
                absolute_work_deadline_monotonic=deadline,
            )
            login_read = self._official_transport.bootstrap(
                request=request,
                interaction=self._interaction,
                transient_secret_registrar=registrar.pre_relay_transient_registrar(),
            )
            if type(login_read) is not BoundedCredentialSecretRead:
                raise TypeError("official_transport returned invalid credential ownership")
            login_registration = registrar.register(
                owner=login_read.owner,
                generation=CredentialSecretGeneration.INITIAL_BOOTSTRAP,
                generation_id=(f"enrollment-login-{target.gateway_identity.identity_id}"),
            )
            _require_stable_snapshot_work_remaining(deadline=deadline, clock=self._clock)
            exported = self._enrollment_export_transport.export_enrollment_payload(
                target=target,
                profile=self._project_profile,
                absolute_work_deadline_monotonic=deadline,
            )
            if type(exported) is not ReusableOAuthRotationExport:
                raise TypeError("enrollment_export_transport returned invalid ownership")
            snapshot_registration = registrar.register(
                owner=exported.credential_secret_read.owner,
                generation=CredentialSecretGeneration.OAUTH_ROTATION,
                generation_id=(f"enrollment-snapshot-{target.gateway_identity.identity_id}"),
            )
            enrollment_payload = exported.rotation_payload_owner.take()
            _require_stable_snapshot_work_remaining(deadline=deadline, clock=self._clock)
        except BaseException as error:
            work_error = error
        finally:
            if login_read is not None:
                login_read.owner.destroy()
            if exported is not None:
                exported.credential_secret_read.owner.destroy()
                exported.rotation_payload_owner.destroy()
            try:
                cleanup_proven = destroy_credential_container(cleanup_timeout_seconds) is True
            except BaseException:
                cleanup_proven = False

        if not cleanup_proven:
            if enrollment_payload is not None:
                _clear(enrollment_payload)
            raise ProjectOAuthEnrollmentFailed(
                "project_oauth_enrollment_container_cleanup_unproven"
            ) from None
        if work_error is not None:
            if enrollment_payload is not None:
                _clear(enrollment_payload)
            raise work_error
        if (
            login_registration is None
            or snapshot_registration is None
            or enrollment_payload is None
        ):
            raise AssertionError("completed enrollment did not retain required ownership")

        try:
            if self._project_profile.provider is AgentProvider.CLAUDE_CODE:
                keychain = self._project_store.enroll_claude(
                    ClaudeProjectOAuthEnrollment(
                        refresh_token=enrollment_payload,
                        granted_scopes=exported.claude_granted_scopes,
                    )
                )
            else:
                keychain = self._project_store.enroll_codex(
                    CodexProjectOAuthEnrollment(auth_json=enrollment_payload)
                )
            enrollment_payload = None
            return ProjectOAuthEnrollmentExecutionReceipt(
                provider=self._project_profile.provider,
                official_profile_contract_id=(self._official_contract.profile_contract_id),
                official_profile_content_sha256=(self._official_contract.profile_content_sha256),
                project_profile_contract_id=(self._project_profile.profile_contract_id),
                project_profile_content_sha256=(self._project_profile.profile_content_sha256),
                login_secret_registration=login_registration,
                snapshot_secret_registration=snapshot_registration,
                keychain_enrollment=keychain,
                explicit_user_interaction=True,
                credential_container_destruction_proven=True,
                ambient_provider_credential_source_read=False,
                host_credential_source_mounted=False,
                project_credential_source_persisted=True,
                raw_credential_values_persisted_in_run_artifacts=False,
                raw_process_output_persisted=False,
                bounded_secret_buffers_cleared=True,
            )
        finally:
            if enrollment_payload is not None:
                _clear(enrollment_payload)


def _registration_context_sha256(
    *,
    target: ContainerCredentialStoreTarget,
    official_contract: OfficialOAuthMaterializationContract,
    project_profile: ProjectOAuthMaterializationProfile,
) -> str:
    payload = {
        "agent_container_id": target.agent_container_id,
        "coding_task_id": target.gateway_identity.coding_task_id,
        "gateway_identity_id": target.gateway_identity.identity_id,
        "official_profile": (
            official_contract.profile_contract_id,
            official_contract.profile_content_sha256,
        ),
        "project_profile": (
            project_profile.profile_contract_id,
            project_profile.profile_content_sha256,
        ),
        "provider": project_profile.provider.value,
        "schema_version": _ENROLLMENT_CONTEXT_SCHEMA,
    }
    return hashlib.sha256(
        json.dumps(
            payload,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()


def _absolute_deadline(
    *,
    timeout_seconds: float,
    clock: Callable[[], float],
) -> float:
    started = clock()
    if (
        isinstance(started, bool)
        or not isinstance(started, (int, float))
        or not math.isfinite(started)
        or started < 0
    ):
        raise ValueError("monotonic clock returned an invalid value")
    deadline = float(started) + timeout_seconds
    if not math.isfinite(deadline):
        raise ValueError("project OAuth enrollment deadline is invalid")
    return deadline


def _resolve_absolute_work_deadline(
    *,
    timeout_seconds: float | None,
    absolute_deadline_monotonic: float | None,
    clock: Callable[[], float],
) -> float:
    if (timeout_seconds is None) is (absolute_deadline_monotonic is None):
        raise ValueError(
            "provide exactly one of work_timeout_seconds or " "absolute_work_deadline_monotonic"
        )
    if timeout_seconds is not None:
        _require_timeout(timeout_seconds, "work_timeout_seconds")
        return _absolute_deadline(timeout_seconds=timeout_seconds, clock=clock)
    assert absolute_deadline_monotonic is not None
    if (
        isinstance(absolute_deadline_monotonic, bool)
        or not isinstance(absolute_deadline_monotonic, (int, float))
        or not math.isfinite(absolute_deadline_monotonic)
        or absolute_deadline_monotonic <= 0
    ):
        raise ValueError("absolute_work_deadline_monotonic must be positive and finite")
    deadline = float(absolute_deadline_monotonic)
    _remaining(deadline=deadline, clock=clock)
    return deadline


def _remaining(
    *,
    deadline: float,
    clock: Callable[[], float],
) -> float:
    current = clock()
    if (
        isinstance(current, bool)
        or not isinstance(current, (int, float))
        or not math.isfinite(current)
    ):
        raise ValueError("monotonic clock returned an invalid value")
    remaining = deadline - float(current)
    if not math.isfinite(remaining) or remaining <= 0:
        raise TimeoutError("project OAuth enrollment work deadline expired")
    return remaining


def _require_stable_snapshot_work_remaining(
    *,
    deadline: float,
    clock: Callable[[], float],
) -> None:
    try:
        _remaining(deadline=deadline, clock=clock)
    except TimeoutError:
        raise OfficialOAuthDockerTransportFailed(
            OfficialOAuthDockerFailureKind.STABLE_SNAPSHOT_EXPORT_FAILED
        ) from None


def _require_timeout(value: float, name: str) -> None:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value <= 0
    ):
        raise ValueError(f"{name} must be positive and finite")


def _clear(value: bytearray) -> None:
    value[:] = b"\x00" * len(value)
    value.clear()
