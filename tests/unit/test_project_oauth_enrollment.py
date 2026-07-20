from __future__ import annotations

from dataclasses import dataclass

import pytest

from agent_memory_lab.authentication import (
    AgentProvider,
    CodingTaskGatewayIdentity,
    ContainerCredentialStoreTarget,
)
from agent_memory_lab.authentication.official_oauth import (
    CLAUDE_SUBSCRIPTION_SCOPES,
    BoundedCredentialSecretRead,
)
from agent_memory_lab.authentication.project_oauth_keychain_store import (
    ProjectOAuthKeychainLeaseBusy,
    ProjectOAuthKeychainState,
    ProjectOAuthKeychainStore,
)
from agent_memory_lab.cli.production_runtime import (
    build_production_official_oauth_materialization_contract,
)
from agent_memory_lab.implementations.authentication.project_oauth_enrollment import (
    ProjectOAuthEnrollmentExecutor,
)
from agent_memory_lab.implementations.authentication.project_oauth_materialization import (
    build_project_oauth_materialization_profile,
)
from agent_memory_lab.implementations.execution.official_oauth import (
    OfficialOAuthDockerFailureKind,
    OfficialOAuthDockerTransportFailed,
    ReusableOAuthRotationExport,
    RotationCredentialPayloadOwner,
)
from agent_memory_lab.run_records.secret_filtering import (
    RejectingExactValueRunRecordSecretFilter,
)


@dataclass
class _StoredItem:
    value: bytearray


class _FakeTransaction:
    def __init__(self, backend: _FakeKeychainBackend, location: object) -> None:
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

    def replace(
        self,
        value: bytearray,
        *,
        absolute_deadline_monotonic: float | None = None,
    ) -> None:
        del absolute_deadline_monotonic
        assert not self._closed
        assert self._location in self._backend.items
        self._backend.items[self._location] = _StoredItem(bytearray(value))

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._backend.locked = False


class _FakeKeychainBackend:
    def __init__(self) -> None:
        self.items: dict[object, _StoredItem] = {}
        self.locked = False

    def open_exclusive(self, *, location: object) -> _FakeTransaction:
        if self.locked:
            raise ProjectOAuthKeychainLeaseBusy()
        self.locked = True
        return _FakeTransaction(self, location)


class _Interaction:
    def open_official_url(self, _authorization_url: str) -> bool:
        return True

    def read_claude_one_time_handoff(
        self,
        _maximum_bytes: int,
        *,
        timeout_seconds: float,
    ) -> bytearray:
        assert timeout_seconds > 0
        return bytearray(b"synthetic-code#synthetic-state")

    def present_codex_device_code(
        self,
        *,
        verification_url: str,
        user_code: str,
        timeout_seconds: float,
    ) -> bool:
        del verification_url, user_code, timeout_seconds
        return True


class _OfficialTransport:
    def __init__(self, values: tuple[bytes, ...]) -> None:
        self._values = values
        self.calls: list[str] = []
        self.owners: list[object] = []

    def bootstrap(self, **_kwargs: object) -> BoundedCredentialSecretRead:
        self.calls.append("official_login")
        read = _secret_read(self._values)
        self.owners.append(read.owner)
        return read


class _EnrollmentExportTransport:
    def __init__(
        self,
        *,
        values: tuple[bytes, ...],
        payload: bytes,
        claude_granted_scopes: tuple[str, ...] | None = None,
    ) -> None:
        self._values = values
        self._payload = payload
        self._claude_granted_scopes = claude_granted_scopes
        self.calls: list[str] = []
        self.requests: list[dict[str, object]] = []
        self.secret_owners: list[object] = []
        self.payload_owners: list[RotationCredentialPayloadOwner] = []
        self.payload_buffers: list[bytearray] = []

    def export_enrollment_payload(
        self,
        **_kwargs: object,
    ) -> ReusableOAuthRotationExport:
        self.calls.append("stable_snapshot_export")
        self.requests.append(dict(_kwargs))
        read = _secret_read(self._values)
        payload = bytearray(self._payload)
        owner = RotationCredentialPayloadOwner(
            provider=_kwargs["profile"].provider,
            payload=payload,
        )
        granted_scopes = (
            self._claude_granted_scopes
            if self._claude_granted_scopes is not None
            else (CLAUDE_SUBSCRIPTION_SCOPES if owner.provider is AgentProvider.CLAUDE_CODE else ())
        )
        self.secret_owners.append(read.owner)
        self.payload_owners.append(owner)
        self.payload_buffers.append(payload)
        return ReusableOAuthRotationExport(
            credential_secret_read=read,
            rotation_payload_owner=owner,
            claude_granted_scopes=granted_scopes,
        )


def test_claude_enrollment_persists_refresh_only_after_container_destruction() -> None:
    refresh = b"synthetic-claude-refresh-token-0001"
    current_values = (
        b"synthetic-claude-access-token-0001",
        refresh,
        b"synthetic-subscription-type",
        "未知值".encode(),
    )
    backend = _FakeKeychainBackend()
    store = ProjectOAuthKeychainStore(backend=backend)
    official = _OfficialTransport(current_values[:2])
    granted_scopes = ("user:inference", "user:profile")
    export = _EnrollmentExportTransport(
        values=current_values,
        payload=refresh,
        claude_granted_scopes=granted_scopes,
    )
    calls: list[str] = []

    def destroy(timeout_seconds: float) -> bool:
        assert timeout_seconds == 15.0
        assert backend.items == {}
        calls.append("container_destroyed")
        return True

    receipt = _executor(
        provider=AgentProvider.CLAUDE_CODE,
        store=store,
        official_transport=official,
        enrollment_export_transport=export,
    ).enroll(
        target=_target(AgentProvider.CLAUDE_CODE),
        destroy_credential_container=destroy,
        work_timeout_seconds=60.0,
        cleanup_timeout_seconds=15.0,
    )

    assert official.calls == ["official_login"]
    assert export.calls == ["stable_snapshot_export"]
    assert calls == ["container_destroyed"]
    assert receipt.provider is AgentProvider.CLAUDE_CODE
    assert receipt.state is ProjectOAuthKeychainState.READY
    assert receipt.generation == 1
    assert receipt.explicit_user_interaction is True
    assert receipt.credential_container_destruction_proven is True
    assert receipt.login_secret_registration.registered_value_count == 2
    assert receipt.snapshot_secret_registration.registered_value_count == 4
    assert all(owner.destroyed for owner in official.owners)
    assert all(owner.destroyed for owner in export.secret_owners)
    assert all(owner.transferred for owner in export.payload_owners)
    assert all(payload == bytearray() for payload in export.payload_buffers)
    assert refresh.decode() not in repr(receipt)

    ready = store.require_ready(AgentProvider.CLAUDE_CODE)
    assert ready.ready is True
    lease = store.acquire(AgentProvider.CLAUDE_CODE)
    assert lease.claude_granted_scopes == granted_scopes
    persisted = lease.take_materialization_payload()
    assert bytes(persisted) == refresh
    persisted.clear()
    lease.abandon()


def test_codex_enrollment_preserves_exact_utf8_auth_json_for_later_reuse() -> None:
    auth_json = _codex_auth_json()
    values = (
        b"synthetic-codex-access-token-0001",
        b"synthetic-codex-refresh-token-0001",
        b"synthetic-codex-id-token-000001",
        b"synthetic-account-id",
    )
    backend = _FakeKeychainBackend()
    store = ProjectOAuthKeychainStore(backend=backend)
    interaction_count = 0

    def destroy(_timeout_seconds: float) -> bool:
        return True

    executor = _executor(
        provider=AgentProvider.CODEX,
        store=store,
        official_transport=_OfficialTransport(values),
        enrollment_export_transport=_EnrollmentExportTransport(
            values=values,
            payload=auth_json,
        ),
    )
    receipt = executor.enroll(
        target=_target(AgentProvider.CODEX),
        destroy_credential_container=destroy,
        work_timeout_seconds=60.0,
        cleanup_timeout_seconds=15.0,
    )
    interaction_count += 1

    assert receipt.provider is AgentProvider.CODEX
    assert store.require_ready(AgentProvider.CODEX).ready is True
    lease = store.acquire(AgentProvider.CODEX)
    persisted = lease.take_materialization_payload()
    assert bytes(persisted) == auth_json
    persisted.clear()
    lease.abandon()
    assert interaction_count == 1


def test_deadline_expiry_before_stable_snapshot_export_has_the_export_phase_kind() -> None:
    refresh = b"synthetic-claude-refresh-token-export-deadline"
    backend = _FakeKeychainBackend()
    store = ProjectOAuthKeychainStore(backend=backend)
    official = _OfficialTransport((refresh,))
    export = _EnrollmentExportTransport(values=(refresh,), payload=refresh)
    cleanup_calls: list[float] = []
    clock_values = iter((100.0, 160.0))

    with pytest.raises(OfficialOAuthDockerTransportFailed) as raised:
        _executor(
            provider=AgentProvider.CLAUDE_CODE,
            store=store,
            official_transport=official,
            enrollment_export_transport=export,
            monotonic_clock=lambda: next(clock_values),
        ).enroll(
            target=_target(AgentProvider.CLAUDE_CODE),
            destroy_credential_container=lambda timeout: cleanup_calls.append(timeout) or True,
            work_timeout_seconds=60.0,
            cleanup_timeout_seconds=15.0,
        )

    assert raised.value.kind is OfficialOAuthDockerFailureKind.STABLE_SNAPSHOT_EXPORT_FAILED
    assert export.calls == []
    assert cleanup_calls == [15.0]
    assert all(owner.destroyed for owner in official.owners)
    assert backend.items == {}


def test_deadline_expiry_after_snapshot_take_cleans_up_without_persisting_ready() -> None:
    refresh = b"synthetic-claude-refresh-token-post-export-deadline"
    now = [100.0]
    backend = _FakeKeychainBackend()
    store = ProjectOAuthKeychainStore(backend=backend)

    class DeadlineCrossingExport(_EnrollmentExportTransport):
        def export_enrollment_payload(
            self,
            **kwargs: object,
        ) -> ReusableOAuthRotationExport:
            exported = super().export_enrollment_payload(**kwargs)
            now[0] = 160.0
            return exported

    export = DeadlineCrossingExport(values=(refresh,), payload=refresh)
    cleanup_calls: list[float] = []

    with pytest.raises(OfficialOAuthDockerTransportFailed) as raised:
        _executor(
            provider=AgentProvider.CLAUDE_CODE,
            store=store,
            official_transport=_OfficialTransport((refresh,)),
            enrollment_export_transport=export,
            monotonic_clock=lambda: now[0],
        ).enroll(
            target=_target(AgentProvider.CLAUDE_CODE),
            destroy_credential_container=lambda timeout: cleanup_calls.append(timeout) or True,
            absolute_work_deadline_monotonic=160.0,
            cleanup_timeout_seconds=15.0,
        )

    assert raised.value.kind is OfficialOAuthDockerFailureKind.STABLE_SNAPSHOT_EXPORT_FAILED
    assert cleanup_calls == [15.0]
    assert all(owner.destroyed for owner in export.secret_owners)
    assert all(owner.transferred for owner in export.payload_owners)
    assert all(payload == bytearray() for payload in export.payload_buffers)
    assert backend.items == {}


def test_expired_absolute_deadline_still_runs_enrollment_container_cleanup() -> None:
    cleanup_calls: list[float] = []

    with pytest.raises(TimeoutError, match="work deadline expired"):
        _executor(
            provider=AgentProvider.CLAUDE_CODE,
            store=ProjectOAuthKeychainStore(backend=_FakeKeychainBackend()),
            official_transport=_OfficialTransport((b"unused-refresh-token",)),
            enrollment_export_transport=_EnrollmentExportTransport(
                values=(b"unused-refresh-token",),
                payload=b"unused-refresh-token",
            ),
            monotonic_clock=lambda: 160.0,
        ).enroll(
            target=_target(AgentProvider.CLAUDE_CODE),
            destroy_credential_container=lambda timeout: cleanup_calls.append(timeout) or True,
            absolute_work_deadline_monotonic=160.0,
            cleanup_timeout_seconds=15.0,
        )

    assert cleanup_calls == [15.0]


def test_gateway_absolute_deadline_is_not_restarted_when_enrollment_begins_late() -> None:
    refresh = b"synthetic-claude-refresh-token-fixed-deadline"
    now = [110.0]
    backend = _FakeKeychainBackend()
    store = ProjectOAuthKeychainStore(backend=backend)
    export = _EnrollmentExportTransport(values=(refresh,), payload=refresh)

    class AdvancingOfficialTransport(_OfficialTransport):
        def bootstrap(self, **kwargs: object) -> BoundedCredentialSecretRead:
            read = super().bootstrap(**kwargs)
            now[0] = 120.0
            return read

    receipt = _executor(
        provider=AgentProvider.CLAUDE_CODE,
        store=store,
        official_transport=AdvancingOfficialTransport((refresh,)),
        enrollment_export_transport=export,
        monotonic_clock=lambda: now[0],
    ).enroll(
        target=_target(AgentProvider.CLAUDE_CODE),
        destroy_credential_container=lambda _timeout: True,
        absolute_work_deadline_monotonic=160.0,
        cleanup_timeout_seconds=15.0,
    )

    assert receipt.state is ProjectOAuthKeychainState.READY
    assert export.requests[0]["absolute_work_deadline_monotonic"] == 160.0
    assert "timeout_seconds" not in export.requests[0]


def test_cleanup_failure_never_creates_a_reusable_keychain_item() -> None:
    refresh = b"synthetic-claude-refresh-token-cleanup-failure"
    backend = _FakeKeychainBackend()
    store = ProjectOAuthKeychainStore(backend=backend)
    official = _OfficialTransport((refresh,))
    export = _EnrollmentExportTransport(values=(refresh,), payload=refresh)

    with pytest.raises(
        RuntimeError,
        match=r"\Aproject_oauth_enrollment_container_cleanup_unproven\Z",
    ):
        _executor(
            provider=AgentProvider.CLAUDE_CODE,
            store=store,
            official_transport=official,
            enrollment_export_transport=export,
        ).enroll(
            target=_target(AgentProvider.CLAUDE_CODE),
            destroy_credential_container=lambda _timeout: False,
            work_timeout_seconds=60.0,
            cleanup_timeout_seconds=15.0,
        )

    assert backend.items == {}
    assert all(owner.destroyed for owner in official.owners)
    assert all(owner.destroyed for owner in export.secret_owners)
    assert all(owner.transferred for owner in export.payload_owners)
    assert all(payload == bytearray() for payload in export.payload_buffers)


def test_secret_registration_failure_still_destroys_container_and_never_persists() -> None:
    refresh = b"synthetic-claude-refresh-token-registration-failure"
    backend = _FakeKeychainBackend()
    store = ProjectOAuthKeychainStore(backend=backend)
    destroyed: list[bool] = []

    class _FailingFilter(RejectingExactValueRunRecordSecretFilter):
        def register_owned_secret_values(
            self,
            secret_values: tuple[memoryview, ...],
        ) -> None:
            del secret_values
            raise RuntimeError("synthetic registry failure")

    with pytest.raises(Exception, match="credential secret registration failed"):
        _executor(
            provider=AgentProvider.CLAUDE_CODE,
            store=store,
            official_transport=_OfficialTransport((refresh,)),
            enrollment_export_transport=_EnrollmentExportTransport(
                values=(refresh,),
                payload=refresh,
            ),
            secret_filter=_FailingFilter(),
        ).enroll(
            target=_target(AgentProvider.CLAUDE_CODE),
            destroy_credential_container=lambda _timeout: destroyed.append(True) or True,
            work_timeout_seconds=60.0,
            cleanup_timeout_seconds=15.0,
        )

    assert destroyed == [True]
    assert backend.items == {}


def _executor(
    *,
    provider: AgentProvider,
    store: ProjectOAuthKeychainStore,
    official_transport: object,
    enrollment_export_transport: object,
    secret_filter: RejectingExactValueRunRecordSecretFilter | None = None,
    monotonic_clock=lambda: 100.0,
) -> ProjectOAuthEnrollmentExecutor:
    return ProjectOAuthEnrollmentExecutor(
        official_contract=(build_production_official_oauth_materialization_contract(provider)),
        project_profile=build_project_oauth_materialization_profile(provider),
        official_transport=official_transport,
        enrollment_export_transport=enrollment_export_transport,
        interaction=_Interaction(),
        project_store=store,
        secret_registry=(
            secret_filter or RejectingExactValueRunRecordSecretFilter()
        ).credential_secret_registry_capability(),
        monotonic_clock=monotonic_clock,
    )


def _target(provider: AgentProvider) -> ContainerCredentialStoreTarget:
    identity = CodingTaskGatewayIdentity(
        identity_id=f"enrollment-gateway-{provider.value}",
        coding_task_id=f"enrollment-task-{provider.value}",
        provider=provider,
    )
    return ContainerCredentialStoreTarget(
        agent_container_id="c" * 64,
        gateway_identity=identity,
    )


def _secret_read(values: tuple[bytes, ...]) -> BoundedCredentialSecretRead:
    return BoundedCredentialSecretRead.from_mutable_values(
        tuple(bytearray(value) for value in values),
        credential_file_validated=True,
        transport_processes_reaped=True,
        provider_output_buffers_cleared=True,
        raw_process_output_persisted=False,
    )


def _codex_auth_json() -> bytes:
    return (
        b'{"OPENAI_API_KEY":null,"auth_mode":"chatgpt",'
        b'"last_refresh":"2026-07-18T00:00:00Z","tokens":{'
        b'"access_token":"synthetic-codex-access-token-0001",'
        b'"account_id":"synthetic-account-id",'
        b'"id_token":"synthetic-codex-id-token-000001",'
        b'"refresh_token":"synthetic-codex-refresh-token-0001"}}\n'
    )
