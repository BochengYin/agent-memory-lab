"""Secret-free declarations for task-scoped provider authentication."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import Enum
from pathlib import PurePosixPath
from typing import Protocol

from agent_memory_lab.models.memory import validate_stable_identifier

_SCOPE = re.compile(r"[A-Za-z0-9][A-Za-z0-9:._/-]{0,255}\Z")
_RUNTIME_IDENTITY = re.compile(r"[a-z0-9][a-z0-9_.-]{0,127}\Z")
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_PROVIDER_CREDENTIAL_ROOTS = {
    "claude_code": PurePosixPath("/credential-store/.claude"),
    "codex": PurePosixPath("/credential-store/.codex"),
}
_REGISTRATION_RECEIPT_AUTHORITY = object()
_REGISTRY_CAPABILITY_AUTHORITY = object()


class SecretRegistrationFailed(RuntimeError):
    """Credential values could not be registered with the secret filter."""


class CredentialMaterializerUnavailable(RuntimeError):
    """No exact, evidence-backed credential materializer is installed."""


class AgentProvider(str, Enum):
    """Providers admitted by the first production runtime."""

    CLAUDE_CODE = "claude_code"
    CODEX = "codex"


class CredentialStoreKind(str, Enum):
    """The only credential storage class allowed in an Agent container."""

    ISOLATED_TMPFS = "isolated_tmpfs"


class CredentialBootstrapMethod(str, Enum):
    """Provider-supported ways to create the isolated credential material."""

    OFFICIAL_BROWSER_CODE_ASSISTED = "official_browser_code_assisted"
    APPROVED_REFRESH_TOKEN_SOURCE = "approved_refresh_token_source"
    APPROVED_PROJECT_OAUTH_SOURCE = "approved_project_oauth_source"


class CredentialSecretGeneration(str, Enum):
    """The only secret-registration moments admitted by the runtime."""

    INITIAL_BOOTSTRAP = "initial_bootstrap"
    OAUTH_ROTATION = "oauth_rotation"


@dataclass(frozen=True)
class CodingTaskGatewayIdentity:
    """Stable non-secret gateway identity retained for exactly one CodingTask."""

    identity_id: str
    coding_task_id: str
    provider: AgentProvider

    def __post_init__(self) -> None:
        validate_stable_identifier("identity_id", self.identity_id)
        validate_stable_identifier("coding_task_id", self.coding_task_id)
        if type(self.provider) is not AgentProvider:
            raise ValueError("provider must be an AgentProvider")


@dataclass(frozen=True)
class ContainerCredentialStoreTarget:
    """One container-local tmpfs store writable only through the harness bootstrap."""

    agent_container_id: str = field(repr=False)
    gateway_identity: CodingTaskGatewayIdentity
    tmpfs_mount_root: PurePosixPath = PurePosixPath("/credential-store")
    store_kind: CredentialStoreKind = CredentialStoreKind.ISOLATED_TMPFS
    host_source_mounted: bool = False
    privileged_bootstrap_only: bool = True
    destroy_with_container: bool = True

    def __post_init__(self) -> None:
        if (
            type(self.agent_container_id) is not str
            or _RUNTIME_IDENTITY.fullmatch(self.agent_container_id) is None
        ):
            raise ValueError("agent_container_id must be one safe runtime identity")
        if type(self.gateway_identity) is not CodingTaskGatewayIdentity:
            raise ValueError("gateway_identity must be a CodingTaskGatewayIdentity")
        if self.tmpfs_mount_root != PurePosixPath("/credential-store"):
            raise ValueError("credential tmpfs must use /credential-store")
        if self.store_kind is not CredentialStoreKind.ISOLATED_TMPFS:
            raise ValueError("credential target must be isolated tmpfs")
        if self.host_source_mounted is not False:
            raise ValueError("credential host source mounts are forbidden")
        if self.privileged_bootstrap_only is not True:
            raise ValueError("credential writes require the privileged bootstrap")
        if self.destroy_with_container is not True:
            raise ValueError("credential tmpfs must be destroyed with its container")

    @property
    def container_credential_root(self) -> PurePosixPath:
        return _PROVIDER_CREDENTIAL_ROOTS[self.gateway_identity.provider.value]


@dataclass(frozen=True)
class CredentialMaterializerReadinessRequest:
    """Secret-free exact profile checked before any task resource is created."""

    provider: AgentProvider
    profile_contract_id: str
    profile_content_sha256: str
    requested_scopes: tuple[str, ...]
    bootstrap_method: CredentialBootstrapMethod

    def __post_init__(self) -> None:
        if type(self.provider) is not AgentProvider:
            raise ValueError("provider must be an AgentProvider")
        validate_stable_identifier("profile_contract_id", self.profile_contract_id)
        if _SHA256.fullmatch(self.profile_content_sha256) is None:
            raise ValueError("profile_content_sha256 must be a lowercase SHA-256")
        _require_scopes(self.requested_scopes)
        if type(self.bootstrap_method) is not CredentialBootstrapMethod:
            raise ValueError("bootstrap_method must be a CredentialBootstrapMethod")


@dataclass(frozen=True, init=False)
class CredentialSecretRegistrationEvidence:
    """Safe proof that one raw owner was registered and destroyed."""

    generation: CredentialSecretGeneration
    generation_id: str
    registered_value_count: int
    secret_registration_completed: bool
    raw_owner_destroyed: bool
    registration_context_sha256: str
    _authority: object = field(repr=False, compare=False)

    def __post_init__(self) -> None:
        if type(self.generation) is not CredentialSecretGeneration:
            raise ValueError("generation must be a CredentialSecretGeneration")
        validate_stable_identifier("generation_id", self.generation_id)
        if (
            isinstance(self.registered_value_count, bool)
            or not isinstance(self.registered_value_count, int)
            or self.registered_value_count <= 0
        ):
            raise ValueError("registered_value_count must be a positive integer")
        if self.secret_registration_completed is not True:
            raise ValueError("secret registration must complete")
        if self.raw_owner_destroyed is not True:
            raise ValueError("raw secret owner must be destroyed")
        if _SHA256.fullmatch(self.registration_context_sha256) is None:
            raise ValueError("registration_context_sha256 must be a lowercase SHA-256")
        if self._authority is not _REGISTRATION_RECEIPT_AUTHORITY:
            raise TypeError("registration evidence requires the secret registrar capability")

    @classmethod
    def _registered(
        cls,
        *,
        generation: CredentialSecretGeneration,
        generation_id: str,
        registered_value_count: int,
        registration_context_sha256: str,
    ) -> CredentialSecretRegistrationEvidence:
        value = object.__new__(cls)
        object.__setattr__(value, "generation", generation)
        object.__setattr__(value, "generation_id", generation_id)
        object.__setattr__(value, "registered_value_count", registered_value_count)
        object.__setattr__(value, "secret_registration_completed", True)
        object.__setattr__(value, "raw_owner_destroyed", True)
        object.__setattr__(value, "registration_context_sha256", registration_context_sha256)
        object.__setattr__(value, "_authority", _REGISTRATION_RECEIPT_AUTHORITY)
        value.__post_init__()
        return value


class DestroyableCredentialSecretOwner:
    """Mutable single-use owner; raw bytes are zeroed on every terminal path."""

    def __init__(self, values: tuple[bytearray, ...]) -> None:
        if (
            type(values) is not tuple
            or not values
            or any(type(value) is not bytearray or not value for value in values)
        ):
            raise ValueError("values must contain non-empty bytearray owners")
        self._values = values
        self._destroyed = False

    def __repr__(self) -> str:
        return (
            "DestroyableCredentialSecretOwner(<destroyed>)"
            if self._destroyed
            else "DestroyableCredentialSecretOwner(<owned-secret-bytes>)"
        )

    @property
    def destroyed(self) -> bool:
        return self._destroyed

    def destroy(self) -> None:
        """Clear this owner without registering it.

        Adapters use this on every pre-registration failure path.  The operation is
        idempotent so cleanup code can call it unconditionally.
        """

        if not self._destroyed:
            self._destroy()

    def register_and_destroy(
        self,
        register_secret_values: Callable[[tuple[memoryview, ...]], None],
    ) -> int:
        if self._destroyed:
            raise SecretRegistrationFailed("raw secret owner was already consumed")
        if not callable(register_secret_values):
            self._destroy()
            raise SecretRegistrationFailed("credential secret registration failed")
        try:
            if any(
                not _is_bounded_strict_utf8_secret(value)
                for value in self._values
            ):
                raise ValueError
            views = tuple(memoryview(value).toreadonly() for value in self._values)
            register_secret_values(views)
            return len(views)
        except Exception:
            raise SecretRegistrationFailed("credential secret registration failed") from None
        finally:
            self._destroy()

    def _destroy(self) -> None:
        for value in self._values:
            value[:] = b"\x00" * len(value)
        self._values = ()
        self._destroyed = True


def _is_bounded_strict_utf8_secret(value: bytearray) -> bool:
    if not value or len(value) > 16 * 1024 or b"\x00" in value:
        return False
    try:
        value.decode("utf-8", errors="strict")
    except UnicodeDecodeError:
        return False
    return True


class OwnedSecretRegistryCapability:
    """Exact capability issued by the rejecting RunRecord secret registry."""

    def __init__(
        self,
        register: Callable[[tuple[memoryview, ...]], None],
        *,
        _authority: object,
    ) -> None:
        if _authority is not _REGISTRY_CAPABILITY_AUTHORITY or not callable(register):
            raise TypeError("owned-secret registry capability requires registry authority")
        self._register = register

    @classmethod
    def _issued_by_run_record_registry(
        cls,
        register: Callable[[tuple[memoryview, ...]], None],
    ) -> OwnedSecretRegistryCapability:
        return cls(register, _authority=_REGISTRY_CAPABILITY_AUTHORITY)

    def _register_owned(self, values: tuple[memoryview, ...]) -> None:
        self._register(values)


class CredentialSecretRegistrar:
    """Register initial or rotated values before any safe evidence is returned."""

    def __init__(
        self,
        registry: OwnedSecretRegistryCapability,
        *,
        registration_context_sha256: str,
    ) -> None:
        if type(registry) is not OwnedSecretRegistryCapability:
            raise TypeError("registry must be an OwnedSecretRegistryCapability")
        self._registry = registry
        if _SHA256.fullmatch(registration_context_sha256) is None:
            raise ValueError("registration_context_sha256 must be a lowercase SHA-256")
        self._registration_context_sha256 = registration_context_sha256

    def pre_relay_transient_registrar(self) -> PreRelayTransientSecretRegistrar:
        """Derive the narrow registrar used before exposing OAuth handshake values."""

        return PreRelayTransientSecretRegistrar(self._registry)

    def register(
        self,
        *,
        owner: DestroyableCredentialSecretOwner,
        generation: CredentialSecretGeneration,
        generation_id: str,
    ) -> CredentialSecretRegistrationEvidence:
        if type(owner) is not DestroyableCredentialSecretOwner:
            raise TypeError("owner must be a DestroyableCredentialSecretOwner")
        if type(generation) is not CredentialSecretGeneration:
            raise TypeError("generation must be a CredentialSecretGeneration")
        validate_stable_identifier("generation_id", generation_id)
        count = owner.register_and_destroy(self._registry._register_owned)
        return CredentialSecretRegistrationEvidence._registered(
            generation=generation,
            generation_id=generation_id,
            registered_value_count=count,
            registration_context_sha256=self._registration_context_sha256,
        )


class PreRelayTransientSecretRegistrar:
    """Register bounded OAuth handshake values before their only external relay.

    These values are protected by the same append-only rejecting secret registry as
    materialized credentials, but they are not credential generations and therefore
    do not produce a credential registration receipt.
    """

    def __init__(self, registry: OwnedSecretRegistryCapability) -> None:
        if type(registry) is not OwnedSecretRegistryCapability:
            raise TypeError("registry must be an OwnedSecretRegistryCapability")
        self._registry = registry

    def register(self, *, owner: DestroyableCredentialSecretOwner) -> int:
        if type(owner) is not DestroyableCredentialSecretOwner:
            raise TypeError("owner must be a DestroyableCredentialSecretOwner")
        return owner.register_and_destroy(self._registry._register_owned)


@dataclass(frozen=True, init=False)
class CredentialBootstrapEvidence:
    """Sanitized bootstrap result produced only after registration and buffer clearing.

    The raw-output fields make a deliberately narrow claim: raw provider output was
    never persisted by the adapter and every adapter-owned mutable secret buffer was
    cleared. They do not claim erasure of immutable interpreter or provider copies.
    """

    coding_task_id: str
    gateway_identity_id: str
    secret_registration: CredentialSecretRegistrationEvidence
    credential_materialized_in_isolated_store: bool
    ambient_provider_credential_source_read: bool
    project_credential_source_read: bool
    host_credential_source_mounted: bool
    project_credential_source_persisted: bool
    raw_credential_values_persisted_in_run_artifacts: bool
    raw_process_output_persisted: bool
    bounded_secret_buffers_cleared: bool
    registration_context_sha256: str
    agent_container_id: str = field(repr=False)
    profile_contract_id: str
    profile_content_sha256: str
    requested_scopes: tuple[str, ...]
    bootstrap_method: CredentialBootstrapMethod
    container_credential_root: PurePosixPath
    _authority: object = field(repr=False, compare=False)

    def __post_init__(self) -> None:
        validate_stable_identifier("coding_task_id", self.coding_task_id)
        validate_stable_identifier("gateway_identity_id", self.gateway_identity_id)
        if type(self.secret_registration) is not CredentialSecretRegistrationEvidence:
            raise ValueError("secret_registration must be CredentialSecretRegistrationEvidence")
        if self.secret_registration.generation is not CredentialSecretGeneration.INITIAL_BOOTSTRAP:
            raise ValueError("bootstrap requires initial secret registration evidence")
        if self.credential_materialized_in_isolated_store is not True:
            raise ValueError("credential materialization in the isolated store must be proven")
        if self.ambient_provider_credential_source_read is not False:
            raise ValueError("ambient provider credential source reads are forbidden")
        if self.project_credential_source_read is not True:
            raise ValueError("project credential source read must be proven")
        if self.host_credential_source_mounted is not False:
            raise ValueError("host credential source mounts are forbidden")
        if self.project_credential_source_persisted is not True:
            raise ValueError("project credential source persistence must be proven")
        if self.raw_credential_values_persisted_in_run_artifacts is not False:
            raise ValueError("raw credential values cannot be persisted in run artifacts")
        if self.raw_process_output_persisted is not False:
            raise ValueError("raw process output cannot be persisted")
        if self.bounded_secret_buffers_cleared is not True:
            raise ValueError("bounded secret buffers must be cleared")
        if self._authority is not _REGISTRATION_RECEIPT_AUTHORITY:
            raise TypeError("bootstrap evidence requires a registered secret receipt")
        if self.secret_registration.registration_context_sha256 != self.registration_context_sha256:
            raise ValueError("bootstrap and secret receipt contexts must match")
        if _RUNTIME_IDENTITY.fullmatch(self.agent_container_id) is None:
            raise ValueError("agent_container_id must be one safe runtime identity")
        validate_stable_identifier("profile_contract_id", self.profile_contract_id)
        if _SHA256.fullmatch(self.profile_content_sha256) is None:
            raise ValueError("profile_content_sha256 must be a lowercase SHA-256")
        _require_scopes(self.requested_scopes)
        if type(self.bootstrap_method) is not CredentialBootstrapMethod:
            raise ValueError("bootstrap_method must be a CredentialBootstrapMethod")
        if type(self.container_credential_root) is not PurePosixPath:
            raise ValueError("container_credential_root must be a PurePosixPath")

    @classmethod
    def registered(
        cls,
        *,
        plan: CredentialMaterializationPlan,
        secret_registration: CredentialSecretRegistrationEvidence,
        credential_materialized_in_isolated_store: bool,
        ambient_provider_credential_source_read: bool,
        project_credential_source_read: bool,
        host_credential_source_mounted: bool,
        project_credential_source_persisted: bool,
        raw_credential_values_persisted_in_run_artifacts: bool,
        raw_process_output_persisted: bool,
        bounded_secret_buffers_cleared: bool,
    ) -> CredentialBootstrapEvidence:
        if type(plan) is not CredentialMaterializationPlan:
            raise TypeError("plan must be a CredentialMaterializationPlan")
        context = credential_registration_context_sha256(plan)
        if (
            type(secret_registration) is not CredentialSecretRegistrationEvidence
            or secret_registration.registration_context_sha256 != context
        ):
            raise ValueError("secret registration receipt must match the exact target")
        value = object.__new__(cls)
        object.__setattr__(value, "coding_task_id", plan.coding_task_id)
        object.__setattr__(value, "gateway_identity_id", plan.gateway_identity.identity_id)
        object.__setattr__(value, "secret_registration", secret_registration)
        object.__setattr__(
            value,
            "credential_materialized_in_isolated_store",
            credential_materialized_in_isolated_store,
        )
        object.__setattr__(
            value,
            "ambient_provider_credential_source_read",
            ambient_provider_credential_source_read,
        )
        object.__setattr__(
            value,
            "project_credential_source_read",
            project_credential_source_read,
        )
        object.__setattr__(
            value,
            "host_credential_source_mounted",
            host_credential_source_mounted,
        )
        object.__setattr__(
            value,
            "project_credential_source_persisted",
            project_credential_source_persisted,
        )
        object.__setattr__(
            value,
            "raw_credential_values_persisted_in_run_artifacts",
            raw_credential_values_persisted_in_run_artifacts,
        )
        object.__setattr__(
            value,
            "raw_process_output_persisted",
            raw_process_output_persisted,
        )
        object.__setattr__(
            value,
            "bounded_secret_buffers_cleared",
            bounded_secret_buffers_cleared,
        )
        object.__setattr__(value, "registration_context_sha256", context)
        object.__setattr__(value, "agent_container_id", plan.target.agent_container_id)
        object.__setattr__(value, "profile_contract_id", plan.profile_contract_id)
        object.__setattr__(value, "profile_content_sha256", plan.profile_content_sha256)
        object.__setattr__(value, "requested_scopes", plan.requested_scopes)
        object.__setattr__(value, "bootstrap_method", plan.bootstrap_method)
        object.__setattr__(value, "container_credential_root", plan.container_credential_root)
        object.__setattr__(value, "_authority", _REGISTRATION_RECEIPT_AUTHORITY)
        value.__post_init__()
        return value


class PrivilegedCredentialStoreBootstrap(Protocol):
    """The only capability a materializer receives for writing the container tmpfs."""

    @property
    def target(self) -> ContainerCredentialStoreTarget: ...

    @property
    def work_timeout_seconds(self) -> int: ...

    def execute(
        self,
        *,
        arguments: tuple[str, ...],
    ) -> CredentialBootstrapEvidence: ...


class CredentialMaterializer(Protocol):
    """Injectable official bootstrap/secret-source boundary."""

    def require_ready(self, request: CredentialMaterializerReadinessRequest) -> None: ...

    def materialize(
        self,
        *,
        plan: CredentialMaterializationPlan,
        bootstrap: PrivilegedCredentialStoreBootstrap,
    ) -> CredentialMaterializationResult: ...


class FailClosedCredentialMaterializer:
    """Default production seam until provider-facing evidence is explicitly locked."""

    def require_ready(self, request: CredentialMaterializerReadinessRequest) -> None:
        if type(request) is not CredentialMaterializerReadinessRequest:
            raise TypeError("request must be a CredentialMaterializerReadinessRequest")
        raise CredentialMaterializerUnavailable("credential materializer evidence is unavailable")

    def materialize(
        self,
        *,
        plan: CredentialMaterializationPlan,
        bootstrap: PrivilegedCredentialStoreBootstrap,
    ) -> CredentialMaterializationResult:
        del plan, bootstrap
        raise CredentialMaterializerUnavailable("credential materializer evidence is unavailable")


@dataclass(frozen=True)
class CredentialMaterializationPlan:
    """A provider credential store declaration without credential bytes."""

    coding_task_id: str
    provider: AgentProvider
    gateway_identity: CodingTaskGatewayIdentity
    target: ContainerCredentialStoreTarget
    container_credential_root: PurePosixPath
    profile_contract_id: str
    profile_content_sha256: str
    requested_scopes: tuple[str, ...]
    bootstrap_method: CredentialBootstrapMethod
    ambient_provider_credential_source_read: bool
    project_credential_source_read: bool
    host_credential_source_mounted: bool
    project_credential_source_persisted: bool
    raw_credential_values_persisted_in_run_artifacts: bool
    store_kind: CredentialStoreKind = CredentialStoreKind.ISOLATED_TMPFS
    destroy_at_coding_task_end: bool = True

    def __post_init__(self) -> None:
        validate_stable_identifier("coding_task_id", self.coding_task_id)
        if type(self.provider) is not AgentProvider:
            raise ValueError("provider must be an AgentProvider")
        if type(self.gateway_identity) is not CodingTaskGatewayIdentity:
            raise ValueError("gateway_identity must be a CodingTaskGatewayIdentity")
        if self.gateway_identity.coding_task_id != self.coding_task_id:
            raise ValueError("gateway identity coding task must match coding_task_id")
        if self.gateway_identity.provider is not self.provider:
            raise ValueError("gateway identity provider must match provider")
        if type(self.target) is not ContainerCredentialStoreTarget:
            raise ValueError("target must be a ContainerCredentialStoreTarget")
        if self.target.gateway_identity != self.gateway_identity:
            raise ValueError("credential target must match the gateway identity")
        if type(self.container_credential_root) is not PurePosixPath:
            raise ValueError("container_credential_root must be a PurePosixPath")
        expected_root = _PROVIDER_CREDENTIAL_ROOTS[self.provider.value]
        if self.container_credential_root != expected_root:
            raise ValueError("container credential root must match the provider profile")
        validate_stable_identifier("profile_contract_id", self.profile_contract_id)
        if _SHA256.fullmatch(self.profile_content_sha256) is None:
            raise ValueError("profile_content_sha256 must be a lowercase SHA-256")
        _require_scopes(self.requested_scopes)
        if type(self.bootstrap_method) is not CredentialBootstrapMethod:
            raise ValueError("bootstrap_method must be a CredentialBootstrapMethod")
        if self.store_kind is not CredentialStoreKind.ISOLATED_TMPFS:
            raise ValueError("credential store must be isolated tmpfs")
        if self.ambient_provider_credential_source_read is not False:
            raise ValueError("ambient provider credential source reads are forbidden")
        if self.project_credential_source_read is not True:
            raise ValueError("project credential source must be read")
        if self.host_credential_source_mounted is not False:
            raise ValueError("host credential source mounts are forbidden")
        if self.project_credential_source_persisted is not True:
            raise ValueError("project credential source must remain persisted")
        if self.raw_credential_values_persisted_in_run_artifacts is not False:
            raise ValueError("run artifacts cannot persist raw credential values")
        if self.destroy_at_coding_task_end is not True:
            raise ValueError("credential store must be destroyed at CodingTask end")


@dataclass(frozen=True)
class CredentialMaterializationEvidence:
    """Persistable evidence that intentionally omits paths and credential values."""

    coding_task_id: str
    provider: AgentProvider
    gateway_identity_id: str
    container_credential_root: PurePosixPath
    store_kind: CredentialStoreKind
    secret_registration_completed: bool
    credential_materialized_in_isolated_store: bool
    ambient_provider_credential_source_read: bool
    project_credential_source_read: bool
    host_credential_source_mounted: bool
    project_credential_source_persisted: bool
    raw_credential_values_persisted_in_run_artifacts: bool
    raw_process_output_persisted: bool
    bounded_secret_buffers_cleared: bool
    destroy_at_coding_task_end: bool

    def __post_init__(self) -> None:
        validate_stable_identifier("coding_task_id", self.coding_task_id)
        validate_stable_identifier("gateway_identity_id", self.gateway_identity_id)
        if type(self.provider) is not AgentProvider:
            raise ValueError("provider must be an AgentProvider")
        if type(self.container_credential_root) is not PurePosixPath:
            raise ValueError("container_credential_root must be a PurePosixPath")
        if self.store_kind is not CredentialStoreKind.ISOLATED_TMPFS:
            raise ValueError("credential evidence requires isolated tmpfs")
        if self.secret_registration_completed is not True:
            raise ValueError(
                "credential values must be registered before materialization completes"
            )
        if self.credential_materialized_in_isolated_store is not True:
            raise ValueError("credential materialization must complete in the isolated store")
        if self.ambient_provider_credential_source_read is not False:
            raise ValueError("credential evidence cannot claim ambient provider source reads")
        if self.project_credential_source_read is not True:
            raise ValueError("credential evidence must prove the project source read")
        if self.host_credential_source_mounted is not False:
            raise ValueError("credential evidence cannot claim a host credential source mount")
        if self.project_credential_source_persisted is not True:
            raise ValueError("credential evidence must prove project credential source persistence")
        if self.raw_credential_values_persisted_in_run_artifacts is not False:
            raise ValueError(
                "credential evidence cannot claim raw credential values in run artifacts"
            )
        if self.raw_process_output_persisted is not False:
            raise ValueError("raw process output cannot be persisted")
        if self.bounded_secret_buffers_cleared is not True:
            raise ValueError("bounded secret buffers must be cleared")
        if self.destroy_at_coding_task_end is not True:
            raise ValueError("credential evidence must require CodingTask-scoped destruction")


@dataclass(frozen=True, init=False)
class CredentialMaterializationResult:
    """Private mount binding plus a safe record projection.

    Construction goes through :meth:`registered`; secret values are handed to the
    recorder's secret registry before the result exists and are never retained.
    """

    plan: CredentialMaterializationPlan
    secret_registration_completed: bool
    evidence: CredentialMaterializationEvidence

    def __post_init__(self) -> None:
        if type(self.plan) is not CredentialMaterializationPlan:
            raise ValueError("plan must be a CredentialMaterializationPlan")
        if self.secret_registration_completed is not True:
            raise ValueError("secret registration must complete before materialization")
        if type(self.evidence) is not CredentialMaterializationEvidence:
            raise ValueError("evidence must be CredentialMaterializationEvidence")
        if (
            self.evidence.coding_task_id != self.plan.coding_task_id
            or self.evidence.provider is not self.plan.provider
            or self.evidence.gateway_identity_id != self.plan.gateway_identity.identity_id
            or self.evidence.container_credential_root != self.plan.container_credential_root
            or self.evidence.ambient_provider_credential_source_read
            is not self.plan.ambient_provider_credential_source_read
            or self.evidence.project_credential_source_read
            is not self.plan.project_credential_source_read
            or self.evidence.host_credential_source_mounted
            is not self.plan.host_credential_source_mounted
            or self.evidence.project_credential_source_persisted
            is not self.plan.project_credential_source_persisted
            or self.evidence.raw_credential_values_persisted_in_run_artifacts
            is not self.plan.raw_credential_values_persisted_in_run_artifacts
        ):
            raise ValueError("credential evidence must match its materialization plan")

    @property
    def container_credential_root(self) -> PurePosixPath:
        return self.plan.container_credential_root

    @property
    def gateway_identity(self) -> CodingTaskGatewayIdentity:
        return self.plan.gateway_identity

    @classmethod
    def registered(
        cls,
        *,
        plan: CredentialMaterializationPlan,
        bootstrap_evidence: CredentialBootstrapEvidence,
    ) -> CredentialMaterializationResult:
        if type(plan) is not CredentialMaterializationPlan:
            raise ValueError("plan must be a CredentialMaterializationPlan")
        if (
            type(bootstrap_evidence) is not CredentialBootstrapEvidence
            or bootstrap_evidence.coding_task_id != plan.coding_task_id
            or bootstrap_evidence.gateway_identity_id != plan.gateway_identity.identity_id
            or bootstrap_evidence.agent_container_id != plan.target.agent_container_id
            or bootstrap_evidence.profile_contract_id != plan.profile_contract_id
            or bootstrap_evidence.profile_content_sha256 != plan.profile_content_sha256
            or bootstrap_evidence.requested_scopes != plan.requested_scopes
            or bootstrap_evidence.bootstrap_method is not plan.bootstrap_method
            or bootstrap_evidence.container_credential_root != plan.container_credential_root
            or bootstrap_evidence.ambient_provider_credential_source_read
            is not plan.ambient_provider_credential_source_read
            or bootstrap_evidence.project_credential_source_read
            is not plan.project_credential_source_read
            or bootstrap_evidence.host_credential_source_mounted
            is not plan.host_credential_source_mounted
            or bootstrap_evidence.project_credential_source_persisted
            is not plan.project_credential_source_persisted
            or bootstrap_evidence.raw_credential_values_persisted_in_run_artifacts
            is not plan.raw_credential_values_persisted_in_run_artifacts
            or bootstrap_evidence.registration_context_sha256
            != credential_registration_context_sha256(plan)
        ):
            raise ValueError("bootstrap evidence must match its materialization plan")
        evidence = CredentialMaterializationEvidence(
            coding_task_id=plan.coding_task_id,
            provider=plan.provider,
            gateway_identity_id=plan.gateway_identity.identity_id,
            container_credential_root=plan.container_credential_root,
            store_kind=plan.store_kind,
            secret_registration_completed=(
                bootstrap_evidence.secret_registration.secret_registration_completed
            ),
            credential_materialized_in_isolated_store=(
                bootstrap_evidence.credential_materialized_in_isolated_store
            ),
            ambient_provider_credential_source_read=(
                bootstrap_evidence.ambient_provider_credential_source_read
            ),
            project_credential_source_read=(bootstrap_evidence.project_credential_source_read),
            host_credential_source_mounted=(bootstrap_evidence.host_credential_source_mounted),
            project_credential_source_persisted=(
                bootstrap_evidence.project_credential_source_persisted
            ),
            raw_credential_values_persisted_in_run_artifacts=(
                bootstrap_evidence.raw_credential_values_persisted_in_run_artifacts
            ),
            raw_process_output_persisted=(bootstrap_evidence.raw_process_output_persisted),
            bounded_secret_buffers_cleared=(bootstrap_evidence.bounded_secret_buffers_cleared),
            destroy_at_coding_task_end=True,
        )
        result = object.__new__(cls)
        object.__setattr__(result, "plan", plan)
        object.__setattr__(result, "secret_registration_completed", True)
        object.__setattr__(result, "evidence", evidence)
        result.__post_init__()
        return result


def build_provider_credential_plan(
    *,
    identity: CodingTaskGatewayIdentity,
    target: ContainerCredentialStoreTarget,
    profile_contract_id: str,
    profile_content_sha256: str,
    requested_scopes: tuple[str, ...],
    bootstrap_method: CredentialBootstrapMethod,
) -> CredentialMaterializationPlan:
    """Resolve one of the two admitted provider credential layouts."""

    if type(identity) is not CodingTaskGatewayIdentity:
        raise ValueError("identity must be a CodingTaskGatewayIdentity")
    if type(target) is not ContainerCredentialStoreTarget:
        raise ValueError("target must be a ContainerCredentialStoreTarget")
    return CredentialMaterializationPlan(
        coding_task_id=identity.coding_task_id,
        provider=identity.provider,
        gateway_identity=identity,
        target=target,
        container_credential_root=_PROVIDER_CREDENTIAL_ROOTS[identity.provider.value],
        profile_contract_id=profile_contract_id,
        profile_content_sha256=profile_content_sha256,
        requested_scopes=requested_scopes,
        bootstrap_method=bootstrap_method,
        ambient_provider_credential_source_read=False,
        project_credential_source_read=True,
        host_credential_source_mounted=False,
        project_credential_source_persisted=True,
        raw_credential_values_persisted_in_run_artifacts=False,
    )


def credential_registration_context_sha256(
    plan: CredentialMaterializationPlan,
) -> str:
    """Bind a registrar receipt to one exact container/store/profile request."""

    if type(plan) is not CredentialMaterializationPlan:
        raise TypeError("plan must be a CredentialMaterializationPlan")
    payload = {
        "coding_task_id": plan.coding_task_id,
        "provider": plan.provider.value,
        "gateway_identity_id": plan.gateway_identity.identity_id,
        "agent_container_id": plan.target.agent_container_id,
        "tmpfs_mount_root": str(plan.target.tmpfs_mount_root),
        "container_credential_root": str(plan.container_credential_root),
        "profile_contract_id": plan.profile_contract_id,
        "profile_content_sha256": plan.profile_content_sha256,
        "requested_scopes": plan.requested_scopes,
        "bootstrap_method": plan.bootstrap_method.value,
        "ambient_provider_credential_source_read": (plan.ambient_provider_credential_source_read),
        "project_credential_source_read": plan.project_credential_source_read,
        "host_credential_source_mounted": plan.host_credential_source_mounted,
        "project_credential_source_persisted": plan.project_credential_source_persisted,
        "raw_credential_values_persisted_in_run_artifacts": (
            plan.raw_credential_values_persisted_in_run_artifacts
        ),
    }
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _require_scopes(scopes: tuple[str, ...]) -> None:
    if (
        type(scopes) is not tuple
        or not scopes
        or any(type(scope) is not str or _SCOPE.fullmatch(scope) is None for scope in scopes)
    ):
        raise ValueError("requested_scopes must contain bounded provider scope names")
    if scopes != tuple(sorted(set(scopes))):
        raise ValueError("requested_scopes must use canonical unique order")
