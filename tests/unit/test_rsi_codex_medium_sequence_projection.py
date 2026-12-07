"""Typed synthetic MED4 diagnostic and readonly-capture phase projections."""
from dataclasses import replace
from tests.unit.medium_sequence_fixtures import sequence_policy_phase
import json,pytest
from agent_memory_lab.experiment_orchestrator import memory_probe_codex_medium_sequence_workflow as w
from agent_memory_lab.experiment_orchestrator import memory_probe_codex_medium_sequence_profile as p
from agent_memory_lab.implementations.execution.docker import _captured_text_output_evidence
from agent_memory_lab.model_gateway.attempt_grant import GatewayModelRuntimeObservationEvidence
from agent_memory_lab.models.experiment import ModelRequestParameter
from tests.unit.test_rsi_codex_review_phase_projection import _typed_phase,ATTEMPT,OUTER,TASK
from tests.unit.test_authoritative_gateway_evidence import _canonical,_sha256
from tests.unit.test_rsi_codex_low_review_workflow_draft import stream
from agent_memory_lab.experiment_orchestrator.learning_evaluation import LearningCaptureEvidence
from agent_memory_lab.models.learning_evidence import MeasuredTiming
from agent_memory_lab.models.learning_protocol import LearningPhaseEffort
from agent_memory_lab.execution.learning_operation_supervisor import LearningOperationCompleted,LearningOperationPhase,LEARNING_OPERATION_CLOCK_DOMAIN_ID

def output(stdout):return _captured_text_output_evidence(stdout=stdout,stderr='',output_limit_bytes=65536,streams_truncated=False,termination_requested=False,process_reaped=True,streams_drained=True,process_group_quiescent=True)
def typed(capture=False):
 phase=_typed_phase(1 if capture else 2);close=phase.authoritative_gateway_close
 wire=GatewayModelRuntimeObservationEvidence.from_canonical_bytes(close.model_runtime_observation_canonical_json.encode());wire=replace(wire,model_runtime=replace(wire.model_runtime,requested_model_id='gpt-6.1-sol',resolved_model_id='gpt-6.1-sol',model_request_parameters=tuple(ModelRequestParameter(k,v) for k,v in p.PARAMETERS.items())))
 raw=wire.canonical_bytes.decode();payload=json.loads(raw);close=replace(close,model_runtime_content_sha256=_sha256(_canonical(payload['model_runtime'])),model_runtime_observation_canonical_json=raw,model_runtime_observation_content_sha256=_sha256(raw))
 rows=[]
 for i,row in enumerate(phase.process_transcript[:1] if capture else phase.process_transcript):
  text=w._capture_prompt() if capture else 'publicrole'+str(i);thread='reviewthread' if capture else 'thread'+str(i);stdout=stream(thread)
  rows.append(replace(row,arguments=p.expected_effective_arguments(text,capture_thread_id=thread if capture else None),stdout=stdout,stderr='',output_evidence=output(stdout)))
 return sequence_policy_phase(replace(phase,authoritative_gateway_close=close,process_transcript=tuple(rows),resolved_agent_phase_timeout_seconds=900,agent_deadline_monotonic=1900.0))
def operation(**overrides):
 value=LearningCaptureEvidence(capture_id=ATTEMPT,task_position=1,source_attempt_id=ATTEMPT+'-source',source_feedback_id='validated-success:evaluation',agent_session_id=OUTER,
  read_only_workspace_lease_id='capture-read-only-lease:'+ATTEMPT,read_only_workspace_enforcement_evidence_id='capture-read-only-enforcement:'+ATTEMPT,
  read_only_workspace_lease_activated_before_agent=True,candidate_write_capability_absent_throughout=True,candidate_write_attempt_count=0,read_only_workspace_lease_closed=True,
  candidate_tree_before_sha256='a'*64,candidate_tree_after_sha256='a'*64,memory_before_sha256='b'*64,memory_after_sha256='c'*64,
  timing=MeasuredTiming('capture-inner','synthetic-inner-clock',1000.0,1040.0,40.0),reasoning_effort=LearningPhaseEffort.MEDIUM,absolute_timeout_seconds=90,grant_revoked=True,process_reaped=True,streams_drained=True)
 result=LearningOperationCompleted(LearningOperationPhase.CAPTURE,value,LEARNING_OPERATION_CLOCK_DOMAIN_ID,990.0,1042.0,1080.0)
 return replace(result,**overrides)

def project(phase,capture=False,thread='reviewthread'):
 fn=w.capture_phase_projection if capture else w.workflow_phase_projection
 kwargs={'expected_review_thread_sha256':w._sha(thread),'operation_result':operation()} if capture else {}
 return fn(phase,attempt_id=ATTEMPT,outer_session_id=OUTER,position_session_id=OUTER,coding_task_id=TASK,**kwargs)
def test_actual_typed_medium4_parent_and_independent_90capture():
 d=project(typed());c=project(typed(True),True)
 assert d['status']==c['status']=='observed' and d['provider']==c['provider']=='codex'
 assert d['resolved_agent_phase_timeout_seconds']==900 and c['resolved_agent_phase_timeout_seconds']==900 and c['capture_supervisor_absolute_timeout_seconds']==90
 assert len(d['transcripts'])==2 and len(c['transcripts'])==1
 assert d['transcripts'][0]['codex_medium_sequence_native']['first_exec']
 assert c['transcripts'][0]['codex_medium_sequence_capture_native']['resume']
 assert c['transcripts'][0]['native_argument']['layer']=='effective'
 assert d['max_provider_requests_per_attempt']==c['max_provider_requests_per_attempt']==300
 assert d['per_role_gateway_request_counts'] is None
@pytest.mark.parametrize('capture,damage',[(False,'missing'),(False,'same_thread'),(False,'rawhash'),(False,'lowwire'),(True,'freshprefix'),(True,'wrongthread'),(True,'rawhash'),(True,'wrongtimeout'),(True,'lowwire')])
def test_invalid_native_or_close_cannot_promote(capture,damage):
 phase=typed(capture);rows=list(phase.process_transcript)
 if damage=='missing':phase=replace(phase,process_transcript=tuple(rows[:1]))
 elif damage=='same_thread':phase=replace(phase,process_transcript=(rows[0],replace(rows[1],stdout=rows[0].stdout,output_evidence=rows[0].output_evidence)))
 elif damage=='rawhash':phase=replace(phase,process_transcript=(replace(rows[0],stdout=rows[0].stdout+' '),*rows[1:]))
 elif damage=='freshprefix':phase=replace(phase,process_transcript=(replace(rows[0],arguments=p.expected_effective_arguments(w._capture_prompt())),))
 elif damage=='wrongtimeout':phase=replace(phase,resolved_agent_phase_timeout_seconds=90,agent_deadline_monotonic=1090.0)
 elif damage=='lowwire':
  close=phase.authoritative_gateway_close;wire=GatewayModelRuntimeObservationEvidence.from_canonical_bytes(close.model_runtime_observation_canonical_json.encode());params=tuple(ModelRequestParameter(x.name,'low') if x.name=='reasoning_effort' else x for x in wire.model_runtime.model_request_parameters);wire=replace(wire,model_runtime=replace(wire.model_runtime,model_request_parameters=params));raw=wire.canonical_bytes.decode();payload=json.loads(raw)
  phase=replace(phase,authoritative_gateway_close=replace(close,model_runtime_content_sha256=_sha256(_canonical(payload['model_runtime'])),model_runtime_observation_canonical_json=raw,model_runtime_observation_content_sha256=_sha256(raw)))
 assert project(phase,capture,thread='wrong' if damage=='wrongthread' else 'reviewthread')['status']=='unavailable_or_invalid'

@pytest.mark.parametrize('damage',['missing_outer','outer900','wrong_clock','wrong_capture_id','wrong_session','inner600','close_after_outer'])
def test_capture_hard90_is_outer_typed_supervisor_not_fake90transport(damage):
 phase=typed(True);op=operation()
 if damage=='missing_outer':op=None
 elif damage=='outer900':op=operation(deadline_monotonic=1890.0)
 elif damage=='wrong_clock':op=operation(clock_domain_id='different-clock')
 elif damage=='wrong_capture_id':
  value=replace(op.value,capture_id='other-capture',read_only_workspace_lease_id='capture-read-only-lease:other-capture',read_only_workspace_enforcement_evidence_id='capture-read-only-enforcement:other-capture');op=replace(op,value=value)
 elif damage=='wrong_session':op=replace(op,value=replace(op.value,agent_session_id='other-session'))
 elif damage=='inner600':phase=replace(phase,agent_ended_monotonic=1600.0,close_started_monotonic=1600.0,close_deadline_monotonic=1630.0,close_ended_monotonic=1601.0)
 else:phase=replace(phase,close_ended_monotonic=1050.0)
 result=w.capture_phase_projection(phase,attempt_id=ATTEMPT,outer_session_id=OUTER,position_session_id=OUTER,coding_task_id=TASK,expected_review_thread_sha256=w._sha('reviewthread'),operation_result=op)
 assert result['status']=='unavailable_or_invalid'

def test_operation_timing_links_actual_ids_and_only_exact_typed_medium90():
 op=operation();row=w.capture_operation_timing(op)
 assert row['status']=='observed' and row['capture_id']==ATTEMPT and row['agent_session_id']==OUTER
 assert row['source_feedback_id']=='validated-success:evaluation' and row['deadline_monotonic']-row['started_monotonic']==90
 assert w.capture_operation_timing(object())['status']=='unavailable_or_invalid'
 assert w.capture_operation_timing(replace(op,value=replace(op.value,reasoning_effort=LearningPhaseEffort.LOW)))['status']=='unavailable_or_invalid'

@pytest.mark.parametrize('cap,rate,window,concurrency',[(100,20,60,4),(300,21,60,4),(300,20,61,4),(300,20,60,5)])
@pytest.mark.parametrize('capture',[False,True])
def test_old100_or_relaxed_rate_or_concurrency_cannot_be_relabelled(cap,rate,window,concurrency,capture):
 phase=sequence_policy_phase(typed(capture),cap=cap,rate=rate,window=window,concurrency=concurrency)
 assert project(phase,capture)['status']=='unavailable_or_invalid'

def test_inclusive300_actual_typed_policy_and_shared900_remain_observed():
 value=project(sequence_policy_phase(typed(),count=300))
 assert value['status']=='observed' and value['model_request_count']==300
 assert value['max_provider_requests_per_attempt']==300 and value['rate_requests']==20 and value['rate_window_seconds']==60
 assert value['agent_deadline_monotonic']-value['agent_started_monotonic']==900
