"""Finite versioned instruction conditions, separate from effort and memory."""
from dataclasses import dataclass, replace
import hashlib
import json
from pathlib import Path
import threading
from types import MappingProxyType

from agent_memory_lab.interfaces.coding_agent import CodingAgent, CodingTaskSession
from agent_memory_lab.models.agent import AgentPhaseRequest, StartCodingTaskSessionRequest

POLICY_ID = "generic-self-review-v1"
POLICY_TEXT = (
    "Before your final response, review your changes against the user's request and the repository's public guidance. "
    "Check the behavior affected by your changes, including ordinary inputs, boundary cases, and existing behavior. "
    "Use available local checks when useful, correct problems you identify, and inspect the final diff for accidental changes. "
    "Do not bypass or weaken checks. Keep this work within the existing time and tool limits, and state unresolved uncertainty accurately."
)
POLICY_SHA256 = hashlib.sha256(POLICY_TEXT.encode()).hexdigest()
POLICY_SELECTION = {"policy_id": POLICY_ID, "sha256": POLICY_SHA256}
_OPEN = "[Agent policy: generic-self-review-v1]"
_CLOSE = "[/Agent policy: generic-self-review-v1]"
POLICY_SUFFIX = "\n\n" + _OPEN + "\n" + POLICY_TEXT + "\n" + _CLOSE
_RECEIPT_SCHEMA = "rsi-memory-v1.agent-policy-application-receipt/v1"
_NATIVE_PAIRS = {
    "codex01591-none-v1": ("codex-sol61-medium-cli01591", "medium"),
    "codex01591-high-none-v1": ("codex-sol61-high-cli01591", "high"),
    "codex01591-xhigh-none-v1": ("codex-sol61-xhigh-cli01591", "high"),
    "codex01591-max-none-v1": ("codex-sol61-max-cli01591", "high"),
}

LOCAL_VALIDATION_POLICY_ID = "generic-local-validation-v1"
LOCAL_VALIDATION_POLICY_TEXT = (
    "Start by inspecting the current repository and turning the user's requested behavior into a small executable local check. "
    "Run the check before changing production code so it demonstrates the problem. "
    "Then implement the change and rerun that check together with relevant existing tests, using the repository's documented environment. "
    "Inspect the final diff and resolve any remaining failures you caused. "
    "Preserve the requested scope and existing behavior; do not weaken, skip, or bypass checks to obtain a pass. "
    "Keep this work within the existing time and tool limits. "
    "In the final response, report the checks actually run and any unresolved uncertainty."
)
LOCAL_VALIDATION_POLICY_SHA256 = hashlib.sha256(LOCAL_VALIDATION_POLICY_TEXT.encode()).hexdigest()
LOCAL_VALIDATION_POLICY_SELECTION = {
    "policy_id": LOCAL_VALIDATION_POLICY_ID, "sha256": LOCAL_VALIDATION_POLICY_SHA256}
LOCAL_VALIDATION_POLICY_SUFFIX = ("\n\n[Agent policy: generic-local-validation-v1]\n"
    + LOCAL_VALIDATION_POLICY_TEXT + "\n[/Agent policy: generic-local-validation-v1]")


DISCRIMINATING_CHECKS_POLICY_ID = "generic-discriminating-checks-v1"
DISCRIMINATING_CHECKS_POLICY_TEXT = (
    "Inspect the public request and repository before choosing a fix. Identify at most two plausible explanations "
    "of the observed problem; do not invent alternatives when the evidence supports only one. For each, state a "
    "concise observable prediction and its source in the public request, documentation, or unchanged code. Choose "
    "the smallest local check that distinguishes the explanations and run it before editing production code. Use "
    "its actual result to select a minimal change; do not stack speculative fixes. Limit diagnosis to three "
    "focused probes and one revision of the explanation, reserving at least the final quarter of the available "
    "time for implementation and verification. If local evidence cannot distinguish the explanations, record that "
    "uncertainty and proceed with the smallest publicly supported change. After editing, rerun the distinguishing "
    "check and relevant existing tests, and inspect the diff. Preserve the requested behavior and existing "
    "checks; do not weaken, skip, or bypass tests to obtain a pass. Stay within the existing time and tool "
    "limits, and report only checks actually run and unresolved uncertainty."
)
DISCRIMINATING_CHECKS_POLICY_SHA256 = hashlib.sha256(DISCRIMINATING_CHECKS_POLICY_TEXT.encode()).hexdigest()
DISCRIMINATING_CHECKS_POLICY_SELECTION = {
    "policy_id": DISCRIMINATING_CHECKS_POLICY_ID, "sha256": DISCRIMINATING_CHECKS_POLICY_SHA256}
DISCRIMINATING_CHECKS_POLICY_SUFFIX = ("\n\n[Agent policy: generic-discriminating-checks-v1]\n"
    + DISCRIMINATING_CHECKS_POLICY_TEXT + "\n[/Agent policy: generic-discriminating-checks-v1]")


CONTRACT_CONTRASTS_POLICY_ID = "generic-contract-contrasts-v1"
CONTRACT_CONTRASTS_POLICY_TEXT = (
    "Before editing production code, turn the public request and repository guidance into a small set of behavior "
    "obligations: the requested change, a contrasting or boundary case, and existing behavior that must remain "
    "intact. Fix the expected result for each from the public contract or an independent small calculation, not "
    "from the implementation you are about to change. Choose a compact set of local checks covering these "
    "obligations, and set aside one preselected contrast until after the first implementation. Implement one "
    "coherent minimal change, run the development checks, then run the set-aside contrast to challenge the "
    "result. If it contradicts the public contract, correct the implementation rather than changing expectations "
    "to match it. Keep the set small enough to reserve time for relevant existing tests and final diff "
    "inspection. Preserve the requested scope and existing checks; do not weaken, skip, or bypass tests to obtain "
    "a pass. Stay within the existing time and tool limits, and report which obligations were checked and which "
    "remain uncertain."
)
CONTRACT_CONTRASTS_POLICY_SHA256 = hashlib.sha256(CONTRACT_CONTRASTS_POLICY_TEXT.encode()).hexdigest()
CONTRACT_CONTRASTS_POLICY_SELECTION = {
    "policy_id": CONTRACT_CONTRASTS_POLICY_ID, "sha256": CONTRACT_CONTRASTS_POLICY_SHA256}
CONTRACT_CONTRASTS_POLICY_SUFFIX = ("\n\n[Agent policy: generic-contract-contrasts-v1]\n"
    + CONTRACT_CONTRASTS_POLICY_TEXT + "\n[/Agent policy: generic-contract-contrasts-v1]")

_CLAUDE_LOW_PROFILE_ID = "claude-sonnet5-low"
_CLAUDE_LOW_PARAMETERS = {"effort": "low", "max_tokens": 32000, "thinking_type": "adaptive"}
_NONE_EXPERIENCE_FRAME = ("\n\nPrior source experience follows. Verify its "
    "scope against this task before using it; preserve existing behavior.\n")
_CLAUDE_LOW_PY39_GUIDANCE = ("The diagnostic solver image provides Python 3.9 with public test dependencies. "
    "For this historical repository, use python3.9 -m pytest for visible tests. "
    "Do not change production code to work around the default Python 3.11 interpreter.")
_NONE_RENDERING_SEPARATOR = "\n\n"
NONE_RENDERING_ID = "clean-none-context-v1"
_NONE_RENDERING_DEFINITION = {"schema": "rsi-memory-v1.none-prompt-rendering/v1",
    "rendering_id": NONE_RENDERING_ID, "composition": "P+S+G", "separator": "two_newlines",
    "separator_sha256": hashlib.sha256(_NONE_RENDERING_SEPARATOR.encode()).hexdigest(),
    "separator_bytes": len(_NONE_RENDERING_SEPARATOR.encode()),
    "suppressed_frame_count": 2,
    "frame_sha256": hashlib.sha256(_NONE_EXPERIENCE_FRAME.encode()).hexdigest(),
    "frame_bytes": len(_NONE_EXPERIENCE_FRAME.encode()),
    "guidance_sha256": hashlib.sha256(_CLAUDE_LOW_PY39_GUIDANCE.encode()).hexdigest(),
    "guidance_bytes": len(_CLAUDE_LOW_PY39_GUIDANCE.encode())}
NONE_RENDERING_SELECTION = {"rendering_id": NONE_RENDERING_ID,
    "sha256": hashlib.sha256(json.dumps(_NONE_RENDERING_DEFINITION,
        sort_keys=True, separators=(",", ":")).encode()).hexdigest()}


def none_rendering_descriptor(selection):
    if type(selection) is not dict or selection != NONE_RENDERING_SELECTION:
        raise ValueError("unsupported finite NONE prompt rendering")
    return {**_NONE_RENDERING_DEFINITION, "sha256": NONE_RENDERING_SELECTION["sha256"]}


@dataclass(frozen=True)
class _PolicySpec:
    policy_id: str
    text: str
    sha256: str
    suffix: str
    native_pairs: tuple

    @property
    def selection(self):
        return {"policy_id": self.policy_id, "sha256": self.sha256}


_POLICY_SPECS = MappingProxyType({
    POLICY_ID: _PolicySpec(POLICY_ID, POLICY_TEXT, POLICY_SHA256, POLICY_SUFFIX,
        tuple(_NATIVE_PAIRS.items())),
    DISCRIMINATING_CHECKS_POLICY_ID: _PolicySpec(DISCRIMINATING_CHECKS_POLICY_ID,
        DISCRIMINATING_CHECKS_POLICY_TEXT, DISCRIMINATING_CHECKS_POLICY_SHA256,
        DISCRIMINATING_CHECKS_POLICY_SUFFIX,
        (("codex01591-none-v1", ("codex-sol61-medium-cli01591", "medium")),)),
    CONTRACT_CONTRASTS_POLICY_ID: _PolicySpec(CONTRACT_CONTRASTS_POLICY_ID,
        CONTRACT_CONTRASTS_POLICY_TEXT, CONTRACT_CONTRASTS_POLICY_SHA256,
        CONTRACT_CONTRASTS_POLICY_SUFFIX,
        (("codex01591-none-v1", ("codex-sol61-medium-cli01591", "medium")),)),
    LOCAL_VALIDATION_POLICY_ID: _PolicySpec(LOCAL_VALIDATION_POLICY_ID,
        LOCAL_VALIDATION_POLICY_TEXT, LOCAL_VALIDATION_POLICY_SHA256, LOCAL_VALIDATION_POLICY_SUFFIX,
        (("codex01591-max-none-v1", ("codex-sol61-max-cli01591", "high")),
         ("codex01591-astra-max-none-v1", ("codex-astra-max-cli01591", "high")))),
})


def _sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def _selection(selection):
    if (type(selection) is not dict or set(selection) != {"policy_id", "sha256"}
            or type(selection.get("policy_id")) is not str
            or type(selection.get("sha256")) is not str):
        raise ValueError("unsupported versioned agent policy")
    spec = _POLICY_SPECS.get(selection["policy_id"])
    if spec is None or selection != spec.selection:
        raise ValueError("unsupported versioned agent policy")
    return spec


def policy_suffix(selection):
    """Return only the exact registered selected suffix, also used by reporting."""
    return _selection(selection).suffix


def policy_descriptor(selection):
    spec = _selection(selection)
    return {"schema": "rsi-memory-v1.versioned-agent-policy/v1", **selection,
        "text_bytes": len(spec.text.encode()), "suffix_sha256": _sha(spec.suffix),
        "placement": "append_once_to_paired_initial_input", "single_native_process": True,
        "prompt_policy_changed": True, "source_memory": False,
        "self_review_performance": "not_inferred_from_instruction_presence"}


def validate_agent_policy_config(config):
    if "none_prompt_rendering" in config:
        none_rendering_descriptor(config["none_prompt_rendering"])
        finite_profile = (config.get("profile_id") == _CLAUDE_LOW_PROFILE_ID
            or (config.get("profile_id") == "codex-sol61-medium-cli01591"
                and config.get("native_client") == "codex01591-none-v1"))
        if (not finite_profile
                or config.get("agent_policy") != CONTRACT_CONTRASTS_POLICY_SELECTION):
            raise ValueError("clean NONE rendering requires a finite Claude LOW or Codex MEDIUM contract condition")
    if "agent_policy" not in config:
        return
    spec = _selection(config["agent_policy"])
    if config.get("profile_id") == _CLAUDE_LOW_PROFILE_ID:
        if (spec.policy_id != CONTRACT_CONTRASTS_POLICY_ID
                or any(k in config for k in ("native_client", "native_client_solver_lock"))
                or (config.get("source_seconds"), config.get("reader_seconds"), config.get("idle_seconds"),
                    config.get("evaluation_seconds"), config.get("source_attempts")) != (900, 900, 800, 120, 2)
                or config.get("source_trace", False) is not False
                or any(k in config for k in ("source_package", "task_environment"))
                or type(config.get("cells")) is not list or not config["cells"]
                or any(type(row) is not dict or row.get("role") != "calibration" or row.get("arm") != "none"
                    or row.get("scenario_id") != "swe-context-sympy-10" or row.get("task_id") != "rel-19484"
                    or any(k in row for k in ("memory", "memory_control")) for row in config["cells"])):
            raise ValueError("agent policy requires exact Claude LOW fixed900 NONE scope without a native override")
        return
    pair = dict(spec.native_pairs).get(config.get("native_client")) if type(config.get("native_client")) is str else None
    if (pair is None or config.get("profile_id") != pair[0]
            or type(config.get("native_client_solver_lock")) is not dict
            or (config.get("source_seconds"), config.get("reader_seconds"), config.get("idle_seconds"),
                config.get("evaluation_seconds"), config.get("source_attempts")) != (900, 900, 800, 120, 2)
            or config.get("source_trace", False) is not False
            or any(k in config for k in ("source_package", "task_environment"))
            or type(config.get("cells")) is not list or not config["cells"]
            or any(type(row) is not dict or row.get("role") != "calibration" or row.get("arm") != "none"
                or row.get("scenario_id") != "swe-context-sympy-10" or row.get("task_id") != "rel-19484"
                or any(k in row for k in ("memory", "memory_control")) for row in config["cells"])):
        raise ValueError("agent policy requires a finite Codex01591 fixed900 NONE condition")


def _claude_low_runtime_profile(profile):
    from agent_memory_lab.experiment_orchestrator.pandas_probe_policy import claude_explicit_profile
    if not claude_explicit_profile(profile):
        return False
    model = profile.attempt_gateway_policy.model
    parameters = {p.name: p.value for p in profile.model_runtime.model_request_parameters}
    return (profile.coding_agent_id == "claude-code"
        and profile.model_runtime.requested_model_id == profile.model_runtime.resolved_model_id == "claude-sonnet-5"
        and parameters == _CLAUDE_LOW_PARAMETERS and type(parameters["max_tokens"]) is int
        and type(model.max_provider_requests_per_attempt) is int and model.max_provider_requests_per_attempt == 100
        and type(model.max_concurrent_provider_requests) is int and model.max_concurrent_provider_requests == 4)


def _codex_clean_runtime_profile(profile):
    from agent_memory_lab.experiment_orchestrator.pandas_probe_policy import sol61_medium_profile
    try:
        if not sol61_medium_profile(profile):
            return False
    except ValueError:
        return False
    model = profile.attempt_gateway_policy.model
    return (profile.sidecar_program.server_source.count("// aml-codex01591-none-v1\n") == 1
        and {p.name: p.value for p in profile.model_runtime.model_request_parameters} == {
            "parallel_tool_calls": False, "reasoning_context": "all_turns", "reasoning_effort": "medium", "verbosity": "low"}
        and type(model.max_provider_requests_per_attempt) is int and model.max_provider_requests_per_attempt == 100
        and type(model.max_concurrent_provider_requests) is int and model.max_concurrent_provider_requests == 4)


def require_agent_policy_execution(wrapper, *, task, source, memory, memory_text, success_capture,
        allow_source_memory, delivery, native_client_id, plan, diagnostic_idle_seconds=800,
        runtime_profile=None):
    if type(wrapper) is not AgentPolicyWrapper:
        raise ValueError("agent policy execution requires the exact policy wrapper")
    spec = _selection(wrapper.selection)
    if wrapper.none_prompt_rendering is not None and plan.agent_id != "claude-code":
        if (spec.policy_id != CONTRACT_CONTRASTS_POLICY_ID or plan.agent_id != "codex"
                or native_client_id != "codex01591-none-v1" or plan.reader_effort != "medium"
                or not _codex_clean_runtime_profile(runtime_profile)):
            raise ValueError("clean NONE rendering requires the finite Claude LOW or Codex MEDIUM contract condition")
    if plan.agent_id == "claude-code":
        if (wrapper.agent_policy_id != CONTRACT_CONTRASTS_POLICY_ID
                or spec.policy_id != CONTRACT_CONTRASTS_POLICY_ID or native_client_id is not None
                or plan.reader_effort != "high" or not _claude_low_runtime_profile(runtime_profile)
                or diagnostic_idle_seconds != 800
                or (plan.source_timeout_seconds, plan.reader_timeout_seconds, plan.evaluation_timeout_seconds,
                    plan.source_max_attempts) != (900, 900, 120, 2)
                or task.scenario_id != "swe-context-sympy-10" or task.coding_task_id != "rel-19484"
                or source is not False or memory is not None or memory_text is not None
                or success_capture is not False or allow_source_memory is not False):
            raise ValueError("agent policy execution requires trusted Claude Sonnet5 LOW and fixed900 NONE scope")
        from agent_memory_lab.experiment_orchestrator.memory_probe_timing import ProbeTimingDelivery, ProbeReadTiming
        if (type(delivery) is not ProbeTimingDelivery or delivery.spec.timing is not ProbeReadTiming.TASK_START
                or delivery.spec.memory_text is not None or delivery.prompt_suffix != ""):
            raise ValueError("agent policy requires original prompt-neutral task-start NONE delivery")
        return
    pair = dict(spec.native_pairs).get(native_client_id) if type(native_client_id) is str else None
    if (wrapper.agent_policy_id != spec.policy_id or pair is None
            or plan.agent_id != "codex" or plan.reader_effort != pair[1]
            or diagnostic_idle_seconds != 800
            or (plan.source_timeout_seconds, plan.reader_timeout_seconds, plan.evaluation_timeout_seconds,
                plan.source_max_attempts) != (900, 900, 120, 2)
            or task.scenario_id != "swe-context-sympy-10" or task.coding_task_id != "rel-19484"
            or source is not False or memory is not None or memory_text is not None
            or success_capture is not False or allow_source_memory is not False):
        raise ValueError("agent policy execution must preserve finite fixed900 task and NONE scope")
    from agent_memory_lab.experiment_orchestrator.memory_probe_timing import ProbeTimingDelivery, ProbeReadTiming
    if (type(delivery) is not ProbeTimingDelivery or delivery.spec.timing is not ProbeReadTiming.TASK_START
            or delivery.spec.memory_text is not None or delivery.prompt_suffix != ""):
        raise ValueError("agent policy requires original prompt-neutral task-start NONE delivery")


def apply_agent_policy(agent, selection, observe=None):
    """Public paired path, also required for prospective native qualification.

    This generic instruction adapter does not construct native argv or inspect
    task content. Main-condition scope is checked before activation separately.
    """
    spec = _selection(selection)
    if not isinstance(agent, CodingAgent) or (observe is not None and not callable(observe)):
        raise TypeError("agent policy needs a CodingAgent and optional receipt observer")
    return _PolicyAgent(agent, observe, spec)


def require_none_rendering_runtime(wrapper, *, image, frozen_image, public_solver_hint, native_client_id=None):
    """Reject an unexpected composition geometry before workspace/activation."""
    from agent_memory_lab.execution.container_image_admission import TrustedContainerImageAdmission
    expected_image = ("sha256:782cacda4d45d4ec3430a31fecc46bad31421e6a7c33d8439001eb67ef118a41"
        if native_client_id is None else
        "sha256:77a8902d8bcb2264a9b02a4b408eabc3bc9d02b53bf3eb65f5eb93fa29537858"
        if native_client_id == "codex01591-none-v1" else None)
    if (type(wrapper) is not AgentPolicyWrapper or wrapper.none_prompt_rendering is None
            or type(image) is not TrustedContainerImageAdmission
            or type(frozen_image) is not TrustedContainerImageAdmission
            or expected_image is None or image.image_content_id != expected_image
            or image.image_content_id == frozen_image.image_content_id
            or image.platform != "linux/arm64" or public_solver_hint is not None):
        raise ValueError("clean NONE rendering requires its finite derived client image and default guidance")


class _CleanNoneAgent(CodingAgent):
    def __init__(self, delegate, guidance, descriptor, observe):
        if (not isinstance(delegate, CodingAgent) or type(guidance) is not str
                or guidance != _CLAUDE_LOW_PY39_GUIDANCE):
            raise ValueError("clean NONE rendering requires exact nonempty trusted Python3.9 guidance")
        self.delegate, self.guidance = delegate, guidance
        self.descriptor, self.observe, self.started = descriptor, observe, False

    @property
    def capabilities(self):
        return self.delegate.capabilities

    @property
    def setup_renderer(self):
        return self.delegate.setup_renderer

    def start_coding_task_session(self, request):
        if self.started or type(request) is not StartCodingTaskSessionRequest:
            raise ValueError("clean NONE rendering admits one typed original session")
        self.started = True
        original, guidance = request.initial_input, self.guidance
        clean = original + _NONE_RENDERING_SEPARATOR + guidance
        counterfactual = original + _NONE_EXPERIENCE_FRAME + _NONE_EXPERIENCE_FRAME + guidance
        delegate = self.delegate.start_coding_task_session(replace(request, initial_input=clean))
        facts = {"schema": "rsi-memory-v1.none-prompt-rendering-receipt/v1", "rendering": self.descriptor,
            "run_id": request.benchmark_run_id, "scenario_id": request.scenario_id,
            "coding_task_id": request.coding_task_id, "task_position": request.task_position,
            "agent_session_id": delegate.agent_session_id, "attempt_id": None,
            "original_input_sha256": _sha(original), "original_input_bytes": len(original.encode()),
            "guidance_sha256": _sha(guidance), "guidance_bytes": len(guidance.encode()),
            "separator_sha256": _sha(_NONE_RENDERING_SEPARATOR), "separator_bytes": len(_NONE_RENDERING_SEPARATOR.encode()),
            "frame_sha256": _sha(_NONE_EXPERIENCE_FRAME), "frame_bytes": len(_NONE_EXPERIENCE_FRAME.encode()),
            "suppressed_frame_count": 2,
            "counterfactual_framed_input_sha256": _sha(counterfactual),
            "counterfactual_framed_input_bytes": len(counterfactual.encode()),
            "clean_input_sha256": _sha(clean), "clean_input_bytes": len(clean.encode()),
            "session_start_input_sha256": _sha(clean), "session_start_input_bytes": len(clean.encode()),
            "original_task_preserved": clean.startswith(original), "guidance_preserved": True,
            "render_count": 1, "phase_call_count": 0, "initial_phase_request_observed": False,
            "application_status": "session_start_only",
            "scope": "Trusted structural P+S+G composition with S exactly two newlines. P+F+F+G bytes are counterfactual, not an observed historical input; no provider-wire or workflow-compliance claim."}
        session = _PolicySession(delegate, original, clean, self.observe, facts)
        session._emit()
        return session


class _PolicyAgent(CodingAgent):
    def __init__(self, delegate, observe, spec):
        self.delegate, self.observe, self._spec = delegate, observe, spec

    @property
    def capabilities(self):
        return self.delegate.capabilities

    @property
    def setup_renderer(self):
        return self.delegate.setup_renderer

    def start_coding_task_session(self, request):
        if type(request) is not StartCodingTaskSessionRequest:
            raise TypeError("agent policy requires a typed session request")
        baseline = request.initial_input
        if any(spec.text in baseline or ("[Agent policy: " + spec.policy_id + "]") in baseline
                or ("[/Agent policy: " + spec.policy_id + "]") in baseline
                for spec in _POLICY_SPECS.values()):
            raise ValueError("agent policy already present in initial input")
        composed = baseline + self._spec.suffix
        delegate = self.delegate.start_coding_task_session(replace(request, initial_input=composed))
        facts = {"schema": _RECEIPT_SCHEMA, "policy": policy_descriptor(self._spec.selection),
            "run_id": request.benchmark_run_id, "scenario_id": request.scenario_id,
            "coding_task_id": request.coding_task_id, "task_position": request.task_position,
            "agent_session_id": delegate.agent_session_id, "attempt_id": None,
            "baseline_input_sha256": _sha(baseline), "baseline_input_bytes": len(baseline.encode()),
            "session_start_input_sha256": _sha(composed), "session_start_input_bytes": len(composed.encode()),
            "original_prefix_preserved": composed.startswith(baseline), "policy_append_count": 1,
            "policy_at_session_start": True, "initial_phase_request_observed": False,
            "phase_call_count": 0, "application_status": "session_start_only",
            "scope": "Observed public paired-input transformation, not proof of model self-review or wire behavior."}
        session = _PolicySession(delegate, baseline, composed, self.observe, facts)
        session._emit()
        return session


class _PolicySession(CodingTaskSession):
    def __init__(self, delegate, baseline, composed, observe, facts):
        self.delegate, self.baseline, self.composed = delegate, baseline, composed
        self.observe, self.facts, self.first = observe, facts, True

    @property
    def agent_session_id(self):
        return self.delegate.agent_session_id

    def _emit(self):
        if self.observe is not None:
            try:
                self.observe(json.loads(json.dumps(self.facts)))
            except Exception:
                # Proof failure is never solver success, but must not replace
                # the delegate's result, original exception, or local cleanup.
                self.facts["receipt_recording_failed"] = True

    def run_agent_phase(self, request, transport):
        if (not self.first or type(request) is not AgentPhaseRequest
                or request.input_text != self.baseline or request.public_feedback is not None
                or (request.attempt_policy.agent_phase_timeout_seconds,
                    request.attempt_policy.max_attempts_per_coding_task) != (900, 1)):
            raise ValueError("agent policy admits one original initial phase within900 and one formal attempt")
        self.first = False  # A failed delegate never enables a retry/rescue phase.
        self.facts.update(attempt_id=request.attempt_id, initial_phase_request_observed=True,
            initial_phase_input_sha256=_sha(self.composed), phase_call_count=1,
            paired_input_hashes_match=_sha(self.composed) == self.facts["session_start_input_sha256"],
            application_status="paired_initial_request_observed")
        self._emit()
        try:
            result = self.delegate.run_agent_phase(replace(request, input_text=self.composed), transport)
        except BaseException:
            self.facts.update(delegate_failed=True)
            self._emit()
            raise
        self.facts.update(delegate_result_returned=True)
        self._emit()
        return result

    def finalize(self, request, transport):
        result = self.delegate.finalize(request, transport)
        self.facts.update(local_finalization_returned=True)
        self._emit()
        return result


class AgentPolicyWrapper:
    """Per-cell composition with a trusted-host application receipt, never candidate data."""

    @property
    def agent_policy_id(self):
        return self._spec.policy_id

    @property
    def selection(self):
        return self._spec.selection

    @property
    def none_prompt_rendering(self):
        return None if self._rendering is None else dict(self._rendering)

    def __init__(self, selection, diagnostic_wrapper, *, receipt_path,
            none_prompt_rendering=None, rendering_receipt_path=None):
        spec = _selection(selection)
        if not callable(diagnostic_wrapper) or not isinstance(receipt_path, Path) or not receipt_path.is_absolute():
            raise TypeError("policy wrapper needs diagnostic composition and absolute host receipt path")
        if receipt_path.exists():
            raise ValueError("agent policy receipt already exists; use a fresh cell")
        if none_prompt_rendering is not None:
            none_rendering_descriptor(none_prompt_rendering)
            if (spec.policy_id != CONTRACT_CONTRASTS_POLICY_ID
                    or not isinstance(rendering_receipt_path, Path) or not rendering_receipt_path.is_absolute()
                    or rendering_receipt_path == receipt_path or rendering_receipt_path.exists()):
                raise ValueError("clean NONE rendering needs the same contract policy and a fresh separate host receipt")
        elif rendering_receipt_path is not None:
            raise ValueError("a rendering receipt path requires the finite rendering opt-in")
        self._spec, self.diagnostic_wrapper = spec, diagnostic_wrapper
        self.receipt_path, self._lock = receipt_path, threading.Lock()
        self._rendering = None if none_prompt_rendering is None else dict(none_prompt_rendering)
        self.rendering_receipt_path, self._rendering_agent_created = rendering_receipt_path, False

    def _record(self, facts):
        # Full receipts cross a worker boundary via this harness-owned host file.
        # The native container receives no host mount for this path or raw input.
        with self._lock:
            self.receipt_path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.receipt_path.with_suffix(".tmp")
            temporary.write_text(json.dumps(facts, indent=2) + "\n")
            temporary.replace(self.receipt_path)

    def __call__(self, agent):
        return self.diagnostic_wrapper(apply_agent_policy(agent, self.selection, self._record))

    def _record_rendering(self, facts):
        with self._lock:
            self.rendering_receipt_path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.rendering_receipt_path.with_suffix(".tmp")
            temporary.write_text(json.dumps(facts, indent=2) + "\n")
            temporary.replace(self.rendering_receipt_path)

    def render_none_agent(self, agent, guidance):
        if self._rendering is None or self._rendering_agent_created:
            raise ValueError("clean NONE rendering requires one selected structural composition")
        rendered = _CleanNoneAgent(agent, guidance, none_rendering_descriptor(self._rendering), self._record_rendering)
        self._rendering_agent_created = True
        return rendered

    def metadata(self):
        configured = {"configured": policy_descriptor(self.selection),
            "receipt_path": str(self.receipt_path), "application_status": "not_observed"}
        try:
            raw = self.receipt_path.read_bytes()
            if len(raw) > 65536:
                raise ValueError("agent policy receipt exceeds metadata bound")
            receipt = json.loads(raw)
            if (type(receipt) is not dict or receipt.get("schema") != _RECEIPT_SCHEMA
                    or receipt.get("policy") != configured["configured"]):
                raise ValueError("agent policy receipt identity differs")
            configured.update(receipt_sha256=hashlib.sha256(raw).hexdigest(), observed_receipt=receipt,
                application_status=receipt.get("application_status", "not_observed"))
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError):
            configured["application_status"] = "receipt_invalid_or_unavailable"
        if self._rendering is not None:
            rendering = {"configured": none_rendering_descriptor(self._rendering),
                "receipt_path": str(self.rendering_receipt_path), "application_status": "not_observed"}
            try:
                raw = self.rendering_receipt_path.read_bytes()
                if len(raw) > 65536:
                    raise ValueError("NONE rendering receipt exceeds metadata bound")
                receipt = json.loads(raw)
                if (type(receipt) is not dict or receipt.get("schema") != "rsi-memory-v1.none-prompt-rendering-receipt/v1"
                        or receipt.get("rendering") != rendering["configured"]):
                    raise ValueError("NONE rendering receipt identity differs")
                rendering.update(receipt_sha256=hashlib.sha256(raw).hexdigest(), observed_receipt=receipt,
                    application_status=receipt.get("application_status", "not_observed"))
            except FileNotFoundError:
                pass
            except (OSError, ValueError, TypeError):
                rendering["application_status"] = "receipt_invalid_or_unavailable"
            configured["none_prompt_rendering"] = rendering
        return configured
