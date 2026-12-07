"""High-level environment lifecycle; container details stay in implementations."""

from abc import ABC, abstractmethod
from contextlib import AbstractContextManager

from agent_memory_lab.interfaces.transport import AgentPhaseLease, FinalizationPhaseLease
from agent_memory_lab.models.evaluation import EvaluationPhaseRequest
from agent_memory_lab.models.execution import (
    AgentPhaseEvidence,
    AgentPhaseExitReason,
    AgentProcessOutputEvidence,
    OpenAgentPhaseRequest,
    OpenCodingTaskEnvironmentRequest,
    OpenFinalizationPhaseRequest,
)
from agent_memory_lab.models.lifecycle import LifecyclePhaseEvidence
from agent_memory_lab.models.lifecycle_execution import (
    EnvironmentCloseResult,
    EvaluationPhaseExecution,
)
from agent_memory_lab.models.run_records import (
    AgentPhaseClosePartialRecord,
    EnvironmentCloseEvidence,
    EnvironmentResourceDisposition,
)


class ExecutionEnvironmentError(RuntimeError):
    """An environment control-plane invariant could not be proven."""

    def __init__(
        self,
        message: str,
        *,
        evidence_integrity: bool = True,
        lifecycle_evidence: tuple[LifecyclePhaseEvidence, ...] = (),
        agent_phase_close_partial_record: AgentPhaseClosePartialRecord | None = None,
    ) -> None:
        if not message:
            raise ValueError("execution environment error message must not be empty")
        if not isinstance(evidence_integrity, bool):
            raise ValueError("evidence_integrity must be a bool")
        if not isinstance(lifecycle_evidence, tuple) or any(
            not isinstance(evidence, LifecyclePhaseEvidence) for evidence in lifecycle_evidence
        ):
            raise ValueError("lifecycle_evidence must contain only LifecyclePhaseEvidence values")
        if (
            agent_phase_close_partial_record is not None
            and type(agent_phase_close_partial_record) is not AgentPhaseClosePartialRecord
        ):
            raise ValueError(
                "agent_phase_close_partial_record must be AgentPhaseClosePartialRecord or None"
            )
        self.evidence_integrity = evidence_integrity
        self.lifecycle_evidence = lifecycle_evidence
        self.agent_phase_close_partial_record = agent_phase_close_partial_record
        super().__init__(message)


class CodingTaskEnvironmentOpenError(ExecutionEnvironmentError):
    """A failed open with an explicit verdict for any partially created resources."""

    _SAFE_REASON_CODES = frozenset(
        {
            "learning_session_admission_mismatch",
            "credential_source_not_ready",
            "tool_or_hook_admission_failed",
            "docker_environment_open_failed",
            "gateway_identity_invalid",
            "gateway_deployment_failed",
            "gateway_deployment_cleanup_unproven",
            "agent_environment_construction_failed",
            "agent_environment_construction_cleanup_unproven",
            "credential_materialization_failed",
            "environment_open_unclassified",
        }
    )

    def __init__(
        self,
        message: str,
        *,
        resource_disposition: EnvironmentResourceDisposition,
        close_result: EnvironmentCloseResult | None = None,
        safe_reason_code: str | None = None,
    ) -> None:
        if safe_reason_code is not None and safe_reason_code not in self._SAFE_REASON_CODES:
            raise ValueError("safe_reason_code is not allowlisted")
        if not isinstance(resource_disposition, EnvironmentResourceDisposition):
            raise ValueError("resource_disposition must be an EnvironmentResourceDisposition")
        if resource_disposition is EnvironmentResourceDisposition.NOT_CREATED:
            if close_result is not None:
                raise ValueError("a not-created environment cannot have close evidence")
            evidence_integrity = True
            lifecycle_evidence = ()
        else:
            if not isinstance(close_result, EnvironmentCloseResult):
                raise ValueError("a partially created environment requires close evidence")
            recorded_disposition = close_result.close_evidence.resource_disposition
            if resource_disposition is not recorded_disposition:
                raise ValueError("resource disposition must agree with environment close evidence")
            evidence_integrity = close_result.close_evidence.evidence_integrity
            lifecycle_evidence = (close_result.phase_evidence,)
        self.resource_disposition = resource_disposition
        self.close_result = close_result
        self.safe_reason_code = safe_reason_code
        super().__init__(
            message,
            evidence_integrity=evidence_integrity,
            lifecycle_evidence=lifecycle_evidence,
        )

    def to_environment_close_evidence(
        self,
        *,
        task_position: int,
    ) -> EnvironmentCloseEvidence:
        if self.close_result is not None:
            return self.close_result.close_evidence
        return EnvironmentCloseEvidence(
            task_position=task_position,
            environment_closed=False,
            credential_state_destroyed=True,
            evidence_integrity=True,
            phase_evidence_id=None,
            resource_disposition=EnvironmentResourceDisposition.NOT_CREATED,
        )


class AgentPhaseDeadlineExceeded(ExecutionEnvironmentError):
    """Agent work exhausted its clock; a successful close barrier may still permit evaluation."""


class AgentPhasePauseRequested(RuntimeError):
    """The scheduler stopped an active Agent phase, with full or partial close proof."""

    def __init__(
        self,
        *,
        evidence: AgentPhaseEvidence | None,
        close_error: ExecutionEnvironmentError | None = None,
    ) -> None:
        if evidence is not None and type(evidence) is not AgentPhaseEvidence:
            raise TypeError("evidence must be AgentPhaseEvidence or None")
        if evidence is not None and (evidence.exit_reason is not AgentPhaseExitReason.EXCEPTION):
            raise ValueError("pause evidence must use the frozen EXCEPTION process-stop reason")
        if close_error is not None and not isinstance(close_error, ExecutionEnvironmentError):
            raise TypeError("close_error must be an ExecutionEnvironmentError or None")
        if (evidence is None) is (close_error is None):
            raise ValueError("pause requires exactly one of evidence or close_error")
        self.evidence = evidence
        self.close_error = close_error
        super().__init__("formal benchmark execution pause requested")


class AgentProcessDeadlineExceeded(AgentPhaseDeadlineExceeded):
    """A provider process deadline with bounded stdout observed before termination."""

    max_partial_stream_characters = 262_144

    def __init__(self, message: str, *, partial_stdout: str) -> None:
        if not isinstance(partial_stdout, str):
            raise ValueError("partial_stdout must be a string")
        self.partial_stdout = partial_stdout[: self.max_partial_stream_characters]
        super().__init__(message)


class AgentProcessOutputLimitExceeded(RuntimeError):
    """A provider process exceeded its host capture quota and was reaped."""

    def __init__(
        self,
        message: str,
        *,
        partial_stdout: str,
        partial_stderr: str,
        output_evidence: AgentProcessOutputEvidence,
    ) -> None:
        if not isinstance(partial_stdout, str) or not isinstance(partial_stderr, str):
            raise ValueError("partial process streams must be strings")
        if type(output_evidence) is not AgentProcessOutputEvidence:
            raise ValueError("output_evidence must be AgentProcessOutputEvidence")
        if not output_evidence.output_limit_exceeded:
            raise ValueError("output_evidence must prove an exceeded output limit")
        self.partial_stdout = partial_stdout
        self.partial_stderr = partial_stderr
        self.output_evidence = output_evidence
        super().__init__(message)


class FinalizationDeadlineExceeded(ExecutionEnvironmentError):
    """Mechanism-owned finalization exhausted its phase clock in a healthy context."""


class CodingTaskEnvironment(ABC):
    @abstractmethod
    def agent_phase(
        self, request: OpenAgentPhaseRequest
    ) -> AbstractContextManager[AgentPhaseLease]:
        """Open one atomic Attempt execution lease."""

    @abstractmethod
    def finalization_phase(
        self, request: OpenFinalizationPhaseRequest
    ) -> AbstractContextManager[FinalizationPhaseLease]:
        """Open a local, network-free lease with candidate code read-only."""

    def detach_memory_mount_bindings(self, *, deadline_monotonic: float) -> None:
        """Release task memory binds inside the caller-owned cleanup deadline.

        Environments without separately attached memory bindings need no action.  A
        concrete adapter may stop the resource that owns its mounts here, but must
        not seal environment-close or credential-destruction evidence until close().
        """

        del deadline_monotonic

    @abstractmethod
    def close(self) -> EnvironmentCloseResult:
        """Destroy resources and return the first sealed close verdict idempotently."""


class ExecutionEnvironment(ABC):
    @abstractmethod
    def open_coding_task_environment(
        self, request: OpenCodingTaskEnvironmentRequest
    ) -> CodingTaskEnvironment:
        """Create the persistent environment for one CodingTask."""

    @abstractmethod
    def run_evaluation_phase(self, request: EvaluationPhaseRequest) -> EvaluationPhaseExecution:
        """Evaluate a frozen snapshot in isolated ephemeral environments."""
