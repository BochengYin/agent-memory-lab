from __future__ import annotations

import hashlib
import multiprocessing
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path, PurePosixPath

import pytest

import agent_memory_lab.implementations.execution.docker as docker_module
from agent_memory_lab.execution.bounded_subprocess import (
    BoundedSubprocessEvidenceUnproven,
    BoundedSubprocessResult,
    BoundedSubprocessTimeoutExpired,
    run_bounded_subprocess,
)
from agent_memory_lab.implementations.evaluators.pytest_evaluator import PytestEvaluator
from agent_memory_lab.implementations.execution.docker import (
    DockerExecutionEnvironment,
    DockerExecutionError,
)
from agent_memory_lab.interfaces.execution_environment import (
    AgentPhaseDeadlineExceeded,
    AgentPhasePauseRequested,
    AgentProcessDeadlineExceeded,
    AgentProcessOutputLimitExceeded,
    CodingTaskEnvironmentOpenError,
    FinalizationDeadlineExceeded,
)
from agent_memory_lab.interfaces.transport import FinalizationPhaseLease
from agent_memory_lab.memory.state_store import RunMemoryStateStore
from agent_memory_lab.models.agent import AgentProcessRequest
from agent_memory_lab.models.execution import (
    AgentPhaseExitReason,
    AgentProcessOutputEvidence,
    AgentProcessStreamCaptureEvidence,
    AttemptGrantState,
    HarnessMemoryMountBinding,
    HarnessSourceFileSeal,
    OpenAgentPhaseRequest,
    OpenCodingTaskEnvironmentRequest,
    OpenFinalizationPhaseRequest,
)
from agent_memory_lab.models.learning_production import (
    ExternallySupervisedOpenAgentPhaseRequest,
    LearningOpenCodingTaskEnvironmentRequest,
)
from agent_memory_lab.models.experiment_execution import PausableOpenAgentPhaseRequest
from agent_memory_lab.models.learning_runtime import LearningWorkPhase
from agent_memory_lab.models.feedback import FeedbackPolicy
from agent_memory_lab.models.lifecycle import (
    DeadlinePolicyField,
    LifecycleTerminationReason,
)
from agent_memory_lab.models.memory import (
    DeterministicFile,
    DeterministicFileInitializer,
    MemoryMountTarget,
    MemoryStateMount,
    MemoryStatePathPolicy,
    MemoryStateScope,
)
from agent_memory_lab.models.outcomes import IncidentActor
from agent_memory_lab.models.policies import (
    AttemptPolicy,
    PhaseDeadlinePolicy,
    PolicySource,
    ResolvedPolicies,
)
from agent_memory_lab.models.run_records import (
    EnvironmentCloseEvidence,
    EnvironmentResourceDisposition,
)


def deadlines(*, close: int = 2) -> PhaseDeadlinePolicy:
    return PhaseDeadlinePolicy(close, 2, 2, 4, 2, 2, 2, 2)


def resolved_policies(
    phase_deadline_policy: PhaseDeadlinePolicy | None = None,
    attempt_policy: AttemptPolicy | None = None,
) -> ResolvedPolicies:
    attempt_policy = attempt_policy or AttemptPolicy(1, 5)
    phase_deadline_policy = phase_deadline_policy or deadlines()
    return ResolvedPolicies(
        attempt_policy,
        phase_deadline_policy,
        FeedbackPolicy.SANITIZED_FAILURE_FEEDBACK,
        attempt_policy,
        phase_deadline_policy,
        PolicySource.SUITE_CANONICAL,
        True,
        True,
    )


def coding_task_request(
    candidate: Path,
    visible_guard_root: Path | None = None,
    *,
    phase_deadline_policy: PhaseDeadlinePolicy | None = None,
    attempt_policy: AttemptPolicy | None = None,
    memory_mount_bindings: tuple[HarnessMemoryMountBinding, ...] = (),
    learning_session: bool = False,
) -> OpenCodingTaskEnvironmentRequest:
    request_type = (
        LearningOpenCodingTaskEnvironmentRequest
        if learning_session
        else OpenCodingTaskEnvironmentRequest
    )
    return request_type(
        candidate_source=candidate,
        task_position=1,
        policy_resolution_id="policy-1",
        policies=resolved_policies(phase_deadline_policy, attempt_policy),
        visible_guard_root=visible_guard_root,
        memory_mount_bindings=memory_mount_bindings,
    )


def finalization_request(
    phase_deadline_policy: PhaseDeadlinePolicy | None = None,
    attempt_policy: AttemptPolicy | None = None,
) -> OpenFinalizationPhaseRequest:
    return OpenFinalizationPhaseRequest(
        "task-1",
        1,
        "policy-1",
        resolved_policies(phase_deadline_policy, attempt_policy),
    )


class AgentControlPlaneRunner:
    def __init__(self, clock: list[float]) -> None:
        self.clock = clock
        self.calls: list[tuple[str, ...]] = []
        self.pause_seen = threading.Event()
        self.agent_process_started = threading.Event()
        self.release_agent_process = threading.Event()
        self.block_agent_process = False
        self.fail_operation: str | None = None
        self.advance_after_operation: dict[str, float] = {}
        self.on_stop = None
        self.removed_volumes: set[str] = set()
        self.created_container_count = 0
        self.volume_create_count = 0
        self.fail_volume_create_number: int | None = None
        self.fail_volume_removal = False

    def __call__(
        self, arguments: tuple[str, ...], timeout: float | None
    ) -> subprocess.CompletedProcess[str]:
        del timeout
        self.calls.append(arguments)
        operation = self._operation(arguments)
        if operation == self.fail_operation:
            raise OSError("docker daemon disappeared")
        if operation == "agent-exec":
            self.agent_process_started.set()
            if self.block_agent_process:
                assert self.release_agent_process.wait(2)
            result = subprocess.CompletedProcess(arguments, 0, "agent output", "")
        elif operation == "stop-agent-processes":
            if self.on_stop is not None:
                self.on_stop()
            self.release_agent_process.set()
            result = subprocess.CompletedProcess(arguments, 0, "", "")
        elif operation == "volume-create":
            self.volume_create_count += 1
            if self.volume_create_count == self.fail_volume_create_number:
                result = subprocess.CompletedProcess(
                    arguments, 1, "", "volume creation failed"
                )
            else:
                result = subprocess.CompletedProcess(
                    arguments, 0, f"{arguments[-1]}\n", ""
                )
        elif operation == "volume-rm":
            if self.fail_volume_removal:
                result = subprocess.CompletedProcess(
                    arguments, 1, "", "volume removal failed"
                )
            else:
                self.removed_volumes.add(arguments[-1])
                result = subprocess.CompletedProcess(arguments, 0, "", "")
        elif operation == "volume-inspect" and arguments[-1] in self.removed_volumes:
            result = subprocess.CompletedProcess(
                arguments, 1, "", "Error: no such volume"
            )
        elif operation == "create":
            self.created_container_count += 1
            result = subprocess.CompletedProcess(
                arguments,
                0,
                f"agent-container-{self.created_container_count}\n",
                "",
            )
        elif operation == "pause":
            self.pause_seen.set()
            result = subprocess.CompletedProcess(arguments, 0, "", "")
        else:
            result = subprocess.CompletedProcess(arguments, 0, "", "")
        self.clock[0] += self.advance_after_operation.get(operation, 0.0)
        return result

    def run_agent_process(
        self,
        arguments: tuple[str, ...],
        timeout: float,
        output_limit_bytes: int,
        termination_timeout_seconds: float,
    ) -> BoundedSubprocessResult:
        assert termination_timeout_seconds > 0
        completed = self(arguments, timeout)
        stdout_bytes = completed.stdout.encode("utf-8")
        stderr_bytes = completed.stderr.encode("utf-8")
        assert len(stdout_bytes) + len(stderr_bytes) <= output_limit_bytes
        return BoundedSubprocessResult(
            completed.returncode,
            completed.stdout,
            completed.stderr,
            AgentProcessOutputEvidence(
                output_limit_bytes=output_limit_bytes,
                stdout=AgentProcessStreamCaptureEvidence(
                    len(stdout_bytes),
                    len(stdout_bytes),
                    hashlib.sha256(stdout_bytes).hexdigest(),
                    False,
                ),
                stderr=AgentProcessStreamCaptureEvidence(
                    len(stderr_bytes),
                    len(stderr_bytes),
                    hashlib.sha256(stderr_bytes).hexdigest(),
                    False,
                ),
                output_limit_exceeded=False,
                termination_requested=False,
                process_reaped=True,
                streams_drained=True,
                process_group_quiescent=True,
            ),
        )

    @staticmethod
    def _operation(arguments: tuple[str, ...]) -> str:
        operation = arguments[1]
        if operation == "volume":
            return f"volume-{arguments[2]}"
        if operation != "exec":
            return operation
        if len(arguments) > 2 and arguments[2] == "--workdir":
            return "agent-exec"
        return "stop-agent-processes"


def open_environment(
    tmp_path: Path,
    runner: AgentControlPlaneRunner,
    *,
    monotonic_clock=None,
    phase_deadline_policy: PhaseDeadlinePolicy | None = None,
    attempt_policy: AttemptPolicy | None = None,
    memory_mount_bindings: tuple[HarnessMemoryMountBinding, ...] = (),
    learning_session: bool = False,
):
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    return DockerExecutionEnvironment(
        agent_image="agent-image",
        evaluator_image="evaluator-image",
        evaluator=PytestEvaluator(),
        command_runner=runner,
        agent_process_runner=runner.run_agent_process,
        monotonic_clock=monotonic_clock or (lambda: runner.clock[0]),
    ).open_coding_task_environment(
        coding_task_request(
            candidate,
            phase_deadline_policy=phase_deadline_policy,
            attempt_policy=attempt_policy,
            memory_mount_bindings=memory_mount_bindings,
            learning_session=learning_session,
        )
    )


def test_externally_supervised_learning_phase_can_run_in_worker_thread(
    tmp_path: Path,
) -> None:
    runner = AgentControlPlaneRunner([0.0])
    environment = open_environment(tmp_path, runner, learning_session=True)
    policies = resolved_policies()
    pause_signal = threading.Event()
    errors: list[BaseException] = []

    def run_phase() -> None:
        try:
            with environment.agent_phase(
                ExternallySupervisedOpenAgentPhaseRequest(
                    attempt_id="attempt-1",
                    attempt_policy=policies.attempt_policy,
                    phase_deadline_policy=policies.phase_deadline_policy,
                    learning_phase=LearningWorkPhase.DIAGNOSTIC,
                    pause_signal=pause_signal,
                )
            ):
                pass
        except BaseException as error:
            errors.append(error)

    worker = threading.Thread(target=run_phase)
    worker.start()
    worker.join(2)

    assert worker.is_alive() is False
    assert errors == []
    assert environment.close().close_evidence.environment_closed is True


def test_externally_supervised_learning_phase_does_not_race_its_external_deadline(
    tmp_path: Path,
) -> None:
    runner = AgentControlPlaneRunner([0.0])
    environment = open_environment(
        tmp_path,
        runner,
        monotonic_clock=time.monotonic,
        attempt_policy=AttemptPolicy(1, 1),
        learning_session=True,
    )
    policies = resolved_policies(attempt_policy=AttemptPolicy(1, 1))
    pause_signal = threading.Event()

    try:
        with (
            pytest.raises(AgentPhasePauseRequested) as raised,
            environment.agent_phase(
                ExternallySupervisedOpenAgentPhaseRequest(
                    attempt_id="attempt-external-deadline-owner",
                    attempt_policy=policies.attempt_policy,
                    phase_deadline_policy=policies.phase_deadline_policy,
                    learning_phase=LearningWorkPhase.DIAGNOSTIC,
                    pause_signal=pause_signal,
                )
            ) as lease,
        ):
            # The external supervisor owns the work deadline.  Its stop signal
            # may arrive just after the identically valued Agent policy clock;
            # the Agent context must still preserve the independent close window.
            time.sleep(1.05)
            pause_signal.set()
            assert runner.pause_seen.wait(1.0)

        assert raised.value.evidence == lease.evidence
        assert lease.evidence.exit_reason is AgentPhaseExitReason.EXCEPTION
        assert lease.evidence.grant_state is AttemptGrantState.REVOKED
        assert lease.evidence.environment_quiescent is True
        assert lease.evidence.close_deadline_monotonic > lease.evidence.agent_deadline_monotonic
    finally:
        environment.close()


def test_learning_session_volumes_preserve_exact_home_and_credential_root_modes(
    tmp_path: Path,
) -> None:
    runner = AgentControlPlaneRunner([0.0])

    environment = open_environment(tmp_path, runner, learning_session=True)

    volume_creates = tuple(
        call
        for call in runner.calls
        if call[:3] == ("docker", "volume", "create")
    )
    assert len(volume_creates) == 2
    assert "o=size=64m,mode=0700,uid=10001,gid=10001" in volume_creates[0]
    assert "o=size=16m,mode=0711,uid=0,gid=0" in volume_creates[1]
    assert environment.close().close_evidence.environment_closed is True


def test_learning_capture_uses_same_session_with_candidate_read_only_then_restores_modes(
    tmp_path: Path,
) -> None:
    runner = AgentControlPlaneRunner([0.0])
    environment = open_environment(tmp_path, runner, learning_session=True)
    candidate = tmp_path / "candidate"
    source = candidate / "module.py"
    package = candidate / "package"
    package.mkdir()
    nested = package / "data.txt"
    source.write_text("value = 1\n", encoding="utf-8")
    nested.write_text("data\n", encoding="utf-8")
    candidate.chmod(0o751)
    package.chmod(0o775)
    source.chmod(0o764)
    nested.chmod(0o640)
    original_modes = {
        path: path.stat().st_mode & 0o7777
        for path in (candidate, package, source, nested)
    }
    policies = resolved_policies()

    with environment.agent_phase(
        ExternallySupervisedOpenAgentPhaseRequest(
            attempt_id="diagnostic-1",
            attempt_policy=policies.attempt_policy,
            phase_deadline_policy=policies.phase_deadline_policy,
            learning_phase=LearningWorkPhase.DIAGNOSTIC,
            pause_signal=threading.Event(),
        )
    ):
        assert all(path.stat().st_mode & 0o222 for path in original_modes)

    with environment.agent_phase(
        ExternallySupervisedOpenAgentPhaseRequest(
            attempt_id="capture-1",
            attempt_policy=policies.attempt_policy,
            phase_deadline_policy=policies.phase_deadline_policy,
            learning_phase=LearningWorkPhase.CAPTURE,
            pause_signal=threading.Event(),
        )
    ):
        capture_create = [
            call for call in runner.calls if len(call) > 1 and call[1] == "create"
        ][-1]
        candidate_mount = next(
            capture_create[index + 1]
            for index, value in enumerate(capture_create[:-1])
            if value == "--mount" and "dst=/workspace" in capture_create[index + 1]
        )
        assert candidate_mount.endswith(",readonly")

    assert {
        path: path.stat().st_mode & 0o7777
        for path in original_modes
    } == original_modes
    evidence = environment.last_learning_capture_workspace_evidence
    assert evidence.diagnostic_container_paused is True
    assert evidence.candidate_bind_read_only is True
    assert evidence.home_state_shared_tmpfs is True
    assert evidence.credential_state_shared_tmpfs is True
    assert evidence.capture_container_removed is True
    assert environment.close().close_evidence.environment_closed is True


def test_learning_phase_sequence_rejects_capture_before_diagnostic_and_after_capture(
    tmp_path: Path,
) -> None:
    runner = AgentControlPlaneRunner([0.0])
    environment = open_environment(tmp_path, runner, learning_session=True)
    policies = resolved_policies()

    def request(attempt_id: str, phase: LearningWorkPhase):
        return ExternallySupervisedOpenAgentPhaseRequest(
            attempt_id=attempt_id,
            attempt_policy=policies.attempt_policy,
            phase_deadline_policy=policies.phase_deadline_policy,
            learning_phase=phase,
            pause_signal=threading.Event(),
        )

    with pytest.raises(DockerExecutionError, match="capture requires a completed diagnostic"):
        with environment.agent_phase(request("capture-early", LearningWorkPhase.CAPTURE)):
            pass

    with environment.agent_phase(request("diagnostic-1", LearningWorkPhase.DIAGNOSTIC)):
        pass
    with environment.agent_phase(request("capture-1", LearningWorkPhase.CAPTURE)):
        pass

    with pytest.raises(DockerExecutionError, match="capture cannot be repeated"):
        with environment.agent_phase(request("capture-2", LearningWorkPhase.CAPTURE)):
            pass
    with pytest.raises(DockerExecutionError, match="diagnostic cannot follow capture"):
        with environment.agent_phase(request("diagnostic-2", LearningWorkPhase.DIAGNOSTIC)):
            pass

    assert environment.close().close_evidence.environment_closed is True


def test_learning_session_volume_create_failure_proves_cleanup_before_open_returns(
    tmp_path: Path,
) -> None:
    runner = AgentControlPlaneRunner([0.0])
    runner.fail_volume_create_number = 2

    with pytest.raises(CodingTaskEnvironmentOpenError) as raised:
        open_environment(tmp_path, runner, learning_session=True)

    assert raised.value.resource_disposition is EnvironmentResourceDisposition.DESTROYED
    assert runner.created_container_count == 0
    assert len(runner.removed_volumes) == 2


def test_learning_session_volume_create_failure_fails_closed_when_cleanup_unproven(
    tmp_path: Path,
) -> None:
    runner = AgentControlPlaneRunner([0.0])
    runner.fail_volume_create_number = 2
    runner.fail_volume_removal = True

    with pytest.raises(CodingTaskEnvironmentOpenError) as raised:
        open_environment(tmp_path, runner, learning_session=True)

    assert (
        raised.value.resource_disposition
        is EnvironmentResourceDisposition.DESTRUCTION_UNPROVEN
    )
    assert runner.created_container_count == 0


def test_learning_capture_removal_failure_withholds_lease_evidence_until_close_recovers(
    tmp_path: Path,
) -> None:
    runner = AgentControlPlaneRunner([0.0])
    environment = open_environment(tmp_path, runner, learning_session=True)
    policies = resolved_policies()

    def request(attempt_id: str, phase: LearningWorkPhase):
        return ExternallySupervisedOpenAgentPhaseRequest(
            attempt_id=attempt_id,
            attempt_policy=policies.attempt_policy,
            phase_deadline_policy=policies.phase_deadline_policy,
            learning_phase=phase,
            pause_signal=threading.Event(),
        )

    with environment.agent_phase(request("diagnostic-1", LearningWorkPhase.DIAGNOSTIC)):
        pass
    runner.fail_operation = "rm"
    with pytest.raises(DockerExecutionError, match="destruction is unproven"):
        with environment.agent_phase(request("capture-1", LearningWorkPhase.CAPTURE)):
            pass
    with pytest.raises(DockerExecutionError, match="evidence is unavailable"):
        _ = environment.last_learning_capture_workspace_evidence

    runner.fail_operation = None
    close = environment.close()
    assert close.close_evidence.environment_closed is True


def test_memory_mount_sources_are_validated_before_container_creation(tmp_path: Path) -> None:
    runner = AgentControlPlaneRunner([0.0])
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    missing = tmp_path / "missing-state"
    binding = HarnessMemoryMountBinding(
        missing,
        PurePosixPath(".agent-memory/state"),
        True,
    )
    execution_environment = DockerExecutionEnvironment(
        agent_image="agent-image",
        evaluator_image="evaluator-image",
        evaluator=PytestEvaluator(),
        command_runner=runner,
    )

    with pytest.raises(CodingTaskEnvironmentOpenError, match="memory mount source") as raised:
        execution_environment.open_coding_task_environment(
            coding_task_request(candidate, memory_mount_bindings=(binding,))
        )

    assert raised.value.resource_disposition is EnvironmentResourceDisposition.NOT_CREATED
    assert runner.calls == []


def test_sealed_readonly_file_source_is_revalidated_before_container_creation(
    tmp_path: Path,
) -> None:
    runner = AgentControlPlaneRunner([0.0])
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    source = tmp_path / "staged-instructions"
    source.write_bytes(b"expected\n")
    source.chmod(0o444)
    metadata = source.lstat()
    seal = HarnessSourceFileSeal(
        device=metadata.st_dev,
        inode=metadata.st_ino,
        mode=0o444,
        content_sha256=hashlib.sha256(b"expected\n").hexdigest(),
    )
    binding = HarnessMemoryMountBinding(
        source,
        PurePosixPath("AGENTS.md"),
        False,
        source_file_seal=seal,
    )
    source.chmod(0o644)
    source.write_bytes(b"changed\n")
    source.chmod(0o444)

    with pytest.raises(CodingTaskEnvironmentOpenError, match="source seal") as raised:
        DockerExecutionEnvironment(
            agent_image="agent-image",
            evaluator_image="evaluator-image",
            evaluator=PytestEvaluator(),
            command_runner=runner,
        ).open_coding_task_environment(
            coding_task_request(candidate, memory_mount_bindings=(binding,))
        )

    assert raised.value.resource_disposition is EnvironmentResourceDisposition.NOT_CREATED
    assert runner.calls == []


def test_sealed_readonly_file_mode_is_revalidated_before_container_creation(
    tmp_path: Path,
) -> None:
    runner = AgentControlPlaneRunner([0.0])
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    source = tmp_path / "staged-instructions"
    source.write_bytes(b"expected\n")
    source.chmod(0o444)
    metadata = source.lstat()
    binding = HarnessMemoryMountBinding(
        source,
        PurePosixPath("AGENTS.md"),
        False,
        source_file_seal=HarnessSourceFileSeal(
            device=metadata.st_dev,
            inode=metadata.st_ino,
            mode=0o444,
            content_sha256=hashlib.sha256(b"expected\n").hexdigest(),
        ),
    )
    source.chmod(0o400)

    with pytest.raises(CodingTaskEnvironmentOpenError, match="source seal"):
        DockerExecutionEnvironment(
            agent_image="agent-image",
            evaluator_image="evaluator-image",
            evaluator=PytestEvaluator(),
            command_runner=runner,
        ).open_coding_task_environment(
            coding_task_request(candidate, memory_mount_bindings=(binding,))
        )

    assert runner.calls == []


def test_sealed_readonly_source_drift_during_create_removes_container(
    tmp_path: Path,
) -> None:
    source = tmp_path / "staged-instructions"
    source.write_bytes(b"expected\n")
    source.chmod(0o444)
    metadata = source.lstat()

    class MutatingCreateRunner(AgentControlPlaneRunner):
        def __call__(
            self,
            arguments: tuple[str, ...],
            timeout: float | None,
        ) -> subprocess.CompletedProcess[str]:
            result = super().__call__(arguments, timeout)
            if self._operation(arguments) == "create":
                source.chmod(0o644)
                source.write_bytes(b"changed during create\n")
                source.chmod(0o444)
            return result

    runner = MutatingCreateRunner([0.0])
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    binding = HarnessMemoryMountBinding(
        source,
        PurePosixPath("AGENTS.md"),
        False,
        source_file_seal=HarnessSourceFileSeal(
            device=metadata.st_dev,
            inode=metadata.st_ino,
            mode=0o444,
            content_sha256=hashlib.sha256(b"expected\n").hexdigest(),
        ),
    )

    with pytest.raises(CodingTaskEnvironmentOpenError, match="source identity changed") as raised:
        DockerExecutionEnvironment(
            agent_image="agent-image",
            evaluator_image="evaluator-image",
            evaluator=PytestEvaluator(),
            command_runner=runner,
        ).open_coding_task_environment(
            coding_task_request(candidate, memory_mount_bindings=(binding,))
        )

    assert raised.value.resource_disposition is EnvironmentResourceDisposition.DESTROYED
    assert [runner._operation(call) for call in runner.calls] == ["create", "rm"]


def test_sealed_readonly_source_drift_during_start_removes_container(
    tmp_path: Path,
) -> None:
    source = tmp_path / "staged-instructions"
    source.write_bytes(b"expected\n")
    source.chmod(0o444)
    metadata = source.lstat()

    class MutatingStartRunner(AgentControlPlaneRunner):
        def __call__(
            self,
            arguments: tuple[str, ...],
            timeout: float | None,
        ) -> subprocess.CompletedProcess[str]:
            result = super().__call__(arguments, timeout)
            if self._operation(arguments) == "start":
                source.chmod(0o644)
                source.write_bytes(b"changed during start\n")
                source.chmod(0o444)
            return result

    runner = MutatingStartRunner([0.0])
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    binding = HarnessMemoryMountBinding(
        source,
        PurePosixPath("AGENTS.md"),
        False,
        source_file_seal=HarnessSourceFileSeal(
            device=metadata.st_dev,
            inode=metadata.st_ino,
            mode=0o444,
            content_sha256=hashlib.sha256(b"expected\n").hexdigest(),
        ),
    )

    with pytest.raises(CodingTaskEnvironmentOpenError, match="source identity changed") as raised:
        DockerExecutionEnvironment(
            agent_image="agent-image",
            evaluator_image="evaluator-image",
            evaluator=PytestEvaluator(),
            command_runner=runner,
        ).open_coding_task_environment(
            coding_task_request(candidate, memory_mount_bindings=(binding,))
        )

    assert raised.value.resource_disposition is EnvironmentResourceDisposition.DESTROYED
    assert [runner._operation(call) for call in runner.calls] == ["create", "start", "rm"]


def test_sealed_readonly_source_drift_blocks_later_container_create(
    tmp_path: Path,
) -> None:
    source = tmp_path / "staged-instructions"
    source.write_bytes(b"expected\n")
    source.chmod(0o444)
    metadata = source.lstat()
    runner = AgentControlPlaneRunner([0.0])
    environment = open_environment(
        tmp_path,
        runner,
        memory_mount_bindings=(
            HarnessMemoryMountBinding(
                source,
                PurePosixPath("AGENTS.md"),
                False,
                source_file_seal=HarnessSourceFileSeal(
                    device=metadata.st_dev,
                    inode=metadata.st_ino,
                    mode=0o444,
                    content_sha256=hashlib.sha256(b"expected\n").hexdigest(),
                ),
            ),
        ),
    )
    with environment.agent_phase(
        OpenAgentPhaseRequest("attempt-1", AttemptPolicy(1, 5), deadlines())
    ):
        pass
    source.chmod(0o644)
    source.write_bytes(b"changed before finalization\n")
    source.chmod(0o444)

    try:
        with pytest.raises(DockerExecutionError, match="source identity changed before"):
            with environment.finalization_phase(finalization_request()):
                pass
        assert len([call for call in runner.calls if runner._operation(call) == "create"]) == 1
    finally:
        environment.close()


def test_replaced_writable_sub_bind_source_blocks_later_container_create(
    tmp_path: Path,
) -> None:
    state_root = tmp_path / "state"
    state_root.mkdir()
    writable_file = state_root / "index.md"
    writable_file.write_text("initial\n", encoding="utf-8")
    policy = MemoryStatePathPolicy(writable_files=(PurePosixPath("index.md"),))
    runner = AgentControlPlaneRunner([0.0])
    environment = open_environment(
        tmp_path,
        runner,
        memory_mount_bindings=(
            HarnessMemoryMountBinding(
                state_root,
                PurePosixPath("ai-wiki"),
                True,
                path_policy=policy,
            ),
        ),
    )
    with environment.agent_phase(
        OpenAgentPhaseRequest("attempt-1", AttemptPolicy(1, 5), deadlines())
    ):
        pass
    replacement = state_root / "replacement.md"
    replacement.write_text("replacement\n", encoding="utf-8")
    os.replace(replacement, writable_file)

    try:
        with pytest.raises(DockerExecutionError, match="source identity changed before"):
            with environment.finalization_phase(finalization_request()):
                pass
        assert len([call for call in runner.calls if runner._operation(call) == "create"]) == 1
    finally:
        environment.close()


def test_state_path_policy_mounts_root_readonly_and_only_declared_paths_writable(
    tmp_path: Path,
) -> None:
    store = RunMemoryStateStore(tmp_path / "run-state", benchmark_run_id="run-1")
    policy = MemoryStatePathPolicy(
        writable_files=(PurePosixPath("index.md"),),
        writable_directories=(PurePosixPath("_toolkit/metrics"),),
        package_managed_readonly_paths=(PurePosixPath("_toolkit/system.md"),),
    )
    scope = MemoryStateScope(
        "state",
        PurePosixPath("ai-wiki"),
        writable=True,
        path_policy=policy,
    )
    mount = MemoryStateMount(
        contribution_id="state-mount",
        owner="mechanism",
        state_scope_id=scope.scope_id,
        mount_path=PurePosixPath("ai-wiki"),
        initializer=DeterministicFileInitializer(
            (
                DeterministicFile(PurePosixPath("index.md"), b"index\n"),
                DeterministicFile(
                    PurePosixPath("_toolkit/system.md"),
                    b"managed\n",
                ),
            )
        ),
    )
    state_root = store.materialize_mount(scope, mount)
    seals = store.verify_package_managed_paths(scope, mount)
    runner = AgentControlPlaneRunner([0.0])

    environment = open_environment(
        tmp_path,
        runner,
        memory_mount_bindings=(
            HarnessMemoryMountBinding(
                state_root,
                PurePosixPath("ai-wiki"),
                True,
                path_policy=policy,
                package_managed_seals=seals,
            ),
        ),
    )

    create = next(call for call in runner.calls if runner._operation(call) == "create")
    destination = "/workspace/ai-wiki"
    assert f"type=bind,src={state_root.resolve()},dst={destination},readonly" in create
    assert (
        f"type=bind,src={state_root.resolve() / 'index.md'},"
        f"dst={destination}/index.md" in create
    )
    assert (
        f"type=bind,src={state_root.resolve() / '_toolkit/metrics'},"
        f"dst={destination}/_toolkit/metrics" in create
    )
    assert not any("dst=/workspace/ai-wiki/_toolkit/system.md" in argument for argument in create)
    environment.close()


def test_package_managed_tamper_aborts_before_container_creation(
    tmp_path: Path,
) -> None:
    store = RunMemoryStateStore(tmp_path / "run-state", benchmark_run_id="run-1")
    policy = MemoryStatePathPolicy(
        writable_files=(PurePosixPath("index.md"),),
        package_managed_readonly_paths=(PurePosixPath("_toolkit/system.md"),),
    )
    scope = MemoryStateScope(
        "state",
        PurePosixPath("ai-wiki"),
        writable=True,
        path_policy=policy,
    )
    mount = MemoryStateMount(
        contribution_id="state-mount",
        owner="mechanism",
        state_scope_id=scope.scope_id,
        mount_path=PurePosixPath("ai-wiki"),
        initializer=DeterministicFileInitializer(
            (
                DeterministicFile(PurePosixPath("index.md"), b"index\n"),
                DeterministicFile(
                    PurePosixPath("_toolkit/system.md"),
                    b"managed\n",
                ),
            )
        ),
    )
    state_root = store.materialize_mount(scope, mount)
    seals = store.verify_package_managed_paths(scope, mount)
    (state_root / "_toolkit/system.md").write_text("tampered\n", encoding="utf-8")
    runner = AgentControlPlaneRunner([0.0])
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    execution_environment = DockerExecutionEnvironment(
        agent_image="agent-image",
        evaluator_image="evaluator-image",
        evaluator=PytestEvaluator(),
        command_runner=runner,
    )

    with pytest.raises(CodingTaskEnvironmentOpenError, match="path policy") as raised:
        execution_environment.open_coding_task_environment(
            coding_task_request(
                candidate,
                memory_mount_bindings=(
                    HarnessMemoryMountBinding(
                        state_root,
                        PurePosixPath("ai-wiki"),
                        True,
                        path_policy=policy,
                        package_managed_seals=seals,
                    ),
                ),
            )
        )

    assert raised.value.resource_disposition is EnvironmentResourceDisposition.NOT_CREATED
    assert runner.calls == []


def test_writable_state_path_symlink_escape_aborts_before_container_creation(
    tmp_path: Path,
) -> None:
    state_root = tmp_path / "state"
    outside = tmp_path / "outside"
    state_root.mkdir()
    outside.mkdir()
    (state_root / "index.md").write_text("index\n", encoding="utf-8")
    (state_root / "memory").symlink_to(outside, target_is_directory=True)
    policy = MemoryStatePathPolicy(
        writable_files=(PurePosixPath("index.md"),),
        writable_directories=(PurePosixPath("memory"),),
    )
    runner = AgentControlPlaneRunner([0.0])
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    execution_environment = DockerExecutionEnvironment(
        agent_image="agent-image",
        evaluator_image="evaluator-image",
        evaluator=PytestEvaluator(),
        command_runner=runner,
    )

    with pytest.raises(CodingTaskEnvironmentOpenError, match="path policy"):
        execution_environment.open_coding_task_environment(
            coding_task_request(
                candidate,
                memory_mount_bindings=(
                    HarnessMemoryMountBinding(
                        state_root,
                        PurePosixPath("ai-wiki"),
                        True,
                        path_policy=policy,
                    ),
                ),
            )
        )

    assert runner.calls == []


def test_detach_memory_mount_bindings_releases_container_before_environment_close(
    tmp_path: Path,
) -> None:
    runner = AgentControlPlaneRunner([0.0])
    state_root = tmp_path / "state"
    state_root.mkdir()
    environment = open_environment(
        tmp_path,
        runner,
        memory_mount_bindings=(
            HarnessMemoryMountBinding(
                state_root,
                PurePosixPath(".agent-memory/state"),
                True,
            ),
        ),
    )

    environment.detach_memory_mount_bindings(deadline_monotonic=1.0)

    remove_calls_after_detach = [call for call in runner.calls if call[1:3] == ("rm", "-f")]
    assert len(remove_calls_after_detach) == 1
    close_result = environment.close()
    assert close_result.close_evidence.environment_closed is True
    assert close_result.close_evidence.credential_state_destroyed is True
    assert len([call for call in runner.calls if call[1:3] == ("rm", "-f")]) == 2


def test_detach_memory_mount_bindings_is_idempotent_after_proven_force_close(
    tmp_path: Path,
) -> None:
    runner = AgentControlPlaneRunner([0.0])
    state_root = tmp_path / "state"
    state_root.mkdir()
    environment = open_environment(
        tmp_path,
        runner,
        memory_mount_bindings=(
            HarnessMemoryMountBinding(
                state_root,
                PurePosixPath(".agent-memory/state"),
                True,
            ),
        ),
    )

    close_result = environment._force_close_after_barrier_failure()
    calls_after_close = tuple(runner.calls)
    assert close_result.close_evidence.environment_closed is True

    environment.detach_memory_mount_bindings(deadline_monotonic=1.0)

    assert tuple(runner.calls) == calls_after_close


def test_memory_mount_source_cannot_inject_docker_mount_options(tmp_path: Path) -> None:
    runner = AgentControlPlaneRunner([0.0])
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    unsafe_source = tmp_path / "state,readonly"
    unsafe_source.mkdir()
    binding = HarnessMemoryMountBinding(
        unsafe_source,
        PurePosixPath(".agent-memory/state"),
        True,
    )
    execution_environment = DockerExecutionEnvironment(
        agent_image="agent-image",
        evaluator_image="evaluator-image",
        evaluator=PytestEvaluator(),
        command_runner=runner,
    )

    with pytest.raises(CodingTaskEnvironmentOpenError, match="memory mount source"):
        execution_environment.open_coding_task_environment(
            coding_task_request(candidate, memory_mount_bindings=(binding,))
        )

    assert runner.calls == []


def test_candidate_bind_source_cannot_inject_docker_mount_options(tmp_path: Path) -> None:
    runner = AgentControlPlaneRunner([0.0])
    candidate = tmp_path / "candidate,readonly"
    candidate.mkdir()
    execution_environment = DockerExecutionEnvironment(
        agent_image="agent-image",
        evaluator_image="evaluator-image",
        evaluator=PytestEvaluator(),
        command_runner=runner,
    )

    with pytest.raises(CodingTaskEnvironmentOpenError, match="candidate bind source") as raised:
        execution_environment.open_coding_task_environment(coding_task_request(candidate))

    assert raised.value.resource_disposition is EnvironmentResourceDisposition.NOT_CREATED
    assert runner.calls == []


def test_visible_guard_bind_source_cannot_inject_docker_mount_options(
    tmp_path: Path,
) -> None:
    runner = AgentControlPlaneRunner([0.0])
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    visible_guards = tmp_path / "visible,readonly"
    visible_guards.mkdir()
    execution_environment = DockerExecutionEnvironment(
        agent_image="agent-image",
        evaluator_image="evaluator-image",
        evaluator=PytestEvaluator(),
        command_runner=runner,
    )

    with pytest.raises(CodingTaskEnvironmentOpenError, match="visible guard bind source") as raised:
        execution_environment.open_coding_task_environment(
            coding_task_request(candidate, visible_guards)
        )

    assert raised.value.resource_disposition is EnvironmentResourceDisposition.NOT_CREATED
    assert runner.calls == []


def test_memory_mount_source_must_be_isolated_from_writable_candidate(
    tmp_path: Path,
) -> None:
    runner = AgentControlPlaneRunner([0.0])
    candidate = tmp_path / "candidate"
    unsafe_source = candidate / "source"
    unsafe_source.mkdir(parents=True)
    binding = HarnessMemoryMountBinding(
        unsafe_source,
        PurePosixPath(".agent-memory/readonly"),
        False,
    )
    execution_environment = DockerExecutionEnvironment(
        agent_image="agent-image",
        evaluator_image="evaluator-image",
        evaluator=PytestEvaluator(),
        command_runner=runner,
    )

    with pytest.raises(CodingTaskEnvironmentOpenError, match="isolated"):
        execution_environment.open_coding_task_environment(
            coding_task_request(candidate, memory_mount_bindings=(binding,))
        )

    assert runner.calls == []


def test_initial_and_finalization_containers_reuse_resolved_memory_mounts(
    tmp_path: Path,
) -> None:
    runner = AgentControlPlaneRunner([0.0])
    writable_state = tmp_path / "writable-state"
    readonly_overlay = tmp_path / "readonly-overlay"
    home_state = tmp_path / "home-state"
    writable_state.mkdir()
    readonly_overlay.mkdir()
    home_state.mkdir()
    bindings = (
        HarnessMemoryMountBinding(
            writable_state,
            PurePosixPath(".agent-memory/state"),
            True,
        ),
        HarnessMemoryMountBinding(
            readonly_overlay,
            PurePosixPath(".agent-memory/overlay"),
            False,
        ),
        HarnessMemoryMountBinding(
            home_state,
            PurePosixPath("ai-wiki/system"),
            True,
            mount_target=MemoryMountTarget.AGENT_HOME,
        ),
    )
    environment = open_environment(
        tmp_path,
        runner,
        memory_mount_bindings=bindings,
    )

    with environment.agent_phase(
        OpenAgentPhaseRequest("attempt-1", AttemptPolicy(1, 5), deadlines())
    ):
        pass
    with environment.finalization_phase(finalization_request()):
        pass

    create_commands = [call for call in runner.calls if runner._operation(call) == "create"]
    assert len(create_commands) == 2
    writable_mount = (
        f"type=bind,src={writable_state.resolve()}," "dst=/workspace/.agent-memory/state"
    )
    readonly_mount = (
        f"type=bind,src={readonly_overlay.resolve()},"
        "dst=/workspace/.agent-memory/overlay,readonly"
    )
    home_mount = f"type=bind,src={home_state.resolve()},dst=/home/agent/ai-wiki/system"
    for create in create_commands:
        assert writable_mount in create
        assert readonly_mount in create
        assert home_mount in create
        assert create[create.index("--tmpfs") + 1] == "/tmp:rw,noexec,nosuid,nodev,size=64m"
        assert "/home/agent:rw,nosuid,nodev,size=64m" in create

    initial_workspace_mount = next(
        value for value in create_commands[0] if "dst=/workspace" in value
    )
    final_workspace_mount = next(value for value in create_commands[1] if "dst=/workspace" in value)
    assert not initial_workspace_mount.endswith(",readonly")
    assert final_workspace_mount.endswith(",readonly")
    environment.close()


def test_watchdog_closes_phase_when_body_never_uses_transport(tmp_path: Path) -> None:
    clock = [0.0]
    runner = AgentControlPlaneRunner(clock)
    environment = open_environment(
        tmp_path,
        runner,
        attempt_policy=AttemptPolicy(1, 1),
    )

    try:
        with (
            pytest.raises(AgentPhaseDeadlineExceeded),
            environment.agent_phase(
                OpenAgentPhaseRequest("attempt-1", AttemptPolicy(1, 1), deadlines())
            ) as lease,
        ):
            clock[0] = 1.0
            assert runner.pause_seen.wait(1.5)

        evidence = lease.evidence
        assert evidence.exit_reason is AgentPhaseExitReason.DEADLINE
        assert evidence.grant_state is AttemptGrantState.REVOKED
        assert evidence.environment_quiescent is True
        assert evidence.active_request_count_at_seal == 0
        assert evidence.close_deadline_monotonic == evidence.close_started_monotonic + 2
    finally:
        environment.close()


def test_process_safe_pause_signal_revokes_an_active_agent_phase_at_the_close_barrier(
    tmp_path: Path,
) -> None:
    runner = AgentControlPlaneRunner([0.0])
    environment = open_environment(tmp_path, runner)
    pause_signal = multiprocessing.get_context("fork").Event()

    try:
        with (
            pytest.raises(AgentPhasePauseRequested) as raised,
            environment.agent_phase(
                PausableOpenAgentPhaseRequest(
                    "attempt-1",
                    AttemptPolicy(1, 5),
                    deadlines(),
                    pause_signal=pause_signal,
                )
            ) as lease,
        ):
            pause_signal.set()
            assert runner.pause_seen.wait(1.5)

        assert raised.value.evidence == lease.evidence
        assert lease.evidence.exit_reason is AgentPhaseExitReason.EXCEPTION
        assert lease.evidence.grant_state is AttemptGrantState.REVOKED
        assert lease.evidence.environment_quiescent is True
        assert lease.evidence.active_request_count_at_seal == 0
        operations = tuple(runner._operation(call) for call in runner.calls)
        assert "stop-agent-processes" in operations
        assert "pause" in operations
    finally:
        environment.close()


def test_pause_stops_and_reaps_an_inflight_agent_process_before_sealing(
    tmp_path: Path,
) -> None:
    runner = AgentControlPlaneRunner([0.0])
    runner.block_agent_process = True
    environment = open_environment(tmp_path, runner)
    pause_signal = multiprocessing.get_context("fork").Event()

    def request_pause_after_process_starts() -> None:
        assert runner.agent_process_started.wait(1)
        pause_signal.set()

    requester = threading.Thread(target=request_pause_after_process_starts)
    requester.start()
    try:
        with (
            pytest.raises(AgentPhasePauseRequested),
            environment.agent_phase(
                PausableOpenAgentPhaseRequest(
                    "attempt-1",
                    AttemptPolicy(1, 5),
                    deadlines(),
                    pause_signal=pause_signal,
                )
            ) as lease,
        ):
            lease.execute_agent_process(AgentProcessRequest(("codex", "exec")))

        assert lease.evidence.exit_reason is AgentPhaseExitReason.EXCEPTION
        assert lease.evidence.streams_drained is True
        assert lease.evidence.environment_quiescent is True
        assert lease.evidence.process_transcript[0].output_evidence is not None
        assert lease.evidence.process_transcript[0].output_evidence.process_reaped is True
    finally:
        requester.join()
        environment.close()


def test_pause_close_barrier_failure_remains_a_pause_not_infrastructure(
    tmp_path: Path,
) -> None:
    clock = [0.0]
    runner = AgentControlPlaneRunner(clock)
    runner.fail_operation = "pause"
    environment = open_environment(tmp_path, runner)
    pause_signal = multiprocessing.get_context("fork").Event()
    pause_signal.set()

    try:
        with pytest.raises(AgentPhasePauseRequested) as raised:
            with environment.agent_phase(
                PausableOpenAgentPhaseRequest(
                    "attempt-1",
                    AttemptPolicy(1, 5),
                    deadlines(),
                    pause_signal=pause_signal,
                )
            ):
                pytest.fail("an already-requested pause must close before yielding")

        assert raised.value.evidence is None
        assert isinstance(raised.value.close_error, DockerExecutionError)
        assert raised.value.close_error.evidence_integrity is True
        assert any(call[1:3] == ("rm", "-f") for call in runner.calls)
    finally:
        environment.close()


def test_duplicate_pause_observation_closes_exactly_once(tmp_path: Path) -> None:
    runner = AgentControlPlaneRunner([0.0])
    environment = open_environment(tmp_path, runner)
    pause_signal = multiprocessing.get_context("fork").Event()

    try:
        with (
            pytest.raises(AgentPhasePauseRequested),
            environment.agent_phase(
                PausableOpenAgentPhaseRequest(
                    "attempt-1",
                    AttemptPolicy(1, 5),
                    deadlines(),
                    pause_signal=pause_signal,
                )
            ),
        ):
            pause_signal.set()
        operations = tuple(runner._operation(call) for call in runner.calls)
        assert operations.count("pause") == 1
    finally:
        environment.close()


def test_deadline_wins_a_pre_yield_pause_race_without_a_false_pause_seal(
    tmp_path: Path,
) -> None:
    clock_values = iter((0.0, 1.0))

    def clock() -> float:
        return next(clock_values, 1.0)

    runner = AgentControlPlaneRunner([0.0])
    pause_signal = multiprocessing.get_context("fork").Event()
    pause_signal.set()
    environment = open_environment(
        tmp_path,
        runner,
        monotonic_clock=clock,
        attempt_policy=AttemptPolicy(1, 1),
    )

    try:
        with pytest.raises(AgentPhaseDeadlineExceeded):
            with environment.agent_phase(
                PausableOpenAgentPhaseRequest(
                    "attempt-1",
                    AttemptPolicy(1, 1),
                    deadlines(),
                    pause_signal=pause_signal,
                )
            ):
                pytest.fail("deadline/pause race must close before yielding")
        assert runner.pause_seen.is_set()
    finally:
        environment.close()


def test_deadline_overrun_consumes_close_budget_from_the_agent_deadline(
    tmp_path: Path,
) -> None:
    clock = [0.0]
    runner = AgentControlPlaneRunner(clock)
    environment = open_environment(
        tmp_path,
        runner,
        attempt_policy=AttemptPolicy(1, 1),
    )

    try:
        with (
            pytest.raises(AgentPhaseDeadlineExceeded),
            environment.agent_phase(
                OpenAgentPhaseRequest("attempt-1", AttemptPolicy(1, 1), deadlines())
            ) as lease,
        ):
            clock[0] = 1.25

        evidence = lease.evidence
        assert evidence.agent_deadline_monotonic == 1.0
        assert evidence.agent_ended_monotonic == 1.25
        assert evidence.close_started_monotonic == evidence.agent_deadline_monotonic
        assert evidence.close_deadline_monotonic == 3.0
    finally:
        environment.close()


def test_deadline_detected_before_yield_restores_quiescent_state(tmp_path: Path) -> None:
    clock_values = iter((0.0, 1.0))

    def clock() -> float:
        return next(clock_values, 1.0)

    runner = AgentControlPlaneRunner([0.0])
    environment = open_environment(
        tmp_path,
        runner,
        monotonic_clock=clock,
        attempt_policy=AttemptPolicy(1, 1),
    )

    with (
        pytest.raises(AgentPhaseDeadlineExceeded),
        environment.agent_phase(
            OpenAgentPhaseRequest("attempt-1", AttemptPolicy(1, 1), deadlines())
        ),
    ):
        pytest.fail("an already-expired phase must not yield a transport")

    environment.close()


def test_agent_deadline_interrupts_a_stuck_local_adapter_body(tmp_path: Path) -> None:
    runner = AgentControlPlaneRunner([0.0])
    environment = open_environment(
        tmp_path,
        runner,
        monotonic_clock=time.monotonic,
        attempt_policy=AttemptPolicy(1, 1),
    )
    started = time.monotonic()

    try:
        with (
            pytest.raises(AgentPhaseDeadlineExceeded),
            environment.agent_phase(
                OpenAgentPhaseRequest("attempt-1", AttemptPolicy(1, 1), deadlines())
            ) as lease,
        ):
            threading.Event().wait(3)

        assert time.monotonic() - started < 1.5
        assert lease.evidence.exit_reason is AgentPhaseExitReason.DEADLINE
        assert lease.evidence.grant_state is AttemptGrantState.REVOKED
    finally:
        environment.close()


def test_agent_deadline_interrupt_cannot_be_swallowed_by_except_exception(
    tmp_path: Path,
) -> None:
    runner = AgentControlPlaneRunner([0.0])
    environment = open_environment(
        tmp_path,
        runner,
        monotonic_clock=time.monotonic,
        attempt_policy=AttemptPolicy(1, 1),
    )
    caught_inside_adapter = False
    started = time.monotonic()

    try:
        with (
            pytest.raises(AgentPhaseDeadlineExceeded),
            environment.agent_phase(
                OpenAgentPhaseRequest("attempt-1", AttemptPolicy(1, 1), deadlines())
            ),
        ):
            try:
                threading.Event().wait(3)
            except Exception:  # pragma: no cover - the deadline must bypass this
                caught_inside_adapter = True

        assert caught_inside_adapter is False
        assert time.monotonic() - started < 1.5
    finally:
        environment.close()


def test_watchdog_does_not_allow_a_new_grant_before_old_context_exits(
    tmp_path: Path,
) -> None:
    runner = AgentControlPlaneRunner([0.0])
    environment = open_environment(
        tmp_path,
        runner,
        monotonic_clock=time.monotonic,
        attempt_policy=AttemptPolicy(1, 1),
    )

    try:
        with (
            pytest.raises(AgentPhaseDeadlineExceeded),
            environment.agent_phase(
                OpenAgentPhaseRequest("attempt-1", AttemptPolicy(1, 1), deadlines())
            ),
        ):
            try:
                threading.Event().wait(3)
            except BaseException:
                assert runner.pause_seen.wait(1)
                with pytest.raises(DockerExecutionError, match="not quiescent"):
                    with environment.agent_phase(
                        OpenAgentPhaseRequest("attempt-2", AttemptPolicy(2, 5), deadlines())
                    ):
                        pass
                raise
    finally:
        environment.close()


def test_deadline_during_active_transport_still_decrements_before_seal(
    tmp_path: Path,
) -> None:
    class ProvenBlockingRunner(AgentControlPlaneRunner):
        def run_agent_process(
            self,
            arguments: tuple[str, ...],
            timeout: float,
            output_limit_bytes: int,
            termination_timeout_seconds: float,
        ) -> BoundedSubprocessResult:
            try:
                return super().run_agent_process(
                    arguments,
                    timeout,
                    output_limit_bytes,
                    termination_timeout_seconds,
                )
            except BaseException as error:
                empty_digest = hashlib.sha256(b"").hexdigest()
                raise BoundedSubprocessTimeoutExpired(
                    arguments,
                    timeout,
                    stdout="",
                    stderr="",
                    output_evidence=AgentProcessOutputEvidence(
                        output_limit_bytes=output_limit_bytes,
                        stdout=AgentProcessStreamCaptureEvidence(0, 0, empty_digest, False),
                        stderr=AgentProcessStreamCaptureEvidence(0, 0, empty_digest, False),
                        output_limit_exceeded=False,
                        termination_requested=True,
                        process_reaped=True,
                        streams_drained=True,
                        process_group_quiescent=True,
                    ),
                ) from error

    runner = ProvenBlockingRunner([0.0])
    runner.block_agent_process = True
    environment = open_environment(
        tmp_path,
        runner,
        monotonic_clock=time.monotonic,
        attempt_policy=AttemptPolicy(1, 1),
    )

    try:
        with (
            pytest.raises(AgentPhaseDeadlineExceeded),
            environment.agent_phase(
                OpenAgentPhaseRequest("attempt-1", AttemptPolicy(1, 1), deadlines())
            ) as lease,
        ):
            lease.execute_agent_process(AgentProcessRequest(("python", "agent.py")))

        assert lease.evidence.active_request_count_at_seal == 0
        assert lease.evidence.grant_state is AttemptGrantState.REVOKED
    finally:
        environment.close()


def test_outer_deadline_waits_for_bounded_runner_evidence_before_phase_boundary(
    tmp_path: Path,
) -> None:
    class ShortFinalizationRunner(AgentControlPlaneRunner):
        def run_agent_process(
            self,
            arguments: tuple[str, ...],
            timeout: float,
            output_limit_bytes: int,
            termination_timeout_seconds: float,
        ) -> BoundedSubprocessResult:
            completed = super().run_agent_process(
                arguments,
                timeout,
                output_limit_bytes,
                termination_timeout_seconds,
            )
            # Keep a deterministic post-reap window in which an unblocked outer
            # SIGALRM would discard the runner's lifecycle evidence.
            threading.Event().wait(0.02)
            return completed

    runner = ShortFinalizationRunner([0.0])
    runner.block_agent_process = True
    environment = open_environment(
        tmp_path,
        runner,
        monotonic_clock=time.monotonic,
        attempt_policy=AttemptPolicy(1, 1),
    )

    try:
        with (
            pytest.raises(AgentPhaseDeadlineExceeded),
            environment.agent_phase(
                OpenAgentPhaseRequest("attempt-1", AttemptPolicy(1, 1), deadlines())
            ) as lease,
        ):
            lease.execute_agent_process(AgentProcessRequest(("python", "agent.py")))

        evidence = lease.evidence
        assert evidence.grant_state is AttemptGrantState.REVOKED
        assert evidence.environment_quiescent is True
        assert evidence.active_request_count_at_seal == 0
        assert evidence.process_transcript[0].output_evidence is not None
        assert evidence.process_transcript[0].output_evidence.lifecycle_proven is True
    finally:
        environment.close()


def test_process_deadline_preserves_bounded_partial_stdout_for_session_continuity(
    tmp_path: Path,
) -> None:
    class PartialOutputDeadlineRunner(AgentControlPlaneRunner):
        def __call__(
            self, arguments: tuple[str, ...], timeout: float | None
        ) -> subprocess.CompletedProcess[str]:
            if self._operation(arguments) == "agent-exec":
                self.calls.append(arguments)
                self.clock[0] = 1.0
                raise subprocess.TimeoutExpired(
                    arguments,
                    timeout,
                    output=(
                        '{"type":"thread.started","thread_id":"thread-partial"}\n'
                        + "x" * AgentProcessDeadlineExceeded.max_partial_stream_characters
                    ),
                    stderr=("y" * (AgentProcessDeadlineExceeded.max_partial_stream_characters + 1)),
                )
            return super().__call__(arguments, timeout)

        def run_agent_process(
            self,
            arguments: tuple[str, ...],
            timeout: float,
            output_limit_bytes: int,
            termination_timeout_seconds: float,
        ) -> BoundedSubprocessResult:
            del termination_timeout_seconds
            try:
                completed = self(arguments, timeout)
            except subprocess.TimeoutExpired as error:
                stdout = str(error.stdout)
                stderr = str(error.stderr)
                stdout_bytes = stdout.encode("utf-8")
                stderr_bytes = stderr.encode("utf-8")
                raise BoundedSubprocessTimeoutExpired(
                    arguments,
                    timeout,
                    stdout=stdout,
                    stderr=stderr,
                    output_evidence=AgentProcessOutputEvidence(
                        output_limit_bytes=output_limit_bytes,
                        stdout=AgentProcessStreamCaptureEvidence(
                            len(stdout_bytes),
                            len(stdout_bytes),
                            hashlib.sha256(stdout_bytes).hexdigest(),
                            True,
                        ),
                        stderr=AgentProcessStreamCaptureEvidence(
                            len(stderr_bytes),
                            len(stderr_bytes),
                            hashlib.sha256(stderr_bytes).hexdigest(),
                            True,
                        ),
                        output_limit_exceeded=False,
                        termination_requested=True,
                        process_reaped=True,
                        streams_drained=True,
                        process_group_quiescent=True,
                    ),
                ) from error
            raise AssertionError(f"unexpected completed process: {completed}")

    runner = PartialOutputDeadlineRunner([0.0])
    environment = open_environment(
        tmp_path,
        runner,
        attempt_policy=AttemptPolicy(1, 1),
    )

    try:
        with (
            pytest.raises(AgentProcessDeadlineExceeded) as raised,
            environment.agent_phase(
                OpenAgentPhaseRequest("attempt-1", AttemptPolicy(1, 1), deadlines())
            ) as lease,
        ):
            lease.execute_agent_process(AgentProcessRequest(("codex", "exec")))

        assert raised.value.partial_stdout.startswith(
            '{"type":"thread.started","thread_id":"thread-partial"}\n'
        )
        assert (
            len(raised.value.partial_stdout)
            == AgentProcessDeadlineExceeded.max_partial_stream_characters
        )
        assert lease.evidence.process_transcript[0].stdout == raised.value.partial_stdout
        assert (
            len(lease.evidence.process_transcript[0].stderr)
            == AgentProcessDeadlineExceeded.max_partial_stream_characters
        )
        assert lease.evidence.exit_reason is AgentPhaseExitReason.DEADLINE
    finally:
        environment.close()


def test_agent_output_quota_terminates_process_and_seals_bounded_stream_evidence(
    tmp_path: Path,
) -> None:
    runner = AgentControlPlaneRunner([0.0])
    candidate = tmp_path / "candidate"
    candidate.mkdir()

    def output_flood_runner(
        arguments: tuple[str, ...],
        timeout_seconds: float,
        output_limit_bytes: int,
        termination_timeout_seconds: float,
    ):
        del arguments
        assert termination_timeout_seconds == deadlines().agent_phase_close_timeout_seconds
        return run_bounded_subprocess(
            (
                sys.executable,
                "-c",
                "import os\nwhile True: os.write(1, b'x' * 65536)",
            ),
            timeout_seconds=timeout_seconds,
            termination_timeout_seconds=termination_timeout_seconds,
            output_limit_bytes=output_limit_bytes,
        )

    environment = DockerExecutionEnvironment(
        agent_image="agent-image",
        evaluator_image="evaluator-image",
        evaluator=PytestEvaluator(),
        command_runner=runner,
        agent_process_runner=output_flood_runner,
        agent_process_output_limit_bytes=4_096,
        monotonic_clock=lambda: runner.clock[0],
    ).open_coding_task_environment(coding_task_request(candidate))

    try:
        with (
            pytest.raises(AgentProcessOutputLimitExceeded) as raised,
            environment.agent_phase(
                OpenAgentPhaseRequest("attempt-1", AttemptPolicy(1, 5), deadlines())
            ) as lease,
        ):
            lease.execute_agent_process(AgentProcessRequest(("codex", "exec")))

        evidence = raised.value.output_evidence
        transcript = lease.evidence.process_transcript[0]
        assert raised.value.partial_stdout == "x" * 4_096
        assert evidence.output_limit_exceeded
        assert evidence.termination_requested
        assert evidence.process_reaped
        assert evidence.streams_drained
        assert evidence.process_group_quiescent
        assert evidence.stdout.observed_bytes >= 4_097
        assert evidence.stdout.captured_bytes == 4_096
        assert evidence.stdout.truncated
        assert not evidence.stderr.truncated
        assert transcript.error_kind == "output_limit"
        assert transcript.stdout == raised.value.partial_stdout
        assert transcript.output_evidence == evidence
        assert lease.evidence.exit_reason is AgentPhaseExitReason.EXCEPTION
    finally:
        environment.close()


def test_unproven_agent_process_lifecycle_invalidates_the_close_barrier(
    tmp_path: Path,
) -> None:
    runner = AgentControlPlaneRunner([0.0])
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    empty_digest = hashlib.sha256(b"").hexdigest()
    evidence = AgentProcessOutputEvidence(
        output_limit_bytes=4_096,
        stdout=AgentProcessStreamCaptureEvidence(0, 0, empty_digest, True),
        stderr=AgentProcessStreamCaptureEvidence(0, 0, empty_digest, True),
        output_limit_exceeded=False,
        termination_requested=True,
        process_reaped=True,
        streams_drained=False,
        process_group_quiescent=True,
    )

    def unproven_process_runner(
        arguments: tuple[str, ...],
        timeout_seconds: float,
        output_limit_bytes: int,
        termination_timeout_seconds: float,
    ) -> BoundedSubprocessResult:
        del arguments, timeout_seconds, output_limit_bytes, termination_timeout_seconds
        raise BoundedSubprocessEvidenceUnproven(
            stdout="",
            stderr="",
            output_evidence=evidence,
        )

    environment = DockerExecutionEnvironment(
        agent_image="agent-image",
        evaluator_image="evaluator-image",
        evaluator=PytestEvaluator(),
        command_runner=runner,
        agent_process_runner=unproven_process_runner,
        monotonic_clock=lambda: runner.clock[0],
    ).open_coding_task_environment(coding_task_request(candidate))

    with pytest.raises(DockerExecutionError, match="lifecycle evidence") as raised:
        with environment.agent_phase(
            OpenAgentPhaseRequest("attempt-1", AttemptPolicy(1, 5), deadlines())
        ) as lease:
            lease.execute_agent_process(AgentProcessRequest(("codex", "exec")))

    assert raised.value.evidence_integrity is False
    assert any(call[1:3] == ("rm", "-f") for call in runner.calls)


def test_signal_setup_failure_restores_handler_and_closes_phase(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = AgentControlPlaneRunner([0.0])
    environment = open_environment(tmp_path, runner)
    previous_handler = docker_module.signal.getsignal(docker_module.signal.SIGALRM)
    real_setitimer = docker_module.signal.setitimer

    def fail_timer_arm(which, seconds, interval=0.0):
        if seconds > 0:
            raise OSError("timer control plane failed")
        return real_setitimer(which, seconds, interval)

    monkeypatch.setattr(docker_module.signal, "setitimer", fail_timer_arm)

    with pytest.raises(DockerExecutionError, match="signal control plane"):
        with environment.agent_phase(
            OpenAgentPhaseRequest("attempt-1", AttemptPolicy(1, 5), deadlines())
        ):
            pass

    assert docker_module.signal.getsignal(docker_module.signal.SIGALRM) is previous_handler
    environment.close()


def test_agent_phase_fails_closed_when_deadline_signal_is_already_blocked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = AgentControlPlaneRunner([0.0])
    environment = open_environment(tmp_path, runner)
    real_pthread_sigmask = docker_module.signal.pthread_sigmask

    def report_blocked_deadline_signal(how, mask):
        if how == docker_module.signal.SIG_BLOCK and not mask:
            return {docker_module.signal.SIGALRM}
        return real_pthread_sigmask(how, mask)

    monkeypatch.setattr(
        docker_module.signal,
        "pthread_sigmask",
        report_blocked_deadline_signal,
    )

    with (
        pytest.raises(DockerExecutionError, match="already blocked"),
        environment.agent_phase(
            OpenAgentPhaseRequest("attempt-1", AttemptPolicy(1, 5), deadlines())
        ),
    ):
        pass

    environment.close()


def test_signal_cleanup_restores_handler_after_deadline_interrupt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = AgentControlPlaneRunner([0.0])
    environment = open_environment(tmp_path, runner)
    previous_handler = docker_module.signal.getsignal(docker_module.signal.SIGALRM)
    real_setitimer = docker_module.signal.setitimer
    interrupted = False

    def interrupt_during_disarm(which, seconds, interval=0.0):
        nonlocal interrupted
        result = real_setitimer(which, seconds, interval)
        if seconds == 0 and not interrupted:
            interrupted = True
            raise docker_module._AgentPhaseDeadlineInterrupt(
                "synthetic pending deadline during cleanup"
            )
        return result

    monkeypatch.setattr(
        docker_module.signal,
        "setitimer",
        interrupt_during_disarm,
    )

    try:
        with pytest.raises(DockerExecutionError, match="reported before the resolved deadline"):
            with environment.agent_phase(
                OpenAgentPhaseRequest("attempt-1", AttemptPolicy(1, 5), deadlines())
            ):
                pass

        assert interrupted is True
        assert docker_module.signal.getsignal(docker_module.signal.SIGALRM) is previous_handler
    finally:
        monkeypatch.setattr(docker_module.signal, "setitimer", real_setitimer)
        docker_module.signal.signal(docker_module.signal.SIGALRM, previous_handler)
        environment.close()


def test_signal_cleanup_drains_pending_alarm_before_restoring_handler(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = AgentControlPlaneRunner([0.0])
    environment = open_environment(tmp_path, runner)
    previous_handler = docker_module.signal.getsignal(docker_module.signal.SIGALRM)
    pending = iter(({docker_module.signal.SIGALRM}, set()))
    waited: list[set[signal.Signals]] = []

    monkeypatch.setattr(docker_module.signal, "sigpending", lambda: next(pending))
    monkeypatch.setattr(
        docker_module.signal,
        "sigwait",
        lambda signals: waited.append(set(signals)) or docker_module.signal.SIGALRM,
    )

    try:
        with environment.agent_phase(
            OpenAgentPhaseRequest("attempt-1", AttemptPolicy(1, 5), deadlines())
        ):
            pass

        assert waited == [{docker_module.signal.SIGALRM}]
        assert docker_module.signal.getsignal(docker_module.signal.SIGALRM) is previous_handler
    finally:
        docker_module.signal.signal(docker_module.signal.SIGALRM, previous_handler)
        environment.close()


def test_watchdog_start_failure_closes_phase(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = AgentControlPlaneRunner([0.0])
    environment = open_environment(tmp_path, runner)

    def fail_watchdog_start(self) -> None:
        del self
        raise RuntimeError("thread resources exhausted")

    monkeypatch.setattr(docker_module.threading.Timer, "start", fail_watchdog_start)

    with pytest.raises(DockerExecutionError, match="watchdog failed to start"):
        with environment.agent_phase(
            OpenAgentPhaseRequest("attempt-1", AttemptPolicy(1, 5), deadlines())
        ):
            pass

    environment.close()


def test_normal_agent_exit_cancels_watchdog_before_independent_close_clock(
    tmp_path: Path,
) -> None:
    clock = [0.0]
    runner = AgentControlPlaneRunner(clock)
    runner.advance_after_operation["stop-agent-processes"] = 0.6
    environment = open_environment(
        tmp_path,
        runner,
        attempt_policy=AttemptPolicy(1, 1),
    )

    try:
        with environment.agent_phase(
            OpenAgentPhaseRequest("attempt-1", AttemptPolicy(1, 1), deadlines())
        ) as lease:
            clock[0] = 0.9

        assert lease.evidence.exit_reason is AgentPhaseExitReason.NORMAL
        assert lease.evidence.resolved_agent_phase_timeout_seconds == 1
        assert lease.evidence.resolved_agent_phase_close_timeout_seconds == 2
        assert lease.evidence.agent_ended_monotonic == 0.9
        assert lease.evidence.close_ended_monotonic > lease.evidence.agent_deadline_monotonic
        assert lease.evidence.close_ended_monotonic <= lease.evidence.close_deadline_monotonic
    finally:
        environment.close()


def test_close_barrier_rejects_new_requests_then_drains_before_seal(
    tmp_path: Path,
) -> None:
    clock = [0.0]
    runner = AgentControlPlaneRunner(clock)
    runner.block_agent_process = True
    environment = open_environment(tmp_path, runner)
    worker_error: list[BaseException] = []

    try:
        with environment.agent_phase(
            OpenAgentPhaseRequest("attempt-1", AttemptPolicy(1, 5), deadlines())
        ) as lease:
            worker = threading.Thread(
                target=lambda: _run_agent_request(lease, worker_error), daemon=True
            )
            worker.start()
            assert runner.agent_process_started.wait(1)

            def assert_rejected_while_revoking() -> None:
                with pytest.raises(DockerExecutionError, match="revoking"):
                    lease.execute_agent_process(AgentProcessRequest(("python", "late.py")))

            runner.on_stop = assert_rejected_while_revoking

        worker.join(1)
        assert not worker.is_alive()
        assert worker_error == []
        assert lease.evidence.grant_state is AttemptGrantState.REVOKED
        assert lease.evidence.active_request_count_at_seal == 0
        assert lease.evidence.transcript_segment_sealed is True
        assert lease.evidence.usage_segment_sealed is True
        assert len(lease.evidence.process_transcript) == 1
        assert lease.evidence.model_usage.total_tokens == 0
        assert lease.evidence.grant_state_transitions == (
            AttemptGrantState.ACTIVE,
            AttemptGrantState.REVOKING,
            AttemptGrantState.REVOKED,
        )
    finally:
        environment.close()


def _run_agent_request(lease, errors: list[BaseException]) -> None:
    try:
        lease.execute_agent_process(AgentProcessRequest(("python", "agent.py")))
    except BaseException as error:  # pragma: no cover - asserted by the caller
        errors.append(error)


class BlockingRequestClock:
    def __init__(self) -> None:
        self.request_checked = threading.Event()
        self.release_request = threading.Event()
        self._blocked = False

    def __call__(self) -> float:
        if threading.current_thread() is not threading.main_thread() and not self._blocked:
            self._blocked = True
            self.request_checked.set()
            assert self.release_request.wait(2)
        return 0.0


class LateLaunchingProcessRunner(AgentControlPlaneRunner):
    def __init__(self) -> None:
        super().__init__([0.0])
        self.request_accepted = threading.Event()
        self.allow_process_launch = threading.Event()
        self.background_process_alive = False
        self.stop_observations: list[bool] = []

    def __call__(
        self, arguments: tuple[str, ...], timeout: float | None
    ) -> subprocess.CompletedProcess[str]:
        operation = self._operation(arguments)
        if operation == "agent-exec":
            self.calls.append(arguments)
            self.request_accepted.set()
            assert self.allow_process_launch.wait(2)
            self.background_process_alive = True
            return subprocess.CompletedProcess(arguments, 0, "", "")
        if operation == "stop-agent-processes":
            self.calls.append(arguments)
            self.stop_observations.append(self.background_process_alive)
            self.background_process_alive = False
            self.allow_process_launch.set()
            return subprocess.CompletedProcess(arguments, 0, "", "")
        return super().__call__(arguments, timeout)


def test_revoke_cannot_finish_between_request_acceptance_and_active_count_increment(
    tmp_path: Path,
) -> None:
    runner = AgentControlPlaneRunner([0.0])
    clock = BlockingRequestClock()
    environment = open_environment(tmp_path, runner, monotonic_clock=clock)
    phase = environment.agent_phase(
        OpenAgentPhaseRequest("attempt-1", AttemptPolicy(1, 5), deadlines())
    )
    lease = phase.__enter__()
    request_errors: list[BaseException] = []
    request = threading.Thread(
        target=lambda: _run_agent_request(lease, request_errors), daemon=True
    )
    request.start()
    assert clock.request_checked.wait(1)
    assert not runner.pause_seen.wait(0.05)
    release = threading.Timer(0.05, clock.release_request.set)
    release.start()
    phase.__exit__(None, None, None)
    release.join()
    request.join(1)

    assert not request.is_alive()
    assert request_errors == []
    operations = [runner._operation(call) for call in runner.calls]
    assert operations.index("agent-exec") < operations.index("stop-agent-processes")
    assert lease.evidence.grant_state is AttemptGrantState.REVOKED
    environment.close()


def test_close_barrier_sweeps_processes_again_after_inflight_requests_drain(
    tmp_path: Path,
) -> None:
    runner = LateLaunchingProcessRunner()
    environment = open_environment(tmp_path, runner)
    errors: list[BaseException] = []

    try:
        with environment.agent_phase(
            OpenAgentPhaseRequest("attempt-1", AttemptPolicy(1, 5), deadlines())
        ) as lease:
            request = threading.Thread(
                target=lambda: _run_agent_request(lease, errors), daemon=True
            )
            request.start()
            assert runner.request_accepted.wait(1)

        request.join(1)
        assert not request.is_alive()
        assert errors == []
        assert runner.stop_observations == [False, True]
        assert runner.background_process_alive is False
        assert lease.evidence.grant_state is AttemptGrantState.REVOKED
    finally:
        environment.close()


def test_transport_runner_oserror_without_lifecycle_proof_fails_closed(
    tmp_path: Path,
) -> None:
    clock = [0.0]
    runner = AgentControlPlaneRunner(clock)
    runner.fail_operation = "agent-exec"
    environment = open_environment(tmp_path, runner)

    try:
        with pytest.raises(DockerExecutionError, match="transport control plane") as raised:
            with environment.agent_phase(
                OpenAgentPhaseRequest("attempt-1", AttemptPolicy(1, 5), deadlines())
            ) as lease:
                lease.execute_agent_process(AgentProcessRequest(("python", "agent.py")))

        assert raised.value.evidence_integrity is False
        assert lease.active_request_count == 0
        with pytest.raises(DockerExecutionError, match="unavailable before lease seal"):
            _ = lease.evidence
    finally:
        environment.close()


@pytest.mark.parametrize("operation", ["stop-agent-processes", "pause"])
def test_runner_oserror_during_barrier_force_closes(tmp_path: Path, operation: str) -> None:
    clock = [0.0]
    runner = AgentControlPlaneRunner(clock)
    runner.fail_operation = operation
    environment = open_environment(tmp_path, runner)

    with (
        pytest.raises(DockerExecutionError, match="close barrier"),
        environment.agent_phase(
            OpenAgentPhaseRequest("attempt-1", AttemptPolicy(1, 5), deadlines())
        ),
    ):
        pass

    assert any(call[1:3] == ("rm", "-f") for call in runner.calls)
    environment.close()


def test_pause_completion_after_close_deadline_force_closes_without_sealing(
    tmp_path: Path,
) -> None:
    clock = [0.0]
    runner = AgentControlPlaneRunner(clock)
    runner.advance_after_operation["pause"] = 2.01
    environment = open_environment(tmp_path, runner)

    with pytest.raises(DockerExecutionError, match="close barrier timed out"):
        with environment.agent_phase(
            OpenAgentPhaseRequest("attempt-1", AttemptPolicy(1, 5), deadlines())
        ) as lease:
            pass

    with pytest.raises(DockerExecutionError, match="unavailable before lease seal"):
        _ = lease.evidence
    environment.close()


def test_finalization_deadline_interrupts_a_stuck_local_finalize_body(
    tmp_path: Path,
) -> None:
    runner = AgentControlPlaneRunner([0.0])
    finalization_deadlines = PhaseDeadlinePolicy(2, 2, 2, 4, 2, 1, 2, 2)
    attempt_policy = AttemptPolicy(1, 2)
    environment = open_environment(
        tmp_path,
        runner,
        monotonic_clock=time.monotonic,
        phase_deadline_policy=finalization_deadlines,
        attempt_policy=attempt_policy,
    )
    with environment.agent_phase(
        OpenAgentPhaseRequest("attempt-1", attempt_policy, finalization_deadlines)
    ):
        pass
    started = time.monotonic()

    try:
        with pytest.raises(FinalizationDeadlineExceeded) as raised:
            with environment.finalization_phase(
                finalization_request(finalization_deadlines, attempt_policy)
            ) as lease:
                threading.Event().wait(3)

        assert time.monotonic() - started < 1.5
        assert lease.evidence.termination_reason is LifecycleTerminationReason.DEADLINE
        assert lease.evidence.attribution is IncidentActor.MECHANISM
        assert raised.value.lifecycle_evidence == (lease.evidence,)
    finally:
        environment.close()


def test_early_public_finalization_deadline_cannot_forge_mechanism_attribution(
    tmp_path: Path,
) -> None:
    runner = AgentControlPlaneRunner([0.0])
    environment = open_environment(tmp_path, runner)
    with environment.agent_phase(
        OpenAgentPhaseRequest("attempt-1", AttemptPolicy(1, 5), deadlines())
    ):
        pass

    try:
        with (
            pytest.raises(
                DockerExecutionError, match="reported before the resolved deadline"
            ) as raised,
            environment.finalization_phase(finalization_request()) as lease,
        ):
            raise FinalizationDeadlineExceeded("adapter-forged timeout")
        assert lease.evidence.termination_reason is LifecycleTerminationReason.ERROR
        assert lease.evidence.attribution is IncidentActor.INFRASTRUCTURE
        assert raised.value.lifecycle_evidence == (lease.evidence,)
    finally:
        environment.close()


def test_finalization_lease_and_environment_close_seal_idempotent_evidence(
    tmp_path: Path,
) -> None:
    runner = AgentControlPlaneRunner([0.0])
    environment = open_environment(tmp_path, runner)
    with environment.agent_phase(
        OpenAgentPhaseRequest("attempt-1", AttemptPolicy(1, 5), deadlines())
    ):
        pass

    with environment.finalization_phase(finalization_request()) as lease:
        assert isinstance(lease, FinalizationPhaseLease)
        with pytest.raises(DockerExecutionError, match="unavailable before lease seal"):
            _ = lease.evidence

    assert lease.evidence.policy_field is DeadlinePolicyField.FINALIZATION
    assert lease.evidence.termination_reason is LifecycleTerminationReason.COMPLETED
    assert lease.evidence.attribution is None
    assert lease.evidence.phase_instance_id == "task-1:policy-1:finalization"

    first_close = environment.close()
    second_close = environment.close()
    assert second_close is first_close
    assert first_close.close_evidence.environment_closed is True
    assert first_close.phase_evidence.policy_field is DeadlinePolicyField.ENVIRONMENT_CLOSE
    assert first_close.phase_evidence.termination_reason is LifecycleTerminationReason.COMPLETED
    assert first_close.phase_evidence.attribution is None


def test_finalization_can_quiesce_before_observation_without_sealing_phase_evidence(
    tmp_path: Path,
) -> None:
    runner = AgentControlPlaneRunner([0.0])
    environment = open_environment(tmp_path, runner)
    with environment.agent_phase(
        OpenAgentPhaseRequest("attempt-1", AttemptPolicy(1, 5), deadlines())
    ):
        pass

    try:
        with environment.finalization_phase(finalization_request()) as lease:
            lease.quiesce()
            removal_count = sum(call[1:3] == ("rm", "-f") for call in runner.calls)
            lease.quiesce()

            assert sum(call[1:3] == ("rm", "-f") for call in runner.calls) == removal_count
            with pytest.raises(DockerExecutionError, match="revoking and rejects"):
                lease.execute_agent_process(AgentProcessRequest(("python", "late.py")))
            with pytest.raises(DockerExecutionError, match="unavailable before lease seal"):
                _ = lease.evidence

        assert lease.evidence.termination_reason is LifecycleTerminationReason.COMPLETED
    finally:
        environment.close()


def test_finalization_deadline_still_covers_observation_after_explicit_quiescence(
    tmp_path: Path,
) -> None:
    clock = [0.0]
    runner = AgentControlPlaneRunner(clock)
    environment = open_environment(tmp_path, runner)
    with environment.agent_phase(
        OpenAgentPhaseRequest("attempt-1", AttemptPolicy(1, 5), deadlines())
    ):
        pass

    try:
        with pytest.raises(FinalizationDeadlineExceeded):
            with environment.finalization_phase(finalization_request()) as lease:
                lease.quiesce()
                clock[0] = 2.0

        assert lease.evidence.termination_reason is LifecycleTerminationReason.DEADLINE
        assert lease.evidence.attribution is IncidentActor.MECHANISM
    finally:
        environment.close()


def test_finalization_body_error_is_mechanism_attributed_and_sealed(
    tmp_path: Path,
) -> None:
    runner = AgentControlPlaneRunner([0.0])
    environment = open_environment(tmp_path, runner)
    with environment.agent_phase(
        OpenAgentPhaseRequest("attempt-1", AttemptPolicy(1, 5), deadlines())
    ):
        pass

    try:
        with pytest.raises(RuntimeError, match="finalize failed"):
            with environment.finalization_phase(finalization_request()) as lease:
                raise RuntimeError("finalize failed")
        assert lease.evidence.termination_reason is LifecycleTerminationReason.ERROR
        assert lease.evidence.attribution is IncidentActor.MECHANISM
    finally:
        environment.close()


class CloseFailureRunner(AgentControlPlaneRunner):
    def __call__(
        self, arguments: tuple[str, ...], timeout: float | None
    ) -> subprocess.CompletedProcess[str]:
        if self._operation(arguments) == "rm":
            self.calls.append(arguments)
            return subprocess.CompletedProcess(arguments, 1, "", "remove failed")
        return super().__call__(arguments, timeout)


def test_environment_close_error_carries_and_caches_its_real_interval(
    tmp_path: Path,
) -> None:
    runner = CloseFailureRunner([0.0])
    environment = open_environment(tmp_path, runner)

    with pytest.raises(DockerExecutionError, match="destruction was not proven") as raised:
        environment.close()

    assert len(raised.value.lifecycle_evidence) == 1
    phase = raised.value.lifecycle_evidence[0]
    assert phase.policy_field is DeadlinePolicyField.ENVIRONMENT_CLOSE
    assert phase.termination_reason is LifecycleTerminationReason.ERROR
    assert phase.attribution is IncidentActor.INFRASTRUCTURE
    cached = environment.close()
    assert cached.phase_evidence is phase
    assert cached.close_evidence.evidence_integrity is False
    assert environment.close() is cached


class CreateTimeoutRunner:
    def __init__(self, *, cleanup_succeeds: bool = True) -> None:
        self.calls: list[tuple[tuple[str, ...], float | None]] = []
        self.cleanup_succeeds = cleanup_succeeds

    def __call__(
        self, arguments: tuple[str, ...], timeout: float | None
    ) -> subprocess.CompletedProcess[str]:
        self.calls.append((arguments, timeout))
        if arguments[1] == "create":
            raise subprocess.TimeoutExpired(arguments, timeout)
        if arguments[1:3] == ("rm", "-f"):
            return subprocess.CompletedProcess(
                arguments,
                0 if self.cleanup_succeeds else 1,
                "",
                "" if self.cleanup_succeeds else "container still exists",
            )
        raise AssertionError(f"unexpected command: {arguments}")


def test_create_timeout_uses_a_stable_identity_for_bounded_cleanup(tmp_path: Path) -> None:
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    runner = CreateTimeoutRunner()
    execution_environment = DockerExecutionEnvironment(
        agent_image="agent-image",
        evaluator_image="evaluator-image",
        evaluator=PytestEvaluator(),
        command_runner=runner,
    )

    with pytest.raises(CodingTaskEnvironmentOpenError, match="failed to create") as raised:
        execution_environment.open_coding_task_environment(coding_task_request(candidate))

    create = runner.calls[0][0]
    name = create[create.index("--name") + 1]
    assert name.startswith("agent-memory-lab-")
    assert "--label" in create
    assert runner.calls[1][0] == ("docker", "rm", "-f", name)
    assert raised.value.resource_disposition is EnvironmentResourceDisposition.DESTROYED
    assert raised.value.close_result is not None
    assert raised.value.close_result.close_evidence.environment_closed is True
    with pytest.raises(ValueError, match="resource disposition must agree"):
        CodingTaskEnvironmentOpenError(
            "mismatched disposition",
            resource_disposition=EnvironmentResourceDisposition.DESTRUCTION_UNPROVEN,
            close_result=raised.value.close_result,
        )


@pytest.mark.parametrize(
    ("field_name", "invalid_value"),
    (
        ("environment_closed", 1),
        ("credential_state_destroyed", 1),
        ("evidence_integrity", 1),
    ),
)
def test_environment_close_evidence_requires_exact_booleans(
    field_name: str,
    invalid_value: object,
) -> None:
    fields: dict[str, object] = {
        "task_position": 1,
        "environment_closed": True,
        "credential_state_destroyed": True,
        "evidence_integrity": True,
        "phase_evidence_id": "close:evidence",
    }
    fields[field_name] = invalid_value

    with pytest.raises(ValueError, match=f"{field_name} must be a bool"):
        EnvironmentCloseEvidence(**fields)  # type: ignore[arg-type]


@pytest.mark.parametrize("invalid_position", (True, 1.0))
def test_environment_close_evidence_requires_an_integer_position(
    invalid_position: object,
) -> None:
    with pytest.raises(ValueError, match="task_position must be positive"):
        EnvironmentCloseEvidence(
            invalid_position,  # type: ignore[arg-type]
            True,
            True,
            True,
            "close:evidence",
        )


@pytest.mark.parametrize(
    ("environment_closed", "credential_state_destroyed", "evidence_integrity"),
    ((False, False, True), (True, True, False)),
)
def test_unproven_destruction_keeps_resource_state_separate_from_evidence_integrity(
    environment_closed: bool,
    credential_state_destroyed: bool,
    evidence_integrity: bool,
) -> None:
    evidence = EnvironmentCloseEvidence(
        1,
        environment_closed,
        credential_state_destroyed,
        evidence_integrity,
        "close:evidence",
        EnvironmentResourceDisposition.DESTRUCTION_UNPROVEN,
    )

    assert evidence.resource_disposition is EnvironmentResourceDisposition.DESTRUCTION_UNPROVEN


def test_complete_trustworthy_cleanup_requires_destroyed_disposition() -> None:
    with pytest.raises(ValueError, match="must use destroyed disposition"):
        EnvironmentCloseEvidence(
            1,
            True,
            True,
            True,
            "close:evidence",
            EnvironmentResourceDisposition.DESTRUCTION_UNPROVEN,
        )


def test_create_cleanup_failure_is_reported_as_unproven_evidence(tmp_path: Path) -> None:
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    runner = CreateTimeoutRunner(cleanup_succeeds=False)
    execution_environment = DockerExecutionEnvironment(
        agent_image="agent-image",
        evaluator_image="evaluator-image",
        evaluator=PytestEvaluator(),
        command_runner=runner,
    )

    with pytest.raises(CodingTaskEnvironmentOpenError, match="failed to prove cleanup") as raised:
        execution_environment.open_coding_task_environment(coding_task_request(candidate))

    assert raised.value.evidence_integrity is False
    assert raised.value.resource_disposition is EnvironmentResourceDisposition.DESTRUCTION_UNPROVEN
    assert raised.value.close_result is not None
    assert raised.value.close_result.close_evidence.environment_closed is False
    assert len(raised.value.lifecycle_evidence) == 1
    close_phase = raised.value.lifecycle_evidence[0]
    assert close_phase.policy_field is DeadlinePolicyField.ENVIRONMENT_CLOSE
    assert close_phase.termination_reason is LifecycleTerminationReason.ERROR
    assert close_phase.attribution is IncidentActor.INFRASTRUCTURE


class UncertainAbsentCreateRunner(CreateTimeoutRunner):
    def __call__(
        self, arguments: tuple[str, ...], timeout: float | None
    ) -> subprocess.CompletedProcess[str]:
        if arguments[1] == "create":
            self.calls.append((arguments, timeout))
            raise subprocess.TimeoutExpired(arguments, timeout)
        if arguments[1:3] == ("rm", "-f"):
            self.calls.append((arguments, timeout))
            return subprocess.CompletedProcess(
                arguments,
                1,
                "",
                f"Error response from daemon: No such container: {arguments[-1]}",
            )
        raise AssertionError(f"unexpected command: {arguments}")


def test_create_timeout_cannot_treat_one_absence_check_as_converged(
    tmp_path: Path,
) -> None:
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    runner = UncertainAbsentCreateRunner()
    execution_environment = DockerExecutionEnvironment(
        agent_image="agent-image",
        evaluator_image="evaluator-image",
        evaluator=PytestEvaluator(),
        command_runner=runner,
    )

    with pytest.raises(CodingTaskEnvironmentOpenError, match="failed to prove cleanup") as raised:
        execution_environment.open_coding_task_environment(coding_task_request(candidate))

    assert raised.value.evidence_integrity is False


def test_invalid_candidate_reports_that_no_environment_resource_was_created(
    tmp_path: Path,
) -> None:
    missing_candidate = tmp_path / "missing"
    runner = AgentControlPlaneRunner([0.0])
    execution_environment = DockerExecutionEnvironment(
        agent_image="agent-image",
        evaluator_image="evaluator-image",
        evaluator=PytestEvaluator(),
        command_runner=runner,
    )

    with pytest.raises(CodingTaskEnvironmentOpenError) as raised:
        execution_environment.open_coding_task_environment(coding_task_request(missing_candidate))

    assert raised.value.resource_disposition is EnvironmentResourceDisposition.NOT_CREATED
    assert raised.value.close_result is None
    assert raised.value.lifecycle_evidence == ()
    persisted = raised.value.to_environment_close_evidence(task_position=1)
    assert persisted.resource_disposition is EnvironmentResourceDisposition.NOT_CREATED
    assert persisted.phase_evidence_id is None
    assert runner.calls == []


class MissingImageRunner:
    def __init__(self) -> None:
        self.calls: list[tuple[str, ...]] = []

    def __call__(
        self, arguments: tuple[str, ...], timeout: float | None
    ) -> subprocess.CompletedProcess[str]:
        del timeout
        self.calls.append(arguments)
        if arguments[1] == "create":
            return subprocess.CompletedProcess(arguments, 1, "", "No such image: agent-image")
        if arguments[1:3] == ("rm", "-f"):
            return subprocess.CompletedProcess(
                arguments,
                1,
                "",
                f"Error response from daemon: No such container: {arguments[-1]}",
            )
        raise AssertionError(f"unexpected command: {arguments}")


def test_failed_create_treats_no_such_container_as_proven_absent(tmp_path: Path) -> None:
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    runner = MissingImageRunner()
    execution_environment = DockerExecutionEnvironment(
        agent_image="agent-image",
        evaluator_image="evaluator-image",
        evaluator=PytestEvaluator(),
        command_runner=runner,
    )

    with pytest.raises(CodingTaskEnvironmentOpenError, match="No such image") as raised:
        execution_environment.open_coding_task_environment(coding_task_request(candidate))

    assert raised.value.evidence_integrity is True
    assert [arguments[1] for arguments in runner.calls] == ["create", "rm"]


class FinalizationCreateDeadlineRunner(AgentControlPlaneRunner):
    def __init__(self, clock: list[float]) -> None:
        super().__init__(clock)
        self.create_count = 0

    def __call__(
        self, arguments: tuple[str, ...], timeout: float | None
    ) -> subprocess.CompletedProcess[str]:
        result = super().__call__(arguments, timeout)
        if self._operation(arguments) == "create":
            self.create_count += 1
            if self.create_count == 2:
                self.clock[0] = 2.1
        return result


def test_phase_deadline_after_create_cleans_up_before_start(tmp_path: Path) -> None:
    clock = [0.0]
    runner = FinalizationCreateDeadlineRunner(clock)
    environment = open_environment(tmp_path, runner)
    with environment.agent_phase(
        OpenAgentPhaseRequest("attempt-1", AttemptPolicy(1, 5), deadlines())
    ):
        pass

    try:
        with pytest.raises(DockerExecutionError, match="phase deadline expired"):
            with environment.finalization_phase(finalization_request()):
                pass

        creates = [call for call in runner.calls if runner._operation(call) == "create"]
        finalization_name = creates[1][creates[1].index("--name") + 1]
        assert ("docker", "rm", "-f", finalization_name) in runner.calls
    finally:
        environment.close()


class UncertainFinalizationCreateRunner(AgentControlPlaneRunner):
    def __init__(self, clock: list[float]) -> None:
        super().__init__(clock)
        self.create_count = 0
        self.unresolved_name: str | None = None

    def __call__(
        self, arguments: tuple[str, ...], timeout: float | None
    ) -> subprocess.CompletedProcess[str]:
        operation = self._operation(arguments)
        if operation == "create":
            self.create_count += 1
            if self.create_count == 2:
                self.calls.append(arguments)
                self.unresolved_name = arguments[arguments.index("--name") + 1]
                raise subprocess.TimeoutExpired(arguments, timeout)
        if operation == "rm" and arguments[-1] == self.unresolved_name:
            self.calls.append(arguments)
            return subprocess.CompletedProcess(
                arguments,
                1,
                "",
                f"Error response from daemon: No such container: {arguments[-1]}",
            )
        return super().__call__(arguments, timeout)


def test_unproven_finalization_create_is_not_forgotten_by_environment_close(
    tmp_path: Path,
) -> None:
    clock = [0.0]
    runner = UncertainFinalizationCreateRunner(clock)
    environment = open_environment(tmp_path, runner)
    with environment.agent_phase(
        OpenAgentPhaseRequest("attempt-1", AttemptPolicy(1, 5), deadlines())
    ):
        pass

    with pytest.raises(DockerExecutionError, match="failed to prove cleanup") as create_error:
        with environment.finalization_phase(finalization_request()):
            pass
    assert create_error.value.evidence_integrity is False

    with pytest.raises(DockerExecutionError, match="destruction was not proven") as close_error:
        environment.close()
    assert close_error.value.evidence_integrity is False


class RemovalTimeoutRunner(AgentControlPlaneRunner):
    def __init__(self, clock: list[float]) -> None:
        super().__init__(clock)
        self.removal_timeouts: list[float] = []

    def __call__(
        self, arguments: tuple[str, ...], timeout: float | None
    ) -> subprocess.CompletedProcess[str]:
        if self._operation(arguments) == "rm":
            assert timeout is not None
            self.calls.append(arguments)
            self.removal_timeouts.append(timeout)
            self.clock[0] += timeout
            raise subprocess.TimeoutExpired(arguments, timeout)
        return super().__call__(arguments, timeout)


def test_timed_out_finalization_does_not_reset_environment_close_deadline(
    tmp_path: Path,
) -> None:
    clock = [0.0]
    runner = RemovalTimeoutRunner(clock)
    environment = open_environment(tmp_path, runner)
    with environment.agent_phase(
        OpenAgentPhaseRequest("attempt-1", AttemptPolicy(1, 5), deadlines())
    ):
        pass

    with (
        pytest.raises(
            DockerExecutionError, match="failed to terminate timed-out finalization container"
        ),
        environment.finalization_phase(finalization_request()),
    ):
        clock[0] = 2.0

    assert clock[0] == 4.0
    assert runner.removal_timeouts == [2.0]
    close_result = environment.close()
    assert close_result.close_evidence.evidence_integrity is False
    assert environment.close() is close_result


class TimedOutFinalizationWithActiveRequestRunner(AgentControlPlaneRunner):
    def __init__(self, clock: list[float]) -> None:
        super().__init__(clock)
        self.removal_count = 0

    def __call__(
        self, arguments: tuple[str, ...], timeout: float | None
    ) -> subprocess.CompletedProcess[str]:
        result = super().__call__(arguments, timeout)
        if self._operation(arguments) == "rm":
            self.removal_count += 1
            if self.removal_count == 1:
                self.clock[0] = 4.0
        return result


def test_timed_out_finalization_cannot_claim_quiescence_with_an_active_request(
    tmp_path: Path,
) -> None:
    clock = [0.0]
    runner = TimedOutFinalizationWithActiveRequestRunner(clock)
    environment = open_environment(tmp_path, runner)
    with environment.agent_phase(
        OpenAgentPhaseRequest("attempt-1", AttemptPolicy(1, 5), deadlines())
    ):
        pass
    runner.release_agent_process.clear()
    runner.block_agent_process = True
    worker_errors: list[BaseException] = []

    with pytest.raises(DockerExecutionError, match="active finalization requests"):
        with environment.finalization_phase(finalization_request()) as transport:
            worker = threading.Thread(
                target=lambda: _run_agent_request(transport, worker_errors),
                daemon=True,
            )
            worker.start()
            assert runner.agent_process_started.wait(1)
            clock[0] = 2.0

    assert worker.is_alive()
    runner.release_agent_process.set()
    worker.join(1)
    assert not worker.is_alive()
    close_result = environment.close()
    assert close_result.close_evidence.evidence_integrity is False
    assert environment.close() is close_result


class BoundaryControlPlaneFailureRunner(AgentControlPlaneRunner):
    def __init__(self, clock: list[float], boundary: float) -> None:
        super().__init__(clock)
        self.boundary = boundary

    def __call__(
        self, arguments: tuple[str, ...], timeout: float | None
    ) -> subprocess.CompletedProcess[str]:
        if self._operation(arguments) == "agent-exec":
            del timeout
            self.calls.append(arguments)
            self.clock[0] = self.boundary
            raise OSError("docker daemon disappeared at the phase boundary")
        return super().__call__(arguments, timeout)


def test_agent_deadline_does_not_hide_control_plane_failure(tmp_path: Path) -> None:
    clock = [0.0]
    runner = BoundaryControlPlaneFailureRunner(clock, boundary=5.0)
    environment = open_environment(tmp_path, runner)

    try:
        with pytest.raises(DockerExecutionError, match="transport control plane") as raised:
            with environment.agent_phase(
                OpenAgentPhaseRequest("attempt-1", AttemptPolicy(1, 5), deadlines())
            ) as lease:
                lease.execute_agent_process(AgentProcessRequest(("python", "agent.py")))

        assert raised.value.evidence_integrity is False
        assert lease.active_request_count == 0
        with pytest.raises(DockerExecutionError, match="unavailable before lease seal"):
            _ = lease.evidence
    finally:
        environment.close()


def test_finalization_deadline_does_not_hide_control_plane_failure(tmp_path: Path) -> None:
    clock = [0.0]
    runner = BoundaryControlPlaneFailureRunner(clock, boundary=2.0)
    environment = open_environment(tmp_path, runner)
    with environment.agent_phase(
        OpenAgentPhaseRequest("attempt-1", AttemptPolicy(1, 5), deadlines())
    ):
        pass

    try:
        with pytest.raises(DockerExecutionError, match="transport control plane"):
            with environment.finalization_phase(finalization_request()) as transport:
                transport.execute_agent_process(AgentProcessRequest(("python", "finalize.py")))
    finally:
        environment.close()


class LateFinalizationRemovalRunner(AgentControlPlaneRunner):
    def __init__(self, clock: list[float]) -> None:
        super().__init__(clock)
        self.removal_count = 0

    def __call__(
        self, arguments: tuple[str, ...], timeout: float | None
    ) -> subprocess.CompletedProcess[str]:
        result = super().__call__(arguments, timeout)
        if self._operation(arguments) == "rm":
            self.removal_count += 1
            if self.removal_count == 1:
                self.clock[0] += 0.2
        return result


def test_finalization_close_cannot_finish_after_its_whole_phase_deadline(
    tmp_path: Path,
) -> None:
    clock = [0.0]
    runner = LateFinalizationRemovalRunner(clock)
    environment = open_environment(tmp_path, runner)
    with environment.agent_phase(
        OpenAgentPhaseRequest("attempt-1", AttemptPolicy(1, 5), deadlines())
    ):
        pass

    try:
        with pytest.raises(DockerExecutionError, match="finalization close exceeded deadline"):
            with environment.finalization_phase(finalization_request()):
                clock[0] = 1.9
    finally:
        environment.close()
