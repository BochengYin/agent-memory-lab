"""Pure evidence summaries for memory-mechanism searches.

One input row is one *assigned* run, including runs with no outcome. Callers
must supply absent assignments as unknown rows; this module cannot reconstruct
a schedule from completed runs. Repetitions remain run counts, with distinct
task counts reported separately. The comparisons are descriptive observations,
not estimates of causal benefit or proof that future regression is impossible.
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Literal

TestStatus = Literal["pass", "fail", "unknown"]
RunValidity = Literal["valid", "infra_invalid", "unknown"]
RunTermination = Literal[
    "completed", "model_deadline", "model_request_budget", "infra_invalid", "not_started", "unknown"
]


@dataclass(frozen=True)
class BudgetEvidence:
    """Effective runtime limits, rather than intended configuration.

    ``signature`` identifies the complete verified effective budget policy,
    including uncapped dimensions and limits not represented below. Leave it
    unknown if runner/provider limits have not been checked. Usage is recorded
    separately; two runs need not consume identical resources to be comparable.
    """

    signature: str | None = None
    seconds_limit: float | None = None
    request_limit: int | None = None
    token_limit: int | None = None

    def __post_init__(self) -> None:
        _optional_text("budget signature", self.signature)
        _measurement("seconds_limit", self.seconds_limit)
        _measurement("request_limit", self.request_limit, integer=True)
        _measurement("token_limit", self.token_limit, integer=True)


@dataclass(frozen=True)
class RunEvidence:
    """A run's observed identity, test verdicts, exposure, usage and provenance.

    ``model`` is the resolved model, and ``observed_effort`` must not be copied
    from requested configuration without runtime evidence. An evaluation
    signature identifies the fixed task revision, evaluator and test partitions.
    A supplied memory is exposure, never proof that the solver used it.
    Normal budget stops need independent termination proof; they do not supply
    raw test verdicts. ``completion_in_budget`` covers the effective task budget.
    """

    run_id: str
    experiment_id: str
    repo: str
    task_id: str
    model: str
    observed_effort: str | None
    condition: str
    mechanism: str
    source_family: str | None = None
    memory_version: str | None = None
    repetition: int = 1
    target: TestStatus = "unknown"
    regression: TestStatus = "unknown"
    validity: RunValidity = "unknown"
    termination: RunTermination = "unknown"
    termination_proven: bool = False
    completion_in_budget: bool | None = None
    evaluation_signature: str | None = None
    budget: BudgetEvidence = field(default_factory=BudgetEvidence)
    exposed: bool | None = None
    duration_seconds: float | None = None
    requests: int | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    cost_usd: float | None = None
    artifact_refs: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        for name in (
            "run_id", "experiment_id", "repo", "task_id", "model", "condition", "mechanism"
        ):
            _text(name, getattr(self, name))
        for name in (
            "observed_effort", "source_family", "memory_version", "evaluation_signature"
        ):
            _optional_text(name, getattr(self, name))
        if type(self.repetition) is not int or self.repetition < 1:
            raise ValueError("repetition must be a positive integer")
        if self.target not in {"pass", "fail", "unknown"}:
            raise ValueError("unsupported target verdict")
        if self.regression not in {"pass", "fail", "unknown"}:
            raise ValueError("unsupported regression verdict")
        if self.validity not in {"valid", "infra_invalid", "unknown"}:
            raise ValueError("unsupported run validity")
        if self.termination not in {
            "completed", "model_deadline", "model_request_budget",
            "infra_invalid", "not_started", "unknown",
        }:
            raise ValueError("unsupported run termination")
        if type(self.termination_proven) is not bool:
            raise ValueError("termination_proven must be boolean")
        if self.completion_in_budget is not None and type(self.completion_in_budget) is not bool:
            raise ValueError("completion_in_budget must be boolean or unknown")
        if not isinstance(self.budget, BudgetEvidence):
            raise ValueError("budget must be BudgetEvidence")
        if self.exposed is not None and type(self.exposed) is not bool:
            raise ValueError("exposure must be boolean or unknown")
        for name in ("duration_seconds", "cost_usd"):
            _measurement(name, getattr(self, name))
        for name in ("requests", "input_tokens", "output_tokens"):
            _measurement(name, getattr(self, name), integer=True)
        if type(self.artifact_refs) is not tuple:
            raise ValueError("artifact_refs must be a tuple")
        for reference in self.artifact_refs:
            _text("artifact reference", reference)


@dataclass(frozen=True)
class OutcomeSummary:
    passed: int
    failed: int
    unknown: int
    denominator: int
    pass_rate: float | None


@dataclass(frozen=True)
class MeasurementSummary:
    known_sum: float
    known_count: int
    missing_count: int
    total: float | None
    mean: float | None


@dataclass(frozen=True)
class BudgetedCompletionSummary:
    """All assignments remain in the primary denominator, including unknowns.

    A single assigned success rate is available only with complete outcome
    coverage. Bounds retain uncertainty rather than treating missing or infra
    outcomes as failures. The known-outcome rate is a diagnostic, not a ranking.
    """

    assigned: int
    passed: int
    failed: int
    unknown: int
    known_outcomes: int
    effective_coverage: float | None
    pass_rate_all_assigned: float | None
    pass_rate_bounds_all_assigned: tuple[float, float] | None
    pass_rate_known_outcomes: float | None


@dataclass(frozen=True)
class MatrixKey:
    experiment_id: str
    repo: str
    model: str
    observed_effort: str | None
    condition: str
    mechanism: str
    memory_version: str | None
    budget: BudgetEvidence


@dataclass(frozen=True)
class TaskSummary:
    task_id: str
    source_families: tuple[str | None, ...]
    run_count: int
    valid_runs: int
    infra_invalid_runs: int
    validity_unknown_runs: int
    target: OutcomeSummary
    regression: OutcomeSummary
    safe_success: OutcomeSummary
    budgeted_completion: BudgetedCompletionSummary


@dataclass(frozen=True)
class MatrixRow:
    key: MatrixKey
    run_count: int
    distinct_tasks: int
    valid_runs: int
    infra_invalid_runs: int
    validity_unknown_runs: int
    target: OutcomeSummary
    regression: OutcomeSummary
    safe_success: OutcomeSummary
    budgeted_completion: BudgetedCompletionSummary
    exposed_runs: int
    unexposed_runs: int
    exposure_unknown_runs: int
    duration_seconds: MeasurementSummary
    requests: MeasurementSummary
    input_tokens: MeasurementSummary
    output_tokens: MeasurementSummary
    cost_usd: MeasurementSummary
    tasks: tuple[TaskSummary, ...]
    run_ids: tuple[str, ...]
    artifact_refs: tuple[str, ...]


@dataclass(frozen=True)
class PairEvidence:
    candidate_run_id: str
    baseline_run_id: str | None
    task_id: str
    comparable: bool
    exclusions: tuple[str, ...]
    baseline_safe_success: TestStatus
    candidate_safe_success: TestStatus


@dataclass(frozen=True)
class ComparisonSummary:
    key: MatrixKey
    baseline_label: str
    candidate_runs: int
    missing_baseline_runs: int
    incomparable_pairs: int
    unknown_outcome_pairs: int
    known_pairs: int
    distinct_tasks_with_known_pairs: int
    baseline_safe_opportunities: int
    negative_transfer_count: int
    negative_transfer_denominator: int
    negative_transfer_unknown: int
    negative_transfer_rate: float | None
    observed_gain_count: int
    pairs: tuple[PairEvidence, ...]


def _text(name: str, value: object) -> None:
    if type(value) is not str or not value.strip():
        raise ValueError(f"{name} must be a nonempty string")


def _optional_text(name: str, value: object) -> None:
    if value is not None:
        _text(name, value)


def _measurement(name: str, value: object, *, integer: bool = False) -> None:
    if value is None:
        return
    kinds = (int,) if integer else (int, float)
    if type(value) not in kinds or not math.isfinite(value) or value < 0:
        raise ValueError(f"{name} must be finite and nonnegative, or unknown")


def safe_success(run: RunEvidence) -> TestStatus:
    """Evaluated patch metric; use budgeted completion for budgeted task ranking."""
    if run.validity != "valid":
        return "unknown"
    if "fail" in (run.target, run.regression):
        return "fail"
    return "pass" if run.target == run.regression == "pass" else "unknown"


def budgeted_safe_completion(run: RunEvidence) -> TestStatus:
    """Separate task noncompletion from unobserved raw test verdicts.

    A verified normal model deadline/request stop fails the budgeted goal even
    though neither raw test outcome is known. Infra-invalid, unstarted and
    unproven stops remain unknown. Pass requires a valid evaluated completion
    and positive evidence that completion respected the effective budget.
    """
    if run.validity == "infra_invalid" or not run.termination_proven:
        return "unknown"
    if run.termination in {"model_deadline", "model_request_budget"}:
        return "fail" if run.validity == "valid" else "unknown"
    if run.termination != "completed" or run.validity != "valid":
        return "unknown"
    if run.completion_in_budget is False or safe_success(run) == "fail":
        return "fail"
    return safe_success(run) if run.completion_in_budget is True else "unknown"


def summarize_budgeted_completion(runs: Iterable[RunEvidence]) -> BudgetedCompletionSummary:
    """Count every assignment; never rank from a completed-only success rate."""
    values = tuple(budgeted_safe_completion(run) for run in _validated(runs))
    assigned, passed, failed = len(values), values.count("pass"), values.count("fail")
    unknown, known = values.count("unknown"), passed + failed
    return BudgetedCompletionSummary(
        assigned=assigned, passed=passed, failed=failed, unknown=unknown,
        known_outcomes=known, effective_coverage=known / assigned if assigned else None,
        pass_rate_all_assigned=passed / assigned if assigned and not unknown else None,
        pass_rate_bounds_all_assigned=(passed / assigned, (passed + unknown) / assigned)
        if assigned else None,
        pass_rate_known_outcomes=passed / known if known else None,
    )


def _outcomes(values: Iterable[TestStatus]) -> OutcomeSummary:
    values = tuple(values)
    passed, failed = values.count("pass"), values.count("fail")
    denominator = passed + failed
    return OutcomeSummary(
        passed, failed, values.count("unknown"), denominator,
        passed / denominator if denominator else None,
    )


def _measurements(values: Iterable[float | int | None]) -> MeasurementSummary:
    values = tuple(values)
    known = tuple(value for value in values if value is not None)
    known_sum = sum(known)
    missing = len(values) - len(known)
    return MeasurementSummary(
        known_sum, len(known), missing,
        known_sum if missing == 0 else None,
        known_sum / len(known) if known else None,
    )


def _key(run: RunEvidence) -> MatrixKey:
    return MatrixKey(
        run.experiment_id, run.repo, run.model, run.observed_effort, run.condition,
        run.mechanism, run.memory_version, run.budget,
    )


def _task_identity(run: RunEvidence) -> tuple:
    return (
        run.experiment_id, run.repo, run.task_id, run.source_family, run.repetition,
        run.model, run.observed_effort,
    )


def _validated(runs: Iterable[RunEvidence]) -> tuple[RunEvidence, ...]:
    result = tuple(runs)
    run_ids: set[str] = set()
    cells: set[tuple] = set()
    for run in result:
        if not isinstance(run, RunEvidence):
            raise ValueError("runs must contain RunEvidence")
        if run.run_id in run_ids:
            raise ValueError(f"duplicate run_id: {run.run_id}")
        cell = (_task_identity(run), _key(run))
        if cell in cells:
            raise ValueError("duplicate assignment; use a distinct repetition for another run")
        run_ids.add(run.run_id)
        cells.add(cell)
    return result


def _counts(runs: tuple[RunEvidence, ...]) -> dict:
    return dict(
        valid_runs=sum(run.validity == "valid" for run in runs),
        infra_invalid_runs=sum(run.validity == "infra_invalid" for run in runs),
        validity_unknown_runs=sum(run.validity == "unknown" for run in runs),
        target=_outcomes(
            run.target if run.validity == "valid" else "unknown" for run in runs
        ),
        regression=_outcomes(
            run.regression if run.validity == "valid" else "unknown" for run in runs
        ),
        safe_success=_outcomes(safe_success(run) for run in runs),
        budgeted_completion=summarize_budgeted_completion(runs),
    )


def summarize_runs(runs: Iterable[RunEvidence]) -> tuple[MatrixRow, ...]:
    """Report the matrix without pooling experiments, memory versions or budgets.

    Rates have run-level denominators. Each row also contains per-task results;
    ten repeats of one task must never be presented as ten independent tasks.
    Infra-invalid rows retain resource consumption but cannot become test fails.
    """
    groups: dict[MatrixKey, list[RunEvidence]] = defaultdict(list)
    for run in _validated(runs):
        groups[_key(run)].append(run)
    summaries = []
    for key, group in groups.items():
        rows = tuple(group)
        by_task: dict[str, list[RunEvidence]] = defaultdict(list)
        for run in rows:
            by_task[run.task_id].append(run)
        tasks = tuple(
            TaskSummary(
                task_id=task_id,
                source_families=tuple(dict.fromkeys(run.source_family for run in task_rows)),
                run_count=len(task_rows),
                **_counts(tuple(task_rows)),
            )
            for task_id, task_rows in sorted(by_task.items())
        )
        summaries.append(MatrixRow(
            key=key, run_count=len(rows), distinct_tasks=len(tasks), **_counts(rows),
            exposed_runs=sum(run.exposed is True for run in rows),
            unexposed_runs=sum(run.exposed is False for run in rows),
            exposure_unknown_runs=sum(run.exposed is None for run in rows),
            **{
                name: _measurements(getattr(run, name) for run in rows)
                for name in (
                    "duration_seconds", "requests", "input_tokens", "output_tokens", "cost_usd"
                )
            },
            tasks=tasks, run_ids=tuple(run.run_id for run in rows),
            artifact_refs=tuple(dict.fromkeys(ref for run in rows for ref in run.artifact_refs)),
        ))
    return tuple(summaries)


def budget_comparable(left: BudgetEvidence, right: BudgetEvidence) -> bool | None:
    """Unknown policies do not establish equal budgets, even when caps match."""
    if left.signature is None or right.signature is None:
        return None
    return left == right


def _pair(candidate: RunEvidence, baseline: RunEvidence | None) -> PairEvidence:
    reasons = []
    if baseline is None:
        reasons.append("missing_baseline")
    else:
        if candidate.observed_effort is None or baseline.observed_effort is None:
            reasons.append("observed_effort_unknown")
        if budget_comparable(candidate.budget, baseline.budget) is not True:
            reasons.append("effective_budget_unproven_or_different")
        if candidate.evaluation_signature is None or baseline.evaluation_signature is None:
            reasons.append("evaluation_signature_unknown")
        elif candidate.evaluation_signature != baseline.evaluation_signature:
            reasons.append("evaluation_signature_different")
        if candidate.validity != "valid" or baseline.validity != "valid":
            reasons.append("run_validity_unproven_or_infra_invalid")
    return PairEvidence(
        candidate.run_id, baseline.run_id if baseline else None, candidate.task_id,
        not reasons, tuple(reasons), safe_success(baseline) if baseline else "unknown",
        safe_success(candidate),
    )


def _comparisons(
    candidates: tuple[RunEvidence, ...],
    baselines: tuple[RunEvidence, ...],
    baseline_label: str,
) -> tuple[ComparisonSummary, ...]:
    index: dict[tuple, RunEvidence] = {}
    for run in baselines:
        identity = _task_identity(run)
        if identity in index:
            raise ValueError("ambiguous baseline; split experiments or select one baseline version")
        index[identity] = run
    groups: dict[MatrixKey, list[PairEvidence]] = defaultdict(list)
    for run in candidates:
        groups[_key(run)].append(_pair(run, index.get(_task_identity(run))))
    summaries = []
    for key, group in groups.items():
        comparable = [pair for pair in group if pair.comparable]
        known = [
            pair for pair in comparable
            if "unknown" not in (pair.baseline_safe_success, pair.candidate_safe_success)
        ]
        baseline_safe = [pair for pair in comparable if pair.baseline_safe_success == "pass"]
        opportunities = [pair for pair in known if pair.baseline_safe_success == "pass"]
        losses = sum(pair.candidate_safe_success == "fail" for pair in opportunities)
        summaries.append(ComparisonSummary(
            key=key, baseline_label=baseline_label, candidate_runs=len(group),
            missing_baseline_runs=sum(pair.baseline_run_id is None for pair in group),
            incomparable_pairs=sum(
                pair.baseline_run_id is not None and not pair.comparable for pair in group
            ),
            unknown_outcome_pairs=len(comparable) - len(known), known_pairs=len(known),
            distinct_tasks_with_known_pairs=len({pair.task_id for pair in known}),
            baseline_safe_opportunities=len(baseline_safe), negative_transfer_count=losses,
            negative_transfer_denominator=len(opportunities),
            negative_transfer_unknown=len(baseline_safe) - len(opportunities),
            negative_transfer_rate=losses / len(opportunities) if opportunities else None,
            observed_gain_count=sum(
                pair.baseline_safe_success == "fail" and pair.candidate_safe_success == "pass"
                for pair in known
            ),
            pairs=tuple(group),
        ))
    return tuple(summaries)


def compare_conditions(
    runs: Iterable[RunEvidence], *, baseline_condition: str = "none"
) -> tuple[ComparisonSummary, ...]:
    """Pair candidate conditions with a same-experiment no-memory control.

    Source family, target, repetition, resolved model and observed effort must
    match. Verified budgets and evaluation signatures are checked separately,
    so missing or mismatched evidence is visible rather than silently pooled.
    """
    _text("baseline_condition", baseline_condition)
    rows = _validated(runs)
    return _comparisons(
        tuple(run for run in rows if run.condition != baseline_condition),
        tuple(run for run in rows if run.condition == baseline_condition),
        baseline_condition,
    )


def compare_retention(
    runs: Iterable[RunEvidence], *, condition: str, mechanism: str,
    before_memory_version: str, after_memory_version: str,
) -> tuple[ComparisonSummary, ...]:
    """Compare the same fixed old tasks before and after memory accumulation.

    Baseline-safe opportunities are old tasks actually solved before the
    update. No such opportunities means retention risk is unidentified, not
    zero. These descriptive pairs do not establish fresh-session isolation.
    """
    for name, value in (
        ("condition", condition), ("mechanism", mechanism),
        ("before_memory_version", before_memory_version),
        ("after_memory_version", after_memory_version),
    ):
        _text(name, value)
    if before_memory_version == after_memory_version:
        raise ValueError("retention requires distinct before and after memory versions")
    rows = tuple(
        run for run in _validated(runs)
        if run.condition == condition and run.mechanism == mechanism
    )
    return _comparisons(
        tuple(run for run in rows if run.memory_version == after_memory_version),
        tuple(run for run in rows if run.memory_version == before_memory_version),
        before_memory_version,
    )
