"""Offline finite reader gates and real Claude argv pairing; no native execution."""
from copy import deepcopy
from dataclasses import replace
import hashlib
import json
from pathlib import PurePosixPath
import subprocess
from types import SimpleNamespace

import pytest

from agent_memory_lab.execution.container_image_admission import ContainerCliVersion
from agent_memory_lab.experiment_orchestrator import memory_probe_agent_policy as old_policy
from agent_memory_lab.experiment_orchestrator import memory_probe_claude_lessons as client
from agent_memory_lab.experiment_orchestrator.formal_admission import FormalAgentRuntime
from agent_memory_lab.experiment_orchestrator.memory_probe_protocol import ProbeEpisode, ProbePlan, ProbeTask
from agent_memory_lab.experiment_orchestrator.memory_probe_timing import ProbeReadTiming, ProbeTimingSpec, with_probe_timing_profile
from agent_memory_lab.implementations.agents.claude_code.agent import ClaudeCodeAgent
from agent_memory_lab.interfaces.transport import AgentProcessTransport
from agent_memory_lab.models.agent import AgentProcessResult, FinalizeCodingTaskSessionRequest
from tests.unit.test_rsi_codex_self_review_policy import _phase as _old_phase, _start
from tests.unit.test_rsi_memory_profiles import _base
from tests.unit.test_trusted_container_image_admission import FakeDockerRunner, _admit, _request, _report
from tools.rsi_memory_study.diagnostics import DiagnosticTransport
from tools.rsi_memory_study.profiles import build_rsi_profile


PUBLIC = "Public request with literal Prior source experience follows. café 中文\n"
BODY = "A complete frozen transferable lesson body."


def _phase(initial=PUBLIC, **kwargs):
    return _old_phase(initial, attempt="synthetic-run-attempt-1", **kwargs)


def _sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def _metadata(body=BODY, *, source="exp-19487", card_sha=client.ORIGINAL_CARD_SHA256):
    return {"variant_id": "transferable-lesson-v2", "bank_sha256": "b" * 64,
        "body_sha256": _sha(body or ""), "exposed": body is not None,
        "admitted_cards": [{"memory_id": "source-memory", "source_task_id": source, "card_sha256": card_sha}],
        "selected_memory_ids": [] if body is None else ["source-memory"]}


def _wrapper(tmp_path, body=BODY, *, source="exp-19487", assigned=True, card_sha=client.ORIGINAL_CARD_SHA256):
    return client.ClaudeLessonInputWrapper(lambda agent: agent,
        receipt_path=tmp_path / "host" / "paired.json", body=body,
        render_metadata=_metadata(body, source=source, card_sha=card_sha) if assigned else None,
        source_admission_sha256="a" * 64 if assigned else None)


def _actor():
    return ClaudeCodeAgent(executable="/usr/local/bin/claude", model="claude-sonnet-4-5",
                           externally_sandboxed=True)


class Transport(AgentProcessTransport):
    def __init__(self, failure=None):
        self.requests, self.failure = [], failure

    def execute_agent_process(self, request):
        self.requests.append(request)
        if self.failure:
            raise self.failure
        sid = request.arguments[request.arguments.index("--session-id") + 1]
        events = [{"type": "system", "subtype": "init", "session_id": sid},
            {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "public-tool",
                "name": "Bash", "input": {}}]}},
            {"type": "result", "subtype": "success", "is_error": False, "session_id": sid, "num_turns": 1}]
        return AgentProcessResult(0, "".join(json.dumps(e) + "\n" for e in events), "")


def _image(tmp_path):
    cli = ContainerCliVersion("claude", PurePosixPath("/usr/local/bin/claude"), client.CLI_VERSION)
    request = replace(_request(), image_reference="agent-memory-lab-memory-probe-solver@" + client.IMAGE_ID,
                      expected_cli_versions=(cli,))
    report = _report()
    report["cli_versions"] = [{"cli_id": cli.cli_id, "executable_path": str(cli.executable_path), "version": cli.version}]
    class Runner(FakeDockerRunner):
        def __call__(self, command, **kwargs):
            if command[1:3] == ["image", "inspect"]:
                self.calls.append((list(command), dict(kwargs)))
                return subprocess.CompletedProcess(command, 0, client.IMAGE_ID + "\tlinux\tarm64\n", "")
            return super().__call__(command, **kwargs)
    return _admit(tmp_path, Runner(report=report), request=request)


def _runtime(tmp_path):
    return FormalAgentRuntime("claude-code", "claude-code", "claude-sonnet-4-5-20250929", (), _actor(), _image(tmp_path))


def _profile(tmp_path, profile_id=client.PROFILE_ID):
    return build_rsi_profile(_base(tmp_path, profile_id), profile_id).gateway_profile


def _plan():
    return ProbePlan("new-claude-reader", (ProbeEpisode("e", ProbeTask("unused", "source"),
        ProbeTask("swe-context-sympy-10", "rel-19484")),), agent_id="claude-code", arms=("none", "matched"),
        reader_effort="high", source_timeout_seconds=900, reader_timeout_seconds=900,
        evaluation_timeout_seconds=120, source_max_attempts=2)


def _config():
    return {"native_client": client.CLIENT_ID, "profile_id": client.PROFILE_ID,
        "native_client_solver_lock": {"path": client.SOLVER_LOCK_PATH, "sha256": client.SOLVER_LOCK_SHA256},
        "source_seconds": 900, "reader_seconds": 900, "idle_seconds": 800,
        "evaluation_seconds": 120, "source_attempts": 2,
        "cells": [{"scenario_id": "swe-context-sympy-10", "task_id": "rel-19484",
                   "role": "calibration", "arm": "none"}]}


def test_new_profile_retains_old_low_wire_policy_and_only_adds_finite_identity(tmp_path):
    old = _profile(tmp_path, "claude-sonnet5-low")
    new = _profile(tmp_path)
    assert new.sidecar_program.server_source == client.CLIENT_MARKER + old.sidecar_program.server_source
    assert new.model_runtime == old.model_runtime
    assert new.attempt_gateway_policy == old.attempt_gateway_policy
    assert new.profile_content_sha256 != old.profile_content_sha256
    resolved = build_rsi_profile(_base(tmp_path, client.PROFILE_ID), client.PROFILE_ID)
    assert resolved.metadata()["expected_diagnostic_wire"]["parameters"] == client.PARAMETERS
    assert resolved.metadata()["expected_capture_wire"] is None
    assert resolved.plan_diagnostic_effort == "high"
    assert client.is_claude_lesson_profile(new) and not client.is_claude_lesson_profile(old)
    for role in ("source", "writer"):
        with pytest.raises(ValueError, match="readers"):
            build_rsi_profile(_base(tmp_path, client.PROFILE_ID), client.PROFILE_ID, role=role)
    with pytest.raises(ValueError):
        client.mark_lesson_client_profile(new)
    with pytest.raises(ValueError):
        with_probe_timing_profile(old, ProbeTimingSpec(ProbeReadTiming.TASK_START, "legacy", BODY))


def test_exact_actor_image_binding_returns_same_actor_without_hook_claim(tmp_path):
    runtime, profile = _runtime(tmp_path), _profile(tmp_path)
    actual, binding = client.bind_claude_lesson_agent(runtime, profile, client_id=client.CLIENT_ID,
        success_capture=False, reader_effort="high")
    assert actual is runtime and actual.agent is runtime.agent
    assert binding["image_content_id"] == client.IMAGE_ID
    assert binding["expected_parameters"] == client.PARAMETERS
    assert binding["historical_qualification_inherited"] is False
    assert binding["capture_support"] == "unsupported_reader_only"
    for kwargs in ({"reader_effort": "low"}, {"success_capture": True}, {"capture_format": "transferable-lesson-v2"}):
        args = dict(client_id=client.CLIENT_ID, success_capture=False, reader_effort="high", **{})
        args.update(kwargs)
        with pytest.raises(ValueError): client.bind_claude_lesson_agent(runtime, profile, **args)
    with pytest.raises(ValueError):
        client.bind_claude_lesson_agent(replace(runtime, agent=ClaudeCodeAgent()), profile,
            client_id=client.CLIENT_ID, success_capture=False, reader_effort="high")


@pytest.mark.parametrize("damage", ["source", "task", "model", "capture", "workflow", "oldpolicy", "lock", "budget", "bool", "paths"])
def test_finite_config_rejects_old_gate_reuse_and_scope_expansion(damage):
    cfg = _config(); client.require_config(cfg)
    if damage == "source": cfg["cells"][0]["role"] = "source"
    elif damage == "task": cfg["cells"][0]["task_id"] = "other-task"
    elif damage == "model": cfg["profile_id"] = "claude-sonnet5-medium"
    elif damage == "capture": cfg["capture_format"] = "original-card-v1"
    elif damage == "workflow": cfg["agent_workflow"] = {}
    elif damage == "oldpolicy": cfg["agent_policy"] = dict(old_policy.CONTRACT_CONTRASTS_POLICY_SELECTION)
    elif damage == "lock": cfg["native_client_solver_lock"]["sha256"] = "0" * 64
    elif damage == "budget": cfg["reader_seconds"] = 901
    elif damage == "bool": cfg["source_attempts"] = True
    else:
        cfg["cells"][0].update(arm="matched", memory={"variant_id": "transferable-lesson-paths-v1",
            "cards": [{}], "max_bytes": 6000, "max_tokens": 1024})
    with pytest.raises(ValueError): client.require_config(cfg)


@pytest.mark.parametrize("assigned", [False, True])
def test_none_and_zero_are_exact_old_clean_contract_base_with_no_lesson(tmp_path, assigned):
    wrapper = _wrapper(tmp_path, None, assigned=assigned)
    agent, transport = wrapper(_actor()), Transport()
    session = agent.start_coding_task_session(_start(PUBLIC))
    session.run_agent_phase(_phase(PUBLIC), transport)
    session.finalize(FinalizeCodingTaskSessionRequest("synthetic-task"), transport)
    actual = transport.requests[0].arguments[-1]
    assert actual == PUBLIC + "\n\n" + old_policy._CLAUDE_LOW_PY39_GUIDANCE + old_policy.CONTRACT_CONTRASTS_POLICY_SUFFIX
    assert client.CONTEXT_PREFIX not in actual
    facts = wrapper.metadata()["observed_receipt"]
    assert facts["variant_id"] == ("transferable-lesson-v2.empty" if assigned else "none")
    assert facts["body_sha256"] is facts["context_sha256"] is None
    assert facts["body_bytes"] == facts["context_bytes"] == facts["lesson_append_count"] == 0
    assert facts["bank_sha256"] == ("b" * 64 if assigned else None)
    assert facts["local_finalization_returned"] is True


def test_paired_real_claude_native_argument_receipt_and_finalization_are_joined(tmp_path):
    wrapper, records = _wrapper(tmp_path), []
    agent = wrapper(_actor()); session = agent.start_coding_task_session(_start(PUBLIC))
    raw = Transport(); transport = DiagnosticTransport(raw, tmp_path / "diagnostic.json", records)
    session.run_agent_phase(_phase(PUBLIC), transport)
    session.finalize(FinalizeCodingTaskSessionRequest("synthetic-task"), transport)
    actual = raw.requests[0].arguments[-1]
    assert actual == client.compose_input(PUBLIC, BODY)
    assert actual.count(client.context_text(BODY)) == 1
    assert len(raw.requests) == 1 and "--resume" not in raw.requests[0].arguments
    meta = wrapper.metadata(); facts = meta["observed_receipt"]
    assert facts["session_start_input_sha256"] == facts["initial_phase_input_sha256"] == _sha(actual)
    assert facts["session_start_input_bytes"] == facts["initial_phase_input_bytes"] == len(actual.encode())
    assert facts["base_input_sha256"] == _sha(client.base_input(PUBLIC))
    assert records[0]["claude_public_native_argument"]["input_sha256"] == _sha(actual)
    assert facts["lesson_append_count"] == facts["phase_call_count"] == 1
    assert facts["delegate_result_returned"] is facts["local_finalization_returned"] is True
    assert facts["delegate_failed"] is facts["receipt_recording_failed"] is False
    assert facts["source_admission_sha256"] == "a" * 64
    assert not hasattr(wrapper, "agent_policy_id") and not hasattr(wrapper, "workflow_id")


def test_failed_delegate_cannot_enable_retry_or_claim_typed_success(tmp_path):
    wrapper = _wrapper(tmp_path); session = wrapper(_actor()).start_coding_task_session(_start(PUBLIC))
    with pytest.raises(Exception): session.run_agent_phase(_phase(PUBLIC), Transport(RuntimeError("synthetic")))
    facts = wrapper.metadata()["observed_receipt"]
    assert facts["delegate_failed"] is True and facts["delegate_result_returned"] is False
    with pytest.raises(ValueError): session.run_agent_phase(_phase(PUBLIC), Transport())


@pytest.mark.parametrize("damage", ["input", "timeout", "attempts"])
def test_phase_pairing_rejects_mutation_before_native_process(tmp_path, damage):
    wrapper = _wrapper(tmp_path); session = wrapper(_actor()).start_coding_task_session(_start(PUBLIC)); transport = Transport()
    phase = _phase(PUBLIC + "changed" if damage == "input" else PUBLIC,
                   timeout=901 if damage == "timeout" else 900, attempts=2 if damage == "attempts" else 1)
    with pytest.raises(ValueError): session.run_agent_phase(phase, transport)
    assert transport.requests == []


def test_body_is_complete_utf8_and_receipt_paths_are_not_reused_or_symlinked(tmp_path):
    assert client.context_text("中" * 2000).startswith(client.CONTEXT_PREFIX)
    for value in ("", " ", "中" * 2001, "nul\x00body"):
        with pytest.raises(ValueError): client.context_text(value)
    old = tmp_path / "old.json"; old.write_text("original")
    with pytest.raises(ValueError):
        client.ClaudeLessonInputWrapper(lambda a: a, receipt_path=old, body=None)
    parent = tmp_path / "link"; parent.symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(ValueError):
        client.ClaudeLessonInputWrapper(lambda a: a, receipt_path=parent / "new.json", body=None)
    assert old.read_text() == "original"


def test_wrong_attempt_identity_and_second_session_are_rejected_before_transport(tmp_path):
    wrapper = _wrapper(tmp_path); agent = wrapper(_actor())
    session = agent.start_coding_task_session(_start(PUBLIC)); transport = Transport()
    with pytest.raises(ValueError):
        session.run_agent_phase(_old_phase(PUBLIC, attempt="another-run-attempt-1"), transport)
    with pytest.raises(ValueError): agent.start_coding_task_session(_start(PUBLIC))
    assert transport.requests == []


def test_receipt_failure_does_not_replace_actor_result_or_invent_verified_metadata(tmp_path, monkeypatch):
    wrapper = _wrapper(tmp_path)
    def broken(_facts): raise OSError("synthetic host observation failure")
    monkeypatch.setattr(wrapper, "_record", broken)
    session = wrapper(_actor()).start_coding_task_session(_start(PUBLIC)); transport = Transport()
    session.run_agent_phase(_phase(PUBLIC), transport)
    assert len(transport.requests) == 1 and session.facts["receipt_recording_failed"] is True
    assert wrapper.metadata()["receipt_sha256"] is None
    assert wrapper.metadata()["observed_receipt"] is None


@pytest.mark.parametrize("damage", ["paths", "body_hash", "selected", "admission", "prose"])
def test_wrapper_rejects_forged_render_body_and_source_identity(tmp_path, damage):
    meta = _metadata(); admission = "a" * 64
    if damage == "paths": meta["variant_id"] = "transferable-lesson-paths-v1"
    elif damage == "body_hash": meta["body_sha256"] = "0" * 64
    elif damage == "selected": meta["selected_memory_ids"] = []
    elif damage == "admission": admission = None
    else: meta["body"] = BODY
    with pytest.raises(ValueError):
        client.ClaudeLessonInputWrapper(lambda a: a, receipt_path=tmp_path / "bad.json", body=BODY,
            render_metadata=meta, source_admission_sha256=admission)


def test_finite_execution_joins_typed_delivery_and_cross_agent_source_pool(tmp_path):
    from agent_memory_lab.experiment_orchestrator.memory_probe_claude_lesson_delivery import ClaudeLessonDelivery
    from tests.unit.test_memory_probe_memory_v2 import card
    memory = replace(card(), memory_id="source-memory", source_task_id="numeric-source-v1")
    wrapper = _wrapper(tmp_path, source="numeric-source-v1", card_sha=memory.content_sha256)
    args = dict(plan=_plan(), runtime_profile=_profile(tmp_path), agent_runtime=_runtime(tmp_path),
        client_id=client.CLIENT_ID, source=False, memory=memory, memory_text=BODY,
        success_capture=False, allow_source_memory=False, delivery=ClaudeLessonDelivery(BODY), agent_wrapper=wrapper)
    client.require_execution(ProbeTask("memory-probe-synthetic-v2", "numeric-related-v1"), **args)
    for change in ({"source": True}, {"memory": replace(memory, source_task_id="other-source")},
                   {"delivery": ClaudeLessonDelivery(None)}, {"runtime_profile": _profile(tmp_path, "claude-sonnet5-low")},
                   {"diagnostic_idle_seconds": 120}, {"public_solver_hint": "override"}):
        with pytest.raises(ValueError):
            client.require_execution(ProbeTask("memory-probe-synthetic-v2", "numeric-related-v1"), **{**args, **change})
    with pytest.raises(ValueError):
        client.require_execution(ProbeTask("swe-context-sympy-10", "rel-19484"), **args)


def test_zero_selection_retains_assigned_bank_but_cannot_expand_its_source_pool(tmp_path):
    from agent_memory_lab.experiment_orchestrator.memory_probe_claude_lesson_delivery import ClaudeLessonDelivery
    args = dict(plan=_plan(), runtime_profile=_profile(tmp_path), agent_runtime=_runtime(tmp_path),
        client_id=client.CLIENT_ID, source=False, memory=None, memory_text=None,
        success_capture=False, allow_source_memory=False, delivery=ClaudeLessonDelivery(None))
    good = _wrapper(tmp_path / "good", None)
    client.require_execution(ProbeTask("swe-context-sympy-10", "rel-19484"), agent_wrapper=good, **args)
    bad = _wrapper(tmp_path / "bad", None, source="other-source")
    with pytest.raises(ValueError):
        client.require_execution(ProbeTask("swe-context-sympy-10", "rel-19484"), agent_wrapper=bad, **args)
    wrong_card = _wrapper(tmp_path / "wrong-card", None, card_sha="0" * 64)
    with pytest.raises(ValueError, match="exact3fb"):
        client.require_execution(ProbeTask("swe-context-sympy-10", "rel-19484"), agent_wrapper=wrong_card, **args)


def test_config_original_card_is_exact_but_public_source_card_is_not_relabelled():
    cfg = _config()
    cfg["cells"][0].update(arm="matched", memory={"variant_id": client.LESSON_VARIANT_ID,
        "cards": [{"root": "artifacts/rsi-memory-v1/source", "relative_path": "memories/card.json",
                   "sha256": client.ORIGINAL_CARD_SHA256}], "max_bytes": 6000, "max_tokens": 1024})
    client.require_config(cfg)
    cfg["cells"][0]["memory"]["cards"][0]["sha256"] = "1" * 64
    with pytest.raises(ValueError, match="exact frozen3fb"): client.require_config(cfg)
    cfg["cells"][0].update(scenario_id="memory-probe-synthetic-v2", task_id="numeric-related-v1")
    client.require_config(cfg)


def test_current_renderer_metadata_is_accepted_without_changing_default_body(tmp_path):
    from tests.unit.test_memory_probe_memory_v2 import card
    from tools.rsi_memory_study.transferable_lessons import render_transferable_lessons
    source = replace(card(), source_task_id="exp-19487")
    rendered = render_transferable_lessons((source,), "normalize_path", encode=lambda s: list(range(len(s.split()))), tokenizer_id="unit-proxy")
    metadata = rendered.to_dict(); metadata.pop("body")
    wrapper = client.ClaudeLessonInputWrapper(lambda a: a, receipt_path=tmp_path / "new.json",
        body=rendered.body, render_metadata=metadata, source_admission_sha256="a" * 64)
    assert wrapper.selected_memory_ids == (source.memory_id,)
    assert wrapper.body == rendered.body and wrapper.admitted_source_task_ids == ("exp-19487",)


def test_new_study_uses_original_claude_admission_not_codex_inspector(tmp_path, monkeypatch):
    from agent_memory_lab.experiment_orchestrator import memory_probe_study_run as study
    import sys
    calls = []
    monkeypatch.setattr(study, "admit_probe_solver_image", lambda path, *, lock_path:
        calls.append(lock_path) or SimpleNamespace(image_content_id=client.IMAGE_ID))
    monkeypatch.setattr(study, "ProductionProbeBackend", lambda *a, **kw: SimpleNamespace())
    monkeypatch.setitem(sys.modules, "tiktoken", SimpleNamespace(__version__="0.9.0", get_encoding=lambda name: SimpleNamespace(encode=lambda s, **kw: [])))
    tokenizer_cache = tmp_path / "tokenizer-cache"
    monkeypatch.setenv("TIKTOKEN_CACHE_DIR", str(tokenizer_cache))
    lock = tmp_path / "synthetic-solver-image.lock.json"
    lock.write_bytes(b'{"fixture":"pinned Claude solver image"}')
    monkeypatch.setattr(client, "SOLVER_LOCK_SHA256", hashlib.sha256(lock.read_bytes()).hexdigest())
    instance = study.Study(tmp_path / "new-study", agent_id="claude-code", native_client_id=client.CLIENT_ID,
        solver_lock=lock, source_seconds=900, reader_seconds=900,
        reader_effort="high", evaluation_seconds=120, source_attempts=2, success_capture=False)
    assert len(calls) == 1 and calls[0] == instance.output / "solver-image.lock.json"
    assert instance.image_id == client.IMAGE_ID
    assert instance.tokenizer_cache_dir == tokenizer_cache
