"""Exercise probe telemetry using synthetic sessions and scalar diagnostics."""

from dataclasses import replace
from pathlib import Path
import json
import subprocess

import pytest

from agent_memory_lab.models.evaluation import (
    EvaluationInvocationScalar,
    EvaluationPartition,
    TestExecutionState as ExecutionState,
)
from tests.unit import test_memory_probe_runtime as fixture
from tests.unit import test_learning_evaluation_runner as runner_fixture
from agent_memory_lab.experiment_orchestrator.learning_evidence_encoder import (
    encode_learning_position_result,
    seal_learning_position_result,
)


@pytest.mark.parametrize("passing", [True, False])
def test_scalar_records_reach_probe_telemetry_without_changing_scores(
    monkeypatch, tmp_path, passing,
):
    copy = Path(__file__).resolve().parents[2]
    assert Path(fixture.__file__).resolve().is_relative_to(copy / "tests")
    assert Path(fixture.runtime.__file__).resolve().is_relative_to(copy / "src")

    def denied(*args, **kwargs):
        raise AssertionError("Only synthetic sessions may run in this test")

    monkeypatch.setattr(subprocess, "run", denied)
    monkeypatch.setattr(subprocess, "Popen", denied)
    evaluator = fixture.FakeEvaluator

    class ScalarEvaluator(evaluator):
        def evaluate(self, candidate):
            evidence = super().evaluate(candidate)
            return replace(
                evidence,
                scalar_diagnostics=tuple(
                    EvaluationInvocationScalar(
                        index, partition, ExecutionState.COMPLETED,
                        0 if passing or partition is EvaluationPartition.REGRESSION else 1,
                    )
                    for index, partition in enumerate(
                        (EvaluationPartition.TARGET, EvaluationPartition.REGRESSION), 1
                    )
                ),
            )

    monkeypatch.setattr(fixture, "FakeEvaluator", ScalarEvaluator)
    backend, captures, _, _, _ = fixture.fake_backend(
        monkeypatch, tmp_path, passing=(1,) if passing else (),
    )
    result = backend.execute(
        task=fixture.plan().episodes[0].target,
        run_id="scalar-runtime-synthetic",
        source=False,
        memory=None,
        memory_text=None,
        work_root=tmp_path / "work",
    )
    assert result.status == "completed"
    assert result.target_pass is passing
    # This synthetic fixture keeps regression PASS when the target fails.
    assert result.regression_pass is True
    assert not captures
    assert result.diagnostics["cleanup_proven"] is True
    for attempt in result.diagnostics["attempts"]:
        payload = attempt["evaluation_scalar_diagnostics"]
        assert payload["verdicts_changed"] is False
        assert payload["failure_attribution_inferred"] is False
        assert [row["process_exit_code"] for row in payload["invocations"]] == [
            0 if passing else 1, 0,
        ]
        assert all(row["collected_test_count"] is None for row in payload["invocations"])
        assert all(row["executed_test_count"] is None for row in payload["invocations"])
        text = json.dumps(payload)
        assert "stdout" not in text and "stderr" not in text
        assert "invocation_id" not in text and "guard_id" not in text


def test_scalar_diagnostics_do_not_change_canonical_learning_artifact_or_seal(monkeypatch):
    def denied(*args, **kwargs):
        raise AssertionError("Only synthetic sessions may run in this test")

    monkeypatch.setattr(subprocess, "run", denied)
    monkeypatch.setattr(subprocess, "Popen", denied)
    result = runner_fixture.execute_learning(
        runner_fixture.FakeSessionFactory({1: ("a" * 64,)}),
        runner_fixture.FakeEvaluator({(1, 1)}),
        1,
    )
    position = result.positions[0]
    attempt = position.attempts[0]
    observed = replace(
        attempt.evaluation,
        scalar_diagnostics=(EvaluationInvocationScalar(
            1, EvaluationPartition.TARGET, ExecutionState.COMPLETED, 0,
        ),),
    )
    changed = replace(position, attempts=(replace(attempt, evaluation=observed),))
    assert encode_learning_position_result(position) == encode_learning_position_result(changed)
    assert seal_learning_position_result(position) == seal_learning_position_result(changed)
