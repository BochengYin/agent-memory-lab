from __future__ import annotations

import json

import pytest

from tools.feasibility_checks.claude_oauth_authority_compatibility import (
    check as authority_check,
)
from tools.feasibility_checks.claude_oauth_authority_compatibility.check import (
    CLAUDE_OAUTH_AUTHORITY,
    CLAUDE_OAUTH_TOKEN_PATH,
    COMPATIBILITY_EVIDENCE_SCHEMA_VERSION,
    SYNTHETIC_REQUEST_BODY,
    TRANSPORT_EVIDENCE_SCHEMA_VERSION,
    ClaudeOAuthAuthorityCompatibilityEvidence,
    ClaudeOAuthAuthorityProbeFailed,
    ClaudeOAuthAuthorityProbeFailureKind,
    agent_container_inspection_is_exact,
    build_transport_probe_docker_arguments,
    compatibility_evidence_payload,
    main,
    parse_transport_evidence,
    run_credential_free_claude_oauth_authority_probe,
)


def test_transport_evidence_binds_exact_claude_authority_tls_and_token_post() -> None:
    evidence = parse_transport_evidence(
        json.dumps(
            {
                "authority": "platform.claude.com:443",
                "connect_tunnel_established": True,
                "credentials_supplied": False,
                "response_body_read_or_persisted": False,
                "response_headers_persisted": False,
                "schema_version": ("agent-memory-lab.claude-oauth-authority-transport/v1"),
                "tls_peer_verified": True,
                "token_path": "/v1/oauth/token",
                "token_post_status_class": "4xx",
            },
            separators=(",", ":"),
            sort_keys=True,
        )
    )

    assert evidence.authority == CLAUDE_OAUTH_AUTHORITY
    assert evidence.token_path == CLAUDE_OAUTH_TOKEN_PATH
    assert evidence.schema_version == TRANSPORT_EVIDENCE_SCHEMA_VERSION
    assert evidence.connect_tunnel_established is True
    assert evidence.tls_peer_verified is True
    assert evidence.token_post_status_class == "4xx"
    assert evidence.credentials_supplied is False
    assert evidence.response_body_read_or_persisted is False
    assert evidence.response_headers_persisted is False


def test_transport_probe_uses_one_fixed_credential_free_request() -> None:
    container_id = "a" * 64

    arguments = build_transport_probe_docker_arguments(container_id)
    source = arguments[-2]

    assert arguments[:5] == (
        "exec",
        "--user",
        "10001:10001",
        container_id,
        "/usr/local/bin/node",
    )
    assert arguments[-3] == "-e"
    assert arguments[-1] == "oauth"
    assert SYNTHETIC_REQUEST_BODY == ("grant_type=agent_memory_lab_credential_free_probe")
    assert "platform.claude.com:443" in source
    assert "/v1/oauth/token" in source
    assert SYNTHETIC_REQUEST_BODY in source
    assert "rejectUnauthorized: true" in source
    assert "authorization" not in source.lower()
    assert "code=" not in source.lower()
    assert "state=" not in source.lower()
    assert "token=" not in source.lower()

    with pytest.raises(ValueError, match="container"):
        build_transport_probe_docker_arguments("gateway-by-name")


def test_compatibility_evidence_requires_exact_route_counts_and_cleanup() -> None:
    transport = parse_transport_evidence(
        json.dumps(
            {
                "authority": CLAUDE_OAUTH_AUTHORITY,
                "connect_tunnel_established": True,
                "credentials_supplied": False,
                "response_body_read_or_persisted": False,
                "response_headers_persisted": False,
                "schema_version": TRANSPORT_EVIDENCE_SCHEMA_VERSION,
                "tls_peer_verified": True,
                "token_path": CLAUDE_OAUTH_TOKEN_PATH,
                "token_post_status_class": "4xx",
            },
            separators=(",", ":"),
            sort_keys=True,
        )
    )

    evidence = ClaudeOAuthAuthorityCompatibilityEvidence(
        schema_version=COMPATIBILITY_EVIDENCE_SCHEMA_VERSION,
        transport=transport,
        oauth_received_request_count=1,
        oauth_provider_request_count=1,
        oauth_denied_request_count=0,
        model_provider_request_count=0,
        gateway_raw_headers_or_bodies_persisted=False,
        gateway_raw_authorization_material_persisted=False,
        model_requests_started=False,
        cleanup_proven=True,
    )

    assert compatibility_evidence_payload(evidence) == {
        "authority": "platform.claude.com:443",
        "cleanup_proven": True,
        "credentials_supplied": False,
        "gateway_raw_authorization_material_persisted": False,
        "gateway_raw_headers_or_bodies_persisted": False,
        "model_provider_request_count": 0,
        "model_requests_started": False,
        "oauth_denied_request_count": 0,
        "oauth_provider_request_count": 1,
        "oauth_received_request_count": 1,
        "response_body_read_or_persisted": False,
        "response_headers_persisted": False,
        "schema_version": ("agent-memory-lab.claude-oauth-authority-compatibility/v1"),
        "tls_peer_verified": True,
        "token_path": "/v1/oauth/token",
        "token_post_status_class": "4xx",
    }

    with pytest.raises(ValueError, match="route counts"):
        ClaudeOAuthAuthorityCompatibilityEvidence(
            schema_version=COMPATIBILITY_EVIDENCE_SCHEMA_VERSION,
            transport=transport,
            oauth_received_request_count=1,
            oauth_provider_request_count=0,
            oauth_denied_request_count=1,
            model_provider_request_count=0,
            gateway_raw_headers_or_bodies_persisted=False,
            gateway_raw_authorization_material_persisted=False,
            model_requests_started=False,
            cleanup_proven=True,
        )


def test_live_authority_probe_requires_explicit_ack_before_any_runtime_work() -> None:
    with pytest.raises(ClaudeOAuthAuthorityProbeFailed) as raised:
        run_credential_free_claude_oauth_authority_probe(
            acknowledge_external_credential_free_request=False,
        )

    assert raised.value.kind is ClaudeOAuthAuthorityProbeFailureKind.EXPLICIT_ACK_REQUIRED
    assert raised.value.cleanup_proven is True


def test_cli_without_ack_is_fixed_and_has_no_runtime_side_effect(
    capsys: pytest.CaptureFixture[str],
) -> None:
    return_code = main(())

    assert return_code == 2
    assert json.loads(capsys.readouterr().out) == {
        "check": "claude_oauth_authority_compatibility",
        "cleanup_proven": True,
        "failure_kind": "explicit_ack_required",
        "schema_version": ("agent-memory-lab.claude-oauth-authority-compatibility-result/v1"),
        "status": "blocked",
    }


def test_agent_inspection_binds_fc9_isolation_network_and_cleanup_identity() -> None:
    container_id = "a" * 64
    image_content_id = "sha256:" + "b" * 64
    network_id = "c" * 64
    network_name = "aml-claude-authority-internal-fixture"
    payload = [
        {
            "Config": {
                "Cmd": [
                    "/usr/local/bin/node",
                    "-e",
                    "setInterval(() => {}, 10000)",
                ],
                "Env": ["PATH=/usr/local/bin:/usr/bin"],
                "Image": image_content_id,
                "Labels": {"agent-memory-lab.feasibility-owner": "fixture-scope"},
                "User": "10001:10001",
            },
            "HostConfig": {
                "Binds": None,
                "CapAdd": None,
                "CapDrop": ["ALL"],
                "Memory": 128 * 1024 * 1024,
                "NanoCpus": 500_000_000,
                "NetworkMode": network_name,
                "PidsLimit": 32,
                "PortBindings": {},
                "Privileged": False,
                "PublishAllPorts": False,
                "ReadonlyRootfs": True,
                "SecurityOpt": ["no-new-privileges"],
            },
            "Id": container_id,
            "Image": image_content_id,
            "Mounts": [],
            "Name": "/aml-claude-authority-agent-fixture",
            "NetworkSettings": {
                "Networks": {
                    network_name: {"NetworkID": network_id},
                }
            },
            "State": {"Running": True},
        }
    ]

    assert agent_container_inspection_is_exact(
        serialized=json.dumps(payload),
        container_id=container_id,
        container_name="aml-claude-authority-agent-fixture",
        image_content_id=image_content_id,
        ownership_scope="fixture-scope",
        internal_network_name=network_name,
        internal_network_id=network_id,
    )

    payload[0]["HostConfig"]["ReadonlyRootfs"] = False
    assert not agent_container_inspection_is_exact(
        serialized=json.dumps(payload),
        container_id=container_id,
        container_name="aml-claude-authority-agent-fixture",
        image_content_id=image_content_id,
        ownership_scope="fixture-scope",
        internal_network_name=network_name,
        internal_network_id=network_id,
    )


def test_cli_cleanup_failure_suppresses_earlier_diagnostics(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def fail_after_cleanup(**_kwargs: object) -> None:
        raise ClaudeOAuthAuthorityProbeFailed(
            ClaudeOAuthAuthorityProbeFailureKind.CLEANUP_UNPROVEN,
            cleanup_proven=False,
        )

    monkeypatch.setattr(
        authority_check,
        "run_credential_free_claude_oauth_authority_probe",
        fail_after_cleanup,
    )

    return_code = main(("--acknowledge-credential-free-claude-oauth-token-post",))

    assert return_code == 1
    assert json.loads(capsys.readouterr().out) == {
        "check": "claude_oauth_authority_compatibility",
        "cleanup_proven": False,
        "failure_kind": "cleanup_unproven",
        "schema_version": ("agent-memory-lab.claude-oauth-authority-compatibility-result/v1"),
        "status": "failed",
    }
