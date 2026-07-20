from __future__ import annotations

import hashlib
import json
from dataclasses import fields, replace
from pathlib import Path, PurePosixPath

import pytest

from agent_memory_lab.authentication import AgentProvider
from agent_memory_lab.execution.container_image_admission import (
    ContainerCliVersion,
)
from agent_memory_lab.implementations.authentication.project_oauth_source_runtime import (
    build_project_oauth_source_runtime_configuration,
)
from tests.feasibility.test_codex_declared_gateway_terminal_validation import (
    _passing_evidence,
)
from tools.feasibility_checks.container_execution_codex_declared_gateways_refresh import (
    check,
    live_evidence as wire,
)
from tools.feasibility_checks.container_execution_codex_declared_gateways_refresh.live_evidence import (  # noqa: E501
    CodexDeclaredGatewayLiveResult,
    parse_codex_declared_gateway_live_result,
    serialize_codex_declared_gateway_live_result,
)
from tools.production_runtime_lock.oauth_binding import (
    build_oauth_feasibility_runtime_binding,
)


def _project_oauth_source():
    return build_project_oauth_source_runtime_configuration(
        helper_executable=Path(
            "/Users/example/.agent-memory-lab/oauth/bin/agent-memory-lab-oauth-keychain"
        ),
        helper_content_sha256="9" * 64,
        lock_root=Path("/Users/example/.agent-memory-lab/oauth/locks"),
    )


def _runtime_binding():
    return build_oauth_feasibility_runtime_binding(
        provider=AgentProvider.CODEX,
        harness_source_sha256="1" * 64,
        agent_image_content_id=check.PINNED_IMAGE_CONTENT_ID,
        platform=check.PINNED_IMAGE_PLATFORM,
        cli_versions=(
            ContainerCliVersion(
                cli_id="codex",
                version="codex-cli 0.144.1",
                executable_path=PurePosixPath("/usr/local/bin/codex"),
            ),
        ),
        project_oauth_source=_project_oauth_source(),
    )


def test_complete_typed_codex_evidence_round_trips_as_one_canonical_json_line() -> None:
    evidence = _passing_evidence()
    runtime_binding = _runtime_binding()

    serialized = serialize_codex_declared_gateway_live_result(
        evidence,
        runtime_binding=runtime_binding,
    )

    assert serialized.endswith(b"\n")
    assert json.loads(serialized)["schema_version"] == (
        "agent-memory-lab.codex-declared-gateways-refresh-live/v2"
    )
    assert b'"prompt":' not in serialized
    assert b'"raw_provider_output":' not in serialized
    assert b'"credential_material":' not in serialized
    assert parse_codex_declared_gateway_live_result(serialized) == (
        CodexDeclaredGatewayLiveResult(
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
            expected_provider=AgentProvider.CODEX,
        )


def test_mutated_route_claim_is_rejected_even_when_canonically_encoded() -> None:
    payload = json.loads(
        serialize_codex_declared_gateway_live_result(
            _passing_evidence(),
            runtime_binding=_runtime_binding(),
        )
    )
    payload["evidence"]["direct_auth_route_denied"] = False
    payload["canonical_evidence_sha256"] = hashlib.sha256(
        json.dumps(
            {
                "evidence": payload["evidence"],
                "runtime_binding": payload["runtime_binding"],
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()
    serialized = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode() + b"\n"

    with pytest.raises(ValueError, match="Codex declared gateway live result"):
        parse_codex_declared_gateway_live_result(serialized)


def test_historical_codex_codec_rejects_current_v3_schema_label() -> None:
    payload = json.loads(
        serialize_codex_declared_gateway_live_result(
            _passing_evidence(),
            runtime_binding=_runtime_binding(),
        )
    )
    payload["schema_version"] = "agent-memory-lab.codex-declared-gateways-refresh-live/v3"

    with pytest.raises(ValueError, match="Codex declared gateway live result"):
        parse_codex_declared_gateway_live_result(
            json.dumps(payload, sort_keys=True, separators=(",", ":")).encode() + b"\n"
        )


def test_duplicate_or_noncanonical_codex_live_evidence_is_rejected() -> None:
    with pytest.raises(ValueError, match="Codex declared gateway live result"):
        parse_codex_declared_gateway_live_result(b'{"check":"x","check":"x"}\n')

    serialized = serialize_codex_declared_gateway_live_result(
        _passing_evidence(),
        runtime_binding=_runtime_binding(),
    )
    with pytest.raises(ValueError, match="Codex declared gateway live result"):
        parse_codex_declared_gateway_live_result(b" " + serialized)


def test_historical_codex_v2_entrypoint_is_retired_before_live_side_effects(
    monkeypatch,
    capsys,
) -> None:
    monkeypatch.setattr(
        check,
        "run_interactive_check",
        lambda **_kwargs: (_ for _ in ()).throw(
            AssertionError("retired v2 entrypoint must not run the interactive check")
        ),
    )
    monkeypatch.setattr(
        check,
        "_resolve_current_live_runtime_binding",
        lambda: (_ for _ in ()).throw(
            AssertionError("retired v2 entrypoint must not resolve a live runtime")
        ),
    )

    assert check.main([check.LIVE_ACKNOWLEDGEMENT]) == 2

    assert json.loads(capsys.readouterr().out) == {
        "check": check.CHECK_NAME,
        "status": "blocked",
        "gate": check.HISTORICAL_RETIREMENT_GATE,
    }


def test_every_codex_wire_dataclass_has_one_explicit_fixed_field_allowlist() -> None:
    assert (
        tuple(field.name for field in fields(check.CodexDeclaredGatewaysEvidence))
        == wire.CODEX_DECLARED_GATEWAY_LIVE_EVIDENCE_FIELDS
    )
    assert set(wire._SERIALIZABLE_FIELDS) == {
        check.CodexDeclaredGatewaysEvidence,
        wire.ControlledDnsProbeEvidence,
        wire.AtomicGatewayAttemptEvidence,
        wire.AtomicGatewayAttemptPairEvidence,
        check.AttemptAgentPhaseClockEvidence,
        check.AttemptCloseEvidence,
        check.CodexEnvironmentCloseClockEvidence,
    }
    for value_type, allowed_fields in wire._SERIALIZABLE_FIELDS.items():
        assert tuple(field.name for field in fields(value_type)) == allowed_fields


def test_unbound_codex_live_artifact_is_rejected() -> None:
    legacy = wire._canonical_json(wire._json_value(_passing_evidence())) + b"\n"

    with pytest.raises(ValueError, match="Codex declared gateway live result"):
        parse_codex_declared_gateway_live_result(legacy)


def test_codex_serializer_requires_keyword_only_runtime_binding() -> None:
    with pytest.raises(TypeError):
        serialize_codex_declared_gateway_live_result(_passing_evidence())


def test_codex_entrypoint_binding_must_match_the_resolved_provider_image(
    monkeypatch,
) -> None:
    drifted = replace(
        _runtime_binding(),
        agent_image_content_id="sha256:" + "b" * 64,
    )
    monkeypatch.setattr(
        check,
        "_current_oauth_runtime_binding",
        lambda: drifted,
    )

    with pytest.raises(check.CodexDeclaredGatewaysRefreshCheckFailed) as error:
        check._build_current_live_runtime_binding(
            resolved_image_content_id=check.PINNED_IMAGE_CONTENT_ID,
            resolved_platform=check.PINNED_IMAGE_PLATFORM,
        )

    assert error.value.kind == "oauth_runtime_binding_mismatch"
