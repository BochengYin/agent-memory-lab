"""Credential-free finalization isolation feasibility check."""

from __future__ import annotations

import json
import socket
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
OWNERSHIP_LABEL_KEY = "agent-memory-lab.feasibility-owner"
FINALIZATION_PROBE_KEYS = frozenset(
    {
        "candidate_read_only",
        "candidate_unchanged",
        "memory_flushed",
        "model_gateway_denied",
        "network_denied",
    }
)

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


def build_finalization_create_arguments(
    *,
    name: str,
    image_content_id: str,
    model_gateway_port: int,
    candidate: Path,
    memory: Path,
) -> tuple[str, ...]:
    return (
        "create",
        "--name",
        name,
        "--label",
        "agent-memory-lab.feasibility=readonly-finalization",
        "--label",
        f"{OWNERSHIP_LABEL_KEY}={name}",
        "--pull",
        "never",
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
        image_content_id,
        "python",
        "-c",
        FINALIZATION_PROBE,
    )


def main() -> int:
    with tempfile.TemporaryDirectory(
        prefix="agent-memory-lab-readonly-finalization-client-"
    ) as temporary:
        return _run_check(Path(temporary))


def _run_check(client_root: Path) -> int:
    docker = IsolatedDockerClient(client_root)
    image = docker.resolve_local_image(IMAGE)
    if image is None:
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
        try:
            probe, container_removed = run_finalization_probe_container(
                docker=docker,
                name=name,
                image_content_id=image.content_id,
                model_gateway_port=model_gateway_port,
                candidate=candidate,
                memory=memory,
            )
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
            "container_removed": container_removed,
        }
        if not all(assertions.values()):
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


def run_finalization_probe_container(
    *,
    docker: IsolatedDockerClient,
    name: str,
    image_content_id: str,
    model_gateway_port: int,
    candidate: Path,
    memory: Path,
) -> tuple[dict[str, object], bool]:
    container_id: str | None = None
    removed = False
    try:
        container_id = docker.create_container(
            *build_finalization_create_arguments(
                name=name,
                image_content_id=image_content_id,
                model_gateway_port=model_gateway_port,
                candidate=candidate,
                memory=memory,
            )
        )
        completed = docker.run("start", "--attach", container_id)
        probe = validate_finalization_probe(json.loads(completed.stdout.strip().splitlines()[-1]))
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
            raise RuntimeError("finalization container removal could not be proven")
    return probe, removed


def validate_finalization_probe(probe: object) -> dict[str, object]:
    if not isinstance(probe, dict) or set(probe) != FINALIZATION_PROBE_KEYS:
        raise ValueError("finalization probe keys do not match the contract")
    if any(type(probe[key]) is not bool for key in FINALIZATION_PROBE_KEYS):
        raise ValueError("finalization probe assertions must be booleans")
    return probe


if __name__ == "__main__":
    sys.exit(main())
