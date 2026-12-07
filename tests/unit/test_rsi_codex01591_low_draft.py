"""Credential-free finite LOW diagnostic identity and profile-pair checks."""
from dataclasses import replace
from copy import deepcopy
from pathlib import PurePosixPath
import pytest
from agent_memory_lab.experiment_orchestrator import memory_probe_codex01591_low as low
from agent_memory_lab.experiment_orchestrator import memory_probe_codex01591 as old
from agent_memory_lab.experiment_orchestrator.learning_production_runtime import build_learning_gateway_phase_profiles
from agent_memory_lab.experiment_orchestrator.pandas_probe_policy import apply_pandas_process_policy,sol61_medium_profile
from agent_memory_lab.models.agent import AgentProcessRequest
from agent_memory_lab.models.learning_protocol import LearningPhaseEffort as E
from agent_memory_lab.models.learning_runtime import LearningWorkPhase as W
from tests.unit.test_rsi_memory_profiles import _base
from tools.rsi_memory_study.profiles import build_rsi_profile

def profile(tmp_path):
 return build_rsi_profile(_base(tmp_path,'codex-sol61-medium-cli01591'),low.PROFILE_ID,role='reader',inline_capture=False)

def cfg():
 return {'native_client':low.CLIENT_ID,'profile_id':low.PROFILE_ID,'native_client_solver_lock':{'path':'future/lock.json','sha256':'a'*64},
  'agent_workflow':{'workflow_id':low.WORKFLOW_ID,'sha256':'b'*64},'source_seconds':900,'reader_seconds':900,'idle_seconds':800,'evaluation_seconds':120,'source_attempts':2,
  'cells':[{'cell_id':'p1','role':'calibration','arm':'none','scenario_id':'memory-probe-synthetic-v2','task_id':'numeric-related-v1'}]}

def test_low_is_new_diagnostic_identity_not_med_or_capture(tmp_path):
 p=profile(tmp_path);wire=p.metadata();assert p.plan_diagnostic_effort=='low'
 assert wire['expected_capture_wire'] is None and wire['inline_capture_requested'] is False
 assert wire['expected_diagnostic_wire']=={'requested_model_id':'gpt-6.1-sol','resolved_model_id':'gpt-6.1-sol','parameters':low.PARAMETERS}
 assert low.low_none_profile(p.gateway_profile) and not sol61_medium_profile(p.gateway_profile)
 phases=build_learning_gateway_phase_profiles(p.gateway_profile)
 assert low.low_none_profile(phases.diagnostic) and phases.diagnostic.model_runtime.model_request_parameters==low.PARAMETER_TUPLE
 assert old.none_client_plan_matches(low.CLIENT_ID,'low') is False
 assert low.client_plan_matches(old.CLIENT_ID,'medium') is False

def test_actual_finite_gateway_model_effort_transform(tmp_path):
 p=profile(tmp_path).diagnostic_profile();text='public native input 中文'
 req=AgentProcessRequest(low.expected_gateway_arguments(text),working_directory=PurePosixPath('.'))
 out=apply_pandas_process_policy(req,p,E.LOW,W.DIAGNOSTIC)
 assert out.arguments==low.expected_effective_arguments(text) and out.arguments[-1]==text
 assert out.arguments.count('gpt-6.1-sol')==1 and 'model_reasoning_effort="low"' in out.arguments
 assert req.arguments[-1]==out.arguments[-1] and out.environment==()
 for phase,effort in ((W.CAPTURE,E.LOW),(W.DIAGNOSTIC,E.MEDIUM),(W.DIAGNOSTIC,E.HIGH)):
  with pytest.raises(ValueError):apply_pandas_process_policy(req,p,effort,phase)

@pytest.mark.parametrize('damage',['bool_budget','memory','source','wrong_client','capture','old_profile','bad_lock','bad_workflow'])
def test_finite_config_refuses_legacy_or_source_scope(damage):
 c=cfg();low.require_low_none_client_config(c)
 if damage=='bool_budget':c['reader_seconds']=True
 elif damage=='memory':c['cells'][0]['memory']=None
 elif damage=='source':c['cells'][0]['role']='source'
 elif damage=='wrong_client':c['native_client']=old.CLIENT_ID
 elif damage=='capture':c['capture_format']='transferable-lesson-v2'
 elif damage=='old_profile':c['profile_id']=old.PROFILE_ID
 elif damage=='bad_lock':c['native_client_solver_lock']['sha256']='bad'
 elif damage=='bad_workflow':c['agent_workflow']=None
 with pytest.raises(ValueError):low.require_low_none_client_config(c)

def test_new_low_cannot_be_relabelled_legacy_source_capture(tmp_path):
 with pytest.raises(ValueError):build_rsi_profile(_base(tmp_path,'codex-sol61-medium-cli01591'),low.PROFILE_ID,role='source',inline_capture=True)
 with pytest.raises(ValueError):build_rsi_profile(_base(tmp_path,'codex-sol61-medium-cli01591'),low.PROFILE_ID,role='writer',inline_capture=False)

def test_boolean_wire_parameter_cannot_be_forged_with_integer_zero(tmp_path):
 from dataclasses import fields
 from agent_memory_lab.model_gateway.profile import ProductionGatewayProfile,production_gateway_profile_content_sha256
 from agent_memory_lab.models.experiment import ModelRequestParameter
 p=profile(tmp_path).gateway_profile
 params=tuple(ModelRequestParameter(x.name,0) if x.name=='parallel_tool_calls' else x for x in p.model_runtime.model_request_parameters)
 values={f.name:getattr(p,f.name) for f in fields(p) if f.name!='profile_content_sha256'}
 values['model_runtime']=replace(p.model_runtime,model_request_parameters=params)
 values['profile_content_sha256']=production_gateway_profile_content_sha256(**values)
 bad=ProductionGatewayProfile(**values)
 with pytest.raises(ValueError):low.low_none_profile(bad)


def _pair_variant(profile, *, effort=None, marked=True, model=None):
 from dataclasses import fields
 import hashlib
 from agent_memory_lab.model_gateway.profile import ProductionGatewayProfile,production_gateway_profile_content_sha256
 from agent_memory_lab.model_gateway.runtime import GatewaySidecarProgram
 from agent_memory_lab.models.experiment import ModelRequestParameter
 values={f.name:getattr(profile,f.name) for f in fields(profile) if f.name!='profile_content_sha256'}
 if effort is not None or model is not None:
  params=tuple(ModelRequestParameter(p.name,effort) if p.name=='reasoning_effort' and effort is not None else p for p in profile.model_runtime.model_request_parameters)
  values['model_runtime']=replace(profile.model_runtime,model_request_parameters=params,
   requested_model_id=model or profile.model_runtime.requested_model_id,resolved_model_id=model or profile.model_runtime.resolved_model_id)
 if not marked:
  source=profile.sidecar_program.server_source.replace(low.BASE_MARKER,'').replace(low.CLIENT_MARKER,'')
  values['sidecar_program']=GatewaySidecarProgram(node_executable=profile.sidecar_program.node_executable,server_source=source,server_source_sha256=hashlib.sha256(source.encode()).hexdigest())
 values['profile_content_sha256']=production_gateway_profile_content_sha256(**values)
 return ProductionGatewayProfile(**values)


def test_exact_low_pair_does_not_grant_capture_execution(tmp_path):
 from agent_memory_lab.model_gateway.profile import LearningGatewayPhaseProfiles
 p=profile(tmp_path).gateway_profile;pair=LearningGatewayPhaseProfiles(diagnostic=p,capture=p)
 assert pair.for_phase(W.DIAGNOSTIC) is p
 with pytest.raises(ValueError):low.require_low_none_phase(pair.for_phase(W.CAPTURE),W.CAPTURE,E.LOW)


@pytest.mark.parametrize('damage',['unmarked_low','wrong_marked_effort','mixed_markers','capture_medium','wrong_marked_model'])
def test_low_pair_cannot_bypass_markers_model_or_effort(tmp_path,damage):
 from agent_memory_lab.model_gateway.profile import LearningGatewayPhaseProfiles
 p=profile(tmp_path).gateway_profile;d=c=p
 if damage=='unmarked_low':d=c=_pair_variant(p,marked=False)
 elif damage=='wrong_marked_effort':d=c=_pair_variant(p,effort='medium')
 elif damage=='mixed_markers':c=_pair_variant(p,marked=False)
 elif damage=='capture_medium':c=_pair_variant(p,effort='medium')
 elif damage=='wrong_marked_model':d=c=_pair_variant(p,model='gpt-5.6-sol')
 with pytest.raises(ValueError):LearningGatewayPhaseProfiles(diagnostic=d,capture=c)


def test_legacy_med_and_low_capture_pair_rules_are_unchanged(tmp_path):
 from agent_memory_lab.model_gateway.profile import LearningGatewayPhaseProfiles
 base=_base(tmp_path,'codex-sol61-medium-cli01591')
 legacy=build_rsi_profile(base,'codex-sol61-medium-cli01591',role='reader',inline_capture=False)
 pair=build_learning_gateway_phase_profiles(legacy.gateway_profile)
 assert {p.name:p.value for p in pair.diagnostic.model_runtime.model_request_parameters}['reasoning_effort']=='medium'
 assert {p.name:p.value for p in pair.capture.model_runtime.model_request_parameters}['reasoning_effort']=='low'
 with pytest.raises(ValueError):LearningGatewayPhaseProfiles(diagnostic=pair.capture,capture=pair.capture)
