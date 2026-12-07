"""Optional recall policies over the existing scoped personal memory records."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, fields
from fractions import Fraction
from urllib.parse import urlsplit

from .retrieval import Candidate, RetrievalRequest, TaskContext, _terms, _visible, recall
from .store import MemoryRecord

_NUMBER = re.compile(r"#?([1-9][0-9]*)\Z")
_V2_NUMBER = re.compile(r"(?:seq|exp|rel)-([1-9][0-9]*)\Z")
_ISSUE_REF = re.compile(r"(?<![\w#./-])(?:(?P<repo>[\w.-]+(?:/[\w.-]+)+))?#(?P<id>[1-9][0-9]*)\b")
_URL = re.compile(r"https?://[^\s<>\[\]()`\"']+", re.IGNORECASE)
_ISSUE_ROUTES = frozenset({"issue", "issues", "pull", "pulls", "merge_requests"})


@dataclass(frozen=True)
class RecallPolicy:
    prioritize_references: bool = False
    prioritize_conditions: bool = False
    weight_rare_terms: bool = False

    def __post_init__(self):
        if any(type(getattr(self, field.name)) is not bool for field in fields(self)):
            raise ValueError("recall policy settings must be Boolean")

    @classmethod
    def from_dict(cls, value: object) -> RecallPolicy:
        if type(value) is not dict or set(value) != {field.name for field in fields(cls)}:
            raise ValueError("recall policy requires exactly the documented settings")
        return cls(**value)


def _issue_references(text: str, repository: str) -> set[tuple[str, str]]:
    refs: set[tuple[str, str]] = set()
    for match in _URL.finditer(text):
        try:
            path = urlsplit(match[0].rstrip(".,:;!?")).path.strip("/").split("/")
        except ValueError:
            continue
        if len(path) < 4 or path[-2] not in _ISSUE_ROUTES or not _NUMBER.fullmatch(path[-1]):
            continue
        parts = path[:-2]
        if parts[-1] == "-":  # GitLab uses group/project/-/issues/N.
            parts = parts[:-1]
        if len(parts) >= 2:
            refs.add(("/".join(parts).casefold(), path[-1]))
    for match in _ISSUE_REF.finditer(_URL.sub(" ", text)):
        refs.add(((match["repo"] or repository).casefold(), match["id"]))
    return refs


def _is_explicit(record: MemoryRecord, context: TaskContext, refs: set[tuple[str, str]]) -> bool:
    source = record.source
    if source.kind != "task" or not source.task_id or not source.repository:
        return False
    repo, task = source.repository.casefold(), source.task_id.casefold()
    number = _NUMBER.fullmatch(task)
    if number:
        return (repo, number[1]) in refs
    v2_number = _V2_NUMBER.fullmatch(task) if source.reference.startswith("v2:") else None
    if v2_number and (repo, v2_number[1]) in refs:
        return True
    if "#" in task:
        return any((repo, match["id"]) in refs and match["repo"] == repo
                   for match in _ISSUE_REF.finditer(task))
    # A literal ID such as OPS-123 belongs to the current repository's namespace.
    text = _URL.sub(" ", context.objective.casefold())
    return repo == context.repository.casefold() and re.search(
        rf"(?<![\w./#-]){re.escape(task)}(?![\w/-]|\.[\w.-])", text
    ) is not None


def recall_ranked(
    records: Iterable[MemoryRecord], context: TaskContext, *, policy: RecallPolicy, limit: int = 8
) -> RetrievalRequest:
    """Rank the full in-scope bank before applying the existing candidate limit."""
    if type(policy) is not RecallPolicy:
        raise ValueError("recall requires a validated policy")
    if policy == RecallPolicy():
        return recall(records, context, limit=limit)
    if type(limit) is not int or not 1 <= limit <= 32:
        raise ValueError("candidate limit must be between 1 and 32")

    query = _terms("\n".join((context.objective, *(item.text for item in context.evidence))))
    refs = _issue_references(context.objective, context.repository) if policy.prioritize_references else set()
    seen = set()
    frequency = Counter()
    scored = []
    for index, record in enumerate(records):
        if not _visible(record, context) or record.memory_id in seen:
            continue
        seen.add(record.memory_id)
        concepts = _terms(" ".join(record.concepts)) & query
        conditions = _terms(record.applies_when) & query
        matches = concepts | conditions | (_terms(record.rule) & query)
        frequency.update(matches)
        scored.append((index, record, concepts, conditions, matches))

    ranked = []
    for index, record, concepts, conditions, matches in scored:
        direct = int(policy.prioritize_references and _is_explicit(record, context, refs))
        condition_hits = len(conditions) if policy.prioritize_conditions else 0
        rarity = sum(Fraction(1, frequency[word]) for word in matches) if policy.weight_rare_terms else 0
        priority = (-direct, -condition_hits, -rarity, -len(concepts), -len(matches), index)
        ranked.append((priority, Candidate(record, tuple(sorted(matches)))))
    ranked.sort(key=lambda row: row[0])
    return RetrievalRequest(context, tuple(item for _, item in ranked[:limit]))
