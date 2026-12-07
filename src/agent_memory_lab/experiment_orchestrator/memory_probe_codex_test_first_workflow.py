"""Observed test-first workflow: SDK-reported command results and host endpoints.

This module never activates a grant, opens another harness phase, evaluates a
candidate, or forwards one child's output to another. Receipts contain metadata.
"""
from dataclasses import dataclass, replace
import hashlib
import json
import re
import shlex
from pathlib import Path, PurePosixPath
import threading
import uuid

from agent_memory_lab.experiment_orchestrator.memory_probe_agent_policy import (
    CONTRACT_CONTRASTS_POLICY_SELECTION, _CLAUDE_LOW_PY39_GUIDANCE,
    _NONE_EXPERIENCE_FRAME, policy_descriptor, policy_suffix,
)
from agent_memory_lab.interfaces.coding_agent import CodingAgent, CodingTaskSession, CodingAgentError
from agent_memory_lab.interfaces.transport import AgentProcessTransport
from agent_memory_lab.models.agent import (
    AgentPhaseRequest, AgentPhaseResult, AgentPhaseTerminationReason, AgentProcessRequest,
    AgentProcessResult, CodingTaskSessionSummary, FinalizeCodingTaskSessionRequest, StartCodingTaskSessionRequest,
)


WORKFLOW_ID = "codex-test-first-observed-v1"
CLIENT_ID = "codex01591-none-v1"
PROFILE_ID = "codex-sol61-medium-cli01591"
IMAGE_ID = "sha256:77a8902d8bcb2264a9b02a4b408eabc3bc9d02b53bf3eb65f5eb93fa29537858"
PARAMETERS = {"parallel_tool_calls": False, "reasoning_context": "all_turns", "reasoning_effort": "medium", "verbosity": "low"}
GUIDANCE = _CLAUDE_LOW_PY39_GUIDANCE
FRAME = _NONE_EXPERIENCE_FRAME
CHECKER_RELATIVE_PATH = ".aml-public-contract-checker.py"
CHECKER_PATH = "/workspace/" + CHECKER_RELATIVE_PATH
PYTHON_PATH = "/usr/local/bin/python3.9"
CHECKER_COMMAND = "/usr/bin/sha256sum " + CHECKER_PATH + " && " + PYTHON_PATH + " -B " + CHECKER_PATH
CHECKER_COMMAND_TOKENS = ("/usr/bin/sha256sum", CHECKER_PATH, "&&", PYTHON_PATH, "-B", CHECKER_PATH)
_NATIVE_PREFIX = ("/usr/local/bin/codex", "--ask-for-approval", "never", "--sandbox", "workspace-write",
    "exec", "--json", "--ignore-user-config", "--skip-git-repo-check", "--model", "gpt-5.6-sol")
AUTHOR_TEXT = (
    "Act as a test author before any implementation changes. Use the original public request and repository guidance "
    "to derive a compact independent contract checker. Inspect the unchanged source, public tests, and documented environment. "
    "Cover the requested behavior, a contrasting or boundary case, and existing behavior that must remain intact. "
    "Write only the standalone Python checker at " + CHECKER_PATH + ". Do not modify any existing repository files, "
    "production code, or public tests. Do not write additional files except ignored interpreter/test caches. "
    "Derive expected results from the public contract or an independent small calculation, rather than the current implementation. "
    "Run this exact command once, with no prefix, suffix, wrapper, environment assignment, or extra shell command: "
    + CHECKER_COMMAND + ". It must report the checker SHA and then fail with exit code 1 because a meaningful public-contract "
    "check fails. Do not create a deliberate unconditional failure or rely on missing dependencies or syntax errors. "
    "After that run, do not change the checker or other files. If you cannot establish a meaningful failing check, state that "
    "accurately; this workflow will stop. Leave implementation to a fresh session. Do not claim checks you did not run."
)
IMPLEMENTER_TEXT = (
    "A separate test-author session has left a public contract checker at " + CHECKER_PATH + ". Independently understand "
    "the original public request and inspect the checker and source. Correct publicly supported production defects; preserve "
    "existing tests and the checker's exact bytes and mode. Do not change, replace, remove, bypass, or weaken the checker. "
    "Run this exact command once, with no prefix, suffix, wrapper, environment assignment, or extra shell command: "
    + CHECKER_COMMAND + ". It must report the same checker SHA and finish with exit code 0. Inspect your final diff and "
    "report remaining uncertainty accurately. Do not rely on any other session's conclusions or invent formal evaluator feedback. "
    "Both sessions share the original total time and model-request limits."
)
AUTHOR_SUFFIX = "\n\n[Agent workflow test author: codex-test-first-observed-v1]\n" + AUTHOR_TEXT + "\n[/Agent workflow test author: codex-test-first-observed-v1]"
IMPLEMENTER_SUFFIX = policy_suffix(dict(CONTRACT_CONTRASTS_POLICY_SELECTION)) + "\n\n[Agent workflow implementation: codex-test-first-observed-v1]\n" + IMPLEMENTER_TEXT + "\n[/Agent workflow implementation: codex-test-first-observed-v1]"
OBSERVATION_SCOPE = ("SDK command_execution reports plus trusted host endpoint observations only; not execution attestation, "
    "runtime checker immutability, original-baseline execution, cwd/env verification, semantic checker validity, "
    "git/cache/full-metadata preservation, or statistical independence")


def _sha(value):
    return hashlib.sha256(value.encode()).hexdigest()


from agent_memory_lab.execution.test_first_host_witness import test_first_host_witness_spec
_DEFINITION = {"schema": "rsi-memory-v1.codex-test-first-observed-workflow/v1", "workflow_id": WORKFLOW_ID,
    "native_processes": 2, "fresh_child_sessions": 2, "formal_attempts": 1, "formal_evaluations_max": 1,
    "client_id": CLIENT_ID, "profile_id": PROFILE_ID, "image_content_id": IMAGE_ID,
    "provider_model_from_actual_wire": "gpt-6.1-sol", "provider_effort_from_actual_wire": "medium",
    "stage_roles": ["test_author", "implementation"],
    "stage_success": "native_exit0; typed_COMPLETED; root_thread.started1/turn.completed1/turn.failed0/error0; distinct_native_thread_hashes; reported_checker_command_exit1_then_exit0",
    "implementation_policy": policy_descriptor(dict(CONTRACT_CONTRASTS_POLICY_SELECTION)),
    "implementation_policy_scope": "implementation child prefix only; not the two-process workflow proof",
    "author_suffix_sha256": _sha(AUTHOR_SUFFIX), "author_suffix_bytes": len(AUTHOR_SUFFIX.encode()),
    "implementation_suffix_sha256": _sha(IMPLEMENTER_SUFFIX), "implementation_suffix_bytes": len(IMPLEMENTER_SUFFIX.encode()),
    "checker_relative_path": CHECKER_RELATIVE_PATH, "checker_absolute_path": CHECKER_PATH,
    "checker_command_sha256": _sha(CHECKER_COMMAND), "checker_command_bytes": len(CHECKER_COMMAND.encode()),
    "checker_command_tokens": list(CHECKER_COMMAND_TOKENS),
    "python_path_source": "frozen parent solver lock task_python_executable=/usr/local/bin/python3.9; image77 overlay inherits; actual command requires excluded public qualification",
    "command_schema_source_sha256": "dafa872d7e86a099e56e28a329dcb9c03db90ed768c3b88cca8c91d46dc1d0e5",
    "command_mapping_source_sha256": "bc296541b385f9b4ca2c28cc638e25a8d6b1332b2cd67f5a03eaa97a3d612b19",
    "command_matching": "exact fixed command string, bare or qualified SDK /bin/sh -lc display with exact fixed payload; no other wrappers; unique standard SHA line for exact fixed absolute path",
    "qualified_sdk_shell_display": {"prefix": ["/bin/sh", "-lc"],
        "public_stdout_sha256": "d616b3138ef5bd958208150a286e4ec714e7a2f0d615bf3fafef1755f5e142df",
        "shape_evidence_sha256": "f55eb6dfbdffb7c09dc1df5a7662ee246267e91c21299651b7b7a310b5b67e0e"},
    "host_witness_spec": test_first_host_witness_spec(), "observation_scope": OBSERVATION_SCOPE,
    "baseline_composition": "P+F+F+G_both_stages", "frame_sha256": _sha(FRAME), "frame_bytes": len(FRAME.encode()),
    "guidance_sha256": _sha(GUIDANCE), "guidance_bytes": len(GUIDANCE.encode()),
    "diagnostic_seconds": 900, "idle_seconds": 800, "evaluation_seconds": 120,
    "max_requests": 100, "max_concurrency": 4, "source_memory": False,
    "process_output_limit_scope": "existing limit applies separately to each native process; no aggregate IO-budget claim",
    "stage_context": "fresh_first_exec_no_resume; original_public_input_and_shared_workspace; no_author_transcript_or_formal_feedback"}
WORKFLOW_SELECTION = {"workflow_id": WORKFLOW_ID,
    "sha256": hashlib.sha256(json.dumps(_DEFINITION, sort_keys=True, separators=(",", ":")).encode()).hexdigest()}


ORACLE_WORKFLOW_ID = "codex-test-first-oracle-observed-v1"
ORACLE_AUTHOR_TEXT = (
    "Act only as the test author; do not implement or modify existing repository files. Before evaluating any "
    "system-under-test results, write a short contract table inside the checker. Each row states a "
    "publicly justified input category, expected behavior, and independent reason. Consider an ordinary case, a "
    "contrasting case, an applicable boundary, and existing behavior that must remain intact. Do not force an "
    "inapplicable category or invent requirements unsupported by the original public request and repository guidance. "
    "Use at most eight concrete input evaluations in total, counting both ends of every metamorphic pair separately "
    "and counting an input again if it is evaluated again. Keep the cases deterministic, small, and cheap. "
    "Derive expected values only from the public contract, a small independent calculation, or a structurally different "
    "reference procedure. Never use system-under-test outputs to construct, tune, capture, or bless expected values or "
    "expected relationships. Do not copy the production branch being checked as the reference oracle. The system under "
    "test supplies actual results only. Where supported, include at most one or two metamorphic relations entailed by "
    "the public contract; fix each relation before evaluating either input, compare the actual pair against that relation, "
    "and never treat either actual output as a golden expected value. Omit relations that are not justified. "
    "Do not rely on randomness, clocks, network access, formal evaluator feedback, or another session's conclusions. "
    "Inspect the unchanged source, public tests, and documented environment to locate the public interface and run the checker. "
    "Write only the standalone Python checker at " + CHECKER_PATH + "; preserve all existing production files and public tests. "
    "Do not create additional files except ignored interpreter/test caches. Require at least one meaningful public-contract "
    "mismatch in the current implementation. Run this exact command once, with no prefix, suffix, wrapper, environment "
    "assignment, or extra shell command: " + CHECKER_COMMAND + ". It must report the checker SHA and then return exit code 1 "
    "for that contract mismatch. A syntax, import, dependency, unsupported expectation, unconditional failure, or deliberate "
    "sentinel is not a meaningful red result. After the command, do not change the checker or other files. If public "
    "information cannot justify a meaningful red case, report that accurately and let the workflow stop; do not force red. "
    "Leave implementation to the fresh second session and do not claim checks you did not run."
)
ORACLE_AUTHOR_SUFFIX = ("\n\n[Agent workflow test author: codex-test-first-oracle-observed-v1]\n" + ORACLE_AUTHOR_TEXT
    + "\n[/Agent workflow test author: codex-test-first-oracle-observed-v1]")
_ORACLE_DEFINITION = {**json.loads(json.dumps(_DEFINITION)), "workflow_id": ORACLE_WORKFLOW_ID,
    "author_suffix_sha256": _sha(ORACLE_AUTHOR_SUFFIX), "author_suffix_bytes": len(ORACLE_AUTHOR_SUFFIX.encode())}
ORACLE_WORKFLOW_SELECTION = {"workflow_id": ORACLE_WORKFLOW_ID,
    "sha256": hashlib.sha256(json.dumps(_ORACLE_DEFINITION, sort_keys=True, separators=(",", ":")).encode()).hexdigest()}


REVIEW_WORKFLOW_ID = "codex-test-first-oracle-review-observed-v1"
REVIEW_SUFFIX = "\n\n[Agent workflow independent reviewer: codex-test-first-oracle-review-observed-v1]\nIndependently rederive the requested behavior from the original public request and repository guidance before judging the current changes. Inspect the actual diff, relevant unchanged code, and the public checker, but do not treat the checker or another session's conclusions as the specification. Derive a small set of expected behaviors independently from the public contract, including applicable contrasting or boundary cases and behavior that must remain intact. Run compact deterministic local checks using the documented environment. Correct only production defects you can justify from the public contract. Preserve existing tests and the checker's exact bytes and mode; do not weaken requirements, change expected values, or force a checker to pass. At the end run this exact command once, without extra shell commands or environment assignments: /usr/bin/sha256sum /workspace/.aml-public-contract-checker.py && /usr/local/bin/python3.9 -B /workspace/.aml-public-contract-checker.py. It must report the same checker SHA and return exit code 0. If public evidence conflicts or a defect cannot be resolved within the remaining shared limits, report the uncertainty accurately and do not claim verified correctness. You receive no other session's model transcript and no formal evaluator feedback. Stay within the remaining one shared attempt budget.\n[/Agent workflow independent reviewer: codex-test-first-oracle-review-observed-v1]"
_REVIEW_DEFINITION = {**json.loads(json.dumps(_ORACLE_DEFINITION)), "workflow_id": REVIEW_WORKFLOW_ID,
    "native_processes": 3, "fresh_child_sessions": 3,
    "stage_roles": ["test_author", "implementation", "independent_review"],
    "implementation_policy_scope": "implementation child prefix only; not the three-process workflow proof",
    "review_suffix_sha256": _sha(REVIEW_SUFFIX), "review_suffix_bytes": len(REVIEW_SUFFIX.encode()),
    "stage_success": "native_exit0; typed_COMPLETED; root_thread.started1/turn.completed1/turn.failed0/error0_each; distinct_three_native_thread_hashes; reported_checker_command_exit1_then_exit0_then_exit0",
    "host_endpoint_schedule": "baseline_before_author; after_author_before_implementation; implementation_SDK_SHA_join_before_review; final_after_review; only_three_host_endpoints",
    "stage_context": "three_fresh_first_exec_no_resume; same_original_public_input_and_shared_workspace; controller_does_not_explicitly_forward_model_transcripts_or_formal_feedback; native_HOME_session_log_isolation_unknown",
    "process_output_limit_scope": "existing limit separately per native process; three processes have a larger possible aggregate capture ceiling than two; no all-resource aggregate-budget equality claim"}
REVIEW_WORKFLOW_SELECTION = {"workflow_id": REVIEW_WORKFLOW_ID,
    "sha256": hashlib.sha256(json.dumps(_REVIEW_DEFINITION, sort_keys=True, separators=(",", ":")).encode()).hexdigest()}


@dataclass(frozen=True)
class _WorkflowVariant:
    workflow_id: str
    definition_json: str
    author_suffix: str
    review_suffix: str | None = None

    @property
    def stage_plan(self):
        plan = (("test_author", self.author_suffix), ("implementation", IMPLEMENTER_SUFFIX))
        return plan if self.review_suffix is None else (*plan, ("independent_review", self.review_suffix))

    @property
    def selection(self):
        return {"workflow_id": self.workflow_id, "sha256": _sha(json.dumps(json.loads(self.definition_json), sort_keys=True, separators=(",", ":")))}

    def descriptor(self):
        return {**json.loads(self.definition_json), "sha256": self.selection["sha256"]}


_C_VARIANT = _WorkflowVariant(WORKFLOW_ID,
    json.dumps(_DEFINITION), AUTHOR_SUFFIX)
_D_VARIANT = _WorkflowVariant(ORACLE_WORKFLOW_ID,
    json.dumps(_ORACLE_DEFINITION), ORACLE_AUTHOR_SUFFIX)
_E_VARIANT = _WorkflowVariant(REVIEW_WORKFLOW_ID,
    json.dumps(_REVIEW_DEFINITION), ORACLE_AUTHOR_SUFFIX, REVIEW_SUFFIX)


def _workflow_variant(selection):
    if type(selection) is not dict or set(selection) != {"workflow_id", "sha256"}:
        raise ValueError("unsupported finite Codex observed test-first workflow")
    for variant in (_C_VARIANT, _D_VARIANT, _E_VARIANT):
        if selection == variant.selection:
            return variant
    raise ValueError("unsupported finite Codex observed test-first workflow")


def _command_observation(stdout, *, expected_exit):
    if expected_exit not in (0, 1) or type(expected_exit) is not int:
        raise CodingAgentError("observed checker exit must be a fixed typed protocol value")
    found = []
    seen_ids = set()
    for index, line in enumerate(stdout.splitlines()):
        if index >= 20000 or len(line.encode()) > 1048576:
            raise CodingAgentError("checker command observation exceeded its metadata bound")
        if not line.strip():
            continue
        try:
            event = json.loads(line, object_pairs_hook=_unique_object, parse_constant=_nonfinite)
        except (ValueError, TypeError, RecursionError):
            raise CodingAgentError("checker command observation contains malformed JSON") from None
        if type(event) is not dict or event.get("type") != "item.completed":
            continue
        item = event.get("item")
        if type(item) is not dict or item.get("type") != "command_execution":
            continue
        command = item.get("command")
        if type(command) is not str or len(command.encode()) > 4096:
            raise CodingAgentError("checker command item has an invalid command field")
        try:
            tokens = tuple(shlex.split(command, comments=False, posix=True))
        except ValueError:
            raise CodingAgentError("checker command field is not a qualified token sequence") from None
        fixed_payload = (command if tokens == CHECKER_COMMAND_TOKENS else
            tokens[2] if len(tokens) == 3 and tokens[:2] == ("/bin/sh", "-lc") else None)
        if fixed_payload != CHECKER_COMMAND:
            continue
        ident, code, output = item.get("id"), item.get("exit_code"), item.get("aggregated_output")
        if (type(ident) is not str or not ident or ident in seen_ids or type(code) is not int
                or code != expected_exit or item.get("status") not in ("completed", "failed")
                or type(output) is not str or len(output.encode()) > 1048576):
            raise CodingAgentError("matched checker command lacks exact terminal execution fields")
        seen_ids.add(ident)
        matches = [match.group(1) for part in output.splitlines()
            if (match := re.fullmatch(r"([a-f0-9]{64})  " + re.escape(CHECKER_PATH), part))]
        if len(matches) != 1:
            raise CodingAgentError("matched checker command lacks one exact SDK-reported checker digest")
        found.append(matches[0])
    if len(found) != 1:
        raise CodingAgentError("workflow needs exactly one reported fixed checker command per stage")
    return {"schema": "rsi-memory-v1.sdk-reported-checker-command/v1", "matched_completed_items": 1,
        "command_sha256": _sha(CHECKER_COMMAND), "command_bytes": len(CHECKER_COMMAND.encode()),
        "command_token_match": True, "exit_code": expected_exit, "reported_checker_sha256": found[0],
        "unique_exact_path_sha_line": True, "scope": OBSERVATION_SCOPE}


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON field")
        result[key] = value
    return result


def _nonfinite(_value):
    raise ValueError("nonfinite JSON")


def workflow_descriptor(selection):
    return _workflow_variant(selection).descriptor()


def validate_workflow_config(config):
    if "agent_workflow" not in config:
        return
    workflow_descriptor(config["agent_workflow"])
    if (config.get("profile_id") != PROFILE_ID or config.get("native_client") != CLIENT_ID
            or type(config.get("native_client_solver_lock")) is not dict
            or any(k in config for k in ("agent_policy", "none_prompt_rendering", "source_package", "task_environment"))
            or config.get("source_trace", False) is not False
            or (config.get("source_seconds"), config.get("reader_seconds"), config.get("idle_seconds"),
                config.get("evaluation_seconds"), config.get("source_attempts")) != (900, 900, 800, 120, 2)
            or type(config.get("cells")) is not list or not config["cells"]
            or any(type(row) is not dict or row.get("role") != "calibration" or row.get("arm") != "none"
                or type(row.get("scenario_id")) is not str or not row["scenario_id"]
                or type(row.get("task_id")) is not str or not row["task_id"]
                or any(k in row for k in ("memory", "memory_control")) for row in config["cells"])):
        raise ValueError("Codex workflow requires finite MEDIUM fixed900 typed NONE calibration")


def require_workflow_execution(wrapper, *, task, plan, runtime_profile, agent_runtime, frozen_image,
        native_client_id, source, memory, memory_text, success_capture, allow_source_memory,
        delivery, diagnostic_idle_seconds, public_solver_hint, goal_control):
    from agent_memory_lab.execution.container_image_admission import TrustedContainerImageAdmission
    from agent_memory_lab.experiment_orchestrator.memory_probe_protocol import ProbeTask
    from agent_memory_lab.experiment_orchestrator.memory_probe_timing import ProbeReadTiming, ProbeTimingDelivery
    from agent_memory_lab.experiment_orchestrator.pandas_probe_policy import sol61_medium_profile
    from agent_memory_lab.implementations.agents.codex.agent import CodexCodingAgent
    if type(wrapper) is not CodexTestFirstWorkflowWrapper:
        raise ValueError("workflow execution requires its exact trusted wrapper")
    workflow_descriptor(wrapper.selection)
    if (type(task) is not ProbeTask or plan.agent_id != "codex" or plan.reader_effort != "medium"
            or native_client_id != CLIENT_ID or not sol61_medium_profile(runtime_profile)
            or runtime_profile.sidecar_program.server_source.count("// aml-codex01591-none-v1\n") != 1
            or {p.name: p.value for p in runtime_profile.model_runtime.model_request_parameters} != PARAMETERS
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
        raise ValueError("workflow execution must preserve typed NONE, admitted client and shared fixed900 MEDIUM")


class _RoleAgent(CodingAgent):
    def __init__(self, delegate, role, suffix, baseline, observe):
        self.delegate, self.role, self.suffix, self.baseline, self.observe = delegate, role, suffix, baseline, observe

    @property
    def capabilities(self):
        return self.delegate.capabilities

    @property
    def setup_renderer(self):
        return self.delegate.setup_renderer

    def start_coding_task_session(self, request):
        if type(request) is not StartCodingTaskSessionRequest or request.initial_input != self.baseline:
            raise CodingAgentError("workflow child needs the exact trusted legacy framed baseline")
        composed = self.baseline + self.suffix
        delegate = self.delegate.start_coding_task_session(replace(request, initial_input=composed))
        facts = {"role": self.role, "child_session_id": delegate.agent_session_id, "attempt_id": None,
            "baseline_input_sha256": _sha(self.baseline), "baseline_input_bytes": len(self.baseline.encode()),
            "session_start_input_sha256": _sha(composed), "session_start_input_bytes": len(composed.encode()),
            "suffix_sha256": _sha(self.suffix), "suffix_bytes": len(self.suffix.encode()),
            "prefix_preserved": composed.startswith(self.baseline), "append_count": 1, "phase_call_count": 0,
            "initial_phase_request_observed": False, "paired_input_hashes_match": False,
            "delegate_result_returned": False, "local_finalization_returned": False}
        self.observe(facts)
        return _RoleSession(delegate, self.baseline, composed, facts, self.observe)


class _RoleSession(CodingTaskSession):
    def __init__(self, delegate, baseline, composed, facts, observe):
        self.delegate, self.baseline, self.composed = delegate, baseline, composed
        self.facts, self.observe, self.used = facts, observe, False

    @property
    def agent_session_id(self):
        return self.delegate.agent_session_id

    def run_agent_phase(self, request, transport):
        if (self.used or type(request) is not AgentPhaseRequest or request.input_text != self.baseline
                or request.public_feedback is not None
                or (request.attempt_policy.agent_phase_timeout_seconds, request.attempt_policy.max_attempts_per_coding_task) != (900, 1)):
            raise CodingAgentError("workflow child admits one paired phase within the original formal attempt")
        self.used = True
        self.facts.update(attempt_id=request.attempt_id, phase_call_count=1, initial_phase_request_observed=True,
            initial_phase_input_sha256=_sha(self.composed), paired_input_hashes_match=True)
        self.observe(self.facts)
        try:
            result = self.delegate.run_agent_phase(replace(request, input_text=self.composed), transport)
        except BaseException:
            self.facts["delegate_failed"] = True; self.observe(self.facts); raise
        self.facts["delegate_result_returned"] = True; self.observe(self.facts)
        return result

    def finalize(self, request, transport):
        result = self.delegate.finalize(request, transport)
        self.facts["local_finalization_returned"] = True; self.observe(self.facts)
        return result


def _native_completion(stdout):
    observed = None
    counts = {"thread.started": 0, "turn.completed": 0, "turn.failed": 0, "error": 0}
    for index, line in enumerate(stdout.splitlines()):
        if index >= 20000 or len(line.encode()) > 1048576:
            raise CodingAgentError("workflow native identity observation exceeded its bound")
        try:
            event = json.loads(line)
        except (ValueError, TypeError):
            raise CodingAgentError("workflow native completion JSONL is invalid") from None
        if type(event) is not dict or type(event.get("type")) is not str:
            raise CodingAgentError("workflow native completion JSONL is invalid")
        if event["type"] in counts:
            counts[event["type"]] += 1
        if event["type"] == "thread.started":
            value = event.get("thread_id")
            if type(value) is not str or not value or (observed is not None and value != observed):
                raise CodingAgentError("workflow native thread identity is invalid")
            observed = value
    if observed is None or counts != {"thread.started": 1, "turn.completed": 1, "turn.failed": 0, "error": 0}:
        raise CodingAgentError("workflow native did not prove one successful root turn and fresh thread")
    return {"native_thread_sha256": _sha(observed), "completion_events": counts}


class _StageTransport(AgentProcessTransport):
    def __init__(self, delegate, ordinal, observe):
        self.delegate, self.ordinal, self.observe, self.calls = delegate, ordinal, observe, 0
        self.facts = {"process_ordinal": ordinal, "transport_returned": False}

    @property
    def model_request_limit_exhausted(self):
        return self.delegate.model_request_limit_exhausted

    def execute_agent_process(self, request):
        if (self.calls or type(request) is not AgentProcessRequest or request.arguments[:-2] != _NATIVE_PREFIX
                or request.arguments[-2] != "--" or request.environment != () or request.working_directory != PurePosixPath(".")):
            raise CodingAgentError("workflow child requires exactly one original first-exec Codex process")
        self.calls = 1
        self.facts.update(input_sha256=_sha(request.arguments[-1]), input_bytes=len(request.arguments[-1].encode()))
        self.observe(self.facts)
        try:
            result = self.delegate.execute_agent_process(request)
        except BaseException:
            self.facts["transport_failed"] = True; self.observe(self.facts); raise
        if type(result) is not AgentProcessResult:
            self.facts.update(transport_returned=True, untyped_result=True); self.observe(self.facts)
            raise CodingAgentError("workflow native process returned an untyped result")
        self.facts.update(transport_returned=True, exit_code=result.exit_code); self.observe(self.facts)
        try:
            self.facts.update(**_native_completion(result.stdout))
            self.facts["checker_command"] = _command_observation(result.stdout, expected_exit=1 if self.ordinal == 1 else 0)
        except BaseException:
            self.facts["native_observation_failed"] = True; self.observe(self.facts); raise
        self.observe(self.facts)
        return result


class _ControllerAgent(CodingAgent):
    def __init__(self, delegate, legacy_composer, wrapper):
        self.delegate, self.legacy_composer, self.wrapper, self.started = delegate, legacy_composer, wrapper, False

    @property
    def capabilities(self):
        return self.delegate.capabilities

    @property
    def setup_renderer(self):
        return self.delegate.setup_renderer

    def start_coding_task_session(self, request):
        if self.started or type(request) is not StartCodingTaskSessionRequest:
            raise CodingAgentError("workflow requires one typed original task session")
        self.started = True
        baseline = request.initial_input + FRAME + FRAME + GUIDANCE
        stage_plan = self.wrapper._variant.stage_plan
        facts = {"schema": "rsi-memory-v1.codex-test-first-observed-workflow-receipt/v1", "workflow": workflow_descriptor(self.wrapper.selection),
            "run_id": request.benchmark_run_id, "scenario_id": request.scenario_id, "coding_task_id": request.coding_task_id,
            "task_position": request.task_position, "outer_session_id": str(uuid.uuid4()), "attempt_id": None,
            "original_input_sha256": _sha(request.initial_input), "original_input_bytes": len(request.initial_input.encode()),
            "baseline_input_sha256": _sha(baseline), "baseline_input_bytes": len(baseline.encode()),
            "stage_inputs_precommitted": True, "author_output_forwarded": False,
            "formal_phase_call_count": 0, "completed": False, "local_finalization_returned": False,
            "stages": [{"role": role} for role, _suffix in stage_plan]}
        def observe(index, key):
            def record(value):
                facts["stages"][index][key] = json.loads(json.dumps(value)); self.wrapper._record(facts)
            return record
        children = []
        for index, (role, suffix) in enumerate(stage_plan):
            role_agent = _RoleAgent(self.delegate, role, suffix, baseline, observe(index, "input_pairing"))
            children.append(self.legacy_composer(role_agent).start_coding_task_session(request))
        child_ids = [child.agent_session_id for child in children]
        if (any(type(value) is not str or not value for value in child_ids)
                or len(child_ids) != len(set(child_ids)) or facts["outer_session_id"] in child_ids):
            raise CodingAgentError("workflow child logical sessions must be distinct")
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
            raise CodingAgentError("workflow admits one original formal phase without feedback or rescue")
        self.used = True; results = []; threads = set()
        from agent_memory_lab.execution.test_first_host_witness import TestFirstHostWitness
        witness = self.wrapper.host_witness
        if type(witness) is not TestFirstHostWitness:
            raise CodingAgentError("observed test-first workflow requires its trusted host witness")
        self.facts.update(attempt_id=request.attempt_id, formal_phase_call_count=1)
        try:
            self.facts["host_endpoints"] = [witness.observe("baseline", request.attempt_id).as_dict()]
            self.wrapper._record(self.facts)
            for index, child in enumerate(self.children):
                if transport.model_request_limit_exhausted:
                    raise CodingAgentError("workflow has no shared request capacity for its next stage")
                observed = _StageTransport(transport, index + 1, self.observe(index, "native_process"))
                result = child.run_agent_phase(request, observed)
                if (type(result) is not AgentPhaseResult or result.agent_session_id != child.agent_session_id
                        or result.attempt_id != request.attempt_id or result.termination_reason is not AgentPhaseTerminationReason.COMPLETED
                        or observed.calls != 1 or observed.facts.get("exit_code") != 0
                        or observed.facts.get("native_thread_sha256") in threads):
                    raise CodingAgentError("workflow stage did not complete with zero exit and fresh exact identity")
                # E checks the saved author digest before starting review and
                # before its sole final host observation. C/D keep their prior
                # two-stage observation order and unchanged three endpoints.
                if (self.wrapper.workflow_id == REVIEW_WORKFLOW_ID and index > 0
                        and observed.facts["checker_command"]["reported_checker_sha256"]
                            != self.facts["host_endpoints"][1]["checker_sha256"]):
                    raise CodingAgentError("SDK reported checker digest differs from saved author endpoint")
                if index == 0 or index == len(self.children) - 1:
                    endpoint = witness.observe("after_author" if index == 0 else "final", request.attempt_id).as_dict()
                    self.facts["host_endpoints"].append(endpoint)
                    self.wrapper._record(self.facts)
                    if observed.facts["checker_command"]["reported_checker_sha256"] != endpoint["checker_sha256"]:
                        raise CodingAgentError("SDK reported checker digest differs from trusted endpoint")
                threads.add(observed.facts["native_thread_sha256"])
                self.facts["stages"][index]["typed_completed"] = True
                results.append(result); self.wrapper._record(self.facts)
            self.facts["completed"] = True; self.wrapper._record(self.facts)
            turns_observed = all(r.model_turn_count_observed for r in results)
            tools_observed = all(r.tool_action_count_observed for r in results)
            return AgentPhaseResult(self.agent_session_id, request.attempt_id, AgentPhaseTerminationReason.COMPLETED,
                model_turn_count=sum(r.model_turn_count for r in results) if turns_observed else 0,
                tool_action_count=sum(r.tool_action_count for r in results) if tools_observed else 0,
                model_turn_count_observed=turns_observed, tool_action_count_observed=tools_observed)
        except BaseException:
            self.facts["failed"] = True; self.wrapper._record(self.facts); raise

    def finalize(self, request, transport):
        if type(request) is not FinalizeCodingTaskSessionRequest or request.coding_task_id != self.start.coding_task_id:
            raise CodingAgentError("workflow finalization requires the original typed task identity")
        if self.final_summary is not None:
            return self.final_summary
        errors = []
        for child in self.children:
            try:
                summary = child.finalize(request, transport)
                if (type(summary) is not CodingTaskSessionSummary or summary.agent_session_id != child.agent_session_id
                        or summary.coding_task_id != self.start.coding_task_id or not summary.finalized or summary.model_usage != 0):
                    raise CodingAgentError("workflow child local finalization identity differs")
            except BaseException as error:
                errors.append(error)
        if errors:
            self.facts["finalization_failed"] = True; self.wrapper._record(self.facts)
            raise CodingAgentError("workflow child finalization did not complete") from None
        self.final_summary = CodingTaskSessionSummary(self.agent_session_id, self.start.coding_task_id, True, 0)
        self.facts["local_finalization_returned"] = True; self.wrapper._record(self.facts)
        return self.final_summary


class CodexTestFirstWorkflowWrapper:
    def __init__(self, selection, diagnostic_wrapper, *, receipt_path):
        variant = _workflow_variant(selection)
        if not callable(diagnostic_wrapper) or not isinstance(receipt_path, Path) or not receipt_path.is_absolute() or receipt_path.exists():
            raise ValueError("workflow requires a diagnostic composition and fresh absolute host receipt")
        self._variant, self.diagnostic_wrapper, self.receipt_path = variant, diagnostic_wrapper, receipt_path
        self._lock, self._built = threading.Lock(), False
        self.host_witness = None

    def bind_host_witness(self, witness):
        from agent_memory_lab.execution.test_first_host_witness import TestFirstHostWitness
        if self.host_witness is not None or type(witness) is not TestFirstHostWitness:
            raise ValueError("observed test-first workflow requires one exact trusted host witness")
        self.host_witness = witness

    @property
    def workflow_id(self):
        return self._variant.workflow_id

    @property
    def selection(self):
        return self._variant.selection

    def __call__(self, agent):
        raise ValueError("workflow must be composed outside the legacy prompt wrappers")

    def build(self, agent, legacy_composer):
        if self._built or not isinstance(agent, CodingAgent) or not callable(legacy_composer):
            raise ValueError("workflow requires one trusted legacy composition of an admitted agent")
        self._built = True
        return self.diagnostic_wrapper(_ControllerAgent(agent, legacy_composer, self))

    def _record(self, facts):
        try:
            with self._lock:
                self.receipt_path.parent.mkdir(parents=True, exist_ok=True)
                temporary = self.receipt_path.with_suffix(".tmp")
                temporary.write_text(json.dumps(facts, indent=2) + "\n"); temporary.replace(self.receipt_path)
        except Exception:
            facts["receipt_recording_failed"] = True
            raise CodingAgentError("workflow host receipt could not be recorded") from None

    def metadata(self):
        metadata = {"configured": workflow_descriptor(self.selection), "receipt_path": str(self.receipt_path), "application_status": "not_observed"}
        try:
            raw = self.receipt_path.read_bytes()
            if len(raw) > 65536:
                raise ValueError("workflow receipt exceeds its metadata bound")
            receipt = json.loads(raw)
            if (type(receipt) is not dict or receipt.get("schema") != "rsi-memory-v1.codex-test-first-observed-workflow-receipt/v1"
                    or receipt.get("workflow") != metadata["configured"]):
                raise ValueError("workflow receipt identity differs")
            metadata.update(receipt_sha256=hashlib.sha256(raw).hexdigest(), observed_receipt=receipt,
                application_status="completed" if receipt.get("completed") is True else "not_completed")
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError):
            metadata["application_status"] = "invalid_or_unavailable"
        return metadata



from agent_memory_lab.experiment_orchestrator.memory_probe_codex_review_workflow import workflow_phase_projection, workflow_phase_projection_three
