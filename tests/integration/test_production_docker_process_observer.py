from __future__ import annotations

import shutil
import time
import uuid

import pytest

from agent_memory_lab.implementations.execution import production_docker_cleanup
from agent_memory_lab.implementations.execution.production_docker import (
    _ProductionGatewayCodingTaskEnvironment,
)
from tests.integration.test_production_gateway_runtime_docker import (
    PINNED_NODE_IMAGE,
    _fixture_available,
    _run,
)


@pytest.mark.skipif(
    not _fixture_available(),
    reason="requires Docker and the exact local pinned provider image",
)
def test_real_container_process_observer_excludes_itself_and_counts_agent_child() -> None:
    suffix = uuid.uuid4().hex[:10]
    created = _run(
        (
            "docker",
            "create",
            "--name",
            f"aml-process-observer-{suffix}",
            "--pull",
            "never",
            "--read-only",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--network",
            "none",
            PINNED_NODE_IMAGE,
            "node",
            "-e",
            "setInterval(() => {}, 10000)",
        ),
        10.0,
    )
    assert created.returncode == 0, created.stderr
    container_id = created.stdout.strip()
    try:
        assert _run(("docker", "start", container_id), 10.0).returncode == 0
        assert _observe(container_id) == 0

        started = _run(
            (
                "docker",
                "exec",
                "--detach",
                container_id,
                "python3",
                "-c",
                "import time; time.sleep(30)",
            ),
            5.0,
        )
        assert started.returncode == 0, started.stderr
        observed = -1
        deadline = time.monotonic() + 5.0
        while observed != 1 and time.monotonic() < deadline:
            observed = _observe(container_id)
            if observed != 1:
                time.sleep(0.05)
        assert observed == 1
    finally:
        _run(("docker", "rm", "--force", container_id), 5.0)


@pytest.mark.skipif(
    not _fixture_available(),
    reason="requires Docker and the exact local pinned provider image",
)
def test_emergency_cleanup_removes_every_resource_with_the_exact_run_label() -> None:
    suffix = uuid.uuid4().hex[:10]
    run_id = f"run-crash-{suffix}"
    label = f"agent-memory-lab.production-run={run_id}"
    network_name = f"aml-crash-network-{suffix}"
    volume_name = f"aml-crash-volume-{suffix}"
    container_name = f"aml-crash-container-{suffix}"
    docker = shutil.which("docker")
    assert docker is not None
    container_id: str | None = None
    try:
        network = _run(
            ("docker", "network", "create", "--label", label, network_name),
            5.0,
        )
        assert network.returncode == 0, network.stderr
        volume = _run(
            ("docker", "volume", "create", "--label", label, volume_name),
            5.0,
        )
        assert volume.returncode == 0, volume.stderr
        container = _run(
            (
                "docker",
                "create",
                "--name",
                container_name,
                "--label",
                label,
                "--network",
                network_name,
                PINNED_NODE_IMAGE,
                "node",
                "-e",
                "setInterval(() => {}, 10000)",
            ),
            5.0,
        )
        assert container.returncode == 0, container.stderr
        container_id = container.stdout.strip()

        assert production_docker_cleanup.main([docker, run_id]) == 0
        assert _run(("docker", "inspect", container_id), 5.0).returncode != 0
        assert _run(("docker", "network", "inspect", network_name), 5.0).returncode != 0
        assert _run(("docker", "volume", "inspect", volume_name), 5.0).returncode != 0
    finally:
        if container_id is not None:
            _run(("docker", "rm", "--force", container_id), 5.0)
        _run(("docker", "network", "rm", network_name), 5.0)
        _run(("docker", "volume", "rm", "--force", volume_name), 5.0)


def _observe(container_id: str) -> int:
    observed = _run(
        (
            "docker",
            "exec",
            "--user",
            "0:0",
            container_id,
            "python3",
            "-c",
            _ProductionGatewayCodingTaskEnvironment._OBSERVE_AGENT_PROCESS_COUNT_SCRIPT,
        ),
        5.0,
    )
    assert observed.returncode == 0, observed.stderr
    return int(observed.stdout.strip())
