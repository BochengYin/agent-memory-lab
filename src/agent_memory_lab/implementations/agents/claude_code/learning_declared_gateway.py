"""Versioned Claude Code invocation profile for evaluation-driven learning."""

from __future__ import annotations

import hashlib
import json

from agent_memory_lab.models.learning_protocol import LearningPhaseEffort
from agent_memory_lab.models.learning_runtime import LearningWorkPhase

_EFFORT_BY_PHASE = {
    LearningWorkPhase.DIAGNOSTIC: LearningPhaseEffort.MEDIUM,
    LearningWorkPhase.CAPTURE: LearningPhaseEffort.LOW,
}
_CANONICAL_BYTES = json.dumps(
    {
        "effort_argument_template": ["--effort", "{phase_effort}"],
        "effort_by_phase": {
            phase.value: effort.value for phase, effort in _EFFORT_BY_PHASE.items()
        },
        "schema_version": "agent-memory-lab.claude-learning-gateway-profile/v1",
    },
    allow_nan=False,
    ensure_ascii=True,
    separators=(",", ":"),
    sort_keys=True,
).encode("utf-8")
CLAUDE_LEARNING_GATEWAY_INVOCATION_PROFILE_CONTENT_SHA256 = hashlib.sha256(
    _CANONICAL_BYTES
).hexdigest()


def build_claude_learning_effort_arguments(
    phase: LearningWorkPhase,
) -> tuple[str, ...]:
    if type(phase) is not LearningWorkPhase:
        raise ValueError("phase must be a LearningWorkPhase")
    return ("--effort", _EFFORT_BY_PHASE[phase].value)


def build_claude_probe_effort_arguments(effort: LearningPhaseEffort) -> tuple[str, ...]:
    """Explicit diagnostic override; leave learning-v1's frozen profile unchanged.

    This declares the CLI effort only. The pinned Claude CLI may emit identical
    provider thinking parameters for low and medium, so callers must retain the
    observed gateway parameters rather than infer a smaller reasoning budget.
    """
    if type(effort) is not LearningPhaseEffort:
        raise ValueError("probe effort must be a LearningPhaseEffort")
    return ("--effort", effort.value)


def validate_claude_learning_process_arguments(arguments: tuple[str, ...]) -> None:
    """Reject Agent-supplied options that could override the admitted effort."""

    if (
        type(arguments) is not tuple
        or not arguments
        or any(type(argument) is not str or not argument for argument in arguments)
    ):
        raise ValueError("Claude process arguments must be a non-empty string tuple")
    try:
        prompt_delimiter = arguments.index("--")
    except ValueError:
        prompt_delimiter = len(arguments)
    cli_arguments = arguments[1:prompt_delimiter]
    if any(
        argument == "--effort" or argument.startswith("--effort=")
        for argument in cli_arguments
    ):
        raise ValueError("Claude process arguments contain an effort override")


def claude_learning_gateway_invocation_profile_canonical_bytes() -> bytes:
    return _CANONICAL_BYTES
