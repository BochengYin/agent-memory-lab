"""Synthetic request-ordinal lineage; no provider, subprocess, socket or Docker."""
from dataclasses import replace
import json
from queue import Queue
from pathlib import Path
from threading import Lock
from types import SimpleNamespace

import pytest

from agent_memory_lab.execution.learning_diagnostic_supervisor import (
    CandidateCompleted, DiagnosticActivityKind, DiagnosticActivityObservation,
    DiagnosticActivitySource, DiagnosticEventSink, DiagnosticExecutionFailed,
)
from agent_memory_lab.experiment_orchestrator import memory_probe_runtime as runtime
from agent_memory_lab.implementations.execution import production_docker
from agent_memory_lab.model_gateway.runtime import GatewayProgressEvent, GatewayProgressKind


@pytest.fixture(autouse=True)
def synthetic_only(monkeypatch):
    import os
    import socket
    import subprocess
    import sys
    def forbidden(*_args, **_kwargs):
        pytest.fail("synthetic gateway-correlation test attempted an external actor")
    monkeypatch.setattr(socket, "socket", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(subprocess, "run", forbidden)
    scenarios=Path(__file__).resolve().parents[2]/'benchmarks/coding_agent_memory_continuity/repository_scenarios'
    active=[True]
    denied=[]
    def scope_guard(event,args):
        if (active[0] and event in ('open','os.listdir','os.scandir') and args
                and isinstance(args[0],(str,bytes,Path))
                and Path(os.fsdecode(args[0])).resolve().is_relative_to(scenarios)):
            denied.append(event)
            raise AssertionError('synthetic correlation unit attempted real scenario I/O')
    sys.addaudithook(scope_guard)
    try:
        yield
    finally:
        active[0]=False
        assert denied==[]


def observation(sequence=1, request=17):
    return DiagnosticActivityObservation(sequence, sequence, float(sequence),
        DiagnosticActivitySource.MODEL_GATEWAY,
        DiagnosticActivityKind.MODEL_RESPONSE_TRANSPORT_ERROR_CONNECTION_RESET,
        None, gateway_request_sequence_number=request)


def test_real_gateway_bridge_and_sink_preserve_wire_request_ordinal():
    queue=Queue()
    sink=DiagnosticEventSink(events=queue,monotonic_clock=lambda:1.,started_monotonic=0.)
    events=(GatewayProgressEvent(1,17,GatewayProgressKind.MODEL_REQUEST_ADMITTED),
            GatewayProgressEvent(2,17,GatewayProgressKind.MODEL_RESPONSE_TRANSPORT_ERROR_CONNECTION_RESET))
    class Runtime:
        def observe_attempt_progress(self, **kwargs):
            assert kwargs['after_sequence_number']==0
            return SimpleNamespace(events=events, latest_sequence_number=2)
    lease=object.__new__(production_docker._ProductionGatewayAgentPhaseLease)
    lease._gateway_runtime=Runtime()
    lease._activation=SimpleNamespace(grant=SimpleNamespace(grant_id='synthetic-grant'))
    lease._diagnostic_event_sink=sink
    lease._progress_cursor=0
    lease._gateway_activity_lock=Lock()
    lease._model_request_admitted_count=0
    assert lease._observe_gateway_progress_once() is True
    received=[queue.get_nowait(),queue.get_nowait()]
    assert [getattr(e.observation,'gateway_request_sequence_number',None) for e in received]==[17,17]
    assert [e.observation.source_sequence_number for e in received]==[1,2]
    assert all(e.trusted_progress is None for e in received)
    assert lease._model_request_admitted_count==1 and lease._progress_cursor==2


@pytest.mark.parametrize('ordinal',[0,-1,True,1.5,'1'])
def test_request_ordinal_requires_exact_positive_int(ordinal):
    with pytest.raises(ValueError):observation(request=ordinal)


def test_nongateway_cannot_claim_a_gateway_request():
    with pytest.raises(ValueError):
        DiagnosticActivityObservation(1,1,1.,DiagnosticActivitySource.AGENT_PROCESS,
            DiagnosticActivityKind.AGENT_PROCESS_STARTED,None,gateway_request_sequence_number=1)
    legacy=DiagnosticActivityObservation(1,1,1.,DiagnosticActivitySource.AGENT_PROCESS,
        DiagnosticActivityKind.AGENT_PROCESS_STARTED,None)
    assert legacy.gateway_request_sequence_number is None


def test_sink_rejects_bad_correlation_before_queue_or_progress_changes():
    queue=Queue()
    sink=DiagnosticEventSink(events=queue,monotonic_clock=lambda:1.,started_monotonic=0.)
    for kind,ordinal in ((DiagnosticActivityKind.AGENT_PROCESS_STARTED,1),
                         (DiagnosticActivityKind.MODEL_RESPONSE_COMPLETED,True)):
        with pytest.raises(ValueError):
            sink.observe_activity(kind,source_sequence_number=1,gateway_request_sequence_number=ordinal)
    assert queue.empty()
    assert sink.observe_activity(DiagnosticActivityKind.MODEL_RESPONSE_COMPLETED,
        source_sequence_number=1,gateway_request_sequence_number=17)
    event=queue.get_nowait()
    assert event.observation.gateway_request_sequence_number==17
    assert event.trusted_progress.sequence_number==1
    assert event.observation.trusted_progress_sequence_number==1


@pytest.mark.parametrize('kind',['completed','failed'])
def test_success_and_failure_summary_keep_only_bounded_fixed_gateway_rows(kind):
    observations=tuple(observation(i,(i%73)+1) for i in range(1,601))
    fields=dict(clock_domain_id='synthetic-clock',started_monotonic=0.,
        absolute_deadline_monotonic=2000.,inactivity_deadline_monotonic=1500.,
        trusted_progress_events=(),activity_observations=observations)
    class PrivateCandidate:
        def __repr__(self):raise AssertionError('candidate payload must never be read')
    result=(CandidateCompleted(candidate=PrivateCandidate(),completed_monotonic=1000.,**fields)
        if kind=='completed' else DiagnosticExecutionFailed(failed_monotonic=1000.,**fields))
    summary=runtime._safe_diagnostic_activity_summary(result)
    assert summary['activity_counts']=={'model_response_transport_error_connection_reset':600}
    assert summary['trusted_progress_counts']=={}
    assert summary['gateway_event_count']==600 and summary['gateway_events_truncated'] is True
    assert len(summary['gateway_events'])==256
    assert summary['gateway_events'][0]['source_sequence_number']==345
    assert summary['gateway_events'][-1]=={'source_sequence_number':600,
        'gateway_request_sequence_number':(600%73)+1,
        'kind':'model_response_transport_error_connection_reset','observed_monotonic':600.}
    assert all(set(row)=={'source_sequence_number','gateway_request_sequence_number','kind','observed_monotonic'}
        for row in summary['gateway_events'])
    assert 'candidate' not in json.dumps(summary) and 'cleanup_proven' not in summary
    assert summary['result_success_observed'] is False


@pytest.mark.parametrize('kind',['completed','failed'])
def test_runtime_phase_records_correlation_without_changing_quality_or_cleanup(monkeypatch,tmp_path,kind):
    from tests.unit.test_memory_probe_runtime import fake_backend,plan
    activity=(DiagnosticActivityObservation(1,1,.5,DiagnosticActivitySource.MODEL_GATEWAY,
        DiagnosticActivityKind.MODEL_RESPONSE_TRANSPORT_ERROR_CONNECTION_RESET,None,
        gateway_request_sequence_number=17),)
    failure=DiagnosticExecutionFailed('synthetic-clock',0.,1.,100.,90.,activity_observations=activity)
    backend,*_=fake_backend(monkeypatch,tmp_path,passing=(1,),diagnostic_failure=failure if kind=='failed' else None)
    if kind=='completed':
        original=runtime.LearningDiagnosticSupervisor
        class ObservedSupervisor(original):
            def supervise(self,*args,**kwargs):
                return replace(super().supervise(*args,**kwargs),activity_observations=activity)
        monkeypatch.setattr(runtime,'LearningDiagnosticSupervisor',ObservedSupervisor)
    result=backend.execute(task=plan().episodes[0].target,run_id='synthetic-correlation-run',
        source=False,memory=None,memory_text=None,work_root=tmp_path/'work')
    phase=next(p for p in result.diagnostics['phases'] if p['stage']=='diagnostic')
    assert phase['activity_summary']['gateway_events'][0]['gateway_request_sequence_number']==17
    assert result.diagnostics['cleanup_proven'] is True
    assert result.status==('completed' if kind=='completed' else 'infrastructure_failed')
    if kind=='failed':assert result.target_pass is result.regression_pass is None
    else:assert result.target_pass is True


def test_unknown_legacy_gateway_ordinal_stays_null_and_mutation_fails_closed():
    item=observation(request=None)
    result=DiagnosticExecutionFailed('synthetic-clock',0.,2.,900.,800.,activity_observations=(item,))
    summary=runtime._safe_diagnostic_activity_summary(result)
    assert summary['gateway_event_count']==1
    assert summary['gateway_events'][0]['gateway_request_sequence_number'] is None
    object.__setattr__(item,'gateway_request_sequence_number',True)
    assert runtime._safe_diagnostic_activity_summary(result)=={
        'status':'unavailable','reason':'activity_evidence_invalid'}
