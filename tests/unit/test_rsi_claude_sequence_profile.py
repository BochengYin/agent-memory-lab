"""Sequence capture is an exact opt-in; historical Claude gates stay closed."""

from dataclasses import fields, replace
import hashlib

import pytest

from agent_memory_lab.experiment_orchestrator import memory_probe_claude_sequence_profile as sequence
from agent_memory_lab.experiment_orchestrator.learning_production_runtime import build_learning_gateway_phase_profiles
from agent_memory_lab.experiment_orchestrator.pandas_probe_policy import apply_pandas_process_policy
from agent_memory_lab.model_gateway.profile import ProductionGatewayProfile, production_gateway_profile_content_sha256
from agent_memory_lab.model_gateway.runtime import GatewaySidecarProgram
from agent_memory_lab.models.agent import AgentProcessRequest
from agent_memory_lab.models.experiment import ModelRequestParameter
from agent_memory_lab.models.learning_protocol import LearningPhaseEffort as Effort
from agent_memory_lab.models.learning_runtime import LearningWorkPhase as Phase
from tests.unit.test_rsi_memory_profiles import _base
from tools.rsi_memory_study.profiles import build_rsi_profile


def _profile(tmp_path, *, capture=False):
    return build_rsi_profile(_base(tmp_path, sequence.PROFILE_ID), sequence.PROFILE_ID,
                             role="source" if capture else "reader", inline_capture=capture)


def _rehash(profile, **changes):
    values = {f.name: getattr(profile, f.name) for f in fields(profile)
              if f.name != "profile_content_sha256"}
    values.update(changes)
    values["profile_content_sha256"] = production_gateway_profile_content_sha256(**values)
    return ProductionGatewayProfile(**values)


def _with_source(profile, source):
    return _rehash(profile, sidecar_program=GatewaySidecarProgram(
        node_executable=profile.sidecar_program.node_executable, server_source=source,
        server_source_sha256=hashlib.sha256(source.encode()).hexdigest()))


def _request(effort, *, resume=False):
    return AgentProcessRequest(("/usr/local/bin/claude", "--effort", effort, "--print",
        "--model", "claude-sonnet-4-5", "--resume" if resume else "--session-id",
        "original-review-provider-session", "--", "public café 中文 --effort high"))


def test_source_capture_optin_preserves_model_controls_and_does_not_claim_observation(tmp_path):
    base = _base(tmp_path, sequence.PROFILE_ID)
    old = build_rsi_profile(base, "claude-sonnet5-low").gateway_profile
    resolved = build_rsi_profile(base, sequence.PROFILE_ID, role="source", inline_capture=True)
    profile = resolved.gateway_profile
    assert sequence.is_claude_sequence_profile(profile)
    assert not sequence.is_claude_sequence_profile(old)
    assert profile.sidecar_program.server_source == sequence.CLIENT_MARKER + old.sidecar_program.server_source
    assert profile.model_runtime == old.model_runtime
    assert profile.attempt_gateway_policy == old.attempt_gateway_policy
    assert profile.oauth_bootstrap_gateway_policy == old.oauth_bootstrap_gateway_policy
    assert profile.profile_content_sha256 != old.profile_content_sha256
    metadata = resolved.metadata()
    assert metadata["wire_observation_status"] == "not_observed"
    assert metadata["inline_capture_requested"] is metadata["inline_capture_supported"] is True
    assert metadata["expected_diagnostic_wire"] == metadata["expected_capture_wire"]
    assert metadata["expected_capture_wire"]["parameters"] == sequence.PARAMETERS
    assert metadata["capture_plan_effort"] == "low"


@pytest.mark.parametrize("phase,effort", [(Phase.DIAGNOSTIC, Effort.HIGH), (Phase.CAPTURE, Effort.LOW)])
def test_exact_two_phases_keep_actual_low_and_original_resume_identity(tmp_path, phase, effort):
    resolved = _profile(tmp_path, capture=True)
    profile = build_learning_gateway_phase_profiles(resolved.gateway_profile).for_phase(phase)
    request = _request(effort.value, resume=phase is Phase.CAPTURE)
    actual = apply_pandas_process_policy(request, profile, effort, phase)
    head = actual.arguments[:actual.arguments.index("--")]
    assert head[head.index("--model") + 1] == "claude-sonnet-5"
    assert head[head.index("--effort") + 1] == "low"
    assert actual.arguments[-1] == request.arguments[-1]
    assert ("--resume" in head) == (phase is Phase.CAPTURE)
    assert head[-1] == "original-review-provider-session"
    assert "WebSearch,WebFetch" in head
    assert request.arguments[2] == effort.value


@pytest.mark.parametrize("phase,effort", [
    (Phase.DIAGNOSTIC, None), (Phase.DIAGNOSTIC, Effort.LOW), (Phase.DIAGNOSTIC, Effort.MEDIUM),
    (Phase.CAPTURE, None), (Phase.CAPTURE, Effort.MEDIUM), (Phase.CAPTURE, Effort.HIGH),
])
def test_sequence_rejects_implicit_or_crossed_phase_tiers(tmp_path, phase, effort):
    profile = _profile(tmp_path).gateway_profile
    with pytest.raises(ValueError, match="diagnostic high or capture low"):
        apply_pandas_process_policy(_request((effort or Effort.LOW).value), profile, effort, phase)


@pytest.mark.parametrize("profile_id", ["claude-sonnet5-low", "claude-sonnet5-medium",
    "claude-sonnet5-high", "claude-sonnet5-max", "claude-sonnet5-low-lessons-v1"])
def test_historical_adaptive_profiles_still_reject_capture(tmp_path, profile_id):
    base = _base(tmp_path, profile_id)
    old = build_rsi_profile(base, profile_id).gateway_profile
    with pytest.raises(ValueError):
        build_rsi_profile(base, profile_id, role="source", inline_capture=True)
    with pytest.raises(ValueError, match="diagnostic high phase"):
        apply_pandas_process_policy(_request("low", resume=True), old, Effort.LOW, Phase.CAPTURE)


def test_rehashed_marker_with_changed_effort_or_request_limit_is_rejected(tmp_path):
    profile = _profile(tmp_path).gateway_profile
    wrong_model = replace(profile.model_runtime, model_request_parameters=tuple(
        ModelRequestParameter(p.name, "high") if p.name == "effort" else p
        for p in profile.model_runtime.model_request_parameters))
    wrong_policy = replace(profile.attempt_gateway_policy, model=replace(
        profile.attempt_gateway_policy.model, max_provider_requests_per_attempt=101))
    invalid = [_rehash(profile, model_runtime=wrong_model), _rehash(profile, attempt_gateway_policy=wrong_policy),
        _with_source(profile, sequence.CLIENT_MARKER + profile.sidecar_program.server_source),
        _with_source(profile, "// moved marker\n" + profile.sidecar_program.server_source)]
    for candidate in invalid:
        with pytest.raises(ValueError, match="exact marked"):
            apply_pandas_process_policy(_request("low"), candidate, Effort.LOW, Phase.CAPTURE)
    with pytest.raises(ValueError, match="unmarked"):
        sequence.mark_sequence_profile(profile)


def test_existing_lesson_profile_cannot_be_relabelled_as_sequence(tmp_path):
    old = build_rsi_profile(_base(tmp_path, sequence.PROFILE_ID), "claude-sonnet5-low-lessons-v1").gateway_profile
    with pytest.raises(ValueError, match="unmarked"):
        sequence.mark_sequence_profile(old)
