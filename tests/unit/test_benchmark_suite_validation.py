from __future__ import annotations

from pathlib import Path

import yaml

from agent_memory_lab.benchmark_suite.policy_resolution import resolve_suite_policies
from agent_memory_lab.benchmark_suite.validation import load_benchmark_suite
from agent_memory_lab.models.policies import AttemptPolicy, PolicySource


def write_suite_manifest(path: Path) -> Path:
    manifest = {
        "schema_version": 1,
        "benchmark_id": "coding_agent_memory_continuity",
        "suite_id": "core-v1",
        "version": "1.0.0",
        "scoring_protocol_id": "ordered-progress-v1",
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
