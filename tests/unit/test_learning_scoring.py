from dataclasses import replace

import pytest

from agent_memory_lab.experiment_orchestrator.learning_evaluation import (
    LearningEvaluationRunner,
    LearningSequenceFinished,
    LearningSequencePartial,
)
from agent_memory_lab.experiment_orchestrator.learning_manifest import LearningScheduleScope
from agent_memory_lab.metrics.learning_scoring import (
    LearningExperimentReport,
    score_learning_experiment,
    summarize_learning_experiment,
)
from tests.unit.test_learning_evaluation_runner import (
    FakeEvaluator,
    FakeSessionFactory,
    protocol_manifest,
    run_plan,
)


def two_run_fixture():
    first = run_plan(1)
    second = replace(
        run_plan(1),
        run_id="run-2",
        planned_ordinal=2,
        variant_id="none",
        mechanism_id="none",
    )
    base_manifest = protocol_manifest(first)
    manifest = replace(
        base_manifest,
        runs=(first, second),
        lane_protocol=replace(
            base_manifest.lane_protocol,
            lanes=(
                replace(
                    base_manifest.lane_protocol.lanes[0],
                    ordered_run_ids=(first.run_id, second.run_id),
                ),
            ),
        ),
    )
    first_result = LearningEvaluationRunner(
        protocol_manifest=manifest,
        run_id=first.run_id,
        session_factory=FakeSessionFactory(
            {1: ("a" * 64, "b" * 64, "c" * 64)}
        ),
        evaluator=FakeEvaluator(set()),
    ).run()
    second_result = LearningEvaluationRunner(
        protocol_manifest=manifest,
        run_id=second.run_id,
        session_factory=FakeSessionFactory({1: ("d" * 64,)}),
        evaluator=FakeEvaluator({(1, 1)}),
    ).run()
    return manifest, first_result, second_result


def test_complete_manifest_scores_method_performance_and_ordinary_unsolved() -> None:
    manifest, first_result, second_result = two_run_fixture()

    score = summarize_learning_experiment(
        manifest,
        (second_result, first_result),
    )

    assert score.protocol_complete is True
    assert score.formal_score_allowed is False
    assert score.completed_run_count == 2
    assert score.schedule_scope is LearningScheduleScope.DIAGNOSTIC_SUBSET
    assert [group.mechanism_id for group in score.method_groups] == ["ai-wiki", "none"]
    ai_wiki, none = score.method_groups
    assert ai_wiki.unsolved_position_count == 1
    assert ai_wiki.capture_attempt_count == 1
    assert ai_wiki.memory_written_count == 1
    assert ai_wiki.captured_signal_count == 1
    assert ai_wiki.infrastructure_failure_count == 0
    assert ai_wiki.measured_feedback_projection_seconds == 3.0
    assert ai_wiki.reused_feedback_projection_count == 0
    assert ai_wiki.feedback_projection_not_run_count == 0
    assert ai_wiki.capture_not_run_count == 0
    assert none.solved_position_count == 1
    assert none.first_attempt_solved_count == 1
    assert none.measured_feedback_projection_seconds == 0.0
    assert none.feedback_projection_not_run_count == 1
    assert none.capture_not_run_count == 1


def test_learning_score_rejects_missing_or_unexpected_manifest_runs() -> None:
    manifest, first_result, second_result = two_run_fixture()

    with pytest.raises(ValueError, match="exactly cover"):
        summarize_learning_experiment(manifest, (first_result,))
    with pytest.raises(ValueError, match="duplicate"):
        summarize_learning_experiment(
            manifest,
            (first_result, second_result, second_result),
        )


def test_learning_score_rejects_any_partial_run() -> None:
    manifest, first_result, _second_result = two_run_fixture()
    second = manifest.runs[1]
    partial = LearningEvaluationRunner(
        protocol_manifest=manifest,
        run_id=second.run_id,
        session_factory=FakeSessionFactory({1: ("d" * 64,)}, close_safe=False),
        evaluator=FakeEvaluator({(1, 1)}),
    ).run()

    assert type(first_result) is LearningSequenceFinished
    assert type(partial) is LearningSequencePartial
    with pytest.raises(ValueError, match="complete manifest-bound runs"):
        summarize_learning_experiment(manifest, (first_result, partial))


def test_formal_learning_score_stays_blocked_without_live_admission() -> None:
    manifest, first_result, second_result = two_run_fixture()

    with pytest.raises(ValueError, match="fresh exact authorization"):
        score_learning_experiment(manifest, (first_result, second_result))


def test_learning_report_barriers_and_manifest_cover_cannot_be_forged() -> None:
    manifest, first_result, second_result = two_run_fixture()
    report = summarize_learning_experiment(
        manifest,
        (first_result, second_result),
    )

    assert type(report) is LearningExperimentReport
    with pytest.raises(ValueError, match="protocol-complete"):
        replace(report, protocol_complete=False)
    with pytest.raises(ValueError, match="formal score"):
        replace(report, formal_score_allowed=True)
    with pytest.raises(ValueError, match="completed run count"):
        replace(report, completed_run_count=1)
    with pytest.raises(ValueError, match="method_groups"):
        replace(report, method_groups=())
    with pytest.raises(ValueError, match="manifest_sha256"):
        replace(report, manifest_sha256="not-a-digest")
