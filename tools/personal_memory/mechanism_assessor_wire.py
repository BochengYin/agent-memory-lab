"""Use request-local aliases for assessor output while retaining exact card identity."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field

from .retrieval import Candidate, RetrievalRequest, TaskContext, _assessments, _digest, _object
from .store import MemoryRecord

SCHEMA = "personal-memory/assessor-alias-wire/v1"
_ALIAS_INSTRUCTIONS = (
    " The candidate memory_id values are short request-local aliases such as M01. "
    "Copy each exact alias, including its letter and digits, into the corresponding decision. "
    "Use the single top-level request_sha256 from this input."
)


@dataclass(frozen=True)
class _AliasRecord:
    original: MemoryRecord
    memory_id: str

    def __getattr__(self, name):
        return getattr(self.original, name)


@dataclass(frozen=True)
class _AliasCandidate:
    record: _AliasRecord
    matches: tuple[str, ...]


@dataclass(frozen=True)
class AliasRequest:
    """Present short identifiers to the assessor and recover the same canonical decisions."""

    canonical: RetrievalRequest
    candidates: tuple[_AliasCandidate, ...] = field(init=False)

    def __post_init__(self):
        if (type(self.canonical) is not RetrievalRequest
                or type(self.canonical.candidates) is not tuple
                or len(self.canonical.candidates) > 32
                or any(type(row) is not Candidate for row in self.canonical.candidates)):
            raise ValueError("an alias request must use a bounded canonical retrieval request")
        ids = [row.record.memory_id for row in self.canonical.candidates]
        if len(ids) != len(set(ids)):
            raise ValueError("canonical candidates must have distinct memory identities")
        object.__setattr__(self, "candidates", tuple(
            _AliasCandidate(_AliasRecord(row.record, f"M{index:02d}"), row.matches)
            for index, row in enumerate(self.canonical.candidates, 1)
        ))

    @property
    def context(self) -> TaskContext:
        return self.canonical.context

    @property
    def require_transfer_contract(self) -> bool:
        return self.canonical.require_transfer_contract

    def _aliases(self) -> dict[str, str]:
        return {row.record.memory_id: row.record.original.memory_id for row in self.candidates}

    def _wire_input(self) -> dict:
        value = self.canonical.judge_input()
        del value["request_sha256"]
        value["instructions"] += _ALIAS_INSTRUCTIONS
        for alias, row in zip(self.candidates, value["candidates"], strict=True):
            row["memory_id"] = alias.record.memory_id
        return value

    def _wire_sha256(self, wire_input: dict) -> str:
        return _digest({
            "schema": SCHEMA,
            "canonical_request_sha256": self.canonical.request_sha256,
            "aliases": self._aliases(),
            "input": wire_input,
        })

    @property
    def request_sha256(self) -> str:
        return self._wire_sha256(self._wire_input())

    def judge_input(self) -> dict:
        wire_input = self._wire_input()
        return {"request_sha256": self._wire_sha256(wire_input), **wire_input}

    def binding(self) -> dict:
        return {
            "schema": SCHEMA,
            "canonical_request_sha256": self.canonical.request_sha256,
            "wire_request_sha256": self.request_sha256,
            "aliases": self._aliases(),
        }

    def normalize(self, batch: object) -> dict:
        """Fail closed on any mismatched identifier or malformed assessment."""
        batch = _object(batch, {"request_sha256", "decisions"}, "wire assessment batch")
        # The canonical shape and byte limits apply equally to the short identifiers.
        reviewed = _assessments(self, batch)
        aliases = self._aliases()
        return {
            "request_sha256": self.canonical.request_sha256,
            "decisions": [{**deepcopy(row), "memory_id": aliases[alias]}
                          for alias, row in reviewed.items()],
        }
