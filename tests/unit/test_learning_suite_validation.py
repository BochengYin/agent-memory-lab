from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

from agent_memory_lab.benchmark_suite.policy_resolution import (
    resolve_learning_suite_policies,
    resolve_suite_policies,
)
from agent_memory_lab.benchmark_suite.validation import (
    BenchmarkSuiteValidationError,
    load_benchmark_suite,
)
from agent_memory_lab.experiment_orchestrator.plan_experiment import (
    ExperimentPlanValidationError,
    load_experiment_plan_manifest,
)
from agent_memory_lab.models.benchmark import BenchmarkSuite, LearningBenchmarkSuite
from agent_memory_lab.models.learning_protocol import (
    LearningFeedbackPolicy,
    LearningPhaseEffort,
)
from agent_memory_lab.models.policies import PolicySource

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
LEARNING_V1_SUITE = (
    REPOSITORY_ROOT
    / "benchmarks"
    / "coding_agent_memory_continuity"
    / "suites"
    / "learning-v1"
    / "suite.yaml"
)


def write_learning_manifest(
    tmp_path: Path,
    mutate: Callable[[dict[str, Any]], None],
) -> Path:
    manifest = yaml.safe_load(LEARNING_V1_SUITE.read_text(encoding="utf-8"))
    mutate(manifest)
    destination = tmp_path / "suite.yaml"
    destination.write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")
    return destination


def test_repo_owned_learning_v1_suite_loads_its_canonical_learning_policy() -> None:
    suite = load_benchmark_suite(LEARNING_V1_SUITE)

    assert type(suite) is LearningBenchmarkSuite
    assert suite.schema_version == 2
    assert suite.suite_id == "learning-v1"
    assert suite.scoring_protocol_id == "evaluation-driven-learning-v1"
    assert tuple(reference.scenario_id for reference in suite.repository_scenarios) == (
        "swe-context-django-16",
        "swe-context-sympy-10",
        "swe-context-sphinx-16",
        "featurebench-pandas-large-3",
    )
    assert tuple(
        (reference.scenario_id, reference.content_sha256)
        for reference in suite.repository_scenarios
    ) == (
        (
            "swe-context-django-16",
            "62024becf55257a5eb13a4195ff55e02c8d0cbd96d9fa084ca4e09f2f5fdced4",
        ),
        (
            "swe-context-sympy-10",
            "90cbd60582a7b85d2b789ed7192ec3a5db895e87b7df44f9ea97b9095c22da93",
        ),
        (
            "swe-context-sphinx-16",
            "f945968aa131644f935bc56bec23c2ad10dc2d9fef726ae18f9859fb6f414418",
        ),
        (
            "featurebench-pandas-large-3",
            "6bd80bcc05f0012581222275d7c66a58869dabfbb75add603e1ee3a127fc0a31",
        ),
    )

    policy = suite.learning_policy
    assert policy.max_diagnostic_attempts_per_coding_task == 3
    assert policy.diagnostic.effort is LearningPhaseEffort.MEDIUM
    assert policy.diagnostic.absolute_timeout_seconds == 1800
    assert policy.diagnostic.no_progress_timeout_seconds == 600
    assert policy.capture.effort is LearningPhaseEffort.LOW
    assert policy.capture.absolute_timeout_seconds == 90
    assert policy.capture.no_progress_timeout_seconds is None
    assert policy.unchanged_candidate_limit == 2
    assert policy.ordinary_unsolved_continues is True
    assert (
        policy.feedback_policy
        is LearningFeedbackPolicy.STRUCTURED_TARGET_AND_REGRESSION
    )
    assert suite.phase_deadline_policy.evaluation_invocation_timeout_seconds == 1800
    assert suite.phase_deadline_policy.evaluation_phase_timeout_seconds == 3780
    assert suite.phase_deadline_policy.evaluation_overhead_margin_seconds == 180

    resolved = resolve_learning_suite_policies(suite)
    assert resolved.learning_policy == policy
    assert resolved.suite_learning_policy == policy
    assert resolved.source is PolicySource.SUITE_CANONICAL
    assert resolved.canonical is True
    assert resolved.comparative is True


def test_schema_2_requires_an_exact_integer_version(tmp_path: Path) -> None:
    manifest_path = write_learning_manifest(
        tmp_path,
        lambda manifest: manifest.__setitem__("schema_version", 2.0),
    )

    with pytest.raises(BenchmarkSuiteValidationError, match="schema_version"):
        load_benchmark_suite(manifest_path)


def test_legacy_policy_resolution_rejects_a_learning_suite_explicitly() -> None:
    suite = load_benchmark_suite(LEARNING_V1_SUITE)

    with pytest.raises(TypeError, match="schema-1 BenchmarkSuite"):
        resolve_suite_policies(suite)  # type: ignore[arg-type]


def test_learning_suite_cannot_enter_the_legacy_experiment_planner(
    tmp_path: Path,
) -> None:
    plan_path = tmp_path / "plan.yaml"
    plan_path.write_text("schema_version: 1\n", encoding="utf-8")

    with pytest.raises(
        ExperimentPlanValidationError,
        match="learning protocol manifest planner",
    ):
        load_experiment_plan_manifest(plan_path, LEARNING_V1_SUITE)


@pytest.mark.parametrize(
    "mutate",
    (
        lambda manifest: manifest.__setitem__("unexpected", True),
        lambda manifest: manifest["learning_policy"]["diagnostic"].__setitem__(
            "unexpected",
            True,
        ),
        lambda manifest: manifest["repository_scenarios"][0].__setitem__(
            "unexpected",
            True,
        ),
    ),
    ids=("top-level", "phase", "scenario-reference"),
)
def test_schema_2_rejects_unknown_fields_at_every_public_boundary(
    tmp_path: Path,
    mutate: Callable[[dict[str, Any]], None],
) -> None:
    manifest_path = write_learning_manifest(tmp_path, mutate)

    with pytest.raises(BenchmarkSuiteValidationError, match="fields must match exactly"):
        load_benchmark_suite(manifest_path)


@pytest.mark.parametrize(
    "mutate",
    (
        lambda manifest: manifest["learning_policy"].__setitem__(
            "max_diagnostic_attempts_per_coding_task",
            4,
        ),
        lambda manifest: manifest["learning_policy"]["diagnostic"].__setitem__(
            "effort",
            "low",
        ),
        lambda manifest: manifest["learning_policy"]["diagnostic"].__setitem__(
            "absolute_timeout_seconds",
            1201,
        ),
        lambda manifest: manifest["learning_policy"]["diagnostic"].__setitem__(
            "no_progress_timeout_seconds",
            599,
        ),
        lambda manifest: manifest["learning_policy"]["capture"].__setitem__(
            "effort",
            "medium",
        ),
        lambda manifest: manifest["learning_policy"]["capture"].__setitem__(
            "absolute_timeout_seconds",
            91,
        ),
        lambda manifest: manifest["learning_policy"].__setitem__(
            "unchanged_candidate_limit",
            3,
        ),
        lambda manifest: manifest["learning_policy"].__setitem__(
            "ordinary_unsolved_continues",
            False,
        ),
    ),
    ids=(
        "diagnostic-attempts",
        "diagnostic-effort",
        "diagnostic-absolute",
        "diagnostic-no-progress",
        "capture-effort",
        "capture-absolute",
        "unchanged-candidate-limit",
        "ordinary-unsolved",
    ),
)
def test_learning_v1_rejects_canonical_policy_drift(
    tmp_path: Path,
    mutate: Callable[[dict[str, Any]], None],
) -> None:
    manifest_path = write_learning_manifest(tmp_path, mutate)

    with pytest.raises(BenchmarkSuiteValidationError, match="must exactly match"):
        load_benchmark_suite(manifest_path)


def test_capture_no_progress_deadline_must_be_explicitly_null(tmp_path: Path) -> None:
    manifest_path = write_learning_manifest(
        tmp_path,
        lambda manifest: manifest["learning_policy"]["capture"].__setitem__(
            "no_progress_timeout_seconds",
            30,
        ),
    )

    with pytest.raises(BenchmarkSuiteValidationError, match="must be null"):
        load_benchmark_suite(manifest_path)


def test_schema_1_suite_still_loads_the_legacy_model() -> None:
    long_v1 = LEARNING_V1_SUITE.parent.parent / "long-v1" / "suite.yaml"

    suite = load_benchmark_suite(long_v1)

    assert type(suite) is BenchmarkSuite
    assert suite.schema_version == 1
    assert suite.suite_id == "long-v1"
    assert suite.attempt_policy.max_attempts_per_coding_task == 5
    assert suite.attempt_policy.agent_phase_timeout_seconds == 7200
