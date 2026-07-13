from __future__ import annotations

import json
from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest

from agent_memory_lab.implementations.memory_mechanisms.none import NoneMemoryMechanism
from agent_memory_lab.memory.setup_journal import AppliedMemorySetupJournal
from agent_memory_lab.models.agent import AgentCapability
from agent_memory_lab.models.memory import (
    MemoryAuditPolicy,
    MemoryCleanupRecord,
    MemoryCleanupStatus,
    MemorySetupContext,
    MemorySetupStatus,
    MemoryStateView,
)


def test_none_builds_one_immutable_empty_setup_plan_for_the_coding_task(tmp_path: Path) -> None:
    mechanism = NoneMemoryMechanism()
    context = MemorySetupContext(
        benchmark_run_id="run-1",
        scenario_id="scenario-1",
        coding_task_id="task-1",
        task_position=1,
        public_task_specification="Preserve answer.",
        agent_capabilities=frozenset({AgentCapability.INSTRUCTIONS}),
        memory_state_view=MemoryStateView(scopes=()),
    )

    plan = mechanism.build_coding_task_setup(context)

    assert plan.mechanism_id == "none"
    assert plan.coding_task_id == "task-1"
    assert plan.contributions == ()
    assert plan.state_scopes == ()
    assert plan.required_agent_capabilities == frozenset()
    assert plan.audit_policy is MemoryAuditPolicy.NO_EXTERNAL_STATE
    with pytest.raises(FrozenInstanceError):
        plan.coding_task_id = "changed"

    journal = AppliedMemorySetupJournal(tmp_path / "setup.jsonl", plan)
    applied = journal.seal(
        MemorySetupStatus.COMPLETE,
        phase_evidence_id="task-1:setup:evidence",
    )
    cleanup = MemoryCleanupRecord.for_empty_setup(
        applied,
        phase_evidence_id="task-1:cleanup:evidence",
    )

    assert applied.entries == ()
    assert applied.setup_status is MemorySetupStatus.COMPLETE
    assert applied.phase_evidence_id == "task-1:setup:evidence"
    assert cleanup.status is MemoryCleanupStatus.CLEANED
    assert cleanup.phase_evidence_id == "task-1:cleanup:evidence"
    assert cleanup.removed_contribution_ids == ()
    assert [
        json.loads(line)["event_type"]
        for line in (tmp_path / "setup.jsonl").read_text(encoding="utf-8").splitlines()
    ] == ["SetupJournalOpened", "SetupJournalSealed"]
