from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path

import pytest
import yaml

from agent_memory_lab.benchmark_suite.policy_resolution import resolve_suite_policies
from agent_memory_lab.benchmark_suite.validation import load_benchmark_suite
from agent_memory_lab.interfaces.execution_environment import ExecutionEnvironment
from agent_memory_lab.models.evaluation import (
    EvaluationAttribution,
    EvaluationExecutionResult,
    EvaluationPhase,
    EvaluationPhaseRequest,
    EvaluationSnapshot,
    PrivateEvaluationResult,
    PrivateTestDetail,
    TaskCorrectnessVerdict,
    TestExecutionState as ObservationExecutionState,
    TestObservation as Observation,
    TestOutcome as ObservationOutcome,
)
from agent_memory_lab.models.lifecycle import (
    DeadlinePolicyField,
    LifecyclePhaseEvidence,
    LifecycleTerminationReason,
)
from agent_memory_lab.models.lifecycle_execution import EvaluationPhaseExecution
from agent_memory_lab.repository_scenario.executable_validation import (
    RepositoryScenarioExecutionValidationError,
    require_local_evaluator_image,
    validate_repository_scenario_execution,
)
from agent_memory_lab.repository_scenario.validation import load_repository_scenario
from tests.unit.test_benchmark_suite_validation import write_suite_manifest
from tests.unit.test_repository_scenario_validation import write_minimal_scenario


class RecordingCommandRunner:
    def __init__(self, *, returncode: int = 0, stderr: str = "") -> None:
        self.returncode = returncode
        self.stderr = stderr
        self.calls: list[tuple[str, ...]] = []

    def __call__(
        self,
        arguments: tuple[str, ...],
        timeout: float | None,
    ) -> subprocess.CompletedProcess[str]:
        self.calls.append(arguments)
        return subprocess.CompletedProcess(arguments, self.returncode, "[]\n", self.stderr)


class RecordingEvaluationEnvironment(ExecutionEnvironment):
    def __init__(
        self,
        *,
        outcome: ObservationOutcome = ObservationOutcome.FAIL,
        guard_assets_verified: bool = True,
        evaluator_containers_removed: bool = True,
    ) -> None:
        self.outcome = outcome
        self.guard_assets_verified = guard_assets_verified
        self.evaluator_containers_removed = evaluator_containers_removed
        self.requests: list[EvaluationPhaseRequest] = []

    def open_coding_task_environment(self, request: object) -> object:
        raise AssertionError("executable scenario validation must not open an Agent environment")

    def run_evaluation_phase(
        self,
        request: EvaluationPhaseRequest,
    ) -> EvaluationPhaseExecution:
        self.requests.append(request)
        invocations = request.invocation_plan.invocations_for(request.phase)
        observations = tuple(
            Observation(
                invocation_id=invocation.invocation_id,
                test_id=invocation.guard_id,
                visibility=invocation.visibility,
                outcome=self.outcome,
                execution_state=ObservationExecutionState.COMPLETED,
                attribution=EvaluationAttribution.CANDIDATE,
            )
            for invocation in invocations
        )
        correctness = (
            TaskCorrectnessVerdict.PASS
            if all(observation.outcome is ObservationOutcome.PASS for observation in observations)
            else TaskCorrectnessVerdict.FAIL
        )
        parent = _phase_evidence(
            request,
            evidence_id=f"{request.snapshot_id}:phase-evidence",
            phase_instance_id=f"{request.snapshot_id}:phase",
            policy_field=DeadlinePolicyField.EVALUATION_PHASE,
        )
        children = tuple(
            _phase_evidence(
                request,
                evidence_id=f"{request.snapshot_id}:{invocation.invocation_id}:evidence",
                phase_instance_id=f"{request.snapshot_id}:{invocation.invocation_id}",
                policy_field=DeadlinePolicyField.EVALUATION_INVOCATION,
                parent=parent,
            )
            for invocation in invocations
        )
        result = EvaluationExecutionResult(
            private_result=PrivateEvaluationResult(
                snapshot=EvaluationSnapshot(
                    snapshot_id=request.snapshot_id,
                    phase=request.phase,
                    task_position=request.task_position,
                    attempt_number=request.attempt_number,
                    observations=observations,
                ),
                correctness=correctness,
                details=tuple(
                    PrivateTestDetail(invocation.invocation_id, "", "")
                    for invocation in invocations
                ),
            ),
            guard_assets_verified=self.guard_assets_verified,
            evaluator_containers_removed=self.evaluator_containers_removed,
            phase_evidence_id=parent.evidence_id,
            invocation_evidence_ids=tuple(child.evidence_id for child in children),
        )
        return EvaluationPhaseExecution(result, parent, children)


def _phase_evidence(
    request: EvaluationPhaseRequest,
    *,
    evidence_id: str,
    phase_instance_id: str,
    policy_field: DeadlinePolicyField,
    parent: LifecyclePhaseEvidence | None = None,
) -> LifecyclePhaseEvidence:
    resolved_timeout = policy_field.resolve(request.policies)
    parent_deadline = None if parent is None else parent.deadline_monotonic
    deadline = min(10.0 + resolved_timeout, parent_deadline or float("inf"))
    return LifecyclePhaseEvidence(
        evidence_id=evidence_id,
        phase_instance_id=phase_instance_id,
        task_position=request.task_position,
        policy_resolution_id=request.policy_resolution_id,
        policy_source=request.policies.source,
        policy_field=policy_field,
        resolved_timeout_seconds=resolved_timeout,
        started_monotonic=10.0,
        deadline_monotonic=deadline,
        ended_monotonic=11.0,
        actual_duration_seconds=1.0,
        termination_reason=LifecycleTerminationReason.COMPLETED,
        attribution=None,
        parent_phase_instance_id=None if parent is None else parent.phase_instance_id,
        parent_deadline_monotonic=parent_deadline,
    )


def _scenario_and_policies(tmp_path: Path):
    scenario_root = write_minimal_scenario(tmp_path / "scenario")
    attempt_guard = scenario_root / "public/visible_guards/test_attempt_only.py"
    attempt_guard.write_text("def test_attempt_only():\n    assert True\n", encoding="utf-8")
    manifest_path = scenario_root / "scenario.yaml"
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    manifest["authoritative_guards"].append(
        {
            "guard_id": "attempt-only",
            "visibility": "visible",
            "source_path": "public/visible_guards/test_attempt_only.py",
            "content_sha256": hashlib.sha256(attempt_guard.read_bytes()).hexdigest(),
            "evaluator_mount_path": "/authoritative/visible/test_attempt_only.py",
            "selector": "test_attempt_only.py::test_attempt_only",
            "role": "target",
            "flaky_policy": "stable",
            "expected_phase": "attempt",
        }
    )
    manifest_path.write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")
    scenario = load_repository_scenario(scenario_root)
    suite = load_benchmark_suite(write_suite_manifest(tmp_path / "suite.yaml"))
    return scenario, resolve_suite_policies(suite)


def test_local_evaluator_image_requires_an_exact_pinned_digest() -> None:
    runner = RecordingCommandRunner()

    for unsafe_reference in (
        "swe-chain:latest",
        "--format@sha256:" + "a" * 64,
    ):
        with pytest.raises(
            RepositoryScenarioExecutionValidationError,
            match="name@sha256:<64 lowercase hex>",
        ):
            require_local_evaluator_image(unsafe_reference, command_runner=runner)

    assert runner.calls == []


def test_local_evaluator_image_is_inspected_without_pull_or_build() -> None:
    runner = RecordingCommandRunner()
    image = "swe-chain@sha256:" + "a" * 64

    require_local_evaluator_image(image, command_runner=runner)

    assert runner.calls == [("docker", "image", "inspect", image)]


def test_local_evaluator_image_fails_closed_when_inspect_cannot_prove_presence() -> None:
    runner = RecordingCommandRunner(returncode=1, stderr="Cannot connect to the Docker daemon")
    image = "swe-chain@sha256:" + "a" * 64

    with pytest.raises(
        RepositoryScenarioExecutionValidationError,
        match="local evaluator image is unavailable",
    ):
        require_local_evaluator_image(image, command_runner=runner)

    assert runner.calls == [("docker", "image", "inspect", image)]


def test_execution_validation_runs_task_entry_and_attempt_with_all_planned_guards(
    tmp_path: Path,
) -> None:
    scenario, policies = _scenario_and_policies(tmp_path)
    environment = RecordingEvaluationEnvironment(outcome=ObservationOutcome.FAIL)

    validate_repository_scenario_execution(
        scenario=scenario,
        policies=policies,
        execution_environment=environment,
        work_root=tmp_path / "work",
    )

    assert [request.phase for request in environment.requests] == [
        EvaluationPhase.TASK_ENTRY,
        EvaluationPhase.ATTEMPT,
    ]
    assert [request.attempt_number for request in environment.requests] == [None, 1]
    assert [
        tuple(
            invocation.guard_id
            for invocation in request.invocation_plan.invocations_for(request.phase)
        )
        for request in environment.requests
    ] == [
        ("visible-answer",),
        ("visible-answer", "attempt-only"),
    ]
    assert all(request.policies is policies for request in environment.requests)
    assert all(request.candidate_snapshot.is_dir() for request in environment.requests)


def test_execution_validation_rejects_a_non_executable_guard_outcome(tmp_path: Path) -> None:
    scenario, policies = _scenario_and_policies(tmp_path)

    with pytest.raises(
        RepositoryScenarioExecutionValidationError,
        match="must finish as PASS or FAIL",
    ):
        validate_repository_scenario_execution(
            scenario=scenario,
            policies=policies,
            execution_environment=RecordingEvaluationEnvironment(outcome=ObservationOutcome.ERROR),
            work_root=tmp_path / "work",
        )


@pytest.mark.parametrize(
    ("guard_assets_verified", "evaluator_containers_removed", "message"),
    (
        (False, True, "verified guard assets"),
        (True, False, "container cleanup"),
    ),
)
def test_execution_validation_requires_verified_guards_and_container_cleanup(
    tmp_path: Path,
    guard_assets_verified: bool,
    evaluator_containers_removed: bool,
    message: str,
) -> None:
    scenario, policies = _scenario_and_policies(tmp_path)

    with pytest.raises(RepositoryScenarioExecutionValidationError, match=message):
        validate_repository_scenario_execution(
            scenario=scenario,
            policies=policies,
            execution_environment=RecordingEvaluationEnvironment(
                guard_assets_verified=guard_assets_verified,
                evaluator_containers_removed=evaluator_containers_removed,
            ),
            work_root=tmp_path / "work",
        )
