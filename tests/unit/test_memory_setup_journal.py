from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

import pytest

from agent_memory_lab.memory.setup_journal import (
    AppliedMemorySetupJournal,
    MemorySetupJournalError,
    MemorySetupJournalSealedError,
)
from agent_memory_lab.models.memory import (
    ContributionCleanupDescriptor,
    MemoryAuditPolicy,
    MemoryCleanupResourceKind,
    MemoryIntegrationPoint,
    MemorySetupPlan,
    MemorySetupStatus,
    PreparedContributionRecordEntry,
)


@dataclass(frozen=True)
class SyntheticContribution:
    contribution_id: str
    integration_point: MemoryIntegrationPoint


def test_setup_journal_persists_prepare_before_apply_and_reverses_cleanup_order(
    tmp_path: Path,
) -> None:
    first = SyntheticContribution("first", MemoryIntegrationPoint.WORKSPACE_ASSETS)
    second = SyntheticContribution("second", MemoryIntegrationPoint.AGENT_INSTRUCTIONS)
    plan = MemorySetupPlan(
        mechanism_id="synthetic",
        coding_task_id="task-1",
        contributions=(first, second),
        state_scopes=(),
        required_agent_capabilities=frozenset(),
        audit_policy=MemoryAuditPolicy.DECLARED_STATE_ONLY,
    )
    journal_path = tmp_path / "setup.jsonl"
    journal = AppliedMemorySetupJournal(journal_path, plan)
    first_prepared = PreparedContributionRecordEntry(
        contribution_id="first",
        integration_point=MemoryIntegrationPoint.WORKSPACE_ASSETS,
        owner="synthetic",
        cleanup_descriptor=ContributionCleanupDescriptor(
            contribution_id="first",
            integration_point=MemoryIntegrationPoint.WORKSPACE_ASSETS,
            resource_kind=MemoryCleanupResourceKind.PATH,
            resource_id="workspace:index",
            owner="synthetic",
            prior_content_sha256=None,
        ),
    )
    second_prepared = PreparedContributionRecordEntry(
        contribution_id="second",
        integration_point=MemoryIntegrationPoint.AGENT_INSTRUCTIONS,
        owner="synthetic",
        cleanup_descriptor=ContributionCleanupDescriptor(
            contribution_id="second",
            integration_point=MemoryIntegrationPoint.AGENT_INSTRUCTIONS,
            resource_kind=MemoryCleanupResourceKind.MANAGED_BLOCK,
            resource_id="instructions:block",
            owner="synthetic",
            prior_content_sha256="0" * 64,
        ),
    )

    journal.prepare(first_prepared)
    events_before_apply = [
        json.loads(line)["event_type"]
        for line in journal_path.read_text(encoding="utf-8").splitlines()
    ]
    journal.mark_applied("first", applied_content_sha256="1" * 64)
    journal.prepare(second_prepared)
    record = journal.seal(
        MemorySetupStatus.PARTIAL_FAILED,
        phase_evidence_id="task-1:setup:evidence",
    )

    assert events_before_apply == ["SetupJournalOpened", "ContributionPrepared"]
    assert [descriptor.contribution_id for descriptor in record.cleanup_order] == [
        "second",
        "first",
    ]
    assert record.entries[0].applied_content_sha256 == "1" * 64
    assert record.entries[1].applied_content_sha256 is None
    assert record.phase_evidence_id == "task-1:setup:evidence"
    sealed_event = json.loads(journal_path.read_text(encoding="utf-8").splitlines()[-1])
    assert sealed_event["payload"]["phase_evidence_id"] == "task-1:setup:evidence"
    with pytest.raises(MemorySetupJournalSealedError):
        journal.mark_applied("second", applied_content_sha256="2" * 64)


def test_setup_journal_rejects_an_empty_phase_fk_before_sealing(tmp_path: Path) -> None:
    plan = MemorySetupPlan(
        mechanism_id="none",
        coding_task_id="task-1",
        contributions=(),
        state_scopes=(),
        required_agent_capabilities=frozenset(),
        audit_policy=MemoryAuditPolicy.NO_EXTERNAL_STATE,
    )
    path = tmp_path / "setup.jsonl"
    journal = AppliedMemorySetupJournal(path, plan)

    with pytest.raises(MemorySetupJournalError, match="phase_evidence_id"):
        journal.seal(MemorySetupStatus.COMPLETE, phase_evidence_id="")

    assert [
        json.loads(line)["event_type"] for line in path.read_text(encoding="utf-8").splitlines()
    ] == ["SetupJournalOpened"]
