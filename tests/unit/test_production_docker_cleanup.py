from __future__ import annotations

import subprocess

import pytest

from agent_memory_lab.implementations.execution import production_docker_cleanup


def test_emergency_cleanup_removes_containers_networks_then_volumes_and_proves_absence(
    monkeypatch,
    capsys,
) -> None:
    resources = {
        "container": ["container-1"],
        "network": ["agent-network", "egress-network"],
        "volume": ["volume-1"],
    }
    removals: list[str] = []

    def run(_docker: str, *arguments: str) -> subprocess.CompletedProcess[str]:
        if arguments[:2] == ("ps", "--all"):
            values = resources["container"]
        elif arguments[:2] == ("network", "ls"):
            values = resources["network"]
        elif arguments[:2] == ("volume", "ls"):
            values = resources["volume"]
        elif arguments[:2] == ("rm", "--force"):
            removals.append("container")
            resources["container"] = []
            values = []
        elif arguments[:2] == ("network", "rm"):
            removals.append("network")
            resources["network"] = []
            values = []
        elif arguments[:3] == ("volume", "rm", "--force"):
            removals.append("volume")
            resources["volume"] = []
            values = []
        else:
            raise AssertionError(arguments)
        return subprocess.CompletedProcess(
            arguments,
            0,
            "".join(f"{value}\n" for value in values),
            "",
        )

    monkeypatch.setattr(production_docker_cleanup, "_run", run)

    assert production_docker_cleanup.main(["docker", "run-1"]) == 0
    assert removals == ["container", "network", "volume"]
    assert '"resource_absent":true' in capsys.readouterr().out


def test_emergency_cleanup_fails_if_a_run_network_remains(monkeypatch) -> None:
    def run(_docker: str, *arguments: str) -> subprocess.CompletedProcess[str]:
        output = "network-still-present\n" if arguments[:2] == ("network", "ls") else ""
        return subprocess.CompletedProcess(arguments, 0, output, "")

    monkeypatch.setattr(production_docker_cleanup, "_run", run)

    assert production_docker_cleanup.main(["docker", "run-1"]) == 1


@pytest.mark.parametrize(
    "run_id",
    ("", "--bad", "run\nother", "run/other", "run id"),
)
def test_emergency_cleanup_rejects_unsafe_run_id_before_docker(
    monkeypatch,
    run_id: str,
) -> None:
    called = False

    def run(*_arguments: object) -> subprocess.CompletedProcess[str]:
        nonlocal called
        called = True
        raise AssertionError("unsafe run id reached Docker")

    monkeypatch.setattr(production_docker_cleanup, "_run", run)

    assert production_docker_cleanup.main(["docker", run_id]) == 2
    assert called is False


@pytest.mark.parametrize(
    "daemon_output",
    (
        "--bad\n",
        "safe-id\nbad identity\n",
        "safe-id\nbad/identity\n",
        "safe-id\n-bad\n",
    ),
)
def test_emergency_cleanup_rejects_unsafe_daemon_identity_before_remove(
    monkeypatch,
    daemon_output: str,
) -> None:
    removal_attempted = False

    def run(_docker: str, *arguments: str) -> subprocess.CompletedProcess[str]:
        nonlocal removal_attempted
        if arguments[:2] == ("ps", "--all"):
            return subprocess.CompletedProcess(arguments, 0, daemon_output, "")
        removal_attempted = True
        raise AssertionError("unsafe daemon identity reached a Docker removal command")

    monkeypatch.setattr(production_docker_cleanup, "_run", run)

    assert production_docker_cleanup.main(["docker", "run-1"]) == 1
    assert removal_attempted is False
