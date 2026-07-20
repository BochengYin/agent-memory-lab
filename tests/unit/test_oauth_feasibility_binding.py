from __future__ import annotations

import hashlib
import json
from pathlib import Path, PurePosixPath

import pytest

from agent_memory_lab.authentication import AgentProvider
from agent_memory_lab.cli.oauth_feasibility_binding import (
    OAUTH_FEASIBILITY_LIVE_CHECK_BY_PROVIDER,
    OAUTH_FEASIBILITY_LIVE_SCHEMA_VERSION_BY_PROVIDER,
    OAuthFeasibilityLiveEnvelope,
    OAuthFeasibilityRuntimeBinding,
    oauth_feasibility_runtime_binding_payload,
    parse_oauth_feasibility_live_envelope,
    parse_oauth_feasibility_runtime_binding_payload,
    serialize_oauth_feasibility_live_envelope,
)
from agent_memory_lab.implementations.authentication.project_oauth_source_runtime import (
    build_project_oauth_source_runtime_configuration,
)
from agent_memory_lab.models.experiment import RuntimeContractPin


def _binding(
    provider: AgentProvider = AgentProvider.CLAUDE_CODE,
) -> OAuthFeasibilityRuntimeBinding:
    is_claude = provider is AgentProvider.CLAUDE_CODE
    return OAuthFeasibilityRuntimeBinding(
        provider=provider,
        coding_agent_id="claude-code" if is_claude else "codex",
        harness_source_sha256="1" * 64,
        agent_image_content_id=f"sha256:{'2' * 64}",
        platform="linux/arm64",
        cli_id="claude" if is_claude else "codex",
        cli_version=("2.1.185 (Claude Code)" if is_claude else "codex-cli 0.144.1"),
        cli_executable_path=PurePosixPath(
            "/usr/local/bin/claude" if is_claude else "/usr/local/bin/codex"
        ),
        gateway_feasibility_contract=RuntimeContractPin(
            (
                "claude-declared-gateway-feasibility-v1"
                if is_claude
                else "codex-declared-gateway-feasibility-v1"
            ),
            "3" * 64,
        ),
        credential_materialization_profile=RuntimeContractPin(
            (
                "claude-project-oauth-materialization-v1"
                if is_claude
                else "codex-project-oauth-materialization-v1"
            ),
            "4" * 64,
        ),
        project_oauth_source=build_project_oauth_source_runtime_configuration(
            helper_executable=Path(
                "/Users/example/.agent-memory-lab/oauth/bin/" "agent-memory-lab-oauth-keychain"
            ),
            helper_content_sha256="5" * 64,
            lock_root=Path("/Users/example/.agent-memory-lab/oauth/locks"),
        ),
    )


def _canonical(value: object) -> bytes:
    return json.dumps(
        value,
        allow_nan=False,
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


@pytest.mark.parametrize(
    "provider",
    (AgentProvider.CLAUDE_CODE, AgentProvider.CODEX),
)
def test_runtime_binding_payload_round_trips_exactly(
    provider: AgentProvider,
) -> None:
    binding = _binding(provider)

    payload = oauth_feasibility_runtime_binding_payload(binding)

    assert set(payload) == {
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
    assert (
        parse_oauth_feasibility_runtime_binding_payload(
            payload,
            expected_provider=provider,
        )
        == binding
    )
    assert payload["project_oauth_source"]["helper"] == {
        "absolute_path": (
            "/Users/example/.agent-memory-lab/oauth/bin/" "agent-memory-lab-oauth-keychain"
        ),
        "content_sha256": "5" * 64,
    }
    assert payload["project_oauth_source"]["lock_root"] == (
        "/Users/example/.agent-memory-lab/oauth/locks"
    )


@pytest.mark.parametrize(
    ("provider", "schema_version"),
    (
        (
            AgentProvider.CLAUDE_CODE,
            "agent-memory-lab.claude-oauth-refresh-live/v5",
        ),
        (
            AgentProvider.CODEX,
            "agent-memory-lab.codex-declared-gateways-refresh-live/v3",
        ),
    ),
)
def test_live_envelope_is_canonical_and_commits_evidence_and_binding(
    provider: AgentProvider,
    schema_version: str,
) -> None:
    binding = _binding(provider)
    evidence = {"attempts_completed": 2, "nested": {"passed": True}}

    serialized = serialize_oauth_feasibility_live_envelope(
        evidence,
        binding,
        expected_provider=provider,
    )
    payload = json.loads(serialized)
    parsed = parse_oauth_feasibility_live_envelope(
        serialized,
        expected_provider=provider,
    )

    assert serialized == _canonical(payload) + b"\n"
    assert set(payload) == {
        "schema_version",
        "check",
        "status",
        "evidence",
        "runtime_binding",
        "canonical_evidence_sha256",
    }
    assert payload["schema_version"] == schema_version
    assert payload["schema_version"] == (
        OAUTH_FEASIBILITY_LIVE_SCHEMA_VERSION_BY_PROVIDER[provider]
    )
    assert payload["check"] == OAUTH_FEASIBILITY_LIVE_CHECK_BY_PROVIDER[provider]
    assert payload["status"] == "passed"
    assert (
        payload["canonical_evidence_sha256"]
        == hashlib.sha256(
            _canonical(
                {
                    "evidence": evidence,
                    "runtime_binding": oauth_feasibility_runtime_binding_payload(binding),
                }
            )
        ).hexdigest()
    )
    assert isinstance(parsed, OAuthFeasibilityLiveEnvelope)
    assert parsed.evidence == evidence
    assert parsed.runtime_binding == binding


def test_expected_provider_rejects_binding_and_envelope_swaps() -> None:
    claude = _binding()
    payload = oauth_feasibility_runtime_binding_payload(claude)
    serialized = serialize_oauth_feasibility_live_envelope(
        {"passed": True},
        claude,
        expected_provider=AgentProvider.CLAUDE_CODE,
    )

    with pytest.raises(ValueError, match="expected provider"):
        parse_oauth_feasibility_runtime_binding_payload(
            payload,
            expected_provider=AgentProvider.CODEX,
        )
    with pytest.raises(ValueError, match="expected provider"):
        parse_oauth_feasibility_live_envelope(
            serialized,
            expected_provider=AgentProvider.CODEX,
        )
    with pytest.raises(ValueError, match="expected provider"):
        serialize_oauth_feasibility_live_envelope(
            {"passed": True},
            claude,
            expected_provider=AgentProvider.CODEX,
        )


@pytest.mark.parametrize("field", ("provider", "cli_id"))
def test_runtime_binding_parser_rejects_provider_identity_drift(field: str) -> None:
    payload = oauth_feasibility_runtime_binding_payload(_binding())
    payload[field] = "codex"

    with pytest.raises(ValueError):
        parse_oauth_feasibility_runtime_binding_payload(
            payload,
            expected_provider=AgentProvider.CLAUDE_CODE,
        )


@pytest.mark.parametrize("mutation", ("missing", "extra"))
def test_runtime_binding_parser_rejects_non_exact_fields(mutation: str) -> None:
    payload = oauth_feasibility_runtime_binding_payload(_binding())
    if mutation == "missing":
        del payload["harness_source_sha256"]
    else:
        payload["unexpected"] = True

    with pytest.raises(ValueError, match="unexpected schema"):
        parse_oauth_feasibility_runtime_binding_payload(
            payload,
            expected_provider=AgentProvider.CLAUDE_CODE,
        )


@pytest.mark.parametrize("mutation", ("missing", "extra", "hash_drift"))
def test_live_envelope_rejects_schema_and_hash_drift(mutation: str) -> None:
    serialized = serialize_oauth_feasibility_live_envelope(
        {"passed": True},
        _binding(),
        expected_provider=AgentProvider.CLAUDE_CODE,
    )
    payload = json.loads(serialized)
    if mutation == "missing":
        del payload["status"]
    elif mutation == "extra":
        payload["unexpected"] = True
    else:
        payload["runtime_binding"]["harness_source_sha256"] = "9" * 64

    with pytest.raises(ValueError):
        parse_oauth_feasibility_live_envelope(
            _canonical(payload) + b"\n",
            expected_provider=AgentProvider.CLAUDE_CODE,
        )


def test_live_envelope_rejects_duplicate_and_noncanonical_json() -> None:
    binding = _binding()
    serialized = serialize_oauth_feasibility_live_envelope(
        {"passed": True},
        binding,
        expected_provider=AgentProvider.CLAUDE_CODE,
    )
    payload = json.loads(serialized)
    duplicate = serialized.replace(
        b'{"passed":true}',
        b'{"passed":true,"passed":true}',
    )
    noncanonical = json.dumps(payload).encode("utf-8") + b"\n"

    with pytest.raises(ValueError, match="canonical"):
        parse_oauth_feasibility_live_envelope(
            duplicate,
            expected_provider=AgentProvider.CLAUDE_CODE,
        )
    with pytest.raises(ValueError, match="canonical"):
        parse_oauth_feasibility_live_envelope(
            noncanonical,
            expected_provider=AgentProvider.CLAUDE_CODE,
        )


@pytest.mark.parametrize(
    "changes",
    (
        {"harness_source_sha256": "not-a-sha"},
        {"agent_image_content_id": "2" * 64},
        {"platform": "linux"},
        {"cli_version": ""},
        {"cli_version": "codex-cli 0.144.1\x00"},
        {"cli_version": "codex-cli 0.144.1\n"},
        {"cli_executable_path": PurePosixPath("usr/local/bin/claude")},
        {"gateway_feasibility_contract": object()},
    ),
)
def test_runtime_binding_rejects_malformed_identity_fields(
    changes: dict[str, object],
) -> None:
    values = {
        field: getattr(_binding(), field)
        for field in OAuthFeasibilityRuntimeBinding.__dataclass_fields__
    }
    values.update(changes)

    with pytest.raises(ValueError):
        OAuthFeasibilityRuntimeBinding(**values)
