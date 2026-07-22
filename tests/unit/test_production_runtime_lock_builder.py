from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from pathlib import Path

import pytest

from agent_memory_lab.authentication import AgentProvider
from agent_memory_lab.cli import production_runtime as runtime_schema
from agent_memory_lab.cli.oauth_feasibility_binding import (
    oauth_feasibility_runtime_binding_payload,
)
from agent_memory_lab.cli.production_runtime import (
    ProductionRuntimeGate,
    ProductionRuntimeGateError,
    load_production_formal_runtime,
)
from agent_memory_lab.cli.production_runtime_lock import _model_pin
from agent_memory_lab.execution.container_image_admission import (
    _inspect_and_admit_container_image,
)
from agent_memory_lab.execution.provider_hook_live_evidence import (
    parse_provider_hook_live_result,
)
from agent_memory_lab.experiment_orchestrator.plan_experiment import plan_experiment
from agent_memory_lab.implementations.agents.codex.declared_gateway import (
    CODEX_DECLARED_GATEWAY_INVOCATION_PROFILE_CONTENT_SHA256,
)
from agent_memory_lab.implementations.authentication.project_oauth_source_runtime import (
    build_project_oauth_source_runtime_configuration,
    parse_project_oauth_source_runtime_configuration,
    project_oauth_source_runtime_configuration_payload,
)
from agent_memory_lab.model_gateway import PRODUCTION_GATEWAY_SIDECAR_SOURCE_SHA256
from agent_memory_lab.models.experiment import RuntimeContractPin
from tests.feasibility import test_claude_oauth_execution as claude_fixtures
from tests.feasibility.test_claude_ready_reuse_live_evidence import (
    _bound_evidence as passing_claude_ready_evidence,
)
from tests.feasibility.test_codex_ready_reuse_live_evidence import (
    _bound_evidence as passing_codex_ready_evidence,
)
from tests.feasibility.test_provider_native_hook_live_runner import _drivers
from tests.integration.test_production_runtime_composition import _AdmissionRunner
from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh.oauth_execution import (  # noqa: E501
    execute_claude_oauth_refresh_check,
)
from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh.ready_reuse_live_evidence import (  # noqa: E501
    serialize_claude_ready_reuse_live_result,
)
from tools.feasibility_checks.container_execution_codex_declared_gateways_refresh.ready_reuse_live_evidence import (  # noqa: E501
    serialize_codex_ready_reuse_live_result,
)
from tools.feasibility_checks.container_execution_hook_init_only import live_runner
from tools.production_runtime_image.admission import (
    SCHEMA_VERSION as IMAGE_ADMISSION_SCHEMA_VERSION,
)
from tools.production_runtime_lock import (
    CoreV1Batch1RuntimeLockInputs,
    ProductionRuntimeLockBuildError,
    ProductionRuntimeLockGate,
    build_core_v1_batch_1_runtime_lock,
    builder,
    oauth_binding as oauth_binding_module,
    validate_core_v1_batch_1_runtime_lock,
)
from tools.production_runtime_lock.oauth_binding import (
    build_current_oauth_feasibility_runtime_binding,
)

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
PRODUCTION_IMAGE_ROOT = REPOSITORY_ROOT / "tools" / "production_runtime_image"
PLAN_MANIFEST = REPOSITORY_ROOT / "experiment_plans" / "core-v1" / "batch-1-preflight-proposal.yaml"
SUITE_MANIFEST = (
    REPOSITORY_ROOT
    / "benchmarks"
    / "coding_agent_memory_continuity"
    / "suites"
    / "core-v1"
    / "suite.yaml"
)
SCENARIO_STORE = (
    REPOSITORY_ROOT / "benchmarks" / "coding_agent_memory_continuity" / "repository_scenarios"
)
PROJECT_OAUTH_SOURCE = build_project_oauth_source_runtime_configuration(
    helper_executable=Path(
        "/Users/test/.agent-memory-lab/oauth/bin/" "agent-memory-lab-oauth-keychain"
    ),
    helper_content_sha256="9" * 64,
    lock_root=Path("/Users/test/.agent-memory-lab/oauth/locks"),
)


def _allow_stale_image_lock_for_contract_test(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    locked = json.loads((PRODUCTION_IMAGE_ROOT / "production-image.lock.json").read_bytes())[
        "harness_source_sha256"
    ]
    monkeypatch.setattr(
        oauth_binding_module,
        "compute_harness_source_sha256",
        lambda: locked,
    )
    monkeypatch.setattr(
        builder,
        "compute_harness_source_sha256",
        lambda: locked,
    )


def _canonical_line(value: object) -> bytes:
    return (
        json.dumps(
            value,
            allow_nan=False,
            ensure_ascii=True,
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
        + b"\n"
    )


def _passing_claude_evidence():
    clock = claude_fixtures._Clock()
    return execute_claude_oauth_refresh_check(
        claude_fixtures._plan(claude_fixtures._confirmed_gates()),
        claude_fixtures._Capabilities(clock),
        clock=clock,
    )


def _passing_claude_bytes() -> bytes:
    return serialize_claude_ready_reuse_live_result(
        passing_claude_ready_evidence(PROJECT_OAUTH_SOURCE),
        runtime_binding=build_current_oauth_feasibility_runtime_binding(
            AgentProvider.CLAUDE_CODE,
            project_oauth_source=PROJECT_OAUTH_SOURCE,
        ),
    )


def _passing_codex_bytes() -> bytes:
    return serialize_codex_ready_reuse_live_result(
        passing_codex_ready_evidence(PROJECT_OAUTH_SOURCE),
        runtime_binding=build_current_oauth_feasibility_runtime_binding(
            AgentProvider.CODEX,
            project_oauth_source=PROJECT_OAUTH_SOURCE,
        ),
    )


def _production_hook_bytes(agent_content_id: str) -> bytes:
    payload, exit_code = live_runner.run_acknowledged(_drivers(PROJECT_OAUTH_SOURCE))
    assert exit_code == 0
    for strategy in payload["provider_evidence"]:
        strategy["resolved_image_content_id"] = agent_content_id
        evidence_without_hash = dict(strategy)
        del evidence_without_hash["canonical_evidence_sha256"]
        strategy["canonical_evidence_sha256"] = hashlib.sha256(
            json.dumps(
                evidence_without_hash,
                sort_keys=True,
                separators=(",", ":"),
            ).encode()
        ).hexdigest()
    serialized = _canonical_line(payload)
    parse_provider_hook_live_result(serialized.removesuffix(b"\n"))
    return serialized


def _complete_inputs(tmp_path: Path) -> CoreV1Batch1RuntimeLockInputs:
    image_lock = json.loads((PRODUCTION_IMAGE_ROOT / "production-image.lock.json").read_bytes())
    agent_content_id = image_lock["image_content_id"]
    evaluator_content_id = image_lock["evaluator_image_content_id"]
    files = {
        "claude.json": _passing_claude_bytes(),
        "codex.json": _passing_codex_bytes(),
        "hooks.json": _production_hook_bytes(agent_content_id),
        "images.json": _canonical_line(
            {
                "schema_version": IMAGE_ADMISSION_SCHEMA_VERSION,
                "agent_image_reference": (f"agent-memory-lab-runtime@{agent_content_id}"),
                "agent_image_content_id": agent_content_id,
                "evaluator_image_reference": (f"agent-memory-lab-evaluator@{evaluator_content_id}"),
                "evaluator_image_content_id": evaluator_content_id,
                "platform": image_lock["target_platform"],
                "agent_node_version": "v24.15.0",
                "evaluator_node_not_installed": True,
            }
        ),
    }
    paths: dict[str, Path] = {}
    for name, content in files.items():
        path = tmp_path / name
        path.write_bytes(content)
        paths[name] = path
    return CoreV1Batch1RuntimeLockInputs(
        claude_declared_gateway_result=paths["claude.json"],
        codex_declared_gateway_result=paths["codex.json"],
        provider_hook_live_result=paths["hooks.json"],
        production_image_admission_result=paths["images.json"],
        production_image_lock=(PRODUCTION_IMAGE_ROOT / "production-image.lock.json"),
        agent_image_admission_manifest=(PRODUCTION_IMAGE_ROOT / "agent-image-admission.json"),
        evaluator_image_admission_manifest=(
            PRODUCTION_IMAGE_ROOT / "evaluator-image-admission.json"
        ),
        project_oauth_source=PROJECT_OAUTH_SOURCE,
    )


def test_codex_model_pin_binds_exact_declared_gateway_invocation_profile() -> None:
    evidence = parse_provider_hook_live_result(
        _production_hook_bytes("sha256:" + "a" * 64).removesuffix(b"\n")
    )
    codex = next(provider for provider in evidence.providers if provider.provider_id == "codex")
    expected_payload = {
        "declared_gateway_invocation_profile_content_sha256": (
            CODEX_DECLARED_GATEWAY_INVOCATION_PROFILE_CONTENT_SHA256
        ),
        "model_request_parameters": [
            {"name": value.name, "value": value.value} for value in codex.model_request_parameters
        ],
        "native_hook_contract_version": codex.native_hook_contract_version,
        "provider_id": codex.provider_id,
        "requested_model_id": codex.requested_model_id,
        "resolved_model_id": codex.resolved_model_id,
        "strategy_evidence_sha256": list(codex.strategy_evidence_sha256),
    }

    assert (
        _model_pin(codex)
        == hashlib.sha256(
            json.dumps(
                expected_payload,
                allow_nan=False,
                ensure_ascii=True,
                sort_keys=True,
                separators=(",", ":"),
            ).encode()
        ).hexdigest()
    )


def _claude_only_inputs(
    tmp_path: Path,
    claude_bytes: bytes,
) -> CoreV1Batch1RuntimeLockInputs:
    claude = tmp_path / "claude.json"
    claude.write_bytes(claude_bytes)
    missing = tmp_path / "not-reached.json"
    return CoreV1Batch1RuntimeLockInputs(
        claude_declared_gateway_result=claude,
        codex_declared_gateway_result=missing,
        provider_hook_live_result=missing,
        production_image_admission_result=missing,
        production_image_lock=missing,
        agent_image_admission_manifest=missing,
        evaluator_image_admission_manifest=missing,
        project_oauth_source=PROJECT_OAUTH_SOURCE,
    )


def test_runtime_lock_binds_the_reusable_project_oauth_source_and_no_ui(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _allow_stale_image_lock_for_contract_test(monkeypatch)
    inputs = _complete_inputs(tmp_path)

    serialized = build_core_v1_batch_1_runtime_lock(inputs)
    lock = json.loads(serialized)
    runtime = lock["runtime"]
    source = parse_project_oauth_source_runtime_configuration(runtime["project_oauth_source"])

    assert lock["schema_version"] == ("agent-memory-lab.production-runtime-lock/v3")
    assert source == PROJECT_OAUTH_SOURCE
    assert runtime["execution_environment"]["project_oauth_source_profile"] == {
        "contract_id": PROJECT_OAUTH_SOURCE.profile.contract_id,
        "content_sha256": PROJECT_OAUTH_SOURCE.profile.content_sha256,
    }
    assert {profile["bootstrap_method"] for profile in runtime["gateway_profiles"]} == {
        "approved_project_oauth_source"
    }
    assert {
        profile["credential_materialization_profile_contract_id"]
        for profile in runtime["gateway_profiles"]
    } == {profile.contract_id for profile in PROJECT_OAUTH_SOURCE.materialization_profiles}
    assert "official_oauth_user_interaction" not in serialized.decode("utf-8")


def test_runtime_lock_rejects_rehashed_hook_lifecycle_for_another_source_profile(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _allow_stale_image_lock_for_contract_test(monkeypatch)
    inputs = _complete_inputs(tmp_path)
    payload = json.loads(inputs.provider_hook_live_result.read_bytes())
    lifecycle = payload["project_oauth_source_evidence"][0]
    lifecycle["source_runtime_profile"]["content_sha256"] = "8" * 64
    lifecycle_without_hash = dict(lifecycle)
    del lifecycle_without_hash["canonical_evidence_sha256"]
    lifecycle["canonical_evidence_sha256"] = hashlib.sha256(
        json.dumps(
            lifecycle_without_hash,
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()
    inputs.provider_hook_live_result.write_bytes(_canonical_line(payload))

    with pytest.raises(ProductionRuntimeLockBuildError) as raised:
        build_core_v1_batch_1_runtime_lock(inputs)

    assert raised.value.gate is ProductionRuntimeLockGate.EVIDENCE_INCONSISTENT
    assert "provider-native-hook-live-result" in raised.value.evidence_ids


@pytest.mark.parametrize(
    "mutated_digest",
    (
        None,
        "899dca84d594d67b1a7e6146a6d0c3eac765d74be0b34ec6558244010a20a4be",
        "0" * 64,
    ),
)
def test_runtime_lock_rejects_hook_evidence_for_missing_or_stale_gateway_program(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mutated_digest: str | None,
) -> None:
    _allow_stale_image_lock_for_contract_test(monkeypatch)
    inputs = _complete_inputs(tmp_path)
    payload = json.loads(inputs.provider_hook_live_result.read_bytes())
    assert payload["production_gateway_sidecar_source_sha256"] == (
        PRODUCTION_GATEWAY_SIDECAR_SOURCE_SHA256
    )
    if mutated_digest is None:
        del payload["production_gateway_sidecar_source_sha256"]
    else:
        payload["production_gateway_sidecar_source_sha256"] = mutated_digest
    inputs.provider_hook_live_result.write_bytes(_canonical_line(payload))

    with pytest.raises(ProductionRuntimeLockBuildError) as raised:
        build_core_v1_batch_1_runtime_lock(inputs)

    assert raised.value.gate is ProductionRuntimeLockGate.EVIDENCE_INVALID
    assert raised.value.evidence_ids == ("provider-native-hook-live-result",)


@pytest.mark.parametrize(
    "alias",
    (
        "project_oauth_source_profile",
        "reusable_oauth_source",
        "official_oauth_user_interaction",
    ),
)
def test_runtime_lock_parser_rejects_project_source_aliases(
    tmp_path: Path,
    alias: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _allow_stale_image_lock_for_contract_test(monkeypatch)
    inputs = _complete_inputs(tmp_path)
    lock = json.loads(build_core_v1_batch_1_runtime_lock(inputs))
    runtime = lock["runtime"]
    runtime[alias] = runtime["project_oauth_source"]

    with pytest.raises(ValueError):
        runtime_schema._parse_locked_runtime(
            runtime,
            {entry["pin_id"]: entry["content_sha256"] for entry in lock["required_pins"]},
        )


def test_runtime_lock_parser_rejects_a_valid_but_unpinned_helper_binary(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _allow_stale_image_lock_for_contract_test(monkeypatch)
    lock = json.loads(build_core_v1_batch_1_runtime_lock(_complete_inputs(tmp_path)))
    runtime = lock["runtime"]
    runtime["project_oauth_source"] = project_oauth_source_runtime_configuration_payload(
        build_project_oauth_source_runtime_configuration(
            helper_executable=PROJECT_OAUTH_SOURCE.helper_executable,
            helper_content_sha256="8" * 64,
            lock_root=PROJECT_OAUTH_SOURCE.lock_root,
        )
    )

    with pytest.raises(
        ValueError,
        match="project OAuth source pin differs",
    ):
        runtime_schema._parse_locked_runtime(
            runtime,
            {entry["pin_id"]: entry["content_sha256"] for entry in lock["required_pins"]},
        )


def test_current_claude_v1_summary_keeps_its_specific_gate_open(
    tmp_path: Path,
) -> None:
    inputs = _claude_only_inputs(
        tmp_path,
        _canonical_line(
            {
                "schema_version": "agent-memory-lab.claude-oauth-refresh-live/v1",
                "check": "container_execution_claude_declared_gateways_refresh",
                "status": "passed",
            }
        ),
    )

    with pytest.raises(ProductionRuntimeLockBuildError) as raised:
        build_core_v1_batch_1_runtime_lock(inputs)

    assert raised.value.gate is ProductionRuntimeLockGate.CLAUDE_EVIDENCE_SCHEMA_INSUFFICIENT
    assert raised.value.evidence_ids == ("claude-declared-gateways-oauth-refresh",)


def test_claude_v3_evidence_keeps_the_schema_gate_open(
    tmp_path: Path,
) -> None:
    inputs = _claude_only_inputs(
        tmp_path,
        _canonical_line(
            {
                "schema_version": ("agent-memory-lab.claude-oauth-refresh-live/v3"),
                "check": ("container_execution_claude_declared_gateways_refresh"),
                "status": "passed",
            }
        ),
    )

    with pytest.raises(ProductionRuntimeLockBuildError) as raised:
        build_core_v1_batch_1_runtime_lock(inputs)

    assert raised.value.gate is ProductionRuntimeLockGate.CLAUDE_EVIDENCE_SCHEMA_INSUFFICIENT
    assert raised.value.evidence_ids == ("claude-declared-gateways-oauth-refresh",)


def test_duplicate_evidence_fields_fail_before_schema_interpretation(
    tmp_path: Path,
) -> None:
    inputs = _claude_only_inputs(
        tmp_path,
        b'{"schema_version":"x","schema_version":"x"}\n',
    )

    with pytest.raises(ProductionRuntimeLockBuildError) as raised:
        build_core_v1_batch_1_runtime_lock(inputs)

    assert raised.value.gate is ProductionRuntimeLockGate.EVIDENCE_INVALID
    assert raised.value.evidence_ids == ("claude-declared-gateways-oauth-refresh",)


def test_noncanonical_evidence_bytes_are_not_silently_normalized(
    tmp_path: Path,
) -> None:
    inputs = _claude_only_inputs(
        tmp_path,
        b'{ "schema_version": "agent-memory-lab.claude-oauth-refresh-live/v1" }\n',
    )

    with pytest.raises(ProductionRuntimeLockBuildError) as raised:
        build_core_v1_batch_1_runtime_lock(inputs)

    assert raised.value.gate is ProductionRuntimeLockGate.EVIDENCE_NOT_CANONICAL
    assert raised.value.evidence_ids == ("claude-declared-gateways-oauth-refresh",)


def test_complete_v4_claude_evidence_is_rejected_as_historical(
    tmp_path: Path,
) -> None:
    payload = json.loads(_passing_claude_bytes())
    payload["schema_version"] = "agent-memory-lab.claude-oauth-refresh-live/v4"
    inputs = _claude_only_inputs(tmp_path, _canonical_line(payload))

    with pytest.raises(ProductionRuntimeLockBuildError) as raised:
        build_core_v1_batch_1_runtime_lock(inputs)

    assert raised.value.gate is ProductionRuntimeLockGate.CLAUDE_EVIDENCE_SCHEMA_INSUFFICIENT
    assert raised.value.evidence_ids == ("claude-declared-gateways-oauth-refresh",)


def test_image_admission_v1_binds_reference_digest_to_the_locked_content_id(
    tmp_path: Path,
) -> None:
    inputs = _complete_inputs(tmp_path)
    payload = json.loads(inputs.production_image_admission_result.read_bytes())
    payload["agent_image_reference"] = "agent-memory-lab-runtime@sha256:" + "0" * 64
    inputs.production_image_admission_result.write_bytes(_canonical_line(payload))

    with pytest.raises(ProductionRuntimeLockBuildError) as raised:
        build_core_v1_batch_1_runtime_lock(inputs)

    assert raised.value.gate is ProductionRuntimeLockGate.EVIDENCE_INCONSISTENT
    assert raised.value.evidence_ids == (
        "production-agent-image",
        "production-evaluator-image",
    )


def test_stale_production_image_source_closure_fails_closed(
    tmp_path: Path,
) -> None:
    inputs = _complete_inputs(tmp_path)
    stale_lock = json.loads(inputs.production_image_lock.read_bytes())
    stale_lock["harness_source_sha256"] = "0" * 64
    stale_lock_path = tmp_path / "stale-production-image.lock.json"
    stale_lock_path.write_bytes(_canonical_line(stale_lock))

    with pytest.raises(ProductionRuntimeLockBuildError) as raised:
        build_core_v1_batch_1_runtime_lock(replace(inputs, production_image_lock=stale_lock_path))

    assert raised.value.gate is ProductionRuntimeLockGate.EVIDENCE_INCONSISTENT
    assert raised.value.evidence_ids == ("production-image-lock",)


def test_provider_hook_topology_image_must_match_admitted_agent_image(
    tmp_path: Path,
) -> None:
    inputs = _complete_inputs(tmp_path)
    payload = json.loads(inputs.provider_hook_live_result.read_bytes())
    for strategy in payload["provider_evidence"]:
        strategy["resolved_image_content_id"] = "sha256:" + "f" * 64
        evidence_without_hash = dict(strategy)
        del evidence_without_hash["canonical_evidence_sha256"]
        strategy["canonical_evidence_sha256"] = hashlib.sha256(
            json.dumps(
                evidence_without_hash,
                sort_keys=True,
                separators=(",", ":"),
            ).encode()
        ).hexdigest()
    inputs.provider_hook_live_result.write_bytes(_canonical_line(payload))

    with pytest.raises(ProductionRuntimeLockBuildError) as raised:
        build_core_v1_batch_1_runtime_lock(inputs)

    assert raised.value.gate is ProductionRuntimeLockGate.EVIDENCE_INCONSISTENT
    assert "provider-native-hook-live-result" in raised.value.evidence_ids
    assert "production-agent-image" in raised.value.evidence_ids


@pytest.mark.parametrize(
    ("provider", "expected_evidence_id"),
    (
        (
            AgentProvider.CLAUDE_CODE,
            "claude-declared-gateways-oauth-refresh",
        ),
        (
            AgentProvider.CODEX,
            "codex-declared-gateways-oauth-refresh",
        ),
    ),
)
def test_runtime_lock_rejects_legacy_unbound_oauth_evidence(
    tmp_path: Path,
    provider: AgentProvider,
    expected_evidence_id: str,
) -> None:
    inputs = _complete_inputs(tmp_path)
    path = (
        inputs.claude_declared_gateway_result
        if provider is AgentProvider.CLAUDE_CODE
        else inputs.codex_declared_gateway_result
    )
    legacy = json.loads(path.read_bytes())
    del legacy["runtime_binding"]
    legacy["canonical_evidence_sha256"] = hashlib.sha256(
        json.dumps(
            legacy["evidence"],
            allow_nan=False,
            ensure_ascii=True,
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()
    path.write_bytes(_canonical_line(legacy))

    with pytest.raises(ProductionRuntimeLockBuildError) as raised:
        build_core_v1_batch_1_runtime_lock(inputs)

    assert raised.value.gate is ProductionRuntimeLockGate.EVIDENCE_INVALID
    assert raised.value.evidence_ids == (expected_evidence_id,)


def _write_drifted_oauth_evidence(
    inputs: CoreV1Batch1RuntimeLockInputs,
    *,
    provider: AgentProvider,
    field: str,
) -> None:
    binding = build_current_oauth_feasibility_runtime_binding(
        provider,
        project_oauth_source=PROJECT_OAUTH_SOURCE,
    )
    if field == "harness_source_sha256":
        drifted = replace(binding, harness_source_sha256="0" * 64)
    elif field == "agent_image_content_id":
        drifted = replace(
            binding,
            agent_image_content_id="sha256:" + "0" * 64,
        )
    elif field == "platform":
        drifted = replace(binding, platform="linux/amd64")
    elif field == "cli_version":
        drifted = replace(binding, cli_version=binding.cli_version + "-drift")
    elif field == "cli_executable_path":
        drifted = replace(
            binding,
            cli_executable_path=binding.cli_executable_path.with_name(
                binding.cli_executable_path.name + "-drift"
            ),
        )
    elif field in {
        "gateway_contract_id",
        "gateway_contract_hash",
        "credential_contract_id",
        "credential_contract_hash",
    }:
        attribute = (
            "gateway_feasibility_contract"
            if field.startswith("gateway_")
            else "credential_materialization_profile"
        )
        current = getattr(binding, attribute)
        changed = (
            RuntimeContractPin(
                current.contract_id + "-drift",
                current.content_sha256,
            )
            if field.endswith("_id")
            else RuntimeContractPin(current.contract_id, "0" * 64)
        )
        drifted = replace(binding, **{attribute: changed})
    else:
        raise AssertionError(f"unsupported drift field: {field}")

    path = (
        inputs.claude_declared_gateway_result
        if provider is AgentProvider.CLAUDE_CODE
        else inputs.codex_declared_gateway_result
    )
    envelope = json.loads(path.read_bytes())
    envelope["runtime_binding"] = oauth_feasibility_runtime_binding_payload(drifted)
    path.write_bytes(_recommit_oauth_envelope(envelope))


@pytest.mark.parametrize(
    "field",
    (
        "harness_source_sha256",
        "agent_image_content_id",
        "platform",
        "cli_version",
        "cli_executable_path",
        "gateway_contract_id",
        "gateway_contract_hash",
        "credential_contract_id",
        "credential_contract_hash",
    ),
)
@pytest.mark.parametrize(
    "provider",
    (AgentProvider.CLAUDE_CODE, AgentProvider.CODEX),
)
def test_runtime_lock_rejects_shape_valid_oauth_runtime_binding_drift(
    tmp_path: Path,
    provider: AgentProvider,
    field: str,
) -> None:
    inputs = _complete_inputs(tmp_path)
    _write_drifted_oauth_evidence(
        inputs,
        provider=provider,
        field=field,
    )

    with pytest.raises(ProductionRuntimeLockBuildError) as raised:
        build_core_v1_batch_1_runtime_lock(inputs)

    expected_evidence_id = (
        "claude-declared-gateways-oauth-refresh"
        if provider is AgentProvider.CLAUDE_CODE
        else "codex-declared-gateways-oauth-refresh"
    )
    if field.startswith("credential_") or (
        provider is AgentProvider.CODEX and field == "agent_image_content_id"
    ):
        assert raised.value.gate is ProductionRuntimeLockGate.EVIDENCE_INVALID
        assert raised.value.evidence_ids == (expected_evidence_id,)
    else:
        assert raised.value.gate is ProductionRuntimeLockGate.EVIDENCE_INCONSISTENT
        assert expected_evidence_id in raised.value.evidence_ids
        assert "production-image-lock" in raised.value.evidence_ids


def _recommit_oauth_envelope(payload: dict[str, object]) -> bytes:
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
        ).encode()
    ).hexdigest()
    return _canonical_line(payload)


@pytest.mark.parametrize(
    ("provider", "field", "value", "expected_evidence_id"),
    (
        (
            AgentProvider.CLAUDE_CODE,
            "cli_id",
            "codex",
            "claude-declared-gateways-oauth-refresh",
        ),
        (
            AgentProvider.CODEX,
            "cli_id",
            "claude",
            "codex-declared-gateways-oauth-refresh",
        ),
        (
            AgentProvider.CLAUDE_CODE,
            "provider",
            "codex",
            "claude-declared-gateways-oauth-refresh",
        ),
        (
            AgentProvider.CODEX,
            "coding_agent_id",
            "claude-code",
            "codex-declared-gateways-oauth-refresh",
        ),
    ),
)
def test_runtime_lock_rejects_structurally_invalid_oauth_identity_drift(
    tmp_path: Path,
    provider: AgentProvider,
    field: str,
    value: str,
    expected_evidence_id: str,
) -> None:
    inputs = _complete_inputs(tmp_path)
    path = (
        inputs.claude_declared_gateway_result
        if provider is AgentProvider.CLAUDE_CODE
        else inputs.codex_declared_gateway_result
    )
    payload = json.loads(path.read_bytes())
    payload["runtime_binding"][field] = value
    path.write_bytes(_recommit_oauth_envelope(payload))

    with pytest.raises(ProductionRuntimeLockBuildError) as raised:
        build_core_v1_batch_1_runtime_lock(inputs)

    assert raised.value.gate is ProductionRuntimeLockGate.EVIDENCE_INVALID
    assert raised.value.evidence_ids == (expected_evidence_id,)


@pytest.mark.parametrize(
    ("provider", "expected_evidence_id"),
    (
        (
            AgentProvider.CLAUDE_CODE,
            "claude-declared-gateways-oauth-refresh",
        ),
        (
            AgentProvider.CODEX,
            "codex-declared-gateways-oauth-refresh",
        ),
    ),
)
def test_runtime_lock_rejects_cross_provider_oauth_binding_swap(
    tmp_path: Path,
    provider: AgentProvider,
    expected_evidence_id: str,
) -> None:
    inputs = _complete_inputs(tmp_path)
    claude_payload = json.loads(inputs.claude_declared_gateway_result.read_bytes())
    codex_payload = json.loads(inputs.codex_declared_gateway_result.read_bytes())
    target_path, swapped_binding = (
        (
            inputs.claude_declared_gateway_result,
            codex_payload["runtime_binding"],
        )
        if provider is AgentProvider.CLAUDE_CODE
        else (
            inputs.codex_declared_gateway_result,
            claude_payload["runtime_binding"],
        )
    )
    target_payload = claude_payload if provider is AgentProvider.CLAUDE_CODE else codex_payload
    target_payload["runtime_binding"] = swapped_binding
    target_path.write_bytes(_recommit_oauth_envelope(target_payload))

    with pytest.raises(ProductionRuntimeLockBuildError) as raised:
        build_core_v1_batch_1_runtime_lock(inputs)

    assert raised.value.gate is ProductionRuntimeLockGate.EVIDENCE_INVALID
    assert raised.value.evidence_ids == (expected_evidence_id,)


def test_complete_bound_evidence_builds_one_deterministic_loader_accepted_lock(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    inputs = _complete_inputs(tmp_path)

    first = build_core_v1_batch_1_runtime_lock(inputs)
    second = build_core_v1_batch_1_runtime_lock(inputs)

    assert first == second
    assert first.endswith(b"\n")
    validate_core_v1_batch_1_runtime_lock(first, inputs)
    lock = json.loads(first)
    assert [entry["pin_id"] for entry in lock["required_pins"]] == [
        "claude-declared-gateways-oauth-refresh",
        "claude-model-configuration",
        "claude-provider-native-hook-cadence-effect",
        "codex-declared-gateways-oauth-refresh",
        "codex-model-configuration",
        "codex-provider-native-hook-cadence-effect",
        "production-agent-image",
        "production-credential-materializer-evidence",
        "production-declared-gateway-image",
        "production-declared-gateway-profile",
        "production-evaluator-image",
        "production-execution-environment",
        "production-project-oauth-source",
    ]
    assert [entry["coding_agent_id"] for entry in lock["runtime"]["agents"]] == [
        "claude-code",
        "codex",
    ]
    assert [entry["coding_agent_id"] for entry in lock["runtime"]["gateway_profiles"]] == [
        "claude-code",
        "codex",
    ]
    assert len(lock["runtime"]["execution_environment"]["credential_materialization_profiles"]) == 2
    agent_image = lock["runtime"]["agents"][0]["image"]
    gateway_image = lock["runtime"]["gateway_image"]
    assert gateway_image["reference"] == agent_image["reference"]
    assert gateway_image["content_id"] == agent_image["content_id"]
    oauth_bindings = tuple(
        value["runtime_binding"]
        for value in lock["runtime"]["oauth_feasibility_live_results"].values()
    )
    assert {value["agent_image_content_id"] for value in oauth_bindings} == {
        agent_image["content_id"]
    }
    assert all(
        value["project_oauth_source"] == lock["runtime"]["project_oauth_source"]
        for value in oauth_bindings
    )

    lock_path = tmp_path / "future-complete.runtime-lock.json"
    lock_path.write_bytes(first)

    admitted_requests = []

    def admit(request, *, docker_client_root):
        admitted_requests.append(request)
        content_id = request.image_reference.rsplit("@", maxsplit=1)[1]
        return _inspect_and_admit_container_image(
            request,
            docker_client_root=docker_client_root,
            command_runner=_AdmissionRunner(request, content_id),
            container_identity_factory=lambda: (
                f"runtime-lock-{request.image_role.value}",
                f"runtime-lock-{request.image_role.value}-owner",
            ),
        )

    monkeypatch.setattr(
        "agent_memory_lab.cli.production_runtime.inspect_and_admit_container_image",
        admit,
    )
    planned = plan_experiment(
        plan_manifest_path=PLAN_MANIFEST,
        suite_manifest_path=SUITE_MANIFEST,
        scenario_store=SCENARIO_STORE,
    )

    bindings = load_production_formal_runtime(
        planned,
        runtime_lock_path=lock_path,
    )

    assert tuple(agent.coding_agent_id for agent in bindings.agents) == (
        "claude-code",
        "codex",
    )
    topology_requests = [
        request for request in admitted_requests if request.image_role.value in {"agent", "gateway"}
    ]
    assert [request.image_role.value for request in topology_requests] == [
        "agent",
        "gateway",
    ]
    assert topology_requests[0].image_reference == topology_requests[1].image_reference


def test_loader_rejects_embedded_oauth_binding_drift_without_updated_pin(
    tmp_path: Path,
) -> None:
    inputs = _complete_inputs(tmp_path)
    lock = json.loads(build_core_v1_batch_1_runtime_lock(inputs))
    envelope = lock["runtime"]["oauth_feasibility_live_results"]["claude-code"]
    envelope["runtime_binding"]["harness_source_sha256"] = "0" * 64
    committed = _recommit_oauth_envelope(envelope)
    lock["runtime"]["oauth_feasibility_live_results"]["claude-code"] = json.loads(committed)
    lock_path = tmp_path / "oauth-pin-drift.runtime-lock.json"
    lock_path.write_bytes(_canonical_line(lock))
    planned = plan_experiment(
        plan_manifest_path=PLAN_MANIFEST,
        suite_manifest_path=SUITE_MANIFEST,
        scenario_store=SCENARIO_STORE,
    )

    with pytest.raises(ProductionRuntimeGateError) as raised:
        load_production_formal_runtime(
            planned,
            runtime_lock_path=lock_path,
        )

    assert raised.value.gate is ProductionRuntimeGate.RUNTIME_LOCK_INVALID
    assert "differs from its pin" in str(raised.value)
