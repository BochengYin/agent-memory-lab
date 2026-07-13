"""Immutable memory setup declarations and setup/cleanup evidence records."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from dataclasses import fields as dataclass_fields
from dataclasses import is_dataclass
from enum import Enum
from pathlib import PurePosixPath
from typing import Protocol

from agent_memory_lab.models.agent import AgentCapability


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


class MemoryCleanupResourceKind(str, Enum):
    PATH = "path"
    MANAGED_BLOCK = "managed_block"
    MOUNT = "mount"
    PROCESS = "process"
    STATE_VIEW = "state_view"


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


def _relative_paths_overlap(first: PurePosixPath, second: PurePosixPath) -> bool:
    return first == second or first in second.parents or second in first.parents


def _is_deeply_immutable(value: object, *, seen: set[int] | None = None) -> bool:
    """Accept only values whose complete dataclass graph is immutable by construction."""

    if value is None or type(value) in {str, bytes, int, float, bool, PurePosixPath}:
        return True
    if isinstance(value, Enum):
        return _is_deeply_immutable(value.value, seen=seen)
    if type(value) is tuple or type(value) is frozenset:
        return all(_is_deeply_immutable(item, seen=seen) for item in value)
    if not is_dataclass(value):
        return False
    parameters = getattr(type(value), "__dataclass_params__", None)
    if parameters is None or not parameters.frozen:
        return False
    visited = seen if seen is not None else set()
    identity = id(value)
    if identity in visited:
        return True
    visited.add(identity)
    return all(
        _is_deeply_immutable(getattr(value, dataclass_field.name), seen=visited)
        for dataclass_field in dataclass_fields(value)
    )


@dataclass(frozen=True)
class DeterministicFile:
    relative_path: PurePosixPath
    content: bytes

    def __post_init__(self) -> None:
        validate_strict_relative_path("relative_path", self.relative_path)
        if not isinstance(self.content, bytes):
            raise ValueError("content must be immutable bytes")


def _validate_file_set(name: str, files: object, *, allow_empty: bool) -> None:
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
        _validate_file_set("initializer files", self.files, allow_empty=True)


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
        _validate_file_set("files", self.files, allow_empty=False)


@dataclass(frozen=True)
class MemoryStateMount:
    contribution_id: str
    owner: str
    state_scope_id: str
    mount_path: PurePosixPath
    initializer: DeterministicFileInitializer | None = None
    integration_point: MemoryIntegrationPoint = field(
        init=False,
        default=MemoryIntegrationPoint.DURABLE_STATE,
    )

    def __post_init__(self) -> None:
        validate_stable_identifier("contribution_id", self.contribution_id)
        validate_stable_identifier("owner", self.owner)
        validate_stable_identifier("state_scope_id", self.state_scope_id)
        validate_strict_relative_path("mount_path", self.mount_path)
        if self.initializer is not None and not isinstance(
            self.initializer, DeterministicFileInitializer
        ):
            raise ValueError("initializer must be a DeterministicFileInitializer or None")


@dataclass(frozen=True)
class MemoryStateScope:
    scope_id: str
    relative_path: PurePosixPath
    writable: bool

    def __post_init__(self) -> None:
        validate_stable_identifier("scope_id", self.scope_id)
        validate_strict_relative_path("relative_path", self.relative_path)
        if not isinstance(self.writable, bool):
            raise ValueError("writable must be a bool")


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
        if self.task_position <= 0:
            raise ValueError("task_position must be positive")
        for name in ("benchmark_run_id", "scenario_id", "coding_task_id"):
            if not getattr(self, name):
                raise ValueError(f"{name} must not be empty")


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
            if not _is_deeply_immutable(contribution):
                raise ValueError(
                    "contributions must contain deeply immutable frozen dataclass values"
                )
            contribution_id = getattr(contribution, "contribution_id", None)
            integration_point = getattr(contribution, "integration_point", None)
            if type(contribution_id) is not str:
                raise ValueError("contribution_id must be an exact string")
            validate_stable_identifier("contribution_id", contribution_id)
            if type(integration_point) is not MemoryIntegrationPoint:
                raise ValueError(
                    "contribution integration_point must be a MemoryIntegrationPoint"
                )
        if type(self.state_scopes) is not tuple or any(
            type(scope) is not MemoryStateScope or not _is_deeply_immutable(scope)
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
        if len(managed_instruction_block_ids) != len(set(managed_instruction_block_ids)):
            raise ValueError("managed instruction block ids must be unique within a setup plan")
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
        workspace_targets: list[tuple[int, PurePosixPath]] = []
        for contribution_index, contribution in enumerate(self.contributions):
            if isinstance(contribution, WorkspaceOverlay):
                workspace_targets.extend(
                    (contribution_index, file.relative_path) for file in contribution.files
                )
            elif isinstance(contribution, MemoryStateMount):
                workspace_targets.append((contribution_index, contribution.mount_path))
        if any(
            first_contribution != second_contribution
            and _relative_paths_overlap(first_path, second_path)
            for index, (first_contribution, first_path) in enumerate(workspace_targets)
            for second_contribution, second_path in workspace_targets[index + 1 :]
        ):
            raise ValueError(
                "workspace contribution target paths must not overlap across contributions"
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
            if not getattr(self, name):
                raise ValueError(f"{name} must not be empty")
        validate_optional_sha256("prior_content_sha256", self.prior_content_sha256)


@dataclass(frozen=True)
class PreparedContributionRecordEntry:
    contribution_id: str
    integration_point: MemoryIntegrationPoint
    owner: str
    cleanup_descriptor: ContributionCleanupDescriptor

    def __post_init__(self) -> None:
        if self.cleanup_descriptor.contribution_id != self.contribution_id:
            raise ValueError("cleanup descriptor contribution_id must match prepared entry")
        if self.cleanup_descriptor.integration_point is not self.integration_point:
            raise ValueError("cleanup descriptor integration point must match prepared entry")
        if self.cleanup_descriptor.owner != self.owner:
            raise ValueError("cleanup descriptor owner must match prepared entry")


@dataclass(frozen=True)
class ContributionSetupRecordEntry:
    contribution_id: str
    integration_point: MemoryIntegrationPoint
    owner: str
    cleanup_descriptor: ContributionCleanupDescriptor
    prepared_sequence_number: int
    applied_sequence_number: int | None
    applied_content_sha256: str | None


@dataclass(frozen=True)
class AppliedMemorySetupRecord:
    mechanism_id: str
    coding_task_id: str
    entries: tuple[ContributionSetupRecordEntry, ...]
    setup_status: MemorySetupStatus
    phase_evidence_id: str

    def __post_init__(self) -> None:
        if not isinstance(self.phase_evidence_id, str) or not self.phase_evidence_id:
            raise ValueError("phase_evidence_id must be a non-empty string")

    @property
    def cleanup_order(self) -> tuple[ContributionCleanupDescriptor, ...]:
        return tuple(entry.cleanup_descriptor for entry in reversed(self.entries))


@dataclass(frozen=True)
class MemoryCleanupRecord:
    mechanism_id: str
    coding_task_id: str
    status: MemoryCleanupStatus
    removed_contribution_ids: tuple[str, ...]
    attribution: MemoryCleanupAttribution
    phase_evidence_id: str
    reason: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.phase_evidence_id, str) or not self.phase_evidence_id:
            raise ValueError("phase_evidence_id must be a non-empty string")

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
