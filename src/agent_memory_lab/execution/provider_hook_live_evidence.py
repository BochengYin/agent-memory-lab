"""Strict installed parser for sanitized provider-native hook live evidence."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

from agent_memory_lab.authentication import AgentProvider
from agent_memory_lab.execution.hook_dispatch_relay import (
    HARNESS_HOOK_RELAY_PROFILE_CONTENT_SHA256,
)
from agent_memory_lab.implementations.agents.codex.declared_gateway import (
    CODEX_DECLARED_GATEWAY_MODEL_ID,
)
from agent_memory_lab.implementations.authentication.project_oauth_materialization import (
    build_project_oauth_materialization_profile,
)
from agent_memory_lab.implementations.authentication.project_oauth_source_runtime import (
    PROJECT_OAUTH_SOURCE_RUNTIME_CONTRACT_ID,
)
from agent_memory_lab.model_gateway.attempt_grant import (
    GatewayModelRuntimeObservationEvidence,
    ModelRuntimeDeclaration,
    parse_gateway_model_runtime_observation_payload,
)
from agent_memory_lab.model_gateway.policy import GatewayDenialCategory
from agent_memory_lab.model_gateway.production_sidecar import (
    PRODUCTION_GATEWAY_SIDECAR_SOURCE_SHA256,
)
from agent_memory_lab.models.experiment import ModelRequestParameter
from agent_memory_lab.models.memory import validate_stable_identifier

PROVIDER_HOOK_LIVE_RESULT_SCHEMA_VERSION = "agent-memory-lab.provider-native-hook-live-result/v10"
PROVIDER_HOOK_LIVE_CONTRACT_SHA256 = (
    "1882cbbe92c86c47c2a91780c95596257fd7cac45e5e357d638f68d42ba84773"
)
PROVIDER_HOOK_PROVIDER_EVIDENCE_SCHEMA_VERSION = (
    "agent-memory-lab.provider-native-hook-provider-evidence/v8"
)
PROJECT_OAUTH_PROVIDER_LIFECYCLE_EVIDENCE_SCHEMA_VERSION = (
    "agent-memory-lab.h2-project-oauth-provider-lifecycle/v1"
)
PROVIDER_HOOK_DISPATCH_AUDIT_SCHEMA_VERSION = "agent-memory-lab.h2-hook-dispatch-audit/v1"
PROVIDER_HOOK_DISPATCH_AUDIT_HANDLER_SHA256 = (
    "cdd52130abcbde56c2cc1ddf760f36618c41870499472c568120b8fc558dec90"
)
PROVIDER_HOOK_STRATEGY_EVIDENCE_FIELDS = (
    "provider",
    "implementation_strategy",
    "resolved_image_content_id",
    "cli_version",
    "configuration_sha256",
    "handler_sha256",
    "probe_configuration_sha256",
    "probe_handler_sha256",
    "provider_session_continuity",
    "session_end_native_hook_status",
    "event_order",
    "event_counts",
    "payload_key_sets",
    "coding_task_identity_sha256",
    "context_nonce_sha256",
    "context_marker_sha256_by_event",
    "context_effect_observed_by_event",
    "stop_block_observed",
    "provider_deliveries_observed",
    "unique_hook_dispatch_ids_observed",
    "same_dispatch_transport_retry_replayed",
    "identical_payload_dispatches_not_merged",
    "dispatch_audit_evidence_sha256",
    "dispatch_audit_evidence",
    "codex_project_trust_preseeded",
    "codex_exact_hook_hash_trust_preseeded",
    "model_runtime",
    "model_runtime_observation_sha256",
    "model_runtime_observation",
    "model_received_request_count",
    "model_provider_request_count",
    "model_denied_request_count",
    "model_denial_category_counts",
    "safety",
    "canonical_evidence_sha256",
)

_MAXIMUM_LIVE_RESULT_BYTES = 512 * 1024
_EXPECTED_ORDER = (
    ("claude", "cli_resume"),
    ("claude", "long_lived_process"),
    ("codex", "cli_resume"),
    ("codex", "long_lived_process"),
)
_PROVIDER_RUNTIME_IDENTITIES = {
    "claude": ("claude-code", "claude-code-2.1.185-hooks"),
    "codex": ("codex", "codex-cli-0.144.1-hooks"),
}
_EXPECTED_CLI_VERSIONS = {"claude": "2.1.185", "codex": "0.144.1"}
_EXPECTED_OBSERVATION_PROVIDER = {
    "claude": AgentProvider.CLAUDE_CODE,
    "codex": AgentProvider.CODEX,
}
_EXPECTED_PROJECT_OAUTH_PROFILE = {
    provider: build_project_oauth_materialization_profile(agent_provider)
    for provider, agent_provider in _EXPECTED_OBSERVATION_PROVIDER.items()
}
_EXPECTED_CONFIGURATION_SHA256 = {
    "claude": "721b67034fc32fdc57bb421b8c9260eca1a28e5ac830bf856f4b37fd4533dac1",
    "codex": "02d971fbbb39e4ca3b2a9097bd5d4e24b88d08f018b718c9b6b0b5290a7558cb",
}
_EXPECTED_HANDLER_SHA256 = {
    "self-improvement-activator": (
        "a3851f4db5df500b93dbdc444ca17efb650831edd1693197b12fff8f22279133"
    ),
    "self-improvement-error-detector": (
        "e5a7b7394dd6a73b17165d6abd5183eb02a3fdf66ced0f3980365625db8cf866"
    ),
    "self-improvement-pre-flight": (
        "4f339551703b4cf812a14a0aeb0be87ff1a83e41f3b61595bb0e0b908504a605"
    ),
}
_EXPECTED_PROBE_CONFIGURATION_SHA256 = {
    "claude": "b9b29ea8f94abc9792ce2770ae435464aef6b3c56e945c07ba36f84bd13af956",
    "codex": "2ec2b50b517136d7ab5d2b02fa36beb2ee54784e03c2dba3428c4c71eb8c832d",
}
_EXPECTED_PROBE_HANDLER_SHA256 = "b85f26c1c7cc443db0b3a37c90a4dc3e9c0c7e675d34bae3e658daf86f27c208"
_CONTEXT_EFFECT_EVENTS = ("SessionStart", "UserPromptSubmit", "PostToolUse", "Stop")
_EXPECTED_EVENTS = {
    "claude": frozenset({"SessionStart", "UserPromptSubmit", "PostToolUse", "Stop", "SessionEnd"}),
    "codex": frozenset({"SessionStart", "UserPromptSubmit", "PostToolUse", "Stop"}),
}
_EXPECTED_EVENT_ORDER = {
    ("claude", "cli_resume"): (
        "SessionStart",
        "UserPromptSubmit",
        "PostToolUse",
        "Stop",
        "Stop",
        "SessionEnd",
        "SessionStart",
        "UserPromptSubmit",
        "PostToolUse",
        "Stop",
        "SessionEnd",
    ),
    ("claude", "long_lived_process"): (
        "SessionStart",
        "UserPromptSubmit",
        "PostToolUse",
        "Stop",
        "Stop",
        "UserPromptSubmit",
        "PostToolUse",
        "Stop",
        "SessionEnd",
    ),
    ("codex", "cli_resume"): (
        "SessionStart",
        "UserPromptSubmit",
        "PostToolUse",
        "Stop",
        "Stop",
        "SessionStart",
        "UserPromptSubmit",
        "PostToolUse",
        "Stop",
    ),
    ("codex", "long_lived_process"): (
        "SessionStart",
        "UserPromptSubmit",
        "PostToolUse",
        "Stop",
        "Stop",
        "UserPromptSubmit",
        "PostToolUse",
        "Stop",
    ),
}
_EXPECTED_SESSION_END_NATIVE_HOOK_STATUS = {
    "claude": "native_hook_delivery_observed",
    "codex": "native_event_unavailable",
}
_MODEL_RUNTIME_FIELDS = frozenset(
    {"model_request_parameters", "requested_model_id", "resolved_model_id"}
)
_SAFETY_FIELDS = frozenset(
    {
        "declared_gateway_only",
        "handler_model_access_denied",
        "handler_network_access_denied",
        "hard_timeout_seconds",
        "ambient_provider_credential_source_read",
        "host_credential_source_mounted",
        "inference_parameter_capture_complete",
        "isolated_credential_bootstrap",
        "model_runtime_observed_at_gateway",
        "model_turn_count",
        "private_context_nonce_file_destroyed",
        "private_context_nonce_file_proven",
        "private_stop_state_destroyed",
        "private_stop_state_reset_proven",
        "project_credential_source_persisted",
        "project_credential_source_read",
        "provider_lifecycle_end_observed",
        "raw_credential_values_persisted_in_run_artifacts",
        "raw_provider_output_persisted",
    }
)
_INFERENCE_AFFECTING_MODEL_PARAMETER_NAMES = frozenset(
    {
        "max_output_tokens",
        "max_tokens",
        "parallel_tool_calls",
        "reasoning_effort",
        "reasoning_summary",
        "seed",
        "service_tier",
        "temperature",
        "thinking_budget_tokens",
        "top_k",
        "top_p",
        "verbosity",
    }
)
_EXPECTED_MODEL_RUNTIME = {
    "claude": ModelRuntimeDeclaration(
        requested_model_id="claude-sonnet-4-5",
        resolved_model_id="claude-sonnet-4-5-20250929",
        model_request_parameters=(
            ModelRequestParameter("max_tokens", 32000),
            ModelRequestParameter("thinking_budget_tokens", 31999),
        ),
    ),
    "codex": ModelRuntimeDeclaration(
        requested_model_id=CODEX_DECLARED_GATEWAY_MODEL_ID,
        resolved_model_id=CODEX_DECLARED_GATEWAY_MODEL_ID,
        model_request_parameters=(
            ModelRequestParameter("parallel_tool_calls", False),
            ModelRequestParameter("reasoning_effort", "high"),
            ModelRequestParameter("verbosity", "low"),
        ),
    ),
}
_EXPECTED_MODEL_GATEWAY_POLICY = {
    ("claude", "cli_resume"): (
        5,
        5,
        0,
        (),
        (0, 0, 0, 0, 0),
    ),
    ("claude", "long_lived_process"): (
        5,
        5,
        0,
        (),
        (0, 0, 0, 0, 0),
    ),
    ("codex", "cli_resume"): (
        10,
        5,
        5,
        (("local_catalog_fallback", 5),),
        (2, 0, 0, 3, 0),
    ),
    ("codex", "long_lived_process"): (
        8,
        5,
        3,
        (("local_catalog_fallback", 3),),
        (2, 0, 0, 1, 0),
    ),
}


@dataclass(frozen=True)
class ProviderHookDispatchAuditEvidence:
    """Secret-free preimage for one strategy's private relay audit."""

    provider: str
    provider_id: str
    native_hook_contract_version: str
    implementation_strategy: str
    coding_task_identity_sha256: str
    relay_profile_sha256: str
    audit_handler_sha256: str
    distinct_dispatch_count: int
    unique_hook_dispatch_id_count: int
    handler_execution_count: int
    audit_ledger_sha256: str
    execution_counter_sha256: str
    same_dispatch_transport_retry_replayed: bool
    identical_payload_dispatches_not_merged: bool
    retry_left_append_only_ledger_unchanged: bool
    provider_exactly_once_claimed: bool
    raw_provider_payload_persisted: bool
    provider_payload_base64_persisted: bool
    private_audit_transient_state_destroyed: bool
    sealed_audit_record_persisted: bool
    canonical_dispatch_audit_sha256: str

    def __post_init__(self) -> None:
        runtime_identity = _PROVIDER_RUNTIME_IDENTITIES.get(self.provider)
        if (
            runtime_identity is None
            or (self.provider_id, self.native_hook_contract_version) != runtime_identity
            or self.implementation_strategy not in {"cli_resume", "long_lived_process"}
            or _sha256(self.coding_task_identity_sha256) != self.coding_task_identity_sha256
            or self.relay_profile_sha256 != HARNESS_HOOK_RELAY_PROFILE_CONTENT_SHA256
            or self.audit_handler_sha256 != PROVIDER_HOOK_DISPATCH_AUDIT_HANDLER_SHA256
            or self.distinct_dispatch_count != 2
            or self.unique_hook_dispatch_id_count != 2
            or self.handler_execution_count != 2
            or _sha256(self.audit_ledger_sha256) != self.audit_ledger_sha256
            or _sha256(self.execution_counter_sha256) != self.execution_counter_sha256
            or self.same_dispatch_transport_retry_replayed is not True
            or self.identical_payload_dispatches_not_merged is not True
            or self.retry_left_append_only_ledger_unchanged is not True
            or self.provider_exactly_once_claimed is not False
            or self.raw_provider_payload_persisted is not False
            or self.provider_payload_base64_persisted is not False
            or self.private_audit_transient_state_destroyed is not True
            or self.sealed_audit_record_persisted is not True
            or _sha256(self.canonical_dispatch_audit_sha256) != self.canonical_dispatch_audit_sha256
        ):
            raise ValueError("dispatch audit evidence is invalid")
        canonical = hashlib.sha256(
            _canonical_json(self.sanitized(include_canonical_hash=False))
        ).hexdigest()
        if canonical != self.canonical_dispatch_audit_sha256:
            raise ValueError("dispatch audit canonical hash is invalid")

    def sanitized(
        self,
        *,
        include_canonical_hash: bool = True,
    ) -> dict[str, object]:
        result: dict[str, object] = {
            "schema_version": PROVIDER_HOOK_DISPATCH_AUDIT_SCHEMA_VERSION,
            "provider": self.provider,
            "provider_id": self.provider_id,
            "native_hook_contract_version": self.native_hook_contract_version,
            "implementation_strategy": self.implementation_strategy,
            "coding_task_identity_sha256": self.coding_task_identity_sha256,
            "relay_profile_sha256": self.relay_profile_sha256,
            "audit_handler_sha256": self.audit_handler_sha256,
            "distinct_dispatch_count": self.distinct_dispatch_count,
            "unique_hook_dispatch_id_count": (self.unique_hook_dispatch_id_count),
            "handler_execution_count": self.handler_execution_count,
            "audit_ledger_sha256": self.audit_ledger_sha256,
            "execution_counter_sha256": self.execution_counter_sha256,
            "same_dispatch_transport_retry_replayed": (self.same_dispatch_transport_retry_replayed),
            "identical_payload_dispatches_not_merged": (
                self.identical_payload_dispatches_not_merged
            ),
            "retry_left_append_only_ledger_unchanged": (
                self.retry_left_append_only_ledger_unchanged
            ),
            "provider_exactly_once_claimed": self.provider_exactly_once_claimed,
            "raw_provider_payload_persisted": (self.raw_provider_payload_persisted),
            "provider_payload_base64_persisted": (self.provider_payload_base64_persisted),
            "private_audit_transient_state_destroyed": (
                self.private_audit_transient_state_destroyed
            ),
            "sealed_audit_record_persisted": (self.sealed_audit_record_persisted),
        }
        if include_canonical_hash:
            result["canonical_dispatch_audit_sha256"] = self.canonical_dispatch_audit_sha256
        return result


def parse_provider_hook_dispatch_audit_evidence(
    raw: object,
    *,
    expected_provider: str,
    expected_strategy: str,
    expected_coding_task_identity_sha256: str,
) -> ProviderHookDispatchAuditEvidence:
    """Strictly rebuild one canonical private-dispatch audit preimage."""

    try:
        if type(raw) is not dict or set(raw) != {
            "schema_version",
            "provider",
            "provider_id",
            "native_hook_contract_version",
            "implementation_strategy",
            "coding_task_identity_sha256",
            "relay_profile_sha256",
            "audit_handler_sha256",
            "distinct_dispatch_count",
            "unique_hook_dispatch_id_count",
            "handler_execution_count",
            "audit_ledger_sha256",
            "execution_counter_sha256",
            "same_dispatch_transport_retry_replayed",
            "identical_payload_dispatches_not_merged",
            "retry_left_append_only_ledger_unchanged",
            "provider_exactly_once_claimed",
            "raw_provider_payload_persisted",
            "provider_payload_base64_persisted",
            "private_audit_transient_state_destroyed",
            "sealed_audit_record_persisted",
            "canonical_dispatch_audit_sha256",
        }:
            raise ValueError
        if (
            raw["schema_version"] != PROVIDER_HOOK_DISPATCH_AUDIT_SCHEMA_VERSION
            or raw["provider"] != expected_provider
            or raw["implementation_strategy"] != expected_strategy
            or raw["coding_task_identity_sha256"] != expected_coding_task_identity_sha256
        ):
            raise ValueError
        provider_id, native_hook_contract_version = _PROVIDER_RUNTIME_IDENTITIES[expected_provider]
        if (
            raw["provider_id"] != provider_id
            or raw["native_hook_contract_version"] != native_hook_contract_version
        ):
            raise ValueError
        evidence = ProviderHookDispatchAuditEvidence(
            provider=_nonempty_string(raw["provider"]),
            provider_id=_nonempty_string(raw["provider_id"]),
            native_hook_contract_version=_nonempty_string(raw["native_hook_contract_version"]),
            implementation_strategy=_nonempty_string(raw["implementation_strategy"]),
            coding_task_identity_sha256=_sha256(raw["coding_task_identity_sha256"]),
            relay_profile_sha256=_sha256(raw["relay_profile_sha256"]),
            audit_handler_sha256=_sha256(raw["audit_handler_sha256"]),
            distinct_dispatch_count=_nonnegative_int(raw["distinct_dispatch_count"]),
            unique_hook_dispatch_id_count=_nonnegative_int(raw["unique_hook_dispatch_id_count"]),
            handler_execution_count=_nonnegative_int(raw["handler_execution_count"]),
            audit_ledger_sha256=_sha256(raw["audit_ledger_sha256"]),
            execution_counter_sha256=_sha256(raw["execution_counter_sha256"]),
            same_dispatch_transport_retry_replayed=_strict_bool(
                raw["same_dispatch_transport_retry_replayed"]
            ),
            identical_payload_dispatches_not_merged=_strict_bool(
                raw["identical_payload_dispatches_not_merged"]
            ),
            retry_left_append_only_ledger_unchanged=_strict_bool(
                raw["retry_left_append_only_ledger_unchanged"]
            ),
            provider_exactly_once_claimed=_strict_bool(raw["provider_exactly_once_claimed"]),
            raw_provider_payload_persisted=_strict_bool(raw["raw_provider_payload_persisted"]),
            provider_payload_base64_persisted=_strict_bool(
                raw["provider_payload_base64_persisted"]
            ),
            private_audit_transient_state_destroyed=_strict_bool(
                raw["private_audit_transient_state_destroyed"]
            ),
            sealed_audit_record_persisted=_strict_bool(raw["sealed_audit_record_persisted"]),
            canonical_dispatch_audit_sha256=_sha256(raw["canonical_dispatch_audit_sha256"]),
        )
    except (KeyError, TypeError, ValueError, OverflowError):
        raise ValueError("provider hook dispatch audit evidence is invalid") from None
    return evidence


@dataclass(frozen=True)
class ProviderHookStrategyLiveEvidence:
    """The runtime-lock subset of one fully validated strategy record.

    ``resolved_image_content_id`` identifies the one admitted production image
    used by both the Agent and its declared gateway in the live topology.
    """

    provider: str
    implementation_strategy: str
    resolved_image_content_id: str
    probe_configuration_sha256: str
    probe_handler_sha256: str
    coding_task_identity_sha256: str
    context_nonce_sha256: str
    context_marker_sha256_by_event: tuple[tuple[str, str], ...]
    dispatch_audit_evidence: ProviderHookDispatchAuditEvidence
    dispatch_audit_evidence_sha256: str
    requested_model_id: str
    resolved_model_id: str
    model_request_parameters: tuple[ModelRequestParameter, ...]
    model_runtime_observation: GatewayModelRuntimeObservationEvidence
    model_runtime_observation_sha256: str
    model_received_request_count: int
    model_provider_request_count: int
    model_denied_request_count: int
    model_denial_category_counts: tuple[tuple[str, int], ...]
    model_turn_count: int
    canonical_evidence_sha256: str


@dataclass(frozen=True)
class ProjectOAuthAttemptWritebackEvidence:
    """One stopped H2 Attempt's secret-free registered writeback receipt."""

    implementation_strategy: str
    attempt_id: str
    registration_context_sha256: str
    registered_value_count: int
    state: str
    generation: int
    rotation_writeback_completed: bool
    after_agent_process_stop: bool
    before_agent_phase_seal: bool

    def __post_init__(self) -> None:
        validate_stable_identifier("attempt_id", self.attempt_id)
        if (
            self.implementation_strategy not in {"cli_resume", "long_lived_process"}
            or _sha256(self.registration_context_sha256) != self.registration_context_sha256
            or type(self.registered_value_count) is not int
            or self.registered_value_count <= 0
            or self.state != "IN_USE"
            or type(self.generation) is not int
            or self.generation <= 0
            or self.rotation_writeback_completed is not True
            or self.after_agent_process_stop is not True
            or self.before_agent_phase_seal is not True
        ):
            raise ValueError("project OAuth Attempt writeback evidence is invalid")

    def sanitized(self) -> dict[str, object]:
        return {
            "implementation_strategy": self.implementation_strategy,
            "attempt_id": self.attempt_id,
            "registration_context_sha256": self.registration_context_sha256,
            "registered_value_count": self.registered_value_count,
            "state": self.state,
            "generation": self.generation,
            "rotation_writeback_completed": self.rotation_writeback_completed,
            "after_agent_process_stop": self.after_agent_process_stop,
            "before_agent_phase_seal": self.before_agent_phase_seal,
        }


@dataclass(frozen=True)
class ProjectOAuthProviderLifecycleEvidence:
    """Canonical H2 proof from READY through final container-destruction release."""

    provider: str
    source_runtime_profile_contract_id: str
    source_runtime_profile_content_sha256: str
    profile_contract_id: str
    profile_content_sha256: str
    coding_task_id: str
    registration_context_sha256: str
    readiness_state: str
    readiness_generation: int
    initial_writeback_state: str
    initial_writeback_generation: int
    initial_writeback_registered_value_count: int
    initial_writeback_completed: bool
    attempt_writebacks: tuple[ProjectOAuthAttemptWritebackEvidence, ...]
    release_state: str
    release_generation: int
    release_rotation_writeback_completed: bool
    materialization_destruction_proven: bool
    ambient_provider_credential_source_read: bool
    project_credential_source_read: bool
    host_credential_source_mounted: bool
    project_credential_source_persisted: bool
    raw_credential_values_persisted_in_run_artifacts: bool
    canonical_evidence_sha256: str

    def __post_init__(self) -> None:
        expected_profile = _EXPECTED_PROJECT_OAUTH_PROFILE.get(self.provider)
        expected_coding_task_id = f"h2-{self.provider}-hook-probe"
        validate_stable_identifier("coding_task_id", self.coding_task_id)
        validate_stable_identifier(
            "profile_contract_id",
            self.profile_contract_id,
        )
        if (
            expected_profile is None
            or self.source_runtime_profile_contract_id != PROJECT_OAUTH_SOURCE_RUNTIME_CONTRACT_ID
            or _sha256(self.source_runtime_profile_content_sha256)
            != self.source_runtime_profile_content_sha256
            or self.profile_contract_id != expected_profile.profile_contract_id
            or self.profile_content_sha256 != expected_profile.profile_content_sha256
            or self.coding_task_id != expected_coding_task_id
            or _sha256(self.registration_context_sha256) != self.registration_context_sha256
            or self.readiness_state != "READY"
            or type(self.readiness_generation) is not int
            or self.readiness_generation <= 0
            or self.initial_writeback_state != "IN_USE"
            or self.initial_writeback_generation != self.readiness_generation + 1
            or type(self.initial_writeback_registered_value_count) is not int
            or self.initial_writeback_registered_value_count <= 0
            or self.initial_writeback_completed is not True
            or type(self.attempt_writebacks) is not tuple
            or tuple(item.implementation_strategy for item in self.attempt_writebacks)
            != ("cli_resume", "long_lived_process")
            or any(
                type(item) is not ProjectOAuthAttemptWritebackEvidence
                or item.attempt_id
                != (f"h2-{self.provider}-" f"{item.implementation_strategy}-attempt")
                or item.registration_context_sha256 != self.registration_context_sha256
                or item.generation != self.initial_writeback_generation + index
                for index, item in enumerate(
                    self.attempt_writebacks,
                    start=1,
                )
            )
            or self.release_state != "READY"
            or self.release_generation != self.attempt_writebacks[-1].generation
            or self.release_rotation_writeback_completed is not True
            or self.materialization_destruction_proven is not True
            or self.ambient_provider_credential_source_read is not False
            or self.project_credential_source_read is not True
            or self.host_credential_source_mounted is not False
            or self.project_credential_source_persisted is not True
            or self.raw_credential_values_persisted_in_run_artifacts is not False
            or _sha256(self.canonical_evidence_sha256) != self.canonical_evidence_sha256
        ):
            raise ValueError("project OAuth provider lifecycle evidence is invalid")
        expected = hashlib.sha256(
            _canonical_json(self.sanitized(include_canonical_hash=False))
        ).hexdigest()
        if self.canonical_evidence_sha256 != expected:
            raise ValueError("project OAuth provider lifecycle canonical hash is invalid")

    def sanitized(
        self,
        *,
        include_canonical_hash: bool = True,
    ) -> dict[str, object]:
        result: dict[str, object] = {
            "schema_version": (PROJECT_OAUTH_PROVIDER_LIFECYCLE_EVIDENCE_SCHEMA_VERSION),
            "provider": self.provider,
            "source_runtime_profile": {
                "contract_id": self.source_runtime_profile_contract_id,
                "content_sha256": (self.source_runtime_profile_content_sha256),
            },
            "profile_contract_id": self.profile_contract_id,
            "profile_content_sha256": self.profile_content_sha256,
            "coding_task_id": self.coding_task_id,
            "registration_context_sha256": (self.registration_context_sha256),
            "readiness": {
                "state": self.readiness_state,
                "generation": self.readiness_generation,
            },
            "initial_writeback": {
                "state": self.initial_writeback_state,
                "generation": self.initial_writeback_generation,
                "registered_value_count": (self.initial_writeback_registered_value_count),
                "rotation_writeback_completed": (self.initial_writeback_completed),
            },
            "attempt_writebacks": [item.sanitized() for item in self.attempt_writebacks],
            "release": {
                "state": self.release_state,
                "generation": self.release_generation,
                "rotation_writeback_completed": (self.release_rotation_writeback_completed),
                "materialization_destruction_proven": (self.materialization_destruction_proven),
            },
            "credential_source": {
                "ambient_provider_credential_source_read": (
                    self.ambient_provider_credential_source_read
                ),
                "project_credential_source_read": (self.project_credential_source_read),
                "host_credential_source_mounted": (self.host_credential_source_mounted),
                "project_credential_source_persisted": (self.project_credential_source_persisted),
                "raw_credential_values_persisted_in_run_artifacts": (
                    self.raw_credential_values_persisted_in_run_artifacts
                ),
            },
        }
        if include_canonical_hash:
            result["canonical_evidence_sha256"] = self.canonical_evidence_sha256
        return result


def build_project_oauth_provider_lifecycle_evidence(
    **values: object,
) -> ProjectOAuthProviderLifecycleEvidence:
    """Build and hash one runtime-produced secret-free lifecycle preimage."""

    expected = set(ProjectOAuthProviderLifecycleEvidence.__dataclass_fields__) - {
        "canonical_evidence_sha256"
    }
    if set(values) != expected:
        raise ValueError("project OAuth lifecycle builder fields differ")
    provisional = object.__new__(ProjectOAuthProviderLifecycleEvidence)
    for name, value in values.items():
        object.__setattr__(provisional, name, value)
    object.__setattr__(
        provisional,
        "canonical_evidence_sha256",
        "0" * 64,
    )
    digest = hashlib.sha256(
        _canonical_json(provisional.sanitized(include_canonical_hash=False))
    ).hexdigest()
    return ProjectOAuthProviderLifecycleEvidence(
        **values,
        canonical_evidence_sha256=digest,
    )


@dataclass(frozen=True)
class ProviderHookProviderEvidence:
    """One provider's model lock and two-strategy cadence/effect content pin.

    ``resolved_image_content_id`` is topology-wide: both strategies prove the
    same image was used for the Agent and its declared gateway.

    ``hook_cadence_effect_content_sha256`` is SHA-256 over canonical JSON with
    sorted keys and compact separators for this payload::

        {
          "schema_version": PROVIDER_HOOK_PROVIDER_EVIDENCE_SCHEMA_VERSION,
          "contract_sha256": <v12 live contract SHA-256>,
          "provider": <provider>,
          "project_oauth_source_evidence_sha256": <provider lifecycle SHA-256>,
          "strategy_evidence": [
            {
              "implementation_strategy": <strategy>,
              "canonical_evidence_sha256": <full strategy evidence SHA-256>
            }, ...
          ]
        }

    Strategy order is always ``cli_resume``, then ``long_lived_process``.
    Each strategy digest already binds every sanitized hook, model, and safety
    field, so this provider digest is suitable for
    ``HookCadenceEffectEvidence.content_sha256``.
    """

    provider: str
    provider_id: str
    native_hook_contract_version: str
    resolved_image_content_id: str
    requested_model_id: str
    resolved_model_id: str
    model_request_parameters: tuple[ModelRequestParameter, ...]
    strategy_evidence_sha256: tuple[tuple[str, str], ...]
    project_oauth_source_evidence_sha256: str
    hook_cadence_effect_content_sha256: str


@dataclass(frozen=True)
class ProviderHookLiveEvidenceSet:
    """A complete validated Claude-and-Codex live-evidence set."""

    contract_sha256: str
    production_gateway_sidecar_source_sha256: str
    strategies: tuple[ProviderHookStrategyLiveEvidence, ...]
    project_oauth_sources: tuple[ProjectOAuthProviderLifecycleEvidence, ...]
    providers: tuple[ProviderHookProviderEvidence, ...]
    canonical_result_sha256: str


def expected_provider_hook_cadence(
    provider: str,
    implementation_strategy: str,
) -> tuple[tuple[str, ...], tuple[tuple[str, int], ...]]:
    """Return the exact provider/version cadence admitted by the v12 contract."""

    try:
        event_order = _EXPECTED_EVENT_ORDER[(provider, implementation_strategy)]
    except (KeyError, TypeError):
        raise ValueError("provider hook cadence identity is invalid") from None
    event_counts = tuple((event, event_order.count(event)) for event in dict.fromkeys(event_order))
    return event_order, event_counts


def parse_provider_hook_live_result(
    serialized: bytes,
    *,
    expected_production_gateway_sidecar_source_sha256: str = (
        PRODUCTION_GATEWAY_SIDECAR_SOURCE_SHA256
    ),
) -> ProviderHookLiveEvidenceSet:
    """Validate fixed schema, pins, and record integrity after nonce destruction.

    Dynamic marker authenticity is checked earlier by the request-bound capture
    parser, which still owns the nonce plan. This installed parser deliberately
    does not claim it can re-derive markers from a retained nonce.
    """

    try:
        expected_sidecar_sha256 = _sha256(
            expected_production_gateway_sidecar_source_sha256
        )
        if (
            type(serialized) is not bytes
            or not serialized
            or len(serialized) > _MAXIMUM_LIVE_RESULT_BYTES
        ):
            raise ValueError
        value = json.loads(
            serialized,
            object_pairs_hook=_strict_object,
            parse_constant=_reject_json_constant,
        )
        if type(value) is not dict or set(value) != {
            "cleanup_proven",
            "contract_sha256",
            "gate",
            "provider_evidence",
            "production_gateway_sidecar_source_sha256",
            "project_oauth_source_evidence",
            "schema_version",
            "status",
        }:
            raise ValueError
        if (
            value["schema_version"] != PROVIDER_HOOK_LIVE_RESULT_SCHEMA_VERSION
            or value["status"] != "passed"
            or value["gate"] != "none"
            or value["cleanup_proven"] is not True
            or value["contract_sha256"] != PROVIDER_HOOK_LIVE_CONTRACT_SHA256
            or value["production_gateway_sidecar_source_sha256"]
            != expected_sidecar_sha256
        ):
            raise ValueError
        raw_strategies = value["provider_evidence"]
        if type(raw_strategies) is not list or len(raw_strategies) != len(_EXPECTED_ORDER):
            raise ValueError
        strategies = tuple(
            _parse_strategy(raw, expected_provider=provider, expected_strategy=strategy)
            for raw, (provider, strategy) in zip(
                raw_strategies,
                _EXPECTED_ORDER,
                strict=True,
            )
        )
        raw_sources = value["project_oauth_source_evidence"]
        if type(raw_sources) is not list or len(raw_sources) != 2:
            raise ValueError
        project_oauth_sources = tuple(
            _parse_project_oauth_provider_lifecycle(
                raw,
                expected_provider=provider,
            )
            for raw, provider in zip(
                raw_sources,
                ("claude", "codex"),
                strict=True,
            )
        )
        if sum(item.model_turn_count for item in strategies) > 16:
            raise ValueError
        providers = tuple(
            _build_provider_evidence(
                provider,
                strategies[index : index + 2],
                project_oauth_source=project_oauth_sources[source_index],
                contract_sha256=value["contract_sha256"],
            )
            for source_index, (provider, index) in enumerate((("claude", 0), ("codex", 2)))
        )
        canonical_result_sha256 = hashlib.sha256(_canonical_json(value)).hexdigest()
    except (KeyError, TypeError, ValueError, OverflowError):
        raise ValueError("provider hook live result is invalid") from None
    return ProviderHookLiveEvidenceSet(
        contract_sha256=PROVIDER_HOOK_LIVE_CONTRACT_SHA256,
        production_gateway_sidecar_source_sha256=(
            expected_sidecar_sha256
        ),
        strategies=strategies,
        project_oauth_sources=project_oauth_sources,
        providers=providers,
        canonical_result_sha256=canonical_result_sha256,
    )


def _parse_strategy(
    raw: object,
    *,
    expected_provider: str,
    expected_strategy: str,
) -> ProviderHookStrategyLiveEvidence:
    if type(raw) is not dict or set(raw) != set(PROVIDER_HOOK_STRATEGY_EVIDENCE_FIELDS):
        raise ValueError
    if raw["provider"] != expected_provider or raw["implementation_strategy"] != expected_strategy:
        raise ValueError
    canonical_evidence_sha256 = _sha256(raw["canonical_evidence_sha256"])
    evidence_without_hash = dict(raw)
    del evidence_without_hash["canonical_evidence_sha256"]
    if hashlib.sha256(_canonical_json(evidence_without_hash)).hexdigest() != (
        canonical_evidence_sha256
    ):
        raise ValueError

    resolved_image_content_id = _resolved_image_id(raw["resolved_image_content_id"])
    if raw["cli_version"] != _EXPECTED_CLI_VERSIONS[expected_provider]:
        raise ValueError
    if raw["configuration_sha256"] != _EXPECTED_CONFIGURATION_SHA256[expected_provider]:
        raise ValueError
    if raw["handler_sha256"] != _EXPECTED_HANDLER_SHA256:
        raise ValueError
    if (
        raw["probe_configuration_sha256"] != _EXPECTED_PROBE_CONFIGURATION_SHA256[expected_provider]
        or raw["probe_handler_sha256"] != _EXPECTED_PROBE_HANDLER_SHA256
    ):
        raise ValueError
    if raw["provider_session_continuity"] is not True:
        raise ValueError
    if (
        raw["session_end_native_hook_status"]
        != _EXPECTED_SESSION_END_NATIVE_HOOK_STATUS[expected_provider]
    ):
        raise ValueError

    event_order = _nonempty_string_list(raw["event_order"])
    expected_event_order, expected_event_counts = expected_provider_hook_cadence(
        expected_provider,
        expected_strategy,
    )
    if tuple(event_order) != expected_event_order:
        raise ValueError
    if raw["event_counts"] != dict(expected_event_counts):
        raise ValueError
    payload_key_sets = raw["payload_key_sets"]
    if (
        type(payload_key_sets) is not dict
        or set(payload_key_sets) != _EXPECTED_EVENTS[expected_provider]
        or any(
            (keys := _nonempty_string_list(value)) != sorted(set(keys))
            for value in payload_key_sets.values()
        )
    ):
        raise ValueError
    if (
        raw["stop_block_observed"] is not True
        or raw["same_dispatch_transport_retry_replayed"] is not True
        or raw["identical_payload_dispatches_not_merged"] is not True
    ):
        raise ValueError
    expected_coding_task_identity_sha256 = hashlib.sha256(
        f"h2-{expected_provider}-hook-probe".encode()
    ).hexdigest()
    coding_task_identity_sha256 = _sha256(raw["coding_task_identity_sha256"])
    if coding_task_identity_sha256 != expected_coding_task_identity_sha256:
        raise ValueError
    context_nonce_sha256 = _sha256(raw["context_nonce_sha256"])
    dispatch_audit_evidence_sha256 = _sha256(raw["dispatch_audit_evidence_sha256"])
    dispatch_audit_evidence = parse_provider_hook_dispatch_audit_evidence(
        raw["dispatch_audit_evidence"],
        expected_provider=expected_provider,
        expected_strategy=expected_strategy,
        expected_coding_task_identity_sha256=(expected_coding_task_identity_sha256),
    )
    if dispatch_audit_evidence.canonical_dispatch_audit_sha256 != dispatch_audit_evidence_sha256:
        raise ValueError
    marker_digests = raw["context_marker_sha256_by_event"]
    context_effects = raw["context_effect_observed_by_event"]
    if (
        type(marker_digests) is not dict
        or set(marker_digests) != set(_CONTEXT_EFFECT_EVENTS)
        or any(_sha256(marker_digests[event]) != marker_digests[event] for event in marker_digests)
        or type(context_effects) is not dict
        or set(context_effects) != set(_CONTEXT_EFFECT_EVENTS)
        or any(context_effects[event] is not True for event in context_effects)
    ):
        raise ValueError
    deliveries = _nonnegative_int(raw["provider_deliveries_observed"])
    unique_dispatches = _nonnegative_int(raw["unique_hook_dispatch_ids_observed"])
    if deliveries <= 0 or deliveries != len(event_order) or unique_dispatches != deliveries:
        raise ValueError
    if expected_provider == "codex":
        if (
            raw["codex_project_trust_preseeded"] is not True
            or raw["codex_exact_hook_hash_trust_preseeded"] is not True
        ):
            raise ValueError
    elif (
        raw["codex_project_trust_preseeded"] is not None
        or raw["codex_exact_hook_hash_trust_preseeded"] is not None
    ):
        raise ValueError

    model_runtime = raw["model_runtime"]
    if type(model_runtime) is not dict or set(model_runtime) != _MODEL_RUNTIME_FIELDS:
        raise ValueError
    requested_model_id = _model_id(model_runtime["requested_model_id"])
    resolved_model_id = _model_id(model_runtime["resolved_model_id"])
    model_request_parameters = _model_request_parameters(model_runtime["model_request_parameters"])
    declared_model_runtime = ModelRuntimeDeclaration(
        requested_model_id=requested_model_id,
        resolved_model_id=resolved_model_id,
        model_request_parameters=model_request_parameters,
    )
    if declared_model_runtime != _EXPECTED_MODEL_RUNTIME[expected_provider]:
        raise ValueError
    model_runtime_observation_sha256 = _sha256(raw["model_runtime_observation_sha256"])
    model_runtime_observation = parse_gateway_model_runtime_observation_payload(
        raw["model_runtime_observation"]
    )
    if (
        model_runtime_observation.canonical_sha256 != model_runtime_observation_sha256
        or model_runtime_observation.provider
        is not _EXPECTED_OBSERVATION_PROVIDER[expected_provider]
        or model_runtime_observation.model_runtime != declared_model_runtime
        or model_runtime_observation.inference_request_count <= 0
    ):
        raise ValueError
    model_received_request_count = _nonnegative_int(raw["model_received_request_count"])
    model_provider_request_count = _nonnegative_int(raw["model_provider_request_count"])
    model_denied_request_count = _nonnegative_int(raw["model_denied_request_count"])
    model_denial_category_counts = _model_denial_category_counts(
        raw["model_denial_category_counts"]
    )
    expected_gateway_policy = _EXPECTED_MODEL_GATEWAY_POLICY[(expected_provider, expected_strategy)]
    expected_local_catalog_fallback_count = dict(expected_gateway_policy[3]).get(
        GatewayDenialCategory.LOCAL_CATALOG_FALLBACK.value,
        0,
    )
    if (
        model_received_request_count,
        model_provider_request_count,
        model_denied_request_count,
        model_denial_category_counts,
        model_runtime_observation.local_catalog_fallback_request_counts_before_inference_request,
    ) != expected_gateway_policy or (
        model_runtime_observation.local_catalog_fallback_request_count
        != expected_local_catalog_fallback_count
    ):
        raise ValueError
    model_turn_count = _validate_safety(raw["safety"])
    return ProviderHookStrategyLiveEvidence(
        provider=expected_provider,
        implementation_strategy=expected_strategy,
        resolved_image_content_id=resolved_image_content_id,
        probe_configuration_sha256=_sha256(raw["probe_configuration_sha256"]),
        probe_handler_sha256=_sha256(raw["probe_handler_sha256"]),
        coding_task_identity_sha256=coding_task_identity_sha256,
        context_nonce_sha256=context_nonce_sha256,
        context_marker_sha256_by_event=tuple(
            (event, marker_digests[event]) for event in _CONTEXT_EFFECT_EVENTS
        ),
        dispatch_audit_evidence=dispatch_audit_evidence,
        dispatch_audit_evidence_sha256=dispatch_audit_evidence_sha256,
        requested_model_id=requested_model_id,
        resolved_model_id=resolved_model_id,
        model_request_parameters=model_request_parameters,
        model_runtime_observation=model_runtime_observation,
        model_runtime_observation_sha256=(model_runtime_observation_sha256),
        model_received_request_count=model_received_request_count,
        model_provider_request_count=model_provider_request_count,
        model_denied_request_count=model_denied_request_count,
        model_denial_category_counts=model_denial_category_counts,
        model_turn_count=model_turn_count,
        canonical_evidence_sha256=canonical_evidence_sha256,
    )


def _validate_safety(raw: object) -> int:
    if type(raw) is not dict or set(raw) != _SAFETY_FIELDS:
        raise ValueError
    model_turn_count = _nonnegative_int(raw["model_turn_count"])
    if (
        raw["declared_gateway_only"] is not True
        or raw["handler_model_access_denied"] is not True
        or raw["handler_network_access_denied"] is not True
        or raw["ambient_provider_credential_source_read"] is not False
        or raw["project_credential_source_read"] is not True
        or raw["host_credential_source_mounted"] is not False
        or raw["project_credential_source_persisted"] is not True
        or raw["raw_credential_values_persisted_in_run_artifacts"] is not False
        or raw["inference_parameter_capture_complete"] is not True
        or raw["isolated_credential_bootstrap"] is not True
        or raw["model_runtime_observed_at_gateway"] is not True
        or raw["private_context_nonce_file_proven"] is not True
        or raw["private_context_nonce_file_destroyed"] is not True
        or raw["private_stop_state_reset_proven"] is not True
        or raw["private_stop_state_destroyed"] is not True
        or raw["provider_lifecycle_end_observed"] is not True
        or raw["raw_provider_output_persisted"] is not False
        or _nonnegative_int(raw["hard_timeout_seconds"]) != 300
        or not 2 <= model_turn_count <= 5
    ):
        raise ValueError
    return model_turn_count


def _parse_project_oauth_provider_lifecycle(
    raw: object,
    *,
    expected_provider: str,
) -> ProjectOAuthProviderLifecycleEvidence:
    if type(raw) is not dict or set(raw) != {
        "schema_version",
        "provider",
        "source_runtime_profile",
        "profile_contract_id",
        "profile_content_sha256",
        "coding_task_id",
        "registration_context_sha256",
        "readiness",
        "initial_writeback",
        "attempt_writebacks",
        "release",
        "credential_source",
        "canonical_evidence_sha256",
    }:
        raise ValueError
    if (
        raw["schema_version"] != PROJECT_OAUTH_PROVIDER_LIFECYCLE_EVIDENCE_SCHEMA_VERSION
        or raw["provider"] != expected_provider
    ):
        raise ValueError
    readiness = raw["readiness"]
    source_runtime_profile = raw["source_runtime_profile"]
    initial = raw["initial_writeback"]
    release = raw["release"]
    source = raw["credential_source"]
    if (
        type(readiness) is not dict
        or set(readiness) != {"state", "generation"}
        or type(source_runtime_profile) is not dict
        or set(source_runtime_profile) != {"contract_id", "content_sha256"}
        or type(initial) is not dict
        or set(initial)
        != {
            "state",
            "generation",
            "registered_value_count",
            "rotation_writeback_completed",
        }
        or type(release) is not dict
        or set(release)
        != {
            "state",
            "generation",
            "rotation_writeback_completed",
            "materialization_destruction_proven",
        }
        or type(source) is not dict
        or set(source)
        != {
            "ambient_provider_credential_source_read",
            "project_credential_source_read",
            "host_credential_source_mounted",
            "project_credential_source_persisted",
            "raw_credential_values_persisted_in_run_artifacts",
        }
        or type(raw["attempt_writebacks"]) is not list
        or len(raw["attempt_writebacks"]) != 2
    ):
        raise ValueError
    attempts: list[ProjectOAuthAttemptWritebackEvidence] = []
    for item in raw["attempt_writebacks"]:
        if type(item) is not dict or set(item) != {
            "implementation_strategy",
            "attempt_id",
            "registration_context_sha256",
            "registered_value_count",
            "state",
            "generation",
            "rotation_writeback_completed",
            "after_agent_process_stop",
            "before_agent_phase_seal",
        }:
            raise ValueError
        attempts.append(
            ProjectOAuthAttemptWritebackEvidence(
                implementation_strategy=_nonempty_string(item["implementation_strategy"]),
                attempt_id=_nonempty_string(item["attempt_id"]),
                registration_context_sha256=_sha256(item["registration_context_sha256"]),
                registered_value_count=_nonnegative_int(item["registered_value_count"]),
                state=_nonempty_string(item["state"]),
                generation=_nonnegative_int(item["generation"]),
                rotation_writeback_completed=_strict_bool(item["rotation_writeback_completed"]),
                after_agent_process_stop=_strict_bool(item["after_agent_process_stop"]),
                before_agent_phase_seal=_strict_bool(item["before_agent_phase_seal"]),
            )
        )
    return ProjectOAuthProviderLifecycleEvidence(
        provider=expected_provider,
        source_runtime_profile_contract_id=_nonempty_string(source_runtime_profile["contract_id"]),
        source_runtime_profile_content_sha256=_sha256(source_runtime_profile["content_sha256"]),
        profile_contract_id=_nonempty_string(raw["profile_contract_id"]),
        profile_content_sha256=_sha256(raw["profile_content_sha256"]),
        coding_task_id=_nonempty_string(raw["coding_task_id"]),
        registration_context_sha256=_sha256(raw["registration_context_sha256"]),
        readiness_state=_nonempty_string(readiness["state"]),
        readiness_generation=_nonnegative_int(readiness["generation"]),
        initial_writeback_state=_nonempty_string(initial["state"]),
        initial_writeback_generation=_nonnegative_int(initial["generation"]),
        initial_writeback_registered_value_count=_nonnegative_int(
            initial["registered_value_count"]
        ),
        initial_writeback_completed=_strict_bool(initial["rotation_writeback_completed"]),
        attempt_writebacks=tuple(attempts),
        release_state=_nonempty_string(release["state"]),
        release_generation=_nonnegative_int(release["generation"]),
        release_rotation_writeback_completed=_strict_bool(release["rotation_writeback_completed"]),
        materialization_destruction_proven=_strict_bool(
            release["materialization_destruction_proven"]
        ),
        ambient_provider_credential_source_read=_strict_bool(
            source["ambient_provider_credential_source_read"]
        ),
        project_credential_source_read=_strict_bool(source["project_credential_source_read"]),
        host_credential_source_mounted=_strict_bool(source["host_credential_source_mounted"]),
        project_credential_source_persisted=_strict_bool(
            source["project_credential_source_persisted"]
        ),
        raw_credential_values_persisted_in_run_artifacts=_strict_bool(
            source["raw_credential_values_persisted_in_run_artifacts"]
        ),
        canonical_evidence_sha256=_sha256(raw["canonical_evidence_sha256"]),
    )


def _build_provider_evidence(
    provider: str,
    strategies: tuple[ProviderHookStrategyLiveEvidence, ...],
    *,
    project_oauth_source: ProjectOAuthProviderLifecycleEvidence,
    contract_sha256: str,
) -> ProviderHookProviderEvidence:
    if (
        len(strategies) != 2
        or tuple(item.implementation_strategy for item in strategies)
        != ("cli_resume", "long_lived_process")
        or any(item.provider != provider for item in strategies)
        or project_oauth_source.provider != provider
    ):
        raise ValueError
    first, second = strategies
    if (
        first.requested_model_id != second.requested_model_id
        or first.resolved_model_id != second.resolved_model_id
        or first.model_request_parameters != second.model_request_parameters
        or first.resolved_image_content_id != second.resolved_image_content_id
    ):
        raise ValueError
    strategy_evidence_sha256 = tuple(
        (item.implementation_strategy, item.canonical_evidence_sha256) for item in strategies
    )
    provider_payload = {
        "schema_version": PROVIDER_HOOK_PROVIDER_EVIDENCE_SCHEMA_VERSION,
        "contract_sha256": contract_sha256,
        "provider": provider,
        "project_oauth_source_evidence_sha256": (project_oauth_source.canonical_evidence_sha256),
        "strategy_evidence": [
            {
                "implementation_strategy": strategy,
                "canonical_evidence_sha256": digest,
            }
            for strategy, digest in strategy_evidence_sha256
        ],
    }
    provider_id, native_hook_contract_version = _PROVIDER_RUNTIME_IDENTITIES[provider]
    return ProviderHookProviderEvidence(
        provider=provider,
        provider_id=provider_id,
        native_hook_contract_version=native_hook_contract_version,
        resolved_image_content_id=first.resolved_image_content_id,
        requested_model_id=first.requested_model_id,
        resolved_model_id=first.resolved_model_id,
        model_request_parameters=first.model_request_parameters,
        strategy_evidence_sha256=strategy_evidence_sha256,
        project_oauth_source_evidence_sha256=(project_oauth_source.canonical_evidence_sha256),
        hook_cadence_effect_content_sha256=hashlib.sha256(
            _canonical_json(provider_payload)
        ).hexdigest(),
    )


def _model_request_parameters(raw: object) -> tuple[ModelRequestParameter, ...]:
    if type(raw) is not list:
        raise ValueError
    parameters: list[ModelRequestParameter] = []
    for item in raw:
        if type(item) is not dict or set(item) != {"name", "value"}:
            raise ValueError
        name = item["name"]
        value = item["value"]
        if type(name) is not str or name not in _INFERENCE_AFFECTING_MODEL_PARAMETER_NAMES:
            raise ValueError
        if type(value) not in (str, int, float, bool):
            raise ValueError
        if isinstance(value, str) and len(value) > 256:
            raise ValueError
        parameters.append(ModelRequestParameter(name=name, value=value))
    result = tuple(parameters)
    if tuple(parameter.name for parameter in result) != tuple(
        sorted(parameter.name for parameter in result)
    ) or len({parameter.name for parameter in result}) != len(result):
        raise ValueError
    return result


def _model_denial_category_counts(
    raw: object,
) -> tuple[tuple[str, int], ...]:
    if type(raw) is not dict:
        raise ValueError
    allowed_categories = {category.value for category in GatewayDenialCategory}
    if any(
        type(category) is not str
        or category not in allowed_categories
        or type(count) is not int
        or count <= 0
        for category, count in raw.items()
    ):
        raise ValueError
    return tuple(sorted(raw.items()))


def _model_id(raw: object) -> str:
    validate_stable_identifier("model_id", raw)
    assert isinstance(raw, str)
    return raw


def _resolved_image_id(raw: object) -> str:
    if (
        type(raw) is not str
        or not raw.startswith("sha256:")
        or len(raw) != 71
        or any(character not in "0123456789abcdef" for character in raw[7:])
    ):
        raise ValueError
    return raw


def _sha256(raw: object) -> str:
    if (
        type(raw) is not str
        or len(raw) != 64
        or any(character not in "0123456789abcdef" for character in raw)
    ):
        raise ValueError
    return raw


def _nonnegative_int(raw: object) -> int:
    if type(raw) is not int or raw < 0:
        raise ValueError
    return raw


def _strict_bool(raw: object) -> bool:
    if type(raw) is not bool:
        raise ValueError
    return raw


def _nonempty_string(raw: object) -> str:
    if type(raw) is not str or not raw or "\x00" in raw:
        raise ValueError
    return raw


def _nonempty_string_list(raw: object) -> list[str]:
    if (
        type(raw) is not list
        or not raw
        or any(type(value) is not str or not value or "\x00" in value for value in raw)
    ):
        raise ValueError
    return raw


def _canonical_json(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _strict_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if type(key) is not str or key in result:
            raise ValueError
        result[key] = value
    return result


def _reject_json_constant(_value: str) -> object:
    raise ValueError
