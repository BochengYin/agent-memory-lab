from __future__ import annotations

import hashlib
import json
from pathlib import Path, PurePosixPath

import pytest

from agent_memory_lab.authentication import AgentProvider
from agent_memory_lab.execution.container_image_admission import (
    ContainerCliVersion,
)
from agent_memory_lab.implementations.authentication.project_oauth_source_runtime import (
    build_project_oauth_source_runtime_configuration,
)
from tests.feasibility import test_claude_oauth_execution as fixtures
from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh import (
    check,
)
from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh.live_evidence import (  # noqa: E501
    ClaudeOAuthRefreshLiveResult,
    parse_claude_oauth_refresh_live_result,
    serialize_claude_oauth_refresh_live_result,
)
from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh.oauth_execution import (  # noqa: E501
    execute_claude_oauth_refresh_check,
)
from tools.production_runtime_lock.oauth_binding import (
    build_oauth_feasibility_runtime_binding,
)


def _passing_evidence():
    clock = fixtures._Clock()
    return execute_claude_oauth_refresh_check(
        fixtures._plan(fixtures._confirmed_gates()),
        fixtures._Capabilities(clock),
        clock=clock,
    )


def _runtime_binding():
    source = build_project_oauth_source_runtime_configuration(
        helper_executable=Path(
            "/Users/example/.agent-memory-lab/oauth/bin/agent-memory-lab-oauth-keychain"
        ),
        helper_content_sha256="9" * 64,
        lock_root=Path("/Users/example/.agent-memory-lab/oauth/locks"),
    )
    return build_oauth_feasibility_runtime_binding(
        provider=AgentProvider.CLAUDE_CODE,
        harness_source_sha256="1" * 64,
        agent_image_content_id=check.PINNED_IMAGE_CONTENT_ID,
        platform=check.PINNED_IMAGE_PLATFORM,
        cli_versions=(
            ContainerCliVersion(
                cli_id="claude",
                version="2.1.185 (Claude Code)",
                executable_path=PurePosixPath("/usr/local/bin/claude"),
            ),
        ),
        project_oauth_source=source,
    )


def test_complete_typed_claude_evidence_round_trips_as_one_canonical_json_line() -> None:
    evidence = _passing_evidence()
    runtime_binding = _runtime_binding()

    serialized = serialize_claude_oauth_refresh_live_result(
        evidence,
        runtime_binding=runtime_binding,
    )

    assert serialized.endswith(b"\n")
    assert json.loads(serialized)["schema_version"] == (
        "agent-memory-lab.claude-oauth-refresh-live/v4"
    )
    assert b'"prompt":' not in serialized
    assert b'"context_challenge_marker":' not in serialized
    assert b'"raw_provider_output":' not in serialized
    assert b'"credential_material":' not in serialized
    assert parse_claude_oauth_refresh_live_result(serialized) == (
        ClaudeOAuthRefreshLiveResult(
            evidence=evidence,
            runtime_binding=runtime_binding,
        )
    )

    from agent_memory_lab.cli.oauth_feasibility_binding import (
        parse_oauth_feasibility_live_envelope,
    )

    with pytest.raises(ValueError, match="schema_version"):
        parse_oauth_feasibility_live_envelope(
            serialized,
            expected_provider=AgentProvider.CLAUDE_CODE,
        )


def test_mutated_route_claim_is_rejected_even_with_a_recomputed_inner_digest() -> None:
    payload = json.loads(
        serialize_claude_oauth_refresh_live_result(
            _passing_evidence(),
            runtime_binding=_runtime_binding(),
        )
    )
    typed = payload["evidence"]
    typed["provider_routes"]["direct_oauth_route_denied"] = False
    payload["canonical_evidence_sha256"] = hashlib.sha256(
        json.dumps(
            {
                "evidence": typed,
                "runtime_binding": payload["runtime_binding"],
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()
    serialized = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode() + b"\n"

    with pytest.raises(ValueError, match="Claude OAuth refresh live result"):
        parse_claude_oauth_refresh_live_result(serialized)


def test_historical_claude_codec_rejects_current_v5_schema_label() -> None:
    payload = json.loads(
        serialize_claude_oauth_refresh_live_result(
            _passing_evidence(),
            runtime_binding=_runtime_binding(),
        )
    )
    payload["schema_version"] = "agent-memory-lab.claude-oauth-refresh-live/v5"

    with pytest.raises(ValueError, match="Claude OAuth refresh live result"):
        parse_claude_oauth_refresh_live_result(
            json.dumps(payload, sort_keys=True, separators=(",", ":")).encode() + b"\n"
        )


def test_duplicate_or_noncanonical_claude_live_evidence_is_rejected() -> None:
    with pytest.raises(ValueError, match="Claude OAuth refresh live result"):
        parse_claude_oauth_refresh_live_result(b'{"schema_version":"x","schema_version":"x"}\n')

    serialized = serialize_claude_oauth_refresh_live_result(
        _passing_evidence(),
        runtime_binding=_runtime_binding(),
    )
    with pytest.raises(ValueError, match="Claude OAuth refresh live result"):
        parse_claude_oauth_refresh_live_result(b" " + serialized)


def test_unbound_v2_claude_live_artifact_is_rejected() -> None:
    evidence = _passing_evidence()
    evidence_payload = json.loads(
        serialize_claude_oauth_refresh_live_result(
            evidence,
            runtime_binding=_runtime_binding(),
        )
    )["evidence"]
    legacy = {
        "schema_version": "agent-memory-lab.claude-oauth-refresh-live/v2",
        "check": "container_execution_claude_declared_gateways_refresh",
        "status": "passed",
        "evidence": evidence_payload,
        "canonical_evidence_sha256": hashlib.sha256(
            json.dumps(
                evidence_payload,
                sort_keys=True,
                separators=(",", ":"),
            ).encode()
        ).hexdigest(),
    }

    with pytest.raises(ValueError, match="Claude OAuth refresh live result"):
        parse_claude_oauth_refresh_live_result(
            json.dumps(
                legacy,
                sort_keys=True,
                separators=(",", ":"),
            ).encode()
            + b"\n"
        )


def test_claude_serializer_requires_keyword_only_runtime_binding() -> None:
    with pytest.raises(TypeError):
        serialize_claude_oauth_refresh_live_result(_passing_evidence())
