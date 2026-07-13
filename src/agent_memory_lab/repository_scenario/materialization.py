"""Materialize one validated CodingTask without exposing private guard assets."""

from __future__ import annotations

import hashlib
import hmac
import shutil
import stat
from pathlib import Path

from agent_memory_lab.models.benchmark import (
    GuardVisibility,
    MaterializedCodingTask,
    RepositoryScenario,
)


class CodingTaskMaterializationError(ValueError):
    """A validated CodingTask cannot be materialized safely."""


def materialize_coding_task(
    scenario: RepositoryScenario,
    *,
    task_position: int,
    destination: Path,
    candidate_seed_source: Path | None = None,
) -> MaterializedCodingTask:
    if task_position <= 0:
        raise CodingTaskMaterializationError(f"unknown CodingTask position: {task_position}")
    try:
        coding_task = scenario.coding_tasks[task_position - 1]
    except IndexError as error:
        raise CodingTaskMaterializationError(
            f"unknown CodingTask position: {task_position}"
        ) from error
    if coding_task.position != task_position:
        raise CodingTaskMaterializationError(f"unknown CodingTask position: {task_position}")

    repository_source = scenario.bundle_root / scenario.repository_source_path
    for path in repository_source.rglob("*"):
        if path.is_symlink():
            raise CodingTaskMaterializationError(
                "candidate repository cannot contain symlinks: "
                f"{path.relative_to(repository_source)}"
            )

    visible_guards = []
    for guard in scenario.authoritative_guards:
        if guard.visibility is GuardVisibility.HIDDEN:
            continue
        source = (scenario.bundle_root / guard.source_path).resolve()
        if not source.is_relative_to(scenario.bundle_root) or not source.is_file():
            raise CodingTaskMaterializationError(
                f"visible guard source is unavailable: {guard.guard_id}"
            )
        actual_hash = hashlib.sha256(source.read_bytes()).hexdigest()
        if not hmac.compare_digest(actual_hash, guard.content_sha256):
            raise CodingTaskMaterializationError(
                f"guard {guard.guard_id} changed after scenario validation"
            )
        visible_guards.append((guard, source))

    root = destination.resolve()
    if root.exists():
        raise CodingTaskMaterializationError(f"destination already exists: {destination}")
    root.parent.mkdir(parents=True, exist_ok=True)
    root.mkdir()
    candidate_source = root / "candidate"
    seed_source = repository_source if candidate_seed_source is None else candidate_seed_source
    if seed_source.is_symlink() or not seed_source.is_dir():
        raise CodingTaskMaterializationError("candidate seed must be a real directory")
    for path in seed_source.rglob("*"):
        if path.is_symlink() or not (path.is_dir() or path.is_file()):
            raise CodingTaskMaterializationError(
                "candidate seed cannot contain symlinks or special files: "
                f"{path.relative_to(seed_source)}"
            )
    shutil.copytree(seed_source, candidate_source)
    _make_candidate_writable(candidate_source)

    specification_directory = root / "coding_task"
    specification_directory.mkdir()
    specification_file = specification_directory / "specification.md"
    specification_file.write_text(coding_task.specification, encoding="utf-8")

    visible_guard_files: list[Path] = []
    visible_guard_root = root / "authoritative_visible_guards"
    for guard, source in visible_guards:
        target_directory = visible_guard_root / guard.guard_id
        target_directory.mkdir(parents=True)
        target = target_directory / source.name
        shutil.copyfile(source, target)
        target.chmod(0o444)
        target_directory.chmod(0o555)
        visible_guard_files.append(target)
    if visible_guard_root.exists():
        visible_guard_root.chmod(0o555)

    return MaterializedCodingTask(
        coding_task=coding_task,
        root=root,
        candidate_source=candidate_source,
        specification_file=specification_file,
        visible_guard_files=tuple(visible_guard_files),
        visible_guard_root=(visible_guard_root if visible_guard_root.exists() else None),
    )


def _make_candidate_writable(candidate_source: Path) -> None:
    for path in (candidate_source, *candidate_source.rglob("*")):
        mode = stat.S_IMODE(path.stat().st_mode)
        if path.is_dir():
            path.chmod(mode | stat.S_IRUSR | stat.S_IWUSR | stat.S_IXUSR)
        else:
            path.chmod(mode | stat.S_IRUSR | stat.S_IWUSR)
