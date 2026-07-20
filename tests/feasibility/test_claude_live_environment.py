from __future__ import annotations

import json
import subprocess
from copy import deepcopy
from pathlib import Path

import pytest

from tools.feasibility_checks._support.isolated_docker_client import (
    IsolatedDockerClient,
)
from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh import (
    live_environment,
)
from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh.live_environment import (  # noqa: E501
    ClaudeAgentRuntimeStorageTopologyObservation,
    ClaudeDeclaredGatewayEnvironment,
    inspect_claude_agent_runtime_storage_topology,
)

CONTAINER_ID = "a" * 64
EXPECTED_TMPFS = {
    "/home/agent": ("rw,nosuid,nodev,noexec,uid=10001,gid=10001,mode=0700"),
    "/workspace": ("rw,nosuid,nodev,noexec,uid=10001,gid=10001,mode=0700"),
    "/tmp": ("rw,nosuid,nodev,noexec,uid=10001,gid=10001,mode=0700"),
    "/credential-store": ("rw,nosuid,nodev,noexec,uid=0,gid=0,mode=0711"),
    "/dev/mqueue": "ro,nosuid,nodev,noexec,mode=0555",
}
EXPECTED_RAW_TOOL_MASK_CONFIGURATION = {
    "Type": "tmpfs",
    "Target": "/opt/agent-memory-lab/raw-tools",
    "TmpfsOptions": {"SizeBytes": 64 * 1024, "Mode": 0o700},
}
EXPECTED_RAW_TOOL_MASK_RUNTIME = {
    "Type": "tmpfs",
    "Destination": "/opt/agent-memory-lab/raw-tools",
    "Source": "",
    "RW": True,
}


def test_agent_runtime_storage_inspect_returns_exact_secret_free_observation(
    tmp_path: Path,
) -> None:
    commands: list[list[str]] = []
    docker = _docker_for_inspection(
        tmp_path,
        _valid_inspection(),
        commands=commands,
    )

    observation = inspect_claude_agent_runtime_storage_topology(
        docker,
        container_id=CONTAINER_ID,
    )

    assert observation == ClaudeAgentRuntimeStorageTopologyObservation(
        agent_rootfs_read_only=True,
        declared_writable_tmpfs_topology_exact=True,
        host_mounts_absent=True,
    )
    assert commands == [["docker", "inspect", CONTAINER_ID]]
    assert set(vars(observation)) == {
        "agent_rootfs_read_only",
        "declared_writable_tmpfs_topology_exact",
        "host_mounts_absent",
        "raw_tool_mask_mount_exact",
    }


def test_v5_agent_runtime_storage_inspect_retains_exact_root_only_raw_mask(
    tmp_path: Path,
) -> None:
    inspection = _valid_inspection()
    inspection[0]["HostConfig"]["Mounts"] = [deepcopy(EXPECTED_RAW_TOOL_MASK_CONFIGURATION)]
    inspection[0]["Mounts"] = [deepcopy(EXPECTED_RAW_TOOL_MASK_RUNTIME)]

    observation = inspect_claude_agent_runtime_storage_topology(
        _docker_for_inspection(tmp_path, inspection),
        container_id=CONTAINER_ID,
        require_raw_tool_mask=True,
    )

    assert observation == ClaudeAgentRuntimeStorageTopologyObservation(
        agent_rootfs_read_only=True,
        declared_writable_tmpfs_topology_exact=True,
        host_mounts_absent=True,
        raw_tool_mask_mount_exact=True,
    )


@pytest.mark.parametrize(
    ("field", "value"),
    (("Mode", 0), ("SizeBytes", 128 * 1024)),
)
def test_v5_agent_runtime_storage_inspect_rejects_mask_configuration_drift(
    tmp_path: Path,
    field: str,
    value: int,
) -> None:
    inspection = _valid_inspection()
    configuration = deepcopy(EXPECTED_RAW_TOOL_MASK_CONFIGURATION)
    configuration["TmpfsOptions"][field] = value
    inspection[0]["HostConfig"]["Mounts"] = [configuration]
    inspection[0]["Mounts"] = [deepcopy(EXPECTED_RAW_TOOL_MASK_RUNTIME)]

    observation = inspect_claude_agent_runtime_storage_topology(
        _docker_for_inspection(tmp_path, inspection),
        container_id=CONTAINER_ID,
        require_raw_tool_mask=True,
    )

    assert observation.raw_tool_mask_mount_exact is False


@pytest.mark.parametrize(
    ("mutation", "expected"),
    (
        (
            lambda value: value[0]["HostConfig"].update(
                {"Binds": ["/host/credential:/credential-store:rw"]}
            ),
            ClaudeAgentRuntimeStorageTopologyObservation(
                agent_rootfs_read_only=True,
                declared_writable_tmpfs_topology_exact=True,
                host_mounts_absent=False,
            ),
        ),
        (
            lambda value: value[0]["HostConfig"]["Tmpfs"].update(
                {"/unexpected": "rw,nosuid,nodev,noexec,mode=0700"}
            ),
            ClaudeAgentRuntimeStorageTopologyObservation(
                agent_rootfs_read_only=True,
                declared_writable_tmpfs_topology_exact=False,
                host_mounts_absent=True,
            ),
        ),
        (
            lambda value: value[0]["HostConfig"]["Tmpfs"].update(
                {"/workspace": ("rw,nosuid,nodev,uid=10001,gid=10001,mode=0700")}
            ),
            ClaudeAgentRuntimeStorageTopologyObservation(
                agent_rootfs_read_only=True,
                declared_writable_tmpfs_topology_exact=False,
                host_mounts_absent=True,
            ),
        ),
        (
            lambda value: value[0]["HostConfig"].update({"ReadonlyRootfs": False}),
            ClaudeAgentRuntimeStorageTopologyObservation(
                agent_rootfs_read_only=False,
                declared_writable_tmpfs_topology_exact=True,
                host_mounts_absent=True,
            ),
        ),
        (
            lambda value: value[0]["Mounts"].append(
                {
                    "Type": "tmpfs",
                    "Destination": "/unexpected-writable",
                    "RW": True,
                }
            ),
            ClaudeAgentRuntimeStorageTopologyObservation(
                agent_rootfs_read_only=True,
                declared_writable_tmpfs_topology_exact=False,
                host_mounts_absent=True,
            ),
        ),
        (
            lambda value: value[0]["Mounts"].append(
                {
                    "Type": "volume",
                    "Destination": "/workspace",
                    "RW": True,
                }
            ),
            ClaudeAgentRuntimeStorageTopologyObservation(
                agent_rootfs_read_only=True,
                declared_writable_tmpfs_topology_exact=False,
                host_mounts_absent=False,
            ),
        ),
    ),
    ids=(
        "extra-bind",
        "extra-tmpfs",
        "tmpfs-options",
        "read-write-rootfs",
        "extra-runtime-writable",
        "runtime-volume",
    ),
)
def test_agent_runtime_storage_inspect_reports_each_topology_drift(
    tmp_path: Path,
    mutation,
    expected: ClaudeAgentRuntimeStorageTopologyObservation,
) -> None:
    inspection = _valid_inspection()
    mutation(inspection)

    observation = inspect_claude_agent_runtime_storage_topology(
        _docker_for_inspection(tmp_path, inspection),
        container_id=CONTAINER_ID,
    )

    assert observation == expected


@pytest.mark.parametrize(
    "inspection",
    (
        [{"HostConfig": {"ReadonlyRootfs": True}, "Mounts": []}],
        [{"HostConfig": [], "Mounts": []}],
        [{"HostConfig": {"ReadonlyRootfs": True, "Tmpfs": []}, "Mounts": []}],
        [{"HostConfig": {"ReadonlyRootfs": True, "Tmpfs": {}}, "Mounts": {}}],
    ),
)
def test_agent_runtime_storage_inspect_rejects_malformed_shapes(
    tmp_path: Path,
    inspection: object,
) -> None:
    with pytest.raises(RuntimeError, match="storage topology inspection"):
        inspect_claude_agent_runtime_storage_topology(
            _docker_for_inspection(tmp_path, inspection),
            container_id=CONTAINER_ID,
        )


def test_agent_runtime_storage_inspect_rejects_duplicate_json_keys(
    tmp_path: Path,
) -> None:
    duplicate = (
        '[{"HostConfig":{"ReadonlyRootfs":true,"Binds":null,"Mounts":[],'
        '"Tmpfs":{"/workspace":"rw","/workspace":"ro"}},'
        '"Mounts":[]}]\n'
    )

    with pytest.raises(RuntimeError, match="storage topology inspection"):
        inspect_claude_agent_runtime_storage_topology(
            _docker_for_raw_inspection(tmp_path, duplicate),
            container_id=CONTAINER_ID,
        )


def test_agent_runtime_storage_inspect_rejects_duplicate_runtime_destinations(
    tmp_path: Path,
) -> None:
    inspection = _valid_inspection()
    inspection[0]["Mounts"] = [
        {"Type": "tmpfs", "Destination": "/workspace", "RW": True},
        {"Type": "tmpfs", "Destination": "/workspace", "RW": True},
    ]

    with pytest.raises(RuntimeError, match="storage topology inspection"):
        inspect_claude_agent_runtime_storage_topology(
            _docker_for_inspection(tmp_path, inspection),
            container_id=CONTAINER_ID,
        )


def test_agent_runtime_storage_inspect_rejects_non_exact_boolean_fields() -> None:
    with pytest.raises(ValueError, match="exact boolean"):
        ClaudeAgentRuntimeStorageTopologyObservation(
            agent_rootfs_read_only=1,  # type: ignore[arg-type]
            declared_writable_tmpfs_topology_exact=True,
            host_mounts_absent=True,
        )


def test_environment_storage_properties_are_unavailable_before_open(
    tmp_path: Path,
) -> None:
    environment = _environment(IsolatedDockerClient(tmp_path, runner=_unexpected_runner))

    for name in (
        "agent_rootfs_read_only",
        "declared_writable_tmpfs_topology_exact",
        "host_mounts_absent",
    ):
        with pytest.raises(RuntimeError, match="storage topology"):
            getattr(environment, name)


def test_environment_open_inspects_after_agent_start_and_fails_closed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []
    docker = IsolatedDockerClient(tmp_path, runner=_unexpected_runner)
    ids_by_name = {
        "aml-agent": "1" * 64,
        "aml-gateway": "2" * 64,
        "aml-dns": "3" * 64,
    }

    def create_container(*arguments: str) -> str:
        name = arguments[arguments.index("--name") + 1]
        events.append(f"create:{name}")
        return ids_by_name[name]

    def run(*arguments: str, **_kwargs):
        if arguments[0] == "start":
            events.append(f"start:{arguments[1]}")
        return subprocess.CompletedProcess(arguments, 0, "", "")

    network_ids = iter(("4" * 64, "5" * 64))
    monkeypatch.setattr(docker, "create_container", create_container)
    monkeypatch.setattr(docker, "run", run)
    monkeypatch.setattr(
        live_environment,
        "_create_network",
        lambda *_args, **_kwargs: next(network_ids),
    )
    monkeypatch.setattr(
        live_environment,
        "wait_for_controlled_dns_forwarder_ready",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        live_environment,
        "read_controlled_dns_container_internal_ipv4",
        lambda *_args, **_kwargs: "172.28.0.53",
    )

    def inspect(*_args, **_kwargs):
        events.append("inspect-agent-storage")
        return ClaudeAgentRuntimeStorageTopologyObservation(
            agent_rootfs_read_only=True,
            declared_writable_tmpfs_topology_exact=False,
            host_mounts_absent=True,
        )

    cleanup_calls: list[object] = []
    monkeypatch.setattr(
        live_environment,
        "inspect_claude_agent_runtime_storage_topology",
        inspect,
    )
    monkeypatch.setattr(
        live_environment,
        "destroy_claude_cleanup_manifest_resources",
        lambda _docker, manifest: (
            cleanup_calls.append(manifest)
            or {
                "agent": True,
                "gateway": True,
                "dns_forwarder": True,
                "internal": True,
                "egress": True,
            }
        ),
    )
    environment = _environment(docker)

    with pytest.raises(RuntimeError, match="setup failed"):
        environment.open()

    assert events.index(f"start:{ids_by_name['aml-agent']}") < events.index("inspect-agent-storage")
    assert cleanup_calls
    assert environment.opened is False


def _valid_inspection() -> list[dict[str, object]]:
    return [
        {
            "HostConfig": {
                "ReadonlyRootfs": True,
                "Binds": None,
                "Tmpfs": deepcopy(EXPECTED_TMPFS),
            },
            "Mounts": [],
        }
    ]


def _docker_for_inspection(
    tmp_path: Path,
    inspection: object,
    *,
    commands: list[list[str]] | None = None,
) -> IsolatedDockerClient:
    return _docker_for_raw_inspection(
        tmp_path,
        json.dumps(inspection),
        commands=commands,
    )


def _docker_for_raw_inspection(
    tmp_path: Path,
    stdout: str,
    *,
    commands: list[list[str]] | None = None,
) -> IsolatedDockerClient:
    def runner(arguments, **_kwargs):
        if commands is not None:
            commands.append(arguments)
        return subprocess.CompletedProcess(arguments, 0, stdout, "")

    return IsolatedDockerClient(tmp_path, runner=runner)


def _environment(
    docker: IsolatedDockerClient,
) -> ClaudeDeclaredGatewayEnvironment:
    return ClaudeDeclaredGatewayEnvironment(
        docker=docker,
        image_content_id="sha256:" + "f" * 64,
        agent_container_name="aml-agent",
        gateway_container_name="aml-gateway",
        model_gateway_name="aml-model",
        oauth_gateway_name="aml-oauth",
        dns_forwarder_name="aml-dns",
        internal_network_name="aml-internal",
        egress_network_name="aml-egress",
    )


def _unexpected_runner(*_args, **_kwargs):
    raise AssertionError("Docker runner was unexpectedly called")
