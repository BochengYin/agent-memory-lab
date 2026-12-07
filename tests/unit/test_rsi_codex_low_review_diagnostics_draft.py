"""PRIVATE future finite opt-in; compile only, no actors."""
from pathlib import PurePosixPath
import json
import pytest
from agent_memory_lab.interfaces.coding_agent import CodingAgentError
from agent_memory_lab.interfaces.transport import AgentProcessTransport
from agent_memory_lab.models.agent import AgentProcessRequest,AgentProcessResult
from agent_memory_lab.experiment_orchestrator import memory_probe_codex01591_low as low
from agent_memory_lab.experiment_orchestrator import memory_probe_codex_low_review_workflow as flow
from tools.rsi_memory_study import diagnostics as d
from tests.unit.test_rsi_codex_low_review_workflow_draft import stream

class Transport(AgentProcessTransport):
 def __init__(self):self.result=AgentProcessResult(0,stream('actual-thread'),'')
 @property
 def model_request_limit_exhausted(self):return False
 def execute_agent_process(self,r):return self.result

def request():return AgentProcessRequest((*low.SDK_PREFIX,'--','PUBLIC ONLY'),working_directory=PurePosixPath('.'))

def test_default_retains_old_shape_and_never_claims_new_native_fact(tmp_path):
 transport=Transport();rows=[];out=d.DiagnosticTransport(transport,tmp_path/'d.json',rows).execute_agent_process(request())
 assert out is transport.result and 'codex_low_review_native' not in rows[0] and 'codex_low_review_native_argument' not in rows[0]

def test_explicit_new_flag_observes_own_sdk_input_without_legacy_med_public_flag(tmp_path):
 transport=Transport();rows=[];d.DiagnosticTransport(transport,tmp_path/'d.json',rows,observe_codex_low_review_workflow=True).execute_agent_process(request())
 row=rows[0];assert 'codex_public_native_argument' not in row
 assert row['codex_low_review_native']['result_output_tokens']==2
 arg=row['codex_low_review_native_argument'];assert arg['layer']=='sdk' and arg['first_exec'] is True and arg['resume'] is False
 assert arg['input_sha256']==row['codex_low_review_native']['input_sha256']
 assert 'PUBLIC ONLY' not in (tmp_path/'d.json').read_text()

def test_observation_error_does_not_change_transport_or_echo_payload(monkeypatch,tmp_path):
 def bad(*_):raise CodingAgentError('MUST_NOT_ECHO')
 monkeypatch.setattr(flow,'codex_low_review_native_observation',bad);transport=Transport();rows=[]
 out=d.DiagnosticTransport(transport,tmp_path/'d.json',rows,observe_codex_low_review_workflow=True).execute_agent_process(request())
 assert out is transport.result and rows[0]['codex_low_review_native']['status']=='unproven'
 assert 'MUST_NOT_ECHO' not in json.dumps(rows)

@pytest.mark.parametrize('value',[None,1,'true'])
def test_new_optin_strict_bool(tmp_path,value):
 with pytest.raises(TypeError):d.DiagnosticTransport(Transport(),tmp_path/'d.json',[],observe_codex_low_review_workflow=value)
