from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

from agent_memory_lab.authentication import (
    AgentProvider,
    CodingTaskGatewayIdentity,
    CredentialBootstrapEvidence,
    CredentialSecretGeneration,
    DestroyableCredentialSecretOwner,
    build_provider_credential_plan,
    credential_registration_context_sha256,
)
from agent_memory_lab.authentication.project_oauth_keychain_store import (
    ProjectOAuthKeychainStore,
)
from agent_memory_lab.implementations.authentication.project_oauth_enrollment import (
    ProjectOAuthEnrollmentFailed,
)
from agent_memory_lab.implementations.execution.official_oauth import (
    SubprocessDockerOAuthProcessRunner,
)
from agent_memory_lab.model_gateway.bootstrap import (
    GatewayBootstrapActivatedEvidence,
    GatewayBootstrapBinding,
    GatewayBootstrapCancellationEvidence,
    GatewayBootstrapCloseEvidence,
    GatewayBootstrapClosePartialEvidence,
    GatewayBootstrapDrainEvidence,
    GatewayBootstrapQuiescenceEvidence,
    GatewayBootstrapRevocationEvidence,
    GatewayBootstrapState,
)
from agent_memory_lab.model_gateway.policy import LimitEnforcementVerdict
from agent_memory_lab.model_gateway.runtime import GatewayBootstrapControlError
from tools.feasibility_checks._support.container_local_codex_official_oauth import (
    ContainerLocalCodexOfficialOAuthProcessRunner,
)
from tools.feasibility_checks._support.isolated_docker_client import IsolatedDockerClient
from tools.feasibility_checks.container_execution_hook_init_only import (
    production_topology,
)
from tools.feasibility_checks.container_execution_hook_init_only.live_runner import (
    HookLiveProvider,
)
from tools.feasibility_checks.container_execution_hook_init_only.production_topology import (
    ProductionOAuthBootstrapRecord,
    ProductionOfficialOAuthBootstrap,
    ProductionProjectOAuthEnrollmentBootstrap,
    ProjectOAuthEnrollmentBootstrapCloseOperation,
    ProjectOAuthEnrollmentBootstrapCloseStatus,
)


class _BootstrapGateway:
    def __init__(
        self,
        provider: AgentProvider,
        events: list[str],
        *,
        coding_task_id: str | None = None,
    ) -> None:
        self.gateway_bundle = SimpleNamespace(
            identity=CodingTaskGatewayIdentity(
                identity_id=f"{provider.value}-gateway",
                coding_task_id=(coding_task_id or f"{provider.value}-task"),
                provider=provider,
            )
        )
        self._events = events
        self._activation: GatewayBootstrapActivatedEvidence | None = None

    def open_oauth_bootstrap(self, *, bootstrap_id: str) -> GatewayBootstrapActivatedEvidence:
        self._events.append("gateway-open")
        identity = self.gateway_bundle.identity
        binding = GatewayBootstrapBinding(
            coding_task_id=identity.coding_task_id,
            gateway_identity_id=identity.identity_id,
            bootstrap_id=bootstrap_id,
        )
        work_started = time.monotonic()
        self._activation = GatewayBootstrapActivatedEvidence(
            binding=binding,
            policy_sha256="a" * 64,
            state=GatewayBootstrapState.BOOTSTRAP,
            oauth_surface_available=True,
            model_surface_available=False,
            work_timeout_seconds=300,
            work_started_monotonic=work_started,
            work_deadline_monotonic=work_started + 300.0,
        )
        return self._activation

    def remaining_oauth_bootstrap_work_seconds(self) -> float:
        return 299.0

    def close_oauth_bootstrap(
        self,
        *,
        parent_deadline_monotonic: float | None = None,
    ) -> GatewayBootstrapCloseEvidence:
        del parent_deadline_monotonic
        self._events.append("gateway-close")
        assert self._activation is not None
        binding = self._activation.binding
        return GatewayBootstrapCloseEvidence(
            binding=binding,
            policy_sha256=self._activation.policy_sha256,
            state_transitions=(
                GatewayBootstrapState.BOOTSTRAP,
                GatewayBootstrapState.BOOTSTRAP_REVOKING,
                GatewayBootstrapState.NONE,
            ),
            revocation=GatewayBootstrapRevocationEvidence(
                binding=binding,
                state=GatewayBootstrapState.BOOTSTRAP_REVOKING,
                oauth_new_requests_rejected=True,
                model_surface_available=False,
                oauth_active_request_count_at_revoke=0,
                oauth_cancellation_initiated_request_count=0,
            ),
            cancellation=GatewayBootstrapCancellationEvidence(
                binding=binding,
                oauth_cancelled_request_count=0,
                cancellation_complete=True,
            ),
            drain=GatewayBootstrapDrainEvidence(
                binding=binding,
                oauth_streams_drained=True,
            ),
            quiescence=GatewayBootstrapQuiescenceEvidence(
                binding=binding,
                oauth_active_request_count=0,
            ),
            oauth_received_request_count=0,
            oauth_provider_request_count=0,
            oauth_denied_request_count=0,
            oauth_request_limit_denied_count=0,
            oauth_concurrency_limit_denied_count=0,
            oauth_rate_limit_denied_count=0,
            maximum_observed_concurrent_oauth_provider_requests=0,
            maximum_observed_oauth_provider_requests_in_rate_window=0,
            request_limit_verdict=LimitEnforcementVerdict.WITHIN_DECLARED_POLICY,
            concurrency_limit_verdict=LimitEnforcementVerdict.WITHIN_DECLARED_POLICY,
            rate_limit_verdict=LimitEnforcementVerdict.WITHIN_DECLARED_POLICY,
            model_provider_request_count=0,
            close_timeout_seconds=5,
            close_started_monotonic=1.0,
            close_deadline_monotonic=6.0,
            close_ended_monotonic=2.0,
        )


@pytest.mark.parametrize(
    ("provider", "agent_provider"),
    (
        (HookLiveProvider.CLAUDE, AgentProvider.CLAUDE_CODE),
        (HookLiveProvider.CODEX, AgentProvider.CODEX),
    ),
)
def test_production_oauth_bootstrap_targets_only_opened_agent_tmpfs_and_always_closes(
    tmp_path,
    provider: HookLiveProvider,
    agent_provider: AgentProvider,
) -> None:
    events: list[str] = []
    gateway = _BootstrapGateway(agent_provider, events)
    agent_container_id = "b" * 64

    class Executor:
        def execute(self, *, target, arguments, timeout_seconds, secret_registrar):
            events.append("executor")
            assert target.agent_container_id == agent_container_id
            assert target.tmpfs_mount_root.as_posix() == "/credential-store"
            assert timeout_seconds == 299.0
            contract = captured_contracts[0]
            assert arguments == contract.official_cli_arguments
            plan = build_provider_credential_plan(
                identity=gateway.gateway_bundle.identity,
                target=target,
                profile_contract_id=contract.profile_contract_id,
                profile_content_sha256=contract.profile_content_sha256,
                requested_scopes=contract.requested_scopes,
                bootstrap_method=contract.bootstrap_method,
            )
            registration = secret_registrar.register(
                owner=DestroyableCredentialSecretOwner((bytearray(b"fixture-oauth-secret"),)),
                generation=CredentialSecretGeneration.INITIAL_BOOTSTRAP,
                generation_id=f"bootstrap-{target.gateway_identity.identity_id}",
            )
            assert (
                registration.registration_context_sha256
                == credential_registration_context_sha256(plan)
            )
            return CredentialBootstrapEvidence.registered(
                plan=plan,
                secret_registration=registration,
                credential_materialized_in_isolated_store=True,
                raw_process_output_persisted=False,
                bounded_secret_buffers_cleared=True,
                ambient_provider_credential_source_read=False,
                project_credential_source_read=True,
                host_credential_source_mounted=False,
                project_credential_source_persisted=True,
                raw_credential_values_persisted_in_run_artifacts=False,
            )

    captured_contracts = []

    def build_executor(contract, docker, interaction):
        events.append("executor-factory")
        assert isinstance(docker, IsolatedDockerClient)
        assert interaction is interaction_capability
        captured_contracts.append(contract)
        return Executor()

    interaction_capability = object()

    def build_interaction():
        events.append("system-ui-capability")
        return interaction_capability

    bootstrap = ProductionOfficialOAuthBootstrap(
        interaction_factory=build_interaction,
        executor_factory=build_executor,
    )
    docker = IsolatedDockerClient(tmp_path / "isolated-docker")

    assert (
        bootstrap.bootstrap_official_user_assisted(
            provider=provider,
            agent_container_id=agent_container_id,
            agent_container_name=f"{provider.value}-agent",
            gateway_runtime=gateway,  # type: ignore[arg-type]
            docker=docker,
        )
        is True
    )

    assert events == [
        "gateway-open",
        "system-ui-capability",
        "executor-factory",
        "executor",
        "gateway-close",
    ]
    assert type(bootstrap.record) is ProductionOAuthBootstrapRecord
    assert bootstrap.record is not None
    assert bootstrap.record.credential.agent_container_id == agent_container_id
    assert bootstrap.record.credential.ambient_provider_credential_source_read is False
    assert bootstrap.record.credential.project_credential_source_read is True
    assert bootstrap.record.credential.host_credential_source_mounted is False
    assert bootstrap.record.credential.project_credential_source_persisted is True
    assert bootstrap.record.credential.raw_credential_values_persisted_in_run_artifacts is False
    assert not hasattr(
        bootstrap.record.credential,
        "raw_credential_values_persisted",
    )


def test_production_oauth_bootstrap_closes_gateway_when_executor_fails(tmp_path) -> None:
    events: list[str] = []
    gateway = _BootstrapGateway(AgentProvider.CODEX, events)

    class FailingExecutor:
        def execute(self, **_arguments):
            events.append("executor")
            raise RuntimeError("fixture failure")

    bootstrap = ProductionOfficialOAuthBootstrap(
        interaction_factory=lambda: object(),
        executor_factory=lambda _contract, _docker, _interaction: FailingExecutor(),
    )

    with pytest.raises(RuntimeError, match="fixture failure"):
        bootstrap.bootstrap_official_user_assisted(
            provider=HookLiveProvider.CODEX,
            agent_container_id="c" * 64,
            agent_container_name="codex-agent",
            gateway_runtime=gateway,  # type: ignore[arg-type]
            docker=IsolatedDockerClient(tmp_path / "isolated-docker"),
        )

    assert events == ["gateway-open", "executor", "gateway-close"]
    assert bootstrap.record is None


class _CleanupOnlyProjectEnrollmentExecutor:
    def __init__(self, **_arguments: object) -> None:
        pass

    def enroll(
        self,
        *,
        destroy_credential_container,
        cleanup_timeout_seconds: float,
        **_arguments: object,
    ) -> object:
        if destroy_credential_container(cleanup_timeout_seconds) is not True:
            raise ProjectOAuthEnrollmentFailed(
                "project_oauth_enrollment_container_cleanup_unproven"
            )
        raise AssertionError("cleanup-only executor expected an unproven leg")


def _unused_project_store() -> ProjectOAuthKeychainStore:
    return ProjectOAuthKeychainStore(
        backend=SimpleNamespace(open_exclusive=lambda **_arguments: None),
    )


@pytest.mark.parametrize(
    ("provider", "agent_provider", "expected_runner_type"),
    (
        (
            HookLiveProvider.CLAUDE,
            AgentProvider.CLAUDE_CODE,
            SubprocessDockerOAuthProcessRunner,
        ),
        (
            HookLiveProvider.CODEX,
            AgentProvider.CODEX,
            ContainerLocalCodexOfficialOAuthProcessRunner,
        ),
    ),
)
def test_project_enrollment_selects_scanned_runner_only_for_codex(
    tmp_path,
    monkeypatch,
    provider: HookLiveProvider,
    agent_provider: AgentProvider,
    expected_runner_type: type[object],
) -> None:
    captured_runners: list[object] = []

    class CapturingExecutor:
        def __init__(self, **arguments: object) -> None:
            transport = arguments["official_transport"]
            captured_runners.append(transport._process_runner)  # type: ignore[attr-defined]

        def enroll(
            self,
            *,
            destroy_credential_container,
            cleanup_timeout_seconds: float,
            **_arguments: object,
        ) -> object:
            assert destroy_credential_container(cleanup_timeout_seconds) is True
            raise AssertionError("composition inspected")

    monkeypatch.setattr(
        production_topology,
        "ProjectOAuthEnrollmentExecutor",
        CapturingExecutor,
    )
    gateway = _BootstrapGateway(agent_provider, [])
    docker = IsolatedDockerClient(tmp_path / "isolated-docker")
    docker.force_remove_container = (  # type: ignore[method-assign]
        lambda _container_id, **_keywords: True
    )
    bootstrap = ProductionProjectOAuthEnrollmentBootstrap(
        project_store=_unused_project_store(),
        interaction_factory=lambda: object(),  # type: ignore[arg-type]
    )

    with pytest.raises(AssertionError, match="composition inspected"):
        bootstrap.bootstrap_official_user_assisted(
            provider=provider,
            agent_container_id="f" * 64,
            agent_container_name=f"{provider.value}-agent",
            gateway_runtime=gateway,  # type: ignore[arg-type]
            docker=docker,
        )

    assert len(captured_runners) == 1
    assert type(captured_runners[0]) is expected_runner_type


def test_project_enrollment_diagnostic_distinguishes_container_absence_failure(
    tmp_path,
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        production_topology,
        "ProjectOAuthEnrollmentExecutor",
        _CleanupOnlyProjectEnrollmentExecutor,
    )
    gateway = _BootstrapGateway(AgentProvider.CODEX, [])
    docker = IsolatedDockerClient(tmp_path / "isolated-docker")
    docker.force_remove_container = (  # type: ignore[method-assign]
        lambda _container_id, **_keywords: False
    )
    bootstrap = ProductionProjectOAuthEnrollmentBootstrap(
        project_store=_unused_project_store(),
        interaction_factory=lambda: object(),  # type: ignore[arg-type]
    )

    with pytest.raises(ProjectOAuthEnrollmentFailed):
        bootstrap.bootstrap_official_user_assisted(
            provider=HookLiveProvider.CODEX,
            agent_container_id="d" * 64,
            agent_container_name="codex-agent",
            gateway_runtime=gateway,  # type: ignore[arg-type]
            docker=docker,
        )

    assert bootstrap.cleanup_diagnostic is not None
    assert bootstrap.cleanup_diagnostic.credential_container_absence_proven is False
    assert (
        bootstrap.cleanup_diagnostic.bootstrap_close_status
        is ProjectOAuthEnrollmentBootstrapCloseStatus.CLOSED
    )
    assert bootstrap.cleanup_diagnostic.bootstrap_close_failed_operation is None


def test_project_enrollment_retains_partial_close_operation_without_retry(
    tmp_path,
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        production_topology,
        "ProjectOAuthEnrollmentExecutor",
        _CleanupOnlyProjectEnrollmentExecutor,
    )

    class PartialCloseGateway(_BootstrapGateway):
        close_calls = 0

        def close_oauth_bootstrap(
            self,
            *,
            parent_deadline_monotonic: float | None = None,
        ) -> GatewayBootstrapCloseEvidence:
            del parent_deadline_monotonic
            self.close_calls += 1
            assert self._activation is not None
            binding = self._activation.binding
            revocation = GatewayBootstrapRevocationEvidence(
                binding=binding,
                state=GatewayBootstrapState.BOOTSTRAP_REVOKING,
                oauth_new_requests_rejected=True,
                model_surface_available=False,
                oauth_active_request_count_at_revoke=0,
                oauth_cancellation_initiated_request_count=0,
            )
            cancellation = GatewayBootstrapCancellationEvidence(
                binding=binding,
                oauth_cancelled_request_count=0,
                cancellation_complete=True,
            )
            raise GatewayBootstrapControlError(
                "synthetic fixed close failure",
                partial_evidence=GatewayBootstrapClosePartialEvidence(
                    binding=binding,
                    policy_sha256=self._activation.policy_sha256,
                    completed_operations=(
                        "bootstrap_begin_revoke",
                        "bootstrap_cancel_inflight",
                    ),
                    failed_operation="bootstrap_drain_streams",
                    revocation=revocation,
                    cancellation=cancellation,
                    drain=None,
                    quiescence=None,
                    close_timeout_seconds=5,
                    close_started_monotonic=1.0,
                    close_deadline_monotonic=6.0,
                    close_ended_monotonic=2.0,
                ),
            )

    gateway = PartialCloseGateway(AgentProvider.CODEX, [])
    docker = IsolatedDockerClient(tmp_path / "isolated-docker")
    docker.force_remove_container = (  # type: ignore[method-assign]
        lambda _container_id, **_keywords: True
    )
    bootstrap = ProductionProjectOAuthEnrollmentBootstrap(
        project_store=_unused_project_store(),
        interaction_factory=lambda: object(),  # type: ignore[arg-type]
    )

    with pytest.raises(ProjectOAuthEnrollmentFailed):
        bootstrap.bootstrap_official_user_assisted(
            provider=HookLiveProvider.CODEX,
            agent_container_id="e" * 64,
            agent_container_name="codex-agent",
            gateway_runtime=gateway,  # type: ignore[arg-type]
            docker=docker,
        )

    assert gateway.close_calls == 1
    assert bootstrap.cleanup_diagnostic is not None
    assert bootstrap.cleanup_diagnostic.credential_container_absence_proven is True
    assert (
        bootstrap.cleanup_diagnostic.bootstrap_close_status
        is ProjectOAuthEnrollmentBootstrapCloseStatus.PARTIAL
    )
    assert (
        bootstrap.cleanup_diagnostic.bootstrap_close_failed_operation
        is ProjectOAuthEnrollmentBootstrapCloseOperation.DRAIN_STREAMS
    )


def test_project_enrollment_cleanup_passes_one_parent_deadline_to_both_legs(
    tmp_path,
    monkeypatch,
) -> None:
    now = [100.0]
    observed_container_deadlines: list[float] = []

    class InspectingExecutor:
        def __init__(self, **_arguments: object) -> None:
            pass

        def enroll(
            self,
            *,
            destroy_credential_container,
            cleanup_timeout_seconds: float,
            **_arguments: object,
        ) -> object:
            assert destroy_credential_container(cleanup_timeout_seconds) is True
            raise AssertionError("parent deadline inspected")

    class DeadlineGateway(_BootstrapGateway):
        close_parent_deadlines: list[float]

        def __init__(self) -> None:
            super().__init__(AgentProvider.CODEX, [])
            self.close_parent_deadlines = []

        def close_oauth_bootstrap(
            self,
            *,
            parent_deadline_monotonic: float | None = None,
        ) -> GatewayBootstrapCloseEvidence:
            assert parent_deadline_monotonic is not None
            self.close_parent_deadlines.append(parent_deadline_monotonic)
            return super().close_oauth_bootstrap(
                parent_deadline_monotonic=parent_deadline_monotonic
            )

    monkeypatch.setattr(
        production_topology,
        "ProjectOAuthEnrollmentExecutor",
        InspectingExecutor,
    )
    gateway = DeadlineGateway()
    docker = IsolatedDockerClient(tmp_path / "isolated-docker")

    def remove_container(
        _container_id: str,
        *,
        absolute_deadline_monotonic: float | None = None,
    ) -> bool:
        assert absolute_deadline_monotonic is not None
        observed_container_deadlines.append(absolute_deadline_monotonic)
        now[0] = 129.0
        return True

    docker.force_remove_container = remove_container  # type: ignore[method-assign]
    bootstrap = ProductionProjectOAuthEnrollmentBootstrap(
        project_store=_unused_project_store(),
        interaction_factory=lambda: object(),  # type: ignore[arg-type]
        monotonic_clock=lambda: now[0],
    )

    with pytest.raises(AssertionError, match="parent deadline inspected"):
        bootstrap.bootstrap_official_user_assisted(
            provider=HookLiveProvider.CODEX,
            agent_container_id="f" * 64,
            agent_container_name="codex-agent",
            gateway_runtime=gateway,  # type: ignore[arg-type]
            docker=docker,
        )

    assert observed_container_deadlines == [130.0]
    assert gateway.close_parent_deadlines == [130.0]


def test_project_enrollment_invalid_cleanup_clock_never_retries_close(
    tmp_path,
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        production_topology,
        "ProjectOAuthEnrollmentExecutor",
        _CleanupOnlyProjectEnrollmentExecutor,
    )
    events: list[str] = []
    gateway = _BootstrapGateway(AgentProvider.CODEX, events)
    docker = IsolatedDockerClient(tmp_path / "isolated-docker")

    def reject_removal(*_arguments: object, **_keywords: object) -> bool:
        raise AssertionError("invalid cleanup clock must stop before container removal")

    docker.force_remove_container = reject_removal  # type: ignore[method-assign]
    bootstrap = ProductionProjectOAuthEnrollmentBootstrap(
        project_store=_unused_project_store(),
        interaction_factory=lambda: object(),  # type: ignore[arg-type]
        monotonic_clock=lambda: float("nan"),
    )

    with pytest.raises(ProjectOAuthEnrollmentFailed):
        bootstrap.bootstrap_official_user_assisted(
            provider=HookLiveProvider.CODEX,
            agent_container_id="e" * 64,
            agent_container_name="codex-agent",
            gateway_runtime=gateway,  # type: ignore[arg-type]
            docker=docker,
        )

    assert events == ["gateway-open"]
    assert bootstrap.cleanup_diagnostic is not None
    assert bootstrap.cleanup_diagnostic.credential_container_absence_proven is False
    assert (
        bootstrap.cleanup_diagnostic.bootstrap_close_status
        is ProjectOAuthEnrollmentBootstrapCloseStatus.FAILED
    )


def test_project_enrollment_passes_activation_deadline_without_reading_remaining_time(
    tmp_path,
    monkeypatch,
) -> None:
    class InspectingExecutor:
        def __init__(self, **_arguments: object) -> None:
            pass

        def enroll(self, **arguments: object) -> object:
            assert gateway._activation is not None
            assert arguments["absolute_work_deadline_monotonic"] == (
                gateway._activation.work_deadline_monotonic
            )
            assert "work_timeout_seconds" not in arguments
            raise AssertionError("exact work deadline inspected")

    class RemainingMustNotRunGateway(_BootstrapGateway):
        def remaining_oauth_bootstrap_work_seconds(self) -> float:
            raise AssertionError("remaining-time adapter must not run")

    monkeypatch.setattr(
        production_topology,
        "ProjectOAuthEnrollmentExecutor",
        InspectingExecutor,
    )
    events: list[str] = []
    gateway = RemainingMustNotRunGateway(AgentProvider.CODEX, events)
    docker = IsolatedDockerClient(tmp_path / "isolated-docker")
    removal_deadlines: list[float] = []

    def remove_container(
        _container_id: str,
        *,
        absolute_deadline_monotonic: float | None = None,
    ) -> bool:
        assert absolute_deadline_monotonic is not None
        removal_deadlines.append(absolute_deadline_monotonic)
        events.append("container-remove")
        return True

    docker.force_remove_container = remove_container  # type: ignore[method-assign]
    bootstrap = ProductionProjectOAuthEnrollmentBootstrap(
        project_store=_unused_project_store(),
        interaction_factory=lambda: object(),  # type: ignore[arg-type]
        monotonic_clock=lambda: 100.0,
    )

    with pytest.raises(AssertionError, match="exact work deadline inspected"):
        bootstrap.bootstrap_official_user_assisted(
            provider=HookLiveProvider.CODEX,
            agent_container_id="a" * 64,
            agent_container_name="codex-agent",
            gateway_runtime=gateway,  # type: ignore[arg-type]
            docker=docker,
        )

    assert removal_deadlines == [130.0]
    assert events == ["gateway-open", "container-remove", "gateway-close"]
