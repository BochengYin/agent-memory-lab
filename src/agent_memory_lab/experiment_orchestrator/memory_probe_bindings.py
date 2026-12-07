"""Bind standalone probe projections to already-admitted evaluator images.

Probe policies are canonical to the separate memory-probe-v1 specification.
These objects do not claim the learning-v1 schedule or production admission.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, replace
from pathlib import Path

from agent_memory_lab.experiment_orchestrator.formal_admission import FormalEvaluatorCatalog
from agent_memory_lab.experiment_orchestrator.learning_evaluator_projection import (
    compile_evaluation_semantic_commitment,
)
from agent_memory_lab.experiment_orchestrator.memory_probe_protocol import ProbePlan
from agent_memory_lab.experiment_orchestrator.memory_probe_scenarios import (
    probe_task_content_sha256,
)
from agent_memory_lab.models.benchmark import RepositoryScenario
from agent_memory_lab.models.evaluation import (
    EvaluationPhase,
    EvaluationPhaseRequest,
    EvaluatorSemanticDescriptor,
)
from agent_memory_lab.models.feedback import FeedbackPolicy
from agent_memory_lab.models.learning_plan import LearningPositionPlan, LearningRunPlan
from agent_memory_lab.models.learning_protocol import (
    LearningEvaluationPolicy,
    LearningFeedbackPolicy,
    LearningPhaseEffort,
    LearningPhasePolicy,
    ResolvedLearningPolicies,
)
from agent_memory_lab.models.memory import validate_stable_identifier
from agent_memory_lab.models.policies import (
    AttemptPolicy,
    PhaseDeadlinePolicy,
    PolicySource,
    ResolvedPolicies,
)

_EVALUATION_CAP_SECONDS = 180
_EVALUATION_OVERHEAD_SECONDS = 10


def project_probe_catalog(
    catalog: FormalEvaluatorCatalog,
    original_scenario_id: str,
    projection: RepositoryScenario,
) -> FormalEvaluatorCatalog:
    """Rebind one exact revision route, retaining its admitted image and resources.

    The new catalog digest commits the parent catalog and precise projection;
    the old catalog's content hash must not label a changed route mapping.
    """

    if type(catalog) is not FormalEvaluatorCatalog:
        raise TypeError("catalog must be a FormalEvaluatorCatalog")
    validate_stable_identifier("original_scenario_id", original_scenario_id)
    _require_probe_scenario(projection)
    task = projection.coding_tasks[0]
    if projection.scenario_id != (
        f"memory-probe-v1-{original_scenario_id}-{task.coding_task_id}"
    ):
        raise ValueError("projection identity does not match original scenario")
    source = task.repository_source
    if source is None:
        raise ValueError("probe evaluator catalog requires a bundled repository revision")
    matches = tuple(
        route
        for route in catalog.routes
        if route.scenario_id == original_scenario_id
        and source.revision in route.repository_revisions
    )
    if len(matches) != 1:
        raise ValueError("original task must have exactly one admitted evaluator route")
    original = matches[0]
    route = replace(
        original,
        binding_id=f"memory-probe-v1-{original.binding_id}-{task.coding_task_id}",
        scenario_id=projection.scenario_id,
        repository_revisions=(source.revision,),
    )
    payload = {
        "schema_version": "memory-probe-v1.evaluator-catalog-projection/v1",
        "parent_catalog_id": catalog.catalog_id,
        "parent_catalog_sha256": catalog.content_sha256,
        "original_scenario_id": original_scenario_id,
        "original_binding_id": original.binding_id,
        "projection_content_sha256": probe_task_content_sha256(projection),
        "evaluator_id": catalog.evaluator_id,
        "configuration_sha256": catalog.configuration_sha256,
        "route": {
            "binding_id": route.binding_id,
            "scenario_id": route.scenario_id,
            "repository_revisions": route.repository_revisions,
            "image_reference": route.image.image_reference,
            "image_content_id": route.image.image_content_id,
            "resources": asdict(route.resources),
        },
    }
    content_sha256 = hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return FormalEvaluatorCatalog(
        catalog_id=f"memory-probe-v1-{catalog.catalog_id}-{task.coding_task_id}",
        content_sha256=content_sha256,
        evaluator_id=catalog.evaluator_id,
        configuration_sha256=catalog.configuration_sha256,
        routes=(route,),
    )


def build_probe_run_plan(
    run_id: str,
    scenario: RepositoryScenario,
    agent_id: str,
    mechanism_id: str,
    catalog: FormalEvaluatorCatalog,
    policies: ResolvedPolicies,
) -> LearningRunPlan:
    """Compile one fresh commitment with the live source's policy resolution ID."""

    _require_probe_scenario(scenario)
    if type(catalog) is not FormalEvaluatorCatalog:
        raise TypeError("catalog must be a FormalEvaluatorCatalog")
    if type(policies) is not ResolvedPolicies:
        raise TypeError("policies must be ResolvedPolicies")
    task = scenario.coding_tasks[0]
    source = task.repository_source
    if source is None:
        raise ValueError("probe production run requires a bundled repository revision")
    if len(catalog.routes) != 1:
        raise ValueError("probe catalog must contain exactly one projected route")
    route = catalog.routes[0]
    if (
        route.scenario_id != scenario.scenario_id
        or route.repository_revisions != (source.revision,)
    ):
        raise ValueError("probe catalog does not exactly cover selected scenario revision")
    invocation_plan = scenario.learning_evaluation_invocation_plan_for_task(1)
    policies.phase_deadline_policy.validate_sequential_evaluation(
        invocation_plan.required_invocation_count
    )
    evaluation_request = EvaluationPhaseRequest(
        snapshot_id=f"candidate:{run_id}:task-1:attempt-1",
        phase=EvaluationPhase.ATTEMPT,
        task_position=1,
        attempt_number=1,
        candidate_snapshot=Path("probe-candidate-snapshot"),
        scenario_bundle_root=scenario.bundle_root,
        authoritative_guards=scenario.guards_for_task(1),
        invocation_plan=invocation_plan,
        policy_resolution_id=f"{run_id}:learning-policy-resolution",
        policies=policies,
        candidate_python_path=scenario.candidate_python_path,
        repository_source=source,
        evaluator_semantic_descriptor=EvaluatorSemanticDescriptor(
            evaluator_id=catalog.evaluator_id,
            evaluator_runtime_sha256=route.image.image_content_id.removeprefix("sha256:"),
            evaluator_configuration_sha256=catalog.configuration_sha256,
        ),
    )
    return LearningRunPlan(
        run_id=run_id,
        planned_ordinal=1,
        scenario_id=scenario.scenario_id,
        scenario_content_sha256=probe_task_content_sha256(scenario),
        coding_agent_id=agent_id,
        variant_id="memory-probe-v1",
        mechanism_id=mechanism_id,
        repetition=1,
        positions=(
            LearningPositionPlan(
                task_position=1,
                coding_task_id=task.coding_task_id,
                evaluation_semantic_commitment=compile_evaluation_semantic_commitment(
                    evaluation_request
                ),
            ),
        ),
    )


def probe_policies(
    plan: ProbePlan,
    source: bool,
    required_invocation_count: int,
    *, evaluation_cap_seconds: int = _EVALUATION_CAP_SECONDS,
    diagnostic_idle_seconds: int = 120,
) -> tuple[ResolvedPolicies, ResolvedLearningPolicies]:
    """Resolve role budgets without multiplying the total evaluator ceiling.

    Both original target and regression invocations must fit within the whole
    evaluation cap. Insufficient budgets fail before a live task is started.
    """

    if type(plan) is not ProbePlan:
        raise TypeError("plan must be a ProbePlan")
    if type(source) is not bool:
        raise TypeError("source must be a bool")
    if type(required_invocation_count) is not int or required_invocation_count <= 0:
        raise ValueError("required_invocation_count must be a positive integer")
    if type(evaluation_cap_seconds) is not int or not 11 <= evaluation_cap_seconds <= 1200:
        raise ValueError("diagnostic evaluation cap must be between 11 and 1200 seconds")
    phase_timeout = min(plan.evaluation_timeout_seconds, evaluation_cap_seconds)
    invocation_timeout = (
        phase_timeout - _EVALUATION_OVERHEAD_SECONDS
    ) // required_invocation_count
    if invocation_timeout <= 0:
        raise ValueError("evaluation budget cannot fit every invocation and overhead")
    diagnostic_timeout = plan.source_timeout_seconds if source else plan.reader_timeout_seconds
    if diagnostic_timeout < 2:
        raise ValueError("diagnostic timeout must allow a positive no-progress timeout")
    if type(diagnostic_idle_seconds) is not int or not 1 <= diagnostic_idle_seconds <= 1799:
        raise ValueError("diagnostic idle threshold must be between 1 and 1799 seconds")
    attempts = plan.source_max_attempts if source else 1
    effort = plan.source_effort if source else plan.reader_effort
    deadlines = PhaseDeadlinePolicy(
        agent_phase_close_timeout_seconds=30,
        memory_setup_timeout_seconds=30,
        evaluation_invocation_timeout_seconds=invocation_timeout,
        evaluation_phase_timeout_seconds=phase_timeout,
        evaluation_overhead_margin_seconds=_EVALUATION_OVERHEAD_SECONDS,
        finalization_timeout_seconds=30,
        memory_cleanup_timeout_seconds=30,
        environment_close_timeout_seconds=30,
    )
    deadlines.validate_sequential_evaluation(required_invocation_count)
    attempt_policy = AttemptPolicy(
        max_attempts_per_coding_task=attempts,
        agent_phase_timeout_seconds=diagnostic_timeout,
    )
    learning = LearningEvaluationPolicy(
        max_diagnostic_attempts_per_coding_task=attempts,
        diagnostic=LearningPhasePolicy(
            effort=LearningPhaseEffort(effort),
            absolute_timeout_seconds=diagnostic_timeout,
            no_progress_timeout_seconds=min(diagnostic_idle_seconds, diagnostic_timeout - 1),
        ),
        capture=LearningPhasePolicy(
            effort=LearningPhaseEffort(plan.writer_effort),
            absolute_timeout_seconds=plan.capture_timeout_seconds,
            no_progress_timeout_seconds=None,
        ),
        unchanged_candidate_limit=2,
        ordinary_unsolved_continues=True,
        feedback_policy=LearningFeedbackPolicy.STRUCTURED_TARGET_AND_REGRESSION,
    )
    return (
        ResolvedPolicies(
            attempt_policy=attempt_policy,
            phase_deadline_policy=deadlines,
            feedback_policy=FeedbackPolicy.SANITIZED_FAILURE_FEEDBACK,
            suite_attempt_policy=attempt_policy,
            suite_phase_deadline_policy=deadlines,
            source=PolicySource.SUITE_CANONICAL,
            canonical=True,
            comparative=True,
        ),
        ResolvedLearningPolicies(
            learning_policy=learning,
            phase_deadline_policy=deadlines,
            suite_learning_policy=learning,
            suite_phase_deadline_policy=deadlines,
            source=PolicySource.SUITE_CANONICAL,
            canonical=True,
            comparative=True,
        ),
    )


def _require_probe_scenario(scenario: RepositoryScenario) -> None:
    if type(scenario) is not RepositoryScenario:
        raise TypeError("scenario must be a RepositoryScenario")
    if not scenario.scenario_id.startswith("memory-probe-v1-") or not (
        scenario.source_revision.startswith("memory-probe-v1:sha256:")
    ):
        raise ValueError("scenario must use a distinct memory-probe-v1 identity")
    if len(scenario.coding_tasks) != 1 or scenario.coding_tasks[0].position != 1:
        raise ValueError("probe scenario must contain exactly one task at position 1")
