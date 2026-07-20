"""Canonical envelope adapter for the production-owned Codex evidence."""

from __future__ import annotations

import json
from dataclasses import dataclass, fields

from agent_memory_lab.authentication import AgentProvider
from agent_memory_lab.cli.oauth_feasibility_binding import (
    OAuthFeasibilityRuntimeBinding,
)
from agent_memory_lab.execution.oauth_feasibility_live_evidence import (
    AtomicGatewayAttemptEvidence,
    AtomicGatewayAttemptPairEvidence,
    AttemptAgentPhaseClockEvidence,
    AttemptCloseEvidence,
    CodexDeclaredGatewaysEvidence,
    CodexEnvironmentCloseClockEvidence,
    ControlledDnsProbeEvidence,
    codex_declared_gateway_evidence_payload,
    parse_codex_declared_gateway_evidence_payload,
    require_passing_codex_declared_gateway_evidence,
)
from agent_memory_lab.execution.oauth_feasibility_live_evidence.codex import (
    CODEX_DECLARED_GATEWAY_LIVE_EVIDENCE_FIELDS as CODEX_DECLARED_GATEWAY_LIVE_EVIDENCE_FIELDS,
)
from agent_memory_lab.execution.oauth_feasibility_live_evidence.historical import (
    HISTORICAL_OAUTH_FEASIBILITY_LIVE_SCHEMA_VERSION_BY_PROVIDER,
    parse_historical_oauth_feasibility_live_envelope,
    serialize_historical_oauth_feasibility_live_envelope,
)

_MAXIMUM_LIVE_RESULT_BYTES = 1024 * 1024
CODEX_DECLARED_GATEWAY_LIVE_RESULT_SCHEMA_VERSION = (
    HISTORICAL_OAUTH_FEASIBILITY_LIVE_SCHEMA_VERSION_BY_PROVIDER[AgentProvider.CODEX]
)

# Compatibility introspection for the feasibility contract tests.  Parsing and
# validation live exclusively in the production module imported above.
_SERIALIZABLE_TYPES = (
    CodexDeclaredGatewaysEvidence,
    ControlledDnsProbeEvidence,
    AtomicGatewayAttemptEvidence,
    AtomicGatewayAttemptPairEvidence,
    AttemptAgentPhaseClockEvidence,
    AttemptCloseEvidence,
    CodexEnvironmentCloseClockEvidence,
)
_SERIALIZABLE_FIELDS: dict[type[object], tuple[str, ...]] = {
    value_type: tuple(field.name for field in fields(value_type))
    for value_type in _SERIALIZABLE_TYPES
}


@dataclass(frozen=True)
class CodexDeclaredGatewayLiveResult:
    """Validated Codex evidence and the exact runtime that exercised it."""

    evidence: CodexDeclaredGatewaysEvidence
    runtime_binding: OAuthFeasibilityRuntimeBinding

    def __post_init__(self) -> None:
        require_passing_codex_declared_gateway_evidence(self.evidence)
        if type(self.runtime_binding) is not OAuthFeasibilityRuntimeBinding:
            raise TypeError("runtime_binding must be an OAuthFeasibilityRuntimeBinding")
        if self.runtime_binding.provider is not AgentProvider.CODEX:
            raise ValueError("runtime_binding must describe the Codex provider")


def serialize_codex_declared_gateway_live_result(
    evidence: CodexDeclaredGatewaysEvidence,
    *,
    runtime_binding: OAuthFeasibilityRuntimeBinding,
) -> bytes:
    """Serialize the production allowlist as one canonical JSON line."""

    return serialize_historical_oauth_feasibility_live_envelope(
        codex_declared_gateway_evidence_payload(evidence),
        runtime_binding,
        expected_provider=AgentProvider.CODEX,
    )


def parse_codex_declared_gateway_live_result(
    serialized: bytes,
) -> CodexDeclaredGatewayLiveResult:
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
            expected_provider=AgentProvider.CODEX,
        )
        return CodexDeclaredGatewayLiveResult(
            evidence=parse_codex_declared_gateway_evidence_payload(envelope.evidence),
            runtime_binding=envelope.runtime_binding,
        )
    except (TypeError, ValueError, OverflowError):
        raise ValueError("Codex declared gateway live result is invalid") from None


def _json_value(value: object) -> object:
    """Compatibility helper backed by the production serializer contract."""

    if type(value) is CodexDeclaredGatewaysEvidence:
        return codex_declared_gateway_evidence_payload(value)
    raise ValueError("Codex live evidence contains an unapproved field")


def _canonical_json(value: object) -> bytes:
    return json.dumps(
        value,
        allow_nan=False,
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
