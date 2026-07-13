"""Offline reduction of sealed run evidence into typed MemoryAudit outcomes."""

from __future__ import annotations

from agent_memory_lab.models.agent import AgentPhaseResult
from agent_memory_lab.models.audit import (
    MemoryAuditBoundaryEvidence,
    MemoryAuditEvidenceKind,
    MemoryAuditResult,
    MemoryAuditStatus,
    MemoryAuditVerdict,
)
from agent_memory_lab.models.execution import FinalizationEvidence
from agent_memory_lab.models.memory import AppliedMemorySetupRecord
from agent_memory_lab.models.outcomes import (
    BenchmarkRunDisposition,
    BenchmarkRunIncident,
    BenchmarkRunOutcome,
    CodingTaskResult,
    CompletedBenchmarkRun,
    EffectiveCodingTaskResult,
    EffectiveCompletedBenchmarkRun,
    EffectiveFailedAt,
    FailedAt,
    FailedBetweenPositions,
    IncidentActor,
    MechanismFailed,
    MechanismFailurePhase,
    ProtocolActor,
    ProtocolFailed,
    TerminalCodingTaskFailureEvent,
    derive_effective_benchmark_run_outcome,
    derive_effective_coding_task_results,
)
from agent_memory_lab.models.run_records import (
    AttemptRecord,
    PartialAttemptRecord,
    PositionReached,
    PositionSealed,
    RunRecordEnvelope,
)


class MemoryAudit:
    def audit(
        self,
        *,
        benchmark_run_id: str,
        raw_results: tuple[CodingTaskResult, ...],
        raw_run_outcome: BenchmarkRunOutcome,
        boundary_evidence: tuple[MemoryAuditBoundaryEvidence, ...],
        run_records: tuple[RunRecordEnvelope, ...] = (),
        incidents: dict[str, BenchmarkRunIncident] | None = None,
        expected_mechanism_id: str | None = None,
    ) -> MemoryAuditResult:
        if not benchmark_run_id:
            raise ValueError("benchmark_run_id must not be empty")
        record_problem = self._record_problem(
            run_records, expected_mechanism_id=expected_mechanism_id
        )
        if record_problem is not None:
            verdict = MemoryAuditVerdict(
                benchmark_run_id,
                MemoryAuditStatus.RECORD_INVALID,
                IncidentActor.INFRASTRUCTURE,
                BenchmarkRunDisposition.INFRASTRUCTURE_INVALID,
                None,
                record_problem,
            )
            return self._without_protocol_reduction(
                verdict, raw_results, raw_run_outcome, incidents or {}
            )
        recorded_boundary_evidence = tuple(
            envelope.payload
            for envelope in run_records
            if isinstance(envelope.payload, MemoryAuditBoundaryEvidence)
        )
        all_boundary_evidence = boundary_evidence + recorded_boundary_evidence
        if not all_boundary_evidence:
            verdict = MemoryAuditVerdict(
                benchmark_run_id,
                MemoryAuditStatus.CLEAN,
                None,
                BenchmarkRunDisposition.SCORED,
                None,
                None,
            )
            return self._without_protocol_reduction(
                verdict, raw_results, raw_run_outcome, incidents or {}
            )

        primary = min(
            all_boundary_evidence,
            key=lambda evidence: evidence.task_position or 1,
        )
        earliest = primary.task_position or 1
        if primary.kind is MemoryAuditEvidenceKind.CROSS_RUN_CONTAMINATION:
            verdict = MemoryAuditVerdict(
                benchmark_run_id,
                MemoryAuditStatus.CONTAMINATED,
                primary.actor,
                BenchmarkRunDisposition.EXPERIMENT_CONTAMINATED,
                earliest,
                primary.reason,
            )
            return self._without_protocol_reduction(
                verdict, raw_results, raw_run_outcome, incidents or {}
            )
        if primary.actor not in {
            IncidentActor.CANDIDATE,
            IncidentActor.MECHANISM,
            IncidentActor.UNKNOWN,
        }:
            verdict = MemoryAuditVerdict(
                benchmark_run_id,
                MemoryAuditStatus.RECORD_INVALID,
                primary.actor,
                BenchmarkRunDisposition.INFRASTRUCTURE_INVALID,
                earliest,
                primary.reason,
            )
            return self._without_protocol_reduction(
                verdict, raw_results, raw_run_outcome, incidents or {}
            )
        verdict = MemoryAuditVerdict(
            benchmark_run_id,
            MemoryAuditStatus.PROTOCOL_VIOLATION,
            primary.actor,
            BenchmarkRunDisposition.SCORED,
            earliest,
            primary.reason,
        )
        effective_results = derive_effective_coding_task_results(
            raw_results,
            earliest_affected_task_position=earliest,
            actor=ProtocolActor(primary.actor),
            reason=primary.reason,
        )
        effective_run_outcome = FailedAt(earliest, effective_results[earliest - 1].outcome)
        return MemoryAuditResult(
            verdict,
            raw_results,
            raw_run_outcome,
            effective_results,
            EffectiveFailedAt(effective_run_outcome.task_position, effective_run_outcome.outcome),
        )

    def _without_protocol_reduction(
        self,
        verdict: MemoryAuditVerdict,
        raw_results: tuple[CodingTaskResult, ...],
        raw_run_outcome: BenchmarkRunOutcome,
        incidents: dict[str, BenchmarkRunIncident],
    ) -> MemoryAuditResult:
        effective_results = tuple(
            EffectiveCodingTaskResult(
                result.task_position, result.first_green_attempt, result.outcome
            )
            for result in raw_results
        )
        if isinstance(raw_run_outcome, CompletedBenchmarkRun):
            effective_run_outcome = EffectiveCompletedBenchmarkRun()
        elif isinstance(raw_run_outcome, FailedAt):
            effective_run_outcome = EffectiveFailedAt(
                raw_run_outcome.task_position, raw_run_outcome.outcome
            )
        elif isinstance(raw_run_outcome, FailedBetweenPositions):
            effective_run_outcome = derive_effective_benchmark_run_outcome(
                raw_run_outcome, incidents
            )
            incident_outcome = effective_run_outcome.outcome
            if not isinstance(incident_outcome, ProtocolFailed):
                raise TypeError("FailedBetweenPositions must reduce to ProtocolFailed")
            effective_results = derive_effective_coding_task_results(
                raw_results,
                earliest_affected_task_position=effective_run_outcome.task_position,
                actor=incident_outcome.actor,
                reason=incident_outcome.reason,
            )
        else:
            raise TypeError(f"unsupported BenchmarkRunOutcome: {type(raw_run_outcome).__name__}")
        return MemoryAuditResult(
            verdict,
            raw_results,
            raw_run_outcome,
            effective_results,
            effective_run_outcome,
        )

    def _record_problem(
        self,
        records: tuple[RunRecordEnvelope, ...],
        *,
        expected_mechanism_id: str | None,
    ) -> str | None:
        if not records:
            return None
        reached = {
            envelope.payload.task_position
            for envelope in records
            if isinstance(envelope.payload, PositionReached)
        }
        sealed = {
            envelope.payload.task_position
            for envelope in records
            if isinstance(envelope.payload, PositionSealed)
        }
        if reached != sealed:
            return "MemoryAudit requires every reached position to be sealed"
        sequence_numbers = [envelope.sequence_number for envelope in records]
        if sequence_numbers != list(range(1, len(records) + 1)):
            return "run records are not a consecutive append-only sequence"
        setup_records = [
            envelope.payload
            for envelope in records
            if isinstance(envelope.payload, AppliedMemorySetupRecord)
        ]
        if expected_mechanism_id is not None and any(
            setup.mechanism_id != expected_mechanism_id for setup in setup_records
        ):
            return "recorded memory setup identity differs from the expected mechanism"
        sessions_by_position: dict[int, set[str]] = {}
        finalized_by_position: dict[int, str] = {}
        finalization_failed_positions: set[int] = set()
        for envelope in records:
            if envelope.task_position is None:
                continue
            if isinstance(envelope.payload, (AttemptRecord, PartialAttemptRecord)):
                sessions_by_position.setdefault(envelope.task_position, set()).add(
                    envelope.payload.agent_result.agent_session_id
                )
            elif isinstance(envelope.payload, AgentPhaseResult):
                sessions_by_position.setdefault(envelope.task_position, set()).add(
                    envelope.payload.agent_session_id
                )
            elif isinstance(envelope.payload, FinalizationEvidence):
                finalized_by_position[envelope.task_position] = (
                    envelope.payload.session_summary.agent_session_id
                )
            elif (
                isinstance(envelope.payload, TerminalCodingTaskFailureEvent)
                and isinstance(envelope.payload.failure, MechanismFailed)
                and envelope.payload.failure.phase is MechanismFailurePhase.FINALIZATION
            ):
                finalization_failed_positions.add(envelope.task_position)
        if any(len(session_ids) != 1 for session_ids in sessions_by_position.values()):
            return "Attempts within one CodingTask did not preserve one agent session"
        stable_sessions = {
            position: next(iter(session_ids))
            for position, session_ids in sessions_by_position.items()
        }
        if len(set(stable_sessions.values())) != len(stable_sessions):
            return "different CodingTasks reused an agent session"
        for position, session_id in stable_sessions.items():
            finalized_session_id = finalized_by_position.get(position)
            if finalized_session_id is None:
                if position not in finalization_failed_positions:
                    return "finalization session identity differs from Agent phase evidence"
            elif finalized_session_id != session_id:
                return "finalization session identity differs from Agent phase evidence"
        return None
