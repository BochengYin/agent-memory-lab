from __future__ import annotations

import base64
import json
import os
import stat
import subprocess
from pathlib import Path

import pytest

from tools.feasibility_checks._support.isolated_docker_client import IsolatedDockerClient
from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh.credential_store import (  # noqa: E501
    FORCED_EXPIRY_ACCESS_SENTINEL,
    PRODUCTION_CLAUDE_CREDENTIAL_STORE,
    ClaudeContainerBootstrapSecretRegistrar,
    ClaudeContainerCredentialOutputScanner,
    ClaudeCredentialStoreAction,
    ClaudeCredentialStorePhase,
    build_claude_credential_store_exec_arguments,
    build_synthetic_claude_credential_store_program,
)


def test_container_scanner_exec_keeps_stdin_open_but_other_store_commands_do_not() -> None:
    scan = build_claude_credential_store_exec_arguments(
        container_name="claude-agent-one",
        command=PRODUCTION_CLAUDE_CREDENTIAL_STORE.command(ClaudeCredentialStoreAction.SCAN_OUTPUT),
    )
    state = build_claude_credential_store_exec_arguments(
        container_name="claude-agent-one",
        command=PRODUCTION_CLAUDE_CREDENTIAL_STORE.command(
            ClaudeCredentialStoreAction.CREDENTIAL_STATE
        ),
    )
    root_scan_command = PRODUCTION_CLAUDE_CREDENTIAL_STORE.command(
        ClaudeCredentialStoreAction.SCAN_NONCREDENTIAL_WRITABLE_ROOTS
    )
    forced_expiry_command = PRODUCTION_CLAUDE_CREDENTIAL_STORE.command(
        ClaudeCredentialStoreAction.FORCE_EXPIRE
    )
    root_scan = build_claude_credential_store_exec_arguments(
        container_name="claude-agent-one",
        command=root_scan_command,
    )

    assert scan[:5] == (
        "exec",
        "--interactive",
        "--user",
        "0",
        "claude-agent-one",
    )
    assert "--interactive" not in state
    assert root_scan[:4] == ("exec", "--user", "0", "claude-agent-one")
    assert "--interactive" not in root_scan
    assert root_scan_command.run_as_uid == 0
    assert forced_expiry_command.run_as_uid == 10001


def test_bootstrap_secret_registration_uses_fixed_interactive_container_command(
    tmp_path: Path,
) -> None:
    calls: list[tuple[tuple[str, ...], bytes]] = []

    def registrar_runner(command, *, input, **_):
        calls.append((tuple(command), input))
        return subprocess.CompletedProcess(
            command,
            0,
            b'{"registered":true,"registered_value_count":2}',
            b"",
        )

    docker = IsolatedDockerClient(tmp_path / "docker-client", runner=lambda *a, **k: None)
    registrar = ClaudeContainerBootstrapSecretRegistrar(
        docker=docker,
        container_name="claude-agent-one",
        runner=registrar_runner,
    )

    assert registrar.register(("state-value-123456789", "challenge-value-123456789")) == 2
    assert "state-value" not in repr(registrar)
    assert calls[0][1] == (b'{"values":["state-value-123456789","challenge-value-123456789"]}')
    assert "--interactive" in calls[0][0]


def test_registered_bootstrap_values_join_credential_tokens_in_secret_scanner(
    tmp_path: Path,
) -> None:
    program, credential_path = _initialized_store(tmp_path)
    first = "state-value-123456789"
    second = "challenge-value-123456789"
    handoff = "authorization-code-123456789"

    registered = _run_bytes(
        program.command(ClaudeCredentialStoreAction.REGISTER_BOOTSTRAP_SECRETS),
        json.dumps({"values": [first, second]}).encode("utf-8"),
    )
    registered_again = _run_bytes(
        program.command(ClaudeCredentialStoreAction.REGISTER_BOOTSTRAP_SECRETS),
        json.dumps({"values": [first, handoff]}).encode("utf-8"),
    )
    assert json.loads(registered.stdout) == {
        "registered": True,
        "registered_value_count": 2,
    }
    assert json.loads(registered_again.stdout) == {
        "registered": True,
        "registered_value_count": 3,
    }
    assert first.encode() not in registered.stdout
    assert handoff.encode() not in registered_again.stdout

    _write_credential(
        credential_path,
        _credential_document(
            access_token="synthetic-access-token-sensitive",
            refresh_token="synthetic-refresh-token-sensitive",
            expires_at=4_102_444_800_000,
        ),
    )
    exposed = _run_bytes(
        program.command(ClaudeCredentialStoreAction.SCAN_OUTPUT),
        b"prefix " + handoff.encode("utf-8") + b" suffix",
    )
    encoded = _run_bytes(
        program.command(ClaudeCredentialStoreAction.SCAN_OUTPUT),
        base64.b64encode(second.encode("utf-8")),
    )
    clean = _run_bytes(
        program.command(ClaudeCredentialStoreAction.SCAN_OUTPUT),
        b"fixed public evidence",
    )

    assert json.loads(exposed.stdout) == {"secret_exposure_detected": True}
    assert json.loads(encoded.stdout) == {"secret_exposure_detected": True}
    assert json.loads(clean.stdout) == {"secret_exposure_detected": False}


def test_container_output_scanner_must_initialize_the_real_scan_path_before_use(
    tmp_path: Path,
) -> None:
    calls: list[tuple[tuple[str, ...], bytes]] = []

    def scanner_runner(command, *, input, **_):
        calls.append((tuple(command), input))
        return subprocess.CompletedProcess(
            command,
            0,
            b'{"secret_exposure_detected":false}',
            b"",
        )

    docker = IsolatedDockerClient(tmp_path / "docker-client", runner=lambda *a, **k: None)
    scanner = ClaudeContainerCredentialOutputScanner(
        docker=docker,
        container_name="claude-agent-one",
        runner=scanner_runner,
    )

    with pytest.raises(RuntimeError, match="not initialized"):
        scanner(b"public stdout", b"")

    assert scanner.initialize() is True
    assert scanner.initialized is True
    assert scanner(b"public stdout", b"public stderr") is False
    assert scanner.scan_count == 1
    assert scanner.secret_exposure_detected is False
    assert calls[0][1] == b""
    assert calls[1][1] == b"public stdout\x00public stderr"
    assert "--interactive" in calls[0][0]


def test_initialize_creates_only_private_provider_and_observer_directories(
    tmp_path: Path,
) -> None:
    for relative in ("credential-store", "home/agent", "workspace", "tmp"):
        (tmp_path / relative).mkdir(parents=True, mode=0o700)
    (tmp_path / "credential-store").chmod(0o711)
    program = build_synthetic_claude_credential_store_program(
        container_root=tmp_path,
        agent_uid=os.getuid(),
        root_uid=os.getuid(),
    )

    completed = _run(program.command(ClaudeCredentialStoreAction.INITIALIZE))

    assert json.loads(completed.stdout) == {"initialized": True}
    claude_store = tmp_path / "credential-store" / ".claude"
    observer_store = tmp_path / "credential-store" / ".aml-claude-observer"
    assert stat.S_IMODE(claude_store.stat().st_mode) == 0o700
    assert stat.S_IMODE(observer_store.stat().st_mode) == 0o700
    assert list(claude_store.iterdir()) == []
    assert list(observer_store.iterdir()) == []


def test_project_oauth_observer_initialization_accepts_materializer_owned_store(
    tmp_path: Path,
) -> None:
    for relative in ("credential-store", "home/agent", "workspace", "tmp"):
        (tmp_path / relative).mkdir(parents=True, mode=0o700)
    credential_root = tmp_path / "credential-store"
    credential_root.chmod(0o711)
    claude_store = credential_root / ".claude"
    claude_store.mkdir(mode=0o700)
    credential_path = claude_store / ".credentials.json"
    credential = _credential_document(
        access_token="synthetic-access-token-materialized",
        refresh_token="synthetic-refresh-token-materialized",
        expires_at=4_102_444_800_000,
    )
    _write_credential(credential_path, credential)
    before = credential_path.read_bytes()
    program = build_synthetic_claude_credential_store_program(
        container_root=tmp_path,
        agent_uid=os.getuid(),
        root_uid=os.getuid(),
    )

    completed = _run(program.command(ClaudeCredentialStoreAction.INITIALIZE_PROJECT_OAUTH_OBSERVER))

    assert json.loads(completed.stdout) == {"initialized": True}
    observer_store = credential_root / ".aml-claude-observer"
    assert stat.S_IMODE(claude_store.stat().st_mode) == 0o700
    assert stat.S_IMODE(observer_store.stat().st_mode) == 0o700
    assert list(observer_store.iterdir()) == []
    assert credential_path.read_bytes() == before


def test_materialization_diagnostic_accepts_an_absent_secure_root_without_observer_state(
    tmp_path: Path,
) -> None:
    for relative in ("credential-store", "home/agent", "workspace", "tmp"):
        (tmp_path / relative).mkdir(parents=True, mode=0o700)
    (tmp_path / "credential-store").chmod(0o711)
    program = build_synthetic_claude_credential_store_program(
        container_root=tmp_path,
        agent_uid=os.getuid(),
        root_uid=os.getuid(),
    )

    completed = _run(program.command(ClaudeCredentialStoreAction.MATERIALIZATION_DIAGNOSTIC))

    assert json.loads(completed.stdout) == {
        "credential_state_probe_completed": True,
        "credential_file_exists": False,
        "credential_root_closed": False,
        "credential_metadata_valid": False,
        "credential_required_fields_present": False,
        "credential_scope_nonempty": False,
        "credential_scope_contains_user_inference": False,
    }


@pytest.mark.parametrize(
    ("mutation", "expected"),
    (
        (
            "valid",
            {
                "credential_root_closed": True,
                "credential_metadata_valid": True,
                "credential_required_fields_present": True,
                "credential_scope_nonempty": True,
                "credential_scope_contains_user_inference": True,
            },
        ),
        (
            "no_inference",
            {
                "credential_root_closed": True,
                "credential_metadata_valid": True,
                "credential_required_fields_present": True,
                "credential_scope_nonempty": True,
                "credential_scope_contains_user_inference": False,
            },
        ),
        (
            "empty_scopes",
            {
                "credential_root_closed": True,
                "credential_metadata_valid": True,
                "credential_required_fields_present": True,
                "credential_scope_nonempty": False,
                "credential_scope_contains_user_inference": False,
            },
        ),
        (
            "missing_refresh",
            {
                "credential_root_closed": True,
                "credential_metadata_valid": True,
                "credential_required_fields_present": False,
                "credential_scope_nonempty": True,
                "credential_scope_contains_user_inference": False,
            },
        ),
        (
            "malformed_json",
            {
                "credential_root_closed": True,
                "credential_metadata_valid": True,
                "credential_required_fields_present": False,
                "credential_scope_nonempty": False,
                "credential_scope_contains_user_inference": False,
            },
        ),
        (
            "bad_metadata",
            {
                "credential_root_closed": True,
                "credential_metadata_valid": False,
                "credential_required_fields_present": False,
                "credential_scope_nonempty": False,
                "credential_scope_contains_user_inference": False,
            },
        ),
        (
            "extra_sidecar",
            {
                "credential_root_closed": False,
                "credential_metadata_valid": True,
                "credential_required_fields_present": True,
                "credential_scope_nonempty": True,
                "credential_scope_contains_user_inference": True,
            },
        ),
    ),
)
def test_materialization_diagnostic_emits_only_fixed_credential_booleans(
    tmp_path: Path,
    mutation: str,
    expected: dict[str, bool],
) -> None:
    program, credential_path = _initialized_store(tmp_path)
    document = _credential_document(
        access_token="synthetic-access-token-d64-sensitive",
        refresh_token="synthetic-refresh-token-d64-sensitive",
        expires_at=4_102_444_800_000,
    )
    oauth = document["claudeAiOauth"]
    assert isinstance(oauth, dict)
    if mutation == "no_inference":
        oauth["scopes"] = ["user:profile"]
    elif mutation == "empty_scopes":
        oauth["scopes"] = []
    elif mutation == "missing_refresh":
        oauth.pop("refreshToken")
    if mutation == "malformed_json":
        credential_path.write_text('{"claudeAiOauth":', encoding="utf-8")
        credential_path.chmod(0o600)
    else:
        _write_credential(credential_path, document)
    if mutation == "bad_metadata":
        credential_path.chmod(0o640)
    elif mutation == "extra_sidecar":
        (credential_path.parent / "unexpected-sidecar").write_text(
            "public",
            encoding="utf-8",
        )

    completed = _run(program.command(ClaudeCredentialStoreAction.MATERIALIZATION_DIAGNOSTIC))
    payload = json.loads(completed.stdout)

    assert payload == {
        "credential_state_probe_completed": True,
        "credential_file_exists": True,
        **expected,
    }
    assert "synthetic-access-token" not in completed.stdout
    assert "synthetic-refresh-token" not in completed.stdout


def test_forced_expiry_and_refresh_comparison_never_return_credential_bytes(
    tmp_path: Path,
) -> None:
    program, credential_path = _initialized_store(tmp_path)
    original = _credential_document(
        access_token="synthetic-access-token-before",
        refresh_token="synthetic-refresh-token-before",
        expires_at=4_102_444_800_000,
    )
    _write_credential(credential_path, original)

    state = _run(program.command(ClaudeCredentialStoreAction.CREDENTIAL_STATE))
    assert json.loads(state.stdout) == {
        "access_present": True,
        "client_id_present": True,
        "expiry_present": True,
        "refresh_present": True,
        "scopes_present": True,
        "subscription_type_present": True,
    }
    _run(
        program.command(
            ClaudeCredentialStoreAction.CAPTURE,
            phase=ClaudeCredentialStorePhase.BASELINE,
        )
    )

    forced = _run(program.command(ClaudeCredentialStoreAction.FORCE_EXPIRE))
    assert json.loads(forced.stdout) == {
        "forced_expiry_applied": True,
        "noncredential_writable_roots_unchanged_during_forced_expiry": True,
    }
    expired = json.loads(credential_path.read_text(encoding="utf-8"))
    assert expired["claudeAiOauth"]["accessToken"] == FORCED_EXPIRY_ACCESS_SENTINEL
    assert expired["claudeAiOauth"]["expiresAt"] == 1
    assert expired["claudeAiOauth"]["refreshToken"] == (original["claudeAiOauth"]["refreshToken"])
    assert expired["claudeAiOauth"]["unknownProviderField"] == {"preserved": True}
    assert expired["topLevelUnknown"] == ["preserved"]
    _run(
        program.command(
            ClaudeCredentialStoreAction.CAPTURE,
            phase=ClaudeCredentialStorePhase.EXPIRED,
        )
    )

    refreshed = _credential_document(
        access_token="synthetic-access-token-after",
        refresh_token="synthetic-refresh-token-after",
        expires_at=4_102_444_900_000,
    )
    _write_credential(credential_path, refreshed)
    _run(
        program.command(
            ClaudeCredentialStoreAction.CAPTURE,
            phase=ClaudeCredentialStorePhase.REFRESHED,
        )
    )
    comparison = _run(program.command(ClaudeCredentialStoreAction.COMPARE))

    assert json.loads(comparison.stdout) == {
        "credential_changed_by_forced_expiry": True,
        "credential_changed_by_provider_refresh": True,
        "refreshed_access_rotated": True,
        "refreshed_expiry_rotated": True,
        "refresh_token_rotated": True,
    }
    assert "synthetic-access-token" not in comparison.stdout
    assert "synthetic-refresh-token" not in comparison.stdout


def test_optional_metadata_absence_and_unknown_fields_survive_expiry_and_compare(
    tmp_path: Path,
) -> None:
    program, credential_path = _initialized_store(tmp_path)
    original = _credential_document(
        access_token="synthetic-access-token-before",
        refresh_token="synthetic-refresh-token-before",
        expires_at=4_102_444_800_000,
    )
    oauth = original["claudeAiOauth"]
    assert isinstance(oauth, dict)
    oauth.pop("subscriptionType")
    oauth.pop("clientId")
    oauth["nestedUnknown"] = {
        "preserve": [1, {"provider": "opaque"}],
    }
    original["additionalTopLevelUnknown"] = {
        "preserve": True,
    }
    _write_credential(credential_path, original)
    original_bytes = credential_path.read_bytes()

    state = _run(program.command(ClaudeCredentialStoreAction.CREDENTIAL_STATE))
    assert json.loads(state.stdout) == {
        "access_present": True,
        "client_id_present": False,
        "expiry_present": True,
        "refresh_present": True,
        "scopes_present": True,
        "subscription_type_present": False,
    }
    _run(
        program.command(
            ClaudeCredentialStoreAction.CAPTURE,
            phase=ClaudeCredentialStorePhase.BASELINE,
        )
    )
    observer_store = tmp_path / "credential-store" / ".aml-claude-observer"
    assert (observer_store / "baseline.credentials.json").read_bytes() == original_bytes
    assert tuple(path.name for path in observer_store.iterdir()) == ("baseline.credentials.json",)

    forced = _run(program.command(ClaudeCredentialStoreAction.FORCE_EXPIRE))
    assert json.loads(forced.stdout) == {
        "forced_expiry_applied": True,
        "noncredential_writable_roots_unchanged_during_forced_expiry": True,
    }
    expired = json.loads(credential_path.read_text(encoding="utf-8"))
    expected_expired = json.loads(json.dumps(original))
    expected_oauth = expected_expired["claudeAiOauth"]
    assert isinstance(expected_oauth, dict)
    expected_oauth["accessToken"] = FORCED_EXPIRY_ACCESS_SENTINEL
    expected_oauth["expiresAt"] = 1
    assert expired == expected_expired
    assert "subscriptionType" not in expired["claudeAiOauth"]
    assert "clientId" not in expired["claudeAiOauth"]
    _run(
        program.command(
            ClaudeCredentialStoreAction.CAPTURE,
            phase=ClaudeCredentialStorePhase.EXPIRED,
        )
    )

    refreshed = _credential_document(
        access_token="synthetic-access-token-after",
        refresh_token="synthetic-refresh-token-after",
        expires_at=4_102_444_900_000,
    )
    refreshed_oauth = refreshed["claudeAiOauth"]
    assert isinstance(refreshed_oauth, dict)
    refreshed_oauth.pop("subscriptionType")
    refreshed_oauth.pop("clientId")
    refreshed_oauth["nestedUnknown"] = oauth["nestedUnknown"]
    refreshed["additionalTopLevelUnknown"] = original["additionalTopLevelUnknown"]
    _write_credential(credential_path, refreshed)
    _run(
        program.command(
            ClaudeCredentialStoreAction.CAPTURE,
            phase=ClaudeCredentialStorePhase.REFRESHED,
        )
    )
    retained_paths = tuple(
        observer_store / f"{phase}.credentials.json"
        for phase in ("baseline", "expired", "refreshed")
    )
    retained_before_compare = {path: path.read_bytes() for path in retained_paths}
    current_before_compare = credential_path.read_bytes()

    comparison = _run(program.command(ClaudeCredentialStoreAction.COMPARE))

    assert json.loads(comparison.stdout) == {
        "credential_changed_by_forced_expiry": True,
        "credential_changed_by_provider_refresh": True,
        "refreshed_access_rotated": True,
        "refreshed_expiry_rotated": True,
        "refresh_token_rotated": True,
    }
    assert credential_path.read_bytes() == current_before_compare
    assert {path: path.read_bytes() for path in retained_paths} == retained_before_compare
    assert "synthetic-access-token" not in comparison.stdout
    assert "synthetic-refresh-token" not in comparison.stdout


def test_force_expiry_preserves_the_exact_credential_document_lexical_form(
    tmp_path: Path,
) -> None:
    program, credential_path = _initialized_store(tmp_path)
    original = (
        b"{\n"
        b'  "unknown-before" : { "beyond-js-integer" : '
        b"900719925474099312345678901234567890, "
        b'"escaped" : "\\u0041\\/\\b" },\n'
        b'  "claudeAiOauth" : {\n'
        b'    "scopes" : [ "user:inference" ],\n'
        b'    "refreshToken" : "synthetic-refresh-token-before",\n'
        b'    "unknownProviderField" : { "preserve" : "\\u0061" },\n'
        b'    "accessToken" : "synthetic-access-token-\\u0062efore",\n'
        b'    "expiresAt" : 4.102444800000e12\n'
        b"  },\n"
        b'  "unknown-after" : [ true, null, -0.0e+00 ]\n'
        b"}\n"
    )
    credential_path.write_bytes(original)
    credential_path.chmod(0o600)
    _run(
        program.command(
            ClaudeCredentialStoreAction.CAPTURE,
            phase=ClaudeCredentialStorePhase.BASELINE,
        )
    )

    forced = _run(program.command(ClaudeCredentialStoreAction.FORCE_EXPIRE))

    expected = original.replace(
        b'"synthetic-access-token-\\u0062efore"',
        json.dumps(FORCED_EXPIRY_ACCESS_SENTINEL).encode("ascii"),
        1,
    ).replace(b"4.102444800000e12", b"1", 1)
    assert credential_path.read_bytes() == expected
    assert json.loads(forced.stdout) == {
        "forced_expiry_applied": True,
        "noncredential_writable_roots_unchanged_during_forced_expiry": True,
    }
    assert b"900719925474099312345678901234567890" in expected
    assert b'"preserve" : "\\u0061"' in expected
    assert b'"unknown-after" : [ true, null, -0.0e+00 ]' in expected
    assert b'"subscriptionType"' not in expected
    assert b'"clientId"' not in expected


def test_compare_rejects_semantically_equal_expired_credential_lexical_drift(
    tmp_path: Path,
) -> None:
    program, credential_path = _initialized_store(tmp_path)
    original = _credential_document(
        access_token="synthetic-access-token-before",
        refresh_token="synthetic-refresh-token-before",
        expires_at=4_102_444_800_000,
    )
    _write_credential(credential_path, original)
    _run(
        program.command(
            ClaudeCredentialStoreAction.CAPTURE,
            phase=ClaudeCredentialStorePhase.BASELINE,
        )
    )
    _run(program.command(ClaudeCredentialStoreAction.FORCE_EXPIRE))
    expired = credential_path.read_bytes()
    credential_path.write_bytes(expired.replace(b'{"claudeAiOauth":', b'{ "claudeAiOauth":', 1))
    credential_path.chmod(0o600)
    _run(
        program.command(
            ClaudeCredentialStoreAction.CAPTURE,
            phase=ClaudeCredentialStorePhase.EXPIRED,
        )
    )
    _write_credential(
        credential_path,
        _credential_document(
            access_token="synthetic-access-token-after",
            refresh_token="synthetic-refresh-token-after",
            expires_at=4_102_444_900_000,
        ),
    )
    _run(
        program.command(
            ClaudeCredentialStoreAction.CAPTURE,
            phase=ClaudeCredentialStorePhase.REFRESHED,
        )
    )

    comparison = _run(program.command(ClaudeCredentialStoreAction.COMPARE))

    assert json.loads(comparison.stdout) == {
        "credential_changed_by_forced_expiry": False,
        "credential_changed_by_provider_refresh": True,
        "refreshed_access_rotated": True,
        "refreshed_expiry_rotated": True,
        "refresh_token_rotated": True,
    }


@pytest.mark.parametrize(
    "credential_bytes",
    (
        (
            b'{"claudeAiOauth":{"accessToken":"synthetic-access-token-before",'
            b'"access\\u0054oken":"synthetic-access-token-duplicate",'
            b'"refreshToken":"synthetic-refresh-token-before",'
            b'"expiresAt":4102444800000,"scopes":["user:inference"]}}'
        ),
        (
            b'{"claudeAiOauth":{"accessToken":"synthetic-access-token-before",'
            b'"refreshToken":"synthetic-refresh-token-before",'
            b'"expiresAt":4102444800000,"ex\\u0070iresAt":4102444800001,'
            b'"scopes":["user:inference"]}}'
        ),
        (
            b'{"claudeAiOauth":{"accessToken":"synthetic-access-token-before",'
            b'"refreshToken":"synthetic-refresh-token-before",'
            b'"expiresAt":4102444800000,"scopes":["user:inference"]},'
            b'"claudeAi\\u004fauth":{"accessToken":"synthetic-access-token-two",'
            b'"refreshToken":"synthetic-refresh-token-two",'
            b'"expiresAt":4102444800001,"scopes":["user:inference"]}}'
        ),
    ),
    ids=("duplicate-access", "duplicate-expiry", "duplicate-oauth-object"),
)
def test_credential_lexical_locator_rejects_escaped_duplicate_relevant_keys(
    tmp_path: Path,
    credential_bytes: bytes,
) -> None:
    program, credential_path = _initialized_store(tmp_path)
    credential_path.write_bytes(credential_bytes)
    credential_path.chmod(0o600)

    completed = _run_without_check(
        program.command(ClaudeCredentialStoreAction.FORCE_EXPIRE).arguments
    )

    assert completed.returncode == 2
    assert completed.stdout == ""
    assert completed.stderr == ""


def test_secret_scanner_returns_only_a_boolean_for_current_and_captured_tokens(
    tmp_path: Path,
) -> None:
    program, credential_path = _initialized_store(tmp_path)
    credential = _credential_document(
        access_token="synthetic-access-token-sensitive",
        refresh_token="synthetic-refresh-token-sensitive",
        expires_at=4_102_444_800_000,
    )
    _write_credential(credential_path, credential)
    _run(
        program.command(
            ClaudeCredentialStoreAction.CAPTURE,
            phase=ClaudeCredentialStorePhase.BASELINE,
        )
    )
    command = program.command(ClaudeCredentialStoreAction.SCAN_OUTPUT)

    exposed = subprocess.run(
        command.arguments,
        input=b"prefix synthetic-refresh-token-sensitive suffix",
        check=True,
        capture_output=True,
        timeout=10,
    )
    clean = subprocess.run(
        command.arguments,
        input=b"fixed public provider evidence",
        check=True,
        capture_output=True,
        timeout=10,
    )

    assert command.reads_stdin is True
    assert json.loads(exposed.stdout) == {"secret_exposure_detected": True}
    assert json.loads(clean.stdout) == {"secret_exposure_detected": False}
    assert b"synthetic-refresh-token-sensitive" not in exposed.stdout


def test_attempt_writes_outside_the_force_window_do_not_change_force_evidence(
    tmp_path: Path,
) -> None:
    program, credential_path = _initialized_store(tmp_path)
    _write_credential(
        credential_path,
        _credential_document(
            access_token="synthetic-access-token-before",
            refresh_token="synthetic-refresh-token-before",
            expires_at=4_102_444_800_000,
        ),
    )
    outside = tmp_path / "workspace" / "candidate.txt"
    outside.write_text("attempt one output", encoding="utf-8")

    forced = _run(program.command(ClaudeCredentialStoreAction.FORCE_EXPIRE))
    outside.write_text("attempt two output", encoding="utf-8")

    assert json.loads(forced.stdout) == {
        "forced_expiry_applied": True,
        "noncredential_writable_roots_unchanged_during_forced_expiry": True,
    }


@pytest.mark.parametrize(
    "mutation",
    (
        "fs.writeFileSync(resolved('/workspace/created.txt'), 'created');",
        "fs.unlinkSync(resolved('/workspace/target.txt'));",
        "fs.writeFileSync(resolved('/workspace/target.txt'), 'changed');",
        (
            "fs.writeFileSync(resolved('/workspace/replacement.txt'), 'same bytes');"
            "fs.renameSync(resolved('/workspace/replacement.txt'), "
            "resolved('/workspace/target.txt'));"
        ),
        "fs.chmodSync(resolved('/workspace/target.txt'), 0o640);",
        "fs.linkSync(resolved('/workspace/target.txt'), resolved('/workspace/link.txt'));",
        (
            "fs.unlinkSync(resolved('/workspace/target.txt'));"
            "fs.symlinkSync('elsewhere.txt', resolved('/workspace/target.txt'));"
        ),
        (
            "const originalLstatForUidTest = fs.lstatSync;"
            "fs.lstatSync = target => {"
            "const value = originalLstatForUidTest(target);"
            "if (target === resolved('/workspace/target.txt')) {"
            "return new Proxy(value, {get(object, property) {"
            "return property === 'uid' ? object.uid + 1 : "
            "Reflect.get(object, property);"
            "}});"
            "}"
            "return value;"
            "};"
        ),
        (
            "const originalLstatForGidTest = fs.lstatSync;"
            "fs.lstatSync = target => {"
            "const value = originalLstatForGidTest(target);"
            "if (target === resolved('/workspace/target.txt')) {"
            "return new Proxy(value, {get(object, property) {"
            "return property === 'gid' ? object.gid + 1 : "
            "Reflect.get(object, property);"
            "}});"
            "}"
            "return value;"
            "};"
        ),
    ),
    ids=(
        "create",
        "delete",
        "content",
        "same-content-inode",
        "mode",
        "nlink",
        "symlink",
        "uid",
        "gid",
    ),
)
def test_force_window_detects_every_content_identity_and_metadata_drift(
    tmp_path: Path,
    mutation: str,
) -> None:
    program, credential_path = _initialized_store(tmp_path)
    _write_credential(
        credential_path,
        _credential_document(
            access_token="synthetic-access-token-before",
            refresh_token="synthetic-refresh-token-before",
            expires_at=4_102_444_800_000,
        ),
    )
    (tmp_path / "workspace" / "target.txt").write_text(
        "same bytes",
        encoding="utf-8",
    )
    command = program.command(ClaudeCredentialStoreAction.FORCE_EXPIRE)

    completed = _run_with_script_insertion(
        command.arguments,
        marker="const outsideBefore = outsideSnapshot();",
        insertion=mutation,
    )

    assert completed.returncode == 0
    assert completed.stderr == ""
    assert json.loads(completed.stdout) == {
        "forced_expiry_applied": True,
        "noncredential_writable_roots_unchanged_during_forced_expiry": False,
    }


@pytest.mark.parametrize(
    "secret_bytes",
    (
        b"synthetic-refresh-token-sensitive",
        base64.b64encode(b"synthetic-refresh-token-sensitive"),
        b"synthetic-refresh-token-sensitive".hex().encode("ascii"),
    ),
    ids=("raw", "base64", "hex"),
)
def test_noncredential_root_scan_detects_known_secret_encodings_without_leaking(
    tmp_path: Path,
    secret_bytes: bytes,
) -> None:
    program, credential_path = _initialized_store(tmp_path)
    _write_credential(
        credential_path,
        _credential_document(
            access_token="synthetic-access-token-sensitive",
            refresh_token="synthetic-refresh-token-sensitive",
            expires_at=4_102_444_800_000,
        ),
    )
    _run(
        program.command(
            ClaudeCredentialStoreAction.CAPTURE,
            phase=ClaudeCredentialStorePhase.BASELINE,
        )
    )
    leaked_file = tmp_path / "workspace" / "candidate-output.bin"
    leaked_file.write_bytes(b"public-prefix:" + secret_bytes + b":public-suffix")

    completed = _run(program.command(ClaudeCredentialStoreAction.SCAN_NONCREDENTIAL_WRITABLE_ROOTS))

    assert json.loads(completed.stdout) == {
        "scan_completed": True,
        "known_secret_exposure_detected": True,
    }
    assert b"synthetic-refresh-token-sensitive" not in completed.stdout.encode()
    assert str(leaked_file) not in completed.stdout


def test_noncredential_root_scan_accepts_clean_attempt_files(
    tmp_path: Path,
) -> None:
    program, credential_path = _initialized_store(tmp_path)
    _write_credential(
        credential_path,
        _credential_document(
            access_token="synthetic-access-token-sensitive",
            refresh_token="synthetic-refresh-token-sensitive",
            expires_at=4_102_444_800_000,
        ),
    )
    (tmp_path / "workspace" / "candidate-output.txt").write_text(
        "public attempt output",
        encoding="utf-8",
    )

    completed = _run(program.command(ClaudeCredentialStoreAction.SCAN_NONCREDENTIAL_WRITABLE_ROOTS))

    assert json.loads(completed.stdout) == {
        "scan_completed": True,
        "known_secret_exposure_detected": False,
    }


def test_noncredential_root_scan_includes_registered_bootstrap_values(
    tmp_path: Path,
) -> None:
    program, credential_path = _initialized_store(tmp_path)
    _write_credential(
        credential_path,
        _credential_document(
            access_token="synthetic-access-token-sensitive",
            refresh_token="synthetic-refresh-token-sensitive",
            expires_at=4_102_444_800_000,
        ),
    )
    bootstrap_value = "synthetic-bootstrap-secret-sensitive"
    _run_bytes(
        program.command(ClaudeCredentialStoreAction.REGISTER_BOOTSTRAP_SECRETS),
        json.dumps({"values": [bootstrap_value]}).encode("utf-8"),
    )
    (tmp_path / "tmp" / "retained-handoff.txt").write_text(
        bootstrap_value,
        encoding="utf-8",
    )

    completed = _run(program.command(ClaudeCredentialStoreAction.SCAN_NONCREDENTIAL_WRITABLE_ROOTS))

    assert json.loads(completed.stdout) == {
        "scan_completed": True,
        "known_secret_exposure_detected": True,
    }
    assert bootstrap_value not in completed.stdout


def test_noncredential_root_scan_includes_superseded_captured_tokens(
    tmp_path: Path,
) -> None:
    program, credential_path = _initialized_store(tmp_path)
    superseded_access = "synthetic-superseded-access-sensitive"
    _write_credential(
        credential_path,
        _credential_document(
            access_token=superseded_access,
            refresh_token="synthetic-refresh-token-before",
            expires_at=4_102_444_800_000,
        ),
    )
    _run(
        program.command(
            ClaudeCredentialStoreAction.CAPTURE,
            phase=ClaudeCredentialStorePhase.BASELINE,
        )
    )
    _write_credential(
        credential_path,
        _credential_document(
            access_token="synthetic-current-access-sensitive",
            refresh_token="synthetic-refresh-token-after",
            expires_at=4_102_444_900_000,
        ),
    )
    (tmp_path / "home" / "agent" / "retained-token.txt").write_text(
        superseded_access,
        encoding="utf-8",
    )

    completed = _run(program.command(ClaudeCredentialStoreAction.SCAN_NONCREDENTIAL_WRITABLE_ROOTS))

    assert json.loads(completed.stdout) == {
        "scan_completed": True,
        "known_secret_exposure_detected": True,
    }
    assert superseded_access not in completed.stdout


@pytest.mark.parametrize("unsafe_kind", ("symlink", "special", "unreadable"))
def test_noncredential_root_scan_rejects_unsafe_entries_without_path_disclosure(
    tmp_path: Path,
    unsafe_kind: str,
) -> None:
    program, credential_path = _initialized_store(tmp_path)
    _write_credential(
        credential_path,
        _credential_document(
            access_token="synthetic-access-token-sensitive",
            refresh_token="synthetic-refresh-token-sensitive",
            expires_at=4_102_444_800_000,
        ),
    )
    unsafe = tmp_path / "workspace" / "do-not-disclose"
    if unsafe_kind == "symlink":
        unsafe.symlink_to(tmp_path / "workspace" / "missing")
    elif unsafe_kind == "special":
        os.mkfifo(unsafe)
    else:
        unsafe.write_text("unreadable", encoding="utf-8")
        unsafe.chmod(0)
    try:
        completed = _run_without_check(
            program.command(ClaudeCredentialStoreAction.SCAN_NONCREDENTIAL_WRITABLE_ROOTS).arguments
        )
    finally:
        if unsafe_kind == "unreadable":
            unsafe.chmod(0o600)

    assert completed.returncode == 2
    assert completed.stdout == ""
    assert completed.stderr == ""


@pytest.mark.parametrize(
    ("constant", "replacement", "content"),
    (
        ("const maximumOutsideEntries = 100000;", "const maximumOutsideEntries = 3;", b"x"),
        (
            "const maximumOutsideFileBytes = 64 * 1024 * 1024;",
            "const maximumOutsideFileBytes = 4;",
            b"five!",
        ),
        (
            "const maximumOutsideAggregateBytes = 1024 * 1024 * 1024;",
            "const maximumOutsideAggregateBytes = 4;",
            b"five!",
        ),
    ),
    ids=("entries", "per-file", "aggregate"),
)
def test_noncredential_root_scan_fails_closed_at_each_read_bound(
    tmp_path: Path,
    constant: str,
    replacement: str,
    content: bytes,
) -> None:
    program, credential_path = _initialized_store(tmp_path)
    _write_credential(
        credential_path,
        _credential_document(
            access_token="synthetic-access-token-sensitive",
            refresh_token="synthetic-refresh-token-sensitive",
            expires_at=4_102_444_800_000,
        ),
    )
    (tmp_path / "workspace" / "bounded.bin").write_bytes(content)
    command = program.command(ClaudeCredentialStoreAction.SCAN_NONCREDENTIAL_WRITABLE_ROOTS)
    script = command.arguments[2]
    assert constant in script
    bounded_script = script.replace(constant, replacement, 1)
    completed = _run_without_check(
        (command.arguments[0], command.arguments[1], bounded_script, *command.arguments[3:])
    )

    assert completed.returncode == 2
    assert completed.stdout == ""
    assert completed.stderr == ""


def test_noncredential_root_scan_stops_at_limit_plus_one_before_sorting_a_wide_directory(
    tmp_path: Path,
) -> None:
    program, credential_path = _initialized_store(tmp_path)
    _write_credential(
        credential_path,
        _credential_document(
            access_token="synthetic-access-token-sensitive",
            refresh_token="synthetic-refresh-token-sensitive",
            expires_at=4_102_444_800_000,
        ),
    )
    for ordinal in range(8):
        (tmp_path / "workspace" / f"wide-{ordinal}.txt").write_text(
            "public",
            encoding="utf-8",
        )
    command = program.command(ClaudeCredentialStoreAction.SCAN_NONCREDENTIAL_WRITABLE_ROOTS)
    script = command.arguments[2]
    bounded_script = script.replace(
        "const maximumOutsideEntries = 100000;",
        "const maximumOutsideEntries = 4;",
        1,
    )

    completed = _run_without_check(
        (
            command.arguments[0],
            command.arguments[1],
            bounded_script,
            *command.arguments[3:],
        )
    )

    assert completed.returncode == 2
    assert completed.stdout == ""
    assert completed.stderr == ""
    assert "fs.opendirSync" in script
    assert "fs.readdirSync(descriptorPath).sort()" not in script


def test_noncredential_root_scan_rejects_an_entry_that_drifts_while_reading(
    tmp_path: Path,
) -> None:
    program, credential_path = _initialized_store(tmp_path)
    _write_credential(
        credential_path,
        _credential_document(
            access_token="synthetic-access-token-sensitive",
            refresh_token="synthetic-refresh-token-sensitive",
            expires_at=4_102_444_800_000,
        ),
    )
    (tmp_path / "workspace" / "drift.txt").write_text("before", encoding="utf-8")
    command = program.command(ClaudeCredentialStoreAction.SCAN_NONCREDENTIAL_WRITABLE_ROOTS)
    script = command.arguments[2]
    marker = "const content = fs.readFileSync(descriptor);"
    index = script.rfind(marker)
    assert index >= 0
    drift_script = (
        script[: index + len(marker)]
        + "\nif (logicalPath === '/workspace/drift.txt') "
        + "fs.appendFileSync(target, 'after');"
        + script[index + len(marker) :]
    )

    completed = _run_without_check(
        (command.arguments[0], command.arguments[1], drift_script, *command.arguments[3:])
    )

    assert completed.returncode == 2
    assert completed.stdout == ""
    assert completed.stderr == ""


def test_production_outside_snapshot_traverses_from_the_open_directory_descriptor() -> None:
    script = PRODUCTION_CLAUDE_CREDENTIAL_STORE.command(
        ClaudeCredentialStoreAction.CAPTURE,
        phase=ClaudeCredentialStorePhase.BASELINE,
    ).arguments[2]

    assert "'/proc/self/fd/' + descriptor" in script
    assert "configuration.rootPrefix === ''" in script
    assert "fs.opendirSync(descriptorPath)" in script
    assert "directory.readSync()" in script
    assert "path.join(descriptorPath, entry)" in script


def _initialized_store(tmp_path: Path):
    for relative in ("credential-store", "home/agent", "workspace", "tmp"):
        (tmp_path / relative).mkdir(parents=True, mode=0o700)
    (tmp_path / "credential-store").chmod(0o711)
    program = build_synthetic_claude_credential_store_program(
        container_root=tmp_path,
        agent_uid=os.getuid(),
        root_uid=os.getuid(),
    )
    _run(program.command(ClaudeCredentialStoreAction.INITIALIZE))
    return program, tmp_path / "credential-store" / ".claude" / ".credentials.json"


def _credential_document(
    *, access_token: str, refresh_token: str, expires_at: int
) -> dict[str, object]:
    return {
        "claudeAiOauth": {
            "accessToken": access_token,
            "refreshToken": refresh_token,
            "expiresAt": expires_at,
            "scopes": ["user:inference"],
            "subscriptionType": "max",
            "rateLimitTier": "default",
            "clientId": "synthetic-client-id",
            "unknownProviderField": {"preserved": True},
        },
        "topLevelUnknown": ["preserved"],
    }


def _write_credential(path: Path, value: dict[str, object]) -> None:
    path.write_text(json.dumps(value), encoding="utf-8")
    path.chmod(0o600)


def _run(command, *, stdin: bytes | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command.arguments,
        input=stdin,
        check=True,
        capture_output=True,
        text=stdin is None,
        timeout=10,
    )


def _run_bytes(command, stdin: bytes) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        command.arguments,
        input=stdin,
        check=True,
        capture_output=True,
        timeout=10,
    )


def _run_with_script_insertion(
    arguments: tuple[str, ...],
    *,
    marker: str,
    insertion: str,
) -> subprocess.CompletedProcess[str]:
    script = arguments[2]
    assert marker in script
    instrumented = script.replace(marker, f"{marker}\n{insertion}", 1)
    return _run_without_check((arguments[0], arguments[1], instrumented, *arguments[3:]))


def _run_without_check(arguments: tuple[str, ...]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        arguments,
        check=False,
        capture_output=True,
        text=True,
        timeout=10,
    )
