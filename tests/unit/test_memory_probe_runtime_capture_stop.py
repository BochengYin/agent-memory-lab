"""Payload-free typed capture-stop telemetry; no provider or container is run."""
from dataclasses import asdict, replace
import json
from types import SimpleNamespace

import pytest

from agent_memory_lab.execution.learning_diagnostic_supervisor import (
    DiagnosticActivityKind, DiagnosticActivityObservation, DiagnosticActivitySource,
)
from agent_memory_lab.execution.learning_liveness import TrustedProgressEvent, TrustedProgressKind
from agent_memory_lab.execution.learning_operation_supervisor import (
    LEARNING_OPERATION_CLOCK_DOMAIN_ID, LearningOperationCompleted,
    LearningOperationControlStep, LearningOperationControlStepEvidence,
    LearningOperationControlStepStatus, LearningOperationPhase,
    LearningOperationStopped, LearningOperationStopLifecycleEvidence,
)
from agent_memory_lab.experiment_orchestrator import memory_probe_runtime as runtime
from agent_memory_lab.experiment_orchestrator.memory_probe_protocol import ProbeTask
from tests.unit.test_memory_probe_runtime import fake_backend


def capture_stop():
    progress = TrustedProgressEvent(1, 10.0, TrustedProgressKind.MODEL_RESPONSE_COMPLETED)
    activity = DiagnosticActivityObservation(
        1, 1, 10.0, DiagnosticActivitySource.MODEL_GATEWAY,
        DiagnosticActivityKind.MODEL_RESPONSE_COMPLETED, 1)
    lifecycle = LearningOperationStopLifecycleEvidence(
        evidence_id="run-capture-stop", phase=LearningOperationPhase.CAPTURE,
        steps=tuple(LearningOperationControlStepEvidence(
            step=step, status=LearningOperationControlStepStatus.COMPLETED,
            started_monotonic=91.0 + index, deadline_monotonic=98.5 + index,
            ended_monotonic=91.1 + index,
        ) for index, step in enumerate(LearningOperationControlStep)),
        aggregate_started_monotonic=91.0, aggregate_deadline_monotonic=121.0,
    )
    return LearningOperationStopped(
        phase=LearningOperationPhase.CAPTURE, clock_domain_id=LEARNING_OPERATION_CLOCK_DOMAIN_ID,
        started_monotonic=1.0, stopped_monotonic=91.0, deadline_monotonic=91.0,
        lifecycle=lifecycle, trusted_progress_events=(progress,), activity_observations=(activity,),
    )


def test_typed_capture_stop_keeps_only_replayable_control_fields_and_no_payload():
    stopped = capture_stop()
    # Opaque operation/body attributes must never be inspected or serialized.
    object.__setattr__(stopped, "value", {"provider_body": "SECRET_PROVIDER_BODY"})
    object.__setattr__(stopped, "private_candidate_patch", "SECRET_CANDIDATE_PATCH")
    projected = runtime._safe_capture_operation_stop(stopped)
    assert set(projected) == {
        "phase", "clock_domain_id", "started_monotonic", "stopped_monotonic",
        "deadline_monotonic", "lifecycle",
    }
    assert projected["phase"] == "capture"
    assert projected["deadline_monotonic"] - projected["started_monotonic"] == 90
    assert projected["lifecycle"] == asdict(stopped.lifecycle)
    encoded = json.dumps(projected)
    assert all(forbidden not in encoded for forbidden in (
        "SECRET_", "provider_body", "candidate_patch", "trusted_progress",
        "activity_observations", "model_response_completed",
    ))
    # A downstream verifier can reconstruct the exact typed lifecycle from JSON;
    # the telemetry projection itself does not assign any quality verdict.
    payload = json.loads(encoded)
    life = payload["lifecycle"]
    rebuilt = LearningOperationStopLifecycleEvidence(
        **{**life, "phase": LearningOperationPhase(life["phase"]),
           "steps": tuple(LearningOperationControlStepEvidence(
               **{**step, "step": LearningOperationControlStep(step["step"]),
                  "status": LearningOperationControlStepStatus(step["status"])})
               for step in life["steps"])})
    assert rebuilt == stopped.lifecycle and rebuilt.completed


@pytest.mark.parametrize("kind", ["lookalike", "subclass", "evaluation", "completed"])
def test_only_exact_typed_stopped_capture_is_projected(kind):
    stopped = capture_stop()
    if kind == "lookalike":
        result = SimpleNamespace(**asdict(stopped))
    elif kind == "subclass":
        class Subclass(LearningOperationStopped):
            pass
        result = Subclass(**stopped.__dict__)
    elif kind == "evaluation":
        result = replace(stopped, phase=LearningOperationPhase.EVALUATION,
            lifecycle=replace(stopped.lifecycle, phase=LearningOperationPhase.EVALUATION))
    else:
        result = LearningOperationCompleted(LearningOperationPhase.CAPTURE,
            {"provider_body": "SECRET_COMPLETED_BODY"}, "clock", 1.0, 2.0, 91.0)
    assert runtime._safe_capture_operation_stop(result) is None


def test_capture_timeout_phase_persists_stop_without_changing_runtime_outcome(monkeypatch, tmp_path, capsys):
    backend, _captures, _factories, _cleanups, _closes = fake_backend(
        monkeypatch, tmp_path, passing=(1,))
    stopped = capture_stop()
    object.__setattr__(stopped, "value", "SECRET_PROVIDER_BODY")

    class Supervisor:
        def supervise(self, operation, **kwargs):
            if kwargs["phase"] is LearningOperationPhase.CAPTURE:
                assert kwargs["absolute_timeout_seconds"] == 90
                return stopped
            return LearningOperationCompleted(kwargs["phase"], operation, "clock", 0.0, 1.0, 100.0)

    monkeypatch.setattr(runtime, "LearningOperationSupervisor", Supervisor)
    work = tmp_path / "work"
    outcome = backend.execute(task=ProbeTask("scenario", "source"), run_id="run",
        source=True, memory=None, memory_text=None, work_root=work)
    telemetry = json.loads((work / "telemetry.json").read_text())
    phase = next(row for row in telemetry["phases"] if row["stage"] == "capture")
    assert outcome.status == "timeout" and outcome.failure_reason == "capture_failed"
    assert outcome.card is None
    assert phase["result"] == "LearningOperationStopped"
    assert phase["operation_stop"] == json.loads(json.dumps(runtime._safe_capture_operation_stop(stopped)))
    assert all("operation_stop" not in row for row in telemetry["phases"] if row["stage"] != "capture")
    assert telemetry["attempts"][0]["target_passed"] is True
    assert telemetry["attempts"][0]["regression_passed"] is True
    assert telemetry["cleanup_proven"] is True
    assert "SECRET_PROVIDER_BODY" not in (work / "telemetry.json").read_text()
    assert "SECRET_PROVIDER_BODY" not in capsys.readouterr().out
