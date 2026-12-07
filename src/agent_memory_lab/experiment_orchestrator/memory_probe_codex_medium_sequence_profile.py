"""Finite Codex MED4 sequence identity: diagnostic MED900 and readonly capture MED90."""
from dataclasses import fields,replace
from agent_memory_lab.experiment_orchestrator.memory_probe_medium_sequence_limits import (MAX_PROVIDER_REQUESTS,CONCURRENCY,RATE_REQUESTS,RATE_WINDOW_SECONDS)
import hashlib
from pathlib import PurePosixPath
from agent_memory_lab.authentication import AgentProvider
from agent_memory_lab.models.experiment import ModelRequestParameter
from agent_memory_lab.models.agent import AgentCapability,AgentProcessRequest
from agent_memory_lab.models.learning_runtime import LearningWorkPhase
from agent_memory_lab.models.learning_protocol import LearningPhaseEffort
from agent_memory_lab.execution.container_image_admission import TrustedContainerImageAdmission
from agent_memory_lab.implementations.agents.codex.agent import CodexCodingAgent

CLIENT_ID='codex01591-medium-sequence-v1'
PROFILE_ID='codex-sol61-medium-multirepo-sequence-v1'
WORKFLOW_ID='codex-medium-multirepo-sequence-v1'
BASE_MARKER='// rsi-explicit-codex-medium-sequence-v1\n'
CLIENT_MARKER='// aml-codex01591-medium-sequence-v1\n'
CLI_VERSION='codex-cli 0.159.1'
PARAMETERS={'parallel_tool_calls':False,'reasoning_context':'all_turns','reasoning_effort':'medium','verbosity':'low'}
PARAMETER_TUPLE=tuple(ModelRequestParameter(k,v) for k,v in PARAMETERS.items())
SDK_PREFIX=('/usr/local/bin/codex','--ask-for-approval','never','--sandbox','workspace-write','exec','--json','--ignore-user-config','--skip-git-repo-check','--model','gpt-5.6-sol')
RESUME_PREFIX=(*SDK_PREFIX[:6],'resume',*SDK_PREFIX[6:])
CONTEXT_SPEC="    {name: 'reasoning_context', path: ['reasoning', 'context'], declarable: true},\n"
EFFORT_SPEC="    {name: 'reasoning_effort', path: ['reasoning', 'effort'], declarable: true},\n"
MAX_NATIVE_INPUT_BYTES=128000

def client_plan_matches(client_id,reader_effort):
 return type(client_id) is str and type(reader_effort) is str and (client_id,reader_effort)==(CLIENT_ID,'medium')

def medium_sequence_profile(profile):
 from agent_memory_lab.model_gateway.profile import ProductionGatewayProfile
 from agent_memory_lab.experiment_orchestrator.pandas_probe_policy import PANDAS_PROFILE_ID
 if type(profile) is not ProductionGatewayProfile:return False
 source=profile.sidecar_program.server_source
 if BASE_MARKER not in source and CLIENT_MARKER not in source:return False
 if (source.count(BASE_MARKER)!=1 or source.count(CLIENT_MARKER)!=1
   or any(m in source for m in ('// aml-codex01591-none-v1','// aml-codex01591-memory-v2','// aml-codex01591-low-none-v1','// rsi-explicit-sol61-','// rsi-explicit-astra-','// rsi-explicit-terra-','// rsi-explicit-claude-','// rsi-pinned-'))
   or profile.provider is not AgentProvider.CODEX or profile.coding_agent_id!='codex' or profile.profile_contract_id!=PANDAS_PROFILE_ID
   or source.count(CONTEXT_SPEC)!=1 or source.count(EFFORT_SPEC)!=1
   or profile.model_runtime.requested_model_id!='gpt-6.1-sol' or profile.model_runtime.resolved_model_id!='gpt-6.1-sol'
   or profile.model_runtime.model_request_parameters!=PARAMETER_TUPLE
   or any(type(p.value) is not type(PARAMETERS[p.name]) for p in profile.model_runtime.model_request_parameters)
   or type(profile.attempt_gateway_policy.model.max_provider_requests_per_attempt) is not int or profile.attempt_gateway_policy.model.max_provider_requests_per_attempt!=MAX_PROVIDER_REQUESTS
   or type(profile.attempt_gateway_policy.model.max_concurrent_provider_requests) is not int or profile.attempt_gateway_policy.model.max_concurrent_provider_requests!=CONCURRENCY
   or type(profile.attempt_gateway_policy.model.rate.max_provider_requests) is not int or profile.attempt_gateway_policy.model.rate.max_provider_requests!=RATE_REQUESTS
   or type(profile.attempt_gateway_policy.model.rate.window_seconds) is not int or profile.attempt_gateway_policy.model.rate.window_seconds!=RATE_WINDOW_SECONDS):raise ValueError('finite MEDIUM sequence identity differs')
 return True

def mark_medium_sequence_profile(profile):
 from agent_memory_lab.experiment_orchestrator.pandas_probe_policy import sol61_medium_profile,SOL61_MEDIUM_MARKER
 from agent_memory_lab.model_gateway.profile import ProductionGatewayProfile,production_gateway_profile_content_sha256
 from agent_memory_lab.model_gateway.runtime import GatewaySidecarProgram
 if (not sol61_medium_profile(profile) or profile.model_runtime.model_request_parameters!=tuple(ModelRequestParameter(k,v) for k,v in {'parallel_tool_calls':False,'reasoning_effort':'medium'}.items())
   or any(type(p.value) is not type({'parallel_tool_calls':False,'reasoning_effort':'medium'}[p.name]) for p in profile.model_runtime.model_request_parameters)):raise ValueError('exact unmarked Sol61 MED constructor required')
 model=profile.attempt_gateway_policy.model
 if (type(model.max_provider_requests_per_attempt) is not int or model.max_provider_requests_per_attempt!=100 or type(model.max_concurrent_provider_requests) is not int or model.max_concurrent_provider_requests!=CONCURRENCY or type(model.rate.max_provider_requests) is not int or model.rate.max_provider_requests!=RATE_REQUESTS or type(model.rate.window_seconds) is not int or model.rate.window_seconds!=RATE_WINDOW_SECONDS):raise ValueError('exact original100/20per60/4 policy required')
 source=profile.sidecar_program.server_source
 if source.count(SOL61_MEDIUM_MARKER)!=1 or source.count(EFFORT_SPEC)!=1 or CONTEXT_SPEC in source or '// aml-codex01591-' in source or BASE_MARKER in source:raise ValueError('sequence cannot inherit another client or capture qualification')
 source=CLIENT_MARKER+source.replace(SOL61_MEDIUM_MARKER,BASE_MARKER,1).replace(EFFORT_SPEC,CONTEXT_SPEC+EFFORT_SPEC,1)
 values={f.name:getattr(profile,f.name) for f in fields(ProductionGatewayProfile) if f.name!='profile_content_sha256'}
 values['attempt_gateway_policy']=replace(profile.attempt_gateway_policy,model=replace(model,max_provider_requests_per_attempt=MAX_PROVIDER_REQUESTS))
 values['model_runtime']=replace(profile.model_runtime,model_request_parameters=PARAMETER_TUPLE)
 values['sidecar_program']=GatewaySidecarProgram(node_executable=profile.sidecar_program.node_executable,server_source=source,server_source_sha256=hashlib.sha256(source.encode()).hexdigest())
 values['profile_content_sha256']=production_gateway_profile_content_sha256(**values)
 result=ProductionGatewayProfile(**values);medium_sequence_profile(result);return result

def _input(text,thread):
 if type(text) is not str or not text or '\x00' in text or len(text.encode())>MAX_NATIVE_INPUT_BYTES:raise ValueError('bounded native input required')
 if thread is not None and (type(thread) is not str or not thread or '\x00' in thread or len(thread.encode())>256 or len(text.encode())>16000):raise ValueError('bounded existing capture thread/input required')

def expected_gateway_arguments(input_text,*,capture_thread_id=None):
 from agent_memory_lab.implementations.agents.codex.learning_declared_gateway import build_codex_probe_gateway_global_arguments
 _input(input_text,capture_thread_id)
 tail=(*SDK_PREFIX[1:],'--',input_text) if capture_thread_id is None else (*RESUME_PREFIX[1:],capture_thread_id,'--',input_text)
 return (SDK_PREFIX[0],*build_codex_probe_gateway_global_arguments('model',LearningPhaseEffort.MEDIUM),*tail)

def expected_effective_arguments(input_text,*,capture_thread_id=None):
 args=list(expected_gateway_arguments(input_text,capture_thread_id=capture_thread_id));slot=args.index('--model');args[slot+1]='gpt-6.1-sol'
 return (args[0],'--config','web_search="disabled"','--config','model_supports_reasoning_summaries=true','--config','model_reasoning_summary="none"',*args[1:])

def require_medium_sequence_phase(profile,learning_phase,probe_effort):
 if not medium_sequence_profile(profile):return False
 if (learning_phase,probe_effort) not in ((LearningWorkPhase.DIAGNOSTIC,LearningPhaseEffort.MEDIUM),(LearningWorkPhase.CAPTURE,LearningPhaseEffort.MEDIUM)):raise ValueError('sequence permits only actual MEDIUM diagnostic or readonly capture')
 return True

def apply_medium_sequence_process_policy(request,profile,probe_effort,learning_phase):
 if not require_medium_sequence_phase(profile,learning_phase,probe_effort):return None
 if type(request) is not AgentProcessRequest or request.working_directory!=PurePosixPath('.') or request.environment!=() or len(request.arguments)<2 or request.arguments[-2]!='--':raise ValueError('exact native process required')
 text=request.arguments[-1];thread=request.arguments[-3] if learning_phase is LearningWorkPhase.CAPTURE else None
 if request.arguments!=expected_gateway_arguments(text,capture_thread_id=thread):raise ValueError('exact firstexec or successcapture resume prefix required')
 return replace(request,arguments=expected_effective_arguments(text,capture_thread_id=thread))

def bind_medium_sequence_agent(agent_runtime,profile,*,client_id,success_capture,reader_effort,capture_format='transferable-lesson-v2'):
 image=agent_runtime.image
 if (not client_plan_matches(client_id,reader_effort) or type(success_capture) is not bool or capture_format!='transferable-lesson-v2' or not medium_sequence_profile(profile)
   or agent_runtime.coding_agent_id!='codex' or agent_runtime.provider_id!='codex' or agent_runtime.model_id!='gpt-5.6-sol'
   or type(image) is not TrustedContainerImageAdmission or image.platform!='linux/arm64'
   or image.image_reference!='agent-memory-lab-codex01591-probe-solver@'+image.image_content_id
   or tuple((x.cli_id,str(x.executable_path),x.version) for x in image.cli_versions)!=(('claude','/usr/local/bin/claude','2.1.185 (Claude Code)'),('codex','/usr/local/bin/codex',CLI_VERSION))):raise ValueError('new MED sequence client/profile/image differs')
 agent=CodexCodingAgent(executable=SDK_PREFIX[0],model='gpt-5.6-sol',externally_sandboxed=True,hook_cadence_effect_evidence=None)
 if AgentCapability.HOOKS in agent.capabilities:raise ValueError('sequence inherits no hook qualification')
 return replace(agent_runtime,agent=agent),{'client_id':CLIENT_ID,'profile_id':PROFILE_ID,'cli_version':CLI_VERSION,'image_content_id':image.image_content_id,'platform':'linux/arm64','hook_support':'unsupported_unqualified','expected_diagnostic_parameters':dict(PARAMETERS),'expected_capture_parameters':dict(PARAMETERS),'capture_seconds':90,'image_binding_scope':'freshStudyadmission_and_exactwrapper_repo_binding_required'}
