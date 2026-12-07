"""Real Codex driver + in-memory fake transport; all image facts explicitly test-only."""
from pathlib import Path
from dataclasses import dataclass
import json,uuid,shlex,hashlib
import pytest
from agent_memory_lab.experiment_orchestrator import memory_probe_codex_medium_sequence_workflow as w
from agent_memory_lab.experiment_orchestrator import memory_probe_codex_medium_sequence_profile as p
from agent_memory_lab.implementations.agents.codex.agent import CodexCodingAgent
from agent_memory_lab.interfaces.coding_agent import CodingAgentError
from agent_memory_lab.interfaces.transport import AgentProcessTransport
from agent_memory_lab.models.agent import AgentPhaseRequest,AgentProcessResult,FinalizeCodingTaskSessionRequest,StartCodingTaskSessionRequest
from agent_memory_lab.models.policies import AttemptPolicy
from tools.rsi_memory_study.multirepo_inventory import repo_spec,qualification_spec
from tests.unit.test_rsi_codex_low_review_workflow_draft import stream,SUMMARY
PUBLIC='Public original café 中文 request.'
@dataclass(frozen=True)
class TestBinding:
 __test__=False
 image_content_id:str='UNQUALIFIED_TEST_ONLY_NO_IMAGE'
 def metadata(self):return {'status':'UNQUALIFIED_TEST_FIXTURE','image_content_id':self.image_content_id}
class Transport(AgentProcessTransport):
 def __init__(self,cap=None,damage=None):self.requests=[];self.cap=cap;self.damage=damage
 @property
 def model_request_limit_exhausted(self):return self.cap is not None and len(self.requests)>=self.cap
 def execute_agent_process(self,request):
  self.requests.append(request);thread=request.arguments[-3] if request.arguments[5:7]==('exec','resume') else str(uuid.uuid4())
  return AgentProcessResult(0,stream(thread,damage=self.damage),'')
def wrapper(tmp_path,monkeypatch,*,body=None,capture=False,spec=None):
 import tools.rsi_memory_study.codex_multirepo_images as images
 monkeypatch.setattr(images,'validate_image_binding',lambda binding,**kwargs:binding)
 return w.CodexMediumSequenceWorkflowWrapper(w.workflow_selection(),lambda a:a,repo_spec=spec or qualification_spec(),image_binding=TestBinding(),receipt_path=tmp_path/'receipt.json',memory_text=body,selected_memory_ids=('prior-v2',) if body else (),memory_manifest_sha256='a'*64,capture_enabled=capture)
def actor():return CodexCodingAgent(executable=p.SDK_PREFIX[0],model='gpt-5.6-sol',externally_sandboxed=True,hook_cadence_effect_evidence=None)
def start(text=PUBLIC):return StartCodingTaskSessionRequest('run','memory-probe-synthetic-v2','numeric-related-v1',1,text)
def phase(text=PUBLIC):return AgentPhaseRequest('attempt',text,AttemptPolicy(1,900))
def test_positive_two_fresh_roles_and_capture_resume_review_only(tmp_path,monkeypatch):
 body='bounded public prior lesson';incoming=PUBLIC+w.MEMORY_PREFIX+body
 wrap=wrapper(tmp_path,monkeypatch,body=body,capture=True);session=wrap.build(actor(),lambda a:a).start_coding_task_session(start(incoming));t=Transport()
 session.run_agent_phase(phase(incoming),t)
 for request,suffix in zip(t.requests,(w.IMPLEMENTATION_SUFFIX,w.REVIEW_SUFFIX)):
  assert request.arguments==(*p.SDK_PREFIX,'--',incoming+w._repo_base_suffix(wrap.repo_spec)+suffix)
  assert request.arguments[-1].count(w.MEMORY_PREFIX+body)==1 and SUMMARY not in request.arguments[-1]
 cap=AgentPhaseRequest('run-capture',w._capture_prompt(),AttemptPolicy(1,900));session.run_agent_phase(cap,t)
 assert len(t.requests)==3 and t.requests[2].arguments[:-3]==p.RESUME_PREFIX
 session.finalize(FinalizeCodingTaskSessionRequest('numeric-related-v1'),t)
 r=wrap.metadata()['observed_receipt'];assert r['codex_image_binding']['status']=='UNQUALIFIED_TEST_FIXTURE'
 assert r['completed'] and r['capture']['completed'] and r['local_finalization_returned']
 assert r['public_input_sha256']==hashlib.sha256(PUBLIC.encode()).hexdigest()
 a,b=r['stages'];assert a['native_process']['codex_medium_sequence_native']['native_thread_sha256']!=b['native_process']['codex_medium_sequence_native']['native_thread_sha256']
 c=r['capture']['native_process']['codex_medium_sequence_capture_native'];assert c['resume'] and not c['first_exec'] and c['native_thread_sha256']==b['native_process']['codex_medium_sequence_native']['native_thread_sha256']
 assert r['per_role_gateway_request_counts'] is None and r['semantic_check_execution']=='unknown'
 with pytest.raises(CodingAgentError):session.run_agent_phase(cap,t)
def test_none_has_two_processes_and_no_capture_or_memory(tmp_path,monkeypatch):
 wrap=wrapper(tmp_path,monkeypatch);s=wrap.build(actor(),lambda a:a).start_coding_task_session(start());t=Transport();s.run_agent_phase(phase(),t)
 with pytest.raises(CodingAgentError):s.run_agent_phase(AgentPhaseRequest('run-capture',w._capture_prompt(),AttemptPolicy(1,900)),t)
 assert len(t.requests)==2 and wrap.metadata()['observed_receipt']['memory']['native_argument_inclusion'] is False
@pytest.mark.parametrize('damage',['zero_output','bool_usage','missing_usage','no_message','root_error','second_turn'])
def test_each_role_native_requires_real_output_usage(damage):
 with pytest.raises(CodingAgentError):w.codex_medium_sequence_native_observation((*p.SDK_PREFIX,'--',PUBLIC),stream('thread',damage=damage))
def test_sdk_effective_hashes_and_capture_thread_are_exact():
 sdk=(*p.SDK_PREFIX,'--',PUBLIC);eff=p.expected_effective_arguments(PUBLIC);stdout=stream('thread')
 assert w.codex_medium_sequence_native_observation(sdk,stdout)==w.codex_medium_sequence_effective_native_observation(eff,stdout)
 a=w.codex_medium_sequence_native_argument_observation(sdk,layer='sdk');b=w.codex_medium_sequence_native_argument_observation(eff,layer='effective');assert a['argv_sha256']!=b['argv_sha256'] and a['input_sha256']==b['input_sha256']
 capture=(*p.RESUME_PREFIX,'thread','--',w._capture_prompt());effective=p.expected_effective_arguments(w._capture_prompt(),capture_thread_id='thread')
 assert w.codex_medium_sequence_capture_native_observation(capture,stdout)==w.codex_medium_sequence_effective_capture_native_observation(effective,stdout)
 with pytest.raises(CodingAgentError):w.codex_medium_sequence_capture_native_observation(capture,stream('wrong-thread'))
 with pytest.raises(CodingAgentError):w.codex_medium_sequence_native_observation(capture,stdout)
def test_capacity_does_not_restart_or_invent_reviewer(tmp_path,monkeypatch):
 wrap=wrapper(tmp_path,monkeypatch);s=wrap.build(actor(),lambda a:a).start_coding_task_session(start());t=Transport(cap=1)
 with pytest.raises(CodingAgentError):s.run_agent_phase(phase(),t)
 r=wrap.metadata()['observed_receipt'];assert r['failed'] and not r['completed'] and len(t.requests)==1
 with pytest.raises(CodingAgentError):s.run_agent_phase(phase(),t)
@pytest.mark.parametrize('task,bodybytes',[('large-test-info',0),('large-test-all-methods',6000),('large-test-describe',6000)])
def test_real_public_pandas_complete_role_inputs_fit_native_cap_without_truncation(tmp_path,monkeypatch,task,bodybytes):
 live=Path(__file__).resolve().parents[2]
 path=live/'benchmarks/coding_agent_memory_continuity/repository_scenarios/featurebench-pandas-large-3/public/coding_tasks'/ (task+'.md')
 public=path.read_text();body='x'*bodybytes;incoming=public+(w.MEMORY_PREFIX+body if body else '')
 spec=repo_spec('pandas');wrap=wrapper(tmp_path,monkeypatch,body=body or None,spec=spec)
 session=wrap.build(actor(),lambda a:a).start_coding_task_session(StartCodingTaskSessionRequest('public-input-size-check',spec.scenario_id,task,1,incoming));transport=Transport()
 session.run_agent_phase(AgentPhaseRequest('size-check-attempt',incoming,AttemptPolicy(1,900)),transport)
 assert len(transport.requests)==2
 for request,suffix in zip(transport.requests,(w.IMPLEMENTATION_SUFFIX,w.REVIEW_SUFFIX)):
  expected=incoming+w._repo_base_suffix(spec)+suffix;text=request.arguments[-1]
  expected_sha=hashlib.sha256(expected.encode()).hexdigest();actual_sha=hashlib.sha256(text.encode()).hexdigest()
  assert actual_sha==expected_sha
  preserved=text.startswith(public);assert preserved
  sdk=request.arguments;effective=p.expected_effective_arguments(text)
  assert len(text.encode())<=128000 and len(shlex.quote(text).encode())<131072 and len(shlex.join(sdk).encode())<131072 and len(shlex.join(effective).encode())<131072
  assert w.codex_medium_sequence_native_argument_observation(sdk,layer='sdk')['input_bytes']==len(text.encode())
  assert w.codex_medium_sequence_native_argument_observation(effective,layer='effective')['input_sha256']==expected_sha
