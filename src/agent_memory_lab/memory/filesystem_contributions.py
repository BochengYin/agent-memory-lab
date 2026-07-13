"""Harness-owned filesystem materialization for provider-neutral memory contributions."""

from __future__ import annotations

import base64
import binascii
import errno
import hashlib
import json
import os
import stat
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from agent_memory_lab.memory.setup_manager import (
    AppliedContributionResult,
    ContributionApplyContext,
    ContributionRemovalContext,
    MemoryContributionApplier,
    MemoryContributionRemovalError,
    MemoryContributionSetupError,
    MemorySetupManager,
    RemovedContribution,
)
from agent_memory_lab.memory.state_store import RunMemoryStateStore
from agent_memory_lab.models.memory import (
    ContributionCleanupDescriptor,
    DeterministicFile,
    DeterministicFileInitializer,
    MemoryCleanupAttribution,
    MemoryCleanupResourceKind,
    MemoryIntegrationPoint,
    MemoryStateMount,
    MemoryStateScope,
    PreparedContributionRecordEntry,
    WorkspaceOverlay,
    validate_strict_relative_path,
)
from agent_memory_lab.models.memory_observation import HarnessOwnedMemorySurface


class FilesystemContributionError(MemoryContributionSetupError):
    """A filesystem contribution cannot be installed without violating isolation."""


@dataclass(frozen=True)
class ResolvedMemoryStateBinding:
    """A harness-resolved state mount passed to an execution-environment adapter."""

    contribution_id: str
    state_scope_id: str
    source_root: Path
    workspace_relative_target: PurePosixPath
    writable: bool


@dataclass(frozen=True)
class ResolvedWorkspaceBinding:
    """One read-only staged file bound over its candidate-workspace mount point."""

    contribution_id: str
    source_path: Path
    workspace_relative_target: PurePosixPath
    content_sha256: str
    writable: bool = field(init=False, default=False)


@dataclass
class FilesystemContributionContext(ContributionApplyContext, ContributionRemovalContext):
    """Narrow filesystem capability shared by concrete setup and cleanup appliers."""

    benchmark_run_id: str
    coding_task_id: str
    candidate_source: Path
    task_surface_root: Path
    memory_state_store: RunMemoryStateStore
    state_scopes: tuple[MemoryStateScope, ...]
    _state_bindings: dict[str, ResolvedMemoryStateBinding] = field(
        init=False,
        default_factory=dict,
        repr=False,
    )
    _workspace_bindings: dict[str, tuple[ResolvedWorkspaceBinding, ...]] = field(
        init=False,
        default_factory=dict,
        repr=False,
    )
    _observation_surfaces: dict[tuple[str, Path], HarnessOwnedMemorySurface] = field(
        init=False,
        default_factory=dict,
        repr=False,
    )

    def __post_init__(self) -> None:
        for name in ("benchmark_run_id", "coding_task_id"):
            if not isinstance(getattr(self, name), str) or not getattr(self, name):
                raise ValueError(f"{name} must be a non-empty string")
        if not isinstance(self.candidate_source, Path):
            raise ValueError("candidate_source must be a Path")
        if self.candidate_source.is_symlink() or not self.candidate_source.is_dir():
            raise FilesystemContributionError("candidate_source must be a real directory")
        if not isinstance(self.task_surface_root, Path):
            raise ValueError("task_surface_root must be a Path")
        if self.task_surface_root.is_symlink() or (
            self.task_surface_root.exists() and not self.task_surface_root.is_dir()
        ):
            raise FilesystemContributionError("task_surface_root must be a real directory")
        candidate_real = self.candidate_source.resolve()
        surface_real = self.task_surface_root.resolve()
        if (
            candidate_real == surface_real
            or candidate_real in surface_real.parents
            or surface_real in candidate_real.parents
        ):
            raise FilesystemContributionError(
                "task_surface_root and candidate_source must be disjoint"
            )
        if not isinstance(self.memory_state_store, RunMemoryStateStore):
            raise ValueError("memory_state_store must be a RunMemoryStateStore")
        if self.memory_state_store.benchmark_run_id != self.benchmark_run_id:
            raise FilesystemContributionError(
                "memory state store belongs to a different BenchmarkRun"
            )
        if not isinstance(self.state_scopes, tuple) or any(
            not isinstance(scope, MemoryStateScope) for scope in self.state_scopes
        ):
            raise ValueError("state_scopes must be a tuple of MemoryStateScope values")
        scope_ids = tuple(scope.scope_id for scope in self.state_scopes)
        if len(scope_ids) != len(set(scope_ids)):
            raise FilesystemContributionError("declared memory state scope ids must be unique")

    @property
    def resolved_mount_bindings(self) -> tuple[ResolvedMemoryStateBinding, ...]:
        return tuple(self._state_bindings.values())

    @property
    def resolved_workspace_bindings(self) -> tuple[ResolvedWorkspaceBinding, ...]:
        return tuple(
            binding
            for contribution_bindings in self._workspace_bindings.values()
            for binding in contribution_bindings
        )

    @property
    def observation_surfaces(self) -> tuple[HarnessOwnedMemorySurface, ...]:
        """Return the task-scoped paths whose removal must be independently observed."""

        return tuple(self._observation_surfaces.values())

    def _record_observation_surface(
        self,
        *,
        contribution_id: str,
        integration_point: MemoryIntegrationPoint,
        path: Path,
    ) -> None:
        surface_key = (contribution_id, path)
        if surface_key in self._observation_surfaces:
            raise FilesystemContributionError("contribution observation path already exists")
        self._observation_surfaces[surface_key] = HarnessOwnedMemorySurface(
            contribution_id=contribution_id,
            integration_point=integration_point,
            path=path,
        )

    def _record_state_binding(self, binding: ResolvedMemoryStateBinding) -> None:
        if binding.contribution_id in self._state_bindings:
            raise FilesystemContributionError("memory state binding is already resolved")
        self._state_bindings[binding.contribution_id] = binding

    def _forget_state_binding(self, contribution_id: str) -> None:
        self._state_bindings.pop(contribution_id, None)

    def _record_workspace_bindings(
        self,
        contribution_id: str,
        bindings: tuple[ResolvedWorkspaceBinding, ...],
    ) -> None:
        if contribution_id in self._workspace_bindings:
            raise FilesystemContributionError("workspace overlay binding is already resolved")
        self._workspace_bindings[contribution_id] = bindings

    def _forget_workspace_bindings(self, contribution_id: str) -> None:
        self._workspace_bindings.pop(contribution_id, None)

    def _scope(self, scope_id: str) -> MemoryStateScope:
        for scope in self.state_scopes:
            if scope.scope_id == scope_id:
                return scope
        raise FilesystemContributionError("memory state mount references an undeclared scope")


@dataclass(frozen=True)
class _OverlayFile:
    relative_path: PurePosixPath
    content: bytes
    content_sha256: str


@dataclass(frozen=True)
class _WorkspaceOverlayManifest:
    files: tuple[_OverlayFile, ...]
    created_parents: tuple[PurePosixPath, ...]
    staging_relative_root: PurePosixPath


@dataclass(frozen=True)
class _MemoryStateMountManifest:
    state_scope_id: str
    mount_path: PurePosixPath
    initializer_files: tuple[_OverlayFile, ...]
    created_parents: tuple[PurePosixPath, ...]


class WorkspaceOverlayApplier(MemoryContributionApplier):
    """Install and precisely reconcile collision-free, read-only workspace files."""

    contribution_type = WorkspaceOverlay
    integration_point = MemoryIntegrationPoint.WORKSPACE_ASSETS
    cleanup_resource_kind = MemoryCleanupResourceKind.PATH

    def prepare(
        self,
        contribution: WorkspaceOverlay,
        context: FilesystemContributionContext,
    ) -> PreparedContributionRecordEntry:
        _require_context(context)
        staging_relative_root = PurePosixPath(
            "workspace-overlays",
            contribution.contribution_id,
        )
        staging_root = _task_surface_path(context, staging_relative_root)
        if os.path.lexists(staging_root):
            raise FilesystemContributionError("workspace overlay staging root already exists")
        created_parents: set[PurePosixPath] = set()
        files: list[_OverlayFile] = []
        for declared_file in contribution.files:
            destination = _candidate_path(context, declared_file.relative_path)
            created_parents.update(
                _inspect_parent_chain(context, declared_file.relative_path.parent)
            )
            if os.path.lexists(destination):
                raise FilesystemContributionError(
                    f"workspace overlay refuses existing path: {declared_file.relative_path}"
                )
            files.append(
                _OverlayFile(
                    relative_path=declared_file.relative_path,
                    content=declared_file.content,
                    content_sha256=hashlib.sha256(declared_file.content).hexdigest(),
                )
            )
        manifest = _WorkspaceOverlayManifest(
            files=tuple(files),
            created_parents=tuple(sorted(created_parents, key=_path_sort_key)),
            staging_relative_root=staging_relative_root,
        )
        return PreparedContributionRecordEntry(
            contribution_id=contribution.contribution_id,
            integration_point=self.integration_point,
            owner=contribution.owner,
            cleanup_descriptor=ContributionCleanupDescriptor(
                contribution_id=contribution.contribution_id,
                integration_point=self.integration_point,
                resource_kind=self.cleanup_resource_kind,
                resource_id=_encode_overlay_manifest(manifest),
                owner=contribution.owner,
                prior_content_sha256=None,
            ),
        )

    def apply(
        self,
        prepared: PreparedContributionRecordEntry,
        context: FilesystemContributionContext,
    ) -> AppliedContributionResult:
        _require_context(context)
        manifest = _decode_overlay_manifest(prepared.cleanup_descriptor.resource_id)
        staging_root = _create_staging_root(context, manifest.staging_relative_root)
        for entry in manifest.files:
            source = staging_root.joinpath(*entry.relative_path.parts)
            _create_real_directories(source.parent, stop_at=staging_root)
            _write_new_readonly_file(source, entry.content)
        _create_declared_parents(context, manifest.created_parents)
        for entry in manifest.files:
            destination = _candidate_path(context, entry.relative_path)
            _write_new_readonly_file(destination, b"")
        context._record_workspace_bindings(
            prepared.contribution_id,
            tuple(
                ResolvedWorkspaceBinding(
                    contribution_id=prepared.contribution_id,
                    source_path=staging_root.joinpath(*entry.relative_path.parts),
                    workspace_relative_target=entry.relative_path,
                    content_sha256=entry.content_sha256,
                )
                for entry in manifest.files
            ),
        )
        context._record_observation_surface(
            contribution_id=prepared.contribution_id,
            integration_point=self.integration_point,
            path=staging_root,
        )
        for entry in manifest.files:
            context._record_observation_surface(
                contribution_id=prepared.contribution_id,
                integration_point=self.integration_point,
                path=_candidate_path(context, entry.relative_path),
            )
        return AppliedContributionResult(
            contribution_id=prepared.contribution_id,
            applied_content_sha256=_hash_overlay(manifest.files),
        )

    def remove(
        self,
        cleanup: ContributionCleanupDescriptor,
        context: FilesystemContributionContext,
    ) -> RemovedContribution:
        _require_context(context)
        manifest = _decode_overlay_manifest(cleanup.resource_id)
        staging_root = _task_surface_path(context, manifest.staging_relative_root)
        existing_staged_files: list[Path] = []
        existing_mount_points: list[Path] = []
        for entry in manifest.files:
            source = staging_root.joinpath(*entry.relative_path.parts)
            _validate_real_path_below_root(source.parent, root=context.task_surface_root)
            if os.path.lexists(source):
                try:
                    source_mode = source.lstat().st_mode
                except OSError as error:
                    raise _protocol_divergence(
                        "workspace overlay staging path could not be observed"
                    ) from error
                if not stat.S_ISREG(source_mode) or stat.S_ISLNK(source_mode):
                    raise _protocol_divergence(
                        f"workspace overlay staging path changed type: {entry.relative_path}"
                    )
                if _hash_regular_file(source) != entry.content_sha256:
                    raise _protocol_divergence(
                        f"workspace overlay staging content changed: {entry.relative_path}"
                    )
                existing_staged_files.append(source)

            destination = _candidate_path(context, entry.relative_path)
            _validate_existing_parent_chain(context, entry.relative_path.parent)
            if not os.path.lexists(destination):
                continue
            try:
                mode = destination.lstat().st_mode
            except OSError as error:
                raise _protocol_divergence(
                    "workspace overlay path could not be observed"
                ) from error
            if not stat.S_ISREG(mode) or stat.S_ISLNK(mode):
                raise _protocol_divergence(
                    f"workspace overlay path changed type: {entry.relative_path}"
                )
            if _hash_regular_file(destination) != hashlib.sha256(b"").hexdigest():
                raise _protocol_divergence(
                    f"workspace overlay mount point changed: {entry.relative_path}"
                )
            existing_mount_points.append(destination)

        for destination in existing_mount_points:
            destination.unlink()
            _fsync_directory(destination.parent)
        for source in existing_staged_files:
            source.unlink()
            _fsync_directory(source.parent)
        _remove_created_empty_parents(context, manifest.created_parents)
        _remove_staging_directories(context, manifest)
        context._forget_workspace_bindings(cleanup.contribution_id)
        return RemovedContribution(cleanup.contribution_id)


class MemoryStateMountApplier(MemoryContributionApplier):
    """Resolve one run-owned durable state root into a task-scoped mount binding."""

    contribution_type = MemoryStateMount
    integration_point = MemoryIntegrationPoint.DURABLE_STATE
    cleanup_resource_kind = MemoryCleanupResourceKind.MOUNT

    def prepare(
        self,
        contribution: MemoryStateMount,
        context: FilesystemContributionContext,
    ) -> PreparedContributionRecordEntry:
        _require_context(context)
        context._scope(contribution.state_scope_id)
        mount_point = _candidate_path(context, contribution.mount_path)
        created_parents = _inspect_parent_chain(context, contribution.mount_path.parent)
        if os.path.lexists(mount_point):
            raise FilesystemContributionError(
                f"memory state mount refuses existing path: {contribution.mount_path}"
            )
        initializer_files = ()
        if contribution.initializer is not None:
            initializer_files = tuple(
                _OverlayFile(
                    relative_path=entry.relative_path,
                    content=entry.content,
                    content_sha256=hashlib.sha256(entry.content).hexdigest(),
                )
                for entry in contribution.initializer.files
            )
        manifest = _MemoryStateMountManifest(
            state_scope_id=contribution.state_scope_id,
            mount_path=contribution.mount_path,
            initializer_files=initializer_files,
            created_parents=tuple(sorted(created_parents, key=_path_sort_key)),
        )
        return PreparedContributionRecordEntry(
            contribution_id=contribution.contribution_id,
            integration_point=self.integration_point,
            owner=contribution.owner,
            cleanup_descriptor=ContributionCleanupDescriptor(
                contribution_id=contribution.contribution_id,
                integration_point=self.integration_point,
                resource_kind=self.cleanup_resource_kind,
                resource_id=_encode_state_mount_manifest(manifest),
                owner=contribution.owner,
                prior_content_sha256=None,
            ),
        )

    def apply(
        self,
        prepared: PreparedContributionRecordEntry,
        context: FilesystemContributionContext,
    ) -> AppliedContributionResult:
        _require_context(context)
        manifest = _decode_state_mount_manifest(prepared.cleanup_descriptor.resource_id)
        scope = context._scope(manifest.state_scope_id)
        initializer = None
        if manifest.initializer_files:
            initializer = DeterministicFileInitializer(
                files=tuple(
                    DeterministicFile(entry.relative_path, entry.content)
                    for entry in manifest.initializer_files
                )
            )
        mount = MemoryStateMount(
            contribution_id=prepared.contribution_id,
            owner=prepared.owner,
            state_scope_id=manifest.state_scope_id,
            mount_path=manifest.mount_path,
            initializer=initializer,
        )
        state_root = context.memory_state_store.materialize_mount(scope, mount)
        _create_declared_parents(context, manifest.created_parents)
        mount_point = _candidate_path(context, manifest.mount_path)
        if os.path.lexists(mount_point):
            raise FilesystemContributionError("memory state mount path collided during apply")
        mount_point.mkdir()
        _fsync_directory(mount_point.parent)
        context._record_state_binding(
            ResolvedMemoryStateBinding(
                contribution_id=prepared.contribution_id,
                state_scope_id=manifest.state_scope_id,
                source_root=state_root,
                workspace_relative_target=manifest.mount_path,
                writable=scope.writable,
            )
        )
        context._record_observation_surface(
            contribution_id=prepared.contribution_id,
            integration_point=self.integration_point,
            path=mount_point,
        )
        (scope_view,) = context.memory_state_store.build_view((scope,)).scopes
        return AppliedContributionResult(
            contribution_id=prepared.contribution_id,
            applied_content_sha256=scope_view.content_sha256,
        )

    def remove(
        self,
        cleanup: ContributionCleanupDescriptor,
        context: FilesystemContributionContext,
    ) -> RemovedContribution:
        _require_context(context)
        manifest = _decode_state_mount_manifest(cleanup.resource_id)
        context._scope(manifest.state_scope_id)
        _validate_existing_parent_chain(context, manifest.mount_path.parent)
        mount_point = _candidate_path(context, manifest.mount_path)
        if os.path.lexists(mount_point):
            mode = mount_point.lstat().st_mode
            if stat.S_ISLNK(mode) or not stat.S_ISDIR(mode):
                raise _protocol_divergence("memory state mount point changed type")
            try:
                mount_point.rmdir()
            except OSError as error:
                if error.errno in (errno.ENOTEMPTY, errno.EEXIST):
                    raise _protocol_divergence("memory state mount point is not empty") from error
                raise
            _fsync_directory(mount_point.parent)
        _remove_created_empty_parents(context, manifest.created_parents)
        context._forget_state_binding(cleanup.contribution_id)
        return RemovedContribution(cleanup.contribution_id)


def create_filesystem_memory_setup_manager() -> MemorySetupManager:
    """Compose the two credential-free filesystem contribution appliers."""

    return MemorySetupManager((WorkspaceOverlayApplier(), MemoryStateMountApplier()))


def _require_context(context: object) -> FilesystemContributionContext:
    if not isinstance(context, FilesystemContributionContext):
        raise FilesystemContributionError(
            "filesystem contribution requires a FilesystemContributionContext"
        )
    return context


def _candidate_path(
    context: FilesystemContributionContext,
    relative_path: PurePosixPath,
) -> Path:
    validate_strict_relative_path("workspace relative path", relative_path)
    return context.candidate_source.joinpath(*relative_path.parts)


def _task_surface_path(
    context: FilesystemContributionContext,
    relative_path: PurePosixPath,
) -> Path:
    validate_strict_relative_path("task surface relative path", relative_path)
    return context.task_surface_root.joinpath(*relative_path.parts)


def _create_staging_root(
    context: FilesystemContributionContext,
    staging_relative_root: PurePosixPath,
) -> Path:
    root_parent = context.task_surface_root.parent
    if root_parent.is_symlink() or not root_parent.is_dir():
        raise FilesystemContributionError(
            "task surface parent must be a real harness-owned directory"
        )
    if not context.task_surface_root.exists():
        context.task_surface_root.mkdir()
        _fsync_directory(root_parent)
    elif context.task_surface_root.is_symlink() or not context.task_surface_root.is_dir():
        raise FilesystemContributionError("task_surface_root must remain a real directory")

    staging_root = _task_surface_path(context, staging_relative_root)
    if os.path.lexists(staging_root):
        raise FilesystemContributionError("workspace overlay staging root collided during apply")
    current = context.task_surface_root
    for part in staging_relative_root.parts:
        current /= part
        if os.path.lexists(current):
            if current.is_symlink() or not current.is_dir():
                raise FilesystemContributionError(
                    "workspace overlay staging parent must be a real directory"
                )
            continue
        current.mkdir()
        _fsync_directory(current.parent)
    return staging_root


def _create_real_directories(directory: Path, *, stop_at: Path) -> None:
    try:
        relative = directory.relative_to(stop_at)
    except ValueError as error:
        raise FilesystemContributionError("staging file escaped its contribution root") from error
    current = stop_at
    for part in relative.parts:
        current /= part
        if os.path.lexists(current):
            if current.is_symlink() or not current.is_dir():
                raise FilesystemContributionError(
                    "workspace overlay staging parent must be a real directory"
                )
            continue
        current.mkdir()
        _fsync_directory(current.parent)


def _validate_real_path_below_root(directory: Path, *, root: Path) -> None:
    try:
        relative = directory.relative_to(root)
    except ValueError as error:
        raise _protocol_divergence("workspace overlay staging path escaped its root") from error
    current = root
    if os.path.lexists(current):
        mode = current.lstat().st_mode
        if stat.S_ISLNK(mode) or not stat.S_ISDIR(mode):
            raise _protocol_divergence("task surface root changed type")
    else:
        return
    for part in relative.parts:
        current /= part
        if not os.path.lexists(current):
            return
        mode = current.lstat().st_mode
        if stat.S_ISLNK(mode) or not stat.S_ISDIR(mode):
            raise _protocol_divergence("workspace overlay staging parent changed type")


def _inspect_parent_chain(
    context: FilesystemContributionContext,
    relative_parent: PurePosixPath,
) -> tuple[PurePosixPath, ...]:
    if str(relative_parent) == ".":
        return ()
    validate_strict_relative_path("workspace parent path", relative_parent)
    missing: list[PurePosixPath] = []
    current = context.candidate_source
    current_relative = PurePosixPath()
    for part in relative_parent.parts:
        current /= part
        current_relative /= part
        if not os.path.lexists(current):
            missing.append(current_relative)
            continue
        mode = current.lstat().st_mode
        if stat.S_ISLNK(mode) or not stat.S_ISDIR(mode):
            raise FilesystemContributionError(
                f"workspace parent must be a real directory: {current_relative}"
            )
    return tuple(missing)


def _validate_existing_parent_chain(
    context: FilesystemContributionContext,
    relative_parent: PurePosixPath,
) -> None:
    if str(relative_parent) == ".":
        return
    current = context.candidate_source
    current_relative = PurePosixPath()
    for part in relative_parent.parts:
        current /= part
        current_relative /= part
        if not os.path.lexists(current):
            return
        mode = current.lstat().st_mode
        if stat.S_ISLNK(mode) or not stat.S_ISDIR(mode):
            raise _protocol_divergence(f"workspace overlay parent changed type: {current_relative}")


def _create_declared_parents(
    context: FilesystemContributionContext,
    created_parents: tuple[PurePosixPath, ...],
) -> None:
    created_now: set[PurePosixPath] = set()
    declared = set(created_parents)
    for relative_parent in sorted(created_parents, key=_path_sort_key):
        parent = _candidate_path(context, relative_parent)
        if os.path.lexists(parent):
            if relative_parent not in created_now:
                raise FilesystemContributionError(
                    f"workspace path appeared after prepare: {relative_parent}"
                )
            continue
        ancestor = relative_parent.parent
        if str(ancestor) != "." and ancestor in declared and ancestor not in created_now:
            raise FilesystemContributionError("workspace parents must be created in depth order")
        parent.mkdir()
        created_now.add(relative_parent)
        _fsync_directory(parent.parent)


def _write_new_readonly_file(destination: Path, content: bytes) -> None:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(destination, flags, 0o444)
    except FileExistsError as error:
        raise FilesystemContributionError("workspace overlay path collided during apply") from error
    try:
        view = memoryview(content)
        while view:
            written = os.write(descriptor, view)
            view = view[written:]
        os.fsync(descriptor)
        os.fchmod(descriptor, 0o444)
    finally:
        os.close(descriptor)
    _fsync_directory(destination.parent)


def _remove_created_empty_parents(
    context: FilesystemContributionContext,
    created_parents: tuple[PurePosixPath, ...],
) -> None:
    for relative_parent in sorted(created_parents, key=_path_sort_key, reverse=True):
        parent = _candidate_path(context, relative_parent)
        if not os.path.lexists(parent):
            continue
        mode = parent.lstat().st_mode
        if stat.S_ISLNK(mode) or not stat.S_ISDIR(mode):
            raise _protocol_divergence(
                f"workspace overlay owned parent changed type: {relative_parent}"
            )
        try:
            parent.rmdir()
        except OSError as error:
            if error.errno in (errno.ENOTEMPTY, errno.EEXIST):
                continue
            raise
        _fsync_directory(parent.parent)


def _remove_staging_directories(
    context: FilesystemContributionContext,
    manifest: _WorkspaceOverlayManifest,
) -> None:
    staging_root = _task_surface_path(context, manifest.staging_relative_root)
    directories = {
        staging_root.joinpath(*parent.parts)
        for entry in manifest.files
        for parent in entry.relative_path.parents
        if str(parent) != "."
    }
    directories.add(staging_root)
    directories.add(staging_root.parent)
    directories.add(context.task_surface_root)
    for directory in sorted(
        directories,
        key=lambda value: len(value.parts),
        reverse=True,
    ):
        if not os.path.lexists(directory):
            continue
        mode = directory.lstat().st_mode
        if stat.S_ISLNK(mode) or not stat.S_ISDIR(mode):
            raise _protocol_divergence("workspace overlay staging directory changed type")
        try:
            directory.rmdir()
        except OSError as error:
            if error.errno in (errno.ENOTEMPTY, errno.EEXIST):
                continue
            raise
        _fsync_directory(directory.parent)


def _hash_regular_file(path: Path) -> str:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(path, flags)
    try:
        digest = hashlib.sha256()
        while chunk := os.read(descriptor, 1024 * 1024):
            digest.update(chunk)
        return digest.hexdigest()
    finally:
        os.close(descriptor)


def _hash_overlay(files: tuple[_OverlayFile, ...]) -> str:
    digest = hashlib.sha256(b"agent-memory-lab:workspace-overlay:v1\0")
    for entry in sorted(files, key=lambda item: os.fsencode(str(item.relative_path))):
        encoded_path = os.fsencode(str(entry.relative_path))
        digest.update(len(encoded_path).to_bytes(8, "big"))
        digest.update(encoded_path)
        digest.update(len(entry.content).to_bytes(8, "big"))
        digest.update(entry.content)
    return digest.hexdigest()


def _encode_overlay_manifest(manifest: _WorkspaceOverlayManifest) -> str:
    payload = {
        "created_parents": [str(path) for path in manifest.created_parents],
        "files": [
            {
                "content": base64.b64encode(entry.content).decode("ascii"),
                "content_sha256": entry.content_sha256,
                "path": str(entry.relative_path),
            }
            for entry in manifest.files
        ],
        "kind": "workspace_overlay",
        "staging_root": str(manifest.staging_relative_root),
        "version": 1,
    }
    return _encode_manifest(payload)


def _decode_overlay_manifest(resource_id: str) -> _WorkspaceOverlayManifest:
    payload = _decode_manifest(resource_id)
    if set(payload) != {"created_parents", "files", "kind", "staging_root", "version"}:
        raise FilesystemContributionError("workspace overlay cleanup descriptor is malformed")
    if payload["kind"] != "workspace_overlay" or payload["version"] != 1:
        raise FilesystemContributionError("workspace overlay cleanup descriptor kind is invalid")
    raw_files = payload["files"]
    raw_parents = payload["created_parents"]
    if not isinstance(raw_files, list) or not isinstance(raw_parents, list):
        raise FilesystemContributionError("workspace overlay cleanup descriptor is malformed")
    files: list[_OverlayFile] = []
    for raw_file in raw_files:
        if not isinstance(raw_file, dict) or set(raw_file) != {
            "content",
            "content_sha256",
            "path",
        }:
            raise FilesystemContributionError("workspace overlay file descriptor is malformed")
        path = _parse_relative_path(raw_file["path"])
        content = _decode_bytes(raw_file["content"])
        content_sha256 = raw_file["content_sha256"]
        if (
            not isinstance(content_sha256, str)
            or content_sha256 != hashlib.sha256(content).hexdigest()
        ):
            raise FilesystemContributionError("workspace overlay file hash is invalid")
        files.append(_OverlayFile(path, content, content_sha256))
    created_parents = tuple(_parse_relative_path(value) for value in raw_parents)
    if len(created_parents) != len(set(created_parents)):
        raise FilesystemContributionError("workspace overlay parent paths must be unique")
    staging_relative_root = _parse_relative_path(payload["staging_root"])
    return _WorkspaceOverlayManifest(tuple(files), created_parents, staging_relative_root)


def _encode_state_mount_manifest(manifest: _MemoryStateMountManifest) -> str:
    return _encode_manifest(
        {
            "created_parents": [str(path) for path in manifest.created_parents],
            "initializer_files": [
                {
                    "content": base64.b64encode(entry.content).decode("ascii"),
                    "content_sha256": entry.content_sha256,
                    "path": str(entry.relative_path),
                }
                for entry in manifest.initializer_files
            ],
            "kind": "memory_state_mount",
            "mount_path": str(manifest.mount_path),
            "state_scope_id": manifest.state_scope_id,
            "version": 1,
        }
    )


def _decode_state_mount_manifest(resource_id: str) -> _MemoryStateMountManifest:
    payload = _decode_manifest(resource_id)
    if set(payload) != {
        "created_parents",
        "initializer_files",
        "kind",
        "mount_path",
        "state_scope_id",
        "version",
    }:
        raise FilesystemContributionError("memory state mount cleanup descriptor is malformed")
    if payload["kind"] != "memory_state_mount" or payload["version"] != 1:
        raise FilesystemContributionError("memory state mount cleanup descriptor kind is invalid")
    scope_id = payload["state_scope_id"]
    if not isinstance(scope_id, str) or not scope_id:
        raise FilesystemContributionError("memory state mount scope id is invalid")
    raw_files = payload["initializer_files"]
    raw_parents = payload["created_parents"]
    if not isinstance(raw_files, list) or not isinstance(raw_parents, list):
        raise FilesystemContributionError("memory state mount cleanup descriptor is malformed")
    initializer_files: list[_OverlayFile] = []
    for raw_file in raw_files:
        if not isinstance(raw_file, dict) or set(raw_file) != {
            "content",
            "content_sha256",
            "path",
        }:
            raise FilesystemContributionError("state initializer descriptor is malformed")
        path = _parse_relative_path(raw_file["path"])
        content = _decode_bytes(raw_file["content"])
        content_sha256 = raw_file["content_sha256"]
        if (
            not isinstance(content_sha256, str)
            or content_sha256 != hashlib.sha256(content).hexdigest()
        ):
            raise FilesystemContributionError("state initializer file hash is invalid")
        initializer_files.append(_OverlayFile(path, content, content_sha256))
    created_parents = tuple(_parse_relative_path(value) for value in raw_parents)
    if len(created_parents) != len(set(created_parents)):
        raise FilesystemContributionError("memory state mount parent paths must be unique")
    return _MemoryStateMountManifest(
        state_scope_id=scope_id,
        mount_path=_parse_relative_path(payload["mount_path"]),
        initializer_files=tuple(initializer_files),
        created_parents=created_parents,
    )


def _encode_manifest(payload: dict[str, Any]) -> str:
    serialized = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(serialized).decode("ascii")


def _decode_manifest(resource_id: str) -> dict[str, Any]:
    if not isinstance(resource_id, str) or not resource_id:
        raise FilesystemContributionError("cleanup descriptor resource id must not be empty")
    try:
        decoded = base64.b64decode(resource_id, altchars=b"-_", validate=True)
        payload = json.loads(decoded)
    except (binascii.Error, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise FilesystemContributionError("cleanup descriptor resource id is malformed") from error
    if not isinstance(payload, dict):
        raise FilesystemContributionError("cleanup descriptor resource id must encode an object")
    return payload


def _parse_relative_path(value: object) -> PurePosixPath:
    if not isinstance(value, str):
        raise FilesystemContributionError("cleanup descriptor path must be a string")
    path = PurePosixPath(value)
    try:
        validate_strict_relative_path("cleanup descriptor path", path)
    except ValueError as error:
        raise FilesystemContributionError(str(error)) from error
    return path


def _decode_bytes(value: object) -> bytes:
    if not isinstance(value, str):
        raise FilesystemContributionError("cleanup descriptor content must be base64 text")
    try:
        return base64.b64decode(value, validate=True)
    except binascii.Error as error:
        raise FilesystemContributionError("cleanup descriptor content is malformed") from error


def _path_sort_key(path: PurePosixPath) -> tuple[int, bytes]:
    return (len(path.parts), os.fsencode(str(path)))


def _fsync_directory(directory: Path) -> None:
    descriptor = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _protocol_divergence(reason: str) -> MemoryContributionRemovalError:
    return MemoryContributionRemovalError(
        reason,
        attribution=MemoryCleanupAttribution.PROTOCOL_DIVERGENCE,
    )
