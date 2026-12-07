"""Versioned Codex gateway profile for evaluation-driven learning.

The existing v1/high profile remains untouched.  This v2 preimage is not production
admission by itself; each phase still requires fresh live evidence and a new runtime
lock before provider-backed execution.
"""

from __future__ import annotations

import hashlib
import json
import re

from agent_memory_lab.models.learning_protocol import LearningPhaseEffort
from agent_memory_lab.models.learning_runtime import LearningWorkPhase

_MODEL_ID = "gpt-5.6-sol"
_PROVIDER = "aml_local"
_ALIAS_PATTERN = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z")
_ALIAS_TEMPLATE = "{model_gateway_alias}"
_EFFORT_BY_PHASE = {
    LearningWorkPhase.DIAGNOSTIC: LearningPhaseEffort.MEDIUM,
    LearningWorkPhase.CAPTURE: LearningPhaseEffort.LOW,
}
_COMMON_ARGUMENT_TEMPLATE = (
    "--disable",
    "plugins",
    "--disable",
    "remote_plugin",
    "--disable",
    "apps",
    "--config",
    f'model_provider="{_PROVIDER}"',
    "--config",
    'model_providers.aml_local.name="AML Local"',
    "--config",
    (
        'model_providers.aml_local.base_url="'
        f"http://{_ALIAS_TEMPLATE}:8080/backend-api/codex"
        '"'
    ),
    "--config",
    'model_providers.aml_local.wire_api="responses"',
    "--config",
    "model_providers.aml_local.requires_openai_auth=true",
    "--config",
    "model_providers.aml_local.supports_websockets=false",
)
_CANONICAL_BYTES = json.dumps(
    {
        "common_argument_template": list(_COMMON_ARGUMENT_TEMPLATE),
        "effort_by_phase": {
            phase.value: effort.value for phase, effort in _EFFORT_BY_PHASE.items()
        },
        "model_argument": ["--model", _MODEL_ID],
        "reported_model_provider": _PROVIDER,
        "schema_version": "agent-memory-lab.codex-learning-gateway-profile/v1",
    },
    allow_nan=False,
    ensure_ascii=True,
    separators=(",", ":"),
    sort_keys=True,
).encode("utf-8")
CODEX_LEARNING_GATEWAY_INVOCATION_PROFILE_CONTENT_SHA256 = hashlib.sha256(
    _CANONICAL_BYTES
).hexdigest()


def build_codex_learning_gateway_global_arguments(
    model_gateway_alias: str,
    phase: LearningWorkPhase,
) -> tuple[str, ...]:
    if (
        type(model_gateway_alias) is not str
        or _ALIAS_PATTERN.fullmatch(model_gateway_alias) is None
    ):
        raise ValueError("model gateway alias must be one safe lowercase DNS label")
    if type(phase) is not LearningWorkPhase:
        raise ValueError("phase must be a LearningWorkPhase")
    common = tuple(
        argument.replace(_ALIAS_TEMPLATE, model_gateway_alias)
        for argument in _COMMON_ARGUMENT_TEMPLATE
    )
    return (
        *common,
        "--config",
        f'model_reasoning_effort="{_EFFORT_BY_PHASE[phase].value}"',
    )


def codex_learning_gateway_invocation_profile_canonical_bytes() -> bytes:
    return _CANONICAL_BYTES


def build_codex_probe_gateway_global_arguments(
    model_gateway_alias: str,
    effort: LearningPhaseEffort,
) -> tuple[str, ...]:
    """Opt into a probe effort without modifying the sealed learning profile."""
    if type(effort) is not LearningPhaseEffort:
        raise ValueError("effort must be a LearningPhaseEffort")
    arguments = build_codex_learning_gateway_global_arguments(
        model_gateway_alias,
        LearningWorkPhase.CAPTURE
        if effort is LearningPhaseEffort.LOW
        else LearningWorkPhase.DIAGNOSTIC,
    )

    return (*arguments[:-1], f'model_reasoning_effort="{effort.value}"')
