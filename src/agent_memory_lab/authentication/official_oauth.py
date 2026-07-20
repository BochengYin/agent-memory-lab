"""Pinned official OAuth materialization contracts without host credential access."""

from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass, field
from enum import Enum
from pathlib import PurePosixPath
from typing import Protocol
from urllib.parse import parse_qsl, urlsplit

from agent_memory_lab.authentication.models import (
    AgentProvider,
    ContainerCredentialStoreTarget,
    CredentialBootstrapMethod,
    CredentialMaterializationPlan,
    CredentialMaterializationResult,
    CredentialMaterializerReadinessRequest,
    CredentialMaterializerUnavailable,
    CredentialSecretGeneration,
    CredentialSecretRegistrationEvidence,
    DestroyableCredentialSecretOwner,
    PreRelayTransientSecretRegistrar,
    PrivilegedCredentialStoreBootstrap,
)
from agent_memory_lab.models.memory import validate_stable_identifier

CLAUDE_AUTHORIZATION_URL_PREFIX = "https://claude.com/cai/oauth/authorize?"
CLAUDE_SUBSCRIPTION_CLIENT_ID = "9d1c250a-e61b-44d9-88ed-5944d1962f5e"
CLAUDE_SUBSCRIPTION_REDIRECT_URI = "https://platform.claude.com/oauth/code/callback"
CLAUDE_SUBSCRIPTION_SCOPES = (
    "org:create_api_key",
    "user:file_upload",
    "user:inference",
    "user:mcp_servers",
    "user:profile",
    "user:sessions:claude_code",
)
CODEX_DEVICE_VERIFICATION_URL = "https://auth.openai.com/codex/device"
OAUTH_GATEWAY_URL = "http://oauth:8082"
AGENT_UID = 10001
AGENT_GID = 10001
MAXIMUM_OAUTH_IO_BYTES = 64 * 1024
MAXIMUM_CLAUDE_HANDOFF_BYTES = 16 * 1024
OFFICIAL_OAUTH_CONTRACT_SCHEMA_VERSION = "agent-memory-lab.official-oauth-materialization/v2"
CLAUDE_CREDENTIAL_DOCUMENT_CONTRACT = (
    ("top_level_required", ("claudeAiOauth",)),
    ("top_level_unknown_fields", ("accepted_bounded",)),
    (
        "claudeAiOauth_required",
        (
            "accessToken",
            "expiresAt",
            "refreshToken",
            "scopes",
        ),
    ),
    (
        "claudeAiOauth_scopes_value_kind",
        ("nonempty_list_of_nonempty_strings",),
    ),
    (
        "claudeAiOauth_scopes_relation_to_requested_scopes",
        ("provider_observed_not_required_equal",),
    ),
    (
        "claudeAiOauth_optional",
        ("clientId", "rateLimitTier", "subscriptionType"),
    ),
    (
        "claudeAiOauth_optional_value_kind",
        ("omitted", "null", "bounded_nonempty_ascii_string"),
    ),
    (
        "claudeAiOauth_optional_null_semantics",
        ("sanitized_absent", "preserve_original_structure"),
    ),
    (
        "claudeAiOauth_optional_secret_registration",
        ("known_observational_metadata_excluded",),
    ),
    ("claudeAiOauth_unknown_fields", ("accepted_bounded",)),
    (
        "unknown_string_leaves",
        ("nonempty_utf8_registered_as_secret",),
    ),
    ("unknown_string_maximum_utf8_bytes", ("16384",)),
    ("unknown_field_maximum_traversal_depth", ("8",)),
    ("unknown_field_maximum_traversed_values", ("256",)),
    ("secret_registration_maximum_unique_values", ("8",)),
)
CODEX_CREDENTIAL_DOCUMENT_CONTRACT = (
    (
        "top_level_required",
        ("OPENAI_API_KEY", "auth_mode", "last_refresh", "tokens"),
    ),
    ("OPENAI_API_KEY_exact", ("null",)),
    ("auth_mode_exact", ("chatgpt",)),
    ("tokens_required", ("access_token", "id_token", "refresh_token")),
    ("tokens_optional", ("account_id",)),
)
_SCOPE = re.compile(r"[A-Za-z0-9][A-Za-z0-9:._/-]{0,255}\Z")
_SAFE_USER_AGENT = re.compile(r"[\x20-\x7e]{1,512}\Z")
_INVALID_PERCENT_ESCAPE = re.compile(r"%(?![0-9A-Fa-f]{2})")
_CLAUDE_ONE_TIME_VALUE = re.compile(r"[A-Za-z0-9._~+/=-]{16,4096}\Z", re.ASCII)
_CLAUDE_AUTHORIZATION_QUERY_KEYS = frozenset(
    {
        "client_id",
        "code",
        "code_challenge",
        "code_challenge_method",
        "redirect_uri",
        "response_type",
        "scope",
        "state",
    }
)


class OAuthBootstrapInteractionUnavailable(CredentialMaterializerUnavailable):
    """No explicit non-TTY user interaction capability was installed."""


class ClaudeAuthorizationUrlRejected(CredentialMaterializerUnavailable):
    """The provider prompt differed from the pinned Claude subscription contract."""


@dataclass(frozen=True, init=False)
class ParsedClaudeAuthorizationUrl:
    """Repr-safe parsed URL plus the transient values that must precede relay."""

    authorization_url: str = field(repr=False)
    state: str = field(repr=False)
    transient_secret_owner: DestroyableCredentialSecretOwner = field(repr=False)

    @classmethod
    def _validated(
        cls,
        *,
        authorization_url: str,
        state: str,
        transient_secret_owner: DestroyableCredentialSecretOwner,
    ) -> ParsedClaudeAuthorizationUrl:
        value = object.__new__(cls)
        object.__setattr__(value, "authorization_url", authorization_url)
        object.__setattr__(value, "state", state)
        object.__setattr__(value, "transient_secret_owner", transient_secret_owner)
        return value

    def destroy(self) -> None:
        """Clear the unconsumed mutable owner on a validation-only path."""

        self.transient_secret_owner.destroy()


def parse_claude_authorization_url(value: str) -> ParsedClaudeAuthorizationUrl:
    """Parse exactly the pinned Claude 2.1.185 subscription authorize URL."""

    try:
        if type(value) is not str or not value.startswith(CLAUDE_AUTHORIZATION_URL_PREFIX):
            raise ValueError
        parsed = urlsplit(value)
        port = parsed.port
        if (
            parsed.scheme != "https"
            or parsed.netloc != "claude.com"
            or parsed.hostname != "claude.com"
            or parsed.path != "/cai/oauth/authorize"
            or port is not None
            or parsed.username is not None
            or parsed.password is not None
            or not parsed.query
            or parsed.fragment
            or len(parsed.query.encode("utf-8")) > 8192
            or _INVALID_PERCENT_ESCAPE.search(parsed.query) is not None
        ):
            raise ValueError
        pairs = parse_qsl(
            parsed.query,
            keep_blank_values=True,
            strict_parsing=True,
            max_num_fields=len(_CLAUDE_AUTHORIZATION_QUERY_KEYS),
            errors="strict",
        )
        fields = dict(pairs)
        scopes = fields.get("scope", "").split(" ")
        if (
            len(pairs) != len(fields)
            or frozenset(fields) != _CLAUDE_AUTHORIZATION_QUERY_KEYS
            or any(not item for item in fields.values())
            or fields.get("client_id") != CLAUDE_SUBSCRIPTION_CLIENT_ID
            or fields.get("code") != "true"
            or fields.get("code_challenge_method") != "S256"
            or fields.get("redirect_uri") != CLAUDE_SUBSCRIPTION_REDIRECT_URI
            or fields.get("response_type") != "code"
            or any(not scope for scope in scopes)
            or len(scopes) != len(set(scopes))
            or frozenset(scopes) != frozenset(CLAUDE_SUBSCRIPTION_SCOPES)
            or _CLAUDE_ONE_TIME_VALUE.fullmatch(fields.get("state", "")) is None
            or _CLAUDE_ONE_TIME_VALUE.fullmatch(fields.get("code_challenge", "")) is None
            or fields.get("state") == fields.get("code_challenge")
        ):
            raise ValueError
        owned_values = (
            bytearray(fields["state"], "ascii"),
            bytearray(fields["code_challenge"], "ascii"),
        )
        owner = None
        try:
            owner = DestroyableCredentialSecretOwner(owned_values)
            return ParsedClaudeAuthorizationUrl._validated(
                authorization_url=value,
                state=fields["state"],
                transient_secret_owner=owner,
            )
        except BaseException:
            if owner is not None:
                owner.destroy()
            else:
                for item in owned_values:
                    item[:] = b"\x00" * len(item)
            raise
    except (TypeError, UnicodeError, ValueError):
        raise ClaudeAuthorizationUrlRejected("Claude authorization URL was rejected") from None


def validate_claude_authorization_url(value: str) -> None:
    """Validate without retaining the parser-owned transient values."""

    parsed = parse_claude_authorization_url(value)
    parsed.destroy()


class OfficialOAuthBootstrapOperation(str, Enum):
    """The two credential reads admitted by the production adapter."""

    INITIAL_BOOTSTRAP = "initial_bootstrap"
    OAUTH_ROTATION = "oauth_rotation"


@dataclass(frozen=True)
class OfficialOAuthMaterializationContract:
    """One hash-addressed provider CLI and credential schema contract."""

    provider: AgentProvider
    profile_contract_id: str
    requested_scopes: tuple[str, ...]
    bootstrap_method: CredentialBootstrapMethod
    codex_native_executable: PurePosixPath | None = None
    codex_app_server_user_agent: str | None = None

    def __post_init__(self) -> None:
        if type(self.provider) is not AgentProvider:
            raise ValueError("provider must be an AgentProvider")
        validate_stable_identifier("profile_contract_id", self.profile_contract_id)
        _require_scopes(self.requested_scopes)
        if self.bootstrap_method is not CredentialBootstrapMethod.OFFICIAL_BROWSER_CODE_ASSISTED:
            raise ValueError("official OAuth requires browser/code-assisted bootstrap")
        if self.provider is AgentProvider.CLAUDE_CODE:
            if (
                self.codex_native_executable is not None
                or self.codex_app_server_user_agent is not None
            ):
                raise ValueError("Claude OAuth cannot declare Codex app-server values")
            if self.requested_scopes != CLAUDE_SUBSCRIPTION_SCOPES:
                raise ValueError("Claude OAuth requires the pinned subscription scope contract")
            return
        executable = self.codex_native_executable
        if (
            type(executable) is not PurePosixPath
            or not executable.is_absolute()
            or executable.name != "codex"
            or ".." in executable.parts
            or any(any(character.isspace() for character in part) for part in executable.parts)
        ):
            raise ValueError("Codex OAuth requires one absolute pinned native executable")
        if (
            type(self.codex_app_server_user_agent) is not str
            or _SAFE_USER_AGENT.fullmatch(self.codex_app_server_user_agent) is None
        ):
            raise ValueError("Codex OAuth requires one exact app-server user agent")

    @property
    def official_cli_arguments(self) -> tuple[str, ...]:
        if self.provider is AgentProvider.CLAUDE_CODE:
            return ("claude", "auth", "login", "--claudeai")
        assert self.codex_native_executable is not None
        return (str(self.codex_native_executable), "app-server", "--stdio")

    @property
    def container_credential_root(self) -> PurePosixPath:
        return (
            PurePosixPath("/credential-store/.claude")
            if (self.provider is AgentProvider.CLAUDE_CODE)
            else PurePosixPath("/credential-store/.codex")
        )

    @property
    def credential_file_path(self) -> PurePosixPath:
        filename = (
            ".credentials.json" if self.provider is AgentProvider.CLAUDE_CODE else "auth.json"
        )
        return self.container_credential_root / filename

    @property
    def codex_device_verification_url(self) -> str | None:
        return CODEX_DEVICE_VERIFICATION_URL if self.provider is AgentProvider.CODEX else None

    @property
    def credential_document_contract(self) -> tuple[tuple[str, tuple[str, ...]], ...]:
        return (
            CLAUDE_CREDENTIAL_DOCUMENT_CONTRACT
            if self.provider is AgentProvider.CLAUDE_CODE
            else CODEX_CREDENTIAL_DOCUMENT_CONTRACT
        )

    @property
    def profile_content_sha256(self) -> str:
        payload = {
            "agent_gid": AGENT_GID,
            "agent_uid": AGENT_UID,
            "bootstrap_method": self.bootstrap_method.value,
            "claude_authorization_url_prefix": CLAUDE_AUTHORIZATION_URL_PREFIX,
            "codex_app_server_user_agent": self.codex_app_server_user_agent,
            "codex_device_verification_url": self.codex_device_verification_url,
            "container_environment": _container_environment(self.provider),
            "container_credential_root": str(self.container_credential_root),
            "credential_directory_mode": "0700",
            "credential_document_contract": self.credential_document_contract,
            "credential_file_path": str(self.credential_file_path),
            "credential_file_link_count": 1,
            "credential_file_mode": "0600",
            "maximum_claude_handoff_bytes": MAXIMUM_CLAUDE_HANDOFF_BYTES,
            "maximum_oauth_io_bytes": MAXIMUM_OAUTH_IO_BYTES,
            "oauth_gateway_url": OAUTH_GATEWAY_URL,
            "official_cli_arguments": self.official_cli_arguments,
            "profile_contract_id": self.profile_contract_id,
            "provider": self.provider.value,
            "requested_scopes": self.requested_scopes,
            "schema_version": OFFICIAL_OAUTH_CONTRACT_SCHEMA_VERSION,
        }
        if self.provider is AgentProvider.CLAUDE_CODE:
            payload["claude_authorization_query_contract"] = {
                "client_id": CLAUDE_SUBSCRIPTION_CLIENT_ID,
                "code": "true",
                "code_challenge_method": "S256",
                "redirect_uri": CLAUDE_SUBSCRIPTION_REDIRECT_URI,
                "response_type": "code",
                "scope": CLAUDE_SUBSCRIPTION_SCOPES,
            }
            payload["pre_relay_transient_secret_contract"] = {
                "fields": (
                    "authorization.state",
                    "authorization.code_challenge",
                    "handoff.code",
                    "handoff.state",
                ),
                "handoff_shape": "authorization-code#state",
                "registration_timing": "before_browser_or_provider_relay",
            }
        else:
            payload["pre_relay_transient_secret_contract"] = {
                "fields": ("device_prompt.loginId", "device_prompt.userCode"),
                "registration_timing": "before_user_presentation",
            }
        return hashlib.sha256(
            json.dumps(
                payload,
                allow_nan=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()


@dataclass(frozen=True)
class DockerOfficialOAuthRequest:
    """Exact secret-free request given to the Docker transport."""

    provider: AgentProvider
    target: ContainerCredentialStoreTarget = field(repr=False)
    operation: OfficialOAuthBootstrapOperation
    profile_contract_id: str
    profile_content_sha256: str
    requested_scopes: tuple[str, ...]
    bootstrap_method: CredentialBootstrapMethod
    official_cli_arguments: tuple[str, ...]
    container_environment: tuple[tuple[str, str], ...]
    credential_file_path: PurePosixPath
    expected_codex_app_server_user_agent: str | None
    absolute_work_deadline_monotonic: float
    agent_uid: int = AGENT_UID
    agent_gid: int = AGENT_GID
    interactive: bool = True
    host_credential_source_read: bool = False

    def __post_init__(self) -> None:
        if type(self.provider) is not AgentProvider:
            raise ValueError("provider must be an AgentProvider")
        if type(self.target) is not ContainerCredentialStoreTarget:
            raise ValueError("target must be a ContainerCredentialStoreTarget")
        if self.target.gateway_identity.provider is not self.provider:
            raise ValueError("target provider must match request provider")
        if type(self.operation) is not OfficialOAuthBootstrapOperation:
            raise ValueError("operation must be an OfficialOAuthBootstrapOperation")
        validate_stable_identifier("profile_contract_id", self.profile_contract_id)
        if re.fullmatch(r"[0-9a-f]{64}", self.profile_content_sha256) is None:
            raise ValueError("profile_content_sha256 must be a lowercase SHA-256")
        _require_scopes(self.requested_scopes)
        if self.bootstrap_method is not CredentialBootstrapMethod.OFFICIAL_BROWSER_CODE_ASSISTED:
            raise ValueError("Docker OAuth request requires browser/code-assisted bootstrap")
        if (
            type(self.official_cli_arguments) is not tuple
            or not self.official_cli_arguments
            or any(
                type(value) is not str or not value or "\x00" in value
                for value in self.official_cli_arguments
            )
        ):
            raise ValueError("official_cli_arguments must be exact non-empty argv")
        if self.container_environment != tuple(sorted(self.container_environment)):
            raise ValueError("container_environment must use canonical order")
        if any(
            type(name) is not str
            or type(value) is not str
            or not name
            or "\x00" in name
            or "\x00" in value
            for name, value in self.container_environment
        ):
            raise ValueError("container_environment contains an invalid value")
        if type(self.credential_file_path) is not PurePosixPath:
            raise ValueError("credential_file_path must be a PurePosixPath")
        expected_root = (
            PurePosixPath("/credential-store/.claude")
            if self.provider is AgentProvider.CLAUDE_CODE
            else PurePosixPath("/credential-store/.codex")
        )
        expected_file = expected_root / (
            ".credentials.json" if self.provider is AgentProvider.CLAUDE_CODE else "auth.json"
        )
        if (
            self.container_environment != _container_environment(self.provider)
            or self.credential_file_path != expected_file
        ):
            raise ValueError("Docker OAuth request differs from the provider store contract")
        if self.provider is AgentProvider.CLAUDE_CODE:
            if (
                self.official_cli_arguments != ("claude", "auth", "login", "--claudeai")
                or self.expected_codex_app_server_user_agent is not None
            ):
                raise ValueError("Docker OAuth request differs from the Claude CLI contract")
        elif (
            len(self.official_cli_arguments) != 3
            or not self.official_cli_arguments[0].startswith("/")
            or PurePosixPath(self.official_cli_arguments[0]).name != "codex"
            or self.official_cli_arguments[1:] != ("app-server", "--stdio")
            or type(self.expected_codex_app_server_user_agent) is not str
            or _SAFE_USER_AGENT.fullmatch(self.expected_codex_app_server_user_agent) is None
        ):
            raise ValueError("Docker OAuth request differs from the Codex CLI contract")
        if (
            isinstance(self.absolute_work_deadline_monotonic, bool)
            or not isinstance(self.absolute_work_deadline_monotonic, (int, float))
            or not math.isfinite(self.absolute_work_deadline_monotonic)
            or self.absolute_work_deadline_monotonic <= 0
        ):
            raise ValueError("absolute work deadline must be positive and finite")
        if self.agent_uid != AGENT_UID or self.agent_gid != AGENT_GID:
            raise ValueError("official provider CLI must run as the admitted Agent identity")
        expected_interactive = self.operation is OfficialOAuthBootstrapOperation.INITIAL_BOOTSTRAP
        if self.interactive is not expected_interactive:
            raise ValueError("only initial OAuth bootstrap may be interactive")
        if self.host_credential_source_read is not False:
            raise ValueError("host credential source reads are forbidden")

    @classmethod
    def for_contract(
        cls,
        *,
        contract: OfficialOAuthMaterializationContract,
        target: ContainerCredentialStoreTarget,
        operation: OfficialOAuthBootstrapOperation,
        absolute_work_deadline_monotonic: float,
    ) -> DockerOfficialOAuthRequest:
        if type(contract) is not OfficialOAuthMaterializationContract:
            raise TypeError("contract must be an OfficialOAuthMaterializationContract")
        if target.gateway_identity.provider is not contract.provider:
            raise ValueError("target differs from the official OAuth contract")
        return cls(
            provider=contract.provider,
            target=target,
            operation=operation,
            profile_contract_id=contract.profile_contract_id,
            profile_content_sha256=contract.profile_content_sha256,
            requested_scopes=contract.requested_scopes,
            bootstrap_method=contract.bootstrap_method,
            official_cli_arguments=contract.official_cli_arguments,
            container_environment=_container_environment(contract.provider),
            credential_file_path=contract.credential_file_path,
            expected_codex_app_server_user_agent=(contract.codex_app_server_user_agent),
            absolute_work_deadline_monotonic=absolute_work_deadline_monotonic,
            interactive=(operation is OfficialOAuthBootstrapOperation.INITIAL_BOOTSTRAP),
        )


@dataclass(frozen=True, init=False)
class BoundedCredentialSecretRead:
    """Transient mutable secret owner plus sanitized transport assertions."""

    owner: DestroyableCredentialSecretOwner = field(repr=False)
    credential_file_validated: bool
    transport_processes_reaped: bool
    provider_output_buffers_cleared: bool
    raw_process_output_persisted: bool

    def __post_init__(self) -> None:
        if type(self.owner) is not DestroyableCredentialSecretOwner:
            raise ValueError("owner must be a DestroyableCredentialSecretOwner")
        for name in (
            "credential_file_validated",
            "transport_processes_reaped",
            "provider_output_buffers_cleared",
        ):
            if getattr(self, name) is not True:
                raise ValueError(f"{name} must be proven")
        if self.raw_process_output_persisted is not False:
            raise ValueError("raw process output cannot be persisted")

    @classmethod
    def from_mutable_values(
        cls,
        values: tuple[bytearray, ...],
        *,
        credential_file_validated: bool,
        transport_processes_reaped: bool,
        provider_output_buffers_cleared: bool,
        raw_process_output_persisted: bool,
    ) -> BoundedCredentialSecretRead:
        owner = DestroyableCredentialSecretOwner(values)
        try:
            result = object.__new__(cls)
            object.__setattr__(result, "owner", owner)
            object.__setattr__(
                result,
                "credential_file_validated",
                credential_file_validated,
            )
            object.__setattr__(
                result,
                "transport_processes_reaped",
                transport_processes_reaped,
            )
            object.__setattr__(
                result,
                "provider_output_buffers_cleared",
                provider_output_buffers_cleared,
            )
            object.__setattr__(
                result,
                "raw_process_output_persisted",
                raw_process_output_persisted,
            )
            result.__post_init__()
            return result
        except BaseException:
            owner.destroy()
            raise


@dataclass(frozen=True)
class CredentialRotationObservationPoint:
    """Caller-owned ordering facts required by the rotation scan."""

    agent_processes_stopped: bool
    agent_phase_seal_started: bool

    def __post_init__(self) -> None:
        if type(self.agent_processes_stopped) is not bool:
            raise ValueError("agent_processes_stopped must be a boolean")
        if type(self.agent_phase_seal_started) is not bool:
            raise ValueError("agent_phase_seal_started must be a boolean")


@dataclass(frozen=True)
class CredentialRotationRegistrationRecord:
    """Safe receipt for a credential generation observed in the close window."""

    coding_task_id: str
    gateway_identity_id: str
    secret_registration: CredentialSecretRegistrationEvidence
    after_agent_process_stop: bool
    before_agent_phase_seal: bool
    raw_process_output_persisted: bool
    bounded_secret_buffers_cleared: bool

    def __post_init__(self) -> None:
        validate_stable_identifier("coding_task_id", self.coding_task_id)
        validate_stable_identifier("gateway_identity_id", self.gateway_identity_id)
        if (
            type(self.secret_registration) is not CredentialSecretRegistrationEvidence
            or self.secret_registration.generation is not CredentialSecretGeneration.OAUTH_ROTATION
        ):
            raise ValueError("rotation record requires an OAuth rotation receipt")
        if self.after_agent_process_stop is not True:
            raise ValueError("rotation registration must follow Agent process stop")
        if self.before_agent_phase_seal is not True:
            raise ValueError("rotation registration must precede Agent phase seal")
        if self.raw_process_output_persisted is not False:
            raise ValueError("raw process output cannot be persisted")
        if self.bounded_secret_buffers_cleared is not True:
            raise ValueError("bounded secret buffers must be cleared")


class OfficialOAuthUserInteraction(Protocol):
    """Explicit user-present callback seam; no ambient TTY is consulted."""

    def open_official_url(self, authorization_url: str) -> bool: ...

    def read_claude_one_time_handoff(
        self,
        maximum_bytes: int,
        *,
        timeout_seconds: float,
    ) -> bytearray: ...

    def present_codex_device_code(
        self,
        *,
        verification_url: str,
        user_code: str,
        timeout_seconds: float,
    ) -> bool: ...


class DockerOfficialOAuthTransport(Protocol):
    """Provider process and credential-file system seam used by Docker adapters."""

    def bootstrap(
        self,
        *,
        request: DockerOfficialOAuthRequest,
        interaction: OfficialOAuthUserInteraction,
        transient_secret_registrar: PreRelayTransientSecretRegistrar,
    ) -> BoundedCredentialSecretRead: ...

    def read_current_credentials(
        self,
        *,
        request: DockerOfficialOAuthRequest,
    ) -> BoundedCredentialSecretRead: ...


class OfficialOAuthCredentialMaterializer:
    """Resolve readiness and invoke only a hash-pinned official OAuth command."""

    def __init__(
        self,
        contracts: tuple[OfficialOAuthMaterializationContract, ...],
    ) -> None:
        self._contracts = _contract_map(contracts)

    def require_ready(self, request: CredentialMaterializerReadinessRequest) -> None:
        if type(request) is not CredentialMaterializerReadinessRequest:
            raise TypeError("request must be a CredentialMaterializerReadinessRequest")
        contract = self._contracts.get(request.provider)
        if contract is None or request != CredentialMaterializerReadinessRequest(
            provider=contract.provider,
            profile_contract_id=contract.profile_contract_id,
            profile_content_sha256=contract.profile_content_sha256,
            requested_scopes=contract.requested_scopes,
            bootstrap_method=contract.bootstrap_method,
        ):
            raise CredentialMaterializerUnavailable(
                "exact official OAuth materialization contract is unavailable"
            )

    def materialize(
        self,
        *,
        plan: CredentialMaterializationPlan,
        bootstrap: PrivilegedCredentialStoreBootstrap,
    ) -> CredentialMaterializationResult:
        contract = _contract_for_plan(self._contracts, plan)
        if bootstrap.target != plan.target:
            raise CredentialMaterializerUnavailable(
                "credential bootstrap target differs from the materialization plan"
            )
        evidence = bootstrap.execute(arguments=contract.official_cli_arguments)
        return CredentialMaterializationResult.registered(
            plan=plan,
            bootstrap_evidence=evidence,
        )


def require_contract_for_plan(
    contracts: tuple[OfficialOAuthMaterializationContract, ...],
    plan: CredentialMaterializationPlan,
) -> OfficialOAuthMaterializationContract:
    """Validate a plan against one exact admitted contract."""

    return _contract_for_plan(_contract_map(contracts), plan)


def require_contract_for_target(
    contracts: tuple[OfficialOAuthMaterializationContract, ...],
    target: ContainerCredentialStoreTarget,
) -> OfficialOAuthMaterializationContract:
    """Resolve the sole provider contract admitted for a bootstrap target."""

    if type(target) is not ContainerCredentialStoreTarget:
        raise TypeError("target must be a ContainerCredentialStoreTarget")
    contract = _contract_map(contracts).get(target.gateway_identity.provider)
    if contract is None:
        raise CredentialMaterializerUnavailable(
            "exact official OAuth materialization contract is unavailable"
        )
    return contract


def _contract_for_plan(
    contracts: dict[AgentProvider, OfficialOAuthMaterializationContract],
    plan: CredentialMaterializationPlan,
) -> OfficialOAuthMaterializationContract:
    if type(plan) is not CredentialMaterializationPlan:
        raise TypeError("plan must be a CredentialMaterializationPlan")
    contract = contracts.get(plan.provider)
    if (
        contract is None
        or plan.profile_contract_id != contract.profile_contract_id
        or plan.profile_content_sha256 != contract.profile_content_sha256
        or plan.requested_scopes != contract.requested_scopes
        or plan.bootstrap_method is not contract.bootstrap_method
        or plan.container_credential_root != contract.container_credential_root
    ):
        raise CredentialMaterializerUnavailable(
            "materialization plan differs from the exact official OAuth contract"
        )
    return contract


def _contract_map(
    contracts: tuple[OfficialOAuthMaterializationContract, ...],
) -> dict[AgentProvider, OfficialOAuthMaterializationContract]:
    if (
        type(contracts) is not tuple
        or not contracts
        or any(type(value) is not OfficialOAuthMaterializationContract for value in contracts)
    ):
        raise ValueError("contracts must contain official OAuth contracts")
    result = {value.provider: value for value in contracts}
    if len(result) != len(contracts):
        raise ValueError("contracts cannot repeat a provider")
    return result


def _container_environment(provider: AgentProvider) -> tuple[tuple[str, str], ...]:
    if provider is AgentProvider.CLAUDE_CODE:
        values = {
            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
            "CLAUDE_CONFIG_DIR": "/credential-store/.claude",
            "CLAUDE_SECURESTORAGE_CONFIG_DIR": "/credential-store/.claude",
            "DISABLE_AUTOUPDATER": "1",
            "HTTPS_PROXY": OAUTH_GATEWAY_URL,
            "HTTP_PROXY": OAUTH_GATEWAY_URL,
        }
    else:
        values = {
            "CODEX_AUTHAPI_BASE_URL": "https://auth.openai.com",
            "CODEX_HOME": "/credential-store/.codex",
            "HTTPS_PROXY": OAUTH_GATEWAY_URL,
            "HTTP_PROXY": OAUTH_GATEWAY_URL,
        }
    return tuple(sorted(values.items()))


def _require_scopes(scopes: tuple[str, ...]) -> None:
    if (
        type(scopes) is not tuple
        or not scopes
        or any(type(value) is not str or _SCOPE.fullmatch(value) is None for value in scopes)
        or scopes != tuple(sorted(set(scopes)))
    ):
        raise ValueError("requested_scopes must use canonical unique order")
