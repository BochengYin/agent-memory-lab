from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from agent_memory_lab.memory.audit import MemoryAudit
from agent_memory_lab.models.feedback import FeedbackPolicy
from agent_memory_lab.models.outcomes import (
    BenchmarkRunDisposition,
    BenchmarkRunIncident,
    CodingTaskResult,
    Completed,
    FailedBetweenPositions,
    IncidentActor,
    IncidentKind,
    NotReached,
    ProtocolActor,
    ProtocolFailed,
    RunAbort,
    RunPartialState,
    RunPhase,
    derive_effective_benchmark_run_outcome,
    derive_effective_coding_task_results,
)
from agent_memory_lab.models.policies import (
    AttemptPolicy,
    PhaseDeadlinePolicy,
    PolicySource,
    ResolvedPolicies,
)
from agent_memory_lab.models.run_records import (
    PolicyResolutionRecord,
    PositionReached,
    RunRecordEnvelope,
)
from agent_memory_lab.run_records.recorder import PositionJournalStateError, RunRecorder


def _recorder(root: Path) -> RunRecorder:
    attempt_policy = AttemptPolicy(
        max_attempts_per_coding_task=2,
        agent_phase_timeout_seconds=7200,
    )
    deadline_policy = PhaseDeadlinePolicy(
        agent_phase_close_timeout_seconds=2,
        memory_setup_timeout_seconds=2,
        evaluation_invocation_timeout_seconds=1,
        evaluation_phase_timeout_seconds=3,
        evaluation_overhead_margin_seconds=1,
        finalization_timeout_seconds=2,
        memory_cleanup_timeout_seconds=2,
        environment_close_timeout_seconds=2,
    )
    policies = ResolvedPolicies(
        attempt_policy=attempt_policy,
        phase_deadline_policy=deadline_policy,
        feedback_policy=FeedbackPolicy.SANITIZED_FAILURE_FEEDBACK,
        suite_attempt_policy=attempt_policy,
        suite_phase_deadline_policy=deadline_policy,
        source=PolicySource.SUITE_CANONICAL,
        canonical=True,
        comparative=True,
    )
    recorder = RunRecorder(root)
    recorder.record_policy_resolution(PolicyResolutionRecord("run:policy", policies))
    return recorder


def test_workspace_prepare_abort_keeps_target_position_unreached(tmp_path: Path) -> None:
    recorder = _recorder(tmp_path / "records")
    incident = BenchmarkRunIncident(
        incident_id="workspace-prepare-failed",
        kind=IncidentKind.INFRASTRUCTURE,
        reason="candidate workspace could not be materialized",
        actor=IncidentActor.INFRASTRUCTURE,
        earliest_affected_task_position=1,
        evidence_integrity=False,
    )
    abort = RunAbort(
        phase=RunPhase.WORKSPACE_PREPARE,
        target_task_position=1,
        reached_task_position=None,
        partial_state=RunPartialState.NOT_STARTED,
        evidence_integrity=False,
    )

    recorder.record_unreached_abort(incident=incident, abort=abort)
    recorder.record_disposition(BenchmarkRunDisposition.INFRASTRUCTURE_INVALID)

    assert recorder.reached_positions == ()
    assert recorder.position_reached(1) is False
    assert not any(isinstance(envelope.payload, PositionReached) for envelope in recorder.envelopes)
    assert [envelope.payload for envelope in recorder.envelopes[-3:]] == [
        incident,
        abort,
        BenchmarkRunDisposition.INFRASTRUCTURE_INVALID,
    ]


def test_unreached_abort_cannot_skip_or_relabel_the_next_position(tmp_path: Path) -> None:
    recorder = _recorder(tmp_path / "records")
    envelope_count = len(recorder.envelopes)
    incident = BenchmarkRunIncident(
        incident_id="workspace-prepare-failed",
        kind=IncidentKind.INFRASTRUCTURE,
        reason="candidate workspace could not be materialized",
        actor=IncidentActor.INFRASTRUCTURE,
        earliest_affected_task_position=2,
        evidence_integrity=False,
    )

    with pytest.raises(PositionJournalStateError, match="target the next position 1"):
        recorder.record_unreached_abort(
            incident=incident,
            abort=RunAbort(
                phase=RunPhase.WORKSPACE_PREPARE,
                target_task_position=2,
                reached_task_position=None,
                partial_state=RunPartialState.NOT_STARTED,
                evidence_integrity=False,
            ),
        )

    assert len(recorder.envelopes) == envelope_count
    assert recorder.reached_positions == ()


@pytest.mark.parametrize(
    ("incident", "abort", "message"),
    (
        (
            BenchmarkRunIncident(
                incident_id="protocol",
                kind=IncidentKind.PROTOCOL,
                reason="not an excluded failure",
                actor=IncidentActor.MECHANISM,
                earliest_affected_task_position=1,
                evidence_integrity=False,
            ),
            RunAbort(
                RunPhase.WORKSPACE_PREPARE,
                1,
                None,
                RunPartialState.NOT_STARTED,
                False,
            ),
            "excluded infrastructure, benchmark, or contamination incident",
        ),
        (
            BenchmarkRunIncident(
                incident_id="wrong-actor",
                kind=IncidentKind.INFRASTRUCTURE,
                reason="actor disagrees with kind",
                actor=IncidentActor.BENCHMARK,
                earliest_affected_task_position=1,
                evidence_integrity=False,
            ),
            RunAbort(
                RunPhase.WORKSPACE_PREPARE,
                1,
                None,
                RunPartialState.NOT_STARTED,
                False,
            ),
            "incident actor does not match its excluded kind",
        ),
        (
            BenchmarkRunIncident(
                incident_id="wrong-position",
                kind=IncidentKind.INFRASTRUCTURE,
                reason="attribution points at another position",
                actor=IncidentActor.INFRASTRUCTURE,
                earliest_affected_task_position=2,
                evidence_integrity=False,
            ),
            RunAbort(
                RunPhase.WORKSPACE_PREPARE,
                1,
                None,
                RunPartialState.NOT_STARTED,
                False,
            ),
            "incident earliest position must match the abort target",
        ),
        (
            BenchmarkRunIncident(
                incident_id="reached",
                kind=IncidentKind.INFRASTRUCTURE,
                reason="position was already reached",
                actor=IncidentActor.INFRASTRUCTURE,
                earliest_affected_task_position=1,
                evidence_integrity=False,
            ),
            RunAbort(
                RunPhase.WORKSPACE_PREPARE,
                1,
                1,
                RunPartialState.POSITION_REACHED,
                False,
            ),
            "reached_task_position=None",
        ),
        (
            BenchmarkRunIncident(
                incident_id="wrong-phase",
                kind=IncidentKind.INFRASTRUCTURE,
                reason="not a position transition",
                actor=IncidentActor.INFRASTRUCTURE,
                earliest_affected_task_position=1,
                evidence_integrity=False,
            ),
            RunAbort(
                RunPhase.PRE_RUN,
                1,
                None,
                RunPartialState.NOT_STARTED,
                False,
            ),
            "must use workspace_prepare",
        ),
        (
            BenchmarkRunIncident(
                incident_id="wrong-partial-state",
                kind=IncidentKind.INFRASTRUCTURE,
                reason="partial state claims the position was reached",
                actor=IncidentActor.INFRASTRUCTURE,
                earliest_affected_task_position=1,
                evidence_integrity=False,
            ),
            RunAbort(
                RunPhase.WORKSPACE_PREPARE,
                1,
                None,
                RunPartialState.POSITION_REACHED,
                False,
            ),
            "invalid partial state",
        ),
        (
            BenchmarkRunIncident(
                incident_id="integrity-mismatch",
                kind=IncidentKind.INFRASTRUCTURE,
                reason="evidence verdicts disagree",
                actor=IncidentActor.INFRASTRUCTURE,
                earliest_affected_task_position=1,
                evidence_integrity=True,
            ),
            RunAbort(
                RunPhase.WORKSPACE_PREPARE,
                1,
                None,
                RunPartialState.NOT_STARTED,
                False,
            ),
            "evidence integrity must agree",
        ),
    ),
)
def test_unreached_abort_rejects_incompatible_incident_or_abort_atomically(
    tmp_path: Path,
    incident: BenchmarkRunIncident,
    abort: RunAbort,
    message: str,
) -> None:
    recorder = _recorder(tmp_path / incident.incident_id)
    envelope_count = len(recorder.envelopes)

    with pytest.raises(PositionJournalStateError, match=message):
        recorder.record_unreached_abort(incident=incident, abort=abort)

    assert len(recorder.envelopes) == envelope_count


def test_unreached_abort_constrains_the_later_disposition(tmp_path: Path) -> None:
    recorder = _recorder(tmp_path / "records")
    incident = BenchmarkRunIncident(
        incident_id="workspace-prepare-failed",
        kind=IncidentKind.INFRASTRUCTURE,
        reason="candidate workspace could not be materialized",
        actor=IncidentActor.INFRASTRUCTURE,
        earliest_affected_task_position=1,
        evidence_integrity=False,
    )
    abort = RunAbort(
        RunPhase.WORKSPACE_PREPARE,
        1,
        None,
        RunPartialState.NOT_STARTED,
        False,
    )
    recorder.record_unreached_abort(incident=incident, abort=abort)

    with pytest.raises(PositionJournalStateError, match="requires InfrastructureInvalid"):
        recorder.record_disposition(BenchmarkRunDisposition.BENCHMARK_INVALID)

    recorder.record_disposition(BenchmarkRunDisposition.INFRASTRUCTURE_INVALID)


@pytest.mark.parametrize(
    ("kind", "actor", "disposition"),
    (
        (
            IncidentKind.INFRASTRUCTURE,
            IncidentActor.INFRASTRUCTURE,
            BenchmarkRunDisposition.INFRASTRUCTURE_INVALID,
        ),
        (
            IncidentKind.BENCHMARK,
            IncidentActor.BENCHMARK,
            BenchmarkRunDisposition.BENCHMARK_INVALID,
        ),
        (
            IncidentKind.CONTAMINATION,
            IncidentActor.EXPERIMENT,
            BenchmarkRunDisposition.EXPERIMENT_CONTAMINATED,
        ),
    ),
)
def test_unreached_abort_maps_excluded_incident_kind_to_exact_disposition(
    tmp_path: Path,
    kind: IncidentKind,
    actor: IncidentActor,
    disposition: BenchmarkRunDisposition,
) -> None:
    recorder = _recorder(tmp_path / kind.value)
    incident = BenchmarkRunIncident(
        incident_id=f"{kind.value}-failure",
        kind=kind,
        reason="workspace transition failed",
        actor=actor,
        earliest_affected_task_position=1,
        evidence_integrity=False,
    )
    abort = RunAbort(
        RunPhase.WORKSPACE_PREPARE,
        1,
        None,
        RunPartialState.NOT_STARTED,
        False,
    )

    recorder.record_unreached_abort(incident=incident, abort=abort)
    recorder.record_disposition(disposition)

    assert recorder.envelopes[-3].payload is incident
    assert recorder.envelopes[-2].payload is abort
    assert recorder.envelopes[-1].payload is disposition


def test_run_abort_without_a_target_is_only_valid_before_any_position(tmp_path: Path) -> None:
    recorder = _recorder(tmp_path / "records")
    recorder.open_position(1)

    with pytest.raises(PositionJournalStateError, match="must target the reached position"):
        recorder.record_run_abort(
            RunAbort(
                phase=RunPhase.PRE_SETUP_EVALUATION,
                target_task_position=None,
                reached_task_position=None,
                partial_state=RunPartialState.POSITION_REACHED,
                evidence_integrity=False,
            )
        )

    assert recorder.reached_positions == (1,)


def test_boundary_failure_keeps_raw_effective_and_disposition_separate() -> None:
    raw_results = (
        CodingTaskResult(1, 1, Completed()),
        CodingTaskResult(2, None, NotReached()),
    )
    raw_outcome = FailedBetweenPositions(1, 2, "stale-surface")
    incident = BenchmarkRunIncident(
        incident_id="stale-surface",
        kind=IncidentKind.PROTOCOL,
        reason="task-scoped surface remained after cleanup",
        actor=IncidentActor.MECHANISM,
        earliest_affected_task_position=1,
        evidence_integrity=True,
    )
    disposition = BenchmarkRunDisposition.SCORED

    effective_results = derive_effective_coding_task_results(
        raw_results,
        earliest_affected_task_position=1,
        actor=ProtocolActor.MECHANISM,
        reason=incident.reason,
    )
    effective_run_outcome = derive_effective_benchmark_run_outcome(
        raw_outcome,
        {incident.incident_id: incident},
    )

    assert isinstance(raw_results[0].outcome, Completed)
    assert isinstance(raw_results[1].outcome, NotReached)
    assert raw_outcome == FailedBetweenPositions(1, 2, "stale-surface")
    assert disposition is BenchmarkRunDisposition.SCORED
    assert effective_results[0].outcome == ProtocolFailed(
        ProtocolActor.MECHANISM,
        incident.reason,
    )
    assert isinstance(effective_results[1].outcome, NotReached)
    assert effective_run_outcome.task_position == 1
    assert effective_run_outcome.outcome == effective_results[0].outcome


def test_memory_audit_resolves_boundary_incident_from_append_only_records() -> None:
    raw_results = (
        CodingTaskResult(1, 1, Completed()),
        CodingTaskResult(2, None, NotReached()),
    )
    incident = BenchmarkRunIncident(
        incident_id="stale-surface",
        kind=IncidentKind.PROTOCOL,
        reason="task-scoped surface remained after cleanup",
        actor=IncidentActor.MECHANISM,
        earliest_affected_task_position=1,
        evidence_integrity=True,
    )
    incident_record = RunRecordEnvelope(
        schema_version=1,
        record_id="record-1",
        sequence_number=1,
        recorded_at_utc=datetime(2026, 7, 13, tzinfo=UTC),
        task_position=None,
        payload=incident,
    )

    audited = MemoryAudit().audit(
        benchmark_run_id="run-1",
        raw_results=raw_results,
        raw_run_outcome=FailedBetweenPositions(1, 2, incident.incident_id),
        boundary_evidence=(),
        run_records=(incident_record,),
    )

    assert audited.raw_results == raw_results
    assert isinstance(audited.raw_results[0].outcome, Completed)
    assert isinstance(audited.raw_results[1].outcome, NotReached)
    assert audited.effective_results[0].outcome == ProtocolFailed(
        ProtocolActor.MECHANISM,
        incident.reason,
    )
    assert isinstance(audited.effective_results[1].outcome, NotReached)
