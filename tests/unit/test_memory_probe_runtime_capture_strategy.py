"""Exercise strategy routing and evidence projection without an agent process."""
from dataclasses import replace
import hashlib
import json

import pytest

from agent_memory_lab.experiment_orchestrator import memory_probe_runtime as runtime
from agent_memory_lab.experiment_orchestrator import memory_probe_codex01591_memory as client
from agent_memory_lab.experiment_orchestrator.learning_evaluation import LearningCaptureEvidence
from agent_memory_lab.experiment_orchestrator.memory_probe_capture_strategy import (
    CAPTURE_STRATEGY_ID,
)
from agent_memory_lab.experiment_orchestrator.memory_probe_capture_strategy_router import (
    BOUNDED_CAPTURE_STRATEGY_ID, capture_prompt_builder, capture_strategy_descriptor,
)
from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import CAPTURE_SCHEMA_V2
from agent_memory_lab.models.learning_evidence import MeasuredTiming
from tests.unit.test_memory_probe_memory_v2 import CONTENT
from tests.unit.test_memory_probe_runtime import fake_backend, plan


def configure(backend, strategy_id=CAPTURE_STRATEGY_ID):
    backend.plan = replace(backend.plan, source_timeout_seconds=900, reader_timeout_seconds=900,
        evaluation_timeout_seconds=120, source_max_attempts=1, source_effort="medium",
        reader_effort="medium", writer_effort="low", capture_timeout_seconds=90)
    backend.success_capture = True
    backend.capture_format = "transferable-lesson-v2"
    backend.capture_strategy = strategy_id
    backend.native_client_id = "codex01591-memory-v2"
    backend.diagnostic_idle_seconds = 800


@pytest.mark.parametrize("damage", ["target", "format", "budget", "client"])
@pytest.mark.parametrize("strategy_id", [CAPTURE_STRATEGY_ID, BOUNDED_CAPTURE_STRATEGY_ID])
def test_strategy_rejects_wrong_source_boundary_before_workspace(monkeypatch, tmp_path, damage, strategy_id):
    backend, captures, factories, _, _ = fake_backend(monkeypatch, tmp_path)
    configure(backend, strategy_id)
    if damage == "format": backend.capture_format = "original-card-v1"
    if damage == "budget": backend.plan = replace(backend.plan, source_timeout_seconds=899)
    if damage == "client": backend.native_client_id = "codex01591-none-v1"
    work = tmp_path / "not-created"
    with pytest.raises(ValueError):
        backend.execute(task=plan().episodes[0].source, run_id="derived-source",
            source=damage != "target", memory=None, memory_text=None, work_root=work)
    assert not work.exists() and not factories and not captures


@pytest.mark.parametrize("strategy_id", [CAPTURE_STRATEGY_ID, BOUNDED_CAPTURE_STRATEGY_ID])
def test_source_uses_actual_strategy_prompt_and_exports_typed_readonly_capture(monkeypatch, tmp_path, strategy_id):
    backend, captures, _, _, _ = fake_backend(monkeypatch, tmp_path, passing=(1,))
    configure(backend, strategy_id)
    guards = []
    monkeypatch.setattr(client, "require_memory_client_execution",
        lambda *args, **kwargs: guards.append(kwargs["capture_strategy"]))
    original_factory = runtime.ProductionLearningPositionSourceFactory

    class TypedCaptureFactory(original_factory):
        def open_position(self, request):
            session = super().open_position(request)
            original_capture = session.start_capture_operation

            def capture(value):
                original_capture(value)
                lease = value.read_only_workspace_lease
                return LearningCaptureEvidence(
                    capture_id=value.capture_id, task_position=lease.task_position,
                    source_attempt_id=value.source_attempt_id, source_feedback_id=value.source_feedback_id,
                    agent_session_id=lease.agent_session_id, read_only_workspace_lease_id=lease.lease_id,
                    read_only_workspace_enforcement_evidence_id=lease.enforcement_evidence_id,
                    read_only_workspace_lease_activated_before_agent=True,
                    candidate_write_capability_absent_throughout=True, candidate_write_attempt_count=0,
                    read_only_workspace_lease_closed=True, candidate_tree_before_sha256=lease.candidate_tree_sha256,
                    candidate_tree_after_sha256=lease.candidate_tree_sha256,
                    memory_before_sha256="c" * 64, memory_after_sha256="d" * 64,
                    timing=MeasuredTiming("capture-timing", "fake-clock", 0.0, 1.0, 1.0),
                    reasoning_effort=value.phase_policy.effort, absolute_timeout_seconds=90,
                    grant_revoked=True, process_reaped=True, streams_drained=True)

            session.start_capture_operation = capture
            return session

    monkeypatch.setattr(runtime, "ProductionLearningPositionSourceFactory", TypedCaptureFactory)
    (tmp_path / "capture.json").write_text(json.dumps({"schema": CAPTURE_SCHEMA_V2, **CONTENT}))
    outcome = backend.execute(task=plan().episodes[0].source, run_id="derived-source", source=True,
        memory=None, memory_text=None, work_root=tmp_path / "work")
    assert outcome.status == "completed" and outcome.target_pass and outcome.regression_pass
    assert guards == [strategy_id] and len(captures) == 1
    expected = capture_prompt_builder(strategy_id)(output_path=str(runtime.CAPTURE_WORKSPACE_PATH),
        source_outcome="first_try_success")
    assert captures[0].input_text == expected
    descriptor = capture_strategy_descriptor(strategy_id)
    assert outcome.diagnostics["capture_strategy"] == descriptor
    row = next(p for p in outcome.diagnostics["phases"] if p["stage"] == "capture")
    assert row["capture_strategy_id"] == strategy_id
    assert row["capture_strategy_sha256"] == descriptor["sha256"]
    assert row["capture_prompt_sha256"] == hashlib.sha256(expected.encode()).hexdigest()
    evidence = row["capture_evidence"]
    assert len(evidence) == 18 and evidence["reasoning_effort"] == "low"
    assert evidence["candidate_tree_before_sha256"] == evidence["candidate_tree_after_sha256"]
    assert evidence["candidate_tree_after_sha256"] == outcome.diagnostics["attempts"][0]["evaluated_snapshot_sha256"]
    assert evidence["read_only_workspace_lease_closed"] and evidence["candidate_write_attempt_count"] == 0
    assert "memory_before_sha256" not in evidence and "timing" not in evidence
