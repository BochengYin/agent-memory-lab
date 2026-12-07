"""Finite SymPy sequence roles with optional prior v2 lessons and success capture.

The two diagnostic roles reuse the old public role protocol under one lease.
Only the new wrapper permits a later, externally supervised read-only capture
on the reviewer's existing Claude session. This is a new workflow identity; it
does not inherit the old NONE workflow's qualification or quality observations.
"""
from dataclasses import replace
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


WORKFLOW_ID = "claude-low-sequence-review-v1"
RECEIPT_SCHEMA = "rsi-memory-v1.claude-sequence-review-receipt/v1"
CAPTURE_OBSERVATION_SCHEMA = "rsi-memory-v1.claude-sequence-capture-native/v1"
PROFILE_ID = "claude-sonnet5-low-sequence-v1"
IMAGE_ID = _review.IMAGE_ID
PARAMETERS = dict(_review.PARAMETERS)
BASE_SUFFIX = _review.BASE_SUFFIX
IMPLEMENTATION_SUFFIX = _review.IMPLEMENTATION_SUFFIX
REVIEW_SUFFIX = _review.REVIEW_SUFFIX
MAX_WORKFLOW_RECEIPT_BYTES = _review.MAX_WORKFLOW_RECEIPT_BYTES
MAX_NATIVE_INPUT_BYTES = _review.MAX_NATIVE_INPUT_BYTES
MAX_MEMORY_BODY_BYTES = 6000
MEMORY_PREFIX = ("\n\nPrior source experience follows. Verify its scope against this task before "
    "using it; preserve existing behavior.\n")
TASK_IDS = (
    "exp-18199", "exp-19487", "exp-21055", "rel-9384", "rel-17377",
    "rel-18212", "rel-19484", "rel-19558", "rel-21203", "rel-21309",
)


def _sha(value):
    return hashlib.sha256(value.encode()).hexdigest()


def _canonical(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), allow_nan=False).encode()).hexdigest()


_DEFINITION = {
    "schema": "rsi-memory-v1.claude-sequence-review-workflow/v1", "workflow_id": WORKFLOW_ID,
    "profile_id": PROFILE_ID, "image_content_id": IMAGE_ID, "native_client": None,
    "diagnostic_native_processes": 2, "fresh_diagnostic_child_sessions": 2,
    "diagnostic_seconds": 900, "idle_seconds": 800, "evaluation_seconds": 120,
    "formal_attempts": 1, "formal_evaluations_max": 1, "max_requests": 100, "max_concurrency": 4,
    "plan_effort": "high", "plan_effort_scope": "neutral enum; actual LOW3 requires gateway observation",
    "provider_model_from_actual_wire": "claude-sonnet-5", "provider_parameters_from_actual_wire": PARAMETERS,
    "hard_stage_caps_seconds": None, "host_processes": 0,
    "source_memory": "optional_prior_success_v2", "memory_max_cards": 2, "memory_max_body_bytes": MAX_MEMORY_BODY_BYTES,
    "memory_input": "existing_runtime_PromptAgent_once_before_unchanged_base_suffix_both_roles",
    "memory_prefix_sha256": _sha(MEMORY_PREFIX), "memory_prefix_bytes": len(MEMORY_PREFIX.encode()),
    "base_suffix_sha256": _sha(BASE_SUFFIX), "base_suffix_bytes": len(BASE_SUFFIX.encode()),
    "implementation_suffix_sha256": _sha(IMPLEMENTATION_SUFFIX), "implementation_suffix_bytes": len(IMPLEMENTATION_SUFFIX.encode()),
    "review_suffix_sha256": _sha(REVIEW_SUFFIX), "review_suffix_bytes": len(REVIEW_SUFFIX.encode()),
    "role_protocol_reused_unchanged_from": _review.WORKFLOW_ID,
    "capture_allowed": True, "capture_format": "transferable-lesson-v2", "capture_strategy": None,
    "capture_seconds": 90, "capture_plan_effort": "low", "capture_native_processes": 1,
    "capture_session": "resume_existing_review_session_after_success; outer_identity_returned",
    "capture_gate_scope": "exact_public_v2_prompt_and_one_continuation; success_readonly_LOW90_and_snapshot_proven_externally",
    "task_scenario_id": "swe-context-sympy-10", "task_ids": list(TASK_IDS),
    "qualification_scenario_id": "memory-probe-synthetic-v2",
    "qualification_task_ids": ["numeric-related-v1", "numeric-columns-v1"],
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


def baseline_descriptor():
    return {**_review.baseline_descriptor(), "schema": "rsi-memory-v1.claude-sequence-base/v1",
        "composition": "public_input+optional_runtime_memory_prefix_and_body+BASE_SUFFIX"}


def task_allowed(scenario_id, task_id):
    return (scenario_id == "swe-context-sympy-10" and type(task_id) is str and task_id in TASK_IDS
        or scenario_id == "memory-probe-synthetic-v2" and task_id in ("numeric-related-v1", "numeric-columns-v1"))


def _start_task_allowed(scenario_id, task_id):
    # The runtime projects each public task into its own memory-probe catalog.
    return any(task_allowed(raw, task_id) and scenario_id in (raw, "memory-probe-v1-" + raw + "-" + task_id)
        for raw in ("swe-context-sympy-10", "memory-probe-synthetic-v2"))


def validate_workflow_config(config):
    if type(config) is not dict:
        raise ValueError("workflow configuration must be an object")
    if "agent_workflow" not in config:
        return
    workflow_descriptor(config["agent_workflow"])
    limits = {"source_seconds": 900, "reader_seconds": 900, "idle_seconds": 800,
        "evaluation_seconds": 120, "source_attempts": 1}
    if (config.get("profile_id") != PROFILE_ID or config.get("native_client") is not None
            or any(key in config for key in ("native_client_solver_lock", "agent_policy", "none_prompt_rendering",
                "source_package", "task_environment", "capture_strategy", "workflow_context"))
            or config.get("capture_format", "transferable-lesson-v2") != "transferable-lesson-v2"
            or any(type(config.get(key)) is not int or config[key] != value for key, value in limits.items())
            or type(config.get("cells")) is not list or not 1 <= len(config["cells"]) <= 20):
        raise ValueError("sequence requires the marked LOW profile, one attempt and v2 capture")
    for row in config["cells"]:
        if (type(row) is not dict or row.get("role") not in ("source", "target", "calibration")
                or row.get("arm") not in ("none", "memory")
                or not task_allowed(row.get("scenario_id"), row.get("task_id"))
                or any(key in row for key in ("memory_control", "workflow_context"))):
            raise ValueError("sequence admits only the finite ten public tasks")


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
    from agent_memory_lab.experiment_orchestrator.memory_probe_claude_sequence_profile import is_claude_sequence_profile
    from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import TransferableLessonMemory
    from agent_memory_lab.experiment_orchestrator.memory_probe_protocol import ProbePlan, ProbeTask
    from agent_memory_lab.experiment_orchestrator.memory_probe_timing import ProbeReadTiming, ProbeTimingDelivery
    if type(wrapper) is not ClaudeSequenceWorkflowWrapper:
        raise ValueError("sequence execution requires its exact new wrapper")
    workflow_descriptor(wrapper.selection)
    _memory_contract(wrapper.memory_text, wrapper.selected_memory_ids, wrapper.memory_manifest_sha256)
    agent = agent_runtime.agent
    empty_delivery = delivery is None or (type(delivery) is ProbeTimingDelivery
        and delivery.spec.timing is ProbeReadTiming.TASK_START and delivery.spec.memory_text is None and delivery.prompt_suffix == "")
    if (type(task) is not ProbeTask or not task_allowed(task.scenario_id, task.coding_task_id)
            or type(plan) is not ProbePlan or plan.agent_id != "claude-code" or plan.reader_effort != "high"
            or native_client_id is not None or not is_claude_sequence_profile(runtime_profile)
            or type(agent) is not ClaudeCodeAgent or agent._executable != _review._NATIVE_PREFIX[0]
            or agent._model != "claude-sonnet-4-5" or agent._externally_sandboxed is not True
            or type(agent_runtime.image) is not TrustedContainerImageAdmission
            or agent_runtime.image.image_content_id != IMAGE_ID or agent_runtime.image.platform != "linux/arm64"
            or type(frozen_image) is not TrustedContainerImageAdmission or frozen_image.image_content_id == IMAGE_ID
            or public_solver_hint is not None or goal_control is not None or not empty_delivery
            or (plan.source_timeout_seconds, plan.reader_timeout_seconds, plan.evaluation_timeout_seconds,
                plan.source_max_attempts, diagnostic_idle_seconds) != (900, 900, 120, 1, 800)
            or (plan.capture_timeout_seconds, plan.writer_effort) != (90, "low")
            or type(source) is not bool or type(success_capture) is not bool or type(allow_source_memory) is not bool
            or wrapper.capture_enabled is not (source and success_capture) or wrapper.memory_text != memory_text):
        raise ValueError("sequence requires admitted LOW3, same parent900, optional prior v2 and isolated capture")
    if memory_text is None:
        if memory is not None:
            raise ValueError("no-hit/NONE must not claim an exposed memory anchor")
    elif (type(memory) is not TransferableLessonMemory
            or memory.source_task_id not in (TASK_IDS if task.scenario_id == "swe-context-sympy-10" else ("numeric-related-v1",))
            or memory.source_task_id == task.coding_task_id
            or memory.source_target_passed is not True or memory.source_regression_passed is not True
            or source and not allow_source_memory
            or wrapper.selected_memory_ids and memory.memory_id not in wrapper.selected_memory_ids):
        raise ValueError("sequence memory anchor must be a different successful prior v2 task")


def _capture_prompt():
    from agent_memory_lab.experiment_orchestrator.memory_probe_mechanism import CAPTURE_WORKSPACE_PATH
    from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import build_transferable_capture_prompt
    return build_transferable_capture_prompt(output_path=str(CAPTURE_WORKSPACE_PATH), source_outcome="first_try_success")


def claude_sequence_capture_native_observation(arguments, stdout):
    prefix = (*_review._NATIVE_PREFIX[:-1], "--resume")
    if (type(arguments) is not tuple or arguments[:-3] != prefix or arguments[-2] != "--"
            or not _review._uuid4(arguments[-3]) or arguments[-1] != _capture_prompt()):
        raise CodingAgentError("capture requires one exact v2 prompt on the existing review session")
    observed = _review.claude_review_native_observation((*_review._NATIVE_PREFIX, *arguments[-3:]), stdout)
    return {**observed, "schema": CAPTURE_OBSERVATION_SCHEMA, "first_session_id_flag": False, "resume": True,
        "scope": "continued_review_CLI_session_and_usage; success_readonly_LOW90_proven_externally"}


def claude_sequence_effective_capture_native_observation(arguments, stdout):
    if type(arguments) is not tuple or arguments[:-3] != (*_review.EFFECTIVE_NATIVE_PREFIX[:-1], "--resume"):
        raise CodingAgentError("capture effective argv differs from the trusted LOW/offline transform")
    return claude_sequence_capture_native_observation((*_review._NATIVE_PREFIX[:-1], "--resume", *arguments[-3:]), stdout)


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
        observed = claude_sequence_capture_native_observation(request.arguments, result.stdout)
        self.facts.update(transport_returned=True, exit_code=result.exit_code, claude_sequence_capture_native=observed)
        self.observe(self.facts)
        return result


class _SequenceControllerAgent(CodingAgent):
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
                or "\x00" in request.initial_input or not _start_task_allowed(request.scenario_id, request.coding_task_id)):
            raise CodingAgentError("sequence requires one of the ten exact public task sessions")
        self.started = True
        memory = self.wrapper.memory_text
        public = request.initial_input
        if memory is not None:
            suffix = MEMORY_PREFIX + memory
            if not public.endswith(suffix) or not public[:-len(suffix)] or suffix in public[:-len(suffix)]:
                raise CodingAgentError("sequence requires the existing runtime memory prompt exactly once")
            public = public[:-len(suffix)]
        baseline = request.initial_input + BASE_SUFFIX
        facts = {"schema": RECEIPT_SCHEMA, "workflow": workflow_descriptor(self.wrapper.selection),
            "run_id": request.benchmark_run_id, "scenario_id": request.scenario_id, "coding_task_id": request.coding_task_id,
            "task_position": request.task_position, "outer_session_id": str(uuid.uuid4()), "attempt_id": None,
            "original_input_sha256": _sha(request.initial_input), "original_input_bytes": len(request.initial_input.encode()),
            "public_input_sha256": _sha(public), "public_input_bytes": len(public.encode()),
            "baseline_input_sha256": _sha(baseline), "baseline_input_bytes": len(baseline.encode()),
            "review_input_precommitted": True, "proposer_output_forwarded": False, "formal_feedback_forwarded": False,
            "formal_phase_call_count": 0, "completed": False, "failed": False, "local_finalization_returned": False,
            "finalization_failed": False, "receipt_recording_failed": False, "per_role_gateway_request_counts": None,
            "semantic_check_execution": "unknown", "memory": self.wrapper.memory_metadata(),
            "capture": {"enabled": self.wrapper.capture_enabled, "phase_call_count": 0, "completed": False,
                "failed": False, "read_only_LOW90_success_gate": "external_supervisor_evidence_required"},
            "stages": [{"role": role, "typed_completed": False} for role in ("implementation", "review")]}
        def observe(index, key):
            def record(value):
                facts["stages"][index][key] = json.loads(json.dumps(value)); self.wrapper._record(facts)
            return record
        children = []
        for index, (role, suffix) in enumerate((("implementation", IMPLEMENTATION_SUFFIX), ("review", REVIEW_SUFFIX))):
            agent = _review._RoleAgent(self.delegate, request.initial_input, baseline, role, suffix, observe(index, "input_pairing"))
            children.append(self.composer(agent).start_coding_task_session(request))
        ids = [child.agent_session_id for child in children]
        if len(set(ids + [facts["outer_session_id"]])) != 3:
            raise CodingAgentError("sequence diagnostic sessions must be distinct")
        self.wrapper._record(facts)
        return _SequenceControllerSession(request, children, facts, self.wrapper, observe)


class _SequenceControllerSession(_review._ControllerSession):
    def run_agent_phase(self, request, transport):
        if not self.used:
            return super().run_agent_phase(request, transport)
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


class ClaudeSequenceWorkflowWrapper:
    workflow_id = WORKFLOW_ID
    _record = _review.ClaudeReviewWorkflowWrapper._record

    def __init__(self, selection, diagnostic_wrapper, *, receipt_path, memory_text=None,
            selected_memory_ids=(), memory_manifest_sha256=None, capture_enabled=False):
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
        return self.diagnostic_wrapper(_SequenceControllerAgent(agent, identity_composer, self))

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
    observed = _review.workflow_phase_projection(phase, attempt_id=attempt_id, outer_session_id=outer_session_id,
        position_session_id=position_session_id, coding_task_id=coding_task_id)
    return {**observed, "workflow_id": WORKFLOW_ID} if observed.get("status") == "observed" else observed
