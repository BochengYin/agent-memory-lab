"""Small process-isolation adapter for provider lane BenchmarkRun workers."""

from __future__ import annotations

import multiprocessing
import os
import signal
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass
from math import isfinite
from multiprocessing.connection import Connection, wait
from multiprocessing.process import BaseProcess
from typing import Protocol

from agent_memory_lab.models.experiment_execution import ExperimentPauseGate, WorkerStopDisposition

_SENTINEL_REAP_GRACE_SECONDS = 1.0


class _ReservedFormalLaneWorkerCreationNotAttemptedError(RuntimeError):
    """A reserved dispatch failed before ``BaseProcess.start`` was invoked."""

    def __init__(self, original_error: Exception) -> None:
        super().__init__(
            "formal lane reserved start failed before worker creation was attempted"
        )
        self.original_error = original_error


class FormalLaneProcessWorker(Protocol):
    def __call__(self, run_id: str, pause_signal: ExperimentPauseGate) -> None:
        ...


class _ProcessSafeExperimentPauseGate:
    """One fork-shared first-winner gate for dispatch and lifecycle starts.

    The lock protects only the pause-or-start reservation decision.  Lifecycle
    I/O runs after that decision so a worker killed inside ``begin`` cannot die
    while owning the cross-process lock and permanently prevent pause publication.
    A one-shot pipe notification also wakes the parent process when it is waiting
    only on worker-exit sentinels.
    """

    def __init__(self, context) -> None:
        self._event = context.Event()
        self._lock = context.RLock()
        self._wake_reader, self._wake_writer = context.Pipe(duplex=False)

    def is_set(self) -> bool:
        return self._event.is_set()

    def set(self) -> None:
        with self._lock:
            if self._event.is_set():
                return
            self._event.set()
            self._wake_writer.send_bytes(b"\x00")

    def wait(self, timeout: float | None = None) -> bool:
        return self._event.wait(timeout)

    @property
    def wait_handle(self) -> Connection:
        return self._wake_reader

    def consume_wait_notification(self) -> None:
        if self._wake_reader.poll():
            self._wake_reader.recv_bytes()

    def close(self) -> None:
        self._wake_reader.close()
        self._wake_writer.close()

    def begin_unless_paused(self, begin: Callable[[], object]) -> tuple[bool, object | None]:
        with self._lock:
            if self._event.is_set():
                return False, None
            # This reservation is the lifecycle start's linearization point.  A
            # later pause treats the reserved operation as already active even
            # when its potentially blocking implementation has not returned yet.
        return True, begin()


@dataclass(frozen=True, eq=False)
class FormalLaneProcessHandle:
    lane_id: str
    run_id: str
    process: BaseProcess
    pause_signal: ExperimentPauseGate


class _FormalLaneWorkerCreationUncertainError(RuntimeError):
    """A process start was attempted and therefore cannot be called NotStarted."""

    def __init__(
        self,
        *,
        handle: FormalLaneProcessHandle,
        original_error: Exception,
        worker_exit_code: int | None,
        cleanup_error: Exception | None = None,
    ) -> None:
        super().__init__(
            "formal lane worker creation was attempted before start failed"
        )
        self.handle = handle
        self.original_error = original_error
        self.worker_exit_code = worker_exit_code
        self.cleanup_error = cleanup_error


class ForkedFormalLaneProcessPool:
    """Run at most one child per lane and at most two children experiment-wide.

    A fresh process owns every run's deadline signals and runtime resources. The
    parent exchanges no provider result payload: durable run records remain the only
    semantic result channel.
    """

    def __init__(
        self,
        *,
        worker: FormalLaneProcessWorker,
        max_concurrent_runs: int,
        close_timeout_seconds: int = 180,
        force_stop_timeout_seconds: float = 1.0,
    ) -> None:
        if not callable(worker):
            raise TypeError("worker must be callable")
        if type(max_concurrent_runs) is not int or not 1 <= max_concurrent_runs <= 2:
            raise ValueError("max_concurrent_runs must be one or two")
        if type(close_timeout_seconds) is not int or close_timeout_seconds <= 0:
            raise ValueError("close_timeout_seconds must be a positive integer")
        if (
            isinstance(force_stop_timeout_seconds, bool)
            or not isinstance(force_stop_timeout_seconds, (int, float))
            or not isfinite(force_stop_timeout_seconds)
            or force_stop_timeout_seconds <= 0
        ):
            raise ValueError("force_stop_timeout_seconds must be a finite positive number")
        if "fork" not in multiprocessing.get_all_start_methods():
            raise RuntimeError("formal provider lanes require fork process isolation")
        self._context = multiprocessing.get_context("fork")
        self._pause_gate = _ProcessSafeExperimentPauseGate(self._context)
        self._worker = worker
        self._max_concurrent_runs = max_concurrent_runs
        self._close_timeout_seconds = close_timeout_seconds
        self._force_stop_timeout_seconds = float(force_stop_timeout_seconds)
        self._active_by_lane: dict[str, FormalLaneProcessHandle] = {}
        self._all_handles: list[FormalLaneProcessHandle] = []
        self._pending_start_handles: list[FormalLaneProcessHandle] = []
        self._closed = False

    @property
    def pause_requested(self) -> bool:
        return self._pause_gate.is_set()

    def start(self, *, lane_id: str, run_id: str) -> FormalLaneProcessHandle | None:
        self._ensure_open()
        _require_identifier("lane_id", lane_id)
        _require_identifier("run_id", run_id)
        if lane_id in self._active_by_lane:
            raise ValueError(
                "formal benchmark execution lane already has an active BenchmarkRun"
            )
        if len(self._active_by_lane) >= self._max_concurrent_runs:
            raise ValueError(
                "formal benchmark execution has reached its manifest concurrency limit"
            )

        process_start_attempted = False

        def start_process() -> BaseProcess:
            nonlocal process_start_attempted
            # The gate reserves this BenchmarkRun start before invoking us, so
            # process creation never holds the shared cross-process pause lock.
            # If pause wins after reservation, the new child is an already-active
            # peer and observes the set gate at its first lifecycle seam.
            process = self._context.Process(
                target=_run_without_exception_payload,
                args=(self._worker, run_id, self._pause_gate),
                name=f"memorylab-formal-lane-{len(self._all_handles) + 1}",
                daemon=False,
            )
            pending_handle = FormalLaneProcessHandle(
                lane_id=lane_id,
                run_id=run_id,
                process=process,
                pause_signal=self._pause_gate,
            )
            # Own cleanup before process.start: a failed start can still leave a
            # live child even though no active handle can yet be published.
            self._pending_start_handles.append(pending_handle)
            try:
                process_start_attempted = True
                process.start()
            except BaseException as start_error:
                try:
                    worker_exit_code = _discard_failed_process_start(
                        process,
                        self._close_timeout_seconds,
                    )
                except BaseException as cleanup_error:
                    # Keep the process registered so close() can retry the same
                    # bounded stop/reap operation before returning control.
                    if not isinstance(start_error, Exception):
                        raise start_error.with_traceback(start_error.__traceback__)
                    if not isinstance(cleanup_error, Exception):
                        raise cleanup_error.with_traceback(cleanup_error.__traceback__)
                    raise _FormalLaneWorkerCreationUncertainError(
                        handle=pending_handle,
                        original_error=start_error,
                        worker_exit_code=None,
                        cleanup_error=cleanup_error,
                    ) from cleanup_error
                else:
                    self._pending_start_handles.remove(pending_handle)
                if not isinstance(start_error, Exception):
                    raise start_error.with_traceback(start_error.__traceback__)
                if worker_exit_code is None:
                    raise start_error.with_traceback(start_error.__traceback__)
                raise _FormalLaneWorkerCreationUncertainError(
                    handle=pending_handle,
                    original_error=start_error,
                    worker_exit_code=worker_exit_code,
                ) from start_error
            return process

        try:
            started, process_value = self._pause_gate.begin_unless_paused(start_process)
        except BaseException as error:
            if not isinstance(error, Exception):
                raise
            if not process_start_attempted:
                raise _ReservedFormalLaneWorkerCreationNotAttemptedError(error) from error
            raise
        if not started:
            return None
        if not isinstance(process_value, BaseProcess):
            raise RuntimeError("formal lane gate returned an invalid process")
        process = process_value
        handle = next(
            (
                pending
                for pending in self._pending_start_handles
                if pending.process is process
            ),
            None,
        )
        if handle is None:
            raise RuntimeError("formal lane process start lost its pending owner")
        self._active_by_lane[lane_id] = handle
        self._all_handles.append(handle)
        self._pending_start_handles.remove(handle)
        return handle

    def retry_uncertain_start_cleanup(
        self,
        handle: FormalLaneProcessHandle,
    ) -> int:
        """Retry bounded cleanup without losing an uncertain start's identity."""

        self._ensure_open()
        if handle not in self._pending_start_handles:
            raise ValueError("uncertain start handle is not owned by this process pool")
        worker_exit_code = _discard_failed_process_start(
            handle.process,
            self._close_timeout_seconds,
        )
        if worker_exit_code is None:
            raise RuntimeError("uncertain worker start has no reaped process exit code")
        self._pending_start_handles.remove(handle)
        return worker_exit_code

    def wait_until_ready(
        self,
        handles: tuple[FormalLaneProcessHandle, ...],
        *,
        timeout_seconds: float | None = None,
    ) -> tuple[FormalLaneProcessHandle, ...]:
        """Return exited workers, or an empty tuple when a new pause wakes the wait."""

        self._ensure_open()
        if type(handles) is not tuple or not handles:
            raise ValueError("handles must be a non-empty tuple")
        if len(handles) != len(set(handles)):
            raise ValueError("handles must be unique")
        for handle in handles:
            if self._active_by_lane.get(handle.lane_id) is not handle:
                raise ValueError("handle is not active in this process pool")
        if timeout_seconds is not None and (
            isinstance(timeout_seconds, bool)
            or not isinstance(timeout_seconds, (int, float))
            or timeout_seconds < 0
        ):
            raise ValueError("timeout_seconds must be a non-negative number or None")
        ready_objects = set(
            wait(
                (
                    *(handle.process.sentinel for handle in handles),
                    self._pause_gate.wait_handle,
                ),
                timeout_seconds,
            )
        )
        if self._pause_gate.wait_handle in ready_objects:
            self._pause_gate.consume_wait_notification()
        return tuple(handle for handle in handles if handle.process.sentinel in ready_objects)

    def request_pause(self, handle: FormalLaneProcessHandle) -> None:
        self._ensure_open()
        if self._active_by_lane.get(handle.lane_id) is not handle:
            raise ValueError("pause target is not an active lane process")
        self._pause_gate.set()

    def reap(self, handle: FormalLaneProcessHandle) -> int:
        self._ensure_open()
        if self._active_by_lane.get(handle.lane_id) is not handle:
            raise ValueError("reap target is not an active lane process")
        # A readable multiprocessing sentinel is the exit notification, but on
        # some platforms Process bookkeeping can lag that notification briefly.
        # Give join one small, bounded window to publish the exit code before
        # treating the child as an invalid ready/reap transition.
        handle.process.join(timeout=_SENTINEL_REAP_GRACE_SECONDS)
        if handle.process.is_alive():
            raise ValueError("lane process cannot be reaped before it exits")
        exit_code = handle.process.exitcode
        if exit_code is None:
            raise RuntimeError("lane process exited without an exit code")
        process_group_id = _require_process_group_id(handle.process)
        _signal_process_group_or_process(
            handle.process,
            process_group_id,
            signal.SIGKILL,
        )
        if not _wait_for_process_group_quiescence(
            process_group_id,
            deadline_monotonic=time.monotonic() + self._force_stop_timeout_seconds,
        ):
            raise RuntimeError("formal lane process group remained executable after worker exit")
        del self._active_by_lane[handle.lane_id]
        return exit_code

    def force_stop_and_reap(
        self,
        handle: FormalLaneProcessHandle,
    ) -> WorkerStopDisposition:
        """Boundedly stop one worker process group and remove its active claim."""

        self._ensure_open()
        if self._active_by_lane.get(handle.lane_id) is not handle:
            raise ValueError("force-stop target is not an active lane process")
        disposition = _force_stop_and_reap_process_group(
            handle.process,
            timeout_seconds=self._force_stop_timeout_seconds,
        )
        del self._active_by_lane[handle.lane_id]
        return disposition

    def close(self, *, graceful: bool = True) -> None:
        if self._closed:
            return
        self._pause_gate.set()
        first_failure: BaseException | None = None
        for handle in tuple(self._active_by_lane.values()):
            try:
                _stop_and_reap_process(
                    handle.process,
                    timeout_seconds=self._close_timeout_seconds,
                    graceful=graceful,
                )
            except BaseException as error:
                if first_failure is None:
                    first_failure = error
            else:
                self._active_by_lane.pop(handle.lane_id, None)
        for handle in tuple(self._pending_start_handles):
            try:
                _discard_failed_process_start(
                    handle.process,
                    self._close_timeout_seconds,
                )
            except BaseException as error:
                if first_failure is None:
                    first_failure = error
            else:
                self._pending_start_handles.remove(handle)
        for handle in self._all_handles:
            if self._active_by_lane.get(handle.lane_id) is handle:
                continue
            try:
                handle.process.close()
            except ValueError:
                pass
        if first_failure is not None:
            raise RuntimeError(
                "one or more formal lane process groups could not be stopped and reaped"
            ) from first_failure
        self._pause_gate.close()
        self._closed = True

    def _ensure_open(self) -> None:
        if self._closed:
            raise ValueError("formal lane process pool is closed")


def _run_without_exception_payload(
    worker: Callable[[str, ExperimentPauseGate], None],
    run_id: str,
    pause_signal: ExperimentPauseGate,
) -> None:
    try:
        # Every formal worker owns a session/process group so a bounded forced
        # pause can also stop gateway/helper descendants without touching peers.
        os.setsid()
        worker(run_id, pause_signal)
    except BaseException:
        # Never copy an unexpected provider exception or payload across the process
        # boundary. The parent receives only a non-zero control-plane exit status.
        raise SystemExit(70) from None


def _discard_failed_process_start(
    process: BaseProcess,
    timeout_seconds: int,
) -> int | None:
    worker_exit_code: int | None = None
    if process.pid is not None:
        _stop_and_reap_process(
            process,
            timeout_seconds=timeout_seconds,
            graceful=False,
        )
        worker_exit_code = process.exitcode
        if type(worker_exit_code) is not int:
            raise RuntimeError("reaped formal lane process has no exit code")
    # Preserve the process object (and therefore its process-group identity) when
    # stop/reap fails so the pool's final close can retry.  Closing in a finally
    # block could lose the only handle while descendants remain executable.
    try:
        process.close()
    except ValueError:
        pass
    return worker_exit_code


def _stop_and_reap_process(
    process: BaseProcess,
    *,
    timeout_seconds: int,
    graceful: bool,
) -> None:
    process_group_id = _require_process_group_id(process)
    if graceful:
        process.join(timeout=timeout_seconds)
    if process.is_alive() or not _process_group_is_quiescent_now(
        process_group_id,
        timeout_seconds=min(0.2, float(timeout_seconds)),
    ):
        _signal_process_group_or_process(process, process_group_id, signal.SIGTERM)
        terminated = _wait_for_process_and_group_quiescence(
            process,
            process_group_id=process_group_id,
            timeout_seconds=timeout_seconds,
        )
        if not terminated:
            _signal_process_group_or_process(process, process_group_id, signal.SIGKILL)
            killed = _wait_for_process_and_group_quiescence(
                process,
                process_group_id=process_group_id,
                timeout_seconds=timeout_seconds,
            )
            if not killed:
                raise RuntimeError(
                    "formal lane child process group could not be stopped and reaped"
                )
    if process.is_alive() or process.exitcode is None:
        raise RuntimeError("formal lane child could not be stopped and reaped")


def _force_stop_and_reap_process_group(
    process: BaseProcess,
    *,
    timeout_seconds: float,
) -> WorkerStopDisposition:
    process.join(timeout=0)
    process_group_id = _require_process_group_id(process)
    if not process.is_alive():
        if process.exitcode is None:
            raise RuntimeError("formal lane child exited without an exit code")
        if _process_group_is_quiescent_now(
            process_group_id,
            timeout_seconds=min(0.2, timeout_seconds),
        ):
            return WorkerStopDisposition.ALREADY_EXITED

    terminate_requested = _signal_process_group_or_process(
        process,
        process_group_id,
        signal.SIGTERM,
    )
    if _wait_for_process_and_group_quiescence(
        process,
        process_group_id=process_group_id,
        timeout_seconds=timeout_seconds,
    ):
        return (
            WorkerStopDisposition.TERMINATED
            if terminate_requested
            else WorkerStopDisposition.ALREADY_EXITED
        )

    kill_requested = _signal_process_group_or_process(
        process,
        process_group_id,
        signal.SIGKILL,
    )
    if not _wait_for_process_and_group_quiescence(
        process,
        process_group_id=process_group_id,
        timeout_seconds=timeout_seconds,
    ):
        raise RuntimeError("formal lane worker process group could not be stopped and reaped")
    if kill_requested:
        return WorkerStopDisposition.KILLED
    if terminate_requested:
        return WorkerStopDisposition.TERMINATED
    return WorkerStopDisposition.ALREADY_EXITED


def _signal_process_group_or_process(
    process: BaseProcess,
    process_group_id: int,
    requested_signal: signal.Signals,
) -> bool:
    try:
        os.killpg(process_group_id, requested_signal)
        return True
    except OSError:
        # Signal delivery is not evidence of quiescence. A missing, zombie-only,
        # or otherwise unobservable group is resolved by the bounded observer below.
        pass
    if not process.is_alive():
        return False
    if requested_signal is signal.SIGTERM:
        process.terminate()
    else:
        process.kill()
    return True


def _process_group_exists(process_group_id: int) -> bool:
    try:
        os.killpg(process_group_id, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


def _require_process_group_id(process: BaseProcess) -> int:
    process_group_id = process.pid
    if process_group_id is None:
        raise RuntimeError("formal lane child has no process group id")
    return process_group_id


def _process_group_is_quiescent_now(
    process_group_id: int,
    *,
    timeout_seconds: float,
) -> bool:
    if not _process_group_exists(process_group_id):
        return True
    return (
        _process_group_has_runnable_members(
            process_group_id,
            timeout_seconds=timeout_seconds,
        )
        is False
    )


def _wait_for_process_and_group_quiescence(
    process: BaseProcess,
    *,
    process_group_id: int,
    timeout_seconds: float,
) -> bool:
    deadline_monotonic = time.monotonic() + timeout_seconds
    process.join(max(0.0, deadline_monotonic - time.monotonic()))
    if process.is_alive() or process.exitcode is None:
        return False
    return _wait_for_process_group_quiescence(
        process_group_id,
        deadline_monotonic=deadline_monotonic,
    )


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
            # Darwin can report EPERM for a process group containing only zombies.
            # The exact bounded group-state probe below remains authoritative.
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


def _require_identifier(name: str, value: object) -> None:
    if type(value) is not str or not value or "\x00" in value:
        raise ValueError(f"{name} must be a non-empty string without NUL")
