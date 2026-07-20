"""Canonical retained envelope for Claude v5 READY-only evidence."""

from __future__ import annotations

from dataclasses import dataclass

from agent_memory_lab.authentication import AgentProvider
from agent_memory_lab.cli.oauth_feasibility_binding import (
    OAUTH_FEASIBILITY_LIVE_SCHEMA_VERSION_BY_PROVIDER,
    OAuthFeasibilityRuntimeBinding,
    parse_oauth_feasibility_live_envelope,
    serialize_oauth_feasibility_live_envelope,
)
from agent_memory_lab.execution.oauth_feasibility_live_evidence.claude_ready_reuse import (
    ClaudeReadyReuseEvidence,
    claude_ready_reuse_evidence_payload,
    parse_claude_ready_reuse_evidence_payload,
    require_passing_claude_ready_reuse_evidence,
)

CLAUDE_READY_REUSE_LIVE_RESULT_SCHEMA_VERSION = OAUTH_FEASIBILITY_LIVE_SCHEMA_VERSION_BY_PROVIDER[
    AgentProvider.CLAUDE_CODE
]
_MAXIMUM_LIVE_RESULT_BYTES = 512 * 1024


@dataclass(frozen=True)
class ClaudeReadyReuseLiveResult:
    """Validated v5 evidence and the full runtime/source preimage."""

    evidence: ClaudeReadyReuseEvidence
    runtime_binding: OAuthFeasibilityRuntimeBinding

    def __post_init__(self) -> None:
        try:
            require_passing_claude_ready_reuse_evidence(self.evidence)
            binding = self.runtime_binding
            lifecycle = self.evidence.project_oauth_lifecycle
            if (
                type(binding) is not OAuthFeasibilityRuntimeBinding
                or binding.provider is not AgentProvider.CLAUDE_CODE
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
            raise ValueError("Claude READY reuse live result is invalid") from None


def serialize_claude_ready_reuse_live_result(
    evidence: ClaudeReadyReuseEvidence,
    *,
    runtime_binding: OAuthFeasibilityRuntimeBinding,
) -> bytes:
    """Serialize the current Claude v5 allowlist as canonical JSON."""

    try:
        result = ClaudeReadyReuseLiveResult(
            evidence=evidence,
            runtime_binding=runtime_binding,
        )
        return serialize_oauth_feasibility_live_envelope(
            claude_ready_reuse_evidence_payload(result.evidence),
            result.runtime_binding,
            expected_provider=AgentProvider.CLAUDE_CODE,
        )
    except (AttributeError, TypeError, ValueError):
        raise ValueError("Claude READY reuse live result is invalid") from None


def parse_claude_ready_reuse_live_result(
    serialized: bytes,
) -> ClaudeReadyReuseLiveResult:
    """Rebuild the v5 envelope, typed evidence and source cross-check."""

    try:
        if (
            type(serialized) is not bytes
            or not serialized
            or len(serialized) > _MAXIMUM_LIVE_RESULT_BYTES
        ):
            raise ValueError
        envelope = parse_oauth_feasibility_live_envelope(
            serialized,
            expected_provider=AgentProvider.CLAUDE_CODE,
        )
        return ClaudeReadyReuseLiveResult(
            evidence=parse_claude_ready_reuse_evidence_payload(envelope.evidence),
            runtime_binding=envelope.runtime_binding,
        )
    except (AttributeError, OverflowError, TypeError, ValueError):
        raise ValueError("Claude READY reuse live result is invalid") from None
