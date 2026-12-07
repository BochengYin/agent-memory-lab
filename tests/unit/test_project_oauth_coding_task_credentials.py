from __future__ import annotations

import struct
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import PurePosixPath

import pytest

from agent_memory_lab.authentication import (
    AgentProvider,
    CodingTaskGatewayIdentity,
    ContainerCredentialStoreTarget,
    CredentialBootstrapMethod,
    CredentialMaterializerUnavailable,
    CredentialSecretGeneration,
    CredentialSecretRegistrar,
    SecretRegistrationFailed,
    build_provider_credential_plan,
    credential_registration_context_sha256,
)
from agent_memory_lab.authentication.official_oauth import (
    CLAUDE_SUBSCRIPTION_SCOPES,
    CredentialRotationObservationPoint,
)
from agent_memory_lab.authentication.project_oauth_keychain_store import (
    ClaudeProjectOAuthEnrollment,
    CodexProjectOAuthEnrollment,
    ProjectOAuthKeychainLeaseBusy,
    ProjectOAuthKeychainState,
    ProjectOAuthKeychainStore,
    ProjectOAuthKeychainStoreFailed,
)
from agent_memory_lab.implementations.authentication import (
    project_oauth_coding_task_credentials,
)
from agent_memory_lab.implementations.authentication.project_oauth_coding_task_credentials import (
    ProjectOAuthCodingTaskCredentialController,
    ProjectOAuthCodingTaskCredentialControllerFailed,
    ProjectOAuthCodingTaskCredentialState,
)
from agent_memory_lab.implementations.authentication.project_oauth_initial_materialization import (
    ProjectOAuthInitialMaterializationPhase,
)
from agent_memory_lab.implementations.authentication.project_oauth_materialization import (
    build_project_oauth_materialization_profile,
)
from agent_memory_lab.implementations.execution.official_oauth import (
    DockerOAuthProcessCapture,
    OfficialOAuthDockerFailureKind,
    OfficialOAuthDockerTransportFailed,
    OfficialOAuthOperatorDiagnosticKind,
    SubprocessDockerReusableOAuthTransport,
)
from agent_memory_lab.run_records.secret_filtering import (
    RejectingExactValueRunRecordSecretFilter,
)

DOCKER = PurePosixPath("/usr/local/bin/docker")
CONTAINER_ID = "c" * 64
SECRET_WIRE_HEADER = b"AML-OAUTH-SECRETS-V1\x00"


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
        self._backend.operations.append("create")

    def replace(
        self,
        value: bytearray,
        *,
        absolute_deadline_monotonic: float | None = None,
    ) -> None:
        assert not self._closed
        assert self._location in self._backend.items
        self._backend.replace_count += 1
        self._backend.observed_replace_deadlines.append(absolute_deadline_monotonic)
        if self._backend.replace_count in self._backend.failing_replaces:
            raise RuntimeError("synthetic backend failure containing no credential")
        self._backend.items[self._location] = _StoredItem(bytearray(value))
        self._backend.operations.append("replace")
        if self._backend.after_replace is not None:
            self._backend.after_replace(self._backend.replace_count)

    def close(self) -> None:
        assert not self._closed
        self._closed = True
        self._backend.locked = False
        self._backend.operations.append("close")


class _FakeKeychainBackend:
    def __init__(self) -> None:
        self.items: dict[object, _StoredItem] = {}
        self.operations: list[str] = []
        self.locked = False
        self.replace_count = 0
        self.failing_replaces: set[int] = set()
        self.observed_replace_deadlines: list[float | None] = []
        self.after_replace: Callable[[int], None] | None = None

    def open_exclusive(self, *, location: object) -> _FakeTransaction:
        if self.locked:
            raise ProjectOAuthKeychainLeaseBusy()
        self.locked = True
        self.operations.append("open")
        return _FakeTransaction(self, location)


class _QueuedReusableOAuthRunner:
    def __init__(
        self,
        *,
        scanner_batches: tuple[tuple[bytes, ...], ...],
        exported_payloads: tuple[bytes, ...],
        exported_granted_scopes: tuple[tuple[str, ...], ...] = (),
        materialization_returncode: int = 0,
    ) -> None:
        self.scanner_batches = deque(scanner_batches)
        self.exported_payloads = deque(exported_payloads)
        self.exported_granted_scopes = deque(exported_granted_scopes)
        self.calls: list[str] = []
        self.materialization_returncode = materialization_returncode
        self.materialized_payloads: list[bytes] = []
        self.materialized_payload_owners: list[bytearray] = []
        self.exported_payload_owners: list[bytearray] = []
        self.observed_deadlines: list[float] = []
        self.observed_export_target_ids: list[str] = []

    def prepare_store(self, **_kwargs: object) -> DockerOAuthProcessCapture:
        self.observed_deadlines.append(
            _kwargs["request"].absolute_work_deadline_monotonic  # type: ignore[attr-defined]
        )
        self.calls.append("prepare")
        return _capture()

    def materialize_claude_refresh_token(
        self,
        *,
        refresh_token: bytearray,
        granted_scopes: tuple[str, ...],
        **_kwargs: object,
    ) -> DockerOAuthProcessCapture:
        self.observed_deadlines.append(
            _kwargs["request"].absolute_work_deadline_monotonic  # type: ignore[attr-defined]
        )
        assert granted_scopes
        self.calls.append("materialize_claude")
        self.materialized_granted_scopes = granted_scopes
        self.materialized_payloads.append(bytes(refresh_token))
        self.materialized_payload_owners.append(refresh_token)
        return _capture(returncode=self.materialization_returncode)

    def materialize_codex_auth_json(
        self,
        *,
        auth_json: bytearray,
        **_kwargs: object,
    ) -> DockerOAuthProcessCapture:
        self.observed_deadlines.append(
            _kwargs["request"].absolute_work_deadline_monotonic  # type: ignore[attr-defined]
        )
        self.calls.append("materialize_codex")
        self.materialized_payloads.append(bytes(auth_json))
        self.materialized_payload_owners.append(auth_json)
        return _capture(returncode=self.materialization_returncode)

    def read_credentials(self, **_kwargs: object) -> DockerOAuthProcessCapture:
        self.observed_deadlines.append(
            _kwargs["request"].absolute_work_deadline_monotonic  # type: ignore[attr-defined]
        )
        self.calls.append("scan")
        return _capture(stdout=_wire(self.scanner_batches.popleft()))

    def stop_reusable_provider_processes(
        self,
        **_kwargs: object,
    ) -> DockerOAuthProcessCapture:
        self.observed_deadlines.append(
            _kwargs["request"].absolute_work_deadline_monotonic  # type: ignore[attr-defined]
        )
        self.calls.append("stop")
        return _capture()

    def export_rotation_payload(
        self,
        *,
        request: object,
        **_kwargs: object,
    ) -> DockerOAuthProcessCapture:
        self.observed_deadlines.append(  # type: ignore[attr-defined]
            request.absolute_work_deadline_monotonic
        )
        self.observed_export_target_ids.append(  # type: ignore[attr-defined]
            request.target.agent_container_id
        )
        self.calls.append("export")
        payload = self.exported_payloads.popleft()
        rotation_values = self.scanner_batches.popleft()
        if request.provider is AgentProvider.CLAUDE_CODE:
            granted_scopes = (
                self.exported_granted_scopes.popleft()
                if self.exported_granted_scopes
                else CLAUDE_SUBSCRIPTION_SCOPES
            )
            owner = bytearray(
                _claude_credentials_json(
                    access_token=rotation_values[0],
                    refresh_token=payload,
                    granted_scopes=granted_scopes,
                )
            )
        else:
            owner = bytearray(payload)
        self.exported_payload_owners.append(owner)
        return DockerOAuthProcessCapture(
            returncode=0,
            stdout=owner,
            stderr=bytearray(),
            process_reaped=True,
        )


class _FailingSecretFilter(RejectingExactValueRunRecordSecretFilter):
    def __init__(self, *, fail_on_registration: int) -> None:
        super().__init__()
        self._fail_on_registration = fail_on_registration
        self._registration_count = 0

    def register_owned_secret_values(
        self,
        secret_values: tuple[memoryview, ...],
    ) -> None:
        self._registration_count += 1
        if self._registration_count == self._fail_on_registration:
            raise RuntimeError("synthetic secret registry failure")
        super().register_owned_secret_values(secret_values)


def test_claude_initial_materialization_registers_and_immediately_persists_rotation() -> None:
    initial_refresh = b"synthetic-claude-refresh-token-initial"
    current_refresh = b"synthetic-claude-refresh-token-current"
    initial_scanned = (
        b"synthetic-claude-access-token-initial",
        initial_refresh,
    )
    current_scanned = (
        b"synthetic-claude-access-token-current",
        current_refresh,
    )
    backend, store = _enrolled_store(AgentProvider.CLAUDE_CODE, initial_refresh)
    lease = store.acquire(AgentProvider.CLAUDE_CODE)
    runner = _QueuedReusableOAuthRunner(
        scanner_batches=(initial_scanned, current_scanned),
        exported_payloads=(current_refresh,),
    )
    transport = SubprocessDockerReusableOAuthTransport(
        docker_executable=DOCKER,
        process_runner=runner,
        monotonic_clock=lambda: 100.0,
    )
    plan = _plan(AgentProvider.CLAUDE_CODE)
    secret_filter = RejectingExactValueRunRecordSecretFilter()
    registrar = CredentialSecretRegistrar(
        secret_filter.credential_secret_registry_capability(),
        registration_context_sha256=credential_registration_context_sha256(plan),
    )
    controller = ProjectOAuthCodingTaskCredentialController(
        lease=lease,
        plan=plan,
        transport=transport,
        secret_registrar=registrar,
        monotonic_clock=lambda: 100.0,
    )

    completed = controller.materialize_and_persist_initial_generation(
        timeout_seconds=30.0,
    )

    assert completed.materialization_result.plan is plan
    assert (
        completed.materialization_result.evidence.credential_materialized_in_isolated_store is True
    )
    assert (
        completed.materialization_result.evidence.ambient_provider_credential_source_read is False
    )
    assert completed.materialization_result.evidence.project_credential_source_read is True
    assert (
        completed.initial_secret_registration.generation
        is CredentialSecretGeneration.INITIAL_BOOTSTRAP
    )
    assert completed.initial_secret_registration.generation_id == "bootstrap-gateway-claude_code"
    assert (
        completed.initial_writeback_secret_registration.generation
        is CredentialSecretGeneration.OAUTH_ROTATION
    )
    assert (
        completed.initial_writeback_secret_registration.generation_id
        == "task-1:initial-oauth-rotation"
    )
    assert completed.initial_writeback_commit.generation == 2
    assert completed.initial_writeback_commit.rotation_writeback_completed is True
    assert controller.state is ProjectOAuthCodingTaskCredentialState.ACTIVE
    assert controller.persisted_generation == 2
    assert lease.state is ProjectOAuthKeychainState.IN_USE
    assert backend.locked is True
    assert runner.calls == [
        "prepare",
        "materialize_claude",
        "stop",
        "scan",
        "export",
    ]
    assert runner.materialized_payloads == [initial_refresh]
    assert all(owner == bytearray() for owner in runner.materialized_payload_owners)
    assert all(owner == bytearray() for owner in runner.exported_payload_owners)
    assert current_refresh.decode("ascii") not in repr(completed)

    repeated = controller.materialize_and_persist_initial_generation(
        timeout_seconds=30.0,
    )
    assert repeated is completed
    assert controller.persisted_generation == 2
    assert runner.calls.count("export") == 1

    for raw_secret in (*initial_scanned, *current_scanned):
        try:
            secret_filter.filter_text(raw_secret.decode("ascii"))
        except RuntimeError as error:
            assert str(error) == "run record contains registered secret material"
        else:
            raise AssertionError("registered credential was not rejected")

    controller.abandon()


def test_codex_exact_auth_json_is_reusable_after_zero_attempt_container_destruction() -> None:
    initial_auth_json = _codex_auth_json("0001")
    current_auth_json = _codex_auth_json("0002")
    initial_scanned = _codex_scanned_values("0001")
    current_scanned = _codex_scanned_values("0002")
    backend, store = _enrolled_store(
        AgentProvider.CODEX,
        initial_auth_json,
    )
    runner = _QueuedReusableOAuthRunner(
        scanner_batches=(initial_scanned, current_scanned),
        exported_payloads=(current_auth_json,),
    )
    controller = _controller(
        provider=AgentProvider.CODEX,
        store=store,
        runner=runner,
    )

    completed = controller.materialize_and_persist_initial_generation(
        timeout_seconds=30.0,
    )
    release = controller.release_after_materialization_destroyed(
        destruction_proven=True,
    )

    assert runner.materialized_payloads == [initial_auth_json]
    assert completed.materialization_result.plan.provider is AgentProvider.CODEX
    assert completed.initial_writeback_commit.generation == 2
    assert release.provider is AgentProvider.CODEX
    assert release.state is ProjectOAuthKeychainState.READY
    assert release.generation == 2
    assert release.materialization_destruction_proven is True
    assert controller.state is ProjectOAuthCodingTaskCredentialState.READY
    assert backend.locked is False

    repeated_release = controller.release_after_materialization_destroyed(
        destruction_proven=True,
    )
    assert repeated_release is release

    reused = store.acquire(AgentProvider.CODEX)
    reused_payload = reused.take_materialization_payload()
    assert bytes(reused_payload) == current_auth_json
    reused_payload.clear()
    reused.abandon()


def test_initial_materialization_preserves_one_gateway_absolute_deadline_end_to_end() -> None:
    initial_auth_json = _codex_auth_json("0006")
    current_auth_json = _codex_auth_json("0007")
    backend, store = _enrolled_store(AgentProvider.CODEX, initial_auth_json)
    runner = _QueuedReusableOAuthRunner(
        scanner_batches=(
            _codex_scanned_values("0006"),
            _codex_scanned_values("0007"),
        ),
        exported_payloads=(current_auth_json,),
    )
    controller = _controller(
        provider=AgentProvider.CODEX,
        store=store,
        runner=runner,
        monotonic_clock=lambda: 110.0,
    )

    controller.materialize_and_persist_initial_generation(
        absolute_work_deadline_monotonic=160.0,
    )

    assert runner.observed_deadlines == [160.0] * 5
    assert backend.observed_replace_deadlines == [None, 160.0]
    controller.abandon()


def test_initial_writeback_returned_at_gateway_deadline_is_not_accepted() -> None:
    initial_auth_json = _codex_auth_json("0008")
    current_auth_json = _codex_auth_json("0009")
    now = [110.0]
    backend, store = _enrolled_store(AgentProvider.CODEX, initial_auth_json)
    backend.after_replace = lambda count: now.__setitem__(0, 160.0) if count == 2 else None
    runner = _QueuedReusableOAuthRunner(
        scanner_batches=(
            _codex_scanned_values("0008"),
            _codex_scanned_values("0009"),
        ),
        exported_payloads=(current_auth_json,),
    )
    controller = _controller(
        provider=AgentProvider.CODEX,
        store=store,
        runner=runner,
        monotonic_clock=lambda: now[0],
    )

    with pytest.raises(
        CredentialMaterializerUnavailable,
        match="operation deadline exceeded",
    ):
        controller.materialize_and_persist_initial_generation(
            absolute_work_deadline_monotonic=160.0,
        )

    assert backend.observed_replace_deadlines == [None, 160.0, 160.0]
    assert controller.state is ProjectOAuthCodingTaskCredentialState.UNCERTAIN
    assert (
        controller.initial_materialization_phase
        is ProjectOAuthInitialMaterializationPhase.DEADLINE_COMMIT
    )
    assert backend.locked is False


def test_initial_materialization_validation_cannot_cross_the_gateway_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    initial_auth_json = _codex_auth_json("0010")
    current_auth_json = _codex_auth_json("0011")
    now = [159.9]
    backend, store = _enrolled_store(AgentProvider.CODEX, initial_auth_json)
    runner = _QueuedReusableOAuthRunner(
        scanner_batches=(
            _codex_scanned_values("0010"),
            _codex_scanned_values("0011"),
        ),
        exported_payloads=(current_auth_json,),
    )
    controller = _controller(
        provider=AgentProvider.CODEX,
        store=store,
        runner=runner,
        monotonic_clock=lambda: now[0],
    )
    real_context_sha256 = (
        project_oauth_coding_task_credentials.credential_registration_context_sha256
    )

    def expire_during_materialization_validation(plan: object) -> str:
        context = real_context_sha256(plan)  # type: ignore[arg-type]
        now[0] = 160.0
        return context

    monkeypatch.setattr(
        project_oauth_coding_task_credentials,
        "credential_registration_context_sha256",
        expire_during_materialization_validation,
    )

    with pytest.raises(
        CredentialMaterializerUnavailable,
        match="operation deadline exceeded",
    ):
        controller.materialize_and_persist_initial_generation(
            absolute_work_deadline_monotonic=160.0,
        )

    assert backend.observed_replace_deadlines == [None, 160.0, 160.0]
    assert controller.state is ProjectOAuthCodingTaskCredentialState.UNCERTAIN
    assert backend.locked is False


def test_each_stopped_attempt_is_registered_and_persisted_exactly_once() -> None:
    initial_refresh = b"synthetic-claude-refresh-token-initial"
    immediate_refresh = b"synthetic-claude-refresh-token-immediate"
    attempt_1_refresh = b"synthetic-claude-refresh-token-attempt-1"
    attempt_2_refresh = b"synthetic-claude-refresh-token-attempt-2"
    _backend, store = _enrolled_store(
        AgentProvider.CLAUDE_CODE,
        initial_refresh,
    )
    runner = _QueuedReusableOAuthRunner(
        scanner_batches=(
            _claude_scanned_values("initial", initial_refresh),
            _claude_scanned_values("immediate", immediate_refresh),
            _claude_scanned_values("attempt-1", attempt_1_refresh),
            _claude_scanned_values("attempt-2", attempt_2_refresh),
        ),
        exported_payloads=(
            immediate_refresh,
            attempt_1_refresh,
            attempt_2_refresh,
        ),
    )
    controller = _controller(
        provider=AgentProvider.CLAUDE_CODE,
        store=store,
        runner=runner,
    )
    controller.materialize_and_persist_initial_generation(timeout_seconds=30.0)
    observation = CredentialRotationObservationPoint(
        agent_processes_stopped=True,
        agent_phase_seal_started=False,
    )

    attempt_1 = controller.register_and_persist_attempt_rotation(
        attempt_id="attempt-1",
        observation_point=observation,
        timeout_seconds=10.0,
    )
    duplicate_attempt_1 = controller.register_and_persist_attempt_rotation(
        attempt_id="attempt-1",
        observation_point=observation,
        timeout_seconds=10.0,
    )
    attempt_2 = controller.register_and_persist_attempt_rotation(
        attempt_id="attempt-2",
        observation_point=observation,
        timeout_seconds=10.0,
    )

    assert (
        attempt_1.registration_record.secret_registration.generation_id
        == "attempt-1:oauth-rotation"
    )
    assert (
        attempt_2.registration_record.secret_registration.generation_id
        == "attempt-2:oauth-rotation"
    )
    assert (
        attempt_1.registration_record.secret_registration.generation
        is CredentialSecretGeneration.OAUTH_ROTATION
    )
    assert attempt_1.registration_record.after_agent_process_stop is True
    assert attempt_1.registration_record.before_agent_phase_seal is True
    assert attempt_1.writeback_commit.generation == 3
    assert attempt_1.writeback_commit.rotation_writeback_completed is True
    assert attempt_2.writeback_commit.generation == 4
    assert duplicate_attempt_1 is attempt_1
    assert controller.persisted_generation == 4
    assert runner.calls.count("export") == 3
    assert all(owner == bytearray() for owner in runner.exported_payload_owners)

    release = controller.release_after_materialization_destroyed(
        destruction_proven=True,
    )
    assert release.generation == 4
    reused = store.acquire(AgentProvider.CLAUDE_CODE)
    final_payload = reused.take_materialization_payload()
    assert bytes(final_payload) == attempt_2_refresh
    final_payload.clear()
    reused.abandon()


def test_learning_capture_rotation_exports_from_the_active_phase_container() -> None:
    initial_refresh = b"synthetic-claude-refresh-token-initial"
    immediate_refresh = b"synthetic-claude-refresh-token-immediate"
    diagnostic_refresh = b"synthetic-claude-refresh-token-diagnostic"
    capture_refresh = b"synthetic-claude-refresh-token-capture"
    _backend, store = _enrolled_store(
        AgentProvider.CLAUDE_CODE,
        initial_refresh,
    )
    runner = _QueuedReusableOAuthRunner(
        scanner_batches=(
            _claude_scanned_values("initial", initial_refresh),
            _claude_scanned_values("immediate", immediate_refresh),
            _claude_scanned_values("diagnostic", diagnostic_refresh),
            _claude_scanned_values("capture", capture_refresh),
        ),
        exported_payloads=(
            immediate_refresh,
            diagnostic_refresh,
            capture_refresh,
        ),
    )
    controller = _controller(
        provider=AgentProvider.CLAUDE_CODE,
        store=store,
        runner=runner,
    )
    controller.materialize_and_persist_initial_generation(timeout_seconds=30.0)
    observation = CredentialRotationObservationPoint(
        agent_processes_stopped=True,
        agent_phase_seal_started=False,
    )
    controller.register_and_persist_attempt_rotation(
        attempt_id="diagnostic-1",
        observation_point=observation,
        timeout_seconds=10.0,
    )
    capture_target = ContainerCredentialStoreTarget(
        agent_container_id="d" * 64,
        gateway_identity=_plan(AgentProvider.CLAUDE_CODE).gateway_identity,
    )

    controller.register_and_persist_attempt_rotation(
        attempt_id="capture-1",
        observation_point=observation,
        timeout_seconds=10.0,
        active_target=capture_target,
    )

    assert runner.observed_export_target_ids == [
        CONTAINER_ID,
        CONTAINER_ID,
        "d" * 64,
    ]
    controller.release_after_materialization_destroyed(destruction_proven=True)


def test_controller_materializes_and_rotates_with_provider_granted_scopes() -> None:
    initial_refresh = b"synthetic-claude-refresh-token-scope-initial"
    rotated_refresh = b"synthetic-claude-refresh-token-scope-rotated"
    initial_granted_scopes = ("user:inference",)
    rotated_granted_scopes = ("user:file_upload", "user:inference")
    backend = _FakeKeychainBackend()
    store = ProjectOAuthKeychainStore(
        backend=backend,
        lease_token_factory=lambda: "a" * 64,
    )
    store.enroll_claude(
        ClaudeProjectOAuthEnrollment(
            refresh_token=bytearray(initial_refresh),
            granted_scopes=initial_granted_scopes,
        )
    )
    runner = _QueuedReusableOAuthRunner(
        scanner_batches=(
            _claude_scanned_values("initial", initial_refresh),
            _claude_scanned_values("rotated", rotated_refresh),
        ),
        exported_payloads=(rotated_refresh,),
        exported_granted_scopes=(tuple(reversed(rotated_granted_scopes)),),
    )
    controller = _controller(
        provider=AgentProvider.CLAUDE_CODE,
        store=store,
        runner=runner,
    )

    controller.materialize_and_persist_initial_generation(timeout_seconds=30.0)

    assert runner.materialized_granted_scopes == initial_granted_scopes
    release = controller.release_after_materialization_destroyed(
        destruction_proven=True,
    )
    assert release.generation == 2
    reused = store.acquire(AgentProvider.CLAUDE_CODE)
    assert reused.claude_granted_scopes == rotated_granted_scopes
    payload = reused.take_materialization_payload()
    assert payload == rotated_refresh
    payload.clear()
    reused.abandon()


def test_initial_writeback_failure_clears_owners_and_terminates_uncertain() -> None:
    initial_refresh = b"synthetic-claude-refresh-token-initial"
    current_refresh = b"synthetic-claude-refresh-token-current"
    backend, store = _enrolled_store(
        AgentProvider.CLAUDE_CODE,
        initial_refresh,
    )
    backend.failing_replaces.add(2)
    runner = _QueuedReusableOAuthRunner(
        scanner_batches=(
            _claude_scanned_values("initial", initial_refresh),
            _claude_scanned_values("current", current_refresh),
        ),
        exported_payloads=(current_refresh,),
    )
    controller = _controller(
        provider=AgentProvider.CLAUDE_CODE,
        store=store,
        runner=runner,
    )

    with pytest.raises(
        ProjectOAuthKeychainStoreFailed,
        match=r"\Arotation_writeback_failed\Z",
    ):
        controller.materialize_and_persist_initial_generation(
            timeout_seconds=30.0,
        )

    assert controller.state is ProjectOAuthCodingTaskCredentialState.UNCERTAIN
    assert (
        controller.initial_materialization_phase
        is ProjectOAuthInitialMaterializationPhase.KEYCHAIN_WRITEBACK
    )
    assert backend.locked is False
    assert all(owner == bytearray() for owner in runner.materialized_payload_owners)
    assert all(owner == bytearray() for owner in runner.exported_payload_owners)
    with pytest.raises(
        ProjectOAuthCodingTaskCredentialControllerFailed,
        match=r"\Acredential_state_uncertain\Z",
    ):
        controller.materialize_and_persist_initial_generation(
            timeout_seconds=30.0,
        )
    with pytest.raises(
        ProjectOAuthKeychainStoreFailed,
        match=r"\Acredential_state_uncertain\Z",
    ):
        store.require_ready(AgentProvider.CLAUDE_CODE)


@pytest.mark.parametrize(
    ("failure", "expected_phase"),
    (
        (
            OfficialOAuthDockerTransportFailed(
                OfficialOAuthDockerFailureKind.CREDENTIAL_STORE_PREPARATION_FAILED
            ),
            ProjectOAuthInitialMaterializationPhase.STORE_PREPARE,
        ),
        (
            OfficialOAuthDockerTransportFailed(
                OfficialOAuthDockerFailureKind.OFFICIAL_LOGIN_COMPLETION_FAILED,
                operator_diagnostic_kind=(
                    OfficialOAuthOperatorDiagnosticKind.PROVIDER_PROCESS_NONZERO
                ),
            ),
            ProjectOAuthInitialMaterializationPhase.PROVIDER_REFRESH_PROCESS,
        ),
        (
            OfficialOAuthDockerTransportFailed(
                OfficialOAuthDockerFailureKind.OFFICIAL_LOGIN_COMPLETION_FAILED,
                operator_diagnostic_kind=(
                    OfficialOAuthOperatorDiagnosticKind.POST_LOGIN_PROCESS_QUIESCENCE_FAILED
                ),
            ),
            ProjectOAuthInitialMaterializationPhase.PROVIDER_PROCESS_QUIESCENCE,
        ),
        (
            OfficialOAuthDockerTransportFailed(
                OfficialOAuthDockerFailureKind.CREDENTIAL_SCAN_FAILED,
                operator_diagnostic_kind=(
                    OfficialOAuthOperatorDiagnosticKind.CREDENTIAL_SCANNER_PROCESS_NONZERO
                ),
            ),
            ProjectOAuthInitialMaterializationPhase.CREDENTIAL_SCAN,
        ),
        (
            OfficialOAuthDockerTransportFailed(
                OfficialOAuthDockerFailureKind.STABLE_SNAPSHOT_EXPORT_FAILED
            ),
            ProjectOAuthInitialMaterializationPhase.ROTATION_EXPORT,
        ),
    ),
)
def test_transport_failures_map_to_the_fixed_initial_materialization_phase(
    failure: OfficialOAuthDockerTransportFailed,
    expected_phase: ProjectOAuthInitialMaterializationPhase,
) -> None:
    assert (
        project_oauth_coding_task_credentials._initial_phase_for_transport_failure(failure)
        is expected_phase
    )


def test_unproven_container_destruction_terminates_uncertain_instead_of_ready() -> None:
    initial_refresh = b"synthetic-claude-refresh-token-initial"
    current_refresh = b"synthetic-claude-refresh-token-current"
    backend, store = _enrolled_store(
        AgentProvider.CLAUDE_CODE,
        initial_refresh,
    )
    controller = _controller(
        provider=AgentProvider.CLAUDE_CODE,
        store=store,
        runner=_QueuedReusableOAuthRunner(
            scanner_batches=(
                _claude_scanned_values("initial", initial_refresh),
                _claude_scanned_values("current", current_refresh),
            ),
            exported_payloads=(current_refresh,),
        ),
    )
    controller.materialize_and_persist_initial_generation(timeout_seconds=30.0)

    with pytest.raises(
        ProjectOAuthKeychainStoreFailed,
        match=r"\Arotation_writeback_failed\Z",
    ):
        controller.release_after_materialization_destroyed(
            destruction_proven=False,
        )

    assert controller.state is ProjectOAuthCodingTaskCredentialState.UNCERTAIN
    assert backend.locked is False
    with pytest.raises(
        ProjectOAuthKeychainStoreFailed,
        match=r"\Acredential_state_uncertain\Z",
    ):
        store.require_ready(AgentProvider.CLAUDE_CODE)


def test_materialization_failure_clears_the_single_source_owner_and_abandons() -> None:
    initial_auth_json = _codex_auth_json("0001")
    _backend, store = _enrolled_store(
        AgentProvider.CODEX,
        initial_auth_json,
    )
    runner = _QueuedReusableOAuthRunner(
        scanner_batches=(),
        exported_payloads=(),
        materialization_returncode=78,
    )
    controller = _controller(
        provider=AgentProvider.CODEX,
        store=store,
        runner=runner,
    )

    with pytest.raises(OfficialOAuthDockerTransportFailed) as raised:
        controller.materialize_and_persist_initial_generation(
            timeout_seconds=30.0,
        )
    assert raised.value.kind is OfficialOAuthDockerFailureKind.UNEXPECTED_INTERNAL_FAILURE

    assert runner.calls == ["prepare", "materialize_codex", "stop"]
    assert runner.materialized_payloads == [initial_auth_json]
    assert all(owner == bytearray() for owner in runner.materialized_payload_owners)
    assert controller.state is ProjectOAuthCodingTaskCredentialState.UNCERTAIN
    with pytest.raises(
        ProjectOAuthKeychainStoreFailed,
        match=r"\Acredential_state_uncertain\Z",
    ):
        store.require_ready(AgentProvider.CODEX)


def test_controller_rejects_a_forged_materialization_profile_and_abandons() -> None:
    backend, store = _enrolled_store(
        AgentProvider.CLAUDE_CODE,
        b"synthetic-claude-refresh-token-forged-profile",
    )
    forged_plan = replace(
        _plan(AgentProvider.CLAUDE_CODE),
        profile_content_sha256="f" * 64,
    )

    with pytest.raises(ValueError, match="exact project OAuth profile"):
        ProjectOAuthCodingTaskCredentialController(
            lease=store.acquire(AgentProvider.CLAUDE_CODE),
            plan=forged_plan,
            transport=SubprocessDockerReusableOAuthTransport(
                docker_executable=DOCKER,
                process_runner=_QueuedReusableOAuthRunner(
                    scanner_batches=(),
                    exported_payloads=(),
                ),
                monotonic_clock=lambda: 100.0,
            ),
            secret_registrar=CredentialSecretRegistrar(
                RejectingExactValueRunRecordSecretFilter().credential_secret_registry_capability(),
                registration_context_sha256=(credential_registration_context_sha256(forged_plan)),
            ),
        )

    assert backend.locked is False
    with pytest.raises(
        ProjectOAuthKeychainStoreFailed,
        match=r"\Acredential_state_uncertain\Z",
    ):
        store.require_ready(AgentProvider.CLAUDE_CODE)


def test_attempt_registration_failure_clears_export_owners_and_abandons() -> None:
    initial_refresh = b"synthetic-claude-refresh-token-initial"
    immediate_refresh = b"synthetic-claude-refresh-token-immediate"
    attempt_refresh = b"synthetic-claude-refresh-token-attempt"
    _backend, store = _enrolled_store(
        AgentProvider.CLAUDE_CODE,
        initial_refresh,
    )
    runner = _QueuedReusableOAuthRunner(
        scanner_batches=(
            _claude_scanned_values("initial", initial_refresh),
            _claude_scanned_values("immediate", immediate_refresh),
            _claude_scanned_values("attempt", attempt_refresh),
        ),
        exported_payloads=(immediate_refresh, attempt_refresh),
    )
    controller = _controller(
        provider=AgentProvider.CLAUDE_CODE,
        store=store,
        runner=runner,
        secret_filter=_FailingSecretFilter(fail_on_registration=3),
    )
    controller.materialize_and_persist_initial_generation(timeout_seconds=30.0)

    with pytest.raises(SecretRegistrationFailed):
        controller.register_and_persist_attempt_rotation(
            attempt_id="attempt-1",
            observation_point=CredentialRotationObservationPoint(
                agent_processes_stopped=True,
                agent_phase_seal_started=False,
            ),
            timeout_seconds=10.0,
        )

    assert controller.state is ProjectOAuthCodingTaskCredentialState.UNCERTAIN
    assert controller.persisted_generation == 2
    assert len(runner.exported_payload_owners) == 2
    assert all(owner == bytearray() for owner in runner.exported_payload_owners)
    with pytest.raises(
        ProjectOAuthKeychainStoreFailed,
        match=r"\Acredential_state_uncertain\Z",
    ):
        store.require_ready(AgentProvider.CLAUDE_CODE)


def test_operational_clock_failure_after_acquire_abandons_instead_of_leaking_lease() -> None:
    initial_refresh = b"synthetic-claude-refresh-token-initial"
    backend, store = _enrolled_store(
        AgentProvider.CLAUDE_CODE,
        initial_refresh,
    )
    controller = _controller(
        provider=AgentProvider.CLAUDE_CODE,
        store=store,
        runner=_QueuedReusableOAuthRunner(
            scanner_batches=(),
            exported_payloads=(),
        ),
        monotonic_clock=lambda: float("nan"),
    )

    with pytest.raises(ValueError, match="monotonic clock"):
        controller.materialize_and_persist_initial_generation(
            timeout_seconds=30.0,
        )

    assert controller.state is ProjectOAuthCodingTaskCredentialState.UNCERTAIN
    assert backend.locked is False
    with pytest.raises(
        ProjectOAuthKeychainStoreFailed,
        match=r"\Acredential_state_uncertain\Z",
    ):
        store.require_ready(AgentProvider.CLAUDE_CODE)


def _enrolled_store(
    provider: AgentProvider,
    credential: bytes,
) -> tuple[_FakeKeychainBackend, ProjectOAuthKeychainStore]:
    backend = _FakeKeychainBackend()
    store = ProjectOAuthKeychainStore(
        backend=backend,
        lease_token_factory=lambda: "a" * 64,
    )
    if provider is AgentProvider.CLAUDE_CODE:
        store.enroll_claude(
            ClaudeProjectOAuthEnrollment(
                refresh_token=bytearray(credential),
                granted_scopes=CLAUDE_SUBSCRIPTION_SCOPES,
            )
        )
    else:
        store.enroll_codex(CodexProjectOAuthEnrollment(auth_json=bytearray(credential)))
    return backend, store


def _controller(
    *,
    provider: AgentProvider,
    store: ProjectOAuthKeychainStore,
    runner: _QueuedReusableOAuthRunner,
    secret_filter: RejectingExactValueRunRecordSecretFilter | None = None,
    monotonic_clock: Callable[[], float] = lambda: 100.0,
) -> ProjectOAuthCodingTaskCredentialController:
    plan = _plan(provider)
    selected_filter = secret_filter or RejectingExactValueRunRecordSecretFilter()
    return ProjectOAuthCodingTaskCredentialController(
        lease=store.acquire(provider),
        plan=plan,
        transport=SubprocessDockerReusableOAuthTransport(
            docker_executable=DOCKER,
            process_runner=runner,
            monotonic_clock=lambda: 100.0,
        ),
        secret_registrar=CredentialSecretRegistrar(
            selected_filter.credential_secret_registry_capability(),
            registration_context_sha256=credential_registration_context_sha256(plan),
        ),
        monotonic_clock=monotonic_clock,
    )


def _plan(provider: AgentProvider):
    profile = build_project_oauth_materialization_profile(provider)
    identity = CodingTaskGatewayIdentity(
        identity_id=f"gateway-{provider.value}",
        coding_task_id="task-1",
        provider=provider,
    )
    target = ContainerCredentialStoreTarget(
        agent_container_id=CONTAINER_ID,
        gateway_identity=identity,
    )
    return build_provider_credential_plan(
        identity=identity,
        target=target,
        profile_contract_id=profile.profile_contract_id,
        profile_content_sha256=profile.profile_content_sha256,
        requested_scopes=profile.requested_scopes,
        bootstrap_method=CredentialBootstrapMethod.APPROVED_PROJECT_OAUTH_SOURCE,
    )


def _codex_auth_json(generation: str) -> bytes:
    return (
        b"{\n"
        b'  "tokens": {'
        + f'"refresh_token":"synthetic-refresh-token-{generation}01",'.encode()
        + f'"id_token":"synthetic-id-token-{generation}000001",'.encode()
        + f'"access_token":"synthetic-access-token-{generation}01",'.encode()
        + b'"account_id":"synthetic-account-01"},\n'
        + b'  "last_refresh": "2026-07-18T00:00:00Z",\n'
        + b'  "OPENAI_API_KEY": null,\n'
        + b'  "auth_mode": "chatgpt"\n'
        + b"}\n"
    )


def _codex_scanned_values(generation: str) -> tuple[bytes, ...]:
    return (
        f"synthetic-access-token-{generation}01".encode(),
        f"synthetic-refresh-token-{generation}01".encode(),
        f"synthetic-id-token-{generation}000001".encode(),
        b"synthetic-account-01",
    )


def _claude_scanned_values(label: str, refresh_token: bytes) -> tuple[bytes, ...]:
    return (
        f"synthetic-claude-access-token-{label}".encode(),
        refresh_token,
    )


def _claude_credentials_json(
    *,
    access_token: bytes,
    refresh_token: bytes,
    granted_scopes: tuple[str, ...] = CLAUDE_SUBSCRIPTION_SCOPES,
) -> bytes:
    scopes = ",".join(f'"{scope}"' for scope in granted_scopes)
    return (
        b'{"claudeAiOauth":{"accessToken":"'
        + access_token
        + b'","expiresAt":1800000000000,"refreshToken":"'
        + refresh_token
        + b'","scopes":['
        + scopes.encode("ascii")
        + b"]}}"
    )


def _wire(values: tuple[bytes, ...]) -> bytes:
    result = bytearray(SECRET_WIRE_HEADER)
    result.extend(struct.pack(">H", len(values)))
    for value in values:
        result.extend(struct.pack(">I", len(value)))
        result.extend(value)
    return bytes(result)


def _capture(
    *,
    returncode: int = 0,
    stdout: bytes = b"",
    stderr: bytes = b"",
) -> DockerOAuthProcessCapture:
    return DockerOAuthProcessCapture(
        returncode=returncode,
        stdout=bytearray(stdout),
        stderr=bytearray(stderr),
        process_reaped=True,
    )
