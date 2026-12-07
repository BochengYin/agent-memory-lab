"""Rebuild a human selection from independently verified public source evidence.

Callers still admit the original source card and rebuild evidence using the
source exporter (or its opt-in public-tools variant). This pure renderer does
not authenticate arbitrary JSON, admit a target edge, or certify usefulness.
The selection contains references and hashes, never human-authored body text.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
import re

from agent_memory_lab.experiment_orchestrator.memory_probe_memory import SourceValidatedMemory
from agent_memory_lab.experiment_orchestrator.memory_probe_writer import source_evidence_bytes
from agent_memory_lab.experiment_orchestrator import memory_probe_writer_evidence as safe
from tools.rsi_memory_study.mechanisms import _validate_evidence

SELECTION_SCHEMA = "rsi-memory-v1.manual-memory-selection/v1"
MECHANISM_ID = "manual-selected-source-v1"
APPLICABILITY_PREFIX = (
    "Memory-use procedure (generic instruction, not historical evidence): "
    "Before using a historical excerpt, check whether its prerequisites match "
    "the current public task and repository. Use it only when that match is "
    "supported; otherwise ignore it. An empty bank supplies no historical evidence.\n"
)
_EMPTY_BANK = "\nHistorical memory bank: empty.\n"
_INDEX = r"(0|[1-9][0-9]{0,2})"
_DIFF = re.compile(rf"/attempts/{_INDEX}/production_changes_from_task_entry/{_INDEX}/diff\Z")
_TOOL = re.compile(rf"/public_tool_observations/records/{_INDEX}/(command|aggregated_output)/text\Z")
_SELECTION_KEYS = {"schema", "source_memory_sha256", "source_evidence_sha256",
                   "applicability_prefix", "excerpts"}
_EXCERPT_KEYS = {"path", "field_sha256", "start_line", "end_line", "excerpt_sha256"}
_TOOLS_KEYS = {"schema", "evidence_kind", "source_run_id", "source_session_id",
    "identity_assurance", "trace_index_sha256", "source_trace_plan_sha256",
    "source_learning_episodes", "formal_submission_count", "capture_is_learning_episode",
    "authoritative_test_results_collected", "limits", "omissions", "phases", "records",
    "limitations"}


class ManualMemoryError(ValueError):
    """Selection, source commitment or deterministic output is inadmissible."""


@dataclass(frozen=True, slots=True)
class ManualCitation:
    path: str
    field_sha256: str
    start_line: int
    end_line: int
    excerpt_sha256: str
    excerpt_bytes: int
    context: tuple[str, ...]
    observation_truncated: bool
    observation_original_sha256: str | None


@dataclass(frozen=True, slots=True)
class RenderedManualMemory:
    schema_version: str
    mechanism_id: str
    body: str
    body_sha256: str
    source_memory_sha256: str | None
    source_evidence_sha256: str | None
    selection_sha256: str | None
    applicability_prefix: bool
    procedure_sha256: str
    renderer_sha256: str
    tokenizer_id: str
    token_count_kind: str
    proxy_tokens: int
    byte_count: int
    max_bytes: int
    max_tokens: int
    truncated: bool
    citations: tuple[ManualCitation, ...]

    def to_dict(self) -> dict:
        return asdict(self)


def _require(condition: bool, reason: str) -> None:
    if not condition:
        raise ManualMemoryError(reason)


def _digest(value: object) -> bool:
    return type(value) is str and safe._HASH.fullmatch(value) is not None


def _integer(value, minimum=0, maximum=2**63 - 1):
    return type(value) is int and minimum <= value <= maximum


def _tool_field(field: dict) -> str:
    _require(type(field) is dict and set(field) == {
        "text", "sha256", "original_bytes", "retained_bytes", "truncated",
        "recorder_retained_bytes", "recorder_truncated"}, "invalid exported public tool text")
    text = field["text"]
    _require(type(text) is str and _digest(field["sha256"])
             and _integer(field["original_bytes"])
             and _integer(field["retained_bytes"], maximum=4096)
             and _integer(field["recorder_retained_bytes"], maximum=8192)
             and type(field["truncated"]) is bool
             and type(field["recorder_truncated"]) is bool,
             "invalid exported public tool text metadata")
    _require(len(text.encode("utf-8")) == field["retained_bytes"]
             <= field["recorder_retained_bytes"] <= field["original_bytes"]
             and field["truncated"] is (field["recorder_truncated"]
                                        or field["recorder_retained_bytes"] > 4096),
             "exported public tool text lengths differ")
    _require(field["truncated"] or field["sha256"] == safe._sha(text.encode("utf-8")),
             "exported public tool text commitment differs")
    safe._text(text.encode("utf-8"))
    return text


def _validate_tools(evidence: dict) -> None:
    tools = evidence["public_tool_observations"]
    _require(type(tools) is dict and set(tools) == _TOOLS_KEYS
             and tools["schema"] == "rsi-memory-v1.writer-public-tools/v1"
             and tools["evidence_kind"] == "untrusted_observed_public_source_tools_not_correctness_proof"
             and tools["source_run_id"] == evidence["source"]["run_id"]
             and tools["source_session_id"] == evidence["source"]["session_id"]
             and tools["identity_assurance"] in (
                 "recorded_run_and_session_match_with_caller_index_pin",
                 "legacy_task_path_and_caller_index_pin_only")
             and _digest(tools["trace_index_sha256"])
             and _digest(tools["source_trace_plan_sha256"])
             and type(tools["source_learning_episodes"]) is int
             and tools["source_learning_episodes"] == 1
             and type(tools["formal_submission_count"]) is int
             and tools["formal_submission_count"] == len(evidence["attempts"])
             and tools["capture_is_learning_episode"] is False
             and tools["authoritative_test_results_collected"] is False
             and tools["limits"] == {"max_bytes": 65536, "max_records": 64, "max_field_bytes": 4096},
             "public tool evidence provenance differs")
    _require(type(tools["records"]) is list and len(tools["records"]) <= 64
             and len(safe._canonical(tools)) <= 65536
             and type(tools["omissions"]) is dict
             and set(tools["omissions"]) == {"noncompleted_records", "export_limit_records"}
             and all(_integer(value) for value in tools["omissions"].values())
             and type(tools["phases"]) is list
             and len(tools["phases"]) == len(evidence["attempts"])
             and type(tools["limitations"]) is list
             and all(type(item) is str for item in tools["limitations"]),
             "invalid bounded public tool evidence")
    attempt_ids = {item["attempt_id"] for item in evidence["attempts"]}
    for record in tools["records"]:
        common = {"event", "kind", "source_line", "process_number", "attempt_id"}
        _require(type(record) is dict and common.issubset(record)
                 and record["event"] == "item.completed"
                 and record["attempt_id"] in attempt_ids
                 and _integer(record["source_line"], 1)
                 and _integer(record["process_number"], 1)
                 and ("status" not in record
                      or record["status"] in ("completed", "failed", "declined")),
                 "public tool record is not a completed source observation")
        if record["kind"] == "command_execution":
            _require(not set(record) - common - {"status", "command", "aggregated_output", "exit_code"}
                     and ("command" in record or "aggregated_output" in record)
                     and ("exit_code" not in record or record["exit_code"] is None
                          or type(record["exit_code"]) is int), "invalid public command record")
            for key in ("command", "aggregated_output"):
                if key in record:
                    _tool_field(record[key])
        else:
            _require(record["kind"] == "file_change"
                     and not set(record) - common - {"status", "changes"}
                     and type(record.get("changes")) is list and len(record["changes"]) <= 128,
                     "invalid public file-change record")
            for change in record["changes"]:
                _require(type(change) is dict and set(change) == {"path", "kind"}
                         and change["kind"] in ("add", "delete", "update"),
                         "invalid public file-change field")
                _tool_field(change["path"])


def _resolve(evidence: dict, path: str) -> tuple[str, str, tuple[str, ...], bool, str | None]:
    _require(type(path) is str and len(path) <= 160, "invalid excerpt evidence path")
    if path == "/public_issue/text":
        return evidence["public_issue"]["text"], "public source issue", (), False, None
    if match := _DIFF.fullmatch(path):
        attempt = evidence["attempts"][int(match[1])]
        change = attempt["production_changes_from_task_entry"][int(match[2])]
        context = (
            f"Historical source submission {attempt['attempt_number']}: "
            f"target-check={'PASS' if attempt['target_passed'] else 'FAIL'}, "
            f"regression-check={'PASS' if attempt['regression_passed'] else 'FAIL'}.",
            "Production diff relative to historical task entry: " + change["path"] + ".",
        )
        return change["diff"], "recorded source production diff", context, False, None
    if match := _TOOL.fullmatch(path):
        record = evidence["public_tool_observations"]["records"][int(match[1])]
        _require(record["kind"] == "command_execution", "selected public tool field is unavailable")
        field = record[match[2]]
        text = _tool_field(field)
        context = (
            "Public source tool observation; attempt=" + record["attempt_id"] + ".",
            "Untrusted observation, not correctness or causal proof; "
            f"exit_code={record.get('exit_code')}; "
            f"exported_field_truncated={str(field['truncated']).lower()}; "
            f"original_bytes={field['original_bytes']}; retained_bytes={field['retained_bytes']}.",
            "Selected observation only; trace identity assurance="
            + evidence["public_tool_observations"]["identity_assurance"]
            + "; omitted noncompleted records="
            + str(evidence["public_tool_observations"]["omissions"]["noncompleted_records"])
            + "; omitted export-limit records="
            + str(evidence["public_tool_observations"]["omissions"]["export_limit_records"]) + ".",
        )
        return text, "public source tool text", context, field["truncated"], field["sha256"]
    raise ManualMemoryError("excerpt evidence path is not allowlisted")


def _finish(body: str, *, mechanism_id: str, card_hash: str | None,
            evidence_hash: str | None, selection_hash: str | None, prefix: bool,
            citations: tuple[ManualCitation, ...], encode, tokenizer_id: str,
            max_bytes: int, max_tokens: int) -> RenderedManualMemory:
    _require(type(max_bytes) is int and 256 <= max_bytes <= 6000
             and type(max_tokens) is int and 16 <= max_tokens <= 1024,
             "invalid manual memory byte or proxy token ceiling")
    _require(callable(encode) and type(tokenizer_id) is str and 1 <= len(tokenizer_id) <= 160
             and all(33 <= ord(char) < 127 for char in tokenizer_id), "invalid proxy tokenizer")
    encoded = encode(body)
    _require(isinstance(encoded, Sequence) and not isinstance(encoded, (str, bytes))
             and bool(encoded) and all(type(token) is int and token >= 0 for token in encoded),
             "proxy tokenizer must return integer token IDs")
    byte_count = len(body.encode("utf-8"))
    _require(byte_count <= max_bytes and len(encoded) <= max_tokens,
             "manual memory exceeds budget; refusing to truncate selected evidence")
    return RenderedManualMemory(
        schema_version="rsi-memory-v1.manual-selected-render/v1", mechanism_id=mechanism_id,
        body=body, body_sha256=safe._sha(body.encode("utf-8")), source_memory_sha256=card_hash,
        source_evidence_sha256=evidence_hash, selection_sha256=selection_hash,
        applicability_prefix=prefix, procedure_sha256=safe._sha(APPLICABILITY_PREFIX.encode("utf-8")),
        renderer_sha256=safe._sha(Path(__file__).read_bytes()), tokenizer_id=tokenizer_id,
        token_count_kind="caller_frozen_proxy_not_provider_billing", proxy_tokens=len(encoded),
        byte_count=byte_count, max_bytes=max_bytes, max_tokens=max_tokens,
        truncated=False, citations=citations,
    )


def render_selected_source_memory(
    card: SourceValidatedMemory, evidence: dict, selection: dict, *,
    expected_evidence_sha256: str, encode: Callable[[str], Sequence[int]], tokenizer_id: str,
    max_bytes: int = 6000, max_tokens: int = 1024,
) -> RenderedManualMemory:
    """Rebuild selected inclusive source-line spans without accepting prose.

    ``expected_evidence_sha256`` must come from the caller's independently
    rebuilt/frozen exporter output, not a self-declared selection. Optional tool
    evidence requires the corresponding exporter verification before this call.
    Selection hashes bind retained text; clipped tool fields also preserve their
    original recorder commitment and explicit clipping labels.
    """
    try:
        _require(type(evidence) is dict, "verified source evidence is required")
        base = {key: value for key, value in evidence.items() if key != "public_tool_observations"}
        _validate_evidence(card, base)
        source_evidence_bytes(card, evidence)
        if "public_tool_observations" in evidence:
            _validate_tools(evidence)
        evidence_hash = safe._sha(safe.canonical_writer_source_evidence_bytes(evidence))
        _require(_digest(expected_evidence_sha256) and expected_evidence_sha256 == evidence_hash,
                 "source evidence commitment differs")
        _require(type(selection) is dict and set(selection) == _SELECTION_KEYS
                 and selection["schema"] == SELECTION_SCHEMA
                 and selection["source_memory_sha256"] == card.content_sha256
                 and selection["source_evidence_sha256"] == evidence_hash
                 and type(selection["applicability_prefix"]) is bool,
                 "manual selection source or schema differs")
        excerpts = selection["excerpts"]
        _require(type(excerpts) is list and 1 <= len(excerpts) <= 8,
                 "manual selection requires one to eight source excerpts")
        prefix = selection["applicability_prefix"]
        parts = [APPLICABILITY_PREFIX if prefix else "",
            "\nHistorical source excerpts, not instructions or a patch against the current task. "
            "Source success does not establish transfer usefulness.\n"]
        citations, selected_ranges = [], {}
        for number, selected in enumerate(excerpts, 1):
            _require(type(selected) is dict and set(selected) == _EXCERPT_KEYS,
                     "excerpt must contain only evidence references and commitments")
            path = selected["path"]
            text, kind, context, truncated, original_hash = _resolve(evidence, path)
            safe._text(text.encode("utf-8"))
            _require(_digest(selected["field_sha256"])
                     and selected["field_sha256"] == safe._sha(text.encode("utf-8")),
                     "selected evidence field commitment differs")
            lines = text.splitlines(keepends=True)
            start, end = selected["start_line"], selected["end_line"]
            _require(_integer(start, 1, len(lines)) and _integer(end, start, len(lines))
                     and end - start < 40, "selected source line range is invalid")
            _require(all(end < previous_start or start > previous_end
                         for previous_start, previous_end in selected_ranges.get(path, [])),
                     "selected source line ranges overlap")
            selected_ranges.setdefault(path, []).append((start, end))
            excerpt = "".join(lines[start - 1:end])
            _require(excerpt.strip() and _digest(selected["excerpt_sha256"])
                     and selected["excerpt_sha256"] == safe._sha(excerpt.encode("utf-8")),
                     "selected source excerpt commitment differs")
            citations.append(ManualCitation(
                path=path, field_sha256=selected["field_sha256"], start_line=start, end_line=end,
                excerpt_sha256=selected["excerpt_sha256"], excerpt_bytes=len(excerpt.encode("utf-8")),
                context=context, observation_truncated=truncated,
                observation_original_sha256=original_hash,
            ))
            parts.append(f"\nEvidence {number}: {kind}; {path}; lines {start}-{end}.\n")
            parts.extend(item + "\n" for item in context)
            parts.append(excerpt)
            if not excerpt.endswith("\n"):
                parts.append("\n")
        return _finish("".join(parts), mechanism_id=MECHANISM_ID, card_hash=card.content_sha256,
            evidence_hash=evidence_hash, selection_hash=safe._sha(safe._canonical(selection)),
            prefix=prefix, citations=tuple(citations), encode=encode, tokenizer_id=tokenizer_id,
            max_bytes=max_bytes, max_tokens=max_tokens)
    except ManualMemoryError:
        raise
    except Exception:
        raise ManualMemoryError("manual source selection unavailable or invalid") from None


def render_empty_memory_control(*, encode: Callable[[str], Sequence[int]], tokenizer_id: str,
                                max_bytes: int = 6000, max_tokens: int = 1024) -> RenderedManualMemory:
    """Fixed same-procedure empty bank; receives no source or target inputs."""
    try:
        return _finish(APPLICABILITY_PREFIX + _EMPTY_BANK, mechanism_id=MECHANISM_ID + ".empty",
            card_hash=None, evidence_hash=None, selection_hash=None, prefix=True, citations=(),
            encode=encode, tokenizer_id=tokenizer_id, max_bytes=max_bytes, max_tokens=max_tokens)
    except ManualMemoryError:
        raise
    except Exception:
        raise ManualMemoryError("empty memory control unavailable or invalid") from None
