from __future__ import annotations

from dataclasses import replace
from threading import Event
from types import SimpleNamespace

import pytest

from agent_memory_lab.authentication import AgentProvider
from agent_memory_lab.implementations.execution.production_docker import (
    DockerExecutionError,
    _ProductionGatewayCodingTaskEnvironment,
)
from agent_memory_lab.models.learning_production import ExternallySupervisedOpenAgentPhaseRequest
from agent_memory_lab.models.learning_protocol import LearningPhaseEffort
from agent_memory_lab.models.learning_runtime import LearningWorkPhase
from tests.unit.test_production_docker_runtime import _resolved_policies


def request() -> ExternallySupervisedOpenAgentPhaseRequest:
    policies = _resolved_policies()
    return ExternallySupervisedOpenAgentPhaseRequest(
        attempt_id="probe-effort", attempt_policy=policies.attempt_policy,
        phase_deadline_policy=policies.phase_deadline_policy,
        learning_phase=LearningWorkPhase.DIAGNOSTIC, pause_signal=Event(),
        probe_effort=LearningPhaseEffort.LOW,
    )


def test_probe_effort_override_requires_typed_explicit_request() -> None:
    assert request().probe_effort is LearningPhaseEffort.LOW
    assert replace(request(), probe_effort=None).probe_effort is None
    with pytest.raises(ValueError, match="probe_effort"):
        replace(request(), probe_effort="low")


def test_probe_effort_requires_admitted_phase_profiles_before_gateway_activation() -> None:
    environment = object.__new__(_ProductionGatewayCodingTaskEnvironment)
    environment._gateway_profile = SimpleNamespace(provider=AgentProvider.CLAUDE_CODE)
    environment._learning_gateway_profiles = None
    with pytest.raises(DockerExecutionError, match="exact phase-specific gateway profiles"):
        environment._open_agent_phase_transport(
            request=request(), resolved_agent_timeout=300, resolved_close_timeout=30,
        )
