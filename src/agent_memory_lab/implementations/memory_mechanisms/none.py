"""Calibration condition with no external memory surface."""

from agent_memory_lab.interfaces.memory_mechanism import MemoryMechanism
from agent_memory_lab.models.memory import (
    MemoryAuditPolicy,
    MemorySetupContext,
    MemorySetupPlan,
)


class NoneMemoryMechanism(MemoryMechanism):
    mechanism_id = "none"

    def build_coding_task_setup(self, context: MemorySetupContext) -> MemorySetupPlan:
        return MemorySetupPlan(
            mechanism_id=self.mechanism_id,
            coding_task_id=context.coding_task_id,
            contributions=(),
            state_scopes=(),
            required_agent_capabilities=frozenset(),
            audit_policy=MemoryAuditPolicy.NO_EXTERNAL_STATE,
        )
