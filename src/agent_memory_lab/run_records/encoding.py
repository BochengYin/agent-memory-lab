"""Canonical byte encoding for append-only RunRecord envelopes."""

from __future__ import annotations

import json
from dataclasses import is_dataclass
from datetime import datetime
from enum import Enum
from pathlib import PurePath
from typing import Any

from agent_memory_lab.models.run_record_canonical import persisted_dataclass_fields
from agent_memory_lab.models.run_records import RunRecordEnvelope


def encode_run_record_envelope(envelope: RunRecordEnvelope) -> bytes:
    """Return the exact single-line JSONL representation persisted by RunRecorder."""

    if type(envelope) is not RunRecordEnvelope:
        raise TypeError("envelope must be a RunRecordEnvelope")
    encoded = json.dumps(
        _envelope_json(envelope),
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return f"{encoded}\n".encode()


def _envelope_json(envelope: RunRecordEnvelope) -> dict[str, Any]:
    return {
        "schema_version": envelope.schema_version,
        "record_id": envelope.record_id,
        "sequence_number": envelope.sequence_number,
        "recorded_at_utc": envelope.recorded_at_utc.isoformat(),
        "task_position": envelope.task_position,
        "payload_type": envelope.payload_type,
        "payload": _json_value(envelope.payload),
    }


def _json_value(value: Any) -> Any:
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, PurePath):
        return str(value)
    if is_dataclass(value):
        return {
            field.name: _json_value(getattr(value, field.name))
            for field in persisted_dataclass_fields(value)
        }
    if isinstance(value, tuple):
        return [_json_value(item) for item in value]
    if isinstance(value, frozenset):
        return sorted(_json_value(item) for item in value)
    if isinstance(value, dict):
        return {str(key): _json_value(item) for key, item in value.items()}
    return value
