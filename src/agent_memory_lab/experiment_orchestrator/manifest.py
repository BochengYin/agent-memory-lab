"""Explicit JSON contract for a resolved, execution-neutral ExperimentManifest."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from agent_memory_lab.experiment_orchestrator.plan_experiment import PlannedExperiment
from agent_memory_lab.models.benchmark import CodeStatePolicy
from agent_memory_lab.models.experiment import (
    ComparisonBlock,
    ExperimentManifest,
    ExperimentPlan,
    ExperimentSchedule,
    ExperimentVariant,
    ScenarioContentPin,
    ScheduledBenchmarkRun,
    SchedulingPolicy,
    VariantRole,
)
from agent_memory_lab.models.feedback import FeedbackPolicy
from agent_memory_lab.models.policies import (
    AttemptPolicy,
    PhaseDeadlinePolicy,
    PolicySource,
    ResolvedPolicies,
)
from agent_memory_lab.scheduler.balanced import build_experiment_schedule


class ExperimentManifestWireError(ValueError):
    """The resolved experiment manifest is incomplete or internally inconsistent."""


def build_experiment_manifest(planned: PlannedExperiment) -> ExperimentManifest:
    _require_deterministic_schedule(planned.plan, planned.schedule)
    selected_ids = {
        scenario.scenario_id for scenario in planned.expanded_suite.repository_scenarios
    }
    scenario_by_id = {
        scenario.scenario_id: scenario for scenario in planned.expanded_suite.repository_scenarios
    }
    pins = tuple(
        ScenarioContentPin(
            scenario_id=reference.scenario_id,
            content_sha256=reference.content_sha256,
            coding_task_count=len(scenario_by_id[reference.scenario_id].coding_tasks),
            code_state_policy=scenario_by_id[reference.scenario_id].code_state_policy,
        )
        for reference in planned.expanded_suite.suite.repository_scenarios
        if reference.scenario_id in selected_ids
    )
    return ExperimentManifest(
        schema_version=1,
        plan=planned.plan,
        resolved_policies=planned.resolved_policies,
        schedule=planned.schedule,
        scenario_content_pins=pins,
        suite_is_subset=planned.expanded_suite.is_subset,
        estimated_max_duration_seconds=planned.estimated_max_duration_seconds,
    )


def write_experiment_manifest(
    manifest: ExperimentManifest,
    destination: Path,
) -> None:
    if type(manifest) is not ExperimentManifest:
        raise TypeError("manifest must be an ExperimentManifest")
    destination.parent.mkdir(parents=True, exist_ok=True)
    encoded = (
        json.dumps(
            _manifest_json(manifest),
            sort_keys=True,
            indent=2,
            ensure_ascii=False,
        )
        + "\n"
    )
    with destination.open("x", encoding="utf-8") as stream:
        stream.write(encoded)
        stream.flush()
        os.fsync(stream.fileno())


def load_experiment_manifest(path: Path) -> ExperimentManifest:
    try:
        raw = _mapping(json.loads(path.read_text(encoding="utf-8")), "manifest")
        if raw.get("schema_version") != 1:
            raise ExperimentManifestWireError("schema_version must be 1")
        plan = _decode_plan(raw.get("plan"))
        policies = _decode_resolved_policies(raw.get("policy_resolution"))
        schedule = _decode_schedule(raw.get("schedule"))
        _require_deterministic_schedule(plan, schedule)
        pins = tuple(
            ScenarioContentPin(
                scenario_id=_string(
                    _mapping(item, "scenario pin").get("scenario_id"),
                    "scenario_id",
                ),
                content_sha256=_sha256(
                    _mapping(item, "scenario pin").get("content_sha256"),
                    "content_sha256",
                ),
                coding_task_count=_positive_integer(
                    _mapping(item, "scenario pin").get("coding_task_count"),
                    "coding_task_count",
                ),
                code_state_policy=_enum(
                    CodeStatePolicy,
                    _mapping(item, "scenario pin").get("code_state_policy"),
                    "code_state_policy",
                ),
            )
            for item in _list(raw.get("scenario_content_pins"), "scenario_content_pins")
        )
        return ExperimentManifest(
            schema_version=1,
            plan=plan,
            resolved_policies=policies,
            schedule=schedule,
            scenario_content_pins=pins,
            suite_is_subset=_boolean(raw.get("suite_is_subset"), "suite_is_subset"),
            estimated_max_duration_seconds=_positive_integer(
                raw.get("estimated_max_duration_seconds"),
                "estimated_max_duration_seconds",
            ),
        )
    except ExperimentManifestWireError:
        raise
    except (TypeError, ValueError) as error:
        raise ExperimentManifestWireError(str(error)) from error


def _require_deterministic_schedule(
    plan: ExperimentPlan,
    schedule: ExperimentSchedule,
) -> None:
    if schedule != build_experiment_schedule(plan):
        raise ExperimentManifestWireError(
            "schedule must exactly match the deterministic schedule compiled from plan and seed"
        )


def _manifest_json(manifest: ExperimentManifest) -> dict[str, Any]:
    plan = manifest.plan
    return {
        "schema_version": 1,
        "plan": {
            "plan_id": plan.plan_id,
            "suite_id": plan.suite_id,
            "suite_version": plan.suite_version,
            "suite_content_sha256": plan.suite_content_sha256,
            "scenario_ids": list(plan.scenario_ids),
            "coding_agent_ids": list(plan.coding_agent_ids),
            "variants": [
                {
                    "variant_id": variant.variant_id,
                    "mechanism_id": variant.mechanism_id,
                    "role": variant.role.value,
                }
                for variant in plan.variants
            ],
            "repetitions": plan.repetitions,
            "scheduling_policy": plan.scheduling_policy.value,
            "randomization_seed": plan.randomization_seed,
            "attempt_policy_override": _optional_attempt_policy_json(plan.attempt_policy_override),
            "phase_deadline_policy_override": _optional_phase_policy_json(
                plan.phase_deadline_policy_override
            ),
            "max_replacement_blocks": plan.max_replacement_blocks,
        },
        "policy_resolution": _resolved_policies_json(manifest.resolved_policies),
        "scenario_content_pins": [
            {
                "scenario_id": pin.scenario_id,
                "content_sha256": pin.content_sha256,
                "coding_task_count": pin.coding_task_count,
                "code_state_policy": pin.code_state_policy.value,
            }
            for pin in manifest.scenario_content_pins
        ],
        "suite_is_subset": manifest.suite_is_subset,
        "schedule": {
            "plan_id": manifest.schedule.plan_id,
            "randomization_seed": manifest.schedule.randomization_seed,
            "comparative": manifest.schedule.comparative,
            "runs": [
                {
                    "run_id": run.run_id,
                    "block_id": run.block_id,
                    "coding_agent_id": run.coding_agent_id,
                    "scenario_id": run.scenario_id,
                    "repetition": run.repetition,
                    "variant_id": run.variant_id,
                    "planned_ordinal": run.planned_ordinal,
                    "planned_block_ordinal": block.planned_block_ordinal,
                }
                for block in manifest.schedule.blocks
                for run in block.runs
            ],
        },
        "estimated_max_duration_seconds": manifest.estimated_max_duration_seconds,
    }


def _decode_plan(value: Any) -> ExperimentPlan:
    raw = _mapping(value, "plan")
    variants = tuple(
        ExperimentVariant(
            variant_id=_string(item.get("variant_id"), "variant_id"),
            mechanism_id=_string(item.get("mechanism_id"), "mechanism_id"),
            role=_enum(VariantRole, item.get("role"), "variant role"),
        )
        for item in (
            _mapping(raw_variant, "variant")
            for raw_variant in _list(raw.get("variants"), "variants")
        )
    )
    suite_hash = raw.get("suite_content_sha256")
    return ExperimentPlan(
        plan_id=_string(raw.get("plan_id"), "plan_id"),
        suite_id=_string(raw.get("suite_id"), "suite_id"),
        suite_version=_string(raw.get("suite_version"), "suite_version"),
        scenario_ids=_string_tuple(raw.get("scenario_ids"), "scenario_ids"),
        coding_agent_ids=_string_tuple(
            raw.get("coding_agent_ids"),
            "coding_agent_ids",
        ),
        variants=variants,
        repetitions=_positive_integer(raw.get("repetitions"), "repetitions"),
        scheduling_policy=_enum(
            SchedulingPolicy,
            raw.get("scheduling_policy"),
            "scheduling_policy",
        ),
        randomization_seed=_non_negative_integer(
            raw.get("randomization_seed"),
            "randomization_seed",
        ),
        attempt_policy_override=_decode_optional_attempt_policy(raw.get("attempt_policy_override")),
        phase_deadline_policy_override=_decode_optional_phase_policy(
            raw.get("phase_deadline_policy_override")
        ),
        max_replacement_blocks=_non_negative_integer(
            raw.get("max_replacement_blocks"),
            "max_replacement_blocks",
        ),
        suite_content_sha256=(
            None if suite_hash is None else _sha256(suite_hash, "suite_content_sha256")
        ),
    )


def _decode_schedule(value: Any) -> ExperimentSchedule:
    raw = _mapping(value, "schedule")
    raw_runs = tuple(
        _mapping(item, "scheduled run") for item in _list(raw.get("runs"), "scheduled runs")
    )
    blocks: list[ComparisonBlock] = []
    for item in raw_runs:
        block_id = _string(item.get("block_id"), "block_id")
        if blocks and blocks[-1].block_id == block_id:
            prior = blocks.pop()
            run = _decode_scheduled_run(item)
            blocks.append(
                ComparisonBlock(
                    block_id=prior.block_id,
                    coding_agent_id=prior.coding_agent_id,
                    scenario_id=prior.scenario_id,
                    repetition=prior.repetition,
                    planned_block_ordinal=prior.planned_block_ordinal,
                    runs=(*prior.runs, run),
                )
            )
            continue
        blocks.append(
            ComparisonBlock(
                block_id=block_id,
                coding_agent_id=_string(
                    item.get("coding_agent_id"),
                    "coding_agent_id",
                ),
                scenario_id=_string(item.get("scenario_id"), "scenario_id"),
                repetition=_positive_integer(item.get("repetition"), "repetition"),
                planned_block_ordinal=_positive_integer(
                    item.get("planned_block_ordinal"),
                    "planned_block_ordinal",
                ),
                runs=(_decode_scheduled_run(item),),
            )
        )
    return ExperimentSchedule(
        plan_id=_string(raw.get("plan_id"), "schedule plan_id"),
        randomization_seed=_non_negative_integer(
            raw.get("randomization_seed"),
            "schedule randomization_seed",
        ),
        comparative=_boolean(raw.get("comparative"), "comparative"),
        blocks=tuple(blocks),
    )


def _decode_scheduled_run(raw: dict[str, Any]) -> ScheduledBenchmarkRun:
    return ScheduledBenchmarkRun(
        run_id=_string(raw.get("run_id"), "run_id"),
        block_id=_string(raw.get("block_id"), "block_id"),
        coding_agent_id=_string(raw.get("coding_agent_id"), "coding_agent_id"),
        scenario_id=_string(raw.get("scenario_id"), "scenario_id"),
        repetition=_positive_integer(raw.get("repetition"), "repetition"),
        variant_id=_string(raw.get("variant_id"), "variant_id"),
        planned_ordinal=_positive_integer(
            raw.get("planned_ordinal"),
            "planned_ordinal",
        ),
    )


def _resolved_policies_json(policies: ResolvedPolicies) -> dict[str, Any]:
    return {
        "attempt_policy": _attempt_policy_json(policies.attempt_policy),
        "phase_deadline_policy": _phase_policy_json(policies.phase_deadline_policy),
        "feedback_policy": policies.feedback_policy.value,
        "suite_attempt_policy": _attempt_policy_json(policies.suite_attempt_policy),
        "suite_phase_deadline_policy": _phase_policy_json(policies.suite_phase_deadline_policy),
        "source": policies.source.value,
        "canonical": policies.canonical,
        "comparative": policies.comparative,
    }


def _decode_resolved_policies(value: Any) -> ResolvedPolicies:
    raw = _mapping(value, "policy_resolution")
    return ResolvedPolicies(
        attempt_policy=_decode_attempt_policy(raw.get("attempt_policy")),
        phase_deadline_policy=_decode_phase_policy(raw.get("phase_deadline_policy")),
        feedback_policy=_enum(
            FeedbackPolicy,
            raw.get("feedback_policy"),
            "feedback_policy",
        ),
        suite_attempt_policy=_decode_attempt_policy(raw.get("suite_attempt_policy")),
        suite_phase_deadline_policy=_decode_phase_policy(raw.get("suite_phase_deadline_policy")),
        source=_enum(PolicySource, raw.get("source"), "policy source"),
        canonical=_boolean(raw.get("canonical"), "canonical"),
        comparative=_boolean(raw.get("comparative"), "comparative"),
    )


def _attempt_policy_json(policy: AttemptPolicy) -> dict[str, int]:
    return {
        "max_attempts_per_coding_task": policy.max_attempts_per_coding_task,
        "agent_phase_timeout_seconds": policy.agent_phase_timeout_seconds,
    }


def _optional_attempt_policy_json(
    policy: AttemptPolicy | None,
) -> dict[str, int] | None:
    return None if policy is None else _attempt_policy_json(policy)


def _decode_attempt_policy(value: Any) -> AttemptPolicy:
    raw = _mapping(value, "AttemptPolicy")
    return AttemptPolicy(
        max_attempts_per_coding_task=_positive_integer(
            raw.get("max_attempts_per_coding_task"),
            "max_attempts_per_coding_task",
        ),
        agent_phase_timeout_seconds=_positive_integer(
            raw.get("agent_phase_timeout_seconds"),
            "agent_phase_timeout_seconds",
        ),
    )


def _decode_optional_attempt_policy(value: Any) -> AttemptPolicy | None:
    return None if value is None else _decode_attempt_policy(value)


_PHASE_FIELDS = (
    "agent_phase_close_timeout_seconds",
    "memory_setup_timeout_seconds",
    "evaluation_invocation_timeout_seconds",
    "evaluation_phase_timeout_seconds",
    "evaluation_overhead_margin_seconds",
    "finalization_timeout_seconds",
    "memory_cleanup_timeout_seconds",
    "environment_close_timeout_seconds",
)


def _phase_policy_json(policy: PhaseDeadlinePolicy) -> dict[str, int]:
    return {field: getattr(policy, field) for field in _PHASE_FIELDS}


def _optional_phase_policy_json(
    policy: PhaseDeadlinePolicy | None,
) -> dict[str, int] | None:
    return None if policy is None else _phase_policy_json(policy)


def _decode_phase_policy(value: Any) -> PhaseDeadlinePolicy:
    raw = _mapping(value, "PhaseDeadlinePolicy")
    return PhaseDeadlinePolicy(
        **{field: _positive_integer(raw.get(field), field) for field in _PHASE_FIELDS}
    )


def _decode_optional_phase_policy(value: Any) -> PhaseDeadlinePolicy | None:
    return None if value is None else _decode_phase_policy(value)


def _mapping(value: Any, name: str) -> dict[str, Any]:
    if not isinstance(value, dict) or any(not isinstance(key, str) for key in value):
        raise ExperimentManifestWireError(f"{name} must be an object")
    return value


def _list(value: Any, name: str) -> list[Any]:
    if not isinstance(value, list):
        raise ExperimentManifestWireError(f"{name} must be a list")
    return value


def _string(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value:
        raise ExperimentManifestWireError(f"{name} must be a non-empty string")
    return value


def _sha256(value: Any, name: str) -> str:
    text = _string(value, name)
    if len(text) != 64 or any(character not in "0123456789abcdef" for character in text):
        raise ExperimentManifestWireError(f"{name} must be a lowercase SHA-256 digest")
    return text


def _string_tuple(value: Any, name: str) -> tuple[str, ...]:
    return tuple(_string(item, name) for item in _list(value, name))


def _positive_integer(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ExperimentManifestWireError(f"{name} must be a positive integer")
    return value


def _non_negative_integer(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ExperimentManifestWireError(f"{name} must be a non-negative integer")
    return value


def _boolean(value: Any, name: str) -> bool:
    if type(value) is not bool:
        raise ExperimentManifestWireError(f"{name} must be a bool")
    return value


def _enum(enum_type: type[Any], value: Any, name: str) -> Any:
    try:
        return enum_type(value)
    except (TypeError, ValueError) as error:
        raise ExperimentManifestWireError(f"{name} is invalid") from error
