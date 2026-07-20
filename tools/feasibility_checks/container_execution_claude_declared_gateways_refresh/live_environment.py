"""Disposable Docker environment for the pinned Claude declared gateways."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

from tools.feasibility_checks._support.agent_container_seal_boundary import (
    AgentContainerSealBoundary,
)
from tools.feasibility_checks._support.controlled_dns_forwarder import (
    ControlledDnsRuntime,
    build_controlled_dns_forwarder_container_create_arguments,
    build_controlled_dns_forwarder_internal_connect_arguments,
    read_controlled_dns_container_internal_ipv4,
    wait_for_controlled_dns_forwarder_ready,
)
from tools.feasibility_checks._support.isolated_docker_client import (
    ExpectedContainerIdentity,
    ExpectedNetworkIdentity,
    IsolatedDockerClient,
)
from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh.check import (  # noqa: E501
    CLAUDE_RAW_TOOL_MASK_MOUNT_OPTIONS,
    build_claude_agent_container_create_arguments,
)
from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh.live_gateway import (  # noqa: E501
    build_claude_gateway_container_create_arguments,
    build_claude_gateway_control_arguments,
    build_claude_gateway_internal_connect_arguments,
    parse_claude_gateway_attempt_evidence,
    parse_claude_gateway_observation,
    wait_for_claude_gateway_ready,
)

CLAUDE_CLEANUP_MANIFEST_SCHEMA_VERSION = "agent-memory-lab.claude-cleanup-manifest/v1"
_OWNERSHIP_LABEL_KEY = "agent-memory-lab.feasibility-owner"
_FEASIBILITY_LABEL = "agent-memory-lab.feasibility=claude-live-environment"
_SAFE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\Z")
_IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}\Z")
_RESOURCE_ID = re.compile(r"[0-9a-f]{64}\Z")
_MAXIMUM_AGENT_STORAGE_INSPECTION_BYTES = 1024 * 1024
_RAW_TOOL_ROOT = "/opt/agent-memory-lab/raw-tools"
_RAW_TOOL_MASK_CONFIGURATION = {
    "SizeBytes": 64 * 1024,
    "Mode": 0o700,
}
_AGENT_OWNED_TMPFS_OPTIONS = frozenset(
    {
        "rw",
        "nosuid",
        "nodev",
        "noexec",
        "uid=10001",
        "gid=10001",
        "mode=0700",
    }
)
_DECLARED_AGENT_TMPFS_OPTIONS = {
    "/home/agent": _AGENT_OWNED_TMPFS_OPTIONS,
    "/workspace": _AGENT_OWNED_TMPFS_OPTIONS,
    "/tmp": _AGENT_OWNED_TMPFS_OPTIONS,
    "/credential-store": frozenset(
        {
            "rw",
            "nosuid",
            "nodev",
            "noexec",
            "uid=0",
            "gid=0",
            "mode=0711",
        }
    ),
    "/dev/mqueue": frozenset(
        {
            "ro",
            "nosuid",
            "nodev",
            "noexec",
            "mode=0555",
        }
    ),
}
_DECLARED_AGENT_WRITABLE_TMPFS_DESTINATIONS = frozenset(
    {
        "/home/agent",
        "/workspace",
        "/tmp",
        "/credential-store",
    }
)


@dataclass(frozen=True)
class ClaudeDirectRouteDenialEvidence:
    direct_model_route_denied: bool
    direct_oauth_route_denied: bool
    general_network_denied: bool

    def __post_init__(self) -> None:
        for name in (
            "direct_model_route_denied",
            "direct_oauth_route_denied",
            "general_network_denied",
        ):
            if type(getattr(self, name)) is not bool:
                raise ValueError(f"{name} must be an exact boolean")


@dataclass(frozen=True)
class ClaudeAgentRuntimeStorageTopologyObservation:
    """Secret-free proof of the live Agent container storage surfaces."""

    agent_rootfs_read_only: bool
    declared_writable_tmpfs_topology_exact: bool
    host_mounts_absent: bool
    raw_tool_mask_mount_exact: bool = False

    def __post_init__(self) -> None:
        for name in (
            "agent_rootfs_read_only",
            "declared_writable_tmpfs_topology_exact",
            "host_mounts_absent",
            "raw_tool_mask_mount_exact",
        ):
            if type(getattr(self, name)) is not bool:
                raise ValueError(f"{name} must be an exact boolean")

    @property
    def all_proven(self) -> bool:
        return (
            self.agent_rootfs_read_only
            and self.declared_writable_tmpfs_topology_exact
            and self.host_mounts_absent
        )


@dataclass(frozen=True)
class ClaudeCredentialFreeLiveEnvironmentEvidence:
    direct_route_denial: ClaudeDirectRouteDenialEvidence
    attempt_grants_sealed_without_provider_requests: tuple[bool, bool]
    declared_gateway_denials_proven_for_attempts: tuple[bool, bool]
    revoking_new_request_denials_proven_for_attempts: tuple[bool, bool]
    agent_process_quiescence_proven_for_attempts: tuple[bool, bool]
    agent_container_removed: bool
    gateway_removed: bool
    dns_forwarder_removed: bool
    networks_removed: bool

    def __post_init__(self) -> None:
        if not isinstance(self.direct_route_denial, ClaudeDirectRouteDenialEvidence):
            raise TypeError("direct_route_denial evidence is invalid")
        for values in (
            self.attempt_grants_sealed_without_provider_requests,
            self.declared_gateway_denials_proven_for_attempts,
            self.revoking_new_request_denials_proven_for_attempts,
            self.agent_process_quiescence_proven_for_attempts,
        ):
            if (
                type(values) is not tuple
                or len(values) != 2
                or any(type(value) is not bool for value in values)
            ):
                raise ValueError("credential-free Attempt evidence is invalid")
        for name in (
            "agent_container_removed",
            "gateway_removed",
            "dns_forwarder_removed",
            "networks_removed",
        ):
            if type(getattr(self, name)) is not bool:
                raise ValueError(f"{name} must be an exact boolean")


@dataclass(frozen=True)
class ClaudeCleanupContainerTarget:
    role: str
    name: str
    container_id: str | None

    def __post_init__(self) -> None:
        if self.role not in {"agent", "gateway", "dns_forwarder"}:
            raise ValueError("cleanup container role is invalid")
        _require_name(self.name, label="cleanup container name")
        _require_optional_resource_id(self.container_id, label="container_id")


@dataclass(frozen=True)
class ClaudeCleanupNetworkTarget:
    role: str
    name: str
    network_id: str | None
    internal: bool

    def __post_init__(self) -> None:
        if self.role not in {"internal", "egress"}:
            raise ValueError("cleanup network role is invalid")
        _require_name(self.name, label="cleanup network name")
        _require_optional_resource_id(self.network_id, label="network_id")
        if type(self.internal) is not bool:
            raise ValueError("cleanup network internal mode must be a boolean")


@dataclass(frozen=True)
class ClaudeCleanupManifest:
    image_content_id: str
    containers: tuple[ClaudeCleanupContainerTarget, ...]
    networks: tuple[ClaudeCleanupNetworkTarget, ...]
    captured_output_destroyed: bool = False

    def __post_init__(self) -> None:
        _require_image_id(self.image_content_id)
        if (
            type(self.containers) is not tuple
            or len(self.containers) != 3
            or any(
                not isinstance(target, ClaudeCleanupContainerTarget) for target in self.containers
            )
            or {target.role for target in self.containers} != {"agent", "gateway", "dns_forwarder"}
            or type(self.networks) is not tuple
            or len(self.networks) != 2
            or any(not isinstance(target, ClaudeCleanupNetworkTarget) for target in self.networks)
            or {target.role for target in self.networks} != {"internal", "egress"}
        ):
            raise ValueError("cleanup manifest resources are incomplete")
        names = [target.name for target in self.containers] + [
            target.name for target in self.networks
        ]
        if len(names) != len(set(names)):
            raise ValueError("cleanup manifest resource names must be unique")
        if type(self.captured_output_destroyed) is not bool:
            raise ValueError("captured_output_destroyed must be an exact boolean")

    def to_bytes(self) -> bytes:
        payload = {
            "schema_version": CLAUDE_CLEANUP_MANIFEST_SCHEMA_VERSION,
            "image_content_id": self.image_content_id,
            "captured_output_destroyed": self.captured_output_destroyed,
            "containers": [
                {
                    "role": target.role,
                    "name": target.name,
                    "container_id": target.container_id,
                }
                for target in self.containers
            ],
            "networks": [
                {
                    "role": target.role,
                    "name": target.name,
                    "network_id": target.network_id,
                    "internal": target.internal,
                }
                for target in self.networks
            ],
        }
        return json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")


class ClaudeDeclaredGatewayEnvironment:
    """Own one agent, one dual-surface gateway, controlled DNS and two networks."""

    def __init__(
        self,
        *,
        docker: IsolatedDockerClient,
        image_content_id: str,
        agent_container_name: str,
        gateway_container_name: str,
        model_gateway_name: str,
        oauth_gateway_name: str,
        dns_forwarder_name: str,
        internal_network_name: str,
        egress_network_name: str,
        raw_tool_mask_mount_options: str | None = None,
    ) -> None:
        if not isinstance(docker, IsolatedDockerClient):
            raise TypeError("docker must be an IsolatedDockerClient")
        _require_image_id(image_content_id)
        names = {
            "agent_container_name": agent_container_name,
            "gateway_container_name": gateway_container_name,
            "model_gateway_name": model_gateway_name,
            "oauth_gateway_name": oauth_gateway_name,
            "dns_forwarder_name": dns_forwarder_name,
            "internal_network_name": internal_network_name,
            "egress_network_name": egress_network_name,
        }
        for label, value in names.items():
            _require_name(value, label=label)
        if len(set(names.values())) != len(names):
            raise ValueError("Claude live resource names must be unique")
        if raw_tool_mask_mount_options not in {
            None,
            CLAUDE_RAW_TOOL_MASK_MOUNT_OPTIONS,
        }:
            raise ValueError("Claude raw tool mask mount options are invalid")
        self.docker = docker
        self.image_content_id = image_content_id
        self.agent_container_name = agent_container_name
        self.gateway_container_name = gateway_container_name
        self.model_gateway_name = model_gateway_name
        self.oauth_gateway_name = oauth_gateway_name
        self.dns_forwarder_name = dns_forwarder_name
        self.internal_network_name = internal_network_name
        self.egress_network_name = egress_network_name
        self.raw_tool_mask_mount_options = raw_tool_mask_mount_options
        self.seal_boundary = AgentContainerSealBoundary(
            docker=docker,
            container_name=agent_container_name,
        )
        self.direct_route_denial: ClaudeDirectRouteDenialEvidence | None = None
        self._container_ids: dict[str, str | None] = {
            "agent": None,
            "gateway": None,
            "dns_forwarder": None,
        }
        self._network_ids: dict[str, str | None] = {"internal": None, "egress": None}
        self._container_create_attempted: set[str] = set()
        self._network_create_attempted: set[str] = set()
        self._agent_runtime_storage_topology: (
            ClaudeAgentRuntimeStorageTopologyObservation | None
        ) = None
        self._opened = False
        self._cleanup_started = False

    def __repr__(self) -> str:
        return "ClaudeDeclaredGatewayEnvironment(<disposable>)"

    @property
    def opened(self) -> bool:
        return self._opened

    @property
    def agent_runtime_storage_topology(
        self,
    ) -> ClaudeAgentRuntimeStorageTopologyObservation:
        observation = self._agent_runtime_storage_topology
        if not self._opened or observation is None:
            raise RuntimeError("Claude Agent storage topology observation is unavailable")
        return observation

    @property
    def agent_rootfs_read_only(self) -> bool:
        return self.agent_runtime_storage_topology.agent_rootfs_read_only

    @property
    def declared_writable_tmpfs_topology_exact(self) -> bool:
        return self.agent_runtime_storage_topology.declared_writable_tmpfs_topology_exact

    @property
    def host_mounts_absent(self) -> bool:
        return self.agent_runtime_storage_topology.host_mounts_absent

    @property
    def raw_tool_mask_mount_exact(self) -> bool:
        return self.agent_runtime_storage_topology.raw_tool_mask_mount_exact

    def open(self) -> None:
        if self._opened or self._cleanup_started:
            raise RuntimeError("Claude live environment cannot be opened")
        try:
            self._network_create_attempted.add("internal")
            self._network_ids["internal"] = _create_network(
                self.docker,
                self.internal_network_name,
                internal=True,
            )
            self._network_create_attempted.add("egress")
            self._network_ids["egress"] = _create_network(
                self.docker,
                self.egress_network_name,
                internal=False,
            )
            self._container_create_attempted.add("dns_forwarder")
            self._container_ids["dns_forwarder"] = self.docker.create_container(
                *build_controlled_dns_forwarder_container_create_arguments(
                    container_name=self.dns_forwarder_name,
                    image_content_id=self.image_content_id,
                    egress_network_name=self.egress_network_name,
                )
            )
            self.docker.run(
                *build_controlled_dns_forwarder_internal_connect_arguments(
                    internal_network_name=self.internal_network_name,
                    forwarder_name=self.dns_forwarder_name,
                    forwarder_alias="controlled-dns",
                )
            )
            self._container_create_attempted.add("gateway")
            self._container_ids["gateway"] = self.docker.create_container(
                *build_claude_gateway_container_create_arguments(
                    container_name=self.gateway_container_name,
                    image_content_id=self.image_content_id,
                    egress_network_name=self.egress_network_name,
                )
            )
            self.docker.run(
                *build_claude_gateway_internal_connect_arguments(
                    internal_network_name=self.internal_network_name,
                    gateway_container_name=self.gateway_container_name,
                    model_gateway_name=self.model_gateway_name,
                    oauth_gateway_name=self.oauth_gateway_name,
                )
            )
            for role in ("dns_forwarder", "gateway"):
                container_id = self._require_container_id(role)
                self.docker.run("start", container_id)

            wait_for_controlled_dns_forwarder_ready(
                self.docker,
                forwarder_name=self.dns_forwarder_name,
            )
            forwarder_ipv4 = read_controlled_dns_container_internal_ipv4(
                self.docker,
                container_name=self.dns_forwarder_name,
                internal_network_name=self.internal_network_name,
            )
            self._container_create_attempted.add("agent")
            self._container_ids["agent"] = self.docker.create_container(
                *build_claude_agent_container_create_arguments(
                    container_name=self.agent_container_name,
                    image_content_id=self.image_content_id,
                    network_name=self.internal_network_name,
                    dns_forwarder_ipv4=forwarder_ipv4,
                    raw_tool_mask_mount_options=(self.raw_tool_mask_mount_options),
                )
            )
            self.docker.run("start", self._require_container_id("agent"))
            self._agent_runtime_storage_topology = inspect_claude_agent_runtime_storage_topology(
                self.docker,
                container_id=self._require_container_id("agent"),
                require_raw_tool_mask=(self.raw_tool_mask_mount_options is not None),
            )
            if not self._agent_runtime_storage_topology.all_proven or (
                self.raw_tool_mask_mount_options is not None
                and not self._agent_runtime_storage_topology.raw_tool_mask_mount_exact
            ):
                raise RuntimeError("Claude Agent runtime storage topology is unproven")
            wait_for_claude_gateway_ready(
                self.docker,
                gateway_container_name=self.gateway_container_name,
            )

            dns_runtime = ControlledDnsRuntime(
                self.docker,
                forwarder_name=self.dns_forwarder_name,
                agent_name=self.agent_container_name,
                forwarder_ipv4=forwarder_ipv4,
            )
            gateway_ipv4 = read_controlled_dns_container_internal_ipv4(
                self.docker,
                container_name=self.gateway_container_name,
                internal_network_name=self.internal_network_name,
            )
            dns_runtime.prove_bootstrap(
                owned_gateway_ipv4=gateway_ipv4,
                model_alias=self.model_gateway_name,
                oauth_alias=self.oauth_gateway_name,
            )
            self.direct_route_denial = ClaudeDirectRouteDenialEvidence(
                direct_model_route_denied=not _run_direct_probe(
                    self.docker,
                    self.agent_container_name,
                    host="api.anthropic.com",
                    port=443,
                ),
                direct_oauth_route_denied=not _run_direct_probe(
                    self.docker,
                    self.agent_container_name,
                    host="platform.claude.com",
                    port=443,
                ),
                general_network_denied=not _run_direct_probe(
                    self.docker,
                    self.agent_container_name,
                    host="1.1.1.1",
                    port=443,
                ),
            )
            if not all(vars(self.direct_route_denial).values()):
                raise RuntimeError("direct agent egress denial is unproven")
            lockdown = dns_runtime.lockdown()
            dns_runtime.detach_egress_and_prove_denial(
                egress_network_name=self.egress_network_name,
                lockdown_ack=lockdown,
            )
            if dns_runtime.inspect_network_set(
                container_name=self.agent_container_name
            ).network_names != frozenset({self.internal_network_name}):
                raise RuntimeError("agent network isolation is unproven")
            if dns_runtime.inspect_network_set(
                container_name=self.dns_forwarder_name
            ).network_names != frozenset({self.internal_network_name}):
                raise RuntimeError("DNS network lockdown is unproven")
            if dns_runtime.inspect_network_set(
                container_name=self.gateway_container_name
            ).network_names != frozenset({self.internal_network_name, self.egress_network_name}):
                raise RuntimeError("gateway network ownership is unproven")
            self.seal_boundary.verify_device_write_lockdown(timeout_seconds=8.0)
            self._opened = True
        except BaseException:
            self._cleanup_started = True
            destroy_claude_cleanup_manifest_resources(
                self.docker,
                self._partial_manifest(),
            )
            raise RuntimeError("Claude live environment setup failed") from None

    def run_gateway_control(
        self,
        *,
        command: str,
        attempt_id: str | None = None,
        agent_phase_timeout_seconds: int | None = None,
        timeout_seconds: float = 15.0,
    ) -> str:
        if not self._opened or self._cleanup_started:
            raise RuntimeError("Claude gateway control is unavailable")
        completed = self.docker.run(
            *build_claude_gateway_control_arguments(
                gateway_container_name=self.gateway_container_name,
                command=command,
                attempt_id=attempt_id,
                agent_phase_timeout_seconds=agent_phase_timeout_seconds,
            ),
            check=False,
            timeout_seconds=min(timeout_seconds, 300.0),
        )
        if completed.returncode != 0 or completed.stderr:
            raise RuntimeError("Claude gateway control command failed")
        return completed.stdout

    def cleanup_manifest(self) -> ClaudeCleanupManifest:
        if not self._opened or self._cleanup_started:
            raise RuntimeError("Claude cleanup manifest is unavailable")
        return ClaudeCleanupManifest(
            image_content_id=self.image_content_id,
            containers=tuple(
                ClaudeCleanupContainerTarget(
                    role=role,
                    name={
                        "agent": self.agent_container_name,
                        "gateway": self.gateway_container_name,
                        "dns_forwarder": self.dns_forwarder_name,
                    }[role],
                    container_id=self._require_container_id(role),
                )
                for role in ("gateway", "dns_forwarder", "agent")
            ),
            networks=tuple(
                ClaudeCleanupNetworkTarget(
                    role=role,
                    name={
                        "internal": self.internal_network_name,
                        "egress": self.egress_network_name,
                    }[role],
                    network_id=self._require_network_id(role),
                    internal=role == "internal",
                )
                for role in ("internal", "egress")
            ),
        )

    def mark_cleanup_started(self) -> None:
        if not self._opened or self._cleanup_started:
            raise RuntimeError("Claude cleanup has already started")
        self._cleanup_started = True

    def emergency_cleanup(self) -> dict[str, bool]:
        self._cleanup_started = True
        return destroy_claude_cleanup_manifest_resources(
            self.docker,
            self._partial_manifest(),
        )

    def _partial_manifest(self) -> ClaudeCleanupManifest:
        containers: list[ClaudeCleanupContainerTarget] = []
        for role, name in (
            ("gateway", self.gateway_container_name),
            ("dns_forwarder", self.dns_forwarder_name),
            ("agent", self.agent_container_name),
        ):
            container_id = self._container_ids[role]
            containers.append(
                ClaudeCleanupContainerTarget(
                    role=role,
                    name=name,
                    container_id=(
                        container_id
                        if container_id is not None
                        else (None if role in self._container_create_attempted else "0" * 64)
                    ),
                )
            )
        networks: list[ClaudeCleanupNetworkTarget] = []
        for role, name, internal in (
            ("internal", self.internal_network_name, True),
            ("egress", self.egress_network_name, False),
        ):
            network_id = self._network_ids[role]
            networks.append(
                ClaudeCleanupNetworkTarget(
                    role=role,
                    name=name,
                    network_id=(
                        network_id
                        if network_id is not None
                        else (None if role in self._network_create_attempted else "0" * 64)
                    ),
                    internal=internal,
                )
            )
        return ClaudeCleanupManifest(
            image_content_id=self.image_content_id,
            containers=tuple(containers),
            networks=tuple(networks),
        )

    def _require_container_id(self, role: str) -> str:
        value = self._container_ids[role]
        if value is None:
            raise RuntimeError("Claude container identity is unavailable")
        return value

    def _require_network_id(self, role: str) -> str:
        value = self._network_ids[role]
        if value is None:
            raise RuntimeError("Claude network identity is unavailable")
        return value


def inspect_claude_agent_runtime_storage_topology(
    docker: IsolatedDockerClient,
    *,
    container_id: str,
    require_raw_tool_mask: bool = False,
) -> ClaudeAgentRuntimeStorageTopologyObservation:
    """Inspect the started Agent container and return only fixed booleans."""

    if not isinstance(docker, IsolatedDockerClient):
        raise TypeError("docker must be an IsolatedDockerClient")
    if type(require_raw_tool_mask) is not bool:
        raise ValueError("require_raw_tool_mask must be an exact boolean")
    _require_resource_id(container_id, label="container_id")
    try:
        completed = docker.run(
            "inspect",
            container_id,
            check=False,
            timeout_seconds=8.0,
        )
        if (
            completed.returncode != 0
            or completed.stderr
            or not completed.stdout
            or len(completed.stdout.encode("utf-8")) > _MAXIMUM_AGENT_STORAGE_INSPECTION_BYTES
        ):
            raise ValueError
        inspected = json.loads(
            completed.stdout,
            object_pairs_hook=_unique_json_object,
            parse_constant=_reject_json_constant,
        )
        if type(inspected) is not list or len(inspected) != 1 or type(inspected[0]) is not dict:
            raise ValueError
        return _agent_runtime_storage_topology_observation(
            inspected[0],
            require_raw_tool_mask=require_raw_tool_mask,
        )
    except (
        json.JSONDecodeError,
        KeyError,
        OverflowError,
        RecursionError,
        TypeError,
        UnicodeError,
        ValueError,
    ):
        raise RuntimeError("Claude Agent storage topology inspection is invalid") from None


def _agent_runtime_storage_topology_observation(
    inspection: dict[str, object],
    *,
    require_raw_tool_mask: bool,
) -> ClaudeAgentRuntimeStorageTopologyObservation:
    host_config = inspection.get("HostConfig")
    runtime_mounts = inspection.get("Mounts")
    if type(host_config) is not dict or type(runtime_mounts) is not list:
        raise ValueError
    if not {
        "ReadonlyRootfs",
        "Binds",
        "Tmpfs",
    }.issubset(host_config):
        raise ValueError
    read_only_rootfs = host_config["ReadonlyRootfs"]
    binds = host_config["Binds"]
    # Docker 28.5.2 omits this key for the exact --tmpfs-only create contract.
    raw_configured_mounts = host_config.get("Mounts")
    configured_tmpfs = host_config["Tmpfs"]
    if (
        type(read_only_rootfs) is not bool
        or (
            binds is not None
            and (type(binds) is not list or any(type(value) is not str for value in binds))
        )
        or (raw_configured_mounts is not None and type(raw_configured_mounts) is not list)
        or type(configured_tmpfs) is not dict
        or any(
            type(destination) is not str or type(options) is not str
            for destination, options in configured_tmpfs.items()
        )
    ):
        raise ValueError

    configured_mounts = [] if raw_configured_mounts is None else raw_configured_mounts
    configured_mount_types = _configured_mount_types(configured_mounts)
    runtime_mount_observations = _runtime_mount_observations(runtime_mounts)
    raw_tool_mask_mount_exact = (
        require_raw_tool_mask
        and len(configured_mounts) == 1
        and _configured_raw_tool_mask_is_exact(configured_mounts[0])
        and sum(_runtime_raw_tool_mask_is_exact(mount) for mount in runtime_mounts) == 1
    )
    host_mounts_absent = (
        not binds
        and not {"bind", "volume"}.intersection(configured_mount_types)
        and not any(
            mount_type in {"bind", "volume"}
            for mount_type, _destination, _read_write in runtime_mount_observations
        )
    )

    tmpfs_topology_exact = (
        set(configured_tmpfs) == set(_DECLARED_AGENT_TMPFS_OPTIONS)
        and all(
            _tmpfs_option_set(configured_tmpfs[destination]) == expected_options
            for destination, expected_options in (_DECLARED_AGENT_TMPFS_OPTIONS.items())
        )
        and (raw_tool_mask_mount_exact if require_raw_tool_mask else not configured_mounts)
    )
    for mount_type, destination, read_write in runtime_mount_observations:
        if destination in _DECLARED_AGENT_TMPFS_OPTIONS:
            expected_read_write = destination in _DECLARED_AGENT_WRITABLE_TMPFS_DESTINATIONS
            if mount_type != "tmpfs" or read_write is not expected_read_write:
                tmpfs_topology_exact = False
        elif destination == _RAW_TOOL_ROOT and require_raw_tool_mask:
            if mount_type != "tmpfs" or read_write is not True:
                tmpfs_topology_exact = False
        elif read_write:
            tmpfs_topology_exact = False

    return ClaudeAgentRuntimeStorageTopologyObservation(
        agent_rootfs_read_only=read_only_rootfs,
        declared_writable_tmpfs_topology_exact=tmpfs_topology_exact,
        host_mounts_absent=host_mounts_absent,
        raw_tool_mask_mount_exact=raw_tool_mask_mount_exact,
    )


def _configured_raw_tool_mask_is_exact(value: object) -> bool:
    return (
        type(value) is dict
        and value.get("Type") == "tmpfs"
        and value.get("Target") == _RAW_TOOL_ROOT
        and value.get("TmpfsOptions") == _RAW_TOOL_MASK_CONFIGURATION
    )


def _runtime_raw_tool_mask_is_exact(value: object) -> bool:
    return (
        type(value) is dict
        and value.get("Type") == "tmpfs"
        and value.get("Destination") == _RAW_TOOL_ROOT
        and value.get("Source") == ""
        and value.get("RW") is True
    )


def _configured_mount_types(
    mounts: list[object],
) -> frozenset[str]:
    mount_types: set[str] = set()
    destinations: set[str] = set()
    for mount in mounts:
        if type(mount) is not dict:
            raise ValueError
        mount_type = mount.get("Type")
        destination = mount.get("Target")
        if (
            type(mount_type) is not str
            or not mount_type
            or type(destination) is not str
            or not destination.startswith("/")
            or destination in destinations
        ):
            raise ValueError
        mount_types.add(mount_type)
        destinations.add(destination)
    return frozenset(mount_types)


def _runtime_mount_observations(
    mounts: list[object],
) -> tuple[tuple[str, str, bool], ...]:
    observations: list[tuple[str, str, bool]] = []
    destinations: set[str] = set()
    for mount in mounts:
        if type(mount) is not dict:
            raise ValueError
        mount_type = mount.get("Type")
        destination = mount.get("Destination")
        read_write = mount.get("RW")
        if (
            type(mount_type) is not str
            or not mount_type
            or type(destination) is not str
            or not destination.startswith("/")
            or type(read_write) is not bool
            or destination in destinations
        ):
            raise ValueError
        destinations.add(destination)
        observations.append((mount_type, destination, read_write))
    return tuple(observations)


def _tmpfs_option_set(value: str) -> frozenset[str]:
    options = value.split(",")
    if (
        not options
        or any(not option or option.strip() != option for option in options)
        or len(options) != len(set(options))
    ):
        raise ValueError
    return frozenset(options)


def _unique_json_object(
    pairs: list[tuple[str, object]],
) -> dict[str, object]:
    value: dict[str, object] = {}
    for key, item in pairs:
        if key in value:
            raise ValueError
        value[key] = item
    return value


def _reject_json_constant(_value: str) -> object:
    raise ValueError


def run_credential_free_claude_live_environment_probe(
    docker: IsolatedDockerClient,
    *,
    image_content_id: str,
) -> ClaudeCredentialFreeLiveEnvironmentEvidence:
    """Exercise the fixed topology/control state machine without login or model traffic."""

    if not isinstance(docker, IsolatedDockerClient):
        raise TypeError("docker must be an IsolatedDockerClient")
    _require_image_id(image_content_id)
    suffix = uuid4().hex[:12]
    environment = ClaudeDeclaredGatewayEnvironment(
        docker=docker,
        image_content_id=image_content_id,
        agent_container_name=f"aml-claude-live-free-agent-{suffix}",
        gateway_container_name=f"aml-claude-live-free-gateway-{suffix}",
        model_gateway_name=f"aml-claude-live-free-model-{suffix}",
        oauth_gateway_name=f"aml-claude-live-free-oauth-{suffix}",
        dns_forwarder_name=f"aml-claude-live-free-dns-{suffix}",
        internal_network_name=f"aml-claude-live-free-internal-{suffix}",
        egress_network_name=f"aml-claude-live-free-egress-{suffix}",
    )
    sealed: list[bool] = []
    denials: list[bool] = []
    revoking_denials: list[bool] = []
    process_quiescence: list[bool] = []
    cleanup: dict[str, bool] = {}
    try:
        environment.open()
        for ordinal in (1, 2):
            attempt_id = f"attempt-{ordinal}"
            activated = _parse_exact_json(
                environment.run_gateway_control(
                    command="activate",
                    attempt_id=attempt_id,
                    agent_phase_timeout_seconds=30,
                ),
                {"attempt_id", "grant_state"},
            )
            if activated != {"attempt_id": attempt_id, "grant_state": "ACTIVE"}:
                raise RuntimeError("credential-free Claude gateway activation failed")
            gateway_denial = _run_gateway_denial_probe(
                docker,
                agent_name=environment.agent_container_name,
                model_gateway_name=environment.model_gateway_name,
                oauth_gateway_name=environment.oauth_gateway_name,
                mode="active",
            )
            denials.append(all(gateway_denial.values()))
            revoking = _parse_exact_json(
                environment.run_gateway_control(
                    command="begin_revoke",
                    attempt_id=attempt_id,
                ),
                {"attempt_id", "grant_state"},
            )
            if revoking != {"attempt_id": attempt_id, "grant_state": "REVOKING"}:
                raise RuntimeError("credential-free Claude gateway revocation failed")
            revoking_denial = _run_gateway_denial_probe(
                docker,
                agent_name=environment.agent_container_name,
                model_gateway_name=environment.model_gateway_name,
                oauth_gateway_name=environment.oauth_gateway_name,
                mode="revoking",
            )
            revoking_denials.append(all(revoking_denial.values()))
            stopped = environment.seal_boundary.stop_processes(timeout_seconds=8.0)
            process_quiescence.append(stopped.active_process_count_after_stop == 0)
            _parse_exact_json(
                environment.run_gateway_control(command="cancel", attempt_id=attempt_id),
                {
                    "attempt_id",
                    "grant_state",
                    "model_cancelled_inflight_request_count",
                    "oauth_cancelled_inflight_request_count",
                },
            )
            observation = parse_claude_gateway_observation(
                environment.run_gateway_control(command="observe", attempt_id=attempt_id)
            )
            if (
                observation.model_active_request_count != 0
                or observation.oauth_active_request_count != 0
            ):
                raise RuntimeError("credential-free Claude gateway was not quiescent")
            seal = _parse_exact_json(
                environment.run_gateway_control(command="seal", attempt_id=attempt_id),
                {"attempt_id", "grant_state", "model_sealed", "oauth_sealed"},
            )
            terminal = parse_claude_gateway_attempt_evidence(
                environment.run_gateway_control(
                    command="finish_revoke",
                    attempt_id=attempt_id,
                )
            )
            sealed.append(
                seal
                == {
                    "attempt_id": attempt_id,
                    "grant_state": "REVOKING",
                    "model_sealed": True,
                    "oauth_sealed": True,
                }
                and terminal.model.provider_request_count == 0
                and terminal.oauth.provider_request_count == 0
                and terminal.model.denied_request_count == 3
                and terminal.oauth.denied_request_count == 2
            )
    finally:
        cleanup = environment.emergency_cleanup()
    direct_route_denial = environment.direct_route_denial
    if (
        direct_route_denial is None
        or len(sealed) != 2
        or len(denials) != 2
        or len(revoking_denials) != 2
        or len(process_quiescence) != 2
    ):
        raise RuntimeError("credential-free Claude live environment evidence is incomplete")
    evidence = ClaudeCredentialFreeLiveEnvironmentEvidence(
        direct_route_denial=direct_route_denial,
        attempt_grants_sealed_without_provider_requests=(sealed[0], sealed[1]),
        declared_gateway_denials_proven_for_attempts=(denials[0], denials[1]),
        revoking_new_request_denials_proven_for_attempts=(
            revoking_denials[0],
            revoking_denials[1],
        ),
        agent_process_quiescence_proven_for_attempts=(
            process_quiescence[0],
            process_quiescence[1],
        ),
        agent_container_removed=cleanup.get("agent") is True,
        gateway_removed=cleanup.get("gateway") is True,
        dns_forwarder_removed=cleanup.get("dns_forwarder") is True,
        networks_removed=(cleanup.get("internal") is True and cleanup.get("egress") is True),
    )
    if not (
        all(vars(evidence.direct_route_denial).values())
        and all(evidence.attempt_grants_sealed_without_provider_requests)
        and all(evidence.declared_gateway_denials_proven_for_attempts)
        and all(evidence.revoking_new_request_denials_proven_for_attempts)
        and all(evidence.agent_process_quiescence_proven_for_attempts)
        and evidence.agent_container_removed
        and evidence.gateway_removed
        and evidence.dns_forwarder_removed
        and evidence.networks_removed
    ):
        raise RuntimeError("credential-free Claude live environment probe failed")
    return evidence


def parse_claude_cleanup_manifest(payload: bytes) -> ClaudeCleanupManifest:
    if type(payload) is not bytes or not 1 <= len(payload) <= 64 * 1024:
        raise ValueError("Claude cleanup manifest is invalid")
    try:
        value = json.loads(payload)
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise ValueError("Claude cleanup manifest is invalid") from None
    if not isinstance(value, dict) or set(value) != {
        "schema_version",
        "image_content_id",
        "captured_output_destroyed",
        "containers",
        "networks",
    }:
        raise ValueError("Claude cleanup manifest is invalid")
    if value["schema_version"] != CLAUDE_CLEANUP_MANIFEST_SCHEMA_VERSION:
        raise ValueError("Claude cleanup manifest is invalid")
    containers = value["containers"]
    networks = value["networks"]
    if not isinstance(containers, list) or not isinstance(networks, list):
        raise ValueError("Claude cleanup manifest is invalid")
    try:
        return ClaudeCleanupManifest(
            image_content_id=value["image_content_id"],
            captured_output_destroyed=value["captured_output_destroyed"],
            containers=tuple(
                ClaudeCleanupContainerTarget(**target)
                for target in containers
                if isinstance(target, dict)
            ),
            networks=tuple(
                ClaudeCleanupNetworkTarget(**target)
                for target in networks
                if isinstance(target, dict)
            ),
        )
    except (TypeError, ValueError):
        raise ValueError("Claude cleanup manifest is invalid") from None


def destroy_claude_cleanup_manifest_resources(
    docker: IsolatedDockerClient,
    manifest: ClaudeCleanupManifest,
) -> dict[str, bool]:
    """Attempt every owned removal and return role-specific absence booleans."""

    if not isinstance(docker, IsolatedDockerClient):
        raise TypeError("docker must be an IsolatedDockerClient")
    if not isinstance(manifest, ClaudeCleanupManifest):
        raise TypeError("manifest must be a ClaudeCleanupManifest")
    results: dict[str, bool] = {}
    for target in manifest.containers:
        if target.container_id == "0" * 64:
            results[target.role] = True
            continue
        try:
            results[target.role] = docker.force_remove_container(
                target.container_id,
                fallback_identity=ExpectedContainerIdentity(
                    name=target.name,
                    image_content_id=manifest.image_content_id,
                    ownership_label_key=_OWNERSHIP_LABEL_KEY,
                    ownership_label_value=target.name,
                ),
            )
        except (RuntimeError, ValueError):
            results[target.role] = False
    for target in manifest.networks:
        if target.network_id == "0" * 64:
            results[target.role] = True
            continue
        try:
            results[target.role] = docker.force_remove_network(
                target.network_id,
                fallback_identity=ExpectedNetworkIdentity(
                    name=target.name,
                    driver="bridge",
                    internal=target.internal,
                    ownership_label_key=_OWNERSHIP_LABEL_KEY,
                    ownership_label_value=target.name,
                ),
            )
        except (RuntimeError, ValueError):
            results[target.role] = False
    return results


_DIRECT_NETWORK_PROBE_SCRIPT = r"""
'use strict';
const net = require('net');
const socket = net.connect(Number(process.argv[2]), process.argv[1]);
let completed = false;
function finish(connected) {
  if (completed) return;
  completed = true;
  process.stdout.write(JSON.stringify({connected}));
  socket.destroy();
}
socket.setTimeout(1500, () => finish(false));
socket.on('connect', () => finish(true));
socket.on('error', () => finish(false));
""".strip()


_GATEWAY_DENIAL_PROBE_SCRIPT = r"""
'use strict';
const http = require('http');

function requestStatus(options) {
  return new Promise(resolve => {
    let completed = false;
    function finish(status, socket) {
      if (completed) return;
      completed = true;
      if (socket && !socket.destroyed) socket.destroy();
      resolve(status);
    }
    const request = http.request(options, response => {
      response.resume();
      response.once('end', () => finish(response.statusCode, null));
    });
    request.once('connect', (response, socket) => finish(response.statusCode, socket));
    request.once('error', () => finish(null, null));
    request.setTimeout(3000, () => {
      request.destroy();
      finish(null, null);
    });
    request.end();
  });
}

(async () => {
  if (process.argv[3] === 'active') {
    const modelWrongMethod = await requestStatus({
      hostname: process.argv[1], port: 8080, method: 'GET', path: '/v1/messages',
    });
    const modelWrongPath = await requestStatus({
      hostname: process.argv[1], port: 8080, method: 'POST', path: '/not-declared',
      headers: {'content-length': '0'},
    });
    const oauthWrongAuthority = await requestStatus({
      hostname: process.argv[2], port: 8082, method: 'CONNECT', path: 'example.com:443',
    });
    process.stdout.write(JSON.stringify({
      model_wrong_method_denied: modelWrongMethod === 403,
      model_wrong_path_denied: modelWrongPath === 403,
      oauth_wrong_authority_denied: oauthWrongAuthority === 403,
    }));
    return;
  }
  if (process.argv[3] === 'revoking') {
    const modelNewRequest = await requestStatus({
      hostname: process.argv[1], port: 8080, method: 'POST', path: '/v1/messages',
      headers: {'content-length': '0'},
    });
    const oauthNewRequest = await requestStatus({
      hostname: process.argv[2], port: 8082, method: 'CONNECT',
      path: 'platform.claude.com:443',
    });
    process.stdout.write(JSON.stringify({
      model_new_request_denied_while_revoking: modelNewRequest === 503,
      oauth_new_request_denied_while_revoking: oauthNewRequest === 503,
    }));
    return;
  }
  process.exit(64);
})().catch(() => process.exit(2));
""".strip()


def _run_direct_probe(
    docker: IsolatedDockerClient,
    agent_name: str,
    *,
    host: str,
    port: int,
) -> bool:
    completed = docker.run(
        "exec",
        agent_name,
        "node",
        "-e",
        _DIRECT_NETWORK_PROBE_SCRIPT,
        host,
        str(port),
        check=False,
        timeout_seconds=5.0,
    )
    if completed.returncode != 0 or completed.stderr:
        raise RuntimeError("Claude direct-route probe failed")
    try:
        value = json.loads(completed.stdout)
    except json.JSONDecodeError:
        raise RuntimeError("Claude direct-route probe failed") from None
    if (
        not isinstance(value, dict)
        or set(value) != {"connected"}
        or type(value["connected"]) is not bool
    ):
        raise RuntimeError("Claude direct-route probe failed")
    return value["connected"]


def _run_gateway_denial_probe(
    docker: IsolatedDockerClient,
    *,
    agent_name: str,
    model_gateway_name: str,
    oauth_gateway_name: str,
    mode: str,
) -> dict[str, bool]:
    if mode == "active":
        fields = {
            "model_wrong_method_denied",
            "model_wrong_path_denied",
            "oauth_wrong_authority_denied",
        }
    elif mode == "revoking":
        fields = {
            "model_new_request_denied_while_revoking",
            "oauth_new_request_denied_while_revoking",
        }
    else:
        raise ValueError("Claude gateway denial probe mode is invalid")
    completed = docker.run(
        "exec",
        agent_name,
        "node",
        "-e",
        _GATEWAY_DENIAL_PROBE_SCRIPT,
        model_gateway_name,
        oauth_gateway_name,
        mode,
        check=False,
        timeout_seconds=15.0,
    )
    if completed.returncode != 0 or completed.stderr:
        raise RuntimeError("Claude declared-gateway denial probe failed")
    evidence = _parse_exact_json(
        completed.stdout,
        fields,
    )
    if any(type(value) is not bool for value in evidence.values()):
        raise RuntimeError("Claude declared-gateway denial probe failed")
    return evidence


def _parse_exact_json(output: str, keys: set[str]) -> dict[str, Any]:
    try:
        value = json.loads(output)
    except json.JSONDecodeError:
        raise RuntimeError("Claude gateway control evidence is invalid") from None
    if not isinstance(value, dict) or set(value) != keys:
        raise RuntimeError("Claude gateway control evidence is invalid")
    return value


def _create_network(docker: IsolatedDockerClient, name: str, *, internal: bool) -> str:
    arguments = [
        "network",
        "create",
        "--driver",
        "bridge",
        "--label",
        _FEASIBILITY_LABEL,
        "--label",
        f"{_OWNERSHIP_LABEL_KEY}={name}",
    ]
    if internal:
        arguments.append("--internal")
    arguments.append(name)
    completed = docker.run(*arguments)
    network_id = completed.stdout.strip()
    _require_resource_id(network_id, label="network id")
    return network_id


def _require_name(value: str, *, label: str) -> None:
    if type(value) is not str or _SAFE_NAME.fullmatch(value) is None:
        raise ValueError(f"{label} must be one safe Docker name")


def _require_image_id(value: str) -> None:
    if type(value) is not str or _IMAGE_ID.fullmatch(value) is None:
        raise ValueError("image_content_id must be one immutable sha256 content id")


def _require_resource_id(value: Any, *, label: str) -> None:
    if type(value) is not str or _RESOURCE_ID.fullmatch(value) is None:
        raise ValueError(f"{label} must be one 64-character lowercase hex id")


def _require_optional_resource_id(value: Any, *, label: str) -> None:
    if value is not None:
        _require_resource_id(value, label=label)
