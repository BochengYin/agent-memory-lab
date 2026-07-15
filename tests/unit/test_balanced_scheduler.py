from __future__ import annotations

from collections import Counter

import pytest

from agent_memory_lab.models.experiment import (
    ExperimentPlan,
    ExperimentVariant,
    SchedulingPolicy,
)
from agent_memory_lab.scheduler.balanced import (
    build_experiment_schedule,
    derive_replacement_seed,
)


def comparative_plan(*, seed: int = 731) -> ExperimentPlan:
    return ExperimentPlan(
        plan_id="core-v1-batch-1",
        suite_id="core-v1",
        suite_version="1.0.0",
        scenario_ids=("flask-extension-sequence",),
        coding_agent_ids=("claude-code", "codex"),
        variants=(
            ExperimentVariant("ai-wiki", "ai_wiki_no_router@b6607b0-default-v1"),
            ExperimentVariant(
                "self-improvement",
                "pskoett_self_improvement_loop@20e64cec-full-hooks-v1",
            ),
        ),
        repetitions=5,
        scheduling_policy=SchedulingPolicy.BALANCED_INTERLEAVED,
        randomization_seed=seed,
    )


def test_balanced_schedule_builds_one_complete_comparison_block_per_stratum_repetition() -> None:
    plan = comparative_plan()

    schedule = build_experiment_schedule(plan)

    assert schedule.comparative is True
    assert len(schedule.blocks) == 10
    assert len(schedule.runs) == 20
    for block in schedule.blocks:
        assert len(block.runs) == 2
        assert {run.variant_id for run in block.runs} == {
            "ai-wiki",
            "self-improvement",
        }
        assert len({run.block_id for run in block.runs}) == 1
        assert len({run.coding_agent_id for run in block.runs}) == 1
        assert len({run.scenario_id for run in block.runs}) == 1
        assert len({run.repetition for run in block.runs}) == 1


def test_balanced_schedule_balances_variant_positions_within_each_stratum() -> None:
    schedule = build_experiment_schedule(comparative_plan())

    for agent_id in ("claude-code", "codex"):
        blocks = tuple(block for block in schedule.blocks if block.coding_agent_id == agent_id)
        positions = Counter(
            (run.variant_id, position)
            for block in blocks
            for position, run in enumerate(block.runs, start=1)
        )
        for variant_id in ("ai-wiki", "self-improvement"):
            counts = [positions[(variant_id, 1)], positions[(variant_id, 2)]]
            assert max(counts) - min(counts) <= 1


def test_balanced_schedule_is_seeded_and_reproducible() -> None:
    first = build_experiment_schedule(comparative_plan(seed=731))
    replay = build_experiment_schedule(comparative_plan(seed=731))
    different = build_experiment_schedule(comparative_plan(seed=947))

    assert first == replay
    assert tuple(run.run_id for run in first.runs) != tuple(run.run_id for run in different.runs)
    assert tuple(run.variant_id for run in first.runs) != tuple(
        run.variant_id for run in different.runs
    )


def test_sequential_diagnostic_schedule_is_explicitly_non_comparative() -> None:
    plan = ExperimentPlan(
        plan_id="diagnostic",
        suite_id="core-v1",
        suite_version="1.0.0",
        scenario_ids=("flask-extension-sequence",),
        coding_agent_ids=("reference-solution",),
        variants=(ExperimentVariant("none", "none"),),
        repetitions=2,
        scheduling_policy=SchedulingPolicy.SEQUENTIAL_DIAGNOSTIC,
        randomization_seed=0,
    )

    schedule = build_experiment_schedule(plan)

    assert schedule.comparative is False
    assert [run.repetition for run in schedule.runs] == [1, 2]
    assert [run.variant_id for run in schedule.runs] == ["none", "none"]


def test_comparative_schedule_rejects_only_one_variant() -> None:
    with pytest.raises(ValueError, match="at least two variants"):
        ExperimentPlan(
            plan_id="invalid-comparison",
            suite_id="core-v1",
            suite_version="1.0.0",
            scenario_ids=("flask-extension-sequence",),
            coding_agent_ids=("codex",),
            variants=(ExperimentVariant("none", "none"),),
            repetitions=2,
            scheduling_policy=SchedulingPolicy.BALANCED_INTERLEAVED,
            randomization_seed=1,
        )


def test_experiment_plan_rejects_duplicate_strata_and_variants() -> None:
    with pytest.raises(ValueError, match="scenario_ids must be unique"):
        ExperimentPlan(
            plan_id="duplicate-scenario",
            suite_id="core-v1",
            suite_version="1.0.0",
            scenario_ids=("scenario", "scenario"),
            coding_agent_ids=("codex",),
            variants=(ExperimentVariant("none", "none"),),
            repetitions=1,
            scheduling_policy=SchedulingPolicy.SEQUENTIAL_DIAGNOSTIC,
            randomization_seed=1,
        )

    with pytest.raises(ValueError, match="variant ids must be unique"):
        ExperimentPlan(
            plan_id="duplicate-variant",
            suite_id="core-v1",
            suite_version="1.0.0",
            scenario_ids=("scenario",),
            coding_agent_ids=("codex",),
            variants=(
                ExperimentVariant("same", "none"),
                ExperimentVariant("same", "seeded-readonly"),
            ),
            repetitions=1,
            scheduling_policy=SchedulingPolicy.SEQUENTIAL_DIAGNOSTIC,
            randomization_seed=1,
        )


def test_replacement_seed_is_stable_and_scoped_to_block_and_ordinal() -> None:
    first = derive_replacement_seed(731, "block:codex:flask:1", 1)

    assert first == derive_replacement_seed(731, "block:codex:flask:1", 1)
    assert first != derive_replacement_seed(731, "block:codex:flask:1", 2)
    assert first != derive_replacement_seed(731, "block:claude:flask:1", 1)
    assert 0 <= first < 2**63
