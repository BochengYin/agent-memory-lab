from __future__ import annotations

import json
from dataclasses import replace

import pytest

from agent_memory_lab.metrics.scoring import ExperimentScoreInputError, score_experiment
from agent_memory_lab.models.audit import MemoryAuditStatus, MemoryAuditVerdict
from agent_memory_lab.models.benchmark import CodeStatePolicy, GuardVisibility
from agent_memory_lab.models.experiment import (
    ExperimentManifest,
    ExperimentPlan,
    ExperimentVariant,
    ScenarioContentPin,
    SchedulingPolicy,
)
from agent_memory_lab.models.feedback import FeedbackPolicy
from agent_memory_lab.models.metrics import (
    AgentPhaseEfficiencyEvidence,
    BenchmarkRunIdentity,
    BenchmarkRunSummary,
    RegressionComparisonEvidence,
    RegressionComparisonKind,
    RegressionEpisodeEvidence,
    RegressionEpisodeOutcome,
    RunEfficiencyEvidence,
    RunPositionMarkers,
    RunRecordSourceSeal,
    RunRegressionEvidence,
)
from agent_memory_lab.models.outcomes import (
    BenchmarkRunDisposition,
    CodingTaskResult,
    Completed,
    CompletedBenchmarkRun,
    EffectiveCodingTaskResult,
    EffectiveCompletedBenchmarkRun,
    EffectiveFailedAt,
    Exhausted,
    FailedAt,
    IncidentActor,
    NotReached,
    ProtocolFailed,
    RunAbort,
    RunPartialState,
    RunPhase,
)
from agent_memory_lab.models.policies import (
    AttemptPolicy,
    PhaseDeadlinePolicy,
    PolicySource,
    ResolvedPolicies,
)
from agent_memory_lab.reports.json_report import render_json_report
from agent_memory_lab.reports.markdown import render_markdown_report
from agent_memory_lab.scheduler.balanced import build_experiment_schedule
from tests.helpers.run_record_sources import synthetic_run_record_source_seal

PARTITIONS = frozenset({GuardVisibility.VISIBLE, GuardVisibility.HIDDEN})


def experiment_manifest() -> ExperimentManifest:
    plan = ExperimentPlan(
        plan_id="plan-1",
        suite_id="core-v1",
        suite_version="1.0.0",
        suite_content_sha256="a" * 64,
        scenario_ids=("scenario-1",),
        coding_agent_ids=("codex",),
        variants=(ExperimentVariant("memory-a", "mechanism-a"),),
        repetitions=2,
        scheduling_policy=SchedulingPolicy.SEQUENTIAL_DIAGNOSTIC,
        randomization_seed=0,
    )
    attempt = AttemptPolicy()
    phase = PhaseDeadlinePolicy(120, 600, 300, 1600, 100, 120, 120, 60)
    return ExperimentManifest(
        schema_version=1,
        plan=plan,
        resolved_policies=ResolvedPolicies(
            attempt_policy=attempt,
            phase_deadline_policy=phase,
            feedback_policy=FeedbackPolicy.SANITIZED_FAILURE_FEEDBACK,
            suite_attempt_policy=attempt,
            suite_phase_deadline_policy=phase,
            source=PolicySource.SUITE_CANONICAL,
            canonical=True,
            comparative=True,
        ),
        schedule=build_experiment_schedule(plan),
        scenario_content_pins=(
            ScenarioContentPin(
                "scenario-1",
                "b" * 64,
                1,
                CodeStatePolicy.CONTINUE,
            ),
        ),
        suite_is_subset=False,
        estimated_max_duration_seconds=1000,
    )


def summary(
    manifest: ExperimentManifest,
    ordinal: int,
    *,
    completed: bool,
    regression_evidence: RunRegressionEvidence,
    efficiency: RunEfficiencyEvidence,
    record_source_seal: RunRecordSourceSeal | None = None,
) -> BenchmarkRunSummary:
    scheduled = manifest.schedule.runs[ordinal - 1]
    outcome = Completed() if completed else Exhausted(10)
    run_outcome = CompletedBenchmarkRun() if completed else FailedAt(1, outcome)
    effective_run_outcome = (
        EffectiveCompletedBenchmarkRun() if completed else EffectiveFailedAt(1, outcome)
    )
    agent_efficiency = (
        AgentPhaseEfficiencyEvidence(
            record_id=f"efficiency-record-{ordinal}",
            attempt_id=f"attempt-{ordinal}",
            model_turn_count=efficiency.agent_model_turn_count,
            tool_action_count=efficiency.agent_tool_action_count,
            total_token_usage=efficiency.total_token_usage,
        ),
    )
    derived_efficiency = RunEfficiencyEvidence(
        agent_model_turn_count=efficiency.agent_model_turn_count,
        agent_tool_action_count=efficiency.agent_tool_action_count,
        total_token_usage=efficiency.total_token_usage,
        end_to_end_latency_seconds=None,
        total_cost_usd=None,
    )
    return BenchmarkRunSummary(
        identity=BenchmarkRunIdentity(
            run_id=scheduled.run_id,
            plan_id=manifest.plan.plan_id,
            suite_id=manifest.plan.suite_id,
            suite_version=manifest.plan.suite_version,
            suite_content_sha256=manifest.plan.suite_content_sha256 or "",
            scenario_id=scheduled.scenario_id,
            scenario_content_sha256="b" * 64,
            coding_agent_id=scheduled.coding_agent_id,
            variant_id=scheduled.variant_id,
            mechanism_id="mechanism-a",
            block_id=scheduled.block_id,
            repetition=scheduled.repetition,
            planned_ordinal=scheduled.planned_ordinal,
            scenario_task_count=1,
        ),
        record_source_seal=(
            record_source_seal
            if record_source_seal is not None
            else synthetic_run_record_source_seal(f"source-{scheduled.run_id}")
        ),
        disposition=BenchmarkRunDisposition.SCORED,
        audit_verdict=MemoryAuditVerdict(
            benchmark_run_id=scheduled.run_id,
            status=MemoryAuditStatus.CLEAN,
            actor=None,
            disposition=BenchmarkRunDisposition.SCORED,
            earliest_affected_task_position=None,
            reason=None,
        ),
        position_markers=RunPositionMarkers((1,), (1,)),
        raw_coding_task_results=(
            CodingTaskResult(
                1,
                1 if completed else None,
                outcome,
                None if completed else f"failure-{ordinal}",
            ),
        ),
        raw_benchmark_run_outcome=run_outcome,
        effective_coding_task_results=(
            EffectiveCodingTaskResult(1, 1 if completed else None, outcome),
        ),
        effective_benchmark_run_outcome=effective_run_outcome,
        regression_evidence=regression_evidence,
        efficiency_evidence=derived_efficiency,
        agent_phase_efficiency_evidence=agent_efficiency,
    )


def comparison(
    *,
    kind: RegressionComparisonKind,
    attempt_number: int | None,
    comparable: frozenset[GuardVisibility] = PARTITIONS,
) -> RegressionComparisonEvidence:
    return RegressionComparisonEvidence(
        kind=kind,
        task_position=1,
        attempt_number=attempt_number,
        required_partitions=PARTITIONS,
        comparable_partitions=comparable,
        introduced_partitions=frozenset(),
    )


def test_json_and_markdown_reports_present_outcomes_regressions_and_efficiency() -> None:
    manifest = experiment_manifest()
    complete = summary(
        manifest,
        1,
        completed=True,
        regression_evidence=RunRegressionEvidence(
            comparisons=(
                comparison(kind=RegressionComparisonKind.SETUP, attempt_number=None),
                comparison(kind=RegressionComparisonKind.ATTEMPT, attempt_number=1),
            ),
            coverage_incomplete_guard_ids=(),
            persistent_visible_count=0,
            persistent_hidden_count=0,
            episodes=(
                RegressionEpisodeEvidence(
                    "visible-recovered",
                    GuardVisibility.VISIBLE,
                    RegressionEpisodeOutcome.RECOVERED,
                    2,
                ),
            ),
        ),
        efficiency=RunEfficiencyEvidence(2, 3, 100, None, None),
    )
    exhausted = summary(
        manifest,
        2,
        completed=False,
        regression_evidence=RunRegressionEvidence(
            comparisons=(
                comparison(kind=RegressionComparisonKind.SETUP, attempt_number=None),
                comparison(
                    kind=RegressionComparisonKind.ATTEMPT,
                    attempt_number=1,
                    comparable=frozenset({GuardVisibility.VISIBLE}),
                ),
            ),
            coverage_incomplete_guard_ids=("hidden-regression",),
            persistent_visible_count=0,
            persistent_hidden_count=1,
            episodes=(
                RegressionEpisodeEvidence(
                    "hidden-unknown",
                    GuardVisibility.HIDDEN,
                    RegressionEpisodeOutcome.RECOVERY_UNKNOWN,
                    None,
                ),
            ),
        ),
        efficiency=RunEfficiencyEvidence(4, 8, 200, None, None),
    )

    score = score_experiment(manifest, (complete, exhausted))
    json_report = json.loads(render_json_report(score))
    markdown = render_markdown_report(score)

    assert json_report["schema_version"] == 1
    assert json_report["canonical"] is True
    assert json_report["comparative"] is False
    assert json_report["suite_is_subset"] is False
    group = json_report["groups"][0]
    assert group["identity"]["code_state_policy"] == "continue"
    assert group["identity"]["variant_role"] == "production"
    assert group["outcomes"]["scored_run_count"] == 2
    assert group["outcomes"]["primary_basis"] == "effective"
    assert group["outcomes"]["by_position"][0]["pass_rate"]["fraction"] == [1, 2]
    assert group["outcomes"]["by_position"][0]["attempts_to_green"] == [1]
    assert group["outcomes"]["raw_diagnostics"] == {
        "benchmark_run_outcome_counts": {
            "completed": 1,
            "failed_at": 1,
            "failed_between_positions": 0,
        },
        "completed_prefix_lengths": [1, 0],
        "by_position": [
            {
                "task_position": 1,
                "outcome_counts": {
                    "completed": 1,
                    "exhausted": 1,
                    "mechanism_failed": 0,
                    "protocol_failed": 0,
                    "not_reached": 0,
                },
            }
        ],
    }
    assert group["regressions"]["coverage_incomplete_run_rate"]["fraction"] == [1, 2]
    assert group["regressions"]["visible_recovery_rate"]["fraction"] == [1, 1]
    assert group["regressions"]["hidden_recovery_rate"]["fraction"] == [0, 1]
    assert group["regressions"]["visible_recovery_unknown_count"] == 0
    assert group["regressions"]["hidden_recovery_unknown_count"] == 1
    assert group["regressions"]["visible_attempts_to_recovery"] == [2]
    assert group["efficiency"]["total_token_usage"] == 300
    assert group["efficiency"]["token_usage_observation_rate"]["fraction"] == [2, 2]
    assert group["efficiency"]["end_to_end_latency_seconds"] is None
    assert group["efficiency"]["latency_observation_rate"]["fraction"] == [0, 2]
    assert group["efficiency"]["total_cost_usd"] is None
    assert group["efficiency"]["cost_observation_rate"]["fraction"] == [0, 2]

    assert "effective CodingTask outcomes" in markdown
    assert "Canonical: yes; Comparative: no" in markdown
    assert "Suite coverage: full" in markdown
    assert "Scored ITT: 2 / 2 scheduled" in markdown
    assert (
        "ReachRate (PositionReached markers) 2/2; " "EffectiveConditionalPassRateAmongReached 1/2"
    ) in markdown
    assert "Effective AttemptsToGreen (Completed only): 1" in markdown
    assert "Regression coverage incomplete runs: 1/2" in markdown
    assert "EffectiveScenarioCompletionRate: 1/2" in markdown
    assert "EffectiveOrderedCodingTaskProgress (completed prefix lengths): 1, 0" in markdown
    assert (
        "Raw BenchmarkRun outcomes: Completed=1; FailedAt=1; FailedBetweenPositions=0" in markdown
    )
    assert "Raw ordered completed prefix lengths: 1, 0" in markdown
    assert "Raw outcomes: Completed=1; Exhausted=1" in markdown
    assert "Persistent regression episodes visible/hidden: 0 / 1" in markdown
    assert "Regression recovery rate visible/hidden: 1/1 / 0/1" in markdown
    assert "Recovery-unknown episodes visible/hidden: 0 / 1" in markdown
    assert "AttemptsToRecovery visible: 2" in markdown
    assert "Total token usage: 300 (coverage 2/2)" in markdown
    assert "End-to-end latency: unavailable (coverage 0/2)" in markdown
    assert "Observed monetary cost: unavailable (coverage 0/2)" in markdown


def test_scoring_requires_exact_schedule_coverage() -> None:
    manifest = experiment_manifest()
    only_summary = summary(
        manifest,
        1,
        completed=True,
        regression_evidence=RunRegressionEvidence.empty(),
        efficiency=RunEfficiencyEvidence.unobserved(),
    )

    with pytest.raises(ExperimentScoreInputError, match="exactly cover"):
        score_experiment(manifest, (only_summary,))


def test_scoring_rejects_summary_identity_that_differs_from_manifest() -> None:
    manifest = experiment_manifest()
    summaries = tuple(
        summary(
            manifest,
            ordinal,
            completed=True,
            regression_evidence=RunRegressionEvidence.empty(),
            efficiency=RunEfficiencyEvidence.unobserved(),
        )
        for ordinal in (1, 2)
    )
    tampered = replace(
        summaries[0],
        identity=replace(summaries[0].identity, mechanism_id="wrong-mechanism"),
    )

    with pytest.raises(ExperimentScoreInputError, match="mechanism_id"):
        score_experiment(manifest, (tampered, summaries[1]))


def test_scoring_rejects_outcome_that_contradicts_position_markers() -> None:
    manifest = experiment_manifest()
    summaries = tuple(
        summary(
            manifest,
            ordinal,
            completed=True,
            regression_evidence=RunRegressionEvidence.empty(),
            efficiency=RunEfficiencyEvidence.unobserved(),
        )
        for ordinal in (1, 2)
    )
    tampered = replace(
        summaries[0],
        position_markers=RunPositionMarkers((), ()),
    )

    with pytest.raises(ExperimentScoreInputError, match="PositionReached"):
        score_experiment(manifest, (tampered, summaries[1]))


def test_post_run_audit_not_reached_does_not_erase_reach_markers() -> None:
    original_manifest = experiment_manifest()
    manifest = replace(
        original_manifest,
        scenario_content_pins=(
            replace(
                original_manifest.scenario_content_pins[0],
                coding_task_count=3,
            ),
        ),
    )
    summaries = []
    for ordinal in (1, 2):
        original = summary(
            manifest,
            ordinal,
            completed=True,
            regression_evidence=RunRegressionEvidence.empty(),
            efficiency=RunEfficiencyEvidence.unobserved(),
        )
        run_id = original.identity.run_id
        summaries.append(
            replace(
                original,
                identity=replace(original.identity, scenario_task_count=3),
                audit_verdict=MemoryAuditVerdict(
                    benchmark_run_id=run_id,
                    status=MemoryAuditStatus.PROTOCOL_VIOLATION,
                    actor=IncidentActor.MECHANISM,
                    disposition=BenchmarkRunDisposition.SCORED,
                    earliest_affected_task_position=2,
                    reason="post-run audit invalidated later effective outcomes",
                ),
                position_markers=RunPositionMarkers((1, 2, 3), (1, 2, 3)),
                raw_coding_task_results=tuple(
                    CodingTaskResult(position, 1, Completed()) for position in (1, 2, 3)
                ),
                raw_benchmark_run_outcome=CompletedBenchmarkRun(),
                effective_coding_task_results=(
                    EffectiveCodingTaskResult(1, 1, Completed()),
                    EffectiveCodingTaskResult(
                        2,
                        1,
                        ProtocolFailed(
                            IncidentActor.MECHANISM,
                            "post-run audit invalidated later effective outcomes",
                        ),
                    ),
                    EffectiveCodingTaskResult(3, None, NotReached()),
                ),
                effective_benchmark_run_outcome=EffectiveFailedAt(
                    2,
                    ProtocolFailed(
                        IncidentActor.MECHANISM,
                        "post-run audit invalidated later effective outcomes",
                    ),
                ),
            )
        )

    score = score_experiment(manifest, tuple(summaries))
    report = json.loads(render_json_report(score))
    markdown = render_markdown_report(score)

    outcomes = score.groups[0].outcomes
    third_position = outcomes.by_position[2]
    assert third_position.reach_rate.value == 1
    assert third_position.pass_rate.value == 0
    assert outcomes.scenario_completion_rate.fraction == (0, 2)
    assert outcomes.completed_prefix_lengths == (1, 1)
    assert outcomes.raw_diagnostics.completed_benchmark_run_count == 2
    assert outcomes.raw_diagnostics.completed_prefix_lengths == (3, 3)
    assert outcomes.raw_diagnostics.by_position[1].completed_count == 2
    assert outcomes.by_position[1].protocol_failed_count == 2
    assert outcomes.raw_diagnostics.by_position[2].completed_count == 2
    assert outcomes.by_position[2].not_reached_count == 2
    report_outcomes = report["groups"][0]["outcomes"]
    assert report_outcomes["primary_basis"] == "effective"
    assert report_outcomes["scenario_completion_rate"]["fraction"] == [0, 2]
    assert report_outcomes["raw_diagnostics"]["benchmark_run_outcome_counts"] == {
        "completed": 2,
        "failed_at": 0,
        "failed_between_positions": 0,
    }
    assert "EffectiveScenarioCompletionRate: 0/2" in markdown
    assert (
        "Raw BenchmarkRun outcomes: Completed=2; FailedAt=0; FailedBetweenPositions=0" in markdown
    )
    assert "Raw ordered completed prefix lengths: 3, 3" in markdown


def test_score_and_report_accept_excluded_run_abort_without_fake_outcomes() -> None:
    manifest = experiment_manifest()
    complete = summary(
        manifest,
        1,
        completed=True,
        regression_evidence=RunRegressionEvidence.empty(),
        efficiency=RunEfficiencyEvidence.unobserved(),
    )
    excluded_source = summary(
        manifest,
        2,
        completed=False,
        regression_evidence=RunRegressionEvidence.empty(),
        efficiency=RunEfficiencyEvidence.unobserved(),
    )
    excluded = replace(
        excluded_source,
        disposition=BenchmarkRunDisposition.INFRASTRUCTURE_INVALID,
        audit_verdict=MemoryAuditVerdict(
            benchmark_run_id=excluded_source.identity.run_id,
            status=MemoryAuditStatus.RECORD_INVALID,
            actor=IncidentActor.INFRASTRUCTURE,
            disposition=BenchmarkRunDisposition.INFRASTRUCTURE_INVALID,
            earliest_affected_task_position=None,
            reason="provider control plane failed before position one",
        ),
        position_markers=RunPositionMarkers((), ()),
        raw_coding_task_results=None,
        raw_benchmark_run_outcome=None,
        effective_coding_task_results=None,
        effective_benchmark_run_outcome=None,
        run_abort=RunAbort(
            phase=RunPhase.PRE_RUN,
            target_task_position=None,
            reached_task_position=None,
            partial_state=RunPartialState.NOT_STARTED,
            evidence_integrity=True,
        ),
        agent_phase_efficiency_evidence=(),
    )

    score = score_experiment(manifest, (complete, excluded))
    report = json.loads(render_json_report(score))
    outcomes = report["groups"][0]["outcomes"]

    assert outcomes["scheduled_run_count"] == 2
    assert outcomes["scored_run_count"] == 1
    assert outcomes["disposition_counts"]["infrastructure_invalid"] == 1
    assert outcomes["scenario_completion_rate"]["fraction"] == [1, 1]
    assert outcomes["raw_diagnostics"]["benchmark_run_outcome_counts"] == {
        "completed": 1,
        "failed_at": 0,
        "failed_between_positions": 0,
    }
    assert outcomes["raw_diagnostics"]["completed_prefix_lengths"] == [1]
    markdown = render_markdown_report(score)
    assert "InfrastructureInvalid=1" in markdown
    assert "Raw BenchmarkRun outcomes: Completed=1; FailedAt=0" in markdown
