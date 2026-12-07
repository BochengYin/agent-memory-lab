"""Finite two-native-child workflow with host-executed public challenges.

One outer phase owns both native processes and both host batches. The host
results are explicit public execution observations, never formal evaluation
feedback or an oracle that every mutated call must satisfy.
"""
from dataclasses import replace
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import threading
import uuid

from agent_memory_lab.experiment_orchestrator.memory_probe_agent_policy import (
    CONTRACT_CONTRASTS_POLICY_SELECTION, CONTRACT_CONTRASTS_POLICY_SUFFIX,
    NONE_RENDERING_SELECTION, _CLAUDE_LOW_PY39_GUIDANCE,
)
from agent_memory_lab.experiment_orchestrator.memory_probe_codex_test_first_workflow import (
    _native_completion, _NATIVE_PREFIX,
)
from agent_memory_lab.execution.test_first_host_witness import (
    TestFirstHostWitness, test_first_host_witness_spec,
)
from agent_memory_lab.interfaces.coding_agent import CodingAgent, CodingTaskSession, CodingAgentError
from agent_memory_lab.interfaces.transport import AgentProcessTransport
from agent_memory_lab.models.agent import (
    AgentPhaseRequest, AgentPhaseResult, AgentPhaseTerminationReason, AgentProcessRequest,
    AgentProcessResult, CodingTaskSessionSummary, FinalizeCodingTaskSessionRequest,
    StartCodingTaskSessionRequest,
)

WORKFLOW_ID = "codex-public-checker-challenges-v1"
RECEIPT_SCHEMA = "rsi-memory-v1.codex-public-checker-challenges-workflow-receipt/v1"
CLIENT_ID = "codex01591-none-v1"
PROFILE_ID = "codex-sol61-medium-cli01591"
IMAGE_ID = "sha256:77a8902d8bcb2264a9b02a4b408eabc3bc9d02b53bf3eb65f5eb93fa29537858"
PARAMETERS = {"parallel_tool_calls": False, "reasoning_context": "all_turns", "reasoning_effort": "medium", "verbosity": "low"}
GUIDANCE = _CLAUDE_LOW_PY39_GUIDANCE
BASE_SUFFIX = "\n\n" + GUIDANCE + CONTRACT_CONTRASTS_POLICY_SUFFIX
CHECKER_PATH = "/workspace/.aml-public-contract-checker.py"
MAX_HOST_REPORT_BYTES = 65536
MAX_NATIVE_INPUT_BYTES = 120000
MAX_WORKFLOW_RECEIPT_BYTES = 1048576
HOST_CONTEXT_PREFIX = "\n\n[Host executed public checks: v1]\n"
HOST_CONTEXT_SUFFIX = "\n[/Host executed public checks: v1]"
AUTHOR_TEXT = (
    "Act as a public-contract checker author before implementation. Inspect the unchanged public source, public tests, "
    "repository guidance and original public request. Write one compact deterministic Python 3.9 checker at " + CHECKER_PATH + ". "
    "Preserve every existing repository file and public test; write no other files except ordinary ignored caches. "
    "Use genuine assertions and independently justified expected behavior, with brief public-contract rows or reasons "
    "inside the checker. Cover the requested behavior and an applicable contrasting, boundary or preservation case. "
    "Use direct plain Python assert statements executed from the script's top level; if assertions are in helper "
    "functions, call those helpers from the top level. Do not use unittest.main, pytest.main, sys.exit, raise "
    "SystemExit, test discovery or test-runner wrappers. Do not catch or translate assertion failures into exit codes. "
    "A violated contract must escape as an uncaught AssertionError on the baseline; after a correct repair, the same "
    "script must finish normally without SystemExit. "
    "Do not derive or bless expected values from system-under-test outputs, copy production branches as an oracle, "
    "force an unconditional failure, or use syntax/import/dependency errors as evidence of a defect. "
    "If a public API legitimately accepts keyword arguments, express at least one justified call using explicit named "
    "arguments so the host can examine deterministic single-keyword-omission challenges. Do not invent unsupported "
    "parameters or deliberately make a call invalid to generate challenges. The host will execute the unchanged checker "
    "and at most eight such variants on the original source. Omission can change valid semantics: variants are questions "
    "to judge from the public contract, not requirements to make every variant pass. If a meaningful failing checker or "
    "an applicable keyword call is unavailable, report that honestly. Leave implementation to a fresh session. "
    "Do not inspect private/reference assets or formal evaluation feedback. Both sessions and host checks share one "
    "900-second deadline and the existing total request limits."
)
IMPLEMENTER_TEXT = (
    "Implement from the original public request and repository guidance. Inspect the source and the frozen public checker "
    "at " + CHECKER_PATH + ". The host observations below are real public-check executions, not formal evaluation feedback. "
    "Independently assess each challenge's applicability from the public contract: deleting a keyword can legitimately "
    "change meaning, and an inherited assertion is only a hypothesis for a variant. Do not change correct behavior merely "
    "to make all variants pass. Explain unresolved or inapplicable challenges accurately. Repair only publicly supported "
    "production defects and preserve every original public test and the checker's exact bytes and mode. Do not weaken, "
    "replace, remove or bypass the checker. Run compact public checks where useful; the host will independently rerun "
    "the same original and generated checks on the final source. The original checker should pass, but neither its result "
    "nor any variant substitutes for the specification. Inspect the final diff and report uncertainty honestly. "
    "Use only the remaining shared 900-second phase budget and request allowance; do not seek private/reference data "
    "or formal evaluator feedback."
)
AUTHOR_SUFFIX = "\n\n[Public checker author: v1]\n" + AUTHOR_TEXT + "\n[/Public checker author: v1]"
IMPLEMENTER_SUFFIX = "\n\n[Public checker implementer: v1]\n" + IMPLEMENTER_TEXT + "\n[/Public checker implementer: v1]"


def _sha(value):
    return hashlib.sha256(value.encode()).hexdigest()


def _canonical(value):
    return _sha(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False))


def _hex(value):
    return type(value) is str and re.fullmatch("[a-f0-9]{64}", value) is not None


def baseline_descriptor():
    return {"schema": "rsi-memory-v1.codex-public-checker-base/v1", "composition": "P+twoLF+G+contract",
        "guidance_sha256": _sha(GUIDANCE), "guidance_bytes": len(GUIDANCE.encode()),
        "contract_suffix_sha256": _sha(CONTRACT_CONTRASTS_POLICY_SUFFIX),
        "contract_suffix_bytes": len(CONTRACT_CONTRASTS_POLICY_SUFFIX.encode()),
        "base_suffix_sha256": _sha(BASE_SUFFIX), "base_suffix_bytes": len(BASE_SUFFIX.encode()),
        "policy": dict(CONTRACT_CONTRASTS_POLICY_SELECTION), "none_rendering": dict(NONE_RENDERING_SELECTION),
        "legacy_experience_frame_count": 0}


def _definition():
    from agent_memory_lab.execution.public_checker_challenges import PUBLIC_CHECKER_CHALLENGE_SPEC_SHA256
    return {"schema": "rsi-memory-v1.codex-public-checker-challenges-workflow/v1", "workflow_id": WORKFLOW_ID,
        "client_id": CLIENT_ID, "profile_id": PROFILE_ID, "image_content_id": IMAGE_ID,
        "provider_model_from_actual_wire": "gpt-6.1-sol", "provider_effort_from_actual_wire": "medium",
        "native_processes": 2, "fresh_child_sessions": 2, "host_batches": 2,
        "host_batch_processes": 2, "max_generated_variants": 8, "max_sandbox_check_processes": 18,
        "formal_attempts": 1, "formal_evaluations_max": 1,
        "stage_roles": ["test_author", "implementation"], "baseline": baseline_descriptor(),
        "author_suffix_sha256": _sha(AUTHOR_SUFFIX), "author_suffix_bytes": len(AUTHOR_SUFFIX.encode()),
        "implementation_suffix_sha256": _sha(IMPLEMENTER_SUFFIX), "implementation_suffix_bytes": len(IMPLEMENTER_SUFFIX.encode()),
        "host_context_prefix_sha256": _sha(HOST_CONTEXT_PREFIX), "host_context_suffix_sha256": _sha(HOST_CONTEXT_SUFFIX),
        "max_host_report_bytes": MAX_HOST_REPORT_BYTES, "max_native_input_bytes": MAX_NATIVE_INPUT_BYTES,
        "max_workflow_receipt_bytes": MAX_WORKFLOW_RECEIPT_BYTES,
        "host_challenge_spec_sha256": PUBLIC_CHECKER_CHALLENGE_SPEC_SHA256,
        "host_witness_spec": test_first_host_witness_spec(),
        "diagnostic_seconds": 900, "idle_seconds": 800, "evaluation_seconds": 120,
        "max_requests": 100, "max_concurrency": 4, "source_memory": False,
        "host_feedback": "bounded_actual_public_execution_results_not_formal_feedback_or_oracle",
        "stage_order": ["native_author", "host_baseline", "native_implementation", "host_final"],
        "mechanism_eligibility": "original_baseline_assertion_failure; original_final_pass; keyword_variant_at_least1; frozen_checker_and_registered_test_paths_unchanged",
        "public_test_preservation_scope": "registered test/tests directories and test_*.py/*_test.py policy; not all possible test locations",
        "formal_quality_even_if_mechanism_ineligible": True,
        "author_runtime_read_only_proven": False, "oracle_semantic_validity": "unknown",
        "process_output_limit_scope": "existing per-process limit; no all-resource parity with single-process NONE",
        "development_contamination": "generic omitted-keyword mechanism motivated by disclosed development diagnosis; not independent held-out evidence"}


def workflow_selection():
    return {"workflow_id": WORKFLOW_ID, "sha256": _canonical(_definition())}


WORKFLOW_SELECTION = workflow_selection()


def workflow_descriptor(selection):
    if type(selection) is not dict or set(selection) != {"workflow_id", "sha256"} or selection != workflow_selection():
        raise ValueError("one exact finite public-checker challenges workflow required")
    return {**_definition(), "sha256": selection["sha256"]}


def task_allowed(scenario_id, task_id):
    return ((scenario_id, task_id) == ("swe-context-sympy-10", "rel-19484")
            or scenario_id == "memory-probe-synthetic-v2" and type(task_id) is str
            and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,100}", task_id) is not None)


def validate_workflow_config(config):
    if "agent_workflow" not in config:
        return
    workflow_descriptor(config["agent_workflow"])
    fields = ("source_seconds", "reader_seconds", "idle_seconds", "evaluation_seconds", "source_attempts")
    if (config.get("profile_id") != PROFILE_ID or config.get("native_client") != CLIENT_ID
            or type(config.get("native_client_solver_lock")) is not dict
            or any(k in config for k in ("agent_policy", "none_prompt_rendering", "source_package", "task_environment", "capture_format"))
            or config.get("source_trace", False) is not False
            or any(type(config.get(k)) is not int for k in fields)
            or tuple(config[k] for k in fields) != (900, 900, 800, 120, 2)
            or type(config.get("cells")) is not list or not 1 <= len(config["cells"]) <= 12
            or any(type(q) is not dict or q.get("role") not in ("calibration", "target") or q.get("arm") != "none"
                or any(type(q.get(k)) is not str or not q[k] for k in ("scenario_id", "task_id"))
                or not task_allowed(q.get("scenario_id"), q.get("task_id"))
                or any(k in q for k in ("memory", "memory_control")) for q in config["cells"])):
        raise ValueError("public challenges require separately admitted fixed900 MED NONE workflow")


def require_workflow_execution(wrapper, *, task, plan, runtime_profile, agent_runtime, frozen_image,
        native_client_id, source, memory, memory_text, success_capture, allow_source_memory,
        delivery, diagnostic_idle_seconds, public_solver_hint, goal_control):
    from agent_memory_lab.execution.container_image_admission import TrustedContainerImageAdmission
    from agent_memory_lab.experiment_orchestrator.memory_probe_protocol import ProbeTask
    from agent_memory_lab.experiment_orchestrator.memory_probe_timing import ProbeReadTiming, ProbeTimingDelivery
    from agent_memory_lab.experiment_orchestrator.pandas_probe_policy import sol61_medium_profile
    from agent_memory_lab.implementations.agents.codex.agent import CodexCodingAgent
    if type(wrapper) is not CodexPublicCheckerChallengesWorkflowWrapper:
        raise ValueError("exact public challenges wrapper required")
    workflow_descriptor(wrapper.selection)
    if (type(task) is not ProbeTask or not task_allowed(task.scenario_id, task.coding_task_id)
            or plan.agent_id != "codex" or plan.reader_effort != "medium"
            or native_client_id != CLIENT_ID or not sol61_medium_profile(runtime_profile)
            or runtime_profile.sidecar_program.server_source.count("// aml-codex01591-none-v1\n") != 1
            or {p.name: p.value for p in runtime_profile.model_runtime.model_request_parameters} != PARAMETERS
            or len(runtime_profile.model_runtime.model_request_parameters) != 4
            or type(runtime_profile.attempt_gateway_policy.model.max_provider_requests_per_attempt) is not int
            or runtime_profile.attempt_gateway_policy.model.max_provider_requests_per_attempt != 100
            or type(runtime_profile.attempt_gateway_policy.model.max_concurrent_provider_requests) is not int
            or runtime_profile.attempt_gateway_policy.model.max_concurrent_provider_requests != 4
            or type(agent_runtime.agent) is not CodexCodingAgent
            or type(agent_runtime.image) is not TrustedContainerImageAdmission
            or agent_runtime.image.image_content_id != IMAGE_ID or agent_runtime.image.platform != "linux/arm64"
            or type(frozen_image) is not TrustedContainerImageAdmission or frozen_image.image_content_id == IMAGE_ID
            or public_solver_hint is not None or goal_control is not None
            or (plan.source_timeout_seconds, plan.reader_timeout_seconds, plan.evaluation_timeout_seconds,
                plan.source_max_attempts, diagnostic_idle_seconds) != (900, 900, 120, 2, 800)
            or source is not False or memory is not None or memory_text is not None
            or success_capture is not False or allow_source_memory is not False
            or type(delivery) is not ProbeTimingDelivery or delivery.spec.timing is not ProbeReadTiming.TASK_START
            or delivery.spec.memory_text is not None or delivery.prompt_suffix != ""):
        raise ValueError("public challenges must retain admitted MED client/image, NONE and one shared900 phase")


class _NativeTransport(AgentProcessTransport):
    def __init__(self, delegate, ordinal, observe):
        self.delegate, self.ordinal, self.observe, self.calls = delegate, ordinal, observe, 0
        self.facts = {"process_ordinal": ordinal, "transport_returned": False}

    @property
    def model_request_limit_exhausted(self):
        return self.delegate.model_request_limit_exhausted

    def execute_agent_process(self, request):
        if (self.calls or type(request) is not AgentProcessRequest or request.arguments[:-2] != _NATIVE_PREFIX
                or request.arguments[-2] != "--" or request.environment != () or request.working_directory != PurePosixPath(".")):
            raise CodingAgentError("challenge child requires one original first-exec native process")
        self.calls = 1
        self.facts.update(input_sha256=_sha(request.arguments[-1]), input_bytes=len(request.arguments[-1].encode()))
        self.observe(self.facts)
        try:
            result = self.delegate.execute_agent_process(request)
        except BaseException:
            self.facts["transport_failed"] = True; self.observe(self.facts); raise
        if type(result) is not AgentProcessResult:
            self.facts["untyped_result"] = True; self.observe(self.facts)
            raise CodingAgentError("challenge child native result was untyped")
        self.facts.update(transport_returned=True, exit_code=result.exit_code)
        try:
            self.facts.update(_native_completion(result.stdout))
        except BaseException:
            self.facts["native_observation_failed"] = True; self.observe(self.facts); raise
        self.observe(self.facts)
        return result


class _ControllerAgent(CodingAgent):
    def __init__(self, delegate, wrapper):
        self.delegate, self.wrapper, self.started = delegate, wrapper, False

    @property
    def capabilities(self):
        return self.delegate.capabilities

    @property
    def setup_renderer(self):
        return self.delegate.setup_renderer

    def start_coding_task_session(self, request):
        if self.started or type(request) is not StartCodingTaskSessionRequest or not request.initial_input:
            raise CodingAgentError("public challenges require one original typed task start")
        self.started = True
        return _ControllerSession(self.delegate, self.wrapper, request)


class _ControllerSession(CodingTaskSession):
    def __init__(self, delegate, wrapper, start):
        self.delegate, self.wrapper, self.start = delegate, wrapper, start
        self.baseline = wrapper.compose_baseline(start)
        self.facts = {"schema": wrapper.receipt_schema, "workflow": wrapper.describe_selection(wrapper.selection),
            "run_id": start.benchmark_run_id, "scenario_id": start.scenario_id, "coding_task_id": start.coding_task_id,
            "task_position": start.task_position, "outer_session_id": str(uuid.uuid4()), "attempt_id": None,
            "original_input_sha256": _sha(start.initial_input), "original_input_bytes": len(start.initial_input.encode()),
            "baseline_input_sha256": _sha(self.baseline), "baseline_input_bytes": len(self.baseline.encode()),
            "baseline_descriptor": baseline_descriptor(), "formal_phase_call_count": 0,
            "stages": [{"role": "test_author"}, {"role": "implementation"}], "host_endpoints": [], "host_batches": [],
            "baseline_host_context": None, "author_output_forwarded": False, "formal_feedback_forwarded": False,
            "host_public_results_forwarded": False, "completed": False, "mechanism_eligible": False,
            "eligibility_reasons": ["not_completed"], "local_finalization_returned": False,
            "author_runtime_read_only_proven": False, "oracle_semantic_validity": "unknown"}
        extra = wrapper.initial_receipt_facts(start, self.baseline)
        if type(extra) is not dict or set(extra).intersection(self.facts):
            raise CodingAgentError("workflow-specific metadata cannot replace shared evidence")
        self.facts.update(json.loads(json.dumps(extra, ensure_ascii=False, allow_nan=False)))
        self.children, self.used, self.final_summary = [], False, None
        self._start_child(0, wrapper.author_suffix())
        self.wrapper._record(self.facts)

    @property
    def agent_session_id(self):
        return self.facts["outer_session_id"]

    def _start_child(self, index, suffix):
        composed = self.baseline + suffix
        if len(composed.encode()) > MAX_NATIVE_INPUT_BYTES:
            raise CodingAgentError("bounded public workflow input exceeds native argument budget")
        child = self.delegate.start_coding_task_session(replace(self.start, initial_input=composed))
        if (type(child.agent_session_id) is not str or not child.agent_session_id
                or child.agent_session_id == self.agent_session_id
                or child.agent_session_id in {c.agent_session_id for c in self.children}):
            raise CodingAgentError("challenge child sessions must have distinct logical identities")
        facts = self.facts["stages"][index]
        facts["input_pairing"] = {"role": facts["role"], "child_session_id": child.agent_session_id,
            "attempt_id": None, "baseline_input_sha256": _sha(self.baseline), "baseline_input_bytes": len(self.baseline.encode()),
            "suffix_sha256": _sha(suffix), "suffix_bytes": len(suffix.encode()),
            "session_start_input_sha256": _sha(composed), "session_start_input_bytes": len(composed.encode()),
            "prefix_preserved": composed.startswith(self.baseline), "append_count": 1, "phase_call_count": 0,
            "initial_phase_request_observed": False, "paired_input_hashes_match": False,
            "delegate_result_returned": False, "local_finalization_returned": False}
        self.children.append(child)
        return composed

    def _run_native(self, index, composed, request, transport):
        child, stage = self.children[index], self.facts["stages"][index]
        if transport.model_request_limit_exhausted:
            raise CodingAgentError("shared model request budget exhausted before next native child")
        pairing = stage["input_pairing"]
        pairing.update(attempt_id=request.attempt_id, phase_call_count=1, initial_phase_request_observed=True,
            initial_phase_input_sha256=_sha(composed), initial_phase_input_bytes=len(composed.encode()),
            paired_input_hashes_match=_sha(composed) == pairing["session_start_input_sha256"])
        def observe(value):
            stage["native_process"] = json.loads(json.dumps(value)); self.wrapper._record(self.facts)
        observed = _NativeTransport(transport, index + 1, observe)
        self.wrapper._record(self.facts)
        result = child.run_agent_phase(replace(request, input_text=composed), observed)
        if (type(result) is not AgentPhaseResult or result.agent_session_id != child.agent_session_id
                or result.attempt_id != request.attempt_id or result.termination_reason is not AgentPhaseTerminationReason.COMPLETED
                or observed.calls != 1 or observed.facts.get("exit_code") != 0
                or index and observed.facts.get("native_thread_sha256") == self.facts["stages"][0]["native_process"].get("native_thread_sha256")):
            raise CodingAgentError("challenge native stage lacks complete typed successful fresh execution")
        pairing["delegate_result_returned"] = True; stage["typed_completed"] = True
        self.wrapper._record(self.facts)
        return result

    def _host(self, stage, request, transport, expected_manifest=None):
        from agent_memory_lab.execution.public_checker_challenges import PublicCheckerChallengeRequest, PublicCheckerChallengeResult
        endpoint = self.facts["host_endpoints"][1]
        if not _hex(endpoint.get("checker_sha256")):
            raise CodingAgentError("host checker requires exact saved author endpoint identity")
        call = getattr(transport, "execute_public_checker_challenges", None)
        if not callable(call):
            raise CodingAgentError("trusted host public checker port is unavailable")
        host_request = PublicCheckerChallengeRequest(run_id=self.start.benchmark_run_id,
            attempt_id=request.attempt_id, stage=stage, checker_sha256=endpoint["checker_sha256"],
            expected_manifest_sha256=expected_manifest)
        result = call(host_request)
        if type(result) is not PublicCheckerChallengeResult:
            raise CodingAgentError("host checker returned an untyped receipt")
        raw = result.as_dict()
        if any(raw.get("request", {}).get(key) != getattr(host_request, key) for key in (
                "run_id", "attempt_id", "stage", "checker_sha256", "expected_manifest_sha256", "spec_sha256")):
            raise CodingAgentError("host public checker response differs from its exact invocation")
        self.wrapper._reject_public_bytes(json.dumps(raw, ensure_ascii=False, allow_nan=False).encode())
        self.facts["host_batches"].append(raw); self.wrapper._record(self.facts)
        return result

    def run_agent_phase(self, request, transport):
        if (self.used or self.final_summary is not None or type(request) is not AgentPhaseRequest
                or request.input_text != self.start.initial_input or request.public_feedback is not None
                or (request.attempt_policy.agent_phase_timeout_seconds, request.attempt_policy.max_attempts_per_coding_task) != (900, 1)):
            raise CodingAgentError("challenge workflow admits one paired formal phase without formal feedback")
        self.used = True
        witness = self.wrapper.host_witness
        if type(witness) is not TestFirstHostWitness:
            raise CodingAgentError("challenge workflow requires exact trusted endpoint witness")
        self.facts.update(attempt_id=request.attempt_id, formal_phase_call_count=1)
        try:
            self.facts["host_endpoints"].append(witness.observe("baseline", request.attempt_id).as_dict())
            author = self._run_native(0, self.baseline + self.wrapper.author_suffix(), request, transport)
            self.facts["host_endpoints"].append(witness.observe("after_author", request.attempt_id).as_dict())
            first = self._host("baseline", request, transport)
            report = first.public_report
            if type(report) is not str or not report or len(report.encode()) > MAX_HOST_REPORT_BYTES or "\x00" in report:
                raise CodingAgentError("host public challenge report is missing or exceeds the frozen bound")
            self.wrapper._reject_public_bytes(report.encode())
            context = HOST_CONTEXT_PREFIX + report + HOST_CONTEXT_SUFFIX
            self.facts["baseline_host_context"] = {"schema": "rsi-memory-v1.host-public-check-context/v1",
                "report_sha256": _sha(report), "report_bytes": len(report.encode()),
                "frame_sha256": _sha(HOST_CONTEXT_PREFIX + HOST_CONTEXT_SUFFIX),
                "context_sha256": _sha(context), "context_bytes": len(context.encode()),
                "source": "baseline_host_batch", "formal_feedback": False, "oracle": False}
            composed = self._start_child(1, self.wrapper.implementation_suffix() + context)
            self.facts["host_public_results_forwarded"] = True; self.wrapper._record(self.facts)
            implementation = self._run_native(1, composed, request, transport)
            self.facts["host_endpoints"].append(witness.observe("final", request.attempt_id).as_dict())
            final = self._host("final", request, transport, expected_manifest=first.receipt["variant_manifest_sha256"])
            eligible = first.mechanism_eligible is True and final.mechanism_eligible is True
            self.facts.update(completed=True, mechanism_eligible=eligible,
                eligibility_reasons=[] if eligible else ["host_mechanical_coverage_or_preservation_not_met"])
            self.wrapper._record(self.facts)
            results = (author, implementation)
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
            raise CodingAgentError("challenge local finalization requires the original task")
        if self.final_summary is not None:
            return self.final_summary
        failed = False
        for index, child in enumerate(self.children):
            try:
                summary = child.finalize(request, transport)
                if (type(summary) is not CodingTaskSessionSummary or summary.agent_session_id != child.agent_session_id
                        or summary.coding_task_id != self.start.coding_task_id or not summary.finalized or summary.model_usage != 0):
                    raise CodingAgentError("challenge child finalization identity differs")
                self.facts["stages"][index]["input_pairing"]["local_finalization_returned"] = True
            except BaseException:
                failed = True
        if failed:
            self.facts["finalization_failed"] = True; self.wrapper._record(self.facts)
            raise CodingAgentError("challenge child local finalization failed")
        self.final_summary = CodingTaskSessionSummary(self.agent_session_id, self.start.coding_task_id, True, 0)
        self.facts["local_finalization_returned"] = True; self.wrapper._record(self.facts)
        return self.final_summary


class CodexPublicCheckerChallengesWorkflowWrapper:
    workflow_id = WORKFLOW_ID
    receipt_schema = RECEIPT_SCHEMA

    def __init__(self, selection, diagnostic_wrapper, *, receipt_path):
        self.describe_selection(selection)
        if (not callable(diagnostic_wrapper) or type(receipt_path) is not Path and not isinstance(receipt_path, Path)
                or not receipt_path.is_absolute() or receipt_path.exists()):
            raise ValueError("challenge workflow requires fresh absolute host receipt and diagnostic adapter")
        self._selection, self.diagnostic_wrapper, self.receipt_path = dict(selection), diagnostic_wrapper, receipt_path
        self._lock, self._built, self.host_witness, self._reject_bytes = threading.Lock(), False, None, None

    @property
    def selection(self):
        return dict(self._selection)

    @staticmethod
    def describe_selection(selection):
        return workflow_descriptor(selection)

    def compose_baseline(self, start):
        return start.initial_input + BASE_SUFFIX

    def author_suffix(self):
        return AUTHOR_SUFFIX

    def implementation_suffix(self):
        return IMPLEMENTER_SUFFIX

    def initial_receipt_facts(self, start, baseline):
        return {}

    def bind_secret_filter(self, secret_filter):
        reject = getattr(secret_filter, "reject_bytes", secret_filter)
        if self._reject_bytes is not None or not callable(reject):
            raise ValueError("challenge workflow requires one trusted secret rejector")
        self._reject_bytes = reject

    def _reject_public_bytes(self, value):
        if self._reject_bytes is not None:
            try:
                self._reject_bytes(value)
            except Exception:
                raise CodingAgentError("public challenge data rejected by the trusted secret filter") from None

    def bind_host_witness(self, witness):
        if self.host_witness is not None or type(witness) is not TestFirstHostWitness:
            raise ValueError("challenge workflow requires one exact trusted host witness")
        self.host_witness = witness

    def __call__(self, agent):
        raise ValueError("challenge workflow must be composed outside prompt wrappers")

    def build(self, agent, legacy_composer=None):
        if self._built or not isinstance(agent, CodingAgent) or legacy_composer is not None and not callable(legacy_composer):
            raise ValueError("challenge workflow requires one admitted native agent")
        # The compatibility argument is deliberately never called: this module
        # constructs B itself, without the old empty frames or duplicate G.
        self._built = True
        return self.diagnostic_wrapper(_ControllerAgent(agent, self))

    def _record(self, facts):
        try:
            with self._lock:
                raw = (json.dumps(facts, ensure_ascii=False, sort_keys=True, allow_nan=False, indent=2) + "\n").encode()
                if len(raw) > MAX_WORKFLOW_RECEIPT_BYTES:
                    raise ValueError("bounded workflow metadata required")
                self._reject_public_bytes(raw)
                self.receipt_path.parent.mkdir(parents=True, exist_ok=True)
                if self.receipt_path.is_symlink():
                    raise ValueError("workflow receipt cannot be a symlink")
                temporary = self.receipt_path.with_suffix(".tmp")
                with temporary.open("xb") as stream:
                    stream.write(raw)
                temporary.replace(self.receipt_path)
        except Exception:
            facts["receipt_recording_failed"] = True
            raise CodingAgentError("challenge workflow host metadata could not be recorded") from None

    def metadata(self):
        metadata = {"configured": self.describe_selection(self.selection), "receipt_path": str(self.receipt_path), "application_status": "not_observed"}
        try:
            if self.receipt_path.is_symlink():
                raise ValueError("symlink receipt")
            raw = self.receipt_path.read_bytes()
            if len(raw) > MAX_WORKFLOW_RECEIPT_BYTES:
                raise ValueError("oversized workflow metadata")
            receipt = json.loads(raw)
            if type(receipt) is not dict or receipt.get("schema") != self.receipt_schema or receipt.get("workflow") != metadata["configured"]:
                raise ValueError("workflow receipt identity differs")
            metadata.update(receipt_sha256=hashlib.sha256(raw).hexdigest(), observed_receipt=receipt,
                application_status="completed" if receipt.get("completed") is True else "not_completed")
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError):
            metadata["application_status"] = "invalid_or_unavailable"
        return metadata


def workflow_phase_projection(phase, *, attempt_id, outer_session_id, position_session_id, coding_task_id=None):
    """Preserve actual global ordinals: native1, host2, native3, host4."""
    from agent_memory_lab.authentication import AgentProvider
    from agent_memory_lab.execution.public_checker_challenges import is_public_checker_process_arguments
    from agent_memory_lab.models.execution import AgentPhaseEvidence, AgentPhaseExitReason, AttemptGrantState, AuthoritativeGatewayCloseEvidence
    invalid = {"status": "unavailable_or_invalid"}
    if (type(phase) is not AgentPhaseEvidence or type(outer_session_id) is not str or not outer_session_id
            or outer_session_id != position_session_id or phase.attempt_id != attempt_id or phase.grant_id != f"{attempt_id}:grant"
            or phase.resolved_agent_phase_timeout_seconds != 900
            or abs(phase.agent_deadline_monotonic - phase.agent_started_monotonic - 900) > 0.000001
            or phase.agent_ended_monotonic > phase.agent_deadline_monotonic
            or phase.exit_reason is not AgentPhaseExitReason.NORMAL or phase.grant_state is not AttemptGrantState.REVOKED
            or not all((phase.evidence_segment_sealed, phase.transcript_segment_sealed, phase.usage_segment_sealed, phase.environment_quiescent, phase.streams_drained))
            or phase.active_request_count_at_seal != 0 or phase.gateway_active_request_count_at_seal != 0
            or len(phase.process_transcript) != 4 or type(phase.authoritative_gateway_close) is not AuthoritativeGatewayCloseEvidence
            or phase.model_usage.usage_observed is not True or not 1 <= phase.model_usage.model_request_count <= 100):
        return invalid
    close = phase.authoritative_gateway_close
    if (close.attempt_id != attempt_id or close.grant_id != phase.grant_id or close.coding_task_id != coding_task_id
            or close.provider is not AgentProvider.CODEX or close.process_active_count_at_seal != 0
            or close.model_active_request_count_at_seal != 0 or close.oauth_active_request_count_at_seal != 0
            or close.raw_provider_output_persisted is not False
            or not all((close.agent_process_streams_drained, close.model_gateway_streams_drained, close.oauth_gateway_streams_drained,
                        close.gateway_policy_compliant, close.model_usage_segment_sealed, close.oauth_usage_segment_sealed))
            or close.model_request_count != phase.model_usage.model_request_count):
        return invalid
    try:
        model = json.loads(close.attempt_gateway_policy_canonical_json)["model"]
        if type(model["max_provider_requests_per_attempt"]) is not int or model["max_provider_requests_per_attempt"] != 100 or type(model["max_concurrent_provider_requests"]) is not int or model["max_concurrent_provider_requests"] != 4:
            return invalid
    except (ValueError, TypeError, KeyError):
        return invalid
    rows = []
    for index, item in enumerate(phase.process_transcript):
        native = index in (0, 2)
        if (item.sequence_number != index + 1 or item.exit_code != 0 or item.error_kind is not None
                or item.started_monotonic < phase.agent_started_monotonic or item.ended_monotonic > phase.agent_ended_monotonic
                or item.output_evidence is None or not item.output_evidence.lifecycle_proven
                or native and (item.arguments[0] != "/usr/local/bin/codex" or len(item.arguments) < 2 or item.arguments[-2] != "--")
                or not native and not is_public_checker_process_arguments(item.arguments)):
            return invalid
        row = {"sequence_number": item.sequence_number, "process_kind": "native" if native else "host_public_checker",
            "exit_code": item.exit_code, "started_monotonic": item.started_monotonic,
            "ended_monotonic": item.ended_monotonic, "lifecycle_proven": True,
            "arguments_sha256": _canonical(list(item.arguments)),
            "stdout_sha256": _sha(item.stdout), "stdout_bytes": len(item.stdout.encode()),
            "stderr_sha256": _sha(item.stderr), "stderr_bytes": len(item.stderr.encode())}
        if native:
            row.update(input_sha256=_sha(item.arguments[-1]), input_bytes=len(item.arguments[-1].encode()))
        else:
            host_request = json.loads(item.arguments[-1])
            expected_stage = "baseline" if index == 1 else "final"
            if host_request["stage"] != expected_stage or host_request["attempt_id"] != attempt_id:
                return invalid
            row.update(stage=expected_stage, host_request_sha256=_sha(item.arguments[-1]),
                host_run_id=host_request["run_id"], checker_sha256=host_request["checker_sha256"],
                host_spec_sha256=host_request["spec_sha256"], expected_manifest_sha256=host_request["expected_manifest_sha256"])
        rows.append(row)
    if any(a["ended_monotonic"] > b["started_monotonic"] for a, b in zip(rows, rows[1:])):
        return invalid
    if rows[1]["host_run_id"] != rows[3]["host_run_id"] or rows[1]["checker_sha256"] != rows[3]["checker_sha256"]:
        return invalid
    return {"schema": "rsi-memory-v1.public-checker-shared-phase-evidence/v1", "status": "observed",
        "attempt_id": attempt_id, "grant_id": phase.grant_id, "outer_session_id": outer_session_id,
        "coding_task_id": close.coding_task_id, "provider": close.provider.value,
        "model_runtime_observation_content_sha256": close.model_runtime_observation_content_sha256,
        "resolved_agent_phase_timeout_seconds": phase.resolved_agent_phase_timeout_seconds,
        "agent_started_monotonic": phase.agent_started_monotonic, "agent_deadline_monotonic": phase.agent_deadline_monotonic,
        "agent_ended_monotonic": phase.agent_ended_monotonic, "grant_state_transitions": [x.value for x in phase.grant_state_transitions],
        "grant_revoked": True, "streams_drained": True, "environment_quiescent": True,
        "transcript_segment_sealed": True, "usage_segment_sealed": True, "gateway_policy_compliant": True,
        "model_usage_segment_sealed": True, "oauth_usage_segment_sealed": True,
        "active_request_count_at_seal": 0, "gateway_active_request_count_at_seal": 0,
        "process_active_count_at_seal": 0, "model_active_request_count_at_seal": 0, "oauth_active_request_count_at_seal": 0,
        "agent_process_streams_drained": True, "model_gateway_streams_drained": True, "oauth_gateway_streams_drained": True,
        "raw_provider_output_persisted": False, "max_provider_requests_per_attempt": 100, "max_concurrent_provider_requests": 4,
        "model_request_count": phase.model_usage.model_request_count, "usage_observed": True,
        "native_processes": 2, "host_batch_processes": 2, "transcripts": rows}
