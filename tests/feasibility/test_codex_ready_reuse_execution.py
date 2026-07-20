from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from agent_memory_lab.authentication import AgentProvider
from agent_memory_lab.authentication.project_oauth_keychain_store import (
    CODEX_PROJECT_OAUTH_KEYCHAIN_LOCATION,
    ProjectOAuthKeychainState,
    ProjectOAuthReadinessReceipt,
)
from agent_memory_lab.execution.oauth_feasibility_live_evidence.codex_ready_reuse import (
    CODEX_PRODUCTION_AGENT_IMAGE_CONTENT_ID,
)
from agent_memory_lab.implementations.authentication.project_oauth_source_runtime import (
    build_project_oauth_source_runtime_configuration,
)
from tests.unit.test_project_oauth_coding_task_credentials import (
    _codex_auth_json,
    _codex_scanned_values,
    _controller,
    _enrolled_store,
    _QueuedReusableOAuthRunner,
)
from tools.feasibility_checks.container_execution_codex_declared_gateways_refresh.ready_reuse_tool_isolation import (  # noqa: E501
    CodexReadyReuseToolIsolationEvidence,
)


def _source_runtime():
    return build_project_oauth_source_runtime_configuration(
        helper_executable=Path(
            "/Users/test/.agent-memory-lab/oauth/bin/agent-memory-lab-oauth-keychain"
        ),
        helper_content_sha256="a" * 64,
        lock_root=Path("/Users/test/.agent-memory-lab/oauth/locks"),
    )


def _readiness() -> ProjectOAuthReadinessReceipt:
    return ProjectOAuthReadinessReceipt(
        provider=AgentProvider.CODEX,
        location=CODEX_PROJECT_OAUTH_KEYCHAIN_LOCATION,
        state=ProjectOAuthKeychainState.READY,
        generation=7,
        ready=True,
    )


def _tool_isolation() -> CodexReadyReuseToolIsolationEvidence:
    return CodexReadyReuseToolIsolationEvidence(
        raw_tool_mask_mount_exact=True,
        agent_identity_exact=True,
        raw_tool_root_mount_present=True,
        raw_tool_root_owned_by_root=True,
        raw_tool_root_mode_0700=True,
        raw_tool_root_list_denied=True,
        raw_tool_read_denied=True,
        public_client_executable=True,
        mediator_socket_absent=True,
        public_client_denied_without_mediator=True,
    )


def test_codex_ready_reuse_plan_keeps_agent_and_close_clocks_independent() -> None:
    from tools.feasibility_checks.container_execution_codex_declared_gateways_refresh.ready_reuse_execution import (  # noqa: E501
        CodexReadyReusePlan,
    )

    plan = CodexReadyReusePlan(
        source_runtime_configuration=_source_runtime(),
        readiness=_readiness(),
        production_agent_image_content_id=(CODEX_PRODUCTION_AGENT_IMAGE_CONTENT_ID),
        production_tool_isolation=_tool_isolation(),
        close_timeout_seconds=30,
        environment_close_timeout_seconds=60,
    )

    assert plan.agent_phase_timeout_seconds == 7200
    assert plan.close_timeout_seconds == 30
    assert plan.agent_phase_timeout_seconds != plan.close_timeout_seconds


def test_codex_ready_reuse_plan_rejects_nonready_or_unproven_tool_state() -> None:
    from tools.feasibility_checks.container_execution_codex_declared_gateways_refresh.ready_reuse_execution import (  # noqa: E501
        CodexReadyReusePlan,
    )

    arguments = {
        "source_runtime_configuration": _source_runtime(),
        "readiness": _readiness(),
        "production_agent_image_content_id": (CODEX_PRODUCTION_AGENT_IMAGE_CONTENT_ID),
        "production_tool_isolation": _tool_isolation(),
        "close_timeout_seconds": 30,
        "environment_close_timeout_seconds": 60,
    }
    with pytest.raises(ValueError, match="READY"):
        CodexReadyReusePlan(
            **{
                **arguments,
                "readiness": replace(
                    _readiness(),
                    state=ProjectOAuthKeychainState.UNCERTAIN,
                    ready=False,
                ),
            }
        )
    with pytest.raises(ValueError, match="tool isolation"):
        CodexReadyReusePlan(
            **{
                **arguments,
                "production_tool_isolation": replace(
                    _tool_isolation(),
                    raw_tool_root_mode_0700=False,
                ),
            }
        )


def test_codex_ready_reuse_plan_rejects_any_nonproduction_agent_image() -> None:
    from tools.feasibility_checks.container_execution_codex_declared_gateways_refresh.ready_reuse_execution import (  # noqa: E501
        CodexReadyReusePlan,
    )

    with pytest.raises(ValueError, match="production Agent image"):
        CodexReadyReusePlan(
            source_runtime_configuration=_source_runtime(),
            readiness=_readiness(),
            production_agent_image_content_id="sha256:" + "b" * 64,
            production_tool_isolation=_tool_isolation(),
            close_timeout_seconds=30,
            environment_close_timeout_seconds=60,
        )


def test_codex_ready_reuse_failure_cleans_then_abandons_uncertain(
    tmp_path,
    monkeypatch,
) -> None:
    from agent_memory_lab.execution.oauth_feasibility_live_evidence.codex import (
        CodexEnvironmentCloseClockEvidence,
    )
    from tools.feasibility_checks._support.isolated_docker_client import (
        IsolatedDockerClient,
    )
    from tools.feasibility_checks.container_execution_codex_declared_gateways_refresh import (  # noqa: E501
        ready_reuse_execution,
    )
    from tools.feasibility_checks.container_execution_codex_declared_gateways_refresh.check import (  # noqa: E501
        CodexDeclaredGatewaysRefreshCheckFailed,
        _DisposableDeclaredGatewayTopology,
    )

    events: list[str] = []

    class _Lifecycle:
        def materialize_and_persist_initial_generation(self, **_kwargs):
            raise AssertionError("materialization must not follow setup failure")

        def persist_stopped_attempt_rotation(self, **_kwargs):
            raise AssertionError("no Attempt can start")

        def release_after_environment_close(self, **_kwargs):
            events.append("release")
            return True

        def evidence(self):
            raise AssertionError("no success evidence can be built")

        def abandon(self):
            events.append("abandon_uncertain")

    docker = IsolatedDockerClient(tmp_path / "docker")
    topology = _DisposableDeclaredGatewayTopology(
        docker,
        agent_image_content_id=CODEX_PRODUCTION_AGENT_IMAGE_CONTENT_ID,
        infrastructure_image_content_id=(CODEX_PRODUCTION_AGENT_IMAGE_CONTENT_ID),
    )
    monkeypatch.setattr(
        _DisposableDeclaredGatewayTopology,
        "prove_dns_bootstrap",
        lambda _self: (_ for _ in ()).throw(
            CodexDeclaredGatewaysRefreshCheckFailed("dns_setup_failed")
        ),
    )

    def cleanup(*_args, **_kwargs):
        events.append("cleanup")
        return (
            (True, True, True, True, True),
            CodexEnvironmentCloseClockEvidence(
                started_monotonic=1.0,
                deadline_monotonic=61.0,
                ended_monotonic=2.0,
                timeout_seconds=60,
                termination_reason="completed",
                cleanup_driver_forced_termination_requested=False,
                cleanup_driver_reaped=True,
                captured_output_drained=True,
                resource_absence_proven=True,
            ),
        )

    monkeypatch.setattr(
        ready_reuse_execution,
        "_close_topology_under_deadline",
        cleanup,
    )
    plan = ready_reuse_execution.CodexReadyReusePlan(
        source_runtime_configuration=_source_runtime(),
        readiness=_readiness(),
        production_agent_image_content_id=(CODEX_PRODUCTION_AGENT_IMAGE_CONTENT_ID),
        production_tool_isolation=_tool_isolation(),
        close_timeout_seconds=30,
        environment_close_timeout_seconds=60,
    )

    with pytest.raises(
        CodexDeclaredGatewaysRefreshCheckFailed,
        match="dns_setup_failed",
    ):
        ready_reuse_execution.execute_codex_ready_reuse_check(
            plan,
            docker,
            topology,
            _Lifecycle(),
        )

    assert events == ["cleanup", "abandon_uncertain"]


def test_codex_ready_reuse_materializes_before_observer_store_initialization(
    tmp_path,
    monkeypatch,
) -> None:
    from agent_memory_lab.execution.oauth_feasibility_live_evidence.codex import (
        CodexEnvironmentCloseClockEvidence,
    )
    from tools.feasibility_checks._support.isolated_docker_client import (
        IsolatedDockerClient,
    )
    from tools.feasibility_checks.container_execution_codex_declared_gateways_refresh import (  # noqa: E501
        ready_reuse_execution,
    )
    from tools.feasibility_checks.container_execution_codex_declared_gateways_refresh.check import (  # noqa: E501
        CodexDeclaredGatewaysRefreshCheckFailed,
        _DisposableDeclaredGatewayTopology,
    )

    events: list[str] = []

    class _Lifecycle:
        def materialize_and_persist_initial_generation(self, **_kwargs):
            events.append("materialize")
            return True

        def persist_stopped_attempt_rotation(self, **_kwargs):
            raise AssertionError("no Attempt can start")

        def release_after_environment_close(self, **_kwargs):
            raise AssertionError("failed execution cannot release READY")

        def evidence(self):
            raise AssertionError("failed execution cannot build evidence")

        def abandon(self):
            events.append("abandon_uncertain")

    docker = IsolatedDockerClient(tmp_path / "docker")
    topology = _DisposableDeclaredGatewayTopology(
        docker,
        agent_image_content_id=CODEX_PRODUCTION_AGENT_IMAGE_CONTENT_ID,
        infrastructure_image_content_id=(CODEX_PRODUCTION_AGENT_IMAGE_CONTENT_ID),
    )
    monkeypatch.setattr(
        _DisposableDeclaredGatewayTopology,
        "prove_dns_bootstrap",
        lambda _self: object(),
    )
    monkeypatch.setattr(
        _DisposableDeclaredGatewayTopology,
        "dns_forwarder_ipv4",
        property(lambda _self: "127.0.0.53"),
    )
    monkeypatch.setattr(
        ready_reuse_execution,
        "_verify_agent_device_write_lockdown",
        lambda *_args, **_kwargs: True,
    )
    monkeypatch.setattr(
        ready_reuse_execution,
        "_agent_container_create_arguments",
        lambda **_kwargs: ("create", "synthetic-agent"),
    )
    monkeypatch.setattr(
        ready_reuse_execution,
        "_ready_reuse_host_credential_source_is_absent",
        lambda **_kwargs: True,
    )

    def initialize_observer(*_args, **_kwargs):
        events.append("initialize_observer")
        raise CodexDeclaredGatewaysRefreshCheckFailed("fixed_observer_initialization_failure")

    monkeypatch.setattr(
        ready_reuse_execution,
        "_prepare_codex_home",
        initialize_observer,
    )

    def cleanup(*_args, **_kwargs):
        events.append("cleanup")
        return (
            (True, True, True, True, True),
            CodexEnvironmentCloseClockEvidence(
                started_monotonic=1.0,
                deadline_monotonic=61.0,
                ended_monotonic=2.0,
                timeout_seconds=60,
                termination_reason="completed",
                cleanup_driver_forced_termination_requested=False,
                cleanup_driver_reaped=True,
                captured_output_drained=True,
                resource_absence_proven=True,
            ),
        )

    monkeypatch.setattr(
        ready_reuse_execution,
        "_close_topology_under_deadline",
        cleanup,
    )
    plan = ready_reuse_execution.CodexReadyReusePlan(
        source_runtime_configuration=_source_runtime(),
        readiness=_readiness(),
        production_agent_image_content_id=(CODEX_PRODUCTION_AGENT_IMAGE_CONTENT_ID),
        production_tool_isolation=_tool_isolation(),
        close_timeout_seconds=30,
        environment_close_timeout_seconds=60,
    )

    with pytest.raises(
        CodexDeclaredGatewaysRefreshCheckFailed,
        match="fixed_observer_initialization_failure",
    ):
        ready_reuse_execution.execute_codex_ready_reuse_check(
            plan,
            docker,
            topology,
            _Lifecycle(),
        )

    assert events == [
        "materialize",
        "initialize_observer",
        "cleanup",
        "abandon_uncertain",
    ]


def test_codex_lifecycle_uses_the_ready_generation_actually_acquired_after_preflight(
    tmp_path,
) -> None:
    from agent_memory_lab.execution.oauth_feasibility_live_evidence.codex_ready_reuse import (  # noqa: E501
        CODEX_READY_REUSE_ATTEMPT_IDS,
    )
    from tools.feasibility_checks.container_execution_codex_declared_gateways_refresh.ready_reuse_execution import (  # noqa: E501
        CodexProjectOAuthReadyReuseLifecycle,
    )

    initial_auth_json = _codex_auth_json("1001")
    intervening_auth_json = _codex_auth_json("1002")
    immediate_auth_json = _codex_auth_json("1003")
    attempt_1_auth_json = _codex_auth_json("1004")
    attempt_2_auth_json = _codex_auth_json("1005")
    _backend, store = _enrolled_store(
        AgentProvider.CODEX,
        initial_auth_json,
    )
    advisory_preflight = store.require_ready(AgentProvider.CODEX)

    intervening_lease = store.acquire(AgentProvider.CODEX)
    intervening_payload = intervening_lease.take_materialization_payload()
    intervening_payload[:] = intervening_auth_json
    intervening_lease.commit_rotation(intervening_payload)
    intervening_lease.release_after_materialization_destroyed(destruction_proven=True)

    controller = _controller(
        provider=AgentProvider.CODEX,
        store=store,
        runner=_QueuedReusableOAuthRunner(
            scanner_batches=(
                _codex_scanned_values("1002"),
                _codex_scanned_values("1003"),
                _codex_scanned_values("1004"),
                _codex_scanned_values("1005"),
            ),
            exported_payloads=(
                immediate_auth_json,
                attempt_1_auth_json,
                attempt_2_auth_json,
            ),
        ),
    )
    lifecycle = CodexProjectOAuthReadyReuseLifecycle(
        controller=controller,
        readiness=advisory_preflight,
        source_runtime_configuration=_source_runtime(),
    )

    lifecycle.materialize_and_persist_initial_generation(timeout_seconds=30.0)
    for attempt_id in CODEX_READY_REUSE_ATTEMPT_IDS:
        lifecycle.persist_stopped_attempt_rotation(
            attempt_id=attempt_id,
            timeout_seconds=10.0,
        )
    lifecycle.release_after_environment_close(agent_container_destruction_proven=True)

    evidence = lifecycle.evidence()

    assert advisory_preflight.generation == 1
    assert evidence.readiness_generation == 2
    assert evidence.initial_writeback_generation == 3
    assert tuple(item.generation for item in evidence.attempt_writebacks) == (4, 5)
    assert evidence.release_generation == 5
