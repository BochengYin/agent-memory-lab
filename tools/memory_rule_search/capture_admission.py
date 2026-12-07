"""Admit one raw v2 capture against caller-owned source evidence.

This helper parses bytes of the declared capture file, not a native CLI event
stream. It does not generate lessons, repair model JSON, execute tests, verify
cleanup independently, or establish transfer usefulness. The trusted evaluator
must supply and retain the actual evidence committed by ``evidence_sha256``.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal

from agent_memory_lab.experiment_orchestrator.memory_probe_memory import (
    MAX_FILE_BYTES,
    MemoryCardError,
    SourceOutcome,
    _identifier,
    _outcome,
)
from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import (
    TransferableLessonMemory,
    read_transferable_capture,
)


def _digest(value: object) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True,
                     separators=(",", ":"), allow_nan=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _is_digest(value: object) -> bool:
    return type(value) is str and len(value) == 64 and all(c in "0123456789abcdef" for c in value)


@dataclass(frozen=True, slots=True)
class SourceCaptureEvidence:
    source_task_id: str
    source_run_id: str
    source_revision: str
    source_outcome: SourceOutcome
    target_passed: bool | None
    regression_passed: bool | None
    cleanup_proven: bool | None
    candidate_unchanged: bool | None
    capture_completed: bool | None
    evidence_sha256: str | None

    def __post_init__(self) -> None:
        for name in ("source_task_id", "source_run_id", "source_revision"):
            value = getattr(self, name)
            if type(value) is not str:
                raise ValueError("source identity must contain exact strings")
            _identifier(name, value)
        if type(self.source_outcome) is not str:
            raise ValueError("source outcome must be an exact string")
        _outcome(self.source_outcome)
        for name in ("target_passed", "regression_passed", "cleanup_proven", "candidate_unchanged",
                     "capture_completed"):
            value = getattr(self, name)
            if value is not None and type(value) is not bool:
                raise ValueError("source verdicts must be booleans or unknown")
        if self.evidence_sha256 is not None and not _is_digest(self.evidence_sha256):
            raise ValueError("source evidence must be a lowercase SHA-256 digest or unknown")

    @property
    def source_binding_sha256(self) -> str:
        return _digest({"schema": "memory-rule-search.capture-source/v1", **asdict(self)})

    @property
    def memory_id(self) -> str:
        # A second capture for the same source cannot silently acquire a new
        # identity. The existing writeback helper rejects content conflicts.
        return "capture:" + _digest({
            "source_task_id": self.source_task_id,
            "source_run_id": self.source_run_id,
            "source_revision": self.source_revision,
        })


@dataclass(frozen=True, slots=True)
class CaptureAdmission:
    status: Literal["admitted", "abstained"]
    reason: str
    card: TransferableLessonMemory | None
    raw_sha256: str | None
    raw_bytes: int | None
    source_binding_sha256: str
    source_evidence_sha256: str | None

    def metadata(self) -> dict:
        """Return payload-free binding metadata; card content stays separate."""
        return {
            "schema": "memory-rule-search.capture-admission/v1",
            "status": self.status, "reason": self.reason,
            "memory_id": self.card.memory_id if self.card is not None else None,
            "card_sha256": self.card.content_sha256 if self.card is not None else None,
            "raw_sha256": self.raw_sha256, "raw_bytes": self.raw_bytes,
            "source_binding_sha256": self.source_binding_sha256,
            "source_evidence_sha256": self.source_evidence_sha256,
        }


def admit_capture(raw: bytes | None, evidence: SourceCaptureEvidence) -> CaptureAdmission:
    """Return a strictly validated host-bound card or a fixed-reason abstention.

    Invalid caller types raise ValueError. A source's false/unknown gates,
    missing evidence commitment, missing output or invalid model capture yield
    explicit abstention. Temporary I/O failures propagate as infrastructure
    failures instead of being mislabeled model abstention.
    """
    if type(evidence) is not SourceCaptureEvidence:
        raise ValueError("exact SourceCaptureEvidence is required")
    # Frozen dataclasses can still be forged using object.__setattr__.
    evidence = SourceCaptureEvidence(**asdict(evidence))
    if raw is not None and type(raw) is not bytes:
        raise ValueError("raw capture must be exact bytes or absent")
    raw_sha = hashlib.sha256(raw).hexdigest() if raw is not None else None
    raw_bytes = len(raw) if raw is not None else None

    def result(reason: str, card: TransferableLessonMemory | None = None) -> CaptureAdmission:
        return CaptureAdmission(
            "admitted" if card is not None else "abstained", reason, card,
            raw_sha, raw_bytes, evidence.source_binding_sha256, evidence.evidence_sha256,
        )

    for name, reason in (
        ("target_passed", "source_target_not_proven_pass"),
        ("regression_passed", "source_regression_not_proven_pass"),
        ("cleanup_proven", "source_cleanup_unproven"),
        ("candidate_unchanged", "source_candidate_unchanged_unproven"),
        ("capture_completed", "capture_completion_unproven"),
    ):
        if getattr(evidence, name) is not True:
            return result(reason)
    if evidence.evidence_sha256 is None:
        return result("source_evidence_commitment_missing")
    if raw is None or not raw.strip():
        return result("capture_absent_or_empty")
    if len(raw) > MAX_FILE_BYTES:
        return result("capture_exceeds_existing_file_limit")

    # The original strict parser is the single authority for schema, duplicate
    # keys, Unicode, field/list bounds and caller-owned identity. No regex or
    # JSON extraction salvages a model response into a different submission.
    with TemporaryDirectory(prefix="memory-rule-capture-") as temporary:
        # macOS exposes its owned temp root through /var -> /private/var. Resolve
        # this newly created host directory, never a model-provided path; the
        # existing parser can then retain its no-symlink walk from filesystem /.
        root = Path(temporary).resolve(strict=True)
        descriptor = os.open(root / "capture.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(raw)
        try:
            card = read_transferable_capture(
                root, "capture.json", memory_id=evidence.memory_id,
                source_task_id=evidence.source_task_id, source_revision=evidence.source_revision,
                source_target_passed=True, source_regression_passed=True,
                source_outcome=evidence.source_outcome,
            )
        except MemoryCardError as error:
            if isinstance(error.__cause__, OSError):
                raise OSError("owned capture temporary storage is unavailable") from error
            return result("capture_invalid_v2")
    return result("source_validated_capture", card)
