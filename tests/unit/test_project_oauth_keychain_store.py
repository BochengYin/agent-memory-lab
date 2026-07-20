from __future__ import annotations

from dataclasses import dataclass

import pytest

from agent_memory_lab.authentication.models import AgentProvider
from agent_memory_lab.authentication.official_oauth import CLAUDE_SUBSCRIPTION_SCOPES
from agent_memory_lab.authentication.project_oauth_keychain_store import (
    CLAUDE_PROJECT_OAUTH_KEYCHAIN_LOCATION,
    ClaudeProjectOAuthEnrollment,
    CodexProjectOAuthEnrollment,
    ProjectOAuthKeychainBackend,
    ProjectOAuthKeychainBackendFailed,
    ProjectOAuthKeychainLeaseBusy,
    ProjectOAuthKeychainState,
    ProjectOAuthKeychainStore,
    ProjectOAuthKeychainStoreFailed,
    ProjectOAuthKeychainTransaction,
)


@dataclass
class _StoredItem:
    value: bytearray


class _FakeTransaction(ProjectOAuthKeychainTransaction):
    def __init__(
        self,
        *,
        backend: _FakeProjectOAuthKeychainBackend,
        location: object,
    ) -> None:
        self._backend = backend
        self._location = location
        self._closed = False

    def read(
        self,
        *,
        maximum_bytes: int,
        absolute_deadline_monotonic: float | None = None,
    ) -> bytearray | None:
        del absolute_deadline_monotonic
        assert not self._closed
        item = self._backend.items.get(self._location)
        if item is None:
            return None
        assert len(item.value) <= maximum_bytes
        return bytearray(item.value)

    def create(self, value: bytearray) -> None:
        assert not self._closed
        assert self._location not in self._backend.items
        self._backend.items[self._location] = _StoredItem(bytearray(value))
        self._backend.operations.append("create")
        if self._backend.create_failures_remaining:
            self._backend.create_failures_remaining -= 1
            raise ProjectOAuthKeychainBackendFailed()

    def replace(
        self,
        value: bytearray,
        *,
        absolute_deadline_monotonic: float | None = None,
    ) -> None:
        del absolute_deadline_monotonic
        assert not self._closed
        assert self._location in self._backend.items
        if self._backend.replace_failures_remaining:
            self._backend.replace_failures_remaining -= 1
            raise ProjectOAuthKeychainBackendFailed()
        self._backend.items[self._location] = _StoredItem(bytearray(value))
        self._backend.operations.append("replace")

    def close(self) -> None:
        assert not self._closed
        if self._backend.close_failures_remaining:
            self._backend.close_failures_remaining -= 1
            raise ProjectOAuthKeychainBackendFailed()
        self._closed = True
        self._backend.locked = False
        self._backend.operations.append("close")


class _FakeProjectOAuthKeychainBackend(ProjectOAuthKeychainBackend):
    def __init__(self) -> None:
        self.items: dict[object, _StoredItem] = {}
        self.operations: list[str] = []
        self.locked = False
        self.create_failures_remaining = 0
        self.replace_failures_remaining = 0
        self.close_failures_remaining = 0

    def open_exclusive(self, *, location: object) -> ProjectOAuthKeychainTransaction:
        if self.locked:
            raise ProjectOAuthKeychainLeaseBusy()
        self.locked = True
        self.operations.append("open")
        return _FakeTransaction(backend=self, location=location)

    def simulate_process_crash(self) -> None:
        assert self.locked
        self.locked = False
        self.operations.append("process_crash")


def test_claude_enrollment_is_reused_only_after_atomic_rotation_writeback() -> None:
    backend = _FakeProjectOAuthKeychainBackend()
    store = ProjectOAuthKeychainStore(
        backend=backend,
        lease_token_factory=lambda: "a" * 64,
    )
    refresh_token = bytearray(b"synthetic-claude-refresh-token-initial")

    enrolled = store.enroll_claude(
        ClaudeProjectOAuthEnrollment(
            refresh_token=refresh_token,
            granted_scopes=CLAUDE_SUBSCRIPTION_SCOPES,
        )
    )

    assert refresh_token == bytearray()
    assert enrolled.provider is AgentProvider.CLAUDE_CODE
    assert enrolled.location == CLAUDE_PROJECT_OAUTH_KEYCHAIN_LOCATION
    assert enrolled.state is ProjectOAuthKeychainState.READY
    assert enrolled.generation == 1

    lease = store.acquire(AgentProvider.CLAUDE_CODE)
    materialization_token = lease.take_materialization_payload()

    assert materialization_token == b"synthetic-claude-refresh-token-initial"
    assert lease.state is ProjectOAuthKeychainState.IN_USE
    assert backend.locked is True
    materialization_token.clear()

    first_rotated_token = bytearray(b"synthetic-claude-refresh-token-attempt-1")
    first_commit = lease.commit_rotation(
        first_rotated_token,
        claude_granted_scopes=CLAUDE_SUBSCRIPTION_SCOPES,
    )

    assert first_rotated_token == bytearray()
    assert first_commit.state is ProjectOAuthKeychainState.IN_USE
    assert first_commit.generation == 2
    assert first_commit.rotation_writeback_completed is True
    assert backend.locked is True
    assert backend.operations[-1] == "replace"

    final_rotated_token = bytearray(b"synthetic-claude-refresh-token-attempt-2")
    second_commit = lease.commit_rotation(
        final_rotated_token,
        claude_granted_scopes=CLAUDE_SUBSCRIPTION_SCOPES,
    )

    assert final_rotated_token == bytearray()
    assert second_commit.state is ProjectOAuthKeychainState.IN_USE
    assert second_commit.generation == 3
    assert backend.locked is True

    released = lease.release_after_materialization_destroyed(
        destruction_proven=True,
    )

    assert released.provider is AgentProvider.CLAUDE_CODE
    assert released.state is ProjectOAuthKeychainState.READY
    assert released.generation == 3
    assert released.rotation_writeback_completed is True
    assert released.materialization_destruction_proven is True
    assert backend.locked is False
    assert backend.operations[-2:] == ["replace", "close"]

    reused = store.acquire(AgentProvider.CLAUDE_CODE)
    reused_payload = reused.take_materialization_payload()
    assert reused_payload == b"synthetic-claude-refresh-token-attempt-2"
    reused_payload.clear()
    reused.abandon()


def test_claude_granted_scopes_are_canonicalized_and_rotated_with_the_token() -> None:
    backend = _FakeProjectOAuthKeychainBackend()
    store = ProjectOAuthKeychainStore(
        backend=backend,
        lease_token_factory=lambda: "a" * 64,
    )
    initial_granted_scopes = (
        "user:inference",
        "user:profile",
    )

    store.enroll_claude(
        ClaudeProjectOAuthEnrollment(
            refresh_token=bytearray(b"synthetic-claude-refresh-token-scopes-initial"),
            granted_scopes=tuple(reversed(initial_granted_scopes)),
        )
    )

    lease = store.acquire(AgentProvider.CLAUDE_CODE)
    assert lease.claude_granted_scopes == initial_granted_scopes
    materialization = lease.take_materialization_payload()
    materialization.clear()

    rotated_granted_scopes = (
        "user:file_upload",
        "user:inference",
    )
    rotated = bytearray(b"synthetic-claude-refresh-token-scopes-rotated")
    lease.commit_rotation(
        rotated,
        claude_granted_scopes=tuple(reversed(rotated_granted_scopes)),
    )
    lease.release_after_materialization_destroyed(destruction_proven=True)

    assert rotated == bytearray()
    reused = store.acquire(AgentProvider.CLAUDE_CODE)
    assert reused.claude_granted_scopes == rotated_granted_scopes
    payload = reused.take_materialization_payload()
    assert payload == b"synthetic-claude-refresh-token-scopes-rotated"
    payload.clear()
    reused.abandon()


def test_claude_rotation_without_granted_scopes_fails_closed_and_clears_token() -> None:
    backend = _FakeProjectOAuthKeychainBackend()
    store = ProjectOAuthKeychainStore(
        backend=backend,
        lease_token_factory=lambda: "a" * 64,
    )
    store.enroll_claude(
        ClaudeProjectOAuthEnrollment(
            refresh_token=bytearray(b"synthetic-claude-refresh-token-scopes-required"),
            granted_scopes=("user:inference",),
        )
    )
    lease = store.acquire(AgentProvider.CLAUDE_CODE)
    materialization = lease.take_materialization_payload()
    materialization.clear()
    rotated = bytearray(b"synthetic-claude-refresh-token-scopes-missing")

    with pytest.raises(
        ProjectOAuthKeychainStoreFailed,
        match=r"\Arotation_writeback_failed\Z",
    ):
        lease.commit_rotation(rotated)

    assert rotated == bytearray()
    assert backend.locked is False
    with pytest.raises(
        ProjectOAuthKeychainStoreFailed,
        match=r"\Acredential_state_uncertain\Z",
    ):
        store.require_ready(AgentProvider.CLAUDE_CODE)


def test_invalid_claude_enrollment_scopes_clear_the_consumed_token() -> None:
    refresh_token = bytearray(b"synthetic-claude-refresh-token-invalid-scopes")

    with pytest.raises(ValueError, match="granted_scopes"):
        ClaudeProjectOAuthEnrollment(
            refresh_token=refresh_token,
            granted_scopes=(),
        )

    assert refresh_token == bytearray()


def test_codex_auth_json_bytes_are_strictly_validated_and_preserved_exactly() -> None:
    backend = _FakeProjectOAuthKeychainBackend()
    store = ProjectOAuthKeychainStore(
        backend=backend,
        lease_token_factory=lambda: "b" * 64,
    )
    auth_json = bytearray(
        b"{\n"
        b'  "tokens": {'
        b'"refresh_token":"synthetic-refresh-token-0001",'
        b'"id_token":"synthetic-id-token-000000001",'
        b'"access_token":"synthetic-access-token-0001",'
        b'"account_id":"synthetic-account-01"},\n'
        b'  "last_refresh": "2026-07-18T00:00:00Z",\n'
        b'  "OPENAI_API_KEY": null,\n'
        b'  "auth_mode": "chatgpt"\n'
        b"}\n"
    )
    exact_initial = bytes(auth_json)

    enrolled = store.enroll_codex(CodexProjectOAuthEnrollment(auth_json=auth_json))

    assert auth_json == bytearray()
    assert enrolled.provider is AgentProvider.CODEX
    lease = store.acquire(AgentProvider.CODEX)
    materialization = lease.take_materialization_payload()
    assert materialization == exact_initial
    materialization.clear()
    assert lease.claude_granted_scopes == ()

    rotated_auth_json = bytearray(
        exact_initial.replace(
            b"synthetic-refresh-token-0001",
            b"synthetic-refresh-token-0002",
        )
    )
    exact_rotated = bytes(rotated_auth_json)
    lease.commit_rotation(rotated_auth_json)
    assert backend.locked is True
    lease.release_after_materialization_destroyed(destruction_proven=True)

    assert rotated_auth_json == bytearray()
    reused = store.acquire(AgentProvider.CODEX)
    reused_payload = reused.take_materialization_payload()
    assert reused_payload == exact_rotated
    reused_payload.clear()
    reused.abandon()


def test_one_provider_lease_is_exclusive_for_the_whole_coding_task() -> None:
    backend = _FakeProjectOAuthKeychainBackend()
    store = ProjectOAuthKeychainStore(
        backend=backend,
        lease_token_factory=lambda: "c" * 64,
    )
    store.enroll_claude(
        ClaudeProjectOAuthEnrollment(
            refresh_token=bytearray(b"synthetic-claude-refresh-token-exclusive"),
            granted_scopes=CLAUDE_SUBSCRIPTION_SCOPES,
        )
    )
    lease = store.acquire(AgentProvider.CLAUDE_CODE)

    with pytest.raises(ProjectOAuthKeychainLeaseBusy):
        store.acquire(AgentProvider.CLAUDE_CODE)

    assert backend.locked is True
    lease.abandon()


def test_release_without_destroyed_materialization_fails_closed_as_uncertain() -> None:
    backend = _FakeProjectOAuthKeychainBackend()
    store = ProjectOAuthKeychainStore(
        backend=backend,
        lease_token_factory=lambda: "d" * 64,
    )
    store.enroll_claude(
        ClaudeProjectOAuthEnrollment(
            refresh_token=bytearray(b"synthetic-claude-refresh-token-destruction"),
            granted_scopes=CLAUDE_SUBSCRIPTION_SCOPES,
        )
    )
    lease = store.acquire(AgentProvider.CLAUDE_CODE)
    materialization_payload = lease.take_materialization_payload()
    materialization_payload.clear()
    lease.commit_rotation(
        bytearray(b"synthetic-claude-refresh-token-committed"),
        claude_granted_scopes=CLAUDE_SUBSCRIPTION_SCOPES,
    )

    with pytest.raises(
        ProjectOAuthKeychainStoreFailed,
        match=r"\Arotation_writeback_failed\Z",
    ):
        lease.release_after_materialization_destroyed(destruction_proven=False)

    assert backend.locked is False
    with pytest.raises(
        ProjectOAuthKeychainStoreFailed,
        match=r"\Acredential_state_uncertain\Z",
    ):
        store.acquire(AgentProvider.CLAUDE_CODE)


def test_formal_readiness_preflight_is_secret_free_and_does_not_mutate_generation() -> None:
    backend = _FakeProjectOAuthKeychainBackend()
    store = ProjectOAuthKeychainStore(
        backend=backend,
        lease_token_factory=lambda: "f" * 64,
    )
    store.enroll_claude(
        ClaudeProjectOAuthEnrollment(
            refresh_token=bytearray(b"synthetic-claude-refresh-token-preflight"),
            granted_scopes=CLAUDE_SUBSCRIPTION_SCOPES,
        )
    )
    operations_before = tuple(backend.operations)

    first = store.require_ready(AgentProvider.CLAUDE_CODE)
    second = store.require_ready(AgentProvider.CLAUDE_CODE)

    assert first == second
    assert first.provider is AgentProvider.CLAUDE_CODE
    assert first.location == CLAUDE_PROJECT_OAUTH_KEYCHAIN_LOCATION
    assert first.state is ProjectOAuthKeychainState.READY
    assert first.generation == 1
    assert first.ready is True
    assert not hasattr(first, "credential")
    assert tuple(backend.operations) == (
        *operations_before,
        "open",
        "close",
        "open",
        "close",
    )

    lease = store.acquire(AgentProvider.CLAUDE_CODE)
    payload = lease.take_materialization_payload()
    assert payload == b"synthetic-claude-refresh-token-preflight"
    payload.clear()
    lease.abandon()


def test_stale_in_use_state_becomes_uncertain_after_crash_releases_the_lock() -> None:
    backend = _FakeProjectOAuthKeychainBackend()
    store = ProjectOAuthKeychainStore(
        backend=backend,
        lease_token_factory=lambda: "1" * 64,
    )
    store.enroll_claude(
        ClaudeProjectOAuthEnrollment(
            refresh_token=bytearray(b"synthetic-claude-refresh-token-crash"),
            granted_scopes=CLAUDE_SUBSCRIPTION_SCOPES,
        )
    )
    crashed_lease = store.acquire(AgentProvider.CLAUDE_CODE)
    materialization = crashed_lease.take_materialization_payload()
    materialization.clear()
    backend.simulate_process_crash()
    operations_before = tuple(backend.operations)

    with pytest.raises(
        ProjectOAuthKeychainStoreFailed,
        match=r"\Acredential_state_uncertain\Z",
    ):
        store.require_ready(AgentProvider.CLAUDE_CODE)

    assert backend.locked is False
    assert tuple(backend.operations) == (
        *operations_before,
        "open",
        "replace",
        "close",
    )
    with pytest.raises(
        ProjectOAuthKeychainStoreFailed,
        match=r"\Acredential_state_uncertain\Z",
    ):
        store.require_ready(AgentProvider.CLAUDE_CODE)


@pytest.mark.parametrize(
    ("stored", "expected_reason"),
    (
        (None, "credential_not_enrolled"),
        (b"malformed-project-keychain-item", "persistent_state_invalid"),
    ),
)
def test_formal_readiness_missing_or_invalid_state_is_sanitized(
    stored: bytes | None,
    expected_reason: str,
) -> None:
    backend = _FakeProjectOAuthKeychainBackend()
    if stored is not None:
        backend.items[CLAUDE_PROJECT_OAUTH_KEYCHAIN_LOCATION] = _StoredItem(bytearray(stored))
    store = ProjectOAuthKeychainStore(backend=backend)

    with pytest.raises(ProjectOAuthKeychainStoreFailed) as raised:
        store.require_ready(AgentProvider.CLAUDE_CODE)

    assert str(raised.value) == expected_reason
    assert "malformed-project-keychain-item" not in str(raised.value)
    assert backend.locked is False


def test_formal_readiness_does_not_disturb_one_live_exclusive_lease() -> None:
    backend = _FakeProjectOAuthKeychainBackend()
    store = ProjectOAuthKeychainStore(
        backend=backend,
        lease_token_factory=lambda: "3" * 64,
    )
    store.enroll_claude(
        ClaudeProjectOAuthEnrollment(
            refresh_token=bytearray(b"synthetic-claude-refresh-token-live-owner"),
            granted_scopes=CLAUDE_SUBSCRIPTION_SCOPES,
        )
    )
    lease = store.acquire(AgentProvider.CLAUDE_CODE)
    operations_before = tuple(backend.operations)

    with pytest.raises(
        ProjectOAuthKeychainLeaseBusy,
        match=r"\Aproject_oauth_keychain_lease_busy\Z",
    ):
        store.require_ready(AgentProvider.CLAUDE_CODE)

    assert tuple(backend.operations) == operations_before
    lease.abandon()


def test_formal_readiness_requires_proven_transaction_release() -> None:
    backend = _FakeProjectOAuthKeychainBackend()
    store = ProjectOAuthKeychainStore(backend=backend)
    store.enroll_claude(
        ClaudeProjectOAuthEnrollment(
            refresh_token=bytearray(b"synthetic-claude-refresh-token-readiness-close-failure"),
            granted_scopes=CLAUDE_SUBSCRIPTION_SCOPES,
        )
    )
    backend.close_failures_remaining = 1

    with pytest.raises(
        ProjectOAuthKeychainBackendFailed,
        match=r"\Aproject_oauth_keychain_backend_failed\Z",
    ):
        store.require_ready(AgentProvider.CLAUDE_CODE)

    assert backend.locked is False


def test_enrollment_close_failure_repairs_persisted_ready_to_uncertain() -> None:
    backend = _FakeProjectOAuthKeychainBackend()
    store = ProjectOAuthKeychainStore(backend=backend)
    backend.close_failures_remaining = 1

    with pytest.raises(
        ProjectOAuthKeychainStoreFailed,
        match=r"\Acredential_state_uncertain\Z",
    ):
        store.enroll_claude(
            ClaudeProjectOAuthEnrollment(
                refresh_token=bytearray(b"synthetic-claude-refresh-token-enrollment-close-failure"),
                granted_scopes=CLAUDE_SUBSCRIPTION_SCOPES,
            )
        )

    assert backend.locked is False
    with pytest.raises(
        ProjectOAuthKeychainStoreFailed,
        match=r"\Acredential_state_uncertain\Z",
    ):
        store.require_ready(AgentProvider.CLAUDE_CODE)


def test_close_failure_after_ready_write_rewrites_uncertain_before_unlock() -> None:
    backend = _FakeProjectOAuthKeychainBackend()
    store = ProjectOAuthKeychainStore(
        backend=backend,
        lease_token_factory=lambda: "4" * 64,
    )
    store.enroll_claude(
        ClaudeProjectOAuthEnrollment(
            refresh_token=bytearray(b"synthetic-claude-refresh-token-close-failure"),
            granted_scopes=CLAUDE_SUBSCRIPTION_SCOPES,
        )
    )
    lease = store.acquire(AgentProvider.CLAUDE_CODE)
    materialization = lease.take_materialization_payload()
    materialization.clear()
    lease.commit_rotation(
        bytearray(b"synthetic-claude-refresh-token-close-rotated"),
        claude_granted_scopes=CLAUDE_SUBSCRIPTION_SCOPES,
    )
    backend.close_failures_remaining = 1

    with pytest.raises(
        ProjectOAuthKeychainStoreFailed,
        match=r"\Arotation_writeback_failed\Z",
    ):
        lease.release_after_materialization_destroyed(destruction_proven=True)

    assert backend.locked is False
    with pytest.raises(
        ProjectOAuthKeychainStoreFailed,
        match=r"\Acredential_state_uncertain\Z",
    ):
        store.require_ready(AgentProvider.CLAUDE_CODE)


def test_coding_task_exception_abandons_context_managed_lease_as_uncertain() -> None:
    backend = _FakeProjectOAuthKeychainBackend()
    store = ProjectOAuthKeychainStore(
        backend=backend,
        lease_token_factory=lambda: "5" * 64,
    )
    store.enroll_claude(
        ClaudeProjectOAuthEnrollment(
            refresh_token=bytearray(b"synthetic-claude-refresh-token-context"),
            granted_scopes=CLAUDE_SUBSCRIPTION_SCOPES,
        )
    )

    with (
        pytest.raises(RuntimeError, match=r"\Asynthetic coding task failure\Z"),
        store.acquire(AgentProvider.CLAUDE_CODE) as lease,
    ):
        materialization = lease.take_materialization_payload()
        materialization.clear()
        raise RuntimeError("synthetic coding task failure")

    assert backend.locked is False
    with pytest.raises(
        ProjectOAuthKeychainStoreFailed,
        match=r"\Acredential_state_uncertain\Z",
    ):
        store.require_ready(AgentProvider.CLAUDE_CODE)


def test_rotation_backend_failure_persists_uncertain_and_exposes_no_secret() -> None:
    backend = _FakeProjectOAuthKeychainBackend()
    store = ProjectOAuthKeychainStore(
        backend=backend,
        lease_token_factory=lambda: "2" * 64,
    )
    store.enroll_claude(
        ClaudeProjectOAuthEnrollment(
            refresh_token=bytearray(b"synthetic-claude-refresh-token-write-failure"),
            granted_scopes=CLAUDE_SUBSCRIPTION_SCOPES,
        )
    )
    lease = store.acquire(AgentProvider.CLAUDE_CODE)
    materialization = lease.take_materialization_payload()
    materialization.clear()
    rotated = bytearray(b"synthetic-claude-refresh-token-sensitive-rotation")
    backend.replace_failures_remaining = 1

    with pytest.raises(ProjectOAuthKeychainStoreFailed) as raised:
        lease.commit_rotation(
            rotated,
            claude_granted_scopes=CLAUDE_SUBSCRIPTION_SCOPES,
        )

    assert str(raised.value) == "rotation_writeback_failed"
    assert "sensitive-rotation" not in str(raised.value)
    assert rotated == bytearray()
    assert backend.locked is False
    with pytest.raises(
        ProjectOAuthKeychainStoreFailed,
        match=r"\Acredential_state_uncertain\Z",
    ):
        store.require_ready(AgentProvider.CLAUDE_CODE)


@pytest.mark.parametrize("operation", ("create", "replace"))
def test_ambiguous_enrollment_write_is_repaired_to_uncertain(
    operation: str,
) -> None:
    backend = _FakeProjectOAuthKeychainBackend()
    store = ProjectOAuthKeychainStore(backend=backend)
    if operation == "create":
        backend.create_failures_remaining = 1
    else:
        store.enroll_claude(
            ClaudeProjectOAuthEnrollment(
                refresh_token=bytearray(
                    b"synthetic-claude-refresh-token-before-enrollment-replace"
                ),
                granted_scopes=CLAUDE_SUBSCRIPTION_SCOPES,
            )
        )
        backend.replace_failures_remaining = 1

    with pytest.raises(
        ProjectOAuthKeychainStoreFailed,
        match=r"\Acredential_state_uncertain\Z",
    ):
        store.enroll_claude(
            ClaudeProjectOAuthEnrollment(
                refresh_token=bytearray(b"synthetic-claude-refresh-token-ambiguous-enrollment"),
                granted_scopes=CLAUDE_SUBSCRIPTION_SCOPES,
            )
        )

    assert backend.locked is False
    with pytest.raises(
        ProjectOAuthKeychainStoreFailed,
        match=r"\Acredential_state_uncertain\Z",
    ):
        store.require_ready(AgentProvider.CLAUDE_CODE)


@pytest.mark.parametrize(
    "invalid_auth_json",
    (
        b'{"auth_mode":"chatgpt","auth_mode":"chatgpt"}',
        (
            b'{"auth_mode":"chatgpt","OPENAI_API_KEY":null,'
            b'"last_refresh":"2026-07-18T00:00:00Z",'
            b'"tokens":{"access_token":"synthetic-access-token-0001",'
            b'"refresh_token":"synthetic-refresh-token-0001",'
            b'"id_token":"synthetic-id-token-000000001","unknown":"secret-value"}}'
        ),
        (
            b'{"auth_mode":"chatgpt","OPENAI_API_KEY":null,'
            b'"last_refresh":"2026-07-18T00:00:00Z",'
            b'"tokens":{"access_token":"short",'
            b'"refresh_token":"synthetic-refresh-token-0001",'
            b'"id_token":"synthetic-id-token-000000001"}}'
        ),
        (
            '{"auth_mode":"chatgpt","OPENAI_API_KEY":null,'
            '"last_refresh":"2026-07-18T00:00:00Z",'
            '"tokens":{"access_token":"synthetic-access-token-0001",'
            '"refresh_token":"synthetic-refresh-token-0001",'
            '"id_token":"synthetic-id-token-000000001"}}'
        ).encode("utf-16"),
        (
            '{"auth_mode":"chatgpt","OPENAI_API_KEY":null,'
            '"last_refresh":"2026-07-18T00:00:00Z",'
            '"tokens":{"access_token":"synthetic-access-token-0001",'
            '"refresh_token":"synthetic-refresh-token-0001",'
            '"id_token":"synthetic-id-token-000000001"}}'
        ).encode("utf-32"),
        b"{" + (b"x" * (64 * 1024)) + b"}",
    ),
)
def test_codex_enrollment_rejects_non_strict_or_unbounded_json_without_secret_errors(
    invalid_auth_json: bytes,
) -> None:
    backend = _FakeProjectOAuthKeychainBackend()
    store = ProjectOAuthKeychainStore(backend=backend)
    owned = bytearray(invalid_auth_json)
    enrollment = CodexProjectOAuthEnrollment(auth_json=owned)

    with pytest.raises(ProjectOAuthKeychainStoreFailed) as raised:
        store.enroll_codex(enrollment)

    assert str(raised.value) == "credential_invalid"
    assert repr(enrollment) == "CodexProjectOAuthEnrollment()"
    assert owned == bytearray()
    assert backend.items == {}
    assert backend.operations == []
