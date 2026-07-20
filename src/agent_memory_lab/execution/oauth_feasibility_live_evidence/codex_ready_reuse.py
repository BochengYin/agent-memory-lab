"""Typed secret-free Codex evidence for pre-enrolled project OAuth reuse."""

from __future__ import annotations

from dataclasses import dataclass, fields

from agent_memory_lab.authentication import AgentProvider

from .codex import (
    AtomicGatewayAttemptEvidence,
    AtomicGatewayAttemptPairEvidence,
    AttemptAgentPhaseClockEvidence,
    AttemptCloseEvidence,
    CodexDeclaredGatewaysEvidence,
    CodexEnvironmentCloseClockEvidence,
    ControlledDnsProbeEvidence,
    codex_declared_gateway_evidence_payload,
    parse_codex_declared_gateway_evidence_payload,
    require_passing_codex_ready_reuse_core_evidence,
)
from .project_source import (
    ProjectOAuthLifecycleEvidence,
    parse_project_oauth_lifecycle_evidence,
    project_oauth_lifecycle_evidence_payload,
)

CODEX_READY_REUSE_CODING_TASK_ID = "oauth-codex-refresh-feasibility"
CODEX_READY_REUSE_GATEWAY_IDENTITY_ID = "oauth-codex-refresh-gateway"
CODEX_READY_REUSE_ATTEMPT_IDS = (
    "oauth-codex-refresh-attempt-1",
    "oauth-codex-refresh-attempt-2",
)
CODEX_PRODUCTION_AGENT_IMAGE_CONTENT_ID = (
    "sha256:a05d78d918297768482e968ab7cb8d729c28f14d69fe2d141a9f3d56c87c15f9"
)
_READY_REUSE_ONLY_FIELDS = {
    "production_agent_image_content_id",
    "raw_tools_masked",
    "public_aiwiki_client_without_mediator_denied",
    "user_interaction_capability_present",
    "project_oauth_lifecycle",
}


@dataclass(frozen=True)
class CodexReadyReuseEvidence:
    """Current Codex v3 evidence produced without device authorization or UI."""

    check: str
    status: str
    docker_client_sha256: str
    production_agent_image_content_id: str
    raw_tools_masked: bool
    public_aiwiki_client_without_mediator_denied: bool
    user_interaction_capability_present: bool
    project_oauth_lifecycle: ProjectOAuthLifecycleEvidence
    attempts_completed: int
    logical_session_stable: bool
    provider_thread_resumed: bool
    forced_refresh_requested: bool
    refresh_observed: bool
    credential_store_changed_by_harness_before_attempt_two: bool
    credential_store_changed_by_provider_during_attempt_two: bool
    forced_expiry_marker_observed: bool
    forced_expiry_marker_cleared_by_provider: bool
    credential_change_confined_to_tmpfs_store: bool
    host_credential_source_absent: bool
    direct_model_route_denied: bool
    direct_auth_route_denied: bool
    general_network_denied: bool
    dns_external_resolution_denied: bool
    controlled_dns_evidence: ControlledDnsProbeEvidence
    undeclared_device_writes_denied: bool
    secret_output_inspection_completed: bool
    secret_exposure_detected: bool
    atomic_gateway_attempt_pairs: tuple[
        AtomicGatewayAttemptPairEvidence,
        ...,
    ]
    model_gateway_attempts: tuple[AtomicGatewayAttemptEvidence, ...]
    oauth_gateway_attempts: tuple[AtomicGatewayAttemptEvidence, ...]
    model_wrong_path_denied_for_attempts: tuple[bool, bool]
    model_wrong_method_denied_for_attempts: tuple[bool, bool]
    oauth_wrong_authority_denied_for_attempts: tuple[bool, bool]
    container_removed: bool
    gateways_removed: bool
    usage_source_removed: bool
    networks_removed: bool
    agent_process_active_counts_at_seal: tuple[int, int]
    agent_deadline_seconds: int
    close_deadline_seconds: int
    environment_close_timeout_seconds: int
    attempt_agent_phase_clock_evidence: tuple[
        AttemptAgentPhaseClockEvidence,
        ...,
    ]
    attempt_close_evidence: tuple[AttemptCloseEvidence, ...]
    environment_close_clock_evidence: CodexEnvironmentCloseClockEvidence

    def __post_init__(self) -> None:
        require_passing_codex_ready_reuse_evidence(self)


CODEX_READY_REUSE_EVIDENCE_FIELDS = tuple(field.name for field in fields(CodexReadyReuseEvidence))


def require_passing_codex_ready_reuse_evidence(
    evidence: CodexReadyReuseEvidence,
) -> CodexReadyReuseEvidence:
    """Require exact source ownership in addition to the shared refresh proof."""

    try:
        require_passing_codex_ready_reuse_core_evidence(
            evidence,
            expected_type=CodexReadyReuseEvidence,
        )
        lifecycle = evidence.project_oauth_lifecycle
        if (
            evidence.production_agent_image_content_id != CODEX_PRODUCTION_AGENT_IMAGE_CONTENT_ID
            or evidence.raw_tools_masked is not True
            or evidence.public_aiwiki_client_without_mediator_denied is not True
            or evidence.user_interaction_capability_present is not False
            or type(lifecycle) is not ProjectOAuthLifecycleEvidence
            or lifecycle.provider is not AgentProvider.CODEX
            or lifecycle.coding_task_id != CODEX_READY_REUSE_CODING_TASK_ID
            or lifecycle.gateway_identity_id != CODEX_READY_REUSE_GATEWAY_IDENTITY_ID
            or tuple(item.attempt_id for item in lifecycle.attempt_writebacks)
            != CODEX_READY_REUSE_ATTEMPT_IDS
        ):
            raise ValueError
        return evidence
    except (AttributeError, IndexError, TypeError, ValueError):
        raise ValueError("Codex READY reuse evidence is invalid") from None


def codex_ready_reuse_evidence_payload(
    evidence: CodexReadyReuseEvidence,
) -> dict[str, object]:
    """Return the exact current v3 payload with no interactive-login field."""

    require_passing_codex_ready_reuse_evidence(evidence)
    payload = codex_declared_gateway_evidence_payload(_legacy_shared_evidence(evidence))
    del payload["device_bootstrap_output_inspection_completed"]
    payload.update(
        {
            "production_agent_image_content_id": (evidence.production_agent_image_content_id),
            "raw_tools_masked": evidence.raw_tools_masked,
            "public_aiwiki_client_without_mediator_denied": (
                evidence.public_aiwiki_client_without_mediator_denied
            ),
            "user_interaction_capability_present": (evidence.user_interaction_capability_present),
            "project_oauth_lifecycle": (
                project_oauth_lifecycle_evidence_payload(evidence.project_oauth_lifecycle)
            ),
        }
    )
    if set(payload) != set(CODEX_READY_REUSE_EVIDENCE_FIELDS):
        raise ValueError("Codex READY reuse evidence schema is invalid")
    return payload


def parse_codex_ready_reuse_evidence_payload(
    value: object,
) -> CodexReadyReuseEvidence:
    """Strictly rebuild the current v3 payload and every nested receipt."""

    try:
        if type(value) is not dict or set(value) != set(CODEX_READY_REUSE_EVIDENCE_FIELDS):
            raise ValueError
        lifecycle = parse_project_oauth_lifecycle_evidence(value["project_oauth_lifecycle"])
        shared = {key: item for key, item in value.items() if key not in _READY_REUSE_ONLY_FIELDS}
        # The historical codec has one extra interactive-only boolean. It is
        # supplied only to reuse its parser for the unchanged shared fields and
        # is never part of the v3 READY-only payload or evidence object.
        shared["device_bootstrap_output_inspection_completed"] = True
        legacy = parse_codex_declared_gateway_evidence_payload(shared)
        return _from_legacy_shared_evidence(
            legacy,
            production_agent_image_content_id=_string(value["production_agent_image_content_id"]),
            raw_tools_masked=_boolean(value["raw_tools_masked"]),
            public_aiwiki_client_without_mediator_denied=_boolean(
                value["public_aiwiki_client_without_mediator_denied"]
            ),
            user_interaction_capability_present=_boolean(
                value["user_interaction_capability_present"]
            ),
            project_oauth_lifecycle=lifecycle,
        )
    except (AttributeError, KeyError, TypeError, ValueError):
        raise ValueError("Codex READY reuse evidence is invalid") from None


def _legacy_shared_evidence(
    evidence: CodexReadyReuseEvidence,
) -> CodexDeclaredGatewaysEvidence:
    values = {
        field.name: getattr(evidence, field.name)
        for field in fields(CodexDeclaredGatewaysEvidence)
        if field.name != "device_bootstrap_output_inspection_completed"
    }
    values["device_bootstrap_output_inspection_completed"] = True
    return CodexDeclaredGatewaysEvidence(**values)


def _from_legacy_shared_evidence(
    evidence: CodexDeclaredGatewaysEvidence,
    *,
    production_agent_image_content_id: str,
    raw_tools_masked: bool,
    public_aiwiki_client_without_mediator_denied: bool,
    user_interaction_capability_present: bool,
    project_oauth_lifecycle: ProjectOAuthLifecycleEvidence,
) -> CodexReadyReuseEvidence:
    values = {
        field.name: getattr(evidence, field.name)
        for field in fields(CodexDeclaredGatewaysEvidence)
        if field.name != "device_bootstrap_output_inspection_completed"
    }
    return CodexReadyReuseEvidence(
        **values,
        production_agent_image_content_id=(production_agent_image_content_id),
        raw_tools_masked=raw_tools_masked,
        public_aiwiki_client_without_mediator_denied=(public_aiwiki_client_without_mediator_denied),
        user_interaction_capability_present=(user_interaction_capability_present),
        project_oauth_lifecycle=project_oauth_lifecycle,
    )


def _string(value: object) -> str:
    if type(value) is not str:
        raise ValueError
    return value


def _boolean(value: object) -> bool:
    if type(value) is not bool:
        raise ValueError
    return value
