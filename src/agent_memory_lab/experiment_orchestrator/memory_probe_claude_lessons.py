"""Finite Claude LOW lesson reader; no historical NONE or hook admission reused.

This module composes the paired native input. The separate Messages delivery
observer must independently establish its unchanged upstream-bound text.
"""
from __future__ import annotations

from dataclasses import fields, replace
import hashlib
import json
import os
from pathlib import Path
import re
import threading

from agent_memory_lab.authentication import AgentProvider
from agent_memory_lab.execution.container_image_admission import TrustedContainerImageAdmission
from agent_memory_lab.experiment_orchestrator.formal_admission import FormalAgentRuntime
from agent_memory_lab.experiment_orchestrator.memory_probe_agent_policy import (
    CONTRACT_CONTRASTS_POLICY_SELECTION, CONTRACT_CONTRASTS_POLICY_SUFFIX,
    NONE_RENDERING_SELECTION, _CLAUDE_LOW_PY39_GUIDANCE,
)
from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import TransferableLessonMemory
from agent_memory_lab.experiment_orchestrator.memory_probe_protocol import ProbePlan, ProbeTask
from agent_memory_lab.experiment_orchestrator.pandas_probe_policy import claude_explicit_profile
from agent_memory_lab.implementations.agents.claude_code.agent import ClaudeCodeAgent
from agent_memory_lab.interfaces.coding_agent import CodingAgent, CodingTaskSession
from agent_memory_lab.model_gateway.profile import (
    ProductionGatewayProfile, production_gateway_profile_content_sha256,
)
from agent_memory_lab.model_gateway.runtime import GatewaySidecarProgram
from agent_memory_lab.models.agent import AgentPhaseRequest, StartCodingTaskSessionRequest

CLIENT_ID = "claude2185-lessons-v1"
PROFILE_ID = "claude-sonnet5-low-lessons-v1"
CLIENT_MARKER = "// aml-claude2185-lessons-v1\n"
RECEIPT_SCHEMA = "rsi-memory-v1.claude-lesson-input-receipt/v1"
WRAPPER_SCHEMA = "rsi-memory-v1.claude-lesson-wrapper/v1"
IMAGE_ID = "sha256:782cacda4d45d4ec3430a31fecc46bad31421e6a7c33d8439001eb67ef118a41"
SOLVER_LOCK_SHA256 = "0ce39e8ceec2df547f63894791c096221d73a793f9e7b4bdb59fb8b757977f0e"
SOLVER_LOCK_PATH = "artifacts/rsi-memory-v1/solver-calibration-20261108-v4-claude-medium-budget900/sonnet5-medium-screen-001/solver-image.lock.json"
CLI_VERSION = "2.1.185 (Claude Code)"
PARAMETERS = {"effort": "low", "max_tokens": 32000, "thinking_type": "adaptive"}
LESSON_VARIANT_ID = "transferable-lesson-v2"
ORIGINAL_CARD_SHA256 = "3fbfa79d6d2f4a879529229932567f9b4c31f627cf2fea0a7e594676c09aafa9"
GUIDANCE = _CLAUDE_LOW_PY39_GUIDANCE
CONTRACT_SUFFIX = CONTRACT_CONTRASTS_POLICY_SUFFIX
BASE_SUFFIX = "\n\n" + GUIDANCE + CONTRACT_SUFFIX
CONTEXT_PREFIX = "\n\n[Transferable lesson: v2]\n"
CONTEXT_SUFFIX = "\n[/Transferable lesson: v2]"
MAX_BODY_BYTES = 6000


def _sha(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _canonical(value) -> str:
    return _sha(json.dumps(value, sort_keys=True, separators=(",", ":"),
                           ensure_ascii=False, allow_nan=False))


def _hexsha(value) -> bool:
    return type(value) is str and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def context_text(body: str | None) -> str | None:
    if body is None:
        return None
    if (type(body) is not str or not body.strip() or "\x00" in body
            or len(body.encode("utf-8")) > MAX_BODY_BYTES):
        raise ValueError("lesson body must be absent or a bounded complete UTF-8 body")
    return CONTEXT_PREFIX + body + CONTEXT_SUFFIX


def base_input(public_input: str) -> str:
    if type(public_input) is not str or not public_input or "\x00" in public_input:
        raise ValueError("original public input must be nonempty text")
    return public_input + BASE_SUFFIX


def compose_input(public_input: str, body: str | None) -> str:
    return base_input(public_input) + (context_text(body) or "")


def base_descriptor() -> dict:
    return {"schema": "rsi-memory-v1.claude-lesson-base/v1", "client_id": CLIENT_ID,
        "profile_id": PROFILE_ID, "policy": dict(CONTRACT_CONTRASTS_POLICY_SELECTION),
        "rendering": dict(NONE_RENDERING_SELECTION), "base_suffix_sha256": _sha(BASE_SUFFIX),
        "base_suffix_bytes": len(BASE_SUFFIX.encode()), "guidance_sha256": _sha(GUIDANCE),
        "guidance_bytes": len(GUIDANCE.encode()), "contract_suffix_sha256": _sha(CONTRACT_SUFFIX),
        "contract_suffix_bytes": len(CONTRACT_SUFFIX.encode()),
        "context_prefix_sha256": _sha(CONTEXT_PREFIX), "context_suffix_sha256": _sha(CONTEXT_SUFFIX)}


def client_plan_matches(client_id, reader_effort) -> bool:
    return (type(client_id) is str and type(reader_effort) is str
            and (client_id, reader_effort) == (CLIENT_ID, "high"))


def task_allowed(scenario_id, task_id) -> bool:
    return ((scenario_id, task_id) == ("swe-context-sympy-10", "rel-19484")
        or (scenario_id == "memory-probe-synthetic-v2"
            and task_id in ("numeric-related-v1", "render-related-python-v1")))


def require_config(config) -> None:
    """Admit only the finite new reader configuration, independently of old NONE."""
    lock = config.get("native_client_solver_lock") if type(config) is dict else None
    integer_fields = ("source_seconds", "reader_seconds", "idle_seconds", "evaluation_seconds", "source_attempts")
    if (type(config) is not dict or config.get("native_client") != CLIENT_ID
            or config.get("profile_id") != PROFILE_ID
            or lock != {"path": SOLVER_LOCK_PATH, "sha256": SOLVER_LOCK_SHA256}
            or any(key in config for key in ("agent_policy", "none_prompt_rendering", "agent_workflow",
                "source_package", "task_environment", "source_trace", "capture_format"))
            or any(type(config.get(key)) is not int for key in integer_fields)
            or tuple(config[key] for key in integer_fields) != (900, 900, 800, 120, 2)
            or type(config.get("cells")) is not list or not 1 <= len(config["cells"]) <= 12):
        raise ValueError("Claude lesson reader requires its exact fixed900 LOW-only configuration")
    for row in config["cells"]:
        if (type(row) is not dict or row.get("role") not in ("calibration", "target")
                or row.get("arm") not in ("none", "matched")
                or not task_allowed(row.get("scenario_id"), row.get("task_id"))
                or "memory_control" in row):
            raise ValueError("Claude lesson reader cell is outside the finite public/original target scope")
        memory = row.get("memory")
        if row["arm"] == "none":
            if "memory" in row:
                raise ValueError("NONE comparator must omit memory provenance")
        elif (type(memory) is not dict or memory.get("variant_id") != LESSON_VARIANT_ID
                or set(memory) != {"variant_id", "cards", "max_bytes", "max_tokens"}
                or type(memory["cards"]) is not list or len(memory["cards"]) != 1
                or type(memory["max_bytes"]) is not int or not 1 <= memory["max_bytes"] <= MAX_BODY_BYTES
                or type(memory["max_tokens"]) is not int or not 1 <= memory["max_tokens"] <= 2048):
            raise ValueError("new Claude reader admits only one frozen default-v2 lesson card")
        if memory is not None:
            card = memory["cards"][0]
            if (type(card) is not dict or set(card) != {"root", "relative_path", "sha256"}
                    or not _hexsha(card["sha256"])
                    or any(type(card[k]) is not str or not card[k] or "\\" in card[k]
                        or Path(card[k]).is_absolute() or ".." in Path(card[k]).parts
                        or Path(card[k]).as_posix() != card[k] for k in ("root", "relative_path"))
                    or Path(card["root"]).parts[:2] != ("artifacts", "rsi-memory-v1")):
                raise ValueError("Claude lesson source requires bounded original root/path/hash provenance")
            if row["scenario_id"] == "swe-context-sympy-10" and card["sha256"] != ORIGINAL_CARD_SHA256:
                raise ValueError("original Claude reader comparison requires the exact frozen3fb source card")


def require_plan(plan, *, client_id, success_capture, capture_format="original-card-v1") -> None:
    if (type(plan) is not ProbePlan or plan.agent_id != "claude-code"
            or not client_plan_matches(client_id, plan.reader_effort)
            or success_capture is not False or capture_format != "original-card-v1"
            or (plan.source_timeout_seconds, plan.reader_timeout_seconds,
                plan.evaluation_timeout_seconds, plan.source_max_attempts,
                plan.capture_timeout_seconds, plan.writer_effort) != (900, 900, 120, 2, 90, "low")):
        raise ValueError("Claude lesson reader requires neutralHIGH fixed900 reader-only plan")


def _profile_matches(profile, *, marked=True) -> bool:
    if not claude_explicit_profile(profile):
        return False
    parameters = {p.name: p.value for p in profile.model_runtime.model_request_parameters}
    policy = profile.attempt_gateway_policy.model
    source = profile.sidecar_program.server_source
    return (profile.coding_agent_id == "claude-code" and profile.provider is AgentProvider.CLAUDE_CODE
        and profile.model_runtime.requested_model_id == profile.model_runtime.resolved_model_id == "claude-sonnet-5"
        and len(profile.model_runtime.model_request_parameters) == 3 and parameters == PARAMETERS
        and type(parameters["max_tokens"]) is int
        and type(policy.max_provider_requests_per_attempt) is int and policy.max_provider_requests_per_attempt == 100
        and type(policy.max_concurrent_provider_requests) is int and policy.max_concurrent_provider_requests == 4
        and (source.startswith(CLIENT_MARKER) and source.count(CLIENT_MARKER) == 1 if marked
             else CLIENT_MARKER not in source))


def is_claude_lesson_profile(profile) -> bool:
    """Recognize only the new finite marked LOW reader profile."""
    return _profile_matches(profile)


def mark_lesson_client_profile(profile):
    if not _profile_matches(profile, marked=False):
        raise ValueError("lesson profile requires exact unmarked Claude Sonnet5 LOW3")
    source = CLIENT_MARKER + profile.sidecar_program.server_source
    values = {f.name: getattr(profile, f.name) for f in fields(ProductionGatewayProfile)
              if f.name != "profile_content_sha256"}
    values["sidecar_program"] = GatewaySidecarProgram(
        node_executable=profile.sidecar_program.node_executable,
        server_source=source, server_source_sha256=_sha(source))
    values["profile_content_sha256"] = production_gateway_profile_content_sha256(**values)
    return ProductionGatewayProfile(**values)


def _require_agent_runtime(agent_runtime) -> None:
    if (type(agent_runtime) is not FormalAgentRuntime or agent_runtime.coding_agent_id != "claude-code"
            or agent_runtime.provider_id != "claude-code"
            or type(agent_runtime.agent) is not ClaudeCodeAgent
            or agent_runtime.agent._executable != "/usr/local/bin/claude"
            or agent_runtime.agent._model != "claude-sonnet-4-5"
            or agent_runtime.agent._externally_sandboxed is not True
            or type(agent_runtime.image) is not TrustedContainerImageAdmission
            or agent_runtime.image.image_content_id != IMAGE_ID
            or agent_runtime.image.platform != "linux/arm64"
            or sum(v.cli_id == "claude" and str(v.executable_path) == "/usr/local/bin/claude"
                   and v.version == CLI_VERSION for v in agent_runtime.image.cli_versions) != 1):
        raise ValueError("new reader requires original Claude actor and freshly admitted exact image/CLI")


def bind_claude_lesson_agent(agent_runtime, profile, *, client_id, success_capture,
                             reader_effort, capture_format="original-card-v1"):
    if (not client_plan_matches(client_id, reader_effort) or success_capture is not False
            or capture_format != "original-card-v1" or not _profile_matches(profile)):
        raise ValueError("Claude lesson client/profile/reader-only binding differs")
    _require_agent_runtime(agent_runtime)
    return agent_runtime, {"schema": "rsi-memory-v1.claude-lesson-client-binding/v1",
        "client_id": CLIENT_ID, "profile_id": PROFILE_ID, "agent_id": "claude-code",
        "image_content_id": IMAGE_ID, "cli_version": CLI_VERSION,
        "solver_lock_sha256": SOLVER_LOCK_SHA256,
        "requested_model_id": "claude-sonnet-5", "resolved_model_id": "claude-sonnet-5",
        "expected_parameters": dict(PARAMETERS), "neutral_plan_effort": "high",
        "profile_content_sha256": profile.profile_content_sha256,
        "hook_support": "unsupported_no_new_native_hook_evidence",
        "memory_support": "native_argument_messages_observation_requires_separate_qualification",
        "capture_support": "unsupported_reader_only", "held_out_admitted": False,
        "historical_qualification_inherited": False}


def require_runtime(profile, agent_runtime, *, plan, client_id, success_capture,
                    diagnostic_idle_seconds=800, capture_format="original-card-v1") -> None:
    require_plan(plan, client_id=client_id, success_capture=success_capture, capture_format=capture_format)
    if not _profile_matches(profile) or type(diagnostic_idle_seconds) is not int or diagnostic_idle_seconds != 800:
        raise ValueError("Claude lesson runtime requires actual LOW3 and fixed800 idle declaration")
    _require_agent_runtime(agent_runtime)


def require_execution(task, *, plan, runtime_profile, agent_runtime, client_id, source,
                      memory, memory_text, success_capture, allow_source_memory, delivery,
                      agent_wrapper, diagnostic_idle_seconds=800, public_solver_hint=None,
                      goal_control=None, capture_format="original-card-v1") -> None:
    from agent_memory_lab.experiment_orchestrator.memory_probe_claude_lesson_delivery import ClaudeLessonDelivery
    require_runtime(runtime_profile, agent_runtime, plan=plan, client_id=client_id,
        success_capture=success_capture, diagnostic_idle_seconds=diagnostic_idle_seconds,
        capture_format=capture_format)
    if (type(task) is not ProbeTask or not task_allowed(task.scenario_id, task.coding_task_id)
            or source is not False or allow_source_memory is not False
            or public_solver_hint is not None or goal_control is not None
            or type(agent_wrapper) is not ClaudeLessonInputWrapper
            or agent_wrapper._started
            or type(delivery) is not ClaudeLessonDelivery
            or agent_wrapper.body != memory_text or delivery.spec.body != memory_text
            or delivery.client_id != CLIENT_ID or delivery.prompt_suffix != ""):
        raise ValueError("new Claude reader requires its exact paired-input/delivery and finite target")
    if memory_text is None:
        if memory is not None:
            raise ValueError("NONE/zero input must not retain a selected memory anchor")
    elif (type(memory) is not TransferableLessonMemory or memory.source_task_id == task.coding_task_id
            or memory.source_target_passed is not True or memory.source_regression_passed is not True
            or agent_wrapper.selected_memory_ids != (memory.memory_id,)
            or agent_wrapper.admitted_card_sha256s != (memory.content_sha256,)):
        raise ValueError("positive Claude reader requires the admitted distinct-task v2 source anchor")
    allowed_sources = ({"exp-19487"} if task.scenario_id == "swe-context-sympy-10"
                       else {"numeric-source-v1", "render-source-python-v1"})
    if (not set(agent_wrapper.admitted_source_task_ids).issubset(allowed_sources)
            or (memory is not None and memory.source_task_id not in allowed_sources)):
        raise ValueError("Claude reader source anchor is outside the finite admitted source pool")
    if (task.scenario_id == "swe-context-sympy-10" and agent_wrapper.variant_id != "none"
            and (agent_wrapper.admitted_card_sha256s != (ORIGINAL_CARD_SHA256,)
                 or (memory is not None and memory.content_sha256 != ORIGINAL_CARD_SHA256))):
        raise ValueError("original Claude reader requires exact3fb for positive or assigned-zero bank")


class ClaudeLessonInputWrapper:
    """One paired initial input, with a separate host-owned metadata receipt."""
    claude_lesson_client_id = CLIENT_ID

    def __init__(self, diagnostic_wrapper, *, receipt_path, body, render_metadata=None,
                 source_admission_sha256=None):
        if not callable(diagnostic_wrapper) or not isinstance(receipt_path, Path):
            raise TypeError("reader wrapper needs diagnostic composition and a host receipt Path")
        if (not receipt_path.is_absolute() or receipt_path.exists()
                or any(p.is_symlink() for p in (receipt_path, *receipt_path.parents))):
            raise ValueError("new Claude input receipt must be a fresh absolute host path")
        context_text(body)
        self.body, self.diagnostic_wrapper, self.receipt_path = body, diagnostic_wrapper, receipt_path
        self._started = False
        self._lock = threading.Lock()
        self._facts = None
        if render_metadata is None:
            if body is not None or source_admission_sha256 is not None:
                raise ValueError("positive/assigned memory needs frozen render and admission identities")
            self.variant_id, self.bank_sha256, self.render_metadata_sha256 = "none", None, None
            self.selected_memory_ids = ()
            self.admitted_source_task_ids = ()
            self.admitted_card_sha256s = ()
        else:
            raw = json.dumps(render_metadata, sort_keys=True, separators=(",", ":"),
                             ensure_ascii=False, allow_nan=False)
            if (type(render_metadata) is not dict or len(raw.encode()) > 32768 or "body" in render_metadata
                    or render_metadata.get("variant_id") != LESSON_VARIANT_ID
                    or not _hexsha(render_metadata.get("bank_sha256")) or not _hexsha(source_admission_sha256)):
                raise ValueError("only frozen default-v2 render metadata may enter the paired receipt")
            selected = render_metadata.get("selected_memory_ids")
            admitted = render_metadata.get("admitted_cards")
            if (type(selected) not in (list, tuple) or len(selected) > 1
                    or any(type(value) is not str or not value for value in selected)
                    or type(admitted) not in (list, tuple) or len(admitted) != 1
                    or type(admitted[0]) is not dict or type(admitted[0].get("source_task_id")) is not str
                    or not _hexsha(admitted[0].get("card_sha256"))
                    or (body is None and (selected or render_metadata.get("exposed") is not False))
                    or (body is not None and (len(selected) != 1 or render_metadata.get("exposed") is not True
                        or render_metadata.get("body_sha256") != _sha(body)))):
                raise ValueError("paired input body/selection/empty render identities differ")
            self.variant_id = LESSON_VARIANT_ID + (".empty" if body is None else "")
            self.selected_memory_ids = tuple(selected)
            self.admitted_source_task_ids = (admitted[0]["source_task_id"],)
            self.admitted_card_sha256s = (admitted[0]["card_sha256"],)
            self.bank_sha256, self.render_metadata_sha256 = render_metadata["bank_sha256"], _sha(raw)
        self.source_admission_sha256 = source_admission_sha256

    def _record(self, facts):
        with self._lock:
            self._facts = json.loads(json.dumps(facts))
            self.receipt_path.parent.mkdir(parents=True, exist_ok=True)
            if any(p.is_symlink() for p in (self.receipt_path, *self.receipt_path.parents)):
                raise ValueError("input receipt path cannot contain symlinks")
            temporary = self.receipt_path.with_suffix(".tmp")
            fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            try:
                with os.fdopen(fd, "w") as stream:
                    json.dump(facts, stream, ensure_ascii=False, indent=2, allow_nan=False)
                    stream.write("\n"); stream.flush(); os.fsync(stream.fileno())
                os.replace(temporary, self.receipt_path)
            finally:
                if temporary.exists():
                    temporary.unlink()

    def __call__(self, agent):
        if not isinstance(agent, CodingAgent) or self._started:
            raise ValueError("Claude lesson wrapper creates one real initial agent session")
        self._started = True
        wrapped = self.diagnostic_wrapper(_ClaudeLessonAgent(agent, self))
        if not isinstance(wrapped, CodingAgent):
            raise TypeError("diagnostic wrapper must preserve the CodingAgent contract")
        return wrapped

    def metadata(self):
        facts = self._facts
        digest = None
        if self.receipt_path.is_file() and not self.receipt_path.is_symlink():
            raw = self.receipt_path.read_bytes()
            if len(raw) <= 65536:
                digest = hashlib.sha256(raw).hexdigest()
                facts = json.loads(raw)
        return {"schema": WRAPPER_SCHEMA, "client_id": CLIENT_ID, "configured": base_descriptor(),
            "receipt_path": str(self.receipt_path), "receipt_sha256": digest,
            "application_status": (facts or {}).get("application_status", "not_started"),
            "observed_receipt": facts}


class _ClaudeLessonAgent(CodingAgent):
    def __init__(self, delegate, wrapper):
        self.delegate, self.wrapper, self.started = delegate, wrapper, False

    @property
    def capabilities(self):
        return self.delegate.capabilities

    @property
    def setup_renderer(self):
        return self.delegate.setup_renderer

    def start_coding_task_session(self, request):
        if (self.started or type(request) is not StartCodingTaskSessionRequest
                or type(request.task_position) is not int or request.task_position != 1):
            raise ValueError("Claude lesson reader admits one typed original start")
        self.started = True
        public = request.initial_input
        base, context = base_input(public), context_text(self.wrapper.body)
        composed = base + (context or "")
        delegate = self.delegate.start_coding_task_session(replace(request, initial_input=composed))
        facts = {"schema": RECEIPT_SCHEMA, "client_id": CLIENT_ID, "profile_id": PROFILE_ID,
            "base_condition": base_descriptor(), "run_id": request.benchmark_run_id,
            "scenario_id": request.scenario_id, "coding_task_id": request.coding_task_id,
            "task_position": request.task_position, "agent_session_id": delegate.agent_session_id,
            "attempt_id": None, "original_input_sha256": _sha(public), "original_input_bytes": len(public.encode()),
            "base_input_sha256": _sha(base), "base_input_bytes": len(base.encode()),
            "variant_id": self.wrapper.variant_id, "bank_sha256": self.wrapper.bank_sha256,
            "source_admission_sha256": self.wrapper.source_admission_sha256,
            "render_metadata_sha256": self.wrapper.render_metadata_sha256,
            "selected_memory_ids": list(self.wrapper.selected_memory_ids),
            "admitted_source_task_ids": list(self.wrapper.admitted_source_task_ids),
            "body_sha256": None if self.wrapper.body is None else _sha(self.wrapper.body),
            "body_bytes": 0 if self.wrapper.body is None else len(self.wrapper.body.encode()),
            "context_sha256": None if context is None else _sha(context),
            "context_bytes": 0 if context is None else len(context.encode()),
            "session_start_input_sha256": _sha(composed), "session_start_input_bytes": len(composed.encode()),
            "initial_phase_input_sha256": None, "initial_phase_input_bytes": None,
            "lesson_append_count": int(context is not None), "phase_call_count": 0,
            "original_prefix_preserved": composed.startswith(public), "base_prefix_preserved": composed.startswith(base),
            "paired_input_hashes_match": False, "initial_phase_request_observed": False,
            "delegate_failed": False, "receipt_recording_failed": False,
            "delegate_result_returned": False, "local_finalization_returned": False,
            "application_status": "session_start_only"}
        session = _ClaudeLessonSession(delegate, public, composed, self.wrapper._record, facts)
        session.emit()
        return session


class _ClaudeLessonSession(CodingTaskSession):
    def __init__(self, delegate, public, composed, observe, facts):
        self.delegate, self.public, self.composed = delegate, public, composed
        self.observe, self.facts, self.first = observe, facts, True

    @property
    def agent_session_id(self):
        return self.delegate.agent_session_id

    def emit(self):
        try:
            self.observe(self.facts)
        except Exception:
            self.facts["receipt_recording_failed"] = True

    def run_agent_phase(self, request, transport):
        if (not self.first or type(request) is not AgentPhaseRequest or request.input_text != self.public
                or request.attempt_id != self.facts["run_id"] + "-attempt-1"
                or request.public_feedback is not None
                or (request.attempt_policy.agent_phase_timeout_seconds,
                    request.attempt_policy.max_attempts_per_coding_task) != (900, 1)):
            raise ValueError("Claude reader requires one paired initial900/attempt1 phase without feedback")
        self.first = False
        self.facts.update(attempt_id=request.attempt_id, initial_phase_request_observed=True,
            initial_phase_input_sha256=_sha(self.composed), initial_phase_input_bytes=len(self.composed.encode()),
            phase_call_count=1, paired_input_hashes_match=_sha(self.composed) == self.facts["session_start_input_sha256"],
            application_status="paired_initial_request_observed")
        self.emit()
        try:
            result = self.delegate.run_agent_phase(replace(request, input_text=self.composed), transport)
        except BaseException:
            self.facts["delegate_failed"] = True
            self.emit()
            raise
        self.facts["delegate_result_returned"] = True
        self.emit()
        return result

    def finalize(self, request, transport):
        result = self.delegate.finalize(request, transport)
        self.facts["local_finalization_returned"] = True
        self.emit()
        return result
