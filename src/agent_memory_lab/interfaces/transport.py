"""Transport exposed to CodingAgents only inside an execution phase lease."""

from abc import ABC, abstractmethod

from agent_memory_lab.models.agent import AgentProcessRequest, AgentProcessResult


class AgentProcessTransport(ABC):
    @abstractmethod
    def execute_agent_process(self, request: AgentProcessRequest) -> AgentProcessResult:
        """Execute one provider process through the active phase lease."""
