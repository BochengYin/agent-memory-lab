"""Claude probe effort is a CLI declaration, not an inferred token budget."""

import hashlib
from dataclasses import replace
from types import SimpleNamespace

import pytest

from agent_memory_lab.authentication import AgentProvider
from agent_memory_lab.implementations.agents.claude_code.learning_declared_gateway import (
    CLAUDE_LEARNING_GATEWAY_INVOCATION_PROFILE_CONTENT_SHA256,
    build_claude_probe_effort_arguments,
    claude_learning_gateway_invocation_profile_canonical_bytes,
)
from agent_memory_lab.implementations.execution import production_docker
from agent_memory_lab.implementations.execution.production_docker import (
    DockerExecutionError, _ProductionGatewayAgentPhaseLease,
    _ProductionGatewayCodingTaskEnvironment,
)
from agent_memory_lab.models.agent import AgentProcessRequest
from agent_memory_lab.models.learning_protocol import LearningPhaseEffort
from agent_memory_lab.models.learning_runtime import LearningWorkPhase
from tests.unit.test_memory_probe_effort import request


@pytest.mark.parametrize("effort", tuple(LearningPhaseEffort))
def test_explicit_probe_effort_builds_exact_claude_cli_request(effort):
    assert build_claude_probe_effort_arguments(effort) == ("--effort", effort.value)


@pytest.mark.parametrize("value", [None, "low", "medium", "high", 0])
def test_untyped_probe_effort_is_rejected(value):
    with pytest.raises(ValueError, match="LearningPhaseEffort"):
        build_claude_probe_effort_arguments(value)


def test_claude_canonical_learning_bytes_and_digest_remain_exactly_unchanged():
    expected = b'{"effort_argument_template":["--effort","{phase_effort}"],"effort_by_phase":{"capture":"low","diagnostic":"medium"},"schema_version":"agent-memory-lab.claude-learning-gateway-profile/v1"}'
    assert claude_learning_gateway_invocation_profile_canonical_bytes() == expected
    assert CLAUDE_LEARNING_GATEWAY_INVOCATION_PROFILE_CONTENT_SHA256 == "701f2657407c95a0f8d43bcfadccad5f083f8a8414bf92732290b70d36fa9733"
    assert hashlib.sha256(expected).hexdigest() == CLAUDE_LEARNING_GATEWAY_INVOCATION_PROFILE_CONTENT_SHA256


@pytest.mark.parametrize("effort", [None, LearningPhaseEffort.LOW, LearningPhaseEffort.MEDIUM])
@pytest.mark.parametrize("phase", list(LearningWorkPhase))
def test_claude_selects_actual_work_phase_without_relabeling_wire_parameters(effort, phase):
    environment = object.__new__(_ProductionGatewayCodingTaskEnvironment)
    profile = SimpleNamespace(provider=AgentProvider.CLAUDE_CODE,
                              model_runtime=object(), attempt_gateway_policy=object())
    environment._gateway_profile = profile
    selected = []
    def for_phase(observed):
        selected.append(observed)
        return profile
    environment._learning_gateway_profiles = SimpleNamespace(for_phase=for_phase)
    activated = []
    class Activated(Exception):
        pass
    def activate_attempt(**kwargs):
        activated.append(kwargs)
        raise Activated
    environment._gateway_runtime = SimpleNamespace(activate_attempt=activate_attempt)
    with pytest.raises(Activated):
        environment._open_agent_phase_transport(
            request=replace(request(), learning_phase=phase, probe_effort=effort),
            resolved_agent_timeout=300, resolved_close_timeout=30)
    assert selected == [phase]
    assert activated[0]["model_runtime"] is profile.model_runtime


@pytest.mark.parametrize("effort", [None, LearningPhaseEffort.LOW, LearningPhaseEffort.MEDIUM])
@pytest.mark.parametrize("phase", list(LearningWorkPhase))
def test_lease_renders_probe_effort_or_unchanged_legacy_phase_default(monkeypatch, effort, phase):
    lease = object.__new__(_ProductionGatewayAgentPhaseLease)
    lease._profile = SimpleNamespace(provider=AgentProvider.CLAUDE_CODE)
    lease._learning_phase = phase
    lease._probe_effort = effort
    lease._diagnostic_event_sink = None
    lease._progress_error = None
    calls = []
    monkeypatch.setattr(production_docker._DockerAgentPhaseLease, "execute_agent_process",
                        lambda self, req: calls.append(req))
    request_value = AgentProcessRequest(arguments=("/usr/local/bin/claude", "--print", "--", "prompt"))
    lease.execute_agent_process(request_value)
    expected = effort or (LearningPhaseEffort.MEDIUM if phase is LearningWorkPhase.DIAGNOSTIC else LearningPhaseEffort.LOW)
    assert calls[0].arguments == ("/usr/local/bin/claude", "--effort", expected.value, "--print", "--", "prompt")
    assert request_value.arguments == ("/usr/local/bin/claude", "--print", "--", "prompt")


@pytest.mark.parametrize("override", [("--effort", "high"), ("--effort=high",)])
def test_probe_keeps_later_effort_override_rejection(monkeypatch, override):
    lease = object.__new__(_ProductionGatewayAgentPhaseLease)
    lease._profile = SimpleNamespace(provider=AgentProvider.CLAUDE_CODE)
    lease._learning_phase = LearningWorkPhase.DIAGNOSTIC
    lease._probe_effort = LearningPhaseEffort.LOW
    lease._diagnostic_event_sink = None
    lease._progress_error = None
    calls = []
    monkeypatch.setattr(production_docker._DockerAgentPhaseLease, "execute_agent_process",
                        lambda self, req: calls.append(req))
    with pytest.raises(DockerExecutionError, match="effort profile"):
        lease.execute_agent_process(AgentProcessRequest(
            arguments=("/usr/local/bin/claude", *override, "--print", "--", "prompt")))
    assert calls == []
