"""Explicit codec for retained pre-D51 OAuth evidence.

The current v5/v3 envelope codec deliberately has no compatibility mode.
Historical v4/v2 evidence uses this separate seam so an old evidence object
cannot acquire a current schema label through a shared serializer.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType

from agent_memory_lab.authentication import AgentProvider
from agent_memory_lab.cli.oauth_feasibility_binding import (
    OAuthFeasibilityRuntimeBinding,
    oauth_feasibility_runtime_binding_payload,
    parse_oauth_feasibility_runtime_binding_payload,
)

HISTORICAL_OAUTH_FEASIBILITY_LIVE_SCHEMA_VERSION_BY_PROVIDER: Mapping[AgentProvider, str] = (
    MappingProxyType(
        {
            AgentProvider.CLAUDE_CODE: "agent-memory-lab.claude-oauth-refresh-live/v4",
            AgentProvider.CODEX: ("agent-memory-lab.codex-declared-gateways-refresh-live/v2"),
        }
    )
)
_HISTORICAL_CHECK_BY_PROVIDER: Mapping[AgentProvider, str] = MappingProxyType(
    {
        AgentProvider.CLAUDE_CODE: ("container_execution_claude_declared_gateways_refresh"),
        AgentProvider.CODEX: ("container_execution_codex_declared_gateways_refresh"),
    }
)
_ENVELOPE_FIELDS = {
    "schema_version",
    "check",
    "status",
    "evidence",
    "runtime_binding",
    "canonical_evidence_sha256",
}
_MAXIMUM_ENVELOPE_BYTES = 2 * 1024 * 1024


@dataclass(frozen=True)
class HistoricalOAuthFeasibilityLiveEnvelope:
    """One validated v4/v2 envelope that is ineligible as current evidence."""

    schema_version: str
    check: str
    status: str
    evidence: dict[str, object]
    runtime_binding: OAuthFeasibilityRuntimeBinding
    canonical_evidence_sha256: str

    def __post_init__(self) -> None:
        binding = self.runtime_binding
        if type(binding) is not OAuthFeasibilityRuntimeBinding:
            raise ValueError("historical runtime_binding has an unexpected type")
        provider = binding.provider
        if (
            self.schema_version
            != HISTORICAL_OAUTH_FEASIBILITY_LIVE_SCHEMA_VERSION_BY_PROVIDER[provider]
        ):
            raise ValueError("historical schema_version does not match the provider")
        if self.check != _HISTORICAL_CHECK_BY_PROVIDER[provider]:
            raise ValueError("historical check does not match the provider")
        if type(self.status) is not str or self.status != "passed":
            raise ValueError("historical live status must be passed")
        if type(self.evidence) is not dict:
            raise ValueError("historical evidence must be a JSON object")
        _canonical_json(self.evidence)
        if self.canonical_evidence_sha256 != _evidence_commitment(
            self.evidence,
            binding,
        ):
            raise ValueError("historical evidence commitment does not match")


def serialize_historical_oauth_feasibility_live_envelope(
    evidence: dict[str, object],
    runtime_binding: OAuthFeasibilityRuntimeBinding,
    *,
    expected_provider: AgentProvider,
) -> bytes:
    """Serialize only the provider's fixed pre-D51 schema."""

    _require_provider(expected_provider)
    if (
        type(runtime_binding) is not OAuthFeasibilityRuntimeBinding
        or runtime_binding.provider is not expected_provider
    ):
        raise ValueError("historical runtime binding does not match expected provider")
    if type(evidence) is not dict:
        raise ValueError("historical evidence must be a JSON object")
    envelope = HistoricalOAuthFeasibilityLiveEnvelope(
        schema_version=(
            HISTORICAL_OAUTH_FEASIBILITY_LIVE_SCHEMA_VERSION_BY_PROVIDER[expected_provider]
        ),
        check=_HISTORICAL_CHECK_BY_PROVIDER[expected_provider],
        status="passed",
        evidence=evidence,
        runtime_binding=runtime_binding,
        canonical_evidence_sha256=_evidence_commitment(
            evidence,
            runtime_binding,
        ),
    )
    return _canonical_json(_envelope_payload(envelope)) + b"\n"


def parse_historical_oauth_feasibility_live_envelope(
    serialized: bytes,
    *,
    expected_provider: AgentProvider,
) -> HistoricalOAuthFeasibilityLiveEnvelope:
    """Parse canonical v4/v2 JSONL and reject every current schema label."""

    _require_provider(expected_provider)
    try:
        if (
            type(serialized) is not bytes
            or not serialized
            or len(serialized) > _MAXIMUM_ENVELOPE_BYTES
        ):
            raise ValueError
        payload = json.loads(
            serialized.decode("utf-8"),
            object_pairs_hook=_unique_object,
            parse_constant=_reject_json_constant,
        )
        if serialized != _canonical_json(payload) + b"\n":
            raise ValueError
    except (
        UnicodeError,
        json.JSONDecodeError,
        TypeError,
        ValueError,
        OverflowError,
    ):
        raise ValueError("historical OAuth feasibility envelope must be canonical JSONL") from None

    raw = _require_object(payload, _ENVELOPE_FIELDS)
    binding = parse_oauth_feasibility_runtime_binding_payload(
        raw["runtime_binding"],
        expected_provider=expected_provider,
    )
    return HistoricalOAuthFeasibilityLiveEnvelope(
        schema_version=_require_string(raw["schema_version"]),
        check=_require_string(raw["check"]),
        status=_require_string(raw["status"]),
        evidence=_require_object(raw["evidence"], None),
        runtime_binding=binding,
        canonical_evidence_sha256=_require_string(raw["canonical_evidence_sha256"]),
    )


def _envelope_payload(
    envelope: HistoricalOAuthFeasibilityLiveEnvelope,
) -> dict[str, object]:
    return {
        "schema_version": envelope.schema_version,
        "check": envelope.check,
        "status": envelope.status,
        "evidence": envelope.evidence,
        "runtime_binding": oauth_feasibility_runtime_binding_payload(envelope.runtime_binding),
        "canonical_evidence_sha256": envelope.canonical_evidence_sha256,
    }


def _evidence_commitment(
    evidence: dict[str, object],
    runtime_binding: OAuthFeasibilityRuntimeBinding,
) -> str:
    return hashlib.sha256(
        _canonical_json(
            {
                "evidence": evidence,
                "runtime_binding": oauth_feasibility_runtime_binding_payload(runtime_binding),
            }
        )
    ).hexdigest()


def _require_provider(value: object) -> AgentProvider:
    if type(value) is not AgentProvider:
        raise ValueError("expected_provider must be an AgentProvider")
    return value


def _require_string(value: object) -> str:
    if type(value) is not str:
        raise ValueError("historical envelope field must be a string")
    return value


def _require_object(
    value: object,
    expected_fields: set[str] | None,
) -> dict[str, object]:
    if (
        type(value) is not dict
        or any(type(key) is not str for key in value)
        or (expected_fields is not None and set(value) != expected_fields)
    ):
        raise ValueError("historical envelope has an unexpected schema")
    return value


def _canonical_json(value: object) -> bytes:
    return json.dumps(
        value,
        allow_nan=False,
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def _unique_object(
    pairs: list[tuple[str, object]],
) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if type(key) is not str or key in result:
            raise ValueError
        result[key] = value
    return result


def _reject_json_constant(value: str) -> None:
    raise ValueError(f"invalid JSON constant: {value}")
