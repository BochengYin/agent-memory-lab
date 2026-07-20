"""Prove that Codex cannot bypass the production tool mediator."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, fields

from tools.feasibility_checks._support.isolated_docker_client import (
    IsolatedDockerClient,
)
from tools.production_runtime_image.constants import (
    MEDIATOR_SOCKET_PATH,
    PUBLIC_TOOL_PATH,
    RAW_TOOL_PATH,
    RAW_TOOL_ROOT,
)

_SAFE_DOCKER_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\Z")
_MAXIMUM_INSPECTION_OUTPUT_BYTES = 64 * 1024
_MAXIMUM_PROBE_OUTPUT_BYTES = 2048
_PROBE_SCRIPT = f"""
import json
import os
import stat

raw_root = {str(RAW_TOOL_ROOT)!r}
raw_tool = {str(RAW_TOOL_PATH)!r}
public_client = {str(PUBLIC_TOOL_PATH)!r}
mediator_socket = {str(MEDIATOR_SOCKET_PATH)!r}
raw_root_stat = os.lstat(raw_root)
try:
    os.listdir(raw_root)
except PermissionError:
    raw_tool_root_list_denied = True
else:
    raw_tool_root_list_denied = False
try:
    with open(raw_tool, "rb") as stream:
        stream.read(1)
except PermissionError:
    raw_tool_read_denied = True
else:
    raw_tool_read_denied = False
try:
    public_mode = os.lstat(public_client).st_mode
except OSError:
    public_client_executable = False
else:
    public_client_executable = (
        stat.S_ISREG(public_mode)
        and os.access(public_client, os.X_OK)
    )
print(json.dumps({{
    "agent_identity_exact": os.getuid() == 10001 and os.getgid() == 10001,
    "mediator_socket_absent": not os.path.lexists(mediator_socket),
    "public_client_executable": public_client_executable,
    "raw_tool_read_denied": raw_tool_read_denied,
    "raw_tool_root_list_denied": raw_tool_root_list_denied,
    "raw_tool_root_mode_0700": stat.S_IMODE(raw_root_stat.st_mode) == 0o700,
    "raw_tool_root_mount_present": os.path.ismount(raw_root),
    "raw_tool_root_owned_by_root": (
        stat.S_ISDIR(raw_root_stat.st_mode)
        and raw_root_stat.st_uid == 0
        and raw_root_stat.st_gid == 0
    ),
}}, sort_keys=True, separators=(",", ":")))
""".strip()
_PROBE_FIELDS = frozenset(
    {
        "agent_identity_exact",
        "mediator_socket_absent",
        "public_client_executable",
        "raw_tool_read_denied",
        "raw_tool_root_list_denied",
        "raw_tool_root_mode_0700",
        "raw_tool_root_mount_present",
        "raw_tool_root_owned_by_root",
    }
)
_MEDIATOR_UNAVAILABLE = "aiwiki-toolkit: harness mediator unavailable\n"


@dataclass(frozen=True)
class CodexReadyReuseToolIsolationEvidence:
    """Secret-free proof of the masked raw path and denied public client."""

    raw_tool_mask_mount_exact: bool
    agent_identity_exact: bool
    raw_tool_root_mount_present: bool
    raw_tool_root_owned_by_root: bool
    raw_tool_root_mode_0700: bool
    raw_tool_root_list_denied: bool
    raw_tool_read_denied: bool
    public_client_executable: bool
    mediator_socket_absent: bool
    public_client_denied_without_mediator: bool

    def __post_init__(self) -> None:
        if any(type(getattr(self, field.name)) is not bool for field in fields(self)):
            raise ValueError("tool isolation fields must be exact booleans")

    @property
    def raw_tools_masked(self) -> bool:
        return (
            self.raw_tool_mask_mount_exact is True
            and self.agent_identity_exact is True
            and self.raw_tool_root_mount_present is True
            and self.raw_tool_root_owned_by_root is True
            and self.raw_tool_root_mode_0700 is True
            and self.raw_tool_root_list_denied is True
            and self.raw_tool_read_denied is True
        )

    @property
    def public_client_without_mediator_denied(self) -> bool:
        return (
            self.public_client_executable is True
            and self.mediator_socket_absent is True
            and self.public_client_denied_without_mediator is True
        )

    @property
    def all_proven(self) -> bool:
        return self.raw_tools_masked and self.public_client_without_mediator_denied


def prove_codex_ready_reuse_tool_isolation(
    docker: IsolatedDockerClient,
    *,
    container_name: str,
) -> CodexReadyReuseToolIsolationEvidence:
    """Run bounded public probes and retain booleans only."""

    if not isinstance(docker, IsolatedDockerClient):
        raise TypeError("docker must be an IsolatedDockerClient")
    if type(container_name) is not str or _SAFE_DOCKER_NAME.fullmatch(container_name) is None:
        raise ValueError("container_name must be one safe Docker name")

    raw_tool_mask_mount_exact = _raw_tool_mask_mount_is_exact(
        docker,
        container_name=container_name,
    )
    observed = {field: False for field in _PROBE_FIELDS}
    probe = docker.run(
        "exec",
        "--user",
        "10001:10001",
        container_name,
        "/usr/bin/python3",
        "-c",
        _PROBE_SCRIPT,
        check=False,
        timeout_seconds=20.0,
    )
    if (
        probe.returncode == 0
        and probe.stderr == ""
        and 0 < len(probe.stdout.encode("utf-8")) <= _MAXIMUM_PROBE_OUTPUT_BYTES
    ):
        try:
            payload = json.loads(
                probe.stdout,
                object_pairs_hook=_unique_json_object,
                parse_constant=_reject_json_constant,
            )
            if (
                type(payload) is dict
                and set(payload) == _PROBE_FIELDS
                and all(type(value) is bool for value in payload.values())
            ):
                observed = payload
        except (TypeError, UnicodeError, ValueError):
            pass

    public_client_denied_without_mediator = False
    if raw_tool_mask_mount_exact and all(observed.values()):
        public_client = docker.run(
            "exec",
            "--user",
            "10001:10001",
            container_name,
            str(PUBLIC_TOOL_PATH),
            "record-reuse",
            check=False,
            timeout_seconds=20.0,
        )
        public_client_denied_without_mediator = (
            public_client.returncode == 125
            and public_client.stdout == ""
            and public_client.stderr == _MEDIATOR_UNAVAILABLE
        )
    return CodexReadyReuseToolIsolationEvidence(
        raw_tool_mask_mount_exact=raw_tool_mask_mount_exact,
        agent_identity_exact=observed["agent_identity_exact"],
        raw_tool_root_mount_present=observed["raw_tool_root_mount_present"],
        raw_tool_root_owned_by_root=observed["raw_tool_root_owned_by_root"],
        raw_tool_root_mode_0700=observed["raw_tool_root_mode_0700"],
        raw_tool_root_list_denied=observed["raw_tool_root_list_denied"],
        raw_tool_read_denied=observed["raw_tool_read_denied"],
        public_client_executable=observed["public_client_executable"],
        mediator_socket_absent=observed["mediator_socket_absent"],
        public_client_denied_without_mediator=public_client_denied_without_mediator,
    )


def _raw_tool_mask_mount_is_exact(
    docker: IsolatedDockerClient,
    *,
    container_name: str,
) -> bool:
    inspection = docker.run(
        "container",
        "inspect",
        container_name,
        "--format",
        "{{json .}}",
        check=False,
        timeout_seconds=20.0,
    )
    if (
        inspection.returncode != 0
        or inspection.stderr != ""
        or not inspection.stdout
        or len(inspection.stdout.encode("utf-8")) > _MAXIMUM_INSPECTION_OUTPUT_BYTES
    ):
        return False
    try:
        payload = json.loads(
            inspection.stdout,
            object_pairs_hook=_unique_json_object,
            parse_constant=_reject_json_constant,
        )
        if type(payload) is not dict:
            return False
        host_config = payload.get("HostConfig")
        runtime_mounts = payload.get("Mounts")
        if type(host_config) is not dict or type(runtime_mounts) is not list:
            return False
        configured_mounts = host_config.get("Mounts")
        if type(configured_mounts) is not list or len(configured_mounts) != 1:
            return False
        configured = configured_mounts[0]
        if not (
            type(configured) is dict
            and configured.get("Type") == "tmpfs"
            and configured.get("Target") == str(RAW_TOOL_ROOT)
            and configured.get("TmpfsOptions") == {"SizeBytes": 64 * 1024, "Mode": 0o700}
        ):
            return False
        return (
            sum(
                type(mount) is dict
                and mount.get("Type") == "tmpfs"
                and mount.get("Destination") == str(RAW_TOOL_ROOT)
                and mount.get("Source") == ""
                and mount.get("RW") is True
                for mount in runtime_mounts
            )
            == 1
        )
    except (TypeError, UnicodeError, ValueError):
        return False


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
