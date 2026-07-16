"""Credential-free, disposable container safety feasibility check."""

from __future__ import annotations

import json
import sys
import tempfile
import uuid
from pathlib import Path

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from tools.feasibility_checks._support.isolated_docker_client import (
    ExpectedContainerIdentity,
    IsolatedDockerClient,
)

IMAGE = "python:3.11-alpine"
LABEL = "agent-memory-lab.feasibility=container-safety-skeleton"
OWNERSHIP_LABEL_KEY = "agent-memory-lab.feasibility-owner"
SAFETY_PROBE_BOOLEAN_KEYS = frozenset(
    {
        "home_is_tmpfs",
        "home_writable",
        "host_credentials_absent",
        "network_denied",
        "run_recorder_absent",
    }
)

CONTAINER_PROBE = r"""
import json
import os
import socket
from pathlib import Path

home = Path(os.environ["HOME"])
sentinel = home / "task-sentinel"
sentinel.write_text("task-local", encoding="utf-8")
try:
    socket.create_connection(("1.1.1.1", 53), timeout=0.25)
except OSError:
    network_denied = True
else:
    network_denied = False

mountinfo = Path("/proc/self/mountinfo").read_text(encoding="utf-8")
print(json.dumps({
    "home": str(home),
    "home_is_tmpfs": any(
        " /home/agent " in line and " - tmpfs " in line
        for line in mountinfo.splitlines()
    ),
    "home_writable": sentinel.read_text(encoding="utf-8") == "task-local",
    "network_denied": network_denied,
    "run_recorder_absent": not Path("/run/agent-memory-lab-records").exists(),
    "host_credentials_absent": not Path("/host-credentials").exists(),
}, sort_keys=True))
"""


def build_container_create_arguments(
    name: str,
    *,
    image_content_id: str,
) -> tuple[str, ...]:
    return (
        "create",
        "--name",
        name,
        "--label",
        LABEL,
        "--label",
        f"{OWNERSHIP_LABEL_KEY}={name}",
        "--pull",
        "never",
        "--network",
        "none",
        "--read-only",
        "--tmpfs",
        "/home/agent:rw,noexec,nosuid,size=16m",
        "--tmpfs",
        "/tmp:rw,noexec,nosuid,size=16m",
        "--env",
        "HOME=/home/agent",
        image_content_id,
        "python",
        "-c",
        CONTAINER_PROBE,
    )


def main() -> int:
    with tempfile.TemporaryDirectory(
        prefix="agent-memory-lab-container-safety-client-"
    ) as temporary:
        return _run_check(Path(temporary))


def _run_check(client_root: Path) -> int:
    docker = IsolatedDockerClient(client_root)
    image = docker.resolve_local_image(IMAGE)
    if image is None:
        print(json.dumps({"status": "blocked", "gate": "cached_image_missing", "image": IMAGE}))
        return 2

    name = f"agent-memory-lab-feasibility-{uuid.uuid4().hex[:12]}"
    inspection, probe, removed = run_safety_probe_container(
        docker=docker,
        name=name,
        image_content_id=image.content_id,
    )
    assertions = build_safety_assertions(inspection, probe)
    boolean_assertions = {key: value for key, value in assertions.items() if key != "home"}
    if not all(boolean_assertions.values()):
        raise AssertionError(assertions)

    assertions["container_removed"] = removed
    if not removed:
        raise AssertionError(assertions)
    print(
        json.dumps(
            {
                "status": "passed",
                "image": {"content_id": image.content_id, "platform": image.platform},
                "assertions": assertions,
            },
            sort_keys=True,
        )
    )
    return 0


def run_safety_probe_container(
    *,
    docker: IsolatedDockerClient,
    name: str,
    image_content_id: str,
) -> tuple[dict[str, object], dict[str, object], bool]:
    container_id: str | None = None
    removed = False
    try:
        container_id = docker.create_container(
            *build_container_create_arguments(name, image_content_id=image_content_id)
        )
        docker.run("start", container_id)
        wait_result = docker.run("wait", container_id)
        try:
            container_exit_status = int(wait_result.stdout.strip())
        except ValueError as error:
            raise RuntimeError("safety container returned an invalid exit status") from error
        if container_exit_status != 0:
            raise RuntimeError(
                f"safety container returned nonzero exit status {container_exit_status}"
            )
        inspection = json.loads(docker.run("inspect", container_id).stdout)[0]
        logs = docker.run("logs", container_id).stdout.strip().splitlines()
        probe = validate_safety_probe(json.loads(logs[-1]))
    finally:
        removed = docker.force_remove_container(
            container_id,
            fallback_identity=ExpectedContainerIdentity(
                name=name,
                image_content_id=image_content_id,
                ownership_label_key=OWNERSHIP_LABEL_KEY,
                ownership_label_value=name,
            ),
        )
        if not removed:
            raise RuntimeError("safety container removal could not be proven")
    if not isinstance(inspection, dict):
        raise ValueError("safety container inspection must return one JSON object")
    return inspection, probe, removed


def build_safety_assertions(
    inspection: dict[str, object],
    probe: dict[str, object],
) -> dict[str, object]:
    host_config = inspection.get("HostConfig")
    runtime_mounts = inspection.get("Mounts")
    if not isinstance(host_config, dict):
        raise ValueError("safety container inspection omitted HostConfig")
    binds = host_config.get("Binds")
    if binds is not None and (
        not isinstance(binds, list) or any(not isinstance(bind, str) for bind in binds)
    ):
        raise ValueError("safety container inspection returned invalid Binds")
    host_config_mounts = _require_mount_list(host_config.get("Mounts"), allow_none=True)
    verified_runtime_mounts = _require_mount_list(runtime_mounts, allow_none=False)
    return {
        "no_bind_mounts": (
            not binds
            and not _contains_bind_mount(host_config_mounts)
            and not _contains_bind_mount(verified_runtime_mounts)
        ),
        "network_mode_none": host_config.get("NetworkMode") == "none",
        "read_only_root": host_config.get("ReadonlyRootfs") is True,
        "tmpfs_paths_exact": set(host_config.get("Tmpfs", {})) == {"/home/agent", "/tmp"},
        **probe,
    }


def _require_mount_list(value: object, *, allow_none: bool) -> list[dict[str, object]]:
    if value is None and allow_none:
        return []
    if not isinstance(value, list) or any(not isinstance(mount, dict) for mount in value):
        raise ValueError("safety container inspection returned invalid Mounts")
    return value


def _contains_bind_mount(mounts: list[dict[str, object]]) -> bool:
    mount_types = [mount.get("Type") for mount in mounts]
    if any(not isinstance(mount_type, str) for mount_type in mount_types):
        raise ValueError("safety container inspection returned a mount without a type")
    return "bind" in mount_types


def validate_safety_probe(probe: object) -> dict[str, object]:
    expected_keys = SAFETY_PROBE_BOOLEAN_KEYS | {"home"}
    if not isinstance(probe, dict) or set(probe) != expected_keys:
        raise ValueError("safety probe keys do not match the contract")
    if probe["home"] != "/home/agent":
        raise ValueError("safety probe HOME does not match the contract")
    if any(type(probe[key]) is not bool for key in SAFETY_PROBE_BOOLEAN_KEYS):
        raise ValueError("safety probe assertions must be booleans")
    return probe


if __name__ == "__main__":
    sys.exit(main())
