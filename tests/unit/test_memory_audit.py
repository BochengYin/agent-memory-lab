from pathlib import Path

import pytest

from agent_memory_lab.memory.audit import MemoryAudit
from agent_memory_lab.models.audit import (
    MemoryAuditBoundaryEvidence,
    MemoryAuditEvidenceKind,
    MemoryAuditStatus,
)
from agent_memory_lab.models.memory import (
    MemoryCleanupAttribution,
    MemoryCleanupRecord,
    MemoryCleanupStatus,
)
from agent_memory_lab.models.outcomes import (
    BenchmarkRunDisposition,
    CodingTaskResult,
    Completed,
    CompletedBenchmarkRun,
    EffectiveFailedAt,
    FailedBetweenPositions,
    NotReached,
    ProtocolFailed,
)
from agent_memory_lab.models.run_records import EnvironmentCloseEvidence
from agent_memory_lab.run_records.recorder import RunRecorder


def test_clean_memory_audit_preserves_raw_completed_results() -> None:
    raw_results = (CodingTaskResult(1, 1, Completed()),)
    raw_run_outcome = CompletedBenchmarkRun()

    audited = MemoryAudit().audit(
        benchmark_run_id="run-1",
        raw_results=raw_results,
        raw_run_outcome=raw_run_outcome,
        boundary_evidence=(),
    )

    assert audited.verdict.status is MemoryAuditStatus.CLEAN
    assert audited.verdict.disposition is BenchmarkRunDisposition.SCORED
    assert audited.raw_results == raw_results
    assert audited.raw_run_outcome == raw_run_outcome
    assert isinstance(audited.effective_results[0].outcome, Completed)


def test_attributable_memory_violation_changes_only_effective_outcomes() -> None:
    raw_results = (CodingTaskResult(1, 1, Completed()),)
    raw_run_outcome = CompletedBenchmarkRun()
    evidence = MemoryAuditBoundaryEvidence.candidate_violation(
        evidence_id="outside-state-1",
        kind=MemoryAuditEvidenceKind.UNDECLARED_STATE_WRITE,
        reason="candidate wrote outside declared state scopes",
        task_position=1,
    )

    audited = MemoryAudit().audit(
        benchmark_run_id="run-1",
        raw_results=raw_results,
        raw_run_outcome=raw_run_outcome,
        boundary_evidence=(evidence,),
    )

    assert audited.verdict.status is MemoryAuditStatus.PROTOCOL_VIOLATION
    assert audited.verdict.disposition is BenchmarkRunDisposition.SCORED
    assert audited.verdict.earliest_affected_task_position == 1
    assert audited.raw_results == raw_results
    assert audited.raw_run_outcome == raw_run_outcome
    assert isinstance(audited.effective_results[0].outcome, ProtocolFailed)
    assert isinstance(audited.effective_run_outcome, EffectiveFailedAt)


def test_memory_audit_reads_recorded_boundary_evidence(tmp_path: Path) -> None:
    recorder = RunRecorder(tmp_path / "records")
    position = recorder.open_position(1)
    position.record_memory_audit_evidence(
        MemoryAuditBoundaryEvidence.candidate_violation(
            evidence_id="recorded-leak",
            kind=MemoryAuditEvidenceKind.SENSITIVE_MATERIAL_LEAK,
            reason="transcript contained a private path",
            task_position=1,
        )
    )
    position.record_memory_cleanup(
        MemoryCleanupRecord(
            "none",
            "task-1",
            MemoryCleanupStatus.CLEANED,
            (),
            MemoryCleanupAttribution.HARNESS,
        )
    )
    position.record_environment_close(EnvironmentCloseEvidence(1, True, True, True))
    raw_result = CodingTaskResult(1, 1, Completed())
    position.record_raw_outcome(raw_result)
    position.seal()
    raw_run_outcome = CompletedBenchmarkRun()
    recorder.record_benchmark_run_outcome(raw_run_outcome)
    recorder.record_disposition(BenchmarkRunDisposition.SCORED)

    audited = MemoryAudit().audit(
        benchmark_run_id="run-1",
        raw_results=(raw_result,),
        raw_run_outcome=raw_run_outcome,
        boundary_evidence=(),
        run_records=recorder.envelopes,
    )

    assert audited.verdict.status is MemoryAuditStatus.PROTOCOL_VIOLATION
    assert audited.verdict.earliest_affected_task_position == 1


def test_memory_audit_never_turns_failed_between_positions_into_effective_success() -> None:
    with pytest.raises(ValueError, match="missing incident"):
        MemoryAudit().audit(
            benchmark_run_id="run-1",
            raw_results=(
                CodingTaskResult(1, 1, Completed()),
                CodingTaskResult(2, None, NotReached()),
            ),
            raw_run_outcome=FailedBetweenPositions(1, 2, "missing-incident"),
            boundary_evidence=(),
        )
