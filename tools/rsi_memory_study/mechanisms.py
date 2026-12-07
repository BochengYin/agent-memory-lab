"""Deterministic source-only manual memory baselines, not an RSI search.

Callers must first admit the original capture through admit_source_memory and
obtain evidence through build_source_evidence. Rendering a body never grants
admission, changes the source card, or claims that transfer will be useful.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path

from agent_memory_lab.experiment_orchestrator import memory_probe_writer_evidence as safe
from agent_memory_lab.experiment_orchestrator.memory_probe_memory import (
    SourceValidatedMemory,
    render_memory_prompt,
)
from agent_memory_lab.experiment_orchestrator.memory_probe_writer import source_evidence_bytes
from tools.rsi_memory_study.source_evidence import _allowlist

V1_VARIANT_IDS = ("original-card-v1", "successful-diff-v1", "failure-success-diff-v1")
VARIANT_IDS = V1_VARIANT_IDS
ALL_VARIANT_IDS = (
    *V1_VARIANT_IDS, "transferable-lesson-v2", "transferable-lesson-paths-v1",
    "transferable-lesson-parameter-v1",
)
_EVIDENCE_KEYS = {
    "schema_version", "evidence_kind", "source_task_id", "source_memory_sha256", "source",
    "public_issue", "production_diff_allowlist", "attempts", "limitations",
}
_SOURCE_KEYS = {
    "scenario_id", "run_id", "stage", "cell_id", "session_id", "source_revision",
    "source_memory_id", "request_sha256", "stage_plan_sha256", "task_entry_snapshot_sha256",
}
_ATTEMPT_KEYS = {
    "attempt_number", "attempt_id", "candidate_snapshot_sha256", "evaluation_id",
    "target_passed", "regression_passed", "production_changes_from_task_entry",
}
_CHANGE_KEYS = {"path", "before_sha256", "after_sha256", "diff"}
_TRUNCATION_MARKER = "\n[Source payload prefix truncated at the configured memory budget.]\n"
_CONTRAST_MARKER = (
    "\n[Failed source submission prefix truncated; the complete successful submission follows.]\n"
)


class MemoryRenderError(ValueError):
    """Evidence is invalid or a faithful bounded source body cannot be rendered."""


@dataclass(frozen=True, slots=True)
class RenderedMemory:
    schema_version: str
    variant_id: str
    body: str
    body_sha256: str
    source_memory_sha256: str
    source_evidence_sha256: str
    renderer_sha256: str
    tokenizer_id: str
    token_count_kind: str
    proxy_tokens: int
    byte_count: int
    max_bytes: int
    max_tokens: int
    truncated: bool
    payload_total_bytes: int
    payload_retained_bytes: int
    payload_truncated_bytes: int
    payload_total_lines: int
    payload_retained_lines: int
    payload_truncated_lines: int
    recorded_attempt_count: int
    selected_attempt_numbers: tuple[int, ...]
    fully_retained_attempt_numbers: tuple[int, ...]
    partial_attempt_number: int | None
    partial_attempt_prefix_bytes: int
    partial_attempt_prefix_lines: int
    excluded_attempt_count: int
    excluded_change_count: int
    observed_failed_submission: bool

    def to_dict(self) -> dict:
        return asdict(self)


def _require(condition: bool, reason: str) -> None:
    if not condition:
        raise MemoryRenderError(reason)


def _digest(value: object) -> bool:
    return isinstance(value, str) and safe._HASH.fullmatch(value) is not None


def _validate_evidence(card: SourceValidatedMemory, evidence: dict) -> bytes:
    _require(type(card) is SourceValidatedMemory and type(evidence) is dict,
             "renderer requires a validated source card and verified source evidence")
    _require(set(evidence) == _EVIDENCE_KEYS, "unexpected source evidence fields")
    # This binds schema, evidence kind, source task and exact capture hash, and
    # enforces the downstream writer's independent input size ceiling.
    source_evidence_bytes(card, evidence)
    source = evidence["source"]
    _require(type(source) is dict and set(source) == _SOURCE_KEYS,
             "unexpected source provenance fields")
    _require(source["source_revision"] == card.source_revision
             and source["source_memory_id"] == card.memory_id
             and card.memory_id == source["run_id"] + "-memory", "source identity differs")
    for name in ("scenario_id", "run_id", "stage", "cell_id", "session_id"):
        _require(isinstance(source[name], str) and safe._COMPONENT.fullmatch(source[name]),
                 "invalid source provenance identity")
    _require(all(_digest(source[name]) for name in (
        "request_sha256", "stage_plan_sha256", "task_entry_snapshot_sha256",
    )), "invalid source provenance commitment")
    issue = evidence["public_issue"]
    _require(type(issue) is dict and set(issue) == {"text", "sha256"}
             and type(issue["text"]) is str
             and len(issue["text"].encode("utf-8")) <= safe.MAX_ISSUE_BYTES
             and safe._sha(issue["text"].encode("utf-8")) == issue["sha256"],
             "source public issue commitment differs")
    allowed = evidence["production_diff_allowlist"]
    _require(type(allowed) is list, "source production allowlist is invalid")
    _allowlist(tuple(allowed))
    _require(type(evidence["limitations"]) is list
             and all(type(value) is str for value in evidence["limitations"]),
             "invalid source limitations")
    attempts = evidence["attempts"]
    _require(type(attempts) is list and 1 <= len(attempts) <= 3,
             "invalid source history length")
    before_hashes = {}
    for number, attempt in enumerate(attempts, 1):
        _require(type(attempt) is dict and set(attempt) == _ATTEMPT_KEYS,
                 "unexpected source history fields")
        _require(type(attempt["attempt_number"]) is int and attempt["attempt_number"] == number
                 and attempt["attempt_id"] == f"{source['run_id']}-attempt-{number}"
                 and attempt["evaluation_id"] ==
                 f"candidate:{source['run_id']}:task-1:attempt-{number}:evaluation:evidence"
                 and _digest(attempt["candidate_snapshot_sha256"])
                 and all(type(attempt[key]) is bool for key in ("target_passed", "regression_passed")),
                 "source submission provenance differs")
        is_safe = attempt["target_passed"] and attempt["regression_passed"]
        _require(is_safe == (number == len(attempts)), "source success ordering differs")
        changes = attempt["production_changes_from_task_entry"]
        _require(type(changes) is list and len(changes) <= len(allowed),
                 "invalid source production changes")
        seen = set()
        for change in changes:
            _require(type(change) is dict and set(change) == _CHANGE_KEYS,
                     "unexpected source change fields")
            path = change["path"]
            _require(isinstance(path, str) and path in allowed and path not in seen,
                     "source change is not uniquely admitted")
            seen.add(path)
            _require(_digest(change["before_sha256"]) and _digest(change["after_sha256"])
                     and change["before_sha256"] != change["after_sha256"],
                     "source change commitment is invalid")
            _require(before_hashes.setdefault(path, change["before_sha256"]) == change["before_sha256"],
                     "source changes do not share the recorded entry")
            diff = change["diff"]
            _require(type(diff) is str and len(diff.encode("utf-8")) <= safe.MAX_DIFF_BYTES,
                     "source diff exceeds its boundary")
            lines = diff.splitlines()
            _require(len(lines) >= 3 and lines[0] == "--- task-entry/" + path
                     and lines[1] == f"+++ attempt-{number}/" + path
                     and lines[2].startswith("@@ "), "source diff paths or hunk header differ")
            safe._text(diff.encode("utf-8"))
    _require(card.source_outcome ==
             ("first_try_success" if len(attempts) == 1 else "success_after_failure"),
             "source capture outcome differs from history")
    return safe.canonical_writer_source_evidence_bytes(evidence)


def _submission_payload(attempt: dict) -> str:
    parts = []
    number = attempt["attempt_number"]
    parts.append(
        f"Source submission {number}: target-check="
        f"{'PASS' if attempt['target_passed'] else 'FAIL'}, regression-check="
        f"{'PASS' if attempt['regression_passed'] else 'FAIL'}.\n"
        "Production changes below are relative to the historical source task entry.\n"
    )
    changes = attempt["production_changes_from_task_entry"]
    if not changes:
        parts.append("No changes were recorded within the admitted production paths.\n")
    for change in changes:
        parts.append(f"Source production file: {change['path']}\n{change['diff']}")
        if not change["diff"].endswith("\n"):
            parts.append("\n")
    return "".join(parts)


def _fit_prefix(header: str, payload: str, count: Callable[[str], int],
                max_bytes: int, max_tokens: int, *, suffix: str = "",
                marker: str = _TRUNCATION_MARKER) -> tuple[str, str, bool]:
    def fits(text):
        return len(text.encode("utf-8")) <= max_bytes and count(text) <= max_tokens

    full = header + payload + suffix
    if fits(full):
        return full, payload, False
    _require(fits(header + marker + suffix),
             "memory budget cannot preserve the source header and complete successful submission")
    # Tokenization need not be monotonic at every character. Binary search only
    # finds a candidate prefix; the final exact checks remain authoritative.
    low, high = 0, len(payload)
    while low < high:
        middle = (low + high + 1) // 2
        if fits(header + payload[:middle] + marker + suffix):
            low = middle
        else:
            high = middle - 1
    prefix = payload[:low]
    prefix = prefix[:prefix.rfind("\n") + 1] if "\n" in prefix else ""
    while prefix and not fits(header + prefix + marker + suffix):
        prefix = prefix[:prefix[:-1].rfind("\n") + 1]
    body = header + prefix + marker + suffix
    _require(fits(body), "rendered source body exceeds budget")
    return body, prefix, True


def render_memory_variant(
    card: SourceValidatedMemory,
    source_evidence: dict,
    *,
    variant_id: str,
    encode: Callable[[str], Sequence[int]],
    tokenizer_id: str,
    max_bytes: int = 6000,
    max_tokens: int = 1024,
    expected_evidence_sha256: str | None = None,
) -> RenderedMemory:
    """Render one manual baseline with separate capture, evidence and body hashes.

    ``encode`` is the caller's frozen proxy tokenizer, never provider billing.
    This pure rendering function does not replace source admission or verify
    root artifacts itself. Original capture text remains byte-for-byte intact;
    only diff variants may emit an explicitly marked payload prefix.
    """
    try:
        _require(variant_id in V1_VARIANT_IDS, "unknown manual memory variant")
        _require(type(max_bytes) is int and 256 <= max_bytes <= 196608
                 and type(max_tokens) is int and 16 <= max_tokens <= 16384,
                 "invalid memory byte or proxy token ceiling")
        _require(callable(encode) and isinstance(tokenizer_id, str)
                 and 1 <= len(tokenizer_id) <= 160
                 and all(33 <= ord(char) < 127 for char in tokenizer_id), "invalid proxy tokenizer")
        encoded = _validate_evidence(card, source_evidence)
        evidence_hash = safe._sha(encoded)
        if expected_evidence_sha256 is not None:
            _require(_digest(expected_evidence_sha256) and expected_evidence_sha256 == evidence_hash,
                     "source evidence commitment differs")

        def count(text):
            try:
                tokens = encode(text)
                _require(isinstance(tokens, Sequence) and not isinstance(tokens, (str, bytes))
                         and all(type(token) is int and token >= 0 for token in tokens)
                         and (not text or bool(tokens)),
                         "proxy tokenizer must return integer token IDs")
                return len(tokens)
            except MemoryRenderError:
                raise
            except Exception:
                raise MemoryRenderError("proxy tokenizer failed") from None

        attempts = source_evidence["attempts"]
        partial_number, partial_prefix = None, ""
        if variant_id == "original-card-v1":
            body = render_memory_prompt(card)
            _require(len(body.encode("utf-8")) <= max_bytes and count(body) <= max_tokens,
                     "original card exceeds budget; refusing to truncate its scope")
            payload = retained = body
            selected = fully_retained = ()
            truncated = False
        else:
            header = (
                "Reusable public source history; infer applicability from current requirements.\n"
                f"Historical source task: {card.source_task_id}\n"
                f"Historical source revision: {card.source_revision}\n"
                "These are historical production diffs, not a patch against the current task.\n"
                "Source verdicts do not identify hidden assertions; transfer usefulness is unknown.\n\n"
            )
            successful = _submission_payload(attempts[-1])
            last_number = attempts[-1]["attempt_number"]
            if variant_id == "failure-success-diff-v1":
                _require(len((header + successful).encode("utf-8")) <= max_bytes
                         and count(header + successful) <= max_tokens,
                         "contrast budget cannot retain the complete successful submission")
                if len(attempts) == 1:
                    payload = (
                        "No failed evaluator submission was recorded; the first submission passed both checks.\n"
                        + successful
                    )
                    body = header + payload
                    _require(len(body.encode("utf-8")) <= max_bytes and count(body) <= max_tokens,
                             "contrast budget cannot retain the complete successful submission")
                    retained = payload
                    selected = fully_retained = (last_number,)
                    truncated = False
                else:
                    failed = _submission_payload(attempts[-2])
                    failed_number = attempts[-2]["attempt_number"]
                    body, prefix, truncated = _fit_prefix(
                        header, failed, count, max_bytes, max_tokens,
                        suffix=successful, marker=_CONTRAST_MARKER,
                    )
                    payload, retained = failed + successful, prefix + successful
                    selected = ((failed_number,) if prefix else ()) + (last_number,)
                    fully_retained = (last_number,) if truncated else selected
                    if truncated and prefix:
                        partial_number, partial_prefix = failed_number, prefix
            else:
                payload = successful
                body, retained, truncated = _fit_prefix(header, payload, count, max_bytes, max_tokens)
                selected = (last_number,) if retained else ()
                fully_retained = selected if not truncated else ()
                if truncated and retained:
                    partial_number, partial_prefix = last_number, retained
        total_bytes, retained_bytes = len(payload.encode("utf-8")), len(retained.encode("utf-8"))
        total_lines, retained_lines = len(payload.splitlines()), len(retained.splitlines())
        excluded = [attempt for attempt in attempts if attempt["attempt_number"] not in selected]
        return RenderedMemory(
            schema_version="rsi-memory-v1.manual-source-render/v1", variant_id=variant_id,
            body=body, body_sha256=safe._sha(body.encode("utf-8")),
            source_memory_sha256=card.content_sha256, source_evidence_sha256=evidence_hash,
            renderer_sha256=safe._sha(Path(__file__).read_bytes()), tokenizer_id=tokenizer_id,
            token_count_kind="caller_frozen_proxy_not_provider_billing", proxy_tokens=count(body),
            byte_count=len(body.encode("utf-8")), max_bytes=max_bytes, max_tokens=max_tokens,
            truncated=truncated, payload_total_bytes=total_bytes, payload_retained_bytes=retained_bytes,
            payload_truncated_bytes=total_bytes - retained_bytes, payload_total_lines=total_lines,
            payload_retained_lines=retained_lines, payload_truncated_lines=total_lines - retained_lines,
            recorded_attempt_count=len(attempts), selected_attempt_numbers=selected,
            fully_retained_attempt_numbers=fully_retained, partial_attempt_number=partial_number,
            partial_attempt_prefix_bytes=len(partial_prefix.encode("utf-8")),
            partial_attempt_prefix_lines=len(partial_prefix.splitlines()),
            excluded_attempt_count=len(excluded),
            excluded_change_count=sum(len(item["production_changes_from_task_entry"]) for item in excluded),
            observed_failed_submission=len(attempts) > 1,
        )
    except MemoryRenderError:
        raise
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        raise MemoryRenderError("source memory rendering unavailable or invalid") from None
