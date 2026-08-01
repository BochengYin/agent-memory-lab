import hashlib

from agent_memory_lab.implementations.agents.codex.learning_declared_gateway import (
    CODEX_LEARNING_GATEWAY_INVOCATION_PROFILE_CONTENT_SHA256,
    build_codex_learning_gateway_global_arguments,
    codex_learning_gateway_invocation_profile_canonical_bytes,
)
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
