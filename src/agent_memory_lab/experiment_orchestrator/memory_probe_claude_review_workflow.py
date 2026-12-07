"""Two fresh Claude roles under one existing, authoritative phase lease.

This controller never opens a lease, resets a grant, evaluates a candidate, or
passes an implementation transcript to the reviewer. Native usage observations
prove CLI interactions, not the semantic quality or execution of public checks.
"""
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import tempfile
import threading
import uuid

from agent_memory_lab.experiment_orchestrator.memory_probe_agent_policy import (
    CONTRACT_CONTRASTS_POLICY_SUFFIX, _CLAUDE_LOW_PY39_GUIDANCE,
)
from agent_memory_lab.implementations.agents.claude_code.agent import (
    ClaudeCodeAgent, _parse_claude_code_turn,
)
from agent_memory_lab.interfaces.coding_agent import CodingAgent, CodingTaskSession, CodingAgentError
from agent_memory_lab.interfaces.transport import AgentProcessTransport
from agent_memory_lab.models.agent import (
    AgentPhaseRequest, AgentPhaseResult, AgentPhaseTerminationReason, AgentProcessRequest,
    AgentProcessResult, CodingTaskSessionSummary, FinalizeCodingTaskSessionRequest,
    StartCodingTaskSessionRequest,
)


WORKFLOW_ID = "claude-low-implement-review-v1"
RECEIPT_SCHEMA = "rsi-memory-v1.claude-implement-review-receipt/v1"
NATIVE_OBSERVATION_SCHEMA = "rsi-memory-v1.claude-review-native/v1"
PROFILE_ID = "claude-sonnet5-low"
IMAGE_ID = "sha256:782cacda4d45d4ec3430a31fecc46bad31421e6a7c33d8439001eb67ef118a41"
PARAMETERS = {"effort": "low", "max_tokens": 32000, "thinking_type": "adaptive"}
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
MAX_NATIVE_INPUT_BYTES = 120000
MAX_NATIVE_OUTPUT_BYTES = 16 * 1024 * 1024
_NATIVE_PREFIX = ("/usr/local/bin/claude", "--print", "--output-format", "stream-json",
    "--verbose", "--include-hook-events", "--permission-mode", "bypassPermissions",
    "--dangerously-skip-permissions", "--model", "claude-sonnet-4-5", "--session-id")
_NATIVE_ENVIRONMENT = (("CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC", "1"), ("DISABLE_AUTOUPDATER", "1"))
# Exact production lease + pandas-offline transformations. The SDK invocation
# above and the executed invocation below are different, independently checked
# observations with the same UUID, public input and returned output.
EFFECTIVE_NATIVE_PREFIX = ("/usr/local/bin/claude", "--disallowedTools", "WebSearch,WebFetch",
    "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}', "--effort", "low",
    "--print", "--output-format", "stream-json", "--verbose", "--include-hook-events",
    "--permission-mode", "bypassPermissions", "--dangerously-skip-permissions",
    "--model", "claude-sonnet-5", "--session-id")


def _sha(value):
    return hashlib.sha256(value.encode()).hexdigest()


def _canonical(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()


_DEFINITION = {
    "schema": "rsi-memory-v1.claude-implement-review-workflow/v1", "workflow_id": WORKFLOW_ID,
    "native_processes": 2, "fresh_child_sessions": 2, "formal_attempts": 1, "formal_evaluations_max": 1,
    "native_client": None, "profile_id": PROFILE_ID, "image_content_id": IMAGE_ID,
    "provider_model_from_actual_wire": "claude-sonnet-5", "provider_parameters_from_actual_wire": PARAMETERS,
    "plan_effort": "high", "plan_effort_scope": "existing neutral enum; actual LOW requires gateway observation",
    "baseline_composition": "P+2LF+unchanged_GUIDANCE+unchanged_CONTRACT_both_roles",
    "base_suffix_sha256": _sha(BASE_SUFFIX), "base_suffix_bytes": len(BASE_SUFFIX.encode()),
    "guidance_sha256": _sha(GUIDANCE), "guidance_bytes": len(GUIDANCE.encode()),
    "contract_suffix_sha256": _sha(CONTRACT_SUFFIX), "contract_suffix_bytes": len(CONTRACT_SUFFIX.encode()),
    "implementation_suffix_sha256": _sha(IMPLEMENTATION_SUFFIX), "implementation_suffix_bytes": len(IMPLEMENTATION_SUFFIX.encode()),
    "review_suffix_sha256": _sha(REVIEW_SUFFIX), "review_suffix_bytes": len(REVIEW_SUFFIX.encode()),
    "implementation_planning_suggestion_seconds": 600, "hard_stage_caps_seconds": None,
    "diagnostic_seconds": 900, "idle_seconds": 800, "evaluation_seconds": 120,
    "max_requests": 100, "max_concurrency": 4, "source_memory": False, "host_processes": 0,
    "max_native_input_bytes": MAX_NATIVE_INPUT_BYTES, "max_receipt_bytes": MAX_WORKFLOW_RECEIPT_BYTES,
    "review_context": "fresh_first_session_id_no_resume; original_public_input_and_shared_workspace; no_implementation_transcript_or_formal_feedback",
    "per_role_interaction_evidence": "actual CLI assistant events, successful terminal turns and positive output usage; not per-role gateway request counts",
    "per_role_gateway_request_counts": "unknown", "provider_user_message_observation": "not_observed",
    "semantic_check_execution": "unknown", "review_correctness": "unknown",
    "process_output_limit_scope": "existing limit separately applies to each native process; no aggregate IO-budget claim",
}
WORKFLOW_SELECTION = {"workflow_id": WORKFLOW_ID, "sha256": _canonical(_DEFINITION)}


def workflow_selection():
    return dict(WORKFLOW_SELECTION)


def workflow_descriptor(selection):
    if type(selection) is not dict or selection != WORKFLOW_SELECTION:
        raise ValueError("unsupported finite Claude implement-review workflow")
    return {**json.loads(json.dumps(_DEFINITION)), "sha256": WORKFLOW_SELECTION["sha256"]}


def baseline_descriptor():
    return {"schema": "rsi-memory-v1.claude-review-base/v1", "composition": "P+BASE_SUFFIX",
        "base_suffix_sha256": _sha(BASE_SUFFIX), "base_suffix_bytes": len(BASE_SUFFIX.encode()),
        "guidance_sha256": _sha(GUIDANCE), "guidance_bytes": len(GUIDANCE.encode()),
        "contract_suffix_sha256": _sha(CONTRACT_SUFFIX), "contract_suffix_bytes": len(CONTRACT_SUFFIX.encode())}


def task_allowed(scenario_id, task_id):
    return ((scenario_id, task_id) == ("swe-context-sympy-10", "rel-19484")
        or (scenario_id, task_id) == ("memory-probe-synthetic-v2", "numeric-related-v1"))


def validate_workflow_config(config):
    if type(config) is not dict:
        raise ValueError("workflow configuration must be an object")
    if "agent_workflow" not in config:
        return
    workflow_descriptor(config["agent_workflow"])
    limits = ("source_seconds", "reader_seconds", "idle_seconds", "evaluation_seconds", "source_attempts")
    if (config.get("profile_id") != PROFILE_ID or config.get("native_client") is not None
            or any(k in config for k in ("native_client_solver_lock", "agent_policy", "none_prompt_rendering",
                "source_package", "task_environment", "capture_format", "capture_strategy", "workflow_context"))
            or config.get("source_trace", False) is not False
            or any(type(config.get(k)) is not int for k in limits)
            or tuple(config[k] for k in limits) != (900, 900, 800, 120, 2)
            or type(config.get("cells")) is not list or not 1 <= len(config["cells"]) <= 12):
        raise ValueError("Claude review requires generic LOW, fixed900, reader-only NONE")
    for row in config["cells"]:
        if (type(row) is not dict or row.get("role") not in ("calibration", "target")
                or row.get("arm") != "none" or not task_allowed(row.get("scenario_id"), row.get("task_id"))
                or any(k in row for k in ("memory", "memory_control", "workflow_context"))):
            raise ValueError("Claude review admits only the finite public/original NONE tasks")


def require_workflow_execution(wrapper, *, task, plan, runtime_profile, agent_runtime, frozen_image,
        native_client_id, source, memory, memory_text, success_capture, allow_source_memory,
        delivery, diagnostic_idle_seconds, public_solver_hint, goal_control):
    from agent_memory_lab.execution.container_image_admission import TrustedContainerImageAdmission
    from agent_memory_lab.experiment_orchestrator.memory_probe_agent_policy import _claude_low_runtime_profile
    from agent_memory_lab.experiment_orchestrator.memory_probe_claude_lessons import CLIENT_MARKER
    from agent_memory_lab.experiment_orchestrator.memory_probe_protocol import ProbePlan, ProbeTask
    from agent_memory_lab.experiment_orchestrator.memory_probe_timing import ProbeReadTiming, ProbeTimingDelivery
    if type(wrapper) is not ClaudeReviewWorkflowWrapper:
        raise ValueError("workflow execution requires its exact trusted wrapper")
    workflow_descriptor(wrapper.selection)
    agent = agent_runtime.agent
    if (type(task) is not ProbeTask or not task_allowed(task.scenario_id, task.coding_task_id)
            or type(plan) is not ProbePlan or plan.agent_id != "claude-code" or plan.reader_effort != "high"
            or native_client_id is not None or not _claude_low_runtime_profile(runtime_profile)
            or CLIENT_MARKER in runtime_profile.sidecar_program.server_source
            or type(agent) is not ClaudeCodeAgent or agent._executable != _NATIVE_PREFIX[0]
            or agent._model != "claude-sonnet-4-5" or agent._externally_sandboxed is not True
            or type(agent_runtime.image) is not TrustedContainerImageAdmission
            or agent_runtime.image.image_content_id != IMAGE_ID or agent_runtime.image.platform != "linux/arm64"
            or type(frozen_image) is not TrustedContainerImageAdmission or frozen_image.image_content_id == IMAGE_ID
            or public_solver_hint is not None or goal_control is not None
            or (plan.source_timeout_seconds, plan.reader_timeout_seconds, plan.evaluation_timeout_seconds,
                plan.source_max_attempts, diagnostic_idle_seconds) != (900, 900, 120, 2, 800)
            or (plan.capture_timeout_seconds, plan.writer_effort) != (90, "low")
            or source is not False or memory is not None or memory_text is not None
            or success_capture is not False or allow_source_memory is not False
            or type(delivery) is not ProbeTimingDelivery or delivery.spec.timing is not ProbeReadTiming.TASK_START
            or delivery.spec.memory_text is not None or delivery.prompt_suffix != ""):
        raise ValueError("workflow execution requires admitted generic Claude LOW and one fixed900 NONE phase")


def _uuid4(value):
    try:
        parsed = uuid.UUID(value)
        return type(value) is str and str(parsed) == value and parsed.version == 4
    except (ValueError, TypeError, AttributeError):
        return False


def _native_arguments(arguments, *, max_input_bytes=MAX_NATIVE_INPUT_BYTES):
    if type(max_input_bytes) is not int or max_input_bytes not in (120000, 128000):
        raise CodingAgentError("unsupported finite native input bound")
    if (type(arguments) is not tuple or arguments[:-3] != _NATIVE_PREFIX or arguments[-2] != "--"
            or not _uuid4(arguments[-3]) or type(arguments[-1]) is not str
            or "\x00" in arguments[-1]
            or not 0 < len(arguments[-1].encode()) <= max_input_bytes):
        raise CodingAgentError("review role requires one exact original Claude first-session invocation")
    return arguments[-3], arguments[-1]


def _unique_object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("duplicate native JSON field")
        value[key] = item
    return value


def claude_review_native_observation(arguments, stdout, *, max_input_bytes=MAX_NATIVE_INPUT_BYTES):
    """Bounded argv/completion UUID join and per-native CLI interaction counts.

    Text payloads and session UUIDs are discarded. Exact terminal replays use
    the existing driver's rule. CLI usage is not a gateway request ledger.
    """
    requested, text = _native_arguments(arguments, max_input_bytes=max_input_bytes)
    if type(stdout) is not str or not 0 < len(stdout.encode()) <= MAX_NATIVE_OUTPUT_BYTES:
        raise CodingAgentError("Claude review output exceeds its observation bound")
    lines = stdout.splitlines()
    if len(lines) > 20000 or any(len(line.encode()) > 1048576 for line in lines):
        raise CodingAgentError("Claude review event stream exceeds its observation bound")
    try:
        events = [json.loads(line, object_pairs_hook=_unique_object,
            parse_constant=lambda _: (_ for _ in ()).throw(ValueError("nonfinite native JSON"))) for line in lines]
        parsed = _parse_claude_code_turn(stdout)
        if parsed.session_id != requested or any(type(e) is not dict for e in events):
            raise ValueError("native completion identity differs")
        init = [e for e in events if e.get("type") == "system" and e.get("subtype") == "init"]
        results = [e for e in events if e.get("type") == "result"]
        assistants = [e for e in events if e.get("type") == "assistant"]
        errors = sum(e.get("type") == "error" for e in events)
        if (len(init) != 1 or init[0].get("session_id") != requested or not results
                or any(e != results[0] for e in results) or errors or not assistants):
            raise ValueError("native roles need one init, successful terminal and actual assistant interaction")
        terminal = results[0]; usage = terminal.get("usage")
        keys = ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
        if (type(usage) is not dict or any(type(usage.get(k)) is not int or usage[k] < 0 for k in keys)
                or usage["output_tokens"] <= 0):
            raise ValueError("native result needs actual positive output usage")
    except Exception as error:
        raise CodingAgentError("Claude review native interaction could not be proven") from error
    return {"schema": NATIVE_OBSERVATION_SCHEMA, "status": "observed",
        "scope": "native_cli_session_and_usage_not_provider_prompt_or_semantic_checks",
        "requested_session_sha256": _sha(requested), "completed_session_sha256": _sha(parsed.session_id),
        "first_session_id_flag": True, "resume": False, "input_sha256": _sha(text), "input_bytes": len(text.encode()),
        "stream_sha256": _sha(stdout), "stream_bytes": len(stdout.encode()), "init_count": 1,
        "result_count": 1, "raw_result_count": len(results), "exact_result_replay_count": len(results) - 1,
        "root_error_count": errors, "assistant_message_count": len(assistants), "result_success": True,
        "result_num_turns": parsed.model_turn_count, "result_input_tokens": usage["input_tokens"],
        "result_output_tokens": usage["output_tokens"], "result_cache_creation_input_tokens": usage["cache_creation_input_tokens"],
        "result_cache_read_input_tokens": usage["cache_read_input_tokens"], "tool_action_count": parsed.tool_action_count}


def claude_review_effective_native_observation(arguments, stdout):
    """Observe only the exact finite executed argv produced by the trusted lease."""
    if type(arguments) is not tuple or arguments[:-3] != EFFECTIVE_NATIVE_PREFIX:
        raise CodingAgentError("effective Claude review invocation differs from the trusted LOW/offline transformation")
    return claude_review_native_observation((*_NATIVE_PREFIX, *arguments[-3:]), stdout)


class _RoleAgent(CodingAgent):
    def __init__(self, delegate, original, baseline, role, suffix, observe, *, max_input_bytes=MAX_NATIVE_INPUT_BYTES):
        if type(max_input_bytes) is not int or max_input_bytes not in (120000, 128000):
            raise ValueError("unsupported finite role input bound")
        self.max_input_bytes = max_input_bytes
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
        if len(composed.encode()) > self.max_input_bytes:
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
        self.facts["claude_review_native"] = claude_review_native_observation(request.arguments, result.stdout)
        self.observe(self.facts)
        return result


class _ControllerAgent(CodingAgent):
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
                or "\x00" in request.initial_input):
            raise CodingAgentError("workflow requires one original public task session")
        self.started = True
        baseline = request.initial_input + BASE_SUFFIX
        facts = {"schema": RECEIPT_SCHEMA, "workflow": workflow_descriptor(self.wrapper.selection),
            "run_id": request.benchmark_run_id, "scenario_id": request.scenario_id, "coding_task_id": request.coding_task_id,
            "task_position": request.task_position, "outer_session_id": str(uuid.uuid4()), "attempt_id": None,
            "original_input_sha256": _sha(request.initial_input), "original_input_bytes": len(request.initial_input.encode()),
            "baseline_input_sha256": _sha(baseline), "baseline_input_bytes": len(baseline.encode()),
            "review_input_precommitted": True, "proposer_output_forwarded": False, "formal_feedback_forwarded": False,
            "formal_phase_call_count": 0, "completed": False, "failed": False, "local_finalization_returned": False,
            "finalization_failed": False, "receipt_recording_failed": False,
            "per_role_gateway_request_counts": None, "semantic_check_execution": "unknown",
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
            raise CodingAgentError("workflow logical sessions must all be fresh and distinct")
        self.wrapper._record(facts)
        return _ControllerSession(request, children, facts, self.wrapper, observe)


class _ControllerSession(CodingTaskSession):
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
                if transport.model_request_limit_exhausted:
                    raise CodingAgentError("workflow has no shared request capacity for the next role")
                observed = _StageTransport(transport, index + 1, self.observe(index, "native_process"))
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


class ClaudeReviewWorkflowWrapper:
    workflow_id = WORKFLOW_ID

    def __init__(self, selection, diagnostic_wrapper, *, receipt_path):
        workflow_descriptor(selection)
        if (not callable(diagnostic_wrapper) or not isinstance(receipt_path, Path) or not receipt_path.is_absolute()
                or receipt_path.exists() or any(p.is_symlink() for p in (receipt_path, *receipt_path.parents))):
            raise ValueError("workflow requires a fresh absolute non-symlink host receipt")
        self._selection, self.diagnostic_wrapper, self.receipt_path = dict(selection), diagnostic_wrapper, receipt_path
        self._lock, self._built = threading.Lock(), False

    @property
    def selection(self):
        return dict(self._selection)

    def __call__(self, agent):
        raise ValueError("Claude review requires explicit identity composition")

    def build(self, agent, identity_composer):
        if self._built or type(agent) is not ClaudeCodeAgent or not callable(identity_composer):
            raise ValueError("workflow builds exactly once around the original Claude driver")
        self._built = True
        return self.diagnostic_wrapper(_ControllerAgent(agent, identity_composer, self))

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
            or phase.model_usage.usage_observed is not True or not 2 <= phase.model_usage.model_request_count <= 100):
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
        if type(cap) is not int or cap != 100 or type(concurrency) is not int or concurrency != 4:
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
            raise ValueError("actual parent inference parameters differ from LOW")
        records = []
        for index, item in enumerate(phase.process_transcript):
            if (item.sequence_number != index + 1 or item.exit_code != 0 or item.working_directory != PurePosixPath(".")
                    or item.started_monotonic < phase.agent_started_monotonic or item.ended_monotonic > phase.agent_ended_monotonic
                    or item.error_kind is not None or item.output_evidence is None or not item.output_evidence.lifecycle_proven
                    or item.output_evidence.output_limit_exceeded or item.output_evidence.termination_requested
                    or any(stream.truncated or stream.observed_bytes != len(text.encode()) or stream.observed_sha256 != _sha(text)
                        for stream, text in ((item.output_evidence.stdout, item.stdout), (item.output_evidence.stderr, item.stderr)))):
                raise ValueError("native lifecycle differs")
            native = claude_review_effective_native_observation(item.arguments, item.stdout)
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
        "active_request_count_at_seal": 0, "gateway_active_request_count_at_seal": 0,
        "process_active_count_at_seal": 0, "model_active_request_count_at_seal": 0, "oauth_active_request_count_at_seal": 0,
        "agent_process_streams_drained": True, "model_gateway_streams_drained": True, "oauth_gateway_streams_drained": True,
        "raw_provider_output_persisted": False, "model_request_count": phase.model_usage.model_request_count,
        "usage_observed": True, "per_role_gateway_request_counts": None, "transcripts": records}
