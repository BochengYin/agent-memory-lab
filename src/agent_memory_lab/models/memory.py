"""Immutable memory setup declarations and setup/cleanup evidence records."""

from __future__ import annotations

from dataclasses import dataclass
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


@dataclass(frozen=True)
class MemoryStateScope:
    scope_id: str
    relative_path: PurePosixPath
    writable: bool


@dataclass(frozen=True)
class MemoryStateScopeView:
    scope_id: str
    content_sha256: str | None


@dataclass(frozen=True)
class MemoryStateView:
    scopes: tuple[MemoryStateScopeView, ...]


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
        if not self.mechanism_id or not self.coding_task_id:
            raise ValueError("mechanism_id and coding_task_id must not be empty")
        contribution_ids = [contribution.contribution_id for contribution in self.contributions]
        if len(contribution_ids) != len(set(contribution_ids)):
            raise ValueError("MemorySetupPlan contribution ids must be unique")
        scope_ids = [scope.scope_id for scope in self.state_scopes]
        if len(scope_ids) != len(set(scope_ids)):
            raise ValueError("MemorySetupPlan state scope ids must be unique")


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
