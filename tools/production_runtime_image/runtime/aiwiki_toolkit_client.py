#!/usr/bin/python3
"""Agent-visible client for the harness-owned AI Wiki mediator."""

from __future__ import annotations

import base64
import binascii
import json
import socket
import sys

SOCKET_PATH = "/run/agent-memory-lab/aiwiki-toolkit.sock"
PUBLIC_EXECUTABLE = "aiwiki-toolkit"
MAX_RESPONSE_BYTES = 2 * 1024 * 1024


def _read_response(connection: socket.socket) -> bytes:
    chunks: list[bytes] = []
    length = 0
    while True:
        chunk = connection.recv(min(65536, MAX_RESPONSE_BYTES + 1 - length))
        if not chunk:
            break
        chunks.append(chunk)
        length += len(chunk)
        if length > MAX_RESPONSE_BYTES:
            raise ValueError("mediator response exceeded the fixed limit")
    return b"".join(chunks)


def main() -> int:
    request = (
        json.dumps(
            {"argv": [PUBLIC_EXECUTABLE, *sys.argv[1:]]},
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        + b"\n"
    )
    if len(request) > 65536:
        sys.stderr.write("aiwiki-toolkit: request denied by harness mediator\n")
        return 126
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(65.0)
            connection.connect(SOCKET_PATH)
            connection.sendall(request)
            connection.shutdown(socket.SHUT_WR)
            raw_response = _read_response(connection)
        response = json.loads(raw_response)
    except (OSError, UnicodeError, ValueError, json.JSONDecodeError):
        sys.stderr.write("aiwiki-toolkit: harness mediator unavailable\n")
        return 125

    if not isinstance(response, dict) or response.get("status") not in {
        "completed",
        "denied",
        "failed",
    }:
        sys.stderr.write("aiwiki-toolkit: invalid harness mediator response\n")
        return 125
    if response["status"] == "denied":
        if set(response) != {"status"}:
            return 125
        sys.stderr.write("aiwiki-toolkit: request denied by harness mediator\n")
        return 126
    if response["status"] == "failed":
        if set(response) != {"status"}:
            return 125
        sys.stderr.write("aiwiki-toolkit: mediated execution failed\n")
        return 125
    if set(response) != {"returncode", "status", "stderr_base64", "stdout_base64"}:
        return 125
    returncode = response["returncode"]
    if (
        isinstance(returncode, bool)
        or not isinstance(returncode, int)
        or not 0 <= returncode <= 125
    ):
        return 125
    try:
        stdout = base64.b64decode(response["stdout_base64"], validate=True)
        stderr = base64.b64decode(response["stderr_base64"], validate=True)
    except (binascii.Error, TypeError, ValueError):
        return 125
    sys.stdout.buffer.write(stdout)
    sys.stderr.buffer.write(stderr)
    return returncode


if __name__ == "__main__":
    raise SystemExit(main())
