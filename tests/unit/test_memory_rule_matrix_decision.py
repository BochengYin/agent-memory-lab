"""The repository cap study attributes only an observed second-card contrast."""

import pytest

from tools.memory_rule_search.matrix_decision import summarize


def case(second=True):
    return {"case_id": "repo/claude/task", "repo_id": "repo", "provider": "claude", "task_id": "task",
            "selection": {"max1": {"card_sha256s": ["A"], "body_sha256": "one"},
                          "max2": {"card_sha256s": ["A", "B"] if second else ["A"],
                                   "body_sha256": "both" if second else "one"}}}


def result(planned, arm, target, regression, *, submitted=True):
    sha = planned["selection"][arm]["body_sha256"]
    return {"case_id": planned["case_id"], "arm": arm, "roles": [
        {"role": name, "completed": True, "stdin_submitted": submitted,
         "owned_process_group_absent": True, "memory_sha256": sha}
        for name in ("implementation", "review")
    ], "checks": {"target": target, "regression": regression}}


@pytest.mark.parametrize("observed_r", [False, True, None])
def test_regression_is_recorded_without_changing_target_decision(observed_r):
    planned = case()
    summary = summarize([planned], {planned["case_id"]: {"target": False, "regression": None}},
                        [result(planned, "max1", False, True), result(planned, "max2", True, observed_r)],
                        run_closed=True)
    assert summary["decision"] == "promote_max2"
    assert summary["paired_target"]["gain"] == 1
    assert summary["rows"][0]["baseline_regression"] is None
    assert summary["rows"][0]["regression"]["max2"] is observed_r


def test_equal_exposure_cannot_explain_target_difference():
    planned = case(second=False)
    summary = summarize([planned], {planned["case_id"]: {"target": False}}, [
        result(planned, "max1", False, None), result(planned, "max2", True, True),
    ], run_closed=True)
    assert summary["decision"] == "inconclusive"
    assert summary["paired_target"]["no_second_card_contrast"] == 1
    assert summary["paired_target"]["gain"] == 0


def test_missing_delivery_prevents_an_effect_claim():
    planned = case()
    summary = summarize([planned], {planned["case_id"]: {"target": False}}, [
        result(planned, "max1", False, True), result(planned, "max2", True, True, submitted=False),
    ], run_closed=True)
    assert summary["decision"] == "inconclusive"
    assert summary["paired_target"]["target_or_delivery_unknown"] == 1
