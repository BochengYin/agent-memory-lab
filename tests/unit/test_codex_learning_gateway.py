import hashlib

import pytest

from agent_memory_lab.implementations.agents.codex.learning_declared_gateway import (
    CODEX_LEARNING_GATEWAY_INVOCATION_PROFILE_CONTENT_SHA256,
    build_codex_learning_gateway_global_arguments,
    build_codex_probe_gateway_global_arguments,
    codex_learning_gateway_invocation_profile_canonical_bytes,
)
from agent_memory_lab.models.learning_protocol import LearningPhaseEffort
from agent_memory_lab.models.learning_runtime import LearningWorkPhase


def test_codex_learning_gateway_uses_medium_for_diagnostic_and_low_for_capture() -> None:
    diagnostic = build_codex_learning_gateway_global_arguments(
        "codex-model",
        LearningWorkPhase.DIAGNOSTIC,
    )
    capture = build_codex_learning_gateway_global_arguments(
        "codex-model",
        LearningWorkPhase.CAPTURE,
    )

    assert 'model_reasoning_effort="medium"' in diagnostic
    assert 'model_reasoning_effort="low"' in capture
    assert 'model_reasoning_effort="high"' not in diagnostic + capture
    assert diagnostic[:-1] == capture[:-1]


def test_codex_learning_gateway_profile_hash_binds_both_phase_templates() -> None:
    canonical = codex_learning_gateway_invocation_profile_canonical_bytes()

    assert hashlib.sha256(canonical).hexdigest() == (
        CODEX_LEARNING_GATEWAY_INVOCATION_PROFILE_CONTENT_SHA256
    )
    assert b'"diagnostic":"medium"' in canonical
    assert b'"capture":"low"' in canonical


@pytest.mark.parametrize("effort", (LearningPhaseEffort.LOW, LearningPhaseEffort.MEDIUM, LearningPhaseEffort.HIGH))
def test_codex_probe_explicit_effort_does_not_change_learning_profile(effort) -> None:
    before = codex_learning_gateway_invocation_profile_canonical_bytes()
    arguments = build_codex_probe_gateway_global_arguments("probe-model", effort)
    assert f'model_reasoning_effort="{effort.value}"' in arguments
    assert (
        'model_providers.aml_local.base_url="http://probe-model:8080/backend-api/codex"'
        in arguments
    )
    assert codex_learning_gateway_invocation_profile_canonical_bytes() == before
    assert 'model_reasoning_effort="medium"' in build_codex_learning_gateway_global_arguments(
        "probe-model", LearningWorkPhase.DIAGNOSTIC,
    )


def test_codex_probe_effort_must_be_explicit_typed_and_alias_safe() -> None:
    with pytest.raises(ValueError, match="LearningPhaseEffort"):
        build_codex_probe_gateway_global_arguments("model", "low")
    with pytest.raises(ValueError, match="DNS"):
        build_codex_probe_gateway_global_arguments("model/path", LearningPhaseEffort.LOW)
