"""Finite source-only writeback strategies; existing capture builders stay intact."""
from __future__ import annotations

import hashlib
import json

from agent_memory_lab.experiment_orchestrator.memory_probe_memory import SourceOutcome
from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import (
    CAPTURE_SCHEMA_V2, MEMORY_SCHEMA_V2, build_transferable_capture_prompt,
)


CAPTURE_STRATEGY_ID = "transferable-derived-laws-v3"
STRATEGY_SCHEMA = "rsi-memory-v1.capture-strategy/v1"
_CAPTURE_FORMATS = ("original-card-v1", "transferable-lesson-v2")
_MAX_CAPTURE_PROMPT_BYTES = 16000
DERIVED_LAWS_PROTOCOL = (
    "\n\nSource writeback strategy: transferable-derived-laws-v3\n"
    "Use only the current source's public request, successful code, recorded public checks, "
    "and the released fact that both source check groups passed. Do not inspect or anticipate "
    "a target task, private evaluation material, reference answers, or future failure reports.\n"
    "Within the existing invariant field, separate 'Observed:' from 'Inferred (domain/conditions):'. "
    "Observed records what this source actually demonstrated, including its limited input domain. "
    "For Inferred, state at most one or two useful consequences justified by the public contract "
    "or successful code. Consider composition, an inverse only where defined, roundtrip, or "
    "cancellation laws when applicable; do not force every category. State each consequence's "
    "domain, assumptions, order constraints and failure conditions. A derived law is a hypothesis "
    "under those conditions: it is not an observed test result and does not establish that all "
    "consumers currently implement it. If a useful law cannot be justified, explicitly say it is "
    "not established rather than guessing a rule or inventing reversibility.\n"
    "Use affected_surfaces to identify consumers or calling layers supported by the public source, "
    "with a brief reason the invariant could matter there. Distinguish an effect already observed "
    "from a consequence a consumer might need to support; do not invent consumer names or prescribe "
    "a repair for an unseen task. In verification_contexts, describe concrete ways to check or "
    "falsify the proposed consequences: meaningful composed, nested, caller, default-argument or "
    "boundary contexts. Give a concise public-contract reason for the expected behavior, and "
    "label each context observed or not yet verified. Never mark an unexecuted check as observed.\n"
    "Keep all content in the existing fields and their unchanged byte and item limits; add no "
    "schema keys. Put exclusions and preservation obligations in do_not_apply_when and preserve. "
    "Prefer a short, bounded, conditional lesson to a list of patch steps. This capture is for "
    "recording source evidence, not running new experiments: obey the original read-only and "
    "output-file-only restrictions. Source success alone does not prove transfer or consumer correctness."
)


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def validate_capture_strategy(value, *, capture_format) -> str | None:
    """None preserves the original path; the sole opt-in requires v2 capture."""
    if type(capture_format) is not str or capture_format not in _CAPTURE_FORMATS:
        raise ValueError("unknown capture format for source writeback strategy")
    if value is None:
        return None
    if (type(value) is not str or value != CAPTURE_STRATEGY_ID
            or capture_format != "transferable-lesson-v2"):
        raise ValueError("one exact default-v2 source writeback strategy required")
    return value


def capture_strategy_descriptor(value) -> dict:
    """Return a fresh descriptor; sha256 excludes its own hash field."""
    if validate_capture_strategy(value, capture_format="transferable-lesson-v2") is None:
        raise ValueError("an explicit capture strategy is required for a descriptor")
    definition = {
        "schema": STRATEGY_SCHEMA,
        "strategy_id": CAPTURE_STRATEGY_ID,
        "capture_format": "transferable-lesson-v2",
        "capture_schema": CAPTURE_SCHEMA_V2,
        "card_schema": MEMORY_SCHEMA_V2,
        "base_prompt_builder": "build_transferable_capture_prompt",
        "prompt_composition": "unchanged_default_v2_prompt+fixed_strategy_protocol",
        "protocol": DERIVED_LAWS_PROTOCOL,
        "protocol_sha256": _sha(DERIVED_LAWS_PROTOCOL),
        "protocol_bytes": len(DERIVED_LAWS_PROTOCOL.encode("utf-8")),
        "observation_scope": "source_public_request_successful_code_recorded_public_checks_and_pass_flags_only",
        "reader_schema_changed": False,
    }
    raw = json.dumps(definition, ensure_ascii=False, sort_keys=True,
                     separators=(",", ":"), allow_nan=False)
    return {**definition, "sha256": _sha(raw)}


def build_derived_laws_capture_prompt(*, output_path: str, source_outcome: SourceOutcome) -> str:
    """Append the fixed protocol after the unchanged v2 builder validates inputs."""
    prompt = build_transferable_capture_prompt(output_path=output_path, source_outcome=source_outcome)
    result = prompt + DERIVED_LAWS_PROTOCOL
    if len(result.encode("utf-8")) > _MAX_CAPTURE_PROMPT_BYTES:
        raise ValueError("source capture strategy prompt exceeds the existing request bound")
    return result
