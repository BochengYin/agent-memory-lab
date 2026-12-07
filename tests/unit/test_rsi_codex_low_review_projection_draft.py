"""Typed synthetic Codex LOW4 close; no native, gateway or provider runs."""
from dataclasses import replace
import json
import pytest
from agent_memory_lab.experiment_orchestrator import memory_probe_codex_low_review_workflow as w
from agent_memory_lab.experiment_orchestrator import memory_probe_codex01591_low as low
from agent_memory_lab.implementations.execution.docker import _captured_text_output_evidence
from agent_memory_lab.model_gateway.attempt_grant import GatewayModelRuntimeObservationEvidence
from agent_memory_lab.models.experiment import ModelRequestParameter
from tests.unit.test_rsi_codex_review_phase_projection import _typed_phase,ATTEMPT,OUTER,TASK
from tests.unit.test_authoritative_gateway_evidence import _canonical,_sha256
from tests.unit.test_rsi_codex_low_review_workflow_draft import stream

def captured(stdout):
 return _captured_text_output_evidence(stdout=stdout,stderr='',output_limit_bytes=65536,streams_truncated=False,termination_requested=False,process_reaped=True,streams_drained=True,process_group_quiescent=True)

def typed_phase():
 phase=_typed_phase(2);close=phase.authoritative_gateway_close
 observed=GatewayModelRuntimeObservationEvidence.from_canonical_bytes(close.model_runtime_observation_canonical_json.encode())
 runtime=replace(observed.model_runtime,requested_model_id='gpt-6.1-sol',resolved_model_id='gpt-6.1-sol',
  model_request_parameters=tuple(ModelRequestParameter(k,v) for k,v in low.PARAMETERS.items()))
 observed=replace(observed,model_runtime=runtime)
 # Keep the real Codex request-identity resolution and all typed counters. The
 # canonical serializer preserves boolean False as JSON false, not "false".
 raw=observed.canonical_bytes.decode();wire=json.loads(raw)
 close=replace(close,model_runtime_content_sha256=_sha256(_canonical(wire['model_runtime'])),model_runtime_observation_canonical_json=raw,model_runtime_observation_content_sha256=_sha256(raw))
 rows=[]
 for i,row in enumerate(phase.process_transcript):
  text='PUBLIC_ROLE_'+str(i);stdout=stream('observed-thread-'+str(i));e=captured(stdout)
  rows.append(replace(row,arguments=low.expected_effective_arguments(text),stdout=stdout,stderr='',output_evidence=e))
 return replace(phase,authoritative_gateway_close=close,process_transcript=tuple(rows))

def project(p):return w.workflow_phase_projection(p,attempt_id=ATTEMPT,outer_session_id=OUTER,position_session_id=OUTER,coding_task_id=TASK)

def test_two_actual_low4_clis_one_authoritative_parent_with_real_remaining():
 p=typed_phase();wire=json.loads(p.authoritative_gateway_close.model_runtime_observation_canonical_json)
 assert wire['provider']=='codex' and wire['resolution_source']=='request_model_identity'
 assert wire['inference_request_count']==wire['request_envelope_observed_count']==2
 assert wire['response_model_observed_count']==wire['claude_stream_error_response_count']==0
 boolean=next(v for v in wire['model_runtime']['model_request_parameters'] if v['name']=='parallel_tool_calls')
 assert boolean['value_type']=='boolean' and boolean['value'] is False
 r=project(p);assert r['status']=='observed'
 assert r['resolved_agent_phase_timeout_seconds']==900 and r['max_provider_requests_per_attempt']==100 and r['max_concurrent_provider_requests']==4
 assert len(r['transcripts'])==2
 for raw,row in zip(p.process_transcript,r['transcripts']):
  assert row['remaining_parent_seconds_at_start']==p.agent_deadline_monotonic-raw.started_monotonic
  assert row['native_argument']['layer']=='effective' and row['codex_low_review_native']['result_output_tokens']>0

@pytest.mark.parametrize('damage',['missing_review','same_thread','output_zero','overlap','raw_hash','wrong_effort'])
def test_typed_chain_rejects_missing_or_unproven_reviewer(damage):
 p=typed_phase();rows=list(p.process_transcript)
 if damage=='missing_review':p=replace(p,process_transcript=tuple(rows[:1]))
 elif damage=='same_thread':p=replace(p,process_transcript=(rows[0],replace(rows[1],stdout=rows[0].stdout,output_evidence=rows[0].output_evidence)))
 elif damage=='output_zero':
  stdout=stream('observed-thread-1',damage='zero_output')
  p=replace(p,process_transcript=(rows[0],replace(rows[1],stdout=stdout,output_evidence=captured(stdout))))
 elif damage=='overlap':p=replace(p,process_transcript=(rows[0],replace(rows[1],started_monotonic=rows[0].started_monotonic)))
 elif damage=='raw_hash':p=replace(p,process_transcript=(rows[0],replace(rows[1],stdout=rows[1].stdout+' ')))
 elif damage=='wrong_effort':
  close=p.authoritative_gateway_close;wire=json.loads(close.model_runtime_observation_canonical_json)
  for param in wire['model_runtime']['model_request_parameters']:
   if param['name']=='reasoning_effort':param['value']='medium'
  raw=_canonical(wire);close=replace(close,model_runtime_content_sha256=_sha256(_canonical(wire['model_runtime'])),model_runtime_observation_canonical_json=raw,model_runtime_observation_content_sha256=_sha256(raw));p=replace(p,authoritative_gateway_close=close)
 assert project(p)['status']=='unavailable_or_invalid'
