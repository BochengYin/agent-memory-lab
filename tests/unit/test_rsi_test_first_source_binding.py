"""Small synthetic binding/deadline/parser tests; no checker/native/provider runs."""
from contextlib import contextmanager
from dataclasses import replace
from types import SimpleNamespace
import threading

import pytest

from agent_memory_lab.execution import test_first_host_witness as host
from agent_memory_lab.execution.learning_production_adapters import DockerLearningDiagnosticOperation
from agent_memory_lab.execution.learning_production_source import ProductionLearningPositionSource
from agent_memory_lab.experiment_orchestrator.learning_evaluation import LearningDiagnosticAttemptRequest
from agent_memory_lab.experiment_orchestrator import memory_probe_codex_test_first_workflow as workflow
from agent_memory_lab.interfaces.coding_agent import CodingAgentError
from agent_memory_lab.models.agent import AgentPhaseTerminationReason
from agent_memory_lab.models.execution import AgentPhaseExitReason
from agent_memory_lab.models.learning_protocol import LearningPhaseEffort, LearningPhasePolicy
from agent_memory_lab.models.policies import AttemptPolicy
from tests.unit.test_learning_production_adapters import _agent_phase_evidence, _external_request
from tests.unit.test_rsi_codex_independent_review_workflow import RecordingNativeCodex, ScriptedTransport, _start
from tests.unit.test_rsi_codex_test_first_observed_workflow import (
    _command_item, _host_workspace, _jsonl,
)


def test_actual_source_callback_binds_context_lease_before_real_codex_session_run(tmp_path, monkeypatch):
    workspace = _host_workspace(tmp_path / 'workspace')
    order = []; context_active = {'value': False}
    # A real source instance with synthetic dependencies only; no source factory,
    # environment construction, snapshot/evaluation or model request is opened.
    source = object.__new__(ProductionLearningPositionSource)
    source._owner = SimpleNamespace(_probe_mode=True)
    source._closed = False; source._active_diagnostic_operation = None
    source._last_phase_evidence = None; source._test_first_host_witness = None
    source._workspace = workspace; source._clock = lambda: 1000.25
    source._materialized = workspace._last_materialized
    source._policies = SimpleNamespace(attempt_policy=AttemptPolicy(1, 900))
    native = RecordingNativeCodex()
    source._session = native.start_coding_task_session(_start(source._materialized.coding_task.specification))
    witness = source.create_test_first_host_witness(host.test_first_host_witness_spec())
    assert type(witness) is host.TestFirstHostWitness

    class ActualContextLease(ScriptedTransport):
        deadline_monotonic = 1900.25  # Deliberately not the old helper's1900 constant.

    lease = ActualContextLease()
    lease.evidence = replace(_agent_phase_evidence(AgentPhaseExitReason.NORMAL),
        resolved_agent_phase_timeout_seconds=900,
        agent_started_monotonic=1000.25, agent_deadline_monotonic=lease.deadline_monotonic,
        agent_ended_monotonic=1001.0, close_started_monotonic=1001.0,
        close_deadline_monotonic=1003.0, close_ended_monotonic=1002.0)
    request = LearningDiagnosticAttemptRequest('attempt-1', 1, 1, None,
        LearningPhasePolicy(LearningPhaseEffort.MEDIUM, 900, 800))
    real_bind = witness.bind_phase
    def observe_bind(attempt, deadline):
        assert context_active['value'] is True
        assert attempt == request.attempt_id == lease.evidence.attempt_id
        assert deadline == lease.deadline_monotonic
        order.append('bind_from_context_lease')
        return real_bind(attempt, deadline)
    monkeypatch.setattr(witness, 'bind_phase', observe_bind)
    real_run = source._session.run_agent_phase
    def observe_run(phase, transport):
        assert context_active['value'] is True and transport is lease
        assert order[-1] == 'bind_from_context_lease'
        assert witness._attempt_id == phase.attempt_id == request.attempt_id
        assert witness._deadline == lease.deadline_monotonic
        order.append('actual_session_run')
        return real_run(phase, transport)
    monkeypatch.setattr(source._session, 'run_agent_phase', observe_run)

    class Environment:
        @contextmanager
        def agent_phase(self, opened):
            assert opened.attempt_id == request.attempt_id
            context_active['value'] = True; order.append('context_enter')
            try:
                yield lease
            finally:
                context_active['value'] = False; order.append('context_exit')
    completed, failed = [], []
    class Events:
        def candidate_completed(self, result): completed.append(result)
        def candidate_failed(self, *args, **kwargs): failed.append((args, kwargs))
    operation = DockerLearningDiagnosticOperation(task_environment=Environment(),
        phase_request=replace(_external_request(threading.Event()), attempt_policy=source._policies.attempt_policy),
        run_candidate=lambda actual: source._run_agent_diagnostic(request, actual))
    operation.start_async(Events())
    assert operation._done.wait(2.0)
    assert operation.error is None and failed == [] and len(completed) == 1
    assert completed[0].termination_reason is AgentPhaseTerminationReason.COMPLETED
    assert operation.phase_evidence is lease.evidence
    assert order == ['context_enter', 'bind_from_context_lease', 'actual_session_run', 'context_exit']
    assert len(lease.requests) == 1  # Fake transport only; no native executable.


def test_real_host_scan_crossing_bound_phase_deadline_fails_sticky(tmp_path, monkeypatch):
    workspace = _host_workspace(tmp_path / 'workspace')
    now = {'value': 10.0}; reads = []
    witness = host.TestFirstHostWitness(workspace=workspace, clock=lambda: now['value'],
        frozen_spec=host.test_first_host_witness_spec())
    witness.bind_phase('attempt-during-scan', 12.0)
    real_read = host.os.read
    def advance_after_read(fd, size):
        chunk = real_read(fd, size)
        if chunk:
            reads.append(len(chunk)); now['value'] = 12.0
        return chunk
    monkeypatch.setattr(host.os, 'read', advance_after_read)
    with pytest.raises(host.TestFirstHostWitnessError, match='shared_phase_deadline_exhausted'):
        witness.observe('baseline', 'attempt-during-scan')
    assert reads and sum(reads) < 1024  # Small file, no stress or blocked syscall.
    assert witness._failed is True and witness._busy is False
    with pytest.raises(host.TestFirstHostWitnessError): witness.observe('baseline', 'attempt-during-scan')


@pytest.mark.parametrize('item_id', [None, '', True])
def test_exact_command_report_needs_nonempty_typed_item_identity(item_id):
    event = _command_item(); event['item']['id'] = item_id
    with pytest.raises(CodingAgentError): workflow._command_observation(_jsonl([event]), expected_exit=1)
