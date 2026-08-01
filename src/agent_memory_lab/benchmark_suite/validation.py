"""Load a BenchmarkSuite manifest into immutable typed models."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from agent_memory_lab.manifest_validation import ManifestReader
from agent_memory_lab.models.benchmark import (
    BenchmarkSuite,
    BenchmarkSuiteDefinition,
    LearningBenchmarkSuite,
    RepositoryScenarioReference,
)
from agent_memory_lab.models.feedback import FeedbackPolicy
from agent_memory_lab.models.learning_protocol import (
    CANONICAL_LEARNING_V1_POLICY,
    LearningEvaluationPolicy,
    LearningFeedbackPolicy,
    LearningPhaseEffort,
    LearningPhasePolicy,
)
from agent_memory_lab.models.policies import AttemptPolicy, PhaseDeadlinePolicy


class BenchmarkSuiteValidationError(ValueError):
    """A BenchmarkSuite manifest is incomplete or internally inconsistent."""


MANIFEST = ManifestReader(BenchmarkSuiteValidationError)
MAX_CANONICAL_AGENT_PHASE_TIMEOUT_SECONDS = 7200


def load_benchmark_suite(manifest_path: Path) -> BenchmarkSuiteDefinition:
    if not manifest_path.is_file():
        raise BenchmarkSuiteValidationError(f"missing manifest: {manifest_path}")
    return decode_benchmark_suite(
        manifest_path.read_bytes(),
        name=str(manifest_path),
    )


def decode_benchmark_suite(
    encoded: bytes,
    *,
    name: str = "BenchmarkSuite bytes",
) -> BenchmarkSuiteDefinition:
    """Decode one exact byte snapshot so callers can bind the parsed suite."""

    manifest = MANIFEST.load_mapping_bytes(encoded, name=name)
    if manifest.get("schema_version") == 2:
        MANIFEST.required_positive_int(manifest, "schema_version")
        return _load_learning_benchmark_suite(manifest)
    return _load_schema_1_benchmark_suite(manifest)


def _load_schema_1_benchmark_suite(manifest: dict[str, Any]) -> BenchmarkSuite:
    attempt = MANIFEST.required_mapping(manifest, "attempt_policy")
    phase = MANIFEST.required_mapping(manifest, "phase_deadline_policy")
    try:
        feedback_policy = FeedbackPolicy(MANIFEST.required_string(manifest, "feedback_policy"))
        agent_phase_timeout_seconds = MANIFEST.required_positive_int(
            attempt, "agent_phase_timeout_seconds"
        )
        if agent_phase_timeout_seconds > MAX_CANONICAL_AGENT_PHASE_TIMEOUT_SECONDS:
            raise ValueError(
                "agent_phase_timeout_seconds must be from 1 through "
                f"{MAX_CANONICAL_AGENT_PHASE_TIMEOUT_SECONDS}"
            )
        attempt_policy = AttemptPolicy(
            max_attempts_per_coding_task=MANIFEST.required_positive_int(
                attempt, "max_attempts_per_coding_task"
            ),
            agent_phase_timeout_seconds=agent_phase_timeout_seconds,
        )
        phase_deadline_policy = PhaseDeadlinePolicy(
            agent_phase_close_timeout_seconds=MANIFEST.required_positive_int(
                phase, "agent_phase_close_timeout_seconds"
            ),
            memory_setup_timeout_seconds=MANIFEST.required_positive_int(
                phase, "memory_setup_timeout_seconds"
            ),
            evaluation_invocation_timeout_seconds=MANIFEST.required_positive_int(
                phase, "evaluation_invocation_timeout_seconds"
            ),
            evaluation_phase_timeout_seconds=MANIFEST.required_positive_int(
                phase, "evaluation_phase_timeout_seconds"
            ),
            evaluation_overhead_margin_seconds=MANIFEST.required_positive_int(
                phase, "evaluation_overhead_margin_seconds"
            ),
            finalization_timeout_seconds=MANIFEST.required_positive_int(
                phase, "finalization_timeout_seconds"
            ),
            memory_cleanup_timeout_seconds=MANIFEST.required_positive_int(
                phase, "memory_cleanup_timeout_seconds"
            ),
            environment_close_timeout_seconds=MANIFEST.required_positive_int(
                phase, "environment_close_timeout_seconds"
            ),
        )
    except ValueError as error:
        if "is not a valid FeedbackPolicy" in str(error):
            allowed = ", ".join(policy.value for policy in FeedbackPolicy)
            raise BenchmarkSuiteValidationError(
                f"feedback_policy must be one of: {allowed}"
            ) from error
        raise BenchmarkSuiteValidationError(str(error)) from error

    raw_scenarios = MANIFEST.required_list(manifest, "repository_scenarios")
    if not raw_scenarios:
        raise BenchmarkSuiteValidationError("repository_scenarios must not be empty")
    references: list[RepositoryScenarioReference] = []
    seen_ids: set[str] = set()
    for index, raw_reference in enumerate(raw_scenarios):
        reference = MANIFEST.mapping(raw_reference, f"repository_scenarios[{index}]")
        scenario_id = MANIFEST.required_identifier(reference, "scenario_id")
        if scenario_id in seen_ids:
            raise BenchmarkSuiteValidationError(f"duplicate scenario_id: {scenario_id}")
        seen_ids.add(scenario_id)
        references.append(
            RepositoryScenarioReference(
                scenario_id=scenario_id,
                content_sha256=MANIFEST.required_sha256(reference, "content_sha256"),
            )
        )

    return BenchmarkSuite(
        schema_version=MANIFEST.required_schema_version(manifest),
        benchmark_id=MANIFEST.required_identifier(manifest, "benchmark_id"),
        suite_id=MANIFEST.required_identifier(manifest, "suite_id"),
        version=MANIFEST.required_string(manifest, "version"),
        scoring_protocol_id=MANIFEST.required_identifier(manifest, "scoring_protocol_id"),
        feedback_policy=feedback_policy,
        repository_scenarios=tuple(references),
        attempt_policy=attempt_policy,
        phase_deadline_policy=phase_deadline_policy,
    )


def _load_learning_benchmark_suite(manifest: dict[str, Any]) -> LearningBenchmarkSuite:
    _require_exact_fields(
        manifest,
        {
            "schema_version",
            "benchmark_id",
            "suite_id",
            "version",
            "scoring_protocol_id",
            "learning_policy",
            "phase_deadline_policy",
            "repository_scenarios",
        },
        "schema-2 BenchmarkSuite",
    )
    raw_policy = MANIFEST.required_mapping(manifest, "learning_policy")
    _require_exact_fields(
        raw_policy,
        {
            "max_diagnostic_attempts_per_coding_task",
            "diagnostic",
            "capture",
            "unchanged_candidate_limit",
            "ordinary_unsolved_continues",
            "feedback_policy",
        },
        "learning_policy",
    )
    raw_phase_deadlines = MANIFEST.required_mapping(manifest, "phase_deadline_policy")
    _require_exact_fields(
        raw_phase_deadlines,
        {
            "agent_phase_close_timeout_seconds",
            "memory_setup_timeout_seconds",
            "evaluation_invocation_timeout_seconds",
            "evaluation_phase_timeout_seconds",
            "evaluation_overhead_margin_seconds",
            "finalization_timeout_seconds",
            "memory_cleanup_timeout_seconds",
            "environment_close_timeout_seconds",
        },
        "phase_deadline_policy",
    )
    try:
        learning_policy = LearningEvaluationPolicy(
            max_diagnostic_attempts_per_coding_task=MANIFEST.required_positive_int(
                raw_policy,
                "max_diagnostic_attempts_per_coding_task",
            ),
            diagnostic=_load_learning_phase(raw_policy, "diagnostic"),
            capture=_load_learning_phase(raw_policy, "capture"),
            unchanged_candidate_limit=MANIFEST.required_positive_int(
                raw_policy,
                "unchanged_candidate_limit",
            ),
            ordinary_unsolved_continues=_required_bool(
                raw_policy,
                "ordinary_unsolved_continues",
            ),
            feedback_policy=LearningFeedbackPolicy(
                MANIFEST.required_string(raw_policy, "feedback_policy")
            ),
        )
        phase_deadline_policy = PhaseDeadlinePolicy(
            agent_phase_close_timeout_seconds=MANIFEST.required_positive_int(
                raw_phase_deadlines,
                "agent_phase_close_timeout_seconds",
            ),
            memory_setup_timeout_seconds=MANIFEST.required_positive_int(
                raw_phase_deadlines,
                "memory_setup_timeout_seconds",
            ),
            evaluation_invocation_timeout_seconds=MANIFEST.required_positive_int(
                raw_phase_deadlines,
                "evaluation_invocation_timeout_seconds",
            ),
            evaluation_phase_timeout_seconds=MANIFEST.required_positive_int(
                raw_phase_deadlines,
                "evaluation_phase_timeout_seconds",
            ),
            evaluation_overhead_margin_seconds=MANIFEST.required_positive_int(
                raw_phase_deadlines,
                "evaluation_overhead_margin_seconds",
            ),
            finalization_timeout_seconds=MANIFEST.required_positive_int(
                raw_phase_deadlines,
                "finalization_timeout_seconds",
            ),
            memory_cleanup_timeout_seconds=MANIFEST.required_positive_int(
                raw_phase_deadlines,
                "memory_cleanup_timeout_seconds",
            ),
            environment_close_timeout_seconds=MANIFEST.required_positive_int(
                raw_phase_deadlines,
                "environment_close_timeout_seconds",
            ),
        )
    except ValueError as error:
        raise BenchmarkSuiteValidationError(str(error)) from error
    if learning_policy != CANONICAL_LEARNING_V1_POLICY:
        raise BenchmarkSuiteValidationError(
            "learning_policy must exactly match evaluation-driven-learning-v1"
        )

    raw_scenarios = MANIFEST.required_list(manifest, "repository_scenarios")
    if not raw_scenarios:
        raise BenchmarkSuiteValidationError("repository_scenarios must not be empty")
    references: list[RepositoryScenarioReference] = []
    seen_ids: set[str] = set()
    for index, raw_reference in enumerate(raw_scenarios):
        reference = MANIFEST.mapping(raw_reference, f"repository_scenarios[{index}]")
        _require_exact_fields(
            reference,
            {"scenario_id", "content_sha256"},
            f"repository_scenarios[{index}]",
        )
        scenario_id = MANIFEST.required_identifier(reference, "scenario_id")
        if scenario_id in seen_ids:
            raise BenchmarkSuiteValidationError(f"duplicate scenario_id: {scenario_id}")
        seen_ids.add(scenario_id)
        references.append(
            RepositoryScenarioReference(
                scenario_id=scenario_id,
                content_sha256=MANIFEST.required_sha256(reference, "content_sha256"),
            )
        )

    return LearningBenchmarkSuite(
        schema_version=2,
        benchmark_id=MANIFEST.required_identifier(manifest, "benchmark_id"),
        suite_id=MANIFEST.required_identifier(manifest, "suite_id"),
        version=MANIFEST.required_string(manifest, "version"),
        scoring_protocol_id=MANIFEST.required_identifier(manifest, "scoring_protocol_id"),
        repository_scenarios=tuple(references),
        learning_policy=learning_policy,
        phase_deadline_policy=phase_deadline_policy,
    )


def _load_learning_phase(
    policy: dict[str, Any],
    name: str,
) -> LearningPhasePolicy:
    raw = MANIFEST.required_mapping(policy, name)
    _require_exact_fields(
        raw,
        {
            "effort",
            "absolute_timeout_seconds",
            "no_progress_timeout_seconds",
        },
        name,
    )
    no_progress = raw["no_progress_timeout_seconds"]
    if no_progress is not None:
        no_progress = MANIFEST.required_positive_int(raw, "no_progress_timeout_seconds")
    return LearningPhasePolicy(
        effort=LearningPhaseEffort(MANIFEST.required_string(raw, "effort")),
        absolute_timeout_seconds=MANIFEST.required_positive_int(
            raw,
            "absolute_timeout_seconds",
        ),
        no_progress_timeout_seconds=no_progress,
    )


def _required_bool(mapping: dict[str, Any], key: str) -> bool:
    value = mapping.get(key)
    if type(value) is not bool:
        raise BenchmarkSuiteValidationError(f"{key} must be a bool")
    return value


def _require_exact_fields(
    mapping: dict[str, Any],
    expected: set[str],
    label: str,
) -> None:
    actual = set(mapping)
    if actual != expected:
        missing = tuple(sorted(expected - actual))
        unexpected = tuple(sorted(actual - expected))
        raise BenchmarkSuiteValidationError(
            f"{label} fields must match exactly; missing={missing}, unexpected={unexpected}"
        )
