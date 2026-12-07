"""Read only pinned scalar qualification metadata for the new-five READY gate.

No JUnit XML, grader stream, guard source, assertion, or reference body is read.
Count observations come from the separately pinned controlled JUnit instrument;
they never replace or reinterpret the formal target/regression classifier.
"""
from __future__ import annotations

import re

from tools.rsi_memory_study.five_repo_inventory import NEW_REPO_IDS
from tools.rsi_memory_study.run_sequence import canonical

_HASH = re.compile(r"[a-f0-9]{64}\Z")


def new_five_scenario(scenario_id):
    return any(scenario_id == "swe-context-" + repo + "-online10-v1" for repo in NEW_REPO_IDS)


def qualification_admission_policy_v2():
    """Exact known earlier measurement certificate; never a model-q alias."""
    return {"schema": "rsi-memory-v1.new-five-environment-admission/v2",
        "baseline_target": "actual_assertion_fail; positive_executed; zero_errors_and_skips",
        "baseline_regression": "actual_pass_or_assertion_fail; all_cases_executed; zero_errors_and_skips",
        "baseline_regression_fail_process_exit": 1,
        "instrumented_reference": "target_and_regression_actual_pass; positive_executed; zero_errors_and_skips",
        "natural_reference": "target_and_regression_actual_pass; same_request_snapshot; no_junit_instrumentation",
        "natural_reference_gate": "separately_pinned_final_aggregate_replayed_before_campaign_READY",
        "initial_regression_failure": "record_as_initial_state_metric; not_agent_regression",
        "formal_seconds": 180, "main_classifier_changed": False,
        "memory_writeback": "unchanged_target_and_regression_dual_PASS"}


def qualification_admission_policy():
    """Current primary-T admission; regression outcomes remain independent."""
    value = qualification_admission_policy_v2()
    value.update(schema="rsi-memory-v1.new-five-environment-admission/v3",
        instrumented_reference="target_actual_pass; regression_actual_pass_or_assertion_fail; all_cases_executed; zero_errors_and_skips",
        natural_reference="target_actual_pass; regression_same_as_instrumented_reference; same_request_snapshot; no_junit_instrumentation",
        regression_assertion_fail_process_exit=1,
        reference_regression_failure="record_as_reference_state_metric; not_primary_target_eligibility_or_agent_regression")
    return value


def qualification_observation_policy_valid(value):
    """Recognize exact immutable v2 or v3 observation policy, then replay v3."""
    return type(value) is dict and canonical(value) in (
        canonical(qualification_admission_policy()), canonical(qualification_admission_policy_v2()))


def qualification_verdicts_valid(kind, actual, scenario_id):
    """Pure status gate. Counts/lifecycle/natural controls remain separate gates."""
    if (type(kind) is not str or kind not in ("baseline", "reference")
            or type(actual) is not dict or set(actual) != {"target", "regression"}
            or any(type(v) is not str for v in actual.values())):
        return False
    expected_target = "fail" if kind == "baseline" else "pass"
    regression = ("pass", "fail") if new_five_scenario(scenario_id) else ("pass",)
    return actual["target"] == expected_target and actual["regression"] in regression


def qualification_counts_valid(kind, partition, actual, scenario_id):
    """Pure numeric gate, without reading test names, source or private output."""
    keys = ("testcase_count", "executed", "passed", "failures", "errors", "skipped")
    if (kind not in ("baseline", "reference") or partition not in ("target", "regression")
            or type(actual) is not dict or any(type(actual.get(k)) is not int or actual[k] < 0 for k in keys)
            or not actual["executed"] == actual["testcase_count"] > 0
            or actual["errors"] != 0 or actual["skipped"] != 0
            or actual["passed"] + actual["failures"] != actual["executed"]):
        return False
    if kind == "baseline" and partition == "target":
        return actual["failures"] > 0
    if partition == "regression" and new_five_scenario(scenario_id):
        return True
    return actual["passed"] == actual["executed"] and actual["failures"] == 0


def natural_reference_verdicts_valid(actual, instrumented, scenario_id):
    return (qualification_verdicts_valid("reference", actual, scenario_id)
            and qualification_verdicts_valid("reference", instrumented, scenario_id)
            and actual == instrumented)


def _require(value, message):
    if not value:
        raise ValueError(message)


def verify_qualification_observations(manifest, *, read_ref):
    _require(new_five_scenario(manifest.get("scenario_id")), "finite new-five qualification scope required")
    document = read_ref(manifest.get("qualification_observations"))
    _require(document.get("schema") == "rsi-memory-v1.opaque-grader-streams/v1"
             and document.get("provider_called") is False and document.get("raw_content_displayed") is False,
             "pinned opaque scalar qualification instrument required")
    _require(qualification_observation_policy_valid(document.get("qualification_admission_policy")),
             "new-five scalar controls must declare the fixed pre-model admission policy")
    rows = document.get("junit_counts")
    fields = {"ordinal", "task_id", "kind", "partition", "junit_present", "junit_sha256", "testcase_count",
              "executed", "passed", "failures", "errors", "skipped"}
    _require(type(rows) is list and rows and len(rows) <= 4096, "bounded actual qualification count observations required")
    ordinal = []
    groups = {}
    for row in rows:
        _require(type(row) is dict and set(row) == fields
                 and type(row["ordinal"]) is int and row["ordinal"] > 0
                 and row["task_id"] in manifest["tasks"] and row["kind"] in ("baseline", "reference")
                 and row["partition"] in ("target", "regression") and row["junit_present"] is True
                 and type(row["junit_sha256"]) is str and _HASH.fullmatch(row["junit_sha256"]),
                 "complete scalar-only per-invocation JUnit evidence required")
        _require(qualification_counts_valid(row["kind"], row["partition"], row, manifest["scenario_id"]),
                 "qualification cannot admit missing, empty, skipped or errored test controls")
        ordinal.append(row["ordinal"])
        groups.setdefault((row["task_id"], row["kind"], row["partition"]), []).append(row)
    _require(ordinal == list(range(1, len(rows) + 1)), "qualification invocation ordinals must be complete and unique")
    expected = {(task, kind, partition) for task in manifest["tasks"]
                for kind in ("baseline", "reference") for partition in ("target", "regression")}
    _require(set(groups) == expected, "every new-five task needs complete baseline/reference target/regression controls")
    streams = document.get("streams")
    _require(type(streams) is list and len(streams) == len(rows), "all actual evaluator logs need scalar-only sealed stream records")
    stream_ordinals = []
    for stream in streams:
        _require(type(stream) is dict and set(stream) == {"ordinal", "docker_logs_exit_code", "process_exit_code", "invocation_ordinal", "stdout", "stderr"}
                 and type(stream["ordinal"]) is int and type(stream["invocation_ordinal"]) is int
                 and type(stream["docker_logs_exit_code"]) is int and stream["docker_logs_exit_code"] == 0
                 and type(stream["process_exit_code"]) is int and 0 <= stream["process_exit_code"] <= 255,
                 "safe complete evaluator stream hash records required")
        count_row = next((row for row in rows if row["ordinal"] == stream["invocation_ordinal"]), {})
        should_fail = count_row.get("failures", 0) > 0
        regression_assertion_failure = count_row.get("partition") == "regression" and should_fail
        _require(stream["process_exit_code"] == 1 if regression_assertion_failure else
                 stream["process_exit_code"] != 0 if should_fail else stream["process_exit_code"] == 0,
                 "observed evaluator process exit disagrees with the required qualification control")
        for key in ("stdout", "stderr"):
            witness = stream[key]
            _require(type(witness) is dict and set(witness) == {"sha256", "bytes"}
                     and type(witness["sha256"]) is str and _HASH.fullmatch(witness["sha256"])
                     and type(witness["bytes"]) is int and witness["bytes"] >= 0,
                     "grader stream content must remain excluded from readiness metadata")
        stream_ordinals.append(stream["invocation_ordinal"])
    _require(sorted(stream_ordinals) == ordinal, "scalar counts and owned evaluator streams must join one-to-one")
    initial_regression, reference_regression = {}, {}
    for task_id in manifest["tasks"]:
        for kind in ("baseline", "reference"):
            result = read_ref(manifest["qualifications"][task_id][kind])
            # The raw request is bound by the result. Its path comes from the
            # pinned result's sibling convention, not any grader-provided path.
            result_pin = manifest["qualifications"][task_id][kind]
            request_path = result_pin["path"].rsplit("/", 1)[0] + "/request.json"
            request = read_ref({"path": request_path, "sha256": result.get("request_sha256")})
            _require(type(request.get("evaluation_timeout_seconds")) is int
                     and request["evaluation_timeout_seconds"] == 180,
                     "new-five final environment controls must use the unchanged formal180 budget")
            _require(result.get("status") == "completed" and result.get("provider_called") is False
                     and result.get("owned_cleanup_proven") is result.get("guard_assets_verified") is True
                     and result.get("infrastructure_failure_reason") is None and result.get("exception_type") is None
                     and qualification_verdicts_valid(kind, result.get("partition_statuses"), manifest["scenario_id"]),
                     "new-five qualification result and scalar count observation must both be valid")
            numeric_statuses = {partition: "fail" if any(row["failures"] > 0 for row in groups[(task_id, kind, partition)]) else "pass"
                                for partition in ("target", "regression")}
            _require(result["partition_statuses"] == numeric_statuses,
                     "actual qualification verdicts disagree with executed numeric partition controls")
            regression_rows = groups[(task_id, kind, "regression")]
            (initial_regression if kind == "baseline" else reference_regression)[task_id] = {
                "status": numeric_statuses["regression"],
                **{key: sum(row[key] for row in regression_rows) for key in ("executed", "passed", "failures", "errors", "skipped")}}
            owned = result.get("owned_evaluator_cleanup")
            count = sum(len(groups[(task_id, kind, partition)]) for partition in ("target", "regression"))
            _require(type(owned) is list and len(owned) == count
                     and all(row.get("created") is row.get("removed") is row.get("network_none") is True for row in owned),
                     "numeric qualification observations must cover every owned formal invocation")
    return {"schema": "rsi-memory-v1.five-repo-qualification-scalar-proof/v1", "proof_valid": True,
            "observation_manifest": manifest["qualification_observations"],
            "observation_document_sha256": canonical(document), "tasks": len(manifest["tasks"]),
            "formal_invocations": len(rows), "formal_seconds": 180,
            "executed": sum(row["executed"] for row in rows), "skipped": 0, "errors": 0,
            "initial_regression": initial_regression,
            "initial_regression_fail_tasks": sum(row["status"] == "fail" for row in initial_regression.values()),
            "reference_regression": reference_regression,
            "reference_regression_fail_tasks": sum(row["status"] == "fail" for row in reference_regression.values()),
            "natural_reference_expected_partition_statuses": {task: {"target": "pass", "regression": row["status"]}
                for task, row in reference_regression.items()},
            "qualification_admission_policy": qualification_admission_policy(),
            "observation_qualification_admission_policy": document["qualification_admission_policy"],
            "observation_policy_compatibility": "current_v3" if document["qualification_admission_policy"] == qualification_admission_policy()
                else "exact_known_v2_observation_replayed_under_v3; no_model_qualification_inherited",
            "natural_reference_proof_scope": "separately_pinned_final_aggregate_required_before_campaign_READY",
            "private_bodies_read": False, "classification_changed": False}
