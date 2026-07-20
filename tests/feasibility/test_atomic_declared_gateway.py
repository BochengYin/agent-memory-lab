from __future__ import annotations

import json
import subprocess
import tempfile
from pathlib import Path

import pytest

from tools.feasibility_checks._support.atomic_declared_gateway import (
    ATOMIC_GATEWAY_PAIR_SCHEMA_VERSION,
    GATEWAY_ATTEMPT_SCHEMA_VERSION,
    MODEL_GATEWAY_PORT,
    OAUTH_GATEWAY_PORT,
    AtomicGatewayKind,
    build_atomic_gateway_container_create_arguments,
    build_atomic_gateway_control_arguments,
    build_atomic_gateway_internal_connect_arguments,
    build_usage_source_container_create_arguments,
    run_credential_free_atomic_gateway_probe,
    split_atomic_gateway_pair_evidence,
)
from tools.feasibility_checks._support.isolated_docker_client import IsolatedDockerClient

PINNED_NODE_IMAGE_CONTENT_ID = (
    "sha256:adf29c30330b63f339bef1fa034e94b3fc27cd5b370c13108e796ba85dca2edc"
)


def _surface(kind: str, *, attempt_id: str, denied: int, late_usage: int) -> dict[str, object]:
    is_model = kind == "model"
    return {
        "schema_version": GATEWAY_ATTEMPT_SCHEMA_VERSION,
        "gateway_kind": kind,
        "attempt_id": attempt_id,
        "grant_transitions": ["ACTIVE", "REVOKING", "REVOKED"],
        "request_count": 3 if is_model else 1,
        "provider_request_count": 1,
        "feasibility_probe_request_count": 1 if is_model else 0,
        "stream_probe_request_count": 1 if is_model else 0,
        "denied_request_count": denied,
        "usage_event_count": 2 if is_model else 0,
        "active_request_count_at_revoke": 1 if is_model else 0,
        "cancelled_inflight_request_count": 1 if is_model else 0,
        "late_usage_count": late_usage,
        "active_request_count_at_seal": 0,
        "streams_drained": True,
        "sealed": True,
    }


def _pair_payload(*, attempt_id: str = "attempt-1") -> dict[str, object]:
    return {
        "schema_version": ATOMIC_GATEWAY_PAIR_SCHEMA_VERSION,
        "attempt_id": attempt_id,
        "agent_phase_timeout_seconds": 30,
        "grant_state": "REVOKED",
        "grant_transitions": ["ACTIVE", "REVOKING", "REVOKED"],
        "model": _surface("model", attempt_id=attempt_id, denied=3, late_usage=1),
        "oauth": _surface("oauth", attempt_id=attempt_id, denied=2, late_usage=0),
    }


def test_builders_create_one_hardened_unpublished_gateway_with_two_aliases() -> None:
    gateway = build_atomic_gateway_container_create_arguments(
        container_name="gateway-one",
        image_content_id="sha256:" + "a" * 64,
        egress_network_name="egress-one",
        usage_source_alias="usage-one",
    )
    usage = build_usage_source_container_create_arguments(
        container_name="usage-source-one",
        image_content_id="sha256:" + "a" * 64,
        egress_network_name="egress-one",
    )
    connect = build_atomic_gateway_internal_connect_arguments(
        internal_network_name="internal-one",
        gateway_name="gateway-one",
        model_alias="model-gateway",
        oauth_alias="oauth-gateway",
    )

    for arguments in (gateway, usage):
        assert arguments[:2] == ("create", "--name")
        assert "--pull" in arguments
        assert arguments[arguments.index("--pull") + 1] == "never"
        assert "--read-only" in arguments
        assert arguments[arguments.index("--cap-drop") + 1] == "ALL"
        assert arguments[arguments.index("--security-opt") + 1] == "no-new-privileges"
        assert "--publish" not in arguments
        assert "-p" not in arguments
        assert "--mount" not in arguments
        assert "--volume" not in arguments
        assert "-v" not in arguments
    assert f"MODEL_GATEWAY_PORT={MODEL_GATEWAY_PORT}" in gateway
    assert f"OAUTH_GATEWAY_PORT={OAUTH_GATEWAY_PORT}" in gateway
    assert not any("GATEWAY_CLOSE_TIMEOUT" in value for value in gateway)
    gateway_source = gateway[-1]
    assert "GET /backend-api/codex/models?client_version=0.144.1" in gateway_source
    assert "['GET /backend-api/codex/models', 'provider']" not in gateway_source
    assert "requestKind === 'local_catalog_fallback'" in gateway_source
    assert "denyHttp('model', response, 404)" in gateway_source
    assert connect == (
        "network",
        "connect",
        "--alias",
        "model-gateway",
        "--alias",
        "oauth-gateway",
        "internal-one",
        "gateway-one",
    )


@pytest.mark.parametrize(
    ("builder", "kwargs"),
    (
        (
            build_atomic_gateway_container_create_arguments,
            {
                "container_name": "gateway;touch-pwned",
                "image_content_id": "sha256:" + "a" * 64,
                "egress_network_name": "egress-one",
                "usage_source_alias": "usage-one",
            },
        ),
        (
            build_usage_source_container_create_arguments,
            {
                "container_name": "usage-one",
                "image_content_id": "mutable:latest",
                "egress_network_name": "egress-one",
            },
        ),
        (
            build_atomic_gateway_internal_connect_arguments,
            {
                "internal_network_name": "internal-one",
                "gateway_name": "gateway-one",
                "model_alias": "model gateway",
                "oauth_alias": "oauth-gateway",
            },
        ),
    ),
)
def test_builders_reject_untrusted_docker_argument_values(builder, kwargs) -> None:
    with pytest.raises(ValueError):
        builder(**kwargs)


def test_control_builder_has_a_closed_command_and_attempt_vocabulary() -> None:
    arguments = build_atomic_gateway_control_arguments(
        gateway_name="gateway-one",
        command="begin_revoke",
        attempt_id="attempt-2",
    )

    assert arguments[:2] == ("exec", "gateway-one")
    assert json.loads(arguments[-1]) == {
        "attempt_id": "attempt-2",
        "command": "begin_revoke",
    }
    with pytest.raises(ValueError, match="command"):
        build_atomic_gateway_control_arguments(
            gateway_name="gateway-one",
            command="reset",
            attempt_id="attempt-2",
        )
    with pytest.raises(ValueError, match="attempt_id"):
        build_atomic_gateway_control_arguments(
            gateway_name="gateway-one",
            command="seal",
            attempt_id="attempt-3",
        )


def test_activate_binds_the_attempt_to_one_explicit_agent_deadline() -> None:
    arguments = build_atomic_gateway_control_arguments(
        gateway_name="gateway-one",
        command="activate",
        attempt_id="attempt-1",
        agent_phase_timeout_seconds=7200,
    )

    assert json.loads(arguments[-1]) == {
        "agent_phase_timeout_seconds": 7200,
        "attempt_id": "attempt-1",
        "command": "activate",
    }
    for bad_value in (None, True, 0, 7200.0, 7201):
        with pytest.raises((TypeError, ValueError)):
            build_atomic_gateway_control_arguments(
                gateway_name="gateway-one",
                command="activate",
                attempt_id="attempt-1",
                agent_phase_timeout_seconds=bad_value,  # type: ignore[arg-type]
            )
    with pytest.raises(ValueError, match="only valid for activate"):
        build_atomic_gateway_control_arguments(
            gateway_name="gateway-one",
            command="seal",
            attempt_id="attempt-1",
            agent_phase_timeout_seconds=30,
        )


def test_pair_splitter_returns_independent_fixed_schema_surface_evidence() -> None:
    pair = split_atomic_gateway_pair_evidence(json.dumps(_pair_payload()))

    assert pair.attempt_id == "attempt-1"
    assert pair.agent_phase_timeout_seconds == 30
    assert pair.model.gateway_kind is AtomicGatewayKind.MODEL
    assert pair.oauth.gateway_kind is AtomicGatewayKind.OAUTH
    assert pair.model.denied_request_count == 3
    assert pair.oauth.denied_request_count == 2
    assert pair.model.late_usage_count == 1
    assert pair.oauth.late_usage_count == 0


@pytest.mark.parametrize(
    "mutation",
    (
        lambda value: value.update(grant_state="REVOKING"),
        lambda value: value.update(extra=True),
        lambda value: value["model"].update(gateway_kind="oauth"),
        lambda value: value["model"].update(streams_drained=1),
        lambda value: value["oauth"].update(active_request_count_at_seal=1),
        lambda value: value["model"].update(late_usage_count=-1),
    ),
)
def test_pair_splitter_fails_closed_for_nonterminal_or_malformed_evidence(mutation) -> None:
    payload = _pair_payload()
    mutation(payload)

    with pytest.raises(ValueError, match="gateway evidence"):
        split_atomic_gateway_pair_evidence(json.dumps(payload))


def _docker_fixture_available() -> bool:
    try:
        with tempfile.TemporaryDirectory(prefix="aml-atomic-gateway-fixture-") as directory:
            docker = IsolatedDockerClient(Path(directory))
            daemon = docker.run("version", "--format", "{{.Server.Version}}", check=False)
            image = docker.resolve_local_image(PINNED_NODE_IMAGE_CONTENT_ID)
    except (FileNotFoundError, RuntimeError, subprocess.TimeoutExpired):
        return False
    return daemon.returncode == 0 and image is not None


@pytest.mark.skipif(
    not _docker_fixture_available(),
    reason="requires a running Docker daemon and the pinned Node provider image",
)
def test_real_docker_atomic_gateway_proves_two_attempts_and_real_late_usage(
    tmp_path: Path,
) -> None:
    docker = IsolatedDockerClient(tmp_path / "docker-client")

    evidence = run_credential_free_atomic_gateway_probe(
        docker,
        image_content_id=PINNED_NODE_IMAGE_CONTENT_ID,
        close_timeout_seconds=15,
    )

    assert evidence.attempt_ids == ("attempt-1", "attempt-2")
    assert tuple(pair.attempt_id for pair in evidence.attempt_pairs) == (
        "attempt-1",
        "attempt-2",
    )
    assert tuple(pair.agent_phase_timeout_seconds for pair in evidence.attempt_pairs) == (
        30,
        30,
    )
    assert evidence.one_shared_gateway_deployment
    assert evidence.atomic_revoke_proven_for_attempts == (True, True)
    assert evidence.model_wrong_path_denied_for_attempts == (True, True)
    assert evidence.model_wrong_method_denied_for_attempts == (True, True)
    assert evidence.oauth_wrong_authority_denied_for_attempts == (True, True)
    assert all(item.denied_request_count >= 4 for item in evidence.model_attempts)
    assert all(item.denied_request_count >= 2 for item in evidence.oauth_attempts)
    assert all(item.provider_request_count == 0 for item in evidence.model_attempts)
    assert all(item.provider_request_count == 1 for item in evidence.oauth_attempts)
    assert all(item.usage_event_count == 2 for item in evidence.model_attempts)
    assert all(item.late_usage_count == 1 for item in evidence.model_attempts)
    assert all(item.late_usage_count == 0 for item in evidence.oauth_attempts)
    assert all(item.active_request_count_at_seal == 0 for item in evidence.model_attempts)
    assert all(item.active_request_count_at_seal == 0 for item in evidence.oauth_attempts)
    assert evidence.direct_model_route_denied
    assert evidence.direct_oauth_route_denied
    assert evidence.general_network_denied
    assert evidence.gateway_removed
    assert evidence.usage_source_removed
    assert evidence.agent_removed
    assert evidence.networks_removed


@pytest.mark.skipif(
    not _docker_fixture_available(),
    reason="requires a running Docker daemon and the pinned Node provider image",
)
def test_real_docker_atomic_gateway_rejects_seal_until_slow_downstream_closes(
    tmp_path: Path,
) -> None:
    docker = IsolatedDockerClient(tmp_path / "docker-client")

    evidence = run_credential_free_atomic_gateway_probe(
        docker,
        image_content_id=PINNED_NODE_IMAGE_CONTENT_ID,
        close_timeout_seconds=15,
    )

    assert evidence.slow_downstream_seal_blocked_for_attempts == (True, True)
