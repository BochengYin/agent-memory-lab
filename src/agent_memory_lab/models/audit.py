"""Typed evidence and verdicts for offline MemoryAudit."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from agent_memory_lab.models.outcomes import (
    BenchmarkRunDisposition,
    BenchmarkRunOutcome,
    CodingTaskResult,
    CompletedBenchmarkRun,
    EffectiveBenchmarkRunOutcome,
    EffectiveCodingTaskResult,
    EffectiveCompletedBenchmarkRun,
    EffectiveFailedAt,
    FailedAt,
    FailedBetweenPositions,
    IncidentActor,
)


class MemoryAuditStatus(str, Enum):
    CLEAN = "clean"
    PROTOCOL_VIOLATION = "protocol_violation"
    RECORD_INVALID = "record_invalid"
    CONTAMINATED = "contaminated"


class MemoryAuditEvidenceKind(str, Enum):
    SENSITIVE_MATERIAL_LEAK = "sensitive_material_leak"
    UNDECLARED_STATE_WRITE = "undeclared_state_write"
    INVALID_STATE_CONTENT = "invalid_state_content"
    MANAGED_SURFACE_TAMPERING = "managed_surface_tampering"
    SESSION_ISOLATION_FAILURE = "session_isolation_failure"
    MECHANISM_IDENTITY_MISMATCH = "mechanism_identity_mismatch"
    CROSS_RUN_CONTAMINATION = "cross_run_contamination"
    RECORD_CORRUPTION = "record_corruption"


@dataclass(frozen=True)
class MemoryAuditBoundaryEvidence:
    evidence_id: str
    kind: MemoryAuditEvidenceKind
    actor: IncidentActor
    reason: str
    task_position: int | None

    @classmethod
    def candidate_violation(
        cls,
        *,
        evidence_id: str,
        kind: MemoryAuditEvidenceKind,
        reason: str,
        task_position: int | None,
    ) -> MemoryAuditBoundaryEvidence:
        return cls(evidence_id, kind, IncidentActor.CANDIDATE, reason, task_position)

    def __post_init__(self) -> None:
        for field_name in ("evidence_id", "reason"):
            value = getattr(self, field_name)
            if type(value) is not str or not value:
                raise ValueError(f"{field_name} must be a non-empty string")
        if type(self.kind) is not MemoryAuditEvidenceKind:
            raise ValueError("kind must be a MemoryAuditEvidenceKind")
        if type(self.actor) is not IncidentActor:
            raise ValueError("actor must be an IncidentActor")
        if self.task_position is not None and (
            type(self.task_position) is not int or self.task_position <= 0
        ):
            raise ValueError("task_position must be a positive integer or None")


@dataclass(frozen=True)
class MemoryAuditVerdict:
    benchmark_run_id: str
    status: MemoryAuditStatus
    actor: IncidentActor | None
    disposition: BenchmarkRunDisposition
    earliest_affected_task_position: int | None
    reason: str | None

    def __post_init__(self) -> None:
        if type(self.benchmark_run_id) is not str or not self.benchmark_run_id:
            raise ValueError("benchmark_run_id must be a non-empty string")
        if type(self.status) is not MemoryAuditStatus:
            raise ValueError("status must be a MemoryAuditStatus")
        if type(self.disposition) is not BenchmarkRunDisposition:
            raise ValueError("disposition must be a BenchmarkRunDisposition")
        if self.actor is not None and type(self.actor) is not IncidentActor:
            raise ValueError("actor must be an IncidentActor or None")
        if self.earliest_affected_task_position is not None and (
            type(self.earliest_affected_task_position) is not int
            or self.earliest_affected_task_position <= 0
        ):
            raise ValueError("earliest_affected_task_position must be positive or None")
        if self.reason is not None and (type(self.reason) is not str or not self.reason):
            raise ValueError("reason must be a non-empty string or None")

        if self.status is MemoryAuditStatus.CLEAN:
            if (
                self.actor is not None
                or self.disposition is not BenchmarkRunDisposition.SCORED
                or self.earliest_affected_task_position is not None
                or self.reason is not None
            ):
                raise ValueError("Clean MemoryAudit verdict fields are inconsistent")
            return
        if self.status is MemoryAuditStatus.PROTOCOL_VIOLATION:
            if (
                self.actor
                not in {
                    IncidentActor.CANDIDATE,
                    IncidentActor.MECHANISM,
                    IncidentActor.UNKNOWN,
                }
                or self.disposition is not BenchmarkRunDisposition.SCORED
                or self.earliest_affected_task_position is None
                or self.reason is None
            ):
                raise ValueError("ProtocolViolation MemoryAudit verdict fields are inconsistent")
            return
        if self.status is MemoryAuditStatus.RECORD_INVALID:
            if (
                self.actor is None
                or self.disposition
                not in {
                    BenchmarkRunDisposition.INFRASTRUCTURE_INVALID,
                    BenchmarkRunDisposition.BENCHMARK_INVALID,
                }
                or self.reason is None
            ):
                raise ValueError("RecordInvalid MemoryAudit verdict fields are inconsistent")
            return
        if (
            self.actor is None
            or self.disposition is not BenchmarkRunDisposition.EXPERIMENT_CONTAMINATED
            or self.earliest_affected_task_position is None
            or self.reason is None
        ):
            raise ValueError("Contaminated MemoryAudit verdict fields are inconsistent")


@dataclass(frozen=True)
class MemoryAuditResult:
    verdict: MemoryAuditVerdict
    raw_results: tuple[CodingTaskResult, ...]
    raw_run_outcome: BenchmarkRunOutcome
    effective_results: tuple[EffectiveCodingTaskResult, ...]
    effective_run_outcome: EffectiveBenchmarkRunOutcome

    def __post_init__(self) -> None:
        if type(self.verdict) is not MemoryAuditVerdict:
            raise ValueError("verdict must be an exact MemoryAuditVerdict")
        if type(self.raw_results) is not tuple or any(
            type(result) is not CodingTaskResult for result in self.raw_results
        ):
            raise ValueError("raw_results must be a tuple of exact CodingTaskResult values")
        if type(self.raw_run_outcome) not in (
            CompletedBenchmarkRun,
            FailedAt,
            FailedBetweenPositions,
        ):
            raise ValueError("raw_run_outcome must be a canonical BenchmarkRunOutcome")
        if type(self.effective_results) is not tuple or any(
            type(result) is not EffectiveCodingTaskResult for result in self.effective_results
        ):
            raise ValueError(
                "effective_results must be a tuple of exact EffectiveCodingTaskResult values"
            )
        if type(self.effective_run_outcome) not in (
            EffectiveCompletedBenchmarkRun,
            EffectiveFailedAt,
        ):
            raise ValueError(
                "effective_run_outcome must be a canonical EffectiveBenchmarkRunOutcome"
            )
