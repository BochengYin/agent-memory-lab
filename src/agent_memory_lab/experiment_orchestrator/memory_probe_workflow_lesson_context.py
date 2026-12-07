"""Immutable, source-derived context for a separately admitted workflow.

This object does not admit source history or prove delivery. Those facts must
be joined to its sealed manifest and actual native input observations.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import re


CONTEXT_SCHEMA = "rsi-memory-v1.workflow-lesson-context/v1"
MANIFEST_SCHEMA = "rsi-memory-v1.workflow-lesson-context-manifest/v1"
DELIVERY_SCHEMA = "rsi-memory-v1.workflow-context-native-input/v1"
VARIANT_ID = "transferable-lesson-v2"
MAX_BODY_BYTES = 6000
MAX_PROXY_TOKENS = 2048
CONTEXT_PREFIX = "\n\n[Transferable source lesson: v1]\n"
CONTEXT_SUFFIX = "\n[/Transferable source lesson: v1]"
EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()
_HASH = re.compile(r"[a-f0-9]{64}")
_COMPONENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")


def _sha(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def canonical_sha256(value: object) -> str:
    return _sha(json.dumps(value, ensure_ascii=False, sort_keys=True,
                           separators=(",", ":"), allow_nan=False))


def context_definition() -> dict:
    """Finite framing contract; no caller-supplied prompt or formatter."""
    return {
        "schema": "rsi-memory-v1.workflow-lesson-context-definition/v1",
        "variant_id": VARIANT_ID,
        "frame_prefix_sha256": _sha(CONTEXT_PREFIX),
        "frame_suffix_sha256": _sha(CONTEXT_SUFFIX),
        "max_body_bytes": MAX_BODY_BYTES,
        "max_proxy_tokens": MAX_PROXY_TOKENS,
        "selection": "existing_default_public_concept_overlap",
        "delivery_scope": "native_argument_inclusion",
        "provider_user_message_observation": "not_observed",
        "model_application": "unknown",
    }


@dataclass(frozen=True, slots=True, kw_only=True)
class WorkflowLessonContext:
    mode: str
    selection_status: str
    public_task_sha256: str
    manifest_path: str
    manifest_sha256: str
    body: str | None
    bank_sha256: str | None
    selected_memory_ids: tuple[str, ...]
    selected_card_sha256s: tuple[str, ...]
    source_admission_sha256: str | None
    render_metadata_sha256: str | None

    def __post_init__(self) -> None:
        hashes = (self.public_task_sha256, self.manifest_sha256)
        if not all(type(v) is str and _HASH.fullmatch(v) for v in hashes):
            raise ValueError("workflow context requires exact SHA commitments")
        if (type(self.manifest_path) is not str
                or not re.fullmatch(r"workflow-contexts/[A-Za-z0-9][A-Za-z0-9_.-]{0,127}/manifest.json",
                                    self.manifest_path)):
            raise ValueError("workflow context manifest path differs")
        if (type(self.selected_memory_ids) is not tuple
                or type(self.selected_card_sha256s) is not tuple
                or len(self.selected_memory_ids) != len(self.selected_card_sha256s)
                or len(self.selected_memory_ids) > 2
                or not all(type(v) is str and _COMPONENT.fullmatch(v) for v in self.selected_memory_ids)
                or not all(type(v) is str and _HASH.fullmatch(v) for v in self.selected_card_sha256s)
                or len(set(self.selected_memory_ids)) != len(self.selected_memory_ids)
                or len(set(self.selected_card_sha256s)) != len(self.selected_card_sha256s)):
            raise ValueError("workflow context selected identities differ")
        optional_hashes = (self.bank_sha256, self.source_admission_sha256,
                           self.render_metadata_sha256)
        if type(self.mode) is not str or type(self.selection_status) is not str:
            raise ValueError("workflow context state must be explicit")
        if self.mode == "none":
            valid = (self.selection_status == "not_assigned" and self.body is None
                     and not self.selected_memory_ids and all(v is None for v in optional_hashes))
        elif self.mode == "lesson":
            valid = all(type(v) is str and _HASH.fullmatch(v) for v in optional_hashes)
            if self.selection_status == "selected":
                valid = (valid and type(self.body) is str and bool(self.body.strip())
                         and "\x00" not in self.body and len(self.body.encode("utf-8")) <= MAX_BODY_BYTES
                         and bool(self.selected_memory_ids))
            else:
                valid = (valid and self.selection_status == "abstained" and self.body is None
                         and not self.selected_memory_ids)
        else:
            valid = False
        if not valid:
            raise ValueError("workflow context mode, selection and body disagree")

    @property
    def frame_text(self) -> str:
        return "" if self.body is None else CONTEXT_PREFIX + self.body + CONTEXT_SUFFIX

    @property
    def body_sha256(self) -> str:
        return _sha(self.body or "")

    def metadata(self) -> dict:
        """Return commitments only, never the lesson body or delivery claims."""
        return {
            "schema": CONTEXT_SCHEMA,
            "mode": self.mode,
            "selection_status": self.selection_status,
            "assigned": self.mode == "lesson",
            "selected": self.selection_status == "selected",
            "public_task_sha256": self.public_task_sha256,
            "manifest_path": self.manifest_path,
            "manifest_sha256": self.manifest_sha256,
            "variant_id": VARIANT_ID if self.mode == "lesson" else None,
            "body_sha256": self.body_sha256,
            "body_bytes": len((self.body or "").encode("utf-8")),
            "context_sha256": _sha(self.frame_text),
            "context_bytes": len(self.frame_text.encode("utf-8")),
            "bank_sha256": self.bank_sha256,
            "selected_memory_ids": list(self.selected_memory_ids),
            "selected_card_sha256s": list(self.selected_card_sha256s),
            "source_admission_sha256": self.source_admission_sha256,
            "render_metadata_sha256": self.render_metadata_sha256,
            "definition_sha256": canonical_sha256(context_definition()),
            "delivery_scope": "native_argument_inclusion",
            "provider_user_message_observation": "not_observed",
            "model_application": "unknown",
        }
