from dataclasses import fields, replace
from types import SimpleNamespace

import pytest

from agent_memory_lab.authentication import AgentProvider
from agent_memory_lab.experiment_orchestrator.pandas_probe_policy import (
    PANDAS_PROFILE_ID, apply_pandas_process_policy, pandas_runtime_profile,
)
from agent_memory_lab.model_gateway.production_sidecar import build_production_gateway_sidecar_program
from agent_memory_lab.model_gateway.profile import ProductionGatewayProfile, production_gateway_profile_content_sha256
from agent_memory_lab.models.agent import AgentProcessRequest
from agent_memory_lab.models.experiment import ModelRequestParameter
from agent_memory_lab.models.learning_protocol import LearningPhaseEffort
from agent_memory_lab.models.learning_runtime import LearningWorkPhase
from tests.unit.test_production_docker_runtime import _gateway_profile


def profile(provider):
    return SimpleNamespace(profile_contract_id=PANDAS_PROFILE_ID, provider=provider,
        coding_agent_id="codex" if provider is AgentProvider.CODEX else "claude-code",
        model_runtime=SimpleNamespace(model_request_parameters=(
            ModelRequestParameter("reasoning_effort", "low") if provider is AgentProvider.CODEX
            else ModelRequestParameter("thinking_budget_tokens", 1024),)))


def test_pandas_claude_profile_binds_1024_without_mutating_frozen_profile(tmp_path):
    original = _gateway_profile(tmp_path, provider=AgentProvider.CLAUDE_CODE,
                                learning_phase=LearningWorkPhase.DIAGNOSTIC)
    values = {f.name: getattr(original, f.name) for f in fields(original) if f.name != "profile_content_sha256"}
    values["sidecar_program"] = build_production_gateway_sidecar_program(node_executable=original.sidecar_program.node_executable)
    values["profile_content_sha256"] = production_gateway_profile_content_sha256(**values)
    original = ProductionGatewayProfile(**values)
    updated = pandas_runtime_profile(original)
    assert {p.name:p.value for p in updated.model_runtime.model_request_parameters} == {
        "max_tokens": 32000, "thinking_budget_tokens": 1024}
    assert {p.name:p.value for p in original.model_runtime.model_request_parameters}["thinking_budget_tokens"] == 31999
    assert updated.profile_content_sha256 == updated.expected_content_sha256()


@pytest.mark.parametrize("provider", tuple(AgentProvider))
def test_minimum_invocation_disables_web_tools_and_retains_prompt(provider):
    request = AgentProcessRequest(("agent", "--", "prompt containing --effort high"))
    result = apply_pandas_process_policy(request, profile(provider), LearningPhaseEffort.LOW, LearningWorkPhase.DIAGNOSTIC)
    assert result.arguments[-2:] == ("--", "prompt containing --effort high")
    assert request.environment == ()
    if provider is AgentProvider.CODEX:
        assert 'web_search="disabled"' in result.arguments
    else:
        assert "WebSearch,WebFetch" in result.arguments
        assert dict(result.environment)["MAX_THINKING_TOKENS"] == "1024"


def test_new_policy_rejects_nonminimum_and_agent_environment_override():
    request = AgentProcessRequest(("agent", "--", "prompt"))
    with pytest.raises(ValueError, match="minimum"):
        apply_pandas_process_policy(request, profile(AgentProvider.CODEX), LearningPhaseEffort.MEDIUM, LearningWorkPhase.DIAGNOSTIC)
    with pytest.raises(ValueError, match="override"):
        apply_pandas_process_policy(replace(request, environment=(("MAX_THINKING_TOKENS", "31999"),)),
            profile(AgentProvider.CLAUDE_CODE), LearningPhaseEffort.LOW, LearningWorkPhase.DIAGNOSTIC)


def test_old_invocation_is_unchanged_and_capture_is_low():
    request = AgentProcessRequest(("agent", "--", "prompt"))
    assert apply_pandas_process_policy(request, SimpleNamespace(), None, None) is request
    result = apply_pandas_process_policy(request, profile(AgentProvider.CLAUDE_CODE), None, LearningWorkPhase.CAPTURE)
    assert dict(result.environment)["MAX_THINKING_TOKENS"] == "1024"


def test_resource_policy_is_only_injected_for_exact_new_goal_marker(tmp_path):
    from agent_memory_lab.experiment_orchestrator.pandas_goal_gateway import pandas_goal_runtime_profile
    from agent_memory_lab.experiment_orchestrator.pandas_goal_resources import resource_runtime_profile, THREAD_ENVIRONMENT
    from agent_memory_lab.experiment_orchestrator.learning_production_runtime import build_learning_gateway_phase_profiles
    base = _gateway_profile(tmp_path, provider=AgentProvider.CODEX, learning_phase=LearningWorkPhase.DIAGNOSTIC)
    values = {f.name: getattr(base, f.name) for f in fields(base) if f.name != "profile_content_sha256"}
    values["sidecar_program"] = build_production_gateway_sidecar_program(node_executable=base.sidecar_program.node_executable)
    values["profile_content_sha256"] = production_gateway_profile_content_sha256(**values)
    base = ProductionGatewayProfile(**values)
    goal = pandas_goal_runtime_profile(base)
    old = build_learning_gateway_phase_profiles(goal).capture
    updated = build_learning_gateway_phase_profiles(resource_runtime_profile(goal)).capture
    request = AgentProcessRequest(("codex", "exec", "--", "public task"))
    assert apply_pandas_process_policy(request, old, LearningPhaseEffort.LOW, LearningWorkPhase.DIAGNOSTIC).environment == ()
    result = apply_pandas_process_policy(request, updated, LearningPhaseEffort.LOW, LearningWorkPhase.DIAGNOSTIC)
    assert result.environment == THREAD_ENVIRONMENT
    assert 'web_search="disabled"' in result.arguments
    assert result.arguments[-1] == "public task"


@pytest.mark.parametrize("effort", [LearningPhaseEffort.MEDIUM, LearningPhaseEffort.HIGH])
def test_astra_medium_is_explicit_hash_bound_and_keeps_offline_resource_policy(tmp_path, effort):
    from agent_memory_lab.experiment_orchestrator.pandas_probe_policy import astra_medium_runtime_profile
    from agent_memory_lab.experiment_orchestrator.pandas_goal_gateway import pandas_goal_runtime_profile
    from agent_memory_lab.experiment_orchestrator.pandas_goal_resources import resource_runtime_profile, THREAD_ENVIRONMENT
    from agent_memory_lab.experiment_orchestrator.learning_production_runtime import build_learning_gateway_phase_profiles
    from tests.unit.test_pandas_goal_gateway import _profile
    base = _profile(tmp_path)
    updated = resource_runtime_profile(pandas_goal_runtime_profile(
        astra_medium_runtime_profile(base, effort=effort.value), max_model_requests=300))
    phases = build_learning_gateway_phase_profiles(updated)
    diagnostic = phases.diagnostic
    assert diagnostic.model_runtime.requested_model_id == 'gpt-6-astra'
    assert diagnostic.model_runtime.resolved_model_id == 'gpt-6-astra'
    assert diagnostic.profile_content_sha256 == diagnostic.expected_content_sha256()
    assert diagnostic.profile_content_sha256 != base.profile_content_sha256
    request = AgentProcessRequest(('codex', 'exec', '--model', 'gpt-5.6-sol', '--', 'public task'))
    from agent_memory_lab.implementations.agents.codex.declared_gateway import validate_codex_declared_gateway_process_arguments
    validate_codex_declared_gateway_process_arguments(request.arguments)
    result = apply_pandas_process_policy(request, diagnostic, effort, LearningWorkPhase.DIAGNOSTIC)
    assert 'web_search="disabled"' in result.arguments
    assert result.environment == THREAD_ENVIRONMENT
    assert result.arguments[result.arguments.index('--model') + 1] == 'gpt-6-astra'
    assert request.arguments[request.arguments.index('--model') + 1] == 'gpt-5.6-sol'
    assert 'model_supports_reasoning_summaries=true' in result.arguments
    assert 'model_reasoning_summary="none"' in result.arguments
    assert 'verbosity' not in {p.name for p in diagnostic.model_runtime.model_request_parameters}
    with pytest.raises(ValueError):
        apply_pandas_process_policy(request, phases.capture, effort, LearningWorkPhase.DIAGNOSTIC)
    with pytest.raises(ValueError):
        apply_pandas_process_policy(request, diagnostic, effort, LearningWorkPhase.CAPTURE)
    captured = apply_pandas_process_policy(request, phases.capture, LearningPhaseEffort.LOW, LearningWorkPhase.CAPTURE)
    assert captured.environment == THREAD_ENVIRONMENT
    with pytest.raises(ValueError):
        astra_medium_runtime_profile(_profile(tmp_path, AgentProvider.CLAUDE_CODE))
