"""Synthetic-only contract tests; these results are not task-efficacy evidence."""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import textwrap

import pytest

from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import (
    TransferableLessonMemory,
    render_lessons_prompt,
    select_cards,
)
from tools.memory_rule_search.loop import RuleSearch
from tools.memory_rule_search.selector import BASELINE_POLICY, select_context


@pytest.fixture
def suite():
    return {
        "schema": "memory-rule-search.suite/v1",
        "case_ids": ["synthetic-a", "synthetic-b"],
        "setup": {"fixture": "synthetic-only", "budget": "fixed-test-budget"},
    }


def _card(memory_id, concepts, *, trigger="Synthetic applicability condition."):
    return TransferableLessonMemory(
        memory_id=memory_id,
        source_task_id="synthetic-source",
        source_revision="synthetic-revision",
        invariant="Preserve the documented synthetic normalization invariant.",
        concepts=concepts,
        affected_surfaces=("synthetic.normalize",),
        trigger=trigger,
        verification_contexts=("synthetic direct input", "synthetic composed input"),
        change_summary="A synthetic source corrected normalization.",
        preserve="Preserve already normalized inputs.",
        do_not_apply_when="The public operation is unrelated to normalization.",
        source_target_passed=True,
        source_regression_passed=True,
        source_outcome="first_try_success",
    )


def _encode(text):
    # Deliberately a local proxy, never provider billing or model execution.
    return text.split()


def _results(
    pending,
    *,
    incumbent_target=(False, True),
    candidate_target=(True, True),
    incumbent_regression=(True, True),
    candidate_regression=(True, True),
    incumbent_tokens=100,
    candidate_tokens=100,
):
    request = pending["request"]
    rows = []
    for index, case_id in enumerate(request["case_ids"]):
        row = {"case_id": case_id}
        for arm, targets, regressions, tokens in (
            ("incumbent", incumbent_target, incumbent_regression, incumbent_tokens),
            ("candidate", candidate_target, candidate_regression, candidate_tokens),
        ):
            row[arm] = {
                "policy_sha256": request[arm]["sha256"],
                "run_id": f"synthetic-{pending['request_sha256'][:12]}-{arm}-{index}",
                "target": targets[index],
                "regression": regressions[index],
                "tokens": tokens,
                "elapsed_seconds": 1.0,
            }
        rows.append(row)
    return {
        "schema": "memory-rule-search.results/v1",
        "request_sha256": pending["request_sha256"],
        "rows": rows,
    }


def _assert_verdict(verdict, decision):
    assert verdict["decision"] == decision
    assert isinstance(verdict["reason"], str) and verdict["reason"]
    assert "metrics" in verdict


def test_baseline_selector_preserves_existing_v2_selection_and_rendering():
    weak = _card("synthetic-weak", ("normalize",))
    strong = _card("synthetic-strong", ("normalize", "path"))
    tied = _card("synthetic-tied", ("normalize", "path"))
    unrelated = _card("synthetic-unrelated", ("tokenizer",))
    cards = (weak, strong, unrelated, tied)
    task = "normalize a path"

    chosen, body = select_context(cards, task, BASELINE_POLICY, _encode)

    assert chosen == select_cards(cards, task) == (strong, tied)
    assert body == render_lessons_prompt(chosen, task)


def test_threshold_abstains_and_trigger_prose_does_not_invent_concept_matches():
    one_match = _card("synthetic-one", ("normalize",))
    trigger_only = _card("synthetic-trigger", ("tokenizer",), trigger="normalize a path")
    cards = (one_match, trigger_only)

    assert select_context(cards, "normalize a path", BASELINE_POLICY, _encode)[0] == (
        one_match,
    )
    assert select_context(
        cards, "normalize a path", {**BASELINE_POLICY, "min_concept_matches": 2}, _encode
    ) == ((), "")
    assert select_context((trigger_only,), "normalize a path", BASELINE_POLICY, _encode) == (
        (), ""
    )


def test_recent_tie_break_does_not_promote_a_weaker_match_above_a_stronger_one():
    older = _card("synthetic-older", ("normalize", "path"))
    newer = _card("synthetic-newer", ("normalize", "path"))
    newest_weak = _card("synthetic-newest-weak", ("normalize",))
    selected, _ = select_context(
        (older, newer, newest_weak), "normalize path",
        {**BASELINE_POLICY, "tie_break": "recent"}, _encode,
    )
    assert selected == (newer, older)


def test_two_iterations_promote_target_gain_then_retain_on_regression_loss(tmp_path, suite):
    with RuleSearch(tmp_path / "synthetic.sqlite") as search:
        first = search.propose(suite)
        assert first["status"] == "ready"
        baseline = first["request"]["incumbent"]
        assert baseline["policy"] == BASELINE_POLICY
        assert first["request"]["candidate"]["policy"]["min_concept_matches"] == 2
        verdict = search.record(_results(first))
        _assert_verdict(verdict, "promoted")
        assert search.status()["incumbent"] == first["request"]["candidate"]

        second = search.propose(suite)
        assert second["status"] == "ready"
        assert second["request"]["incumbent"] == first["request"]["candidate"]
        assert second["request"]["candidate"]["policy"]["min_concept_matches"] == 3
        verdict = search.record(_results(
            second, incumbent_target=(False, True), candidate_target=(True, True),
            candidate_regression=(True, False), candidate_tokens=1,
        ))
        _assert_verdict(verdict, "retained")
        state = search.status()
        assert state["incumbent"] == first["request"]["candidate"]
        assert len(state["rounds"]) == 2
        assert all(row["verdict"]["metrics"] is not None for row in state["rounds"])


def test_five_single_field_proposals_even_when_no_candidate_promotes(tmp_path, suite):
    with RuleSearch(tmp_path / "synthetic.sqlite") as search:
        changes = []
        for _ in range(5):
            proposal = search.propose(suite)
            assert proposal["status"] == "ready"
            request = proposal["request"]
            assert request["incumbent"]["policy"] == BASELINE_POLICY
            changes.append((request["change"]["field"], request["change"]["to"]))
            _assert_verdict(search.record(_results(
                proposal, incumbent_target=(True, True),
            )), "retained")
        assert changes == [
            ("min_concept_matches", 2),
            ("min_concept_matches", 3),
            ("min_concept_matches", 4),
            ("max_cards", 1),
            ("tie_break", "recent"),
        ]
        assert search.propose(suite)["status"] == "exhausted"


def test_unknown_target_is_inconclusive_without_changing_incumbent(tmp_path, suite):
    with RuleSearch(tmp_path / "synthetic.sqlite") as search:
        pending = search.propose(suite)
        verdict = search.record(_results(pending, candidate_target=(None, True)))
        _assert_verdict(verdict, "inconclusive")
        assert search.status()["incumbent"] == pending["request"]["incumbent"]
        assert search.propose(suite)["request_sha256"] != pending["request_sha256"]


@pytest.mark.parametrize("change", ["missing_case", "duplicate_case", "foreign_case",
                                   "policy_mismatch", "request_mismatch", "reused_run_id"])
def test_invalid_evidence_cannot_close_or_promote_a_round(tmp_path, suite, change):
    with RuleSearch(tmp_path / "synthetic.sqlite") as search:
        pending = search.propose(suite)
        results = _results(pending)
        if change == "missing_case":
            results["rows"].pop()
        elif change == "duplicate_case":
            results["rows"][1]["case_id"] = results["rows"][0]["case_id"]
        elif change == "foreign_case":
            results["rows"][1]["case_id"] = "synthetic-unassigned"
        elif change == "policy_mismatch":
            results["rows"][0]["candidate"]["policy_sha256"] = "0" * 64
        elif change == "request_mismatch":
            results["request_sha256"] = "0" * 64
        else:
            results["rows"][0]["candidate"]["run_id"] = results["rows"][0]["incumbent"]["run_id"]

        with pytest.raises(ValueError):
            search.record(results)
        state = search.status()
        assert state["incumbent"] == pending["request"]["incumbent"]
        assert state["rounds"][0]["verdict"] is None
        assert search.propose(suite)["request_sha256"] == pending["request_sha256"]


def test_pending_request_and_record_survive_restart_without_duplicate_rounds(tmp_path, suite):
    database = tmp_path / "synthetic.sqlite"
    with RuleSearch(database) as search:
        pending = search.propose(suite)
        repeated = search.propose(copy.deepcopy(suite))
        assert repeated["status"] == "awaiting_results"
        assert repeated["request"] == pending["request"]
        assert repeated["request_sha256"] == pending["request_sha256"]

    with RuleSearch(database) as search:
        restored = search.propose(suite)
        assert restored == repeated
        result = _results(restored)
        verdict = search.record(result)
        assert search.record(copy.deepcopy(result)) == verdict
        assert len(search.status()["rounds"]) == 1

    with RuleSearch(database) as search:
        state = search.status()
        assert state["incumbent"] == pending["request"]["candidate"]
        assert len(state["rounds"]) == 1
        conflicting = copy.deepcopy(result)
        conflicting["rows"][0]["candidate"]["tokens"] = 99
        with pytest.raises(ValueError):
            search.record(conflicting)
        assert search.status() == state


def test_different_suite_cannot_replace_a_pending_comparison(tmp_path, suite):
    with RuleSearch(tmp_path / "synthetic.sqlite") as search:
        pending = search.propose(suite)
        changed = {**suite, "setup": {"fixture": "a-different-synthetic-setup"}}
        with pytest.raises(ValueError):
            search.propose(changed)
        assert search.propose(suite)["request_sha256"] == pending["request_sha256"]


def test_old_run_evidence_cannot_be_reused_in_a_new_round(tmp_path, suite):
    with RuleSearch(tmp_path / "synthetic.sqlite") as search:
        first = _results(search.propose(suite))
        search.record(first)
        pending = search.propose(suite)
        second = _results(pending)
        second["rows"][0]["candidate"]["run_id"] = first["rows"][0]["incumbent"]["run_id"]

        with pytest.raises(ValueError, match="already recorded"):
            search.record(second)

        # The failure did not close the round or reserve any of its other run IDs.
        assert search.propose(suite)["request_sha256"] == pending["request_sha256"]
        assert search.record(_results(pending))["decision"] == "promoted"


def test_evaluator_failure_is_recorded_as_inconclusive_not_test_failure(tmp_path, suite):
    with RuleSearch(tmp_path / "synthetic.sqlite") as search:
        pending = search.propose(suite)
        verdict = search.fail(pending["request_sha256"], "synthetic adapter interrupted")
        _assert_verdict(verdict, "inconclusive")
        assert search.status()["incumbent"] == pending["request"]["incumbent"]
        assert search.status()["rounds"][0]["verdict"] == verdict
        assert search.propose(suite)["request_sha256"] != pending["request_sha256"]


def test_lower_cost_cannot_compensate_for_a_target_loss_on_another_case(tmp_path, suite):
    with RuleSearch(tmp_path / "synthetic.sqlite") as search:
        pending = search.propose(suite)
        verdict = search.record(_results(
            pending, incumbent_target=(True, False), candidate_target=(False, True),
            incumbent_tokens=1000, candidate_tokens=1,
        ))
        _assert_verdict(verdict, "retained")
        assert search.status()["incumbent"] == pending["request"]["incumbent"]


def test_equal_per_case_quality_can_promote_measured_token_savings(tmp_path, suite):
    with RuleSearch(tmp_path / "synthetic.sqlite") as search:
        pending = search.propose(suite)
        verdict = search.record(_results(
            pending, incumbent_target=(True, True), candidate_target=(True, True),
            incumbent_tokens=100, candidate_tokens=90,
        ))
        _assert_verdict(verdict, "promoted")
        assert search.status()["incumbent"] == pending["request"]["candidate"]


def test_missing_cost_is_not_imputed_as_zero_for_cost_only_promotion(tmp_path, suite):
    with RuleSearch(tmp_path / "synthetic.sqlite") as search:
        pending = search.propose(suite)
        verdict = search.record(_results(
            pending, incumbent_target=(True, True), candidate_target=(True, True),
            incumbent_tokens=100, candidate_tokens=None,
        ))
        _assert_verdict(verdict, "retained")
        assert verdict["metrics"]["candidate"]["tokens"]["total"] is None
        assert search.status()["incumbent"] == pending["request"]["incumbent"]


def test_cli_runs_a_real_synthetic_selector_evaluator_and_persists_both_rounds(tmp_path, suite):
    root = Path(__file__).resolve().parents[2]
    suite_file = tmp_path / "synthetic-suite.json"
    suite_file.write_text(json.dumps(suite), encoding="utf-8")
    evidence_file = tmp_path / "synthetic-evaluator-observations.jsonl"
    adapter = tmp_path / "synthetic_evaluator.py"
    adapter.write_text(textwrap.dedent("""\
        # Synthetic test oracle only; this is not empirical coding-task evidence.
        import json
        from pathlib import Path
        import sys

        from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import (
            TransferableLessonMemory,
        )
        from tools.memory_rule_search.selector import select_context

        envelope = json.load(sys.stdin)
        request = envelope["request"]
        card = TransferableLessonMemory(
            memory_id="synthetic-normalization", source_task_id="synthetic-source",
            source_revision="synthetic-revision",
            invariant="Normalize synthetic paths without changing normalized inputs.",
            concepts=("normalize", "path"), affected_surfaces=("synthetic.normalize",),
            trigger="A synthetic normalization request.",
            verification_contexts=("synthetic direct input", "synthetic composed input"),
            change_summary="Corrected a synthetic normalization rule.",
            preserve="Preserve normalized inputs.",
            do_not_apply_when="The public request is unrelated to paths.",
            source_target_passed=True, source_regression_passed=True,
            source_outcome="first_try_success",
        )
        # Weak evidence should abstain; the explicit two-concept request should select.
        fixtures = {
            "synthetic-a": ("normalize", ()),
            "synthetic-b": ("normalize path", (card.memory_id,)),
        }
        rows, observations = [], []
        for case_id in request["case_ids"]:
            task, expected = fixtures[case_id]
            row = {"case_id": case_id}
            for arm in ("incumbent", "candidate"):
                binding = request[arm]
                selected, body = select_context((card,), task, binding["policy"], str.split)
                actual = tuple(item.memory_id for item in selected)
                row[arm] = {
                    "policy_sha256": binding["sha256"],
                    "run_id": f"synthetic-{envelope['request_sha256']}-{arm}-{case_id}",
                    "target": actual == expected,
                    "regression": case_id == "synthetic-a" or actual == expected,
                    "tokens": len(body.split()), "elapsed_seconds": 0,
                }
                observations.append({
                    "round": request["round"], "arm": arm, "case_id": case_id,
                    "policy_sha256": binding["sha256"],
                    "threshold": binding["policy"]["min_concept_matches"],
                    "selected_memory_ids": list(actual),
                })
            rows.append(row)
        with Path(sys.argv[1]).open("a", encoding="utf-8") as stream:
            for observation in observations:
                stream.write(json.dumps(observation) + "\\n")
        print(json.dumps({
            "schema": "memory-rule-search.results/v1",
            "request_sha256": envelope["request_sha256"], "rows": rows,
        }))
        """), encoding="utf-8")
    database = tmp_path / "synthetic-cli.sqlite"
    command = [sys.executable, "-B", "-m", "tools.memory_rule_search", "--state", str(database)]
    environment = {
        "PATH": os.defpath,
        "PYTHONPATH": os.pathsep.join((str(root / "src"), str(root))),
        "PYTHONDONTWRITEBYTECODE": "1",
    }

    completed = subprocess.run(
        [*command, "run", "--suite", str(suite_file), "--rounds", "2", "--evaluator",
         sys.executable, "-B", str(adapter), str(evidence_file)],
        cwd=root, env=environment, capture_output=True, text=True, check=True, timeout=20,
    )
    result = json.loads(completed.stdout)
    assert result["status"] == "round_budget_reached"
    assert [row["verdict"]["decision"] for row in result["rounds"]] == [
        "promoted", "retained"
    ]
    assert result["incumbent"]["policy"]["min_concept_matches"] == 2
    observations = [json.loads(line) for line in evidence_file.read_text().splitlines()]
    assert len(observations) == 8
    for number, thresholds in ((1, {1, 2}), (2, {2, 3})):
        rows = [row for row in observations if row["round"] == number]
        assert {row["threshold"] for row in rows} == thresholds
        assert {row["arm"] for row in rows} == {"incumbent", "candidate"}
        assert {row["case_id"] for row in rows} == set(suite["case_ids"])
        assert len({row["policy_sha256"] for row in rows}) == 2
    assert next(row for row in observations if row["threshold"] == 1 and
                row["case_id"] == "synthetic-a")["selected_memory_ids"]
    assert next(row for row in observations if row["threshold"] == 2 and
                row["case_id"] == "synthetic-a")["selected_memory_ids"] == []

    restarted = subprocess.run(
        [*command, "status"], cwd=root, env=environment, capture_output=True,
        text=True, check=True, timeout=20,
    )
    state = json.loads(restarted.stdout)
    assert state["incumbent"] == result["incumbent"]
    assert len(state["rounds"]) == 2
    assert [row["request_sha256"] for row in state["rounds"]] == [
        row["request_sha256"] for row in result["rounds"]
    ]
