"""Actual backend dispatch under fake environment/evaluator; no native/model calls."""
from dataclasses import replace
from types import SimpleNamespace
import pytest
from agent_memory_lab.experiment_orchestrator import memory_probe_runtime as runtime
from agent_memory_lab.experiment_orchestrator import memory_probe_codex_medium_sequence_workflow as w
from agent_memory_lab.experiment_orchestrator.memory_probe_protocol import ProbeTask
from agent_memory_lab.models.learning_protocol import LearningPhaseEffort
from tests.unit import test_memory_probe_runtime as f
from tests.unit.test_memory_probe_memory_v2 import card
class Wrapper:
 workflow_id=w.WORKFLOW_ID
 def build(self,agent,composer):
  assert composer(agent) is agent;return agent
 def metadata(self):
  return {'configured':{'workflow_id':w.WORKFLOW_ID},'application_status':'not_observed','observed_receipt':{'stages':[{}, {'native_process':{'codex_medium_sequence_native':{'native_thread_sha256':'a'*64}}}]}}
def backend(monkeypatch,tmp_path,capture=False):
 b,captures,factories,cleanups,closes=f.fake_backend(monkeypatch,tmp_path,passing=(1,))
 b.plan=replace(b.plan,source_effort='medium',reader_effort='medium',writer_effort='medium',source_timeout_seconds=900,reader_timeout_seconds=900,evaluation_timeout_seconds=180,source_max_attempts=1)
 b.native_client_id='codex01591-medium-sequence-v1';b.capture_format='transferable-lesson-v2';b.success_capture=capture;b.diagnostic_idle_seconds=800
 b.runtime=SimpleNamespace(agents=(SimpleNamespace(coding_agent_id='codex',image=b.agent_runtime.image),));b.agent_wrapper=Wrapper()
 return b,captures,factories,closes

def test_new_guard_refuses_before_environment_or_position(monkeypatch,tmp_path):
 b,_,factories,_=backend(monkeypatch,tmp_path)
 def refuse(*a,**k):raise ValueError('strictnewguard')
 monkeypatch.setattr(w,'require_workflow_execution',refuse)
 with pytest.raises(ValueError,match='strictnewguard'):b.execute(task=ProbeTask('swe-context-sympy-10','rel-19484'),run_id='run',source=False,memory=None,memory_text=None,work_root=tmp_path/'work')
 assert not factories and not (tmp_path/'work').exists()

def test_identity_projection_cli1591_and_real_medium_capture_policy_dispatch(monkeypatch,tmp_path):
 b,captures,factories,closes=backend(monkeypatch,tmp_path,True);seen=[]
 monkeypatch.setattr(w,'require_workflow_execution',lambda *a,**k:seen.append(('guard',k['native_client_id'])))
 monkeypatch.setattr(runtime,'_PromptAgent',lambda *a,**k:pytest.fail('duplicatelegacybase'))
 evidence=object();monkeypatch.setattr(f.FakePositionSession,'_last_phase_evidence',evidence,raising=False)
 monkeypatch.setattr(w,'workflow_phase_projection',lambda actual,**k:seen.append(('diag',actual)) or {'status':'observed','scope':'syntheticdispatchonly'})
 def projection(actual,**kwargs):
  assert actual is evidence and kwargs['expected_review_thread_sha256']=='a'*64
  seen.append(('capture',kwargs['attempt_id']));return {'status':'unavailable_or_invalid','scope':'syntheticdispatchonly'}
 monkeypatch.setattr(w,'capture_phase_projection',projection)
 monkeypatch.setattr(runtime,'read_transferable_capture',lambda *a,**k:replace(card(),memory_id=k['memory_id'],source_task_id=k['source_task_id'],source_revision=k['source_revision']))
 result=b.execute(task=ProbeTask('swe-context-sympy-10','rel-19484'),run_id='run',source=True,memory=None,memory_text=None,work_root=tmp_path/'work')
 assert result.status=='completed' and result.target_pass is result.regression_pass is True
 assert factories[0]['probe_codex_cli_version']=='0.159.1'
 assert len(captures)==1 and captures[0].phase_policy.effort is LearningPhaseEffort.MEDIUM and captures[0].phase_policy.absolute_timeout_seconds==90
 row=next(x for x in result.diagnostics['phases'] if x['stage']=='capture')
 assert row['codex_medium_sequence_capture_phase']['status']=='unavailable_or_invalid'
 assert row['capture_operation_timing']['status']=='unavailable_or_invalid'
 assert [x[0] for x in seen]==['guard','diag','capture'] and closes

@pytest.mark.parametrize('damage',['bool_budget','wrong_eval','wrong_format','writer_strategy','wrong_effort'])
def test_study_rejects_invalid_new_scope_before_image_admission(monkeypatch,tmp_path,damage):
 from agent_memory_lab.experiment_orchestrator.memory_probe_study_run import Study
 import tools.rsi_memory_study.codex_multirepo_images as images
 monkeypatch.setattr(images,'codex_sequence_image_admission_request',lambda *a,**k:pytest.fail('imageadmissionbeforeconfigguard'))
 config=dict(source_seconds=900,reader_seconds=900,source_attempts=1,reader_effort='medium',agent_id='codex',evaluation_seconds=180,success_capture=True,native_client_id='codex01591-medium-sequence-v1',capture_format='transferable-lesson-v2',solver_lock=tmp_path/'lock.json')
 if damage=='bool_budget':config['reader_seconds']=True
 elif damage=='wrong_eval':config['evaluation_seconds']=120
 elif damage=='wrong_format':config['capture_format']='original-card-v1'
 elif damage=='writer_strategy':config['capture_strategy']='transferable-derived-laws-v3'
 else:config['reader_effort']='low'
 with pytest.raises(ValueError):Study(tmp_path/'study',**config)

def test_study_establishes_typed_medium_writer_before_backend_and_uses_new_admission(monkeypatch,tmp_path):
 import sys
 from types import SimpleNamespace
 from agent_memory_lab.experiment_orchestrator import memory_probe_study_run as module
 import tools.rsi_memory_study.codex_multirepo_images as images
 import agent_memory_lab.execution.container_image_admission as admission
 calls=[];lock=tmp_path/'UNQUALIFIED_TEST_LOCK.json';lock.write_text('{"testonly":true}')
 marker=object()
 monkeypatch.setattr(images,'codex_sequence_image_admission_request',lambda p:calls.append(('request',p.read_bytes())) or marker)
 def admit(request,**kwargs):assert request is marker;calls.append(('admit',None));return SimpleNamespace(image_content_id='UNQUALIFIED_TEST_ONLY')
 monkeypatch.setattr(admission,'inspect_and_admit_container_image',admit)
 class Backend:
  def __init__(self,plan,**kwargs):
   assert (plan.source_effort,plan.reader_effort,plan.writer_effort)==('medium','medium','medium')
   self.plan=plan;calls.append(('backend',kwargs['native_client_id']))
 monkeypatch.setattr(module,'ProductionProbeBackend',Backend)
 fake=SimpleNamespace(__version__='0.9.0',get_encoding=lambda name:SimpleNamespace(encode=lambda text,**kwargs:list(text.encode())) )
 monkeypatch.setitem(sys.modules,'tiktoken',fake);monkeypatch.setenv('TIKTOKEN_CACHE_DIR','TEST_OLD_VALUE')
 study=module.Study(tmp_path/'study',source_seconds=900,reader_seconds=900,source_attempts=1,reader_effort='medium',agent_id='codex',evaluation_seconds=180,success_capture=True,native_client_id='codex01591-medium-sequence-v1',capture_format='transferable-lesson-v2',solver_lock=lock)
 assert [x[0] for x in calls]==['request','admit','backend']
 assert study.plan.writer_effort=='medium' and study.image_id=='UNQUALIFIED_TEST_ONLY'


def terminal_context(*, count=300, local_denial=True):
 from tests.unit.test_calibration_activity_observability import gateway_context
 from tests.unit.test_rsi_codex_medium_sequence_projection import typed
 from tests.unit.medium_sequence_fixtures import sequence_policy_phase
 from agent_memory_lab.model_gateway.policy import (AttemptGatewayPolicy, AttemptGatewayPolicyEvidence,
  DeclaredRouteObservation, GatewayDenialEvidence, GatewayDenialCategory,
  HttpStatusCount, BoundedLatencySummary, LimitEnforcementVerdict)
 from agent_memory_lab.models.execution import AgentPhaseExitReason
 from tests.unit.test_authoritative_gateway_evidence import _sha256
 position,operation,_,_,expected=gateway_context()
 phase=sequence_policy_phase(typed(),count=count);close=phase.authoritative_gateway_close
 close=replace(close,coding_task_id=expected['coding_task_id'],attempt_id=expected['attempt_id'],grant_id='sequence-grant')
 if local_denial:
  policy=AttemptGatewayPolicy.from_canonical_bytes(close.attempt_gateway_policy_canonical_json.encode())
  evidence=AttemptGatewayPolicyEvidence.from_canonical_bytes(close.gateway_policy_evidence_canonical_json.encode(),policy=policy)
  surface=replace(evidence.model,received_request_count=count+1,denied_request_count=1,
   declared_routes=(DeclaredRouteObservation(policy.model.allowed_routes[0],count+1,count,1),),
   denials=(GatewayDenialEvidence(GatewayDenialCategory.ATTEMPT_REQUEST_LIMIT,policy.model.allowed_routes[0],429,1),),
   status_counts=(HttpStatusCount(200,count),HttpStatusCount(429,1)),
   latency=BoundedLatencySummary(count+1,1,1,count+1),request_limit_verdict=LimitEnforcementVerdict.LIMIT_ENFORCED)
  evidence=replace(evidence,model=surface);raw=evidence.canonical_bytes(policy=policy).decode()
  close=replace(close,gateway_policy_evidence_canonical_json=raw,gateway_policy_evidence_content_sha256=_sha256(raw))
 phase=replace(phase,attempt_id=expected['attempt_id'],grant_id='sequence-grant',
  exit_reason=AgentPhaseExitReason.EXCEPTION,authoritative_gateway_close=close)
 operation._phase_evidence=phase
 operation._request=replace(operation._request,attempt_policy=replace(operation._request.attempt_policy,agent_phase_timeout_seconds=900),
  phase_deadline_policy=replace(operation._request.phase_deadline_policy,agent_phase_close_timeout_seconds=30))
 return position,operation,close,expected


def test_new_sequence_terminal_public_close_is_exact_bounded_hash_replay_and_not_old_default():
 import hashlib,json
 from dataclasses import fields
 from agent_memory_lab.models.execution import AuthoritativeGatewayCloseEvidence
 from agent_memory_lab.model_gateway.policy import AttemptGatewayPolicy,AttemptGatewayPolicyEvidence
 position,operation,close,expected=terminal_context()
 object.__setattr__(close,'authorization','PRIVATE_AUTH_SENTINEL')
 object.__setattr__(close,'raw_body','PRIVATE_BODY_SENTINEL')
 default=runtime._observed_stopped_gateway_runtime(position,operation,**expected)
 assert 'sequence_terminal' not in default
 observed=runtime._observed_stopped_gateway_runtime(position,operation,**expected,include_sequence_terminal=True)
 terminal=observed['sequence_terminal'];assert terminal['status']=='observed'
 raw=json.dumps(terminal,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False)
 assert len(raw.encode())<=16384 and all(s not in raw for s in ('PRIVATE_AUTH_SENTINEL','PRIVATE_BODY_SENTINEL','process_transcript','publicrole'))
 content={k:v for k,v in terminal.items() if k!='content_sha256'}
 assert terminal['content_sha256']==hashlib.sha256(json.dumps(content,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False).encode()).hexdigest()
 assert set(terminal['authoritative_close'])=={f.name for f in fields(AuthoritativeGatewayCloseEvidence)}
 assert terminal['run_id']==expected['run_id'] and terminal['agent_session_id']==expected['session_id']
 assert terminal['phase']['attempt_id']==expected['attempt_id'] and terminal['phase']['grant_id']==close.grant_id
 assert terminal['phase']['resolved_agent_phase_timeout_seconds']==900
 policy=AttemptGatewayPolicy.from_canonical_bytes(terminal['authoritative_close']['attempt_gateway_policy_canonical_json'].encode())
 evidence=AttemptGatewayPolicyEvidence.from_canonical_bytes(terminal['authoritative_close']['gateway_policy_evidence_canonical_json'].encode(),policy=policy)
 assert policy.model.max_provider_requests_per_attempt==300 and evidence.model.provider_request_count==300
 assert evidence.model.denied_request_count==1 and evidence.model.provider_429_response_count==0
 assert observed['gateway_admission']['model']['attempt_request_limit']==300
 assert observed['gateway_admission']['model']['denials']==[{'category':'attempt_request_limit','response_status_code':429,'count':1}]


@pytest.mark.parametrize('damage',['old_policy','foreign_operation','live_worker','unsealed','wrong_run','late_old_seal'])
def test_terminal_scope_cannot_relabel_old100_or_read_a_stale_or_foreign_operation(damage,monkeypatch):
 from tests.unit.medium_sequence_fixtures import sequence_policy_phase
 position,operation,_,expected=terminal_context(count=2,local_denial=False)
 if damage=='old_policy':operation._phase_evidence=sequence_policy_phase(operation.phase_evidence,cap=100)
 elif damage=='foreign_operation':position._active_diagnostic_operation=object()
 elif damage=='live_worker':operation._done.clear()
 elif damage=='unsealed':object.__setattr__(operation.phase_evidence,'evidence_segment_sealed',False)
 elif damage=='wrong_run':expected['run_id']='foreign-run'
 else:operation._phase_evidence=None
 monkeypatch.setattr(runtime.ProductionLearningPositionSource,'_last_phase_evidence',property(lambda self:pytest.fail('stale seal fallback')),raising=False)
 value=runtime._observed_stopped_gateway_runtime(position,operation,**expected,include_sequence_terminal=True)
 assert value.get('sequence_terminal',{}).get('status')!='observed'


def test_terminal_oversize_is_failclosed_and_preserves_existing_summary(monkeypatch):
 import json
 from types import SimpleNamespace
 position,operation,_,expected=terminal_context(count=2,local_denial=False)
 real=json.dumps
 def oversized(value,*args,**kwargs):
  raw=real(value,*args,**kwargs)
  return raw+' '*16384 if type(value) is dict and value.get('schema')=='rsi-memory-v1.sequence-terminal-gateway/v1' else raw
 monkeypatch.setattr(runtime,'json',SimpleNamespace(loads=json.loads,dumps=oversized))
 value=runtime._observed_stopped_gateway_runtime(position,operation,**expected,include_sequence_terminal=True)
 assert value['status']==value['gateway_admission']['status']=='observed'
 assert value['sequence_terminal']=={'status':'unavailable','reason':'sequence_terminal_exceeds_bound'}

@pytest.mark.parametrize('workflow_id,module_name,expected_optin',[
 ('codex-medium-multirepo-sequence-v1','memory_probe_codex_medium_sequence_workflow',True),
 ('claude-medium-multirepo-sequence-v1','memory_probe_claude_medium_sequence_workflow',True),
 ('claude-low-implement-review-v1','memory_probe_claude_review_workflow',False),
])
def test_actual_failure_phase_dispatch_opts_in_only_the_two_new_medium_sequences(monkeypatch,tmp_path,workflow_id,module_name,expected_optin):
 import importlib
 from tests.unit.test_calibration_activity_observability import stopped
 b,_,_,closes=backend(monkeypatch,tmp_path)
 wrapper=Wrapper();wrapper.workflow_id=workflow_id;b.agent_wrapper=wrapper
 if workflow_id.startswith('claude-'):b.native_client_id=None
 module=importlib.import_module('agent_memory_lab.experiment_orchestrator.'+module_name)
 monkeypatch.setattr(module,'require_workflow_execution',lambda *a,**k:None)
 monkeypatch.setattr(module,'workflow_phase_projection',lambda *a,**k:{'status':'unavailable_or_invalid'})
 stop=stopped();monkeypatch.setattr(runtime,'LearningDiagnosticSupervisor',lambda:SimpleNamespace(supervise=lambda *a,**k:stop))
 seen=[]
 def observed(position,operation,**kwargs):
  seen.append(kwargs)
  return {'status':'unavailable','scope':'synthetic_dispatch_only'}
 monkeypatch.setattr(runtime,'_observed_stopped_gateway_runtime',observed)
 result=b.execute(task=ProbeTask('swe-context-sympy-10','rel-19484'),run_id='run',source=False,memory=None,memory_text=None,work_root=tmp_path/'work')
 assert result.status=='timeout' and closes and len(seen)==1
 assert seen[0].get('include_sequence_terminal',False) is expected_optin
 if not expected_optin:assert 'include_sequence_terminal' not in seen[0]
 assert not result.diagnostics['attempts']
