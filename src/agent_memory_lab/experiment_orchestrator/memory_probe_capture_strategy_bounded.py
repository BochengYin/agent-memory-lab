"""An explicit bounded writer protocol; no host repair or capture retry."""
from __future__ import annotations

import hashlib
import json

from agent_memory_lab.experiment_orchestrator import memory_probe_capture_strategy as v3
from agent_memory_lab.experiment_orchestrator.memory_probe_memory import SourceOutcome
from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import (
    CAPTURE_SCHEMA_V2, MEMORY_SCHEMA_V2,
)


CAPTURE_STRATEGY_ID = "transferable-derived-laws-bounded-v4"
STRATEGY_SCHEMA = "rsi-memory-v1.capture-strategy/v1"
_MAX_CAPTURE_PROMPT_BYTES = 16000

# This standalone program is supplied to the writer. The host neither executes
# it on the writer's behalf nor edits a rejected card. Its concrete behavior is
# exercised independently in unit tests; model execution remains unobserved.
CAPTURE_VALIDATION_PROGRAM = (
    "import json, re\n"
    "\n"
    "def checked_capture_bytes(card):\n"
    "    text_limits = {'invariant': 768, 'trigger': 512, 'change_summary': 512, "
    "'preserve': 512, 'do_not_apply_when': 512}\n"
    "    list_limits = {'concepts': (1, 8, 48), 'affected_surfaces': (1, 6, 160), "
    "'verification_contexts': (2, 6, 200)}\n"
    "    if type(card) is not dict or set(card) != {'schema'} | set(text_limits) | set(list_limits):\n"
    "        raise ValueError('exact capture fields required')\n"
    "    if card['schema'] != 'memory-probe/transferable-capture/v2':\n"
    "        raise ValueError('capture schema differs')\n"
    "    def check_text(value, limit):\n"
    "        if type(value) is not str or not value.strip():\n"
    "            raise ValueError('nonempty text required')\n"
    "        if any(ord(char) < 32 and char not in '\\n\\t' for char in value):\n"
    "            raise ValueError('control character in text')\n"
    "        if len(value.encode('utf-8')) > limit:\n"
    "            raise ValueError('UTF-8 byte limit exceeded')\n"
    "    for key, limit in text_limits.items():\n"
    "        check_text(card[key], limit)\n"
    "    for key, (low, high, limit) in list_limits.items():\n"
    "        values = card[key]\n"
    "        if type(values) is not list or not low <= len(values) <= high:\n"
    "            raise ValueError('list item count differs')\n"
    "        for value in values:\n"
    "            check_text(value, limit)\n"
    "        if len(set(values)) != len(values):\n"
    "            raise ValueError('duplicate list item')\n"
    "    if any(re.fullmatch(r'[A-Za-z_][A-Za-z0-9_.]{0,47}', value) is None "
    "for value in card['concepts']):\n"
    "        raise ValueError('concept identifier differs')\n"
    "    raw = json.dumps(card, ensure_ascii=False, sort_keys=True, "
    "separators=(',', ':'), allow_nan=False).encode('utf-8')\n"
    "    if len(raw) > 4500:\n"
    "        raise ValueError('capture JSON exceeds the 4500-byte serialization target')\n"
    "    return raw\n"
)

BOUNDED_CAPTURE_PROTOCOL = (
    "\n\nSource writeback strategy: transferable-derived-laws-bounded-v4\n"
    "Keep the preceding source-only evidence rules and every existing field, list and byte limit. "
    "Within this same read-only capture phase and its existing time/request budget, use a Python "
    "command to programmatically validate the lesson's JSON shape, every individual UTF-8 byte "
    "limit, list count and uniqueness, concept spelling and total encoded size before final output. "
    "Keep headroom under the existing 4500-byte writing target; this does not change the formal parser limits. "
    "Character counts do not establish UTF-8 byte counts. Do not validate only a printed summary.\n"
    "Use the following standalone validator on the actual in-memory card object:\n"
    "```python\n" + CAPTURE_VALIDATION_PROGRAM + "```\n"
    "Take the returned raw bytes as the exact output: write raw.decode('utf-8') in place using "
    "open(output_path, 'w', encoding='utf-8') at only the already declared capture path. Read that "
    "same allowed file back as UTF-8 bytes, require equality with raw, parse its JSON and call "
    "checked_capture_bytes again before finishing. Do not write a validator file or any other "
    "workspace file. Do not use atomic replacement or change directory permissions.\n"
    "If validation rejects wording, make it more concise without changing its evidence status, "
    "domain or conditions, then validate and rewrite only the same allowed capture file within "
    "this phase. Do not truncate content blindly, raise limits, add a new attempt, request more "
    "time or run new source experiments. Do not label unexecuted checks observed. If a valid "
    "bounded card cannot be justified, leave the permitted output absent or empty as before. "
    "This self-check establishes serialization compliance only; it does not establish a law's "
    "truth, consumer implementation, model application or transfer benefit."
)


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def capture_strategy_descriptor(value) -> dict:
    if type(value) is not str or value != CAPTURE_STRATEGY_ID:
        raise ValueError("one exact bounded-v4 capture strategy required")
    definition = {
        "schema": STRATEGY_SCHEMA,
        "strategy_id": CAPTURE_STRATEGY_ID,
        "capture_format": "transferable-lesson-v2",
        "capture_schema": CAPTURE_SCHEMA_V2,
        "card_schema": MEMORY_SCHEMA_V2,
        "base_prompt_builder": "build_derived_laws_capture_prompt",
        "prompt_composition": "unchanged_v3_prompt+fixed_bounded_validation_protocol",
        "protocol": BOUNDED_CAPTURE_PROTOCOL,
        "protocol_sha256": _sha(BOUNDED_CAPTURE_PROTOCOL),
        "protocol_bytes": len(BOUNDED_CAPTURE_PROTOCOL.encode("utf-8")),
        "observation_scope": "source_public_request_successful_code_recorded_public_checks_and_pass_flags_only",
        "reader_schema_changed": False,
    }
    raw = json.dumps(definition, ensure_ascii=False, sort_keys=True,
                     separators=(",", ":"), allow_nan=False)
    return {**definition, "sha256": _sha(raw)}


def build_bounded_derived_laws_capture_prompt(*, output_path: str, source_outcome: SourceOutcome) -> str:
    result = v3.build_derived_laws_capture_prompt(
        output_path=output_path, source_outcome=source_outcome) + BOUNDED_CAPTURE_PROTOCOL
    if len(result.encode("utf-8")) > _MAX_CAPTURE_PROMPT_BYTES:
        raise ValueError("bounded capture prompt exceeds the existing request bound")
    return result
