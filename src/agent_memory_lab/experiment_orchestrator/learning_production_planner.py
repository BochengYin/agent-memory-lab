"""Canonical full-matrix planner for production-bound learning-v1 manifests."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path

from agent_memory_lab.experiment_orchestrator.learning_evaluator_projection import (
    compile_evaluation_semantic_commitment,
)
from agent_memory_lab.experiment_orchestrator.learning_manifest import (
    LearningProtocolManifest,
    build_learning_protocol_manifest,
)
from agent_memory_lab.models.benchmark import (
    ExpandedBenchmarkSuite,
    LearningBenchmarkSuite,
)
from agent_memory_lab.models.evaluation import (
    EvaluationPhase,
    EvaluationPhaseRequest,
    EvaluatorSemanticDescriptor,
)
from agent_memory_lab.models.evaluator_catalog import EvaluatorCatalog
from agent_memory_lab.models.experiment import (
    ExperimentPlan,
    ExperimentVariant,
    FormalExecutionDispatchPolicy,
    FormalExecutionLane,
    FormalExecutionLaneProtocol,
    SchedulingPolicy,
    VariantRole,
)
from agent_memory_lab.models.feedback import FeedbackPolicy
from agent_memory_lab.models.learning_plan import LearningPositionPlan, LearningRunPlan
from agent_memory_lab.models.learning_runtime import LearningRuntimeBinding
from agent_memory_lab.models.memory import validate_stable_identifier
from agent_memory_lab.models.policies import AttemptPolicy, PolicySource, ResolvedPolicies
from agent_memory_lab.scheduler.balanced import build_experiment_schedule


@dataclass(frozen=True)
class LearningProductionMethod:
    variant_id: str
    mechanism_id: str
    role: VariantRole

    def __post_init__(self) -> None:
        validate_stable_identifier("variant_id", self.variant_id)
        validate_stable_identifier("mechanism_id", self.mechanism_id)
        if type(self.role) is not VariantRole:
            raise ValueError("role must be a VariantRole")


@dataclass(frozen=True)
class LearningProductionAgentLane:
    coding_agent_id: str
    provider_id: str

    def __post_init__(self) -> None:
        validate_stable_identifier("coding_agent_id", self.coding_agent_id)
        validate_stable_identifier("provider_id", self.provider_id)


CANONICAL_LEARNING_PRODUCTION_METHODS = (
    LearningProductionMethod(
        "ai-wiki",
        "ai_wiki_no_router@b6607b0-default-v1",
        VariantRole.PRODUCTION,
    ),
    LearningProductionMethod(
        "none",
        "none",
        VariantRole.CALIBRATION,
    ),
    LearningProductionMethod(
        "self-improvement",
        "pskoett_self_improvement_loop@20e64cec-full-hooks-v1",
        VariantRole.PRODUCTION,
    ),
)

CANONICAL_LEARNING_PRODUCTION_AGENT_LANES = (
    LearningProductionAgentLane("claude-code", "anthropic"),
    LearningProductionAgentLane("codex", "codex"),
)


def build_exact_learning_production_protocol_manifest(
    *,
    suite_bytes: bytes,
    expanded_suite: ExpandedBenchmarkSuite,
    evaluator_catalog: EvaluatorCatalog,
    runtime_bindings: tuple[LearningRuntimeBinding, ...],
    plan_id: str,
    randomization_seed: int,
) -> LearningProtocolManifest:
    """Build the one-repetition Claude/Codex × three-method full matrix."""

    if type(suite_bytes) is not bytes:
        raise ValueError("suite_bytes must be exact bytes")
    if type(expanded_suite) is not ExpandedBenchmarkSuite or type(
        expanded_suite.suite
    ) is not LearningBenchmarkSuite:
        raise ValueError("expanded_suite must be an exact learning suite expansion")
    if expanded_suite.is_subset:
        raise ValueError("production learning planning requires the full suite expansion")
    if type(evaluator_catalog) is not EvaluatorCatalog:
        raise ValueError("evaluator_catalog must be an exact EvaluatorCatalog")
    validate_stable_identifier("plan_id", plan_id)
    if (
        isinstance(randomization_seed, bool)
        or not isinstance(randomization_seed, int)
        or randomization_seed < 0
    ):
        raise ValueError("randomization_seed must be a non-negative integer")

    suite = expanded_suite.suite
    scenario_ids = tuple(
        scenario.scenario_id for scenario in expanded_suite.repository_scenarios
    )
    agent_ids = tuple(
        lane.coding_agent_id for lane in CANONICAL_LEARNING_PRODUCTION_AGENT_LANES
    )
    expected_binding_ids = tuple(binding.coding_agent_id for binding in runtime_bindings)
    if expected_binding_ids != agent_ids:
        raise ValueError("runtime bindings must exactly cover canonical learning agents")
    provider_by_agent = {
        binding.coding_agent_id: binding.provider_id for binding in runtime_bindings
    }
    if len(provider_by_agent.values()) != len(set(provider_by_agent.values())):
        raise ValueError("learning CodingAgents require distinct provider lane identities")

    plan = ExperimentPlan(
        plan_id=plan_id,
        suite_id=suite.suite_id,
        suite_version=suite.version,
        scenario_ids=scenario_ids,
        coding_agent_ids=agent_ids,
        variants=tuple(
            ExperimentVariant(method.variant_id, method.mechanism_id, method.role)
            for method in CANONICAL_LEARNING_PRODUCTION_METHODS
        ),
        repetitions=1,
        scheduling_policy=SchedulingPolicy.BALANCED_INTERLEAVED,
        randomization_seed=randomization_seed,
        suite_content_sha256=hashlib.sha256(suite_bytes).hexdigest(),
    )
    schedule = build_experiment_schedule(plan)
    scenario_by_id = {
        scenario.scenario_id: scenario
        for scenario in expanded_suite.repository_scenarios
    }
    reference_hash_by_id = {
        reference.scenario_id: reference.content_sha256
        for reference in suite.repository_scenarios
    }
    method_by_id = {
        method.variant_id: method for method in CANONICAL_LEARNING_PRODUCTION_METHODS
    }
    catalog_route = _exact_catalog_routes(expanded_suite, evaluator_catalog)
    policies = resolve_learning_production_policies(expanded_suite)

    runs: list[LearningRunPlan] = []
    for scheduled in schedule.runs:
        scenario = scenario_by_id[scheduled.scenario_id]
        method = method_by_id[scheduled.variant_id]
        positions = []
        for task in scenario.coding_tasks:
            if task.repository_source is None:
                raise ValueError("production learning task lacks a repository source")
            binding = catalog_route[
                (scenario.scenario_id, task.repository_source.revision)
            ]
            descriptor = EvaluatorSemanticDescriptor(
                evaluator_id=evaluator_catalog.evaluator_id,
                evaluator_runtime_sha256=binding.image_content_id.removeprefix(
                    "sha256:"
                ),
                evaluator_configuration_sha256=(
                    evaluator_catalog.evaluator_configuration_sha256
                ),
            )
            request = EvaluationPhaseRequest(
                snapshot_id=(
                    f"candidate:{scheduled.run_id}:task-{task.position}:attempt-1"
                ),
                phase=EvaluationPhase.ATTEMPT,
                task_position=task.position,
                attempt_number=1,
                candidate_snapshot=Path("candidate-snapshot"),
                scenario_bundle_root=scenario.bundle_root,
                authoritative_guards=scenario.guards_for_task(task.position),
                invocation_plan=(
                    scenario.learning_evaluation_invocation_plan_for_task(
                        task.position
                    )
                ),
                policy_resolution_id=(
                    f"{scheduled.run_id}:learning-policy-resolution"
                ),
                policies=policies,
                candidate_python_path=scenario.candidate_python_path,
                repository_source=task.repository_source,
                evaluator_semantic_descriptor=descriptor,
            )
            positions.append(
                LearningPositionPlan(
                    task_position=task.position,
                    coding_task_id=task.coding_task_id,
                    evaluation_semantic_commitment=(
                        compile_evaluation_semantic_commitment(request)
                    ),
                )
            )
        runs.append(
            LearningRunPlan(
                run_id=scheduled.run_id,
                planned_ordinal=scheduled.planned_ordinal,
                scenario_id=scheduled.scenario_id,
                scenario_content_sha256=reference_hash_by_id[
                    scheduled.scenario_id
                ],
                coding_agent_id=scheduled.coding_agent_id,
                variant_id=scheduled.variant_id,
                mechanism_id=method.mechanism_id,
                repetition=scheduled.repetition,
                positions=tuple(positions),
            )
        )

    lanes = tuple(
        FormalExecutionLane(
            lane_id=(
                f"lane:{provider_by_agent[lane.coding_agent_id]}:"
                f"{lane.coding_agent_id}"
            ),
            lane_ordinal=ordinal,
            coding_agent_id=lane.coding_agent_id,
            provider_id=provider_by_agent[lane.coding_agent_id],
            ordered_run_ids=tuple(
                run.run_id
                for run in runs
                if run.coding_agent_id == lane.coding_agent_id
            ),
        )
        for ordinal, lane in enumerate(
            CANONICAL_LEARNING_PRODUCTION_AGENT_LANES,
            start=1,
        )
    )
    lane_protocol = FormalExecutionLaneProtocol(
        dispatch_policy=FormalExecutionDispatchPolicy.PROVIDER_LANES_FIFO,
        max_concurrent_benchmark_runs=len(lanes),
        max_concurrent_per_lane=1,
        strict_serial_per_provider=True,
        lanes=lanes,
    )
    return build_learning_protocol_manifest(
        suite_bytes=suite_bytes,
        expanded_suite=expanded_suite,
        coding_agent_ids=agent_ids,
        runs=tuple(runs),
        lane_protocol=lane_protocol,
        runtime_bindings=runtime_bindings,
    )


def _exact_catalog_routes(
    expanded_suite: ExpandedBenchmarkSuite,
    catalog: EvaluatorCatalog,
) -> dict[tuple[str, str], object]:
    expected = {
        (scenario.scenario_id, task.repository_source.revision)
        for scenario in expanded_suite.repository_scenarios
        for task in scenario.coding_tasks
        if task.repository_source is not None
    }
    task_count = sum(
        len(scenario.coding_tasks)
        for scenario in expanded_suite.repository_scenarios
    )
    if len(expected) != task_count:
        raise ValueError("every production learning task must have a unique revision")
    routes = {
        (binding.scenario_id, revision): binding
        for binding in catalog.bindings
        for revision in binding.repository_revisions
    }
    if set(routes) != expected:
        raise ValueError("evaluator catalog must exactly cover learning suite revisions")
    return routes


def resolve_learning_production_policies(
    expanded_suite: ExpandedBenchmarkSuite,
) -> ResolvedPolicies:
    """Resolve the exact canonical policies shared by planning and execution."""

    if type(expanded_suite) is not ExpandedBenchmarkSuite or type(
        expanded_suite.suite
    ) is not LearningBenchmarkSuite:
        raise ValueError("expanded_suite must be an exact learning suite expansion")
    suite = expanded_suite.suite
    attempts = AttemptPolicy(
        max_attempts_per_coding_task=(
            suite.learning_policy.max_diagnostic_attempts_per_coding_task
        ),
        agent_phase_timeout_seconds=(
            suite.learning_policy.diagnostic.absolute_timeout_seconds
        ),
    )
    return ResolvedPolicies(
        attempt_policy=attempts,
        phase_deadline_policy=suite.phase_deadline_policy,
        feedback_policy=FeedbackPolicy.SANITIZED_FAILURE_FEEDBACK,
        suite_attempt_policy=attempts,
        suite_phase_deadline_policy=suite.phase_deadline_policy,
        source=PolicySource.SUITE_CANONICAL,
        canonical=True,
        comparative=True,
    )
