from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

import pytest

from agent_memory_lab.experiment_orchestrator.pause_evidence import (
    NeutralPausedRecordGraphError,
    require_isolated_neutral_paused_record_graph,
    validate_neutral_paused_record_graph,
)
from agent_memory_lab.models.audit import (
    MemoryAuditBoundaryEvidence,
    MemoryAuditEvidenceKind,
    MemoryAuditStatus,
    MemoryAuditVerdict,
)
from agent_memory_lab.models.feedback import FeedbackPolicy
from agent_memory_lab.models.lifecycle import (
    DeadlinePolicyField,
    LifecyclePhaseEvidence,
    LifecycleTerminationReason,
)
from agent_memory_lab.models.memory import (
    MemoryCleanupAttribution,
    MemoryCleanupRecord,
    MemoryCleanupStatus,
)
from agent_memory_lab.models.outcomes import (
    BenchmarkRunDisposition,
    CodingTaskResult,
    Completed,
    CompletedBenchmarkRun,
    IncidentActor,
    RunAbort,
    RunPartialState,
    RunPhase,
)
from agent_memory_lab.models.policies import (
    AttemptPolicy,
    PhaseDeadlinePolicy,
    PolicySource,
    ResolvedPolicies,
)
from agent_memory_lab.models.run_records import (
    BenchmarkRunPauseEvidence,
    BenchmarkRunPauseRequest,
    BenchmarkRunPauseSeam,
    BenchmarkRunSummaryCommitment,
    EmergencyEnvironmentCleanupEvidence,
    EnvironmentCloseEvidence,
    EnvironmentResourceDisposition,
    PolicyResolutionRecord,
    PositionReached,
    PositionSealed,
    RunRecordEnvelope,
)
from agent_memory_lab.run_records.source_seal import build_run_record_source_seal

_RECORDED_AT = datetime(2026, 7, 30, tzinfo=UTC)


def _policies() -> ResolvedPolicies:
    attempts = AttemptPolicy(2, 10)
    phases = PhaseDeadlinePolicy(2, 2, 2, 4, 2, 2, 2, 2)
    return ResolvedPolicies(
        attempt_policy=attempts,
        phase_deadline_policy=phases,
        feedback_policy=FeedbackPolicy.SANITIZED_FAILURE_FEEDBACK,
        suite_attempt_policy=attempts,
        suite_phase_deadline_policy=phases,
        source=PolicySource.EXPLICIT_OVERRIDE,
        canonical=False,
        comparative=False,
    )


def _records(
    *payloads_with_positions: tuple[object, int | None],
) -> tuple[RunRecordEnvelope, ...]:
    return tuple(
        RunRecordEnvelope(
            schema_version=1,
            record_id=f"record-{sequence_number}",
            sequence_number=sequence_number,
            recorded_at_utc=_RECORDED_AT,
            task_position=task_position,
            payload=payload,  # type: ignore[arg-type]
        )
        for sequence_number, (payload, task_position) in enumerate(
            payloads_with_positions,
            start=1,
        )
    )


def _before_first_task_pause_records() -> tuple[RunRecordEnvelope, ...]:
    request = BenchmarkRunPauseRequest(
        benchmark_run_id="run-1",
        seam=BenchmarkRunPauseSeam.BEFORE_CODING_TASK,
        target_task_position=1,
        completed_task_positions=(),
    )
    evidence = BenchmarkRunPauseEvidence(
        request=request,
        candidate_evidence=None,
        memory_cleanup_phase_evidence_id=None,
        environment_close_phase_evidence_id=None,
        memory_cleanup_complete=True,
        environment_closed=True,
        credential_state_destroyed=True,
        evidence_integrity=True,
        isolation_proven=True,
    )
    emergency = EmergencyEnvironmentCleanupEvidence(
        evidence_id="run-1:emergency-environment-cleanup",
        resolved_timeout_seconds=10,
        started_monotonic=0.0,
        deadline_monotonic=10.0,
        ended_monotonic=1.0,
        registered_cleanup_ids=(),
        attempts=(),
        clock_integrity=True,
        resource_cleanup_safe=True,
        batch_continuation_safe=False,
    )
    return _records(
        (PolicyResolutionRecord("run-1:policy-resolution", _policies()), None),
        (request, None),
        (evidence, None),
        (emergency, None),
    )


def _lifecycle(
    evidence_id: str,
    policy_field: DeadlinePolicyField,
    *,
    started: float,
    task_position: int = 1,
) -> LifecyclePhaseEvidence:
    return LifecyclePhaseEvidence(
        evidence_id=evidence_id,
        phase_instance_id=f"{evidence_id}:phase",
        task_position=task_position,
        policy_resolution_id="run-1:policy-resolution",
        policy_source=PolicySource.EXPLICIT_OVERRIDE,
        policy_field=policy_field,
        resolved_timeout_seconds=2,
        started_monotonic=started,
        deadline_monotonic=started + 2,
        ended_monotonic=started + 1,
        actual_duration_seconds=1,
        termination_reason=LifecycleTerminationReason.COMPLETED,
        attribution=None,
    )


def _reached_pause_records() -> tuple[RunRecordEnvelope, ...]:
    request = BenchmarkRunPauseRequest(
        benchmark_run_id="run-1",
        seam=BenchmarkRunPauseSeam.BEFORE_ATTEMPT,
        target_task_position=1,
        completed_task_positions=(),
        attempt_number=1,
    )
    cleanup_phase = _lifecycle(
        "run-1:task-1:memory-cleanup:evidence",
        DeadlinePolicyField.MEMORY_CLEANUP,
        started=0,
    )
    cleanup = MemoryCleanupRecord(
        mechanism_id="mechanism-1",
        coding_task_id="task-1",
        status=MemoryCleanupStatus.CLEANED,
        removed_contribution_ids=(),
        attribution=MemoryCleanupAttribution.HARNESS,
        phase_evidence_id=cleanup_phase.evidence_id,
    )
    close_phase = _lifecycle(
        "run-1:task-1:environment-close:evidence",
        DeadlinePolicyField.ENVIRONMENT_CLOSE,
        started=2,
    )
    close = EnvironmentCloseEvidence(
        task_position=1,
        environment_closed=True,
        credential_state_destroyed=True,
        evidence_integrity=True,
        phase_evidence_id=close_phase.evidence_id,
        resource_disposition=EnvironmentResourceDisposition.DESTROYED,
    )
    evidence = BenchmarkRunPauseEvidence(
        request=request,
        candidate_evidence=None,
        memory_cleanup_phase_evidence_id=cleanup_phase.evidence_id,
        environment_close_phase_evidence_id=close_phase.evidence_id,
        memory_cleanup_complete=True,
        environment_closed=True,
        credential_state_destroyed=True,
        evidence_integrity=True,
        isolation_proven=True,
    )
    return _records(
        (PolicyResolutionRecord("run-1:policy-resolution", _policies()), None),
        (PositionReached(1), 1),
        (request, 1),
        (cleanup_phase, 1),
        (cleanup, 1),
        (close_phase, 1),
        (close, 1),
        (evidence, 1),
        (PositionSealed(1), 1),
    )


def _before_second_task_pause_records() -> tuple[RunRecordEnvelope, ...]:
    cleanup_phase = _lifecycle(
        "run-1:task-1:memory-cleanup:evidence",
        DeadlinePolicyField.MEMORY_CLEANUP,
        started=0,
    )
    cleanup = MemoryCleanupRecord(
        mechanism_id="mechanism-1",
        coding_task_id="task-1",
        status=MemoryCleanupStatus.CLEANED,
        removed_contribution_ids=(),
        attribution=MemoryCleanupAttribution.HARNESS,
        phase_evidence_id=cleanup_phase.evidence_id,
    )
    close_phase = _lifecycle(
        "run-1:task-1:environment-close:evidence",
        DeadlinePolicyField.ENVIRONMENT_CLOSE,
        started=2,
    )
    close = EnvironmentCloseEvidence(
        task_position=1,
        environment_closed=True,
        credential_state_destroyed=True,
        evidence_integrity=True,
        phase_evidence_id=close_phase.evidence_id,
        resource_disposition=EnvironmentResourceDisposition.DESTROYED,
    )
    request = BenchmarkRunPauseRequest(
        benchmark_run_id="run-1",
        seam=BenchmarkRunPauseSeam.BEFORE_CODING_TASK,
        target_task_position=2,
        completed_task_positions=(1,),
    )
    evidence = BenchmarkRunPauseEvidence(
        request=request,
        candidate_evidence=None,
        memory_cleanup_phase_evidence_id=None,
        environment_close_phase_evidence_id=None,
        memory_cleanup_complete=True,
        environment_closed=True,
        credential_state_destroyed=True,
        evidence_integrity=True,
        isolation_proven=True,
    )
    return _records(
        (PolicyResolutionRecord("run-1:policy-resolution", _policies()), None),
        (PositionReached(1), 1),
        (cleanup_phase, 1),
        (cleanup, 1),
        (close_phase, 1),
        (close, 1),
        (CodingTaskResult(1, 1, Completed()), 1),
        (PositionSealed(1), 1),
        (request, None),
        (evidence, None),
    )


def test_validates_and_proves_a_neutral_pause_before_the_first_coding_task() -> None:
    records = _before_first_task_pause_records()
    closing_prefix = build_run_record_source_seal(records[:2])

    validated = validate_neutral_paused_record_graph(
        records,
        expected_run_id="run-1",
        expected_seam=BenchmarkRunPauseSeam.BEFORE_CODING_TASK,
        expected_closing_prefix=closing_prefix,
    )

    assert validated.request == records[1].payload
    assert validated.evidence == records[2].payload
    assert validated.closing_prefix == closing_prefix
    assert validated.source_seal == build_run_record_source_seal(records)
    assert validated.isolation_proven is True
    assert (
        require_isolated_neutral_paused_record_graph(
            records,
            expected_run_id="run-1",
            expected_seam=BenchmarkRunPauseSeam.BEFORE_CODING_TASK,
            expected_closing_prefix=closing_prefix,
        )
        == validated
    )


def test_validates_reached_pause_cleanup_and_close_graph_as_isolated() -> None:
    records = _reached_pause_records()
    closing_prefix = build_run_record_source_seal(records[:3])

    validated = require_isolated_neutral_paused_record_graph(
        records,
        expected_run_id="run-1",
        expected_seam=BenchmarkRunPauseSeam.BEFORE_ATTEMPT,
        expected_closing_prefix=closing_prefix,
    )

    assert validated.isolation_proven is True
    assert validated.evidence.memory_cleanup_phase_evidence_id == (
        "run-1:task-1:memory-cleanup:evidence"
    )
    assert validated.evidence.environment_close_phase_evidence_id == (
        "run-1:task-1:environment-close:evidence"
    )


def test_prior_position_teardown_proves_isolation_without_emergency_cleanup() -> None:
    records = _before_second_task_pause_records()

    validated = require_isolated_neutral_paused_record_graph(
        records,
        expected_run_id="run-1",
        expected_seam=BenchmarkRunPauseSeam.BEFORE_CODING_TASK,
        expected_closing_prefix=build_run_record_source_seal(records[:9]),
    )

    assert validated.isolation_proven is True
    assert not any(
        type(record.payload) is EmergencyEnvironmentCleanupEvidence for record in records
    )


def test_rejects_task_scoped_evidence_without_a_reached_position() -> None:
    records = _before_first_task_pause_records()
    stray_phase = _lifecycle(
        "run-1:stray-memory-cleanup:evidence",
        DeadlinePolicyField.MEMORY_CLEANUP,
        started=0,
    )
    malformed = _records(
        (records[0].payload, None),
        (stray_phase, 1),
        *((record.payload, record.task_position) for record in records[1:]),
    )

    with pytest.raises(NeutralPausedRecordGraphError, match="reached position"):
        validate_neutral_paused_record_graph(
            malformed,
            expected_run_id="run-1",
            expected_seam=BenchmarkRunPauseSeam.BEFORE_CODING_TASK,
        )


@pytest.mark.parametrize(
    ("keyword", "value", "message"),
    (
        pytest.param("expected_run_id", "run-2", "identity", id="run-id"),
        pytest.param(
            "expected_seam",
            BenchmarkRunPauseSeam.BEFORE_ATTEMPT,
            "seam",
            id="seam",
        ),
        pytest.param(
            "expected_closing_prefix",
            None,
            "prefix",
            id="closing-prefix",
        ),
    ),
)
def test_rejects_expected_pause_binding_drift(
    keyword: str,
    value: object,
    message: str,
) -> None:
    records = _before_first_task_pause_records()
    arguments: dict[str, object] = {
        "expected_run_id": "run-1",
        "expected_seam": BenchmarkRunPauseSeam.BEFORE_CODING_TASK,
        "expected_closing_prefix": build_run_record_source_seal(records[:2]),
    }
    arguments[keyword] = (
        build_run_record_source_seal(records[:1]) if keyword == "expected_closing_prefix" else value
    )

    with pytest.raises(NeutralPausedRecordGraphError, match=message):
        validate_neutral_paused_record_graph(records, **arguments)  # type: ignore[arg-type]


def test_rejects_pause_evidence_recorded_before_its_request() -> None:
    records = _before_first_task_pause_records()
    malformed = _records(
        (records[0].payload, None),
        (records[2].payload, None),
        (records[1].payload, None),
        (records[3].payload, None),
    )

    with pytest.raises(NeutralPausedRecordGraphError, match="must precede"):
        validate_neutral_paused_record_graph(
            malformed,
            expected_run_id="run-1",
            expected_seam=BenchmarkRunPauseSeam.BEFORE_CODING_TASK,
        )


def test_rejects_cleanup_phase_id_drift_in_pause_evidence() -> None:
    records = _reached_pause_records()
    evidence = records[7].payload
    assert type(evidence) is BenchmarkRunPauseEvidence
    malformed_evidence = replace(
        evidence,
        memory_cleanup_phase_evidence_id="run-1:task-1:other-cleanup:evidence",
    )
    malformed = _records(
        *(
            (malformed_evidence if index == 7 else record.payload, record.task_position)
            for index, record in enumerate(records)
        ),
    )

    with pytest.raises(NeutralPausedRecordGraphError, match="phase ids|exactly project"):
        validate_neutral_paused_record_graph(
            malformed,
            expected_run_id="run-1",
            expected_seam=BenchmarkRunPauseSeam.BEFORE_ATTEMPT,
        )


def test_rejects_environment_close_phase_policy_field_drift() -> None:
    records = _reached_pause_records()
    close_phase = records[5].payload
    assert type(close_phase) is LifecyclePhaseEvidence
    malformed_phase = replace(close_phase, policy_field=DeadlinePolicyField.MEMORY_CLEANUP)
    malformed = _records(
        *(
            (malformed_phase if index == 5 else record.payload, record.task_position)
            for index, record in enumerate(records)
        ),
    )

    with pytest.raises(NeutralPausedRecordGraphError, match="environment close"):
        validate_neutral_paused_record_graph(
            malformed,
            expected_run_id="run-1",
            expected_seam=BenchmarkRunPauseSeam.BEFORE_ATTEMPT,
        )


def test_rejects_cleanup_phase_recorded_after_its_domain_record() -> None:
    records = list(_reached_pause_records())
    records[3], records[4] = records[4], records[3]
    malformed = _records(*((record.payload, record.task_position) for record in records))

    with pytest.raises(NeutralPausedRecordGraphError, match="must precede"):
        validate_neutral_paused_record_graph(
            malformed,
            expected_run_id="run-1",
            expected_seam=BenchmarkRunPauseSeam.BEFORE_ATTEMPT,
        )


def test_unsafe_emergency_cleanup_does_not_prove_isolation() -> None:
    records = _before_first_task_pause_records()
    unsafe = replace(
        records[3].payload,
        ended_monotonic=10.0,
        resource_cleanup_safe=False,
    )
    malformed = _records(
        *(
            (unsafe if index == 3 else record.payload, record.task_position)
            for index, record in enumerate(records)
        ),
    )

    validated = validate_neutral_paused_record_graph(
        malformed,
        expected_run_id="run-1",
        expected_seam=BenchmarkRunPauseSeam.BEFORE_CODING_TASK,
    )
    assert validated.isolation_proven is False
    with pytest.raises(NeutralPausedRecordGraphError, match="isolation"):
        require_isolated_neutral_paused_record_graph(
            malformed,
            expected_run_id="run-1",
            expected_seam=BenchmarkRunPauseSeam.BEFORE_CODING_TASK,
        )


@pytest.mark.parametrize(
    "forbidden_payload",
    (
        pytest.param(CompletedBenchmarkRun(), id="extra-terminal"),
        pytest.param(
            RunAbort(
                phase=RunPhase.WORKSPACE_PREPARE,
                target_task_position=1,
                reached_task_position=None,
                partial_state=RunPartialState.NOT_STARTED,
                evidence_integrity=False,
            ),
            id="run-abort",
        ),
        pytest.param(
            BenchmarkRunDisposition.INFRASTRUCTURE_INVALID,
            id="disposition",
        ),
        pytest.param(
            MemoryAuditBoundaryEvidence(
                evidence_id="audit-boundary-1",
                kind=MemoryAuditEvidenceKind.RECORD_CORRUPTION,
                actor=IncidentActor.INFRASTRUCTURE,
                reason="synthetic forbidden audit evidence",
                task_position=None,
            ),
            id="audit-boundary",
        ),
        pytest.param(
            MemoryAuditVerdict(
                benchmark_run_id="run-1",
                status=MemoryAuditStatus.CLEAN,
                actor=None,
                disposition=BenchmarkRunDisposition.SCORED,
                earliest_affected_task_position=None,
                reason=None,
            ),
            id="audit-verdict",
        ),
        pytest.param(
            BenchmarkRunSummaryCommitment(
                commitment_version=1,
                prefix_sha256="a" * 64,
                prefix_byte_count=10,
                prefix_record_count=1,
                summary_semantic_sha256="b" * 64,
            ),
            id="summary",
        ),
    ),
)
def test_rejects_any_failure_or_finalization_payload_in_a_neutral_pause_graph(
    forbidden_payload: object,
) -> None:
    records = _before_first_task_pause_records()
    records = _records(
        *((record.payload, record.task_position) for record in records),
        (forbidden_payload, None),
    )

    with pytest.raises(NeutralPausedRecordGraphError, match="forbidden"):
        validate_neutral_paused_record_graph(
            records,
            expected_run_id="run-1",
            expected_seam=BenchmarkRunPauseSeam.BEFORE_CODING_TASK,
        )
