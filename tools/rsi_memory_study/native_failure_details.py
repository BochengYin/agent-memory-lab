"""Bounded native error details, inspected by the *run's* credential registry.

Only top-level terminal error fields and failing-process stderr enter this view.
It never retains normal stdout items, argv, prompts, HTTP bodies or headers.
Text is untrusted diagnostic evidence, not a root-cause verdict or retry policy.
"""
from collections import deque
import io
import json
import re

from agent_memory_lab.run_records.secret_filtering import RejectingExactValueRunRecordSecretFilter

SCHEMA = "rsi-memory-v1.native-failure-details/v1"
MAX_LINES = 20_000
MAX_LINE_BYTES = 65_536
MAX_EVENTS = 8
MAX_TEXT_BYTES = 2_048
MAX_FIELD_BYTES = 16_384
_ANSI = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07]*(?:\x07|\x1b\\))")
_URL = re.compile(r"(?i)\b(?:https?|wss?)://[^\s<>\"']+")
_AUTH = re.compile(r"(?i)[\"']?\b(?:authorization|proxy-authorization|cookie|set-cookie)[\"']?\s*[:=].*")
_VALUE = re.compile(r"(?i)([\"']?\b(?:[a-z0-9_-]*(?:token|secret|password|api_key|apikey)|credential)[\"']?\s*[:=]\s*)(?:\"[^\"]*\"|'[^']*'|[^\s,;}]+)")
_BEARER = re.compile(r"(?i)\b(?:bearer|basic)\s+[A-Za-z0-9._~+/=-]+")
_TOKEN = re.compile(r"\b(?:sk-[A-Za-z0-9_-]+|eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+)\b")
_PAYLOAD = re.compile(r"(?is)[\"']?\b(?:request[_ ]?body|response[_ ]?body|body|prompt|input_text|arguments|headers|messages|tools)[\"']?\s*[:=].*")
_PATH = re.compile(r"(?<![\w:])(?:/[A-Za-z0-9_.~-]+){2,}(?:[^\s,;:'\"<>]*)")


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate_json_key")
        result[key] = value
    return result


def safe_text(text, secret_filter, *, sensitive_texts=()):
    """Fail closed on unknown registered secrets; never emit a raw fallback/hash.

    Redaction patterns remove common credential/payload forms. The mutable exact
    registry is the final credential gate, including values registered on rotation.
    Unlabelled arbitrary text is not claimed to be exhaustively PII-redacted.
    """
    if type(secret_filter) is not RejectingExactValueRunRecordSecretFilter:
        return {"status": "suppressed", "reason": "run_secret_filter_unbound"}
    if type(text) is not str:
        return {"status": "suppressed", "reason": "unsupported_field_type"}
    size = len(text.encode("utf-8", errors="replace"))
    if size > MAX_FIELD_BYTES:
        return {"status": "suppressed", "reason": "field_exceeds_bound", "original_bytes": size}
    try:
        # Scan before truncation as well as after normalization; never persist a
        # clipped prefix of a registered credential.
        value = _ANSI.sub("", text)
        value = "".join(c for c in value if c in "\n\t" or ord(c) >= 32)
        for sensitive in sensitive_texts:
            if type(sensitive) is str and len(sensitive) >= 16:
                value = value.replace(sensitive, "[REDACTED_INPUT]")
                for line in sensitive.splitlines():
                    if len(line.strip()) >= 16:
                        value = value.replace(line.strip(), "[REDACTED_INPUT]")
        value = _AUTH.sub("[REDACTED_HEADERS]", value)
        value = _VALUE.sub(r"\1[REDACTED_SECRET]", value)
        value = _BEARER.sub("[REDACTED_AUTH]", value)
        value = _TOKEN.sub("[REDACTED_SECRET]", value)
        value = _URL.sub("[REDACTED_URL]", value)
        value = _PAYLOAD.sub("[REDACTED_PAYLOAD]", value)
        value = _PATH.sub("[REDACTED_PATH]", value)
        secret_filter.reject_bytes(value.encode())
        truncated = len(value.encode()) > MAX_TEXT_BYTES
        value = value.encode()[:MAX_TEXT_BYTES].decode("utf-8", errors="ignore")
        secret_filter.reject_bytes(value.encode())
        return {"status": "redacted" if value != text else "retained", "text": value,
                "truncated": truncated, "original_bytes": size}
    except Exception:
        return {"status": "suppressed", "reason": "credential_inspection_rejected_or_failed"}


def observe_native_failure(stdout, stderr, *, exit_code, secret_filter, sensitive_texts=()):
    facts = {"schema": SCHEMA, "status": "observed", "terminal_events": [],
        "terminal_events_seen": 0, "malformed_lines": 0, "oversized_lines": 0,
        "scan_truncated": False, "terminal_events_truncated": False,
        "bounds": {"lines": MAX_LINES, "line_bytes": MAX_LINE_BYTES,
                   "events": MAX_EVENTS, "text_bytes": MAX_TEXT_BYTES},
        "stderr": {"status": "not_retained_for_zero_exit", "lines": []},
        "scope": "Sanitized error fields, not tool output, provider bodies or a causal verdict."}
    events = deque(maxlen=MAX_EVENTS)
    for ordinal, line in enumerate(io.StringIO(stdout), 1):
        if ordinal > MAX_LINES:
            facts["scan_truncated"] = True
            break
        if len(line.encode("utf-8", errors="replace")) > MAX_LINE_BYTES:
            facts["oversized_lines"] += 1
            continue
        try:
            event = json.loads(line, object_pairs_hook=_unique,
                parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
        except (ValueError, TypeError, RecursionError):
            facts["malformed_lines"] += 1
            continue
        if type(event) is not dict or event.get("type") not in ("error", "turn.failed"):
            continue
        facts["terminal_events_seen"] += 1
        row = {"line": ordinal, "event_type": event["type"], "fields": {}}
        objects = [("", event)]
        if type(event.get("error")) is dict:
            objects.append(("error.", event["error"]))
        elif type(event.get("error")) is str:
            row["fields"]["error"] = safe_text(event["error"], secret_filter, sensitive_texts=sensitive_texts)
        for prefix, obj in objects:
            for name in ("message", "code", "request_id", "param") + (("type",) if prefix else ()):
                if type(obj.get(name)) is str:
                    # The nested object is the usual shape; keep simple names
                    # there, prefix only when both objects supply the same field.
                    key = name if name not in row["fields"] else prefix + name
                    row["fields"][key] = safe_text(obj[name], secret_filter, sensitive_texts=sensitive_texts)
            for name in ("status", "status_code", "errno"):
                if type(obj.get(name)) is int and -(2**31) <= obj[name] < 2**31:
                    key = name if name not in row["fields"] else prefix + name
                    row["fields"][key] = obj[name]
        events.append(row)
    facts["terminal_events"] = list(events)
    facts["terminal_events_truncated"] = facts["terminal_events_seen"] > MAX_EVENTS
    if exit_code != 0:
        tail = deque(maxlen=MAX_EVENTS)
        examined, nonempty = 0, 0
        for ordinal, line in enumerate(io.StringIO(stderr), 1):
            if ordinal > MAX_LINES:
                facts["stderr"]["scan_truncated"] = True
                break
            examined = ordinal
            if line.strip():
                nonempty += 1
                # The full line is bounded *before* redaction, not sliced first.
                tail.append({"line": ordinal, **safe_text(line.rstrip("\r\n"), secret_filter,
                                                         sensitive_texts=sensitive_texts)})
        facts["stderr"].update(status="bounded_failure_tail", lines=list(tail),
                               lines_examined=examined, tail_truncated=nonempty > MAX_EVENTS)
    return facts
