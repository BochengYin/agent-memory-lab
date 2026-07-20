from __future__ import annotations

import hashlib
import json
import os
import shlex
import stat
from pathlib import Path

import pytest

from agent_memory_lab.execution.hook_dispatch_relay import (
    HARNESS_HOOK_RELAY_IMPLEMENTATION_ID,
    HARNESS_HOOK_RELAY_IMPLEMENTATION_VERSION,
    HARNESS_HOOK_RELAY_PROFILE_CONTENT_SHA256,
    HookDispatchRelay,
    HookDispatchRelayError,
    HookDispatchTransportRetryError,
    export_sanitized_hook_dispatch_evidence,
)
from agent_memory_lab.models.hook_dispatch import (
    HookDispatchRequest,
    HookEffectPolicy,
    HookHandlerDescriptor,
    resolve_hook_dispatch_policy,
)


def _handler_descriptor(
    handler: Path,
    *,
    allowed_exit_codes: tuple[int, ...] = (0,),
) -> HookHandlerDescriptor:
    return HookHandlerDescriptor(
        provider_id="claude-code",
        contribution_id="self-improvement-hooks",
        hook_id="pre-flight",
        native_event="SessionStart",
        handler_path=handler,
        handler_content_sha256=hashlib.sha256(handler.read_bytes()).hexdigest(),
        effect_policy=HookEffectPolicy.CONTEXT_ONLY_READ_ONLY,
        dispatch_policy=resolve_hook_dispatch_policy(
            provider_id="claude-code",
            native_hook_contract_version="claude-code-2.1.185-hooks",
            effect_policy=HookEffectPolicy.CONTEXT_ONLY_READ_ONLY,
            provider_native_event_id_available=False,
        ),
        timeout_seconds=2.0,
        termination_timeout_seconds=1.0,
        input_limit_bytes=4_096,
        output_limit_bytes=4_096,
        allowed_exit_codes=allowed_exit_codes,
    )


def _request(
    *,
    transport_dispatch_id: str | None = None,
    source: str = "startup",
) -> HookDispatchRequest:
    return HookDispatchRequest(
        provider_id="claude-code",
        contribution_id="self-improvement-hooks",
        hook_id="pre-flight",
        coding_task_id="task-1",
        provider_session_id="session-1",
        native_event="SessionStart",
        provider_native_event_id=None,
        provider_payload=(
            b'{"hook_event_name":"SessionStart","session_id":"session-1",'
            + f'"source":"{source}"}}'.encode()
        ),
        transport_dispatch_id=transport_dispatch_id,
    )


def test_claim_is_durable_before_handler_and_same_dispatch_retry_is_cached(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace = tmp_path / "candidate-workspace"
    workspace.mkdir()
    harness_root = tmp_path / "harness-only"
    harness_root.mkdir(mode=0o700)
    ledger_path = harness_root / "hook-dispatch.jsonl"
    fsync_marker = workspace / "claim-fsynced"
    fsynced_file_types: list[int] = []
    real_fsync = os.fsync

    def record_fsync(file_descriptor: int) -> None:
        file_type = stat.S_IFMT(os.fstat(file_descriptor).st_mode)
        fsynced_file_types.append(file_type)
        real_fsync(file_descriptor)
        if file_type == stat.S_IFREG:
            fsync_marker.write_text("durable", encoding="utf-8")

    monkeypatch.setattr(os, "fsync", record_fsync)
    counter_path = workspace / "handler-count"
    handler = harness_root / "pre-flight.sh"
    handler.write_text(
        "#!/bin/sh\n"
        "set -eu\n"
        f'test "$(cat {shlex.quote(str(fsync_marker))})" = durable\n'
        f"count=$(cat {shlex.quote(str(counter_path))} 2>/dev/null || printf 0)\n"
        f"printf '%s' $((count + 1)) > {shlex.quote(str(counter_path))}\n"
        "cat >/dev/null\n"
        "printf 'readonly-context'\n",
        encoding="utf-8",
    )
    handler.chmod(0o500)
    relay = HookDispatchRelay(
        ledger_path=ledger_path,
        workspace_root=workspace,
        candidate_visible_roots=(workspace,),
        handlers=(_handler_descriptor(handler),),
    )

    first = relay.dispatch(_request())
    bytes_after_first_dispatch = ledger_path.read_bytes()
    retry = relay.dispatch(_request(transport_dispatch_id=first.hook_dispatch_id))

    assert first.dispatch_sequence == 1
    assert first.stdout == b"readonly-context"
    assert first.stderr == b""
    assert first.handler_exit_code == 0
    assert first.transport_retry_replayed is False
    assert retry.hook_dispatch_id == first.hook_dispatch_id
    assert retry.dispatch_sequence == 1
    assert retry.stdout == first.stdout
    assert retry.stderr == first.stderr
    assert retry.handler_exit_code == first.handler_exit_code
    assert retry.transport_retry_replayed is True
    assert counter_path.read_text(encoding="utf-8") == "1"
    assert ledger_path.read_bytes() == bytes_after_first_dispatch
    events = [json.loads(line) for line in ledger_path.read_text(encoding="utf-8").splitlines()]
    assert [event["event_type"] for event in events] == [
        "HookDispatchClaimed",
        "HookDispatchCompleted",
    ]
    assert events[0]["payload"]["hook_dispatch_id"] == first.hook_dispatch_id
    assert events[0]["payload"]["dispatch_sequence"] == 1
    assert events[0]["payload"]["coding_task_id"] == "task-1"
    assert events[0]["payload"]["provider_session_id"] == "session-1"
    assert events[0]["payload"]["native_event"] == "SessionStart"
    assert events[0]["payload"]["provider_payload_key_set"] == [
        "hook_event_name",
        "session_id",
        "source",
    ]
    first_regular_fsync = fsynced_file_types.index(stat.S_IFREG)
    assert stat.S_IFDIR in fsynced_file_types[first_regular_fsync + 1 :]


def test_identical_payload_real_dispatches_receive_distinct_nonreusable_ids(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "candidate-workspace"
    workspace.mkdir()
    harness_root = tmp_path / "harness-only"
    harness_root.mkdir(mode=0o700)
    counter_path = workspace / "handler-count"
    handler = harness_root / "pre-flight.sh"
    handler.write_text(
        "#!/bin/sh\n"
        "set -eu\n"
        f"count=$(cat {shlex.quote(str(counter_path))} 2>/dev/null || printf 0)\n"
        f"printf '%s' $((count + 1)) > {shlex.quote(str(counter_path))}\n"
        "cat >/dev/null\n"
        "printf 'same-context'\n",
        encoding="utf-8",
    )
    handler.chmod(0o500)
    ledger_path = harness_root / "hook-dispatch.jsonl"
    relay = HookDispatchRelay(
        ledger_path=ledger_path,
        workspace_root=workspace,
        candidate_visible_roots=(workspace,),
        handlers=(_handler_descriptor(handler),),
    )

    first = relay.dispatch(_request())
    second = relay.dispatch(_request())

    assert first.hook_dispatch_id != second.hook_dispatch_id
    assert (first.dispatch_sequence, second.dispatch_sequence) == (1, 2)
    assert first.stdout == second.stdout == b"same-context"
    assert counter_path.read_text(encoding="utf-8") == "2"
    events = [json.loads(line) for line in ledger_path.read_text(encoding="utf-8").splitlines()]
    assert [event["event_type"] for event in events] == [
        "HookDispatchClaimed",
        "HookDispatchCompleted",
        "HookDispatchClaimed",
        "HookDispatchCompleted",
    ]
    assert (
        events[0]["payload"]["provider_payload_sha256"]
        == events[2]["payload"]["provider_payload_sha256"]
    )

    exported = export_sanitized_hook_dispatch_evidence(
        ledger_path=ledger_path,
        coding_task_id="task-1",
    )
    assert exported == {
        "schema_version": "agent-memory-lab.hook-dispatch-sanitized-evidence/v1",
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
                "hook_dispatch_id": first.hook_dispatch_id,
                "provider_id": "claude-code",
                "contribution_id": "self-improvement-hooks",
                "hook_id": "pre-flight",
                "native_event": "SessionStart",
                "provider_native_event_id_present": False,
                "provider_payload_key_set": [
                    "hook_event_name",
                    "session_id",
                    "source",
                ],
                "handler_exit_code": 0,
                "terminal_status": "completed",
            },
            {
                "dispatch_sequence": 2,
                "hook_dispatch_id": second.hook_dispatch_id,
                "provider_id": "claude-code",
                "contribution_id": "self-improvement-hooks",
                "hook_id": "pre-flight",
                "native_event": "SessionStart",
                "provider_native_event_id_present": False,
                "provider_payload_key_set": [
                    "hook_event_name",
                    "session_id",
                    "source",
                ],
                "handler_exit_code": 0,
                "terminal_status": "completed",
            },
        ],
    }
    assert "provider_payload_sha256" not in json.dumps(exported)
    assert "stdout" not in json.dumps(exported)
    assert "stderr" not in json.dumps(exported)


def test_same_dispatch_id_cannot_be_reused_for_different_payload(tmp_path: Path) -> None:
    workspace = tmp_path / "candidate-workspace"
    workspace.mkdir()
    harness_root = tmp_path / "harness-only"
    harness_root.mkdir(mode=0o700)
    handler = harness_root / "pre-flight.sh"
    handler.write_text("#!/bin/sh\ncat >/dev/null\nprintf context\n", encoding="utf-8")
    handler.chmod(0o500)
    ledger_path = harness_root / "hook-dispatch.jsonl"
    relay = HookDispatchRelay(
        ledger_path=ledger_path,
        workspace_root=workspace,
        candidate_visible_roots=(workspace,),
        handlers=(_handler_descriptor(handler),),
    )
    first = relay.dispatch(_request())
    bytes_before_rejected_retry = ledger_path.read_bytes()

    with pytest.raises(HookDispatchTransportRetryError, match="different hook input"):
        relay.dispatch(
            _request(
                transport_dispatch_id=first.hook_dispatch_id,
                source="resume",
            )
        )

    assert ledger_path.read_bytes() == bytes_before_rejected_retry


def test_ledger_append_retries_short_writes_before_running_handler(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace = tmp_path / "candidate-workspace"
    workspace.mkdir()
    harness_root = tmp_path / "harness-only"
    harness_root.mkdir(mode=0o700)
    handler = harness_root / "pre-flight.sh"
    handler.write_text("#!/bin/sh\ncat >/dev/null\nprintf context\n", encoding="utf-8")
    handler.chmod(0o500)
    ledger_path = harness_root / "hook-dispatch.jsonl"
    real_write = os.write

    def short_write(file_descriptor: int, content: bytes) -> int:
        shortened = content[: max(1, len(content) // 2)]
        return real_write(file_descriptor, shortened)

    monkeypatch.setattr(os, "write", short_write)
    relay = HookDispatchRelay(
        ledger_path=ledger_path,
        workspace_root=workspace,
        candidate_visible_roots=(workspace,),
        handlers=(_handler_descriptor(handler),),
    )

    first = relay.dispatch(_request())
    recovered_relay = HookDispatchRelay(
        ledger_path=ledger_path,
        workspace_root=workspace,
        candidate_visible_roots=(workspace,),
        handlers=(_handler_descriptor(handler),),
    )

    retry = recovered_relay.dispatch(_request(transport_dispatch_id=first.hook_dispatch_id))
    assert retry.stdout == b"context"
    assert retry.transport_retry_replayed is True


def test_ledger_replay_rejects_boolean_event_sequence(tmp_path: Path) -> None:
    workspace = tmp_path / "candidate-workspace"
    workspace.mkdir()
    harness_root = tmp_path / "harness-only"
    harness_root.mkdir(mode=0o700)
    handler = harness_root / "pre-flight.sh"
    handler.write_text("#!/bin/sh\ncat >/dev/null\nprintf context\n", encoding="utf-8")
    handler.chmod(0o500)
    ledger_path = harness_root / "hook-dispatch.jsonl"
    relay = HookDispatchRelay(
        ledger_path=ledger_path,
        workspace_root=workspace,
        candidate_visible_roots=(workspace,),
        handlers=(_handler_descriptor(handler),),
    )
    relay.dispatch(_request())
    events = [json.loads(line) for line in ledger_path.read_text(encoding="utf-8").splitlines()]
    events[0]["event_sequence"] = True
    ledger_path.write_text(
        "".join(
            json.dumps(event, sort_keys=True, separators=(",", ":")) + "\n" for event in events
        ),
        encoding="utf-8",
    )
    ledger_path.chmod(0o600)

    with pytest.raises(HookDispatchRelayError, match="ledger sequence is invalid"):
        HookDispatchRelay(
            ledger_path=ledger_path,
            workspace_root=workspace,
            candidate_visible_roots=(workspace,),
            handlers=(_handler_descriptor(handler),),
        )


def test_failed_dispatch_is_terminal_and_never_reexecuted_by_transport_retry(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "candidate-workspace"
    workspace.mkdir()
    harness_root = tmp_path / "harness-only"
    harness_root.mkdir(mode=0o700)
    handler = harness_root / "pre-flight.sh"
    handler.write_text("#!/bin/sh\ncat >/dev/null\nexit 9\n", encoding="utf-8")
    handler.chmod(0o500)
    ledger_path = harness_root / "hook-dispatch.jsonl"
    relay = HookDispatchRelay(
        ledger_path=ledger_path,
        workspace_root=workspace,
        candidate_visible_roots=(workspace,),
        handlers=(_handler_descriptor(handler),),
    )

    with pytest.raises(HookDispatchRelayError, match="handler failed"):
        relay.dispatch(_request())

    events = [json.loads(line) for line in ledger_path.read_text(encoding="utf-8").splitlines()]
    assert [event["event_type"] for event in events] == [
        "HookDispatchClaimed",
        "HookDispatchFailed",
    ]
    assert events[1]["payload"]["reason"] == "handler_failed"
    claim = events[0]
    hook_dispatch_id = claim["payload"]["hook_dispatch_id"]
    bytes_before_retry = ledger_path.read_bytes()
    recovered_relay = HookDispatchRelay(
        ledger_path=ledger_path,
        workspace_root=workspace,
        candidate_visible_roots=(workspace,),
        handlers=(_handler_descriptor(handler),),
    )
    with pytest.raises(HookDispatchRelayError, match="previously failed"):
        recovered_relay.dispatch(_request(transport_dispatch_id=hook_dispatch_id))

    assert ledger_path.read_bytes() == bytes_before_retry


def test_admitted_stop_exit_two_and_stderr_are_completed_and_retryable(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "candidate-workspace"
    workspace.mkdir()
    harness_root = tmp_path / "harness-only"
    harness_root.mkdir(mode=0o700)
    handler = harness_root / "pre-flight.sh"
    handler.write_text(
        "#!/bin/sh\ncat >/dev/null\nprintf block-once >&2\nexit 2\n",
        encoding="utf-8",
    )
    handler.chmod(0o500)
    ledger_path = harness_root / "hook-dispatch.jsonl"
    relay = HookDispatchRelay(
        ledger_path=ledger_path,
        workspace_root=workspace,
        candidate_visible_roots=(workspace,),
        handlers=(_handler_descriptor(handler, allowed_exit_codes=(0, 2)),),
    )

    first = relay.dispatch(_request())
    retry = relay.dispatch(_request(transport_dispatch_id=first.hook_dispatch_id))

    assert first.stdout == b""
    assert first.stderr == b"block-once"
    assert first.handler_exit_code == 2
    assert retry.stdout == first.stdout
    assert retry.stderr == first.stderr
    assert retry.handler_exit_code == first.handler_exit_code
    assert retry.transport_retry_replayed is True
    events = [json.loads(line) for line in ledger_path.read_text(encoding="utf-8").splitlines()]
    assert [event["event_type"] for event in events] == [
        "HookDispatchClaimed",
        "HookDispatchCompleted",
    ]
    assert events[1]["payload"]["handler_exit_code"] == 2


def test_ledger_parent_symlink_into_candidate_root_is_rejected(tmp_path: Path) -> None:
    workspace = tmp_path / "candidate-workspace"
    workspace.mkdir()
    harness_alias = tmp_path / "harness-alias"
    harness_alias.symlink_to(workspace, target_is_directory=True)
    handler_root = tmp_path / "real-harness"
    handler_root.mkdir(mode=0o700)
    handler = handler_root / "pre-flight.sh"
    handler.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    handler.chmod(0o500)

    with pytest.raises(ValueError, match="candidate-inaccessible"):
        HookDispatchRelay(
            ledger_path=harness_alias / "hook-dispatch.jsonl",
            workspace_root=workspace,
            candidate_visible_roots=(workspace,),
            handlers=(_handler_descriptor(handler),),
        )


def test_relay_profile_pins_candidate_network_model_and_wire_boundaries() -> None:
    assert HARNESS_HOOK_RELAY_IMPLEMENTATION_ID == ("agent-memory-lab-hook-dispatch-relay")
    assert HARNESS_HOOK_RELAY_IMPLEMENTATION_VERSION == "1"
    assert HARNESS_HOOK_RELAY_PROFILE_CONTENT_SHA256 == (
        "3f55cf987d62106bf157a16c111aaec14dd308c4b42adfb0047eaf7a3b657d5b"
    )


@pytest.mark.parametrize(
    "invalid_payload, expected_message",
    (
        (b'{"session_id":"session-1","session_id":"session-1"}', "strict JSON"),
        (b"[]", "JSON object"),
        (
            b'{"hook_event_name":"SessionStart","session_id":"other-session"}',
            "session identity",
        ),
        (
            b'{"hook_event_name":"Stop","session_id":"session-1"}',
            "event identity",
        ),
    ),
)
def test_invalid_provider_wire_is_rejected_before_a_dispatch_claim(
    tmp_path: Path,
    invalid_payload: bytes,
    expected_message: str,
) -> None:
    workspace = tmp_path / "candidate-workspace"
    workspace.mkdir()
    harness_root = tmp_path / "harness-only"
    harness_root.mkdir(mode=0o700)
    handler = harness_root / "pre-flight.sh"
    handler.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    handler.chmod(0o500)
    ledger_path = harness_root / "hook-dispatch.jsonl"
    relay = HookDispatchRelay(
        ledger_path=ledger_path,
        workspace_root=workspace,
        candidate_visible_roots=(workspace,),
        handlers=(_handler_descriptor(handler),),
    )
    request = _request()
    invalid_request = HookDispatchRequest(
        provider_id=request.provider_id,
        contribution_id=request.contribution_id,
        hook_id=request.hook_id,
        coding_task_id=request.coding_task_id,
        provider_session_id=request.provider_session_id,
        native_event=request.native_event,
        provider_native_event_id=request.provider_native_event_id,
        provider_payload=invalid_payload,
    )

    with pytest.raises(HookDispatchRelayError, match=expected_message):
        relay.dispatch(invalid_request)

    assert not ledger_path.exists()
