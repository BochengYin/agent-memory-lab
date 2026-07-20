"""Canonical retained envelope for Codex v3 READY-only evidence."""

from __future__ import annotations

from dataclasses import dataclass

from agent_memory_lab.authentication import AgentProvider
from agent_memory_lab.cli.oauth_feasibility_binding import (
    OAUTH_FEASIBILITY_LIVE_SCHEMA_VERSION_BY_PROVIDER,
    OAuthFeasibilityRuntimeBinding,
    parse_oauth_feasibility_live_envelope,
    serialize_oauth_feasibility_live_envelope,
)
from agent_memory_lab.execution.oauth_feasibility_live_evidence.codex_ready_reuse import (
    CodexReadyReuseEvidence,
    codex_ready_reuse_evidence_payload,
    parse_codex_ready_reuse_evidence_payload,
    require_passing_codex_ready_reuse_evidence,
)

CODEX_READY_REUSE_LIVE_RESULT_SCHEMA_VERSION = OAUTH_FEASIBILITY_LIVE_SCHEMA_VERSION_BY_PROVIDER[
    AgentProvider.CODEX
]
_MAXIMUM_LIVE_RESULT_BYTES = 1024 * 1024


@dataclass(frozen=True)
class CodexReadyReuseLiveResult:
    """Validated v3 evidence and its exact runtime/source preimage."""

    evidence: CodexReadyReuseEvidence
    runtime_binding: OAuthFeasibilityRuntimeBinding

    def __post_init__(self) -> None:
        try:
            require_passing_codex_ready_reuse_evidence(self.evidence)
            binding = self.runtime_binding
            lifecycle = self.evidence.project_oauth_lifecycle
            if (
                type(binding) is not OAuthFeasibilityRuntimeBinding
                or binding.provider is not AgentProvider.CODEX
                or binding.agent_image_content_id != self.evidence.production_agent_image_content_id
                or lifecycle.source_runtime_profile_contract_id
                != binding.project_oauth_source.profile.contract_id
                or lifecycle.source_runtime_profile_content_sha256
                != binding.project_oauth_source.profile.content_sha256
                or lifecycle.materialization_profile_contract_id
                != binding.credential_materialization_profile.contract_id
                or lifecycle.materialization_profile_content_sha256
                != binding.credential_materialization_profile.content_sha256
            ):
                raise ValueError
        except (AttributeError, TypeError, ValueError):
            raise ValueError("Codex READY reuse live result is invalid") from None


def serialize_codex_ready_reuse_live_result(
    evidence: CodexReadyReuseEvidence,
    *,
    runtime_binding: OAuthFeasibilityRuntimeBinding,
) -> bytes:
    """Serialize the current Codex v3 allowlist as canonical JSON."""

    try:
        result = CodexReadyReuseLiveResult(
            evidence=evidence,
            runtime_binding=runtime_binding,
        )
        return serialize_oauth_feasibility_live_envelope(
            codex_ready_reuse_evidence_payload(result.evidence),
            result.runtime_binding,
            expected_provider=AgentProvider.CODEX,
        )
    except (AttributeError, TypeError, ValueError):
        raise ValueError("Codex READY reuse live result is invalid") from None


def parse_codex_ready_reuse_live_result(
    serialized: bytes,
) -> CodexReadyReuseLiveResult:
    """Rebuild the v3 envelope, typed evidence and source cross-check."""

    try:
        if (
            type(serialized) is not bytes
            or not serialized
            or len(serialized) > _MAXIMUM_LIVE_RESULT_BYTES
        ):
            raise ValueError
        envelope = parse_oauth_feasibility_live_envelope(
            serialized,
            expected_provider=AgentProvider.CODEX,
        )
        return CodexReadyReuseLiveResult(
            evidence=parse_codex_ready_reuse_evidence_payload(envelope.evidence),
            runtime_binding=envelope.runtime_binding,
        )
    except (AttributeError, OverflowError, TypeError, ValueError):
        raise ValueError("Codex READY reuse live result is invalid") from None
