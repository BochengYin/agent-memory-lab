from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from agent_memory_lab.experiment_orchestrator.formal_admission import (
    FormalEvaluatorCatalog,
    FormalEvaluatorCatalogRoute,
)
from agent_memory_lab.experiment_orchestrator.memory_probe_bindings import (
    build_probe_run_plan,
    probe_policies,
    project_probe_catalog,
)
from agent_memory_lab.experiment_orchestrator.memory_probe_protocol import (
    ProbeEpisode,
    ProbePlan,
    ProbeTask,
)
from agent_memory_lab.experiment_orchestrator.memory_probe_scenarios import (
    load_probe_task,
    probe_task_content_sha256,
)
from agent_memory_lab.models.benchmark import RepositoryScenario
from agent_memory_lab.models.evaluator_catalog import EvaluatorResourceProfile
from agent_memory_lab.models.learning_protocol import LearningPhaseEffort
from tests.unit.test_trusted_container_image_admission import FakeDockerRunner, _admit


def _plan(**kwargs: object) -> ProbePlan:
    return ProbePlan(
        plan_id="binding-test",
        episodes=(
            ProbeEpisode("one", ProbeTask("scenario", "source"), ProbeTask("scenario", "target")),
        ),
        arms=("none", "matched"),
        **kwargs,
    )


@pytest.fixture(scope="module")
def scenario() -> RepositoryScenario:
    return load_probe_task(
        Path(__file__).resolve().parents[2]
        / "benchmarks/coding_agent_memory_continuity/repository_scenarios/swe-context-sympy-10",
        "rel-19484",
    )


def _catalog(tmp_path: Path, scenario: RepositoryScenario) -> FormalEvaluatorCatalog:
    source = scenario.coding_tasks[0].repository_source
    assert source is not None
    image = _admit(tmp_path, FakeDockerRunner())
    return FormalEvaluatorCatalog(
        catalog_id="original-catalog",
        content_sha256="a" * 64,
        evaluator_id="swebench",
        configuration_sha256="b" * 64,
        routes=(
            FormalEvaluatorCatalogRoute(
                binding_id="sympy-runtime",
                scenario_id="swe-context-sympy-10",
                repository_revisions=(source.revision, "f" * 40),
                image=image,
                resources=EvaluatorResourceProfile(memory="2g", tmpfs_size="128m", pids_limit=256),
            ),
        ),
    )


def test_projection_keeps_admitted_image_and_resources_and_rebinds_identity(
    tmp_path: Path, scenario: RepositoryScenario
) -> None:
    original = _catalog(tmp_path, scenario)
    projected = project_probe_catalog(original, "swe-context-sympy-10", scenario)
    route = projected.routes[0]
    source = scenario.coding_tasks[0].repository_source
    assert source is not None
    assert route.image is original.routes[0].image
    assert route.resources is original.routes[0].resources
    assert route.scenario_id == scenario.scenario_id
    assert route.repository_revisions == (source.revision,)
    assert projected.configuration_sha256 == original.configuration_sha256
    assert projected.evaluator_id == original.evaluator_id
    assert projected.content_sha256 != original.content_sha256
    assert projected.catalog_id != original.catalog_id
    assert project_probe_catalog(original, "swe-context-sympy-10", scenario) == projected
    changed = project_probe_catalog(
        replace(original, content_sha256="c" * 64), "swe-context-sympy-10", scenario
    )
    assert changed.content_sha256 != projected.content_sha256


def test_catalog_projection_rejects_wrong_origin_or_missing_revision(
    tmp_path: Path, scenario: RepositoryScenario
) -> None:
    original = _catalog(tmp_path, scenario)
    with pytest.raises(ValueError, match="original scenario"):
        project_probe_catalog(original, "swe-context-sphinx-16", scenario)
    missing = replace(
        original,
        routes=(replace(original.routes[0], repository_revisions=("f" * 40,)),),
    )
    with pytest.raises(ValueError, match="exactly one admitted"):
        project_probe_catalog(missing, "swe-context-sympy-10", scenario)


@pytest.mark.parametrize("count", (1, 2, 3, 20, 170))
def test_evaluator_invocations_share_one_total_cap(count: int) -> None:
    execution, learning = probe_policies(_plan(), source=False, required_invocation_count=count)
    deadlines = execution.phase_deadline_policy
    assert deadlines is learning.phase_deadline_policy
    assert deadlines.evaluation_phase_timeout_seconds == 180
    assert deadlines.evaluation_overhead_margin_seconds == 10
    assert deadlines.evaluation_invocation_timeout_seconds * count + 10 <= 180
    deadlines.validate_sequential_evaluation(count)


def test_policies_bind_source_writer_reader_effort_and_attempt_limits() -> None:
    plan = _plan(
        source_effort="medium",
        writer_effort="medium",
        reader_effort="low",
        source_max_attempts=3,
        source_timeout_seconds=200,
        reader_timeout_seconds=50,
        capture_timeout_seconds=25,
    )
    source_execution, source_learning = probe_policies(plan, True, 2)
    reader_execution, reader_learning = probe_policies(plan, False, 2)
    assert source_execution.attempt_policy.max_attempts_per_coding_task == 3
    assert source_learning.learning_policy.diagnostic.effort is LearningPhaseEffort.MEDIUM
    assert source_learning.learning_policy.diagnostic.no_progress_timeout_seconds == 120
    assert source_learning.learning_policy.capture.effort is LearningPhaseEffort.MEDIUM
    assert source_learning.learning_policy.capture.absolute_timeout_seconds == 25
    assert reader_execution.attempt_policy.max_attempts_per_coding_task == 1
    assert reader_learning.learning_policy.max_diagnostic_attempts_per_coding_task == 1
    assert reader_learning.learning_policy.diagnostic.effort is LearningPhaseEffort.LOW
    assert reader_learning.learning_policy.diagnostic.absolute_timeout_seconds == 50
    assert reader_learning.learning_policy.diagnostic.no_progress_timeout_seconds == 49


@pytest.mark.parametrize("seconds, expected", ((90, 90), (181, 180)))
def test_evaluation_never_inflates_requested_budget(seconds: int, expected: int) -> None:
    execution, _ = probe_policies(_plan(evaluation_timeout_seconds=seconds), False, 2)
    assert execution.phase_deadline_policy.evaluation_phase_timeout_seconds == expected


@pytest.mark.parametrize("count", (0, True, -1, 171))
def test_invalid_evaluation_budget_fails_before_execution(count: int) -> None:
    with pytest.raises(ValueError):
        probe_policies(_plan(), False, count)
    with pytest.raises(ValueError, match="evaluation budget"):
        probe_policies(_plan(evaluation_timeout_seconds=11), False, 2)


def test_run_plan_uses_projected_semantics_and_live_policy_resolution_id(
    tmp_path: Path, scenario: RepositoryScenario
) -> None:
    catalog = project_probe_catalog(_catalog(tmp_path, scenario), "swe-context-sympy-10", scenario)
    policies, _ = probe_policies(_plan(), False, 2)
    plan = build_probe_run_plan("probe-run-1", scenario, "codex", "none", catalog, policies)
    assert plan.scenario_id == scenario.scenario_id
    assert plan.scenario_content_sha256 == probe_task_content_sha256(scenario)
    assert plan.coding_task_ids == ("rel-19484",)
    assert plan.task_positions == (1,)
    semantic = plan.positions[0].evaluation_semantic_commitment
    assert semantic.evaluator_runtime_sha256 == catalog.routes[0].image.image_content_id[7:]
    # ProductionLearningPositionSource uses <run_id>:learning-policy-resolution.
    # Another run must receive a fresh commitment, even for the same task/image.
    other = build_probe_run_plan("probe-run-2", scenario, "codex", "none", catalog, policies)
    assert (
        semantic.evaluation_request_context_sha256
        != other.positions[0].evaluation_semantic_commitment.evaluation_request_context_sha256
    )
    changed = replace(
        scenario,
        authoritative_guards=(
            replace(scenario.authoritative_guards[0], active_task_positions=None),
        ),
    )
    changed_plan = build_probe_run_plan("probe-run-1", changed, "codex", "none", catalog, policies)
    changed_semantic = changed_plan.positions[0].evaluation_semantic_commitment
    assert (
        semantic.authoritative_guard_assets_sha256
        != changed_semantic.authoritative_guard_assets_sha256
    )


def test_run_plan_rejects_unprojected_catalog(
    tmp_path: Path, scenario: RepositoryScenario
) -> None:
    original = _catalog(tmp_path, scenario)
    policies, _ = probe_policies(_plan(), False, 2)
    with pytest.raises(ValueError, match="exactly cover"):
        build_probe_run_plan("probe-run-1", scenario, "codex", "none", original, policies)


def test_explicit_idle_budget_is_bound_without_changing_absolute_turn_limit():
    plan = _plan(source_timeout_seconds=1800)
    _, ordinary = probe_policies(plan, True, 2)
    _, extended = probe_policies(plan, True, 2, diagnostic_idle_seconds=1799)
    assert ordinary.learning_policy.diagnostic.no_progress_timeout_seconds == 120
    assert extended.learning_policy.diagnostic.no_progress_timeout_seconds == 1799
    assert extended.learning_policy.diagnostic.absolute_timeout_seconds == 1800
    for invalid in [0, True, 1800]:
        with pytest.raises(ValueError):
            probe_policies(plan, True, 2, diagnostic_idle_seconds=invalid)
