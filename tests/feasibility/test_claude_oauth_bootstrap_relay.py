from __future__ import annotations

from urllib.parse import urlencode

import pytest

from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh.bootstrap_relay import (  # noqa: E501
    ClaudeBootstrapLoginCompletionEvidence,
    ClaudeBootstrapRelayFailed,
    ClaudeBootstrapRetainedOutputEvidence,
    execute_claude_subscription_bootstrap_relay,
)

STATE = "state-value-123456789-abcdefghijklmnopqrstuvwxyz"
CHALLENGE = "challenge-value-123456789-abcdefghijklmnopqrstu"
AUTHORIZATION_CODE = "authorization-code-123456789-abcdefghijklmnop"
PINNED_SCOPE = (
    "org:create_api_key user:profile user:inference "
    "user:sessions:claude_code user:mcp_servers user:file_upload"
)


def _authorization_url(
    *,
    host: str = "claude.com",
    redirect_uri: str = "https://platform.claude.com/oauth/code/callback",
    scope: str = PINNED_SCOPE,
    include_code_mode: bool = True,
    include_state: bool = True,
    extra_query: tuple[tuple[str, str], ...] = (),
) -> str:
    query: list[tuple[str, str]] = [
        ("client_id", "9d1c250a-e61b-44d9-88ed-5944d1962f5e"),
        ("response_type", "code"),
        (
            "redirect_uri",
            redirect_uri,
        ),
        ("scope", scope),
        ("code_challenge", CHALLENGE),
        ("code_challenge_method", "S256"),
    ]
    if include_code_mode:
        query.insert(0, ("code", "true"))
    if include_state:
        query.append(("state", STATE))
    query.extend(extra_query)
    return f"https://{host}/cai/oauth/authorize?{urlencode(query)}"


class _Registrar:
    def __init__(self, events: list[str]) -> None:
        self.events = events
        self.values: set[str] = set()

    def register(self, values: tuple[str, ...]) -> int:
        self.events.append("register:" + ",".join(_classify(value) for value in values))
        self.values.update(values)
        return len(self.values)


class _Scanner:
    def __init__(self, secrets: tuple[str, ...], events: list[str]) -> None:
        self._secrets = secrets
        self.events = events
        self.initialized = False
        self.payloads: list[bytes] = []

    def initialize(self) -> bool:
        self.events.append("scanner:initialize-after-login")
        self.initialized = True
        return True

    def __call__(self, stdout: bytes, stderr: bytes) -> bool:
        assert self.initialized
        payload = stdout + b"\x00" + stderr
        self.payloads.append(payload)
        return any(secret.encode("utf-8") in payload for secret in self._secrets)


class _RawIO:
    def __init__(
        self,
        *,
        authorization_url: str,
        handoff: str,
        events: list[str],
        retained_stdout: bytes = b"Login successful",
        login_completion: ClaudeBootstrapLoginCompletionEvidence | None = None,
    ) -> None:
        self.events = events
        self.authorization_url = authorization_url
        self.handoff = handoff
        self.retained_stdout = retained_stdout
        self.login_completion = login_completion or ClaudeBootstrapLoginCompletionEvidence(
            provider_process_exited=True,
            exit_status_zero=True,
            credential_materialized=True,
            final_output_bounded=True,
        )
        self.prompt_destroyed = False
        self.all_buffers_destroyed = False

    def read_bounded_authorization_prompt(self) -> tuple[bytes, bytes]:
        self.events.append("io:read-prompt")
        return (
            f"Open this URL in your browser:\n{self.authorization_url}\n".encode(),
            b"",
        )

    def relay_official_browser_url(self, authorization_url: str) -> bool:
        assert authorization_url == self.authorization_url
        self.events.append("io:relay-browser-url")
        return True

    def receive_bounded_one_time_handoff(self) -> bytes:
        self.events.append("io:receive-handoff")
        return (self.handoff + "\n").encode()

    def submit_one_time_handoff(self, handoff: bytes) -> bool:
        assert handoff == (self.handoff + "\n").encode()
        self.events.append("io:submit-handoff")
        return True

    def destroy_consumed_prompt_and_handoff(self) -> bool:
        self.events.append("io:destroy-consumed-raw")
        self.prompt_destroyed = True
        return True

    def finish_login(self) -> ClaudeBootstrapLoginCompletionEvidence:
        assert self.prompt_destroyed
        self.events.append("io:finish-login")
        return self.login_completion

    def scan_and_destroy_retained_output(
        self,
        scanner: _Scanner,
    ) -> ClaudeBootstrapRetainedOutputEvidence:
        self.events.append("io:scan-retained-output")
        exposed = scanner(self.retained_stdout, b"")
        return ClaudeBootstrapRetainedOutputEvidence(
            retained_surface_count=1,
            every_surface_scanned=True,
            secret_exposure_detected=exposed,
            retained_surfaces_destroyed=True,
        )

    def destroy_all_raw_buffers(self) -> bool:
        self.events.append("io:destroy-all-raw")
        self.all_buffers_destroyed = True
        return True


def test_relay_registers_every_one_time_value_before_its_only_allowed_sink() -> None:
    events: list[str] = []
    authorization_url = _authorization_url()
    handoff = f"{AUTHORIZATION_CODE}#{STATE}"
    raw_io = _RawIO(
        authorization_url=authorization_url,
        handoff=handoff,
        events=events,
    )
    registrar = _Registrar(events)
    scanner = _Scanner((STATE, CHALLENGE, AUTHORIZATION_CODE), events)

    evidence = execute_claude_subscription_bootstrap_relay(
        raw_io=raw_io,
        secret_registrar=registrar,
        post_login_scanner=scanner,
    )

    assert events.index("register:state,challenge") < events.index("io:relay-browser-url")
    assert events.index("register:code,state") < events.index("io:submit-handoff")
    assert events.index("io:finish-login") < events.index("scanner:initialize-after-login")
    assert raw_io.prompt_destroyed is True
    assert raw_io.all_buffers_destroyed is True
    assert evidence.official_authorization_url_relayed is True
    assert evidence.initial_one_time_value_count == 2
    assert evidence.registered_one_time_value_count == 3
    assert evidence.raw_bootstrap_streams_returned is False
    assert evidence.raw_bootstrap_streams_persisted is False
    assert evidence.post_login_credential_scanner_initialized is True
    assert evidence.retained_output.secret_exposure_detected is False
    assert evidence.serialized_evidence_secret_free is True
    assert all(secret not in repr(evidence) for secret in (STATE, CHALLENGE, AUTHORIZATION_CODE))
    assert all(
        secret.encode("utf-8") not in scanner.payloads[-1]
        for secret in (STATE, CHALLENGE, AUTHORIZATION_CODE)
    )


@pytest.mark.parametrize(
    "authorization_url",
    (
        _authorization_url(host="attacker.example"),
        _authorization_url(redirect_uri="https://attacker.example/callback"),
        _authorization_url(
            scope="user:profile user:inference user:sessions:claude_code "
            "user:mcp_servers user:file_upload"
        ),
        _authorization_url(scope=PINNED_SCOPE + " user:write"),
        _authorization_url(include_code_mode=False),
        _authorization_url(extra_query=(("state", STATE),)),
        _authorization_url(extra_query=(("mystery_secret", STATE),)),
        _authorization_url(include_state=False),
    ),
)
def test_authorization_prompt_fails_closed_before_browser_relay(
    authorization_url: str,
) -> None:
    events: list[str] = []
    raw_io = _RawIO(
        authorization_url=authorization_url,
        handoff=f"{AUTHORIZATION_CODE}#{STATE}",
        events=events,
    )

    with pytest.raises(ClaudeBootstrapRelayFailed) as raised:
        execute_claude_subscription_bootstrap_relay(
            raw_io=raw_io,
            secret_registrar=_Registrar(events),
            post_login_scanner=_Scanner((STATE,), events),
        )

    assert raised.value.kind == "authorization_prompt_rejected"
    assert "io:relay-browser-url" not in events
    assert raw_io.all_buffers_destroyed is True
    assert STATE not in str(raised.value)


def test_handoff_state_mismatch_is_never_submitted_to_provider() -> None:
    events: list[str] = []
    wrong_state = "wrong-state-123456789-abcdefghijklmnopqrstuvwxyz"
    raw_io = _RawIO(
        authorization_url=_authorization_url(),
        handoff=f"{AUTHORIZATION_CODE}#{wrong_state}",
        events=events,
    )

    with pytest.raises(ClaudeBootstrapRelayFailed) as raised:
        execute_claude_subscription_bootstrap_relay(
            raw_io=raw_io,
            secret_registrar=_Registrar(events),
            post_login_scanner=_Scanner((STATE, wrong_state), events),
        )

    assert raised.value.kind == "one_time_handoff_rejected"
    assert "io:submit-handoff" not in events
    assert raw_io.all_buffers_destroyed is True
    assert wrong_state not in str(raised.value)


def test_post_login_scanner_rejects_secret_in_any_retained_output() -> None:
    events: list[str] = []
    raw_io = _RawIO(
        authorization_url=_authorization_url(),
        handoff=f"{AUTHORIZATION_CODE}#{STATE}",
        events=events,
        retained_stdout=f"unexpected {AUTHORIZATION_CODE}".encode(),
    )

    with pytest.raises(ClaudeBootstrapRelayFailed) as raised:
        execute_claude_subscription_bootstrap_relay(
            raw_io=raw_io,
            secret_registrar=_Registrar(events),
            post_login_scanner=_Scanner(
                (STATE, CHALLENGE, AUTHORIZATION_CODE),
                events,
            ),
        )

    assert raised.value.kind == "retained_output_secret_exposure"
    assert raw_io.all_buffers_destroyed is True
    assert AUTHORIZATION_CODE not in str(raised.value)


@pytest.mark.parametrize(
    ("login_completion", "expected_kind"),
    (
        (
            ClaudeBootstrapLoginCompletionEvidence(
                provider_process_exited=False,
                exit_status_zero=True,
                credential_materialized=True,
                final_output_bounded=True,
            ),
            "provider_process_exited_false",
        ),
        (
            ClaudeBootstrapLoginCompletionEvidence(
                provider_process_exited=True,
                exit_status_zero=False,
                credential_materialized=True,
                final_output_bounded=True,
            ),
            "exit_status_zero_false",
        ),
        (
            ClaudeBootstrapLoginCompletionEvidence(
                provider_process_exited=True,
                exit_status_zero=True,
                credential_materialized=False,
                final_output_bounded=True,
            ),
            "credential_materialized_false",
        ),
        (
            ClaudeBootstrapLoginCompletionEvidence(
                provider_process_exited=True,
                exit_status_zero=True,
                credential_materialized=True,
                final_output_bounded=False,
            ),
            "final_output_bounded_false",
        ),
        (
            ClaudeBootstrapLoginCompletionEvidence(
                provider_process_exited=False,
                exit_status_zero=False,
                credential_materialized=False,
                final_output_bounded=False,
            ),
            "provider_process_exited_false",
        ),
    ),
)
def test_login_completion_failure_kind_is_specific_deterministic_and_secret_free(
    login_completion: ClaudeBootstrapLoginCompletionEvidence,
    expected_kind: str,
) -> None:
    events: list[str] = []
    raw_io = _RawIO(
        authorization_url=_authorization_url(),
        handoff=f"{AUTHORIZATION_CODE}#{STATE}",
        events=events,
        retained_stdout=(f"{AUTHORIZATION_CODE} {_authorization_url()}".encode()),
        login_completion=login_completion,
    )

    with pytest.raises(ClaudeBootstrapRelayFailed) as raised:
        execute_claude_subscription_bootstrap_relay(
            raw_io=raw_io,
            secret_registrar=_Registrar(events),
            post_login_scanner=_Scanner(
                (STATE, CHALLENGE, AUTHORIZATION_CODE),
                events,
            ),
        )

    assert raised.value.kind == expected_kind
    assert str(raised.value) == expected_kind
    assert raw_io.all_buffers_destroyed is True
    assert all(
        secret not in str(raised.value)
        for secret in (
            STATE,
            CHALLENGE,
            AUTHORIZATION_CODE,
            _authorization_url(),
        )
    )


def _classify(value: str) -> str:
    if value == STATE:
        return "state"
    if value == CHALLENGE:
        return "challenge"
    if value == AUTHORIZATION_CODE:
        return "code"
    return "unknown"
