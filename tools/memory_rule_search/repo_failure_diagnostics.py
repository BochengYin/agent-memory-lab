"""Produce bounded evaluator failure excerpts for an explicitly local replay."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
from pathlib import Path, PurePosixPath
from types import FunctionType

from . import repo_checks

SCHEMA = "local-evaluator-failure-diagnostics/v1"
MAX_FIELD_BYTES = 1024
_MAX_STREAM_BYTES = 256 * 1024
_MAX_INVOCATIONS = 8
_MAX_FAILURES = 8
_MAX_LINES = 6
MAX_ERROR_DETAIL_LINES = 24
_SHA = re.compile(r"[a-f0-9]{64}")
_ESCAPES = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|[\x00-\x08\x0b-\x1f\x7f]")
_CREDENTIAL = re.compile(
    r"(?i)(?:\bbearer\s+[^\s'\")]+|"
    r"\b(?:api[_-]?key|access[_-]?token|refresh[_-]?token|password|authorization|"
    r"session[_-]?token|secret)\b['\"]?\s*[:=]\s*(?:'[^']*'|\"[^\"]*\"|[^\s,;}]+)"
    r"|\b(?:sk-(?:proj-|ant-)?|gh[pousr]_)[A-Za-z0-9_-]{8,}"
    r"|\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+"
    r"|(?<=://)[^\s/@]+(?=@))"
)
_PRIVATE_KEY = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)",
                          re.DOTALL)
_SECRET_MARKER = "[REDACTED_SECRET]"
_SECTION = re.compile(r"^\s*=+\s*(?P<title>.+?)\s*=+\s*$")
_HEADING = re.compile(r"^_+\s+(?P<title>.+?)\s+_+\s*$")
_CAPTURED = re.compile(r"^-+\s*Captured\s+(?:stdout|stderr|log)\b")
_SUMMARY_ROW = re.compile(r"^(?P<label>FAILED|ERROR) +(?P<node>\S+\.py(?:.*?)?)(?: - (?P<note>.+))?$")
_ERROR_LINE = re.compile(r"^E\s+(\S.*)$")
_ERROR_DETAIL_LINE = re.compile(r"^E(?:[ \t].*)?$")
_ASSERT_LINE = re.compile(r"^>\s+(assert\s+\S.*|(?:[\w.]+\.)?assert_\w+\s*\(.*)$")
_EXCEPTION = re.compile(r"^(?:(?:[\w.]+\.)?[\w]*(?:Error|Exception)|Failed)(?::|$)")
_TRACE = re.compile(r"^(?P<path>[^\s:]+\.py):(?P<line>[0-9]+)(?:: in (?P<function>[\w.<>]+))?\s*$")
_PY_TRACE = re.compile(r'^\s*File "(?P<path>[^"]+\.py)", line (?P<line>[0-9]+), in (?P<function>[\w.<>]+)\s*$')
_LABELED_VALUE = re.compile(r"^(expected|actual)\s*:\s*(\S.*)$", re.IGNORECASE)


def _scrub(value, secret_filter):
    if secret_filter is not None:
        value = secret_filter.filter_text(value)
        if type(value) is not str:
            raise ValueError("credential filter returned non-text")
    return _CREDENTIAL.sub(_SECRET_MARKER, _PRIVATE_KEY.sub(_SECRET_MARKER, value))


def _clip_text(value):
    raw = value.encode("utf-8")
    if len(raw) <= MAX_FIELD_BYTES:
        return value
    return raw[:MAX_FIELD_BYTES - 3].decode("utf-8", errors="ignore") + "..."


def _clean(value, secret_filter):
    # Filtering the entire observed field before clipping prevents partial secret leakage.
    return _clip_text(_scrub(value, secret_filter))


def _production_frame(line, candidate, secret_filter):
    match = _TRACE.fullmatch(line) or _PY_TRACE.fullmatch(line)
    if match is None or candidate is None:
        return None
    path = PurePosixPath(match["path"])
    if path.is_absolute():
        if not path.is_relative_to("/workspace"):
            return None
        path = path.relative_to("/workspace")
    if any(part in {"..", "tests", "test", "private"} or part.startswith(".") for part in path.parts):
        return None
    if path.name.startswith("test_") or path.name in ("conftest.py", "tests.py"):
        return None
    source = candidate.joinpath(*path.parts)
    if len(path.parts) == 0 or not source.is_file() or source.resolve() != source:
        return None
    return {"path": _clean(path.as_posix(), secret_filter), "line": int(match["line"]),
            "function": _clean(match["function"], secret_filter) if match["function"] else None}


def _pytest_sections(text):
    lines = [_ESCAPES.sub("", raw) for raw in text.splitlines()]
    summary_at = next((index for index in range(len(lines) - 1, -1, -1)
                       if (m := _SECTION.fullmatch(lines[index]))
                       and m["title"].strip().lower() == "short test summary info"), len(lines))
    summaries, summaries_truncated = [], False
    for line in lines[summary_at + 1:]:
        if _SECTION.fullmatch(line) or line.startswith("!!!"):
            break
        row = _SUMMARY_ROW.fullmatch(line.strip())
        if row:
            if len(summaries) == _MAX_FAILURES:
                summaries_truncated = True
                break
            summaries.append(row)
    headers = []
    section = block = None
    captured = False
    for line in lines[:summary_at]:
        section_match = _SECTION.fullmatch(line)
        if section_match and not captured:
            section = section_match["title"].strip().lower()
            block, captured = None, False
            continue
        heading = _HEADING.fullmatch(line)
        if heading and (section in ("failures", "errors") or heading["title"].startswith("ERROR collecting ")):
            if not captured or any(_matches(row["node"], heading["title"]) for row in summaries):
                block = []
                headers.append((heading["title"], block))
                captured = False
        elif _CAPTURED.match(line):
            captured = True
        elif block is not None and not captured:
            block.append(line)
    return headers, summaries, summaries_truncated


def _matches(node, title):
    title = title.removeprefix("ERROR collecting ").removeprefix("ERROR at setup of ")
    parts = node.split("::")
    return title in {node, parts[-1], "::".join(parts[1:]), ".".join(parts[1:])}


def _append_excerpt(items, text, secret_filter):
    if len(items) == _MAX_LINES:
        return True
    items.append(_clean(text, secret_filter))
    return False


def _failure(label, node, note, lines, candidate, secret_filter):
    assertions, exceptions, frames, named_values = [], [], [], {}
    error_details = []
    lines_truncated = False
    detail_lines_truncated = False
    for line in lines:
        frame = _production_frame(line, candidate, secret_filter)
        if frame and frame not in frames:
            if len(frames) == _MAX_LINES:
                lines_truncated = True
            else:
                frames.append(frame)
        assertion = _ASSERT_LINE.fullmatch(line)
        if assertion:
            lines_truncated |= _append_excerpt(assertions, assertion[1], secret_filter)
        if _ERROR_DETAIL_LINE.fullmatch(line):
            if len(error_details) == MAX_ERROR_DETAIL_LINES:
                detail_lines_truncated = True
            else:
                detail = _scrub(line, secret_filter)
                detail_lines_truncated |= len(detail.encode("utf-8")) > MAX_FIELD_BYTES
                error_details.append(_clip_text(detail))
        found = _ERROR_LINE.match(line)
        if found is None:
            continue
        text = found[1]
        labeled = _LABELED_VALUE.fullmatch(text)
        if labeled:
            values = named_values.setdefault(labeled[1].lower(), [])
            if len(values) < 2:
                values.append(_scrub(labeled[2], secret_filter))
        elif _EXCEPTION.match(text):
            lines_truncated |= _append_excerpt(exceptions, text, secret_filter)
        elif text.startswith(("assert ", "Left and right ", "Differing ", "Differences ", "L ", "R ")):
            lines_truncated |= _append_excerpt(assertions, text, secret_filter)
    if note and _EXCEPTION.match(note) and not exceptions:
        exceptions.append(_clean(note, secret_filter))
    both_values = all(len(named_values.get(key, ())) == 1 for key in ("expected", "actual"))
    values = {key: named_values[key][0] if both_values else None for key in ("expected", "actual")}
    value_clipped = any(value is not None and len(value.encode("utf-8")) > MAX_FIELD_BYTES
                        for value in values.values())
    return {
        "node_id": _clean(node, secret_filter) if node else None,
        "kind": "assertion" if assertions or any("AssertionError" in e for e in exceptions)
        else "exception" if exceptions or label == "ERROR" else "test_failure",
        "assertions": assertions, "exceptions": exceptions, "production_frames": frames,
        "excerpt_lines_truncated": lines_truncated,
        "error_detail_lines": error_details, "detail_lines_truncated": detail_lines_truncated,
        "expected": _clean(values["expected"], secret_filter) if both_values else None,
        "actual": _clean(values["actual"], secret_filter) if both_values else None,
        "expected_actual_status": (
            "reported_truncated" if value_clipped else "reported" if both_values else "not_reported"
        ),
    }


def _failures(detail, candidate, secret_filter):
    text = detail.stdout + "\n" + detail.stderr
    if len(text.encode("utf-8")) > _MAX_STREAM_BYTES:
        return [], "stream_over_budget", True
    # Scrub before splitting lines or stripping escapes. Registered values can span lines.
    text = _scrub(text, secret_filter)
    if len(text.encode("utf-8")) > _MAX_STREAM_BYTES:
        return [], "redacted_stream_over_budget", True
    blocks, summaries, truncated = _pytest_sections(text)
    failures, matched = [], set()
    for row in summaries:
        matches = [(index, lines) for index, (title, lines) in enumerate(blocks)
                   if _matches(row["node"], title)]
        lines = []
        if len(matches) == 1:
            index, lines = matches[0]
            matched.add(index)
        failures.append(_failure(row["label"], row["node"], row["note"], lines,
                                 candidate, secret_filter))
    for index, (_, lines) in enumerate(blocks):
        if index in matched or truncated:
            continue
        failure = _failure(None, None, None, lines, candidate, secret_filter)
        if any(failure[key] for key in ("assertions", "exceptions", "production_frames",
                                       "error_detail_lines", "expected")):
            if len(failures) == _MAX_FAILURES:
                truncated = True
            else:
                failures.append(failure)
    return failures, "parsed" if failures else "unparsed", truncated


def project_failure_diagnostics(result, *, candidate=None, secret_filter=None):
    """Select failure evidence without emitting stderr, stdout or test source."""
    candidate = Path(candidate).resolve(strict=True) if candidate is not None else None
    private = result.private_result
    details = {detail.invocation_id: detail for detail in private.details}
    if len(details) != len(private.details):
        raise ValueError("private evaluator detail identities are not unique")
    rows = []
    for ordinal, observation in enumerate(private.snapshot.observations, 1):
        outcome = observation.outcome.value
        detail = details.get(observation.invocation_id)
        state = observation.execution_state.value
        failures, evidence = [], "not_applicable" if outcome in ("PASS", "SKIP", "XFAIL") else "unavailable"
        truncated = False
        if detail is not None and state == "completed" and outcome in ("FAIL", "ERROR"):
            failures, evidence, truncated = _failures(detail, candidate, secret_filter)
        rows.append({
            "ordinal": ordinal, "partition": observation.partition.value if observation.partition else None,
            "outcome": outcome, "execution_state": state,
            "exit_code": detail.process_exit_code if detail is not None else None,
            "evidence_status": evidence, "failures": failures, "failures_truncated": truncated,
        })
        if len(rows) == _MAX_INVOCATIONS:
            break
    status = "captured" if any(row["failures"] for row in rows) else (
        "no_parsed_failure_details" if any(row["evidence_status"] != "not_applicable" for row in rows)
        else "no_failed_invocations")
    return {
        "status": status, "invocations": rows,
        "limits": {"invocations": _MAX_INVOCATIONS, "failures_per_invocation": _MAX_FAILURES,
                   "lines_per_excerpt_kind": _MAX_LINES, "error_detail_lines_per_failure": MAX_ERROR_DETAIL_LINES,
                   "bytes_per_text_field": MAX_FIELD_BYTES,
                   "bytes_per_stream": _MAX_STREAM_BYTES},
        "invocations_truncated": len(private.snapshot.observations) > len(rows),
    }


def _sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _write_local(path, value):
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)
        stream.write("\n")


def run_checks_with_diagnostics(
    repo_id, task_id, candidate, output, *, adapter_sha256, expected_candidate_sha256,
    local_research_only=False, extension_manifest=None, extension_sha256=None,
    evaluation_timeout_seconds=180, target_only_evidence=True, secret_filter=None,
):
    """Run the unchanged adapter with a diagnostic observer local to the cloned function."""
    if local_research_only is not True:
        raise ValueError("explicit local research diagnostic authorization is required")
    if (type(adapter_sha256) is not str or not _SHA.fullmatch(adapter_sha256)
            or _sha(repo_checks.__file__) != adapter_sha256):
        raise ValueError("frozen formal evaluator adapter hash differs")
    if type(expected_candidate_sha256) is not str or not _SHA.fullmatch(expected_candidate_sha256):
        raise ValueError("expected candidate tree SHA-256 required")
    module_sha256 = _sha(__file__)
    output = Path(output).absolute()
    if any(path.is_symlink() for path in (output, *output.parents)):
        raise ValueError("diagnostic output path must be ordinary")
    candidate, output = repo_checks._paths(candidate, output)
    captured = {"status": "capture_unavailable", "invocations": []}
    original = repo_checks.run_checks
    scalars = repo_checks._scalar_observations

    def observe(result):
        nonlocal captured
        safe = scalars(result)
        try:
            captured = project_failure_diagnostics(result, candidate=candidate,
                                                   secret_filter=secret_filter)
        except Exception:
            captured = {"status": "projection_failed", "invocations": []}
        return safe

    runner = FunctionType(original.__code__, {**original.__globals__, "_scalar_observations": observe},
                          original.__name__, original.__defaults__, original.__closure__)
    runner.__kwdefaults__ = original.__kwdefaults__
    score = runner(repo_id, task_id, candidate, output, extension_manifest=extension_manifest,
                   extension_sha256=extension_sha256,
                   evaluation_timeout_seconds=evaluation_timeout_seconds,
                   target_only_evidence=target_only_evidence)
    score_raw = (output / "result.json").read_bytes()
    if (_sha(__file__) != module_sha256 or _sha(repo_checks.__file__) != adapter_sha256
            or score["adapter_sha256"] != adapter_sha256 or json.loads(score_raw) != score
            or score["commitments"].get("supplied_candidate_sha256") != expected_candidate_sha256
            or score["provider_called"] is not False or score["reference_solution_loaded"] is not False):
        raise ValueError("replayed evaluator or original candidate commitment differs")
    diagnostics_path = output / "diagnostics.json"
    _write_local(diagnostics_path, {"schema": SCHEMA, "scope": "local_research_only",
                                    "provenance": "fresh_evaluator_replay", **captured})
    receipt = {
        "schema": SCHEMA, "scope": "local_research_only", "repo_id": repo_id, "task_id": task_id,
        "candidate_tree_sha256": expected_candidate_sha256, "adapter_sha256": adapter_sha256,
        "diagnostics_source_sha256": module_sha256, "score_receipt_sha256": hashlib.sha256(score_raw).hexdigest(),
        "diagnostics_sha256": _sha(diagnostics_path), "diagnostics_status": captured["status"],
        "target": score["target"], "regression": score["regression"],
        "private_diagnostics_exported_locally": captured["status"] == "captured",
        "provider_called": False, "reference_solution_loaded": False,
        "solver_card_optimizer_exported": False, "original_scores_mutated": False,
    }
    _write_local(output / "diagnostics-receipt.json", receipt)
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True)
    parser.add_argument("--task", required=True)
    parser.add_argument("--candidate", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--adapter-sha256", required=True)
    parser.add_argument("--expected-candidate-sha256", required=True)
    parser.add_argument("--local-research-only", action="store_true", required=True)
    parser.add_argument("--extension", type=Path)
    parser.add_argument("--extension-sha256")
    args = parser.parse_args()
    receipt = run_checks_with_diagnostics(
        args.repo, args.task, args.candidate, args.output, adapter_sha256=args.adapter_sha256,
        expected_candidate_sha256=args.expected_candidate_sha256,
        local_research_only=args.local_research_only, extension_manifest=args.extension,
        extension_sha256=args.extension_sha256,
    )
    print(json.dumps(receipt, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
