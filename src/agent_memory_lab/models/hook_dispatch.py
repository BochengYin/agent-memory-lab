"""Typed identity, effect, and admission policy for provider-native hook dispatch."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path, PurePosixPath

from agent_memory_lab.models.memory import validate_stable_identifier

HOOK_DISPATCH_RELAY_ENTRYPOINT = PurePosixPath("/opt/agent-memory-lab/bin/hook-dispatch-relay")


class HookEffectPolicy(StrEnum):
    """The complete external effect a hook handler is allowed to produce."""

    CONTEXT_ONLY_READ_ONLY = "context_only_read_only"
    MEMORY_STATE_MUTATING = "memory_state_mutating"
    WORKSPACE_MUTATING = "workspace_mutating"


class HookEventIdentitySource(StrEnum):
    """The identity available to the harness for one provider delivery."""

    PROVIDER_NATIVE_EVENT_ID = "provider_native_event_id"
    HARNESS_DISPATCH_ID = "harness_dispatch_id"


class HookDispatchDeduplicationPolicy(StrEnum):
    """The only dispatches the relay is allowed to merge."""

    PROVIDER_NATIVE_EVENT_ID = "provider_native_event_id"
    SAME_DISPATCH_ID_TRANSPORT_RETRY_ONLY = "same_dispatch_id_transport_retry_only"


class HookDispatchAdmissionError(ValueError):
    """A hook dispatch contract cannot be admitted without changing its semantics."""


@dataclass(frozen=True)
class HookCadenceEffectEvidence:
    """One pinned live result proving cadence and repeated-dispatch effect for a CLI pin."""

    evidence_id: str
    provider_id: str
    native_hook_contract_version: str
    content_sha256: str

    def __post_init__(self) -> None:
        for name in ("evidence_id", "provider_id", "native_hook_contract_version"):
            validate_stable_identifier(name, getattr(self, name))
        _require_sha256("content_sha256", self.content_sha256)


@dataclass(frozen=True)
class HookDispatchPolicy:
    """Resolved hook identity/effect policy retained as formal resolution evidence."""

    provider_id: str
    native_hook_contract_version: str
    effect_policy: HookEffectPolicy
    identity_source: HookEventIdentitySource
    deduplication_policy: HookDispatchDeduplicationPolicy
    cadence_effect_evidence: HookCadenceEffectEvidence | None
    provider_exactly_once_claimed: bool = False

    def __post_init__(self) -> None:
        for name in ("provider_id", "native_hook_contract_version"):
            validate_stable_identifier(name, getattr(self, name))
        if type(self.effect_policy) is not HookEffectPolicy:
            raise ValueError("effect_policy must be a HookEffectPolicy")
        if type(self.identity_source) is not HookEventIdentitySource:
            raise ValueError("identity_source must be a HookEventIdentitySource")
        if type(self.deduplication_policy) is not HookDispatchDeduplicationPolicy:
            raise ValueError("deduplication_policy must be a HookDispatchDeduplicationPolicy")
        if (
            self.cadence_effect_evidence is not None
            and type(self.cadence_effect_evidence) is not HookCadenceEffectEvidence
        ):
            raise ValueError("cadence_effect_evidence must be HookCadenceEffectEvidence or None")
        if type(self.provider_exactly_once_claimed) is not bool:
            raise ValueError("provider_exactly_once_claimed must be a bool")
        if self.provider_exactly_once_claimed:
            raise ValueError("the harness must not claim provider-level exactly-once delivery")

    @property
    def formal_admission_ready(self) -> bool:
        if self.effect_policy is HookEffectPolicy.CONTEXT_ONLY_READ_ONLY:
            return self.cadence_effect_evidence is not None
        return self.identity_source is HookEventIdentitySource.PROVIDER_NATIVE_EVENT_ID


def resolve_hook_dispatch_policy(
    *,
    provider_id: str,
    native_hook_contract_version: str,
    effect_policy: HookEffectPolicy,
    provider_native_event_id_available: bool,
    cadence_effect_evidence: HookCadenceEffectEvidence | None = None,
) -> HookDispatchPolicy:
    """Resolve one provider/hook pair, failing closed for unsafe fallback effects."""

    if type(effect_policy) is not HookEffectPolicy:
        raise HookDispatchAdmissionError("effect_policy must be a HookEffectPolicy")
    if type(provider_native_event_id_available) is not bool:
        raise HookDispatchAdmissionError("provider_native_event_id_available must be a bool")
    if cadence_effect_evidence is not None and (
        cadence_effect_evidence.provider_id != provider_id
        or cadence_effect_evidence.native_hook_contract_version != native_hook_contract_version
    ):
        raise HookDispatchAdmissionError(
            "pinned cadence/effect evidence does not match the provider hook contract"
        )
    if not provider_native_event_id_available and effect_policy is not (
        HookEffectPolicy.CONTEXT_ONLY_READ_ONLY
    ):
        raise HookDispatchAdmissionError(
            "a hook without a provider native event id must be context-only/read-only"
        )
    identity_source = (
        HookEventIdentitySource.PROVIDER_NATIVE_EVENT_ID
        if provider_native_event_id_available
        else HookEventIdentitySource.HARNESS_DISPATCH_ID
    )
    deduplication_policy = (
        HookDispatchDeduplicationPolicy.PROVIDER_NATIVE_EVENT_ID
        if provider_native_event_id_available
        else HookDispatchDeduplicationPolicy.SAME_DISPATCH_ID_TRANSPORT_RETRY_ONLY
    )
    return HookDispatchPolicy(
        provider_id=provider_id,
        native_hook_contract_version=native_hook_contract_version,
        effect_policy=effect_policy,
        identity_source=identity_source,
        deduplication_policy=deduplication_policy,
        cadence_effect_evidence=cadence_effect_evidence,
    )


def require_formal_hook_dispatch_admission(policy: HookDispatchPolicy) -> None:
    """Reject an unresolved fallback at the formal-admission seam."""

    if type(policy) is not HookDispatchPolicy:
        raise HookDispatchAdmissionError("policy must be a HookDispatchPolicy")
    if not policy.formal_admission_ready:
        raise HookDispatchAdmissionError(
            "formal hook dispatch requires pinned read-only cadence/effect evidence "
            "or a provider native event id for mutating effects"
        )


def _require_sha256(name: str, value: object) -> None:
    if (
        not isinstance(value, str)
        or len(value) != 64
        or any(character not in "0123456789abcdef" for character in value)
    ):
        raise ValueError(f"{name} must be a lowercase SHA-256 digest")


@dataclass(frozen=True)
class HookHandlerDescriptor:
    """One immutable local handler admitted behind the harness relay."""

    provider_id: str
    contribution_id: str
    hook_id: str
    native_event: str
    handler_path: Path
    handler_content_sha256: str
    effect_policy: HookEffectPolicy
    dispatch_policy: HookDispatchPolicy
    timeout_seconds: float
    termination_timeout_seconds: float
    input_limit_bytes: int
    output_limit_bytes: int
    allowed_exit_codes: tuple[int, ...]

    def __post_init__(self) -> None:
        for name in ("provider_id", "contribution_id", "hook_id", "native_event"):
            validate_stable_identifier(name, getattr(self, name))
        if not isinstance(self.handler_path, Path) or not self.handler_path.is_absolute():
            raise ValueError("handler_path must be an absolute Path")
        _require_sha256("handler_content_sha256", self.handler_content_sha256)
        if type(self.effect_policy) is not HookEffectPolicy:
            raise ValueError("effect_policy must be a HookEffectPolicy")
        if type(self.dispatch_policy) is not HookDispatchPolicy:
            raise ValueError("dispatch_policy must be a HookDispatchPolicy")
        if self.dispatch_policy.provider_id != self.provider_id:
            raise ValueError("dispatch_policy provider_id must match the handler")
        if self.dispatch_policy.effect_policy is not self.effect_policy:
            raise ValueError("dispatch_policy effect_policy must match the handler")
        for name in ("timeout_seconds", "termination_timeout_seconds"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
                raise ValueError(f"{name} must be positive")
        for name in ("input_limit_bytes", "output_limit_bytes"):
            value = getattr(self, name)
            if type(value) is not int or value <= 0:
                raise ValueError(f"{name} must be a positive int")
        if (
            type(self.allowed_exit_codes) is not tuple
            or not self.allowed_exit_codes
            or any(
                type(code) is not int or code < 0 or code > 255 for code in self.allowed_exit_codes
            )
            or tuple(sorted(set(self.allowed_exit_codes))) != self.allowed_exit_codes
            or 0 not in self.allowed_exit_codes
        ):
            raise ValueError(
                "allowed_exit_codes must be sorted unique process exit codes including zero"
            )


@dataclass(frozen=True)
class HookDispatchRequest:
    """One strict provider delivery presented to the harness-owned relay."""

    provider_id: str
    contribution_id: str
    hook_id: str
    coding_task_id: str
    provider_session_id: str
    native_event: str
    provider_native_event_id: str | None
    provider_payload: bytes
    transport_dispatch_id: str | None = None

    def __post_init__(self) -> None:
        for name in (
            "provider_id",
            "contribution_id",
            "hook_id",
            "coding_task_id",
            "provider_session_id",
            "native_event",
        ):
            validate_stable_identifier(name, getattr(self, name))
        for name in ("provider_native_event_id", "transport_dispatch_id"):
            value = getattr(self, name)
            if value is not None:
                validate_stable_identifier(name, value)
        if type(self.provider_payload) is not bytes or not self.provider_payload:
            raise ValueError("provider_payload must be non-empty immutable bytes")


@dataclass(frozen=True)
class HookDispatchResult:
    """One completed handler response or an idempotently replayed transport response."""

    hook_dispatch_id: str
    dispatch_sequence: int
    stdout: bytes
    stderr: bytes
    handler_exit_code: int
    transport_retry_replayed: bool

    def __post_init__(self) -> None:
        validate_stable_identifier("hook_dispatch_id", self.hook_dispatch_id)
        if type(self.dispatch_sequence) is not int or self.dispatch_sequence <= 0:
            raise ValueError("dispatch_sequence must be a positive int")
        if type(self.stdout) is not bytes:
            raise ValueError("stdout must be immutable bytes")
        if type(self.stderr) is not bytes:
            raise ValueError("stderr must be immutable bytes")
        if (
            type(self.handler_exit_code) is not int
            or self.handler_exit_code < 0
            or self.handler_exit_code > 255
        ):
            raise ValueError("handler_exit_code must be a process exit code")
        if type(self.transport_retry_replayed) is not bool:
            raise ValueError("transport_retry_replayed must be a bool")
