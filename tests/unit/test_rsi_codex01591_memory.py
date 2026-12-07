"""New memory client is a separate finite condition, not a relaxed NONE client."""
from dataclasses import replace
import hashlib
import json
from pathlib import PurePosixPath
import subprocess

import pytest

from agent_memory_lab.execution.container_image_admission import ContainerCliVersion
from agent_memory_lab.experiment_orchestrator import memory_probe_codex01591 as old
from agent_memory_lab.experiment_orchestrator import memory_probe_codex01591_memory as client
from agent_memory_lab.experiment_orchestrator.learning_production_runtime import build_learning_gateway_phase_profiles
from agent_memory_lab.experiment_orchestrator.memory_probe_protocol import ProbeTask
from agent_memory_lab.experiment_orchestrator.memory_probe_timing import (
    ProbeReadTiming, ProbeTimingDelivery, ProbeTimingSpec,
)
from agent_memory_lab.experiment_orchestrator.pandas_probe_policy import apply_pandas_process_policy
from agent_memory_lab.implementations.agents.codex.learning_declared_gateway import build_codex_probe_gateway_global_arguments
from agent_memory_lab.models.agent import AgentCapability, AgentProcessRequest
from agent_memory_lab.models.learning_protocol import LearningPhaseEffort
from agent_memory_lab.models.learning_runtime import LearningWorkPhase
from tests.unit.test_memory_probe_memory import _card
from tests.unit.test_rsi_memory_profiles import _base
from tests.unit.test_trusted_container_image_admission import FakeDockerRunner, _admit, _request, _report
from tools.rsi_memory_study.profiles import build_rsi_profile


def _config(*, source=False):
    return {"native_client": client.CLIENT_ID, "profile_id": client.PROFILE_ID,
        "native_client_solver_lock": {"path": "artifacts/rsi-memory-v1/solver.lock.json",
                                      "sha256": client.SOLVER_LOCK_SHA256},
        "source_seconds": 900, "reader_seconds": 900, "idle_seconds": 800,
        "evaluation_seconds": 120, "source_attempts": 1,
        "capture_format": "transferable-lesson-v2",
        "cells": [{"scenario_id": "swe-context-sympy-10",
            "task_id": "exp-19487" if source else "rel-19484",
            "role": "source" if source else "target", "arm": "source" if source else "none"}]}


def _image(tmp_path):
    cli = (ContainerCliVersion("claude", PurePosixPath("/usr/local/bin/claude"), "2.1.185 (Claude Code)"),
           ContainerCliVersion("codex", PurePosixPath("/usr/local/bin/codex"), old.CLI_VERSION))
    request = replace(_request(), image_reference="agent-memory-lab-codex01591-probe-solver@" + client.IMAGE_ID,
                      expected_cli_versions=cli)
    report = _report(); report["cli_versions"] = [
        {"cli_id": v.cli_id, "executable_path": str(v.executable_path), "version": v.version} for v in cli]
    class Runner(FakeDockerRunner):
        def __call__(self, command, **kwargs):
            if command[1:3] == ["image", "inspect"]:
                self.calls.append((list(command), dict(kwargs)))
                return subprocess.CompletedProcess(command, 0, client.IMAGE_ID + "\tlinux\tarm64\n", "")
            return super().__call__(command, **kwargs)
    return _admit(tmp_path, Runner(report=report), request=request)


def test_new_profile_keeps_med_solver_low_capture_four_parameters_and_real_policy(tmp_path):
    resolved = build_rsi_profile(_base(tmp_path, client.PROFILE_ID), client.PROFILE_ID,
                                 role="source", inline_capture=True)
    meta = resolved.metadata()
    expected = {p.name: p.value for p in old.CLIENT_PARAMETERS}
    assert meta["expected_diagnostic_wire"]["parameters"] == expected
    assert meta["expected_capture_wire"]["parameters"] == {**expected, "reasoning_effort": "low"}
    assert meta["inline_capture_requested"] is True and meta["capture_plan_effort"] == "low"
    assert "separate LOW/90" in meta["budget_scope"]
    for phase, effort, profile in (
        (LearningWorkPhase.DIAGNOSTIC, LearningPhaseEffort.MEDIUM, resolved.diagnostic_profile()),
        (LearningWorkPhase.CAPTURE, LearningPhaseEffort.LOW,
         build_learning_gateway_phase_profiles(resolved.gateway_profile).capture),
    ):
        head = build_codex_probe_gateway_global_arguments("model", effort)
        original = AgentProcessRequest(("codex", *head, "exec", "--model", "gpt-5.6-sol", "--", "public"))
        actual = apply_pandas_process_policy(original, profile, effort, phase)
        assert actual.arguments[-2:] == ("--", "public")
        assert actual.arguments[actual.arguments.index("--model") + 1] == "gpt-6.1-sol"
        assert actual.arguments.count('model_reasoning_effort="' + effort.value + '"') == 1


def test_new_binding_uses_exact_image_without_inheriting_native_hooks(tmp_path):
    from agent_memory_lab.experiment_orchestrator.formal_admission import FormalAgentRuntime
    from agent_memory_lab.implementations.agents.codex.agent import CodexCodingAgent
    image = _image(tmp_path)
    runtime = FormalAgentRuntime("codex", "codex", "gpt-5.6-sol", (), CodexCodingAgent(), image)
    resolved = build_rsi_profile(_base(tmp_path, client.PROFILE_ID), client.PROFILE_ID,
                                 role="source", inline_capture=True)
    bound, meta = client.bind_memory_client_agent(runtime, resolved.gateway_profile,
        client_id=client.CLIENT_ID, success_capture=True, reader_effort="medium",
        capture_format="transferable-lesson-v2")
    assert bound.image is image and AgentCapability.HOOKS not in bound.agent.capabilities
    assert meta["client_id"] == client.CLIENT_ID and meta["held_out_admitted"] is False
    assert meta["expected_capture_parameters"]["reasoning_effort"] == "low"
    assert "requires_separate_qualification" in meta["capture_support"]
    with pytest.raises(ValueError):
        old.require_none_client_config(_config(source=True))


@pytest.mark.parametrize("damage", ["heldout", "role", "source_memory", "workflow", "wrong_lock", "budget", "attempts"])
def test_config_rejects_scope_expansion(damage):
    config = _config(source=True)
    if damage == "heldout": config["cells"][0]["scenario_id"] = "swe-context-django-16"
    elif damage == "role": config["cells"][0]["task_id"] = "rel-19484"
    elif damage == "source_memory": config["cells"][0]["memory"] = {}
    elif damage == "workflow": config["agent_workflow"] = {}
    elif damage == "wrong_lock": config["native_client_solver_lock"]["sha256"] = "a" * 64
    elif damage == "budget": config["reader_seconds"] = 901
    elif damage == "attempts": config["source_attempts"] = 3
    with pytest.raises(ValueError): client.require_memory_client_config(config)


def test_config_admits_separate_source_and_target_and_no_heldout():
    client.require_memory_client_config(_config(source=True))
    client.require_memory_client_config(_config())
    assert not client.client_plan_matches(old.CLIENT_ID, "medium")


def test_task_start_source_and_target_boundaries_include_true_empty_selection():
    source = dict(task=ProbeTask("swe-context-sympy-10", "exp-19487"), source=True,
        memory=None, memory_text=None, success_capture=True, allow_source_memory=False,
        delivery=None, capture_format="transferable-lesson-v2")
    client.require_memory_client_execution(**source)
    target = dict(task=ProbeTask("swe-context-sympy-10", "rel-19484"), source=False,
        memory=_card(source_task_id="exp-19487"), memory_text="bounded public card",
        success_capture=False, allow_source_memory=False,
        delivery=ProbeTimingDelivery(ProbeTimingSpec(ProbeReadTiming.TASK_START, "public", "bounded public card"), ""))
    client.require_memory_client_execution(**target)
    empty = {**target, "memory": None, "memory_text": None,
             "delivery": ProbeTimingDelivery(ProbeTimingSpec(ProbeReadTiming.TASK_START, "public", None), "")}
    client.require_memory_client_execution(**empty)
    for damaged in ({**target, "memory": None}, {**target, "memory_text": ""},
                    {**source, "memory": target["memory"]}, {**target, "success_capture": True},
                    {**target, "delivery": None},
                    {**target, "delivery": ProbeTimingDelivery(target["delivery"].spec, "extra policy")}):
        with pytest.raises(ValueError): client.require_memory_client_execution(**damaged)


def test_capture_gateway_observes_low4_and_rejects_solver_effort(tmp_path, monkeypatch):
    from agent_memory_lab.authentication import AgentProvider
    from agent_memory_lab.experiment_orchestrator import pandas_probe_network as network
    from tests.integration import test_production_gateway_sidecar_contract as contract
    monkeypatch.setattr(network, "NETWORK_EVIDENCE_PATH", str(tmp_path / "network.json"))
    resolution = build_rsi_profile(_base(tmp_path, client.PROFILE_ID), client.PROFILE_ID,
                                   role="source", inline_capture=True)
    capture = build_learning_gateway_phase_profiles(resolution.gateway_profile).capture
    program = capture.sidecar_program.server_source
    monkeypatch.setattr(contract, "PRODUCTION_GATEWAY_SIDECAR_SOURCE", program)
    monkeypatch.setattr(contract, "PRODUCTION_GATEWAY_SIDECAR_SOURCE_SHA256", hashlib.sha256(program.encode()).hexdigest())
    body = {"model": "gpt-6.1-sol", "reasoning": {"effort": "low", "context": "all_turns"},
            "parallel_tool_calls": False, "text": {"verbosity": "low"}, "input": []}
    with (contract._running_tls_provider(tmp_path) as (port, upstream),
          contract._running_sidecar(upstream_port=port, provider=AgentProvider.CODEX)):
        upstream.codex_response_model = "gpt-6.1-sol"
        runtime = contract._runtime(AgentProvider.CODEX)
        runtime.open_oauth_bootstrap(bootstrap_id="memory-source-bootstrap")
        runtime.close_oauth_bootstrap()
        contract._activate(runtime, attempt_id="memory-source-capture", grant_id="memory-source-grant",
            provider=AgentProvider.CODEX, model_runtime=capture.model_runtime,
            policy=contract._attempt_policy_with_limits(policy_id="memory-source-policy",
                provider=AgentProvider.CODEX, model_requests=10, model_rate=10))
        wrong = {**body, "reasoning": {**body["reasoning"], "effort": "medium"}}
        path = "/backend-api/codex/responses"
        assert contract._send_model_request(json.dumps(wrong).encode(), path=path)[0] == 400
        assert contract._send_model_request(json.dumps(body).encode(), path=path)[0] == 200
        closed = contract._close(runtime, "memory-source-grant", late=False)
        observation = closed.grant_evidence.model_runtime_observation
        assert observation.inference_parameter_capture_complete is True
        assert observation.model_runtime == capture.model_runtime
        assert observation.inference_request_count == 1 and len(upstream.requests) == 1
        assert json.loads(upstream.requests[0]["body"]) == body
