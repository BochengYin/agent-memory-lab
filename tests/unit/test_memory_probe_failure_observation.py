"""Payload-free observations of actual supervised diagnostic failures.

The operation/supervisor are real; no native process or provider is involved.
"""
from contextlib import contextmanager
from dataclasses import replace
import json
from threading import Event
from types import SimpleNamespace

import pytest

from agent_memory_lab.execution.learning_diagnostic_supervisor import (
    DiagnosticExecutionFailed,
    DiagnosticExecutionFailureKind,
    LearningDiagnosticSupervisor,
)
from agent_memory_lab.execution.learning_production_adapters import DockerLearningDiagnosticOperation
from agent_memory_lab.execution.learning_production_source import ProductionLearningPositionSource
from agent_memory_lab.experiment_orchestrator import memory_probe_runtime as runtime
from agent_memory_lab.experiment_orchestrator.learning_evaluation import LearningPositionOpenRequest
from agent_memory_lab.interfaces.coding_agent import AgentOutputParserError
from agent_memory_lab.interfaces.execution_environment import ExecutionEnvironmentError
from agent_memory_lab.model_gateway.attempt_grant import AgentPhaseCloseFailureReason
from agent_memory_lab.models.execution import AgentPhaseExitReason
from agent_memory_lab.models.learning_runtime import LearningWorkPhase
from tests.unit.test_learning_production_adapters import (
    FakeTaskEnvironment, _agent_phase_evidence, _external_request, _agent_phase_usage_seal_partial_record,
)
from tests.unit.test_memory_probe_runtime import fake_backend, plan


PRIVATE_SENTINEL = "synthetic-private-error-payload-never-export"


def _actual_callback_failure(error=None):
    environment = FakeTaskEnvironment(_agent_phase_evidence(AgentPhaseExitReason.NORMAL))
    original_error = error if error is not None else RuntimeError(PRIVATE_SENTINEL)
    callback_calls = []

    def fail_inside_agent_callback(lease):
        callback_calls.append(lease)
        raise original_error

    operation = DockerLearningDiagnosticOperation(
        task_environment=environment,
        phase_request=_external_request(Event()),
        run_candidate=fail_inside_agent_callback,
    )
    result = LearningDiagnosticSupervisor().supervise(
        operation, absolute_timeout_seconds=10, no_progress_timeout_seconds=10,
        control_operation_timeout_seconds=1,
        stop_lifecycle_evidence_id="synthetic-failure-observation-stop",
    )
    assert operation._done.wait(1)
    assert type(result) is DiagnosticExecutionFailed
    assert result.failure_kind is DiagnosticExecutionFailureKind.AGENT_EXECUTION
    assert operation.error is original_error
    assert callback_calls == [environment.lease]
    return operation, result, original_error


def test_runtime_reports_actual_callback_failure_kind_without_changing_outcome_or_cleanup(
    monkeypatch, tmp_path, capsys,
):
    operation, actual_failure, original_error = _actual_callback_failure()
    backend, captures, _factories, cleanups, closes = fake_backend(
        monkeypatch, tmp_path, diagnostic_failure=actual_failure,
    )
    result = backend.execute(
        task=plan().episodes[0].target, run_id="actual-failure-observation", source=False,
        memory=None, memory_text=None, work_root=tmp_path / "work",
    )
    diagnostic = [phase for phase in result.diagnostics["phases"] if phase["stage"] == "diagnostic"]
    assert len(diagnostic) == 1 and diagnostic[0]["result"] == "DiagnosticExecutionFailed"
    assert diagnostic[0]["failure_observation"]["failure_kind"] == actual_failure.failure_kind.value
    assert result.status == "infrastructure_failed" and result.failure_reason == "diagnostic_failed"
    assert result.target_pass is None and result.regression_pass is None
    assert result.diagnostics["cleanup_proven"] is True
    assert not captures and not cleanups and closes == [None]
    assert operation.error is original_error and actual_failure.failure_kind is DiagnosticExecutionFailureKind.AGENT_EXECUTION
    exported = capsys.readouterr().out + (tmp_path / "work" / "telemetry.json").read_text()
    assert PRIVATE_SENTINEL not in exported


def _actual_stage_failure(stage):
    evidence = _agent_phase_evidence(AgentPhaseExitReason.NORMAL)
    original_error = RuntimeError(PRIVATE_SENTINEL)
    original_error.stdout = PRIVATE_SENTINEL
    original_error.provider_payload = PRIVATE_SENTINEL
    original_error.candidate_path = "/private/" + PRIVATE_SENTINEL
    calls = []

    class EvidenceFailingLease:
        @property
        def evidence(self):
            raise original_error

    class Environment(FakeTaskEnvironment):
        @contextmanager
        def agent_phase(self, request):
            self.last_agent_phase_request = request
            if stage == "phase_open":
                raise original_error
            yield EvidenceFailingLease() if stage == "phase_evidence" else self.lease
            if stage == "phase_close":
                raise original_error

    environment = Environment(evidence)

    def callback(lease):
        calls.append("callback")
        if stage == "agent_callback":
            raise original_error
        return object()

    def finish(candidate, actual_evidence):
        calls.append("finish")
        assert actual_evidence is evidence
        if stage == "candidate_evidence":
            raise original_error
        return candidate

    operation = DockerLearningDiagnosticOperation(task_environment=environment,
        phase_request=_external_request(Event()), run_candidate=callback, finish_candidate=finish)
    result = LearningDiagnosticSupervisor().supervise(operation,
        absolute_timeout_seconds=10, no_progress_timeout_seconds=10,
        control_operation_timeout_seconds=1, stop_lifecycle_evidence_id="synthetic-stage-failure-stop")
    assert operation._done.wait(1) and type(result) is DiagnosticExecutionFailed
    assert operation.error is original_error
    expected_kind = (DiagnosticExecutionFailureKind.INFRASTRUCTURE if stage == "phase_open"
        else DiagnosticExecutionFailureKind.CANDIDATE_EVIDENCE if stage == "candidate_evidence"
        else DiagnosticExecutionFailureKind.AGENT_EXECUTION)
    assert result.failure_kind is expected_kind
    assert calls == ([] if stage == "phase_open" else ["callback", "finish"]
        if stage == "candidate_evidence" else ["callback"])
    return operation, result, original_error


def _owned_position(operation):
    position = object.__new__(ProductionLearningPositionSource)
    position._task_environment = operation._environment
    position._active_diagnostic_operation = operation
    position._request = LearningPositionOpenRequest("owned-run", "synthetic-scenario", "codex",
        "synthetic-variant", "synthetic-mechanism", "task-1", 1, (), None)
    position._session = SimpleNamespace(agent_session_id="owned-session")
    return position


def _observe(position, operation, result, **overrides):
    identities = dict(run_id="owned-run", coding_task_id="task-1", session_id="owned-session",
        attempt_id="attempt-1", task_position=1)
    identities.update(overrides)
    return runtime._safe_diagnostic_failure_observation(position, operation, result, **identities)


@pytest.mark.parametrize("stage", ["phase_open", "agent_callback", "phase_close", "phase_evidence", "candidate_evidence"])
def test_owned_real_failure_exports_stage_without_reclassifying_failure_or_payload(stage):
    operation, result, error = _actual_stage_failure(stage)
    position = _owned_position(operation)
    observation = _observe(position, operation, result)
    assert observation["failure_kind"] == result.failure_kind.value
    assert observation["operation"]["status"] == "observed"
    assert observation["operation"]["failure_stage"] == stage
    assert observation["operation"]["exception_class"] == "RuntimeError"
    assert operation.failure_observation_stage == stage and operation.error is error
    assert PRIVATE_SENTINEL not in json.dumps(observation)
    assert "/private/" not in json.dumps(observation)
    assert all(key not in observation["operation"] for key in (
        "message", "args", "stdout", "stderr", "provider_payload", "candidate_path", "cleanup_proven"))


@pytest.mark.parametrize("damage", ["position", "position_subclass", "operation", "inactive", "environment",
    "no_error", "request_type", "run", "task", "position_number", "session", "attempt", "phase"])
def test_unproven_ownership_keeps_typed_failure_kind_but_no_exception_metadata(damage):
    operation, result, _error = _actual_callback_failure()
    position = _owned_position(operation)
    if damage == "position": position = SimpleNamespace(**position.__dict__)
    elif damage == "position_subclass":
        class PositionSubclass(ProductionLearningPositionSource): pass
        derived = object.__new__(PositionSubclass); derived.__dict__.update(position.__dict__)
        position = derived
    elif damage == "operation": operation = SimpleNamespace(**operation.__dict__)
    elif damage == "inactive": position._active_diagnostic_operation = object()
    elif damage == "environment": position._task_environment = object()
    elif damage == "no_error": operation._error = None
    elif damage == "request_type": position._request = SimpleNamespace(**position._request.__dict__)
    elif damage == "run": position._request = replace(position._request, run_id="other-run")
    elif damage == "task": position._request = replace(position._request, coding_task_id="other-task")
    elif damage == "position_number": position._request = replace(position._request, task_position=2)
    elif damage == "session": position._session.agent_session_id = "other-session"
    elif damage == "attempt": operation._request = replace(operation._request, attempt_id="other-attempt")
    elif damage == "phase": operation._request = replace(operation._request, learning_phase=LearningWorkPhase.CAPTURE)
    observation = _observe(position, operation, result)
    assert observation["failure_kind"] == result.failure_kind.value
    assert observation["operation"] == {"status": "unavailable", "reason": "operation_identity_unproven"}
    assert PRIVATE_SENTINEL not in json.dumps(observation)


def test_published_real_failure_is_observable_before_worker_done(monkeypatch):
    environment = FakeTaskEnvironment(_agent_phase_evidence(AgentPhaseExitReason.NORMAL))
    error = RuntimeError(PRIVATE_SENTINEL)
    published, release = Event(), Event()
    callback_calls = []

    def failing_callback(lease):
        callback_calls.append(lease)
        raise error

    operation = DockerLearningDiagnosticOperation(task_environment=environment,
        phase_request=_external_request(Event()), run_candidate=failing_callback)
    actual_start = operation.start_async

    class PublishThenBlock:
        def __init__(self, actual_sink):
            self.actual_sink = actual_sink

        def __getattr__(self, name):
            return getattr(self.actual_sink, name)

        def candidate_failed(self, *args, **kwargs):
            accepted = self.actual_sink.candidate_failed(*args, **kwargs)
            published.set()
            # The real terminal event is already queued. Keep the worker at
            # this boundary until the supervisor's consumer has inspected it.
            release.wait()
            return accepted

    monkeypatch.setattr(operation, "start_async", lambda actual_sink: actual_start(PublishThenBlock(actual_sink)))
    try:
        result = LearningDiagnosticSupervisor().supervise(operation,
            absolute_timeout_seconds=10, no_progress_timeout_seconds=10,
            control_operation_timeout_seconds=1, stop_lifecycle_evidence_id="synthetic-publication-race-stop")
        assert published.wait(1) and not operation._done.is_set()
        assert type(result) is DiagnosticExecutionFailed
        assert result.failure_kind is DiagnosticExecutionFailureKind.AGENT_EXECUTION
        assert operation.error is error and callback_calls == [environment.lease]
        observation = _observe(_owned_position(operation), operation, result)
        assert observation["failure_kind"] == result.failure_kind.value
        assert observation["operation"]["status"] == "observed"
        assert observation["operation"]["failure_stage"] == "agent_callback"
        assert observation["operation"]["exception_class"] == "RuntimeError"
        assert PRIVATE_SENTINEL not in json.dumps(observation)
    finally:
        release.set()
        assert operation._done.wait(1)


def test_failure_observer_ignores_untyped_or_nonfailure_result():
    assert _observe(None, None, None) is None
    assert _observe(None, None, SimpleNamespace(failure_kind=DiagnosticExecutionFailureKind.AGENT_EXECUTION)) is None


def _actual_close_failure(record):
    error = ExecutionEnvironmentError(PRIVATE_SENTINEL)
    # Deliberate corrupted/foreign-record cases must reach the observation
    # guard, rather than fail at the error constructor before the operation.
    error.agent_phase_close_partial_record = record

    class CloseFailingEnvironment(FakeTaskEnvironment):
        @contextmanager
        def agent_phase(self, request):
            self.last_agent_phase_request = request
            yield self.lease
            raise error

    environment = CloseFailingEnvironment(_agent_phase_evidence(AgentPhaseExitReason.EXCEPTION))
    operation = DockerLearningDiagnosticOperation(task_environment=environment,
        phase_request=_external_request(Event()), run_candidate=lambda _lease: object())
    result = LearningDiagnosticSupervisor().supervise(operation,
        absolute_timeout_seconds=10, no_progress_timeout_seconds=10,
        control_operation_timeout_seconds=1, stop_lifecycle_evidence_id="synthetic-close-failure-stop")
    assert operation._done.wait(1) and type(result) is DiagnosticExecutionFailed
    assert result.failure_kind is DiagnosticExecutionFailureKind.AGENT_EXECUTION
    assert operation.error is error
    return operation, result


def test_owned_actual_close_failure_exports_only_typed_allowlisted_partial_diagnosis():
    record = _agent_phase_usage_seal_partial_record()
    operation, result = _actual_close_failure(record)
    observation = _observe(_owned_position(operation), operation, result)
    assert observation["operation"]["failure_stage"] == "phase_close"
    assert observation["operation"]["close_failure"] == {
        "status": "observed",
        "category": record.failure_kind.value,
        "failed_operation": "usage_sealed",
        "failure_reason": AgentPhaseCloseFailureReason.MODEL_OBSERVATION_INEXACT.value,
        "completed_operation_count": len(record.partial_evidence.operations),
        "scope": "Typed partial-close diagnosis only; terminal seal and cleanup unproven.",
    }
    assert all(name not in observation["operation"]["close_failure"] for name in (
        "grant_revoked", "evidence_segment_sealed", "cleanup_proven", "gateway_usage", "partial_evidence"))
    assert PRIVATE_SENTINEL not in json.dumps(observation)


@pytest.mark.parametrize("damage", ["lookalike", "string_reason", "wrong_attempt", "wrong_task"])
def test_untyped_or_crossbound_partial_close_never_exports_close_failure(damage):
    record = _agent_phase_usage_seal_partial_record()
    if damage == "lookalike": record = SimpleNamespace(**record.__dict__)
    elif damage == "string_reason": object.__setattr__(record.partial_evidence, "failure_reason", PRIVATE_SENTINEL)
    elif damage == "wrong_attempt": object.__setattr__(record.partial_evidence.agent_phase.binding, "attempt_id", "other-attempt")
    elif damage == "wrong_task": object.__setattr__(record.partial_evidence.agent_phase.binding, "coding_task_id", "other-task")
    operation, result = _actual_close_failure(record)
    observation = _observe(_owned_position(operation), operation, result)
    assert observation["failure_kind"] == result.failure_kind.value
    assert observation["operation"]["status"] == "observed"
    assert observation["operation"]["close_failure"] == {
        "status": "unavailable", "reason": "typed_partial_close_unavailable"}
    assert PRIVATE_SENTINEL not in json.dumps(observation)


@pytest.mark.parametrize("case", ["exact", "lookalike", "subclass", "damaged_reason"])
def test_agent_adapter_reason_requires_exact_known_error_class_and_allowlisted_value(case):
    class ParserSubclass(AgentOutputParserError): pass
    error = (ParserSubclass(PRIVATE_SENTINEL, safe_reason_code="event_schema_invalid")
        if case == "subclass" else RuntimeError(PRIVATE_SENTINEL) if case == "lookalike"
        else AgentOutputParserError(PRIVATE_SENTINEL, safe_reason_code="event_schema_invalid"))
    if case == "lookalike": error.safe_reason_code = "event_schema_invalid"
    operation, result, original_error = _actual_callback_failure(error)
    if case == "damaged_reason": error.safe_reason_code = PRIVATE_SENTINEL
    observation = _observe(_owned_position(operation), operation, result)
    if case == "exact":
        assert observation["operation"]["agent_adapter_safe_reason"] == "event_schema_invalid"
    else:
        assert "agent_adapter_safe_reason" not in observation["operation"]
    assert operation.error is original_error
    assert PRIVATE_SENTINEL not in json.dumps(observation)


def test_toxic_exception_attributes_leave_metadata_unknown_and_original_failure_unchanged():
    class ToxicError(RuntimeError):
        def __str__(self):
            raise AssertionError("exception contents must never be formatted")

        def __getattribute__(self, name):
            if name == "__traceback__":
                raise RuntimeError(PRIVATE_SENTINEL)
            return super().__getattribute__(name)

    error = ToxicError(PRIVATE_SENTINEL)
    operation, result, original_error = _actual_callback_failure(error)
    observation = _observe(_owned_position(operation), operation, result)
    assert observation["failure_kind"] == result.failure_kind.value
    assert observation["operation"] == {"status": "unavailable", "reason": "operation_identity_unproven"}
    assert operation.error is original_error and result.failure_kind is DiagnosticExecutionFailureKind.AGENT_EXECUTION
    assert PRIVATE_SENTINEL not in json.dumps(observation)
