"""Scalar diagnostics bind exact telemetry and never supply a scoring rule."""
from copy import deepcopy

import pytest

from agent_memory_lab.models.evaluation import EvaluationInvocationScalar, EvaluationPartition, TestExecutionState as ExecutionState
from tools.rsi_memory_study.evaluation_scalar_audit import CONTRACT, audit_scalars
from tools.rsi_memory_study.run_multirepo import summarize


def payload(code):
    return {**CONTRACT, "invocations": [EvaluationInvocationScalar(
        1, EvaluationPartition.TARGET, ExecutionState.COMPLETED, code).as_dict()]}


@pytest.mark.parametrize("code", [0, 1, 2, 5, None])
def test_exit_diagnostic_identity_without_inferred_test_counts_or_scoring(code):
    observed = audit_scalars({"attempts": [{"evaluation_id": "synthetic", "evaluation_scalar_diagnostics": payload(code)}]}, required=True)
    row = observed["attempts"][0]
    assert row["status"] == "OBSERVED"
    assert len(row["payload_sha256"]) == 64
    assert row["invocations"][0]["process_exit_code"] == code
    assert row["invocations"][0]["collected_test_count"] is None
    assert row["invocations"][0]["executed_test_count"] is None
    assert observed["classification_input"] is observed["count_inference"] is False
    # Process exit five has no authority to erase independently verified T PASS.
    metrics = summarize([{"formal_evidence_valid": True, "target_pass": True, "regression_pass": False,
        "target_success": True, "joint_success": False, "evaluation_scalar_diagnostics": observed}])
    assert metrics["target_pass"] == metrics["regression_fail"] == 1


def test_no_observation_remains_unknown_and_new_formal_evaluation_requires_one():
    result = audit_scalars({"attempts": [{"evaluation_id": None}]}, required=True)
    row = result["attempts"][0]
    assert row["status"] == "UNKNOWN_NOT_OBSERVED"
    assert row["invocations"] is row["payload_sha256"] is None
    with pytest.raises(ValueError, match="requires actual"):
        audit_scalars({"attempts": [{"evaluation_id": "synthetic"}]}, required=True)
    assert audit_scalars({"attempts": [{"evaluation_id": "legacy"}]})["attempts"][0]["invocations"] is None


@pytest.mark.parametrize("damage", ["private", "count", "bool", "ordinal", "unknown-exit", "classifier", "scope", "duplicate-order"])
def test_untrusted_scalar_claims_are_rejected(damage):
    value = deepcopy(payload(None))
    row = value["invocations"][0]
    if damage == "private": row["stdout"] = "synthetic private prose"
    if damage == "count": row["executed_test_count"] = 0
    if damage == "bool": row["process_exit_code"] = False
    if damage == "ordinal": row["ordinal"] = True
    if damage == "unknown-exit": row["process_exit_code_status"] = "OBSERVED"
    if damage == "classifier": value["verdicts_changed"] = True
    if damage == "scope": value["scope"] = "test_count_oracle"
    if damage == "duplicate-order": value["invocations"].append(deepcopy(row))
    with pytest.raises(ValueError):
        audit_scalars({"attempts": [{"evaluation_scalar_diagnostics": value}]})
