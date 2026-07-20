"""Credential-free real-Docker check for the fixed Claude live adapter substrate."""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
from pathlib import Path

from tools.feasibility_checks._support.isolated_docker_client import IsolatedDockerClient
from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh.check import (  # noqa: E501
    CHECK_NAME,
    PINNED_IMAGE,
    PINNED_IMAGE_CONTENT_ID,
    PINNED_IMAGE_PLATFORM,
)
from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh.live_environment import (  # noqa: E501
    run_credential_free_claude_live_environment_probe,
)

SCHEMA_VERSION = "agent-memory-lab.claude-live-contract-credential-free/v1"


def main(argv: list[str] | None = None) -> int:
    arguments = sys.argv[1:] if argv is None else argv
    if arguments:
        return _emit("blocked", "unsupported_arguments", 2)
    docker_executable = shutil.which("docker")
    if docker_executable is None:
        return _emit("blocked", "docker_cli_missing", 2)
    try:
        with tempfile.TemporaryDirectory(prefix="aml-claude-live-free-client-") as directory:
            docker = IsolatedDockerClient(
                Path(directory),
                docker_executable=docker_executable,
            )
            daemon = docker.run("version", "--format", "{{.Server.Version}}", check=False)
            if daemon.returncode != 0:
                return _emit("blocked", "docker_daemon_unavailable", 2)
            image = docker.resolve_local_image(PINNED_IMAGE)
            if image is None:
                return _emit("blocked", "pinned_image_missing", 2)
            if (
                image.content_id != PINNED_IMAGE_CONTENT_ID
                or image.platform != PINNED_IMAGE_PLATFORM
            ):
                return _emit("blocked", "pinned_image_contract_mismatch", 2)
            evidence = run_credential_free_claude_live_environment_probe(
                docker,
                image_content_id=image.content_id,
            )
    except BaseException:
        return _emit("failed", "credential_free_live_contract_failed", 1)
    payload = {
        "schema_version": SCHEMA_VERSION,
        "check": CHECK_NAME,
        "status": "credential_free_passed_oauth_unstarted",
        "direct_model_route_denied": evidence.direct_route_denial.direct_model_route_denied,
        "direct_oauth_route_denied": evidence.direct_route_denial.direct_oauth_route_denied,
        "general_network_denied": evidence.direct_route_denial.general_network_denied,
        "attempt_grants_sealed_without_provider_requests": list(
            evidence.attempt_grants_sealed_without_provider_requests
        ),
        "declared_gateway_denials_proven_for_attempts": list(
            evidence.declared_gateway_denials_proven_for_attempts
        ),
        "revoking_new_request_denials_proven_for_attempts": list(
            evidence.revoking_new_request_denials_proven_for_attempts
        ),
        "agent_process_quiescence_proven_for_attempts": list(
            evidence.agent_process_quiescence_proven_for_attempts
        ),
        "agent_container_removed": evidence.agent_container_removed,
        "gateway_removed": evidence.gateway_removed,
        "dns_forwarder_removed": evidence.dns_forwarder_removed,
        "networks_removed": evidence.networks_removed,
        "oauth_started": False,
        "model_started": False,
    }
    print(json.dumps(payload, separators=(",", ":"), sort_keys=True))
    return 0


def _emit(status: str, gate: str, exit_code: int) -> int:
    print(
        json.dumps(
            {
                "schema_version": SCHEMA_VERSION,
                "check": CHECK_NAME,
                "status": status,
                "gate": gate,
            },
            separators=(",", ":"),
            sort_keys=True,
        )
    )
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
