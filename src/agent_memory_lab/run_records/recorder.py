"""Atomic JSONL RunRecorder with per-position append-only journals."""

from __future__ import annotations

import json
import os
import threading
import uuid
from collections.abc import Callable
from dataclasses import fields, is_dataclass
from datetime import UTC, datetime
from enum import Enum
from pathlib import Path, PurePath
from typing import Any

from agent_memory_lab.models.agent import AgentPhaseResult
from agent_memory_lab.models.audit import MemoryAuditBoundaryEvidence, MemoryAuditVerdict
from agent_memory_lab.models.evaluation import EvaluationExecutionResult, EvaluationPhase
from agent_memory_lab.models.execution import FinalizationEvidence
from agent_memory_lab.models.memory import (
    AppliedMemorySetupRecord,
    MemoryCleanupRecord,
    MemoryCleanupStatus,
)
from agent_memory_lab.models.outcomes import (
    BenchmarkRunDisposition,
    BenchmarkRunIncident,
    BenchmarkRunOutcome,
    CodingTaskResult,
    Completed,
    FailedBetweenPositions,
    IncidentKind,
    NotReached,
    ProtocolActor,
    RunAbort,
    TerminalCodingTaskFailure,
    TerminalCodingTaskFailureEvent,
    reduce_terminal_coding_task_outcome,
)
from agent_memory_lab.models.run_records import (
    EnvironmentCloseEvidence,
    PositionReached,
    PositionSealed,
    RunRecordEnvelope,
    RunRecordPayload,
)


class RunRecorderError(RuntimeError):
    pass


class PositionJournalStateError(RunRecorderError):
    pass


class PositionJournalSealedError(PositionJournalStateError):
    pass


class CodingTaskPositionJournal:
    """Append-only raw history opened by PositionReached and closed by PositionSealed."""

    def __init__(self, recorder: RunRecorder, task_position: int) -> None:
        self._recorder = recorder
        self.task_position = task_position
        self._sealed = False
        self._terminal_recorded = False
        self._terminal_failure_events: list[TerminalCodingTaskFailureEvent] = []
        self._cleanup_record: MemoryCleanupRecord | None = None
        self._environment_close_evidence: EnvironmentCloseEvidence | None = None
        self._memory_setup_record: AppliedMemorySetupRecord | None = None
        self._evaluation_results: list[EvaluationExecutionResult] = []
        self._finalization_evidence: FinalizationEvidence | None = None

    @property
    def sealed(self) -> bool:
        return self._sealed

    def record_terminal_failure(
        self, event_id: str, failure: TerminalCodingTaskFailure
    ) -> TerminalCodingTaskFailureEvent:
        self._ensure_open()
        if self._terminal_recorded:
            raise PositionJournalStateError(
                "terminal failure cannot be appended after raw outcome or RunAbort"
            )
        if self._cleanup_record is not None:
            raise PositionJournalStateError(
                "terminal failure must be sealed before MemoryCleanupRecord"
            )
        event = self._recorder._append_terminal_failure(
            event_id=event_id, failure=failure, task_position=self.task_position
        )
        self._terminal_failure_events.append(event)
        return event

    def record_evaluation(self, result: EvaluationExecutionResult) -> None:
        self._ensure_open()
        if self._terminal_recorded:
            raise PositionJournalStateError("evaluation cannot follow a terminal record")
        snapshot = result.snapshot
        if snapshot.task_position != self.task_position:
            raise PositionJournalStateError("EvaluationSnapshot position does not match journal")
        phases = [existing.snapshot.phase for existing in self._evaluation_results]
        if not phases and snapshot.phase is not EvaluationPhase.PRE_SETUP:
            raise PositionJournalStateError("first evaluation must be PreSetupEvaluation")
        if phases == [EvaluationPhase.PRE_SETUP] and (
            snapshot.phase is not EvaluationPhase.TASK_ENTRY
        ):
            raise PositionJournalStateError("TaskEntryEvaluation must follow PreSetupEvaluation")
        if len(phases) >= 2 and snapshot.phase is not EvaluationPhase.ATTEMPT:
            raise PositionJournalStateError("only Attempt snapshots may follow TaskEntryEvaluation")
        self._recorder._append(result, task_position=self.task_position)
        self._evaluation_results.append(result)

    def record_memory_setup(self, setup: AppliedMemorySetupRecord) -> None:
        self._ensure_open()
        if self._terminal_recorded:
            raise PositionJournalStateError("memory setup cannot follow a terminal record")
        if self._memory_setup_record is not None:
            raise PositionJournalStateError("position already has AppliedMemorySetupRecord")
        self._recorder._append(setup, task_position=self.task_position)
        self._memory_setup_record = setup

    def record_agent_phase(self, result: AgentPhaseResult) -> None:
        self._ensure_open()
        if self._terminal_recorded:
            raise PositionJournalStateError("Agent phase cannot follow a terminal record")
        self._recorder._append(result, task_position=self.task_position)

    def record_finalization(self, evidence: FinalizationEvidence) -> None:
        self._ensure_open()
        if evidence.task_position != self.task_position:
            raise PositionJournalStateError("FinalizationEvidence position does not match journal")
        if self._finalization_evidence is not None:
            raise PositionJournalStateError("position already has FinalizationEvidence")
        self._recorder._append(evidence, task_position=self.task_position)
        self._finalization_evidence = evidence

    def record_memory_audit_evidence(self, evidence: MemoryAuditBoundaryEvidence) -> None:
        self._ensure_open()
        if evidence.task_position not in {None, self.task_position}:
            raise PositionJournalStateError("MemoryAudit evidence position does not match journal")
        self._recorder._append(evidence, task_position=self.task_position)

    def record_incident(self, incident: BenchmarkRunIncident) -> None:
        self._ensure_open()
        if self._terminal_recorded:
            raise PositionJournalStateError(
                "BenchmarkRunIncident must be sealed before terminal records"
            )
        if self._cleanup_record is not None and incident.kind is not IncidentKind.INFRASTRUCTURE:
            raise PositionJournalStateError(
                "only an environment-close infrastructure incident may follow cleanup"
            )
        self._recorder._append(incident, task_position=self.task_position)

    def record_raw_outcome(self, result: CodingTaskResult) -> None:
        self._ensure_open()
        if result.task_position != self.task_position:
            raise PositionJournalStateError("CodingTaskResult position does not match journal")
        if isinstance(result.outcome, NotReached):
            raise PositionJournalStateError(
                "NotReached cannot be recorded after PositionReached exists"
            )
        reduction = reduce_terminal_coding_task_outcome(
            tuple(self._terminal_failure_events),
            first_green_attempt=result.first_green_attempt,
        )
        if (
            result.outcome != reduction.outcome
            or result.primary_failure_event_id != reduction.primary_failure_event_id
        ):
            raise PositionJournalStateError(
                "CodingTaskResult must match the terminal failure reducer"
            )
        self._record_terminal(result)

    def record_memory_cleanup(self, cleanup: MemoryCleanupRecord) -> None:
        self._ensure_open()
        if self._terminal_recorded:
            raise PositionJournalStateError(
                "MemoryCleanupRecord must be recorded before raw outcome or RunAbort"
            )
        if self._cleanup_record is not None:
            raise PositionJournalStateError("position already has MemoryCleanupRecord")
        self._recorder._append(cleanup, task_position=self.task_position)
        self._cleanup_record = cleanup

    def record_environment_close(self, evidence: EnvironmentCloseEvidence) -> None:
        self._ensure_open()
        if self._terminal_recorded:
            raise PositionJournalStateError(
                "environment-close evidence must be recorded before raw outcome or RunAbort"
            )
        if evidence.task_position != self.task_position:
            raise PositionJournalStateError(
                "EnvironmentCloseEvidence position does not match journal"
            )
        if self._environment_close_evidence is not None:
            raise PositionJournalStateError("position already has environment-close evidence")
        self._recorder._append(evidence, task_position=self.task_position)
        self._environment_close_evidence = evidence

    def record_run_abort(self, abort: RunAbort) -> None:
        self._ensure_open()
        if abort.reached_task_position != self.task_position:
            raise PositionJournalStateError("reached RunAbort position does not match journal")
        self._ensure_terminal_evidence()
        self._recorder._record_reached_run_abort(abort, task_position=self.task_position)
        self._terminal_recorded = True

    def seal(self) -> None:
        self._ensure_open()
        if not self._terminal_recorded:
            raise PositionJournalStateError("position cannot seal before raw outcome or RunAbort")
        if self._cleanup_record is None or self._environment_close_evidence is None:
            raise PositionJournalStateError(
                "position cannot seal before cleanup and environment-close evidence"
            )
        self._recorder._append(PositionSealed(self.task_position), task_position=self.task_position)
        self._sealed = True

    def _record_terminal(self, payload: CodingTaskResult | RunAbort) -> None:
        if self._terminal_recorded:
            raise PositionJournalStateError("position already has a raw outcome or RunAbort")
        self._ensure_terminal_evidence()
        if isinstance(payload, CodingTaskResult) and isinstance(payload.outcome, Completed):
            close = self._environment_close_evidence
            if (
                self._cleanup_record.status is not MemoryCleanupStatus.CLEANED
                or not close.environment_closed
                or not close.credential_state_destroyed
                or not close.evidence_integrity
            ):
                raise PositionJournalStateError(
                    "Completed requires successful cleanup and trustworthy close evidence"
                )
        self._recorder._append(payload, task_position=self.task_position)
        self._terminal_recorded = True

    def _ensure_terminal_evidence(self) -> None:
        if self._cleanup_record is None or self._environment_close_evidence is None:
            raise PositionJournalStateError(
                "raw outcome or RunAbort requires cleanup and environment-close evidence"
            )

    def _ensure_open(self) -> None:
        if self._sealed:
            raise PositionJournalSealedError(
                f"position {self.task_position} is sealed and rejects raw appends"
            )


class RunRecorder:
    """Own sequence allocation and fsync every immutable record envelope."""

    def __init__(
        self,
        root: Path,
        *,
        clock: Callable[[], datetime] | None = None,
        record_id_factory: Callable[[], str] | None = None,
    ) -> None:
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)
        self._record_file = self.root / "records.jsonl"
        if self._record_file.exists() and self._record_file.stat().st_size:
            raise RunRecorderError("refusing to append without recovering an existing recorder")
        self._clock = clock or (lambda: datetime.now(UTC))
        self._record_id_factory = record_id_factory or (lambda: str(uuid.uuid4()))
        self._lock = threading.Lock()
        self._envelopes: list[RunRecordEnvelope] = []
        self._journals: dict[int, CodingTaskPositionJournal] = {}
        self._raw_benchmark_run_outcome: BenchmarkRunOutcome | None = None
        self._run_abort: RunAbort | None = None
        self._disposition: BenchmarkRunDisposition | None = None
        self._memory_audit_verdict: MemoryAuditVerdict | None = None

    @property
    def envelopes(self) -> tuple[RunRecordEnvelope, ...]:
        return tuple(self._envelopes)

    @property
    def reached_positions(self) -> tuple[int, ...]:
        return tuple(sorted(self._journals))

    def position_reached(self, task_position: int) -> bool:
        return task_position in self._journals

    def open_position(self, task_position: int) -> CodingTaskPositionJournal:
        expected_position = len(self._journals) + 1
        if task_position != expected_position:
            raise PositionJournalStateError(
                f"next position must be {expected_position}, got {task_position}"
            )
        if self._journals and not self._journals[task_position - 1].sealed:
            raise PositionJournalStateError(
                "previous position must seal before the next is reached"
            )
        journal = CodingTaskPositionJournal(self, task_position)
        self._append(PositionReached(task_position), task_position=task_position)
        self._journals[task_position] = journal
        return journal

    def record_benchmark_run_outcome(self, outcome: BenchmarkRunOutcome) -> None:
        if isinstance(outcome, FailedBetweenPositions):
            raise RunRecorderError(
                "use record_failed_between_positions so the incident is sealed first"
            )
        if self._run_abort is not None:
            raise PositionJournalStateError("RunAbort excludes a raw BenchmarkRunOutcome")
        if self._raw_benchmark_run_outcome is not None:
            raise RunRecorderError("raw BenchmarkRunOutcome is already recorded")
        self._append(outcome, task_position=None)
        self._raw_benchmark_run_outcome = outcome

    def record_run_abort(self, abort: RunAbort) -> None:
        if abort.reached_task_position is not None:
            raise RunRecorderError("a reached RunAbort must be recorded in its position journal")
        if self._run_abort is not None or self._raw_benchmark_run_outcome is not None:
            raise RunRecorderError("run already has BenchmarkRunOutcome or RunAbort")
        self._append(abort, task_position=None)
        self._run_abort = abort

    def record_disposition(self, disposition: BenchmarkRunDisposition) -> None:
        if self._disposition is not None:
            raise RunRecorderError("BenchmarkRunDisposition is already recorded")
        if self._raw_benchmark_run_outcome is None and self._run_abort is None:
            raise RunRecorderError("disposition requires BenchmarkRunOutcome or RunAbort")
        if self._run_abort is not None and disposition is BenchmarkRunDisposition.SCORED:
            raise PositionJournalStateError("RunAbort requires an excluded disposition")
        self._append(disposition, task_position=None)
        self._disposition = disposition

    def record_memory_audit(self, verdict: MemoryAuditVerdict) -> None:
        if self._disposition is None:
            raise RunRecorderError("MemoryAudit requires a sealed run disposition")
        if any(not journal.sealed for journal in self._journals.values()):
            raise RunRecorderError("MemoryAudit requires every reached position to be sealed")
        if self._memory_audit_verdict is not None:
            raise RunRecorderError("MemoryAuditVerdict is already recorded")
        self._append(verdict, task_position=None)
        self._memory_audit_verdict = verdict

    def record_failed_between_positions(
        self,
        *,
        after_task_position: int,
        before_task_position: int,
        incident: BenchmarkRunIncident,
    ) -> FailedBetweenPositions:
        prior = self._journals.get(after_task_position)
        if prior is None or not prior.sealed:
            raise PositionJournalStateError("boundary failure requires a sealed prior position")
        if self.position_reached(before_task_position):
            raise PositionJournalStateError("boundary failure cannot reach the next position")
        if incident.kind is not IncidentKind.PROTOCOL or incident.actor not in {
            ProtocolActor.CANDIDATE,
            ProtocolActor.MECHANISM,
            ProtocolActor.UNKNOWN,
        }:
            raise PositionJournalStateError(
                "FailedBetweenPositions is only for candidate/mechanism protocol incidents"
            )
        if incident.earliest_affected_task_position is None or not incident.evidence_integrity:
            raise PositionJournalStateError(
                "boundary protocol incident requires trustworthy earliest-position evidence"
            )
        if self._raw_benchmark_run_outcome is not None or self._run_abort is not None:
            raise PositionJournalStateError("raw BenchmarkRunOutcome is already recorded")
        outcome = FailedBetweenPositions(
            after_task_position=after_task_position,
            before_task_position=before_task_position,
            incident_id=incident.incident_id,
        )
        self._append(incident, task_position=None)
        self._append(outcome, task_position=None)
        self._raw_benchmark_run_outcome = outcome
        return outcome

    def _append(self, payload: RunRecordPayload, *, task_position: int | None) -> None:
        with self._lock:
            self._append_locked(payload, task_position=task_position)

    def _append_terminal_failure(
        self,
        *,
        event_id: str,
        failure: TerminalCodingTaskFailure,
        task_position: int,
    ) -> TerminalCodingTaskFailureEvent:
        with self._lock:
            event = TerminalCodingTaskFailureEvent(
                event_id=event_id,
                sequence_number=len(self._envelopes) + 1,
                failure=failure,
            )
            self._append_locked(event, task_position=task_position)
            return event

    def _record_reached_run_abort(self, abort: RunAbort, *, task_position: int) -> None:
        if self._run_abort is not None or self._raw_benchmark_run_outcome is not None:
            raise PositionJournalStateError("run already has BenchmarkRunOutcome or RunAbort")
        self._append(abort, task_position=task_position)
        self._run_abort = abort

    def _append_locked(self, payload: RunRecordPayload, *, task_position: int | None) -> None:
        envelope = RunRecordEnvelope(
            schema_version=1,
            record_id=self._record_id_factory(),
            sequence_number=len(self._envelopes) + 1,
            recorded_at_utc=self._clock(),
            task_position=task_position,
            payload=payload,
        )
        encoded = json.dumps(_envelope_json(envelope), sort_keys=True, separators=(",", ":"))
        with self._record_file.open("a", encoding="utf-8") as stream:
            stream.write(encoded)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        self._envelopes.append(envelope)


def _envelope_json(envelope: RunRecordEnvelope) -> dict[str, Any]:
    return {
        "schema_version": envelope.schema_version,
        "record_id": envelope.record_id,
        "sequence_number": envelope.sequence_number,
        "recorded_at_utc": envelope.recorded_at_utc.isoformat(),
        "task_position": envelope.task_position,
        "payload_type": envelope.payload_type,
        "payload": _json_value(envelope.payload),
    }


def _json_value(value: Any) -> Any:
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, PurePath):
        return str(value)
    if is_dataclass(value):
        return {field.name: _json_value(getattr(value, field.name)) for field in fields(value)}
    if isinstance(value, tuple):
        return [_json_value(item) for item in value]
    if isinstance(value, frozenset):
        return sorted(_json_value(item) for item in value)
    if isinstance(value, dict):
        return {str(key): _json_value(item) for key, item in value.items()}
    return value
