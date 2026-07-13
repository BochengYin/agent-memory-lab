"""Typed append-only RunRecorder envelope and position marker payloads."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import TypeAlias

from agent_memory_lab.models.agent import AgentPhaseResult
from agent_memory_lab.models.audit import (
    MemoryAuditBoundaryEvidence,
    MemoryAuditVerdict,
)
from agent_memory_lab.models.evaluation import EvaluationExecutionResult
from agent_memory_lab.models.execution import FinalizationEvidence
from agent_memory_lab.models.memory import (
    AppliedMemorySetupRecord,
    MemoryCleanupRecord,
)
from agent_memory_lab.models.outcomes import (
    BenchmarkRunDisposition,
    BenchmarkRunIncident,
    CodingTaskResult,
    CompletedBenchmarkRun,
    FailedAt,
    FailedBetweenPositions,
    RunAbort,
    TerminalCodingTaskFailureEvent,
)


@dataclass(frozen=True)
class PositionReached:
    task_position: int


@dataclass(frozen=True)
class PositionSealed:
    task_position: int


@dataclass(frozen=True)
class EnvironmentCloseEvidence:
    task_position: int
    environment_closed: bool
    credential_state_destroyed: bool
    evidence_integrity: bool

    def __post_init__(self) -> None:
        if self.task_position <= 0:
            raise ValueError("task_position must be positive")


RunRecordPayload: TypeAlias = (
    PositionReached
    | PositionSealed
    | CodingTaskResult
    | RunAbort
    | TerminalCodingTaskFailureEvent
    | BenchmarkRunIncident
    | AppliedMemorySetupRecord
    | EvaluationExecutionResult
    | AgentPhaseResult
    | FinalizationEvidence
    | MemoryAuditBoundaryEvidence
    | MemoryAuditVerdict
    | MemoryCleanupRecord
    | EnvironmentCloseEvidence
    | CompletedBenchmarkRun
    | FailedAt
    | FailedBetweenPositions
    | BenchmarkRunDisposition
)


@dataclass(frozen=True)
class RunRecordEnvelope:
    schema_version: int
    record_id: str
    sequence_number: int
    recorded_at_utc: datetime
    task_position: int | None
    payload: RunRecordPayload

    @property
    def payload_type(self) -> str:
        return type(self.payload).__name__
