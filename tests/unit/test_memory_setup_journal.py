from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from pathlib import Path, PurePosixPath

import pytest

from agent_memory_lab.memory.setup_journal import (
    AppliedMemorySetupJournal,
    MemorySetupJournalError,
    MemorySetupJournalSealedError,
)
from agent_memory_lab.models.memory import (
    ContributionCleanupDescriptor,
    DeterministicFile,
    MemoryAuditPolicy,
    MemoryCleanupResourceKind,
    MemoryIntegrationPoint,
    MemorySetupPlan,
    MemorySetupStatus,
    PreparedContributionRecordEntry,
    WorkspaceOverlay,
)


def _plan(*contribution_ids: str) -> MemorySetupPlan:
    return MemorySetupPlan(
        mechanism_id="synthetic",
        coding_task_id="task-1",
        contributions=tuple(
            WorkspaceOverlay(
                contribution_id=contribution_id,
                owner="synthetic",
                files=(
                    DeterministicFile(
                        relative_path=PurePosixPath(f"{contribution_id}.txt"),
                        content=b"memory",
                    ),
                ),
            )
            for contribution_id in contribution_ids
        ),
        state_scopes=(),
        required_agent_capabilities=frozenset(),
        audit_policy=MemoryAuditPolicy.DECLARED_STATE_ONLY,
    )


def _prepared(contribution_id: str) -> PreparedContributionRecordEntry:
    return PreparedContributionRecordEntry(
        contribution_id=contribution_id,
        integration_point=MemoryIntegrationPoint.WORKSPACE_ASSETS,
        owner="synthetic",
        cleanup_descriptor=ContributionCleanupDescriptor(
            contribution_id=contribution_id,
            integration_point=MemoryIntegrationPoint.WORKSPACE_ASSETS,
            resource_kind=MemoryCleanupResourceKind.PATH,
            resource_id=f"surface:{contribution_id}",
            owner="synthetic",
            prior_content_sha256=None,
        ),
    )


def _read_events(path: Path) -> list[dict[str, object]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def _write_events(path: Path, events: list[dict[str, object]]) -> None:
    path.write_text(
        "".join(
            json.dumps(event, sort_keys=True, separators=(",", ":")) + "\n"
            for event in events
        ),
        encoding="utf-8",
    )


def test_journal_creation_fsyncs_the_file_then_its_parent_directory(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fsynced_file_types: list[int] = []
    real_fsync = os.fsync

    def recording_fsync(file_descriptor: int) -> None:
        fsynced_file_types.append(stat.S_IFMT(os.fstat(file_descriptor).st_mode))
        real_fsync(file_descriptor)

    monkeypatch.setattr(os, "fsync", recording_fsync)

    AppliedMemorySetupJournal(tmp_path / "evidence" / "setup.jsonl", _plan())

    first_file_fsync = fsynced_file_types.index(stat.S_IFREG)
    assert stat.S_IFDIR in fsynced_file_types[first_file_fsync + 1 :]


def test_recovery_round_trips_a_closed_journal_without_appending(tmp_path: Path) -> None:
    journal_path = tmp_path / "setup.jsonl"
    journal = AppliedMemorySetupJournal(journal_path, _plan("overlay"))
    journal.prepare(_prepared("overlay"))
    journal.mark_applied("overlay", applied_content_sha256="1" * 64)
    expected = journal.seal(
        MemorySetupStatus.COMPLETE,
        phase_evidence_id="task-1:setup:evidence",
    )
    bytes_before_recovery = journal_path.read_bytes()

    recovered = AppliedMemorySetupJournal.recover_setup_record(journal_path)

    assert recovered == expected
    assert journal_path.read_bytes() == bytes_before_recovery


def test_partial_seal_preserves_reverse_cleanup_order_and_rejects_later_appends(
    tmp_path: Path,
) -> None:
    journal_path = tmp_path / "setup.jsonl"
    journal = AppliedMemorySetupJournal(journal_path, _plan("first", "second"))
    journal.prepare(_prepared("first"))
    journal.mark_applied("first", applied_content_sha256="1" * 64)
    journal.prepare(_prepared("second"))

    record = journal.seal(
        MemorySetupStatus.PARTIAL_FAILED,
        phase_evidence_id="task-1:setup:evidence",
    )

    assert [descriptor.contribution_id for descriptor in record.cleanup_order] == [
        "second",
        "first",
    ]
    assert record.entries[0].applied_content_sha256 == "1" * 64
    assert record.entries[1].applied_content_sha256 is None
    with pytest.raises(MemorySetupJournalSealedError):
        journal.mark_applied("second", applied_content_sha256="2" * 64)


def test_seal_rejects_an_empty_phase_evidence_id_without_appending(tmp_path: Path) -> None:
    journal_path = tmp_path / "setup.jsonl"
    journal = AppliedMemorySetupJournal(journal_path, _plan())

    with pytest.raises(MemorySetupJournalError, match="phase_evidence_id"):
        journal.seal(MemorySetupStatus.COMPLETE, phase_evidence_id="")

    assert [event["event_type"] for event in _read_events(journal_path)] == [
        "SetupJournalOpened"
    ]


def test_subprocess_crash_open_journal_is_sealed_partial_and_recovery_is_idempotent(
    tmp_path: Path,
) -> None:
    journal_path = tmp_path / "setup.jsonl"
    script = """
import os
import sys
from pathlib import Path, PurePosixPath
from agent_memory_lab.memory.setup_journal import AppliedMemorySetupJournal
from agent_memory_lab.models.memory import (
    ContributionCleanupDescriptor,
    DeterministicFile,
    MemoryAuditPolicy,
    MemoryCleanupResourceKind,
    MemoryIntegrationPoint,
    MemorySetupPlan,
    PreparedContributionRecordEntry,
    WorkspaceOverlay,
)

path = Path(sys.argv[1])
contribution = WorkspaceOverlay(
    contribution_id="crashed-overlay",
    owner="synthetic",
    files=(DeterministicFile(PurePosixPath("memory.txt"), b"memory"),),
)
plan = MemorySetupPlan(
    mechanism_id="synthetic",
    coding_task_id="task-1",
    contributions=(contribution,),
    state_scopes=(),
    required_agent_capabilities=frozenset(),
    audit_policy=MemoryAuditPolicy.DECLARED_STATE_ONLY,
)
journal = AppliedMemorySetupJournal(path, plan)
journal.prepare(
    PreparedContributionRecordEntry(
        contribution_id="crashed-overlay",
        integration_point=MemoryIntegrationPoint.WORKSPACE_ASSETS,
        owner="synthetic",
        cleanup_descriptor=ContributionCleanupDescriptor(
            contribution_id="crashed-overlay",
            integration_point=MemoryIntegrationPoint.WORKSPACE_ASSETS,
            resource_kind=MemoryCleanupResourceKind.PATH,
            resource_id="surface:crashed-overlay",
            owner="synthetic",
            prior_content_sha256=None,
        ),
    )
)
os._exit(23)
"""

    crashed = subprocess.run(
        [sys.executable, "-c", script, str(journal_path)],
        check=False,
        env={
            **os.environ,
            "PYTHONPATH": str(Path(__file__).resolve().parents[2] / "src"),
        },
    )
    assert crashed.returncode == 23

    first_recovery = AppliedMemorySetupJournal.recover_setup_record(
        journal_path,
        interrupted_phase_evidence_id="task-1:recovered-setup:evidence",
    )
    bytes_after_first_recovery = journal_path.read_bytes()
    second_recovery = AppliedMemorySetupJournal.recover_setup_record(
        journal_path,
    )

    assert first_recovery.setup_status is MemorySetupStatus.PARTIAL_FAILED
    assert first_recovery.phase_evidence_id == "task-1:recovered-setup:evidence"
    assert [entry.contribution_id for entry in first_recovery.entries] == ["crashed-overlay"]
    assert first_recovery.entries[0].applied_sequence_number is None
    assert second_recovery == first_recovery
    assert journal_path.read_bytes() == bytes_after_first_recovery
    assert [event["event_type"] for event in _read_events(journal_path)] == [
        "SetupJournalOpened",
        "ContributionPrepared",
        "SetupJournalSealed",
    ]


@pytest.mark.parametrize(
    "corrupt_event",
    [
        {"field": "sequence_number", "value": 7},
        {"field": "schema_version", "value": 2},
        {"field": "unexpected", "value": "not-in-schema"},
    ],
)
def test_recovery_rejects_noncanonical_event_schema(
    tmp_path: Path,
    corrupt_event: dict[str, object],
) -> None:
    journal_path = tmp_path / "setup.jsonl"
    AppliedMemorySetupJournal(journal_path, _plan())
    events = _read_events(journal_path)
    events[0][str(corrupt_event["field"])] = corrupt_event["value"]
    _write_events(journal_path, events)

    with pytest.raises(MemorySetupJournalError):
        AppliedMemorySetupJournal.recover_setup_record(
            journal_path,
            interrupted_phase_evidence_id="task-1:recovered-setup:evidence",
        )


def test_recovery_rejects_invalid_event_order_without_appending(tmp_path: Path) -> None:
    journal_path = tmp_path / "setup.jsonl"
    journal = AppliedMemorySetupJournal(journal_path, _plan("first", "second"))
    journal.prepare(_prepared("first"))
    events = _read_events(journal_path)
    duplicate_prepare = dict(events[-1])
    duplicate_prepare["sequence_number"] = 3
    duplicate_prepare["payload"] = {
        **duplicate_prepare["payload"],
        "contribution_id": "second",
    }
    events.append(duplicate_prepare)
    _write_events(journal_path, events)
    corrupt_bytes = journal_path.read_bytes()

    with pytest.raises(MemorySetupJournalError, match="applied before preparing the next"):
        AppliedMemorySetupJournal.recover_setup_record(
            journal_path,
            interrupted_phase_evidence_id="task-1:recovered-setup:evidence",
        )

    assert journal_path.read_bytes() == corrupt_bytes


@pytest.mark.parametrize("corruption", ["duplicate-field", "missing-final-newline"])
def test_recovery_rejects_ambiguous_or_torn_jsonl_events(
    tmp_path: Path,
    corruption: str,
) -> None:
    journal_path = tmp_path / "setup.jsonl"
    AppliedMemorySetupJournal(journal_path, _plan())
    raw = journal_path.read_text(encoding="utf-8")
    if corruption == "duplicate-field":
        raw = raw.replace(
            '"schema_version":1,',
            '"schema_version":1,"schema_version":1,',
        )
    else:
        raw = raw.removesuffix("\n")
    journal_path.write_text(raw, encoding="utf-8")

    with pytest.raises(MemorySetupJournalError):
        AppliedMemorySetupJournal.recover_setup_record(
            journal_path,
            interrupted_phase_evidence_id="task-1:recovered-setup:evidence",
        )
