"""Strict parser for the hook sidecar's dispatch-only sanitized export."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

from agent_memory_lab.execution.hook_dispatch_relay import (
    HARNESS_HOOK_RELAY_IMPLEMENTATION_ID,
    HARNESS_HOOK_RELAY_IMPLEMENTATION_VERSION,
    HARNESS_HOOK_RELAY_PROFILE_CONTENT_SHA256,
    HOOK_DISPATCH_SANITIZED_EVIDENCE_SCHEMA_VERSION,
)
from agent_memory_lab.models.memory import validate_stable_identifier

_MAXIMUM_SANITIZED_EVIDENCE_BYTES = 512 * 1024
_TOP_LEVEL_FIELDS = frozenset(
    {
        "coding_task_identity_sha256",
        "completed_dispatch_count",
        "dispatch_count",
        "dispatch_sequences_contiguous",
        "dispatches",
        "failed_dispatch_count",
        "relay",
        "schema_version",
        "unique_hook_dispatch_id_count",
    }
)
_RELAY_FIELDS = frozenset(
    {"implementation_id", "implementation_version", "profile_sha256"}
)
_DISPATCH_FIELDS = frozenset(
    {
        "contribution_id",
        "dispatch_sequence",
        "handler_exit_code",
        "hook_dispatch_id",
        "hook_id",
        "native_event",
        "provider_id",
        "provider_native_event_id_present",
        "provider_payload_key_set",
        "terminal_status",
    }
)
_TERMINAL_STATUSES = frozenset({"claimed", "completed", "failed"})


@dataclass(frozen=True)
class SanitizedHookDispatchEntry:
    dispatch_sequence: int
    hook_dispatch_id: str
    provider_id: str
    contribution_id: str
    hook_id: str
    native_event: str
    provider_native_event_id_present: bool
    provider_payload_key_set: tuple[str, ...]
    handler_exit_code: int | None
    terminal_status: str


@dataclass(frozen=True)
class SanitizedHookDispatchEvidence:
    coding_task_identity_sha256: str
    dispatch_count: int
    unique_hook_dispatch_id_count: int
    dispatch_sequences_contiguous: bool
    completed_dispatch_count: int
    failed_dispatch_count: int
    dispatches: tuple[SanitizedHookDispatchEntry, ...]


def parse_sanitized_hook_dispatch_evidence(
    serialized: bytes,
    *,
    expected_coding_task_id: str,
) -> SanitizedHookDispatchEvidence:
    """Parse only the fixed metadata export; raw payload/output fields are forbidden."""

    try:
        validate_stable_identifier("expected_coding_task_id", expected_coding_task_id)
        if (
            type(serialized) is not bytes
            or not serialized
            or len(serialized) > _MAXIMUM_SANITIZED_EVIDENCE_BYTES
        ):
            raise ValueError
        value = json.loads(
            serialized,
            object_pairs_hook=_strict_object,
            parse_constant=_reject_json_constant,
        )
        if (
            type(value) is not dict
            or set(value) != _TOP_LEVEL_FIELDS
            or value["schema_version"]
            != HOOK_DISPATCH_SANITIZED_EVIDENCE_SCHEMA_VERSION
        ):
            raise ValueError
        relay = value["relay"]
        if type(relay) is not dict or set(relay) != _RELAY_FIELDS:
            raise ValueError
        if relay != {
            "implementation_id": HARNESS_HOOK_RELAY_IMPLEMENTATION_ID,
            "implementation_version": HARNESS_HOOK_RELAY_IMPLEMENTATION_VERSION,
            "profile_sha256": HARNESS_HOOK_RELAY_PROFILE_CONTENT_SHA256,
        }:
            raise ValueError
        expected_task_sha256 = hashlib.sha256(
            expected_coding_task_id.encode("utf-8")
        ).hexdigest()
        if value["coding_task_identity_sha256"] != expected_task_sha256:
            raise ValueError
        raw_dispatches = value["dispatches"]
        if type(raw_dispatches) is not list:
            raise ValueError
        dispatches = tuple(_parse_dispatch(raw) for raw in raw_dispatches)
        dispatch_count = _nonnegative_int(value["dispatch_count"])
        unique_count = _nonnegative_int(value["unique_hook_dispatch_id_count"])
        completed_count = _nonnegative_int(value["completed_dispatch_count"])
        failed_count = _nonnegative_int(value["failed_dispatch_count"])
        if type(value["dispatch_sequences_contiguous"]) is not bool:
            raise ValueError
        contiguous = tuple(item.dispatch_sequence for item in dispatches) == tuple(
            range(1, len(dispatches) + 1)
        )
        observed_unique_count = len({item.hook_dispatch_id for item in dispatches})
        observed_completed_count = sum(
            item.terminal_status == "completed" for item in dispatches
        )
        observed_failed_count = sum(item.terminal_status == "failed" for item in dispatches)
        if (
            dispatch_count != len(dispatches)
            or unique_count != observed_unique_count
            or value["dispatch_sequences_contiguous"] is not contiguous
            or completed_count != observed_completed_count
            or failed_count != observed_failed_count
            or unique_count != dispatch_count
            or contiguous is not True
        ):
            raise ValueError
    except (KeyError, TypeError, ValueError, OverflowError):
        raise ValueError("sanitized hook dispatch evidence is invalid") from None
    return SanitizedHookDispatchEvidence(
        coding_task_identity_sha256=expected_task_sha256,
        dispatch_count=dispatch_count,
        unique_hook_dispatch_id_count=unique_count,
        dispatch_sequences_contiguous=True,
        completed_dispatch_count=completed_count,
        failed_dispatch_count=failed_count,
        dispatches=dispatches,
    )


def _parse_dispatch(raw: object) -> SanitizedHookDispatchEntry:
    if type(raw) is not dict or set(raw) != _DISPATCH_FIELDS:
        raise ValueError
    dispatch_sequence = _positive_int(raw["dispatch_sequence"])
    for name in (
        "hook_dispatch_id",
        "provider_id",
        "contribution_id",
        "hook_id",
        "native_event",
    ):
        validate_stable_identifier(name, raw[name])
    native_event_id_present = raw["provider_native_event_id_present"]
    if type(native_event_id_present) is not bool:
        raise ValueError
    key_set = raw["provider_payload_key_set"]
    if (
        type(key_set) is not list
        or not key_set
        or any(type(key) is not str or not key or "\x00" in key for key in key_set)
        or key_set != sorted(set(key_set))
    ):
        raise ValueError
    terminal_status = raw["terminal_status"]
    if type(terminal_status) is not str or terminal_status not in _TERMINAL_STATUSES:
        raise ValueError
    handler_exit_code = raw["handler_exit_code"]
    if terminal_status == "completed":
        if (
            type(handler_exit_code) is not int
            or handler_exit_code < 0
            or handler_exit_code > 255
        ):
            raise ValueError
    elif handler_exit_code is not None:
        raise ValueError
    return SanitizedHookDispatchEntry(
        dispatch_sequence=dispatch_sequence,
        hook_dispatch_id=raw["hook_dispatch_id"],
        provider_id=raw["provider_id"],
        contribution_id=raw["contribution_id"],
        hook_id=raw["hook_id"],
        native_event=raw["native_event"],
        provider_native_event_id_present=native_event_id_present,
        provider_payload_key_set=tuple(key_set),
        handler_exit_code=handler_exit_code,
        terminal_status=terminal_status,
    )


def _positive_int(value: object) -> int:
    if type(value) is not int or value <= 0:
        raise ValueError
    return value


def _nonnegative_int(value: object) -> int:
    if type(value) is not int or value < 0:
        raise ValueError
    return value


def _strict_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if type(key) is not str or key in result:
            raise ValueError
        result[key] = value
    return result


def _reject_json_constant(_value: str) -> object:
    raise ValueError
