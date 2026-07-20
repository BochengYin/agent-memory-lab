from __future__ import annotations

import hashlib
import json
from dataclasses import fields, replace
from pathlib import Path

import pytest

from agent_memory_lab.cli import production_runtime as runtime_schema
from agent_memory_lab.cli.production_runtime_lock import (
    CoreV1Batch1ProductionRuntimeEvidence,
    _environment_pin,
    serialize_core_v1_batch_1_production_runtime_lock,
)
from agent_memory_lab.execution.oauth_feasibility_live_evidence.claude import (
    ClaudeCredentialConfinementEvidence,
    ClaudeCredentialRefreshEvidence,
    ClaudeOAuthRefreshEvidence,
    ClaudeOAuthRefreshEvidenceRejectionKind,
    ClaudeOAuthRefreshEvidenceValidationError,
    claude_oauth_refresh_evidence_payload,
    parse_claude_oauth_refresh_evidence_payload,
)
from agent_memory_lab.models.experiment import RuntimeContractPin
from tests.unit.test_production_runtime_lock_builder import (
    _complete_inputs,
    _passing_claude_evidence,
)
from tools.production_runtime_lock import builder


def _canonical_line(value: object) -> bytes:
    return (
        json.dumps(
            value,
            allow_nan=False,
            ensure_ascii=True,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        + b"\n"
    )


def _recommit_with_empty_evidence(serialized: bytes) -> bytes:
    payload = json.loads(serialized)
    payload["evidence"] = {}
    payload["canonical_evidence_sha256"] = hashlib.sha256(
        json.dumps(
            {
                "evidence": payload["evidence"],
                "runtime_binding": payload["runtime_binding"],
            },
            allow_nan=False,
            ensure_ascii=True,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    return _canonical_line(payload)


def _direct_serializer_evidence(
    tmp_path: Path,
    *,
    provider_key: str,
    provider_result: bytes,
) -> CoreV1Batch1ProductionRuntimeEvidence:
    tmp_path.mkdir()
    inputs = _complete_inputs(tmp_path)
    image_admission = builder._parse_image_admission(
        json.loads(inputs.production_image_admission_result.read_bytes())
    )
    image_lock = json.loads(inputs.production_image_lock.read_bytes())
    agent_request, evaluator_request = builder._build_image_requests(
        admission=image_admission,
        lock=image_lock,
        agent_manifest=json.loads(inputs.agent_image_admission_manifest.read_bytes()),
        evaluator_manifest=json.loads(inputs.evaluator_image_admission_manifest.read_bytes()),
    )
    return CoreV1Batch1ProductionRuntimeEvidence(
        claude_declared_gateway_result=(
            provider_result
            if provider_key == "claude-code"
            else inputs.claude_declared_gateway_result.read_bytes()
        ),
        codex_declared_gateway_result=(
            provider_result
            if provider_key == "codex"
            else inputs.codex_declared_gateway_result.read_bytes()
        ),
        provider_hook_live_result=(inputs.provider_hook_live_result.read_bytes()),
        oauth_feasibility_agent_image_content_id=(image_admission.agent_content_id),
        harness_source_sha256=image_lock["harness_source_sha256"],
        agent_image_request=agent_request,
        agent_image_content_id=image_admission.agent_content_id,
        evaluator_image_request=evaluator_request,
        evaluator_image_content_id=image_admission.evaluator_content_id,
        project_oauth_source=inputs.project_oauth_source,
    )


def _runtime_pin(value: dict[str, str]) -> RuntimeContractPin:
    return RuntimeContractPin(
        value["contract_id"],
        value["content_sha256"],
    )


def _rebind_environment_pin(
    lock: dict[str, object],
    pins: dict[str, str],
) -> None:
    runtime = lock["runtime"]
    assert isinstance(runtime, dict)
    environment = runtime["execution_environment"]
    assert isinstance(environment, dict)

    def pin_sequence(name: str) -> tuple[RuntimeContractPin, ...]:
        values = environment[name]
        assert isinstance(values, list)
        return tuple(_runtime_pin(value) for value in values)

    feasibility_pin_ids = environment["feasibility_pin_ids"]
    assert isinstance(feasibility_pin_ids, list)
    environment_pin = _environment_pin(
        model_contracts=pin_sequence("model_gateway_contracts"),
        oauth_contracts=pin_sequence("oauth_gateway_contracts"),
        gateway_profile_contracts=pin_sequence("gateway_profile_contracts"),
        attempt_policy_contracts=pin_sequence("attempt_gateway_policy_contracts"),
        bootstrap_policy_contracts=pin_sequence("oauth_bootstrap_gateway_policy_contracts"),
        credential_contracts=pin_sequence("credential_materialization_profiles"),
        project_oauth_source_profile=_runtime_pin(environment["project_oauth_source_profile"]),
        mount_profile=_runtime_pin(environment["mount_profile"]),
        hook_profile=_runtime_pin(environment["hook_relay_profile"]),
        tool_profile=_runtime_pin(environment["tool_mediator_profile"]),
        cleanup_profile=_runtime_pin(environment["cleanup_profile"]),
        feasibility_pins=tuple((pin_id, pins[pin_id]) for pin_id in feasibility_pin_ids),
    )
    environment["configuration_sha256"] = environment_pin
    pins["production-execution-environment"] = environment_pin


def test_claude_v4_separates_refresh_transitions_from_confinement() -> None:
    assert tuple(field.name for field in fields(ClaudeCredentialRefreshEvidence)) == (
        "credential_changed_by_forced_expiry",
        "credential_changed_by_provider_refresh",
        "refreshed_access_rotated",
        "refreshed_expiry_rotated",
        "refresh_token_rotated",
    )
    assert tuple(field.name for field in fields(ClaudeCredentialConfinementEvidence)) == (
        "noncredential_writable_roots_unchanged_during_forced_expiry",
        "agent_rootfs_read_only",
        "declared_writable_tmpfs_topology_exact",
        "host_mounts_absent",
        "noncredential_writable_roots_scan_completed",
        "noncredential_writable_roots_known_secret_exposure_detected",
    )


def test_claude_v4_has_one_top_level_confinement_record() -> None:
    field_names = tuple(field.name for field in fields(ClaudeOAuthRefreshEvidence))

    assert field_names.count("credential_confinement") == 1
    assert field_names.index("credential_confinement") == (
        field_names.index("credential_refresh") + 1
    )


def test_claude_v4_confinement_rejections_are_field_level_and_closed() -> None:
    assert {
        kind.value
        for kind in ClaudeOAuthRefreshEvidenceRejectionKind
        if "credential" in kind.value
        or "rootfs" in kind.value
        or "tmpfs" in kind.value
        or "host_mounts" in kind.value
    }.issuperset(
        {
            "credential_confinement_invalid",
            ("noncredential_writable_roots_unchanged_during_" "forced_expiry_false"),
            "agent_rootfs_read_only_false",
            "declared_writable_tmpfs_topology_exact_false",
            "host_mounts_absent_false",
            "noncredential_writable_roots_scan_completed_false",
            ("noncredential_writable_roots_known_secret_" "exposure_detected_true"),
        }
    )


@pytest.mark.parametrize(
    "field_name",
    tuple(field.name for field in fields(ClaudeCredentialConfinementEvidence)),
)
def test_claude_confinement_fields_require_exact_booleans(
    field_name: str,
) -> None:
    values = {field.name: True for field in fields(ClaudeCredentialConfinementEvidence)}
    values[field_name] = 1

    with pytest.raises(
        ValueError,
        match=f"{field_name} must be an exact boolean",
    ):
        ClaudeCredentialConfinementEvidence(**values)


@pytest.mark.parametrize(
    ("field_name", "invalid_value", "expected_kind"),
    (
        (
            "noncredential_writable_roots_unchanged_during_forced_expiry",
            False,
            (
                ClaudeOAuthRefreshEvidenceRejectionKind.NONCREDENTIAL_WRITABLE_ROOTS_UNCHANGED_DURING_FORCED_EXPIRY_FALSE
            ),
        ),
        (
            "agent_rootfs_read_only",
            False,
            ClaudeOAuthRefreshEvidenceRejectionKind.AGENT_ROOTFS_READ_ONLY_FALSE,
        ),
        (
            "declared_writable_tmpfs_topology_exact",
            False,
            (ClaudeOAuthRefreshEvidenceRejectionKind.DECLARED_WRITABLE_TMPFS_TOPOLOGY_EXACT_FALSE),
        ),
        (
            "host_mounts_absent",
            False,
            ClaudeOAuthRefreshEvidenceRejectionKind.HOST_MOUNTS_ABSENT_FALSE,
        ),
        (
            "noncredential_writable_roots_scan_completed",
            False,
            (
                ClaudeOAuthRefreshEvidenceRejectionKind.NONCREDENTIAL_WRITABLE_ROOTS_SCAN_COMPLETED_FALSE
            ),
        ),
        (
            ("noncredential_writable_roots_known_secret_" "exposure_detected"),
            True,
            (
                ClaudeOAuthRefreshEvidenceRejectionKind.NONCREDENTIAL_WRITABLE_ROOTS_KNOWN_SECRET_EXPOSURE_DETECTED_TRUE
            ),
        ),
    ),
)
def test_claude_confinement_failure_has_one_field_level_rejection(
    field_name: str,
    invalid_value: bool,
    expected_kind: ClaudeOAuthRefreshEvidenceRejectionKind,
) -> None:
    evidence = _passing_claude_evidence()
    confinement = replace(
        evidence.credential_confinement,
        **{field_name: invalid_value},
    )

    with pytest.raises(ClaudeOAuthRefreshEvidenceValidationError) as raised:
        claude_oauth_refresh_evidence_payload(replace(evidence, credential_confinement=confinement))

    assert raised.value.kind is expected_kind


def test_claude_confinement_rejects_the_wrong_record_type() -> None:
    evidence = replace(
        _passing_claude_evidence(),
        credential_confinement=object(),  # type: ignore[arg-type]
    )

    with pytest.raises(ClaudeOAuthRefreshEvidenceValidationError) as raised:
        claude_oauth_refresh_evidence_payload(evidence)

    assert (
        raised.value.kind is ClaudeOAuthRefreshEvidenceRejectionKind.CREDENTIAL_CONFINEMENT_INVALID
    )


def test_claude_v4_payload_round_trips_without_the_legacy_root_field() -> None:
    evidence = _passing_claude_evidence()

    payload = claude_oauth_refresh_evidence_payload(evidence)

    assert "outside_writable_roots_unchanged" not in payload["credential_refresh"]
    assert set(payload["credential_confinement"]) == {
        field.name for field in fields(ClaudeCredentialConfinementEvidence)
    }
    assert parse_claude_oauth_refresh_evidence_payload(payload) == evidence


def test_claude_v4_parser_rejects_the_legacy_root_field() -> None:
    payload = claude_oauth_refresh_evidence_payload(_passing_claude_evidence())
    payload["credential_refresh"]["outside_writable_roots_unchanged"] = True

    with pytest.raises(
        ValueError,
        match="Claude evidence has an unexpected schema",
    ):
        parse_claude_oauth_refresh_evidence_payload(payload)


@pytest.mark.parametrize(
    "field_name",
    ("subscription_type_present", "client_id_present"),
)
def test_claude_passing_evidence_retains_observational_credential_fields(
    field_name: str,
) -> None:
    evidence = _passing_claude_evidence()
    credential_state = replace(
        evidence.initial_credential_state,
        **{field_name: False},
    )
    evidence = replace(
        evidence,
        initial_credential_state=credential_state,
    )

    payload = claude_oauth_refresh_evidence_payload(evidence)
    serialized_credential_state = payload["initial_credential_state"]

    assert isinstance(serialized_credential_state, dict)
    assert serialized_credential_state[field_name] is False
    assert parse_claude_oauth_refresh_evidence_payload(payload) == evidence


@pytest.mark.parametrize(
    "field_name",
    (
        "access_present",
        "refresh_present",
        "expiry_present",
        "scopes_present",
    ),
)
def test_claude_passing_evidence_requires_credential_material_fields(
    field_name: str,
) -> None:
    evidence = _passing_claude_evidence()
    credential_state = replace(
        evidence.initial_credential_state,
        **{field_name: False},
    )
    evidence = replace(
        evidence,
        initial_credential_state=credential_state,
    )

    with pytest.raises(
        ValueError,
        match="initial credential evidence is incomplete",
    ):
        claude_oauth_refresh_evidence_payload(evidence)


@pytest.mark.parametrize("provider_key", ("claude-code", "codex"))
def test_serializer_rejects_committed_empty_provider_evidence(
    tmp_path: Path,
    provider_key: str,
) -> None:
    inputs = _complete_inputs(tmp_path)
    source_path = (
        inputs.claude_declared_gateway_result
        if provider_key == "claude-code"
        else inputs.codex_declared_gateway_result
    )
    empty_provider = _recommit_with_empty_evidence(source_path.read_bytes())
    evidence = _direct_serializer_evidence(
        tmp_path / "serializer",
        provider_key=provider_key,
        provider_result=empty_provider,
    )

    with pytest.raises(ValueError):
        serialize_core_v1_batch_1_production_runtime_lock(evidence)


@pytest.mark.parametrize(
    ("provider_key", "pin_id"),
    (
        (
            "claude-code",
            "claude-declared-gateways-oauth-refresh",
        ),
        ("codex", "codex-declared-gateways-oauth-refresh"),
    ),
)
def test_loader_rejects_empty_provider_evidence_with_updated_pins(
    tmp_path: Path,
    provider_key: str,
    pin_id: str,
) -> None:
    lock = json.loads(builder.build_core_v1_batch_1_runtime_lock(_complete_inputs(tmp_path)))
    pins = {entry["pin_id"]: entry["content_sha256"] for entry in lock["required_pins"]}
    runtime = lock["runtime"]
    empty_provider = _recommit_with_empty_evidence(
        _canonical_line(runtime["oauth_feasibility_live_results"][provider_key])
    )
    runtime["oauth_feasibility_live_results"][provider_key] = json.loads(empty_provider)
    pins[pin_id] = hashlib.sha256(empty_provider).hexdigest()
    _rebind_environment_pin(lock, pins)

    with pytest.raises(ValueError):
        runtime_schema._parse_locked_runtime(runtime, dict(pins))


def test_loader_rejects_claude_v3_with_updated_pins(
    tmp_path: Path,
) -> None:
    lock = json.loads(builder.build_core_v1_batch_1_runtime_lock(_complete_inputs(tmp_path)))
    pins = {entry["pin_id"]: entry["content_sha256"] for entry in lock["required_pins"]}
    runtime = lock["runtime"]
    claude = runtime["oauth_feasibility_live_results"]["claude-code"]
    claude["schema_version"] = "agent-memory-lab.claude-oauth-refresh-live/v3"
    serialized = _canonical_line(claude)
    pins["claude-declared-gateways-oauth-refresh"] = hashlib.sha256(serialized).hexdigest()
    _rebind_environment_pin(lock, pins)

    with pytest.raises(ValueError):
        runtime_schema._parse_locked_runtime(runtime, dict(pins))
