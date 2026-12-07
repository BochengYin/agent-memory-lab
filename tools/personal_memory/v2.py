"""Project immutable v2 lessons into the personal memory schema."""

from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import TransferableLessonMemory

from .store import MemoryRecord, MemorySource


def from_card(card: TransferableLessonMemory, repository: str, scope: str) -> MemoryRecord:
    return MemoryRecord(
        kind="lesson",
        scope=scope,
        rule=card.invariant,
        applies_when=f"{card.trigger}\nSurfaces: {', '.join(card.affected_surfaces)}",
        avoid_when=card.do_not_apply_when,
        verification="\n".join((*card.verification_contexts, f"Preserve: {card.preserve}")),
        concepts=card.concepts,
        source=MemorySource(
            kind="task",
            reference=f"v2:{card.memory_id}:{card.content_sha256}",
            evidence=card.change_summary,
            repository=repository,
            revision=card.source_revision,
            task_id=card.source_task_id,
            target_passed=card.source_target_passed,
            regression_passed=card.source_regression_passed,
        ),
    )
