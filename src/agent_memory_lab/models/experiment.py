"""Immutable ExperimentPlan and scheduled BenchmarkRun declarations."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from agent_memory_lab.models.benchmark import CodeStatePolicy
from agent_memory_lab.models.memory import validate_stable_identifier
from agent_memory_lab.models.policies import (
    AttemptPolicy,
    PhaseDeadlinePolicy,
    ResolvedPolicies,
)


class SchedulingPolicy(str, Enum):
    BALANCED_INTERLEAVED = "balanced_interleaved"
    SEQUENTIAL_DIAGNOSTIC = "sequential_diagnostic"


class VariantRole(str, Enum):
    PRODUCTION = "production"
    CALIBRATION = "calibration"
    DIAGNOSTIC = "diagnostic"


@dataclass(frozen=True)
class ExperimentVariant:
    variant_id: str
    mechanism_id: str
    role: VariantRole = VariantRole.PRODUCTION

    def __post_init__(self) -> None:
        validate_stable_identifier("variant_id", self.variant_id)
        validate_stable_identifier("mechanism_id", self.mechanism_id)
        if type(self.role) is not VariantRole:
            raise ValueError("role must be a VariantRole")


@dataclass(frozen=True)
class ExperimentPlan:
    plan_id: str
    suite_id: str
    suite_version: str
    scenario_ids: tuple[str, ...]
    coding_agent_ids: tuple[str, ...]
    variants: tuple[ExperimentVariant, ...]
    repetitions: int
    scheduling_policy: SchedulingPolicy
    randomization_seed: int
    attempt_policy_override: AttemptPolicy | None = None
    phase_deadline_policy_override: PhaseDeadlinePolicy | None = None
    max_replacement_blocks: int = 0
    suite_content_sha256: str | None = None

    def __post_init__(self) -> None:
        for name in ("plan_id", "suite_id", "suite_version"):
            validate_stable_identifier(name, getattr(self, name))
        _validate_identifier_tuple("scenario_ids", self.scenario_ids)
        _validate_identifier_tuple("coding_agent_ids", self.coding_agent_ids)
        if (
            type(self.variants) is not tuple
            or not self.variants
            or any(type(variant) is not ExperimentVariant for variant in self.variants)
        ):
            raise ValueError("variants must be a non-empty tuple of ExperimentVariant values")
        variant_ids = tuple(variant.variant_id for variant in self.variants)
        if len(variant_ids) != len(set(variant_ids)):
            raise ValueError("variant ids must be unique")
        if (
            isinstance(self.repetitions, bool)
            or not isinstance(self.repetitions, int)
            or self.repetitions <= 0
        ):
            raise ValueError("repetitions must be a positive integer")
        if type(self.scheduling_policy) is not SchedulingPolicy:
            raise ValueError("scheduling_policy must be a SchedulingPolicy")
        if (
            isinstance(self.randomization_seed, bool)
            or not isinstance(self.randomization_seed, int)
            or self.randomization_seed < 0
        ):
            raise ValueError("randomization_seed must be a non-negative integer")
        if self.attempt_policy_override is not None and not isinstance(
            self.attempt_policy_override, AttemptPolicy
        ):
            raise ValueError("attempt_policy_override must be an AttemptPolicy or None")
        if self.phase_deadline_policy_override is not None and not isinstance(
            self.phase_deadline_policy_override, PhaseDeadlinePolicy
        ):
            raise ValueError("phase_deadline_policy_override must be a PhaseDeadlinePolicy or None")
        if (
            isinstance(self.max_replacement_blocks, bool)
            or not isinstance(self.max_replacement_blocks, int)
            or self.max_replacement_blocks < 0
        ):
            raise ValueError("max_replacement_blocks must be a non-negative integer")
        if self.suite_content_sha256 is not None and (
            len(self.suite_content_sha256) != 64
            or any(character not in "0123456789abcdef" for character in self.suite_content_sha256)
        ):
            raise ValueError("suite_content_sha256 must be a lowercase SHA-256 digest or None")
        if self.scheduling_policy is SchedulingPolicy.BALANCED_INTERLEAVED:
            if len(self.variants) < 2:
                raise ValueError("balanced comparison requires at least two variants")
            if self.policy_overrides_present:
                raise ValueError("a plan with policy overrides cannot be comparative")

    @property
    def comparative(self) -> bool:
        return self.scheduling_policy is SchedulingPolicy.BALANCED_INTERLEAVED

    @property
    def policy_overrides_present(self) -> bool:
        return (
            self.attempt_policy_override is not None
            or self.phase_deadline_policy_override is not None
        )


@dataclass(frozen=True)
class ScheduledBenchmarkRun:
    run_id: str
    block_id: str
    coding_agent_id: str
    scenario_id: str
    repetition: int
    variant_id: str
    planned_ordinal: int

    def __post_init__(self) -> None:
        for name in (
            "run_id",
            "block_id",
            "coding_agent_id",
            "scenario_id",
            "variant_id",
        ):
            validate_stable_identifier(name, getattr(self, name))
        for name in ("repetition", "planned_ordinal"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ValueError(f"{name} must be a positive integer")


@dataclass(frozen=True)
class ComparisonBlock:
    block_id: str
    coding_agent_id: str
    scenario_id: str
    repetition: int
    planned_block_ordinal: int
    runs: tuple[ScheduledBenchmarkRun, ...]

    def __post_init__(self) -> None:
        for name in ("block_id", "coding_agent_id", "scenario_id"):
            validate_stable_identifier(name, getattr(self, name))
        for name in ("repetition", "planned_block_ordinal"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ValueError(f"{name} must be a positive integer")
        if type(self.runs) is not tuple or not self.runs:
            raise ValueError("runs must be a non-empty tuple")
        if any(
            run.block_id != self.block_id
            or run.coding_agent_id != self.coding_agent_id
            or run.scenario_id != self.scenario_id
            or run.repetition != self.repetition
            for run in self.runs
        ):
            raise ValueError("every run must match its comparison block identity")
        variant_ids = tuple(run.variant_id for run in self.runs)
        if len(variant_ids) != len(set(variant_ids)):
            raise ValueError("a comparison block cannot repeat a variant")


@dataclass(frozen=True)
class ExperimentSchedule:
    plan_id: str
    randomization_seed: int
    comparative: bool
    blocks: tuple[ComparisonBlock, ...]

    def __post_init__(self) -> None:
        validate_stable_identifier("plan_id", self.plan_id)
        if (
            isinstance(self.randomization_seed, bool)
            or not isinstance(self.randomization_seed, int)
            or self.randomization_seed < 0
        ):
            raise ValueError("randomization_seed must be a non-negative integer")
        if type(self.comparative) is not bool:
            raise ValueError("comparative must be a bool")
        if type(self.blocks) is not tuple or not self.blocks:
            raise ValueError("blocks must be a non-empty tuple")
        if tuple(block.planned_block_ordinal for block in self.blocks) != tuple(
            range(1, len(self.blocks) + 1)
        ):
            raise ValueError("comparison block ordinals must be consecutive")
        run_ordinals = tuple(run.planned_ordinal for run in self.runs)
        if run_ordinals != tuple(range(1, len(run_ordinals) + 1)):
            raise ValueError("run ordinals must be consecutive")
        run_ids = tuple(run.run_id for run in self.runs)
        if len(run_ids) != len(set(run_ids)):
            raise ValueError("scheduled run ids must be unique")

    @property
    def runs(self) -> tuple[ScheduledBenchmarkRun, ...]:
        return tuple(run for block in self.blocks for run in block.runs)


@dataclass(frozen=True)
class ScenarioContentPin:
    scenario_id: str
    content_sha256: str
    coding_task_count: int
    code_state_policy: CodeStatePolicy

    def __post_init__(self) -> None:
        validate_stable_identifier("scenario_id", self.scenario_id)
        if len(self.content_sha256) != 64 or any(
            character not in "0123456789abcdef" for character in self.content_sha256
        ):
            raise ValueError("content_sha256 must be a lowercase SHA-256 digest")
        if (
            isinstance(self.coding_task_count, bool)
            or not isinstance(self.coding_task_count, int)
            or self.coding_task_count <= 0
        ):
            raise ValueError("coding_task_count must be positive")
        if type(self.code_state_policy) is not CodeStatePolicy:
            raise ValueError("code_state_policy must be a CodeStatePolicy")


@dataclass(frozen=True)
class ExperimentManifest:
    """Immutable, execution-neutral resolution of a planned experiment."""

    schema_version: int
    plan: ExperimentPlan
    resolved_policies: ResolvedPolicies
    schedule: ExperimentSchedule
    scenario_content_pins: tuple[ScenarioContentPin, ...]
    suite_is_subset: bool
    estimated_max_duration_seconds: int

    def __post_init__(self) -> None:
        if self.schema_version != 1:
            raise ValueError("ExperimentManifest schema_version must be 1")
        if self.schedule.plan_id != self.plan.plan_id:
            raise ValueError("schedule plan id must match ExperimentPlan")
        if self.schedule.randomization_seed != self.plan.randomization_seed:
            raise ValueError("schedule seed must match ExperimentPlan")
        if self.schedule.comparative is not self.plan.comparative:
            raise ValueError("schedule comparison verdict must match ExperimentPlan")
        if self.plan.comparative and not self.resolved_policies.comparative:
            raise ValueError("a comparative ExperimentPlan requires comparative policies")
        if self.plan.suite_content_sha256 is None:
            raise ValueError("ExperimentManifest requires a pinned suite content hash")
        if type(self.scenario_content_pins) is not tuple or not self.scenario_content_pins:
            raise ValueError("scenario_content_pins must be a non-empty tuple")
        if type(self.suite_is_subset) is not bool:
            raise ValueError("suite_is_subset must be a bool")
        pinned_ids = tuple(pin.scenario_id for pin in self.scenario_content_pins)
        if len(pinned_ids) != len(set(pinned_ids)) or set(pinned_ids) != set(
            self.plan.scenario_ids
        ):
            raise ValueError("scenario content pins must exactly cover the selected scenarios")
        variant_ids = {variant.variant_id for variant in self.plan.variants}
        agent_ids = set(self.plan.coding_agent_ids)
        scenario_ids = set(self.plan.scenario_ids)
        if any(run.variant_id not in variant_ids for run in self.schedule.runs):
            raise ValueError("schedule references a variant outside ExperimentPlan")
        if any(run.coding_agent_id not in agent_ids for run in self.schedule.runs):
            raise ValueError("schedule references a CodingAgent outside ExperimentPlan")
        if any(run.scenario_id not in scenario_ids for run in self.schedule.runs):
            raise ValueError("schedule references a scenario outside ExperimentPlan")
        if (
            isinstance(self.estimated_max_duration_seconds, bool)
            or not isinstance(self.estimated_max_duration_seconds, int)
            or self.estimated_max_duration_seconds <= 0
        ):
            raise ValueError("estimated_max_duration_seconds must be positive")


def _validate_identifier_tuple(name: str, values: object) -> None:
    if type(values) is not tuple or not values or any(type(value) is not str for value in values):
        raise ValueError(f"{name} must be a non-empty tuple of identifiers")
    for value in values:
        validate_stable_identifier(name, value)
    if len(values) != len(set(values)):
        raise ValueError(f"{name} must be unique")
