"""Pinned public interpreter evidence and opaque numeric READY requirements."""
from copy import deepcopy
import json

import pytest

from tools.rsi_memory_study import task_environment as env
from tools.rsi_memory_study.task_interpreters import (
    PY38, PY39, validate_task_interpreters, verify_task_interpreter_observations,
)
from tools.rsi_memory_study.five_repo_qualification import (
    verify_qualification_observations, qualification_verdicts_valid,
    qualification_admission_policy, qualification_admission_policy_v2, natural_reference_verdicts_valid,
)
from tests.unit.test_rsi_task_environment import fixture as legacy_fixture, _pin as legacy_pin, _write as legacy_write
from test_rsi_five_repo_scope import scope, write


def fixture(scope):
    path, _, document = scope
    root = path.parent
    spec = document["repositories"][0]
    manifest = json.loads((root / spec["task_environment_manifest_path"]).read_bytes())
    reader = lambda pin: env._document(env._pin(root, pin))
    return root, manifest, reader


def test_pytest38_and39_are_finite_and_other_subjects_cannot_borrow38():
    for policy in (PY38, PY39):
        assert validate_task_interpreters({"task": policy}, scenario_id="swe-context-pytest-online10-v1", task_ids=("task",))
    with pytest.raises(ValueError):
        validate_task_interpreters({"task": PY38}, scenario_id="swe-context-pylint-online10-v1", task_ids=("task",))
    with pytest.raises(ValueError):
        validate_task_interpreters({"task": PY39}, scenario_id="swe-context-django-heldout", task_ids=("task",))


@pytest.mark.parametrize("damage", [None, "wrong-version", "subject-fallback", "missing-pytest-alias", "skip", "bool-count", "same-receipt"])
def test_public_interpreter_smokes_are_real_closed_and_candidate_first(scope, damage):
    root, manifest, reader = fixture(scope)
    document = deepcopy(reader(manifest["task_interpreter_observations"]))
    row = next(iter(document["observations"].values()))
    if damage == "wrong-version": row["actual_python_version"] = "3.11.9"
    if damage == "subject-fallback": row["candidate_module_paths"]["_pytest"] = "/opt/probe-python39/lib/python3.9/site-packages/_pytest/__init__.py"
    if damage == "missing-pytest-alias": row["candidate_module_paths"].pop("_pytest")
    if damage == "skip": row["public_test_counts"].update(executed=0, passed=0, skipped=1)
    if damage == "bool-count": row["public_test_counts"]["executed"] = True
    if damage == "same-receipt": list(document["observations"].values())[1]["owned_run_receipt"] = row["owned_run_receipt"]
    invoke = lambda: verify_task_interpreter_observations(document, manifest,
        image_content_id=document["image_content_id"], read_ref=reader)
    if damage is None:
        assert invoke() is document
    else:
        with pytest.raises(ValueError): invoke()


@pytest.mark.parametrize("damage", [None, "allskip", "baseline-pass", "reference-fail", "extra-prose", "missing-control", "unjoined-stream"])
def test_new_five_ready_requires_full_actual_unskipped_control_grid(scope, damage):
    root, manifest, reader = fixture(scope)
    document = deepcopy(reader(manifest["qualification_observations"]))
    row = document["junit_counts"][0]
    if damage == "allskip": row.update(executed=0, passed=0, failures=0, skipped=1)
    if damage == "baseline-pass": row.update(failures=0, passed=1)
    if damage == "reference-fail": document["junit_counts"][2].update(failures=1, passed=0)
    if damage == "extra-prose": row["assertion"] = "SYNTHETIC_PRIVATE_PROSE"
    if damage == "missing-control": document["junit_counts"].pop()
    if damage == "unjoined-stream": document["streams"][0]["invocation_ordinal"] = 2
    observed_reader = lambda pin: document if pin == manifest["qualification_observations"] else reader(pin)
    invoke = lambda: verify_qualification_observations(manifest, read_ref=observed_reader)
    if damage is None:
        proof = invoke()
        assert proof["tasks"] == 10 and proof["formal_invocations"] == 40
        assert proof["skipped"] == proof["errors"] == 0 and proof["formal_seconds"] == 180
        assert proof["private_bodies_read"] is proof["classification_changed"] is False
    else:
        with pytest.raises(ValueError): invoke()


def test_new_five_control_cannot_promote_a_300_second_diagnostic_to_formal_readiness(scope):
    root, manifest, reader = fixture(scope)
    pin = next(iter(manifest["qualifications"].values()))["baseline"]
    result_path = root / pin["path"]
    result = json.loads(result_path.read_bytes())
    request_path = result_path.parent / "request.json"
    request = json.loads(request_path.read_bytes())
    request["evaluation_timeout_seconds"] = 300
    result["request_sha256"] = write(request_path, request)
    pin["sha256"] = write(result_path, result)
    with pytest.raises(ValueError, match="formal180"):
        verify_qualification_observations(manifest, read_ref=reader)


def initial_regression_failure(scope):
    root, manifest, reader = fixture(scope)
    document = deepcopy(reader(manifest["qualification_observations"]))
    row = next(r for r in document["junit_counts"] if r["kind"] == "baseline" and r["partition"] == "regression")
    row.update(passed=0, failures=row["executed"])
    next(s for s in document["streams"] if s["invocation_ordinal"] == row["ordinal"])["process_exit_code"] = 1
    pin = manifest["qualifications"][row["task_id"]]["baseline"]
    path = root / pin["path"]; result = json.loads(path.read_bytes()); result["partition_statuses"]["regression"] = "fail"
    pin["sha256"] = write(path, result)
    observed_reader = lambda p: document if p == manifest["qualification_observations"] else reader(p)
    return root, manifest, document, row, observed_reader


def test_new5_initial_regression_assertion_failure_is_admitted_and_kept_as_initial_metric(scope):
    _, manifest, _, row, reader = initial_regression_failure(scope)
    proof = verify_qualification_observations(manifest, read_ref=reader)
    assert qualification_verdicts_valid("baseline", {"target": "fail", "regression": "fail"}, manifest["scenario_id"])
    assert proof["initial_regression_fail_tasks"] == 1
    assert proof["initial_regression"][row["task_id"]] == {"status": "fail", "executed": 1, "passed": 0, "failures": 1, "errors": 0, "skipped": 0}
    assert proof["classification_changed"] is False
    assert proof["qualification_admission_policy"]["memory_writeback"] == "unchanged_target_and_regression_dual_PASS"


@pytest.mark.parametrize("defect", ["error", "skip", "wrong-process-exit", "verdict-count-mismatch"])
def test_initial_regression_failure_needs_complete_assertion_witness(scope, defect):
    root, manifest, document, row, reader = initial_regression_failure(scope)
    if defect == "error": row.update(errors=1, failures=0)
    if defect == "skip": row.update(skipped=1, failures=0, executed=0)
    if defect == "wrong-process-exit": next(s for s in document["streams"] if s["invocation_ordinal"] == row["ordinal"])["process_exit_code"] = 2
    if defect == "verdict-count-mismatch":
        pin = manifest["qualifications"][row["task_id"]]["baseline"]; path = root / pin["path"]
        result = json.loads(path.read_bytes()); result["partition_statuses"]["regression"] = "pass"
        pin["sha256"] = write(path, result)
    with pytest.raises(ValueError):
        verify_qualification_observations(manifest, read_ref=reader)


def reference_regression_failure(scope):
    root, manifest, reader = fixture(scope)
    document = deepcopy(reader(manifest["qualification_observations"]))
    row = next(r for r in document["junit_counts"] if r["kind"] == "reference" and r["partition"] == "regression")
    row.update(passed=0, failures=row["executed"])
    next(s for s in document["streams"] if s["invocation_ordinal"] == row["ordinal"])["process_exit_code"] = 1
    pin = manifest["qualifications"][row["task_id"]]["reference"]; path = root / pin["path"]
    result = json.loads(path.read_bytes()); result["partition_statuses"]["regression"] = "fail"
    pin["sha256"] = write(path, result)
    return root, manifest, document, row, lambda p: document if p == manifest["qualification_observations"] else reader(p)


def test_gold_regression_assertion_failure_preserves_primary_target_and_actual_r_context(scope):
    _, manifest, _, row, reader = reference_regression_failure(scope)
    assert qualification_verdicts_valid("reference", {"target": "pass", "regression": "fail"}, manifest["scenario_id"])
    proof = verify_qualification_observations(manifest, read_ref=reader)
    assert proof["reference_regression_fail_tasks"] == 1
    assert proof["reference_regression"][row["task_id"]] == {"status": "fail", "executed": 1, "passed": 0, "failures": 1, "errors": 0, "skipped": 0}
    assert proof["natural_reference_expected_partition_statuses"][row["task_id"]] == {"target": "pass", "regression": "fail"}
    assert proof["qualification_admission_policy"]["memory_writeback"] == "unchanged_target_and_regression_dual_PASS"
    assert proof["classification_changed"] is False


@pytest.mark.parametrize("defect", ["error", "skip", "wrong-process-exit", "verdict-count-mismatch"])
def test_gold_regression_failure_requires_real_complete_assertion_evidence(scope, defect):
    root, manifest, document, row, reader = reference_regression_failure(scope)
    if defect == "error": row.update(errors=1, failures=0)
    if defect == "skip": row.update(skipped=1, failures=0, executed=0)
    if defect == "wrong-process-exit": next(s for s in document["streams"] if s["invocation_ordinal"] == row["ordinal"])["process_exit_code"] = 2
    if defect == "verdict-count-mismatch":
        pin = manifest["qualifications"][row["task_id"]]["reference"]; path = root / pin["path"]
        result = json.loads(path.read_bytes()); result["partition_statuses"]["regression"] = "pass"
        pin["sha256"] = write(path, result)
    with pytest.raises(ValueError):
        verify_qualification_observations(manifest, read_ref=reader)


def test_gold_target_assertion_failure_is_still_unqualified(scope):
    root, manifest, reader = fixture(scope)
    document = deepcopy(reader(manifest["qualification_observations"]))
    row = next(r for r in document["junit_counts"] if r["kind"] == "reference" and r["partition"] == "target")
    row.update(passed=0, failures=row["executed"])
    next(s for s in document["streams"] if s["invocation_ordinal"] == row["ordinal"])["process_exit_code"] = 1
    assert not qualification_verdicts_valid("reference", {"target": "fail", "regression": "pass"}, manifest["scenario_id"])
    with pytest.raises(ValueError):
        verify_qualification_observations(manifest, read_ref=lambda p: document if p == manifest["qualification_observations"] else reader(p))


@pytest.mark.parametrize("regression", ["pass", "fail"])
def test_natural_gold_needs_target_pass_and_same_actual_regression_as_instrumented(regression):
    scenario = "swe-context-pylint-online10-v1"
    instrumented = {"target": "pass", "regression": regression}
    assert natural_reference_verdicts_valid(dict(instrumented), instrumented, scenario)
    assert not natural_reference_verdicts_valid({"target": "fail", "regression": regression}, instrumented, scenario)
    assert not natural_reference_verdicts_valid({"target": "pass", "regression": "pass" if regression == "fail" else "fail"}, instrumented, scenario)


def test_exact_known_v2_observation_replays_under_v3_without_rewriting_raw_or_inheriting_model_q(scope):
    _, manifest, reader = fixture(scope)
    document = deepcopy(reader(manifest["qualification_observations"]))
    document["qualification_admission_policy"] = qualification_admission_policy_v2()
    original = deepcopy(document)
    proof = verify_qualification_observations(manifest, read_ref=lambda p: document if p == manifest["qualification_observations"] else reader(p))
    assert document == original
    assert proof["qualification_admission_policy"] == qualification_admission_policy()
    assert proof["observation_qualification_admission_policy"] == qualification_admission_policy_v2()
    assert proof["observation_policy_compatibility"] == "exact_known_v2_observation_replayed_under_v3; no_model_qualification_inherited"


@pytest.mark.parametrize("policy", ["unknown-schema", "modified-v2", "typed-v2-field"])
def test_unknown_or_modified_observation_policy_cannot_borrow_v2_compatibility(scope, policy):
    _, manifest, reader = fixture(scope)
    document = deepcopy(reader(manifest["qualification_observations"]))
    declared = qualification_admission_policy_v2()
    if policy == "unknown-schema": declared["schema"] = "rsi-memory-v1.new-five-environment-admission/v900"
    if policy == "modified-v2": declared["instrumented_reference"] = "permit_errors"
    if policy == "typed-v2-field": declared["baseline_regression_fail_process_exit"] = True
    document["qualification_admission_policy"] = declared
    with pytest.raises(ValueError, match="fixed pre-model"):
        verify_qualification_observations(manifest, read_ref=lambda p: document if p == manifest["qualification_observations"] else reader(p))


def test_legacy_initial_regression_fail_is_still_rejected_by_task_environment(legacy_fixture):
    f = legacy_fixture
    pin = f.manifest["qualifications"]["exp-one"]["baseline"]; path = f.root / pin["path"]
    result = json.loads(path.read_bytes()); result["partition_statuses"]["regression"] = "fail"
    pin["sha256"] = legacy_write(path, result); legacy_write(f.path, f.manifest)
    assert not qualification_verdicts_valid("baseline", result["partition_statuses"], "swe-context-xarray-online10-v1")
    with pytest.raises(env.TaskEnvironmentError, match="partition verdicts"):
        env.verify_task_environment(f.root, legacy_pin(f.root, f.path))
