"""Hold one macOS idle-sleep assertion for the registered continuation controller."""

import argparse
import fcntl
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path
import re
import stat
import subprocess

from . import prompt_round_awake as previous


ROOT = previous.ROOT
ROUNDS = ROOT / "artifacts/memory-rule-search/mechanism-rsi-until-tgain-or-100-20261128-001/rounds"
SCHEMA = previous.SCHEMA


def _execution_directory(execution):
    execution = Path(execution).absolute()
    match = re.fullmatch(r"round-([0-9]{3})", execution.parent.name)
    if (execution.name != "execution-001" or execution.parent.parent != ROUNDS or match is None
            or not 1 <= int(match[1]) <= 100 or not execution.is_dir()
            or execution.resolve(strict=True) != execution):
        raise ValueError("expected the registered continuation round/execution directory")
    return execution


def _verify_registration(stream, pid, request_sha256, round_dir):
    info = os.fstat(stream.fileno())
    if not stat.S_ISREG(info.st_mode) or info.st_size > 64 * 1024:
        raise ValueError("expected a bounded ordinary controller request")
    raw = stream.read(64 * 1024 + 1)
    if len(raw) > 64 * 1024 or sha256(raw).hexdigest() != request_sha256:
        raise ValueError("the actual registered controller request digest differs")
    request = json.loads(raw)
    if (type(request) is not dict or request.get("schema") != previous.REQUEST_SCHEMA
            or type(request.get("os_pid")) is not int or request["os_pid"] != pid):
        raise ValueError("the actual registered controller PID differs")
    plan = ROOT / request["plan_path"]
    plan_sha256 = request["plan_sha256"]
    if (plan.parent.parent != round_dir or plan.name != "plan.json"
            or re.fullmatch(r"prepare-[0-9]{3}", plan.parent.name) is None
            or not plan.is_file() or plan.resolve(strict=True) != plan
            or re.fullmatch(r"[0-9a-f]{64}", plan_sha256) is None):
        raise ValueError("controller request does not bind an exact current-round plan")
    with plan.open("rb") as source:
        if file_digest(source, "sha256").hexdigest() != plan_sha256:
            raise ValueError("the actual registered controller plan digest differs")
    return plan_sha256


def hold_awake(execution, controller_pid, request_sha256):
    execution = _execution_directory(execution)
    if type(controller_pid) is not int or controller_pid <= 1 or controller_pid == os.getpid():
        raise ValueError("expected the positive PID of the registered controller")
    request_path = execution / "owned-awake-request.json"
    closed_path = execution / "owned-awake-closed.json"
    descriptor = os.open(execution / "request.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as registration:
        fcntl.flock(registration, fcntl.LOCK_EX | fcntl.LOCK_NB)
        plan_sha256 = _verify_registration(registration, controller_pid, request_sha256, execution.parent)
        if any(os.path.lexists(path) for path in (request_path, closed_path, execution / "closed.json")):
            raise ValueError("controller is already closed or an awake assertion is registered")
        previous._verify_alive(controller_pid)
        argv = [previous.CAFFEINATE, "-i", "-w", str(controller_pid)]
        process = subprocess.Popen(argv)
        try:
            request = {"schema": SCHEMA, "controller_pid": controller_pid, "helper_pid": os.getpid(),
                       "caffeinate_pid": process.pid, "argv": argv, "started_at_utc": previous._now(),
                       "controller_request_sha256": request_sha256, "controller_plan_sha256": plan_sha256}
            previous._write_new(request_path, request)
        except BaseException:
            previous._terminate_owned(process)
            raise
        interrupted = False
        try:
            code = process.wait()
        except KeyboardInterrupt:
            code = previous._terminate_owned(process)
            interrupted = True
        previous._write_new(closed_path, {**request, "caffeinate_os_exit": code, "closed_at_utc": previous._now()})
    if interrupted:
        return 130
    return code if code >= 0 else 128 - code


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execution", type=Path, required=True)
    parser.add_argument("--controller-pid", type=int, required=True)
    parser.add_argument("--request-sha256", required=True)
    args = parser.parse_args()
    return hold_awake(args.execution, args.controller_pid, args.request_sha256)


if __name__ == "__main__":
    raise SystemExit(main())
