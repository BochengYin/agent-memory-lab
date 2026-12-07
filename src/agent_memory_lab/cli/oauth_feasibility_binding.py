"""Secret-free runtime binding for retained OAuth feasibility evidence.

This module intentionally depends only on production domain models.  Feasibility
tools may produce the envelope, while runtime-lock code can validate it without
importing executable code from ``tools/``.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import PurePosixPath
from types import MappingProxyType

from agent_memory_lab.authentication import AgentProvider
from agent_memory_lab.implementations.agents.codex.declared_gateway import (
    CODEX_DECLARED_GATEWAY_INVOCATION_PROFILE_CONTENT_SHA256,
)
from agent_memory_lab.implementations.authentication.project_oauth_source_runtime import (
    ProjectOAuthSourceRuntimeConfiguration,
    parse_project_oauth_source_runtime_configuration,
    project_oauth_source_runtime_configuration_payload,
)
from agent_memory_lab.model_gateway.bootstrap import (
    OAuthBootstrapGatewayPolicy,
)
from agent_memory_lab.model_gateway.policy import AttemptGatewayPolicy
from agent_memory_lab.model_gateway.production_sidecar import (
    PRODUCTION_GATEWAY_SIDECAR_SOURCE_SHA256,
)
from agent_memory_lab.models.experiment import RuntimeContractPin

_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_CONTENT_ID = re.compile(r"sha256:[0-9a-f]{64}\Z")
_PLATFORM = re.compile(r"[a-z0-9][a-z0-9._-]*/[a-z0-9][a-z0-9._-]*\Z")
_MAXIMUM_LIVE_ENVELOPE_BYTES = 2 * 1024 * 1024

_CODING_AGENT_ID_BY_PROVIDER = MappingProxyType(
    {
        AgentProvider.CLAUDE_CODE: "claude-code",
        AgentProvider.CODEX: "codex",
    }
)
_CLI_ID_BY_PROVIDER = MappingProxyType(
    {
        AgentProvider.CLAUDE_CODE: "claude",
        AgentProvider.CODEX: "codex",
    }
)

OAUTH_FEASIBILITY_LIVE_SCHEMA_VERSION_BY_PROVIDER: Mapping[AgentProvider, str] = MappingProxyType(
    {
        AgentProvider.CLAUDE_CODE: ("agent-memory-lab.claude-oauth-refresh-live/v5"),
        AgentProvider.CODEX: ("agent-memory-lab.codex-declared-gateways-refresh-live/v3"),
    }
)
OAUTH_FEASIBILITY_LIVE_CHECK_BY_PROVIDER: Mapping[AgentProvider, str] = MappingProxyType(
    {
        AgentProvider.CLAUDE_CODE: ("container_execution_claude_declared_gateways_refresh"),
        AgentProvider.CODEX: ("container_execution_codex_declared_gateways_refresh"),
    }
)

_RUNTIME_BINDING_FIELDS = {
    "provider",
    "coding_agent_id",
    "harness_source_sha256",
    "agent_image_content_id",
    "platform",
    "cli_id",
    "cli_version",
    "cli_executable_path",
    "gateway_feasibility_contract",
    "credential_materialization_profile",
    "project_oauth_source",
}
_CONTRACT_PIN_FIELDS = {"contract_id", "content_sha256"}
_LIVE_ENVELOPE_FIELDS = {
    "schema_version",
    "check",
    "status",
    "evidence",
    "runtime_binding",
    "canonical_evidence_sha256",
}


@dataclass(frozen=True)
class OAuthFeasibilityRuntimeBinding:
    """Exact secret-free runtime identity exercised by one OAuth live gate."""

    provider: AgentProvider
    coding_agent_id: str
    harness_source_sha256: str
    agent_image_content_id: str
    platform: str
    cli_id: str
    cli_version: str
    cli_executable_path: PurePosixPath
    gateway_feasibility_contract: RuntimeContractPin
    credential_materialization_profile: RuntimeContractPin
    project_oauth_source: ProjectOAuthSourceRuntimeConfiguration

    def __post_init__(self) -> None:
        _require_provider(self.provider)
        if (
            type(self.coding_agent_id) is not str
            or self.coding_agent_id != _CODING_AGENT_ID_BY_PROVIDER[self.provider]
        ):
            raise ValueError("coding_agent_id does not match the OAuth feasibility provider")
        _require_sha256(
            self.harness_source_sha256,
            "harness_source_sha256",
        )
        if (
            type(self.agent_image_content_id) is not str
            or _CONTENT_ID.fullmatch(self.agent_image_content_id) is None
        ):
            raise ValueError("agent_image_content_id must be a SHA-256 content id")
        if type(self.platform) is not str or _PLATFORM.fullmatch(self.platform) is None:
            raise ValueError("platform must be an os/architecture identity")
        if type(self.cli_id) is not str or self.cli_id != _CLI_ID_BY_PROVIDER[self.provider]:
            raise ValueError("cli_id does not match the OAuth feasibility provider")
        if (
            type(self.cli_version) is not str
            or not self.cli_version
            or len(self.cli_version) > 255
            or any(ord(character) < 32 or ord(character) == 127 for character in self.cli_version)
        ):
            raise ValueError("cli_version must be bounded text without control characters")
        if (
            type(self.cli_executable_path) is not PurePosixPath
            or not self.cli_executable_path.is_absolute()
            or ".." in self.cli_executable_path.parts
            or str(self.cli_executable_path) == "/"
        ):
            raise ValueError("cli_executable_path must be an absolute normalized file path")
        for name in (
            "gateway_feasibility_contract",
            "credential_materialization_profile",
        ):
            if type(getattr(self, name)) is not RuntimeContractPin:
                raise ValueError(f"{name} must be a RuntimeContractPin")
        if type(self.project_oauth_source) is not ProjectOAuthSourceRuntimeConfiguration:
            raise ValueError(
                "project_oauth_source must be a " "ProjectOAuthSourceRuntimeConfiguration"
            )


@dataclass(frozen=True)
class OAuthFeasibilityLiveEnvelope:
    """A canonical retained-evidence envelope with its exercised runtime."""

    schema_version: str
    check: str
    status: str
    evidence: dict[str, object]
    runtime_binding: OAuthFeasibilityRuntimeBinding
    canonical_evidence_sha256: str

    def __post_init__(self) -> None:
        if type(self.runtime_binding) is not OAuthFeasibilityRuntimeBinding:
            raise ValueError("runtime_binding must be an OAuthFeasibilityRuntimeBinding")
        provider = self.runtime_binding.provider
        if (
            type(self.schema_version) is not str
            or self.schema_version != OAUTH_FEASIBILITY_LIVE_SCHEMA_VERSION_BY_PROVIDER[provider]
        ):
            raise ValueError("schema_version does not match the OAuth feasibility provider")
        if (
            type(self.check) is not str
            or self.check != OAUTH_FEASIBILITY_LIVE_CHECK_BY_PROVIDER[provider]
        ):
            raise ValueError("check does not match the OAuth feasibility provider")
        if self.status != "passed" or type(self.status) is not str:
            raise ValueError("OAuth feasibility live status must be passed")
        if type(self.evidence) is not dict:
            raise ValueError("evidence must be a JSON object")
        _canonical_json(self.evidence)
        _require_sha256(
            self.canonical_evidence_sha256,
            "canonical_evidence_sha256",
        )
        if self.canonical_evidence_sha256 != _evidence_commitment(
            self.evidence,
            self.runtime_binding,
        ):
            raise ValueError(
                "canonical_evidence_sha256 does not match evidence and " "runtime_binding"
            )


def oauth_feasibility_runtime_binding_payload(
    binding: OAuthFeasibilityRuntimeBinding,
) -> dict[str, object]:
    """Return the exact canonical JSON shape for a typed runtime binding."""

    if type(binding) is not OAuthFeasibilityRuntimeBinding:
        raise TypeError("binding must be an OAuthFeasibilityRuntimeBinding")
    return {
        "provider": binding.provider.value,
        "coding_agent_id": binding.coding_agent_id,
        "harness_source_sha256": binding.harness_source_sha256,
        "agent_image_content_id": (binding.agent_image_content_id),
        "platform": binding.platform,
        "cli_id": binding.cli_id,
        "cli_version": binding.cli_version,
        "cli_executable_path": str(binding.cli_executable_path),
        "gateway_feasibility_contract": _contract_pin_payload(binding.gateway_feasibility_contract),
        "credential_materialization_profile": _contract_pin_payload(
            binding.credential_materialization_profile
        ),
        "project_oauth_source": (
            project_oauth_source_runtime_configuration_payload(binding.project_oauth_source)
        ),
    }


def build_oauth_gateway_feasibility_runtime_contract(
    *,
    coding_agent_id: str,
    provider: AgentProvider,
    attempt_gateway_policy: AttemptGatewayPolicy,
    oauth_bootstrap_gateway_policy: OAuthBootstrapGatewayPolicy,
    model_gateway_contract: RuntimeContractPin,
    oauth_gateway_contract: RuntimeContractPin,
    credential_materialization_profile: RuntimeContractPin,
    project_oauth_source_profile: RuntimeContractPin,
    production_gateway_sidecar_source_sha256: str = (
        PRODUCTION_GATEWAY_SIDECAR_SOURCE_SHA256
    ),
) -> RuntimeContractPin:
    """Commit the exact formal components exercised by a READY-source refresh gate."""

    _require_provider(provider)
    if coding_agent_id != _CODING_AGENT_ID_BY_PROVIDER[provider]:
        raise ValueError("coding_agent_id does not match provider")
    if type(attempt_gateway_policy) is not AttemptGatewayPolicy:
        raise TypeError("attempt_gateway_policy must be an AttemptGatewayPolicy")
    if type(oauth_bootstrap_gateway_policy) is not OAuthBootstrapGatewayPolicy:
        raise TypeError("oauth_bootstrap_gateway_policy must be an " "OAuthBootstrapGatewayPolicy")
    for name in ("model_gateway_contract", "oauth_gateway_contract"):
        if type(locals()[name]) is not RuntimeContractPin:
            raise TypeError(f"{name} must be a RuntimeContractPin")
    for name in (
        "credential_materialization_profile",
        "project_oauth_source_profile",
    ):
        if type(locals()[name]) is not RuntimeContractPin:
            raise TypeError(f"{name} must be a RuntimeContractPin")
    _require_sha256(
        production_gateway_sidecar_source_sha256,
        "production_gateway_sidecar_source_sha256",
    )
    contract_id = f"{coding_agent_id}-project-oauth-feasibility-runtime-v2"
    payload = {
        "schema_version": ("agent-memory-lab.oauth-gateway-feasibility-runtime/v2"),
        "contract_id": contract_id,
        "coding_agent_id": coding_agent_id,
        "provider": provider.value,
        "attempt_gateway_policy": _contract_pin_payload(
            RuntimeContractPin(
                attempt_gateway_policy.policy_id,
                attempt_gateway_policy.canonical_sha256,
            )
        ),
        "oauth_bootstrap_gateway_policy": _contract_pin_payload(
            RuntimeContractPin(
                oauth_bootstrap_gateway_policy.policy_id,
                oauth_bootstrap_gateway_policy.canonical_sha256,
            )
        ),
        "model_gateway_contract": _contract_pin_payload(model_gateway_contract),
        "oauth_gateway_contract": _contract_pin_payload(oauth_gateway_contract),
        "credential_materialization_profile": _contract_pin_payload(
            credential_materialization_profile
        ),
        "project_oauth_source_profile": _contract_pin_payload(project_oauth_source_profile),
        "production_gateway_sidecar_source_sha256": (
            production_gateway_sidecar_source_sha256
        ),
        "codex_declared_gateway_invocation_profile_content_sha256": (
            CODEX_DECLARED_GATEWAY_INVOCATION_PROFILE_CONTENT_SHA256
            if provider is AgentProvider.CODEX
            else None
        ),
        "required_live_claims": {
            "attempt_count": 2,
            "credential_refresh_forced_between_attempts": True,
            "direct_model_route_denied": True,
            "direct_oauth_route_denied": True,
            "general_network_denied": True,
            "logical_provider_session_continues": True,
            "model_and_oauth_surfaces_are_distinct": True,
            "interactive_bootstrap": False,
            "project_oauth_materializes_only_in_private_tmpfs": True,
            "ready_preflight_before_artifact": True,
            "source_lifecycle_returns_ready_after_container_destruction": True,
        },
    }
    return RuntimeContractPin(
        contract_id,
        hashlib.sha256(_canonical_json(payload)).hexdigest(),
    )


def parse_oauth_feasibility_runtime_binding_payload(
    payload: object,
    *,
    expected_provider: AgentProvider,
) -> OAuthFeasibilityRuntimeBinding:
    """Strictly rebuild a runtime binding for the expected provider."""

    _require_provider(expected_provider, label="expected provider")
    raw = _require_object(
        payload,
        _RUNTIME_BINDING_FIELDS,
        "OAuth feasibility runtime binding",
    )
    provider_value = _require_string(raw["provider"], "provider")
    try:
        provider = AgentProvider(provider_value)
    except ValueError:
        raise ValueError("provider is unsupported") from None
    if provider is not expected_provider:
        raise ValueError("runtime binding does not match expected provider")
    path_value = _require_string(
        raw["cli_executable_path"],
        "cli_executable_path",
    )
    path = PurePosixPath(path_value)
    if str(path) != path_value:
        raise ValueError("cli_executable_path must be canonical")
    return OAuthFeasibilityRuntimeBinding(
        provider=provider,
        coding_agent_id=_require_string(
            raw["coding_agent_id"],
            "coding_agent_id",
        ),
        harness_source_sha256=_require_string(
            raw["harness_source_sha256"],
            "harness_source_sha256",
        ),
        agent_image_content_id=_require_string(
            raw["agent_image_content_id"],
            "agent_image_content_id",
        ),
        platform=_require_string(raw["platform"], "platform"),
        cli_id=_require_string(raw["cli_id"], "cli_id"),
        cli_version=_require_string(raw["cli_version"], "cli_version"),
        cli_executable_path=path,
        gateway_feasibility_contract=_parse_contract_pin(
            raw["gateway_feasibility_contract"],
            "gateway_feasibility_contract",
        ),
        credential_materialization_profile=_parse_contract_pin(
            raw["credential_materialization_profile"],
            "credential_materialization_profile",
        ),
        project_oauth_source=parse_project_oauth_source_runtime_configuration(
            raw["project_oauth_source"]
        ),
    )


def serialize_oauth_feasibility_live_envelope(
    evidence: dict[str, object],
    runtime_binding: OAuthFeasibilityRuntimeBinding,
    *,
    expected_provider: AgentProvider,
) -> bytes:
    """Serialize a canonical JSONL envelope for one expected provider."""

    _require_provider(expected_provider, label="expected provider")
    if type(runtime_binding) is not OAuthFeasibilityRuntimeBinding:
        raise TypeError("runtime_binding must be an OAuthFeasibilityRuntimeBinding")
    if runtime_binding.provider is not expected_provider:
        raise ValueError("runtime binding does not match expected provider")
    if type(evidence) is not dict:
        raise ValueError("evidence must be a JSON object")
    envelope = OAuthFeasibilityLiveEnvelope(
        schema_version=(OAUTH_FEASIBILITY_LIVE_SCHEMA_VERSION_BY_PROVIDER[expected_provider]),
        check=OAUTH_FEASIBILITY_LIVE_CHECK_BY_PROVIDER[expected_provider],
        status="passed",
        evidence=evidence,
        runtime_binding=runtime_binding,
        canonical_evidence_sha256=_evidence_commitment(
            evidence,
            runtime_binding,
        ),
    )
    return _canonical_json(_live_envelope_payload(envelope)) + b"\n"


def parse_oauth_feasibility_live_envelope(
    serialized: bytes,
    *,
    expected_provider: AgentProvider,
) -> OAuthFeasibilityLiveEnvelope:
    """Parse exact canonical JSONL and reject provider or commitment drift."""

    _require_provider(expected_provider, label="expected provider")
    try:
        if (
            type(serialized) is not bytes
            or not serialized
            or len(serialized) > _MAXIMUM_LIVE_ENVELOPE_BYTES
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
        raise ValueError("OAuth feasibility live envelope must be canonical JSONL") from None

    raw = _require_object(
        payload,
        _LIVE_ENVELOPE_FIELDS,
        "OAuth feasibility live envelope",
    )
    binding = parse_oauth_feasibility_runtime_binding_payload(
        raw["runtime_binding"],
        expected_provider=expected_provider,
    )
    return OAuthFeasibilityLiveEnvelope(
        schema_version=_require_string(
            raw["schema_version"],
            "schema_version",
        ),
        check=_require_string(raw["check"], "check"),
        status=_require_string(raw["status"], "status"),
        evidence=_require_object(
            raw["evidence"],
            None,
            "OAuth feasibility evidence",
        ),
        runtime_binding=binding,
        canonical_evidence_sha256=_require_string(
            raw["canonical_evidence_sha256"],
            "canonical_evidence_sha256",
        ),
    )


def _live_envelope_payload(
    envelope: OAuthFeasibilityLiveEnvelope,
) -> dict[str, object]:
    return {
        "schema_version": envelope.schema_version,
        "check": envelope.check,
        "status": envelope.status,
        "evidence": envelope.evidence,
        "runtime_binding": oauth_feasibility_runtime_binding_payload(envelope.runtime_binding),
        "canonical_evidence_sha256": (envelope.canonical_evidence_sha256),
    }


def _evidence_commitment(
    evidence: dict[str, object],
    runtime_binding: OAuthFeasibilityRuntimeBinding,
) -> str:
    """Commit retained evidence and binding together under the v5/v3 schema."""

    return hashlib.sha256(
        _canonical_json(
            {
                "evidence": evidence,
                "runtime_binding": oauth_feasibility_runtime_binding_payload(runtime_binding),
            }
        )
    ).hexdigest()


def _contract_pin_payload(pin: RuntimeContractPin) -> dict[str, str]:
    return {
        "contract_id": pin.contract_id,
        "content_sha256": pin.content_sha256,
    }


def _parse_contract_pin(value: object, label: str) -> RuntimeContractPin:
    raw = _require_object(value, _CONTRACT_PIN_FIELDS, label)
    return RuntimeContractPin(
        contract_id=_require_string(
            raw["contract_id"],
            f"{label}.contract_id",
        ),
        content_sha256=_require_string(
            raw["content_sha256"],
            f"{label}.content_sha256",
        ),
    )


def _require_provider(
    value: object,
    *,
    label: str = "provider",
) -> AgentProvider:
    if type(value) is not AgentProvider:
        raise ValueError(f"{label} must be an AgentProvider")
    return value


def _require_sha256(value: object, label: str) -> str:
    if type(value) is not str or _SHA256.fullmatch(value) is None:
        raise ValueError(f"{label} must be a lowercase SHA-256")
    return value


def _require_string(value: object, label: str) -> str:
    if type(value) is not str:
        raise ValueError(f"{label} must be a string")
    return value


def _require_object(
    value: object,
    fields: set[str] | None,
    label: str,
) -> dict[str, object]:
    if (
        type(value) is not dict
        or any(type(key) is not str for key in value)
        or (fields is not None and set(value) != fields)
    ):
        raise ValueError(f"{label} has an unexpected schema")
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
    value: dict[str, object] = {}
    for key, item in pairs:
        if type(key) is not str or key in value:
            raise ValueError
        value[key] = item
    return value


def _reject_json_constant(value: str) -> None:
    raise ValueError(f"invalid JSON constant: {value}")
