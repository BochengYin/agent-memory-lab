"""Public, read-only diagnostic seed condition with explicit provenance."""

from __future__ import annotations

from dataclasses import dataclass

from agent_memory_lab.interfaces.memory_mechanism import MemoryMechanism
from agent_memory_lab.models.memory import (
    DeterministicFile,
    MemoryAuditPolicy,
    MemorySetupContext,
    MemorySetupPlan,
    WorkspaceOverlay,
    validate_stable_identifier,
)


@dataclass(frozen=True)
class SeedProvenance:
    seed_id: str
    source_revision: str
    contains_private_information: bool = False

    def __post_init__(self) -> None:
        validate_stable_identifier("seed_id", self.seed_id)
        validate_stable_identifier("source_revision", self.source_revision)
        if not isinstance(self.contains_private_information, bool):
            raise ValueError("contains_private_information must be a bool")


class SeededReadonlyMemoryMechanism(MemoryMechanism):
    """Install one deterministic workspace seed without writable durable state."""

    def __init__(
        self,
        *,
        provenance: SeedProvenance,
        files: tuple[DeterministicFile, ...],
    ) -> None:
        if not isinstance(provenance, SeedProvenance):
            raise ValueError("provenance must be a SeedProvenance")
        if (
            not isinstance(files, tuple)
            or not files
            or any(not isinstance(file, DeterministicFile) for file in files)
        ):
            raise ValueError("files must be a non-empty tuple of DeterministicFile values")
        self.provenance = provenance
        self._overlay = WorkspaceOverlay(
            contribution_id="diagnostic-seed",
            owner=self.mechanism_id,
            files=files,
        )

    @property
    def mechanism_id(self) -> str:
        return f"seeded-readonly:{self.provenance.seed_id}"

    def build_coding_task_setup(self, context: MemorySetupContext) -> MemorySetupPlan:
        return MemorySetupPlan(
            mechanism_id=self.mechanism_id,
            coding_task_id=context.coding_task_id,
            contributions=(self._overlay,),
            state_scopes=(),
            required_agent_capabilities=frozenset(),
            audit_policy=MemoryAuditPolicy.DECLARED_STATE_ONLY,
        )
