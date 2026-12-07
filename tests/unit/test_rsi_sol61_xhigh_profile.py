"""Prospective finite Sol6.1 XHIGH guards; not executed during the live freeze."""
from dataclasses import replace
from pathlib import PurePosixPath
import hashlib

import pytest

from agent_memory_lab.authentication import AgentProvider
from agent_memory_lab.experiment_orchestrator.learning_production_runtime import build_learning_gateway_phase_profiles
from agent_memory_lab.experiment_orchestrator.pandas_probe_policy import (
    ASTRA_MAX_MARKER, SOL61_XHIGH_MARKER, SOL61_HIGH_MARKER, SOL61_MEDIUM_MARKER,
    apply_pandas_process_policy, sol61_xhigh_profile, sol61_xhigh_runtime_profile, sol61_high_profile, sol61_medium_profile,
)
from agent_memory_lab.model_gateway.profile import LearningGatewayPhaseProfiles
from agent_memory_lab.model_gateway.runtime import GatewaySidecarProgram
from agent_memory_lab.models.agent import AgentProcessRequest
from agent_memory_lab.models.experiment import ModelRequestParameter
from agent_memory_lab.models.learning_protocol import LearningPhaseEffort
from agent_memory_lab.models.learning_runtime import LearningWorkPhase
from tests.unit.test_rsi_memory_profiles import _base
from tests.unit.test_rsi_sol61_medium_profile import _rehashed, _request
from tools.rsi_memory_study.profiles import build_rsi_profile, get_profile_spec


def _phases(tmp_path):
    resolution = build_rsi_profile(_base(tmp_path, "codex-pinned-low"), "codex-sol61-xhigh",
                                   role="source", inline_capture=True)
    return resolution, build_learning_gateway_phase_profiles(resolution.gateway_profile)


def test_xhigh_identity_phase_declarations_and_frozen_controls(tmp_path):
    original = _base(tmp_path, "codex-pinned-low")
    resolution, phases = _phases(tmp_path)
    assert get_profile_spec("codex-sol61-xhigh").plan_diagnostic_effort == "high"
    for profile, effort in ((phases.diagnostic, "xhigh"), (phases.capture, "low")):
        assert sol61_xhigh_profile(profile) and not sol61_high_profile(profile) and not sol61_medium_profile(profile)
        assert profile.model_runtime.requested_model_id == profile.model_runtime.resolved_model_id == "gpt-6.1-sol"
        assert {p.name: p.value for p in profile.model_runtime.model_request_parameters} == {
            "parallel_tool_calls": False, "reasoning_effort": effort}
        assert profile.attempt_gateway_policy == original.attempt_gateway_policy
        assert profile.oauth_bootstrap_gateway_policy == original.oauth_bootstrap_gateway_policy
    metadata = resolution.metadata()
    assert metadata["expected_provider_effort"] == "xhigh"
    assert metadata["plan_diagnostic_effort"] == "high"
    assert metadata["expected_capture_wire"]["parameters"]["reasoning_effort"] == "low"
    assert metadata["wire_observation_status"] == "not_observed"
    assert metadata["attempt_request_limit"] == 100


def test_xhigh_rewrites_only_trusted_diagnostic_effort_and_model_preserving_context_and_prompt(tmp_path):
    actual = tmp_path / "native-workdir"
    actual.mkdir()
    cwd = PurePosixPath(actual.relative_to(tmp_path).as_posix())
    environment = (("AML_SOL61_PUBLIC_CONTEXT", "preserve-benign-nonempty-value"),)
    prompt = 'PUBLIC_PROMPT --model gpt-5.6-sol model_reasoning_effort="medium"'
    _, phases = _phases(tmp_path)
    for phase, effort, profile in (
        (LearningWorkPhase.DIAGNOSTIC, LearningPhaseEffort.HIGH, phases.diagnostic),
        (LearningWorkPhase.CAPTURE, LearningPhaseEffort.LOW, phases.capture),
    ):
        request = _request(effort, prompt, working_directory=cwd, environment=environment)
        updated = apply_pandas_process_policy(request, profile, effort, phase)
        head = updated.arguments[:updated.arguments.index("--")]
        assert head.count("--model") == 1
        assert head[head.index("--model") + 1] == "gpt-6.1-sol"
        expected = "xhigh" if phase is LearningWorkPhase.DIAGNOSTIC else "low"
        assert head.count(f'model_reasoning_effort="{expected}"') == 1
        original_head = request.arguments[:request.arguments.index("--")]
        assert original_head.count(f'model_reasoning_effort="{effort.value}"') == 1
        assert head.count('model_reasoning_effort="high"') == 0
        assert updated.arguments[updated.arguments.index("--"):] == ("--", prompt)
        assert request.arguments[request.arguments.index("--model") + 1] == "gpt-5.6-sol"
        assert updated.working_directory == request.working_directory == cwd != PurePosixPath(".")
        assert updated.environment == request.environment == environment
        assert 'web_search="disabled"' in head


@pytest.mark.parametrize("phase,effort", [
    (LearningWorkPhase.DIAGNOSTIC, None),
    (LearningWorkPhase.DIAGNOSTIC, LearningPhaseEffort.LOW),
    (LearningWorkPhase.DIAGNOSTIC, LearningPhaseEffort.MEDIUM),
    (LearningWorkPhase.CAPTURE, None),
    (LearningWorkPhase.CAPTURE, LearningPhaseEffort.MEDIUM),
    (LearningWorkPhase.CAPTURE, LearningPhaseEffort.HIGH),
])
def test_xhigh_rejects_every_other_phase_effort_pair(tmp_path, phase, effort):
    _, phases = _phases(tmp_path)
    with pytest.raises(ValueError, match="diagnostic high or capture low"):
        apply_pandas_process_policy(_request(LearningPhaseEffort.HIGH), phases.for_phase(phase), effort, phase)


@pytest.mark.parametrize("change", ["requested", "resolved", "agent", "provider", "contract",
    "duplicate_marker", "medium_marker", "high_marker", "astra_marker", "parallel", "wrong_effort", "extra", "duplicate_parameter"])
def test_xhigh_identity_guards_include_rehash_in_rejection_scope(tmp_path, change):
    resolution, _ = _phases(tmp_path)
    profile = resolution.diagnostic_profile()
    with pytest.raises(ValueError):
        if change in ("requested", "resolved"):
            model_changes = {change + "_model_id": "gpt-6-sol"}
            bad = _rehashed(profile, model_runtime=replace(profile.model_runtime, **model_changes))
        elif change == "agent":
            bad = _rehashed(profile, coding_agent_id="claude-code")
        elif change == "provider":
            bad = _rehashed(profile, provider=AgentProvider.CLAUDE_CODE)
        elif change == "contract":
            bad = _rehashed(profile, profile_contract_id="different-profile")
        elif change in ("duplicate_marker", "medium_marker", "high_marker", "astra_marker"):
            marker = {"duplicate_marker": SOL61_XHIGH_MARKER, "medium_marker": SOL61_MEDIUM_MARKER,
                      "high_marker": SOL61_HIGH_MARKER, "astra_marker": ASTRA_MAX_MARKER}[change]
            source = marker + profile.sidecar_program.server_source
            bad = _rehashed(profile, sidecar_program=GatewaySidecarProgram(
                node_executable=profile.sidecar_program.node_executable, server_source=source,
                server_source_sha256=hashlib.sha256(source.encode()).hexdigest()))
        else:
            parameters = profile.model_runtime.model_request_parameters
            if change in ("parallel", "wrong_effort"):
                name, value = ("parallel_tool_calls", True) if change == "parallel" else ("reasoning_effort", "medium")
                parameters = tuple(ModelRequestParameter(p.name, value) if p.name == name else p for p in parameters)
            else:
                parameters += (ModelRequestParameter("verbosity", "low") if change == "extra"
                               else ModelRequestParameter("reasoning_effort", "high"),)
            bad = _rehashed(profile, model_runtime=replace(profile.model_runtime, model_request_parameters=parameters))
        sol61_xhigh_profile(bad)


@pytest.mark.parametrize("head", [
    ("exec", "--model", "gpt-5.6-sol"),
    ("--config", 'model_reasoning_effort="medium"', "exec", "--model", "gpt-5.6-sol"),
    ("--config", 'model_reasoning_effort="xhigh"', "exec", "--model", "gpt-5.6-sol"),
    ("--config", 'model_reasoning_effort="high"', "exec", "--model", "gpt-6.1-sol"),
    ("--config", 'model_reasoning_effort="high"', "exec", "--model", "gpt-5.6-sol", "--model", "gpt-5.6-sol"),
    ("--config", 'model_reasoning_effort="high"', "--config", 'model_reasoning_effort="high"', "exec", "--model", "gpt-5.6-sol"),
    ('--config=model_reasoning_effort="high"', "exec", "--model", "gpt-5.6-sol"),
    ("--config", 'model_reasoning_effort="high"', "exec", "--model=gpt-5.6-sol"),
    ("--config", 'model_reasoning_effort="high"', "exec", "-m", "gpt-5.6-sol"),
])
def test_xhigh_rejects_missing_duplicate_joined_and_wrong_native_slots(tmp_path, head):
    resolution, _ = _phases(tmp_path)
    with pytest.raises(ValueError):
        apply_pandas_process_policy(AgentProcessRequest(("codex", *head, "--", "PUBLIC_PROMPT")),
            resolution.diagnostic_profile(), LearningPhaseEffort.HIGH, LearningWorkPhase.DIAGNOSTIC)


@pytest.mark.parametrize("phase,effort", [("diagnostic", "medium"), ("diagnostic", "high"), ("capture", "high"), ("capture", "xhigh")])
def test_phase_profile_validator_rejects_downgraded_diagnostic_or_high_capture(tmp_path, phase, effort):
    _, phases = _phases(tmp_path)
    with pytest.raises(ValueError):
        profile = getattr(phases, phase)
        runtime = replace(profile.model_runtime, model_request_parameters=tuple(
            ModelRequestParameter(p.name, effort) if p.name == "reasoning_effort" else p
            for p in profile.model_runtime.model_request_parameters))
        bad = _rehashed(profile, model_runtime=runtime)
        LearningGatewayPhaseProfiles(**{name: bad if name == phase else getattr(phases, name)
                                       for name in ("diagnostic", "capture")})


def test_xhigh_factory_rejects_reapplication_and_medium_profile(tmp_path):
    original = _base(tmp_path, "codex-pinned-low")
    for profile_id in ("codex-sol61-xhigh", "codex-sol61-high", "codex-sol61-medium", "codex-astra-max"):
        transformed = build_rsi_profile(original, profile_id)
        with pytest.raises(ValueError, match="original pinned"):
            sol61_xhigh_runtime_profile(transformed.gateway_profile)
    for unsupported in ("codex-sol61-low", "codex-sol61-ultra", "codex-sol61-max", "codex-sol62-high"):
        with pytest.raises(ValueError, match="unsupported"):
            get_profile_spec(unsupported)


@pytest.mark.parametrize("old_id", ["codex-sol61-medium", "codex-sol61-high"])
@pytest.mark.parametrize("boundary", ["process", "builder", "phase_pair"])
def test_xhigh_marker_cannot_ride_an_old_capture_low_profile(tmp_path, old_id, boundary):
    old = build_rsi_profile(_base(tmp_path, "codex-pinned-low"), old_id)
    profile = build_learning_gateway_phase_profiles(old.gateway_profile).capture
    assert {p.name: p.value for p in profile.model_runtime.model_request_parameters} == {
        "parallel_tool_calls": False, "reasoning_effort": "low"}
    with pytest.raises(ValueError, match="Sol6.1 xhigh profile identity differs"):
        source = SOL61_XHIGH_MARKER + profile.sidecar_program.server_source
        bad = _rehashed(profile, sidecar_program=GatewaySidecarProgram(
            node_executable=profile.sidecar_program.node_executable, server_source=source,
            server_source_sha256=hashlib.sha256(source.encode()).hexdigest()))
        if boundary == "process":
            apply_pandas_process_policy(_request(LearningPhaseEffort.LOW), bad,
                LearningPhaseEffort.LOW, LearningWorkPhase.CAPTURE)
        elif boundary == "builder":
            build_learning_gateway_phase_profiles(bad)
        else:
            LearningGatewayPhaseProfiles(diagnostic=bad, capture=bad)


def test_xhigh_contract_check_precedes_legacy_process_early_return(tmp_path):
    _, phases = _phases(tmp_path)
    with pytest.raises(ValueError, match="Sol6.1 xhigh profile identity differs"):
        bad = _rehashed(phases.capture, profile_contract_id="different-contract")
        apply_pandas_process_policy(_request(LearningPhaseEffort.LOW), bad,
            LearningPhaseEffort.LOW, LearningWorkPhase.CAPTURE)


def test_xhigh_requires_an_explicit_work_phase(tmp_path):
    _, phases = _phases(tmp_path)
    with pytest.raises(ValueError, match="diagnostic high or capture low"):
        apply_pandas_process_policy(_request(LearningPhaseEffort.HIGH), phases.diagnostic,
            LearningPhaseEffort.HIGH, None)
