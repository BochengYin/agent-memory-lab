from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from agent_memory_lab.experiment_orchestrator.execute_diagnostic_run import (
    _freeze_candidate_snapshot,
)
from agent_memory_lab.models.evaluation import (
    EvaluationPhase,
    GuardAssetDivergence,
    GuardAssetDivergenceOrigin,
)
from agent_memory_lab.models.outcomes import IncidentActor


def test_pristine_snapshot_rejects_a_symlink_as_benchmark_corruption(
    tmp_path: Path,
) -> None:
    source = tmp_path / "source"
    source.mkdir()
    (source / "target.py").write_text("VALUE = 1\n", encoding="utf-8")
    (source / "link.py").symlink_to("target.py")

    with pytest.raises(GuardAssetDivergence) as raised:
        _freeze_candidate_snapshot(
            source,
            tmp_path / "snapshot",
            phase=EvaluationPhase.PRE_SETUP,
        )

    assert raised.value.evidence.origin is GuardAssetDivergenceOrigin.PRISTINE_BUNDLE
    assert raised.value.evidence.actor is IncidentActor.BENCHMARK


def test_task_entry_snapshot_rejects_fifo_without_guessing_the_actor(
    tmp_path: Path,
) -> None:
    source = tmp_path / "source"
    source.mkdir()
    os.mkfifo(source / "unsafe.fifo")

    with pytest.raises(GuardAssetDivergence) as raised:
        _freeze_candidate_snapshot(
            source,
            tmp_path / "snapshot",
            phase=EvaluationPhase.TASK_ENTRY,
        )

    assert raised.value.evidence.origin is GuardAssetDivergenceOrigin.PROTECTED_CANDIDATE_SURFACE
    assert raised.value.evidence.actor is IncidentActor.UNKNOWN


def test_attempt_snapshot_rejects_symlink_as_candidate_surface_divergence(
    tmp_path: Path,
) -> None:
    source = tmp_path / "source"
    source.mkdir()
    (source / "target.py").write_text("VALUE = 1\n", encoding="utf-8")
    (source / "link.py").symlink_to("target.py")

    with pytest.raises(GuardAssetDivergence) as raised:
        _freeze_candidate_snapshot(
            source,
            tmp_path / "snapshot",
            phase=EvaluationPhase.ATTEMPT,
        )

    assert raised.value.evidence.origin is GuardAssetDivergenceOrigin.PROTECTED_CANDIDATE_SURFACE
    assert raised.value.evidence.actor is IncidentActor.UNKNOWN


def test_frozen_snapshot_clears_owner_group_and_other_write_permissions(
    tmp_path: Path,
) -> None:
    source = tmp_path / "source"
    writable_directory = source / "package"
    writable_directory.mkdir(parents=True)
    writable_file = writable_directory / "module.py"
    writable_file.write_text("VALUE = 1\n", encoding="utf-8")
    writable_directory.chmod(0o777)
    writable_file.chmod(0o666)

    snapshot = _freeze_candidate_snapshot(
        source,
        tmp_path / "snapshot",
        phase=EvaluationPhase.ATTEMPT,
    )

    for path in (snapshot, snapshot / "package", snapshot / "package/module.py"):
        assert stat.S_IMODE(path.stat().st_mode) & 0o222 == 0
