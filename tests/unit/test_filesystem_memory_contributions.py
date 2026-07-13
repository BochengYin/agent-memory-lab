from __future__ import annotations

import json
import os
import stat
from pathlib import Path, PurePosixPath

import pytest

from agent_memory_lab.memory.filesystem_contributions import (
    FilesystemContributionContext,
    FilesystemContributionError,
    MemoryStateMountApplier,
    WorkspaceOverlayApplier,
    create_filesystem_memory_setup_manager,
)
from agent_memory_lab.memory.setup_manager import MemorySetupManager, MemorySetupTransactionFailed
from agent_memory_lab.memory.state_store import RunMemoryStateStore
from agent_memory_lab.models.memory import (
    DeterministicFile,
    DeterministicFileInitializer,
    MemoryAuditPolicy,
    MemoryCleanupAttribution,
    MemoryCleanupStatus,
    MemorySetupPlan,
    MemorySetupStatus,
    MemoryStateMount,
    MemoryStateScope,
    WorkspaceOverlay,
)


def _context(
    tmp_path: Path,
    *,
    coding_task_id: str = "task-1",
    memory_state_store: RunMemoryStateStore | None = None,
    state_scopes: tuple[MemoryStateScope, ...] = (),
) -> FilesystemContributionContext:
    candidate_source = tmp_path / coding_task_id / "candidate"
    candidate_source.mkdir(parents=True)
    return FilesystemContributionContext(
        benchmark_run_id="run-1",
        coding_task_id=coding_task_id,
        candidate_source=candidate_source,
        task_surface_root=tmp_path / coding_task_id / "harness-task-surfaces",
        memory_state_store=memory_state_store
        or RunMemoryStateStore(tmp_path / "memory-state", benchmark_run_id="run-1"),
        state_scopes=state_scopes,
    )


def _overlay_plan(*, coding_task_id: str = "task-1") -> MemorySetupPlan:
    return MemorySetupPlan(
        mechanism_id="seeded-readonly",
        coding_task_id=coding_task_id,
        contributions=(
            WorkspaceOverlay(
                contribution_id="public-seed",
                owner="seeded-readonly@v1",
                files=(
                    DeterministicFile(
                        relative_path=PurePosixPath(".agent-memory/public/index.md"),
                        content=b"# Public seed\n",
                    ),
                ),
            ),
        ),
        state_scopes=(),
        required_agent_capabilities=frozenset(),
        audit_policy=MemoryAuditPolicy.DECLARED_STATE_ONLY,
    )


def _state_scope(*, writable: bool = True) -> MemoryStateScope:
    return MemoryStateScope(
        scope_id="repo-memory",
        relative_path=PurePosixPath("repo-memory"),
        writable=writable,
    )


def _mount_plan(
    *,
    coding_task_id: str,
    scope: MemoryStateScope,
    initial_content: bytes,
) -> MemorySetupPlan:
    return MemorySetupPlan(
        mechanism_id="synthetic-state",
        coding_task_id=coding_task_id,
        contributions=(
            MemoryStateMount(
                contribution_id="repo-memory-mount",
                owner="synthetic-state@v1",
                state_scope_id=scope.scope_id,
                mount_path=PurePosixPath(".memory/repo"),
                initializer=DeterministicFileInitializer(
                    files=(
                        DeterministicFile(
                            relative_path=PurePosixPath("index.md"),
                            content=initial_content,
                        ),
                    )
                ),
            ),
        ),
        state_scopes=(scope,),
        required_agent_capabilities=frozenset(),
        audit_policy=MemoryAuditPolicy.DECLARED_STATE_ONLY,
    )


def test_workspace_overlay_is_journaled_before_install_and_reconciles_exact_owned_files(
    tmp_path: Path,
) -> None:
    context = _context(tmp_path)
    journal_path = tmp_path / "setup.jsonl"
    manager = MemorySetupManager((WorkspaceOverlayApplier(),))

    setup = manager.materialize(
        _overlay_plan(),
        journal_path=journal_path,
        apply_context=context,
        setup_phase_evidence_id="task-1:setup",
    )

    mount_point = context.candidate_source / ".agent-memory/public/index.md"
    (binding,) = context.resolved_workspace_bindings
    event_types = [
        json.loads(line)["event_type"]
        for line in journal_path.read_text(encoding="utf-8").splitlines()
    ]
    assert event_types == [
        "SetupJournalOpened",
        "ContributionPrepared",
        "ContributionApplied",
        "SetupJournalSealed",
    ]
    assert setup.setup_status is MemorySetupStatus.COMPLETE
    assert binding.source_path.read_bytes() == b"# Public seed\n"
    assert binding.workspace_relative_target == PurePosixPath(".agent-memory/public/index.md")
    assert binding.writable is False
    assert context.candidate_source not in binding.source_path.parents
    assert stat.S_IMODE(binding.source_path.stat().st_mode) == 0o444
    assert mount_point.read_bytes() == b""
    assert stat.S_IMODE(mount_point.stat().st_mode) == 0o444

    cleanup = manager.reconcile(
        setup,
        removal_context=context,
        cleanup_phase_evidence_id="task-1:cleanup",
    )

    assert cleanup.removed_contribution_ids == ("public-seed",)
    assert context.resolved_workspace_bindings == ()
    assert not binding.source_path.exists()
    assert not mount_point.exists()
    assert not (context.candidate_source / ".agent-memory").exists()


def test_workspace_overlay_refuses_to_remove_tampered_content(tmp_path: Path) -> None:
    context = _context(tmp_path)
    manager = MemorySetupManager((WorkspaceOverlayApplier(),))
    setup = manager.materialize(
        _overlay_plan(),
        journal_path=tmp_path / "setup.jsonl",
        apply_context=context,
        setup_phase_evidence_id="task-1:setup",
    )
    (binding,) = context.resolved_workspace_bindings
    binding.source_path.chmod(0o644)
    binding.source_path.write_bytes(b"candidate changed the seed\n")

    cleanup = manager.reconcile(
        setup,
        removal_context=context,
        cleanup_phase_evidence_id="task-1:cleanup",
    )

    assert cleanup.status is MemoryCleanupStatus.CLEANUP_FAILED
    assert cleanup.attribution is MemoryCleanupAttribution.PROTOCOL_DIVERGENCE
    assert binding.source_path.read_bytes() == b"candidate changed the seed\n"


def test_workspace_overlay_preserves_unrelated_files_in_an_owned_parent(tmp_path: Path) -> None:
    context = _context(tmp_path)
    manager = MemorySetupManager((WorkspaceOverlayApplier(),))
    setup = manager.materialize(
        _overlay_plan(),
        journal_path=tmp_path / "setup.jsonl",
        apply_context=context,
        setup_phase_evidence_id="task-1:setup",
    )
    unrelated = context.candidate_source / ".agent-memory/unrelated.txt"
    unrelated.write_text("candidate-owned\n", encoding="utf-8")

    cleanup = manager.reconcile(
        setup,
        removal_context=context,
        cleanup_phase_evidence_id="task-1:cleanup",
    )

    assert cleanup.status is MemoryCleanupStatus.CLEANED
    assert unrelated.read_text(encoding="utf-8") == "candidate-owned\n"
    assert not (context.candidate_source / ".agent-memory/public/index.md").exists()


def test_workspace_overlay_refuses_existing_paths_and_symbolic_link_parents(
    tmp_path: Path,
) -> None:
    collision_context = _context(tmp_path, coding_task_id="collision")
    collision = collision_context.candidate_source / ".agent-memory/public/index.md"
    collision.parent.mkdir(parents=True)
    collision.write_text("repository-owned\n", encoding="utf-8")
    manager = MemorySetupManager((WorkspaceOverlayApplier(),))

    with pytest.raises(MemorySetupTransactionFailed, match="refuses existing path"):
        manager.materialize(
            _overlay_plan(coding_task_id="collision"),
            journal_path=tmp_path / "collision.jsonl",
            apply_context=collision_context,
            setup_phase_evidence_id="collision:setup",
        )
    assert collision.read_text(encoding="utf-8") == "repository-owned\n"

    symlink_context = _context(tmp_path, coding_task_id="symlink")
    outside = tmp_path / "outside"
    outside.mkdir()
    os.symlink(outside, symlink_context.candidate_source / ".agent-memory")

    with pytest.raises(MemorySetupTransactionFailed, match="real directory"):
        manager.materialize(
            _overlay_plan(coding_task_id="symlink"),
            journal_path=tmp_path / "symlink.jsonl",
            apply_context=symlink_context,
            setup_phase_evidence_id="symlink:setup",
        )
    assert tuple(outside.iterdir()) == ()


def test_memory_state_mount_preserves_run_state_across_two_task_bindings(tmp_path: Path) -> None:
    store = RunMemoryStateStore(tmp_path / "memory-state", benchmark_run_id="run-1")
    scope = _state_scope()
    manager = MemorySetupManager((MemoryStateMountApplier(),))
    first_context = _context(
        tmp_path,
        coding_task_id="task-1",
        memory_state_store=store,
        state_scopes=(scope,),
    )

    first_setup = manager.materialize(
        _mount_plan(coding_task_id="task-1", scope=scope, initial_content=b"starter\n"),
        journal_path=tmp_path / "task-1-setup.jsonl",
        apply_context=first_context,
        setup_phase_evidence_id="task-1:setup",
    )

    (first_binding,) = first_context.resolved_mount_bindings
    first_mount_point = first_context.candidate_source / ".memory/repo"
    assert first_binding.workspace_relative_target == PurePosixPath(".memory/repo")
    assert first_binding.writable is True
    assert (first_binding.source_root / "index.md").read_bytes() == b"starter\n"
    assert first_context.candidate_source not in first_binding.source_root.parents
    assert first_mount_point.is_dir()
    assert tuple(first_mount_point.iterdir()) == ()

    (first_binding.source_root / "learned.md").write_bytes(b"captured in task 1\n")
    first_cleanup = manager.reconcile(
        first_setup,
        removal_context=first_context,
        cleanup_phase_evidence_id="task-1:cleanup",
    )
    assert first_cleanup.status is MemoryCleanupStatus.CLEANED
    assert first_context.resolved_mount_bindings == ()
    assert not first_mount_point.exists()
    assert (first_binding.source_root / "learned.md").read_bytes() == b"captured in task 1\n"

    second_context = _context(
        tmp_path,
        coding_task_id="task-2",
        memory_state_store=store,
        state_scopes=(scope,),
    )
    second_setup = manager.materialize(
        _mount_plan(
            coding_task_id="task-2",
            scope=scope,
            initial_content=b"must not overwrite task 1 state\n",
        ),
        journal_path=tmp_path / "task-2-setup.jsonl",
        apply_context=second_context,
        setup_phase_evidence_id="task-2:setup",
    )

    (second_binding,) = second_context.resolved_mount_bindings
    assert second_binding.source_root == first_binding.source_root
    assert (second_binding.source_root / "index.md").read_bytes() == b"starter\n"
    assert (second_binding.source_root / "learned.md").read_bytes() == b"captured in task 1\n"
    manager.reconcile(
        second_setup,
        removal_context=second_context,
        cleanup_phase_evidence_id="task-2:cleanup",
    )


def test_memory_state_mount_cleanup_refuses_a_nonempty_task_mount_point(tmp_path: Path) -> None:
    scope = _state_scope()
    context = _context(tmp_path, state_scopes=(scope,))
    manager = MemorySetupManager((MemoryStateMountApplier(),))
    setup = manager.materialize(
        _mount_plan(coding_task_id="task-1", scope=scope, initial_content=b"starter\n"),
        journal_path=tmp_path / "setup.jsonl",
        apply_context=context,
        setup_phase_evidence_id="task-1:setup",
    )
    mount_point = context.candidate_source / ".memory/repo"
    (mount_point / "unexpected").write_text("not a mount placeholder\n", encoding="utf-8")

    cleanup = manager.reconcile(
        setup,
        removal_context=context,
        cleanup_phase_evidence_id="task-1:cleanup",
    )

    assert cleanup.status is MemoryCleanupStatus.CLEANUP_FAILED
    assert cleanup.attribution is MemoryCleanupAttribution.PROTOCOL_DIVERGENCE
    assert context.resolved_mount_bindings
    assert (
        context.resolved_mount_bindings[0].source_root / "index.md"
    ).read_bytes() == b"starter\n"


def test_filesystem_context_and_factory_enforce_disjoint_sources_and_readonly_scope(
    tmp_path: Path,
) -> None:
    candidate_source = tmp_path / "candidate"
    candidate_source.mkdir()
    store = RunMemoryStateStore(tmp_path / "memory-state", benchmark_run_id="run-1")
    with pytest.raises(FilesystemContributionError, match="disjoint"):
        FilesystemContributionContext(
            benchmark_run_id="run-1",
            coding_task_id="task-1",
            candidate_source=candidate_source,
            task_surface_root=candidate_source / "surfaces",
            memory_state_store=store,
            state_scopes=(),
        )

    scope = _state_scope(writable=False)
    context = FilesystemContributionContext(
        benchmark_run_id="run-1",
        coding_task_id="task-1",
        candidate_source=candidate_source,
        task_surface_root=tmp_path / "task-surfaces",
        memory_state_store=store,
        state_scopes=(scope,),
    )
    setup = create_filesystem_memory_setup_manager().materialize(
        _mount_plan(coding_task_id="task-1", scope=scope, initial_content=b"readonly\n"),
        journal_path=tmp_path / "readonly-setup.jsonl",
        apply_context=context,
        setup_phase_evidence_id="task-1:setup",
    )

    assert setup.setup_status is MemorySetupStatus.COMPLETE
    assert context.resolved_mount_bindings[0].writable is False
