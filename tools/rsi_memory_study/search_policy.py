"""Pure policy for a bounded, development-only memory mechanism search.

This module never calls a model or executes a task. Runtime adapters must verify
the observations supplied to selection, including observed identity, effective
budget, evaluator semantics and memory delivery. A sealed plan is a content
commitment, not a runtime attestation. All proposal invocations, including failed
ones, must be recorded; check ``remaining_proposals`` before invoking a provider.
The ledger covers proposer usage; execution adapters must separately account for
all source, capture, writer and reader runs. Selection makes no cost-gain claim.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json
import math
import re


PROPOSAL_SCHEMA = "rsi-memory-v1.proposal/v1"
FEEDBACK_SCHEMA = "rsi-memory-v1.search-feedback/v1"
VARIANT_IDS = ("original-card-v1", "successful-diff-v1", "failure-success-diff-v1")
MAX_PROPOSAL_BYTES = 4096
REASON_CODES = frozenset({
    "proposal_invalid_json", "proposal_too_large", "proposal_schema", "unsupported_variant",
    "duplicate_proposal", "proposer_failed", "comparison_plan_mismatch",
    "comparison_candidate_mismatch", "comparison_cases_mismatch", "evaluation_mismatch",
    "run_validity_unproven", "unknown_budgeted_completion", "delivery_unproven",
    "cleanup_unproven", "incomparable", "zero_retention_opportunities", "retention_loss",
    "development_loss", "none_baseline_loss", "no_development_gain",
    "all_development_failed", "development_gain",
    "render_rejected", "budget_reservation_failed", "runtime_seal_mismatch",
})
_HASH = re.compile(r"[0-9a-f]{64}\Z")
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,159}\Z")
_USAGE = ("requests", "input_tokens", "output_tokens", "elapsed_seconds", "cost_usd")


class SearchPolicyError(ValueError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def _require(condition, code="invalid_policy_input"):
    if not condition:
        raise SearchPolicyError(code)


def _hash(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                    ensure_ascii=False, allow_nan=False).encode()).hexdigest()


def _identifier(value):
    _require(type(value) is str and bool(_ID.fullmatch(value)))


def _digest(value):
    _require(type(value) is str and bool(_HASH.fullmatch(value)))


def validate_proposal(document: dict) -> dict:
    _require(type(document) is dict and set(document) == {"schema", "variant_id"}
             and document["schema"] == PROPOSAL_SCHEMA, "proposal_schema")
    _require(type(document["variant_id"]) is str and document["variant_id"] in VARIANT_IDS,
             "unsupported_variant")
    return {"schema": PROPOSAL_SCHEMA, "variant_id": document["variant_id"]}


def parse_proposal(raw: bytes) -> dict:
    _require(type(raw) is bytes, "proposal_invalid_json")
    _require(len(raw) <= MAX_PROPOSAL_BYTES, "proposal_too_large")
    def pairs(items):
        result = {}
        for key, value in items:
            _require(key not in result, "proposal_invalid_json")
            result[key] = value
        return result
    def constant(value):
        raise SearchPolicyError("proposal_invalid_json")
    try:
        document = json.loads(raw.decode("utf-8"), object_pairs_hook=pairs, parse_constant=constant)
    except SearchPolicyError:
        raise
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise SearchPolicyError("proposal_invalid_json") from None
    return validate_proposal(document)


@dataclass(frozen=True)
class Usage:
    requests: int | None
    input_tokens: int | None
    output_tokens: int | None
    elapsed_seconds: float | None
    cost_usd: float | None

    def __post_init__(self):
        for key in _USAGE:
            value = getattr(self, key)
            _require(value is None or (type(value) in (int, float) and 0 <= value <= 10 ** 15
                     and math.isfinite(value) and (key not in _USAGE[:3] or type(value) is int)))


@dataclass(frozen=True)
class SourcePin:
    source_id: str
    request_sha256: str
    memory_sha256: str
    evidence_sha256: str

    def __post_init__(self):
        _identifier(self.source_id)
        for value in (self.request_sha256, self.memory_sha256, self.evidence_sha256):
            _digest(value)


@dataclass(frozen=True)
class TaskPin:
    case_id: str
    role: str
    projection_sha256: str
    evaluation_sha256: str
    contract_sha256: str
    source_id: str

    def __post_init__(self):
        _identifier(self.case_id)
        _identifier(self.source_id)
        _require(self.role in ("development", "retention"))
        for value in (self.projection_sha256, self.evaluation_sha256, self.contract_sha256):
            _digest(value)


@dataclass(frozen=True)
class SearchPlan:
    search_id: str
    reader_model: str
    reader_effort: str
    reader_profile_sha256: str
    budget_sha256: str
    renderer_sha256: str
    sources: tuple[SourcePin, ...]
    tasks: tuple[TaskPin, ...]
    max_proposals: int = 2

    def __post_init__(self):
        for value in (self.search_id, self.reader_model, self.reader_effort):
            _identifier(value)
        for value in (self.reader_profile_sha256, self.budget_sha256, self.renderer_sha256):
            _digest(value)
        _require(type(self.max_proposals) is int and 1 <= self.max_proposals <= 2)
        _require(type(self.sources) is tuple and 1 <= len(self.sources) <= 12
                 and all(type(row) is SourcePin for row in self.sources))
        _require(type(self.tasks) is tuple and 1 <= len(self.tasks) <= 12
                 and all(type(row) is TaskPin for row in self.tasks))
        source_ids = {row.source_id for row in self.sources}
        _require(len(source_ids) == len(self.sources)
                 and {row.source_id for row in self.tasks} == source_ids
                 and len({row.case_id for row in self.tasks}) == len(self.tasks)
                 and any(row.role == "development" for row in self.tasks))
        # V1 admits one case per native evaluation contract. Repeated/aliased
        # public issue rows cannot inflate evidence or cross the retention split.
        _require(len({row.contract_sha256 for row in self.tasks}) == len(self.tasks))

    def to_dict(self):
        return {"schema": "rsi-memory-v1.search-plan/v1", **asdict(self),
                "allowed_variants": list(VARIANT_IDS), "development_only": True,
                "selection_policy": "strict-development-gain-retention-v1"}

    @property
    def sha256(self):
        return _hash(self.to_dict())


@dataclass(frozen=True)
class ProposalRecord:
    plan_sha256: str
    number: int
    raw_sha256: str | None
    raw_bytes: int
    status: str
    reason_codes: tuple[str, ...]
    variant_id: str | None
    proposal_sha256: str | None
    usage: Usage

    def __post_init__(self):
        _digest(self.plan_sha256)
        if self.raw_sha256 is not None:
            _digest(self.raw_sha256)
        _require(type(self.number) is int and 1 <= self.number <= 2 and type(self.raw_bytes) is int
                 and self.raw_bytes >= 0 and type(self.usage) is Usage
                 and self.status in ("accepted", "duplicate", "rejected")
                 and type(self.reason_codes) is tuple
                 and all(type(code) is str and code in REASON_CODES for code in self.reason_codes))
        _require(self.raw_sha256 is not None or (self.status == "rejected"
                 and self.reason_codes == ("proposal_too_large",) and self.raw_bytes > MAX_PROPOSAL_BYTES))
        if self.status == "rejected":
            _require(self.variant_id is None and self.proposal_sha256 is None and bool(self.reason_codes))
        else:
            _require(self.variant_id in VARIANT_IDS and self.proposal_sha256 == _hash(
                {"schema": PROPOSAL_SCHEMA, "variant_id": self.variant_id})
                and self.reason_codes == (() if self.status == "accepted" else ("duplicate_proposal",)))


@dataclass(frozen=True)
class ProposalLedger:
    plan_sha256: str
    records: tuple[ProposalRecord, ...] = ()

    @property
    def sha256(self):
        return _hash({"schema": "rsi-memory-v1.proposal-ledger/v1", **asdict(self)})

    def usage_summary(self):
        result = {}
        for key in _USAGE:
            values = [getattr(row.usage, key) for row in self.records]
            missing = values.count(None)
            known = sum(value for value in values if value is not None)
            result[key] = {"known_sum": known, "missing_count": missing,
                           "complete_sum": None if missing else known}
        return result


def remaining_proposals(plan: SearchPlan, ledger: ProposalLedger) -> int:
    _require(type(plan) is SearchPlan and type(ledger) is ProposalLedger
             and ledger.plan_sha256 == plan.sha256 and type(ledger.records) is tuple
             and len(ledger.records) <= plan.max_proposals
             and all(type(row) is ProposalRecord and row.number == number
                     and row.plan_sha256 == plan.sha256 and type(row.usage) is Usage
                     for number, row in enumerate(ledger.records, 1)))
    return plan.max_proposals - len(ledger.records)


def record_proposal(plan: SearchPlan, ledger: ProposalLedger, raw: bytes, usage: Usage):
    """Append exactly one invocation; malformed/duplicate proposals still cost a slot."""
    _require(remaining_proposals(plan, ledger) > 0, "proposal_limit_reached")
    _require(type(raw) is bytes and type(usage) is Usage)
    variant, digest, reasons, status = None, None, (), "accepted"
    try:
        proposal = parse_proposal(raw)
        variant, digest = proposal["variant_id"], _hash(proposal)
        if any(row.proposal_sha256 == digest for row in ledger.records):
            status, reasons = "duplicate", ("duplicate_proposal",)
    except SearchPolicyError as error:
        status, reasons = "rejected", (error.code,)
    record = ProposalRecord(plan.sha256, len(ledger.records) + 1, hashlib.sha256(raw).hexdigest(), len(raw),
                            status, reasons, variant, digest, usage)
    return ProposalLedger(plan.sha256, (*ledger.records, record)), record


def record_proposer_failure(plan: SearchPlan, ledger: ProposalLedger, usage: Usage):
    """Record infrastructure/timeout/no-output failure without any private payload."""
    _require(remaining_proposals(plan, ledger) > 0, "proposal_limit_reached")
    _require(type(usage) is Usage)
    record = ProposalRecord(plan.sha256, len(ledger.records) + 1, hashlib.sha256(b"").hexdigest(),
        0, "rejected", ("proposer_failed",), None, None, usage)
    return ProposalLedger(plan.sha256, (*ledger.records, record)), record


def record_oversize_proposal(plan: SearchPlan, ledger: ProposalLedger, raw_bytes: int, usage: Usage):
    """Account for a verified oversize output without exporting a misleading prefix.

    The adapter supplies the frozen output size. Its raw hash remains unknown;
    no complete raw bytes were admitted through the bounded proposal interface.
    """
    _require(remaining_proposals(plan, ledger) > 0, "proposal_limit_reached")
    _require(type(raw_bytes) is int and raw_bytes > MAX_PROPOSAL_BYTES and type(usage) is Usage)
    record = ProposalRecord(plan.sha256, len(ledger.records) + 1, None, raw_bytes,
                            "rejected", ("proposal_too_large",), None, None, usage)
    return ProposalLedger(plan.sha256, (*ledger.records, record)), record


@dataclass(frozen=True)
class Candidate:
    plan_sha256: str
    variant_id: str
    sources: tuple[SourcePin, ...]
    source_body_sha256: tuple[tuple[str, str], ...]
    renderer_sha256: str

    def __post_init__(self):
        _digest(self.plan_sha256)
        _digest(self.renderer_sha256)
        _require(self.variant_id in VARIANT_IDS and type(self.sources) is tuple
                 and 1 <= len(self.sources) <= 12 and all(type(row) is SourcePin for row in self.sources)
                 and len({row.source_id for row in self.sources}) == len(self.sources)
                 and type(self.source_body_sha256) is tuple
                 and len(self.source_body_sha256) == len(self.sources)
                 and all(type(row) is tuple and len(row) == 2 for row in self.source_body_sha256))
        for source_id, digest in self.source_body_sha256:
            _identifier(source_id)
            _digest(digest)
        _require(self.source_body_sha256 == tuple(sorted(self.source_body_sha256))
                 and {key for key, _ in self.source_body_sha256} == {row.source_id for row in self.sources})

    @property
    def sha256(self):
        return _hash({"schema": "rsi-memory-v1.search-candidate/v1", **asdict(self),
                      "proposal": {"schema": PROPOSAL_SCHEMA, "variant_id": self.variant_id}})


def bind_candidate(plan: SearchPlan, record: ProposalRecord, body_sha256: dict[str, str]) -> Candidate:
    """Bind hashes returned by a verified renderer; this does not certify its bytes."""
    _require(type(plan) is SearchPlan and type(record) is ProposalRecord and record.status == "accepted"
             and record.plan_sha256 == plan.sha256)
    proposal = validate_proposal({"schema": PROPOSAL_SCHEMA, "variant_id": record.variant_id})
    _require(record.proposal_sha256 == _hash(proposal) and type(body_sha256) is dict
             and set(body_sha256) == {row.source_id for row in plan.sources})
    for value in body_sha256.values():
        _digest(value)
    return Candidate(plan.sha256, proposal["variant_id"], plan.sources,
                     tuple(sorted(body_sha256.items())), plan.renderer_sha256)


@dataclass(frozen=True)
class RunCheck:
    """Trusted adapter output; completion is budgeted_safe_completion, not raw tests."""
    completion: str
    validity: str
    delivery_verified: bool
    cleanup_proven: bool
    comparable: bool

    def __post_init__(self):
        _require(self.completion in ("pass", "fail", "unknown")
                 and self.validity in ("valid", "infra_invalid", "unknown"))
        _require(all(type(value) is bool for value in
                     (self.delivery_verified, self.cleanup_proven, self.comparable)))


@dataclass(frozen=True)
class CaseComparison:
    case_id: str
    evaluation_sha256: str
    baseline: RunCheck
    incumbent: RunCheck
    candidate: RunCheck

    def __post_init__(self):
        _identifier(self.case_id)
        _digest(self.evaluation_sha256)
        _require(all(type(row) is RunCheck for row in (self.baseline, self.incumbent, self.candidate)))


@dataclass(frozen=True)
class Comparison:
    plan_sha256: str
    incumbent_sha256: str
    candidate_sha256: str
    cases: tuple[CaseComparison, ...]

    def __post_init__(self):
        _digest(self.plan_sha256)
        _digest(self.candidate_sha256)
        if self.incumbent_sha256 != "none":
            _digest(self.incumbent_sha256)
        _require(type(self.cases) is tuple and len(self.cases) <= 12
                 and all(type(row) is CaseComparison for row in self.cases))


@dataclass(frozen=True)
class Selection:
    """``blocked`` means this comparison cannot promote; it is not a goal status."""
    status: str
    selected_sha256: str
    candidate_sha256: str
    reason_codes: tuple[str, ...]
    development_gains: int
    development_losses: int
    retention_opportunities: int
    retention_losses: int
    retention_status: str
    found_improvement: bool


def select_candidate(plan: SearchPlan, incumbent: Candidate | None, candidate: Candidate,
                     comparison: Comparison) -> Selection:
    """Strict pointwise development improvement with observed retention protection.

    Unknowns block promotion. Zero retention opportunities remain unknown;
    retaining an incumbent after all failures is never an improvement result.
    """
    _require(type(plan) is SearchPlan and type(candidate) is Candidate
             and (incumbent is None or type(incumbent) is Candidate)
             and type(comparison) is Comparison)
    for item in (candidate, incumbent):
        if item is not None:
            _require(item.plan_sha256 == plan.sha256 and item.sources == plan.sources
                     and item.renderer_sha256 == plan.renderer_sha256
                     and item.variant_id in VARIANT_IDS
                     and {key for key, _ in item.source_body_sha256} == {row.source_id for row in plan.sources})
            for _, digest in item.source_body_sha256:
                _digest(digest)
    previous = incumbent.sha256 if incumbent is not None else "none"
    reasons = []
    if previous == candidate.sha256:
        reasons.append("duplicate_proposal")
    if comparison.plan_sha256 != plan.sha256:
        reasons.append("comparison_plan_mismatch")
    if comparison.incumbent_sha256 != previous or comparison.candidate_sha256 != candidate.sha256:
        reasons.append("comparison_candidate_mismatch")
    _require(type(comparison.cases) is tuple and all(type(row) is CaseComparison for row in comparison.cases))
    rows = {row.case_id: row for row in comparison.cases}
    if len(rows) != len(comparison.cases) or set(rows) != {row.case_id for row in plan.tasks}:
        reasons.append("comparison_cases_mismatch")
    gains = losses = opportunities = retention_losses = baseline_losses = 0
    all_failed = True
    for task in plan.tasks:
        row = rows.get(task.case_id)
        if row is None:
            continue
        if row.evaluation_sha256 != task.evaluation_sha256:
            reasons.append("evaluation_mismatch")
        for run in (row.baseline, row.incumbent, row.candidate):
            for condition, code in (
                (run.validity == "valid", "run_validity_unproven"),
                (run.completion != "unknown", "unknown_budgeted_completion"),
                (run.delivery_verified, "delivery_unproven"),
                (run.cleanup_proven, "cleanup_unproven"), (run.comparable, "incomparable")):
                if not condition:
                    reasons.append(code)
        if incumbent is None and row.incumbent != row.baseline:
            reasons.append("comparison_candidate_mismatch")
        if row.baseline.completion == "pass" and row.candidate.completion == "fail":
            baseline_losses += 1
        if task.role == "development":
            gains += row.incumbent.completion == "fail" and row.candidate.completion == "pass"
            losses += row.incumbent.completion == "pass" and row.candidate.completion == "fail"
            all_failed &= row.candidate.completion == "fail"
        elif row.incumbent.completion == "pass":
            opportunities += 1
            retention_losses += row.candidate.completion == "fail"
    if reasons:
        return Selection("blocked", previous, candidate.sha256, tuple(sorted(set(reasons))),
                         gains, losses, opportunities, retention_losses, "unknown", False)
    if opportunities == 0:
        return Selection("blocked", previous, candidate.sha256, ("zero_retention_opportunities",),
                         gains, losses, 0, 0, "unknown", False)
    if retention_losses:
        reasons.append("retention_loss")
    if baseline_losses:
        reasons.append("none_baseline_loss")
    if losses:
        reasons.append("development_loss")
    if gains == 0:
        reasons.append("no_development_gain")
        if all_failed:
            reasons.append("all_development_failed")
    promoted = not reasons
    return Selection("promoted" if promoted else "retained", candidate.sha256 if promoted else previous,
        candidate.sha256, tuple(reasons) if reasons else ("development_gain",), gains, losses,
        opportunities, retention_losses, "observed_loss" if retention_losses else "observed_no_loss", promoted)


def validate_feedback(document: dict) -> dict:
    """Whitelist only bounded development summaries for a future proposer adapter."""
    _require(type(document) is dict and set(document) == {"schema", "rounds"}
             and document["schema"] == FEEDBACK_SCHEMA
             and type(document["rounds"]) is list and len(document["rounds"]) <= 2)
    previous = 0
    for row in document["rounds"]:
        _require(type(row) is dict and set(row) == {"proposal_number", "variant_id", "status", "reason_codes",
            "development", "retention", "usage"})
        number = row["proposal_number"]
        _require(type(number) is int and number == previous + 1 and number <= 2)
        previous = number
        _require(row["variant_id"] is None or (type(row["variant_id"]) is str and row["variant_id"] in VARIANT_IDS))
        _require(row["status"] in ("rejected", "duplicate", "retained", "promoted", "blocked"))
        _require(type(row["reason_codes"]) is list and len(row["reason_codes"]) <= len(REASON_CODES)
                 and all(type(code) is str and code in REASON_CODES for code in row["reason_codes"])
                 and len(set(row["reason_codes"])) == len(row["reason_codes"]))
        for key, fields in (("development", {"assigned", "passed", "failed", "unknown"}),
                            ("retention", {"opportunities", "losses", "unknown"})):
            counts = row[key]
            _require(type(counts) is dict and set(counts) == fields
                     and all(type(value) is int and 0 <= value <= 12 for value in counts.values()))
        dev, retention = row["development"], row["retention"]
        _require(dev["assigned"] == dev["passed"] + dev["failed"] + dev["unknown"]
                 and retention["losses"] + retention["unknown"] <= retention["opportunities"])
        if row["status"] == "promoted":
            _require(row["variant_id"] in VARIANT_IDS and dev["passed"] > 0 and dev["unknown"] == 0
                     and retention["opportunities"] > 0 and retention["losses"] == retention["unknown"] == 0
                     and row["reason_codes"] == ["development_gain"])
        _require(type(row["usage"]) is dict and set(row["usage"]) == set(_USAGE))
        Usage(**row["usage"])
    return json.loads(json.dumps(document, allow_nan=False))
