"""CodingAgent and per-CodingTask session contracts."""

from abc import ABC, abstractmethod

from agent_memory_lab.interfaces.transport import AgentProcessTransport
from agent_memory_lab.models.agent import (
    AgentPhaseRequest,
    AgentPhaseResult,
    CodingTaskSessionSummary,
    FinalizeCodingTaskSessionRequest,
    StartCodingTaskSessionRequest,
)


class CodingTaskSession(ABC):
    @abstractmethod
    def run_agent_phase(
        self, request: AgentPhaseRequest, transport: AgentProcessTransport
    ) -> AgentPhaseResult:
        """Run one Attempt's bounded Agent phase in this continuing task session."""

    @abstractmethod
    def finalize(
        self, request: FinalizeCodingTaskSessionRequest, transport: AgentProcessTransport
    ) -> CodingTaskSessionSummary:
        """Close once without a model/network grant or candidate-code mutation."""


class CodingAgent(ABC):
    @abstractmethod
    def start_coding_task_session(
        self, request: StartCodingTaskSessionRequest
    ) -> CodingTaskSession:
        """Create a new logical session for exactly one CodingTask."""
