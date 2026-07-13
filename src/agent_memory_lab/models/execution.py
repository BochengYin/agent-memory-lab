"""High-level execution-environment requests and lifecycle evidence."""

from dataclasses import dataclass, field
from enum import Enum
from math import isclose
from pathlib import Path, PurePosixPath

from agent_memory_lab.models.agent import CodingTaskSessionSummary
from agent_memory_lab.models.policies import AttemptPolicy, PhaseDeadlinePolicy, ResolvedPolicies


@dataclass(frozen=True)
class HarnessMemoryMountBinding:
    """A harness-resolved host source exposed below the candidate workspace."""

    host_source: Path
    workspace_relative_target: PurePosixPath
    writable: bool

    def __post_init__(self) -> None:
        if not isinstance(self.host_source, Path):
            raise ValueError("host_source must be a Path")
        target = self.workspace_relative_target
        if (
            not isinstance(target, PurePosixPath)
            or target.is_absolute()
            or str(target) == "."
            or not target.parts
            or ".." in target.parts
            or "\x00" in str(target)
            or "," in str(target)
        ):
            raise ValueError(
                "workspace_relative_target must be a non-empty strict POSIX relative path"
            )
        if type(self.writable) is not bool:
            raise ValueError("writable must be a bool")


@dataclass(frozen=True)
class OpenCodingTaskEnvironmentRequest:
    candidate_source: Path
    task_position: int
    policy_resolution_id: str
    policies: ResolvedPolicies
    visible_guard_root: Path | None = None
    memory_mount_bindings: tuple[HarnessMemoryMountBinding, ...] = ()

    def __post_init__(self) -> None:
        _validate_policy_linked_task_request(
            self.task_position,
            self.policy_resolution_id,
            self.policies,
        )
        if not isinstance(self.memory_mount_bindings, tuple) or any(
            not isinstance(binding, HarnessMemoryMountBinding)
            for binding in self.memory_mount_bindings
        ):
            raise ValueError(
                "memory_mount_bindings must be a tuple of HarnessMemoryMountBinding values"
            )
        targets = tuple(binding.workspace_relative_target for binding in self.memory_mount_bindings)
        if any(
            first == second or first in second.parents or second in first.parents
            for index, first in enumerate(targets)
            for second in targets[index + 1 :]
        ):
            raise ValueError("memory mount workspace targets must not overlap")


@dataclass(frozen=True)
class OpenAgentPhaseRequest:
    attempt_id: str
    attempt_policy: AttemptPolicy
    phase_deadline_policy: PhaseDeadlinePolicy

    def __post_init__(self) -> None:
        if not self.attempt_id:
            raise ValueError("attempt_id must not be empty")


class AttemptGrantState(str, Enum):
    ACTIVE = "active"
    REVOKING = "revoking"
    REVOKED = "revoked"


class AgentPhaseExitReason(str, Enum):
    NORMAL = "normal"
    EXCEPTION = "exception"
    DEADLINE = "deadline"


@dataclass(frozen=True)
class AgentProcessTranscriptEntry:
    sequence_number: int
    arguments: tuple[str, ...]
    working_directory: PurePosixPath
    started_monotonic: float
    ended_monotonic: float
    exit_code: int | None
    stdout: str
    stderr: str
    error_kind: str | None = None

    def __post_init__(self) -> None:
        if self.sequence_number <= 0:
            raise ValueError("transcript sequence_number must be positive")
        if not self.arguments or any(not argument for argument in self.arguments):
            raise ValueError("transcript arguments must not be empty")
        if self.working_directory.is_absolute() or ".." in self.working_directory.parts:
            raise ValueError("transcript working_directory must stay inside the workspace")
        if self.ended_monotonic < self.started_monotonic:
            raise ValueError("transcript timestamps are out of order")
        if (self.exit_code is None) == (self.error_kind is None):
            raise ValueError("transcript entry requires exactly one result or error")


@dataclass(frozen=True)
class AgentPhaseUsageEvidence:
    model_request_count: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0

    def __post_init__(self) -> None:
        if (
            min(
                self.model_request_count,
                self.input_tokens,
                self.output_tokens,
                self.total_tokens,
            )
            < 0
        ):
            raise ValueError("Agent phase usage values must not be negative")
        if self.total_tokens != self.input_tokens + self.output_tokens:
            raise ValueError("total_tokens must equal input_tokens plus output_tokens")


@dataclass(frozen=True)
class AgentPhaseEvidence:
    attempt_id: str
    grant_id: str
    evidence_segment_id: str
    grant_state: AttemptGrantState
    evidence_segment_sealed: bool
    environment_quiescent: bool
    active_request_count_at_seal: int
    exit_reason: AgentPhaseExitReason
    resolved_agent_phase_timeout_seconds: int
    resolved_agent_phase_close_timeout_seconds: int
    agent_started_monotonic: float
    agent_deadline_monotonic: float
    agent_ended_monotonic: float
    close_started_monotonic: float
    close_deadline_monotonic: float
    close_ended_monotonic: float
    grant_state_transitions: tuple[AttemptGrantState, ...] = (
        AttemptGrantState.ACTIVE,
        AttemptGrantState.REVOKING,
        AttemptGrantState.REVOKED,
    )
    process_transcript: tuple[AgentProcessTranscriptEntry, ...] = ()
    model_usage: AgentPhaseUsageEvidence = field(default_factory=AgentPhaseUsageEvidence)
    transcript_segment_sealed: bool = True
    usage_segment_sealed: bool = True
    streams_drained: bool = True
    gateway_active_request_count_at_seal: int = 0

    def __post_init__(self) -> None:
        for name in ("attempt_id", "grant_id", "evidence_segment_id"):
            if not getattr(self, name):
                raise ValueError(f"{name} must not be empty")
        for name in (
            "resolved_agent_phase_timeout_seconds",
            "resolved_agent_phase_close_timeout_seconds",
        ):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ValueError(f"{name} must be a positive integer")
        if self.grant_state is not AttemptGrantState.REVOKED:
            raise ValueError("sealed Agent phase evidence requires a revoked grant")
        if self.grant_state_transitions != (
            AttemptGrantState.ACTIVE,
            AttemptGrantState.REVOKING,
            AttemptGrantState.REVOKED,
        ):
            raise ValueError("AttemptGrant must follow ACTIVE -> REVOKING -> REVOKED")
        if not (
            self.evidence_segment_sealed
            and self.transcript_segment_sealed
            and self.usage_segment_sealed
            and self.streams_drained
            and self.environment_quiescent
        ):
            raise ValueError("sealed Agent phase evidence requires a sealed quiescent segment")
        if self.active_request_count_at_seal != 0 or self.gateway_active_request_count_at_seal != 0:
            raise ValueError("Agent phase evidence cannot seal with active requests")
        if not (
            self.agent_started_monotonic
            <= self.agent_ended_monotonic
            <= self.close_started_monotonic
            <= self.close_ended_monotonic
        ):
            raise ValueError("Agent phase and close timestamps are out of order")
        if self.agent_deadline_monotonic <= self.agent_started_monotonic:
            raise ValueError("Agent deadline must follow Agent phase start")
        if self.close_deadline_monotonic <= self.close_started_monotonic:
            raise ValueError("close deadline must follow close barrier start")
        if not isclose(
            self.agent_deadline_monotonic - self.agent_started_monotonic,
            self.resolved_agent_phase_timeout_seconds,
        ):
            raise ValueError("Agent deadline must match resolved timeout")
        if not isclose(
            self.close_deadline_monotonic - self.close_started_monotonic,
            self.resolved_agent_phase_close_timeout_seconds,
        ):
            raise ValueError("close deadline must match resolved timeout")
        if self.close_ended_monotonic > self.close_deadline_monotonic:
            raise ValueError("close barrier evidence cannot exceed its deadline")
        if (
            self.exit_reason is AgentPhaseExitReason.DEADLINE
            and self.agent_ended_monotonic < self.agent_deadline_monotonic
        ):
            raise ValueError("deadline exit cannot precede the Agent deadline")
        if (
            self.exit_reason is not AgentPhaseExitReason.DEADLINE
            and self.agent_ended_monotonic > self.agent_deadline_monotonic
        ):
            raise ValueError("non-deadline Agent exit cannot exceed its deadline")
        if tuple(entry.sequence_number for entry in self.process_transcript) != tuple(
            range(1, len(self.process_transcript) + 1)
        ):
            raise ValueError("process transcript sequence must be contiguous")
        if any(
            entry.started_monotonic < self.agent_started_monotonic
            or entry.ended_monotonic > self.close_ended_monotonic
            for entry in self.process_transcript
        ):
            raise ValueError("process transcript entries must stay inside the evidence segment")


@dataclass(frozen=True)
class OpenFinalizationPhaseRequest:
    coding_task_id: str
    task_position: int
    policy_resolution_id: str
    policies: ResolvedPolicies

    def __post_init__(self) -> None:
        if not self.coding_task_id:
            raise ValueError("coding_task_id must not be empty")
        _validate_policy_linked_task_request(
            self.task_position,
            self.policy_resolution_id,
            self.policies,
        )

    @property
    def phase_deadline_policy(self) -> PhaseDeadlinePolicy:
        return self.policies.phase_deadline_policy


@dataclass(frozen=True)
class FinalizationEvidence:
    task_position: int
    session_summary: CodingTaskSessionSummary
    finalize_call_count: int
    candidate_code_read_only: bool
    network_disabled: bool
    model_gateway_available: bool
    phase_evidence_id: str

    def __post_init__(self) -> None:
        if self.task_position <= 0:
            raise ValueError("task_position must be positive")
        if not isinstance(self.phase_evidence_id, str) or not self.phase_evidence_id:
            raise ValueError("phase_evidence_id must be a non-empty string")
        if not self.session_summary.finalized:
            raise ValueError("FinalizationEvidence requires a finalized session summary")
        if self.finalize_call_count != 1:
            raise ValueError("finalize_call_count must be exactly one")
        if not self.candidate_code_read_only or not self.network_disabled:
            raise ValueError("finalization must be read-only and network-free")
        if self.model_gateway_available or self.session_summary.model_usage != 0:
            raise ValueError("finalization cannot have a model grant or model usage")


def _validate_policy_linked_task_request(
    task_position: int,
    policy_resolution_id: str,
    policies: ResolvedPolicies,
) -> None:
    if isinstance(task_position, bool) or not isinstance(task_position, int) or task_position <= 0:
        raise ValueError("task_position must be positive")
    if not isinstance(policy_resolution_id, str) or not policy_resolution_id:
        raise ValueError("policy_resolution_id must be a non-empty string")
    if not isinstance(policies, ResolvedPolicies):
        raise ValueError("policies must be ResolvedPolicies")
