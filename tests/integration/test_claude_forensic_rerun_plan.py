from __future__ import annotations

from pathlib import Path

from agent_memory_lab.experiment_orchestrator.plan_experiment import (
    load_experiment_plan_manifest,
    plan_experiment,
)
from agent_memory_lab.models.experiment import SchedulingPolicy

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
PLAN_MANIFEST = (
    REPOSITORY_ROOT / "experiment_plans" / "core-v1" / "claude-d79-forensic-rerun-v1.yaml"
)
SUITE_MANIFEST = (
    REPOSITORY_ROOT
    / "benchmarks"
    / "coding_agent_memory_continuity"
    / "suites"
    / "core-v1"
    / "suite.yaml"
)
SCENARIO_STORE = (
    REPOSITORY_ROOT / "benchmarks" / "coding_agent_memory_continuity" / "repository_scenarios"
)


def test_checked_in_claude_forensic_plan_resolves_exactly_three_noncomparative_runs() -> None:
    plan, suite = load_experiment_plan_manifest(PLAN_MANIFEST, SUITE_MANIFEST)
    planned = plan_experiment(
        plan_manifest_path=PLAN_MANIFEST,
        suite_manifest_path=SUITE_MANIFEST,
        scenario_store=SCENARIO_STORE,
    )

    assert (suite.suite_id, suite.version) == ("core-v1", "1.0.0")
    assert plan.plan_id == "core-v1-claude-d79-forensic-rerun-v1"
    assert plan.coding_agent_ids == ("claude-code",)
    assert plan.scheduling_policy is SchedulingPolicy.SEQUENTIAL_DIAGNOSTIC
    assert plan.repetitions == 1
    assert plan.max_replacement_blocks == 0
    assert planned.schedule.comparative is False
    assert planned.resolved_run_count == 3
    assert tuple(run.coding_agent_id for run in planned.schedule.runs) == (
        "claude-code",
        "claude-code",
        "claude-code",
    )
    assert tuple(run.variant_id for run in planned.schedule.runs) == (
        "self-improvement-loop",
        "ai-wiki-no-router",
        "none-calibration",
    )
