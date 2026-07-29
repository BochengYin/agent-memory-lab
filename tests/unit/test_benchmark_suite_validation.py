from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from agent_memory_lab.benchmark_suite.policy_resolution import resolve_suite_policies
from agent_memory_lab.benchmark_suite.validation import (
    BenchmarkSuiteValidationError,
    load_benchmark_suite,
)
from agent_memory_lab.models.feedback import FeedbackPolicy
from agent_memory_lab.models.policies import AttemptPolicy, PolicySource


def write_suite_manifest(path: Path) -> Path:
    manifest = {
        "schema_version": 1,
        "benchmark_id": "coding_agent_memory_continuity",
        "suite_id": "core-v1",
        "version": "1.0.0",
        "scoring_protocol_id": "ordered-progress-v1",
        "feedback_policy": "sanitized_failure_feedback",
        "attempt_policy": {
            "max_attempts_per_coding_task": 10,
            "agent_phase_timeout_seconds": 7200,
        },
        "phase_deadline_policy": {
            "agent_phase_close_timeout_seconds": 120,
            "memory_setup_timeout_seconds": 600,
            "evaluation_invocation_timeout_seconds": 300,
            "evaluation_phase_timeout_seconds": 700,
            "evaluation_overhead_margin_seconds": 100,
            "finalization_timeout_seconds": 120,
            "memory_cleanup_timeout_seconds": 120,
            "environment_close_timeout_seconds": 60,
        },
        "repository_scenarios": [
            {
                "scenario_id": "minimal-sequence",
                "content_sha256": "a" * 64,
            }
        ],
    }
    path.write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")
    return path


def test_benchmark_suite_owns_scenario_hashes_and_canonical_policies(tmp_path: Path) -> None:
    suite = load_benchmark_suite(write_suite_manifest(tmp_path / "suite.yaml"))

    assert suite.suite_id == "core-v1"
    assert suite.repository_scenarios[0].scenario_id == "minimal-sequence"
    assert suite.repository_scenarios[0].content_sha256 == "a" * 64
    assert suite.attempt_policy.max_attempts_per_coding_task == 10
    assert suite.attempt_policy.agent_phase_timeout_seconds == 7200
    assert suite.phase_deadline_policy.agent_phase_close_timeout_seconds == 120
    assert suite.feedback_policy is FeedbackPolicy.SANITIZED_FAILURE_FEEDBACK


def test_benchmark_suite_rejects_non_canonical_feedback_policy(tmp_path: Path) -> None:
    manifest_path = write_suite_manifest(tmp_path / "suite.yaml")
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    manifest["feedback_policy"] = "run_specific_private_details"
    manifest_path.write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")

    with pytest.raises(BenchmarkSuiteValidationError, match="feedback_policy must be one of"):
        load_benchmark_suite(manifest_path)


def test_benchmark_suite_rejects_timeout_above_production_gateway_limit(
    tmp_path: Path,
) -> None:
    manifest_path = write_suite_manifest(tmp_path / "suite.yaml")
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    manifest["attempt_policy"]["agent_phase_timeout_seconds"] = 7201
    manifest_path.write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")

    with pytest.raises(
        BenchmarkSuiteValidationError,
        match="agent_phase_timeout_seconds must be from 1 through 7200",
    ):
        load_benchmark_suite(manifest_path)


def test_policy_resolution_marks_every_explicit_override_non_comparative(tmp_path: Path) -> None:
    suite = load_benchmark_suite(write_suite_manifest(tmp_path / "suite.yaml"))

    canonical = resolve_suite_policies(suite)
    overridden = resolve_suite_policies(
        suite, attempt_policy_override=AttemptPolicy(agent_phase_timeout_seconds=1)
    )

    assert canonical.source is PolicySource.SUITE_CANONICAL
    assert canonical.canonical is True
    assert canonical.comparative is True
    assert canonical.attempt_policy == suite.attempt_policy
    assert overridden.source is PolicySource.EXPLICIT_OVERRIDE
    assert overridden.canonical is False
    assert overridden.comparative is False
    assert overridden.attempt_policy.agent_phase_timeout_seconds == 1
    assert overridden.suite_attempt_policy == suite.attempt_policy
    assert canonical.feedback_policy is FeedbackPolicy.SANITIZED_FAILURE_FEEDBACK
    assert overridden.feedback_policy is suite.feedback_policy
