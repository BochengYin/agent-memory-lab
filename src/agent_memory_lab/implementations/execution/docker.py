"""Docker-backed CodingTask leases and isolated evaluator invocations."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import signal
import stat
import subprocess
import tempfile
import threading
import time
import uuid
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager, nullcontext
from dataclasses import asdict, dataclass, replace
from enum import Enum
from pathlib import Path, PurePosixPath

from agent_memory_lab.execution.bounded_subprocess import (
    BoundedSubprocessEvidenceUnproven,
    BoundedSubprocessOutputLimitExceeded,
    BoundedSubprocessOutputStream,
    BoundedSubprocessResult,
    run_bounded_subprocess,
)
from agent_memory_lab.execution.agent_session_trace import AgentSessionJsonlProjector
from agent_memory_lab.execution.host_deadline import (
    HostDeadlineControlError,
    HostDeadlineExpired,
    interrupt_at_host_deadline,
    require_host_deadline_interrupt_support,
)
from agent_memory_lab.execution.lifecycle_deadline import LifecycleDeadlineTracker
from agent_memory_lab.implementations.evaluators.swebench_staging import (
    RepositoryTestStagingError,
    stage_repository_test_candidate,
)
from agent_memory_lab.interfaces.evaluator import Evaluator
from agent_memory_lab.interfaces.execution_environment import (
    AgentPhaseDeadlineExceeded,
    AgentPhasePauseRequested,
    AgentProcessDeadlineExceeded,
    AgentProcessOutputLimitExceeded,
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
from agent_memory_lab.memory.state_store import (
    MemoryStateStoreError,
    verify_memory_state_package_seals,
)
from agent_memory_lab.models.agent import AgentProcessRequest, AgentProcessResult
from agent_memory_lab.models.benchmark import (
    AuthoritativeGuardDescriptor,
    FlakyPolicy,
    TaskRepositorySource,
)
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
from agent_memory_lab.models.evaluator_catalog import EvaluatorResourceProfile
from agent_memory_lab.models.execution import (
    AgentPhaseEvidence,
    AgentPhaseExitReason,
    AgentPhaseUsageEvidence,
    AgentProcessOutputEvidence,
    AgentProcessStreamCaptureEvidence,
    AgentProcessTranscriptEntry,
    AttemptGrantState,
    HarnessHookHandlerBinding,
    HarnessMemoryMountBinding,
    HarnessSourceFileSeal,
    OpenAgentPhaseRequest,
    OpenCodingTaskEnvironmentRequest,
    OpenFinalizationPhaseRequest,
)
from agent_memory_lab.models.learning_production import (
    ExternallySupervisedOpenAgentPhaseRequest,
    LearningCaptureWorkspaceLeaseEvidence,
)
from agent_memory_lab.models.experiment_execution import PauseSignal, pause_is_requested
from agent_memory_lab.models.learning_feedback import EvaluationPartition
from agent_memory_lab.models.learning_runtime import LearningWorkPhase
from agent_memory_lab.models.lifecycle import (
    DeadlinePolicyField,
    LifecyclePhaseEvidence,
    LifecycleTerminationReason,
)
from agent_memory_lab.models.lifecycle_execution import (
    EnvironmentCloseResult,
    EvaluationPhaseExecution,
)
from agent_memory_lab.models.memory import (
    MemoryMountTarget,
    MemoryStatePathPolicy,
    validate_stable_identifier,
)
from agent_memory_lab.models.outcomes import IncidentActor
from agent_memory_lab.models.policies import ResolvedPolicies
from agent_memory_lab.models.run_records import (
    EnvironmentCloseEvidence,
    EnvironmentResourceDisposition,
)

CommandRunner = Callable[[tuple[str, ...], float | None], subprocess.CompletedProcess[str]]
AgentProcessRunner = Callable[
    [tuple[str, ...], float, int, float],
    BoundedSubprocessResult,
]


@dataclass(frozen=True)
class DockerEnvironmentDestructionComponentEvidence:
    """Payload-free component verdicts behind one environment close result."""

    extra_container_removed: bool
    unresolved_containers_removed: bool
    capture_container_removed: bool
    agent_container_removed: bool
    mediator_container_removed: bool
    hook_dispatch_container_removed: bool
    unresolved_volumes_removed: bool
    socket_volume_removed: bool
    home_state_volume_removed: bool
    credential_state_volume_removed: bool
    credential_source_finalized: bool
    additional_resources_removed: bool
    close_deadline_satisfied: bool

    def __post_init__(self) -> None:
        if any(
            type(value) is not bool
            for value in (
                self.extra_container_removed,
                self.unresolved_containers_removed,
                self.capture_container_removed,
                self.agent_container_removed,
                self.mediator_container_removed,
                self.hook_dispatch_container_removed,
                self.unresolved_volumes_removed,
                self.socket_volume_removed,
                self.home_state_volume_removed,
                self.credential_state_volume_removed,
                self.credential_source_finalized,
                self.additional_resources_removed,
                self.close_deadline_satisfied,
            )
        ):
            raise ValueError("destruction component evidence values must be booleans")

    @property
    def session_state_removed(self) -> bool:
        return self.home_state_volume_removed and self.credential_state_volume_removed

_DEFAULT_AGENT_PROCESS_OUTPUT_LIMIT_BYTES = 4 * 1024 * 1024
PRODUCTION_AGENT_UID_GID = "10001:10001"
PRODUCTION_AI_WIKI_ARTIFACT_PATH = PurePosixPath(
    "/opt/agent-memory-lab/raw-tools/aiwiki-toolkit.pyz"
)
PRODUCTION_AI_WIKI_RAW_TOOL_ROOT = PurePosixPath("/opt/agent-memory-lab/raw-tools")
PRODUCTION_AI_WIKI_MEDIATOR_SERVER_PATH = PurePosixPath(
    "/opt/agent-memory-lab/runtime/aiwiki_toolkit_mediator_server.py"
)
PRODUCTION_AI_WIKI_MEDIATOR_SOCKET_ROOT = PurePosixPath("/run/agent-memory-lab")
PRODUCTION_HOOK_DISPATCH_CLIENT_PATH = PurePosixPath(
    "/opt/agent-memory-lab/bin/hook-dispatch-relay"
)
PRODUCTION_HOOK_DISPATCH_SERVER_PATH = PurePosixPath(
    "/opt/agent-memory-lab/runtime/hook_dispatch_mediator_server.py"
)
PRODUCTION_HOOK_DISPATCH_PRIVATE_ROOT = PurePosixPath("/run/agent-memory-lab/hook-dispatch")
PRODUCTION_HOOK_DISPATCH_SOCKET_PATH = (
    PRODUCTION_AI_WIKI_MEDIATOR_SOCKET_ROOT / "hook-dispatch.sock"
)
PRODUCTION_HOOK_TERMINATION_TIMEOUT_SECONDS = 1.0
PRODUCTION_HOOK_INPUT_LIMIT_BYTES = 64 * 1024
PRODUCTION_HOOK_OUTPUT_LIMIT_BYTES = 64 * 1024


@dataclass(frozen=True)
class RepositoryRevisionEvaluatorBinding:
    """One exact synthetic repository revision's evaluator implementation."""

    repository_revision: str
    evaluator_image: str
    evaluator: Evaluator
    resources: EvaluatorResourceProfile = EvaluatorResourceProfile()

    def __post_init__(self) -> None:
        if not isinstance(self.repository_revision, str) or not self.repository_revision:
            raise ValueError("repository_revision must be a non-empty string")
        if not isinstance(self.evaluator_image, str) or not self.evaluator_image:
            raise ValueError("evaluator_image must be a non-empty string")
        if not isinstance(self.evaluator, Evaluator):
            raise ValueError("evaluator must implement Evaluator")
        if type(self.resources) is not EvaluatorResourceProfile:
            raise ValueError("resources must be an EvaluatorResourceProfile")


def _require_docker_bind_source(source: Path, *, label: str) -> None:
    if "," in os.fspath(source):
        raise ValueError(f"{label} bind source must not contain a comma")


def _validate_memory_state_policy_sources(
    state_root: Path,
    policy: MemoryStatePathPolicy,
) -> None:
    if not state_root.is_dir():
        raise OSError("a path-scoped memory binding source must be a directory")
    for relative_path, expected_kind in (
        *((path, "file") for path in policy.writable_files),
        *((path, "directory") for path in policy.writable_directories),
    ):
        source = state_root
        for part in relative_path.parts:
            source = source / part
            if source.is_symlink():
                raise OSError("a writable state path cannot contain a symbolic link")
        resolved = source.resolve(strict=True)
        if not resolved.is_relative_to(state_root):
            raise OSError("a writable state path escaped its state root")
        if expected_kind == "file" and not resolved.is_file():
            raise OSError("a declared writable state file is not a regular file")
        if expected_kind == "directory" and not resolved.is_dir():
            raise OSError("a declared writable state directory is not a real directory")


def _verify_sealed_regular_file(
    source: Path,
    metadata: os.stat_result,
    seal: HarnessSourceFileSeal,
) -> None:
    """Revalidate an authorized inode through the descriptor used to hash it."""

    if (
        not stat.S_ISREG(metadata.st_mode)
        or metadata.st_dev != seal.device
        or metadata.st_ino != seal.inode
        or stat.S_IMODE(metadata.st_mode) != seal.mode
    ):
        raise OSError("sealed source identity or mode changed")
    no_follow = getattr(os, "O_NOFOLLOW", None)
    if no_follow is None:
        raise OSError("sealed source no-follow verification is unavailable")
    descriptor = os.open(source, os.O_RDONLY | no_follow)
    try:
        opened_metadata = os.fstat(descriptor)
        if (
            not stat.S_ISREG(opened_metadata.st_mode)
            or opened_metadata.st_dev != seal.device
            or opened_metadata.st_ino != seal.inode
            or stat.S_IMODE(opened_metadata.st_mode) != seal.mode
        ):
            raise OSError("sealed source identity or mode changed while opening")
        digest = hashlib.sha256()
        while chunk := os.read(descriptor, 1024 * 1024):
            digest.update(chunk)
    finally:
        os.close(descriptor)
    path_metadata = source.lstat()
    if (
        not stat.S_ISREG(path_metadata.st_mode)
        or path_metadata.st_dev != seal.device
        or path_metadata.st_ino != seal.inode
        or stat.S_IMODE(path_metadata.st_mode) != seal.mode
    ):
        raise OSError("sealed source identity or mode changed while hashing")
    if not hmac.compare_digest(digest.hexdigest(), seal.content_sha256):
        raise OSError("sealed source content changed")


@dataclass(frozen=True)
class _DockerBindSourceSeal:
    """The host pathname identity Docker is authorized to resolve for a bind."""

    source: Path
    device: int
    inode: int
    file_type: int
    source_file_seal: HarnessSourceFileSeal | None = None

    @classmethod
    def capture(
        cls,
        source: Path,
        *,
        source_file_seal: HarnessSourceFileSeal | None = None,
    ) -> _DockerBindSourceSeal:
        metadata = source.lstat()
        file_type = stat.S_IFMT(metadata.st_mode)
        if file_type not in (stat.S_IFREG, stat.S_IFDIR):
            raise OSError("bind source must be a real regular file or directory")
        if source_file_seal is not None:
            _verify_sealed_regular_file(source, metadata, source_file_seal)
        return cls(
            source=source,
            device=metadata.st_dev,
            inode=metadata.st_ino,
            file_type=file_type,
            source_file_seal=source_file_seal,
        )

    def verify(self) -> None:
        metadata = self.source.lstat()
        if (
            metadata.st_dev != self.device
            or metadata.st_ino != self.inode
            or stat.S_IFMT(metadata.st_mode) != self.file_type
        ):
            raise OSError("bind source identity changed")
        if self.source_file_seal is not None:
            _verify_sealed_regular_file(
                self.source,
                metadata,
                self.source_file_seal,
            )


def _capture_docker_bind_source_seals(
    *,
    candidate_source: Path,
    visible_guard_root: Path | None,
    memory_mount_bindings: tuple[HarnessMemoryMountBinding, ...],
    hook_handler_bindings: tuple[HarnessHookHandlerBinding, ...] = (),
) -> tuple[_DockerBindSourceSeal, ...]:
    sources: list[tuple[Path, HarnessSourceFileSeal | None]] = [(candidate_source, None)]
    if visible_guard_root is not None:
        sources.append((visible_guard_root, None))
    for binding in memory_mount_bindings:
        sources.append((binding.host_source, binding.source_file_seal))
        if binding.path_policy is not None:
            sources.extend(
                (binding.host_source.joinpath(*relative_path.parts), None)
                for relative_path in binding.path_policy.writable_paths
            )
    sources.extend(
        (binding.host_source, binding.source_file_seal) for binding in hook_handler_bindings
    )
    return tuple(
        _DockerBindSourceSeal.capture(source, source_file_seal=source_file_seal)
        for source, source_file_seal in sources
    )


def _copy_verified_guard_from_open_descriptor(
    *,
    source: Path,
    source_metadata: os.stat_result,
    target: Path,
    guard_id: str,
    expected_sha256: str,
) -> None:
    """Hash and copy exactly the bytes read from one no-follow source descriptor."""

    no_follow = getattr(os, "O_NOFOLLOW", None)
    if no_follow is None:
        raise GuardAssetDivergence(f"authoritative guard source is unavailable: {guard_id}")
    source_descriptor: int | None = None
    target_descriptor: int | None = None
    try:
        source_descriptor = os.open(source, os.O_RDONLY | no_follow)
        opened_source_metadata = os.fstat(source_descriptor)
        if not _same_guard_file_identity(source_metadata, opened_source_metadata):
            raise GuardAssetDivergence(f"authoritative guard source is unavailable: {guard_id}")
        target_descriptor = os.open(
            target,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | no_follow,
            0o400,
        )
        digest = hashlib.sha256()
        while chunk := os.read(source_descriptor, 1024 * 1024):
            digest.update(chunk)
            _write_descriptor_all(target_descriptor, chunk)
        os.fsync(target_descriptor)
        source_after_read = os.fstat(source_descriptor)
        source_path_after_read = source.lstat()
        if not (
            _same_guard_file_identity(source_metadata, source_after_read)
            and _same_guard_file_identity(source_metadata, source_path_after_read)
        ):
            raise GuardAssetDivergence(f"authoritative guard source is unavailable: {guard_id}")
        if not hmac.compare_digest(digest.hexdigest(), expected_sha256):
            raise GuardAssetDivergence(f"authoritative guard hash changed: {guard_id}")
        os.fchmod(target_descriptor, 0o444)
        os.fsync(target_descriptor)
        target_metadata = os.fstat(target_descriptor)
        if not stat.S_ISREG(target_metadata.st_mode):
            raise GuardAssetDivergence(f"authoritative guard target is unavailable: {guard_id}")
        target_path_metadata = target.lstat()
        if not _same_guard_inode_and_mode(target_metadata, target_path_metadata):
            raise GuardAssetDivergence(f"authoritative guard target is unavailable: {guard_id}")
    except GuardAssetDivergence:
        raise
    except OSError as error:
        raise GuardAssetDivergence(
            f"authoritative guard source is unavailable: {guard_id}"
        ) from error
    finally:
        if target_descriptor is not None:
            os.close(target_descriptor)
        if source_descriptor is not None:
            os.close(source_descriptor)

    _recheck_materialized_guard_target(
        target=target,
        expected_metadata=target_metadata,
        guard_id=guard_id,
        expected_sha256=expected_sha256,
        no_follow=no_follow,
    )


def _same_guard_file_identity(
    expected: os.stat_result,
    observed: os.stat_result,
) -> bool:
    return (
        stat.S_ISREG(observed.st_mode)
        and observed.st_dev == expected.st_dev
        and observed.st_ino == expected.st_ino
        and stat.S_IMODE(observed.st_mode) == stat.S_IMODE(expected.st_mode)
        and observed.st_uid == expected.st_uid
        and observed.st_size == expected.st_size
        and observed.st_mtime_ns == expected.st_mtime_ns
        and observed.st_ctime_ns == expected.st_ctime_ns
    )


def _same_guard_inode_and_mode(
    expected: os.stat_result,
    observed: os.stat_result,
) -> bool:
    return (
        stat.S_ISREG(observed.st_mode)
        and observed.st_dev == expected.st_dev
        and observed.st_ino == expected.st_ino
        and stat.S_IMODE(observed.st_mode) == stat.S_IMODE(expected.st_mode)
        and observed.st_uid == expected.st_uid
        and observed.st_size == expected.st_size
    )


def _write_descriptor_all(descriptor: int, content: bytes) -> None:
    remaining = memoryview(content)
    while remaining:
        written = os.write(descriptor, remaining)
        if written <= 0:
            raise OSError("guard target stopped accepting bytes")
        remaining = remaining[written:]


def _recheck_materialized_guard_target(
    *,
    target: Path,
    expected_metadata: os.stat_result,
    guard_id: str,
    expected_sha256: str,
    no_follow: int,
) -> None:
    descriptor: int | None = None
    try:
        descriptor = os.open(target, os.O_RDONLY | no_follow)
        opened_metadata = os.fstat(descriptor)
        if not _same_guard_inode_and_mode(expected_metadata, opened_metadata):
            raise GuardAssetDivergence(f"authoritative guard target is unavailable: {guard_id}")
        digest = hashlib.sha256()
        while chunk := os.read(descriptor, 1024 * 1024):
            digest.update(chunk)
        if not hmac.compare_digest(digest.hexdigest(), expected_sha256):
            raise GuardAssetDivergence(f"authoritative guard target hash changed: {guard_id}")
        if not _same_guard_inode_and_mode(expected_metadata, target.lstat()):
            raise GuardAssetDivergence(f"authoritative guard target is unavailable: {guard_id}")
    except GuardAssetDivergence:
        raise
    except OSError as error:
        raise GuardAssetDivergence(
            f"authoritative guard target is unavailable: {guard_id}"
        ) from error
    finally:
        if descriptor is not None:
            os.close(descriptor)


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


class _EvaluationCancellationRequested(_InvocationInfrastructureFailure):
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


def _bounded_agent_process_runner(
    arguments: tuple[str, ...],
    timeout_seconds: float,
    output_limit_bytes: int,
    termination_timeout_seconds: float,
    *,
    output_observer: Callable[[], None] | None = None,
    output_stream_observer: Callable[[BoundedSubprocessOutputStream], None] | None = None,
    process_running_observer: Callable[[], None] | None = None,
    process_running_observation_interval_seconds: float = 60.0,
    session_projector: AgentSessionJsonlProjector | None = None,
) -> BoundedSubprocessResult:
    return run_bounded_subprocess(
        arguments,
        timeout_seconds=timeout_seconds,
        termination_timeout_seconds=termination_timeout_seconds,
        output_limit_bytes=output_limit_bytes,
        output_observer=output_observer,
        output_stream_observer=output_stream_observer,
        process_running_observer=process_running_observer,
        process_running_observation_interval_seconds=(
            process_running_observation_interval_seconds
        ),
        session_projector=session_projector,
    )


def _captured_text_output_evidence(
    *,
    stdout: str,
    stderr: str,
    output_limit_bytes: int,
    streams_truncated: bool,
    termination_requested: bool,
    process_reaped: bool,
    streams_drained: bool,
    process_group_quiescent: bool,
) -> AgentProcessOutputEvidence:
    stdout_bytes = stdout.encode("utf-8")
    stderr_bytes = stderr.encode("utf-8")
    return AgentProcessOutputEvidence(
        output_limit_bytes=max(
            output_limit_bytes,
            len(stdout_bytes) + len(stderr_bytes),
        ),
        stdout=AgentProcessStreamCaptureEvidence(
            observed_bytes=len(stdout_bytes),
            captured_bytes=len(stdout_bytes),
            observed_sha256=hashlib.sha256(stdout_bytes).hexdigest(),
            truncated=streams_truncated,
        ),
        stderr=AgentProcessStreamCaptureEvidence(
            observed_bytes=len(stderr_bytes),
            captured_bytes=len(stderr_bytes),
            observed_sha256=hashlib.sha256(stderr_bytes).hexdigest(),
            truncated=streams_truncated,
        ),
        output_limit_exceeded=False,
        termination_requested=termination_requested,
        process_reaped=process_reaped,
        streams_drained=streams_drained,
        process_group_quiescent=process_group_quiescent,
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
        evaluator_image: str | None = None,
        evaluator: Evaluator | None = None,
        evaluator_bindings: tuple[RepositoryRevisionEvaluatorBinding, ...] = (),
        command_runner: CommandRunner = _subprocess_runner,
        agent_process_runner: AgentProcessRunner = _bounded_agent_process_runner,
        agent_process_output_limit_bytes: int = _DEFAULT_AGENT_PROCESS_OUTPUT_LIMIT_BYTES,
        monotonic_clock: Callable[[], float] = time.monotonic,
        production_run_id: str | None = None,
    ) -> None:
        if not agent_image:
            raise ValueError("Docker agent image name must not be empty")
        if type(evaluator_bindings) is not tuple or any(
            type(binding) is not RepositoryRevisionEvaluatorBinding
            for binding in evaluator_bindings
        ):
            raise ValueError(
                "evaluator_bindings must contain RepositoryRevisionEvaluatorBinding values"
            )
        if evaluator_bindings:
            if evaluator_image is not None or evaluator is not None:
                raise ValueError(
                    "revision evaluator bindings cannot be combined with a default evaluator"
                )
            revisions = tuple(binding.repository_revision for binding in evaluator_bindings)
            if len(revisions) != len(set(revisions)):
                raise ValueError("repository revision evaluator bindings must be unique")
        elif not evaluator_image or not isinstance(evaluator, Evaluator):
            raise ValueError("a default evaluator image and implementation are required")
        if (
            type(agent_process_output_limit_bytes) is not int
            or agent_process_output_limit_bytes <= 0
        ):
            raise ValueError("agent_process_output_limit_bytes must be a positive int")
        if production_run_id is not None:
            validate_stable_identifier("production_run_id", production_run_id)
        self._agent_image = agent_image
        self._evaluator_image = evaluator_image
        self._evaluator = evaluator
        self._evaluator_bindings = evaluator_bindings
        self._run_command = command_runner
        self._run_agent_process = agent_process_runner
        self._agent_process_output_limit_bytes = agent_process_output_limit_bytes
        self._monotonic_clock = monotonic_clock
        self._production_run_id = production_run_id
        self._learning_evaluation_lock = threading.Lock()
        self._learning_evaluator_container_names: set[str] = set()
        self._new_five_native_build_scope = None
        self._new_five_execution_started = False
        self._public_repository_link_scope = None
        self._pytest_cache_execution_scope = None
        self._matplotlib_diagnostic_artifact_scope = None
        self._matplotlib_diagnostic_artifact_preparations = {}

    def configure_matplotlib_diagnostic_artifacts(self, scope):
        from agent_memory_lab.execution.new_five_matplotlib_artifacts import MatplotlibDiagnosticArtifactScope
        if type(scope) is not MatplotlibDiagnosticArtifactScope:
            raise ValueError("exact Matplotlib diagnostic artifact scope required")
        scope.require_image(self._agent_image)
        if (self._new_five_execution_started or self._matplotlib_diagnostic_artifact_scope not in (None, scope)
                or not self.learning_evaluation_quiescent):
            raise ValueError("Matplotlib diagnostic artifact scope is immutable after execution")
        self._matplotlib_diagnostic_artifact_scope = scope
        return scope.metadata()

    @property
    def matplotlib_diagnostic_artifact_scope(self):
        return self._matplotlib_diagnostic_artifact_scope

    def prepare_matplotlib_diagnostic_artifacts(self, workspace_manager, bindings=()):
        from agent_memory_lab.workspace.manager import WorkspaceManager
        scope = self._matplotlib_diagnostic_artifact_scope
        if scope is None:
            return
        if type(workspace_manager) is not WorkspaceManager:
            raise ValueError("exact owned workspace manager required")
        seal = workspace_manager.prepare_matplotlib_diagnostic_artifacts(owner=self, scope=scope, bindings=bindings)
        if seal.candidate in self._matplotlib_diagnostic_artifact_preparations:
            raise ValueError("diagnostic artifact mountpoint was already prepared")
        self._matplotlib_diagnostic_artifact_preparations[seal.candidate] = seal

    def _matplotlib_artifact_preparation(self, request, candidate_source, bindings):
        scope = self._matplotlib_diagnostic_artifact_scope
        if scope is None:
            return None
        if not getattr(request, "learning_session", False):
            raise ValueError("Matplotlib diagnostic policy requires an actual learning session")
        seal = self._matplotlib_diagnostic_artifact_preparations.get(candidate_source)
        if seal is None:
            raise ValueError("Matplotlib diagnostic output preparation is absent")
        seal.require(owner=self, scope=scope, task_id=request.coding_task_id,
            candidate=candidate_source, bindings=bindings)
        return seal

    def configure_pytest_cache_execution(self, scope):
        from agent_memory_lab.execution.new_five_pytest_cache import NewFivePytestCacheScope
        if type(scope) is not NewFivePytestCacheScope:
            raise ValueError("exact finite Pytest cache execution scope required")
        scope.require_image(self._agent_image)
        if (self._new_five_execution_started or self._pytest_cache_execution_scope not in (None, scope)
                or not self.learning_evaluation_quiescent):
            raise ValueError("Pytest cache execution scope is immutable after task execution begins")
        self._pytest_cache_execution_scope = scope
        return scope.metadata()

    @property
    def pytest_cache_execution_scope(self):
        return self._pytest_cache_execution_scope

    def configure_public_repository_links(self, scope):
        from agent_memory_lab.execution.new_five_public_links import NewFivePublicLinkScope
        if type(scope) is not NewFivePublicLinkScope:
            raise ValueError("exact finite public repository link scope required")
        metadata = scope.metadata()
        if (self._new_five_execution_started or self._public_repository_link_scope not in (None, scope)
                or not self.learning_evaluation_quiescent):
            raise ValueError("public repository link scope is immutable after task execution begins")
        self._public_repository_link_scope = scope
        return metadata

    @property
    def public_repository_link_scope(self):
        return self._public_repository_link_scope

    def configure_new_five_native_build(self, scope):
        """Bind one source-pinned scientific task scope before any task opens."""
        from agent_memory_lab.execution.new_five_native_build import NewFiveNativeBuildScope
        if type(scope) is not NewFiveNativeBuildScope:
            raise ValueError("exact new-five native build scope required")
        scope.__post_init__()
        scope.require_image(self._agent_image)
        if (self._new_five_execution_started or self._new_five_native_build_scope not in (None, scope)
                or not self.learning_evaluation_quiescent):
            raise ValueError("native build execution scope is immutable while owned by this environment")
        self._new_five_native_build_scope = scope
        return scope.metadata()

    @property
    def new_five_native_build_scope(self):
        return self._new_five_native_build_scope

    @property
    def learning_evaluation_quiescent(self) -> bool:
        with self._learning_evaluation_lock:
            return not self._learning_evaluator_container_names

    def stop_learning_evaluation_containers(self, timeout_seconds: float) -> bool:
        if (
            isinstance(timeout_seconds, bool)
            or not isinstance(timeout_seconds, (int, float))
            or timeout_seconds <= 0
        ):
            raise ValueError("timeout_seconds must be positive")
        with self._learning_evaluation_lock:
            names = tuple(sorted(self._learning_evaluator_container_names))
        if not names:
            return True
        deadline = self._monotonic_clock() + float(timeout_seconds)
        removed = True
        for name in names:
            remaining = deadline - self._monotonic_clock()
            if remaining <= 0:
                return False
            removed = self._remove_container(name, remaining) and removed
        return removed

    @contextmanager
    def _track_learning_evaluator_container(self, container_name: str) -> Iterator[None]:
        with self._learning_evaluation_lock:
            if container_name in self._learning_evaluator_container_names:
                raise DockerExecutionError("evaluator container identity was reused")
            self._learning_evaluator_container_names.add(container_name)
        try:
            yield
        finally:
            with self._learning_evaluation_lock:
                self._learning_evaluator_container_names.discard(container_name)

    def open_coding_task_environment(
        self, request: OpenCodingTaskEnvironmentRequest
    ) -> CodingTaskEnvironment:
        if self._new_five_native_build_scope is not None:
            self._new_five_native_build_scope.require_task(request.coding_task_id)
        if self._pytest_cache_execution_scope is not None:
            self._pytest_cache_execution_scope.require_task(request.coding_task_id)
        self._new_five_execution_started = True
        candidate_source = request.candidate_source.resolve()
        try:
            _require_docker_bind_source(candidate_source, label="candidate")
        except ValueError as error:
            raise CodingTaskEnvironmentOpenError(
                str(error),
                resource_disposition=EnvironmentResourceDisposition.NOT_CREATED,
            ) from error
        if not candidate_source.is_dir():
            raise CodingTaskEnvironmentOpenError(
                "candidate source must be an existing directory",
                resource_disposition=EnvironmentResourceDisposition.NOT_CREATED,
            )
        visible_guard_root = None
        if request.visible_guard_root is not None:
            visible_guard_root = request.visible_guard_root.resolve()
            try:
                _require_docker_bind_source(visible_guard_root, label="visible guard")
            except ValueError as error:
                raise CodingTaskEnvironmentOpenError(
                    str(error),
                    resource_disposition=EnvironmentResourceDisposition.NOT_CREATED,
                ) from error
            if not visible_guard_root.is_dir():
                raise CodingTaskEnvironmentOpenError(
                    "visible guard root must be an existing directory",
                    resource_disposition=EnvironmentResourceDisposition.NOT_CREATED,
                )
        memory_mount_bindings = self._resolve_memory_mount_bindings(
            request.memory_mount_bindings,
            candidate_source=candidate_source,
        )
        try:
            bind_source_seals = _capture_docker_bind_source_seals(
                candidate_source=candidate_source,
                visible_guard_root=visible_guard_root,
                memory_mount_bindings=memory_mount_bindings,
                hook_handler_bindings=request.authoritative_hook_handlers,
            )
        except OSError as error:
            raise CodingTaskEnvironmentOpenError(
                "bind source identity validation failed",
                resource_disposition=EnvironmentResourceDisposition.NOT_CREATED,
            ) from error
        return self._create_coding_task_environment(
            request=request,
            candidate_source=candidate_source,
            visible_guard_root=visible_guard_root,
            memory_mount_bindings=memory_mount_bindings,
            bind_source_seals=bind_source_seals,
        )

    def _create_coding_task_environment(
        self,
        *,
        request: OpenCodingTaskEnvironmentRequest,
        candidate_source: Path,
        visible_guard_root: Path | None,
        memory_mount_bindings: tuple[HarnessMemoryMountBinding, ...],
        bind_source_seals: tuple[_DockerBindSourceSeal, ...],
    ) -> CodingTaskEnvironment:
        return _DockerCodingTaskEnvironment(
            candidate_source=candidate_source,
            visible_guard_root=visible_guard_root,
            memory_mount_bindings=memory_mount_bindings,
            bind_source_seals=bind_source_seals,
            image=self._agent_image,
            command_runner=self._run_command,
            agent_process_runner=self._run_agent_process,
            agent_process_output_limit_bytes=self._agent_process_output_limit_bytes,
            monotonic_clock=self._monotonic_clock,
            task_position=request.task_position,
            policy_resolution_id=request.policy_resolution_id,
            policies=request.policies,
            coding_task_id=request.coding_task_id,
            production_run_id=self._production_run_id,
            authoritative_tool_mediator_enabled=bool(request.authoritative_tool_descriptors),
            authoritative_hook_handlers=request.authoritative_hook_handlers,
            learning_session=getattr(request, "learning_session", False),
            new_five_native_build_scope=self._new_five_native_build_scope,
            matplotlib_diagnostic_artifact_preparation=self._matplotlib_artifact_preparation(request, candidate_source, memory_mount_bindings),
        )

    @staticmethod
    def _resolve_memory_mount_bindings(
        bindings: tuple[HarnessMemoryMountBinding, ...],
        *,
        candidate_source: Path,
    ) -> tuple[HarnessMemoryMountBinding, ...]:
        resolved: list[HarnessMemoryMountBinding] = []
        for binding in bindings:
            lexical_source = Path(os.path.abspath(binding.host_source))
            try:
                lexical_metadata = lexical_source.lstat()
                if stat.S_ISLNK(lexical_metadata.st_mode):
                    raise OSError("symbolic-link sources are not allowed")
                if not (
                    stat.S_ISREG(lexical_metadata.st_mode) or stat.S_ISDIR(lexical_metadata.st_mode)
                ):
                    raise OSError("source is not a regular file or directory")
                source = lexical_source.resolve(strict=True)
                resolved_metadata = source.lstat()
                if (
                    resolved_metadata.st_dev != lexical_metadata.st_dev
                    or resolved_metadata.st_ino != lexical_metadata.st_ino
                    or stat.S_IFMT(resolved_metadata.st_mode)
                    != stat.S_IFMT(lexical_metadata.st_mode)
                ):
                    raise OSError("source identity changed while resolving")
            except OSError as error:
                raise CodingTaskEnvironmentOpenError(
                    "memory mount source must be an existing real file or directory",
                    resource_disposition=EnvironmentResourceDisposition.NOT_CREATED,
                ) from error
            if "," in str(source):
                raise CodingTaskEnvironmentOpenError(
                    "memory mount source must be an existing real file or directory",
                    resource_disposition=EnvironmentResourceDisposition.NOT_CREATED,
                )
            if binding.source_file_seal is not None:
                try:
                    _verify_sealed_regular_file(
                        lexical_source,
                        lexical_metadata,
                        binding.source_file_seal,
                    )
                except OSError as error:
                    raise CodingTaskEnvironmentOpenError(
                        "memory mount source seal validation failed",
                        resource_disposition=EnvironmentResourceDisposition.NOT_CREATED,
                    ) from error
            if source.is_relative_to(candidate_source) or candidate_source.is_relative_to(source):
                raise CodingTaskEnvironmentOpenError(
                    "memory mount source must be isolated from the candidate workspace",
                    resource_disposition=EnvironmentResourceDisposition.NOT_CREATED,
                )
            if binding.path_policy is not None:
                try:
                    _validate_memory_state_policy_sources(
                        source,
                        binding.path_policy,
                    )
                    verify_memory_state_package_seals(
                        source,
                        binding.package_managed_seals,
                    )
                except (MemoryStateStoreError, OSError) as error:
                    raise CodingTaskEnvironmentOpenError(
                        "memory state path policy validation failed",
                        resource_disposition=EnvironmentResourceDisposition.NOT_CREATED,
                    ) from error
            resolved.append(
                HarnessMemoryMountBinding(
                    host_source=source,
                    relative_target=binding.relative_target,
                    writable=binding.writable,
                    mount_target=binding.mount_target,
                    path_policy=binding.path_policy,
                    package_managed_seals=binding.package_managed_seals,
                    source_file_seal=binding.source_file_seal,
                )
            )
        return tuple(resolved)

    def run_evaluation_phase(self, request: EvaluationPhaseRequest) -> EvaluationPhaseExecution:
        if self._pytest_cache_execution_scope is not None:
            if request.repository_source is None:
                raise ValueError("Pytest cache evaluation requires its pinned repository source")
            self._pytest_cache_execution_scope.require_revision(request.repository_source.revision)
        self._new_five_execution_started = True
        invocations = request.invocation_plan.invocations_for(request.phase)
        if not invocations:
            raise DockerExecutionError("evaluation phase has no required invocations")
        evaluator_binding = self._resolve_evaluator_binding(request.repository_source)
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
            try:
                _require_docker_bind_source(candidate, label="candidate")
            except ValueError as error:
                raise DockerExecutionError(str(error)) from error
            if not candidate.is_dir():
                raise DockerExecutionError("candidate snapshot must be an existing directory")
            candidate_python_root = candidate.joinpath(
                *request.candidate_python_path.parts
            ).resolve()
            if (
                not candidate_python_root.is_relative_to(candidate)
                or not candidate_python_root.is_dir()
            ):
                raise DockerExecutionError(
                    "candidate_python_path must name a directory inside the candidate snapshot"
                )
            if not scenario_root.is_dir():
                raise DockerExecutionError("scenario bundle must be an existing directory")
            with tempfile.TemporaryDirectory(prefix="agent-memory-lab-guards-") as overlay_raw:
                overlay = Path(overlay_raw)
                try:
                    _require_docker_bind_source(overlay, label="authoritative guard")
                except ValueError as error:
                    raise DockerExecutionError(str(error)) from error
                self._materialize_verified_guards(scenario_root, guards.values(), overlay)
                for index, invocation in enumerate(invocations):
                    if (
                        request.cancellation_signal is not None
                        and request.cancellation_signal.is_set()
                    ):
                        infrastructure_reason = "evaluation cancelled by external supervisor"
                        observations.extend(
                            self._not_run_observations(invocations[index:], infrastructure_reason)
                        )
                        break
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
                    guard = guards[invocation.guard_id]
                    container_name = f"agent-memory-lab-evaluator-{uuid.uuid4().hex}"
                    with self._evaluation_candidate_for_guard(
                        candidate=candidate,
                        guard_overlay=overlay,
                        guard=guard,
                        repository_source=request.repository_source,
                        scenario_root=scenario_root,
                    ) as invocation_candidate:
                        with self._track_learning_evaluator_container(container_name):
                            (
                                observation,
                                detail,
                                removed,
                                failure,
                                evidence,
                            ) = self._run_guard_invocation(
                                candidate=invocation_candidate,
                                candidate_python_path=request.candidate_python_path,
                                guard_overlay=overlay,
                                guard=guard,
                                evaluator_binding=evaluator_binding,
                                invocation_id=invocation.invocation_id,
                                partition=invocation.partition,
                                invocation_tracker=invocation_tracker,
                                invocation_timeout=float(
                                    request.phase_deadline_policy.evaluation_invocation_timeout_seconds
                                ),
                                phase_deadline=phase_tracker.deadline_monotonic,
                                removal_timeout=float(
                                    request.phase_deadline_policy.environment_close_timeout_seconds
                                ),
                                container_name=container_name,
                                cancellation_signal=request.cancellation_signal,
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

    def _resolve_evaluator_binding(
        self,
        repository_source: TaskRepositorySource | None,
    ) -> RepositoryRevisionEvaluatorBinding:
        if not self._evaluator_bindings:
            assert self._evaluator_image is not None
            assert self._evaluator is not None
            return RepositoryRevisionEvaluatorBinding(
                repository_revision="default",
                evaluator_image=self._evaluator_image,
                evaluator=self._evaluator,
            )
        revision = None if repository_source is None else repository_source.revision
        matches = tuple(
            binding
            for binding in self._evaluator_bindings
            if binding.repository_revision == revision
        )
        if len(matches) != 1:
            raise DockerExecutionError(
                "CodingTask has no exact evaluator binding for its synthetic revision"
            )
        return matches[0]

    def _materialize_verified_guards(
        self,
        scenario_root: Path,
        guards: Iterable[AuthoritativeGuardDescriptor],
        overlay: Path,
    ) -> None:
        for guard in guards:
            source = scenario_root / Path(*guard.source_path.parts)
            try:
                source_metadata = source.lstat()
                resolved_source = source.resolve(strict=True)
            except OSError as error:
                raise GuardAssetDivergence(
                    f"authoritative guard source is unavailable: {guard.guard_id}"
                ) from error
            if (
                stat.S_ISLNK(source_metadata.st_mode)
                or not stat.S_ISREG(source_metadata.st_mode)
                or resolved_source != source
                or not source.is_relative_to(scenario_root)
            ):
                raise GuardAssetDivergence(
                    f"authoritative guard source is unavailable: {guard.guard_id}"
                )
            required_mount_root = PurePosixPath("/authoritative") / guard.visibility.value
            if not guard.evaluator_mount_path.is_relative_to(required_mount_root):
                raise GuardAssetDivergence(
                    f"authoritative guard mount escaped its partition: {guard.guard_id}"
                )
            relative_mount = guard.evaluator_mount_path.relative_to("/")
            target = overlay / Path(*relative_mount.relative_to("authoritative").parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            _copy_verified_guard_from_open_descriptor(
                source=source,
                source_metadata=source_metadata,
                target=target,
                guard_id=guard.guard_id,
                expected_sha256=guard.content_sha256,
            )

    @contextmanager
    def _evaluation_candidate_for_guard(
        self,
        *,
        candidate: Path,
        guard_overlay: Path,
        guard: AuthoritativeGuardDescriptor,
        repository_source: TaskRepositorySource | None,
        scenario_root: Path,
    ) -> Iterator[Path]:
        if guard.repository_test is None:
            yield candidate
            return
        relative_mount = guard.evaluator_mount_path.relative_to("/authoritative")
        patch = guard_overlay / Path(*relative_mount.parts)
        if repository_source is None:
            raise GuardAssetDivergence("repository-test evaluation has no task repository source")
        lexical_bundle = scenario_root / Path(*repository_source.bundle_path.parts)
        bundle = lexical_bundle.resolve()
        if bundle != lexical_bundle or not bundle.is_relative_to(scenario_root):
            raise GuardAssetDivergence("repository baseline bundle escaped its scenario")
        with tempfile.TemporaryDirectory(prefix="agent-memory-lab-repository-test-") as staging_raw:
            try:
                public_link_scope = self._public_repository_link_scope
                if (public_link_scope is not None
                        and repository_source.revision not in {revision for _, revision in public_link_scope.task_revisions}):
                    raise GuardAssetDivergence("repository source revision differs from its pinned public-link scope")
                native_scope = getattr(self, "_new_five_native_build_scope", None)
                staged = stage_repository_test_candidate(
                    candidate=candidate,
                    patch=patch,
                    destination=Path(staging_raw) / "candidate",
                    baseline_bundle=bundle,
                    baseline_revision=repository_source.revision,
                    baseline_sha256=repository_source.content_sha256,
                    test_plan=guard.repository_test,
                    **({"public_repository_link_scope": public_link_scope} if public_link_scope is not None else {}),
                    **({"formal_test_artifact_directory": "/workspace/result_images"}
                       if native_scope is not None and native_scope.repo_id == "matplotlib" else {}),
                )
            except RepositoryTestStagingError as error:
                raise GuardAssetDivergence(str(error)) from error
            yield staged

    def _run_guard_invocation(
        self,
        *,
        candidate: Path,
        candidate_python_path: PurePosixPath,
        guard_overlay: Path,
        guard: AuthoritativeGuardDescriptor,
        evaluator_binding: RepositoryRevisionEvaluatorBinding,
        invocation_id: str,
        partition: EvaluationPartition | None,
        invocation_tracker: LifecycleDeadlineTracker,
        invocation_timeout: float,
        phase_deadline: float,
        removal_timeout: float,
        container_name: str,
        cancellation_signal: object | None,
    ) -> tuple[TestObservation, PrivateTestDetail, bool, str | None, LifecyclePhaseEvidence,]:
        container_id: str | None = None
        uncertain_container_name: str | None = None
        uncertain_cleanup_deadline: float | None = None
        termination_reason = LifecycleTerminationReason.COMPLETED
        termination_attribution: IncidentActor | None = None
        exit_code: int | None = None
        try:
            if cancellation_signal is not None and cancellation_signal.is_set():
                raise _EvaluationCancellationRequested(
                    "evaluation cancelled by external supervisor"
                )
            try:
                create_command = self._evaluator_create_command(
                    candidate,
                    candidate_python_path,
                    guard_overlay,
                    guard,
                    evaluator_binding,
                    partition=partition,
                    container_name=container_name,
                )
                created = self._run_command(
                    create_command,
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
            if cancellation_signal is not None and cancellation_signal.is_set():
                raise _EvaluationCancellationRequested(
                    "evaluation cancelled by external supervisor"
                )
            started = self._run_command(
                ("docker", "start", container_id),
                self._remaining_invocation_seconds(invocation_tracker),
            )
            if started.returncode != 0:
                reason = started.stderr.strip() or "evaluator container start failed"
                raise _InvocationInfrastructureFailure(reason)
            if cancellation_signal is not None and cancellation_signal.is_set():
                raise _EvaluationCancellationRequested(
                    "evaluation cancelled by external supervisor"
                )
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
                    ) from None
                if not self._container_is_still_running(
                    container_id, phase_deadline=phase_deadline
                ):
                    raise _InvocationInfrastructureFailure(
                        "evaluator wait control plane timed out"
                    ) from None
                invocation_result = (
                    TestObservation(
                        invocation_id,
                        guard.guard_id,
                        guard.visibility,
                        TestOutcome.TIMEOUT,
                        TestExecutionState.TIMED_OUT,
                        EvaluationAttribution.CANDIDATE,
                        partition,
                    ),
                    PrivateTestDetail(invocation_id, "", "candidate invocation timed out"),
                    None,
                )
                termination_reason = LifecycleTerminationReason.DEADLINE
                termination_attribution = IncidentActor.CANDIDATE
            else:
                if cancellation_signal is not None and cancellation_signal.is_set():
                    raise _EvaluationCancellationRequested(
                        "evaluation cancelled by external supervisor"
                    )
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
                if cancellation_signal is not None and cancellation_signal.is_set():
                    raise _EvaluationCancellationRequested(
                        "evaluation cancelled by external supervisor"
                    )
                if logs.returncode != 0:
                    raise _InvocationInfrastructureFailure(
                        logs.stderr.strip() or "evaluator logs were unavailable"
                    )
                output = f"{logs.stdout}\n{logs.stderr}"
                outcome = evaluator_binding.evaluator.classify_completed_process(
                    exit_code,
                    output,
                    guard=guard,
                    partition=partition,
                )
                invocation_result = (
                    TestObservation(
                        invocation_id,
                        guard.guard_id,
                        guard.visibility,
                        outcome,
                        TestExecutionState.COMPLETED,
                        EvaluationAttribution.CANDIDATE,
                        partition,
                    ),
                    PrivateTestDetail(invocation_id, logs.stdout, logs.stderr),
                    None,
                )
        except _InvocationDeadlineExpired as error:
            termination_reason = LifecycleTerminationReason.DEADLINE
            termination_attribution = IncidentActor.INFRASTRUCTURE
            invocation_result = self._infrastructure_invocation_result(
                invocation_id, guard, partition, str(error)
            )
        except _EvaluationCancellationRequested as error:
            termination_reason = LifecycleTerminationReason.ERROR
            termination_attribution = IncidentActor.INFRASTRUCTURE
            invocation_result = self._infrastructure_invocation_result(
                invocation_id, guard, partition, str(error)
            )
        except _InvocationInfrastructureFailure as error:
            termination_reason = LifecycleTerminationReason.ERROR
            termination_attribution = IncidentActor.INFRASTRUCTURE
            invocation_result = self._infrastructure_invocation_result(
                invocation_id, guard, partition, str(error)
            )
        except subprocess.TimeoutExpired:
            reason = "evaluator control-plane operation timed out"
            termination_reason = LifecycleTerminationReason.ERROR
            termination_attribution = IncidentActor.INFRASTRUCTURE
            invocation_result = self._infrastructure_invocation_result(
                invocation_id,
                guard,
                partition,
                reason,
            )
        except OSError:
            reason = "evaluator control-plane operation failed"
            termination_reason = LifecycleTerminationReason.ERROR
            termination_attribution = IncidentActor.INFRASTRUCTURE
            invocation_result = self._infrastructure_invocation_result(
                invocation_id,
                guard,
                partition,
                reason,
            )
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
                partition,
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
        # Preserve a successful docker-wait observation even if a later logs or
        # cleanup operation fails. No exit code is invented for timeout/not-run.
        detail = replace(detail, process_exit_code=exit_code)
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
        candidate_python_path: PurePosixPath,
        guard_overlay: Path,
        guard: AuthoritativeGuardDescriptor,
        evaluator_binding: RepositoryRevisionEvaluatorBinding,
        *,
        partition: EvaluationPartition | None,
        container_name: str,
    ) -> tuple[str, ...]:
        try:
            _require_docker_bind_source(candidate, label="candidate")
            _require_docker_bind_source(guard_overlay, label="authoritative guard")
        except ValueError as error:
            raise DockerExecutionError(str(error)) from error
        python_path = PurePosixPath("/workspace").joinpath(*candidate_python_path.parts)
        resources = evaluator_binding.resources
        cache_scope = self._pytest_cache_execution_scope
        if cache_scope is not None:
            from agent_memory_lab.implementations.evaluators.swebench_evaluator import SWEBenchEvaluator
            if type(evaluator_binding.evaluator) is not SWEBenchEvaluator:
                raise ValueError("finite Pytest cache policy requires the trusted SWE evaluator")
            cache_scope.require_image(evaluator_binding.evaluator_image, formal=True)
            cache_scope.require_revision(evaluator_binding.repository_revision)
        native_arguments = ()
        scope = self._new_five_native_build_scope
        if scope is not None:
            from agent_memory_lab.execution.new_five_native_build import native_container_arguments, native_resources, native_build_execution
            scope.require_image(evaluator_binding.evaluator_image, formal=True)
            if (evaluator_binding.repository_revision not in scope.repository_revisions
                    or asdict(resources) != native_resources(native_build_execution(scope.repo_id))):
                raise ValueError("formal native build revision or resources differ from the pinned scope")
            if scope.repo_id == "matplotlib":
                from agent_memory_lab.execution.new_five_native_build import require_formal_artifact_mountpoint
                require_formal_artifact_mountpoint(candidate)
            native_arguments = native_container_arguments(scope, formal=True)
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
            str(resources.pids_limit),
            "--memory",
            resources.memory,
            "--tmpfs",
            f"/tmp:rw,noexec,nosuid,nodev,size={resources.tmpfs_size}",
            *native_arguments,
            "--mount",
            f"type=bind,src={candidate},dst=/workspace,readonly",
            "--mount",
            f"type=bind,src={guard_overlay},dst=/authoritative,readonly",
            "--workdir",
            "/workspace",
            "--env",
            f"PYTHONPATH={python_path}",
            "--env",
            "PYTHONDONTWRITEBYTECODE=1",
            "--env",
            "PYTEST_DISABLE_PLUGIN_AUTOLOAD=1",
            evaluator_binding.evaluator_image,
            *evaluator_binding.evaluator.build_process_arguments(
                guard,
                partition=partition,
                **({"pytest_cache_execution_scope": cache_scope} if cache_scope is not None else {}),
            ),
        )

    def _infrastructure_invocation_result(
        self,
        invocation_id: str,
        guard: AuthoritativeGuardDescriptor,
        partition: EvaluationPartition | None,
        reason: str,
    ) -> tuple[TestObservation, PrivateTestDetail, str]:
        return (
            TestObservation(
                invocation_id,
                guard.guard_id,
                guard.visibility,
                TestOutcome.NOT_RUN,
                TestExecutionState.NOT_RUN,
                EvaluationAttribution.INFRASTRUCTURE,
                partition,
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
                invocation.partition,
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
        agent_process_runner: AgentProcessRunner,
        agent_process_output_limit_bytes: int,
        process_termination_timeout_seconds: float,
        monotonic_clock: Callable[[], float],
        deadline_error: type[ExecutionEnvironmentError],
    ) -> None:
        self._container_id = container_id
        self._deadline_monotonic = deadline_monotonic
        self._run_command = command_runner
        self._run_agent_process = agent_process_runner
        self._agent_process_output_limit_bytes = agent_process_output_limit_bytes
        self._process_termination_timeout_seconds = process_termination_timeout_seconds
        self._monotonic_clock = monotonic_clock
        self._deadline_error = deadline_error
        self._condition = threading.Condition()
        self._grant_state = AttemptGrantState.ACTIVE
        self._grant_state_transitions = [AttemptGrantState.ACTIVE]
        self._active_request_count = 0
        self._request_sequence = 0
        self._process_transcript: list[AgentProcessTranscriptEntry] = []
        self._segments_sealed = False
        self._sealed_streams_drained = False
        self._sealed_process_groups_quiescent = False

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
        result: BoundedSubprocessResult | None = None
        partial_stdout = ""
        partial_stderr = ""
        output_evidence: AgentProcessOutputEvidence | None = None
        error_kind: str | None = None
        request_active = False
        sequence_number = 0
        started_monotonic = 0.0
        try:
            with _block_deadline_signal(), self._condition:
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
            result = self._run_agent_process(
                tuple(command),
                remaining,
                self._agent_process_output_limit_bytes,
                self._process_termination_timeout_seconds,
            )
            output_evidence = result.output_evidence
            if not output_evidence.lifecycle_proven:
                partial_stdout = result.stdout
                partial_stderr = result.stderr
                result = None
                raise BoundedSubprocessEvidenceUnproven(
                    stdout=partial_stdout,
                    stderr=partial_stderr,
                    output_evidence=output_evidence,
                )
        except BoundedSubprocessEvidenceUnproven as error:
            partial_stdout = error.stdout
            partial_stderr = error.stderr
            output_evidence = error.output_evidence
            error_kind = "lifecycle_unproven"
            raise DockerExecutionError(
                "Agent process lifecycle evidence is not proven",
                evidence_integrity=False,
            ) from error
        except BoundedSubprocessOutputLimitExceeded as error:
            partial_stdout = error.stdout
            partial_stderr = error.stderr
            output_evidence = error.output_evidence
            error_kind = "output_limit"
            raise AgentProcessOutputLimitExceeded(
                "process exceeded its bounded output quota",
                partial_stdout=partial_stdout,
                partial_stderr=partial_stderr,
                output_evidence=output_evidence,
            ) from error
        except subprocess.TimeoutExpired as error:
            partial_stdout = _timeout_stream_text(error.stdout)
            partial_stderr = _timeout_stream_text(error.stderr)[
                : AgentProcessDeadlineExceeded.max_partial_stream_characters
            ]
            output_evidence = getattr(error, "output_evidence", None)
            if output_evidence is None:
                output_evidence = _captured_text_output_evidence(
                    stdout=partial_stdout,
                    stderr=partial_stderr,
                    output_limit_bytes=self._agent_process_output_limit_bytes,
                    streams_truncated=True,
                    termination_requested=True,
                    process_reaped=False,
                    streams_drained=False,
                    process_group_quiescent=False,
                )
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
                        output_evidence=output_evidence,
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

    @property
    def streams_drained(self) -> bool:
        """Observe completed process streams without sealing the transcript segment."""

        with self._condition:
            if self._active_request_count:
                return False
            return all(
                entry.output_evidence is not None
                and entry.output_evidence.lifecycle_proven
                and entry.output_evidence.streams_drained
                for entry in self._process_transcript
            )

    def seal_segments(self) -> None:
        with self._condition:
            if self._grant_state is not AttemptGrantState.REVOKING:
                raise DockerExecutionError("evidence can only seal while the grant is revoking")
            if self._active_request_count:
                raise DockerExecutionError("cannot seal lease with active requests")
            output_evidence = tuple(entry.output_evidence for entry in self._process_transcript)
            if any(
                evidence is None or not evidence.lifecycle_proven for evidence in output_evidence
            ):
                raise DockerExecutionError(
                    "Agent process lifecycle evidence is not proven",
                    evidence_integrity=False,
                )
            self._sealed_streams_drained = all(
                evidence is not None and evidence.streams_drained for evidence in output_evidence
            )
            self._sealed_process_groups_quiescent = all(
                evidence is not None and evidence.process_group_quiescent
                for evidence in output_evidence
            )
            self._segments_sealed = True

    @property
    def sealed_streams_drained(self) -> bool:
        with self._condition:
            if not self._segments_sealed:
                raise DockerExecutionError("stream evidence is unavailable before segment seal")
            return self._sealed_streams_drained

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
        bool,
        bool,
    ]:
        with self._condition:
            if self._grant_state is not AttemptGrantState.REVOKED or not self._segments_sealed:
                raise DockerExecutionError("transport evidence is unavailable before grant revoke")
            return (
                tuple(self._grant_state_transitions),
                tuple(sorted(self._process_transcript, key=lambda entry: entry.sequence_number)),
                AgentPhaseUsageEvidence(),
                self._sealed_streams_drained,
                self._sealed_process_groups_quiescent,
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
        agent_process_runner: AgentProcessRunner,
        agent_process_output_limit_bytes: int,
        agent_started_monotonic: float,
        monotonic_clock: Callable[[], float],
    ) -> None:
        super().__init__(
            container_id=container_id,
            deadline_monotonic=agent_started_monotonic + timeout_seconds,
            command_runner=command_runner,
            agent_process_runner=agent_process_runner,
            agent_process_output_limit_bytes=agent_process_output_limit_bytes,
            process_termination_timeout_seconds=float(close_timeout_seconds),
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

    @property
    def agent_deadline_monotonic(self) -> float:
        return self._agent_started_monotonic + self._agent_timeout_seconds

    def execute_agent_process(self, request: AgentProcessRequest) -> AgentProcessResult:
        with _block_deadline_signal():
            return super().execute_agent_process(request)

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
        (
            transitions,
            transcript,
            usage,
            streams_drained,
            process_groups_quiescent,
        ) = self.sealed_transport_evidence()
        self._evidence = AgentPhaseEvidence(
            attempt_id=self._attempt_id,
            grant_id=f"{self._attempt_id}:grant",
            evidence_segment_id=f"{self._attempt_id}:evidence",
            grant_state=AttemptGrantState.REVOKED,
            evidence_segment_sealed=True,
            environment_quiescent=process_groups_quiescent,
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
            streams_drained=streams_drained,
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
        pause_signal: PauseSignal | None,
    ) -> None:
        self._environment = environment
        self._transport = transport
        self._agent_deadline_monotonic = agent_deadline_monotonic
        self._close_timeout_seconds = close_timeout_seconds
        self._monotonic_clock = monotonic_clock
        self._pause_signal = pause_signal
        self._lock = threading.Lock()
        self._close_done = threading.Event()
        self._deadline_expired = threading.Event()
        self._pause_requested = threading.Event()
        self._close_started = False
        self._selected_exit_reason: AgentPhaseExitReason | None = None
        self._close_error: BaseException | None = None
        self._watchdog: threading.Timer | None = None
        self._pause_watchdog: threading.Thread | None = None
        self._pause_watchdog_stop = threading.Event()

    @property
    def deadline_expired(self) -> bool:
        return self._deadline_expired.is_set()

    @property
    def pause_requested(self) -> bool:
        return self._pause_requested.is_set()

    def start_watchdog(self, *, enforce_agent_deadline: bool = True) -> None:
        if type(enforce_agent_deadline) is not bool:
            raise ValueError("enforce_agent_deadline must be a bool")
        if not enforce_agent_deadline:
            self._start_pause_watchdog()
            return
        remaining = self._agent_deadline_monotonic - self._monotonic_clock()
        if remaining <= 0:
            self._expire()
            return
        self._watchdog = threading.Timer(remaining, self._expire)
        self._watchdog.daemon = True
        try:
            with _block_deadline_signal():
                self._watchdog.start()
        except RuntimeError as error:
            self._watchdog = None
            raise DockerExecutionError("Agent deadline watchdog failed to start") from error
        self._start_pause_watchdog()

    def finish(self, body_error: BaseException | None) -> None:
        now = self._monotonic_clock()
        with self._lock:
            selected_exit_reason = self._selected_exit_reason
        if (
            selected_exit_reason is None
            and now < self._agent_deadline_monotonic
            and pause_is_requested(self._pause_signal)
        ):
            self._request_pause()
            with self._lock:
                selected_exit_reason = self._selected_exit_reason
        pause_selected = self.pause_requested
        deadline_selected = self.deadline_expired
        deadline_due = deadline_selected or (
            selected_exit_reason is None and now >= self._agent_deadline_monotonic
        )
        if selected_exit_reason is None and now < self._agent_deadline_monotonic:
            self._stop_watchdog()
        if isinstance(body_error, AgentPhaseDeadlineExceeded) and not deadline_due:
            if pause_selected:
                body_error = None
            else:
                body_error = DockerExecutionError(
                    "Agent deadline was reported before the resolved deadline"
                )
        control_plane_error = (
            body_error
            if isinstance(body_error, ExecutionEnvironmentError)
            and not isinstance(body_error, AgentPhaseDeadlineExceeded)
            else None
        )
        if deadline_due:
            exit_reason = AgentPhaseExitReason.DEADLINE
            agent_ended = max(now, self._agent_deadline_monotonic)
        elif pause_selected:
            # The frozen execution evidence vocabulary has no experiment-level
            # pause outcome.  EXCEPTION records the controlled process stop; the
            # neutral BenchmarkRunPauseEvidence above this layer disambiguates it.
            exit_reason = AgentPhaseExitReason.EXCEPTION
            agent_ended = min(now, self._agent_deadline_monotonic)
        elif body_error is None:
            exit_reason = AgentPhaseExitReason.NORMAL
            agent_ended = now
        else:
            exit_reason = AgentPhaseExitReason.EXCEPTION
            agent_ended = now
        self._request_close(exit_reason=exit_reason, agent_ended_monotonic=agent_ended)
        pause_selected = self.pause_requested
        self._stop_watchdog()
        self._stop_pause_watchdog()
        if self._close_error is not None:
            if pause_selected:
                close_error = self._close_error
                if not isinstance(close_error, ExecutionEnvironmentError):
                    close_error = DockerExecutionError(
                        "Agent pause close barrier failed",
                        evidence_integrity=False,
                    )
                raise AgentPhasePauseRequested(
                    evidence=None,
                    close_error=close_error,
                ) from self._close_error
            if control_plane_error is not None:
                close_error = self._close_error
                evidence_integrity = (
                    close_error.evidence_integrity
                    if isinstance(close_error, ExecutionEnvironmentError)
                    else False
                )
                lifecycle_evidence = (
                    close_error.lifecycle_evidence
                    if isinstance(close_error, ExecutionEnvironmentError)
                    else ()
                )
                partial_record = (
                    close_error.agent_phase_close_partial_record
                    if isinstance(close_error, ExecutionEnvironmentError)
                    else None
                )
                raise DockerExecutionError(
                    str(control_plane_error),
                    evidence_integrity=(
                        control_plane_error.evidence_integrity and evidence_integrity
                    ),
                    lifecycle_evidence=lifecycle_evidence,
                    agent_phase_close_partial_record=partial_record,
                ) from close_error
            raise self._close_error
        sealed_exit_reason = self._transport.evidence.exit_reason
        if pause_selected:
            if sealed_exit_reason is not AgentPhaseExitReason.EXCEPTION:
                raise DockerExecutionError(
                    "Agent pause close barrier sealed an inconsistent exit reason",
                    evidence_integrity=False,
                )
            raise AgentPhasePauseRequested(evidence=self._transport.evidence) from body_error
        if sealed_exit_reason is AgentPhaseExitReason.DEADLINE:
            self._deadline_expired.set()
            if isinstance(body_error, AgentProcessDeadlineExceeded):
                raise body_error.with_traceback(body_error.__traceback__)
            raise AgentPhaseDeadlineExceeded("Agent phase deadline expired") from body_error
        if control_plane_error is not None:
            raise control_plane_error.with_traceback(control_plane_error.__traceback__)
        if body_error is not None:
            raise body_error.with_traceback(body_error.__traceback__)

    def _expire(self) -> None:
        self._request_close(
            exit_reason=AgentPhaseExitReason.DEADLINE,
            agent_ended_monotonic=max(self._monotonic_clock(), self._agent_deadline_monotonic),
        )

    def _request_pause(self) -> None:
        self._request_close(
            exit_reason=AgentPhaseExitReason.EXCEPTION,
            agent_ended_monotonic=min(
                self._monotonic_clock(),
                self._agent_deadline_monotonic,
            ),
            pause_requested=True,
        )

    def _request_close(
        self,
        *,
        exit_reason: AgentPhaseExitReason,
        agent_ended_monotonic: float,
        pause_requested: bool = False,
    ) -> None:
        with self._lock:
            close_owner = not self._close_started
            if close_owner:
                self._close_started = True
                self._selected_exit_reason = exit_reason
                if exit_reason is AgentPhaseExitReason.DEADLINE:
                    self._deadline_expired.set()
                elif pause_requested:
                    self._pause_requested.set()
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

    def _start_pause_watchdog(self) -> None:
        if self._pause_signal is None:
            return
        if pause_is_requested(self._pause_signal):
            self._request_pause()
            return

        def watch_pause_signal() -> None:
            while not self._pause_watchdog_stop.wait(0.01):
                if pause_is_requested(self._pause_signal):
                    self._request_pause()
                    return

        self._pause_watchdog = threading.Thread(
            target=watch_pause_signal,
            name="formal-agent-pause-watchdog",
            daemon=True,
        )
        try:
            with _block_deadline_signal():
                self._pause_watchdog.start()
        except RuntimeError as error:
            self._pause_watchdog = None
            raise DockerExecutionError("Agent pause watchdog failed to start") from error

    def _stop_pause_watchdog(self) -> None:
        self._pause_watchdog_stop.set()
        watcher = self._pause_watchdog
        if watcher is not None and watcher is not threading.current_thread():
            watcher.join()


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
        bind_source_seals: tuple[_DockerBindSourceSeal, ...],
        image: str,
        command_runner: CommandRunner,
        agent_process_runner: AgentProcessRunner,
        agent_process_output_limit_bytes: int,
        monotonic_clock: Callable[[], float],
        task_position: int,
        policy_resolution_id: str,
        policies: ResolvedPolicies,
        coding_task_id: str | None,
        production_run_id: str | None,
        authoritative_tool_mediator_enabled: bool,
        authoritative_hook_handlers: tuple[HarnessHookHandlerBinding, ...],
        learning_session: bool = False,
        new_five_native_build_scope=None,
        matplotlib_diagnostic_artifact_preparation=None,
    ) -> None:
        self._candidate_source = candidate_source
        self._matplotlib_diagnostic_artifact_preparation = matplotlib_diagnostic_artifact_preparation
        self._matplotlib_diagnostic_artifact_observations = []
        self._visible_guard_root = visible_guard_root
        self._memory_mount_bindings = memory_mount_bindings
        self._bind_source_seals = bind_source_seals
        self._image = image
        self._run_command = command_runner
        self._run_agent_process = agent_process_runner
        self._agent_process_output_limit_bytes = agent_process_output_limit_bytes
        self._monotonic_clock = monotonic_clock
        self._task_position = task_position
        self._policy_resolution_id = policy_resolution_id
        self._policies = policies
        self._coding_task_id = coding_task_id
        self._production_run_id = production_run_id
        self._authoritative_tool_mediator_enabled = authoritative_tool_mediator_enabled
        self._authoritative_hook_handlers = authoritative_hook_handlers
        self._learning_session = learning_session
        self._new_five_native_build_scope = new_five_native_build_scope
        self._authoritative_hook_dispatch_enabled = bool(authoritative_hook_handlers)
        self._state = _LeaseState.QUIESCENT
        self._environment_close_timeout = float(
            policies.phase_deadline_policy.environment_close_timeout_seconds
        )
        self._unresolved_container_names: set[str] = set()
        self._unresolved_volume_names: set[str] = set()
        self._destruction_proven = False
        self._environment_close_result: EnvironmentCloseResult | None = None
        self._last_destruction_component_evidence: (
            DockerEnvironmentDestructionComponentEvidence | None
        ) = None
        self._memory_mount_bindings_detached = False
        self._tool_mediator_container_id = ""
        self._runtime_socket_volume_name = ""
        self._learning_home_state_volume_name = ""
        self._learning_credential_state_volume_name = ""
        self._learning_capture_container_id = ""
        self._learning_capture_container_paused = False
        self._active_agent_phase_container_id = ""
        self._tool_mediator_container_paused = False
        self._hook_dispatch_container_id = ""
        self._hook_dispatch_container_paused = False
        self._agent_container_id = ""
        if self._authoritative_tool_mediator_enabled:
            if self._production_run_id is None:
                raise CodingTaskEnvironmentOpenError(
                    "authoritative tools require the production Docker topology",
                    resource_disposition=EnvironmentResourceDisposition.NOT_CREATED,
                )
            self._open_authoritative_tool_mediator()
        if self._authoritative_hook_dispatch_enabled:
            if self._production_run_id is None or self._coding_task_id is None:
                raise CodingTaskEnvironmentOpenError(
                    "authoritative hooks require the production Docker topology",
                    resource_disposition=EnvironmentResourceDisposition.NOT_CREATED,
                )
            self._open_authoritative_hook_dispatch()
        if self._learning_session:
            try:
                self._ensure_learning_session_state_volumes()
            except BaseException as error:
                close_result = self._force_close_after_barrier_failure()
                raise CodingTaskEnvironmentOpenError(
                    "failed to create learning session state",
                    resource_disposition=(
                        EnvironmentResourceDisposition.DESTROYED
                        if close_result.close_evidence.environment_closed
                        else EnvironmentResourceDisposition.DESTRUCTION_UNPROVEN
                    ),
                    close_result=close_result,
                ) from error
        self._agent_container_id = self._create_container(
            candidate_read_only=False,
            initial_environment=True,
        )
        self._agent_container_paused = False
        self._active_agent_phase_container_id = self._agent_container_id
        self._attempt_ids: set[str] = set()
        self._learning_diagnostic_attempt_count = 0
        self._learning_capture_started = False
        self._last_learning_capture_workspace_evidence: (
            LearningCaptureWorkspaceLeaseEvidence | None
        ) = None

    @property
    def last_learning_capture_workspace_evidence(
        self,
    ) -> LearningCaptureWorkspaceLeaseEvidence:
        if self._last_learning_capture_workspace_evidence is None:
            raise DockerExecutionError(
                "capture workspace evidence is unavailable before restored capture"
            )
        return self._last_learning_capture_workspace_evidence

    @property
    def last_destruction_component_evidence(
        self,
    ) -> DockerEnvironmentDestructionComponentEvidence:
        if self._last_destruction_component_evidence is None:
            raise DockerExecutionError(
                "environment destruction component evidence is unavailable"
            )
        return self._last_destruction_component_evidence

    @contextmanager
    def agent_phase(self, request: OpenAgentPhaseRequest) -> Iterator[AgentPhaseLease]:
        externally_supervised = (
            type(request) is ExternallySupervisedOpenAgentPhaseRequest
            and request.externally_supervised is True
        )
        if not externally_supervised:
            with self._agent_phase_impl(request) as transport:
                yield transport
            return

        if not self._learning_session:
            raise DockerExecutionError(
                "externally supervised learning requires a learning session"
            )

        self._require_quiescent()
        phase = request.learning_phase
        if phase is LearningWorkPhase.DIAGNOSTIC:
            if self._learning_capture_started:
                raise DockerExecutionError("learning diagnostic cannot follow capture")
        else:
            if self._learning_capture_started:
                raise DockerExecutionError("learning capture cannot be repeated")
            if self._learning_diagnostic_attempt_count == 0:
                raise DockerExecutionError(
                    "learning capture requires a completed diagnostic"
                )
            self._open_learning_capture_container()
            self._learning_capture_started = True

        phase_entered = False
        try:
            with self._agent_phase_impl(request) as transport:
                phase_entered = True
                yield transport
        finally:
            if phase is LearningWorkPhase.DIAGNOSTIC and phase_entered:
                self._learning_diagnostic_attempt_count += 1
            if phase is LearningWorkPhase.CAPTURE and self._learning_capture_container_id:
                self._close_learning_capture_container(
                    timeout_seconds=float(
                        request.phase_deadline_policy.agent_phase_close_timeout_seconds
                    )
                )

    @contextmanager
    def _agent_phase_impl(
        self,
        request: OpenAgentPhaseRequest,
    ) -> Iterator[AgentPhaseLease]:
        externally_supervised = (
            type(request) is ExternallySupervisedOpenAgentPhaseRequest
            and request.externally_supervised is True
        )
        if not externally_supervised:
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
        transport, agent_started, agent_deadline = self._open_agent_phase_transport(
            request=request,
            resolved_agent_timeout=resolved_agent_timeout,
            resolved_close_timeout=resolved_close_timeout,
        )
        self._state = _LeaseState.ACTIVE
        active_is_capture = (
            self._active_agent_phase_container_id
            == self._learning_capture_container_id
            and bool(self._learning_capture_container_id)
        )
        active_container_paused = (
            self._learning_capture_container_paused
            if active_is_capture
            else self._agent_container_paused
        )
        if (
            active_container_paused
            or self._tool_mediator_container_paused
            or self._hook_dispatch_container_paused
        ):
            try:
                if self._tool_mediator_container_paused:
                    mediator_resumed = self._run_command(
                        (
                            "docker",
                            "unpause",
                            self._tool_mediator_container_id,
                        ),
                        self._remaining_agent_seconds(agent_deadline),
                    )
                    if mediator_resumed.returncode != 0:
                        raise DockerExecutionError("failed to resume authoritative tool mediator")
                    self._tool_mediator_container_paused = False
                if self._hook_dispatch_container_paused:
                    hook_dispatch_resumed = self._run_command(
                        (
                            "docker",
                            "unpause",
                            self._hook_dispatch_container_id,
                        ),
                        self._remaining_agent_seconds(agent_deadline),
                    )
                    if hook_dispatch_resumed.returncode != 0:
                        raise DockerExecutionError("failed to resume authoritative hook dispatch")
                    self._hook_dispatch_container_paused = False
                resumed = None
                if active_container_paused:
                    resumed = self._run_command(
                        (
                            "docker",
                            "unpause",
                            self._active_agent_phase_container_id,
                        ),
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
            except DockerExecutionError as error:
                close_result = self._force_close_after_barrier_failure()
                raise DockerExecutionError(
                    str(error),
                    evidence_integrity=close_result.close_evidence.evidence_integrity,
                    lifecycle_evidence=(close_result.phase_evidence,),
                ) from error
            if resumed is not None and resumed.returncode != 0:
                close_result = self._force_close_after_barrier_failure()
                raise DockerExecutionError(
                    "failed to resume CodingTask container",
                    evidence_integrity=close_result.close_evidence.evidence_integrity,
                    lifecycle_evidence=(close_result.phase_evidence,),
                )
            if active_is_capture:
                self._learning_capture_container_paused = False
            else:
                self._agent_container_paused = False
        controller = _AgentPhaseCloseController(
            environment=self,
            transport=transport,
            agent_deadline_monotonic=agent_deadline,
            close_timeout_seconds=close_timeout,
            monotonic_clock=self._monotonic_clock,
            pause_signal=getattr(request, "pause_signal", None),
        )
        try:
            controller.start_watchdog(
                enforce_agent_deadline=not externally_supervised,
            )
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

        if controller.pause_requested:
            try:
                controller.finish(None)
            finally:
                if self._state is _LeaseState.REVOKED:
                    self._state = _LeaseState.QUIESCENT

        body_error: BaseException | None = None
        try:
            deadline_guard = (
                nullcontext()
                if externally_supervised
                else _interrupt_at_agent_deadline(
                    deadline_monotonic=agent_deadline,
                    monotonic_clock=self._monotonic_clock,
                )
            )
            with deadline_guard:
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

    def _create_learning_capture_container(self) -> str:
        return self._create_container(
            candidate_read_only=True,
            initial_environment=False,
            learning_capture=True,
        )

    def _open_learning_capture_container(self) -> None:
        if not self._agent_container_paused:
            raise DockerExecutionError(
                "learning capture requires a quiescent paused diagnostic container"
            )
        if self._learning_capture_container_id:
            raise DockerExecutionError("learning capture container already exists")
        container_id = self._create_learning_capture_container()
        self._learning_capture_container_id = container_id
        self._learning_capture_container_paused = False
        self._active_agent_phase_container_id = container_id

    def _close_learning_capture_container(self, *, timeout_seconds: float) -> None:
        container_id = self._learning_capture_container_id
        if not container_id:
            raise DockerExecutionError("learning capture container is unavailable")
        removed = self._remove_container(
            container_id,
            close_deadline_monotonic=self._monotonic_clock() + timeout_seconds,
        )
        if not removed:
            self._unresolved_container_names.add(container_id)
            raise DockerExecutionError(
                "learning capture container destruction is unproven"
            )
        self._unresolved_container_names.discard(container_id)
        self._learning_capture_container_id = ""
        self._learning_capture_container_paused = False
        self._active_agent_phase_container_id = self._agent_container_id
        self._last_learning_capture_workspace_evidence = (
            LearningCaptureWorkspaceLeaseEvidence(
                policy_id="candidate-read-only-workspace-lease-v1",
                diagnostic_container_paused=True,
                candidate_bind_read_only=True,
                home_state_shared_tmpfs=True,
                credential_state_shared_tmpfs=True,
                memory_bindings_preserved=True,
                gateway_network_preserved=True,
                capture_container_removed=True,
                capture_container_id_sha256=hashlib.sha256(
                    container_id.encode("utf-8")
                ).hexdigest(),
                home_state_volume_name_sha256=hashlib.sha256(
                    self._learning_home_state_volume_name.encode("utf-8")
                ).hexdigest(),
                credential_state_volume_name_sha256=hashlib.sha256(
                    self._learning_credential_state_volume_name.encode("utf-8")
                ).hexdigest(),
            )
        )

    def _open_agent_phase_transport(
        self,
        *,
        request: OpenAgentPhaseRequest,
        resolved_agent_timeout: int,
        resolved_close_timeout: int,
    ) -> tuple[_DockerAgentPhaseLease, float, float]:
        agent_started = self._monotonic_clock()
        agent_deadline = agent_started + float(resolved_agent_timeout)
        return (
            _DockerAgentPhaseLease(
                attempt_id=request.attempt_id,
                container_id=self._active_agent_phase_container_id,
                timeout_seconds=resolved_agent_timeout,
                close_timeout_seconds=resolved_close_timeout,
                command_runner=self._run_command,
                agent_process_runner=self._run_agent_process,
                agent_process_output_limit_bytes=self._agent_process_output_limit_bytes,
                agent_started_monotonic=agent_started,
                monotonic_clock=self._monotonic_clock,
            ),
            agent_started,
            agent_deadline,
        )

    def _close_agent_phase(
        self,
        transport: _DockerAgentPhaseLease,
        *,
        exit_reason: AgentPhaseExitReason,
        agent_ended_monotonic: float,
        close_timeout_seconds: float,
    ) -> None:
        close_started = (
            transport.agent_deadline_monotonic
            if exit_reason is AgentPhaseExitReason.DEADLINE
            else agent_ended_monotonic
        )
        close_deadline = close_started + close_timeout_seconds
        try:
            transport.begin_revoking()
            self._state = _LeaseState.REVOKING
            self._stop_agent_processes(
                close_deadline,
                container_id=self._active_agent_phase_container_id,
            )
            transport.wait_until_drained(close_deadline)
            self._stop_agent_processes(
                close_deadline,
                container_id=self._active_agent_phase_container_id,
            )
            self._quiesce_authoritative_tool_mediator(close_deadline)
            self._quiesce_authoritative_hook_dispatch(close_deadline)
            paused = self._run_command(
                ("docker", "pause", self._active_agent_phase_container_id),
                self._remaining_close_seconds(close_deadline),
            )
            if paused.returncode != 0:
                raise DockerExecutionError("Agent phase close barrier failed")
            if self._active_agent_phase_container_id == self._learning_capture_container_id:
                self._learning_capture_container_paused = True
            else:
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
                evidence_integrity=(
                    error.evidence_integrity and close_result.close_evidence.evidence_integrity
                ),
                lifecycle_evidence=(
                    close_result.phase_evidence,
                    *error.lifecycle_evidence,
                ),
            ) from error
        except BaseException:
            self._force_close_after_barrier_failure()
            raise

    def _quiesce_authoritative_tool_mediator(self, close_deadline: float) -> None:
        if not self._authoritative_tool_mediator_enabled:
            return
        stopped = self._run_command(
            (
                "docker",
                "exec",
                "--user",
                "0:0",
                self._tool_mediator_container_id,
                "python",
                "-c",
                self._STOP_AGENT_PROCESSES_SCRIPT,
            ),
            self._remaining_close_seconds(close_deadline),
        )
        if stopped.returncode != 0:
            raise DockerExecutionError("failed to stop authoritative tool mediator processes")
        paused = self._run_command(
            ("docker", "pause", self._tool_mediator_container_id),
            self._remaining_close_seconds(close_deadline),
        )
        if paused.returncode != 0:
            raise DockerExecutionError("failed to pause authoritative tool mediator")
        self._tool_mediator_container_paused = True

    def _quiesce_authoritative_hook_dispatch(self, close_deadline: float) -> None:
        if not self._authoritative_hook_dispatch_enabled:
            return
        stopped = self._run_command(
            (
                "docker",
                "exec",
                "--user",
                "0:0",
                self._hook_dispatch_container_id,
                "python",
                "-c",
                self._STOP_AGENT_PROCESSES_SCRIPT,
            ),
            self._remaining_close_seconds(close_deadline),
        )
        if stopped.returncode != 0:
            raise DockerExecutionError("failed to stop authoritative hook dispatch processes")
        paused = self._run_command(
            ("docker", "pause", self._hook_dispatch_container_id),
            self._remaining_close_seconds(close_deadline),
        )
        if paused.returncode != 0:
            raise DockerExecutionError("failed to pause authoritative hook dispatch")
        self._hook_dispatch_container_paused = True

    def _stop_agent_processes(
        self,
        close_deadline: float,
        *,
        container_id: str,
    ) -> None:
        stopped = self._run_command(
            (
                "docker",
                "exec",
                container_id,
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
        externally_supervised = self._learning_session
        if not externally_supervised:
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
            self._enter_finalization_isolation(finalization_deadline)
            self._resume_authoritative_sidecars_for_finalization(finalization_deadline)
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
            agent_process_runner=self._run_agent_process,
            agent_process_output_limit_bytes=self._agent_process_output_limit_bytes,
            process_termination_timeout_seconds=self._environment_close_timeout,
            monotonic_clock=self._monotonic_clock,
            deadline_error=_FinalizationPhaseDeadlineExceeded,
            quiesce_callback=quiesce_before_final_observation,
        )
        self._state = _LeaseState.ACTIVE
        body_error: BaseException | None = None
        try:
            deadline_guard = (
                nullcontext()
                if externally_supervised
                else _interrupt_at_agent_deadline(
                    deadline_monotonic=finalization_deadline,
                    monotonic_clock=self._monotonic_clock,
                )
            )
            with deadline_guard:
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
                else (
                    str(body_error)
                    if isinstance(body_error, ExecutionEnvironmentError)
                    else str(cleanup_error)
                )
            )
            raise DockerExecutionError(
                failure_message,
                evidence_integrity=(
                    close_result.close_evidence.evidence_integrity
                    and (
                        body_error.evidence_integrity
                        if isinstance(body_error, ExecutionEnvironmentError)
                        else False
                    )
                ),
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

    def _enter_finalization_isolation(self, finalization_deadline: float) -> None:
        del finalization_deadline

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
        self._quiesce_authoritative_tool_mediator(close_deadline_monotonic)
        self._quiesce_authoritative_hook_dispatch(close_deadline_monotonic)
        transport.seal_segments()
        transport.mark_revoked()
        self._state = _LeaseState.REVOKED
        if not mechanism_timed_out and self._monotonic_clock() > phase_deadline_monotonic:
            raise DockerExecutionError("finalization close exceeded deadline")
        self._state = _LeaseState.QUIESCENT

    def _resume_authoritative_sidecars_for_finalization(
        self,
        finalization_deadline: float,
    ) -> None:
        for enabled, paused, container_id, label in (
            (
                self._authoritative_tool_mediator_enabled,
                self._tool_mediator_container_paused,
                self._tool_mediator_container_id,
                "tool mediator",
            ),
            (
                self._authoritative_hook_dispatch_enabled,
                self._hook_dispatch_container_paused,
                self._hook_dispatch_container_id,
                "hook dispatch",
            ),
        ):
            if not enabled or not paused:
                continue
            remaining = finalization_deadline - self._monotonic_clock()
            if remaining <= 0:
                raise _FinalizationPhaseDeadlineExceeded(
                    "finalization deadline expired while resuming sidecars"
                )
            resumed = self._run_command(
                ("docker", "unpause", container_id),
                remaining,
            )
            if resumed.returncode != 0:
                raise DockerExecutionError(
                    f"failed to resume authoritative {label} for finalization"
                )
            if label == "tool mediator":
                self._tool_mediator_container_paused = False
            else:
                self._hook_dispatch_container_paused = False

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
        if self._environment_close_result is not None:
            close = self._environment_close_result.close_evidence
            if close.environment_closed and close.evidence_integrity:
                # Proven environment destruction has already removed every
                # container that could own the bind.  Treat later reconciliation
                # as an idempotent observation, not as a second detach attempt.
                self._memory_mount_bindings_detached = True
                return
        if self._state is not _LeaseState.QUIESCENT:
            raise DockerExecutionError(
                "memory mount bindings can only detach from a quiescent environment"
            )
        mount_owners = tuple(
            container_id
            for container_id in (
                self._agent_container_id,
                self._tool_mediator_container_id,
                self._hook_dispatch_container_id,
            )
            if container_id
        )
        for container_id in mount_owners:
            if not self._remove_container(
                container_id,
                close_deadline_monotonic=deadline_monotonic,
            ):
                self._unresolved_container_names.add(container_id)
                raise DockerExecutionError("failed to detach memory mount bindings")
            self._unresolved_container_names.discard(container_id)
        self._memory_mount_bindings_detached = True

    def _open_authoritative_tool_mediator(self) -> None:
        mediator_name = f"agent-memory-lab-tool-mediator-{uuid.uuid4().hex}"
        self._tool_mediator_container_id = mediator_name
        try:
            socket_volume = self._ensure_runtime_socket_volume()
            self._verify_bind_source_seals()
            memory_mount_arguments = tuple(
                argument
                for binding in self._memory_mount_bindings
                for mount in self._render_memory_mounts(binding)
                for argument in ("--mount", mount)
            )
            created = self._run_command(
                (
                    "docker",
                    "create",
                    "--name",
                    mediator_name,
                    "--label",
                    "agent-memory-lab.managed=true",
                    "--label",
                    f"agent-memory-lab.production-run={self._production_run_id}",
                    "--label",
                    "agent-memory-lab.resource-role=tool-mediator",
                    "--pull=never",
                    "--network",
                    "none",
                    "--read-only",
                    "--user",
                    "0:0",
                    "--cap-drop",
                    "ALL",
                    "--cap-add",
                    "SETGID",
                    "--cap-add",
                    "SETUID",
                    "--security-opt",
                    "no-new-privileges",
                    "--pids-limit",
                    "128",
                    "--memory",
                    "256m",
                    "--cpus",
                    "1",
                    "--tmpfs",
                    "/tmp:rw,nosuid,nodev,noexec,uid=10001,gid=10001,mode=1777,size=16m",
                    "--tmpfs",
                    "/home/agent:rw,nosuid,nodev,noexec,uid=10001,gid=10001,mode=0700,size=16m",
                    "--mount",
                    (
                        f"type=volume,source={socket_volume},"
                        f"destination={PRODUCTION_AI_WIKI_MEDIATOR_SOCKET_ROOT}"
                    ),
                    "--mount",
                    f"type=bind,src={self._candidate_source},dst=/workspace",
                    *memory_mount_arguments,
                    "--workdir",
                    "/workspace",
                    "--env",
                    "HOME=/home/agent",
                    "--env",
                    "PYTHONDONTWRITEBYTECODE=1",
                    "--log-driver",
                    "none",
                    self._image,
                    "python",
                    str(PRODUCTION_AI_WIKI_MEDIATOR_SERVER_PATH),
                ),
                self._environment_close_timeout,
            )
            if created.returncode != 0 or not created.stdout.strip():
                raise DockerExecutionError("failed to create authoritative tool mediator")
            self._verify_bind_source_seals()
            started = self._run_command(
                ("docker", "start", mediator_name),
                self._environment_close_timeout,
            )
            if started.returncode != 0:
                raise DockerExecutionError("failed to start authoritative tool mediator")
            self._wait_for_authoritative_tool_socket()
            self._verify_bind_source_seals()
        except BaseException as error:
            result = self._destroy_environment()
            disposition = (
                EnvironmentResourceDisposition.DESTROYED
                if result.close_evidence.evidence_integrity
                else EnvironmentResourceDisposition.DESTRUCTION_UNPROVEN
            )
            raise CodingTaskEnvironmentOpenError(
                (
                    "failed to open authoritative tool mediator"
                    if result.close_evidence.evidence_integrity
                    else "failed to prove authoritative tool mediator cleanup"
                ),
                resource_disposition=disposition,
                close_result=result,
            ) from error

    def _ensure_runtime_socket_volume(self) -> str:
        if self._runtime_socket_volume_name:
            return self._runtime_socket_volume_name
        socket_volume = f"agent-memory-lab-runtime-sockets-{uuid.uuid4().hex}"
        self._runtime_socket_volume_name = socket_volume
        created_volume = self._run_command(
            (
                "docker",
                "volume",
                "create",
                "--label",
                f"agent-memory-lab.production-run={self._production_run_id}",
                "--label",
                "agent-memory-lab.resource-role=runtime-sockets",
                socket_volume,
            ),
            self._environment_close_timeout,
        )
        if created_volume.returncode != 0 or created_volume.stdout.strip() != socket_volume:
            raise DockerExecutionError("failed to create authoritative runtime sockets")
        return socket_volume

    def _create_learning_tmpfs_volume(
        self,
        *,
        role: str,
        size: str,
        mode: str,
        uid: int,
        gid: int,
    ) -> str:
        state_volume = f"agent-memory-lab-learning-{role}-{uuid.uuid4().hex}"
        created_volume = self._run_command(
            (
                "docker",
                "volume",
                "create",
                "--driver",
                "local",
                "--opt",
                "type=tmpfs",
                "--opt",
                "device=tmpfs",
                "--opt",
                f"o=size={size},mode={mode},uid={uid},gid={gid}",
                "--label",
                "agent-memory-lab.managed=true",
                "--label",
                f"agent-memory-lab.resource-role=learning-{role}",
                *(
                    (
                        "--label",
                        f"agent-memory-lab.production-run={self._production_run_id}",
                    )
                    if self._production_run_id is not None
                    else ()
                ),
                state_volume,
            ),
            self._environment_close_timeout,
        )
        if created_volume.returncode != 0 or created_volume.stdout.strip() != state_volume:
            removed = self._remove_volume(
                state_volume,
                close_deadline_monotonic=(
                    self._monotonic_clock() + self._environment_close_timeout
                ),
            )
            if not removed:
                self._unresolved_volume_names.add(state_volume)
            raise DockerExecutionError("failed to create learning session tmpfs state")
        return state_volume

    def _ensure_learning_session_state_volumes(self) -> None:
        if self._learning_home_state_volume_name or self._learning_credential_state_volume_name:
            raise DockerExecutionError("learning session state volumes already exist")
        self._learning_home_state_volume_name = self._create_learning_tmpfs_volume(
            role="home-state",
            size="64m",
            mode="0700",
            uid=10001,
            gid=10001,
        )
        self._learning_credential_state_volume_name = (
            self._create_learning_tmpfs_volume(
                role="credential-state",
                size="16m",
                mode="0711",
                uid=0,
                gid=0,
            )
        )

    def _wait_for_authoritative_tool_socket(self) -> None:
        deadline = self._monotonic_clock() + self._environment_close_timeout
        probe = (
            "from pathlib import Path;"
            "raise SystemExit(not Path('/run/agent-memory-lab/aiwiki-toolkit.sock').is_socket())"
        )
        while True:
            remaining = deadline - self._monotonic_clock()
            if remaining <= 0:
                raise DockerExecutionError("authoritative tool socket did not become ready")
            observed = self._run_command(
                (
                    "docker",
                    "exec",
                    "--user",
                    "0:0",
                    self._tool_mediator_container_id,
                    "python",
                    "-c",
                    probe,
                ),
                remaining,
            )
            if observed.returncode == 0:
                return
            time.sleep(min(0.05, remaining))

    def _open_authoritative_hook_dispatch(self) -> None:
        sidecar_name = f"agent-memory-lab-hook-dispatch-{uuid.uuid4().hex}"
        self._hook_dispatch_container_id = sidecar_name
        manifest = self._hook_dispatch_manifest()
        encoded_manifest = base64.b64encode(
            json.dumps(
                manifest,
                allow_nan=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).decode("ascii")
        handler_mount_arguments = tuple(
            argument
            for index, binding in enumerate(self._authoritative_hook_handlers)
            for argument in (
                "--mount",
                (
                    f"type=bind,src={binding.host_source},"
                    f"dst=/opt/agent-memory-lab/hook-input/{index},readonly"
                ),
            )
        )
        readonly_memory_mount_arguments = tuple(
            argument
            for binding in self._memory_mount_bindings
            for argument in (
                "--mount",
                self._render_readonly_memory_mount(binding),
            )
        )
        try:
            socket_volume = self._ensure_runtime_socket_volume()
            self._verify_bind_source_seals()
            created = self._run_command(
                (
                    "docker",
                    "create",
                    "--name",
                    sidecar_name,
                    "--label",
                    "agent-memory-lab.managed=true",
                    "--label",
                    f"agent-memory-lab.production-run={self._production_run_id}",
                    "--label",
                    "agent-memory-lab.resource-role=hook-dispatch",
                    "--pull=never",
                    "--network",
                    "none",
                    "--read-only",
                    "--user",
                    "0:0",
                    "--group-add",
                    "10001",
                    "--cap-drop",
                    "ALL",
                    "--security-opt",
                    "no-new-privileges",
                    "--pids-limit",
                    "128",
                    "--memory",
                    "256m",
                    "--cpus",
                    "1",
                    "--tmpfs",
                    (
                        f"{PRODUCTION_HOOK_DISPATCH_PRIVATE_ROOT}:"
                        "rw,exec,nosuid,nodev,mode=0700,size=8m"
                    ),
                    "--mount",
                    (
                        f"type=volume,source={socket_volume},"
                        f"destination={PRODUCTION_AI_WIKI_MEDIATOR_SOCKET_ROOT}"
                    ),
                    "--mount",
                    f"type=bind,src={self._candidate_source},dst=/workspace,readonly",
                    *readonly_memory_mount_arguments,
                    *handler_mount_arguments,
                    "--workdir",
                    "/workspace",
                    "--env",
                    f"AGENT_MEMORY_LAB_HOOK_MANIFEST_B64={encoded_manifest}",
                    "--env",
                    "PYTHONDONTWRITEBYTECODE=1",
                    "--log-driver",
                    "none",
                    self._image,
                    "python",
                    str(PRODUCTION_HOOK_DISPATCH_SERVER_PATH),
                ),
                self._environment_close_timeout,
            )
            if created.returncode != 0 or not created.stdout.strip():
                raise DockerExecutionError("failed to create authoritative hook dispatch")
            self._verify_bind_source_seals()
            started = self._run_command(
                ("docker", "start", sidecar_name),
                self._environment_close_timeout,
            )
            if started.returncode != 0:
                raise DockerExecutionError("failed to start authoritative hook dispatch")
            self._wait_for_authoritative_hook_socket()
            self._verify_bind_source_seals()
        except BaseException as error:
            result = self._destroy_environment()
            disposition = (
                EnvironmentResourceDisposition.DESTROYED
                if result.close_evidence.evidence_integrity
                else EnvironmentResourceDisposition.DESTRUCTION_UNPROVEN
            )
            raise CodingTaskEnvironmentOpenError(
                (
                    "failed to open authoritative hook dispatch"
                    if result.close_evidence.evidence_integrity
                    else "failed to prove authoritative hook dispatch cleanup"
                ),
                resource_disposition=disposition,
                close_result=result,
            ) from error

    def _hook_dispatch_manifest(self) -> dict[str, object]:
        if self._coding_task_id is None:
            raise DockerExecutionError("hook dispatch coding task identity is unavailable")
        handlers: list[dict[str, object]] = []
        for index, binding in enumerate(self._authoritative_hook_handlers):
            hook = binding.descriptor.resolved_hook
            policy = hook.dispatch_policy
            cadence = policy.cadence_effect_evidence
            handlers.append(
                {
                    "allowed_exit_codes": ([0, 2] if hook.native_event == "Stop" else [0]),
                    "contribution_id": binding.descriptor.contribution_id,
                    "dispatch_policy": {
                        "cadence_effect_evidence": (
                            None
                            if cadence is None
                            else {
                                "content_sha256": cadence.content_sha256,
                                "evidence_id": cadence.evidence_id,
                                "native_hook_contract_version": (
                                    cadence.native_hook_contract_version
                                ),
                                "provider_id": cadence.provider_id,
                            }
                        ),
                        "deduplication_policy": policy.deduplication_policy.value,
                        "effect_policy": policy.effect_policy.value,
                        "identity_source": policy.identity_source.value,
                        "native_hook_contract_version": (policy.native_hook_contract_version),
                        "provider_exactly_once_claimed": (policy.provider_exactly_once_claimed),
                        "provider_id": policy.provider_id,
                    },
                    "effect_policy": policy.effect_policy.value,
                    "handler_content_sha256": hook.handler_content_sha256,
                    "hook_id": hook.hook_id,
                    "input_limit_bytes": PRODUCTION_HOOK_INPUT_LIMIT_BYTES,
                    "native_event": hook.native_event,
                    "output_limit_bytes": PRODUCTION_HOOK_OUTPUT_LIMIT_BYTES,
                    "private_handler_path": (
                        f"{PRODUCTION_HOOK_DISPATCH_PRIVATE_ROOT}/handlers/{index}"
                    ),
                    "provider_id": binding.descriptor.provider_id,
                    "source_path": f"/opt/agent-memory-lab/hook-input/{index}",
                    "termination_timeout_seconds": (PRODUCTION_HOOK_TERMINATION_TIMEOUT_SECONDS),
                    "timeout_seconds": hook.timeout_seconds,
                }
            )
        return {
            "coding_task_id": self._coding_task_id,
            "handlers": handlers,
            "schema_version": 1,
        }

    def _wait_for_authoritative_hook_socket(self) -> None:
        deadline = self._monotonic_clock() + self._environment_close_timeout
        probe = (
            "from pathlib import Path;"
            f"raise SystemExit(not Path({str(PRODUCTION_HOOK_DISPATCH_SOCKET_PATH)!r})"
            ".is_socket())"
        )
        while True:
            remaining = deadline - self._monotonic_clock()
            if remaining <= 0:
                raise DockerExecutionError(
                    "authoritative hook dispatch socket did not become ready"
                )
            observed = self._run_command(
                (
                    "docker",
                    "exec",
                    "--user",
                    "0:0",
                    self._hook_dispatch_container_id,
                    "python",
                    "-c",
                    probe,
                ),
                remaining,
            )
            if observed.returncode == 0:
                return
            time.sleep(min(0.05, remaining))

    def _create_container(
        self,
        *,
        candidate_read_only: bool,
        phase_deadline_monotonic: float | None = None,
        initial_environment: bool = False,
        learning_capture: bool = False,
    ) -> str:
        container_name = f"agent-memory-lab-{uuid.uuid4().hex}"
        try:
            _require_docker_bind_source(self._candidate_source, label="candidate")
            if self._visible_guard_root is not None:
                _require_docker_bind_source(
                    self._visible_guard_root,
                    label="visible guard",
                )
        except ValueError as error:
            raise DockerExecutionError(str(error)) from error
        mount = f"type=bind,src={self._candidate_source},dst=/workspace"
        if candidate_read_only:
            mount = f"{mount},readonly"
        memory_mount_arguments = tuple(
            argument
            for binding in self._memory_mount_bindings
            for mount in self._render_memory_mounts(binding)
            for argument in ("--mount", mount)
        )
        production_label_arguments = (
            (
                "--label",
                f"agent-memory-lab.production-run={self._production_run_id}",
                "--label",
                "agent-memory-lab.resource-role=agent",
            )
            if self._production_run_id is not None
            else ()
        )
        production_identity_arguments = (
            ("--user", PRODUCTION_AGENT_UID_GID) if self._production_run_id is not None else ()
        )
        production_runtime_socket_arguments = (
            (
                "--mount",
                (
                    f"type=volume,source={self._runtime_socket_volume_name},"
                    f"destination={PRODUCTION_AI_WIKI_MEDIATOR_SOCKET_ROOT},readonly"
                ),
            )
            if (
                self._authoritative_tool_mediator_enabled
                or self._authoritative_hook_dispatch_enabled
            )
            else ()
        )
        production_raw_tool_mask = (
            (
                "--mount",
                (
                    f"type=tmpfs,destination={PRODUCTION_AI_WIKI_RAW_TOOL_ROOT},"
                    "tmpfs-mode=0700,tmpfs-size=64k"
                ),
            )
            if self._production_run_id is not None
            else ()
        )
        network_arguments = self._container_network_arguments(
            candidate_read_only=candidate_read_only,
            initial_environment=initial_environment,
            learning_capture=learning_capture,
        )
        extra_arguments = self._container_extra_arguments(
            candidate_read_only=candidate_read_only,
            initial_environment=initial_environment,
            learning_capture=learning_capture,
        )
        environment_arguments = self._container_environment_arguments(
            candidate_read_only=candidate_read_only,
            initial_environment=initial_environment,
            learning_capture=learning_capture,
        )
        home_state_arguments = self._container_home_state_arguments(
            initial_environment=initial_environment,
            learning_capture=learning_capture,
        )
        native_arguments = ()
        native_scope = self._new_five_native_build_scope
        if native_scope is not None:
            from agent_memory_lab.execution.new_five_native_build import native_container_arguments
            native_scope.require_task(self._coding_task_id)
            native_scope.require_image(self._image)
            native_arguments = native_container_arguments(native_scope)
        artifact_arguments = ()
        artifact_preparation = self._matplotlib_diagnostic_artifact_preparation
        if artifact_preparation is not None:
            from agent_memory_lab.execution.new_five_matplotlib_artifacts import diagnostic_container_arguments
            artifact_arguments = diagnostic_container_arguments(artifact_preparation.scope,
                learning_session=self._learning_session, initial_environment=initial_environment,
                candidate_read_only=candidate_read_only, learning_capture=learning_capture)
            if artifact_arguments:
                artifact_preparation.require(owner=artifact_preparation.owner,
                    scope=artifact_preparation.scope, task_id=self._coding_task_id,
                    candidate=self._candidate_source, bindings=self._memory_mount_bindings)
        command = (
            "docker",
            "create",
            "--name",
            container_name,
            "--label",
            "agent-memory-lab.managed=true",
            "--label",
            f"agent-memory-lab.container-name={container_name}",
            *production_label_arguments,
            "--pull=never",
            *network_arguments,
            "--read-only",
            *production_identity_arguments,
            "--cap-drop",
            "ALL",
            *extra_arguments,
            "--security-opt",
            "no-new-privileges",
            "--pids-limit",
            "128" if native_scope is None else "512",
            "--memory",
            "512m" if native_scope is None else "2g",
            "--tmpfs",
            "/tmp:rw,noexec,nosuid,nodev,size=64m",
            *native_arguments,
            *artifact_arguments,
            *home_state_arguments,
            *production_runtime_socket_arguments,
            *production_raw_tool_mask,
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
            *environment_arguments,
            self._image,
            *self._container_keepalive_arguments(initial_environment=initial_environment),
        )
        artifact_observation = None
        if artifact_preparation is not None:
            from agent_memory_lab.execution.new_five_matplotlib_artifacts import diagnostic_command_observation
            artifact_observation = diagnostic_command_observation(command,
                learning_session=self._learning_session, initial_environment=initial_environment,
                candidate_read_only=candidate_read_only, learning_capture=learning_capture)
        try:
            self._verify_bind_source_seals()
        except OSError as error:
            if initial_environment:
                raise CodingTaskEnvironmentOpenError(
                    "bind source identity changed before container creation",
                    resource_disposition=EnvironmentResourceDisposition.NOT_CREATED,
                ) from error
            raise DockerExecutionError(
                "bind source identity changed before container creation",
                evidence_integrity=False,
            ) from error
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
        if artifact_observation is not None:
            self._matplotlib_diagnostic_artifact_observations.append(artifact_observation)
        try:
            self._verify_bind_source_seals()
        except OSError as error:
            cleanup_result = self._require_failed_create_cleanup(
                container_id,
                cause=error,
                initial_environment=initial_environment,
            )
            self._raise_container_creation_error(
                "bind source identity changed while creating CodingTask container",
                cause=error,
                cleanup_result=cleanup_result,
            )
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
        try:
            self._verify_bind_source_seals()
        except OSError as error:
            cleanup_result = self._require_failed_create_cleanup(
                container_id,
                cause=error,
                initial_environment=initial_environment,
            )
            self._raise_container_creation_error(
                "bind source identity changed while starting CodingTask container",
                cause=error,
                cleanup_result=cleanup_result,
            )
        return container_id

    def _container_network_arguments(
        self,
        *,
        candidate_read_only: bool,
        initial_environment: bool,
        learning_capture: bool,
    ) -> tuple[str, ...]:
        del candidate_read_only, initial_environment, learning_capture
        return ("--network", "none")

    def _container_extra_arguments(
        self,
        *,
        candidate_read_only: bool,
        initial_environment: bool,
        learning_capture: bool,
    ) -> tuple[str, ...]:
        del candidate_read_only
        if self._learning_session and (initial_environment or learning_capture):
            if not self._learning_credential_state_volume_name:
                raise DockerExecutionError(
                    "learning credential tmpfs volume is unavailable"
                )
            return (
                "--mount",
                (
                    f"type=volume,source={self._learning_credential_state_volume_name},"
                    "destination=/credential-store"
                ),
            )
        return ()

    def _container_keepalive_arguments(self, *, initial_environment: bool) -> tuple[str, ...]:
        return ("python", "-c", "import time; time.sleep(86400)")

    def _container_environment_arguments(
        self,
        *,
        candidate_read_only: bool,
        initial_environment: bool,
        learning_capture: bool,
    ) -> tuple[str, ...]:
        del candidate_read_only, initial_environment, learning_capture
        return ()

    def _container_home_state_arguments(
        self,
        *,
        initial_environment: bool,
        learning_capture: bool,
    ) -> tuple[str, ...]:
        if self._learning_session and (initial_environment or learning_capture):
            if not self._learning_home_state_volume_name:
                raise DockerExecutionError("learning HOME tmpfs volume is unavailable")
            return (
                "--mount",
                (
                    f"type=volume,source={self._learning_home_state_volume_name},"
                    "destination=/home/agent"
                ),
            )
        return ("--tmpfs", "/home/agent:rw,nosuid,nodev,size=64m")

    def _verify_bind_source_seals(self) -> None:
        for source_seal in self._bind_source_seals:
            source_seal.verify()

    @staticmethod
    def _render_memory_mounts(
        binding: HarnessMemoryMountBinding,
    ) -> tuple[str, ...]:
        namespace_root = (
            PurePosixPath("/workspace")
            if binding.mount_target is MemoryMountTarget.WORKSPACE
            else PurePosixPath("/home/agent")
        )
        destination = namespace_root / binding.relative_target
        mount = f"type=bind,src={binding.host_source},dst={destination}"
        if binding.path_policy is None:
            if not binding.writable:
                mount = f"{mount},readonly"
            return (mount,)
        mount = f"{mount},readonly"
        writable_mounts = tuple(
            f"type=bind,src={binding.host_source.joinpath(*path.parts)},"
            f"dst={destination / path}"
            for path in binding.path_policy.writable_paths
        )
        return (mount, *writable_mounts)

    @staticmethod
    def _render_readonly_memory_mount(binding: HarnessMemoryMountBinding) -> str:
        namespace_root = (
            PurePosixPath("/workspace")
            if binding.mount_target is MemoryMountTarget.WORKSPACE
            else PurePosixPath("/home/agent")
        )
        destination = namespace_root / binding.relative_target
        return f"type=bind,src={binding.host_source},dst={destination},readonly"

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
            unresolved_removed = self._remove_unresolved_containers(close_deadline)
            mediator_removed = (
                True
                if not self._tool_mediator_container_id
                else self._remove_container(
                    self._tool_mediator_container_id,
                    close_deadline_monotonic=close_deadline,
                )
            )
            hook_dispatch_removed = (
                True
                if not self._hook_dispatch_container_id
                else self._remove_container(
                    self._hook_dispatch_container_id,
                    close_deadline_monotonic=close_deadline,
                )
            )
            unresolved_volumes_removed = self._remove_unresolved_volumes(close_deadline)
            socket_volume_removed = (
                True
                if not self._runtime_socket_volume_name
                else self._remove_volume(
                    self._runtime_socket_volume_name,
                    close_deadline_monotonic=close_deadline,
                )
            )
            learning_home_volume_removed = (
                True
                if not self._learning_home_state_volume_name
                else self._remove_volume(
                    self._learning_home_state_volume_name,
                    close_deadline_monotonic=close_deadline,
                )
            )
            learning_credential_volume_removed = (
                True
                if not self._learning_credential_state_volume_name
                else self._remove_volume(
                    self._learning_credential_state_volume_name,
                    close_deadline_monotonic=close_deadline,
                )
            )
            additional_resources_removed = self._destroy_additional_resources(close_deadline)
            all_removed = (
                removed
                and unresolved_removed
                and mediator_removed
                and hook_dispatch_removed
                and unresolved_volumes_removed
                and socket_volume_removed
                and learning_home_volume_removed
                and learning_credential_volume_removed
                and additional_resources_removed
            )
            if all_removed:
                phase_evidence = tracker.seal_completed_or_deadline(IncidentActor.INFRASTRUCTURE)
            else:
                phase_evidence = tracker.seal_failure(IncidentActor.INFRASTRUCTURE)
            self._destruction_proven = (
                all_removed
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

    def _remove_volume(
        self,
        volume_name: str,
        *,
        close_deadline_monotonic: float,
    ) -> bool:
        remaining = close_deadline_monotonic - self._monotonic_clock()
        if remaining <= 0:
            return False
        try:
            self._run_command(
                ("docker", "volume", "rm", "--force", volume_name),
                remaining,
            )
            remaining = close_deadline_monotonic - self._monotonic_clock()
            if remaining <= 0:
                return False
            inspected = self._run_command(
                ("docker", "volume", "inspect", volume_name),
                remaining,
            )
        except (OSError, subprocess.TimeoutExpired):
            return False
        return inspected.returncode != 0 and "no such volume" in inspected.stderr.lower()

    def _remove_unresolved_volumes(self, close_deadline: float) -> bool:
        all_removed = True
        for volume_name in tuple(self._unresolved_volume_names):
            removed = self._remove_volume(
                volume_name,
                close_deadline_monotonic=close_deadline,
            )
            if removed:
                self._unresolved_volume_names.discard(volume_name)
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
        learning_capture_removed = (
            True
            if not self._learning_capture_container_id
            else self._remove_container(
                self._learning_capture_container_id,
                close_deadline_monotonic=close_deadline,
            )
        )
        agent_removed = (
            True
            if not self._agent_container_id
            else self._remove_container(
                self._agent_container_id,
                close_deadline_monotonic=close_deadline,
            )
        )
        mediator_removed = (
            True
            if not self._tool_mediator_container_id
            else self._remove_container(
                self._tool_mediator_container_id,
                close_deadline_monotonic=close_deadline,
            )
        )
        hook_dispatch_removed = (
            True
            if not self._hook_dispatch_container_id
            else self._remove_container(
                self._hook_dispatch_container_id,
                close_deadline_monotonic=close_deadline,
            )
        )
        unresolved_volumes_removed = self._remove_unresolved_volumes(close_deadline)
        socket_volume_removed = (
            True
            if not self._runtime_socket_volume_name
            else self._remove_volume(
                self._runtime_socket_volume_name,
                close_deadline_monotonic=close_deadline,
            )
        )
        learning_home_volume_removed = (
            True
            if not self._learning_home_state_volume_name
            else self._remove_volume(
                self._learning_home_state_volume_name,
                close_deadline_monotonic=close_deadline,
            )
        )
        learning_credential_volume_removed = (
            True
            if not self._learning_credential_state_volume_name
            else self._remove_volume(
                self._learning_credential_state_volume_name,
                close_deadline_monotonic=close_deadline,
                )
            )
        credential_source_finalized = (
            self._finalize_credential_source_after_agent_container_removal(
                agent_container_removed=agent_removed,
                session_state_removed=(
                    learning_home_volume_removed
                    and learning_credential_volume_removed
                ),
                close_deadline=close_deadline,
            )
        )
        additional_resources_removed = self._destroy_additional_resources(close_deadline)
        self._destruction_proven = (
            extra_removed
            and unresolved_removed
            and learning_capture_removed
            and agent_removed
            and credential_source_finalized
            and mediator_removed
            and hook_dispatch_removed
            and unresolved_volumes_removed
            and socket_volume_removed
            and learning_home_volume_removed
            and learning_credential_volume_removed
            and additional_resources_removed
        )
        if self._destruction_proven:
            phase_evidence = tracker.seal_completed_or_deadline(IncidentActor.INFRASTRUCTURE)
        else:
            phase_evidence = tracker.seal_failure(IncidentActor.INFRASTRUCTURE)
        close_deadline_satisfied = (
            phase_evidence.termination_reason is LifecycleTerminationReason.COMPLETED
        )
        self._last_destruction_component_evidence = (
            DockerEnvironmentDestructionComponentEvidence(
                extra_container_removed=extra_removed,
                unresolved_containers_removed=unresolved_removed,
                capture_container_removed=learning_capture_removed,
                agent_container_removed=agent_removed,
                mediator_container_removed=mediator_removed,
                hook_dispatch_container_removed=hook_dispatch_removed,
                unresolved_volumes_removed=unresolved_volumes_removed,
                socket_volume_removed=socket_volume_removed,
                home_state_volume_removed=learning_home_volume_removed,
                credential_state_volume_removed=(
                    learning_credential_volume_removed
                ),
                credential_source_finalized=credential_source_finalized,
                additional_resources_removed=additional_resources_removed,
                close_deadline_satisfied=close_deadline_satisfied,
            )
        )
        self._destruction_proven = (
            self._destruction_proven and close_deadline_satisfied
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

    def _finalize_credential_source_after_agent_container_removal(
        self,
        *,
        agent_container_removed: bool,
        session_state_removed: bool,
        close_deadline: float,
    ) -> bool:
        del agent_container_removed, session_state_removed, close_deadline
        return True

    def _destroy_additional_resources(self, close_deadline: float) -> bool:
        del close_deadline
        return True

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
