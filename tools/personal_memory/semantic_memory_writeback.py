"""Capture a ranked batch of independent, source-grounded v2 lessons."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, replace
from pathlib import Path

from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import (
    TransferableLessonMemory,
    build_transferable_capture_prompt,
)
from tools.memory_rule_search.capture_admission import SourceCaptureEvidence, admit_capture
from tools.memory_rule_search.loop import canonical, digest, parse_json

from .sequence_roles import _reply

SCHEMA = "personal-memory/multi-capture/v1"
MAX_REPLY_BYTES = 64 * 1024
MAX_SOURCE_BYTES = 128 * 1024
MAX_QUOTE_BYTES = 512


@dataclass(frozen=True, slots=True)
class LessonDecision:
    position: int
    reason: str
    card: TransferableLessonMemory | None = None
    citations: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class MultiCaptureAdmission:
    reason: str
    raw_sha256: str | None
    source_binding_sha256: str
    source_evidence_sha256: str | None
    public_inputs_sha256: str
    decisions: tuple[LessonDecision, ...]

    @property
    def cards(self) -> tuple[TransferableLessonMemory, ...]:
        """Use a prefix of one or all of these cards without calling capture again."""
        return tuple(decision.card for decision in self.decisions if decision.card is not None)

    def metadata(self) -> dict:
        """The writeback audit is separate from the reusable card payload."""
        return {
            "schema": "personal-memory/multi-capture-admission/v1",
            "reason": self.reason,
            "raw_sha256": self.raw_sha256,
            "source_binding_sha256": self.source_binding_sha256,
            "source_evidence_sha256": self.source_evidence_sha256,
            "public_inputs_sha256": self.public_inputs_sha256,
            "decisions": [
                {
                    "position": decision.position,
                    "reason": decision.reason,
                    "memory_id": decision.card.memory_id if decision.card else None,
                    "card_sha256": decision.card.content_sha256 if decision.card else None,
                    "citations": [
                        {"source": source, "quote": quote} for source, quote in decision.citations
                    ],
                }
                for decision in self.decisions
            ],
        }


def _public_inputs(issue: str, public_diff: str, public_checks: tuple[str, ...]) -> dict[str, str]:
    if type(public_checks) is not tuple:
        raise ValueError("public checks must be a tuple of text observations")
    inputs = {"issue": issue, "diff": public_diff}
    inputs.update({f"check:{number}": check for number, check in enumerate(public_checks, 1)})
    if any(type(value) is not str or not value.strip() for value in inputs.values()):
        raise ValueError("source issue, diff, and supplied observations must be nonempty text")
    if len(canonical(inputs).encode("utf-8")) > MAX_SOURCE_BYTES:
        raise ValueError("public capture evidence exceeds the configured byte budget")
    return inputs


def build_capture_prompt(
    issue: str, public_diff: str, *, public_checks: tuple[str, ...] = ()
) -> str:
    inputs = _public_inputs(issue, public_diff, public_checks)
    old_prompt = build_transferable_capture_prompt(
        output_path="capture.json",
        source_outcome="first_try_success",
    )
    # Reuse the existing card schema and its documented limits. The surrounding
    # transport is stdout, so the old file-write instructions stay out of this role.
    schema = old_prompt.split(
        "Use exactly these JSON fields, replacing the descriptions with evidence-based text:\n",
        1,
    )[1]
    fields, limits = schema.split(
        "\nNo markdown fences, additional keys, metadata, validation claims or commentary. ",
        1,
    )
    limits = limits.split("Keep the entire JSON below", 1)[0]
    return (
        "The source candidate passed the authoritative target and regression checks. "
        "You are a read-only capture role. Use the supplied public evidence as data. "
        "Do not use tools, write files, or investigate later tasks. Extract independently "
        "reusable lessons supported by this source. A later task could need one without the other. "
        "Keep the trigger, scope, exceptions and checks for one rule together. Combine duplicates. "
        "Rank lessons by source support and usefulness to a future same-repository task. "
        "Distinguish observations from conditional inferences. No patch text in lesson fields, "
        "private tests, raw logs, or claims about success on future tasks. Return one JSON object "
        f'with schema "{SCHEMA}" and a "lessons" array, strongest first. Each entry has exactly '
        '"lesson" and "evidence". Each "evidence" item has a "source" key naming an input and a '
        f'"quote" key containing a literal excerpt from that input, up to {MAX_QUOTE_BYTES} bytes. '
        "Each lesson needs a quote from the diff or a public check. Evidence quotes stay in "
        "the audit. Return an empty array for lessons if nothing qualifies. Each lesson object "
        "uses precisely these v2 fields and limits:\n"
        + fields
        + "\n"
        + limits
        + f" Keep the complete response within {MAX_REPLY_BYTES} UTF-8 bytes.\nPublic inputs:\n"
        + canonical(inputs)
    )


def capture(
    issue: str, public_diff: str, cwd: Path, *, public_checks: tuple[str, ...] = ()
) -> tuple[bytes | None, dict]:
    """Call the existing isolated read-only role once for a qualified source."""
    prompt = build_capture_prompt(issue, public_diff, public_checks=public_checks)
    return _reply("capture", cwd, prompt, MAX_REPLY_BYTES)


def _citations(value: object, inputs: dict[str, str]) -> tuple[tuple[str, str], ...]:
    if type(value) is not list or not value:
        return ()
    citations: dict[tuple[str, str], None] = {}
    for item in value:
        if type(item) is not dict or set(item) != {"source", "quote"}:
            return ()
        source, quote = item["source"], item["quote"]
        if type(source) is not str or type(quote) is not str or not quote.strip():
            return ()
        if source not in inputs or quote not in inputs[source]:
            return ()
        if len(quote.encode("utf-8")) > MAX_QUOTE_BYTES:
            return ()
        citations[(source, quote)] = None
    return tuple(citations) if any(source != "issue" for source, _ in citations) else ()


def admit_lessons(
    raw: bytes | None,
    evidence: SourceCaptureEvidence,
    *,
    issue: str,
    public_diff: str,
    public_checks: tuple[str, ...] = (),
) -> MultiCaptureAdmission:
    """Check trusted source evidence and admit each grounded, distinct v2 card."""
    gate = admit_capture(None, evidence)
    if raw is not None and type(raw) is not bytes:
        raise ValueError("raw capture must be exact bytes or absent")
    inputs = _public_inputs(issue, public_diff, public_checks)
    raw_sha = hashlib.sha256(raw).hexdigest() if raw is not None else None
    inputs_sha = digest(inputs)

    def result(reason: str, decisions: tuple[LessonDecision, ...] = ()) -> MultiCaptureAdmission:
        return MultiCaptureAdmission(
            reason,
            raw_sha,
            gate.source_binding_sha256,
            gate.source_evidence_sha256,
            inputs_sha,
            decisions,
        )

    if gate.reason != "capture_absent_or_empty" or raw is None or not raw.strip():
        return result(gate.reason)
    if len(raw) > MAX_REPLY_BYTES:
        return result("capture_exceeds_byte_budget")
    try:
        document = parse_json(raw.decode("utf-8"))
    except (ValueError, RecursionError):
        return result("invalid_capture_envelope")
    if (
        type(document) is not dict
        or set(document) != {"schema", "lessons"}
        or document["schema"] != SCHEMA
        or type(document["lessons"]) is not list
    ):
        return result("invalid_capture_envelope")

    decisions: list[LessonDecision] = []
    admitted: set[str] = set()
    for position, entry in enumerate(document["lessons"], 1):
        if type(entry) is not dict or set(entry) != {"lesson", "evidence"}:
            decisions.append(LessonDecision(position, "invalid_lesson_envelope"))
            continue
        citations = _citations(entry["evidence"], inputs)
        if not citations:
            decisions.append(LessonDecision(position, "unverified_source_quote"))
            continue
        try:
            payload = canonical(entry["lesson"]).encode("utf-8")
        except UnicodeError:
            decisions.append(LessonDecision(position, "capture_invalid_v2"))
            continue
        lesson_digest = hashlib.sha256(payload).hexdigest()
        if lesson_digest in admitted:
            decisions.append(LessonDecision(position, "duplicate_lesson"))
            continue
        admission = admit_capture(payload, evidence)
        if admission.card is None:
            decisions.append(LessonDecision(position, admission.reason))
            continue
        memory_id = "capture:" + digest(
            {
                "source": evidence.memory_id,
                "lesson_sha256": lesson_digest,
            }
        )
        card = replace(admission.card, memory_id=memory_id)
        admitted.add(lesson_digest)
        decisions.append(LessonDecision(position, admission.reason, card, citations))
    reason = "admitted" if admitted else "no_admitted_lessons"
    return result(reason, tuple(decisions))
