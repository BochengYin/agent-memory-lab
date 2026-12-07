"""Immutable memory setup declarations and setup/cleanup evidence records."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from agent_memory_lab.models.tool_mediator import AuthoritativeToolDescriptor

from agent_memory_lab.models.agent import AgentCapability
from agent_memory_lab.models.immutability import is_deeply_immutable


class MemoryIntegrationPoint(str, Enum):
    WORKSPACE_ASSETS = "workspace_assets"
    AGENT_INSTRUCTIONS = "agent_instructions"
    AGENT_SKILLS = "agent_skills"
    AGENT_TOOLS = "agent_tools"
    AGENT_NATIVE_HOOKS = "agent_native_hooks"
    EXTERNAL_RUNTIME = "external_runtime"
    DURABLE_STATE = "durable_state"


class MemoryAuditPolicy(str, Enum):
    NO_EXTERNAL_STATE = "no_external_state"
    DECLARED_STATE_ONLY = "declared_state_only"


class MemorySetupStatus(str, Enum):
    COMPLETE = "complete"
    PARTIAL_FAILED = "partial_failed"
    PARTIAL_TIMEOUT = "partial_timeout"


class MemoryCleanupStatus(str, Enum):
    CLEANED = "cleaned"
    ROLLED_BACK = "rolled_back"
    CLEANUP_FAILED = "cleanup_failed"


class MemoryCleanupAttribution(str, Enum):
    HARNESS = "harness"
    MECHANISM = "mechanism"
    PROTOCOL_DIVERGENCE = "protocol_divergence"


class MemoryCleanupFailurePoint(str, Enum):
    """Allowlisted, payload-free surface at which reconciliation failed."""

    WORKSPACE_ASSETS = "workspace_assets"
    AGENT_INSTRUCTIONS = "agent_instructions"
    AGENT_SKILLS = "agent_skills"
    AGENT_TOOLS = "agent_tools"
    AGENT_NATIVE_HOOKS = "agent_native_hooks"
    EXTERNAL_RUNTIME = "external_runtime"
    DURABLE_STATE = "durable_state"
    BOUNDARY = "boundary"


class MemoryCleanupFailureKind(str, Enum):
    """Allowlisted failure class without paths, identities, or exception text."""

    APPLIER_MISSING = "applier_missing"
    CONTRIBUTION_REFUSED = "contribution_refused"
    CONTRIBUTION_DEADLINE_EXPIRED = "contribution_deadline_expired"
    CONTRIBUTION_EXCEPTION = "contribution_exception"
    CONTRIBUTION_RESULT_INVALID = "contribution_result_invalid"
    CONTRIBUTION_ID_MISMATCH = "contribution_id_mismatch"
    BOUNDARY_REFUSED = "boundary_refused"
    BOUNDARY_DEADLINE_EXPIRED = "boundary_deadline_expired"
    BOUNDARY_EXCEPTION = "boundary_exception"
    BOUNDARY_RESULT_INVALID = "boundary_result_invalid"


class MemoryCleanupFailureOperation(str, Enum):
    """Allowlisted filesystem operation without a candidate or host path."""

    MOUNT_PARENT_OBSERVE = "mount_parent_observe"
    MOUNT_POINT_OBSERVE = "mount_point_observe"
    MOUNT_POINT_REMOVE = "mount_point_remove"
    MOUNT_PARENT_SYNC = "mount_parent_sync"
    OWNED_PARENT_OBSERVE = "owned_parent_observe"
    OWNED_PARENT_REMOVE = "owned_parent_remove"
    OWNED_PARENT_PERMISSION_RESTORE = "owned_parent_permission_restore"
    OWNED_PARENT_SYNC = "owned_parent_sync"


class MemoryCleanupErrnoClass(str, Enum):
    """Coarse, payload-free errno class for a harness filesystem failure."""

    MISSING = "missing"
    PERMISSION = "permission"
    RESOURCE_BUSY = "resource_busy"
    UNSUPPORTED = "unsupported"
    INTERRUPTED = "interrupted"
    IO = "io"
    RESOURCE_EXHAUSTED = "resource_exhausted"
    OTHER = "other"


class MemoryCleanupOperationError(OSError):
    """Typed filesystem cleanup failure carrying no path or exception text."""

    def __init__(
        self,
        operation: MemoryCleanupFailureOperation,
        errno_class: MemoryCleanupErrnoClass,
    ) -> None:
        if type(operation) is not MemoryCleanupFailureOperation:
            raise ValueError("operation must be a MemoryCleanupFailureOperation")
        if type(errno_class) is not MemoryCleanupErrnoClass:
            raise ValueError("errno_class must be a MemoryCleanupErrnoClass")
        self.operation = operation
        self.errno_class = errno_class
        super().__init__(operation.value)


@dataclass(frozen=True)
class MemoryCleanupFailureObservation:
    """Counted cleanup failure safe to expose outside the private harness."""

    point: MemoryCleanupFailurePoint
    kind: MemoryCleanupFailureKind
    attribution: MemoryCleanupAttribution
    occurrence_count: int = 1
    operation: MemoryCleanupFailureOperation | None = None
    errno_class: MemoryCleanupErrnoClass | None = None

    def __post_init__(self) -> None:
        if type(self.point) is not MemoryCleanupFailurePoint:
            raise ValueError("point must be a MemoryCleanupFailurePoint")
        if type(self.kind) is not MemoryCleanupFailureKind:
            raise ValueError("kind must be a MemoryCleanupFailureKind")
        if type(self.attribution) is not MemoryCleanupAttribution:
            raise ValueError("attribution must be a MemoryCleanupAttribution")
        if type(self.occurrence_count) is not int or self.occurrence_count <= 0:
            raise ValueError("occurrence_count must be a positive int")
        if (self.operation is None) != (self.errno_class is None):
            raise ValueError("operation and errno_class must both be present or absent")
        if self.operation is not None and type(self.operation) is not MemoryCleanupFailureOperation:
            raise ValueError("operation must be allowlisted or None")
        if self.errno_class is not None and type(self.errno_class) is not MemoryCleanupErrnoClass:
            raise ValueError("errno_class must be allowlisted or None")
        if self.operation is not None and self.kind not in {
            MemoryCleanupFailureKind.CONTRIBUTION_EXCEPTION,
            MemoryCleanupFailureKind.BOUNDARY_EXCEPTION,
        }:
            raise ValueError("operation detail requires an exception failure kind")


class MemoryCleanupResourceKind(str, Enum):
    PATH = "path"
    MANAGED_BLOCK = "managed_block"
    MOUNT = "mount"
    PROCESS = "process"
    STATE_VIEW = "state_view"


class MemoryMountTarget(str, Enum):
    WORKSPACE = "workspace"
    AGENT_HOME = "agent_home"


class MemoryContribution(Protocol):
    contribution_id: str
    integration_point: MemoryIntegrationPoint


_STABLE_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:@-]{0,254}\Z")


def validate_stable_identifier(name: str, value: object) -> None:
    if not isinstance(value, str) or _STABLE_IDENTIFIER.fullmatch(value) is None:
        raise ValueError(
            f"{name} must be a stable identifier containing only letters, digits, '.', '_', "
            "':', '@', or '-'"
        )


def _validate_optional_authoritative_tool_descriptor(
    integration_point: MemoryIntegrationPoint,
    descriptor: AuthoritativeToolDescriptor | None,
) -> None:
    from agent_memory_lab.models.tool_mediator import AuthoritativeToolDescriptor

    if integration_point is MemoryIntegrationPoint.AGENT_TOOLS:
        if type(descriptor) is not AuthoritativeToolDescriptor:
            raise ValueError("agent tool setup entries require an AuthoritativeToolDescriptor")
    elif descriptor is not None:
        raise ValueError("only agent tool setup entries may carry an AuthoritativeToolDescriptor")


def validate_strict_relative_path(name: str, value: object) -> None:
    if (
        not isinstance(value, PurePosixPath)
        or value.is_absolute()
        or str(value) == "."
        or not value.parts
        or ".." in value.parts
        or "\x00" in str(value)
    ):
        raise ValueError(f"{name} must be a non-empty strict POSIX relative path")


def validate_memory_mount_target_path(
    name: str,
    value: PurePosixPath,
    mount_target: MemoryMountTarget,
) -> None:
    validate_strict_relative_path(name, value)
    if mount_target is MemoryMountTarget.AGENT_HOME and value.parts[0].startswith("."):
        raise ValueError(f"{name} cannot overlap an Agent provider control namespace")


def _relative_paths_overlap(first: PurePosixPath, second: PurePosixPath) -> bool:
    return first == second or first in second.parents or second in first.parents


@dataclass(frozen=True)
class DeterministicFile:
    relative_path: PurePosixPath
    content: bytes

    def __post_init__(self) -> None:
        validate_strict_relative_path("relative_path", self.relative_path)
        if not isinstance(self.content, bytes):
            raise ValueError("content must be immutable bytes")


def validate_deterministic_file_set(name: str, files: object, *, allow_empty: bool) -> None:
    if not isinstance(files, tuple) or any(
        not isinstance(file, DeterministicFile) for file in files
    ):
        raise ValueError(f"{name} must be a tuple of DeterministicFile values")
    if not allow_empty and not files:
        raise ValueError(f"{name} must not be empty")
    paths = tuple(file.relative_path for file in files)
    if len(paths) != len(set(paths)):
        raise ValueError(f"{name} relative paths must be unique")
    path_set = set(paths)
    if any(parent in path_set for path in paths for parent in path.parents):
        raise ValueError(f"{name} cannot contain a file path that is a parent of another file")


@dataclass(frozen=True)
class DeterministicFileInitializer:
    files: tuple[DeterministicFile, ...] = ()

    def __post_init__(self) -> None:
        validate_deterministic_file_set("initializer files", self.files, allow_empty=True)


@dataclass(frozen=True)
class MemoryStatePathPolicy:
    """Declare the only mutable and package-owned paths inside one state root."""

    writable_files: tuple[PurePosixPath, ...] = ()
    writable_directories: tuple[PurePosixPath, ...] = ()
    package_managed_readonly_paths: tuple[PurePosixPath, ...] = ()

    def __post_init__(self) -> None:
        for name, paths in (
            ("writable_files", self.writable_files),
            ("writable_directories", self.writable_directories),
            (
                "package_managed_readonly_paths",
                self.package_managed_readonly_paths,
            ),
        ):
            if type(paths) is not tuple:
                raise ValueError(f"{name} must be an immutable tuple")
            for path in paths:
                validate_strict_relative_path(name, path)
                if "," in str(path):
                    raise ValueError(f"{name} paths cannot contain a comma")
        all_paths = self.writable_paths + self.package_managed_readonly_paths
        if len(all_paths) != len(set(all_paths)):
            raise ValueError("memory state policy paths must be unique")
        if any(
            _relative_paths_overlap(first, second)
            for index, first in enumerate(all_paths)
            for second in all_paths[index + 1 :]
        ):
            raise ValueError("memory state policy paths must not overlap")

    @property
    def writable_paths(self) -> tuple[PurePosixPath, ...]:
        return self.writable_files + self.writable_directories


@dataclass(frozen=True)
class MemoryStatePackageSeal:
    """Expected exact content of one package-managed path."""

    relative_path: PurePosixPath
    content_sha256: str

    def __post_init__(self) -> None:
        validate_strict_relative_path("relative_path", self.relative_path)
        if (
            not isinstance(self.content_sha256, str)
            or len(self.content_sha256) != 64
            or any(character not in "0123456789abcdef" for character in self.content_sha256)
        ):
            raise ValueError("content_sha256 must be a lowercase SHA-256 hex digest")


@dataclass(frozen=True)
class WorkspaceOverlay:
    contribution_id: str
    owner: str
    files: tuple[DeterministicFile, ...]
    integration_point: MemoryIntegrationPoint = field(
        init=False,
        default=MemoryIntegrationPoint.WORKSPACE_ASSETS,
    )

    def __post_init__(self) -> None:
        validate_stable_identifier("contribution_id", self.contribution_id)
        validate_stable_identifier("owner", self.owner)
        validate_deterministic_file_set("files", self.files, allow_empty=False)


@dataclass(frozen=True)
class MemoryStateMount:
    contribution_id: str
    owner: str
    state_scope_id: str
    mount_path: PurePosixPath
    initializer: DeterministicFileInitializer | None = None
    mount_target: MemoryMountTarget = MemoryMountTarget.WORKSPACE
    integration_point: MemoryIntegrationPoint = field(
        init=False,
        default=MemoryIntegrationPoint.DURABLE_STATE,
    )

    def __post_init__(self) -> None:
        validate_stable_identifier("contribution_id", self.contribution_id)
        validate_stable_identifier("owner", self.owner)
        validate_stable_identifier("state_scope_id", self.state_scope_id)
        if type(self.mount_target) is not MemoryMountTarget:
            raise ValueError("mount_target must be a MemoryMountTarget")
        validate_memory_mount_target_path(
            "mount_path",
            self.mount_path,
            self.mount_target,
        )
        if self.initializer is not None and not isinstance(
            self.initializer, DeterministicFileInitializer
        ):
            raise ValueError("initializer must be a DeterministicFileInitializer or None")


@dataclass(frozen=True)
class MemoryStateScope:
    scope_id: str
    relative_path: PurePosixPath
    writable: bool
    path_policy: MemoryStatePathPolicy | None = None

    def __post_init__(self) -> None:
        validate_stable_identifier("scope_id", self.scope_id)
        validate_strict_relative_path("relative_path", self.relative_path)
        if not isinstance(self.writable, bool):
            raise ValueError("writable must be a bool")
        if self.path_policy is not None and not isinstance(
            self.path_policy,
            MemoryStatePathPolicy,
        ):
            raise ValueError("path_policy must be a MemoryStatePathPolicy or None")
        if not self.writable and self.path_policy is not None and self.path_policy.writable_paths:
            raise ValueError("a readonly scope cannot declare writable paths")


@dataclass(frozen=True)
class MemoryStateScopeView:
    scope_id: str
    content_sha256: str | None

    def __post_init__(self) -> None:
        validate_stable_identifier("scope_id", self.scope_id)
        validate_optional_sha256("content_sha256", self.content_sha256)


@dataclass(frozen=True)
class MemoryStateView:
    scopes: tuple[MemoryStateScopeView, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.scopes, tuple) or any(
            not isinstance(scope, MemoryStateScopeView) for scope in self.scopes
        ):
            raise ValueError("scopes must be a tuple of MemoryStateScopeView values")
        scope_ids = tuple(scope.scope_id for scope in self.scopes)
        if len(scope_ids) != len(set(scope_ids)):
            raise ValueError("MemoryStateView scope ids must be unique")


@dataclass(frozen=True)
class MemorySetupContext:
    benchmark_run_id: str
    scenario_id: str
    coding_task_id: str
    task_position: int
    public_task_specification: str
    agent_capabilities: frozenset[AgentCapability]
    memory_state_view: MemoryStateView

    def __post_init__(self) -> None:
        if (
            isinstance(self.task_position, bool)
            or not isinstance(self.task_position, int)
            or self.task_position <= 0
        ):
            raise ValueError("task_position must be a positive integer")
        for name in ("benchmark_run_id", "scenario_id", "coding_task_id"):
            if type(getattr(self, name)) is not str or not getattr(self, name):
                raise ValueError(f"{name} must not be empty")
        if type(self.public_task_specification) is not str or not self.public_task_specification:
            raise ValueError("public_task_specification must be a non-empty string")
        if type(self.agent_capabilities) is not frozenset or any(
            type(capability) is not AgentCapability for capability in self.agent_capabilities
        ):
            raise ValueError("agent_capabilities must be a frozenset of AgentCapability values")
        if type(self.memory_state_view) is not MemoryStateView:
            raise ValueError("memory_state_view must be a MemoryStateView")


@dataclass(frozen=True)
class MemorySetupPlan:
    mechanism_id: str
    coding_task_id: str
    contributions: tuple[MemoryContribution, ...]
    state_scopes: tuple[MemoryStateScope, ...]
    required_agent_capabilities: frozenset[AgentCapability]
    audit_policy: MemoryAuditPolicy

    def __post_init__(self) -> None:
        for name in ("mechanism_id", "coding_task_id"):
            value = getattr(self, name)
            if type(value) is not str:
                raise ValueError(f"{name} must be a stable string identifier")
            validate_stable_identifier(name, value)
        if type(self.contributions) is not tuple:
            raise ValueError("contributions must be an immutable tuple")
        for contribution in self.contributions:
            if not is_deeply_immutable(contribution):
                raise ValueError(
                    "contributions must contain deeply immutable frozen dataclass values"
                )
            contribution_id = getattr(contribution, "contribution_id", None)
            integration_point = getattr(contribution, "integration_point", None)
            if type(contribution_id) is not str:
                raise ValueError("contribution_id must be an exact string")
            validate_stable_identifier("contribution_id", contribution_id)
            if type(integration_point) is not MemoryIntegrationPoint:
                raise ValueError("contribution integration_point must be a MemoryIntegrationPoint")
        if type(self.state_scopes) is not tuple or any(
            type(scope) is not MemoryStateScope or not is_deeply_immutable(scope)
            for scope in self.state_scopes
        ):
            raise ValueError("state_scopes must be a tuple of MemoryStateScope values")
        if type(self.required_agent_capabilities) is not frozenset or any(
            type(capability) is not AgentCapability
            for capability in self.required_agent_capabilities
        ):
            raise ValueError(
                "required_agent_capabilities must be a frozenset of AgentCapability values"
            )
        required_capability_by_integration_point = {
            MemoryIntegrationPoint.AGENT_INSTRUCTIONS: AgentCapability.INSTRUCTIONS,
            MemoryIntegrationPoint.AGENT_SKILLS: AgentCapability.SKILLS,
            MemoryIntegrationPoint.AGENT_TOOLS: AgentCapability.TOOLS,
            MemoryIntegrationPoint.AGENT_NATIVE_HOOKS: AgentCapability.HOOKS,
        }
        missing_capabilities = {
            required_capability_by_integration_point[contribution.integration_point]
            for contribution in self.contributions
            if contribution.integration_point in required_capability_by_integration_point
            and required_capability_by_integration_point[contribution.integration_point]
            not in self.required_agent_capabilities
        }
        if missing_capabilities:
            missing_names = ", ".join(
                sorted(capability.value for capability in missing_capabilities)
            )
            raise ValueError(
                "required_agent_capabilities must include "
                f"{missing_names} for the declared agent setup contributions"
            )
        if type(self.audit_policy) is not MemoryAuditPolicy:
            raise ValueError("audit_policy must be a MemoryAuditPolicy")
        contribution_ids = [contribution.contribution_id for contribution in self.contributions]
        if len(contribution_ids) != len(set(contribution_ids)):
            raise ValueError("MemorySetupPlan contribution ids must be unique")
        managed_instruction_block_ids = [
            getattr(contribution, "managed_block_id", None)
            for contribution in self.contributions
            if contribution.integration_point is MemoryIntegrationPoint.AGENT_INSTRUCTIONS
        ]
        if any(type(block_id) is not str for block_id in managed_instruction_block_ids):
            raise ValueError(
                "agent instruction contributions must declare a stable managed_block_id"
            )
        for block_id in managed_instruction_block_ids:
            validate_stable_identifier("managed_block_id", block_id)
        if len(managed_instruction_block_ids) > 1:
            raise ValueError("v1 allows at most one agent instructions contribution per setup plan")
        native_hook_contribution_count = sum(
            contribution.integration_point is MemoryIntegrationPoint.AGENT_NATIVE_HOOKS
            for contribution in self.contributions
        )
        if native_hook_contribution_count > 1:
            raise ValueError("v1 allows at most one agent-native hook contribution per setup plan")
        scope_ids = [scope.scope_id for scope in self.state_scopes]
        if len(scope_ids) != len(set(scope_ids)):
            raise ValueError("MemorySetupPlan state scope ids must be unique")
        for index, scope in enumerate(self.state_scopes):
            if any(
                _relative_paths_overlap(scope.relative_path, other.relative_path)
                for other in self.state_scopes[index + 1 :]
            ):
                raise ValueError("MemorySetupPlan state scope paths must not overlap")
        mount_scope_ids = [
            contribution.state_scope_id
            for contribution in self.contributions
            if isinstance(contribution, MemoryStateMount)
        ]
        if any(scope_id not in set(scope_ids) for scope_id in mount_scope_ids):
            raise ValueError("MemoryStateMount references an undeclared state scope")
        if len(mount_scope_ids) != len(set(mount_scope_ids)):
            raise ValueError("a state scope may have only one MemoryStateMount per setup plan")
        scopes_by_id = {scope.scope_id: scope for scope in self.state_scopes}
        for contribution in self.contributions:
            if not isinstance(contribution, MemoryStateMount):
                continue
            scope = scopes_by_id[contribution.state_scope_id]
            if scope.path_policy is None:
                continue
            initializer_files = (
                () if contribution.initializer is None else contribution.initializer.files
            )
            declared_paths = (
                scope.path_policy.writable_paths + scope.path_policy.package_managed_readonly_paths
            )
            if any(
                not any(
                    initial_file.relative_path == declared_path
                    or declared_path in initial_file.relative_path.parents
                    for declared_path in declared_paths
                )
                for initial_file in initializer_files
            ):
                raise ValueError(
                    "MemoryStateMount initializer contains a path outside its state path policy"
                )
            if any(
                not any(
                    initial_file.relative_path == package_path
                    or package_path in initial_file.relative_path.parents
                    for initial_file in initializer_files
                )
                for package_path in scope.path_policy.package_managed_readonly_paths
            ):
                raise ValueError(
                    "each package-managed state path must be covered by the initializer"
                )
        contribution_targets: list[tuple[int, MemoryMountTarget, PurePosixPath]] = []
        for contribution_index, contribution in enumerate(self.contributions):
            if isinstance(contribution, WorkspaceOverlay):
                contribution_targets.extend(
                    (
                        contribution_index,
                        MemoryMountTarget.WORKSPACE,
                        file.relative_path,
                    )
                    for file in contribution.files
                )
            elif isinstance(contribution, MemoryStateMount):
                contribution_targets.append(
                    (
                        contribution_index,
                        contribution.mount_target,
                        contribution.mount_path,
                    )
                )
        for index, (first_contribution, first_target, first_path) in enumerate(
            contribution_targets
        ):
            for second_contribution, second_target, second_path in contribution_targets[
                index + 1 :
            ]:
                if (
                    first_contribution != second_contribution
                    and first_target is second_target
                    and _relative_paths_overlap(first_path, second_path)
                ):
                    namespace = (
                        "workspace" if first_target is MemoryMountTarget.WORKSPACE else "agent-home"
                    )
                    raise ValueError(
                        f"{namespace} contribution target paths must not overlap "
                        "across contributions"
                    )


@dataclass(frozen=True)
class ContributionCleanupDescriptor:
    contribution_id: str
    integration_point: MemoryIntegrationPoint
    resource_kind: MemoryCleanupResourceKind
    resource_id: str
    owner: str
    prior_content_sha256: str | None

    def __post_init__(self) -> None:
        for name in ("contribution_id", "resource_id", "owner"):
            if type(getattr(self, name)) is not str or not getattr(self, name):
                raise ValueError(f"{name} must be a non-empty string")
        if type(self.integration_point) is not MemoryIntegrationPoint:
            raise ValueError("integration_point must be a MemoryIntegrationPoint")
        if type(self.resource_kind) is not MemoryCleanupResourceKind:
            raise ValueError("resource_kind must be a MemoryCleanupResourceKind")
        validate_optional_sha256("prior_content_sha256", self.prior_content_sha256)


@dataclass(frozen=True)
class ContributionRemovalRequest:
    """One sealed setup entry projected into an explicit cleanup request."""

    cleanup_descriptor: ContributionCleanupDescriptor
    was_applied: bool

    def __post_init__(self) -> None:
        if type(self.cleanup_descriptor) is not ContributionCleanupDescriptor:
            raise ValueError("cleanup_descriptor must be a ContributionCleanupDescriptor")
        if type(self.was_applied) is not bool:
            raise ValueError("was_applied must be a bool")


@dataclass(frozen=True)
class PreparedContributionRecordEntry:
    contribution_id: str
    integration_point: MemoryIntegrationPoint
    owner: str
    cleanup_descriptor: ContributionCleanupDescriptor
    authoritative_tool_descriptor: AuthoritativeToolDescriptor | None = None

    def __post_init__(self) -> None:
        for name in ("contribution_id", "owner"):
            if type(getattr(self, name)) is not str or not getattr(self, name):
                raise ValueError(f"{name} must be a non-empty string")
        if type(self.integration_point) is not MemoryIntegrationPoint:
            raise ValueError("integration_point must be a MemoryIntegrationPoint")
        if type(self.cleanup_descriptor) is not ContributionCleanupDescriptor:
            raise ValueError("cleanup_descriptor must be a ContributionCleanupDescriptor")
        if self.cleanup_descriptor.contribution_id != self.contribution_id:
            raise ValueError("cleanup descriptor contribution_id must match prepared entry")
        if self.cleanup_descriptor.integration_point is not self.integration_point:
            raise ValueError("cleanup descriptor integration point must match prepared entry")
        if self.cleanup_descriptor.owner != self.owner:
            raise ValueError("cleanup descriptor owner must match prepared entry")
        _validate_optional_authoritative_tool_descriptor(
            self.integration_point,
            self.authoritative_tool_descriptor,
        )
        if (
            self.authoritative_tool_descriptor is not None
            and self.authoritative_tool_descriptor.contribution_id != self.contribution_id
        ):
            raise ValueError("authoritative tool descriptor contribution_id must match entry")


@dataclass(frozen=True)
class ContributionSetupRecordEntry:
    contribution_id: str
    integration_point: MemoryIntegrationPoint
    owner: str
    cleanup_descriptor: ContributionCleanupDescriptor
    prepared_sequence_number: int
    applied_sequence_number: int | None
    applied_content_sha256: str | None
    authoritative_tool_descriptor: AuthoritativeToolDescriptor | None = None

    def __post_init__(self) -> None:
        for name in ("contribution_id", "owner"):
            if type(getattr(self, name)) is not str or not getattr(self, name):
                raise ValueError(f"{name} must be a non-empty string")
        if type(self.integration_point) is not MemoryIntegrationPoint:
            raise ValueError("integration_point must be a MemoryIntegrationPoint")
        if type(self.cleanup_descriptor) is not ContributionCleanupDescriptor:
            raise ValueError("cleanup_descriptor must be a ContributionCleanupDescriptor")
        if self.cleanup_descriptor.contribution_id != self.contribution_id:
            raise ValueError("cleanup descriptor contribution_id must match setup entry")
        if self.cleanup_descriptor.integration_point is not self.integration_point:
            raise ValueError("cleanup descriptor integration point must match setup entry")
        if self.cleanup_descriptor.owner != self.owner:
            raise ValueError("cleanup descriptor owner must match setup entry")
        if (
            isinstance(self.prepared_sequence_number, bool)
            or not isinstance(self.prepared_sequence_number, int)
            or self.prepared_sequence_number <= 0
        ):
            raise ValueError("prepared_sequence_number must be a positive integer")
        if self.applied_sequence_number is not None and (
            isinstance(self.applied_sequence_number, bool)
            or not isinstance(self.applied_sequence_number, int)
            or self.applied_sequence_number <= self.prepared_sequence_number
        ):
            raise ValueError(
                "applied_sequence_number must follow prepared_sequence_number or be None"
            )
        validate_optional_sha256("applied_content_sha256", self.applied_content_sha256)
        if self.applied_sequence_number is None and self.applied_content_sha256 is not None:
            raise ValueError("an unapplied contribution cannot claim applied content")
        _validate_optional_authoritative_tool_descriptor(
            self.integration_point,
            self.authoritative_tool_descriptor,
        )
        if (
            self.authoritative_tool_descriptor is not None
            and self.authoritative_tool_descriptor.contribution_id != self.contribution_id
        ):
            raise ValueError("authoritative tool descriptor contribution_id must match entry")


@dataclass(frozen=True)
class AppliedMemorySetupRecord:
    mechanism_id: str
    coding_task_id: str
    entries: tuple[ContributionSetupRecordEntry, ...]
    setup_status: MemorySetupStatus
    phase_evidence_id: str

    def __post_init__(self) -> None:
        for name in ("mechanism_id", "coding_task_id"):
            if type(getattr(self, name)) is not str or not getattr(self, name):
                raise ValueError(f"{name} must be a non-empty string")
        if type(self.entries) is not tuple or any(
            type(entry) is not ContributionSetupRecordEntry for entry in self.entries
        ):
            raise ValueError("entries must be a tuple of ContributionSetupRecordEntry values")
        if type(self.setup_status) is not MemorySetupStatus:
            raise ValueError("setup_status must be a MemorySetupStatus")
        if not isinstance(self.phase_evidence_id, str) or not self.phase_evidence_id:
            raise ValueError("phase_evidence_id must be a non-empty string")

    @property
    def cleanup_order(self) -> tuple[ContributionCleanupDescriptor, ...]:
        return tuple(entry.cleanup_descriptor for entry in reversed(self.entries))

    @property
    def removal_order(self) -> tuple[ContributionRemovalRequest, ...]:
        return tuple(
            ContributionRemovalRequest(
                cleanup_descriptor=entry.cleanup_descriptor,
                was_applied=entry.applied_sequence_number is not None,
            )
            for entry in reversed(self.entries)
        )


@dataclass(frozen=True)
class MemoryCleanupRecord:
    mechanism_id: str
    coding_task_id: str
    status: MemoryCleanupStatus
    removed_contribution_ids: tuple[str, ...]
    attribution: MemoryCleanupAttribution
    phase_evidence_id: str
    reason: str | None = None
    failure_observations: tuple[MemoryCleanupFailureObservation, ...] = ()

    def __post_init__(self) -> None:
        for name in ("mechanism_id", "coding_task_id"):
            if type(getattr(self, name)) is not str or not getattr(self, name):
                raise ValueError(f"{name} must be a non-empty string")
        if type(self.status) is not MemoryCleanupStatus:
            raise ValueError("status must be a MemoryCleanupStatus")
        if type(self.removed_contribution_ids) is not tuple or any(
            type(contribution_id) is not str or not contribution_id
            for contribution_id in self.removed_contribution_ids
        ):
            raise ValueError("removed_contribution_ids must be a tuple of non-empty strings")
        if type(self.attribution) is not MemoryCleanupAttribution:
            raise ValueError("attribution must be a MemoryCleanupAttribution")
        if not isinstance(self.phase_evidence_id, str) or not self.phase_evidence_id:
            raise ValueError("phase_evidence_id must be a non-empty string")
        if self.reason is not None and (type(self.reason) is not str or not self.reason):
            raise ValueError("reason must be a non-empty string or None")
        if type(self.failure_observations) is not tuple or any(
            type(item) is not MemoryCleanupFailureObservation for item in self.failure_observations
        ):
            raise ValueError(
                "failure_observations must contain MemoryCleanupFailureObservation values"
            )
        identities = tuple(
            (item.point, item.kind, item.attribution) for item in self.failure_observations
        )
        if len(identities) != len(set(identities)):
            raise ValueError("failure_observations must aggregate duplicate identities")
        if self.status is not MemoryCleanupStatus.CLEANUP_FAILED and self.failure_observations:
            raise ValueError("successful cleanup cannot carry failure observations")

    @classmethod
    def for_empty_setup(
        cls,
        setup: AppliedMemorySetupRecord,
        *,
        phase_evidence_id: str,
    ) -> MemoryCleanupRecord:
        if setup.entries:
            raise ValueError("for_empty_setup only accepts a setup with no entries")
        if setup.setup_status is not MemorySetupStatus.COMPLETE:
            raise ValueError("an empty failed setup must be recorded as rollback, not cleaned")
        return cls(
            mechanism_id=setup.mechanism_id,
            coding_task_id=setup.coding_task_id,
            status=MemoryCleanupStatus.CLEANED,
            removed_contribution_ids=(),
            attribution=MemoryCleanupAttribution.HARNESS,
            phase_evidence_id=phase_evidence_id,
        )


def validate_optional_sha256(name: str, value: str | None) -> None:
    if value is not None and (
        len(value) != 64 or any(character not in "0123456789abcdef" for character in value)
    ):
        raise ValueError(f"{name} must be a lowercase SHA-256 hex digest")
