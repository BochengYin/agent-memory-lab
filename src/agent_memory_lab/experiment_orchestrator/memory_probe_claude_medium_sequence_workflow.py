"""Finite MEDIUM multi-repository sequence roles with optional prior v2 lessons and success capture.

The two diagnostic roles reuse the old public role protocol under one lease.
Only the new wrapper permits a later, externally supervised read-only capture
on the reviewer's existing Claude session. This is a new workflow identity; it
does not inherit the old NONE workflow's qualification or quality observations.
"""
from dataclasses import replace
from agent_memory_lab.experiment_orchestrator.memory_probe_medium_sequence_limits import (MAX_PROVIDER_REQUESTS, CONCURRENCY, RATE_REQUESTS, RATE_WINDOW_SECONDS)
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import threading
import uuid

from agent_memory_lab.experiment_orchestrator import memory_probe_claude_review_workflow as _review
from agent_memory_lab.implementations.agents.claude_code.agent import ClaudeCodeAgent
from agent_memory_lab.interfaces.coding_agent import CodingAgent, CodingTaskSession, CodingAgentError
from agent_memory_lab.interfaces.transport import AgentProcessTransport
from agent_memory_lab.models.agent import (
    AgentPhaseRequest, AgentPhaseResult, AgentPhaseTerminationReason, AgentProcessRequest,
    AgentProcessResult, StartCodingTaskSessionRequest,
)


WORKFLOW_ID = "claude-medium-multirepo-sequence-v1"
RECEIPT_SCHEMA = "rsi-memory-v1.claude-medium-multirepo-sequence-receipt/v1"
CAPTURE_OBSERVATION_SCHEMA = "rsi-memory-v1.claude-medium-sequence-capture-native/v1"
PROFILE_ID = "claude-sonnet5-medium-multirepo-sequence-v1"
PARAMETERS = {"effort": "medium", "max_tokens": 32000, "thinking_type": "adaptive"}
NATIVE_OBSERVATION_SCHEMA = "rsi-memory-v1.claude-medium-sequence-native/v1"
EFFECTIVE_NATIVE_PREFIX = tuple("medium" if item == "low" else item for item in _review.EFFECTIVE_NATIVE_PREFIX)
_NATIVE_ENVIRONMENT = _review._NATIVE_ENVIRONMENT
def _native_arguments(arguments):
    return _review._native_arguments(arguments, max_input_bytes=MAX_NATIVE_INPUT_BYTES)
IMPLEMENTATION_SUFFIX = _review.IMPLEMENTATION_SUFFIX
REVIEW_SUFFIX = _review.REVIEW_SUFFIX
MAX_WORKFLOW_RECEIPT_BYTES = _review.MAX_WORKFLOW_RECEIPT_BYTES
MAX_NATIVE_INPUT_BYTES = 128000
MAX_MEMORY_BODY_BYTES = 6000
MEMORY_PREFIX = ("\n\nPrior source experience follows. Verify its scope against this task before "
    "using it; preserve existing behavior.\n")


def _validated_repo(spec):
    from tools.rsi_memory_study.multirepo_inventory import validate_repo_spec
    return validate_repo_spec(spec)


def _repo_base_suffix(spec):
    return "\n\n" + _validated_repo(spec).guidance + _review.CONTRACT_SUFFIX
def _sha(value):
    return hashlib.sha256(value.encode()).hexdigest()


def _canonical(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), allow_nan=False).encode()).hexdigest()


_DEFINITION = {
    "schema": "rsi-memory-v1.claude-medium-multirepo-sequence-workflow/v1", "workflow_id": WORKFLOW_ID,
    "profile_id": PROFILE_ID, "repository_binding": "exact_finite_RepoSpec; task_image_and_guidance_pinned_per_study", "native_client": None,
    "diagnostic_native_processes": 2, "fresh_diagnostic_child_sessions": 2,
    "diagnostic_seconds": 900, "idle_seconds": 800, "evaluation_seconds": 180,
    "formal_attempts": 1, "formal_evaluations_max": 1, "max_requests": MAX_PROVIDER_REQUESTS, "max_concurrency": CONCURRENCY,
    "rate_requests": RATE_REQUESTS, "rate_window_seconds": RATE_WINDOW_SECONDS,
    "plan_effort": "high", "plan_effort_scope": "neutral enum; actual MEDIUM3 requires gateway observation",
    "provider_model_from_actual_wire": "claude-sonnet-5", "provider_parameters_from_actual_wire": PARAMETERS,
    "hard_stage_caps_seconds": None, "host_processes": 0,
    "source_memory": "optional_prior_success_v2", "memory_max_cards": 2, "memory_max_body_bytes": MAX_MEMORY_BODY_BYTES,
    "memory_input": "existing_runtime_PromptAgent_once_before_unchanged_base_suffix_both_roles",
    "memory_prefix_sha256": _sha(MEMORY_PREFIX), "memory_prefix_bytes": len(MEMORY_PREFIX.encode()),
    "base_suffix_composition": "2LF+exact_repo_guidance+unchanged_CONTRACT",
    "contract_suffix_sha256": _sha(_review.CONTRACT_SUFFIX), "contract_suffix_bytes": len(_review.CONTRACT_SUFFIX.encode()),
    "implementation_suffix_sha256": _sha(IMPLEMENTATION_SUFFIX), "implementation_suffix_bytes": len(IMPLEMENTATION_SUFFIX.encode()),
    "review_suffix_sha256": _sha(REVIEW_SUFFIX), "review_suffix_bytes": len(REVIEW_SUFFIX.encode()),
    "role_protocol_reused_unchanged_from": _review.WORKFLOW_ID,
    "capture_allowed": True, "capture_format": "transferable-lesson-v2", "capture_strategy": None,
    "capture_seconds": 90, "capture_plan_effort": "low", "capture_actual_provider_effort": "medium", "capture_native_processes": 1,
    "capture_session": "resume_existing_review_session_after_success; outer_identity_returned",
    "capture_gate_scope": "exact_public_v2_prompt_and_one_continuation; success_readonly_MEDIUM90_and_snapshot_proven_externally",
    "formal_repo_ids": ["sympy", "sphinx", "pandas", "xarray"],
    "formal_repo_scope_extension": {"schema": "rsi-memory-v1.five-repo-scope-extension/v1",
        "repo_ids": ["pytest", "pylint", "scikit-learn", "matplotlib", "astropy"],
        "activation": "explicit raw manifest path and SHA256; exact public task/image pins; no default registration",
        "native_qualification_inherited": False,
        "environment_baseline_regression": "new-five baselineT assertionFAIL and goldT PASS; baseline/goldR independent pass-or-assertionFAIL with all cases executed, zero errors/skips; naturalT PASS and sameR as gold; dualPASS card/native-q gates unchanged",
        "pytest_cache_execution": "explicit pinned new-Pytest-only outer cache and header compatibility; child pytest configuration unchanged"},
    "qualification_repo_id": "qualification", "banks": "one_initially_empty_bank_per_repo_and_arm",
    "max_native_input_bytes": MAX_NATIVE_INPUT_BYTES, "max_receipt_bytes": MAX_WORKFLOW_RECEIPT_BYTES,
    "provider_user_message_observation": "not_observed", "model_application": "unknown",
    "semantic_check_execution": "unknown", "review_correctness": "unknown",
    "qualification_or_quality_inherited": False,
}
WORKFLOW_SELECTION = {"workflow_id": WORKFLOW_ID, "sha256": _canonical(_DEFINITION)}


def workflow_selection():
    return dict(WORKFLOW_SELECTION)


def workflow_descriptor(selection):
    if type(selection) is not dict or selection != WORKFLOW_SELECTION:
        raise ValueError("unsupported finite Claude sequence workflow")
    return {**json.loads(json.dumps(_DEFINITION)), "sha256": WORKFLOW_SELECTION["sha256"]}


def baseline_descriptor(repo_spec):
    spec = _validated_repo(repo_spec); suffix = _repo_base_suffix(spec)
    return {"schema": "rsi-memory-v1.claude-medium-multirepo-base/v1", "repo_spec": spec.metadata(),
        "composition": "public_input+optional_runtime_memory_prefix_and_body+2LF+repo_guidance+CONTRACT",
        "base_suffix_sha256": _sha(suffix), "base_suffix_bytes": len(suffix.encode()),
        "guidance_sha256": _sha(spec.guidance), "guidance_bytes": len(spec.guidance.encode()),
        "contract_suffix_sha256": _sha(_review.CONTRACT_SUFFIX), "contract_suffix_bytes": len(_review.CONTRACT_SUFFIX.encode())}


def task_allowed(scenario_id, task_id, repo_spec):
    spec = _validated_repo(repo_spec)
    return scenario_id == spec.scenario_id and type(task_id) is str and task_id in spec.task_ids


def _start_task_allowed(scenario_id, task_id, repo_spec):
    spec = _validated_repo(repo_spec)
    return task_id in spec.task_ids and scenario_id in (spec.scenario_id,
        "memory-probe-v1-" + spec.scenario_id + "-" + task_id)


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
    if (config.get("profile_id") != PROFILE_ID or config.get("native_client") is not None
            or any(key in config for key in ("native_client_solver_lock", "agent_policy", "none_prompt_rendering",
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
    elif (type(memory_text) is not str or not memory_text.strip() or "\x00" in memory_text
            or len(memory_text.encode()) > MAX_MEMORY_BODY_BYTES):
        raise ValueError("sequence memory must be an exact bounded v2 rendered body")


def require_workflow_execution(wrapper, *, task, plan, runtime_profile, agent_runtime, frozen_image,
        native_client_id, source, memory, memory_text, success_capture, allow_source_memory,
        delivery, diagnostic_idle_seconds, public_solver_hint, goal_control):
    from agent_memory_lab.execution.container_image_admission import TrustedContainerImageAdmission
    from agent_memory_lab.experiment_orchestrator.memory_probe_claude_medium_sequence_profile import is_claude_medium_sequence_profile
    from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import TransferableLessonMemory
    from agent_memory_lab.experiment_orchestrator.memory_probe_protocol import ProbePlan, ProbeTask
    from agent_memory_lab.experiment_orchestrator.memory_probe_timing import ProbeReadTiming, ProbeTimingDelivery
    if type(wrapper) is not ClaudeMediumSequenceWorkflowWrapper:
        raise ValueError("sequence execution requires its exact new wrapper")
    workflow_descriptor(wrapper.selection)
    _memory_contract(wrapper.memory_text, wrapper.selected_memory_ids, wrapper.memory_manifest_sha256)
    spec = _validated_repo(wrapper.repo_spec)
    agent = agent_runtime.agent
    empty_delivery = delivery is None or (type(delivery) is ProbeTimingDelivery
        and delivery.spec.timing is ProbeReadTiming.TASK_START and delivery.spec.memory_text is None and delivery.prompt_suffix == "")
    if (type(task) is not ProbeTask or not task_allowed(task.scenario_id, task.coding_task_id, spec)
            or type(plan) is not ProbePlan or plan.agent_id != "claude-code" or plan.reader_effort != "high"
            or native_client_id is not None or not is_claude_medium_sequence_profile(runtime_profile)
            or type(agent) is not ClaudeCodeAgent or agent._executable != _review._NATIVE_PREFIX[0]
            or agent._model != "claude-sonnet-4-5" or agent._externally_sandboxed is not True
            or type(agent_runtime.image) is not TrustedContainerImageAdmission
            or agent_runtime.image.image_content_id != spec.image_content_id or agent_runtime.image.platform != "linux/arm64"
            or type(frozen_image) is not TrustedContainerImageAdmission or frozen_image.image_content_id == spec.image_content_id
            or (public_solver_hint is not None and (spec.catalog_mode != "task-environment" or public_solver_hint != spec.guidance))
            or goal_control is not None or not empty_delivery
            or (plan.source_timeout_seconds, plan.reader_timeout_seconds, plan.evaluation_timeout_seconds,
                plan.source_max_attempts, diagnostic_idle_seconds) != (900, 900, 180, 1, 800)
            or (plan.capture_timeout_seconds, plan.writer_effort) != (90, "low")
            or type(source) is not bool or type(success_capture) is not bool or type(allow_source_memory) is not bool
            or source and plan.source_effort != "high"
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


def _capture_prompt():
    from agent_memory_lab.experiment_orchestrator.memory_probe_mechanism import CAPTURE_WORKSPACE_PATH
    from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import build_transferable_capture_prompt
    return build_transferable_capture_prompt(output_path=str(CAPTURE_WORKSPACE_PATH), source_outcome="first_try_success")


def claude_medium_sequence_native_observation(arguments, stdout):
    """Observe actual CLI session/usage only; SDK argv does not prove effort."""
    observed = _review.claude_review_native_observation(arguments, stdout, max_input_bytes=MAX_NATIVE_INPUT_BYTES)
    return {**observed, "schema": NATIVE_OBSERVATION_SCHEMA,
        "scope": "native_CLI_session_and_usage; actual_MEDIUM3_requires_separate_gateway_evidence"}


def claude_medium_sequence_effective_native_observation(arguments, stdout):
    if type(arguments) is not tuple or arguments[:-3] != EFFECTIVE_NATIVE_PREFIX:
        raise CodingAgentError("effective MEDIUM invocation differs from trusted offline policy")
    return claude_medium_sequence_native_observation((*_review._NATIVE_PREFIX, *arguments[-3:]), stdout)


def claude_medium_sequence_capture_native_observation(arguments, stdout):
    prefix = (*_review._NATIVE_PREFIX[:-1], "--resume")
    if (type(arguments) is not tuple or arguments[:-3] != prefix or arguments[-2] != "--"
            or not _review._uuid4(arguments[-3]) or arguments[-1] != _capture_prompt()):
        raise CodingAgentError("capture requires one exact v2 prompt on the existing review session")
    observed = claude_medium_sequence_native_observation((*_review._NATIVE_PREFIX, *arguments[-3:]), stdout)
    return {**observed, "schema": CAPTURE_OBSERVATION_SCHEMA, "first_session_id_flag": False, "resume": True,
        "scope": "continued_review_CLI_session_and_usage; success_readonly_MEDIUM90_proven_externally"}


def claude_medium_sequence_effective_capture_native_observation(arguments, stdout):
    if type(arguments) is not tuple or arguments[:-3] != (*EFFECTIVE_NATIVE_PREFIX[:-1], "--resume"):
        raise CodingAgentError("capture effective argv differs from the trusted MEDIUM/offline transform")
    return claude_medium_sequence_capture_native_observation((*_review._NATIVE_PREFIX[:-1], "--resume", *arguments[-3:]), stdout)


class _MediumStageTransport(AgentProcessTransport):
    def __init__(self, delegate, ordinal, observe):
        self.delegate, self.observe, self.calls = delegate, observe, 0
        self.facts = {"process_ordinal": ordinal, "transport_returned": False, "transport_failed": False}

    @property
    def model_request_limit_exhausted(self):
        return self.delegate.model_request_limit_exhausted

    def execute_agent_process(self, request):
        if (self.calls or type(request) is not AgentProcessRequest or request.environment != _NATIVE_ENVIRONMENT
                or request.working_directory != PurePosixPath(".")):
            raise CodingAgentError("workflow role admits one original Claude process and environment")
        _native_arguments(request.arguments)
        self.calls = 1
        self.facts.update(input_sha256=_sha(request.arguments[-1]), input_bytes=len(request.arguments[-1].encode()))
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
            raise CodingAgentError("workflow native role did not exit successfully")
        self.facts["claude_review_native"] = claude_medium_sequence_native_observation(request.arguments, result.stdout)
        self.observe(self.facts)
        return result



def _run_diagnostic(self, request, transport):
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
            observed = _MediumStageTransport(transport, index + 1, self.observe(index, "native_process"))
            result = child.run_agent_phase(request, observed)
            native = observed.facts.get("claude_review_native", {})
            session = native.get("completed_session_sha256")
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



class _CaptureTransport(AgentProcessTransport):
    def __init__(self, delegate, expected_session_sha256, expected_input, observe):
        self.delegate, self.expected_session_sha256, self.expected_input = delegate, expected_session_sha256, expected_input
        self.observe, self.calls = observe, 0
        self.facts = {"process_ordinal": 1, "transport_returned": False, "transport_failed": False}

    @property
    def model_request_limit_exhausted(self):
        return self.delegate.model_request_limit_exhausted

    def execute_agent_process(self, request):
        if (self.calls or type(request) is not AgentProcessRequest or request.environment != _review._NATIVE_ENVIRONMENT
                or type(request.arguments) is not tuple or len(request.arguments) < 3
                or request.working_directory != PurePosixPath(".") or request.arguments[-1] != self.expected_input
                or _sha(request.arguments[-3]) != self.expected_session_sha256):
            raise CodingAgentError("capture must retain the exact review session and public v2 input")
        prefix = (*_review._NATIVE_PREFIX[:-1], "--resume")
        if request.arguments[:-3] != prefix:
            raise CodingAgentError("capture cannot start a fresh native session")
        self.calls = 1
        self.facts.update(input_sha256=_sha(self.expected_input), input_bytes=len(self.expected_input.encode()))
        self.observe(self.facts)
        try:
            result = self.delegate.execute_agent_process(request)
        except BaseException:
            self.facts["transport_failed"] = True; self.observe(self.facts); raise
        if type(result) is not AgentProcessResult or result.exit_code != 0:
            raise CodingAgentError("capture native did not return a successful typed process")
        observed = claude_medium_sequence_capture_native_observation(request.arguments, result.stdout)
        self.facts.update(transport_returned=True, exit_code=result.exit_code, claude_medium_sequence_capture_native=observed)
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
            "task_position": request.task_position, "repo_spec": self.wrapper.repo_spec.metadata(), "outer_session_id": str(uuid.uuid4()), "attempt_id": None,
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
            agent = _review._RoleAgent(self.delegate, request.initial_input, baseline, role, suffix, observe(index, "input_pairing"),
                max_input_bytes=MAX_NATIVE_INPUT_BYTES)
            children.append(self.composer(agent).start_coding_task_session(request))
        ids = [child.agent_session_id for child in children]
        if len(set(ids + [facts["outer_session_id"]])) != 3:
            raise CodingAgentError("sequence diagnostic sessions must be distinct")
        self.wrapper._record(facts)
        return _MediumSequenceControllerSession(request, children, facts, self.wrapper, observe)


class _MediumSequenceControllerSession(_review._ControllerSession):
    _run_diagnostic = _run_diagnostic

    def run_agent_phase(self, request, transport):
        if not self.used:
            return self._run_diagnostic(request, transport)
        capture = self.facts["capture"]
        if (not self.wrapper.capture_enabled or self.final_summary is not None or self.facts.get("completed") is not True
                or self.facts.get("failed") is not False or capture["phase_call_count"] != 0
                or type(request) is not AgentPhaseRequest or request.attempt_id != self.start.benchmark_run_id + "-capture"
                or request.public_feedback is not None or request.input_text != _capture_prompt()
                or (request.attempt_policy.agent_phase_timeout_seconds, request.attempt_policy.max_attempts_per_coding_task) != (900, 1)
                or type(self.children[1]) is not _review._RoleSession or transport.model_request_limit_exhausted):
            raise CodingAgentError("sequence continuation admits exactly one bounded default-v2 success capture")
        capture.update(phase_call_count=1, capture_id=request.attempt_id, input_sha256=_sha(request.input_text),
            input_bytes=len(request.input_text.encode()), review_child_session_id=self.children[1].agent_session_id)
        self.wrapper._record(self.facts)
        def observe(value):
            capture["native_process"] = json.loads(json.dumps(value)); self.wrapper._record(self.facts)
        expected = self.facts["stages"][1]["native_process"]["claude_review_native"]["completed_session_sha256"]
        observed = _CaptureTransport(transport, expected, request.input_text, observe)
        try:
            result = self.children[1].child.run_agent_phase(request, observed)
            if (type(result) is not AgentPhaseResult or result.agent_session_id != self.children[1].agent_session_id
                    or result.attempt_id != request.attempt_id or result.termination_reason is not AgentPhaseTerminationReason.COMPLETED
                    or observed.calls != 1 or observed.facts.get("transport_returned") is not True):
                raise CodingAgentError("continued capture did not complete with exact typed identity")
            capture["completed"] = True; self.wrapper._record(self.facts)
            return replace(result, agent_session_id=self.agent_session_id)
        except BaseException:
            capture["failed"] = True; self.wrapper._record(self.facts); raise


class ClaudeMediumSequenceWorkflowWrapper:
    workflow_id = WORKFLOW_ID
    _record = _review.ClaudeReviewWorkflowWrapper._record

    def __init__(self, selection, diagnostic_wrapper, *, receipt_path, repo_spec, memory_text=None,
            selected_memory_ids=(), memory_manifest_sha256=None, capture_enabled=False):
        self._repo_spec = _validated_repo(repo_spec)
        workflow_descriptor(selection); _memory_contract(memory_text, selected_memory_ids, memory_manifest_sha256)
        if (not callable(diagnostic_wrapper) or not isinstance(receipt_path, Path) or not receipt_path.is_absolute()
                or receipt_path.exists() or any(p.is_symlink() for p in (receipt_path, *receipt_path.parents))
                or type(capture_enabled) is not bool):
            raise ValueError("sequence requires a fresh host receipt and exact capture flag")
        self._selection, self.diagnostic_wrapper, self.receipt_path = dict(selection), diagnostic_wrapper, receipt_path
        self._memory_text, self._selected_memory_ids = memory_text, selected_memory_ids
        self._memory_manifest_sha256, self._capture_enabled = memory_manifest_sha256, capture_enabled
        self._lock, self._built = threading.Lock(), False

    @property
    def selection(self):
        return dict(self._selection)

    @property
    def repo_spec(self):
        return self._repo_spec

    @property
    def memory_text(self):
        return self._memory_text

    @property
    def selected_memory_ids(self):
        return self._selected_memory_ids

    @property
    def memory_manifest_sha256(self):
        return self._memory_manifest_sha256

    @property
    def capture_enabled(self):
        return self._capture_enabled

    def __call__(self, agent):
        raise ValueError("sequence requires explicit identity composition")

    def memory_metadata(self):
        body = self.memory_text
        return {"body_sha256": _sha(body) if body is not None else None, "body_bytes": len(body.encode()) if body is not None else 0,
            "native_argument_inclusion": body is not None, "selected_memory_ids": list(self.selected_memory_ids),
            "manifest_sha256": self.memory_manifest_sha256, "max_cards": 2,
            "source_admission": "external_runner_required", "provider_user_message_observation": "not_observed",
            "model_application": "unknown"}

    def build(self, agent, identity_composer):
        if self._built or type(agent) is not ClaudeCodeAgent or not callable(identity_composer):
            raise ValueError("sequence builds exactly once around the original Claude driver")
        self._built = True
        return self.diagnostic_wrapper(_MediumSequenceControllerAgent(agent, identity_composer, self))

    def metadata(self):
        value = {"configured": workflow_descriptor(self.selection), "receipt_path": str(self.receipt_path), "application_status": "not_observed"}
        try:
            if self.receipt_path.is_symlink() or any(p.is_symlink() for p in self.receipt_path.parents):
                raise ValueError("sequence receipt traverses a symlink")
            raw = self.receipt_path.read_bytes()
            if len(raw) > MAX_WORKFLOW_RECEIPT_BYTES:
                raise ValueError("sequence receipt exceeds its fixed bound")
            receipt = json.loads(raw)
            if type(receipt) is not dict or receipt.get("schema") != RECEIPT_SCHEMA or receipt.get("workflow") != value["configured"]:
                raise ValueError("sequence receipt identity differs")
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
            or close.provider is not AgentProvider.CLAUDE_CODE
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
        if (wire.provider is not AgentProvider.CLAUDE_CODE
                or runtime.requested_model_id != "claude-sonnet-5" or runtime.resolved_model_id != "claude-sonnet-5"
                or len(parameters) != 3 or {p.name: p.value for p in parameters} != PARAMETERS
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
            native = claude_medium_sequence_effective_native_observation(item.arguments, item.stdout)
            records.append({"sequence_number": item.sequence_number, "exit_code": item.exit_code,
                "input_sha256": native["input_sha256"], "input_bytes": native["input_bytes"],
                "stdout_sha256": native["stream_sha256"], "stdout_bytes": native["stream_bytes"],
                "started_monotonic": item.started_monotonic, "ended_monotonic": item.ended_monotonic,
                "remaining_parent_seconds_at_start": phase.agent_deadline_monotonic - item.started_monotonic,
                "lifecycle_proven": True, "claude_review_native": native})
        if (records[0]["ended_monotonic"] > records[1]["started_monotonic"]
                or records[0]["claude_review_native"]["completed_session_sha256"] == records[1]["claude_review_native"]["completed_session_sha256"]):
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
