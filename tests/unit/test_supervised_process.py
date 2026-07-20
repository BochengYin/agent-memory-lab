from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from contextlib import suppress
from functools import partial
from pathlib import Path

import pytest

from agent_memory_lab.execution import supervised_process
from agent_memory_lab.execution.supervised_process import (
    SupervisedProcessControlError,
    SupervisedProcessDeadlineExceeded,
    SupervisedProcessWorkerFailed,
    _decode_worker_message,
    run_in_supervised_process,
)


class _SyntheticWorkerInterrupt(BaseException):
    pass


def _catch_base_exception_forever(pid_path: Path) -> None:
    def interrupt_worker(signum, frame) -> None:
        del signum, frame
        raise _SyntheticWorkerInterrupt

    signal.signal(signal.SIGALRM, interrupt_worker)
    signal.setitimer(signal.ITIMER_REAL, 0.01, 0.01)
    pid_path.write_text(str(os.getpid()), encoding="utf-8")
    while True:
        try:
            time.sleep(60)
        except BaseException:
            continue


def _return_synthetic_result() -> dict[str, str]:
    return {"status": "completed"}


def _return_oversized_result() -> str:
    return "x" * (2 * 1024 * 1024)


def _write_side_effect(path: Path) -> str:
    path.write_text("worker executed", encoding="utf-8")
    return "completed"


def _raise_sensitive_worker_error() -> None:
    raise RuntimeError("worker-sensitive-message-must-not-cross-boundary")


def _return_mapping_with_non_string_key() -> dict[object, str]:
    return {1: "must-not-be-coerced"}


def _exit_without_result() -> None:
    os._exit(23)


def _return_after_spawning_descendant(descendant_pid_path: Path) -> str:
    source = (
        "import os,sys,time; from pathlib import Path; "
        "Path(sys.argv[1]).write_text(str(os.getpid()), encoding='utf-8'); "
        "time.sleep(60)"
    )
    subprocess.Popen(
        (sys.executable, "-c", source, str(descendant_pid_path)),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    deadline = time.monotonic() + 1.0
    while not descendant_pid_path.exists():
        if time.monotonic() >= deadline:
            raise RuntimeError("synthetic descendant did not start")
        time.sleep(0.001)
    return "completed"


def test_deadline_kills_and_reaps_worker_that_catches_base_exception(tmp_path: Path) -> None:
    pid_path = tmp_path / "worker.pid"
    started_at = time.monotonic()

    with pytest.raises(SupervisedProcessDeadlineExceeded) as raised:
        run_in_supervised_process(
            partial(_catch_base_exception_forever, pid_path),
            deadline_monotonic=started_at + 0.5,
            reap_timeout_seconds=1.0,
            phase_label="synthetic provider control loop",
        )

    elapsed_seconds = time.monotonic() - started_at
    evidence = raised.value.evidence
    assert elapsed_seconds < 1.5
    assert evidence.worker_pid == int(pid_path.read_text(encoding="utf-8"))
    assert evidence.kill_requested
    assert evidence.worker_reaped
    assert evidence.exit_code is not None
    with pytest.raises(ProcessLookupError):
        os.kill(evidence.worker_pid, 0)


def test_past_deadline_does_not_start_worker_or_allow_side_effect(tmp_path: Path) -> None:
    side_effect_path = tmp_path / "side-effect.txt"

    with pytest.raises(SupervisedProcessDeadlineExceeded) as raised:
        run_in_supervised_process(
            partial(_write_side_effect, side_effect_path),
            deadline_monotonic=time.monotonic() - 1.0,
            reap_timeout_seconds=1.0,
            phase_label="synthetic provider control loop",
        )

    assert raised.value.evidence.worker_pid == 0
    assert not side_effect_path.exists()


def test_child_entry_deadline_guard_blocks_worker_after_parent_admission() -> None:
    deadline_monotonic = 50.0
    clock = [deadline_monotonic - 0.001]
    side_effects: list[str] = []
    messages: list[object] = []

    class RecordingSender:
        def __init__(self) -> None:
            self.closed = False

        def close(self) -> None:
            self.closed = True

    sender = RecordingSender()

    def worker() -> str:
        side_effects.append("worker executed")
        return "completed"

    def record_message(observed_sender: object, message: object) -> None:
        assert observed_sender is sender
        messages.append(message)

    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setattr(supervised_process.os, "setsid", lambda: None)
        monkeypatch.setattr(supervised_process.time, "monotonic", lambda: clock[0])
        monkeypatch.setattr(
            supervised_process,
            "_send_worker_message",
            record_message,
        )

        assert supervised_process.time.monotonic() < deadline_monotonic
        clock[0] = deadline_monotonic
        supervised_process._run_worker(
            worker,
            sender,  # type: ignore[arg-type]
            deadline_monotonic,
        )

    assert side_effects == []
    assert len(messages) == 1
    assert isinstance(messages[0], supervised_process._WorkerControlFailed)
    assert messages[0].error_type == "DeadlineExpiredBeforeWorkerStart"
    assert sender.closed


def test_completed_worker_returns_its_typed_result_after_reaping() -> None:
    result = run_in_supervised_process(
        _return_synthetic_result,
        deadline_monotonic=time.monotonic() + 2.0,
        reap_timeout_seconds=1.0,
        phase_label="synthetic provider control loop",
    )

    assert result == {"status": "completed"}


def test_oversized_worker_result_fails_closed_within_the_host_deadline() -> None:
    started_at = time.monotonic()

    with pytest.raises(SupervisedProcessControlError, match="result exceeded"):
        run_in_supervised_process(
            _return_oversized_result,
            deadline_monotonic=started_at + 1.0,
            reap_timeout_seconds=1.0,
            phase_label="synthetic provider control loop",
        )

    assert time.monotonic() - started_at < 1.0


def test_worker_exception_is_typed_without_exposing_its_message() -> None:
    with pytest.raises(SupervisedProcessWorkerFailed) as raised:
        run_in_supervised_process(
            _raise_sensitive_worker_error,
            deadline_monotonic=time.monotonic() + 2.0,
            reap_timeout_seconds=1.0,
            phase_label="synthetic provider control loop",
        )

    assert raised.value.worker_error_type == "RuntimeError"
    assert raised.value.evidence.worker_reaped
    assert "worker-sensitive-message-must-not-cross-boundary" not in repr(raised.value)


def test_worker_result_rejects_values_json_would_silently_coerce() -> None:
    with pytest.raises(SupervisedProcessControlError, match="result evidence was invalid"):
        run_in_supervised_process(
            _return_mapping_with_non_string_key,  # type: ignore[arg-type]
            deadline_monotonic=time.monotonic() + 2.0,
            reap_timeout_seconds=1.0,
            phase_label="synthetic provider control loop",
        )


def test_worker_exit_without_typed_result_fails_closed() -> None:
    with pytest.raises(SupervisedProcessControlError) as raised:
        run_in_supervised_process(
            _exit_without_result,
            deadline_monotonic=time.monotonic() + 2.0,
            reap_timeout_seconds=1.0,
            phase_label="synthetic provider control loop",
        )

    assert raised.value.evidence.worker_reaped
    assert raised.value.evidence.exit_code == 23


def test_child_controlled_pickle_payload_is_never_deserialized(tmp_path: Path) -> None:
    side_effect_path = tmp_path / "deserialized.txt"
    malicious_pickle = b"cos\nsystem\n(S'touch " + str(side_effect_path).encode("utf-8") + b"'\ntR."

    with pytest.raises((UnicodeDecodeError, ValueError)):
        _decode_worker_message(malicious_pickle)

    assert not side_effect_path.exists()


def test_completed_worker_cannot_leave_a_host_descendant(tmp_path: Path) -> None:
    descendant_pid_path = tmp_path / "descendant.pid"

    result = run_in_supervised_process(
        partial(_return_after_spawning_descendant, descendant_pid_path),
        deadline_monotonic=time.monotonic() + 2.0,
        reap_timeout_seconds=1.0,
        phase_label="synthetic provider control loop",
    )

    descendant_pid = int(descendant_pid_path.read_text(encoding="utf-8"))
    try:
        assert result == "completed"
        assert _process_cannot_execute(descendant_pid)
    finally:
        with suppress(ProcessLookupError):
            os.kill(descendant_pid, signal.SIGKILL)


def _process_cannot_execute(process_id: int) -> bool:
    completed = subprocess.run(
        ("ps", "-o", "stat=", "-p", str(process_id)),
        check=False,
        capture_output=True,
        text=True,
    )
    if completed.returncode != 0 or not completed.stdout.strip():
        return True
    return completed.stdout.strip().startswith("Z")


def test_process_group_quiescence_retries_one_inconclusive_ps_probe(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = [100.0]
    probe_results = iter((None, False))
    probe_timeouts: list[float] = []

    def probe(process_group_id: int, *, timeout_seconds: float) -> bool | None:
        assert process_group_id == 731
        probe_timeouts.append(timeout_seconds)
        clock[0] += timeout_seconds
        return next(probe_results)

    monkeypatch.setattr(supervised_process.os, "killpg", lambda *_: None)
    monkeypatch.setattr(supervised_process.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(
        supervised_process.time,
        "sleep",
        lambda seconds: clock.__setitem__(0, clock[0] + seconds),
    )
    monkeypatch.setattr(
        supervised_process,
        "_process_group_has_runnable_members",
        probe,
    )

    assert supervised_process._wait_for_process_group_quiescence(
        731,
        deadline_monotonic=101.0,
    )
    assert probe_timeouts == [pytest.approx(0.2), pytest.approx(0.2)]
    assert clock[0] < 101.0


def test_process_group_quiescence_probes_after_transient_killpg_permission_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    probe_calls: list[tuple[int, float]] = []

    def deny_signal_zero(*_args) -> None:
        raise PermissionError("synthetic Darwin zombie-only process group")

    def probe(process_group_id: int, *, timeout_seconds: float) -> bool:
        probe_calls.append((process_group_id, timeout_seconds))
        return False

    monkeypatch.setattr(supervised_process.os, "killpg", deny_signal_zero)
    monkeypatch.setattr(supervised_process, "_process_group_has_runnable_members", probe)

    assert supervised_process._wait_for_process_group_quiescence(
        731,
        deadline_monotonic=time.monotonic() + 1.0,
    )
    assert probe_calls == [(731, pytest.approx(0.2))]


@pytest.mark.parametrize("probe_result", (True, None))
def test_killpg_permission_error_remains_fail_closed_without_positive_probe(
    monkeypatch: pytest.MonkeyPatch,
    probe_result: bool | None,
) -> None:
    clock = [100.0]
    probe_timeouts: list[float] = []

    def deny_signal_zero(*_args) -> None:
        raise PermissionError("synthetic Darwin zombie-only process group")

    def probe(process_group_id: int, *, timeout_seconds: float) -> bool | None:
        assert process_group_id == 731
        probe_timeouts.append(timeout_seconds)
        clock[0] += timeout_seconds
        return probe_result

    monkeypatch.setattr(supervised_process.os, "killpg", deny_signal_zero)
    monkeypatch.setattr(supervised_process.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(
        supervised_process.time,
        "sleep",
        lambda seconds: clock.__setitem__(0, clock[0] + seconds),
    )
    monkeypatch.setattr(supervised_process, "_process_group_has_runnable_members", probe)

    assert not supervised_process._wait_for_process_group_quiescence(
        731,
        deadline_monotonic=100.41,
    )
    assert probe_timeouts
    assert all(0 < timeout <= 0.2 for timeout in probe_timeouts)
    assert clock[0] >= 100.41


def test_process_group_probe_queries_only_the_exact_group_and_fails_closed_on_drift(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    commands: list[tuple[str, ...]] = []
    outputs = iter(("731 Z\n", "732 Z\n"))

    def run(arguments, **kwargs):
        commands.append(tuple(arguments))
        assert kwargs["timeout"] == pytest.approx(0.2)
        return subprocess.CompletedProcess(
            arguments,
            0,
            stdout=next(outputs),
            stderr="",
        )

    monkeypatch.setattr(supervised_process.subprocess, "run", run)

    assert (
        supervised_process._process_group_has_runnable_members(
            731,
            timeout_seconds=0.2,
        )
        is False
    )
    assert (
        supervised_process._process_group_has_runnable_members(
            731,
            timeout_seconds=0.2,
        )
        is None
    )
    assert commands == [
        ("/bin/ps", "-o", "pgid=,stat=", "-g", "731"),
        ("/bin/ps", "-o", "pgid=,stat=", "-g", "731"),
    ]


@pytest.mark.parametrize(
    ("mode", "expected"),
    (
        ("nonzero", None),
        ("empty", None),
        ("malformed", None),
        ("timeout", None),
        ("oserror", None),
        ("runnable", True),
    ),
)
def test_process_group_probe_fails_closed_when_exact_state_is_unobservable(
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
    expected: bool | None,
) -> None:
    def run(arguments, **kwargs):
        if mode == "timeout":
            raise subprocess.TimeoutExpired(arguments, kwargs["timeout"])
        if mode == "oserror":
            raise OSError("synthetic ps failure")
        if mode == "nonzero":
            return subprocess.CompletedProcess(arguments, 1, stdout="", stderr="")
        stdout = {
            "empty": "",
            "malformed": "not-a-process-record\n",
            "runnable": "731 S\n",
        }[mode]
        return subprocess.CompletedProcess(arguments, 0, stdout=stdout, stderr="")

    monkeypatch.setattr(supervised_process.subprocess, "run", run)

    assert (
        supervised_process._process_group_has_runnable_members(
            731,
            timeout_seconds=0.2,
        )
        is expected
    )


def test_deadline_cleanup_shares_one_absolute_budget_and_finally_does_not_rewait(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = [100.0]

    class Endpoint:
        def __init__(self) -> None:
            self.closed = False

        def close(self) -> None:
            self.closed = True

    class Process:
        pid = 731

        def __init__(self) -> None:
            self.exitcode: int | None = None
            self.alive = True
            self.closed = False
            self.join_timeouts: list[float | None] = []

        def start(self) -> None:
            return None

        def is_alive(self) -> bool:
            return self.alive

        def kill(self) -> None:
            self.alive = False
            self.exitcode = -signal.SIGKILL

        def join(self, timeout: float | None = None) -> None:
            self.join_timeouts.append(timeout)
            if timeout is not None and timeout > 0:
                clock[0] += min(timeout, 0.75)
                self.alive = False
                self.exitcode = -signal.SIGKILL

        def close(self) -> None:
            self.closed = True

    receiver = Endpoint()
    sender = Endpoint()
    process = Process()

    class Context:
        def Pipe(self, *, duplex: bool) -> tuple[Endpoint, Endpoint]:
            assert not duplex
            return receiver, sender

        def Process(self, **_: object) -> Process:
            return process

    cleanup_deadlines: list[float] = []
    kill_requests: list[int] = []

    def message_deadline(*_: object, **__: object) -> object:
        raise supervised_process._WorkerMessageDeadlineExpired

    def kill_process_group(process_group_id: int) -> bool:
        kill_requests.append(process_group_id)
        return True

    def wait_for_group(
        process_group_id: int,
        *,
        deadline_monotonic: float,
    ) -> bool:
        assert process_group_id == process.pid
        cleanup_deadlines.append(deadline_monotonic)
        assert deadline_monotonic - clock[0] == pytest.approx(0.25)
        return True

    monkeypatch.setattr(supervised_process.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(
        supervised_process.multiprocessing,
        "get_context",
        lambda _: Context(),
    )
    monkeypatch.setattr(supervised_process, "_receive_worker_message", message_deadline)
    monkeypatch.setattr(supervised_process, "_kill_process_group", kill_process_group)
    monkeypatch.setattr(
        supervised_process,
        "_wait_for_process_group_quiescence",
        wait_for_group,
    )

    with pytest.raises(SupervisedProcessDeadlineExceeded):
        run_in_supervised_process(
            _return_synthetic_result,
            deadline_monotonic=200.0,
            reap_timeout_seconds=1.0,
            phase_label="synthetic provider control loop",
        )

    assert cleanup_deadlines == [101.0]
    assert process.join_timeouts == [pytest.approx(1.0), 0]
    assert kill_requests == [process.pid, process.pid]
    assert receiver.closed
    assert sender.closed
    assert process.closed
