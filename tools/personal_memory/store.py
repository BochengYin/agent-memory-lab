"""Typed records and transactional storage for a local personal memory library."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from contextlib import closing
from dataclasses import asdict, dataclass, fields
from pathlib import Path


def _text(name: str, value: object, limit: int, *, optional: bool = False) -> None:
    if (
        type(value) is not str
        or (not optional and not value.strip())
        or "\x00" in value
        or len(value.encode("utf-8")) > limit
    ):
        qualifier = "" if optional else " nonempty"
        raise ValueError(f"{name} must be{qualifier} text of at most {limit} bytes")


@dataclass(frozen=True, slots=True)
class MemorySource:
    """Store declared source evidence, including source-task outcomes when applicable."""

    kind: str
    reference: str
    evidence: str
    repository: str | None = None
    revision: str | None = None
    task_id: str | None = None
    target_passed: bool | None = None
    regression_passed: bool | None = None

    def __post_init__(self) -> None:
        if self.kind not in ("user", "repository", "task"):
            raise ValueError("source kind must be user, repository, or task")
        _text("source reference", self.reference, 1024)
        _text("source evidence", self.evidence, 8192)
        metadata = (self.repository, self.revision, self.task_id)
        outcomes = (self.target_passed, self.regression_passed)
        if self.kind == "user":
            if any(value is not None for value in (*metadata, *outcomes)):
                raise ValueError("explicit user evidence cannot declare task or repository evidence")
            return
        _text("source repository", self.repository, 1024)
        _text("source revision", self.revision, 512)
        if self.kind == "repository":
            if self.task_id is not None or any(value is not None for value in outcomes):
                raise ValueError("repository evidence must not declare task outcomes")
            return
        _text("source task ID", self.task_id, 512)
        if self.target_passed is not True or self.regression_passed is not True:
            raise ValueError("task-derived memory requires a source target and regression PASS")

    @classmethod
    def from_dict(cls, data: dict) -> MemorySource:
        required = {"kind", "reference", "evidence"}
        allowed = {field.name for field in fields(cls)}
        if type(data) is not dict or not required <= data.keys() <= allowed:
            raise ValueError("source requires kind, reference, and evidence with declared fields")
        return cls(**data)


@dataclass(frozen=True, slots=True)
class MemoryRecord:
    """A preference, repository convention, or lesson with its applicability bounds."""

    kind: str
    scope: str
    rule: str
    applies_when: str
    avoid_when: str
    verification: str
    concepts: tuple[str, ...]
    source: MemorySource

    def __post_init__(self) -> None:
        if type(self.source) is not MemorySource:
            raise ValueError("a validated memory source is required")
        shape = (self.kind, self.scope, self.source.kind)
        if shape not in (
            ("preference", "personal", "user"),
            ("convention", "repository", "repository"),
            ("convention", "repository", "task"),
            ("lesson", "repository", "task"),
            ("lesson", "transferable", "task"),
        ):
            raise ValueError("invalid combination of memory kind, scope, and source kind")
        _text("rule", self.rule, 4096)
        _text("applies_when", self.applies_when, 4096)
        _text("avoid_when", self.avoid_when, 4096, optional=True)
        _text("verification", self.verification, 4096)
        if type(self.concepts) is not tuple or len(self.concepts) > 32:
            raise ValueError("concepts must be a tuple of at most 32 text entries")
        for concept in self.concepts:
            _text("concept", concept, 256)

    @classmethod
    def from_dict(cls, data: dict) -> MemoryRecord:
        if type(data) is not dict or data.keys() != {field.name for field in fields(cls)}:
            raise ValueError("memory record requires exactly the declared fields")
        if type(data["concepts"]) is not list:
            raise ValueError("concepts must be a JSON array")
        return cls(
            **{
                **data,
                "concepts": tuple(data["concepts"]),
                "source": MemorySource.from_dict(data["source"]),
            }
        )

    def to_dict(self) -> dict:
        return {**asdict(self), "concepts": list(self.concepts)}

    def _document(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, separators=(",", ":"), sort_keys=True)

    @property
    def memory_id(self) -> str:
        return hashlib.sha256(self._document().encode("utf-8")).hexdigest()


class PersonalMemoryStore:
    """One explicitly located, append-only library indexed by record content."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path).absolute()

    def remember(self, record: MemoryRecord) -> str:
        if type(record) is not MemoryRecord:
            raise ValueError("remember requires a validated memory record")
        document = record._document()
        memory_id = hashlib.sha256(document.encode("utf-8")).hexdigest()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.close(os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        except FileExistsError:
            pass
        try:
            with closing(sqlite3.connect(self.path)) as connection, connection:
                connection.execute("BEGIN IMMEDIATE")
                connection.execute(
                    """CREATE TABLE IF NOT EXISTS personal_memory (
                        position INTEGER PRIMARY KEY,
                        memory_id TEXT NOT NULL UNIQUE,
                        document TEXT NOT NULL
                    )"""
                )
                connection.execute(
                    "INSERT INTO personal_memory(memory_id, document) VALUES (?, ?) "
                    "ON CONFLICT(memory_id) DO NOTHING",
                    (memory_id, document),
                )
                stored = connection.execute(
                    "SELECT document FROM personal_memory WHERE memory_id = ?", (memory_id,)
                ).fetchone()
                if stored != (document,):
                    raise ValueError("stored personal memory differs from its content ID")
        except sqlite3.Error as error:
            raise OSError(f"could not write the personal memory store: {error}") from error
        return memory_id

    def records(self) -> tuple[MemoryRecord, ...]:
        if not self.path.exists():
            return ()
        try:
            with closing(sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True)) as connection:
                connection.execute("BEGIN")
                if connection.execute(
                    "SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = 'personal_memory'"
                ).fetchone() is None:
                    return ()
                rows = connection.execute(
                    "SELECT memory_id, document FROM personal_memory ORDER BY position"
                ).fetchall()
        except sqlite3.Error as error:
            raise OSError(f"could not read the personal memory store: {error}") from error

        records = []
        for memory_id, document in rows:
            record = MemoryRecord.from_dict(json.loads(document))
            if record.memory_id != memory_id:
                raise ValueError("stored personal memory differs from its content ID")
            records.append(record)
        return tuple(records)
