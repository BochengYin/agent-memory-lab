from __future__ import annotations

import hashlib
from urllib.parse import urlencode

import pytest

from agent_memory_lab.authentication import ClaudeAuthorizationUrlRejected
from agent_memory_lab.authentication.official_oauth import (
    CLAUDE_SUBSCRIPTION_CLIENT_ID,
    CLAUDE_SUBSCRIPTION_REDIRECT_URI,
    CLAUDE_SUBSCRIPTION_SCOPES,
    CODEX_DEVICE_VERIFICATION_URL,
    OAuthBootstrapInteractionUnavailable,
)
from agent_memory_lab.execution.bounded_secret_subprocess import (
    BoundedSecretSubprocessResult,
)
from agent_memory_lab.execution.bounded_subprocess import BoundedSubprocessResult
from agent_memory_lab.implementations.execution import (
    SystemOfficialOAuthUserInteraction,
)
from agent_memory_lab.models.execution import (
    AgentProcessOutputEvidence,
    AgentProcessStreamCaptureEvidence,
)

_VALID_CODEX_USER_CODE = "ABCD-12345"


def _claude_authorization_url() -> str:
    return "https://claude.com/cai/oauth/authorize?" + urlencode(
        (
            ("code", "true"),
            ("client_id", CLAUDE_SUBSCRIPTION_CLIENT_ID),
            ("response_type", "code"),
            ("redirect_uri", CLAUDE_SUBSCRIPTION_REDIRECT_URI),
            ("scope", " ".join(CLAUDE_SUBSCRIPTION_SCOPES)),
            ("code_challenge", "challenge-value-123456789-abcdefghijklmnopqrstu"),
            ("code_challenge_method", "S256"),
            ("state", "state-value-123456789-abcdefghijklmnopqrstuvwxyz"),
        )
    )


def _process_result(
    *,
    returncode: int = 0,
    stdout: str = "",
    stderr: str = "",
    output_limit_bytes: int = 4096,
) -> BoundedSubprocessResult:
    def stream(value: str) -> AgentProcessStreamCaptureEvidence:
        encoded = value.encode()
        return AgentProcessStreamCaptureEvidence(
            observed_bytes=len(encoded),
            captured_bytes=len(encoded),
            observed_sha256=hashlib.sha256(encoded).hexdigest(),
            truncated=False,
        )

    return BoundedSubprocessResult(
        returncode=returncode,
        stdout=stdout,
        stderr=stderr,
        output_evidence=AgentProcessOutputEvidence(
            output_limit_bytes=output_limit_bytes,
            stdout=stream(stdout),
            stderr=stream(stderr),
            output_limit_exceeded=False,
            termination_requested=False,
            process_reaped=True,
            streams_drained=True,
            process_group_quiescent=True,
        ),
    )


def test_opens_only_an_exact_official_url_with_a_bounded_system_browser_command() -> None:
    calls: list[tuple[tuple[str, ...], dict[str, object]]] = []

    def runner(arguments: tuple[str, ...], **options: object) -> BoundedSubprocessResult:
        calls.append((arguments, options))
        return _process_result()

    interaction = SystemOfficialOAuthUserInteraction(
        platform="darwin",
        home="/Users/tester",
        command_runner=runner,
        monotonic_clock=lambda: 100.0,
    )
    authorization_url = _claude_authorization_url()

    assert interaction.open_official_url(authorization_url) is True
    assert calls == [
        (
            ("/usr/bin/open", authorization_url),
            {
                "timeout_seconds": 10.0,
                "absolute_deadline_monotonic": 110.0,
                "termination_timeout_seconds": 2.0,
                "output_limit_bytes": 4096,
                "environment": {
                    "HOME": "/Users/tester",
                    "LANG": "C",
                    "LC_ALL": "C",
                    "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
                },
            },
        )
    ]

    calls.clear()
    assert interaction.open_official_url("https://attacker.example/authorize") is False
    assert calls == []


@pytest.mark.parametrize(
    "authorization_url",
    (
        "https://auth.openai.com/codex/device.evil",
        "https://claude.com/cai/oauth/authorize?redirect_uri=https://attacker.example",
    ),
)
def test_near_match_official_urls_are_rejected_before_process_start(
    authorization_url: str,
) -> None:
    started = False

    def runner(*_arguments: object, **_options: object) -> BoundedSubprocessResult:
        nonlocal started
        started = True
        return _process_result()

    interaction = SystemOfficialOAuthUserInteraction(
        platform="darwin",
        home="/Users/tester",
        command_runner=runner,
    )

    assert interaction.open_official_url(authorization_url) is False
    assert started is False


def test_claude_url_is_revalidated_by_the_authoritative_contract_immediately_before_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agent_memory_lab.implementations.execution import system_oauth_interaction

    calls: list[str] = []

    def reject(value: str) -> None:
        calls.append(value)
        raise ClaudeAuthorizationUrlRejected("fixed rejection")

    monkeypatch.setattr(
        system_oauth_interaction,
        "validate_claude_authorization_url",
        reject,
    )
    opened: list[str] = []
    authorization_url = _claude_authorization_url()
    interaction = SystemOfficialOAuthUserInteraction(
        platform="test-platform",
        home="/Users/tester",
        browser_opener=lambda value: opened.append(value) is None,
    )

    assert interaction.open_official_url(authorization_url) is False
    assert calls == [authorization_url]
    assert opened == []


def test_hidden_claude_handoff_transfers_one_bounded_mutable_buffer() -> None:
    handoff = bytearray(b"authorization-code-123456789#state-value-abcdefghijklmnopqrstuvwxyz\n")
    captures: list[BoundedSecretSubprocessResult] = []
    calls: list[tuple[tuple[str, ...], dict[str, object]]] = []

    def secret_runner(
        arguments: tuple[str, ...],
        **options: object,
    ) -> BoundedSecretSubprocessResult:
        calls.append((arguments, options))
        capture = BoundedSecretSubprocessResult(
            returncode=0,
            stdout=handoff,
            stderr=bytearray(),
            process_reaped=True,
            streams_drained=True,
            process_group_quiescent=True,
        )
        captures.append(capture)
        return capture

    interaction = SystemOfficialOAuthUserInteraction(
        platform="darwin",
        home="/Users/tester",
        secret_command_runner=secret_runner,
        monotonic_clock=lambda: 100.0,
    )

    result = interaction.read_claude_one_time_handoff(
        16 * 1024,
        timeout_seconds=240.0,
    )

    assert type(result) is bytearray
    assert result == b"authorization-code-123456789#state-value-abcdefghijklmnopqrstuvwxyz"
    assert result is handoff
    assert captures[0].stdout == bytearray()
    command, options = calls[0]
    assert command[:4] == ("/usr/bin/osascript", "-l", "JavaScript", "-e")
    assert 'ObjC.import("AppKit")' in command[-1]
    assert "$.NSSecureTextField" in command[-1]
    assert "$.NSMakeRect(0, 0, 820, 24)" in command[-1]
    assert command[-1].count("runModal") == 1
    assert "const response = alert.runModal;" in command[-1]
    assert "alert.runModal()" not in command[-1]
    assert (
        "Number(response) !== Number($.NSAlertFirstButtonReturn)"
        in command[-1]
    )
    assert "Continue" in command[-1]
    assert "Cancel" in command[-1]
    assert "Submit" not in command[-1]
    assert "one-time enrollment" in command[-1]
    assert bytes(result) not in "\x00".join(command).encode()
    assert options == {
        "timeout_seconds": 240.0,
        "absolute_deadline_monotonic": 340.0,
        "termination_timeout_seconds": 2.0,
        "output_limit_bytes": (16 * 1024) + 2,
        "environment": {
            "HOME": "/Users/tester",
            "LANG": "C",
            "LC_ALL": "C",
            "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
        },
    }


def test_injected_claude_handoff_callback_transfers_only_a_valid_mutable_buffer() -> None:
    handoff = bytearray(b"authorization-code-123456789#state-value-abcdefghijklmnopqrstuvwxyz")
    calls: list[tuple[int, float]] = []
    interaction = SystemOfficialOAuthUserInteraction(
        platform="test-platform",
        home="/Users/tester",
        claude_handoff_reader=lambda maximum_bytes, timeout_seconds: (
            calls.append((maximum_bytes, timeout_seconds)),
            handoff,
        )[1],
    )

    result = interaction.read_claude_one_time_handoff(
        4096,
        timeout_seconds=75.0,
    )

    assert result is handoff
    assert calls == [(4096, 75.0)]


def test_injected_claude_handoff_is_cleared_when_its_deadline_expires() -> None:
    clock = [100.0]
    handoff = bytearray(b"authorization-code-123456789#state-value-abcdefghijklmnopqrstuvwxyz")

    def delayed_reader(_maximum_bytes: int, _timeout_seconds: float) -> bytearray:
        clock[0] = 141.0
        return handoff

    interaction = SystemOfficialOAuthUserInteraction(
        platform="test-platform",
        home="/Users/tester",
        claude_handoff_reader=delayed_reader,
        monotonic_clock=lambda: clock[0],
    )

    with pytest.raises(OAuthBootstrapInteractionUnavailable):
        interaction.read_claude_one_time_handoff(
            16 * 1024,
            timeout_seconds=40.0,
        )

    assert handoff == bytearray()


@pytest.mark.parametrize(
    "invalid_value",
    (
        bytearray(),
        bytearray(b"contains\nnewline"),
        bytearray(b"x" * 33),
    ),
)
def test_invalid_injected_claude_handoff_is_cleared_and_failure_is_sanitized(
    invalid_value: bytearray,
) -> None:
    interaction = SystemOfficialOAuthUserInteraction(
        platform="test-platform",
        home="/Users/tester",
        claude_handoff_reader=lambda _maximum_bytes, _timeout_seconds: invalid_value,
    )

    with pytest.raises(OAuthBootstrapInteractionUnavailable) as raised:
        interaction.read_claude_one_time_handoff(32, timeout_seconds=15.0)

    assert invalid_value == bytearray()
    assert str(raised.value) == "official OAuth hidden handoff interaction failed"


def test_injected_claude_handoff_rejects_immutable_output_without_exposing_it() -> None:
    secret = b"immutable-authorization-secret"
    interaction = SystemOfficialOAuthUserInteraction(
        platform="test-platform",
        home="/Users/tester",
        claude_handoff_reader=lambda _maximum_bytes, _timeout_seconds: secret,  # type: ignore[return-value]
    )

    with pytest.raises(OAuthBootstrapInteractionUnavailable) as raised:
        interaction.read_claude_one_time_handoff(64, timeout_seconds=15.0)

    assert secret.decode() not in str(raised.value)


@pytest.mark.parametrize("timeout_seconds", (True, 0.0, -1.0, float("inf"), float("nan")))
def test_invalid_interaction_timeouts_fail_before_any_system_side_effect(
    timeout_seconds: float,
) -> None:
    side_effects: list[tuple[str, ...]] = []
    interaction = SystemOfficialOAuthUserInteraction(
        platform="darwin",
        home="/Users/tester",
        command_runner=lambda arguments, **_options: (
            side_effects.append(tuple(arguments)),
            _process_result(),
        )[1],
        secret_command_runner=lambda arguments, **_options: (
            side_effects.append(tuple(arguments)),
            BoundedSecretSubprocessResult(
                returncode=0,
                stdout=bytearray(b"synthetic-code#synthetic-state"),
                stderr=bytearray(),
                process_reaped=True,
                streams_drained=True,
                process_group_quiescent=True,
            ),
        )[1],
    )

    with pytest.raises(ValueError, match="positive and finite"):
        interaction.read_claude_one_time_handoff(
            4096,
            timeout_seconds=timeout_seconds,
        )
    assert (
        interaction.present_codex_device_code(
            verification_url=CODEX_DEVICE_VERIFICATION_URL,
            user_code=_VALID_CODEX_USER_CODE,
            timeout_seconds=timeout_seconds,
        )
        is False
    )
    assert side_effects == []


def test_codex_device_prompt_opens_only_the_exact_url_then_uses_one_bounded_dialog() -> None:
    nonsecret_calls: list[tuple[tuple[str, ...], dict[str, object]]] = []
    secret_calls: list[tuple[tuple[str, ...], dict[str, object]]] = []
    observed_secret_inputs: list[bytes] = []
    captures: list[BoundedSecretSubprocessResult] = []

    def runner(arguments: tuple[str, ...], **options: object) -> BoundedSubprocessResult:
        nonsecret_calls.append((arguments, options))
        return _process_result()

    def secret_runner(
        arguments: tuple[str, ...],
        **options: object,
    ) -> BoundedSecretSubprocessResult:
        secret_stdin = options["secret_stdin"]
        assert type(secret_stdin) is bytearray
        observed_secret_inputs.append(bytes(secret_stdin))
        secret_calls.append((arguments, options))
        capture = BoundedSecretSubprocessResult(
            returncode=0,
            stdout=bytearray(),
            stderr=bytearray(),
            process_reaped=True,
            streams_drained=True,
            process_group_quiescent=True,
        )
        captures.append(capture)
        return capture

    interaction = SystemOfficialOAuthUserInteraction(
        platform="darwin",
        home="/Users/tester",
        command_runner=runner,
        secret_command_runner=secret_runner,
        monotonic_clock=lambda: 100.0,
    )

    assert (
        interaction.present_codex_device_code(
            verification_url=CODEX_DEVICE_VERIFICATION_URL,
            user_code=_VALID_CODEX_USER_CODE,
            timeout_seconds=120.0,
        )
        is True
    )
    assert nonsecret_calls[0][0] == (
        "/usr/bin/open",
        CODEX_DEVICE_VERIFICATION_URL,
    )
    assert len(nonsecret_calls) == 1
    command, options = secret_calls[0]
    assert command[:4] == ("/usr/bin/osascript", "-l", "JavaScript", "-e")
    assert len(command) == 5
    assert "displayDialog" in command[4]
    assert "fileHandleWithStandardInput" in command[4]
    assert "one-time enrollment" in command[4]
    assert "Future runs reuse" in command[4]
    assert _VALID_CODEX_USER_CODE not in "\x00".join(command)
    assert all(_VALID_CODEX_USER_CODE not in value for value in options["environment"].values())
    assert observed_secret_inputs == [_VALID_CODEX_USER_CODE.encode("ascii")]
    assert options == {
        "timeout_seconds": 120.0,
        "absolute_deadline_monotonic": 220.0,
        "termination_timeout_seconds": 2.0,
        "output_limit_bytes": 4096,
        "environment": {
            "HOME": "/Users/tester",
            "LANG": "C",
            "LC_ALL": "C",
            "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
        },
        "secret_stdin": bytearray(),
        "input_limit_bytes": 10,
    }
    assert captures[0].stdout == captures[0].stderr == bytearray()


def test_codex_device_prompt_clears_secret_stdin_when_dialog_execution_fails() -> None:
    retained_inputs: list[bytearray] = []
    secret_commands: list[tuple[str, ...]] = []
    secret_environments: list[dict[str, str]] = []

    def secret_runner(
        arguments: tuple[str, ...],
        **options: object,
    ) -> BoundedSecretSubprocessResult:
        retained_inputs.append(options["secret_stdin"])
        secret_commands.append(arguments)
        secret_environments.append(options["environment"])
        raise RuntimeError("synthetic dialog failure")

    interaction = SystemOfficialOAuthUserInteraction(
        platform="darwin",
        home="/Users/tester",
        command_runner=lambda _arguments, **_options: _process_result(),
        secret_command_runner=secret_runner,
        monotonic_clock=lambda: 100.0,
    )

    assert (
        interaction.present_codex_device_code(
            verification_url=CODEX_DEVICE_VERIFICATION_URL,
            user_code=_VALID_CODEX_USER_CODE,
            timeout_seconds=120.0,
        )
        is False
    )
    assert retained_inputs == [bytearray()]
    assert all(_VALID_CODEX_USER_CODE not in "\x00".join(command) for command in secret_commands)
    assert all(
        _VALID_CODEX_USER_CODE not in value
        for environment in secret_environments
        for value in environment.values()
    )


def test_codex_device_prompt_clears_secret_capture_on_nonzero_exit() -> None:
    retained_inputs: list[bytearray] = []
    captures: list[BoundedSecretSubprocessResult] = []

    def secret_runner(
        _arguments: tuple[str, ...],
        **options: object,
    ) -> BoundedSecretSubprocessResult:
        retained_inputs.append(options["secret_stdin"])
        capture = BoundedSecretSubprocessResult(
            returncode=1,
            stdout=bytearray(b"synthetic-dialog-output"),
            stderr=bytearray(b"synthetic-dialog-error"),
            process_reaped=True,
            streams_drained=True,
            process_group_quiescent=True,
        )
        captures.append(capture)
        return capture

    interaction = SystemOfficialOAuthUserInteraction(
        platform="darwin",
        home="/Users/tester",
        command_runner=lambda _arguments, **_options: _process_result(),
        secret_command_runner=secret_runner,
        monotonic_clock=lambda: 100.0,
    )

    assert (
        interaction.present_codex_device_code(
            verification_url=CODEX_DEVICE_VERIFICATION_URL,
            user_code=_VALID_CODEX_USER_CODE,
            timeout_seconds=120.0,
        )
        is False
    )
    assert retained_inputs == [bytearray()]
    assert captures[0].stdout == captures[0].stderr == bytearray()


def test_codex_browser_and_dialog_consume_one_shared_interaction_budget() -> None:
    browser_calls: list[tuple[tuple[str, ...], dict[str, object]]] = []
    dialog_calls: list[tuple[tuple[str, ...], dict[str, object]]] = []
    clock_values = iter((100.0, 103.0, 107.0, 109.0))

    def runner(arguments: tuple[str, ...], **options: object) -> BoundedSubprocessResult:
        browser_calls.append((arguments, options))
        return _process_result()

    def secret_runner(
        arguments: tuple[str, ...],
        **options: object,
    ) -> BoundedSecretSubprocessResult:
        dialog_calls.append((arguments, options))
        return BoundedSecretSubprocessResult(
            returncode=0,
            stdout=bytearray(),
            stderr=bytearray(),
            process_reaped=True,
            streams_drained=True,
            process_group_quiescent=True,
        )

    interaction = SystemOfficialOAuthUserInteraction(
        platform="darwin",
        home="/Users/tester",
        command_runner=runner,
        secret_command_runner=secret_runner,
        monotonic_clock=lambda: next(clock_values),
    )

    assert interaction.present_codex_device_code(
        verification_url=CODEX_DEVICE_VERIFICATION_URL,
        user_code=_VALID_CODEX_USER_CODE,
        timeout_seconds=40.0,
    )
    assert browser_calls[0][1]["timeout_seconds"] == 10.0
    assert browser_calls[0][1]["absolute_deadline_monotonic"] == pytest.approx(140.0)
    assert dialog_calls[0][1]["timeout_seconds"] == 33.0
    assert dialog_calls[0][1]["absolute_deadline_monotonic"] == pytest.approx(140.0)
    assert dialog_calls[0][1]["secret_stdin"] == bytearray()


def test_codex_dialog_success_is_rejected_after_the_shared_interaction_deadline() -> None:
    clock = [100.0]

    def secret_runner(
        _arguments: tuple[str, ...],
        **_options: object,
    ) -> BoundedSecretSubprocessResult:
        clock[0] = 141.0
        return BoundedSecretSubprocessResult(
            returncode=0,
            stdout=bytearray(),
            stderr=bytearray(),
            process_reaped=True,
            streams_drained=True,
            process_group_quiescent=True,
        )

    interaction = SystemOfficialOAuthUserInteraction(
        platform="darwin",
        home="/Users/tester",
        command_runner=lambda _arguments, **_options: _process_result(),
        secret_command_runner=secret_runner,
        monotonic_clock=lambda: clock[0],
    )

    assert (
        interaction.present_codex_device_code(
            verification_url=CODEX_DEVICE_VERIFICATION_URL,
            user_code=_VALID_CODEX_USER_CODE,
            timeout_seconds=40.0,
        )
        is False
    )


@pytest.mark.parametrize(
    ("verification_url", "user_code"),
    (
        ("https://auth.openai.com/codex/device.evil", _VALID_CODEX_USER_CODE),
        (CODEX_DEVICE_VERIFICATION_URL, "abcd-12345"),
        (CODEX_DEVICE_VERIFICATION_URL, "ABCD-1234"),
    ),
)
def test_invalid_codex_device_prompt_has_no_browser_or_presenter_side_effect(
    verification_url: str,
    user_code: str,
) -> None:
    side_effects: list[tuple[str, ...]] = []
    interaction = SystemOfficialOAuthUserInteraction(
        platform="test-platform",
        home="/Users/tester",
        browser_opener=lambda value: side_effects.append(("browser", value)) is None,
        codex_device_presenter=lambda url, code, timeout_seconds: (
            side_effects.append(("presenter", url, code, str(timeout_seconds))) is None
        ),
    )

    assert (
        interaction.present_codex_device_code(
            verification_url=verification_url,
            user_code=user_code,
            timeout_seconds=120.0,
        )
        is False
    )
    assert side_effects == []


def test_injected_codex_callbacks_receive_only_the_validated_url_and_code() -> None:
    side_effects: list[tuple[str, ...]] = []
    interaction = SystemOfficialOAuthUserInteraction(
        platform="test-platform",
        home="/Users/tester",
        browser_opener=lambda value: side_effects.append(("browser", value)) is None,
        codex_device_presenter=lambda url, code, timeout_seconds: (
            side_effects.append(("presenter", url, code, str(timeout_seconds))) is None
        ),
        monotonic_clock=lambda: 100.0,
    )

    assert (
        interaction.present_codex_device_code(
            verification_url=CODEX_DEVICE_VERIFICATION_URL,
            user_code=_VALID_CODEX_USER_CODE,
            timeout_seconds=120.0,
        )
        is True
    )
    assert side_effects == [
        ("browser", CODEX_DEVICE_VERIFICATION_URL),
        ("presenter", CODEX_DEVICE_VERIFICATION_URL, _VALID_CODEX_USER_CODE, "120.0"),
    ]


def test_codex_prompt_fails_before_opening_when_no_presenter_is_available() -> None:
    opened: list[str] = []
    interaction = SystemOfficialOAuthUserInteraction(
        platform="linux",
        home="/Users/tester",
        browser_opener=lambda value: opened.append(value) is None,
    )

    assert (
        interaction.present_codex_device_code(
            verification_url=CODEX_DEVICE_VERIFICATION_URL,
            user_code=_VALID_CODEX_USER_CODE,
            timeout_seconds=120.0,
        )
        is False
    )
    assert opened == []
