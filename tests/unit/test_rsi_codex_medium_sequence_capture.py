"""Synthetic capture diagnostics and strict bounded parsing, no actualnative or network."""
from pathlib import Path,PurePosixPath
import json,pytest
from agent_memory_lab.experiment_orchestrator import memory_probe_codex_medium_sequence_workflow as w
from agent_memory_lab.experiment_orchestrator import memory_probe_codex_medium_sequence_profile as p
from agent_memory_lab.interfaces.transport import AgentProcessTransport
from agent_memory_lab.models.agent import AgentProcessRequest,AgentProcessResult
from tests.unit.test_rsi_codex_low_review_workflow_draft import stream
from tools.rsi_memory_study.diagnostics import DiagnosticTransport
class T(AgentProcessTransport):
 @property
 def model_request_limit_exhausted(self):return False
 def execute_agent_process(self,r):return AgentProcessResult(0,stream(r.arguments[-3] if r.arguments[5:7]==('exec','resume') else 'freshthread'),'')
def test_optin_observes_distinct_capture_and_sdk_argument_layer(tmp_path):
 out=tmp_path/'diag.json';d=DiagnosticTransport(T(),out,[],observe_codex_items=True,observe_codex_medium_sequence_workflow=True)
 d.execute_agent_process(AgentProcessRequest((*p.SDK_PREFIX,'--','public')))
 d.execute_agent_process(AgentProcessRequest((*p.RESUME_PREFIX,'reviewthread','--',w._capture_prompt())))
 rows=json.loads(out.read_text())['processes'];assert rows[0]['codex_medium_sequence_native']['first_exec']
 assert rows[1]['codex_medium_sequence_capture_native']['resume'] and rows[1]['codex_medium_sequence_capture_native_argument']['layer']=='sdk'
 assert 'codex_low_review_native' not in rows[0]
 legacy=tmp_path/'legacy.json';DiagnosticTransport(T(),legacy,[]).execute_agent_process(AgentProcessRequest((*p.SDK_PREFIX,'--','public')))
 assert 'codex_medium_sequence_native' not in json.loads(legacy.read_text())['processes'][0]
@pytest.mark.parametrize('damage',['fresh','changedprompt','wrongthread','zero_output','extra_arg'])
def test_capture_rejects_unbound_continuation_or_missing_usage(damage):
 a=(*p.RESUME_PREFIX,'reviewthread','--',w._capture_prompt());s=stream('reviewthread')
 if damage=='fresh':a=(*p.SDK_PREFIX,'--',w._capture_prompt())
 elif damage=='changedprompt':a=(*a[:-1],a[-1]+' extra')
 elif damage=='wrongthread':s=stream('different')
 elif damage=='zero_output':s=stream('reviewthread',damage='zero_output')
 else:a=(*a[:-2],'--resume',*a[-2:])
 with pytest.raises(Exception):w.codex_medium_sequence_capture_native_observation(a,s)
def test_utf8_exact_input_cap_and_overflow():
 text='é'*64000;assert len(text.encode())==128000
 assert w.codex_medium_sequence_native_observation((*p.SDK_PREFIX,'--',text),stream('thread'))['input_bytes']==128000
 with pytest.raises(Exception):w.codex_medium_sequence_native_observation((*p.SDK_PREFIX,'--',text+'x'),stream('thread'))
 with pytest.raises(ValueError):p.expected_effective_arguments(text+'x')
