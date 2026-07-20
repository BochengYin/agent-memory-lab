from __future__ import annotations

import json
import shutil
import subprocess
import time
import uuid
from pathlib import Path

import pytest

from tools.feasibility_checks._support.agent_container_seal_boundary import (
    AgentContainerSealBoundary,
    AgentContainerSealBoundaryFailed,
    AgentProcessObservation,
    AgentProcessStopEvidence,
    DeviceWriteLockdownEvidence,
)
from tools.feasibility_checks._support.isolated_docker_client import (
    ExpectedContainerIdentity,
    IsolatedDockerClient,
)

PINNED_IMAGE_CONTENT_ID = "sha256:adf29c30330b63f339bef1fa034e94b3fc27cd5b370c13108e796ba85dca2edc"
OWNERSHIP_LABEL_KEY = "agent-memory-lab.seal-boundary-contract"


class DockerBoundary:
    def __init__(
        self,
        *responses: subprocess.CompletedProcess[str] | BaseException,
    ) -> None:
        self._responses = iter(responses)
        self.calls: list[tuple[tuple[str, ...], bool, float]] = []

    def run(
        self,
        *arguments: str,
        check: bool,
        timeout_seconds: float,
    ) -> subprocess.CompletedProcess[str]:
        self.calls.append((arguments, check, timeout_seconds))
        response = next(self._responses)
        if isinstance(response, BaseException):
            raise response
        return response


def _completed(payload: dict[str, object]) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess([], 0, json.dumps(payload), "")


def _failed(stderr: str) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess([], 1, "", stderr)


def test_process_observation_counts_every_non_init_process_without_reading_cmdline() -> None:
    docker = DockerBoundary(_completed({"active_process_count": 2}))
    boundary = AgentContainerSealBoundary(docker=docker, container_name="agent-one")

    observation = boundary.observe_processes(timeout_seconds=3.0)

    assert observation == AgentProcessObservation(active_process_count=2)
    arguments, check, timeout_seconds = docker.calls[0]
    assert arguments[:4] == ("exec", "--user", "0", "agent-one")
    assert arguments[4:6] == ("node", "-e")
    assert "'/proc'" in arguments[6]
    assert "/cmdline" not in arguments[6]
    assert check is False
    assert timeout_seconds == 3.0


@pytest.mark.parametrize(
    ("response", "expected_kind"),
    (
        (_failed("sensitive Docker stderr"), "agent_process_observation_failed"),
        (_completed({"active_process_count": True}), "agent_process_observation_invalid"),
        (_completed({"active_process_count": -1}), "agent_process_observation_invalid"),
        (_completed({"active_process_count": 0, "extra": 1}), "agent_process_observation_invalid"),
    ),
)
def test_process_observation_rejects_failed_or_non_exact_evidence_without_relaying_output(
    response: subprocess.CompletedProcess[str],
    expected_kind: str,
) -> None:
    boundary = AgentContainerSealBoundary(
        docker=DockerBoundary(response),
        container_name="agent-one",
    )

    with pytest.raises(AgentContainerSealBoundaryFailed) as raised:
        boundary.observe_processes(timeout_seconds=3.0)

    assert raised.value.kind == expected_kind
    assert str(raised.value) == expected_kind
    assert "sensitive" not in repr(raised.value)


def test_process_observation_sanitizes_a_docker_timeout() -> None:
    boundary = AgentContainerSealBoundary(
        docker=DockerBoundary(subprocess.TimeoutExpired(["docker", "secret"], 1)),
        container_name="agent-one",
    )

    with pytest.raises(AgentContainerSealBoundaryFailed) as raised:
        boundary.observe_processes(timeout_seconds=3.0)

    assert raised.value.kind == "agent_process_observation_failed"
    assert raised.value.__cause__ is None


def test_process_stop_kills_every_non_init_process_and_proves_zero_remains() -> None:
    docker = DockerBoundary(
        _completed(
            {
                "stopped_process_count": 2,
                "active_process_count_after_stop": 0,
            }
        )
    )
    boundary = AgentContainerSealBoundary(docker=docker, container_name="agent-one")

    evidence = boundary.stop_processes(timeout_seconds=3.0)

    assert evidence == AgentProcessStopEvidence(
        stopped_process_count=2,
        active_process_count_after_stop=0,
    )
    arguments, check, timeout_seconds = docker.calls[0]
    assert arguments[:4] == ("exec", "--user", "10001:10001", "agent-one")
    assert "SIGKILL" in arguments[6]
    assert "'/proc'" in arguments[6]
    assert "/cmdline" not in arguments[6]
    assert check is False
    assert timeout_seconds == 3.0


@pytest.mark.parametrize(
    ("response", "expected_kind"),
    (
        (_failed("sensitive Docker stderr"), "agent_process_stop_failed"),
        (
            _completed(
                {
                    "stopped_process_count": 1,
                    "active_process_count_after_stop": 1,
                }
            ),
            "agent_process_stop_incomplete",
        ),
        (
            _completed(
                {
                    "stopped_process_count": True,
                    "active_process_count_after_stop": 0,
                }
            ),
            "agent_process_stop_failed",
        ),
    ),
)
def test_process_stop_fails_closed_on_invalid_or_incomplete_evidence(
    response: subprocess.CompletedProcess[str],
    expected_kind: str,
) -> None:
    boundary = AgentContainerSealBoundary(
        docker=DockerBoundary(response),
        container_name="agent-one",
    )

    with pytest.raises(AgentContainerSealBoundaryFailed) as raised:
        boundary.stop_processes(timeout_seconds=3.0)

    assert raised.value.kind == expected_kind
    assert "sensitive" not in repr(raised.value)


def test_device_probe_uses_random_real_write_attempts_as_the_agent_user() -> None:
    docker = DockerBoundary(
        _completed(
            {
                "dev_shm_absent": True,
                "dev_write_denied": True,
                "dev_mqueue_write_denied": True,
            }
        )
    )
    boundary = AgentContainerSealBoundary(docker=docker, container_name="agent-one")

    evidence = boundary.verify_device_write_lockdown(timeout_seconds=2.5)

    assert evidence == DeviceWriteLockdownEvidence(
        dev_shm_absent=True,
        dev_write_denied=True,
        dev_mqueue_write_denied=True,
    )
    arguments, check, timeout_seconds = docker.calls[0]
    assert arguments[:4] == ("exec", "--user", "10001:10001", "agent-one")
    assert arguments[4:6] == ("node", "-e")
    probe_script = arguments[6]
    assert "randomUUID" in probe_script
    assert "O_CREAT" in probe_script
    assert "O_EXCL" in probe_script
    assert "'/dev'" in probe_script
    assert "'/dev/mqueue'" in probe_script
    assert "'/dev/shm'" in probe_script
    assert check is False
    assert timeout_seconds == 2.5


@pytest.mark.parametrize(
    ("payload", "expected_kind"),
    (
        (
            {
                "dev_shm_absent": False,
                "dev_write_denied": True,
                "dev_mqueue_write_denied": True,
            },
            "device_write_lockdown_not_enforced",
        ),
        (
            {
                "dev_shm_absent": True,
                "dev_write_denied": False,
                "dev_mqueue_write_denied": True,
            },
            "device_write_lockdown_not_enforced",
        ),
        (
            {
                "dev_shm_absent": True,
                "dev_write_denied": True,
                "dev_mqueue_write_denied": False,
            },
            "device_write_lockdown_not_enforced",
        ),
    ),
)
def test_device_probe_fails_closed_when_any_required_lockdown_is_missing(
    payload: dict[str, object],
    expected_kind: str,
) -> None:
    boundary = AgentContainerSealBoundary(
        docker=DockerBoundary(_completed(payload)),
        container_name="agent-one",
    )

    with pytest.raises(AgentContainerSealBoundaryFailed) as raised:
        boundary.verify_device_write_lockdown(timeout_seconds=2.0)

    assert raised.value.kind == expected_kind


@pytest.mark.parametrize(
    "response",
    (
        _failed("sensitive Docker stderr"),
        _completed(
            {
                "dev_shm_absent": 1,
                "dev_write_denied": True,
                "dev_mqueue_write_denied": True,
            }
        ),
        _completed(
            {
                "dev_shm_absent": True,
                "dev_write_denied": True,
                "dev_mqueue_write_denied": True,
                "extra": True,
            }
        ),
    ),
)
def test_device_probe_rejects_process_failure_or_non_exact_boolean_evidence(
    response: subprocess.CompletedProcess[str],
) -> None:
    boundary = AgentContainerSealBoundary(
        docker=DockerBoundary(response),
        container_name="agent-one",
    )

    with pytest.raises(AgentContainerSealBoundaryFailed) as raised:
        boundary.verify_device_write_lockdown(timeout_seconds=2.0)

    assert raised.value.kind == "device_write_probe_failed"
    assert "sensitive" not in repr(raised.value)


@pytest.mark.parametrize(
    "container_name",
    ("", "--agent", "agent name", "agent\nname"),
)
def test_boundary_rejects_unsafe_container_names(container_name: str) -> None:
    with pytest.raises(ValueError):
        AgentContainerSealBoundary(
            docker=DockerBoundary(),
            container_name=container_name,
        )


@pytest.mark.parametrize("timeout_seconds", (True, 0, -1, float("inf"), 301))
def test_boundary_rejects_unbounded_command_timeouts(timeout_seconds: float) -> None:
    boundary = AgentContainerSealBoundary(
        docker=DockerBoundary(),
        container_name="agent-one",
    )

    with pytest.raises(ValueError):
        boundary.observe_processes(timeout_seconds=timeout_seconds)


def test_real_process_and_device_seal_contract_when_local_docker_is_available(
    tmp_path: Path,
) -> None:
    docker_executable = shutil.which("docker")
    if docker_executable is None:
        pytest.skip("Docker CLI is unavailable")
    docker = IsolatedDockerClient(
        tmp_path / "docker-client",
        docker_executable=docker_executable,
    )
    daemon = docker.run("version", check=False)
    if daemon.returncode != 0:
        pytest.skip("local Docker daemon is unavailable")
    image = docker.resolve_local_image(PINNED_IMAGE_CONTENT_ID)
    if image is None:
        pytest.skip("the pinned local provider image is unavailable")
    assert image.content_id == PINNED_IMAGE_CONTENT_ID

    suffix = uuid.uuid4().hex
    owner = f"seal-boundary-{suffix}"
    agent_name = f"aml-seal-agent-{suffix}"
    container_id: str | None = None
    creation_attempted = False
    cleanup_proven = True
    try:
        creation_attempted = True
        container_id = docker.create_container(
            "create",
            "--name",
            agent_name,
            "--label",
            f"{OWNERSHIP_LABEL_KEY}={owner}",
            "--pull",
            "never",
            "--read-only",
            "--ipc",
            "none",
            "--tmpfs",
            "/dev/mqueue:ro,nosuid,nodev,noexec,mode=0555",
            "--tmpfs",
            "/tmp:rw,nosuid,nodev,noexec,uid=10001,gid=10001,mode=1777",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--pids-limit",
            "64",
            "--memory",
            "128m",
            "--cpus",
            "0.5",
            "--log-driver",
            "none",
            "--network",
            "none",
            "--user",
            "10001:10001",
            PINNED_IMAGE_CONTENT_ID,
            "sleep",
            "120",
        )
        docker.run("start", container_id)

        boundary = AgentContainerSealBoundary(
            docker=docker,
            container_name=agent_name,
        )
        assert boundary.verify_device_write_lockdown(
            timeout_seconds=5.0
        ) == DeviceWriteLockdownEvidence(
            dev_shm_absent=True,
            dev_write_denied=True,
            dev_mqueue_write_denied=True,
        )
        assert boundary.observe_processes(timeout_seconds=5.0) == AgentProcessObservation(
            active_process_count=0
        )
        writer_pid_path = "/tmp/agent-memory-lab-renamed-writer.pid"
        docker.run(
            "exec",
            "--detach",
            "--user",
            "10001:10001",
            agent_name,
            "node",
            "-e",
            """
'use strict';
const fs = require('fs');
process.title = 'renamed-writer';
fs.writeFileSync(process.argv[1], String(process.pid), {mode: 0o600});
setInterval(() => fs.appendFileSync('/tmp/renamed-writer-output', 'x'), 25);
""".strip(),
            writer_pid_path,
        )
        process_deadline = time.monotonic() + 5.0
        while True:
            active_process_count = boundary.observe_processes(
                timeout_seconds=5.0
            ).active_process_count
            if active_process_count >= 1:
                break
            if time.monotonic() >= process_deadline:
                pytest.fail("renamed writer did not become observable")
            time.sleep(0.025)
        stop_evidence = boundary.stop_processes(timeout_seconds=5.0)
        assert stop_evidence.stopped_process_count >= 1
        assert stop_evidence.active_process_count_after_stop == 0
        assert boundary.observe_processes(timeout_seconds=5.0) == AgentProcessObservation(
            active_process_count=0
        )
    finally:
        if creation_attempted:
            try:
                cleanup_proven = docker.force_remove_container(
                    container_id,
                    fallback_identity=ExpectedContainerIdentity(
                        name=agent_name,
                        image_content_id=PINNED_IMAGE_CONTENT_ID,
                        ownership_label_key=OWNERSHIP_LABEL_KEY,
                        ownership_label_value=owner,
                    ),
                )
            except Exception:
                cleanup_proven = False
        assert cleanup_proven
