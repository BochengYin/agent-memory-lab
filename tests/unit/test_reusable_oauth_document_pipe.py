from __future__ import annotations

import json
import struct
import subprocess
import sys
import time
from pathlib import PurePosixPath

import pytest

import agent_memory_lab.implementations.execution.official_oauth as oauth_module
from agent_memory_lab.authentication import (
    AgentProvider,
    CodingTaskGatewayIdentity,
    ContainerCredentialStoreTarget,
    CredentialBootstrapMethod,
    DestroyableCredentialSecretOwner,
    SecretRegistrationFailed,
    build_provider_credential_plan,
)
from agent_memory_lab.authentication.official_oauth import (
    CLAUDE_SUBSCRIPTION_SCOPES,
)
from agent_memory_lab.implementations.authentication.project_oauth_materialization import (
    build_project_oauth_materialization_profile,
)
from agent_memory_lab.implementations.execution.official_oauth import (
    REUSABLE_OAUTH_DOCUMENT_PIPE_CONTENT_SHA256,
    REUSABLE_OAUTH_DOCUMENT_PIPE_CONTRACT_ID,
    DockerOAuthProcessCapture,
    OfficialOAuthDockerFailureKind,
    OfficialOAuthDockerTransportFailed,
    OfficialOAuthOperatorDiagnosticKind,
    SubprocessDockerOAuthProcessRunner,
    SubprocessDockerReusableOAuthTransport,
    _parse_secret_wire,
    build_reusable_oauth_export_docker_arguments,
    build_reusable_oauth_materialization_docker_arguments,
    reusable_oauth_document_pipe_content_sha256,
)
from agent_memory_lab.run_records.secret_filtering import (
    RejectingExactValueRunRecordSecretFilter,
)

DOCKER = PurePosixPath("/usr/local/bin/docker")
CONTAINER_ID = "c" * 64
HEADER = b"AML-OAUTH-SECRETS-V1\x00"


def test_reusable_document_pipe_contract_is_deterministic_and_script_sensitive(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert REUSABLE_OAUTH_DOCUMENT_PIPE_CONTRACT_ID == "reusable-oauth-document-pipe-v1"
    assert REUSABLE_OAUTH_DOCUMENT_PIPE_CONTENT_SHA256 == (
        "8d7b26a6d25b5a106f9a01278768f554c58c9ef3ee135f1925a232d137513b08"
    )
    assert (
        reusable_oauth_document_pipe_content_sha256() == REUSABLE_OAUTH_DOCUMENT_PIPE_CONTENT_SHA256
    )

    monkeypatch.setattr(
        oauth_module,
        "_REUSABLE_CREDENTIAL_MATERIALIZER_SCRIPT",
        oauth_module._REUSABLE_CREDENTIAL_MATERIALIZER_SCRIPT + "\n# contract drift",
    )

    assert (
        reusable_oauth_document_pipe_content_sha256() != REUSABLE_OAUTH_DOCUMENT_PIPE_CONTENT_SHA256
    )


def test_reusable_document_pipe_contract_binds_pidfd_termination_semantics(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        oauth_module,
        "_STOP_PROVIDER_PROCESSES_SCRIPT",
        oauth_module._STOP_PROVIDER_PROCESSES_SCRIPT.replace(
            "return readable == [pidfd]",
            "return False",
        ),
    )

    assert (
        reusable_oauth_document_pipe_content_sha256() != REUSABLE_OAUTH_DOCUMENT_PIPE_CONTENT_SHA256
    )


def test_non_ascii_scanner_secret_round_trips_into_character_indexed_record_rejection() -> None:
    secret_text = "合成凭证🔒"
    serialized = _wire((secret_text.encode("utf-8"),))
    values = _parse_secret_wire(serialized)
    owner = DestroyableCredentialSecretOwner(values)
    secret_filter = RejectingExactValueRunRecordSecretFilter()

    registered = owner.register_and_destroy(secret_filter.register_owned_secret_values)

    assert registered == 1
    assert owner.destroyed is True
    with pytest.raises(RuntimeError, match="registered secret"):
        secret_filter.filter_text(f"prefix {secret_text} suffix")


@pytest.mark.parametrize(
    "invalid",
    (
        b"\xff",
        b"\xc3",
        b"\xc0\xaf",
        b"valid-prefix\x00valid-suffix",
    ),
)
def test_scanner_wire_rejects_invalid_utf8_or_nul(invalid: bytes) -> None:
    with pytest.raises(OfficialOAuthDockerTransportFailed) as raised:
        _parse_secret_wire(_wire((invalid,)))
    assert raised.value.kind is OfficialOAuthDockerFailureKind.UNEXPECTED_INTERNAL_FAILURE


def test_owned_secret_registry_rejects_invalid_utf8_and_owner_clears() -> None:
    raw = bytearray(b"\xff")
    view = memoryview(raw).toreadonly()
    secret_filter = RejectingExactValueRunRecordSecretFilter()
    try:
        with pytest.raises(ValueError, match="UTF-8"):
            secret_filter.register_owned_secret_values((view,))
    finally:
        view.release()
        _clear(raw)

    owner = DestroyableCredentialSecretOwner((bytearray(b"\xff"),))
    with pytest.raises(SecretRegistrationFailed):
        owner.register_and_destroy(secret_filter.register_owned_secret_values)
    assert owner.destroyed is True


def test_materialization_arguments_are_stdin_only_and_secret_free() -> None:
    secret = "synthetic-codex-refresh-token-never-in-argv"
    plan = _plan(AgentProvider.CODEX)

    arguments = build_reusable_oauth_materialization_docker_arguments(
        docker_executable=DOCKER,
        plan=plan,
    )

    assert arguments[:5] == (
        str(DOCKER),
        "exec",
        "--interactive",
        "--user",
        "10001:10001",
    )
    assert arguments[5] == CONTAINER_ID
    assert secret not in "\0".join(arguments)
    assert "--env" not in arguments
    assert all("OPENAI_ACCESS_TOKEN=" not in value for value in arguments)
    assert all("CLAUDE_CODE_OAUTH_REFRESH_TOKEN=" not in value for value in arguments)
    assert not hasattr(plan, "host_credential_source_read")
    assert plan.ambient_provider_credential_source_read is False
    assert plan.project_credential_source_read is True
    assert plan.host_credential_source_mounted is False


def test_export_arguments_use_bounded_stdout_without_a_host_path_or_environment() -> None:
    plan = _plan(AgentProvider.CLAUDE_CODE)

    arguments = build_reusable_oauth_export_docker_arguments(
        docker_executable=DOCKER,
        plan=plan,
    )

    assert arguments[:5] == (
        str(DOCKER),
        "exec",
        "--interactive",
        "--user",
        "10001:10001",
    )
    assert arguments[5] == CONTAINER_ID
    assert "--env" not in arguments
    assert "/Users/" not in "\0".join(arguments)
    assert str(plan.target.tmpfs_mount_root) not in {
        value for value in arguments if value.startswith("/Users/")
    }


def test_claude_materialization_arguments_carry_only_provider_granted_scopes() -> None:
    granted_scopes = ("user:inference", "user:profile")

    arguments = build_reusable_oauth_materialization_docker_arguments(
        docker_executable=DOCKER,
        plan=_plan(AgentProvider.CLAUDE_CODE),
        claude_granted_scopes=granted_scopes,
    )

    assert tuple(json.loads(arguments[-1])) == granted_scopes
    assert "org:create_api_key" not in arguments[-1]


def test_claude_reusable_materialization_separates_config_from_secure_storage() -> None:
    arguments = build_reusable_oauth_materialization_docker_arguments(
        docker_executable=DOCKER,
        plan=_plan(AgentProvider.CLAUDE_CODE),
        claude_granted_scopes=CLAUDE_SUBSCRIPTION_SCOPES,
    )

    environment = tuple(tuple(pair) for pair in json.loads(arguments[-2]))

    assert environment == (
        ("CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC", "1"),
        ("CLAUDE_CONFIG_DIR", "/home/agent/.claude"),
        ("CLAUDE_SECURESTORAGE_CONFIG_DIR", "/credential-store/.claude"),
        ("DISABLE_AUTOUPDATER", "1"),
        ("HTTPS_PROXY", "http://oauth:8082"),
        ("HTTP_PROXY", "http://oauth:8082"),
    )


def test_codex_reusable_materialization_environment_remains_exact() -> None:
    arguments = build_reusable_oauth_materialization_docker_arguments(
        docker_executable=DOCKER,
        plan=_plan(AgentProvider.CODEX),
    )

    environment = tuple(tuple(pair) for pair in json.loads(arguments[-2]))

    assert environment == (
        ("CODEX_AUTHAPI_BASE_URL", "https://auth.openai.com"),
        ("CODEX_HOME", "/credential-store/.codex"),
        ("HTTPS_PROXY", "http://oauth:8082"),
        ("HTTP_PROXY", "http://oauth:8082"),
    )


@pytest.mark.parametrize(
    "script",
    (
        oauth_module._REUSABLE_CREDENTIAL_MATERIALIZER_SCRIPT,
        oauth_module._REUSABLE_CREDENTIAL_EXPORT_SCRIPT,
        oauth_module._CREDENTIAL_SCANNER_SCRIPT,
    ),
)
def test_reusable_claude_scripts_enforce_the_separated_directory_contract(
    script: str,
) -> None:
    assert "'CLAUDE_CONFIG_DIR': '/home/agent/.claude'" in script
    assert "'CLAUDE_SECURESTORAGE_CONFIG_DIR': '/credential-store/.claude'" in script


def test_claude_materializer_uses_provider_granted_space_delimited_scopes() -> None:
    assert (
        "' '.join(granted_scopes).encode('ascii')"
        in oauth_module._REUSABLE_CREDENTIAL_MATERIALIZER_SCRIPT
    )
    assert (
        "environment[b'CLAUDE_CODE_OAUTH_SCOPES'] = "
        "','.join(granted_scopes).encode('ascii')"
        not in oauth_module._REUSABLE_CREDENTIAL_MATERIALIZER_SCRIPT
    )


def test_codex_auth_json_is_materialized_and_exported_byte_exact() -> None:
    auth_json = _codex_auth_json("0001")
    exact = bytes(auth_json)
    runner = _FakeReusableOAuthRunner(
        scanner_values=(
            b"synthetic-access-token-00000001",
            b"synthetic-refresh-token-000101",
            b"synthetic-id-token-0000000001",
            b"synthetic-account-01",
        ),
        exported_payload=exact,
    )
    transport = SubprocessDockerReusableOAuthTransport(
        process_runner=runner,
        monotonic_clock=lambda: 100.0,
    )
    plan = _plan(AgentProvider.CODEX)

    initial_read = transport.materialize_codex_auth_json(
        plan=plan,
        auth_json=auth_json,
        timeout_seconds=30.0,
    )

    assert auth_json == bytearray()
    assert runner.materialized_payload == exact
    assert runner.calls == ["prepare", "materialize_codex", "stop", "scan"]
    assert _consume_secret_read(initial_read) == runner.scanner_values

    runner.calls.clear()
    exported = transport.export_rotation_payload(
        plan=plan,
        timeout_seconds=30.0,
    )
    rotated = exported.rotation_payload_owner.take()

    assert runner.calls == ["export"]
    assert bytes(rotated) == exact
    assert exported.rotation_payload_owner.transferred is True
    assert _consume_secret_read(exported.credential_secret_read) == runner.scanner_values
    _clear(rotated)


def test_claude_materialization_accepts_only_mutable_token_and_granted_scopes() -> None:
    refresh_token = bytearray(b"synthetic-claude-refresh-token-0001")
    exact = bytes(refresh_token)
    runner = _FakeReusableOAuthRunner(
        scanner_values=(
            b"synthetic-claude-access-token-0001",
            b"synthetic-claude-refresh-token-0002",
        ),
        exported_payload=bytes(
            _claude_credentials_json(
                access_token="synthetic-claude-access-token-0001",
                refresh_token="synthetic-claude-refresh-token-0002",
            )
        ),
    )
    transport = SubprocessDockerReusableOAuthTransport(
        process_runner=runner,
        monotonic_clock=lambda: 50.0,
    )
    plan = _plan(AgentProvider.CLAUDE_CODE)

    read = transport.materialize_claude_refresh_token(
        plan=plan,
        refresh_token=refresh_token,
        granted_scopes=("user:inference", "user:profile"),
        timeout_seconds=20.0,
    )

    assert refresh_token == bytearray()
    assert runner.materialized_payload == exact
    assert runner.materialized_scopes == ("user:inference", "user:profile")
    assert runner.calls == ["prepare", "materialize_claude", "stop", "scan"]
    assert _consume_secret_read(read) == runner.scanner_values

    with pytest.raises(TypeError, match="mutable"):
        transport.materialize_claude_refresh_token(
            plan=plan,
            refresh_token=b"synthetic-claude-refresh-token-0001",  # type: ignore[arg-type]
            granted_scopes=("user:inference",),
            timeout_seconds=20.0,
        )

    mismatched = bytearray(b"synthetic-claude-refresh-token-0003")
    with pytest.raises(ValueError, match="granted_scopes"):
        transport.materialize_claude_refresh_token(
            plan=plan,
            refresh_token=mismatched,
            granted_scopes=("scope with spaces",),
            timeout_seconds=20.0,
        )
    assert mismatched == bytearray()


def test_claude_export_canonicalizes_provider_granted_scopes_from_one_snapshot() -> None:
    snapshot = _claude_credentials_json(
        access_token="synthetic-claude-access-token-granted-scopes",
        refresh_token="synthetic-claude-refresh-token-granted-scopes",
        granted_scopes=("user:profile", "user:inference"),
    )
    runner = _FakeReusableOAuthRunner(
        scanner_values=(b"unused-materialization-value",),
        exported_payload=bytes(snapshot),
        reject_rotation_scan=True,
    )
    transport = SubprocessDockerReusableOAuthTransport(
        process_runner=runner,
        monotonic_clock=lambda: 100.0,
    )

    exported = transport.export_rotation_payload(
        plan=_plan(AgentProvider.CLAUDE_CODE),
        timeout_seconds=30.0,
    )
    payload = exported.rotation_payload_owner.take()
    try:
        assert exported.claude_granted_scopes == (
            "user:inference",
            "user:profile",
        )
        assert bytes(payload) == b"synthetic-claude-refresh-token-granted-scopes"
    finally:
        exported.credential_secret_read.owner.destroy()
        _clear(snapshot)
        _clear(payload)


@pytest.mark.parametrize(
    "granted_scopes",
    (
        (),
        ("user:inference", "user:inference"),
        ("user:inference", "scope with spaces"),
        ("user:inference", "授权"),
        tuple(f"scope-{index}" for index in range(65)),
        tuple(f"s{index}-" + ("x" * (253 - len(str(index)))) for index in range(5)),
    ),
)
def test_claude_export_rejects_invalid_or_missing_provider_granted_scopes(
    granted_scopes: tuple[str, ...],
) -> None:
    snapshot = _claude_credentials_json(
        access_token="synthetic-claude-access-token-invalid-scopes",
        refresh_token="synthetic-claude-refresh-token-invalid-scopes",
        granted_scopes=granted_scopes,
    )
    runner = _FakeReusableOAuthRunner(
        scanner_values=(b"unused-materialization-value",),
        exported_payload=bytes(snapshot),
        reject_rotation_scan=True,
    )
    transport = SubprocessDockerReusableOAuthTransport(
        process_runner=runner,
        monotonic_clock=lambda: 100.0,
    )

    with pytest.raises(OfficialOAuthDockerTransportFailed):
        transport.export_rotation_payload(
            plan=_plan(AgentProvider.CLAUDE_CODE),
            timeout_seconds=30.0,
        )

    assert runner.export_capture is not None
    assert runner.export_capture.stdout == bytearray()
    assert runner.export_capture.stderr == bytearray()
    _clear(snapshot)


def test_materialization_failure_clears_source_and_every_process_capture() -> None:
    auth_json = _codex_auth_json("0001")
    runner = _FakeReusableOAuthRunner(
        scanner_values=(b"synthetic-unused-token-0001",),
        exported_payload=b"unused",
        materialization_returncode=78,
        materialization_stderr=b"synthetic-provider-failure-output",
    )
    transport = SubprocessDockerReusableOAuthTransport(
        process_runner=runner,
        monotonic_clock=lambda: 100.0,
    )

    with pytest.raises(OfficialOAuthDockerTransportFailed) as raised:
        transport.materialize_codex_auth_json(
            plan=_plan(AgentProvider.CODEX),
            auth_json=auth_json,
            timeout_seconds=30.0,
        )
    assert raised.value.kind is OfficialOAuthDockerFailureKind.UNEXPECTED_INTERNAL_FAILURE

    assert auth_json == bytearray()
    assert runner.prepare_capture is not None
    assert runner.materialization_capture is not None
    assert runner.prepare_capture.stdout == runner.prepare_capture.stderr == bytearray()
    assert (
        runner.materialization_capture.stdout
        == runner.materialization_capture.stderr
        == bytearray()
    )
    assert runner.calls == ["prepare", "materialize_codex", "stop"]
    assert runner.stop_capture is not None
    assert runner.stop_capture.stdout == runner.stop_capture.stderr == bytearray()


@pytest.mark.parametrize(
    (
        "failure_stage",
        "expected_kind",
        "expected_operator_diagnostic",
        "expected_calls",
    ),
    (
        (
            "prepare",
            OfficialOAuthDockerFailureKind.CREDENTIAL_STORE_PREPARATION_FAILED,
            None,
            ["prepare"],
        ),
        (
            "prepare_exception",
            OfficialOAuthDockerFailureKind.CREDENTIAL_STORE_PREPARATION_FAILED,
            None,
            ["prepare"],
        ),
        (
            "provider",
            OfficialOAuthDockerFailureKind.OFFICIAL_LOGIN_COMPLETION_FAILED,
            OfficialOAuthOperatorDiagnosticKind.PROVIDER_PROCESS_NONZERO,
            ["prepare", "materialize_claude", "stop"],
        ),
        (
            "provider_exception",
            OfficialOAuthDockerFailureKind.OFFICIAL_LOGIN_COMPLETION_FAILED,
            OfficialOAuthOperatorDiagnosticKind.PROVIDER_COMPLETION_TIMEOUT_OR_TRANSPORT_FAILED,
            ["prepare", "materialize_claude", "stop"],
        ),
        (
            "quiescence",
            OfficialOAuthDockerFailureKind.OFFICIAL_LOGIN_COMPLETION_FAILED,
            OfficialOAuthOperatorDiagnosticKind.POST_LOGIN_PROCESS_QUIESCENCE_FAILED,
            ["prepare", "materialize_claude", "stop"],
        ),
        (
            "quiescence_exception",
            OfficialOAuthDockerFailureKind.OFFICIAL_LOGIN_COMPLETION_FAILED,
            OfficialOAuthOperatorDiagnosticKind.POST_LOGIN_PROCESS_QUIESCENCE_FAILED,
            ["prepare", "materialize_claude", "stop"],
        ),
        (
            "credential_scan",
            OfficialOAuthDockerFailureKind.CREDENTIAL_SCAN_FAILED,
            OfficialOAuthOperatorDiagnosticKind.CREDENTIAL_SCANNER_PROCESS_NONZERO,
            ["prepare", "materialize_claude", "stop", "scan"],
        ),
        (
            "credential_scan_exception",
            OfficialOAuthDockerFailureKind.CREDENTIAL_SCAN_FAILED,
            OfficialOAuthOperatorDiagnosticKind.CREDENTIAL_SCANNER_TIMEOUT_OR_TRANSPORT_FAILED,
            ["prepare", "materialize_claude", "stop", "scan"],
        ),
    ),
)
def test_claude_initial_materialization_reports_one_fixed_transport_phase(
    failure_stage: str,
    expected_kind: OfficialOAuthDockerFailureKind,
    expected_operator_diagnostic: OfficialOAuthOperatorDiagnosticKind | None,
    expected_calls: list[str],
) -> None:
    secret = bytearray(b"synthetic-claude-refresh-token-d64-phase")
    runner = _FakeReusableOAuthRunner(
        scanner_values=(
            b"synthetic-claude-access-token-d64",
            b"synthetic-claude-refresh-token-d64",
        ),
        exported_payload=b"unused",
        materialization_returncode=78 if failure_stage == "provider" else 0,
    )
    if failure_stage == "prepare":
        original_prepare = runner.prepare_store

        def fail_prepare(**kwargs) -> DockerOAuthProcessCapture:
            capture = original_prepare(**kwargs)
            capture.returncode = 78
            return capture

        runner.prepare_store = fail_prepare  # type: ignore[method-assign]
    elif failure_stage == "prepare_exception":

        def fail_prepare_with_secret(**_kwargs) -> DockerOAuthProcessCapture:
            runner.calls.append("prepare")
            raise RuntimeError("sk-ant-raw-prepare-exception")

        runner.prepare_store = fail_prepare_with_secret  # type: ignore[method-assign]
    elif failure_stage == "provider_exception":

        def fail_provider_with_secret(**_kwargs) -> DockerOAuthProcessCapture:
            runner.calls.append("materialize_claude")
            raise RuntimeError("sk-ant-raw-provider-exception")

        runner.materialize_claude_refresh_token = fail_provider_with_secret  # type: ignore[method-assign]
    elif failure_stage == "quiescence":
        original_stop = runner.stop_reusable_provider_processes

        def fail_stop(**kwargs) -> DockerOAuthProcessCapture:
            capture = original_stop(**kwargs)
            capture.returncode = 78
            return capture

        runner.stop_reusable_provider_processes = fail_stop  # type: ignore[method-assign]
    elif failure_stage == "quiescence_exception":

        def fail_stop_with_secret(**_kwargs) -> DockerOAuthProcessCapture:
            runner.calls.append("stop")
            raise RuntimeError("sk-ant-raw-quiescence-exception")

        runner.stop_reusable_provider_processes = fail_stop_with_secret  # type: ignore[method-assign]
    elif failure_stage == "credential_scan":
        original_scan = runner.read_credentials

        def fail_scan(**kwargs) -> DockerOAuthProcessCapture:
            capture = original_scan(**kwargs)
            capture.returncode = 78
            return capture

        runner.read_credentials = fail_scan  # type: ignore[method-assign]
    elif failure_stage == "credential_scan_exception":

        def fail_scan_with_secret(**_kwargs) -> DockerOAuthProcessCapture:
            runner.calls.append("scan")
            raise RuntimeError("sk-ant-raw-credential-scan-exception")

        runner.read_credentials = fail_scan_with_secret  # type: ignore[method-assign]
    transport = SubprocessDockerReusableOAuthTransport(
        process_runner=runner,
        monotonic_clock=lambda: 100.0,
    )

    with pytest.raises(OfficialOAuthDockerTransportFailed) as raised:
        transport.materialize_claude_refresh_token(
            plan=_plan(AgentProvider.CLAUDE_CODE),
            refresh_token=secret,
            granted_scopes=CLAUDE_SUBSCRIPTION_SCOPES,
            timeout_seconds=30.0,
        )

    assert raised.value.kind is expected_kind
    assert raised.value.operator_diagnostic_kind is expected_operator_diagnostic
    assert runner.calls == expected_calls
    assert secret == bytearray()
    for capture in (
        runner.prepare_capture,
        runner.materialization_capture,
        runner.stop_capture,
        runner.scanner_capture,
    ):
        if capture is not None:
            assert capture.stdout == bytearray()
            assert capture.stderr == bytearray()
    assert "synthetic-claude-refresh-token-d64-phase" not in repr(raised.value)
    assert "sk-ant-raw-prepare-exception" not in repr(raised.value)
    assert "sk-ant-raw-provider-exception" not in repr(raised.value)
    assert "sk-ant-raw-quiescence-exception" not in repr(raised.value)
    assert "sk-ant-raw-credential-scan-exception" not in repr(raised.value)


def test_export_failure_clears_single_snapshot_output() -> None:
    runner = _FakeReusableOAuthRunner(
        scanner_values=(
            b"synthetic-access-token-00000001",
            b"synthetic-refresh-token-000001",
            b"synthetic-id-token-0000000001",
        ),
        exported_payload=b'{"partial":"synthetic-refresh-token-000001"}',
        export_returncode=78,
    )
    transport = SubprocessDockerReusableOAuthTransport(
        process_runner=runner,
        monotonic_clock=lambda: 100.0,
    )

    with pytest.raises(OfficialOAuthDockerTransportFailed) as raised:
        transport.export_rotation_payload(
            plan=_plan(AgentProvider.CODEX),
            timeout_seconds=30.0,
        )
    assert raised.value.kind is OfficialOAuthDockerFailureKind.STABLE_SNAPSHOT_EXPORT_FAILED

    assert runner.export_capture is not None
    assert runner.export_capture.stdout == runner.export_capture.stderr == bytearray()


@pytest.mark.parametrize("exception_type", (TimeoutError, OSError))
def test_export_system_failure_maps_to_the_stable_snapshot_phase(
    exception_type: type[BaseException],
) -> None:
    runner = _FakeReusableOAuthRunner(
        scanner_values=(b"synthetic-unused-token-0001",),
        exported_payload=b"unused",
        export_exception_type=exception_type,
    )
    transport = SubprocessDockerReusableOAuthTransport(
        process_runner=runner,
        monotonic_clock=lambda: 100.0,
    )

    with pytest.raises(OfficialOAuthDockerTransportFailed) as raised:
        transport.export_rotation_payload(
            plan=_plan(AgentProvider.CODEX),
            timeout_seconds=30.0,
        )

    assert raised.value.kind is OfficialOAuthDockerFailureKind.STABLE_SNAPSHOT_EXPORT_FAILED
    assert str(raised.value) == "official_oauth_docker_stable_snapshot_export_failed"


@pytest.mark.parametrize(
    "observed_kind",
    (
        OfficialOAuthDockerFailureKind.CREDENTIAL_CAPTURE_FAILED,
        OfficialOAuthDockerFailureKind.CREDENTIAL_SCAN_FAILED,
    ),
)
def test_export_rejects_every_kind_outside_the_stable_snapshot_phase(
    observed_kind: OfficialOAuthDockerFailureKind,
) -> None:
    runner = _FakeReusableOAuthRunner(
        scanner_values=(b"synthetic-unused-token-0001",),
        exported_payload=b"unused",
        export_failure_kind=observed_kind,
    )
    transport = SubprocessDockerReusableOAuthTransport(
        process_runner=runner,
        monotonic_clock=lambda: 100.0,
    )

    with pytest.raises(OfficialOAuthDockerTransportFailed) as raised:
        transport.export_rotation_payload(
            plan=_plan(AgentProvider.CODEX),
            timeout_seconds=30.0,
        )

    assert raised.value.kind is OfficialOAuthDockerFailureKind.STABLE_SNAPSHOT_EXPORT_FAILED


def test_rotation_registration_and_writeback_are_derived_from_one_t2_snapshot() -> None:
    t1 = _codex_auth_json("0001")
    t2 = _codex_auth_json("0002")
    runner = _FakeReusableOAuthRunner(
        scanner_values=(
            b"synthetic-access-token-00000001",
            b"synthetic-refresh-token-000101",
            b"synthetic-id-token-0000000001",
            b"synthetic-account-01",
        ),
        exported_payload=bytes(t2),
        reject_rotation_scan=True,
    )
    transport = SubprocessDockerReusableOAuthTransport(
        process_runner=runner,
        monotonic_clock=lambda: 100.0,
    )

    exported = transport.export_rotation_payload(
        plan=_plan(AgentProvider.CODEX),
        timeout_seconds=30.0,
    )
    payload = exported.rotation_payload_owner.take()
    try:
        assert runner.calls == ["export"]
        assert bytes(payload) == bytes(t2)
        assert _consume_secret_read(exported.credential_secret_read) == (
            b"synthetic-access-token-00000001",
            b"synthetic-refresh-token-000201",
            b"synthetic-id-token-0000000001",
            b"synthetic-account-01",
        )
    finally:
        _clear(t1)
        _clear(t2)
        _clear(payload)


def test_claude_single_snapshot_validates_optional_and_registers_unknown_utf8_values() -> None:
    snapshot = _claude_credentials_json(
        access_token="synthetic-claude-access-token-0001",
        refresh_token="synthetic-claude-refresh-token-0002",
        optional_fields={
            "clientId": "synthetic-client-id",
            "rateLimitTier": "synthetic-tier",
            "subscriptionType": "synthetic-subscription",
        },
        top_level_unknown={"tenant": {"label": "合成租户🔒"}},
        oauth_unknown={"future": ["合成扩展"]},
    )
    runner = _FakeReusableOAuthRunner(
        scanner_values=(b"unused-materialization-value",),
        exported_payload=bytes(snapshot),
        reject_rotation_scan=True,
    )
    transport = SubprocessDockerReusableOAuthTransport(
        process_runner=runner,
        monotonic_clock=lambda: 100.0,
    )

    exported = transport.export_rotation_payload(
        plan=_plan(AgentProvider.CLAUDE_CODE),
        timeout_seconds=30.0,
    )
    payload = exported.rotation_payload_owner.take()
    try:
        assert bytes(payload) == b"synthetic-claude-refresh-token-0002"
        assert _consume_secret_read(exported.credential_secret_read) == (
            b"synthetic-claude-access-token-0001",
            b"synthetic-claude-refresh-token-0002",
            "合成租户🔒".encode(),
            "合成扩展".encode(),
        )
    finally:
        _clear(snapshot)
        _clear(payload)


def test_explicit_enrollment_export_uses_target_and_exact_profile_without_project_plan() -> None:
    snapshot = _codex_auth_json("0003")
    runner = _FakeReusableOAuthRunner(
        scanner_values=(b"unused-materialization-value",),
        exported_payload=bytes(snapshot),
        reject_rotation_scan=True,
    )
    transport = SubprocessDockerReusableOAuthTransport(
        process_runner=runner,
        monotonic_clock=lambda: 100.0,
    )
    profile = build_project_oauth_materialization_profile(AgentProvider.CODEX)

    exported = transport.export_enrollment_payload(
        target=_target(AgentProvider.CODEX),
        profile=profile,
        timeout_seconds=30.0,
    )
    payload = exported.rotation_payload_owner.take()
    try:
        assert runner.calls == ["export"]
        assert runner.export_request is not None
        assert not hasattr(runner.export_request, "plan")
        assert bytes(payload) == bytes(snapshot)
        assert _consume_secret_read(exported.credential_secret_read) == (
            b"synthetic-access-token-00000001",
            b"synthetic-refresh-token-000301",
            b"synthetic-id-token-0000000001",
            b"synthetic-account-01",
        )
    finally:
        _clear(snapshot)
        _clear(payload)


def test_enrollment_export_preserves_the_callers_exact_absolute_deadline() -> None:
    snapshot = _codex_auth_json("0005")
    runner = _FakeReusableOAuthRunner(
        scanner_values=(b"unused-materialization-value",),
        exported_payload=bytes(snapshot),
        reject_rotation_scan=True,
    )
    transport = SubprocessDockerReusableOAuthTransport(
        process_runner=runner,
        monotonic_clock=lambda: 110.0,
    )

    exported = transport.export_enrollment_payload(
        target=_target(AgentProvider.CODEX),
        profile=build_project_oauth_materialization_profile(AgentProvider.CODEX),
        absolute_work_deadline_monotonic=160.0,
    )
    payload = exported.rotation_payload_owner.take()
    try:
        assert runner.export_request is not None
        assert runner.export_request.absolute_work_deadline_monotonic == 160.0
    finally:
        exported.credential_secret_read.owner.destroy()
        _clear(snapshot)
        _clear(payload)


def test_materialization_stops_daemonized_provider_descendant_before_scan() -> None:
    auth_json = _codex_auth_json("0004")
    runner = _FakeReusableOAuthRunner(
        scanner_values=(
            b"synthetic-access-token-00000001",
            b"synthetic-refresh-token-000401",
            b"synthetic-id-token-0000000001",
            b"synthetic-account-01",
        ),
        exported_payload=bytes(auth_json),
        leave_provider_descendant=True,
    )
    transport = SubprocessDockerReusableOAuthTransport(
        process_runner=runner,
        monotonic_clock=lambda: 100.0,
    )

    read = transport.materialize_codex_auth_json(
        plan=_plan(AgentProvider.CODEX),
        auth_json=auth_json,
        timeout_seconds=30.0,
    )

    assert runner.calls == ["prepare", "materialize_codex", "stop", "scan"]
    assert runner.provider_descendant_running is False
    read.owner.destroy()


def test_insufficient_tail_rejects_document_input_before_starting_host_exec() -> None:
    processes: list[subprocess.Popen[bytes]] = []

    def nonreading_process_factory(_arguments, **kwargs):
        process = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(60)"],
            **kwargs,
        )
        processes.append(process)
        return process

    subprocess_runner = SubprocessDockerOAuthProcessRunner(
        process_factory=nonreading_process_factory,
        monotonic_clock=time.monotonic,
    )
    runner = _NonReadingReusableOAuthRunner(subprocess_runner)
    transport = SubprocessDockerReusableOAuthTransport(
        process_runner=runner,
        monotonic_clock=time.monotonic,
    )
    source = bytearray(b"x" * (64 * 1024))

    started = time.monotonic()
    with pytest.raises(TimeoutError, match="deadline"):
        transport.materialize_codex_auth_json(
            plan=_plan(AgentProvider.CODEX),
            auth_json=source,
            timeout_seconds=0.5,
        )

    assert time.monotonic() - started < 2.0
    assert source == bytearray()
    assert runner.calls == ["prepare", "materialize_codex", "stop"]
    assert processes == []


def test_provider_timeout_preserves_nonoverlapping_reap_and_stop_budgets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Clock:
        value = 100.0

        def __call__(self) -> float:
            return self.value

    class Session:
        def __init__(self, role: str, clock: Clock) -> None:
            self.role = role
            self.clock = clock
            self.created_at = clock()
            self.wait_deadline: float | None = None
            self.termination_deadline: float | None = None

        def write_bounded_input(
            self,
            _value: bytes | bytearray,
            _deadline: float,
        ) -> None:
            assert self.role == "provider"

        def close_input(self) -> None:
            pass

        def wait(self, deadline: float) -> None:
            self.wait_deadline = deadline
            if self.role == "provider":
                self.clock.value = deadline
                raise TimeoutError("synthetic provider work deadline")

        def take_capture(self) -> DockerOAuthProcessCapture:
            return _capture()

        def terminate_and_reap(self, deadline: float) -> bool:
            assert self.role == "provider"
            self.termination_deadline = deadline
            self.clock.value = deadline
            return True

    clock = Clock()
    sessions: list[Session] = []

    def session_factory(**_kwargs: object) -> Session:
        role = ("prepare", "provider", "stop")[len(sessions)]
        session = Session(role, clock)
        sessions.append(session)
        return session

    monkeypatch.setattr(
        oauth_module,
        "_BoundedDockerExecSession",
        session_factory,
    )
    runner = SubprocessDockerOAuthProcessRunner(monotonic_clock=clock)
    transport = SubprocessDockerReusableOAuthTransport(
        process_runner=runner,
        monotonic_clock=clock,
    )
    source = bytearray(b"synthetic-claude-refresh-token-deadline")

    with pytest.raises(OfficialOAuthDockerTransportFailed) as raised:
        transport.materialize_claude_refresh_token(
            plan=_plan(AgentProvider.CLAUDE_CODE),
            refresh_token=source,
            granted_scopes=CLAUDE_SUBSCRIPTION_SCOPES,
            timeout_seconds=30.0,
        )

    assert raised.value.kind is OfficialOAuthDockerFailureKind.OFFICIAL_LOGIN_COMPLETION_FAILED
    assert (
        raised.value.operator_diagnostic_kind
        is OfficialOAuthOperatorDiagnosticKind.PROVIDER_COMPLETION_TIMEOUT_OR_TRANSPORT_FAILED
    )
    assert source == bytearray()
    assert [session.role for session in sessions] == ["prepare", "provider", "stop"]
    assert sessions[1].wait_deadline == 128.0
    assert sessions[1].termination_deadline == 128.25
    assert sessions[2].created_at == 128.25
    assert sessions[2].wait_deadline == 129.75


def test_early_provider_failure_cannot_borrow_unused_cleanup_tail(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Clock:
        value = 100.0

        def __call__(self) -> float:
            return self.value

    class Session:
        def __init__(self, role: str, clock: Clock) -> None:
            self.role = role
            self.clock = clock
            self.created_at = clock()
            self.wait_deadline: float | None = None
            self.termination_deadline: float | None = None

        def write_bounded_input(
            self,
            _value: bytes | bytearray,
            _deadline: float,
        ) -> None:
            assert self.role == "provider"

        def close_input(self) -> None:
            pass

        def wait(self, deadline: float) -> None:
            self.wait_deadline = deadline
            if self.role == "provider":
                self.clock.value = 110.0
                raise OSError("synthetic early provider transport failure")

        def take_capture(self) -> DockerOAuthProcessCapture:
            return _capture()

        def terminate_and_reap(self, deadline: float) -> bool:
            assert self.role == "provider"
            self.termination_deadline = deadline
            self.clock.value = deadline
            return True

    clock = Clock()
    sessions: list[Session] = []

    def session_factory(**_kwargs: object) -> Session:
        role = ("prepare", "provider", "stop")[len(sessions)]
        session = Session(role, clock)
        sessions.append(session)
        return session

    monkeypatch.setattr(oauth_module, "_BoundedDockerExecSession", session_factory)
    runner = SubprocessDockerOAuthProcessRunner(monotonic_clock=clock)
    transport = SubprocessDockerReusableOAuthTransport(
        process_runner=runner,
        monotonic_clock=clock,
    )
    source = bytearray(b"synthetic-claude-refresh-token-early-failure")

    with pytest.raises(OfficialOAuthDockerTransportFailed) as raised:
        transport.materialize_claude_refresh_token(
            plan=_plan(AgentProvider.CLAUDE_CODE),
            refresh_token=source,
            granted_scopes=CLAUDE_SUBSCRIPTION_SCOPES,
            timeout_seconds=30.0,
        )

    assert (
        raised.value.operator_diagnostic_kind
        is OfficialOAuthOperatorDiagnosticKind.PROVIDER_COMPLETION_TIMEOUT_OR_TRANSPORT_FAILED
    )
    assert source == bytearray()
    assert [session.role for session in sessions] == ["prepare", "provider", "stop"]
    assert sessions[1].wait_deadline == 128.0
    assert sessions[1].termination_deadline == 110.25
    assert sessions[2].created_at == 110.25
    assert sessions[2].wait_deadline == 111.75


def test_unreaped_provider_host_exec_prevents_overlapping_stop_exec(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Clock:
        value = 100.0

        def __call__(self) -> float:
            return self.value

    class Session:
        def __init__(self, role: str, clock: Clock) -> None:
            self.role = role
            self.clock = clock
            self.termination_deadline: float | None = None

        def write_bounded_input(
            self,
            _value: bytes | bytearray,
            _deadline: float,
        ) -> None:
            assert self.role == "provider"

        def close_input(self) -> None:
            pass

        def wait(self, deadline: float) -> None:
            if self.role == "provider":
                self.clock.value = deadline
                raise TimeoutError("synthetic provider work deadline")

        def take_capture(self) -> DockerOAuthProcessCapture:
            return _capture()

        def terminate_and_reap(self, deadline: float) -> bool:
            assert self.role == "provider"
            self.termination_deadline = deadline
            self.clock.value = deadline
            return False

    clock = Clock()
    sessions: list[Session] = []

    def session_factory(**_kwargs: object) -> Session:
        role = ("prepare", "provider", "stop")[len(sessions)]
        session = Session(role, clock)
        sessions.append(session)
        return session

    monkeypatch.setattr(oauth_module, "_BoundedDockerExecSession", session_factory)
    runner = SubprocessDockerOAuthProcessRunner(monotonic_clock=clock)
    transport = SubprocessDockerReusableOAuthTransport(
        process_runner=runner,
        monotonic_clock=clock,
    )
    source = bytearray(b"synthetic-claude-refresh-token-unreaped")

    with pytest.raises(OfficialOAuthDockerTransportFailed) as raised:
        transport.materialize_claude_refresh_token(
            plan=_plan(AgentProvider.CLAUDE_CODE),
            refresh_token=source,
            granted_scopes=CLAUDE_SUBSCRIPTION_SCOPES,
            timeout_seconds=30.0,
        )

    assert (
        raised.value.operator_diagnostic_kind
        is OfficialOAuthOperatorDiagnosticKind.POST_LOGIN_PROCESS_QUIESCENCE_FAILED
    )
    assert source == bytearray()
    assert [session.role for session in sessions] == ["prepare", "provider"]
    assert sessions[1].termination_deadline == 128.25


def test_codex_unreaped_provider_host_exec_is_quiescence_failure_without_stop() -> None:
    runner = _FakeReusableOAuthRunner(
        scanner_values=(b"synthetic-unused-token",),
        exported_payload=b"unused",
    )

    def fail_unreaped_provider(**_kwargs) -> DockerOAuthProcessCapture:
        runner.calls.append("materialize_codex")
        raise oauth_module._DockerExecHostProcessReapUnproven()

    runner.materialize_codex_auth_json = fail_unreaped_provider  # type: ignore[method-assign]
    transport = SubprocessDockerReusableOAuthTransport(
        process_runner=runner,
        monotonic_clock=lambda: 100.0,
    )
    source = _codex_auth_json("unreaped-provider-")

    with pytest.raises(OfficialOAuthDockerTransportFailed) as raised:
        transport.materialize_codex_auth_json(
            plan=_plan(AgentProvider.CODEX),
            auth_json=source,
            timeout_seconds=30.0,
        )

    assert raised.value.kind is OfficialOAuthDockerFailureKind.OFFICIAL_LOGIN_COMPLETION_FAILED
    assert (
        raised.value.operator_diagnostic_kind
        is OfficialOAuthOperatorDiagnosticKind.POST_LOGIN_PROCESS_QUIESCENCE_FAILED
    )
    assert runner.calls == ["prepare", "materialize_codex"]
    assert source == bytearray()


def test_codex_unreaped_stop_host_exec_is_quiescence_failure() -> None:
    runner = _FakeReusableOAuthRunner(
        scanner_values=(b"synthetic-unused-token",),
        exported_payload=b"unused",
    )

    def fail_unreaped_stop(**_kwargs) -> DockerOAuthProcessCapture:
        runner.calls.append("stop")
        raise oauth_module._DockerExecHostProcessReapUnproven()

    runner.stop_reusable_provider_processes = fail_unreaped_stop  # type: ignore[method-assign]
    transport = SubprocessDockerReusableOAuthTransport(
        process_runner=runner,
        monotonic_clock=lambda: 100.0,
    )
    source = _codex_auth_json("unreaped-stop-")

    with pytest.raises(OfficialOAuthDockerTransportFailed) as raised:
        transport.materialize_codex_auth_json(
            plan=_plan(AgentProvider.CODEX),
            auth_json=source,
            timeout_seconds=30.0,
        )

    assert raised.value.kind is OfficialOAuthDockerFailureKind.OFFICIAL_LOGIN_COMPLETION_FAILED
    assert (
        raised.value.operator_diagnostic_kind
        is OfficialOAuthOperatorDiagnosticKind.POST_LOGIN_PROCESS_QUIESCENCE_FAILED
    )
    assert runner.calls == ["prepare", "materialize_codex", "stop"]
    assert source == bytearray()


def test_stop_timeout_keeps_its_final_host_exec_reap_slice(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Clock:
        value = 100.0

        def __call__(self) -> float:
            return self.value

    class Session:
        def __init__(self, role: str, clock: Clock) -> None:
            self.role = role
            self.clock = clock
            self.wait_deadline: float | None = None
            self.termination_deadline: float | None = None

        def write_bounded_input(
            self,
            _value: bytes | bytearray,
            _deadline: float,
        ) -> None:
            assert self.role == "provider"

        def close_input(self) -> None:
            pass

        def wait(self, deadline: float) -> None:
            self.wait_deadline = deadline
            if self.role == "stop":
                self.clock.value = deadline
                raise TimeoutError("synthetic stop deadline")

        def take_capture(self) -> DockerOAuthProcessCapture:
            return _capture()

        def terminate_and_reap(self, deadline: float) -> bool:
            assert self.role == "stop"
            self.termination_deadline = deadline
            self.clock.value = deadline
            return True

    clock = Clock()
    sessions: list[Session] = []

    def session_factory(**_kwargs: object) -> Session:
        role = ("prepare", "provider", "stop")[len(sessions)]
        session = Session(role, clock)
        sessions.append(session)
        return session

    monkeypatch.setattr(oauth_module, "_BoundedDockerExecSession", session_factory)
    runner = SubprocessDockerOAuthProcessRunner(monotonic_clock=clock)
    transport = SubprocessDockerReusableOAuthTransport(
        process_runner=runner,
        monotonic_clock=clock,
    )
    source = bytearray(b"synthetic-claude-refresh-token-stop-timeout")

    with pytest.raises(OfficialOAuthDockerTransportFailed) as raised:
        transport.materialize_claude_refresh_token(
            plan=_plan(AgentProvider.CLAUDE_CODE),
            refresh_token=source,
            granted_scopes=CLAUDE_SUBSCRIPTION_SCOPES,
            timeout_seconds=30.0,
        )

    assert (
        raised.value.operator_diagnostic_kind
        is OfficialOAuthOperatorDiagnosticKind.POST_LOGIN_PROCESS_QUIESCENCE_FAILED
    )
    assert source == bytearray()
    assert [session.role for session in sessions] == ["prepare", "provider", "stop"]
    assert sessions[2].wait_deadline == 101.5
    assert sessions[2].termination_deadline == 101.75


def test_bounded_docker_session_reports_an_unreaped_killed_host_exec(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Process:
        def __init__(self, stdin, stdout, stderr) -> None:
            self.pid = 12345
            self.stdin = stdin
            self.stdout = stdout
            self.stderr = stderr
            self.returncode = None
            self.kill_called = False

        def poll(self) -> None:
            return None

        def kill(self) -> None:
            self.kill_called = True

        def wait(self, *, timeout: float) -> None:
            raise subprocess.TimeoutExpired("synthetic-docker-exec", timeout)

    with (
        open("/dev/null", "wb") as stdin,
        open("/dev/null", "rb") as stdout,
        open("/dev/null", "rb") as stderr,
    ):
        process = Process(stdin, stdout, stderr)
        monkeypatch.setattr(oauth_module.os, "killpg", lambda *_arguments: None)
        session = oauth_module._BoundedDockerExecSession(
            arguments=("synthetic-docker",),
            process_factory=lambda *_arguments, **_kwargs: process,
            host_environment={},
            monotonic_clock=lambda: 100.0,
            construction_reap_deadline=101.0,
        )

        assert session.terminate_and_reap(101.0) is False
        assert process.kill_called is True


@pytest.mark.parametrize("wait_reaps", (True, False))
def test_bounded_docker_session_construction_owns_post_spawn_reaping(
    monkeypatch: pytest.MonkeyPatch,
    wait_reaps: bool,
) -> None:
    class Process:
        def __init__(self, stdout, stderr) -> None:
            self.pid = 12345
            self.stdin = None
            self.stdout = stdout
            self.stderr = stderr
            self.returncode = None
            self.kill_called = False
            self.wait_called = False

        def poll(self) -> int | None:
            return self.returncode

        def kill(self) -> None:
            self.kill_called = True

        def wait(self, *, timeout: float) -> int:
            self.wait_called = True
            if not wait_reaps:
                raise subprocess.TimeoutExpired("synthetic-docker-exec", timeout)
            self.returncode = -9
            return self.returncode

    with (
        open("/dev/null", "rb") as stdout,
        open("/dev/null", "rb") as stderr,
    ):
        process = Process(stdout, stderr)
        monkeypatch.setattr(oauth_module.os, "killpg", lambda *_arguments: None)
        expected_exception = (
            OfficialOAuthDockerTransportFailed
            if wait_reaps
            else oauth_module._DockerExecHostProcessReapUnproven
        )

        with pytest.raises(expected_exception):
            oauth_module._BoundedDockerExecSession(
                arguments=("synthetic-docker",),
                process_factory=lambda *_arguments, **_kwargs: process,
                host_environment={},
                monotonic_clock=lambda: 100.0,
                construction_reap_deadline=101.0,
            )

        assert process.kill_called is True
        assert process.wait_called is True
        assert process.stdout.closed is True
        assert process.stderr.closed is True


def test_subprocess_runner_writes_only_to_docker_stdin_and_clears_no_caller_state() -> None:
    payload = _codex_auth_json("0001")
    exact = bytes(payload)
    sessions: list[_FakeDockerExecSession] = []

    runner = SubprocessDockerOAuthProcessRunner(monotonic_clock=lambda: 100.0)
    runner._session_factory = lambda **kwargs: _recording_session(  # type: ignore[attr-defined]
        sessions,
        **kwargs,
    )
    request = oauth_module._ReusableOAuthDockerRequest(
        plan=_plan(AgentProvider.CODEX),
        absolute_work_deadline_monotonic=130.0,
    )

    capture = runner.materialize_codex_auth_json(
        docker_executable=DOCKER,
        request=request,
        auth_json=payload,
    )

    assert payload == exact
    assert capture.returncode == 0
    assert len(sessions) == 1
    session = sessions[0]
    assert session.bounded_writes == [exact]
    assert session.input_closed is True
    assert session.host_environment == {
        "DOCKER_CONFIG": "/nonexistent/agent-memory-lab-docker-config",
        "HOME": "/nonexistent/agent-memory-lab-home",
        "LANG": "C",
        "LC_ALL": "C",
        "PATH": session.host_environment["PATH"],
    }
    flattened = "\0".join(session.arguments)
    assert exact.decode("utf-8") not in flattened
    assert "synthetic-refresh-token-000001" not in flattened


def _plan(provider: AgentProvider):
    target = _target(provider)
    identity = target.gateway_identity
    return build_provider_credential_plan(
        identity=identity,
        target=target,
        profile_contract_id=f"{provider.value}-project-oauth-v1",
        profile_content_sha256="a" * 64,
        requested_scopes=(
            CLAUDE_SUBSCRIPTION_SCOPES
            if provider is AgentProvider.CLAUDE_CODE
            else ("openid", "profile")
        ),
        bootstrap_method=CredentialBootstrapMethod.APPROVED_PROJECT_OAUTH_SOURCE,
    )


def _target(provider: AgentProvider) -> ContainerCredentialStoreTarget:
    identity = CodingTaskGatewayIdentity(
        identity_id=f"gateway-{provider.value}",
        coding_task_id="task-1",
        provider=provider,
    )
    return ContainerCredentialStoreTarget(
        agent_container_id=CONTAINER_ID,
        gateway_identity=identity,
    )


def _codex_auth_json(generation: str) -> bytearray:
    return bytearray(
        b"{\n"
        b'  "tokens": {'
        + f'"refresh_token":"synthetic-refresh-token-{generation}01",'.encode()
        + b'"id_token":"synthetic-id-token-0000000001",'
        + b'"access_token":"synthetic-access-token-00000001",'
        + b'"account_id":"synthetic-account-01"},\n'
        + b'  "last_refresh": "2026-07-18T00:00:00Z",\n'
        + b'  "OPENAI_API_KEY": null,\n'
        + b'  "auth_mode": "chatgpt"\n'
        + b"}\n"
    )


def _claude_credentials_json(
    *,
    access_token: str,
    refresh_token: str,
    granted_scopes: tuple[str, ...] = CLAUDE_SUBSCRIPTION_SCOPES,
    optional_fields: dict[str, object] | None = None,
    top_level_unknown: dict[str, object] | None = None,
    oauth_unknown: dict[str, object] | None = None,
) -> bytearray:
    oauth = {
        "accessToken": access_token,
        "expiresAt": 1_800_000_000_000,
        "refreshToken": refresh_token,
        "scopes": list(granted_scopes),
        **(optional_fields or {}),
        **(oauth_unknown or {}),
    }
    document = {
        "claudeAiOauth": oauth,
        **(top_level_unknown or {}),
    }
    return bytearray(
        json.dumps(
            document,
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        ).encode()
    )


def _wire(values: tuple[bytes, ...]) -> bytearray:
    result = bytearray(HEADER)
    result.extend(struct.pack(">H", len(values)))
    for value in values:
        result.extend(struct.pack(">I", len(value)))
        result.extend(value)
    return result


def _capture(
    *,
    returncode: int = 0,
    stdout: bytes = b"",
    stderr: bytes = b"",
) -> DockerOAuthProcessCapture:
    return DockerOAuthProcessCapture(
        returncode=returncode,
        stdout=bytearray(stdout),
        stderr=bytearray(stderr),
        process_reaped=True,
    )


class _FakeReusableOAuthRunner:
    def __init__(
        self,
        *,
        scanner_values: tuple[bytes, ...],
        exported_payload: bytes,
        materialization_returncode: int = 0,
        materialization_stderr: bytes = b"",
        export_returncode: int = 0,
        export_exception_type: type[BaseException] | None = None,
        export_failure_kind: OfficialOAuthDockerFailureKind | None = None,
        reject_rotation_scan: bool = False,
        leave_provider_descendant: bool = False,
    ) -> None:
        self.scanner_values = scanner_values
        self.exported_payload = exported_payload
        self.materialization_returncode = materialization_returncode
        self.materialization_stderr = materialization_stderr
        self.export_returncode = export_returncode
        self.export_exception_type = export_exception_type
        self.export_failure_kind = export_failure_kind
        self.reject_rotation_scan = reject_rotation_scan
        self.leave_provider_descendant = leave_provider_descendant
        self.provider_descendant_running = False
        self.calls: list[str] = []
        self.materialized_payload: bytes | None = None
        self.materialized_scopes: tuple[str, ...] | None = None
        self.prepare_capture: DockerOAuthProcessCapture | None = None
        self.materialization_capture: DockerOAuthProcessCapture | None = None
        self.scanner_capture: DockerOAuthProcessCapture | None = None
        self.export_capture: DockerOAuthProcessCapture | None = None
        self.stop_capture: DockerOAuthProcessCapture | None = None
        self.export_request: object | None = None

    def prepare_store(self, **_kwargs) -> DockerOAuthProcessCapture:
        self.calls.append("prepare")
        self.prepare_capture = _capture()
        return self.prepare_capture

    def materialize_codex_auth_json(
        self,
        *,
        auth_json: bytearray,
        **_kwargs,
    ) -> DockerOAuthProcessCapture:
        self.calls.append("materialize_codex")
        self.materialized_payload = bytes(auth_json)
        self.provider_descendant_running = self.leave_provider_descendant
        self.materialization_capture = _capture(
            returncode=self.materialization_returncode,
            stderr=self.materialization_stderr,
        )
        return self.materialization_capture

    def materialize_claude_refresh_token(
        self,
        *,
        refresh_token: bytearray,
        granted_scopes: tuple[str, ...],
        **_kwargs,
    ) -> DockerOAuthProcessCapture:
        self.calls.append("materialize_claude")
        self.materialized_payload = bytes(refresh_token)
        self.materialized_scopes = granted_scopes
        self.provider_descendant_running = self.leave_provider_descendant
        self.materialization_capture = _capture(
            returncode=self.materialization_returncode,
            stderr=self.materialization_stderr,
        )
        return self.materialization_capture

    def read_credentials(self, **_kwargs) -> DockerOAuthProcessCapture:
        if self.reject_rotation_scan:
            raise AssertionError("rotation export must not perform a separate credential scan")
        assert self.provider_descendant_running is False
        self.calls.append("scan")
        self.scanner_capture = _capture(stdout=bytes(_wire(self.scanner_values)))
        return self.scanner_capture

    def stop_reusable_provider_processes(self, **_kwargs) -> DockerOAuthProcessCapture:
        self.calls.append("stop")
        self.provider_descendant_running = False
        self.stop_capture = _capture()
        return self.stop_capture

    def export_rotation_payload(
        self,
        *,
        request: object,
        **_kwargs,
    ) -> DockerOAuthProcessCapture:
        self.calls.append("export")
        self.export_request = request
        if self.export_exception_type is not None:
            raise self.export_exception_type("synthetic-provider-output-must-never-appear")
        if self.export_failure_kind is not None:
            raise OfficialOAuthDockerTransportFailed(self.export_failure_kind)
        self.export_capture = _capture(
            returncode=self.export_returncode,
            stdout=self.exported_payload,
        )
        return self.export_capture


class _FakeDockerExecSession:
    def __init__(
        self,
        *,
        arguments,
        host_environment,
        **_kwargs,
    ) -> None:
        self.arguments = tuple(arguments)
        self.host_environment = dict(host_environment)
        self.bounded_writes: list[bytes] = []
        self.input_closed = False

    def write_bounded_input(
        self,
        value: bytes | bytearray,
        _deadline: float,
    ) -> None:
        self.bounded_writes.append(bytes(value))

    def write(self, value: bytes | bytearray) -> None:
        raise AssertionError(f"blocking write unexpectedly used for {len(value)} input bytes")

    def close_input(self) -> None:
        self.input_closed = True

    def wait(self, _deadline: float) -> None:
        pass

    def take_capture(self) -> DockerOAuthProcessCapture:
        return _capture()

    def terminate_and_reap(self, _deadline: float) -> bool:
        return True


class _NonReadingReusableOAuthRunner:
    def __init__(self, runner: SubprocessDockerOAuthProcessRunner) -> None:
        self._runner = runner
        self.calls: list[str] = []

    def prepare_store(self, **_kwargs) -> DockerOAuthProcessCapture:
        self.calls.append("prepare")
        return _capture()

    def materialize_codex_auth_json(
        self,
        *,
        auth_json: bytearray,
        request,
        **_kwargs,
    ) -> DockerOAuthProcessCapture:
        self.calls.append("materialize_codex")
        return self._runner._run_document_input(  # noqa: SLF001
            arguments=("synthetic-docker",),
            payload=auth_json,
            absolute_deadline=request.absolute_work_deadline_monotonic,
        )

    def materialize_claude_refresh_token(self, **_kwargs) -> DockerOAuthProcessCapture:
        raise AssertionError("unexpected Claude materialization")

    def stop_reusable_provider_processes(self, **_kwargs) -> DockerOAuthProcessCapture:
        self.calls.append("stop")
        return _capture()

    def read_credentials(self, **_kwargs) -> DockerOAuthProcessCapture:
        raise AssertionError("credential scan must not run after an input timeout")

    def export_rotation_payload(self, **_kwargs) -> DockerOAuthProcessCapture:
        raise AssertionError("unexpected rotation export")


def _recording_session(
    sessions: list[_FakeDockerExecSession],
    **kwargs,
) -> _FakeDockerExecSession:
    session = _FakeDockerExecSession(**kwargs)
    sessions.append(session)
    return session


def _consume_secret_read(read) -> tuple[bytes, ...]:
    result: list[bytes] = []
    read.owner.register_and_destroy(lambda values: result.extend(bytes(value) for value in values))
    return tuple(result)


def _clear(value: bytearray) -> None:
    for index in range(len(value)):
        value[index] = 0
    value.clear()
