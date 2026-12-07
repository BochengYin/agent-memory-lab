"""Stopped-phase observability must preserve outcomes and exact evidence ownership."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_memory_lab.execution.learning_diagnostic_supervisor import (
    DiagnosticActivityKind, DiagnosticStopped,
)
from tests.unit import test_memory_probe_runtime as runtime_test
from tests.unit.test_learning_diagnostic_supervisor import (
    FakeDiagnosticHandle, ManualClock, ScheduledEventWaiter, supervise,
)

from agent_memory_lab.experiment_orchestrator import memory_probe_runtime as runtime


def stopped(*kinds):
    clock = ManualClock()
    waiter = ScheduledEventWaiter(clock)
    handle = FakeDiagnosticHandle()
    for sequence, kind in enumerate(kinds, 1):
        waiter.at(float(sequence), lambda sequence=sequence,kind=kind:
            handle.events.observe_activity(kind, source_sequence_number=sequence))
    result = supervise(handle, clock, waiter)
    assert type(result) is DiagnosticStopped
    return result


@pytest.mark.parametrize('terminal,exit_seen', [
    (DiagnosticActivityKind.AGENT_SESSION_RESULT_SUCCESS_OBSERVED, False),
    (DiagnosticActivityKind.AGENT_PROCESS_EXIT_ZERO_OBSERVED, True),
])
def test_timed_out_phase_keeps_exact_terminal_counts_without_becoming_a_candidate(
    monkeypatch, tmp_path, terminal, exit_seen,
):
    stop = stopped(terminal, DiagnosticActivityKind.MODEL_RESPONSE_COMPLETED)
    monkeypatch.setattr(runtime_test, 'runtime', runtime)
    backend, *_ = runtime_test.fake_backend(monkeypatch, tmp_path)
    monkeypatch.setattr(runtime, 'LearningDiagnosticSupervisor', lambda: SimpleNamespace(
        supervise=lambda *args, **kwargs: stop))
    result = backend.execute(task=runtime_test.plan().episodes[0].target,
        run_id='private-activity-probe', source=False, memory=None, memory_text=None,
        work_root=tmp_path/'work')
    assert result.status == 'timeout'
    assert not result.target_pass
    assert result.diagnostics['attempts'] == []
    summary = result.diagnostics['phases'][0]['activity_summary']
    assert summary['status'] == 'observed'
    assert summary['activity_counts'] == {terminal.value: 1, 'model_response_completed': 1}
    assert summary['trusted_progress_counts'] == {'model_response_completed': 1}
    assert summary['result_success_observed'] is (not exit_seen)
    assert summary['process_exit_observed'] is exit_seen
    artifact=json.loads((tmp_path/'work'/'telemetry.json').read_text())
    assert artifact['phases'][0]['activity_summary'] == summary


@pytest.mark.parametrize("field", ["activity", "progress"])
def test_summary_rejects_nonexact_or_mutated_enum_evidence_without_reading_payloads(field):
    class Untrusted:
        @property
        def activity_observations(self):
            raise AssertionError('private payload must not be read')
    assert runtime._safe_diagnostic_activity_summary(Untrusted()) is None
    stop = stopped(DiagnosticActivityKind.AGENT_SESSION_RESULT_SUCCESS_OBSERVED,
                   DiagnosticActivityKind.MODEL_RESPONSE_COMPLETED)
    target = stop.activity_observations[0] if field == "activity" else stop.trusted_progress_events[0]
    object.__setattr__(target, "kind", "private payload")
    summary = runtime._safe_diagnostic_activity_summary(stop)
    assert summary == {'status': 'unavailable', 'reason': 'activity_evidence_invalid'}
    assert 'private payload' not in json.dumps(summary)


def gateway_context():
    from dataclasses import replace
    from threading import Event
    from agent_memory_lab.authentication import AgentProvider, CodingTaskGatewayIdentity
    from agent_memory_lab.execution.learning_production_adapters import DockerLearningDiagnosticOperation
    from agent_memory_lab.execution.learning_production_source import ProductionLearningPositionSource
    from agent_memory_lab.experiment_orchestrator.learning_evaluation import LearningPositionOpenRequest
    from agent_memory_lab.models.execution import AgentPhaseExitReason, AgentPhaseUsageEvidence
    from tests.unit import test_authoritative_gateway_evidence as proof
    from tests.unit.test_learning_production_adapters import _agent_phase_evidence, _external_request

    observation=proof._model_runtime_observation_payload(inference_request_count=1)
    canonical=proof._canonical(observation)
    policy=proof._policy()
    policy_evidence=proof._policy_evidence(policy,model_request_count=1,oauth_request_count=0)
    policy_canonical=policy_evidence.canonical_bytes(policy=policy).decode()
    close=replace(proof._evidence(),model_request_count=1,input_tokens=7,output_tokens=3,
        model_usage_event_count=1,
        model_runtime_observation_canonical_json=canonical,
        model_runtime_observation_content_sha256=proof._sha256(canonical),
        gateway_policy_evidence_canonical_json=policy_canonical,
        gateway_policy_evidence_content_sha256=proof._sha256(policy_canonical))
    phase=replace(_agent_phase_evidence(AgentPhaseExitReason.EXCEPTION),
        grant_id=close.grant_id,
        model_usage=AgentPhaseUsageEvidence(1,7,3,10,True),authoritative_gateway_close=close)
    identity=CodingTaskGatewayIdentity('gateway-1','task-1',AgentProvider.CODEX)
    environment=SimpleNamespace(agent_phase=lambda request: None,
        _gateway_runtime=SimpleNamespace(gateway_bundle=SimpleNamespace(identity=identity)))
    operation=DockerLearningDiagnosticOperation(task_environment=environment,
        phase_request=_external_request(Event()),run_candidate=lambda lease:None)
    operation._phase_evidence=phase;operation._done.set()
    position=object.__new__(ProductionLearningPositionSource)
    position._request=LearningPositionOpenRequest('probe-run','scenario','codex','variant','none','task-1',1,(),None)
    position._session=SimpleNamespace(agent_session_id='session-1')
    position._task_environment=environment;position._active_diagnostic_operation=operation
    expected=dict(run_id='probe-run',coding_task_id='task-1',session_id='session-1',attempt_id='attempt-1',task_position=1)
    return position,operation,phase,close,expected


def test_stopped_phase_keeps_only_identity_bound_sealed_gateway_counters():
    position,operation,phase,close,expected=gateway_context()
    observed=runtime._observed_stopped_gateway_runtime(position,operation,**expected)
    assert observed['status']=='observed'
    assert observed['evidence_source']=='stopped_active_diagnostic_phase'
    assert observed['requested_model_id']=='gpt-5'
    assert observed['parameters']=={'reasoning_effort':'high'}
    assert observed['inference_parameter_capture_complete'] is True
    assert observed['inference_request_count']==observed['model_request_count']==1
    assert (observed['input_tokens'],observed['output_tokens'])==(7,3)
    assert observed['model_usage_event_count']==1
    assert 'candidate' not in observed


@pytest.mark.parametrize('mismatch',[
    'session','run','task','attempt','position','phase','operation','environment','gateway','provider','grant','usage',
    'worker_live','partial','unsealed','canonical','untyped',
])
def test_stopped_gateway_mismatch_or_partial_evidence_stays_unknown_without_payloads(mismatch):
    from dataclasses import replace
    from agent_memory_lab.authentication import AgentProvider, CodingTaskGatewayIdentity
    from agent_memory_lab.models.learning_runtime import LearningWorkPhase
    position,operation,phase,close,expected=gateway_context()
    if mismatch=='session':expected['session_id']='other-session'
    elif mismatch=='run':expected['run_id']='other-run'
    elif mismatch=='task':expected['coding_task_id']='other-task'
    elif mismatch=='attempt':expected['attempt_id']='other-attempt'
    elif mismatch=='position':expected['task_position']=2
    elif mismatch=='phase':operation._request=replace(operation._request,learning_phase=LearningWorkPhase.CAPTURE)
    elif mismatch=='operation':position._active_diagnostic_operation=object()
    elif mismatch=='environment':operation._environment=object()
    elif mismatch=='gateway':position._task_environment._gateway_runtime.gateway_bundle.identity=CodingTaskGatewayIdentity('other-gateway','task-1',AgentProvider.CODEX)
    elif mismatch=='provider':position._task_environment._gateway_runtime.gateway_bundle.identity=CodingTaskGatewayIdentity('gateway-1','task-1',AgentProvider.CLAUDE_CODE)
    elif mismatch=='grant':object.__setattr__(phase,'grant_id','other-grant')
    elif mismatch=='usage':object.__setattr__(phase.model_usage,'input_tokens',8)
    elif mismatch=='worker_live':operation._done.clear()
    elif mismatch=='partial':object.__setattr__(phase,'authoritative_gateway_close',None)
    elif mismatch=='unsealed':object.__setattr__(phase,'evidence_segment_sealed',False)
    elif mismatch=='canonical':object.__setattr__(close,'model_runtime_observation_canonical_json','private untrusted payload')
    elif mismatch=='untyped':operation._phase_evidence=SimpleNamespace(authoritative_gateway_close=close)
    observed=runtime._observed_stopped_gateway_runtime(position,operation,**expected)
    assert observed['status']=='unavailable'
    assert 'input_tokens' not in observed and 'parameters' not in observed
    assert 'private untrusted payload' not in json.dumps(observed)


def test_unexpected_stopped_metadata_failure_keeps_original_timeout(monkeypatch,tmp_path,capsys):
    from dataclasses import replace
    from agent_memory_lab.authentication import AgentProvider,CodingTaskGatewayIdentity
    from agent_memory_lab.execution.learning_production_adapters import DockerLearningDiagnosticOperation
    monkeypatch.setattr(runtime_test,'runtime',runtime)
    backend,*_=runtime_test.fake_backend(monkeypatch,tmp_path)
    position,operation,_,_,_=gateway_context()
    run_id='private-activity-probe'
    position._request=replace(position._request,run_id=run_id,coding_task_id='target')
    operation._request=replace(operation._request,attempt_id=run_id+'-attempt-1')
    position._task_environment._gateway_runtime.gateway_bundle.identity=CodingTaskGatewayIdentity('gateway-1','target',AgentProvider.CODEX)
    position.start_diagnostic_operation=lambda request:operation
    close_names=('agent_write_grant_revoked','agent_process_stopped','agent_process_reaped',
        'agent_streams_drained','finalization_completed','memory_cleanup_completed',
        'environment_closed','credential_state_destroyed','isolation_proven')
    position.start_close_operation=lambda lifecycle:SimpleNamespace(**dict.fromkeys(close_names,True))
    class Factory:
        def __init__(self,**kwargs):kwargs['work_root'].mkdir()
        def open_position(self,request):return position
    monkeypatch.setattr(runtime,'ProductionLearningPositionSourceFactory',Factory)
    stop=stopped(DiagnosticActivityKind.AGENT_SESSION_RESULT_SUCCESS_OBSERVED)
    monkeypatch.setattr(runtime,'LearningDiagnosticSupervisor',lambda:SimpleNamespace(
        supervise=lambda *args,**kwargs:stop))
    def broken_metadata(self):raise RuntimeError('private metadata payload')
    monkeypatch.setattr(DockerLearningDiagnosticOperation,'phase_evidence',property(broken_metadata))
    result=backend.execute(task=runtime_test.plan().episodes[0].target,run_id=run_id,
        source=False,memory=None,memory_text=None,work_root=tmp_path/'work')
    assert result.status=='timeout'
    assert result.diagnostics['attempts']==[]
    assert result.diagnostics['phases'][0]['gateway_runtime']=={
        'status':'unavailable','reason':'diagnostic_not_completed'}
    assert 'private metadata payload' not in capsys.readouterr().out+(tmp_path/'work'/'telemetry.json').read_text()


def test_unfinished_operation_skips_metadata_and_keyboardinterrupt_is_not_swallowed(monkeypatch):
    from agent_memory_lab.execution.learning_production_adapters import DockerLearningDiagnosticOperation
    position,operation,_,_,expected=gateway_context()
    def interrupted_metadata(self):raise KeyboardInterrupt()
    monkeypatch.setattr(DockerLearningDiagnosticOperation,'phase_evidence',property(interrupted_metadata))
    operation._done.clear()
    assert runtime._observed_stopped_gateway_runtime(position,operation,**expected)['status']=='unavailable'
    operation._done.set()
    with pytest.raises(KeyboardInterrupt):
        runtime._observed_stopped_gateway_runtime(position,operation,**expected)
