"""Pure scoring/metadata contracts, without Docker, datasets or providers."""

import json

import pytest

from agent_memory_lab.models.benchmark import GuardVisibility
from agent_memory_lab.models.evaluation import (
    EvaluationAttribution, EvaluationExecutionResult, EvaluationPartition, EvaluationPhase,
    EvaluationSnapshot, PrivateEvaluationResult, PrivateTestDetail, TaskCorrectnessVerdict,
    TestExecutionState as ExecutionState,
    TestObservation as Observation,
    TestOutcome as Outcome,
)
from tools.memory_rule_search.repo_checks import (
    REPOSITORIES, _paths, _scalar_observations, _score_metadata,
)


@pytest.fixture(autouse=True)
def no_actors(monkeypatch):
    def denied(*_args, **_kwargs):
        raise AssertionError("pure repository-check tests must not launch an actor")
    monkeypatch.setattr("subprocess.Popen", denied)
    monkeypatch.setattr("socket.socket", denied)


def _score(partitions, *, target_only=False, **overrides):
    return _score_metadata(
        partitions, overrides.get("lifecycle", {"guards": True, "cleanup": True, "snapshot": True}),
        error_type=overrides.get("error_type"),
        infrastructure_present=overrides.get("infrastructure_present", False),
        target_only_evidence=target_only,
    )


def test_all_nine_repositories_are_explicit_not_discovered():
    assert set(REPOSITORIES) == {
        "sympy", "sphinx", "pandas", "xarray", "pytest", "pylint",
        "scikit-learn", "matplotlib", "astropy",
    }
    assert len(REPOSITORIES) == 9


@pytest.mark.parametrize("target,regression,expected", [
    ("pass", "pass", (True, True, True)),
    ("fail", "pass", (True, False, True)),
    ("pass", "fail", (True, True, False)),
    ("fail", "fail", (True, False, False)),
])
def test_default_preserves_independent_official_T_R_failures(target, regression, expected):
    assert _score({"target": target, "regression": regression}) == expected


@pytest.mark.parametrize("regression", [None, "infrastructure_failure", "unknown"])
def test_target_only_is_explicit_and_keeps_unknown_R_separate(regression):
    partitions = {"target": "pass", "regression": regression}
    assert _score(partitions) == (False, None, None)
    assert _score(partitions, target_only=True) == (True, True, None)


def test_target_only_does_not_require_R_pass_or_turn_T_failure_into_unknown():
    assert _score({"target": "fail", "regression": None}, target_only=True) == (True, False, None)
    assert _score({"target": "pass", "regression": "fail"}, target_only=True) == (True, True, False)


@pytest.mark.parametrize("target", [None, "infrastructure_failure", "unknown", "PASS"])
def test_target_evidence_cannot_be_created_from_unknown_or_wrong_status(target):
    assert _score({"target": target, "regression": "pass"}, target_only=True) == (False, None, None)


@pytest.mark.parametrize("overrides", [
    {"infrastructure_present": True}, {"error_type": "RuntimeError"},
    {"lifecycle": {}}, {"lifecycle": {"cleanup": False}},
    {"lifecycle": {"snapshot": None}}, {"lifecycle": {"guard": 1}},
])
def test_global_infrastructure_and_lifecycle_uncertainty_still_block_T_credit(overrides):
    assert _score({"target": "pass", "regression": None}, target_only=True,
                  **overrides) == (False, None, None)


@pytest.mark.parametrize("invalid", [None, 0, 1, "true"])
def test_target_only_flag_never_coerces_truthy_input(invalid):
    with pytest.raises(ValueError):
        _score({"target": "pass", "regression": "pass"}, target_only=invalid)


def test_scalar_projection_contains_no_private_test_identifiers_or_streams():
    observations = tuple(
        Observation(
            invocation_id="private-invocation-" + str(index), test_id="private-test-" + str(index),
            visibility=GuardVisibility.HIDDEN, outcome=outcome,
            execution_state=ExecutionState.COMPLETED,
            attribution=EvaluationAttribution.CANDIDATE, partition=partition,
        )
        for index, (partition, outcome) in enumerate((
            (EvaluationPartition.TARGET, Outcome.FAIL),
            (EvaluationPartition.REGRESSION, Outcome.PASS),
        ))
    )
    snapshot = EvaluationSnapshot("synthetic-snapshot", EvaluationPhase.ATTEMPT, 1, 1, observations)
    details = tuple(PrivateTestDetail(row.invocation_id, "synthetic-private-stdout",
                                     "synthetic-private-stderr", code)
                    for row, code in zip(observations, (1, 0), strict=True))
    result = EvaluationExecutionResult(
        PrivateEvaluationResult(snapshot, TaskCorrectnessVerdict.FAIL, details), True, True,
        "synthetic-phase", ("synthetic-evidence-1", "synthetic-evidence-2"),
    )
    scalars = _scalar_observations(result)
    assert [item["partition"] for item in scalars] == ["target", "regression"]
    assert [item["process_exit_code"] for item in scalars] == [1, 0]
    assert all(item["collected_test_count"] is item["executed_test_count"] is None for item in scalars)
    raw = json.dumps(scalars)
    assert "private" not in raw
    assert "stdout" not in raw and "stderr" not in raw


def test_check_output_cannot_overlap_or_replace_input_candidate(tmp_path):
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    (candidate / "public.py").write_text("public fixture\n")
    with pytest.raises(ValueError):
        _paths(candidate, candidate / "checks")
    existing = tmp_path / "existing"
    existing.mkdir()
    with pytest.raises(ValueError):
        _paths(candidate, existing)
    output = tmp_path / "fresh-checks"
    assert _paths(candidate, output) == (candidate.resolve(), output.resolve())
    assert not output.exists()
