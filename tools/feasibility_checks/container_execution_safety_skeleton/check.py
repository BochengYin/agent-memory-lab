"""Credential-free, disposable container safety feasibility check."""

from __future__ import annotations

import json
import subprocess
import sys
import uuid

IMAGE = "python:3.11-alpine"
LABEL = "agent-memory-lab.feasibility=container-safety-skeleton"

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


def run_docker(*arguments: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["docker", *arguments],
        check=check,
        capture_output=True,
        text=True,
        timeout=15,
    )


def main() -> int:
    image = run_docker("image", "inspect", IMAGE, check=False)
    if image.returncode != 0:
        print(json.dumps({"status": "blocked", "gate": "cached_image_missing", "image": IMAGE}))
        return 2

    name = f"agent-memory-lab-feasibility-{uuid.uuid4().hex[:12]}"
    removed = False
    assertions: dict[str, object] = {}
    try:
        run_docker(
            "create",
            "--name",
            name,
            "--label",
            LABEL,
            "--network",
            "none",
            "--read-only",
            "--tmpfs",
            "/home/agent:rw,noexec,nosuid,size=16m",
            "--tmpfs",
            "/tmp:rw,noexec,nosuid,size=16m",
            "--env",
            "HOME=/home/agent",
            IMAGE,
            "python",
            "-c",
            CONTAINER_PROBE,
        )
        run_docker("start", name)
        run_docker("wait", name)
        inspection = json.loads(run_docker("inspect", name).stdout)[0]
        logs = run_docker("logs", name).stdout.strip().splitlines()
        probe = json.loads(logs[-1])

        host_config = inspection["HostConfig"]
        assertions = {
            "no_bind_mounts": not host_config.get("Binds"),
            "network_mode_none": host_config["NetworkMode"] == "none",
            "read_only_root": host_config["ReadonlyRootfs"] is True,
            "tmpfs_paths_exact": set(host_config.get("Tmpfs", {})) == {"/home/agent", "/tmp"},
            **probe,
        }
        boolean_assertions = {key: value for key, value in assertions.items() if key != "home"}
        if probe["home"] != "/home/agent" or not all(boolean_assertions.values()):
            raise AssertionError(assertions)
    finally:
        run_docker("rm", "--force", name, check=False)
        removed = run_docker("inspect", name, check=False).returncode != 0

    assertions["container_removed"] = removed
    if not removed:
        raise AssertionError(assertions)
    print(json.dumps({"status": "passed", "assertions": assertions}, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
