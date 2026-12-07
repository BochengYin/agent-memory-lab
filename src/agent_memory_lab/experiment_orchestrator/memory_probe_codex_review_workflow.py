"""Finite two-fresh-session Codex workflow inside one authoritative phase lease.

This module never activates a grant, opens another harness phase, evaluates a
candidate, or forwards one child's output to another. Receipts contain metadata.
"""
from dataclasses import replace
import hashlib
import json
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


WORKFLOW_ID = "codex-independent-review-v1"
REVIEW_TEXT = (
    "Independently review the current repository changes against the original public request and public repository guidance. "
    "Inspect the actual diff and relevant unchanged code. Check the requested behavior, a contrasting or boundary case, "
    "and existing behavior that must remain intact. Derive expected results from the public contract or an independent small "
    "calculation. Run a compact set of relevant local checks using the documented environment. Correct only publicly "
    "supported defects you can demonstrate, preserve existing checks, and inspect the final diff. Do not rely on another "
    "agent's conclusions or claim checks you did not run. Stay within the remaining shared time and tool limits, and "
    "report unresolved uncertainty accurately."
)
REVIEW_SUFFIX = "\n\n[Agent workflow review: codex-independent-review-v1]\n" + REVIEW_TEXT + "\n[/Agent workflow review: codex-independent-review-v1]"
GUIDANCE = _CLAUDE_LOW_PY39_GUIDANCE
FRAME = _NONE_EXPERIENCE_FRAME
CLIENT_ID = "codex01591-none-v1"
PROFILE_ID = "codex-sol61-medium-cli01591"
IMAGE_ID = "sha256:77a8902d8bcb2264a9b02a4b408eabc3bc9d02b53bf3eb65f5eb93fa29537858"
PARAMETERS = {"parallel_tool_calls": False, "reasoning_context": "all_turns", "reasoning_effort": "medium", "verbosity": "low"}
_NATIVE_PREFIX = ("/usr/local/bin/codex", "--ask-for-approval", "never", "--sandbox", "workspace-write",
    "exec", "--json", "--ignore-user-config", "--skip-git-repo-check", "--model", "gpt-5.6-sol")


def _sha(value):
    return hashlib.sha256(value.encode()).hexdigest()


_DEFINITION = {"schema": "rsi-memory-v1.codex-independent-review-workflow/v1", "workflow_id": WORKFLOW_ID,
    "native_processes": 2, "fresh_child_sessions": 2, "formal_attempts": 1, "formal_evaluations_max": 1,
    "client_id": CLIENT_ID, "profile_id": PROFILE_ID, "image_content_id": IMAGE_ID,
    "provider_model_from_actual_wire": "gpt-6.1-sol", "provider_effort_from_actual_wire": "medium",
    "stage_success": "native_exit0; typed_COMPLETED; root_thread.started1/turn.completed1/turn.failed0/error0; distinct_native_thread_hashes",
    "implementation_policy": policy_descriptor(dict(CONTRACT_CONTRASTS_POLICY_SELECTION)),
    "implementation_policy_scope": "implementation_child_only; not the two-process workflow proof",
    "implementation_suffix_sha256": _sha(policy_suffix(dict(CONTRACT_CONTRASTS_POLICY_SELECTION))),
    "implementation_suffix_bytes": len(policy_suffix(dict(CONTRACT_CONTRASTS_POLICY_SELECTION)).encode()),
    "review_suffix_sha256": _sha(REVIEW_SUFFIX), "review_suffix_bytes": len(REVIEW_SUFFIX.encode()),
    "baseline_composition": "P+F+F+G_both_stages", "frame_sha256": _sha(FRAME), "frame_bytes": len(FRAME.encode()),
    "guidance_sha256": _sha(GUIDANCE), "guidance_bytes": len(GUIDANCE.encode()),
    "diagnostic_seconds": 900, "idle_seconds": 800, "evaluation_seconds": 120,
    "max_requests": 100, "max_concurrency": 4, "source_memory": False,
    "process_output_limit_scope": "existing limit applies separately to each native process; no aggregate IO-budget claim",
    "review_context": "fresh_first_exec_no_resume; original_public_input_and_shared_workspace; no_proposer_transcript_or_formal_feedback"}
WORKFLOW_SELECTION = {"workflow_id": WORKFLOW_ID,
    "sha256": hashlib.sha256(json.dumps(_DEFINITION, sort_keys=True, separators=(",", ":")).encode()).hexdigest()}


def workflow_descriptor(selection):
    if type(selection) is not dict or selection != WORKFLOW_SELECTION:
        raise ValueError("unsupported finite Codex review workflow")
    return {**json.loads(json.dumps(_DEFINITION)), "sha256": WORKFLOW_SELECTION["sha256"]}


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
    if type(wrapper) is not CodexReviewWorkflowWrapper:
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
        facts = {"schema": "rsi-memory-v1.codex-review-workflow-receipt/v1", "workflow": workflow_descriptor(self.wrapper.selection),
            "run_id": request.benchmark_run_id, "scenario_id": request.scenario_id, "coding_task_id": request.coding_task_id,
            "task_position": request.task_position, "outer_session_id": str(uuid.uuid4()), "attempt_id": None,
            "original_input_sha256": _sha(request.initial_input), "original_input_bytes": len(request.initial_input.encode()),
            "baseline_input_sha256": _sha(baseline), "baseline_input_bytes": len(baseline.encode()),
            "review_input_precommitted": True, "proposer_output_forwarded": False,
            "formal_phase_call_count": 0, "completed": False, "local_finalization_returned": False,
            "stages": [{"role": "implementation"}, {"role": "review"}]}
        def observe(index, key):
            def record(value):
                facts["stages"][index][key] = json.loads(json.dumps(value)); self.wrapper._record(facts)
            return record
        children = []
        for index, (role, suffix) in enumerate((("implementation", policy_suffix(dict(CONTRACT_CONTRASTS_POLICY_SELECTION))),
                                              ("review", REVIEW_SUFFIX))):
            role_agent = _RoleAgent(self.delegate, role, suffix, baseline, observe(index, "input_pairing"))
            children.append(self.legacy_composer(role_agent).start_coding_task_session(request))
        if (children[0].agent_session_id == children[1].agent_session_id
                or facts["outer_session_id"] in {child.agent_session_id for child in children}):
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
        self.facts.update(attempt_id=request.attempt_id, formal_phase_call_count=1)
        try:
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


class CodexReviewWorkflowWrapper:
    workflow_id = WORKFLOW_ID

    def __init__(self, selection, diagnostic_wrapper, *, receipt_path):
        workflow_descriptor(selection)
        if not callable(diagnostic_wrapper) or not isinstance(receipt_path, Path) or not receipt_path.is_absolute() or receipt_path.exists():
            raise ValueError("workflow requires a diagnostic composition and fresh absolute host receipt")
        self._selection, self.diagnostic_wrapper, self.receipt_path = dict(selection), diagnostic_wrapper, receipt_path
        self._lock, self._built = threading.Lock(), False

    @property
    def selection(self):
        return dict(self._selection)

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
            if (type(receipt) is not dict or receipt.get("schema") != "rsi-memory-v1.codex-review-workflow-receipt/v1"
                    or receipt.get("workflow") != metadata["configured"]):
                raise ValueError("workflow receipt identity differs")
            metadata.update(receipt_sha256=hashlib.sha256(raw).hexdigest(), observed_receipt=receipt,
                application_status="completed" if receipt.get("completed") is True else "not_completed")
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError):
            metadata["application_status"] = "invalid_or_unavailable"
        return metadata


def workflow_phase_projection(phase, *, attempt_id, outer_session_id, position_session_id, coding_task_id=None):
    """Project one authoritative close and two transcripts, retaining no argv/text."""
    return _workflow_phase_projection(phase, attempt_id=attempt_id,
        outer_session_id=outer_session_id, position_session_id=position_session_id,
        coding_task_id=coding_task_id, expected_native_processes=2)


def workflow_phase_projection_three(phase, *, attempt_id, outer_session_id, position_session_id, coding_task_id=None):
    """Project one authoritative close and three transcripts, retaining no argv/text."""
    return _workflow_phase_projection(phase, attempt_id=attempt_id,
        outer_session_id=outer_session_id, position_session_id=position_session_id,
        coding_task_id=coding_task_id, expected_native_processes=3)


def _workflow_phase_projection(phase, *, attempt_id, outer_session_id, position_session_id,
                               coding_task_id, expected_native_processes):
    from agent_memory_lab.models.execution import AgentPhaseEvidence, AgentPhaseExitReason, AttemptGrantState, AuthoritativeGatewayCloseEvidence
    from agent_memory_lab.authentication import AgentProvider
    if (type(expected_native_processes) is not int or expected_native_processes not in (2, 3)
            or type(phase) is not AgentPhaseEvidence
            or type(outer_session_id) is not str or not outer_session_id.strip()
            or type(position_session_id) is not str or not position_session_id.strip()
            or outer_session_id != position_session_id
            or phase.attempt_id != attempt_id or phase.grant_id != f"{attempt_id}:grant"
            or phase.resolved_agent_phase_timeout_seconds != 900
            or abs(phase.agent_deadline_monotonic - phase.agent_started_monotonic - 900) > 0.000001
            or phase.agent_ended_monotonic > phase.agent_deadline_monotonic
            or phase.exit_reason is not AgentPhaseExitReason.NORMAL or phase.grant_state is not AttemptGrantState.REVOKED
            or not all((phase.evidence_segment_sealed, phase.transcript_segment_sealed, phase.usage_segment_sealed,
                phase.environment_quiescent, phase.streams_drained))
            or phase.active_request_count_at_seal != 0 or phase.gateway_active_request_count_at_seal != 0
            or len(phase.process_transcript) != expected_native_processes or type(phase.authoritative_gateway_close) is not AuthoritativeGatewayCloseEvidence
            or phase.model_usage.usage_observed is not True or not 1 <= phase.model_usage.model_request_count <= 100):
        return {"status": "unavailable_or_invalid"}
    close = phase.authoritative_gateway_close
    if (close.attempt_id != attempt_id or close.grant_id != phase.grant_id
            or close.coding_task_id != coding_task_id or close.provider is not AgentProvider.CODEX
            or close.process_active_count_at_seal != 0 or close.model_active_request_count_at_seal != 0
            or close.oauth_active_request_count_at_seal != 0 or close.raw_provider_output_persisted is not False
            or not all((close.agent_process_streams_drained, close.model_gateway_streams_drained, close.oauth_gateway_streams_drained))
            or close.model_request_count != phase.model_usage.model_request_count
            or not all((close.gateway_policy_compliant, close.model_usage_segment_sealed, close.oauth_usage_segment_sealed))):
        return {"status": "unavailable_or_invalid"}
    try:
        model_policy = json.loads(close.attempt_gateway_policy_canonical_json)["model"]
        requests, concurrency = model_policy["max_provider_requests_per_attempt"], model_policy["max_concurrent_provider_requests"]
        if type(requests) is not int or requests != 100 or type(concurrency) is not int or concurrency != 4:
            return {"status": "unavailable_or_invalid"}
    except (ValueError, TypeError, KeyError):
        return {"status": "unavailable_or_invalid"}
    records = []
    for index, item in enumerate(phase.process_transcript):
        if (len(item.arguments) < 2 or item.arguments[-2] != "--" or item.exit_code != 0
                or item.sequence_number != index + 1 or item.started_monotonic < phase.agent_started_monotonic
                or item.ended_monotonic > phase.agent_ended_monotonic
                or item.error_kind is not None or item.output_evidence is None or not item.output_evidence.lifecycle_proven):
            return {"status": "unavailable_or_invalid"}
        records.append({"sequence_number": item.sequence_number, "exit_code": item.exit_code,
            "input_sha256": _sha(item.arguments[-1]), "input_bytes": len(item.arguments[-1].encode()),
            "started_monotonic": item.started_monotonic, "ended_monotonic": item.ended_monotonic,
            "lifecycle_proven": True})
    if any(previous["ended_monotonic"] > following["started_monotonic"]
           for previous, following in zip(records, records[1:])):
        return {"status": "unavailable_or_invalid"}
    return {"schema": "rsi-memory-v1.workflow-shared-phase-evidence/v1", "status": "observed",
        "attempt_id": attempt_id, "grant_id": phase.grant_id, "outer_session_id": outer_session_id,
        "coding_task_id": close.coding_task_id, "provider": close.provider.value,
        "model_runtime_observation_content_sha256": close.model_runtime_observation_content_sha256,
        "resolved_agent_phase_timeout_seconds": phase.resolved_agent_phase_timeout_seconds,
        "agent_started_monotonic": phase.agent_started_monotonic, "agent_deadline_monotonic": phase.agent_deadline_monotonic,
        "agent_ended_monotonic": phase.agent_ended_monotonic,
        "grant_state_transitions": [v.value for v in phase.grant_state_transitions],
        "grant_revoked": True, "streams_drained": True, "environment_quiescent": True,
        "transcript_segment_sealed": True, "usage_segment_sealed": True, "gateway_policy_compliant": True,
        "model_usage_segment_sealed": True, "oauth_usage_segment_sealed": True,
        "max_provider_requests_per_attempt": requests, "max_concurrent_provider_requests": concurrency,
        "active_request_count_at_seal": 0, "gateway_active_request_count_at_seal": 0,
        "process_active_count_at_seal": close.process_active_count_at_seal,
        "model_active_request_count_at_seal": close.model_active_request_count_at_seal,
        "oauth_active_request_count_at_seal": close.oauth_active_request_count_at_seal,
        "agent_process_streams_drained": close.agent_process_streams_drained,
        "model_gateway_streams_drained": close.model_gateway_streams_drained,
        "oauth_gateway_streams_drained": close.oauth_gateway_streams_drained,
        "raw_provider_output_persisted": close.raw_provider_output_persisted,
        "model_request_count": phase.model_usage.model_request_count, "usage_observed": phase.model_usage.usage_observed,
        "transcripts": records}
