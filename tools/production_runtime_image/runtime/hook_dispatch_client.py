#!/usr/bin/python3
"""Fixed-argv provider hook client for the private harness relay."""

from __future__ import annotations

import argparse
import base64
import json
import os
import socket
import sys

SOCKET_PATH = "/run/agent-memory-lab/hook-dispatch.sock"
MAX_INPUT_BYTES = 64 * 1024
MAX_RESPONSE_BYTES = 256 * 1024
_TRANSPORT_DISPATCH_ID_ENV = "AGENT_MEMORY_LAB_HOOK_DISPATCH_ID"


class _ClientError(RuntimeError):
    pass


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    parser.add_argument("--provider-id", required=True)
    parser.add_argument("--contribution-id", required=True)
    parser.add_argument("--hook-id", required=True)
    return parser


def main() -> int:
    try:
        arguments = _parser().parse_args()
        payload = sys.stdin.buffer.read(MAX_INPUT_BYTES + 1)
        if not payload or len(payload) > MAX_INPUT_BYTES:
            raise _ClientError("invalid input size")
        _require_json_object(payload)
        request = {
            "contribution_id": arguments.contribution_id,
            "hook_id": arguments.hook_id,
            "provider_id": arguments.provider_id,
            "provider_payload_base64": base64.b64encode(payload).decode("ascii"),
            "schema_version": 1,
            "transport_dispatch_id": os.environ.get(_TRANSPORT_DISPATCH_ID_ENV),
        }
        wire = (
            json.dumps(
                request,
                allow_nan=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
            + b"\n"
        )
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(10.0)
            connection.connect(SOCKET_PATH)
            connection.sendall(wire)
            connection.shutdown(socket.SHUT_WR)
            response = _receive_bounded(connection)
        result = _decode_response(response)
        sys.stdout.buffer.write(result[0])
        sys.stdout.buffer.flush()
        sys.stderr.buffer.write(result[1])
        sys.stderr.buffer.flush()
        return result[2]
    except (OSError, ValueError, _ClientError):
        sys.stderr.write("hook-dispatch-relay: request failed\n")
        return 125


def _receive_bounded(connection: socket.socket) -> bytes:
    content = bytearray()
    while True:
        chunk = connection.recv(64 * 1024)
        if not chunk:
            break
        content.extend(chunk)
        if len(content) > MAX_RESPONSE_BYTES:
            raise _ClientError("response exceeded quota")
    if not content or not content.endswith(b"\n") or content.count(b"\n") != 1:
        raise _ClientError("response framing is invalid")
    return bytes(content)


def _decode_response(response: bytes) -> tuple[bytes, bytes, int]:
    value = json.loads(response, object_pairs_hook=_unique_object)
    expected_keys = {
        "dispatch_sequence",
        "handler_exit_code",
        "hook_dispatch_id",
        "schema_version",
        "status",
        "stderr_base64",
        "stdout_base64",
        "transport_retry_replayed",
    }
    if (
        not isinstance(value, dict)
        or set(value) != expected_keys
        or value["schema_version"] != 1
        or value["status"] != "completed"
        or type(value["dispatch_sequence"]) is not int
        or value["dispatch_sequence"] <= 0
        or type(value["hook_dispatch_id"]) is not str
        or not value["hook_dispatch_id"]
        or type(value["handler_exit_code"]) is not int
        or not 0 <= value["handler_exit_code"] <= 255
        or type(value["transport_retry_replayed"]) is not bool
    ):
        raise _ClientError("response schema is invalid")
    stdout = _decode_canonical_base64(value["stdout_base64"])
    stderr = _decode_canonical_base64(value["stderr_base64"])
    if len(stdout) + len(stderr) > MAX_INPUT_BYTES:
        raise _ClientError("handler output exceeded quota")
    return stdout, stderr, value["handler_exit_code"]


def _decode_canonical_base64(value: object) -> bytes:
    if type(value) is not str:
        raise _ClientError("response content is not base64")
    try:
        content = base64.b64decode(value, validate=True)
    except ValueError as error:
        raise _ClientError("response content is not base64") from error
    if base64.b64encode(content).decode("ascii") != value:
        raise _ClientError("response content is not canonical base64")
    return content


def _require_json_object(payload: bytes) -> None:
    value = json.loads(
        payload,
        object_pairs_hook=_unique_object,
        parse_constant=lambda value: (_ for _ in ()).throw(
            ValueError(f"invalid JSON constant: {value}")
        ),
    )
    if not isinstance(value, dict):
        raise _ClientError("provider payload must be a JSON object")


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


if __name__ == "__main__":
    raise SystemExit(main())
