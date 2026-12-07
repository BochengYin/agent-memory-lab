"""Payload-free observations of native terminal error events.

Inspect only supported fields on top-level error/turn.failed JSON events.
No message, arbitrary code/type, path, body, token, or message hash is returned.
Categories are observed signals, not a causal judgment or a retry policy.
"""
import io
import json
import re

SCHEMA = "rsi-memory-v1.native-terminal-errors/v1"
MAX_LINES = 20000
MAX_LINE_BYTES = 1048576
CATEGORIES = ("permission_denied", "connection_failed", "authentication_failed",
              "provider_quota", "model_unavailable", "cli_option_rejected",
              "cli_configuration_rejected", "unknown")
PATTERNS = {
    "permission_denied": ("permission denied", "operation not permitted"),
    "connection_failed": ("connection refused", "failed to connect", "connection reset",
                          "connection timed out", "network is unreachable"),
    "authentication_failed": ("unauthorized", "authentication failed", "401 unauthorized"),
    "provider_quota": ("usage limit", "usage_limit", "quota exceeded", "hit your limit"),
    "model_unavailable": ("model is not supported", "model does not exist", "model not found"),
    "cli_option_rejected": ("unexpected argument", "unrecognized argument", "unknown option"),
    "cli_configuration_rejected": ("error loading config", "error parsing config", "invalid configuration"),
}
CODE_CATEGORIES = {
    "EACCES": "permission_denied", "EPERM": "permission_denied", "EROFS": "permission_denied",
    "ECONNREFUSED": "connection_failed", "ECONNRESET": "connection_failed",
    "ETIMEDOUT": "connection_failed", "ENETUNREACH": "connection_failed",
    "unauthorized": "authentication_failed", "invalid_api_key": "authentication_failed",
    "authentication_error": "authentication_failed", "quota_exceeded": "provider_quota",
    "usage_limit_reached": "provider_quota", "model_not_found": "model_unavailable",
}
ERRNOS = {1: "EPERM", 13: "EACCES", 30: "EROFS", 101: "ENETUNREACH",
          104: "ECONNRESET", 110: "ETIMEDOUT", 111: "ECONNREFUSED"}
ERRNO_PATTERN = re.compile(r"(?:\[Errno ([0-9]{1,3})\]|\bos error ([0-9]{1,3})\b)")


def _unique(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("duplicate_json_key")
        value[key] = item
    return value


def classify_terminal_events(stdout, *, exit_code):
    if type(stdout) is not str or type(exit_code) is not int or not -255 <= exit_code <= 255:
        raise ValueError("bounded_native_result_required")
    result = {"schema": SCHEMA, "status": "observed", "exit_code": exit_code,
        "event_counts": {k: 0 for k in ("error", "turn.failed", "turn.completed")},
        "shape_counts": {k: 0 for k in ("nested_error_object", "error_string", "root_fields", "unknown")},
        "category_counts": {k: 0 for k in CATEGORIES},
        "category_counts_by_event": {kind: {k: 0 for k in CATEGORIES}
                                     for kind in ("error", "turn.failed")},
        "structured_errno_counts": {k: 0 for k in ERRNOS.values()},
        "terminal_message_errno_pattern_counts": {k: 0 for k in ERRNOS.values()},
        "malformed_json_lines": 0, "oversized_lines": 0, "lines_examined": 0,
        "scan_truncated": False,
        "scope": "Supported native error/turn.failed fields only; pattern signals are not root-cause proof. No tool output or stderr attribution.",
        "raw_text_retained": False}
    for ordinal, line in enumerate(io.StringIO(stdout), 1):
        if ordinal > MAX_LINES:
            result["scan_truncated"] = True
            break
        result["lines_examined"] += 1
        if len(line.encode()) > MAX_LINE_BYTES:
            result["oversized_lines"] += 1
            continue
        try:
            event = json.loads(line, object_pairs_hook=_unique,
                               parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
        except (ValueError, TypeError, RecursionError):
            result["malformed_json_lines"] += 1
            continue
        if type(event) is not dict:
            continue
        kind = event.get("type")
        if type(kind) is not str or kind not in result["event_counts"]:
            continue
        result["event_counts"][kind] += 1
        if kind == "turn.completed":
            continue
        error = event.get("error")
        fields = [event]
        messages = []
        if type(error) is dict:
            result["shape_counts"]["nested_error_object"] += 1
            fields.append(error)
        elif type(error) is str:
            result["shape_counts"]["error_string"] += 1
            messages.append(error)
        elif any(key in event for key in ("message", "code", "errno")):
            result["shape_counts"]["root_fields"] += 1
        else:
            result["shape_counts"]["unknown"] += 1
        categories, numeric_errnos, text_errnos = set(), set(), set()
        for fields_object in fields:
            message = fields_object.get("message")
            if type(message) is str:
                messages.append(message)
            code = fields_object.get("code")
            if type(code) is str and code in CODE_CATEGORIES:
                categories.add(CODE_CATEGORIES[code])
            number = fields_object.get("errno")
            if type(number) is int and number in ERRNOS:
                numeric_errnos.add(ERRNOS[number])
                categories.add(CODE_CATEGORIES[ERRNOS[number]])
        for message in messages:
            lowered = message.lower()
            categories.update(k for k, patterns in PATTERNS.items()
                              if any(pattern in lowered for pattern in patterns))
            for match in ERRNO_PATTERN.finditer(message):
                number = int(match.group(1) or match.group(2))
                if number in ERRNOS:
                    text_errnos.add(ERRNOS[number])
        for category in categories or {"unknown"}:
            result["category_counts"][category] += 1
            result["category_counts_by_event"][kind][category] += 1
        for name in numeric_errnos:
            result["structured_errno_counts"][name] += 1
        for name in text_errnos:
            result["terminal_message_errno_pattern_counts"][name] += 1
    counts = result["event_counts"]
    result["termination_observation"] = (
        "nonzero_exit_with_failed_turn" if exit_code != 0 and counts["turn.failed"] else
        "nonzero_exit_terminal_unknown" if exit_code != 0 else
        "zero_exit_with_completed_turn" if counts["turn.completed"] else
        "zero_exit_completion_unknown")
    return result
