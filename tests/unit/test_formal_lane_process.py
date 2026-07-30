from __future__ import annotations

import multiprocessing
import os
import signal
import subprocess
import sys
import threading
import time
from contextlib import suppress
from pathlib import Path
from queue import Empty

import pytest

from agent_memory_lab.experiment_orchestrator import formal_lane_process
from agent_memory_lab.experiment_orchestrator.formal_lane_process import (
    ForkedFormalLaneProcessPool,
    _FormalLaneWorkerCreationUncertainError,
    _ProcessSafeExperimentPauseGate,
    _ReservedFormalLaneWorkerCreationNotAttemptedError,
)
from agent_memory_lab.models.experiment_execution import WorkerStopDisposition


def _return_after_spawning_non_cooperative_descendant(pid_path: Path) -> None:
    source = (
        "import os,signal,sys,time; from pathlib import Path; "
        "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
        "Path(sys.argv[1]).write_text("
        "str(os.getpid()) + ':' + str(os.getpgrp()), encoding='utf-8'); "
        "time.sleep(60)"
    )
    descendant = subprocess.Popen(
        (sys.executable, "-c", source, str(pid_path)),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
    )
    deadline = time.monotonic() + 2.0
    while not pid_path.exists():
        if descendant.poll() is not None:
            raise RuntimeError("synthetic lane descendant exited before publishing its pid")
        if time.monotonic() >= deadline:
            raise RuntimeError("synthetic lane descendant did not start")
        time.sleep(0.001)


def _process_cannot_execute(process_id: int) -> bool:
    completed = subprocess.run(
        ("/bin/ps", "-o", "stat=", "-p", str(process_id)),
        check=False,
        capture_output=True,
        text=True,
    )
    if completed.returncode != 0 or not completed.stdout.strip():
        return True
    return completed.stdout.strip().startswith("Z")


def _wait_until_process_cannot_execute(process_id: int, timeout_seconds: float = 2.0) -> bool:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        if _process_cannot_execute(process_id):
            return True
        time.sleep(0.01)
    return _process_cannot_execute(process_id)


def test_two_provider_lane_workers_run_in_distinct_processes_concurrently() -> None:
    context = multiprocessing.get_context("fork")
    started = context.Queue()
    release = context.Event()

    def worker(run_id, pause_signal) -> None:
        del pause_signal
        started.put((run_id, multiprocessing.current_process().pid))
        release.wait(5)

    pool = ForkedFormalLaneProcessPool(worker=worker, max_concurrent_runs=2)
    claude = pool.start(lane_id="lane:anthropic:claude", run_id="run:claude:1")
    codex = pool.start(lane_id="lane:openai:codex", run_id="run:codex:1")
    try:
        observations = {started.get(timeout=2), started.get(timeout=2)}
        assert {item[0] for item in observations} == {"run:claude:1", "run:codex:1"}
        assert len({item[1] for item in observations}) == 2
        assert all(item[1] != multiprocessing.current_process().pid for item in observations)
        assert claude.process.is_alive()
        assert codex.process.is_alive()
        with pytest.raises(ValueError, match="already has an active"):
            pool.start(lane_id=claude.lane_id, run_id="run:claude:2")
    finally:
        release.set()
        ready = set()
        while len(ready) < 2:
            ready.update(pool.wait_until_ready(tuple({claude, codex} - ready)))
        assert ready == {claude, codex}
        pool.reap(claude)
        pool.reap(codex)
        pool.close()
        try:
            started.get_nowait()
        except Empty:
            pass


def test_process_pause_signal_is_delivered_without_starting_another_worker() -> None:
    context = multiprocessing.get_context("fork")
    started = context.Queue()
    observed_pause = context.Queue()

    def worker(run_id, pause_signal) -> None:
        started.put(run_id)
        while not pause_signal.is_set():
            pause_signal.wait(0.05)
        observed_pause.put(run_id)

    pool = ForkedFormalLaneProcessPool(worker=worker, max_concurrent_runs=2)
    handle = pool.start(lane_id="lane:openai:codex", run_id="run:codex:1")
    try:
        assert started.get(timeout=2) == handle.run_id
        pool.request_pause(handle)
        assert observed_pause.get(timeout=2) == handle.run_id
        ready = pool.wait_until_ready((handle,))
        if not ready:
            ready = pool.wait_until_ready((handle,))
        assert ready == (handle,)
        pool.reap(handle)
        assert handle.process.exitcode == 0
    finally:
        pool.close()


def test_child_pause_linearizes_before_any_later_process_start() -> None:
    context = multiprocessing.get_context("fork")
    started = context.Queue()

    def worker(run_id, pause_signal) -> None:
        started.put(run_id)
        pause_signal.set()

    pool = ForkedFormalLaneProcessPool(worker=worker, max_concurrent_runs=2)
    first = pool.start(lane_id="lane:anthropic:claude", run_id="run:claude:1")
    assert first is not None
    try:
        assert started.get(timeout=2) == first.run_id
        ready = pool.wait_until_ready((first,), timeout_seconds=2)
        if not ready:
            ready = pool.wait_until_ready((first,), timeout_seconds=2)
        assert ready == (first,)
        pool.reap(first)

        assert pool.pause_requested is True
        assert pool.start(lane_id="lane:openai:codex", run_id="run:codex:1") is None
        with pytest.raises(Empty):
            started.get(timeout=0.1)
    finally:
        pool.close()


def test_dead_lane_inside_reserved_begin_cannot_strand_pause_publication() -> None:
    """A process death after seam reservation must not orphan the gate lock."""

    context = multiprocessing.get_context("fork")
    gate = _ProcessSafeExperimentPauseGate(context)
    begin_entered = context.Event()
    pause_published = context.Event()
    pause_observed = context.Queue()

    def die_inside_begin() -> None:
        def begin() -> None:
            begin_entered.set()
            os.kill(os.getpid(), signal.SIGKILL)

        gate.begin_unless_paused(begin)

    def publish_pause() -> None:
        gate.set()
        pause_observed.put(gate.is_set())
        pause_published.set()

    lane = context.Process(target=die_inside_begin)
    publisher = context.Process(target=publish_pause)
    lane.start()
    try:
        assert begin_entered.wait(2)
        lane.join(2)
        assert lane.exitcode == -signal.SIGKILL

        publisher.start()
        assert pause_published.wait(1)
        assert pause_observed.get(timeout=1) is True
        publisher.join(1)
        assert publisher.exitcode == 0
        assert gate.is_set() is True
    finally:
        if lane.is_alive():
            lane.kill()
        lane.join(1)
        if publisher.pid is not None and publisher.is_alive():
            publisher.kill()
        if publisher.pid is not None:
            publisher.join(1)
        gate.close()


def test_wait_until_ready_has_a_bounded_empty_result() -> None:
    context = multiprocessing.get_context("fork")
    release = context.Event()

    def worker(run_id, pause_signal) -> None:
        del run_id, pause_signal
        release.wait(5)

    pool = ForkedFormalLaneProcessPool(worker=worker, max_concurrent_runs=1)
    handle = pool.start(lane_id="lane:openai:codex", run_id="run:codex:1")
    assert handle is not None
    try:
        assert pool.wait_until_ready((handle,), timeout_seconds=0.01) == ()
    finally:
        release.set()
        pool.close()


def test_child_pause_wakes_parent_wait_while_both_workers_remain_active(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    context = multiprocessing.get_context("fork")
    started = context.Queue()
    publish_pause = context.Event()
    release = context.Event()
    parent_entered_wait = threading.Event()
    wait_result: list[tuple] = []

    def worker(run_id, pause_signal) -> None:
        started.put(run_id)
        if run_id == "run:claude:1":
            assert publish_pause.wait(5)
            pause_signal.set()
        release.wait(5)

    original_wait = formal_lane_process.wait

    def observe_parent_wait(objects, timeout=None):
        parent_entered_wait.set()
        return original_wait(objects, timeout)

    monkeypatch.setattr(formal_lane_process, "wait", observe_parent_wait)
    pool = ForkedFormalLaneProcessPool(worker=worker, max_concurrent_runs=2)
    claude = pool.start(lane_id="lane:anthropic:claude", run_id="run:claude:1")
    codex = pool.start(lane_id="lane:openai:codex", run_id="run:codex:1")
    assert claude is not None
    assert codex is not None
    assert {started.get(timeout=2), started.get(timeout=2)} == {
        claude.run_id,
        codex.run_id,
    }

    waiter = threading.Thread(
        target=lambda: wait_result.append(
            pool.wait_until_ready((claude, codex), timeout_seconds=2)
        )
    )
    waiter.start()
    try:
        assert parent_entered_wait.wait(1)
        publish_pause.set()
        waiter.join(1)

        assert not waiter.is_alive()
        assert wait_result == [()]
        assert pool.pause_requested is True
        assert claude.process.is_alive()
        assert codex.process.is_alive()
    finally:
        release.set()
        waiter.join(2)
        pool.close()


def test_process_constructor_error_proves_worker_creation_was_not_attempted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def worker(run_id, pause_signal) -> None:
        del run_id, pause_signal

    pool = ForkedFormalLaneProcessPool(worker=worker, max_concurrent_runs=1)
    original_error = OSError("synthetic process constructor failure")

    def fail_process_construction(*args, **kwargs):
        del args, kwargs
        raise original_error

    monkeypatch.setattr(pool._context, "Process", fail_process_construction)
    try:
        with pytest.raises(_ReservedFormalLaneWorkerCreationNotAttemptedError) as raised:
            pool.start(lane_id="lane:openai:codex", run_id="run:codex:1")
        assert raised.value.original_error is original_error
    finally:
        pool.close()


def test_uncertain_start_keeps_original_launch_error_across_cleanup_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    context = multiprocessing.get_context("fork")
    release = context.Event()

    def worker(run_id, pause_signal) -> None:
        del run_id, pause_signal
        release.wait(5)

    pool = ForkedFormalLaneProcessPool(worker=worker, max_concurrent_runs=1)
    launch_error = OSError("synthetic post-fork launch error")
    cleanup_error = RuntimeError("synthetic initial cleanup error")
    original_start = formal_lane_process.BaseProcess.start
    original_discard = formal_lane_process._discard_failed_process_start

    def start_then_raise(self) -> None:
        original_start(self)
        raise launch_error

    discard_calls = 0

    def fail_first_cleanup(process, timeout_seconds):
        nonlocal discard_calls
        discard_calls += 1
        if discard_calls == 1:
            raise cleanup_error
        return original_discard(process, timeout_seconds)

    monkeypatch.setattr(formal_lane_process.BaseProcess, "start", start_then_raise)
    monkeypatch.setattr(
        formal_lane_process,
        "_discard_failed_process_start",
        fail_first_cleanup,
    )
    try:
        with pytest.raises(_FormalLaneWorkerCreationUncertainError) as raised:
            pool.start(lane_id="lane:openai:codex", run_id="run:codex:1")

        assert raised.value.original_error is launch_error
        assert raised.value.cleanup_error is cleanup_error
        assert raised.value.worker_exit_code is None
        release.set()
        assert isinstance(pool.retry_uncertain_start_cleanup(raised.value.handle), int)
        assert discard_calls == 2
    finally:
        release.set()
        pool.close()


@pytest.mark.parametrize("invalid_timeout", (float("nan"), float("inf")))
def test_force_stop_timeout_requires_a_finite_bound(invalid_timeout: float) -> None:
    def worker(run_id, pause_signal) -> None:
        del run_id, pause_signal

    with pytest.raises(ValueError, match="finite positive"):
        ForkedFormalLaneProcessPool(
            worker=worker,
            max_concurrent_runs=1,
            force_stop_timeout_seconds=invalid_timeout,
        )


def test_ready_sentinel_reap_tolerates_transient_process_bookkeeping_lag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def worker(run_id, pause_signal) -> None:
        del run_id, pause_signal

    pool = ForkedFormalLaneProcessPool(worker=worker, max_concurrent_runs=1)
    handle = pool.start(lane_id="lane:openai:codex", run_id="run:codex:1")
    assert handle is not None
    assert pool.wait_until_ready((handle,), timeout_seconds=2) == (handle,)
    original_join = handle.process.join
    original_is_alive = handle.process.is_alive
    positive_join_observed = False

    def lagging_join(timeout=None) -> None:
        nonlocal positive_join_observed
        positive_join_observed = timeout is not None and timeout > 0
        original_join(timeout)

    def lagging_is_alive() -> bool:
        if not positive_join_observed:
            return True
        return original_is_alive()

    monkeypatch.setattr(handle.process, "join", lagging_join)
    monkeypatch.setattr(handle.process, "is_alive", lagging_is_alive)
    try:
        assert pool.reap(handle) == 0
        assert positive_join_observed is True
    finally:
        pool.close()


def test_reap_stops_process_group_descendant_after_lane_leader_exits(tmp_path: Path) -> None:
    descendant_pid_path = tmp_path / "reap-descendant.pid"

    def worker(run_id, pause_signal) -> None:
        del run_id, pause_signal
        _return_after_spawning_non_cooperative_descendant(descendant_pid_path)

    pool = ForkedFormalLaneProcessPool(
        worker=worker,
        max_concurrent_runs=1,
        force_stop_timeout_seconds=1.0,
    )
    handle = pool.start(lane_id="lane:openai:codex", run_id="run:codex:1")
    assert handle is not None
    descendant_pid: int | None = None
    try:
        assert pool.wait_until_ready((handle,), timeout_seconds=2) == (handle,)
        descendant_pid_text, descendant_group_text = descendant_pid_path.read_text(
            encoding="utf-8"
        ).split(":")
        descendant_pid = int(descendant_pid_text)
        assert int(descendant_group_text) == handle.process.pid

        assert pool.reap(handle) == 0
        assert _wait_until_process_cannot_execute(descendant_pid)
    finally:
        if descendant_pid is not None:
            with suppress(ProcessLookupError):
                os.kill(descendant_pid, signal.SIGKILL)
        pool.close()


def test_close_stops_process_group_descendant_after_lane_leader_exits(tmp_path: Path) -> None:
    descendant_pid_path = tmp_path / "close-descendant.pid"

    def worker(run_id, pause_signal) -> None:
        del run_id, pause_signal
        _return_after_spawning_non_cooperative_descendant(descendant_pid_path)

    pool = ForkedFormalLaneProcessPool(
        worker=worker,
        max_concurrent_runs=1,
        close_timeout_seconds=1,
    )
    handle = pool.start(lane_id="lane:openai:codex", run_id="run:codex:1")
    assert handle is not None
    descendant_pid: int | None = None
    try:
        assert pool.wait_until_ready((handle,), timeout_seconds=2) == (handle,)
        descendant_pid_text, descendant_group_text = descendant_pid_path.read_text(
            encoding="utf-8"
        ).split(":")
        descendant_pid = int(descendant_pid_text)
        assert int(descendant_group_text) == handle.process.pid

        pool.close()

        assert _wait_until_process_cannot_execute(descendant_pid)
    finally:
        if descendant_pid is not None:
            with suppress(ProcessLookupError):
                os.kill(descendant_pid, signal.SIGKILL)
        pool.close()


def test_close_kills_and_reaps_a_worker_that_ignores_terminate() -> None:
    context = multiprocessing.get_context("fork")
    started = context.Event()

    def worker(run_id, pause_signal) -> None:
        del run_id, pause_signal
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        started.set()
        while True:
            time.sleep(0.05)

    pool = ForkedFormalLaneProcessPool(
        worker=worker,
        max_concurrent_runs=1,
        close_timeout_seconds=1,
    )
    handle = pool.start(lane_id="lane:openai:codex", run_id="run:codex:1")
    assert handle is not None
    assert started.wait(2)
    pid = handle.process.pid
    assert pid is not None

    pool.close()

    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


def test_force_stop_kills_and_reaps_non_cooperative_worker() -> None:
    context = multiprocessing.get_context("fork")
    started = context.Event()

    def worker(run_id, pause_signal) -> None:
        del run_id, pause_signal
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        started.set()
        while True:
            time.sleep(0.05)

    pool = ForkedFormalLaneProcessPool(
        worker=worker,
        max_concurrent_runs=1,
        force_stop_timeout_seconds=0.1,
    )
    handle = pool.start(lane_id="lane:openai:codex", run_id="run:codex:1")
    assert handle is not None
    assert started.wait(2)
    pid = handle.process.pid
    assert pid is not None

    try:
        disposition = pool.force_stop_and_reap(handle)
        assert disposition is WorkerStopDisposition.KILLED
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)
    finally:
        pool.close()


def test_force_stop_reports_worker_that_exited_at_deadline_edge() -> None:
    def worker(run_id, pause_signal) -> None:
        del run_id, pause_signal

    pool = ForkedFormalLaneProcessPool(worker=worker, max_concurrent_runs=1)
    handle = pool.start(lane_id="lane:openai:codex", run_id="run:codex:1")
    assert handle is not None
    assert pool.wait_until_ready((handle,), timeout_seconds=2) == (handle,)
    try:
        assert (
            pool.force_stop_and_reap(handle)
            is WorkerStopDisposition.ALREADY_EXITED
        )
    finally:
        pool.close()


def test_force_stop_kills_descendant_when_lane_leader_already_exited(
    tmp_path: Path,
) -> None:
    descendant_pid_path = tmp_path / "force-stop-descendant.pid"

    def worker(run_id, pause_signal) -> None:
        del run_id, pause_signal
        _return_after_spawning_non_cooperative_descendant(descendant_pid_path)

    pool = ForkedFormalLaneProcessPool(
        worker=worker,
        max_concurrent_runs=1,
        force_stop_timeout_seconds=1.0,
    )
    handle = pool.start(lane_id="lane:openai:codex", run_id="run:codex:1")
    assert handle is not None
    descendant_pid: int | None = None
    try:
        assert pool.wait_until_ready((handle,), timeout_seconds=2) == (handle,)
        descendant_pid_text, descendant_group_text = descendant_pid_path.read_text(
            encoding="utf-8"
        ).split(":")
        descendant_pid = int(descendant_pid_text)
        assert int(descendant_group_text) == handle.process.pid

        assert pool.force_stop_and_reap(handle) is WorkerStopDisposition.KILLED
        assert _wait_until_process_cannot_execute(descendant_pid)
    finally:
        if descendant_pid is not None:
            with suppress(ProcessLookupError):
                os.kill(descendant_pid, signal.SIGKILL)
        pool.close()
