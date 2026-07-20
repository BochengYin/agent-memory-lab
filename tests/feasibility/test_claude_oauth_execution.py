from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import time
from dataclasses import replace
from uuid import UUID

import pytest

from agent_memory_lab.execution.oauth_feasibility_live_evidence import (
    ClaudeOAuthRefreshEvidence,
    ClaudeOAuthRefreshEvidenceRejection,
    ClaudeOAuthRefreshEvidenceRejectionKind,
    ClaudeOAuthRefreshEvidenceValidationError,
)
from tools.feasibility_checks._support.sensitive_output_inspector import (
    SensitiveOutputInspection,
)
from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh import (
    oauth_execution,
)
from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh.oauth_execution import (  # noqa: E501
    CLAUDE_AGENT_PHASE_TIMEOUT_SECONDS,
    CLAUDE_CLOSE_OPERATIONS,
    ClaudeAttemptGrantState,
    ClaudeAttemptObservation,
    ClaudeAttemptRequest,
    ClaudeAttemptSealEvidence,
    ClaudeCleanupEvidence,
    ClaudeCloseQuiescence,
    ClaudeCredentialConfinementEvidence,
    ClaudeCredentialRefreshEvidence,
    ClaudeCredentialStateEvidence,
    ClaudeEnvironmentCloseObservation,
    ClaudeGateDecision,
    ClaudeGatewayCancellationEvidence,
    ClaudeOAuthExecutionBlocked,
    ClaudeOAuthExecutionFailed,
    ClaudeOAuthExecutionGates,
    ClaudeOutputSurface,
    ClaudeProvider,
    ClaudeProviderRoute,
    ClaudeProviderRouteEvidence,
    ClaudeProviderRouteGate,
    ClaudeStreamDrainEvidence,
    ClaudeSubscriptionLoginEvidence,
    ClaudeSubscriptionLoginFailed,
    build_claude_oauth_refresh_plan,
    build_open_claude_oauth_execution_gates,
    execute_claude_oauth_refresh_check,
    require_passing_claude_oauth_refresh_evidence,
)


class _Clock:
    def __init__(self) -> None:
        self.value = 100.0

    def __call__(self) -> float:
        return self.value

    def advance(self, seconds: float) -> None:
        self.value += seconds


class _FakeAttemptHandle:
    def __init__(self, capabilities: _Capabilities, request: ClaudeAttemptRequest) -> None:
        self.capabilities = capabilities
        self.request = request
        self.polled = False

    def poll(self) -> ClaudeAttemptObservation | None:
        if self.request.agent_phase_timeout_seconds == 1:
            if not self.polled:
                self.capabilities._advance(1.0)
                self.polled = True
            return None
        if self.polled:
            raise AssertionError("completed handle was polled twice")
        self.polled = True
        self.capabilities._advance(2.0)
        if self.request.attempt_id == self.capabilities.fail_attempt:
            raise RuntimeError("synthetic provider failure must be sanitized")
        return ClaudeAttemptObservation(
            attempt_id=self.request.attempt_id,
            logical_session_id=self.request.logical_session_id,
            completed=True,
            provider_session_resumed=self.request.attempt_number == 2,
            context_challenge_passed=True,
            tool_action_count=0,
            agent_process_reaped=True,
            captured_output_drained=True,
            agent_deadline_watchdog_armed=True,
        )

    def terminate_process_group(self, timeout_seconds: float) -> bool:
        assert timeout_seconds > 0
        self.capabilities.events.append(f"{self.request.attempt_id}:provider-forced-termination")
        self.capabilities._advance(0.2)
        return True

    def drain_captured_output(self, timeout_seconds: float) -> bool:
        assert timeout_seconds > 0
        self.capabilities.events.append(f"{self.request.attempt_id}:provider-output-drained")
        return True


class _FakeEnvironmentCloseHandle:
    def __init__(self, capabilities: _Capabilities) -> None:
        self.capabilities = capabilities
        self.polled = False

    def poll(self) -> ClaudeEnvironmentCloseObservation | None:
        if self.polled:
            raise AssertionError("completed environment-close handle was polled twice")
        self.polled = True
        self.capabilities.events.append("cleanup")
        self.capabilities._advance(0.2)
        return ClaudeEnvironmentCloseObservation(
            cleanup=self.capabilities.cleanup_evidence,
            cleanup_driver_reaped=True,
            captured_output_drained=True,
            hard_deadline_watchdog_armed=True,
        )

    def terminate_process_group(self, timeout_seconds: float) -> bool:
        raise AssertionError("a completed cleanup driver must not be terminated")

    def drain_captured_output(self, timeout_seconds: float) -> bool:
        raise AssertionError("a completed cleanup driver was already drained")


class _Capabilities:
    def __init__(self, clock) -> None:
        self.clock = clock
        self.events: list[str] = []
        self.requests: list[ClaudeAttemptRequest] = []
        self.fail_attempt: str | None = None
        self.nonzero_gateway_attempt: str | None = None
        self.cancelled_inflight_stream_count = 1
        self.activation_advance_seconds = 0.0
        self.fail_bootstrap = False
        self.bootstrap_failure_kind: str | None = None
        self.fail_compare = False
        self.fail_confinement = False
        self.fail_routes = False
        self.force_expiry_proven = True
        self.exposed_surface: ClaudeOutputSurface | None = None
        self.credential_state = ClaudeCredentialStateEvidence(
            access_present=True,
            refresh_present=True,
            expiry_present=True,
            scopes_present=True,
            subscription_type_present=True,
            client_id_present=True,
        )
        self.credential_refresh = ClaudeCredentialRefreshEvidence(
            credential_changed_by_forced_expiry=True,
            credential_changed_by_provider_refresh=True,
            refreshed_access_rotated=True,
            refreshed_expiry_rotated=True,
            refresh_token_rotated=False,
        )
        self.credential_confinement = ClaudeCredentialConfinementEvidence(
            noncredential_writable_roots_unchanged_during_forced_expiry=True,
            agent_rootfs_read_only=True,
            declared_writable_tmpfs_topology_exact=True,
            host_mounts_absent=True,
            noncredential_writable_roots_scan_completed=True,
            noncredential_writable_roots_known_secret_exposure_detected=False,
        )
        self.cleanup_evidence = ClaudeCleanupEvidence(
            agent_container_removed=True,
            credential_store_destroyed=True,
            model_gateway_removed=True,
            oauth_gateway_removed=True,
            usage_source_removed=True,
            dns_forwarder_removed=True,
            networks_removed=True,
            captured_output_destroyed=True,
            cleanup_control_output_inspected=True,
            cleanup_control_output_secret_free=True,
        )

    def _advance(self, seconds: float) -> None:
        advance = getattr(self.clock, "advance", None)
        if callable(advance):
            advance(seconds)

    def initialize_credential_store(self) -> bool:
        self.events.append("credential-store:initialize")
        return True

    def bootstrap_subscription_login(self) -> ClaudeSubscriptionLoginEvidence:
        self.events.append("bootstrap:login")
        if self.bootstrap_failure_kind is not None:
            raise ClaudeSubscriptionLoginFailed(self.bootstrap_failure_kind)
        if self.fail_bootstrap:
            raise RuntimeError("synthetic bootstrap secret must be sanitized")
        return ClaudeSubscriptionLoginEvidence(
            official_claudeai_flow_used=True,
            user_assisted_handoff_completed=True,
            official_browser_url_allowlisted=True,
            pinned_authorization_query_shape_validated=True,
            one_time_values_registered_before_relay=True,
            raw_bootstrap_streams_not_persisted=True,
            credential_materialized_in_tmpfs=True,
            attempts_can_run_headless=True,
            post_login_retained_evidence_scanned=True,
            post_login_retained_evidence_secret_free=True,
            raw_output_bounded=True,
            raw_output_not_persisted=True,
            handoff_secrets_not_returned=True,
        )

    def observe_credential_state(self) -> ClaudeCredentialStateEvidence:
        self.events.append("credential-store:state")
        return self.credential_state

    def capture_credentials(self, phase: str) -> bool:
        self.events.append(f"credential-store:capture:{phase}")
        return True

    def initialize_sensitive_output_scanner(self) -> bool:
        self.events.append("scanner:initialize")
        return True

    def inspect_sensitive_output(self, surface: ClaudeOutputSurface) -> SensitiveOutputInspection:
        self.events.append(f"scanner:inspect:{surface.value}")
        return SensitiveOutputInspection(
            inspection_completed=True,
            secret_exposure_detected=surface is self.exposed_surface,
        )

    def activate_attempt(self, attempt_id: str, timeout_seconds: float) -> ClaudeAttemptGrantState:
        assert timeout_seconds > 0
        self.events.append(f"{attempt_id}:activate")
        self._advance(self.activation_advance_seconds)
        return ClaudeAttemptGrantState.ACTIVE

    def start_attempt(self, request: ClaudeAttemptRequest) -> _FakeAttemptHandle:
        self.events.append(f"{request.attempt_id}:run")
        self.requests.append(request)
        return _FakeAttemptHandle(self, request)

    def begin_revoke(self, attempt_id: str) -> ClaudeAttemptGrantState:
        self.events.append(f"{attempt_id}:begin-revoke")
        self._advance(0.1)
        return ClaudeAttemptGrantState.REVOKING

    def stop_agent_processes(self, attempt_id: str, timeout_seconds: float) -> int:
        assert timeout_seconds > 0
        self.events.append(f"{attempt_id}:stop-processes")
        self._advance(0.1)
        return 1

    def cancel_inflight_streams(
        self, attempt_id: str, timeout_seconds: float
    ) -> ClaudeGatewayCancellationEvidence:
        assert timeout_seconds > 0
        self.events.append(f"{attempt_id}:cancel-streams")
        self._advance(0.1)
        return ClaudeGatewayCancellationEvidence(
            model_cancelled_inflight_request_count=(self.cancelled_inflight_stream_count),
            oauth_cancelled_inflight_request_count=0,
        )

    def drain_cancelled_streams(
        self, attempt_id: str, timeout_seconds: float
    ) -> ClaudeStreamDrainEvidence:
        assert timeout_seconds > 0
        self.events.append(f"{attempt_id}:drain-streams")
        self._advance(0.1)
        return ClaudeStreamDrainEvidence(
            model_streams_drained=True,
            oauth_streams_drained=True,
            model_late_usage_attributed_to_closing_attempt=True,
            oauth_late_usage_attributed_to_closing_attempt=True,
            model_unknown_late_usage_count=0,
            oauth_unknown_late_usage_count=0,
        )

    def observe_close_quiescence(
        self, attempt_id: str, timeout_seconds: float
    ) -> ClaudeCloseQuiescence:
        assert timeout_seconds > 0
        self.events.append(f"{attempt_id}:observe-quiescence")
        self._advance(0.1)
        return ClaudeCloseQuiescence(
            agent_process_active_count=0,
            model_gateway_active_request_count=(
                1 if attempt_id == self.nonzero_gateway_attempt else 0
            ),
            oauth_gateway_active_request_count=0,
        )

    def seal_transcript_and_usage(self, attempt_id: str) -> ClaudeAttemptSealEvidence:
        self.events.append(f"{attempt_id}:seal-evidence")
        self._advance(0.1)
        return ClaudeAttemptSealEvidence(
            transcript_sealed=True,
            usage_sealed=True,
            model_gateway_sealed=True,
            oauth_gateway_sealed=True,
        )

    def finish_revoke(self, attempt_id: str) -> ClaudeAttemptGrantState:
        self.events.append(f"{attempt_id}:finish-revoke")
        self._advance(0.1)
        return ClaudeAttemptGrantState.REVOKED

    def force_expire_credentials(self) -> bool:
        self.events.append("credential-store:force-expire")
        return self.force_expiry_proven

    def compare_credentials(self) -> ClaudeCredentialRefreshEvidence:
        self.events.append("credential-store:compare")
        if self.fail_compare:
            raise RuntimeError("synthetic credential secret must be sanitized")
        return self.credential_refresh

    def observe_credential_confinement(self) -> ClaudeCredentialConfinementEvidence:
        self.events.append("credential-store:observe-confinement")
        if self.fail_confinement:
            raise RuntimeError("synthetic confinement secret must be sanitized")
        return self.credential_confinement

    def observe_provider_routes(self) -> ClaudeProviderRouteEvidence:
        self.events.append("routes:observe")
        if self.fail_routes:
            raise RuntimeError("synthetic terminal secret must be sanitized")
        return ClaudeProviderRouteEvidence(
            provider=ClaudeProvider.CLAUDE_CODE,
            subscription_login_route_observed=True,
            model_route_observed_for_attempts=(True, True),
            oauth_refresh_route_observed=True,
            direct_model_route_denied=True,
            direct_oauth_route_denied=True,
            general_network_denied=True,
        )

    def start_environment_close(
        self,
        *,
        deadline_monotonic: float,
    ) -> _FakeEnvironmentCloseHandle:
        assert deadline_monotonic > self.clock()
        self.events.append("environment-close:start")
        return _FakeEnvironmentCloseHandle(self)

    def terminate_environment_close_driver(self, timeout_seconds: float) -> bool:
        raise AssertionError("a completed cleanup driver must not be terminated")

    def drain_environment_close_output(self, timeout_seconds: float) -> bool:
        raise AssertionError("a completed cleanup driver was already drained")


class _UncooperativeSubprocessHandle:
    """A real process that exits only when the host watchdog kills its group."""

    def __init__(
        self,
        *,
        events: list[str],
        request: ClaudeAttemptRequest,
    ) -> None:
        self._events = events
        self._request = request
        self._process = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(60)"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
        self.terminated = False
        self.drained = False

    @property
    def returncode(self) -> int | None:
        return self._process.poll()

    def poll(self) -> ClaudeAttemptObservation | None:
        if self._process.poll() is not None:
            raise RuntimeError("uncooperative process exited before the watchdog")
        return None

    def terminate_process_group(self, timeout_seconds: float) -> bool:
        self._events.append(f"{self._request.attempt_id}:provider-forced-termination")
        os.killpg(self._process.pid, signal.SIGKILL)
        try:
            self._process.wait(timeout=timeout_seconds)
        except subprocess.TimeoutExpired:
            return False
        self.terminated = True
        return True

    def drain_captured_output(self, timeout_seconds: float) -> bool:
        self._events.append(f"{self._request.attempt_id}:provider-output-drained")
        try:
            stdout, stderr = self._process.communicate(timeout=timeout_seconds)
        except subprocess.TimeoutExpired:
            return False
        self.drained = stdout == b"" and stderr == b""
        return self.drained


class _RealProcessCapabilities(_Capabilities):
    def __init__(self) -> None:
        super().__init__(time.monotonic)
        self.handle: _UncooperativeSubprocessHandle | None = None

    def start_attempt(
        self,
        request: ClaudeAttemptRequest,
    ) -> _UncooperativeSubprocessHandle:
        self.events.append(f"{request.attempt_id}:run")
        self.requests.append(request)
        self.handle = _UncooperativeSubprocessHandle(
            events=self.events,
            request=request,
        )
        return self.handle


class _UncooperativeEnvironmentCloseHandle:
    """A cleanup driver that never returns resource-destruction evidence itself."""

    def __init__(self, events: list[str]) -> None:
        self._events = events
        self._process = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(60)"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
        self.terminated = False
        self.drained = False

    @property
    def returncode(self) -> int | None:
        return self._process.poll()

    def poll(self) -> ClaudeEnvironmentCloseObservation | None:
        if self._process.poll() is not None:
            raise RuntimeError("cleanup driver exited before the watchdog")
        return None

    def terminate_process_group(self, timeout_seconds: float) -> bool:
        self._events.append("environment-close:forced-termination")
        os.killpg(self._process.pid, signal.SIGKILL)
        try:
            self._process.wait(timeout=timeout_seconds)
        except subprocess.TimeoutExpired:
            return False
        self.terminated = True
        return True

    def drain_captured_output(self, timeout_seconds: float) -> bool:
        self._events.append("environment-close:output-drained")
        try:
            stdout, stderr = self._process.communicate(timeout=timeout_seconds)
        except subprocess.TimeoutExpired:
            return False
        self.drained = stdout == b"" and stderr == b""
        return self.drained


class _HangingEnvironmentCloseCapabilities(_Capabilities):
    def __init__(self) -> None:
        super().__init__(time.monotonic)
        self.environment_close_handle: _UncooperativeEnvironmentCloseHandle | None = None

    def start_environment_close(
        self,
        *,
        deadline_monotonic: float,
    ) -> _UncooperativeEnvironmentCloseHandle:
        assert deadline_monotonic > time.monotonic()
        self.events.append("environment-close:start")
        self.environment_close_handle = _UncooperativeEnvironmentCloseHandle(self.events)
        return self.environment_close_handle

    def terminate_environment_close_driver(self, timeout_seconds: float) -> bool:
        assert self.environment_close_handle is not None
        return self.environment_close_handle.terminate_process_group(timeout_seconds)

    def drain_environment_close_output(self, timeout_seconds: float) -> bool:
        assert self.environment_close_handle is not None
        return self.environment_close_handle.drain_captured_output(timeout_seconds)


class _BlockingAttemptStartCapabilities(_Capabilities):
    def start_attempt(self, request: ClaudeAttemptRequest) -> _FakeAttemptHandle:
        self.events.append(f"{request.attempt_id}:blocking-start")
        time.sleep(60)
        raise AssertionError("the Agent start watchdog did not interrupt the call")


class _BlockingAttemptPollHandle(_FakeAttemptHandle):
    def poll(self) -> ClaudeAttemptObservation | None:
        time.sleep(60)
        raise AssertionError("the Agent poll watchdog did not interrupt the call")


class _BlockingAttemptPollCapabilities(_Capabilities):
    def start_attempt(self, request: ClaudeAttemptRequest) -> _BlockingAttemptPollHandle:
        self.events.append(f"{request.attempt_id}:run")
        self.requests.append(request)
        return _BlockingAttemptPollHandle(self, request)


class _BlockingSealCapabilities(_Capabilities):
    def seal_transcript_and_usage(self, attempt_id: str) -> ClaudeAttemptSealEvidence:
        self.events.append(f"{attempt_id}:blocking-seal")
        time.sleep(60)
        raise AssertionError("the close-barrier watchdog did not interrupt the call")


class _BlockingEnvironmentStartCapabilities(_HangingEnvironmentCloseCapabilities):
    def start_environment_close(
        self,
        *,
        deadline_monotonic: float,
    ) -> _UncooperativeEnvironmentCloseHandle:
        assert deadline_monotonic > time.monotonic()
        self.events.append("environment-close:blocking-start")
        self.environment_close_handle = _UncooperativeEnvironmentCloseHandle(self.events)
        time.sleep(60)
        raise AssertionError("the environment-close watchdog did not interrupt the call")


def test_open_route_gate_refuses_before_credential_or_provider_activity() -> None:
    clock = _Clock()
    capabilities = _Capabilities(clock)
    plan = _plan(build_open_claude_oauth_execution_gates())

    with pytest.raises(ClaudeOAuthExecutionBlocked) as raised:
        execute_claude_oauth_refresh_check(plan, capabilities, clock=clock)

    assert raised.value.open_gates == (
        "subscription_login_handoff",
        "bootstrap_secret_relay",
        "credential_materialization",
        "provider_session_resume",
        "stream_output_contract",
        "route:claude_subscription_login",
        "route:claude_model_api",
        "route:claude_oauth_refresh",
    )
    assert capabilities.events == []


def test_provider_route_gates_cannot_be_relabelled_as_codex_routes() -> None:
    with pytest.raises(TypeError, match="ClaudeProviderRoute"):
        ClaudeProviderRouteGate(  # type: ignore[arg-type]
            route="codex_model_api",
            decision=ClaudeGateDecision.CONFIRMED,
        )


def test_two_attempt_refresh_path_proves_resume_clocks_close_order_and_all_output_surfaces() -> (
    None
):
    clock = _Clock()
    capabilities = _Capabilities(clock)

    evidence = execute_claude_oauth_refresh_check(
        _plan(_confirmed_gates()),
        capabilities,
        clock=clock,
    )

    assert tuple(attempt.attempt_id for attempt in evidence.attempts) == (
        "attempt-1",
        "attempt-2",
    )
    assert evidence.attempts[0].provider_session_resumed is False
    assert evidence.attempts[1].provider_session_resumed is True
    assert all(attempt.context_challenge_passed for attempt in evidence.attempts)
    assert tuple(request.logical_session_id for request in capabilities.requests) == (
        UUID("12345678-1234-4234-8234-123456789abc"),
        UUID("12345678-1234-4234-8234-123456789abc"),
    )
    marker = capabilities.requests[0].context_challenge_marker
    assert marker in capabilities.requests[0].prompt
    assert marker not in capabilities.requests[1].prompt
    assert all(
        clock_evidence.timeout_seconds == CLAUDE_AGENT_PHASE_TIMEOUT_SECONDS
        for clock_evidence in evidence.agent_phase_clocks
    )
    for agent_clock, close in zip(
        evidence.agent_phase_clocks,
        evidence.attempt_closes,
        strict=True,
    ):
        assert agent_clock.deadline_monotonic - agent_clock.started_monotonic == 7200
        assert close.close_started_monotonic >= agent_clock.ended_monotonic
        assert close.close_deadline_monotonic - close.close_started_monotonic == 30
        assert close.operations == CLAUDE_CLOSE_OPERATIONS
        assert close.grant_transitions == ("ACTIVE", "REVOKING", "REVOKED")

    assert evidence.output_inspection.scanner_initialized is True
    assert tuple(inspection.surface for inspection in evidence.output_inspection.inspections) == (
        ClaudeOutputSurface.SUBSCRIPTION_BOOTSTRAP,
        ClaudeOutputSurface.ATTEMPT_1,
        ClaudeOutputSurface.ATTEMPT_2,
        ClaudeOutputSurface.TERMINAL_CONTROL,
    )
    assert all(
        inspection.inspection_completed and not inspection.secret_exposure_detected
        for inspection in evidence.output_inspection.inspections
    )
    assert capabilities.events.index("scanner:initialize") < capabilities.events.index(
        "scanner:inspect:subscription_bootstrap"
    )
    assert (
        capabilities.events.index("attempt-1:finish-revoke")
        < capabilities.events.index("credential-store:force-expire")
        < capabilities.events.index("attempt-2:activate")
    )
    assert (
        capabilities.events.index("credential-store:compare")
        < capabilities.events.index("credential-store:observe-confinement")
        < capabilities.events.index("routes:observe")
    )
    assert evidence.credential_confinement is capabilities.credential_confinement
    assert (
        evidence.environment_close_clock.deadline_monotonic
        - evidence.environment_close_clock.started_monotonic
        == 60
    )
    assert evidence.environment_close_clock.started_monotonic >= max(
        close.close_ended_monotonic for close in evidence.attempt_closes
    )
    assert evidence.environment_close_clock.termination_reason == "completed"
    assert evidence.environment_close_clock.hard_deadline_watchdog_armed is True
    assert evidence.environment_close_clock.cleanup_driver_reaped is True
    assert evidence.environment_close_clock.captured_output_drained is True
    assert capabilities.events[-1] == "cleanup"
    require_passing_claude_oauth_refresh_evidence(evidence)


def test_initial_credential_state_retains_optional_absence_without_blocking_attempts() -> None:
    clock = _Clock()
    capabilities = _Capabilities(clock)
    capabilities.credential_state = ClaudeCredentialStateEvidence(
        access_present=True,
        refresh_present=True,
        expiry_present=True,
        scopes_present=True,
        subscription_type_present=False,
        client_id_present=False,
    )

    evidence = execute_claude_oauth_refresh_check(
        _plan(_confirmed_gates()),
        capabilities,
        clock=clock,
    )

    assert evidence.initial_credential_state is capabilities.credential_state
    assert evidence.initial_credential_state.subscription_type_present is False
    assert evidence.initial_credential_state.client_id_present is False
    assert "attempt-1:run" in capabilities.events
    assert "attempt-2:run" in capabilities.events


def test_failed_force_window_blocks_attempt_two_and_still_closes_environment() -> None:
    clock = _Clock()
    capabilities = _Capabilities(clock)
    capabilities.force_expiry_proven = False

    with pytest.raises(ClaudeOAuthExecutionFailed) as raised:
        execute_claude_oauth_refresh_check(
            _plan(_confirmed_gates()),
            capabilities,
            clock=clock,
        )

    assert raised.value.kind == "credential_refresh_failed"
    assert raised.value.cleanup_evidence is capabilities.cleanup_evidence
    assert raised.value.inspected_output_surfaces == (
        ClaudeOutputSurface.SUBSCRIPTION_BOOTSTRAP,
        ClaudeOutputSurface.ATTEMPT_1,
        ClaudeOutputSurface.TERMINAL_CONTROL,
    )
    assert (
        capabilities.events.index("attempt-1:finish-revoke")
        < capabilities.events.index("credential-store:force-expire")
        < capabilities.events.index("scanner:inspect:terminal_control")
        < capabilities.events.index("cleanup")
    )
    assert "credential-store:capture:expired" not in capabilities.events
    assert not any(event.startswith("attempt-2:") for event in capabilities.events)


@pytest.mark.parametrize("attempt_id", ("attempt-1", "attempt-2"))
def test_every_attempt_uses_revoke_stop_drain_zero_seal_revoked_order(
    attempt_id: str,
) -> None:
    clock = _Clock()
    capabilities = _Capabilities(clock)

    execute_claude_oauth_refresh_check(_plan(_confirmed_gates()), capabilities, clock=clock)

    ordered = [
        f"{attempt_id}:begin-revoke",
        f"{attempt_id}:stop-processes",
        f"{attempt_id}:cancel-streams",
        f"{attempt_id}:drain-streams",
        f"{attempt_id}:observe-quiescence",
        f"{attempt_id}:seal-evidence",
        f"{attempt_id}:finish-revoke",
    ]
    indices = [capabilities.events.index(event) for event in ordered]
    assert indices == sorted(indices)


def test_normally_completed_provider_stream_may_have_zero_inflight_cancellations() -> None:
    clock = _Clock()
    capabilities = _Capabilities(clock)
    capabilities.cancelled_inflight_stream_count = 0

    evidence = execute_claude_oauth_refresh_check(
        _plan(_confirmed_gates()),
        capabilities,
        clock=clock,
    )

    assert tuple(
        close.model_cancelled_inflight_request_count for close in evidence.attempt_closes
    ) == (0, 0)
    assert all(
        close.model_streams_drained and close.oauth_streams_drained
        for close in evidence.attempt_closes
    )


def test_provider_exception_still_closes_the_attempt_and_preserves_independent_cleanup() -> None:
    clock = _Clock()
    capabilities = _Capabilities(clock)
    capabilities.fail_attempt = "attempt-2"
    capabilities.cleanup_evidence = replace(
        capabilities.cleanup_evidence,
        dns_forwarder_removed=False,
    )

    with pytest.raises(ClaudeOAuthExecutionFailed) as raised:
        execute_claude_oauth_refresh_check(
            _plan(_confirmed_gates()),
            capabilities,
            clock=clock,
        )

    assert raised.value.kind == "provider_attempt_failed_and_cleanup_unproven"
    assert raised.value.cleanup_evidence is capabilities.cleanup_evidence
    assert "attempt-2:begin-revoke" in capabilities.events
    assert "attempt-2:finish-revoke" in capabilities.events
    assert "scanner:inspect:attempt_2" in capabilities.events
    assert raised.value.inspected_output_surfaces == (
        ClaudeOutputSurface.SUBSCRIPTION_BOOTSTRAP,
        ClaudeOutputSurface.ATTEMPT_1,
        ClaudeOutputSurface.ATTEMPT_2,
        ClaudeOutputSurface.TERMINAL_CONTROL,
    )
    assert capabilities.events[-1] == "cleanup"


def test_bootstrap_failure_attempts_bootstrap_and_terminal_scans_before_cleanup() -> None:
    clock = _Clock()
    capabilities = _Capabilities(clock)
    capabilities.fail_bootstrap = True

    with pytest.raises(ClaudeOAuthExecutionFailed) as raised:
        execute_claude_oauth_refresh_check(
            _plan(_confirmed_gates()),
            capabilities,
            clock=clock,
        )

    assert raised.value.kind == "subscription_login_failed"
    assert raised.value.inspected_output_surfaces == (
        ClaudeOutputSurface.SUBSCRIPTION_BOOTSTRAP,
        ClaudeOutputSurface.TERMINAL_CONTROL,
    )
    assert capabilities.events.index("bootstrap:login") < capabilities.events.index(
        "scanner:inspect:subscription_bootstrap"
    )
    assert capabilities.events.index(
        "scanner:inspect:terminal_control"
    ) < capabilities.events.index("cleanup")


def test_typed_bootstrap_failure_preserves_only_the_sanitized_stage_kind() -> None:
    clock = _Clock()
    capabilities = _Capabilities(clock)
    capabilities.bootstrap_failure_kind = "one_time_handoff_rejected"

    with pytest.raises(ClaudeOAuthExecutionFailed) as raised:
        execute_claude_oauth_refresh_check(
            _plan(_confirmed_gates()),
            capabilities,
            clock=clock,
        )

    assert raised.value.kind == "subscription_login_one_time_handoff_rejected"
    assert raised.value.inspected_output_surfaces == (
        ClaudeOutputSurface.SUBSCRIPTION_BOOTSTRAP,
        ClaudeOutputSurface.TERMINAL_CONTROL,
    )
    assert capabilities.events[-1] == "cleanup"


@pytest.mark.parametrize("failing_stage", ("compare", "confinement", "routes"))
def test_late_control_failure_still_scans_terminal_output_before_cleanup(
    failing_stage: str,
) -> None:
    clock = _Clock()
    capabilities = _Capabilities(clock)
    capabilities.fail_compare = failing_stage == "compare"
    capabilities.fail_confinement = failing_stage == "confinement"
    capabilities.fail_routes = failing_stage == "routes"

    with pytest.raises(ClaudeOAuthExecutionFailed) as raised:
        execute_claude_oauth_refresh_check(
            _plan(_confirmed_gates()),
            capabilities,
            clock=clock,
        )

    assert (
        raised.value.kind
        == {
            "compare": "credential_refresh_failed",
            "confinement": "credential_confinement_failed",
            "routes": "provider_route_failed",
        }[failing_stage]
    )
    assert raised.value.inspected_output_surfaces[-1] is ClaudeOutputSurface.TERMINAL_CONTROL
    assert capabilities.events.index(
        "scanner:inspect:terminal_control"
    ) < capabilities.events.index("cleanup")


def test_secret_exposure_during_failure_scan_is_never_hidden_by_primary_failure() -> None:
    clock = _Clock()
    capabilities = _Capabilities(clock)
    capabilities.fail_routes = True
    capabilities.exposed_surface = ClaudeOutputSurface.TERMINAL_CONTROL

    with pytest.raises(ClaudeOAuthExecutionFailed) as raised:
        execute_claude_oauth_refresh_check(
            _plan(_confirmed_gates()),
            capabilities,
            clock=clock,
        )

    assert raised.value.kind == "provider_route_failed_and_output_inspection_unproven"
    assert ClaudeOutputSurface.TERMINAL_CONTROL not in (raised.value.inspected_output_surfaces)
    assert capabilities.events.index(
        "scanner:inspect:terminal_control"
    ) < capabilities.events.index("cleanup")


def test_nonzero_gateway_count_fails_before_seal_and_always_cleans_up() -> None:
    clock = _Clock()
    capabilities = _Capabilities(clock)
    capabilities.nonzero_gateway_attempt = "attempt-1"

    with pytest.raises(ClaudeOAuthExecutionFailed) as raised:
        execute_claude_oauth_refresh_check(
            _plan(_confirmed_gates()),
            capabilities,
            clock=clock,
        )

    assert raised.value.kind == "close_barrier_failed"
    assert "attempt-1:seal-evidence" not in capabilities.events
    assert "scanner:inspect:attempt_1" in capabilities.events
    assert "attempt-2:activate" not in capabilities.events
    assert capabilities.events[-1] == "cleanup"


def test_short_noncanonical_agent_deadline_exercises_timeout_without_waiting_7200_seconds() -> None:
    clock = _Clock()
    capabilities = _Capabilities(clock)
    plan = build_claude_oauth_refresh_plan(
        container_name="claude-agent-one",
        model_gateway_name="claude-model-gateway",
        oauth_gateway_name="claude-oauth-gateway",
        logical_session_id=UUID("12345678-1234-4234-8234-123456789abc"),
        context_challenge_id=UUID("aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"),
        close_timeout_seconds=30,
        environment_close_timeout_seconds=60,
        gates=_confirmed_gates(),
        agent_phase_timeout_seconds=1,
        noncanonical_diagnostic=True,
    )

    with pytest.raises(ClaudeOAuthExecutionFailed) as raised:
        execute_claude_oauth_refresh_check(plan, capabilities, clock=clock)

    assert raised.value.kind == "provider_attempt_failed"
    assert capabilities.requests[0].agent_phase_timeout_seconds == 1
    assert (
        capabilities.requests[0].agent_phase_deadline_monotonic
        - capabilities.requests[0].agent_phase_started_monotonic
        == 1
    )
    assert "attempt-1:finish-revoke" in capabilities.events
    assert capabilities.events.index("attempt-1:begin-revoke") < capabilities.events.index(
        "attempt-1:provider-forced-termination"
    )
    assert "attempt-2:activate" not in capabilities.events
    assert capabilities.events[-1] == "cleanup"


def test_host_watchdog_kills_and_reaps_an_uncooperative_process_group() -> None:
    capabilities = _RealProcessCapabilities()
    plan = build_claude_oauth_refresh_plan(
        container_name="claude-agent-one",
        model_gateway_name="claude-model-gateway",
        oauth_gateway_name="claude-oauth-gateway",
        logical_session_id=UUID("12345678-1234-4234-8234-123456789abc"),
        context_challenge_id=UUID("aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"),
        close_timeout_seconds=30,
        environment_close_timeout_seconds=60,
        gates=_confirmed_gates(),
        agent_phase_timeout_seconds=1,
        noncanonical_diagnostic=True,
    )

    started = time.monotonic()
    with pytest.raises(ClaudeOAuthExecutionFailed) as raised:
        execute_claude_oauth_refresh_check(
            plan,
            capabilities,
            clock=time.monotonic,
            sleeper=time.sleep,
        )
    elapsed = time.monotonic() - started

    assert raised.value.kind == "provider_attempt_failed"
    assert elapsed < 5
    assert capabilities.handle is not None
    assert capabilities.handle.terminated is True
    assert capabilities.handle.drained is True
    assert capabilities.handle.returncode is not None
    assert capabilities.events.index("attempt-1:begin-revoke") < capabilities.events.index(
        "attempt-1:provider-forced-termination"
    )
    assert raised.value.inspected_output_surfaces == (
        ClaudeOutputSurface.SUBSCRIPTION_BOOTSTRAP,
        ClaudeOutputSurface.ATTEMPT_1,
        ClaudeOutputSurface.TERMINAL_CONTROL,
    )
    assert capabilities.events[-1] == "cleanup"


def test_environment_close_has_an_independent_hard_deadline_and_reaps_its_driver() -> None:
    capabilities = _HangingEnvironmentCloseCapabilities()
    plan = replace(
        _plan(_confirmed_gates()),
        environment_close_timeout_seconds=1,
    )

    started = time.monotonic()
    with pytest.raises(ClaudeOAuthExecutionFailed) as raised:
        execute_claude_oauth_refresh_check(
            plan,
            capabilities,
            clock=time.monotonic,
            sleeper=time.sleep,
        )
    elapsed = time.monotonic() - started

    assert raised.value.kind == "cleanup_unproven"
    assert elapsed < 3
    close_clock = raised.value.environment_close_clock
    assert close_clock.deadline_monotonic - close_clock.started_monotonic == 1
    assert close_clock.termination_reason == "forced"
    assert close_clock.hard_deadline_watchdog_armed is True
    assert close_clock.cleanup_driver_forced_termination_requested is True
    assert close_clock.cleanup_driver_reaped is True
    assert close_clock.captured_output_drained is True
    assert close_clock.deadline_respected is True
    assert capabilities.environment_close_handle is not None
    assert capabilities.environment_close_handle.terminated is True
    assert capabilities.environment_close_handle.drained is True
    assert capabilities.environment_close_handle.returncode is not None
    assert capabilities.events[-2:] == [
        "environment-close:forced-termination",
        "environment-close:output-drained",
    ]


@pytest.mark.parametrize(
    "capability_type",
    (_BlockingAttemptStartCapabilities, _BlockingAttemptPollCapabilities),
)
def test_agent_hard_deadline_interrupts_blocking_control_calls(capability_type) -> None:
    capabilities = capability_type(time.monotonic)
    plan = replace(
        _plan(_confirmed_gates()),
        agent_phase_timeout_seconds=1,
        noncanonical_diagnostic=True,
    )

    started = time.monotonic()
    with pytest.raises(ClaudeOAuthExecutionFailed) as raised:
        execute_claude_oauth_refresh_check(
            plan,
            capabilities,
            clock=time.monotonic,
            sleeper=time.sleep,
        )
    elapsed = time.monotonic() - started

    assert raised.value.kind == "provider_attempt_failed"
    assert elapsed < 4
    assert "attempt-1:begin-revoke" in capabilities.events
    assert "attempt-1:finish-revoke" in capabilities.events
    assert capabilities.events[-1] == "cleanup"


def test_close_barrier_hard_deadline_interrupts_blocking_seal() -> None:
    capabilities = _BlockingSealCapabilities(time.monotonic)
    plan = replace(_plan(_confirmed_gates()), close_timeout_seconds=1)

    started = time.monotonic()
    with pytest.raises(ClaudeOAuthExecutionFailed) as raised:
        execute_claude_oauth_refresh_check(
            plan,
            capabilities,
            clock=time.monotonic,
            sleeper=time.sleep,
        )
    elapsed = time.monotonic() - started

    assert raised.value.kind == "close_barrier_failed"
    assert elapsed < 4
    assert "attempt-1:blocking-seal" in capabilities.events
    assert "attempt-1:finish-revoke" not in capabilities.events
    assert capabilities.events[-1] == "cleanup"


def test_environment_close_hard_deadline_interrupts_blocking_start_and_reaps_driver() -> None:
    capabilities = _BlockingEnvironmentStartCapabilities()
    plan = replace(_plan(_confirmed_gates()), environment_close_timeout_seconds=1)

    started = time.monotonic()
    with pytest.raises(ClaudeOAuthExecutionFailed) as raised:
        execute_claude_oauth_refresh_check(
            plan,
            capabilities,
            clock=time.monotonic,
            sleeper=time.sleep,
        )
    elapsed = time.monotonic() - started

    assert raised.value.kind == "cleanup_unproven"
    assert elapsed < 3
    assert capabilities.environment_close_handle is not None
    assert capabilities.environment_close_handle.terminated is True
    assert capabilities.environment_close_handle.drained is True
    assert capabilities.environment_close_handle.returncode is not None
    assert raised.value.environment_close_clock.hard_deadline_watchdog_armed is True
    assert raised.value.environment_close_clock.cleanup_driver_forced_termination_requested is True


def test_execution_outside_main_thread_is_blocked_before_any_side_effect() -> None:
    captured: list[ClaudeOAuthExecutionBlocked] = []
    clock = _Clock()
    capabilities = _Capabilities(clock)

    def execute() -> None:
        try:
            execute_claude_oauth_refresh_check(
                _plan(_confirmed_gates()),
                capabilities,
                clock=clock,
            )
        except ClaudeOAuthExecutionBlocked as error:
            captured.append(error)

    worker = threading.Thread(target=execute)
    worker.start()
    worker.join(timeout=3)

    assert worker.is_alive() is False
    assert len(captured) == 1
    assert captured[0].open_gates == ("host_hard_deadline_watchdog",)
    assert capabilities.events == []


def test_existing_host_timer_blocks_execution_before_any_side_effect() -> None:
    clock = _Clock()
    capabilities = _Capabilities(clock)
    signal.setitimer(signal.ITIMER_REAL, 10.0)
    try:
        with pytest.raises(ClaudeOAuthExecutionBlocked) as raised:
            execute_claude_oauth_refresh_check(
                _plan(_confirmed_gates()),
                capabilities,
                clock=clock,
            )
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0.0)

    assert raised.value.open_gates == ("host_hard_deadline_watchdog",)
    assert capabilities.events == []


def test_agent_clock_starts_before_grant_activation_and_activation_consumes_deadline() -> None:
    clock = _Clock()
    capabilities = _Capabilities(clock)
    capabilities.activation_advance_seconds = 2.0
    plan = build_claude_oauth_refresh_plan(
        container_name="claude-agent-one",
        model_gateway_name="claude-model-gateway",
        oauth_gateway_name="claude-oauth-gateway",
        logical_session_id=UUID("12345678-1234-4234-8234-123456789abc"),
        context_challenge_id=UUID("aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"),
        close_timeout_seconds=30,
        environment_close_timeout_seconds=60,
        gates=_confirmed_gates(),
        agent_phase_timeout_seconds=1,
        noncanonical_diagnostic=True,
    )

    with pytest.raises(ClaudeOAuthExecutionFailed) as raised:
        execute_claude_oauth_refresh_check(plan, capabilities, clock=clock)

    assert raised.value.kind == "provider_attempt_failed"
    assert capabilities.requests == []
    assert capabilities.events.index("attempt-1:activate") < capabilities.events.index(
        "attempt-1:begin-revoke"
    )
    assert capabilities.events[-1] == "cleanup"


def test_terminal_validator_rejects_missing_bootstrap_inspection_or_cleanup_proof() -> None:
    clock = _Clock()
    evidence = execute_claude_oauth_refresh_check(
        _plan(_confirmed_gates()),
        _Capabilities(clock),
        clock=clock,
    )
    bootstrap = evidence.output_inspection.inspections[0]
    exposed_bootstrap = replace(bootstrap, secret_exposure_detected=True)
    bad_output = replace(
        evidence.output_inspection,
        inspections=(
            exposed_bootstrap,
            *evidence.output_inspection.inspections[1:],
        ),
    )

    with pytest.raises(ValueError, match="subscription login"):
        require_passing_claude_oauth_refresh_evidence(
            replace(
                evidence,
                subscription_login=replace(
                    evidence.subscription_login,
                    pinned_authorization_query_shape_validated=False,
                ),
            )
        )
    with pytest.raises(ValueError, match="output inspection"):
        require_passing_claude_oauth_refresh_evidence(
            replace(evidence, output_inspection=bad_output)
        )
    with pytest.raises(ValueError, match="cleanup"):
        require_passing_claude_oauth_refresh_evidence(
            replace(
                evidence,
                cleanup=replace(evidence.cleanup, credential_store_destroyed=False),
            )
        )
    with pytest.raises(ValueError, match="cleanup"):
        require_passing_claude_oauth_refresh_evidence(
            replace(
                evidence,
                cleanup=replace(evidence.cleanup, oauth_gateway_removed=False),
            )
        )


@pytest.mark.parametrize(
    "kind",
    tuple(ClaudeOAuthRefreshEvidenceRejectionKind),
)
def test_final_validator_uses_one_closed_secret_free_kind_per_rejection_stage(
    kind: ClaudeOAuthRefreshEvidenceRejectionKind,
) -> None:
    clock = _Clock()
    evidence = execute_claude_oauth_refresh_check(
        _plan(_confirmed_gates()),
        _Capabilities(clock),
        clock=clock,
    )
    rejected = _evidence_rejected_at(evidence, kind)

    with pytest.raises(ClaudeOAuthRefreshEvidenceRejection) as raised:
        require_passing_claude_oauth_refresh_evidence(rejected)  # type: ignore[arg-type]

    assert raised.value.kind is kind
    if kind is ClaudeOAuthRefreshEvidenceRejectionKind.EVIDENCE_TYPE_INVALID:
        assert isinstance(raised.value, TypeError)
    else:
        assert isinstance(
            raised.value,
            ClaudeOAuthRefreshEvidenceValidationError,
        )
    assert kind.value.replace("_", "").isalnum()
    assert "sk-ant-final-validator-secret" not in str(raised.value)
    assert "https://" not in str(raised.value)


def test_tools_reports_the_typed_final_validator_kind_from_the_real_path() -> None:
    clock = _Clock()
    capabilities = _Capabilities(clock)
    capabilities.credential_refresh = replace(
        capabilities.credential_refresh,
        refreshed_access_rotated=False,
    )

    with pytest.raises(ClaudeOAuthExecutionFailed) as raised:
        execute_claude_oauth_refresh_check(
            _plan(_confirmed_gates()),
            capabilities,
            clock=clock,
        )

    assert raised.value.kind == "terminal_evidence_refreshed_access_rotated_false"
    assert capabilities.events[-1] == "cleanup"


@pytest.mark.parametrize("error_type", (TypeError, ValueError))
def test_unknown_final_validator_errors_remain_generic_and_secret_free(
    monkeypatch: pytest.MonkeyPatch,
    error_type: type[Exception],
) -> None:
    secret = (
        "sk-ant-unknown-validator-secret " "https://provider.example/callback?code=one-time-secret"
    )

    def reject_with_unknown_error(
        _evidence: ClaudeOAuthRefreshEvidence,
    ) -> ClaudeOAuthRefreshEvidence:
        raise error_type(secret)

    monkeypatch.setattr(
        oauth_execution,
        "require_passing_claude_oauth_refresh_evidence",
        reject_with_unknown_error,
    )
    clock = _Clock()

    with pytest.raises(ClaudeOAuthExecutionFailed) as raised:
        execute_claude_oauth_refresh_check(
            _plan(_confirmed_gates()),
            _Capabilities(clock),
            clock=clock,
        )

    assert raised.value.kind == "terminal_evidence_failed"
    assert str(raised.value) == "terminal_evidence_failed"
    assert secret not in str(raised.value)
    assert "code=one-time-secret" not in str(raised.value)


def _evidence_rejected_at(
    evidence: ClaudeOAuthRefreshEvidence,
    kind: ClaudeOAuthRefreshEvidenceRejectionKind,
) -> object:
    if kind is ClaudeOAuthRefreshEvidenceRejectionKind.EVIDENCE_TYPE_INVALID:
        return object()
    if kind is ClaudeOAuthRefreshEvidenceRejectionKind.PROVIDER_INVALID:
        return replace(evidence, provider=object())  # type: ignore[arg-type]
    if kind is ClaudeOAuthRefreshEvidenceRejectionKind.CREDENTIAL_STORE_INITIALIZATION_UNPROVEN:
        return replace(evidence, credential_store_initialized=False)
    if kind is ClaudeOAuthRefreshEvidenceRejectionKind.CREDENTIAL_CAPTURE_PHASES_INCOMPLETE:
        return replace(evidence, credential_capture_phases=("baseline",))
    if kind is ClaudeOAuthRefreshEvidenceRejectionKind.SUBSCRIPTION_LOGIN_INCOMPLETE:
        return replace(
            evidence,
            subscription_login=replace(
                evidence.subscription_login,
                official_claudeai_flow_used=False,
            ),
        )
    if kind is ClaudeOAuthRefreshEvidenceRejectionKind.INITIAL_CREDENTIAL_STATE_INCOMPLETE:
        return replace(
            evidence,
            initial_credential_state=replace(
                evidence.initial_credential_state,
                access_present=False,
            ),
        )
    if kind is ClaudeOAuthRefreshEvidenceRejectionKind.ATTEMPT_COLLECTION_INCOMPLETE:
        return replace(evidence, attempts=(evidence.attempts[0],))  # type: ignore[arg-type]
    if kind is ClaudeOAuthRefreshEvidenceRejectionKind.PROVIDER_SESSION_CONTINUITY_INCOMPLETE:
        return replace(
            evidence,
            attempts=(
                replace(evidence.attempts[0], completed=False),
                evidence.attempts[1],
            ),
        )
    if kind is ClaudeOAuthRefreshEvidenceRejectionKind.CLOCK_OR_CLOSE_COLLECTION_INCOMPLETE:
        return replace(
            evidence,
            agent_phase_clocks=(evidence.agent_phase_clocks[0],),  # type: ignore[arg-type]
        )
    if kind is ClaudeOAuthRefreshEvidenceRejectionKind.INDEPENDENT_CLOCKS_UNPROVEN:
        return replace(
            evidence,
            agent_phase_clocks=(
                replace(
                    evidence.agent_phase_clocks[0],
                    termination_reason="error",
                ),
                evidence.agent_phase_clocks[1],
            ),
        )
    if kind is ClaudeOAuthRefreshEvidenceRejectionKind.CREDENTIAL_REFRESH_INVALID:
        return replace(evidence, credential_refresh=object())  # type: ignore[arg-type]
    if kind is ClaudeOAuthRefreshEvidenceRejectionKind.CREDENTIAL_CHANGED_BY_FORCED_EXPIRY_FALSE:
        return replace(
            evidence,
            credential_refresh=replace(
                evidence.credential_refresh,
                credential_changed_by_forced_expiry=False,
            ),
        )
    if kind is ClaudeOAuthRefreshEvidenceRejectionKind.CREDENTIAL_CHANGED_BY_PROVIDER_REFRESH_FALSE:
        return replace(
            evidence,
            credential_refresh=replace(
                evidence.credential_refresh,
                credential_changed_by_provider_refresh=False,
            ),
        )
    if kind is ClaudeOAuthRefreshEvidenceRejectionKind.CREDENTIAL_CONFINEMENT_INVALID:
        return replace(evidence, credential_confinement=object())  # type: ignore[arg-type]
    confinement_false_fields = {
        ClaudeOAuthRefreshEvidenceRejectionKind.NONCREDENTIAL_WRITABLE_ROOTS_UNCHANGED_DURING_FORCED_EXPIRY_FALSE: (  # noqa: E501
            "noncredential_writable_roots_unchanged_during_forced_expiry",
            False,
        ),
        ClaudeOAuthRefreshEvidenceRejectionKind.AGENT_ROOTFS_READ_ONLY_FALSE: (
            "agent_rootfs_read_only",
            False,
        ),
        ClaudeOAuthRefreshEvidenceRejectionKind.DECLARED_WRITABLE_TMPFS_TOPOLOGY_EXACT_FALSE: (  # noqa: E501
            "declared_writable_tmpfs_topology_exact",
            False,
        ),
        ClaudeOAuthRefreshEvidenceRejectionKind.HOST_MOUNTS_ABSENT_FALSE: (
            "host_mounts_absent",
            False,
        ),
        ClaudeOAuthRefreshEvidenceRejectionKind.NONCREDENTIAL_WRITABLE_ROOTS_SCAN_COMPLETED_FALSE: (  # noqa: E501
            "noncredential_writable_roots_scan_completed",
            False,
        ),
        ClaudeOAuthRefreshEvidenceRejectionKind.NONCREDENTIAL_WRITABLE_ROOTS_KNOWN_SECRET_EXPOSURE_DETECTED_TRUE: (  # noqa: E501
            "noncredential_writable_roots_known_secret_exposure_detected",
            True,
        ),
    }
    if kind in confinement_false_fields:
        field_name, field_value = confinement_false_fields[kind]
        return replace(
            evidence,
            credential_confinement=replace(
                evidence.credential_confinement,
                **{field_name: field_value},
            ),
        )
    if kind is ClaudeOAuthRefreshEvidenceRejectionKind.REFRESHED_ACCESS_ROTATED_FALSE:
        return replace(
            evidence,
            credential_refresh=replace(
                evidence.credential_refresh,
                refreshed_access_rotated=False,
            ),
        )
    if kind is ClaudeOAuthRefreshEvidenceRejectionKind.REFRESHED_EXPIRY_ROTATED_FALSE:
        return replace(
            evidence,
            credential_refresh=replace(
                evidence.credential_refresh,
                refreshed_expiry_rotated=False,
            ),
        )
    if kind is ClaudeOAuthRefreshEvidenceRejectionKind.REFRESH_TOKEN_ROTATION_OBSERVATION_INVALID:
        refresh = replace(evidence.credential_refresh)
        object.__setattr__(
            refresh,
            "refresh_token_rotated",
            "sk-ant-final-validator-secret",
        )
        return replace(evidence, credential_refresh=refresh)
    if kind is ClaudeOAuthRefreshEvidenceRejectionKind.PROVIDER_ROUTES_INVALID:
        return replace(evidence, provider_routes=object())  # type: ignore[arg-type]
    if kind is ClaudeOAuthRefreshEvidenceRejectionKind.SUBSCRIPTION_LOGIN_ROUTE_UNOBSERVED:
        return replace(
            evidence,
            provider_routes=replace(
                evidence.provider_routes,
                subscription_login_route_observed=False,
            ),
        )
    if kind is ClaudeOAuthRefreshEvidenceRejectionKind.MODEL_ROUTES_FOR_ATTEMPTS_INCOMPLETE:
        return replace(
            evidence,
            provider_routes=replace(
                evidence.provider_routes,
                model_route_observed_for_attempts=(True, False),
            ),
        )
    if kind is ClaudeOAuthRefreshEvidenceRejectionKind.OAUTH_REFRESH_ROUTE_UNOBSERVED:
        return replace(
            evidence,
            provider_routes=replace(
                evidence.provider_routes,
                oauth_refresh_route_observed=False,
            ),
        )
    if kind is ClaudeOAuthRefreshEvidenceRejectionKind.DIRECT_MODEL_ROUTE_NOT_DENIED:
        return replace(
            evidence,
            provider_routes=replace(
                evidence.provider_routes,
                direct_model_route_denied=False,
            ),
        )
    if kind is ClaudeOAuthRefreshEvidenceRejectionKind.DIRECT_OAUTH_ROUTE_NOT_DENIED:
        return replace(
            evidence,
            provider_routes=replace(
                evidence.provider_routes,
                direct_oauth_route_denied=False,
            ),
        )
    if kind is ClaudeOAuthRefreshEvidenceRejectionKind.GENERAL_NETWORK_NOT_DENIED:
        return replace(
            evidence,
            provider_routes=replace(
                evidence.provider_routes,
                general_network_denied=False,
            ),
        )
    if kind is ClaudeOAuthRefreshEvidenceRejectionKind.OUTPUT_INSPECTION_INCOMPLETE:
        first = evidence.output_inspection.inspections[0]
        return replace(
            evidence,
            output_inspection=replace(
                evidence.output_inspection,
                inspections=(
                    replace(first, secret_exposure_detected=True),
                    *evidence.output_inspection.inspections[1:],
                ),
            ),
        )
    if kind is ClaudeOAuthRefreshEvidenceRejectionKind.CLEANUP_INCOMPLETE:
        return replace(
            evidence,
            cleanup=replace(
                evidence.cleanup,
                credential_store_destroyed=False,
            ),
        )
    if kind is ClaudeOAuthRefreshEvidenceRejectionKind.ENVIRONMENT_CLOSE_INCOMPLETE:
        return replace(
            evidence,
            environment_close_clock=replace(
                evidence.environment_close_clock,
                termination_reason="error",
            ),
        )
    raise AssertionError(f"unhandled rejection kind: {kind.value}")


def _plan(gates: ClaudeOAuthExecutionGates):
    return build_claude_oauth_refresh_plan(
        container_name="claude-agent-one",
        model_gateway_name="claude-model-gateway",
        oauth_gateway_name="claude-oauth-gateway",
        logical_session_id=UUID("12345678-1234-4234-8234-123456789abc"),
        context_challenge_id=UUID("aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"),
        close_timeout_seconds=30,
        environment_close_timeout_seconds=60,
        gates=gates,
    )


def _confirmed_gates() -> ClaudeOAuthExecutionGates:
    return ClaudeOAuthExecutionGates(
        subscription_login_handoff=ClaudeGateDecision.CONFIRMED,
        bootstrap_secret_relay=ClaudeGateDecision.CONFIRMED,
        credential_materialization=ClaudeGateDecision.CONFIRMED,
        provider_session_resume=ClaudeGateDecision.CONFIRMED,
        stream_output_contract=ClaudeGateDecision.CONFIRMED,
        route_gates=tuple(
            ClaudeProviderRouteGate(
                route=route,
                decision=ClaudeGateDecision.CONFIRMED,
            )
            for route in ClaudeProviderRoute
        ),
    )
