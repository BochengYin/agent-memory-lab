"""Deterministic setup fixture for free lifecycle and isolation tests."""

from pathlib import PurePosixPath

from agent_memory_lab.interfaces.memory_mechanism import MemoryMechanism
from agent_memory_lab.models.memory import (
    DeterministicFile,
    DeterministicFileInitializer,
    MemoryAuditPolicy,
    MemorySetupContext,
    MemorySetupPlan,
    MemoryStateMount,
    MemoryStateScope,
    WorkspaceOverlay,
)


class SyntheticSetupMechanism(MemoryMechanism):
    mechanism_id = "synthetic-setup-v1"

    def build_coding_task_setup(self, context: MemorySetupContext) -> MemorySetupPlan:
        state_scope = MemoryStateScope(
            scope_id="synthetic-state",
            relative_path=PurePosixPath("synthetic-state"),
            writable=True,
        )
        return MemorySetupPlan(
            mechanism_id=self.mechanism_id,
            coding_task_id=context.coding_task_id,
            contributions=(
                WorkspaceOverlay(
                    contribution_id="task-position-overlay",
                    owner=self.mechanism_id,
                    files=(
                        DeterministicFile(
                            PurePosixPath(".agent-memory/setup/task-position.txt"),
                            f"task-position={context.task_position}\n".encode("utf-8"),
                        ),
                    ),
                ),
                MemoryStateMount(
                    contribution_id="synthetic-state-mount",
                    owner=self.mechanism_id,
                    state_scope_id=state_scope.scope_id,
                    mount_path=PurePosixPath(".agent-memory/state"),
                    initializer=DeterministicFileInitializer(
                        files=(
                            DeterministicFile(
                                PurePosixPath("state-version.txt"),
                                b"synthetic-state-v1\n",
                            ),
                        )
                    ),
                ),
            ),
            state_scopes=(state_scope,),
            required_agent_capabilities=frozenset(),
            audit_policy=MemoryAuditPolicy.DECLARED_STATE_ONLY,
        )
