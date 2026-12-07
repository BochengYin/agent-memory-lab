from __future__ import annotations

import json
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from agent_memory_lab.execution.learning_operation_supervisor import (
    LearningOperationControlStep,
    LearningOperationControlStepEvidence,
    LearningOperationControlStepStatus,
    LearningOperationPhase,
    LearningOperationStopped,
    LearningOperationStopLifecycleEvidence,
)
from agent_memory_lab.experiment_orchestrator.learning_production_probe import (
    LearningRuntimeProbeResult,
    encode_learning_capture_cancellation_probe_evidence,
    project_learning_capture_cancellation_probe_evidence,
    write_learning_runtime_cancellation_probe_evidence,
)
from agent_memory_lab.models.execution import AgentPhaseExitReason
from tests.unit.test_learning_production_adapters import _agent_phase_evidence


def _completed_capture_stop() -> LearningOperationStopped:
    steps = tuple(
        LearningOperationControlStepEvidence(
            step=step,
            status=LearningOperationControlStepStatus.COMPLETED,
            started_monotonic=10.0 + index / 10,
            deadline_monotonic=11.0 + index / 10,
            ended_monotonic=10.05 + index / 10,
        )
        for index, step in enumerate(LearningOperationControlStep)
    )
    return LearningOperationStopped(
        phase=LearningOperationPhase.CAPTURE,
        clock_domain_id="probe-clock",
        started_monotonic=1.0,
        stopped_monotonic=9.0,
        deadline_monotonic=9.0,
        lifecycle=LearningOperationStopLifecycleEvidence(
            evidence_id="capture-cancellation-stop",
            phase=LearningOperationPhase.CAPTURE,
            steps=steps,
            aggregate_started_monotonic=10.0,
            aggregate_deadline_monotonic=14.0,
        ),
    )


def test_capture_cancellation_probe_projects_only_safe_completed_lifecycle() -> None:
    evidence = project_learning_capture_cancellation_probe_evidence(
        coding_agent_id="claude-code",
        supervision=_completed_capture_stop(),
        operation=SimpleNamespace(
            phase_evidence=_agent_phase_evidence(AgentPhaseExitReason.EXCEPTION),
        ),
        absolute_timeout_seconds=8,
        collected_at_utc=datetime(2026, 8, 8, 8, 0, tzinfo=UTC),
    )

    assert evidence.coding_agent_id == "claude-code"
    assert evidence.duration_seconds == 8.0
    assert evidence.control_step_statuses == (
        ("cancel", "completed"),
        ("stop", "completed"),
        ("reap", "completed"),
        ("drain", "completed"),
    )
    assert evidence.agent_write_grant_revoked is True
    assert evidence.agent_process_quiescent is True
    assert evidence.agent_streams_drained is True
    assert evidence.credential_payload_persisted is False
    assert evidence.provider_payload_persisted is False
    assert evidence.passed is True

    payload = json.loads(
        encode_learning_capture_cancellation_probe_evidence(evidence).decode("ascii")
    )
    assert set(payload) == {
        "schema_version",
        "evidence_id",
        "coding_agent_id",
        "phase",
        "absolute_timeout_seconds",
        "clock_domain_id",
        "duration_seconds",
        "stop_lifecycle_evidence_id",
        "control_step_statuses",
        "control_step_durations_seconds",
        "activity_observation_count",
        "trusted_progress_count",
        "agent_write_grant_revoked",
        "agent_process_quiescent",
        "agent_streams_drained",
        "credential_payload_persisted",
        "provider_payload_persisted",
        "collected_at_utc",
        "passed",
    }
    assert all(
        forbidden not in json.dumps(payload)
        for forbidden in ("credential_value", "provider_response", "candidate_patch")
    )


def test_cancellation_probe_writer_exclusively_persists_canonical_safe_evidence(
    tmp_path,
) -> None:
    evidence = project_learning_capture_cancellation_probe_evidence(
        coding_agent_id="codex",
        supervision=_completed_capture_stop(),
        operation=SimpleNamespace(
            phase_evidence=_agent_phase_evidence(AgentPhaseExitReason.EXCEPTION),
        ),
        absolute_timeout_seconds=8,
        collected_at_utc=datetime(2026, 8, 8, 8, 0, tzinfo=UTC),
    )
    encoded = encode_learning_capture_cancellation_probe_evidence(evidence)
    result = LearningRuntimeProbeResult(
        fresh_runtime_evidence_bytes=(),
        diagnostic_duration_seconds=(),
        capture_duration_seconds=(),
        capture_cancellation_evidence_bytes=(encoded,),
    )

    seals = write_learning_runtime_cancellation_probe_evidence(
        result,
        output_directory=tmp_path / "cancellation-public",
    )

    assert tuple((item.relative_path, item.byte_count) for item in seals) == (
        ("codex-capture-deadline-cancellation.json", len(encoded)),
    )
    assert (tmp_path / "cancellation-public" / seals[0].relative_path).read_bytes() == encoded


def test_cancellation_probe_writer_rejects_canonical_but_unsafe_evidence(
    tmp_path,
) -> None:
    evidence = project_learning_capture_cancellation_probe_evidence(
        coding_agent_id="codex",
        supervision=_completed_capture_stop(),
        operation=SimpleNamespace(
            phase_evidence=_agent_phase_evidence(AgentPhaseExitReason.EXCEPTION),
        ),
        absolute_timeout_seconds=8,
        collected_at_utc=datetime(2026, 8, 8, 8, 0, tzinfo=UTC),
    )
    payload = json.loads(
        encode_learning_capture_cancellation_probe_evidence(evidence).decode("ascii")
    )
    payload["agent_process_quiescent"] = False
    encoded = (
        json.dumps(
            payload,
            sort_keys=True,
            indent=2,
            ensure_ascii=True,
            allow_nan=False,
        )
        + "\n"
    ).encode("ascii")
    result = LearningRuntimeProbeResult(
        fresh_runtime_evidence_bytes=(),
        diagnostic_duration_seconds=(),
        capture_duration_seconds=(),
        capture_cancellation_evidence_bytes=(encoded,),
    )

    with pytest.raises(ValueError, match="semantics are invalid"):
        write_learning_runtime_cancellation_probe_evidence(
            result,
            output_directory=tmp_path / "cancellation-public",
        )
