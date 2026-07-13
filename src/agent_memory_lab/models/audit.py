"""Typed evidence and verdicts for offline MemoryAudit."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from agent_memory_lab.models.outcomes import (
    BenchmarkRunDisposition,
    BenchmarkRunOutcome,
    CodingTaskResult,
    EffectiveBenchmarkRunOutcome,
    EffectiveCodingTaskResult,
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
        if not self.evidence_id or not self.reason:
            raise ValueError("audit evidence id and reason must not be empty")
        if self.task_position is not None and self.task_position <= 0:
            raise ValueError("audit evidence task_position must be positive")


@dataclass(frozen=True)
class MemoryAuditVerdict:
    benchmark_run_id: str
    status: MemoryAuditStatus
    actor: IncidentActor | None
    disposition: BenchmarkRunDisposition
    earliest_affected_task_position: int | None
    reason: str | None


@dataclass(frozen=True)
class MemoryAuditResult:
    verdict: MemoryAuditVerdict
    raw_results: tuple[CodingTaskResult, ...]
    raw_run_outcome: BenchmarkRunOutcome
    effective_results: tuple[EffectiveCodingTaskResult, ...]
    effective_run_outcome: EffectiveBenchmarkRunOutcome
