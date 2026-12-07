from pathlib import Path

from agent_memory_lab.benchmark_suite.expansion import expand_benchmark_suite
from agent_memory_lab.experiment_orchestrator.learning_manifest import (
    LearningScheduleScope,
)
from agent_memory_lab.experiment_orchestrator.learning_production_planner import (
    CANONICAL_LEARNING_PRODUCTION_METHODS,
    build_exact_learning_production_protocol_manifest,
)
from agent_memory_lab.models.learning_protocol import LearningPhaseEffort
from agent_memory_lab.models.learning_runtime import (
    LearningPhaseRuntimeProfile,
    LearningRuntimeBinding,
    LearningWorkPhase,
)
from agent_memory_lab.repository_scenario.evaluator_catalog import (
    load_evaluator_catalog,
)

ROOT = Path(__file__).resolve().parents[2]
BENCHMARKS = ROOT / "benchmarks/coding_agent_memory_continuity"
LEARNING_SUITE = BENCHMARKS / "suites/learning-v1/suite.yaml"
LONG_SUITE = BENCHMARKS / "suites/long-v1/suite.yaml"
SCENARIOS = BENCHMARKS / "repository_scenarios"
CATALOG = BENCHMARKS / "suites/long-v1/evaluator-catalog.yaml"


def _runtime_binding(agent: str, provider: str) -> LearningRuntimeBinding:
    return LearningRuntimeBinding(
        coding_agent_id=agent,
        provider_id=provider,
        profiles=(
            LearningPhaseRuntimeProfile(
                phase=LearningWorkPhase.DIAGNOSTIC,
                requested_model_id="model-1",
                resolved_model_id="model-1",
                reasoning_effort=LearningPhaseEffort.MEDIUM,
                absolute_timeout_seconds=1800,
                no_progress_timeout_seconds=600,
                invocation_profile_sha256="1" * 64,
                live_evidence_sha256="2" * 64,
            ),
            LearningPhaseRuntimeProfile(
                phase=LearningWorkPhase.CAPTURE,
                requested_model_id="model-1",
                resolved_model_id="model-1",
                reasoning_effort=LearningPhaseEffort.LOW,
                absolute_timeout_seconds=90,
                no_progress_timeout_seconds=None,
                invocation_profile_sha256="3" * 64,
                live_evidence_sha256="4" * 64,
            ),
        ),
    )


def test_exact_learning_planner_covers_all_scenarios_tasks_agents_and_methods() -> None:
    expanded = expand_benchmark_suite(LEARNING_SUITE, SCENARIOS)
    long_expanded = expand_benchmark_suite(LONG_SUITE, SCENARIOS)
    catalog = load_evaluator_catalog(CATALOG, expanded_suite=long_expanded)

    manifest = build_exact_learning_production_protocol_manifest(
        suite_bytes=LEARNING_SUITE.read_bytes(),
        expanded_suite=expanded,
        evaluator_catalog=catalog,
        runtime_bindings=(
            _runtime_binding("claude-code", "anthropic"),
            _runtime_binding("codex", "codex"),
        ),
        plan_id="learning-v1-production-test",
        randomization_seed=731,
    )

    methods = {
        (method.variant_id, method.mechanism_id)
        for method in CANONICAL_LEARNING_PRODUCTION_METHODS
    }
    assert manifest.schedule_scope is LearningScheduleScope.FULL_DECLARED_MATRIX
    assert len(manifest.runs) == 24
    assert sum(len(run.positions) for run in manifest.runs) == 270
    assert {
        (run.variant_id, run.mechanism_id) for run in manifest.runs
    } == methods
    assert {run.scenario_id for run in manifest.runs} == {
        scenario.scenario_id for scenario in expanded.repository_scenarios
    }
    assert {run.coding_agent_id for run in manifest.runs} == {
        "claude-code",
        "codex",
    }
    assert tuple(len(lane.ordered_run_ids) for lane in manifest.lane_protocol.lanes) == (
        12,
        12,
    )
    assert manifest.lane_protocol.max_concurrent_benchmark_runs == 2
    assert manifest.lane_protocol.max_concurrent_per_lane == 1
