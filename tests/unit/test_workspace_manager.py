from __future__ import annotations

import errno
import hashlib
import os
import stat
import subprocess
from pathlib import Path, PurePosixPath

import pytest
import yaml

import agent_memory_lab.workspace.manager as workspace_manager_module
from agent_memory_lab.models.evaluation import (
    GuardAssetDivergence,
    GuardAssetDivergenceOrigin,
)
from agent_memory_lab.repository_scenario.validation import load_repository_scenario
from agent_memory_lab.workspace import (
    CodingTaskMaterializationError,
    WorkspaceControlPlaneError,
    WorkspaceManager,
    WorkspaceMutationError,
    WorkspaceOverlayBinding,
    WorkspaceOverlayPlan,
    WorkspacePreexistingFile,
    WorkspaceProtocolDivergence,
    WorkspaceStateMountPlan,
)


def _write_two_task_scenario(root: Path, *, code_state_policy: str) -> Path:
    repository = root / "public/repository"
    tasks = root / "public/coding_tasks"
    guards = root / "public/visible_guards"
    repository.mkdir(parents=True)
    tasks.mkdir(parents=True)
    guards.mkdir(parents=True)
    (repository / "product.py").write_text("VALUE = 1\n", encoding="utf-8")
    (tasks / "first.md").write_text("Complete task one.\n", encoding="utf-8")
    (tasks / "second.md").write_text("Complete task two.\n", encoding="utf-8")
    guard = guards / "test_product.py"
    guard.write_text("def test_product():\n    assert True\n", encoding="utf-8")
    manifest = {
        "schema_version": 1,
        "scenario_id": f"two-task-{code_state_policy}",
        "version": "1",
        "source_revision": "0123456789abcdef",
        "repository_source_path": "public/repository",
        "code_state_policy": code_state_policy,
        "coding_tasks": [
            {
                "coding_task_id": "first",
                "position": 1,
                "specification_path": "public/coding_tasks/first.md",
            },
            {
                "coding_task_id": "second",
                "position": 2,
                "specification_path": "public/coding_tasks/second.md",
            },
        ],
        "authoritative_guards": [
            {
                "guard_id": "visible-product",
                "visibility": "visible",
                "source_path": "public/visible_guards/test_product.py",
                "content_sha256": hashlib.sha256(guard.read_bytes()).hexdigest(),
                "evaluator_mount_path": "/authoritative/visible/test_product.py",
                "selector": "test_product.py::test_product",
                "role": "regression",
                "flaky_policy": "stable",
                "expected_phase": "all_snapshots",
            }
        ],
    }
    (root / "scenario.yaml").write_text(
        yaml.safe_dump(manifest, sort_keys=False),
        encoding="utf-8",
    )
    return root


def test_continue_materialization_seeds_the_next_task_from_the_previous_candidate(
    tmp_path: Path,
) -> None:
    scenario = load_repository_scenario(
        _write_two_task_scenario(tmp_path / "scenario", code_state_policy="continue")
    )
    manager = WorkspaceManager(scenario=scenario, work_root=tmp_path / "run")

    first = manager.materialize_coding_task(task_position=1)
    (first.candidate_source / "learned.py").write_text("LEARNED = True\n", encoding="utf-8")

    second = manager.materialize_coding_task(task_position=2)

    assert (second.candidate_source / "learned.py").read_text(encoding="utf-8") == (
        "LEARNED = True\n"
    )
    assert second.specification_file.read_text(encoding="utf-8") == "Complete task two.\n"


def test_continue_materialization_refuses_missing_harness_git_metadata(
    tmp_path: Path,
) -> None:
    scenario = load_repository_scenario(
        _write_two_task_scenario(tmp_path / "scenario", code_state_policy="continue")
    )
    manager = WorkspaceManager(scenario=scenario, work_root=tmp_path / "run")
    first = manager.materialize_coding_task(task_position=1)
    first.candidate_source.joinpath(".git").rename(tmp_path / "removed-git")

    with pytest.raises(WorkspaceProtocolDivergence, match="Git metadata is unavailable"):
        manager.materialize_coding_task(task_position=2)

    assert not (tmp_path / "run/coding-tasks/position-2/materialized-task").exists()


def test_materialization_creates_a_clean_git_baseline_without_host_config(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    synthetic_host_home = tmp_path / "synthetic-host-home"
    synthetic_host_home.mkdir()
    (synthetic_host_home / ".gitconfig").write_text(
        "[user]\n\tname = must-not-be-copied\n\temail = host-secret@example.invalid\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("HOME", str(synthetic_host_home))
    scenario = load_repository_scenario(
        _write_two_task_scenario(tmp_path / "scenario", code_state_policy="reset")
    )

    materialized = WorkspaceManager(
        scenario=scenario,
        work_root=tmp_path / "run",
    ).materialize_coding_task(task_position=1)

    assert (materialized.candidate_source / ".git").is_dir()
    environment = {
        "PATH": os.defpath,
        "HOME": str(tmp_path / "inspection-home"),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "LC_ALL": "C",
    }
    status = subprocess.run(
        ["git", "status", "--short"],
        cwd=materialized.candidate_source,
        env=environment,
        check=False,
        capture_output=True,
        text=True,
        timeout=10,
    )
    author = subprocess.run(
        ["git", "log", "-1", "--format=%an <%ae>"],
        cwd=materialized.candidate_source,
        env=environment,
        check=False,
        capture_output=True,
        text=True,
        timeout=10,
    )
    gc_auto = subprocess.run(
        ["git", "config", "--local", "--get", "gc.auto"],
        cwd=materialized.candidate_source,
        env=environment,
        check=False,
        capture_output=True,
        text=True,
        timeout=10,
    )
    maintenance_auto = subprocess.run(
        ["git", "config", "--local", "--get", "maintenance.auto"],
        cwd=materialized.candidate_source,
        env=environment,
        check=False,
        capture_output=True,
        text=True,
        timeout=10,
    )

    assert status.returncode == 0
    assert status.stdout == ""
    assert author.returncode == 0
    assert author.stdout.strip() == ("Agent Memory Lab <benchmark-agent@agent-memory-lab.invalid>")
    assert gc_auto.returncode == 0
    assert gc_auto.stdout.strip() == "0"
    assert maintenance_auto.returncode == 0
    assert maintenance_auto.stdout.strip() == "false"
    assert "must-not-be-copied" not in (materialized.candidate_source / ".git/config").read_text(
        encoding="utf-8"
    )


def test_reset_materialization_discards_the_previous_candidate_changes(tmp_path: Path) -> None:
    scenario = load_repository_scenario(
        _write_two_task_scenario(tmp_path / "scenario", code_state_policy="reset")
    )
    manager = WorkspaceManager(scenario=scenario, work_root=tmp_path / "run")
    first = manager.materialize_coding_task(task_position=1)
    (first.candidate_source / "task-one-only.py").write_text(
        "ONLY_FIRST = True\n",
        encoding="utf-8",
    )

    second = manager.materialize_coding_task(task_position=2)

    assert not (second.candidate_source / "task-one-only.py").exists()
    assert (second.candidate_source / "product.py").read_text(encoding="utf-8") == ("VALUE = 1\n")


def test_repository_bundle_internal_file_symlinks_become_regular_copies(tmp_path: Path) -> None:
    candidate = tmp_path / "candidate"
    (candidate / "assets").mkdir(parents=True)
    (candidate / "links").mkdir()
    (candidate / "assets/icon.png").write_bytes(b"image-bytes")
    (candidate / "links/icon.png").symlink_to("../assets/icon.png")

    workspace_manager_module._dereference_internal_repository_symlinks(candidate)

    copied = candidate / "links/icon.png"
    assert not copied.is_symlink()
    assert copied.is_file()
    assert copied.read_bytes() == b"image-bytes"


def test_repository_bundle_symlink_cannot_escape_the_candidate(tmp_path: Path) -> None:
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("host data\n", encoding="utf-8")
    (candidate / "escape.txt").symlink_to(outside)

    with pytest.raises(CodingTaskMaterializationError, match="stay inside"):
        workspace_manager_module._dereference_internal_repository_symlinks(candidate)

    assert (candidate / "escape.txt").is_symlink()


def test_reset_materialization_uses_each_tasks_hash_pinned_bundle_revision(
    tmp_path: Path,
) -> None:
    source = tmp_path / "bundle-source"
    source.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=source, check=True)
    subprocess.run(["git", "config", "user.name", "Scenario Builder"], cwd=source, check=True)
    subprocess.run(
        ["git", "config", "user.email", "builder@agent-memory-lab.invalid"],
        cwd=source,
        check=True,
    )
    (source / "product.py").write_text("VALUE = 11\n", encoding="utf-8")
    subprocess.run(["git", "add", "product.py"], cwd=source, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "first"], cwd=source, check=True)
    first_revision = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=source,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    (source / "product.py").write_text("VALUE = 22\n", encoding="utf-8")
    subprocess.run(["git", "commit", "-qam", "second"], cwd=source, check=True)
    second_revision = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=source,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()

    scenario_root = _write_two_task_scenario(
        tmp_path / "scenario",
        code_state_policy="reset",
    )
    bundle = scenario_root / "private/repository_bundles/repository.bundle"
    bundle.parent.mkdir(parents=True)
    subprocess.run(
        ["git", "bundle", "create", str(bundle), "--all"],
        cwd=source,
        check=True,
    )
    manifest_path = scenario_root / "scenario.yaml"
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    manifest["schema_version"] = 2
    bundle_hash = hashlib.sha256(bundle.read_bytes()).hexdigest()
    for task, revision in zip(
        manifest["coding_tasks"],
        (first_revision, second_revision),
        strict=True,
    ):
        task["repository_source"] = {
            "bundle_path": "private/repository_bundles/repository.bundle",
            "content_sha256": bundle_hash,
            "revision": revision,
            "upstream_revision": revision,
        }
    manifest_path.write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")

    manager = WorkspaceManager(
        scenario=load_repository_scenario(scenario_root),
        work_root=tmp_path / "run",
    )

    first = manager.materialize_coding_task(task_position=1)
    second = manager.materialize_coding_task(task_position=2)

    assert (first.candidate_source / "product.py").read_text(encoding="utf-8") == "VALUE = 11\n"
    assert (second.candidate_source / "product.py").read_text(encoding="utf-8") == "VALUE = 22\n"
    assert (
        subprocess.run(
            ["git", "status", "--short"],
            cwd=second.candidate_source,
            check=True,
            capture_output=True,
            text=True,
        ).stdout
        == ""
    )


def test_materialization_exposes_only_visible_guards_active_for_the_coding_task(
    tmp_path: Path,
) -> None:
    scenario_root = _write_two_task_scenario(tmp_path / "scenario", code_state_policy="reset")
    manifest_path = scenario_root / "scenario.yaml"
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    manifest["authoritative_guards"][0]["active_task_positions"] = [1]
    second_guard = dict(manifest["authoritative_guards"][0])
    second_guard.update(
        {
            "guard_id": "second-visible-product",
            "evaluator_mount_path": "/authoritative/visible/test_second_product.py",
            "active_task_positions": [2],
        }
    )
    manifest["authoritative_guards"].append(second_guard)
    manifest_path.write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")
    scenario = load_repository_scenario(scenario_root)
    manager = WorkspaceManager(scenario=scenario, work_root=tmp_path / "run")

    first = manager.materialize_coding_task(task_position=1)
    second = manager.materialize_coding_task(task_position=2)

    assert {path.parent.name for path in first.visible_guard_files} == {"visible-product"}
    assert {path.parent.name for path in second.visible_guard_files} == {"second-visible-product"}


def test_materialization_refuses_a_dangling_destination_symlink(tmp_path: Path) -> None:
    scenario = load_repository_scenario(
        _write_two_task_scenario(tmp_path / "scenario", code_state_policy="reset")
    )
    work_root = tmp_path / "run"
    destination = work_root / "coding-tasks/position-1/materialized-task"
    destination.parent.mkdir(parents=True)
    escaped_target = tmp_path / "outside/materialized-task"
    destination.symlink_to(escaped_target, target_is_directory=True)
    manager = WorkspaceManager(scenario=scenario, work_root=work_root)

    with pytest.raises(WorkspaceControlPlaneError, match="already exists"):
        manager.materialize_coding_task(task_position=1)

    assert destination.is_symlink()
    assert not escaped_target.exists()


def test_materialization_refuses_a_symlinked_internal_parent(tmp_path: Path) -> None:
    scenario = load_repository_scenario(
        _write_two_task_scenario(tmp_path / "scenario", code_state_policy="reset")
    )
    work_root = tmp_path / "run"
    escaped_parent = tmp_path / "outside"
    work_root.mkdir()
    escaped_parent.mkdir()
    (work_root / "coding-tasks").symlink_to(escaped_parent, target_is_directory=True)
    manager = WorkspaceManager(scenario=scenario, work_root=work_root)

    with pytest.raises(WorkspaceControlPlaneError, match="real directory"):
        manager.materialize_coding_task(task_position=1)

    assert not (escaped_parent / "position-1").exists()


def test_materialization_accepts_a_canonicalized_trusted_parent_alias(tmp_path: Path) -> None:
    scenario = load_repository_scenario(
        _write_two_task_scenario(tmp_path / "scenario", code_state_policy="reset")
    )
    real_parent = tmp_path / "real-work"
    alias = tmp_path / "trusted-alias"
    real_parent.mkdir()
    alias.symlink_to(real_parent, target_is_directory=True)
    manager = WorkspaceManager(scenario=scenario, work_root=alias / "run")

    materialized = manager.materialize_coding_task(task_position=1)

    assert materialized.candidate_source.is_dir()
    assert materialized.root.is_relative_to(real_parent.resolve())


def test_materialization_refuses_a_work_root_overlapping_the_scenario_bundle(
    tmp_path: Path,
) -> None:
    scenario = load_repository_scenario(
        _write_two_task_scenario(tmp_path / "scenario", code_state_policy="reset")
    )
    work_root = scenario.bundle_root / "run"
    manager = WorkspaceManager(scenario=scenario, work_root=work_root)

    with pytest.raises(WorkspaceControlPlaneError, match="disjoint"):
        manager.materialize_coding_task(task_position=1)

    assert not work_root.exists()


def test_workspace_overlay_install_and_remove_are_owned_by_the_manager(
    tmp_path: Path,
) -> None:
    scenario = load_repository_scenario(
        _write_two_task_scenario(tmp_path / "scenario", code_state_policy="reset")
    )
    manager = WorkspaceManager(scenario=scenario, work_root=tmp_path / "run")
    materialized = manager.materialize_coding_task(task_position=1)
    relative_path = PurePosixPath(".agent-memory/public/index.md")
    staged_source = tmp_path / "task-surfaces/index.md"
    staged_source.parent.mkdir()
    staged_source.write_bytes(b"# Public seed\n")
    staged_source.chmod(0o444)
    plan = manager.prepare_workspace_overlay(
        contribution_id="public-seed",
        target_paths=(relative_path,),
    )
    binding = WorkspaceOverlayBinding(
        contribution_id="public-seed",
        source_path=staged_source,
        workspace_relative_target=relative_path,
        content_sha256=hashlib.sha256(staged_source.read_bytes()).hexdigest(),
    )

    manager.install_workspace_overlay(plan, bindings=(binding,))

    mount_point = materialized.candidate_source / relative_path
    assert mount_point.read_bytes() == b""
    assert stat.S_IMODE(mount_point.stat().st_mode) == 0o444
    assert manager.resolved_workspace_bindings == (binding,)

    manager.remove_workspace_overlay(plan, was_applied=True)

    assert not mount_point.exists()
    assert not (materialized.candidate_source / ".agent-memory").exists()
    assert manager.resolved_workspace_bindings == ()


def test_overlay_binds_over_only_an_exact_preexisting_file_and_preserves_it(
    tmp_path: Path,
) -> None:
    scenario = load_repository_scenario(
        _write_two_task_scenario(tmp_path / "scenario", code_state_policy="reset")
    )
    manager = WorkspaceManager(scenario=scenario, work_root=tmp_path / "run")
    materialized = manager.materialize_coding_task(task_position=1)
    relative_path = PurePosixPath("product.py")
    target = materialized.candidate_source / relative_path
    original = target.read_bytes()
    target_mode = stat.S_IMODE(target.stat().st_mode)

    with pytest.raises(WorkspaceMutationError, match="content changed"):
        manager.prepare_workspace_overlay(
            contribution_id="wrong-prior-state",
            target_paths=(relative_path,),
            preexisting_files=(WorkspacePreexistingFile(relative_path, "0" * 64, target_mode),),
        )

    staged_source = tmp_path / "task-surfaces/product.py"
    staged_source.parent.mkdir()
    staged_source.write_bytes(b"VALUE = 2\n")
    staged_source.chmod(0o444)
    plan = manager.prepare_workspace_overlay(
        contribution_id="exact-prior-state",
        target_paths=(relative_path,),
        preexisting_files=(
            WorkspacePreexistingFile(
                relative_path,
                hashlib.sha256(original).hexdigest(),
                target_mode,
            ),
        ),
    )
    manager.install_workspace_overlay(
        plan,
        bindings=(
            WorkspaceOverlayBinding(
                contribution_id=plan.contribution_id,
                source_path=staged_source,
                workspace_relative_target=relative_path,
                content_sha256=hashlib.sha256(staged_source.read_bytes()).hexdigest(),
            ),
        ),
    )

    snapshot = manager.freeze_evaluation_snapshot(
        destination=tmp_path / "run/snapshots/preexisting-overlay",
    )
    assert target.read_bytes() == original
    assert (snapshot / relative_path).read_bytes() == b"VALUE = 2\n"

    manager.remove_workspace_overlay(plan, was_applied=True)

    assert target.read_bytes() == original
    assert stat.S_IMODE(target.stat().st_mode) == target_mode


def test_overlay_cleanup_owns_a_placeholder_when_parent_fsync_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scenario = load_repository_scenario(
        _write_two_task_scenario(tmp_path / "scenario", code_state_policy="reset")
    )
    manager = WorkspaceManager(scenario=scenario, work_root=tmp_path / "run")
    materialized = manager.materialize_coding_task(task_position=1)
    relative_path = PurePosixPath("overlay.txt")
    staged_source = tmp_path / "staging/overlay.txt"
    staged_source.parent.mkdir()
    staged_source.write_bytes(b"content\n")
    staged_source.chmod(0o444)
    plan = manager.prepare_workspace_overlay(
        contribution_id="overlay-fsync-failure",
        target_paths=(relative_path,),
    )
    binding = WorkspaceOverlayBinding(
        contribution_id=plan.contribution_id,
        source_path=staged_source,
        workspace_relative_target=relative_path,
        content_sha256=hashlib.sha256(staged_source.read_bytes()).hexdigest(),
    )

    with monkeypatch.context() as patch:
        patch.setattr(
            workspace_manager_module,
            "_fsync_directory",
            lambda _directory: (_ for _ in ()).throw(OSError("forced fsync failure")),
        )
        with pytest.raises(OSError, match="forced fsync failure"):
            manager.install_workspace_overlay(plan, bindings=(binding,))

    placeholder = materialized.candidate_source / relative_path
    assert placeholder.exists()
    assert manager.unresolved_task_surface_ids == (plan.contribution_id,)

    manager.remove_workspace_overlay(plan, was_applied=False)

    assert not placeholder.exists()
    assert manager.unresolved_task_surface_ids == ()


def test_overlay_cleanup_owns_a_placeholder_when_identity_capture_fails_under_restrictive_umask(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scenario = load_repository_scenario(
        _write_two_task_scenario(tmp_path / "scenario", code_state_policy="reset")
    )
    manager = WorkspaceManager(scenario=scenario, work_root=tmp_path / "run")
    materialized = manager.materialize_coding_task(task_position=1)
    relative_path = PurePosixPath("overlay.txt")
    staged_source = tmp_path / "staging/overlay.txt"
    staged_source.parent.mkdir()
    staged_source.write_bytes(b"content\n")
    staged_source.chmod(0o444)
    plan = manager.prepare_workspace_overlay(
        contribution_id="overlay-identity-failure",
        target_paths=(relative_path,),
    )
    binding = WorkspaceOverlayBinding(
        contribution_id=plan.contribution_id,
        source_path=staged_source,
        workspace_relative_target=relative_path,
        content_sha256=hashlib.sha256(staged_source.read_bytes()).hexdigest(),
    )

    previous_umask = os.umask(0o077)
    try:
        with monkeypatch.context() as patch:
            patch.setattr(
                workspace_manager_module,
                "_owned_path_identity",
                lambda _metadata: (_ for _ in ()).throw(OSError("identity unavailable")),
            )
            with pytest.raises(OSError, match="identity unavailable"):
                manager.install_workspace_overlay(plan, bindings=(binding,))
    finally:
        os.umask(previous_umask)

    placeholder = materialized.candidate_source / relative_path
    assert placeholder.exists()

    manager.remove_workspace_overlay(plan, was_applied=False)

    assert not placeholder.exists()
    assert manager.unresolved_task_surface_ids == ()


def test_overlay_cleanup_removes_a_provisional_mode_after_fchmod_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scenario = load_repository_scenario(
        _write_two_task_scenario(tmp_path / "scenario", code_state_policy="reset")
    )
    manager = WorkspaceManager(scenario=scenario, work_root=tmp_path / "run")
    materialized = manager.materialize_coding_task(task_position=1)
    relative_path = PurePosixPath("overlay.txt")
    staged_source = tmp_path / "staging/overlay.txt"
    staged_source.parent.mkdir()
    staged_source.write_bytes(b"content\n")
    staged_source.chmod(0o444)
    plan = manager.prepare_workspace_overlay(
        contribution_id="overlay-fchmod-failure",
        target_paths=(relative_path,),
    )
    binding = WorkspaceOverlayBinding(
        contribution_id=plan.contribution_id,
        source_path=staged_source,
        workspace_relative_target=relative_path,
        content_sha256=hashlib.sha256(staged_source.read_bytes()).hexdigest(),
    )

    previous_umask = os.umask(0o077)
    try:
        with monkeypatch.context() as patch:
            patch.setattr(
                workspace_manager_module.os,
                "fchmod",
                lambda _descriptor, _mode: (_ for _ in ()).throw(
                    OSError("mode normalization unavailable")
                ),
            )
            with pytest.raises(OSError, match="mode normalization unavailable"):
                manager.install_workspace_overlay(plan, bindings=(binding,))
    finally:
        os.umask(previous_umask)

    placeholder = materialized.candidate_source / relative_path
    assert stat.S_IMODE(placeholder.stat().st_mode) == 0o400

    manager.remove_workspace_overlay(plan, was_applied=False)

    assert not placeholder.exists()
    assert manager.unresolved_task_surface_ids == ()


def test_overlay_cleanup_removes_an_unreadable_placeholder_after_fchmod_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scenario = load_repository_scenario(
        _write_two_task_scenario(tmp_path / "scenario", code_state_policy="reset")
    )
    manager = WorkspaceManager(scenario=scenario, work_root=tmp_path / "run")
    materialized = manager.materialize_coding_task(task_position=1)
    relative_path = PurePosixPath("overlay.txt")
    staged_source = tmp_path / "staging/overlay.txt"
    staged_source.parent.mkdir()
    staged_source.write_bytes(b"content\n")
    staged_source.chmod(0o444)
    plan = manager.prepare_workspace_overlay(
        contribution_id="overlay-unreadable-fchmod-failure",
        target_paths=(relative_path,),
    )
    binding = WorkspaceOverlayBinding(
        contribution_id=plan.contribution_id,
        source_path=staged_source,
        workspace_relative_target=relative_path,
        content_sha256=hashlib.sha256(staged_source.read_bytes()).hexdigest(),
    )

    previous_umask = os.umask(0o777)
    try:
        with monkeypatch.context() as patch:
            patch.setattr(
                workspace_manager_module.os,
                "fchmod",
                lambda _descriptor, _mode: (_ for _ in ()).throw(
                    OSError("mode normalization unavailable")
                ),
            )
            with pytest.raises(OSError, match="mode normalization unavailable"):
                manager.install_workspace_overlay(plan, bindings=(binding,))
    finally:
        os.umask(previous_umask)

    placeholder = materialized.candidate_source / relative_path
    assert stat.S_IMODE(placeholder.stat().st_mode) == 0o000

    manager.remove_workspace_overlay(plan, was_applied=False)

    assert not placeholder.exists()
    assert manager.unresolved_task_surface_ids == ()


def test_overlay_cleanup_owns_a_created_parent_when_identity_capture_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scenario = load_repository_scenario(
        _write_two_task_scenario(tmp_path / "scenario", code_state_policy="reset")
    )
    manager = WorkspaceManager(scenario=scenario, work_root=tmp_path / "run")
    materialized = manager.materialize_coding_task(task_position=1)
    relative_path = PurePosixPath("nested/overlay.txt")
    staged_source = tmp_path / "staging/overlay.txt"
    staged_source.parent.mkdir()
    staged_source.write_bytes(b"content\n")
    staged_source.chmod(0o444)
    plan = manager.prepare_workspace_overlay(
        contribution_id="parent-identity-failure",
        target_paths=(relative_path,),
    )
    binding = WorkspaceOverlayBinding(
        contribution_id=plan.contribution_id,
        source_path=staged_source,
        workspace_relative_target=relative_path,
        content_sha256=hashlib.sha256(staged_source.read_bytes()).hexdigest(),
    )

    with monkeypatch.context() as patch:
        patch.setattr(
            workspace_manager_module,
            "_owned_path_identity",
            lambda _metadata: (_ for _ in ()).throw(OSError("identity unavailable")),
        )
        with pytest.raises(OSError, match="identity unavailable"):
            manager.install_workspace_overlay(plan, bindings=(binding,))

    created_parent = materialized.candidate_source / "nested"
    assert created_parent.is_dir()

    manager.remove_workspace_overlay(plan, was_applied=False)

    assert not created_parent.exists()
    assert manager.unresolved_task_surface_ids == ()


def test_memory_state_mount_placeholder_install_and_remove_are_owned_by_the_manager(
    tmp_path: Path,
) -> None:
    scenario = load_repository_scenario(
        _write_two_task_scenario(tmp_path / "scenario", code_state_policy="reset")
    )
    manager = WorkspaceManager(scenario=scenario, work_root=tmp_path / "run")
    materialized = manager.materialize_coding_task(task_position=1)
    relative_path = PurePosixPath(".memory/repo")
    plan = manager.prepare_memory_state_mount(
        contribution_id="repo-memory-mount",
        target_path=relative_path,
    )

    manager.install_memory_state_mount(plan)

    mount_point = materialized.candidate_source / relative_path
    assert mount_point.is_dir()
    assert tuple(mount_point.iterdir()) == ()

    manager.remove_memory_state_mount(plan, was_applied=True)

    assert not mount_point.exists()
    assert not (materialized.candidate_source / ".memory").exists()


def test_memory_state_mount_cleanup_recovers_owned_parent_write_permission(
    tmp_path: Path,
) -> None:
    scenario = load_repository_scenario(
        _write_two_task_scenario(tmp_path / "scenario", code_state_policy="reset")
    )
    manager = WorkspaceManager(scenario=scenario, work_root=tmp_path / "run")
    materialized = manager.materialize_coding_task(task_position=1)
    relative_path = PurePosixPath(".memory/repo")
    plan = manager.prepare_memory_state_mount(
        contribution_id="repo-memory-mount",
        target_path=relative_path,
    )
    manager.install_memory_state_mount(plan)
    mount_point = materialized.candidate_source / relative_path
    owned_parent = mount_point.parent
    original_parent_mode = stat.S_IMODE(owned_parent.stat().st_mode)
    owned_parent.chmod(original_parent_mode & ~0o222)

    try:
        manager.remove_memory_state_mount(plan, was_applied=True)
    finally:
        if owned_parent.exists():
            owned_parent.chmod(original_parent_mode)

    assert not mount_point.exists()
    assert not owned_parent.exists()


def test_memory_state_mount_cleanup_recovers_candidate_root_write_permission(
    tmp_path: Path,
) -> None:
    scenario = load_repository_scenario(
        _write_two_task_scenario(tmp_path / "scenario", code_state_policy="reset")
    )
    manager = WorkspaceManager(scenario=scenario, work_root=tmp_path / "run")
    materialized = manager.materialize_coding_task(task_position=1)
    relative_path = PurePosixPath(".learnings")
    plan = manager.prepare_memory_state_mount(
        contribution_id="top-level-state-mount",
        target_path=relative_path,
    )
    manager.install_memory_state_mount(plan)
    candidate_root = materialized.candidate_source
    original_root_mode = stat.S_IMODE(candidate_root.stat().st_mode)
    readonly_root_mode = original_root_mode & ~0o222
    candidate_root.chmod(readonly_root_mode)

    try:
        manager.remove_memory_state_mount(plan, was_applied=True)
        assert not (candidate_root / relative_path).exists()
        assert stat.S_IMODE(candidate_root.stat().st_mode) == readonly_root_mode
    finally:
        candidate_root.chmod(original_root_mode)


def test_memory_state_mount_cleanup_retries_transient_owned_parent_permission_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scenario = load_repository_scenario(
        _write_two_task_scenario(tmp_path / "scenario", code_state_policy="reset")
    )
    manager = WorkspaceManager(scenario=scenario, work_root=tmp_path / "run")
    materialized = manager.materialize_coding_task(task_position=1)
    relative_path = PurePosixPath(".learnings")
    plan = manager.prepare_memory_state_mount(
        contribution_id="top-level-state-mount",
        target_path=relative_path,
    )
    manager.install_memory_state_mount(plan)
    mount_point = materialized.candidate_source / relative_path
    original_rmdir = Path.rmdir
    attempts = 0

    def fail_once(path: Path) -> None:
        nonlocal attempts
        if path == mount_point:
            attempts += 1
            if attempts == 1:
                raise OSError(errno.EACCES, "transient detached bind permission")
        original_rmdir(path)

    monkeypatch.setattr(Path, "rmdir", fail_once)

    manager.remove_memory_state_mount(plan, was_applied=True)

    assert attempts == 2
    assert not mount_point.exists()
    assert manager.unresolved_task_surface_ids == ()


def test_memory_state_mount_cleanup_bounded_retry_spans_detach_release_window(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scenario = load_repository_scenario(
        _write_two_task_scenario(tmp_path / "scenario", code_state_policy="reset")
    )
    manager = WorkspaceManager(scenario=scenario, work_root=tmp_path / "run")
    materialized = manager.materialize_coding_task(task_position=1)
    relative_path = PurePosixPath(".learnings")
    plan = manager.prepare_memory_state_mount(
        contribution_id="top-level-state-mount",
        target_path=relative_path,
    )
    manager.install_memory_state_mount(plan)
    mount_point = materialized.candidate_source / relative_path
    original_rmdir = Path.rmdir
    attempts = 0
    waits: list[float] = []

    def fail_twice(path: Path) -> None:
        nonlocal attempts
        if path == mount_point:
            attempts += 1
            if attempts <= 2:
                raise OSError(errno.EACCES, "transient detached bind permission")
        original_rmdir(path)

    monkeypatch.setattr(Path, "rmdir", fail_twice)
    monkeypatch.setattr(workspace_manager_module.time, "sleep", waits.append)

    manager.remove_memory_state_mount(plan, was_applied=True)

    assert attempts == 3
    assert waits == [0.05, 0.1]
    assert not mount_point.exists()
    assert manager.unresolved_task_surface_ids == ()


def test_memory_state_mount_cleanup_retry_is_strictly_bounded(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scenario = load_repository_scenario(
        _write_two_task_scenario(tmp_path / "scenario", code_state_policy="reset")
    )
    manager = WorkspaceManager(scenario=scenario, work_root=tmp_path / "run")
    materialized = manager.materialize_coding_task(task_position=1)
    relative_path = PurePosixPath(".learnings")
    plan = manager.prepare_memory_state_mount(
        contribution_id="top-level-state-mount",
        target_path=relative_path,
    )
    manager.install_memory_state_mount(plan)
    mount_point = materialized.candidate_source / relative_path
    attempts = 0
    waits: list[float] = []

    def always_fail(path: Path) -> None:
        nonlocal attempts
        if path == mount_point:
            attempts += 1
            raise OSError(errno.EACCES, "persistent permission failure")
        Path.rmdir(path)

    monkeypatch.setattr(Path, "rmdir", always_fail)
    monkeypatch.setattr(workspace_manager_module.time, "sleep", waits.append)

    with pytest.raises(Exception) as raised:
        manager.remove_memory_state_mount(plan, was_applied=True)

    assert raised.value.operation.value == "mount_point_remove"
    assert attempts == 4
    assert waits == [0.05, 0.1, 0.2]


def test_memory_state_mount_cleanup_recovers_shared_owned_parent_write_permission(
    tmp_path: Path,
) -> None:
    scenario = load_repository_scenario(
        _write_two_task_scenario(tmp_path / "scenario", code_state_policy="reset")
    )
    manager = WorkspaceManager(scenario=scenario, work_root=tmp_path / "run")
    materialized = manager.materialize_coding_task(task_position=1)
    overlay_path = PurePosixPath(".memory/overlay.txt")
    staged_source = tmp_path / "staging/overlay.txt"
    staged_source.parent.mkdir()
    staged_source.write_bytes(b"content\n")
    staged_source.chmod(0o444)
    overlay_plan = manager.prepare_workspace_overlay(
        contribution_id="shared-parent-overlay",
        target_paths=(overlay_path,),
    )
    overlay_binding = WorkspaceOverlayBinding(
        contribution_id=overlay_plan.contribution_id,
        source_path=staged_source,
        workspace_relative_target=overlay_path,
        content_sha256=hashlib.sha256(staged_source.read_bytes()).hexdigest(),
    )
    manager.install_workspace_overlay(overlay_plan, bindings=(overlay_binding,))

    relative_path = PurePosixPath(".memory/repo")
    state_plan = manager.prepare_memory_state_mount(
        contribution_id="shared-parent-state-mount",
        target_path=relative_path,
    )
    assert state_plan.created_parent_paths == ()
    manager.install_memory_state_mount(state_plan)
    mount_point = materialized.candidate_source / relative_path
    shared_parent = mount_point.parent
    original_parent_mode = stat.S_IMODE(shared_parent.stat().st_mode)
    readonly_parent_mode = original_parent_mode & ~0o222
    shared_parent.chmod(readonly_parent_mode)

    try:
        manager.remove_memory_state_mount(state_plan, was_applied=True)
        assert not mount_point.exists()
        assert shared_parent.is_dir()
        assert stat.S_IMODE(shared_parent.stat().st_mode) == readonly_parent_mode
    finally:
        if shared_parent.exists():
            shared_parent.chmod(original_parent_mode)

    manager.remove_workspace_overlay(overlay_plan, was_applied=True)
    assert not shared_parent.exists()


def test_memory_state_mount_cleanup_does_not_chmod_a_preexisting_parent(
    tmp_path: Path,
) -> None:
    scenario = load_repository_scenario(
        _write_two_task_scenario(tmp_path / "scenario", code_state_policy="reset")
    )
    manager = WorkspaceManager(scenario=scenario, work_root=tmp_path / "run")
    materialized = manager.materialize_coding_task(task_position=1)
    preexisting_parent = materialized.candidate_source / ".memory"
    preexisting_parent.mkdir()
    relative_path = PurePosixPath(".memory/repo")
    plan = manager.prepare_memory_state_mount(
        contribution_id="repo-memory-mount",
        target_path=relative_path,
    )
    manager.install_memory_state_mount(plan)
    original_parent_mode = stat.S_IMODE(preexisting_parent.stat().st_mode)
    preexisting_parent.chmod(original_parent_mode & ~0o222)

    try:
        with pytest.raises(OSError, match="mount_point_remove"):
            manager.remove_memory_state_mount(plan, was_applied=True)
    finally:
        preexisting_parent.chmod(original_parent_mode)

    assert (preexisting_parent / "repo").is_dir()


def test_applied_state_mount_cleanup_fails_before_removing_parent_when_target_is_missing(
    tmp_path: Path,
) -> None:
    scenario = load_repository_scenario(
        _write_two_task_scenario(tmp_path / "scenario", code_state_policy="reset")
    )
    manager = WorkspaceManager(scenario=scenario, work_root=tmp_path / "run")
    materialized = manager.materialize_coding_task(task_position=1)
    relative_path = PurePosixPath(".memory/repo")
    plan = manager.prepare_memory_state_mount(
        contribution_id="missing-applied-mount",
        target_path=relative_path,
    )
    manager.install_memory_state_mount(plan)
    mount_point = materialized.candidate_source / relative_path
    mount_point.rmdir()

    with pytest.raises(WorkspaceProtocolDivergence, match="disappeared"):
        manager.remove_memory_state_mount(plan, was_applied=True)

    assert mount_point.parent.is_dir()
    assert manager.unresolved_task_surface_ids == (plan.contribution_id,)


def test_unapplied_state_mount_cleanup_allows_a_fully_absent_placeholder(
    tmp_path: Path,
) -> None:
    scenario = load_repository_scenario(
        _write_two_task_scenario(tmp_path / "scenario", code_state_policy="reset")
    )
    manager = WorkspaceManager(scenario=scenario, work_root=tmp_path / "run")
    materialized = manager.materialize_coding_task(task_position=1)
    plan = manager.prepare_memory_state_mount(
        contribution_id="never-applied-mount",
        target_path=PurePosixPath(".memory/repo"),
    )

    manager.remove_memory_state_mount(plan, was_applied=False)

    assert not (materialized.candidate_source / ".memory").exists()
    assert manager.unresolved_task_surface_ids == ()


def test_state_mount_cleanup_owns_the_mount_when_parent_fsync_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scenario = load_repository_scenario(
        _write_two_task_scenario(tmp_path / "scenario", code_state_policy="reset")
    )
    manager = WorkspaceManager(scenario=scenario, work_root=tmp_path / "run")
    materialized = manager.materialize_coding_task(task_position=1)
    relative_path = PurePosixPath("memory-state")
    plan = manager.prepare_memory_state_mount(
        contribution_id="mount-fsync-failure",
        target_path=relative_path,
    )

    with monkeypatch.context() as patch:
        patch.setattr(
            workspace_manager_module,
            "_fsync_directory",
            lambda _directory: (_ for _ in ()).throw(OSError("forced fsync failure")),
        )
        with pytest.raises(OSError, match="forced fsync failure"):
            manager.install_memory_state_mount(plan)

    mount_point = materialized.candidate_source / relative_path
    assert mount_point.is_dir()
    assert manager.unresolved_task_surface_ids == (plan.contribution_id,)

    manager.remove_memory_state_mount(plan, was_applied=False)

    assert not mount_point.exists()
    assert manager.unresolved_task_surface_ids == ()


def test_state_mount_cleanup_owns_the_mount_when_identity_capture_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scenario = load_repository_scenario(
        _write_two_task_scenario(tmp_path / "scenario", code_state_policy="reset")
    )
    manager = WorkspaceManager(scenario=scenario, work_root=tmp_path / "run")
    materialized = manager.materialize_coding_task(task_position=1)
    relative_path = PurePosixPath("memory-state")
    plan = manager.prepare_memory_state_mount(
        contribution_id="mount-identity-failure",
        target_path=relative_path,
    )

    with monkeypatch.context() as patch:
        patch.setattr(
            workspace_manager_module,
            "_owned_path_identity",
            lambda _metadata: (_ for _ in ()).throw(OSError("identity unavailable")),
        )
        with pytest.raises(OSError, match="identity unavailable"):
            manager.install_memory_state_mount(plan)

    mount_point = materialized.candidate_source / relative_path
    assert mount_point.is_dir()

    manager.remove_memory_state_mount(plan, was_applied=False)

    assert not mount_point.exists()
    assert manager.unresolved_task_surface_ids == ()


def test_frozen_snapshot_merges_registered_overlay_bytes_without_mutating_candidate(
    tmp_path: Path,
) -> None:
    scenario = load_repository_scenario(
        _write_two_task_scenario(tmp_path / "scenario", code_state_policy="reset")
    )
    manager = WorkspaceManager(scenario=scenario, work_root=tmp_path / "run")
    materialized = manager.materialize_coding_task(task_position=1)
    relative_path = PurePosixPath(".agent-memory/public/index.md")
    staged_source = tmp_path / "task-surfaces/index.md"
    staged_source.parent.mkdir()
    staged_source.write_bytes(b"# Public seed\n")
    staged_source.chmod(0o444)
    plan = manager.prepare_workspace_overlay(
        contribution_id="public-seed",
        target_paths=(relative_path,),
    )
    manager.install_workspace_overlay(
        plan,
        bindings=(
            WorkspaceOverlayBinding(
                contribution_id="public-seed",
                source_path=staged_source,
                workspace_relative_target=relative_path,
                content_sha256=hashlib.sha256(staged_source.read_bytes()).hexdigest(),
            ),
        ),
    )

    snapshot = manager.freeze_evaluation_snapshot(
        destination=tmp_path / "run/snapshots/task-entry",
    )

    assert (materialized.candidate_source / relative_path).read_bytes() == b""
    assert (snapshot / relative_path).read_bytes() == b"# Public seed\n"
    assert stat.S_IMODE((snapshot / relative_path).stat().st_mode) & 0o222 == 0


def test_frozen_snapshot_omits_non_authoritative_candidate_git_metadata(
    tmp_path: Path,
) -> None:
    scenario = load_repository_scenario(
        _write_two_task_scenario(tmp_path / "scenario", code_state_policy="reset")
    )
    manager = WorkspaceManager(scenario=scenario, work_root=tmp_path / "run")
    materialized = manager.materialize_coding_task(task_position=1)

    assert (materialized.candidate_source / ".git").is_dir()

    snapshot = manager.freeze_evaluation_snapshot(
        destination=tmp_path / "run/snapshots/gitless",
    )

    assert not (snapshot / ".git").exists()
    assert (snapshot / "product.py").is_file()


def test_freeze_rejects_a_replaced_candidate_root(tmp_path: Path) -> None:
    scenario = load_repository_scenario(
        _write_two_task_scenario(tmp_path / "scenario", code_state_policy="reset")
    )
    manager = WorkspaceManager(scenario=scenario, work_root=tmp_path / "run")
    materialized = manager.materialize_coding_task(task_position=1)
    original_candidate = materialized.root / "original-candidate"
    materialized.candidate_source.rename(original_candidate)
    escaped_candidate = tmp_path / "outside-candidate"
    escaped_candidate.mkdir()
    (escaped_candidate / "outside.py").write_text("OUTSIDE = True\n", encoding="utf-8")
    materialized.candidate_source.symlink_to(
        escaped_candidate,
        target_is_directory=True,
    )

    with pytest.raises(GuardAssetDivergence) as raised:
        manager.freeze_evaluation_snapshot(
            destination=tmp_path / "run/snapshots/task-entry",
        )

    assert raised.value.evidence.origin is GuardAssetDivergenceOrigin.PROTECTED_CANDIDATE_SURFACE
    assert not (tmp_path / "run/snapshots/task-entry").exists()


def test_freeze_rejects_a_writable_overlay_placeholder(tmp_path: Path) -> None:
    scenario = load_repository_scenario(
        _write_two_task_scenario(tmp_path / "scenario", code_state_policy="reset")
    )
    manager = WorkspaceManager(scenario=scenario, work_root=tmp_path / "run")
    materialized = manager.materialize_coding_task(task_position=1)
    relative_path = PurePosixPath("overlay.txt")
    staged_source = tmp_path / "staging/overlay.txt"
    staged_source.parent.mkdir()
    staged_source.write_bytes(b"readonly\n")
    staged_source.chmod(0o444)
    plan = manager.prepare_workspace_overlay(
        contribution_id="readonly-overlay",
        target_paths=(relative_path,),
    )
    manager.install_workspace_overlay(
        plan,
        bindings=(
            WorkspaceOverlayBinding(
                contribution_id=plan.contribution_id,
                source_path=staged_source,
                workspace_relative_target=relative_path,
                content_sha256=hashlib.sha256(staged_source.read_bytes()).hexdigest(),
            ),
        ),
    )
    (materialized.candidate_source / relative_path).chmod(0o644)

    with pytest.raises(GuardAssetDivergence) as raised:
        manager.freeze_evaluation_snapshot(
            destination=tmp_path / "run/snapshots/task-entry",
        )

    assert raised.value.evidence.origin is GuardAssetDivergenceOrigin.PROTECTED_CANDIDATE_SURFACE


def test_overlay_install_rejects_a_parent_replaced_by_an_external_symlink(
    tmp_path: Path,
) -> None:
    scenario = load_repository_scenario(
        _write_two_task_scenario(tmp_path / "scenario", code_state_policy="reset")
    )
    manager = WorkspaceManager(scenario=scenario, work_root=tmp_path / "run")
    materialized = manager.materialize_coding_task(task_position=1)
    candidate_parent = materialized.candidate_source / "assets"
    candidate_parent.mkdir()
    relative_path = PurePosixPath("assets/overlay.txt")
    staged_source = tmp_path / "staging/overlay.txt"
    staged_source.parent.mkdir()
    staged_source.write_bytes(b"content\n")
    staged_source.chmod(0o444)
    plan = manager.prepare_workspace_overlay(
        contribution_id="escaped-overlay",
        target_paths=(relative_path,),
    )
    candidate_parent.rename(materialized.candidate_source / "original-assets")
    escaped_parent = tmp_path / "outside-assets"
    escaped_parent.mkdir()
    candidate_parent.symlink_to(escaped_parent, target_is_directory=True)

    with pytest.raises(WorkspaceMutationError, match="real directory"):
        manager.install_workspace_overlay(
            plan,
            bindings=(
                WorkspaceOverlayBinding(
                    contribution_id=plan.contribution_id,
                    source_path=staged_source,
                    workspace_relative_target=relative_path,
                    content_sha256=hashlib.sha256(staged_source.read_bytes()).hexdigest(),
                ),
            ),
        )

    assert not (escaped_parent / "overlay.txt").exists()


def test_state_mount_install_rejects_a_parent_replaced_by_an_external_symlink(
    tmp_path: Path,
) -> None:
    scenario = load_repository_scenario(
        _write_two_task_scenario(tmp_path / "scenario", code_state_policy="reset")
    )
    manager = WorkspaceManager(scenario=scenario, work_root=tmp_path / "run")
    materialized = manager.materialize_coding_task(task_position=1)
    candidate_parent = materialized.candidate_source / "mounts"
    candidate_parent.mkdir()
    relative_path = PurePosixPath("mounts/state")
    plan = manager.prepare_memory_state_mount(
        contribution_id="escaped-mount",
        target_path=relative_path,
    )
    candidate_parent.rename(materialized.candidate_source / "original-mounts")
    escaped_parent = tmp_path / "outside-mounts"
    escaped_parent.mkdir()
    candidate_parent.symlink_to(escaped_parent, target_is_directory=True)

    with pytest.raises(WorkspaceMutationError, match="real directory"):
        manager.install_memory_state_mount(plan)

    assert not (escaped_parent / "state").exists()


def test_post_setup_freeze_rejects_a_changed_protected_visible_guard(tmp_path: Path) -> None:
    scenario = load_repository_scenario(
        _write_two_task_scenario(tmp_path / "scenario", code_state_policy="reset")
    )
    manager = WorkspaceManager(scenario=scenario, work_root=tmp_path / "run")
    materialized = manager.materialize_coding_task(task_position=1)
    assert materialized.visible_guard_root is not None
    guard = materialized.visible_guard_files[0]
    materialized.visible_guard_root.chmod(0o755)
    guard.parent.chmod(0o755)
    guard.chmod(0o644)
    guard.write_text("def test_product():\n    assert False\n", encoding="utf-8")

    with pytest.raises(GuardAssetDivergence) as raised:
        manager.freeze_evaluation_snapshot(
            destination=tmp_path / "run/snapshots/task-entry",
        )

    assert raised.value.evidence.origin is GuardAssetDivergenceOrigin.PROTECTED_VISIBLE_SURFACE


def test_pre_setup_freeze_classifies_changed_visible_copy_as_protected_surface(
    tmp_path: Path,
) -> None:
    scenario = load_repository_scenario(
        _write_two_task_scenario(tmp_path / "scenario", code_state_policy="reset")
    )
    manager = WorkspaceManager(scenario=scenario, work_root=tmp_path / "run")
    materialized = manager.materialize_coding_task(task_position=1)
    assert materialized.visible_guard_root is not None
    guard = materialized.visible_guard_files[0]
    materialized.visible_guard_root.chmod(0o755)
    guard.parent.chmod(0o755)
    guard.chmod(0o644)
    guard.write_text("def test_product():\n    assert False\n", encoding="utf-8")

    with pytest.raises(GuardAssetDivergence) as raised:
        manager.freeze_evaluation_snapshot(
            destination=tmp_path / "run/snapshots/pre-setup",
        )

    assert raised.value.evidence.origin is GuardAssetDivergenceOrigin.PROTECTED_VISIBLE_SURFACE


def test_freeze_rejects_a_visible_guard_root_replaced_by_an_external_symlink(
    tmp_path: Path,
) -> None:
    scenario = load_repository_scenario(
        _write_two_task_scenario(tmp_path / "scenario", code_state_policy="reset")
    )
    manager = WorkspaceManager(scenario=scenario, work_root=tmp_path / "run")
    materialized = manager.materialize_coding_task(task_position=1)
    assert materialized.visible_guard_root is not None
    guard_bytes = materialized.visible_guard_files[0].read_bytes()
    materialized.visible_guard_root.chmod(0o755)
    original_root = materialized.root / "original-visible-guards"
    materialized.visible_guard_root.rename(original_root)
    escaped_root = tmp_path / "outside-visible-guards"
    escaped_guard_directory = escaped_root / "visible-product"
    escaped_guard_directory.mkdir(parents=True)
    escaped_guard = escaped_guard_directory / "test_product.py"
    escaped_guard.write_bytes(guard_bytes)
    materialized.visible_guard_root.symlink_to(
        escaped_root,
        target_is_directory=True,
    )

    with pytest.raises(GuardAssetDivergence) as raised:
        manager.freeze_evaluation_snapshot(
            destination=tmp_path / "run/snapshots/task-entry",
        )

    assert raised.value.evidence.origin is GuardAssetDivergenceOrigin.PROTECTED_VISIBLE_SURFACE
    assert not (tmp_path / "run/snapshots/task-entry").exists()


def test_snapshot_destination_cannot_escape_the_run_work_root(tmp_path: Path) -> None:
    scenario = load_repository_scenario(
        _write_two_task_scenario(tmp_path / "scenario", code_state_policy="reset")
    )
    manager = WorkspaceManager(scenario=scenario, work_root=tmp_path / "run")
    manager.materialize_coding_task(task_position=1)
    escaped_destination = scenario.bundle_root / "private/evaluator-snapshot"

    with pytest.raises(WorkspaceMutationError, match="run work root"):
        manager.freeze_evaluation_snapshot(
            destination=escaped_destination,
        )

    assert not escaped_destination.exists()


def test_snapshot_destination_cannot_overlap_the_candidate(tmp_path: Path) -> None:
    scenario = load_repository_scenario(
        _write_two_task_scenario(tmp_path / "scenario", code_state_policy="reset")
    )
    manager = WorkspaceManager(scenario=scenario, work_root=tmp_path / "run")
    manager.materialize_coding_task(task_position=1)
    overlapping_destination = manager.candidate_source / "evaluator-private"

    with pytest.raises(WorkspaceMutationError, match="disjoint"):
        manager.freeze_evaluation_snapshot(
            destination=overlapping_destination,
        )

    assert not overlapping_destination.exists()


def test_forged_overlay_cleanup_plan_cannot_delete_an_unowned_empty_file(
    tmp_path: Path,
) -> None:
    scenario = load_repository_scenario(
        _write_two_task_scenario(tmp_path / "scenario", code_state_policy="reset")
    )
    manager = WorkspaceManager(scenario=scenario, work_root=tmp_path / "run")
    materialized = manager.materialize_coding_task(task_position=1)
    unowned = materialized.candidate_source / "unowned-empty.txt"
    unowned.touch()
    forged_plan = WorkspaceOverlayPlan(
        contribution_id="forged",
        task_position=1,
        target_paths=(PurePosixPath("unowned-empty.txt"),),
        created_parent_paths=(),
    )

    with pytest.raises(WorkspaceProtocolDivergence, match="not prepared"):
        manager.remove_workspace_overlay(forged_plan, was_applied=False)

    assert unowned.exists()


def test_next_task_is_blocked_while_a_task_scoped_overlay_is_active(tmp_path: Path) -> None:
    scenario = load_repository_scenario(
        _write_two_task_scenario(tmp_path / "scenario", code_state_policy="continue")
    )
    manager = WorkspaceManager(scenario=scenario, work_root=tmp_path / "run")
    manager.materialize_coding_task(task_position=1)
    relative_path = PurePosixPath(".agent-memory/public/index.md")
    staged_source = tmp_path / "task-surfaces/index.md"
    staged_source.parent.mkdir()
    staged_source.write_bytes(b"# Task one only\n")
    staged_source.chmod(0o444)
    plan = manager.prepare_workspace_overlay(
        contribution_id="task-one-overlay",
        target_paths=(relative_path,),
    )
    manager.install_workspace_overlay(
        plan,
        bindings=(
            WorkspaceOverlayBinding(
                contribution_id="task-one-overlay",
                source_path=staged_source,
                workspace_relative_target=relative_path,
                content_sha256=hashlib.sha256(staged_source.read_bytes()).hexdigest(),
            ),
        ),
    )

    with pytest.raises(WorkspaceMutationError, match="task-scoped"):
        manager.materialize_coding_task(task_position=2)

    assert not (tmp_path / "run/coding-tasks/position-2").exists()


def test_partial_overlay_install_cleanup_preserves_an_unowned_empty_collision(
    tmp_path: Path,
) -> None:
    scenario = load_repository_scenario(
        _write_two_task_scenario(tmp_path / "scenario", code_state_policy="reset")
    )
    manager = WorkspaceManager(scenario=scenario, work_root=tmp_path / "run")
    materialized = manager.materialize_coding_task(task_position=1)
    targets = (PurePosixPath("first.empty"), PurePosixPath("second.empty"))
    sources = (tmp_path / "staging/first", tmp_path / "staging/second")
    sources[0].parent.mkdir()
    bindings: list[WorkspaceOverlayBinding] = []
    for target, source in zip(targets, sources, strict=True):
        source.write_bytes(target.as_posix().encode("utf-8"))
        source.chmod(0o444)
        bindings.append(
            WorkspaceOverlayBinding(
                contribution_id="partial-overlay",
                source_path=source,
                workspace_relative_target=target,
                content_sha256=hashlib.sha256(source.read_bytes()).hexdigest(),
            )
        )
    plan = manager.prepare_workspace_overlay(
        contribution_id="partial-overlay",
        target_paths=targets,
    )
    unowned_collision = materialized.candidate_source / targets[1]
    unowned_collision.touch()

    with pytest.raises(WorkspaceMutationError, match="collided"):
        manager.install_workspace_overlay(plan, bindings=tuple(bindings))

    manager.remove_workspace_overlay(plan, was_applied=False)

    assert not (materialized.candidate_source / targets[0]).exists()
    assert unowned_collision.exists()


def test_forged_state_mount_cleanup_plan_cannot_delete_an_unowned_empty_directory(
    tmp_path: Path,
) -> None:
    scenario = load_repository_scenario(
        _write_two_task_scenario(tmp_path / "scenario", code_state_policy="reset")
    )
    manager = WorkspaceManager(scenario=scenario, work_root=tmp_path / "run")
    materialized = manager.materialize_coding_task(task_position=1)
    unowned = materialized.candidate_source / "unowned-empty-directory"
    unowned.mkdir()
    forged_plan = WorkspaceStateMountPlan(
        contribution_id="forged-mount",
        task_position=1,
        target_path=PurePosixPath("unowned-empty-directory"),
        created_parent_paths=(),
    )

    with pytest.raises(WorkspaceProtocolDivergence, match="not prepared"):
        manager.remove_memory_state_mount(forged_plan, was_applied=False)

    assert unowned.is_dir()


def test_overlay_cleanup_rejects_a_writable_owned_placeholder(tmp_path: Path) -> None:
    scenario = load_repository_scenario(
        _write_two_task_scenario(tmp_path / "scenario", code_state_policy="reset")
    )
    manager = WorkspaceManager(scenario=scenario, work_root=tmp_path / "run")
    materialized = manager.materialize_coding_task(task_position=1)
    relative_path = PurePosixPath("overlay.txt")
    staged_source = tmp_path / "staging/overlay.txt"
    staged_source.parent.mkdir()
    staged_source.write_bytes(b"readonly\n")
    staged_source.chmod(0o444)
    plan = manager.prepare_workspace_overlay(
        contribution_id="readonly-overlay",
        target_paths=(relative_path,),
    )
    manager.install_workspace_overlay(
        plan,
        bindings=(
            WorkspaceOverlayBinding(
                contribution_id="readonly-overlay",
                source_path=staged_source,
                workspace_relative_target=relative_path,
                content_sha256=hashlib.sha256(staged_source.read_bytes()).hexdigest(),
            ),
        ),
    )
    placeholder = materialized.candidate_source / relative_path
    placeholder.chmod(0o644)

    with pytest.raises(WorkspaceProtocolDivergence, match="permissions changed"):
        manager.remove_workspace_overlay(plan, was_applied=True)

    assert placeholder.exists()
