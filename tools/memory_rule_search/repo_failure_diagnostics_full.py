"""Preserve observed, authorized assertion and error evidence in local diagnostics."""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from hashlib import sha256
from pathlib import Path
from types import FunctionType

from tools.personal_memory.full_validation_projection import redact_text

from . import repo_failure_diagnostics as legacy

SCHEMA = "local-evaluator-failure-diagnostics/full-v1"
MAX_STREAM_BYTES = 16 * 1024 * 1024
MAX_PROJECTION_BYTES = 32 * 1024 * 1024
LEGACY_SOURCE_SHA256 = "83b601bb7a84c5078c2c16b69e0f070468e743c6816a8922a3de17fe4c22fe3b"
_FAILED = {"FAIL", "ERROR"}


def _clone(function, **overrides):
    copy = FunctionType(function.__code__, {**function.__globals__, **overrides},
                        function.__name__, function.__defaults__, function.__closure__)
    copy.__kwdefaults__ = function.__kwdefaults__
    return copy


def _failure(node, note, lines, *, stream):
    assertions, details, exceptions = [], [], []
    values = {"expected": [], "actual": []}
    for line in lines:
        assertion = legacy._ASSERT_LINE.fullmatch(line)
        if assertion:
            assertions.append(assertion[1])
        if legacy._ERROR_DETAIL_LINE.fullmatch(line):
            details.append(line)
        rendered = legacy._ERROR_LINE.fullmatch(line)
        if rendered is None:
            continue
        text = rendered[1]
        labeled = legacy._LABELED_VALUE.fullmatch(text)
        if labeled:
            values[labeled[1].lower()].append(labeled[2])
        elif legacy._EXCEPTION.match(text):
            exceptions.append(text)
        elif text.startswith(("assert ", "Left and right ", "Differing ", "Differences ", "L ", "R ")):
            assertions.append(text)
    if note and legacy._EXCEPTION.match(note) and note not in exceptions:
        exceptions.append(note)
    if not (assertions or details or exceptions):
        return None
    present = sum(len(group) == 1 for group in values.values())
    return {
        "stream": stream,
        "node_sha256": sha256(node.encode("utf-8")).hexdigest() if node else None,
        "kind": "assertion" if assertions or any("AssertionError" in e for e in exceptions)
        else "exception" if exceptions else "test_failure",
        "assertions": assertions,
        "exceptions": exceptions,
        "error_detail_lines": details,
        "expected": values["expected"][0] if len(values["expected"]) == 1 else None,
        "actual": values["actual"][0] if len(values["actual"]) == 1 else None,
        "expected_actual_status": "ambiguous" if any(len(group) > 1 for group in values.values())
        else ("not_reported", "one_reported", "both_reported")[present],
    }


def _titles(node):
    parts = node.split("::")
    return {node, parts[-1], "::".join(parts[1:]), ".".join(parts[1:])} - {""}


def _title(label):
    return label.removeprefix("ERROR collecting ").removeprefix("ERROR at setup of ")


def _sections(text):
    lines = text.splitlines()
    summary_at = next((index for index in range(len(lines) - 1, -1, -1)
                       if (match := legacy._SECTION.fullmatch(lines[index]))
                       and match["title"].strip().lower() == "short test summary info"), len(lines))
    summary = []
    for line in lines[summary_at + 1:]:
        if legacy._SECTION.fullmatch(line) or line.startswith("!!!"):
            break
        if row := legacy._SUMMARY_ROW.fullmatch(line.strip()):
            summary.append(row)
    summary_titles = {alias for row in summary for alias in _titles(row["node"])}
    blocks, section, block, captured = [], None, None, False
    for line in lines[:summary_at]:
        delimiter = legacy._SECTION.fullmatch(line)
        if delimiter and not captured:
            section = delimiter["title"].strip().lower()
            block = None
            continue
        heading = legacy._HEADING.fullmatch(line)
        if heading and (section in ("failures", "errors") or heading["title"].startswith("ERROR collecting ")):
            name = _title(heading["title"])
            if not captured or name in summary_titles:
                block = []
                blocks.append((name, block))
                captured = False
        elif legacy._CAPTURED.match(line):
            captured = True
        elif block is not None and not captured:
            block.append(line)
    return blocks, summary


def _stream(text, stream, secret_filter):
    if len(text.encode("utf-8")) > MAX_STREAM_BYTES:
        return [], {f"{stream}_byte_budget_exceeded"}
    text = redact_text(text, secret_filter=secret_filter)
    if len(text.encode("utf-8")) > MAX_STREAM_BYTES:
        return [], {f"{stream}_redacted_byte_budget_exceeded"}
    blocks, summary = _sections(text)
    by_title = defaultdict(list)
    for index, (title, _) in enumerate(blocks):
        by_title[title].append(index)
    matches = [sorted(index for title in _titles(row["node"]) for index in by_title[title]) for row in summary]
    claims = Counter(index for indexes in matches for index in indexes)
    failures, bound, reasons = [], set(), set()
    for row, indexes in zip(summary, matches, strict=True):
        if len(indexes) == 1 and claims[indexes[0]] == 1:
            index = indexes[0]
            bound.add(index)
            lines = blocks[index][1]
        else:
            lines = []
            reasons.add("ambiguous_failure_block_binding" if indexes else "failure_block_not_observed")
        failure = _failure(row["node"], row["note"], lines, stream=stream)
        if failure is not None:
            failures.append(failure)
    for index, (_, lines) in enumerate(blocks):
        if index not in bound and (failure := _failure(None, None, lines, stream=stream)) is not None:
            failures.append(failure)
    return failures, reasons


def _size(rows):
    # The writer emits indented JSON. The small reserved envelope covers its schema and flags.
    return len(json.dumps({"invocations": rows}, ensure_ascii=False, indent=2).encode("utf-8")) + 4096


def project_failure_diagnostics(result, *, candidate=None, secret_filter=None):
    """Extract only marked assertion/error texts from observed evaluator output."""
    private = result.private_result
    details = {detail.invocation_id: detail for detail in private.details}
    if len(details) != len(private.details):
        raise ValueError("private evaluator detail identities are not unique")
    rows, incomplete = [], set()
    for ordinal, observation in enumerate(private.snapshot.observations, 1):
        detail = details.get(observation.invocation_id)
        outcome = observation.outcome.value
        state = observation.execution_state.value
        failures, reasons = [], set()
        if outcome in _FAILED:
            if state != "completed" or detail is None:
                reasons.add("completed_failed_invocation_detail_unavailable")
            else:
                for stream in ("stdout", "stderr"):
                    captured, missing = _stream(getattr(detail, stream), stream, secret_filter)
                    failures.extend(captured)
                    reasons.update(missing)
                if not failures:
                    reasons.add("authorized_failure_text_not_observed")
        elif state != "completed":
            reasons.add("invocation_execution_incomplete")
        incomplete.update(reasons)
        rows.append({
            "ordinal": ordinal, "partition": observation.partition.value if observation.partition else None,
            "outcome": outcome, "execution_state": state,
            "exit_code": detail.process_exit_code if detail is not None else None,
            "evidence_status": "incomplete" if reasons else "parsed" if failures else "not_applicable",
            "incomplete_reasons": sorted(reasons), "failures": failures,
        })
    if _size(rows) > MAX_PROJECTION_BYTES:
        incomplete.add("diagnostics_byte_budget_exceeded")
        for row in rows:
            if row["failures"]:
                row["failures"] = []
                row["evidence_status"] = "incomplete"
                row["incomplete_reasons"].append("diagnostics_byte_budget_exceeded")
        if _size(rows) > MAX_PROJECTION_BYTES:
            rows = []
    status = "captured" if any(row["failures"] for row in rows) else (
        "no_parsed_failure_details" if incomplete else "no_failed_invocations")
    return {
        "status": status, "invocations": rows, "projection_complete": not incomplete,
        "incomplete_reasons": sorted(incomplete),
        "provenance_scope": "marked_assertion_and_error_text_from_observed_adapter_streams_only",
        "upstream_stream_integrity_proven": False,
        "limits": {"bytes_per_stream": MAX_STREAM_BYTES, "projected_invocation_bytes": MAX_PROJECTION_BYTES},
    }


def run_checks_with_diagnostics(
    repo_id, task_id, candidate, output, *, adapter_sha256, expected_candidate_sha256,
    local_research_only=False, extension_manifest=None, extension_sha256=None,
    evaluation_timeout_seconds=180, target_only_evidence=True, secret_filter=None,
):
    """Inherit the legacy adapter/receipt gates with an isolated replacement projector."""
    if sha256(Path(legacy.__file__).read_bytes()).hexdigest() != LEGACY_SOURCE_SHA256:
        raise ValueError("legacy diagnostic adapter source changed")
    completeness = {"projection_complete": False, "incomplete_reasons": ["capture_unavailable"]}

    def write_local(path, value):
        if path.name == "diagnostics.json":
            completeness["projection_complete"] = value.get("projection_complete") is True
            completeness["incomplete_reasons"] = value.get("incomplete_reasons", [value["status"]])
            value = {**value, **completeness}
        elif path.name == "diagnostics-receipt.json":
            value = {**value, **completeness, "projection_legacy_source_sha256": LEGACY_SOURCE_SHA256}
        legacy._write_local(path, value)

    run = _clone(legacy.run_checks_with_diagnostics, __file__=__file__, SCHEMA=SCHEMA,
                 project_failure_diagnostics=project_failure_diagnostics, _write_local=write_local)
    receipt = run(repo_id, task_id, candidate, output, adapter_sha256=adapter_sha256,
                  expected_candidate_sha256=expected_candidate_sha256, local_research_only=local_research_only,
                  extension_manifest=extension_manifest, extension_sha256=extension_sha256,
                  evaluation_timeout_seconds=evaluation_timeout_seconds, target_only_evidence=target_only_evidence,
                  secret_filter=secret_filter)
    return {**receipt, **completeness, "projection_legacy_source_sha256": LEGACY_SOURCE_SHA256}
