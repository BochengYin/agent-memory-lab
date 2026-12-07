"""Decision contracts for the approved four-cell development confirmation."""

import pytest

from tools.personal_memory.mechanism_fourcell import CELLS, decide


def rows(old_none=False, new_memory=True, new_none=False, old_memory=False, regression=True):
    return [{"cell_id": cell[0], "target": value, "regression": regression,
             "status": "scored", "owned_absence_verified": True, "credit_stop": False}
            for cell, value in zip(CELLS, (old_none, new_memory, new_none, old_memory), strict=True)]


def test_protocol_and_memory_gains_are_different_observations():
    result = decide(rows(new_none=True))
    assert result["protocol_adoption"] == "adopt_development_candidate"
    assert result["memory_benefit"] == "tie"


def test_new_memory_must_improve_over_fresh_old_memory():
    result = decide(rows(old_memory=True))
    assert result["protocol_adoption"] == "retain_incumbent"
    assert result["memory_benefit"] == "gain"


def test_none_target_reversal_prevents_protocol_adoption():
    result = decide(rows(old_none=True))
    assert result["protocol_adoption"] == "retain_incumbent"
    assert result["memory_benefit"] == "gain"


def test_regression_failure_is_observation_only():
    passed = decide(rows(regression=True))
    failed = decide(rows(regression=False))
    assert passed == failed
    assert failed["protocol_adoption"] == "adopt_development_candidate"
    assert failed["regression_used_for_adoption"] is False


@pytest.mark.parametrize("bad", [None, "PASS", 1])
def test_missing_or_non_boolean_targets_cannot_be_adopted(bad):
    cells = rows()
    cells[-1]["target"] = bad
    assert decide(cells)["protocol_adoption"] == "inconclusive"


@pytest.mark.parametrize("bad", ["status", "owned_absence_verified", "credit_stop"])
def test_raw_target_without_audited_closure_is_not_evidence(bad):
    cells = rows()
    cells[1][bad] = "unscored" if bad == "status" else bad == "credit_stop"
    result = decide(cells)
    assert result["protocol_adoption"] == "inconclusive"
    assert result["memory_benefit"] == "unknown"


def test_missing_cell_is_not_a_failed_test():
    result = decide(rows()[:-1])
    assert result["protocol_adoption"] == "inconclusive"
    assert result["targets"]["incumbent_memory"] is None
    assert result["memory_benefit"] == "gain"


def test_duplicate_cells_are_rejected():
    cells = rows()
    with pytest.raises(ValueError, match="duplicate"):
        decide(cells + [cells[0]])
