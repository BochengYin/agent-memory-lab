from dataclasses import replace
from pathlib import Path

import pytest

from agent_memory_lab.benchmark_suite.validation import load_benchmark_suite
from agent_memory_lab.experiment_orchestrator.learning_manifest import (
    LearningScheduleScope,
    build_learning_protocol_manifest,
    decode_learning_protocol_manifest,
    encode_learning_protocol_manifest,
    validate_learning_protocol_manifest_suite,
)
from agent_memory_lab.models.benchmark import (
    CodeStatePolicy,
    CodingTask,
    ExpandedBenchmarkSuite,
    RepositoryScenario,
)
from agent_memory_lab.models.evaluation import EvaluationInvocationPlan
from agent_memory_lab.models.experiment import (
    FormalExecutionDispatchPolicy,
    FormalExecutionLane,
    FormalExecutionLaneProtocol,
)
from agent_memory_lab.models.learning_evidence import EvaluationSemanticCommitment
from agent_memory_lab.models.learning_plan import LearningPositionPlan, LearningRunPlan
from agent_memory_lab.models.learning_protocol import (
    LEARNING_CAPTURE_READ_ONLY_WORKSPACE_POLICY_ID,
    LearningPhaseEffort,
)
from agent_memory_lab.models.learning_runtime import (
    LearningPhaseRuntimeProfile,
    LearningRuntimeBinding,
    LearningWorkPhase,
)

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
SUITE_PATH = (
    REPOSITORY_ROOT
    / "benchmarks/coding_agent_memory_continuity/suites/learning-v1/suite.yaml"
)


def expanded_learning_suite() -> ExpandedBenchmarkSuite:
    suite = load_benchmark_suite(SUITE_PATH)
    scenario = RepositoryScenario(
        schema_version=2,
        scenario_id="swe-context-django-16",
        version="test",
        source_revision="test",
        bundle_root=Path("."),
        repository_source_path=Path("public/repository"),
        code_state_policy=CodeStatePolicy.RESET,
        coding_tasks=(
            CodingTask("task-1", 1, Path("public/coding_tasks/task-1.md"), "one"),
            CodingTask("task-2", 2, Path("public/coding_tasks/task-2.md"), "two"),
        ),
        authoritative_guards=(),
        evaluation_invocation_plan=EvaluationInvocationPlan((), frozenset()),
    )
    return ExpandedBenchmarkSuite(
        suite=suite,
        repository_scenarios=(scenario,),
        is_subset=True,
    )


def runtime_binding() -> LearningRuntimeBinding:
    return LearningRuntimeBinding(
        coding_agent_id="codex",
        provider_id="codex",
        profiles=(
            LearningPhaseRuntimeProfile(
                LearningWorkPhase.DIAGNOSTIC,
                "gpt-5.6-sol",
                "gpt-5.6-sol",
                LearningPhaseEffort.MEDIUM,
                1800,
                600,
                "a" * 64,
                "b" * 64,
            ),
            LearningPhaseRuntimeProfile(
                LearningWorkPhase.CAPTURE,
                "gpt-5.6-sol",
                "gpt-5.6-sol",
                LearningPhaseEffort.LOW,
                90,
                None,
                "c" * 64,
                "d" * 64,
            ),
        ),
    )


def semantic_commitment(seed: str = "e") -> EvaluationSemanticCommitment:
    return EvaluationSemanticCommitment(
        evaluator_id="learning-evaluator",
        evaluator_runtime_sha256=seed * 64,
        evaluator_configuration_sha256=seed * 64,
        invocation_plan_sha256=seed * 64,
        authoritative_guard_assets_sha256=seed * 64,
        evaluation_request_context_sha256=seed * 64,
    )


def run_plan(
    *,
    run_id: str = "run-1",
    planned_ordinal: int = 1,
    coding_agent_id: str = "codex",
) -> LearningRunPlan:
    return LearningRunPlan(
        run_id=run_id,
        planned_ordinal=planned_ordinal,
        scenario_id="swe-context-django-16",
        scenario_content_sha256=(
            "62024becf55257a5eb13a4195ff55e02c8d0cbd96d9fa084ca4e09f2f5fdced4"
        ),
        coding_agent_id=coding_agent_id,
        variant_id="ai-wiki",
        mechanism_id="ai-wiki",
        repetition=1,
        positions=(
            LearningPositionPlan(1, "task-1", semantic_commitment()),
            LearningPositionPlan(2, "task-2", semantic_commitment("f")),
        ),
    )


def lane_protocol(*runs: LearningRunPlan) -> FormalExecutionLaneProtocol:
    agent_order = tuple(dict.fromkeys(run.coding_agent_id for run in runs))
    lanes = tuple(
        FormalExecutionLane(
            lane_id=f"lane:{'codex' if agent == 'codex' else 'anthropic'}:{agent}",
            lane_ordinal=index,
            coding_agent_id=agent,
            provider_id="codex" if agent == "codex" else "anthropic",
            ordered_run_ids=tuple(
                run.run_id for run in runs if run.coding_agent_id == agent
            ),
        )
        for index, agent in enumerate(agent_order, start=1)
    )
    return FormalExecutionLaneProtocol(
        dispatch_policy=FormalExecutionDispatchPolicy.PROVIDER_LANES_FIFO,
        max_concurrent_benchmark_runs=len(lanes),
        max_concurrent_per_lane=1,
        strict_serial_per_provider=True,
        lanes=lanes,
    )


def test_learning_protocol_manifest_roundtrips_exact_policy_and_phase_runtime() -> None:
    suite_bytes = SUITE_PATH.read_bytes()
    run = run_plan()
    manifest = build_learning_protocol_manifest(
        suite_bytes=suite_bytes,
        expanded_suite=expanded_learning_suite(),
        coding_agent_ids=("codex",),
        runs=(run,),
        lane_protocol=lane_protocol(run),
        runtime_bindings=(runtime_binding(),),
    )

    encoded = encode_learning_protocol_manifest(manifest)
    decoded = decode_learning_protocol_manifest(encoded)

    assert decoded == manifest
    assert decoded.phase_runtime_profiles_declared is True
    assert decoded.production_execution_admitted is False
    assert decoded.schedule_scope is LearningScheduleScope.DIAGNOSTIC_SUBSET
    with pytest.raises(ValueError, match="fresh exact authorization"):
        decoded.require_production_runtime()
    assert decoded.learning_policy.diagnostic.effort is LearningPhaseEffort.MEDIUM
    assert decoded.learning_policy.capture.effort is LearningPhaseEffort.LOW
    assert decoded.learning_policy.diagnostic.absolute_timeout_seconds == 1800
    assert decoded.learning_policy.diagnostic.no_progress_timeout_seconds == 600
    assert decoded.learning_policy.capture.absolute_timeout_seconds == 90
    assert (
        decoded.diagnostic_stop_control_policy_id
        == "equal-four-step-bounded-v1"
    )
    assert decoded.diagnostic_control_step_timeout_seconds == 30.0
    assert (
        decoded.capture_workspace_policy_id
        == LEARNING_CAPTURE_READ_ONLY_WORKSPACE_POLICY_ID
    )
    assert b'"capture_prompt_sha256"' in encoded
    assert b'"capture_workspace_policy_id"' in encoded
    assert b'"evaluation_reuse_policy_id": "exact-candidate-semantics-v1"' in encoded
    assert b'"diagnostic_stop_control_policy_id"' in encoded


def test_execution_neutral_learning_manifest_is_not_production_ready() -> None:
    runs = (
        run_plan(run_id="run-claude", coding_agent_id="claude-code"),
        run_plan(run_id="run-codex", planned_ordinal=2),
    )
    manifest = build_learning_protocol_manifest(
        suite_bytes=SUITE_PATH.read_bytes(),
        expanded_suite=expanded_learning_suite(),
        coding_agent_ids=("claude-code", "codex"),
        runs=runs,
        lane_protocol=lane_protocol(*runs),
        runtime_bindings=(),
    )

    assert manifest.phase_runtime_profiles_declared is False
    assert manifest.production_execution_admitted is False
    assert manifest.lane_protocol.max_concurrent_benchmark_runs == 2
    assert [lane.coding_agent_id for lane in manifest.lane_protocol.lanes] == [
        "claude-code",
        "codex",
    ]
    assert all(
        lane.ordered_run_ids == (runs[index].run_id,)
        for index, lane in enumerate(manifest.lane_protocol.lanes)
    )
    with pytest.raises(ValueError, match="fresh exact authorization"):
        manifest.require_production_runtime()


def test_manifest_rejects_current_suite_bytes_or_runtime_profile_drift() -> None:
    suite_bytes = SUITE_PATH.read_bytes()
    run = run_plan()
    manifest = build_learning_protocol_manifest(
        suite_bytes=suite_bytes,
        expanded_suite=expanded_learning_suite(),
        coding_agent_ids=("codex",),
        runs=(run,),
        lane_protocol=lane_protocol(run),
        runtime_bindings=(runtime_binding(),),
    )

    validate_learning_protocol_manifest_suite(manifest, suite_bytes)
    with pytest.raises(ValueError, match="suite bytes"):
        validate_learning_protocol_manifest_suite(manifest, suite_bytes + b"\n")

    diagnostic = runtime_binding().profiles[0]
    drifted = replace(
        runtime_binding(),
        profiles=(
            replace(diagnostic, absolute_timeout_seconds=1799),
            runtime_binding().profiles[1],
        ),
    )
    with pytest.raises(ValueError, match="runtime profile drifted"):
        build_learning_protocol_manifest(
            suite_bytes=suite_bytes,
            expanded_suite=expanded_learning_suite(),
            coding_agent_ids=("codex",),
            runs=(run,),
            lane_protocol=lane_protocol(run),
            runtime_bindings=(drifted,),
        )


def test_manifest_rejects_noncanonical_learning_policy_drift() -> None:
    run = run_plan()
    manifest = build_learning_protocol_manifest(
        suite_bytes=SUITE_PATH.read_bytes(),
        expanded_suite=expanded_learning_suite(),
        coding_agent_ids=("codex",),
        runs=(run,),
        lane_protocol=lane_protocol(run),
        runtime_bindings=(),
    )

    with pytest.raises(ValueError, match="canonical learning-v1 policy"):
        replace(
            manifest,
            learning_policy=replace(
                manifest.learning_policy,
                ordinary_unsolved_continues=False,
            ),
        )

    with pytest.raises(ValueError, match="diagnostic stop control policy"):
        replace(
            manifest,
            diagnostic_stop_control_policy_id="unrecorded-cleanup-policy",
        )
    with pytest.raises(ValueError, match="capture workspace policy"):
        replace(
            manifest,
            capture_workspace_policy_id="unrecorded-capture-workspace-policy",
        )


def test_manifest_decoder_rejects_unknown_fields() -> None:
    run = run_plan()
    manifest = build_learning_protocol_manifest(
        suite_bytes=SUITE_PATH.read_bytes(),
        expanded_suite=expanded_learning_suite(),
        coding_agent_ids=("codex",),
        runs=(run,),
        lane_protocol=lane_protocol(run),
        runtime_bindings=(runtime_binding(),),
    )
    encoded = encode_learning_protocol_manifest(manifest)
    tampered = encoded.replace(b'"schema_version": 1,', b'"schema_version": 1,\n  "extra": true,')

    with pytest.raises(ValueError, match="fields"):
        decode_learning_protocol_manifest(tampered)


def test_manifest_decoder_rejects_semantically_equal_noncanonical_bytes() -> None:
    run = run_plan()
    manifest = build_learning_protocol_manifest(
        suite_bytes=SUITE_PATH.read_bytes(),
        expanded_suite=expanded_learning_suite(),
        coding_agent_ids=("codex",),
        runs=(run,),
        lane_protocol=lane_protocol(run),
        runtime_bindings=(),
    )
    canonical = encode_learning_protocol_manifest(manifest)
    noncanonical = canonical.replace(b'  "schema_version"', b'    "schema_version"')

    with pytest.raises(ValueError, match="canonical"):
        decode_learning_protocol_manifest(noncanonical)


def test_manifest_binds_ordered_runs_methods_positions_and_evaluator_semantics() -> None:
    run = run_plan()
    manifest = build_learning_protocol_manifest(
        suite_bytes=SUITE_PATH.read_bytes(),
        expanded_suite=expanded_learning_suite(),
        coding_agent_ids=("codex",),
        runs=(run,),
        lane_protocol=lane_protocol(run),
        runtime_bindings=(),
    )

    assert manifest.runs[0].mechanism_id == "ai-wiki"
    assert manifest.runs[0].positions[1].coding_task_id == "task-2"
    assert (
        manifest.runs[0].positions[1].evaluation_semantic_commitment
        == semantic_commitment("f")
    )
    assert b'"runs"' in encode_learning_protocol_manifest(manifest)


def test_manifest_rejects_lane_fifo_that_reverses_manifest_ordinals() -> None:
    first = run_plan(run_id="run-1", planned_ordinal=1)
    second = replace(
        run_plan(run_id="run-2", planned_ordinal=2),
        variant_id="none",
        mechanism_id="none",
    )
    reversed_lane = replace(
        lane_protocol(first, second),
        lanes=(
            replace(
                lane_protocol(first, second).lanes[0],
                ordered_run_ids=(second.run_id, first.run_id),
            ),
        ),
    )

    with pytest.raises(ValueError, match="FIFO order"):
        build_learning_protocol_manifest(
            suite_bytes=SUITE_PATH.read_bytes(),
            expanded_suite=expanded_learning_suite(),
            coding_agent_ids=("codex",),
            runs=(first, second),
            lane_protocol=reversed_lane,
            runtime_bindings=(),
        )


def test_manifest_rejects_run_scenario_or_agent_drift_from_suite_contract() -> None:
    suite_bytes = SUITE_PATH.read_bytes()
    with pytest.raises(ValueError, match="scenario content"):
        run = replace(run_plan(), scenario_content_sha256="0" * 64)
        build_learning_protocol_manifest(
            suite_bytes=suite_bytes,
            expanded_suite=expanded_learning_suite(),
            coding_agent_ids=("codex",),
            runs=(run,),
            lane_protocol=lane_protocol(run),
            runtime_bindings=(),
        )
    with pytest.raises(ValueError, match="exactly cover"):
        run = run_plan()
        build_learning_protocol_manifest(
            suite_bytes=suite_bytes,
            expanded_suite=expanded_learning_suite(),
            coding_agent_ids=("claude-code", "codex"),
            runs=(run_plan(),),
            lane_protocol=lane_protocol(run),
            runtime_bindings=(),
        )


def test_manifest_rejects_a_run_prefix_of_the_expanded_scenario() -> None:
    plan = run_plan()

    with pytest.raises(ValueError, match="expanded scenario tasks"):
        shortened = replace(plan, positions=plan.positions[:1])
        build_learning_protocol_manifest(
            suite_bytes=SUITE_PATH.read_bytes(),
            expanded_suite=expanded_learning_suite(),
            coding_agent_ids=("codex",),
            runs=(shortened,),
            lane_protocol=lane_protocol(shortened),
            runtime_bindings=(),
        )
