"""Concrete Claude RawIO, Docker attempt and environment-close capabilities."""

from __future__ import annotations

import json
import math
import os
import selectors
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from contextlib import suppress
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any

from agent_memory_lab.implementations.agents.claude_code.agent import (
    _parse_claude_code_turn,
)
from tools.feasibility_checks._support.sensitive_output_inspector import (
    SensitiveOutputInspection,
)
from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh.bootstrap_relay import (  # noqa: E501
    ClaudeBootstrapRelayFailed,
    execute_claude_subscription_bootstrap_relay,
)
from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh.check import (  # noqa: E501
    build_claude_attempt_exec_arguments,
)
from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh.credential_store import (  # noqa: E501
    PRODUCTION_CLAUDE_CREDENTIAL_STORE,
    ClaudeContainerBootstrapSecretRegistrar,
    ClaudeContainerCredentialOutputScanner,
    ClaudeCredentialStoreAction,
    ClaudeCredentialStorePhase,
    build_claude_credential_store_exec_arguments,
)
from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh.live_environment import (  # noqa: E501
    ClaudeDeclaredGatewayEnvironment,
)
from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh.live_gateway import (  # noqa: E501
    ClaudeGatewayAttemptEvidence,
    ClaudeGatewayBootstrapAbortEvidence,
    parse_claude_gateway_attempt_evidence,
    parse_claude_gateway_bootstrap_abort_evidence,
    parse_claude_gateway_bootstrap_evidence,
    parse_claude_gateway_observation,
)
from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh.live_raw_io import (  # noqa: E501
    BrowserRelay,
    ClaudeCliBootstrapRawIO,
    HandoffReader,
)
from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh.oauth_execution import (  # noqa: E501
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
    ClaudeGatewayCancellationEvidence,
    ClaudeOutputSurface,
    ClaudeProvider,
    ClaudeProviderRouteEvidence,
    ClaudeStreamDrainEvidence,
    ClaudeSubscriptionLoginEvidence,
    ClaudeSubscriptionLoginFailed,
    required_claude_credential_state_present,
)
from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh.ready_reuse_diagnostics import (  # noqa: E501
    ClaudeReadyReuseMaterializationRuntimeObservation,
    parse_claude_materialization_runtime_observation,
)

# The container scanner inserts one separator byte between stdout and stderr.
_MAXIMUM_ATTEMPT_OUTPUT_BYTES = (16 * 1024 * 1024) - 1
_MAXIMUM_TERMINAL_OUTPUT_BYTES = 8 * 1024 * 1024
_MAXIMUM_PROJECT_OAUTH_CONTROL_OUTPUT_BYTES = 4 * 1024
_MAXIMUM_CLEANUP_OUTPUT_BYTES = 1024 * 1024
_ATTEMPT_IDS = frozenset({"attempt-1", "attempt-2"})
_CLEANUP_FIELDS = {
    "agent_container_removed",
    "credential_store_destroyed",
    "model_gateway_removed",
    "oauth_gateway_removed",
    "usage_source_removed",
    "dns_forwarder_removed",
    "networks_removed",
    "captured_output_destroyed",
    "cleanup_control_output_inspected",
    "cleanup_control_output_secret_free",
}


class _ClaudeOutputLimitExceeded(RuntimeError):
    pass


class ClaudeDockerExecAttemptHandle:
    """Non-blocking, bounded handle for one fixed ``docker exec claude`` process."""

    def __init__(
        self,
        *,
        process: subprocess.Popen[bytes],
        request: ClaudeAttemptRequest,
        output_sink: Callable[[ClaudeOutputSurface, bytes, bytes], None],
        revoking_probe: Callable[[str], bool],
    ) -> None:
        if not isinstance(process, subprocess.Popen):
            raise TypeError("process must be a subprocess.Popen")
        if not isinstance(request, ClaudeAttemptRequest):
            raise TypeError("request must be a ClaudeAttemptRequest")
        if not callable(output_sink) or not callable(revoking_probe):
            raise TypeError("attempt handle callbacks must be callable")
        if process.stdout is None or process.stderr is None:
            raise ValueError("attempt process requires captured output pipes")
        os.set_blocking(process.stdout.fileno(), False)
        os.set_blocking(process.stderr.fileno(), False)
        self._process = process
        self._request = request
        self._surface = (
            ClaudeOutputSurface.ATTEMPT_1
            if request.attempt_number == 1
            else ClaudeOutputSurface.ATTEMPT_2
        )
        self._output_sink = output_sink
        self._revoking_probe = revoking_probe
        self._stdout = bytearray()
        self._stderr = bytearray()
        self._output_delivered = False
        self._reaped = False
        self._observation: ClaudeAttemptObservation | None = None
        self._output_limit_failed = False

    def __repr__(self) -> str:
        return f"ClaudeDockerExecAttemptHandle({self._request.attempt_id}, <bounded>)"

    @property
    def process_reaped(self) -> bool:
        return self._reaped

    @property
    def raw_buffer_byte_count(self) -> int:
        return len(self._stdout) + len(self._stderr)

    def poll(self) -> ClaudeAttemptObservation | None:
        if self._observation is not None:
            raise RuntimeError("Claude attempt observation was already returned")
        try:
            self._drain_ready()
        except _ClaudeOutputLimitExceeded:
            self._record_output_limit_failure()
            raise RuntimeError("Claude attempt output exceeded its limit") from None
        if self._process.poll() is None:
            return None
        self._drain_to_eof()
        self._process.wait(timeout=0)
        self._reaped = True
        stdout = bytes(self._stdout)
        stderr = bytes(self._stderr)
        self._deliver_output(stdout, stderr)
        self._close_pipes()
        if self._process.returncode != 0:
            raise RuntimeError("Claude attempt process exited unsuccessfully")
        observation = _parse_attempt_observation(self._request, stdout)
        self._observation = observation
        return observation

    def terminate_process_group(self, timeout_seconds: float) -> bool:
        _require_timeout(timeout_seconds)
        if not self._revoking_probe(self._request.attempt_id):
            raise RuntimeError("Claude AttemptGrant is not REVOKING")
        if self._process.poll() is None:
            with suppress(ProcessLookupError):
                os.killpg(self._process.pid, signal.SIGKILL)
        try:
            self._process.wait(timeout=timeout_seconds)
            self._reaped = True
            return True
        except subprocess.TimeoutExpired:
            return False

    def drain_captured_output(self, timeout_seconds: float) -> bool:
        _require_timeout(timeout_seconds)
        if self._output_delivered and self._reaped:
            self._close_pipes()
            return self.raw_buffer_byte_count == 0
        deadline = time.monotonic() + timeout_seconds
        while self._process.poll() is None and time.monotonic() < deadline:
            if self._output_limit_failed:
                self._discard_ready()
            else:
                try:
                    self._drain_ready()
                except _ClaudeOutputLimitExceeded:
                    self._record_output_limit_failure()
            time.sleep(min(0.01, max(0.0, deadline - time.monotonic())))
        if self._process.poll() is None:
            return False
        if self._output_limit_failed:
            self._discard_to_eof()
        else:
            try:
                self._drain_to_eof()
            except _ClaudeOutputLimitExceeded:
                self._record_output_limit_failure()
                self._discard_to_eof()
        try:
            self._process.wait(timeout=0)
            self._reaped = True
        except subprocess.TimeoutExpired:
            return False
        self._deliver_output(bytes(self._stdout), bytes(self._stderr))
        self._close_pipes()
        return self.raw_buffer_byte_count == 0

    def _drain_ready(self) -> None:
        assert self._process.stdout is not None
        assert self._process.stderr is not None
        with selectors.DefaultSelector() as selector:
            selector.register(self._process.stdout, selectors.EVENT_READ, self._stdout)
            selector.register(self._process.stderr, selectors.EVENT_READ, self._stderr)
            events = selector.select(0)
        for key, _mask in events:
            _read_bounded_pipe(
                key.fileobj.fileno(),
                key.data,
                maximum_bytes=_MAXIMUM_ATTEMPT_OUTPUT_BYTES,
                combined_size=lambda: len(self._stdout) + len(self._stderr),
            )

    def _drain_to_eof(self) -> None:
        assert self._process.stdout is not None
        assert self._process.stderr is not None
        for stream, target in (
            (self._process.stdout, self._stdout),
            (self._process.stderr, self._stderr),
        ):
            while _read_bounded_pipe(
                stream.fileno(),
                target,
                maximum_bytes=_MAXIMUM_ATTEMPT_OUTPUT_BYTES,
                combined_size=lambda: len(self._stdout) + len(self._stderr),
            ):
                pass

    def _deliver_output(self, stdout: bytes, stderr: bytes) -> None:
        if self._output_delivered:
            return
        try:
            self._output_sink(self._surface, stdout, stderr)
        finally:
            _wipe(self._stdout)
            _wipe(self._stderr)
            self._output_delivered = True

    def _record_output_limit_failure(self) -> None:
        _wipe(self._stdout)
        _wipe(self._stderr)
        self._output_limit_failed = True
        if not self._output_delivered:
            try:
                self._output_sink(
                    self._surface,
                    b"claude_attempt_output_limit_exceeded",
                    b"",
                )
            finally:
                self._output_delivered = True

    def _discard_ready(self) -> None:
        assert self._process.stdout is not None
        assert self._process.stderr is not None
        with selectors.DefaultSelector() as selector:
            selector.register(self._process.stdout, selectors.EVENT_READ)
            selector.register(self._process.stderr, selectors.EVENT_READ)
            events = selector.select(0)
        for key, _mask in events:
            with suppress(BlockingIOError):
                os.read(key.fileobj.fileno(), 64 * 1024)

    def _discard_to_eof(self) -> None:
        assert self._process.stdout is not None
        assert self._process.stderr is not None
        for stream in (self._process.stdout, self._process.stderr):
            while True:
                try:
                    chunk = os.read(stream.fileno(), 64 * 1024)
                except BlockingIOError:
                    break
                if not chunk:
                    break

    def _close_pipes(self) -> None:
        for stream in (self._process.stdout, self._process.stderr):
            if stream is not None and not stream.closed:
                stream.close()


class ClaudeEnvironmentCloseSubprocessHandle:
    """Non-blocking fixed cleanup-driver handle with strict terminal parsing."""

    def __init__(self, *, process: subprocess.Popen[bytes]) -> None:
        if not isinstance(process, subprocess.Popen):
            raise TypeError("process must be a subprocess.Popen")
        if process.stdout is None or process.stderr is None:
            raise ValueError("cleanup driver requires captured output pipes")
        os.set_blocking(process.stdout.fileno(), False)
        os.set_blocking(process.stderr.fileno(), False)
        self._process = process
        self._stdout = bytearray()
        self._stderr = bytearray()
        self._observation: ClaudeEnvironmentCloseObservation | None = None
        self._reaped = False
        self._output_limit_failed = False

    def poll(self) -> ClaudeEnvironmentCloseObservation | None:
        if self._observation is not None:
            raise RuntimeError("cleanup observation was already returned")
        try:
            self._drain_ready()
        except _ClaudeOutputLimitExceeded:
            self._output_limit_failed = True
            self._wipe_output()
            raise RuntimeError("Claude cleanup output exceeded its limit") from None
        if self._process.poll() is None:
            return None
        try:
            self._drain_to_eof()
        except _ClaudeOutputLimitExceeded:
            self._output_limit_failed = True
            self._wipe_output()
            raise RuntimeError("Claude cleanup output exceeded its limit") from None
        self._process.wait(timeout=0)
        self._reaped = True
        if self._process.returncode != 0 or self._stderr:
            self._wipe_output()
            raise RuntimeError("Claude cleanup driver failed")
        cleanup = _parse_cleanup_evidence(bytes(self._stdout))
        self._wipe_output()
        self._close_pipes()
        self._observation = ClaudeEnvironmentCloseObservation(
            cleanup=cleanup,
            cleanup_driver_reaped=True,
            captured_output_drained=True,
            hard_deadline_watchdog_armed=True,
        )
        return self._observation

    def terminate_process_group(self, timeout_seconds: float) -> bool:
        _require_timeout(timeout_seconds)
        if self._process.poll() is None:
            with suppress(ProcessLookupError):
                os.killpg(self._process.pid, signal.SIGKILL)
        try:
            self._process.wait(timeout=timeout_seconds)
            self._reaped = True
            return True
        except subprocess.TimeoutExpired:
            return False

    def drain_captured_output(self, timeout_seconds: float) -> bool:
        _require_timeout(timeout_seconds)
        deadline = time.monotonic() + timeout_seconds
        while self._process.poll() is None and time.monotonic() < deadline:
            if self._output_limit_failed:
                self._discard_ready()
            else:
                try:
                    self._drain_ready()
                except _ClaudeOutputLimitExceeded:
                    self._output_limit_failed = True
                    self._wipe_output()
            time.sleep(min(0.01, max(0.0, deadline - time.monotonic())))
        if self._process.poll() is None:
            return False
        if self._output_limit_failed:
            self._discard_to_eof()
        else:
            try:
                self._drain_to_eof()
            except _ClaudeOutputLimitExceeded:
                self._output_limit_failed = True
                self._wipe_output()
                self._discard_to_eof()
        self._wipe_output()
        self._close_pipes()
        return True

    def _drain_ready(self) -> None:
        assert self._process.stdout is not None
        assert self._process.stderr is not None
        with selectors.DefaultSelector() as selector:
            selector.register(self._process.stdout, selectors.EVENT_READ, self._stdout)
            selector.register(self._process.stderr, selectors.EVENT_READ, self._stderr)
            events = selector.select(0)
        for key, _mask in events:
            _read_bounded_pipe(
                key.fileobj.fileno(),
                key.data,
                maximum_bytes=_MAXIMUM_CLEANUP_OUTPUT_BYTES,
                combined_size=lambda: len(self._stdout) + len(self._stderr),
            )

    def _drain_to_eof(self) -> None:
        assert self._process.stdout is not None
        assert self._process.stderr is not None
        for stream, target in (
            (self._process.stdout, self._stdout),
            (self._process.stderr, self._stderr),
        ):
            while _read_bounded_pipe(
                stream.fileno(),
                target,
                maximum_bytes=_MAXIMUM_CLEANUP_OUTPUT_BYTES,
                combined_size=lambda: len(self._stdout) + len(self._stderr),
            ):
                pass

    def _wipe_output(self) -> None:
        _wipe(self._stdout)
        _wipe(self._stderr)

    def _discard_ready(self) -> None:
        assert self._process.stdout is not None
        assert self._process.stderr is not None
        with selectors.DefaultSelector() as selector:
            selector.register(self._process.stdout, selectors.EVENT_READ)
            selector.register(self._process.stderr, selectors.EVENT_READ)
            events = selector.select(0)
        for key, _mask in events:
            with suppress(BlockingIOError):
                os.read(key.fileobj.fileno(), 64 * 1024)

    def _discard_to_eof(self) -> None:
        assert self._process.stdout is not None
        assert self._process.stderr is not None
        for stream in (self._process.stdout, self._process.stderr):
            while True:
                try:
                    chunk = os.read(stream.fileno(), 64 * 1024)
                except BlockingIOError:
                    break
                if not chunk:
                    break

    def _close_pipes(self) -> None:
        for stream in (self._process.stdout, self._process.stderr):
            if stream is not None and not stream.closed:
                stream.close()


class ClaudeDeclaredGatewaysLiveCapabilities:
    """Fixed implementation of ``ClaudeOAuthExecutionCapabilities``."""

    def __init__(
        self,
        *,
        environment: ClaudeDeclaredGatewayEnvironment,
        browser_relay: BrowserRelay,
        handoff_reader: HandoffReader,
        process_factory: Callable[..., subprocess.Popen[bytes]] = subprocess.Popen,
        cleanup_process_factory: Callable[..., subprocess.Popen[bytes]] = subprocess.Popen,
        binary_runner: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run,
        clock: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        if not isinstance(environment, ClaudeDeclaredGatewayEnvironment):
            raise TypeError("environment must be a ClaudeDeclaredGatewayEnvironment")
        if not environment.opened:
            raise ValueError("Claude live environment must be open")
        for callback, label in (
            (browser_relay, "browser_relay"),
            (handoff_reader, "handoff_reader"),
            (process_factory, "process_factory"),
            (cleanup_process_factory, "cleanup_process_factory"),
            (binary_runner, "binary_runner"),
            (clock, "clock"),
            (sleeper, "sleeper"),
        ):
            if not callable(callback):
                raise TypeError(f"{label} must be callable")
        self._environment = environment
        self._browser_relay = browser_relay
        self._handoff_reader = handoff_reader
        self._process_factory = process_factory
        self._cleanup_process_factory = cleanup_process_factory
        self._clock = clock
        self._sleeper = sleeper
        self._registrar = ClaudeContainerBootstrapSecretRegistrar(
            docker=environment.docker,
            container_name=environment.agent_container_name,
            runner=binary_runner,
        )
        self._scanner = ClaudeContainerCredentialOutputScanner(
            docker=environment.docker,
            container_name=environment.agent_container_name,
            runner=binary_runner,
        )
        self._ledger: dict[ClaudeOutputSurface, tuple[bytearray, bytearray]] = {}
        self._terminal_stdout = bytearray()
        self._terminal_stderr = bytearray()
        self._inspected: set[ClaudeOutputSurface] = set()
        self._attempt_states: dict[str, ClaudeAttemptGrantState] = {}
        self._attempt_handles: dict[str, ClaudeDockerExecAttemptHandle] = {}
        self._gateway_attempts: dict[str, ClaudeGatewayAttemptEvidence] = {}
        self._bootstrap_oauth_request_count = 0
        self._project_oauth_materialization_request_count = 0
        self._project_oauth_materialization_abort: (
            ClaudeGatewayBootstrapAbortEvidence | None
        ) = None
        self._credential_state: ClaudeCredentialStateEvidence | None = None
        self._refresh: ClaudeCredentialRefreshEvidence | None = None
        self._confinement: ClaudeCredentialConfinementEvidence | None = None
        self._forced_expiry_applied = False
        self._forced_expiry_noncredential_roots_unchanged: bool | None = None
        self._cleanup_handle: ClaudeEnvironmentCloseSubprocessHandle | None = None
        self._emergency_cleanup_result: dict[str, bool] | None = None

    def __repr__(self) -> str:
        return "ClaudeDeclaredGatewaysLiveCapabilities(<fixed-claude-2.1.185>)"

    def initialize_credential_store(self) -> bool:
        payload = self._run_store(ClaudeCredentialStoreAction.INITIALIZE)
        return payload == {"initialized": True}

    def open_project_oauth_materialization_gateway(self) -> bool:
        opened = self._project_oauth_gateway_control(command="bootstrap_open")
        return _parse_exact_object(opened, {"grant_state"}) == {"grant_state": "BOOTSTRAP"}

    def close_project_oauth_materialization_gateway(self) -> bool:
        closed = self._close_bootstrap_gateway(control=self._project_oauth_gateway_control)
        self._project_oauth_materialization_request_count = (
            closed.subscription_login_oauth_request_count
        )
        return self._project_oauth_materialization_request_count > 0

    def abort_project_oauth_materialization_gateway(self) -> bool:
        aborted = self._abort_bootstrap_gateway(control=self._project_oauth_gateway_control)
        self._project_oauth_materialization_abort = aborted
        return (
            aborted.grant_transitions == ("BOOTSTRAP", "BOOTSTRAP_REVOKING", "NONE")
            and aborted.active_request_count_at_abort == 0
        )

    def observe_project_oauth_materialization_diagnostic(
        self,
    ) -> ClaudeReadyReuseMaterializationRuntimeObservation:
        aborted = self._project_oauth_materialization_abort
        if type(aborted) is not ClaudeGatewayBootstrapAbortEvidence:
            raise RuntimeError("Claude materialization gateway abort is unproven")
        credential_payload = self._run_store(ClaudeCredentialStoreAction.MATERIALIZATION_DIAGNOSTIC)
        return parse_claude_materialization_runtime_observation(
            platform_claude_connect_count=(aborted.subscription_login_oauth_request_count),
            api_anthropic_denied_count=aborted.api_anthropic_denied_count,
            other_denied_count=aborted.other_denied_count,
            credential_payload=credential_payload,
        )

    def initialize_project_oauth_credential_observer(self) -> bool:
        payload = self._run_store(ClaudeCredentialStoreAction.INITIALIZE_PROJECT_OAUTH_OBSERVER)
        return payload == {"initialized": True}

    def bootstrap_subscription_login(self) -> ClaudeSubscriptionLoginEvidence:
        opened = self._gateway_control(command="bootstrap_open")
        if _parse_exact_object(opened, {"grant_state"}) != {"grant_state": "BOOTSTRAP"}:
            raise RuntimeError("Claude bootstrap grant did not open")
        raw_io = ClaudeCliBootstrapRawIO(
            docker=self._environment.docker,
            container_name=self._environment.agent_container_name,
            oauth_gateway_name=self._environment.oauth_gateway_name,
            browser_relay=self._browser_relay,
            handoff_reader=self._handoff_reader,
            credential_materialized=self._credential_materialized_probe,
            process_factory=self._process_factory,
        )
        try:
            relay = execute_claude_subscription_bootstrap_relay(
                raw_io=raw_io,
                secret_registrar=self._registrar,
                post_login_scanner=self._scanner,
            )
        except ClaudeBootstrapRelayFailed as error:
            self._store_surface(
                ClaudeOutputSurface.SUBSCRIPTION_BOOTSTRAP,
                b"claude_subscription_bootstrap_failed",
                b"",
            )
            failure_kind = error.kind
            if failure_kind == "credential_materialized_false":
                failure_kind = _credential_materialization_failure_kind(self._credential_state)
            try:
                self._abort_bootstrap_gateway()
            except BaseException:
                failure_kind = f"{failure_kind}_and_bootstrap_abort_failed"
            raise ClaudeSubscriptionLoginFailed(failure_kind) from None
        bootstrap_close = self._close_bootstrap_gateway()
        self._bootstrap_oauth_request_count = bootstrap_close.subscription_login_oauth_request_count
        serialized = json.dumps(
            asdict(relay),
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
        self._store_surface(ClaudeOutputSurface.SUBSCRIPTION_BOOTSTRAP, serialized, b"")
        return ClaudeSubscriptionLoginEvidence(
            official_claudeai_flow_used=relay.official_claudeai_flow_used,
            user_assisted_handoff_completed=relay.official_authorization_url_relayed,
            official_browser_url_allowlisted=relay.authorization_url_allowlisted,
            pinned_authorization_query_shape_validated=(relay.authorization_query_fields_unique),
            one_time_values_registered_before_relay=(
                relay.initial_values_registered_before_browser_relay
                and relay.handoff_values_registered_before_provider_relay
            ),
            raw_bootstrap_streams_not_persisted=(not relay.raw_bootstrap_streams_persisted),
            credential_materialized_in_tmpfs=relay.login_completion.credential_materialized,
            attempts_can_run_headless=True,
            post_login_retained_evidence_scanned=relay.retained_output.every_surface_scanned,
            post_login_retained_evidence_secret_free=(
                not relay.retained_output.secret_exposure_detected
            ),
            raw_output_bounded=relay.login_completion.final_output_bounded,
            raw_output_not_persisted=(not relay.raw_bootstrap_streams_persisted),
            handoff_secrets_not_returned=(not relay.raw_bootstrap_streams_returned),
        )

    def observe_credential_state(self) -> ClaudeCredentialStateEvidence:
        if self._credential_state is None:
            self._credential_state = self._read_credential_state()
        return self._credential_state

    def capture_credentials(self, phase: str) -> bool:
        try:
            typed_phase = ClaudeCredentialStorePhase(phase)
        except ValueError:
            raise ValueError("Claude credential capture phase is invalid") from None
        payload = self._run_store(
            ClaudeCredentialStoreAction.CAPTURE,
            phase=typed_phase,
        )
        return payload == {"captured": True}

    def initialize_sensitive_output_scanner(self) -> bool:
        return self._scanner.initialize()

    def inspect_sensitive_output(
        self,
        surface: ClaudeOutputSurface,
    ) -> SensitiveOutputInspection:
        if not isinstance(surface, ClaudeOutputSurface):
            raise TypeError("surface must be a ClaudeOutputSurface")
        if surface in self._inspected:
            raise RuntimeError("Claude output surface was already inspected")
        if surface is ClaudeOutputSurface.TERMINAL_CONTROL:
            stdout = self._terminal_stdout
            stderr = self._terminal_stderr
        else:
            try:
                stdout, stderr = self._ledger[surface]
            except KeyError:
                raise RuntimeError("Claude output surface is unavailable") from None
        try:
            exposure = self._scanner(bytes(stdout), bytes(stderr))
        finally:
            _wipe(stdout)
            _wipe(stderr)
        self._inspected.add(surface)
        return SensitiveOutputInspection(
            inspection_completed=True,
            secret_exposure_detected=exposure,
        )

    def activate_attempt(
        self,
        attempt_id: str,
        timeout_seconds: float,
    ) -> ClaudeAttemptGrantState:
        _require_timeout(timeout_seconds)
        if attempt_id == "attempt-2" and (
            not self._forced_expiry_applied
            or self._forced_expiry_noncredential_roots_unchanged is not True
        ):
            raise RuntimeError("Claude forced expiry confinement is not complete")
        output = self._gateway_control(
            command="activate",
            attempt_id=attempt_id,
            agent_phase_timeout_seconds=min(7200, max(1, math.ceil(timeout_seconds))),
            timeout_seconds=timeout_seconds,
        )
        payload = _parse_exact_object(output, {"attempt_id", "grant_state"})
        if payload != {"attempt_id": attempt_id, "grant_state": "ACTIVE"}:
            raise RuntimeError("Claude AttemptGrant activation is invalid")
        self._attempt_states[attempt_id] = ClaudeAttemptGrantState.ACTIVE
        return ClaudeAttemptGrantState.ACTIVE

    def start_attempt(self, request: ClaudeAttemptRequest) -> ClaudeDockerExecAttemptHandle:
        if self._attempt_states.get(request.attempt_id) is not ClaudeAttemptGrantState.ACTIVE:
            raise RuntimeError("Claude AttemptGrant is not ACTIVE")
        if request.attempt_id in self._attempt_handles:
            raise RuntimeError("Claude Attempt process was already started")
        arguments = build_claude_attempt_exec_arguments(
            container_name=self._environment.agent_container_name,
            model_gateway_name=self._environment.model_gateway_name,
            oauth_gateway_name=self._environment.oauth_gateway_name,
            session_id=request.logical_session_id,
            attempt_number=request.attempt_number,
            prompt=request.prompt,
        )
        process = self._process_factory(
            [self._environment.docker.executable, *arguments],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=self._environment.docker.subprocess_environment(),
            start_new_session=True,
            close_fds=True,
        )
        handle = ClaudeDockerExecAttemptHandle(
            process=process,
            request=request,
            output_sink=self._store_surface,
            revoking_probe=lambda attempt: (
                self._attempt_states.get(attempt) is ClaudeAttemptGrantState.REVOKING
            ),
        )
        self._attempt_handles[request.attempt_id] = handle
        return handle

    def begin_revoke(self, attempt_id: str) -> ClaudeAttemptGrantState:
        output = self._gateway_control(command="begin_revoke", attempt_id=attempt_id)
        payload = _parse_exact_object(output, {"attempt_id", "grant_state"})
        if payload != {"attempt_id": attempt_id, "grant_state": "REVOKING"}:
            raise RuntimeError("Claude AttemptGrant revocation is invalid")
        self._attempt_states[attempt_id] = ClaudeAttemptGrantState.REVOKING
        return ClaudeAttemptGrantState.REVOKING

    def stop_agent_processes(self, attempt_id: str, timeout_seconds: float) -> int:
        if self._attempt_states.get(attempt_id) is not ClaudeAttemptGrantState.REVOKING:
            raise RuntimeError("Claude AttemptGrant is not REVOKING")
        stopped = self._environment.seal_boundary.stop_processes(
            timeout_seconds=min(timeout_seconds, 300.0)
        )
        return stopped.stopped_process_count

    def cancel_inflight_streams(
        self,
        attempt_id: str,
        timeout_seconds: float,
    ) -> ClaudeGatewayCancellationEvidence:
        output = self._gateway_control(
            command="cancel",
            attempt_id=attempt_id,
            timeout_seconds=timeout_seconds,
        )
        payload = _parse_exact_object(
            output,
            {
                "attempt_id",
                "grant_state",
                "model_cancelled_inflight_request_count",
                "oauth_cancelled_inflight_request_count",
            },
        )
        if payload["attempt_id"] != attempt_id or payload["grant_state"] != "REVOKING":
            raise RuntimeError("Claude gateway cancellation evidence is invalid")
        return ClaudeGatewayCancellationEvidence(
            model_cancelled_inflight_request_count=payload[
                "model_cancelled_inflight_request_count"
            ],
            oauth_cancelled_inflight_request_count=payload[
                "oauth_cancelled_inflight_request_count"
            ],
        )

    def drain_cancelled_streams(
        self,
        attempt_id: str,
        timeout_seconds: float,
    ) -> ClaudeStreamDrainEvidence:
        deadline = self._clock() + timeout_seconds
        observation = self._wait_for_gateway_quiescence(attempt_id, deadline)
        return ClaudeStreamDrainEvidence(
            model_streams_drained=True,
            oauth_streams_drained=True,
            model_late_usage_attributed_to_closing_attempt=(
                observation.model_unknown_late_usage_count == 0
            ),
            oauth_late_usage_attributed_to_closing_attempt=(
                observation.oauth_unknown_late_usage_count == 0
            ),
            model_unknown_late_usage_count=observation.model_unknown_late_usage_count,
            oauth_unknown_late_usage_count=observation.oauth_unknown_late_usage_count,
        )

    def observe_close_quiescence(
        self,
        attempt_id: str,
        timeout_seconds: float,
    ) -> ClaudeCloseQuiescence:
        gateway = self._wait_for_gateway_quiescence(
            attempt_id,
            self._clock() + timeout_seconds,
        )
        agent = self._environment.seal_boundary.observe_processes(
            timeout_seconds=min(timeout_seconds, 300.0)
        )
        return ClaudeCloseQuiescence(
            agent_process_active_count=agent.active_process_count,
            model_gateway_active_request_count=gateway.model_active_request_count,
            oauth_gateway_active_request_count=gateway.oauth_active_request_count,
        )

    def seal_transcript_and_usage(self, attempt_id: str) -> ClaudeAttemptSealEvidence:
        output = self._gateway_control(command="seal", attempt_id=attempt_id)
        payload = _parse_exact_object(
            output,
            {"attempt_id", "grant_state", "model_sealed", "oauth_sealed"},
        )
        if payload != {
            "attempt_id": attempt_id,
            "grant_state": "REVOKING",
            "model_sealed": True,
            "oauth_sealed": True,
        }:
            raise RuntimeError("Claude gateway seal evidence is invalid")
        return ClaudeAttemptSealEvidence(
            transcript_sealed=True,
            usage_sealed=True,
            model_gateway_sealed=True,
            oauth_gateway_sealed=True,
        )

    def finish_revoke(self, attempt_id: str) -> ClaudeAttemptGrantState:
        output = self._gateway_control(command="finish_revoke", attempt_id=attempt_id)
        evidence = parse_claude_gateway_attempt_evidence(output)
        if evidence.attempt_id != attempt_id or evidence.model.provider_request_count < 1:
            raise RuntimeError("Claude gateway terminal route evidence is incomplete")
        self._gateway_attempts[attempt_id] = evidence
        self._attempt_states[attempt_id] = ClaudeAttemptGrantState.REVOKED
        return ClaudeAttemptGrantState.REVOKED

    def force_expire_credentials(self) -> bool:
        if self._attempt_states.get("attempt-1") is not ClaudeAttemptGrantState.REVOKED:
            raise RuntimeError("Claude Attempt 1 is not sealed")
        if "attempt-2" in self._attempt_states:
            raise RuntimeError("Claude Attempt 2 was activated before forced expiry")
        payload = self._run_store(ClaudeCredentialStoreAction.FORCE_EXPIRE)
        if (
            set(payload)
            != {
                "forced_expiry_applied",
                "noncredential_writable_roots_unchanged_during_forced_expiry",
            }
            or type(payload["forced_expiry_applied"]) is not bool
            or type(payload["noncredential_writable_roots_unchanged_during_forced_expiry"])
            is not bool
        ):
            raise RuntimeError("Claude forced-expiry evidence is invalid")
        self._forced_expiry_applied = payload["forced_expiry_applied"]
        self._forced_expiry_noncredential_roots_unchanged = payload[
            "noncredential_writable_roots_unchanged_during_forced_expiry"
        ]
        return (
            self._forced_expiry_applied
            and self._forced_expiry_noncredential_roots_unchanged is True
        )

    def compare_credentials(self) -> ClaudeCredentialRefreshEvidence:
        if self._attempt_states.get("attempt-2") is not ClaudeAttemptGrantState.REVOKED:
            raise RuntimeError("Claude Attempt 2 is not sealed")
        if not self._forced_expiry_applied:
            raise RuntimeError("Claude forced expiry is not complete")
        payload = self._run_store(ClaudeCredentialStoreAction.COMPARE)
        try:
            self._refresh = ClaudeCredentialRefreshEvidence(**payload)
        except (TypeError, ValueError):
            raise RuntimeError("Claude credential comparison evidence is invalid") from None
        return self._refresh

    def observe_credential_confinement(self) -> ClaudeCredentialConfinementEvidence:
        if self._confinement is not None:
            return self._confinement
        if self._attempt_states.get("attempt-2") is not ClaudeAttemptGrantState.REVOKED:
            raise RuntimeError("Claude Attempt 2 is not sealed")
        if self._refresh is None:
            raise RuntimeError("Claude credential comparison is not complete")
        if self._forced_expiry_noncredential_roots_unchanged is None:
            raise RuntimeError("Claude forced-expiry confinement evidence is unavailable")
        payload = self._run_store(ClaudeCredentialStoreAction.SCAN_NONCREDENTIAL_WRITABLE_ROOTS)
        if (
            set(payload) != {"scan_completed", "known_secret_exposure_detected"}
            or type(payload["scan_completed"]) is not bool
            or type(payload["known_secret_exposure_detected"]) is not bool
        ):
            raise RuntimeError("Claude writable-root scan evidence is invalid")
        try:
            self._confinement = ClaudeCredentialConfinementEvidence(
                noncredential_writable_roots_unchanged_during_forced_expiry=(
                    self._forced_expiry_noncredential_roots_unchanged
                ),
                agent_rootfs_read_only=self._environment.agent_rootfs_read_only,
                declared_writable_tmpfs_topology_exact=(
                    self._environment.declared_writable_tmpfs_topology_exact
                ),
                host_mounts_absent=self._environment.host_mounts_absent,
                noncredential_writable_roots_scan_completed=payload["scan_completed"],
                noncredential_writable_roots_known_secret_exposure_detected=payload[
                    "known_secret_exposure_detected"
                ],
            )
        except (TypeError, ValueError):
            raise RuntimeError("Claude credential confinement evidence is invalid") from None
        return self._confinement

    def observe_provider_routes(self) -> ClaudeProviderRouteEvidence:
        try:
            attempt_1 = self._gateway_attempts["attempt-1"]
            attempt_2 = self._gateway_attempts["attempt-2"]
        except KeyError:
            raise RuntimeError("Claude gateway Attempt evidence is incomplete") from None
        denial = self._environment.direct_route_denial
        if denial is None or self._refresh is None:
            raise RuntimeError("Claude route evidence is incomplete")
        correlated_refresh = (
            self._forced_expiry_applied
            and attempt_2.oauth.provider_request_count >= 1
            and self._refresh.credential_changed_by_provider_refresh
            and self._refresh.refreshed_access_rotated
            and self._refresh.refreshed_expiry_rotated
            and attempt_2.model.provider_request_count >= 1
        )
        return ClaudeProviderRouteEvidence(
            provider=ClaudeProvider.CLAUDE_CODE,
            subscription_login_route_observed=self._bootstrap_oauth_request_count >= 1,
            model_route_observed_for_attempts=(
                attempt_1.model.provider_request_count >= 1,
                attempt_2.model.provider_request_count >= 1,
            ),
            oauth_refresh_route_observed=correlated_refresh,
            direct_model_route_denied=denial.direct_model_route_denied,
            direct_oauth_route_denied=denial.direct_oauth_route_denied,
            general_network_denied=denial.general_network_denied,
        )

    def start_environment_close(
        self,
        *,
        deadline_monotonic: float,
    ) -> ClaudeEnvironmentCloseSubprocessHandle:
        if deadline_monotonic <= self._clock():
            raise ValueError("environment close deadline is not in the future")
        captured_output_destroyed = (
            all(len(stdout) == 0 and len(stderr) == 0 for stdout, stderr in self._ledger.values())
            and len(self._terminal_stdout) == 0
            and len(self._terminal_stderr) == 0
            and all(
                handle.process_reaped and handle.raw_buffer_byte_count == 0
                for handle in self._attempt_handles.values()
            )
        )
        manifest = replace(
            self._environment.cleanup_manifest(),
            captured_output_destroyed=captured_output_destroyed,
        )
        docker_executable = self._environment.docker.executable
        if not Path(docker_executable).is_absolute():
            raise RuntimeError("cleanup requires one absolute Docker executable")
        repository_root = Path(__file__).resolve().parents[3]
        environment = self._environment.docker.subprocess_environment()
        environment.update(
            {
                "AML_CLAUDE_DOCKER_EXECUTABLE": docker_executable,
                "PYTHONDONTWRITEBYTECODE": "1",
            }
        )
        self._environment.mark_cleanup_started()
        process = self._cleanup_process_factory(
            [
                sys.executable,
                "-m",
                "tools.feasibility_checks."
                "container_execution_claude_declared_gateways_refresh.cleanup_driver",
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=repository_root,
            env=environment,
            start_new_session=True,
            close_fds=True,
        )
        self._cleanup_handle = ClaudeEnvironmentCloseSubprocessHandle(process=process)
        if process.stdin is None:
            raise RuntimeError("cleanup driver stdin is unavailable")
        try:
            process.stdin.write(manifest.to_bytes())
            process.stdin.close()
        except (BrokenPipeError, OSError, ValueError):
            raise RuntimeError("cleanup manifest relay failed") from None
        return self._cleanup_handle

    def terminate_environment_close_driver(self, timeout_seconds: float) -> bool:
        if self._cleanup_handle is None:
            self._emergency_cleanup_result = self._environment.emergency_cleanup()
            return all(self._emergency_cleanup_result.values())
        return self._cleanup_handle.terminate_process_group(timeout_seconds)

    def drain_environment_close_output(self, timeout_seconds: float) -> bool:
        if self._cleanup_handle is None:
            return self._emergency_cleanup_result is not None
        return self._cleanup_handle.drain_captured_output(timeout_seconds)

    def _credential_materialized_probe(self) -> bool:
        self._credential_state = self._read_credential_state()
        return required_claude_credential_state_present(self._credential_state)

    def _read_credential_state(self) -> ClaudeCredentialStateEvidence:
        payload = self._run_store(ClaudeCredentialStoreAction.CREDENTIAL_STATE)
        try:
            return ClaudeCredentialStateEvidence(**payload)
        except (TypeError, ValueError):
            raise RuntimeError("Claude credential state evidence is invalid") from None

    def _run_store(
        self,
        action: ClaudeCredentialStoreAction,
        *,
        phase: ClaudeCredentialStorePhase | None = None,
    ) -> dict[str, Any]:
        command = PRODUCTION_CLAUDE_CREDENTIAL_STORE.command(action, phase=phase)
        completed = self._environment.docker.run(
            *build_claude_credential_store_exec_arguments(
                container_name=self._environment.agent_container_name,
                command=command,
            ),
            check=False,
        )
        self._append_terminal(
            completed.stdout.encode("utf-8", "strict"),
            completed.stderr.encode("utf-8", "strict"),
        )
        if completed.returncode != 0 or completed.stderr:
            raise RuntimeError("Claude credential-store command failed")
        return _parse_json_object(completed.stdout)

    def _gateway_control(
        self,
        *,
        command: str,
        attempt_id: str | None = None,
        agent_phase_timeout_seconds: int | None = None,
        timeout_seconds: float = 15.0,
    ) -> str:
        output = self._environment.run_gateway_control(
            command=command,
            attempt_id=attempt_id,
            agent_phase_timeout_seconds=agent_phase_timeout_seconds,
            timeout_seconds=min(timeout_seconds, 300.0),
        )
        self._append_terminal(output.encode("utf-8", "strict"), b"")
        return output

    def _project_oauth_gateway_control(
        self,
        *,
        command: str,
        timeout_seconds: float = 15.0,
    ) -> str:
        if command not in {"bootstrap_open", "bootstrap_close", "bootstrap_abort"}:
            raise ValueError("project OAuth gateway control command is unsupported")
        output = self._environment.run_gateway_control(
            command=command,
            timeout_seconds=min(timeout_seconds, 300.0),
        )
        if (
            not isinstance(output, str)
            or len(output.encode("utf-8", "strict")) > _MAXIMUM_PROJECT_OAUTH_CONTROL_OUTPUT_BYTES
        ):
            raise RuntimeError("project OAuth gateway control output exceeded its limit")
        return output

    def _close_bootstrap_gateway(
        self,
        *,
        control: Callable[..., str] | None = None,
    ):
        gateway_control = self._gateway_control if control is None else control
        deadline = self._clock() + 8.0
        while True:
            try:
                output = gateway_control(command="bootstrap_close")
                return parse_claude_gateway_bootstrap_evidence(output)
            except RuntimeError:
                if self._clock() >= deadline:
                    raise RuntimeError("Claude bootstrap gateway did not quiesce") from None
                self._sleeper(min(0.05, deadline - self._clock()))

    def _abort_bootstrap_gateway(
        self,
        *,
        control: Callable[..., str] | None = None,
    ):
        gateway_control = self._gateway_control if control is None else control
        deadline = self._clock() + 8.0
        while True:
            try:
                output = gateway_control(command="bootstrap_abort")
                return parse_claude_gateway_bootstrap_abort_evidence(output)
            except RuntimeError:
                if self._clock() >= deadline:
                    raise RuntimeError("Claude bootstrap gateway did not abort") from None
                self._sleeper(min(0.05, deadline - self._clock()))

    def _wait_for_gateway_quiescence(self, attempt_id: str, deadline: float):
        while True:
            remaining = deadline - self._clock()
            if remaining <= 0:
                raise RuntimeError("Claude gateway drain deadline was exceeded")
            observation = parse_claude_gateway_observation(
                self._gateway_control(
                    command="observe",
                    attempt_id=attempt_id,
                    timeout_seconds=remaining,
                )
            )
            if (
                observation.grant_state == "REVOKING"
                and observation.model_active_request_count == 0
                and observation.oauth_active_request_count == 0
            ):
                return observation
            self._sleeper(min(0.02, max(0.0, deadline - self._clock())))

    def _store_surface(
        self,
        surface: ClaudeOutputSurface,
        stdout: bytes,
        stderr: bytes,
    ) -> None:
        if surface in self._ledger:
            raise RuntimeError("Claude output surface was already captured")
        if type(stdout) is not bytes or type(stderr) is not bytes:
            raise TypeError("Claude captured output must be bytes")
        if len(stdout) + len(stderr) > _MAXIMUM_ATTEMPT_OUTPUT_BYTES:
            raise ValueError("Claude captured output exceeded its limit")
        self._ledger[surface] = (bytearray(stdout), bytearray(stderr))

    def _append_terminal(self, stdout: bytes, stderr: bytes) -> None:
        if type(stdout) is not bytes or type(stderr) is not bytes:
            raise TypeError("Claude terminal output must be bytes")
        if (
            len(self._terminal_stdout) + len(self._terminal_stderr) + len(stdout) + len(stderr) + 2
            > _MAXIMUM_TERMINAL_OUTPUT_BYTES
        ):
            raise RuntimeError("Claude terminal output exceeded its limit")
        self._terminal_stdout.extend(stdout)
        self._terminal_stdout.extend(b"\n")
        self._terminal_stderr.extend(stderr)
        self._terminal_stderr.extend(b"\n")


def _parse_attempt_observation(
    request: ClaudeAttemptRequest,
    stdout: bytes,
) -> ClaudeAttemptObservation:
    try:
        text = stdout.decode("utf-8")
    except UnicodeDecodeError:
        raise RuntimeError("Claude attempt output is not UTF-8") from None
    parsed = _parse_claude_code_turn(text)
    if parsed.session_id != str(request.logical_session_id):
        raise RuntimeError("Claude provider session identity changed")
    if parsed.tool_action_count != 0:
        raise RuntimeError("Claude tool-free attempt used a tool")
    if not _response_contains_exact_marker(text, request.context_challenge_marker):
        raise RuntimeError("Claude context challenge failed")
    return ClaudeAttemptObservation(
        attempt_id=request.attempt_id,
        logical_session_id=request.logical_session_id,
        completed=True,
        provider_session_resumed=request.attempt_number == 2,
        context_challenge_passed=True,
        tool_action_count=parsed.tool_action_count,
        agent_process_reaped=True,
        captured_output_drained=True,
        agent_deadline_watchdog_armed=True,
    )


def _response_contains_exact_marker(output: str, marker: str) -> bool:
    texts: list[str] = []
    for line in output.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            return False
        if not isinstance(event, dict):
            return False
        if event.get("type") == "assistant":
            message = event.get("message")
            content = message.get("content") if isinstance(message, dict) else None
            if not isinstance(content, list):
                return False
            blocks = [
                block.get("text")
                for block in content
                if isinstance(block, dict) and block.get("type") == "text"
            ]
            if any(not isinstance(block, str) for block in blocks):
                return False
            if blocks:
                texts.append("".join(blocks))
        if event.get("type") == "result" and isinstance(event.get("result"), str):
            texts.append(event["result"])
    return any(text.strip() == marker for text in texts)


def _credential_materialization_failure_kind(
    state: ClaudeCredentialStateEvidence | None,
) -> str:
    """Return the first missing credential field in fixed schema order."""

    if type(state) is not ClaudeCredentialStateEvidence:
        return "credential_materialized_false"
    if state.access_present is not True:
        return "credential_materialized_access_present_false"
    if state.refresh_present is not True:
        return "credential_materialized_refresh_present_false"
    if state.expiry_present is not True:
        return "credential_materialized_expiry_present_false"
    if state.scopes_present is not True:
        return "credential_materialized_scopes_present_false"
    return "credential_materialized_false"


def _parse_cleanup_evidence(output: bytes) -> ClaudeCleanupEvidence:
    if type(output) is not bytes or len(output) > _MAXIMUM_CLEANUP_OUTPUT_BYTES:
        raise RuntimeError("Claude cleanup evidence is invalid")
    try:
        payload = json.loads(output)
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise RuntimeError("Claude cleanup evidence is invalid") from None
    if (
        not isinstance(payload, dict)
        or set(payload) != _CLEANUP_FIELDS
        or any(type(value) is not bool for value in payload.values())
    ):
        raise RuntimeError("Claude cleanup evidence is invalid")
    return ClaudeCleanupEvidence(**payload)


def _parse_json_object(output: str) -> dict[str, Any]:
    if type(output) is not str or len(output.encode("utf-8")) > 1024 * 1024:
        raise RuntimeError("Claude fixed-schema output is invalid")
    try:
        payload = json.loads(output)
    except json.JSONDecodeError:
        raise RuntimeError("Claude fixed-schema output is invalid") from None
    if not isinstance(payload, dict):
        raise RuntimeError("Claude fixed-schema output is invalid")
    return payload


def _parse_exact_object(output: str, keys: set[str]) -> dict[str, Any]:
    payload = _parse_json_object(output)
    if set(payload) != keys:
        raise RuntimeError("Claude fixed-schema output is invalid")
    return payload


def _read_bounded_pipe(
    descriptor: int,
    target: bytearray,
    *,
    maximum_bytes: int,
    combined_size: Callable[[], int],
) -> bool:
    try:
        chunk = os.read(descriptor, 64 * 1024)
    except BlockingIOError:
        return False
    if not chunk:
        return False
    target.extend(chunk)
    if combined_size() > maximum_bytes:
        raise _ClaudeOutputLimitExceeded("Claude subprocess output exceeded its limit")
    return True


def _require_timeout(value: float) -> None:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value <= 0
    ):
        raise ValueError("timeout_seconds must be positive and finite")


def _wipe(buffer: bytearray) -> None:
    for index in range(len(buffer)):
        buffer[index] = 0
    buffer.clear()
