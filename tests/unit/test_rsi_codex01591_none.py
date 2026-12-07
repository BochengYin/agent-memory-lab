"""Future offline checks for the fixed NONE-only client boundary; no provider."""
from dataclasses import replace
from pathlib import PurePosixPath
from types import SimpleNamespace

import pytest

from agent_memory_lab.execution.container_image_admission import ContainerCliVersion
from agent_memory_lab.experiment_orchestrator import memory_probe_codex01591 as client
from agent_memory_lab.experiment_orchestrator import memory_probe_runtime as runtime
from agent_memory_lab.experiment_orchestrator.memory_probe_protocol import ProbeTask
from agent_memory_lab.experiment_orchestrator.memory_probe_timing import (
    ProbeReadTiming, ProbeTimingDelivery, ProbeTimingSpec,
)
from agent_memory_lab.models.agent import AgentCapability, StartCodingTaskSessionRequest, AgentProcessRequest
from agent_memory_lab.implementations.agents.codex.learning_declared_gateway import build_codex_probe_gateway_global_arguments
from agent_memory_lab.experiment_orchestrator.pandas_probe_policy import apply_pandas_process_policy
from agent_memory_lab.models.learning_protocol import LearningPhaseEffort
from agent_memory_lab.models.learning_runtime import LearningWorkPhase
from tests.unit.test_trusted_container_image_admission import FakeDockerRunner, _admit, _request, _report
from tests.unit.test_rsi_memory_profiles import _base
from tools.rsi_memory_study.profiles import build_rsi_profile
from tools.rsi_memory_study.run_stage import validate_config


def _config():
    return {"schema": "rsi-memory-v1.stage-config/v1", "stage": "stage2-client-screen-001",
        "output": "artifacts/rsi-memory-v1/future-client/screen-001", "purpose": "synthetic declaration only",
        "profile_id": client.PROFILE_ID, "native_client": client.CLIENT_ID,
        "native_client_solver_lock": {"path": "artifacts/rsi-memory-v1/future-client/solver-lock.json", "sha256": "a" * 64},
        "source_seconds": 900, "reader_seconds": 900, "idle_seconds": 800,
        "evaluation_seconds": 120, "source_attempts": 2,
        "cells": [{"cell_id": "r1", "scenario_id": "swe-context-sympy-10", "task_id": "rel-19484",
            "family": "old-task", "role": "calibration", "arm": "none", "repetition": 1}]}


def _image(tmp_path, *, version=client.CLI_VERSION):
    cli = (ContainerCliVersion("claude", PurePosixPath("/usr/local/bin/claude"), "2.1.185 (Claude Code)"),
           ContainerCliVersion("codex", PurePosixPath("/usr/local/bin/codex"), version))
    request = replace(_request(), image_reference="agent-memory-lab-codex01591-probe-solver@sha256:" + "b" * 64,
                      expected_cli_versions=cli)
    report = _report(); report["cli_versions"] = [
        {"cli_id": v.cli_id, "executable_path": str(v.executable_path), "version": v.version} for v in cli]
    return _admit(tmp_path, FakeDockerRunner(report=report), request=request)


def test_finite_none_client_config_accepts_only_its_pair_and_preserves_old_config_path():
    config = _config(); validate_config(config)
    old = _config(); old["profile_id"] = "codex-sol61-medium"
    del old["native_client"]; del old["native_client_solver_lock"]
    validate_config(old)


@pytest.mark.parametrize("damage", ["missing_client", "old_profile", "arbitrary_client", "source", "writer", "memory",
    "capture_arm", "task", "reader_cell_role", "trace", "environment", "source_package", "reader_budget", "idle", "bad_pin"])
def test_finite_client_rejects_unsupported_scope_before_runtime_construction(damage):
    config = _config()
    if damage == "missing_client": del config["native_client"]
    elif damage == "old_profile": config["profile_id"] = "codex-sol61-medium"
    elif damage == "arbitrary_client": config["native_client"] = "latest"
    elif damage in {"source", "writer"}: config["cells"][0]["role"] = damage
    elif damage == "memory": config["cells"][0]["memory"] = {}
    elif damage == "capture_arm": config["cells"][0]["arm"] = "matched"
    elif damage == "task": config["cells"][0]["task_id"] = "other"
    elif damage == "reader_cell_role": config["cells"][0]["role"] = "reader"
    elif damage == "trace": config["source_trace"] = True
    elif damage == "environment": config["task_environment"] = {"path": "artifacts/rsi-memory-v1/environments/x.json", "sha256": "a" * 64}
    elif damage == "source_package": config["source_package"] = {}
    elif damage == "reader_budget": config["reader_seconds"] = 899
    elif damage == "idle": config["idle_seconds"] = 799
    elif damage == "bad_pin": config["native_client_solver_lock"]["path"] = "../outside.json"
    with pytest.raises(ValueError): validate_config(config)


def test_new_native_binding_does_not_reuse_old_hooks_and_keeps_prompt_cwd_environment_and_effort(tmp_path):
    image = _image(tmp_path)
    resolved = build_rsi_profile(_base(tmp_path, client.PROFILE_ID), client.PROFILE_ID)
    # dataclasses.replace is exercised by the actual FormalAgentRuntime below.
    from agent_memory_lab.experiment_orchestrator.formal_admission import FormalAgentRuntime
    from agent_memory_lab.implementations.agents.codex.agent import CodexCodingAgent
    frozen = FormalAgentRuntime("codex", "codex", "gpt-5.6-sol", (), CodexCodingAgent(), image)
    bound, metadata = client.bind_none_client_agent(frozen, resolved.gateway_profile,
        client_id=client.CLIENT_ID, success_capture=False, reader_effort="medium")
    assert bound.image is image and bound.agent is not frozen.agent
    assert AgentCapability.HOOKS not in bound.agent.capabilities and AgentCapability.TOOLS in bound.agent.capabilities
    assert metadata["hook_support"] == metadata["memory_support"] == metadata["capture_support"] == "unsupported_unqualified"
    prompt = 'PUBLIC INPUT model_reasoning_effort="high" with unchanged suffix'
    session = bound.agent.start_coding_task_session(StartCodingTaskSessionRequest("run", "scenario", "rel-19484", 1, prompt))
    raw = session._build_arguments(prompt)
    gateway = build_codex_probe_gateway_global_arguments("model", LearningPhaseEffort.MEDIUM)
    request = AgentProcessRequest((raw[0], *gateway, *raw[1:]),
        working_directory=PurePosixPath("nested/repo"), environment=(("PUBLIC_FIXTURE", "same"),))
    updated = apply_pandas_process_policy(request, resolved.diagnostic_profile(), LearningPhaseEffort.MEDIUM, LearningWorkPhase.DIAGNOSTIC)
    assert updated.working_directory == request.working_directory and updated.environment == request.environment
    assert updated.arguments[-2:] == ("--", prompt)
    head = updated.arguments[:updated.arguments.index("--")]
    assert head[head.index("--model") + 1] == "gpt-6.1-sol"
    assert head.count('model_reasoning_effort="medium"') == 1
    assert "workspace-write" in head and "never" in head and "--ignore-user-config" in head
    assert "features.hooks" not in head


def test_wrong_cli_version_is_not_accepted_as_current_native_client(tmp_path):
    image = _image(tmp_path, version="codex-cli 0.144.1")
    resolved = build_rsi_profile(_base(tmp_path, client.PROFILE_ID), client.PROFILE_ID)
    original = SimpleNamespace(coding_agent_id="codex", provider_id="codex", model_id="gpt-5.6-sol", image=image)
    with pytest.raises(ValueError): client.bind_none_client_agent(original, resolved.gateway_profile,
        client_id=client.CLIENT_ID, success_capture=False, reader_effort="medium")


@pytest.mark.parametrize("role,capture", [("source", False), ("writer", False), ("source", True), ("reader", True)])
def test_new_profile_rejects_source_writer_and_capture_before_any_actor(tmp_path, role, capture):
    with pytest.raises(ValueError): build_rsi_profile(_base(tmp_path, client.PROFILE_ID), client.PROFILE_ID,
                                                   role=role, inline_capture=capture)


@pytest.mark.parametrize("damage", ["source", "memory", "text", "capture", "source_memory", "task", "timing", "suffix"])
def test_direct_backend_execution_rejects_unsupported_use_before_opening_workspace(tmp_path, damage):
    backend = object.__new__(runtime.ProductionProbeBackend)
    backend.native_client_id = client.CLIENT_ID; backend.success_capture = False; backend.public_solver_hint = None
    args = dict(task=ProbeTask("swe-context-sympy-10", "rel-19484"), source=False, memory=None, memory_text=None,
                allow_source_memory=False, delivery=ProbeTimingDelivery(ProbeTimingSpec(ProbeReadTiming.TASK_START, "fixture", None), prompt_suffix=""))
    if damage == "source": args["source"] = True
    elif damage == "memory": args["memory"] = object()
    elif damage == "text": args["memory_text"] = "synthetic forbidden memory"
    elif damage == "capture": backend.success_capture = True
    elif damage == "source_memory": args["allow_source_memory"] = True
    elif damage == "task": args["task"] = ProbeTask("other", "rel-19484")
    elif damage == "timing": args["delivery"] = ProbeTimingDelivery(ProbeTimingSpec(ProbeReadTiming.BEFORE_PUBLIC_CHECK, "fixture", None), prompt_suffix="")
    elif damage == "suffix": args["delivery"] = ProbeTimingDelivery(ProbeTimingSpec(ProbeReadTiming.TASK_START, "fixture", None), prompt_suffix="extra instruction")
    work = tmp_path / "must-not-open" / "work"
    with pytest.raises(ValueError): backend.execute(run_id="fixture", work_root=work, **args)
    assert not work.parent.exists()


def test_new_profile_reports_capture_and_memory_limitations_without_changing_old_medium(tmp_path):
    base = _base(tmp_path, client.PROFILE_ID)
    future = build_rsi_profile(base, client.PROFILE_ID)
    previous = build_rsi_profile(base, "codex-sol61-medium")
    metadata = future.metadata()
    assert metadata["inline_capture_supported"] is False and metadata["expected_capture_wire"] is None
    assert metadata["native_client_requirement"] == client.CLI_VERSION
    assert "unsupported_unqualified" in metadata["hook_memory_capture_support"]
    assert future.gateway_profile.model_runtime.model_request_parameters == client.CLIENT_PARAMETERS
    assert {p.name: p.value for p in previous.gateway_profile.model_runtime.model_request_parameters} == {
        "parallel_tool_calls": False, "reasoning_effort": "medium"}
    assert future.gateway_profile.attempt_gateway_policy == previous.gateway_profile.attempt_gateway_policy
    expected_source = client.CLIENT_MARKER + previous.gateway_profile.sidecar_program.server_source.replace(
        client._CONTEXT_SPEC_ANCHOR, client.CONTEXT_PARAMETER_SPEC + client._CONTEXT_SPEC_ANCHOR, 1)
    assert future.gateway_profile.sidecar_program.server_source == expected_source
    assert "native_client_requirement" not in previous.metadata()


def test_marked_profile_cannot_start_through_old_runtime_without_client_binding(tmp_path, monkeypatch):
    from tests.unit.test_memory_probe_runtime import plan
    profile = build_rsi_profile(_base(tmp_path, client.PROFILE_ID), client.PROFILE_ID).gateway_profile
    def forbidden_ready():
        pytest.fail("OAuth readiness reached before rejecting mismatched client binding")
    fake = SimpleNamespace(agents=(SimpleNamespace(coding_agent_id="codex"),),
        execution_environment_runtime=SimpleNamespace(
            construction_spec=SimpleNamespace(gateway_profiles=(profile,)),
            _build_project_oauth_keychain_store=forbidden_ready))
    monkeypatch.setattr(runtime, "load_frozen_learning_runtime", lambda: fake)
    with pytest.raises(ValueError, match="separately admitted native client"):
        runtime.ProductionProbeBackend(plan(), success_capture=False)


def test_unmarked_old_profile_cannot_be_relabelled_as_the_new_client(tmp_path):
    image = _image(tmp_path)
    previous = build_rsi_profile(_base(tmp_path, client.PROFILE_ID), "codex-sol61-medium")
    original = SimpleNamespace(coding_agent_id="codex", provider_id="codex", model_id="gpt-5.6-sol", image=image)
    with pytest.raises(ValueError): client.bind_none_client_agent(original, previous.gateway_profile,
        client_id=client.CLIENT_ID, success_capture=False, reader_effort="medium")
