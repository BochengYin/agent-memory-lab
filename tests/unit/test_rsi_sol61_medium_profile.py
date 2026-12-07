"""Prepared Sol6.1 admission tests; not run during live-stage freeze."""
from dataclasses import fields, replace
from pathlib import PurePosixPath
import hashlib

import pytest

from agent_memory_lab.experiment_orchestrator.learning_production_runtime import build_learning_gateway_phase_profiles
from agent_memory_lab.experiment_orchestrator.pandas_probe_policy import (
    SOL61_MEDIUM_MARKER, apply_pandas_process_policy, sol61_medium_profile,
    sol61_medium_runtime_profile,
)
from agent_memory_lab.implementations.agents.codex.learning_declared_gateway import build_codex_probe_gateway_global_arguments
from agent_memory_lab.model_gateway.profile import ProductionGatewayProfile, production_gateway_profile_content_sha256
from agent_memory_lab.model_gateway.runtime import GatewaySidecarProgram
from agent_memory_lab.models.agent import AgentProcessRequest
from agent_memory_lab.models.learning_protocol import LearningPhaseEffort
from agent_memory_lab.models.learning_runtime import LearningWorkPhase
from tests.unit.test_rsi_memory_profiles import _base
from tools.rsi_memory_study.profiles import build_rsi_profile, get_profile_spec


def _rehashed(profile, **changes):
    values = {f.name: getattr(profile, f.name) for f in fields(profile)
              if f.name != "profile_content_sha256"}
    values.update(changes)
    values["profile_content_sha256"] = production_gateway_profile_content_sha256(**values)
    return ProductionGatewayProfile(**values)


def _request(effort, prompt="PUBLIC_PROMPT --model gpt-5.6-sol", *,
             working_directory=PurePosixPath("."), environment=()):
    gateway = build_codex_probe_gateway_global_arguments("model", effort)
    return AgentProcessRequest(("codex", *gateway, "exec", "--model", "gpt-5.6-sol", "--", prompt),
                               working_directory=working_directory, environment=environment)


def test_sol61_medium_identity_and_default_medium_low_phases(tmp_path):
    original = _base(tmp_path, "codex-pinned-low")
    resolution = build_rsi_profile(original, "codex-sol61-medium", role="source", inline_capture=True)
    metadata = resolution.metadata()
    phases = build_learning_gateway_phase_profiles(resolution.gateway_profile)
    assert get_profile_spec("codex-sol61-medium").plan_diagnostic_effort == "medium"
    for profile, effort in ((phases.diagnostic, "medium"), (phases.capture, "low")):
        assert profile.model_runtime.requested_model_id == profile.model_runtime.resolved_model_id == "gpt-6.1-sol"
        assert {p.name: p.value for p in profile.model_runtime.model_request_parameters} == {
            "parallel_tool_calls": False, "reasoning_effort": effort}
        assert sol61_medium_profile(profile)
    assert metadata["expected_provider_effort"] == "medium"
    assert metadata["expected_capture_wire"]["parameters"]["reasoning_effort"] == "low"
    assert metadata["wire_observation_status"] == "not_observed"
    assert resolution.gateway_profile.attempt_gateway_policy == original.attempt_gateway_policy
    assert resolution.gateway_profile.oauth_bootstrap_gateway_policy == original.oauth_bootstrap_gateway_policy
    assert metadata["attempt_request_limit"] == 100


def test_sol61_changes_only_validated_model_slot_and_keeps_prompt_and_effort(tmp_path):
    actual_workdir = tmp_path / "native-workdir"
    actual_workdir.mkdir()
    working_directory = PurePosixPath(actual_workdir.relative_to(tmp_path).as_posix())
    environment = (("AML_SOL61_PUBLIC_CONTEXT", "preserve-benign-value"),)
    assert actual_workdir.is_dir() and working_directory != PurePosixPath(".")
    resolution = build_rsi_profile(_base(tmp_path, "codex-pinned-low"), "codex-sol61-medium")
    phases = build_learning_gateway_phase_profiles(resolution.gateway_profile)
    for phase, effort, profile in (
            (LearningWorkPhase.DIAGNOSTIC, LearningPhaseEffort.MEDIUM, phases.diagnostic),
            (LearningWorkPhase.CAPTURE, LearningPhaseEffort.LOW, phases.capture)):
        request = _request(effort, working_directory=working_directory, environment=environment)
        updated = apply_pandas_process_policy(request, profile, effort, phase)
        head = updated.arguments[:updated.arguments.index("--")]
        assert head[head.index("--model") + 1] == "gpt-6.1-sol"
        assert head.count(f'model_reasoning_effort="{effort.value}"') == 1
        assert updated.arguments[updated.arguments.index("--"):] == request.arguments[request.arguments.index("--"):]
        assert updated.working_directory == request.working_directory == working_directory
        assert updated.environment == request.environment == environment
        assert updated.environment and updated.working_directory != PurePosixPath(".")
        assert 'web_search="disabled"' in head
        assert request.arguments[request.arguments.index("--model") + 1] == "gpt-5.6-sol"


@pytest.mark.parametrize("phase,effort", [
    (LearningWorkPhase.DIAGNOSTIC, None),
    (LearningWorkPhase.DIAGNOSTIC, LearningPhaseEffort.LOW),
    (LearningWorkPhase.DIAGNOSTIC, LearningPhaseEffort.HIGH),
    (LearningWorkPhase.CAPTURE, None),
    (LearningWorkPhase.CAPTURE, LearningPhaseEffort.MEDIUM),
    (LearningWorkPhase.CAPTURE, LearningPhaseEffort.HIGH),
])
def test_sol61_rejects_other_phase_effort_pairs(tmp_path, phase, effort):
    resolution = build_rsi_profile(_base(tmp_path, "codex-pinned-low"), "codex-sol61-medium")
    profile = build_learning_gateway_phase_profiles(resolution.gateway_profile).for_phase(phase)
    with pytest.raises(ValueError, match="diagnostic medium or capture low"):
        apply_pandas_process_policy(_request(LearningPhaseEffort.MEDIUM), profile, effort, phase)


@pytest.mark.parametrize("change", ["model", "agent", "marker", "conflict", "parallel", "extra_parameter"])
def test_sol61_rejects_each_identity_boundary_including_rehash(tmp_path, change):
    resolution = build_rsi_profile(_base(tmp_path, "codex-pinned-low"), "codex-sol61-medium")
    profile = resolution.diagnostic_profile()
    with pytest.raises(ValueError):
        if change == "model":
            bad = _rehashed(profile, model_runtime=replace(profile.model_runtime, requested_model_id="gpt-6-sol", resolved_model_id="gpt-6-sol"))
        elif change == "agent":
            bad = _rehashed(profile, coding_agent_id="claude-code")
        elif change in ("marker", "conflict"):
            source = (SOL61_MEDIUM_MARKER if change == "marker" else "// rsi-explicit-astra-max-v1\n") + profile.sidecar_program.server_source
            bad = _rehashed(profile, sidecar_program=GatewaySidecarProgram(
                node_executable=profile.sidecar_program.node_executable, server_source=source,
                server_source_sha256=hashlib.sha256(source.encode()).hexdigest()))
        else:
            from agent_memory_lab.models.experiment import ModelRequestParameter
            parameters = (tuple(ModelRequestParameter(p.name, True) if p.name == "parallel_tool_calls" else p
                                for p in profile.model_runtime.model_request_parameters)
                          if change == "parallel" else profile.model_runtime.model_request_parameters +
                          (ModelRequestParameter("verbosity", "low"),))
            bad = _rehashed(profile, model_runtime=replace(profile.model_runtime, model_request_parameters=parameters))
        sol61_medium_profile(bad)


@pytest.mark.parametrize("head", [
    ("exec", "--model", "gpt-5.6-sol"),
    ("--config", 'model_reasoning_effort="high"', "exec", "--model", "gpt-5.6-sol"),
    ("--config", 'model_reasoning_effort="medium"', "exec", "--model", "gpt-6.1-sol"),
    ("--config", 'model_reasoning_effort="medium"', "exec", "--model", "gpt-5.6-sol", "--model", "gpt-5.6-sol"),
    ("--config", 'model_reasoning_effort="medium"', "--config", 'model_reasoning_effort="medium"', "exec", "--model", "gpt-5.6-sol"),
    ('--config=model_reasoning_effort="medium"', "exec", "--model", "gpt-5.6-sol"),
])
def test_sol61_requires_unique_original_model_and_effort_slots(tmp_path, head):
    profile = build_rsi_profile(_base(tmp_path, "codex-pinned-low"), "codex-sol61-medium").diagnostic_profile()
    with pytest.raises(ValueError):
        apply_pandas_process_policy(AgentProcessRequest(("codex", *head, "--", "PUBLIC_PROMPT")),
            profile, LearningPhaseEffort.MEDIUM, LearningWorkPhase.DIAGNOSTIC)


def test_sol61_requires_unmodified_original_factory_and_finite_registry(tmp_path):
    original = _base(tmp_path, "codex-pinned-low")
    transformed = build_rsi_profile(original, "codex-sol61-medium")
    with pytest.raises(ValueError, match="original pinned"):
        sol61_medium_runtime_profile(transformed.gateway_profile)
    for name in ("codex-sol61-low", "codex-sol61-ultra", "codex-sol61-max", "codex-sol62-medium"):
        with pytest.raises(ValueError, match="unsupported"):
            get_profile_spec(name)
