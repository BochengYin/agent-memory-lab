"""PRIVATE future real-driver/fake-transport tests; compile only in this window."""
from copy import deepcopy
import json,uuid
import pytest
from agent_memory_lab.experiment_orchestrator import memory_probe_codex_low_review_workflow as w
from agent_memory_lab.experiment_orchestrator import memory_probe_codex01591_low as low
from agent_memory_lab.experiment_orchestrator.memory_probe_agent_policy import CONTRACT_CONTRASTS_POLICY_SUFFIX,_CLAUDE_LOW_PY39_GUIDANCE,_NONE_EXPERIENCE_FRAME
from agent_memory_lab.implementations.agents.codex.agent import CodexCodingAgent
from agent_memory_lab.interfaces.coding_agent import CodingAgentError
from agent_memory_lab.interfaces.transport import AgentProcessTransport
from agent_memory_lab.models.agent import AgentPhaseRequest,AgentProcessResult,FinalizeCodingTaskSessionRequest,StartCodingTaskSessionRequest
from agent_memory_lab.models.policies import AttemptPolicy

PUBLIC='Public original café 中文 request.'
SUMMARY='SYNTHETIC_FIRST_ROLE_EXPLANATION_NEVER_FORWARDED'
def stream(thread,*,damage=None):
 events=[{'type':'thread.started','thread_id':thread},{'type':'turn.started'},
  {'type':'item.completed','item':{'id':'item_0','type':'agent_message','text':SUMMARY}},
  {'type':'turn.completed','usage':{'input_tokens':5,'cached_input_tokens':1,'output_tokens':2}}]
 if damage=='zero_output':events[-1]['usage']['output_tokens']=0
 elif damage=='bool_usage':events[-1]['usage']['input_tokens']=True
 elif damage=='missing_usage':events[-1].pop('usage')
 elif damage=='no_message':events.pop(2)
 elif damage=='root_error':events.insert(1,{'type':'error','message':'sensitive payload'})
 elif damage=='second_turn':events.append(deepcopy(events[-1]))
 return ''.join(json.dumps(e)+'\n' for e in events)

class Transport(AgentProcessTransport):
 def __init__(self,cap=None):self.requests=[];self.cap=cap
 @property
 def model_request_limit_exhausted(self):return self.cap is not None and len(self.requests)>=self.cap
 def execute_agent_process(self,request):
  self.requests.append(request);return AgentProcessResult(0,stream(str(uuid.uuid4())),'')

def actor():return CodexCodingAgent(executable='/usr/local/bin/codex',model='gpt-5.6-sol',externally_sandboxed=True,hook_cadence_effect_evidence=None)
def wrap(tmp_path):return w.CodexLowReviewWorkflowWrapper(w.workflow_selection(),lambda a:a,receipt_path=tmp_path/'receipt.json')
def start():return StartCodingTaskSessionRequest('run','memory-probe-synthetic-v2','numeric-related-v1',1,PUBLIC)
def phase():return AgentPhaseRequest('attempt',PUBLIC,AttemptPolicy(1,900))

def test_two_actual_sdk_roles_exact_common_base_without_empty_frames(tmp_path):
 wrapper=wrap(tmp_path);session=wrapper.build(actor(),lambda a:a).start_coding_task_session(start());t=Transport()
 session.run_agent_phase(phase(),t);session.finalize(FinalizeCodingTaskSessionRequest('numeric-related-v1'),t)
 assert len(t.requests)==2
 for req,suffix in zip(t.requests,(w.IMPLEMENTATION_SUFFIX,w.REVIEW_SUFFIX)):
  assert req.arguments==(*low.SDK_PREFIX,'--',PUBLIC+w.BASE_SUFFIX+suffix)
  assert SUMMARY not in req.arguments[-1] and _NONE_EXPERIENCE_FRAME not in req.arguments[-1]
 assert w.BASE_SUFFIX=='\n\n'+_CLAUDE_LOW_PY39_GUIDANCE+CONTRACT_CONTRASTS_POLICY_SUFFIX
 meta=wrapper.metadata();r=meta['observed_receipt'];assert meta['application_status']=='completed'
 assert len({x['native_process']['codex_low_review_native']['native_thread_sha256'] for x in r['stages']})==2
 assert all(x['native_process']['codex_low_review_native']['result_output_tokens']>0 for x in r['stages'])
 assert r['per_role_gateway_request_counts'] is None and r['semantic_check_execution']=='unknown'
 assert w.workflow_descriptor(w.workflow_selection())['hard_stage_caps_seconds'] is None

def test_capacity_stop_never_restarts_or_claims_second_role(tmp_path):
 wrapper=wrap(tmp_path);session=wrapper.build(actor(),lambda a:a).start_coding_task_session(start());t=Transport(cap=1)
 with pytest.raises(CodingAgentError):session.run_agent_phase(phase(),t)
 r=wrapper.metadata()['observed_receipt'];assert len(t.requests)==1 and r['completed'] is False
 assert r['stages'][0]['typed_completed'] is True and r['stages'][1]['typed_completed'] is False
 with pytest.raises(CodingAgentError):session.run_agent_phase(phase(),t)
 assert len(t.requests)==1

@pytest.mark.parametrize('damage',['zero_output','bool_usage','missing_usage','no_message','root_error','second_turn'])
def test_native_each_role_requires_its_actual_usage_and_message(damage):
 with pytest.raises(CodingAgentError):w.codex_low_review_native_observation((*low.SDK_PREFIX,'--',PUBLIC),stream('thread1',damage=damage))

def test_sdk_and_effective_native_observations_same_input_thread_usage_but_different_argv_hash():
 sdk=(*low.SDK_PREFIX,'--',PUBLIC);effective=low.expected_effective_arguments(PUBLIC);out=stream('thread1')
 assert w.codex_low_review_native_observation(sdk,out)==w.codex_low_review_effective_native_observation(effective,out)
 a=w.codex_low_review_native_argument_observation(sdk,layer='sdk');b=w.codex_low_review_native_argument_observation(effective,layer='effective')
 assert a['input_sha256']==b['input_sha256'] and a['argv_sha256']!=b['argv_sha256']
 with pytest.raises(CodingAgentError):w.codex_low_review_effective_native_observation((*effective[:-2],'--resume',*effective[-2:]),out)
 with pytest.raises(CodingAgentError):w.codex_low_review_native_observation((*sdk[:6],'resume',*sdk[6:]),out)
