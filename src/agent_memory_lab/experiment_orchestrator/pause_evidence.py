"""Strict validation for neutral formal BenchmarkRun pause record graphs."""

from __future__ import annotations

from dataclasses import dataclass, field

from agent_memory_lab.models.audit import MemoryAuditBoundaryEvidence, MemoryAuditVerdict
from agent_memory_lab.models.candidate_evidence import AttemptCandidateEvidence
from agent_memory_lab.models.lifecycle import (
    DeadlinePolicyField,
    LifecyclePhaseEvidence,
    LifecycleTerminationReason,
)
from agent_memory_lab.models.memory import (
    MemoryCleanupRecord,
    MemoryCleanupStatus,
    validate_stable_identifier,
)
from agent_memory_lab.models.memory_observation import MemoryObservationEvidence
from agent_memory_lab.models.metrics import RunRecordSourceSeal
from agent_memory_lab.models.outcomes import (
    BenchmarkRunDisposition,
    BenchmarkRunIncident,
    CodingTaskResult,
    Completed,
    CompletedBenchmarkRun,
    FailedAt,
    FailedBetweenPositions,
    IncidentActor,
    RunAbort,
    TerminalCodingTaskFailureEvent,
)
from agent_memory_lab.models.regressions import ScenarioRegressionLedger
from agent_memory_lab.models.run_records import (
    AgentPhaseClosePartialRecord,
    BenchmarkRunPauseEvidence,
    BenchmarkRunPauseRequest,
    BenchmarkRunPauseSeam,
    BenchmarkRunSummaryCommitment,
    EmergencyEnvironmentCleanupEvidence,
    EnvironmentCloseEvidence,
    EnvironmentResourceDisposition,
    PartialAttemptRecord,
    PolicyResolutionRecord,
    PositionReached,
    PositionSealed,
    RunRecordEnvelope,
)
from agent_memory_lab.run_records.source_seal import build_run_record_source_seal


class NeutralPausedRecordGraphError(ValueError):
    """A records prefix is not one canonical neutral BenchmarkRun pause graph."""


_FORBIDDEN_NEUTRAL_PAUSE_PAYLOAD_TYPES = {
    BenchmarkRunDisposition,
    BenchmarkRunIncident,
    BenchmarkRunSummaryCommitment,
    CompletedBenchmarkRun,
    FailedAt,
    FailedBetweenPositions,
    MemoryAuditBoundaryEvidence,
    MemoryAuditVerdict,
    PartialAttemptRecord,
    RunAbort,
    ScenarioRegressionLedger,
    TerminalCodingTaskFailureEvent,
}

_REACHED_CLOSING_PAYLOAD_TYPES = {
    AgentPhaseClosePartialRecord,
    AttemptCandidateEvidence,
    BenchmarkRunPauseEvidence,
    EmergencyEnvironmentCleanupEvidence,
    EnvironmentCloseEvidence,
    LifecyclePhaseEvidence,
    MemoryCleanupRecord,
    MemoryObservationEvidence,
    PositionSealed,
}


@dataclass(frozen=True)
class ValidatedNeutralPausedRecordGraph:
    """Canonical commitments and terminal evidence recovered from a neutral pause."""

    request: BenchmarkRunPauseRequest
    evidence: BenchmarkRunPauseEvidence
    source_seal: RunRecordSourceSeal
    closing_prefix: RunRecordSourceSeal
    isolation_proven: bool
    records: tuple[RunRecordEnvelope, ...] = field(repr=False, compare=False)


@dataclass(frozen=True)
class _PositionGraph:
    reached: tuple[int, ...]
    reached_indices: dict[int, int] = field(repr=False)
    sealed_indices: dict[int, int] = field(repr=False)
    result_indices: dict[int, int] = field(repr=False)


def validate_neutral_paused_record_graph(
    records: tuple[RunRecordEnvelope, ...],
    *,
    expected_run_id: str,
    expected_seam: BenchmarkRunPauseSeam,
    expected_closing_prefix: RunRecordSourceSeal | None = None,
) -> ValidatedNeutralPausedRecordGraph:
    """Validate one exact neutral pause graph without requiring resumable isolation.

    This validator reconstructs the durable pause claim from the record graph.  It
    deliberately does not reduce CodingTask or BenchmarkRun outcomes: a neutral pause
    cannot coexist with any run failure, disposition, audit, or final summary record.
    """

    if type(records) is not tuple or any(type(item) is not RunRecordEnvelope for item in records):
        raise TypeError("records must contain exact RunRecordEnvelope values")
    validate_stable_identifier("expected_run_id", expected_run_id)
    if type(expected_seam) is not BenchmarkRunPauseSeam:
        raise TypeError("expected_seam must be a BenchmarkRunPauseSeam")
    if expected_closing_prefix is not None and type(expected_closing_prefix) is not (
        RunRecordSourceSeal
    ):
        raise TypeError("expected_closing_prefix must be a RunRecordSourceSeal or None")
    try:
        source_seal = build_run_record_source_seal(records)
    except (TypeError, ValueError) as error:
        raise NeutralPausedRecordGraphError(
            "pause records are not a canonical source prefix"
        ) from error
    if any(type(item.payload) in _FORBIDDEN_NEUTRAL_PAUSE_PAYLOAD_TYPES for item in records):
        raise NeutralPausedRecordGraphError(
            "neutral pause records contain a forbidden failure or finalization payload"
        )

    request_index, request_record = _exactly_one_record(
        records,
        BenchmarkRunPauseRequest,
        "pause request",
    )
    evidence_index, evidence_record = _exactly_one_record(
        records,
        BenchmarkRunPauseEvidence,
        "pause evidence seal",
    )
    request = request_record.payload
    evidence = evidence_record.payload
    assert type(request) is BenchmarkRunPauseRequest
    assert type(evidence) is BenchmarkRunPauseEvidence
    if request_index >= evidence_index:
        raise NeutralPausedRecordGraphError("pause request must precede pause evidence")
    if evidence.request != request:
        raise NeutralPausedRecordGraphError("pause evidence does not bind the recorded request")
    if request.benchmark_run_id != expected_run_id:
        raise NeutralPausedRecordGraphError("pause request BenchmarkRun identity drifted")
    if request.seam is not expected_seam:
        raise NeutralPausedRecordGraphError("pause request lifecycle seam drifted")

    expected_task_position = (
        None
        if expected_seam is BenchmarkRunPauseSeam.BEFORE_CODING_TASK
        else request.target_task_position
    )
    if (
        request_record.task_position != expected_task_position
        or evidence_record.task_position != expected_task_position
    ):
        raise NeutralPausedRecordGraphError(
            "pause request and evidence envelope positions do not match the lifecycle seam"
        )

    closing_prefix = build_run_record_source_seal(records[: request_index + 1])
    if expected_closing_prefix is not None and closing_prefix != expected_closing_prefix:
        raise NeutralPausedRecordGraphError("pause closing records prefix commitment drifted")

    policy_record = _validate_policy_and_lifecycle_graph(records, request_index=request_index)
    positions = _validate_position_graph(
        records,
        request=request,
        request_index=request_index,
        evidence_index=evidence_index,
    )
    _validate_task_scoped_records(records, positions=positions)
    cleanup_by_position, close_by_position = _validate_position_teardown_graph(
        records,
        positions=positions,
        policy_record=policy_record,
    )
    _validate_closing_suffix(
        records,
        request=request,
        evidence=evidence,
        request_index=request_index,
        evidence_index=evidence_index,
        positions=positions,
        cleanup_by_position=cleanup_by_position,
        close_by_position=close_by_position,
    )
    emergency = _validate_emergency_cleanup_order(
        records,
        request=request,
        evidence_index=evidence_index,
        positions=positions,
    )
    isolation_proven = evidence.isolation_proven and (
        _normal_position_teardown_proves_isolation(positions, close_by_position)
        or (emergency is not None and emergency.resource_cleanup_safe)
    )
    return ValidatedNeutralPausedRecordGraph(
        request=request,
        evidence=evidence,
        source_seal=source_seal,
        closing_prefix=closing_prefix,
        isolation_proven=isolation_proven,
        records=records,
    )


def require_isolated_neutral_paused_record_graph(
    records: tuple[RunRecordEnvelope, ...],
    *,
    expected_run_id: str,
    expected_seam: BenchmarkRunPauseSeam,
    expected_closing_prefix: RunRecordSourceSeal | None = None,
) -> ValidatedNeutralPausedRecordGraph:
    """Validate a neutral pause and require cleanup evidence safe for later resume."""

    validated = validate_neutral_paused_record_graph(
        records,
        expected_run_id=expected_run_id,
        expected_seam=expected_seam,
        expected_closing_prefix=expected_closing_prefix,
    )
    if not validated.isolation_proven:
        raise NeutralPausedRecordGraphError(
            "neutral pause records do not prove environment isolation"
        )
    return validated


def _exactly_one_record(
    records: tuple[RunRecordEnvelope, ...],
    payload_type: type[object],
    label: str,
) -> tuple[int, RunRecordEnvelope]:
    matches = tuple(
        (index, item) for index, item in enumerate(records) if type(item.payload) is payload_type
    )
    if len(matches) != 1:
        raise NeutralPausedRecordGraphError(f"neutral pause records require exactly one {label}")
    return matches[0]


def _validate_policy_and_lifecycle_graph(
    records: tuple[RunRecordEnvelope, ...],
    *,
    request_index: int,
) -> PolicyResolutionRecord:
    policy_index, policy_envelope = _exactly_one_record(
        records,
        PolicyResolutionRecord,
        "policy resolution",
    )
    policy = policy_envelope.payload
    assert type(policy) is PolicyResolutionRecord
    if policy_envelope.task_position is not None or policy_index >= request_index:
        raise NeutralPausedRecordGraphError(
            "policy resolution must be a run-level record before the pause request"
        )

    lifecycle_records = tuple(
        (index, envelope, envelope.payload)
        for index, envelope in enumerate(records)
        if type(envelope.payload) is LifecyclePhaseEvidence
    )
    evidence_ids = tuple(evidence.evidence_id for _, _, evidence in lifecycle_records)
    phase_instance_ids = tuple(evidence.phase_instance_id for _, _, evidence in lifecycle_records)
    if len(evidence_ids) != len(set(evidence_ids)) or len(phase_instance_ids) != len(
        set(phase_instance_ids)
    ):
        raise NeutralPausedRecordGraphError("lifecycle evidence identities must be unique")
    for index, envelope, lifecycle in lifecycle_records:
        if index <= policy_index:
            raise NeutralPausedRecordGraphError(
                "lifecycle evidence cannot precede policy resolution"
            )
        if envelope.task_position != lifecycle.task_position:
            raise NeutralPausedRecordGraphError("lifecycle evidence envelope position drifted")
        if lifecycle.policy_resolution_id != policy.policy_resolution_id:
            raise NeutralPausedRecordGraphError(
                "lifecycle evidence policy resolution identity drifted"
            )
        try:
            lifecycle.validate_against(policy.policies)
        except ValueError as error:
            raise NeutralPausedRecordGraphError(
                "lifecycle evidence does not match resolved policy"
            ) from error
    return policy


def _validate_position_graph(
    records: tuple[RunRecordEnvelope, ...],
    *,
    request: BenchmarkRunPauseRequest,
    request_index: int,
    evidence_index: int,
) -> _PositionGraph:
    reached_records = tuple(
        (index, envelope)
        for index, envelope in enumerate(records)
        if type(envelope.payload) is PositionReached
    )
    sealed_records = tuple(
        (index, envelope)
        for index, envelope in enumerate(records)
        if type(envelope.payload) is PositionSealed
    )
    for _, envelope in (*reached_records, *sealed_records):
        marker = envelope.payload
        if envelope.task_position != marker.task_position:
            raise NeutralPausedRecordGraphError(
                "position marker envelope does not match its payload"
            )

    target_reached = request.seam is not BenchmarkRunPauseSeam.BEFORE_CODING_TASK
    expected_reached = tuple(range(1, request.target_task_position + (1 if target_reached else 0)))
    reached = tuple(envelope.payload.task_position for _, envelope in reached_records)
    sealed = tuple(envelope.payload.task_position for _, envelope in sealed_records)
    if reached != expected_reached:
        raise NeutralPausedRecordGraphError(
            "pause records do not contain the exact consecutive reached-position prefix"
        )
    if sealed != reached:
        raise NeutralPausedRecordGraphError(
            "neutral pause requires every reached position to be sealed"
        )
    reached_indices = {envelope.payload.task_position: index for index, envelope in reached_records}
    sealed_indices = {envelope.payload.task_position: index for index, envelope in sealed_records}
    for position in reached:
        if reached_indices[position] >= sealed_indices[position]:
            raise NeutralPausedRecordGraphError("PositionSealed must follow its PositionReached")
        if position > 1 and sealed_indices[position - 1] >= reached_indices[position]:
            raise NeutralPausedRecordGraphError(
                "each PositionReached must follow the prior PositionSealed"
            )

    results = tuple(
        (index, envelope, envelope.payload)
        for index, envelope in enumerate(records)
        if type(envelope.payload) is CodingTaskResult
    )
    if tuple(result.task_position for _, _, result in results) != (
        request.completed_task_positions
    ):
        raise NeutralPausedRecordGraphError(
            "neutral pause requires an exact completed CodingTask result prefix"
        )
    result_indices: dict[int, int] = {}
    for index, envelope, result in results:
        if envelope.task_position != result.task_position:
            raise NeutralPausedRecordGraphError(
                "CodingTaskResult envelope position does not match its payload"
            )
        if type(result.outcome) is not Completed:
            raise NeutralPausedRecordGraphError(
                "a neutral pause cannot follow a failed CodingTask result"
            )
        if not (
            reached_indices[result.task_position] < index < sealed_indices[result.task_position]
        ):
            raise NeutralPausedRecordGraphError("CodingTaskResult is outside its position journal")
        result_indices[result.task_position] = index

    if target_reached:
        target = request.target_task_position
        if not (reached_indices[target] < request_index < evidence_index < sealed_indices[target]):
            raise NeutralPausedRecordGraphError(
                "reached pause records are outside the target position journal"
            )
    else:
        if reached and request_index <= sealed_indices[reached[-1]]:
            raise NeutralPausedRecordGraphError(
                "before-CodingTask pause must follow the sealed completed prefix"
            )
    return _PositionGraph(
        reached=reached,
        reached_indices=reached_indices,
        sealed_indices=sealed_indices,
        result_indices=result_indices,
    )


def _validate_task_scoped_records(
    records: tuple[RunRecordEnvelope, ...],
    *,
    positions: _PositionGraph,
) -> None:
    for index, record in enumerate(records):
        task_position = record.task_position
        if task_position is None:
            continue
        if task_position not in positions.reached_indices:
            raise NeutralPausedRecordGraphError(
                "task-scoped evidence exists without a reached position"
            )
        if not (
            positions.reached_indices[task_position]
            <= index
            <= positions.sealed_indices[task_position]
        ):
            raise NeutralPausedRecordGraphError(
                "task-scoped evidence is outside its reached position journal"
            )


def _validate_position_teardown_graph(
    records: tuple[RunRecordEnvelope, ...],
    *,
    positions: _PositionGraph,
    policy_record: PolicyResolutionRecord,
) -> tuple[dict[int, MemoryCleanupRecord], dict[int, EnvironmentCloseEvidence]]:
    cleanup_records = tuple(
        (index, envelope, envelope.payload)
        for index, envelope in enumerate(records)
        if type(envelope.payload) is MemoryCleanupRecord
    )
    close_records = tuple(
        (index, envelope, envelope.payload)
        for index, envelope in enumerate(records)
        if type(envelope.payload) is EnvironmentCloseEvidence
    )
    cleanup_positions = tuple(envelope.task_position for _, envelope, _ in cleanup_records)
    close_positions = tuple(close.task_position for _, _, close in close_records)
    if cleanup_positions != positions.reached:
        raise NeutralPausedRecordGraphError(
            "neutral pause requires exactly one cleanup record for every reached position"
        )
    if close_positions != positions.reached:
        raise NeutralPausedRecordGraphError(
            "neutral pause requires exactly one environment close for every reached position"
        )

    lifecycle_by_id = {
        envelope.payload.evidence_id: (index, envelope.payload)
        for index, envelope in enumerate(records)
        if type(envelope.payload) is LifecyclePhaseEvidence
    }
    consumed_phase_ids: set[str] = set()
    cleanup_by_position: dict[int, MemoryCleanupRecord] = {}
    close_by_position: dict[int, EnvironmentCloseEvidence] = {}
    cleanup_entries = {
        envelope.task_position: (index, cleanup) for index, envelope, cleanup in cleanup_records
    }
    close_entries = {close.task_position: (index, close) for index, _, close in close_records}
    for position in positions.reached:
        cleanup_index, cleanup = cleanup_entries[position]
        close_index, close = close_entries[position]
        if not (
            positions.reached_indices[position]
            < cleanup_index
            < close_index
            < positions.sealed_indices[position]
        ):
            raise NeutralPausedRecordGraphError(
                "cleanup and environment close are not ordered inside their position"
            )
        cleanup_phase_index, cleanup_phase = _require_lifecycle_reference(
            lifecycle_by_id,
            cleanup.phase_evidence_id,
            expected_field=DeadlinePolicyField.MEMORY_CLEANUP,
            expected_position=position,
            domain_index=cleanup_index,
            label="memory cleanup",
        )
        del cleanup_phase_index
        if cleanup.status is MemoryCleanupStatus.CLEANUP_FAILED:
            if cleanup_phase.termination_reason is LifecycleTerminationReason.COMPLETED:
                raise NeutralPausedRecordGraphError(
                    "failed memory cleanup references a completed lifecycle phase"
                )
        elif cleanup_phase.termination_reason is not LifecycleTerminationReason.COMPLETED:
            raise NeutralPausedRecordGraphError(
                "successful memory cleanup references a failed lifecycle phase"
            )
        consumed_phase_ids.add(cleanup.phase_evidence_id)

        if close.phase_evidence_id is not None:
            _, close_phase = _require_lifecycle_reference(
                lifecycle_by_id,
                close.phase_evidence_id,
                expected_field=DeadlinePolicyField.ENVIRONMENT_CLOSE,
                expected_position=position,
                domain_index=close_index,
                label="environment close",
            )
            if close.resource_disposition is EnvironmentResourceDisposition.DESTROYED:
                if close_phase.termination_reason is not LifecycleTerminationReason.COMPLETED:
                    raise NeutralPausedRecordGraphError(
                        "destroyed environment references a failed close lifecycle phase"
                    )
            elif (
                close_phase.termination_reason is LifecycleTerminationReason.COMPLETED
                or close_phase.attribution is not IncidentActor.INFRASTRUCTURE
            ):
                raise NeutralPausedRecordGraphError(
                    "unproven environment close requires failed infrastructure evidence"
                )
            consumed_phase_ids.add(close.phase_evidence_id)
        if len(consumed_phase_ids) != (2 * (position - 1) + 2):
            raise NeutralPausedRecordGraphError(
                "cleanup and environment close lifecycle evidence cannot be reused"
            )
        if position in positions.result_indices and not (
            close_index < positions.result_indices[position] < positions.sealed_indices[position]
        ):
            raise NeutralPausedRecordGraphError(
                "completed CodingTask result must follow environment close"
            )
        cleanup_by_position[position] = cleanup
        close_by_position[position] = close

    del policy_record  # Lifecycle policy binding was validated before domain references.
    return cleanup_by_position, close_by_position


def _require_lifecycle_reference(
    lifecycle_by_id: dict[str, tuple[int, LifecyclePhaseEvidence]],
    evidence_id: str,
    *,
    expected_field: DeadlinePolicyField,
    expected_position: int,
    domain_index: int,
    label: str,
) -> tuple[int, LifecyclePhaseEvidence]:
    try:
        phase_index, phase = lifecycle_by_id[evidence_id]
    except KeyError as error:
        raise NeutralPausedRecordGraphError(f"{label} lifecycle phase id is absent") from error
    if phase_index >= domain_index:
        raise NeutralPausedRecordGraphError(
            f"{label} lifecycle phase must precede its domain record"
        )
    if phase.task_position != expected_position or phase.policy_field is not expected_field:
        raise NeutralPausedRecordGraphError(
            f"{label} lifecycle phase identity or policy field drifted"
        )
    return phase_index, phase


def _validate_closing_suffix(
    records: tuple[RunRecordEnvelope, ...],
    *,
    request: BenchmarkRunPauseRequest,
    evidence: BenchmarkRunPauseEvidence,
    request_index: int,
    evidence_index: int,
    positions: _PositionGraph,
    cleanup_by_position: dict[int, MemoryCleanupRecord],
    close_by_position: dict[int, EnvironmentCloseEvidence],
) -> None:
    target = request.target_task_position
    if request.seam is BenchmarkRunPauseSeam.BEFORE_CODING_TASK:
        allowed_types = {
            BenchmarkRunPauseEvidence,
            EmergencyEnvironmentCleanupEvidence,
        }
        if any(
            type(record.payload) not in allowed_types for record in records[request_index + 1 :]
        ):
            raise NeutralPausedRecordGraphError(
                "before-CodingTask pause suffix contains new work or task lifecycle evidence"
            )
        return

    for record in records[request_index + 1 :]:
        if type(record.payload) not in _REACHED_CLOSING_PAYLOAD_TYPES:
            raise NeutralPausedRecordGraphError(
                "pause closing suffix contains new work or a non-closing payload"
            )
        if type(record.payload) is EmergencyEnvironmentCleanupEvidence:
            if record.task_position is not None:
                raise NeutralPausedRecordGraphError("emergency cleanup must be a run-level record")
        elif record.task_position != target:
            raise NeutralPausedRecordGraphError(
                "pause closing suffix escaped the target position journal"
            )

    cleanup = cleanup_by_position[target]
    close = close_by_position[target]
    cleanup_index = _index_of_exact_payload(records, cleanup)
    close_index = _index_of_exact_payload(records, close)
    lifecycle_after_request = tuple(
        (index, record.payload)
        for index, record in enumerate(records)
        if index > request_index and type(record.payload) is LifecyclePhaseEvidence
    )
    expected_phase_ids = {
        cleanup.phase_evidence_id,
        close.phase_evidence_id,
    }
    if (
        None in expected_phase_ids
        or {lifecycle.evidence_id for _, lifecycle in lifecycle_after_request} != expected_phase_ids
    ):
        raise NeutralPausedRecordGraphError(
            "pause closing suffix cleanup/close lifecycle phase ids drifted"
        )
    if any(index >= evidence_index for index, _ in lifecycle_after_request):
        raise NeutralPausedRecordGraphError(
            "cleanup/close lifecycle phase evidence must precede pause evidence"
        )
    if not (request_index < cleanup_index < close_index < evidence_index):
        raise NeutralPausedRecordGraphError(
            "pause request, cleanup, environment close, and evidence are out of order"
        )
    if evidence_index + 1 != positions.sealed_indices[target]:
        raise NeutralPausedRecordGraphError(
            "pause evidence must be immediately sealed at the target position"
        )

    candidate_records = tuple(
        (index, record.payload)
        for index, record in enumerate(records)
        if index > request_index and type(record.payload) is AttemptCandidateEvidence
    )
    if evidence.candidate_evidence is None:
        if candidate_records:
            raise NeutralPausedRecordGraphError(
                "pause evidence omitted candidate evidence present in its closing suffix"
            )
        candidate_matches = False
    else:
        if len(candidate_records) != 1 or candidate_records[0][1] != evidence.candidate_evidence:
            raise NeutralPausedRecordGraphError(
                "pause candidate evidence does not match its durable record"
            )
        candidate_index, candidate = candidate_records[0]
        if not (request_index < candidate_index < cleanup_index):
            raise NeutralPausedRecordGraphError(
                "pause candidate evidence must be sealed before cleanup"
            )
        if candidate.task_position != target or candidate.attempt_number != request.attempt_number:
            raise NeutralPausedRecordGraphError("pause candidate evidence Attempt identity drifted")
        candidate_matches = True

    partial_close_records = tuple(
        (index, record.payload)
        for index, record in enumerate(records)
        if index > request_index and type(record.payload) is AgentPhaseClosePartialRecord
    )
    if len(partial_close_records) > 1:
        raise NeutralPausedRecordGraphError(
            "pause closing suffix has ambiguous partial Agent close evidence"
        )
    if partial_close_records:
        partial_index, partial = partial_close_records[0]
        if request.seam is not BenchmarkRunPauseSeam.AGENT_PHASE_CLOSE:
            raise NeutralPausedRecordGraphError(
                "partial Agent close evidence is outside the Agent close pause seam"
            )
        if not (request_index < partial_index < cleanup_index):
            raise NeutralPausedRecordGraphError("partial Agent close evidence must precede cleanup")
        if partial.task_position != target or not partial.attempt_id.endswith(
            f":attempt-{request.attempt_number}"
        ):
            raise NeutralPausedRecordGraphError(
                "partial Agent close evidence Attempt identity drifted"
            )

    cleanup_complete = cleanup.status is not MemoryCleanupStatus.CLEANUP_FAILED
    agent_boundary = request.seam in {
        BenchmarkRunPauseSeam.AGENT_PHASE_CLOSE,
        BenchmarkRunPauseSeam.AFTER_AGENT_PHASE,
    }
    expected_integrity = close.evidence_integrity and (
        candidate_matches if agent_boundary else evidence.candidate_evidence is None
    )
    if (
        evidence.memory_cleanup_phase_evidence_id != cleanup.phase_evidence_id
        or evidence.environment_close_phase_evidence_id != close.phase_evidence_id
        or evidence.memory_cleanup_complete is not cleanup_complete
        or evidence.environment_closed is not close.environment_closed
        or evidence.credential_state_destroyed is not close.credential_state_destroyed
        or evidence.evidence_integrity is not expected_integrity
    ):
        raise NeutralPausedRecordGraphError(
            "pause evidence does not exactly project cleanup and environment close records"
        )


def _validate_emergency_cleanup_order(
    records: tuple[RunRecordEnvelope, ...],
    *,
    request: BenchmarkRunPauseRequest,
    evidence_index: int,
    positions: _PositionGraph,
) -> EmergencyEnvironmentCleanupEvidence | None:
    emergencies = tuple(
        (index, record)
        for index, record in enumerate(records)
        if type(record.payload) is EmergencyEnvironmentCleanupEvidence
    )
    if len(emergencies) > 1:
        raise NeutralPausedRecordGraphError(
            "neutral pause records contain ambiguous emergency cleanup evidence"
        )
    if not emergencies:
        return None
    emergency_index, emergency_record = emergencies[0]
    last_pause_index = evidence_index
    if request.seam is not BenchmarkRunPauseSeam.BEFORE_CODING_TASK:
        last_pause_index = positions.sealed_indices[request.target_task_position]
    if emergency_record.task_position is not None or emergency_index <= last_pause_index:
        raise NeutralPausedRecordGraphError(
            "emergency cleanup evidence must follow the sealed neutral pause"
        )
    emergency = emergency_record.payload
    assert type(emergency) is EmergencyEnvironmentCleanupEvidence
    return emergency


def _normal_position_teardown_proves_isolation(
    positions: _PositionGraph,
    close_by_position: dict[int, EnvironmentCloseEvidence],
) -> bool:
    """Reconstruct the reusable per-position isolation proof in one place."""

    return (
        bool(positions.reached)
        and tuple(close_by_position) == positions.reached
        and all(
            close_by_position[position].resource_disposition
            in {
                EnvironmentResourceDisposition.NOT_CREATED,
                EnvironmentResourceDisposition.DESTROYED,
            }
            for position in positions.reached
        )
    )


def _index_of_exact_payload(
    records: tuple[RunRecordEnvelope, ...],
    payload: object,
) -> int:
    matches = tuple(index for index, record in enumerate(records) if record.payload is payload)
    if len(matches) != 1:
        raise NeutralPausedRecordGraphError("pause closing domain evidence is absent or ambiguous")
    return matches[0]
