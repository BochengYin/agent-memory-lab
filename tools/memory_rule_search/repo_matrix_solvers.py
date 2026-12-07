"""Native CLI role adapters; no provider call occurs until explicitly invoked.

Claude's restricted file tools are a CLI boundary, not an OS sandbox. Managed
policy still applies. Raw native streams are consumed in memory and never
included in the returned observations.
"""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
import uuid

from .native_eval import _role_prompt, _run, _sha, _terminal


CODEX = Path("/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex")
CLAUDE = Path("/opt/homebrew/bin/claude")
MODEL_SETTINGS = {
    "codex": {"model": "gpt-6.2-sol", "effort": "medium", "transport": "codex-cli"},
    "claude": {"model": "claude-sonnet-5", "effort": "medium", "transport": "claude-code-cli"},
}
_TOOLS = "Read,Glob,Grep,Edit,Write"
_CLAUDE_SETTINGS = {
    "permissions": {"blockReadsOutsideWorkingDirectories": True, "additionalDirectories": []},
    "disableAllHooks": True, "autoMemoryEnabled": False,
}


def command(provider: str) -> list[str]:
    """Expose the exact command for approval/pinning without executing it."""
    if provider not in MODEL_SETTINGS:
        raise ValueError("unknown native provider")
    model = MODEL_SETTINGS[provider]
    if provider == "codex":
        from .repo_eval import _permission_options

        return [str(CODEX), "--ask-for-approval", "never", *_permission_options(), "exec",
                "--json", "--strict-config", "--ignore-user-config", "--ephemeral",
                "--skip-git-repo-check", "--model", model["model"],
                "-c", "model_reasoning_effort=" + json.dumps(model["effort"]), "--", "-"]
    # --bare deliberately omitted: 2.1.263 explicitly disables OAuth/keychain
    # in that mode. --restricted and --safe-mode preserve native auth while
    # disabling user/project customizations. Never use bypassPermissions.
    return [str(CLAUDE), "--print", "--output-format", "stream-json", "--verbose",
            "--restricted", "--safe-mode", "--permission-mode", "dontAsk",
            "--permission-prompts", "none", "--tools", _TOOLS, "--allowedTools", _TOOLS,
            "--disallowedTools", "mcp__*", "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
            "--setting-sources", "", "--settings", json.dumps(_CLAUDE_SETTINGS, separators=(",", ":")),
            "--disable-slash-commands", "--no-chrome", "--no-session-persistence",
            "--model", model["model"], "--effort", model["effort"],
            "--session-id", str(uuid.uuid4())]


def _events(raw: bytes):
    events = []
    valid = True
    for line in raw.splitlines():
        if not line.strip():
            continue
        try:
            event = json.loads(line)
            if type(event) is not dict or type(event.get("type")) is not str:
                raise ValueError("event shape")
            events.append(event)
        except (ValueError, UnicodeDecodeError, RecursionError):
            valid = False
    return events, valid


def _claude_terminal(result, events, valid):
    terminals = [e for e in events if e["type"] == "result"]
    sessions = {e["session_id"] for e in events
                if type(e.get("session_id")) is str and e["session_id"]}
    final = terminals[0] if len(terminals) == 1 else {}
    usage = final.get("usage")
    tokens = None
    if type(usage) is dict:
        keys = ("input_tokens", "output_tokens")
        extras = ("cache_read_input_tokens", "cache_creation_input_tokens")
        if all(type(usage.get(k)) is int and usage[k] >= 0 for k in keys) and all(
                k not in usage or type(usage[k]) is int and usage[k] >= 0 for k in extras):
            tokens = sum(usage[k] for k in (*keys, *extras) if k in usage)
    turns = final.get("num_turns")
    completed = (valid and len(terminals) == len(sessions) == 1 and
                 final.get("session_id") in sessions and final.get("subtype") == "success" and
                 final.get("is_error") is False and type(turns) is int and turns > 0 and
                 result["exit_code"] == 0 and result["stop"] is None and not
                 any(e["type"] == "error" or e["type"] == "assistant" and e.get("error")
                     for e in events))
    return {"exit_code": result["exit_code"], "stop": result["stop"],
            "jsonl_complete": valid, "completed": completed, "tokens": tokens,
            "thread_sha256s": sorted(_sha(s.encode()) for s in sessions),
            "events": {"result": len(terminals), "error": sum(e["type"] == "error" for e in events)},
            "elapsed_seconds": result["elapsed_seconds"], "output_bytes": result["output_bytes"],
            "stderr_bytes": len(result["stderr"]),
            "owned_process_group_absent": result["owned_process_group_absent"]}


def _terminal_errors(provider, events):
    """Only CLI-owned error envelopes, never tool output or normal model text."""
    errors = []
    for event in events:
        kind = event["type"]
        if provider == "codex" and kind in ("error", "turn.failed"):
            error = event.get("error", event if kind == "error" else {})
            if type(error) is dict:
                errors.append((error.get("code", error.get("type")), error.get("message")))
        elif provider == "claude":
            if kind == "assistant" and type(event.get("error")) is str:
                content = event.get("message", {}).get("content", []) if type(event.get("message")) is dict else []
                text = " ".join(b["text"] for b in content if type(b) is dict and
                                b.get("type") == "text" and type(b.get("text")) is str) if type(content) is list else ""
                errors.append((event["error"], text))
            elif kind == "result" and event.get("is_error") is True:
                for error in event.get("errors", []) if type(event.get("errors")) is list else []:
                    if type(error) is str:
                        errors.append((None, error))
                    elif type(error) is dict:
                        errors.append((error.get("type", error.get("code")), error.get("message")))
            elif kind == "error" and type(event.get("error")) is dict:
                error = event["error"]
                errors.append((error.get("type", error.get("code")), error.get("message")))
    return errors


def _stop_cause(terminal, provider, events):
    if not terminal["owned_process_group_absent"]:
        return "cleanup_unproven"
    if not terminal["stdin_submitted"]:
        return "input_incomplete"
    if terminal["stop"] is not None:
        return terminal["stop"]
    if not terminal["jsonl_complete"]:
        return "terminal_schema_invalid"
    if terminal["completed"]:
        return None
    errors = _terminal_errors(provider, events)
    codes = {code for code, _ in errors if type(code) is str}
    # Ambiguous quota and 429 never imply an exhausted credit balance.
    if codes & {"authentication_error", "invalid_api_key", "unauthorized", "permission_error"}:
        return "authentication_or_permission"
    if codes & {"rate_limit_error", "rate_limit_exceeded", "usage_limit_reached"}:
        return "rate_or_usage_limit"
    if codes & {"overloaded_error", "model_capacity", "model_unavailable"}:
        return "provider_capacity_or_unavailable"
    credit_messages = ("credit balance is too low", "insufficient credits", "insufficient credit balance",
                       "you have run out of credits", "credit balance has been exhausted")
    if any(type(message) is str and any(p in message.lower() for p in credit_messages)
           for _, message in errors):
        return "provider_credit_exhausted"
    if "insufficient_quota" in codes:
        return "provider_quota_or_spend_limit"
    return "native_failure_unclassified"


def _invoke(provider, workspace, prompt, memory, seconds, role):
    if provider not in MODEL_SETTINGS or not isinstance(workspace, Path):
        raise ValueError("known provider and workspace Path required")
    if type(seconds) not in (int, float) or not math.isfinite(seconds) or seconds <= 0:
        raise ValueError("positive finite role budget required")
    if not workspace.is_dir() or workspace.is_symlink():
        raise ValueError("ordinary workspace directory required")
    arguments = command(provider)
    if not Path(arguments[0]).is_file():
        raise ValueError("native CLI executable missing")
    environment = os.environ.copy()
    if provider == "claude":
        environment.update(CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1", DISABLE_AUTOUPDATER="1",
                           DISABLE_TELEMETRY="1", CLAUDE_CODE_DISABLE_WORKFLOWS="1",
                           CLAUDE_CODE_SKIP_PROMPT_HISTORY="1")
    raw = _run(arguments, cwd=workspace, stdin=prompt, seconds=seconds, environment=environment)
    events, valid = _events(raw["stdout"])
    terminal = _terminal(raw) if provider == "codex" else _claude_terminal(raw, events, valid)
    terminal.update(provider=provider, role=role, model=MODEL_SETTINGS[provider]["model"],
                    effort=MODEL_SETTINGS[provider]["effort"], transport=MODEL_SETTINGS[provider]["transport"],
                    stdin_submitted=raw["stdin_bytes_written"] == len(prompt),
                    stdin_sha256=_sha(prompt), memory_sha256=_sha(memory.encode("utf-8")))
    terminal["stop_cause"] = _stop_cause(terminal, provider, events)
    terminal["completed"] = terminal["completed"] and terminal["stop_cause"] is None
    return terminal


def run_role(provider, workspace: Path, public_task_text, role, memory_text, seconds):
    """Run one independent role. Callers own scope authorization and sequencing."""
    if role not in ("implementation", "review") or type(public_task_text) is not str or type(memory_text) is not str:
        raise ValueError("typed task, role and memory required")
    prompt = _role_prompt(public_task_text, role, memory_text).encode("utf-8")
    return _invoke(provider, workspace, prompt, memory_text, seconds, role)


def check_ready(provider, cwd: Path, seconds=60):
    """Explicitly paid synthetic readiness call; never invoked at import time."""
    prompt = b"Reply exactly READY. Do not use tools, access files, or change anything."
    return _invoke(provider, cwd, prompt, "", seconds, "readiness")
