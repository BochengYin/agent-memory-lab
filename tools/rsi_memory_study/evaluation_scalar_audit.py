"""Allowlisted invocation diagnostics, independent of target/regression scoring.

Process exit values are evidence about one evaluator container, not test counts
or a second classifier. Missing scalar observations remain unknown. This module
reads telemetry already produced by the trusted evaluator projection only.
"""
from __future__ import annotations

from agent_memory_lab.models.evaluation import EvaluationInvocationScalar, EvaluationPartition, TestExecutionState
from tools.rsi_memory_study.run_sequence import canonical

SCHEMA = "agent-memory-lab.evaluation-invocation-scalars/v1"
CONTRACT = {"schema": SCHEMA, "scope": "evaluator_invocation_container_process_only",
            "verdicts_changed": False, "failure_attribution_inferred": False}


def validate_payload(value):
    if (type(value) is not dict or set(value) != set(CONTRACT) | {"invocations"}
            or any(type(value.get(key)) is not type(expected) or value[key] != expected
                   for key, expected in CONTRACT.items())
            or type(value["invocations"]) is not list or not 1 <= len(value["invocations"]) <= 20000):
        raise ValueError("exact scalar-only evaluator diagnostics required")
    for index, row in enumerate(value["invocations"], 1):
        if type(row) is not dict or set(row) != {"ordinal", "partition", "execution_state", "process_exit_code",
                "process_exit_code_status", "collected_test_count", "executed_test_count", "count_witness_status"}:
            raise ValueError("exact scalar invocation fields required")
        item = EvaluationInvocationScalar(row["ordinal"],
            None if row["partition"] is None else EvaluationPartition(row["partition"]),
            TestExecutionState(row["execution_state"]), row["process_exit_code"],
            row["collected_test_count"], row["executed_test_count"])
        if item.ordinal != index or item.as_dict() != row:
            raise ValueError("ordered scalar records and explicit unknown witnesses required")
    return value


def audit_scalars(telemetry, *, required=False):
    """Commit exact scalar telemetry without inferring counts or T/R outcomes."""
    attempts = telemetry.get("attempts", [])
    if type(required) is not bool or type(attempts) is not list:
        raise ValueError("exact scalar audit policy and attempts required")
    observations = []
    for index, attempt in enumerate(attempts, 1):
        if type(attempt) is not dict:
            raise ValueError("scalar audit attempt must be an object")
        value = attempt.get("evaluation_scalar_diagnostics")
        if value is None:
            if required and attempt.get("evaluation_id") is not None:
                raise ValueError("new scope requires actual evaluator scalar observation")
            observations.append({"attempt_ordinal": index, "status": "UNKNOWN_NOT_OBSERVED",
                                 "payload_sha256": None, "invocations": None})
        else:
            validate_payload(value)
            observations.append({"attempt_ordinal": index, "status": "OBSERVED",
                                 "payload_sha256": canonical(value), "invocations": value["invocations"]})
    return {"schema": "rsi-memory-v1.evaluation-scalar-audit/v1", "contract": dict(CONTRACT),
            "required_for_evaluated_attempts": required, "attempts": observations,
            "classification_input": False, "count_inference": False}
