"""Credential-free contract check for the production native-hook contribution."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import tempfile
from collections.abc import Mapping
from pathlib import Path, PurePosixPath
from typing import Any

from agent_memory_lab.execution.hook_dispatch_relay import (
    HARNESS_HOOK_RELAY_IMPLEMENTATION_ID,
    HARNESS_HOOK_RELAY_IMPLEMENTATION_VERSION,
    HARNESS_HOOK_RELAY_PROFILE_CONTENT_SHA256,
    HookDispatchRelay,
)
from agent_memory_lab.implementations.agents.claude_code.renderer import (
    ClaudeCodeAgentSetupRenderer,
)
from agent_memory_lab.implementations.agents.codex.renderer import CodexAgentSetupRenderer
from agent_memory_lab.implementations.memory_mechanisms.self_improvement_loop import (
    SelfImprovementLoopMemory,
)
from agent_memory_lab.interfaces.agent_setup_renderer import AgentSetupRenderError
from agent_memory_lab.models.agent import AgentCapability
from agent_memory_lab.models.agent_setup import (
    AgentHook,
    AgentHookBundle,
    AgentHookEvent,
    LocalHookHandler,
    RenderedAgentHookBundle,
    ToolCategory,
)
from agent_memory_lab.models.hook_dispatch import (
    HookDispatchRequest,
    HookEffectPolicy,
    HookHandlerDescriptor,
)
from agent_memory_lab.models.memory import MemorySetupContext, MemoryStateView

SCHEMA_VERSION = "agent-memory-lab.provider-native-hook-offline/v2"
EXPECTED_MECHANISM_ID = "pskoett_self_improvement_loop@20e64cec-full-hooks-v1"
EXPECTED_CONFIGURATION_SHA256 = {
    "claude": "721b67034fc32fdc57bb421b8c9260eca1a28e5ac830bf856f4b37fd4533dac1",
    "codex": "02d971fbbb39e4ca3b2a9097bd5d4e24b88d08f018b718c9b6b0b5290a7558cb",
}
HANDLER_TIMEOUT_SECONDS = 2

EXPECTED_HOOKS = (
    {
        "handler_content_sha256": (
            "4f339551703b4cf812a14a0aeb0be87ff1a83e41f3b61595bb0e0b908504a605"
        ),
        "handler_input_fields": [],
        "handler_path": "self-improvement-loop-hooks/pre-flight.sh",
        "hook_id": "self-improvement-pre-flight",
        "context_output": "plain_stdout",
        "native_event": "SessionStart",
        "native_matcher": None,
        "timeout_seconds": 5,
    },
    {
        "handler_content_sha256": (
            "a3851f4db5df500b93dbdc444ca17efb650831edd1693197b12fff8f22279133"
        ),
        "handler_input_fields": [],
        "handler_path": "self-improvement-loop-hooks/activator.sh",
        "hook_id": "self-improvement-activator",
        "context_output": "plain_stdout",
        "native_event": "UserPromptSubmit",
        "native_matcher": None,
        "timeout_seconds": 5,
    },
    {
        "handler_content_sha256": (
            "e5a7b7394dd6a73b17165d6abd5183eb02a3fdf66ced0f3980365625db8cf866"
        ),
        "handler_input_fields": ["tool_name", "tool_response"],
        "handler_path": "self-improvement-loop-hooks/error-detector.sh",
        "hook_id": "self-improvement-error-detector",
        "context_output": "hookSpecificOutput.additionalContext",
        "native_event": "PostToolUse",
        "native_matcher": "Bash",
        "timeout_seconds": 5,
    },
)

EXPECTED_PRE_FLIGHT_CONTEXT = (
    "<pre-flight-check>\n"
    "Active learnings: 1 | Recent errors: 1 | Verified heals: 0 | "
    "Promotion-ready: 1 | Failed evals: 0 | Handoffs: 0\n\n"
    "Promotion-ready patterns exist — consider running /learning-aggregator.\n"
    "</pre-flight-check>\n"
)
EXPECTED_ACTIVATOR_CONTEXT = (
    "<self-improvement-reminder>\n"
    "After completing this task, evaluate whether a durable learning emerged:\n"
    "- Non-obvious solution discovered through investigation?\n"
    "- Workaround for unexpected behavior?\n"
    "- Project-specific pattern learned?\n"
    "- Error required debugging to resolve?\n\n"
    "If yes: Log to .learnings/ using the self-improvement skill format.\n"
    "If high-value (recurring, broadly applicable): Append a concise prevention rule to "
    ".learnings/PROMOTED.md.\n"
    "</self-improvement-reminder>\n"
)
_ERROR_ADDITIONAL_CONTEXT = (
    "<error-detected>\n"
    "A command error was detected. Consider logging this to .learnings/ERRORS.md if:\n"
    "- The error was unexpected or non-obvious\n"
    "- It required investigation to resolve\n"
    "- It might recur in similar contexts\n"
    "- The solution could benefit future sessions\n\n"
    "Use the self-improvement skill format: [ERR-YYYYMMDD-XXX]\n"
    "</error-detected>"
)
EXPECTED_ERROR_CONTEXT = (
    json.dumps(
        {
            "hookSpecificOutput": {
                "hookEventName": "PostToolUse",
                "additionalContext": _ERROR_ADDITIONAL_CONTEXT,
            }
        },
        indent=2,
    )
    + "\n"
)


def _context() -> MemorySetupContext:
    return MemorySetupContext(
        benchmark_run_id="offline-hook-contract-run",
        scenario_id="offline-hook-contract-scenario",
        coding_task_id="offline-hook-contract-task",
        task_position=1,
        public_task_specification="Synthetic credential-free native-hook contract check.",
        agent_capabilities=frozenset(
            {
                AgentCapability.INSTRUCTIONS,
                AgentCapability.SKILLS,
                AgentCapability.HOOKS,
                AgentCapability.DURABLE_STATE,
            }
        ),
        memory_state_view=MemoryStateView(scopes=()),
    )


def _hook_bundle() -> AgentHookBundle:
    plan = SelfImprovementLoopMemory().build_coding_task_setup(_context())
    if plan.mechanism_id != EXPECTED_MECHANISM_ID:
        raise RuntimeError("production mechanism id does not match the offline hook contract")
    return next(
        contribution
        for contribution in plan.contributions
        if isinstance(contribution, AgentHookBundle)
    )


def _resolved(rendered: RenderedAgentHookBundle) -> dict[str, Any]:
    handler_io_by_id = {
        expected["hook_id"]: {
            "context_output": expected["context_output"],
            "handler_input_fields": expected["handler_input_fields"],
        }
        for expected in EXPECTED_HOOKS
    }
    result: dict[str, Any] = {
        "config_path": str(rendered.config_path),
        "configuration_sha256": hashlib.sha256(rendered.configuration).hexdigest(),
        "hooks": [
            {
                "context_output": handler_io_by_id[hook.hook_id]["context_output"],
                "dispatch_policy": {
                    "cadence_effect_evidence": None,
                    "deduplication_policy": hook.dispatch_policy.deduplication_policy.value,
                    "effect_policy": hook.dispatch_policy.effect_policy.value,
                    "formal_admission_ready": hook.dispatch_policy.formal_admission_ready,
                    "identity_source": hook.dispatch_policy.identity_source.value,
                    "provider_exactly_once_claimed": (
                        hook.dispatch_policy.provider_exactly_once_claimed
                    ),
                },
                "handler_content_sha256": hook.handler_content_sha256,
                "handler_input_fields": handler_io_by_id[hook.hook_id]["handler_input_fields"],
                "handler_path": str(hook.handler_path),
                "hook_id": hook.hook_id,
                "native_event": hook.native_event,
                "native_matcher": hook.native_matcher,
                "relay_command": list(hook.relay_command),
                "timeout_seconds": hook.timeout_seconds,
            }
            for hook in rendered.resolved_hooks
        ],
        "native_hook_contract_version": rendered.native_hook_contract_version,
        "relay_entrypoint": str(rendered.relay_entrypoint),
        "required_feature_flags": list(rendered.required_feature_flags),
    }
    if rendered.provider_id == "codex":
        result["supported_provider_events"] = [
            "SessionStart",
            "UserPromptSubmit",
            "PreToolUse",
            "PostToolUse",
            "Stop",
        ]
        result["unsupported_provider_events"] = ["SessionEnd"]
        result["trust_surface"] = {
            "bypass_flag_allowed": False,
            "headless_approval_command_supported": False,
            "project_config_requires_project_trust": True,
            "unmanaged_handler_requires_exact_trusted_hash": True,
        }
    else:
        result["supported_provider_events"] = [
            "SessionStart",
            "UserPromptSubmit",
            "PreToolUse",
            "PostToolUse",
            "Stop",
            "SessionEnd",
        ]
        result["unsupported_provider_events"] = []
    return result


def _state_digest(root: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(candidate for candidate in root.rglob("*") if candidate.is_file()):
        digest.update(str(path.relative_to(root)).encode("utf-8"))
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


def _run_handler(content: bytes, *, payload: Mapping[str, object], cwd: Path) -> tuple[int, str]:
    environment = {
        "HOME": str(cwd / "home"),
        "LANG": "C.UTF-8",
        "PATH": "/usr/local/bin:/usr/bin:/bin",
    }
    completed = subprocess.run(
        ["/bin/bash", "-c", content.decode("utf-8")],
        check=False,
        capture_output=True,
        text=True,
        input=json.dumps(payload, sort_keys=True, separators=(",", ":")),
        cwd=cwd,
        env=environment,
        timeout=HANDLER_TIMEOUT_SECONDS,
    )
    if completed.stderr:
        return completed.returncode, "__unexpected_stderr__"
    return completed.returncode, completed.stdout


def _handler_checks(bundle: AgentHookBundle) -> dict[str, bool]:
    content_by_id = {hook.hook_id: hook.handler.content for hook in bundle.hooks}
    with tempfile.TemporaryDirectory(prefix="agent-memory-lab-hook-offline-") as temporary:
        root = Path(temporary)
        (root / "home").mkdir(mode=0o700)
        learnings = root / ".learnings"
        learnings.mkdir(mode=0o700)
        (learnings / "LEARNINGS.md").write_text(
            "## [LRN-20260716-001]\n**Recurrence-Count**: 3\n",
            encoding="utf-8",
        )
        (learnings / "ERRORS.md").write_text(
            "## [ERR-20260716-001]\n",
            encoding="utf-8",
        )

        session_start = {
            "cwd": str(root),
            "hook_event_name": "SessionStart",
            "session_id": "offline-session",
            "source": "startup",
            "transcript_path": str(root / "transcript.jsonl"),
        }
        prompt_submit = {
            "cwd": str(root),
            "hook_event_name": "UserPromptSubmit",
            "prompt": "Synthetic prompt.",
            "session_id": "offline-session",
            "transcript_path": str(root / "transcript.jsonl"),
        }
        post_tool_error = {
            "cwd": str(root),
            "hook_event_name": "PostToolUse",
            "session_id": "offline-session",
            "tool_input": {"command": "synthetic-command"},
            "tool_name": "Bash",
            "tool_response": {"stderr": "fatal: synthetic failure", "stdout": ""},
            "tool_use_id": "offline-tool-use",
            "transcript_path": str(root / "transcript.jsonl"),
        }
        post_tool_success = {
            **post_tool_error,
            "tool_response": {"stderr": "", "stdout": "synthetic success"},
        }
        non_shell_error = {**post_tool_error, "tool_name": "Read"}

        before = _state_digest(root)
        first_pre_flight = _run_handler(
            content_by_id["self-improvement-pre-flight"],
            payload=session_start,
            cwd=root,
        )
        second_pre_flight = _run_handler(
            content_by_id["self-improvement-pre-flight"],
            payload=session_start,
            cwd=root,
        )
        first_activator = _run_handler(
            content_by_id["self-improvement-activator"],
            payload=prompt_submit,
            cwd=root,
        )
        second_activator = _run_handler(
            content_by_id["self-improvement-activator"],
            payload=prompt_submit,
            cwd=root,
        )
        first_error = _run_handler(
            content_by_id["self-improvement-error-detector"],
            payload=post_tool_error,
            cwd=root,
        )
        second_error = _run_handler(
            content_by_id["self-improvement-error-detector"],
            payload=post_tool_error,
            cwd=root,
        )
        success = _run_handler(
            content_by_id["self-improvement-error-detector"],
            payload=post_tool_success,
            cwd=root,
        )
        non_shell = _run_handler(
            content_by_id["self-improvement-error-detector"],
            payload=non_shell_error,
            cwd=root,
        )
        after = _state_digest(root)

    repeated_results = (
        (first_pre_flight, second_pre_flight),
        (first_activator, second_activator),
        (first_error, second_error),
    )
    return {
        "activator_context_exact": first_activator == (0, EXPECTED_ACTIVATOR_CONTEXT),
        "error_detector_context_exact": first_error == (0, EXPECTED_ERROR_CONTEXT),
        "error_detector_non_error_silent": success == (0, "") and non_shell == (0, ""),
        "pre_flight_context_exact": first_pre_flight == (0, EXPECTED_PRE_FLIGHT_CONTEXT),
        "replayed_handler_io_deterministic": all(
            first == second for first, second in repeated_results
        ),
        "replayed_handler_state_unchanged": before == after,
    }


def _event_surface_checks() -> dict[str, bool]:
    handler = LocalHookHandler(
        relative_path=PurePosixPath("offline-contract-hooks/surface.sh"),
        content=b"#!/bin/sh\nexit 0\n",
        timeout_seconds=5,
        effect_policy=HookEffectPolicy.CONTEXT_ONLY_READ_ONLY,
    )

    def bundle(events: tuple[AgentHookEvent, ...]) -> AgentHookBundle:
        return AgentHookBundle(
            contribution_id="offline-provider-event-surface",
            owner="offline-contract",
            hooks=tuple(
                AgentHook(
                    hook_id=f"offline-{event.value}",
                    event=event,
                    handler=handler,
                    tool_category=(
                        ToolCategory.SHELL_COMMAND
                        if event in {AgentHookEvent.PRE_TOOL_USE, AgentHookEvent.POST_TOOL_USE}
                        else None
                    ),
                )
                for event in events
            ),
        )

    codex_events = (
        AgentHookEvent.SESSION_START,
        AgentHookEvent.USER_PROMPT_SUBMIT,
        AgentHookEvent.PRE_TOOL_USE,
        AgentHookEvent.POST_TOOL_USE,
        AgentHookEvent.STOP,
    )
    claude_events = (*codex_events, AgentHookEvent.SESSION_END)
    expected_codex = (
        ("SessionStart", None),
        ("UserPromptSubmit", None),
        ("PreToolUse", "Bash"),
        ("PostToolUse", "Bash"),
        ("Stop", None),
    )
    expected_claude = (*expected_codex, ("SessionEnd", None))
    claude = ClaudeCodeAgentSetupRenderer().render_hook_bundle(bundle(claude_events))
    codex = CodexAgentSetupRenderer().render_hook_bundle(bundle(codex_events))
    actual_claude = tuple(
        (hook.native_event, hook.native_matcher) for hook in claude.resolved_hooks
    )
    actual_codex = tuple((hook.native_event, hook.native_matcher) for hook in codex.resolved_hooks)

    session_end_rejected = False
    try:
        CodexAgentSetupRenderer().render_hook_bundle(bundle((AgentHookEvent.SESSION_END,)))
    except AgentSetupRenderError:
        session_end_rejected = True
    return {
        "supported_event_surface_exact": (
            actual_claude == expected_claude and actual_codex == expected_codex
        ),
        "unsupported_event_surface_rejected": session_end_rejected,
    }


def _relay_checks(
    bundle: AgentHookBundle,
    rendered: RenderedAgentHookBundle,
) -> dict[str, bool]:
    hook = next(
        candidate
        for candidate in bundle.hooks
        if candidate.hook_id == "self-improvement-pre-flight"
    )
    resolved = next(
        candidate for candidate in rendered.resolved_hooks if candidate.hook_id == hook.hook_id
    )
    with tempfile.TemporaryDirectory(prefix="agent-memory-lab-hook-relay-offline-") as temporary:
        root = Path(temporary).resolve(strict=True)
        workspace = root / "candidate-workspace"
        workspace.mkdir()
        learnings = workspace / ".learnings"
        learnings.mkdir()
        (learnings / "LEARNINGS.md").write_text("", encoding="utf-8")
        (learnings / "ERRORS.md").write_text("", encoding="utf-8")
        harness_root = root / "harness-only"
        harness_root.mkdir(mode=0o700)
        handler_path = harness_root / "pre-flight.sh"
        handler_path.write_bytes(hook.handler.content)
        handler_path.chmod(0o500)
        ledger_path = harness_root / "hook-dispatch.jsonl"
        relay = HookDispatchRelay(
            ledger_path=ledger_path,
            workspace_root=workspace,
            candidate_visible_roots=(workspace,),
            handlers=(
                HookHandlerDescriptor(
                    provider_id=rendered.provider_id,
                    contribution_id=bundle.contribution_id,
                    hook_id=hook.hook_id,
                    native_event=resolved.native_event,
                    handler_path=handler_path,
                    handler_content_sha256=resolved.handler_content_sha256,
                    effect_policy=hook.handler.effect_policy,
                    dispatch_policy=resolved.dispatch_policy,
                    timeout_seconds=hook.handler.timeout_seconds,
                    termination_timeout_seconds=1.0,
                    input_limit_bytes=4_096,
                    output_limit_bytes=16_384,
                    allowed_exit_codes=(0,),
                ),
            ),
        )

        def request(transport_dispatch_id: str | None = None) -> HookDispatchRequest:
            return HookDispatchRequest(
                provider_id=rendered.provider_id,
                contribution_id=bundle.contribution_id,
                hook_id=hook.hook_id,
                coding_task_id="offline-hook-contract-task",
                provider_session_id="offline-session",
                native_event=resolved.native_event,
                provider_native_event_id=None,
                provider_payload=(
                    b'{"cwd":"/candidate","hook_event_name":"SessionStart",'
                    b'"session_id":"offline-session","source":"startup"}'
                ),
                transport_dispatch_id=transport_dispatch_id,
            )

        first = relay.dispatch(request())
        second = relay.dispatch(request())
        bytes_before_retry = ledger_path.read_bytes()
        retry = relay.dispatch(request(second.hook_dispatch_id))
        ledger_unchanged_after_retry = ledger_path.read_bytes() == bytes_before_retry
        events = [json.loads(line) for line in ledger_path.read_text(encoding="utf-8").splitlines()]
        inaccessible_rejected = False
        try:
            HookDispatchRelay(
                ledger_path=workspace / "candidate-ledger.jsonl",
                workspace_root=workspace,
                candidate_visible_roots=(workspace,),
                handlers=(
                    HookHandlerDescriptor(
                        provider_id=rendered.provider_id,
                        contribution_id=bundle.contribution_id,
                        hook_id=hook.hook_id,
                        native_event=resolved.native_event,
                        handler_path=handler_path,
                        handler_content_sha256=resolved.handler_content_sha256,
                        effect_policy=hook.handler.effect_policy,
                        dispatch_policy=resolved.dispatch_policy,
                        timeout_seconds=hook.handler.timeout_seconds,
                        termination_timeout_seconds=1.0,
                        input_limit_bytes=4_096,
                        output_limit_bytes=16_384,
                        allowed_exit_codes=(0,),
                    ),
                ),
            )
        except ValueError:
            inaccessible_rejected = True

    return {
        "candidate_visible_ledger_rejected": inaccessible_rejected,
        "identical_payload_dispatches_not_merged": (
            first.hook_dispatch_id != second.hook_dispatch_id
            and (first.dispatch_sequence, second.dispatch_sequence) == (1, 2)
            and first.stdout == second.stdout
        ),
        "ledger_claim_precedes_each_completion": [event["event_type"] for event in events]
        == [
            "HookDispatchClaimed",
            "HookDispatchCompleted",
            "HookDispatchClaimed",
            "HookDispatchCompleted",
        ],
        "same_dispatch_transport_retry_replayed": (
            retry.hook_dispatch_id == second.hook_dispatch_id
            and retry.dispatch_sequence == second.dispatch_sequence
            and retry.stdout == second.stdout
            and retry.transport_retry_replayed
            and ledger_unchanged_after_retry
        ),
    }


def run_check() -> dict[str, Any]:
    bundle = _hook_bundle()
    claude = ClaudeCodeAgentSetupRenderer().render_hook_bundle(bundle)
    codex = CodexAgentSetupRenderer().render_hook_bundle(bundle)
    resolved = {"claude": _resolved(claude), "codex": _resolved(codex)}
    expected_hooks = list(EXPECTED_HOOKS)
    expected_hashes = {hook["hook_id"]: hook["handler_content_sha256"] for hook in expected_hooks}
    expected_mapping = [
        (
            hook["hook_id"],
            hook["native_event"],
            hook["native_matcher"],
            hook["handler_path"],
            hook["timeout_seconds"],
        )
        for hook in expected_hooks
    ]
    checks = {
        "configuration_hashes_exact": all(
            resolved[provider]["configuration_sha256"] == expected
            for provider, expected in EXPECTED_CONFIGURATION_SHA256.items()
        ),
        "dispatch_policy_exact": all(
            hook["dispatch_policy"]
            == {
                "cadence_effect_evidence": None,
                "deduplication_policy": "same_dispatch_id_transport_retry_only",
                "effect_policy": "context_only_read_only",
                "formal_admission_ready": False,
                "identity_source": "harness_dispatch_id",
                "provider_exactly_once_claimed": False,
            }
            for provider in resolved.values()
            for hook in provider["hooks"]
        ),
        "handler_hashes_exact": all(
            {hook["hook_id"]: hook["handler_content_sha256"] for hook in provider["hooks"]}
            == expected_hashes
            for provider in resolved.values()
        ),
        "native_event_matcher_mapping_exact": all(
            [
                (
                    hook["hook_id"],
                    hook["native_event"],
                    hook["native_matcher"],
                    hook["handler_path"],
                    hook["timeout_seconds"],
                )
                for hook in provider["hooks"]
            ]
            == expected_mapping
            for provider in resolved.values()
        ),
        **_handler_checks(bundle),
        **_event_surface_checks(),
        **_relay_checks(bundle, claude),
    }
    passed = all(checks.values())
    return {
        "schema_version": SCHEMA_VERSION,
        "status": "passed" if passed else "failed",
        "gate": "none" if passed else "contract_mismatch",
        "expected": {
            "claude_cli": "2.1.185",
            "codex_cli": "0.144.1",
            "mechanism_id": EXPECTED_MECHANISM_ID,
            "scope": "credential_free_offline_contract",
        },
        "resolved": resolved,
        "checks": dict(sorted(checks.items())),
        "requires_live_session": {
            "claude_cli_resume_cadence": True,
            "claude_long_lived_process_cadence": True,
            "claude_native_context_injection_effect": True,
            "claude_stop_block_effect": True,
            "codex_cli_resume_cadence": True,
            "codex_exact_hook_hash_trust_activation": True,
            "codex_long_lived_process_cadence": True,
            "codex_native_context_injection_effect": True,
            "codex_project_trust_activation": True,
            "codex_stop_block_effect": True,
            "provider_cadence_and_repeated_dispatch_effect_evidence": True,
        },
        "relay_profile": {
            "content_sha256": HARNESS_HOOK_RELAY_PROFILE_CONTENT_SHA256,
            "implementation_id": HARNESS_HOOK_RELAY_IMPLEMENTATION_ID,
            "implementation_version": HARNESS_HOOK_RELAY_IMPLEMENTATION_VERSION,
            "model_access": "none",
            "network_mode": "none",
        },
    }


def main() -> int:
    try:
        result = run_check()
    except Exception:
        result = {
            "schema_version": SCHEMA_VERSION,
            "status": "failed",
            "gate": "unexpected_error",
            "expected": {
                "claude_cli": "2.1.185",
                "codex_cli": "0.144.1",
                "mechanism_id": EXPECTED_MECHANISM_ID,
                "scope": "credential_free_offline_contract",
            },
            "resolved": {},
            "checks": {},
            "requires_live_session": {},
            "relay_profile": {},
        }
    print(json.dumps(result, sort_keys=True, separators=(",", ":")))
    return 0 if result["status"] == "passed" else 1


if __name__ == "__main__":
    sys.exit(main())
