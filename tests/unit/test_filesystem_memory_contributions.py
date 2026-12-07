from __future__ import annotations

import base64
import errno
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
    recover_workspace_manager_for_cleanup,
)
from agent_memory_lab.memory.setup_journal import AppliedMemorySetupJournal
from agent_memory_lab.memory.setup_manager import MemorySetupManager, MemorySetupTransactionFailed
from agent_memory_lab.memory.state_store import RunMemoryStateStore
from agent_memory_lab.models.benchmark import (
    CodeStatePolicy,
    CodingTask,
    RepositoryScenario,
)
from agent_memory_lab.models.evaluation import EvaluationInvocationPlan
from agent_memory_lab.models.memory import (
    DeterministicFile,
    DeterministicFileInitializer,
    MemoryAuditPolicy,
    MemoryCleanupAttribution,
    MemoryCleanupErrnoClass,
    MemoryCleanupFailureKind,
    MemoryCleanupFailureObservation,
    MemoryCleanupFailureOperation,
    MemoryCleanupFailurePoint,
    MemoryCleanupStatus,
    MemoryMountTarget,
    MemorySetupPlan,
    MemorySetupStatus,
    MemoryStateMount,
    MemoryStatePathPolicy,
    MemoryStateScope,
    WorkspaceOverlay,
)
from agent_memory_lab.workspace import WorkspaceManager, WorkspaceProtocolDivergence


def _repository_scenario(tmp_path: Path, *, coding_task_id: str) -> RepositoryScenario:
    scenario_root = tmp_path / "scenario-sources" / coding_task_id
    repository_source = scenario_root / "public/repository"
    repository_source.mkdir(parents=True, exist_ok=True)
    return RepositoryScenario(
        schema_version=1,
        scenario_id=f"scenario-{coding_task_id}",
        version="1",
        source_revision="0123456789abcdef",
        bundle_root=scenario_root,
        repository_source_path=PurePosixPath("public/repository"),
        code_state_policy=CodeStatePolicy.RESET,
        coding_tasks=(
            CodingTask(
                coding_task_id=coding_task_id,
                position=1,
                specification_path=PurePosixPath("public/coding_tasks/task.md"),
                specification="Synthetic task.\n",
            ),
        ),
        authoritative_guards=(),
        evaluation_invocation_plan=EvaluationInvocationPlan((), frozenset()),
    )


def _context(
    tmp_path: Path,
    *,
    coding_task_id: str = "task-1",
    memory_state_store: RunMemoryStateStore | None = None,
    state_scopes: tuple[MemoryStateScope, ...] = (),
    scenario: RepositoryScenario | None = None,
) -> FilesystemContributionContext:
    scenario = scenario or _repository_scenario(
        tmp_path,
        coding_task_id=coding_task_id,
    )
    workspace_manager = WorkspaceManager(
        scenario=scenario,
        work_root=tmp_path / "workspace-runs" / coding_task_id,
    )
    workspace_manager.materialize_coding_task(task_position=1)
    task_surface_root = tmp_path / coding_task_id / "harness-task-surfaces"
    task_surface_root.parent.mkdir(parents=True)
    return FilesystemContributionContext(
        benchmark_run_id="run-1",
        coding_task_id=coding_task_id,
        workspace_manager=workspace_manager,
        task_surface_root=task_surface_root,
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


def _two_file_overlay_plan() -> MemorySetupPlan:
    return MemorySetupPlan(
        mechanism_id="seeded-readonly",
        coding_task_id="task-1",
        contributions=(
            WorkspaceOverlay(
                contribution_id="public-seed",
                owner="seeded-readonly@v1",
                files=(
                    DeterministicFile(
                        PurePosixPath(".agent-memory/public/index.md"),
                        b"# Public seed\n",
                    ),
                    DeterministicFile(
                        PurePosixPath(".agent-memory/public/policy.md"),
                        b"# Policy\n",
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
    mount_target: MemoryMountTarget = MemoryMountTarget.WORKSPACE,
) -> MemorySetupPlan:
    mount_path = (
        PurePosixPath(".memory/repo")
        if mount_target is MemoryMountTarget.WORKSPACE
        else PurePosixPath("memory/repo")
    )
    return MemorySetupPlan(
        mechanism_id="synthetic-state",
        coding_task_id=coding_task_id,
        contributions=(
            MemoryStateMount(
                contribution_id="repo-memory-mount",
                owner="synthetic-state@v1",
                state_scope_id=scope.scope_id,
                mount_path=mount_path,
                initializer=DeterministicFileInitializer(
                    files=(
                        DeterministicFile(
                            relative_path=PurePosixPath("index.md"),
                            content=initial_content,
                        ),
                    )
                ),
                mount_target=mount_target,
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
    manager = create_filesystem_memory_setup_manager()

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


def test_recovered_applied_overlay_reconciles_from_exact_wal_shape(
    tmp_path: Path,
) -> None:
    scenario = _repository_scenario(tmp_path, coding_task_id="task-1")
    context = _context(tmp_path, scenario=scenario)
    journal_path = tmp_path / "setup.jsonl"
    setup_manager = MemorySetupManager((WorkspaceOverlayApplier(),))
    setup_manager.materialize(
        _overlay_plan(),
        journal_path=journal_path,
        apply_context=context,
        setup_phase_evidence_id="task-1:setup",
    )
    mount_point = context.candidate_source / ".agent-memory/public/index.md"
    recovered_setup = AppliedMemorySetupJournal.recover_setup_record(journal_path)
    recovered_workspace = recover_workspace_manager_for_cleanup(
        scenario=scenario,
        work_root=tmp_path / "workspace-runs/task-1",
        task_position=1,
        setup_record=recovered_setup,
    )
    recovered_context = FilesystemContributionContext(
        benchmark_run_id="run-1",
        coding_task_id="task-1",
        workspace_manager=recovered_workspace,
        task_surface_root=tmp_path / "task-1/harness-task-surfaces",
        memory_state_store=RunMemoryStateStore(
            tmp_path / "memory-state",
            benchmark_run_id="run-1",
        ),
        state_scopes=(),
    )

    cleanup = setup_manager.reconcile(
        recovered_setup,
        removal_context=recovered_context,
        cleanup_phase_evidence_id="task-1:recovered-cleanup",
    )

    assert cleanup.status is MemoryCleanupStatus.CLEANED
    assert cleanup.removed_contribution_ids == ("public-seed",)
    assert not mount_point.exists()
    assert recovered_workspace.unresolved_task_surface_ids == ()


def test_recovered_overlay_reconciles_an_exact_logical_replacement(
    tmp_path: Path,
) -> None:
    scenario = _repository_scenario(tmp_path, coding_task_id="task-1")
    context = _context(tmp_path, scenario=scenario)
    journal_path = tmp_path / "setup.jsonl"
    setup_manager = MemorySetupManager((WorkspaceOverlayApplier(),))
    setup_manager.materialize(
        _overlay_plan(),
        journal_path=journal_path,
        apply_context=context,
        setup_phase_evidence_id="task-1:setup",
    )
    mount_point = context.candidate_source / ".agent-memory/public/index.md"
    original_inode = mount_point.stat().st_ino
    replacement = mount_point.with_name("replacement")
    replacement.write_bytes(b"")
    replacement.chmod(0o444)
    os.replace(replacement, mount_point)
    assert mount_point.stat().st_ino != original_inode

    recovered_setup = AppliedMemorySetupJournal.recover_setup_record(journal_path)
    recovered_workspace = recover_workspace_manager_for_cleanup(
        scenario=scenario,
        work_root=tmp_path / "workspace-runs/task-1",
        task_position=1,
        setup_record=recovered_setup,
    )
    recovered_context = FilesystemContributionContext(
        benchmark_run_id="run-1",
        coding_task_id="task-1",
        workspace_manager=recovered_workspace,
        task_surface_root=tmp_path / "task-1/harness-task-surfaces",
        memory_state_store=RunMemoryStateStore(
            tmp_path / "memory-state",
            benchmark_run_id="run-1",
        ),
        state_scopes=(),
    )

    cleanup = setup_manager.reconcile(
        recovered_setup,
        removal_context=recovered_context,
        cleanup_phase_evidence_id="task-1:recovered-cleanup",
    )

    assert cleanup.status is MemoryCleanupStatus.CLEANED
    assert not mount_point.exists()


def test_recovered_overlay_rejects_replacement_after_recovery_attachment(
    tmp_path: Path,
) -> None:
    scenario = _repository_scenario(tmp_path, coding_task_id="task-1")
    context = _context(tmp_path, scenario=scenario)
    journal_path = tmp_path / "setup.jsonl"
    setup_manager = MemorySetupManager((WorkspaceOverlayApplier(),))
    setup_manager.materialize(
        _overlay_plan(),
        journal_path=journal_path,
        apply_context=context,
        setup_phase_evidence_id="task-1:setup",
    )
    mount_point = context.candidate_source / ".agent-memory/public/index.md"
    recovered_setup = AppliedMemorySetupJournal.recover_setup_record(journal_path)
    recovered_workspace = recover_workspace_manager_for_cleanup(
        scenario=scenario,
        work_root=tmp_path / "workspace-runs/task-1",
        task_position=1,
        setup_record=recovered_setup,
    )
    recovered_context = FilesystemContributionContext(
        benchmark_run_id="run-1",
        coding_task_id="task-1",
        workspace_manager=recovered_workspace,
        task_surface_root=tmp_path / "task-1/harness-task-surfaces",
        memory_state_store=RunMemoryStateStore(
            tmp_path / "memory-state",
            benchmark_run_id="run-1",
        ),
        state_scopes=(),
    )

    replacement = mount_point.with_name("replacement")
    replacement.write_bytes(b"")
    replacement.chmod(0o444)
    os.replace(replacement, mount_point)
    cleanup = setup_manager.reconcile(
        recovered_setup,
        removal_context=recovered_context,
        cleanup_phase_evidence_id="task-1:recovered-cleanup",
    )

    assert cleanup.status is MemoryCleanupStatus.CLEANUP_FAILED
    assert cleanup.attribution is MemoryCleanupAttribution.PROTOCOL_DIVERGENCE
    assert cleanup.failure_observations == (
        MemoryCleanupFailureObservation(
            point=MemoryCleanupFailurePoint.WORKSPACE_ASSETS,
            kind=MemoryCleanupFailureKind.CONTRIBUTION_REFUSED,
            attribution=MemoryCleanupAttribution.PROTOCOL_DIVERGENCE,
            occurrence_count=1,
        ),
    )
    assert mount_point.exists()


def test_recovered_applied_overlay_rejects_a_readonly_permission_downgrade(
    tmp_path: Path,
) -> None:
    scenario = _repository_scenario(tmp_path, coding_task_id="task-1")
    context = _context(tmp_path, scenario=scenario)
    setup_manager = MemorySetupManager((WorkspaceOverlayApplier(),))
    setup = setup_manager.materialize(
        _overlay_plan(),
        journal_path=tmp_path / "setup.jsonl",
        apply_context=context,
        setup_phase_evidence_id="task-1:setup",
    )
    assert setup.setup_status is MemorySetupStatus.COMPLETE
    assert setup.entries[0].applied_sequence_number is not None
    mount_point = context.candidate_source / ".agent-memory/public/index.md"
    mount_point.chmod(0o400)
    recovered_setup = AppliedMemorySetupJournal.recover_setup_record(tmp_path / "setup.jsonl")

    with pytest.raises(
        WorkspaceProtocolDivergence,
        match="recovered workspace overlay shape changed",
    ):
        recover_workspace_manager_for_cleanup(
            scenario=scenario,
            work_root=tmp_path / "workspace-runs/task-1",
            task_position=1,
            setup_record=recovered_setup,
        )

    assert mount_point.exists()


@pytest.mark.parametrize("replacement_kind", ["symlink", "readonly_directory"])
def test_recovered_applied_overlay_classifies_a_changed_target_type_as_protocol_divergence(
    tmp_path: Path,
    replacement_kind: str,
) -> None:
    scenario = _repository_scenario(tmp_path, coding_task_id="task-1")
    context = _context(tmp_path, scenario=scenario)
    setup_manager = MemorySetupManager((WorkspaceOverlayApplier(),))
    setup_manager.materialize(
        _overlay_plan(),
        journal_path=tmp_path / "setup.jsonl",
        apply_context=context,
        setup_phase_evidence_id="task-1:setup",
    )
    mount_point = context.candidate_source / ".agent-memory/public/index.md"
    mount_point.unlink()
    if replacement_kind == "symlink":
        outside = tmp_path / "outside-placeholder"
        outside.write_bytes(b"")
        mount_point.symlink_to(outside)
    else:
        mount_point.mkdir()
        mount_point.chmod(0o444)
    recovered_setup = AppliedMemorySetupJournal.recover_setup_record(tmp_path / "setup.jsonl")

    try:
        with pytest.raises(
            WorkspaceProtocolDivergence,
            match="recovered workspace overlay shape changed",
        ):
            recover_workspace_manager_for_cleanup(
                scenario=scenario,
                work_root=tmp_path / "workspace-runs/task-1",
                task_position=1,
                setup_record=recovered_setup,
            )
    finally:
        if replacement_kind == "readonly_directory":
            mount_point.chmod(0o755)


def test_recovered_prepared_overlay_is_rolled_back_before_an_agent_can_start(
    tmp_path: Path,
) -> None:
    scenario = _repository_scenario(tmp_path, coding_task_id="task-1")
    context = _context(tmp_path, scenario=scenario)
    plan = _overlay_plan()
    applier = WorkspaceOverlayApplier()
    journal_path = tmp_path / "prepared-overlay.jsonl"
    journal = AppliedMemorySetupJournal(journal_path, plan)
    prepared = applier.prepare(plan.contributions[0], context)
    journal.prepare(prepared)
    applier.apply(prepared, context)
    mount_point = context.candidate_source / ".agent-memory/public/index.md"
    recovered_setup = AppliedMemorySetupJournal.recover_setup_record(
        journal_path,
        interrupted_phase_evidence_id="task-1:interrupted-setup",
    )
    recovered_workspace = recover_workspace_manager_for_cleanup(
        scenario=scenario,
        work_root=tmp_path / "workspace-runs/task-1",
        task_position=1,
        setup_record=recovered_setup,
    )
    recovered_context = FilesystemContributionContext(
        benchmark_run_id="run-1",
        coding_task_id="task-1",
        workspace_manager=recovered_workspace,
        task_surface_root=tmp_path / "task-1/harness-task-surfaces",
        memory_state_store=RunMemoryStateStore(
            tmp_path / "memory-state",
            benchmark_run_id="run-1",
        ),
        state_scopes=(),
    )

    cleanup = MemorySetupManager((applier,)).rollback(
        recovered_setup,
        removal_context=recovered_context,
        cleanup_phase_evidence_id="task-1:recovered-cleanup",
    )

    assert cleanup.status is MemoryCleanupStatus.ROLLED_BACK
    assert cleanup.removed_contribution_ids == ("public-seed",)
    assert not mount_point.exists()
    assert recovered_workspace.unresolved_task_surface_ids == ()


def test_recovered_prepared_overlay_removes_a_pre_fchmod_crash_placeholder(
    tmp_path: Path,
) -> None:
    scenario = _repository_scenario(tmp_path, coding_task_id="task-1")
    context = _context(tmp_path, scenario=scenario)
    plan = _overlay_plan()
    applier = WorkspaceOverlayApplier()
    journal_path = tmp_path / "prepared-overlay.jsonl"
    journal = AppliedMemorySetupJournal(journal_path, plan)
    prepared = applier.prepare(plan.contributions[0], context)
    journal.prepare(prepared)
    mount_point = context.candidate_source / ".agent-memory/public/index.md"
    mount_point.parent.mkdir(parents=True)
    mount_point.touch(mode=0o400)
    mount_point.chmod(0o400)
    recovered_setup = AppliedMemorySetupJournal.recover_setup_record(
        journal_path,
        interrupted_phase_evidence_id="task-1:interrupted-setup",
    )

    recovered_workspace = recover_workspace_manager_for_cleanup(
        scenario=scenario,
        work_root=tmp_path / "workspace-runs/task-1",
        task_position=1,
        setup_record=recovered_setup,
    )
    recovered_context = FilesystemContributionContext(
        benchmark_run_id="run-1",
        coding_task_id="task-1",
        workspace_manager=recovered_workspace,
        task_surface_root=tmp_path / "task-1/harness-task-surfaces",
        memory_state_store=RunMemoryStateStore(
            tmp_path / "memory-state",
            benchmark_run_id="run-1",
        ),
        state_scopes=(),
    )
    cleanup = MemorySetupManager((applier,)).rollback(
        recovered_setup,
        removal_context=recovered_context,
        cleanup_phase_evidence_id="task-1:recovered-cleanup",
    )

    assert cleanup.status is MemoryCleanupStatus.ROLLED_BACK
    assert not mount_point.exists()
    assert recovered_workspace.unresolved_task_surface_ids == ()


def test_recovered_prepared_overlay_removes_an_unreadable_crash_placeholder(
    tmp_path: Path,
) -> None:
    scenario = _repository_scenario(tmp_path, coding_task_id="task-1")
    context = _context(tmp_path, scenario=scenario)
    plan = _overlay_plan()
    applier = WorkspaceOverlayApplier()
    journal_path = tmp_path / "prepared-overlay.jsonl"
    journal = AppliedMemorySetupJournal(journal_path, plan)
    prepared = applier.prepare(plan.contributions[0], context)
    journal.prepare(prepared)
    mount_point = context.candidate_source / ".agent-memory/public/index.md"
    mount_point.parent.mkdir(parents=True)
    mount_point.touch(mode=0o000)
    mount_point.chmod(0o000)
    recovered_setup = AppliedMemorySetupJournal.recover_setup_record(
        journal_path,
        interrupted_phase_evidence_id="task-1:interrupted-setup",
    )

    recovered_workspace = recover_workspace_manager_for_cleanup(
        scenario=scenario,
        work_root=tmp_path / "workspace-runs/task-1",
        task_position=1,
        setup_record=recovered_setup,
    )
    recovered_context = FilesystemContributionContext(
        benchmark_run_id="run-1",
        coding_task_id="task-1",
        workspace_manager=recovered_workspace,
        task_surface_root=tmp_path / "task-1/harness-task-surfaces",
        memory_state_store=RunMemoryStateStore(
            tmp_path / "memory-state",
            benchmark_run_id="run-1",
        ),
        state_scopes=(),
    )
    cleanup = MemorySetupManager((applier,)).rollback(
        recovered_setup,
        removal_context=recovered_context,
        cleanup_phase_evidence_id="task-1:recovered-cleanup",
    )

    assert cleanup.status is MemoryCleanupStatus.ROLLED_BACK
    assert not mount_point.exists()
    assert recovered_workspace.unresolved_task_surface_ids == ()


def test_recovered_prepared_overlay_removes_a_partial_staging_write(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scenario = _repository_scenario(tmp_path, coding_task_id="task-1")
    context = _context(tmp_path, scenario=scenario)
    plan = _overlay_plan()
    applier = WorkspaceOverlayApplier()
    journal_path = tmp_path / "prepared-overlay.jsonl"
    journal = AppliedMemorySetupJournal(journal_path, plan)
    prepared = applier.prepare(plan.contributions[0], context)
    journal.prepare(prepared)
    real_write = os.write
    write_calls = 0

    def fail_after_one_byte(descriptor: int, content: bytes | memoryview) -> int:
        nonlocal write_calls
        write_calls += 1
        if write_calls == 1:
            return real_write(descriptor, bytes(content[:1]))
        raise OSError("staging write interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(os, "write", fail_after_one_byte)
        with pytest.raises(OSError, match="staging write interrupted"):
            applier.apply(prepared, context)

    recovered_setup = AppliedMemorySetupJournal.recover_setup_record(
        journal_path,
        interrupted_phase_evidence_id="task-1:interrupted-setup",
    )
    recovered_workspace = recover_workspace_manager_for_cleanup(
        scenario=scenario,
        work_root=tmp_path / "workspace-runs/task-1",
        task_position=1,
        setup_record=recovered_setup,
    )
    recovered_context = FilesystemContributionContext(
        benchmark_run_id="run-1",
        coding_task_id="task-1",
        workspace_manager=recovered_workspace,
        task_surface_root=tmp_path / "task-1/harness-task-surfaces",
        memory_state_store=RunMemoryStateStore(
            tmp_path / "memory-state",
            benchmark_run_id="run-1",
        ),
        state_scopes=(),
    )
    cleanup = MemorySetupManager((applier,)).rollback(
        recovered_setup,
        removal_context=recovered_context,
        cleanup_phase_evidence_id="task-1:recovered-cleanup",
    )

    assert cleanup.status is MemoryCleanupStatus.ROLLED_BACK
    assert not recovered_context.task_surface_root.exists()
    assert recovered_workspace.unresolved_task_surface_ids == ()


def test_recovered_applied_overlay_refuses_one_missing_reserved_placeholder(
    tmp_path: Path,
) -> None:
    scenario = _repository_scenario(tmp_path, coding_task_id="task-1")
    context = _context(tmp_path, scenario=scenario)
    manager = create_filesystem_memory_setup_manager()
    journal_path = tmp_path / "applied-two-file-overlay.jsonl"
    setup = manager.materialize(
        _two_file_overlay_plan(),
        journal_path=journal_path,
        apply_context=context,
        setup_phase_evidence_id="task-1:setup",
    )
    bindings = {
        binding.workspace_relative_target: binding
        for binding in context.resolved_workspace_bindings
    }
    missing_target = PurePosixPath(".agent-memory/public/policy.md")
    context.candidate_source.joinpath(*missing_target.parts).unlink()
    recovered_setup = AppliedMemorySetupJournal.recover_setup_record(journal_path)
    recovered_workspace = recover_workspace_manager_for_cleanup(
        scenario=scenario,
        work_root=tmp_path / "workspace-runs/task-1",
        task_position=1,
        setup_record=recovered_setup,
    )
    recovered_context = FilesystemContributionContext(
        benchmark_run_id="run-1",
        coding_task_id="task-1",
        workspace_manager=recovered_workspace,
        task_surface_root=tmp_path / "task-1/harness-task-surfaces",
        memory_state_store=RunMemoryStateStore(
            tmp_path / "memory-state",
            benchmark_run_id="run-1",
        ),
        state_scopes=(),
    )

    cleanup = manager.reconcile(
        setup,
        removal_context=recovered_context,
        cleanup_phase_evidence_id="task-1:recovered-cleanup",
    )

    assert cleanup.status is MemoryCleanupStatus.CLEANUP_FAILED
    assert cleanup.attribution is MemoryCleanupAttribution.PROTOCOL_DIVERGENCE
    retained_target = PurePosixPath(".agent-memory/public/index.md")
    assert recovered_context.candidate_source.joinpath(*retained_target.parts).exists()
    assert all(binding.source_path.exists() for binding in bindings.values())


def test_applied_overlay_refuses_one_missing_staging_file_before_mutation(
    tmp_path: Path,
) -> None:
    context = _context(tmp_path)
    manager = create_filesystem_memory_setup_manager()
    setup = manager.materialize(
        _two_file_overlay_plan(),
        journal_path=tmp_path / "missing-overlay-staging.jsonl",
        apply_context=context,
        setup_phase_evidence_id="task-1:setup",
    )
    bindings = {
        binding.workspace_relative_target: binding
        for binding in context.resolved_workspace_bindings
    }
    missing_target = PurePosixPath(".agent-memory/public/policy.md")
    bindings[missing_target].source_path.unlink()

    cleanup = manager.reconcile(
        setup,
        removal_context=context,
        cleanup_phase_evidence_id="task-1:cleanup",
    )

    assert cleanup.status is MemoryCleanupStatus.CLEANUP_FAILED
    assert cleanup.attribution is MemoryCleanupAttribution.PROTOCOL_DIVERGENCE
    assert all(context.candidate_source.joinpath(*target.parts).exists() for target in bindings)
    retained_target = PurePosixPath(".agent-memory/public/index.md")
    assert bindings[retained_target].source_path.exists()


def test_workspace_overlay_refuses_to_remove_tampered_content(tmp_path: Path) -> None:
    context = _context(tmp_path)
    manager = create_filesystem_memory_setup_manager()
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


def test_workspace_overlay_cleanup_rejects_an_unowned_staging_orphan(
    tmp_path: Path,
) -> None:
    context = _context(tmp_path)
    orphan = context.task_surface_root / "workspace-overlays/orphan/junk"
    orphan.parent.mkdir(parents=True)
    orphan.write_bytes(b"unowned\n")
    manager = create_filesystem_memory_setup_manager()
    setup = manager.materialize(
        _overlay_plan(),
        journal_path=tmp_path / "setup.jsonl",
        apply_context=context,
        setup_phase_evidence_id="task-1:setup",
    )

    cleanup = manager.reconcile(
        setup,
        removal_context=context,
        cleanup_phase_evidence_id="task-1:cleanup",
    )

    assert cleanup.status is MemoryCleanupStatus.CLEANUP_FAILED
    assert cleanup.attribution is MemoryCleanupAttribution.PROTOCOL_DIVERGENCE
    assert orphan.read_bytes() == b"unowned\n"


def test_workspace_overlay_cleanup_allows_only_declared_sibling_roots(
    tmp_path: Path,
) -> None:
    context = _context(tmp_path)
    plan = MemorySetupPlan(
        mechanism_id="two-overlays",
        coding_task_id="task-1",
        contributions=(
            WorkspaceOverlay(
                contribution_id="first-overlay",
                owner="two-overlays@v1",
                files=(DeterministicFile(PurePosixPath(".memory/first.md"), b"first\n"),),
            ),
            WorkspaceOverlay(
                contribution_id="second-overlay",
                owner="two-overlays@v1",
                files=(DeterministicFile(PurePosixPath(".memory/second.md"), b"second\n"),),
            ),
        ),
        state_scopes=(),
        required_agent_capabilities=frozenset(),
        audit_policy=MemoryAuditPolicy.DECLARED_STATE_ONLY,
    )
    manager = create_filesystem_memory_setup_manager()
    setup = manager.materialize(
        plan,
        journal_path=tmp_path / "setup.jsonl",
        apply_context=context,
        setup_phase_evidence_id="task-1:setup",
    )

    cleanup = manager.reconcile(
        setup,
        removal_context=context,
        cleanup_phase_evidence_id="task-1:cleanup",
    )

    assert cleanup.status is MemoryCleanupStatus.CLEANED
    assert cleanup.removed_contribution_ids == ("second-overlay", "first-overlay")
    assert not context.task_surface_root.exists()


@pytest.mark.parametrize("setup_kind", ["state-only", "empty"])
def test_filesystem_cleanup_boundary_rejects_an_orphan_without_an_overlay(
    tmp_path: Path,
    setup_kind: str,
) -> None:
    scope = _state_scope()
    state_scopes = (scope,) if setup_kind == "state-only" else ()
    context = _context(tmp_path, state_scopes=state_scopes)
    orphan = context.task_surface_root / "workspace-overlays/orphan/junk"
    orphan.parent.mkdir(parents=True)
    orphan.write_bytes(b"unowned\n")
    plan = (
        _mount_plan(
            coding_task_id="task-1",
            scope=scope,
            initial_content=b"initial\n",
        )
        if setup_kind == "state-only"
        else MemorySetupPlan(
            mechanism_id="empty",
            coding_task_id="task-1",
            contributions=(),
            state_scopes=(),
            required_agent_capabilities=frozenset(),
            audit_policy=MemoryAuditPolicy.DECLARED_STATE_ONLY,
        )
    )
    manager = create_filesystem_memory_setup_manager()
    setup = manager.materialize(
        plan,
        journal_path=tmp_path / "setup.jsonl",
        apply_context=context,
        setup_phase_evidence_id="task-1:setup",
    )

    cleanup = manager.reconcile(
        setup,
        removal_context=context,
        cleanup_phase_evidence_id="task-1:cleanup",
    )

    assert cleanup.status is MemoryCleanupStatus.CLEANUP_FAILED
    assert cleanup.attribution is MemoryCleanupAttribution.PROTOCOL_DIVERGENCE
    assert cleanup.failure_observations == (
        MemoryCleanupFailureObservation(
            point=MemoryCleanupFailurePoint.BOUNDARY,
            kind=MemoryCleanupFailureKind.BOUNDARY_REFUSED,
            attribution=MemoryCleanupAttribution.PROTOCOL_DIVERGENCE,
            occurrence_count=1,
        ),
    )
    assert "cleanup boundary" in (cleanup.reason or "")
    assert orphan.read_bytes() == b"unowned\n"


def test_filesystem_cleanup_boundary_rejects_an_empty_leftover_surface_root(
    tmp_path: Path,
) -> None:
    context = _context(tmp_path)
    context.task_surface_root.mkdir()
    plan = MemorySetupPlan(
        mechanism_id="empty",
        coding_task_id="task-1",
        contributions=(),
        state_scopes=(),
        required_agent_capabilities=frozenset(),
        audit_policy=MemoryAuditPolicy.DECLARED_STATE_ONLY,
    )
    manager = create_filesystem_memory_setup_manager()
    setup = manager.materialize(
        plan,
        journal_path=tmp_path / "setup.jsonl",
        apply_context=context,
        setup_phase_evidence_id="task-1:setup",
    )

    cleanup = manager.reconcile(
        setup,
        removal_context=context,
        cleanup_phase_evidence_id="task-1:cleanup",
    )

    assert cleanup.status is MemoryCleanupStatus.CLEANUP_FAILED
    assert cleanup.attribution is MemoryCleanupAttribution.PROTOCOL_DIVERGENCE
    assert "task surface root remained" in (cleanup.reason or "")


def test_workspace_overlay_cleanup_attributes_writable_placeholder_as_protocol(
    tmp_path: Path,
) -> None:
    context = _context(tmp_path)
    manager = MemorySetupManager((WorkspaceOverlayApplier(),))
    setup = manager.materialize(
        _overlay_plan(),
        journal_path=tmp_path / "setup.jsonl",
        apply_context=context,
        setup_phase_evidence_id="task-1:setup",
    )
    mount_point = context.candidate_source / ".agent-memory/public/index.md"
    mount_point.chmod(0o644)

    cleanup = manager.reconcile(
        setup,
        removal_context=context,
        cleanup_phase_evidence_id="task-1:cleanup",
    )

    assert cleanup.status is MemoryCleanupStatus.CLEANUP_FAILED
    assert cleanup.attribution is MemoryCleanupAttribution.PROTOCOL_DIVERGENCE
    assert mount_point.exists()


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
    assert first_binding.relative_target == PurePosixPath(".memory/repo")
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


def test_memory_state_binding_carries_enforced_path_policy_and_package_seal(
    tmp_path: Path,
) -> None:
    path_policy = MemoryStatePathPolicy(
        writable_files=(PurePosixPath("index.md"),),
        package_managed_readonly_paths=(PurePosixPath("_toolkit"),),
    )
    scope = MemoryStateScope(
        scope_id="repo-memory",
        relative_path=PurePosixPath("repo-memory"),
        writable=True,
        path_policy=path_policy,
    )
    plan = MemorySetupPlan(
        mechanism_id="synthetic-state",
        coding_task_id="task-1",
        contributions=(
            MemoryStateMount(
                contribution_id="repo-memory-mount",
                owner="synthetic-state@v1",
                state_scope_id=scope.scope_id,
                mount_path=PurePosixPath(".memory/repo"),
                initializer=DeterministicFileInitializer(
                    files=(
                        DeterministicFile(PurePosixPath("index.md"), b"index\n"),
                        DeterministicFile(
                            PurePosixPath("_toolkit/system.md"),
                            b"managed\n",
                        ),
                    )
                ),
            ),
        ),
        state_scopes=(scope,),
        required_agent_capabilities=frozenset(),
        audit_policy=MemoryAuditPolicy.DECLARED_STATE_ONLY,
    )
    context = _context(tmp_path, state_scopes=(scope,))

    MemorySetupManager((MemoryStateMountApplier(),)).materialize(
        plan,
        journal_path=tmp_path / "setup.jsonl",
        apply_context=context,
        setup_phase_evidence_id="task-1:setup",
    )

    (binding,) = context.resolved_mount_bindings
    assert binding.path_policy == path_policy
    assert tuple(seal.relative_path for seal in binding.package_managed_seals) == (
        PurePosixPath("_toolkit"),
    )


def test_agent_home_state_mount_resolves_without_mutating_candidate_workspace(
    tmp_path: Path,
) -> None:
    scope = _state_scope()
    context = _context(tmp_path, state_scopes=(scope,))
    manager = MemorySetupManager((MemoryStateMountApplier(),))

    setup = manager.materialize(
        _mount_plan(
            coding_task_id="task-1",
            scope=scope,
            initial_content=b"home state\n",
            mount_target=MemoryMountTarget.AGENT_HOME,
        ),
        journal_path=tmp_path / "home-setup.jsonl",
        apply_context=context,
        setup_phase_evidence_id="task-1:setup",
    )

    (binding,) = context.resolved_mount_bindings
    assert binding.mount_target is MemoryMountTarget.AGENT_HOME
    assert binding.relative_target == PurePosixPath("memory/repo")
    assert not (context.candidate_source / "memory").exists()
    assert (binding.source_root / "index.md").read_bytes() == b"home state\n"
    (observation_surface,) = context.observation_surfaces
    assert observation_surface.path.is_relative_to(context.task_surface_root)
    evidence_content = observation_surface.path.read_text(encoding="utf-8")
    assert str(binding.source_root) not in evidence_content
    assert str(Path.home()) not in evidence_content

    cleanup = manager.reconcile(
        setup,
        removal_context=context,
        cleanup_phase_evidence_id="task-1:cleanup",
    )
    assert cleanup.status is MemoryCleanupStatus.CLEANED
    assert context.resolved_mount_bindings == ()
    assert not observation_surface.path.exists()


def test_applied_agent_home_state_mount_cleanup_fails_when_binding_evidence_is_missing(
    tmp_path: Path,
) -> None:
    scope = _state_scope()
    context = _context(tmp_path, state_scopes=(scope,))
    manager = MemorySetupManager((MemoryStateMountApplier(),))
    setup = manager.materialize(
        _mount_plan(
            coding_task_id="task-1",
            scope=scope,
            initial_content=b"home state\n",
            mount_target=MemoryMountTarget.AGENT_HOME,
        ),
        journal_path=tmp_path / "home-setup.jsonl",
        apply_context=context,
        setup_phase_evidence_id="task-1:setup",
    )
    (observation_surface,) = context.observation_surfaces
    evidence_root = observation_surface.path.parent
    observation_surface.path.unlink()

    cleanup = manager.reconcile(
        setup,
        removal_context=context,
        cleanup_phase_evidence_id="task-1:cleanup",
    )

    assert cleanup.status is MemoryCleanupStatus.CLEANUP_FAILED
    assert cleanup.attribution is MemoryCleanupAttribution.PROTOCOL_DIVERGENCE
    assert context.resolved_mount_bindings
    assert evidence_root.is_dir()


def test_unapplied_agent_home_state_mount_cleanup_allows_absent_binding_evidence(
    tmp_path: Path,
) -> None:
    scope = _state_scope()
    context = _context(tmp_path, state_scopes=(scope,))
    plan = _mount_plan(
        coding_task_id="task-1",
        scope=scope,
        initial_content=b"home state\n",
        mount_target=MemoryMountTarget.AGENT_HOME,
    )
    applier = MemoryStateMountApplier()
    journal = AppliedMemorySetupJournal(tmp_path / "prepared-home-mount.jsonl", plan)
    prepared = applier.prepare(plan.contributions[0], context)
    journal.prepare(prepared)
    recovered_setup = AppliedMemorySetupJournal.recover_setup_record(
        journal.path,
        interrupted_phase_evidence_id="task-1:interrupted-setup",
    )

    cleanup = MemorySetupManager((applier,)).rollback(
        recovered_setup,
        removal_context=context,
        cleanup_phase_evidence_id="task-1:cleanup",
    )

    assert cleanup.status is MemoryCleanupStatus.ROLLED_BACK
    assert context.resolved_mount_bindings == ()
    assert not context.task_surface_root.exists()


def test_recovered_applied_state_mount_reconciles_exact_view_and_preserves_state(
    tmp_path: Path,
) -> None:
    scenario = _repository_scenario(tmp_path, coding_task_id="task-1")
    scope = _state_scope()
    state_store = RunMemoryStateStore(
        tmp_path / "memory-state",
        benchmark_run_id="run-1",
    )
    context = _context(
        tmp_path,
        scenario=scenario,
        memory_state_store=state_store,
        state_scopes=(scope,),
    )
    journal_path = tmp_path / "mount-setup.jsonl"
    setup_manager = MemorySetupManager((MemoryStateMountApplier(),))
    setup_manager.materialize(
        _mount_plan(coding_task_id="task-1", scope=scope, initial_content=b"starter\n"),
        journal_path=journal_path,
        apply_context=context,
        setup_phase_evidence_id="task-1:setup",
    )
    mount_point = context.candidate_source / ".memory/repo"
    recovered_setup = AppliedMemorySetupJournal.recover_setup_record(journal_path)
    recovered_workspace = recover_workspace_manager_for_cleanup(
        scenario=scenario,
        work_root=tmp_path / "workspace-runs/task-1",
        task_position=1,
        setup_record=recovered_setup,
    )
    recovered_context = FilesystemContributionContext(
        benchmark_run_id="run-1",
        coding_task_id="task-1",
        workspace_manager=recovered_workspace,
        task_surface_root=tmp_path / "task-1/harness-task-surfaces",
        memory_state_store=state_store,
        state_scopes=(scope,),
    )

    cleanup = setup_manager.reconcile(
        recovered_setup,
        removal_context=recovered_context,
        cleanup_phase_evidence_id="task-1:recovered-cleanup",
    )

    assert cleanup.status is MemoryCleanupStatus.CLEANED
    assert not mount_point.exists()
    state_view = state_store.build_view((scope,))
    assert state_view.scopes[0].content_sha256
    assert (state_store.root / "repo-memory/index.md").read_bytes() == b"starter\n"


def test_recovered_top_level_state_mount_restores_candidate_root_for_cleanup(
    tmp_path: Path,
) -> None:
    scenario = _repository_scenario(tmp_path, coding_task_id="task-1")
    scope = _state_scope()
    state_store = RunMemoryStateStore(
        tmp_path / "memory-state",
        benchmark_run_id="run-1",
    )
    context = _context(
        tmp_path,
        scenario=scenario,
        memory_state_store=state_store,
        state_scopes=(scope,),
    )
    plan = MemorySetupPlan(
        mechanism_id="synthetic-state",
        coding_task_id="task-1",
        contributions=(
            MemoryStateMount(
                contribution_id="repo-memory-mount",
                owner="synthetic-state@v1",
                state_scope_id=scope.scope_id,
                mount_path=PurePosixPath(".learnings"),
                initializer=DeterministicFileInitializer(
                    files=(
                        DeterministicFile(
                            relative_path=PurePosixPath("index.md"),
                            content=b"starter\n",
                        ),
                    )
                ),
            ),
        ),
        state_scopes=(scope,),
        required_agent_capabilities=frozenset(),
        audit_policy=MemoryAuditPolicy.DECLARED_STATE_ONLY,
    )
    journal_path = tmp_path / "top-level-mount-setup.jsonl"
    setup_manager = MemorySetupManager((MemoryStateMountApplier(),))
    setup_manager.materialize(
        plan,
        journal_path=journal_path,
        apply_context=context,
        setup_phase_evidence_id="task-1:setup",
    )
    candidate_root = context.candidate_source
    original_root_mode = stat.S_IMODE(candidate_root.stat().st_mode)
    readonly_root_mode = original_root_mode & ~0o222
    candidate_root.chmod(readonly_root_mode)

    try:
        recovered_setup = AppliedMemorySetupJournal.recover_setup_record(journal_path)
        recovered_workspace = recover_workspace_manager_for_cleanup(
            scenario=scenario,
            work_root=tmp_path / "workspace-runs/task-1",
            task_position=1,
            setup_record=recovered_setup,
        )
        recovered_context = FilesystemContributionContext(
            benchmark_run_id="run-1",
            coding_task_id="task-1",
            workspace_manager=recovered_workspace,
            task_surface_root=tmp_path / "task-1/harness-task-surfaces",
            memory_state_store=state_store,
            state_scopes=(scope,),
        )

        cleanup = setup_manager.reconcile(
            recovered_setup,
            removal_context=recovered_context,
            cleanup_phase_evidence_id="task-1:recovered-cleanup",
        )

        assert cleanup.status is MemoryCleanupStatus.CLEANED
        assert not (candidate_root / ".learnings").exists()
        assert stat.S_IMODE(candidate_root.stat().st_mode) == readonly_root_mode
    finally:
        candidate_root.chmod(original_root_mode)


def test_legacy_v1_state_mount_wal_replays_and_reconciles_through_public_recovery_seam(
    tmp_path: Path,
) -> None:
    scenario = _repository_scenario(tmp_path, coding_task_id="task-1")
    scope = _state_scope()
    state_store = RunMemoryStateStore(
        tmp_path / "memory-state",
        benchmark_run_id="run-1",
    )
    context = _context(
        tmp_path,
        scenario=scenario,
        memory_state_store=state_store,
        state_scopes=(scope,),
    )
    journal_path = tmp_path / "legacy-v1-mount-setup.jsonl"
    setup_manager = MemorySetupManager((MemoryStateMountApplier(),))
    setup_manager.materialize(
        _mount_plan(coding_task_id="task-1", scope=scope, initial_content=b"starter\n"),
        journal_path=journal_path,
        apply_context=context,
        setup_phase_evidence_id="task-1:setup",
    )

    events = [json.loads(line) for line in journal_path.read_text(encoding="utf-8").splitlines()]
    prepared_event = next(
        event for event in events if event["event_type"] == "ContributionPrepared"
    )
    descriptor = prepared_event["payload"]["cleanup_descriptor"]
    manifest = json.loads(base64.urlsafe_b64decode(descriptor["resource_id"]))
    manifest.pop("mount_target")
    manifest["version"] = 1
    descriptor["resource_id"] = base64.urlsafe_b64encode(
        json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).decode("ascii")
    journal_path.write_text(
        "".join(
            json.dumps(event, sort_keys=True, separators=(",", ":")) + "\n" for event in events
        ),
        encoding="utf-8",
    )

    recovered_setup = AppliedMemorySetupJournal.recover_setup_record(journal_path)
    recovered_workspace = recover_workspace_manager_for_cleanup(
        scenario=scenario,
        work_root=tmp_path / "workspace-runs/task-1",
        task_position=1,
        setup_record=recovered_setup,
    )
    recovered_context = FilesystemContributionContext(
        benchmark_run_id="run-1",
        coding_task_id="task-1",
        workspace_manager=recovered_workspace,
        task_surface_root=tmp_path / "task-1/harness-task-surfaces",
        memory_state_store=state_store,
        state_scopes=(scope,),
    )

    cleanup = setup_manager.reconcile(
        recovered_setup,
        removal_context=recovered_context,
        cleanup_phase_evidence_id="task-1:recovered-cleanup",
    )

    assert cleanup.status is MemoryCleanupStatus.CLEANED
    assert not (recovered_context.candidate_source / ".memory/repo").exists()
    assert (state_store.root / "repo-memory/index.md").read_bytes() == b"starter\n"


def test_recovered_prepared_state_mount_rolls_back_only_the_task_view(
    tmp_path: Path,
) -> None:
    scenario = _repository_scenario(tmp_path, coding_task_id="task-1")
    scope = _state_scope()
    state_store = RunMemoryStateStore(
        tmp_path / "memory-state",
        benchmark_run_id="run-1",
    )
    context = _context(
        tmp_path,
        scenario=scenario,
        memory_state_store=state_store,
        state_scopes=(scope,),
    )
    plan = _mount_plan(
        coding_task_id="task-1",
        scope=scope,
        initial_content=b"starter\n",
    )
    applier = MemoryStateMountApplier()
    journal_path = tmp_path / "prepared-mount.jsonl"
    journal = AppliedMemorySetupJournal(journal_path, plan)
    prepared = applier.prepare(plan.contributions[0], context)
    journal.prepare(prepared)
    applier.apply(prepared, context)
    mount_point = context.candidate_source / ".memory/repo"
    recovered_setup = AppliedMemorySetupJournal.recover_setup_record(
        journal_path,
        interrupted_phase_evidence_id="task-1:interrupted-setup",
    )
    recovered_workspace = recover_workspace_manager_for_cleanup(
        scenario=scenario,
        work_root=tmp_path / "workspace-runs/task-1",
        task_position=1,
        setup_record=recovered_setup,
    )
    recovered_context = FilesystemContributionContext(
        benchmark_run_id="run-1",
        coding_task_id="task-1",
        workspace_manager=recovered_workspace,
        task_surface_root=tmp_path / "task-1/harness-task-surfaces",
        memory_state_store=state_store,
        state_scopes=(scope,),
    )

    cleanup = MemorySetupManager((applier,)).rollback(
        recovered_setup,
        removal_context=recovered_context,
        cleanup_phase_evidence_id="task-1:recovered-cleanup",
    )

    assert cleanup.status is MemoryCleanupStatus.ROLLED_BACK
    assert not mount_point.exists()
    assert (state_store.root / "repo-memory/index.md").read_bytes() == b"starter\n"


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


def test_memory_state_mount_cleanup_projects_remove_operation_and_errno_class(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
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
    original_rmdir = Path.rmdir

    def fail_exact_mount_point(path: Path) -> None:
        if path == mount_point:
            raise OSError(errno.EBUSY, "private filesystem detail")
        original_rmdir(path)

    monkeypatch.setattr(Path, "rmdir", fail_exact_mount_point)

    cleanup = manager.reconcile(
        setup,
        removal_context=context,
        cleanup_phase_evidence_id="task-1:cleanup",
    )

    assert cleanup.status is MemoryCleanupStatus.CLEANUP_FAILED
    assert cleanup.failure_observations == (
        MemoryCleanupFailureObservation(
            point=MemoryCleanupFailurePoint.DURABLE_STATE,
            kind=MemoryCleanupFailureKind.CONTRIBUTION_EXCEPTION,
            attribution=MemoryCleanupAttribution.HARNESS,
            operation=MemoryCleanupFailureOperation.MOUNT_POINT_REMOVE,
            errno_class=MemoryCleanupErrnoClass.RESOURCE_BUSY,
        ),
    )
    assert "private" not in repr(cleanup.failure_observations)


def test_filesystem_context_and_factory_enforce_disjoint_sources_and_readonly_scope(
    tmp_path: Path,
) -> None:
    store = RunMemoryStateStore(tmp_path / "memory-state", benchmark_run_id="run-1")
    base_context = _context(tmp_path, memory_state_store=store)
    with pytest.raises(FilesystemContributionError, match="disjoint"):
        FilesystemContributionContext(
            benchmark_run_id="run-1",
            coding_task_id="task-1",
            workspace_manager=base_context.workspace_manager,
            task_surface_root=base_context.candidate_source / "surfaces",
            memory_state_store=store,
            state_scopes=(),
        )

    scope = _state_scope(writable=False)
    context = FilesystemContributionContext(
        benchmark_run_id="run-1",
        coding_task_id="task-1",
        workspace_manager=base_context.workspace_manager,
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
