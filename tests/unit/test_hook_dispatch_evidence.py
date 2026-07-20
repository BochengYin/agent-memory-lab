from __future__ import annotations

import hashlib
import json

import pytest

from agent_memory_lab.execution.hook_dispatch_evidence import (
    HOOK_DISPATCH_SANITIZED_EVIDENCE_SCHEMA_VERSION,
    parse_sanitized_hook_dispatch_evidence,
)
from agent_memory_lab.execution.hook_dispatch_relay import (
    HARNESS_HOOK_RELAY_IMPLEMENTATION_ID,
    HARNESS_HOOK_RELAY_IMPLEMENTATION_VERSION,
    HARNESS_HOOK_RELAY_PROFILE_CONTENT_SHA256,
)


def _payload() -> dict[str, object]:
    return {
        "schema_version": HOOK_DISPATCH_SANITIZED_EVIDENCE_SCHEMA_VERSION,
        "relay": {
            "implementation_id": HARNESS_HOOK_RELAY_IMPLEMENTATION_ID,
            "implementation_version": HARNESS_HOOK_RELAY_IMPLEMENTATION_VERSION,
            "profile_sha256": HARNESS_HOOK_RELAY_PROFILE_CONTENT_SHA256,
        },
        "coding_task_identity_sha256": hashlib.sha256(b"task-1").hexdigest(),
        "dispatch_count": 2,
        "unique_hook_dispatch_id_count": 2,
        "dispatch_sequences_contiguous": True,
        "completed_dispatch_count": 2,
        "failed_dispatch_count": 0,
        "dispatches": [
            {
                "dispatch_sequence": 1,
                "hook_dispatch_id": "dispatch-1",
                "provider_id": "claude-code",
                "contribution_id": "self-improvement-loop-hooks",
                "hook_id": "self-improvement-pre-flight",
                "native_event": "SessionStart",
                "provider_native_event_id_present": False,
                "provider_payload_key_set": ["hook_event_name", "session_id"],
                "handler_exit_code": 0,
                "terminal_status": "completed",
            },
            {
                "dispatch_sequence": 2,
                "hook_dispatch_id": "dispatch-2",
                "provider_id": "claude-code",
                "contribution_id": "self-improvement-loop-hooks",
                "hook_id": "synthetic-stop-block-once",
                "native_event": "Stop",
                "provider_native_event_id_present": False,
                "provider_payload_key_set": ["hook_event_name", "session_id"],
                "handler_exit_code": 2,
                "terminal_status": "completed",
            },
        ],
    }


def _wire(payload: dict[str, object]) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()


def test_dispatch_only_export_parser_returns_no_payload_or_handler_output() -> None:
    observed = parse_sanitized_hook_dispatch_evidence(
        _wire(_payload()),
        expected_coding_task_id="task-1",
    )

    assert observed.dispatch_count == 2
    assert observed.unique_hook_dispatch_id_count == 2
    assert tuple(dispatch.handler_exit_code for dispatch in observed.dispatches) == (0, 2)
    assert tuple(dispatch.native_event for dispatch in observed.dispatches) == (
        "SessionStart",
        "Stop",
    )
    assert all(not hasattr(dispatch, "provider_payload") for dispatch in observed.dispatches)
    assert all(not hasattr(dispatch, "stdout") for dispatch in observed.dispatches)
    assert all(not hasattr(dispatch, "stderr") for dispatch in observed.dispatches)


@pytest.mark.parametrize(
    "mutation",
    ("raw", "count", "sequence", "duplicate_id", "task", "terminal"),
)
def test_dispatch_only_export_parser_rejects_noncanonical_or_sensitive_evidence(
    mutation: str,
) -> None:
    payload = _payload()
    dispatches = payload["dispatches"]
    assert isinstance(dispatches, list)
    if mutation == "raw":
        dispatches[0]["stdout_base64"] = "c2VjcmV0"
    elif mutation == "count":
        payload["completed_dispatch_count"] = 1
    elif mutation == "sequence":
        dispatches[1]["dispatch_sequence"] = 3
        payload["dispatch_sequences_contiguous"] = False
    elif mutation == "duplicate_id":
        dispatches[1]["hook_dispatch_id"] = "dispatch-1"
        payload["unique_hook_dispatch_id_count"] = 1
    elif mutation == "task":
        payload["coding_task_identity_sha256"] = "0" * 64
    else:
        dispatches[1]["terminal_status"] = "failed"

    with pytest.raises(ValueError, match="sanitized hook dispatch evidence"):
        parse_sanitized_hook_dispatch_evidence(
            _wire(payload),
            expected_coding_task_id="task-1",
        )


def test_dispatch_only_export_parser_rejects_duplicate_json_keys() -> None:
    with pytest.raises(ValueError, match="sanitized hook dispatch evidence"):
        parse_sanitized_hook_dispatch_evidence(
            b'{"schema_version":"x","schema_version":"x"}',
            expected_coding_task_id="task-1",
        )
