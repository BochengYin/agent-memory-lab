from __future__ import annotations

import json
import struct
import subprocess
import sys
from dataclasses import replace
from pathlib import PurePosixPath
from urllib.parse import urlencode

import pytest

import agent_memory_lab.implementations.execution.official_oauth as oauth_module
from agent_memory_lab.authentication import (
    AgentProvider,
    CodingTaskGatewayIdentity,
    ContainerCredentialStoreTarget,
    CredentialBootstrapMethod,
    CredentialMaterializerReadinessRequest,
    CredentialMaterializerUnavailable,
    CredentialSecretGeneration,
    CredentialSecretRegistrar,
    OfficialOAuthCredentialMaterializer,
    OfficialOAuthMaterializationContract,
    PreRelayTransientSecretRegistrar,
    SecretRegistrationFailed,
    build_provider_credential_plan,
    credential_registration_context_sha256,
    parse_claude_authorization_url,
)
from agent_memory_lab.authentication.official_oauth import (
    BoundedCredentialSecretRead,
    CredentialRotationObservationPoint,
    DockerOfficialOAuthRequest,
    OAuthBootstrapInteractionUnavailable,
    OfficialOAuthBootstrapOperation,
)
from agent_memory_lab.implementations.execution.official_oauth import (
    _CREDENTIAL_SCANNER_SCRIPT,
    _PREPARE_STORE_SCRIPT,
    OAUTH_CREDENTIAL_STORE_ROOT_CAPABILITIES,
    DockerCredentialRotationRegistrar,
    DockerOAuthProcessCapture,
    DockerOfficialOAuthBootstrapExecutor,
    OfficialOAuthDockerFailureKind,
    OfficialOAuthDockerTransportFailed,
    OfficialOAuthOperatorDiagnosticKind,
    SubprocessDockerOAuthProcessRunner,
    SubprocessDockerOfficialOAuthTransport,
    _extract_claude_authorization_url,
    build_official_login_docker_arguments,
)
from agent_memory_lab.run_records.secret_filtering import (
    RejectingExactValueRunRecordSecretFilter,
)

CLAUDE_PROFILE_ID = "claude-official-oauth-v1"
CODEX_PROFILE_ID = "codex-app-server-device-code-v1"
CODEX_EXECUTABLE = PurePosixPath(
    "/usr/local/lib/node_modules/@openai/codex/node_modules/@openai/"
    "codex-linux-arm64/vendor/aarch64-unknown-linux-musl/bin/codex"
)
CLAUDE_SUBSCRIPTION_CLIENT_ID = "9d1c250a-e61b-44d9-88ed-5944d1962f5e"
CLAUDE_SUBSCRIPTION_REDIRECT_URI = "https://platform.claude.com/oauth/code/callback"
CLAUDE_SUBSCRIPTION_SCOPES = (
    "org:create_api_key",
    "user:file_upload",
    "user:inference",
    "user:mcp_servers",
    "user:profile",
    "user:sessions:claude_code",
)


def test_official_oauth_docker_failure_accepts_only_one_closed_enum() -> None:
    sensitive_provider_text = "synthetic-provider-output-must-never-appear"

    with pytest.raises(TypeError):
        OfficialOAuthDockerTransportFailed(sensitive_provider_text)

    error = OfficialOAuthDockerTransportFailed(
        OfficialOAuthDockerFailureKind.CREDENTIAL_SCAN_FAILED
    )

    assert error.kind is OfficialOAuthDockerFailureKind.CREDENTIAL_SCAN_FAILED
    assert str(error) == "official_oauth_docker_credential_scan_failed"
    assert sensitive_provider_text not in str(error)


@pytest.mark.parametrize("exception_type", (TimeoutError, OSError))
@pytest.mark.parametrize(
    ("failed_phase", "expected_kind"),
    (
        (
            "prepare",
            OfficialOAuthDockerFailureKind.CREDENTIAL_STORE_PREPARATION_FAILED,
        ),
        (
            "login",
            OfficialOAuthDockerFailureKind.OFFICIAL_LOGIN_COMPLETION_FAILED,
        ),
        ("scan", OfficialOAuthDockerFailureKind.CREDENTIAL_SCAN_FAILED),
    ),
)
def test_bootstrap_maps_system_failures_at_the_exact_transport_phase(
    exception_type: type[BaseException],
    failed_phase: str,
    expected_kind: OfficialOAuthDockerFailureKind,
) -> None:
    contract = _claude_contract()
    plan, registrar, _filter = _plan_and_registrar(contract)
    request = DockerOfficialOAuthRequest.for_contract(
        contract=contract,
        target=plan.target,
        operation=OfficialOAuthBootstrapOperation.INITIAL_BOOTSTRAP,
        absolute_work_deadline_monotonic=100.0,
    )
    transport = SubprocessDockerOfficialOAuthTransport(
        process_runner=_PhaseFailingDockerOAuthRunner(
            failed_phase=failed_phase,
            exception_type=exception_type,
        )
    )

    with pytest.raises(OfficialOAuthDockerTransportFailed) as raised:
        transport.bootstrap(
            request=request,
            interaction=_TrackingInteraction(),
            transient_secret_registrar=registrar.pre_relay_transient_registrar(),
        )

    assert raised.value.kind is expected_kind
    assert str(raised.value) == f"official_oauth_docker_{expected_kind.value}"


def test_bootstrap_distinguishes_credential_scanner_process_nonzero() -> None:
    contract = _claude_contract()
    plan, registrar, _filter = _plan_and_registrar(contract)
    request = DockerOfficialOAuthRequest.for_contract(
        contract=contract,
        target=plan.target,
        operation=OfficialOAuthBootstrapOperation.INITIAL_BOOTSTRAP,
        absolute_work_deadline_monotonic=100.0,
    )
    scanner = DockerOAuthProcessCapture(
        returncode=79,
        stdout=bytearray(),
        stderr=bytearray(),
        process_reaped=True,
    )
    transport = SubprocessDockerOfficialOAuthTransport(
        process_runner=_CredentialScanDiagnosticRunner(scanner=scanner)
    )

    with pytest.raises(OfficialOAuthDockerTransportFailed) as raised:
        transport.bootstrap(
            request=request,
            interaction=_TrackingInteraction(),
            transient_secret_registrar=registrar.pre_relay_transient_registrar(),
        )

    assert raised.value.kind is OfficialOAuthDockerFailureKind.CREDENTIAL_SCAN_FAILED
    assert (
        raised.value.operator_diagnostic_kind
        is OfficialOAuthOperatorDiagnosticKind.CREDENTIAL_SCANNER_PROCESS_NONZERO
    )
    assert scanner.stdout == bytearray()
    assert scanner.stderr == bytearray()


def test_bootstrap_distinguishes_login_capture_retained_output_overlap() -> None:
    contract = _claude_contract()
    plan, registrar, _filter = _plan_and_registrar(contract)
    request = DockerOfficialOAuthRequest.for_contract(
        contract=contract,
        target=plan.target,
        operation=OfficialOAuthBootstrapOperation.INITIAL_BOOTSTRAP,
        absolute_work_deadline_monotonic=100.0,
    )
    retained_value = b"synthetic-public-client-id"
    scanner = DockerOAuthProcessCapture(
        returncode=0,
        stdout=bytearray(_secret_wire((retained_value,))),
        stderr=bytearray(),
        process_reaped=True,
    )
    runner = _CredentialScanDiagnosticRunner(
        scanner=scanner,
        login_stdout=(b"https://claude.ai/oauth/authorize?client_id=" + retained_value),
    )
    transport = SubprocessDockerOfficialOAuthTransport(process_runner=runner)

    with pytest.raises(OfficialOAuthDockerTransportFailed) as raised:
        transport.bootstrap(
            request=request,
            interaction=_TrackingInteraction(),
            transient_secret_registrar=registrar.pre_relay_transient_registrar(),
        )

    assert raised.value.kind is OfficialOAuthDockerFailureKind.CREDENTIAL_SCAN_FAILED
    assert (
        raised.value.operator_diagnostic_kind
        is OfficialOAuthOperatorDiagnosticKind.LOGIN_CAPTURE_RETAINED_OUTPUT_OVERLAP
    )
    assert retained_value.decode() not in repr(raised.value)
    assert scanner.stdout == bytearray()
    assert runner.login.stdout == bytearray()


def test_credential_scanner_rejects_invocation_with_one_fixed_silent_exit_class() -> None:
    completed = subprocess.run(
        [sys.executable, "-I", "-c", _CREDENTIAL_SCANNER_SCRIPT],
        check=False,
        capture_output=True,
        timeout=5.0,
    )

    assert completed.returncode == 70
    assert completed.stdout == b""
    assert completed.stderr == b""


@pytest.mark.parametrize(
    ("returncode", "expected_diagnostic"),
    (
        (
            70,
            OfficialOAuthOperatorDiagnosticKind.CREDENTIAL_SCANNER_INVOCATION_OR_ENVIRONMENT_REJECTED,
        ),
        (
            71,
            OfficialOAuthOperatorDiagnosticKind.CREDENTIAL_SCANNER_DIRECTORY_METADATA_REJECTED,
        ),
        (
            72,
            OfficialOAuthOperatorDiagnosticKind.CREDENTIAL_SCANNER_FILE_METADATA_OR_STABILITY_REJECTED,
        ),
        (
            73,
            OfficialOAuthOperatorDiagnosticKind.CREDENTIAL_SCANNER_JSON_REJECTED,
        ),
        (
            74,
            OfficialOAuthOperatorDiagnosticKind.CREDENTIAL_SCANNER_PROVIDER_SEMANTICS_REJECTED,
        ),
    ),
)
def test_bootstrap_maps_fixed_scanner_exit_classes_without_provider_output(
    returncode: int,
    expected_diagnostic: OfficialOAuthOperatorDiagnosticKind,
) -> None:
    scanner = DockerOAuthProcessCapture(
        returncode=returncode,
        stdout=bytearray(),
        stderr=bytearray(),
        process_reaped=True,
    )

    error = _capture_credential_scan_failure(_CredentialScanDiagnosticRunner(scanner=scanner))

    assert error.kind is OfficialOAuthDockerFailureKind.CREDENTIAL_SCAN_FAILED
    assert error.operator_diagnostic_kind is expected_diagnostic
    assert scanner.stdout == bytearray()
    assert scanner.stderr == bytearray()


@pytest.mark.parametrize("exception_type", (TimeoutError, OSError))
def test_bootstrap_distinguishes_credential_scanner_timeout_or_transport(
    exception_type: type[BaseException],
) -> None:
    sensitive_exception_text = "synthetic-provider-output-must-never-appear"
    scanner = DockerOAuthProcessCapture(
        returncode=0,
        stdout=bytearray(),
        stderr=bytearray(),
        process_reaped=True,
    )

    error = _capture_credential_scan_failure(
        _CredentialScanDiagnosticRunner(
            scanner=scanner,
            scan_error=exception_type(sensitive_exception_text),
        )
    )

    assert (
        error.operator_diagnostic_kind
        is OfficialOAuthOperatorDiagnosticKind.CREDENTIAL_SCANNER_TIMEOUT_OR_TRANSPORT_FAILED
    )
    assert sensitive_exception_text not in repr(error)


def test_bootstrap_distinguishes_credential_scanner_stderr_without_retaining_it() -> None:
    sensitive_stderr = b"synthetic-provider-stderr-must-never-appear"
    scanner = DockerOAuthProcessCapture(
        returncode=0,
        stdout=bytearray(),
        stderr=bytearray(sensitive_stderr),
        process_reaped=True,
    )

    error = _capture_credential_scan_failure(_CredentialScanDiagnosticRunner(scanner=scanner))

    assert (
        error.operator_diagnostic_kind
        is OfficialOAuthOperatorDiagnosticKind.CREDENTIAL_SCANNER_STDERR_PRESENT
    )
    assert sensitive_stderr.decode() not in repr(error)
    assert scanner.stderr == bytearray()


def test_bootstrap_distinguishes_credential_scanner_wire_shape_rejection() -> None:
    sensitive_invalid_wire = b"synthetic-invalid-wire-must-never-appear"
    scanner = DockerOAuthProcessCapture(
        returncode=0,
        stdout=bytearray(sensitive_invalid_wire),
        stderr=bytearray(),
        process_reaped=True,
    )

    error = _capture_credential_scan_failure(_CredentialScanDiagnosticRunner(scanner=scanner))

    assert (
        error.operator_diagnostic_kind
        is OfficialOAuthOperatorDiagnosticKind.CREDENTIAL_SCANNER_WIRE_SHAPE_REJECTED
    )
    assert sensitive_invalid_wire.decode() not in repr(error)
    assert scanner.stdout == bytearray()


@pytest.mark.parametrize(
    ("failed_phase", "observed_kind", "expected_kind"),
    (
        (
            "prepare",
            OfficialOAuthDockerFailureKind.CREDENTIAL_SCAN_FAILED,
            OfficialOAuthDockerFailureKind.CREDENTIAL_STORE_PREPARATION_FAILED,
        ),
        (
            "prepare",
            OfficialOAuthDockerFailureKind.CREDENTIAL_CAPTURE_FAILED,
            OfficialOAuthDockerFailureKind.CREDENTIAL_STORE_PREPARATION_FAILED,
        ),
        (
            "login",
            OfficialOAuthDockerFailureKind.CREDENTIAL_CAPTURE_FAILED,
            OfficialOAuthDockerFailureKind.OFFICIAL_LOGIN_COMPLETION_FAILED,
        ),
        (
            "scan",
            OfficialOAuthDockerFailureKind.AUTHORIZATION_CHALLENGE_UNAVAILABLE,
            OfficialOAuthDockerFailureKind.CREDENTIAL_SCAN_FAILED,
        ),
    ),
)
def test_bootstrap_rejects_failure_kinds_that_are_impossible_for_the_current_phase(
    failed_phase: str,
    observed_kind: OfficialOAuthDockerFailureKind,
    expected_kind: OfficialOAuthDockerFailureKind,
) -> None:
    contract = _claude_contract()
    plan, registrar, _filter = _plan_and_registrar(contract)
    request = DockerOfficialOAuthRequest.for_contract(
        contract=contract,
        target=plan.target,
        operation=OfficialOAuthBootstrapOperation.INITIAL_BOOTSTRAP,
        absolute_work_deadline_monotonic=100.0,
    )
    transport = SubprocessDockerOfficialOAuthTransport(
        process_runner=_KindFailingDockerOAuthRunner(
            failed_phase=failed_phase,
            failure_kind=observed_kind,
        )
    )

    with pytest.raises(OfficialOAuthDockerTransportFailed) as raised:
        transport.bootstrap(
            request=request,
            interaction=_TrackingInteraction(),
            transient_secret_registrar=registrar.pre_relay_transient_registrar(),
        )

    assert raised.value.kind is expected_kind


def test_login_phase_preserves_only_its_narrow_challenge_subkind() -> None:
    contract = _claude_contract()
    plan, registrar, _filter = _plan_and_registrar(contract)
    request = DockerOfficialOAuthRequest.for_contract(
        contract=contract,
        target=plan.target,
        operation=OfficialOAuthBootstrapOperation.INITIAL_BOOTSTRAP,
        absolute_work_deadline_monotonic=100.0,
    )
    transport = SubprocessDockerOfficialOAuthTransport(
        process_runner=_KindFailingDockerOAuthRunner(
            failed_phase="login",
            failure_kind=(OfficialOAuthDockerFailureKind.AUTHORIZATION_CHALLENGE_UNAVAILABLE),
        )
    )

    with pytest.raises(OfficialOAuthDockerTransportFailed) as raised:
        transport.bootstrap(
            request=request,
            interaction=_TrackingInteraction(),
            transient_secret_registrar=registrar.pre_relay_transient_registrar(),
        )

    assert raised.value.kind is OfficialOAuthDockerFailureKind.AUTHORIZATION_CHALLENGE_UNAVAILABLE


def _claude_authorization_url(
    *,
    client_id: str = CLAUDE_SUBSCRIPTION_CLIENT_ID,
    redirect_uri: str = CLAUDE_SUBSCRIPTION_REDIRECT_URI,
    scopes: tuple[str, ...] = CLAUDE_SUBSCRIPTION_SCOPES,
    extra_query: tuple[tuple[str, str], ...] = (),
) -> str:
    query = (
        ("code", "true"),
        ("client_id", client_id),
        ("response_type", "code"),
        ("redirect_uri", redirect_uri),
        ("scope", " ".join(scopes)),
        ("code_challenge", "challenge-value-123456789-abcdefghijklmnopqrstu"),
        ("code_challenge_method", "S256"),
        ("state", "state-value-123456789-abcdefghijklmnopqrstuvwxyz"),
        *extra_query,
    )
    return "https://claude.com/cai/oauth/authorize?" + urlencode(query)


@pytest.mark.parametrize(
    "authorization_url",
    (
        _claude_authorization_url(client_id="unadmitted-client"),
        _claude_authorization_url(redirect_uri="https://attacker.example/callback"),
        _claude_authorization_url(scopes=CLAUDE_SUBSCRIPTION_SCOPES[1:]),
        _claude_authorization_url(scopes=(*CLAUDE_SUBSCRIPTION_SCOPES, "user:write")),
        _claude_authorization_url(
            extra_query=(("state", "state-value-123456789-abcdefghijklmnopqrstuvwxyz"),)
        ),
        _claude_authorization_url(extra_query=(("unknown", "value"),)),
    ),
)
def test_claude_authorization_url_rejects_query_contract_drift_before_browser_relay(
    authorization_url: str,
) -> None:
    with pytest.raises(OfficialOAuthDockerTransportFailed) as raised:
        _extract_claude_authorization_url(
            bytearray(f"Open {authorization_url} \n".encode("ascii")),
            bytearray(),
        )
    assert raised.value.kind is OfficialOAuthDockerFailureKind.AUTHORIZATION_CHALLENGE_UNAVAILABLE
    assert str(raised.value) == ("official_oauth_docker_authorization_challenge_unavailable")


def test_claude_authorization_url_accepts_the_exact_subscription_query_contract() -> None:
    authorization_url = _claude_authorization_url()
    parsed = _extract_claude_authorization_url(
        bytearray(f"Open {authorization_url} \n".encode("ascii")),
        bytearray(),
    )

    assert parsed is not None
    try:
        assert parsed.authorization_url == authorization_url
        assert parsed.state not in repr(parsed)
        assert "challenge-value" not in repr(parsed)
    finally:
        parsed.destroy()
    assert parsed.transient_secret_owner.destroyed is True


def test_official_oauth_contracts_pin_exact_provider_argv_and_content_hash() -> None:
    claude = _claude_contract()
    codex = _codex_contract()

    assert claude.credential_document_contract == (
        ("top_level_required", ("claudeAiOauth",)),
        ("top_level_unknown_fields", ("accepted_bounded",)),
        (
            "claudeAiOauth_required",
            ("accessToken", "expiresAt", "refreshToken", "scopes"),
        ),
        (
            "claudeAiOauth_scopes_value_kind",
            ("nonempty_list_of_nonempty_strings",),
        ),
        (
            "claudeAiOauth_scopes_relation_to_requested_scopes",
            ("provider_observed_not_required_equal",),
        ),
        (
            "claudeAiOauth_optional",
            ("clientId", "rateLimitTier", "subscriptionType"),
        ),
        (
            "claudeAiOauth_optional_value_kind",
            ("omitted", "null", "bounded_nonempty_ascii_string"),
        ),
        (
            "claudeAiOauth_optional_null_semantics",
            ("sanitized_absent", "preserve_original_structure"),
        ),
        (
            "claudeAiOauth_optional_secret_registration",
            ("known_observational_metadata_excluded",),
        ),
        ("claudeAiOauth_unknown_fields", ("accepted_bounded",)),
        (
            "unknown_string_leaves",
            ("nonempty_utf8_registered_as_secret",),
        ),
        ("unknown_string_maximum_utf8_bytes", ("16384",)),
        ("unknown_field_maximum_traversal_depth", ("8",)),
        ("unknown_field_maximum_traversed_values", ("256",)),
        ("secret_registration_maximum_unique_values", ("8",)),
    )
    assert claude.official_cli_arguments == (
        "claude",
        "auth",
        "login",
        "--claudeai",
    )
    assert claude.container_credential_root == PurePosixPath("/credential-store/.claude")
    assert codex.official_cli_arguments == (
        str(CODEX_EXECUTABLE),
        "app-server",
        "--stdio",
    )
    assert codex.codex_device_verification_url == "https://auth.openai.com/codex/device"
    assert claude.profile_content_sha256 == (
        "8fe51dba4c9830d36708aca100e55e44ce4ddb5c3a084ea85ce1e9e10cbfaf38"
    )
    assert claude.profile_content_sha256 != (
        "277d1a62192009e948ae91f0bc65e1e8c40f53cedf31107bac5f02809ec36cb9"
    )
    assert codex.profile_content_sha256 == (
        "b37f914980952c1e4e82dd522d7ed8642d3f98251232d7891c58572a3bc7ac99"
    )
    assert claude.profile_content_sha256 != codex.profile_content_sha256


@pytest.mark.parametrize("optional_value", (None, "synthetic-observational-metadata"))
def test_claude_reusable_snapshot_excludes_known_optional_metadata_from_secrets(
    optional_value: object,
) -> None:
    document = {
        "claudeAiOauth": {
            "accessToken": "synthetic-access-token-required",
            "refreshToken": "synthetic-refresh-token-required",
            "expiresAt": 4_102_444_800_000,
            "scopes": list(CLAUDE_SUBSCRIPTION_SCOPES),
            "clientId": optional_value,
            "rateLimitTier": optional_value,
            "subscriptionType": optional_value,
            "unknownProviderField": "synthetic-unknown-secret",
        }
    }
    snapshot = bytearray(json.dumps(document, allow_nan=False, separators=(",", ":")).encode())

    values, writeback, granted_scopes = oauth_module._parse_reusable_oauth_snapshot(
        provider=AgentProvider.CLAUDE_CODE,
        snapshot=snapshot,
    )
    try:
        assert {bytes(value) for value in values} == {
            b"synthetic-access-token-required",
            b"synthetic-refresh-token-required",
            b"synthetic-unknown-secret",
        }
        assert bytes(writeback) == b"synthetic-refresh-token-required"
        assert granted_scopes == CLAUDE_SUBSCRIPTION_SCOPES
    finally:
        for value in values:
            value.clear()
        writeback.clear()
        snapshot.clear()


def test_claude_reusable_snapshot_accepts_provider_observed_nonempty_scopes() -> None:
    document = {
        "claudeAiOauth": {
            "accessToken": "synthetic-access-token-required",
            "refreshToken": "synthetic-refresh-token-required",
            "expiresAt": 4_102_444_800_000,
            "scopes": ["user:inference"],
        }
    }
    snapshot = bytearray(json.dumps(document, allow_nan=False, separators=(",", ":")).encode())

    values, writeback, granted_scopes = oauth_module._parse_reusable_oauth_snapshot(
        provider=AgentProvider.CLAUDE_CODE,
        snapshot=snapshot,
    )
    try:
        assert tuple(bytes(value) for value in values) == (
            b"synthetic-access-token-required",
            b"synthetic-refresh-token-required",
        )
        assert bytes(writeback) == b"synthetic-refresh-token-required"
        assert granted_scopes == ("user:inference",)
    finally:
        for value in values:
            value.clear()
        writeback.clear()
        snapshot.clear()


@pytest.mark.parametrize(
    "provider_scopes",
    (
        [],
        ["user:inference", 7],
    ),
)
def test_claude_reusable_snapshot_rejects_invalid_provider_observed_scopes(
    provider_scopes: list[object],
) -> None:
    document = {
        "claudeAiOauth": {
            "accessToken": "synthetic-access-token-required",
            "refreshToken": "synthetic-refresh-token-required",
            "expiresAt": 4_102_444_800_000,
            "scopes": provider_scopes,
        }
    }
    snapshot = bytearray(json.dumps(document, allow_nan=False, separators=(",", ":")).encode())

    with pytest.raises(OfficialOAuthDockerTransportFailed):
        oauth_module._parse_reusable_oauth_snapshot(
            provider=AgentProvider.CLAUDE_CODE,
            snapshot=snapshot,
        )
    snapshot.clear()


@pytest.mark.parametrize(
    "optional_value",
    (
        "",
        False,
        7,
        [],
        {},
        "non-ascii-元数据",
        "nul-\x00-metadata",
        "x" * (16 * 1024 + 1),
    ),
)
def test_claude_reusable_snapshot_rejects_invalid_known_optional_metadata(
    optional_value: object,
) -> None:
    document = {
        "claudeAiOauth": {
            "accessToken": "synthetic-access-token-required",
            "refreshToken": "synthetic-refresh-token-required",
            "expiresAt": 4_102_444_800_000,
            "scopes": list(CLAUDE_SUBSCRIPTION_SCOPES),
            "subscriptionType": optional_value,
        }
    }
    snapshot = bytearray(json.dumps(document, allow_nan=False, separators=(",", ":")).encode())

    with pytest.raises(OfficialOAuthDockerTransportFailed):
        oauth_module._parse_reusable_oauth_snapshot(
            provider=AgentProvider.CLAUDE_CODE,
            snapshot=snapshot,
        )
    snapshot.clear()


def test_credential_store_preparation_finishes_owner_only_mutations_before_chown() -> None:
    """The fixed root capability set intentionally excludes CAP_FOWNER."""

    assert OAUTH_CREDENTIAL_STORE_ROOT_CAPABILITIES == (
        "CHOWN",
        "DAC_READ_SEARCH",
        "KILL",
        "SETGID",
        "SETUID",
    )
    assert "FOWNER" not in OAUTH_CREDENTIAL_STORE_ROOT_CAPABILITIES
    assert _PREPARE_STORE_SCRIPT.index(
        "os.chmod(provider_root, 0o700)"
    ) < _PREPARE_STORE_SCRIPT.index("os.chown(provider_root, 10001, 10001)")


@pytest.mark.parametrize(
    "mutate",
    (
        lambda request: replace(request, profile_contract_id="wrong-profile"),
        lambda request: replace(request, profile_content_sha256="f" * 64),
        lambda request: replace(request, requested_scopes=("wrong",)),
        lambda request: replace(
            request,
            bootstrap_method=CredentialBootstrapMethod.APPROVED_REFRESH_TOKEN_SOURCE,
        ),
    ),
)
def test_materializer_readiness_binds_exact_profile_hash_scopes_and_method(mutate) -> None:
    contract = _claude_contract()
    materializer = OfficialOAuthCredentialMaterializer((contract,))
    request = _readiness(contract)

    materializer.require_ready(request)
    with pytest.raises(CredentialMaterializerUnavailable, match="exact official OAuth"):
        materializer.require_ready(mutate(request))


def test_materializer_only_executes_the_contract_owned_official_cli_argv() -> None:
    contract = _claude_contract()
    plan, registrar, secret_filter = _plan_and_registrar(contract)
    bootstrap = _RegisteredBootstrap(plan, registrar)

    result = OfficialOAuthCredentialMaterializer((contract,)).materialize(
        plan=plan,
        bootstrap=bootstrap,
    )

    assert bootstrap.arguments == ("claude", "auth", "login", "--claudeai")
    assert result.evidence.raw_process_output_persisted is False
    assert result.evidence.bounded_secret_buffers_cleared is True
    with pytest.raises(RuntimeError, match="registered secret"):
        secret_filter.filter_text("synthetic-initial-access-token")


def test_docker_bootstrap_executor_binds_target_env_deadline_and_registers_before_success() -> None:
    contract = _claude_contract()
    plan, registrar, secret_filter = _plan_and_registrar(contract)
    transport = _FakeDockerOAuthTransport(
        initial_values=(b"synthetic-initial-access-token", b"synthetic-refresh-token"),
    )
    interaction = _FakeInteraction()
    executor = DockerOfficialOAuthBootstrapExecutor(
        contracts=(contract,),
        interaction=interaction,
        transport=transport,
        monotonic_clock=lambda: 100.0,
    )

    evidence = executor.execute(
        target=plan.target,
        arguments=contract.official_cli_arguments,
        timeout_seconds=29.5,
        secret_registrar=registrar,
    )

    request = transport.bootstrap_request
    assert request is not None
    assert request.target is plan.target
    assert request.agent_uid == request.agent_gid == 10001
    assert request.absolute_work_deadline_monotonic == 129.5
    assert request.official_cli_arguments == contract.official_cli_arguments
    assert request.container_environment == (
        ("CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC", "1"),
        ("CLAUDE_CONFIG_DIR", "/credential-store/.claude"),
        ("CLAUDE_SECURESTORAGE_CONFIG_DIR", "/credential-store/.claude"),
        ("DISABLE_AUTOUPDATER", "1"),
        ("HTTPS_PROXY", "http://oauth:8082"),
        ("HTTP_PROXY", "http://oauth:8082"),
    )
    assert not hasattr(request, "host_credential_path")
    assert evidence.secret_registration.registered_value_count == 2
    assert evidence.raw_process_output_persisted is False
    assert evidence.bounded_secret_buffers_cleared is True
    assert "synthetic-initial-access-token" not in repr(evidence)
    assert "synthetic-refresh-token" not in repr(evidence)
    assert not hasattr(evidence, "credential_values")
    assert transport.read_result is not None
    assert transport.read_result.owner.destroyed is True
    with pytest.raises(RuntimeError, match="registered secret"):
        secret_filter.filter_text("prefix synthetic-refresh-token suffix")


def test_bootstrap_executor_rejects_command_drift_before_starting_transport() -> None:
    contract = _claude_contract()
    plan, registrar, _filter = _plan_and_registrar(contract)
    transport = _FakeDockerOAuthTransport(
        initial_values=(b"synthetic-initial-access-token",),
    )
    executor = DockerOfficialOAuthBootstrapExecutor(
        contracts=(contract,),
        interaction=_FakeInteraction(),
        transport=transport,
    )

    with pytest.raises(CredentialMaterializerUnavailable, match="official CLI"):
        executor.execute(
            target=plan.target,
            arguments=("claude", "auth", "login"),
            timeout_seconds=30.0,
            secret_registrar=registrar,
        )
    assert transport.bootstrap_request is None


def test_bootstrap_executor_without_user_interaction_fails_closed() -> None:
    contract = _codex_contract()
    plan, registrar, _filter = _plan_and_registrar(contract)
    transport = _FakeDockerOAuthTransport(
        initial_values=(b"synthetic-codex-access-token",),
    )
    executor = DockerOfficialOAuthBootstrapExecutor(
        contracts=(contract,),
        transport=transport,
    )

    with pytest.raises(OAuthBootstrapInteractionUnavailable):
        executor.execute(
            target=plan.target,
            arguments=contract.official_cli_arguments,
            timeout_seconds=30.0,
            secret_registrar=registrar,
        )
    assert transport.bootstrap_request is None


def test_bootstrap_registration_base_exception_still_clears_mutable_secret_owner() -> None:
    contract = _codex_contract()
    plan = _plan(contract)
    secret_filter = RejectingExactValueRunRecordSecretFilter()
    capability = secret_filter.credential_secret_registry_capability()
    capability._register = lambda _values: (_ for _ in ()).throw(  # type: ignore[attr-defined]
        KeyboardInterrupt()
    )
    registrar = CredentialSecretRegistrar(
        capability,
        registration_context_sha256=credential_registration_context_sha256(plan),
    )
    transport = _FakeDockerOAuthTransport(
        initial_values=(b"synthetic-codex-access-token",),
    )
    executor = DockerOfficialOAuthBootstrapExecutor(
        contracts=(contract,),
        interaction=_FakeInteraction(),
        transport=transport,
    )

    with pytest.raises(KeyboardInterrupt):
        executor.execute(
            target=plan.target,
            arguments=contract.official_cli_arguments,
            timeout_seconds=30.0,
            secret_registrar=registrar,
        )
    assert transport.read_result is not None
    assert transport.read_result.owner.destroyed is True


@pytest.mark.parametrize(
    (
        "credential_file_validated",
        "transport_processes_reaped",
        "provider_output_buffers_cleared",
        "raw_process_output_persisted",
    ),
    (
        pytest.param(False, True, True, False, id="file-not-validated"),
        pytest.param(True, False, True, False, id="process-not-reaped"),
        pytest.param(True, True, False, False, id="buffers-not-cleared"),
        pytest.param(True, True, True, True, id="raw-output-persisted"),
    ),
)
def test_bounded_secret_read_rejects_unproven_claims_and_clears_owned_values(
    credential_file_validated: bool,
    transport_processes_reaped: bool,
    provider_output_buffers_cleared: bool,
    raw_process_output_persisted: bool,
) -> None:
    owned_value = bytearray(b"synthetic-unregistered-token")

    with pytest.raises(ValueError):
        BoundedCredentialSecretRead.from_mutable_values(
            (owned_value,),
            credential_file_validated=credential_file_validated,
            transport_processes_reaped=transport_processes_reaped,
            provider_output_buffers_cleared=provider_output_buffers_cleared,
            raw_process_output_persisted=raw_process_output_persisted,
        )

    assert owned_value == bytearray(len(owned_value))


def test_rotation_registrar_rescans_after_agent_stop_before_seal_and_registers_generation() -> None:
    contract = _codex_contract()
    plan, registrar, secret_filter = _plan_and_registrar(contract)
    transport = _FakeDockerOAuthTransport(
        rotation_values=(
            b"synthetic-rotated-access-token",
            b"synthetic-rotated-refresh-token",
        ),
    )
    observer = DockerCredentialRotationRegistrar(
        contracts=(contract,),
        transport=transport,
        monotonic_clock=lambda: 200.0,
    )

    record = observer.register_current_generation(
        plan=plan,
        secret_registrar=registrar,
        generation_id="rotation-attempt-1",
        observation_point=CredentialRotationObservationPoint(
            agent_processes_stopped=True,
            agent_phase_seal_started=False,
        ),
        timeout_seconds=12.0,
    )

    request = transport.rotation_request
    assert request is not None
    assert request.absolute_work_deadline_monotonic == 212.0
    assert request.interactive is False
    assert record.secret_registration.generation is CredentialSecretGeneration.OAUTH_ROTATION
    assert record.after_agent_process_stop is True
    assert record.before_agent_phase_seal is True
    assert record.raw_process_output_persisted is False
    assert record.bounded_secret_buffers_cleared is True
    with pytest.raises(RuntimeError, match="registered secret"):
        secret_filter.filter_text("synthetic-rotated-access-token")


@pytest.mark.parametrize(
    "point",
    (
        CredentialRotationObservationPoint(
            agent_processes_stopped=False,
            agent_phase_seal_started=False,
        ),
        CredentialRotationObservationPoint(
            agent_processes_stopped=True,
            agent_phase_seal_started=True,
        ),
    ),
)
def test_rotation_registrar_rejects_any_scan_outside_stop_to_seal_window(point) -> None:
    contract = _codex_contract()
    plan, registrar, _filter = _plan_and_registrar(contract)
    transport = _FakeDockerOAuthTransport(
        rotation_values=(b"synthetic-rotated-access-token",),
    )
    observer = DockerCredentialRotationRegistrar(
        contracts=(contract,),
        transport=transport,
    )

    with pytest.raises(ValueError, match="after Agent stop and before seal"):
        observer.register_current_generation(
            plan=plan,
            secret_registrar=registrar,
            generation_id="rotation-attempt-1",
            observation_point=point,
            timeout_seconds=12.0,
        )
    assert transport.rotation_request is None


@pytest.mark.parametrize("provider", (AgentProvider.CLAUDE_CODE, AgentProvider.CODEX))
def test_concrete_subprocess_transport_runs_exact_non_tty_docker_flow_and_registers(
    provider: AgentProvider,
) -> None:
    contract = _claude_contract() if provider is AgentProvider.CLAUDE_CODE else _codex_contract()
    plan, registrar, secret_filter = _plan_and_registrar(contract)
    process_factory = _ScriptedDockerProcessFactory(
        contract,
        secret_values=(
            b"synthetic-concrete-access-token",
            b"synthetic-concrete-refresh-token",
            b"synthetic-concrete-id-token",
        ),
    )
    interaction = _TrackingInteraction()
    transport = SubprocessDockerOfficialOAuthTransport(
        process_runner=SubprocessDockerOAuthProcessRunner(
            process_factory=process_factory,
        )
    )
    executor = DockerOfficialOAuthBootstrapExecutor(
        contracts=(contract,),
        interaction=interaction,
        transport=transport,
    )

    evidence = executor.execute(
        target=plan.target,
        arguments=contract.official_cli_arguments,
        timeout_seconds=60.0,
        secret_registrar=registrar,
    )

    provider_arguments = process_factory.provider_arguments
    assert provider_arguments is not None
    assert provider_arguments == build_official_login_docker_arguments(
        docker_executable=PurePosixPath("/usr/local/bin/docker"),
        request=DockerOfficialOAuthRequest.for_contract(
            contract=contract,
            target=plan.target,
            operation=OfficialOAuthBootstrapOperation.INITIAL_BOOTSTRAP,
            absolute_work_deadline_monotonic=1.0,
        ),
    )
    assert "--interactive" in provider_arguments
    assert "--tty" not in provider_arguments
    assert "-t" not in provider_arguments
    assert provider_arguments[provider_arguments.index("--user") + 1] == "10001:10001"
    assert provider_arguments[-len(contract.official_cli_arguments) :] == (
        contract.official_cli_arguments
    )
    assert process_factory.provider_host_environment is not None
    assert set(process_factory.provider_host_environment) == {
        "DOCKER_CONFIG",
        "HOME",
        "LANG",
        "LC_ALL",
        "PATH",
    }
    assert evidence.secret_registration.registered_value_count == 3
    assert evidence.raw_process_output_persisted is False
    assert evidence.bounded_secret_buffers_cleared is True
    assert process_factory.provider_process is not None
    assert process_factory.provider_process.poll() == 0
    assert process_factory.prepare_arguments is not None
    assert (
        process_factory.prepare_arguments[process_factory.prepare_arguments.index("--user") + 1]
        == "0:0"
    )
    assert process_factory.cleanup_arguments is not None
    assert (
        process_factory.cleanup_arguments[process_factory.cleanup_arguments.index("--user") + 1]
        == "0:0"
    )
    assert process_factory.events == ["prepare", "provider", "cleanup", "scanner"]
    assert interaction.handoff_buffer is None or interaction.handoff_buffer == bytearray()
    transient_values = (
        (
            "state-value-123456789-abcdefghijklmnopqrstuvwxyz",
            "challenge-value-123456789-abcdefghijklmnopqrstu",
            "authorization-code-123456789-abcdefghijklmnop",
        )
        if provider is AgentProvider.CLAUDE_CODE
        else (
            "12345678-1234-1234-1234-123456789abc",
            "ABCD-12345",
        )
    )
    for value in transient_values:
        with pytest.raises(RuntimeError, match="registered secret"):
            secret_filter.filter_text(value)
    for value in process_factory.secret_values:
        with pytest.raises(RuntimeError, match="registered secret"):
            secret_filter.filter_text(value.decode("ascii"))


def test_callback_baseexception_reaps_provider_and_runs_container_cleanup() -> None:
    contract = _claude_contract()
    plan, registrar, _filter = _plan_and_registrar(contract)
    process_factory = _ScriptedDockerProcessFactory(
        contract,
        secret_values=(b"synthetic-never-scanned-token",),
    )
    transport = SubprocessDockerOfficialOAuthTransport(
        process_runner=SubprocessDockerOAuthProcessRunner(
            process_factory=process_factory,
        )
    )
    executor = DockerOfficialOAuthBootstrapExecutor(
        contracts=(contract,),
        interaction=_InterruptingInteraction(),
        transport=transport,
    )

    with pytest.raises(KeyboardInterrupt):
        executor.execute(
            target=plan.target,
            arguments=contract.official_cli_arguments,
            timeout_seconds=60.0,
            secret_registrar=registrar,
        )

    assert process_factory.provider_process is not None
    assert process_factory.provider_process.poll() is not None
    assert process_factory.cleanup_called is True
    assert process_factory.scanner_called is False


def test_concrete_transport_rejects_provider_output_over_64k_and_cleans_up() -> None:
    contract = _claude_contract()
    plan, registrar, _filter = _plan_and_registrar(contract)
    process_factory = _ScriptedDockerProcessFactory(
        contract,
        secret_values=(b"synthetic-never-scanned-token",),
        oversized_provider_output=True,
    )
    executor = DockerOfficialOAuthBootstrapExecutor(
        contracts=(contract,),
        interaction=_TrackingInteraction(),
        transport=SubprocessDockerOfficialOAuthTransport(
            process_runner=SubprocessDockerOAuthProcessRunner(
                process_factory=process_factory,
            )
        ),
    )

    with pytest.raises(OfficialOAuthDockerTransportFailed) as raised:
        executor.execute(
            target=plan.target,
            arguments=contract.official_cli_arguments,
            timeout_seconds=60.0,
            secret_registrar=registrar,
        )
    assert raised.value.kind is OfficialOAuthDockerFailureKind.AUTHORIZATION_CHALLENGE_UNAVAILABLE

    assert process_factory.provider_process is not None
    assert process_factory.provider_process.poll() is not None
    assert process_factory.cleanup_called is True
    assert process_factory.scanner_called is False


@pytest.mark.parametrize("provider", (AgentProvider.CLAUDE_CODE, AgentProvider.CODEX))
def test_concrete_transport_rejects_provider_callback_contract_drift_and_cleans_up(
    provider: AgentProvider,
) -> None:
    contract = _claude_contract() if provider is AgentProvider.CLAUDE_CODE else _codex_contract()
    plan, registrar, _filter = _plan_and_registrar(contract)
    process_factory = _ScriptedDockerProcessFactory(
        contract,
        secret_values=(b"synthetic-never-scanned-token",),
        invalid_provider_contract=True,
    )
    executor = DockerOfficialOAuthBootstrapExecutor(
        contracts=(contract,),
        interaction=_TrackingInteraction(),
        transport=SubprocessDockerOfficialOAuthTransport(
            process_runner=SubprocessDockerOAuthProcessRunner(
                process_factory=process_factory,
            )
        ),
    )

    with pytest.raises(OfficialOAuthDockerTransportFailed) as raised:
        executor.execute(
            target=plan.target,
            arguments=contract.official_cli_arguments,
            timeout_seconds=60.0,
            secret_registrar=registrar,
        )
    assert raised.value.kind is OfficialOAuthDockerFailureKind.AUTHORIZATION_CHALLENGE_UNAVAILABLE

    assert process_factory.provider_process is not None
    assert process_factory.provider_process.poll() is not None
    assert process_factory.cleanup_called is True
    assert process_factory.scanner_called is False


def test_concrete_transport_rejects_scanner_schema_drift_without_success_evidence() -> None:
    contract = _codex_contract()
    plan, registrar, secret_filter = _plan_and_registrar(contract)
    process_factory = _ScriptedDockerProcessFactory(
        contract,
        secret_values=(b"synthetic-unregistered-token",),
        invalid_scanner_wire=True,
    )
    executor = DockerOfficialOAuthBootstrapExecutor(
        contracts=(contract,),
        interaction=_TrackingInteraction(),
        transport=SubprocessDockerOfficialOAuthTransport(
            process_runner=SubprocessDockerOAuthProcessRunner(
                process_factory=process_factory,
            )
        ),
    )

    with pytest.raises(OfficialOAuthDockerTransportFailed) as raised:
        executor.execute(
            target=plan.target,
            arguments=contract.official_cli_arguments,
            timeout_seconds=60.0,
            secret_registrar=registrar,
        )
    assert raised.value.kind is OfficialOAuthDockerFailureKind.CREDENTIAL_SCAN_FAILED
    assert secret_filter.filter_text("synthetic-unregistered-token") == (
        "synthetic-unregistered-token"
    )


class _TrackingInteraction:
    def __init__(self) -> None:
        self.handoff_buffer: bytearray | None = None
        self.opened_urls: list[str] = []
        self.presented_device_codes: list[tuple[str, str]] = []

    def read_claude_one_time_handoff(
        self,
        maximum_bytes: int,
        *,
        timeout_seconds: float,
    ) -> bytearray:
        assert maximum_bytes == 16 * 1024
        assert timeout_seconds > 0
        self.handoff_buffer = bytearray(
            b"authorization-code-123456789-abcdefghijklmnop#"
            b"state-value-123456789-abcdefghijklmnopqrstuvwxyz"
        )
        return self.handoff_buffer

    def open_official_url(self, authorization_url: str) -> bool:
        self.opened_urls.append(authorization_url)
        return authorization_url.startswith("https://")

    def present_codex_device_code(
        self,
        *,
        verification_url: str,
        user_code: str,
        timeout_seconds: float,
    ) -> bool:
        assert timeout_seconds > 0
        self.presented_device_codes.append((verification_url, user_code))
        return verification_url == "https://auth.openai.com/codex/device" and bool(user_code)


class _PhaseFailingDockerOAuthRunner:
    def __init__(
        self,
        *,
        failed_phase: str,
        exception_type: type[BaseException],
    ) -> None:
        self._failed_phase = failed_phase
        self._exception_type = exception_type

    def prepare_store(self, **_arguments: object) -> DockerOAuthProcessCapture:
        return self._capture("prepare")

    def run_official_login(self, **_arguments: object) -> DockerOAuthProcessCapture:
        return self._capture("login")

    def read_credentials(self, **_arguments: object) -> DockerOAuthProcessCapture:
        if self._failed_phase == "scan":
            raise self._exception_type("synthetic-provider-output-must-never-appear")
        return DockerOAuthProcessCapture(
            returncode=0,
            stdout=bytearray(_secret_wire((b"synthetic-scanned-token",))),
            stderr=bytearray(),
            process_reaped=True,
        )

    def _capture(self, phase: str) -> DockerOAuthProcessCapture:
        if self._failed_phase == phase:
            raise self._exception_type("synthetic-provider-output-must-never-appear")
        return DockerOAuthProcessCapture(
            returncode=0,
            stdout=bytearray(),
            stderr=bytearray(),
            process_reaped=True,
        )


class _KindFailingDockerOAuthRunner:
    def __init__(
        self,
        *,
        failed_phase: str,
        failure_kind: OfficialOAuthDockerFailureKind,
    ) -> None:
        self._failed_phase = failed_phase
        self._failure_kind = failure_kind

    def prepare_store(self, **_arguments: object) -> DockerOAuthProcessCapture:
        return self._capture("prepare")

    def run_official_login(self, **_arguments: object) -> DockerOAuthProcessCapture:
        return self._capture("login")

    def read_credentials(self, **_arguments: object) -> DockerOAuthProcessCapture:
        if self._failed_phase == "scan":
            raise OfficialOAuthDockerTransportFailed(self._failure_kind)
        return DockerOAuthProcessCapture(
            returncode=0,
            stdout=bytearray(_secret_wire((b"synthetic-scanned-token",))),
            stderr=bytearray(),
            process_reaped=True,
        )

    def _capture(self, phase: str) -> DockerOAuthProcessCapture:
        if self._failed_phase == phase:
            raise OfficialOAuthDockerTransportFailed(self._failure_kind)
        return DockerOAuthProcessCapture(
            returncode=0,
            stdout=bytearray(),
            stderr=bytearray(),
            process_reaped=True,
        )


class _CredentialScanDiagnosticRunner:
    def __init__(
        self,
        *,
        scanner: DockerOAuthProcessCapture,
        scan_error: BaseException | None = None,
        login_stdout: bytes = b"",
    ) -> None:
        self._scanner = scanner
        self._scan_error = scan_error
        self.login = DockerOAuthProcessCapture(
            returncode=0,
            stdout=bytearray(login_stdout),
            stderr=bytearray(),
            process_reaped=True,
        )

    def prepare_store(self, **_arguments: object) -> DockerOAuthProcessCapture:
        return DockerOAuthProcessCapture(
            returncode=0,
            stdout=bytearray(),
            stderr=bytearray(),
            process_reaped=True,
        )

    def run_official_login(self, **_arguments: object) -> DockerOAuthProcessCapture:
        return self.login

    def read_credentials(self, **_arguments: object) -> DockerOAuthProcessCapture:
        if self._scan_error is not None:
            raise self._scan_error
        return self._scanner


def _capture_credential_scan_failure(
    runner: _CredentialScanDiagnosticRunner,
) -> OfficialOAuthDockerTransportFailed:
    contract = _claude_contract()
    plan, registrar, _filter = _plan_and_registrar(contract)
    request = DockerOfficialOAuthRequest.for_contract(
        contract=contract,
        target=plan.target,
        operation=OfficialOAuthBootstrapOperation.INITIAL_BOOTSTRAP,
        absolute_work_deadline_monotonic=100.0,
    )
    transport = SubprocessDockerOfficialOAuthTransport(process_runner=runner)

    with pytest.raises(OfficialOAuthDockerTransportFailed) as raised:
        transport.bootstrap(
            request=request,
            interaction=_TrackingInteraction(),
            transient_secret_registrar=registrar.pre_relay_transient_registrar(),
        )
    return raised.value


class _InterruptingInteraction(_TrackingInteraction):
    def open_official_url(self, authorization_url: str) -> bool:
        assert authorization_url.startswith("https://claude.com/")
        raise KeyboardInterrupt()


class _RelayTimingInteraction:
    def __init__(self, secret_filter: RejectingExactValueRunRecordSecretFilter) -> None:
        self.secret_filter = secret_filter
        self.opened_urls: list[str] = []
        self.presented_device_codes: list[tuple[str, str]] = []
        self.claude_timeout_seconds: list[float] = []
        self.codex_timeout_seconds: list[float] = []

    def open_official_url(self, authorization_url: str) -> bool:
        _assert_registered_secret(
            self.secret_filter,
            "state-value-123456789-abcdefghijklmnopqrstuvwxyz",
        )
        _assert_registered_secret(
            self.secret_filter,
            "challenge-value-123456789-abcdefghijklmnopqrstu",
        )
        self.opened_urls.append(authorization_url)
        return True

    def read_claude_one_time_handoff(
        self,
        maximum_bytes: int,
        *,
        timeout_seconds: float,
    ) -> bytearray:
        assert maximum_bytes == 16 * 1024
        self.claude_timeout_seconds.append(timeout_seconds)
        return bytearray(
            b"authorization-code-123456789-abcdefghijklmnop#"
            b"state-value-123456789-abcdefghijklmnopqrstuvwxyz"
        )

    def present_codex_device_code(
        self,
        *,
        verification_url: str,
        user_code: str,
        timeout_seconds: float,
    ) -> bool:
        _assert_registered_secret(
            self.secret_filter,
            "12345678-1234-1234-1234-123456789abc",
        )
        _assert_registered_secret(self.secret_filter, "ABCD-12345")
        self.codex_timeout_seconds.append(timeout_seconds)
        self.presented_device_codes.append((verification_url, user_code))
        return True


class _ClaudeDriveSession:
    def __init__(self, secret_filter: RejectingExactValueRunRecordSecretFilter) -> None:
        self.secret_filter = secret_filter
        self.writes: list[bytes] = []
        self.returncode = 0

    def wait_for_claude_authorization_url(self, deadline: float):
        assert deadline == 100.0
        return parse_claude_authorization_url(_claude_authorization_url())

    def write(self, value: bytes | bytearray) -> None:
        if value != b"\n":
            _assert_registered_secret(
                self.secret_filter,
                "authorization-code-123456789-abcdefghijklmnop",
            )
            _assert_registered_secret(
                self.secret_filter,
                "state-value-123456789-abcdefghijklmnopqrstuvwxyz",
            )
        self.writes.append(bytes(value))

    def close_input(self) -> None:
        pass

    def wait(self, deadline: float) -> None:
        assert deadline == 100.0


class _ClaudeSystemFailureSession(_ClaudeDriveSession):
    def __init__(
        self,
        secret_filter: RejectingExactValueRunRecordSecretFilter,
        *,
        failed_phase: str,
        exception_type: type[BaseException],
    ) -> None:
        super().__init__(secret_filter)
        self._failed_phase = failed_phase
        self._exception_type = exception_type

    def wait_for_claude_authorization_url(self, deadline: float):
        if self._failed_phase == "challenge":
            raise self._exception_type("synthetic-provider-output-must-never-appear")
        return super().wait_for_claude_authorization_url(deadline)

    def wait(self, deadline: float) -> None:
        if self._failed_phase == "login_completion":
            raise self._exception_type("synthetic-provider-output-must-never-appear")
        super().wait(deadline)


class _PrimaryFailureDockerExecSession:
    def __init__(self, **_arguments: object) -> None:
        pass

    def wait_for_claude_authorization_url(self, _deadline: float):
        raise OAuthBootstrapInteractionUnavailable("official OAuth interaction unavailable")

    def terminate_and_reap(self, _deadline: float) -> bool:
        return True


class _CodexDriveSession:
    def __init__(self, contract: OfficialOAuthMaterializationContract) -> None:
        self._responses = iter(
            (
                {
                    "id": 1,
                    "result": {
                        "userAgent": contract.codex_app_server_user_agent,
                        "codexHome": "/credential-store/.codex",
                        "platformFamily": "unix",
                        "platformOs": "linux",
                    },
                },
                {
                    "id": 2,
                    "result": {
                        "type": "chatgptDeviceCode",
                        "loginId": "12345678-1234-1234-1234-123456789abc",
                        "verificationUrl": "https://auth.openai.com/codex/device",
                        "userCode": "ABCD-12345",
                    },
                },
                {
                    "method": "account/login/completed",
                    "params": {
                        "loginId": "12345678-1234-1234-1234-123456789abc",
                        "success": True,
                        "error": None,
                    },
                },
            )
        )
        self.writes: list[bytes] = []
        self.returncode = 0
        self.stderr = bytearray()

    def write(self, value: bytes | bytearray) -> None:
        self.writes.append(bytes(value))

    def read_strict_json_line(self, deadline: float) -> dict[str, object]:
        assert deadline == 100.0
        return next(self._responses)

    def close_input(self) -> None:
        pass

    def wait(self, deadline: float) -> None:
        assert deadline == 100.0


def test_claude_transient_values_are_registered_before_browser_and_provider_relay() -> None:
    secret_filter = RejectingExactValueRunRecordSecretFilter()
    registrar = PreRelayTransientSecretRegistrar(
        secret_filter.credential_secret_registry_capability()
    )
    session = _ClaudeDriveSession(secret_filter)
    interaction = _RelayTimingInteraction(secret_filter)

    SubprocessDockerOAuthProcessRunner(monotonic_clock=lambda: 20.0)._drive_claude_login(
        session=session,
        interaction=interaction,
        transient_secret_registrar=registrar,
        deadline=100.0,
    )

    assert interaction.opened_urls == [_claude_authorization_url()]
    assert interaction.claude_timeout_seconds == [48.0]
    assert session.writes == [
        b"authorization-code-123456789-abcdefghijklmnop#"
        b"state-value-123456789-abcdefghijklmnopqrstuvwxyz",
        b"\n",
    ]


def test_claude_interaction_never_starts_without_the_completion_reserve() -> None:
    secret_filter = RejectingExactValueRunRecordSecretFilter()
    interaction = _RelayTimingInteraction(secret_filter)
    session = _ClaudeDriveSession(secret_filter)

    with pytest.raises(OAuthBootstrapInteractionUnavailable):
        SubprocessDockerOAuthProcessRunner(monotonic_clock=lambda: 69.0)._drive_claude_login(
            session=session,
            interaction=interaction,
            transient_secret_registrar=PreRelayTransientSecretRegistrar(
                secret_filter.credential_secret_registry_capability()
            ),
            deadline=100.0,
        )

    assert interaction.opened_urls == [_claude_authorization_url()]
    assert interaction.claude_timeout_seconds == []
    assert session.writes == []


@pytest.mark.parametrize("exception_type", (TimeoutError, OSError))
@pytest.mark.parametrize(
    ("failed_phase", "expected_kind"),
    (
        (
            "challenge",
            OfficialOAuthDockerFailureKind.AUTHORIZATION_CHALLENGE_UNAVAILABLE,
        ),
        (
            "login_completion",
            OfficialOAuthDockerFailureKind.OFFICIAL_LOGIN_COMPLETION_FAILED,
        ),
    ),
)
def test_claude_login_maps_system_failures_at_the_exact_protocol_phase(
    exception_type: type[BaseException],
    failed_phase: str,
    expected_kind: OfficialOAuthDockerFailureKind,
) -> None:
    secret_filter = RejectingExactValueRunRecordSecretFilter()
    session = _ClaudeSystemFailureSession(
        secret_filter,
        failed_phase=failed_phase,
        exception_type=exception_type,
    )

    with pytest.raises(OfficialOAuthDockerTransportFailed) as raised:
        SubprocessDockerOAuthProcessRunner(monotonic_clock=lambda: 20.0)._drive_claude_login(
            session=session,
            interaction=_RelayTimingInteraction(secret_filter),
            transient_secret_registrar=PreRelayTransientSecretRegistrar(
                secret_filter.credential_secret_registry_capability()
            ),
            deadline=100.0,
        )

    assert raised.value.kind is expected_kind
    assert str(raised.value) == f"official_oauth_docker_{expected_kind.value}"


def test_claude_login_distinguishes_provider_process_nonzero_without_output() -> None:
    secret_filter = RejectingExactValueRunRecordSecretFilter()
    session = _ClaudeDriveSession(secret_filter)
    session.returncode = 9

    with pytest.raises(OfficialOAuthDockerTransportFailed) as raised:
        SubprocessDockerOAuthProcessRunner(monotonic_clock=lambda: 20.0)._drive_claude_login(
            session=session,
            interaction=_RelayTimingInteraction(secret_filter),
            transient_secret_registrar=PreRelayTransientSecretRegistrar(
                secret_filter.credential_secret_registry_capability()
            ),
            deadline=100.0,
        )

    assert raised.value.kind is OfficialOAuthDockerFailureKind.OFFICIAL_LOGIN_COMPLETION_FAILED
    assert (
        raised.value.operator_diagnostic_kind
        is OfficialOAuthOperatorDiagnosticKind.PROVIDER_PROCESS_NONZERO
    )
    assert str(raised.value) == "official_oauth_docker_official_login_completion_failed"


def test_claude_login_distinguishes_handoff_ui_unavailable_without_exception_text() -> None:
    secret_filter = RejectingExactValueRunRecordSecretFilter()
    sensitive_exception_text = "synthetic-secret-must-never-appear"

    class Interaction(_RelayTimingInteraction):
        def read_claude_one_time_handoff(
            self,
            maximum_bytes: int,
            *,
            timeout_seconds: float,
        ) -> bytearray:
            del maximum_bytes, timeout_seconds
            raise OAuthBootstrapInteractionUnavailable(sensitive_exception_text)

    with pytest.raises(OAuthBootstrapInteractionUnavailable) as raised:
        SubprocessDockerOAuthProcessRunner(monotonic_clock=lambda: 20.0)._drive_claude_login(
            session=_ClaudeDriveSession(secret_filter),
            interaction=Interaction(secret_filter),
            transient_secret_registrar=PreRelayTransientSecretRegistrar(
                secret_filter.credential_secret_registry_capability()
            ),
            deadline=100.0,
        )

    assert (
        raised.value.operator_diagnostic_kind
        is OfficialOAuthOperatorDiagnosticKind.HANDOFF_UI_UNAVAILABLE
    )
    assert sensitive_exception_text not in str(raised.value)
    assert sensitive_exception_text not in repr(raised.value)


def test_claude_login_distinguishes_handoff_shape_or_state_rejection() -> None:
    secret_filter = RejectingExactValueRunRecordSecretFilter()
    rejected_handoff = bytearray(
        b"authorization-code-123456789-abcdefghijklmnop#"
        b"different-state-123456789-abcdefghijklmnopqrstuvwxyz"
    )

    class Interaction(_RelayTimingInteraction):
        def read_claude_one_time_handoff(
            self,
            maximum_bytes: int,
            *,
            timeout_seconds: float,
        ) -> bytearray:
            del maximum_bytes, timeout_seconds
            return rejected_handoff

    with pytest.raises(OAuthBootstrapInteractionUnavailable) as raised:
        SubprocessDockerOAuthProcessRunner(monotonic_clock=lambda: 20.0)._drive_claude_login(
            session=_ClaudeDriveSession(secret_filter),
            interaction=Interaction(secret_filter),
            transient_secret_registrar=PreRelayTransientSecretRegistrar(
                secret_filter.credential_secret_registry_capability()
            ),
            deadline=100.0,
        )

    assert (
        raised.value.operator_diagnostic_kind
        is OfficialOAuthOperatorDiagnosticKind.HANDOFF_SHAPE_OR_STATE_REJECTED
    )
    assert rejected_handoff == bytearray()


def test_claude_login_distinguishes_provider_stdin_write_failure() -> None:
    secret_filter = RejectingExactValueRunRecordSecretFilter()

    class Session(_ClaudeDriveSession):
        def write(self, value: bytes | bytearray) -> None:
            del value
            raise OfficialOAuthDockerTransportFailed(
                OfficialOAuthDockerFailureKind.UNEXPECTED_INTERNAL_FAILURE
            )

    with pytest.raises(OfficialOAuthDockerTransportFailed) as raised:
        SubprocessDockerOAuthProcessRunner(monotonic_clock=lambda: 20.0)._drive_claude_login(
            session=Session(secret_filter),
            interaction=_RelayTimingInteraction(secret_filter),
            transient_secret_registrar=PreRelayTransientSecretRegistrar(
                secret_filter.credential_secret_registry_capability()
            ),
            deadline=100.0,
        )

    assert raised.value.kind is OfficialOAuthDockerFailureKind.OFFICIAL_LOGIN_COMPLETION_FAILED
    assert (
        raised.value.operator_diagnostic_kind
        is OfficialOAuthOperatorDiagnosticKind.PROVIDER_STDIN_WRITE_FAILED
    )


@pytest.mark.parametrize("exception_type", (TimeoutError, OSError))
def test_claude_login_distinguishes_completion_timeout_or_transport(
    exception_type: type[BaseException],
) -> None:
    secret_filter = RejectingExactValueRunRecordSecretFilter()
    sensitive_exception_text = "synthetic-secret-must-never-appear"
    session = _ClaudeSystemFailureSession(
        secret_filter,
        failed_phase="login_completion",
        exception_type=exception_type,
    )

    with pytest.raises(OfficialOAuthDockerTransportFailed) as raised:
        SubprocessDockerOAuthProcessRunner(monotonic_clock=lambda: 20.0)._drive_claude_login(
            session=session,
            interaction=_RelayTimingInteraction(secret_filter),
            transient_secret_registrar=PreRelayTransientSecretRegistrar(
                secret_filter.credential_secret_registry_capability()
            ),
            deadline=100.0,
        )

    assert (
        raised.value.operator_diagnostic_kind
        is OfficialOAuthOperatorDiagnosticKind.PROVIDER_COMPLETION_TIMEOUT_OR_TRANSPORT_FAILED
    )
    assert sensitive_exception_text not in str(raised.value)
    assert sensitive_exception_text not in repr(raised.value)


def test_claude_login_distinguishes_post_login_process_quiescence_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    contract = _claude_contract()
    request = DockerOfficialOAuthRequest.for_contract(
        contract=contract,
        target=_plan(contract).target,
        operation=OfficialOAuthBootstrapOperation.INITIAL_BOOTSTRAP,
        absolute_work_deadline_monotonic=100.0,
    )
    secret_filter = RejectingExactValueRunRecordSecretFilter()

    class Session(_ClaudeDriveSession):
        def wait_for_claude_authorization_url(self, _deadline: float):
            return parse_claude_authorization_url(_claude_authorization_url())

        def wait(self, _deadline: float) -> None:
            pass

        def terminate_and_reap(self, _deadline: float) -> bool:
            return True

    session = Session(secret_filter)
    monkeypatch.setattr(
        oauth_module,
        "_BoundedDockerExecSession",
        lambda **_arguments: session,
    )
    runner = SubprocessDockerOAuthProcessRunner(monotonic_clock=lambda: 1.0)
    stop_calls: list[str] = []

    def fail_stop(**_arguments) -> None:
        stop_calls.append("stop")
        raise TimeoutError("synthetic-secret-must-never-appear")

    monkeypatch.setattr(
        runner,
        "_stop_provider_processes",
        fail_stop,
    )

    with pytest.raises(OfficialOAuthDockerTransportFailed) as raised:
        runner.run_official_login(
            docker_executable=PurePosixPath("/usr/local/bin/docker"),
            request=request,
            interaction=_RelayTimingInteraction(secret_filter),
            transient_secret_registrar=PreRelayTransientSecretRegistrar(
                secret_filter.credential_secret_registry_capability()
            ),
        )

    assert raised.value.kind is OfficialOAuthDockerFailureKind.OFFICIAL_LOGIN_COMPLETION_FAILED
    assert (
        raised.value.operator_diagnostic_kind
        is OfficialOAuthOperatorDiagnosticKind.POST_LOGIN_PROCESS_QUIESCENCE_FAILED
    )
    assert "synthetic-secret-must-never-appear" not in repr(raised.value)
    assert stop_calls == ["stop"]


def test_login_cleanup_errors_cannot_mask_the_primary_protocol_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    contract = _claude_contract()
    request = DockerOfficialOAuthRequest.for_contract(
        contract=contract,
        target=_plan(contract).target,
        operation=OfficialOAuthBootstrapOperation.INITIAL_BOOTSTRAP,
        absolute_work_deadline_monotonic=100.0,
    )
    runner = SubprocessDockerOAuthProcessRunner(monotonic_clock=lambda: 1.0)
    monkeypatch.setattr(
        oauth_module,
        "_BoundedDockerExecSession",
        _PrimaryFailureDockerExecSession,
    )
    monkeypatch.setattr(
        runner,
        "_stop_provider_processes",
        lambda **_arguments: (_ for _ in ()).throw(
            TimeoutError("synthetic-cleanup-output-must-never-appear")
        ),
    )
    secret_filter = RejectingExactValueRunRecordSecretFilter()

    with pytest.raises(
        OAuthBootstrapInteractionUnavailable,
        match=r"\Aofficial OAuth interaction unavailable\Z",
    ):
        runner.run_official_login(
            docker_executable=PurePosixPath("/usr/local/bin/docker"),
            request=request,
            interaction=_TrackingInteraction(),
            transient_secret_registrar=PreRelayTransientSecretRegistrar(
                secret_filter.credential_secret_registry_capability()
            ),
        )


def test_unreaped_official_login_host_exec_blocks_provider_stop_exec(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    contract = _claude_contract()
    request = DockerOfficialOAuthRequest.for_contract(
        contract=contract,
        target=_plan(contract).target,
        operation=OfficialOAuthBootstrapOperation.INITIAL_BOOTSTRAP,
        absolute_work_deadline_monotonic=100.0,
    )

    class Session(_PrimaryFailureDockerExecSession):
        def terminate_and_reap(self, _deadline: float) -> bool:
            return False

    monkeypatch.setattr(oauth_module, "_BoundedDockerExecSession", Session)
    runner = SubprocessDockerOAuthProcessRunner(monotonic_clock=lambda: 1.0)
    stop_calls: list[str] = []
    monkeypatch.setattr(
        runner,
        "_stop_provider_processes",
        lambda **_arguments: stop_calls.append("stop"),
    )
    secret_filter = RejectingExactValueRunRecordSecretFilter()

    with pytest.raises(OfficialOAuthDockerTransportFailed) as raised:
        runner.run_official_login(
            docker_executable=PurePosixPath("/usr/local/bin/docker"),
            request=request,
            interaction=_TrackingInteraction(),
            transient_secret_registrar=PreRelayTransientSecretRegistrar(
                secret_filter.credential_secret_registry_capability()
            ),
        )

    assert raised.value.kind is OfficialOAuthDockerFailureKind.OFFICIAL_LOGIN_COMPLETION_FAILED
    assert (
        raised.value.operator_diagnostic_kind
        is OfficialOAuthOperatorDiagnosticKind.POST_LOGIN_PROCESS_QUIESCENCE_FAILED
    )
    assert stop_calls == []


def test_unreaped_official_cleanup_host_exec_masks_primary_as_quiescence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    contract = _claude_contract()
    request = DockerOfficialOAuthRequest.for_contract(
        contract=contract,
        target=_plan(contract).target,
        operation=OfficialOAuthBootstrapOperation.INITIAL_BOOTSTRAP,
        absolute_work_deadline_monotonic=100.0,
    )
    monkeypatch.setattr(
        oauth_module,
        "_BoundedDockerExecSession",
        _PrimaryFailureDockerExecSession,
    )
    runner = SubprocessDockerOAuthProcessRunner(monotonic_clock=lambda: 1.0)
    stop_calls: list[str] = []

    def fail_unreaped(**_arguments) -> None:
        stop_calls.append("stop")
        raise oauth_module._DockerExecHostProcessReapUnproven()

    monkeypatch.setattr(runner, "_stop_provider_processes", fail_unreaped)
    secret_filter = RejectingExactValueRunRecordSecretFilter()

    with pytest.raises(OfficialOAuthDockerTransportFailed) as raised:
        runner.run_official_login(
            docker_executable=PurePosixPath("/usr/local/bin/docker"),
            request=request,
            interaction=_TrackingInteraction(),
            transient_secret_registrar=PreRelayTransientSecretRegistrar(
                secret_filter.credential_secret_registry_capability()
            ),
        )

    assert (
        raised.value.operator_diagnostic_kind
        is OfficialOAuthOperatorDiagnosticKind.POST_LOGIN_PROCESS_QUIESCENCE_FAILED
    )
    assert stop_calls == ["stop"]


def test_claude_transient_registration_failure_stops_each_external_relay() -> None:
    for failure_call in (1, 2):
        secret_filter = RejectingExactValueRunRecordSecretFilter()
        capability = secret_filter.credential_secret_registry_capability()
        original_register = capability._register
        call_count = 0

        def fail_selected_call(
            values,
            *,
            expected_failure_call=failure_call,
            register=original_register,
        ):
            nonlocal call_count
            call_count += 1
            if call_count == expected_failure_call:
                raise RuntimeError
            register(values)

        capability._register = fail_selected_call
        session = _ClaudeDriveSession(secret_filter)
        interaction = _RelayTimingInteraction(secret_filter)

        with pytest.raises(SecretRegistrationFailed):
            SubprocessDockerOAuthProcessRunner(monotonic_clock=lambda: 20.0)._drive_claude_login(
                session=session,
                interaction=interaction,
                transient_secret_registrar=PreRelayTransientSecretRegistrar(capability),
                deadline=100.0,
            )

        assert session.writes == []
        assert len(interaction.opened_urls) == failure_call - 1


def test_codex_device_values_are_registered_before_user_presentation() -> None:
    contract = _codex_contract()
    secret_filter = RejectingExactValueRunRecordSecretFilter()
    interaction = _RelayTimingInteraction(secret_filter)
    request = DockerOfficialOAuthRequest.for_contract(
        contract=contract,
        target=_plan(contract).target,
        operation=OfficialOAuthBootstrapOperation.INITIAL_BOOTSTRAP,
        absolute_work_deadline_monotonic=100.0,
    )

    SubprocessDockerOAuthProcessRunner(monotonic_clock=lambda: 20.0)._drive_codex_login(
        session=_CodexDriveSession(contract),
        interaction=interaction,
        request=request,
        transient_secret_registrar=PreRelayTransientSecretRegistrar(
            secret_filter.credential_secret_registry_capability()
        ),
        deadline=100.0,
    )

    assert interaction.presented_device_codes == [
        ("https://auth.openai.com/codex/device", "ABCD-12345")
    ]
    assert interaction.codex_timeout_seconds == [48.0]


@pytest.mark.parametrize(
    ("failure_mode", "expected_diagnostic"),
    (
        (
            "completion_shape",
            OfficialOAuthOperatorDiagnosticKind.PROVIDER_COMPLETION_SHAPE_REJECTED,
        ),
        (
            "completion_read",
            OfficialOAuthOperatorDiagnosticKind.PROVIDER_COMPLETION_TIMEOUT_OR_TRANSPORT_FAILED,
        ),
        (
            "input_close",
            OfficialOAuthOperatorDiagnosticKind.PROVIDER_COMPLETION_TIMEOUT_OR_TRANSPORT_FAILED,
        ),
        (
            "process_wait",
            OfficialOAuthOperatorDiagnosticKind.PROVIDER_COMPLETION_TIMEOUT_OR_TRANSPORT_FAILED,
        ),
        (
            "process_nonzero",
            OfficialOAuthOperatorDiagnosticKind.PROVIDER_PROCESS_NONZERO,
        ),
        (
            "stderr_present",
            OfficialOAuthOperatorDiagnosticKind.PROVIDER_STDERR_PRESENT,
        ),
    ),
)
def test_codex_login_completion_has_one_fixed_secret_free_diagnostic(
    failure_mode: str,
    expected_diagnostic: OfficialOAuthOperatorDiagnosticKind,
) -> None:
    contract = _codex_contract()
    secret_filter = RejectingExactValueRunRecordSecretFilter()
    request = DockerOfficialOAuthRequest.for_contract(
        contract=contract,
        target=_plan(contract).target,
        operation=OfficialOAuthBootstrapOperation.INITIAL_BOOTSTRAP,
        absolute_work_deadline_monotonic=100.0,
    )

    class Session(_CodexDriveSession):
        def __init__(self) -> None:
            super().__init__(contract)
            self._read_count = 0
            if failure_mode == "process_nonzero":
                self.returncode = 1
            if failure_mode == "stderr_present":
                self.stderr = bytearray(b"synthetic-provider-output-must-never-appear")

        def read_strict_json_line(self, deadline: float) -> dict[str, object]:
            self._read_count += 1
            if self._read_count == 3 and failure_mode == "completion_shape":
                return {
                    "method": "account/login/completed",
                    "params": {
                        "loginId": "12345678-1234-1234-1234-123456789abc",
                        "success": False,
                        "error": None,
                    },
                }
            if self._read_count == 3 and failure_mode == "completion_read":
                raise TimeoutError("synthetic-provider-output-must-never-appear")
            return super().read_strict_json_line(deadline)

        def close_input(self) -> None:
            if failure_mode == "input_close":
                raise OSError("synthetic-provider-output-must-never-appear")
            super().close_input()

        def wait(self, deadline: float) -> None:
            if failure_mode == "process_wait":
                raise TimeoutError("synthetic-provider-output-must-never-appear")
            super().wait(deadline)

    with pytest.raises(OfficialOAuthDockerTransportFailed) as raised:
        SubprocessDockerOAuthProcessRunner(monotonic_clock=lambda: 20.0)._drive_codex_login(
            session=Session(),
            interaction=_RelayTimingInteraction(secret_filter),
            request=request,
            transient_secret_registrar=PreRelayTransientSecretRegistrar(
                secret_filter.credential_secret_registry_capability()
            ),
            deadline=100.0,
        )

    assert raised.value.kind is OfficialOAuthDockerFailureKind.OFFICIAL_LOGIN_COMPLETION_FAILED
    assert raised.value.operator_diagnostic_kind is expected_diagnostic
    assert "synthetic-provider-output-must-never-appear" not in repr(raised.value)


def test_codex_interaction_never_starts_without_the_completion_reserve() -> None:
    contract = _codex_contract()
    secret_filter = RejectingExactValueRunRecordSecretFilter()
    interaction = _RelayTimingInteraction(secret_filter)
    request = DockerOfficialOAuthRequest.for_contract(
        contract=contract,
        target=_plan(contract).target,
        operation=OfficialOAuthBootstrapOperation.INITIAL_BOOTSTRAP,
        absolute_work_deadline_monotonic=100.0,
    )

    with pytest.raises(OAuthBootstrapInteractionUnavailable):
        SubprocessDockerOAuthProcessRunner(monotonic_clock=lambda: 69.0)._drive_codex_login(
            session=_CodexDriveSession(contract),
            interaction=interaction,
            request=request,
            transient_secret_registrar=PreRelayTransientSecretRegistrar(
                secret_filter.credential_secret_registry_capability()
            ),
            deadline=100.0,
        )

    assert interaction.presented_device_codes == []
    assert interaction.codex_timeout_seconds == []


def test_codex_transient_registration_failure_stops_device_code_presentation() -> None:
    contract = _codex_contract()
    secret_filter = RejectingExactValueRunRecordSecretFilter()
    capability = secret_filter.credential_secret_registry_capability()
    capability._register = lambda _values: (_ for _ in ()).throw(RuntimeError())
    interaction = _RelayTimingInteraction(secret_filter)
    request = DockerOfficialOAuthRequest.for_contract(
        contract=contract,
        target=_plan(contract).target,
        operation=OfficialOAuthBootstrapOperation.INITIAL_BOOTSTRAP,
        absolute_work_deadline_monotonic=100.0,
    )

    with pytest.raises(SecretRegistrationFailed):
        SubprocessDockerOAuthProcessRunner(monotonic_clock=lambda: 20.0)._drive_codex_login(
            session=_CodexDriveSession(contract),
            interaction=interaction,
            request=request,
            transient_secret_registrar=PreRelayTransientSecretRegistrar(capability),
            deadline=100.0,
        )

    assert interaction.presented_device_codes == []


def _assert_registered_secret(
    secret_filter: RejectingExactValueRunRecordSecretFilter,
    value: str,
) -> None:
    with pytest.raises(RuntimeError, match="registered secret"):
        secret_filter.filter_text(value)


class _ScriptedDockerProcessFactory:
    def __init__(
        self,
        contract: OfficialOAuthMaterializationContract,
        *,
        secret_values: tuple[bytes, ...],
        invalid_provider_contract: bool = False,
        invalid_scanner_wire: bool = False,
        oversized_provider_output: bool = False,
    ) -> None:
        self.contract = contract
        self.secret_values = secret_values
        self.invalid_provider_contract = invalid_provider_contract
        self.invalid_scanner_wire = invalid_scanner_wire
        self.oversized_provider_output = oversized_provider_output
        self.provider_arguments: tuple[str, ...] | None = None
        self.provider_host_environment: dict[str, str] | None = None
        self.provider_process: subprocess.Popen[bytes] | None = None
        self.prepare_arguments: tuple[str, ...] | None = None
        self.cleanup_arguments: tuple[str, ...] | None = None
        self.events: list[str] = []
        self.cleanup_called = False
        self.scanner_called = False

    def __call__(self, arguments, **options):
        arguments = tuple(arguments)
        if arguments[-2:] == (
            "/credential-store",
            str(self.contract.container_credential_root),
        ):
            self.prepare_arguments = arguments
            self.events.append("prepare")
            script = "pass"
        elif arguments[-len(self.contract.official_cli_arguments) :] == (
            self.contract.official_cli_arguments
        ):
            self.provider_arguments = arguments
            self.provider_host_environment = dict(options["env"])
            self.events.append("provider")
            script = self._provider_script()
        elif len(arguments) >= 4 and arguments[-4] == self.contract.provider.value:
            self.scanner_called = True
            self.events.append("scanner")
            wire = (
                b"invalid-scanner-wire"
                if self.invalid_scanner_wire
                else _secret_wire(self.secret_values)
            )
            script = f"import sys;sys.stdout.buffer.write({wire!r});sys.stdout.flush()"
        else:
            self.cleanup_called = True
            self.cleanup_arguments = arguments
            self.events.append("cleanup")
            script = "pass"
        process = subprocess.Popen([sys.executable, "-I", "-c", script], **options)
        if self.provider_arguments == arguments:
            self.provider_process = process
        return process

    def _provider_script(self) -> str:
        if self.oversized_provider_output:
            return "import sys;sys.stdout.buffer.write(b'x'*(64*1024+1));sys.stdout.buffer.flush()"
        if self.contract.provider is AgentProvider.CLAUDE_CODE:
            if self.invalid_provider_contract:
                return (
                    "import sys;"
                    "sys.stdout.write('Open https://evil.example/cai/oauth/"
                    "authorize?state=test \\n');sys.stdout.flush();"
                    "raise SystemExit(9)"
                )
            authorization_prompt = f"Open {_claude_authorization_url()} \n"
            return (
                "import sys;"
                f"sys.stdout.write({authorization_prompt!r});"
                "sys.stdout.flush();"
                "handoff=sys.stdin.buffer.readline();"
                "raise SystemExit(0 if handoff=="
                "b'authorization-code-123456789-abcdefghijklmnop#"
                "state-value-123456789-abcdefghijklmnopqrstuvwxyz\\n' else 7)"
            )
        initialized = {
            "id": 1,
            "result": {
                "userAgent": self.contract.codex_app_server_user_agent,
                "codexHome": "/credential-store/.codex",
                "platformFamily": "unix",
                "platformOs": "linux",
            },
        }
        if self.invalid_provider_contract:
            initialized["result"]["userAgent"] = "unadmitted-client/0"
        prompt = {
            "id": 2,
            "result": {
                "type": "chatgptDeviceCode",
                "loginId": "12345678-1234-1234-1234-123456789abc",
                "verificationUrl": "https://auth.openai.com/codex/device",
                "userCode": "ABCD-12345",
            },
        }
        completed = {
            "method": "account/login/completed",
            "params": {
                "loginId": "12345678-1234-1234-1234-123456789abc",
                "success": True,
                "error": None,
            },
        }
        return (
            "import json,sys;"
            "json.loads(sys.stdin.readline());"
            f"print({json.dumps(initialized)!r},flush=True);"
            "json.loads(sys.stdin.readline());json.loads(sys.stdin.readline());"
            f"print({json.dumps(prompt)!r},flush=True);"
            f"print({json.dumps(completed)!r},flush=True);"
            "sys.stdin.buffer.read()"
        )


def _secret_wire(values: tuple[bytes, ...]) -> bytes:
    result = bytearray(b"AML-OAUTH-SECRETS-V1\x00")
    result.extend(struct.pack(">H", len(values)))
    for value in values:
        result.extend(struct.pack(">I", len(value)))
        result.extend(value)
    return bytes(result)


class _RegisteredBootstrap:
    def __init__(self, plan, registrar: CredentialSecretRegistrar) -> None:
        self.target = plan.target
        self.work_timeout_seconds = 120
        self._plan = plan
        self._registrar = registrar
        self.arguments: tuple[str, ...] | None = None

    def execute(self, *, arguments: tuple[str, ...]):
        from agent_memory_lab.authentication import (
            CredentialBootstrapEvidence,
            DestroyableCredentialSecretOwner,
        )

        self.arguments = arguments
        registration = self._registrar.register(
            owner=DestroyableCredentialSecretOwner((bytearray(b"synthetic-initial-access-token"),)),
            generation=CredentialSecretGeneration.INITIAL_BOOTSTRAP,
            generation_id="bootstrap-task-1",
        )
        return CredentialBootstrapEvidence.registered(
            plan=self._plan,
            secret_registration=registration,
            credential_materialized_in_isolated_store=True,
            ambient_provider_credential_source_read=False,
            project_credential_source_read=True,
            host_credential_source_mounted=False,
            project_credential_source_persisted=True,
            raw_credential_values_persisted_in_run_artifacts=False,
            raw_process_output_persisted=False,
            bounded_secret_buffers_cleared=True,
        )


class _FakeInteraction:
    def open_official_url(self, authorization_url: str) -> bool:
        return authorization_url.startswith("https://")

    def read_claude_one_time_handoff(
        self,
        maximum_bytes: int,
        *,
        timeout_seconds: float,
    ) -> bytearray:
        assert maximum_bytes == 16 * 1024
        assert timeout_seconds > 0
        return bytearray(
            b"authorization-code-123456789-abcdefghijklmnop#"
            b"state-value-123456789-abcdefghijklmnopqrstuvwxyz"
        )

    def present_codex_device_code(
        self,
        *,
        verification_url: str,
        user_code: str,
        timeout_seconds: float,
    ) -> bool:
        assert timeout_seconds > 0
        return verification_url == "https://auth.openai.com/codex/device" and bool(user_code)


class _FakeDockerOAuthTransport:
    def __init__(
        self,
        *,
        initial_values: tuple[bytes, ...] = (),
        rotation_values: tuple[bytes, ...] = (),
    ) -> None:
        self._initial_values = initial_values
        self._rotation_values = rotation_values
        self.bootstrap_request = None
        self.rotation_request = None
        self.read_result: BoundedCredentialSecretRead | None = None

    def bootstrap(
        self,
        *,
        request,
        interaction,
        transient_secret_registrar,
    ) -> BoundedCredentialSecretRead:
        assert isinstance(interaction, _FakeInteraction)
        assert transient_secret_registrar is not None
        self.bootstrap_request = request
        self.read_result = BoundedCredentialSecretRead.from_mutable_values(
            tuple(bytearray(value) for value in self._initial_values),
            credential_file_validated=True,
            transport_processes_reaped=True,
            provider_output_buffers_cleared=True,
            raw_process_output_persisted=False,
        )
        return self.read_result

    def read_current_credentials(self, *, request) -> BoundedCredentialSecretRead:
        self.rotation_request = request
        self.read_result = BoundedCredentialSecretRead.from_mutable_values(
            tuple(bytearray(value) for value in self._rotation_values),
            credential_file_validated=True,
            transport_processes_reaped=True,
            provider_output_buffers_cleared=True,
            raw_process_output_persisted=False,
        )
        return self.read_result


def _claude_contract() -> OfficialOAuthMaterializationContract:
    return OfficialOAuthMaterializationContract(
        provider=AgentProvider.CLAUDE_CODE,
        profile_contract_id=CLAUDE_PROFILE_ID,
        requested_scopes=CLAUDE_SUBSCRIPTION_SCOPES,
        bootstrap_method=CredentialBootstrapMethod.OFFICIAL_BROWSER_CODE_ASSISTED,
    )


def _codex_contract() -> OfficialOAuthMaterializationContract:
    return OfficialOAuthMaterializationContract(
        provider=AgentProvider.CODEX,
        profile_contract_id=CODEX_PROFILE_ID,
        requested_scopes=("openid", "profile"),
        bootstrap_method=CredentialBootstrapMethod.OFFICIAL_BROWSER_CODE_ASSISTED,
        codex_native_executable=CODEX_EXECUTABLE,
        codex_app_server_user_agent=(
            "agent-memory-lab/0.144.1 (Debian 12.0.0; aarch64) unknown (agent-memory-lab; v8.1)"
        ),
    )


def _readiness(
    contract: OfficialOAuthMaterializationContract,
) -> CredentialMaterializerReadinessRequest:
    return CredentialMaterializerReadinessRequest(
        provider=contract.provider,
        profile_contract_id=contract.profile_contract_id,
        profile_content_sha256=contract.profile_content_sha256,
        requested_scopes=contract.requested_scopes,
        bootstrap_method=contract.bootstrap_method,
    )


def _plan(contract: OfficialOAuthMaterializationContract):
    identity = CodingTaskGatewayIdentity(
        identity_id=f"gateway-{contract.provider.value}",
        coding_task_id="task-1",
        provider=contract.provider,
    )
    target = ContainerCredentialStoreTarget(
        agent_container_id="c" * 64,
        gateway_identity=identity,
    )
    return build_provider_credential_plan(
        identity=identity,
        target=target,
        profile_contract_id=contract.profile_contract_id,
        profile_content_sha256=contract.profile_content_sha256,
        requested_scopes=contract.requested_scopes,
        bootstrap_method=contract.bootstrap_method,
    )


def _plan_and_registrar(contract: OfficialOAuthMaterializationContract):
    plan = _plan(contract)
    secret_filter = RejectingExactValueRunRecordSecretFilter()
    registrar = CredentialSecretRegistrar(
        secret_filter.credential_secret_registry_capability(),
        registration_context_sha256=credential_registration_context_sha256(plan),
    )
    return plan, registrar, secret_filter
