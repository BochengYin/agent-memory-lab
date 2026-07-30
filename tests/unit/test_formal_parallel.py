from __future__ import annotations

import os
from pathlib import Path

import pytest

from agent_memory_lab.experiment_orchestrator import formal_parallel
from agent_memory_lab.models.experiment_execution import InterruptedRecordsState
from agent_memory_lab.run_records import resume


def test_oversized_interrupted_records_are_rejected_before_open_or_hash(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    artifact_root = tmp_path / "artifacts"
    relative_records = Path("blocked-runs/run-1/epoch-1/records/records.jsonl")
    records = artifact_root / relative_records
    records.parent.mkdir(parents=True)
    records.touch(mode=0o600)
    records.chmod(0o600)
    os.truncate(
        records,
        formal_parallel.FORMAL_PAUSE_INTERRUPTED_RECORDS_MAX_BYTES + 1,
    )
    def fail_if_records_loaded(*args, **kwargs):
        del args, kwargs
        raise AssertionError("oversized interrupted records were loaded")

    monkeypatch.setattr(resume, "_read_descriptor_bytes", fail_if_records_loaded)

    assert formal_parallel._observe_interrupted_records(
        artifact_root,
        relative_records,
    ) == (
        InterruptedRecordsState.UNSAFE_OR_UNSTABLE,
        None,
        None,
        None,
    )
