from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from urllib.parse import urlencode

import pytest

from tools.feasibility_checks._support.isolated_docker_client import IsolatedDockerClient
from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh.bootstrap_relay import (  # noqa: E501
    ClaudeBootstrapRelayFailed,
    execute_claude_subscription_bootstrap_relay,
)
from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh.live_handoff import (  # noqa: E501
    ClaudeLiveHandoffFailed,
    ClaudeLiveHandoffFailureKind,
)
from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh.live_raw_io import (  # noqa: E501
    ClaudeCliBootstrapRawIO,
)

STATE = "state-value-123456789-abcdefghijklmnopqrstuvwxyz"
CHALLENGE = "challenge-value-123456789-abcdefghijklmnopqrstu"
AUTHORIZATION_CODE = "authorization-code-123456789-abcdefghijklmnop"
SCOPES = (
    "org:create_api_key user:profile user:inference "
    "user:sessions:claude_code user:mcp_servers user:file_upload"
)


class _Registrar:
    def __init__(self) -> None:
        self.values: set[str] = set()

    def register(self, values: tuple[str, ...]) -> int:
        self.values.update(values)
        return len(self.values)


class _Scanner:
    def __init__(self) -> None:
        self.initialized = False
        self.payloads: list[bytes] = []

    def initialize(self) -> bool:
        self.initialized = True
        return True

    def __call__(self, stdout: bytes, stderr: bytes) -> bool:
        assert self.initialized
        payload = stdout + b"\x00" + stderr
        self.payloads.append(payload)
        return any(value.encode() in payload for value in (STATE, CHALLENGE, AUTHORIZATION_CODE))


def test_concrete_raw_io_runs_only_fixed_login_and_destroys_owned_buffers(
    tmp_path: Path,
) -> None:
    authorization_url = _authorization_url()
    prompt = f"Open this URL:\n{authorization_url}\nPaste code:\n".encode()
    handoff = f"{AUTHORIZATION_CODE}#{STATE}\n".encode()
    script = (
        "import sys\n"
        f"sys.stdout.buffer.write({prompt!r}); sys.stdout.buffer.flush()\n"
        "value = sys.stdin.buffer.readline()\n"
        f"if value != {handoff!r}: raise SystemExit(3)\n"
        "sys.stderr.buffer.write(b'Login successful\\n'); sys.stderr.buffer.flush()\n"
    )
    captured: dict[str, object] = {}

    def process_factory(arguments, **kwargs):
        captured["arguments"] = tuple(arguments)
        captured["environment"] = dict(kwargs["env"])
        return subprocess.Popen([sys.executable, "-c", script], **kwargs)

    browser_urls: list[str] = []
    docker = IsolatedDockerClient(tmp_path / "docker", docker_executable=sys.executable)
    raw_io = ClaudeCliBootstrapRawIO(
        docker=docker,
        container_name="aml-claude-agent",
        oauth_gateway_name="aml-claude-oauth",
        browser_relay=lambda url: browser_urls.append(url) is None,
        handoff_reader=lambda maximum: handoff,
        credential_materialized=lambda: True,
        process_factory=process_factory,
        prompt_timeout_seconds=5,
        login_timeout_seconds=5,
    )
    scanner = _Scanner()

    evidence = execute_claude_subscription_bootstrap_relay(
        raw_io=raw_io,
        secret_registrar=_Registrar(),
        post_login_scanner=scanner,
    )

    arguments = captured["arguments"]
    assert isinstance(arguments, tuple)
    assert arguments[0] == sys.executable
    assert arguments[-4:] == ("claude", "auth", "login", "--claudeai")
    environment = captured["environment"]
    assert isinstance(environment, dict)
    assert set(environment) == {"PATH", "HOME", "DOCKER_CONFIG"}
    assert browser_urls == [authorization_url]
    assert evidence.login_completion.credential_materialized is True
    assert evidence.retained_output.retained_surface_count == 2
    assert raw_io.process_reaped is True
    assert raw_io.raw_buffer_byte_count == 0
    assert "authorization-code" not in repr(raw_io)
    assert all(
        secret.encode() not in payload
        for payload in scanner.payloads
        for secret in (STATE, CHALLENGE, AUTHORIZATION_CODE)
    )


def test_oversized_prompt_fails_closed_kills_process_group_and_reaps(
    tmp_path: Path,
) -> None:
    script = (
        "import sys,time\n"
        "sys.stdout.buffer.write(b'x' * (300 * 1024)); sys.stdout.buffer.flush()\n"
        "time.sleep(60)\n"
    )

    def process_factory(_arguments, **kwargs):
        return subprocess.Popen([sys.executable, "-c", script], **kwargs)

    docker = IsolatedDockerClient(tmp_path / "docker", docker_executable=sys.executable)
    raw_io = ClaudeCliBootstrapRawIO(
        docker=docker,
        container_name="aml-claude-agent",
        oauth_gateway_name="aml-claude-oauth",
        browser_relay=lambda _url: True,
        handoff_reader=lambda _maximum: b"unused",
        credential_materialized=lambda: False,
        process_factory=process_factory,
        prompt_timeout_seconds=5,
        login_timeout_seconds=5,
    )

    with pytest.raises(ClaudeBootstrapRelayFailed) as raised:
        execute_claude_subscription_bootstrap_relay(
            raw_io=raw_io,
            secret_registrar=_Registrar(),
            post_login_scanner=_Scanner(),
        )

    assert raised.value.kind == "authorization_prompt_rejected"
    assert raw_io.process_reaped is True
    assert raw_io.raw_buffer_byte_count == 0
    assert "x" * 100 not in str(raised.value)


def test_browser_failure_never_puts_the_authorization_url_in_exception(
    tmp_path: Path,
) -> None:
    authorization_url = _authorization_url()
    prompt = f"Open this URL:\n{authorization_url}\n".encode()
    script = (
        "import sys,time\n"
        f"sys.stdout.buffer.write({prompt!r}); sys.stdout.buffer.flush()\n"
        "time.sleep(60)\n"
    )

    def process_factory(_arguments, **kwargs):
        return subprocess.Popen([sys.executable, "-c", script], **kwargs)

    docker = IsolatedDockerClient(tmp_path / "docker", docker_executable=sys.executable)
    raw_io = ClaudeCliBootstrapRawIO(
        docker=docker,
        container_name="aml-claude-agent",
        oauth_gateway_name="aml-claude-oauth",
        browser_relay=lambda _url: False,
        handoff_reader=lambda _maximum: b"unused",
        credential_materialized=lambda: False,
        process_factory=process_factory,
        prompt_timeout_seconds=5,
        login_timeout_seconds=5,
    )

    with pytest.raises(ClaudeBootstrapRelayFailed) as raised:
        execute_claude_subscription_bootstrap_relay(
            raw_io=raw_io,
            secret_registrar=_Registrar(),
            post_login_scanner=_Scanner(),
        )

    assert raised.value.kind == "browser_relay_failed"
    assert authorization_url not in str(raised.value)
    assert raw_io.process_reaped is True
    assert raw_io.raw_buffer_byte_count == 0


@pytest.mark.parametrize(
    "failure_kind",
    (
        ClaudeLiveHandoffFailureKind.TIMED_OUT,
        ClaudeLiveHandoffFailureKind.CANCELLED,
        ClaudeLiveHandoffFailureKind.OUTPUT_REJECTED,
    ),
)
def test_hidden_handoff_failure_is_sanitized_and_reaps_the_login_process(
    tmp_path: Path,
    failure_kind: ClaudeLiveHandoffFailureKind,
) -> None:
    authorization_url = _authorization_url()
    prompt = f"Open this URL:\n{authorization_url}\n".encode()
    script = (
        "import sys,time\n"
        f"sys.stdout.buffer.write({prompt!r}); sys.stdout.buffer.flush()\n"
        "time.sleep(60)\n"
    )

    def process_factory(_arguments, **kwargs):
        return subprocess.Popen([sys.executable, "-c", script], **kwargs)

    def reject_handoff(_maximum: int) -> bytes:
        raise ClaudeLiveHandoffFailed(failure_kind)

    docker = IsolatedDockerClient(tmp_path / "docker", docker_executable=sys.executable)
    raw_io = ClaudeCliBootstrapRawIO(
        docker=docker,
        container_name="aml-claude-agent",
        oauth_gateway_name="aml-claude-oauth",
        browser_relay=lambda _url: True,
        handoff_reader=reject_handoff,
        credential_materialized=lambda: False,
        process_factory=process_factory,
        prompt_timeout_seconds=5,
        login_timeout_seconds=5,
    )

    with pytest.raises(ClaudeBootstrapRelayFailed) as raised:
        execute_claude_subscription_bootstrap_relay(
            raw_io=raw_io,
            secret_registrar=_Registrar(),
            post_login_scanner=_Scanner(),
        )

    assert raised.value.kind == "one_time_handoff_rejected"
    assert failure_kind.value not in str(raised.value)
    assert authorization_url not in str(raised.value)
    assert raw_io.process_reaped is True
    assert raw_io.raw_buffer_byte_count == 0


def _authorization_url() -> str:
    return "https://claude.com/cai/oauth/authorize?" + urlencode(
        (
            ("code", "true"),
            ("client_id", "9d1c250a-e61b-44d9-88ed-5944d1962f5e"),
            ("response_type", "code"),
            ("redirect_uri", "https://platform.claude.com/oauth/code/callback"),
            ("scope", SCOPES),
            ("code_challenge", CHALLENGE),
            ("code_challenge_method", "S256"),
            ("state", STATE),
        )
    )
