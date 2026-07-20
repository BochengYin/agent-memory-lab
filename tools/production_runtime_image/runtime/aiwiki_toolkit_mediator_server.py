"""Root-started, privilege-dropping sidecar for exact AI Wiki argv mediation."""

from __future__ import annotations

import base64
import json
import os
import signal
import socket
import stat
import subprocess
from pathlib import Path, PurePosixPath

from agent_memory_lab.execution.tool_mediator import (
    ToolMediatorDenied,
    ToolMediatorPolicy,
    build_authoritative_tool_descriptor,
)

SOCKET_PATH = Path("/run/agent-memory-lab/aiwiki-toolkit.sock")
CONTRACT_PATH = Path("/opt/agent-memory-lab/tool-contract.json")
WORKSPACE_PATH = Path("/workspace")
AGENT_UID = 10001
AGENT_GID = 10001
MAX_REQUEST_BYTES = 65536
MAX_OUTPUT_BYTES = 1024 * 1024
INVOCATION_TIMEOUT_SECONDS = 60.0
EXPECTED_CONTRACT_KEYS = {
    "allowed_argv_prefixes",
    "artifact_path",
    "content_sha256",
    "public_executable",
    "schema_version",
    "source_archive_sha256",
    "source_revision",
    "version",
}
EXPECTED_PREFIXES = [
    ["aiwiki-toolkit", "record-reuse"],
    ["aiwiki-toolkit", "record-reuse-check"],
]


def _load_policy() -> ToolMediatorPolicy:
    if CONTRACT_PATH.is_symlink() or not CONTRACT_PATH.is_file():
        raise RuntimeError("tool contract is not an exact regular file")
    contract = json.loads(CONTRACT_PATH.read_bytes())
    if not isinstance(contract, dict) or set(contract) != EXPECTED_CONTRACT_KEYS:
        raise RuntimeError("tool contract schema mismatch")
    if (
        contract["schema_version"] != "agent-memory-lab.ai-wiki-tool-contract/v1"
        or contract["public_executable"] != "aiwiki-toolkit"
        or contract["allowed_argv_prefixes"] != EXPECTED_PREFIXES
    ):
        raise RuntimeError("tool contract surface mismatch")
    descriptor = build_authoritative_tool_descriptor(
        contribution_id="ai-wiki-local-tools",
        public_executable="aiwiki-toolkit",
        artifact_evidence_id="production-agent-image-ai-wiki-toolkit",
        artifact_version=contract["version"],
        artifact_source_revision=contract["source_revision"],
        artifact_path=PurePosixPath(contract["artifact_path"]),
        artifact_content_sha256=contract["content_sha256"],
        allowed_subcommands=(("record-reuse",), ("record-reuse-check",)),
    )
    return ToolMediatorPolicy((descriptor,))


def _receive_request(connection: socket.socket) -> tuple[str, ...]:
    chunks: list[bytes] = []
    length = 0
    while True:
        chunk = connection.recv(min(4096, MAX_REQUEST_BYTES + 1 - length))
        if not chunk:
            break
        chunks.append(chunk)
        length += len(chunk)
        if length > MAX_REQUEST_BYTES:
            raise ToolMediatorDenied("request exceeds the fixed protocol limit")
    payload = b"".join(chunks)
    if not payload.endswith(b"\n") or payload.count(b"\n") != 1:
        raise ToolMediatorDenied("request must be one newline-terminated JSON value")
    try:
        request = json.loads(payload)
    except (UnicodeError, json.JSONDecodeError) as error:
        raise ToolMediatorDenied("request is not valid JSON") from error
    if not isinstance(request, dict) or set(request) != {"argv"}:
        raise ToolMediatorDenied("request must contain only argv")
    argv = request["argv"]
    if (
        not isinstance(argv, list)
        or not 2 <= len(argv) <= 128
        or any(
            type(token) is not str
            or not token
            or "\x00" in token
            or len(token.encode("utf-8")) > 4096
            for token in argv
        )
    ):
        raise ToolMediatorDenied("argv is outside the fixed protocol bounds")
    return tuple(argv)


def _response_for(policy: ToolMediatorPolicy, request: tuple[str, ...]) -> dict[str, object]:
    try:
        completed = policy.execute(request, timeout_seconds=INVOCATION_TIMEOUT_SECONDS)
    except ToolMediatorDenied:
        return {"status": "denied"}
    except (OSError, subprocess.TimeoutExpired):
        return {"status": "failed"}
    if (
        completed.returncode < 0
        or completed.returncode > 125
        or len(completed.stdout) > MAX_OUTPUT_BYTES
        or len(completed.stderr) > MAX_OUTPUT_BYTES
    ):
        return {"status": "failed"}
    return {
        "returncode": completed.returncode,
        "status": "completed",
        "stderr_base64": base64.b64encode(completed.stderr).decode("ascii"),
        "stdout_base64": base64.b64encode(completed.stdout).decode("ascii"),
    }


def _prepare_listener() -> socket.socket:
    if os.geteuid() != 0:
        raise RuntimeError("mediator must start as root before dropping privileges")
    parent = SOCKET_PATH.parent
    parent.mkdir(mode=0o755, parents=True, exist_ok=True)
    metadata = parent.lstat()
    if not stat.S_ISDIR(metadata.st_mode) or metadata.st_uid != 0:
        raise RuntimeError("mediator socket root must be a root-owned directory")
    parent.chmod(0o755)
    if SOCKET_PATH.exists() or SOCKET_PATH.is_symlink():
        raise RuntimeError("mediator socket path must be absent at startup")
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(str(SOCKET_PATH))
    SOCKET_PATH.chmod(0o666)
    listener.listen(8)
    return listener


def _drop_to_agent_identity() -> None:
    os.setgroups([])
    os.setgid(AGENT_GID)
    os.setuid(AGENT_UID)
    if os.geteuid() != AGENT_UID or os.getegid() != AGENT_GID:
        raise RuntimeError("mediator privilege drop was not effective")


def main() -> int:
    signal.signal(signal.SIGPIPE, signal.SIG_IGN)
    policy = _load_policy()
    if WORKSPACE_PATH.is_symlink() or not WORKSPACE_PATH.is_dir():
        raise RuntimeError("workspace must be an exact directory")
    listener = _prepare_listener()
    _drop_to_agent_identity()
    os.chdir(WORKSPACE_PATH)
    while True:
        connection, _ = listener.accept()
        with connection:
            try:
                request = _receive_request(connection)
                response = _response_for(policy, request)
            except ToolMediatorDenied:
                response = {"status": "denied"}
            encoded = json.dumps(
                response,
                allow_nan=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
            connection.sendall(encoded)


if __name__ == "__main__":
    raise SystemExit(main())
