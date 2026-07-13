"""High-level environment lifecycle; container details stay in implementations."""

from abc import ABC, abstractmethod
from typing import ContextManager

from agent_memory_lab.interfaces.transport import AgentProcessTransport
from agent_memory_lab.models.evaluation import EvaluationExecutionResult, EvaluationPhaseRequest
from agent_memory_lab.models.execution import (
    OpenAgentPhaseRequest,
    OpenCodingTaskEnvironmentRequest,
    OpenFinalizationPhaseRequest,
)


class ExecutionEnvironmentError(RuntimeError):
    """An environment control-plane invariant could not be proven."""


class CodingTaskEnvironment(ABC):
    @abstractmethod
    def agent_phase(self, request: OpenAgentPhaseRequest) -> ContextManager[AgentProcessTransport]:
        """Open one atomic Attempt execution lease."""

    @abstractmethod
    def finalization_phase(
        self, request: OpenFinalizationPhaseRequest
    ) -> ContextManager[AgentProcessTransport]:
        """Open a local, network-free lease with candidate code read-only."""

    @abstractmethod
    def close(self) -> None:
        """Destroy all environment-owned resources."""


class ExecutionEnvironment(ABC):
    @abstractmethod
    def open_coding_task_environment(
        self, request: OpenCodingTaskEnvironmentRequest
    ) -> CodingTaskEnvironment:
        """Create the persistent environment for one CodingTask."""

    @abstractmethod
    def run_evaluation_phase(self, request: EvaluationPhaseRequest) -> EvaluationExecutionResult:
        """Evaluate a frozen snapshot in isolated ephemeral environments."""
