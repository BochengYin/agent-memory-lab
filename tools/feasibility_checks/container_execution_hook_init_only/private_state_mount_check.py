"""Disposable credential-free proof for the bound H2 private-state runtime."""

from __future__ import annotations

import json
import shutil
import tempfile
import uuid
from pathlib import Path

from tools.feasibility_checks._support.isolated_docker_client import (
    ExpectedContainerIdentity,
    ExpectedNetworkIdentity,
    IsolatedDockerClient,
)
from tools.feasibility_checks.container_execution_hook_init_only.context_nonce_contract import (
    PrivateContextNoncePlan,
)
from tools.feasibility_checks.container_execution_hook_init_only.live_runner import (
    HookImplementationStrategy,
    HookLiveProvider,
)
from tools.feasibility_checks.container_execution_hook_init_only.production_live_adapter import (
    DockerPrivateHookProbeStateLifecycle,
    IsolatedDockerPrivateHookProbeStateCommandPort,
    build_production_hook_isolation_plan,
)
from tools.production_runtime_image.constants import CURRENT_RUNTIME_IMAGE_CONTENT_ID

SCHEMA_VERSION = "agent-memory-lab.provider-native-hook-private-state-mount/v1"
LOCAL_IMAGE_REFERENCE = CURRENT_RUNTIME_IMAGE_CONTENT_ID
_OWNERSHIP_LABEL = "agent-memory-lab.feasibility-hook-private-state"
_STOP_MARKER_SCRIPT = r"""
import os
p = "/run/agent-memory-lab/hook-dispatch/stop-probe-fired"
d = b"blocked-once\n"
h = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
try:
    os.fchmod(h, 0o600)
    os.fchown(h, 0, 0)
    if os.write(h, d) != len(d):
        raise OSError
    os.fsync(h)
finally:
    os.close(h)
q = os.open(os.path.dirname(p), os.O_RDONLY | os.O_DIRECTORY)
try:
    os.fsync(q)
finally:
    os.close(q)
""".strip()


def run_check() -> tuple[dict[str, object], int]:
    """Exercise the production lifecycle module without OAuth, network, or a model."""

    docker_executable = shutil.which("docker")
    if docker_executable is None or not Path(docker_executable).is_absolute():
        return _failed("docker_cli_missing", True), 1
    with tempfile.TemporaryDirectory(prefix="aml-hook-private-state-client-") as directory:
        docker = IsolatedDockerClient(
            Path(directory),
            docker_executable=docker_executable,
        )
        try:
            image = docker.resolve_local_image(LOCAL_IMAGE_REFERENCE)
        except BaseException:
            return _failed("local_image_inspection_failed", True), 1
        if image is None:
            return _failed("local_image_missing", True), 1
        return _run_bound_check(docker, image.content_id)


def _run_bound_check(
    docker: IsolatedDockerClient,
    image_content_id: str,
) -> tuple[dict[str, object], int]:
    scope = uuid.uuid4().hex[:16]
    internal_network = f"aml-hook-private-internal-{scope}"
    socket_volume = f"aml-hook-private-socket-{scope}"
    source_volume = f"aml-hook-private-source-{scope}"
    agent_name = f"aml-hook-private-agent-{scope}"
    sidecar_name = f"aml-hook-private-sidecar-{scope}"
    network_id: str | None = None
    container_ids: dict[str, str | None] = {agent_name: None, sidecar_name: None}
    volumes_created: list[str] = []
    cleanup_proven = True
    checks = {
        "sidecar_private_nonce_visible": False,
        "agent_nonce_file_not_visible": False,
        "socket_volume_nonce_file_absent": False,
        "private_nonce_destroyed": False,
        "private_stop_state_reset_proven": False,
        "private_stop_state_destroyed": False,
        "bound_runtime_module_exercised": False,
    }
    try:
        network = docker.run(
            "network",
            "create",
            "--internal",
            "--label",
            f"{_OWNERSHIP_LABEL}={scope}",
            internal_network,
        )
        network_id = network.stdout.strip()
        for volume in (socket_volume, source_volume):
            created = docker.run(
                "volume",
                "create",
                "--label",
                f"{_OWNERSHIP_LABEL}={scope}",
                volume,
            )
            if created.stdout.strip() != volume:
                raise RuntimeError("Docker volume identity changed")
            volumes_created.append(volume)

        isolation = build_production_hook_isolation_plan()
        container_ids[sidecar_name] = docker.create_container(
            "create",
            "--name",
            sidecar_name,
            "--label",
            f"{_OWNERSHIP_LABEL}={scope}",
            "--pull",
            "never",
            *isolation.build_sidecar_create_options(
                socket_volume_name=socket_volume,
                source_volume_name=source_volume,
            ),
            image_content_id,
            "python3",
            "-c",
            "import time; time.sleep(300)",
        )
        container_ids[agent_name] = docker.create_container(
            "create",
            "--name",
            agent_name,
            "--label",
            f"{_OWNERSHIP_LABEL}={scope}",
            "--pull",
            "never",
            *isolation.build_agent_create_options(
                provider=HookLiveProvider.CLAUDE,
                internal_network_name=internal_network,
                socket_volume_name=socket_volume,
            ),
            image_content_id,
            "python3",
            "-c",
            "import time; time.sleep(300)",
        )
        for container_id in container_ids.values():
            if container_id is None:
                raise RuntimeError("Docker container identity is unavailable")
            docker.run("start", container_id)

        port = IsolatedDockerPrivateHookProbeStateCommandPort(
            docker=docker,
            agent_provider=HookLiveProvider.CLAUDE,
            agent_container_name=agent_name,
            hook_sidecar_container_name=sidecar_name,
        )
        lifecycle = DockerPrivateHookProbeStateLifecycle(port=port)
        plan = PrivateContextNoncePlan("AML-HOOK-CONTEXT-0123456789abcdef0123456789abcdef")
        if lifecycle.prove_topology() is not True:
            raise RuntimeError("nested tmpfs topology is unproven")
        staged = lifecycle.stage(HookImplementationStrategy.CLI_RESUME, plan=plan)
        checks["sidecar_private_nonce_visible"] = staged.link_count_one
        checks["agent_nonce_file_not_visible"] = staged.agent_nonce_file_not_visible
        checks["socket_volume_nonce_file_absent"] = staged.socket_volume_nonce_file_absent
        checks["private_stop_state_reset_proven"] = (
            staged.stop_marker_absent_before_strategy and staged.stop_marker_reset_parent_fsynced
        )
        marker = docker.run(
            "exec",
            "--user",
            "0:0",
            sidecar_name,
            "python3",
            "-c",
            _STOP_MARKER_SCRIPT,
            check=False,
        )
        if marker.returncode != 0 or marker.stdout or marker.stderr:
            raise RuntimeError("private Stop marker setup failed")
        destroyed = lifecycle.destroy(HookImplementationStrategy.CLI_RESUME, plan=plan)
        checks["private_nonce_destroyed"] = destroyed.lstat_absence_proven
        checks["private_stop_state_destroyed"] = (
            destroyed.stop_marker_was_present
            and destroyed.stop_marker_unlinked
            and destroyed.stop_marker_lstat_absence_proven
        )
        checks["bound_runtime_module_exercised"] = True
    except BaseException:
        pass
    finally:
        for name in (agent_name, sidecar_name):
            try:
                removed = docker.force_remove_container(
                    container_ids[name],
                    fallback_identity=ExpectedContainerIdentity(
                        name=name,
                        image_content_id=image_content_id,
                        ownership_label_key=_OWNERSHIP_LABEL,
                        ownership_label_value=scope,
                    ),
                )
            except BaseException:
                removed = False
            cleanup_proven = removed and cleanup_proven
        for volume in reversed(volumes_created):
            try:
                removed = docker.run("volume", "rm", volume, check=False)
                absent = docker.run("volume", "inspect", volume, check=False)
                volume_removed = removed.returncode == 0 and absent.returncode != 0
            except BaseException:
                volume_removed = False
            cleanup_proven = volume_removed and cleanup_proven
        try:
            network_removed = docker.force_remove_network(
                network_id,
                fallback_identity=ExpectedNetworkIdentity(
                    name=internal_network,
                    driver="bridge",
                    internal=True,
                    ownership_label_key=_OWNERSHIP_LABEL,
                    ownership_label_value=scope,
                ),
            )
        except BaseException:
            network_removed = False
        cleanup_proven = network_removed and cleanup_proven

    if not cleanup_proven:
        return _failed("cleanup_unproven", False), 1
    if not all(checks.values()):
        return _failed("topology_unproven", True), 1
    return (
        {
            "schema_version": SCHEMA_VERSION,
            "status": "passed",
            "gate": "none",
            "cleanup_proven": True,
            "resolved_image_content_id": image_content_id,
            "checks": checks,
        },
        0,
    )


def _failed(gate: str, cleanup_proven: bool) -> dict[str, object]:
    return {
        "schema_version": SCHEMA_VERSION,
        "status": "failed",
        "gate": gate,
        "cleanup_proven": cleanup_proven,
    }


def main() -> int:
    payload, exit_code = run_check()
    print(json.dumps(payload, sort_keys=True, separators=(",", ":")))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
