import hashlib

import pytest

from agent_memory_lab.implementations.agents.claude_code.learning_declared_gateway import (
    CLAUDE_LEARNING_GATEWAY_INVOCATION_PROFILE_CONTENT_SHA256,
    build_claude_learning_effort_arguments,
    claude_learning_gateway_invocation_profile_canonical_bytes,
    validate_claude_learning_process_arguments,
)
from agent_memory_lab.models.learning_runtime import LearningWorkPhase


def test_claude_learning_gateway_uses_medium_for_diagnostic_and_low_for_capture() -> None:
    assert build_claude_learning_effort_arguments(LearningWorkPhase.DIAGNOSTIC) == (
        "--effort",
        "medium",
    )
    assert build_claude_learning_effort_arguments(LearningWorkPhase.CAPTURE) == (
        "--effort",
        "low",
    )


def test_claude_learning_gateway_rejects_later_effort_overrides() -> None:
    validate_claude_learning_process_arguments(("/usr/local/bin/claude", "--print", "--", "x"))

    with pytest.raises(ValueError, match="effort override"):
        validate_claude_learning_process_arguments(
            ("/usr/local/bin/claude", "--effort", "high", "--", "x")
        )
    with pytest.raises(ValueError, match="effort override"):
        validate_claude_learning_process_arguments(
            ("/usr/local/bin/claude", "--effort=high", "--", "x")
        )


def test_claude_learning_gateway_profile_hash_binds_both_phase_templates() -> None:
    canonical = claude_learning_gateway_invocation_profile_canonical_bytes()

    assert hashlib.sha256(canonical).hexdigest() == (
        CLAUDE_LEARNING_GATEWAY_INVOCATION_PROFILE_CONTENT_SHA256
    )
    assert b'"diagnostic":"medium"' in canonical
    assert b'"capture":"low"' in canonical
