from __future__ import annotations

from types import SimpleNamespace

import pytest

from agent_memory_lab.authentication import AgentProvider
from agent_memory_lab.authentication.project_oauth_keychain_store import (
    ProjectOAuthKeychainState,
    ProjectOAuthKeychainStoreFailed,
)
from agent_memory_lab.implementations.authentication.project_oauth_coding_task_credentials import (
    ProjectOAuthCodingTaskCredentialState,
)
from agent_memory_lab.implementations.authentication.project_oauth_initial_materialization import (
    ProjectOAuthInitialMaterializationPhase,
)
from agent_memory_lab.implementations.authentication.project_oauth_source_runtime import (
    build_project_oauth_source_runtime_configuration,
)
from agent_memory_lab.implementations.execution.official_oauth import (
    SubprocessDockerReusableOAuthTransport,
)
from tests.feasibility.test_provider_native_hook_production_oauth_bridge import (
    _BootstrapGateway,
)
from tests.unit.test_project_oauth_coding_task_credentials import (
    DOCKER,
    _enrolled_store,
    _QueuedReusableOAuthRunner,
)
from tools.feasibility_checks._support.isolated_docker_client import (
    IsolatedDockerClient,
)
from tools.feasibility_checks.container_execution_hook_init_only.live_runner import (
    HookImplementationStrategy,
    HookLiveProvider,
)
from tools.feasibility_checks.container_execution_hook_init_only.production_topology import (
    CredentialFreeProductionHookProviderRuntime,
    ProductionProjectOAuthSourceBootstrap,
    ProductionProjectOAuthSourceRecord,
)


def _source_runtime(tmp_path):
    return build_project_oauth_source_runtime_configuration(
        helper_executable=tmp_path / "agent-memory-lab-oauth-keychain",
        helper_content_sha256="f" * 64,
        lock_root=tmp_path / "locks",
    )


def test_h2_project_source_reads_ready_materializes_and_immediately_writes_back(
    tmp_path,
) -> None:
    events: list[str] = []
    initial_refresh = b"synthetic-h2-refresh-token-initial"
    current_refresh = b"synthetic-h2-refresh-token-current"
    backend, store = _enrolled_store(
        AgentProvider.CLAUDE_CODE,
        initial_refresh,
    )
    runner = _QueuedReusableOAuthRunner(
        scanner_batches=(
            (b"synthetic-h2-access-token-initial", initial_refresh),
            (b"synthetic-h2-access-token-current", current_refresh),
        ),
        exported_payloads=(current_refresh,),
    )
    source = ProductionProjectOAuthSourceBootstrap(
        project_store=store,
        source_runtime_configuration=_source_runtime(tmp_path),
        transport_factory=lambda _docker: SubprocessDockerReusableOAuthTransport(
            docker_executable=DOCKER,
            process_runner=runner,
            monotonic_clock=lambda: 100.0,
        ),
    )

    assert source.bootstrap_official_user_assisted(
        provider=HookLiveProvider.CLAUDE,
        agent_container_id="c" * 64,
        agent_container_name="agent",
        gateway_runtime=_BootstrapGateway(AgentProvider.CLAUDE_CODE, events),  # type: ignore[arg-type]
        docker=IsolatedDockerClient(tmp_path / "docker"),
    )

    assert events == ["gateway-open", "gateway-close"]
    assert type(source.record) is ProductionProjectOAuthSourceRecord
    assert source.record is not None
    assert source.record.readiness.ready is True
    assert source.record.credential.project_credential_source_read is True
    assert source.record.credential.ambient_provider_credential_source_read is False
    assert source.record.credential.host_credential_source_mounted is False
    assert source.record.initial_materialization.initial_writeback_commit.generation == 2
    assert source._controller is not None
    assert source._controller.state is ProjectOAuthCodingTaskCredentialState.ACTIVE
    assert runner.observed_deadlines == [source.record.activation.work_deadline_monotonic] * 5
    assert backend.locked is True
    source.abandon()


def test_h2_project_source_retains_the_complete_runtime_bound_lifecycle(
    tmp_path,
) -> None:
    initial_refresh = b"synthetic-h2-lifecycle-refresh-initial"
    immediate_refresh = b"synthetic-h2-lifecycle-refresh-immediate"
    cli_refresh = b"synthetic-h2-lifecycle-refresh-cli"
    long_lived_refresh = b"synthetic-h2-lifecycle-refresh-long-lived"
    _backend, store = _enrolled_store(
        AgentProvider.CLAUDE_CODE,
        initial_refresh,
    )
    runner = _QueuedReusableOAuthRunner(
        scanner_batches=(
            (b"synthetic-h2-lifecycle-access-initial", initial_refresh),
            (b"synthetic-h2-lifecycle-access-immediate", immediate_refresh),
            (b"synthetic-h2-lifecycle-access-cli", cli_refresh),
            (
                b"synthetic-h2-lifecycle-access-long-lived",
                long_lived_refresh,
            ),
        ),
        exported_payloads=(
            immediate_refresh,
            cli_refresh,
            long_lived_refresh,
        ),
    )
    source_runtime = _source_runtime(tmp_path)
    source = ProductionProjectOAuthSourceBootstrap(
        project_store=store,
        source_runtime_configuration=source_runtime,
        transport_factory=lambda _docker: SubprocessDockerReusableOAuthTransport(
            docker_executable=DOCKER,
            process_runner=runner,
            monotonic_clock=lambda: 100.0,
        ),
    )
    assert source.bootstrap_official_user_assisted(
        provider=HookLiveProvider.CLAUDE,
        agent_container_id="c" * 64,
        agent_container_name="agent",
        gateway_runtime=_BootstrapGateway(  # type: ignore[arg-type]
            AgentProvider.CLAUDE_CODE,
            [],
            coding_task_id="h2-claude-hook-probe",
        ),
        docker=IsolatedDockerClient(tmp_path / "docker"),
    )
    for strategy in HookImplementationStrategy:
        assert source.persist_attempt_rotation(
            attempt_id=f"h2-claude-{strategy.value}-attempt",
            timeout_seconds=10.0,
        )
    assert source.release_after_container_destruction(destruction_proven=True)

    evidence = source.lifecycle_evidence()

    assert evidence.source_runtime_profile_contract_id == (source_runtime.profile.contract_id)
    assert evidence.source_runtime_profile_content_sha256 == (source_runtime.profile.content_sha256)
    assert evidence.readiness_state == "READY"
    assert evidence.initial_writeback_generation == 2
    assert tuple(item.generation for item in evidence.attempt_writebacks) == (3, 4)
    assert evidence.release_state == "READY"
    assert evidence.release_generation == 4
    assert evidence.materialization_destruction_proven is True
    assert evidence.canonical_evidence_sha256 == (
        source.lifecycle_evidence().canonical_evidence_sha256
    )


def test_h2_lifecycle_uses_the_ready_generation_actually_acquired_after_preflight(
    tmp_path,
) -> None:
    initial_refresh = b"synthetic-h2-race-refresh-initial"
    intervening_refresh = b"synthetic-h2-race-refresh-intervening"
    immediate_refresh = b"synthetic-h2-race-refresh-immediate"
    cli_refresh = b"synthetic-h2-race-refresh-cli"
    long_lived_refresh = b"synthetic-h2-race-refresh-long-lived"
    _backend, store = _enrolled_store(
        AgentProvider.CLAUDE_CODE,
        initial_refresh,
    )
    original_require_ready = store.require_ready
    advisory_receipts = []

    def require_ready_then_complete_intervening_lifecycle(provider):
        receipt = original_require_ready(provider)
        advisory_receipts.append(receipt)
        lease = store.acquire(provider)
        payload = lease.take_materialization_payload()
        payload[:] = intervening_refresh
        lease.commit_rotation(
            payload,
            claude_granted_scopes=lease.claude_granted_scopes,
        )
        lease.release_after_materialization_destroyed(destruction_proven=True)
        return receipt

    store.require_ready = require_ready_then_complete_intervening_lifecycle  # type: ignore[method-assign]
    runner = _QueuedReusableOAuthRunner(
        scanner_batches=(
            (b"synthetic-h2-race-access-initial", intervening_refresh),
            (b"synthetic-h2-race-access-immediate", immediate_refresh),
            (b"synthetic-h2-race-access-cli", cli_refresh),
            (b"synthetic-h2-race-access-long-lived", long_lived_refresh),
        ),
        exported_payloads=(
            immediate_refresh,
            cli_refresh,
            long_lived_refresh,
        ),
    )
    source = ProductionProjectOAuthSourceBootstrap(
        project_store=store,
        source_runtime_configuration=_source_runtime(tmp_path),
        transport_factory=lambda _docker: SubprocessDockerReusableOAuthTransport(
            docker_executable=DOCKER,
            process_runner=runner,
            monotonic_clock=lambda: 100.0,
        ),
    )
    assert source.bootstrap_official_user_assisted(
        provider=HookLiveProvider.CLAUDE,
        agent_container_id="c" * 64,
        agent_container_name="agent",
        gateway_runtime=_BootstrapGateway(  # type: ignore[arg-type]
            AgentProvider.CLAUDE_CODE,
            [],
            coding_task_id="h2-claude-hook-probe",
        ),
        docker=IsolatedDockerClient(tmp_path / "docker"),
    )
    for strategy in HookImplementationStrategy:
        assert source.persist_attempt_rotation(
            attempt_id=f"h2-claude-{strategy.value}-attempt",
            timeout_seconds=10.0,
        )
    assert source.release_after_container_destruction(destruction_proven=True)

    evidence = source.lifecycle_evidence()

    assert len(advisory_receipts) == 1
    assert advisory_receipts[0].generation == 1
    assert evidence.readiness_generation == 2
    assert evidence.initial_writeback_generation == 3
    assert tuple(item.generation for item in evidence.attempt_writebacks) == (4, 5)
    assert evidence.release_generation == 5


def test_h2_project_source_gateway_close_failure_abandons_to_uncertain(
    tmp_path,
) -> None:
    initial_refresh = b"synthetic-h2-close-failure-refresh-token"
    _backend, store = _enrolled_store(
        AgentProvider.CLAUDE_CODE,
        initial_refresh,
    )
    runner = _QueuedReusableOAuthRunner(
        scanner_batches=(
            (b"synthetic-h2-close-failure-access-initial", initial_refresh),
            (b"synthetic-h2-close-failure-access-current", initial_refresh),
        ),
        exported_payloads=(initial_refresh,),
    )

    class CloseFails(_BootstrapGateway):
        def close_oauth_bootstrap(self):
            raise RuntimeError("synthetic close failure")

    source = ProductionProjectOAuthSourceBootstrap(
        project_store=store,
        source_runtime_configuration=_source_runtime(tmp_path),
        transport_factory=lambda _docker: SubprocessDockerReusableOAuthTransport(
            docker_executable=DOCKER,
            process_runner=runner,
            monotonic_clock=lambda: 100.0,
        ),
    )

    with pytest.raises(RuntimeError, match="synthetic close failure"):
        source.bootstrap_official_user_assisted(
            provider=HookLiveProvider.CLAUDE,
            agent_container_id="c" * 64,
            agent_container_name="agent",
            gateway_runtime=CloseFails(AgentProvider.CLAUDE_CODE, []),  # type: ignore[arg-type]
            docker=IsolatedDockerClient(tmp_path / "docker"),
        )

    with pytest.raises(
        ProjectOAuthKeychainStoreFailed,
        match=r"\Acredential_state_uncertain\Z",
    ):
        store.require_ready(AgentProvider.CLAUDE_CODE)


def test_h2_project_source_retains_fixed_initial_materialization_failure_phase(
    tmp_path,
) -> None:
    initial_refresh = b"synthetic-h2-materialization-failure-refresh-token"
    _backend, store = _enrolled_store(
        AgentProvider.CLAUDE_CODE,
        initial_refresh,
    )
    source = ProductionProjectOAuthSourceBootstrap(
        project_store=store,
        source_runtime_configuration=_source_runtime(tmp_path),
        transport_factory=lambda _docker: SubprocessDockerReusableOAuthTransport(
            docker_executable=DOCKER,
            process_runner=_QueuedReusableOAuthRunner(
                scanner_batches=(),
                exported_payloads=(),
            ),
            monotonic_clock=lambda: 100.0,
        ),
    )

    with pytest.raises(BaseException):
        source.bootstrap_official_user_assisted(
            provider=HookLiveProvider.CLAUDE,
            agent_container_id="c" * 64,
            agent_container_name="agent",
            gateway_runtime=_BootstrapGateway(AgentProvider.CLAUDE_CODE, []),  # type: ignore[arg-type]
            docker=IsolatedDockerClient(tmp_path / "docker"),
        )

    assert (
        source.failure_phase
        is ProjectOAuthInitialMaterializationPhase.CREDENTIAL_SCAN
    )


def test_h2_project_source_mismatched_close_abandons_to_uncertain(
    tmp_path,
) -> None:
    initial_refresh = b"synthetic-h2-mismatch-refresh-token"
    _backend, store = _enrolled_store(
        AgentProvider.CLAUDE_CODE,
        initial_refresh,
    )
    runner = _QueuedReusableOAuthRunner(
        scanner_batches=(
            (b"synthetic-h2-mismatch-access-initial", initial_refresh),
            (b"synthetic-h2-mismatch-access-current", initial_refresh),
        ),
        exported_payloads=(initial_refresh,),
    )

    class CloseMismatches(_BootstrapGateway):
        def close_oauth_bootstrap(self):
            return object()

    source = ProductionProjectOAuthSourceBootstrap(
        project_store=store,
        source_runtime_configuration=_source_runtime(tmp_path),
        transport_factory=lambda _docker: SubprocessDockerReusableOAuthTransport(
            docker_executable=DOCKER,
            process_runner=runner,
            monotonic_clock=lambda: 100.0,
        ),
    )

    assert (
        source.bootstrap_official_user_assisted(
            provider=HookLiveProvider.CLAUDE,
            agent_container_id="c" * 64,
            agent_container_name="agent",
            gateway_runtime=CloseMismatches(AgentProvider.CLAUDE_CODE, []),  # type: ignore[arg-type]
            docker=IsolatedDockerClient(tmp_path / "docker"),
        )
        is False
    )
    with pytest.raises(
        ProjectOAuthKeychainStoreFailed,
        match=r"\Acredential_state_uncertain\Z",
    ):
        store.require_ready(AgentProvider.CLAUDE_CODE)


def test_h2_close_orders_stop_rotation_drain_before_seal() -> None:
    events: list[str] = []
    source = object.__new__(ProductionProjectOAuthSourceBootstrap)
    source._record = None
    source.persist_attempt_rotation = lambda **_kwargs: (events.append("rotation") or True)

    class Transport:
        def stop_provider_processes(self, _remaining: float) -> int:
            events.append("stop")
            return 1

        def drain_provider_streams(self, _remaining: float) -> bool:
            events.append("drain")
            return True

        def observe_provider_process_count(self, _remaining: float) -> int:
            return 0

    class Gateway:
        def close_attempt(self, **callbacks):
            assert callbacks["stop_agent_processes"](10.0) == 1
            callbacks["drain_agent_process_streams"](10.0)
            callbacks["before_usage_seal"](10.0)
            events.append("seal")
            raise RuntimeError("stop after ordering proof")

    runtime = object.__new__(CredentialFreeProductionHookProviderRuntime)
    runtime._gateway_runtime = Gateway()
    runtime._active_process_transport = Transport()
    runtime._active_attempt_id = "h2-claude-cli-resume-attempt"
    runtime._active_grant_id = "h2-claude-cli-resume-grant"
    runtime._active_strategy = HookImplementationStrategy.CLI_RESUME
    runtime._oauth_bootstrap = source
    runtime._clock = lambda: 100.0
    runtime._dispatch_start_by_strategy = {}
    runtime._sidecar_container_id = None

    with pytest.raises(RuntimeError, match="ordering proof"):
        runtime.close_strategy(
            HookImplementationStrategy.CLI_RESUME,
            before_usage_seal=lambda _remaining: True,
        )

    assert events == ["stop", "rotation", "drain", "seal"]


@pytest.mark.parametrize("agent_removed", (True, False))
def test_h2_source_releases_only_after_agent_container_removal_proof(
    tmp_path,
    agent_removed: bool,
) -> None:
    events: list[str] = []
    initial_refresh = b"synthetic-h2-release-refresh-initial"
    current_refresh = b"synthetic-h2-release-refresh-current"
    _backend, store = _enrolled_store(
        AgentProvider.CLAUDE_CODE,
        initial_refresh,
    )
    runner = _QueuedReusableOAuthRunner(
        scanner_batches=(
            (b"synthetic-h2-release-access-initial", initial_refresh),
            (b"synthetic-h2-release-access-current", current_refresh),
        ),
        exported_payloads=(current_refresh,),
    )
    source = ProductionProjectOAuthSourceBootstrap(
        project_store=store,
        source_runtime_configuration=_source_runtime(tmp_path),
        transport_factory=lambda _docker: SubprocessDockerReusableOAuthTransport(
            docker_executable=DOCKER,
            process_runner=runner,
            monotonic_clock=lambda: 100.0,
        ),
    )
    assert source.bootstrap_official_user_assisted(
        provider=HookLiveProvider.CLAUDE,
        agent_container_id="c" * 64,
        agent_container_name="agent",
        gateway_runtime=_BootstrapGateway(AgentProvider.CLAUDE_CODE, []),  # type: ignore[arg-type]
        docker=IsolatedDockerClient(tmp_path / "bootstrap-docker"),
    )
    original_release = source.release_after_container_destruction

    def record_release(*, destruction_proven: bool) -> bool:
        events.append(f"release:{destruction_proven}")
        return original_release(destruction_proven=destruction_proven)

    source.release_after_container_destruction = record_release

    class Docker:
        def force_remove_container(self, _container_id, **_kwargs) -> bool:
            events.append("remove-agent")
            return agent_removed

    runtime = object.__new__(CredentialFreeProductionHookProviderRuntime)
    runtime._closed = False
    runtime._oauth_bootstrap = source
    runtime._active_strategy = None
    runtime._active_attempt_id = None
    runtime._agent_creation_attempted = True
    runtime._agent_container_id = "c" * 64
    runtime._agent_container_name = "agent"
    runtime._sidecar_creation_attempted = False
    runtime._sidecar_container_id = None
    runtime._sidecar_container_name = "sidecar"
    runtime._agent_image_content_id = "sha256:" + "a" * 64
    runtime._scope = "scope"
    runtime._docker = Docker()
    runtime._gateway_runtime = None
    runtime._volumes = []
    runtime._temporary_directory = SimpleNamespace(cleanup=lambda: None)

    assert runtime.close_resources() is agent_removed
    assert events == ["remove-agent", f"release:{agent_removed}"]
    if agent_removed:
        ready = store.require_ready(AgentProvider.CLAUDE_CODE)
        assert ready.state is ProjectOAuthKeychainState.READY
    else:
        with pytest.raises(
            ProjectOAuthKeychainStoreFailed,
            match=r"\Acredential_state_uncertain\Z",
        ):
            store.require_ready(AgentProvider.CLAUDE_CODE)
