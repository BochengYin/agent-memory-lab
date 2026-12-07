"""Denominator and comparison integrity for the RSI study's reusable metrics."""

import json
from dataclasses import asdict, replace

import pytest

from agent_memory_lab.experiment_orchestrator.rsi_memory_metrics import (
    BudgetEvidence,
    RunEvidence,
    budgeted_safe_completion,
    budget_comparable,
    compare_conditions,
    compare_retention,
    safe_success,
    summarize_budgeted_completion,
    summarize_runs,
)


def run(run_id, condition="none", **changes):
    return replace(RunEvidence(
        run_id=run_id, experiment_id="study-1", repo="real-repo", task_id="task-1",
        source_family="historical-family", model="observed-model", observed_effort="high",
        condition=condition, mechanism="none" if condition == "none" else "scoped",
        memory_version=None if condition == "none" else "bank-v1",
        validity="valid", target="pass", regression="pass",
        evaluation_signature="fixed-task-and-evaluator",
        budget=BudgetEvidence(signature="effective-v1", seconds_limit=120, request_limit=20),
    ), **changes)


def test_all_fail_pairs_do_not_claim_zero_negative_transfer_risk():
    rows = [run("base", target="fail"), run("memory", "matched", target="fail")]
    comparison, = compare_conditions(rows)
    assert comparison.known_pairs == 1
    assert comparison.baseline_safe_opportunities == 0
    assert comparison.negative_transfer_denominator == 0
    assert comparison.negative_transfer_rate is None
    matrix = summarize_runs(rows)
    assert all(row.safe_success.denominator == 1 for row in matrix)
    assert all(row.safe_success.pass_rate == 0 for row in matrix)


def test_infra_invalid_unknown_and_partial_outcomes_keep_separate_denominators():
    rows = [
        run("completed"),
        run("infra", repetition=2, validity="infra_invalid", target="fail", regression="fail",
            requests=3),
        run("missing", repetition=3, validity="unknown", target="unknown", regression="unknown"),
        run("partial", repetition=4, target="pass", regression="unknown"),
    ]
    summary, = summarize_runs(rows)
    assert summary.run_count == 4 and summary.distinct_tasks == 1
    assert summary.valid_runs == 2 and summary.infra_invalid_runs == 1
    assert summary.validity_unknown_runs == 1
    assert summary.target.passed == 2 and summary.target.denominator == 2
    assert summary.regression.denominator == summary.safe_success.denominator == 1
    assert summary.safe_success.unknown == 3
    assert summary.requests.known_sum == 3 and summary.requests.total is None
    assert summary.requests.missing_count == 3
    assert safe_success(rows[1]) == safe_success(rows[2]) == "unknown"
    assert safe_success(replace(rows[3], target="fail")) == "fail"


def test_repeated_task_is_not_additional_task_and_usage_missing_is_not_zero():
    rows = [
        run("one", requests=2, input_tokens=100, cost_usd=0.1, exposed=False),
        run("two", repetition=2, requests=0, input_tokens=0, exposed=None),
        run("three", task_id="task-2", requests=1, input_tokens=50, exposed=True),
    ]
    summary, = summarize_runs(rows)
    assert summary.distinct_tasks == 2 and summary.tasks[0].run_count == 2
    assert summary.requests.total == 3 and summary.input_tokens.total == 150
    assert summary.cost_usd.known_sum == 0.1 and summary.cost_usd.total is None
    assert summary.exposed_runs == summary.unexposed_runs == summary.exposure_unknown_runs == 1
    json.dumps(asdict(summary))


def test_incomparable_budget_and_unknown_effort_are_visible_without_gains():
    base = run("base", target="fail")
    candidate = run("memory", "matched")
    assert budget_comparable(base.budget, candidate.budget) is True
    for change in (
        dict(budget=BudgetEvidence()),
        dict(budget=replace(base.budget, request_limit=100)),
        dict(evaluation_signature=None),
        dict(evaluation_signature="changed-evaluation"),
        dict(validity="infra_invalid"),
    ):
        comparison, = compare_conditions([base, replace(candidate, **change)])
        assert comparison.incomparable_pairs == 1
        assert comparison.known_pairs == comparison.observed_gain_count == 0
        assert comparison.pairs[0].exclusions
    comparison, = compare_conditions([
        replace(base, observed_effort=None), replace(candidate, observed_effort=None)
    ])
    assert comparison.pairs[0].exclusions == ("observed_effort_unknown",)
    assert budget_comparable(BudgetEvidence(), BudgetEvidence()) is None


def test_known_gains_losses_unknowns_and_missing_baselines_are_distinct():
    rows = [
        run("base-1"), run("mem-1", "matched", target="fail"),
        run("base-2", task_id="task-2", target="fail"),
        run("mem-2", "matched", task_id="task-2"),
        run("base-3", task_id="task-3"),
        run("mem-3", "matched", task_id="task-3", regression="unknown"),
        run("mem-4", "matched", task_id="task-4"),
    ]
    summary, = compare_conditions(rows)
    assert summary.candidate_runs == 4 and summary.known_pairs == 2
    assert summary.observed_gain_count == summary.negative_transfer_count == 1
    assert summary.baseline_safe_opportunities == 2
    assert summary.negative_transfer_denominator == 1
    assert summary.negative_transfer_unknown == summary.unknown_outcome_pairs == 1
    assert summary.missing_baseline_runs == 1


def test_experiments_models_efforts_versions_and_budgets_are_not_pooled():
    base = run("base", target="fail")
    different = [
        run("experiment", "matched", experiment_id="other"),
        run("model", "matched", model="other"),
        run("effort", "matched", observed_effort="low"),
        run("version", "matched", memory_version="bank-v2"),
        run("budget", "matched", budget=BudgetEvidence(signature="other")),
    ]
    assert len(summarize_runs([base, *different])) == 6
    comparisons = compare_conditions([base, *different])
    assert sum(row.missing_baseline_runs for row in comparisons) == 3
    assert sum(row.incomparable_pairs for row in comparisons) == 1
    assert sum(row.observed_gain_count for row in comparisons) == 1


def test_retention_uses_fixed_old_tasks_before_and_after_selected_snapshots():
    rows = [
        run("old-v1", "matched", memory_version="bank-v1"),
        run("old-v2", "matched", memory_version="bank-v2", regression="fail"),
        run("other-mechanism", "matched", mechanism="other", memory_version="bank-v2"),
        run("new-task", "matched", memory_version="bank-v2", task_id="new-task"),
    ]
    summary, = compare_retention(
        rows, condition="matched", mechanism="scoped",
        before_memory_version="bank-v1", after_memory_version="bank-v2",
    )
    assert summary.baseline_label == "bank-v1"
    assert summary.candidate_runs == 2 and summary.missing_baseline_runs == 1
    assert summary.negative_transfer_count == summary.negative_transfer_denominator == 1
    assert summary.negative_transfer_rate == 1


def test_duplicates_and_ambiguous_controls_cannot_silently_inflate_sample_size():
    base = run("base")
    with pytest.raises(ValueError, match="duplicate run_id"):
        summarize_runs([base, base])
    with pytest.raises(ValueError, match="duplicate assignment"):
        compare_conditions([base, replace(base, run_id="same-assignment")])
    with pytest.raises(ValueError, match="ambiguous baseline"):
        compare_conditions([
            base, replace(base, run_id="other-budget", budget=BudgetEvidence(signature="other")),
            run("candidate", "matched"),
        ])


@pytest.mark.parametrize("value", [-1, float("nan"), float("inf"), True])
def test_usage_rejects_invalid_measurements(value):
    with pytest.raises(ValueError, match="finite and nonnegative"):
        run("bad", duration_seconds=value)


def test_budgeted_completion_counts_normal_timeout_without_fabricating_test_verdicts():
    success = run("success", termination="completed", termination_proven=True,
                  completion_in_budget=True)
    timeout = run("timeout", repetition=2, target="unknown", regression="unknown",
                  termination="model_deadline", termination_proven=True)
    raw, = summarize_runs([success, timeout])
    assert raw.target.unknown == raw.regression.unknown == 1
    assert raw.safe_success.pass_rate == 1  # A patch-only rate would hide noncompletion.
    assert raw.budgeted_completion.assigned == raw.budgeted_completion.known_outcomes == 2
    assert raw.budgeted_completion.passed == raw.budgeted_completion.failed == 1
    assert raw.budgeted_completion.pass_rate_all_assigned == 0.5
    assert safe_success(timeout) == "unknown" and budgeted_safe_completion(timeout) == "fail"


def test_budgeted_itt_retains_infra_missing_and_unproven_stops_as_unknown():
    rows = [
        run("success", termination="completed", termination_proven=True,
            completion_in_budget=True),
        run("deadline", repetition=2, target="unknown", regression="unknown",
            termination="model_deadline", termination_proven=True),
        run("request-cap", repetition=3, target="unknown", regression="unknown",
            termination="model_request_budget", termination_proven=True),
        run("infra", repetition=4, validity="infra_invalid", termination="model_deadline",
            termination_proven=True),
        run("missing", repetition=5, validity="unknown", termination="not_started",
            termination_proven=True),
        run("unproven", repetition=6, target="unknown", regression="unknown",
            termination="model_deadline"),
    ]
    summary = summarize_budgeted_completion(rows)
    assert summary.assigned == 6 and summary.known_outcomes == 3
    assert summary.passed == 1 and summary.failed == 2 and summary.unknown == 3
    assert summary.effective_coverage == 0.5
    assert summary.pass_rate_all_assigned is None
    assert summary.pass_rate_bounds_all_assigned == (1 / 6, 4 / 6)
    assert summary.pass_rate_known_outcomes == 1 / 3


def test_budgeted_pass_requires_positive_in_budget_evidence():
    completed = run("completed", termination="completed", termination_proven=True)
    assert safe_success(completed) == "pass"
    assert budgeted_safe_completion(completed) == "unknown"
    assert budgeted_safe_completion(replace(completed, completion_in_budget=False)) == "fail"
    assert budgeted_safe_completion(replace(completed, completion_in_budget=True)) == "pass"
