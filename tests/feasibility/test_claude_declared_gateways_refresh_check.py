from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import fields, replace
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from tools.feasibility_checks._support.atomic_declared_gateway import (
    ATOMIC_GATEWAY_PAIR_SCHEMA_VERSION,
    GATEWAY_ATTEMPT_SCHEMA_VERSION,
    AtomicGatewayAttemptEvidence,
    AtomicGatewayAttemptPairEvidence,
    AtomicGatewayKind,
    AtomicGatewaySubstrateEvidence,
)
from tools.feasibility_checks._support.controlled_dns_forwarder import (
    ControlledDnsProbeEvidence,
)
from tools.feasibility_checks._support.isolated_docker_client import IsolatedDockerClient
from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh import (
    check as claude_check,
)
from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh.check import (
    CLAUDE_CONFIG_DIRECTORY,
    CLAUDE_CREDENTIAL_PATH,
    CLAUDE_OAUTH_OPEN_GATES,
    PINNED_IMAGE,
    ClaudeCredentialFreeContainerEvidence,
    ClaudeCredentialFreeHarnessEvidence,
    ClaudeCredentialFreeProbeEvidence,
    build_claude_agent_container_create_arguments,
    build_claude_attempt_exec_arguments,
    build_claude_credential_free_probe_arguments,
    build_claude_subscription_login_arguments,
    parse_claude_credential_free_probe_output,
    run_credential_free_claude_container_probe,
    run_credential_free_harness,
    summarize_credential_free_harness,
)
from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh.credential_store import (  # noqa: E501
    CLAUDE_CREDENTIAL_STORE_ROOT_CAPABILITIES,
    CLAUDE_CREDENTIAL_STORE_TMPFS_OPTIONS,
)

IMAGE_CONTENT_ID = "sha256:" + "a" * 64


def test_agent_container_is_private_tmpfs_only_and_has_no_host_credential_surface() -> None:
    arguments = build_claude_agent_container_create_arguments(
        container_name="claude-agent-one",
        image_content_id=IMAGE_CONTENT_ID,
        network_name="claude-agent-internal",
        dns_forwarder_ipv4="172.28.0.53",
    )

    assert arguments[:2] == ("create", "--name")
    assert arguments[arguments.index("--network") + 1] == "claude-agent-internal"
    assert arguments[arguments.index("--user") + 1] == "10001:10001"
    assert arguments[arguments.index("--pull") + 1] == "never"
    assert arguments[arguments.index("--ipc") + 1] == "none"
    assert arguments[arguments.index("--cap-drop") + 1] == "ALL"
    assert (
        tuple(arguments[index + 1] for index, value in enumerate(arguments) if value == "--cap-add")
        == CLAUDE_CREDENTIAL_STORE_ROOT_CAPABILITIES
    )
    assert arguments.count("--tmpfs") == 5
    assert CLAUDE_CREDENTIAL_STORE_TMPFS_OPTIONS in arguments
    assert "/dev/mqueue:ro,nosuid,nodev,noexec,mode=0555" in arguments
    assert f"CLAUDE_CONFIG_DIR={CLAUDE_CONFIG_DIRECTORY}" in arguments
    assert f"CLAUDE_SECURESTORAGE_CONFIG_DIR={CLAUDE_CONFIG_DIRECTORY}" in arguments
    assert CLAUDE_CREDENTIAL_PATH not in arguments
    assert "--mount" not in arguments
    assert "--volume" not in arguments
    assert "-v" not in arguments
    assert arguments[-3:] == (
        "node",
        "-e",
        "setInterval(() => {}, 2147483647);",
    )

    joined = "\n".join(arguments)
    assert "/Users/" not in joined
    assert "~/.claude" not in joined
    assert "ANTHROPIC_API_KEY" not in joined
    assert "ANTHROPIC_AUTH_TOKEN" not in joined
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in joined
    assert "accessToken" not in joined
    assert "refreshToken" not in joined


@pytest.mark.parametrize(
    "overrides",
    (
        {"container_name": "../escape"},
        {"image_content_id": "provider:latest"},
        {"network_name": "--network=host"},
        {"dns_forwarder_ipv4": "8.8.8.8"},
    ),
)
def test_agent_container_builder_rejects_untrusted_docker_values(
    overrides: dict[str, str],
) -> None:
    arguments = {
        "container_name": "claude-agent-one",
        "image_content_id": IMAGE_CONTENT_ID,
        "network_name": "claude-agent-internal",
        "dns_forwarder_ipv4": "172.28.0.53",
    }
    arguments.update(overrides)

    with pytest.raises(ValueError):
        build_claude_agent_container_create_arguments(**arguments)


def test_two_attempt_commands_use_one_explicit_session_and_separate_declared_gateways() -> None:
    session_id = UUID("12345678-1234-4234-8234-123456789abc")
    first = build_claude_attempt_exec_arguments(
        container_name="claude-agent-one",
        model_gateway_name="claude-model-gateway",
        oauth_gateway_name="claude-oauth-gateway",
        session_id=session_id,
        attempt_number=1,
        prompt="first public prompt",
    )
    second = build_claude_attempt_exec_arguments(
        container_name="claude-agent-one",
        model_gateway_name="claude-model-gateway",
        oauth_gateway_name="claude-oauth-gateway",
        session_id=session_id,
        attempt_number=2,
        prompt="sanitized public feedback",
    )

    for arguments in (first, second):
        assert arguments[:3] == ("exec", "--workdir", "/workspace")
        assert "ANTHROPIC_BASE_URL=http://claude-model-gateway:8080" in arguments
        assert "HTTPS_PROXY=http://claude-oauth-gateway:8082" in arguments
        assert "HTTP_PROXY=http://claude-oauth-gateway:8082" in arguments
        assert "NO_PROXY=claude-model-gateway" in arguments
        assert "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1" in arguments
        assert "DISABLE_AUTOUPDATER=1" in arguments
        assert "--fork-session" not in arguments
        assert "--no-session-persistence" not in arguments
        assert arguments[arguments.index("--tools") + 1] == ""

    assert first[first.index("--session-id") + 1] == str(session_id)
    assert "--resume" not in first
    assert second[second.index("--resume") + 1] == str(session_id)
    assert "--session-id" not in second
    assert first[-1] == "first public prompt"
    assert second[-1] == "sanitized public feedback"


@pytest.mark.parametrize(
    "overrides",
    (
        {"model_gateway_name": "same", "oauth_gateway_name": "same"},
        {"session_id": UUID("12345678-1234-1234-8234-123456789abc")},
        {"attempt_number": True},
        {"attempt_number": 3},
        {"prompt": ""},
        {"prompt": "contains\x00null"},
    ),
)
def test_attempt_builder_rejects_ambiguous_identity_or_unbounded_input(
    overrides: dict[str, object],
) -> None:
    arguments: dict[str, object] = {
        "container_name": "claude-agent-one",
        "model_gateway_name": "claude-model-gateway",
        "oauth_gateway_name": "claude-oauth-gateway",
        "session_id": UUID("12345678-1234-4234-8234-123456789abc"),
        "attempt_number": 1,
        "prompt": "public prompt",
    }
    arguments.update(overrides)

    with pytest.raises(ValueError):
        build_claude_attempt_exec_arguments(**arguments)


def test_credential_free_probe_parses_provider_output_inside_the_container() -> None:
    arguments = build_claude_credential_free_probe_arguments(container_name="claude-agent-one")

    assert arguments[:4] == ("exec", "--user", "10001:10001", "claude-agent-one")
    assert arguments[4:6] == ("node", "-e")
    script = arguments[-1]
    assert "claude" in script
    assert "--version" in script
    assert "auth', 'status', '--json" in script
    assert "auth', 'login" not in script
    assert "setup-token" not in script
    assert "'-p'" not in script
    assert "before.dev" in script
    assert "before.ino" in script
    assert "before.nlink" in script
    assert "before.mtimeMs" in script
    assert "before.ctimeMs" in script
    assert "fs.fstatSync(descriptor)" in script
    assert "'/proc/self/fd/' + descriptor" in script
    assert "afterDescriptor" in script
    assert "afterPath" in script

    evidence = parse_claude_credential_free_probe_output(
        json.dumps(
            {
                "agent_privilege_capability_sets_empty": True,
                "auth_status_logged_out": True,
                "claude_version_matches": True,
                "credential_absent_after": True,
                "credential_absent_before": True,
                "credential_store_private": True,
                "outside_writable_roots_unchanged": True,
                "provider_environment_absent": True,
            }
        )
    )

    assert evidence == ClaudeCredentialFreeProbeEvidence(
        agent_privilege_capability_sets_empty=True,
        auth_status_logged_out=True,
        claude_version_matches=True,
        credential_absent_after=True,
        credential_absent_before=True,
        credential_store_private=True,
        outside_writable_roots_unchanged=True,
        provider_environment_absent=True,
    )


@pytest.mark.parametrize(
    "payload",
    (
        {},
        {
            "agent_privilege_capability_sets_empty": True,
            "auth_status_logged_out": True,
            "claude_version_matches": True,
            "credential_absent_after": True,
            "credential_absent_before": True,
            "credential_store_private": True,
            "outside_writable_roots_unchanged": True,
        },
        {
            "agent_privilege_capability_sets_empty": True,
            "auth_status_logged_out": True,
            "claude_version_matches": True,
            "credential_absent_after": True,
            "credential_absent_before": True,
            "credential_store_private": True,
            "outside_writable_roots_unchanged": True,
            "provider_environment_absent": 1,
        },
        {
            "agent_privilege_capability_sets_empty": True,
            "auth_status_logged_out": True,
            "claude_version_matches": True,
            "credential_absent_after": True,
            "credential_absent_before": True,
            "credential_store_private": True,
            "outside_writable_roots_unchanged": True,
            "provider_environment_absent": True,
            "unexpected": False,
        },
    ),
)
def test_credential_free_probe_parser_fails_closed_on_schema_drift(
    payload: dict[str, object],
) -> None:
    with pytest.raises(ValueError, match="evidence is invalid"):
        parse_claude_credential_free_probe_output(json.dumps(payload))


def test_credential_free_container_probe_uses_the_seal_boundary_and_proves_cleanup(
    tmp_path: Path,
) -> None:
    container_id = "f" * 64
    observed: list[tuple[str, ...]] = []

    def docker_boundary(command: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        arguments = tuple(command[1:])
        observed.append(arguments)
        if arguments[0] == "create":
            return subprocess.CompletedProcess(command, 0, container_id + "\n", "")
        if arguments[0] == "start":
            return subprocess.CompletedProcess(command, 0, "", "")
        if arguments[0] == "exec" and "initialize" in arguments:
            return subprocess.CompletedProcess(command, 0, '{"initialized":true}', "")
        if arguments[0] == "exec" and "active_process_count" in arguments[-1]:
            return subprocess.CompletedProcess(command, 0, '{"active_process_count":0}', "")
        if arguments[0] == "exec" and "dev_mqueue_write_denied" in arguments[-1]:
            return subprocess.CompletedProcess(
                command,
                0,
                json.dumps(
                    {
                        "dev_mqueue_write_denied": True,
                        "dev_shm_absent": True,
                        "dev_write_denied": True,
                    }
                ),
                "",
            )
        if arguments[0] == "exec":
            return subprocess.CompletedProcess(
                command,
                0,
                json.dumps(
                    {
                        "agent_privilege_capability_sets_empty": True,
                        "auth_status_logged_out": True,
                        "claude_version_matches": True,
                        "credential_absent_after": True,
                        "credential_absent_before": True,
                        "credential_store_private": True,
                        "outside_writable_roots_unchanged": True,
                        "provider_environment_absent": True,
                    }
                ),
                "",
            )
        if arguments[:2] == ("rm", "--force"):
            return subprocess.CompletedProcess(command, 0, container_id + "\n", "")
        if arguments[0] == "ps":
            return subprocess.CompletedProcess(command, 0, "", "")
        raise AssertionError(arguments)

    docker = IsolatedDockerClient(tmp_path / "docker-client", runner=docker_boundary)

    evidence = run_credential_free_claude_container_probe(
        docker,
        container_name="claude-agent-one",
        image_content_id=IMAGE_CONTENT_ID,
    )

    assert evidence == ClaudeCredentialFreeContainerEvidence(
        probe=ClaudeCredentialFreeProbeEvidence(
            agent_privilege_capability_sets_empty=True,
            auth_status_logged_out=True,
            claude_version_matches=True,
            credential_absent_after=True,
            credential_absent_before=True,
            credential_store_private=True,
            outside_writable_roots_unchanged=True,
            provider_environment_absent=True,
        ),
        device_write_lockdown_proven=True,
        active_process_count_at_seal=0,
        host_credential_source_absent=True,
        container_removed=True,
    )
    all_arguments = "\n".join("\n".join(call) for call in observed)
    assert "auth\nlogin" not in all_arguments
    assert "setup-token" not in all_arguments
    assert "\n-p\n" not in all_arguments


def test_credential_free_harness_reuses_shared_atomic_dns_and_seal_evidence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    container = _passing_container_evidence()
    atomic = _passing_atomic_gateway_evidence()
    dns = ControlledDnsProbeEvidence(
        **{
            field.name: 5 if field.name == "denied_query_count_after_lockdown" else True
            for field in fields(ControlledDnsProbeEvidence)
        }
    )
    monkeypatch.setattr(
        claude_check,
        "run_credential_free_claude_container_probe",
        lambda *args, **kwargs: container,
    )
    monkeypatch.setattr(
        claude_check,
        "run_credential_free_atomic_gateway_probe",
        lambda *args, **kwargs: atomic,
    )
    monkeypatch.setattr(
        claude_check,
        "run_credential_free_controlled_dns_probe",
        lambda *args, **kwargs: dns,
    )
    docker = IsolatedDockerClient(tmp_path / "docker-client", runner=lambda *a, **k: None)

    evidence = run_credential_free_harness(
        docker,
        image_content_id=IMAGE_CONTENT_ID,
        container_name="claude-agent-one",
        close_timeout_seconds=30,
    )

    assert evidence == ClaudeCredentialFreeHarnessEvidence(
        container=container,
        shared_atomic_gateway_substrate_proven=True,
        controlled_dns_lockdown_substrate_proven=True,
        oauth_refresh_gate="OPEN",
        open_gates=CLAUDE_OAUTH_OPEN_GATES,
    )
    assert "claude_model_route" in evidence.open_gates
    assert "claude_refresh_route_and_rotation" in evidence.open_gates
    assert "independent_agent_and_close_deadline_evidence" in evidence.open_gates


def test_credential_free_summary_cannot_misreport_oauth_as_closed() -> None:
    summary = summarize_credential_free_harness(
        ClaudeCredentialFreeHarnessEvidence(
            container=_passing_container_evidence(),
            shared_atomic_gateway_substrate_proven=True,
            controlled_dns_lockdown_substrate_proven=True,
            oauth_refresh_gate="OPEN",
            open_gates=CLAUDE_OAUTH_OPEN_GATES,
        )
    )

    assert summary == {
        "schema_version": "agent-memory-lab.claude-declared-gateways-refresh/v1",
        "check": "container_execution_claude_declared_gateways_refresh",
        "status": "credential_free_passed_oauth_open",
        "checks": {
            "agent_privilege_capability_sets_empty": True,
            "active_process_count_zero_at_seal": True,
            "auth_status_logged_out": True,
            "claude_version_matches": True,
            "container_removed": True,
            "controlled_dns_lockdown_substrate_proven": True,
            "credential_absent": True,
            "credential_store_private": True,
            "device_write_lockdown_proven": True,
            "host_credential_source_absent": True,
            "outside_writable_roots_unchanged": True,
            "provider_environment_absent": True,
            "shared_atomic_gateway_substrate_proven": True,
        },
        "oauth_refresh_gate": "OPEN",
        "open_gates": list(CLAUDE_OAUTH_OPEN_GATES),
    }

    with pytest.raises(ValueError, match="cannot close"):
        ClaudeCredentialFreeHarnessEvidence(
            container=_passing_container_evidence(),
            shared_atomic_gateway_substrate_proven=True,
            controlled_dns_lockdown_substrate_proven=True,
            oauth_refresh_gate="CLOSED",
            open_gates=CLAUDE_OAUTH_OPEN_GATES,
        )

    with pytest.raises(ValueError, match="must be proven"):
        replace(
            ClaudeCredentialFreeHarnessEvidence(
                container=_passing_container_evidence(),
                shared_atomic_gateway_substrate_proven=True,
                controlled_dns_lockdown_substrate_proven=True,
                oauth_refresh_gate="OPEN",
                open_gates=CLAUDE_OAUTH_OPEN_GATES,
            ),
            shared_atomic_gateway_substrate_proven=False,
        )


def _passing_container_evidence() -> ClaudeCredentialFreeContainerEvidence:
    return ClaudeCredentialFreeContainerEvidence(
        probe=ClaudeCredentialFreeProbeEvidence(
            agent_privilege_capability_sets_empty=True,
            auth_status_logged_out=True,
            claude_version_matches=True,
            credential_absent_after=True,
            credential_absent_before=True,
            credential_store_private=True,
            outside_writable_roots_unchanged=True,
            provider_environment_absent=True,
        ),
        device_write_lockdown_proven=True,
        active_process_count_at_seal=0,
        host_credential_source_absent=True,
        container_removed=True,
    )


def _gateway_attempt(kind: AtomicGatewayKind, ordinal: int) -> AtomicGatewayAttemptEvidence:
    is_model = kind is AtomicGatewayKind.MODEL
    provider_request_count = 1
    stream_request_count = 1 if is_model else 0
    return AtomicGatewayAttemptEvidence(
        schema_version=GATEWAY_ATTEMPT_SCHEMA_VERSION,
        gateway_kind=kind,
        attempt_id=f"attempt-{ordinal}",
        grant_transitions=("ACTIVE", "REVOKING", "REVOKED"),
        request_count=provider_request_count + stream_request_count,
        provider_request_count=provider_request_count,
        feasibility_probe_request_count=0,
        stream_probe_request_count=stream_request_count,
        denied_request_count=3 if is_model else 2,
        usage_event_count=2 if is_model else 0,
        active_request_count_at_revoke=1 if is_model else 0,
        cancelled_inflight_request_count=1 if is_model else 0,
        late_usage_count=1 if is_model else 0,
        active_request_count_at_seal=0,
        streams_drained=True,
        sealed=True,
    )


def _passing_atomic_gateway_evidence() -> AtomicGatewaySubstrateEvidence:
    model = tuple(_gateway_attempt(AtomicGatewayKind.MODEL, n) for n in (1, 2))
    oauth = tuple(_gateway_attempt(AtomicGatewayKind.OAUTH, n) for n in (1, 2))
    pairs = tuple(
        AtomicGatewayAttemptPairEvidence(
            schema_version=ATOMIC_GATEWAY_PAIR_SCHEMA_VERSION,
            attempt_id=f"attempt-{n}",
            agent_phase_timeout_seconds=7200,
            grant_state="REVOKED",
            grant_transitions=("ACTIVE", "REVOKING", "REVOKED"),
            model=model[n - 1],
            oauth=oauth[n - 1],
        )
        for n in (1, 2)
    )
    return AtomicGatewaySubstrateEvidence(
        attempt_ids=("attempt-1", "attempt-2"),
        attempt_pairs=pairs,
        one_shared_gateway_deployment=True,
        atomic_revoke_proven_for_attempts=(True, True),
        model_wrong_path_denied_for_attempts=(True, True),
        model_wrong_method_denied_for_attempts=(True, True),
        oauth_wrong_authority_denied_for_attempts=(True, True),
        model_attempts=model,
        oauth_attempts=oauth,
        direct_model_route_denied=True,
        direct_oauth_route_denied=True,
        general_network_denied=True,
        gateway_removed=True,
        usage_source_removed=True,
        agent_removed=True,
        networks_removed=True,
    )


def test_real_credential_free_claude_probe_when_pinned_image_is_available(
    tmp_path: Path,
) -> None:
    docker_executable = shutil.which("docker")
    if docker_executable is None:
        pytest.skip("Docker CLI is unavailable")
    docker = IsolatedDockerClient(
        tmp_path / "real-docker-client",
        docker_executable=docker_executable,
    )
    try:
        daemon = docker.run("version", "--format", "{{.Server.Version}}", check=False)
        image = docker.resolve_local_image(PINNED_IMAGE)
    except (RuntimeError, subprocess.SubprocessError):
        pytest.skip("local Docker fixture is unavailable")
    if daemon.returncode != 0 or image is None:
        pytest.skip("local Docker fixture is unavailable")

    evidence = run_credential_free_claude_container_probe(
        docker,
        container_name=f"aml-claude-free-{uuid4().hex[:12]}",
        image_content_id=image.content_id,
    )

    assert evidence.probe == _passing_container_evidence().probe
    assert evidence.active_process_count_at_seal == 0
    assert evidence.device_write_lockdown_proven is True
    assert evidence.container_removed is True


def test_subscription_bootstrap_uses_only_the_official_claudeai_login_through_oauth_gateway() -> (
    None
):
    arguments = build_claude_subscription_login_arguments(
        container_name="claude-agent-one",
        oauth_gateway_name="claude-oauth-gateway",
    )

    assert arguments == (
        "exec",
        "--interactive",
        "--env",
        "HTTPS_PROXY=http://claude-oauth-gateway:8082",
        "--env",
        "HTTP_PROXY=http://claude-oauth-gateway:8082",
        "claude-agent-one",
        "claude",
        "auth",
        "login",
        "--claudeai",
    )
    joined = "\n".join(arguments)
    assert "--console" not in arguments
    assert "setup-token" not in arguments
    assert "accessToken" not in joined
    assert "refreshToken" not in joined
