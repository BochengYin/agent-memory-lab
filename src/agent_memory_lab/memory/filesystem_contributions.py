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

from agent_memory_lab._filesystem_safety import (
    hash_regular_file as _hash_regular_file,
    is_provisional_readonly_mode as _is_provisional_readonly_mode,
)
from agent_memory_lab.interfaces.agent_setup_renderer import AgentSetupRenderer
from agent_memory_lab.memory.setup_manager import (
    AppliedContributionResult,
    CleanupBoundaryVerified,
    CleanupBoundaryVerifier,
    ContributionApplyContext,
    ContributionRemovalContext,
    MemoryContributionApplier,
    MemoryContributionRemovalError,
    MemoryContributionSetupError,
    MemorySetupManager,
    RemovedContribution,
)
from agent_memory_lab.memory.state_store import RunMemoryStateStore
from agent_memory_lab.models.agent_setup import ResolvedToolArtifact
from agent_memory_lab.models.benchmark import RepositoryScenario
from agent_memory_lab.models.memory import (
    AppliedMemorySetupRecord,
    ContributionCleanupDescriptor,
    ContributionRemovalRequest,
    DeterministicFile,
    DeterministicFileInitializer,
    MemoryCleanupAttribution,
    MemoryCleanupResourceKind,
    MemoryIntegrationPoint,
    MemoryMountTarget,
    MemoryStateMount,
    MemoryStatePackageSeal,
    MemoryStatePathPolicy,
    MemoryStateScope,
    PreparedContributionRecordEntry,
    WorkspaceOverlay,
    validate_strict_relative_path,
)
from agent_memory_lab.models.memory_observation import HarnessOwnedMemorySurface
from agent_memory_lab.workspace import (
    WorkspaceManager,
    WorkspaceMutationError,
    WorkspaceOverlayBinding,
    WorkspaceOverlayPlan,
    WorkspaceProtocolDivergence,
    WorkspaceStateMountPlan,
)


class FilesystemContributionError(MemoryContributionSetupError):
    """A filesystem contribution cannot be installed without violating isolation."""


_WORKSPACE_OVERLAY_STAGING_NAMESPACE = "workspace-overlays"
_WORKSPACE_OVERLAY_PROVISIONAL_NAMESPACE = "workspace-overlay-provisional"
_AGENT_HOME_STATE_BINDING_NAMESPACE = "agent-home-state-bindings"
_AGENT_HOME_STATE_BINDING_FILENAME = "binding.json"


class FilesystemCleanupBoundaryVerifier(CleanupBoundaryVerifier):
    """Prove that only still-authoritative filesystem task surfaces remain."""

    def verify(
        self,
        context: ContributionRemovalContext,
    ) -> CleanupBoundaryVerified:
        _validate_task_surface_namespace_ownership(_require_context(context))
        return CleanupBoundaryVerified()


@dataclass(frozen=True)
class ResolvedMemoryStateBinding:
    """A harness-resolved state mount passed to an execution-environment adapter."""

    contribution_id: str
    state_scope_id: str
    source_root: Path
    relative_target: PurePosixPath
    writable: bool
    path_policy: MemoryStatePathPolicy | None
    package_managed_seals: tuple[MemoryStatePackageSeal, ...]
    mount_target: MemoryMountTarget = MemoryMountTarget.WORKSPACE


@dataclass
class FilesystemContributionContext(ContributionApplyContext, ContributionRemovalContext):
    """Narrow filesystem capability shared by concrete setup and cleanup appliers."""

    benchmark_run_id: str
    coding_task_id: str
    workspace_manager: WorkspaceManager
    task_surface_root: Path
    memory_state_store: RunMemoryStateStore
    state_scopes: tuple[MemoryStateScope, ...]
    agent_setup_renderer: AgentSetupRenderer | None = None
    verified_tool_artifacts: tuple[ResolvedToolArtifact, ...] = ()
    task_position: int = field(init=False)
    _state_bindings: dict[str, ResolvedMemoryStateBinding] = field(
        init=False,
        default_factory=dict,
        repr=False,
    )
    _observation_surfaces: dict[tuple[str, Path], HarnessOwnedMemorySurface] = field(
        init=False,
        default_factory=dict,
        repr=False,
    )
    _agent_setup_bindings: dict[str, tuple[WorkspaceOverlayBinding, ...]] = field(
        init=False,
        default_factory=dict,
        repr=False,
    )

    def __post_init__(self) -> None:
        for name in ("benchmark_run_id", "coding_task_id"):
            if not isinstance(getattr(self, name), str) or not getattr(self, name):
                raise ValueError(f"{name} must be a non-empty string")
        if not isinstance(self.workspace_manager, WorkspaceManager):
            raise ValueError("workspace_manager must be a WorkspaceManager")
        if self.workspace_manager.coding_task_id != self.coding_task_id:
            raise FilesystemContributionError("workspace manager belongs to a different CodingTask")
        self.task_position = self.workspace_manager.task_position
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
        if self.agent_setup_renderer is not None and not isinstance(
            self.agent_setup_renderer,
            AgentSetupRenderer,
        ):
            raise ValueError("agent_setup_renderer must be an AgentSetupRenderer or None")
        if type(self.verified_tool_artifacts) is not tuple or any(
            type(artifact) is not ResolvedToolArtifact for artifact in self.verified_tool_artifacts
        ):
            raise ValueError(
                "verified_tool_artifacts must be a tuple of ResolvedToolArtifact values"
            )
        artifact_executables = tuple(
            artifact.executable for artifact in self.verified_tool_artifacts
        )
        if len(artifact_executables) != len(set(artifact_executables)):
            raise FilesystemContributionError(
                "verified tool artifact executable names must be unique"
            )

    @property
    def resolved_mount_bindings(self) -> tuple[ResolvedMemoryStateBinding, ...]:
        return tuple(self._state_bindings.values())

    @property
    def resolved_workspace_bindings(self) -> tuple[WorkspaceOverlayBinding, ...]:
        return self.workspace_manager.resolved_workspace_bindings

    @property
    def resolved_agent_setup_bindings(self) -> tuple[WorkspaceOverlayBinding, ...]:
        return tuple(
            binding for bindings in self._agent_setup_bindings.values() for binding in bindings
        )

    @property
    def candidate_source(self) -> Path:
        """Expose the active root only for execution and observation evidence."""

        return self.workspace_manager.candidate_source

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
        if binding.mount_target is MemoryMountTarget.WORKSPACE and any(
            existing.workspace_relative_target == binding.relative_target
            or existing.workspace_relative_target in binding.relative_target.parents
            or binding.relative_target in existing.workspace_relative_target.parents
            for existing in self.resolved_workspace_bindings
        ):
            raise FilesystemContributionError(
                "memory state binding target overlaps another workspace surface"
            )
        self._state_bindings[binding.contribution_id] = binding

    def _record_agent_setup_bindings(
        self,
        contribution_id: str,
        bindings: tuple[WorkspaceOverlayBinding, ...],
    ) -> None:
        if contribution_id in self._agent_setup_bindings:
            raise FilesystemContributionError("agent setup binding is already resolved")
        if not bindings or any(binding.contribution_id != contribution_id for binding in bindings):
            raise FilesystemContributionError("agent setup bindings have inconsistent identity")
        existing_targets = tuple(
            binding.workspace_relative_target
            for binding in self.resolved_workspace_bindings
            if binding.contribution_id != contribution_id
        ) + tuple(
            binding.relative_target
            for binding in self.resolved_mount_bindings
            if binding.mount_target is MemoryMountTarget.WORKSPACE
        )
        new_targets = tuple(binding.workspace_relative_target for binding in bindings)
        if len(new_targets) != len(set(new_targets)) or any(
            first == second or first in second.parents or second in first.parents
            for first in existing_targets
            for second in new_targets
        ):
            raise FilesystemContributionError("agent setup binding target overlaps another surface")
        self._agent_setup_bindings[contribution_id] = bindings

    def _forget_agent_setup_bindings(self, contribution_id: str) -> None:
        self._agent_setup_bindings.pop(contribution_id, None)

    def _forget_state_binding(self, contribution_id: str) -> None:
        self._state_bindings.pop(contribution_id, None)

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
    mount_target: MemoryMountTarget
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
            _WORKSPACE_OVERLAY_STAGING_NAMESPACE,
            contribution.contribution_id,
        )
        staging_root = _task_surface_path(context, staging_relative_root)
        provisional_root = _task_surface_path(
            context,
            PurePosixPath(
                _WORKSPACE_OVERLAY_PROVISIONAL_NAMESPACE,
                contribution.contribution_id,
            ),
        )
        if os.path.lexists(staging_root) or os.path.lexists(provisional_root):
            raise FilesystemContributionError("workspace overlay staging root already exists")
        files: list[_OverlayFile] = []
        for declared_file in contribution.files:
            files.append(
                _OverlayFile(
                    relative_path=declared_file.relative_path,
                    content=declared_file.content,
                    content_sha256=hashlib.sha256(declared_file.content).hexdigest(),
                )
            )
        try:
            workspace_plan = context.workspace_manager.prepare_workspace_overlay(
                contribution_id=contribution.contribution_id,
                target_paths=tuple(entry.relative_path for entry in files),
            )
        except WorkspaceMutationError as error:
            raise FilesystemContributionError(str(error)) from error
        manifest = _WorkspaceOverlayManifest(
            files=tuple(files),
            created_parents=workspace_plan.created_parent_paths,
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
        _require_overlay_manifest_contribution(manifest, prepared.contribution_id)
        staging_root = _create_staging_root(context, manifest.staging_relative_root)
        provisional_relative_root = _overlay_provisional_relative_root(manifest)
        provisional_root = _create_staging_root(context, provisional_relative_root)
        for entry in manifest.files:
            provisional_source = provisional_root.joinpath(*entry.relative_path.parts)
            _create_real_directories(
                provisional_source.parent,
                stop_at=provisional_root,
            )
            _write_new_readonly_file(provisional_source, entry.content)
            source = staging_root.joinpath(*entry.relative_path.parts)
            _create_real_directories(source.parent, stop_at=staging_root)
            _publish_complete_staging_file(provisional_source, source)
        _remove_provisional_staging_directories(context, manifest)
        bindings = tuple(
            WorkspaceOverlayBinding(
                contribution_id=prepared.contribution_id,
                source_path=staging_root.joinpath(*entry.relative_path.parts),
                workspace_relative_target=entry.relative_path,
                content_sha256=entry.content_sha256,
            )
            for entry in manifest.files
        )
        try:
            context.workspace_manager.install_workspace_overlay(
                WorkspaceOverlayPlan(
                    contribution_id=prepared.contribution_id,
                    task_position=context.task_position,
                    target_paths=tuple(entry.relative_path for entry in manifest.files),
                    created_parent_paths=manifest.created_parents,
                ),
                bindings=bindings,
            )
        except WorkspaceMutationError as error:
            raise FilesystemContributionError(str(error)) from error
        context._record_observation_surface(
            contribution_id=prepared.contribution_id,
            integration_point=self.integration_point,
            path=staging_root,
        )
        for entry in manifest.files:
            context._record_observation_surface(
                contribution_id=prepared.contribution_id,
                integration_point=self.integration_point,
                path=context.workspace_manager.observe_candidate_path(entry.relative_path),
            )
        return AppliedContributionResult(
            contribution_id=prepared.contribution_id,
            applied_content_sha256=_hash_overlay(manifest.files),
        )

    def remove(
        self,
        request: ContributionRemovalRequest,
        context: FilesystemContributionContext,
    ) -> RemovedContribution:
        _require_context(context)
        cleanup = request.cleanup_descriptor
        manifest = _decode_overlay_manifest(cleanup.resource_id)
        _require_overlay_manifest_contribution(manifest, cleanup.contribution_id)
        staging_root = _task_surface_path(context, manifest.staging_relative_root)
        existing_staged_files: list[Path] = []
        for entry in manifest.files:
            source = staging_root.joinpath(*entry.relative_path.parts)
            _validate_real_path_below_root(source.parent, root=context.task_surface_root)
            if not os.path.lexists(source):
                if request.was_applied:
                    raise _protocol_divergence(
                        f"applied workspace overlay staging file disappeared: "
                        f"{entry.relative_path}"
                    )
            else:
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
                if stat.S_IMODE(source_mode) != 0o444:
                    raise _protocol_divergence(
                        "workspace overlay staging file permissions changed: "
                        f"{entry.relative_path}"
                    )
                if _hash_regular_file(source) != entry.content_sha256:
                    raise _protocol_divergence(
                        f"workspace overlay staging content changed: {entry.relative_path}"
                    )
                existing_staged_files.append(source)
        existing_provisional_files = _validate_provisional_staging_tree(
            context,
            manifest,
        )

        try:
            context.workspace_manager.remove_workspace_overlay(
                WorkspaceOverlayPlan(
                    contribution_id=cleanup.contribution_id,
                    task_position=context.task_position,
                    target_paths=tuple(entry.relative_path for entry in manifest.files),
                    created_parent_paths=manifest.created_parents,
                ),
                was_applied=request.was_applied,
            )
        except WorkspaceProtocolDivergence as error:
            raise _protocol_divergence(str(error)) from error
        except WorkspaceMutationError as error:
            raise MemoryContributionRemovalError(
                str(error),
                attribution=MemoryCleanupAttribution.HARNESS,
            ) from error
        for source in existing_staged_files:
            source.unlink()
            _fsync_directory(source.parent)
        for source in existing_provisional_files:
            source.unlink()
            _fsync_directory(source.parent)
        _remove_provisional_staging_directories(context, manifest)
        _remove_staging_directories(context, manifest)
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
        created_parents: tuple[PurePosixPath, ...] = ()
        if contribution.mount_target is MemoryMountTarget.WORKSPACE:
            try:
                workspace_plan = context.workspace_manager.prepare_memory_state_mount(
                    contribution_id=contribution.contribution_id,
                    target_path=contribution.mount_path,
                )
            except WorkspaceMutationError as error:
                raise FilesystemContributionError(str(error)) from error
            created_parents = workspace_plan.created_parent_paths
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
            mount_target=contribution.mount_target,
            initializer_files=initializer_files,
            created_parents=created_parents,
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
            mount_target=manifest.mount_target,
        )
        state_root = context.memory_state_store.materialize_mount(scope, mount)
        package_managed_seals = context.memory_state_store.verify_package_managed_paths(
            scope,
            mount,
        )
        if manifest.mount_target is MemoryMountTarget.WORKSPACE:
            try:
                context.workspace_manager.install_memory_state_mount(
                    WorkspaceStateMountPlan(
                        contribution_id=prepared.contribution_id,
                        task_position=context.task_position,
                        target_path=manifest.mount_path,
                        created_parent_paths=manifest.created_parents,
                    )
                )
            except WorkspaceMutationError as error:
                raise FilesystemContributionError(str(error)) from error
        else:
            evidence_root = _create_staging_root(
                context,
                _agent_home_binding_evidence_relative_root(prepared.contribution_id),
            )
            _write_new_readonly_file(
                evidence_root / _AGENT_HOME_STATE_BINDING_FILENAME,
                _agent_home_binding_evidence_content(
                    prepared.contribution_id,
                    manifest,
                ),
            )
        context._record_state_binding(
            ResolvedMemoryStateBinding(
                contribution_id=prepared.contribution_id,
                state_scope_id=manifest.state_scope_id,
                source_root=state_root,
                relative_target=manifest.mount_path,
                writable=scope.writable,
                path_policy=scope.path_policy,
                package_managed_seals=package_managed_seals,
                mount_target=manifest.mount_target,
            )
        )
        if manifest.mount_target is MemoryMountTarget.WORKSPACE:
            context._record_observation_surface(
                contribution_id=prepared.contribution_id,
                integration_point=self.integration_point,
                path=context.workspace_manager.observe_candidate_path(manifest.mount_path),
            )
        else:
            context._record_observation_surface(
                contribution_id=prepared.contribution_id,
                integration_point=self.integration_point,
                path=_agent_home_binding_evidence_path(
                    context,
                    prepared.contribution_id,
                ),
            )
        (scope_view,) = context.memory_state_store.build_view((scope,)).scopes
        return AppliedContributionResult(
            contribution_id=prepared.contribution_id,
            applied_content_sha256=scope_view.content_sha256,
        )

    def remove(
        self,
        request: ContributionRemovalRequest,
        context: FilesystemContributionContext,
    ) -> RemovedContribution:
        _require_context(context)
        cleanup = request.cleanup_descriptor
        manifest = _decode_state_mount_manifest(cleanup.resource_id)
        context._scope(manifest.state_scope_id)
        if manifest.mount_target is MemoryMountTarget.WORKSPACE:
            try:
                context.workspace_manager.remove_memory_state_mount(
                    WorkspaceStateMountPlan(
                        contribution_id=cleanup.contribution_id,
                        task_position=context.task_position,
                        target_path=manifest.mount_path,
                        created_parent_paths=manifest.created_parents,
                    ),
                    was_applied=request.was_applied,
                )
            except WorkspaceProtocolDivergence as error:
                raise _protocol_divergence(str(error)) from error
            except WorkspaceMutationError as error:
                raise MemoryContributionRemovalError(
                    str(error),
                    attribution=MemoryCleanupAttribution.HARNESS,
                ) from error
        else:
            _remove_agent_home_binding_evidence(
                context,
                contribution_id=cleanup.contribution_id,
                manifest=manifest,
                was_applied=request.was_applied,
            )
        context._forget_state_binding(cleanup.contribution_id)
        return RemovedContribution(cleanup.contribution_id)


def create_filesystem_memory_setup_manager() -> MemorySetupManager:
    """Compose credential-free filesystem and provider-rendered setup appliers."""

    from agent_memory_lab.memory.agent_setup_contributions import (
        AgentHookBundleApplier,
        AgentInstructionsApplier,
        SkillBundleApplier,
        ToolBundleApplier,
    )

    return MemorySetupManager(
        (
            WorkspaceOverlayApplier(),
            MemoryStateMountApplier(),
            AgentInstructionsApplier(),
            SkillBundleApplier(),
            ToolBundleApplier(),
            AgentHookBundleApplier(),
        ),
        cleanup_boundary_verifier=FilesystemCleanupBoundaryVerifier(),
    )


def recover_workspace_manager_for_cleanup(
    *,
    scenario: RepositoryScenario,
    work_root: Path,
    task_position: int,
    setup_record: AppliedMemorySetupRecord,
) -> WorkspaceManager:
    """Decode trusted WAL evidence and attach a cleanup-only canonical workspace owner."""

    from agent_memory_lab.memory.agent_setup_contributions import (
        recover_agent_setup_workspace_plan,
    )

    if not isinstance(setup_record, AppliedMemorySetupRecord):
        raise ValueError("setup_record must be an AppliedMemorySetupRecord")
    overlay_plans: list[WorkspaceOverlayPlan] = []
    state_mount_plans: list[WorkspaceStateMountPlan] = []
    for entry in setup_record.entries:
        descriptor = entry.cleanup_descriptor
        if (
            descriptor.contribution_id != entry.contribution_id
            or descriptor.integration_point is not entry.integration_point
            or descriptor.owner != entry.owner
        ):
            raise FilesystemContributionError(
                "recovered cleanup descriptor identity is inconsistent"
            )
        if entry.integration_point is MemoryIntegrationPoint.WORKSPACE_ASSETS:
            if descriptor.resource_kind is not MemoryCleanupResourceKind.PATH:
                raise FilesystemContributionError(
                    "recovered workspace overlay cleanup kind is invalid"
                )
            manifest = _decode_overlay_manifest(descriptor.resource_id)
            overlay_plans.append(
                WorkspaceOverlayPlan(
                    contribution_id=entry.contribution_id,
                    task_position=task_position,
                    target_paths=tuple(file.relative_path for file in manifest.files),
                    created_parent_paths=manifest.created_parents,
                )
            )
        elif entry.integration_point in (
            MemoryIntegrationPoint.AGENT_INSTRUCTIONS,
            MemoryIntegrationPoint.AGENT_SKILLS,
            MemoryIntegrationPoint.AGENT_TOOLS,
            MemoryIntegrationPoint.AGENT_NATIVE_HOOKS,
        ):
            overlay_plans.append(
                recover_agent_setup_workspace_plan(
                    descriptor,
                    task_position=task_position,
                )
            )
        elif entry.integration_point is MemoryIntegrationPoint.DURABLE_STATE:
            if descriptor.resource_kind is not MemoryCleanupResourceKind.MOUNT:
                raise FilesystemContributionError("recovered state mount cleanup kind is invalid")
            manifest = _decode_state_mount_manifest(descriptor.resource_id)
            if manifest.mount_target is MemoryMountTarget.WORKSPACE:
                state_mount_plans.append(
                    WorkspaceStateMountPlan(
                        contribution_id=entry.contribution_id,
                        task_position=task_position,
                        target_path=manifest.mount_path,
                        created_parent_paths=manifest.created_parents,
                    )
                )
    return WorkspaceManager._attach_existing_for_cleanup(
        scenario=scenario,
        work_root=work_root,
        task_position=task_position,
        setup_record=setup_record,
        overlay_plans=tuple(overlay_plans),
        state_mount_plans=tuple(state_mount_plans),
    )


def _require_context(context: object) -> FilesystemContributionContext:
    if not isinstance(context, FilesystemContributionContext):
        raise FilesystemContributionError(
            "filesystem contribution requires a FilesystemContributionContext"
        )
    return context


def _task_surface_path(
    context: FilesystemContributionContext,
    relative_path: PurePosixPath,
) -> Path:
    validate_strict_relative_path("task surface relative path", relative_path)
    return context.task_surface_root.joinpath(*relative_path.parts)


def _agent_home_binding_evidence_relative_root(
    contribution_id: str,
) -> PurePosixPath:
    return PurePosixPath(
        _AGENT_HOME_STATE_BINDING_NAMESPACE,
        contribution_id,
    )


def _agent_home_binding_evidence_path(
    context: FilesystemContributionContext,
    contribution_id: str,
) -> Path:
    return (
        _task_surface_path(
            context,
            _agent_home_binding_evidence_relative_root(contribution_id),
        )
        / _AGENT_HOME_STATE_BINDING_FILENAME
    )


def _agent_home_binding_evidence_content(
    contribution_id: str,
    manifest: _MemoryStateMountManifest,
) -> bytes:
    if manifest.mount_target is not MemoryMountTarget.AGENT_HOME:
        raise FilesystemContributionError(
            "agent-home binding evidence requires an agent-home mount"
        )
    return (
        json.dumps(
            {
                "contribution_id": contribution_id,
                "mount_target": manifest.mount_target.value,
                "relative_target": str(manifest.mount_path),
                "state_scope_id": manifest.state_scope_id,
                "version": 1,
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        + "\n"
    ).encode("utf-8")


def _remove_agent_home_binding_evidence(
    context: FilesystemContributionContext,
    *,
    contribution_id: str,
    manifest: _MemoryStateMountManifest,
    was_applied: bool,
) -> None:
    evidence_root = _task_surface_path(
        context,
        _agent_home_binding_evidence_relative_root(contribution_id),
    )
    evidence_path = evidence_root / _AGENT_HOME_STATE_BINDING_FILENAME
    if was_applied and not os.path.lexists(evidence_path):
        raise _protocol_divergence("applied agent-home binding evidence disappeared")
    if os.path.lexists(evidence_path):
        _validate_real_path_below_root(
            evidence_path.parent,
            root=context.task_surface_root,
        )
        try:
            mode = evidence_path.lstat().st_mode
        except OSError as error:
            raise _protocol_divergence(
                "agent-home binding evidence could not be observed"
            ) from error
        expected_content = _agent_home_binding_evidence_content(
            contribution_id,
            manifest,
        )
        if (
            stat.S_ISLNK(mode)
            or not stat.S_ISREG(mode)
            or stat.S_IMODE(mode) != 0o444
            or _hash_regular_file(evidence_path) != hashlib.sha256(expected_content).hexdigest()
        ):
            raise _protocol_divergence("agent-home binding evidence changed")
        evidence_path.unlink()
        _fsync_directory(evidence_path.parent)
    _remove_staging_directory_set(
        {
            evidence_root,
            evidence_root.parent,
            context.task_surface_root,
        },
        contribution_root=evidence_root,
    )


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
        os.fchmod(descriptor, 0o444)
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
    _fsync_directory(destination.parent)


def _publish_complete_staging_file(provisional_source: Path, destination: Path) -> None:
    if os.path.lexists(destination):
        raise FilesystemContributionError("workspace overlay staging path collided during publish")
    try:
        os.link(provisional_source, destination, follow_symlinks=False)
    except FileExistsError as error:
        raise FilesystemContributionError(
            "workspace overlay staging path collided during publish"
        ) from error
    _fsync_directory(destination.parent)
    provisional_source.unlink()
    _fsync_directory(provisional_source.parent)


def _overlay_provisional_relative_root(
    manifest: _WorkspaceOverlayManifest,
) -> PurePosixPath:
    return PurePosixPath(
        _WORKSPACE_OVERLAY_PROVISIONAL_NAMESPACE,
        manifest.staging_relative_root.parts[1],
    )


def _require_overlay_manifest_contribution(
    manifest: _WorkspaceOverlayManifest,
    contribution_id: str,
) -> None:
    expected_root = PurePosixPath(
        _WORKSPACE_OVERLAY_STAGING_NAMESPACE,
        contribution_id,
    )
    if manifest.staging_relative_root != expected_root:
        raise FilesystemContributionError(
            "workspace overlay staging root does not match its contribution"
        )


def _validate_provisional_staging_tree(
    context: FilesystemContributionContext,
    manifest: _WorkspaceOverlayManifest,
) -> list[Path]:
    provisional_root = _task_surface_path(
        context,
        _overlay_provisional_relative_root(manifest),
    )
    if not os.path.lexists(provisional_root):
        return []
    _validate_real_path_below_root(
        provisional_root,
        root=context.task_surface_root,
    )
    root_mode = provisional_root.lstat().st_mode
    if stat.S_ISLNK(root_mode) or not stat.S_ISDIR(root_mode):
        raise _protocol_divergence("workspace overlay provisional staging root changed type")

    expected_files = {
        provisional_root.joinpath(*entry.relative_path.parts) for entry in manifest.files
    }
    expected_directories = {provisional_root}
    for source in expected_files:
        current = source.parent
        while current != provisional_root:
            expected_directories.add(current)
            current = current.parent

    existing_files: list[Path] = []
    pending = [provisional_root]
    while pending:
        directory = pending.pop()
        try:
            with os.scandir(directory) as entries:
                for entry in entries:
                    path = Path(entry.path)
                    if entry.is_symlink():
                        raise _protocol_divergence(
                            "workspace overlay provisional staging path changed type"
                        )
                    if entry.is_dir(follow_symlinks=False):
                        if path not in expected_directories:
                            raise _protocol_divergence(
                                "workspace overlay provisional staging has an "
                                "unexpected directory"
                            )
                        pending.append(path)
                        continue
                    if not entry.is_file(follow_symlinks=False) or path not in expected_files:
                        raise _protocol_divergence(
                            "workspace overlay provisional staging has an unexpected path"
                        )
                    mode = entry.stat(follow_symlinks=False).st_mode
                    if not _is_provisional_readonly_mode(mode):
                        raise _protocol_divergence(
                            "workspace overlay provisional staging permissions changed"
                        )
                    existing_files.append(path)
        except OSError as error:
            raise _protocol_divergence(
                "workspace overlay provisional staging could not be observed"
            ) from error
    return existing_files


def _remove_provisional_staging_directories(
    context: FilesystemContributionContext,
    manifest: _WorkspaceOverlayManifest,
) -> None:
    provisional_root = _task_surface_path(
        context,
        _overlay_provisional_relative_root(manifest),
    )
    directories = {
        provisional_root.joinpath(*parent.parts)
        for entry in manifest.files
        for parent in entry.relative_path.parents
        if str(parent) != "."
    }
    directories.add(provisional_root)
    directories.add(provisional_root.parent)
    directories.add(context.task_surface_root)
    _remove_staging_directory_set(
        directories,
        contribution_root=provisional_root,
    )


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
    _remove_staging_directory_set(
        directories,
        contribution_root=staging_root,
    )


def _remove_staging_directory_set(
    directories: set[Path],
    *,
    contribution_root: Path,
) -> None:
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
                if directory == contribution_root:
                    raise _protocol_divergence(
                        "workspace overlay staging root contains an unexpected path"
                    ) from error
                continue
            raise
        _fsync_directory(directory.parent)


def _validate_task_surface_namespace_ownership(
    context: FilesystemContributionContext,
) -> None:
    root = context.task_surface_root
    if not os.path.lexists(root):
        return
    try:
        root_mode = root.lstat().st_mode
    except OSError as error:
        raise _protocol_divergence("task surface root could not be observed") from error
    if stat.S_ISLNK(root_mode) or not stat.S_ISDIR(root_mode):
        raise _protocol_divergence("task surface root changed type")

    allowed_contribution_ids = set(context.workspace_manager.unresolved_workspace_overlay_ids)
    if not allowed_contribution_ids:
        raise _protocol_divergence("task surface root remained after cleanup")
    allowed_namespaces = {
        _WORKSPACE_OVERLAY_STAGING_NAMESPACE,
        _WORKSPACE_OVERLAY_PROVISIONAL_NAMESPACE,
    }
    try:
        with os.scandir(root) as namespaces:
            for namespace_entry in namespaces:
                if (
                    namespace_entry.name not in allowed_namespaces
                    or namespace_entry.is_symlink()
                    or not namespace_entry.is_dir(follow_symlinks=False)
                ):
                    raise _protocol_divergence("task surface root contains an unauthorized path")
                with os.scandir(namespace_entry.path) as contributions:
                    for contribution_entry in contributions:
                        if (
                            contribution_entry.name not in allowed_contribution_ids
                            or contribution_entry.is_symlink()
                            or not contribution_entry.is_dir(follow_symlinks=False)
                        ):
                            raise _protocol_divergence(
                                "task surface namespace contains an unauthorized path"
                            )
    except OSError as error:
        raise _protocol_divergence("task surface namespace could not be observed") from error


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
    if (
        len(staging_relative_root.parts) != 2
        or staging_relative_root.parts[0] != _WORKSPACE_OVERLAY_STAGING_NAMESPACE
    ):
        raise FilesystemContributionError("workspace overlay staging root is outside its namespace")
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
            "mount_target": manifest.mount_target.value,
            "state_scope_id": manifest.state_scope_id,
            "version": 2,
        }
    )


def _decode_state_mount_manifest(resource_id: str) -> _MemoryStateMountManifest:
    payload = _decode_manifest(resource_id)
    required_keys = {
        "created_parents",
        "initializer_files",
        "kind",
        "mount_path",
        "state_scope_id",
        "version",
    }
    if payload.get("version") == 2:
        required_keys.add("mount_target")
    if set(payload) != required_keys:
        raise FilesystemContributionError("memory state mount cleanup descriptor is malformed")
    if payload["kind"] != "memory_state_mount" or payload["version"] not in (1, 2):
        raise FilesystemContributionError("memory state mount cleanup descriptor kind is invalid")
    try:
        mount_target = (
            MemoryMountTarget.WORKSPACE
            if payload["version"] == 1
            else MemoryMountTarget(payload["mount_target"])
        )
    except (KeyError, ValueError) as error:
        raise FilesystemContributionError("memory state mount target is invalid") from error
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
        mount_target=mount_target,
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
