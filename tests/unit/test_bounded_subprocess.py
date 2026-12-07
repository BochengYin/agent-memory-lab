from __future__ import annotations

import hashlib
import sys
import time

import pytest

from agent_memory_lab.execution import bounded_subprocess
from agent_memory_lab.execution.bounded_subprocess import (
    BoundedSubprocessEvidenceUnproven,
    BoundedSubprocessOutputLimitExceeded,
    BoundedSubprocessOutputStream,
    BoundedSubprocessTimeoutExpired,
    run_bounded_subprocess,
)
from agent_memory_lab.execution.host_deadline import HostDeadlineExpired
from agent_memory_lab.execution.agent_session_trace import (
    AgentSessionEventKind,
    AgentSessionJsonlProjector,
    AgentSessionProtocol,
)


def test_completed_process_records_exact_stream_evidence() -> None:
    result = run_bounded_subprocess(
        (
            sys.executable,
            "-c",
            "import os; os.write(1, b'hello'); os.write(2, b'warning')",
        ),
        timeout_seconds=2.0,
        termination_timeout_seconds=1.0,
        output_limit_bytes=64,
    )

    assert result.returncode == 0
    assert result.stdout == "hello"
    assert result.stderr == "warning"
    assert result.output_evidence.stdout.observed_bytes == 5
    assert result.output_evidence.stdout.captured_bytes == 5
    assert result.output_evidence.stdout.observed_sha256 == hashlib.sha256(b"hello").hexdigest()
    assert not result.output_evidence.stdout.truncated
    assert result.output_evidence.stderr.observed_bytes == 7
    assert result.output_evidence.stderr.captured_bytes == 7
    assert result.output_evidence.stderr.observed_sha256 == hashlib.sha256(b"warning").hexdigest()
    assert not result.output_evidence.stderr.truncated
    assert not result.output_evidence.output_limit_exceeded
    assert not result.output_evidence.termination_requested
    assert result.output_evidence.process_reaped
    assert result.output_evidence.streams_drained
    assert result.output_evidence.process_group_quiescent


def test_completed_process_reports_payload_free_stream_activity() -> None:
    observations: list[None] = []
    streams: list[BoundedSubprocessOutputStream] = []

    result = run_bounded_subprocess(
        (
            sys.executable,
            "-c",
            "import os; os.write(1, b'private-output'); os.write(2, b'private-error')",
        ),
        timeout_seconds=2.0,
        termination_timeout_seconds=1.0,
        output_limit_bytes=64,
        output_observer=lambda: observations.append(None),
        output_stream_observer=streams.append,
    )

    assert result.returncode == 0
    assert observations
    assert all(item is None for item in observations)
    assert sorted(stream.value for stream in streams) == ["stderr", "stdout"]


def test_silent_running_process_reports_payload_free_health_activity() -> None:
    observations: list[None] = []

    result = run_bounded_subprocess(
        (
            sys.executable,
            "-c",
            "import time; time.sleep(0.12)",
        ),
        timeout_seconds=2.0,
        termination_timeout_seconds=1.0,
        output_limit_bytes=64,
        process_running_observer=lambda: observations.append(None),
        process_running_observation_interval_seconds=0.02,
    )

    assert result.returncode == 0
    assert len(observations) >= 2
    assert all(item is None for item in observations)


def test_completed_process_streams_stdout_only_to_exact_safe_session_projector() -> None:
    canary = "PRIVATE_SESSION_PAYLOAD_MUST_NOT_CROSS"
    observations: list[AgentSessionEventKind] = []
    projector = AgentSessionJsonlProjector(
        protocol=AgentSessionProtocol.CODEX_JSONL,
        observer=lambda event: observations.append(event.kind),
    )

    result = run_bounded_subprocess(
        (
            sys.executable,
            "-c",
            (
                "import json,sys;"
                f"print(json.dumps({{'type':'thread.started','thread_id':{canary!r}}}));"
                f"sys.stderr.write({canary!r})"
            ),
        ),
        timeout_seconds=2.0,
        termination_timeout_seconds=1.0,
        output_limit_bytes=4_096,
        session_projector=projector,
    )
    projector.finish()

    assert result.returncode == 0
    assert observations == [AgentSessionEventKind.SESSION_INITIALIZED]
    assert canary not in repr(observations)


def test_completed_process_receives_only_bounded_immutable_stdin() -> None:
    result = run_bounded_subprocess(
        (
            sys.executable,
            "-c",
            "import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())",
        ),
        timeout_seconds=2.0,
        termination_timeout_seconds=1.0,
        input_bytes=b'{"hook_event_name":"SessionStart"}\n',
        input_limit_bytes=64,
        output_limit_bytes=64,
    )

    assert result.returncode == 0
    assert result.stdout == '{"hook_event_name":"SessionStart"}\n'
    assert result.stderr == ""


def test_oversize_stdin_is_rejected_before_a_process_starts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started = False

    def unexpected_popen(*args: object, **kwargs: object) -> object:
        nonlocal started
        started = True
        raise AssertionError("process must not start")

    monkeypatch.setattr(bounded_subprocess.subprocess, "Popen", unexpected_popen)

    with pytest.raises(ValueError, match="input_bytes exceeds"):
        run_bounded_subprocess(
            (sys.executable, "-c", "pass"),
            timeout_seconds=2.0,
            termination_timeout_seconds=1.0,
            input_bytes=b"too large",
            input_limit_bytes=4,
            output_limit_bytes=64,
        )

    assert started is False


def test_output_limit_terminates_and_reaps_process_with_bounded_capture() -> None:
    output_limit_bytes = 4_096
    started = time.monotonic()

    with pytest.raises(BoundedSubprocessOutputLimitExceeded) as raised:
        run_bounded_subprocess(
            (
                sys.executable,
                "-c",
                "import os\nwhile True: os.write(1, b'x' * 65536)",
            ),
            timeout_seconds=5.0,
            termination_timeout_seconds=1.0,
            output_limit_bytes=output_limit_bytes,
        )

    assert time.monotonic() - started < 2.0
    error = raised.value
    evidence = error.output_evidence
    assert len(error.stdout.encode("utf-8")) == output_limit_bytes
    assert error.stderr == ""
    assert evidence.output_limit_exceeded
    assert evidence.termination_requested
    assert evidence.process_reaped
    assert evidence.streams_drained
    assert evidence.process_group_quiescent
    assert evidence.stdout.observed_bytes >= output_limit_bytes + 1
    assert evidence.stdout.captured_bytes == output_limit_bytes
    assert (
        evidence.stdout.observed_sha256
        == hashlib.sha256(b"x" * evidence.stdout.observed_bytes).hexdigest()
    )
    assert evidence.stdout.truncated
    assert not evidence.stderr.truncated


def test_closed_streams_do_not_bypass_the_process_deadline() -> None:
    started = time.monotonic()

    with pytest.raises(BoundedSubprocessTimeoutExpired) as raised:
        run_bounded_subprocess(
            (
                sys.executable,
                "-c",
                "import os, time; os.close(1); os.close(2); time.sleep(10)",
            ),
            timeout_seconds=0.1,
            termination_timeout_seconds=1.0,
            output_limit_bytes=4_096,
        )

    assert time.monotonic() - started < 2.0
    assert raised.value.output_evidence.termination_requested
    assert raised.value.output_evidence.process_reaped
    assert raised.value.output_evidence.streams_drained
    assert raised.value.output_evidence.process_group_quiescent


def test_absolute_deadline_is_not_restarted_after_popen(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = [100.0]
    real_popen = bounded_subprocess.subprocess.Popen

    def advance_clock_after_start(*arguments: object, **options: object):
        process = real_popen(*arguments, **options)
        clock[0] = 200.5
        return process

    monkeypatch.setattr(bounded_subprocess.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(bounded_subprocess.subprocess, "Popen", advance_clock_after_start)

    with pytest.raises(BoundedSubprocessTimeoutExpired) as raised:
        run_bounded_subprocess(
            (sys.executable, "-c", "print('fixed-but-too-late')"),
            timeout_seconds=500.0,
            absolute_deadline_monotonic=200.0,
            termination_timeout_seconds=1.0,
            output_limit_bytes=4_096,
        )

    assert raised.value.output_evidence.lifecycle_proven


def test_relative_timeout_remains_a_ceiling_when_absolute_deadline_is_later(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = [100.0]
    real_popen = bounded_subprocess.subprocess.Popen

    def advance_clock_after_start(*arguments: object, **options: object):
        process = real_popen(*arguments, **options)
        clock[0] = 110.5
        return process

    monkeypatch.setattr(bounded_subprocess.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(bounded_subprocess.subprocess, "Popen", advance_clock_after_start)

    with pytest.raises(BoundedSubprocessTimeoutExpired) as raised:
        run_bounded_subprocess(
            (sys.executable, "-c", "print('child-ceiling-expired')"),
            timeout_seconds=10.0,
            absolute_deadline_monotonic=200.0,
            termination_timeout_seconds=1.0,
            output_limit_bytes=4_096,
        )

    assert raised.value.output_evidence.lifecycle_proven


def test_success_validation_cannot_cross_the_fixed_process_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = [100.0]
    real_group_check = bounded_subprocess._process_group_is_quiescent

    def expire_after_group_check(process_group_id: int) -> bool:
        result = real_group_check(process_group_id)
        clock[0] = 111.0
        return result

    monkeypatch.setattr(bounded_subprocess.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(
        bounded_subprocess,
        "_process_group_is_quiescent",
        expire_after_group_check,
    )

    with pytest.raises(BoundedSubprocessTimeoutExpired) as raised:
        run_bounded_subprocess(
            (sys.executable, "-c", "pass"),
            timeout_seconds=10.0,
            absolute_deadline_monotonic=200.0,
            termination_timeout_seconds=1.0,
            output_limit_bytes=4_096,
        )

    assert raised.value.output_evidence.lifecycle_proven


def test_timeout_kills_and_proves_quiescence_for_the_whole_process_group() -> None:
    with pytest.raises(BoundedSubprocessTimeoutExpired) as raised:
        run_bounded_subprocess(
            (
                sys.executable,
                "-c",
                (
                    "import os, time\n"
                    "if os.fork() == 0:\n"
                    " os.close(1); os.close(2); time.sleep(10)\n"
                    "os.close(1); os.close(2); time.sleep(10)"
                ),
            ),
            timeout_seconds=0.1,
            termination_timeout_seconds=1.0,
            output_limit_bytes=4_096,
        )

    evidence = raised.value.output_evidence
    assert evidence.process_reaped
    assert evidence.streams_drained
    assert evidence.process_group_quiescent
    assert evidence.lifecycle_proven


def test_host_deadline_interrupt_still_returns_proven_timeout_evidence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original_wait = bounded_subprocess.subprocess.Popen.wait
    wait_calls = 0

    def interrupt_first_wait(process: object, timeout: float | None = None) -> int:
        nonlocal wait_calls
        wait_calls += 1
        if wait_calls == 1:
            raise HostDeadlineExpired("synthetic phase deadline")
        return original_wait(process, timeout)

    monkeypatch.setattr(bounded_subprocess.subprocess.Popen, "wait", interrupt_first_wait)

    with pytest.raises(BoundedSubprocessTimeoutExpired) as raised:
        run_bounded_subprocess(
            (
                sys.executable,
                "-c",
                "import os, time; os.close(1); os.close(2); time.sleep(10)",
            ),
            timeout_seconds=5.0,
            termination_timeout_seconds=1.0,
            output_limit_bytes=4_096,
        )

    assert wait_calls == 2
    assert raised.value.output_evidence.lifecycle_proven


def test_unproven_process_group_quiescence_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        bounded_subprocess,
        "_process_group_is_quiescent",
        lambda process_group_id: False,
    )

    with pytest.raises(BoundedSubprocessEvidenceUnproven) as raised:
        run_bounded_subprocess(
            (sys.executable, "-c", "pass"),
            timeout_seconds=1.0,
            termination_timeout_seconds=0.05,
            output_limit_bytes=4_096,
        )

    evidence = raised.value.output_evidence
    assert evidence.process_reaped
    assert evidence.streams_drained
    assert not evidence.process_group_quiescent
    assert not evidence.lifecycle_proven


def test_unproven_stream_drain_precedes_resource_limit_classification(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        bounded_subprocess,
        "_drain_registered_streams",
        lambda *args, **kwargs: False,
    )

    with pytest.raises(BoundedSubprocessEvidenceUnproven) as raised:
        run_bounded_subprocess(
            (
                sys.executable,
                "-c",
                "import os\nwhile True: os.write(1, b'x' * 65536)",
            ),
            timeout_seconds=5.0,
            termination_timeout_seconds=0.1,
            output_limit_bytes=4_096,
        )

    evidence = raised.value.output_evidence
    assert evidence.output_limit_exceeded
    assert evidence.termination_requested
    assert not evidence.streams_drained
    assert not evidence.lifecycle_proven


def test_cleanup_does_not_repeat_termination_when_wait_is_interrupted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class InjectedHostDeadline(BaseException):
        pass

    original_wait = bounded_subprocess.subprocess.Popen.wait
    original_poll = bounded_subprocess.subprocess.Popen.poll
    original_kill_process_group = bounded_subprocess._kill_process_group
    wait_calls: list[object] = []
    termination_calls: list[object] = []

    def interrupted_wait(process: object, timeout: float | None = None) -> int:
        wait_calls.append(process)
        if len(wait_calls) == 1:
            raise InjectedHostDeadline
        return original_wait(process, timeout)

    def pending_until_retry(process: object) -> int | None:
        if len(wait_calls) < 2:
            return None
        return original_poll(process)

    def tracked_termination(process: object) -> None:
        termination_calls.append(process)
        if len(termination_calls) == 1:
            original_kill_process_group(process)

    monkeypatch.setattr(bounded_subprocess.subprocess.Popen, "wait", interrupted_wait)
    monkeypatch.setattr(bounded_subprocess.subprocess.Popen, "poll", pending_until_retry)
    monkeypatch.setattr(bounded_subprocess, "_kill_process_group", tracked_termination)

    with pytest.raises(InjectedHostDeadline):
        run_bounded_subprocess(
            (
                sys.executable,
                "-c",
                "import os\nwhile True: os.write(1, b'x' * 65536)",
            ),
            timeout_seconds=5.0,
            termination_timeout_seconds=1.0,
            output_limit_bytes=4_096,
        )

    assert len(termination_calls) == 1
    assert len(wait_calls) == 2
    assert original_poll(wait_calls[0]) is not None
