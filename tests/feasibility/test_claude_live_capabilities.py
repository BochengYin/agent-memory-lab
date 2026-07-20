from __future__ import annotations

import json
import subprocess
import sys
import time
from types import SimpleNamespace
from uuid import UUID

import pytest

from tools.feasibility_checks._support.isolated_docker_client import IsolatedDockerClient
from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh import (
    live_capabilities,
)
from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh.bootstrap_relay import (  # noqa: E501
    ClaudeBootstrapRelayFailed,
)
from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh.live_capabilities import (  # noqa: E501
    ClaudeDeclaredGatewaysLiveCapabilities,
    ClaudeDockerExecAttemptHandle,
    ClaudeEnvironmentCloseSubprocessHandle,
)
from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh.live_environment import (  # noqa: E501
    ClaudeCleanupContainerTarget,
    ClaudeCleanupManifest,
    ClaudeCleanupNetworkTarget,
    ClaudeDeclaredGatewayEnvironment,
    parse_claude_cleanup_manifest,
)
from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh.oauth_execution import (  # noqa: E501
    ClaudeAttemptGrantState,
    ClaudeAttemptRequest,
    ClaudeCredentialConfinementEvidence,
    ClaudeCredentialRefreshEvidence,
    ClaudeCredentialStateEvidence,
    ClaudeOutputSurface,
    ClaudeSubscriptionLoginFailed,
)

SESSION_ID = UUID("12345678-1234-4234-8234-123456789abc")
MARKER = "AML-CLAUDE-CONTEXT-12345678123442348234123456789abc"
IMAGE_ID = "sha256:" + ("a" * 64)


def test_bootstrap_relay_failure_aborts_bootstrap_grant_and_preserves_sanitized_kind(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    capabilities = object.__new__(ClaudeDeclaredGatewaysLiveCapabilities)
    capabilities._environment = SimpleNamespace(  # type: ignore[attr-defined]
        docker=object(),
        agent_container_name="aml-claude-agent-fixture",
        oauth_gateway_name="aml-claude-oauth-fixture",
    )
    capabilities._browser_relay = lambda _url: True  # type: ignore[attr-defined]
    capabilities._handoff_reader = lambda _maximum: b"unused"  # type: ignore[attr-defined]
    capabilities._process_factory = object()  # type: ignore[attr-defined]
    capabilities._registrar = object()  # type: ignore[attr-defined]
    capabilities._scanner = object()  # type: ignore[attr-defined]
    capabilities._ledger = {}  # type: ignore[attr-defined]
    capabilities._bootstrap_oauth_request_count = 0  # type: ignore[attr-defined]
    control_calls: list[str] = []

    def gateway_control(*, command: str, **_kwargs) -> str:
        control_calls.append(command)
        if command == "bootstrap_open":
            return '{"grant_state":"BOOTSTRAP"}'
        if command == "bootstrap_abort":
            if control_calls.count("bootstrap_abort") == 1:
                raise RuntimeError("bootstrap contexts are still draining")
            return json.dumps(
                {
                    "grant_state": "NONE",
                    "grant_transitions": [
                        "BOOTSTRAP",
                        "BOOTSTRAP_REVOKING",
                        "NONE",
                    ],
                    "cancelled_inflight_request_count": 0,
                    "active_request_count_at_abort": 0,
                    "subscription_login_oauth_request_count": 0,
                    "api_anthropic_denied_count": 0,
                    "other_denied_count": 0,
                }
            )
        raise AssertionError(f"unexpected gateway command: {command}")

    capabilities._gateway_control = gateway_control  # type: ignore[method-assign]
    capabilities._clock = lambda: 0.0  # type: ignore[attr-defined]
    capabilities._sleeper = lambda _seconds: None  # type: ignore[attr-defined]
    monkeypatch.setattr(live_capabilities, "ClaudeCliBootstrapRawIO", lambda **_kwargs: object())

    def reject_handoff(**_kwargs):
        raise ClaudeBootstrapRelayFailed("one_time_handoff_rejected")

    monkeypatch.setattr(
        live_capabilities,
        "execute_claude_subscription_bootstrap_relay",
        reject_handoff,
    )

    with pytest.raises(ClaudeSubscriptionLoginFailed) as raised:
        capabilities.bootstrap_subscription_login()

    assert raised.value.kind == "one_time_handoff_rejected"
    assert control_calls == ["bootstrap_open", "bootstrap_abort", "bootstrap_abort"]
    stdout, stderr = capabilities._ledger[ClaudeOutputSurface.SUBSCRIPTION_BOOTSTRAP]
    assert bytes(stdout) == b"claude_subscription_bootstrap_failed"
    assert bytes(stderr) == b""


def test_bootstrap_relay_failure_reports_a_distinct_abort_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    capabilities = object.__new__(ClaudeDeclaredGatewaysLiveCapabilities)
    capabilities._environment = SimpleNamespace(  # type: ignore[attr-defined]
        docker=object(),
        agent_container_name="aml-claude-agent-fixture",
        oauth_gateway_name="aml-claude-oauth-fixture",
    )
    capabilities._browser_relay = lambda _url: True  # type: ignore[attr-defined]
    capabilities._handoff_reader = lambda _maximum: b"unused"  # type: ignore[attr-defined]
    capabilities._process_factory = object()  # type: ignore[attr-defined]
    capabilities._registrar = object()  # type: ignore[attr-defined]
    capabilities._scanner = object()  # type: ignore[attr-defined]
    capabilities._ledger = {}  # type: ignore[attr-defined]
    capabilities._bootstrap_oauth_request_count = 0  # type: ignore[attr-defined]
    control_calls: list[str] = []

    def gateway_control(*, command: str, **_kwargs) -> str:
        control_calls.append(command)
        if command == "bootstrap_open":
            return '{"grant_state":"BOOTSTRAP"}'
        if command == "bootstrap_abort":
            raise RuntimeError("bootstrap abort unavailable")
        raise AssertionError(f"unexpected gateway command: {command}")

    clock_values = iter((0.0, 8.0))
    capabilities._gateway_control = gateway_control  # type: ignore[method-assign]
    capabilities._clock = lambda: next(clock_values)  # type: ignore[attr-defined]
    capabilities._sleeper = (  # type: ignore[attr-defined]
        lambda _seconds: (_ for _ in ()).throw(AssertionError("unexpected sleep"))
    )
    monkeypatch.setattr(live_capabilities, "ClaudeCliBootstrapRawIO", lambda **_kwargs: object())

    def reject_handoff(**_kwargs):
        raise ClaudeBootstrapRelayFailed("one_time_handoff_rejected")

    monkeypatch.setattr(
        live_capabilities,
        "execute_claude_subscription_bootstrap_relay",
        reject_handoff,
    )

    with pytest.raises(ClaudeSubscriptionLoginFailed) as raised:
        capabilities.bootstrap_subscription_login()

    assert raised.value.kind == "one_time_handoff_rejected_and_bootstrap_abort_failed"
    assert "close" not in raised.value.kind
    assert control_calls == ["bootstrap_open", "bootstrap_abort"]


@pytest.mark.parametrize(
    ("credential_state", "expected_kind"),
    (
        (
            ClaudeCredentialStateEvidence(
                access_present=False,
                refresh_present=False,
                expiry_present=False,
                scopes_present=False,
                subscription_type_present=False,
                client_id_present=False,
            ),
            "credential_materialized_access_present_false",
        ),
        (
            ClaudeCredentialStateEvidence(
                access_present=True,
                refresh_present=False,
                expiry_present=False,
                scopes_present=False,
                subscription_type_present=False,
                client_id_present=False,
            ),
            "credential_materialized_refresh_present_false",
        ),
        (
            ClaudeCredentialStateEvidence(
                access_present=True,
                refresh_present=True,
                expiry_present=False,
                scopes_present=False,
                subscription_type_present=False,
                client_id_present=False,
            ),
            "credential_materialized_expiry_present_false",
        ),
        (
            ClaudeCredentialStateEvidence(
                access_present=True,
                refresh_present=True,
                expiry_present=True,
                scopes_present=False,
                subscription_type_present=False,
                client_id_present=False,
            ),
            "credential_materialized_scopes_present_false",
        ),
        (
            ClaudeCredentialStateEvidence(
                access_present=True,
                refresh_present=True,
                expiry_present=True,
                scopes_present=True,
                subscription_type_present=False,
                client_id_present=False,
            ),
            "credential_materialized_false",
        ),
        (
            ClaudeCredentialStateEvidence(
                access_present=True,
                refresh_present=True,
                expiry_present=True,
                scopes_present=True,
                subscription_type_present=True,
                client_id_present=False,
            ),
            "credential_materialized_false",
        ),
        (None, "credential_materialized_false"),
    ),
)
def test_credential_materialization_failure_uses_first_saved_required_false_field(
    monkeypatch: pytest.MonkeyPatch,
    credential_state: ClaudeCredentialStateEvidence | None,
    expected_kind: str,
) -> None:
    capabilities = object.__new__(ClaudeDeclaredGatewaysLiveCapabilities)
    capabilities._environment = SimpleNamespace(  # type: ignore[attr-defined]
        docker=object(),
        agent_container_name="aml-claude-agent-fixture",
        oauth_gateway_name="aml-claude-oauth-fixture",
    )
    capabilities._browser_relay = lambda _url: True  # type: ignore[attr-defined]
    capabilities._handoff_reader = lambda _maximum: b"unused"  # type: ignore[attr-defined]
    capabilities._process_factory = object()  # type: ignore[attr-defined]
    capabilities._registrar = object()  # type: ignore[attr-defined]
    capabilities._scanner = object()  # type: ignore[attr-defined]
    capabilities._ledger = {}  # type: ignore[attr-defined]
    capabilities._bootstrap_oauth_request_count = 0  # type: ignore[attr-defined]
    capabilities._credential_state = credential_state  # type: ignore[attr-defined]
    capabilities._clock = lambda: 0.0  # type: ignore[attr-defined]
    capabilities._sleeper = lambda _seconds: None  # type: ignore[attr-defined]

    def gateway_control(*, command: str, **_kwargs) -> str:
        if command == "bootstrap_open":
            return '{"grant_state":"BOOTSTRAP"}'
        if command == "bootstrap_abort":
            return json.dumps(
                {
                    "grant_state": "NONE",
                    "grant_transitions": [
                        "BOOTSTRAP",
                        "BOOTSTRAP_REVOKING",
                        "NONE",
                    ],
                    "cancelled_inflight_request_count": 0,
                    "active_request_count_at_abort": 0,
                    "subscription_login_oauth_request_count": 0,
                    "api_anthropic_denied_count": 0,
                    "other_denied_count": 0,
                }
            )
        raise AssertionError(f"unexpected gateway command: {command}")

    capabilities._gateway_control = gateway_control  # type: ignore[method-assign]
    monkeypatch.setattr(
        live_capabilities,
        "ClaudeCliBootstrapRawIO",
        lambda **_kwargs: object(),
    )

    def fail_materialization(**_kwargs):
        raise ClaudeBootstrapRelayFailed("credential_materialized_false")

    monkeypatch.setattr(
        live_capabilities,
        "execute_claude_subscription_bootstrap_relay",
        fail_materialization,
    )

    with pytest.raises(ClaudeSubscriptionLoginFailed) as raised:
        capabilities.bootstrap_subscription_login()

    assert raised.value.kind == expected_kind
    assert str(raised.value) == expected_kind
    assert "sk-ant-provider-secret" not in str(raised.value)
    assert "raw provider output" not in str(raised.value)


def test_materialized_probe_requires_core_fields_but_retains_optional_observations() -> None:
    capabilities = object.__new__(ClaudeDeclaredGatewaysLiveCapabilities)
    state = ClaudeCredentialStateEvidence(
        access_present=True,
        refresh_present=True,
        expiry_present=True,
        scopes_present=True,
        subscription_type_present=False,
        client_id_present=False,
    )
    capabilities._credential_state = None  # type: ignore[attr-defined]
    capabilities._read_credential_state = lambda: state  # type: ignore[method-assign]

    assert capabilities._credential_materialized_probe() is True
    assert capabilities._credential_state is state
    assert capabilities._credential_state.subscription_type_present is False
    assert capabilities._credential_state.client_id_present is False


def test_ready_reuse_materialization_uses_oauth_only_bootstrap_without_login_evidence() -> None:
    from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh.credential_store import (  # noqa: E501
        ClaudeCredentialStoreAction,
    )

    capabilities = object.__new__(ClaudeDeclaredGatewaysLiveCapabilities)
    capabilities._terminal_stdout = bytearray()  # type: ignore[attr-defined]
    capabilities._terminal_stderr = bytearray()  # type: ignore[attr-defined]
    capabilities._bootstrap_oauth_request_count = 0  # type: ignore[attr-defined]
    capabilities._project_oauth_materialization_request_count = 0  # type: ignore[attr-defined]
    capabilities._clock = lambda: 0.0  # type: ignore[attr-defined]
    capabilities._sleeper = lambda _seconds: None  # type: ignore[attr-defined]
    controls: list[str] = []
    store_actions: list[ClaudeCredentialStoreAction] = []

    def run_gateway_control(*, command: str, **_kwargs) -> str:
        controls.append(command)
        if command == "bootstrap_open":
            return '{"grant_state":"BOOTSTRAP"}'
        if command == "bootstrap_close":
            return json.dumps(
                {
                    "grant_state": "NONE",
                    "subscription_login_oauth_request_count": 1,
                    "active_request_count_at_close": 0,
                    "api_anthropic_denied_count": 0,
                    "other_denied_count": 0,
                },
                separators=(",", ":"),
                sort_keys=True,
            )
        if command == "bootstrap_abort":
            return json.dumps(
                {
                    "grant_state": "NONE",
                    "grant_transitions": [
                        "BOOTSTRAP",
                        "BOOTSTRAP_REVOKING",
                        "NONE",
                    ],
                    "cancelled_inflight_request_count": 0,
                    "active_request_count_at_abort": 0,
                    "subscription_login_oauth_request_count": 1,
                    "api_anthropic_denied_count": 0,
                    "other_denied_count": 0,
                },
                separators=(",", ":"),
                sort_keys=True,
            )
        raise AssertionError(f"unexpected gateway control command: {command}")

    capabilities._environment = SimpleNamespace(  # type: ignore[attr-defined]
        run_gateway_control=run_gateway_control,
    )

    def run_store(action, **_kwargs):
        store_actions.append(action)
        return {"initialized": True}

    capabilities._run_store = run_store  # type: ignore[method-assign]

    assert capabilities.open_project_oauth_materialization_gateway() is True
    assert capabilities.close_project_oauth_materialization_gateway() is True
    assert capabilities.initialize_project_oauth_credential_observer() is True
    assert capabilities.open_project_oauth_materialization_gateway() is True
    assert capabilities.abort_project_oauth_materialization_gateway() is True
    assert controls == [
        "bootstrap_open",
        "bootstrap_close",
        "bootstrap_open",
        "bootstrap_abort",
    ]
    assert store_actions == [ClaudeCredentialStoreAction.INITIALIZE_PROJECT_OAUTH_OBSERVER]
    assert capabilities._project_oauth_materialization_request_count == 1
    assert capabilities._bootstrap_oauth_request_count == 0
    assert capabilities._terminal_stdout == bytearray()
    assert capabilities._terminal_stderr == bytearray()


def test_project_oauth_gateway_control_is_bounded_and_bootstrap_only() -> None:
    capabilities = object.__new__(ClaudeDeclaredGatewaysLiveCapabilities)
    controls: list[str] = []

    def run_gateway_control(*, command: str, **_kwargs) -> str:
        controls.append(command)
        return "x" * 4097

    capabilities._environment = SimpleNamespace(  # type: ignore[attr-defined]
        run_gateway_control=run_gateway_control,
    )

    with pytest.raises(
        RuntimeError,
        match="project OAuth gateway control output exceeded its limit",
    ):
        capabilities._project_oauth_gateway_control(command="bootstrap_open")
    with pytest.raises(
        ValueError,
        match="project OAuth gateway control command is unsupported",
    ):
        capabilities._project_oauth_gateway_control(command="activate")

    assert controls == ["bootstrap_open"]


def test_attempt_two_cannot_activate_before_the_quiescent_force_window() -> None:
    capabilities = object.__new__(ClaudeDeclaredGatewaysLiveCapabilities)
    capabilities._forced_expiry_applied = False  # type: ignore[attr-defined]
    capabilities._forced_expiry_noncredential_roots_unchanged = None  # type: ignore[attr-defined]
    capabilities._attempt_states = {  # type: ignore[attr-defined]
        "attempt-1": ClaudeAttemptGrantState.REVOKED,
    }
    capabilities._gateway_control = (  # type: ignore[method-assign]
        lambda **_kwargs: (_ for _ in ()).throw(AssertionError("gateway activation must not run"))
    )

    with pytest.raises(RuntimeError, match="forced expiry"):
        capabilities.activate_attempt("attempt-2", 1.0)


def test_failed_force_window_confinement_blocks_attempt_two_activation() -> None:
    capabilities = object.__new__(ClaudeDeclaredGatewaysLiveCapabilities)
    capabilities._forced_expiry_applied = False  # type: ignore[attr-defined]
    capabilities._forced_expiry_noncredential_roots_unchanged = None  # type: ignore[attr-defined]
    capabilities._attempt_states = {  # type: ignore[attr-defined]
        "attempt-1": ClaudeAttemptGrantState.REVOKED,
    }
    capabilities._run_store = lambda *_args, **_kwargs: {  # type: ignore[method-assign]
        "forced_expiry_applied": True,
        "noncredential_writable_roots_unchanged_during_forced_expiry": False,
    }
    capabilities._gateway_control = (  # type: ignore[method-assign]
        lambda **_kwargs: (_ for _ in ()).throw(AssertionError("gateway activation must not run"))
    )

    assert capabilities.force_expire_credentials() is False
    with pytest.raises(RuntimeError, match="forced expiry confinement"):
        capabilities.activate_attempt("attempt-2", 1.0)

    assert capabilities._attempt_states == {  # type: ignore[attr-defined]
        "attempt-1": ClaudeAttemptGrantState.REVOKED,
    }


def test_force_window_and_bounded_root_scan_form_typed_confinement_evidence() -> None:
    capabilities = object.__new__(ClaudeDeclaredGatewaysLiveCapabilities)
    capabilities._environment = SimpleNamespace(  # type: ignore[attr-defined]
        agent_rootfs_read_only=True,
        declared_writable_tmpfs_topology_exact=True,
        host_mounts_absent=True,
    )
    capabilities._attempt_states = {  # type: ignore[attr-defined]
        "attempt-1": ClaudeAttemptGrantState.REVOKED,
    }
    capabilities._refresh = None  # type: ignore[attr-defined]
    capabilities._confinement = None  # type: ignore[attr-defined]
    capabilities._forced_expiry_applied = False  # type: ignore[attr-defined]
    capabilities._forced_expiry_noncredential_roots_unchanged = None  # type: ignore[attr-defined]
    actions = []

    def run_store(action, **_kwargs):
        actions.append(action)
        if action.value == "force-expire":
            return {
                "forced_expiry_applied": True,
                "noncredential_writable_roots_unchanged_during_forced_expiry": True,
            }
        if action.value == "compare":
            return {
                "credential_changed_by_forced_expiry": True,
                "credential_changed_by_provider_refresh": True,
                "refreshed_access_rotated": True,
                "refreshed_expiry_rotated": True,
                "refresh_token_rotated": False,
            }
        if action.value == "scan-noncredential-writable-roots":
            return {
                "scan_completed": True,
                "known_secret_exposure_detected": False,
            }
        raise AssertionError(f"unexpected store action: {action}")

    capabilities._run_store = run_store  # type: ignore[method-assign]

    assert capabilities.force_expire_credentials() is True
    capabilities._attempt_states["attempt-2"] = ClaudeAttemptGrantState.REVOKED
    assert type(capabilities.compare_credentials()) is ClaudeCredentialRefreshEvidence
    confinement = capabilities.observe_credential_confinement()

    assert confinement == ClaudeCredentialConfinementEvidence(
        noncredential_writable_roots_unchanged_during_forced_expiry=True,
        agent_rootfs_read_only=True,
        declared_writable_tmpfs_topology_exact=True,
        host_mounts_absent=True,
        noncredential_writable_roots_scan_completed=True,
        noncredential_writable_roots_known_secret_exposure_detected=False,
    )
    assert tuple(action.value for action in actions) == (
        "force-expire",
        "compare",
        "scan-noncredential-writable-roots",
    )


def test_confinement_scan_requires_attempt_two_revoked_and_completed_compare() -> None:
    capabilities = object.__new__(ClaudeDeclaredGatewaysLiveCapabilities)
    capabilities._attempt_states = {  # type: ignore[attr-defined]
        "attempt-1": ClaudeAttemptGrantState.REVOKED,
        "attempt-2": ClaudeAttemptGrantState.ACTIVE,
    }
    capabilities._refresh = None  # type: ignore[attr-defined]
    capabilities._confinement = None  # type: ignore[attr-defined]
    capabilities._forced_expiry_noncredential_roots_unchanged = True  # type: ignore[attr-defined]
    capabilities._run_store = (  # type: ignore[method-assign]
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("root scan must not run"))
    )

    with pytest.raises(RuntimeError, match="Attempt 2"):
        capabilities.observe_credential_confinement()

    capabilities._attempt_states["attempt-2"] = ClaudeAttemptGrantState.REVOKED
    with pytest.raises(RuntimeError, match="comparison"):
        capabilities.observe_credential_confinement()


def test_attempt_handle_reaps_drains_parses_continuity_and_destroys_raw_buffers() -> None:
    output = _attempt_output(session_id=str(SESSION_ID), marker=MARKER)
    script = f"import sys; sys.stdout.write({output!r}); sys.stdout.flush()"
    process = subprocess.Popen(
        [sys.executable, "-c", script],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    captured: list[tuple[ClaudeOutputSurface, bytes, bytes]] = []
    handle = ClaudeDockerExecAttemptHandle(
        process=process,
        request=_request(attempt_number=1),
        output_sink=lambda surface, stdout, stderr: captured.append((surface, stdout, stderr)),
        revoking_probe=lambda _attempt_id: False,
    )

    observation = _wait_for_attempt(handle)

    assert observation.attempt_id == "attempt-1"
    assert observation.logical_session_id == SESSION_ID
    assert observation.provider_session_resumed is False
    assert observation.context_challenge_passed is True
    assert observation.tool_action_count == 0
    assert observation.agent_process_reaped is True
    assert observation.captured_output_drained is True
    assert captured == [(ClaudeOutputSurface.ATTEMPT_1, output.encode(), b"")]
    assert handle.process_reaped is True
    assert handle.raw_buffer_byte_count == 0


def test_attempt_handle_refuses_forced_termination_before_revoking_then_reaps_and_drains() -> None:
    process = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    state = {"revoking": False}
    captured: list[tuple[ClaudeOutputSurface, bytes, bytes]] = []
    handle = ClaudeDockerExecAttemptHandle(
        process=process,
        request=_request(attempt_number=1),
        output_sink=lambda surface, stdout, stderr: captured.append((surface, stdout, stderr)),
        revoking_probe=lambda _attempt_id: state["revoking"],
    )

    with pytest.raises(RuntimeError, match="REVOKING"):
        handle.terminate_process_group(1)

    state["revoking"] = True
    assert handle.terminate_process_group(2) is True
    assert handle.drain_captured_output(2) is True
    assert captured == [(ClaudeOutputSurface.ATTEMPT_1, b"", b"")]
    assert handle.process_reaped is True
    assert handle.raw_buffer_byte_count == 0


def test_attempt_handle_rejects_session_change_tool_use_and_wrong_context() -> None:
    cases = (
        _attempt_output(
            session_id="87654321-4321-4321-8321-cba987654321",
            marker=MARKER,
        ),
        _attempt_output(session_id=str(SESSION_ID), marker=MARKER, include_tool=True),
        _attempt_output(session_id=str(SESSION_ID), marker="wrong-public-marker"),
    )
    for output in cases:
        process = subprocess.Popen(
            [sys.executable, "-c", f"import sys; sys.stdout.write({output!r})"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
        handle = ClaudeDockerExecAttemptHandle(
            process=process,
            request=_request(attempt_number=1),
            output_sink=lambda _surface, _stdout, _stderr: None,
            revoking_probe=lambda _attempt_id: False,
        )
        with pytest.raises(RuntimeError):
            _wait_for_attempt(handle)


def test_attempt_handle_wipes_raw_output_even_when_the_named_surface_sink_fails() -> None:
    output = _attempt_output(session_id=str(SESSION_ID), marker=MARKER)

    def fail_surface_sink(
        _surface: ClaudeOutputSurface,
        _stdout: bytes,
        _stderr: bytes,
    ) -> None:
        raise RuntimeError("surface unavailable")

    process = subprocess.Popen(
        [sys.executable, "-c", f"import sys; sys.stdout.write({output!r})"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    handle = ClaudeDockerExecAttemptHandle(
        process=process,
        request=_request(attempt_number=1),
        output_sink=fail_surface_sink,
        revoking_probe=lambda _attempt_id: False,
    )

    with pytest.raises(RuntimeError, match="surface unavailable"):
        _wait_for_attempt(handle)

    assert handle.process_reaped is True
    assert handle.raw_buffer_byte_count == 0
    assert handle.drain_captured_output(1) is True


def test_attempt_output_limit_failure_destroys_raw_bytes_and_remains_reapable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(live_capabilities, "_MAXIMUM_ATTEMPT_OUTPUT_BYTES", 64)
    process = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import sys,time; sys.stdout.write('x' * 1024); sys.stdout.flush(); time.sleep(60)",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    state = {"revoking": False}
    captured: list[tuple[ClaudeOutputSurface, bytes, bytes]] = []
    handle = ClaudeDockerExecAttemptHandle(
        process=process,
        request=_request(attempt_number=1),
        output_sink=lambda surface, stdout, stderr: captured.append((surface, stdout, stderr)),
        revoking_probe=lambda _attempt_id: state["revoking"],
    )
    deadline = time.monotonic() + 5
    while True:
        try:
            handle.poll()
        except RuntimeError as error:
            assert "limit" in str(error)
            break
        if time.monotonic() >= deadline:
            raise AssertionError("output limit was not enforced")
        time.sleep(0.01)

    state["revoking"] = True
    assert handle.terminate_process_group(2) is True
    assert handle.drain_captured_output(2) is True
    assert captured == [
        (
            ClaudeOutputSurface.ATTEMPT_1,
            b"claude_attempt_output_limit_exceeded",
            b"",
        )
    ]
    assert handle.raw_buffer_byte_count == 0
    assert handle.process_reaped is True


def test_cleanup_handle_accepts_only_fixed_boolean_envelope_and_wipes_output() -> None:
    payload = {field: True for field in _cleanup_fields()}
    process = subprocess.Popen(
        [
            sys.executable,
            "-c",
            f"import sys; sys.stdout.write({json.dumps(payload)!r})",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    handle = ClaudeEnvironmentCloseSubprocessHandle(process=process)

    observation = _wait_for_cleanup(handle)

    assert observation.cleanup.agent_container_removed is True
    assert observation.cleanup.model_gateway_removed is True
    assert observation.cleanup.oauth_gateway_removed is True
    assert observation.cleanup_driver_reaped is True
    assert observation.captured_output_drained is True
    assert observation.hard_deadline_watchdog_armed is True


def test_cleanup_output_limit_failure_remains_killable_reapable_and_drainable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(live_capabilities, "_MAXIMUM_CLEANUP_OUTPUT_BYTES", 64)
    process = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import sys,time; sys.stdout.write('x' * 1024); sys.stdout.flush(); time.sleep(60)",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    handle = ClaudeEnvironmentCloseSubprocessHandle(process=process)
    deadline = time.monotonic() + 5
    while True:
        try:
            handle.poll()
        except RuntimeError as error:
            assert "limit" in str(error)
            break
        if time.monotonic() >= deadline:
            raise AssertionError("cleanup output limit was not enforced")
        time.sleep(0.01)

    assert handle.terminate_process_group(2) is True
    assert handle.drain_captured_output(2) is True
    assert process.poll() is not None


def test_cleanup_manifest_round_trip_is_fixed_shape_and_contains_no_credentials() -> None:
    manifest = _manifest(captured_output_destroyed=True)

    decoded = parse_claude_cleanup_manifest(manifest.to_bytes())

    assert decoded == manifest
    serialized = manifest.to_bytes()
    assert b"accessToken" not in serialized
    assert b"refreshToken" not in serialized
    assert b"oauth/code" not in serialized

    payload = json.loads(serialized)
    payload["credential"] = "forbidden"
    with pytest.raises(ValueError, match="invalid"):
        parse_claude_cleanup_manifest(json.dumps(payload).encode())

    payload = json.loads(serialized)
    payload["containers"].append(
        {
            "role": "agent",
            "name": "aml-extra-agent",
            "container_id": "6" * 64,
        }
    )
    with pytest.raises(ValueError, match="invalid"):
        parse_claude_cleanup_manifest(json.dumps(payload).encode())


def test_partial_create_manifest_distinguishes_ambiguous_from_unattempted_resources(
    tmp_path,
) -> None:
    environment = ClaudeDeclaredGatewayEnvironment(
        docker=IsolatedDockerClient(
            tmp_path / "docker",
            docker_executable="/usr/bin/docker",
        ),
        image_content_id=IMAGE_ID,
        agent_container_name="aml-agent",
        gateway_container_name="aml-gateway",
        model_gateway_name="aml-model",
        oauth_gateway_name="aml-oauth",
        dns_forwarder_name="aml-dns",
        internal_network_name="aml-internal",
        egress_network_name="aml-egress",
    )
    environment._network_create_attempted.add("internal")
    environment._container_create_attempted.add("dns_forwarder")

    manifest = environment._partial_manifest()
    container_ids = {target.role: target.container_id for target in manifest.containers}
    network_ids = {target.role: target.network_id for target in manifest.networks}

    assert container_ids == {
        "gateway": "0" * 64,
        "dns_forwarder": None,
        "agent": "0" * 64,
    }
    assert network_ids == {"internal": None, "egress": "0" * 64}


def _request(*, attempt_number: int) -> ClaudeAttemptRequest:
    return ClaudeAttemptRequest(
        attempt_id=f"attempt-{attempt_number}",
        attempt_number=attempt_number,
        logical_session_id=SESSION_ID,
        prompt=(
            f"Remember and return exactly {MARKER}"
            if attempt_number == 1
            else "Return the marker from the preceding turn"
        ),
        context_challenge_marker=MARKER,
        agent_phase_started_monotonic=100.0,
        agent_phase_deadline_monotonic=7300.0,
        agent_phase_timeout_seconds=7200,
    )


def _attempt_output(*, session_id: str, marker: str, include_tool: bool = False) -> str:
    content: list[dict[str, str]] = [{"type": "text", "text": marker}]
    if include_tool:
        content.append({"type": "tool_use", "id": "tool-1", "name": "Bash"})
    events = (
        {"type": "system", "subtype": "init", "session_id": session_id},
        {
            "type": "assistant",
            "session_id": session_id,
            "message": {"content": content},
        },
        {
            "type": "result",
            "subtype": "success",
            "is_error": False,
            "num_turns": 1,
            "session_id": session_id,
            "result": marker,
        },
    )
    return "".join(json.dumps(event, separators=(",", ":")) + "\n" for event in events)


def _wait_for_attempt(handle: ClaudeDockerExecAttemptHandle):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        observation = handle.poll()
        if observation is not None:
            return observation
        time.sleep(0.01)
    raise AssertionError("attempt handle did not finish")


def _wait_for_cleanup(handle: ClaudeEnvironmentCloseSubprocessHandle):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        observation = handle.poll()
        if observation is not None:
            return observation
        time.sleep(0.01)
    raise AssertionError("cleanup handle did not finish")


def _cleanup_fields() -> set[str]:
    return {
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


def _manifest(*, captured_output_destroyed: bool) -> ClaudeCleanupManifest:
    return ClaudeCleanupManifest(
        image_content_id=IMAGE_ID,
        containers=(
            ClaudeCleanupContainerTarget("gateway", "aml-gateway", "1" * 64),
            ClaudeCleanupContainerTarget("dns_forwarder", "aml-dns", "2" * 64),
            ClaudeCleanupContainerTarget("agent", "aml-agent", "3" * 64),
        ),
        networks=(
            ClaudeCleanupNetworkTarget("internal", "aml-internal", "4" * 64, True),
            ClaudeCleanupNetworkTarget("egress", "aml-egress", "5" * 64, False),
        ),
        captured_output_destroyed=captured_output_destroyed,
    )
