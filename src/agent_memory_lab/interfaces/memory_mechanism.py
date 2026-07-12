"""Setup-only MemoryMechanism contract."""

from abc import ABC, abstractmethod

from agent_memory_lab.models.memory import MemorySetupContext, MemorySetupPlan


class MemoryMechanism(ABC):
    @abstractmethod
    def build_coding_task_setup(self, context: MemorySetupContext) -> MemorySetupPlan:
        """Return one immutable setup declaration before the CodingTask starts."""
