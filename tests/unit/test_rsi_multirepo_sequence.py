"""Protect target-only scoring, whole-repo coverage and causal bank isolation."""
from dataclasses import replace
import os
from pathlib import Path

import pytest

from tools.rsi_memory_study import multirepo_inventory as inventory
from tools.rsi_memory_study.multirepo_inventory import (
    REPO_IDS, repo_spec, qualification_spec, verify_repo_files,
)
from tools.rsi_memory_study.run_multirepo import assignments, configuration, summarize, check_bank


def outcome(target, regression):
    return {"status": "completed", "formal_evidence_valid": True,
            "target_pass": target, "regression_pass": regression,
            "target_success": target, "joint_success": target and regression}


def test_regression_failure_preserves_target_credit():
    r = summarize([outcome(True, False), outcome(False, True)])
    assert r["target_pass"] == 1 and r["target_completion_rate_assigned"] == .5
    assert r["regression_fail"] == r["regression_pass"] == 1
    assert r["joint_pass"] == 0 and r["target_pass_regression_fail"] == 1


def test_changing_only_regression_never_changes_target_rates():
    before = summarize([outcome(True, True), outcome(True, False), outcome(False, True)])
    after = summarize([outcome(True, False), outcome(True, True), outcome(False, False)])
    for key in ("target_pass", "target_fail", "target_unknown", "target_completion_rate_assigned", "target_pass_rate_evaluated"):
        assert before[key] == after[key]
    assert before["regression_pass"] != after["regression_pass"]


def test_timeout_stays_unknown_and_does_not_inflate_denominator_comparison():
    r = summarize([outcome(True, True), {"status": "timeout", "formal_evidence_valid": False,
        "target_pass": None, "regression_pass": None, "target_success": False}])
    assert r["target_completion_rate_assigned"] == .5
    assert r["target_pass_rate_evaluated"] == 1
    assert r["target_unknown"] == r["regression_unknown"] == r["timeouts"] == 1
    assert r["target_fail"] == r["regression_fail"] == 0


def test_capture_timeout_keeps_formal_credit_and_is_separate_from_solver_timeout():
    completed_capture_stop = {**outcome(True, True), "status": "timeout",
        "sequence_audit": {"capture_budget_stop_proven": True}}
    unevaluated_solver_stop = {"status": "timeout", "formal_evidence_valid": False,
        "target_pass": None, "regression_pass": None, "target_success": False,
        "sequence_audit": {"proof_valid":True,"budget_stop_proven": True,"budget_stop_kind":"wall_timeout"}}
    result = summarize([completed_capture_stop, unevaluated_solver_stop, outcome(False, True)])
    assert result["target_pass"] == result["target_fail"] == result["target_unknown"] == 1
    assert result["target_completion_rate_assigned"] == 1 / 3
    assert result["target_pass_rate_evaluated"] == .5
    assert result["regression_pass"] == 2 and result["regression_fail"] == 0
    assert result["timeouts"] == 2 and result["solver_timeouts"] == result["capture_timeouts"] == 1
    assert result["memory_admitted"] == 0


def test_four_complete_public_repo_sequences_have_62_fresh_cells(monkeypatch):
    archive = os.environ.get("AML_PUBLIC_METADATA_ROOT")
    if archive is not None:
        monkeypatch.setattr(inventory, "ROOT", Path(archive).resolve())
    total = 0
    for name, count in zip(REPO_IDS, (10, 16, 3, 2)):
        spec = repo_spec(name)
        paths = (spec.solver_lock_path, spec.task_environment_manifest_path)
        historical_inputs_missing = any(
            path and path.startswith("artifacts/") and not (inventory.ROOT / path).is_file()
            for path in paths
        )
        if archive is not None or not historical_inputs_missing:
            verify_repo_files(spec)
        rows = assignments(spec)
        assert len(rows) == count * 2
        for arm in ("none", "memory"):
            chosen = [r for r in rows if r["arm"] == arm]
            assert [r["task_id"] for r in chosen] == list(spec.task_ids)
            assert [r["position"] for r in chosen] == list(range(1, count + 1))
        assert len({r["cell_id"] for r in rows}) == count * 2
        total += len(rows)
        config = configuration(spec)
        assert config["initial_bank"] == [] and config["solver_seconds"] == 900
        assert config["evaluation_seconds"] == 180 and config["formal_feedback_repair"] is False
    assert total == 62


def test_qualification_is_three_separate_plumbing_cells():
    rows = assignments(qualification_spec())
    assert len(rows) == 3
    assert [r["role"] for r in rows] == ["source", "target", "target"]
    assert [r["arm"] for r in rows] == ["memory", "memory", "none"]
    assert rows[0]["task_id"] != rows[1]["task_id"] == rows[2]["task_id"]


@pytest.mark.parametrize("damage", ["future", "other_repo", "none"])
def test_bank_refuses_future_foreign_repo_and_control_leakage(damage):
    from tests.unit.test_memory_probe_memory_v2 import card
    lesson = replace(card(), source_task_id="previous")
    bank = [{"card": lesson, "source_position": 1, "source_task_id": "previous",
             "source_scenario_id": "swe-context-sympy-10"}]
    row = {"position": 2, "scenario_id": "swe-context-sympy-10", "arm": "memory"}
    if damage == "future": bank[0]["source_position"] = 2
    if damage == "other_repo": bank[0]["source_scenario_id"] = "swe-context-sphinx-16"
    if damage == "none": row["arm"] = "none"
    with pytest.raises(ValueError): check_bank(bank, row)
