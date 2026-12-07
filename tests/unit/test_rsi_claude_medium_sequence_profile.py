"""MED sequence phases are explicit; neither old identities nor limits change."""

from dataclasses import replace

import pytest

from agent_memory_lab.experiment_orchestrator import memory_probe_claude_medium_sequence_profile as medium
from agent_memory_lab.experiment_orchestrator import memory_probe_claude_sequence_profile as low
from agent_memory_lab.experiment_orchestrator.learning_production_runtime import build_learning_gateway_phase_profiles
from agent_memory_lab.experiment_orchestrator.pandas_probe_policy import apply_pandas_process_policy
from agent_memory_lab.models.experiment import ModelRequestParameter
from agent_memory_lab.models.learning_protocol import LearningPhaseEffort as Effort
from agent_memory_lab.models.learning_runtime import LearningWorkPhase as Phase
from tests.unit.test_rsi_claude_sequence_profile import _rehash, _request, _with_source
from tests.unit.test_rsi_memory_profiles import _base
from tools.rsi_memory_study.profiles import build_rsi_profile


def _profile(tmp_path, *, capture=False):
    return build_rsi_profile(_base(tmp_path, medium.PROFILE_ID), medium.PROFILE_ID,
                             role="source" if capture else "reader", inline_capture=capture)


def test_new_medium_capture_has_independent_identity_and_preserves_frozen_controls(tmp_path):
    base = _base(tmp_path, medium.PROFILE_ID)
    original = build_rsi_profile(base, "claude-sonnet5-medium").gateway_profile
    resolved = build_rsi_profile(base, medium.PROFILE_ID, role="source", inline_capture=True)
    profile = resolved.gateway_profile
    assert medium.is_claude_medium_sequence_profile(profile)
    assert not low.is_claude_sequence_profile(profile)
    assert not medium.is_claude_medium_sequence_profile(original)
    assert profile.sidecar_program.server_source == medium.CLIENT_MARKER + original.sidecar_program.server_source
    assert profile.model_runtime == original.model_runtime
    assert original.attempt_gateway_policy.model.max_provider_requests_per_attempt == 100
    assert profile.attempt_gateway_policy.model.max_provider_requests_per_attempt == 300
    assert replace(profile.attempt_gateway_policy, model=replace(profile.attempt_gateway_policy.model,
        max_provider_requests_per_attempt=100)) == original.attempt_gateway_policy
    assert profile.oauth_bootstrap_gateway_policy == original.oauth_bootstrap_gateway_policy
    assert profile.profile_content_sha256 != original.profile_content_sha256
    metadata = resolved.metadata()
    assert metadata["expected_diagnostic_wire"] == metadata["expected_capture_wire"]
    assert metadata["expected_capture_wire"]["parameters"] == medium.PARAMETERS
    assert metadata["capture_plan_effort"] == "low"
    assert metadata["expected_provider_effort"] == "medium"
    assert metadata["wire_observation_status"] == "not_observed"
    assert "actual-MEDIUM/90" in metadata["writer_execution"]


@pytest.mark.parametrize("phase,effort", [(Phase.DIAGNOSTIC, Effort.HIGH), (Phase.CAPTURE, Effort.LOW)])
def test_two_neutral_tiers_both_map_to_actual_medium_and_retain_resume_identity(tmp_path, phase, effort):
    resolved = _profile(tmp_path, capture=True)
    profile = build_learning_gateway_phase_profiles(resolved.gateway_profile).for_phase(phase)
    request = _request(effort.value, resume=phase is Phase.CAPTURE)
    actual = apply_pandas_process_policy(request, profile, effort, phase)
    head = actual.arguments[:actual.arguments.index("--")]
    assert head[head.index("--model") + 1] == "claude-sonnet-5"
    assert head[head.index("--effort") + 1] == "medium"
    assert ("--resume" in head) == (phase is Phase.CAPTURE)
    assert head[-1] == "original-review-provider-session"
    assert "WebSearch,WebFetch" in head
    assert actual.arguments[-1] == request.arguments[-1]
    assert request.arguments[2] == effort.value


@pytest.mark.parametrize("phase,effort", [
    (Phase.DIAGNOSTIC, None), (Phase.DIAGNOSTIC, Effort.LOW), (Phase.DIAGNOSTIC, Effort.MEDIUM),
    (Phase.CAPTURE, None), (Phase.CAPTURE, Effort.MEDIUM), (Phase.CAPTURE, Effort.HIGH),
])
def test_implicit_and_crossed_tiers_are_rejected_even_if_the_cli_would_be_medium(tmp_path, phase, effort):
    profile = _profile(tmp_path).gateway_profile
    with pytest.raises(ValueError, match="neutral diagnostic high or capture low"):
        apply_pandas_process_policy(_request((effort or Effort.LOW).value), profile, effort, phase)


@pytest.mark.parametrize("profile_id", ["claude-sonnet5-low", "claude-sonnet5-medium",
    "claude-sonnet5-high", "claude-sonnet5-max", "claude-sonnet5-low-lessons-v1"])
def test_old_generic_and_lesson_identities_still_reject_capture(tmp_path, profile_id):
    base = _base(tmp_path, profile_id)
    original = build_rsi_profile(base, profile_id).gateway_profile
    with pytest.raises(ValueError):
        build_rsi_profile(base, profile_id, role="source", inline_capture=True)
    with pytest.raises(ValueError, match="diagnostic high phase"):
        apply_pandas_process_policy(_request("low", resume=True), original, Effort.LOW, Phase.CAPTURE)


def test_low_sequence_still_uses_low_and_cannot_be_relabelled_medium(tmp_path):
    profile = build_rsi_profile(_base(tmp_path, low.PROFILE_ID), low.PROFILE_ID,
                               role="source", inline_capture=True).gateway_profile
    actual = apply_pandas_process_policy(_request("low", resume=True), profile, Effort.LOW, Phase.CAPTURE)
    assert actual.arguments[actual.arguments.index("--effort") + 1] == "low"
    assert not medium.is_claude_medium_sequence_profile(profile)
    with pytest.raises(ValueError, match="unmarked"):
        medium.mark_medium_sequence_profile(profile)


def test_rehashed_medium_marker_cannot_change_effort_limits_or_stack_old_identity(tmp_path):
    profile = _profile(tmp_path).gateway_profile
    wrong_runtime = replace(profile.model_runtime, model_request_parameters=tuple(
        ModelRequestParameter(p.name, "low") if p.name == "effort" else p
        for p in profile.model_runtime.model_request_parameters))
    wrong_policy = replace(profile.attempt_gateway_policy, model=replace(
        profile.attempt_gateway_policy.model, max_provider_requests_per_attempt=101))
    invalid = [_rehash(profile, model_runtime=wrong_runtime), _rehash(profile, attempt_gateway_policy=wrong_policy),
        _with_source(profile, medium.CLIENT_MARKER + profile.sidecar_program.server_source),
        _with_source(profile, profile.sidecar_program.server_source + low.CLIENT_MARKER)]
    for candidate in invalid:
        with pytest.raises(ValueError):
            apply_pandas_process_policy(_request("low"), candidate, Effort.LOW, Phase.CAPTURE)
    with pytest.raises(ValueError, match="unmarked"):
        medium.mark_medium_sequence_profile(profile)

@pytest.mark.parametrize('cap,rate,window',[(100,20,60),(300,21,60),(300,20,61)])
def test_marked_profile_cannot_claim_legacy100_or_different_rate(tmp_path,cap,rate,window):
    original=_profile(tmp_path).gateway_profile
    policy=replace(original.attempt_gateway_policy,model=replace(original.attempt_gateway_policy.model,
        max_provider_requests_per_attempt=cap, rate=replace(original.attempt_gateway_policy.model.rate,
            max_provider_requests=rate,window_seconds=window)))
    invalid=_rehash(original,attempt_gateway_policy=policy)
    with pytest.raises(ValueError):medium.is_claude_medium_sequence_profile(invalid)
