"""Credential-free profile, process-policy and actual gateway wire checks."""

from dataclasses import fields
import hashlib
import json
import os
import shutil
import subprocess
import uuid

import pytest

from agent_memory_lab.authentication import AgentProvider
from agent_memory_lab.experiment_orchestrator.pandas_probe_policy import apply_pandas_process_policy
from agent_memory_lab.model_gateway.profile import ProductionGatewayProfile, production_gateway_profile_content_sha256
from agent_memory_lab.models.agent import AgentProcessRequest
from agent_memory_lab.models.experiment import ModelRequestParameter
from agent_memory_lab.models.learning_protocol import LearningPhaseEffort
from agent_memory_lab.models.learning_runtime import LearningWorkPhase
from tests.unit.test_pandas_goal_gateway import _profile
from tools.rsi_memory_study.profiles import (
    available_profile_ids, build_rsi_profile, get_profile_spec,
)


def _base(tmp_path, profile_id):
    spec = get_profile_spec(profile_id)
    provider = AgentProvider.CODEX if spec.agent_id == "codex" else AgentProvider.CLAUDE_CODE
    original = _profile(tmp_path, provider)
    if provider is AgentProvider.CLAUDE_CODE:
        return original
    from dataclasses import replace
    values = {f.name: getattr(original, f.name) for f in fields(original)
              if f.name != "profile_content_sha256"}
    values["model_runtime"] = replace(original.model_runtime,
        requested_model_id="gpt-5.6-sol", resolved_model_id="gpt-5.6-sol",
        model_request_parameters=(ModelRequestParameter("parallel_tool_calls", False),
                                  ModelRequestParameter("reasoning_effort", "high"),
                                  ModelRequestParameter("verbosity", "low")))
    values["profile_content_sha256"] = production_gateway_profile_content_sha256(**values)
    return ProductionGatewayProfile(**values)


def test_registry_is_finite_and_separates_neutral_tier_from_provider_effort():
    assert available_profile_ids() == (
        "codex-pinned-low", "codex-pinned-medium", "codex-pinned-medium-context01441", "codex-pinned-high-context01441", "codex-pinned-xhigh-context01441", "codex-astra-low", "codex-astra-medium", "codex-astra-high",
        "codex-astra-xhigh", "codex-astra-max",
        "codex-sol61-medium", "codex-sol61-high", "codex-sol61-xhigh",
        "codex-sol61-medium-memory-v2",
        "codex-sol61-medium-multirepo-sequence-v1",
        "codex-sol61-low-cli01591", "codex-sol61-medium-cli01591", "codex-sol61-high-cli01591", "codex-sol61-xhigh-cli01591", "codex-sol61-max-cli01591",
        "codex-astra-max-cli01591", "codex-terra-medium-cli01591",
        "claude-sonnet5-low", "claude-sonnet5-medium", "claude-sonnet5-high", "claude-sonnet5-max",
        "claude-sonnet5-low-lessons-v1",
        "claude-sonnet5-low-sequence-v1",
        "claude-sonnet5-medium-multirepo-sequence-v1",
    )
    for effort in ("low", "medium", "high", "max"):
        spec = get_profile_spec(f"claude-sonnet5-{effort}")
        assert spec.provider_effort == effort
        assert spec.plan_diagnostic_effort == "high"
    for invalid in ("codex-pinned-high", "codex-astra-ultra", "claude-sonnet5-ultra", None):
        with pytest.raises(ValueError, match="unsupported"):
            get_profile_spec(invalid)


def test_astra_xhigh_uses_high_plan_and_emits_xhigh_only_for_diagnostic(tmp_path):
    from agent_memory_lab.experiment_orchestrator.learning_production_runtime import (
        build_learning_gateway_phase_profiles,
    )
    from agent_memory_lab.implementations.agents.codex.declared_gateway import (
        validate_codex_declared_gateway_process_arguments,
    )
    from agent_memory_lab.implementations.agents.codex.learning_declared_gateway import (
        build_codex_probe_gateway_global_arguments,
    )

    original = _base(tmp_path, "codex-pinned-low")
    resolved = build_rsi_profile(original, "codex-astra-xhigh", role="source", inline_capture=True)
    metadata = resolved.metadata()
    assert metadata["plan_diagnostic_effort"] == "high"
    assert metadata["expected_provider_effort"] == "xhigh"
    assert metadata["expected_diagnostic_wire"] == {
        "requested_model_id": "gpt-6-astra", "resolved_model_id": "gpt-6-astra",
        "parameters": {"parallel_tool_calls": False, "reasoning_effort": "xhigh"},
    }
    assert metadata["expected_capture_wire"]["parameters"]["reasoning_effort"] == "low"
    assert metadata["attempt_request_limit"] == 100
    assert resolved.gateway_profile.attempt_gateway_policy == original.attempt_gateway_policy
    raw = ("codex", "exec", "--model", "gpt-5.6-sol", "--", 'prompt model_reasoning_effort="high"')
    validate_codex_declared_gateway_process_arguments(raw)
    for effort, phase, profile, expected in (
        (LearningPhaseEffort.HIGH, LearningWorkPhase.DIAGNOSTIC, resolved.diagnostic_profile(), "xhigh"),
        (LearningPhaseEffort.LOW, LearningWorkPhase.CAPTURE,
         build_learning_gateway_phase_profiles(resolved.gateway_profile).capture, "low"),
    ):
        gateway = build_codex_probe_gateway_global_arguments("model", effort)
        request = AgentProcessRequest((raw[0], *gateway, *raw[1:]))
        updated = apply_pandas_process_policy(request, profile, effort, phase)
        head = updated.arguments[:updated.arguments.index("--")]
        assert head.count(f'model_reasoning_effort="{expected}"') == 1
        assert head[head.index("--model") + 1] == "gpt-6-astra"
        assert 'web_search="disabled"' in head
        assert updated.arguments[-1] == raw[-1]
        assert request.arguments == (raw[0], *gateway, *raw[1:])


def test_astra_xhigh_rejects_a_rehashed_wrong_agent_identity(tmp_path):
    resolved = build_rsi_profile(_base(tmp_path, "codex-pinned-low"), "codex-astra-xhigh")
    values = {f.name: getattr(resolved.diagnostic_profile(), f.name) for f in fields(ProductionGatewayProfile)
              if f.name != "profile_content_sha256"}
    values["coding_agent_id"] = "claude-code"
    values["profile_content_sha256"] = production_gateway_profile_content_sha256(**values)
    wrong = ProductionGatewayProfile(**values)
    request = AgentProcessRequest(("codex", "--config", 'model_reasoning_effort="high"',
                                   "exec", "--model", "gpt-5.6-sol", "--", "prompt"))
    with pytest.raises(ValueError, match="identity"):
        apply_pandas_process_policy(request, wrong, LearningPhaseEffort.HIGH, LearningWorkPhase.DIAGNOSTIC)


@pytest.mark.parametrize("head", [
    ("exec", "--model", "gpt-5.6-sol"),
    ("--config", 'model_reasoning_effort="medium"', "exec", "--model", "gpt-5.6-sol"),
    ("--config", 'model_reasoning_effort="high"', "--config", 'model_reasoning_effort="high"',
     "exec", "--model", "gpt-5.6-sol"),
    ('--config=model_reasoning_effort="high"', "exec", "--model", "gpt-5.6-sol"),
    ("--config", 'model_reasoning_effort="high"', '--config=model_reasoning_effort="high"',
     "exec", "--model", "gpt-5.6-sol"),
    ("-c", 'model_reasoning_effort="high"', "exec", "--model", "gpt-5.6-sol"),
    ("--config", 'model_reasoning_effort="high"', "exec", "--model"),
    ("--config", 'model_reasoning_effort="high"', "exec", "--model", "gpt-5.6-sol",
     "--model", "gpt-5.6-sol"),
    ("--config", 'model_reasoning_effort="high"', "exec", "--model", "gpt-5.6-sol",
     "--model=gpt-6-astra"),
])
def test_astra_xhigh_requires_unique_validated_model_and_effort_slots(tmp_path, head):
    resolved = build_rsi_profile(_base(tmp_path, "codex-pinned-low"), "codex-astra-xhigh")
    request = AgentProcessRequest(("codex", *head, "--", 'model_reasoning_effort="high" --model gpt-5.6-sol'))
    with pytest.raises(ValueError):
        apply_pandas_process_policy(request, resolved.diagnostic_profile(),
                                    LearningPhaseEffort.HIGH, LearningWorkPhase.DIAGNOSTIC)


@pytest.mark.parametrize("phase,effort", [
    (LearningWorkPhase.DIAGNOSTIC, None),
    (LearningWorkPhase.DIAGNOSTIC, LearningPhaseEffort.LOW),
    (LearningWorkPhase.DIAGNOSTIC, LearningPhaseEffort.MEDIUM),
    (LearningWorkPhase.CAPTURE, None),
    (LearningWorkPhase.CAPTURE, LearningPhaseEffort.MEDIUM),
    (LearningWorkPhase.CAPTURE, LearningPhaseEffort.HIGH),
])
def test_astra_xhigh_requires_explicit_high_diagnostic_or_low_capture(tmp_path, phase, effort):
    from agent_memory_lab.experiment_orchestrator.learning_production_runtime import build_learning_gateway_phase_profiles
    resolved = build_rsi_profile(_base(tmp_path, "codex-pinned-low"), "codex-astra-xhigh")
    profile = build_learning_gateway_phase_profiles(resolved.gateway_profile).for_phase(phase)
    request = AgentProcessRequest(("codex", "--config", 'model_reasoning_effort="low"',
                                   "exec", "--model", "gpt-5.6-sol", "--", "prompt"))
    with pytest.raises(ValueError, match="diagnostic high or capture low"):
        apply_pandas_process_policy(request, profile, effort, phase)


@pytest.mark.parametrize("extra_marker", [
    "// rsi-explicit-astra-max-v1\n",
    "// rsi-explicit-astra-xhigh-v1\n",
    "// pandas-goal-explicit-astra-high-v1\n",
    "// rsi-explicit-astra-low-v1\n",
    "// pandas-goal-explicit-astra-medium-v2\n",
])
def test_astra_xhigh_rejects_duplicate_and_conflicting_markers(tmp_path, extra_marker):
    from agent_memory_lab.experiment_orchestrator.learning_production_runtime import build_learning_gateway_phase_profiles
    from agent_memory_lab.model_gateway.runtime import GatewaySidecarProgram
    resolved = build_rsi_profile(_base(tmp_path, "codex-pinned-low"), "codex-astra-xhigh")
    original = resolved.diagnostic_profile()
    source = extra_marker + original.sidecar_program.server_source
    values = {f.name: getattr(original, f.name) for f in fields(original)
              if f.name != "profile_content_sha256"}
    values["sidecar_program"] = GatewaySidecarProgram(
        node_executable=original.sidecar_program.node_executable, server_source=source,
        server_source_sha256=hashlib.sha256(source.encode()).hexdigest())
    values["profile_content_sha256"] = production_gateway_profile_content_sha256(**values)
    with pytest.raises(ValueError, match="identity"):
        build_learning_gateway_phase_profiles(ProductionGatewayProfile(**values))


def test_astra_xhigh_factory_retains_finite_model_effort_and_original_boundary(tmp_path):
    from agent_memory_lab.experiment_orchestrator.pandas_probe_policy import astra_medium_runtime_profile
    original = _base(tmp_path, "codex-pinned-low")
    with pytest.raises(ValueError, match="effort"):
        astra_medium_runtime_profile(original, effort="ultra")
    updated = build_rsi_profile(original, "codex-astra-xhigh")
    with pytest.raises(ValueError, match="original pinned"):
        astra_medium_runtime_profile(updated.gateway_profile, effort="xhigh")
    for name in ("codex-astra-max-plus", "codex-terra-high", "codex-astra-ultra"):
        with pytest.raises(ValueError, match="unsupported"):
            get_profile_spec(name)


@pytest.mark.parametrize("downgraded", ["medium", "high"])
def test_astra_xhigh_rejects_a_downgraded_diagnostic_runtime(tmp_path, downgraded):
    from dataclasses import replace
    from agent_memory_lab.experiment_orchestrator.learning_production_runtime import build_learning_gateway_phase_profiles
    from agent_memory_lab.model_gateway.profile import LearningGatewayPhaseProfiles
    resolved = build_rsi_profile(_base(tmp_path, "codex-pinned-low"), "codex-astra-xhigh")
    phases = build_learning_gateway_phase_profiles(resolved.gateway_profile)
    original = phases.diagnostic
    values = {f.name: getattr(original, f.name) for f in fields(original)
              if f.name != "profile_content_sha256"}
    values["model_runtime"] = replace(original.model_runtime, model_request_parameters=(
        ModelRequestParameter("parallel_tool_calls", False),
        ModelRequestParameter("reasoning_effort", downgraded)))
    values["profile_content_sha256"] = production_gateway_profile_content_sha256(**values)
    wrong = ProductionGatewayProfile(**values)
    with pytest.raises(ValueError, match="admitted diagnostic"):
        LearningGatewayPhaseProfiles(diagnostic=wrong, capture=phases.capture)
    request = AgentProcessRequest(("codex", "--config", 'model_reasoning_effort="high"',
                                   "exec", "--model", "gpt-5.6-sol", "--", "prompt"))
    with pytest.raises(ValueError, match="wire effort"):
        apply_pandas_process_policy(request, wrong, LearningPhaseEffort.HIGH, LearningWorkPhase.DIAGNOSTIC)


@pytest.mark.parametrize("profile_id", available_profile_ids())
def test_factory_binds_expected_parameters_and_preserves_frozen_controls(tmp_path, profile_id):
    original = _base(tmp_path, profile_id)
    old_hash = original.profile_content_sha256
    updated = build_rsi_profile(original, profile_id)
    profile = updated.gateway_profile
    metadata = updated.metadata()
    assert original.profile_content_sha256 == old_hash
    assert "function pandasNetworkEnvelopeRejection(" not in original.sidecar_program.server_source
    assert "function pandasNetworkEnvelopeRejection(" in profile.sidecar_program.server_source
    assert profile.profile_content_sha256 == profile.expected_content_sha256() != old_hash
    if profile_id in ("codex-sol61-medium-multirepo-sequence-v1", "claude-sonnet5-medium-multirepo-sequence-v1"):
        from dataclasses import replace
        assert profile.attempt_gateway_policy.model.max_provider_requests_per_attempt == 300
        assert original.attempt_gateway_policy.model.max_provider_requests_per_attempt == 100
        assert replace(profile.attempt_gateway_policy, model=replace(profile.attempt_gateway_policy.model,
            max_provider_requests_per_attempt=100)) == original.attempt_gateway_policy
        assert metadata["attempt_request_limit"] == 300
    else:
        assert profile.attempt_gateway_policy == original.attempt_gateway_policy
        assert metadata["attempt_request_limit"] == 100
    assert profile.oauth_bootstrap_gateway_policy == original.oauth_bootstrap_gateway_policy
    assert metadata["attempt_rate_limit"] == {"requests": 20, "window_seconds": 60}
    assert metadata["wire_observation_status"] == "not_observed"
    wire = metadata["expected_diagnostic_wire"]
    assert wire["requested_model_id"] == wire["resolved_model_id"] == updated.spec.model_id
    if updated.agent_id == "codex":
        assert wire["parameters"]["reasoning_effort"] == updated.spec.provider_effort
    else:
        assert wire["parameters"] == {
            "effort": updated.spec.provider_effort, "max_tokens": 32000, "thinking_type": "adaptive"}
        assert metadata["plan_diagnostic_effort"] == "high"
        if profile_id in ("claude-sonnet5-low-sequence-v1", "claude-sonnet5-medium-multirepo-sequence-v1"):
            assert metadata["expected_capture_wire"] == wire
        else:
            assert metadata["expected_capture_wire"] is None
    subprocess.run([shutil.which("node"), "--check", "-"], input=profile.sidecar_program.server_source,
                   text=True, capture_output=True, check=True, timeout=10)
    json.dumps(metadata, allow_nan=False)


@pytest.mark.parametrize("profile_id", available_profile_ids())
def test_source_capture_is_proven_for_codex_and_rejected_for_adaptive_claude(tmp_path, profile_id):
    original = _base(tmp_path, profile_id)
    if profile_id == "codex-sol61-medium-multirepo-sequence-v1":
        from agent_memory_lab.experiment_orchestrator import memory_probe_codex_medium_sequence_profile as new
        updated=build_rsi_profile(original,profile_id,role="source",inline_capture=True)
        assert updated.metadata()["expected_capture_wire"]["parameters"] == new.PARAMETERS
        assert updated.metadata()["capture_plan_effort"] == "medium"
        from agent_memory_lab.experiment_orchestrator.learning_production_runtime import build_learning_gateway_phase_profiles
        capture=build_learning_gateway_phase_profiles(updated.gateway_profile).capture
        request=AgentProcessRequest(new.expected_gateway_arguments("source experience only",capture_thread_id="synthetic-review"))
        assert apply_pandas_process_policy(request,capture,LearningPhaseEffort.MEDIUM,LearningWorkPhase.CAPTURE).arguments==new.expected_effective_arguments("source experience only",capture_thread_id="synthetic-review")
        with pytest.raises(ValueError):apply_pandas_process_policy(request,capture,LearningPhaseEffort.LOW,LearningWorkPhase.CAPTURE)
        return
    if profile_id in ("claude-sonnet5-low-sequence-v1", "claude-sonnet5-medium-multirepo-sequence-v1"):
        updated = build_rsi_profile(original, profile_id, role="source", inline_capture=True)
        assert updated.metadata()["expected_capture_wire"]["parameters"] == {
            "effort": get_profile_spec(profile_id).provider_effort, "max_tokens": 32000, "thinking_type": "adaptive"}
        return
    if profile_id == "claude-sonnet5-low-lessons-v1":
        for role, capture in (("source", False), ("source", True), ("writer", False)):
            with pytest.raises(ValueError, match="capture-free diagnostic readers"):
                build_rsi_profile(original, profile_id, role=role, inline_capture=capture)
        return
    if profile_id in ("codex-pinned-xhigh-context01441", "codex-pinned-high-context01441", "codex-pinned-medium-context01441", "codex-sol61-low-cli01591", "codex-sol61-medium-cli01591", "codex-sol61-high-cli01591", "codex-sol61-xhigh-cli01591", "codex-sol61-max-cli01591", "codex-astra-max-cli01591", "codex-terra-medium-cli01591"):
        for role, capture in (("source", False), ("source", True), ("writer", False)):
            with pytest.raises(ValueError, match="NONE-only diagnostic readers"):
                build_rsi_profile(original, profile_id, role=role, inline_capture=capture)
        return
    if get_profile_spec(profile_id).agent_id == "claude-code":
        with pytest.raises(ValueError, match="inline capture is unsupported"):
            build_rsi_profile(original, profile_id, role="source", inline_capture=True)
        source = build_rsi_profile(original, profile_id, role="source", inline_capture=False)
        writer = build_rsi_profile(original, profile_id, role="writer")
        assert source.role == "source" and not source.inline_capture
        assert writer.role == "writer" and not writer.inline_capture
        assert writer.metadata()["expected_provider_effort"] == get_profile_spec(profile_id).provider_effort
        return
    updated = build_rsi_profile(original, profile_id, role="source", inline_capture=True)
    assert updated.metadata()["expected_capture_wire"]["parameters"]["reasoning_effort"] == "low"
    assert updated.metadata()["expected_capture_wire"]["requested_model_id"] == updated.spec.model_id
    from agent_memory_lab.experiment_orchestrator.learning_production_runtime import build_learning_gateway_phase_profiles
    capture = build_learning_gateway_phase_profiles(updated.gateway_profile).capture
    request = AgentProcessRequest(("codex", "exec", "--model", "gpt-5.6-sol", "--", "source experience only"))
    from agent_memory_lab.implementations.agents.codex.declared_gateway import validate_codex_declared_gateway_process_arguments
    from agent_memory_lab.implementations.agents.codex.learning_declared_gateway import build_codex_probe_gateway_global_arguments
    validate_codex_declared_gateway_process_arguments(request.arguments)
    gateway = build_codex_probe_gateway_global_arguments("model", LearningPhaseEffort.LOW)
    request = AgentProcessRequest((request.arguments[0], *gateway, *request.arguments[1:]))
    result = apply_pandas_process_policy(request, capture, LearningPhaseEffort.LOW, LearningWorkPhase.CAPTURE)
    assert result.arguments[result.arguments.index("--model") + 1] == updated.spec.model_id
    assert 'web_search="disabled"' in result.arguments
    assert result.arguments[-1] == "source experience only"


def test_factory_rejects_mismatched_provider_model_roles_and_reapplied_policy(tmp_path):
    codex = _base(tmp_path, "codex-pinned-low")
    claude = _base(tmp_path, "claude-sonnet5-low")
    with pytest.raises(ValueError, match="provider"):
        build_rsi_profile(claude, "codex-astra-high")
    with pytest.raises(ValueError, match="provider"):
        build_rsi_profile(codex, "claude-sonnet5-max")
    with pytest.raises(ValueError, match="pinned original model"):
        build_rsi_profile(_profile(tmp_path), "codex-pinned-low")
    with pytest.raises(ValueError, match="role"):
        build_rsi_profile(codex, "codex-pinned-low", role="capture")
    with pytest.raises(ValueError, match="only a source"):
        build_rsi_profile(codex, "codex-pinned-low", inline_capture=True)
    updated = build_rsi_profile(codex, "codex-pinned-low")
    with pytest.raises(ValueError, match="already applied"):
        build_rsi_profile(updated.gateway_profile, "codex-pinned-low")


@pytest.mark.parametrize("profile_id", available_profile_ids())
def test_real_gateway_accepts_only_declared_wire_and_keeps_network_guard(tmp_path, monkeypatch, profile_id):
    from agent_memory_lab.experiment_orchestrator import pandas_probe_network as network
    from tests.integration import test_production_gateway_sidecar_contract as contract

    monkeypatch.setattr(network, "NETWORK_EVIDENCE_PATH", str(tmp_path / "network.json"))
    updated = build_rsi_profile(_base(tmp_path, profile_id), profile_id)
    profile = updated.gateway_profile
    diagnostic = updated.diagnostic_profile()
    source = profile.sidecar_program.server_source
    monkeypatch.setattr(contract, "PRODUCTION_GATEWAY_SIDECAR_SOURCE", source)
    monkeypatch.setattr(contract, "PRODUCTION_GATEWAY_SIDECAR_SOURCE_SHA256", hashlib.sha256(source.encode()).hexdigest())
    provider = profile.provider
    if provider is AgentProvider.CODEX:
        request = {"model": updated.spec.model_id,
                   "reasoning": {"effort": updated.spec.provider_effort},
                   "parallel_tool_calls": False, "input": []}
        if profile_id.startswith("codex-pinned-"):
            request["text"] = {"verbosity": "low"}
        if profile_id in ("codex-pinned-xhigh-context01441", "codex-pinned-high-context01441", "codex-pinned-medium-context01441", "codex-sol61-low-cli01591", "codex-sol61-medium-cli01591", "codex-sol61-high-cli01591", "codex-sol61-xhigh-cli01591", "codex-sol61-max-cli01591", "codex-astra-max-cli01591", "codex-terra-medium-cli01591", "codex-sol61-medium-memory-v2", "codex-sol61-medium-multirepo-sequence-v1"):
            request["text"] = {"verbosity": "low"}
            request["reasoning"]["context"] = "all_turns"
        wrong = {**request, "reasoning": {**request["reasoning"], "effort": (
            "high" if profile_id in ("codex-astra-xhigh", "codex-astra-max", "codex-sol61-xhigh", "codex-sol61-xhigh-cli01591", "codex-sol61-max-cli01591", "codex-astra-max-cli01591")
            else "medium" if updated.spec.provider_effort != "medium" else "low")}}
        blocked_tool = {"type": "web_search"}
        path = "/backend-api/codex/responses"
    else:
        request = {"model": updated.spec.model_id, "max_tokens": 32000,
                   "thinking": {"type": "adaptive"},
                   "output_config": {"effort": updated.spec.provider_effort}, "messages": []}
        wrong = {**request, "output_config": {"effort": "max" if updated.spec.provider_effort != "max" else "low"}}
        blocked_tool = {"name": "WebSearch", "input_schema": {}}
        path = "/v1/messages"
    encode = lambda body: json.dumps(body).encode()
    with (contract._running_tls_provider(tmp_path) as (port, upstream),
          contract._running_sidecar(upstream_port=port, provider=provider)):
        upstream.codex_response_model = updated.spec.model_id
        upstream.claude_response_model = updated.spec.model_id
        runtime = contract._runtime(provider)
        runtime.open_oauth_bootstrap(bootstrap_id="rsi-profile-bootstrap")
        runtime.close_oauth_bootstrap()
        contract._activate(runtime, attempt_id="rsi-profile-attempt", grant_id="rsi-profile-grant",
            provider=provider, model_runtime=diagnostic.model_runtime,
            policy=contract._attempt_policy_with_limits(
                policy_id="rsi-profile-policy", provider=provider,
                model_requests=1 if profile_id in ("codex-astra-xhigh", "codex-astra-max", "codex-sol61-high", "codex-sol61-xhigh", "codex-sol61-max-cli01591") else 10,
                model_rate=1 if profile_id in ("codex-astra-xhigh", "codex-astra-max", "codex-sol61-high", "codex-sol61-xhigh", "codex-sol61-max-cli01591") else 10))
        assert contract._send_model_request(encode(wrong), path=path)[0] == 400
        if profile_id in ("codex-astra-xhigh", "codex-astra-max", "codex-sol61-high", "codex-sol61-xhigh", "codex-sol61-max-cli01591"):
            assert contract._send_model_request(encode({key: value for key, value in request.items()
                if key != "reasoning"}), path=path)[0] == 400
        assert contract._send_model_request(encode({**request, "tools": [blocked_tool]}), path=path)[0] == 403
        assert contract._send_model_request(encode(request), path=path)[0] == 200
        if profile_id in ("codex-astra-xhigh", "codex-astra-max", "codex-sol61-high", "codex-sol61-xhigh", "codex-sol61-max-cli01591"):
            assert contract._send_model_request(encode(request), path=path)[0] == 429
        closed = contract._close(runtime, "rsi-profile-grant", late=False)
        assert closed.grant_evidence.gateway_usage_seal.model_provider_request_count == 1
        assert len(upstream.requests) == 1
        assert json.loads(upstream.requests[0]["body"]) == request
        observation = closed.grant_evidence.model_runtime_observation
        assert observation.inference_request_count == 1
        assert observation.inference_parameter_capture_complete is True
        assert observation.model_runtime == diagnostic.model_runtime
        if profile_id in ("codex-astra-xhigh", "codex-astra-max", "codex-sol61-high", "codex-sol61-xhigh", "codex-sol61-max-cli01591"):
            policy_evidence = closed.grant_evidence.gateway_usage_seal.attempt_gateway_policy_evidence.model
            assert policy_evidence.request_limit_verdict.value == "limit_enforced"
    network_evidence = json.loads((tmp_path / "network.json").read_text())
    assert network_evidence["rejected_requests"] == 1


# Historical selected-parameter collector only. It intentionally retains its
# original scope and is NOT evidence of complete inference parameter capture.
# The versioned context01441 tests expose the omitted reasoning.context field;
# full-contract qualification uses its own actual captured-body/native controls.
_NATIVE_CAPTURE_SCRIPT = r'''
import http.server,json,os,signal,subprocess,sys,threading
config=json.loads(sys.argv[1])
home='/tmp/rsi-native-home'
os.makedirs(home+'/.codex',exist_ok=True)
os.makedirs(home+'/.claude',exist_ok=True)
with open(home+'/.codex/auth.json','w') as f:
    json.dump({'OPENAI_API_KEY':'synthetic-rsi-test-not-a-credential'},f)
observed=[]
received=threading.Event()
class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self,*args): pass
    def do_GET(self):
        body=b'{"models":[]}'
        self.send_response(200)
        self.send_header('content-length',str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def do_POST(self):
        n=int(self.headers.get('content-length','0'))
        if n>2*1024*1024:
            self.send_error(413)
            return
        body=json.loads(self.rfile.read(n))
        if self.path.startswith(('/backend-api/codex/responses','/v1/messages')) and 'count_tokens' not in self.path:
            parameters={}
            if 'reasoning' in body and 'effort' in body['reasoning']:
                parameters['reasoning_effort']=body['reasoning']['effort']
            if 'text' in body and 'verbosity' in body['text']:
                parameters['verbosity']=body['text']['verbosity']
            if 'parallel_tool_calls' in body:
                parameters['parallel_tool_calls']=body['parallel_tool_calls']
            if 'max_tokens' in body:
                parameters['max_tokens']=body['max_tokens']
            if 'thinking' in body:
                parameters['thinking_type']=body['thinking'].get('type')
                if 'budget_tokens' in body['thinking']:
                    parameters['thinking_budget_tokens']=body['thinking']['budget_tokens']
            if 'output_config' in body and 'effort' in body['output_config']:
                parameters['effort']=body['output_config']['effort']
            observed.append({'model':body.get('model'),'parameters':parameters})
            received.set()
        reply=b'{"error":{"type":"invalid_request_error","message":"synthetic offline capture complete"}}'
        self.send_response(400)
        self.send_header('content-type','application/json')
        self.send_header('content-length',str(len(reply)))
        self.end_headers()
        try:self.wfile.write(reply)
        except BrokenPipeError:pass
server=http.server.ThreadingHTTPServer(('127.0.0.1',8080),Handler)
threading.Thread(target=server.serve_forever,daemon=True).start()
env={'PATH':'/usr/local/bin:/usr/bin:/bin','HOME':home,
     'CODEX_HOME':home+'/.codex','CLAUDE_CONFIG_DIR':home+'/.claude',
     'ANTHROPIC_BASE_URL':'http://127.0.0.1:8080',
     'ANTHROPIC_AUTH_TOKEN':'synthetic-rsi-test-not-a-credential',
     'CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC':'1'}
process=subprocess.Popen(config['arguments'],env=env,stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,start_new_session=True)
try:
    received.wait(20)
finally:
    if process.poll() is None:
        os.killpg(process.pid,signal.SIGTERM)
    try:process.wait(timeout=3)
    except subprocess.TimeoutExpired:
        os.killpg(process.pid,signal.SIGKILL)
        process.wait(timeout=3)
    server.shutdown()
print(json.dumps({'requests':observed,'exit_code':process.returncode,'network':'none',
                  'host_mounts':False,'credentials':'synthetic-only'}))
'''


# This matrix always runs the immutable782cac image with Codex0.144.1.
# Its successes must never certify a differently versioned native client.
_PINNED_01441_NATIVE_PROFILE_IDS = (
    "codex-pinned-low", "codex-pinned-medium", "codex-astra-low", "codex-astra-medium", "codex-astra-high",
    "codex-astra-xhigh", "codex-astra-max", "codex-sol61-medium", "codex-sol61-high", "codex-sol61-xhigh",
    "claude-sonnet5-low", "claude-sonnet5-medium", "claude-sonnet5-high", "claude-sonnet5-max",
)


def test_old_native_matrix_keeps_legacy_tuple_and_excludes_versioned_context_and_clients():
    new_clients = ("codex-sol61-medium-multirepo-sequence-v1", "codex-sol61-low-cli01591", "codex-sol61-medium-cli01591", "codex-sol61-high-cli01591", "codex-sol61-xhigh-cli01591", "codex-sol61-max-cli01591", "codex-astra-max-cli01591", "codex-terra-medium-cli01591", "codex-sol61-medium-memory-v2", "claude-sonnet5-low-lessons-v1", "claude-sonnet5-low-sequence-v1", "claude-sonnet5-medium-multirepo-sequence-v1")
    assert all(p not in _PINNED_01441_NATIVE_PROFILE_IDS for p in new_clients)
    assert "codex-pinned-medium-context01441" not in _PINNED_01441_NATIVE_PROFILE_IDS
    assert "codex-pinned-high-context01441" not in _PINNED_01441_NATIVE_PROFILE_IDS
    assert "codex-pinned-xhigh-context01441" not in _PINNED_01441_NATIVE_PROFILE_IDS
    assert tuple(p for p in available_profile_ids()
                 if p not in (*new_clients, "codex-pinned-medium-context01441", "codex-pinned-high-context01441", "codex-pinned-xhigh-context01441")) == _PINNED_01441_NATIVE_PROFILE_IDS


@pytest.mark.skipif(os.environ.get("AML_RSI_NATIVE_WIRE") != "1",
                    reason="opt in to pinned Docker CLI capture with AML_RSI_NATIVE_WIRE=1")
@pytest.mark.parametrize("profile_id,inline_capture", [
    *((profile_id, False) for profile_id in _PINNED_01441_NATIVE_PROFILE_IDS),
    *((profile_id, True) for profile_id in _PINNED_01441_NATIVE_PROFILE_IDS
      if get_profile_spec(profile_id).inline_capture_supported),
])
def test_legacy_native_cli_emits_selected_parameter_subset_without_provider_access(tmp_path, profile_id, inline_capture):
    assert profile_id in _PINNED_01441_NATIVE_PROFILE_IDS, "legacy subset capture is not full native inference qualification"
    from agent_memory_lab.implementations.agents.claude_code.agent import ClaudeCodeAgent
    from agent_memory_lab.implementations.agents.codex.agent import CodexCodingAgent
    from agent_memory_lab.implementations.agents.codex.learning_declared_gateway import build_codex_probe_gateway_global_arguments
    from agent_memory_lab.models.agent import StartCodingTaskSessionRequest

    updated = build_rsi_profile(_base(tmp_path, profile_id), profile_id,
                                role="source" if inline_capture else "reader",
                                inline_capture=inline_capture)
    prompt = "Reply with OK."
    start = StartCodingTaskSessionRequest("rsi-native", "offline", "task", 1, prompt)
    effort = LearningPhaseEffort.LOW if inline_capture else LearningPhaseEffort(updated.plan_diagnostic_effort)
    if inline_capture:
        from agent_memory_lab.experiment_orchestrator.learning_production_runtime import build_learning_gateway_phase_profiles
        phase_profile = build_learning_gateway_phase_profiles(updated.gateway_profile).capture
    else:
        phase_profile = updated.diagnostic_profile()
    if updated.agent_id == "codex":
        session = CodexCodingAgent(model="gpt-5.6-sol", externally_sandboxed=True).start_coding_task_session(start)
        original = session._build_arguments(prompt)
        gateway = build_codex_probe_gateway_global_arguments("model", effort)
        arguments = (original[0], *gateway, *original[1:])
        # Only route the local model alias to this container's own loopback.
        arguments = tuple(arg.replace("http://model:8080/", "http://127.0.0.1:8080/") for arg in arguments)
    else:
        session = ClaudeCodeAgent(model="claude-sonnet-4-5", externally_sandboxed=True).start_coding_task_session(start)
        original = session._build_arguments(prompt)
        arguments = (original[0], "--effort", effort.value, *original[1:])
    request = apply_pandas_process_policy(AgentProcessRequest(arguments), phase_profile,
        effort, LearningWorkPhase.CAPTURE if inline_capture else LearningWorkPhase.DIAGNOSTIC)
    name = "aml-rsi-native-" + uuid.uuid4().hex[:12]
    image = "agent-memory-lab-memory-probe-solver@sha256:782cacda4d45d4ec3430a31fecc46bad31421e6a7c33d8439001eb67ef118a41"
    command = ["docker", "run", "--pull=never", "--rm", "--name", name, "--network", "none", "--log-driver", "none",
               "--read-only", "--memory", "768m", "--cpus", "1", "--user", "10001:10001",
               "--tmpfs", "/tmp:rw,nosuid,nodev,mode=1777,size=96m",
               "--tmpfs", "/workspace:rw,nosuid,nodev,mode=1777,size=32m", "--workdir", "/workspace",
               image, "/usr/bin/python3", "-c", _NATIVE_CAPTURE_SCRIPT,
               json.dumps({"arguments": request.arguments})]
    try:
        completed = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True,
                                   text=True, timeout=30, check=False)
        assert completed.returncode == 0, completed.stderr
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=10)
    observed = json.loads(completed.stdout)
    assert observed["network"] == "none" and observed["host_mounts"] is False
    assert observed["credentials"] == "synthetic-only"
    assert observed["requests"], "native CLI did not reach its in-container synthetic endpoint"
    expected = updated.metadata()["expected_capture_wire" if inline_capture else "expected_diagnostic_wire"]
    assert all(request == {
        "model": expected["requested_model_id"], "parameters": expected["parameters"]}
        for request in observed["requests"])
    if profile_id in ("codex-astra-xhigh", "codex-astra-max"):
        print(json.dumps({"profile_id": profile_id, "inline_capture": inline_capture, **observed}, sort_keys=True))


def test_astra_max_uses_high_plan_and_emits_max_only_for_diagnostic(tmp_path):
    from agent_memory_lab.experiment_orchestrator.learning_production_runtime import (
        build_learning_gateway_phase_profiles,
    )
    from agent_memory_lab.implementations.agents.codex.declared_gateway import (
        validate_codex_declared_gateway_process_arguments,
    )
    from agent_memory_lab.implementations.agents.codex.learning_declared_gateway import (
        build_codex_probe_gateway_global_arguments,
    )

    original = _base(tmp_path, "codex-pinned-low")
    resolved = build_rsi_profile(original, "codex-astra-max", role="source", inline_capture=True)
    metadata = resolved.metadata()
    assert metadata["plan_diagnostic_effort"] == "high"
    assert metadata["expected_provider_effort"] == "max"
    assert metadata["expected_diagnostic_wire"] == {
        "requested_model_id": "gpt-6-astra", "resolved_model_id": "gpt-6-astra",
        "parameters": {"parallel_tool_calls": False, "reasoning_effort": "max"},
    }
    assert metadata["expected_capture_wire"]["parameters"]["reasoning_effort"] == "low"
    assert metadata["attempt_request_limit"] == 100
    assert resolved.gateway_profile.attempt_gateway_policy == original.attempt_gateway_policy
    raw = ("codex", "exec", "--model", "gpt-5.6-sol", "--", 'prompt model_reasoning_effort="high"')
    validate_codex_declared_gateway_process_arguments(raw)
    for effort, phase, profile, expected in (
        (LearningPhaseEffort.HIGH, LearningWorkPhase.DIAGNOSTIC, resolved.diagnostic_profile(), "max"),
        (LearningPhaseEffort.LOW, LearningWorkPhase.CAPTURE,
         build_learning_gateway_phase_profiles(resolved.gateway_profile).capture, "low"),
    ):
        gateway = build_codex_probe_gateway_global_arguments("model", effort)
        request = AgentProcessRequest((raw[0], *gateway, *raw[1:]))
        updated = apply_pandas_process_policy(request, profile, effort, phase)
        head = updated.arguments[:updated.arguments.index("--")]
        assert head.count(f'model_reasoning_effort="{expected}"') == 1
        assert head[head.index("--model") + 1] == "gpt-6-astra"
        assert 'web_search="disabled"' in head
        assert updated.arguments[-1] == raw[-1]
        assert request.arguments == (raw[0], *gateway, *raw[1:])


def test_astra_max_rejects_a_rehashed_wrong_agent_identity(tmp_path):
    resolved = build_rsi_profile(_base(tmp_path, "codex-pinned-low"), "codex-astra-max")
    values = {f.name: getattr(resolved.diagnostic_profile(), f.name) for f in fields(ProductionGatewayProfile)
              if f.name != "profile_content_sha256"}
    values["coding_agent_id"] = "claude-code"
    values["profile_content_sha256"] = production_gateway_profile_content_sha256(**values)
    wrong = ProductionGatewayProfile(**values)
    request = AgentProcessRequest(("codex", "--config", 'model_reasoning_effort="high"',
                                   "exec", "--model", "gpt-5.6-sol", "--", "prompt"))
    with pytest.raises(ValueError, match="identity"):
        apply_pandas_process_policy(request, wrong, LearningPhaseEffort.HIGH, LearningWorkPhase.DIAGNOSTIC)


@pytest.mark.parametrize("head", [
    ("exec", "--model", "gpt-5.6-sol"),
    ("--config", 'model_reasoning_effort="medium"', "exec", "--model", "gpt-5.6-sol"),
    ("--config", 'model_reasoning_effort="high"', "--config", 'model_reasoning_effort="high"',
     "exec", "--model", "gpt-5.6-sol"),
    ('--config=model_reasoning_effort="high"', "exec", "--model", "gpt-5.6-sol"),
    ("--config", 'model_reasoning_effort="high"', '--config=model_reasoning_effort="high"',
     "exec", "--model", "gpt-5.6-sol"),
    ("-c", 'model_reasoning_effort="high"', "exec", "--model", "gpt-5.6-sol"),
    ("--config", 'model_reasoning_effort="high"', "exec", "--model"),
    ("--config", 'model_reasoning_effort="high"', "exec", "--model", "gpt-5.6-sol",
     "--model", "gpt-5.6-sol"),
    ("--config", 'model_reasoning_effort="high"', "exec", "--model", "gpt-5.6-sol",
     "--model=gpt-6-astra"),
])
def test_astra_max_requires_unique_validated_model_and_effort_slots(tmp_path, head):
    resolved = build_rsi_profile(_base(tmp_path, "codex-pinned-low"), "codex-astra-max")
    request = AgentProcessRequest(("codex", *head, "--", 'model_reasoning_effort="high" --model gpt-5.6-sol'))
    with pytest.raises(ValueError):
        apply_pandas_process_policy(request, resolved.diagnostic_profile(),
                                    LearningPhaseEffort.HIGH, LearningWorkPhase.DIAGNOSTIC)


@pytest.mark.parametrize("phase,effort", [
    (LearningWorkPhase.DIAGNOSTIC, None),
    (LearningWorkPhase.DIAGNOSTIC, LearningPhaseEffort.LOW),
    (LearningWorkPhase.DIAGNOSTIC, LearningPhaseEffort.MEDIUM),
    (LearningWorkPhase.CAPTURE, None),
    (LearningWorkPhase.CAPTURE, LearningPhaseEffort.MEDIUM),
    (LearningWorkPhase.CAPTURE, LearningPhaseEffort.HIGH),
])
def test_astra_max_requires_explicit_high_diagnostic_or_low_capture(tmp_path, phase, effort):
    from agent_memory_lab.experiment_orchestrator.learning_production_runtime import build_learning_gateway_phase_profiles
    resolved = build_rsi_profile(_base(tmp_path, "codex-pinned-low"), "codex-astra-max")
    profile = build_learning_gateway_phase_profiles(resolved.gateway_profile).for_phase(phase)
    request = AgentProcessRequest(("codex", "--config", 'model_reasoning_effort="low"',
                                   "exec", "--model", "gpt-5.6-sol", "--", "prompt"))
    with pytest.raises(ValueError, match="diagnostic high or capture low"):
        apply_pandas_process_policy(request, profile, effort, phase)


@pytest.mark.parametrize("extra_marker", [
    "// rsi-explicit-astra-max-v1\n",
    "// rsi-explicit-astra-xhigh-v1\n",
    "// rsi-explicit-pinned-codex-medium-v1\n",
    "// pandas-goal-explicit-claude-adaptive-effort-v1\n",
    "// pandas-goal-explicit-astra-high-v1\n",
    "// rsi-explicit-astra-low-v1\n",
    "// pandas-goal-explicit-astra-medium-v2\n",
])
def test_astra_max_rejects_duplicate_and_conflicting_markers(tmp_path, extra_marker):
    from agent_memory_lab.experiment_orchestrator.learning_production_runtime import build_learning_gateway_phase_profiles
    from agent_memory_lab.model_gateway.runtime import GatewaySidecarProgram
    resolved = build_rsi_profile(_base(tmp_path, "codex-pinned-low"), "codex-astra-max")
    original = resolved.diagnostic_profile()
    source = extra_marker + original.sidecar_program.server_source
    values = {f.name: getattr(original, f.name) for f in fields(original)
              if f.name != "profile_content_sha256"}
    values["sidecar_program"] = GatewaySidecarProgram(
        node_executable=original.sidecar_program.node_executable, server_source=source,
        server_source_sha256=hashlib.sha256(source.encode()).hexdigest())
    values["profile_content_sha256"] = production_gateway_profile_content_sha256(**values)
    with pytest.raises(ValueError, match="identity"):
        build_learning_gateway_phase_profiles(ProductionGatewayProfile(**values))



@pytest.mark.parametrize("downgraded", ["low", "medium", "high", "xhigh"])
def test_astra_max_rejects_a_downgraded_diagnostic_runtime(tmp_path, downgraded):
    from dataclasses import replace
    from agent_memory_lab.experiment_orchestrator.learning_production_runtime import build_learning_gateway_phase_profiles
    from agent_memory_lab.model_gateway.profile import LearningGatewayPhaseProfiles
    resolved = build_rsi_profile(_base(tmp_path, "codex-pinned-low"), "codex-astra-max")
    phases = build_learning_gateway_phase_profiles(resolved.gateway_profile)
    original = phases.diagnostic
    values = {f.name: getattr(original, f.name) for f in fields(original)
              if f.name != "profile_content_sha256"}
    values["model_runtime"] = replace(original.model_runtime, model_request_parameters=(
        ModelRequestParameter("parallel_tool_calls", False),
        ModelRequestParameter("reasoning_effort", downgraded)))
    values["profile_content_sha256"] = production_gateway_profile_content_sha256(**values)
    wrong = ProductionGatewayProfile(**values)
    with pytest.raises(ValueError, match="admitted diagnostic"):
        LearningGatewayPhaseProfiles(diagnostic=wrong, capture=phases.capture)
    request = AgentProcessRequest(("codex", "--config", 'model_reasoning_effort="high"',
                                   "exec", "--model", "gpt-5.6-sol", "--", "prompt"))
    with pytest.raises(ValueError, match="wire effort"):
        apply_pandas_process_policy(request, wrong, LearningPhaseEffort.HIGH, LearningWorkPhase.DIAGNOSTIC)



def test_astra_max_factory_requires_original_profile_and_preserves_other_controls(tmp_path):
    from agent_memory_lab.experiment_orchestrator.pandas_probe_policy import astra_medium_runtime_profile
    original = _base(tmp_path, "codex-pinned-low")
    resolved = build_rsi_profile(original, "codex-astra-max")
    assert resolved.gateway_profile.attempt_gateway_policy == original.attempt_gateway_policy
    assert resolved.gateway_profile.oauth_bootstrap_gateway_policy == original.oauth_bootstrap_gateway_policy
    assert resolved.metadata()["offline_policy"] == "local-tools-only-no-remote-input"
    for admitted in ("codex-astra-medium", "codex-astra-high", "codex-astra-xhigh", "codex-astra-max"):
        already = build_rsi_profile(original, admitted)
        with pytest.raises(ValueError, match="original pinned"):
            astra_medium_runtime_profile(already.gateway_profile, effort="max")
    for name in ("codex-astra-max-plus", "codex-terra-max", "codex-pinned-max"):
        with pytest.raises(ValueError, match="unsupported"):
            get_profile_spec(name)


@pytest.mark.parametrize("field,value", [
    ("profile_contract_id", "unrelated-profile"),
    ("provider", AgentProvider.CLAUDE_CODE),
    ("coding_agent_id", "claude-code"),
    ("requested_model_id", "gpt-6-sol"),
    ("resolved_model_id", "gpt-6-sol"),
])
def test_astra_max_rejects_every_identity_boundary(tmp_path, field, value):
    from dataclasses import replace
    from agent_memory_lab.experiment_orchestrator.pandas_probe_policy import astra_max_profile
    resolved = build_rsi_profile(_base(tmp_path, "codex-pinned-low"), "codex-astra-max")
    profile = resolved.diagnostic_profile()
    values = {f.name: getattr(profile, f.name) for f in fields(profile)
              if f.name != "profile_content_sha256"}
    if field in ("requested_model_id", "resolved_model_id"):
        values["model_runtime"] = replace(profile.model_runtime, **{field: value})
    else:
        values[field] = value
    # A provider mutation can already violate the hash-bound route topology.
    # Reject that early boundary too; never weaken it to construct a test profile.
    with pytest.raises(ValueError):
        values["profile_content_sha256"] = production_gateway_profile_content_sha256(**values)
        astra_max_profile(ProductionGatewayProfile(**values))


def test_astra_max_recognizer_requires_exact_profile_type():
    from agent_memory_lab.experiment_orchestrator.pandas_probe_policy import astra_max_profile
    assert astra_max_profile(None) is False
    assert astra_max_profile(object()) is False
