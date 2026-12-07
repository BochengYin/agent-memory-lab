"""Finite diagnostic LOW4, never capture authority."""
from dataclasses import fields, replace
import hashlib
import re
from pathlib import PurePosixPath

from agent_memory_lab.authentication import AgentProvider
from agent_memory_lab.execution.container_image_admission import TrustedContainerImageAdmission
from agent_memory_lab.implementations.agents.codex.agent import CodexCodingAgent
from agent_memory_lab.models.agent import AgentCapability, AgentProcessRequest
from agent_memory_lab.models.experiment import ModelRequestParameter
from agent_memory_lab.models.learning_runtime import LearningWorkPhase
from agent_memory_lab.models.learning_protocol import LearningPhaseEffort

CLIENT_ID='codex01591-low-none-v1'
PROFILE_ID='codex-sol61-low-cli01591'
WORKFLOW_ID='codex-low-implement-review-v1'
CLI_VERSION='codex-cli 0.159.1'
IMAGE_ID='sha256:77a8902d8bcb2264a9b02a4b408eabc3bc9d02b53bf3eb65f5eb93fa29537858'
BASE_MARKER='// rsi-explicit-sol61-low-cli01591-v1\n'
CLIENT_MARKER='// aml-codex01591-low-none-v1\n'
PARAMETERS={'parallel_tool_calls':False,'reasoning_context':'all_turns','reasoning_effort':'low','verbosity':'low'}
PARAMETER_TUPLE=tuple(ModelRequestParameter(k,v) for k,v in PARAMETERS.items())
SDK_PREFIX=('/usr/local/bin/codex','--ask-for-approval','never','--sandbox','workspace-write','exec','--json','--ignore-user-config','--skip-git-repo-check','--model','gpt-5.6-sol')
CONTEXT_SPEC="    {name: 'reasoning_context', path: ['reasoning', 'context'], declarable: true},\n"
EFFORT_SPEC="    {name: 'reasoning_effort', path: ['reasoning', 'effort'], declarable: true},\n"
FORBIDDEN_MARKERS=('// rsi-explicit-sol61-medium-v1\n','// rsi-explicit-sol61-high-v1\n','// rsi-explicit-sol61-xhigh-v1\n','// rsi-explicit-sol61-max-v1\n','// aml-codex01591-none-v1\n','// aml-codex01591-memory-v2\n','// rsi-explicit-astra-','// rsi-explicit-terra-','// rsi-pinned-medium-','// rsi-explicit-claude-')

def client_plan_matches(client_id,reader_effort):return (client_id,reader_effort)==(CLIENT_ID,'low')

def low_none_profile(profile):
 from agent_memory_lab.model_gateway.profile import ProductionGatewayProfile
 from agent_memory_lab.experiment_orchestrator.pandas_probe_policy import PANDAS_PROFILE_ID
 if type(profile) is not ProductionGatewayProfile:return False
 source=profile.sidecar_program.server_source
 if BASE_MARKER not in source and CLIENT_MARKER not in source:return False
 if (profile.provider is not AgentProvider.CODEX or profile.coding_agent_id!='codex' or profile.profile_contract_id!=PANDAS_PROFILE_ID
   or source.count(BASE_MARKER)!=1 or source.count(CLIENT_MARKER)!=1 or any(m in source for m in FORBIDDEN_MARKERS)
   or source.count(CONTEXT_SPEC)!=1 or source.count(EFFORT_SPEC)!=1
   or profile.model_runtime.requested_model_id!=profile.model_runtime.resolved_model_id or profile.model_runtime.requested_model_id!='gpt-6.1-sol'
   or profile.model_runtime.model_request_parameters!=PARAMETER_TUPLE
   or any(type(p.value) is not type(PARAMETERS[p.name]) for p in profile.model_runtime.model_request_parameters)
   or type(profile.attempt_gateway_policy.model.max_provider_requests_per_attempt) is not int or profile.attempt_gateway_policy.model.max_provider_requests_per_attempt!=100
   or type(profile.attempt_gateway_policy.model.max_concurrent_provider_requests) is not int or profile.attempt_gateway_policy.model.max_concurrent_provider_requests!=4):raise ValueError('finite LOW diagnostic identity differs')
 return True

def mark_low_none_profile(profile):
 """Take the exact unmarked Sol61 MED base, not a captured source receipt."""
 from agent_memory_lab.experiment_orchestrator.pandas_probe_policy import sol61_medium_profile,SOL61_MEDIUM_MARKER
 from agent_memory_lab.model_gateway.profile import ProductionGatewayProfile,production_gateway_profile_content_sha256
 from agent_memory_lab.model_gateway.runtime import GatewaySidecarProgram
 if not sol61_medium_profile(profile) or len(profile.model_runtime.model_request_parameters)!=2 or {p.name:p.value for p in profile.model_runtime.model_request_parameters}!={'parallel_tool_calls':False,'reasoning_effort':'medium'}:raise ValueError('LOW builder requires exact unmarked MED constructor input')
 source=profile.sidecar_program.server_source
 if source.count(SOL61_MEDIUM_MARKER)!=1 or source.count(EFFORT_SPEC)!=1 or CONTEXT_SPEC in source or '// aml-codex01591-' in source or BASE_MARKER in source:raise ValueError('LOW profile cannot inherit another client/capture opt-in')
 source=CLIENT_MARKER+source.replace(SOL61_MEDIUM_MARKER,BASE_MARKER,1).replace(EFFORT_SPEC,CONTEXT_SPEC+EFFORT_SPEC,1)
 values={f.name:getattr(profile,f.name) for f in fields(ProductionGatewayProfile) if f.name!='profile_content_sha256'}
 values['model_runtime']=replace(profile.model_runtime,model_request_parameters=PARAMETER_TUPLE)
 values['sidecar_program']=GatewaySidecarProgram(node_executable=profile.sidecar_program.node_executable,server_source=source,server_source_sha256=hashlib.sha256(source.encode()).hexdigest())
 values['profile_content_sha256']=production_gateway_profile_content_sha256(**values)
 result=ProductionGatewayProfile(**values);low_none_profile(result);return result

def expected_gateway_arguments(input_text):
 from agent_memory_lab.implementations.agents.codex.learning_declared_gateway import build_codex_probe_gateway_global_arguments
 if type(input_text) is not str or not input_text or '\x00' in input_text or len(input_text.encode())>120000:raise ValueError('bounded original input required')
 return (SDK_PREFIX[0],*build_codex_probe_gateway_global_arguments('model',LearningPhaseEffort.LOW),*SDK_PREFIX[1:],'--',input_text)

def expected_effective_arguments(input_text):
 # Exactly the currently trusted model-slot/summary/offline transform, versioned.
 args=list(expected_gateway_arguments(input_text));slot=args.index('--model');args[slot+1]='gpt-6.1-sol'
 return (args[0],'--config','web_search="disabled"','--config','model_supports_reasoning_summaries=true','--config','model_reasoning_summary="none"',*args[1:])

def require_low_none_phase(profile,learning_phase,probe_effort):
 if not low_none_profile(profile):return False
 if (learning_phase,probe_effort)!=(LearningWorkPhase.DIAGNOSTIC,LearningPhaseEffort.LOW):raise ValueError('new LOW marker admits only real diagnostic LOW; capture is unsupported')
 return True

def apply_low_none_process_policy(request,profile,probe_effort,learning_phase):
 """New marker only; return None for every old identity before its old gate."""
 if not require_low_none_phase(profile,learning_phase,probe_effort):return None
 if (learning_phase is not LearningWorkPhase.DIAGNOSTIC or probe_effort is not LearningPhaseEffort.LOW
   or type(request) is not AgentProcessRequest or request.working_directory!=PurePosixPath('.') or request.environment!=()
   or len(request.arguments)<2 or request.arguments[-2]!='--'
   or request.arguments!=expected_gateway_arguments(request.arguments[-1])):raise ValueError('LOW client only admits its exact original diagnostic process')
 return replace(request,arguments=expected_effective_arguments(request.arguments[-1]))

def bind_low_none_client_agent(agent_runtime,profile,*,client_id,success_capture,reader_effort):
 image=agent_runtime.image
 if (not client_plan_matches(client_id,reader_effort) or success_capture is not False or not low_none_profile(profile)
   or agent_runtime.coding_agent_id!='codex' or agent_runtime.provider_id!='codex' or agent_runtime.model_id!='gpt-5.6-sol'
   or type(image) is not TrustedContainerImageAdmission or image.image_content_id!=IMAGE_ID or image.platform!='linux/arm64'
   or image.image_reference!='agent-memory-lab-codex01591-probe-solver@'+IMAGE_ID
   or tuple((x.cli_id,str(x.executable_path),x.version) for x in image.cli_versions)!=(('claude','/usr/local/bin/claude','2.1.185 (Claude Code)'),('codex','/usr/local/bin/codex',CLI_VERSION))):raise ValueError('LOW diagnostic image/client/runtime differs')
 agent=CodexCodingAgent(executable='/usr/local/bin/codex',model='gpt-5.6-sol',externally_sandboxed=True,hook_cadence_effect_evidence=None)
 if AgentCapability.HOOKS in agent.capabilities:raise ValueError('new diagnostic client inherits no hook qualification')
 return replace(agent_runtime,agent=agent),{'client_id':CLIENT_ID,'profile_id':PROFILE_ID,'cli_version':CLI_VERSION,'image_content_id':IMAGE_ID,'platform':'linux/arm64','hook_support':'unsupported_unqualified','capture_support':'unsupported_unqualified','memory_support':'unsupported_unqualified','native_model_slot':'existing_validated_gpt5.6_to_exact_sol61_low_before_spawn'}

def require_low_none_client_config(config):
 if type(config) is not dict:raise ValueError('configuration must be an object')
 if config.get('native_client')!=CLIENT_ID and config.get('profile_id')!=PROFILE_ID:return
 limits=(('source_seconds',900),('reader_seconds',900),('idle_seconds',800),('evaluation_seconds',120),('source_attempts',2))
 if (config.get('native_client')!=CLIENT_ID or config.get('profile_id')!=PROFILE_ID or type(config.get('native_client_solver_lock')) is not dict
   or set(config['native_client_solver_lock'])!={'path','sha256'}
   or type(config['native_client_solver_lock'].get('path')) is not str or not config['native_client_solver_lock']['path'] or '..' in config['native_client_solver_lock']['path'].split('/')
   or type(config['native_client_solver_lock'].get('sha256')) is not str or re.fullmatch('[0-9a-f]{64}',config['native_client_solver_lock']['sha256']) is None
   or type(config.get('agent_workflow')) is not dict or config['agent_workflow'].get('workflow_id')!=WORKFLOW_ID
   or any(k in config for k in ('agent_policy','none_prompt_rendering','source_package','task_environment','capture_format','capture_strategy','source_trace','workflow_context'))
   or any(type(config.get(k)) is not int or config[k]!=v for k,v in limits)
   or type(config.get('cells')) is not list or not 1<=len(config['cells'])<=12):raise ValueError('finite LOW workflow-only NONE configuration required')
 for row in config['cells']:
  if (type(row) is not dict or row.get('arm')!='none' or row.get('role') not in ('calibration','target')
    or (row.get('scenario_id'),row.get('task_id')) not in (('memory-probe-synthetic-v2','numeric-related-v1'),('swe-context-sympy-10','rel-19484'))
    or any(k in row for k in ('memory','memory_control','workflow_context'))):raise ValueError('LOW reader task is outside finite public/original NONE scope')

def require_low_none_execution(task,*,source,memory,memory_text,success_capture,allow_source_memory,delivery):
 from agent_memory_lab.experiment_orchestrator.memory_probe_protocol import ProbeTask
 from agent_memory_lab.experiment_orchestrator.memory_probe_timing import ProbeTimingDelivery,ProbeReadTiming
 if (type(task) is not ProbeTask or (task.scenario_id,task.coding_task_id) not in (('memory-probe-synthetic-v2','numeric-related-v1'),('swe-context-sympy-10','rel-19484'))
   or source is not False or memory is not None or memory_text is not None or success_capture is not False or allow_source_memory is not False
   or type(delivery) is not ProbeTimingDelivery or delivery.spec.timing is not ProbeReadTiming.TASK_START or delivery.spec.memory_text is not None or delivery.prompt_suffix!=''):raise ValueError('LOW client cannot open capture, memory or extra delivery')
