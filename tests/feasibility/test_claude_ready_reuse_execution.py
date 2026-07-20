from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from uuid import UUID

import pytest

from agent_memory_lab.authentication import AgentProvider
from agent_memory_lab.authentication.project_oauth_keychain_store import (
    CLAUDE_PROJECT_OAUTH_KEYCHAIN_LOCATION,
    ProjectOAuthKeychainState,
    ProjectOAuthReadinessReceipt,
)
from agent_memory_lab.execution.oauth_feasibility_live_evidence.claude_ready_reuse import (
    CLAUDE_READY_REUSE_ATTEMPT_IDS,
    ClaudeProductionToolIsolationEvidence,
)
from agent_memory_lab.execution.oauth_feasibility_live_evidence.project_source import (
    ProjectOAuthAttemptWritebackEvidence,
    build_project_oauth_lifecycle_evidence,
)
from agent_memory_lab.implementations.authentication.project_oauth_initial_materialization import (
    ProjectOAuthInitialMaterializationPhase,
)
from agent_memory_lab.implementations.authentication.project_oauth_materialization import (
    build_project_oauth_materialization_profile,
)
from agent_memory_lab.implementations.authentication.project_oauth_source_runtime import (
    PROJECT_OAUTH_SOURCE_RUNTIME_CONTRACT_ID,
    build_project_oauth_source_runtime_configuration,
)
from tests.feasibility import test_claude_oauth_execution as legacy_fixtures
from tests.unit.test_project_oauth_coding_task_credentials import (
    _claude_scanned_values,
    _controller,
    _enrolled_store,
    _QueuedReusableOAuthRunner,
)
from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh.oauth_execution import (  # noqa: E501
    ClaudeOAuthExecutionFailed,
)
from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh.ready_reuse_diagnostics import (  # noqa: E501
    ClaudeReadyReuseMaterializationRuntimeObservation,
)


class _ReadyReuseCapabilities(legacy_fixtures._Capabilities):
    def __init__(self, clock, events: list[str]) -> None:
        super().__init__(clock)
        self._events = events

    def initialize_credential_store(self) -> bool:
        raise AssertionError(
            "READY reuse must not pre-create the materializer-owned provider store"
        )

    def open_project_oauth_materialization_gateway(self) -> bool:
        self._events.append("materialization_gateway_open")
        return True

    def close_project_oauth_materialization_gateway(self) -> bool:
        self._events.append("materialization_gateway_close")
        return True

    def abort_project_oauth_materialization_gateway(self) -> bool:
        self._events.append("materialization_gateway_abort")
        return True

    def observe_project_oauth_materialization_diagnostic(
        self,
    ) -> ClaudeReadyReuseMaterializationRuntimeObservation:
        self._events.append("materialization_diagnostic")
        return ClaudeReadyReuseMaterializationRuntimeObservation(
            platform_claude_connect_count=1,
            api_anthropic_denied_count=1,
            other_denied_count=0,
            credential_state_probe_completed=True,
            credential_file_exists=True,
            credential_root_closed=True,
            credential_metadata_valid=True,
            credential_required_fields_present=True,
            credential_scope_nonempty=True,
            credential_scope_contains_user_inference=False,
        )

    def initialize_project_oauth_credential_observer(self) -> bool:
        self._events.append("credential_observer_initialize")
        return True

    def bootstrap_subscription_login(self):
        raise AssertionError("Claude v5 must not invoke interactive bootstrap")

    def stop_agent_processes(self, attempt_id: str, timeout_seconds: float):
        self._events.append(f"stop:{attempt_id}")
        return super().stop_agent_processes(attempt_id, timeout_seconds)

    def drain_cancelled_streams(self, attempt_id: str, timeout_seconds: float):
        self._events.append(f"drain:{attempt_id}")
        return super().drain_cancelled_streams(attempt_id, timeout_seconds)

    def seal_transcript_and_usage(self, attempt_id: str):
        self._events.append(f"seal:{attempt_id}")
        return super().seal_transcript_and_usage(attempt_id)

    def start_environment_close(self, *, deadline_monotonic: float):
        self._events.append("environment_close")
        return super().start_environment_close(deadline_monotonic=deadline_monotonic)


class _FailingReadyReuseCapabilities(_ReadyReuseCapabilities):
    def drain_cancelled_streams(self, attempt_id: str, timeout_seconds: float):
        self._events.append(f"drain:{attempt_id}")
        if attempt_id == "attempt-1":
            raise RuntimeError("fixed test failure")
        return super().drain_cancelled_streams(attempt_id, timeout_seconds)


class _Lifecycle:
    def __init__(self, events: list[str]) -> None:
        self._events = events
        self._attempts: list[ProjectOAuthAttemptWritebackEvidence] = []
        self.abandoned = False
        self.released = False

    def materialize_and_persist_initial_generation(
        self,
        *,
        timeout_seconds: float,
    ) -> bool:
        assert timeout_seconds > 0
        self._events.append("materialize")
        return True

    def persist_stopped_attempt_rotation(
        self,
        *,
        attempt_id: str,
        timeout_seconds: float,
    ) -> bool:
        assert timeout_seconds > 0
        self._events.append(f"persist:{attempt_id}")
        self._attempts.append(
            ProjectOAuthAttemptWritebackEvidence(
                attempt_id=attempt_id,
                registration_context_sha256="2" * 64,
                registered_value_count=3,
                generation=9 + len(self._attempts),
            )
        )
        return True

    def release_after_environment_close(
        self,
        *,
        agent_container_destruction_proven: bool,
    ) -> bool:
        assert agent_container_destruction_proven is True
        self._events.append("release_ready")
        self.released = True
        return True

    def evidence(self):
        if not self.released:
            raise RuntimeError("lifecycle is not complete")
        profile = build_project_oauth_materialization_profile(AgentProvider.CLAUDE_CODE)
        return build_project_oauth_lifecycle_evidence(
            provider=AgentProvider.CLAUDE_CODE,
            source_runtime_profile_contract_id=(PROJECT_OAUTH_SOURCE_RUNTIME_CONTRACT_ID),
            source_runtime_profile_content_sha256=(_source_runtime().profile.content_sha256),
            materialization_profile_contract_id=profile.profile_contract_id,
            materialization_profile_content_sha256=(profile.profile_content_sha256),
            coding_task_id="oauth-claude-code-refresh-feasibility",
            gateway_identity_id="oauth-claude-code-refresh-gateway",
            registration_context_sha256="2" * 64,
            readiness_generation=7,
            initial_writeback_generation=8,
            initial_writeback_registered_value_count=3,
            attempt_writebacks=(self._attempts[0], self._attempts[1]),
            release_generation=10,
        )

    def initial_materialization_phase(
        self,
    ) -> ProjectOAuthInitialMaterializationPhase | None:
        return ProjectOAuthInitialMaterializationPhase.PROVIDER_REFRESH_PROCESS

    def abandon(self) -> None:
        self._events.append("abandon_uncertain")
        self.abandoned = True


class _MaterializationFailingLifecycle(_Lifecycle):
    def materialize_and_persist_initial_generation(
        self,
        *,
        timeout_seconds: float,
    ) -> bool:
        assert timeout_seconds > 0
        self._events.append("materialize")
        raise RuntimeError("fixed materialization failure")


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
        provider=AgentProvider.CLAUDE_CODE,
        location=CLAUDE_PROJECT_OAUTH_KEYCHAIN_LOCATION,
        state=ProjectOAuthKeychainState.READY,
        generation=7,
        ready=True,
    )


def _plan():
    from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh.ready_reuse_execution import (  # noqa: E501
        build_claude_ready_reuse_plan,
    )

    return build_claude_ready_reuse_plan(
        container_name="claude-agent-one",
        model_gateway_name="claude-model-gateway",
        oauth_gateway_name="claude-oauth-gateway",
        logical_session_id=UUID("12345678-1234-4234-8234-123456789abc"),
        context_challenge_id=UUID("aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"),
        close_timeout_seconds=30,
        environment_close_timeout_seconds=60,
        source_runtime_configuration=_source_runtime(),
        readiness=_readiness(),
        production_tool_isolation=ClaudeProductionToolIsolationEvidence(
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
        ),
    )


def test_ready_reuse_writes_back_after_stop_before_drain_and_seal() -> None:
    from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh.ready_reuse_execution import (  # noqa: E501
        execute_claude_ready_reuse_check,
    )

    events: list[str] = []
    clock = legacy_fixtures._Clock()
    lifecycle = _Lifecycle(events)

    evidence = execute_claude_ready_reuse_check(
        _plan(),
        _ReadyReuseCapabilities(clock, events),
        lifecycle,
        clock=clock,
    )

    assert events.index("materialization_gateway_open") < events.index("materialize")
    assert events.index("materialize") < events.index("materialization_gateway_close")
    assert events.index("materialization_gateway_close") < events.index(
        "credential_observer_initialize"
    )
    for process_id, lifecycle_id in zip(
        ("attempt-1", "attempt-2"),
        CLAUDE_READY_REUSE_ATTEMPT_IDS,
        strict=True,
    ):
        assert events.index(f"stop:{process_id}") < events.index(f"persist:{lifecycle_id}")
        assert events.index(f"persist:{lifecycle_id}") < events.index(f"drain:{process_id}")
        assert events.index(f"persist:{lifecycle_id}") < events.index(f"seal:{process_id}")
    assert events.index("environment_close") < events.index("release_ready")
    assert lifecycle.released is True
    assert lifecycle.abandoned is False
    assert evidence.project_oauth_lifecycle.release_state == "READY"
    assert evidence.production_tool_isolation.all_proven is True
    assert evidence.provider_routes.model_route_observed_for_attempts == (
        True,
        True,
    )


def test_ready_reuse_failure_abandons_uncertain_and_never_releases_ready() -> None:
    from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh.ready_reuse_execution import (  # noqa: E501
        execute_claude_ready_reuse_check,
    )

    events: list[str] = []
    clock = legacy_fixtures._Clock()
    lifecycle = _Lifecycle(events)

    with pytest.raises(ClaudeOAuthExecutionFailed):
        execute_claude_ready_reuse_check(
            _plan(),
            _FailingReadyReuseCapabilities(clock, events),
            lifecycle,
            clock=clock,
        )

    assert "environment_close" in events
    assert lifecycle.abandoned is True
    assert lifecycle.released is False
    assert "release_ready" not in events


def test_ready_reuse_materialization_failure_aborts_oauth_only_grant_before_close() -> None:
    from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh.ready_reuse_execution import (  # noqa: E501
        execute_claude_ready_reuse_check,
    )

    events: list[str] = []
    clock = legacy_fixtures._Clock()
    lifecycle = _MaterializationFailingLifecycle(events)
    capabilities = _ReadyReuseCapabilities(clock, events)
    capabilities.initialize_sensitive_output_scanner = lambda: False  # type: ignore[method-assign]

    with pytest.raises(ClaudeOAuthExecutionFailed) as raised:
        execute_claude_ready_reuse_check(
            _plan(),
            capabilities,
            lifecycle,
            clock=clock,
        )

    assert (
        raised.value.kind == "project_oauth_materialization_failed_and_output_inspection_unproven"
    )
    assert raised.value.cleanup_evidence is capabilities.cleanup_evidence
    assert all(value is True for value in vars(raised.value.cleanup_evidence).values())
    assert raised.value.inspected_output_surfaces == ()
    environment_close = raised.value.environment_close_clock
    assert environment_close.termination_reason == "completed"
    assert environment_close.hard_deadline_watchdog_armed is True
    assert environment_close.cleanup_driver_forced_termination_requested is False
    assert environment_close.cleanup_driver_reaped is True
    assert environment_close.captured_output_drained is True
    assert environment_close.deadline_respected is True
    assert events.index("materialization_gateway_open") < events.index("materialize")
    assert events.index("materialize") < events.index("materialization_gateway_abort")
    assert events.index("materialization_gateway_abort") < events.index(
        "materialization_diagnostic"
    )
    assert events.index("materialization_diagnostic") < events.index("environment_close")
    assert events.index("environment_close") < events.index("abandon_uncertain")
    assert "materialization_gateway_close" not in events
    assert "credential_observer_initialize" not in events
    assert "release_ready" not in events
    assert lifecycle.abandoned is True
    assert lifecycle.released is False
    diagnostic = raised.value.materialization_diagnostic
    assert diagnostic is not None
    assert diagnostic.phase is ProjectOAuthInitialMaterializationPhase.PROVIDER_REFRESH_PROCESS
    assert diagnostic.observation.platform_claude_connect_count == 1
    assert diagnostic.observation.api_anthropic_denied_count == 1
    assert diagnostic.observation.other_denied_count == 0
    assert diagnostic.observation.credential_scope_contains_user_inference is False


@pytest.mark.parametrize(
    ("cleanup_control_output_inspected", "cleanup_control_output_secret_free"),
    ((False, False), (False, True), (True, False)),
)
def test_missing_cleanup_output_observer_is_not_misclassified_as_physical_cleanup(
    cleanup_control_output_inspected: bool,
    cleanup_control_output_secret_free: bool,
) -> None:
    from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh.ready_reuse_execution import (  # noqa: E501
        execute_claude_ready_reuse_check,
    )

    events: list[str] = []
    clock = legacy_fixtures._Clock()
    lifecycle = _Lifecycle(events)
    capabilities = _ReadyReuseCapabilities(clock, events)
    capabilities.initialize_project_oauth_credential_observer = lambda: False  # type: ignore[method-assign]
    capabilities.cleanup_evidence = replace(
        capabilities.cleanup_evidence,
        cleanup_control_output_inspected=cleanup_control_output_inspected,
        cleanup_control_output_secret_free=cleanup_control_output_secret_free,
    )

    with pytest.raises(ClaudeOAuthExecutionFailed) as raised:
        execute_claude_ready_reuse_check(
            _plan(),
            capabilities,
            lifecycle,
            clock=clock,
        )

    assert raised.value.kind == "credential_store_failed_and_output_inspection_unproven"
    assert "cleanup_unproven" not in raised.value.kind
    assert raised.value.cleanup_evidence.agent_container_removed is True
    assert raised.value.cleanup_evidence.credential_store_destroyed is True
    assert raised.value.environment_close_clock.termination_reason == "completed"


def test_output_and_physical_cleanup_failures_remain_independently_classified() -> None:
    from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh.ready_reuse_execution import (  # noqa: E501
        execute_claude_ready_reuse_check,
    )

    events: list[str] = []
    clock = legacy_fixtures._Clock()
    lifecycle = _Lifecycle(events)
    capabilities = _ReadyReuseCapabilities(clock, events)
    capabilities.initialize_project_oauth_credential_observer = lambda: False  # type: ignore[method-assign]
    capabilities.initialize_sensitive_output_scanner = lambda: False  # type: ignore[method-assign]
    capabilities.cleanup_evidence = replace(
        capabilities.cleanup_evidence,
        dns_forwarder_removed=False,
        cleanup_control_output_inspected=False,
        cleanup_control_output_secret_free=False,
    )

    with pytest.raises(ClaudeOAuthExecutionFailed) as raised:
        execute_claude_ready_reuse_check(
            _plan(),
            capabilities,
            lifecycle,
            clock=clock,
        )

    assert raised.value.kind == (
        "credential_store_failed_and_output_inspection_unproven" "_and_cleanup_unproven"
    )


@pytest.mark.parametrize(
    ("physical_cleanup_proven", "cleanup_output_proven", "expected_kind"),
    (
        (True, False, "output_inspection_failed"),
        (False, True, "cleanup_unproven"),
        (
            False,
            False,
            "output_inspection_failed_and_cleanup_unproven",
        ),
    ),
)
def test_terminal_cleanup_failure_axes_are_composed_without_a_primary_failure(
    physical_cleanup_proven: bool,
    cleanup_output_proven: bool,
    expected_kind: str,
) -> None:
    from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh.ready_reuse_execution import (  # noqa: E501
        execute_claude_ready_reuse_check,
    )

    events: list[str] = []
    clock = legacy_fixtures._Clock()
    lifecycle = _Lifecycle(events)
    capabilities = _ReadyReuseCapabilities(clock, events)
    capabilities.cleanup_evidence = replace(
        capabilities.cleanup_evidence,
        dns_forwarder_removed=physical_cleanup_proven,
        cleanup_control_output_inspected=cleanup_output_proven,
        cleanup_control_output_secret_free=cleanup_output_proven,
    )

    with pytest.raises(ClaudeOAuthExecutionFailed) as raised:
        execute_claude_ready_reuse_check(
            _plan(),
            capabilities,
            lifecycle,
            clock=clock,
        )

    assert raised.value.kind == expected_kind
    assert lifecycle.abandoned is True
    assert lifecycle.released is False


@pytest.mark.parametrize(
    ("failing_subphase", "expected_subphase"),
    (
        ("gateway_open", "gateway_open"),
        ("initial_generation", "initial_generation"),
        ("gateway_close", "gateway_close"),
        ("gateway_abort", "gateway_abort"),
    ),
)
def test_materialization_failure_reports_only_one_fixed_sanitized_subphase(
    failing_subphase: str,
    expected_subphase: str,
) -> None:
    from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh.ready_reuse_execution import (  # noqa: E501
        ClaudeReadyReuseExecutionFailed,
        ClaudeReadyReuseMaterializationSubphase,
        execute_claude_ready_reuse_check,
    )

    secret = "sk-ant-materialization-raw-secret"
    events: list[str] = []
    clock = legacy_fixtures._Clock()
    lifecycle = _Lifecycle(events)
    capabilities = _ReadyReuseCapabilities(clock, events)

    def fail_with_secret(*_args, **_kwargs):
        raise RuntimeError(f"{secret}: raw provider output")

    if failing_subphase == "gateway_open":
        capabilities.open_project_oauth_materialization_gateway = fail_with_secret  # type: ignore[method-assign]
    elif failing_subphase == "initial_generation":
        lifecycle.materialize_and_persist_initial_generation = fail_with_secret  # type: ignore[method-assign]
    elif failing_subphase == "gateway_close":
        capabilities.close_project_oauth_materialization_gateway = fail_with_secret  # type: ignore[method-assign]
    else:
        lifecycle.materialize_and_persist_initial_generation = fail_with_secret  # type: ignore[method-assign]
        capabilities.abort_project_oauth_materialization_gateway = fail_with_secret  # type: ignore[method-assign]

    with pytest.raises(ClaudeReadyReuseExecutionFailed) as raised:
        execute_claude_ready_reuse_check(
            _plan(),
            capabilities,
            lifecycle,
            clock=clock,
        )

    assert raised.value.kind == "project_oauth_materialization_failed"
    assert raised.value.materialization_subphase is (
        ClaudeReadyReuseMaterializationSubphase(expected_subphase)
    )
    retained = repr(
        (
            raised.value,
            raised.value.kind,
            raised.value.materialization_subphase,
        )
    )
    assert secret not in retained
    assert "raw provider output" not in retained
    if failing_subphase == "initial_generation":
        assert raised.value.materialization_diagnostic is not None
    else:
        assert raised.value.materialization_diagnostic is None


def test_materialization_diagnostic_failure_never_masks_or_retains_primary_failure() -> None:
    from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh.ready_reuse_execution import (  # noqa: E501
        ClaudeReadyReuseExecutionFailed,
        ClaudeReadyReuseMaterializationSubphase,
        execute_claude_ready_reuse_check,
    )

    events: list[str] = []
    clock = legacy_fixtures._Clock()
    lifecycle = _MaterializationFailingLifecycle(events)
    capabilities = _ReadyReuseCapabilities(clock, events)
    secret = "sk-ant-diagnostic-probe-secret"

    def fail_diagnostic():
        events.append("materialization_diagnostic")
        raise RuntimeError(f"{secret}: raw credential diagnostic")

    capabilities.observe_project_oauth_materialization_diagnostic = fail_diagnostic  # type: ignore[method-assign]

    with pytest.raises(ClaudeReadyReuseExecutionFailed) as raised:
        execute_claude_ready_reuse_check(
            _plan(),
            capabilities,
            lifecycle,
            clock=clock,
        )

    assert raised.value.kind == "project_oauth_materialization_failed"
    assert raised.value.materialization_subphase is (
        ClaudeReadyReuseMaterializationSubphase.INITIAL_GENERATION
    )
    assert raised.value.materialization_diagnostic is None
    assert events.index("materialization_gateway_abort") < events.index(
        "materialization_diagnostic"
    )
    assert events.index("materialization_diagnostic") < events.index("environment_close")
    retained = repr(
        (
            raised.value,
            raised.value.kind,
            raised.value.materialization_subphase,
            raised.value.materialization_diagnostic,
        )
    )
    assert secret not in retained
    assert "raw credential diagnostic" not in retained


def test_quiescence_failure_never_probes_a_possibly_mutating_credential_file() -> None:
    from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh.ready_reuse_execution import (  # noqa: E501
        ClaudeReadyReuseExecutionFailed,
        ClaudeReadyReuseMaterializationSubphase,
        execute_claude_ready_reuse_check,
    )

    events: list[str] = []
    clock = legacy_fixtures._Clock()
    lifecycle = _MaterializationFailingLifecycle(events)
    lifecycle.initial_materialization_phase = lambda: (  # type: ignore[method-assign]
        ProjectOAuthInitialMaterializationPhase.PROVIDER_PROCESS_QUIESCENCE
    )
    capabilities = _ReadyReuseCapabilities(clock, events)
    secret = "sk-ant-quiescence-provider-output"

    def fail_with_secret(*_args, **_kwargs):
        events.append("materialize")
        raise RuntimeError(f"{secret}: raw provider quiescence output")

    lifecycle.materialize_and_persist_initial_generation = fail_with_secret  # type: ignore[method-assign]

    with pytest.raises(ClaudeReadyReuseExecutionFailed) as raised:
        execute_claude_ready_reuse_check(
            _plan(),
            capabilities,
            lifecycle,
            clock=clock,
        )

    assert raised.value.materialization_subphase is (
        ClaudeReadyReuseMaterializationSubphase.INITIAL_GENERATION
    )
    assert raised.value.materialization_diagnostic is None
    assert "materialization_diagnostic" not in events
    assert events.index("materialization_gateway_abort") < events.index("environment_close")
    assert secret not in repr(raised.value)
    assert "raw provider quiescence output" not in repr(raised.value)


def test_claude_lifecycle_uses_the_ready_generation_actually_acquired_after_preflight(
    tmp_path,
) -> None:
    from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh.ready_reuse_execution import (  # noqa: E501
        ClaudeProjectOAuthReadyReuseLifecycle,
    )

    initial_refresh = b"synthetic-claude-race-refresh-initial"
    intervening_refresh = b"synthetic-claude-race-refresh-intervening"
    immediate_refresh = b"synthetic-claude-race-refresh-immediate"
    attempt_1_refresh = b"synthetic-claude-race-refresh-attempt-1"
    attempt_2_refresh = b"synthetic-claude-race-refresh-attempt-2"
    _backend, store = _enrolled_store(
        AgentProvider.CLAUDE_CODE,
        initial_refresh,
    )
    advisory_preflight = store.require_ready(AgentProvider.CLAUDE_CODE)

    intervening_lease = store.acquire(AgentProvider.CLAUDE_CODE)
    intervening_payload = intervening_lease.take_materialization_payload()
    intervening_payload[:] = intervening_refresh
    intervening_lease.commit_rotation(
        intervening_payload,
        claude_granted_scopes=intervening_lease.claude_granted_scopes,
    )
    intervening_lease.release_after_materialization_destroyed(destruction_proven=True)

    controller = _controller(
        provider=AgentProvider.CLAUDE_CODE,
        store=store,
        runner=_QueuedReusableOAuthRunner(
            scanner_batches=(
                _claude_scanned_values("race-initial", intervening_refresh),
                _claude_scanned_values("race-immediate", immediate_refresh),
                _claude_scanned_values("race-attempt-1", attempt_1_refresh),
                _claude_scanned_values("race-attempt-2", attempt_2_refresh),
            ),
            exported_payloads=(
                immediate_refresh,
                attempt_1_refresh,
                attempt_2_refresh,
            ),
        ),
    )
    lifecycle = ClaudeProjectOAuthReadyReuseLifecycle(
        controller=controller,
        readiness=advisory_preflight,
        source_runtime_configuration=_source_runtime(),
    )

    lifecycle.materialize_and_persist_initial_generation(timeout_seconds=30.0)
    for attempt_id in CLAUDE_READY_REUSE_ATTEMPT_IDS:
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
