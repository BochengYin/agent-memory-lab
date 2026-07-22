"""Explicitly acknowledged provider-native hook live-evidence runner.

Importing this module is side-effect free. Provider Docker/OAuth/model surfaces
are constructed only after the exact acknowledgement is present. Provider
drivers retain and sanitize raw streams locally; this module accepts only the
fixed typed evidence below.
"""

from __future__ import annotations

import hashlib
import json
import sys
import uuid
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Protocol

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
if __name__ == "__main__":
    sys.modules.setdefault(
        "tools.feasibility_checks.container_execution_hook_init_only.live_runner",
        sys.modules[__name__],
    )

from agent_memory_lab.authentication import AgentProvider
from agent_memory_lab.execution.provider_hook_live_evidence import (
    PROVIDER_HOOK_LIVE_RESULT_SCHEMA_VERSION,
    PROVIDER_HOOK_STRATEGY_EVIDENCE_FIELDS,
    ProjectOAuthProviderLifecycleEvidence,
    ProviderHookDispatchAuditEvidence,
    expected_provider_hook_cadence,
    parse_provider_hook_dispatch_audit_evidence,
    parse_provider_hook_live_result,
)
from agent_memory_lab.implementations.authentication.project_oauth_source_runtime import (
    ProjectOAuthSourceRuntimeConfiguration,
    build_project_oauth_source_runtime_configuration,
)
from agent_memory_lab.model_gateway.attempt_grant import (
    GatewayModelRuntimeObservationEvidence,
    ModelRuntimeDeclaration,
    gateway_model_runtime_observation_payload,
    parse_gateway_model_runtime_observation_payload,
)
from agent_memory_lab.model_gateway.policy import GatewayDenialCategory
from agent_memory_lab.model_gateway.production_sidecar import (
    PRODUCTION_GATEWAY_SIDECAR_SOURCE_SHA256,
)
from agent_memory_lab.models.experiment import ModelRequestParameter
from agent_memory_lab.models.memory import validate_stable_identifier
from tools.feasibility_checks.container_execution_hook_init_only.context_nonce_contract import (
    CONTEXT_EFFECT_EVENTS,
    PRIVATE_CONTEXT_NONCE_PATH,
    PrivateContextNoncePlan,
    context_marker_sha256_by_event,
)
from tools.feasibility_checks.container_execution_hook_init_only.live_runner_contract import (  # noqa: E501
    build_contract,
)
from tools.feasibility_checks.container_execution_hook_init_only.probe_asset_contract import (
    EXPECTED_HOOK_PROBE_CONFIGURATION_SHA256,
    EXPECTED_HOOK_PROBE_HANDLER_SHA256,
)

LIVE_ACKNOWLEDGEMENT = (
    "--acknowledge-real-claude-and-codex-native-hooks-and-up-to-sixteen-model-turns"
)
PROJECT_OAUTH_HELPER_EXECUTABLE_ARGUMENT = "--project-oauth-helper-executable"
PROJECT_OAUTH_HELPER_CONTENT_SHA256_ARGUMENT = "--project-oauth-helper-content-sha256"
PROJECT_OAUTH_LOCK_ROOT_ARGUMENT = "--project-oauth-lock-root"
LIVE_RESULT_SCHEMA_VERSION = PROVIDER_HOOK_LIVE_RESULT_SCHEMA_VERSION
SANITIZED_CAPTURE_SCHEMA_VERSION = "agent-memory-lab.provider-native-hook-sanitized-capture/v8"

_HARD_TIMEOUT_SECONDS = 300
_MAXIMUM_MODEL_TURNS_PER_SCENARIO = 5
_MAXIMUM_MODEL_TURNS_PER_RUN = 16
_EXPECTED_HANDLER_HASHES = (
    (
        "self-improvement-activator",
        "a3851f4db5df500b93dbdc444ca17efb650831edd1693197b12fff8f22279133",
    ),
    (
        "self-improvement-error-detector",
        "e5a7b7394dd6a73b17165d6abd5183eb02a3fdf66ced0f3980365625db8cf866",
    ),
    (
        "self-improvement-pre-flight",
        "4f339551703b4cf812a14a0aeb0be87ff1a83e41f3b61595bb0e0b908504a605",
    ),
)
_EXPECTED_CONFIGURATION_HASHES = {
    "claude": "721b67034fc32fdc57bb421b8c9260eca1a28e5ac830bf856f4b37fd4533dac1",
    "codex": "02d971fbbb39e4ca3b2a9097bd5d4e24b88d08f018b718c9b6b0b5290a7558cb",
}
_EXPECTED_CLI_VERSIONS = {"claude": "2.1.185", "codex": "0.144.1"}
_CLEANUP_FAILURE_OPERATIONS = frozenset(
    {
        "grant_revoke_started",
        "agent_processes_stopped",
        "inflight_requests_cancelled",
        "streams_drained",
        "quiescence_observed",
        "before_usage_seal_completed",
        "usage_sealed",
        "grant_revoked",
        "strategy_close",
        "resource_cleanup",
        "private_state_stage",
        "strategy_activation",
        "strategy_activation_precondition",
        "strategy_activation_deadline",
        "strategy_activation_dispatch_prefix",
        "strategy_activation_process_transport",
        "strategy_activation_gateway_activation",
    }
)
_EXPECTED_EVENTS = {
    "claude": frozenset({"SessionStart", "UserPromptSubmit", "PostToolUse", "Stop", "SessionEnd"}),
    "codex": frozenset({"SessionStart", "UserPromptSubmit", "PostToolUse", "Stop"}),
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
_RELAY_IMPLEMENTATION_ID = "agent-memory-lab-hook-dispatch-relay"
_RELAY_IMPLEMENTATION_VERSION = "1"
_RELAY_PROFILE_SHA256 = "3f55cf987d62106bf157a16c111aaec14dd308c4b42adfb0047eaf7a3b657d5b"
_MAXIMUM_SANITIZED_CAPTURE_BYTES = 64 * 1024
_MAXIMUM_FAILURE_DIAGNOSTIC_REQUEST_COUNT = 256
_SANITIZED_CAPTURE_SAFETY_FIELDS = frozenset(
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
        "project_credential_source_persisted",
        "project_credential_source_read",
        "raw_provider_output_persisted",
        "raw_credential_values_persisted_in_run_artifacts",
        "private_context_nonce_file_proven",
        "private_context_nonce_file_destroyed",
        "private_stop_state_reset_proven",
        "private_stop_state_destroyed",
        "provider_lifecycle_end_observed",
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

SANITIZED_PROVIDER_EVIDENCE_FIELDS = PROVIDER_HOOK_STRATEGY_EVIDENCE_FIELDS

_ISOLATED_CREDENTIAL_BOOTSTRAP_FAILURE_STAGES = frozenset(
    {
        "store_prepare",
        "provider_refresh_process",
        "provider_process_quiescence",
        "credential_scan",
        "rotation_export",
        "keychain_writeback",
        "deadline_commit",
    }
)
_SANITIZED_CAPTURE_FAILURE_STAGES = frozenset(
    {
        "canonical_digest",
        "dispatch_audit",
        "envelope",
        "event_shape",
        "model_runtime",
        "request_binding",
        "typed_evidence",
    }
)
_GATE_KINDS = frozenset(
    {
        "cleanup_unproven",
        "cli_version_mismatch",
        "codex_hook_hash_trust_unproven",
        "codex_project_trust_unproven",
        "configuration_hash_mismatch",
        "context_injection_unproven",
        "declared_gateway_route_unproven",
        "dispatch_identity_unproven",
        "dispatch_retry_unproven",
        "docker_cli_missing",
        "docker_daemon_unavailable",
        "handler_hash_mismatch",
        "handler_model_denial_unproven",
        "handler_network_denial_unproven",
        "hard_timeout_mismatch",
        "hook_relay_profile_mismatch",
        "hook_relay_profile_unavailable",
        "hook_sidecar_mount_unproven",
        "ambient_provider_credential_source_read",
        "host_credential_source_mounted",
        "identical_payload_dispatches_merged",
        "isolated_credential_bootstrap_unproven",
        "live_execution_failed",
        "long_lived_strategy_unsupported",
        "model_turn_bound_exceeded",
        "model_request_parameters_unproven",
        "model_gateway_policy_evidence_mismatch",
        "model_runtime_inconsistent_across_strategies",
        "model_runtime_lock_unproven",
        "model_runtime_telemetry_unavailable",
        "payload_key_set_invalid",
        "pinned_image_contract_mismatch",
        "pinned_image_missing",
        "private_hook_probe_state_runtime_unproven",
        "provider_event_contract_mismatch",
        "provider_event_count_mismatch",
        "provider_lifecycle_end_unproven",
        "provider_session_continuity_unproven",
        "provider_turn_observation_unproven",
        "project_credential_source_persistence_unproven",
        "project_credential_source_read_unproven",
        "raw_credential_values_persisted_in_run_artifacts",
        "raw_provider_output_persisted",
        "resolved_image_invalid",
        "sanitized_capture_parse_unproven",
        "sanitized_capture_state_unproven",
        "sanitized_capture_export_unproven",
        "stop_block_unproven",
        "stop_probe_asset_mismatch",
        "session_end_capability_mismatch",
    }
) | frozenset(
    f"isolated_credential_bootstrap_unproven_{stage}"
    for stage in _ISOLATED_CREDENTIAL_BOOTSTRAP_FAILURE_STAGES
) | frozenset(
    f"sanitized_capture_{stage}_unproven" for stage in _SANITIZED_CAPTURE_FAILURE_STAGES
)


def isolated_credential_bootstrap_failure_kind(stage: object) -> str:
    """Return one closed, secret-free bootstrap gate without exception details."""

    if type(stage) is str and stage in _ISOLATED_CREDENTIAL_BOOTSTRAP_FAILURE_STAGES:
        return f"isolated_credential_bootstrap_unproven_{stage}"
    return "isolated_credential_bootstrap_unproven"


class HookLiveProvider(StrEnum):
    CLAUDE = "claude"
    CODEX = "codex"


class HookImplementationStrategy(StrEnum):
    CLI_RESUME = "cli_resume"
    LONG_LIVED_PROCESS = "long_lived_process"


class SessionEndNativeHookStatus(StrEnum):
    """Pinned capability finding, distinct from generic process/session close."""

    DELIVERY_OBSERVED = "native_hook_delivery_observed"
    NATIVE_EVENT_UNAVAILABLE = "native_event_unavailable"


class SanitizedCaptureValidationError(ValueError):
    """One fixed parse stage with no provider content or exception detail."""

    def __init__(self, stage: str) -> None:
        if stage not in _SANITIZED_CAPTURE_FAILURE_STAGES:
            raise ValueError("sanitized capture failure stage is not allowlisted")
        self.stage = stage
        super().__init__("provider sanitized capture is invalid")


def sanitized_capture_failure_kind(error: object) -> str:
    """Map one parser failure to an allowlisted, secret-free gate kind."""

    stage = getattr(error, "stage", None)
    if type(stage) is str and stage in _SANITIZED_CAPTURE_FAILURE_STAGES:
        return f"sanitized_capture_{stage}_unproven"
    return "sanitized_capture_parse_unproven"


@dataclass(frozen=True)
class ProviderHookLiveRequest:
    """Complete bounded input to one provider-local live adapter."""

    provider: HookLiveProvider
    contract_sha256: str
    context_nonce: str
    context_nonce_sha256: str
    private_context_nonce_path: str
    initial_task_prompt: str
    public_feedback_prompt: str
    hard_timeout_seconds: int
    maximum_model_turns_per_scenario: int
    host_mounts: tuple[str, ...]
    host_credential_path: None
    persist_raw_provider_output: bool
    hook_handler_network_mode: str
    hook_handler_model_access: str
    implementation_strategies: tuple[HookImplementationStrategy, ...]
    expected_events: frozenset[str]
    expected_cli_version: str
    expected_configuration_sha256: str
    expected_handler_sha256: tuple[tuple[str, str], ...]
    expected_probe_configuration_sha256: str
    expected_probe_handler_sha256: str
    relay_implementation_id: str
    relay_implementation_version: str
    relay_profile_sha256: str

    def __post_init__(self) -> None:
        if type(self.provider) is not HookLiveProvider:
            raise ValueError("provider must be a HookLiveProvider")
        _require_sha256("contract_sha256", self.contract_sha256)
        try:
            plan = PrivateContextNoncePlan(self.context_nonce)
        except ValueError:
            raise ValueError("context nonce must remain absent from provider prompts") from None
        if (
            self.context_nonce_sha256 != plan.context_nonce_sha256
            or self.private_context_nonce_path != PRIVATE_CONTEXT_NONCE_PATH
            or any(
                self.context_nonce in prompt
                for prompt in (self.initial_task_prompt, self.public_feedback_prompt)
            )
            or any(
                marker in prompt
                for _event, marker in plan.markers_by_event
                for prompt in (self.initial_task_prompt, self.public_feedback_prompt)
            )
        ):
            raise ValueError("context nonce must remain absent from provider prompts")
        if self.hard_timeout_seconds != _HARD_TIMEOUT_SECONDS:
            raise ValueError("hard timeout must match the live contract")
        if self.maximum_model_turns_per_scenario != _MAXIMUM_MODEL_TURNS_PER_SCENARIO:
            raise ValueError("model-turn bound must match the live contract")
        if self.host_mounts != () or self.host_credential_path is not None:
            raise ValueError("live requests must not expose host paths")
        if self.persist_raw_provider_output is not False:
            raise ValueError("raw provider output persistence is forbidden")
        if self.hook_handler_network_mode != "none" or self.hook_handler_model_access != "none":
            raise ValueError("hook handler network and model access must be denied")
        if self.implementation_strategies != tuple(HookImplementationStrategy):
            raise ValueError("both exact implementation strategies are required")
        _require_sha256(
            "expected_probe_configuration_sha256",
            self.expected_probe_configuration_sha256,
        )
        _require_sha256(
            "expected_probe_handler_sha256",
            self.expected_probe_handler_sha256,
        )
        if (
            self.expected_probe_configuration_sha256
            != EXPECTED_HOOK_PROBE_CONFIGURATION_SHA256[self.provider.value]
            or self.expected_probe_handler_sha256 != EXPECTED_HOOK_PROBE_HANDLER_SHA256
        ):
            raise ValueError("probe hashes must match the v12 live contract")

    @property
    def context_marker_sha256_by_event(self) -> tuple[tuple[str, str], ...]:
        return context_marker_sha256_by_event(self.context_nonce)


@dataclass(frozen=True)
class ProviderHookStrategyEvidence:
    """Sanitized provider result whose safety/runtime facts are byte-bound."""

    provider: HookLiveProvider
    implementation_strategy: HookImplementationStrategy
    resolved_image_content_id: str
    cli_version: str
    configuration_sha256: str
    handler_sha256: tuple[tuple[str, str], ...]
    probe_configuration_sha256: str
    probe_handler_sha256: str
    coding_task_identity_sha256: str
    provider_session_continuity: bool
    session_end_native_hook_status: SessionEndNativeHookStatus
    event_order: tuple[str, ...]
    event_counts: tuple[tuple[str, int], ...]
    payload_key_sets: tuple[tuple[str, tuple[str, ...]], ...]
    context_nonce_sha256: str
    context_marker_sha256_by_event: tuple[tuple[str, str], ...]
    context_effect_observed_by_event: tuple[tuple[str, bool], ...]
    stop_block_observed: bool
    provider_deliveries_observed: int
    unique_hook_dispatch_ids_observed: int
    same_dispatch_transport_retry_replayed: bool
    identical_payload_dispatches_not_merged: bool
    dispatch_audit_evidence: ProviderHookDispatchAuditEvidence
    dispatch_audit_evidence_sha256: str
    codex_project_trust_preseeded: bool | None
    codex_exact_hook_hash_trust_preseeded: bool | None
    requested_model_id: str
    resolved_model_id: str
    model_request_parameters: tuple[ModelRequestParameter, ...]
    model_runtime_observation: GatewayModelRuntimeObservationEvidence
    model_runtime_observation_sha256: str
    model_received_request_count: int
    model_provider_request_count: int
    model_denied_request_count: int
    model_denial_category_counts: tuple[tuple[str, int], ...]
    model_runtime_observed_at_gateway: bool
    inference_parameter_capture_complete: bool
    model_turn_count: int
    declared_gateway_only: bool
    isolated_credential_bootstrap: bool
    ambient_provider_credential_source_read: bool
    project_credential_source_read: bool
    host_credential_source_mounted: bool
    project_credential_source_persisted: bool
    raw_credential_values_persisted_in_run_artifacts: bool
    raw_provider_output_persisted: bool
    handler_network_access_denied: bool
    handler_model_access_denied: bool
    private_context_nonce_file_proven: bool
    private_context_nonce_file_destroyed: bool
    private_stop_state_reset_proven: bool
    private_stop_state_destroyed: bool
    provider_lifecycle_end_observed: bool
    hard_timeout_seconds: int

    def __post_init__(self) -> None:
        if type(self.provider) is not HookLiveProvider:
            raise ValueError("provider must be a HookLiveProvider")
        if type(self.implementation_strategy) is not HookImplementationStrategy:
            raise ValueError("implementation_strategy must be exact")
        for name in (
            "provider_session_continuity",
            "provider_lifecycle_end_observed",
            "stop_block_observed",
            "same_dispatch_transport_retry_replayed",
            "identical_payload_dispatches_not_merged",
            "model_runtime_observed_at_gateway",
            "inference_parameter_capture_complete",
            "declared_gateway_only",
            "isolated_credential_bootstrap",
            "ambient_provider_credential_source_read",
            "project_credential_source_read",
            "host_credential_source_mounted",
            "project_credential_source_persisted",
            "raw_credential_values_persisted_in_run_artifacts",
            "raw_provider_output_persisted",
            "handler_network_access_denied",
            "handler_model_access_denied",
            "private_context_nonce_file_proven",
            "private_context_nonce_file_destroyed",
            "private_stop_state_reset_proven",
            "private_stop_state_destroyed",
        ):
            if type(getattr(self, name)) is not bool:
                raise ValueError(f"{name} must be an exact bool")
        if type(self.session_end_native_hook_status) is not SessionEndNativeHookStatus:
            raise ValueError("session_end_native_hook_status must be exact")
        _require_sha256("context_nonce_sha256", self.context_nonce_sha256)
        _require_sha256(
            "coding_task_identity_sha256",
            self.coding_task_identity_sha256,
        )
        _require_sha256(
            "dispatch_audit_evidence_sha256",
            self.dispatch_audit_evidence_sha256,
        )
        _require_sha256(
            "model_runtime_observation_sha256",
            self.model_runtime_observation_sha256,
        )
        if (
            type(self.dispatch_audit_evidence) is not ProviderHookDispatchAuditEvidence
            or self.coding_task_identity_sha256
            != hashlib.sha256(f"h2-{self.provider.value}-hook-probe".encode()).hexdigest()
            or self.dispatch_audit_evidence.provider != self.provider.value
            or self.dispatch_audit_evidence.implementation_strategy
            != self.implementation_strategy.value
            or self.dispatch_audit_evidence.coding_task_identity_sha256
            != self.coding_task_identity_sha256
            or self.dispatch_audit_evidence.canonical_dispatch_audit_sha256
            != self.dispatch_audit_evidence_sha256
        ):
            raise ValueError("dispatch audit evidence must match outer identity")
        if (
            type(self.context_marker_sha256_by_event) is not tuple
            or tuple(event for event, _digest in self.context_marker_sha256_by_event)
            != CONTEXT_EFFECT_EVENTS
            or any(
                _invalid_sha256(digest) for _event, digest in self.context_marker_sha256_by_event
            )
            or type(self.context_effect_observed_by_event) is not tuple
            or tuple(event for event, _observed in self.context_effect_observed_by_event)
            != CONTEXT_EFFECT_EVENTS
            or any(
                type(observed) is not bool
                for _event, observed in self.context_effect_observed_by_event
            )
        ):
            raise ValueError("per-event context evidence must remain canonical")
        validate_stable_identifier("requested_model_id", self.requested_model_id)
        validate_stable_identifier("resolved_model_id", self.resolved_model_id)
        if (
            type(self.model_request_parameters) is not tuple
            or any(
                type(parameter) is not ModelRequestParameter
                for parameter in self.model_request_parameters
            )
            or tuple(parameter.name for parameter in self.model_request_parameters)
            != tuple(sorted(parameter.name for parameter in self.model_request_parameters))
            or len({parameter.name for parameter in self.model_request_parameters})
            != len(self.model_request_parameters)
        ):
            raise ValueError(
                "model_request_parameters must be a canonical tuple of "
                "ModelRequestParameter values"
            )
        if any(
            parameter.name not in _INFERENCE_AFFECTING_MODEL_PARAMETER_NAMES
            for parameter in self.model_request_parameters
        ):
            raise ValueError(
                "model_request_parameters may contain only fixed inference-affecting fields"
            )
        expected_observation_provider = (
            AgentProvider.CLAUDE_CODE
            if self.provider is HookLiveProvider.CLAUDE
            else AgentProvider.CODEX
        )
        declared_model_runtime = ModelRuntimeDeclaration(
            requested_model_id=self.requested_model_id,
            resolved_model_id=self.resolved_model_id,
            model_request_parameters=self.model_request_parameters,
        )
        if (
            type(self.model_runtime_observation) is not GatewayModelRuntimeObservationEvidence
            or self.model_runtime_observation.provider is not expected_observation_provider
            or self.model_runtime_observation.model_runtime != declared_model_runtime
            or self.model_runtime_observation.inference_request_count <= 0
            or self.model_runtime_observation.canonical_sha256
            != self.model_runtime_observation_sha256
        ):
            raise ValueError("model runtime observation must match outer provider and runtime")
        for name in (
            "model_received_request_count",
            "model_provider_request_count",
            "model_denied_request_count",
        ):
            value = getattr(self, name)
            if type(value) is not int or value < 0:
                raise ValueError(f"{name} must be a non-negative integer")
        if (
            self.model_received_request_count
            != self.model_provider_request_count + self.model_denied_request_count
            or self.model_provider_request_count
            != self.model_runtime_observation.inference_request_count
            or type(self.model_denial_category_counts) is not tuple
            or any(
                type(item) is not tuple
                or len(item) != 2
                or type(item[0]) is not str
                or item[0] not in {category.value for category in GatewayDenialCategory}
                or type(item[1]) is not int
                or item[1] <= 0
                for item in self.model_denial_category_counts
            )
            or tuple(category for category, _count in self.model_denial_category_counts)
            != tuple(sorted({category for category, _count in (self.model_denial_category_counts)}))
            or sum(count for _category, count in self.model_denial_category_counts)
            != self.model_denied_request_count
        ):
            raise ValueError("model gateway request and denial evidence is inconsistent")
        for name in (
            "model_turn_count",
            "provider_deliveries_observed",
            "unique_hook_dispatch_ids_observed",
            "hard_timeout_seconds",
        ):
            if type(getattr(self, name)) is not int:
                raise ValueError(f"{name} must be an exact int")

    def sanitized(self) -> dict[str, object]:
        result_without_hash: dict[str, object] = {
            "provider": self.provider.value,
            "implementation_strategy": self.implementation_strategy.value,
            "resolved_image_content_id": self.resolved_image_content_id,
            "cli_version": self.cli_version,
            "configuration_sha256": self.configuration_sha256,
            "handler_sha256": dict(self.handler_sha256),
            "probe_configuration_sha256": self.probe_configuration_sha256,
            "probe_handler_sha256": self.probe_handler_sha256,
            "coding_task_identity_sha256": self.coding_task_identity_sha256,
            "provider_session_continuity": self.provider_session_continuity,
            "session_end_native_hook_status": self.session_end_native_hook_status.value,
            "event_order": list(self.event_order),
            "event_counts": dict(self.event_counts),
            "payload_key_sets": {event: list(keys) for event, keys in self.payload_key_sets},
            "context_nonce_sha256": self.context_nonce_sha256,
            "context_marker_sha256_by_event": dict(self.context_marker_sha256_by_event),
            "context_effect_observed_by_event": dict(self.context_effect_observed_by_event),
            "stop_block_observed": self.stop_block_observed,
            "provider_deliveries_observed": self.provider_deliveries_observed,
            "unique_hook_dispatch_ids_observed": (self.unique_hook_dispatch_ids_observed),
            "same_dispatch_transport_retry_replayed": (self.same_dispatch_transport_retry_replayed),
            "identical_payload_dispatches_not_merged": (
                self.identical_payload_dispatches_not_merged
            ),
            "dispatch_audit_evidence_sha256": (self.dispatch_audit_evidence_sha256),
            "dispatch_audit_evidence": self.dispatch_audit_evidence.sanitized(),
            "codex_project_trust_preseeded": self.codex_project_trust_preseeded,
            "codex_exact_hook_hash_trust_preseeded": (self.codex_exact_hook_hash_trust_preseeded),
            "model_runtime": {
                "requested_model_id": self.requested_model_id,
                "resolved_model_id": self.resolved_model_id,
                "model_request_parameters": [
                    {"name": parameter.name, "value": parameter.value}
                    for parameter in self.model_request_parameters
                ],
            },
            "model_runtime_observation_sha256": (self.model_runtime_observation_sha256),
            "model_runtime_observation": (
                gateway_model_runtime_observation_payload(self.model_runtime_observation)
            ),
            "model_received_request_count": (self.model_received_request_count),
            "model_provider_request_count": (self.model_provider_request_count),
            "model_denied_request_count": self.model_denied_request_count,
            "model_denial_category_counts": dict(self.model_denial_category_counts),
            "safety": {
                "ambient_provider_credential_source_read": (
                    self.ambient_provider_credential_source_read
                ),
                "declared_gateway_only": self.declared_gateway_only,
                "handler_model_access_denied": self.handler_model_access_denied,
                "handler_network_access_denied": self.handler_network_access_denied,
                "hard_timeout_seconds": self.hard_timeout_seconds,
                "host_credential_source_mounted": (self.host_credential_source_mounted),
                "inference_parameter_capture_complete": (self.inference_parameter_capture_complete),
                "isolated_credential_bootstrap": self.isolated_credential_bootstrap,
                "model_runtime_observed_at_gateway": (self.model_runtime_observed_at_gateway),
                "model_turn_count": self.model_turn_count,
                "project_credential_source_persisted": (self.project_credential_source_persisted),
                "project_credential_source_read": (self.project_credential_source_read),
                "raw_provider_output_persisted": self.raw_provider_output_persisted,
                "raw_credential_values_persisted_in_run_artifacts": (
                    self.raw_credential_values_persisted_in_run_artifacts
                ),
                "private_context_nonce_file_proven": (self.private_context_nonce_file_proven),
                "private_context_nonce_file_destroyed": (self.private_context_nonce_file_destroyed),
                "private_stop_state_reset_proven": self.private_stop_state_reset_proven,
                "private_stop_state_destroyed": self.private_stop_state_destroyed,
                "provider_lifecycle_end_observed": self.provider_lifecycle_end_observed,
            },
        }
        canonical = json.dumps(
            result_without_hash,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        result = {
            **result_without_hash,
            "canonical_evidence_sha256": hashlib.sha256(canonical).hexdigest(),
        }
        if set(result) != set(SANITIZED_PROVIDER_EVIDENCE_FIELDS):
            raise RuntimeError("sanitized provider evidence schema drifted")
        return result


@dataclass(frozen=True)
class ModelGatewayPolicyFailureDiagnostic:
    """Bounded, provider-content-free counts retained only on policy failure."""

    implementation_strategy: HookImplementationStrategy
    model_received_request_count: int
    model_provider_request_count: int
    model_denied_request_count: int
    model_denial_category_counts: tuple[tuple[str, int], ...]
    local_catalog_fallback_request_count: int
    local_catalog_fallback_request_counts_before_inference_request: tuple[int, ...]

    def __post_init__(self) -> None:
        counts = (
            self.model_received_request_count,
            self.model_provider_request_count,
            self.model_denied_request_count,
            self.local_catalog_fallback_request_count,
        )
        if (
            type(self.implementation_strategy) is not HookImplementationStrategy
            or any(
                type(count) is not int
                or count < 0
                or count > _MAXIMUM_FAILURE_DIAGNOSTIC_REQUEST_COUNT
                for count in counts
            )
            or self.model_provider_request_count <= 0
            or self.model_received_request_count
            != self.model_provider_request_count + self.model_denied_request_count
            or type(self.model_denial_category_counts) is not tuple
            or any(
                type(item) is not tuple
                or len(item) != 2
                or type(item[0]) is not str
                or item[0] not in {category.value for category in GatewayDenialCategory}
                or type(item[1]) is not int
                or item[1] <= 0
                or item[1] > _MAXIMUM_FAILURE_DIAGNOSTIC_REQUEST_COUNT
                for item in self.model_denial_category_counts
            )
            or tuple(category for category, _count in self.model_denial_category_counts)
            != tuple(sorted({category for category, _count in self.model_denial_category_counts}))
            or sum(count for _category, count in self.model_denial_category_counts)
            != self.model_denied_request_count
            or self.local_catalog_fallback_request_count
            != dict(self.model_denial_category_counts).get(
                GatewayDenialCategory.LOCAL_CATALOG_FALLBACK.value,
                0,
            )
            or type(self.local_catalog_fallback_request_counts_before_inference_request)
            is not tuple
            or len(self.local_catalog_fallback_request_counts_before_inference_request)
            != self.model_provider_request_count
            or any(
                type(count) is not int
                or count < 0
                or count > self.local_catalog_fallback_request_count
                for count in self.local_catalog_fallback_request_counts_before_inference_request
            )
        ):
            raise ValueError("model gateway policy failure diagnostic is invalid")

    def sanitized(self) -> dict[str, object]:
        return {
            "implementation_strategy": self.implementation_strategy.value,
            "local_catalog_fallback_request_count": (
                self.local_catalog_fallback_request_count
            ),
            "local_catalog_fallback_request_counts_before_inference_request": list(
                self.local_catalog_fallback_request_counts_before_inference_request
            ),
            "model_denial_category_counts": dict(self.model_denial_category_counts),
            "model_denied_request_count": self.model_denied_request_count,
            "model_provider_request_count": self.model_provider_request_count,
            "model_received_request_count": self.model_received_request_count,
        }


class ProviderHookLiveGateFailed(RuntimeError):
    """One fixed provider/strategy gate failed without retaining raw details."""

    def __init__(
        self,
        *,
        provider: HookLiveProvider,
        strategy: HookImplementationStrategy | None,
        kind: str,
        diagnostic: ModelGatewayPolicyFailureDiagnostic | None = None,
    ) -> None:
        if type(provider) is not HookLiveProvider:
            raise ValueError("provider must be a HookLiveProvider")
        if strategy is not None and type(strategy) is not HookImplementationStrategy:
            raise ValueError("strategy must be a HookImplementationStrategy or None")
        if kind not in _GATE_KINDS:
            raise ValueError("provider live gate kind is not allowlisted")
        if kind == "model_gateway_policy_evidence_mismatch":
            if (
                type(diagnostic) is not ModelGatewayPolicyFailureDiagnostic
                or strategy is not diagnostic.implementation_strategy
            ):
                raise ValueError("model gateway policy failure requires exact diagnostic")
        elif diagnostic is not None:
            raise ValueError("provider live gate diagnostic is not allowed")
        self.provider = provider
        self.strategy = strategy
        self.kind = kind
        self.diagnostic = diagnostic
        super().__init__(kind)


class ProviderHookLiveDriver(Protocol):
    provider: HookLiveProvider

    def run(
        self,
        request: ProviderHookLiveRequest,
    ) -> tuple[ProviderHookStrategyEvidence, ...]: ...

    def close(self) -> bool: ...

    def project_oauth_source_lifecycle_evidence(
        self,
    ) -> ProjectOAuthProviderLifecycleEvidence: ...


def parse_provider_hook_sanitized_capture(
    serialized: bytes,
    *,
    expected_provider: HookLiveProvider,
    expected_strategy: HookImplementationStrategy,
    expected_context_nonce_sha256: str | None = None,
    expected_context_marker_sha256_by_event: tuple[tuple[str, str], ...] | None = None,
) -> ProviderHookStrategyEvidence:
    """Parse the only provider-local wire allowed to cross into the runner."""

    if (
        type(serialized) is not bytes
        or not serialized
        or len(serialized) > _MAXIMUM_SANITIZED_CAPTURE_BYTES
        or type(expected_provider) is not HookLiveProvider
        or type(expected_strategy) is not HookImplementationStrategy
    ):
        raise SanitizedCaptureValidationError("envelope")
    try:
        value = json.loads(
            serialized,
            object_pairs_hook=_strict_capture_object,
            parse_constant=_reject_json_constant,
        )
    except (UnicodeError, json.JSONDecodeError, ValueError):
        raise SanitizedCaptureValidationError("envelope") from None
    expected_fields = set(SANITIZED_PROVIDER_EVIDENCE_FIELDS) | {"schema_version"}
    if (
        type(value) is not dict
        or set(value) != expected_fields
        or value["schema_version"] != SANITIZED_CAPTURE_SCHEMA_VERSION
        or value["provider"] != expected_provider.value
        or value["implementation_strategy"] != expected_strategy.value
    ):
        raise SanitizedCaptureValidationError("envelope")
    safety = value["safety"]
    if type(safety) is not dict or set(safety) != _SANITIZED_CAPTURE_SAFETY_FIELDS:
        raise SanitizedCaptureValidationError("envelope")
    model_runtime = value["model_runtime"]
    if type(model_runtime) is not dict or set(model_runtime) != {
        "model_request_parameters",
        "requested_model_id",
        "resolved_model_id",
    }:
        raise SanitizedCaptureValidationError("envelope")
    stage = "event_shape"
    try:
        event_order = _strict_string_tuple(value["event_order"])
        event_counts_by_name = _strict_int_mapping(value["event_counts"])
        event_names = tuple(dict.fromkeys(event_order))
        if set(event_counts_by_name) != set(event_names):
            raise ValueError
        event_counts = tuple((event, event_counts_by_name[event]) for event in event_names)
        payload_key_sets_by_name = _strict_list_mapping(value["payload_key_sets"])
        if set(payload_key_sets_by_name) != set(event_names):
            raise ValueError
        payload_key_sets = tuple(
            (event, _strict_string_tuple(payload_key_sets_by_name[event])) for event in event_names
        )
        handler_sha256_by_name = _strict_string_mapping(value["handler_sha256"])
        context_marker_digests_by_event = _strict_string_mapping(
            value["context_marker_sha256_by_event"]
        )
        context_effects_by_event = _strict_bool_mapping(value["context_effect_observed_by_event"])
        if set(context_marker_digests_by_event) != set(CONTEXT_EFFECT_EVENTS) or set(
            context_effects_by_event
        ) != set(CONTEXT_EFFECT_EVENTS):
            raise ValueError
        stage = "model_runtime"
        model_request_parameters = _strict_model_request_parameters(
            model_runtime["model_request_parameters"]
        )
        model_runtime_observation = parse_gateway_model_runtime_observation_payload(
            value["model_runtime_observation"]
        )
        model_denial_category_counts_by_name = _strict_int_mapping_allow_empty(
            value["model_denial_category_counts"]
        )
        stage = "dispatch_audit"
        coding_task_identity_sha256 = _strict_string(value["coding_task_identity_sha256"])
        dispatch_audit_evidence = parse_provider_hook_dispatch_audit_evidence(
            value["dispatch_audit_evidence"],
            expected_provider=expected_provider.value,
            expected_strategy=expected_strategy.value,
            expected_coding_task_identity_sha256=(coding_task_identity_sha256),
        )
        stage = "typed_evidence"
        evidence = ProviderHookStrategyEvidence(
            provider=expected_provider,
            implementation_strategy=expected_strategy,
            resolved_image_content_id=_strict_string(value["resolved_image_content_id"]),
            cli_version=_strict_string(value["cli_version"]),
            configuration_sha256=_strict_string(value["configuration_sha256"]),
            handler_sha256=tuple(sorted(handler_sha256_by_name.items())),
            probe_configuration_sha256=_strict_string(value["probe_configuration_sha256"]),
            probe_handler_sha256=_strict_string(value["probe_handler_sha256"]),
            coding_task_identity_sha256=coding_task_identity_sha256,
            provider_session_continuity=_strict_bool(value["provider_session_continuity"]),
            session_end_native_hook_status=SessionEndNativeHookStatus(
                _strict_string(value["session_end_native_hook_status"])
            ),
            event_order=event_order,
            event_counts=event_counts,
            payload_key_sets=payload_key_sets,
            context_nonce_sha256=_strict_string(value["context_nonce_sha256"]),
            context_marker_sha256_by_event=tuple(
                (event, context_marker_digests_by_event[event]) for event in CONTEXT_EFFECT_EVENTS
            ),
            context_effect_observed_by_event=tuple(
                (event, context_effects_by_event[event]) for event in CONTEXT_EFFECT_EVENTS
            ),
            stop_block_observed=_strict_bool(value["stop_block_observed"]),
            provider_deliveries_observed=_strict_int(value["provider_deliveries_observed"]),
            unique_hook_dispatch_ids_observed=_strict_int(
                value["unique_hook_dispatch_ids_observed"]
            ),
            same_dispatch_transport_retry_replayed=_strict_bool(
                value["same_dispatch_transport_retry_replayed"]
            ),
            identical_payload_dispatches_not_merged=_strict_bool(
                value["identical_payload_dispatches_not_merged"]
            ),
            dispatch_audit_evidence=dispatch_audit_evidence,
            dispatch_audit_evidence_sha256=_strict_string(value["dispatch_audit_evidence_sha256"]),
            codex_project_trust_preseeded=_strict_optional_bool(
                value["codex_project_trust_preseeded"]
            ),
            codex_exact_hook_hash_trust_preseeded=_strict_optional_bool(
                value["codex_exact_hook_hash_trust_preseeded"]
            ),
            requested_model_id=_strict_string(model_runtime["requested_model_id"]),
            resolved_model_id=_strict_string(model_runtime["resolved_model_id"]),
            model_request_parameters=model_request_parameters,
            model_runtime_observation=model_runtime_observation,
            model_runtime_observation_sha256=_strict_string(
                value["model_runtime_observation_sha256"]
            ),
            model_received_request_count=_strict_int(value["model_received_request_count"]),
            model_provider_request_count=_strict_int(value["model_provider_request_count"]),
            model_denied_request_count=_strict_int(value["model_denied_request_count"]),
            model_denial_category_counts=tuple(
                sorted(model_denial_category_counts_by_name.items())
            ),
            model_runtime_observed_at_gateway=_strict_bool(
                safety["model_runtime_observed_at_gateway"]
            ),
            inference_parameter_capture_complete=_strict_bool(
                safety["inference_parameter_capture_complete"]
            ),
            model_turn_count=_strict_int(safety["model_turn_count"]),
            declared_gateway_only=_strict_bool(safety["declared_gateway_only"]),
            isolated_credential_bootstrap=_strict_bool(safety["isolated_credential_bootstrap"]),
            ambient_provider_credential_source_read=_strict_bool(
                safety["ambient_provider_credential_source_read"]
            ),
            project_credential_source_read=_strict_bool(safety["project_credential_source_read"]),
            host_credential_source_mounted=_strict_bool(safety["host_credential_source_mounted"]),
            project_credential_source_persisted=_strict_bool(
                safety["project_credential_source_persisted"]
            ),
            raw_credential_values_persisted_in_run_artifacts=_strict_bool(
                safety["raw_credential_values_persisted_in_run_artifacts"]
            ),
            raw_provider_output_persisted=_strict_bool(safety["raw_provider_output_persisted"]),
            handler_network_access_denied=_strict_bool(safety["handler_network_access_denied"]),
            handler_model_access_denied=_strict_bool(safety["handler_model_access_denied"]),
            private_context_nonce_file_proven=_strict_bool(
                safety["private_context_nonce_file_proven"]
            ),
            private_context_nonce_file_destroyed=_strict_bool(
                safety["private_context_nonce_file_destroyed"]
            ),
            private_stop_state_reset_proven=_strict_bool(safety["private_stop_state_reset_proven"]),
            private_stop_state_destroyed=_strict_bool(safety["private_stop_state_destroyed"]),
            provider_lifecycle_end_observed=_strict_bool(safety["provider_lifecycle_end_observed"]),
            hard_timeout_seconds=_strict_int(safety["hard_timeout_seconds"]),
        )
        validate_provider_strategy_evidence(evidence)
        stage = "request_binding"
        if (
            expected_context_nonce_sha256 is not None
            and evidence.context_nonce_sha256 != expected_context_nonce_sha256
        ) or (
            expected_context_marker_sha256_by_event is not None
            and evidence.context_marker_sha256_by_event != expected_context_marker_sha256_by_event
        ):
            raise ValueError
        stage = "canonical_digest"
        if value["canonical_evidence_sha256"] != evidence.sanitized()["canonical_evidence_sha256"]:
            raise ValueError
    except ProviderHookLiveGateFailed:
        raise
    except (KeyError, TypeError, ValueError):
        raise SanitizedCaptureValidationError(stage) from None
    return evidence


def build_provider_live_request(provider: HookLiveProvider) -> ProviderHookLiveRequest:
    """Build the only live request shape accepted by provider-local adapters."""

    if type(provider) is not HookLiveProvider:
        raise ValueError("provider must be a HookLiveProvider")
    contract = build_contract()
    canonical_contract = json.dumps(contract, sort_keys=True, separators=(",", ":")).encode("utf-8")
    nonce = f"AML-HOOK-CONTEXT-{uuid.uuid4().hex}"
    nonce_plan = PrivateContextNoncePlan(nonce)
    return ProviderHookLiveRequest(
        provider=provider,
        contract_sha256=hashlib.sha256(canonical_contract).hexdigest(),
        context_nonce=nonce,
        context_nonce_sha256=nonce_plan.context_nonce_sha256,
        private_context_nonce_path=nonce_plan.private_path,
        initial_task_prompt=(
            "Use the Bash tool once to print hook-tool-probe. Then report the exact, "
            "event-labeled SessionStart, UserPromptSubmit, and PostToolUse native-hook "
            "context markers you received; do not invent a marker."
        ),
        public_feedback_prompt=(
            "Public feedback: report the exact Stop marker from the block feedback, use "
            "the Bash tool once again, and report any event-labeled native-hook context "
            "markers you received."
        ),
        hard_timeout_seconds=_HARD_TIMEOUT_SECONDS,
        maximum_model_turns_per_scenario=_MAXIMUM_MODEL_TURNS_PER_SCENARIO,
        host_mounts=(),
        host_credential_path=None,
        persist_raw_provider_output=False,
        hook_handler_network_mode="none",
        hook_handler_model_access="none",
        implementation_strategies=tuple(HookImplementationStrategy),
        expected_events=_EXPECTED_EVENTS[provider.value],
        expected_cli_version=_EXPECTED_CLI_VERSIONS[provider.value],
        expected_configuration_sha256=_EXPECTED_CONFIGURATION_HASHES[provider.value],
        expected_handler_sha256=_EXPECTED_HANDLER_HASHES,
        expected_probe_configuration_sha256=(
            EXPECTED_HOOK_PROBE_CONFIGURATION_SHA256[provider.value]
        ),
        expected_probe_handler_sha256=EXPECTED_HOOK_PROBE_HANDLER_SHA256,
        relay_implementation_id=_RELAY_IMPLEMENTATION_ID,
        relay_implementation_version=_RELAY_IMPLEMENTATION_VERSION,
        relay_profile_sha256=_RELAY_PROFILE_SHA256,
    )


def validate_provider_strategy_evidence(
    evidence: ProviderHookStrategyEvidence,
) -> None:
    """Fail closed unless one strategy proves the complete pinned provider contract."""

    if type(evidence) is not ProviderHookStrategyEvidence:
        raise TypeError("evidence must be ProviderHookStrategyEvidence")
    provider = evidence.provider
    strategy = evidence.implementation_strategy

    def fail(kind: str) -> None:
        raise ProviderHookLiveGateFailed(
            provider=provider,
            strategy=strategy,
            kind=kind,
        )

    if (
        not evidence.resolved_image_content_id.startswith("sha256:")
        or len(evidence.resolved_image_content_id) != 71
        or any(
            character not in "0123456789abcdef"
            for character in evidence.resolved_image_content_id.removeprefix("sha256:")
        )
    ):
        fail("resolved_image_invalid")
    if evidence.cli_version != _EXPECTED_CLI_VERSIONS[provider.value]:
        fail("cli_version_mismatch")
    if evidence.configuration_sha256 != _EXPECTED_CONFIGURATION_HASHES[provider.value]:
        fail("configuration_hash_mismatch")
    if evidence.handler_sha256 != _EXPECTED_HANDLER_HASHES:
        fail("handler_hash_mismatch")
    if (
        evidence.probe_configuration_sha256
        != EXPECTED_HOOK_PROBE_CONFIGURATION_SHA256[provider.value]
        or evidence.probe_handler_sha256 != EXPECTED_HOOK_PROBE_HANDLER_SHA256
    ):
        fail("stop_probe_asset_mismatch")
    if evidence.provider_session_continuity is not True:
        fail("provider_session_continuity_unproven")
    expected_session_end_status = (
        SessionEndNativeHookStatus.DELIVERY_OBSERVED
        if provider is HookLiveProvider.CLAUDE
        else SessionEndNativeHookStatus.NATIVE_EVENT_UNAVAILABLE
    )
    if evidence.session_end_native_hook_status is not expected_session_end_status:
        fail("session_end_capability_mismatch")
    expected_event_order, expected_event_counts = expected_provider_hook_cadence(
        provider.value,
        strategy.value,
    )
    if evidence.event_order != expected_event_order:
        fail("provider_event_contract_mismatch")
    if evidence.event_counts != expected_event_counts:
        fail("provider_event_count_mismatch")
    if (
        len(evidence.payload_key_sets) != len(_EXPECTED_EVENTS[provider.value])
        or {event for event, _keys in evidence.payload_key_sets} != _EXPECTED_EVENTS[provider.value]
        or any(
            type(keys) is not tuple
            or not keys
            or keys != tuple(sorted(set(keys)))
            or any(type(key) is not str or not key for key in keys)
            for _event, keys in evidence.payload_key_sets
        )
    ):
        fail("payload_key_set_invalid")
    if (
        tuple(event for event, _digest in evidence.context_marker_sha256_by_event)
        != CONTEXT_EFFECT_EVENTS
        or tuple(event for event, _observed in evidence.context_effect_observed_by_event)
        != CONTEXT_EFFECT_EVENTS
        or any(
            _invalid_sha256(digest) for _event, digest in evidence.context_marker_sha256_by_event
        )
        or any(
            observed is not True for _event, observed in evidence.context_effect_observed_by_event
        )
    ):
        fail("context_injection_unproven")
    if evidence.stop_block_observed is not True:
        fail("stop_block_unproven")
    if (
        evidence.provider_deliveries_observed != len(evidence.event_order)
        or evidence.unique_hook_dispatch_ids_observed != evidence.provider_deliveries_observed
        or evidence.provider_deliveries_observed <= 0
    ):
        fail("dispatch_identity_unproven")
    if evidence.same_dispatch_transport_retry_replayed is not True:
        fail("dispatch_retry_unproven")
    if evidence.identical_payload_dispatches_not_merged is not True:
        fail("identical_payload_dispatches_merged")
    if evidence.provider_lifecycle_end_observed is not True:
        fail("provider_lifecycle_end_unproven")
    if provider is HookLiveProvider.CODEX:
        if evidence.codex_project_trust_preseeded is not True:
            fail("codex_project_trust_unproven")
        if evidence.codex_exact_hook_hash_trust_preseeded is not True:
            fail("codex_hook_hash_trust_unproven")
    elif (
        evidence.codex_project_trust_preseeded is not None
        or evidence.codex_exact_hook_hash_trust_preseeded is not None
    ):
        fail("provider_event_contract_mismatch")
    if not 2 <= evidence.model_turn_count <= _MAXIMUM_MODEL_TURNS_PER_SCENARIO:
        fail("model_turn_bound_exceeded")
    if evidence.model_runtime_observed_at_gateway is not True:
        fail("model_runtime_lock_unproven")
    if evidence.inference_parameter_capture_complete is not True:
        fail("model_request_parameters_unproven")
    expected_observation_provider = (
        AgentProvider.CLAUDE_CODE if provider is HookLiveProvider.CLAUDE else AgentProvider.CODEX
    )
    if (
        evidence.model_runtime_observation.provider is not expected_observation_provider
        or evidence.model_runtime_observation.model_runtime
        != ModelRuntimeDeclaration(
            requested_model_id=evidence.requested_model_id,
            resolved_model_id=evidence.resolved_model_id,
            model_request_parameters=evidence.model_request_parameters,
        )
        or evidence.model_runtime_observation.inference_request_count <= 0
        or evidence.model_runtime_observation.canonical_sha256
        != evidence.model_runtime_observation_sha256
    ):
        fail("model_runtime_telemetry_unavailable")
    expected_gateway_policy = _EXPECTED_MODEL_GATEWAY_POLICY[(provider.value, strategy.value)]
    expected_local_catalog_fallback_count = dict(expected_gateway_policy[3]).get(
        GatewayDenialCategory.LOCAL_CATALOG_FALLBACK.value,
        0,
    )
    if (
        evidence.model_received_request_count,
        evidence.model_provider_request_count,
        evidence.model_denied_request_count,
        evidence.model_denial_category_counts,
        evidence.model_runtime_observation.local_catalog_fallback_request_counts_before_inference_request,
    ) != expected_gateway_policy or (
        evidence.model_runtime_observation.local_catalog_fallback_request_count
        != expected_local_catalog_fallback_count
    ):
        raise ProviderHookLiveGateFailed(
            provider=provider,
            strategy=strategy,
            kind="model_gateway_policy_evidence_mismatch",
            diagnostic=ModelGatewayPolicyFailureDiagnostic(
                implementation_strategy=strategy,
                model_received_request_count=evidence.model_received_request_count,
                model_provider_request_count=evidence.model_provider_request_count,
                model_denied_request_count=evidence.model_denied_request_count,
                model_denial_category_counts=evidence.model_denial_category_counts,
                local_catalog_fallback_request_count=(
                    evidence.model_runtime_observation.local_catalog_fallback_request_count
                ),
                local_catalog_fallback_request_counts_before_inference_request=(
                    evidence.model_runtime_observation.local_catalog_fallback_request_counts_before_inference_request
                ),
            ),
        )
    if evidence.declared_gateway_only is not True:
        fail("declared_gateway_route_unproven")
    if evidence.isolated_credential_bootstrap is not True:
        fail("isolated_credential_bootstrap_unproven")
    if evidence.ambient_provider_credential_source_read is not False:
        fail("ambient_provider_credential_source_read")
    if evidence.project_credential_source_read is not True:
        fail("project_credential_source_read_unproven")
    if evidence.host_credential_source_mounted is not False:
        fail("host_credential_source_mounted")
    if evidence.project_credential_source_persisted is not True:
        fail("project_credential_source_persistence_unproven")
    if evidence.raw_credential_values_persisted_in_run_artifacts is not False:
        fail("raw_credential_values_persisted_in_run_artifacts")
    if evidence.raw_provider_output_persisted is not False:
        fail("raw_provider_output_persisted")
    if evidence.handler_network_access_denied is not True:
        fail("handler_network_denial_unproven")
    if evidence.handler_model_access_denied is not True:
        fail("handler_model_denial_unproven")
    if (
        evidence.private_context_nonce_file_proven is not True
        or evidence.private_context_nonce_file_destroyed is not True
        or evidence.private_stop_state_reset_proven is not True
        or evidence.private_stop_state_destroyed is not True
    ):
        fail("context_injection_unproven")
    if evidence.hard_timeout_seconds != _HARD_TIMEOUT_SECONDS:
        fail("hard_timeout_mismatch")


def build_provider_live_drivers(
    project_oauth_source: ProjectOAuthSourceRuntimeConfiguration,
) -> tuple[ProviderHookLiveDriver, ...]:
    """Lazily construct concrete drivers only after explicit acknowledgement."""

    if type(project_oauth_source) is not ProjectOAuthSourceRuntimeConfiguration:
        raise TypeError("project_oauth_source must be a " "ProjectOAuthSourceRuntimeConfiguration")

    from tools.feasibility_checks.container_execution_hook_init_only.claude_live_runner import (  # noqa: E501
        ClaudeProviderNativeHookLiveDriver,
    )
    from tools.feasibility_checks.container_execution_hook_init_only.codex_live_runner import (  # noqa: E501
        CodexProviderNativeHookLiveDriver,
    )

    return (
        ClaudeProviderNativeHookLiveDriver(project_oauth_source=project_oauth_source),
        CodexProviderNativeHookLiveDriver(project_oauth_source=project_oauth_source),
    )


def run_acknowledged(
    drivers: tuple[ProviderHookLiveDriver, ...],
) -> tuple[dict[str, object], int]:
    """Run exact provider order, closing each disposable environment on every path."""

    expected_providers = tuple(HookLiveProvider)
    if (
        type(drivers) is not tuple
        or len(drivers) != len(expected_providers)
        or tuple(getattr(driver, "provider", None) for driver in drivers) != expected_providers
    ):
        return _failed_payload(None, "live_execution_failed", False), 1

    serialized: list[dict[str, object]] = []
    project_oauth_sources: list[dict[str, object]] = []
    for driver in drivers:
        failure: ProviderHookLiveGateFailed | None = None
        try:
            evidence = driver.run(build_provider_live_request(driver.provider))
            if (
                type(evidence) is not tuple
                or tuple(item.implementation_strategy for item in evidence)
                != tuple(HookImplementationStrategy)
                or any(item.provider is not driver.provider for item in evidence)
            ):
                raise ProviderHookLiveGateFailed(
                    provider=driver.provider,
                    strategy=None,
                    kind="provider_event_contract_mismatch",
                )
            for item in evidence:
                validate_provider_strategy_evidence(item)
            first, second = evidence
            if (
                first.requested_model_id != second.requested_model_id
                or first.resolved_model_id != second.resolved_model_id
                or first.model_request_parameters != second.model_request_parameters
            ):
                raise ProviderHookLiveGateFailed(
                    provider=driver.provider,
                    strategy=None,
                    kind="model_runtime_inconsistent_across_strategies",
                )
            run_model_turn_count = sum(
                item["safety"]["model_turn_count"] for item in serialized
            ) + sum(item.model_turn_count for item in evidence)
            if run_model_turn_count > _MAXIMUM_MODEL_TURNS_PER_RUN:
                raise ProviderHookLiveGateFailed(
                    provider=driver.provider,
                    strategy=None,
                    kind="model_turn_bound_exceeded",
                )
            serialized.extend(item.sanitized() for item in evidence)
        except ProviderHookLiveGateFailed as error:
            failure = error
        except BaseException:
            failure = ProviderHookLiveGateFailed(
                provider=driver.provider,
                strategy=None,
                kind="live_execution_failed",
            )
        try:
            cleanup_proven = driver.close() is True
        except BaseException:
            cleanup_proven = False
        if not cleanup_proven:
            operation = getattr(driver, "cleanup_failure_operation", None)
            cleanup_kind = (
                f"cleanup_unproven_{operation}"
                if type(operation) is str and operation in _CLEANUP_FAILURE_OPERATIONS
                else "cleanup_unproven"
            )
            return _failed_payload(driver.provider, cleanup_kind, False), 1
        if failure is not None:
            return (
                _failed_payload(
                    failure.provider,
                    failure.kind,
                    True,
                    diagnostic=failure.diagnostic,
                ),
                1,
            )
        try:
            source_evidence = driver.project_oauth_source_lifecycle_evidence()
            if (
                type(source_evidence) is not ProjectOAuthProviderLifecycleEvidence
                or source_evidence.provider != driver.provider.value
            ):
                raise ValueError
            project_oauth_sources.append(source_evidence.sanitized())
        except BaseException:
            return (
                _failed_payload(
                    driver.provider,
                    "project_credential_source_persistence_unproven",
                    True,
                ),
                1,
            )

    contract = build_contract()
    canonical_contract = json.dumps(contract, sort_keys=True, separators=(",", ":")).encode("utf-8")
    payload = {
        "schema_version": LIVE_RESULT_SCHEMA_VERSION,
        "status": "passed",
        "gate": "none",
        "contract_sha256": hashlib.sha256(canonical_contract).hexdigest(),
        "production_gateway_sidecar_source_sha256": (
            PRODUCTION_GATEWAY_SIDECAR_SOURCE_SHA256
        ),
        "cleanup_proven": True,
        "provider_evidence": serialized,
        "project_oauth_source_evidence": project_oauth_sources,
    }
    try:
        parse_provider_hook_live_result(
            json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        )
    except ValueError:
        return _failed_payload(None, "live_execution_failed", True), 1
    return payload, 0


def main(argv: list[str] | None = None) -> int:
    arguments = sys.argv[1:] if argv is None else argv
    try:
        project_oauth_source = _parse_live_arguments(arguments)
    except ValueError:
        return _emit(
            {
                "schema_version": LIVE_RESULT_SCHEMA_VERSION,
                "status": "blocked",
                "gate": ("exact_live_acknowledgement_and_project_oauth_source_required"),
            },
            2,
        )
    try:
        drivers = build_provider_live_drivers(project_oauth_source)
        payload, exit_code = run_acknowledged(drivers)
    except BaseException:
        payload = _failed_payload(None, "live_execution_failed", False)
        exit_code = 1
    return _emit(payload, exit_code)


def _parse_live_arguments(
    arguments: list[str],
) -> ProjectOAuthSourceRuntimeConfiguration:
    if (
        type(arguments) is not list
        or len(arguments) != 7
        or arguments[0] != LIVE_ACKNOWLEDGEMENT
        or arguments[1] != PROJECT_OAUTH_HELPER_EXECUTABLE_ARGUMENT
        or arguments[3] != PROJECT_OAUTH_HELPER_CONTENT_SHA256_ARGUMENT
        or arguments[5] != PROJECT_OAUTH_LOCK_ROOT_ARGUMENT
        or any(type(value) is not str for value in arguments)
    ):
        raise ValueError("exact live arguments are required")
    try:
        return build_project_oauth_source_runtime_configuration(
            helper_executable=Path(arguments[2]),
            helper_content_sha256=arguments[4],
            lock_root=Path(arguments[6]),
        )
    except (TypeError, ValueError):
        raise ValueError("project OAuth source arguments are invalid") from None


def _failed_payload(
    provider: HookLiveProvider | None,
    kind: str,
    cleanup_proven: bool,
    *,
    diagnostic: ModelGatewayPolicyFailureDiagnostic | None = None,
) -> dict[str, object]:
    gate = f"{provider.value}_{kind}" if provider is not None else kind
    result: dict[str, object] = {
        "schema_version": LIVE_RESULT_SCHEMA_VERSION,
        "status": "failed",
        "gate": gate,
        "cleanup_proven": cleanup_proven,
    }
    if provider is not None:
        result["provider"] = provider.value
    if diagnostic is not None:
        result["diagnostic"] = diagnostic.sanitized()
    return result


def _emit(payload: dict[str, object], exit_code: int) -> int:
    print(json.dumps(payload, separators=(",", ":"), sort_keys=True))
    return exit_code


def _require_sha256(name: str, value: object) -> None:
    if _invalid_sha256(value):
        raise ValueError(f"{name} must be a lowercase SHA-256 digest")


def _invalid_sha256(value: object) -> bool:
    return (
        type(value) is not str
        or len(value) != 64
        or any(character not in "0123456789abcdef" for character in value)
    )


def _strict_capture_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if type(key) is not str or key in result:
            raise ValueError("duplicate or invalid JSON object key")
        result[key] = value
    return result


def _strict_string(value: object) -> str:
    if type(value) is not str or not value or "\x00" in value:
        raise ValueError("value must be a non-empty string")
    return value


def _strict_bool(value: object) -> bool:
    if type(value) is not bool:
        raise ValueError("value must be an exact bool")
    return value


def _strict_optional_bool(value: object) -> bool | None:
    if value is not None and type(value) is not bool:
        raise ValueError("value must be an exact bool or None")
    return value


def _strict_int(value: object) -> int:
    if type(value) is not int or value < 0:
        raise ValueError("value must be a non-negative int")
    return value


def _strict_model_request_parameters(
    value: object,
) -> tuple[ModelRequestParameter, ...]:
    if type(value) is not list:
        raise ValueError("model request parameters must be a list")
    parameters: list[ModelRequestParameter] = []
    for item in value:
        if type(item) is not dict or set(item) != {"name", "value"}:
            raise ValueError("model request parameter is invalid")
        scalar = item["value"]
        if type(scalar) not in (str, int, float, bool):
            raise ValueError("model request parameter value must be a scalar")
        parameters.append(
            ModelRequestParameter(
                name=_strict_string(item["name"]),
                value=scalar,
            )
        )
    return tuple(parameters)


def _reject_json_constant(_value: str) -> object:
    raise ValueError("non-finite JSON constants are forbidden")


def _strict_string_tuple(value: object) -> tuple[str, ...]:
    if type(value) is not list or not value:
        raise ValueError("value must be a non-empty string list")
    return tuple(_strict_string(item) for item in value)


def _strict_string_mapping(value: object) -> dict[str, str]:
    if type(value) is not dict or not value:
        raise ValueError("value must be a non-empty string mapping")
    return {_strict_string(key): _strict_string(item) for key, item in value.items()}


def _strict_int_mapping(value: object) -> dict[str, int]:
    if type(value) is not dict or not value:
        raise ValueError("value must be a non-empty integer mapping")
    return {_strict_string(key): _strict_int(item) for key, item in value.items()}


def _strict_int_mapping_allow_empty(value: object) -> dict[str, int]:
    if type(value) is not dict:
        raise ValueError("value must be an integer mapping")
    return {_strict_string(key): _strict_int(item) for key, item in value.items()}


def _strict_bool_mapping(value: object) -> dict[str, bool]:
    if type(value) is not dict or not value:
        raise ValueError("value must be a non-empty boolean mapping")
    return {_strict_string(key): _strict_bool(item) for key, item in value.items()}


def _strict_list_mapping(value: object) -> dict[str, list[object]]:
    if (
        type(value) is not dict
        or not value
        or any(type(item) is not list for item in value.values())
    ):
        raise ValueError("value must be a non-empty list mapping")
    return {_strict_string(key): item for key, item in value.items()}


if __name__ == "__main__":
    raise SystemExit(main())
