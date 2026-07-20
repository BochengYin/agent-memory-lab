"""Hard wall-clock supervision for bounded host-side control-loop work."""

from __future__ import annotations

import json
import multiprocessing
import os
import selectors
import signal
import struct
import subprocess
import time
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from math import isfinite
from multiprocessing.connection import Connection
from multiprocessing.process import BaseProcess
from typing import TypeAlias

JsonValue: TypeAlias = None | bool | int | float | str | list["JsonValue"] | dict[str, "JsonValue"]

_FRAME_HEADER_SIZE = 8
_MAX_WORKER_MESSAGE_BYTES = 1024 * 1024
_READ_CHUNK_SIZE = 64 * 1024


@dataclass(frozen=True)
class SupervisedProcessTerminationEvidence:
    """Sanitized proof that the supervised worker can no longer execute."""

    worker_pid: int
    kill_requested: bool
    worker_reaped: bool
    process_group_quiescent: bool
    exit_code: int | None


class SupervisedProcessError(RuntimeError):
    """A supervised worker did not produce an admissible result."""

    def __init__(
        self,
        message: str,
        *,
        evidence: SupervisedProcessTerminationEvidence,
    ) -> None:
        self.evidence = evidence
        super().__init__(message)


class SupervisedProcessDeadlineExceeded(SupervisedProcessError):
    """The host deadline expired and the worker was killed and reaped."""


class SupervisedProcessWorkerFailed(SupervisedProcessError):
    """The worker raised without returning a result."""

    def __init__(
        self,
        message: str,
        *,
        evidence: SupervisedProcessTerminationEvidence,
        worker_error_type: str,
    ) -> None:
        self.worker_error_type = worker_error_type
        super().__init__(message, evidence=evidence)


class SupervisedProcessControlError(SupervisedProcessError):
    """The supervisor could not prove a clean, typed worker result."""


@dataclass(frozen=True)
class _WorkerSucceeded:
    result: JsonValue


@dataclass(frozen=True)
class _WorkerFailed:
    error_type: str


@dataclass(frozen=True)
class _WorkerControlFailed:
    error_type: str


class _WorkerMessageDeadlineExpired(Exception):
    pass


class _WorkerMessageInvalid(Exception):
    pass


def run_in_supervised_process(
    worker: Callable[[], JsonValue],
    *,
    deadline_monotonic: float,
    reap_timeout_seconds: float,
    phase_label: str,
) -> JsonValue:
    """Run one picklable worker beyond Python's in-process interrupt boundary.

    A fresh ``spawn`` process and process group isolate the worker from the
    orchestrator.  Missing, malformed, or late child evidence fails closed.  At
    the deadline the entire worker process group receives ``SIGKILL`` and the
    direct worker must be reaped within ``reap_timeout_seconds``.
    """

    _validate_request(
        worker=worker,
        deadline_monotonic=deadline_monotonic,
        reap_timeout_seconds=reap_timeout_seconds,
        phase_label=phase_label,
    )
    if time.monotonic() >= deadline_monotonic:
        _raise_deadline_or_reap_failure(
            phase_label=phase_label,
            evidence=_not_started_evidence(),
        )
    context = multiprocessing.get_context("spawn")
    receiver, sender = context.Pipe(duplex=False)
    process = context.Process(
        target=_run_worker,
        args=(worker, sender, deadline_monotonic),
        daemon=False,
    )
    process_started = False
    try:
        try:
            process.start()
        except BaseException as error:
            raise SupervisedProcessControlError(
                f"{phase_label} worker could not start",
                evidence=_not_started_evidence(),
            ) from error
        process_started = True
        sender.close()
        _require_worker_pid(process)
        try:
            message = _receive_worker_message(
                receiver,
                deadline_monotonic=deadline_monotonic,
            )
        except _WorkerMessageDeadlineExpired:
            evidence = _kill_and_reap(process, reap_timeout_seconds=reap_timeout_seconds)
            _raise_deadline_or_reap_failure(phase_label=phase_label, evidence=evidence)
        except _WorkerMessageInvalid:
            evidence = _finish_process(
                process,
                deadline_monotonic=deadline_monotonic,
                reap_timeout_seconds=reap_timeout_seconds,
            )
            raise SupervisedProcessControlError(
                f"{phase_label} worker exited without typed result evidence",
                evidence=evidence,
            ) from None

        evidence = _finish_process(
            process,
            deadline_monotonic=deadline_monotonic,
            reap_timeout_seconds=reap_timeout_seconds,
        )
        if time.monotonic() >= deadline_monotonic:
            _raise_deadline_or_reap_failure(phase_label=phase_label, evidence=evidence)
        if not evidence.worker_reaped or not evidence.process_group_quiescent:
            raise SupervisedProcessControlError(
                f"{phase_label} worker process group did not become quiescent",
                evidence=evidence,
            )
        if isinstance(message, _WorkerSucceeded) and evidence.exit_code == 0:
            return message.result
        if isinstance(message, _WorkerFailed) and evidence.exit_code == 0:
            raise SupervisedProcessWorkerFailed(
                f"{phase_label} worker failed",
                evidence=evidence,
                worker_error_type=message.error_type,
            )
        if (
            isinstance(message, _WorkerControlFailed)
            and message.error_type == "ResultTooLarge"
            and evidence.exit_code == 0
        ):
            raise SupervisedProcessControlError(
                f"{phase_label} worker result exceeded the bounded IPC contract",
                evidence=evidence,
            )
        raise SupervisedProcessControlError(
            f"{phase_label} worker result evidence was invalid",
            evidence=evidence,
        )
    finally:
        receiver.close()
        if not process_started:
            sender.close()
        if process_started:
            if process.is_alive():
                worker_pid = _require_worker_pid(process)
                _kill_process_group(worker_pid)
                with suppress(OSError):
                    process.kill()
                process.join(0)
            else:
                process.join(0)
            if not process.is_alive():
                process.close()


def _run_worker(
    worker: Callable[[], JsonValue],
    sender: Connection,
    deadline_monotonic: float,
) -> None:
    try:
        try:
            os.setsid()
        except BaseException as error:
            _send_worker_message(sender, _WorkerControlFailed(type(error).__name__))
            return
        if time.monotonic() >= deadline_monotonic:
            _send_worker_message(sender, _WorkerControlFailed("DeadlineExpiredBeforeWorkerStart"))
            return
        try:
            result = worker()
        except BaseException as error:
            _send_worker_message(sender, _WorkerFailed(type(error).__name__))
            return
        _send_worker_message(sender, _WorkerSucceeded(result))
    finally:
        sender.close()


def _send_worker_message(sender: Connection, message: object) -> None:
    try:
        payload = _encode_worker_message(message)
    except BaseException as error:
        payload = _encode_worker_message(_WorkerControlFailed(type(error).__name__))
    if len(payload) > _MAX_WORKER_MESSAGE_BYTES:
        payload = _encode_worker_message(_WorkerControlFailed("ResultTooLarge"))
    frame = struct.pack("!Q", len(payload)) + payload
    remaining = memoryview(frame)
    while remaining:
        written = os.write(sender.fileno(), remaining)
        if written <= 0:
            raise OSError("worker message pipe stopped accepting bytes")
        remaining = remaining[written:]


def _receive_worker_message(
    receiver: Connection,
    *,
    deadline_monotonic: float,
) -> object:
    descriptor = receiver.fileno()
    os.set_blocking(descriptor, False)
    frame = bytearray()
    expected_payload_size: int | None = None
    with selectors.DefaultSelector() as selector:
        selector.register(descriptor, selectors.EVENT_READ)
        while True:
            remaining_seconds = deadline_monotonic - time.monotonic()
            if remaining_seconds <= 0:
                raise _WorkerMessageDeadlineExpired
            if not selector.select(remaining_seconds):
                raise _WorkerMessageDeadlineExpired
            try:
                chunk = os.read(descriptor, _READ_CHUNK_SIZE)
            except BlockingIOError:
                continue
            if not chunk:
                raise _WorkerMessageInvalid
            frame.extend(chunk)
            if expected_payload_size is None and len(frame) >= _FRAME_HEADER_SIZE:
                (expected_payload_size,) = struct.unpack("!Q", frame[:_FRAME_HEADER_SIZE])
                if expected_payload_size > _MAX_WORKER_MESSAGE_BYTES:
                    raise _WorkerMessageInvalid
            if expected_payload_size is None:
                continue
            expected_frame_size = _FRAME_HEADER_SIZE + expected_payload_size
            if len(frame) > expected_frame_size:
                raise _WorkerMessageInvalid
            if len(frame) == expected_frame_size:
                try:
                    return _decode_worker_message(bytes(frame[_FRAME_HEADER_SIZE:]))
                except BaseException as error:
                    raise _WorkerMessageInvalid from error


def _encode_worker_message(message: object) -> bytes:
    if isinstance(message, _WorkerSucceeded):
        _validate_json_value(message.result)
        envelope: dict[str, JsonValue] = {
            "schema_version": 1,
            "status": "succeeded",
            "result": message.result,
        }
    elif isinstance(message, _WorkerFailed):
        envelope = {
            "schema_version": 1,
            "status": "worker_failed",
            "error_type": message.error_type,
        }
    elif isinstance(message, _WorkerControlFailed):
        envelope = {
            "schema_version": 1,
            "status": "control_failed",
            "error_type": message.error_type,
        }
    else:
        raise TypeError("worker message must use a supported envelope")
    return json.dumps(
        envelope,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    ).encode("utf-8")


def _decode_worker_message(payload: bytes) -> object:
    decoded = json.loads(
        payload.decode("utf-8"),
        object_pairs_hook=_object_without_duplicate_keys,
        parse_constant=_reject_non_finite_number,
    )
    if not isinstance(decoded, dict) or type(decoded.get("schema_version")) is not int:
        raise ValueError("worker envelope must be a versioned object")
    if decoded["schema_version"] != 1:
        raise ValueError("worker envelope schema version is unsupported")
    status = decoded.get("status")
    if status == "succeeded" and set(decoded) == {"schema_version", "status", "result"}:
        return _WorkerSucceeded(decoded["result"])
    if status in {"worker_failed", "control_failed"} and set(decoded) == {
        "schema_version",
        "status",
        "error_type",
    }:
        error_type = decoded["error_type"]
        if not isinstance(error_type, str) or not error_type:
            raise ValueError("worker error type must be a non-empty string")
        if status == "worker_failed":
            return _WorkerFailed(error_type)
        return _WorkerControlFailed(error_type)
    raise ValueError("worker envelope has an invalid shape")


def _object_without_duplicate_keys(pairs: list[tuple[str, JsonValue]]) -> dict[str, JsonValue]:
    decoded: dict[str, JsonValue] = {}
    for key, value in pairs:
        if key in decoded:
            raise ValueError("worker envelope contains a duplicate key")
        decoded[key] = value
    return decoded


def _reject_non_finite_number(value: str) -> JsonValue:
    raise ValueError(f"worker envelope contains non-finite number {value}")


def _validate_json_value(value: object, *, depth: int = 0) -> None:
    if depth > 100:
        raise ValueError("worker result exceeds the maximum JSON nesting depth")
    if value is None or type(value) in {bool, int, str}:
        return
    if type(value) is float:
        if not isfinite(value):
            raise ValueError("worker result contains a non-finite number")
        return
    if type(value) is list:
        for item in value:
            _validate_json_value(item, depth=depth + 1)
        return
    if type(value) is dict and all(type(key) is str for key in value):
        for item in value.values():
            _validate_json_value(item, depth=depth + 1)
        return
    raise TypeError("worker result must contain only strict JSON values")


def _validate_request(
    *,
    worker: Callable[[], object],
    deadline_monotonic: float,
    reap_timeout_seconds: float,
    phase_label: str,
) -> None:
    if not callable(worker):
        raise ValueError("worker must be callable")
    for name, value in (
        ("deadline_monotonic", deadline_monotonic),
        ("reap_timeout_seconds", reap_timeout_seconds),
    ):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value):
            raise ValueError(f"{name} must be a finite number")
    if reap_timeout_seconds <= 0:
        raise ValueError("reap_timeout_seconds must be positive")
    if not isinstance(phase_label, str) or not phase_label:
        raise ValueError("phase_label must be a non-empty string")
    if not hasattr(os, "setsid") or not hasattr(os, "killpg") or not hasattr(signal, "SIGKILL"):
        raise SupervisedProcessControlError(
            f"{phase_label} requires POSIX process-group supervision",
            evidence=_not_started_evidence(),
        )


def _require_worker_pid(process: BaseProcess) -> int:
    if process.pid is None:
        raise RuntimeError("spawned worker has no process id")
    return process.pid


def _finish_process(
    process: BaseProcess,
    *,
    deadline_monotonic: float,
    reap_timeout_seconds: float,
) -> SupervisedProcessTerminationEvidence:
    remaining_seconds = deadline_monotonic - time.monotonic()
    if remaining_seconds > 0:
        process.join(remaining_seconds)
    if process.is_alive():
        return _kill_and_reap(process, reap_timeout_seconds=reap_timeout_seconds)
    process.join()
    worker_pid = _require_worker_pid(process)
    kill_requested = _kill_process_group(worker_pid)
    cleanup_deadline_monotonic = time.monotonic() + reap_timeout_seconds
    process_group_quiescent = _wait_for_process_group_quiescence(
        worker_pid,
        deadline_monotonic=cleanup_deadline_monotonic,
    )
    return _termination_evidence(
        process,
        kill_requested=kill_requested,
        process_group_quiescent=process_group_quiescent,
    )


def _kill_and_reap(
    process: BaseProcess,
    *,
    reap_timeout_seconds: float,
) -> SupervisedProcessTerminationEvidence:
    cleanup_deadline_monotonic = time.monotonic() + reap_timeout_seconds
    kill_requested = False
    worker_pid = _require_worker_pid(process)
    if process.is_alive():
        kill_requested = _kill_process_group(worker_pid)
        if not kill_requested and process.is_alive():
            try:
                process.kill()
                kill_requested = True
            except OSError:
                pass
        process.join(max(0.0, cleanup_deadline_monotonic - time.monotonic()))
    else:
        process.join()
    if not process.is_alive():
        kill_requested = _kill_process_group(worker_pid) or kill_requested
    process_group_quiescent = _wait_for_process_group_quiescence(
        worker_pid,
        deadline_monotonic=cleanup_deadline_monotonic,
    )
    return _termination_evidence(
        process,
        kill_requested=kill_requested,
        process_group_quiescent=process_group_quiescent,
    )


def _termination_evidence(
    process: BaseProcess,
    *,
    kill_requested: bool,
    process_group_quiescent: bool,
) -> SupervisedProcessTerminationEvidence:
    return SupervisedProcessTerminationEvidence(
        worker_pid=_require_worker_pid(process),
        kill_requested=kill_requested,
        worker_reaped=not process.is_alive() and process.exitcode is not None,
        process_group_quiescent=process_group_quiescent,
        exit_code=process.exitcode,
    )


def _not_started_evidence() -> SupervisedProcessTerminationEvidence:
    return SupervisedProcessTerminationEvidence(
        worker_pid=0,
        kill_requested=False,
        worker_reaped=True,
        process_group_quiescent=True,
        exit_code=None,
    )


def _raise_deadline_or_reap_failure(
    *,
    phase_label: str,
    evidence: SupervisedProcessTerminationEvidence,
) -> None:
    if not evidence.worker_reaped or not evidence.process_group_quiescent:
        raise SupervisedProcessControlError(
            f"{phase_label} worker process group did not quiesce after its deadline",
            evidence=evidence,
        )
    raise SupervisedProcessDeadlineExceeded(
        f"{phase_label} deadline expired",
        evidence=evidence,
    )


def _kill_process_group(process_group_id: int) -> bool:
    try:
        os.killpg(process_group_id, signal.SIGKILL)
    except ProcessLookupError:
        return False
    except OSError:
        return False
    return True


def _wait_for_process_group_quiescence(
    process_group_id: int,
    *,
    deadline_monotonic: float,
) -> bool:
    while True:
        try:
            os.killpg(process_group_id, 0)
        except ProcessLookupError:
            return True
        except OSError:
            # Darwin can transiently report EPERM when a group exists but only
            # contains zombies.  The signal probe is inconclusive; the exact
            # group-state observer below remains authoritative.
            pass
        remaining = deadline_monotonic - time.monotonic()
        if remaining <= 0:
            return False
        runnable_members = _process_group_has_runnable_members(
            process_group_id,
            timeout_seconds=min(0.2, remaining),
        )
        if runnable_members is False:
            return True
        remaining = deadline_monotonic - time.monotonic()
        if remaining <= 0:
            return False
        time.sleep(min(0.01, remaining))


def _process_group_has_runnable_members(
    process_group_id: int,
    *,
    timeout_seconds: float,
) -> bool | None:
    try:
        completed = subprocess.run(
            (
                "/bin/ps",
                "-o",
                "pgid=,stat=",
                "-g",
                str(process_group_id),
            ),
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_seconds,
            env={"PATH": os.environ.get("PATH", "/usr/bin:/bin")},
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if completed.returncode != 0:
        return None
    observed_states: list[str] = []
    for line in completed.stdout.splitlines():
        columns = line.split(None, 1)
        if len(columns) != 2:
            return None
        try:
            observed_group = int(columns[0])
        except ValueError:
            return None
        if observed_group != process_group_id:
            return None
        observed_states.append(columns[1])
    if not observed_states:
        return None
    return any(not state.startswith("Z") for state in observed_states)
