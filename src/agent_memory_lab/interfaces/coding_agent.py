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


class CodingAgentError(RuntimeError):
    """A typed Agent implementation failure with a successfully closeable phase."""


class AgentOutputParserError(CodingAgentError):
    """Provider output could not be normalized into Agent events."""


class AgentTransportError(CodingAgentError):
    """The provider/session transport failed while the environment stayed healthy."""


class AgentSessionContinuityError(CodingAgentError):
    """The continuing provider session identity or existence could not be proven."""


class CodingTaskSession(ABC):
    @property
    @abstractmethod
    def agent_session_id(self) -> str:
        """Return the stable logical id shared by every Attempt in this CodingTask."""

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
