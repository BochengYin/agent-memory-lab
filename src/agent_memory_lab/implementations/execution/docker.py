"""Docker-backed CodingTask leases and isolated evaluator invocations."""

from __future__ import annotations

import hashlib
import hmac
import shutil
import signal
import subprocess
import tempfile
import threading
import time
import uuid
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from enum import Enum
from pathlib import Path, PurePosixPath

from agent_memory_lab.execution.host_deadline import (
    HostDeadlineControlError,
    HostDeadlineExpired,
    interrupt_at_host_deadline,
    require_host_deadline_interrupt_support,
)
from agent_memory_lab.execution.lifecycle_deadline import LifecycleDeadlineTracker
from agent_memory_lab.interfaces.evaluator import Evaluator
from agent_memory_lab.interfaces.execution_environment import (
    AgentPhaseDeadlineExceeded,
    AgentProcessDeadlineExceeded,
    CodingTaskEnvironment,
    CodingTaskEnvironmentOpenError,
    ExecutionEnvironment,
    ExecutionEnvironmentError,
    FinalizationDeadlineExceeded,
)
from agent_memory_lab.interfaces.transport import (
    AgentPhaseLease,
    AgentProcessTransport,
    FinalizationPhaseLease,
)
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
    AgentPhaseEvidence,
    AgentPhaseExitReason,
    AgentPhaseUsageEvidence,
    AgentProcessTranscriptEntry,
    AttemptGrantState,
    HarnessMemoryMountBinding,
    OpenAgentPhaseRequest,
    OpenCodingTaskEnvironmentRequest,
    OpenFinalizationPhaseRequest,
)
from agent_memory_lab.models.lifecycle import (
    DeadlinePolicyField,
    LifecyclePhaseEvidence,
    LifecycleTerminationReason,
)
from agent_memory_lab.models.lifecycle_execution import (
    EnvironmentCloseResult,
    EvaluationPhaseExecution,
)
from agent_memory_lab.models.outcomes import IncidentActor
from agent_memory_lab.models.policies import ResolvedPolicies
from agent_memory_lab.models.run_records import (
    EnvironmentCloseEvidence,
    EnvironmentResourceDisposition,
)

CommandRunner = Callable[[tuple[str, ...], float | None], subprocess.CompletedProcess[str]]


class DockerExecutionError(ExecutionEnvironmentError):
    pass


class _AgentPhaseDeadlineInterrupt(BaseException):
    pass


class _FinalizationPhaseDeadlineExceeded(FinalizationDeadlineExceeded):
    """A finalization deadline proven by this execution environment."""


class _InvocationInfrastructureFailure(RuntimeError):
    pass


class _InvocationDeadlineExpired(_InvocationInfrastructureFailure):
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


def _timeout_stream_text(value: str | bytes | None) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value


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
            raise CodingTaskEnvironmentOpenError(
                "candidate source must be an existing directory",
                resource_disposition=EnvironmentResourceDisposition.NOT_CREATED,
            )
        visible_guard_root = None
        if request.visible_guard_root is not None:
            visible_guard_root = request.visible_guard_root.resolve()
            if not visible_guard_root.is_dir():
                raise CodingTaskEnvironmentOpenError(
                    "visible guard root must be an existing directory",
                    resource_disposition=EnvironmentResourceDisposition.NOT_CREATED,
                )
        memory_mount_bindings = self._resolve_memory_mount_bindings(
            request.memory_mount_bindings,
            candidate_source=candidate_source,
        )
        return _DockerCodingTaskEnvironment(
            candidate_source=candidate_source,
            visible_guard_root=visible_guard_root,
            memory_mount_bindings=memory_mount_bindings,
            image=self._agent_image,
            command_runner=self._run_command,
            monotonic_clock=self._monotonic_clock,
            task_position=request.task_position,
            policy_resolution_id=request.policy_resolution_id,
            policies=request.policies,
        )

    @staticmethod
    def _resolve_memory_mount_bindings(
        bindings: tuple[HarnessMemoryMountBinding, ...],
        *,
        candidate_source: Path,
    ) -> tuple[HarnessMemoryMountBinding, ...]:
        resolved: list[HarnessMemoryMountBinding] = []
        for binding in bindings:
            try:
                if binding.host_source.is_symlink():
                    raise OSError("symbolic-link sources are not allowed")
                source = binding.host_source.resolve(strict=True)
            except OSError as error:
                raise CodingTaskEnvironmentOpenError(
                    "memory mount source must be an existing real file or directory",
                    resource_disposition=EnvironmentResourceDisposition.NOT_CREATED,
                ) from error
            if "," in str(source) or not (source.is_file() or source.is_dir()):
                raise CodingTaskEnvironmentOpenError(
                    "memory mount source must be an existing real file or directory",
                    resource_disposition=EnvironmentResourceDisposition.NOT_CREATED,
                )
            if source.is_relative_to(candidate_source) or candidate_source.is_relative_to(source):
                raise CodingTaskEnvironmentOpenError(
                    "memory mount source must be isolated from the candidate workspace",
                    resource_disposition=EnvironmentResourceDisposition.NOT_CREATED,
                )
            resolved.append(
                HarnessMemoryMountBinding(
                    host_source=source,
                    workspace_relative_target=binding.workspace_relative_target,
                    writable=binding.writable,
                )
            )
        return tuple(resolved)

    def run_evaluation_phase(self, request: EvaluationPhaseRequest) -> EvaluationPhaseExecution:
        invocations = request.invocation_plan.invocations_for(request.phase)
        if not invocations:
            raise DockerExecutionError("evaluation phase has no required invocations")
        request.phase_deadline_policy.validate_sequential_evaluation(
            request.invocation_plan.required_invocation_count
        )
        phase_instance_id = f"{request.snapshot_id}:evaluation"
        phase_tracker = LifecycleDeadlineTracker(
            evidence_id=f"{phase_instance_id}:evidence",
            phase_instance_id=phase_instance_id,
            task_position=request.task_position,
            policy_resolution_id=request.policy_resolution_id,
            policy_field=DeadlinePolicyField.EVALUATION_PHASE,
            policies=request.policies,
            monotonic_clock=self._monotonic_clock,
        )
        phase_evidence: LifecyclePhaseEvidence | None = None
        invocation_evidence: list[LifecyclePhaseEvidence] = []

        def seal_phase(
            termination_reason: LifecycleTerminationReason,
            attribution: IncidentActor | None,
        ) -> LifecyclePhaseEvidence:
            nonlocal phase_evidence
            if phase_evidence is None:
                if termination_reason is LifecycleTerminationReason.COMPLETED:
                    phase_evidence = phase_tracker.seal_completed_or_deadline(
                        IncidentActor.INFRASTRUCTURE
                    )
                else:
                    phase_evidence = phase_tracker.seal_failure(
                        attribution or IncidentActor.INFRASTRUCTURE
                    )
            return phase_evidence

        candidate = request.candidate_snapshot.resolve()
        scenario_root = request.scenario_bundle_root.resolve()
        guards = {guard.guard_id: guard for guard in request.authoritative_guards}
        observations: list[TestObservation] = []
        details: list[PrivateTestDetail] = []
        infrastructure_reason: str | None = None
        containers_removed = True
        try:
            if not candidate.is_dir():
                raise DockerExecutionError("candidate snapshot must be an existing directory")
            if not scenario_root.is_dir():
                raise DockerExecutionError("scenario bundle must be an existing directory")
            with tempfile.TemporaryDirectory(prefix="agent-memory-lab-guards-") as overlay_raw:
                overlay = Path(overlay_raw)
                self._materialize_verified_guards(scenario_root, guards.values(), overlay)
                for index, invocation in enumerate(invocations):
                    if phase_tracker.remaining_seconds() <= 0:
                        infrastructure_reason = "evaluation phase deadline expired"
                        observations.extend(
                            self._not_run_observations(invocations[index:], infrastructure_reason)
                        )
                        break
                    invocation_instance_id = f"{phase_instance_id}:{invocation.invocation_id}"
                    invocation_tracker = LifecycleDeadlineTracker(
                        evidence_id=f"{invocation_instance_id}:evidence",
                        phase_instance_id=invocation_instance_id,
                        task_position=request.task_position,
                        policy_resolution_id=request.policy_resolution_id,
                        policy_field=DeadlinePolicyField.EVALUATION_INVOCATION,
                        policies=request.policies,
                        monotonic_clock=self._monotonic_clock,
                        parent_phase_instance_id=phase_instance_id,
                        parent_deadline_monotonic=phase_tracker.deadline_monotonic,
                    )
                    observation, detail, removed, failure, evidence = self._run_guard_invocation(
                        candidate=candidate,
                        guard_overlay=overlay,
                        guard=guards[invocation.guard_id],
                        invocation_id=invocation.invocation_id,
                        invocation_tracker=invocation_tracker,
                        invocation_timeout=float(
                            request.phase_deadline_policy.evaluation_invocation_timeout_seconds
                        ),
                        phase_deadline=phase_tracker.deadline_monotonic,
                        removal_timeout=float(
                            request.phase_deadline_policy.environment_close_timeout_seconds
                        ),
                    )
                    observations.append(observation)
                    details.append(detail)
                    invocation_evidence.append(evidence)
                    containers_removed = containers_removed and removed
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
            if infrastructure_reason is None:
                phase_termination = LifecycleTerminationReason.COMPLETED
                phase_attribution = None
            else:
                phase_termination = LifecycleTerminationReason.ERROR
                phase_attribution = IncidentActor.INFRASTRUCTURE
            sealed_phase = seal_phase(phase_termination, phase_attribution)
            execution_result = EvaluationExecutionResult(
                private_result=PrivateEvaluationResult(
                    snapshot=snapshot,
                    correctness=correctness,
                    details=tuple(details),
                ),
                guard_assets_verified=True,
                evaluator_containers_removed=containers_removed,
                phase_evidence_id=sealed_phase.evidence_id,
                invocation_evidence_ids=tuple(
                    evidence.evidence_id for evidence in invocation_evidence
                ),
                infrastructure_failure_reason=infrastructure_reason,
            )
            return EvaluationPhaseExecution(
                execution_result,
                sealed_phase,
                tuple(invocation_evidence),
            )
        except GuardAssetDivergence as error:
            sealed_phase = seal_phase(
                LifecycleTerminationReason.ERROR,
                error.evidence.actor,
            )
            raise GuardAssetDivergence(
                str(error),
                evidence=error.evidence,
                lifecycle_evidence=(*invocation_evidence, sealed_phase),
            ) from error
        except ExecutionEnvironmentError as error:
            sealed_phase = seal_phase(
                LifecycleTerminationReason.ERROR,
                IncidentActor.INFRASTRUCTURE,
            )
            raise DockerExecutionError(
                str(error),
                evidence_integrity=error.evidence_integrity,
                lifecycle_evidence=(
                    *invocation_evidence,
                    *error.lifecycle_evidence,
                    sealed_phase,
                ),
            ) from error
        except OSError as error:
            sealed_phase = seal_phase(
                LifecycleTerminationReason.ERROR,
                IncidentActor.INFRASTRUCTURE,
            )
            raise DockerExecutionError(
                "evaluation control plane failed",
                lifecycle_evidence=(*invocation_evidence, sealed_phase),
            ) from error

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
        invocation_tracker: LifecycleDeadlineTracker,
        invocation_timeout: float,
        phase_deadline: float,
        removal_timeout: float,
    ) -> tuple[TestObservation, PrivateTestDetail, bool, str | None, LifecyclePhaseEvidence,]:
        container_id: str | None = None
        uncertain_container_name: str | None = None
        uncertain_cleanup_deadline: float | None = None
        termination_reason = LifecycleTerminationReason.COMPLETED
        termination_attribution: IncidentActor | None = None
        container_name = f"agent-memory-lab-evaluator-{uuid.uuid4().hex}"
        try:
            try:
                created = self._run_command(
                    self._evaluator_create_command(
                        candidate,
                        guard_overlay,
                        guard,
                        container_name=container_name,
                    ),
                    self._remaining_invocation_seconds(invocation_tracker),
                )
            except (OSError, subprocess.TimeoutExpired):
                uncertain_container_name = container_name
                uncertain_cleanup_deadline = self._monotonic_clock() + removal_timeout
                raise
            if created.returncode != 0 or not created.stdout.strip():
                reason = created.stderr.strip() or "evaluator container creation failed"
                raise _InvocationInfrastructureFailure(reason)
            container_id = created.stdout.strip()
            started = self._run_command(
                ("docker", "start", container_id),
                self._remaining_invocation_seconds(invocation_tracker),
            )
            if started.returncode != 0:
                reason = started.stderr.strip() or "evaluator container start failed"
                raise _InvocationInfrastructureFailure(reason)
            parent_deadline_is_tighter = phase_deadline < (
                invocation_tracker.started_monotonic + invocation_timeout
            )
            wait_timeout = self._remaining_invocation_seconds(invocation_tracker)
            try:
                waited = self._run_command(("docker", "wait", container_id), wait_timeout)
            except subprocess.TimeoutExpired:
                if parent_deadline_is_tighter:
                    raise _InvocationDeadlineExpired(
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
                termination_reason = LifecycleTerminationReason.DEADLINE
                termination_attribution = IncidentActor.CANDIDATE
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
                    self._remaining_invocation_seconds(invocation_tracker),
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
        except _InvocationDeadlineExpired as error:
            termination_reason = LifecycleTerminationReason.DEADLINE
            termination_attribution = IncidentActor.INFRASTRUCTURE
            invocation_result = self._infrastructure_invocation_result(
                invocation_id, guard, str(error)
            )
        except _InvocationInfrastructureFailure as error:
            termination_reason = LifecycleTerminationReason.ERROR
            termination_attribution = IncidentActor.INFRASTRUCTURE
            invocation_result = self._infrastructure_invocation_result(
                invocation_id, guard, str(error)
            )
        except subprocess.TimeoutExpired:
            reason = "evaluator control-plane operation timed out"
            termination_reason = LifecycleTerminationReason.ERROR
            termination_attribution = IncidentActor.INFRASTRUCTURE
            invocation_result = self._infrastructure_invocation_result(invocation_id, guard, reason)
        except OSError:
            reason = "evaluator control-plane operation failed"
            termination_reason = LifecycleTerminationReason.ERROR
            termination_attribution = IncidentActor.INFRASTRUCTURE
            invocation_result = self._infrastructure_invocation_result(invocation_id, guard, reason)
        if termination_reason is LifecycleTerminationReason.COMPLETED:
            evidence = invocation_tracker.seal_completed_or_deadline(IncidentActor.INFRASTRUCTURE)
        else:
            evidence = invocation_tracker.seal_failure(
                termination_attribution or IncidentActor.INFRASTRUCTURE
            )
        if (
            evidence.termination_reason is LifecycleTerminationReason.DEADLINE
            and termination_reason is not LifecycleTerminationReason.DEADLINE
        ):
            invocation_result = self._infrastructure_invocation_result(
                invocation_id,
                guard,
                "evaluation invocation deadline expired",
            )
        removed = True
        if container_id is not None:
            phase_remaining = max(0.1, phase_deadline - self._monotonic_clock())
            removed = self._remove_container(container_id, min(removal_timeout, phase_remaining))
        elif uncertain_container_name is not None:
            assert uncertain_cleanup_deadline is not None
            cleanup_remaining = uncertain_cleanup_deadline - self._monotonic_clock()
            removed = cleanup_remaining > 0 and self._remove_container(
                uncertain_container_name,
                cleanup_remaining,
                absence_is_success=False,
            )
        observation, detail, failure = invocation_result
        if uncertain_container_name is not None and not removed:
            reason = "evaluator container cleanup was not proven after uncertain creation"
            failure = reason
        elif not removed:
            failure = "evaluator container removal failed"
        if failure is None and self._monotonic_clock() > phase_deadline:
            failure = "evaluation phase deadline expired"
        return observation, detail, removed, failure, evidence

    @staticmethod
    def _remaining_invocation_seconds(tracker: LifecycleDeadlineTracker) -> float:
        remaining = tracker.remaining_seconds()
        if remaining <= 0:
            raise _InvocationDeadlineExpired("evaluation invocation deadline expired")
        return remaining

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
        *,
        container_name: str,
    ) -> tuple[str, ...]:
        return (
            "docker",
            "create",
            "--name",
            container_name,
            "--label",
            "agent-memory-lab.managed=true",
            "--label",
            f"agent-memory-lab.container-name={container_name}",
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

    def _remove_container(
        self,
        container_id: str,
        timeout: float = 5.0,
        *,
        absence_is_success: bool = True,
    ) -> bool:
        try:
            removed = self._run_command(("docker", "rm", "-f", container_id), timeout)
        except (OSError, subprocess.TimeoutExpired):
            return False
        return removed.returncode == 0 or (
            absence_is_success and "no such container" in removed.stderr.lower()
        )


class _LeaseState(str, Enum):
    QUIESCENT = "quiescent"
    ACTIVE = "active"
    REVOKING = "revoking"
    REVOKED = "revoked"
    CLOSED = "closed"


def _require_agent_phase_interrupt_support() -> None:
    try:
        require_host_deadline_interrupt_support(phase_label="Docker Agent phase")
    except HostDeadlineControlError as error:
        raise DockerExecutionError(str(error)) from error


@contextmanager
def _interrupt_at_agent_deadline(
    *, deadline_monotonic: float, monotonic_clock: Callable[[], float]
) -> Iterator[None]:
    try:
        with interrupt_at_host_deadline(
            deadline_monotonic=deadline_monotonic,
            monotonic_clock=monotonic_clock,
            phase_label="Agent phase",
        ):
            yield
    except HostDeadlineExpired as error:
        raise _AgentPhaseDeadlineInterrupt(str(error)) from error
    except HostDeadlineControlError as error:
        raise DockerExecutionError(str(error)) from error


@contextmanager
def _block_deadline_signal() -> Iterator[None]:
    try:
        previous_mask = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGALRM})
    except (OSError, ValueError) as error:
        raise DockerExecutionError("Agent deadline signal mask failed") from error
    try:
        yield
    finally:
        try:
            signal.pthread_sigmask(signal.SIG_SETMASK, previous_mask)
        except (OSError, ValueError) as error:
            raise DockerExecutionError("Agent deadline signal mask restore failed") from error


class _DockerProcessTransport(AgentProcessTransport):
    def __init__(
        self,
        *,
        container_id: str,
        deadline_monotonic: float,
        command_runner: CommandRunner,
        monotonic_clock: Callable[[], float],
        deadline_error: type[ExecutionEnvironmentError],
    ) -> None:
        self._container_id = container_id
        self._deadline_monotonic = deadline_monotonic
        self._run_command = command_runner
        self._monotonic_clock = monotonic_clock
        self._deadline_error = deadline_error
        self._condition = threading.Condition()
        self._grant_state = AttemptGrantState.ACTIVE
        self._grant_state_transitions = [AttemptGrantState.ACTIVE]
        self._active_request_count = 0
        self._request_sequence = 0
        self._process_transcript: list[AgentProcessTranscriptEntry] = []
        self._segments_sealed = False

    @property
    def deadline_monotonic(self) -> float:
        return self._deadline_monotonic

    @property
    def active_request_count(self) -> int:
        with self._condition:
            return self._active_request_count

    def execute_agent_process(self, request: AgentProcessRequest) -> AgentProcessResult:
        if request.working_directory.is_absolute() or ".." in request.working_directory.parts:
            raise DockerExecutionError("working directory escapes candidate workspace")
        workdir = PurePosixPath("/workspace") / request.working_directory
        if not workdir.is_relative_to(PurePosixPath("/workspace")):
            raise DockerExecutionError("working directory escapes candidate workspace")
        command = ["docker", "exec", "--workdir", str(workdir)]
        for name, value in request.environment:
            command.extend(("--env", f"{name}={value}"))
        command.extend((self._container_id, *request.arguments))
        result: subprocess.CompletedProcess[str] | None = None
        partial_stdout = ""
        partial_stderr = ""
        error_kind: str | None = None
        request_active = False
        sequence_number = 0
        started_monotonic = 0.0
        try:
            with _block_deadline_signal():
                with self._condition:
                    if self._grant_state is not AttemptGrantState.ACTIVE:
                        raise DockerExecutionError(
                            "execution lease is revoking and rejects new requests"
                        )
                    started_monotonic = self._monotonic_clock()
                    remaining = self._deadline_monotonic - started_monotonic
                    if remaining <= 0:
                        raise self._deadline_error("process phase deadline expired")
                    self._active_request_count += 1
                    self._request_sequence += 1
                    sequence_number = self._request_sequence
                    request_active = True
            result = self._run_command(tuple(command), remaining)
        except subprocess.TimeoutExpired as error:
            partial_stdout = _timeout_stream_text(error.stdout)
            partial_stderr = _timeout_stream_text(error.stderr)[
                : AgentProcessDeadlineExceeded.max_partial_stream_characters
            ]
            error_kind = "deadline"
            if self._deadline_error is AgentPhaseDeadlineExceeded:
                process_deadline = AgentProcessDeadlineExceeded(
                    "process exceeded its phase deadline",
                    partial_stdout=partial_stdout,
                )
                partial_stdout = process_deadline.partial_stdout
                raise process_deadline from error
            raise self._deadline_error("process exceeded its phase deadline") from error
        except OSError as error:
            error_kind = "transport"
            raise DockerExecutionError("Agent transport control plane failed") from error
        except ExecutionEnvironmentError:
            error_kind = "environment"
            raise
        except BaseException:
            error_kind = "unexpected"
            raise
        finally:
            if request_active:
                with _block_deadline_signal():
                    ended_monotonic = self._monotonic_clock()
                    transcript = AgentProcessTranscriptEntry(
                        sequence_number=sequence_number,
                        arguments=request.arguments,
                        working_directory=request.working_directory,
                        started_monotonic=started_monotonic,
                        ended_monotonic=ended_monotonic,
                        exit_code=None if result is None else result.returncode,
                        stdout=partial_stdout if result is None else result.stdout,
                        stderr=partial_stderr if result is None else result.stderr,
                        error_kind=error_kind,
                    )
                    with self._condition:
                        self._process_transcript.append(transcript)
                        self._active_request_count -= 1
                        self._condition.notify_all()
        assert result is not None
        return AgentProcessResult(result.returncode, result.stdout, result.stderr)

    def begin_revoking(self) -> None:
        with self._condition:
            if self._grant_state is AttemptGrantState.REVOKING:
                return
            if self._grant_state is not AttemptGrantState.ACTIVE:
                raise DockerExecutionError("execution lease is already revoked")
            self._grant_state = AttemptGrantState.REVOKING
            self._grant_state_transitions.append(AttemptGrantState.REVOKING)

    def wait_until_drained(self, close_deadline_monotonic: float) -> None:
        with self._condition:
            while self._active_request_count:
                remaining = close_deadline_monotonic - self._monotonic_clock()
                if remaining <= 0:
                    raise DockerExecutionError(
                        "Agent phase close barrier timed out while draining requests"
                    )
                self._condition.wait(remaining)

    def seal_segments(self) -> None:
        with self._condition:
            if self._grant_state is not AttemptGrantState.REVOKING:
                raise DockerExecutionError("evidence can only seal while the grant is revoking")
            if self._active_request_count:
                raise DockerExecutionError("cannot seal lease with active requests")
            self._segments_sealed = True

    def mark_revoked(self) -> None:
        with self._condition:
            if not self._segments_sealed:
                raise DockerExecutionError("AttemptGrant cannot revoke before evidence is sealed")
            self._grant_state = AttemptGrantState.REVOKED
            self._grant_state_transitions.append(AttemptGrantState.REVOKED)

    def sealed_transport_evidence(
        self,
    ) -> tuple[
        tuple[AttemptGrantState, ...],
        tuple[AgentProcessTranscriptEntry, ...],
        AgentPhaseUsageEvidence,
    ]:
        with self._condition:
            if self._grant_state is not AttemptGrantState.REVOKED or not self._segments_sealed:
                raise DockerExecutionError("transport evidence is unavailable before grant revoke")
            return (
                tuple(self._grant_state_transitions),
                tuple(sorted(self._process_transcript, key=lambda entry: entry.sequence_number)),
                AgentPhaseUsageEvidence(),
            )


class _DockerAgentPhaseLease(_DockerProcessTransport, AgentPhaseLease):
    def __init__(
        self,
        *,
        attempt_id: str,
        container_id: str,
        timeout_seconds: int,
        close_timeout_seconds: int,
        command_runner: CommandRunner,
        agent_started_monotonic: float,
        monotonic_clock: Callable[[], float],
    ) -> None:
        super().__init__(
            container_id=container_id,
            deadline_monotonic=agent_started_monotonic + timeout_seconds,
            command_runner=command_runner,
            monotonic_clock=monotonic_clock,
            deadline_error=AgentPhaseDeadlineExceeded,
        )
        self._attempt_id = attempt_id
        self._agent_started_monotonic = agent_started_monotonic
        self._agent_timeout_seconds = timeout_seconds
        self._close_timeout_seconds = close_timeout_seconds
        self._monotonic_clock = monotonic_clock
        self._evidence: AgentPhaseEvidence | None = None

    @property
    def evidence(self) -> AgentPhaseEvidence:
        if self._evidence is None:
            raise DockerExecutionError("Agent phase evidence is unavailable before lease seal")
        return self._evidence

    def seal_evidence(
        self,
        *,
        exit_reason: AgentPhaseExitReason,
        agent_ended_monotonic: float,
        close_started_monotonic: float,
        close_deadline_monotonic: float,
        close_ended_monotonic: float,
    ) -> None:
        if self._evidence is not None:
            raise DockerExecutionError("Agent phase evidence is already sealed")
        transitions, transcript, usage = self.sealed_transport_evidence()
        self._evidence = AgentPhaseEvidence(
            attempt_id=self._attempt_id,
            grant_id=f"{self._attempt_id}:grant",
            evidence_segment_id=f"{self._attempt_id}:evidence",
            grant_state=AttemptGrantState.REVOKED,
            evidence_segment_sealed=True,
            environment_quiescent=True,
            active_request_count_at_seal=self.active_request_count,
            exit_reason=exit_reason,
            resolved_agent_phase_timeout_seconds=self._agent_timeout_seconds,
            resolved_agent_phase_close_timeout_seconds=self._close_timeout_seconds,
            agent_started_monotonic=self._agent_started_monotonic,
            agent_deadline_monotonic=(self._agent_started_monotonic + self._agent_timeout_seconds),
            agent_ended_monotonic=agent_ended_monotonic,
            close_started_monotonic=close_started_monotonic,
            close_deadline_monotonic=close_deadline_monotonic,
            close_ended_monotonic=close_ended_monotonic,
            grant_state_transitions=transitions,
            process_transcript=transcript,
            model_usage=usage,
            transcript_segment_sealed=True,
            usage_segment_sealed=True,
            streams_drained=True,
            gateway_active_request_count_at_seal=0,
        )


class _DockerFinalizationPhaseLease(_DockerProcessTransport, FinalizationPhaseLease):
    def __init__(self, *, quiesce_callback: Callable[[], None], **kwargs) -> None:
        super().__init__(**kwargs)
        self._quiesce_callback = quiesce_callback
        self._evidence: LifecyclePhaseEvidence | None = None

    def quiesce(self) -> None:
        if self.is_quiescent:
            return
        self._quiesce_callback()
        if not self.is_quiescent:
            raise DockerExecutionError("finalization quiescence was not proven")

    @property
    def is_quiescent(self) -> bool:
        with self._condition:
            return (
                self._grant_state is AttemptGrantState.REVOKED
                and self._segments_sealed
                and self._active_request_count == 0
            )

    @property
    def evidence(self) -> LifecyclePhaseEvidence:
        if self._evidence is None:
            raise DockerExecutionError("finalization evidence is unavailable before lease seal")
        return self._evidence

    def seal_evidence(self, evidence: LifecyclePhaseEvidence) -> None:
        if self._evidence is not None:
            raise DockerExecutionError("finalization evidence is already sealed")
        self._evidence = evidence


class _AgentPhaseCloseController:
    def __init__(
        self,
        *,
        environment: _DockerCodingTaskEnvironment,
        transport: _DockerAgentPhaseLease,
        agent_deadline_monotonic: float,
        close_timeout_seconds: float,
        monotonic_clock: Callable[[], float],
    ) -> None:
        self._environment = environment
        self._transport = transport
        self._agent_deadline_monotonic = agent_deadline_monotonic
        self._close_timeout_seconds = close_timeout_seconds
        self._monotonic_clock = monotonic_clock
        self._lock = threading.Lock()
        self._close_done = threading.Event()
        self._deadline_expired = threading.Event()
        self._close_started = False
        self._close_error: BaseException | None = None
        self._watchdog: threading.Timer | None = None

    @property
    def deadline_expired(self) -> bool:
        return self._deadline_expired.is_set()

    def start_watchdog(self) -> None:
        remaining = self._agent_deadline_monotonic - self._monotonic_clock()
        if remaining <= 0:
            self._expire()
            return
        self._watchdog = threading.Timer(remaining, self._expire)
        self._watchdog.daemon = True
        try:
            self._watchdog.start()
        except RuntimeError as error:
            self._watchdog = None
            raise DockerExecutionError("Agent deadline watchdog failed to start") from error

    def finish(self, body_error: BaseException | None) -> None:
        now = self._monotonic_clock()
        deadline_reached = self.deadline_expired or now >= self._agent_deadline_monotonic
        if deadline_reached:
            self._deadline_expired.set()
        elif not self.deadline_expired:
            self._stop_watchdog()
        if isinstance(body_error, AgentPhaseDeadlineExceeded) and not self.deadline_expired:
            body_error = DockerExecutionError(
                "Agent deadline was reported before the resolved deadline"
            )
        control_plane_error = (
            body_error
            if isinstance(body_error, ExecutionEnvironmentError)
            and not isinstance(body_error, AgentPhaseDeadlineExceeded)
            else None
        )
        if self.deadline_expired:
            exit_reason = AgentPhaseExitReason.DEADLINE
            agent_ended = max(now, self._agent_deadline_monotonic)
        elif body_error is None:
            exit_reason = AgentPhaseExitReason.NORMAL
            agent_ended = now
        else:
            exit_reason = AgentPhaseExitReason.EXCEPTION
            agent_ended = now
        self._request_close(exit_reason=exit_reason, agent_ended_monotonic=agent_ended)
        self._stop_watchdog()
        if self._close_error is not None:
            raise self._close_error
        if control_plane_error is not None:
            raise control_plane_error.with_traceback(control_plane_error.__traceback__)
        if self.deadline_expired:
            if isinstance(body_error, AgentProcessDeadlineExceeded):
                raise body_error.with_traceback(body_error.__traceback__)
            raise AgentPhaseDeadlineExceeded("Agent phase deadline expired") from body_error
        if body_error is not None:
            raise body_error.with_traceback(body_error.__traceback__)

    def _expire(self) -> None:
        self._deadline_expired.set()
        self._request_close(
            exit_reason=AgentPhaseExitReason.DEADLINE,
            agent_ended_monotonic=max(self._monotonic_clock(), self._agent_deadline_monotonic),
        )

    def _request_close(
        self,
        *,
        exit_reason: AgentPhaseExitReason,
        agent_ended_monotonic: float,
    ) -> None:
        with self._lock:
            close_owner = not self._close_started
            if close_owner:
                self._close_started = True
        if close_owner:
            try:
                self._environment._close_agent_phase(
                    self._transport,
                    exit_reason=exit_reason,
                    agent_ended_monotonic=agent_ended_monotonic,
                    close_timeout_seconds=self._close_timeout_seconds,
                )
            except BaseException as error:
                self._close_error = error
            finally:
                self._close_done.set()
        else:
            self._close_done.wait()

    def _stop_watchdog(self) -> None:
        if self._watchdog is None:
            return
        self._watchdog.cancel()
        if self._watchdog is not threading.current_thread():
            self._watchdog.join()


class _DockerCodingTaskEnvironment(CodingTaskEnvironment):
    _STOP_AGENT_PROCESSES_SCRIPT = """
import os
import signal
import time
from pathlib import Path

def parent_pid(pid):
    try:
        for line in (Path('/proc') / str(pid) / 'status').read_text().splitlines():
            if line.startswith('PPid:'):
                return int(line.split()[1])
    except (FileNotFoundError, ProcessLookupError):
        return 0
    return 0

def is_active_process(path):
    try:
        for line in (path / 'status').read_text().splitlines():
            if line.startswith('State:'):
                return line.split()[1] != 'Z'
    except (FileNotFoundError, ProcessLookupError):
        return False
    return True

protected = {1}
pid = os.getpid()
while pid > 0 and pid not in protected:
    protected.add(pid)
    pid = parent_pid(pid)

def targets():
    return sorted(
        (
            int(path.name)
            for path in Path('/proc').iterdir()
            if (
                path.name.isdigit()
                and int(path.name) not in protected
                and is_active_process(path)
            )
        ),
        reverse=True,
    )

for target in targets():
    try:
        os.kill(target, signal.SIGTERM)
    except ProcessLookupError:
        pass
time.sleep(0.05)
while True:
    active = targets()
    if not active:
        break
    for target in active:
        try:
            os.kill(target, signal.SIGKILL)
        except ProcessLookupError:
            pass
    time.sleep(0.01)
"""

    def __init__(
        self,
        *,
        candidate_source: Path,
        visible_guard_root: Path | None,
        memory_mount_bindings: tuple[HarnessMemoryMountBinding, ...],
        image: str,
        command_runner: CommandRunner,
        monotonic_clock: Callable[[], float],
        task_position: int,
        policy_resolution_id: str,
        policies: ResolvedPolicies,
    ) -> None:
        self._candidate_source = candidate_source
        self._visible_guard_root = visible_guard_root
        self._memory_mount_bindings = memory_mount_bindings
        self._image = image
        self._run_command = command_runner
        self._monotonic_clock = monotonic_clock
        self._task_position = task_position
        self._policy_resolution_id = policy_resolution_id
        self._policies = policies
        self._state = _LeaseState.QUIESCENT
        self._environment_close_timeout = float(
            policies.phase_deadline_policy.environment_close_timeout_seconds
        )
        self._unresolved_container_names: set[str] = set()
        self._destruction_proven = False
        self._environment_close_result: EnvironmentCloseResult | None = None
        self._memory_mount_bindings_detached = False
        self._agent_container_id = self._create_container(
            candidate_read_only=False,
            initial_environment=True,
        )
        self._agent_container_paused = False
        self._attempt_ids: set[str] = set()

    @contextmanager
    def agent_phase(self, request: OpenAgentPhaseRequest) -> Iterator[AgentPhaseLease]:
        _require_agent_phase_interrupt_support()
        self._require_quiescent()
        if (
            request.attempt_policy != self._policies.attempt_policy
            or request.phase_deadline_policy != self._policies.phase_deadline_policy
        ):
            raise DockerExecutionError(
                "Agent phase request does not match the CodingTask environment policies"
            )
        if request.attempt_id in self._attempt_ids:
            raise DockerExecutionError("Attempt id cannot be reused in one CodingTask environment")
        self._attempt_ids.add(request.attempt_id)
        resolved_close_timeout = request.phase_deadline_policy.agent_phase_close_timeout_seconds
        resolved_agent_timeout = request.attempt_policy.agent_phase_timeout_seconds
        close_timeout = float(resolved_close_timeout)
        agent_timeout = float(resolved_agent_timeout)
        agent_started = self._monotonic_clock()
        agent_deadline = agent_started + agent_timeout
        transport = _DockerAgentPhaseLease(
            attempt_id=request.attempt_id,
            container_id=self._agent_container_id,
            timeout_seconds=resolved_agent_timeout,
            close_timeout_seconds=resolved_close_timeout,
            command_runner=self._run_command,
            agent_started_monotonic=agent_started,
            monotonic_clock=self._monotonic_clock,
        )
        self._state = _LeaseState.ACTIVE
        if self._agent_container_paused:
            try:
                resumed = self._run_command(
                    ("docker", "unpause", self._agent_container_id),
                    self._remaining_agent_seconds(agent_deadline),
                )
            except AgentPhaseDeadlineExceeded as error:
                close_result = self._force_close_after_barrier_failure()
                raise AgentPhaseDeadlineExceeded(
                    str(error),
                    lifecycle_evidence=(close_result.phase_evidence,),
                ) from error
            except (OSError, subprocess.TimeoutExpired) as error:
                close_result = self._force_close_after_barrier_failure()
                raise DockerExecutionError(
                    "CodingTask container resume timed out",
                    evidence_integrity=close_result.close_evidence.evidence_integrity,
                    lifecycle_evidence=(close_result.phase_evidence,),
                ) from error
            if resumed.returncode != 0:
                close_result = self._force_close_after_barrier_failure()
                raise DockerExecutionError(
                    "failed to resume CodingTask container",
                    evidence_integrity=close_result.close_evidence.evidence_integrity,
                    lifecycle_evidence=(close_result.phase_evidence,),
                )
            self._agent_container_paused = False
        controller = _AgentPhaseCloseController(
            environment=self,
            transport=transport,
            agent_deadline_monotonic=agent_deadline,
            close_timeout_seconds=close_timeout,
            monotonic_clock=self._monotonic_clock,
        )
        try:
            controller.start_watchdog()
        except BaseException as error:
            try:
                controller.finish(error)
            finally:
                if self._state is _LeaseState.REVOKED:
                    self._state = _LeaseState.QUIESCENT
        if controller.deadline_expired:
            try:
                controller.finish(None)
            finally:
                if self._state is _LeaseState.REVOKED:
                    self._state = _LeaseState.QUIESCENT
        body_error: BaseException | None = None
        try:
            with _interrupt_at_agent_deadline(
                deadline_monotonic=agent_deadline,
                monotonic_clock=self._monotonic_clock,
            ):
                yield transport
        except _AgentPhaseDeadlineInterrupt as error:
            body_error = AgentPhaseDeadlineExceeded(str(error))
        except BaseException as error:
            body_error = error
        finally:
            try:
                controller.finish(body_error)
            finally:
                if self._state is _LeaseState.REVOKED:
                    self._state = _LeaseState.QUIESCENT

    def _close_agent_phase(
        self,
        transport: _DockerAgentPhaseLease,
        *,
        exit_reason: AgentPhaseExitReason,
        agent_ended_monotonic: float,
        close_timeout_seconds: float,
    ) -> None:
        close_started = max(self._monotonic_clock(), agent_ended_monotonic)
        close_deadline = close_started + close_timeout_seconds
        try:
            transport.begin_revoking()
            self._state = _LeaseState.REVOKING
            self._stop_agent_processes(close_deadline)
            transport.wait_until_drained(close_deadline)
            self._stop_agent_processes(close_deadline)
            paused = self._run_command(
                ("docker", "pause", self._agent_container_id),
                self._remaining_close_seconds(close_deadline),
            )
            if paused.returncode != 0:
                raise DockerExecutionError("Agent phase close barrier failed")
            self._agent_container_paused = True
            transport.seal_segments()
            transport.mark_revoked()
            self._state = _LeaseState.REVOKED
            close_ended = max(self._monotonic_clock(), close_started)
            if close_ended > close_deadline:
                raise DockerExecutionError("Agent phase close barrier timed out")
            transport.seal_evidence(
                exit_reason=exit_reason,
                agent_ended_monotonic=agent_ended_monotonic,
                close_started_monotonic=close_started,
                close_deadline_monotonic=close_deadline,
                close_ended_monotonic=close_ended,
            )
        except subprocess.TimeoutExpired as error:
            close_result = self._force_close_after_barrier_failure()
            raise DockerExecutionError(
                "Agent phase close barrier timed out",
                evidence_integrity=close_result.close_evidence.evidence_integrity,
                lifecycle_evidence=(close_result.phase_evidence,),
            ) from error
        except OSError as error:
            close_result = self._force_close_after_barrier_failure()
            raise DockerExecutionError(
                "Agent phase close barrier control plane failed",
                evidence_integrity=close_result.close_evidence.evidence_integrity,
                lifecycle_evidence=(close_result.phase_evidence,),
            ) from error
        except DockerExecutionError as error:
            close_result = self._force_close_after_barrier_failure()
            raise DockerExecutionError(
                str(error),
                evidence_integrity=close_result.close_evidence.evidence_integrity,
                lifecycle_evidence=(
                    close_result.phase_evidence,
                    *error.lifecycle_evidence,
                ),
            ) from error
        except BaseException:
            self._force_close_after_barrier_failure()
            raise

    def _stop_agent_processes(self, close_deadline: float) -> None:
        stopped = self._run_command(
            (
                "docker",
                "exec",
                self._agent_container_id,
                "python",
                "-c",
                self._STOP_AGENT_PROCESSES_SCRIPT,
            ),
            self._remaining_close_seconds(close_deadline),
        )
        if stopped.returncode != 0:
            raise DockerExecutionError("failed to stop Agent-owned processes")

    @contextmanager
    def finalization_phase(
        self, request: OpenFinalizationPhaseRequest
    ) -> Iterator[FinalizationPhaseLease]:
        _require_agent_phase_interrupt_support()
        self._require_quiescent()
        self._require_matching_task_context(
            task_position=request.task_position,
            policy_resolution_id=request.policy_resolution_id,
            policies=request.policies,
        )
        if not self._agent_container_paused:
            raise DockerExecutionError("finalization requires a successfully revoked Agent phase")
        phase_instance_id = f"{request.coding_task_id}:{request.policy_resolution_id}:finalization"
        tracker = LifecycleDeadlineTracker(
            evidence_id=f"{phase_instance_id}:evidence",
            phase_instance_id=phase_instance_id,
            task_position=self._task_position,
            policy_resolution_id=self._policy_resolution_id,
            policy_field=DeadlinePolicyField.FINALIZATION,
            policies=self._policies,
            monotonic_clock=self._monotonic_clock,
        )
        finalization_deadline = tracker.deadline_monotonic
        try:
            container_id = self._create_container(
                candidate_read_only=True,
                phase_deadline_monotonic=finalization_deadline,
            )
        except BaseException as error:
            evidence = tracker.seal_failure(IncidentActor.INFRASTRUCTURE)
            if isinstance(error, ExecutionEnvironmentError):
                raise DockerExecutionError(
                    str(error),
                    evidence_integrity=error.evidence_integrity,
                    lifecycle_evidence=(evidence, *error.lifecycle_evidence),
                ) from error
            raise DockerExecutionError(
                "finalization environment creation failed",
                lifecycle_evidence=(evidence,),
            ) from error
        transport: _DockerFinalizationPhaseLease

        def quiesce_before_final_observation() -> None:
            self._quiesce_finalization_transport(
                transport,
                container_id=container_id,
                phase_deadline_monotonic=finalization_deadline,
                close_deadline_monotonic=finalization_deadline,
                mechanism_timed_out=False,
            )

        transport = _DockerFinalizationPhaseLease(
            container_id=container_id,
            deadline_monotonic=finalization_deadline,
            command_runner=self._run_command,
            monotonic_clock=self._monotonic_clock,
            deadline_error=_FinalizationPhaseDeadlineExceeded,
            quiesce_callback=quiesce_before_final_observation,
        )
        self._state = _LeaseState.ACTIVE
        body_error: BaseException | None = None
        try:
            with _interrupt_at_agent_deadline(
                deadline_monotonic=finalization_deadline,
                monotonic_clock=self._monotonic_clock,
            ):
                yield transport
        except _AgentPhaseDeadlineInterrupt as error:
            body_error = _FinalizationPhaseDeadlineExceeded(str(error))
        except BaseException as error:
            body_error = error
        deadline_expired = self._monotonic_clock() >= finalization_deadline
        if (
            isinstance(body_error, FinalizationDeadlineExceeded)
            and not isinstance(body_error, _FinalizationPhaseDeadlineExceeded)
            and not deadline_expired
        ):
            body_error = DockerExecutionError(
                "Finalization deadline was reported before the resolved deadline"
            )
        mechanism_timed_out = (
            isinstance(body_error, _FinalizationPhaseDeadlineExceeded)
            or deadline_expired
            and (body_error is None or isinstance(body_error, FinalizationDeadlineExceeded))
        )
        emergency_close_tracker = (
            self._new_environment_close_tracker()
            if mechanism_timed_out
            or deadline_expired
            or isinstance(body_error, ExecutionEnvironmentError)
            else None
        )
        cleanup_deadline = (
            emergency_close_tracker.deadline_monotonic
            if emergency_close_tracker is not None
            else finalization_deadline
        )
        cleanup_error: BaseException | None = None
        try:
            if not transport.is_quiescent:
                self._quiesce_finalization_transport(
                    transport,
                    container_id=container_id,
                    phase_deadline_monotonic=finalization_deadline,
                    close_deadline_monotonic=cleanup_deadline,
                    mechanism_timed_out=mechanism_timed_out,
                )
        except BaseException as error:
            cleanup_error = error

        if cleanup_error is not None:
            close_result = self._force_close_after_barrier_failure(
                extra_container_id=container_id,
                tracker=emergency_close_tracker,
            )
            evidence = tracker.seal_failure(IncidentActor.INFRASTRUCTURE)
            transport.seal_evidence(evidence)
            failure_message = (
                "timed-out finalization retained active finalization requests"
                if mechanism_timed_out and transport.active_request_count
                else str(cleanup_error)
            )
            raise DockerExecutionError(
                failure_message,
                evidence_integrity=close_result.close_evidence.evidence_integrity,
                lifecycle_evidence=(evidence, close_result.phase_evidence),
            ) from cleanup_error

        self._state = _LeaseState.QUIESCENT
        if body_error is None and not deadline_expired:
            evidence = tracker.seal_completed_or_deadline(IncidentActor.MECHANISM)
        else:
            attribution = (
                IncidentActor.INFRASTRUCTURE
                if isinstance(body_error, ExecutionEnvironmentError) and not mechanism_timed_out
                else IncidentActor.MECHANISM
            )
            evidence = tracker.seal_failure(attribution)
        transport.seal_evidence(evidence)
        mechanism_timed_out = mechanism_timed_out or (
            evidence.termination_reason is LifecycleTerminationReason.DEADLINE
            and evidence.attribution is IncidentActor.MECHANISM
        )
        if mechanism_timed_out:
            raise FinalizationDeadlineExceeded(
                "finalization phase deadline expired",
                lifecycle_evidence=(evidence,),
            ) from body_error
        if isinstance(body_error, ExecutionEnvironmentError):
            raise DockerExecutionError(
                str(body_error),
                evidence_integrity=body_error.evidence_integrity,
                lifecycle_evidence=(evidence, *body_error.lifecycle_evidence),
            ) from body_error
        if body_error is not None:
            raise body_error.with_traceback(body_error.__traceback__)

    def _quiesce_finalization_transport(
        self,
        transport: _DockerFinalizationPhaseLease,
        *,
        container_id: str,
        phase_deadline_monotonic: float,
        close_deadline_monotonic: float,
        mechanism_timed_out: bool,
    ) -> None:
        if transport.is_quiescent:
            self._state = _LeaseState.QUIESCENT
            return
        self._state = _LeaseState.REVOKING
        transport.begin_revoking()
        if not self._remove_container(
            container_id,
            close_deadline_monotonic=close_deadline_monotonic,
        ):
            message = (
                "failed to terminate timed-out finalization container"
                if mechanism_timed_out
                else "failed to remove finalization container"
            )
            raise DockerExecutionError(message)
        transport.wait_until_drained(close_deadline_monotonic)
        transport.seal_segments()
        transport.mark_revoked()
        self._state = _LeaseState.REVOKED
        if not mechanism_timed_out and self._monotonic_clock() > phase_deadline_monotonic:
            raise DockerExecutionError("finalization close exceeded deadline")
        self._state = _LeaseState.QUIESCENT

    def close(self) -> EnvironmentCloseResult:
        if self._environment_close_result is not None:
            return self._environment_close_result
        if self._state is not _LeaseState.QUIESCENT:
            raise DockerExecutionError("environment can only close from quiescent state")
        result = self._destroy_environment()
        if not result.close_evidence.evidence_integrity:
            raise DockerExecutionError(
                "environment destruction was not proven",
                evidence_integrity=False,
                lifecycle_evidence=(result.phase_evidence,),
            )
        return result

    def detach_memory_mount_bindings(self, *, deadline_monotonic: float) -> None:
        """Remove the mount-owning container without sealing environment close."""

        if self._memory_mount_bindings_detached:
            return
        if not self._memory_mount_bindings:
            self._memory_mount_bindings_detached = True
            return
        if self._state is not _LeaseState.QUIESCENT:
            raise DockerExecutionError(
                "memory mount bindings can only detach from a quiescent environment"
            )
        if not self._remove_container(
            self._agent_container_id,
            close_deadline_monotonic=deadline_monotonic,
        ):
            self._unresolved_container_names.add(self._agent_container_id)
            raise DockerExecutionError("failed to detach memory mount bindings")
        self._unresolved_container_names.discard(self._agent_container_id)
        self._memory_mount_bindings_detached = True

    def _create_container(
        self,
        *,
        candidate_read_only: bool,
        phase_deadline_monotonic: float | None = None,
        initial_environment: bool = False,
    ) -> str:
        container_name = f"agent-memory-lab-{uuid.uuid4().hex}"
        mount = f"type=bind,src={self._candidate_source},dst=/workspace"
        if candidate_read_only:
            mount = f"{mount},readonly"
        memory_mount_arguments = tuple(
            argument
            for binding in self._memory_mount_bindings
            for argument in (
                "--mount",
                self._render_memory_mount(binding),
            )
        )
        command = (
            "docker",
            "create",
            "--name",
            container_name,
            "--label",
            "agent-memory-lab.managed=true",
            "--label",
            f"agent-memory-lab.container-name={container_name}",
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
            *memory_mount_arguments,
            *(
                (
                    "--mount",
                    f"type=bind,src={self._visible_guard_root},dst=/visible-guards,readonly",
                )
                if self._visible_guard_root is not None
                else ()
            ),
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
        try:
            created = self._run_command(
                command,
                self._container_operation_timeout(phase_deadline_monotonic),
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            cleanup_result = self._require_failed_create_cleanup(
                container_name,
                cause=error,
                uncertain_creation=True,
                initial_environment=initial_environment,
            )
            self._raise_container_creation_error(
                "failed to create CodingTask container",
                cause=error,
                cleanup_result=cleanup_result,
            )
        if created.returncode != 0 or not created.stdout.strip():
            error = DockerExecutionError(
                created.stderr.strip() or "failed to create CodingTask container"
            )
            cleanup_result = self._require_failed_create_cleanup(
                container_name,
                cause=error,
                initial_environment=initial_environment,
            )
            if cleanup_result is not None:
                self._raise_container_creation_error(
                    str(error),
                    cause=error,
                    cleanup_result=cleanup_result,
                )
            raise error
        container_id = container_name
        try:
            start_timeout = self._container_operation_timeout(phase_deadline_monotonic)
            started = self._run_command(
                ("docker", "start", container_id),
                start_timeout,
            )
        except DockerExecutionError as error:
            cleanup_result = self._require_failed_create_cleanup(
                container_id,
                cause=error,
                initial_environment=initial_environment,
            )
            if cleanup_result is not None:
                self._raise_container_creation_error(
                    str(error),
                    cause=error,
                    cleanup_result=cleanup_result,
                )
            raise
        except (OSError, subprocess.TimeoutExpired) as error:
            cleanup_result = self._require_failed_create_cleanup(
                container_id,
                cause=error,
                initial_environment=initial_environment,
            )
            self._raise_container_creation_error(
                "failed to start CodingTask container",
                cause=error,
                cleanup_result=cleanup_result,
            )
        if started.returncode != 0:
            error = DockerExecutionError(
                started.stderr.strip() or "failed to start CodingTask container"
            )
            cleanup_result = self._require_failed_create_cleanup(
                container_id,
                cause=error,
                initial_environment=initial_environment,
            )
            if cleanup_result is not None:
                self._raise_container_creation_error(
                    str(error),
                    cause=error,
                    cleanup_result=cleanup_result,
                )
            raise error
        return container_id

    @staticmethod
    def _render_memory_mount(binding: HarnessMemoryMountBinding) -> str:
        destination = PurePosixPath("/workspace") / binding.workspace_relative_target
        mount = f"type=bind,src={binding.host_source},dst={destination}"
        if not binding.writable:
            mount = f"{mount},readonly"
        return mount

    def _require_failed_create_cleanup(
        self,
        container_name: str,
        *,
        cause: BaseException,
        uncertain_creation: bool = False,
        initial_environment: bool = False,
    ) -> EnvironmentCloseResult | None:
        tracker = self._new_environment_close_tracker() if initial_environment else None
        close_deadline = (
            tracker.deadline_monotonic
            if tracker is not None
            else self._monotonic_clock() + self._environment_close_timeout
        )
        removed = self._remove_container(
            container_name,
            close_deadline_monotonic=close_deadline,
            absence_is_success=not uncertain_creation,
        )
        if not removed:
            self._unresolved_container_names.add(container_name)
        else:
            self._unresolved_container_names.discard(container_name)
        if tracker is not None:
            if removed:
                phase_evidence = tracker.seal_completed_or_deadline(IncidentActor.INFRASTRUCTURE)
            else:
                phase_evidence = tracker.seal_failure(IncidentActor.INFRASTRUCTURE)
            self._destruction_proven = (
                removed
                and phase_evidence.termination_reason is LifecycleTerminationReason.COMPLETED
            )
            close_evidence = EnvironmentCloseEvidence(
                self._task_position,
                self._destruction_proven,
                self._destruction_proven,
                self._destruction_proven,
                phase_evidence.evidence_id,
                (
                    EnvironmentResourceDisposition.DESTROYED
                    if self._destruction_proven
                    else EnvironmentResourceDisposition.DESTRUCTION_UNPROVEN
                ),
            )
            result = EnvironmentCloseResult(close_evidence, phase_evidence)
            self._environment_close_result = result
            self._state = _LeaseState.CLOSED
            return result
        if not removed:
            raise DockerExecutionError(
                "failed to prove cleanup after CodingTask container creation failure",
                evidence_integrity=False,
            ) from cause
        return None

    @staticmethod
    def _raise_container_creation_error(
        message: str,
        *,
        cause: BaseException,
        cleanup_result: EnvironmentCloseResult | None,
    ) -> None:
        if cleanup_result is None:
            raise DockerExecutionError(message) from cause
        if not cleanup_result.close_evidence.evidence_integrity:
            message = "failed to prove cleanup after CodingTask container creation failure"
        disposition = (
            EnvironmentResourceDisposition.DESTROYED
            if cleanup_result.close_evidence.evidence_integrity
            else EnvironmentResourceDisposition.DESTRUCTION_UNPROVEN
        )
        raise CodingTaskEnvironmentOpenError(
            message,
            resource_disposition=disposition,
            close_result=cleanup_result,
        ) from cause

    def _container_operation_timeout(self, phase_deadline_monotonic: float | None) -> float:
        if phase_deadline_monotonic is None:
            return self._environment_close_timeout
        remaining = phase_deadline_monotonic - self._monotonic_clock()
        if remaining <= 0:
            raise DockerExecutionError("phase deadline expired while creating environment")
        return min(self._environment_close_timeout, remaining)

    def _remove_container(
        self,
        container_id: str,
        *,
        close_deadline_monotonic: float | None = None,
        absence_is_success: bool = True,
    ) -> bool:
        if close_deadline_monotonic is None:
            close_deadline_monotonic = self._monotonic_clock() + self._environment_close_timeout
        remaining = close_deadline_monotonic - self._monotonic_clock()
        if remaining <= 0:
            return False
        try:
            removed = self._run_command(("docker", "rm", "-f", container_id), remaining)
        except (OSError, subprocess.TimeoutExpired):
            return False
        return removed.returncode == 0 or (
            absence_is_success and "no such container" in removed.stderr.lower()
        )

    def _remove_unresolved_containers(self, close_deadline: float) -> bool:
        all_removed = True
        for container_name in tuple(self._unresolved_container_names):
            removed = self._remove_container(
                container_name,
                close_deadline_monotonic=close_deadline,
                absence_is_success=False,
            )
            if removed:
                self._unresolved_container_names.discard(container_name)
            all_removed = all_removed and removed
        return all_removed

    def _force_close_after_barrier_failure(
        self,
        *,
        extra_container_id: str | None = None,
        tracker: LifecycleDeadlineTracker | None = None,
    ) -> EnvironmentCloseResult:
        if self._environment_close_result is not None:
            return self._environment_close_result
        return self._destroy_environment(
            extra_container_id=extra_container_id,
            tracker=tracker,
        )

    def _destroy_environment(
        self,
        *,
        extra_container_id: str | None = None,
        tracker: LifecycleDeadlineTracker | None = None,
    ) -> EnvironmentCloseResult:
        tracker = tracker or self._new_environment_close_tracker()
        close_deadline = tracker.deadline_monotonic
        extra_removed = (
            True
            if extra_container_id is None
            else self._remove_container(extra_container_id, close_deadline_monotonic=close_deadline)
        )
        unresolved_removed = self._remove_unresolved_containers(close_deadline)
        agent_removed = self._remove_container(
            self._agent_container_id, close_deadline_monotonic=close_deadline
        )
        self._destruction_proven = extra_removed and unresolved_removed and agent_removed
        if self._destruction_proven:
            phase_evidence = tracker.seal_completed_or_deadline(IncidentActor.INFRASTRUCTURE)
        else:
            phase_evidence = tracker.seal_failure(IncidentActor.INFRASTRUCTURE)
        self._destruction_proven = (
            self._destruction_proven
            and phase_evidence.termination_reason is LifecycleTerminationReason.COMPLETED
        )
        close_evidence = EnvironmentCloseEvidence(
            task_position=self._task_position,
            environment_closed=self._destruction_proven,
            credential_state_destroyed=self._destruction_proven,
            evidence_integrity=self._destruction_proven,
            phase_evidence_id=phase_evidence.evidence_id,
            resource_disposition=(
                EnvironmentResourceDisposition.DESTROYED
                if self._destruction_proven
                else EnvironmentResourceDisposition.DESTRUCTION_UNPROVEN
            ),
        )
        result = EnvironmentCloseResult(close_evidence, phase_evidence)
        self._environment_close_result = result
        self._state = _LeaseState.CLOSED
        return result

    def _new_environment_close_tracker(self) -> LifecycleDeadlineTracker:
        phase_instance_id = (
            f"position-{self._task_position}:{self._policy_resolution_id}:environment-close"
        )
        return LifecycleDeadlineTracker(
            evidence_id=f"{phase_instance_id}:evidence",
            phase_instance_id=phase_instance_id,
            task_position=self._task_position,
            policy_resolution_id=self._policy_resolution_id,
            policy_field=DeadlinePolicyField.ENVIRONMENT_CLOSE,
            policies=self._policies,
            monotonic_clock=self._monotonic_clock,
        )

    def _remaining_close_seconds(self, close_deadline: float) -> float:
        remaining = close_deadline - self._monotonic_clock()
        if remaining <= 0:
            raise DockerExecutionError("Agent phase close barrier timed out")
        return remaining

    def _remaining_agent_seconds(self, agent_deadline: float) -> float:
        remaining = agent_deadline - self._monotonic_clock()
        if remaining <= 0:
            raise AgentPhaseDeadlineExceeded("Agent phase deadline expired")
        return remaining

    def _require_quiescent(self) -> None:
        if self._state is not _LeaseState.QUIESCENT:
            raise DockerExecutionError("CodingTask environment is not quiescent")

    def _require_matching_task_context(
        self,
        *,
        task_position: int,
        policy_resolution_id: str,
        policies: ResolvedPolicies,
    ) -> None:
        if (
            task_position != self._task_position
            or policy_resolution_id != self._policy_resolution_id
            or policies != self._policies
        ):
            raise DockerExecutionError(
                "phase request does not match the CodingTask environment context"
            )
