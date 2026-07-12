from __future__ import annotations

from agent_memory_lab.models.outcomes import (
    BenchmarkRunDisposition,
    BenchmarkRunIncident,
    CodingTaskResult,
    Completed,
    Exhausted,
    FailedBetweenPositions,
    IncidentKind,
    MechanismFailed,
    MechanismFailurePhase,
    NotReached,
    ProtocolActor,
    ProtocolFailed,
    TerminalCodingTaskFailureEvent,
    derive_effective_benchmark_run_outcome,
    derive_effective_coding_task_results,
    reduce_terminal_coding_task_outcome,
)


def test_terminal_reducer_uses_class_precedence_then_earliest_sequence() -> None:
    events = (
        TerminalCodingTaskFailureEvent(
            "mechanism-1", 1, MechanismFailed(MechanismFailurePhase.SETUP)
        ),
        TerminalCodingTaskFailureEvent(
            "protocol-early", 2, ProtocolFailed(ProtocolActor.CANDIDATE, "guard changed")
        ),
        TerminalCodingTaskFailureEvent(
            "protocol-late", 4, ProtocolFailed(ProtocolActor.MECHANISM, "state escaped")
        ),
        TerminalCodingTaskFailureEvent("exhausted-1", 3, Exhausted(max_attempts=10)),
    )

    reduction = reduce_terminal_coding_task_outcome(events, first_green_attempt=1)

    assert reduction.primary_failure_event_id == "protocol-early"
    assert reduction.outcome == ProtocolFailed(ProtocolActor.CANDIDATE, "guard changed")
    assert reduction.first_green_attempt == 1
    assert events[0].failure == MechanismFailed(MechanismFailurePhase.SETUP)


def test_audit_derives_effective_outcomes_without_mutating_raw_results_or_disposition() -> None:
    raw = (
        CodingTaskResult(1, 1, Completed()),
        CodingTaskResult(2, 2, Completed()),
        CodingTaskResult(3, 1, Completed()),
    )
    disposition = BenchmarkRunDisposition.SCORED

    effective = derive_effective_coding_task_results(
        raw,
        earliest_affected_task_position=2,
        actor=ProtocolActor.MECHANISM,
        reason="undeclared state write",
    )

    assert isinstance(raw[1].outcome, Completed)
    assert disposition is BenchmarkRunDisposition.SCORED
    assert isinstance(effective[0].outcome, Completed)
    assert effective[1].outcome == ProtocolFailed(ProtocolActor.MECHANISM, "undeclared state write")
    assert isinstance(effective[2].outcome, NotReached)


def test_failed_between_positions_maps_to_incident_earliest_position() -> None:
    raw = FailedBetweenPositions(
        after_task_position=1, before_task_position=2, incident_id="incident-1"
    )
    incident = BenchmarkRunIncident(
        incident_id="incident-1",
        kind=IncidentKind.PROTOCOL,
        reason="stale contribution",
        actor=ProtocolActor.MECHANISM,
        earliest_affected_task_position=1,
        evidence_integrity=True,
    )

    effective = derive_effective_benchmark_run_outcome(raw, {incident.incident_id: incident})

    assert effective.task_position == 1
    assert effective.outcome == ProtocolFailed(ProtocolActor.MECHANISM, "stale contribution")
