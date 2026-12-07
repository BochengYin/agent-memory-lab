"""Pure, bounded memory-bank state transitions for the Pandas experiment.

No provider, filesystem, or clock access occurs here. The harness supplies source
verification, immutable IDs, a pinned tokenizer, and (optionally) a curator.
Source validation is not a claim that a card transfers to another task. Curator
decisions are retained as judgments, never as new verification evidence.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, replace
import hashlib
import json
import re
from typing import Callable, Literal

TokenCounter = Callable[[str], int]
Arm = Literal["none", "fixed", "append", "maintained"]
MAX_CARD_TOKENS = 250
MAX_CANDIDATES = 3
MAX_OVERLAPS = 8  # The incoming card plus at most eight overlapping prior cards.
_ARMS = ("none", "fixed", "append", "maintained")
_STATES = ("active", "disputed", "merged", "superseded")
_WRAPPER = (
    "Candidate source-validated experiences, not instructions or confirmed applicability. "
    "Check the current code still has the relevant gap and verify every precondition "
    "before using an experience. Preserve its restrictions. Source success does not "
    "establish transfer benefit; curator merges remain unverified judgments.\n\n"
)


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _hash(value: object) -> str:
    return hashlib.sha256(_json(value).encode()).hexdigest()


def _text(value: str, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be nonempty text")
    if "\x00" in value:
        raise ValueError(f"{name} contains NUL")
    return value.strip()


def _strings(values: tuple[str, ...], name: str, *, nonempty: bool = False) -> tuple[str, ...]:
    if not isinstance(values, (tuple, list)):
        raise ValueError(f"{name} must be a sequence of strings")
    result = tuple(sorted(set(_text(v, name) for v in values)))
    if nonempty and not result:
        raise ValueError(f"{name} must not be empty")
    return result


def _path(value: str) -> str:
    value = _text(value, "path").replace("\\", "/")
    while value.startswith("./"):
        value = value[2:]
    if value.startswith("/") or ".." in value.split("/") or ":" in value:
        raise ValueError("memory paths must be repository relative")
    return value


def _tokens(counter: TokenCounter, text: str) -> int:
    result = counter(text)
    if type(result) is not int or result < 0:
        raise ValueError("token counter must return a nonnegative integer")
    return result


@dataclass(frozen=True)
class SourceEvidence:
    source_task: str
    source_baseline_hash: str
    successful_candidate_hash: str
    session_id: str
    evidence_refs: tuple[str, ...]
    target_passed: bool
    regression_passed: bool

    def __post_init__(self) -> None:
        for name in ("source_task", "session_id"):
            object.__setattr__(self, name, _text(getattr(self, name), name))
        for name in ("source_baseline_hash", "successful_candidate_hash"):
            value = getattr(self, name)
            if not isinstance(value, str) or not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", value):
                raise ValueError(f"{name} must be a pinned hex digest")
        if self.target_passed is not True or self.regression_passed is not True:
            raise ValueError("only target-and-regression-passing sources can enter memory")
        object.__setattr__(self, "evidence_refs", _strings(self.evidence_refs, "evidence_refs", nonempty=True))


@dataclass(frozen=True)
class MemoryCard:
    id: str
    repo: str
    upstream_revision: str
    paths: tuple[str, ...]
    symbols: tuple[str, ...]
    trigger_keywords: tuple[str, ...]
    preconditions: tuple[str, ...]
    observed_failed_attempt: str | None
    correction: str
    preserve: tuple[str, ...]
    avoid: tuple[str, ...]
    sources: tuple[SourceEvidence, ...]
    validation_status: str = "source_validated"

    def __post_init__(self) -> None:
        for name in ("id", "repo", "upstream_revision", "correction"):
            object.__setattr__(self, name, _text(getattr(self, name), name))
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", self.id):
            raise ValueError("card ID must be a controller-assigned simple stable identifier")
        object.__setattr__(self, "paths", tuple(sorted(set(_path(p) for p in self.paths))))
        for name in ("symbols", "preconditions", "preserve", "avoid"):
            object.__setattr__(self, name, _strings(getattr(self, name), name, nonempty=name != "symbols"))
        if not self.paths and not self.symbols:
            raise ValueError("a card needs at least one exact path or symbol")
        keywords = tuple(sorted(set(word for term in self.trigger_keywords
                                    for word in re.findall(r"[a-z0-9]+", term.lower()))))
        if not 3 <= len(keywords) <= 8:
            raise ValueError("trigger_keywords must contain 3–8 distinct normalized words")
        object.__setattr__(self, "trigger_keywords", keywords)
        if self.observed_failed_attempt is not None:
            object.__setattr__(self, "observed_failed_attempt", _text(self.observed_failed_attempt, "observed_failed_attempt"))
        sources = tuple(self.sources)
        if not sources or any(type(source) is not SourceEvidence for source in sources):
            raise ValueError("cards require verified SourceEvidence records")
        object.__setattr__(self, "sources", tuple(sorted(set(sources), key=lambda s: _json(asdict(s)))))
        if self.validation_status != "source_validated":
            raise ValueError("transfer or curator validation cannot be promoted automatically")

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> MemoryCard:
        data = dict(data)
        data["sources"] = tuple(SourceEvidence(**source) for source in data["sources"])
        return cls(**data)

    @property
    def content_sha256(self) -> str:
        return _hash(self.to_dict())


def render_card(card: MemoryCard) -> str:
    """Include all restrictions; never silently truncate an oversized card."""
    return "\n".join((
        f"Card: {card.id}",
        f"Source IDs: {', '.join(sorted(set(s.source_task for s in card.sources)))}",
        f"Scope: {card.repo}@{card.upstream_revision}; paths={', '.join(card.paths)}; symbols={', '.join(card.symbols)}",
        f"Preconditions (check): {'; '.join(card.preconditions)}",
        f"Observed failed attempt: {card.observed_failed_attempt or 'not observed; do not infer one'}",
        f"Correction: {card.correction}",
        f"Preserve: {'; '.join(card.preserve)}",
        f"Avoid: {'; '.join(card.avoid)}",
    ))


def validate_card(card: MemoryCard, token_count: TokenCounter) -> int:
    if type(card) is not MemoryCard:
        raise TypeError("expected a MemoryCard")
    size = _tokens(token_count, render_card(card))
    if size > MAX_CARD_TOKENS:
        raise ValueError(f"card exceeds {MAX_CARD_TOKENS} rendered proxy tokens")
    return size


@dataclass(frozen=True)
class PublicMemoryQuery:
    repo: str
    upstream_revision: str
    paths: tuple[str, ...]
    symbols: tuple[str, ...]
    keywords: tuple[str, ...]

    def __post_init__(self) -> None:
        for name in ("repo", "upstream_revision"):
            object.__setattr__(self, name, _text(getattr(self, name), name))
        object.__setattr__(self, "paths", tuple(sorted(set(_path(p) for p in self.paths))))
        object.__setattr__(self, "symbols", _strings(self.symbols, "symbols"))
        object.__setattr__(self, "keywords", tuple(sorted(set(
            word for term in self.keywords for word in re.findall(r"[a-z0-9]+", term.lower())))))

    @classmethod
    def from_description(cls, *, repo: str, upstream_revision: str, description: str) -> PublicMemoryQuery:
        """Extract explicit public interfaces; narrative words are never symbols.

        FeatureBench describes paths under /testbed; the runtime may call the
        same root /workspace. These two explicit roots map to repository paths.
        URL text contributes neither paths, symbols nor trigger keywords.
        """
        clean = re.sub(r"\b[A-Za-z][A-Za-z0-9+.-]*://[^\s`<>\"'\])]+", " ", description)
        path_pattern = (r"(?<![\w./\\])(?:(?:/(?:testbed|workspace)/)(?:[\w.-]+[/\\])*"
                        r"|(?:\./)?(?:[\w.-]+[/\\])+)[\w.-]+\.[A-Za-z0-9]+")
        paths = tuple(re.sub(r"^/(?:testbed|workspace)/", "", path)
                      for path in re.findall(path_pattern, clean))
        # Neither file-path pieces nor unsupported absolute roots are symbols.
        identifier_text = re.sub(path_pattern, " ", clean)
        identifier_text = re.sub(r"(?<![\w])/(?:[^\s`<>\"'\])]+)", " ", identifier_text)
        symbols = set(re.findall(
            r"(?<![\w.])[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)+(?![\w.])",
            identifier_text))
        # Public class/def stubs need not be syntactically executable Python.
        scopes: list[tuple[int, str]] = []
        for match in re.finditer(r"(?m)^([ \t]*)(?:async\s+)?(?:class|def)\s+([A-Za-z_]\w*)", identifier_text):
            indent, name = len(match.group(1).expandtabs(8)), match.group(2)
            while scopes and scopes[-1][0] >= indent:
                scopes.pop()
            symbols.add(name)
            symbols.add(".".join([scope[1] for scope in scopes] + [name]))
            scopes.append((indent, name))
        # A code-form call is explicit; a backticked narrative word alone is not.
        snippets = re.findall(r"```[^\n]*\n(.*?)```", identifier_text, flags=re.S)
        snippets += re.findall(r"(?<!`)`([^`\n]+)`(?!`)", identifier_text)
        for snippet in snippets:
            symbols.update(re.findall(r"(?<![\w.])([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*)\s*\(", snippet))
        return cls(repo, upstream_revision, paths, tuple(symbols), (clean,))


@dataclass(frozen=True)
class StoredCard:
    card: MemoryCard
    state: str = "active"
    version: int = 1
    maintenance_status: str = "unmodified"

    def __post_init__(self) -> None:
        if type(self.card) is not MemoryCard or self.state not in _STATES:
            raise ValueError("invalid stored card")
        if type(self.version) is not int or self.version < 1:
            raise ValueError("card version must be positive")


@dataclass(frozen=True)
class BankEvent:
    event_id: str
    operation: str
    input_card_hashes: tuple[tuple[str, str], ...]
    before_sha256: str
    after_sha256: str
    changes: tuple[str, ...]
    previous_entries: tuple[StoredCard, ...]
    resulting_entries: tuple[StoredCard, ...]
    # Raw curator request/decision are canonical JSON, hence immutable as stored.
    curator_records: tuple[str, ...] = ()


@dataclass(frozen=True)
class BankSnapshot:
    arm: Arm
    entries: tuple[StoredCard, ...] = ()
    history: tuple[BankEvent, ...] = ()

    def __post_init__(self) -> None:
        if self.arm not in _ARMS:
            raise ValueError("unknown memory arm")
        object.__setattr__(self, "entries", tuple(self.entries))
        object.__setattr__(self, "history", tuple(self.history))
        if len({entry.card.id for entry in self.entries}) != len(self.entries):
            raise ValueError("card IDs must be unique in a bank")
        if self.arm == "none" and self.entries:
            raise ValueError("none cannot carry memory")

    @property
    def content_sha256(self) -> str:
        """Memory content digest excludes audit history, including ignored writes."""
        return _hash({"arm": self.arm, "entries": [asdict(entry) for entry in self.entries]})

    @property
    def audit_sha256(self) -> str:
        return _hash(self.to_dict())

    def to_dict(self) -> dict:
        return {"schema_version": "pandas-memory-bank/v1", **asdict(self)}

    @classmethod
    def from_dict(cls, data: dict) -> BankSnapshot:
        if data.get("schema_version") != "pandas-memory-bank/v1":
            raise ValueError("unknown bank schema")
        def entry(raw: dict) -> StoredCard:
            return StoredCard(**{**raw, "card": MemoryCard.from_dict(raw["card"])})
        history = tuple(BankEvent(**{**event,
            "input_card_hashes": tuple(tuple(pair) for pair in event["input_card_hashes"]),
            "changes": tuple(event["changes"]),
            "previous_entries": tuple(entry(item) for item in event["previous_entries"]),
            "resulting_entries": tuple(entry(item) for item in event["resulting_entries"]),
            "curator_records": tuple(event.get("curator_records", ())),
        }) for event in data["history"])
        return cls(data["arm"], tuple(entry(item) for item in data["entries"]), history)


@dataclass(frozen=True)
class RetrievalDecision:
    card_id: str
    reason: str
    score: float
    symbol_hit: bool
    path_hit: bool
    keyword_hits: int


@dataclass(frozen=True)
class RetrievalResult:
    query: PublicMemoryQuery
    bank_sha256: str
    selected_ids: tuple[str, ...]
    decisions: tuple[RetrievalDecision, ...]
    body: str
    body_sha256: str
    tokens: int
    timing: str = "session_start"

    @property
    def abstain(self) -> bool:
        return not self.selected_ids

    def to_dict(self) -> dict:
        return {**asdict(self), "abstain": self.abstain}


def _score(card: MemoryCard, query: PublicMemoryQuery) -> tuple[float, bool, bool, int]:
    symbol_hit = bool(set(card.symbols) & set(query.symbols))
    path_hit = bool(set(card.paths) & set(query.paths))
    keyword_hits = len(set(card.trigger_keywords) & set(query.keywords))
    return 4 * symbol_hit + 2 * path_hit + keyword_hits / len(card.trigger_keywords), symbol_hit, path_hit, keyword_hits


def retrieve(bank: BankSnapshot, query: PublicMemoryQuery, token_count: TokenCounter,
             *, max_cards: int = 3, token_budget: int = 1200) -> RetrievalResult:
    if type(max_cards) is not int or not 0 <= max_cards <= 3:
        raise ValueError("R0 permits at most three cards")
    if type(token_budget) is not int or not 0 <= token_budget <= 1200:
        raise ValueError("R0 permits at most 1200 injection tokens")
    decisions, eligible = [], []
    for entry in bank.entries:
        card = entry.card
        score, symbol_hit, path_hit, hits = _score(card, query)
        reason = ("wrong_repo" if card.repo != query.repo else
                  "wrong_revision" if card.upstream_revision != query.upstream_revision else
                  entry.state if entry.state != "active" else
                  "scope_gate_failed" if not (symbol_hit or (path_hit and hits >= 2)) else "eligible")
        decision = RetrievalDecision(card.id, reason, score, symbol_hit, path_hit, hits)
        if reason == "eligible":
            eligible.append((decision, card))
        else:
            decisions.append(decision)
    selected, body, total = [], "", 0
    for decision, card in sorted(eligible, key=lambda pair: (-pair[0].score, pair[1].id)):
        validate_card(card, token_count)
        trial = (_WRAPPER if not body else body + "\n\n") + render_card(card)
        size = _tokens(token_count, trial)
        reason = "card_limit" if len(selected) >= max_cards else "token_budget" if size > token_budget else "selected"
        decisions.append(replace(decision, reason=reason))
        if reason == "selected":
            selected.append(card.id)
            body, total = trial, size
    return RetrievalResult(query, bank.content_sha256, tuple(selected),
                           tuple(sorted(decisions, key=lambda d: d.card_id)), body,
                           hashlib.sha256(body.encode()).hexdigest(), total)


@dataclass(frozen=True)
class CuratorRequest:
    new_card: MemoryCard
    overlapping_cards: tuple[MemoryCard, ...]


@dataclass(frozen=True)
class CuratorDecision:
    action: Literal["KEEP", "MERGE", "FLAG_CONFLICT"]
    card_ids: tuple[str, ...] = ()
    merged_card: MemoryCard | None = None
    rationale: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "card_ids", tuple(self.card_ids))


Curator = Callable[[CuratorRequest], CuratorDecision]


class CuratorExecutionAborted(RuntimeError):
    """Infrastructure/cleanup failure that must stop all subsequent provider work."""


def initialize_bank(arm: Arm, seed_cards: tuple[MemoryCard, ...], token_count: TokenCounter) -> BankSnapshot:
    if arm not in _ARMS:
        raise ValueError("unknown memory arm")
    if len(seed_cards) > MAX_CANDIDATES:
        raise ValueError("one seed source yields at most three cards")
    for card in seed_cards:
        validate_card(card, token_count)
    return BankSnapshot(arm, () if arm == "none" else tuple(StoredCard(card) for card in seed_cards))


def _same_content(left: MemoryCard, right: MemoryCard) -> bool:
    def content(card: MemoryCard) -> dict:
        return {key: value for key, value in card.to_dict().items() if key not in ("id", "sources")}
    return content(left) == content(right)


def _merged_sources(cards: tuple[MemoryCard, ...]) -> tuple[SourceEvidence, ...]:
    return tuple(sorted(set(source for card in cards for source in card.sources), key=lambda s: _json(asdict(s))))


def _validate_decision(request: CuratorRequest, decision: CuratorDecision, token_count: TokenCounter) -> None:
    if type(decision) is not CuratorDecision or decision.action not in ("KEEP", "MERGE", "FLAG_CONFLICT"):
        raise ValueError("unknown curator decision")
    available = {card.id: card for card in request.overlapping_cards}
    if len(set(decision.card_ids)) != len(decision.card_ids) or not set(decision.card_ids) <= available.keys():
        raise ValueError("curator referred to unprovided or duplicate cards")
    if decision.action == "KEEP":
        if decision.card_ids or decision.merged_card is not None:
            raise ValueError("KEEP must not alter cards")
        return
    if not decision.card_ids or not decision.rationale.strip():
        raise ValueError("curation must identify prior cards and record rationale")
    participants = (request.new_card,) + tuple(available[card_id] for card_id in decision.card_ids)
    # Different prerequisites must remain separate, even if vocabulary overlaps.
    if any(card.preconditions != request.new_card.preconditions for card in participants):
        raise ValueError("different preconditions must remain separate")
    if decision.action == "FLAG_CONFLICT":
        if decision.merged_card is not None:
            raise ValueError("conflict isolation cannot manufacture a merged card")
        return
    merged = decision.merged_card
    if type(merged) is not MemoryCard or merged.id != request.new_card.id:
        raise ValueError("merge must use the controller-assigned incoming card ID")
    validate_card(merged, token_count)
    if merged.repo != request.new_card.repo or merged.upstream_revision != request.new_card.upstream_revision:
        raise ValueError("merge cannot change repo or upstream revision")
    for name in ("paths", "symbols"):
        if any(not set(getattr(merged, name)) <= set(getattr(card, name)) for card in participants):
            raise ValueError("merge cannot broaden scope")
    for name in ("preconditions", "preserve", "avoid"):
        if not set().union(*(set(getattr(card, name)) for card in participants)) <= set(getattr(merged, name)):
            raise ValueError("merge cannot omit prerequisites or restrictions")
    if set(merged.sources) != set(_merged_sources(participants)):
        raise ValueError("merge must preserve exactly the supplied source evidence")
    failures = {card.observed_failed_attempt for card in participants if card.observed_failed_attempt}
    if any(failure not in (merged.observed_failed_attempt or "") for failure in failures):
        raise ValueError("merge must preserve observed failure evidence")


def accumulate(bank: BankSnapshot, candidate_cards: tuple[MemoryCard, ...], *, event_id: str,
               token_count: TokenCounter, write_enabled: bool = True,
               curator: Curator | None = None) -> BankSnapshot:
    """Replay a common candidate feed without mutation; rejected curation keeps originals.

    Frozen arms and probes receive an audit event but retain the same memory hash.
    No card is admitted on target failure. The caller constructs SourceEvidence
    only after checking its authoritative evaluator and provenance records.
    """
    event_id = _text(event_id, "event_id")
    if any(event.event_id == event_id for event in bank.history):
        raise ValueError("event IDs are single use; do not silently replay a write")
    cards = tuple(candidate_cards)
    if len(cards) > MAX_CANDIDATES or len({card.id for card in cards}) != len(cards):
        raise ValueError("one source feed permits at most three distinct cards")
    for card in cards:
        validate_card(card, token_count)
    entries, changes, records = list(bank.entries), [], []
    if not write_enabled or bank.arm in ("none", "fixed"):
        changes.append("probe_write_disabled" if not write_enabled else f"{bank.arm}_write_ignored")
    else:
        if {card.id for card in cards} & {entry.card.id for entry in entries}:
            raise ValueError("incoming controller card IDs must be new")
        for card in cards:
            if bank.arm == "append":
                entries.append(StoredCard(card))
                changes.append(f"appended:{card.id}")
                continue
            duplicate = next((entry for entry in entries if entry.state == "active" and _same_content(entry.card, card)), None)
            if duplicate:
                merged = replace(duplicate.card, sources=_merged_sources((duplicate.card, card)))
                try:
                    validate_card(merged, token_count)
                except ValueError:
                    entries.append(StoredCard(card))
                    changes.append(f"duplicate_provenance_budget_keep:{card.id}")
                else:
                    entries[entries.index(duplicate)] = replace(duplicate, card=merged, version=duplicate.version + 1,
                                                               maintenance_status="exact_duplicate_sources_merged")
                    changes.append(f"duplicate_sources:{card.id}->{duplicate.card.id}")
                continue
            query = PublicMemoryQuery(card.repo, card.upstream_revision, card.paths, card.symbols, card.trigger_keywords)
            overlaps = tuple(entry.card for entry in sorted(entries, key=lambda e: (-_score(e.card, query)[0], e.card.id))
                             if entry.state == "active" and entry.card.repo == card.repo
                             and entry.card.upstream_revision == card.upstream_revision
                             and (set(entry.card.paths) & set(card.paths) or set(entry.card.symbols) & set(card.symbols)))[:MAX_OVERLAPS]
            if not overlaps or curator is None:
                entries.append(StoredCard(card))
                changes.append(f"kept:{card.id}:" + ("no_overlap" if not overlaps else "no_curator"))
                continue
            request = CuratorRequest(card, overlaps)
            decision = None
            try:
                decision = curator(request)
                record = {"request": asdict(request), "decision": asdict(decision)}
                _validate_decision(request, decision, token_count)
            except CuratorExecutionAborted:
                # An unproven cleanup cannot be treated as a harmless bad merge.
                # Preserve the caller's immutable bank and stop before more cards.
                raise
            except Exception as error:
                records.append(_json({"request": asdict(request), "decision": asdict(decision) if type(decision) is CuratorDecision else None,
                                      "validation": "rejected", "error": f"{type(error).__name__}: {error}"[:1000]}))
                entries.append(StoredCard(card))
                changes.append(f"curation_rejected_keep:{card.id}")
                continue
            records.append(_json({**record, "validation": "structural_only_not_semantic"}))
            if decision.action == "KEEP":
                entries.append(StoredCard(card))
            else:
                state = "disputed" if decision.action == "FLAG_CONFLICT" else "merged"
                entries = [replace(entry, state=state, version=entry.version + 1,
                                   maintenance_status="curator_judgment_unverified")
                           if entry.card.id in decision.card_ids else entry for entry in entries]
                entries.append(StoredCard(card if state == "disputed" else decision.merged_card,
                                          state="disputed" if state == "disputed" else "active",
                                          maintenance_status="curator_judgment_unverified"))
            changes.append(f"{decision.action.lower()}:{card.id}")
    after = BankSnapshot(bank.arm, tuple(entries), bank.history)
    event = BankEvent(event_id, "candidate_feed", tuple((card.id, card.content_sha256) for card in cards),
                      bank.content_sha256, after.content_sha256, tuple(changes), bank.entries,
                      after.entries, tuple(records))
    return replace(after, history=bank.history + (event,))
