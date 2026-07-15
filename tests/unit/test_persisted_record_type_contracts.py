from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

import pytest

from agent_memory_lab.models.agent import CodingTaskSessionSummary
from agent_memory_lab.models.execution import (
    AgentPhaseEvidence,
    AgentPhaseExitReason,
    AgentPhaseUsageEvidence,
    AttemptGrantState,
    FinalizationEvidence,
)
from agent_memory_lab.models.memory import (
    ContributionCleanupDescriptor,
    ContributionSetupRecordEntry,
    MemoryCleanupResourceKind,
    MemoryIntegrationPoint,
)
from agent_memory_lab.models.outcomes import (
    BenchmarkRunIncident,
    IncidentActor,
    IncidentKind,
    RunAbort,
    RunPartialState,
    RunPhase,
)
from agent_memory_lab.models.run_records import (
    PositionReached,
    PositionSealed,
    RunRecordEnvelope,
)
from agent_memory_lab.run_records.recorder import RunRecorder


@pytest.mark.parametrize(
    "build",
    (
        lambda: PositionReached(True),
        lambda: PositionSealed(1.0),  # type: ignore[arg-type]
        lambda: RunAbort("agent", 1, 1, RunPartialState.AGENT_PARTIAL, True),  # type: ignore[arg-type]
        lambda: RunAbort(RunPhase.AGENT, 1, 1, "agent_partial", True),  # type: ignore[arg-type]
        lambda: RunAbort(RunPhase.AGENT, 1, 1, RunPartialState.AGENT_PARTIAL, 1),  # type: ignore[arg-type]
        lambda: BenchmarkRunIncident(
            1,  # type: ignore[arg-type]
            IncidentKind.PROTOCOL,
            "reason",
            IncidentActor.CANDIDATE,
            1,
            True,
        ),
        lambda: BenchmarkRunIncident(
            "incident-1",
            "protocol",  # type: ignore[arg-type]
            "reason",
            IncidentActor.CANDIDATE,
            1,
            True,
        ),
        lambda: BenchmarkRunIncident(
            "incident-1",
            IncidentKind.PROTOCOL,
            "reason",
            "candidate",  # type: ignore[arg-type]
            1,
            True,
        ),
        lambda: BenchmarkRunIncident(
            "incident-1",
            IncidentKind.PROTOCOL,
            "reason",
            IncidentActor.CANDIDATE,
            1,
            1,  # type: ignore[arg-type]
        ),
        lambda: CodingTaskSessionSummary(1, "task-1", True, 0),  # type: ignore[arg-type]
        lambda: CodingTaskSessionSummary("session-1", "task-1", 1, 0),  # type: ignore[arg-type]
        lambda: CodingTaskSessionSummary("session-1", "task-1", True, 0.0),  # type: ignore[arg-type]
        lambda: AgentPhaseUsageEvidence(
            model_request_count=0.5,  # type: ignore[arg-type]
            input_tokens=0,
            output_tokens=0,
            total_tokens=0,
            usage_observed=True,
        ),
        lambda: _invalid_finalization(),
        lambda: _invalid_cleanup_descriptor(),
        lambda: _invalid_setup_entry(),
    ),
)
def test_persisted_scalar_evidence_rejects_type_coercion(build) -> None:
    with pytest.raises((TypeError, ValueError)):
        build()


def test_run_record_envelope_rejects_a_noncanonical_payload_type() -> None:
    with pytest.raises(ValueError, match="canonical RunRecordPayload"):
        RunRecordEnvelope(
            schema_version=1,
            record_id="record-1",
            sequence_number=1,
            recorded_at_utc=datetime(2026, 7, 15, tzinfo=UTC),
            task_position=None,
            payload="Scored",  # type: ignore[arg-type]
        )


def test_open_position_rejects_bool_before_writing_a_marker(tmp_path) -> None:
    recorder = RunRecorder(tmp_path / "records")

    with pytest.raises(ValueError, match="task_position"):
        recorder.open_position(True)

    assert recorder.envelopes == ()
    assert (tmp_path / "records" / "records.jsonl").read_bytes() == b""


@pytest.mark.parametrize(
    "changes",
    (
        {"attempt_id": 1},
        {"grant_state": "revoked"},
        {"evidence_segment_sealed": 1},
        {"active_request_count_at_seal": 0.0},
        {"agent_started_monotonic": True},
        {"close_ended_monotonic": float("inf")},
    ),
)
def test_agent_phase_evidence_rejects_coerced_identity_and_clock_types(changes) -> None:
    with pytest.raises(ValueError):
        replace(_agent_phase_evidence(), **changes)


def _agent_phase_evidence() -> AgentPhaseEvidence:
    return AgentPhaseEvidence(
        attempt_id="attempt-1",
        grant_id="grant-1",
        evidence_segment_id="segment-1",
        grant_state=AttemptGrantState.REVOKED,
        evidence_segment_sealed=True,
        environment_quiescent=True,
        active_request_count_at_seal=0,
        exit_reason=AgentPhaseExitReason.NORMAL,
        resolved_agent_phase_timeout_seconds=5,
        resolved_agent_phase_close_timeout_seconds=2,
        agent_started_monotonic=10,
        agent_deadline_monotonic=15,
        agent_ended_monotonic=11,
        close_started_monotonic=11,
        close_deadline_monotonic=13,
        close_ended_monotonic=12,
    )


def _invalid_finalization() -> FinalizationEvidence:
    summary = CodingTaskSessionSummary("session-1", "task-1", True, 0)
    evidence = FinalizationEvidence(
        task_position=1,
        session_summary=summary,
        finalize_call_count=1,
        candidate_code_read_only=True,
        network_disabled=True,
        model_gateway_available=False,
        phase_evidence_id="finalization:evidence",
    )
    return replace(evidence, task_position=True)


def _cleanup_descriptor() -> ContributionCleanupDescriptor:
    return ContributionCleanupDescriptor(
        contribution_id="contribution-1",
        integration_point=MemoryIntegrationPoint.WORKSPACE_ASSETS,
        resource_kind=MemoryCleanupResourceKind.PATH,
        resource_id="surface-1",
        owner="mechanism",
        prior_content_sha256=None,
    )


def _invalid_cleanup_descriptor() -> ContributionCleanupDescriptor:
    return replace(_cleanup_descriptor(), integration_point="workspace_assets")  # type: ignore[arg-type]


def _invalid_setup_entry() -> ContributionSetupRecordEntry:
    return ContributionSetupRecordEntry(
        contribution_id="contribution-1",
        integration_point=MemoryIntegrationPoint.WORKSPACE_ASSETS,
        owner="mechanism",
        cleanup_descriptor=_cleanup_descriptor(),
        prepared_sequence_number=True,
        applied_sequence_number=None,
        applied_content_sha256=None,
    )
