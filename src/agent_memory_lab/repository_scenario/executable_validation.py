"""Execute free, credentialless RepositoryScenario baseline validation."""

from __future__ import annotations

import re
import subprocess
import tempfile
from collections.abc import Callable
from pathlib import Path

from agent_memory_lab.implementations.evaluators.pytest_evaluator import PytestEvaluator
from agent_memory_lab.implementations.evaluators.swebench_evaluator import SWEBenchEvaluator
from agent_memory_lab.implementations.execution.docker import DockerExecutionEnvironment
from agent_memory_lab.interfaces.execution_environment import ExecutionEnvironment
from agent_memory_lab.models.benchmark import RepositoryScenario
from agent_memory_lab.models.evaluation import (
    EvaluationPhase,
    EvaluationPhaseRequest,
    TaskCorrectnessVerdict,
    TestOutcome,
    validate_evaluation_result_for_request,
)
from agent_memory_lab.models.policies import ResolvedPolicies
from agent_memory_lab.workspace.manager import WorkspaceManager

DockerCommandRunner = Callable[
    [tuple[str, ...], float | None],
    subprocess.CompletedProcess[str],
]


class RepositoryScenarioExecutionValidationError(ValueError):
    """Executable scenario evidence is incomplete or inconsistent."""


def _run_command(
    arguments: tuple[str, ...],
    timeout: float | None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        arguments,
        capture_output=True,
        text=True,
        check=False,
        timeout=timeout,
    )


def require_local_evaluator_image(
    evaluator_image: str,
    *,
    command_runner: DockerCommandRunner = _run_command,
) -> None:
    """Fail closed unless an exact digest-pinned evaluator image is already local."""

    if (
        not isinstance(evaluator_image, str)
        or re.fullmatch(r"[a-z0-9][^@\s]*@sha256:[0-9a-f]{64}", evaluator_image) is None
    ):
        raise RepositoryScenarioExecutionValidationError(
            "evaluator image must use name@sha256:<64 lowercase hex>"
        )
    try:
        inspected = command_runner(
            ("docker", "image", "inspect", evaluator_image),
            30.0,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise RepositoryScenarioExecutionValidationError(
            "local evaluator image is unavailable or Docker cannot be inspected"
        ) from error
    if inspected.returncode != 0:
        raise RepositoryScenarioExecutionValidationError(
            "local evaluator image is unavailable or Docker cannot be inspected"
        )


def validate_repository_scenario_execution(
    *,
    scenario: RepositoryScenario,
    policies: ResolvedPolicies,
    execution_environment: ExecutionEnvironment,
    work_root: Path,
) -> None:
    """Prove every pristine task baseline through the real evaluation seam.

    Task-entry and Attempt snapshots are both executed because attempt-only target
    selectors do not belong to the task-entry baseline.  A guard assertion may pass
    or fail on pristine code; collection, execution, guard integrity, and evaluator
    cleanup must all remain healthy.
    """

    if not isinstance(scenario, RepositoryScenario):
        raise ValueError("scenario must be a RepositoryScenario")
    if not isinstance(policies, ResolvedPolicies):
        raise ValueError("policies must be ResolvedPolicies")
    if not isinstance(execution_environment, ExecutionEnvironment):
        raise ValueError("execution_environment must be an ExecutionEnvironment")
    if not isinstance(work_root, Path):
        raise ValueError("work_root must be a Path")

    manager = WorkspaceManager(scenario=scenario, work_root=work_root)
    snapshot_root = work_root / "executable-validation-snapshots"
    try:
        snapshot_root.mkdir(parents=True, exist_ok=False)
    except OSError as error:
        raise RepositoryScenarioExecutionValidationError(
            "executable validation work root is unavailable"
        ) from error

    for coding_task in scenario.coding_tasks:
        try:
            manager.materialize_coding_task(task_position=coding_task.position)
        except (OSError, ValueError, RuntimeError) as error:
            raise RepositoryScenarioExecutionValidationError(
                f"CodingTask {coding_task.position} could not be materialized: {error}"
            ) from error
        for phase, attempt_number in (
            (EvaluationPhase.TASK_ENTRY, None),
            (EvaluationPhase.ATTEMPT, 1),
        ):
            _validate_phase(
                scenario=scenario,
                policies=policies,
                execution_environment=execution_environment,
                manager=manager,
                snapshot_root=snapshot_root,
                task_position=coding_task.position,
                phase=phase,
                attempt_number=attempt_number,
            )


def _validate_phase(
    *,
    scenario: RepositoryScenario,
    policies: ResolvedPolicies,
    execution_environment: ExecutionEnvironment,
    manager: WorkspaceManager,
    snapshot_root: Path,
    task_position: int,
    phase: EvaluationPhase,
    attempt_number: int | None,
) -> None:
    plan = scenario.evaluation_invocation_plan_for_task(task_position)
    if not plan.invocations_for(phase):
        raise RepositoryScenarioExecutionValidationError(
            f"CodingTask {task_position} has no planned {phase.value} observations"
        )
    snapshot_id = f"scenario-validation:{scenario.scenario_id}:{task_position}:{phase.value}"
    destination = snapshot_root / f"task-{task_position}-{phase.value}"
    try:
        candidate_snapshot = manager.freeze_evaluation_snapshot(destination=destination)
        request = EvaluationPhaseRequest(
            snapshot_id=snapshot_id,
            phase=phase,
            task_position=task_position,
            attempt_number=attempt_number,
            candidate_snapshot=candidate_snapshot,
            scenario_bundle_root=scenario.bundle_root,
            authoritative_guards=scenario.guards_for_task(task_position),
            invocation_plan=plan,
            policy_resolution_id=f"scenario-validation:{scenario.scenario_id}:suite-policies",
            policies=policies,
            candidate_python_path=scenario.candidate_python_path,
            repository_source=scenario.coding_tasks[task_position - 1].repository_source,
        )
        execution = execution_environment.run_evaluation_phase(request)
        result = execution.result
        validate_evaluation_result_for_request(result, request)
    except (OSError, ValueError, RuntimeError) as error:
        raise RepositoryScenarioExecutionValidationError(
            f"CodingTask {task_position} {phase.value} evaluation failed: {error}"
        ) from error

    if result.infrastructure_failure_reason is not None:
        raise RepositoryScenarioExecutionValidationError(
            f"CodingTask {task_position} {phase.value} evaluation had infrastructure failure"
        )
    if not result.guard_assets_verified:
        raise RepositoryScenarioExecutionValidationError(
            f"CodingTask {task_position} {phase.value} requires verified guard assets"
        )
    if not result.evaluator_containers_removed:
        raise RepositoryScenarioExecutionValidationError(
            f"CodingTask {task_position} {phase.value} requires proven evaluator container cleanup"
        )
    if result.private_result.correctness not in {
        TaskCorrectnessVerdict.PASS,
        TaskCorrectnessVerdict.FAIL,
    }:
        raise RepositoryScenarioExecutionValidationError(
            f"CodingTask {task_position} {phase.value} correctness is not executable"
        )
    if any(
        observation.outcome not in {TestOutcome.PASS, TestOutcome.FAIL}
        for observation in result.snapshot.observations
    ):
        raise RepositoryScenarioExecutionValidationError(
            f"CodingTask {task_position} {phase.value} observations must finish as PASS or FAIL"
        )


def validate_repository_scenario_with_local_docker(
    *,
    scenario: RepositoryScenario,
    policies: ResolvedPolicies,
    evaluator_image: str,
) -> None:
    """Compose executable validation from an already-local, digest-pinned image."""

    require_local_evaluator_image(evaluator_image)
    repository_test_guards = tuple(
        guard for guard in scenario.authoritative_guards if guard.repository_test is not None
    )
    if repository_test_guards and len(repository_test_guards) != len(
        scenario.authoritative_guards
    ):
        raise RepositoryScenarioExecutionValidationError(
            "a scenario cannot mix pytest-file and SWE-bench repository guards"
        )
    evaluator = SWEBenchEvaluator() if repository_test_guards else PytestEvaluator()
    with tempfile.TemporaryDirectory(prefix="agent-memory-lab-scenario-validation-") as raw_root:
        validate_repository_scenario_execution(
            scenario=scenario,
            policies=policies,
            execution_environment=DockerExecutionEnvironment(
                agent_image=evaluator_image,
                evaluator_image=evaluator_image,
                evaluator=evaluator,
            ),
            work_root=Path(raw_root),
        )
