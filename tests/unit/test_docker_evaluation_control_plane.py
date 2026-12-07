from __future__ import annotations

import hashlib
import subprocess
import threading
import uuid
from dataclasses import replace
from pathlib import Path, PurePosixPath

import pytest

from agent_memory_lab.implementations.evaluators.pytest_evaluator import PytestEvaluator
from agent_memory_lab.implementations.evaluators.swebench_evaluator import SWEBenchEvaluator
from agent_memory_lab.implementations.execution.docker import (
    DockerExecutionEnvironment,
    DockerExecutionError,
    EvaluatorResourceProfile,
    RepositoryRevisionEvaluatorBinding,
)
from agent_memory_lab.execution.learning_operation_supervisor import (
    LearningOperationControlStep,
)
from agent_memory_lab.execution.learning_production_adapters import (
    DockerLearningEvaluationOperation,
)
from agent_memory_lab.interfaces.evaluator import Evaluator
from agent_memory_lab.models.benchmark import (
    AuthoritativeGuardDescriptor,
    ExpectedEvaluationPhase,
    FlakyPolicy,
    GuardRole,
    GuardVisibility,
    RepositoryTestPlan,
    RepositoryTestRunner,
    TaskRepositorySource,
)
from agent_memory_lab.models.evaluation import (
    EvaluationAttribution,
    EvaluationInvocation,
    EvaluationInvocationPlan,
    EvaluationPhase,
    EvaluationPhaseRequest,
    GuardAssetDivergence,
    TestOutcome as ObservationOutcome,
)
from agent_memory_lab.models.feedback import FeedbackPolicy
from agent_memory_lab.models.learning_feedback import EvaluationPartition
from agent_memory_lab.models.lifecycle import (
    DeadlinePolicyField,
    LifecycleTerminationReason,
)
from agent_memory_lab.models.outcomes import IncidentActor
from agent_memory_lab.models.policies import (
    AttemptPolicy,
    PhaseDeadlinePolicy,
    PolicySource,
    ResolvedPolicies,
)


class ScriptedDockerRunner:
    def __init__(
        self,
        *,
        fail_remove: bool = False,
        wait_times_out: bool = False,
        inspect_running: bool = False,
        clock: list[float] | None = None,
        advances: dict[str, float] | None = None,
        wait_exit_codes: list[int] | None = None,
    ) -> None:
        self.fail_remove = fail_remove
        self.wait_times_out = wait_times_out
        self.inspect_running = inspect_running
        self.clock = clock if clock is not None else [0.0]
        self.advances = advances or {}
        self.wait_exit_codes = wait_exit_codes or [0]
        self.wait_count = 0
        self.calls: list[tuple[str, ...]] = []

    def __call__(
        self, arguments: tuple[str, ...], timeout: float | None
    ) -> subprocess.CompletedProcess[str]:
        self.calls.append(arguments)
        operation = arguments[1]
        self.clock[0] += self.advances.get(operation, 0.0)
        if operation == "create":
            return subprocess.CompletedProcess(arguments, 0, "container-1\n", "")
        if operation == "start":
            return subprocess.CompletedProcess(arguments, 0, "container-1\n", "")
        if operation == "wait" and self.wait_times_out:
            self.clock[0] += float(timeout or 0.0)
            raise subprocess.TimeoutExpired(arguments, timeout)
        if operation == "wait":
            exit_code = self.wait_exit_codes[min(self.wait_count, len(self.wait_exit_codes) - 1)]
            self.wait_count += 1
            return subprocess.CompletedProcess(arguments, 0, f"{exit_code}\n", "")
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


class GuardInspectingDockerRunner(ScriptedDockerRunner):
    def __init__(self) -> None:
        super().__init__()
        self.materialized_guard_sha256: str | None = None

    def __call__(
        self, arguments: tuple[str, ...], timeout: float | None
    ) -> subprocess.CompletedProcess[str]:
        if arguments[1] == "create":
            authoritative_mount = next(
                arguments[index + 1]
                for index, argument in enumerate(arguments[:-1])
                if argument == "--mount" and "dst=/authoritative" in arguments[index + 1]
            )
            source_field = next(
                field for field in authoritative_mount.split(",") if field.startswith("src=")
            )
            materialized_guard = Path(source_field.removeprefix("src=")) / "visible/test_guard.py"
            with materialized_guard.open("rb") as stream:
                self.materialized_guard_sha256 = hashlib.file_digest(
                    stream,
                    "sha256",
                ).hexdigest()
        return super().__call__(arguments, timeout)


class CandidateInspectingDockerRunner(ScriptedDockerRunner):
    def __init__(self) -> None:
        super().__init__()
        self.test_source: str | None = None

    def __call__(
        self, arguments: tuple[str, ...], timeout: float | None
    ) -> subprocess.CompletedProcess[str]:
        if arguments[1] == "create":
            candidate_mount = next(
                arguments[index + 1]
                for index, argument in enumerate(arguments[:-1])
                if argument == "--mount" and "dst=/workspace" in arguments[index + 1]
            )
            source_field = next(
                field for field in candidate_mount.split(",") if field.startswith("src=")
            )
            self.test_source = (
                Path(source_field.removeprefix("src=")) / "tests/test_feature.py"
            ).read_text(encoding="utf-8")
        return super().__call__(arguments, timeout)


class UncertainEvaluatorCreateRunner:
    def __init__(
        self,
        *,
        clock: list[float],
        create_error: BaseException,
        cleanup_stderr: str = "",
    ) -> None:
        self.clock = clock
        self.create_error = create_error
        self.cleanup_stderr = cleanup_stderr
        self.calls: list[tuple[tuple[str, ...], float | None]] = []

    def __call__(
        self, arguments: tuple[str, ...], timeout: float | None
    ) -> subprocess.CompletedProcess[str]:
        self.calls.append((arguments, timeout))
        operation = arguments[1]
        if operation == "create":
            self.clock[0] = 3.0
            raise self.create_error
        if operation == "rm":
            return subprocess.CompletedProcess(
                arguments,
                1 if self.cleanup_stderr else 0,
                "",
                self.cleanup_stderr,
            )
        raise AssertionError(arguments)


class CreateOSErrorRunner:
    def __init__(self) -> None:
        self.operations: list[str] = []

    def __call__(
        self, arguments: tuple[str, ...], timeout: float | None
    ) -> subprocess.CompletedProcess[str]:
        del timeout
        operation = arguments[1]
        self.operations.append(operation)
        if operation == "create":
            raise OSError("Docker control plane disconnected")
        if operation == "rm":
            return subprocess.CompletedProcess(arguments, 0, "", "")
        raise AssertionError(arguments)


class BlockingEvaluatorRunner(ScriptedDockerRunner):
    def __init__(self) -> None:
        super().__init__()
        self.wait_started = threading.Event()
        self.removed = threading.Event()

    def __call__(
        self, arguments: tuple[str, ...], timeout: float | None
    ) -> subprocess.CompletedProcess[str]:
        if arguments[1] == "wait":
            self.calls.append(arguments)
            self.wait_started.set()
            assert self.removed.wait(timeout or 1.0)
            return subprocess.CompletedProcess(arguments, 1, "", "container removed")
        if arguments[1] == "rm":
            self.calls.append(arguments)
            self.removed.set()
            return subprocess.CompletedProcess(arguments, 0, "", "")
        return super().__call__(arguments, timeout)


class SequenceClock:
    def __init__(self, values: list[float]) -> None:
        self._values = iter(values)
        self._last = values[-1]

    def __call__(self) -> float:
        self._last = next(self._values, self._last)
        return self._last


class PartitionRecordingEvaluator(Evaluator):
    def __init__(self) -> None:
        self.partitions: list[EvaluationPartition | None] = []

    def build_process_arguments(
        self,
        guard: AuthoritativeGuardDescriptor,
        *,
        partition: EvaluationPartition | None = None,
    ) -> tuple[str, ...]:
        del guard
        self.partitions.append(partition)
        return ("true",)

    def classify_completed_process(
        self,
        exit_code: int,
        output: str,
        *,
        guard: AuthoritativeGuardDescriptor,
        partition: EvaluationPartition | None = None,
    ) -> ObservationOutcome:
        del output, guard, partition
        return ObservationOutcome.PASS if exit_code == 0 else ObservationOutcome.FAIL


def resolved_policies(deadlines: PhaseDeadlinePolicy) -> ResolvedPolicies:
    attempt_policy = AttemptPolicy(1, 5)
    return ResolvedPolicies(
        attempt_policy,
        deadlines,
        FeedbackPolicy.SANITIZED_FAILURE_FEEDBACK,
        attempt_policy,
        deadlines,
        PolicySource.SUITE_CANONICAL,
        True,
        True,
    )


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
    deadlines = PhaseDeadlinePolicy(2, 2, 1, 2, 1, 2, 2, 2)
    return EvaluationPhaseRequest(
        "attempt-1",
        EvaluationPhase.ATTEMPT,
        1,
        1,
        candidate,
        scenario,
        (guard,),
        EvaluationInvocationPlan.sequential((guard,)),
        "policy-1",
        resolved_policies(deadlines),
    )


def test_learning_evaluation_operation_cancels_stops_reaps_and_drains(
    tmp_path: Path,
) -> None:
    runner = BlockingEvaluatorRunner()
    cancellation = threading.Event()
    request = replace(
        evaluation_request(tmp_path),
        cancellation_signal=cancellation,
    )
    environment = DockerExecutionEnvironment(
        agent_image="unused",
        evaluator_image="pytest-image",
        evaluator=PytestEvaluator(),
        command_runner=runner,
        monotonic_clock=lambda: runner.clock[0],
    )
    operation = DockerLearningEvaluationOperation(
        execution_environment=environment,
        request=request,
    )

    class Sink:
        def completed(self, value):
            raise AssertionError("cancelled evaluator result must not be consumed")

        def failed(self):
            pass

    operation.start_async(Sink())
    assert runner.wait_started.wait(1)
    controls = (
        operation.begin_cancel(),
        operation.begin_stop(),
        operation.begin_reap(),
        operation.begin_drain(),
    )

    assert tuple(control.wait(1).step for control in controls) == tuple(
        LearningOperationControlStep
    )
    assert cancellation.is_set()
    assert environment.learning_evaluation_quiescent is True


def test_evaluator_removal_failure_is_infrastructure_not_pass(tmp_path: Path) -> None:
    runner = ScriptedDockerRunner(fail_remove=True)
    environment = DockerExecutionEnvironment(
        agent_image="unused",
        evaluator_image="pytest-image",
        evaluator=PytestEvaluator(),
        command_runner=runner,
        monotonic_clock=lambda: runner.clock[0],
    )

    execution = environment.run_evaluation_phase(evaluation_request(tmp_path))
    result = execution.result

    assert result.passed is False
    assert result.evaluator_containers_removed is False
    assert result.infrastructure_failure_reason == "evaluator container removal failed"
    assert (
        execution.invocation_evidence[0].termination_reason is LifecycleTerminationReason.COMPLETED
    )
    assert execution.invocation_evidence[0].attribution is None
    assert execution.phase_evidence.termination_reason is LifecycleTerminationReason.ERROR
    assert execution.phase_evidence.attribution is IncidentActor.INFRASTRUCTURE


def test_evaluator_uses_the_scenario_candidate_python_path(tmp_path: Path) -> None:
    request = evaluation_request(tmp_path)
    (request.candidate_snapshot / "src").mkdir()
    request = replace(request, candidate_python_path=PurePosixPath("src"))
    runner = ScriptedDockerRunner()
    environment = DockerExecutionEnvironment(
        agent_image="unused",
        evaluator_image="pytest-image",
        evaluator=PytestEvaluator(),
        command_runner=runner,
        monotonic_clock=lambda: runner.clock[0],
    )

    execution = environment.run_evaluation_phase(request)

    create = next(call for call in runner.calls if call[1] == "create")
    environment_values = tuple(
        create[index + 1] for index, argument in enumerate(create) if argument == "--env"
    )
    assert "PYTHONPATH=/workspace/src" in environment_values
    assert execution.result.passed is True


def test_docker_evaluation_preserves_target_regression_partition_through_execution(
    tmp_path: Path,
) -> None:
    request = evaluation_request(tmp_path)
    guard = request.authoritative_guards[0]
    request = replace(
        request,
        policies=resolved_policies(PhaseDeadlinePolicy(2, 2, 1, 3, 1, 2, 2, 2)),
        invocation_plan=EvaluationInvocationPlan(
            invocations=(
                EvaluationInvocation(
                    "guard:guard-1:target",
                    guard.guard_id,
                    guard.visibility,
                    1,
                    partition=EvaluationPartition.TARGET,
                ),
                EvaluationInvocation(
                    "guard:guard-1:regression",
                    guard.guard_id,
                    guard.visibility,
                    2,
                    partition=EvaluationPartition.REGRESSION,
                ),
            ),
            required_partitions=frozenset({GuardVisibility.VISIBLE}),
        ),
    )
    runner = ScriptedDockerRunner()
    evaluator = PartitionRecordingEvaluator()
    environment = DockerExecutionEnvironment(
        agent_image="unused",
        evaluator_image="partition-image",
        evaluator=evaluator,
        command_runner=runner,
        monotonic_clock=lambda: runner.clock[0],
    )

    execution = environment.run_evaluation_phase(request)

    assert evaluator.partitions == [
        EvaluationPartition.TARGET,
        EvaluationPartition.REGRESSION,
    ]
    assert [observation.partition for observation in execution.result.snapshot.observations] == [
        EvaluationPartition.TARGET,
        EvaluationPartition.REGRESSION,
    ]


def test_repository_revision_selects_exact_evaluator_image_and_resources(
    tmp_path: Path,
) -> None:
    request = replace(
        evaluation_request(tmp_path),
        repository_source=TaskRepositorySource(
            bundle_path=PurePosixPath("private/repository_bundles/repository.bundle"),
            content_sha256="a" * 64,
            revision="1" * 40,
            upstream_revision="2" * 40,
        ),
    )
    runner = ScriptedDockerRunner()
    environment = DockerExecutionEnvironment(
        agent_image="unused",
        evaluator_bindings=(
            RepositoryRevisionEvaluatorBinding(
                repository_revision="1" * 40,
                evaluator_image="pandas-image@sha256:" + "b" * 64,
                evaluator=PytestEvaluator(),
                resources=EvaluatorResourceProfile(
                    memory="4g",
                    tmpfs_size="1g",
                    pids_limit=512,
                ),
            ),
        ),
        command_runner=runner,
        monotonic_clock=lambda: runner.clock[0],
    )

    execution = environment.run_evaluation_phase(request)

    create = next(call for call in runner.calls if call[1] == "create")
    assert create[create.index("--memory") + 1] == "4g"
    assert create[create.index("--pids-limit") + 1] == "512"
    assert "/tmp:rw,noexec,nosuid,nodev,size=1g" in create
    assert "pandas-image@sha256:" + "b" * 64 in create
    assert execution.result.passed is True


def test_repository_revision_without_an_exact_evaluator_binding_fails_closed(
    tmp_path: Path,
) -> None:
    request = replace(
        evaluation_request(tmp_path),
        repository_source=TaskRepositorySource(
            bundle_path=PurePosixPath("private/repository_bundles/repository.bundle"),
            content_sha256="a" * 64,
            revision="3" * 40,
            upstream_revision="2" * 40,
        ),
    )
    runner = ScriptedDockerRunner()
    environment = DockerExecutionEnvironment(
        agent_image="unused",
        evaluator_bindings=(
            RepositoryRevisionEvaluatorBinding(
                repository_revision="1" * 40,
                evaluator_image="evaluator-image@sha256:" + "b" * 64,
                evaluator=PytestEvaluator(),
            ),
        ),
        command_runner=runner,
        monotonic_clock=lambda: runner.clock[0],
    )

    with pytest.raises(DockerExecutionError, match="no exact evaluator binding"):
        environment.run_evaluation_phase(request)

    assert runner.calls == []


def test_swebench_evaluation_mounts_a_private_authoritatively_patched_candidate(
    tmp_path: Path,
) -> None:
    request = evaluation_request(tmp_path)
    candidate = request.candidate_snapshot
    (candidate / "tests").mkdir()
    target = candidate / "tests/test_feature.py"
    target.write_text("BASE = True\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=candidate, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=candidate, check=True)
    subprocess.run(
        ["git", "config", "user.email", "test@example.invalid"],
        cwd=candidate,
        check=True,
    )
    subprocess.run(["git", "add", "--all"], cwd=candidate, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "base"], cwd=candidate, check=True)
    revision = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=candidate,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    bundle = request.scenario_bundle_root / "private/repository_bundles/repository.bundle"
    bundle.parent.mkdir(parents=True)
    subprocess.run(
        ["git", "bundle", "create", str(bundle), "--all"],
        cwd=candidate,
        check=True,
    )
    target.write_text("AGENT_TAMPERED = True\n", encoding="utf-8")
    patch = request.scenario_bundle_root / "private/hidden_tests/task.patch"
    patch.parent.mkdir(parents=True)
    patch.write_text(
        """diff --git a/tests/test_feature.py b/tests/test_feature.py
index f2c35d3..abb50b0 100644
--- a/tests/test_feature.py
+++ b/tests/test_feature.py
@@ -1 +1,2 @@
 BASE = True
+PATCHED = True
""",
        encoding="utf-8",
    )
    guard = AuthoritativeGuardDescriptor(
        "repository-tests",
        GuardVisibility.HIDDEN,
        PurePosixPath("private/hidden_tests/task.patch"),
        hashlib.sha256(patch.read_bytes()).hexdigest(),
        PurePosixPath("/authoritative/hidden/task.patch"),
        "task.patch",
        GuardRole.BOTH,
        FlakyPolicy.STABLE,
        ExpectedEvaluationPhase.ALL_SNAPSHOTS,
        repository_test=RepositoryTestPlan(
            RepositoryTestRunner.SWEBENCH_PYTEST,
            ("tests/test_feature.py::test_feature",),
        ),
    )
    request = replace(
        request,
        authoritative_guards=(guard,),
        invocation_plan=EvaluationInvocationPlan.sequential((guard,)),
        repository_source=TaskRepositorySource(
            bundle_path=PurePosixPath("private/repository_bundles/repository.bundle"),
            content_sha256=hashlib.sha256(bundle.read_bytes()).hexdigest(),
            revision=revision,
            upstream_revision=revision,
        ),
    )
    runner = CandidateInspectingDockerRunner()
    environment = DockerExecutionEnvironment(
        agent_image="unused",
        evaluator_image="swebench-image",
        evaluator=SWEBenchEvaluator(),
        command_runner=runner,
        monotonic_clock=lambda: runner.clock[0],
    )

    execution = environment.run_evaluation_phase(request)

    assert runner.test_source == "BASE = True\nPATCHED = True\n"
    assert target.read_text(encoding="utf-8") == "AGENT_TAMPERED = True\n"
    assert execution.result.passed is True


def test_evaluator_candidate_bind_source_rejects_mount_grammar_comma(
    tmp_path: Path,
) -> None:
    request = evaluation_request(tmp_path)
    unsafe_candidate = tmp_path / "candidate,readonly"
    request.candidate_snapshot.rename(unsafe_candidate)
    request = replace(request, candidate_snapshot=unsafe_candidate)
    runner = ScriptedDockerRunner()
    environment = DockerExecutionEnvironment(
        agent_image="unused",
        evaluator_image="pytest-image",
        evaluator=PytestEvaluator(),
        command_runner=runner,
        monotonic_clock=lambda: runner.clock[0],
    )

    with pytest.raises(DockerExecutionError, match="candidate bind source"):
        environment.run_evaluation_phase(request)

    assert runner.calls == []


def test_evaluator_create_timeout_uses_stable_identity_and_close_budget(
    tmp_path: Path,
) -> None:
    clock = [0.0]
    timeout = subprocess.TimeoutExpired(("docker", "create"), 2.0)
    runner = UncertainEvaluatorCreateRunner(clock=clock, create_error=timeout)
    environment = DockerExecutionEnvironment(
        agent_image="unused",
        evaluator_image="pytest-image",
        evaluator=PytestEvaluator(),
        command_runner=runner,
        monotonic_clock=lambda: clock[0],
    )

    execution = environment.run_evaluation_phase(evaluation_request(tmp_path))
    result = execution.result

    create, _ = runner.calls[0]
    container_name = create[create.index("--name") + 1]
    uuid.UUID(container_name.removeprefix("agent-memory-lab-evaluator-"))
    labels = [create[index + 1] for index, value in enumerate(create) if value == "--label"]
    assert "agent-memory-lab.managed=true" in labels
    assert f"agent-memory-lab.container-name={container_name}" in labels
    assert runner.calls[1] == (("docker", "rm", "-f", container_name), 2.0)
    assert result.passed is False
    assert result.evaluator_containers_removed is True
    assert result.infrastructure_failure_reason is not None
    assert execution.phase_evidence.policy_field is DeadlinePolicyField.EVALUATION_PHASE
    assert execution.phase_evidence.termination_reason is LifecycleTerminationReason.DEADLINE
    assert execution.phase_evidence.attribution is IncidentActor.INFRASTRUCTURE
    assert (
        execution.invocation_evidence[0].termination_reason is LifecycleTerminationReason.DEADLINE
    )
    assert execution.invocation_evidence[0].attribution is IncidentActor.INFRASTRUCTURE


def test_evaluator_uncertain_create_does_not_accept_one_absence_response(
    tmp_path: Path,
) -> None:
    clock = [0.0]
    timeout = subprocess.TimeoutExpired(("docker", "create"), 2.0)
    runner = UncertainEvaluatorCreateRunner(
        clock=clock,
        create_error=timeout,
        cleanup_stderr="Error response from daemon: No such container: evaluator",
    )
    environment = DockerExecutionEnvironment(
        agent_image="unused",
        evaluator_image="pytest-image",
        evaluator=PytestEvaluator(),
        command_runner=runner,
        monotonic_clock=lambda: clock[0],
    )

    execution = environment.run_evaluation_phase(evaluation_request(tmp_path))
    result = execution.result

    assert result.passed is False
    assert result.evaluator_containers_removed is False
    assert result.infrastructure_failure_reason is not None


def test_evaluator_create_oserror_attempts_bounded_cleanup(tmp_path: Path) -> None:
    clock = [0.0]
    runner = UncertainEvaluatorCreateRunner(
        clock=clock,
        create_error=OSError("Docker control plane disconnected"),
    )
    environment = DockerExecutionEnvironment(
        agent_image="unused",
        evaluator_image="pytest-image",
        evaluator=PytestEvaluator(),
        command_runner=runner,
        monotonic_clock=lambda: clock[0],
    )

    execution = environment.run_evaluation_phase(evaluation_request(tmp_path))
    result = execution.result

    assert [call[0][1] for call in runner.calls] == ["create", "rm"]
    assert runner.calls[1][1] == 2.0
    assert result.passed is False
    assert result.evaluator_containers_removed is True
    assert result.infrastructure_failure_reason is not None


def test_evaluator_failure_seals_from_one_end_clock_read_when_time_crosses_deadline(
    tmp_path: Path,
) -> None:
    runner = CreateOSErrorRunner()
    clock = SequenceClock([0.0, 0.0, 0.0, 0.0, 0.0, 0.9, 0.9, 1.1])
    environment = DockerExecutionEnvironment(
        agent_image="unused",
        evaluator_image="pytest-image",
        evaluator=PytestEvaluator(),
        command_runner=runner,
        monotonic_clock=clock,
    )

    execution = environment.run_evaluation_phase(evaluation_request(tmp_path))

    assert runner.operations == ["create", "rm"]
    assert execution.invocation_evidence[0].termination_reason is LifecycleTerminationReason.ERROR
    assert execution.invocation_evidence[0].attribution is IncidentActor.INFRASTRUCTURE
    assert execution.phase_evidence.termination_reason is LifecycleTerminationReason.ERROR
    assert execution.result.infrastructure_failure_reason is not None


def test_docker_wait_control_plane_timeout_is_not_candidate_timeout(tmp_path: Path) -> None:
    runner = ScriptedDockerRunner(wait_times_out=True, inspect_running=False)
    environment = DockerExecutionEnvironment(
        agent_image="unused",
        evaluator_image="pytest-image",
        evaluator=PytestEvaluator(),
        command_runner=runner,
        monotonic_clock=lambda: runner.clock[0],
    )

    execution = environment.run_evaluation_phase(evaluation_request(tmp_path))
    result = execution.result

    observation = result.snapshot.observations[0]
    assert observation.outcome is ObservationOutcome.NOT_RUN
    assert observation.attribution is EvaluationAttribution.INFRASTRUCTURE
    assert (
        execution.invocation_evidence[0].termination_reason is LifecycleTerminationReason.DEADLINE
    )
    assert execution.invocation_evidence[0].attribution is IncidentActor.INFRASTRUCTURE


def test_candidate_timeout_has_candidate_child_evidence_and_completed_parent(
    tmp_path: Path,
) -> None:
    runner = ScriptedDockerRunner(wait_times_out=True, inspect_running=True)
    environment = DockerExecutionEnvironment(
        agent_image="unused",
        evaluator_image="pytest-image",
        evaluator=PytestEvaluator(),
        command_runner=runner,
        monotonic_clock=lambda: runner.clock[0],
    )

    execution = environment.run_evaluation_phase(evaluation_request(tmp_path))

    observation = execution.result.snapshot.observations[0]
    assert observation.outcome is ObservationOutcome.TIMEOUT
    assert observation.attribution is EvaluationAttribution.CANDIDATE
    assert (
        execution.invocation_evidence[0].termination_reason is LifecycleTerminationReason.DEADLINE
    )
    assert execution.invocation_evidence[0].attribution is IncidentActor.CANDIDATE
    assert execution.phase_evidence.termination_reason is LifecycleTerminationReason.COMPLETED
    assert execution.phase_evidence.attribution is None


def test_candidate_timeout_keeps_candidate_child_when_teardown_fails(
    tmp_path: Path,
) -> None:
    runner = ScriptedDockerRunner(
        wait_times_out=True,
        inspect_running=True,
        fail_remove=True,
    )
    environment = DockerExecutionEnvironment(
        agent_image="unused",
        evaluator_image="pytest-image",
        evaluator=PytestEvaluator(),
        command_runner=runner,
        monotonic_clock=lambda: runner.clock[0],
    )

    execution = environment.run_evaluation_phase(evaluation_request(tmp_path))

    assert execution.result.evaluator_containers_removed is False
    assert execution.result.snapshot.observations[0].outcome is ObservationOutcome.TIMEOUT
    assert (
        execution.invocation_evidence[0].termination_reason is LifecycleTerminationReason.DEADLINE
    )
    assert execution.invocation_evidence[0].attribution is IncidentActor.CANDIDATE
    assert execution.phase_evidence.termination_reason is LifecycleTerminationReason.ERROR
    assert execution.phase_evidence.attribution is IncidentActor.INFRASTRUCTURE


def test_guard_divergence_carries_sealed_evaluation_phase_evidence(tmp_path: Path) -> None:
    request = evaluation_request(tmp_path)
    guard_source = request.scenario_bundle_root / Path(
        *request.authoritative_guards[0].source_path.parts
    )
    guard_source.write_text("tampered = True\n", encoding="utf-8")
    environment = DockerExecutionEnvironment(
        agent_image="unused",
        evaluator_image="pytest-image",
        evaluator=PytestEvaluator(),
    )

    with pytest.raises(GuardAssetDivergence) as raised:
        environment.run_evaluation_phase(request)

    assert len(raised.value.lifecycle_evidence) == 1
    evidence = raised.value.lifecycle_evidence[0]
    assert evidence.phase_instance_id == "attempt-1:evaluation"
    assert evidence.termination_reason is LifecycleTerminationReason.ERROR
    assert evidence.attribution is IncidentActor.BENCHMARK


def test_guard_verification_and_copy_do_not_reopen_the_source_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    request = evaluation_request(tmp_path)
    guard = request.authoritative_guards[0]
    source = request.scenario_bundle_root / Path(*guard.source_path.parts)
    real_read_bytes = Path.read_bytes

    def replace_after_separate_hash(observed_path: Path) -> bytes:
        content = real_read_bytes(observed_path)
        if observed_path == source:
            source.write_bytes(b"def test_guard():\n    assert False\n")
        return content

    monkeypatch.setattr(Path, "read_bytes", replace_after_separate_hash)
    runner = GuardInspectingDockerRunner()
    environment = DockerExecutionEnvironment(
        agent_image="unused",
        evaluator_image="pytest-image",
        evaluator=PytestEvaluator(),
        command_runner=runner,
        monotonic_clock=lambda: runner.clock[0],
    )

    environment.run_evaluation_phase(request)

    assert runner.materialized_guard_sha256 == guard.content_sha256


def test_guard_materialization_rejects_a_symbolic_link_source(tmp_path: Path) -> None:
    request = evaluation_request(tmp_path)
    guard = request.authoritative_guards[0]
    source = request.scenario_bundle_root / Path(*guard.source_path.parts)
    real_source = source.with_name("real_guard.py")
    source.rename(real_source)
    source.symlink_to(real_source.name)
    runner = ScriptedDockerRunner()
    environment = DockerExecutionEnvironment(
        agent_image="unused",
        evaluator_image="pytest-image",
        evaluator=PytestEvaluator(),
        command_runner=runner,
        monotonic_clock=lambda: runner.clock[0],
    )

    with pytest.raises(GuardAssetDivergence, match="unavailable"):
        environment.run_evaluation_phase(request)

    assert runner.calls == []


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

    execution = environment.run_evaluation_phase(evaluation_request(tmp_path))
    result = execution.result

    assert result.passed is False
    assert result.snapshot.observations[0].outcome is ObservationOutcome.NOT_RUN
    assert result.infrastructure_failure_reason == "evaluation invocation deadline expired"


def test_visible_failure_does_not_gate_the_hidden_partition(tmp_path: Path) -> None:
    request = evaluation_request(tmp_path)
    hidden_source = request.scenario_bundle_root / "private/hidden_tests/test_hidden.py"
    hidden_source.parent.mkdir(parents=True)
    hidden_source.write_text("def test_hidden():\n    assert True\n", encoding="utf-8")
    hidden = AuthoritativeGuardDescriptor(
        "guard-hidden",
        GuardVisibility.HIDDEN,
        PurePosixPath("private/hidden_tests/test_hidden.py"),
        hashlib.sha256(hidden_source.read_bytes()).hexdigest(),
        PurePosixPath("/authoritative/hidden/test_hidden.py"),
        "test_hidden.py::test_hidden",
        GuardRole.BOTH,
        FlakyPolicy.STABLE,
        ExpectedEvaluationPhase.ALL_SNAPSHOTS,
    )
    guards = (*request.authoritative_guards, hidden)
    request = replace(
        request,
        authoritative_guards=guards,
        invocation_plan=EvaluationInvocationPlan.sequential(guards),
        policies=resolved_policies(PhaseDeadlinePolicy(2, 2, 1, 4, 1, 2, 2, 2)),
    )
    runner = ScriptedDockerRunner(wait_exit_codes=[1, 0])
    environment = DockerExecutionEnvironment(
        agent_image="unused",
        evaluator_image="pytest-image",
        evaluator=PytestEvaluator(),
        command_runner=runner,
        monotonic_clock=lambda: runner.clock[0],
    )

    execution = environment.run_evaluation_phase(request)
    result = execution.result

    assert [observation.outcome for observation in result.snapshot.observations] == [
        ObservationOutcome.FAIL,
        ObservationOutcome.PASS,
    ]
    assert runner.wait_count == 2
