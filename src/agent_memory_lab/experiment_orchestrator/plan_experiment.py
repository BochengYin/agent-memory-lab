"""Read-only ExperimentPlan resolution, expansion, scheduling, and time estimate."""

from __future__ import annotations

import hashlib
import hmac
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from agent_memory_lab.benchmark_suite.expansion import expand_benchmark_suite
from agent_memory_lab.benchmark_suite.policy_resolution import resolve_suite_policies
from agent_memory_lab.benchmark_suite.validation import load_benchmark_suite
from agent_memory_lab.manifest_validation import ManifestReader
from agent_memory_lab.models.benchmark import BenchmarkSuite, ExpandedBenchmarkSuite
from agent_memory_lab.models.candidate_evidence import (
    CANDIDATE_EVIDENCE_SEAL_TIMEOUT_SECONDS,
)
from agent_memory_lab.models.experiment import (
    ExperimentPlan,
    ExperimentSchedule,
    ExperimentVariant,
    SchedulingPolicy,
    VariantRole,
)
from agent_memory_lab.models.policies import (
    AttemptPolicy,
    PhaseDeadlinePolicy,
    ResolvedPolicies,
)
from agent_memory_lab.scheduler.balanced import build_experiment_schedule


class ExperimentPlanValidationError(ValueError):
    """An ExperimentPlan cannot be reproduced against its pinned suite."""


MANIFEST = ManifestReader(ExperimentPlanValidationError)


@dataclass(frozen=True)
class PlannedExperiment:
    plan: ExperimentPlan
    expanded_suite: ExpandedBenchmarkSuite
    resolved_policies: ResolvedPolicies
    schedule: ExperimentSchedule
    estimated_max_duration_seconds: int

    @property
    def resolved_run_count(self) -> int:
        return len(self.schedule.runs)


def load_experiment_plan_manifest(
    plan_manifest_path: Path,
    suite_manifest_path: Path,
) -> tuple[ExperimentPlan, BenchmarkSuite]:
    manifest = MANIFEST.load_mapping(plan_manifest_path)
    MANIFEST.required_schema_version(manifest)
    suite = load_benchmark_suite(suite_manifest_path)
    if type(suite) is not BenchmarkSuite:
        raise ExperimentPlanValidationError(
            "schema-2 learning suites require the learning protocol manifest planner"
        )
    suite_id = MANIFEST.required_identifier(manifest, "suite_id")
    suite_version = MANIFEST.required_string(manifest, "suite_version")
    if suite_id != suite.suite_id or suite_version != suite.version:
        raise ExperimentPlanValidationError(
            "ExperimentPlan suite id/version does not match the resolved BenchmarkSuite"
        )
    expected_suite_hash = MANIFEST.required_sha256(manifest, "suite_content_sha256")
    observed_suite_hash = hashlib.sha256(suite_manifest_path.read_bytes()).hexdigest()
    if not hmac.compare_digest(expected_suite_hash, observed_suite_hash):
        raise ExperimentPlanValidationError(
            "ExperimentPlan suite content hash does not match the resolved BenchmarkSuite"
        )

    scenario_ids = _identifier_tuple(manifest, "scenario_ids")
    suite_scenario_ids = {reference.scenario_id for reference in suite.repository_scenarios}
    unknown_scenarios = set(scenario_ids) - suite_scenario_ids
    if unknown_scenarios:
        raise ExperimentPlanValidationError(
            "selected scenarios are not suite members: " + ", ".join(sorted(unknown_scenarios))
        )
    coding_agent_ids = _identifier_tuple(manifest, "coding_agent_ids")
    variants = _load_variants(manifest)
    scheduling_policy = MANIFEST.enum_value(
        SchedulingPolicy,
        MANIFEST.required_string(manifest, "scheduling_policy"),
        "scheduling_policy",
    )
    attempt_override = _load_attempt_policy_override(manifest)
    phase_override = _load_phase_deadline_policy_override(manifest)
    try:
        plan = ExperimentPlan(
            plan_id=MANIFEST.required_identifier(manifest, "plan_id"),
            suite_id=suite_id,
            suite_version=suite_version,
            scenario_ids=scenario_ids,
            coding_agent_ids=coding_agent_ids,
            variants=variants,
            repetitions=MANIFEST.required_positive_int(manifest, "repetitions"),
            scheduling_policy=scheduling_policy,
            randomization_seed=_non_negative_int(manifest, "randomization_seed"),
            attempt_policy_override=attempt_override,
            phase_deadline_policy_override=phase_override,
            max_replacement_blocks=_optional_non_negative_int(
                manifest,
                "max_replacement_blocks",
            ),
            suite_content_sha256=expected_suite_hash,
        )
    except ValueError as error:
        raise ExperimentPlanValidationError(str(error)) from error
    return plan, suite


def plan_experiment(
    *,
    plan_manifest_path: Path,
    suite_manifest_path: Path,
    scenario_store: Path,
) -> PlannedExperiment:
    plan, suite = load_experiment_plan_manifest(
        plan_manifest_path,
        suite_manifest_path,
    )
    expanded_suite = expand_benchmark_suite(
        suite_manifest_path,
        scenario_store,
        selected_scenario_ids=plan.scenario_ids,
    )
    if expanded_suite.suite != suite:
        raise ExperimentPlanValidationError(
            "BenchmarkSuite changed while the ExperimentPlan was being resolved"
        )
    resolved_policies = resolve_suite_policies(
        suite,
        attempt_policy_override=plan.attempt_policy_override,
        phase_deadline_policy_override=plan.phase_deadline_policy_override,
    )
    for scenario in expanded_suite.repository_scenarios:
        maximum_invocations = max(
            scenario.evaluation_invocation_plan_for_task(task.position).required_invocation_count
            for task in scenario.coding_tasks
        )
        try:
            resolved_policies.phase_deadline_policy.validate_sequential_evaluation(
                maximum_invocations
            )
        except ValueError as error:
            raise ExperimentPlanValidationError(
                f"scenario {scenario.scenario_id} is not bounded by the resolved override: {error}"
            ) from error
    schedule = build_experiment_schedule(plan)
    return PlannedExperiment(
        plan=plan,
        expanded_suite=expanded_suite,
        resolved_policies=resolved_policies,
        schedule=schedule,
        estimated_max_duration_seconds=_estimate_max_duration_seconds(
            expanded_suite,
            schedule,
            resolved_policies,
        ),
    )


def _load_variants(manifest: dict[str, Any]) -> tuple[ExperimentVariant, ...]:
    raw_variants = MANIFEST.required_list(manifest, "variants")
    if not raw_variants:
        raise ExperimentPlanValidationError("variants must not be empty")
    variants = []
    for index, value in enumerate(raw_variants):
        raw = MANIFEST.mapping(value, f"variants[{index}]")
        role = MANIFEST.enum_value(
            VariantRole,
            MANIFEST.required_string(raw, "role"),
            f"variants[{index}].role",
        )
        try:
            variants.append(
                ExperimentVariant(
                    variant_id=MANIFEST.required_identifier(raw, "variant_id"),
                    mechanism_id=MANIFEST.required_string(raw, "mechanism_id"),
                    role=role,
                )
            )
        except ValueError as error:
            raise ExperimentPlanValidationError(str(error)) from error
    return tuple(variants)


def _load_attempt_policy_override(
    manifest: dict[str, Any],
) -> AttemptPolicy | None:
    value = manifest.get("attempt_policy_override")
    if value is None:
        return None
    raw = MANIFEST.mapping(value, "attempt_policy_override")
    return AttemptPolicy(
        max_attempts_per_coding_task=MANIFEST.required_positive_int(
            raw,
            "max_attempts_per_coding_task",
        ),
        agent_phase_timeout_seconds=MANIFEST.required_positive_int(
            raw,
            "agent_phase_timeout_seconds",
        ),
    )


def _load_phase_deadline_policy_override(
    manifest: dict[str, Any],
) -> PhaseDeadlinePolicy | None:
    value = manifest.get("phase_deadline_policy_override")
    if value is None:
        return None
    raw = MANIFEST.mapping(value, "phase_deadline_policy_override")
    return PhaseDeadlinePolicy(
        agent_phase_close_timeout_seconds=MANIFEST.required_positive_int(
            raw, "agent_phase_close_timeout_seconds"
        ),
        memory_setup_timeout_seconds=MANIFEST.required_positive_int(
            raw, "memory_setup_timeout_seconds"
        ),
        evaluation_invocation_timeout_seconds=MANIFEST.required_positive_int(
            raw, "evaluation_invocation_timeout_seconds"
        ),
        evaluation_phase_timeout_seconds=MANIFEST.required_positive_int(
            raw, "evaluation_phase_timeout_seconds"
        ),
        evaluation_overhead_margin_seconds=MANIFEST.required_positive_int(
            raw, "evaluation_overhead_margin_seconds"
        ),
        finalization_timeout_seconds=MANIFEST.required_positive_int(
            raw, "finalization_timeout_seconds"
        ),
        memory_cleanup_timeout_seconds=MANIFEST.required_positive_int(
            raw, "memory_cleanup_timeout_seconds"
        ),
        environment_close_timeout_seconds=MANIFEST.required_positive_int(
            raw, "environment_close_timeout_seconds"
        ),
    )


def _identifier_tuple(manifest: dict[str, Any], key: str) -> tuple[str, ...]:
    raw_values = MANIFEST.required_list(manifest, key)
    if not raw_values:
        raise ExperimentPlanValidationError(f"{key} must not be empty")
    holder_key = "value"
    values = tuple(
        MANIFEST.required_identifier({holder_key: value}, holder_key) for value in raw_values
    )
    if len(values) != len(set(values)):
        raise ExperimentPlanValidationError(f"{key} must be unique")
    return values


def _non_negative_int(manifest: dict[str, Any], key: str) -> int:
    value = manifest.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ExperimentPlanValidationError(f"{key} must be a non-negative integer")
    return value


def _optional_non_negative_int(manifest: dict[str, Any], key: str) -> int:
    if key not in manifest:
        return 0
    return _non_negative_int(manifest, key)


def _estimate_max_duration_seconds(
    expanded_suite: ExpandedBenchmarkSuite,
    schedule: ExperimentSchedule,
    policies: ResolvedPolicies,
) -> int:
    attempt = policies.attempt_policy
    phase = policies.phase_deadline_policy
    one_task_seconds = (
        phase.memory_setup_timeout_seconds
        + 2 * phase.evaluation_phase_timeout_seconds
        + attempt.max_attempts_per_coding_task
        * (
            attempt.agent_phase_timeout_seconds
            + phase.agent_phase_close_timeout_seconds
            + CANDIDATE_EVIDENCE_SEAL_TIMEOUT_SECONDS
            + phase.evaluation_phase_timeout_seconds
        )
        + phase.finalization_timeout_seconds
        + phase.memory_cleanup_timeout_seconds
        + phase.environment_close_timeout_seconds
    )
    task_counts = {
        scenario.scenario_id: len(scenario.coding_tasks)
        for scenario in expanded_suite.repository_scenarios
    }
    return sum(one_task_seconds * task_counts[run.scenario_id] for run in schedule.runs)
