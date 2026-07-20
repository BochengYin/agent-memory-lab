from __future__ import annotations

import hashlib
import json

from agent_memory_lab.execution.hook_dispatch_evidence import (
    SanitizedHookDispatchEntry,
    SanitizedHookDispatchEvidence,
)
from tools.feasibility_checks.container_execution_hook_init_only.live_runner import (
    HookImplementationStrategy,
    HookLiveProvider,
    expected_provider_hook_cadence,
)
from tools.feasibility_checks.container_execution_hook_init_only.production_topology import (
    CredentialFreeProductionHookProviderRuntime,
    ProductionHookDispatchAuditEvidence,
)
from tools.production_runtime_image.runtime.hook_dispatch_mediator_server import (
    DISPATCH_AUDIT_HANDLER_SHA256,
)

_HOOK_BY_EVENT = {
    "SessionStart": "synthetic-session-start-context",
    "UserPromptSubmit": "synthetic-user-prompt-context",
    "PostToolUse": "synthetic-post-tool-context",
    "Stop": "synthetic-stop-block-once",
    "SessionEnd": "synthetic-session-end-cadence",
}

_CLAUDE_CLI_RESUME_EVENT_ORDER = (
    "SessionStart",
    "UserPromptSubmit",
    "PostToolUse",
    "Stop",
    "Stop",
    "SessionEnd",
    "SessionStart",
    "UserPromptSubmit",
    "PostToolUse",
    "Stop",
    "SessionEnd",
)
_CLAUDE_LONG_LIVED_PROCESS_EVENT_ORDER = (
    "SessionStart",
    "UserPromptSubmit",
    "PostToolUse",
    "Stop",
    "Stop",
    "UserPromptSubmit",
    "PostToolUse",
    "Stop",
    "SessionEnd",
)


def _dispatches(
    strategy: HookImplementationStrategy,
    *,
    start_sequence: int,
) -> tuple[SanitizedHookDispatchEntry, ...]:
    event_order, _counts = expected_provider_hook_cadence(
        "claude",
        strategy.value,
    )
    blocked_stop_seen = False
    entries: list[SanitizedHookDispatchEntry] = []
    for offset, event in enumerate(event_order):
        exit_code = 0
        if event == "Stop" and not blocked_stop_seen:
            blocked_stop_seen = True
            exit_code = 2
        sequence = start_sequence + offset
        entries.append(
            SanitizedHookDispatchEntry(
                dispatch_sequence=sequence,
                hook_dispatch_id=f"hook-dispatch-{sequence}",
                provider_id="claude-code",
                contribution_id="agent-memory-lab-context-stop-probe",
                hook_id=_HOOK_BY_EVENT[event],
                native_event=event,
                provider_native_event_id_present=False,
                provider_payload_key_set=("hook_event_name", "session_id"),
                handler_exit_code=exit_code,
                terminal_status="completed",
            )
    )
    return tuple(entries)


def _dispatches_for_explicit_event_order(
    event_order: tuple[str, ...],
) -> tuple[SanitizedHookDispatchEntry, ...]:
    blocked_stop_seen = False
    entries: list[SanitizedHookDispatchEntry] = []
    for offset, event in enumerate(event_order):
        exit_code = 0
        if event == "Stop" and not blocked_stop_seen:
            blocked_stop_seen = True
            exit_code = 2
        sequence = offset + 1
        entries.append(
            SanitizedHookDispatchEntry(
                dispatch_sequence=sequence,
                hook_dispatch_id=f"independent-hook-dispatch-{sequence}",
                provider_id="claude-code",
                contribution_id="agent-memory-lab-context-stop-probe",
                hook_id=_HOOK_BY_EVENT[event],
                native_event=event,
                provider_native_event_id_present=False,
                provider_payload_key_set=("hook_event_name", "session_id"),
                handler_exit_code=exit_code,
                terminal_status="completed",
            )
        )
    return tuple(entries)


def _evidence(
    dispatches: tuple[SanitizedHookDispatchEntry, ...],
) -> SanitizedHookDispatchEvidence:
    return SanitizedHookDispatchEvidence(
        coding_task_identity_sha256=hashlib.sha256(b"h2-claude-hook-probe").hexdigest(),
        dispatch_count=len(dispatches),
        unique_hook_dispatch_id_count=len({entry.hook_dispatch_id for entry in dispatches}),
        dispatch_sequences_contiguous=True,
        completed_dispatch_count=len(dispatches),
        failed_dispatch_count=0,
        dispatches=dispatches,
    )


def _audit(
    strategy: HookImplementationStrategy,
) -> ProductionHookDispatchAuditEvidence:
    audit_without_hash = {
        "schema_version": "agent-memory-lab.h2-hook-dispatch-audit/v1",
        "provider": "claude",
        "provider_id": "claude-code",
        "native_hook_contract_version": "claude-code-2.1.185-hooks",
        "implementation_strategy": strategy.value,
        "coding_task_identity_sha256": hashlib.sha256(b"h2-claude-hook-probe").hexdigest(),
        "relay_profile_sha256": (
            "3f55cf987d62106bf157a16c111aaec14dd308c4b42adfb0047eaf7a3b657d5b"
        ),
        "audit_handler_sha256": DISPATCH_AUDIT_HANDLER_SHA256,
        "distinct_dispatch_count": 2,
        "unique_hook_dispatch_id_count": 2,
        "handler_execution_count": 2,
        "audit_ledger_sha256": "a" * 64,
        "execution_counter_sha256": "b" * 64,
        "same_dispatch_transport_retry_replayed": True,
        "identical_payload_dispatches_not_merged": True,
        "retry_left_append_only_ledger_unchanged": True,
        "provider_exactly_once_claimed": False,
        "raw_provider_payload_persisted": False,
        "provider_payload_base64_persisted": False,
        "private_audit_transient_state_destroyed": True,
        "sealed_audit_record_persisted": True,
    }
    canonical_sha256 = hashlib.sha256(
        json.dumps(
            audit_without_hash,
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()
    return ProductionHookDispatchAuditEvidence(
        provider="claude",
        provider_id="claude-code",
        native_hook_contract_version="claude-code-2.1.185-hooks",
        implementation_strategy=strategy.value,
        coding_task_identity_sha256=hashlib.sha256(b"h2-claude-hook-probe").hexdigest(),
        relay_profile_sha256=audit_without_hash["relay_profile_sha256"],
        audit_handler_sha256=DISPATCH_AUDIT_HANDLER_SHA256,
        distinct_dispatch_count=2,
        unique_hook_dispatch_id_count=2,
        handler_execution_count=2,
        audit_ledger_sha256="a" * 64,
        execution_counter_sha256="b" * 64,
        same_dispatch_transport_retry_replayed=True,
        identical_payload_dispatches_not_merged=True,
        retry_left_append_only_ledger_unchanged=True,
        provider_exactly_once_claimed=False,
        raw_provider_payload_persisted=False,
        provider_payload_base64_persisted=False,
        private_audit_transient_state_destroyed=True,
        sealed_audit_record_persisted=True,
        canonical_dispatch_audit_sha256=canonical_sha256,
    )


def test_claude_process_shapes_have_independent_native_lifecycle_cadence() -> None:
    runtime = CredentialFreeProductionHookProviderRuntime(
        provider=HookLiveProvider.CLAUDE,
        oauth_bootstrap=None,
    )

    assert runtime._strategy_dispatches_are_exact(
        HookImplementationStrategy.CLI_RESUME,
        _dispatches_for_explicit_event_order(_CLAUDE_CLI_RESUME_EVENT_ORDER),
        first_sequence=1,
    )
    assert runtime._strategy_dispatches_are_exact(
        HookImplementationStrategy.LONG_LIVED_PROCESS,
        _dispatches_for_explicit_event_order(
            _CLAUDE_LONG_LIVED_PROCESS_EVENT_ORDER,
        ),
        first_sequence=1,
    )


def test_strategy_dispatch_ranges_are_contiguous_non_overlapping_append_only() -> None:
    runtime = CredentialFreeProductionHookProviderRuntime(
        provider=HookLiveProvider.CLAUDE,
        oauth_bootstrap=None,
    )
    first = _dispatches(
        HookImplementationStrategy.CLI_RESUME,
        start_sequence=1,
    )
    second = _dispatches(
        HookImplementationStrategy.LONG_LIVED_PROCESS,
        start_sequence=len(first) + 1,
    )
    reads = [
        (_evidence(()), None),
        (_evidence(first), _audit(HookImplementationStrategy.CLI_RESUME)),
        (_evidence(first), None),
        (
            _evidence((*first, *second)),
            _audit(HookImplementationStrategy.LONG_LIVED_PROCESS),
        ),
    ]
    runtime._read_hook_dispatch_evidence = (  # type: ignore[method-assign]
        lambda **_keywords: reads.pop(0)
    )

    assert runtime._begin_strategy_dispatch_range(
        HookImplementationStrategy.CLI_RESUME,
        timeout_seconds=20,
    )
    assert runtime._finish_strategy_dispatch_range(
        HookImplementationStrategy.CLI_RESUME,
        timeout_seconds=20,
    )
    assert runtime._begin_strategy_dispatch_range(
        HookImplementationStrategy.LONG_LIVED_PROCESS,
        timeout_seconds=20,
    )
    assert runtime._finish_strategy_dispatch_range(
        HookImplementationStrategy.LONG_LIVED_PROCESS,
        timeout_seconds=20,
    )

    assert runtime._dispatches_by_strategy == {
        HookImplementationStrategy.CLI_RESUME: first,
        HookImplementationStrategy.LONG_LIVED_PROCESS: second,
    }
    assert runtime._dispatch_prefix == (*first, *second)
    assert reads == []


def test_inter_strategy_dispatch_after_first_seal_fails_closed() -> None:
    runtime = CredentialFreeProductionHookProviderRuntime(
        provider=HookLiveProvider.CLAUDE,
        oauth_bootstrap=None,
    )
    first = _dispatches(
        HookImplementationStrategy.CLI_RESUME,
        start_sequence=1,
    )
    unexpected = SanitizedHookDispatchEntry(
        dispatch_sequence=len(first) + 1,
        hook_dispatch_id="hook-dispatch-inter-strategy",
        provider_id="claude-code",
        contribution_id="agent-memory-lab-context-stop-probe",
        hook_id="synthetic-session-start-context",
        native_event="SessionStart",
        provider_native_event_id_present=False,
        provider_payload_key_set=("hook_event_name", "session_id"),
        handler_exit_code=0,
        terminal_status="completed",
    )
    reads = [
        (_evidence(()), None),
        (_evidence(first), _audit(HookImplementationStrategy.CLI_RESUME)),
        (_evidence((*first, unexpected)), None),
    ]
    runtime._read_hook_dispatch_evidence = (  # type: ignore[method-assign]
        lambda **_keywords: reads.pop(0)
    )

    assert runtime._begin_strategy_dispatch_range(
        HookImplementationStrategy.CLI_RESUME,
        timeout_seconds=20,
    )
    assert runtime._finish_strategy_dispatch_range(
        HookImplementationStrategy.CLI_RESUME,
        timeout_seconds=20,
    )
    assert (
        runtime._begin_strategy_dispatch_range(
            HookImplementationStrategy.LONG_LIVED_PROCESS,
            timeout_seconds=20,
        )
        is False
    )
