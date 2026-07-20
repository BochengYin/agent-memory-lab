"""Shared Linux provider-process quiescence control for disposable containers."""

from __future__ import annotations

import hashlib
import json

PROVIDER_PROCESS_CONTROL_CONTRACT_ID = "agent-memory-lab-linux-provider-process-control-v1"
PROVIDER_PROCESS_CONTROL_INVOCATION_CONTRACT_ID = (
    "agent-memory-lab-linux-provider-process-control-invocation-v1"
)
PROVIDER_PROCESS_CONTROL_INTERPRETER = "/usr/local/bin/python"
PROVIDER_PROCESS_CONTROL_ISOLATION_FLAGS = ("-I", "-c")
PROVIDER_PROCESS_STOP_SILENT_MODE = "stop-silent"
PROVIDER_PROCESS_STOP_COUNT_MODE = "stop-count"
PROVIDER_PROCESS_OBSERVE_COUNT_MODE = "observe-count"

PROVIDER_PROCESS_CONTROL_SCRIPT = r"""
import os
import select
import signal
import sys
import time
from pathlib import Path

AGENT_UID = 10001
STOP_TIMEOUT_SECONDS = 1.0
STOP_SILENT = 'stop-silent'
STOP_COUNT = 'stop-count'
OBSERVE_COUNT = 'observe-count'

def parent(pid):
    for line in (Path('/proc') / str(pid) / 'status').read_text().splitlines():
        if line.startswith('PPid:'):
            fields = line.split()
            if len(fields) == 2:
                return int(fields[1])
    raise RuntimeError

def protected_processes():
    protected = {1}
    current = os.getpid()
    while current > 1:
        protected.add(current)
        current = parent(current)
    return protected

def terminated(pidfd):
    readable, writable, exceptional = select.select((pidfd,), (), (pidfd,), 0)
    if writable or exceptional:
        raise RuntimeError
    return readable == [pidfd]

def status(pid):
    owner_uids = None
    state = None
    threads = None
    tgid = None
    observed_pid = None
    for line in (Path('/proc') / str(pid) / 'status').read_text().splitlines():
        fields = line.split()
        if line.startswith('Uid:') and len(fields) == 5:
            owner_uids = tuple(int(value) for value in fields[1:])
        elif line.startswith('State:') and len(fields) >= 2:
            state = fields[1]
        elif line.startswith('Threads:') and len(fields) == 2:
            threads = int(fields[1])
        elif line.startswith('Tgid:') and len(fields) == 2:
            tgid = int(fields[1])
        elif line.startswith('Pid:') and len(fields) == 2:
            observed_pid = int(fields[1])
    if (owner_uids is None or len(state or '') != 1 or
            threads is None or threads < 1 or tgid != pid or observed_pid != pid):
        raise RuntimeError
    return owner_uids

def active_agent_processes():
    protected = protected_processes()
    descriptors = []
    try:
        for item in Path('/proc').iterdir():
            if not item.name.isdigit():
                continue
            pid = int(item.name)
            if pid in protected:
                continue
            try:
                pidfd = os.pidfd_open(pid, 0)
            except ProcessLookupError:
                continue
            try:
                if terminated(pidfd):
                    os.close(pidfd)
                    continue
                try:
                    owner_uids = status(pid)
                except (FileNotFoundError, ProcessLookupError):
                    if terminated(pidfd):
                        os.close(pidfd)
                        continue
                    raise
                if terminated(pidfd):
                    os.close(pidfd)
                    continue
                if owner_uids[0] == AGENT_UID:
                    descriptors.append((pid, pidfd))
                else:
                    os.close(pidfd)
            except BaseException:
                try:
                    os.close(pidfd)
                except OSError:
                    pass
                raise
        result = tuple(descriptors)
        descriptors = []
        return result
    finally:
        for _pid, pidfd in descriptors:
            try:
                os.close(pidfd)
            except OSError:
                pass

def close_all(descriptors):
    for _pid, pidfd in descriptors:
        try:
            os.close(pidfd)
        except OSError:
            pass

try:
    if os.geteuid() != 0 or os.getegid() != 0 or len(sys.argv) != 2:
        raise RuntimeError
    mode = sys.argv[1]
    if mode not in (STOP_SILENT, STOP_COUNT, OBSERVE_COUNT):
        raise RuntimeError
    if mode == OBSERVE_COUNT:
        targets = active_agent_processes()
        try:
            print(len(targets))
        finally:
            close_all(targets)
    else:
        deadline = time.monotonic() + STOP_TIMEOUT_SECONDS
        signaled = 0
        pending = {}
        try:
            while True:
                targets = active_agent_processes()
                unowned = {pidfd for _pid, pidfd in targets}
                try:
                    for pid, pidfd in targets:
                        if pid in pending:
                            os.close(pidfd)
                            unowned.remove(pidfd)
                            continue
                        try:
                            signal.pidfd_send_signal(pidfd, signal.SIGKILL)
                        except ProcessLookupError:
                            os.close(pidfd)
                            unowned.remove(pidfd)
                            continue
                        pending[pid] = pidfd
                        unowned.remove(pidfd)
                        signaled += 1
                finally:
                    for pidfd in unowned:
                        try:
                            os.close(pidfd)
                        except OSError:
                            pass
                for pid, pidfd in tuple(pending.items()):
                    if terminated(pidfd):
                        os.close(pidfd)
                        del pending[pid]
                if not targets and not pending:
                    break
                if time.monotonic() >= deadline:
                    raise RuntimeError
                time.sleep(0.01)
        finally:
            for pidfd in pending.values():
                try:
                    os.close(pidfd)
                except OSError:
                    pass
        if mode == STOP_COUNT:
            print(signaled)
except BaseException:
    raise SystemExit(78)
""".strip()

PROVIDER_PROCESS_CONTROL_SCRIPT_SHA256 = hashlib.sha256(
    PROVIDER_PROCESS_CONTROL_SCRIPT.encode("ascii")
).hexdigest()


def provider_process_control_invocation_descriptor() -> dict[str, object]:
    """Return the complete secret-free interpreter, script, and mode contract."""

    return {
        "contract_id": PROVIDER_PROCESS_CONTROL_INVOCATION_CONTRACT_ID,
        "interpreter": PROVIDER_PROCESS_CONTROL_INTERPRETER,
        "interpreter_flags": list(PROVIDER_PROCESS_CONTROL_ISOLATION_FLAGS),
        "modes": {
            "observe_count": PROVIDER_PROCESS_OBSERVE_COUNT_MODE,
            "stop_count": PROVIDER_PROCESS_STOP_COUNT_MODE,
            "stop_silent": PROVIDER_PROCESS_STOP_SILENT_MODE,
        },
        "script_sha256": PROVIDER_PROCESS_CONTROL_SCRIPT_SHA256,
    }


def provider_process_control_invocation_sha256() -> str:
    """Hash the canonical complete invocation descriptor."""

    return hashlib.sha256(
        json.dumps(
            provider_process_control_invocation_descriptor(),
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("ascii")
    ).hexdigest()


PROVIDER_PROCESS_CONTROL_INVOCATION_SHA256 = provider_process_control_invocation_sha256()


def build_provider_process_control_python_arguments(
    *,
    mode: str,
) -> tuple[str, ...]:
    """Build the only admitted in-container Python invocation."""

    if mode not in {
        PROVIDER_PROCESS_STOP_SILENT_MODE,
        PROVIDER_PROCESS_STOP_COUNT_MODE,
        PROVIDER_PROCESS_OBSERVE_COUNT_MODE,
    }:
        raise ValueError("provider process control mode is invalid")
    return (
        PROVIDER_PROCESS_CONTROL_INTERPRETER,
        *PROVIDER_PROCESS_CONTROL_ISOLATION_FLAGS,
        PROVIDER_PROCESS_CONTROL_SCRIPT,
        mode,
    )
