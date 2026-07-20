"""Canonical envelope adapter for the production-owned Claude evidence."""

from __future__ import annotations

from dataclasses import dataclass

from agent_memory_lab.authentication import AgentProvider
from agent_memory_lab.cli.oauth_feasibility_binding import (
    OAuthFeasibilityRuntimeBinding,
)
from agent_memory_lab.execution.oauth_feasibility_live_evidence import (
    ClaudeOAuthRefreshEvidence,
    claude_oauth_refresh_evidence_payload,
    parse_claude_oauth_refresh_evidence_payload,
    require_passing_claude_oauth_refresh_evidence,
)
from agent_memory_lab.execution.oauth_feasibility_live_evidence.historical import (
    HISTORICAL_OAUTH_FEASIBILITY_LIVE_SCHEMA_VERSION_BY_PROVIDER,
    parse_historical_oauth_feasibility_live_envelope,
    serialize_historical_oauth_feasibility_live_envelope,
)

CLAUDE_OAUTH_REFRESH_LIVE_RESULT_SCHEMA_VERSION = (
    HISTORICAL_OAUTH_FEASIBILITY_LIVE_SCHEMA_VERSION_BY_PROVIDER[AgentProvider.CLAUDE_CODE]
)
_MAXIMUM_LIVE_RESULT_BYTES = 512 * 1024


@dataclass(frozen=True)
class ClaudeOAuthRefreshLiveResult:
    """Validated Claude evidence and the exact runtime that exercised it."""

    evidence: ClaudeOAuthRefreshEvidence
    runtime_binding: OAuthFeasibilityRuntimeBinding

    def __post_init__(self) -> None:
        require_passing_claude_oauth_refresh_evidence(self.evidence)
        if type(self.runtime_binding) is not OAuthFeasibilityRuntimeBinding:
            raise TypeError("runtime_binding must be an OAuthFeasibilityRuntimeBinding")
        if self.runtime_binding.provider is not AgentProvider.CLAUDE_CODE:
            raise ValueError("runtime_binding must describe the Claude Code provider")


def serialize_claude_oauth_refresh_live_result(
    evidence: ClaudeOAuthRefreshEvidence,
    *,
    runtime_binding: OAuthFeasibilityRuntimeBinding,
) -> bytes:
    """Serialize the production allowlist as one canonical JSON line."""

    return serialize_historical_oauth_feasibility_live_envelope(
        claude_oauth_refresh_evidence_payload(evidence),
        runtime_binding,
        expected_provider=AgentProvider.CLAUDE_CODE,
    )


def parse_claude_oauth_refresh_live_result(
    serialized: bytes,
) -> ClaudeOAuthRefreshLiveResult:
    """Rebuild envelope integrity and complete provider semantics."""

    try:
        if (
            type(serialized) is not bytes
            or not serialized
            or len(serialized) > _MAXIMUM_LIVE_RESULT_BYTES
        ):
            raise ValueError
        envelope = parse_historical_oauth_feasibility_live_envelope(
            serialized,
            expected_provider=AgentProvider.CLAUDE_CODE,
        )
        return ClaudeOAuthRefreshLiveResult(
            evidence=parse_claude_oauth_refresh_evidence_payload(envelope.evidence),
            runtime_binding=envelope.runtime_binding,
        )
    except (TypeError, ValueError, OverflowError):
        raise ValueError("Claude OAuth refresh live result is invalid") from None
