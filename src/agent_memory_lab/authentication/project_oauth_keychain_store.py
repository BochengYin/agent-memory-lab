"""Project-owned reusable OAuth state with fail-closed exclusive leases."""

from __future__ import annotations

import hashlib
import json
import re
import secrets
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field
from enum import Enum
from typing import Protocol

from agent_memory_lab.authentication.models import AgentProvider
from agent_memory_lab.authentication.official_oauth import CLAUDE_SUBSCRIPTION_SCOPES

MAXIMUM_CLAUDE_REFRESH_TOKEN_BYTES = 16 * 1024
MAXIMUM_CLAUDE_GRANTED_SCOPE_COUNT = 64
MAXIMUM_CLAUDE_GRANTED_SCOPES_BYTES = 1024
MAXIMUM_CODEX_AUTH_JSON_BYTES = 64 * 1024
MAXIMUM_PROJECT_OAUTH_KEYCHAIN_ITEM_BYTES = 72 * 1024


class ProjectOAuthKeychainState(str, Enum):
    """Persistent lifecycle states for one provider credential."""

    READY = "READY"
    IN_USE = "IN_USE"
    UNCERTAIN = "UNCERTAIN"


@dataclass(frozen=True)
class ProjectOAuthKeychainLocation:
    """One exact Agent Memory Lab-owned generic-password identity."""

    provider: AgentProvider
    service: str
    account: str


CLAUDE_PROJECT_OAUTH_KEYCHAIN_LOCATION = ProjectOAuthKeychainLocation(
    provider=AgentProvider.CLAUDE_CODE,
    service="org.agent-memory-lab.oauth.claude-code.v1",
    account="agent-memory-lab/claude-code/refresh-token",
)
CODEX_PROJECT_OAUTH_KEYCHAIN_LOCATION = ProjectOAuthKeychainLocation(
    provider=AgentProvider.CODEX,
    service="org.agent-memory-lab.oauth.codex.v1",
    account="agent-memory-lab/codex/auth-json",
)
_LOCATIONS = {
    AgentProvider.CLAUDE_CODE: CLAUDE_PROJECT_OAUTH_KEYCHAIN_LOCATION,
    AgentProvider.CODEX: CODEX_PROJECT_OAUTH_KEYCHAIN_LOCATION,
}
_CLAUDE_REFRESH_TOKEN = re.compile(rb"[\x21-\x7e]{16,16384}\Z")
_CLAUDE_GRANTED_SCOPE = re.compile(r"[A-Za-z0-9][A-Za-z0-9:._/-]{0,255}\Z")
_LEASE_TOKEN = re.compile(r"[0-9a-f]{64}\Z")
_MAGIC = b"AML-PROJECT-OAUTH-KEYCHAIN-V1\n"
_HEADER_TERMINATOR = b"\n\n"
_MAXIMUM_HEADER_BYTES = 2048
PROJECT_OAUTH_KEYCHAIN_STATE_CONTRACT_ID = "agent-memory-lab.project-oauth-keychain-state/v1"
_PROJECT_OAUTH_KEYCHAIN_STATE_CONTRACT_PAYLOAD = {
    "contract_id": PROJECT_OAUTH_KEYCHAIN_STATE_CONTRACT_ID,
    "envelope": {
        "claude_metadata_field": "granted_scopes",
        "magic": _MAGIC.decode("ascii").rstrip("\n"),
        "maximum_header_bytes": _MAXIMUM_HEADER_BYTES,
        "maximum_item_bytes": MAXIMUM_PROJECT_OAUTH_KEYCHAIN_ITEM_BYTES,
    },
    "fail_closed": {
        "abandon_or_rotation_failure": "UNCERTAIN",
        "ambiguous_enrollment_write_or_close": "UNCERTAIN",
        "exceptions": "fixed_secret_free_vocabulary",
        "stale_in_use_after_exclusive_lock_acquired": "UNCERTAIN_same_generation",
    },
    "lease": {
        "context_exit_without_release": "persist_UNCERTAIN_then_close",
        "exclusive_scope": "one_provider_for_whole_coding_task",
        "lock_file_mode": "0600",
        "lock_root_mode": "0700",
        "token": "32_random_bytes_lowercase_hex",
        "transaction_held_until_ready_or_uncertain_terminal_transition": True,
        "transaction_close": {
            "failure": "raises_before_unlock_and_transaction_remains_usable",
            "post_unlock_descriptor_close_error": "suppressed_after_unlock_proof",
            "success": "exclusive_lock_release_proven",
        },
    },
    "providers": {
        AgentProvider.CLAUDE_CODE.value: {
            "account": CLAUDE_PROJECT_OAUTH_KEYCHAIN_LOCATION.account,
            "authorization_requested_scopes": CLAUDE_SUBSCRIPTION_SCOPES,
            "maximum_refresh_token_bytes": MAXIMUM_CLAUDE_REFRESH_TOKEN_BYTES,
            "payload": "validated_refresh_token_and_provider_granted_scopes",
            "refresh_token_encoding": "printable_ascii_without_space",
            "service": CLAUDE_PROJECT_OAUTH_KEYCHAIN_LOCATION.service,
            "stored_granted_scopes": (
                "nonempty_bounded_ascii_provider_scope_names",
                "unique_sorted_tuple",
                "non_secret_metadata",
                f"maximum_count_{MAXIMUM_CLAUDE_GRANTED_SCOPE_COUNT}",
                f"maximum_joined_bytes_{MAXIMUM_CLAUDE_GRANTED_SCOPES_BYTES}",
            ),
        },
        AgentProvider.CODEX.value: {
            "account": CODEX_PROJECT_OAUTH_KEYCHAIN_LOCATION.account,
            "auth_json": {
                "auth_mode": "chatgpt",
                "duplicate_keys": "rejected",
                "maximum_bytes": MAXIMUM_CODEX_AUTH_JSON_BYTES,
                "openai_api_key": None,
                "top_level_exact": (
                    "OPENAI_API_KEY",
                    "auth_mode",
                    "last_refresh",
                    "tokens",
                ),
                "tokens_optional": ("account_id",),
                "tokens_required": (
                    "access_token",
                    "id_token",
                    "refresh_token",
                ),
                "token_values": "bounded_unique_ascii",
            },
            "payload": "validated_byte_exact_auth_json",
            "service": CODEX_PROJECT_OAUTH_KEYCHAIN_LOCATION.service,
        },
    },
    "readiness": {
        "accepted_state": "READY",
        "returns_secret": False,
        "state_or_generation_change_for_ready": False,
        "transaction_close_proven_before_ready_receipt": True,
    },
    "secret_owner": {
        "backend_pipe_buffers": "bounded_mutable",
        "materialization_payload": "mutable_bytearray_transferred_once",
        "raw_values_in_receipts_or_repr": False,
    },
    "states": tuple(state.value for state in ProjectOAuthKeychainState),
    "transitions": (
        "enroll:create_or_replace_credential_and_granted_scopes->READY:generation_1",
        "enroll_ambiguous_write_or_close:" "observe_then_create_or_replace->UNCERTAIN:generation_1",
        "acquire:READY->IN_USE:same_generation:exclusive_transaction_retained",
        (
            "commit_rotation:atomically_replace_credential_and_granted_scopes:"
            "IN_USE->IN_USE:generation_plus_1:same_lease"
        ),
        "commit_rotation:repeat_once_per_attempt",
        "release:requires_rotation_commit_and_materialization_destruction",
        "release:IN_USE->READY:same_generation:then_close_transaction",
        "abandon_or_uncertain_failure:IN_USE->UNCERTAIN:same_generation",
    ),
}
PROJECT_OAUTH_KEYCHAIN_STATE_CONTRACT_CANONICAL_JSON = json.dumps(
    _PROJECT_OAUTH_KEYCHAIN_STATE_CONTRACT_PAYLOAD,
    allow_nan=False,
    sort_keys=True,
    separators=(",", ":"),
).encode("utf-8")
PROJECT_OAUTH_KEYCHAIN_STATE_CONTRACT_SHA256 = hashlib.sha256(
    PROJECT_OAUTH_KEYCHAIN_STATE_CONTRACT_CANONICAL_JSON
).hexdigest()


class ProjectOAuthKeychainBackendFailed(RuntimeError):
    """A sanitized project Keychain adapter failure."""

    def __init__(self) -> None:
        super().__init__("project_oauth_keychain_backend_failed")


class ProjectOAuthKeychainLeaseBusy(RuntimeError):
    """Another live owner currently holds the provider lease."""

    def __init__(self) -> None:
        super().__init__("project_oauth_keychain_lease_busy")


class ProjectOAuthKeychainStoreFailed(RuntimeError):
    """A sanitized credential or persistent-state contract failure."""

    def __init__(self, reason: str) -> None:
        if reason not in {
            "credential_invalid",
            "credential_not_enrolled",
            "credential_state_uncertain",
            "lease_invalid",
            "persistent_state_invalid",
            "rotation_writeback_failed",
        }:
            raise ValueError("reason is not a project OAuth store failure")
        self.reason = reason
        super().__init__(reason)


class ProjectOAuthKeychainTransaction(Protocol):
    """Exclusive provider transaction retained for the whole credential lease."""

    def read(
        self,
        *,
        maximum_bytes: int,
        absolute_deadline_monotonic: float | None = None,
    ) -> bytearray | None: ...

    def create(self, value: bytearray) -> None: ...

    def replace(
        self,
        value: bytearray,
        *,
        absolute_deadline_monotonic: float | None = None,
    ) -> None: ...

    def close(self) -> None:
        """Prove unlock, or raise while the transaction remains open and usable."""
        ...


class ProjectOAuthKeychainBackend(Protocol):
    """Narrow seam implemented only by the project-owned Keychain adapter."""

    def open_exclusive(
        self,
        *,
        location: ProjectOAuthKeychainLocation,
    ) -> ProjectOAuthKeychainTransaction: ...


@dataclass(frozen=True)
class ClaudeProjectOAuthEnrollment:
    """A consumed Claude refresh token plus provider-granted non-secret scopes."""

    refresh_token: bytearray = field(repr=False)
    granted_scopes: tuple[str, ...]

    def __post_init__(self) -> None:
        if type(self.refresh_token) is not bytearray:
            raise ValueError("refresh_token must be one mutable buffer")
        try:
            granted_scopes = canonicalize_claude_granted_scopes(self.granted_scopes)
        except BaseException:
            _clear(self.refresh_token)
            raise
        object.__setattr__(self, "granted_scopes", granted_scopes)


@dataclass(frozen=True)
class CodexProjectOAuthEnrollment:
    """Consumed, byte-exact Codex ``auth.json`` material."""

    auth_json: bytearray = field(repr=False)

    def __post_init__(self) -> None:
        if type(self.auth_json) is not bytearray:
            raise ValueError("auth_json must be one mutable buffer")


@dataclass(frozen=True)
class ProjectOAuthEnrollmentReceipt:
    """Secret-free evidence that a provider item is reusable."""

    provider: AgentProvider
    location: ProjectOAuthKeychainLocation
    state: ProjectOAuthKeychainState
    generation: int


@dataclass(frozen=True)
class ProjectOAuthReadinessReceipt:
    """Secret-free proof that one project item decoded as READY."""

    provider: AgentProvider
    location: ProjectOAuthKeychainLocation
    state: ProjectOAuthKeychainState
    generation: int
    ready: bool


@dataclass(frozen=True)
class ProjectOAuthRotationCommitReceipt:
    """Secret-free receipt for one persisted in-lease OAuth generation."""

    provider: AgentProvider
    location: ProjectOAuthKeychainLocation
    state: ProjectOAuthKeychainState
    generation: int
    rotation_writeback_completed: bool


@dataclass(frozen=True)
class ProjectOAuthReleaseReceipt:
    """Terminal receipt available only after materialization destruction."""

    provider: AgentProvider
    location: ProjectOAuthKeychainLocation
    state: ProjectOAuthKeychainState
    generation: int
    rotation_writeback_completed: bool
    materialization_destruction_proven: bool


@dataclass
class _DecodedKeychainItem:
    provider: AgentProvider
    state: ProjectOAuthKeychainState
    generation: int
    lease_token: str | None = field(repr=False)
    granted_scopes: tuple[str, ...]
    credential: bytearray = field(repr=False)


class ProjectOAuthKeychainStore:
    """Enroll provider credentials and lend them under one exclusive lease."""

    def __init__(
        self,
        *,
        backend: ProjectOAuthKeychainBackend,
        lease_token_factory: Callable[[], str] | None = None,
    ) -> None:
        if not callable(getattr(backend, "open_exclusive", None)):
            raise TypeError("backend must implement the project OAuth Keychain seam")
        selected_factory = secrets.token_hex if lease_token_factory is None else lease_token_factory
        if not callable(selected_factory):
            raise TypeError("lease_token_factory must be callable")
        self._backend = backend
        self._lease_token_factory = (
            (lambda: selected_factory(32)) if lease_token_factory is None else selected_factory
        )

    def require_ready(self, provider: AgentProvider) -> ProjectOAuthReadinessReceipt:
        if type(provider) is not AgentProvider:
            raise TypeError("provider must be an AgentProvider")
        location = _LOCATIONS[provider]
        transaction = None
        raw = None
        item = None
        encoded = None
        try:
            transaction = self._backend.open_exclusive(location=location)
            raw = transaction.read(maximum_bytes=MAXIMUM_PROJECT_OAUTH_KEYCHAIN_ITEM_BYTES)
            if raw is None:
                raise ProjectOAuthKeychainStoreFailed("credential_not_enrolled")
            item = _decode_item(raw, expected_provider=provider)
            if item.state is ProjectOAuthKeychainState.IN_USE:
                encoded = _encode_item(
                    provider=provider,
                    state=ProjectOAuthKeychainState.UNCERTAIN,
                    generation=item.generation,
                    lease_token=None,
                    granted_scopes=item.granted_scopes,
                    credential=item.credential,
                )
                transaction.replace(encoded)
                raise ProjectOAuthKeychainStoreFailed("credential_state_uncertain")
            if item.state is ProjectOAuthKeychainState.UNCERTAIN:
                raise ProjectOAuthKeychainStoreFailed("credential_state_uncertain")
            receipt = ProjectOAuthReadinessReceipt(
                provider=provider,
                location=location,
                state=ProjectOAuthKeychainState.READY,
                generation=item.generation,
                ready=True,
            )
            transaction.close()
            transaction = None
            return receipt
        except (ProjectOAuthKeychainLeaseBusy, ProjectOAuthKeychainStoreFailed):
            raise
        except BaseException:
            raise ProjectOAuthKeychainBackendFailed() from None
        finally:
            if raw is not None:
                _clear(raw)
            if item is not None:
                _clear(item.credential)
            if encoded is not None:
                _clear(encoded)
            if transaction is not None:
                _close_without_exposure(transaction)

    def enroll_claude(
        self,
        enrollment: ClaudeProjectOAuthEnrollment,
    ) -> ProjectOAuthEnrollmentReceipt:
        if type(enrollment) is not ClaudeProjectOAuthEnrollment:
            raise TypeError("enrollment must be a ClaudeProjectOAuthEnrollment")
        return self._enroll(
            provider=AgentProvider.CLAUDE_CODE,
            granted_scopes=enrollment.granted_scopes,
            credential=enrollment.refresh_token,
        )

    def enroll_codex(
        self,
        enrollment: CodexProjectOAuthEnrollment,
    ) -> ProjectOAuthEnrollmentReceipt:
        if type(enrollment) is not CodexProjectOAuthEnrollment:
            raise TypeError("enrollment must be a CodexProjectOAuthEnrollment")
        return self._enroll(
            provider=AgentProvider.CODEX,
            granted_scopes=(),
            credential=enrollment.auth_json,
        )

    def _enroll(
        self,
        *,
        provider: AgentProvider,
        granted_scopes: tuple[str, ...],
        credential: bytearray,
    ) -> ProjectOAuthEnrollmentReceipt:
        location = _LOCATIONS[provider]
        transaction = None
        encoded = None
        existing = None
        try:
            _validate_credential(provider, credential)
            encoded = _encode_item(
                provider=provider,
                state=ProjectOAuthKeychainState.READY,
                generation=1,
                lease_token=None,
                granted_scopes=granted_scopes,
                credential=credential,
            )
            transaction = self._backend.open_exclusive(location=location)
            existing = transaction.read(maximum_bytes=MAXIMUM_PROJECT_OAUTH_KEYCHAIN_ITEM_BYTES)
            try:
                if existing is None:
                    transaction.create(encoded)
                else:
                    transaction.replace(encoded)
            except BaseException:
                if not _repair_ambiguous_enrollment_write(
                    transaction=transaction,
                    provider=provider,
                    granted_scopes=granted_scopes,
                    credential=credential,
                ):
                    raise
                raise ProjectOAuthKeychainStoreFailed("credential_state_uncertain") from None
            try:
                transaction.close()
            except BaseException:
                if not _repair_ambiguous_enrollment_write(
                    transaction=transaction,
                    provider=provider,
                    granted_scopes=granted_scopes,
                    credential=credential,
                ):
                    raise
                raise ProjectOAuthKeychainStoreFailed("credential_state_uncertain") from None
            transaction = None
            return ProjectOAuthEnrollmentReceipt(
                provider=provider,
                location=location,
                state=ProjectOAuthKeychainState.READY,
                generation=1,
            )
        except (ProjectOAuthKeychainLeaseBusy, ProjectOAuthKeychainStoreFailed):
            raise
        except BaseException:
            raise ProjectOAuthKeychainBackendFailed() from None
        finally:
            _clear(credential)
            if existing is not None:
                _clear(existing)
            if encoded is not None:
                _clear(encoded)
            if transaction is not None:
                _close_without_exposure(transaction)

    def acquire(self, provider: AgentProvider) -> ProjectOAuthKeychainLease:
        if type(provider) is not AgentProvider:
            raise TypeError("provider must be an AgentProvider")
        location = _LOCATIONS[provider]
        transaction = None
        retained_credential = None
        encoded = None
        raw = None
        item = None
        try:
            transaction = self._backend.open_exclusive(location=location)
            raw = transaction.read(maximum_bytes=MAXIMUM_PROJECT_OAUTH_KEYCHAIN_ITEM_BYTES)
            if raw is None:
                raise ProjectOAuthKeychainStoreFailed("credential_not_enrolled")
            item = _decode_item(raw, expected_provider=provider)
            _clear(raw)
            raw = None
            if item.state is ProjectOAuthKeychainState.UNCERTAIN:
                raise ProjectOAuthKeychainStoreFailed("credential_state_uncertain")
            if item.state is ProjectOAuthKeychainState.IN_USE:
                encoded = _encode_item(
                    provider=provider,
                    state=ProjectOAuthKeychainState.UNCERTAIN,
                    generation=item.generation,
                    lease_token=None,
                    granted_scopes=item.granted_scopes,
                    credential=item.credential,
                )
                transaction.replace(encoded)
                raise ProjectOAuthKeychainStoreFailed("credential_state_uncertain")
            lease_token = self._lease_token_factory()
            if type(lease_token) is not str or _LEASE_TOKEN.fullmatch(lease_token) is None:
                raise ProjectOAuthKeychainStoreFailed("lease_invalid")
            encoded = _encode_item(
                provider=provider,
                state=ProjectOAuthKeychainState.IN_USE,
                generation=item.generation,
                lease_token=lease_token,
                granted_scopes=item.granted_scopes,
                credential=item.credential,
            )
            transaction.replace(encoded)
            retained_credential = item.credential
            item.credential = bytearray()
            lease = ProjectOAuthKeychainLease._acquired(
                transaction=transaction,
                provider=provider,
                location=location,
                state=ProjectOAuthKeychainState.IN_USE,
                generation=item.generation,
                lease_token=lease_token,
                granted_scopes=item.granted_scopes,
                materialization_payload=retained_credential,
            )
            retained_credential = None
            transaction = None
            return lease
        except ProjectOAuthKeychainStoreFailed:
            raise
        except ProjectOAuthKeychainLeaseBusy:
            raise
        except BaseException:
            raise ProjectOAuthKeychainBackendFailed() from None
        finally:
            if raw is not None:
                _clear(raw)
            if encoded is not None:
                _clear(encoded)
            if retained_credential is not None:
                _clear(retained_credential)
            if item is not None:
                _clear(item.credential)
            if transaction is not None:
                _close_without_exposure(transaction)


def _repair_ambiguous_enrollment_write(
    *,
    transaction: ProjectOAuthKeychainTransaction,
    provider: AgentProvider,
    granted_scopes: tuple[str, ...],
    credential: bytearray,
) -> bool:
    observed = None
    uncertain = None
    try:
        observed = transaction.read(maximum_bytes=MAXIMUM_PROJECT_OAUTH_KEYCHAIN_ITEM_BYTES)
        uncertain = _encode_item(
            provider=provider,
            state=ProjectOAuthKeychainState.UNCERTAIN,
            generation=1,
            lease_token=None,
            granted_scopes=granted_scopes,
            credential=credential,
        )
        if observed is None:
            transaction.create(uncertain)
        else:
            transaction.replace(uncertain)
        return True
    except BaseException:
        return False
    finally:
        if observed is not None:
            _clear(observed)
        if uncertain is not None:
            _clear(uncertain)


class ProjectOAuthKeychainLease:
    """One provider credential lease whose successful close requires rotation."""

    def __init__(self) -> None:
        raise TypeError("ProjectOAuthKeychainLease requires store authority")

    @classmethod
    def _acquired(
        cls,
        *,
        transaction: ProjectOAuthKeychainTransaction,
        provider: AgentProvider,
        location: ProjectOAuthKeychainLocation,
        state: ProjectOAuthKeychainState,
        generation: int,
        lease_token: str,
        granted_scopes: tuple[str, ...],
        materialization_payload: bytearray,
    ) -> ProjectOAuthKeychainLease:
        value = object.__new__(cls)
        value._transaction = transaction
        value.provider = provider
        value.location = location
        value.state = state
        value.generation = generation
        value._lease_token = lease_token
        value.claude_granted_scopes = (
            granted_scopes if provider is AgentProvider.CLAUDE_CODE else ()
        )
        value._materialization_payload = materialization_payload
        value._rotation_committed = False
        value._closed = False
        return value

    def __enter__(self) -> ProjectOAuthKeychainLease:
        self._require_open()
        return self

    def __exit__(
        self,
        _exception_type: object,
        _exception: object,
        _traceback: object,
    ) -> bool:
        if not self._closed:
            self.abandon()
        return False

    def take_materialization_payload(self) -> bytearray:
        self._require_open()
        if not self._materialization_payload:
            raise ProjectOAuthKeychainStoreFailed("lease_invalid")
        value = self._materialization_payload
        self._materialization_payload = bytearray()
        return value

    def commit_rotation(
        self,
        rotated_credential: bytearray,
        *,
        claude_granted_scopes: tuple[str, ...] = (),
        absolute_deadline_monotonic: float | None = None,
    ) -> ProjectOAuthRotationCommitReceipt:
        self._require_open()
        encoded = None
        try:
            _validate_credential(self.provider, rotated_credential)
            granted_scopes = _require_provider_granted_scopes(
                self.provider,
                claude_granted_scopes,
            )
            encoded = _encode_item(
                provider=self.provider,
                state=ProjectOAuthKeychainState.IN_USE,
                generation=self.generation + 1,
                lease_token=self._lease_token,
                granted_scopes=granted_scopes,
                credential=rotated_credential,
            )
            self._transaction.replace(
                encoded,
                absolute_deadline_monotonic=absolute_deadline_monotonic,
            )
            self.generation += 1
            self.claude_granted_scopes = granted_scopes
            self._rotation_committed = True
            return ProjectOAuthRotationCommitReceipt(
                provider=self.provider,
                location=self.location,
                state=ProjectOAuthKeychainState.IN_USE,
                generation=self.generation,
                rotation_writeback_completed=True,
            )
        except BaseException:
            self._persist_uncertain(
                absolute_deadline_monotonic=absolute_deadline_monotonic,
            )
            _close_without_exposure(self._transaction)
            self._closed = True
            self.state = ProjectOAuthKeychainState.UNCERTAIN
            raise ProjectOAuthKeychainStoreFailed("rotation_writeback_failed") from None
        finally:
            _clear(rotated_credential)
            if encoded is not None:
                _clear(encoded)
            _clear(self._materialization_payload)

    def release_after_materialization_destroyed(
        self,
        *,
        destruction_proven: bool,
    ) -> ProjectOAuthReleaseReceipt:
        self._require_open()
        raw = None
        encoded = None
        item = None
        try:
            if destruction_proven is not True or self._rotation_committed is not True:
                raise ProjectOAuthKeychainStoreFailed("rotation_writeback_failed")
            raw = self._transaction.read(maximum_bytes=MAXIMUM_PROJECT_OAUTH_KEYCHAIN_ITEM_BYTES)
            if raw is None:
                raise ProjectOAuthKeychainStoreFailed("persistent_state_invalid")
            item = _decode_item(raw, expected_provider=self.provider)
            if (
                item.state is not ProjectOAuthKeychainState.IN_USE
                or item.generation != self.generation
                or item.lease_token != self._lease_token
            ):
                raise ProjectOAuthKeychainStoreFailed("persistent_state_invalid")
            encoded = _encode_item(
                provider=self.provider,
                state=ProjectOAuthKeychainState.READY,
                generation=item.generation,
                lease_token=None,
                granted_scopes=item.granted_scopes,
                credential=item.credential,
            )
            self._transaction.replace(encoded)
            self._transaction.close()
            self._closed = True
            self.state = ProjectOAuthKeychainState.READY
            return ProjectOAuthReleaseReceipt(
                provider=self.provider,
                location=self.location,
                state=self.state,
                generation=self.generation,
                rotation_writeback_completed=True,
                materialization_destruction_proven=True,
            )
        except BaseException:
            self._persist_uncertain()
            _close_without_exposure(self._transaction)
            self._closed = True
            self.state = ProjectOAuthKeychainState.UNCERTAIN
            raise ProjectOAuthKeychainStoreFailed("rotation_writeback_failed") from None
        finally:
            if raw is not None:
                _clear(raw)
            if encoded is not None:
                _clear(encoded)
            if item is not None:
                _clear(item.credential)
            _clear(self._materialization_payload)

    def abandon(
        self,
        *,
        absolute_deadline_monotonic: float | None = None,
    ) -> None:
        self._require_open()
        persisted = self._persist_uncertain(
            absolute_deadline_monotonic=absolute_deadline_monotonic,
        )
        _clear(self._materialization_payload)
        _close_without_exposure(self._transaction)
        self._closed = True
        self.state = ProjectOAuthKeychainState.UNCERTAIN
        if not persisted:
            raise ProjectOAuthKeychainStoreFailed("rotation_writeback_failed")

    def _persist_uncertain(
        self,
        *,
        absolute_deadline_monotonic: float | None = None,
    ) -> bool:
        raw = None
        encoded = None
        item = None
        try:
            raw = self._transaction.read(
                maximum_bytes=MAXIMUM_PROJECT_OAUTH_KEYCHAIN_ITEM_BYTES,
                absolute_deadline_monotonic=absolute_deadline_monotonic,
            )
            if raw is None:
                return False
            item = _decode_item(raw, expected_provider=self.provider)
            encoded = _encode_item(
                provider=self.provider,
                state=ProjectOAuthKeychainState.UNCERTAIN,
                generation=item.generation,
                lease_token=None,
                granted_scopes=item.granted_scopes,
                credential=item.credential,
            )
            self._transaction.replace(
                encoded,
                absolute_deadline_monotonic=absolute_deadline_monotonic,
            )
            return True
        except BaseException:
            return False
        finally:
            if raw is not None:
                _clear(raw)
            if encoded is not None:
                _clear(encoded)
            if item is not None:
                _clear(item.credential)

    def _require_open(self) -> None:
        if self._closed:
            raise ProjectOAuthKeychainStoreFailed("lease_invalid")


def _encode_item(
    *,
    provider: AgentProvider,
    state: ProjectOAuthKeychainState,
    generation: int,
    lease_token: str | None,
    granted_scopes: tuple[str, ...],
    credential: bytearray,
) -> bytearray:
    _validate_credential(provider, credential)
    if type(state) is not ProjectOAuthKeychainState:
        raise ProjectOAuthKeychainStoreFailed("persistent_state_invalid")
    if type(generation) is not int or not 1 <= generation <= 2**63 - 1:
        raise ProjectOAuthKeychainStoreFailed("persistent_state_invalid")
    if state is ProjectOAuthKeychainState.IN_USE:
        if type(lease_token) is not str or _LEASE_TOKEN.fullmatch(lease_token) is None:
            raise ProjectOAuthKeychainStoreFailed("persistent_state_invalid")
    elif lease_token is not None:
        raise ProjectOAuthKeychainStoreFailed("persistent_state_invalid")
    granted_scopes = _require_provider_granted_scopes(provider, granted_scopes)
    header = (
        _MAGIC
        + f"provider={provider.value}\n".encode("ascii")
        + f"state={state.value}\n".encode("ascii")
        + f"generation={generation}\n".encode("ascii")
        + f"lease={lease_token or '-'}\n".encode("ascii")
        + ("granted_scopes=" + (",".join(granted_scopes) if granted_scopes else "-") + "\n").encode(
            "ascii"
        )
        + f"credential_bytes={len(credential)}".encode("ascii")
        + _HEADER_TERMINATOR
    )
    if len(header) > _MAXIMUM_HEADER_BYTES:
        raise ProjectOAuthKeychainStoreFailed("persistent_state_invalid")
    result = bytearray(header)
    result.extend(credential)
    if len(result) > MAXIMUM_PROJECT_OAUTH_KEYCHAIN_ITEM_BYTES:
        _clear(result)
        raise ProjectOAuthKeychainStoreFailed("persistent_state_invalid")
    return result


def _decode_item(
    raw: bytearray,
    *,
    expected_provider: AgentProvider,
) -> _DecodedKeychainItem:
    try:
        if (
            type(raw) is not bytearray
            or not 1 <= len(raw) <= MAXIMUM_PROJECT_OAUTH_KEYCHAIN_ITEM_BYTES
            or not raw.startswith(_MAGIC)
        ):
            raise ValueError
        header_end = raw.find(_HEADER_TERMINATOR)
        if not len(_MAGIC) <= header_end <= _MAXIMUM_HEADER_BYTES:
            raise ValueError
        header = bytes(raw[:header_end]).decode("ascii")
        lines = header.splitlines()
        if len(lines) != 7 or lines[0] != _MAGIC[:-1].decode("ascii"):
            raise ValueError
        expected_names = (
            "provider",
            "state",
            "generation",
            "lease",
            "granted_scopes",
            "credential_bytes",
        )
        fields: dict[str, str] = {}
        for expected_name, line in zip(expected_names, lines[1:], strict=True):
            name, separator, value = line.partition("=")
            if name != expected_name or separator != "=" or not value:
                raise ValueError
            fields[name] = value
        provider = AgentProvider(fields["provider"])
        if provider is not expected_provider:
            raise ValueError
        state = ProjectOAuthKeychainState(fields["state"])
        generation_text = fields["generation"]
        if not generation_text.isascii() or not generation_text.isdecimal():
            raise ValueError
        generation = int(generation_text)
        if not 1 <= generation <= 2**63 - 1:
            raise ValueError
        lease_value = fields["lease"]
        if state is ProjectOAuthKeychainState.IN_USE:
            if _LEASE_TOKEN.fullmatch(lease_value) is None:
                raise ValueError
            lease_token = lease_value
        else:
            if lease_value != "-":
                raise ValueError
            lease_token = None
        granted_scopes_value = fields["granted_scopes"]
        granted_scopes = (
            () if granted_scopes_value == "-" else tuple(granted_scopes_value.split(","))
        )
        if _require_provider_granted_scopes(provider, granted_scopes) != granted_scopes:
            raise ValueError
        size_text = fields["credential_bytes"]
        if not size_text.isascii() or not size_text.isdecimal():
            raise ValueError
        credential_start = header_end + len(_HEADER_TERMINATOR)
        credential = bytearray(raw[credential_start:])
        if len(credential) != int(size_text):
            _clear(credential)
            raise ValueError
        try:
            _validate_credential(provider, credential)
        except BaseException:
            _clear(credential)
            raise
        return _DecodedKeychainItem(
            provider=provider,
            state=state,
            generation=generation,
            lease_token=lease_token,
            granted_scopes=granted_scopes,
            credential=credential,
        )
    except BaseException:
        raise ProjectOAuthKeychainStoreFailed("persistent_state_invalid") from None


def _validate_credential(provider: AgentProvider, value: bytearray) -> None:
    if provider is AgentProvider.CLAUDE_CODE:
        _validate_claude_refresh_token(value)
        return
    if provider is AgentProvider.CODEX:
        _validate_codex_auth_json(value)
        return
    raise ProjectOAuthKeychainStoreFailed("credential_invalid")


def canonicalize_claude_granted_scopes(
    granted_scopes: tuple[str, ...],
) -> tuple[str, ...]:
    """Validate and canonicalize provider-observed Claude scope metadata."""

    if (
        type(granted_scopes) is not tuple
        or not granted_scopes
        or any(
            type(scope) is not str or _CLAUDE_GRANTED_SCOPE.fullmatch(scope) is None
            for scope in granted_scopes
        )
        or len(set(granted_scopes)) != len(granted_scopes)
        or len(granted_scopes) > MAXIMUM_CLAUDE_GRANTED_SCOPE_COUNT
        or (
            sum(len(scope) for scope in granted_scopes) + len(granted_scopes) - 1
            > MAXIMUM_CLAUDE_GRANTED_SCOPES_BYTES
        )
    ):
        raise ValueError("granted_scopes must contain unique bounded ASCII provider scope names")
    return tuple(sorted(granted_scopes))


def _require_provider_granted_scopes(
    provider: AgentProvider,
    granted_scopes: tuple[str, ...],
) -> tuple[str, ...]:
    if provider is AgentProvider.CLAUDE_CODE:
        try:
            return canonicalize_claude_granted_scopes(granted_scopes)
        except ValueError:
            raise ProjectOAuthKeychainStoreFailed("persistent_state_invalid") from None
    if provider is AgentProvider.CODEX and granted_scopes == ():
        return ()
    raise ProjectOAuthKeychainStoreFailed("persistent_state_invalid")


def _validate_claude_refresh_token(value: bytearray) -> None:
    if type(value) is not bytearray or _CLAUDE_REFRESH_TOKEN.fullmatch(value) is None:
        raise ProjectOAuthKeychainStoreFailed("credential_invalid")


def _validate_codex_auth_json(value: bytearray) -> None:
    try:
        if type(value) is not bytearray or not 1 <= len(value) <= MAXIMUM_CODEX_AUTH_JSON_BYTES:
            raise ValueError
        decoded = value.decode("utf-8", errors="strict")
        document = json.loads(
            decoded,
            object_pairs_hook=_unique_json_object,
            parse_constant=lambda _value: (_ for _ in ()).throw(ValueError()),
        )
        required = {"auth_mode", "OPENAI_API_KEY", "tokens", "last_refresh"}
        if (
            type(document) is not dict
            or set(document) != required
            or document["OPENAI_API_KEY"] is not None
            or document["auth_mode"] != "chatgpt"
            or not _bounded_text(document["last_refresh"], minimum=1, maximum=256)
        ):
            raise ValueError
        tokens = document["tokens"]
        required_tokens = {"access_token", "refresh_token", "id_token"}
        allowed_tokens = required_tokens | {"account_id"}
        if (
            type(tokens) is not dict
            or not required_tokens.issubset(tokens)
            or not set(tokens).issubset(allowed_tokens)
        ):
            raise ValueError
        secret_values = []
        for name in ("access_token", "refresh_token", "id_token"):
            token = tokens[name]
            if not _bounded_ascii_text(
                token,
                minimum=16,
                maximum=MAXIMUM_CLAUDE_REFRESH_TOKEN_BYTES,
            ):
                raise ValueError
            secret_values.append(token)
        if "account_id" in tokens:
            if not _bounded_ascii_text(
                tokens["account_id"],
                minimum=1,
                maximum=1024,
            ):
                raise ValueError
            secret_values.append(tokens["account_id"])
        if len(set(secret_values)) != len(secret_values):
            raise ValueError
    except BaseException:
        raise ProjectOAuthKeychainStoreFailed("credential_invalid") from None


def _unique_json_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError
        result[key] = value
    return result


def _bounded_text(value: object, *, minimum: int, maximum: int) -> bool:
    return (
        type(value) is str
        and minimum <= len(value.encode("utf-8")) <= maximum
        and "\x00" not in value
    )


def _bounded_ascii_text(value: object, *, minimum: int, maximum: int) -> bool:
    if type(value) is not str:
        return False
    try:
        encoded = value.encode("ascii")
    except UnicodeEncodeError:
        return False
    return minimum <= len(encoded) <= maximum and b"\x00" not in encoded


def _close_without_exposure(transaction: ProjectOAuthKeychainTransaction) -> None:
    with suppress(BaseException):
        transaction.close()


def _clear(value: object) -> None:
    if type(value) is not bytearray:
        return
    for index in range(len(value)):
        value[index] = 0
    value.clear()
