"""Fixed subprocess entrypoint for independently timed Claude environment close."""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

from tools.feasibility_checks._support.isolated_docker_client import IsolatedDockerClient
from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh.credential_store import (  # noqa: E501
    ClaudeContainerCredentialOutputScanner,
)
from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh.live_environment import (  # noqa: E501
    ClaudeCleanupManifest,
    destroy_claude_cleanup_manifest_resources,
    parse_claude_cleanup_manifest,
)

_OUTPUT_FIELDS = (
    "agent_container_removed",
    "credential_store_destroyed",
    "model_gateway_removed",
    "oauth_gateway_removed",
    "usage_source_removed",
    "dns_forwarder_removed",
    "networks_removed",
    "captured_output_destroyed",
    "cleanup_control_output_inspected",
    "cleanup_control_output_secret_free",
)


def run_claude_cleanup_driver(
    *,
    manifest: ClaudeCleanupManifest,
    docker_executable: str,
) -> dict[str, bool]:
    """Scan the non-secret manifest, destroy every owned resource, return booleans."""

    if not isinstance(manifest, ClaudeCleanupManifest):
        raise TypeError("manifest must be a ClaudeCleanupManifest")
    executable = Path(docker_executable)
    if not executable.is_absolute() or executable.name != "docker" or "\x00" in docker_executable:
        raise ValueError("docker executable must be an absolute docker path")

    scanner_initialized = False
    cleanup_control_output_inspected = False
    cleanup_control_output_secret_free = False
    with tempfile.TemporaryDirectory(prefix="aml-claude-cleanup-client-") as directory:
        docker = IsolatedDockerClient(
            Path(directory),
            docker_executable=docker_executable,
        )
        agent_name = next(target.name for target in manifest.containers if target.role == "agent")
        try:
            scanner = ClaudeContainerCredentialOutputScanner(
                docker=docker,
                container_name=agent_name,
            )
            scanner_initialized = scanner.initialize() is True
            if scanner_initialized:
                exposure = scanner(manifest.to_bytes(), b"")
                cleanup_control_output_inspected = type(exposure) is bool
                cleanup_control_output_secret_free = exposure is False
        except BaseException:
            cleanup_control_output_inspected = False
            cleanup_control_output_secret_free = False

        removals = destroy_claude_cleanup_manifest_resources(docker, manifest)

    agent_removed = removals.get("agent") is True
    gateway_removed = removals.get("gateway") is True
    return {
        "agent_container_removed": agent_removed,
        "credential_store_destroyed": agent_removed,
        "model_gateway_removed": gateway_removed,
        "oauth_gateway_removed": gateway_removed,
        "usage_source_removed": gateway_removed,
        "dns_forwarder_removed": removals.get("dns_forwarder") is True,
        "networks_removed": (removals.get("internal") is True and removals.get("egress") is True),
        "captured_output_destroyed": manifest.captured_output_destroyed,
        "cleanup_control_output_inspected": cleanup_control_output_inspected,
        "cleanup_control_output_secret_free": cleanup_control_output_secret_free,
    }


def main() -> int:
    output = {field: False for field in _OUTPUT_FIELDS}
    try:
        payload = sys.stdin.buffer.read(64 * 1024 + 1)
        if not 1 <= len(payload) <= 64 * 1024:
            raise ValueError("cleanup manifest exceeded its limit")
        manifest = parse_claude_cleanup_manifest(payload)
        executable = os.environ.get("AML_CLAUDE_DOCKER_EXECUTABLE", "")
        output = run_claude_cleanup_driver(
            manifest=manifest,
            docker_executable=executable,
        )
    except BaseException:
        pass
    sys.stdout.write(json.dumps(output, separators=(",", ":"), sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
