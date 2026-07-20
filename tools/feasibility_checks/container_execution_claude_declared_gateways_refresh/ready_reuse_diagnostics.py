"""Pinned, failure-only diagnostics for Claude READY materialization."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import cast

from agent_memory_lab.implementations.authentication.project_oauth_initial_materialization import (
    ProjectOAuthInitialMaterializationPhase,
)

from .credential_store import (
    PRODUCTION_CLAUDE_CREDENTIAL_STORE,
    ClaudeCredentialStoreAction,
)

CLAUDE_READY_REUSE_MATERIALIZATION_DIAGNOSTIC_CONTRACT_ID = (
    "claude-ready-reuse-materialization-diagnostic-v1"
)
_CREDENTIAL_FIELDS = (
    "credential_state_probe_completed",
    "credential_file_exists",
    "credential_root_closed",
    "credential_metadata_valid",
    "credential_required_fields_present",
    "credential_scope_nonempty",
    "credential_scope_contains_user_inference",
)


def claude_ready_reuse_materialization_diagnostic_content_sha256() -> str:
    """Hash the exact closed vocabulary, probe program, and retention rules."""

    command = PRODUCTION_CLAUDE_CREDENTIAL_STORE.command(
        ClaudeCredentialStoreAction.MATERIALIZATION_DIAGNOSTIC
    )
    program = command.arguments[2]
    payload = {
        "contract_id": CLAUDE_READY_REUSE_MATERIALIZATION_DIAGNOSTIC_CONTRACT_ID,
        "claude_transport_exception_classification": {
            "credential_scan": "all",
            "provider_process_quiescence": "all",
            "provider_refresh_process": "all",
            "store_prepare": "all",
        },
        "credential_fields": _CREDENTIAL_FIELDS,
        "credential_path": "/credential-store/.claude/.credentials.json",
        "credential_probe_program_sha256": hashlib.sha256(program.encode("utf-8")).hexdigest(),
        "gateway_counters": (
            "platform_claude_connect_count",
            "api_anthropic_denied_count",
            "other_denied_count",
        ),
        "gateway_abort_outer_precedence": True,
        "gateway_abort_transitions": (
            "BOOTSTRAP",
            "BOOTSTRAP_REVOKING",
            "NONE",
        ),
        "gateway_route_widening": False,
        "nested_attachment_outer_phase": "initial_generation",
        "nested_attachment_requires_gateway_abort_success": True,
        "nested_phases": tuple(phase.value for phase in ProjectOAuthInitialMaterializationPhase),
        "nested_suppressed_on_phase_or_probe_failure": True,
        "nested_suppressed_on_gateway_abort_failure": True,
        "nested_suppressed_on_provider_process_quiescence_failure": True,
        "outer_phases": (
            "gateway_open",
            "initial_generation",
            "gateway_close",
            "gateway_abort",
        ),
        "probe_after_gateway_abort": True,
        "probe_after_provider_process_quiescence": True,
        "probe_before_environment_cleanup": True,
        "probe_failure_does_not_mask_primary_failure": True,
        "raw_exception_retained": False,
        "raw_provider_output_retained": False,
        "scope_content_retained": False,
        "token_content_retained": False,
    }
    return hashlib.sha256(
        json.dumps(
            payload,
            allow_nan=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
    ).hexdigest()


CLAUDE_READY_REUSE_MATERIALIZATION_DIAGNOSTIC_CONTENT_SHA256 = (
    claude_ready_reuse_materialization_diagnostic_content_sha256()
)


@dataclass(frozen=True)
class ClaudeReadyReuseMaterializationRuntimeObservation:
    """Sanitized container and gateway observations collected after abort."""

    platform_claude_connect_count: int
    api_anthropic_denied_count: int
    other_denied_count: int
    credential_state_probe_completed: bool
    credential_file_exists: bool
    credential_root_closed: bool
    credential_metadata_valid: bool
    credential_required_fields_present: bool
    credential_scope_nonempty: bool
    credential_scope_contains_user_inference: bool

    def __post_init__(self) -> None:
        for name in (
            "platform_claude_connect_count",
            "api_anthropic_denied_count",
            "other_denied_count",
        ):
            value = getattr(self, name)
            if type(value) is not int or not 0 <= value <= 2**31 - 1:
                raise ValueError("materialization gateway counts must be bounded integers")
        if any(type(getattr(self, name)) is not bool for name in _CREDENTIAL_FIELDS):
            raise TypeError("materialization credential observations must be booleans")
        if not self.credential_state_probe_completed and any(
            getattr(self, name) for name in _CREDENTIAL_FIELDS[1:]
        ):
            raise ValueError("unobserved credential state cannot be reported as proven")
        if self.credential_scope_contains_user_inference and not (
            self.credential_required_fields_present and self.credential_scope_nonempty
        ):
            raise ValueError("inference scope requires present nonempty scopes")


@dataclass(frozen=True)
class ClaudeReadyReuseMaterializationDiagnostic:
    """One pinned nested diagnostic attached only to initial-generation failure."""

    phase: ProjectOAuthInitialMaterializationPhase
    observation: ClaudeReadyReuseMaterializationRuntimeObservation
    contract_id: str = CLAUDE_READY_REUSE_MATERIALIZATION_DIAGNOSTIC_CONTRACT_ID
    content_sha256: str = CLAUDE_READY_REUSE_MATERIALIZATION_DIAGNOSTIC_CONTENT_SHA256

    def __post_init__(self) -> None:
        if type(self.phase) is not ProjectOAuthInitialMaterializationPhase:
            raise TypeError("phase must use the fixed project OAuth enum")
        if type(self.observation) is not ClaudeReadyReuseMaterializationRuntimeObservation:
            raise TypeError("observation must use the fixed Claude diagnostic model")
        if self.observation.credential_state_probe_completed is not True:
            raise ValueError("nested diagnostic requires a completed credential probe")
        if (
            self.contract_id != CLAUDE_READY_REUSE_MATERIALIZATION_DIAGNOSTIC_CONTRACT_ID
            or self.content_sha256 != CLAUDE_READY_REUSE_MATERIALIZATION_DIAGNOSTIC_CONTENT_SHA256
        ):
            raise ValueError("Claude materialization diagnostic contract changed")


def parse_claude_materialization_runtime_observation(
    *,
    platform_claude_connect_count: int,
    api_anthropic_denied_count: int,
    other_denied_count: int,
    credential_payload: dict[str, object],
) -> ClaudeReadyReuseMaterializationRuntimeObservation:
    """Parse only the exact fixed credential boolean object."""

    if not isinstance(credential_payload, dict) or set(credential_payload) != set(
        _CREDENTIAL_FIELDS
    ):
        raise ValueError("Claude materialization credential diagnostic is invalid")
    return ClaudeReadyReuseMaterializationRuntimeObservation(
        platform_claude_connect_count=platform_claude_connect_count,
        api_anthropic_denied_count=api_anthropic_denied_count,
        other_denied_count=other_denied_count,
        credential_state_probe_completed=cast(
            bool, credential_payload["credential_state_probe_completed"]
        ),
        credential_file_exists=cast(bool, credential_payload["credential_file_exists"]),
        credential_root_closed=cast(bool, credential_payload["credential_root_closed"]),
        credential_metadata_valid=cast(bool, credential_payload["credential_metadata_valid"]),
        credential_required_fields_present=cast(
            bool, credential_payload["credential_required_fields_present"]
        ),
        credential_scope_nonempty=cast(bool, credential_payload["credential_scope_nonempty"]),
        credential_scope_contains_user_inference=cast(
            bool,
            credential_payload["credential_scope_contains_user_inference"],
        ),
    )
