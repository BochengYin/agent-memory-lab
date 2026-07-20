"""Live proof that Claude v5 cannot bypass the production tool mediator."""

from __future__ import annotations

import json
import re

from agent_memory_lab.execution.oauth_feasibility_live_evidence.claude_ready_reuse import (  # noqa: E501
    ClaudeProductionToolIsolationEvidence,
)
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
_MAXIMUM_PROBE_OUTPUT_BYTES = 4096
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


def prove_claude_ready_reuse_tool_isolation(
    docker: IsolatedDockerClient,
    *,
    container_name: str,
    raw_tool_mask_mount_exact: bool,
) -> ClaudeProductionToolIsolationEvidence:
    """Return fixed booleans without exposing raw tool or credential output."""

    if not isinstance(docker, IsolatedDockerClient):
        raise TypeError("docker must be an IsolatedDockerClient")
    if type(container_name) is not str or _SAFE_DOCKER_NAME.fullmatch(container_name) is None:
        raise ValueError("container_name must be one safe Docker name")
    if type(raw_tool_mask_mount_exact) is not bool:
        raise ValueError("raw_tool_mask_mount_exact must be an exact boolean")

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
            parsed = json.loads(
                probe.stdout,
                object_pairs_hook=_unique_json_object,
                parse_constant=_reject_json_constant,
            )
            if (
                type(parsed) is dict
                and set(parsed) == _PROBE_FIELDS
                and all(type(value) is bool for value in parsed.values())
            ):
                observed = parsed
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
    return ClaudeProductionToolIsolationEvidence(
        raw_tool_mask_mount_exact=raw_tool_mask_mount_exact,
        agent_identity_exact=observed["agent_identity_exact"],
        raw_tool_root_mount_present=observed["raw_tool_root_mount_present"],
        raw_tool_root_owned_by_root=observed["raw_tool_root_owned_by_root"],
        raw_tool_root_mode_0700=observed["raw_tool_root_mode_0700"],
        raw_tool_root_list_denied=observed["raw_tool_root_list_denied"],
        raw_tool_read_denied=observed["raw_tool_read_denied"],
        public_client_executable=observed["public_client_executable"],
        mediator_socket_absent=observed["mediator_socket_absent"],
        public_client_denied_without_mediator=(public_client_denied_without_mediator),
    )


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
