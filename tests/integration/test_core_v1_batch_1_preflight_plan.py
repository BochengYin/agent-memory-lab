from __future__ import annotations

from pathlib import Path

from agent_memory_lab.experiment_orchestrator.plan_experiment import (
    load_experiment_plan_manifest,
    plan_experiment,
)
from agent_memory_lab.models.experiment import SchedulingPolicy, VariantRole

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
PLAN_MANIFEST = REPOSITORY_ROOT / "experiment_plans" / "core-v1" / "batch-1-preflight-proposal.yaml"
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
CORE_V1_SUITE_SHA256 = "7ba29149fe70238a3c70290155a61b88e2184c36287f1039230cca382d21b51b"


def test_checked_in_batch_1_preflight_proposal_pins_the_frozen_comparison() -> None:
    plan, suite = load_experiment_plan_manifest(PLAN_MANIFEST, SUITE_MANIFEST)

    assert (suite.suite_id, suite.version) == ("core-v1", "1.0.0")
    assert plan.plan_id == "core-v1-batch-1-preflight-proposal"
    assert plan.suite_content_sha256 == CORE_V1_SUITE_SHA256
    assert plan.scenario_ids == ("flask-extension-sequence",)
    assert plan.coding_agent_ids == ("claude-code", "codex")
    assert tuple(
        (variant.variant_id, variant.mechanism_id, variant.role) for variant in plan.variants
    ) == (
        ("none-calibration", "none", VariantRole.CALIBRATION),
        (
            "ai-wiki-no-router",
            "ai_wiki_no_router@b6607b0-default-v1",
            VariantRole.PRODUCTION,
        ),
        (
            "self-improvement-loop",
            "pskoett_self_improvement_loop@20e64cec-full-hooks-v1",
            VariantRole.PRODUCTION,
        ),
    )
    assert plan.repetitions == 1
    assert plan.scheduling_policy is SchedulingPolicy.BALANCED_INTERLEAVED
    assert plan.randomization_seed == 731
    assert plan.max_replacement_blocks == 0


def test_checked_in_batch_1_preflight_proposal_plans_six_runs() -> None:
    planned = plan_experiment(
        plan_manifest_path=PLAN_MANIFEST,
        suite_manifest_path=SUITE_MANIFEST,
        scenario_store=SCENARIO_STORE,
    )

    assert planned.resolved_run_count == 6
    assert len(planned.schedule.blocks) == 2
    assert {block.coding_agent_id for block in planned.schedule.blocks} == {
        "claude-code",
        "codex",
    }
    assert all(
        {run.variant_id for run in block.runs}
        == {"none-calibration", "ai-wiki-no-router", "self-improvement-loop"}
        for block in planned.schedule.blocks
    )
