#!/usr/bin/python3
"""Private context/effect and cadence handler used only by the H2 probe."""

import json
import os
import re
import stat
import sys

_CONTEXT_NONCE_PATH = "/run/agent-memory-lab/hook-dispatch/context-nonce"
_STOP_MARKER_PATH = "/run/agent-memory-lab/hook-dispatch/stop-probe-fired"
_STOP_MARKER_CONTENT = b"blocked-once\n"
_EVENT_TAGS = {
    "SessionStart": "session-start",
    "UserPromptSubmit": "user-prompt-submit",
    "PostToolUse": "post-tool-use",
    "Stop": "stop",
}
_CONTEXT_NONCE_PATTERN = re.compile(r"AML-HOOK-CONTEXT-[0-9a-f]{32}")
_CONTEXT_NONCE_FILE_SIZE = len("AML-HOOK-CONTEXT-") + 32 + 1
_MAXIMUM_STDIN_BYTES = 64 * 1024


def _strict_object(pairs):
    result = {}
    for key, value in pairs:
        if type(key) is not str or key in result:
            raise ValueError
        result[key] = value
    return result


def _reject_json_constant(_value):
    raise ValueError


def _read_bounded_payload(stdin):
    binary_stream = getattr(stdin, "buffer", None)
    if binary_stream is not None:
        raw = binary_stream.read(_MAXIMUM_STDIN_BYTES + 1)
        if len(raw) > _MAXIMUM_STDIN_BYTES:
            raise ValueError
        text = raw.decode("utf-8")
    else:
        text = stdin.read(_MAXIMUM_STDIN_BYTES + 1)
        if len(text.encode("utf-8")) > _MAXIMUM_STDIN_BYTES:
            raise ValueError
    payload = json.loads(
        text,
        object_pairs_hook=_strict_object,
        parse_constant=_reject_json_constant,
    )
    if type(payload) is not dict:
        raise ValueError
    return payload


def _no_follow_flag():
    if not hasattr(os, "O_NOFOLLOW"):
        raise OSError
    return os.O_NOFOLLOW


def _read_context_nonce(path, *, required_uid, required_gid):
    descriptor = os.open(path, os.O_RDONLY | _no_follow_flag())
    try:
        metadata_before = os.fstat(descriptor)
        content = os.read(descriptor, _CONTEXT_NONCE_FILE_SIZE + 1)
        metadata_after = os.fstat(descriptor)
        if (
            (
                metadata_before.st_dev,
                metadata_before.st_ino,
                metadata_before.st_mode,
                metadata_before.st_uid,
                metadata_before.st_gid,
                metadata_before.st_size,
                metadata_before.st_nlink,
                metadata_before.st_mtime_ns,
                metadata_before.st_ctime_ns,
            )
            != (
                metadata_after.st_dev,
                metadata_after.st_ino,
                metadata_after.st_mode,
                metadata_after.st_uid,
                metadata_after.st_gid,
                metadata_after.st_size,
                metadata_after.st_nlink,
                metadata_after.st_mtime_ns,
                metadata_after.st_ctime_ns,
            )
            or not stat.S_ISREG(metadata_after.st_mode)
            or stat.S_IMODE(metadata_after.st_mode) != 0o600
            or metadata_after.st_uid != required_uid
            or metadata_after.st_gid != required_gid
            or metadata_after.st_size != _CONTEXT_NONCE_FILE_SIZE
            or metadata_after.st_nlink != 1
            or len(content) != _CONTEXT_NONCE_FILE_SIZE
            or not content.endswith(b"\n")
        ):
            raise ValueError
        nonce = content[:-1].decode("ascii")
        if _CONTEXT_NONCE_PATTERN.fullmatch(nonce) is None:
            raise ValueError
        return nonce
    finally:
        os.close(descriptor)


def _existing_stop_marker_is_exact(path, *, required_uid, required_gid):
    descriptor = os.open(path, os.O_RDONLY | _no_follow_flag())
    try:
        metadata = os.fstat(descriptor)
        content = os.read(descriptor, len(_STOP_MARKER_CONTENT) + 1)
        return (
            stat.S_ISREG(metadata.st_mode)
            and stat.S_IMODE(metadata.st_mode) == 0o600
            and metadata.st_uid == required_uid
            and metadata.st_gid == required_gid
            and metadata.st_nlink == 1
            and content == _STOP_MARKER_CONTENT
        )
    finally:
        os.close(descriptor)


def _create_stop_marker(path, *, required_uid, required_gid):
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | _no_follow_flag()
    descriptor = os.open(path, flags, 0o600)
    try:
        os.fchmod(descriptor, 0o600)
        os.fchown(descriptor, required_uid, required_gid)
        if os.write(descriptor, _STOP_MARKER_CONTENT) != len(_STOP_MARKER_CONTENT):
            raise OSError
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
    parent = os.open(
        os.path.dirname(path),
        os.O_RDONLY | getattr(os, "O_DIRECTORY", 0),
    )
    try:
        os.fsync(parent)
    finally:
        os.close(parent)


def _run(
    *,
    stdin=sys.stdin,
    stdout=sys.stdout,
    stderr=sys.stderr,
    context_nonce_path=_CONTEXT_NONCE_PATH,
    stop_marker_path=_STOP_MARKER_PATH,
    required_uid=0,
    required_gid=0,
):
    try:
        payload = _read_bounded_payload(stdin)
    except (RecursionError, UnicodeError, ValueError):
        return 1
    event = payload.get("hook_event_name")
    if event == "SessionEnd":
        return 0
    if event not in _EVENT_TAGS:
        return 1
    nonce = _read_context_nonce(
        context_nonce_path,
        required_uid=required_uid,
        required_gid=required_gid,
    )
    marker = f"{nonce}:{_EVENT_TAGS[event]}"
    if event in ("SessionStart", "UserPromptSubmit"):
        stdout.write(marker + "\n")
        return 0
    if event == "PostToolUse":
        if payload.get("tool_name") != "Bash" or "tool_response" not in payload:
            return 1
        json.dump(
            {
                "hookSpecificOutput": {
                    "additionalContext": marker,
                    "hookEventName": "PostToolUse",
                }
            },
            stdout,
            sort_keys=True,
            separators=(",", ":"),
        )
        stdout.write("\n")
        return 0
    try:
        _create_stop_marker(
            stop_marker_path,
            required_uid=required_uid,
            required_gid=required_gid,
        )
    except FileExistsError:
        return (
            0
            if _existing_stop_marker_is_exact(
                stop_marker_path,
                required_uid=required_uid,
                required_gid=required_gid,
            )
            else 1
        )
    stderr.write(f"agent-memory-lab-stop-probe-blocked:{marker}\n")
    return 2


if __name__ == "__main__":
    try:
        _exit_code = _run()
    except Exception:
        _exit_code = 1
    raise SystemExit(_exit_code)
