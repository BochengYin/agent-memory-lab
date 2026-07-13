from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path, PurePosixPath

from agent_memory_lab.implementations.evaluators.pytest_evaluator import PytestEvaluator
from agent_memory_lab.implementations.execution.docker import DockerExecutionEnvironment
from agent_memory_lab.models.benchmark import (
    AuthoritativeGuardDescriptor,
    ExpectedEvaluationPhase,
    FlakyPolicy,
    GuardRole,
    GuardVisibility,
)
from agent_memory_lab.models.evaluation import (
    EvaluationAttribution,
    EvaluationInvocationPlan,
    EvaluationPhase,
    EvaluationPhaseRequest,
)
from agent_memory_lab.models.evaluation import TestOutcome as ObservationOutcome
from agent_memory_lab.models.policies import PhaseDeadlinePolicy


class ScriptedDockerRunner:
    def __init__(
        self,
        *,
        fail_remove: bool = False,
        wait_times_out: bool = False,
        inspect_running: bool = False,
        clock: list[float] | None = None,
        advances: dict[str, float] | None = None,
    ) -> None:
        self.fail_remove = fail_remove
        self.wait_times_out = wait_times_out
        self.inspect_running = inspect_running
        self.clock = clock if clock is not None else [0.0]
        self.advances = advances or {}

    def __call__(
        self, arguments: tuple[str, ...], timeout: float | None
    ) -> subprocess.CompletedProcess[str]:
        operation = arguments[1]
        self.clock[0] += self.advances.get(operation, 0.0)
        if operation == "create":
            return subprocess.CompletedProcess(arguments, 0, "container-1\n", "")
        if operation == "start":
            return subprocess.CompletedProcess(arguments, 0, "container-1\n", "")
        if operation == "wait" and self.wait_times_out:
            raise subprocess.TimeoutExpired(arguments, timeout)
        if operation == "wait":
            return subprocess.CompletedProcess(arguments, 0, "0\n", "")
        if operation == "inspect":
            state = "true" if self.inspect_running else "false"
            return subprocess.CompletedProcess(arguments, 0, f"{state} 0\n", "")
        if operation == "logs":
            return subprocess.CompletedProcess(arguments, 0, "1 passed\n", "")
        if operation == "rm":
            return subprocess.CompletedProcess(
                arguments, 1 if self.fail_remove else 0, "", "remove failed"
            )
        raise AssertionError(arguments)


def evaluation_request(tmp_path: Path) -> EvaluationPhaseRequest:
    scenario = tmp_path / "scenario"
    source = scenario / "public/visible_guards/test_guard.py"
    source.parent.mkdir(parents=True)
    source.write_text("def test_guard():\n    assert True\n", encoding="utf-8")
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    guard = AuthoritativeGuardDescriptor(
        "guard-1",
        GuardVisibility.VISIBLE,
        PurePosixPath("public/visible_guards/test_guard.py"),
        hashlib.sha256(source.read_bytes()).hexdigest(),
        PurePosixPath("/authoritative/visible/test_guard.py"),
        "test_guard.py::test_guard",
        GuardRole.BOTH,
        FlakyPolicy.STABLE,
        ExpectedEvaluationPhase.ALL_SNAPSHOTS,
    )
    return EvaluationPhaseRequest(
        "attempt-1",
        EvaluationPhase.ATTEMPT,
        1,
        1,
        candidate,
        scenario,
        (guard,),
        EvaluationInvocationPlan.sequential((guard,)),
        PhaseDeadlinePolicy(2, 2, 1, 2, 1, 2, 2, 2),
    )


def test_evaluator_removal_failure_is_infrastructure_not_pass(tmp_path: Path) -> None:
    runner = ScriptedDockerRunner(fail_remove=True)
    environment = DockerExecutionEnvironment(
        agent_image="unused",
        evaluator_image="pytest-image",
        evaluator=PytestEvaluator(),
        command_runner=runner,
        monotonic_clock=lambda: runner.clock[0],
    )

    result = environment.run_evaluation_phase(evaluation_request(tmp_path))

    assert result.passed is False
    assert result.evaluator_containers_removed is False
    assert result.infrastructure_failure_reason == "evaluator container removal failed"


def test_docker_wait_control_plane_timeout_is_not_candidate_timeout(tmp_path: Path) -> None:
    runner = ScriptedDockerRunner(wait_times_out=True, inspect_running=False)
    environment = DockerExecutionEnvironment(
        agent_image="unused",
        evaluator_image="pytest-image",
        evaluator=PytestEvaluator(),
        command_runner=runner,
        monotonic_clock=lambda: runner.clock[0],
    )

    result = environment.run_evaluation_phase(evaluation_request(tmp_path))

    observation = result.snapshot.observations[0]
    assert observation.outcome is ObservationOutcome.NOT_RUN
    assert observation.attribution is EvaluationAttribution.INFRASTRUCTURE


def test_parent_phase_deadline_includes_container_start_overhead(tmp_path: Path) -> None:
    clock = [0.0]
    runner = ScriptedDockerRunner(
        clock=clock,
        advances={"create": 1.1, "start": 1.1},
    )
    environment = DockerExecutionEnvironment(
        agent_image="unused",
        evaluator_image="pytest-image",
        evaluator=PytestEvaluator(),
        command_runner=runner,
        monotonic_clock=lambda: clock[0],
    )

    result = environment.run_evaluation_phase(evaluation_request(tmp_path))

    assert result.passed is False
    assert result.snapshot.observations[0].outcome is ObservationOutcome.NOT_RUN
    assert result.infrastructure_failure_reason == "evaluation phase deadline expired"
