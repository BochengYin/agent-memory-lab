"""Staged synthetic MED pair/process checks; no native, Docker, auth or provider."""
from dataclasses import replace,fields
import hashlib,sys
from pathlib import Path,PurePosixPath
import pytest
from agent_memory_lab.experiment_orchestrator import memory_probe_codex_medium_sequence_profile as p
from agent_memory_lab.experiment_orchestrator.learning_production_runtime import build_learning_gateway_phase_profiles
from agent_memory_lab.experiment_orchestrator.pandas_probe_policy import apply_pandas_process_policy,sol61_medium_profile
from agent_memory_lab.model_gateway.profile import ProductionGatewayProfile,LearningGatewayPhaseProfiles,production_gateway_profile_content_sha256
from agent_memory_lab.model_gateway.runtime import GatewaySidecarProgram
from agent_memory_lab.models.experiment import ModelRequestParameter
from agent_memory_lab.models.agent import AgentProcessRequest
from agent_memory_lab.models.learning_runtime import LearningWorkPhase as W
from agent_memory_lab.models.learning_protocol import LearningPhaseEffort as E
from tools.rsi_memory_study.profiles import build_rsi_profile
from tests.unit.test_rsi_memory_profiles import _base
STAGE=Path(__file__).resolve().parents[2]
def profile(tmp_path):return build_rsi_profile(_base(tmp_path,'codex-sol61-medium-cli01591'),p.PROFILE_ID,role='source',inline_capture=True)
def mutate(value,effort=None,boolzero=False,unmark=False):
 v={f.name:getattr(value,f.name) for f in fields(value) if f.name!='profile_content_sha256'}
 params=tuple(ModelRequestParameter(x.name,0 if boolzero and x.name=='parallel_tool_calls' else effort if effort is not None and x.name=='reasoning_effort' else x.value) for x in value.model_runtime.model_request_parameters)
 v['model_runtime']=replace(value.model_runtime,model_request_parameters=params)
 if unmark:
  source=value.sidecar_program.server_source.replace(p.BASE_MARKER,'').replace(p.CLIENT_MARKER,'');v['sidecar_program']=GatewaySidecarProgram(node_executable=value.sidecar_program.node_executable,server_source=source,server_source_sha256=hashlib.sha256(source.encode()).hexdigest())
 v['profile_content_sha256']=production_gateway_profile_content_sha256(**v);return ProductionGatewayProfile(**v)
def test_new_profile_both_phases_actual_medium_and_old_medium_stays_low_capture(tmp_path):
 r=profile(tmp_path);pair=build_learning_gateway_phase_profiles(r.gateway_profile)
 assert p.medium_sequence_profile(pair.diagnostic) and p.medium_sequence_profile(pair.capture)
 assert pair.diagnostic.model_runtime.model_request_parameters==pair.capture.model_runtime.model_request_parameters==p.PARAMETER_TUPLE
 assert r.metadata()['native_client_requirement']=='codex-cli 0.159.1'
 assert r.metadata()['capture_plan_effort']=='medium' and r.metadata()['expected_capture_wire']['parameters']==p.PARAMETERS
 old=build_rsi_profile(_base(tmp_path,'codex-sol61-medium'),'codex-sol61-medium',role='source',inline_capture=True)
 assert old.metadata()['expected_capture_wire']['parameters']['reasoning_effort']=='low'
 assert not sol61_medium_profile(r.gateway_profile)
 assert r.gateway_profile.attempt_gateway_policy.model.max_provider_requests_per_attempt==300
 assert old.gateway_profile.attempt_gateway_policy.model.max_provider_requests_per_attempt==100
 assert r.gateway_profile.attempt_gateway_policy.model.rate.max_provider_requests==20
 assert r.gateway_profile.attempt_gateway_policy.model.rate.window_seconds==60
 for name,module in list(sys.modules.items()):
  if name.startswith(('agent_memory_lab','tools.rsi_memory_study','tools.production_runtime_image','tests.unit')) and getattr(module,'__file__',None):assert Path(module.__file__).resolve().is_relative_to(STAGE)
@pytest.mark.parametrize('damage',['boolzero','low','high','unmarked','mixed'])
def test_pair_refuses_parameter_or_marker_forgery(tmp_path,damage):
 a=profile(tmp_path).gateway_profile;b=a
 if damage=='boolzero':a=b=mutate(a,boolzero=True)
 elif damage in ('low','high'):a=b=mutate(a,effort=damage)
 elif damage=='unmarked':a=b=mutate(a,unmark=True)
 else:b=mutate(a,unmark=True)
 with pytest.raises(ValueError):LearningGatewayPhaseProfiles(diagnostic=a,capture=b)
def test_actual_gateway_and_effective_prefix_are_separate_exact_layers(tmp_path):
 profile_value=profile(tmp_path).gateway_profile
 for phase,thread in ((W.DIAGNOSTIC,None),(W.CAPTURE,'review-thread')):
  args=p.expected_gateway_arguments('public input',capture_thread_id=thread)
  out=apply_pandas_process_policy(AgentProcessRequest(args,working_directory=PurePosixPath('.')),profile_value,E.MEDIUM,phase)
  assert out.arguments==p.expected_effective_arguments('public input',capture_thread_id=thread)
  assert 'model_reasoning_effort="medium"' in out.arguments and out.arguments.count('gpt-6.1-sol')==1
  assert ('resume' in out.arguments) is (thread is not None)
 for phase,effort in ((W.DIAGNOSTIC,E.LOW),(W.CAPTURE,E.LOW),(W.CAPTURE,E.HIGH)):
  with pytest.raises(ValueError):p.require_medium_sequence_phase(profile_value,phase,effort)
 with pytest.raises(ValueError):apply_pandas_process_policy(AgentProcessRequest(p.expected_gateway_arguments('public input')),profile_value,E.MEDIUM,W.CAPTURE)

@pytest.mark.parametrize('cap,rate,window',[(100,20,60),(300,21,60),(300,20,61)])
def test_marked_profile_rejects_legacy_cap_and_rate_drift(tmp_path,cap,rate,window):
 value=profile(tmp_path).gateway_profile
 policy=replace(value.attempt_gateway_policy,model=replace(value.attempt_gateway_policy.model,
  max_provider_requests_per_attempt=cap,rate=replace(value.attempt_gateway_policy.model.rate,
   max_provider_requests=rate,window_seconds=window)))
 values={f.name:getattr(value,f.name) for f in fields(value) if f.name!='profile_content_sha256'}
 values['attempt_gateway_policy']=policy;values['profile_content_sha256']=production_gateway_profile_content_sha256(**values)
 with pytest.raises(ValueError):p.medium_sequence_profile(ProductionGatewayProfile(**values))
