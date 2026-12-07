"""Transport exposed to CodingAgents only inside an execution phase lease."""

from abc import ABC, abstractmethod

from agent_memory_lab.models.agent import AgentProcessRequest, AgentProcessResult
from agent_memory_lab.models.execution import AgentPhaseEvidence
from agent_memory_lab.models.lifecycle import LifecyclePhaseEvidence


class AgentProcessTransport(ABC):
    @property
    def model_request_limit_exhausted(self) -> bool:
        """Whether the current phase exhausted its authoritative model-request cap."""

        return False

    @abstractmethod
    def execute_agent_process(self, request: AgentProcessRequest) -> AgentProcessResult:
        """Execute one provider process through the active phase lease."""


class AgentPhaseLease(AgentProcessTransport):
    @property
    @abstractmethod
    def evidence(self) -> AgentPhaseEvidence:
        """Return sealed grant/segment evidence after the lease exits successfully."""


class FinalizationPhaseLease(AgentProcessTransport):
    @abstractmethod
    def quiesce(self) -> None:
        """Revoke execution and return only after the finalization environment is quiescent.

        The context remains open so the harness can capture final evidence under the
        finalization deadline.  Exiting the context performs this barrier automatically
        when a caller error prevents an explicit quiesce.
        """

    @property
    @abstractmethod
    def evidence(self) -> LifecyclePhaseEvidence:
        """Return sealed finalization evidence after the lease exits."""
