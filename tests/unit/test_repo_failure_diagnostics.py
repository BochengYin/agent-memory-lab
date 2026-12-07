"""Synthetic local failure-detail contracts; never launch Docker or a provider."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from agent_memory_lab.models.benchmark import GuardVisibility
from agent_memory_lab.models.evaluation import (
    EvaluationAttribution,
    EvaluationExecutionResult,
    EvaluationPhase,
    EvaluationSnapshot,
    PrivateEvaluationResult,
    PrivateTestDetail,
    TaskCorrectnessVerdict,
    TestExecutionState as ExecutionState,
    TestObservation as Observation,
    TestOutcome as Outcome,
)
from agent_memory_lab.models.learning_feedback import EvaluationPartition
from agent_memory_lab.run_records.secret_filtering import ExactValueRunRecordSecretFilter


@pytest.fixture(autouse=True)
def no_external_actors(monkeypatch):
    def denied(*_args, **_kwargs):
        raise AssertionError("local diagnostic unit tests must not launch actors")

    monkeypatch.setattr("subprocess.Popen", denied)
    monkeypatch.setattr("socket.socket", denied)


def _execution(*rows):
    """Build exact typed evidence; each row is partition, outcome, stdout, stderr, exit."""
    observations = tuple(
        Observation(
            invocation_id=f"synthetic-invocation-{index}",
            test_id=f"synthetic-guard-{index}",
            visibility=GuardVisibility.HIDDEN,
            outcome=outcome,
            execution_state=(
                ExecutionState.TIMED_OUT if outcome is Outcome.TIMEOUT else ExecutionState.COMPLETED
            ),
            attribution=EvaluationAttribution.CANDIDATE,
            partition=partition,
        )
        for index, (partition, outcome, _stdout, _stderr, _exit) in enumerate(rows, 1)
    )
    snapshot = EvaluationSnapshot("synthetic-replay", EvaluationPhase.ATTEMPT, 1, 1, observations)
    details = tuple(
        PrivateTestDetail(observation.invocation_id, stdout, stderr, exit_code)
        for observation, (_partition, _outcome, stdout, stderr, exit_code)
        in zip(observations, rows, strict=True)
    )
    correctness = (
        TaskCorrectnessVerdict.PASS
        if all(observation.outcome is Outcome.PASS for observation in observations)
        else TaskCorrectnessVerdict.FAIL
    )
    return EvaluationExecutionResult(
        PrivateEvaluationResult(snapshot, correctness, details),
        True,
        True,
        "synthetic-phase",
        tuple(f"synthetic-evidence-{index}" for index in range(1, len(details) + 1)),
    )


SYNTHETIC_ASSERTION = """============================= FAILURES =============================
________________________ test_synthetic_difference ________________________

    def test_synthetic_difference():
>       assert actual == expected
E       AssertionError: values differ
E       assert {'value': 2} == {'value': 1}
E       Actual: {'value': 2}
E       Expected: {'value': 1}

tests/test_synthetic.py:12: AssertionError
=========================== short test summary info ===========================
FAILED tests/test_synthetic.py::test_synthetic_difference - AssertionError: values differ
============================== 1 failed in 0.01s ==============================
"""


def _project(execution, **kwargs):
    from tools.memory_rule_search.repo_failure_diagnostics import project_failure_diagnostics

    return project_failure_diagnostics(execution, **kwargs)


def test_synthetic_assertion_retains_node_assertion_and_explicit_values():
    result = _execution((EvaluationPartition.TARGET, Outcome.FAIL, SYNTHETIC_ASSERTION, "", 1))
    report = _project(result)
    invocation = report["invocations"][0]
    assert invocation["ordinal"] == 1
    assert invocation["partition"] == "target"
    assert invocation["outcome"] == "FAIL"
    assert invocation["exit_code"] == 1
    failure = invocation["failures"][0]
    assert failure["node_id"] == "tests/test_synthetic.py::test_synthetic_difference"
    assert failure["assertions"]
    assert "values differ" in json.dumps(failure)
    assert failure["actual"] is not None and "2" in str(failure["actual"])
    assert failure["expected"] is not None and "1" in str(failure["expected"])


def test_plain_assert_operands_do_not_invent_actual_expected_labels():
    output = SYNTHETIC_ASSERTION.replace(
        "E       Actual: {'value': 2}\nE       Expected: {'value': 1}\n", "E       assert 2 == 1\n"
    )
    report = _project(_execution((EvaluationPartition.TARGET, Outcome.FAIL, output, "", 1)))
    failure = report["invocations"][0]["failures"][0]
    assert failure["actual"] is failure["expected"] is None
    assert failure["expected_actual_status"] != "observed"


def test_exit_one_without_failure_text_remains_unknown_not_a_reconstructed_assertion():
    report = _project(_execution((EvaluationPartition.TARGET, Outcome.FAIL, "", "", 1)))
    invocation = report["invocations"][0]
    assert invocation["exit_code"] == 1 and invocation["outcome"] == "FAIL"
    assert not any(failure["assertions"] for failure in invocation["failures"])
    assert all(failure["actual"] is failure["expected"] is None for failure in invocation["failures"])


def test_collection_error_is_not_reported_as_a_failed_assertion():
    output = """============================= ERRORS =============================
________________ ERROR collecting tests/test_synthetic.py ________________
ImportError while importing test module '/workspace/tests/test_synthetic.py'.
E   ImportError: synthetic_dependency_missing
=========================== short test summary info ===========================
ERROR tests/test_synthetic.py
!!!!!!!!!!!!!!!!!!!! Interrupted: 1 error during collection !!!!!!!!!!!!!!!!!!!!
"""
    report = _project(_execution((EvaluationPartition.TARGET, Outcome.ERROR, output, "", 2)))
    invocation = report["invocations"][0]
    assert invocation["outcome"] == "ERROR"
    assert invocation["failures"]
    assert not any(failure["assertions"] for failure in invocation["failures"])
    assert "ImportError" in json.dumps(invocation["failures"])
    assert all(failure["actual"] is failure["expected"] is None for failure in invocation["failures"])


def test_passing_and_timed_out_invocations_keep_their_typed_outcomes():
    passed = _project(_execution((EvaluationPartition.REGRESSION, Outcome.PASS, "1 passed", "", 0)))
    assert passed["invocations"][0]["failures"] == []
    assert passed["invocations"][0]["outcome"] == "PASS"
    timed_out = _project(_execution((EvaluationPartition.TARGET, Outcome.TIMEOUT, "", "", None)))
    invocation = timed_out["invocations"][0]
    assert invocation["outcome"] == "TIMEOUT" and invocation["exit_code"] is None
    assert not any(failure["assertions"] for failure in invocation["failures"])


def test_private_details_are_mapped_by_invocation_to_the_correct_partition():
    result = _execution(
        (EvaluationPartition.TARGET, Outcome.PASS, "2 passed", "", 0),
        (EvaluationPartition.REGRESSION, Outcome.FAIL, SYNTHETIC_ASSERTION, "", 1),
    )
    report = _project(result)
    assert [(row["ordinal"], row["partition"], row["outcome"], row["exit_code"])
            for row in report["invocations"]] == [
                (1, "target", "PASS", 0), (2, "regression", "FAIL", 1)
            ]
    assert report["invocations"][0]["failures"] == []
    assert report["invocations"][1]["failures"]
    assert result.private_result.details[1].stdout == SYNTHETIC_ASSERTION


def test_registered_secret_is_filtered_in_every_exported_text_field():
    secret = "synthetic-secret-do-not-export"
    output = SYNTHETIC_ASSERTION.replace("test_synthetic_difference", secret).replace(
        "values differ", secret
    ).replace("{'value': 2}", repr(secret))
    report = _project(
        _execution((EvaluationPartition.TARGET, Outcome.FAIL, output, secret, 1)),
        secret_filter=ExactValueRunRecordSecretFilter((secret,)),
    )
    rendered = json.dumps(report, ensure_ascii=False)
    assert secret not in rendered
    assert "[REDACTED_SECRET]" in rendered


def test_secret_filter_runs_before_truncation_can_leave_a_secret_prefix():
    secret = "SYNTHETIC_SECRET_BEGIN_" + "x" * 9000 + "_SYNTHETIC_SECRET_END"
    output = SYNTHETIC_ASSERTION.replace("values differ", "prefix " + secret)
    report = _project(
        _execution((EvaluationPartition.TARGET, Outcome.FAIL, output, "", 1)),
        secret_filter=ExactValueRunRecordSecretFilter((secret,)),
    )
    rendered = json.dumps(report, ensure_ascii=False)
    assert "SYNTHETIC_SECRET_BEGIN_" not in rendered
    assert "SYNTHETIC_SECRET_END" not in rendered


def test_secret_filter_runs_before_line_splitting_can_expose_fragments():
    secret = "SYNTHETIC_ALPHA\nE       SYNTHETIC_BETA"
    output = SYNTHETIC_ASSERTION.replace("values differ", secret)
    report = _project(
        _execution((EvaluationPartition.TARGET, Outcome.FAIL, output, "", 1)),
        secret_filter=ExactValueRunRecordSecretFilter((secret,)),
    )
    rendered = json.dumps(report, ensure_ascii=False)
    assert "SYNTHETIC_ALPHA" not in rendered
    assert "SYNTHETIC_BETA" not in rendered


def test_truncated_explicit_values_are_not_claimed_to_be_complete():
    output = SYNTHETIC_ASSERTION.replace("{'value': 2}", "A" * 3000)
    report = _project(_execution((EvaluationPartition.TARGET, Outcome.FAIL, output, "", 1)))
    failure = report["invocations"][0]["failures"][0]
    assert failure["expected_actual_status"] != "reported"


def test_distinct_actuals_sharing_a_truncated_prefix_remain_ambiguous():
    output = SYNTHETIC_ASSERTION.replace(
        "E       Actual: {'value': 2}",
        "E       Actual: " + "A" * 2000 + "ONE\nE       Actual: " + "A" * 2000 + "TWO",
    )
    report = _project(_execution((EvaluationPartition.TARGET, Outcome.FAIL, output, "", 1)))
    failure = report["invocations"][0]["failures"][0]
    assert failure["actual"] is failure["expected"] is None


def test_large_unicode_failure_output_has_a_finite_json_budget():
    output = SYNTHETIC_ASSERTION.replace("values differ", "差異" * 400_000)
    report = _project(_execution((EvaluationPartition.TARGET, Outcome.FAIL, output, "", 1)))
    rendered = json.dumps(report, ensure_ascii=False).encode("utf-8")
    assert len(rendered) < 512 * 1024
    assert json.loads(rendered)["invocations"][0]["outcome"] == "FAIL"


def _signals_truncation(value):
    if isinstance(value, dict):
        return any(("truncat" in key and item is True) or _signals_truncation(item)
                   for key, item in value.items())
    if isinstance(value, list):
        return any(_signals_truncation(item) for item in value)
    return isinstance(value, str) and ("truncated" in value or "over_budget" in value)


@pytest.mark.parametrize("capped_kind", ["failures", "assertion_lines"])
def test_failure_and_excerpt_caps_never_silently_claim_complete_evidence(capped_kind):
    if capped_kind == "failures":
        blocks = "\n".join(
            f"________________________ test_case_{index} ________________________\n"
            f">       assert {index} == -1\nE       assert {index} == -1"
            for index in range(12)
        )
        summaries = "\n".join(
            f"FAILED tests/test_synthetic.py::test_case_{index} - AssertionError"
            for index in range(12)
        )
        output = ("============================= FAILURES =============================\n"
                  + blocks + "\n=========================== short test summary info ===========================\n"
                  + summaries)
    else:
        output = SYNTHETIC_ASSERTION.replace(
            "E       assert {'value': 2} == {'value': 1}",
            "\n".join(f"E       assert synthetic_{index} == expected_{index}" for index in range(12)),
        )
    report = _project(_execution((EvaluationPartition.TARGET, Outcome.FAIL, output, "", 1)))
    assert _signals_truncation(report)


def test_only_existing_public_production_frames_are_retained(tmp_path):
    production = tmp_path / "src" / "synthetic_module.py"
    production.parent.mkdir()
    production.write_text("def transform(value):\n    return value\n")
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_synthetic.py").write_text("# synthetic fixture, never an authoritative test\n")
    output = SYNTHETIC_ASSERTION.replace(
        ">       assert actual == expected",
        "src/synthetic_module.py:2: in transform\n"
        "tests/test_synthetic.py:12: in test_synthetic_difference\n"
        "missing_file.py:8: in absent\n>       assert actual == expected",
    )
    report = _project(
        _execution((EvaluationPartition.TARGET, Outcome.FAIL, output, "", 1)), candidate=tmp_path
    )
    frames = report["invocations"][0]["failures"][0]["production_frames"]
    assert frames == [{"path": "src/synthetic_module.py", "line": 2, "function": "transform"}]


def _synthetic_adapter(repo_id, task_id, candidate, output, **kwargs):
    """Stand in for the typed adapter; cloning injects only its scalar observer."""
    _ADAPTER_CALLS.append((repo_id, task_id, candidate, output, kwargs))
    output.mkdir()
    score = {**_ADAPTER_SCORE, "invocation_scalars": _scalar_observations(_ADAPTER_RESULT)}
    (output / "result.json").write_text(json.dumps(score, sort_keys=True))
    return score


@pytest.fixture
def synthetic_adapter(tmp_path, monkeypatch):
    from tools.memory_rule_search import repo_checks
    from tools.memory_rule_search import repo_failure_diagnostics as diagnostics

    candidate = tmp_path / "candidate"
    candidate.mkdir()
    (candidate / "public.py").write_text("PUBLIC_VALUE = 1\n")
    adapter_pin = hashlib.sha256(Path(repo_checks.__file__).read_bytes()).hexdigest()
    tree_pin = "c" * 64
    score = {
        "schema": "synthetic-score/v1", "target": False, "regression": True,
        "adapter_sha256": adapter_pin,
        "commitments": {"supplied_candidate_sha256": tree_pin},
        "provider_called": False, "reference_solution_loaded": False,
    }
    result = _execution((EvaluationPartition.TARGET, Outcome.FAIL, SYNTHETIC_ASSERTION, "", 1))
    calls = []
    monkeypatch.setitem(globals(), "_ADAPTER_CALLS", calls)
    monkeypatch.setitem(globals(), "_ADAPTER_SCORE", score)
    monkeypatch.setitem(globals(), "_ADAPTER_RESULT", result)
    monkeypatch.setattr(repo_checks, "run_checks", _synthetic_adapter)
    return diagnostics, repo_checks, candidate, adapter_pin, tree_pin, score, result, calls


@pytest.mark.parametrize("opt_in", [False, None, 0, 1, "true"])
def test_private_capture_requires_exact_explicit_local_opt_in(synthetic_adapter, tmp_path, opt_in):
    diagnostics, _checks, candidate, adapter_pin, tree_pin, _score, _result, calls = synthetic_adapter
    with pytest.raises(ValueError, match="explicit local"):
        diagnostics.run_checks_with_diagnostics(
            "xarray", "synthetic-task", candidate, tmp_path / "output",
            adapter_sha256=adapter_pin, expected_candidate_sha256=tree_pin,
            local_research_only=opt_in,
        )
    assert calls == []


def test_output_inside_candidate_is_rejected_before_any_evaluation(synthetic_adapter):
    diagnostics, _checks, candidate, adapter_pin, tree_pin, _score, _result, calls = synthetic_adapter
    with pytest.raises(ValueError, match="disjoint"):
        diagnostics.run_checks_with_diagnostics(
            "xarray", "synthetic-task", candidate, candidate / "private-diagnostics",
            adapter_sha256=adapter_pin, expected_candidate_sha256=tree_pin,
            local_research_only=True,
        )
    assert calls == []


def test_observer_preserves_original_scoring_and_does_not_patch_globals(synthetic_adapter, tmp_path):
    diagnostics, checks, candidate, adapter_pin, tree_pin, score, result, calls = synthetic_adapter
    original_observer = checks._scalar_observations
    original_adapter = checks.run_checks
    source_before = Path(checks.__file__).read_bytes()
    output = tmp_path / "diagnostic-replay"
    receipt = diagnostics.run_checks_with_diagnostics(
        "xarray", "synthetic-task", candidate, output,
        adapter_sha256=adapter_pin, expected_candidate_sha256=tree_pin,
        local_research_only=True,
    )
    assert len(calls) == 1
    actual = json.loads((output / "result.json").read_text())
    assert actual == {**score, "invocation_scalars": original_observer(result)}
    assert checks.run_checks is original_adapter
    assert checks._scalar_observations is original_observer
    assert Path(checks.__file__).read_bytes() == source_before
    assert receipt["target"] is False and receipt["regression"] is True
    assert receipt["provider_called"] is receipt["reference_solution_loaded"] is False
    assert receipt["solver_card_optimizer_exported"] is False
    assert (output / "diagnostics.json").stat().st_mode & 0o777 == 0o600
    assert "values differ" in (output / "diagnostics.json").read_text()
    assert "values differ" not in json.dumps(receipt)


def test_projection_failure_does_not_replace_or_mutate_official_score(synthetic_adapter, tmp_path, monkeypatch):
    diagnostics, checks, candidate, adapter_pin, tree_pin, score, result, calls = synthetic_adapter

    def broken_projection(*_args, **_kwargs):
        raise RuntimeError("synthetic-private-payload-that-must-not-leak")

    monkeypatch.setattr(diagnostics, "project_failure_diagnostics", broken_projection)
    output = tmp_path / "capture-failed"
    receipt = diagnostics.run_checks_with_diagnostics(
        "xarray", "synthetic-task", candidate, output,
        adapter_sha256=adapter_pin, expected_candidate_sha256=tree_pin,
        local_research_only=True,
    )
    assert len(calls) == 1
    assert json.loads((output / "result.json").read_text()) == {
        **score, "invocation_scalars": checks._scalar_observations(result)
    }
    assert receipt["target"] is False and receipt["regression"] is True
    assert receipt["diagnostics_status"] == "projection_failed"
    assert "synthetic-private-payload" not in json.dumps(receipt)
    assert "synthetic-private-payload" not in (output / "diagnostics.json").read_text()


SYNTHETIC_ATTRIBUTE_DIFF = """============================= FAILURES =============================
________________________ test_synthetic_attributes ________________________

    def test_synthetic_attributes():
        body_sentinel = 'DO_NOT_EXPORT_TEST_BODY'
>       assert_same_coordinates(actual, expected)
E       AssertionError: synthetic coordinate objects differ
E       Differing coordinates:
E       L   station (station) object 'north'
E       R   station (station) object 'north'
E           Differing variable attributes:
E               units: SYNTHETIC_UNIT
E               long_name: SYNTHETIC_COORDINATE

tests/test_synthetic.py:27: AssertionError
=========================== short test summary info ===========================
FAILED tests/test_synthetic.py::test_synthetic_attributes - AssertionError: synthetic coordinate objects differ
============================== 1 failed in 0.01s ==============================
"""


def test_error_detail_lines_preserve_generic_attribute_values_and_indentation():
    report = _project(_execution((EvaluationPartition.TARGET, Outcome.FAIL, SYNTHETIC_ATTRIBUTE_DIFF, "", 1)))
    failure = report["invocations"][0]["failures"][0]
    details = failure.get("error_detail_lines", [])
    assert any("               units: SYNTHETIC_UNIT" in line for line in details)
    assert any("               long_name: SYNTHETIC_COORDINATE" in line for line in details)
    assert failure["actual"] is failure["expected"] is None


def test_error_detail_lines_have_explicit_line_cap_and_bounded_fields():
    many_details = "\n".join(f"E               generic_key_{index}: " + "差" * 1000 for index in range(50))
    output = SYNTHETIC_ATTRIBUTE_DIFF.replace("E               units: SYNTHETIC_UNIT", many_details)
    report = _project(_execution((EvaluationPartition.TARGET, Outcome.FAIL, output, "", 1)))
    failure = report["invocations"][0]["failures"][0]
    details = failure.get("error_detail_lines", [])
    assert 0 < len(details) <= 24
    assert all(len(line.encode("utf-8")) <= 1024 for line in details)
    assert failure.get("detail_lines_truncated") is True


@pytest.mark.parametrize("secret", [
    "SYNTHETIC_DETAIL_SECRET_BEGIN_" + "x" * 9000 + "_SYNTHETIC_DETAIL_SECRET_END",
    "SYNTHETIC_DETAIL_ALPHA\nE               SYNTHETIC_DETAIL_BETA",
])
def test_error_detail_lines_filter_registered_secrets_before_split_and_clip(secret):
    output = SYNTHETIC_ATTRIBUTE_DIFF.replace("SYNTHETIC_UNIT", secret)
    report = _project(
        _execution((EvaluationPartition.TARGET, Outcome.FAIL, output, "", 1)),
        secret_filter=ExactValueRunRecordSecretFilter((secret,)),
    )
    details = report["invocations"][0]["failures"][0].get("error_detail_lines", [])
    assert details
    rendered = json.dumps(report, ensure_ascii=False)
    assert "[REDACTED_SECRET]" in json.dumps(details)
    assert "SYNTHETIC_DETAIL_SECRET_BEGIN_" not in rendered
    assert "SYNTHETIC_DETAIL_SECRET_END" not in rendered
    assert "SYNTHETIC_DETAIL_ALPHA" not in rendered
    assert "SYNTHETIC_DETAIL_BETA" not in rendered


def test_error_detail_lines_exclude_nonerror_body_and_captured_logs():
    output = SYNTHETIC_ATTRIBUTE_DIFF.replace(
        "tests/test_synthetic.py:27: AssertionError",
        "tests/test_synthetic.py:27: AssertionError\n"
        "----------------------------- Captured stdout call -----------------------------\n"
        "E               units: DO_NOT_EXPORT_CAPTURED_LOG\n",
    )
    report = _project(_execution((EvaluationPartition.TARGET, Outcome.FAIL, output, "", 1)))
    details = report["invocations"][0]["failures"][0].get("error_detail_lines", [])
    assert any("SYNTHETIC_UNIT" in line for line in details)
    assert "DO_NOT_EXPORT_TEST_BODY" not in json.dumps(report)
    assert "DO_NOT_EXPORT_CAPTURED_LOG" not in json.dumps(report)
