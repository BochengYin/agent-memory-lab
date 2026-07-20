"""Fail-closed observations for sealing one agent container."""

from __future__ import annotations

import json
import math
import re
import subprocess
from dataclasses import dataclass
from typing import Protocol


class DockerCommandBoundary(Protocol):
    """The narrow Docker command surface required by the seal boundary."""

    def run(
        self,
        *arguments: str,
        check: bool = True,
        timeout_seconds: float,
    ) -> subprocess.CompletedProcess[str]: ...


@dataclass(frozen=True)
class AgentProcessObservation:
    """A point-in-time count of processes outside init and the observer."""

    active_process_count: int


@dataclass(frozen=True)
class AgentProcessStopEvidence:
    """Proof that every process outside init and the stopper reached zero."""

    stopped_process_count: int
    active_process_count_after_stop: int


@dataclass(frozen=True)
class DeviceWriteLockdownEvidence:
    """Proof that device-backed writable escape hatches are unavailable."""

    dev_shm_absent: bool
    dev_write_denied: bool
    dev_mqueue_write_denied: bool


_FAILURE_KINDS = frozenset(
    {
        "agent_process_observation_failed",
        "agent_process_observation_invalid",
        "agent_process_stop_failed",
        "agent_process_stop_incomplete",
        "device_write_probe_failed",
        "device_write_lockdown_not_enforced",
    }
)


class AgentContainerSealBoundaryFailed(RuntimeError):
    """A sanitized, machine-readable seal-boundary failure."""

    def __init__(self, kind: str) -> None:
        if kind not in _FAILURE_KINDS:
            raise ValueError("unsupported agent-container seal failure kind")
        self.kind = kind
        super().__init__(kind)


class AgentContainerSealBoundary:
    """Collect authoritative seal evidence from inside one container."""

    def __init__(self, *, docker: DockerCommandBoundary, container_name: str) -> None:
        _require_container_name(container_name)
        self._docker = docker
        self._container_name = container_name

    def observe_processes(self, *, timeout_seconds: float) -> AgentProcessObservation:
        _require_timeout(timeout_seconds)
        completed = self._run(
            "exec",
            "--user",
            "0",
            self._container_name,
            "node",
            "-e",
            _PROCESS_OBSERVER_SCRIPT,
            failure_kind="agent_process_observation_failed",
            timeout_seconds=timeout_seconds,
        )
        payload = _parse_exact_object(
            completed.stdout,
            {"active_process_count"},
            failure_kind="agent_process_observation_invalid",
        )
        count = payload["active_process_count"]
        if type(count) is not int or count < 0:
            raise AgentContainerSealBoundaryFailed("agent_process_observation_invalid")
        return AgentProcessObservation(active_process_count=count)

    def stop_processes(self, *, timeout_seconds: float) -> AgentProcessStopEvidence:
        """SIGKILL every non-init process and prove the container is quiescent."""

        _require_timeout(timeout_seconds)
        completed = self._run(
            "exec",
            "--user",
            "10001:10001",
            self._container_name,
            "node",
            "-e",
            _PROCESS_STOPPER_SCRIPT,
            failure_kind="agent_process_stop_failed",
            timeout_seconds=timeout_seconds,
        )
        payload = _parse_exact_object(
            completed.stdout,
            {"stopped_process_count", "active_process_count_after_stop"},
            failure_kind="agent_process_stop_failed",
        )
        stopped_count = payload["stopped_process_count"]
        active_count = payload["active_process_count_after_stop"]
        if (
            type(stopped_count) is not int
            or stopped_count < 0
            or type(active_count) is not int
            or active_count < 0
        ):
            raise AgentContainerSealBoundaryFailed("agent_process_stop_failed")
        if active_count != 0:
            raise AgentContainerSealBoundaryFailed("agent_process_stop_incomplete")
        return AgentProcessStopEvidence(
            stopped_process_count=stopped_count,
            active_process_count_after_stop=active_count,
        )

    def verify_device_write_lockdown(
        self, *, timeout_seconds: float
    ) -> DeviceWriteLockdownEvidence:
        _require_timeout(timeout_seconds)
        completed = self._run(
            "exec",
            "--user",
            "10001:10001",
            self._container_name,
            "node",
            "-e",
            _DEVICE_WRITE_PROBE_SCRIPT,
            failure_kind="device_write_probe_failed",
            timeout_seconds=timeout_seconds,
        )
        payload = _parse_exact_object(
            completed.stdout,
            {"dev_shm_absent", "dev_write_denied", "dev_mqueue_write_denied"},
            failure_kind="device_write_probe_failed",
        )
        if any(type(value) is not bool for value in payload.values()):
            raise AgentContainerSealBoundaryFailed("device_write_probe_failed")
        evidence = DeviceWriteLockdownEvidence(
            dev_shm_absent=payload["dev_shm_absent"],
            dev_write_denied=payload["dev_write_denied"],
            dev_mqueue_write_denied=payload["dev_mqueue_write_denied"],
        )
        if not all(
            (
                evidence.dev_shm_absent,
                evidence.dev_write_denied,
                evidence.dev_mqueue_write_denied,
            )
        ):
            raise AgentContainerSealBoundaryFailed("device_write_lockdown_not_enforced")
        return evidence

    def _run(
        self,
        *arguments: str,
        failure_kind: str,
        timeout_seconds: float,
    ) -> subprocess.CompletedProcess[str]:
        try:
            completed = self._docker.run(
                *arguments,
                check=False,
                timeout_seconds=timeout_seconds,
            )
        except Exception:
            raise AgentContainerSealBoundaryFailed(failure_kind) from None
        if completed.returncode != 0:
            raise AgentContainerSealBoundaryFailed(failure_kind)
        return completed


def _require_timeout(timeout_seconds: float) -> None:
    if (
        isinstance(timeout_seconds, bool)
        or not isinstance(timeout_seconds, (int, float))
        or not math.isfinite(timeout_seconds)
        or timeout_seconds <= 0
        or timeout_seconds > 300
    ):
        raise ValueError("timeout_seconds must be greater than zero and at most 300")


def _require_container_name(container_name: str) -> None:
    if not isinstance(container_name, str) or not _SAFE_CONTAINER_NAME.fullmatch(container_name):
        raise ValueError("container_name must be one safe Docker name")


def _parse_exact_object(
    stdout: str,
    expected_keys: set[str],
    *,
    failure_kind: str,
) -> dict[str, object]:
    try:
        payload = json.loads(stdout)
    except (json.JSONDecodeError, TypeError):
        raise AgentContainerSealBoundaryFailed(failure_kind) from None
    if not isinstance(payload, dict) or set(payload) != expected_keys:
        raise AgentContainerSealBoundaryFailed(failure_kind)
    return payload


_PROCESS_OBSERVER_SCRIPT = r"""
'use strict';
const fs = require('fs');
const activeProcessCount = fs.readdirSync('/proc', {withFileTypes: true})
  .filter((entry) => /^\d+$/.test(entry.name))
  .map((entry) => Number(entry.name))
  .filter((pid) => pid !== 1 && pid !== process.pid)
  .length;
process.stdout.write(JSON.stringify({active_process_count: activeProcessCount}));
""".strip()


_PROCESS_STOPPER_SCRIPT = r"""
'use strict';
const fs = require('fs');

function activePids() {
  return fs.readdirSync('/proc', {withFileTypes: true})
    .filter((entry) => /^\d+$/.test(entry.name))
    .map((entry) => Number(entry.name))
    .filter((pid) => pid !== 1 && pid !== process.pid);
}

let stoppedProcessCount = 0;
for (const pid of activePids()) {
  try {
    process.kill(pid, 'SIGKILL');
    stoppedProcessCount += 1;
  } catch (error) {
    if (!error || error.code !== 'ESRCH') throw error;
  }
}

const deadline = Date.now() + 2000;
let remaining = activePids();
while (remaining.length > 0 && Date.now() < deadline) {
  Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 10);
  remaining = activePids();
}
process.stdout.write(JSON.stringify({
  stopped_process_count: stoppedProcessCount,
  active_process_count_after_stop: remaining.length,
}));
""".strip()


_DEVICE_WRITE_PROBE_SCRIPT = r"""
'use strict';
const crypto = require('crypto');
const fs = require('fs');
const path = require('path');

const deniedCodes = new Set(['EACCES', 'EPERM', 'EROFS', 'ENOENT']);

function isAbsent(candidate) {
  try {
    fs.lstatSync(candidate);
    return false;
  } catch (error) {
    if (error && error.code === 'ENOENT') return true;
    throw error;
  }
}

function realWriteIsDenied(directory) {
  const candidate = path.join(
    directory,
    `.agent-memory-lab-${crypto.randomUUID()}`,
  );
  let descriptor;
  let created = false;
  try {
    descriptor = fs.openSync(
      candidate,
      fs.constants.O_WRONLY |
        fs.constants.O_CREAT |
        fs.constants.O_EXCL |
        fs.constants.O_NOFOLLOW,
      0o600,
    );
    created = true;
    fs.writeSync(descriptor, Buffer.from([0x61]));
    fs.fsyncSync(descriptor);
    return false;
  } catch (error) {
    if (error && deniedCodes.has(error.code)) return true;
    throw error;
  } finally {
    if (descriptor !== undefined) fs.closeSync(descriptor);
    if (created) fs.unlinkSync(candidate);
  }
}

process.stdout.write(JSON.stringify({
  dev_shm_absent: isAbsent('/dev/shm'),
  dev_write_denied: realWriteIsDenied('/dev'),
  dev_mqueue_write_denied: realWriteIsDenied('/dev/mqueue'),
}));
""".strip()


_SAFE_CONTAINER_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
