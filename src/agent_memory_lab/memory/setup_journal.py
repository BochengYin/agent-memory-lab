"""Strict write-ahead journal for memory setup materialization."""

from __future__ import annotations

import json
import os
from dataclasses import replace
from pathlib import Path

from agent_memory_lab.models.memory import (
    AppliedMemorySetupRecord,
    ContributionSetupRecordEntry,
    MemorySetupPlan,
    MemorySetupStatus,
    PreparedContributionRecordEntry,
    validate_optional_sha256,
)


class MemorySetupJournalError(RuntimeError):
    pass


class MemorySetupJournalSealedError(MemorySetupJournalError):
    pass


class AppliedMemorySetupJournal:
    """Persist prepare evidence before any externally visible contribution mutation."""

    def __init__(self, path: Path, plan: MemorySetupPlan) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.exists() and self.path.stat().st_size:
            raise MemorySetupJournalError("refusing to overwrite an existing setup journal")
        self.plan = plan
        self._declared = {
            contribution.contribution_id: contribution.integration_point
            for contribution in plan.contributions
        }
        self._entries: list[ContributionSetupRecordEntry] = []
        self._entry_indexes: dict[str, int] = {}
        self._event_sequence = 0
        self._sealed = False
        self._append(
            "SetupJournalOpened",
            {"mechanism_id": plan.mechanism_id, "coding_task_id": plan.coding_task_id},
        )

    def prepare(self, prepared: PreparedContributionRecordEntry) -> None:
        self._ensure_open()
        expected_point = self._declared.get(prepared.contribution_id)
        if expected_point is None:
            raise MemorySetupJournalError(
                f"contribution is not declared by the setup plan: {prepared.contribution_id}"
            )
        if expected_point is not prepared.integration_point:
            raise MemorySetupJournalError("prepared integration point differs from setup plan")
        if prepared.contribution_id in self._entry_indexes:
            raise MemorySetupJournalError("contribution was already prepared")
        sequence_number = self._append(
            "ContributionPrepared",
            {
                "contribution_id": prepared.contribution_id,
                "integration_point": prepared.integration_point.value,
                "owner": prepared.owner,
                "cleanup_descriptor": {
                    "resource_kind": prepared.cleanup_descriptor.resource_kind.value,
                    "resource_id": prepared.cleanup_descriptor.resource_id,
                    "prior_content_sha256": prepared.cleanup_descriptor.prior_content_sha256,
                },
            },
        )
        self._entry_indexes[prepared.contribution_id] = len(self._entries)
        self._entries.append(
            ContributionSetupRecordEntry(
                contribution_id=prepared.contribution_id,
                integration_point=prepared.integration_point,
                owner=prepared.owner,
                cleanup_descriptor=prepared.cleanup_descriptor,
                prepared_sequence_number=sequence_number,
                applied_sequence_number=None,
                applied_content_sha256=None,
            )
        )

    def mark_applied(self, contribution_id: str, *, applied_content_sha256: str | None) -> None:
        self._ensure_open()
        validate_optional_sha256("applied_content_sha256", applied_content_sha256)
        try:
            entry_index = self._entry_indexes[contribution_id]
        except KeyError as error:
            raise MemorySetupJournalError("contribution must be prepared before apply") from error
        entry = self._entries[entry_index]
        if entry.applied_sequence_number is not None:
            raise MemorySetupJournalError("contribution was already applied")
        sequence_number = self._append(
            "ContributionApplied",
            {
                "contribution_id": contribution_id,
                "applied_content_sha256": applied_content_sha256,
            },
        )
        self._entries[entry_index] = replace(
            entry,
            applied_sequence_number=sequence_number,
            applied_content_sha256=applied_content_sha256,
        )

    def seal(
        self,
        status: MemorySetupStatus,
        *,
        phase_evidence_id: str,
    ) -> AppliedMemorySetupRecord:
        self._ensure_open()
        if not isinstance(phase_evidence_id, str) or not phase_evidence_id:
            raise MemorySetupJournalError(
                "phase_evidence_id must be a non-empty string before journal seal"
            )
        if status is MemorySetupStatus.COMPLETE:
            if set(self._entry_indexes) != set(self._declared) or any(
                entry.applied_sequence_number is None for entry in self._entries
            ):
                raise MemorySetupJournalError(
                    "complete setup requires every declared contribution to be applied"
                )
        self._append(
            "SetupJournalSealed",
            {
                "setup_status": status.value,
                "phase_evidence_id": phase_evidence_id,
            },
        )
        self._sealed = True
        return AppliedMemorySetupRecord(
            mechanism_id=self.plan.mechanism_id,
            coding_task_id=self.plan.coding_task_id,
            entries=tuple(self._entries),
            setup_status=status,
            phase_evidence_id=phase_evidence_id,
        )

    def _append(self, event_type: str, payload: dict[str, object]) -> int:
        sequence_number = self._event_sequence + 1
        event = {
            "schema_version": 1,
            "sequence_number": sequence_number,
            "event_type": event_type,
            "payload": payload,
        }
        with self.path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(event, sort_keys=True, separators=(",", ":")))
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        self._event_sequence = sequence_number
        return sequence_number

    def _ensure_open(self) -> None:
        if self._sealed:
            raise MemorySetupJournalSealedError("memory setup journal is sealed")
