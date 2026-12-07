"""Own the canonical candidate code state for one BenchmarkRun."""

from __future__ import annotations

import errno
import hashlib
import hmac
import os
import shutil
import stat
import subprocess
import time
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path, PurePosixPath

from agent_memory_lab._filesystem_safety import (
    copy_verified_regular_file as _copy_verified_regular_file,
    hash_regular_file as _hash_regular_file,
    is_provisional_readonly_mode as _is_provisional_readonly_mode,
)
from agent_memory_lab.models.benchmark import (
    CodeStatePolicy,
    GuardVisibility,
    MaterializedCodingTask,
    RepositoryScenario,
)
from agent_memory_lab.models.evaluation import (
    CandidateSurfaceDiagnostic,
    CandidateSurfaceDiagnosticBranch,
    CandidateSurfaceEntryKind,
    GuardAssetDivergence,
)
from agent_memory_lab.models.memory import (
    AppliedMemorySetupRecord,
    MemoryCleanupErrnoClass,
    MemoryCleanupFailureOperation,
    MemoryCleanupOperationError,
    MemoryCleanupResourceKind,
    MemoryIntegrationPoint,
    validate_strict_relative_path,
)
from agent_memory_lab.models.outcomes import IncidentActor


_MEMORY_STATE_MOUNT_REMOVE_RETRY_DELAYS_SECONDS = (0.05, 0.1, 0.2)


class CodingTaskMaterializationError(ValueError):
    """A validated CodingTask cannot be materialized safely."""


class WorkspaceMutationError(RuntimeError):
    """A declared canonical workspace change cannot be applied safely."""


class WorkspaceControlPlaneError(RuntimeError):
    """The harness-owned workspace location or lifecycle cannot be established."""


class WorkspaceProtocolDivergence(WorkspaceMutationError):
    """A canonical workspace surface changed outside its declared lifecycle."""


@dataclass(frozen=True)
class WorkspaceOverlayBinding:
    """One staged read-only file bound over a canonical workspace placeholder."""

    contribution_id: str
    source_path: Path
    workspace_relative_target: PurePosixPath
    content_sha256: str
    source_mode: int = 0o444
    writable: bool = field(init=False, default=False)

    def __post_init__(self) -> None:
        if type(self.source_mode) is not int or self.source_mode not in (0o444, 0o555):
            raise ValueError("workspace overlay source_mode must be 0o444 or 0o555")


@dataclass(frozen=True)
class WorkspacePreexistingFile:
    """Exact regular-file state that an overlay may bind over but never own."""

    target_path: PurePosixPath
    content_sha256: str
    mode: int

    def __post_init__(self) -> None:
        validate_strict_relative_path(
            "workspace preexisting file path",
            self.target_path,
        )
        if (
            not isinstance(self.content_sha256, str)
            or len(self.content_sha256) != 64
            or any(character not in "0123456789abcdef" for character in self.content_sha256)
        ):
            raise ValueError("workspace preexisting file hash must be a lowercase SHA-256 digest")
        if type(self.mode) is not int or not 0 <= self.mode <= 0o7777:
            raise ValueError("workspace preexisting file mode is invalid")


@dataclass(frozen=True)
class WorkspaceOverlayPlan:
    """Collision-checked canonical paths reserved for one workspace overlay."""

    contribution_id: str
    task_position: int
    target_paths: tuple[PurePosixPath, ...]
    created_parent_paths: tuple[PurePosixPath, ...]
    preexisting_files: tuple[WorkspacePreexistingFile, ...] = ()


@dataclass(frozen=True)
class WorkspaceStateMountPlan:
    """Collision-checked canonical directory reserved for one durable state mount."""

    contribution_id: str
    task_position: int
    target_path: PurePosixPath
    created_parent_paths: tuple[PurePosixPath, ...]


class _ContributionLifecycleState(str, Enum):
    PREPARED = "prepared"
    APPLYING = "applying"
    INSTALLED = "installed"
    REMOVED = "removed"


@dataclass(frozen=True)
class _OwnedPathIdentity:
    device: int
    inode: int
    mode: int


@dataclass
class _OverlayLifecycle:
    plan: WorkspaceOverlayPlan
    state: _ContributionLifecycleState = _ContributionLifecycleState.PREPARED
    created_target_paths: set[PurePosixPath] = field(default_factory=set)
    provisional_target_paths: set[PurePosixPath] = field(default_factory=set)
    created_parent_paths: set[PurePosixPath] = field(default_factory=set)
    owned_targets: dict[PurePosixPath, _OwnedPathIdentity] = field(default_factory=dict)
    preexisting_targets: dict[PurePosixPath, _OwnedPathIdentity] = field(default_factory=dict)
    owned_parents: dict[PurePosixPath, _OwnedPathIdentity] = field(default_factory=dict)
    bindings: tuple[WorkspaceOverlayBinding, ...] = ()


@dataclass
class _StateMountLifecycle:
    plan: WorkspaceStateMountPlan
    state: _ContributionLifecycleState = _ContributionLifecycleState.PREPARED
    target_created: bool = False
    created_parent_paths: set[PurePosixPath] = field(default_factory=set)
    owned_target: _OwnedPathIdentity | None = None
    owned_parents: dict[PurePosixPath, _OwnedPathIdentity] = field(default_factory=dict)


class WorkspaceManager:
    """Manage the ordered canonical candidate states for one RepositoryScenario run."""

    def __init__(self, *, scenario: RepositoryScenario, work_root: Path,
                 public_repository_link_scope=None) -> None:
        if not isinstance(scenario, RepositoryScenario):
            raise ValueError("scenario must be a RepositoryScenario")
        if not isinstance(work_root, Path):
            raise ValueError("work_root must be a Path")
        if public_repository_link_scope is not None:
            from agent_memory_lab.execution.new_five_public_links import NewFivePublicLinkScope
            if type(public_repository_link_scope) is not NewFivePublicLinkScope:
                raise TypeError("exact public repository link scope required")
            public_repository_link_scope.require_scenario(scenario)
        self._public_repository_link_scope = public_repository_link_scope
        self._scenario = scenario
        lexical_work_root = Path(os.path.abspath(work_root))
        self._work_root_is_symlink = (
            os.path.lexists(lexical_work_root) and lexical_work_root.is_symlink()
        )
        self._work_root = lexical_work_root.resolve(strict=False)
        self._last_materialized: MaterializedCodingTask | None = None
        self._candidate_identity: _OwnedPathIdentity | None = None
        self._visible_guard_root_identity: _OwnedPathIdentity | None = None
        self._visible_guard_directory_identities: dict[str, _OwnedPathIdentity] = {}
        self._visible_guard_file_identities: dict[str, _OwnedPathIdentity] = {}
        self._overlay_lifecycles: dict[str, _OverlayLifecycle] = {}
        self._state_mount_lifecycles: dict[str, _StateMountLifecycle] = {}
        self._cleanup_only = False

    @classmethod
    def _attach_existing_for_cleanup(
        cls,
        *,
        scenario: RepositoryScenario,
        work_root: Path,
        task_position: int,
        setup_record: AppliedMemorySetupRecord,
        overlay_plans: tuple[WorkspaceOverlayPlan, ...],
        state_mount_plans: tuple[WorkspaceStateMountPlan, ...],
    ) -> WorkspaceManager:
        """Attach trusted WAL cleanup plans to an existing, quiescent task workspace."""

        if not isinstance(setup_record, AppliedMemorySetupRecord):
            raise ValueError("setup_record must be an AppliedMemorySetupRecord")
        manager = cls(scenario=scenario, work_root=work_root)
        manager._cleanup_only = True
        manager._attach_existing_materialized_task(task_position=task_position)
        if setup_record.coding_task_id != manager.coding_task_id:
            raise WorkspaceControlPlaneError(
                "recovered setup record belongs to a different CodingTask"
            )
        manager._hydrate_recovered_cleanup_plans(
            setup_record=setup_record,
            overlay_plans=overlay_plans,
            state_mount_plans=state_mount_plans,
        )
        return manager

    @property
    def resolved_workspace_bindings(self) -> tuple[WorkspaceOverlayBinding, ...]:
        return tuple(
            binding
            for lifecycle in self._overlay_lifecycles.values()
            if lifecycle.state is _ContributionLifecycleState.INSTALLED
            for binding in lifecycle.bindings
        )

    @property
    def unresolved_task_surface_ids(self) -> tuple[str, ...]:
        """Return prepared or installed contributions that are not proven removed."""

        return tuple(
            sorted(
                lifecycle.plan.contribution_id
                for lifecycle in (
                    *self._overlay_lifecycles.values(),
                    *self._state_mount_lifecycles.values(),
                )
                if lifecycle.state is not _ContributionLifecycleState.REMOVED
            )
        )

    @property
    def unresolved_workspace_overlay_ids(self) -> tuple[str, ...]:
        """Return workspace overlays whose task-scoped surfaces remain authoritative."""

        return tuple(
            sorted(
                lifecycle.plan.contribution_id
                for lifecycle in self._overlay_lifecycles.values()
                if lifecycle.state is not _ContributionLifecycleState.REMOVED
            )
        )

    @property
    def candidate_source(self) -> Path:
        """Return the active candidate root for execution and read-only observation."""

        return self._candidate_source()

    @property
    def task_position(self) -> int:
        """Return the active CodingTask position."""

        return self._task_position()

    @property
    def coding_task_id(self) -> str:
        """Return the active CodingTask identity."""

        if self._last_materialized is None:
            raise WorkspaceMutationError("a CodingTask workspace has not been materialized")
        return self._last_materialized.coding_task.coding_task_id

    def diagnostic_artifact_protected_targets(self) -> tuple[PurePosixPath, ...]:
        """Current reservations and declared guard targets, without reading guard bodies."""
        self._candidate_source()
        targets = tuple(target for lifecycle in self._overlay_lifecycles.values()
            for target in lifecycle.plan.target_paths)
        targets += tuple(lifecycle.plan.target_path for lifecycle in self._state_mount_lifecycles.values())
        absolute = [PurePosixPath("/workspace") / target for target in targets]
        for guard in self._scenario.guards_for_task(self.task_position):
            absolute.append(guard.evaluator_mount_path)
            if guard.repository_test is not None:
                paths = (*guard.repository_test.test_file_paths,
                    *(PurePosixPath(value.split("::", 1)[0]) for value in
                      (*guard.repository_test.fail_to_pass, *guard.repository_test.pass_to_pass)))
                absolute.extend(PurePosixPath("/workspace") / path for path in paths)
        return tuple(absolute)

    def prepare_matplotlib_diagnostic_artifacts(self, *, owner, scope, bindings):
        """Reserve an empty output mountpoint before the immutable task-entry snapshot."""
        from agent_memory_lab.execution.new_five_matplotlib_artifacts import prepare_mountpoint
        self._require_live_mode("prepare diagnostic output isolation")
        scope.require_projected_repository(self._scenario, self.coding_task_id)
        return prepare_mountpoint(owner=owner, scope=scope, task_id=self.coding_task_id,
            candidate=self._candidate_source(), bindings=bindings,
            protected_targets=self.diagnostic_artifact_protected_targets(), workspace_owner=self)

    def materialize_coding_task(self, *, task_position: int) -> MaterializedCodingTask:
        """Materialize the next task using the scenario-owned reset/continue policy."""

        self._require_live_mode("materialize a CodingTask")
        if self._last_materialized is not None:
            self.verify_ready_for_next_task()
        expected_position = (
            1
            if self._last_materialized is None
            else self._last_materialized.coding_task.position + 1
        )
        if task_position != expected_position:
            raise CodingTaskMaterializationError(
                f"expected CodingTask position {expected_position}, got {task_position}"
            )
        seed_source = None
        if (
            self._scenario.code_state_policy is CodeStatePolicy.CONTINUE
            and self._last_materialized is not None
        ):
            seed_source = self._candidate_source()
        if self._last_materialized is not None:
            self._overlay_lifecycles.clear()
            self._state_mount_lifecycles.clear()
        destination = (
            self._work_root / "coding-tasks" / f"position-{task_position}" / "materialized-task"
        )
        self._prepare_materialization_destination(destination)
        materialized = _materialize_coding_task(
            self._scenario,
            task_position=task_position,
            destination=destination,
            candidate_seed_source=seed_source,
            **({"public_repository_link_scope": self._public_repository_link_scope}
               if self._public_repository_link_scope is not None else {}),
        )
        self._last_materialized = materialized
        self._record_materialized_identities(materialized)
        return materialized

    def verify_ready_for_next_task(self) -> None:
        """Fail closed unless the completed task still has its owned canonical root."""

        self._require_live_mode("verify a task boundary")
        self._candidate_source()
        if self.unresolved_task_surface_ids:
            raise WorkspaceProtocolDivergence(
                "task-scoped workspace contributions must be removed before the next CodingTask"
            )

    def _attach_existing_materialized_task(self, *, task_position: int) -> None:
        if isinstance(task_position, bool) or not isinstance(task_position, int):
            raise ValueError("task_position must be an integer")
        try:
            coding_task = self._scenario.coding_tasks[task_position - 1]
        except (IndexError, TypeError) as error:
            raise WorkspaceControlPlaneError(
                f"cannot recover unknown CodingTask position: {task_position}"
            ) from error
        if task_position <= 0 or coding_task.position != task_position:
            raise WorkspaceControlPlaneError(
                f"cannot recover unknown CodingTask position: {task_position}"
            )
        self._validate_existing_work_root()
        root = self._work_root / "coding-tasks" / f"position-{task_position}" / "materialized-task"
        _validate_real_directories_below(root, boundary=self._work_root)
        candidate_source = root / "candidate"
        try:
            candidate_metadata = candidate_source.lstat()
        except OSError as error:
            raise WorkspaceControlPlaneError("recovered candidate root is unavailable") from error
        if stat.S_ISLNK(candidate_metadata.st_mode) or not stat.S_ISDIR(candidate_metadata.st_mode):
            raise WorkspaceControlPlaneError("recovered candidate root must be a real directory")
        specification_file = root / "coding_task/specification.md"
        try:
            specification_metadata = specification_file.lstat()
            specification = specification_file.read_text(encoding="utf-8")
        except OSError as error:
            raise WorkspaceControlPlaneError(
                "recovered CodingTask specification is unavailable"
            ) from error
        if (
            stat.S_ISLNK(specification_metadata.st_mode)
            or not stat.S_ISREG(specification_metadata.st_mode)
            or specification != coding_task.specification
        ):
            raise WorkspaceControlPlaneError("recovered CodingTask specification changed")
        visible_guards = tuple(
            guard
            for guard in self._scenario.guards_for_task(task_position)
            if guard.visibility is GuardVisibility.VISIBLE
        )
        visible_guard_root = root / "authoritative_visible_guards"
        self._last_materialized = MaterializedCodingTask(
            coding_task=coding_task,
            root=root,
            candidate_source=candidate_source,
            specification_file=specification_file,
            visible_guard_files=tuple(
                visible_guard_root / guard.guard_id / guard.source_path.name
                for guard in visible_guards
            ),
            visible_guard_root=visible_guard_root if visible_guards else None,
        )
        self._candidate_identity = _owned_path_identity(candidate_metadata)

    def _record_materialized_identities(
        self,
        materialized: MaterializedCodingTask,
    ) -> None:
        self._candidate_identity = _owned_path_identity(materialized.candidate_source.lstat())
        self._visible_guard_root_identity = None
        self._visible_guard_directory_identities.clear()
        self._visible_guard_file_identities.clear()
        root = materialized.visible_guard_root
        if root is None:
            return
        self._visible_guard_root_identity = _owned_path_identity(root.lstat())
        for guard, guard_file in zip(
            (
                guard
                for guard in self._scenario.guards_for_task(materialized.coding_task.position)
                if guard.visibility is GuardVisibility.VISIBLE
            ),
            materialized.visible_guard_files,
            strict=True,
        ):
            self._visible_guard_directory_identities[guard.guard_id] = _owned_path_identity(
                guard_file.parent.lstat()
            )
            self._visible_guard_file_identities[guard.guard_id] = _owned_path_identity(
                guard_file.lstat()
            )

    def _hydrate_recovered_cleanup_plans(
        self,
        *,
        setup_record: AppliedMemorySetupRecord,
        overlay_plans: tuple[WorkspaceOverlayPlan, ...],
        state_mount_plans: tuple[WorkspaceStateMountPlan, ...],
    ) -> None:
        # The sealed logical owner/id/path/hash shape is the cross-process
        # authority. Identities captured below only harden the live interval
        # between recovery attachment and removal; they are not hidden WAL state.
        if not isinstance(overlay_plans, tuple) or not isinstance(
            state_mount_plans,
            tuple,
        ):
            raise ValueError("recovered workspace plans must be tuples")
        entries_by_id = {entry.contribution_id: entry for entry in setup_record.entries}
        if len(entries_by_id) != len(setup_record.entries):
            raise WorkspaceControlPlaneError(
                "recovered setup record contains duplicate contribution ids"
            )
        expected_overlay_ids: set[str] = set()
        expected_mount_ids: set[str] = set()
        for entry in setup_record.entries:
            descriptor = entry.cleanup_descriptor
            if entry.integration_point is MemoryIntegrationPoint.WORKSPACE_ASSETS:
                if descriptor.resource_kind is not MemoryCleanupResourceKind.PATH:
                    raise WorkspaceControlPlaneError(
                        "recovered workspace overlay cleanup kind is invalid"
                    )
                expected_overlay_ids.add(entry.contribution_id)
            elif entry.integration_point in (
                MemoryIntegrationPoint.AGENT_INSTRUCTIONS,
                MemoryIntegrationPoint.AGENT_SKILLS,
                MemoryIntegrationPoint.AGENT_TOOLS,
                MemoryIntegrationPoint.AGENT_NATIVE_HOOKS,
            ):
                expected_kind = (
                    MemoryCleanupResourceKind.MANAGED_BLOCK
                    if entry.integration_point is MemoryIntegrationPoint.AGENT_INSTRUCTIONS
                    else MemoryCleanupResourceKind.PATH
                )
                if descriptor.resource_kind is not expected_kind:
                    raise WorkspaceControlPlaneError(
                        "recovered agent setup cleanup kind is invalid"
                    )
                expected_overlay_ids.add(entry.contribution_id)
            elif entry.integration_point is MemoryIntegrationPoint.DURABLE_STATE:
                if descriptor.resource_kind is not MemoryCleanupResourceKind.MOUNT:
                    raise WorkspaceControlPlaneError(
                        "recovered state mount cleanup kind is invalid"
                    )
                expected_mount_ids.add(entry.contribution_id)
        if {plan.contribution_id for plan in overlay_plans} != expected_overlay_ids:
            raise WorkspaceControlPlaneError(
                "recovered workspace overlay plans do not match the setup record"
            )
        if {plan.contribution_id for plan in state_mount_plans} != expected_mount_ids:
            raise WorkspaceControlPlaneError(
                "recovered state mount plans do not match the setup record"
            )
        if len(overlay_plans) != len(expected_overlay_ids) or len(state_mount_plans) != len(
            expected_mount_ids
        ):
            raise WorkspaceControlPlaneError(
                "recovered workspace cleanup plans contain duplicate ids"
            )
        for plan in overlay_plans:
            self._hydrate_recovered_overlay_plan(
                plan,
                was_applied=(
                    entries_by_id[plan.contribution_id].applied_sequence_number is not None
                ),
            )
        for plan in state_mount_plans:
            self._hydrate_recovered_state_mount_plan(plan)

    def _hydrate_recovered_overlay_plan(
        self,
        plan: WorkspaceOverlayPlan,
        *,
        was_applied: bool,
    ) -> None:
        self._validate_overlay_plan(plan)
        if plan.task_position != self._task_position():
            raise WorkspaceControlPlaneError(
                "recovered workspace overlay belongs to a different CodingTask"
            )
        self._require_new_contribution_id(plan.contribution_id)
        lifecycle = _OverlayLifecycle(
            plan=plan,
            state=(
                _ContributionLifecycleState.INSTALLED
                if was_applied
                else _ContributionLifecycleState.APPLYING
            ),
        )
        self._overlay_lifecycles[plan.contribution_id] = lifecycle
        preexisting_by_path = {file.target_path: file for file in plan.preexisting_files}
        for parent_path in plan.created_parent_paths:
            self._validate_existing_parent_chain(parent_path.parent)
            parent = self._candidate_path(parent_path)
            if not os.path.lexists(parent):
                continue
            metadata = parent.lstat()
            if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
                raise WorkspaceProtocolDivergence(
                    f"recovered overlay parent changed type: {parent_path}"
                )
            lifecycle.created_parent_paths.add(parent_path)
            lifecycle.owned_parents[parent_path] = _owned_path_identity(metadata)
        for target_path in plan.target_paths:
            self._validate_existing_parent_chain(target_path.parent)
            target = self._candidate_path(target_path)
            expected = preexisting_by_path.get(target_path)
            if expected is not None:
                metadata = _verify_preexisting_workspace_file(
                    target,
                    expected,
                    error_type=WorkspaceProtocolDivergence,
                )
                lifecycle.preexisting_targets[target_path] = _owned_path_identity(metadata)
                continue
            if not os.path.lexists(target):
                continue
            metadata = target.lstat()
            is_regular_file = not stat.S_ISLNK(metadata.st_mode) and stat.S_ISREG(metadata.st_mode)
            provisional_shape_is_unchanged = (
                is_regular_file
                and not was_applied
                and _is_provisional_readonly_mode(metadata.st_mode)
                and metadata.st_size == 0
            )
            applied_shape_is_unchanged = (
                is_regular_file
                and was_applied
                and stat.S_IMODE(metadata.st_mode) == 0o444
                and _hash_regular_file(target) == hashlib.sha256(b"").hexdigest()
            )
            if not (provisional_shape_is_unchanged or applied_shape_is_unchanged):
                raise WorkspaceProtocolDivergence(
                    f"recovered workspace overlay shape changed: {target_path}"
                )
            lifecycle.created_target_paths.add(target_path)
            if not was_applied:
                lifecycle.provisional_target_paths.add(target_path)
            lifecycle.owned_targets[target_path] = _owned_path_identity(metadata)

    def _hydrate_recovered_state_mount_plan(
        self,
        plan: WorkspaceStateMountPlan,
    ) -> None:
        self._validate_state_mount_plan(plan)
        if plan.task_position != self._task_position():
            raise WorkspaceControlPlaneError(
                "recovered state mount belongs to a different CodingTask"
            )
        self._require_new_contribution_id(plan.contribution_id)
        lifecycle = _StateMountLifecycle(
            plan=plan,
            state=_ContributionLifecycleState.APPLYING,
        )
        self._state_mount_lifecycles[plan.contribution_id] = lifecycle
        for parent_path in plan.created_parent_paths:
            self._validate_existing_parent_chain(parent_path.parent)
            parent = self._candidate_path(parent_path)
            if not os.path.lexists(parent):
                continue
            metadata = parent.lstat()
            if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
                raise WorkspaceProtocolDivergence(
                    f"recovered state mount parent changed type: {parent_path}"
                )
            lifecycle.created_parent_paths.add(parent_path)
            lifecycle.owned_parents[parent_path] = _owned_path_identity(metadata)
        try:
            self._validate_existing_parent_chain(plan.target_path.parent)
        except OSError as error:
            raise _cleanup_operation_error(
                MemoryCleanupFailureOperation.MOUNT_PARENT_OBSERVE,
                error,
            ) from None
        mount_point = self._candidate_path(plan.target_path)
        if not os.path.lexists(mount_point):
            return
        metadata = mount_point.lstat()
        if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
            raise WorkspaceProtocolDivergence("recovered memory state mount point changed type")
        try:
            with os.scandir(mount_point) as entries:
                has_entry = next(entries, None) is not None
        except OSError as error:
            raise WorkspaceProtocolDivergence(
                "recovered memory state mount point could not be observed"
            ) from error
        if has_entry:
            raise WorkspaceProtocolDivergence("recovered memory state mount point is not empty")
        lifecycle.target_created = True
        lifecycle.owned_target = _owned_path_identity(metadata)

    def prepare_workspace_overlay(
        self,
        *,
        contribution_id: str,
        target_paths: tuple[PurePosixPath, ...],
        preexisting_files: tuple[WorkspacePreexistingFile, ...] = (),
    ) -> WorkspaceOverlayPlan:
        """Reserve canonical file paths without mutating candidate content."""

        self._require_live_mode("prepare a workspace overlay")
        if not isinstance(contribution_id, str) or not contribution_id:
            raise ValueError("contribution_id must be a non-empty string")
        if not isinstance(target_paths, tuple) or not target_paths:
            raise ValueError("target_paths must be a non-empty tuple")
        if len(target_paths) != len(set(target_paths)):
            raise ValueError("workspace overlay target paths must be unique")
        if not isinstance(preexisting_files, tuple) or any(
            not isinstance(file, WorkspacePreexistingFile) for file in preexisting_files
        ):
            raise ValueError("preexisting_files must be a tuple of WorkspacePreexistingFile values")
        preexisting_by_path = {file.target_path: file for file in preexisting_files}
        if len(preexisting_by_path) != len(preexisting_files) or not set(
            preexisting_by_path
        ).issubset(target_paths):
            raise ValueError("preexisting workspace files must uniquely identify reserved targets")
        self._require_new_contribution_id(contribution_id)
        self._require_unreserved_workspace_targets(target_paths)
        created_parents: set[PurePosixPath] = set()
        for target_path in target_paths:
            destination = self._candidate_path(target_path)
            created_parents.update(self._inspect_parent_chain(target_path.parent))
            expected = preexisting_by_path.get(target_path)
            if expected is not None:
                _verify_preexisting_workspace_file(
                    destination,
                    expected,
                    error_type=WorkspaceMutationError,
                )
            elif os.path.lexists(destination):
                raise WorkspaceMutationError(
                    f"workspace overlay refuses existing path: {target_path}"
                )
        plan = WorkspaceOverlayPlan(
            contribution_id=contribution_id,
            task_position=self._task_position(),
            target_paths=target_paths,
            created_parent_paths=tuple(sorted(created_parents, key=_path_sort_key)),
            preexisting_files=preexisting_files,
        )
        self._overlay_lifecycles[contribution_id] = _OverlayLifecycle(plan=plan)
        return plan

    def install_workspace_overlay(
        self,
        plan: WorkspaceOverlayPlan,
        *,
        bindings: tuple[WorkspaceOverlayBinding, ...],
    ) -> None:
        """Create read-only mount points and register their staged immutable bytes."""

        self._require_live_mode("install a workspace overlay")
        lifecycle = self._require_overlay_lifecycle(plan, removal=False)
        if lifecycle.state is not _ContributionLifecycleState.PREPARED:
            raise WorkspaceMutationError("workspace overlay is not awaiting install")
        if not isinstance(bindings, tuple) or len(bindings) != len(plan.target_paths):
            raise WorkspaceMutationError("workspace overlay bindings do not match its plan")
        binding_targets = tuple(binding.workspace_relative_target for binding in bindings)
        if binding_targets != plan.target_paths or any(
            binding.contribution_id != plan.contribution_id for binding in bindings
        ):
            raise WorkspaceMutationError("workspace overlay bindings do not match its plan")
        candidate_source = self._candidate_source()
        for binding in bindings:
            source = binding.source_path
            try:
                metadata = source.lstat()
            except OSError as error:
                raise WorkspaceMutationError(
                    "workspace overlay source must be a regular file"
                ) from error
            if (
                stat.S_ISLNK(metadata.st_mode)
                or not stat.S_ISREG(metadata.st_mode)
                or stat.S_IMODE(metadata.st_mode) != binding.source_mode
            ):
                raise WorkspaceMutationError("workspace overlay source must be a regular file")
            resolved_source = source.resolve()
            if resolved_source == candidate_source or resolved_source.is_relative_to(
                candidate_source
            ):
                raise WorkspaceMutationError("workspace overlay source must be outside candidate")
            if not hmac.compare_digest(_hash_regular_file(source), binding.content_sha256):
                raise WorkspaceMutationError("workspace overlay source hash changed before install")
        lifecycle.state = _ContributionLifecycleState.APPLYING
        self._create_declared_parents(
            plan.created_parent_paths,
            created_parent_paths=lifecycle.created_parent_paths,
            owned_parents=lifecycle.owned_parents,
        )
        preexisting_by_path = {file.target_path: file for file in plan.preexisting_files}
        for target_path in plan.target_paths:
            self._validate_existing_parent_chain(target_path.parent)
            expected = preexisting_by_path.get(target_path)
            if expected is None:
                self._create_owned_overlay_placeholder(
                    lifecycle,
                    target_path=target_path,
                )
            else:
                metadata = _verify_preexisting_workspace_file(
                    self._candidate_path(target_path),
                    expected,
                    error_type=WorkspaceMutationError,
                )
                lifecycle.preexisting_targets[target_path] = _owned_path_identity(metadata)
        lifecycle.bindings = bindings
        lifecycle.state = _ContributionLifecycleState.INSTALLED

    def remove_workspace_overlay(
        self,
        plan: WorkspaceOverlayPlan,
        *,
        was_applied: bool,
    ) -> None:
        """Remove only unchanged overlay mount points and manager-created empty parents."""

        if type(was_applied) is not bool:
            raise ValueError("was_applied must be a bool")
        lifecycle = self._require_overlay_lifecycle(plan, removal=True)
        if lifecycle.state is _ContributionLifecycleState.REMOVED:
            return
        preexisting_paths = {expected.target_path for expected in plan.preexisting_files}
        for target_path in plan.target_paths:
            if target_path in preexisting_paths:
                continue
            self._validate_existing_parent_chain(target_path.parent)
            destination = self._candidate_path(target_path)
            if was_applied and not os.path.lexists(destination):
                raise WorkspaceProtocolDivergence(
                    f"applied workspace overlay target disappeared: {target_path}"
                )
            if was_applied and target_path not in lifecycle.created_target_paths:
                raise WorkspaceProtocolDivergence(
                    f"applied workspace overlay target ownership is unproven: " f"{target_path}"
                )
        existing_mount_points: list[Path] = []
        for expected in plan.preexisting_files:
            self._validate_existing_parent_chain(expected.target_path.parent)
            metadata = _verify_preexisting_workspace_file(
                self._candidate_path(expected.target_path),
                expected,
                error_type=WorkspaceProtocolDivergence,
            )
            identity = lifecycle.preexisting_targets.get(expected.target_path)
            if identity is not None and not _matches_owned_identity(metadata, identity):
                raise WorkspaceProtocolDivergence(
                    f"preexisting workspace overlay target identity changed: "
                    f"{expected.target_path}"
                )
        for target_path in lifecycle.created_target_paths:
            self._validate_existing_parent_chain(target_path.parent)
            destination = self._candidate_path(target_path)
            if not os.path.lexists(destination):
                continue
            try:
                metadata = destination.lstat()
            except OSError as error:
                raise WorkspaceProtocolDivergence(
                    "workspace overlay path could not be observed"
                ) from error
            mode = metadata.st_mode
            identity = lifecycle.owned_targets.get(target_path)
            is_provisional = target_path in lifecycle.provisional_target_paths
            if identity is not None and not _matches_owned_identity(metadata, identity):
                raise WorkspaceProtocolDivergence(
                    f"workspace overlay path identity changed: {target_path}"
                )
            if not stat.S_ISREG(mode) or stat.S_ISLNK(mode):
                raise WorkspaceProtocolDivergence(
                    f"workspace overlay path changed type: {target_path}"
                )
            mode_matches_owner = (
                _is_provisional_readonly_mode(mode)
                if is_provisional
                else identity is not None and stat.S_IMODE(mode) == stat.S_IMODE(identity.mode)
            )
            if not mode_matches_owner:
                raise WorkspaceProtocolDivergence(
                    f"workspace overlay mount point permissions changed: {target_path}"
                )
            content_is_unchanged = (
                metadata.st_size == 0
                if is_provisional
                else _hash_regular_file(destination) == hashlib.sha256(b"").hexdigest()
            )
            if not content_is_unchanged:
                raise WorkspaceProtocolDivergence(
                    f"workspace overlay mount point changed: {target_path}"
                )
            existing_mount_points.append(destination)
        for destination in existing_mount_points:
            destination.unlink()
            _fsync_directory(destination.parent)
        self._remove_owned_empty_parents(
            lifecycle.created_parent_paths,
            lifecycle.owned_parents,
        )
        lifecycle.bindings = ()
        lifecycle.provisional_target_paths.clear()
        lifecycle.preexisting_targets.clear()
        lifecycle.state = _ContributionLifecycleState.REMOVED

    def observe_candidate_path(self, relative_path: PurePosixPath) -> Path:
        """Return a confined canonical path for read-only observation evidence."""

        return self._candidate_path(relative_path)

    def prepare_memory_state_mount(
        self,
        *,
        contribution_id: str,
        target_path: PurePosixPath,
    ) -> WorkspaceStateMountPlan:
        """Reserve one absent canonical directory path without mutating it."""

        self._require_live_mode("prepare a memory state mount")
        if not isinstance(contribution_id, str) or not contribution_id:
            raise ValueError("contribution_id must be a non-empty string")
        mount_point = self._candidate_path(target_path)
        created_parents = self._inspect_parent_chain(target_path.parent)
        if os.path.lexists(mount_point):
            raise WorkspaceMutationError(f"memory state mount refuses existing path: {target_path}")
        self._require_new_contribution_id(contribution_id)
        self._require_unreserved_workspace_targets((target_path,))
        plan = WorkspaceStateMountPlan(
            contribution_id=contribution_id,
            task_position=self._task_position(),
            target_path=target_path,
            created_parent_paths=created_parents,
        )
        self._state_mount_lifecycles[contribution_id] = _StateMountLifecycle(plan=plan)
        return plan

    def install_memory_state_mount(self, plan: WorkspaceStateMountPlan) -> None:
        """Create an empty canonical mount point after its setup record is durable."""

        self._require_live_mode("install a memory state mount")
        lifecycle = self._require_state_mount_lifecycle(plan, removal=False)
        if lifecycle.state is not _ContributionLifecycleState.PREPARED:
            raise WorkspaceMutationError("memory state mount is not awaiting install")
        lifecycle.state = _ContributionLifecycleState.APPLYING
        self._create_declared_parents(
            plan.created_parent_paths,
            created_parent_paths=lifecycle.created_parent_paths,
            owned_parents=lifecycle.owned_parents,
        )
        self._validate_existing_parent_chain(plan.target_path.parent)
        mount_point = self._candidate_path(plan.target_path)
        if os.path.lexists(mount_point):
            raise WorkspaceMutationError("memory state mount path collided during apply")
        mount_point.mkdir()
        lifecycle.target_created = True
        lifecycle.owned_target = _owned_path_identity(mount_point.lstat())
        _fsync_directory(mount_point.parent)
        lifecycle.state = _ContributionLifecycleState.INSTALLED

    def remove_memory_state_mount(
        self,
        plan: WorkspaceStateMountPlan,
        *,
        was_applied: bool,
    ) -> None:
        """Remove only an unchanged empty canonical mount point."""

        if type(was_applied) is not bool:
            raise ValueError("was_applied must be a bool")
        lifecycle = self._require_state_mount_lifecycle(plan, removal=True)
        if lifecycle.state is _ContributionLifecycleState.REMOVED:
            if was_applied:
                raise WorkspaceProtocolDivergence("applied memory state mount point disappeared")
            return
        self._validate_existing_parent_chain(plan.target_path.parent)
        mount_point = self._candidate_path(plan.target_path)
        if was_applied and not os.path.lexists(mount_point):
            raise WorkspaceProtocolDivergence("applied memory state mount point disappeared")
        parent_permission_restore: tuple[Path, _OwnedPathIdentity, int] | None = None
        try:
            if lifecycle.target_created and os.path.lexists(mount_point):
                try:
                    metadata = mount_point.lstat()
                except OSError as error:
                    raise _cleanup_operation_error(
                        MemoryCleanupFailureOperation.MOUNT_POINT_OBSERVE,
                        error,
                    ) from None
                mode = metadata.st_mode
                if lifecycle.owned_target is not None and not _matches_owned_identity(
                    metadata,
                    lifecycle.owned_target,
                ):
                    raise WorkspaceProtocolDivergence("memory state mount point identity changed")
                if stat.S_ISLNK(mode) or not stat.S_ISDIR(mode):
                    raise WorkspaceProtocolDivergence("memory state mount point changed type")
                if lifecycle.owned_target is not None and stat.S_IMODE(mode) != stat.S_IMODE(
                    lifecycle.owned_target.mode
                ):
                    raise WorkspaceProtocolDivergence(
                        "memory state mount point permissions changed"
                    )
                try:
                    mount_point.rmdir()
                except OSError as error:
                    if error.errno in (errno.ENOTEMPTY, errno.EEXIST):
                        raise WorkspaceProtocolDivergence(
                            "memory state mount point is not empty"
                        ) from error
                    if error.errno in (errno.EACCES, errno.EPERM, errno.EROFS):
                        parent_permission_restore = (
                            self._temporarily_restore_owned_parent_write_permission(
                                plan.target_path.parent,
                                created_parent_paths=lifecycle.created_parent_paths,
                                owned_parents=lifecycle.owned_parents,
                            )
                        )
                        if parent_permission_restore is not None:
                            last_retry_error = error
                            for retry_delay in (
                                _MEMORY_STATE_MOUNT_REMOVE_RETRY_DELAYS_SECONDS
                            ):
                                time.sleep(retry_delay)
                                self._validate_memory_state_mount_remove_retry(
                                    mount_point=mount_point,
                                    owned_target=lifecycle.owned_target,
                                    parent_restore=parent_permission_restore,
                                )
                                try:
                                    mount_point.rmdir()
                                    break
                                except OSError as retry_error:
                                    if retry_error.errno in (errno.ENOTEMPTY, errno.EEXIST):
                                        raise WorkspaceProtocolDivergence(
                                            "memory state mount point is not empty"
                                        ) from retry_error
                                    if retry_error.errno not in (
                                        errno.EACCES,
                                        errno.EPERM,
                                        errno.EROFS,
                                    ):
                                        raise _cleanup_operation_error(
                                            MemoryCleanupFailureOperation.MOUNT_POINT_REMOVE,
                                            retry_error,
                                        ) from None
                                    last_retry_error = retry_error
                            else:
                                raise _cleanup_operation_error(
                                    MemoryCleanupFailureOperation.MOUNT_POINT_REMOVE,
                                    last_retry_error,
                                ) from None
                        else:
                            raise _cleanup_operation_error(
                                MemoryCleanupFailureOperation.MOUNT_POINT_REMOVE,
                                error,
                            ) from None
                    else:
                        raise _cleanup_operation_error(
                            MemoryCleanupFailureOperation.MOUNT_POINT_REMOVE,
                            error,
                        ) from None
                try:
                    _fsync_directory(mount_point.parent)
                except OSError as error:
                    raise _cleanup_operation_error(
                        MemoryCleanupFailureOperation.MOUNT_PARENT_SYNC,
                        error,
                    ) from None
            self._remove_owned_empty_parents(
                lifecycle.created_parent_paths,
                lifecycle.owned_parents,
            )
        finally:
            if parent_permission_restore is not None:
                self._restore_surviving_owned_parent_permission(parent_permission_restore)
        lifecycle.state = _ContributionLifecycleState.REMOVED

    def freeze_evaluation_snapshot(
        self,
        *,
        destination: Path,
    ) -> Path:
        """Freeze one guarded, overlay-complete, read-only evaluator submission."""

        self._require_live_mode("freeze an evaluation snapshot")
        if not isinstance(destination, Path):
            raise ValueError("destination must be a Path")
        resolved_destination = destination.resolve()
        resolved_work_root = self._work_root.resolve()
        if not resolved_destination.is_relative_to(resolved_work_root):
            raise WorkspaceMutationError(
                "evaluation snapshot destination must stay inside the run work root"
            )
        self._verify_protected_visible_guards()
        try:
            candidate_source = self._candidate_source()
        except WorkspaceProtocolDivergence:
            materialized = self._last_materialized
            if materialized is None:
                raise
            _raise_candidate_surface_divergence(
                materialized.candidate_source,
                materialized.candidate_source,
                branch=CandidateSurfaceDiagnosticBranch.CANDIDATE_ROOT,
                relative_path_observed=False,
            )
        source = candidate_source.resolve()
        if (
            resolved_destination == source
            or resolved_destination.is_relative_to(source)
            or source.is_relative_to(resolved_destination)
        ):
            raise WorkspaceMutationError(
                "evaluation snapshot destination must be disjoint from candidate"
            )
        destination = resolved_destination
        link_kwargs = ({"public_repository_link_scope": self._public_repository_link_scope}
                       if self._public_repository_link_scope is not None else {})
        unsafe_source = _first_unsafe_candidate_observation(source, **link_kwargs)
        if unsafe_source is not None:
            path, kind = unsafe_source
            _raise_candidate_surface_divergence(path, source,
                branch=CandidateSurfaceDiagnosticBranch.PRE_SNAPSHOT_SCAN,
                entry_kind=kind)
        try:
            shutil.copytree(
                source,
                destination,
                symlinks=True,
                ignore=shutil.ignore_patterns(".git"),
            )
        except shutil.SpecialFileError as error:
            _raise_candidate_surface_divergence(Path(error.args[0]), source,
                branch=CandidateSurfaceDiagnosticBranch.COPY_SPECIAL_FILE,
                entry_kind=CandidateSurfaceEntryKind.SPECIAL_FILE,
                relative_path_observed=False)
        self._merge_workspace_bindings_into_snapshot(destination)
        unsafe_snapshot = _first_unsafe_candidate_observation(destination, **link_kwargs)
        if unsafe_snapshot is not None:
            path, kind = unsafe_snapshot
            _raise_candidate_surface_divergence(path, destination,
                branch=CandidateSurfaceDiagnosticBranch.POST_SNAPSHOT_SCAN,
                entry_kind=kind)
        for path in (destination, *destination.rglob("*")):
            if path.is_symlink() and self._public_repository_link_scope is not None:
                continue
            mode = stat.S_IMODE(path.stat().st_mode)
            mode_without_writes = mode & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH)
            if path.is_dir():
                path.chmod(mode_without_writes | stat.S_IRUSR | stat.S_IXUSR)
            else:
                path.chmod(mode_without_writes | stat.S_IRUSR)
        return destination

    def _verify_protected_visible_guards(self) -> None:
        materialized = self._last_materialized
        if materialized is None:
            raise WorkspaceMutationError("a CodingTask workspace has not been materialized")
        visible_guards = tuple(
            guard
            for guard in self._scenario.guards_for_task(materialized.coding_task.position)
            if guard.visibility is GuardVisibility.VISIBLE
        )
        root = materialized.visible_guard_root
        root_identity = self._visible_guard_root_identity
        if root is None or root_identity is None:
            if visible_guards:
                _raise_visible_guard_divergence("protected visible guard root is unavailable")
            return
        try:
            root_metadata = root.lstat()
        except OSError:
            _raise_visible_guard_divergence("protected visible guard root is unavailable")
        if (
            stat.S_ISLNK(root_metadata.st_mode)
            or not stat.S_ISDIR(root_metadata.st_mode)
            or not _matches_owned_identity(root_metadata, root_identity)
            or stat.S_IMODE(root_metadata.st_mode) != stat.S_IMODE(root_identity.mode)
        ):
            _raise_visible_guard_divergence(
                "protected visible guard root identity or permissions changed"
            )
        for guard in visible_guards:
            guard_directory = root / guard.guard_id
            target = guard_directory / guard.source_path.name
            directory_identity = self._visible_guard_directory_identities.get(guard.guard_id)
            file_identity = self._visible_guard_file_identities.get(guard.guard_id)
            try:
                directory_metadata = guard_directory.lstat()
                target_metadata = target.lstat()
            except OSError:
                _raise_visible_guard_divergence(
                    f"protected visible guard is unavailable: {guard.guard_id}"
                )
            if (
                directory_identity is None
                or file_identity is None
                or stat.S_ISLNK(directory_metadata.st_mode)
                or not stat.S_ISDIR(directory_metadata.st_mode)
                or not _matches_owned_identity(directory_metadata, directory_identity)
                or stat.S_IMODE(directory_metadata.st_mode) != stat.S_IMODE(directory_identity.mode)
                or stat.S_ISLNK(target_metadata.st_mode)
                or not stat.S_ISREG(target_metadata.st_mode)
                or not _matches_owned_identity(target_metadata, file_identity)
                or stat.S_IMODE(target_metadata.st_mode) != stat.S_IMODE(file_identity.mode)
            ):
                _raise_visible_guard_divergence(
                    f"protected visible guard identity changed: {guard.guard_id}"
                )
            try:
                actual_hash = _hash_regular_file(target)
            except OSError:
                _raise_visible_guard_divergence(
                    f"protected visible guard is unavailable: {guard.guard_id}"
                )
            if not hmac.compare_digest(actual_hash, guard.content_sha256):
                _raise_visible_guard_divergence(
                    f"protected visible guard hash changed: {guard.guard_id}"
                )

    def _merge_workspace_bindings_into_snapshot(
        self,
        snapshot: Path,
    ) -> None:
        candidate_source = self._candidate_source()
        for binding in self.resolved_workspace_bindings:
            candidate_target = candidate_source.joinpath(*binding.workspace_relative_target.parts)
            snapshot_target = snapshot.joinpath(*binding.workspace_relative_target.parts)
            staged_source = binding.source_path
            diagnostic_branch = CandidateSurfaceDiagnosticBranch.OVERLAY_CANDIDATE_TARGET
            diagnostic_kind = CandidateSurfaceEntryKind.UNAVAILABLE
            try:
                candidate_metadata = candidate_target.lstat()
                diagnostic_kind = _candidate_surface_entry_kind(candidate_metadata.st_mode)
                diagnostic_branch = CandidateSurfaceDiagnosticBranch.OVERLAY_SNAPSHOT_TARGET
                snapshot_metadata = snapshot_target.lstat()
                diagnostic_branch = CandidateSurfaceDiagnosticBranch.OVERLAY_STAGED_SOURCE
                staged_metadata = staged_source.lstat()
                diagnostic_branch = CandidateSurfaceDiagnosticBranch.OVERLAY_BINDING_VALIDATION
                lifecycle = self._overlay_lifecycles[binding.contribution_id]
                preexisting_by_path = {
                    file.target_path: file for file in lifecycle.plan.preexisting_files
                }
                preexisting = preexisting_by_path.get(binding.workspace_relative_target)
                diagnostic_branch = CandidateSurfaceDiagnosticBranch.OVERLAY_CANDIDATE_TARGET
                if stat.S_ISLNK(candidate_metadata.st_mode) or not stat.S_ISREG(
                    candidate_metadata.st_mode
                ):
                    raise OSError("workspace overlay candidate target changed")
                diagnostic_branch = CandidateSurfaceDiagnosticBranch.OVERLAY_SNAPSHOT_TARGET
                if stat.S_ISLNK(snapshot_metadata.st_mode) or not stat.S_ISREG(
                    snapshot_metadata.st_mode
                ):
                    raise OSError("workspace overlay snapshot target changed")
                diagnostic_branch = CandidateSurfaceDiagnosticBranch.OVERLAY_STAGED_SOURCE
                if (
                    stat.S_ISLNK(staged_metadata.st_mode)
                    or not stat.S_ISREG(staged_metadata.st_mode)
                    or stat.S_IMODE(staged_metadata.st_mode) != binding.source_mode
                ):
                    raise OSError("workspace overlay staged source changed")
                if preexisting is None:
                    diagnostic_branch = CandidateSurfaceDiagnosticBranch.OVERLAY_PLACEHOLDER
                    owned_identity = lifecycle.owned_targets[binding.workspace_relative_target]
                    if (
                        not _matches_owned_identity(candidate_metadata, owned_identity)
                        or candidate_metadata.st_size != 0
                        or stat.S_IMODE(candidate_metadata.st_mode)
                        != stat.S_IMODE(owned_identity.mode)
                        or snapshot_metadata.st_size != 0
                    ):
                        raise OSError("workspace overlay placeholder changed")
                else:
                    diagnostic_branch = CandidateSurfaceDiagnosticBranch.OVERLAY_PREEXISTING
                    preexisting_identity = lifecycle.preexisting_targets[
                        binding.workspace_relative_target
                    ]
                    if (
                        not _matches_owned_identity(
                            candidate_metadata,
                            preexisting_identity,
                        )
                        or stat.S_IMODE(candidate_metadata.st_mode) != preexisting.mode
                        or stat.S_IMODE(snapshot_metadata.st_mode) != preexisting.mode
                        or _hash_regular_file(candidate_target) != preexisting.content_sha256
                        or _hash_regular_file(snapshot_target) != preexisting.content_sha256
                    ):
                        raise OSError("preexisting workspace overlay target changed")
                diagnostic_branch = CandidateSurfaceDiagnosticBranch.OVERLAY_STAGED_SOURCE
                content = _read_regular_file(staged_source)
            except (KeyError, OSError):
                _raise_candidate_surface_divergence(
                    candidate_target,
                    candidate_source,
                    branch=diagnostic_branch,
                    entry_kind=diagnostic_kind,
                )
            if not hmac.compare_digest(
                hashlib.sha256(content).hexdigest(),
                binding.content_sha256,
            ):
                _raise_candidate_surface_divergence(
                    candidate_target,
                    candidate_source,
                    branch=CandidateSurfaceDiagnosticBranch.OVERLAY_CONTENT_HASH,
                    entry_kind=diagnostic_kind,
                )
            snapshot_target.chmod(stat.S_IMODE(snapshot_metadata.st_mode) | stat.S_IWUSR)
            snapshot_target.write_bytes(content)

    def _candidate_source(self) -> Path:
        if self._last_materialized is None:
            raise WorkspaceMutationError("a CodingTask workspace has not been materialized")
        candidate_source = self._last_materialized.candidate_source
        identity = self._candidate_identity
        try:
            metadata = candidate_source.lstat()
        except OSError as error:
            raise WorkspaceProtocolDivergence(
                "canonical candidate root could not be observed"
            ) from error
        if (
            identity is None
            or stat.S_ISLNK(metadata.st_mode)
            or not stat.S_ISDIR(metadata.st_mode)
            or not _matches_owned_identity(metadata, identity)
        ):
            raise WorkspaceProtocolDivergence("canonical candidate root identity or type changed")
        return candidate_source

    def _task_position(self) -> int:
        if self._last_materialized is None:
            raise WorkspaceMutationError("a CodingTask workspace has not been materialized")
        return self._last_materialized.coding_task.position

    def _candidate_path(self, relative_path: PurePosixPath) -> Path:
        validate_strict_relative_path("workspace relative path", relative_path)
        return self._candidate_source().joinpath(*relative_path.parts)

    def _inspect_parent_chain(
        self,
        relative_parent: PurePosixPath,
    ) -> tuple[PurePosixPath, ...]:
        if str(relative_parent) == ".":
            return ()
        validate_strict_relative_path("workspace parent path", relative_parent)
        missing: list[PurePosixPath] = []
        current = self._candidate_source()
        current_relative = PurePosixPath()
        for part in relative_parent.parts:
            current /= part
            current_relative /= part
            if not os.path.lexists(current):
                missing.append(current_relative)
                continue
            mode = current.lstat().st_mode
            if stat.S_ISLNK(mode) or not stat.S_ISDIR(mode):
                raise WorkspaceMutationError(
                    f"workspace parent must be a real directory: {current_relative}"
                )
        return tuple(missing)

    def _validate_existing_parent_chain(self, relative_parent: PurePosixPath) -> None:
        if str(relative_parent) == ".":
            return
        current = self._candidate_source()
        current_relative = PurePosixPath()
        for part in relative_parent.parts:
            current /= part
            current_relative /= part
            if not os.path.lexists(current):
                return
            mode = current.lstat().st_mode
            if stat.S_ISLNK(mode) or not stat.S_ISDIR(mode):
                raise WorkspaceProtocolDivergence(
                    f"workspace parent must remain a real directory: {current_relative}"
                )

    def _create_declared_parents(
        self,
        created_parents: tuple[PurePosixPath, ...],
        *,
        created_parent_paths: set[PurePosixPath],
        owned_parents: dict[PurePosixPath, _OwnedPathIdentity],
    ) -> None:
        declared = set(created_parents)
        for relative_parent in sorted(created_parents, key=_path_sort_key):
            self._validate_existing_parent_chain(relative_parent.parent)
            parent = self._candidate_path(relative_parent)
            if os.path.lexists(parent):
                identity = owned_parents.get(relative_parent)
                metadata = parent.lstat()
                if (
                    relative_parent not in created_parent_paths
                    or stat.S_ISLNK(metadata.st_mode)
                    or not stat.S_ISDIR(metadata.st_mode)
                    or (identity is not None and not _matches_owned_identity(metadata, identity))
                ):
                    raise WorkspaceMutationError(
                        f"workspace path appeared after prepare: {relative_parent}"
                    )
                if identity is None:
                    owned_parents[relative_parent] = _owned_path_identity(metadata)
                continue
            ancestor = relative_parent.parent
            if (
                str(ancestor) != "."
                and ancestor in declared
                and ancestor not in created_parent_paths
            ):
                raise WorkspaceMutationError("workspace parents must be created in depth order")
            parent.mkdir()
            created_parent_paths.add(relative_parent)
            owned_parents[relative_parent] = _owned_path_identity(parent.lstat())
            _fsync_directory(parent.parent)

    def _create_owned_overlay_placeholder(
        self,
        lifecycle: _OverlayLifecycle,
        *,
        target_path: PurePosixPath,
    ) -> None:
        destination = self._candidate_path(target_path)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        try:
            descriptor = os.open(destination, flags, 0o444)
        except FileExistsError as error:
            raise WorkspaceMutationError("workspace overlay path collided during apply") from error
        lifecycle.created_target_paths.add(target_path)
        lifecycle.provisional_target_paths.add(target_path)
        try:
            os.fchmod(descriptor, 0o444)
            lifecycle.owned_targets[target_path] = _owned_path_identity(os.fstat(descriptor))
            lifecycle.provisional_target_paths.remove(target_path)
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        _fsync_directory(destination.parent)

    def _prepare_materialization_destination(self, destination: Path) -> None:
        self._validate_control_root_separation()
        if not os.path.lexists(self._work_root):
            self._work_root.mkdir(parents=True)
            _fsync_directory(self._work_root.parent)
        else:
            metadata = self._work_root.lstat()
            if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
                raise WorkspaceControlPlaneError(
                    "the run work root itself must be a real directory"
                )
        _ensure_real_directories_below(
            destination.parent,
            boundary=self._work_root,
        )
        if os.path.lexists(destination):
            raise WorkspaceControlPlaneError(f"destination already exists: {destination}")

    def _validate_control_root_separation(self) -> None:
        if self._work_root_is_symlink:
            raise WorkspaceControlPlaneError("the run work root itself must be a real directory")
        scenario_root = self._scenario.bundle_root.resolve()
        if _paths_overlap(self._work_root, scenario_root):
            raise WorkspaceControlPlaneError(
                "the run work root and immutable scenario bundle must be disjoint"
            )

    def _validate_existing_work_root(self) -> None:
        self._validate_control_root_separation()
        try:
            metadata = self._work_root.lstat()
        except OSError as error:
            raise WorkspaceControlPlaneError(
                "the recovered run work root is unavailable"
            ) from error
        if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
            raise WorkspaceControlPlaneError("the recovered run work root must be a real directory")

    def _require_live_mode(self, action: str) -> None:
        if self._cleanup_only:
            raise WorkspaceControlPlaneError(f"a cleanup-only WorkspaceManager cannot {action}")

    def _remove_owned_empty_parents(
        self,
        created_parent_paths: set[PurePosixPath],
        owned_parents: dict[PurePosixPath, _OwnedPathIdentity],
    ) -> None:
        for relative_parent in sorted(
            created_parent_paths,
            key=_path_sort_key,
            reverse=True,
        ):
            parent = self._candidate_path(relative_parent)
            if not os.path.lexists(parent):
                continue
            try:
                metadata = parent.lstat()
            except OSError as error:
                raise _cleanup_operation_error(
                    MemoryCleanupFailureOperation.OWNED_PARENT_OBSERVE,
                    error,
                ) from None
            mode = metadata.st_mode
            identity = owned_parents.get(relative_parent)
            if identity is not None and not _matches_owned_identity(metadata, identity):
                raise WorkspaceProtocolDivergence(
                    f"workspace owned parent identity changed: {relative_parent}"
                )
            if stat.S_ISLNK(mode) or not stat.S_ISDIR(mode):
                raise WorkspaceProtocolDivergence(
                    f"workspace overlay owned parent changed type: {relative_parent}"
                )
            try:
                parent.rmdir()
            except OSError as error:
                if error.errno in (errno.ENOTEMPTY, errno.EEXIST):
                    continue
                raise _cleanup_operation_error(
                    MemoryCleanupFailureOperation.OWNED_PARENT_REMOVE,
                    error,
                ) from None
            try:
                _fsync_directory(parent.parent)
            except OSError as error:
                raise _cleanup_operation_error(
                    MemoryCleanupFailureOperation.OWNED_PARENT_SYNC,
                    error,
                ) from None

    def _temporarily_restore_owned_parent_write_permission(
        self,
        relative_parent: PurePosixPath,
        *,
        created_parent_paths: set[PurePosixPath],
        owned_parents: dict[PurePosixPath, _OwnedPathIdentity],
    ) -> tuple[Path, _OwnedPathIdentity, int] | None:
        if str(relative_parent) == ".":
            identity = self._candidate_identity
            parent = self._candidate_source()
        else:
            identity = (
                owned_parents.get(relative_parent)
                if relative_parent in created_parent_paths
                else None
            )
            if identity is None:
                identity = self._shared_owned_parent_identity(relative_parent)
            parent = self._candidate_path(relative_parent)
        if identity is None:
            return None
        try:
            metadata = parent.lstat()
        except OSError:
            return None
        if (
            stat.S_ISLNK(metadata.st_mode)
            or not stat.S_ISDIR(metadata.st_mode)
            or not _matches_owned_identity(metadata, identity)
        ):
            raise WorkspaceProtocolDivergence("memory state mount parent identity or type changed")
        original_mode = stat.S_IMODE(metadata.st_mode)
        cleanup_mode = original_mode | stat.S_IWUSR | stat.S_IXUSR
        if cleanup_mode != original_mode:
            try:
                parent.chmod(cleanup_mode)
            except OSError:
                return None
        return parent, identity, original_mode

    @staticmethod
    def _validate_memory_state_mount_remove_retry(
        *,
        mount_point: Path,
        owned_target: _OwnedPathIdentity | None,
        parent_restore: tuple[Path, _OwnedPathIdentity, int],
    ) -> None:
        """Revalidate owned mount and parent identities before a delayed retry."""

        if not os.path.lexists(mount_point):
            raise WorkspaceProtocolDivergence(
                "memory state mount point disappeared during cleanup retry"
            )
        try:
            metadata = mount_point.lstat()
        except OSError as error:
            raise _cleanup_operation_error(
                MemoryCleanupFailureOperation.MOUNT_POINT_OBSERVE,
                error,
            ) from None
        if (
            owned_target is None
            or not _matches_owned_identity(metadata, owned_target)
            or stat.S_ISLNK(metadata.st_mode)
            or not stat.S_ISDIR(metadata.st_mode)
            or stat.S_IMODE(metadata.st_mode) != stat.S_IMODE(owned_target.mode)
        ):
            raise WorkspaceProtocolDivergence(
                "memory state mount point identity, type, or permissions changed"
            )
        parent, parent_identity, _original_mode = parent_restore
        try:
            parent_metadata = parent.lstat()
        except OSError as error:
            raise _cleanup_operation_error(
                MemoryCleanupFailureOperation.MOUNT_PARENT_OBSERVE,
                error,
            ) from None
        if (
            stat.S_ISLNK(parent_metadata.st_mode)
            or not stat.S_ISDIR(parent_metadata.st_mode)
            or not _matches_owned_identity(parent_metadata, parent_identity)
        ):
            raise WorkspaceProtocolDivergence(
                "memory state mount parent identity or type changed during cleanup retry"
            )

    def _shared_owned_parent_identity(
        self,
        relative_parent: PurePosixPath,
    ) -> _OwnedPathIdentity | None:
        identities = {
            identity
            for lifecycle in (
                *self._overlay_lifecycles.values(),
                *self._state_mount_lifecycles.values(),
            )
            if relative_parent in lifecycle.created_parent_paths
            if (identity := lifecycle.owned_parents.get(relative_parent)) is not None
        }
        if not identities:
            return None
        if len(identities) != 1:
            raise WorkspaceProtocolDivergence(
                "memory state mount parent ownership records diverged"
            )
        return next(iter(identities))

    @staticmethod
    def _restore_surviving_owned_parent_permission(
        restore: tuple[Path, _OwnedPathIdentity, int],
    ) -> None:
        parent, identity, original_mode = restore
        if not os.path.lexists(parent):
            return
        try:
            metadata = parent.lstat()
            if (
                stat.S_ISLNK(metadata.st_mode)
                or not stat.S_ISDIR(metadata.st_mode)
                or not _matches_owned_identity(metadata, identity)
            ):
                raise WorkspaceProtocolDivergence(
                    "memory state mount parent identity or type changed during cleanup"
                )
            parent.chmod(original_mode)
        except WorkspaceProtocolDivergence:
            raise
        except OSError as error:
            raise _cleanup_operation_error(
                MemoryCleanupFailureOperation.OWNED_PARENT_PERMISSION_RESTORE,
                error,
            ) from None

    @staticmethod
    def _validate_overlay_plan(plan: WorkspaceOverlayPlan) -> None:
        if not isinstance(plan, WorkspaceOverlayPlan):
            raise ValueError("plan must be a WorkspaceOverlayPlan")
        if not isinstance(plan.contribution_id, str) or not plan.contribution_id:
            raise ValueError("workspace overlay contribution_id must be non-empty")
        if not isinstance(plan.target_paths, tuple) or not plan.target_paths:
            raise ValueError("workspace overlay target paths must be a non-empty tuple")
        if len(plan.target_paths) != len(set(plan.target_paths)):
            raise ValueError("workspace overlay target paths must be unique")
        if (
            isinstance(plan.task_position, bool)
            or not isinstance(plan.task_position, int)
            or plan.task_position <= 0
        ):
            raise ValueError("workspace overlay task_position must be positive")
        for target_path in plan.target_paths:
            validate_strict_relative_path("workspace relative path", target_path)
        if not isinstance(plan.created_parent_paths, tuple) or len(
            plan.created_parent_paths
        ) != len(set(plan.created_parent_paths)):
            raise ValueError("workspace overlay parent paths must be a unique tuple")
        for parent_path in plan.created_parent_paths:
            validate_strict_relative_path("workspace parent path", parent_path)
            if not any(
                parent_path != target_path and target_path.is_relative_to(parent_path)
                for target_path in plan.target_paths
            ):
                raise ValueError("workspace overlay parent paths must be target ancestors")
        if not isinstance(plan.preexisting_files, tuple) or any(
            not isinstance(file, WorkspacePreexistingFile) for file in plan.preexisting_files
        ):
            raise ValueError("workspace overlay preexisting files must be an immutable tuple")
        preexisting_paths = tuple(file.target_path for file in plan.preexisting_files)
        if len(preexisting_paths) != len(set(preexisting_paths)) or not set(
            preexisting_paths
        ).issubset(plan.target_paths):
            raise ValueError("workspace overlay preexisting files must uniquely identify targets")

    @staticmethod
    def _validate_state_mount_plan(plan: WorkspaceStateMountPlan) -> None:
        if not isinstance(plan, WorkspaceStateMountPlan):
            raise ValueError("plan must be a WorkspaceStateMountPlan")
        if not isinstance(plan.contribution_id, str) or not plan.contribution_id:
            raise ValueError("memory state mount contribution_id must be non-empty")
        if (
            isinstance(plan.task_position, bool)
            or not isinstance(plan.task_position, int)
            or plan.task_position <= 0
        ):
            raise ValueError("memory state mount task_position must be positive")
        validate_strict_relative_path("workspace relative path", plan.target_path)
        if not isinstance(plan.created_parent_paths, tuple) or len(
            plan.created_parent_paths
        ) != len(set(plan.created_parent_paths)):
            raise ValueError("memory state mount parent paths must be a unique tuple")
        for parent_path in plan.created_parent_paths:
            validate_strict_relative_path("workspace parent path", parent_path)
            if parent_path == plan.target_path or not plan.target_path.is_relative_to(parent_path):
                raise ValueError("memory state mount parent paths must be target ancestors")

    def _require_new_contribution_id(self, contribution_id: str) -> None:
        if (
            contribution_id in self._overlay_lifecycles
            or contribution_id in self._state_mount_lifecycles
        ):
            raise WorkspaceMutationError(
                f"workspace contribution is already prepared: {contribution_id}"
            )

    def _require_unreserved_workspace_targets(
        self,
        target_paths: tuple[PurePosixPath, ...],
    ) -> None:
        reserved_paths = tuple(
            target
            for lifecycle in self._overlay_lifecycles.values()
            for target in lifecycle.plan.target_paths
        ) + tuple(lifecycle.plan.target_path for lifecycle in self._state_mount_lifecycles.values())
        if any(
            first == second or first in second.parents or second in first.parents
            for first in reserved_paths
            for second in target_paths
        ):
            raise WorkspaceMutationError(
                "workspace contribution target overlaps an existing reservation"
            )

    def _require_overlay_lifecycle(
        self,
        plan: WorkspaceOverlayPlan,
        *,
        removal: bool,
    ) -> _OverlayLifecycle:
        self._validate_overlay_plan(plan)
        lifecycle = self._overlay_lifecycles.get(plan.contribution_id)
        if lifecycle is None or lifecycle.plan != plan:
            error_type = WorkspaceProtocolDivergence if removal else WorkspaceMutationError
            raise error_type("workspace overlay plan was not prepared by this manager")
        if plan.task_position != self._task_position():
            error_type = WorkspaceProtocolDivergence if removal else WorkspaceMutationError
            raise error_type("workspace overlay plan belongs to a different CodingTask")
        return lifecycle

    def _require_state_mount_lifecycle(
        self,
        plan: WorkspaceStateMountPlan,
        *,
        removal: bool,
    ) -> _StateMountLifecycle:
        self._validate_state_mount_plan(plan)
        lifecycle = self._state_mount_lifecycles.get(plan.contribution_id)
        if lifecycle is None or lifecycle.plan != plan:
            error_type = WorkspaceProtocolDivergence if removal else WorkspaceMutationError
            raise error_type("memory state mount plan was not prepared by this manager")
        if plan.task_position != self._task_position():
            error_type = WorkspaceProtocolDivergence if removal else WorkspaceMutationError
            raise error_type("memory state mount plan belongs to a different CodingTask")
        return lifecycle


def _materialize_coding_task(
    scenario: RepositoryScenario,
    *,
    task_position: int,
    destination: Path,
    candidate_seed_source: Path | None = None,
    public_repository_link_scope=None,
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
    if coding_task.repository_source is None and os.path.lexists(repository_source / ".git"):
        raise CodingTaskMaterializationError(
            "the scenario repository cannot provide harness-owned Git metadata"
        )
    seed_source = repository_source if candidate_seed_source is None else candidate_seed_source
    seed_error = (
        CodingTaskMaterializationError
        if candidate_seed_source is None
        else WorkspaceProtocolDivergence
    )
    if coding_task.repository_source is None or candidate_seed_source is not None:
        if seed_source.is_symlink() or not seed_source.is_dir():
            raise seed_error("candidate seed must be a real directory")
        if candidate_seed_source is not None:
            _require_real_git_directory(seed_source, error_type=WorkspaceProtocolDivergence)
        for path in seed_source.rglob("*"):
            if path.is_symlink() and public_repository_link_scope is not None:
                public_repository_link_scope.validate_public_link(seed_source, path)
                continue
            if path.is_symlink() or not (path.is_dir() or path.is_file()):
                raise seed_error(
                    "candidate seed cannot contain symlinks or special files: "
                    f"{path.relative_to(seed_source)}"
                )

    visible_guards = []
    for guard in scenario.guards_for_task(task_position):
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

    if os.path.lexists(destination):
        raise WorkspaceControlPlaneError(f"destination already exists: {destination}")
    root = destination
    try:
        root.mkdir()
    except FileExistsError as error:
        raise WorkspaceControlPlaneError(f"destination already exists: {destination}") from error
    _fsync_directory(root.parent)
    candidate_source = root / "candidate"
    if coding_task.repository_source is not None and candidate_seed_source is None:
        _materialize_repository_bundle(
            scenario=scenario,
            task=coding_task,
            candidate_source=candidate_source,
            **({"public_repository_link_scope": public_repository_link_scope}
               if public_repository_link_scope is not None else {}),
        )
    else:
        shutil.copytree(seed_source, candidate_source,
                        **({"symlinks": True} if public_repository_link_scope is not None else {}))
    _make_candidate_writable(candidate_source,
        **({"public_repository_link_scope": public_repository_link_scope}
           if public_repository_link_scope is not None else {}))
    if candidate_seed_source is None:
        _initialize_canonical_git_repository(candidate_source)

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


def _materialize_repository_bundle(*, scenario, task, candidate_source: Path,
                                   public_repository_link_scope=None) -> None:
    source = task.repository_source
    if source is None:
        raise CodingTaskMaterializationError("task repository source is unavailable")
    lexical_bundle = scenario.bundle_root / Path(*source.bundle_path.parts)
    bundle = lexical_bundle.resolve()
    if bundle != lexical_bundle or not bundle.is_relative_to(scenario.bundle_root):
        raise CodingTaskMaterializationError("repository bundle escaped the scenario")
    git_executable = shutil.which("git", path=os.defpath)
    if git_executable is None:
        raise CodingTaskMaterializationError("Git is required to materialize a repository bundle")
    control_home = candidate_source.parent / "bundle-git-control-home"
    control_home.mkdir(mode=0o700)
    environment = {
        "PATH": os.defpath,
        "HOME": str(control_home),
        "XDG_CONFIG_HOME": str(control_home / "xdg"),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_TERMINAL_PROMPT": "0",
        "LC_ALL": "C",
        "TZ": "UTC",
    }
    verified_bundle = control_home / "verified-repository.bundle"
    try:
        _copy_verified_regular_file(
            bundle,
            verified_bundle,
            expected_sha256=source.content_sha256,
        )
    except OSError as error:
        raise CodingTaskMaterializationError(
            "repository bundle changed after scenario validation"
        ) from error
    commands = (
        (
            git_executable,
            "clone",
            "--quiet",
            "--no-checkout",
            "--no-local",
            str(verified_bundle),
            str(candidate_source),
        ),
        (
            git_executable,
            "-C",
            str(candidate_source),
            "checkout",
            "--quiet",
            "--detach",
            source.revision,
        ),
    )
    for command in commands:
        try:
            completed = subprocess.run(
                command,
                env=environment,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                check=False,
                timeout=120,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise CodingTaskMaterializationError(
                "failed to materialize the task repository bundle"
            ) from error
        if completed.returncode != 0:
            raise CodingTaskMaterializationError("failed to materialize the task repository bundle")
    if public_repository_link_scope is None:
        _dereference_internal_repository_symlinks(candidate_source)
    for path in candidate_source.rglob("*"):
        if path.is_symlink() and public_repository_link_scope is not None:
            public_repository_link_scope.validate_public_link(candidate_source, path)
            continue
        if path.is_symlink() or not (path.is_dir() or path.is_file()):
            raise CodingTaskMaterializationError(
                "repository bundle produced a symlink or special file: "
                f"{path.relative_to(candidate_source)}"
            )
    shutil.rmtree(candidate_source / ".git")


def _dereference_internal_repository_symlinks(candidate_source: Path) -> None:
    """Replace safe in-tree file links before the candidate becomes agent-visible."""

    root = candidate_source.resolve()
    for path in candidate_source.rglob("*"):
        try:
            metadata = path.lstat()
        except OSError as error:
            raise CodingTaskMaterializationError(
                "repository bundle path became unavailable during materialization"
            ) from error
        if not stat.S_ISLNK(metadata.st_mode):
            continue
        try:
            raw_target = os.readlink(path)
            if Path(raw_target).is_absolute():
                raise CodingTaskMaterializationError(
                    "repository bundle symlink must stay inside the candidate"
                )
            target = (path.parent / raw_target).resolve(strict=True)
            if not target.is_relative_to(root):
                raise CodingTaskMaterializationError(
                    "repository bundle symlink must stay inside the candidate"
                )
            target_metadata = target.lstat()
            if not stat.S_ISREG(target_metadata.st_mode):
                raise CodingTaskMaterializationError(
                    "repository bundle symlink must resolve to a regular file"
                )
            content = target.read_bytes()
            path.unlink()
            path.write_bytes(content)
            path.chmod(0o755 if target_metadata.st_mode & 0o111 else 0o644)
        except CodingTaskMaterializationError:
            raise
        except (OSError, RuntimeError) as error:
            raise CodingTaskMaterializationError(
                "repository bundle symlink could not be dereferenced safely"
            ) from error


def _make_candidate_writable(candidate_source: Path, *, public_repository_link_scope=None) -> None:
    for path in (candidate_source, *candidate_source.rglob("*")):
        if path.is_symlink() and public_repository_link_scope is not None:
            public_repository_link_scope.validate_public_link(candidate_source, path)
            continue
        mode = stat.S_IMODE(path.stat().st_mode)
        if path.is_dir():
            path.chmod(mode | stat.S_IRUSR | stat.S_IWUSR | stat.S_IXUSR)
        else:
            path.chmod(mode | stat.S_IRUSR | stat.S_IWUSR)


def _require_real_git_directory(
    candidate_source: Path,
    *,
    error_type: (
        type[CodingTaskMaterializationError]
        | type[WorkspaceControlPlaneError]
        | type[WorkspaceProtocolDivergence]
    ),
) -> None:
    git_directory = candidate_source / ".git"
    try:
        metadata = git_directory.lstat()
    except OSError as error:
        raise error_type("candidate Git metadata is unavailable") from error
    if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
        raise error_type("candidate Git metadata must remain a real directory")


def _initialize_canonical_git_repository(candidate_source: Path) -> None:
    git_executable = shutil.which("git", path=os.defpath)
    if git_executable is None:
        raise WorkspaceControlPlaneError(
            "Git is required to materialize a canonical candidate workspace"
        )
    control_home = candidate_source.parent / "git-control-home"
    control_home.mkdir(mode=0o700)
    environment = {
        "PATH": os.defpath,
        "HOME": str(control_home),
        "XDG_CONFIG_HOME": str(control_home / "xdg"),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_ATTR_NOSYSTEM": "1",
        "GIT_CEILING_DIRECTORIES": str(candidate_source.parent),
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_AUTHOR_NAME": "Agent Memory Lab",
        "GIT_AUTHOR_EMAIL": "benchmark-agent@agent-memory-lab.invalid",
        "GIT_AUTHOR_DATE": "2000-01-01T00:00:00+00:00",
        "GIT_COMMITTER_NAME": "Agent Memory Lab",
        "GIT_COMMITTER_EMAIL": "benchmark-agent@agent-memory-lab.invalid",
        "GIT_COMMITTER_DATE": "2000-01-01T00:00:00+00:00",
        "LC_ALL": "C",
        "TZ": "UTC",
    }
    commands = (
        (
            git_executable,
            "init",
            "--quiet",
            "--initial-branch=agent-memory-lab",
            "--template=",
        ),
        (
            git_executable,
            "config",
            "--local",
            "gc.auto",
            "0",
        ),
        (
            git_executable,
            "config",
            "--local",
            "maintenance.auto",
            "false",
        ),
        (
            git_executable,
            "-c",
            "core.autocrlf=false",
            "-c",
            "core.filemode=true",
            "add",
            "--all",
        ),
        (
            git_executable,
            "-c",
            "user.name=Agent Memory Lab",
            "-c",
            "user.email=benchmark-agent@agent-memory-lab.invalid",
            "-c",
            "commit.gpgSign=false",
            "commit",
            "--quiet",
            "--no-verify",
            "--allow-empty",
            "--message",
            "Agent Memory Lab baseline",
        ),
    )
    for command in commands:
        try:
            completed = subprocess.run(
                command,
                cwd=candidate_source,
                env=environment,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                check=False,
                timeout=30,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise WorkspaceControlPlaneError(
                "failed to create the isolated candidate Git baseline"
            ) from error
        if completed.returncode != 0:
            raise WorkspaceControlPlaneError("failed to create the isolated candidate Git baseline")
    _require_real_git_directory(
        candidate_source,
        error_type=WorkspaceControlPlaneError,
    )


def _ensure_real_directories_below(directory: Path, *, boundary: Path) -> None:
    """Create internal control directories without following symlinks below boundary."""

    try:
        relative_directory = directory.relative_to(boundary)
    except ValueError as error:
        raise WorkspaceControlPlaneError(
            "materialization destination must stay inside the run work root"
        ) from error
    current = boundary
    for part in relative_directory.parts:
        current /= part
        if os.path.lexists(current):
            metadata = current.lstat()
            if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
                raise WorkspaceControlPlaneError(
                    f"materialization parent must be a real directory: {current}"
                )
            continue
        try:
            current.mkdir()
        except FileExistsError as error:
            metadata = current.lstat()
            if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
                raise WorkspaceControlPlaneError(
                    f"materialization parent must be a real directory: {current}"
                ) from error
        _fsync_directory(current.parent)


def _validate_real_directories_below(directory: Path, *, boundary: Path) -> None:
    try:
        relative_directory = directory.relative_to(boundary)
    except ValueError as error:
        raise WorkspaceControlPlaneError(
            "recovered materialization must stay inside the run work root"
        ) from error
    current = boundary
    for part in relative_directory.parts:
        current /= part
        try:
            metadata = current.lstat()
        except OSError as error:
            raise WorkspaceControlPlaneError(
                f"recovered materialization directory is unavailable: {current}"
            ) from error
        if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
            raise WorkspaceControlPlaneError(
                f"recovered materialization must use real directories: {current}"
            )


def _paths_overlap(first: Path, second: Path) -> bool:
    return first == second or first.is_relative_to(second) or second.is_relative_to(first)


def _read_regular_file(path: Path) -> bytes:
    metadata = path.lstat()
    if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISREG(metadata.st_mode):
        raise OSError("read source must be a real regular file")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(path, flags)
    try:
        opened_metadata = os.fstat(descriptor)
        if (
            not stat.S_ISREG(opened_metadata.st_mode)
            or opened_metadata.st_dev != metadata.st_dev
            or opened_metadata.st_ino != metadata.st_ino
            or stat.S_IMODE(opened_metadata.st_mode) != stat.S_IMODE(metadata.st_mode)
        ):
            raise OSError("read source identity changed before open")
        chunks: list[bytes] = []
        while chunk := os.read(descriptor, 1024 * 1024):
            chunks.append(chunk)
        return b"".join(chunks)
    finally:
        os.close(descriptor)


def _verify_preexisting_workspace_file(
    path: Path,
    expected: WorkspacePreexistingFile,
    *,
    error_type: type[WorkspaceMutationError],
) -> os.stat_result:
    try:
        metadata = path.lstat()
    except OSError as error:
        raise error_type(
            f"preexisting workspace overlay target is unavailable: " f"{expected.target_path}"
        ) from error
    if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISREG(metadata.st_mode):
        raise error_type(
            f"preexisting workspace overlay target changed type: " f"{expected.target_path}"
        )
    if stat.S_IMODE(metadata.st_mode) != expected.mode:
        raise error_type(
            f"preexisting workspace overlay target mode changed: " f"{expected.target_path}"
        )
    try:
        actual_hash = _hash_regular_file(path)
    except OSError as error:
        raise error_type(
            f"preexisting workspace overlay target could not be verified: "
            f"{expected.target_path}"
        ) from error
    if not hmac.compare_digest(actual_hash, expected.content_sha256):
        raise error_type(
            f"preexisting workspace overlay target content changed: " f"{expected.target_path}"
        )
    return metadata


def _fsync_directory(directory: Path) -> None:
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
    descriptor = os.open(directory, flags)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _cleanup_operation_error(
    operation: MemoryCleanupFailureOperation,
    error: OSError,
) -> MemoryCleanupOperationError:
    errno_classes = {
        errno.ENOENT: MemoryCleanupErrnoClass.MISSING,
        errno.EACCES: MemoryCleanupErrnoClass.PERMISSION,
        errno.EPERM: MemoryCleanupErrnoClass.PERMISSION,
        errno.EROFS: MemoryCleanupErrnoClass.PERMISSION,
        errno.EBUSY: MemoryCleanupErrnoClass.RESOURCE_BUSY,
        errno.EINVAL: MemoryCleanupErrnoClass.UNSUPPORTED,
        errno.ENOTSUP: MemoryCleanupErrnoClass.UNSUPPORTED,
        errno.EINTR: MemoryCleanupErrnoClass.INTERRUPTED,
        errno.EIO: MemoryCleanupErrnoClass.IO,
        errno.ENOSPC: MemoryCleanupErrnoClass.RESOURCE_EXHAUSTED,
        errno.EDQUOT: MemoryCleanupErrnoClass.RESOURCE_EXHAUSTED,
        errno.EMFILE: MemoryCleanupErrnoClass.RESOURCE_EXHAUSTED,
        errno.ENFILE: MemoryCleanupErrnoClass.RESOURCE_EXHAUSTED,
    }
    return MemoryCleanupOperationError(
        operation,
        errno_classes.get(error.errno, MemoryCleanupErrnoClass.OTHER),
    )


def _path_sort_key(path: PurePosixPath) -> tuple[int, bytes]:
    return len(path.parts), os.fsencode(str(path))


def _owned_path_identity(metadata: os.stat_result) -> _OwnedPathIdentity:
    return _OwnedPathIdentity(
        device=metadata.st_dev,
        inode=metadata.st_ino,
        mode=metadata.st_mode,
    )


def _matches_owned_identity(
    metadata: os.stat_result,
    identity: _OwnedPathIdentity,
) -> bool:
    return metadata.st_dev == identity.device and metadata.st_ino == identity.inode


def _raise_visible_guard_divergence(reason: str) -> None:
    raise GuardAssetDivergence.protected_visible_surface(
        reason,
        actor=IncidentActor.UNKNOWN,
    )


def _first_unsafe_candidate_entry(root: Path, *, public_repository_link_scope=None) -> Path | None:
    observed = _first_unsafe_candidate_observation(root, public_repository_link_scope=public_repository_link_scope)
    return observed[0] if observed is not None else None


def _first_unsafe_candidate_observation(root: Path, *, public_repository_link_scope=None):
    root_is_symlink = root.is_symlink()
    if root_is_symlink or not root.is_dir():
        return (root, CandidateSurfaceEntryKind.SYMLINK if root_is_symlink
                else CandidateSurfaceEntryKind.ROOT_NOT_DIRECTORY)
    pending = [root]
    while pending:
        directory = pending.pop()
        with os.scandir(directory) as entries:
            for entry in entries:
                path = Path(entry.path)
                if entry.is_symlink():
                    if public_repository_link_scope is not None:
                        try:
                            public_repository_link_scope.validate_public_link(root, path)
                            continue
                        except (OSError, ValueError, RuntimeError):
                            return path, CandidateSurfaceEntryKind.SYMLINK
                    return path, CandidateSurfaceEntryKind.SYMLINK
                if entry.is_dir(follow_symlinks=False):
                    pending.append(path)
                elif not entry.is_file(follow_symlinks=False):
                    return path, CandidateSurfaceEntryKind.SPECIAL_FILE
    return None


def _candidate_surface_entry_kind(mode: int) -> CandidateSurfaceEntryKind:
    if stat.S_ISLNK(mode):
        return CandidateSurfaceEntryKind.SYMLINK
    if stat.S_ISREG(mode):
        return CandidateSurfaceEntryKind.REGULAR_FILE
    if stat.S_ISDIR(mode):
        return CandidateSurfaceEntryKind.DIRECTORY
    return CandidateSurfaceEntryKind.SPECIAL_FILE


def _safe_candidate_surface_diagnostic(path, root, branch, entry_kind, relative_path_observed):
    try:
        digest = None
        if relative_path_observed:
            relative = path.relative_to(root)
            if relative.parts and not relative.is_absolute() and ".." not in relative.parts:
                digest = hashlib.sha256(b"candidate-surface-relative-path-v1\0"
                    + os.fsencode(relative.as_posix())).hexdigest()
        return CandidateSurfaceDiagnostic(branch, digest, entry_kind) if branch is not None else None
    except Exception:
        # Diagnostics must neither add IO nor replace the original guard failure.
        return None


def _raise_candidate_surface_divergence(
    unsafe_path: Path,
    root: Path,
    *,
    branch: CandidateSurfaceDiagnosticBranch | None = None,
    entry_kind: CandidateSurfaceEntryKind = CandidateSurfaceEntryKind.UNAVAILABLE,
    relative_path_observed: bool = True,
) -> None:
    try:
        displayed_path = unsafe_path.relative_to(root).as_posix()
    except ValueError:
        displayed_path = unsafe_path.name
    reason = f"candidate snapshot contains a symlink or special file: {displayed_path}"
    raise GuardAssetDivergence.protected_candidate_surface(
        reason,
        actor=IncidentActor.UNKNOWN,
        candidate_surface_diagnostic=_safe_candidate_surface_diagnostic(
            unsafe_path, root, branch, entry_kind, relative_path_observed),
    )
