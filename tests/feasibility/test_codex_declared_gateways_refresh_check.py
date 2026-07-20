from __future__ import annotations

import io
import json
import signal
import subprocess
import sys
import tempfile
from dataclasses import asdict, replace
from pathlib import Path

import pytest

from agent_memory_lab.models.agent import (
    AgentPhaseResult,
    AgentPhaseTerminationReason,
)
from agent_memory_lab.models.policies import AttemptPolicy
from tools.feasibility_checks._support.atomic_declared_gateway import (
    ATOMIC_GATEWAY_PAIR_SCHEMA_VERSION,
    GATEWAY_ATTEMPT_SCHEMA_VERSION,
    AtomicGatewayAttemptEvidence,
    AtomicGatewayAttemptPairEvidence,
    AtomicGatewayKind,
    split_atomic_gateway_pair_evidence,
)
from tools.feasibility_checks._support.controlled_dns_forwarder import (
    ControlledDnsProbeEvidence,
)
from tools.feasibility_checks._support.device_authorization_bootstrap import (
    CODEX_DEVICE_AUTHORIZATION_URL,
    DeviceAuthorizationBootstrapFailure,
    DeviceAuthorizationBootstrapFailureKind,
    DeviceAuthorizationBootstrapResult,
    DeviceAuthorizationPrompt,
)
from tools.feasibility_checks._support.isolated_docker_client import IsolatedDockerClient
from tools.feasibility_checks.container_execution_codex_declared_gateways_refresh.check import (
    _DIRECT_NETWORK_PROBE_SCRIPT,
    AUTH_GATEWAY_NAME,
    INTERNAL_NETWORK_NAME,
    MODEL_GATEWAY_NAME,
    PINNED_CODEX_APP_SERVER_USER_AGENT,
    PINNED_DOCKER_EXECUTABLE,
    PINNED_IMAGE,
    PINNED_IMAGE_CONTENT_ID,
    PINNED_IMAGE_PLATFORM,
    AttemptAgentPhaseClockEvidence,
    AttemptCloseEvidence,
    CodexDeclaredGatewaysEvidence,
    CodexDeclaredGatewaysRefreshCheckFailed,
    CodexEnvironmentCloseClockEvidence,
    _agent_container_create_arguments,
    _AgentPhaseDeadline,
    _close_topology_under_deadline,
    _CloseBarrierDeadline,
    _codex_device_auth_arguments,
    _codex_exec_arguments,
    _ContainerCredentialOutputScanner,
    _DisposableDeclaredGatewayTopology,
    _environment_close_driver_main,
    _execute_provider_attempt,
    _finish_gateway_pair_close,
    _force_expired_access_arguments,
    _gateway_container_create_arguments,
    _gateway_control_arguments,
    _gateway_internal_connect_arguments,
    _host_credential_source_is_absent,
    _network_create_arguments,
    _prepare_codex_home,
    _read_active_agent_process_count,
    _read_gateway_observation,
    _require_passing_evidence,
    _run_boolean_probe,
    _run_credential_free_gateway_substrate_probe,
    _run_official_device_bootstrap,
    _session_continuity_prompts,
    _usage_source_container_create_arguments,
    _verify_agent_device_write_lockdown,
    main,
)


def _gateway_evidence(*, kind: str, attempt_id: str, request_count: int) -> dict[str, object]:
    is_model = kind == "model"
    return {
        "schema_version": GATEWAY_ATTEMPT_SCHEMA_VERSION,
        "gateway_kind": kind,
        "attempt_id": attempt_id,
        "grant_transitions": ["ACTIVE", "REVOKING", "REVOKED"],
        "request_count": request_count + (1 if is_model else 0),
        "provider_request_count": request_count,
        "feasibility_probe_request_count": 0,
        "stream_probe_request_count": 1 if is_model else 0,
        "denied_request_count": 3 if is_model else 2,
        "usage_event_count": 2 if is_model else 0,
        "active_request_count_at_revoke": 1 if is_model else 0,
        "cancelled_inflight_request_count": 1 if is_model else 0,
        "late_usage_count": 1 if is_model else 0,
        "active_request_count_at_seal": 0,
        "streams_drained": True,
        "sealed": True,
    }


def _gateway_pair_evidence(
    *, attempt_id: str, model_request_count: int = 1, oauth_request_count: int = 1
) -> AtomicGatewayAttemptPairEvidence:
    return split_atomic_gateway_pair_evidence(
        json.dumps(
            {
                "schema_version": ATOMIC_GATEWAY_PAIR_SCHEMA_VERSION,
                "attempt_id": attempt_id,
                "agent_phase_timeout_seconds": 7200,
                "grant_state": "REVOKED",
                "grant_transitions": ["ACTIVE", "REVOKING", "REVOKED"],
                "model": _gateway_evidence(
                    kind="model",
                    attempt_id=attempt_id,
                    request_count=model_request_count,
                ),
                "oauth": _gateway_evidence(
                    kind="oauth",
                    attempt_id=attempt_id,
                    request_count=oauth_request_count,
                ),
            }
        )
    )


def test_agent_container_has_only_internal_network_tmpfs_state_and_declared_gateways() -> None:
    arguments = _agent_container_create_arguments(
        container_name="agent-one",
        image_content_id="sha256:" + "a" * 64,
        internal_network_name=INTERNAL_NETWORK_NAME,
        model_gateway_name=MODEL_GATEWAY_NAME,
        auth_gateway_name=AUTH_GATEWAY_NAME,
        dns_forwarder_ipv4="172.28.0.53",
    )

    assert arguments[:2] == ("create", "--name")
    assert arguments[arguments.index("--network") + 1] == INTERNAL_NETWORK_NAME
    assert arguments[arguments.index("--dns") + 1] == "172.28.0.53"
    assert arguments[arguments.index("--dns-option") + 1] == "timeout:1"
    assert arguments[arguments.index("--user") + 1] == "10001:10001"
    assert "--pull" in arguments
    assert arguments[arguments.index("--pull") + 1] == "never"
    assert "--read-only" in arguments
    assert arguments[arguments.index("--cap-drop") + 1] == "ALL"
    assert tuple(
        arguments[index + 1] for index, value in enumerate(arguments) if value == "--cap-add"
    ) == ("CHOWN", "DAC_READ_SEARCH", "KILL", "SETGID", "SETUID")
    assert arguments[arguments.index("--ipc") + 1] == "none"
    assert arguments.count("--tmpfs") == 5
    assert "/dev/mqueue:ro,nosuid,nodev,noexec,mode=0555" in arguments
    assert "CODEX_HOME=/credential-store/.codex" in arguments
    assert any(value.startswith("/credential-store:") for value in arguments)
    assert "--mount" not in arguments
    assert "--volume" not in arguments
    assert "-v" not in arguments
    joined = "\n".join(arguments)
    assert "HTTPS_PROXY" not in joined
    assert "CODEX_AUTHAPI_BASE_URL" not in joined
    assert "refresh_token" not in joined
    assert "access_token" not in joined
    assert "/Users/" not in joined
    assert "~/.codex" not in joined


def test_bootstrap_egress_becomes_the_temporary_default_route() -> None:
    class RecordingDocker:
        def __init__(self) -> None:
            self.calls: list[tuple[str, ...]] = []

        def run(self, *arguments: str) -> subprocess.CompletedProcess[str]:
            self.calls.append(arguments)
            return subprocess.CompletedProcess(arguments, 0, "", "")

    docker = RecordingDocker()
    topology = _DisposableDeclaredGatewayTopology(docker)  # type: ignore[arg-type]

    topology.attach_agent_bootstrap_egress()

    assert docker.calls == [
        (
            "network",
            "connect",
            "--gw-priority",
            "1",
            topology.egress_network,
            topology.agent_container,
        )
    ]


def test_host_credential_source_absence_is_derived_from_the_process_boundary(
    tmp_path: Path,
) -> None:
    client_root = tmp_path / "docker-client"
    home = client_root / "home"
    docker_config = client_root / "docker-config"
    home.mkdir(parents=True)
    docker_config.mkdir()
    container_arguments = _agent_container_create_arguments(
        container_name="agent-one",
        image_content_id="sha256:" + "a" * 64,
        internal_network_name=INTERNAL_NETWORK_NAME,
        model_gateway_name=MODEL_GATEWAY_NAME,
        auth_gateway_name=AUTH_GATEWAY_NAME,
        dns_forwarder_ipv4="172.28.0.53",
    )
    bootstrap_arguments = _codex_device_auth_arguments(
        container_name="agent-one",
        timeout_seconds=60.0,
    )
    environment = {
        "PATH": "/usr/bin:/bin",
        "HOME": str(home),
        "DOCKER_CONFIG": str(docker_config),
    }

    assert _host_credential_source_is_absent(
        container_arguments=container_arguments,
        bootstrap_arguments=bootstrap_arguments,
        bootstrap_timeout_seconds=60.0,
        docker_environment=environment,
    )
    assert not _host_credential_source_is_absent(
        container_arguments=container_arguments,
        bootstrap_arguments=(
            "exec",
            "--tty",
            "agent-one",
            "codex",
            "login",
            "--device-auth",
        ),
        bootstrap_timeout_seconds=60.0,
        docker_environment=environment,
    )
    assert not _host_credential_source_is_absent(
        container_arguments=container_arguments,
        bootstrap_arguments=(
            "exec",
            "--tty",
            "agent-one",
            "sh",
            "-c",
            "stty rows 24 cols 80 && exec codex login --device-auth",
        ),
        bootstrap_timeout_seconds=60.0,
        docker_environment=environment,
    )
    assert not _host_credential_source_is_absent(
        container_arguments=(*container_arguments, "--mount", "/host/.codex:/x"),
        bootstrap_arguments=bootstrap_arguments,
        bootstrap_timeout_seconds=60.0,
        docker_environment=environment,
    )
    assert not _host_credential_source_is_absent(
        container_arguments=container_arguments,
        bootstrap_arguments=bootstrap_arguments,
        bootstrap_timeout_seconds=60.0,
        docker_environment={**environment, "OPENAI_API_KEY": "synthetic"},
    )


def test_codex_exec_declares_model_gateway_without_putting_credentials_in_arguments() -> None:
    arguments = _codex_exec_arguments(
        container_name="agent-one",
        model_gateway_name=MODEL_GATEWAY_NAME,
        auth_gateway_name=AUTH_GATEWAY_NAME,
        provider_arguments=("codex", "exec", "--json", "prompt"),
    )

    assert arguments[:3] == ("exec", "--workdir", "/workspace")
    assert f"HTTPS_PROXY=http://{AUTH_GATEWAY_NAME}:8082" in arguments
    assert "CODEX_AUTHAPI_BASE_URL=https://auth.openai.com" in arguments
    codex_index = arguments.index("codex")
    assert arguments[codex_index + 1 : codex_index + 21] == (
        "--disable",
        "plugins",
        "--disable",
        "remote_plugin",
        "--disable",
        "apps",
        "--config",
        'model_provider="aml_local"',
        "--config",
        'model_providers.aml_local.name="AML Local"',
        "--config",
        (
            "model_providers.aml_local.base_url="
            f'"http://{MODEL_GATEWAY_NAME}:8080/backend-api/codex"'
        ),
        "--config",
        'model_providers.aml_local.wire_api="responses"',
        "--config",
        "model_providers.aml_local.requires_openai_auth=true",
        "--config",
        "model_providers.aml_local.supports_websockets=false",
        "--config",
        'model_reasoning_effort="high"',
    )
    joined = "\n".join(arguments)
    assert "chatgpt_base_url" not in joined
    assert "model_catalog_json" not in joined
    assert "refresh_token" not in joined
    assert "access_token" not in joined
    assert AUTH_GATEWAY_NAME in joined


@pytest.mark.parametrize(
    "provider_arguments",
    (
        ("codex", "--config", 'model_provider="openai"', "exec"),
        ("codex", "--disable", "plugins", "exec"),
        ("codex", "exec", "--model", "gpt-5.3-codex", "--", "prompt"),
        ("codex", "exec", "--model"),
    ),
)
def test_codex_exec_rejects_model_gateway_configuration_overrides(
    provider_arguments: tuple[str, ...],
) -> None:
    with pytest.raises(ValueError, match="pinned Codex|override pinned"):
        _codex_exec_arguments(
            container_name="agent-one",
            model_gateway_name=MODEL_GATEWAY_NAME,
            auth_gateway_name=AUTH_GATEWAY_NAME,
            provider_arguments=provider_arguments,
        )


def test_codex_exec_allows_only_the_pinned_tool_free_disable_prefix() -> None:
    arguments = _codex_exec_arguments(
        container_name="agent-one",
        model_gateway_name=MODEL_GATEWAY_NAME,
        auth_gateway_name=AUTH_GATEWAY_NAME,
        provider_arguments=(
            "codex",
            "--disable",
            "shell_tool",
            "--disable",
            "unified_exec",
            "--disable",
            "js_repl",
            "--disable",
            "js_repl_tools_only",
            "--ask-for-approval",
            "never",
            "exec",
            "--model",
            "gpt-5.6-sol",
            "--",
            "prompt",
        ),
    )

    reasoning_index = arguments.index('model_reasoning_effort="high"')
    assert arguments[reasoning_index + 1 : reasoning_index + 9] == (
        "--disable",
        "shell_tool",
        "--disable",
        "unified_exec",
        "--disable",
        "js_repl",
        "--disable",
        "js_repl_tools_only",
    )


def test_second_attempt_proves_provider_context_without_repeating_the_answer() -> None:
    first_prompt, second_prompt, first_response, remembered_response = _session_continuity_prompts()

    assert first_response in first_prompt
    assert remembered_response in first_prompt
    assert remembered_response not in second_prompt
    assert first_response not in second_prompt
    assert "previous turn" in second_prompt


def test_official_device_bootstrap_and_forced_expiry_never_put_credentials_in_argv() -> None:
    bootstrap = _codex_device_auth_arguments(
        container_name="agent-one",
        timeout_seconds=60.0,
    )
    expiry = _force_expired_access_arguments(container_name="agent-one")

    assert bootstrap[:6] == ("exec", "--user", "0", "agent-one", "node", "-e")
    assert '"providerUid":10001' in bootstrap[6]
    assert (
        '"providerArguments":["/usr/local/lib/node_modules/@openai/codex/'
        "node_modules/@openai/codex-linux-arm64/vendor/"
        'aarch64-unknown-linux-musl/bin/codex","app-server","--stdio"]' in bootstrap[6]
    )
    assert "seccomp_rule_add_array" in bootstrap[6]
    assert "--bounding-set=-all" in bootstrap[6]
    assert '"scannerRunAsUid":0' in bootstrap[6]
    assert "codex" in bootstrap[6]
    assert "app-server" in bootstrap[6]
    assert "--stdio" in bootstrap[6]
    assert PINNED_CODEX_APP_SERVER_USER_AGENT in bootstrap[6]
    assert "/credential-store/.codex" in bootstrap[6]
    assert "--interactive" not in bootstrap
    assert expiry[:2] == ("exec", "--user")
    assert expiry[2:4] == ("10001", "agent-one")
    joined = "\n".join((*bootstrap, *expiry))
    assert "synthetic-secret-value" not in joined
    assert "auth.json" in joined


def test_official_bootstrap_relays_only_the_allowlisted_url_and_code(
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
) -> None:
    prompt = DeviceAuthorizationPrompt(
        verification_url=CODEX_DEVICE_AUTHORIZATION_URL,
        user_code="9JU8-2BECM",
    )

    class DockerBoundary:
        executable = "/verified/docker"

        def subprocess_environment(self) -> dict[str, str]:
            return {"HOME": "/isolated"}

    def fake_bootstrap(**kwargs):
        assert kwargs["arguments"] == (
            "/verified/docker",
            *_codex_device_auth_arguments(
                container_name="agent-one",
                timeout_seconds=60.0,
            ),
        )
        assert kwargs["environment_allowlist"] == {"HOME": "/isolated"}
        assert kwargs["timeout_seconds"] == 60.0
        kwargs["on_prompt"](prompt)
        return DeviceAuthorizationBootstrapResult(prompt=prompt)

    monkeypatch.setattr(
        "tools.feasibility_checks.container_execution_codex_declared_gateways_refresh.check.run_container_local_device_authorization_bootstrap",
        fake_bootstrap,
    )

    inspection = _run_official_device_bootstrap(  # type: ignore[arg-type]
        docker=DockerBoundary(),
        container_name="agent-one",
        timeout_seconds=60.0,
    )

    assert inspection.inspection_completed is True
    assert inspection.secret_exposure_detected is False
    terminal = capfd.readouterr()
    assert terminal.out == ""
    assert terminal.err == (f"Open {CODEX_DEVICE_AUTHORIZATION_URL}\nEnter code 9JU8-2BECM\n")


def test_official_bootstrap_maps_fixed_container_relay_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class DockerBoundary:
        executable = "/verified/docker"

        def subprocess_environment(self) -> dict[str, str]:
            return {"HOME": "/isolated"}

    monkeypatch.setattr(
        "tools.feasibility_checks.container_execution_codex_declared_gateways_refresh.check.run_container_local_device_authorization_bootstrap",
        lambda **kwargs: DeviceAuthorizationBootstrapResult(
            prompt=None,
            failure=DeviceAuthorizationBootstrapFailure(
                DeviceAuthorizationBootstrapFailureKind.SENSITIVE_OUTPUT
            ),
        ),
    )

    with pytest.raises(
        CodexDeclaredGatewaysRefreshCheckFailed,
        match="device_bootstrap_sensitive_output",
    ):
        _run_official_device_bootstrap(  # type: ignore[arg-type]
            docker=DockerBoundary(),
            container_name="agent-one",
            timeout_seconds=60.0,
        )


def test_container_credential_output_scanner_starts_clean_and_counts_one_scan(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class DockerBoundary:
        executable = "/verified/docker"

        def subprocess_environment(self) -> dict[str, str]:
            return {"HOME": "/isolated"}

    def fake_run(*args: object, **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        del args, kwargs
        return subprocess.CompletedProcess(
            (),
            0,
            b'{"secret_exposure_detected":false}',
            b"",
        )

    monkeypatch.setattr(
        "tools.feasibility_checks.container_execution_codex_declared_gateways_refresh.check.subprocess.run",
        fake_run,
    )
    scanner = _ContainerCredentialOutputScanner(  # type: ignore[arg-type]
        docker=DockerBoundary(),
        container_name="agent-one",
    )

    assert scanner.scan_count == 0
    assert scanner.secret_exposure_detected is False
    assert scanner(b"safe stdout", b"safe stderr") is False
    assert scanner.scan_count == 1
    assert scanner.secret_exposure_detected is False


def test_fresh_tmpfs_codex_home_is_initialized_privately_before_bootstrap() -> None:
    class DockerBoundary:
        def __init__(self) -> None:
            self.arguments: tuple[str, ...] | None = None

        def run(self, *arguments: str, check: bool):
            self.arguments = arguments
            assert check is False
            return subprocess.CompletedProcess(
                arguments,
                0,
                json.dumps({"initialized": True}),
                "",
            )

    docker = DockerBoundary()

    _prepare_codex_home(docker, "agent-one")  # type: ignore[arg-type]

    assert docker.arguments is not None
    assert docker.arguments[:4] == ("exec", "--user", "0", "agent-one")
    assert docker.arguments[-1] == "initialize"


def test_close_barrier_observes_zero_non_init_processes_before_gateway_seal() -> None:
    class DockerBoundary:
        def run(
            self,
            *arguments: str,
            check: bool,
            timeout_seconds: float,
        ):
            assert arguments[:4] == ("exec", "--user", "0", "agent-one")
            assert check is False
            assert timeout_seconds == 15.0
            return subprocess.CompletedProcess(
                arguments,
                0,
                json.dumps({"active_process_count": 0}),
                "",
            )

    assert (
        _read_active_agent_process_count(  # type: ignore[arg-type]
            DockerBoundary(),
            "agent-one",
        )
        == 0
    )


def test_agent_device_lockdown_is_derived_from_real_container_write_probes() -> None:
    class DockerBoundary:
        def run(
            self,
            *arguments: str,
            check: bool,
            timeout_seconds: float,
        ):
            assert arguments[:4] == ("exec", "--user", "10001:10001", "agent-one")
            assert check is False
            assert timeout_seconds == 15.0
            return subprocess.CompletedProcess(
                arguments,
                0,
                json.dumps(
                    {
                        "dev_shm_absent": True,
                        "dev_write_denied": True,
                        "dev_mqueue_write_denied": True,
                    }
                ),
                "",
            )

    assert _verify_agent_device_write_lockdown(  # type: ignore[arg-type]
        DockerBoundary(),
        "agent-one",
    )


def test_noncanonical_agent_and_close_overrides_use_two_nonoverlapping_clocks() -> None:
    now = [10.0]
    clock = lambda: now[0]  # noqa: E731
    agent_deadline = _AgentPhaseDeadline(1, clock=clock)
    now[0] = 10.75
    agent_evidence = agent_deadline.finish(
        attempt_id="attempt-1",
        termination_reason="completed",
    )

    close_deadline = _CloseBarrierDeadline(2, clock=clock)
    now[0] = 12.0
    close_evidence = close_deadline.finish(
        attempt_id="attempt-1",
        pre_termination_revocation_invoked=False,
        agent_process_stop_invoked=True,
        agent_process_active_count_at_seal=0,
    )

    assert agent_evidence.deadline_monotonic - agent_evidence.started_monotonic == 1
    assert close_evidence.close_deadline_monotonic - close_evidence.close_started_monotonic == 2
    assert close_evidence.close_started_monotonic == agent_evidence.ended_monotonic


@pytest.mark.parametrize(
    ("agent_timeout_seconds", "expected_operation_timeout_seconds"),
    ((7200, 15.0), (3, 3.0)),
)
def test_agent_deadline_bounds_guard_probe_without_resetting_parent_clock(
    tmp_path: Path,
    agent_timeout_seconds: int,
    expected_operation_timeout_seconds: float,
) -> None:
    now = [100.0]
    observed_timeouts: list[float] = []

    def runner(arguments, **kwargs):
        observed_timeouts.append(kwargs["timeout"])
        now[0] += 1.0
        return subprocess.CompletedProcess(arguments, 0, '{"routed":false}', "")

    docker = IsolatedDockerClient(tmp_path / "docker-client", runner=runner)
    deadline = _AgentPhaseDeadline(agent_timeout_seconds, clock=lambda: now[0])

    routed = _run_boolean_probe(
        docker,
        "agent-one",
        "process.stdout.write(JSON.stringify({routed: false}));",
        (),
        result_key="routed",
        deadline=deadline,
    )

    assert routed is False
    assert observed_timeouts == [expected_operation_timeout_seconds]
    assert deadline.started_monotonic == 100.0
    assert deadline.deadline_monotonic == 100.0 + agent_timeout_seconds
    assert deadline.remaining_seconds() == agent_timeout_seconds - 1.0


@pytest.mark.parametrize(
    ("agent_timeout_seconds", "expected_operation_timeout_seconds"),
    ((7200, 5.0), (3, 3.0)),
)
def test_agent_deadline_bounds_gateway_observation_without_resetting_parent_clock(
    tmp_path: Path,
    agent_timeout_seconds: int,
    expected_operation_timeout_seconds: float,
) -> None:
    now = [200.0]
    observed_timeouts: list[float] = []

    def runner(arguments, **kwargs):
        observed_timeouts.append(kwargs["timeout"])
        now[0] += 1.0
        return subprocess.CompletedProcess(
            arguments,
            0,
            json.dumps(
                {
                    "attempt_id": "attempt-1",
                    "grant_state": "ACTIVE",
                    "model_active_request_count": 1,
                    "oauth_active_request_count": 0,
                    "model_usage_event_count": 1,
                    "model_upstream_complete_downstream_pending_count": 0,
                }
            ),
            "",
        )

    docker = IsolatedDockerClient(tmp_path / "docker-client", runner=runner)
    deadline = _AgentPhaseDeadline(agent_timeout_seconds, clock=lambda: now[0])

    observation = _read_gateway_observation(
        docker,
        "gateway-one",
        "attempt-1",
        deadline=deadline,
    )

    assert observation["grant_state"] == "ACTIVE"
    assert observed_timeouts == [expected_operation_timeout_seconds]
    assert deadline.started_monotonic == 200.0
    assert deadline.deadline_monotonic == 200.0 + agent_timeout_seconds
    assert deadline.remaining_seconds() == agent_timeout_seconds - 1.0


@pytest.mark.parametrize(
    "exit_mode",
    ("normal", "timeout", "parser_error", "transport_exception"),
)
def test_every_provider_exit_path_runs_the_same_revoke_then_close_barrier(
    monkeypatch: pytest.MonkeyPatch,
    exit_mode: str,
) -> None:
    events: list[str] = []
    guard_probe_arguments: list[tuple[str, ...]] = []

    class ProbeBoundary:
        def __init__(self, **_kwargs) -> None:
            pass

        def start_and_wait_until_active(self, **_kwargs) -> None:
            events.append("stream-active")

    class TransportBoundary:
        provider_failure_kind = None

        def __init__(self) -> None:
            self.before_termination = None

        def prepare_attempt_termination(self, callback, agent_deadline) -> None:
            self.before_termination = callback
            assert agent_deadline.timeout_seconds == 7200

    class SessionBoundary:
        def run_agent_phase(self, request, transport):
            events.append("provider")
            if exit_mode == "timeout":
                assert transport.before_termination is not None
                transport.before_termination()
                events.append("forced-stop")
                raise CodexDeclaredGatewaysRefreshCheckFailed("provider_timeout")
            if exit_mode == "parser_error":
                raise ValueError("synthetic parser error")
            if exit_mode == "transport_exception":
                raise RuntimeError("synthetic transport exception")
            return AgentPhaseResult(
                agent_session_id="session-one",
                attempt_id=request.attempt_id,
                termination_reason=AgentPhaseTerminationReason.COMPLETED,
            )

    def activate(*_args, **_kwargs) -> None:
        events.append("active")

    def snapshot_generation(*_args, **_kwargs) -> None:
        events.append("credential-snapshot")

    def begin_revoke(**_kwargs) -> None:
        events.append("revoking")

    pair_evidence = _gateway_pair_evidence(attempt_id="attempt-1")

    def finish_close(**kwargs):
        assert kwargs["deadline"] is not None
        events.append("drain-and-seal")
        return pair_evidence, 0

    monkeypatch.setattr(
        "tools.feasibility_checks.container_execution_codex_declared_gateways_refresh.check._InflightModelStreamProbe",
        ProbeBoundary,
    )
    monkeypatch.setattr(
        "tools.feasibility_checks.container_execution_codex_declared_gateways_refresh.check._snapshot_credential_generation",
        snapshot_generation,
    )
    monkeypatch.setattr(
        "tools.feasibility_checks.container_execution_codex_declared_gateways_refresh.check._activate_gateway",
        activate,
    )
    monkeypatch.setattr(
        "tools.feasibility_checks.container_execution_codex_declared_gateways_refresh.check._begin_gateway_pair_revoke",
        begin_revoke,
    )
    monkeypatch.setattr(
        "tools.feasibility_checks.container_execution_codex_declared_gateways_refresh.check._finish_gateway_pair_close",
        finish_close,
    )
    monkeypatch.setattr(
        "tools.feasibility_checks.container_execution_codex_declared_gateways_refresh.check._run_boolean_probe",
        lambda _docker, _container, _script, arguments, **_kwargs: (
            guard_probe_arguments.append(arguments) or False
        ),
    )
    transport = TransportBoundary()
    call = lambda: _execute_provider_attempt(  # noqa: E731
        docker=object(),  # type: ignore[arg-type]
        session=SessionBoundary(),  # type: ignore[arg-type]
        transport=transport,  # type: ignore[arg-type]
        agent_container_name="agent-one",
        gateway_name="gateway-one",
        attempt_id="attempt-1",
        input_text="hello",
        policy=AttemptPolicy(
            max_attempts_per_coding_task=2,
            agent_phase_timeout_seconds=7200,
        ),
        close_timeout_seconds=30,
    )

    if exit_mode == "normal":
        call()
    else:
        with pytest.raises(CodexDeclaredGatewaysRefreshCheckFailed):
            call()

    assert events.count("revoking") == 1
    assert events.index("credential-snapshot") < events.index("active")
    assert events.index("revoking") < events.index("drain-and-seal")
    assert guard_probe_arguments == [
        (
            MODEL_GATEWAY_NAME,
            "GET",
            "/backend-api/codex/models",
        ),
        (
            MODEL_GATEWAY_NAME,
            "PUT",
            "/backend-api/codex/models?client_version=0.144.1",
        ),
        (
            AUTH_GATEWAY_NAME,
            "example.com:443",
        ),
    ]
    if exit_mode == "timeout":
        assert events.index("revoking") < events.index("forced-stop")


@pytest.mark.parametrize("failure_stage", ("activation", "guard_probe"))
@pytest.mark.parametrize("failure", (RuntimeError("probe"), KeyboardInterrupt(), SystemExit(7)))
def test_every_activation_uncertainty_or_later_failure_runs_the_close_barrier(
    monkeypatch: pytest.MonkeyPatch,
    failure_stage: str,
    failure: BaseException,
) -> None:
    events: list[str] = []

    class ProbeBoundary:
        def __init__(self, **_kwargs) -> None:
            raise AssertionError("the in-flight probe must not start after a guard probe failure")

    def activate(*_args, **kwargs) -> None:
        assert kwargs["agent_deadline"].timeout_seconds == 7200
        events.append("active-or-uncertain")
        if failure_stage == "activation":
            raise failure

    def fail_guard_probe(*_args, **kwargs) -> bool:
        assert kwargs["deadline"].timeout_seconds == 7200
        events.append("guard-probe")
        if failure_stage == "guard_probe":
            raise failure
        raise AssertionError("guard probes must not run after activation becomes uncertain")

    def begin_revoke(**_kwargs) -> None:
        events.append("revoking")

    pair_evidence = _gateway_pair_evidence(attempt_id="attempt-1")

    def finish_close(**kwargs):
        assert kwargs["deadline"] is not None
        assert kwargs["inflight_stream_probe"] is None
        events.append("stop-drain-seal-revoked")
        return pair_evidence, 0

    monkeypatch.setattr(
        "tools.feasibility_checks.container_execution_codex_declared_gateways_refresh.check._InflightModelStreamProbe",
        ProbeBoundary,
    )
    monkeypatch.setattr(
        "tools.feasibility_checks.container_execution_codex_declared_gateways_refresh.check._snapshot_credential_generation",
        lambda *_args, **_kwargs: events.append("credential-snapshot"),
    )
    monkeypatch.setattr(
        "tools.feasibility_checks.container_execution_codex_declared_gateways_refresh.check._activate_gateway",
        activate,
    )
    monkeypatch.setattr(
        "tools.feasibility_checks.container_execution_codex_declared_gateways_refresh.check._run_boolean_probe",
        fail_guard_probe,
    )
    monkeypatch.setattr(
        "tools.feasibility_checks.container_execution_codex_declared_gateways_refresh.check._begin_gateway_pair_revoke",
        begin_revoke,
    )
    monkeypatch.setattr(
        "tools.feasibility_checks.container_execution_codex_declared_gateways_refresh.check._finish_gateway_pair_close",
        finish_close,
    )

    with pytest.raises(CodexDeclaredGatewaysRefreshCheckFailed):
        _execute_provider_attempt(
            docker=object(),  # type: ignore[arg-type]
            session=object(),  # type: ignore[arg-type]
            transport=object(),  # type: ignore[arg-type]
            agent_container_name="agent-one",
            gateway_name="gateway-one",
            attempt_id="attempt-1",
            input_text="hello",
            policy=AttemptPolicy(
                max_attempts_per_coding_task=2,
                agent_phase_timeout_seconds=7200,
            ),
            close_timeout_seconds=30,
        )

    expected_events = [
        "credential-snapshot",
        "active-or-uncertain",
        "revoking",
        "stop-drain-seal-revoked",
    ]
    if failure_stage == "guard_probe":
        expected_events.insert(2, "guard-probe")
    assert events == expected_events


def test_close_barrier_stops_agent_processes_before_stream_drain_and_seal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []
    pair = _gateway_pair_evidence(attempt_id="attempt-1")

    class InflightProbe:
        def drain(self, _deadline) -> None:
            events.append("drain-streams")

    monkeypatch.setattr(
        "tools.feasibility_checks.container_execution_codex_declared_gateways_refresh.check._run_boolean_probe",
        lambda *_args, **_kwargs: False,
    )
    monkeypatch.setattr(
        "tools.feasibility_checks.container_execution_codex_declared_gateways_refresh.check._stop_agent_processes",
        lambda *_args, **_kwargs: events.append("stop-processes"),
    )
    monkeypatch.setattr(
        "tools.feasibility_checks.container_execution_codex_declared_gateways_refresh.check._read_active_agent_process_count",
        lambda *_args, **_kwargs: events.append("observe-processes") or 0,
    )
    monkeypatch.setattr(
        "tools.feasibility_checks.container_execution_codex_declared_gateways_refresh.check._wait_gateway_pair_drained",
        lambda **_kwargs: events.append("wait-gateway"),
    )
    monkeypatch.setattr(
        "tools.feasibility_checks.container_execution_codex_declared_gateways_refresh.check._seal_gateway",
        lambda *_args, **_kwargs: events.append("seal") or pair,
    )

    def persist_rotation(timeout_seconds: float) -> bool:
        assert 0 < timeout_seconds <= 30
        events.append("persist-rotation")
        return True

    returned, process_count = _finish_gateway_pair_close(
        docker=object(),  # type: ignore[arg-type]
        gateway_name="gateway-one",
        agent_container_name="agent-one",
        attempt_id="attempt-1",
        deadline=_CloseBarrierDeadline(30),
        inflight_stream_probe=InflightProbe(),  # type: ignore[arg-type]
        after_agent_process_stop_before_seal=persist_rotation,
    )

    assert returned is pair
    assert process_count == 0
    assert events == [
        "stop-processes",
        "persist-rotation",
        "drain-streams",
        "observe-processes",
        "wait-gateway",
        "seal",
    ]


def test_close_barrier_fails_closed_when_stopped_rotation_is_unproven(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []

    monkeypatch.setattr(
        "tools.feasibility_checks.container_execution_codex_declared_gateways_refresh.check._run_boolean_probe",
        lambda *_args, **_kwargs: False,
    )
    monkeypatch.setattr(
        "tools.feasibility_checks.container_execution_codex_declared_gateways_refresh.check._stop_agent_processes",
        lambda *_args, **_kwargs: events.append("stop-processes"),
    )

    with pytest.raises(
        CodexDeclaredGatewaysRefreshCheckFailed,
        match="credential_rotation_writeback_unproven",
    ):
        _finish_gateway_pair_close(
            docker=object(),  # type: ignore[arg-type]
            gateway_name="gateway-one",
            agent_container_name="agent-one",
            attempt_id="attempt-1",
            deadline=_CloseBarrierDeadline(30),
            after_agent_process_stop_before_seal=(
                lambda _timeout: events.append("persist-failed") or False
            ),
        )

    assert events == ["stop-processes", "persist-failed"]


def test_one_gateway_deployment_and_usage_source_have_only_egress_network() -> None:
    internal = _network_create_arguments("internal-one", internal=True)
    egress = _network_create_arguments("egress-one", internal=False)
    gateway = _gateway_container_create_arguments(
        container_name="gateway-one",
        image_content_id="sha256:" + "a" * 64,
        egress_network_name="egress-one",
        usage_source_alias="usage-one",
    )
    usage_source = _usage_source_container_create_arguments(
        container_name="usage-one",
        image_content_id="sha256:" + "a" * 64,
        egress_network_name="egress-one",
    )

    assert internal == (
        "network",
        "create",
        "--label",
        "agent-memory-lab.feasibility-owner=internal-one",
        "--internal",
        "internal-one",
    )
    assert egress == (
        "network",
        "create",
        "--label",
        "agent-memory-lab.feasibility-owner=egress-one",
        "egress-one",
    )
    assert gateway[gateway.index("--network") + 1] == "egress-one"
    assert usage_source[usage_source.index("--network") + 1] == "egress-one"
    assert "MODEL_GATEWAY_PORT=8080" in gateway
    assert "OAUTH_GATEWAY_PORT=8082" in gateway
    assert not any("GATEWAY_CLOSE_TIMEOUT" in value for value in gateway)
    assert "--read-only" in gateway and "--read-only" in usage_source
    assert "--pull" in gateway and "--pull" in usage_source
    assert "--publish" not in gateway and "--publish" not in usage_source
    assert _gateway_internal_connect_arguments(
        internal_network_name="internal-one",
        gateway_name="gateway-one",
        model_alias="model-gateway",
        oauth_alias="oauth-gateway",
    ) == (
        "network",
        "connect",
        "--alias",
        "model-gateway",
        "--alias",
        "oauth-gateway",
        "internal-one",
        "gateway-one",
    )


def test_topology_close_attempts_every_resource_after_keyboard_interrupt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    docker = IsolatedDockerClient(tmp_path / "docker-client")
    topology = _DisposableDeclaredGatewayTopology(docker)
    topology.container_ids = {
        topology.agent_container: None,
        topology.gateway: None,
        topology.usage_source: None,
        topology.dns_forwarder: None,
    }
    topology.network_ids = {
        topology.internal_network: None,
        topology.egress_network: None,
    }
    attempted_containers: list[str] = []
    attempted_networks: list[str] = []

    def remove_container(
        _container_id: str | None,
        *,
        fallback_identity: object,
    ) -> bool:
        name = fallback_identity.name  # type: ignore[attr-defined]
        attempted_containers.append(name)
        if len(attempted_containers) == 1:
            raise KeyboardInterrupt
        return True

    def remove_network(
        _network_id: str | None,
        *,
        fallback_identity: object,
    ) -> bool:
        attempted_networks.append(fallback_identity.name)  # type: ignore[attr-defined]
        return True

    monkeypatch.setattr(docker, "force_remove_container", remove_container)
    monkeypatch.setattr(docker, "force_remove_network", remove_network)

    result = topology.close()

    assert result == (False, True, True, True, True)
    assert set(attempted_containers) == set(topology.container_ids)
    assert set(attempted_networks) == set(topology.network_ids)


def test_topology_close_attempts_every_network_after_system_exit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    docker = IsolatedDockerClient(tmp_path / "docker-client")
    topology = _DisposableDeclaredGatewayTopology(docker)
    topology.container_ids = {
        topology.agent_container: None,
        topology.gateway: None,
        topology.usage_source: None,
        topology.dns_forwarder: None,
    }
    topology.network_ids = {
        topology.internal_network: None,
        topology.egress_network: None,
    }
    attempted_networks: list[str] = []

    def remove_network(
        _network_id: str | None,
        *,
        fallback_identity: object,
    ) -> bool:
        attempted_networks.append(fallback_identity.name)  # type: ignore[attr-defined]
        if len(attempted_networks) == 1:
            raise SystemExit(2)
        return True

    monkeypatch.setattr(docker, "force_remove_container", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(docker, "force_remove_network", remove_network)

    result = topology.close()

    assert result == (True, True, True, True, False)
    assert set(attempted_networks) == set(topology.network_ids)


def test_environment_close_driver_is_reaped_drained_and_proves_resource_absence(
    tmp_path: Path,
) -> None:
    docker = IsolatedDockerClient(tmp_path / "docker-client")
    production_agent_image = "sha256:" + "9" * 64
    production_infrastructure_image = "sha256:" + "8" * 64
    topology = _DisposableDeclaredGatewayTopology(
        docker,
        agent_image_content_id=production_agent_image,
        infrastructure_image_content_id=production_infrastructure_image,
    )
    topology.container_ids = {
        topology.agent_container: "a" * 64,
        topology.gateway: "b" * 64,
        topology.usage_source: "c" * 64,
        topology.dns_forwarder: "d" * 64,
    }
    topology.network_ids = {
        topology.internal_network: "e" * 64,
        topology.egress_network: "f" * 64,
    }
    captured_input: list[bytes] = []

    class CompletedCleanupDriver:
        pid = 31415
        returncode = 0

        def communicate(self, input: bytes, timeout: float):
            assert 0 < timeout < 2
            captured_input.append(input)
            return (
                json.dumps(
                    {
                        "agent_removed": True,
                        "dns_forwarder_removed": True,
                        "gateway_removed": True,
                        "networks_removed": True,
                        "status": "passed",
                        "usage_source_removed": True,
                    },
                    sort_keys=True,
                ).encode("utf-8"),
                b"",
            )

    def process_factory(*arguments, **kwargs):
        assert arguments[0][-1] == "--internal-environment-close-driver"
        assert kwargs["stdin"] is subprocess.PIPE
        assert kwargs["stdout"] is subprocess.PIPE
        assert kwargs["stderr"] is subprocess.PIPE
        assert kwargs["start_new_session"] is True
        return CompletedCleanupDriver()

    cleanup, clock_evidence = _close_topology_under_deadline(
        topology,
        timeout_seconds=2,
        process_factory=process_factory,
    )

    assert cleanup == (True, True, True, True, True)
    assert len(captured_input) == 1
    payload = json.loads(captured_input[0])
    assert payload["containers"] == {
        "agent": {
            "id": "a" * 64,
            "image_content_id": production_agent_image,
            "name": topology.agent_container,
        },
        "dns_forwarder": {
            "id": "d" * 64,
            "image_content_id": production_infrastructure_image,
            "name": topology.dns_forwarder,
        },
        "gateway": {
            "id": "b" * 64,
            "image_content_id": production_infrastructure_image,
            "name": topology.gateway,
        },
        "usage_source": {
            "id": "c" * 64,
            "image_content_id": production_infrastructure_image,
            "name": topology.usage_source,
        },
    }
    assert clock_evidence.termination_reason == "completed"
    assert clock_evidence.cleanup_driver_forced_termination_requested is False
    assert clock_evidence.cleanup_driver_reaped is True
    assert clock_evidence.captured_output_drained is True
    assert clock_evidence.resource_absence_proven is True
    assert clock_evidence.ended_monotonic <= clock_evidence.deadline_monotonic


@pytest.mark.parametrize("fallback_raises", (False, True))
def test_environment_close_watchdog_kills_reaps_drains_and_retries_absence_proof(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fallback_raises: bool,
) -> None:
    docker = IsolatedDockerClient(tmp_path / "docker-client")
    topology = _DisposableDeclaredGatewayTopology(docker)
    now = [100.0]
    created: list[object] = []
    killed_process_groups: list[tuple[int, int]] = []

    class HungCleanupDriver:
        args = ("cleanup-driver",)
        pid = 111
        returncode = None
        communicate_count = 0

        def communicate(self, input: bytes | None = None, timeout: float = 0):
            del input
            self.communicate_count += 1
            if self.communicate_count == 1:
                now[0] += timeout
                raise subprocess.TimeoutExpired(self.args, timeout)
            now[0] += min(timeout, 0.01)
            self.returncode = -9
            return b"", b""

        def poll(self):
            return self.returncode

    class ForcedCleanupDriver:
        pid = 222

        def __init__(self) -> None:
            self.returncode = None
            self.communicate_count = 0

        def communicate(self, input: bytes | None = None, timeout: float = 0):
            self.communicate_count += 1
            if fallback_raises and self.communicate_count == 1:
                raise RuntimeError("synthetic fallback driver failure")
            if self.communicate_count == 1:
                assert input is not None
            assert timeout > 0
            now[0] += min(timeout, 0.01)
            self.returncode = -9 if fallback_raises else 0
            if fallback_raises:
                return b"", b""
            return (
                json.dumps(
                    {
                        "agent_removed": True,
                        "dns_forwarder_removed": True,
                        "gateway_removed": True,
                        "networks_removed": True,
                        "status": "passed",
                        "usage_source_removed": True,
                    },
                    sort_keys=True,
                ).encode("utf-8"),
                b"",
            )

        def poll(self):
            return self.returncode

    def process_factory(*_args, **_kwargs):
        driver = HungCleanupDriver() if not created else ForcedCleanupDriver()
        created.append(driver)
        return driver

    monkeypatch.setattr(
        "tools.feasibility_checks.container_execution_codex_declared_gateways_refresh.check.os.killpg",
        lambda pid, signal_number: killed_process_groups.append((pid, signal_number)),
    )

    cleanup, clock_evidence = _close_topology_under_deadline(
        topology,
        timeout_seconds=2,
        clock=lambda: now[0],
        process_factory=process_factory,
    )

    assert len(created) == 2
    expected_kills = [(111, signal.SIGKILL)]
    if fallback_raises:
        expected_kills.append((222, signal.SIGKILL))
    assert killed_process_groups == expected_kills
    assert cleanup == ((False,) * 5 if fallback_raises else (True,) * 5)
    assert clock_evidence.termination_reason == "forced"
    assert clock_evidence.cleanup_driver_forced_termination_requested is True
    assert clock_evidence.cleanup_driver_reaped is True
    assert clock_evidence.captured_output_drained is True
    assert clock_evidence.resource_absence_proven is (not fallback_raises)
    assert clock_evidence.ended_monotonic <= clock_evidence.deadline_monotonic


@pytest.mark.parametrize("payload", (b"not-json", b'{"secret":"must-not-escape"}'))
def test_internal_environment_close_driver_rejects_invalid_payload_without_leaking(
    monkeypatch: pytest.MonkeyPatch,
    payload: bytes,
) -> None:
    output = io.StringIO()
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(payload)))
    monkeypatch.setattr(sys, "stdout", output)

    assert _environment_close_driver_main() == 1

    result = json.loads(output.getvalue())
    assert result == {
        "agent_removed": False,
        "dns_forwarder_removed": False,
        "gateway_removed": False,
        "networks_removed": False,
        "status": "failed",
        "usage_source_removed": False,
    }
    assert "must-not-escape" not in output.getvalue()


def test_historical_v2_live_entrypoint_retires_before_device_flow_docker_or_model(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def forbidden(*_args, **_kwargs):
        pytest.fail("retired v2 entrypoint crossed its historical gate")

    monkeypatch.setattr(
        "tools.feasibility_checks.container_execution_codex_declared_gateways_refresh.check.run_interactive_check",
        forbidden,
    )
    monkeypatch.setattr(
        "tools.feasibility_checks.container_execution_codex_declared_gateways_refresh.check._resolve_current_live_runtime_binding",
        forbidden,
    )
    monkeypatch.setattr(
        "tools.feasibility_checks.container_execution_codex_declared_gateways_refresh.check._run_official_device_bootstrap",
        forbidden,
    )

    assert main(["--acknowledge-real-codex-oauth-and-two-tool-free-model-turns"]) == 2
    assert json.loads(capsys.readouterr().out) == {
        "check": "container_execution_codex_declared_gateways_refresh",
        "gate": "historical_v2_live_check_retired",
        "status": "blocked",
    }


@pytest.mark.parametrize(
    "arguments",
    (
        [],
        ["--bootstrap-timeout-seconds", "10"],
        ["--acknowledge-real-codex-oauth"],
        [
            "--bootstrap-timeout-seconds",
            "10",
            "--acknowledge-real-codex-oauth-and-two-tool-free-model-turns",
        ],
    ),
)
def test_cli_requires_exact_leading_live_acknowledgement_before_starting_check(
    arguments: list[str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    calls: list[dict[str, object]] = []
    monkeypatch.setattr(
        "tools.feasibility_checks.container_execution_codex_declared_gateways_refresh.check.run_interactive_check",
        lambda **kwargs: calls.append(kwargs),
    )

    assert main(arguments) == 2

    assert calls == []
    assert json.loads(capsys.readouterr().out) == {
        "check": "container_execution_codex_declared_gateways_refresh",
        "gate": "exact_live_acknowledgement_required",
        "status": "blocked",
    }


@pytest.mark.parametrize(
    "trailing_arguments",
    (
        ["--unknown"],
        ["--bootstrap-timeout-seconds", "not-a-number"],
        ["--help"],
    ),
)
def test_retired_cli_rejects_historical_acknowledgement_with_trailing_arguments(
    trailing_arguments: list[str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    calls: list[dict[str, object]] = []
    monkeypatch.setattr(
        "tools.feasibility_checks.container_execution_codex_declared_gateways_refresh.check.run_interactive_check",
        lambda **kwargs: calls.append(kwargs),
    )

    assert (
        main(
            [
                "--acknowledge-real-codex-oauth-and-two-tool-free-model-turns",
                *trailing_arguments,
            ]
        )
        == 2
    )

    captured = capsys.readouterr()
    assert calls == []
    assert captured.err == ""
    assert json.loads(captured.out) == {
        "check": "container_execution_codex_declared_gateways_refresh",
        "gate": "exact_live_acknowledgement_required",
        "status": "blocked",
    }


def test_gateway_control_is_local_to_shared_gateway_and_never_accepts_secret_material() -> None:
    activate = _gateway_control_arguments(
        gateway_name="model-one",
        command="activate",
        attempt_id="attempt-1",
        agent_phase_timeout_seconds=7200,
    )
    begin_revoke = _gateway_control_arguments(
        gateway_name="model-one",
        command="begin_revoke",
        attempt_id="attempt-1",
    )
    seal = _gateway_control_arguments(
        gateway_name="model-one",
        command="seal",
        attempt_id="attempt-1",
    )

    assert activate[:2] == ("exec", "model-one")
    assert begin_revoke[:2] == ("exec", "model-one")
    assert seal[:2] == ("exec", "model-one")
    assert "127.0.0.1" in "\n".join(activate)
    assert '"command":"activate"' in activate[-1]
    assert '"attempt_id":"attempt-1"' in activate[-1]
    assert '"agent_phase_timeout_seconds":7200' in activate[-1]
    assert '"command":"begin_revoke"' in begin_revoke[-1]
    assert '"command":"seal"' in seal[-1]
    with pytest.raises(ValueError, match="control command"):
        _gateway_control_arguments(
            gateway_name="model-one",
            command="refresh_token",
            attempt_id="synthetic-secret",
        )


def test_gateway_observation_requires_downstream_drain_state() -> None:
    class DockerBoundary:
        def __init__(self, payload: dict[str, object]) -> None:
            self.payload = payload

        def run(self, *_arguments: str, check: bool, timeout_seconds: float):
            assert check is False
            assert timeout_seconds == 5.0
            return subprocess.CompletedProcess([], 0, json.dumps(self.payload), "")

    payload = {
        "attempt_id": "attempt-1",
        "grant_state": "REVOKING",
        "model_active_request_count": 1,
        "oauth_active_request_count": 0,
        "model_usage_event_count": 2,
        "model_upstream_complete_downstream_pending_count": 1,
    }
    assert (
        _read_gateway_observation(  # type: ignore[arg-type]
            DockerBoundary(payload),
            "gateway-one",
            "attempt-1",
        )
        == payload
    )

    payload.pop("model_upstream_complete_downstream_pending_count")
    with pytest.raises(CodexDeclaredGatewaysRefreshCheckFailed):
        _read_gateway_observation(  # type: ignore[arg-type]
            DockerBoundary(payload),
            "gateway-one",
            "attempt-1",
        )


def test_gateway_attempt_evidence_is_fixed_schema_and_contains_no_route_or_secret_data() -> None:
    pair = _gateway_pair_evidence(attempt_id="attempt-2")
    parsed = pair.oauth

    assert parsed == AtomicGatewayAttemptEvidence(
        schema_version=GATEWAY_ATTEMPT_SCHEMA_VERSION,
        gateway_kind=AtomicGatewayKind.OAUTH,
        attempt_id="attempt-2",
        grant_transitions=("ACTIVE", "REVOKING", "REVOKED"),
        request_count=1,
        provider_request_count=1,
        feasibility_probe_request_count=0,
        stream_probe_request_count=0,
        denied_request_count=2,
        usage_event_count=0,
        active_request_count_at_revoke=0,
        cancelled_inflight_request_count=0,
        late_usage_count=0,
        active_request_count_at_seal=0,
        streams_drained=True,
        sealed=True,
    )
    assert set(asdict(parsed)) == {
        "schema_version",
        "gateway_kind",
        "attempt_id",
        "grant_transitions",
        "request_count",
        "provider_request_count",
        "feasibility_probe_request_count",
        "stream_probe_request_count",
        "denied_request_count",
        "usage_event_count",
        "active_request_count_at_revoke",
        "cancelled_inflight_request_count",
        "late_usage_count",
        "active_request_count_at_seal",
        "streams_drained",
        "sealed",
    }

    raw = json.loads(json.dumps(asdict(pair)))
    raw["oauth"]["authorization_header"] = "synthetic-secret"
    with pytest.raises(ValueError, match="gateway evidence"):
        split_atomic_gateway_pair_evidence(json.dumps(raw))


def test_combined_gate_requires_both_surfaces_forced_refresh_and_store_confinement() -> None:
    atomic_pairs = (
        _gateway_pair_evidence(attempt_id="attempt-1", oauth_request_count=0),
        _gateway_pair_evidence(attempt_id="attempt-2", oauth_request_count=1),
    )
    model_attempts = tuple(pair.model for pair in atomic_pairs)
    oauth_attempts = tuple(pair.oauth for pair in atomic_pairs)
    passing = CodexDeclaredGatewaysEvidence(
        check="container_execution_codex_declared_gateways_refresh",
        status="passed",
        docker_client_sha256="d47cb47a20588824b34d3cbce275a12d2095e9ce5cce14cb467899d7c788b0a1",
        attempts_completed=2,
        logical_session_stable=True,
        provider_thread_resumed=True,
        forced_refresh_requested=True,
        refresh_observed=True,
        credential_store_changed_by_harness_before_attempt_two=True,
        credential_store_changed_by_provider_during_attempt_two=True,
        forced_expiry_marker_observed=True,
        forced_expiry_marker_cleared_by_provider=True,
        credential_change_confined_to_tmpfs_store=True,
        host_credential_source_absent=True,
        direct_model_route_denied=True,
        direct_auth_route_denied=True,
        general_network_denied=True,
        dns_external_resolution_denied=True,
        controlled_dns_evidence=ControlledDnsProbeEvidence(
            bootstrap_standard_resolution_observed=True,
            bootstrap_embedded_dns_udp_resolution_observed=True,
            bootstrap_forwarder_udp_resolution_observed=True,
            bootstrap_embedded_dns_tcp_resolution_observed=True,
            bootstrap_forwarder_tcp_resolution_observed=True,
            declared_aliases_resolved_to_owned_gateway=True,
            standard_external_resolution_denied_after_lockdown=True,
            embedded_dns_udp_bypass_denied_after_lockdown=True,
            embedded_dns_tcp_bypass_denied_after_lockdown=True,
            forwarder_udp_query_refused_after_lockdown=True,
            forwarder_tcp_query_refused_after_lockdown=True,
            tcp_invalid_frames_rejected=True,
            active_forward_count_zero_at_lockdown=True,
            denied_query_count_after_lockdown=10,
            forwarded_query_count_frozen_after_lockdown=True,
            forwarder_has_only_internal_network=True,
            agent_has_only_internal_network=True,
            agent_removed=True,
            gateway_removed=True,
            forwarder_removed=True,
            networks_removed=True,
        ),
        undeclared_device_writes_denied=True,
        device_bootstrap_output_inspection_completed=True,
        secret_output_inspection_completed=True,
        secret_exposure_detected=False,
        atomic_gateway_attempt_pairs=atomic_pairs,
        model_gateway_attempts=model_attempts,
        oauth_gateway_attempts=oauth_attempts,
        model_wrong_path_denied_for_attempts=(True, True),
        model_wrong_method_denied_for_attempts=(True, True),
        oauth_wrong_authority_denied_for_attempts=(True, True),
        container_removed=True,
        gateways_removed=True,
        usage_source_removed=True,
        networks_removed=True,
        agent_process_active_counts_at_seal=(0, 0),
        agent_deadline_seconds=7200,
        close_deadline_seconds=30,
        environment_close_timeout_seconds=60,
        attempt_agent_phase_clock_evidence=(
            AttemptAgentPhaseClockEvidence(
                attempt_id="attempt-1",
                started_monotonic=0.0,
                deadline_monotonic=7200.0,
                ended_monotonic=9.0,
                timeout_seconds=7200,
                termination_reason="completed",
            ),
            AttemptAgentPhaseClockEvidence(
                attempt_id="attempt-2",
                started_monotonic=8000.0,
                deadline_monotonic=15200.0,
                ended_monotonic=8009.0,
                timeout_seconds=7200,
                termination_reason="completed",
            ),
        ),
        attempt_close_evidence=(
            AttemptCloseEvidence(
                attempt_id="attempt-1",
                close_started_monotonic=10.0,
                close_deadline_monotonic=40.0,
                close_ended_monotonic=11.0,
                pre_termination_revocation_invoked=False,
                agent_process_stop_invoked=True,
                agent_process_active_count_at_seal=0,
            ),
            AttemptCloseEvidence(
                attempt_id="attempt-2",
                close_started_monotonic=8010.0,
                close_deadline_monotonic=8040.0,
                close_ended_monotonic=8011.0,
                pre_termination_revocation_invoked=False,
                agent_process_stop_invoked=True,
                agent_process_active_count_at_seal=0,
            ),
        ),
        environment_close_clock_evidence=CodexEnvironmentCloseClockEvidence(
            started_monotonic=8012.0,
            deadline_monotonic=8072.0,
            ended_monotonic=8013.0,
            timeout_seconds=60,
            termination_reason="completed",
            cleanup_driver_forced_termination_requested=False,
            cleanup_driver_reaped=True,
            captured_output_drained=True,
            resource_absence_proven=True,
        ),
    )

    assert _require_passing_evidence(passing) is passing
    with pytest.raises(CodexDeclaredGatewaysRefreshCheckFailed):
        _require_passing_evidence(
            replace(
                passing,
                model_gateway_attempts=(
                    replace(
                        model_attempts[0],
                        request_count=1,
                        provider_request_count=0,
                    ),
                    model_attempts[1],
                ),
            )
        )
    with pytest.raises(
        CodexDeclaredGatewaysRefreshCheckFailed,
        match="provider_refresh_unproven",
    ):
        _require_passing_evidence(
            replace(
                passing,
                credential_store_changed_by_provider_during_attempt_two=False,
            )
        )


def _docker_fixture_available() -> bool:
    try:
        with tempfile.TemporaryDirectory(prefix="aml-codex-gateway-test-") as directory:
            docker = IsolatedDockerClient(
                Path(directory),
                docker_executable=PINNED_DOCKER_EXECUTABLE,
            )
            daemon = docker.run(
                "version",
                "--format",
                "{{.Server.Version}}",
                check=False,
                timeout_seconds=5.0,
            )
            image = docker.resolve_local_image(PINNED_IMAGE)
    except (FileNotFoundError, RuntimeError, subprocess.TimeoutExpired):
        return False
    return (
        daemon.returncode == 0
        and image is not None
        and image.content_id == PINNED_IMAGE_CONTENT_ID
        and image.platform == PINNED_IMAGE_PLATFORM
    )


@pytest.mark.skipif(
    not _docker_fixture_available(),
    reason="requires a running Docker daemon and the pinned provider image",
)
def test_real_docker_substrate_atomically_revokes_both_surfaces_and_denies_direct_egress() -> None:
    evidence = _run_credential_free_gateway_substrate_probe()

    assert evidence.model_gateway_attempts[0].request_count >= 1
    assert all(
        attempt.stream_probe_request_count == 1
        and attempt.active_request_count_at_revoke >= 1
        and attempt.cancelled_inflight_request_count >= 1
        and attempt.late_usage_count == 1
        and attempt.active_request_count_at_seal == 0
        for attempt in evidence.model_gateway_attempts
    )
    assert evidence.oauth_gateway_attempts[0].request_count >= 1
    assert evidence.oauth_gateway_attempts[0].denied_request_count >= 1
    assert evidence.direct_model_route_denied
    assert evidence.direct_auth_route_denied
    assert evidence.general_network_denied
    assert evidence.atomic_revoke_proven_for_attempts == (True, True)
    assert evidence.model_wrong_path_denied_for_attempts == (True, True)
    assert evidence.model_wrong_method_denied_for_attempts == (True, True)
    assert evidence.oauth_wrong_authority_denied_for_attempts == (True, True)
    assert evidence.agent_container_removed
    assert evidence.gateway_removed
    assert evidence.usage_source_removed
    assert evidence.networks_removed


@pytest.mark.skipif(
    not _docker_fixture_available(),
    reason="requires a running Docker daemon and the pinned provider image",
)
def test_real_combined_topology_proves_dns_lockdown_without_credentials() -> None:
    with tempfile.TemporaryDirectory(prefix="aml-codex-combined-dns-test-") as directory:
        docker = IsolatedDockerClient(
            Path(directory),
            docker_executable=PINNED_DOCKER_EXECUTABLE,
        )
        image = docker.resolve_local_image(PINNED_IMAGE)
        assert image is not None
        assert image.content_id == PINNED_IMAGE_CONTENT_ID
        assert image.platform == PINNED_IMAGE_PLATFORM
        topology = _DisposableDeclaredGatewayTopology(docker)
        try:
            topology.open()
            bootstrap = topology.prove_dns_bootstrap()
            topology.attach_agent_bootstrap_egress()
            ipv6_result = docker.run(
                "exec",
                topology.agent_container,
                "node",
                "-e",
                (
                    "require('dns').resolve6('auth.openai.com',(error,addresses)=>"
                    "process.stdout.write(JSON.stringify({resolved:!error&&"
                    "Array.isArray(addresses)&&addresses.length>0})))"
                ),
                check=False,
                timeout_seconds=8.0,
            )
            assert ipv6_result.returncode == 0
            assert ipv6_result.stderr == ""
            assert json.loads(ipv6_result.stdout) == {"resolved": True}
            assert _run_boolean_probe(
                docker,
                topology.agent_container,
                _DIRECT_NETWORK_PROBE_SCRIPT,
                ("auth.openai.com", "443"),
                result_key="connected",
            )
            locked, post = topology.lock_dns_and_prove_denial()
            topology.detach_agent_bootstrap_egress()
            assert topology.dns_forwarder_has_only_internal_network()
            assert topology.agent_has_only_internal_network()
            assert bootstrap.declared_aliases_resolved_to_owned_gateway
            assert locked.active_forward_count == 0
            assert post.embedded_dns_udp_bypass_denied
            assert post.embedded_dns_tcp_bypass_denied
            assert post.forwarder_udp_query_refused
            assert post.forwarder_tcp_query_refused
        finally:
            assert topology.close() == (True, True, True, True, True)
