from __future__ import annotations

import json
from inspect import signature
from io import BytesIO
from pathlib import Path

import pytest

from tools.feasibility_checks.container_execution_codex_oauth_headless import (
    check as codex_oauth_check,
)
from tools.feasibility_checks.container_execution_codex_oauth_headless.check import (
    CodexOAuthCheckFailed,
    FIRST_RESPONSE,
    DISABLED_REFRESH_PLACEHOLDER,
    PINNED_IMAGE_CONTENT_ID,
    _attempt_container_cleanup,
    _container_run_arguments,
    _disable_sensitive_tools,
    _parse_image_contract,
    _parse_isolated_auth_state,
    _remove_container,
    _require_exact_codex_response,
    _stream_minimal_managed_auth,
    main,
    run_check,
)
from tools.feasibility_checks._support.credential_sandbox import open_credential_material


def codex_output(response: str) -> str:
    events = [
        {"type": "thread.started", "thread_id": "thread-1"},
        {"type": "turn.started"},
        {
            "type": "item.completed",
            "item": {"id": "message-1", "type": "agent_message", "text": response},
        },
        {
            "type": "turn.completed",
            "usage": {"input_tokens": 1, "cached_input_tokens": 0, "output_tokens": 1},
        },
    ]
    return "".join(json.dumps(event) + "\n" for event in events)


def test_exact_provider_response_parser_rejects_extra_or_changed_text() -> None:
    valid = codex_output(FIRST_RESPONSE)

    assert _require_exact_codex_response(valid, FIRST_RESPONSE) == valid
    with pytest.raises(ValueError, match="schema is invalid"):
        _require_exact_codex_response(codex_output(f"{FIRST_RESPONSE}!"), FIRST_RESPONSE)

    valid_lines = codex_output(FIRST_RESPONSE).splitlines()
    for lifecycle_event in ("item.started", "item.updated", "item.completed"):
        tool_event = json.dumps(
            {
                "type": lifecycle_event,
                "item": {"id": "tool-1", "type": "command_execution"},
            }
        )
        output_with_tool = (
            "\n".join((*valid_lines[:-1], tool_event, valid_lines[-1])) + "\n"
        )
        with pytest.raises(ValueError, match="schema is invalid"):
            _require_exact_codex_response(output_with_tool, FIRST_RESPONSE)


def test_container_has_only_disposable_tmpfs_state_and_no_credential_mount() -> None:
    arguments = _container_run_arguments("docker", "container-name", "pinned-image")

    assert arguments[:3] == ("docker", "run", "--detach")
    assert "--rm" in arguments
    assert "--pull" in arguments
    assert arguments.count("--tmpfs") == 3
    assert "--read-only" in arguments
    assert "--cap-drop" in arguments
    assert "--log-driver" in arguments
    assert "--network" in arguments
    assert arguments[arguments.index("--network") + 1] == "bridge"
    assert all("credential" not in argument.lower() for argument in arguments)
    assert "--mount" not in arguments
    assert "--volume" not in arguments
    assert "-v" not in arguments
    assert arguments[-2:] == ("sleep", "900")


def test_live_check_pins_image_content_platform_user_and_disables_shell_tools() -> None:
    image_contract = (
        f'{PINNED_IMAGE_CONTENT_ID} linux/arm64 "10001:10001"\n'
    )

    assert _parse_image_contract(image_contract)
    with pytest.raises(ValueError, match="image contract"):
        _parse_image_contract(
            'sha256:' + "0" * 64 + ' linux/arm64 "10001:10001"\n'
        )
    assert _disable_sensitive_tools(("codex", "exec", "--json", "prompt")) == (
        "codex",
        "--disable",
        "shell_tool",
        "--disable",
        "unified_exec",
        "--disable",
        "js_repl",
        "--disable",
        "js_repl_tools_only",
        "exec",
        "--json",
        "prompt",
    )


def test_live_check_does_not_accept_a_caller_selected_docker_executable() -> None:
    assert "docker_executable" not in signature(run_check).parameters

    with pytest.raises(SystemExit):
        main(
            [
                "--credential-source",
                "/synthetic/not-opened.json",
                "--docker-executable",
                "/tmp/untrusted-docker",
            ]
        )


def test_pinned_docker_client_is_verified_before_the_credential_source_is_opened(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    credential_opened = False

    def reject_docker_client() -> None:
        raise CodexOAuthCheckFailed("docker_client_contract_invalid")

    def record_credential_open(*args, **kwargs):
        nonlocal credential_opened
        del args, kwargs
        credential_opened = True
        raise AssertionError("credential source must not be opened")

    monkeypatch.setattr(
        codex_oauth_check,
        "_verify_pinned_docker_client",
        reject_docker_client,
    )
    monkeypatch.setattr(
        codex_oauth_check,
        "open_credential_material",
        record_credential_open,
    )

    with pytest.raises(
        CodexOAuthCheckFailed,
        match="docker_client_contract_invalid",
    ):
        run_check(credential_source=tmp_path / "not-opened.json")

    assert not credential_opened


def test_isolated_auth_state_parser_accepts_only_boolean_fixed_schema() -> None:
    state = _parse_isolated_auth_state(
        json.dumps(
            {
                "private_regular_file": True,
                "has_access_material": True,
                "has_refresh_token": False,
            }
        )
    )

    assert state.private_regular_file
    assert state.has_access_material
    assert not state.has_refresh_token
    with pytest.raises(ValueError, match="schema is invalid"):
        _parse_isolated_auth_state(
            json.dumps(
                {
                    "private_regular_file": True,
                    "has_access_material": "secret-value",
                    "has_refresh_token": False,
                }
            )
        )


def test_minimal_managed_auth_excludes_the_real_refresh_token(tmp_path: Path) -> None:
    source = tmp_path / "auth.json"
    source.write_text(
        json.dumps(
            {
                "OPENAI_API_KEY": None,
                "tokens": {
                    "access_token": "synthetic-access-token-1234567890",
                    "id_token": "synthetic-identity-token-1234567890",
                    "account_id": "synthetic-account-id-1234567890",
                    "refresh_token": "real-refresh-must-not-be-staged-1234567890",
                },
                "last_refresh": "2026-07-13T00:00:00Z",
            }
        ),
        encoding="utf-8",
    )
    source.chmod(0o600)
    destination = BytesIO()

    with open_credential_material(source) as material:
        _stream_minimal_managed_auth(material, destination)

    staged = json.loads(destination.getvalue())
    assert staged["tokens"] == {
        "access_token": "synthetic-access-token-1234567890",
        "id_token": "synthetic-identity-token-1234567890",
        "account_id": "synthetic-account-id-1234567890",
        "refresh_token": DISABLED_REFRESH_PLACEHOLDER,
    }
    assert "real-refresh-must-not-be-staged" not in destination.getvalue().decode()


def test_cleanup_does_not_treat_an_unreachable_docker_daemon_as_absence(
    tmp_path: Path,
) -> None:
    source = tmp_path / "auth.json"
    source.write_text(
        json.dumps({"token": "synthetic-cleanup-token-1234567890"}),
        encoding="utf-8",
    )
    source.chmod(0o600)

    with open_credential_material(source) as material:
        removed = _remove_container(
            "/usr/bin/false",
            "synthetic-container",
            1.0,
            material,
        )

    assert not removed


def test_cleanup_normalizes_local_process_errors_without_leaking_them(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail_cleanup(*args, **kwargs) -> bool:
        del args, kwargs
        raise FileNotFoundError("synthetic local path must not escape")

    monkeypatch.setattr(codex_oauth_check, "_remove_container", fail_cleanup)

    assert not _attempt_container_cleanup(
        "docker",
        "synthetic-container",
        1.0,
        object(),
    )
