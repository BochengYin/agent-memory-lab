"""CodingAgent and per-CodingTask session contracts."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING

from agent_memory_lab.interfaces.transport import AgentProcessTransport
from agent_memory_lab.models.agent import (
    AgentCapability,
    AgentPhaseRequest,
    AgentPhaseResult,
    CodingTaskSessionSummary,
    FinalizeCodingTaskSessionRequest,
    StartCodingTaskSessionRequest,
)

if TYPE_CHECKING:
    from agent_memory_lab.interfaces.agent_setup_renderer import AgentSetupRenderer


class CodingAgentError(RuntimeError):
    """A typed Agent implementation failure with a successfully closeable phase."""

    _SAFE_REASON_CODES = frozenset(
        {
            "event_schema_invalid",
            "session_identity_invalid",
            "tool_action_schema_invalid",
            "result_cardinality_invalid",
            "result_status_invalid",
            "model_turn_count_invalid",
        }
    )

    def __init__(self, message: str, *, safe_reason_code: str | None = None) -> None:
        if type(message) is not str or not message:
            raise ValueError("CodingAgentError message must be a non-empty string")
        if safe_reason_code is not None and safe_reason_code not in self._SAFE_REASON_CODES:
            raise ValueError("safe_reason_code is not allowlisted")
        self.safe_reason_code = safe_reason_code
        super().__init__(message)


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
    @property
    def capabilities(self) -> frozenset[AgentCapability]:
        """Return setup capabilities that this concrete Agent can actually consume."""

        return frozenset()

    @property
    def setup_renderer(self) -> AgentSetupRenderer | None:
        """Return the provider renderer, or None for setup-neutral diagnostic Agents."""

        return None

    @abstractmethod
    def start_coding_task_session(
        self, request: StartCodingTaskSessionRequest
    ) -> CodingTaskSession:
        """Create a new logical session for exactly one CodingTask."""
