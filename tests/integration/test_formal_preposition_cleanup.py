from __future__ import annotations

import json
import multiprocessing
import os
import sys
import time
from pathlib import Path

import pytest

from agent_memory_lab.execution.environment_cleanup import (
    EnvironmentCleanupCommand,
    execute_environment_cleanup_commands,
)
from agent_memory_lab.experiment_orchestrator.execute_run import (
    FormalRunAborted,
    FormalRunPaused,
    execute_run,
)
from agent_memory_lab.models.outcomes import (
    BenchmarkRunDisposition,
    BenchmarkRunIncident,
    CompletedBenchmarkRun,
    FailedAt,
    FailedBetweenPositions,
    RunAbort,
)
from agent_memory_lab.models.run_records import (
    BenchmarkRunPauseEvidence,
    BenchmarkRunPauseRequest,
    BenchmarkRunPauseSeam,
    PositionReached,
)
from agent_memory_lab.run_records.recorder import RunRecorder
from tests.integration.test_formal_experiment_execution import _admit, _OrderedUtcClock
from tests.support.credential_free_trace import CredentialFreeTraceEnvironment


def _cleanup_command(
    cleanup_id: str,
    operation: str,
    order_path: Path,
    *details: str,
) -> EnvironmentCleanupCommand:
    return EnvironmentCleanupCommand(
        cleanup_id=cleanup_id,
        arguments=(
            sys.executable,
            str(Path(__file__).parents[1] / "support/environment_cleanup_driver.py"),
            operation,
            str(order_path),
            *details,
        ),
    )


class _SequenceClock:
    def __init__(self, *values: float) -> None:
        self._values = iter(values)

    def __call__(self) -> float:
        return next(self._values)


def test_cleanup_deadline_is_exclusive_like_other_canonical_phase_clocks() -> None:
    result = execute_environment_cleanup_commands(
        (),
        resolved_timeout_seconds=1,
        monotonic_clock=_SequenceClock(10.0, 11.0),
    )

    assert result.ended_monotonic == result.deadline_monotonic
    assert not result.continuation_safe


def test_cleanup_clock_rollback_fails_closed() -> None:
    result = execute_environment_cleanup_commands(
        (),
        resolved_timeout_seconds=1,
        monotonic_clock=_SequenceClock(10.0, 9.0),
    )

    assert not result.clock_integrity
    assert not result.continuation_safe


def test_formal_cleanup_evidence_uses_the_run_injected_monotonic_clock(
    tmp_path: Path,
) -> None:
    _, admission = _admit(tmp_path)
    scheduled_run = admission.planned_experiment.schedule.runs[0]

    with pytest.raises(FormalRunAborted) as raised:
        execute_run(
            admission=admission,
            run_id=scheduled_run.run_id,
            artifact_root=tmp_path / "injected-cleanup-clock",
            execution_environment_factory=lambda request: (_ for _ in ()).throw(
                OSError("synthetic factory failure")
            ),
            recorder_clock=_OrderedUtcClock(),
            monotonic_clock=_SequenceClock(20.0, 20.25),
        )

    evidence = raised.value.run.emergency_cleanup
    assert evidence is not None
    assert evidence.started_monotonic == 20.0
    assert evidence.deadline_monotonic == 80.0
    assert evidence.ended_monotonic == 20.25


def test_formal_run_pause_before_first_task_is_neutral_and_runs_emergency_cleanup(
    tmp_path: Path,
) -> None:
    _, admission = _admit(tmp_path)
    scheduled_run = admission.planned_experiment.schedule.runs[0]
    pause_signal = multiprocessing.get_context("fork").Event()
    pause_signal.set()

    with pytest.raises(FormalRunPaused) as raised:
        execute_run(
            admission=admission,
            run_id=scheduled_run.run_id,
            artifact_root=tmp_path / "paused-before-task",
            execution_environment_factory=lambda request: CredentialFreeTraceEnvironment(),
            recorder_clock=_OrderedUtcClock(),
            pause_signal=pause_signal,
        )

    paused = raised.value
    payloads = tuple(envelope.payload for envelope in paused.run.recorder.envelopes)
    assert paused.run.raw_execution is None
    assert paused.evidence.seam is BenchmarkRunPauseSeam.BEFORE_CODING_TASK
    assert paused.evidence.target_task_position == 1
    assert paused.isolation_proven is True
    assert paused.run.emergency_cleanup is not None
    assert paused.run.emergency_cleanup.resource_cleanup_safe is True
    assert [
        type(payload)
        for payload in payloads
        if isinstance(payload, (BenchmarkRunPauseRequest, BenchmarkRunPauseEvidence))
    ] == [BenchmarkRunPauseRequest, BenchmarkRunPauseEvidence]
    assert not any(
        isinstance(
            payload,
            (
                CompletedBenchmarkRun,
                FailedAt,
                FailedBetweenPositions,
                RunAbort,
                BenchmarkRunDisposition,
            ),
        )
        for payload in payloads
    )


def test_cleanup_command_rejects_a_cwd_resolved_executable() -> None:
    with pytest.raises(ValueError, match="absolute executable"):
        EnvironmentCleanupCommand(
            cleanup_id="ambiguous-driver",
            arguments=("python", "cleanup_driver.py"),
        )


def test_cleanup_child_uses_fixed_cwd_and_does_not_inherit_the_host_environment(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AML_HOST_CLEANUP_SENTINEL", "must-not-cross-boundary")
    order_path = tmp_path / "sandboxed-cleanup.txt"

    result = execute_environment_cleanup_commands(
        (_cleanup_command("sandbox", "sandbox", order_path, "sandbox"),),
        resolved_timeout_seconds=3,
    )

    assert result.continuation_safe
    assert result.attempts[0].resource_absent
    assert order_path.read_text(encoding="utf-8").splitlines() == ["sandbox"]


def test_preposition_cleanup_runs_serializable_commands_in_lifo_order(
    tmp_path: Path,
) -> None:
    _, admission = _admit(tmp_path)
    scheduled_run = admission.planned_experiment.schedule.runs[0]
    order_path = tmp_path / "cleanup-order.txt"

    def fail_after_acquisition(request):
        request.register_environment_cleanup(
            _cleanup_command("gateway", "absent", order_path, "gateway")
        )
        request.register_environment_cleanup(
            _cleanup_command("credential-store", "absent", order_path, "credential-store")
        )
        raise OSError("synthetic environment factory failure")

    with pytest.raises(FormalRunAborted) as raised:
        execute_run(
            admission=admission,
            run_id=scheduled_run.run_id,
            artifact_root=tmp_path / "artifacts",
            execution_environment_factory=fail_after_acquisition,
            recorder_clock=_OrderedUtcClock(),
        )

    result = raised.value.run.emergency_cleanup
    assert order_path.read_text(encoding="utf-8").splitlines() == [
        "credential-store",
        "gateway",
    ]
    assert raised.value.continuation_safe
    assert result.resource_cleanup_safe
    assert [attempt.cleanup_id for attempt in result.attempts] == [
        "credential-store",
        "gateway",
    ]
    assert all(attempt.resource_absent for attempt in result.attempts)
    assert all(attempt.process_reaped for attempt in result.attempts)
    assert all(attempt.streams_drained for attempt in result.attempts)
    assert all(attempt.process_group_quiescent for attempt in result.attempts)


def test_hung_cleanup_is_killed_reaped_and_does_not_skip_remaining_lifo_work(
    tmp_path: Path,
) -> None:
    planned, admission = _admit(tmp_path)
    scheduled_run = planned.schedule.runs[0]
    order_path = tmp_path / "hung-cleanup-order.txt"
    pid_path = tmp_path / "hung-cleanup.pid"

    def fail_after_acquisition(request):
        request.register_environment_cleanup(
            _cleanup_command("gateway", "absent", order_path, "gateway")
        )
        request.register_environment_cleanup(
            _cleanup_command(
                "credential-store",
                "hang",
                order_path,
                "credential-store",
                str(pid_path),
            )
        )
        raise OSError("synthetic environment factory failure")

    started = time.monotonic()
    with pytest.raises(FormalRunAborted) as raised:
        execute_run(
            admission=admission,
            run_id=scheduled_run.run_id,
            artifact_root=tmp_path / "hung-artifacts",
            execution_environment_factory=fail_after_acquisition,
            recorder_clock=_OrderedUtcClock(),
        )

    assert time.monotonic() - started < 3.0
    assert order_path.read_text(encoding="utf-8").splitlines() == [
        "credential-store",
        "gateway",
    ]
    assert not raised.value.continuation_safe
    result = raised.value.run.emergency_cleanup
    hung, completed = result.attempts
    assert hung.cleanup_id == "credential-store"
    assert not hung.resource_absent
    assert hung.termination_requested
    assert hung.process_reaped
    assert hung.streams_drained
    assert hung.process_group_quiescent
    assert completed.cleanup_id == "gateway"
    assert completed.resource_absent
    worker_pid = int(pid_path.read_text(encoding="utf-8"))
    with pytest.raises(ProcessLookupError):
        os.kill(worker_pid, 0)


@pytest.mark.parametrize("fatal_failure", (KeyboardInterrupt, SystemExit))
def test_factory_base_exception_seals_abort_and_never_allows_batch_continuation(
    tmp_path: Path,
    fatal_failure: type[BaseException],
) -> None:
    _, admission = _admit(tmp_path)
    scheduled_run = admission.planned_experiment.schedule.runs[0]
    order_path = tmp_path / "fatal-factory-cleanup.txt"

    def fail_fatally(request):
        request.register_environment_cleanup(
            _cleanup_command("environment", "absent", order_path, "environment")
        )
        raise fatal_failure()

    with pytest.raises(FormalRunAborted) as raised:
        execute_run(
            admission=admission,
            run_id=scheduled_run.run_id,
            artifact_root=tmp_path / fatal_failure.__name__,
            execution_environment_factory=fail_fatally,
            recorder_clock=_OrderedUtcClock(),
        )

    assert order_path.read_text(encoding="utf-8").splitlines() == ["environment"]
    assert not raised.value.continuation_safe
    assert raised.value.run.emergency_cleanup.resource_cleanup_safe
    assert raised.value.run.recorder.reached_positions == ()


def test_cleanup_registration_rejects_in_process_closures_before_factory_failure(
    tmp_path: Path,
) -> None:
    _, admission = _admit(tmp_path)
    scheduled_run = admission.planned_experiment.schedule.runs[0]

    def register_unsafe_callback(request):
        request.register_environment_cleanup(lambda: None)

    with pytest.raises(FormalRunAborted) as raised:
        execute_run(
            admission=admission,
            run_id=scheduled_run.run_id,
            artifact_root=tmp_path / "unsafe-callback",
            execution_environment_factory=register_unsafe_callback,
            recorder_clock=_OrderedUtcClock(),
        )

    assert not raised.value.continuation_safe
    assert raised.value.run.emergency_cleanup.attempts == ()


def test_durable_position_reached_never_becomes_an_unreached_abort(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, admission = _admit(tmp_path)
    scheduled_run = admission.planned_experiment.schedule.runs[0]
    original_append = RunRecorder._append

    def interrupt_after_append(self, payload, *, task_position):
        original_append(self, payload, task_position=task_position)
        if isinstance(payload, PositionReached):
            raise KeyboardInterrupt()

    monkeypatch.setattr(RunRecorder, "_append", interrupt_after_append)
    artifact_root = tmp_path / "position-reached-interruption"

    with pytest.raises(KeyboardInterrupt):
        execute_run(
            admission=admission,
            run_id=scheduled_run.run_id,
            artifact_root=artifact_root,
            execution_environment_factory=lambda request: CredentialFreeTraceEnvironment(),
            recorder_clock=_OrderedUtcClock(),
        )

    records = (
        artifact_root / "runs" / scheduled_run.run_id / "records" / "records.jsonl"
    ).read_text(encoding="utf-8")
    payload_types = [json.loads(line)["payload_type"] for line in records.splitlines()]
    assert PositionReached.__name__ in payload_types
    assert RunAbort.__name__ not in payload_types
    assert BenchmarkRunIncident.__name__ not in payload_types
