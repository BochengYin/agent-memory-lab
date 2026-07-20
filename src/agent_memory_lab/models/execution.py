"""High-level execution-environment requests and lifecycle evidence."""

import hashlib
import json
from dataclasses import dataclass, field
from enum import Enum
from math import isclose, isfinite
from pathlib import Path, PurePosixPath

from agent_memory_lab.authentication.models import AgentProvider
from agent_memory_lab.authentication.official_oauth import (
    CredentialRotationRegistrationRecord,
)
from agent_memory_lab.models.agent import CodingTaskSessionSummary
from agent_memory_lab.models.agent_setup import ResolvedAgentHook
from agent_memory_lab.models.memory import (
    MemoryMountTarget,
    MemoryStatePackageSeal,
    MemoryStatePathPolicy,
    validate_memory_mount_target_path,
    validate_stable_identifier,
)
from agent_memory_lab.models.policies import AttemptPolicy, PhaseDeadlinePolicy, ResolvedPolicies
from agent_memory_lab.models.tool_mediator import AuthoritativeToolDescriptor

_GATEWAY_CANONICAL_JSON_MAX_BYTES = 64 * 1024


@dataclass(frozen=True)
class HarnessSourceFileSeal:
    """Exact host-file identity and content authorized for one bind mount."""

    device: int
    inode: int
    mode: int
    content_sha256: str

    def __post_init__(self) -> None:
        if type(self.device) is not int or self.device < 0:
            raise ValueError("device must be a non-negative int")
        if type(self.inode) is not int or self.inode <= 0:
            raise ValueError("inode must be a positive int")
        if type(self.mode) is not int or not 0 <= self.mode <= 0o7777:
            raise ValueError("mode must be an int between 0 and 0o7777")
        if (
            not isinstance(self.content_sha256, str)
            or len(self.content_sha256) != 64
            or any(character not in "0123456789abcdef" for character in self.content_sha256)
        ):
            raise ValueError("content_sha256 must be a lowercase SHA-256 hex digest")


@dataclass(frozen=True)
class HarnessMemoryMountBinding:
    """A harness-resolved host source exposed in one isolated container namespace."""

    host_source: Path
    relative_target: PurePosixPath
    writable: bool
    mount_target: MemoryMountTarget = MemoryMountTarget.WORKSPACE
    path_policy: MemoryStatePathPolicy | None = None
    package_managed_seals: tuple[MemoryStatePackageSeal, ...] = ()
    source_file_seal: HarnessSourceFileSeal | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.host_source, Path):
            raise ValueError("host_source must be a Path")
        target = self.relative_target
        if (
            not isinstance(target, PurePosixPath)
            or target.is_absolute()
            or str(target) == "."
            or not target.parts
            or ".." in target.parts
            or "\x00" in str(target)
            or "," in str(target)
        ):
            raise ValueError("relative_target must be a non-empty strict POSIX relative path")
        if type(self.writable) is not bool:
            raise ValueError("writable must be a bool")
        if type(self.mount_target) is not MemoryMountTarget:
            raise ValueError("mount_target must be a MemoryMountTarget")
        if self.path_policy is not None and type(self.path_policy) is not MemoryStatePathPolicy:
            raise ValueError("path_policy must be a MemoryStatePathPolicy or None")
        if type(self.package_managed_seals) is not tuple or any(
            type(seal) is not MemoryStatePackageSeal for seal in self.package_managed_seals
        ):
            raise ValueError(
                "package_managed_seals must be a tuple of MemoryStatePackageSeal values"
            )
        expected_package_paths = (
            () if self.path_policy is None else self.path_policy.package_managed_readonly_paths
        )
        if (
            tuple(seal.relative_path for seal in self.package_managed_seals)
            != expected_package_paths
        ):
            raise ValueError("package-managed seals must exactly match the path policy")
        if not self.writable and self.path_policy is not None and self.path_policy.writable_paths:
            raise ValueError("a readonly binding cannot declare writable paths")
        if (
            self.source_file_seal is not None
            and type(self.source_file_seal) is not HarnessSourceFileSeal
        ):
            raise ValueError("source_file_seal must be a HarnessSourceFileSeal or None")
        if self.source_file_seal is not None and self.writable:
            raise ValueError("source_file_seal is valid only for a readonly file binding")
        if self.source_file_seal is not None and self.path_policy is not None:
            raise ValueError("a readonly file binding cannot declare a state path policy")
        validate_memory_mount_target_path(
            "relative_target",
            self.relative_target,
            self.mount_target,
        )


@dataclass(frozen=True)
class AuthoritativeHookDescriptor:
    """One exact provider-native hook resolution covered by formal admission."""

    contribution_id: str
    provider_id: str
    resolved_hook: ResolvedAgentHook

    def __post_init__(self) -> None:
        validate_stable_identifier("contribution_id", self.contribution_id)
        validate_stable_identifier("provider_id", self.provider_id)
        if type(self.resolved_hook) is not ResolvedAgentHook:
            raise ValueError("resolved_hook must be a ResolvedAgentHook")
        if self.resolved_hook.dispatch_policy.provider_id != self.provider_id:
            raise ValueError("resolved hook provider must match provider_id")

    @property
    def identity(self) -> tuple[str, str, str]:
        return (
            self.provider_id,
            self.contribution_id,
            self.resolved_hook.hook_id,
        )


@dataclass(frozen=True)
class CodingTaskHookAuthorization:
    """The complete canonical hook authorization for one CodingTask."""

    coding_task_id: str
    descriptors: tuple[AuthoritativeHookDescriptor, ...]

    def __post_init__(self) -> None:
        validate_stable_identifier("coding_task_id", self.coding_task_id)
        if type(self.descriptors) is not tuple or any(
            type(descriptor) is not AuthoritativeHookDescriptor for descriptor in self.descriptors
        ):
            raise ValueError("descriptors must be a tuple of AuthoritativeHookDescriptor values")
        identities = tuple(descriptor.identity for descriptor in self.descriptors)
        if identities != tuple(sorted(identities)) or len(identities) != len(set(identities)):
            raise ValueError("hook descriptors must have unique canonical identities")


@dataclass(frozen=True)
class HarnessHookHandlerBinding:
    """A sealed private handler source supplied only to the hook sidecar."""

    descriptor: AuthoritativeHookDescriptor
    host_source: Path
    source_file_seal: HarnessSourceFileSeal

    def __post_init__(self) -> None:
        if type(self.descriptor) is not AuthoritativeHookDescriptor:
            raise ValueError("descriptor must be an AuthoritativeHookDescriptor")
        if (
            not isinstance(self.host_source, Path)
            or not self.host_source.is_absolute()
            or "," in str(self.host_source)
        ):
            raise ValueError("host_source must be a strict absolute Path")
        if type(self.source_file_seal) is not HarnessSourceFileSeal:
            raise ValueError("source_file_seal must be a HarnessSourceFileSeal")
        if (
            self.source_file_seal.content_sha256
            != self.descriptor.resolved_hook.handler_content_sha256
        ):
            raise ValueError("handler source seal must match the admitted hook hash")


@dataclass(frozen=True)
class OpenCodingTaskEnvironmentRequest:
    candidate_source: Path
    task_position: int
    policy_resolution_id: str
    policies: ResolvedPolicies
    coding_task_id: str | None = None
    visible_guard_root: Path | None = None
    memory_mount_bindings: tuple[HarnessMemoryMountBinding, ...] = ()
    authoritative_tool_descriptors: tuple[AuthoritativeToolDescriptor, ...] = ()
    authoritative_hook_handlers: tuple[HarnessHookHandlerBinding, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.candidate_source, Path):
            raise ValueError("candidate_source must be a Path")
        if self.visible_guard_root is not None and not isinstance(self.visible_guard_root, Path):
            raise ValueError("visible_guard_root must be a Path or None")
        if self.coding_task_id is not None:
            validate_stable_identifier("coding_task_id", self.coding_task_id)
        _validate_policy_linked_task_request(
            self.task_position,
            self.policy_resolution_id,
            self.policies,
        )
        if type(self.memory_mount_bindings) is not tuple or any(
            type(binding) is not HarnessMemoryMountBinding for binding in self.memory_mount_bindings
        ):
            raise ValueError(
                "memory_mount_bindings must be a tuple of HarnessMemoryMountBinding values"
            )
        if type(self.authoritative_tool_descriptors) is not tuple or any(
            type(descriptor) is not AuthoritativeToolDescriptor
            for descriptor in self.authoritative_tool_descriptors
        ):
            raise ValueError(
                "authoritative_tool_descriptors must contain only authoritative descriptors"
            )
        descriptor_ids = tuple(
            descriptor.contribution_id for descriptor in self.authoritative_tool_descriptors
        )
        if descriptor_ids != tuple(sorted(descriptor_ids)) or len(descriptor_ids) != len(
            set(descriptor_ids)
        ):
            raise ValueError(
                "authoritative_tool_descriptors must use unique canonical contribution ids"
            )
        if type(self.authoritative_hook_handlers) is not tuple or any(
            type(binding) is not HarnessHookHandlerBinding
            for binding in self.authoritative_hook_handlers
        ):
            raise ValueError("authoritative_hook_handlers must contain only sealed hook bindings")
        hook_identities = tuple(
            binding.descriptor.identity for binding in self.authoritative_hook_handlers
        )
        if hook_identities != tuple(sorted(hook_identities)) or len(hook_identities) != len(
            set(hook_identities)
        ):
            raise ValueError(
                "authoritative_hook_handlers must use unique canonical hook identities"
            )
        targets = tuple(
            (binding.mount_target, binding.relative_target)
            for binding in self.memory_mount_bindings
        )
        if any(
            first_namespace is second_namespace
            and (first == second or first in second.parents or second in first.parents)
            for index, (first_namespace, first) in enumerate(targets)
            for second_namespace, second in targets[index + 1 :]
        ):
            raise ValueError("memory mount targets must not overlap within one namespace")


@dataclass(frozen=True)
class OpenAgentPhaseRequest:
    attempt_id: str
    attempt_policy: AttemptPolicy
    phase_deadline_policy: PhaseDeadlinePolicy

    def __post_init__(self) -> None:
        if type(self.attempt_id) is not str or not self.attempt_id:
            raise ValueError("attempt_id must be a non-empty string")
        if type(self.attempt_policy) is not AttemptPolicy:
            raise ValueError("attempt_policy must be an AttemptPolicy")
        if type(self.phase_deadline_policy) is not PhaseDeadlinePolicy:
            raise ValueError("phase_deadline_policy must be a PhaseDeadlinePolicy")


class AttemptGrantState(str, Enum):
    ACTIVE = "active"
    REVOKING = "revoking"
    REVOKED = "revoked"


class AgentPhaseExitReason(str, Enum):
    NORMAL = "normal"
    EXCEPTION = "exception"
    DEADLINE = "deadline"


@dataclass(frozen=True)
class AgentProcessStreamCaptureEvidence:
    """Bounded bytes retained from one host-observed process stream."""

    observed_bytes: int
    captured_bytes: int
    observed_sha256: str
    truncated: bool

    def __post_init__(self) -> None:
        if type(self.observed_bytes) is not int or self.observed_bytes < 0:
            raise ValueError("observed_bytes must be a non-negative int")
        if (
            type(self.captured_bytes) is not int
            or not 0 <= self.captured_bytes <= self.observed_bytes
        ):
            raise ValueError("captured_bytes must be between zero and observed_bytes")
        if (
            not isinstance(self.observed_sha256, str)
            or len(self.observed_sha256) != 64
            or any(character not in "0123456789abcdef" for character in self.observed_sha256)
        ):
            raise ValueError("observed_sha256 must be a lowercase SHA-256 hex digest")
        if type(self.truncated) is not bool:
            raise ValueError("truncated must be a bool")
        if not self.truncated and self.captured_bytes != self.observed_bytes:
            raise ValueError("an incomplete stream capture must be marked truncated")


@dataclass(frozen=True)
class AgentProcessOutputEvidence:
    """Strict aggregate quota and termination proof for stdout and stderr."""

    output_limit_bytes: int
    stdout: AgentProcessStreamCaptureEvidence
    stderr: AgentProcessStreamCaptureEvidence
    output_limit_exceeded: bool
    termination_requested: bool
    process_reaped: bool
    streams_drained: bool
    process_group_quiescent: bool

    def __post_init__(self) -> None:
        if type(self.output_limit_bytes) is not int or self.output_limit_bytes <= 0:
            raise ValueError("output_limit_bytes must be a positive int")
        if type(self.stdout) is not AgentProcessStreamCaptureEvidence:
            raise ValueError("stdout must be AgentProcessStreamCaptureEvidence")
        if type(self.stderr) is not AgentProcessStreamCaptureEvidence:
            raise ValueError("stderr must be AgentProcessStreamCaptureEvidence")
        if self.stdout.captured_bytes + self.stderr.captured_bytes > self.output_limit_bytes:
            raise ValueError("captured process output exceeds output_limit_bytes")
        for name, value in (
            ("output_limit_exceeded", self.output_limit_exceeded),
            ("termination_requested", self.termination_requested),
            ("process_reaped", self.process_reaped),
            ("streams_drained", self.streams_drained),
            ("process_group_quiescent", self.process_group_quiescent),
        ):
            if type(value) is not bool:
                raise ValueError(f"{name} must be a bool")
        if self.output_limit_exceeded and not (
            self.termination_requested and (self.stdout.truncated or self.stderr.truncated)
        ):
            raise ValueError(
                "an output-limit termination requires termination and truncation evidence"
            )
        if not self.streams_drained and not (self.stdout.truncated and self.stderr.truncated):
            raise ValueError("undrained process streams must be marked truncated")

    @property
    def lifecycle_proven(self) -> bool:
        """Whether host process resources are fully quiescent and observable."""

        return self.process_reaped and self.streams_drained and self.process_group_quiescent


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
    output_evidence: AgentProcessOutputEvidence | None = None
    error_kind: str | None = None

    def __post_init__(self) -> None:
        if (
            isinstance(self.sequence_number, bool)
            or not isinstance(self.sequence_number, int)
            or self.sequence_number <= 0
        ):
            raise ValueError("transcript sequence_number must be a positive integer")
        if (
            type(self.arguments) is not tuple
            or not self.arguments
            or any(type(argument) is not str or not argument for argument in self.arguments)
        ):
            raise ValueError("transcript arguments must be a tuple of non-empty strings")
        if (
            type(self.working_directory) is not PurePosixPath
            or self.working_directory.is_absolute()
            or ".." in self.working_directory.parts
        ):
            raise ValueError("transcript working_directory must stay inside the workspace")
        for name in ("started_monotonic", "ended_monotonic"):
            value = getattr(self, name)
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not isfinite(value)
            ):
                raise ValueError(f"{name} must be a finite number")
        if self.ended_monotonic < self.started_monotonic:
            raise ValueError("transcript timestamps are out of order")
        if self.exit_code is not None and (
            isinstance(self.exit_code, bool) or not isinstance(self.exit_code, int)
        ):
            raise ValueError("exit_code must be an integer or None")
        for name in ("stdout", "stderr"):
            if type(getattr(self, name)) is not str:
                raise ValueError(f"{name} must be a string")
        if self.error_kind is not None and (
            type(self.error_kind) is not str or not self.error_kind
        ):
            raise ValueError("error_kind must be a non-empty string or None")
        if (self.exit_code is None) == (self.error_kind is None):
            raise ValueError("transcript entry requires exactly one result or error")
        if (
            self.output_evidence is not None
            and type(self.output_evidence) is not AgentProcessOutputEvidence
        ):
            raise ValueError("output_evidence must be AgentProcessOutputEvidence or None")


@dataclass(frozen=True)
class AgentPhaseUsageEvidence:
    model_request_count: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    usage_observed: bool = False

    def __post_init__(self) -> None:
        for name in (
            "model_request_count",
            "input_tokens",
            "output_tokens",
            "total_tokens",
        ):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"{name} must be a non-negative integer")
        if self.total_tokens != self.input_tokens + self.output_tokens:
            raise ValueError("total_tokens must equal input_tokens plus output_tokens")
        if type(self.usage_observed) is not bool:
            raise ValueError("usage_observed must be a bool")
        if not self.usage_observed and any(
            (
                self.model_request_count,
                self.input_tokens,
                self.output_tokens,
                self.total_tokens,
            )
        ):
            raise ValueError("unobserved Agent usage cannot contain numeric claims")


def _validated_gateway_canonical_bytes(
    *,
    field_name: str,
    value: str,
    content_sha256: str,
) -> bytes:
    if type(value) is not str or not value:
        raise ValueError(f"{field_name} must be non-empty canonical JSON text")
    encoded = value.encode("utf-8")
    if len(encoded) > _GATEWAY_CANONICAL_JSON_MAX_BYTES:
        raise ValueError(f"{field_name} exceeds the canonical JSON size limit")
    if (
        type(content_sha256) is not str
        or len(content_sha256) != 64
        or any(character not in "0123456789abcdef" for character in content_sha256)
        or hashlib.sha256(encoded).hexdigest() != content_sha256
    ):
        raise ValueError(f"{field_name} content SHA-256 is invalid")
    return encoded


@dataclass(frozen=True)
class AuthoritativeGatewayCloseEvidence:
    """Secret-free terminal gateway facts retained with a formal Agent phase.

    This projection deliberately contains the facts needed to audit attribution and
    the REVOKING barrier.  Only the production execution adapter constructs it from
    the gateway's terminal ``AttemptGrantEvidence``; the credential-free adapter
    never receives an injection point for it.
    """

    coding_task_id: str
    gateway_identity_id: str
    attempt_id: str
    grant_id: str
    provider: AgentProvider
    model_runtime_content_sha256: str
    model_runtime_observation_content_sha256: str
    model_runtime_observation_canonical_json: str
    attempt_gateway_policy_content_sha256: str
    attempt_gateway_policy_canonical_json: str
    gateway_policy_evidence_content_sha256: str
    gateway_policy_evidence_canonical_json: str
    gateway_policy_compliant: bool
    model_request_count: int
    oauth_request_count: int
    input_tokens: int
    output_tokens: int
    cache_read_input_tokens: int
    cache_creation_input_tokens: int
    model_cancelled_inflight_request_count: int
    oauth_cancelled_inflight_request_count: int
    late_model_usage_event_count: int
    model_usage_event_count: int
    unknown_late_usage_event_count: int
    model_active_request_count_at_seal: int
    oauth_active_request_count_at_seal: int
    process_active_count_at_seal: int
    agent_process_streams_drained: bool
    model_gateway_streams_drained: bool
    oauth_gateway_streams_drained: bool
    model_usage_segment_sealed: bool
    oauth_usage_segment_sealed: bool
    model_grant_state_transitions: tuple[AttemptGrantState, ...]
    oauth_grant_state_transitions: tuple[AttemptGrantState, ...]
    raw_provider_output_persisted: bool = False

    def __post_init__(self) -> None:
        for name in (
            "coding_task_id",
            "gateway_identity_id",
            "attempt_id",
            "grant_id",
        ):
            validate_stable_identifier(name, getattr(self, name))
        if type(self.provider) is not AgentProvider:
            raise ValueError("provider must be an AgentProvider")
        if (
            type(self.model_runtime_content_sha256) is not str
            or len(self.model_runtime_content_sha256) != 64
            or any(
                character not in "0123456789abcdef"
                for character in self.model_runtime_content_sha256
            )
        ):
            raise ValueError("model_runtime_content_sha256 must be a lowercase SHA-256")
        model_runtime_observation_bytes = _validated_gateway_canonical_bytes(
            field_name="model_runtime_observation_canonical_json",
            value=self.model_runtime_observation_canonical_json,
            content_sha256=(
                self.model_runtime_observation_content_sha256
            ),
        )
        attempt_gateway_policy_bytes = _validated_gateway_canonical_bytes(
            field_name="attempt_gateway_policy_canonical_json",
            value=self.attempt_gateway_policy_canonical_json,
            content_sha256=self.attempt_gateway_policy_content_sha256,
        )
        gateway_policy_evidence_bytes = _validated_gateway_canonical_bytes(
            field_name="gateway_policy_evidence_canonical_json",
            value=self.gateway_policy_evidence_canonical_json,
            content_sha256=self.gateway_policy_evidence_content_sha256,
        )
        from agent_memory_lab.model_gateway.attempt_grant import (
            GatewayModelRuntimeObservationEvidence,
            gateway_model_runtime_observation_payload,
        )
        from agent_memory_lab.model_gateway.policy import (
            AttemptGatewayPolicy,
            AttemptGatewayPolicyEvidence,
            GatewayDenialCategory,
        )

        model_runtime_observation = (
            GatewayModelRuntimeObservationEvidence.from_canonical_bytes(
                model_runtime_observation_bytes
            )
        )
        attempt_gateway_policy = AttemptGatewayPolicy.from_canonical_bytes(
            attempt_gateway_policy_bytes
        )
        gateway_policy_evidence = AttemptGatewayPolicyEvidence.from_canonical_bytes(
            gateway_policy_evidence_bytes,
            policy=attempt_gateway_policy,
        )
        model_runtime_payload = gateway_model_runtime_observation_payload(
            model_runtime_observation
        )["model_runtime"]
        model_runtime_sha256 = hashlib.sha256(
            json.dumps(
                model_runtime_payload,
                allow_nan=False,
                ensure_ascii=True,
                separators=(",", ":"),
                sort_keys=True,
            ).encode("utf-8")
        ).hexdigest()
        if model_runtime_observation.provider is not self.provider:
            raise ValueError(
                "model runtime observation must match the formal provider"
            )
        if model_runtime_sha256 != self.model_runtime_content_sha256:
            raise ValueError(
                "model runtime observation must match model_runtime_content_sha256"
            )
        if self.gateway_policy_compliant is not True:
            raise ValueError("gateway_policy_compliant must be true for terminal evidence")
        for name in (
            "model_request_count",
            "oauth_request_count",
            "input_tokens",
            "output_tokens",
            "cache_read_input_tokens",
            "cache_creation_input_tokens",
            "model_cancelled_inflight_request_count",
            "oauth_cancelled_inflight_request_count",
            "late_model_usage_event_count",
            "model_usage_event_count",
            "unknown_late_usage_event_count",
            "model_active_request_count_at_seal",
            "oauth_active_request_count_at_seal",
            "process_active_count_at_seal",
        ):
            value = getattr(self, name)
            if type(value) is not int or value < 0:
                raise ValueError(f"{name} must be a non-negative integer")
        if (
            model_runtime_observation.inference_request_count
            != self.model_request_count
        ):
            raise ValueError(
                "model runtime observation must match formal request counts"
            )
        local_catalog_fallback_denial_count = sum(
            denial.count
            for denial in gateway_policy_evidence.model.denials
            if denial.category
            is GatewayDenialCategory.LOCAL_CATALOG_FALLBACK
        )
        if (
            model_runtime_observation.local_catalog_fallback_request_count
            != local_catalog_fallback_denial_count
        ):
            raise ValueError(
                "model runtime catalog fallback observation must match "
                "gateway policy denials"
            )
        if (
            gateway_policy_evidence.model.provider_request_count
            != self.model_request_count
            or gateway_policy_evidence.oauth.provider_request_count
            != self.oauth_request_count
        ):
            raise ValueError(
                "gateway policy evidence provider request counts must match "
                "the authoritative gateway totals"
            )
        if (
            gateway_policy_evidence.model.active_request_count_at_seal
            != self.model_active_request_count_at_seal
            or gateway_policy_evidence.oauth.active_request_count_at_seal
            != self.oauth_active_request_count_at_seal
        ):
            raise ValueError(
                "gateway policy evidence active request counts must match "
                "the authoritative gateway seal"
            )
        if (
            gateway_policy_evidence.policy_compliant
            is not self.gateway_policy_compliant
        ):
            raise ValueError(
                "gateway policy evidence policy compliance must match "
                "the authoritative gateway verdict"
            )
        if self.unknown_late_usage_event_count != 0:
            raise ValueError("unknown late usage cannot enter formal evidence")
        if self.late_model_usage_event_count > self.model_usage_event_count:
            raise ValueError("late model usage cannot exceed all model usage events")
        if any(
            (
                self.model_active_request_count_at_seal,
                self.oauth_active_request_count_at_seal,
                self.process_active_count_at_seal,
            )
        ):
            raise ValueError("authoritative gateway evidence cannot seal active work")
        for name in (
            "agent_process_streams_drained",
            "model_gateway_streams_drained",
            "oauth_gateway_streams_drained",
            "model_usage_segment_sealed",
            "oauth_usage_segment_sealed",
        ):
            if getattr(self, name) is not True:
                raise ValueError(f"{name} must be proven")
        expected = (
            AttemptGrantState.ACTIVE,
            AttemptGrantState.REVOKING,
            AttemptGrantState.REVOKED,
        )
        if (
            self.model_grant_state_transitions != expected
            or self.oauth_grant_state_transitions != expected
        ):
            raise ValueError("gateway surfaces must retain exact terminal transitions")
        if self.raw_provider_output_persisted is not False:
            raise ValueError("raw provider output cannot enter formal evidence")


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
    authoritative_gateway_close: AuthoritativeGatewayCloseEvidence | None = None
    credential_rotation_registration: CredentialRotationRegistrationRecord | None = None

    def __post_init__(self) -> None:
        for name in ("attempt_id", "grant_id", "evidence_segment_id"):
            if type(getattr(self, name)) is not str or not getattr(self, name):
                raise ValueError(f"{name} must be a non-empty string")
        if type(self.grant_state) is not AttemptGrantState:
            raise ValueError("grant_state must be an AttemptGrantState")
        for name in (
            "resolved_agent_phase_timeout_seconds",
            "resolved_agent_phase_close_timeout_seconds",
        ):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ValueError(f"{name} must be a positive integer")
        for name in (
            "evidence_segment_sealed",
            "environment_quiescent",
            "transcript_segment_sealed",
            "usage_segment_sealed",
            "streams_drained",
        ):
            if type(getattr(self, name)) is not bool:
                raise ValueError(f"{name} must be a bool")
        for name in ("active_request_count_at_seal", "gateway_active_request_count_at_seal"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"{name} must be a non-negative integer")
        for name in (
            "agent_started_monotonic",
            "agent_deadline_monotonic",
            "agent_ended_monotonic",
            "close_started_monotonic",
            "close_deadline_monotonic",
            "close_ended_monotonic",
        ):
            value = getattr(self, name)
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not isfinite(value)
            ):
                raise ValueError(f"{name} must be a finite number")
        if type(self.exit_reason) is not AgentPhaseExitReason:
            raise ValueError("exit_reason must be an AgentPhaseExitReason")
        if type(self.grant_state_transitions) is not tuple or any(
            type(state) is not AttemptGrantState for state in self.grant_state_transitions
        ):
            raise ValueError("grant_state_transitions must contain AttemptGrantState values")
        if type(self.process_transcript) is not tuple or any(
            type(entry) is not AgentProcessTranscriptEntry for entry in self.process_transcript
        ):
            raise ValueError(
                "process_transcript must be a tuple of AgentProcessTranscriptEntry values"
            )
        if type(self.model_usage) is not AgentPhaseUsageEvidence:
            raise ValueError("model_usage must be AgentPhaseUsageEvidence")
        if (
            self.authoritative_gateway_close is not None
            and type(self.authoritative_gateway_close) is not AuthoritativeGatewayCloseEvidence
        ):
            raise ValueError(
                "authoritative_gateway_close must be AuthoritativeGatewayCloseEvidence or None"
            )
        if (
            self.credential_rotation_registration is not None
            and type(self.credential_rotation_registration)
            is not CredentialRotationRegistrationRecord
        ):
            raise ValueError(
                "credential_rotation_registration must be a "
                "CredentialRotationRegistrationRecord or None"
            )
        if (
            self.credential_rotation_registration is not None
            and self.authoritative_gateway_close is None
        ):
            raise ValueError(
                "credential rotation registration requires authoritative gateway close evidence"
            )
        if self.model_usage.usage_observed and self.authoritative_gateway_close is None:
            raise ValueError("observed model usage requires authoritative gateway close evidence")
        if self.authoritative_gateway_close is not None:
            gateway = self.authoritative_gateway_close
            rotation = self.credential_rotation_registration
            if rotation is not None and (
                rotation.coding_task_id != gateway.coding_task_id
                or rotation.gateway_identity_id != gateway.gateway_identity_id
            ):
                raise ValueError(
                    "credential rotation registration must match the "
                    "authoritative gateway close identity"
                )
            if (
                rotation is not None
                and rotation.secret_registration.generation_id
                != f"{self.attempt_id}:oauth-rotation"
            ):
                raise ValueError(
                    "credential rotation generation must match the Agent phase attempt"
                )
            if (
                gateway.attempt_id != self.attempt_id
                or gateway.grant_id != self.grant_id
                or gateway.model_request_count != self.model_usage.model_request_count
                or gateway.input_tokens != self.model_usage.input_tokens
                or gateway.output_tokens != self.model_usage.output_tokens
                or gateway.input_tokens + gateway.output_tokens != self.model_usage.total_tokens
                or not self.model_usage.usage_observed
                or gateway.model_active_request_count_at_seal
                + gateway.oauth_active_request_count_at_seal
                != self.gateway_active_request_count_at_seal
                or not (
                    gateway.agent_process_streams_drained
                    and gateway.model_gateway_streams_drained
                    and gateway.oauth_gateway_streams_drained
                    and self.streams_drained
                )
            ):
                raise ValueError("Agent usage and terminal gateway evidence must match exactly")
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
        expected_close_start = (
            self.agent_deadline_monotonic
            if self.exit_reason is AgentPhaseExitReason.DEADLINE
            else self.agent_ended_monotonic
        )
        if not (
            self.agent_started_monotonic <= self.agent_ended_monotonic
            and isclose(self.close_started_monotonic, expected_close_start)
            and self.close_started_monotonic <= self.close_ended_monotonic
            and self.agent_ended_monotonic <= self.close_ended_monotonic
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
        if self.close_ended_monotonic >= self.close_deadline_monotonic:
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
        if type(self.coding_task_id) is not str or not self.coding_task_id:
            raise ValueError("coding_task_id must be a non-empty string")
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
        if (
            isinstance(self.task_position, bool)
            or not isinstance(self.task_position, int)
            or self.task_position <= 0
        ):
            raise ValueError("task_position must be a positive integer")
        if type(self.session_summary) is not CodingTaskSessionSummary:
            raise ValueError("session_summary must be a CodingTaskSessionSummary")
        if (
            isinstance(self.finalize_call_count, bool)
            or not isinstance(self.finalize_call_count, int)
            or self.finalize_call_count != 1
        ):
            raise ValueError("finalize_call_count must be exactly one")
        for name in (
            "candidate_code_read_only",
            "network_disabled",
            "model_gateway_available",
        ):
            if type(getattr(self, name)) is not bool:
                raise ValueError(f"{name} must be a bool")
        if not isinstance(self.phase_evidence_id, str) or not self.phase_evidence_id:
            raise ValueError("phase_evidence_id must be a non-empty string")
        if not self.session_summary.finalized:
            raise ValueError("FinalizationEvidence requires a finalized session summary")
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
    if type(policy_resolution_id) is not str or not policy_resolution_id:
        raise ValueError("policy_resolution_id must be a non-empty string")
    if type(policies) is not ResolvedPolicies:
        raise ValueError("policies must be ResolvedPolicies")
