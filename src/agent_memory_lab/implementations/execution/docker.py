"""Docker-backed CodingTask leases and isolated evaluator invocations."""

from __future__ import annotations

import hashlib
import hmac
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from enum import Enum
from pathlib import Path, PurePosixPath

from agent_memory_lab.interfaces.evaluator import Evaluator
from agent_memory_lab.interfaces.execution_environment import (
    CodingTaskEnvironment,
    ExecutionEnvironment,
    ExecutionEnvironmentError,
)
from agent_memory_lab.interfaces.transport import AgentProcessTransport
from agent_memory_lab.models.agent import AgentProcessRequest, AgentProcessResult
from agent_memory_lab.models.benchmark import AuthoritativeGuardDescriptor, FlakyPolicy
from agent_memory_lab.models.evaluation import (
    EvaluationAttribution,
    EvaluationExecutionResult,
    EvaluationPhaseRequest,
    EvaluationSnapshot,
    GuardAssetDivergence,
    PrivateEvaluationResult,
    PrivateTestDetail,
    TaskCorrectnessVerdict,
    TestExecutionState,
    TestObservation,
    TestOutcome,
)
from agent_memory_lab.models.execution import (
    OpenAgentPhaseRequest,
    OpenCodingTaskEnvironmentRequest,
    OpenFinalizationPhaseRequest,
)

CommandRunner = Callable[[tuple[str, ...], float | None], subprocess.CompletedProcess[str]]


class DockerExecutionError(ExecutionEnvironmentError):
    pass


class _InvocationInfrastructureFailure(RuntimeError):
    pass


def _subprocess_runner(
    arguments: tuple[str, ...], timeout: float | None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        arguments,
        capture_output=True,
        text=True,
        check=False,
        timeout=timeout,
    )


class DockerExecutionEnvironment(ExecutionEnvironment):
    def __init__(
        self,
        *,
        agent_image: str,
        evaluator_image: str,
        evaluator: Evaluator,
        command_runner: CommandRunner = _subprocess_runner,
        monotonic_clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if not agent_image or not evaluator_image:
            raise ValueError("Docker image names must not be empty")
        self._agent_image = agent_image
        self._evaluator_image = evaluator_image
        self._evaluator = evaluator
        self._run_command = command_runner
        self._monotonic_clock = monotonic_clock

    def open_coding_task_environment(
        self, request: OpenCodingTaskEnvironmentRequest
    ) -> CodingTaskEnvironment:
        candidate_source = request.candidate_source.resolve()
        if not candidate_source.is_dir():
            raise DockerExecutionError("candidate source must be an existing directory")
        return _DockerCodingTaskEnvironment(
            candidate_source=candidate_source,
            image=self._agent_image,
            command_runner=self._run_command,
        )

    def run_evaluation_phase(self, request: EvaluationPhaseRequest) -> EvaluationExecutionResult:
        candidate = request.candidate_snapshot.resolve()
        scenario_root = request.scenario_bundle_root.resolve()
        if not candidate.is_dir():
            raise DockerExecutionError("candidate snapshot must be an existing directory")
        if not scenario_root.is_dir():
            raise DockerExecutionError("scenario bundle must be an existing directory")
        invocations = request.invocation_plan.invocations_for(request.phase)
        if not invocations:
            raise DockerExecutionError("evaluation phase has no required invocations")
        request.phase_deadline_policy.validate_sequential_evaluation(
            request.invocation_plan.required_invocation_count
        )
        guards = {guard.guard_id: guard for guard in request.authoritative_guards}
        phase_deadline = (
            self._monotonic_clock() + request.phase_deadline_policy.evaluation_phase_timeout_seconds
        )
        observations: list[TestObservation] = []
        details: list[PrivateTestDetail] = []
        infrastructure_reason: str | None = None
        containers_removed = True

        with tempfile.TemporaryDirectory(prefix="agent-memory-lab-guards-") as overlay_raw:
            overlay = Path(overlay_raw)
            self._materialize_verified_guards(scenario_root, guards.values(), overlay)
            for index, invocation in enumerate(invocations):
                remaining = phase_deadline - self._monotonic_clock()
                if remaining <= 0:
                    infrastructure_reason = "evaluation phase deadline expired"
                    observations.extend(
                        self._not_run_observations(invocations[index:], infrastructure_reason)
                    )
                    break
                observation, detail, removed, failure = self._run_guard_invocation(
                    candidate=candidate,
                    guard_overlay=overlay,
                    guard=guards[invocation.guard_id],
                    invocation_id=invocation.invocation_id,
                    invocation_timeout=float(
                        request.phase_deadline_policy.evaluation_invocation_timeout_seconds
                    ),
                    phase_deadline=phase_deadline,
                    removal_timeout=float(
                        request.phase_deadline_policy.environment_close_timeout_seconds
                    ),
                )
                observations.append(observation)
                details.append(detail)
                containers_removed = containers_removed and removed
                if not removed and failure is None:
                    failure = "evaluator container removal failed"
                if failure is not None:
                    infrastructure_reason = failure
                    observations.extend(
                        self._not_run_observations(invocations[index + 1 :], failure)
                    )
                    break

        scored_observations = tuple(
            observation
            for observation in observations
            if guards[observation.test_id].flaky_policy is FlakyPolicy.STABLE
        )
        if infrastructure_reason is not None:
            correctness = TaskCorrectnessVerdict.INFRASTRUCTURE_FAILURE
        elif scored_observations and all(
            observation.outcome is TestOutcome.PASS for observation in scored_observations
        ):
            correctness = TaskCorrectnessVerdict.PASS
        else:
            correctness = TaskCorrectnessVerdict.FAIL
        snapshot = EvaluationSnapshot(
            snapshot_id=request.snapshot_id,
            phase=request.phase,
            task_position=request.task_position,
            attempt_number=request.attempt_number,
            observations=tuple(observations),
        )
        return EvaluationExecutionResult(
            private_result=PrivateEvaluationResult(
                snapshot=snapshot,
                correctness=correctness,
                details=tuple(details),
            ),
            guard_assets_verified=True,
            evaluator_containers_removed=containers_removed,
            infrastructure_failure_reason=infrastructure_reason,
        )

    def _materialize_verified_guards(
        self,
        scenario_root: Path,
        guards: Iterable[AuthoritativeGuardDescriptor],
        overlay: Path,
    ) -> None:
        for guard in guards:
            source = (scenario_root / Path(*guard.source_path.parts)).resolve()
            if not source.is_relative_to(scenario_root) or not source.is_file():
                raise GuardAssetDivergence(
                    f"authoritative guard source is unavailable: {guard.guard_id}"
                )
            actual_hash = hashlib.sha256(source.read_bytes()).hexdigest()
            if not hmac.compare_digest(actual_hash, guard.content_sha256):
                raise GuardAssetDivergence(f"authoritative guard hash changed: {guard.guard_id}")
            required_mount_root = PurePosixPath("/authoritative") / guard.visibility.value
            if not guard.evaluator_mount_path.is_relative_to(required_mount_root):
                raise GuardAssetDivergence(
                    f"authoritative guard mount escaped its partition: {guard.guard_id}"
                )
            relative_mount = guard.evaluator_mount_path.relative_to("/")
            target = overlay / Path(*relative_mount.relative_to("authoritative").parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
            target.chmod(0o444)

    def _run_guard_invocation(
        self,
        *,
        candidate: Path,
        guard_overlay: Path,
        guard: AuthoritativeGuardDescriptor,
        invocation_id: str,
        invocation_timeout: float,
        phase_deadline: float,
        removal_timeout: float,
    ) -> tuple[TestObservation, PrivateTestDetail, bool, str | None]:
        container_id: str | None = None
        removed = True
        try:
            created = self._run_command(
                self._evaluator_create_command(candidate, guard_overlay, guard),
                min(self._remaining_phase_seconds(phase_deadline), invocation_timeout),
            )
            if created.returncode != 0 or not created.stdout.strip():
                reason = created.stderr.strip() or "evaluator container creation failed"
                raise _InvocationInfrastructureFailure(reason)
            container_id = created.stdout.strip()
            started = self._run_command(
                ("docker", "start", container_id),
                min(self._remaining_phase_seconds(phase_deadline), invocation_timeout),
            )
            if started.returncode != 0:
                reason = started.stderr.strip() or "evaluator container start failed"
                raise _InvocationInfrastructureFailure(reason)
            phase_remaining = self._remaining_phase_seconds(phase_deadline)
            parent_deadline_is_tighter = phase_remaining < invocation_timeout
            wait_timeout = min(invocation_timeout, phase_remaining)
            try:
                waited = self._run_command(("docker", "wait", container_id), wait_timeout)
            except subprocess.TimeoutExpired:
                if parent_deadline_is_tighter:
                    raise _InvocationInfrastructureFailure(
                        "evaluation phase deadline expired during invocation"
                    )
                if not self._container_is_still_running(
                    container_id, phase_deadline=phase_deadline
                ):
                    raise _InvocationInfrastructureFailure("evaluator wait control plane timed out")
                invocation_result = (
                    TestObservation(
                        invocation_id,
                        guard.guard_id,
                        guard.visibility,
                        TestOutcome.TIMEOUT,
                        TestExecutionState.TIMED_OUT,
                        EvaluationAttribution.CANDIDATE,
                    ),
                    PrivateTestDetail(invocation_id, "", "candidate invocation timed out"),
                    None,
                )
            else:
                if waited.returncode != 0:
                    raise _InvocationInfrastructureFailure(
                        waited.stderr.strip() or "evaluator wait failed"
                    )
                try:
                    exit_code = int(waited.stdout.strip())
                except ValueError as error:
                    raise _InvocationInfrastructureFailure(
                        "evaluator returned an invalid process exit code"
                    ) from error
                logs = self._run_command(
                    ("docker", "logs", container_id),
                    self._remaining_phase_seconds(phase_deadline),
                )
                if logs.returncode != 0:
                    raise _InvocationInfrastructureFailure(
                        logs.stderr.strip() or "evaluator logs were unavailable"
                    )
                output = f"{logs.stdout}\n{logs.stderr}"
                outcome = self._evaluator.classify_completed_process(exit_code, output)
                invocation_result = (
                    TestObservation(
                        invocation_id,
                        guard.guard_id,
                        guard.visibility,
                        outcome,
                        TestExecutionState.COMPLETED,
                        EvaluationAttribution.CANDIDATE,
                    ),
                    PrivateTestDetail(invocation_id, logs.stdout, logs.stderr),
                    None,
                )
        except _InvocationInfrastructureFailure as error:
            invocation_result = self._infrastructure_invocation_result(
                invocation_id, guard, str(error)
            )
        except subprocess.TimeoutExpired:
            reason = "evaluator control-plane operation timed out"
            invocation_result = self._infrastructure_invocation_result(invocation_id, guard, reason)
        finally:
            if container_id is not None:
                phase_remaining = max(0.1, phase_deadline - self._monotonic_clock())
                removed = self._remove_container(
                    container_id, min(removal_timeout, phase_remaining)
                )
        observation, detail, failure = invocation_result
        if failure is None and self._monotonic_clock() > phase_deadline:
            failure = "evaluation phase deadline expired"
        return observation, detail, removed, failure

    def _remaining_phase_seconds(self, phase_deadline: float) -> float:
        remaining = phase_deadline - self._monotonic_clock()
        if remaining <= 0:
            raise _InvocationInfrastructureFailure("evaluation phase deadline expired")
        return remaining

    def _container_is_still_running(self, container_id: str, *, phase_deadline: float) -> bool:
        try:
            inspected = self._run_command(
                (
                    "docker",
                    "inspect",
                    "--format",
                    "{{.State.Running}} {{.State.ExitCode}}",
                    container_id,
                ),
                self._remaining_phase_seconds(phase_deadline),
            )
        except (subprocess.TimeoutExpired, _InvocationInfrastructureFailure):
            return False
        if inspected.returncode != 0:
            return False
        parts = inspected.stdout.strip().split()
        return len(parts) == 2 and parts[0] == "true"

    def _evaluator_create_command(
        self,
        candidate: Path,
        guard_overlay: Path,
        guard: AuthoritativeGuardDescriptor,
    ) -> tuple[str, ...]:
        return (
            "docker",
            "create",
            "--pull=never",
            "--network",
            "none",
            "--read-only",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--pids-limit",
            "128",
            "--memory",
            "512m",
            "--tmpfs",
            "/tmp:rw,noexec,nosuid,nodev,size=64m",
            "--mount",
            f"type=bind,src={candidate},dst=/workspace,readonly",
            "--mount",
            f"type=bind,src={guard_overlay},dst=/authoritative,readonly",
            "--workdir",
            "/workspace",
            "--env",
            "PYTHONPATH=/workspace",
            "--env",
            "PYTHONDONTWRITEBYTECODE=1",
            "--env",
            "PYTEST_DISABLE_PLUGIN_AUTOLOAD=1",
            self._evaluator_image,
            *self._evaluator.build_process_arguments(guard),
        )

    def _infrastructure_invocation_result(
        self, invocation_id: str, guard: AuthoritativeGuardDescriptor, reason: str
    ) -> tuple[TestObservation, PrivateTestDetail, str]:
        return (
            TestObservation(
                invocation_id,
                guard.guard_id,
                guard.visibility,
                TestOutcome.NOT_RUN,
                TestExecutionState.NOT_RUN,
                EvaluationAttribution.INFRASTRUCTURE,
            ),
            PrivateTestDetail(invocation_id, "", reason),
            reason,
        )

    def _not_run_observations(self, invocations, reason: str) -> tuple[TestObservation, ...]:
        del reason
        return tuple(
            TestObservation(
                invocation.invocation_id,
                invocation.guard_id,
                invocation.visibility,
                TestOutcome.NOT_RUN,
                TestExecutionState.NOT_RUN,
                EvaluationAttribution.INFRASTRUCTURE,
            )
            for invocation in invocations
        )

    def _remove_container(self, container_id: str, timeout: float = 5.0) -> bool:
        try:
            removed = self._run_command(("docker", "rm", "-f", container_id), timeout)
        except subprocess.TimeoutExpired:
            return False
        return removed.returncode == 0


class _LeaseState(str, Enum):
    QUIESCENT = "quiescent"
    ACTIVE = "active"
    REVOKING = "revoking"
    CLOSED = "closed"


class _DockerAgentProcessTransport(AgentProcessTransport):
    def __init__(
        self,
        *,
        container_id: str,
        timeout_seconds: float,
        command_runner: CommandRunner,
    ) -> None:
        self._container_id = container_id
        self._timeout_seconds = timeout_seconds
        self._run_command = command_runner
        self._accepting = True
        self.active_request_count = 0

    def execute_agent_process(self, request: AgentProcessRequest) -> AgentProcessResult:
        if not self._accepting:
            raise DockerExecutionError("execution lease is revoking and rejects new requests")
        workdir = PurePosixPath("/workspace") / request.working_directory
        if not workdir.is_relative_to(PurePosixPath("/workspace")):
            raise DockerExecutionError("working directory escapes candidate workspace")
        command = ["docker", "exec", "--workdir", str(workdir)]
        for name, value in request.environment:
            command.extend(("--env", f"{name}={value}"))
        command.extend((self._container_id, *request.arguments))
        self.active_request_count += 1
        try:
            result = self._run_command(tuple(command), self._timeout_seconds)
        except subprocess.TimeoutExpired as error:
            raise DockerExecutionError("agent process exceeded its phase deadline") from error
        finally:
            self.active_request_count -= 1
        return AgentProcessResult(result.returncode, result.stdout, result.stderr)

    def revoke(self) -> None:
        self._accepting = False
        if self.active_request_count != 0:
            raise DockerExecutionError("cannot seal lease with active requests")


class _DockerCodingTaskEnvironment(CodingTaskEnvironment):
    def __init__(
        self,
        *,
        candidate_source: Path,
        image: str,
        command_runner: CommandRunner,
    ) -> None:
        self._candidate_source = candidate_source
        self._image = image
        self._run_command = command_runner
        self._state = _LeaseState.QUIESCENT
        self._environment_close_timeout = 30.0
        self._agent_container_id = self._create_container(candidate_read_only=False)
        self._agent_container_paused = False
        self._destruction_proven = False

    @contextmanager
    def agent_phase(self, request: OpenAgentPhaseRequest) -> Iterator[AgentProcessTransport]:
        self._require_quiescent()
        self._environment_close_timeout = float(
            request.phase_deadline_policy.environment_close_timeout_seconds
        )
        close_timeout = float(request.phase_deadline_policy.agent_phase_close_timeout_seconds)
        if self._agent_container_paused:
            try:
                resumed = self._run_command(
                    ("docker", "unpause", self._agent_container_id), close_timeout
                )
            except subprocess.TimeoutExpired as error:
                self._force_close_after_barrier_failure()
                raise DockerExecutionError("CodingTask container resume timed out") from error
            if resumed.returncode != 0:
                self._force_close_after_barrier_failure()
                raise DockerExecutionError("failed to resume CodingTask container")
            self._agent_container_paused = False
        transport = _DockerAgentProcessTransport(
            container_id=self._agent_container_id,
            timeout_seconds=float(request.attempt_policy.agent_phase_timeout_seconds),
            command_runner=self._run_command,
        )
        self._state = _LeaseState.ACTIVE
        try:
            yield transport
        finally:
            self._state = _LeaseState.REVOKING
            try:
                transport.revoke()
            except DockerExecutionError:
                self._force_close_after_barrier_failure()
                raise
            try:
                paused = self._run_command(
                    ("docker", "pause", self._agent_container_id), close_timeout
                )
            except subprocess.TimeoutExpired as error:
                self._force_close_after_barrier_failure()
                raise DockerExecutionError("Agent phase close barrier timed out") from error
            if paused.returncode != 0:
                self._force_close_after_barrier_failure()
                raise DockerExecutionError("Agent phase close barrier failed")
            self._agent_container_paused = True
            self._state = _LeaseState.QUIESCENT

    @contextmanager
    def finalization_phase(
        self, request: OpenFinalizationPhaseRequest
    ) -> Iterator[AgentProcessTransport]:
        self._require_quiescent()
        if not self._agent_container_paused:
            raise DockerExecutionError("finalization requires a successfully revoked Agent phase")
        self._environment_close_timeout = float(
            request.phase_deadline_policy.environment_close_timeout_seconds
        )
        container_id = self._create_container(candidate_read_only=True)
        transport = _DockerAgentProcessTransport(
            container_id=container_id,
            timeout_seconds=float(request.phase_deadline_policy.finalization_timeout_seconds),
            command_runner=self._run_command,
        )
        self._state = _LeaseState.ACTIVE
        try:
            yield transport
        finally:
            self._state = _LeaseState.REVOKING
            try:
                transport.revoke()
            except DockerExecutionError:
                self._force_close_after_barrier_failure(extra_container_id=container_id)
                raise
            if not self._remove_container(container_id):
                self._force_close_after_barrier_failure(extra_container_id=container_id)
                raise DockerExecutionError("failed to remove finalization container")
            self._state = _LeaseState.QUIESCENT

    def close(self) -> None:
        if self._state is _LeaseState.CLOSED:
            if not self._destruction_proven:
                raise DockerExecutionError("environment destruction was not proven")
            return
        if self._state is not _LeaseState.QUIESCENT:
            raise DockerExecutionError("environment can only close from quiescent state")
        if not self._remove_container(self._agent_container_id):
            raise DockerExecutionError("failed to remove CodingTask container")
        self._destruction_proven = True
        self._state = _LeaseState.CLOSED

    def _create_container(self, *, candidate_read_only: bool) -> str:
        mount = f"type=bind,src={self._candidate_source},dst=/workspace"
        if candidate_read_only:
            mount = f"{mount},readonly"
        command = (
            "docker",
            "create",
            "--pull=never",
            "--network",
            "none",
            "--read-only",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--pids-limit",
            "128",
            "--memory",
            "512m",
            "--tmpfs",
            "/tmp:rw,noexec,nosuid,nodev,size=64m",
            "--tmpfs",
            "/home/agent:rw,nosuid,nodev,size=64m",
            "--mount",
            mount,
            "--workdir",
            "/workspace",
            "--env",
            "HOME=/home/agent",
            "--env",
            "PYTHONDONTWRITEBYTECODE=1",
            self._image,
            "python",
            "-c",
            "import time; time.sleep(86400)",
        )
        created = self._run_command(command, self._environment_close_timeout)
        if created.returncode != 0 or not created.stdout.strip():
            raise DockerExecutionError(
                created.stderr.strip() or "failed to create CodingTask container"
            )
        container_id = created.stdout.strip()
        started = self._run_command(
            ("docker", "start", container_id), self._environment_close_timeout
        )
        if started.returncode != 0:
            self._remove_container(container_id)
            raise DockerExecutionError(
                started.stderr.strip() or "failed to start CodingTask container"
            )
        return container_id

    def _remove_container(self, container_id: str) -> bool:
        try:
            removed = self._run_command(
                ("docker", "rm", "-f", container_id), self._environment_close_timeout
            )
        except subprocess.TimeoutExpired:
            return False
        return removed.returncode == 0

    def _force_close_after_barrier_failure(self, *, extra_container_id: str | None = None) -> None:
        extra_removed = (
            True if extra_container_id is None else self._remove_container(extra_container_id)
        )
        agent_removed = self._remove_container(self._agent_container_id)
        self._destruction_proven = extra_removed and agent_removed
        self._state = _LeaseState.CLOSED

    def _require_quiescent(self) -> None:
        if self._state is not _LeaseState.QUIESCENT:
            raise DockerExecutionError("CodingTask environment is not quiescent")
