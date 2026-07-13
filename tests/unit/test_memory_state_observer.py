from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from agent_memory_lab.memory.state_observer import MemorySurfaceObserver
from agent_memory_lab.models.memory import (
    MemoryIntegrationPoint,
    MemoryStateScopeView,
    MemoryStateView,
)
from agent_memory_lab.models.memory_observation import (
    HarnessOwnedMemorySurface,
    MemorySurfaceKind,
)


def state_view(content_sha256: str | None) -> MemoryStateView:
    return MemoryStateView(
        scopes=(
            MemoryStateScopeView(
                scope_id="mechanism-state",
                content_sha256=content_sha256,
            ),
        )
    )


def test_observer_records_regular_file_and_absent_surface(tmp_path: Path) -> None:
    installed = tmp_path / "workspace" / "memory.md"
    installed.parent.mkdir()
    installed.write_bytes(b"remember this")
    missing = tmp_path / "workspace" / "removed.md"
    observer = MemorySurfaceObserver()

    snapshot = observer.capture(
        (
            HarnessOwnedMemorySurface(
                contribution_id="installed",
                integration_point=MemoryIntegrationPoint.WORKSPACE_ASSETS,
                path=installed,
            ),
            HarnessOwnedMemorySurface(
                contribution_id="removed",
                integration_point=MemoryIntegrationPoint.WORKSPACE_ASSETS,
                path=missing,
            ),
        ),
        memory_state_view=MemoryStateView(scopes=()),
    )

    assert snapshot.surfaces[0].present is True
    assert snapshot.surfaces[0].kind is MemorySurfaceKind.REGULAR_FILE
    assert snapshot.surfaces[0].content_sha256 == hashlib.sha256(b"remember this").hexdigest()
    assert snapshot.surfaces[1].present is False
    assert snapshot.surfaces[1].kind is MemorySurfaceKind.ABSENT
    assert snapshot.surfaces[1].content_sha256 is None


def test_tree_hash_does_not_follow_symlink_targets(tmp_path: Path) -> None:
    outside = tmp_path / "outside.txt"
    outside.write_text("first secret", encoding="utf-8")
    tree = tmp_path / "tree"
    tree.mkdir()
    (tree / "public.txt").write_text("public", encoding="utf-8")
    (tree / "external-link").symlink_to(outside)
    target = HarnessOwnedMemorySurface(
        contribution_id="tree",
        integration_point=MemoryIntegrationPoint.WORKSPACE_ASSETS,
        path=tree,
    )
    observer = MemorySurfaceObserver()

    before = observer.capture((target,), memory_state_view=MemoryStateView(scopes=()))
    outside.write_text("second secret", encoding="utf-8")
    after_external_change = observer.capture(
        (target,), memory_state_view=MemoryStateView(scopes=())
    )

    assert before.surfaces[0].kind is MemorySurfaceKind.DIRECTORY_TREE
    assert after_external_change.surfaces[0].content_sha256 == before.surfaces[0].content_sha256
    assert observer.diff(before, after_external_change).changed_contribution_ids == ()


def test_diff_separates_durable_state_change_from_task_surface_removal(
    tmp_path: Path,
) -> None:
    task_surface = tmp_path / "workspace" / "seed.md"
    task_surface.parent.mkdir()
    task_surface.write_text("seed", encoding="utf-8")
    target = HarnessOwnedMemorySurface(
        contribution_id="seed-overlay",
        integration_point=MemoryIntegrationPoint.WORKSPACE_ASSETS,
        path=task_surface,
    )
    observer = MemorySurfaceObserver()

    after_setup = observer.capture((target,), memory_state_view=state_view("1" * 64))
    after_finalization = observer.capture((target,), memory_state_view=state_view("2" * 64))
    task_surface.unlink()
    after_cleanup = observer.capture((target,), memory_state_view=state_view("2" * 64))

    task_work = observer.diff(after_setup, after_finalization)
    task_surface_removal = observer.diff(after_finalization, after_cleanup)

    assert task_work.changed_contribution_ids == ()
    assert task_work.changed_memory_state_scope_ids == ("mechanism-state",)
    assert task_surface_removal.changed_contribution_ids == ("seed-overlay",)
    assert task_surface_removal.changed_memory_state_scope_ids == ()
    assert after_setup.surfaces[0].present is True
    assert after_cleanup.surfaces[0].present is False


def test_snapshots_are_immutable_observations_not_live_filesystem_views(
    tmp_path: Path,
) -> None:
    surface = tmp_path / "surface.txt"
    surface.write_text("before", encoding="utf-8")
    target = HarnessOwnedMemorySurface(
        contribution_id="surface",
        integration_point=MemoryIntegrationPoint.WORKSPACE_ASSETS,
        path=surface,
    )
    observer = MemorySurfaceObserver()

    before = observer.capture((target,), memory_state_view=MemoryStateView(scopes=()))
    surface.write_text("after", encoding="utf-8")
    after = observer.capture((target,), memory_state_view=MemoryStateView(scopes=()))

    assert before.surfaces[0].content_sha256 == hashlib.sha256(b"before").hexdigest()
    assert after.surfaces[0].content_sha256 == hashlib.sha256(b"after").hexdigest()
    assert observer.diff(before, after).changed_contribution_ids == ("surface",)


def test_diff_requires_removed_surfaces_to_be_observed_as_absent(tmp_path: Path) -> None:
    surface = tmp_path / "surface.txt"
    surface.write_text("installed", encoding="utf-8")
    target = HarnessOwnedMemorySurface(
        contribution_id="surface",
        integration_point=MemoryIntegrationPoint.WORKSPACE_ASSETS,
        path=surface,
    )
    observer = MemorySurfaceObserver()
    before = observer.capture((target,), memory_state_view=MemoryStateView(scopes=()))
    omitted = observer.capture((), memory_state_view=MemoryStateView(scopes=()))

    with pytest.raises(ValueError, match="same contribution ids"):
        observer.diff(before, omitted)


def test_one_contribution_can_observe_staging_and_every_candidate_mount_point(
    tmp_path: Path,
) -> None:
    staging = tmp_path / "staging"
    staging.mkdir()
    mount_point = tmp_path / "candidate" / "memory.md"
    mount_point.parent.mkdir()
    mount_point.write_bytes(b"")
    surfaces = (
        HarnessOwnedMemorySurface(
            contribution_id="overlay",
            integration_point=MemoryIntegrationPoint.WORKSPACE_ASSETS,
            path=staging,
        ),
        HarnessOwnedMemorySurface(
            contribution_id="overlay",
            integration_point=MemoryIntegrationPoint.WORKSPACE_ASSETS,
            path=mount_point,
        ),
    )
    observer = MemorySurfaceObserver()
    installed = observer.capture(surfaces, memory_state_view=MemoryStateView(scopes=()))
    staging.rmdir()
    partially_removed = observer.capture(
        surfaces,
        memory_state_view=MemoryStateView(scopes=()),
    )

    assert [surface.present for surface in partially_removed.surfaces] == [False, True]
    assert observer.diff(installed, partially_removed).changed_contribution_ids == (
        "overlay",
    )


def test_observed_surface_requires_an_absolute_harness_path() -> None:
    with pytest.raises(ValueError, match="absolute harness-owned Path"):
        HarnessOwnedMemorySurface(
            contribution_id="surface",
            integration_point=MemoryIntegrationPoint.WORKSPACE_ASSETS,
            path=Path("relative/surface"),
        )
