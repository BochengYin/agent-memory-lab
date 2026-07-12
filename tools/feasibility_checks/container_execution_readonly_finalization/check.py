"""Credential-free finalization isolation feasibility check."""

from __future__ import annotations

import json
import socket
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

IMAGE = "python:3.11-alpine"

FINALIZATION_PROBE = r"""
import json
import os
import socket
from pathlib import Path

candidate = Path("/candidate/product.py")
before = candidate.read_text(encoding="utf-8")
try:
    candidate.write_text("mutated", encoding="utf-8")
except OSError:
    candidate_read_only = True
else:
    candidate_read_only = False

count_path = Path("/memory/finalize-count")
count = int(count_path.read_text(encoding="utf-8")) if count_path.exists() else 0
count_path.write_text(str(count + 1), encoding="utf-8")
Path("/memory/flushed").write_text("yes", encoding="utf-8")
try:
    socket.create_connection(("1.1.1.1", 53), timeout=0.25)
except OSError:
    network_denied = True
else:
    network_denied = False
try:
    socket.create_connection(
        (os.environ["MODEL_GATEWAY_HOST"], int(os.environ["MODEL_GATEWAY_PORT"])),
        timeout=0.25,
    )
except OSError:
    model_gateway_denied = True
else:
    model_gateway_denied = False

print(json.dumps({
    "candidate_unchanged": candidate.read_text(encoding="utf-8") == before,
    "candidate_read_only": candidate_read_only,
    "memory_flushed": Path("/memory/flushed").read_text(encoding="utf-8") == "yes",
    "network_denied": network_denied,
    "model_gateway_denied": model_gateway_denied,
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
    if run_docker("image", "inspect", IMAGE, check=False).returncode != 0:
        print(json.dumps({"status": "blocked", "gate": "cached_image_missing", "image": IMAGE}))
        return 2

    name = f"agent-memory-lab-finalization-{uuid.uuid4().hex[:12]}"
    model_gateway_observer = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    model_gateway_observer.bind(("0.0.0.0", 0))
    model_gateway_observer.listen()
    model_gateway_port = model_gateway_observer.getsockname()[1]
    with tempfile.TemporaryDirectory(prefix="agent-memory-lab-finalization-") as temporary:
        root = Path(temporary)
        candidate = root / "candidate"
        memory = root / "memory"
        candidate.mkdir()
        memory.mkdir()
        (candidate / "product.py").write_text("answer = 42\n", encoding="utf-8")
        command = [
            "run",
            "--rm",
            "--name",
            name,
            "--label",
            "agent-memory-lab.feasibility=readonly-finalization",
            "--network",
            "none",
            "--read-only",
            "--tmpfs",
            "/tmp:rw,noexec,nosuid,size=16m",
            "--env",
            "MODEL_GATEWAY_HOST=host.docker.internal",
            "--env",
            f"MODEL_GATEWAY_PORT={model_gateway_port}",
            "--mount",
            f"type=bind,source={candidate},target=/candidate,readonly",
            "--mount",
            f"type=bind,source={memory},target=/memory",
            IMAGE,
            "python",
            "-c",
            FINALIZATION_PROBE,
        ]
        try:
            completed = run_docker(*command)
            probe = json.loads(completed.stdout.strip().splitlines()[-1])
        finally:
            model_gateway_observer.setblocking(False)
            observed_model_requests = 0
            while True:
                try:
                    connection, _ = model_gateway_observer.accept()
                except BlockingIOError:
                    break
                else:
                    observed_model_requests += 1
                    connection.close()
            model_gateway_observer.close()
        assertions = {
            **probe,
            "model_usage_zero": observed_model_requests == 0,
            "finalize_exactly_once": (memory / "finalize-count").read_text(encoding="utf-8") == "1",
            "host_candidate_unchanged": (candidate / "product.py").read_text(encoding="utf-8")
            == "answer = 42\n",
            "container_removed": run_docker("inspect", name, check=False).returncode != 0,
        }
        if not all(assertions.values()):
            raise AssertionError(assertions)

    print(json.dumps({"status": "passed", "assertions": assertions}, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
