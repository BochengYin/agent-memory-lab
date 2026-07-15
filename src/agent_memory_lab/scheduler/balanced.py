"""Seeded balanced interleaving for complete BenchmarkRun comparison blocks."""

from __future__ import annotations

import hashlib
import random
from dataclasses import dataclass

from agent_memory_lab.models.experiment import (
    ComparisonBlock,
    ExperimentPlan,
    ExperimentSchedule,
    ScheduledBenchmarkRun,
    SchedulingPolicy,
)
from agent_memory_lab.models.memory import validate_stable_identifier


@dataclass(frozen=True)
class _UnnumberedBlock:
    block_id: str
    coding_agent_id: str
    scenario_id: str
    repetition: int
    variant_ids: tuple[str, ...]


def build_experiment_schedule(plan: ExperimentPlan) -> ExperimentSchedule:
    """Compile one immutable schedule without changing in-Run task or Attempt order."""

    if type(plan) is not ExperimentPlan:
        raise TypeError("plan must be an ExperimentPlan")
    randomizer = random.Random(plan.randomization_seed)
    variant_ids = [variant.variant_id for variant in plan.variants]
    if plan.scheduling_policy is SchedulingPolicy.BALANCED_INTERLEAVED:
        randomizer.shuffle(variant_ids)

    unnumbered: list[_UnnumberedBlock] = []
    for coding_agent_id in plan.coding_agent_ids:
        for scenario_id in plan.scenario_ids:
            initial_rotation = randomizer.randrange(len(variant_ids)) if plan.comparative else 0
            for repetition in range(1, plan.repetitions + 1):
                if plan.comparative:
                    rotation = (initial_rotation + repetition - 1) % len(variant_ids)
                    ordered_variants = tuple(variant_ids[rotation:] + variant_ids[:rotation])
                else:
                    ordered_variants = tuple(variant_ids)
                block_id = f"block:{coding_agent_id}:{scenario_id}:rep-{repetition}"
                unnumbered.append(
                    _UnnumberedBlock(
                        block_id=block_id,
                        coding_agent_id=coding_agent_id,
                        scenario_id=scenario_id,
                        repetition=repetition,
                        variant_ids=ordered_variants,
                    )
                )

    if plan.comparative:
        randomizer.shuffle(unnumbered)

    blocks: list[ComparisonBlock] = []
    next_run_ordinal = 1
    for block_ordinal, block in enumerate(unnumbered, start=1):
        runs = []
        for variant_id in block.variant_ids:
            run_id = (
                f"run:{plan.plan_id}:seed-{plan.randomization_seed}:"
                f"{block.coding_agent_id}:{block.scenario_id}:"
                f"rep-{block.repetition}:{variant_id}"
            )
            runs.append(
                ScheduledBenchmarkRun(
                    run_id=run_id,
                    block_id=block.block_id,
                    coding_agent_id=block.coding_agent_id,
                    scenario_id=block.scenario_id,
                    repetition=block.repetition,
                    variant_id=variant_id,
                    planned_ordinal=next_run_ordinal,
                )
            )
            next_run_ordinal += 1
        blocks.append(
            ComparisonBlock(
                block_id=block.block_id,
                coding_agent_id=block.coding_agent_id,
                scenario_id=block.scenario_id,
                repetition=block.repetition,
                planned_block_ordinal=block_ordinal,
                runs=tuple(runs),
            )
        )
    return ExperimentSchedule(
        plan_id=plan.plan_id,
        randomization_seed=plan.randomization_seed,
        comparative=plan.comparative,
        blocks=tuple(blocks),
    )


def derive_replacement_seed(
    original_seed: int,
    original_block_id: str,
    replacement_ordinal: int,
) -> int:
    if isinstance(original_seed, bool) or not isinstance(original_seed, int) or original_seed < 0:
        raise ValueError("original_seed must be a non-negative integer")
    validate_stable_identifier("original_block_id", original_block_id)
    if (
        isinstance(replacement_ordinal, bool)
        or not isinstance(replacement_ordinal, int)
        or replacement_ordinal <= 0
    ):
        raise ValueError("replacement_ordinal must be a positive integer")
    material = f"{original_seed}:{original_block_id}:{replacement_ordinal}".encode()
    return int.from_bytes(hashlib.sha256(material).digest()[:8], "big") % (2**63)
