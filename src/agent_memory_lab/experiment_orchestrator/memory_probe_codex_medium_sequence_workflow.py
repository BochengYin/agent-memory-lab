"""Two fresh Codex MEDIUM sequence roles under one existing, authoritative phase lease.

This controller never opens a lease, resets a grant, evaluates a candidate, or
passes an implementation transcript to the reviewer. Native usage observations
prove CLI interactions, not the semantic quality or execution of public checks.
"""
from dataclasses import replace
from agent_memory_lab.experiment_orchestrator.memory_probe_medium_sequence_limits import (MAX_PROVIDER_REQUESTS, CONCURRENCY, RATE_REQUESTS, RATE_WINDOW_SECONDS)
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import tempfile
import threading
import re
import uuid

from agent_memory_lab.experiment_orchestrator.memory_probe_agent_policy import (
    CONTRACT_CONTRASTS_POLICY_SUFFIX, _CLAUDE_LOW_PY39_GUIDANCE,
)
from agent_memory_lab.implementations.agents.codex.agent import CodexCodingAgent
from agent_memory_lab.experiment_orchestrator.memory_probe_codex_medium_sequence_profile import (CLIENT_ID,PROFILE_ID,SDK_PREFIX,RESUME_PREFIX,PARAMETERS,medium_sequence_profile,expected_effective_arguments)
from agent_memory_lab.interfaces.coding_agent import CodingAgent, CodingTaskSession, CodingAgentError
from agent_memory_lab.interfaces.transport import AgentProcessTransport
from agent_memory_lab.models.agent import (
    AgentPhaseRequest, AgentPhaseResult, AgentPhaseTerminationReason, AgentProcessRequest,
    AgentProcessResult, CodingTaskSessionSummary, FinalizeCodingTaskSessionRequest,
    StartCodingTaskSessionRequest,
)


WORKFLOW_ID = 'codex-medium-multirepo-sequence-v1'
RECEIPT_SCHEMA = 'rsi-memory-v1.codex-medium-multirepo-sequence-receipt/v1'
NATIVE_OBSERVATION_SCHEMA = 'rsi-memory-v1.codex-medium-sequence-native/v1'
CAPTURE_OBSERVATION_SCHEMA='rsi-memory-v1.codex-medium-sequence-capture-native/v1'
GUIDANCE = _CLAUDE_LOW_PY39_GUIDANCE
CONTRACT_SUFFIX = CONTRACT_CONTRASTS_POLICY_SUFFIX
BASE_SUFFIX = "\n\n" + GUIDANCE + CONTRACT_SUFFIX
IMPLEMENTATION_TEXT = (
    "Implement the original public request in the current repository. Use the public contract and existing code to "
    "derive expected behavior, run relevant local checks, and preserve existing behavior. An independent fresh "
    "reviewer will inspect and may correct the same workspace after you finish. Where practical, aim to finish "
    "implementation within roughly 600 seconds to leave review time. This is a planning suggestion: both roles "
    "share one authoritative 900-second deadline and the same total request limit. Do not wait for the suggestion "
    "to expire, claim checks you did not run, or use formal evaluation feedback."
)
REVIEW_TEXT = (
    "Independently review the current repository changes against the original public request and public repository "
    "guidance. Inspect the actual diff and relevant unchanged code. Derive expected behavior from the public "
    "contract or an independent small calculation before checking it. Check the requested behavior, a contrasting "
    "or boundary case, and behavior that must remain intact, including relevant composed calls and default types "
    "or assumptions. Run a compact set of relevant local checks using the documented environment. Correct only "
    "publicly supported defects you can demonstrate, preserve existing checks, and inspect the final diff. Do not "
    "rely on another agent's conclusions or claim checks you did not run. Use only the actual time and request "
    "capacity remaining in the original shared budget, and report unresolved uncertainty accurately."
)
IMPLEMENTATION_SUFFIX = "\n\n[Implementation role: " + WORKFLOW_ID + "]\n" + IMPLEMENTATION_TEXT + "\n[/Implementation role]"
REVIEW_SUFFIX = "\n\n[Review role: " + WORKFLOW_ID + "]\n" + REVIEW_TEXT + "\n[/Review role]"
MAX_WORKFLOW_RECEIPT_BYTES = 65536
MAX_NATIVE_INPUT_BYTES = 128000
MAX_MEMORY_BODY_BYTES=6000
MEMORY_PREFIX="\n\nPrior source experience follows. Verify its scope against this task before using it; preserve existing behavior.\n"
MAX_NATIVE_OUTPUT_BYTES = 16 * 1024 * 1024
_NATIVE_PREFIX = SDK_PREFIX
_NATIVE_ENVIRONMENT = ()
# Exact production lease + offline transformations. SDK and executed argv are
# separate observations with the same public input and returned stream. Logical
# child session UUIDs and native thread hashes remain distinct observations.
# Effective full argv is reconstructed per input by expected_effective_arguments, not loosely stripped.


def _sha(value):
    return hashlib.sha256(value.encode()).hexdigest()


def _canonical(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()


_DEFINITION = {'schema':'rsi-memory-v1.codex-medium-multirepo-sequence-workflow/v1','workflow_id':WORKFLOW_ID,
 'formal_repo_ids':['sympy','sphinx','pandas','xarray'],
 'formal_repo_scope_extension':{'schema':'rsi-memory-v1.five-repo-scope-extension/v1',
  'repo_ids':['pytest','pylint','scikit-learn','matplotlib','astropy'],
  'activation':'explicit raw manifest path and SHA256; exact public task/image pins; no default registration',
  'native_qualification_inherited':False,
  'environment_baseline_regression':'new-five baselineT assertionFAIL and goldT PASS; baseline/goldR independent pass-or-assertionFAIL with all cases executed, zero errors/skips; naturalT PASS and sameR as gold; dualPASS card/native-q gates unchanged',
  'pytest_cache_execution':'explicit pinned new-Pytest-only outer cache and header compatibility; child pytest configuration unchanged'},
 'native_processes':2,'fresh_child_sessions':2,'formal_attempts':1,'formal_evaluations_max':1,'client_id':CLIENT_ID,
 'profile_id':PROFILE_ID,'image_binding':'qualifiedCodexImageBinding_for_canonicalRepoSpec','provider_model_from_actual_wire':'gpt-6.1-sol',
 'provider_parameters_from_actual_wire':PARAMETERS,'plan_effort':'medium',
 'baseline_composition':'incomingP(+priorM)+2LF+RepoSpec.guidance+unchanged_CONTRACT_both_roles',
 'contract_suffix_sha256':_sha(CONTRACT_SUFFIX),'contract_suffix_bytes':len(CONTRACT_SUFFIX.encode()),
 'implementation_suffix_sha256':_sha(IMPLEMENTATION_SUFFIX),'implementation_suffix_bytes':len(IMPLEMENTATION_SUFFIX.encode()),
 'review_suffix_sha256':_sha(REVIEW_SUFFIX),'review_suffix_bytes':len(REVIEW_SUFFIX.encode()),
 'implementation_planning_suggestion_seconds':600,'hard_stage_caps_seconds':None,
 'diagnostic_seconds':900,'idle_seconds':800,'evaluation_seconds':180,'max_requests':MAX_PROVIDER_REQUESTS,'max_concurrency':CONCURRENCY,
 'rate_requests':RATE_REQUESTS,'rate_window_seconds':RATE_WINDOW_SECONDS,
 'source_memory':'optional_prior_success_v2','capture_allowed':True,'capture_seconds':90,'capture_plan_effort':'medium','capture_actual_provider_effort':'medium','capture_timing_contract':'original_transport900_ceiling; typed_outer_supervisor90_required','capture_format':'transferable-lesson-v2','memory_max_cards':2,'memory_max_body_bytes':6000,'memory_prefix_sha256':_sha(MEMORY_PREFIX),'memory_prefix_bytes':len(MEMORY_PREFIX.encode()),'host_processes':0,'max_native_input_bytes':MAX_NATIVE_INPUT_BYTES,'max_receipt_bytes':MAX_WORKFLOW_RECEIPT_BYTES,
 'review_context':'fresh_first_exec_no_resume; original_public_input_and_shared_workspace; no_implementation_transcript_or_formal_feedback',
 'per_role_interaction_evidence':'CLI root turn.completed actual positive output usage and completed agent_message; not per-role gateway request counts',
 'per_role_gateway_request_counts':'unknown','provider_user_message_observation':'not_observed','semantic_check_execution':'unknown','review_correctness':'unknown',
 'process_output_limit_scope':'existing limit separately applies to each native process; no aggregate IO-budget claim'}
WORKFLOW_SELECTION = {"workflow_id": WORKFLOW_ID, "sha256": _canonical(_DEFINITION)}


def workflow_selection():
    return dict(WORKFLOW_SELECTION)


def workflow_descriptor(selection):
    if type(selection) is not dict or selection != WORKFLOW_SELECTION:
        raise ValueError("unsupported finite Codex MEDIUM sequence workflow")
    return {**json.loads(json.dumps(_DEFINITION)), "sha256": WORKFLOW_SELECTION["sha256"]}


def _validated_repo(spec):
    from tools.rsi_memory_study.multirepo_inventory import validate_repo_spec
    return validate_repo_spec(spec)
def _repo_base_suffix(spec):
    return "\n\n" + _validated_repo(spec).guidance + CONTRACT_SUFFIX
def baseline_descriptor(repo_spec):
    spec = _validated_repo(repo_spec); suffix = _repo_base_suffix(spec)
    return {"schema": "rsi-memory-v1.codex-medium-multirepo-base/v1", "repo_spec": spec.metadata(),
        "composition": "public_input+optional_runtime_memory_prefix_and_body+2LF+repo_guidance+CONTRACT",
        "base_suffix_sha256": _sha(suffix), "base_suffix_bytes": len(suffix.encode()),
        "guidance_sha256": _sha(spec.guidance), "guidance_bytes": len(spec.guidance.encode()),
        "contract_suffix_sha256": _sha(CONTRACT_SUFFIX), "contract_suffix_bytes": len(CONTRACT_SUFFIX.encode())}
def task_allowed(scenario_id, task_id, repo_spec):
    spec = _validated_repo(repo_spec)
    return scenario_id == spec.scenario_id and type(task_id) is str and task_id in spec.task_ids
def _start_task_allowed(scenario_id, task_id, repo_spec):
    spec = _validated_repo(repo_spec)
    return task_id in spec.task_ids and scenario_id in (spec.scenario_id,
        "memory-probe-v1-" + spec.scenario_id + "-" + task_id)
def _memory_contract(memory_text, selected_memory_ids, memory_manifest_sha256):
    if (type(selected_memory_ids) is not tuple or len(selected_memory_ids) > 2
            or any(type(item) is not str or not item or len(item.encode()) > 256 or "\x00" in item for item in selected_memory_ids)
            or len(set(selected_memory_ids)) != len(selected_memory_ids)
            or memory_manifest_sha256 is not None and (type(memory_manifest_sha256) is not str
                or re.fullmatch("[0-9a-f]{64}", memory_manifest_sha256) is None)):
        raise ValueError("sequence memory metadata exceeds its finite contract")
    if memory_text is None:
        if selected_memory_ids:
            raise ValueError("unexposed memory cannot claim selected cards")
    elif (not selected_memory_ids or memory_manifest_sha256 is None or type(memory_text) is not str or not memory_text.strip() or "\x00" in memory_text
            or len(memory_text.encode()) > MAX_MEMORY_BODY_BYTES):
        raise ValueError("sequence memory must be an exact bounded v2 rendered body")
def validate_workflow_config(config):
    if type(config) is not dict:
        raise ValueError("workflow configuration must be an object")
    if "agent_workflow" not in config:
        return
    workflow_descriptor(config["agent_workflow"])
    from tools.rsi_memory_study.multirepo_inventory import repo_spec, qualification_spec
    spec = qualification_spec() if config.get("repo_id") == "qualification" else repo_spec(config.get("repo_id"))
    limits = {"source_seconds": 900, "reader_seconds": 900, "idle_seconds": 800,
        "evaluation_seconds": 180, "source_attempts": 1}
    if (config.get("profile_id") != PROFILE_ID or config.get("native_client") != CLIENT_ID or type(config.get("native_client_solver_lock")) is not dict
            or any(key in config for key in ("agent_policy", "none_prompt_rendering",
                "source_package", "task_environment", "capture_strategy", "workflow_context"))
            or config.get("capture_format", "transferable-lesson-v2") != "transferable-lesson-v2"
            or any(type(config.get(key)) is not int or config[key] != value for key, value in limits.items())
            or type(config.get("cells")) is not list or not 1 <= len(config["cells"]) <= max(3, 2 * len(spec.task_ids))):
        raise ValueError("sequence requires the marked MEDIUM profile, one attempt and v2 capture")
    for row in config["cells"]:
        if (type(row) is not dict or row.get("role") not in ("source", "target", "calibration")
                or row.get("arm") not in ("none", "memory")
                or not task_allowed(row.get("scenario_id"), row.get("task_id"), spec)
                or any(key in row for key in ("memory_control", "workflow_context"))):
            raise ValueError("sequence admits only the finite registered repository tasks")
def require_workflow_execution(wrapper, *, task, plan, runtime_profile, agent_runtime, frozen_image,
        native_client_id, source, memory, memory_text, success_capture, allow_source_memory,
        delivery, diagnostic_idle_seconds, public_solver_hint, goal_control):
    from agent_memory_lab.execution.container_image_admission import TrustedContainerImageAdmission
    from tools.rsi_memory_study.codex_multirepo_images import require_admitted_codex_image
    from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import TransferableLessonMemory
    from agent_memory_lab.experiment_orchestrator.memory_probe_protocol import ProbePlan, ProbeTask
    from agent_memory_lab.experiment_orchestrator.memory_probe_timing import ProbeReadTiming, ProbeTimingDelivery
    if type(wrapper) is not CodexMediumSequenceWorkflowWrapper:
        raise ValueError("sequence execution requires its exact new wrapper")
    workflow_descriptor(wrapper.selection)
    _memory_contract(wrapper.memory_text, wrapper.selected_memory_ids, wrapper.memory_manifest_sha256)
    spec = _validated_repo(wrapper.repo_spec)
    require_admitted_codex_image(agent_runtime.image,binding=wrapper.image_binding,repo_spec=spec)
    agent = agent_runtime.agent
    limits=(plan.source_timeout_seconds,plan.reader_timeout_seconds,plan.evaluation_timeout_seconds,plan.source_max_attempts,plan.capture_timeout_seconds,diagnostic_idle_seconds)
    if any(type(v) is not int for v in limits):raise ValueError("exact integer budgets required")
    empty_delivery = delivery is None or (type(delivery) is ProbeTimingDelivery
        and delivery.spec.timing is ProbeReadTiming.TASK_START and delivery.spec.memory_text is None and delivery.prompt_suffix == "")
    if (type(task) is not ProbeTask or not task_allowed(task.scenario_id, task.coding_task_id, spec)
            or type(plan) is not ProbePlan or plan.agent_id != "codex" or plan.reader_effort != "medium"
            or native_client_id != CLIENT_ID or not medium_sequence_profile(runtime_profile)
            or type(agent) is not CodexCodingAgent or agent._executable != SDK_PREFIX[0]
            or agent._model != "gpt-5.6-sol" or agent._externally_sandboxed is not True
            or type(agent_runtime.image) is not TrustedContainerImageAdmission
            or agent_runtime.image.image_content_id != wrapper.image_binding.image_content_id or agent_runtime.image.platform != "linux/arm64"
            or type(frozen_image) is not TrustedContainerImageAdmission or frozen_image.image_content_id == wrapper.image_binding.image_content_id
            or (public_solver_hint is not None and (spec.catalog_mode != "task-environment" or public_solver_hint != spec.guidance))
            or goal_control is not None or not empty_delivery
            or (plan.source_timeout_seconds, plan.reader_timeout_seconds, plan.evaluation_timeout_seconds,
                plan.source_max_attempts, diagnostic_idle_seconds) != (900, 900, 180, 1, 800)
            or (plan.capture_timeout_seconds, plan.writer_effort) != (90, "medium")
            or type(source) is not bool or type(success_capture) is not bool or type(allow_source_memory) is not bool
            or source and plan.source_effort != "medium"
            or wrapper.capture_enabled is not (source and success_capture) or wrapper.memory_text != memory_text):
        raise ValueError("sequence requires admitted MEDIUM3, same parent900, optional prior v2 and isolated capture")
    if memory_text is None:
        if memory is not None:
            raise ValueError("no-hit/NONE must not claim an exposed memory anchor")
    elif (type(memory) is not TransferableLessonMemory
            or memory.source_task_id not in spec.task_ids
            or memory.source_task_id == task.coding_task_id
            or memory.source_target_passed is not True or memory.source_regression_passed is not True
            or source and not allow_source_memory
            or wrapper.selected_memory_ids and memory.memory_id not in wrapper.selected_memory_ids):
        raise ValueError("sequence memory anchor must be a different successful prior v2 task")

def _uuid4(value):
    try:
        parsed = uuid.UUID(value)
        return type(value) is str and str(parsed) == value and parsed.version == 4
    except (ValueError, TypeError, AttributeError):
        return False


def _native_arguments(arguments):
 if (type(arguments) is not tuple or len(arguments)<2 or arguments[:-2]!=SDK_PREFIX or arguments[-2]!='--'
   or type(arguments[-1]) is not str or '\x00' in arguments[-1] or not 0<len(arguments[-1].encode())<=MAX_NATIVE_INPUT_BYTES):raise CodingAgentError('one bounded original Codex first exec required')
 return arguments[-1]


def _unique_object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("duplicate native JSON field")
        value[key] = item
    return value


def codex_medium_sequence_native_observation(arguments,stdout):
 text=_native_arguments(arguments)
 if type(stdout) is not str or not 0<len(stdout.encode())<=MAX_NATIVE_OUTPUT_BYTES:raise CodingAgentError('bounded native output required')
 lines=stdout.splitlines()
 if len(lines)>20000 or any(len(x.encode())>1048576 for x in lines):raise CodingAgentError('bounded native event count required')
 try:
  events=[json.loads(x,object_pairs_hook=_unique_object,parse_constant=lambda _:(_ for _ in ()).throw(ValueError('nonfinite event'))) for x in lines]
  if any(type(e) is not dict or type(e.get('type')) is not str for e in events):raise ValueError('invalid root event')
  counts={k:sum(e['type']==k for e in events) for k in ('thread.started','turn.completed','turn.failed','error')}
  starts=[e for e in events if e['type']=='thread.started'];turns=[e for e in events if e['type']=='turn.completed']
  if counts!={'thread.started':1,'turn.completed':1,'turn.failed':0,'error':0}:raise ValueError('not exactly one successful original root turn')
  thread=starts[0].get('thread_id');usage=turns[0].get('usage')
  if type(thread) is not str or not thread or len(thread.encode())>256 or type(usage) is not dict:raise ValueError('native thread/usage missing')
  keys=('input_tokens','cached_input_tokens','output_tokens')
  if any(type(usage.get(k)) is not int or not 0<=usage[k]<=10**12 for k in keys) or usage['output_tokens']<=0:raise ValueError('actual positive role output required')
  assistant=sum(e['type']=='item.completed' and type(e.get('item')) is dict and e['item'].get('type')=='agent_message' for e in events)
  if assistant<1:raise ValueError('actual completed role agent_message required')
 except (ValueError,TypeError,KeyError,UnicodeError,OverflowError,RecursionError) as error:raise CodingAgentError('Codex MEDIUM role interaction unproven') from error
 return {'schema':NATIVE_OBSERVATION_SCHEMA,'status':'observed','scope':'native_cli_thread_usage_not_provider_prompt_or_semantic_checks',
  'native_thread_sha256':_sha(thread),'first_exec':True,'resume':False,'input_sha256':_sha(text),'input_bytes':len(text.encode()),
  'stream_sha256':_sha(stdout),'stream_bytes':len(stdout.encode()),'completion_events':counts,'assistant_message_count':assistant,
  'result_input_tokens':usage['input_tokens'],'result_cached_input_tokens':usage['cached_input_tokens'],'result_output_tokens':usage['output_tokens']}


def codex_medium_sequence_native_argument_observation(arguments,*,layer):
 if layer=='sdk':text=_native_arguments(arguments)
 elif layer=='effective':
  if type(arguments) is not tuple or len(arguments)<2 or arguments[-2]!='--' or arguments!=expected_effective_arguments(arguments[-1]):raise CodingAgentError('exact effective argv required')
  text=arguments[-1]
 else:raise CodingAgentError('finite native argument layer required')
 return {'schema':'rsi-memory-v1.codex-medium-sequence-native-argument/v1','scope':'native_argument_hash_not_provider_wire_prompt',
  'layer':layer,'input_sha256':_sha(text),'input_bytes':len(text.encode()),'argv_sha256':_canonical(list(arguments)),
  'first_exec':True,'resume':False}

def codex_medium_sequence_effective_native_observation(arguments,stdout):
 if type(arguments) is not tuple or len(arguments)<2 or arguments[-2]!='--' or arguments!=expected_effective_arguments(arguments[-1]):raise CodingAgentError('effective MEDIUM/offline/gateway/native prefix differs')
 return codex_medium_sequence_native_observation((*SDK_PREFIX,'--',arguments[-1]),stdout)


class _RoleAgent(CodingAgent):
    def __init__(self, delegate, original, baseline, role, suffix, observe):
        self.delegate, self.original, self.baseline = delegate, original, baseline
        self.role, self.suffix, self.observe = role, suffix, observe

    @property
    def capabilities(self):
        return self.delegate.capabilities

    @property
    def setup_renderer(self):
        return self.delegate.setup_renderer

    def start_coding_task_session(self, request):
        if type(request) is not StartCodingTaskSessionRequest or request.initial_input != self.original:
            raise CodingAgentError("workflow identity composer must preserve the exact original public input")
        composed = self.baseline + self.suffix
        if len(composed.encode()) > MAX_NATIVE_INPUT_BYTES:
            raise CodingAgentError("workflow native input exceeds its fixed bound")
        child = self.delegate.start_coding_task_session(replace(request, initial_input=composed))
        facts = {"role": self.role, "child_session_id": child.agent_session_id, "attempt_id": None,
            "baseline_input_sha256": _sha(self.baseline), "baseline_input_bytes": len(self.baseline.encode()),
            "session_start_input_sha256": _sha(composed), "session_start_input_bytes": len(composed.encode()),
            "suffix_sha256": _sha(self.suffix), "suffix_bytes": len(self.suffix.encode()), "prefix_preserved": True,
            "append_count": 1, "phase_call_count": 0, "initial_phase_request_observed": False,
            "paired_input_hashes_match": False, "delegate_result_returned": False, "delegate_failed": False,
            "local_finalization_returned": False}
        self.observe(facts)
        return _RoleSession(child, self.original, composed, facts, self.observe)


class _RoleSession(CodingTaskSession):
    def __init__(self, child, original, composed, facts, observe):
        self.child, self.original, self.composed, self.facts, self.observe = child, original, composed, facts, observe
        self.used = False

    @property
    def agent_session_id(self):
        return self.child.agent_session_id

    def run_agent_phase(self, request, transport):
        if (self.used or type(request) is not AgentPhaseRequest or request.input_text != self.original
                or request.public_feedback is not None
                or (request.attempt_policy.agent_phase_timeout_seconds, request.attempt_policy.max_attempts_per_coding_task) != (900, 1)):
            raise CodingAgentError("role requires one paired original formal attempt without feedback")
        self.used = True
        self.facts.update(attempt_id=request.attempt_id, phase_call_count=1, initial_phase_request_observed=True,
            initial_phase_input_sha256=_sha(self.composed), initial_phase_input_bytes=len(self.composed.encode()),
            paired_input_hashes_match=True)
        self.observe(self.facts)
        try:
            result = self.child.run_agent_phase(replace(request, input_text=self.composed), transport)
        except BaseException:
            self.facts["delegate_failed"] = True; self.observe(self.facts); raise
        self.facts["delegate_result_returned"] = True; self.observe(self.facts)
        return result

    def finalize(self, request, transport):
        result = self.child.finalize(request, transport)
        self.facts["local_finalization_returned"] = True; self.observe(self.facts)
        return result


class _StageTransport(AgentProcessTransport):
    def __init__(self, delegate, ordinal, observe):
        self.delegate, self.observe, self.calls = delegate, observe, 0
        self.facts = {"process_ordinal": ordinal, "transport_returned": False, "transport_failed": False}

    @property
    def model_request_limit_exhausted(self):
        return self.delegate.model_request_limit_exhausted

    def execute_agent_process(self, request):
        if (self.calls or type(request) is not AgentProcessRequest or request.environment != _NATIVE_ENVIRONMENT
                or request.working_directory != PurePosixPath(".")):
            raise CodingAgentError("workflow role admits one original Codex process and environment")
        _native_arguments(request.arguments)
        self.calls = 1
        self.facts.update(input_sha256=_sha(request.arguments[-1]), input_bytes=len(request.arguments[-1].encode()),
            native_argument=codex_medium_sequence_native_argument_observation(request.arguments,layer="sdk"))
        self.observe(self.facts)
        try:
            result = self.delegate.execute_agent_process(request)
        except BaseException:
            self.facts["transport_failed"] = True; self.observe(self.facts); raise
        if type(result) is not AgentProcessResult:
            raise CodingAgentError("workflow native returned an untyped result")
        self.facts.update(transport_returned=True, exit_code=result.exit_code)
        self.observe(self.facts)
        if result.exit_code != 0:
            from agent_memory_lab.interfaces.coding_agent import AgentTransportError
            raise AgentTransportError("workflow native role did not exit successfully")
        self.facts["codex_medium_sequence_native"] = codex_medium_sequence_native_observation(request.arguments, result.stdout)
        self.observe(self.facts)
        return result


class _MediumSequenceControllerAgent(CodingAgent):
    def __init__(self, delegate, composer, wrapper):
        self.delegate, self.composer, self.wrapper, self.started = delegate, composer, wrapper, False

    @property
    def capabilities(self):
        return self.delegate.capabilities

    @property
    def setup_renderer(self):
        return self.delegate.setup_renderer

    def start_coding_task_session(self, request):
        if (self.started or type(request) is not StartCodingTaskSessionRequest or not request.initial_input
                or "\x00" in request.initial_input or not _start_task_allowed(request.scenario_id, request.coding_task_id, self.wrapper.repo_spec)):
            raise CodingAgentError("sequence requires one of the finite repository task sessions")
        self.started = True
        memory = self.wrapper.memory_text
        public = request.initial_input
        if memory is not None:
            suffix = MEMORY_PREFIX + memory
            if not public.endswith(suffix) or not public[:-len(suffix)] or suffix in public[:-len(suffix)]:
                raise CodingAgentError("sequence requires the existing runtime memory prompt exactly once")
            public = public[:-len(suffix)]
        baseline = request.initial_input + _repo_base_suffix(self.wrapper.repo_spec)
        facts = {"schema": RECEIPT_SCHEMA, "workflow": workflow_descriptor(self.wrapper.selection),
            "run_id": request.benchmark_run_id, "scenario_id": request.scenario_id, "coding_task_id": request.coding_task_id,
            "task_position": request.task_position, "repo_spec": self.wrapper.repo_spec.metadata(), "codex_image_binding": self.wrapper.image_binding.metadata(), "outer_session_id": str(uuid.uuid4()), "attempt_id": None,
            "original_input_sha256": _sha(request.initial_input), "original_input_bytes": len(request.initial_input.encode()),
            "public_input_sha256": _sha(public), "public_input_bytes": len(public.encode()),
            "baseline_input_sha256": _sha(baseline), "baseline_input_bytes": len(baseline.encode()),
            "review_input_precommitted": True, "proposer_output_forwarded": False, "formal_feedback_forwarded": False,
            "formal_phase_call_count": 0, "completed": False, "failed": False, "local_finalization_returned": False,
            "finalization_failed": False, "receipt_recording_failed": False, "per_role_gateway_request_counts": None,
            "semantic_check_execution": "unknown", "memory": self.wrapper.memory_metadata(),
            "capture": {"enabled": self.wrapper.capture_enabled, "phase_call_count": 0, "completed": False,
                "failed": False, "read_only_MEDIUM90_success_gate": "external_supervisor_evidence_required"},
            "stages": [{"role": role, "typed_completed": False} for role in ("implementation", "review")]}
        def observe(index, key):
            def record(value):
                facts["stages"][index][key] = json.loads(json.dumps(value)); self.wrapper._record(facts)
            return record
        children = []
        for index, (role, suffix) in enumerate((("implementation", IMPLEMENTATION_SUFFIX), ("review", REVIEW_SUFFIX))):
            agent = _RoleAgent(self.delegate, request.initial_input, baseline, role, suffix, observe(index, "input_pairing"))
            children.append(self.composer(agent).start_coding_task_session(request))
        ids = [child.agent_session_id for child in children]
        if len(set(ids + [facts["outer_session_id"]])) != 3:
            raise CodingAgentError("sequence diagnostic sessions must be distinct")
        self.wrapper._record(facts)
        return _MediumSequenceControllerSession(request, children, facts, self.wrapper, observe)


class _DiagnosticControllerSession(CodingTaskSession):
    def __init__(self, start, children, facts, wrapper, observe):
        self.start, self.children, self.facts, self.wrapper, self.observe = start, children, facts, wrapper, observe
        self.used, self.final_summary = False, None

    @property
    def agent_session_id(self):
        return self.facts["outer_session_id"]

    def run_agent_phase(self, request, transport):
        if (self.used or self.final_summary is not None or type(request) is not AgentPhaseRequest
                or request.input_text != self.start.initial_input or request.public_feedback is not None
                or (request.attempt_policy.agent_phase_timeout_seconds, request.attempt_policy.max_attempts_per_coding_task) != (900, 1)):
            raise CodingAgentError("workflow admits one original shared900 phase without rescue")
        self.used = True; results = []; native_sessions = set()
        self.facts.update(attempt_id=request.attempt_id, formal_phase_call_count=1)
        try:
            for index, child in enumerate(self.children):
                capacity_exhausted = transport.model_request_limit_exhausted
                if capacity_exhausted:
                    # Observe only this existing trusted-host rejection branch; this
                    # fact does not infer any per-role provider request count.
                    review = self.facts["stages"][index]
                    review_calls = review.get("input_pairing", {}).get("phase_call_count")
                    if (index == 1 and capacity_exhausted is True
                            and self.facts["stages"][0]["typed_completed"] is True
                            and review.get("typed_completed") is False
                            and type(review_calls) is int and review_calls == 0
                            and review.get("input_pairing", {}).get("initial_phase_request_observed") is False
                            and "native_process" not in review):
                        self.facts["request_budget_guard"] = {
                            "schema": "rsi-memory-v1.medium-sequence-request-budget-guard/v1",
                            "status": "observed", "kind": "pre_role_capacity_exhausted",
                            "scope": "trusted_host_transport_capacity_before_review; no_per_role_provider_request_count_claim",
                            "workflow_id": WORKFLOW_ID, "run_id": self.facts["run_id"],
                            "coding_task_id": self.facts["coding_task_id"], "task_position": self.facts["task_position"],
                            "outer_session_id": self.facts["outer_session_id"], "attempt_id": request.attempt_id,
                            "role": "review", "transport_capacity_exhausted": capacity_exhausted,
                            "implementation_typed_completed": True, "review_phase_call_count": review_calls}
                        self.wrapper._record(self.facts)
                    raise CodingAgentError("workflow has no shared request capacity for the next role")
                observed = _StageTransport(transport, index + 1, self.observe(index, "native_process"))
                result = child.run_agent_phase(request, observed)
                native = observed.facts.get("codex_medium_sequence_native", {})
                session = native.get("native_thread_sha256")
                if (type(result) is not AgentPhaseResult or result.agent_session_id != child.agent_session_id
                        or result.attempt_id != request.attempt_id or result.termination_reason is not AgentPhaseTerminationReason.COMPLETED
                        or observed.calls != 1 or observed.facts.get("exit_code") != 0
                        or session is None or session in native_sessions):
                    raise CodingAgentError("workflow role did not prove fresh native and typed completion")
                native_sessions.add(session); results.append(result)
                self.facts["stages"][index]["typed_completed"] = True; self.wrapper._record(self.facts)
            self.facts["completed"] = True; self.wrapper._record(self.facts)
            turns = all(r.model_turn_count_observed for r in results)
            tools = all(r.tool_action_count_observed for r in results)
            return AgentPhaseResult(self.agent_session_id, request.attempt_id, AgentPhaseTerminationReason.COMPLETED,
                model_turn_count=sum(r.model_turn_count for r in results) if turns else 0,
                tool_action_count=sum(r.tool_action_count for r in results) if tools else 0,
                model_turn_count_observed=turns, tool_action_count_observed=tools)
        except BaseException:
            self.facts["failed"] = True; self.wrapper._record(self.facts); raise

    def finalize(self, request, transport):
        if type(request) is not FinalizeCodingTaskSessionRequest or request.coding_task_id != self.start.coding_task_id:
            raise CodingAgentError("workflow finalization must retain original task identity")
        if self.final_summary is not None:
            return self.final_summary
        errors = []
        for child in self.children:
            try:
                result = child.finalize(request, transport)
                if (type(result) is not CodingTaskSessionSummary or result.agent_session_id != child.agent_session_id
                        or result.coding_task_id != self.start.coding_task_id or result.finalized is not True or result.model_usage != 0):
                    raise CodingAgentError("workflow child local finalization differs")
            except BaseException as error:
                errors.append(error)
        if errors:
            self.facts["finalization_failed"] = True; self.wrapper._record(self.facts)
            raise CodingAgentError("workflow local finalization failed") from None
        self.final_summary = CodingTaskSessionSummary(self.agent_session_id, self.start.coding_task_id, True, 0)
        self.facts["local_finalization_returned"] = True; self.wrapper._record(self.facts)
        return self.final_summary


def _capture_prompt():
 from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import build_transferable_capture_prompt
 return build_transferable_capture_prompt(output_path='memory-probe/capture.json',source_outcome='first_try_success')

def _capture_arguments(arguments):
 if (type(arguments) is not tuple or len(arguments)!=len(RESUME_PREFIX)+3 or arguments[:-3]!=RESUME_PREFIX or arguments[-2]!='--' or arguments[-1]!=_capture_prompt() or type(arguments[-3]) is not str or not arguments[-3] or '\x00' in arguments[-3] or len(arguments[-3].encode())>256):raise CodingAgentError('oneexactv2capture resume required')
 return arguments[-1],arguments[-3]

def codex_medium_sequence_capture_native_observation(arguments,stdout):
 text,thread=_capture_arguments(arguments)
 observed=codex_medium_sequence_native_observation((*SDK_PREFIX,'--',text),stdout)
 if observed['native_thread_sha256']!=_sha(thread):raise CodingAgentError('capturemustretain actualreviewthread')
 return {**observed,'schema':CAPTURE_OBSERVATION_SCHEMA,'first_exec':False,'resume':True}

def codex_medium_sequence_capture_native_argument_observation(arguments,*,layer):
 if layer=='sdk':text,thread=_capture_arguments(arguments)
 elif layer=='effective':
  if type(arguments) is not tuple or len(arguments)<3 or arguments[-2]!='--':raise CodingAgentError('exactcaptureargv required')
  text,thread=arguments[-1],arguments[-3]
  if arguments!=expected_effective_arguments(text,capture_thread_id=thread):raise CodingAgentError('captureeffectiveargv differs')
  _capture_arguments((*RESUME_PREFIX,thread,'--',text))
 else:raise CodingAgentError('finiteargumentlayer required')
 return {'schema':'rsi-memory-v1.codex-medium-sequence-native-argument/v1','scope':'native_argument_hash_not_provider_wire_prompt','layer':layer,'input_sha256':_sha(text),'input_bytes':len(text.encode()),'argv_sha256':_canonical(list(arguments)),'first_exec':False,'resume':True}

def codex_medium_sequence_effective_capture_native_observation(arguments,stdout):
 codex_medium_sequence_capture_native_argument_observation(arguments,layer='effective')
 return codex_medium_sequence_capture_native_observation((*RESUME_PREFIX,arguments[-3],'--',arguments[-1]),stdout)

class _CaptureTransport(AgentProcessTransport):
 def __init__(self,delegate,expected,observe):
  self.delegate,self.expected,self.observe,self.calls=delegate,expected,observe,0
  self.facts={'transport_returned':False,'transport_failed':False}
 @property
 def model_request_limit_exhausted(self):return self.delegate.model_request_limit_exhausted
 def execute_agent_process(self,request):
  if self.calls or type(request) is not AgentProcessRequest or request.environment!=() or request.working_directory!=PurePosixPath('.'):raise CodingAgentError('capturepermitsoneexactprocess')
  text,thread=_capture_arguments(request.arguments)
  if _sha(thread)!=self.expected:raise CodingAgentError('capturemustresume actualreviewthread')
  self.calls=1;self.facts.update(input_sha256=_sha(text),input_bytes=len(text.encode()),native_argument=codex_medium_sequence_capture_native_argument_observation(request.arguments,layer='sdk'));self.observe(self.facts)
  try:result=self.delegate.execute_agent_process(request)
  except BaseException:self.facts['transport_failed']=True;self.observe(self.facts);raise
  if type(result) is not AgentProcessResult or result.exit_code!=0:raise CodingAgentError('capturetypedprocessdidnotcomplete')
  observed=codex_medium_sequence_capture_native_observation(request.arguments,result.stdout)
  self.facts.update(transport_returned=True,exit_code=0,codex_medium_sequence_capture_native=observed);self.observe(self.facts)
  return result

class _MediumSequenceControllerSession(_DiagnosticControllerSession):
 def run_agent_phase(self,request,transport):
  if not self.used:return super().run_agent_phase(request,transport)
  cap=self.facts['capture']
  if (not self.wrapper.capture_enabled or self.final_summary is not None or self.facts.get('completed') is not True or self.facts.get('failed') is not False or cap['phase_call_count']!=0
   or type(request) is not AgentPhaseRequest or request.attempt_id!=self.start.benchmark_run_id+'-capture' or request.public_feedback is not None or request.input_text!=_capture_prompt()
   or (request.attempt_policy.agent_phase_timeout_seconds,request.attempt_policy.max_attempts_per_coding_task)!=(900,1) or type(self.children[1]) is not _RoleSession or transport.model_request_limit_exhausted):raise CodingAgentError('completeddiagnostic andonesuccesscapture required')
  cap.update(phase_call_count=1,capture_id=request.attempt_id,input_sha256=_sha(request.input_text),input_bytes=len(request.input_text.encode()),review_child_session_id=self.children[1].agent_session_id)
  self.wrapper._record(self.facts)
  def observe(value):cap['native_process']=json.loads(json.dumps(value));self.wrapper._record(self.facts)
  expected=self.facts['stages'][1]['native_process']['codex_medium_sequence_native']['native_thread_sha256'];observed=_CaptureTransport(transport,expected,observe)
  try:
   result=self.children[1].child.run_agent_phase(request,observed)
   if type(result) is not AgentPhaseResult or result.agent_session_id!=self.children[1].agent_session_id or result.attempt_id!=request.attempt_id or result.termination_reason is not AgentPhaseTerminationReason.COMPLETED or observed.calls!=1 or observed.facts.get('transport_returned') is not True:raise CodingAgentError('capturetypedidentitydiffers')
   cap['completed']=True;self.wrapper._record(self.facts);return replace(result,agent_session_id=self.agent_session_id)
  except BaseException:cap['failed']=True;self.wrapper._record(self.facts);raise

class CodexMediumSequenceWorkflowWrapper:
    workflow_id = WORKFLOW_ID

    def __init__(self, selection, diagnostic_wrapper, *, repo_spec, image_binding, receipt_path, memory_text=None, selected_memory_ids=(), memory_manifest_sha256=None, capture_enabled=False):
        workflow_descriptor(selection)
        if (not callable(diagnostic_wrapper) or not isinstance(receipt_path, Path) or not receipt_path.is_absolute()
                or receipt_path.exists() or any(p.is_symlink() for p in (receipt_path, *receipt_path.parents))):
            raise ValueError("workflow requires a fresh absolute non-symlink host receipt")
        self._selection, self.diagnostic_wrapper, self.receipt_path = dict(selection), diagnostic_wrapper, receipt_path
        from tools.rsi_memory_study.codex_multirepo_images import validate_image_binding
        self.repo_spec=_validated_repo(repo_spec)
        self.image_binding=validate_image_binding(image_binding,repo_spec=self.repo_spec,require_qualified=True)
        _memory_contract(memory_text,selected_memory_ids,memory_manifest_sha256)
        if type(capture_enabled) is not bool:raise ValueError("exact capture flag required")
        self.memory_text,self.selected_memory_ids,self.memory_manifest_sha256=memory_text,selected_memory_ids,memory_manifest_sha256
        self.capture_enabled=capture_enabled
        self._lock, self._built = threading.Lock(), False
        self._secret_filter = None

    def bind_secret_filter(self, secret_filter):
        from agent_memory_lab.run_records.secret_filtering import RejectingExactValueRunRecordSecretFilter
        if type(secret_filter) is not RejectingExactValueRunRecordSecretFilter:
            raise TypeError("workflow diagnostics require the run's credential registry")
        if self._secret_filter is not None and self._secret_filter is not secret_filter:
            raise ValueError("workflow cannot bind a different run's credential registry")
        self._secret_filter = secret_filter

    @property
    def selection(self):
        return dict(self._selection)

    def __call__(self, agent):
        raise ValueError("Codex MEDIUM sequence requires explicit identity composition")

    def build(self, agent, identity_composer):
        if self._built or type(agent) is not CodexCodingAgent or not callable(identity_composer):
            raise ValueError("workflow builds exactly once around the original Codex driver")
        self._built = True
        diagnostic = self.diagnostic_wrapper(_MediumSequenceControllerAgent(agent, identity_composer, self))
        if self._secret_filter is not None:
            bind = getattr(diagnostic, "bind_secret_filter", None)
            if callable(bind):
                bind(self._secret_filter)
        return diagnostic

    def _record(self, facts):
        temporary = None
        try:
            with self._lock:
                raw = (json.dumps(facts, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n").encode()
                if len(raw) > MAX_WORKFLOW_RECEIPT_BYTES:
                    raise ValueError("workflow metadata exceeds fixed receipt bound")
                self.receipt_path.parent.mkdir(parents=True, exist_ok=True)
                if any(p.is_symlink() for p in (self.receipt_path, *self.receipt_path.parents)):
                    raise ValueError("workflow receipt traverses a symlink")
                fd, temporary = tempfile.mkstemp(dir=self.receipt_path.parent, prefix=self.receipt_path.name + ".", suffix=".tmp")
                with os.fdopen(fd, "wb") as stream:
                    stream.write(raw); stream.flush(); os.fsync(stream.fileno())
                os.replace(temporary, self.receipt_path); temporary = None
        except Exception:
            facts["receipt_recording_failed"] = True
            raise CodingAgentError("workflow host receipt could not be recorded") from None
        finally:
            if temporary is not None:
                Path(temporary).unlink(missing_ok=True)

    def memory_metadata(self):
        body=self.memory_text
        return {"body_sha256":_sha(body) if body is not None else None,"body_bytes":len(body.encode()) if body is not None else 0,
            "native_argument_inclusion":body is not None,"selected_memory_ids":list(self.selected_memory_ids),"manifest_sha256":self.memory_manifest_sha256,"max_cards":2,
            "source_admission":"external_runner_required","provider_user_message_observation":"not_observed","model_application":"unknown"}

    def metadata(self):
        value = {"configured": workflow_descriptor(self.selection), "receipt_path": str(self.receipt_path), "application_status": "not_observed"}
        try:
            if self.receipt_path.is_symlink() or any(p.is_symlink() for p in self.receipt_path.parents):
                raise ValueError("workflow receipt traverses a symlink")
            raw = self.receipt_path.read_bytes()
            if len(raw) > MAX_WORKFLOW_RECEIPT_BYTES:
                raise ValueError("workflow receipt exceeds fixed bound")
            receipt = json.loads(raw)
            if type(receipt) is not dict or receipt.get("schema") != RECEIPT_SCHEMA or receipt.get("workflow") != value["configured"]:
                raise ValueError("workflow receipt identity differs")
            value.update(receipt_sha256=hashlib.sha256(raw).hexdigest(), observed_receipt=receipt,
                application_status="completed" if receipt.get("completed") is True else "not_completed")
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError):
            value["application_status"] = "invalid_or_unavailable"
        return value


def workflow_phase_projection(phase, *, attempt_id, outer_session_id, position_session_id, coding_task_id=None):
    """Retain one authoritative parent close plus two independently observed CLIs."""
    from agent_memory_lab.authentication import AgentProvider
    from agent_memory_lab.model_gateway.attempt_grant import GatewayModelRuntimeObservationEvidence
    from agent_memory_lab.models.execution import (
        AgentPhaseEvidence, AgentPhaseExitReason, AttemptGrantState, AuthoritativeGatewayCloseEvidence,
    )
    if (type(phase) is not AgentPhaseEvidence or outer_session_id != position_session_id
            or type(outer_session_id) is not str or not outer_session_id.strip()
            or phase.attempt_id != attempt_id or phase.grant_id != attempt_id + ":grant"
            or phase.resolved_agent_phase_timeout_seconds != 900
            or abs(phase.agent_deadline_monotonic - phase.agent_started_monotonic - 900) > 0.000001
            or phase.agent_ended_monotonic > phase.agent_deadline_monotonic
            or phase.exit_reason is not AgentPhaseExitReason.NORMAL or phase.grant_state is not AttemptGrantState.REVOKED
            or phase.grant_state_transitions != (AttemptGrantState.ACTIVE, AttemptGrantState.REVOKING, AttemptGrantState.REVOKED)
            or not all((phase.evidence_segment_sealed, phase.transcript_segment_sealed, phase.usage_segment_sealed,
                phase.environment_quiescent, phase.streams_drained))
            or phase.active_request_count_at_seal != 0 or phase.gateway_active_request_count_at_seal != 0
            or len(phase.process_transcript) != 2 or type(phase.authoritative_gateway_close) is not AuthoritativeGatewayCloseEvidence
            or phase.model_usage.usage_observed is not True or not 2 <= phase.model_usage.model_request_count <= MAX_PROVIDER_REQUESTS):
        return {"status": "unavailable_or_invalid"}
    close = phase.authoritative_gateway_close
    if (close.attempt_id != attempt_id or close.grant_id != phase.grant_id or close.coding_task_id != coding_task_id
            or close.provider is not AgentProvider.CODEX
            or close.process_active_count_at_seal != 0 or close.model_active_request_count_at_seal != 0
            or close.oauth_active_request_count_at_seal != 0 or close.raw_provider_output_persisted is not False
            or not all((close.agent_process_streams_drained, close.model_gateway_streams_drained, close.oauth_gateway_streams_drained))
            or close.model_request_count != phase.model_usage.model_request_count
            or not all((close.gateway_policy_compliant, close.model_usage_segment_sealed, close.oauth_usage_segment_sealed))):
        return {"status": "unavailable_or_invalid"}
    try:
        model_policy = json.loads(close.attempt_gateway_policy_canonical_json)["model"]
        cap, concurrency = model_policy["max_provider_requests_per_attempt"], model_policy["max_concurrent_provider_requests"]
        if (type(cap) is not int or cap != MAX_PROVIDER_REQUESTS
                or type(concurrency) is not int or concurrency != CONCURRENCY
                or type(model_policy["rate"]["max_provider_requests"]) is not int or model_policy["rate"]["max_provider_requests"] != RATE_REQUESTS
                or type(model_policy["rate"]["window_seconds"]) is not int or model_policy["rate"]["window_seconds"] != RATE_WINDOW_SECONDS):
            raise ValueError("parent request policy differs")
        wire = GatewayModelRuntimeObservationEvidence.from_canonical_bytes(close.model_runtime_observation_canonical_json.encode())
        runtime = wire.model_runtime; parameters = runtime.model_request_parameters
        if (wire.provider is not AgentProvider.CODEX
                or runtime.requested_model_id != "gpt-6.1-sol" or runtime.resolved_model_id != "gpt-6.1-sol"
                or len(parameters) != 4 or {p.name: p.value for p in parameters} != PARAMETERS
                or any(type(p.value) is not type(PARAMETERS[p.name]) for p in parameters)
                or wire.inference_request_count != phase.model_usage.model_request_count
                or wire.inference_parameter_capture_complete is not True
                or wire.requested_model_observed_at_gateway is not True
                or wire.resolved_model_observed_at_gateway is not True):
            raise ValueError("actual parent inference parameters differ from MEDIUM")
        records = []
        for index, item in enumerate(phase.process_transcript):
            if (item.sequence_number != index + 1 or item.exit_code != 0 or item.working_directory != PurePosixPath(".")
                    or item.started_monotonic < phase.agent_started_monotonic or item.ended_monotonic > phase.agent_ended_monotonic
                    or item.error_kind is not None or item.output_evidence is None or not item.output_evidence.lifecycle_proven
                    or item.output_evidence.output_limit_exceeded or item.output_evidence.termination_requested
                    or any(stream.truncated or stream.observed_bytes != len(text.encode()) or stream.observed_sha256 != _sha(text)
                        for stream, text in ((item.output_evidence.stdout, item.stdout), (item.output_evidence.stderr, item.stderr)))):
                raise ValueError("native lifecycle differs")
            native = codex_medium_sequence_effective_native_observation(item.arguments, item.stdout)
            records.append({"sequence_number": item.sequence_number, "exit_code": item.exit_code,
                "input_sha256": native["input_sha256"], "input_bytes": native["input_bytes"],
                "stdout_sha256": native["stream_sha256"], "stdout_bytes": native["stream_bytes"],
                "started_monotonic": item.started_monotonic, "ended_monotonic": item.ended_monotonic,
                "remaining_parent_seconds_at_start": phase.agent_deadline_monotonic - item.started_monotonic,
                "lifecycle_proven": True, "codex_medium_sequence_native": native,
                "native_argument": codex_medium_sequence_native_argument_observation(item.arguments,layer="effective")})
        if (records[0]["ended_monotonic"] > records[1]["started_monotonic"]
                or records[0]["codex_medium_sequence_native"]["native_thread_sha256"] == records[1]["codex_medium_sequence_native"]["native_thread_sha256"]):
            raise ValueError("native roles overlap or resume an identity")
    except (KeyError, ValueError, TypeError, CodingAgentError):
        return {"status": "unavailable_or_invalid"}
    return {"schema": "rsi-memory-v1.workflow-shared-phase-evidence/v1", "status": "observed",
        "workflow_id": WORKFLOW_ID, "attempt_id": attempt_id, "grant_id": phase.grant_id,
        "outer_session_id": outer_session_id, "coding_task_id": close.coding_task_id, "provider": close.provider.value,
        "model_runtime_observation_content_sha256": close.model_runtime_observation_content_sha256,
        "resolved_agent_phase_timeout_seconds": 900, "agent_started_monotonic": phase.agent_started_monotonic,
        "agent_deadline_monotonic": phase.agent_deadline_monotonic, "agent_ended_monotonic": phase.agent_ended_monotonic,
        "grant_state_transitions": [v.value for v in phase.grant_state_transitions],
        "grant_revoked": True, "streams_drained": True, "environment_quiescent": True,
        "transcript_segment_sealed": True, "usage_segment_sealed": True, "gateway_policy_compliant": True,
        "model_usage_segment_sealed": True, "oauth_usage_segment_sealed": True,
        "max_provider_requests_per_attempt": cap, "max_concurrent_provider_requests": concurrency,
        "rate_requests": RATE_REQUESTS, "rate_window_seconds": RATE_WINDOW_SECONDS,
        "active_request_count_at_seal": 0, "gateway_active_request_count_at_seal": 0,
        "process_active_count_at_seal": 0, "model_active_request_count_at_seal": 0, "oauth_active_request_count_at_seal": 0,
        "agent_process_streams_drained": True, "model_gateway_streams_drained": True, "oauth_gateway_streams_drained": True,
        "raw_provider_output_persisted": False, "model_request_count": phase.model_usage.model_request_count,
        "usage_observed": True, "per_role_gateway_request_counts": None, "transcripts": records}


def capture_operation_timing(result):
    """Observe the existing hard outer90, separately from its transport900 ceiling."""
    from agent_memory_lab.execution.learning_operation_supervisor import LearningOperationCompleted,LearningOperationPhase,LEARNING_OPERATION_CLOCK_DOMAIN_ID
    from agent_memory_lab.experiment_orchestrator.learning_evaluation import LearningCaptureEvidence
    from agent_memory_lab.models.learning_protocol import LearningPhaseEffort
    unavailable={"status":"unavailable_or_invalid"}
    if (type(result) is not LearningOperationCompleted or result.phase is not LearningOperationPhase.CAPTURE
            or type(result.value) is not LearningCaptureEvidence or result.clock_domain_id!=LEARNING_OPERATION_CLOCK_DOMAIN_ID
            or result.value.reasoning_effort is not LearningPhaseEffort.MEDIUM
            or type(result.value.absolute_timeout_seconds) is not int or result.value.absolute_timeout_seconds!=90):return unavailable
    times=(result.started_monotonic,result.completed_monotonic,result.deadline_monotonic)
    if any(type(v) not in (int,float) for v in times) or not result.started_monotonic<=result.completed_monotonic<result.deadline_monotonic or abs(result.deadline_monotonic-result.started_monotonic-90)>0.000001:return unavailable
    value=result.value
    return {"schema":"rsi-memory-v1.codex-medium-sequence-capture-operation/v1","status":"observed","phase":result.phase.value,
        "capture_id":value.capture_id,"source_attempt_id":value.source_attempt_id,"source_feedback_id":value.source_feedback_id,"agent_session_id":value.agent_session_id,
        "clock_domain_id":result.clock_domain_id,"started_monotonic":result.started_monotonic,"completed_monotonic":result.completed_monotonic,"deadline_monotonic":result.deadline_monotonic,
        "absolute_timeout_seconds":90,"scope":"typed_outer_supervisor90; transport_attempt_policy_ceiling_reported_separately"}


def capture_phase_projection(phase, *, attempt_id, outer_session_id, position_session_id, coding_task_id=None, expected_review_thread_sha256=None, operation_result=None):
    """Seal actual transport900 plus the independently typed outer capture90."""
    timing=capture_operation_timing(operation_result)
    if timing.get("status")!="observed" or timing["capture_id"]!=attempt_id or timing["agent_session_id"]!=outer_session_id:
        return {"status":"unavailable_or_invalid"}
    from agent_memory_lab.authentication import AgentProvider
    from agent_memory_lab.model_gateway.attempt_grant import GatewayModelRuntimeObservationEvidence
    from agent_memory_lab.models.execution import (
        AgentPhaseEvidence, AgentPhaseExitReason, AttemptGrantState, AuthoritativeGatewayCloseEvidence,
    )
    if (type(phase) is not AgentPhaseEvidence or outer_session_id != position_session_id
            or type(outer_session_id) is not str or not outer_session_id.strip()
            or phase.attempt_id != attempt_id or phase.grant_id != attempt_id + ":grant"
            or phase.resolved_agent_phase_timeout_seconds != 900
            or abs(phase.agent_deadline_monotonic - phase.agent_started_monotonic - 900) > 0.000001
            or phase.agent_ended_monotonic > phase.agent_deadline_monotonic
            or phase.exit_reason is not AgentPhaseExitReason.NORMAL or phase.grant_state is not AttemptGrantState.REVOKED
            or phase.grant_state_transitions != (AttemptGrantState.ACTIVE, AttemptGrantState.REVOKING, AttemptGrantState.REVOKED)
            or not all((phase.evidence_segment_sealed, phase.transcript_segment_sealed, phase.usage_segment_sealed,
                phase.environment_quiescent, phase.streams_drained))
            or phase.active_request_count_at_seal != 0 or phase.gateway_active_request_count_at_seal != 0
            or len(phase.process_transcript) != 1 or type(phase.authoritative_gateway_close) is not AuthoritativeGatewayCloseEvidence
            or phase.model_usage.usage_observed is not True or not 1 <= phase.model_usage.model_request_count <= MAX_PROVIDER_REQUESTS):
        return {"status": "unavailable_or_invalid"}
    close = phase.authoritative_gateway_close
    if (close.attempt_id != attempt_id or close.grant_id != phase.grant_id or close.coding_task_id != coding_task_id
            or close.provider is not AgentProvider.CODEX
            or close.process_active_count_at_seal != 0 or close.model_active_request_count_at_seal != 0
            or close.oauth_active_request_count_at_seal != 0 or close.raw_provider_output_persisted is not False
            or not all((close.agent_process_streams_drained, close.model_gateway_streams_drained, close.oauth_gateway_streams_drained))
            or close.model_request_count != phase.model_usage.model_request_count
            or not all((close.gateway_policy_compliant, close.model_usage_segment_sealed, close.oauth_usage_segment_sealed))):
        return {"status": "unavailable_or_invalid"}
    try:
        model_policy = json.loads(close.attempt_gateway_policy_canonical_json)["model"]
        cap, concurrency = model_policy["max_provider_requests_per_attempt"], model_policy["max_concurrent_provider_requests"]
        if (type(cap) is not int or cap != MAX_PROVIDER_REQUESTS
                or type(concurrency) is not int or concurrency != CONCURRENCY
                or type(model_policy["rate"]["max_provider_requests"]) is not int or model_policy["rate"]["max_provider_requests"] != RATE_REQUESTS
                or type(model_policy["rate"]["window_seconds"]) is not int or model_policy["rate"]["window_seconds"] != RATE_WINDOW_SECONDS):
            raise ValueError("parent request policy differs")
        wire = GatewayModelRuntimeObservationEvidence.from_canonical_bytes(close.model_runtime_observation_canonical_json.encode())
        runtime = wire.model_runtime; parameters = runtime.model_request_parameters
        if (wire.provider is not AgentProvider.CODEX
                or runtime.requested_model_id != "gpt-6.1-sol" or runtime.resolved_model_id != "gpt-6.1-sol"
                or len(parameters) != 4 or {p.name: p.value for p in parameters} != PARAMETERS
                or any(type(p.value) is not type(PARAMETERS[p.name]) for p in parameters)
                or wire.inference_request_count != phase.model_usage.model_request_count
                or wire.inference_parameter_capture_complete is not True
                or wire.requested_model_observed_at_gateway is not True
                or wire.resolved_model_observed_at_gateway is not True):
            raise ValueError("actual parent inference parameters differ from MEDIUM")
        records = []
        for index, item in enumerate(phase.process_transcript):
            if (item.sequence_number != index + 1 or item.exit_code != 0 or item.working_directory != PurePosixPath(".")
                    or item.started_monotonic < phase.agent_started_monotonic or item.ended_monotonic > phase.agent_ended_monotonic
                    or item.error_kind is not None or item.output_evidence is None or not item.output_evidence.lifecycle_proven
                    or item.output_evidence.output_limit_exceeded or item.output_evidence.termination_requested
                    or any(stream.truncated or stream.observed_bytes != len(text.encode()) or stream.observed_sha256 != _sha(text)
                        for stream, text in ((item.output_evidence.stdout, item.stdout), (item.output_evidence.stderr, item.stderr)))):
                raise ValueError("native lifecycle differs")
            native = codex_medium_sequence_effective_capture_native_observation(item.arguments, item.stdout)
            records.append({"sequence_number": item.sequence_number, "exit_code": item.exit_code,
                "input_sha256": native["input_sha256"], "input_bytes": native["input_bytes"],
                "stdout_sha256": native["stream_sha256"], "stdout_bytes": native["stream_bytes"],
                "started_monotonic": item.started_monotonic, "ended_monotonic": item.ended_monotonic,
                "remaining_parent_seconds_at_start": phase.agent_deadline_monotonic - item.started_monotonic,
                "lifecycle_proven": True, "codex_medium_sequence_capture_native": native,
                "native_argument": codex_medium_sequence_capture_native_argument_observation(item.arguments,layer="effective")})
        if (type(expected_review_thread_sha256) is not str or re.fullmatch('[0-9a-f]{64}',expected_review_thread_sha256) is None
                or records[0]['codex_medium_sequence_capture_native']['native_thread_sha256']!=expected_review_thread_sha256):
            raise ValueError('capture did not resume exactreviewthread')
        if (phase.agent_started_monotonic<timing['started_monotonic'] or phase.agent_ended_monotonic>timing['completed_monotonic']
                or phase.close_ended_monotonic>timing['completed_monotonic']):
            raise ValueError('inner capture phase lies outside the actual outer90 operation')
    except (KeyError, ValueError, TypeError, CodingAgentError):
        return {"status": "unavailable_or_invalid"}
    return {"schema": "rsi-memory-v1.codex-medium-sequence-capture-phase/v1", "status": "observed",
        "capture_supervisor_absolute_timeout_seconds":90,"capture_transport_ceiling_scope":"original900_attempt_policy; hard90_from_typed_supervisor",
        "workflow_id": WORKFLOW_ID, "attempt_id": attempt_id, "grant_id": phase.grant_id,
        "outer_session_id": outer_session_id, "coding_task_id": close.coding_task_id, "provider": close.provider.value,
        "model_runtime_observation_content_sha256": close.model_runtime_observation_content_sha256,
        "resolved_agent_phase_timeout_seconds": 900, "agent_started_monotonic": phase.agent_started_monotonic,
        "agent_deadline_monotonic": phase.agent_deadline_monotonic, "agent_ended_monotonic": phase.agent_ended_monotonic,
        "close_started_monotonic":phase.close_started_monotonic,"close_deadline_monotonic":phase.close_deadline_monotonic,"close_ended_monotonic":phase.close_ended_monotonic,
        "grant_state_transitions": [v.value for v in phase.grant_state_transitions],
        "grant_revoked": True, "streams_drained": True, "environment_quiescent": True,
        "transcript_segment_sealed": True, "usage_segment_sealed": True, "gateway_policy_compliant": True,
        "model_usage_segment_sealed": True, "oauth_usage_segment_sealed": True,
        "max_provider_requests_per_attempt": cap, "max_concurrent_provider_requests": concurrency,
        "rate_requests": RATE_REQUESTS, "rate_window_seconds": RATE_WINDOW_SECONDS,
        "active_request_count_at_seal": 0, "gateway_active_request_count_at_seal": 0,
        "process_active_count_at_seal": 0, "model_active_request_count_at_seal": 0, "oauth_active_request_count_at_seal": 0,
        "agent_process_streams_drained": True, "model_gateway_streams_drained": True, "oauth_gateway_streams_drained": True,
        "raw_provider_output_persisted": False, "model_request_count": phase.model_usage.model_request_count,
        "usage_observed": True, "per_role_gateway_request_counts": None, "transcripts": records}
