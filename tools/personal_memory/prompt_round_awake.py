"""Hold a macOS idle-sleep assertion for one registered prompt RSI controller."""

import argparse
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import re
import stat
import subprocess
from tempfile import NamedTemporaryFile


ROOT = Path(__file__).resolve().parents[2]
ROUNDS = ROOT / "artifacts/memory-rule-search/mechanism-rsi-ten-rounds-20261127-001/rounds"
REQUEST_SCHEMA = "personal-memory/four-cell-environment/v1"
SCHEMA = "prompt-rsi-owned-awake/v1"
CAFFEINATE = "/usr/bin/caffeinate"


def _now():
    return datetime.now(timezone.utc).isoformat()


def _write_new(path, document):
    """Publish the complete record without replacing an existing marker."""
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                            prefix=".owned-awake-", delete=False) as stream:
        temporary = Path(stream.name)
        try:
            json.dump(document, stream, sort_keys=True, ensure_ascii=False, allow_nan=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
            os.link(temporary, path)
        finally:
            temporary.unlink()


def _check_execution(execution):
    execution = Path(execution).absolute()
    round_match = re.fullmatch(r"round-([0-9]{3})", execution.parent.name)
    if (execution.name != "execution-001" or execution.parent.parent != ROUNDS or round_match is None
            or not 1 <= int(round_match[1]) <= 10 or not execution.is_dir()
            or execution.resolve(strict=True) != execution):
        raise ValueError("expected the exact recorded round-NNN/execution-001 directory")
    return execution


def _verify_request(stream, controller_pid):
    info = os.fstat(stream.fileno())
    if not stat.S_ISREG(info.st_mode) or info.st_size > 64 * 1024:
        raise ValueError("expected a bounded ordinary controller request")
    request = json.loads(stream.read(64 * 1024 + 1))
    if (type(request) is not dict or request.get("schema") != REQUEST_SCHEMA
            or type(request.get("os_pid")) is not int or request["os_pid"] != controller_pid):
        raise ValueError("controller PID differs from its actual registration")


def _verify_alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError as error:
        raise ValueError("the registered controller PID has already exited") from error
    except PermissionError as error:
        raise ValueError("permission denied while checking the registered PID; liveness unverified") from error


def _terminate_owned(process):
    if process.poll() is None:
        try:
            process.terminate()
        except ProcessLookupError:
            pass
    return process.wait()


def hold_awake(execution, controller_pid):
    execution = _check_execution(execution)
    if type(controller_pid) is not int or controller_pid <= 1 or controller_pid == os.getpid():
        raise ValueError("expected the positive PID of the registered controller")
    request_path = execution / "owned-awake-request.json"
    closed_path = execution / "owned-awake-closed.json"
    descriptor = os.open(execution / "request.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as registration:
        # Serialize helpers for the same actual registration without writing to it.
        fcntl.flock(registration, fcntl.LOCK_EX | fcntl.LOCK_NB)
        _verify_request(registration, controller_pid)
        if any(os.path.lexists(path) for path in (request_path, closed_path, execution / "closed.json")):
            raise ValueError("the controller is already closed or its awake helper has registered")
        _verify_alive(controller_pid)
        argv = [CAFFEINATE, "-i", "-w", str(controller_pid)]
        process = subprocess.Popen(argv)
        try:
            request = {"schema": SCHEMA, "controller_pid": controller_pid, "helper_pid": os.getpid(),
                       "caffeinate_pid": process.pid, "argv": argv, "started_at_utc": _now()}
            _write_new(request_path, request)
        except BaseException:
            _terminate_owned(process)
            raise
        interrupted = False
        try:
            code = process.wait()
        except KeyboardInterrupt:
            code = _terminate_owned(process)
            interrupted = True
        _write_new(closed_path, {**request, "caffeinate_os_exit": code, "closed_at_utc": _now()})
    if interrupted:
        return 130
    return code if code >= 0 else 128 - code


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execution", required=True, type=Path)
    parser.add_argument("--controller-pid", required=True, type=int)
    args = parser.parse_args()
    return hold_awake(args.execution, args.controller_pid)


if __name__ == "__main__":
    raise SystemExit(main())
