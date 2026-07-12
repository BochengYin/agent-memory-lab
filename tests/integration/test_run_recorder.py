from __future__ import annotations

import json
from pathlib import Path

import pytest

from agent_memory_lab.models.memory import (
    MemoryCleanupAttribution,
    MemoryCleanupRecord,
    MemoryCleanupStatus,
)
from agent_memory_lab.models.outcomes import (
    BenchmarkRunDisposition,
    BenchmarkRunIncident,
    CodingTaskResult,
    Completed,
    CompletedBenchmarkRun,
    FailedAt,
    IncidentKind,
    MechanismFailed,
    MechanismFailurePhase,
    NotReached,
    ProtocolActor,
    RunAbort,
    RunPartialState,
    RunPhase,
)
from agent_memory_lab.models.run_records import EnvironmentCloseEvidence
from agent_memory_lab.run_records.recorder import (
    CodingTaskPositionJournal,
    PositionJournalSealedError,
    PositionJournalStateError,
    RunRecorder,
)


def record_close_evidence(position: CodingTaskPositionJournal, task_position: int) -> None:
    position.record_memory_cleanup(
        MemoryCleanupRecord(
            mechanism_id="none",
            coding_task_id=f"task-{task_position}",
            status=MemoryCleanupStatus.CLEANED,
            removed_contribution_ids=(),
            attribution=MemoryCleanupAttribution.HARNESS,
        )
    )
    position.record_environment_close(
        EnvironmentCloseEvidence(
            task_position=task_position,
            environment_closed=True,
            credential_state_destroyed=True,
            evidence_integrity=True,
        )
    )


def test_position_markers_are_the_only_reach_truth_and_records_are_append_only(
    tmp_path: Path,
) -> None:
    recorder = RunRecorder(tmp_path / "run-records")

    position = recorder.open_position(1)
    record_close_evidence(position, 1)
    position.record_raw_outcome(CodingTaskResult(1, 1, Completed()))
    position.seal()

    assert recorder.reached_positions == (1,)
    assert recorder.position_reached(1) is True
    assert recorder.position_reached(2) is False
    assert [type(envelope.payload).__name__ for envelope in recorder.envelopes] == [
        "PositionReached",
        "MemoryCleanupRecord",
        "EnvironmentCloseEvidence",
        "CodingTaskResult",
        "PositionSealed",
    ]
    with pytest.raises(PositionJournalSealedError):
        position.record_raw_outcome(CodingTaskResult(1, 1, Completed()))

    persisted = [
        json.loads(line)
        for line in (tmp_path / "run-records/records.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
    ]
    assert [record["sequence_number"] for record in persisted] == [1, 2, 3, 4, 5]
    assert [record["payload_type"] for record in persisted] == [
        "PositionReached",
        "MemoryCleanupRecord",
        "EnvironmentCloseEvidence",
        "CodingTaskResult",
        "PositionSealed",
    ]


def test_boundary_failure_does_not_mark_the_next_position_reached(tmp_path: Path) -> None:
    recorder = RunRecorder(tmp_path / "run-records")
    first = recorder.open_position(1)
    record_close_evidence(first, 1)
    first.record_raw_outcome(CodingTaskResult(1, 1, Completed()))
    first.seal()
    incident = BenchmarkRunIncident(
        incident_id="incident-1",
        kind=IncidentKind.PROTOCOL,
        reason="stale contribution",
        actor=ProtocolActor.MECHANISM,
        earliest_affected_task_position=1,
        evidence_integrity=True,
    )

    outcome = recorder.record_failed_between_positions(
        after_task_position=1, before_task_position=2, incident=incident
    )

    assert outcome.incident_id == "incident-1"
    assert recorder.reached_positions == (1,)
    assert recorder.position_reached(2) is False


def test_position_reached_remains_true_when_pre_setup_evaluation_aborts(tmp_path: Path) -> None:
    recorder = RunRecorder(tmp_path / "run-records")
    position = recorder.open_position(1)
    record_close_evidence(position, 1)
    position.record_run_abort(
        RunAbort(
            phase=RunPhase.PRE_SETUP_EVALUATION,
            target_task_position=1,
            reached_task_position=1,
            partial_state=RunPartialState.POSITION_REACHED,
            evidence_integrity=False,
        )
    )
    position.seal()

    assert recorder.position_reached(1) is True
    assert recorder.position_reached(2) is False
    with pytest.raises(PositionJournalStateError, match="RunAbort"):
        recorder.record_benchmark_run_outcome(CompletedBenchmarkRun())
    with pytest.raises(PositionJournalStateError, match="excluded disposition"):
        recorder.record_disposition(BenchmarkRunDisposition.SCORED)
    recorder.record_disposition(BenchmarkRunDisposition.INFRASTRUCTURE_INVALID)


def test_reached_position_rejects_not_reached_outcome_and_premature_seal(
    tmp_path: Path,
) -> None:
    recorder = RunRecorder(tmp_path / "run-records")
    position = recorder.open_position(1)

    with pytest.raises(PositionJournalStateError, match="NotReached"):
        position.record_raw_outcome(CodingTaskResult(1, None, NotReached()))

    with pytest.raises(PositionJournalStateError, match="cleanup and environment-close evidence"):
        position.record_raw_outcome(CodingTaskResult(1, 1, Completed()))

    record_close_evidence(position, 1)
    position.record_raw_outcome(CodingTaskResult(1, 1, Completed()))
    position.seal()


def test_recorder_assigns_terminal_sequence_and_persists_run_outcome_and_disposition(
    tmp_path: Path,
) -> None:
    recorder = RunRecorder(tmp_path / "run-records")
    position = recorder.open_position(1)
    failure_event = position.record_terminal_failure(
        "mechanism-1", MechanismFailed(MechanismFailurePhase.FINALIZATION)
    )
    record_close_evidence(position, 1)
    position.record_raw_outcome(
        CodingTaskResult(
            task_position=1,
            first_green_attempt=1,
            outcome=MechanismFailed(MechanismFailurePhase.FINALIZATION),
            primary_failure_event_id="mechanism-1",
        )
    )
    position.seal()
    recorder.record_benchmark_run_outcome(
        FailedAt(1, MechanismFailed(MechanismFailurePhase.FINALIZATION))
    )
    recorder.record_disposition(BenchmarkRunDisposition.SCORED)

    assert failure_event.sequence_number == 2
    assert recorder.envelopes[1].sequence_number == failure_event.sequence_number
    assert [type(envelope.payload).__name__ for envelope in recorder.envelopes[-2:]] == [
        "FailedAt",
        "BenchmarkRunDisposition",
    ]


def test_workspace_prepare_abort_targets_but_does_not_reach_position(tmp_path: Path) -> None:
    recorder = RunRecorder(tmp_path / "run-records")

    recorder.record_run_abort(
        RunAbort(
            phase=RunPhase.WORKSPACE_PREPARE,
            target_task_position=1,
            reached_task_position=None,
            partial_state=RunPartialState.NOT_STARTED,
            evidence_integrity=False,
        )
    )
    recorder.record_disposition(BenchmarkRunDisposition.INFRASTRUCTURE_INVALID)

    assert recorder.position_reached(1) is False
    assert [type(envelope.payload).__name__ for envelope in recorder.envelopes] == [
        "RunAbort",
        "BenchmarkRunDisposition",
    ]


def test_failed_cleanup_cannot_seal_a_stale_completed_outcome(tmp_path: Path) -> None:
    recorder = RunRecorder(tmp_path / "run-records")
    position = recorder.open_position(1)
    position.record_memory_cleanup(
        MemoryCleanupRecord(
            mechanism_id="none",
            coding_task_id="task-1",
            status=MemoryCleanupStatus.CLEANUP_FAILED,
            removed_contribution_ids=(),
            attribution=MemoryCleanupAttribution.MECHANISM,
            reason="cleanup timed out",
        )
    )
    position.record_environment_close(EnvironmentCloseEvidence(1, True, True, True))

    with pytest.raises(PositionJournalStateError, match="Completed requires successful cleanup"):
        position.record_raw_outcome(CodingTaskResult(1, 1, Completed()))
    with pytest.raises(PositionJournalStateError, match="before MemoryCleanupRecord"):
        position.record_terminal_failure(
            "cleanup-1", MechanismFailed(MechanismFailurePhase.CLEANUP)
        )


def test_raw_outcome_and_excluded_disposition_remain_orthogonal(tmp_path: Path) -> None:
    recorder = RunRecorder(tmp_path / "run-records")
    position = recorder.open_position(1)
    record_close_evidence(position, 1)
    position.record_raw_outcome(CodingTaskResult(1, 1, Completed()))
    position.seal()
    recorder.record_benchmark_run_outcome(CompletedBenchmarkRun())

    recorder.record_disposition(BenchmarkRunDisposition.EXPERIMENT_CONTAMINATED)

    assert [type(envelope.payload).__name__ for envelope in recorder.envelopes[-2:]] == [
        "CompletedBenchmarkRun",
        "BenchmarkRunDisposition",
    ]
    assert recorder.envelopes[-1].payload is BenchmarkRunDisposition.EXPERIMENT_CONTAMINATED
