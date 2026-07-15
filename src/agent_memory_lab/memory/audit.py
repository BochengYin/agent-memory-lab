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
from agent_memory_lab.models.lifecycle import (
    DeadlinePolicyField,
    LifecyclePhaseEvidence,
    LifecycleTerminationReason,
)
from agent_memory_lab.models.memory import AppliedMemorySetupRecord
from agent_memory_lab.models.memory_observation import (
    MemoryObservationEvidence,
    MemoryObservationPoint,
)
from agent_memory_lab.models.outcomes import (
    BenchmarkRunDisposition,
    BenchmarkRunIncident,
    BenchmarkRunOutcome,
    CodingTaskResult,
    EffectiveBenchmarkRunOutcome,
    EffectiveCodingTaskResult,
    EffectiveFailedAt,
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


def derive_effective_outcomes_from_audit(
    *,
    verdict: MemoryAuditVerdict,
    raw_results: tuple[CodingTaskResult, ...],
    raw_run_outcome: BenchmarkRunOutcome,
    incidents: dict[str, BenchmarkRunIncident] | None = None,
) -> tuple[tuple[EffectiveCodingTaskResult, ...], EffectiveBenchmarkRunOutcome]:
    """Canonical raw + audit verdict reduction used by audit and summary validation."""

    incidents_by_id = dict(incidents or {})
    if verdict.status is MemoryAuditStatus.PROTOCOL_VIOLATION:
        if (
            verdict.disposition is not BenchmarkRunDisposition.SCORED
            or verdict.actor
            not in {
                IncidentActor.CANDIDATE,
                IncidentActor.MECHANISM,
                IncidentActor.UNKNOWN,
            }
            or verdict.earliest_affected_task_position is None
            or not verdict.reason
        ):
            raise ValueError("protocol-violation MemoryAudit verdict is incomplete")
        effective_results = derive_effective_coding_task_results(
            raw_results,
            earliest_affected_task_position=(verdict.earliest_affected_task_position),
            actor=ProtocolActor(verdict.actor),
            reason=verdict.reason,
        )
        effective_run_outcome = EffectiveFailedAt(
            verdict.earliest_affected_task_position,
            effective_results[verdict.earliest_affected_task_position - 1].outcome,
        )
        return effective_results, effective_run_outcome

    effective_results = tuple(
        EffectiveCodingTaskResult(
            result.task_position,
            result.first_green_attempt,
            result.outcome,
        )
        for result in raw_results
    )
    effective_run_outcome = derive_effective_benchmark_run_outcome(
        raw_run_outcome,
        incidents_by_id,
    )
    if isinstance(raw_run_outcome, FailedBetweenPositions):
        incident_outcome = effective_run_outcome.outcome
        if not isinstance(incident_outcome, ProtocolFailed):
            raise TypeError("FailedBetweenPositions must reduce to ProtocolFailed")
        effective_results = derive_effective_coding_task_results(
            raw_results,
            earliest_affected_task_position=effective_run_outcome.task_position,
            actor=incident_outcome.actor,
            reason=incident_outcome.reason,
        )
    return effective_results, effective_run_outcome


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
        incidents_by_id = dict(incidents or {})
        for envelope in run_records:
            payload = envelope.payload
            if not isinstance(payload, BenchmarkRunIncident):
                continue
            existing = incidents_by_id.get(payload.incident_id)
            if existing is not None and existing != payload:
                raise ValueError(f"conflicting BenchmarkRunIncident id: {payload.incident_id}")
            incidents_by_id[payload.incident_id] = payload
        record_problem = self._record_problem(run_records)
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
                verdict, raw_results, raw_run_outcome, incidents_by_id
            )
        recorded_boundary_evidence = tuple(
            envelope.payload
            for envelope in run_records
            if isinstance(envelope.payload, MemoryAuditBoundaryEvidence)
        )
        derived_boundary_evidence = self._derive_boundary_evidence(
            run_records,
            expected_mechanism_id=expected_mechanism_id,
        )
        all_boundary_evidence = (
            boundary_evidence + recorded_boundary_evidence + derived_boundary_evidence
        )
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
                verdict, raw_results, raw_run_outcome, incidents_by_id
            )

        contamination_evidence = tuple(
            evidence
            for evidence in all_boundary_evidence
            if evidence.kind is MemoryAuditEvidenceKind.CROSS_RUN_CONTAMINATION
        )
        if contamination_evidence:
            primary = min(
                contamination_evidence,
                key=lambda evidence: evidence.task_position or 1,
            )
            earliest = primary.task_position or 1
            verdict = MemoryAuditVerdict(
                benchmark_run_id,
                MemoryAuditStatus.CONTAMINATED,
                primary.actor,
                BenchmarkRunDisposition.EXPERIMENT_CONTAMINATED,
                earliest,
                primary.reason,
            )
            return self._without_protocol_reduction(
                verdict, raw_results, raw_run_outcome, incidents_by_id
            )
        primary = min(
            all_boundary_evidence,
            key=lambda evidence: evidence.task_position or 1,
        )
        earliest = primary.task_position or 1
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
                verdict, raw_results, raw_run_outcome, incidents_by_id
            )
        verdict = MemoryAuditVerdict(
            benchmark_run_id,
            MemoryAuditStatus.PROTOCOL_VIOLATION,
            primary.actor,
            BenchmarkRunDisposition.SCORED,
            earliest,
            primary.reason,
        )
        effective_results, effective_run_outcome = derive_effective_outcomes_from_audit(
            verdict=verdict,
            raw_results=raw_results,
            raw_run_outcome=raw_run_outcome,
            incidents=incidents_by_id,
        )
        return MemoryAuditResult(
            verdict,
            raw_results,
            raw_run_outcome,
            effective_results,
            effective_run_outcome,
        )

    def _without_protocol_reduction(
        self,
        verdict: MemoryAuditVerdict,
        raw_results: tuple[CodingTaskResult, ...],
        raw_run_outcome: BenchmarkRunOutcome,
        incidents: dict[str, BenchmarkRunIncident],
    ) -> MemoryAuditResult:
        effective_results, effective_run_outcome = derive_effective_outcomes_from_audit(
            verdict=verdict,
            raw_results=raw_results,
            raw_run_outcome=raw_run_outcome,
            incidents=incidents,
        )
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
            ) or (
                isinstance(envelope.payload, LifecyclePhaseEvidence)
                and envelope.payload.policy_field is DeadlinePolicyField.FINALIZATION
                and envelope.payload.termination_reason is not LifecycleTerminationReason.COMPLETED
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

    def _derive_boundary_evidence(
        self,
        records: tuple[RunRecordEnvelope, ...],
        *,
        expected_mechanism_id: str | None,
    ) -> tuple[MemoryAuditBoundaryEvidence, ...]:
        evidence: list[MemoryAuditBoundaryEvidence] = []
        for envelope in records:
            payload = envelope.payload
            if (
                isinstance(payload, AppliedMemorySetupRecord)
                and expected_mechanism_id is not None
                and payload.mechanism_id != expected_mechanism_id
            ):
                evidence.append(
                    MemoryAuditBoundaryEvidence(
                        evidence_id=f"{envelope.record_id}:mechanism-identity-mismatch",
                        kind=MemoryAuditEvidenceKind.MECHANISM_IDENTITY_MISMATCH,
                        actor=IncidentActor.MECHANISM,
                        reason=(
                            f"recorded memory setup identity {payload.mechanism_id!r} "
                            f"differs from trusted mechanism {expected_mechanism_id!r}"
                        ),
                        task_position=envelope.task_position,
                    )
                )
            if not (
                isinstance(payload, MemoryObservationEvidence)
                and payload.observation_point is MemoryObservationPoint.AFTER_CLEANUP
            ):
                continue
            for surface_index, surface in enumerate(payload.snapshot.surfaces):
                if not surface.present:
                    continue
                evidence.append(
                    MemoryAuditBoundaryEvidence(
                        evidence_id=(f"{envelope.record_id}:stale-managed-surface:{surface_index}"),
                        kind=MemoryAuditEvidenceKind.MANAGED_SURFACE_TAMPERING,
                        actor=IncidentActor.UNKNOWN,
                        reason=(
                            f"managed memory surface {surface.contribution_id!r} "
                            "remained after cleanup"
                        ),
                        task_position=payload.task_position,
                    )
                )
        return tuple(evidence)
