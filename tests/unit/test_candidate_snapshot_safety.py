from __future__ import annotations

import os
import stat
from pathlib import Path, PurePosixPath

import pytest

from agent_memory_lab.models.benchmark import (
    CodeStatePolicy,
    CodingTask,
    RepositoryScenario,
)
from agent_memory_lab.models.evaluation import (
    EvaluationInvocationPlan,
    GuardAssetDivergence,
    GuardAssetDivergenceOrigin,
)
from agent_memory_lab.models.outcomes import IncidentActor
from agent_memory_lab.workspace import WorkspaceManager


def _workspace_manager(tmp_path: Path) -> WorkspaceManager:
    scenario_root = tmp_path / "scenario"
    repository_source = scenario_root / "public/repository"
    repository_source.mkdir(parents=True)
    scenario = RepositoryScenario(
        schema_version=1,
        scenario_id="snapshot-safety",
        version="1",
        source_revision="0123456789abcdef",
        bundle_root=scenario_root,
        repository_source_path=PurePosixPath("public/repository"),
        code_state_policy=CodeStatePolicy.RESET,
        coding_tasks=(
            CodingTask(
                coding_task_id="task-1",
                position=1,
                specification_path=PurePosixPath("public/coding_tasks/task.md"),
                specification="Synthetic task.\n",
            ),
        ),
        authoritative_guards=(),
        evaluation_invocation_plan=EvaluationInvocationPlan((), frozenset()),
    )
    manager = WorkspaceManager(scenario=scenario, work_root=tmp_path / "run")
    manager.materialize_coding_task(task_position=1)
    return manager


def test_pre_setup_snapshot_treats_a_new_symlink_as_candidate_surface_divergence(
    tmp_path: Path,
) -> None:
    manager = _workspace_manager(tmp_path)
    source = manager.candidate_source
    (source / "target.py").write_text("VALUE = 1\n", encoding="utf-8")
    (source / "link.py").symlink_to("target.py")

    with pytest.raises(GuardAssetDivergence) as raised:
        manager.freeze_evaluation_snapshot(
            destination=tmp_path / "run/snapshots/snapshot",
        )

    assert raised.value.evidence.origin is GuardAssetDivergenceOrigin.PROTECTED_CANDIDATE_SURFACE
    assert raised.value.evidence.actor is IncidentActor.UNKNOWN


def test_task_entry_snapshot_rejects_fifo_without_guessing_the_actor(
    tmp_path: Path,
) -> None:
    manager = _workspace_manager(tmp_path)
    source = manager.candidate_source
    os.mkfifo(source / "unsafe.fifo")

    with pytest.raises(GuardAssetDivergence) as raised:
        manager.freeze_evaluation_snapshot(
            destination=tmp_path / "run/snapshots/snapshot",
        )

    assert raised.value.evidence.origin is GuardAssetDivergenceOrigin.PROTECTED_CANDIDATE_SURFACE
    assert raised.value.evidence.actor is IncidentActor.UNKNOWN


def test_attempt_snapshot_rejects_symlink_as_candidate_surface_divergence(
    tmp_path: Path,
) -> None:
    manager = _workspace_manager(tmp_path)
    source = manager.candidate_source
    (source / "target.py").write_text("VALUE = 1\n", encoding="utf-8")
    (source / "link.py").symlink_to("target.py")

    with pytest.raises(GuardAssetDivergence) as raised:
        manager.freeze_evaluation_snapshot(
            destination=tmp_path / "run/snapshots/snapshot",
        )

    assert raised.value.evidence.origin is GuardAssetDivergenceOrigin.PROTECTED_CANDIDATE_SURFACE
    assert raised.value.evidence.actor is IncidentActor.UNKNOWN


def test_frozen_snapshot_clears_owner_group_and_other_write_permissions(
    tmp_path: Path,
) -> None:
    manager = _workspace_manager(tmp_path)
    source = manager.candidate_source
    writable_directory = source / "package"
    writable_directory.mkdir()
    writable_file = writable_directory / "module.py"
    writable_file.write_text("VALUE = 1\n", encoding="utf-8")
    writable_directory.chmod(0o777)
    writable_file.chmod(0o666)

    snapshot = manager.freeze_evaluation_snapshot(
        destination=tmp_path / "run/snapshots/snapshot",
    )

    for path in (snapshot, snapshot / "package", snapshot / "package/module.py"):
        assert stat.S_IMODE(path.stat().st_mode) & 0o222 == 0
