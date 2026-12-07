"""Local allowlisted projection of native role events. No context or reasoning export."""

from __future__ import annotations

import json
import re

from tools.memory_rule_search.repo_failure_diagnostics import _ESCAPES, _scrub

SCHEMA = "personal-memory/full-role-validation/v1"
MAX_STDOUT_BYTES = 32 * 1024 * 1024
MAX_PROJECTION_BYTES = 32 * 1024 * 1024
_ITEM_EVENTS = frozenset({"item.started", "item.updated", "item.completed"})
_STATUSES = frozenset({"in_progress", "completed", "failed", "cancelled"})
_ITEM_ID = re.compile(r"item_[0-9]{1,16}\Z")
_SENSITIVE_COMMAND = re.compile(
    r"(?i)(?:\b(?:keychain|credentials?|token|password|secret)\b|\.env(?:\W|$)|"
    r"(?:\.ssh|\.aws|\.codex|\.config)/|(?:^|[;&|\s])(?:env|printenv|security)(?:\s|$)|"
    r"(?:--user|--header|--netrc|(?:^|\s)-[uH])(?:[\s=]|$))"
)
_AUTHORIZATION = re.compile(
    r"(?i)\b(?:authorization|proxy-authorization)\s*[:=]\s*(?:bearer|basic)\s+[^\s'\"),;]+"
)
_CLI_CREDENTIAL = re.compile(
    r"(?i)(?:(?:\B--(?:password|token|api[-_]key|secret|http-user|proxy-user)|"
    r"\bcurl\b[^\r\n]*?\s-u)(?:\s+|=)(?:'[^']*'|\"[^\"]*\"|[^\s,;}]+)|"
    r"\b(?:[A-Z][A-Z0-9]*_)+(?:API_KEY|TOKEN|PASSWORD|SECRET)\s*[:=]\s*"
    r"(?:'[^']*'|\"[^\"]*\"|[^\s,;}]+))"
)


def redact_text(text: str, *, secret_filter) -> str:
    """Filter complete fields before any splitting or removal of terminal control codes."""
    if secret_filter is not None:
        text = secret_filter.filter_text(text)
        if type(text) is not str:
            raise ValueError("credential filter returned non-text")
    # Match the entire header first. The generic matcher can consume only the auth scheme.
    value = _AUTHORIZATION.sub("[REDACTED_SECRET]", _ESCAPES.sub("", text))
    value = _scrub(value, secret_filter)
    return _CLI_CREDENTIAL.sub("[REDACTED_SECRET]", value)


def _text(value, secret_filter, reasons):
    if type(value) is not str:
        return None, False
    try:
        cleaned = redact_text(value, secret_filter=secret_filter)
        cleaned.encode("utf-8")
    except Exception:
        reasons.add("text_filter_failed")
        return None, True
    return cleaned, cleaned != value


def _command(item, secret_filter, reasons):
    command = item.get("command")
    output = item.get("aggregated_output")
    sensitive = type(command) is str and _SENSITIVE_COMMAND.search(_ESCAPES.sub("", command)) is not None
    if sensitive:
        reasons.add("sensitive_command_and_output_suppressed")
        command_text, observed_output, redacted = None, None, True
    else:
        command_text, command_changed = _text(command, secret_filter, reasons)
        observed_output, output_changed = _text(output, secret_filter, reasons)
        redacted = command_changed or output_changed
        if command_text is None and output is not None:
            reasons.add("command_identity_unavailable")
            observed_output, redacted = None, True
    status, exit_code = item.get("status"), item.get("exit_code")
    return {"kind": "command_execution", "execution_scope": "unmediated", "command": command_text,
            "aggregated_output": observed_output,
            "status": status if isinstance(status, str) and status in _STATUSES else None,
            "exit_code": exit_code if type(exit_code) is int and -255 <= exit_code <= 255 else None,
            "text_redacted": redacted, "sensitive_command_suppressed": sensitive}


def project_validation(raw: dict, *, secret_filter) -> dict:
    """Keep all authorized observed events or mark an explicit projection shortfall.

    The optional run-scoped filter is supplied by the caller. This projection does not
    inspect ambient credentials, and CLI aggregate output is never a full shell stream.
    """
    stdout = raw.get("stdout")
    byte_count = len(stdout) if type(stdout) is bytes else None
    reasons, events = set(), []
    counts = {"command_execution": 0, "agent_message": 0}
    jsonl_valid = None
    final_message = None
    if byte_count is None:
        reasons.add("stdout_unavailable")
    elif byte_count > MAX_STDOUT_BYTES:
        reasons.add("stdout_byte_budget_exceeded")
    else:
        jsonl_valid = True
        ordinal = 0
        for line in stdout.splitlines():
            if not line.strip():
                continue
            ordinal += 1
            try:
                event = json.loads(line)
            except (ValueError, UnicodeDecodeError, RecursionError):
                jsonl_valid = False
                continue
            if type(event) is not dict or type(event.get("type")) is not str:
                jsonl_valid = False
                continue
            event_type = event["type"]
            item = event.get("item")
            if event_type not in _ITEM_EVENTS:
                continue
            if type(item) is not dict or type(item.get("type")) is not str:
                jsonl_valid = False
                continue
            kind = item["type"]
            if kind not in counts:
                continue
            counts[kind] += 1
            if kind == "command_execution":
                projected = _command(item, secret_filter, reasons)
                if event_type == "item.completed" and not projected["sensitive_command_suppressed"]:
                    if projected["command"] is None or projected["aggregated_output"] is None:
                        reasons.add("completed_command_fields_unavailable")
            else:
                rendered, redacted = _text(item.get("text"), secret_filter, reasons)
                if event_type == "item.completed":
                    final_message = bool(rendered) if rendered is not None else None
                    if rendered is None:
                        reasons.add("completed_message_text_unavailable")
                projected = {"kind": kind, "text": rendered, "text_redacted": redacted}
            item_id = item.get("id")
            events.append({"ordinal": ordinal, "event_type": event_type,
                           "item_id": item_id if isinstance(item_id, str) and _ITEM_ID.fullmatch(item_id) else None,
                           **projected})
        if not jsonl_valid:
            reasons.add("invalid_jsonl_event")
        elif final_message is None and counts["agent_message"] == 0:
            final_message = False
    redactions = sum(event["text_redacted"] for event in events)
    if len(json.dumps(events, ensure_ascii=False).encode("utf-8")) > MAX_PROJECTION_BYTES:
        reasons.add("projection_byte_budget_exceeded")
        events = []
    return {
        "schema": SCHEMA, "scope": "local_research_only",
        "status": "incomplete" if reasons else "observed" if events else "not_observed",
        "events": events,
        "command_count": counts["command_execution"] if jsonl_valid is not None else None,
        "agent_message_count": counts["agent_message"] if jsonl_valid is not None else None,
        "event_counts_include_started_updated_and_completed": True,
        "final_message_observed": final_message,
        "stdout_bytes": byte_count, "stdout_jsonl_valid": jsonl_valid,
        "observed_event_projection_complete": not reasons,
        "incomplete_reasons": sorted(reasons), "events_with_text_redactions": redactions,
        "registered_secret_filter_available": secret_filter is not None,
        "complete_underlying_shell_streams": False,
        "command_output_transport": "cli_aggregate_may_be_truncated_or_omit_stderr",
        "semantic_use_inferred": False,
        "limits": {"stdout_bytes": MAX_STDOUT_BYTES, "projected_events_bytes": MAX_PROJECTION_BYTES},
    }
