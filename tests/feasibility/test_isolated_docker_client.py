from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tools.feasibility_checks._support.isolated_docker_client import (
    AMBIGUOUS_CREATE_RECONCILIATION_SECONDS,
    DOCKER_COMMAND_TIMEOUT_SECONDS,
    ExpectedContainerIdentity,
    ExpectedNetworkIdentity,
    IsolatedDockerClient,
)

PROVIDER_CREDENTIAL_VARIABLES = (
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "CLAUDE_CODE_OAUTH_TOKEN",
    "OPENAI_API_KEY",
    "OPENAI_ACCESS_TOKEN",
    "CODEX_API_KEY",
)
IMAGE_CONTENT_ID = "sha256:" + ("d" * 64)
CONTAINER_ID = "e" * 64
CONTAINER_NAME = "agent-memory-lab-ambiguous-create"
NETWORK_ID = "f" * 64
NETWORK_NAME = "agent-memory-lab-ambiguous-network-create"
OWNERSHIP_LABEL_KEY = "agent-memory-lab.feasibility-owner"
CHECK_SCRIPTS = (
    "tools/feasibility_checks/container_execution_safety_skeleton/check.py",
    "tools/feasibility_checks/container_execution_readonly_finalization/check.py",
)


def test_ambiguous_create_reconciliation_window_covers_the_command_timeout() -> None:
    assert AMBIGUOUS_CREATE_RECONCILIATION_SECONDS >= DOCKER_COMMAND_TIMEOUT_SECONDS


@pytest.mark.parametrize("relative_script", CHECK_SCRIPTS)
def test_check_module_loads_outside_the_repository_working_directory(
    tmp_path: Path,
    relative_script: str,
) -> None:
    repository_root = Path(__file__).resolve().parents[2]
    script = repository_root / relative_script
    loader = """
import importlib.util
import sys

spec = importlib.util.spec_from_file_location("feasibility_check_under_test", sys.argv[1])
module = importlib.util.module_from_spec(spec)
assert spec.loader is not None
spec.loader.exec_module(module)
"""

    completed = subprocess.run(
        [sys.executable, "-c", loader, str(script)],
        cwd=tmp_path,
        env={"PATH": os.environ["PATH"], "PYTHONPATH": ""},
        capture_output=True,
        text=True,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr


def test_docker_client_uses_an_isolated_minimal_environment(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setenv("HOME", "/host/home-must-not-be-used")
    monkeypatch.setenv("DOCKER_CONFIG", "/host/docker-config-must-not-be-used")
    monkeypatch.setenv("DOCKER_HOST", "tcp://remote-daemon-must-not-be-used:2376")
    for name in PROVIDER_CREDENTIAL_VARIABLES:
        monkeypatch.setenv(name, "synthetic-secret-must-not-be-forwarded")

    observed: dict[str, object] = {}

    def boundary_runner(
        command: list[str],
        **kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        observed["command"] = command
        observed["environment"] = kwargs["env"]
        return subprocess.CompletedProcess(command, 0, "[]\n", "")

    client_root = tmp_path / "docker-client"
    docker = IsolatedDockerClient(client_root, runner=boundary_runner)
    docker.run("image", "inspect", "local-image", check=False)

    assert observed["command"] == ["docker", "image", "inspect", "local-image"]
    assert observed["environment"] == {
        "PATH": os.environ["PATH"],
        "HOME": str(client_root / "home"),
        "DOCKER_CONFIG": str(client_root / "docker-config"),
    }
    assert stat.S_IMODE((client_root / "home").stat().st_mode) == 0o700
    assert stat.S_IMODE((client_root / "docker-config").stat().st_mode) == 0o700


def test_docker_client_exposes_only_a_copy_of_its_safe_subprocess_environment(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-secret-must-not-be-forwarded")
    docker = IsolatedDockerClient(tmp_path)

    first = docker.subprocess_environment()
    first["HOME"] = "/mutated-by-caller"
    second = docker.subprocess_environment()

    assert set(second) == {"PATH", "HOME", "DOCKER_CONFIG"}
    assert second["HOME"] == str(tmp_path / "home")
    assert "OPENAI_API_KEY" not in second


def test_docker_client_can_pin_every_invocation_to_one_exact_executable(
    tmp_path: Path,
) -> None:
    observed: list[str] = []

    def boundary_runner(command: list[str], **kwargs: object):
        del kwargs
        observed.extend(command)
        return subprocess.CompletedProcess(command, 0, "", "")

    docker = IsolatedDockerClient(
        tmp_path,
        runner=boundary_runner,
        docker_executable="/trusted/docker",
    )

    docker.run("version")

    assert observed == ["/trusted/docker", "version"]
    assert docker.executable == "/trusted/docker"


def test_docker_client_accepts_one_bounded_timeout_for_close_deadline_remaining(
    tmp_path: Path,
) -> None:
    observed_timeout: list[float] = []

    def boundary_runner(command: list[str], **kwargs: object):
        del command
        observed_timeout.append(kwargs["timeout"])  # type: ignore[arg-type]
        return subprocess.CompletedProcess([], 0, "", "")

    docker = IsolatedDockerClient(tmp_path, runner=boundary_runner)

    docker.run("version", timeout_seconds=0.25)

    assert observed_timeout == [0.25]


def test_docker_run_rejects_success_returned_after_its_fixed_absolute_deadline(
    tmp_path: Path,
) -> None:
    now = [100.0]

    def delayed_runner(
        command: list[str],
        **kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        assert kwargs["timeout"] == pytest.approx(3.0)
        now[0] = 103.5
        return subprocess.CompletedProcess(command, 0, "", "")

    docker = IsolatedDockerClient(
        tmp_path,
        runner=delayed_runner,
        clock=lambda: now[0],
    )

    with pytest.raises(subprocess.TimeoutExpired):
        docker.run(
            "rm",
            "--force",
            CONTAINER_ID,
            check=False,
            absolute_deadline_monotonic=103.0,
        )


def test_default_docker_runner_recomputes_after_delayed_popen(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [100.0]
    real_popen = subprocess.Popen

    def delayed_popen(*arguments: object, **keywords: object):
        process = real_popen(*arguments, **keywords)
        now[0] = 103.0
        return process

    monkeypatch.setattr(
        "tools.feasibility_checks._support.isolated_docker_client.subprocess.Popen",
        delayed_popen,
    )
    docker = IsolatedDockerClient(
        tmp_path,
        docker_executable=sys.executable,
        clock=lambda: now[0],
    )

    started = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired):
        docker.run(
            "-c",
            "import time; time.sleep(1)",
            absolute_deadline_monotonic=103.0,
        )

    assert time.monotonic() - started < 0.5


def test_default_docker_runner_reserves_termination_inside_absolute_deadline(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    observed_wait_timeouts: list[float | None] = []

    class FakeProcess:
        returncode = 0

        def communicate(self, timeout: float | None = None) -> tuple[str, str]:
            observed_wait_timeouts.append(timeout)
            return "", ""

    monkeypatch.setattr(
        "tools.feasibility_checks._support.isolated_docker_client.subprocess.Popen",
        lambda *_arguments, **_keywords: FakeProcess(),
    )
    docker = IsolatedDockerClient(
        tmp_path,
        docker_executable=sys.executable,
        clock=lambda: 100.0,
    )

    docker.run(
        "-c",
        "pass",
        absolute_deadline_monotonic=101.0,
    )

    assert observed_wait_timeouts == [0.75]


def test_default_docker_runner_timeout_does_not_wait_for_descendant_held_pipes(
    tmp_path: Path,
) -> None:
    docker = IsolatedDockerClient(
        tmp_path,
        docker_executable=sys.executable,
    )
    script = (
        "import subprocess, sys, time; "
        "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(5)']); "
        "time.sleep(5)"
    )

    started = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired):
        docker.run("-c", script, timeout_seconds=0.05)

    assert time.monotonic() - started < 0.5


def test_local_image_resolution_returns_immutable_id_and_platform(tmp_path: Path) -> None:
    def boundary_runner(
        command: list[str],
        **kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(
            command,
            0,
            f"{IMAGE_CONTENT_ID}\tlinux\tarm64\n",
            "",
        )

    docker = IsolatedDockerClient(tmp_path, runner=boundary_runner)

    image = docker.resolve_local_image("mutable:tag")

    assert image is not None
    assert image.content_id == IMAGE_CONTENT_ID
    assert image.platform == "linux/arm64"


def test_local_image_resolution_distinguishes_missing_image_from_daemon_failure(
    tmp_path: Path,
) -> None:
    responses = iter(
        (
            subprocess.CompletedProcess([], 1, "", "Error: No such image: mutable:tag"),
            subprocess.CompletedProcess([], 1, "", "Cannot connect to the Docker daemon"),
        )
    )

    def boundary_runner(
        command: list[str],
        **kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        response = next(responses)
        return subprocess.CompletedProcess(
            command,
            response.returncode,
            response.stdout,
            response.stderr,
        )

    docker = IsolatedDockerClient(tmp_path, runner=boundary_runner)

    assert docker.resolve_local_image("mutable:tag") is None
    with pytest.raises(RuntimeError, match="image inspection failed"):
        docker.resolve_local_image("mutable:tag")


def test_container_absence_proof_fails_closed_when_docker_ps_fails(tmp_path: Path) -> None:
    def boundary_runner(
        command: list[str],
        **kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        if command[1:3] == ["rm", "--force"]:
            return subprocess.CompletedProcess(command, 1, "", "remove failed")
        if kwargs["check"]:
            raise subprocess.CalledProcessError(125, command, stderr="daemon unavailable")
        raise AssertionError(command)

    docker = IsolatedDockerClient(tmp_path, runner=boundary_runner)

    with pytest.raises(subprocess.CalledProcessError):
        docker.force_remove_container(CONTAINER_ID)


def test_container_removal_timeout_retries_and_proves_absence(tmp_path: Path) -> None:
    observed: list[tuple[str, ...]] = []
    removal_attempts = 0
    absence_checks = 0

    def boundary_runner(
        command: list[str],
        **kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        nonlocal absence_checks, removal_attempts
        arguments = tuple(command[1:])
        observed.append(arguments)
        if arguments[:2] == ("rm", "--force"):
            removal_attempts += 1
            if removal_attempts == 1:
                raise subprocess.TimeoutExpired(command, timeout=15)
            return subprocess.CompletedProcess(command, 0, CONTAINER_ID + "\n", "")
        if arguments[0] == "ps":
            absence_checks += 1
            stdout = CONTAINER_ID + "\n" if absence_checks == 1 else ""
            return subprocess.CompletedProcess(command, 0, stdout, "")
        raise AssertionError(arguments)

    docker = IsolatedDockerClient(tmp_path, runner=boundary_runner)

    assert docker.force_remove_container(CONTAINER_ID)
    assert removal_attempts == 2
    assert absence_checks == 2


def test_container_absence_check_timeout_uses_the_remaining_removal_attempt(
    tmp_path: Path,
) -> None:
    removal_attempts = 0
    absence_checks = 0

    def boundary_runner(
        command: list[str],
        **kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        nonlocal absence_checks, removal_attempts
        arguments = tuple(command[1:])
        if arguments[:2] == ("rm", "--force"):
            removal_attempts += 1
            return subprocess.CompletedProcess(command, 0, CONTAINER_ID + "\n", "")
        if arguments[0] == "ps":
            absence_checks += 1
            if absence_checks == 1:
                raise subprocess.TimeoutExpired(command, timeout=15)
            return subprocess.CompletedProcess(command, 0, "", "")
        raise AssertionError(arguments)

    docker = IsolatedDockerClient(tmp_path, runner=boundary_runner)

    assert docker.force_remove_container(CONTAINER_ID)
    assert removal_attempts == 2
    assert absence_checks == 2


def test_container_removal_never_restarts_an_absolute_parent_deadline(
    tmp_path: Path,
) -> None:
    now = [100.0]
    observed_timeouts: list[float] = []

    def timing_out_runner(
        command: list[str],
        **kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        timeout = kwargs["timeout"]
        assert isinstance(timeout, float)
        observed_timeouts.append(timeout)
        now[0] += timeout
        raise subprocess.TimeoutExpired(command, timeout=timeout)

    docker = IsolatedDockerClient(
        tmp_path,
        runner=timing_out_runner,
        clock=lambda: now[0],
    )

    assert (
        docker.force_remove_container(
            CONTAINER_ID,
            absolute_deadline_monotonic=103.0,
        )
        is False
    )
    assert sum(observed_timeouts) == pytest.approx(3.0)
    assert now[0] == pytest.approx(103.0)


def test_container_absence_response_at_parent_deadline_is_not_proof(
    tmp_path: Path,
) -> None:
    now = [100.0]

    def late_absence_runner(
        command: list[str],
        **_kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        arguments = tuple(command[1:])
        if arguments[:2] == ("rm", "--force"):
            return subprocess.CompletedProcess(command, 0, CONTAINER_ID + "\n", "")
        if arguments[0] == "ps":
            now[0] = 103.0
            return subprocess.CompletedProcess(command, 0, "", "")
        raise AssertionError(arguments)

    docker = IsolatedDockerClient(
        tmp_path,
        runner=late_absence_runner,
        clock=lambda: now[0],
    )

    assert (
        docker.force_remove_container(
            CONTAINER_ID,
            absolute_deadline_monotonic=103.0,
        )
        is False
    )


def test_parent_deadline_does_not_replace_ambiguous_reconciliation_window(
    tmp_path: Path,
) -> None:
    now = [0.0]
    observations = 0

    def absent_runner(
        command: list[str],
        **_kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        nonlocal observations
        assert tuple(command[1:3]) == ("container", "inspect")
        observations += 1
        return subprocess.CompletedProcess(
            command,
            1,
            "",
            f"Error: No such object: {CONTAINER_NAME}",
        )

    docker = IsolatedDockerClient(
        tmp_path,
        runner=absent_runner,
        clock=lambda: now[0],
        sleeper=lambda _: now.__setitem__(0, now[0] + 1.0),
        ambiguous_create_reconciliation_seconds=2.0,
    )

    assert docker.force_remove_container(
        None,
        fallback_identity=_expected_container_identity(),
        absolute_deadline_monotonic=10.0,
    )
    assert observations == 4


def test_container_creation_rejects_an_image_style_sha256_identifier(tmp_path: Path) -> None:
    def boundary_runner(
        command: list[str],
        **kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(command, 0, "sha256:" + CONTAINER_ID + "\n", "")

    docker = IsolatedDockerClient(tmp_path, runner=boundary_runner)

    with pytest.raises(RuntimeError, match="container id"):
        docker.create_container("create", IMAGE_CONTENT_ID)


def test_ambiguous_create_reconciliation_removes_a_late_owned_container_by_id(
    tmp_path: Path,
) -> None:
    observed: list[tuple[str, ...]] = []
    now = [0.0]

    def boundary_runner(
        command: list[str],
        **kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        arguments = tuple(command[1:])
        observed.append(arguments)
        if arguments[:2] == ("container", "inspect"):
            if now[0] < 3.0:
                return subprocess.CompletedProcess(
                    command,
                    1,
                    "",
                    f"Error: No such object: {CONTAINER_NAME}",
                )
            return subprocess.CompletedProcess(
                command,
                0,
                json.dumps(
                    [
                        {
                            "Id": CONTAINER_ID,
                            "Name": f"/{CONTAINER_NAME}",
                            "Image": IMAGE_CONTENT_ID,
                            "Config": {"Labels": {OWNERSHIP_LABEL_KEY: CONTAINER_NAME}},
                        }
                    ]
                ),
                "",
            )
        if arguments[:2] == ("rm", "--force"):
            return subprocess.CompletedProcess(command, 0, CONTAINER_ID + "\n", "")
        if arguments[0] == "ps":
            return subprocess.CompletedProcess(command, 0, "", "")
        raise AssertionError(arguments)

    docker = IsolatedDockerClient(
        tmp_path,
        runner=boundary_runner,
        clock=lambda: now[0],
        sleeper=lambda _: now.__setitem__(0, now[0] + 1.0),
    )

    assert docker.force_remove_container(
        None,
        fallback_identity=_expected_container_identity(),
    )
    assert ("rm", "--force", CONTAINER_ID) in observed
    assert ("rm", "--force", CONTAINER_NAME) not in observed


def test_ambiguous_container_create_requires_two_deadline_end_absence_observations(
    tmp_path: Path,
) -> None:
    now = [0.0]
    removed = False

    def boundary_runner(
        command: list[str],
        **kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        nonlocal removed
        arguments = tuple(command[1:])
        if arguments[:2] == ("container", "inspect"):
            if now[0] <= 2.0:
                return subprocess.CompletedProcess(
                    command,
                    1,
                    "",
                    f"Error: No such object: {CONTAINER_NAME}",
                )
            return subprocess.CompletedProcess(
                command,
                0,
                json.dumps(
                    [
                        {
                            "Id": CONTAINER_ID,
                            "Name": f"/{CONTAINER_NAME}",
                            "Image": IMAGE_CONTENT_ID,
                            "Config": {"Labels": {OWNERSHIP_LABEL_KEY: CONTAINER_NAME}},
                        }
                    ]
                ),
                "",
            )
        if arguments[:2] == ("rm", "--force"):
            removed = True
            return subprocess.CompletedProcess(command, 0, CONTAINER_ID + "\n", "")
        if arguments[0] == "ps":
            return subprocess.CompletedProcess(command, 0, "", "")
        raise AssertionError(arguments)

    docker = IsolatedDockerClient(
        tmp_path,
        runner=boundary_runner,
        clock=lambda: now[0],
        sleeper=lambda _: now.__setitem__(0, now[0] + 1.0),
        ambiguous_create_reconciliation_seconds=2.0,
    )

    assert docker.force_remove_container(
        None,
        fallback_identity=_expected_container_identity(),
    )
    assert removed


def test_ambiguous_create_reconciliation_refuses_a_name_collision(tmp_path: Path) -> None:
    observed: list[tuple[str, ...]] = []

    def boundary_runner(
        command: list[str],
        **kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        arguments = tuple(command[1:])
        observed.append(arguments)
        return subprocess.CompletedProcess(
            command,
            0,
            json.dumps(
                [
                    {
                        "Id": CONTAINER_ID,
                        "Name": f"/{CONTAINER_NAME}",
                        "Image": IMAGE_CONTENT_ID,
                        "Config": {"Labels": {OWNERSHIP_LABEL_KEY: "someone-else"}},
                    }
                ]
            ),
            "",
        )

    docker = IsolatedDockerClient(tmp_path, runner=boundary_runner)

    with pytest.raises(RuntimeError, match="label"):
        docker.force_remove_container(
            None,
            fallback_identity=_expected_container_identity(),
        )

    assert not any(arguments[:2] == ("rm", "--force") for arguments in observed)


def test_ambiguous_create_reconciliation_rejects_unrelated_absence(
    tmp_path: Path,
) -> None:
    def boundary_runner(
        command: list[str],
        **kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(
            command,
            1,
            "",
            "Error: No such object: somebody-else",
        )

    docker = IsolatedDockerClient(tmp_path, runner=boundary_runner)

    with pytest.raises(RuntimeError, match="named-container inspection"):
        docker.force_remove_container(
            None,
            fallback_identity=_expected_container_identity(),
        )


def test_ambiguous_create_inspect_timeout_retries_within_the_deadline(
    tmp_path: Path,
) -> None:
    now = [0.0]
    inspections = 0

    def boundary_runner(
        command: list[str],
        **kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        nonlocal inspections
        arguments = tuple(command[1:])
        if arguments[:2] == ("container", "inspect"):
            inspections += 1
            if inspections == 1:
                raise subprocess.TimeoutExpired(command, timeout=15)
            return subprocess.CompletedProcess(
                command,
                0,
                json.dumps(
                    [
                        {
                            "Id": CONTAINER_ID,
                            "Name": f"/{CONTAINER_NAME}",
                            "Image": IMAGE_CONTENT_ID,
                            "Config": {"Labels": {OWNERSHIP_LABEL_KEY: CONTAINER_NAME}},
                        }
                    ]
                ),
                "",
            )
        if arguments[:2] == ("rm", "--force"):
            return subprocess.CompletedProcess(command, 0, CONTAINER_ID + "\n", "")
        if arguments[0] == "ps":
            return subprocess.CompletedProcess(command, 0, "", "")
        raise AssertionError(arguments)

    docker = IsolatedDockerClient(
        tmp_path,
        runner=boundary_runner,
        clock=lambda: now[0],
        sleeper=lambda _: now.__setitem__(0, now[0] + 1.0),
    )

    assert docker.force_remove_container(
        None,
        fallback_identity=_expected_container_identity(),
    )
    assert inspections == 2


def test_ambiguous_network_create_removes_a_late_owned_network_by_id(
    tmp_path: Path,
) -> None:
    observed: list[tuple[str, ...]] = []
    now = [0.0]
    removed = False

    def boundary_runner(
        command: list[str],
        **kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        nonlocal removed
        arguments = tuple(command[1:])
        observed.append(arguments)
        if arguments[:2] == ("network", "inspect"):
            reference = arguments[2]
            if reference == NETWORK_NAME and now[0] < 3.0:
                return subprocess.CompletedProcess(
                    command,
                    1,
                    "",
                    f"No such network: {reference}",
                )
            if reference == NETWORK_ID and removed:
                return subprocess.CompletedProcess(
                    command,
                    1,
                    "",
                    f"No such network: {reference}",
                )
            return subprocess.CompletedProcess(
                command,
                0,
                json.dumps(
                    [
                        {
                            "Id": NETWORK_ID,
                            "Name": NETWORK_NAME,
                            "Driver": "bridge",
                            "Internal": True,
                            "Labels": {OWNERSHIP_LABEL_KEY: NETWORK_NAME},
                        }
                    ]
                ),
                "",
            )
        if arguments[:2] == ("network", "rm"):
            assert arguments[2] == NETWORK_ID
            removed = True
            return subprocess.CompletedProcess(command, 0, NETWORK_ID + "\n", "")
        raise AssertionError(arguments)

    docker = IsolatedDockerClient(
        tmp_path,
        runner=boundary_runner,
        clock=lambda: now[0],
        sleeper=lambda _: now.__setitem__(0, now[0] + 1.0),
    )

    assert docker.force_remove_network(
        None,
        fallback_identity=_expected_network_identity(),
    )
    assert ("network", "rm", NETWORK_ID) in observed
    assert ("network", "rm", NETWORK_NAME) not in observed


def test_ambiguous_network_create_requires_two_deadline_end_absence_observations(
    tmp_path: Path,
) -> None:
    now = [0.0]
    removed = False

    def boundary_runner(
        command: list[str],
        **kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        nonlocal removed
        arguments = tuple(command[1:])
        if arguments[:2] == ("network", "inspect"):
            reference = arguments[2]
            if reference == NETWORK_NAME and now[0] <= 2.0:
                return subprocess.CompletedProcess(
                    command,
                    1,
                    "",
                    f"No such network: {reference}",
                )
            if reference == NETWORK_ID and removed:
                return subprocess.CompletedProcess(
                    command,
                    1,
                    "",
                    f"No such network: {reference}",
                )
            return subprocess.CompletedProcess(
                command,
                0,
                json.dumps(
                    [
                        {
                            "Id": NETWORK_ID,
                            "Name": NETWORK_NAME,
                            "Driver": "bridge",
                            "Internal": True,
                            "Labels": {OWNERSHIP_LABEL_KEY: NETWORK_NAME},
                        }
                    ]
                ),
                "",
            )
        if arguments[:2] == ("network", "rm"):
            removed = True
            return subprocess.CompletedProcess(command, 0, NETWORK_ID + "\n", "")
        raise AssertionError(arguments)

    docker = IsolatedDockerClient(
        tmp_path,
        runner=boundary_runner,
        clock=lambda: now[0],
        sleeper=lambda _: now.__setitem__(0, now[0] + 1.0),
        ambiguous_create_reconciliation_seconds=2.0,
    )

    assert docker.force_remove_network(
        None,
        fallback_identity=_expected_network_identity(),
    )
    assert removed


@pytest.mark.parametrize(
    ("mismatch", "message"),
    (
        ("name", "network name"),
        ("owner_label", "network label"),
        ("driver", "network driver"),
        ("internal", "network internal mode"),
    ),
)
def test_ambiguous_network_create_refuses_an_identity_mismatch_before_removal(
    tmp_path: Path,
    mismatch: str,
    message: str,
) -> None:
    observed: list[tuple[str, ...]] = []
    network = {
        "Id": NETWORK_ID,
        "Name": NETWORK_NAME,
        "Driver": "bridge",
        "Internal": True,
        "Labels": {OWNERSHIP_LABEL_KEY: NETWORK_NAME},
    }
    if mismatch == "owner_label":
        network["Labels"] = {OWNERSHIP_LABEL_KEY: "someone-else"}
    elif mismatch == "internal":
        network["Internal"] = False
    else:
        network[mismatch.capitalize()] = f"unexpected-{mismatch}"

    def boundary_runner(
        command: list[str],
        **kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        arguments = tuple(command[1:])
        observed.append(arguments)
        return subprocess.CompletedProcess(command, 0, json.dumps([network]), "")

    docker = IsolatedDockerClient(tmp_path, runner=boundary_runner)

    with pytest.raises(RuntimeError, match=message):
        docker.force_remove_network(
            None,
            fallback_identity=_expected_network_identity(),
        )

    assert not any(arguments[:2] == ("network", "rm") for arguments in observed)


def test_ambiguous_network_create_never_removes_by_name_or_unverified_id(
    tmp_path: Path,
) -> None:
    observed: list[tuple[str, ...]] = []

    def boundary_runner(
        command: list[str],
        **kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        arguments = tuple(command[1:])
        observed.append(arguments)
        return subprocess.CompletedProcess(
            command,
            0,
            json.dumps(
                [
                    {
                        "Id": "not-a-network-id",
                        "Name": NETWORK_NAME,
                        "Driver": "bridge",
                        "Internal": True,
                        "Labels": {OWNERSHIP_LABEL_KEY: NETWORK_NAME},
                    }
                ]
            ),
            "",
        )

    docker = IsolatedDockerClient(tmp_path, runner=boundary_runner)

    with pytest.raises(RuntimeError, match="network id"):
        docker.force_remove_network(
            None,
            fallback_identity=_expected_network_identity(),
        )

    assert not any(arguments[:2] == ("network", "rm") for arguments in observed)


def test_ambiguous_network_create_fails_closed_when_the_daemon_cannot_inspect(
    tmp_path: Path,
) -> None:
    def boundary_runner(
        command: list[str],
        **kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(
            command,
            1,
            "",
            "Cannot connect to the Docker daemon",
        )

    docker = IsolatedDockerClient(tmp_path, runner=boundary_runner)

    with pytest.raises(RuntimeError, match="named-network inspection"):
        docker.force_remove_network(
            None,
            fallback_identity=_expected_network_identity(),
        )


def test_ambiguous_network_create_inspect_timeout_fails_closed_at_the_deadline(
    tmp_path: Path,
) -> None:
    now = [0.0]

    def boundary_runner(
        command: list[str],
        **kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(command, timeout=15)

    docker = IsolatedDockerClient(
        tmp_path,
        runner=boundary_runner,
        clock=lambda: now[0],
        sleeper=lambda _: now.__setitem__(0, now[0] + 1.0),
        ambiguous_create_reconciliation_seconds=1.0,
    )

    with pytest.raises(RuntimeError, match="network-create reconciliation timed out"):
        docker.force_remove_network(
            None,
            fallback_identity=_expected_network_identity(),
        )


def test_network_removal_timeouts_never_claim_absence_without_inspection(
    tmp_path: Path,
) -> None:
    removal_attempts = 0
    inspection_attempts = 0

    def boundary_runner(
        command: list[str],
        **kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        nonlocal inspection_attempts, removal_attempts
        arguments = tuple(command[1:])
        if arguments[:2] == ("network", "rm"):
            removal_attempts += 1
        elif arguments[:2] == ("network", "inspect"):
            inspection_attempts += 1
        else:
            raise AssertionError(arguments)
        raise subprocess.TimeoutExpired(command, timeout=15)

    docker = IsolatedDockerClient(tmp_path, runner=boundary_runner)

    assert not docker.force_remove_network(NETWORK_ID)
    assert removal_attempts == 2
    assert inspection_attempts == 2


def test_network_absence_accepts_a_not_found_error_for_the_exact_id(
    tmp_path: Path,
) -> None:
    def boundary_runner(
        command: list[str],
        **kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        arguments = tuple(command[1:])
        if arguments[:2] == ("network", "rm"):
            return subprocess.CompletedProcess(command, 1, "", "remove failed")
        if arguments[:2] == ("network", "inspect"):
            return subprocess.CompletedProcess(
                command,
                1,
                "",
                f"Error response from daemon: network {NETWORK_ID} not found",
            )
        raise AssertionError(arguments)

    docker = IsolatedDockerClient(tmp_path, runner=boundary_runner)

    assert docker.force_remove_network(NETWORK_ID)


@pytest.mark.parametrize(
    "failure",
    (
        "Error response from daemon: network driver not found",
        "Error response from daemon: No such network: somebody-else",
    ),
)
def test_network_absence_rejects_an_unrelated_daemon_not_found_error(
    tmp_path: Path,
    failure: str,
) -> None:
    def boundary_runner(
        command: list[str],
        **kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        arguments = tuple(command[1:])
        if arguments[:2] == ("network", "rm"):
            return subprocess.CompletedProcess(command, 1, "", "remove failed")
        if arguments[:2] == ("network", "inspect"):
            return subprocess.CompletedProcess(
                command,
                1,
                "",
                failure,
            )
        raise AssertionError(arguments)

    docker = IsolatedDockerClient(tmp_path, runner=boundary_runner)

    with pytest.raises(RuntimeError, match="network absence inspection failed"):
        docker.force_remove_network(NETWORK_ID)


def _expected_container_identity() -> ExpectedContainerIdentity:
    return ExpectedContainerIdentity(
        name=CONTAINER_NAME,
        image_content_id=IMAGE_CONTENT_ID,
        ownership_label_key=OWNERSHIP_LABEL_KEY,
        ownership_label_value=CONTAINER_NAME,
    )


def _expected_network_identity() -> ExpectedNetworkIdentity:
    return ExpectedNetworkIdentity(
        name=NETWORK_NAME,
        driver="bridge",
        internal=True,
        ownership_label_key=OWNERSHIP_LABEL_KEY,
        ownership_label_value=NETWORK_NAME,
    )
