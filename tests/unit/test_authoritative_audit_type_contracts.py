from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

import pytest

from agent_memory_lab.models.audit import (
    MemoryAuditBoundaryEvidence,
    MemoryAuditEvidenceKind,
    MemoryAuditResult,
    MemoryAuditStatus,
    MemoryAuditVerdict,
)
from agent_memory_lab.models.outcomes import (
    BenchmarkRunDisposition,
    CodingTaskResult,
    Completed,
    CompletedBenchmarkRun,
    EffectiveCodingTaskResult,
    EffectiveCompletedBenchmarkRun,
    IncidentActor,
)
from agent_memory_lab.models.run_records import RunRecordEnvelope


class IntegerSubclass(int):
    pass


class StringSubclass(str):
    pass


class MemoryAuditVerdictSubclass(MemoryAuditVerdict):
    pass


class CodingTaskResultSubclass(CodingTaskResult):
    pass


class CompletedBenchmarkRunSubclass(CompletedBenchmarkRun):
    pass


class EffectiveCodingTaskResultSubclass(EffectiveCodingTaskResult):
    pass


class EffectiveCompletedBenchmarkRunSubclass(EffectiveCompletedBenchmarkRun):
    pass


def _clean_verdict() -> MemoryAuditVerdict:
    return MemoryAuditVerdict(
        benchmark_run_id="run-1",
        status=MemoryAuditStatus.CLEAN,
        actor=None,
        disposition=BenchmarkRunDisposition.SCORED,
        earliest_affected_task_position=None,
        reason=None,
    )


def _protocol_verdict() -> MemoryAuditVerdict:
    return MemoryAuditVerdict(
        benchmark_run_id="run-1",
        status=MemoryAuditStatus.PROTOCOL_VIOLATION,
        actor=IncidentActor.MECHANISM,
        disposition=BenchmarkRunDisposition.SCORED,
        earliest_affected_task_position=1,
        reason="undeclared state write",
    )


def _audit_result() -> MemoryAuditResult:
    raw_result = CodingTaskResult(1, 1, Completed())
    effective_result = EffectiveCodingTaskResult(1, 1, Completed())
    return MemoryAuditResult(
        verdict=_clean_verdict(),
        raw_results=(raw_result,),
        raw_run_outcome=CompletedBenchmarkRun(),
        effective_results=(effective_result,),
        effective_run_outcome=EffectiveCompletedBenchmarkRun(),
    )


def _envelope(payload: object) -> RunRecordEnvelope:
    return RunRecordEnvelope(
        schema_version=1,
        record_id="record-1",
        sequence_number=1,
        recorded_at_utc=datetime(2026, 7, 16, tzinfo=UTC),
        task_position=1,
        payload=payload,  # type: ignore[arg-type]
    )


@pytest.mark.parametrize(
    ("field_name", "invalid_value"),
    (
        ("evidence_id", StringSubclass("evidence-1")),
        ("kind", "record_corruption"),
        ("actor", "candidate"),
        ("reason", StringSubclass("record changed")),
        ("task_position", IntegerSubclass(1)),
    ),
)
def test_memory_audit_boundary_evidence_requires_exact_authoritative_types(
    field_name: str,
    invalid_value: object,
) -> None:
    values: dict[str, object] = {
        "evidence_id": "evidence-1",
        "kind": MemoryAuditEvidenceKind.RECORD_CORRUPTION,
        "actor": IncidentActor.CANDIDATE,
        "reason": "record changed",
        "task_position": 1,
    }
    values[field_name] = invalid_value

    with pytest.raises(ValueError, match=field_name):
        MemoryAuditBoundaryEvidence(**values)  # type: ignore[arg-type]


def test_invalid_audit_boundary_evidence_cannot_cross_the_run_record_envelope() -> None:
    with pytest.raises(ValueError, match="kind"):
        _envelope(
            MemoryAuditBoundaryEvidence(
                evidence_id="evidence-1",
                kind="record_corruption",  # type: ignore[arg-type]
                actor=IncidentActor.CANDIDATE,
                reason="record changed",
                task_position=1,
            )
        )


@pytest.mark.parametrize(
    ("field_name", "invalid_value"),
    (
        ("benchmark_run_id", 1),
        ("benchmark_run_id", StringSubclass("run-1")),
        ("status", "protocol_violation"),
        ("actor", "mechanism"),
        ("disposition", "Scored"),
        ("earliest_affected_task_position", IntegerSubclass(1)),
        ("reason", StringSubclass("undeclared state write")),
    ),
)
def test_memory_audit_verdict_requires_exact_identity_enum_and_scalar_types(
    field_name: str,
    invalid_value: object,
) -> None:
    with pytest.raises(ValueError, match=field_name):
        replace(_protocol_verdict(), **{field_name: invalid_value})


def test_invalid_audit_verdict_cannot_cross_the_run_record_envelope() -> None:
    with pytest.raises(ValueError, match="benchmark_run_id"):
        _envelope(replace(_clean_verdict(), benchmark_run_id=1))


@pytest.mark.parametrize(
    ("field_name", "invalid_value"),
    (
        (
            "verdict",
            MemoryAuditVerdictSubclass(
                "run-1",
                MemoryAuditStatus.CLEAN,
                None,
                BenchmarkRunDisposition.SCORED,
                None,
                None,
            ),
        ),
        ("raw_results", [CodingTaskResult(1, 1, Completed())]),
        (
            "raw_results",
            (CodingTaskResultSubclass(1, 1, Completed()),),
        ),
        ("raw_run_outcome", CompletedBenchmarkRunSubclass()),
        (
            "effective_results",
            [EffectiveCodingTaskResult(1, 1, Completed())],
        ),
        (
            "effective_results",
            (EffectiveCodingTaskResultSubclass(1, 1, Completed()),),
        ),
        (
            "effective_run_outcome",
            EffectiveCompletedBenchmarkRunSubclass(),
        ),
    ),
)
def test_memory_audit_result_requires_exact_verdict_result_tuples_and_outcomes(
    field_name: str,
    invalid_value: object,
) -> None:
    with pytest.raises(ValueError, match=field_name):
        replace(_audit_result(), **{field_name: invalid_value})
