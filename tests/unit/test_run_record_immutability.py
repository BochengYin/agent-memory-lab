from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import PurePosixPath

import pytest

from agent_memory_lab.models.audit import (
    MemoryAuditBoundaryEvidence,
    MemoryAuditEvidenceKind,
)
from agent_memory_lab.models.benchmark import GuardVisibility
from agent_memory_lab.models.evaluation import (
    EvaluationAttribution,
    EvaluationExecutionResult,
    EvaluationPhase,
    EvaluationSnapshot,
    PrivateEvaluationResult,
    PrivateTestDetail,
    TaskCorrectnessVerdict,
    TestExecutionState as ObservationExecutionState,
    TestObservation as Observation,
    TestOutcome as ObservationOutcome,
)
from agent_memory_lab.models.execution import (
    AgentPhaseEvidence,
    AgentPhaseExitReason,
    AgentProcessTranscriptEntry,
    AttemptGrantState,
)
from agent_memory_lab.models.feedback import FeedbackPolicy
from agent_memory_lab.models.immutability import is_deeply_immutable
from agent_memory_lab.models.learning_feedback import EvaluationPartition
from agent_memory_lab.models.memory import (
    AppliedMemorySetupRecord,
    MemoryCleanupAttribution,
    MemoryCleanupRecord,
    MemoryCleanupStatus,
    MemorySetupStatus,
)
from agent_memory_lab.models.outcomes import CodingTaskResult, Completed, IncidentActor
from agent_memory_lab.models.policies import (
    AttemptPolicy,
    PhaseDeadlinePolicy,
    PolicySource,
    ResolvedPolicies,
)
from agent_memory_lab.models.regressions import ScenarioRegressionLedger
from agent_memory_lab.models.run_records import (
    PolicyResolutionRecord,
    PositionReached,
    RunRecordEnvelope,
)
from agent_memory_lab.run_records.encoding import encode_run_record_envelope


@pytest.mark.parametrize(
    "build",
    (
        lambda: AppliedMemorySetupRecord(
            "mechanism",
            "task-1",
            [],  # type: ignore[arg-type]
            MemorySetupStatus.COMPLETE,
            "setup:evidence",
        ),
        lambda: MemoryCleanupRecord(
            "mechanism",
            "task-1",
            MemoryCleanupStatus.CLEANED,
            [],  # type: ignore[arg-type]
            MemoryCleanupAttribution.HARNESS,
            "cleanup:evidence",
        ),
        lambda: EvaluationSnapshot(
            "snapshot-1",
            EvaluationPhase.PRE_SETUP,
            1,
            None,
            [],  # type: ignore[arg-type]
        ),
        lambda: PrivateEvaluationResult(
            EvaluationSnapshot("snapshot-1", EvaluationPhase.PRE_SETUP, 1, None, ()),
            TaskCorrectnessVerdict.PASS,
            [],  # type: ignore[arg-type]
        ),
        lambda: EvaluationExecutionResult(
            PrivateEvaluationResult(
                EvaluationSnapshot("snapshot-1", EvaluationPhase.PRE_SETUP, 1, None, ()),
                TaskCorrectnessVerdict.PASS,
                (),
            ),
            True,
            True,
            "evaluation:evidence",
            [],  # type: ignore[arg-type]
        ),
        lambda: AgentProcessTranscriptEntry(
            1,
            ["agent"],  # type: ignore[arg-type]
            PurePosixPath("."),
            0.0,
            1.0,
            0,
            "",
            "",
        ),
        lambda: _agent_phase_with_mutable_transcript(),
        lambda: ScenarioRegressionLedger(
            [],  # type: ignore[arg-type]
            [],  # type: ignore[arg-type]
            [],  # type: ignore[arg-type]
            set(),  # type: ignore[arg-type]
            set(),  # type: ignore[arg-type]
            [],  # type: ignore[arg-type]
        ),
    ),
)
def test_persisted_evidence_models_reject_mutable_containers(build) -> None:
    with pytest.raises(ValueError):
        build()


def test_run_record_envelope_rejects_a_payload_mutated_past_its_constructor() -> None:
    payload = object.__new__(AppliedMemorySetupRecord)
    object.__setattr__(payload, "mechanism_id", "mechanism")
    object.__setattr__(payload, "coding_task_id", "task-1")
    object.__setattr__(payload, "entries", [])
    object.__setattr__(payload, "setup_status", MemorySetupStatus.COMPLETE)
    object.__setattr__(payload, "phase_evidence_id", "setup:evidence")

    with pytest.raises(ValueError, match="deeply immutable"):
        RunRecordEnvelope(
            schema_version=1,
            record_id="record-1",
            sequence_number=1,
            recorded_at_utc=datetime(2026, 7, 15, tzinfo=UTC),
            task_position=1,
            payload=payload,
        )


def test_run_record_envelope_accepts_a_canonical_immutable_payload() -> None:
    envelope = RunRecordEnvelope(
        schema_version=1,
        record_id="record-1",
        sequence_number=1,
        recorded_at_utc=datetime(2026, 7, 15, tzinfo=UTC),
        task_position=1,
        payload=PositionReached(1),
    )

    assert envelope.payload == PositionReached(1)


def test_run_record_envelope_rejects_a_cycle_in_a_frozen_payload_graph() -> None:
    payload = CodingTaskResult(1, 1, Completed())
    object.__setattr__(payload, "outcome", payload)

    with pytest.raises(ValueError, match="deeply immutable"):
        RunRecordEnvelope(
            schema_version=1,
            record_id="record-1",
            sequence_number=1,
            recorded_at_utc=datetime(2026, 7, 15, tzinfo=UTC),
            task_position=1,
            payload=payload,
        )


@pytest.mark.parametrize(
    "invalid_value",
    (
        Decimal("1.25"),
        float("nan"),
        float("inf"),
        b"bytes",
        frozenset({1, "a"}),
    ),
)
def test_run_record_envelope_rejects_noncanonical_numeric_payload_values(
    invalid_value: object,
) -> None:
    payload = CodingTaskResult(1, 1, Completed())
    object.__setattr__(payload, "outcome", invalid_value)

    with pytest.raises(ValueError, match="deeply immutable"):
        RunRecordEnvelope(
            schema_version=1,
            record_id="record-1",
            sequence_number=1,
            recorded_at_utc=datetime(2026, 7, 15, tzinfo=UTC),
            task_position=1,
            payload=payload,
        )


def test_run_record_encoder_rejects_nonstandard_json_numbers_after_tampering() -> None:
    payload = CodingTaskResult(1, 1, Completed())
    envelope = RunRecordEnvelope(
        schema_version=1,
        record_id="record-1",
        sequence_number=1,
        recorded_at_utc=datetime(2026, 7, 15, tzinfo=UTC),
        task_position=1,
        payload=payload,
    )
    object.__setattr__(payload, "outcome", float("nan"))

    with pytest.raises(ValueError, match="JSON compliant"):
        encode_run_record_envelope(envelope)


def test_transient_learning_partition_does_not_change_schema_1_record_bytes() -> None:
    observation = Observation(
        invocation_id="guard:hidden:target",
        test_id="hidden",
        visibility=GuardVisibility.HIDDEN,
        outcome=ObservationOutcome.FAIL,
        execution_state=ObservationExecutionState.COMPLETED,
        attribution=EvaluationAttribution.CANDIDATE,
        partition=EvaluationPartition.TARGET,
    )
    result = EvaluationExecutionResult(
        private_result=PrivateEvaluationResult(
            snapshot=EvaluationSnapshot(
                snapshot_id="snapshot-1",
                phase=EvaluationPhase.ATTEMPT,
                task_position=1,
                attempt_number=1,
                observations=(observation,),
            ),
            correctness=TaskCorrectnessVerdict.FAIL,
            details=(PrivateTestDetail("guard:hidden:target", "", ""),),
        ),
        guard_assets_verified=True,
        evaluator_containers_removed=True,
        phase_evidence_id="evaluation:phase",
        invocation_evidence_ids=("evaluation:invocation",),
    )
    envelope = RunRecordEnvelope(
        schema_version=1,
        record_id="record-1",
        sequence_number=1,
        recorded_at_utc=datetime(2026, 7, 15, tzinfo=UTC),
        task_position=1,
        payload=result,
    )

    encoded = encode_run_record_envelope(envelope)

    assert b'"partition"' not in encoded


@pytest.mark.parametrize(
    "build",
    (
        pytest.param(lambda: _tampered_coding_task_result(), id="coding-task-outcome"),
        pytest.param(lambda: _tampered_policy_resolution(), id="resolved-policy"),
        pytest.param(lambda: _tampered_evaluation_result(), id="evaluation-snapshot"),
        pytest.param(lambda: _tampered_audit_evidence(), id="audit-evidence"),
    ),
)
def test_run_record_envelope_revalidates_nested_payload_semantics(build) -> None:
    with pytest.raises(ValueError, match="deeply immutable and canonical"):
        RunRecordEnvelope(
            schema_version=1,
            record_id="record-1",
            sequence_number=1,
            recorded_at_utc=datetime(2026, 7, 15, tzinfo=UTC),
            task_position=1,
            payload=build(),
        )


def test_deep_immutability_allows_an_acyclic_shared_frozen_value() -> None:
    @dataclass(frozen=True)
    class SharedGraph:
        left: PositionReached
        right: PositionReached

    shared = PositionReached(1)

    assert is_deeply_immutable(SharedGraph(shared, shared))


def _tampered_coding_task_result() -> CodingTaskResult:
    payload = CodingTaskResult(1, 1, Completed())
    object.__setattr__(payload, "outcome", "bogus")
    return payload


def _deadlines() -> PhaseDeadlinePolicy:
    return PhaseDeadlinePolicy(2, 2, 2, 6, 1, 2, 2, 2)


def _tampered_policy_resolution() -> PolicyResolutionRecord:
    attempts = AttemptPolicy(2, 5)
    deadlines = _deadlines()
    policies = ResolvedPolicies(
        attempt_policy=attempts,
        phase_deadline_policy=deadlines,
        feedback_policy=FeedbackPolicy.SANITIZED_FAILURE_FEEDBACK,
        suite_attempt_policy=attempts,
        suite_phase_deadline_policy=deadlines,
        source=PolicySource.SUITE_CANONICAL,
        canonical=True,
        comparative=True,
    )
    object.__setattr__(policies, "source", "bogus")
    return PolicyResolutionRecord("policy-1", policies)


def _tampered_evaluation_result() -> EvaluationExecutionResult:
    snapshot = EvaluationSnapshot(
        "snapshot-1",
        EvaluationPhase.PRE_SETUP,
        1,
        None,
        (),
    )
    result = EvaluationExecutionResult(
        PrivateEvaluationResult(snapshot, TaskCorrectnessVerdict.PASS, ()),
        True,
        True,
        "evaluation:evidence",
        (),
    )
    object.__setattr__(snapshot, "phase", "bogus")
    return result


def _tampered_audit_evidence() -> MemoryAuditBoundaryEvidence:
    evidence = MemoryAuditBoundaryEvidence(
        "audit:evidence",
        MemoryAuditEvidenceKind.RECORD_CORRUPTION,
        IncidentActor.INFRASTRUCTURE,
        "record bytes changed",
        1,
    )
    object.__setattr__(evidence, "kind", "bogus")
    return evidence


def _agent_phase_with_mutable_transcript() -> AgentPhaseEvidence:
    return AgentPhaseEvidence(
        attempt_id="attempt-1",
        grant_id="grant-1",
        evidence_segment_id="segment-1",
        grant_state=AttemptGrantState.REVOKED,
        evidence_segment_sealed=True,
        environment_quiescent=True,
        active_request_count_at_seal=0,
        exit_reason=AgentPhaseExitReason.NORMAL,
        resolved_agent_phase_timeout_seconds=10,
        resolved_agent_phase_close_timeout_seconds=2,
        agent_started_monotonic=0.0,
        agent_deadline_monotonic=10.0,
        agent_ended_monotonic=1.0,
        close_started_monotonic=1.0,
        close_deadline_monotonic=3.0,
        close_ended_monotonic=2.0,
        process_transcript=[],  # type: ignore[arg-type]
    )
