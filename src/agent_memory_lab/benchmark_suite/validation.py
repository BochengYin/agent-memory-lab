"""Load a BenchmarkSuite manifest into immutable typed models."""

from __future__ import annotations

from pathlib import Path

from agent_memory_lab.manifest_validation import ManifestReader
from agent_memory_lab.models.benchmark import BenchmarkSuite, RepositoryScenarioReference
from agent_memory_lab.models.feedback import FeedbackPolicy
from agent_memory_lab.models.policies import AttemptPolicy, PhaseDeadlinePolicy


class BenchmarkSuiteValidationError(ValueError):
    """A BenchmarkSuite manifest is incomplete or internally inconsistent."""


MANIFEST = ManifestReader(BenchmarkSuiteValidationError)
MAX_CANONICAL_AGENT_PHASE_TIMEOUT_SECONDS = 7200


def load_benchmark_suite(manifest_path: Path) -> BenchmarkSuite:
    manifest = MANIFEST.load_mapping(manifest_path)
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
