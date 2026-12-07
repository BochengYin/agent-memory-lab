"""Real construction validation for profile derivatives; no Docker/auth/model.

The backend loader, readiness store and native binder are isolated test seams.
The production construction spec and Runtime.__post_init__ remain real.
"""
from dataclasses import asdict, fields, replace
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_memory_lab.cli.build_application import (
    ExecutionAgentImageBinding, ExecutionEnvironmentConstructionSpec, ExecutionEvaluatorBinding,
)
from agent_memory_lab.execution.hook_dispatch_relay import (
    HARNESS_HOOK_RELAY_IMPLEMENTATION_ID, HARNESS_HOOK_RELAY_PROFILE_CONTENT_SHA256,
)
from agent_memory_lab.experiment_orchestrator import memory_probe_runtime as runtime
from agent_memory_lab.experiment_orchestrator.memory_probe_protocol import ProbeEpisode, ProbePlan, ProbeTask
from agent_memory_lab.implementations.authentication.project_oauth_materialization import build_project_oauth_materialization_profile
from agent_memory_lab.implementations.authentication.project_oauth_source_runtime import build_project_oauth_source_runtime_configuration
from agent_memory_lab.implementations.evaluators.pytest_evaluator import PytestEvaluator
from agent_memory_lab.implementations.execution.production_docker import ProductionDockerExecutionEnvironmentRuntime
from agent_memory_lab.model_gateway.profile import ProductionGatewayProfile, production_gateway_profile_content_sha256
from agent_memory_lab.models.experiment import ExecutionEnvironmentRuntimeDeclaration, ExecutionNetworkMode, RuntimeContractPin
from tests.unit.test_production_project_oauth_lifecycle import _trusted_image
from tests.unit.test_rsi_memory_profiles import _base
from tools.rsi_memory_study.profiles import build_rsi_profile

MED_IDS = ("claude-sonnet5-medium-multirepo-sequence-v1", "codex-sol61-medium-multirepo-sequence-v1")
LEGACY_IDS = ("claude-sonnet5-medium", "codex-sol61-medium")
ERROR = "Attempt gateway policy contracts differ from construction profiles"


def _pins(profiles, kind):
    if kind == "profile":
        rows = (RuntimeContractPin(p.profile_contract_id, p.profile_content_sha256) for p in profiles)
    else:
        rows = (RuntimeContractPin(getattr(p, kind).policy_id, getattr(p, kind).canonical_sha256) for p in profiles)
    return tuple(sorted(rows, key=lambda p: p.contract_id))


def _project_profile(tmp_path, profile_id):
    base = _base(tmp_path, profile_id)
    materialization = build_project_oauth_materialization_profile(base.provider)
    values = {f.name: getattr(base, f.name) for f in fields(base) if f.name != "profile_content_sha256"}
    values.update(
        profile_contract_id=f"test-{base.coding_agent_id}-profile-v1",
        model_gateway_contract=RuntimeContractPin(f"test-{base.coding_agent_id}-model-v1", "1" * 64),
        oauth_gateway_contract=RuntimeContractPin(f"test-{base.coding_agent_id}-oauth-v1", "2" * 64),
        credential_materialization_profile=RuntimeContractPin(materialization.profile_contract_id, materialization.profile_content_sha256),
        requested_scopes=materialization.requested_scopes, bootstrap_method=materialization.bootstrap_method,
    )
    values["profile_content_sha256"] = production_gateway_profile_content_sha256(**values)
    return ProductionGatewayProfile(**values)


def _fixture(monkeypatch, tmp_path, profile_id):
    profiles = tuple(sorted((_project_profile(tmp_path / "claude", MED_IDS[0]),
                             _project_profile(tmp_path / "codex", MED_IDS[1])), key=lambda p: p.coding_agent_id))
    source = build_project_oauth_source_runtime_configuration(
        helper_executable=tmp_path / "agent-memory-lab-oauth-keychain", helper_content_sha256="e" * 64,
        lock_root=tmp_path / "oauth-locks")
    image = _trusted_image(tmp_path, label="explicit-fake-image", content_character="a")
    declaration = ExecutionEnvironmentRuntimeDeclaration(
        implementation_id="docker-pinned-production", implementation_version="1", configuration_sha256="f" * 64,
        agent_network_mode=ExecutionNetworkMode.DECLARED_PROVIDER_GATEWAYS_ONLY, evaluator_network_mode=ExecutionNetworkMode.NONE,
        model_gateway_contracts=tuple(sorted((p.model_gateway_contract for p in profiles), key=lambda p: p.contract_id)),
        oauth_gateway_contracts=tuple(sorted((p.oauth_gateway_contract for p in profiles), key=lambda p: p.contract_id)),
        credential_materialization_profiles=tuple(sorted((p.credential_materialization_profile for p in profiles), key=lambda p: p.contract_id)),
        gateway_profile_contracts=_pins(profiles, "profile"),
        attempt_gateway_policy_contracts=_pins(profiles, "attempt_gateway_policy"),
        oauth_bootstrap_gateway_policy_contracts=_pins(profiles, "oauth_bootstrap_gateway_policy"),
        project_oauth_source_profile=source.profile,
        mount_profile=RuntimeContractPin("test-mounts-v1", "3" * 64),
        hook_relay_profile=RuntimeContractPin(HARNESS_HOOK_RELAY_IMPLEMENTATION_ID, HARNESS_HOOK_RELAY_PROFILE_CONTENT_SHA256),
        tool_mediator_profile=RuntimeContractPin("test-mediator-v1", "4" * 64),
        cleanup_profile=RuntimeContractPin("test-cleanup-v1", "5" * 64),
    )
    spec = ExecutionEnvironmentConstructionSpec(declaration=declaration,
        agent_images=tuple(ExecutionAgentImageBinding(p.coding_agent_id, image) for p in profiles),
        evaluator=ExecutionEvaluatorBinding(evaluator_id="pytest", configuration_sha256="6" * 64, image=image, evaluator=PytestEvaluator()),
        gateway_profiles=profiles, project_oauth_source=source)
    # The frozen constructor passes before any transform; its validator is real.
    original_runtime = ProductionDockerExecutionEnvironmentRuntime(spec)
    ready_calls = []
    loader = SimpleNamespace(
        construction_spec=spec,
        _build_project_oauth_keychain_store=lambda: SimpleNamespace(require_ready=lambda provider: ready_calls.append(provider)),
    )
    monkeypatch.setattr(runtime, "load_frozen_learning_runtime", lambda: SimpleNamespace(
        execution_environment_runtime=loader,
        agents=tuple(SimpleNamespace(coding_agent_id=p.coding_agent_id, agent=object(), image=image) for p in profiles)))
    from agent_memory_lab.experiment_orchestrator import memory_probe_codex_medium_sequence_profile as codex
    monkeypatch.setattr(codex, "bind_medium_sequence_agent", lambda agent, profile, **kwargs: (agent, {"test_fixture": "no_native_binding"}))
    agent_id = "codex" if profile_id.startswith("codex") else "claude-code"
    marked = profile_id in MED_IDS
    plan = ProbePlan("test-contract-derivative", (ProbeEpisode("one", ProbeTask("test", "source"), ProbeTask("test", "target")),),
        arms=("none", "matched"), agent_id=agent_id, reader_effort="medium" if agent_id == "codex" else "high",
        source_effort="medium" if agent_id == "codex" and marked else "low",
        writer_effort="medium" if agent_id == "codex" and marked else "low",
        source_timeout_seconds=900, reader_timeout_seconds=900, evaluation_timeout_seconds=180,
        source_max_attempts=1, capture_timeout_seconds=90)
    def transform(profile):
        return build_rsi_profile(profile, profile_id, role="source" if marked else "reader", inline_capture=marked).gateway_profile
    backend = runtime.ProductionProbeBackend(plan, profile_transform=transform, allow_claude_probe=agent_id == "claude-code",
        native_client_id=codex.CLIENT_ID if agent_id == "codex" and marked else None,
        capture_format="transferable-lesson-v2" if agent_id == "codex" and marked else "original-card-v1")
    assert ready_calls == [backend.profile.provider]  # The readiness store was only a recording fake.
    return spec, backend, original_runtime


@pytest.mark.parametrize("profile_id", MED_IDS)
def test_medium300_derivative_is_accepted_by_real_runtime_constructor(monkeypatch, tmp_path, profile_id):
    original, backend, _ = _fixture(monkeypatch, tmp_path, profile_id)
    # This exact constructor, not a fake EnvironmentRuntime, caught the real failure.
    constructed = ProductionDockerExecutionEnvironmentRuntime(backend.spec)
    assert constructed.declaration == backend.spec.declaration
    assert backend.profile.attempt_gateway_policy.model.max_provider_requests_per_attempt == 300
    assert backend.spec.declaration.attempt_gateway_policy_contracts == _pins(backend.spec.gateway_profiles, "attempt_gateway_policy")
    assert original.declaration.attempt_gateway_policy_contracts == _pins(original.gateway_profiles, "attempt_gateway_policy")
    assert all(p.attempt_gateway_policy.model.max_provider_requests_per_attempt == 100 for p in original.gateway_profiles)
    assert backend.spec.declaration.oauth_bootstrap_gateway_policy_contracts == original.declaration.oauth_bootstrap_gateway_policy_contracts
    unchanged = next(p for p in backend.spec.gateway_profiles if p.coding_agent_id != backend.profile.coding_agent_id)
    assert unchanged == next(p for p in original.gateway_profiles if p.coding_agent_id == unchanged.coding_agent_id)
    expected = {"schema": "memory-probe-profile-derivative/v1", "parent": original.declaration.configuration_sha256,
        "gateway_profiles": [asdict(p) for p in _pins(backend.spec.gateway_profiles, "profile")],
        "attempt_gateway_policies": [asdict(p) for p in _pins(backend.spec.gateway_profiles, "attempt_gateway_policy")]}
    expected_hash = hashlib.sha256(json.dumps(expected, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    # The Codex native binding adds its own later configuration hash, so unwrap that known layer.
    if profile_id.startswith("codex"):
        expected_hash = hashlib.sha256(json.dumps({"schema": "memory-probe-codex01591-none-runtime/v1", "parent": expected_hash,
            "native_client": backend.native_client_binding}, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    assert backend.spec.declaration.configuration_sha256 == expected_hash


@pytest.mark.parametrize("profile_id", MED_IDS)
def test_stale_100_contracts_still_fail_the_real_production_validator(monkeypatch, tmp_path, profile_id):
    original, backend, _ = _fixture(monkeypatch, tmp_path, profile_id)
    stale = replace(backend.spec, declaration=replace(backend.spec.declaration,
        attempt_gateway_policy_contracts=original.declaration.attempt_gateway_policy_contracts))
    with pytest.raises(ValueError, match=ERROR):
        ProductionDockerExecutionEnvironmentRuntime(stale)


@pytest.mark.parametrize("profile_id", LEGACY_IDS)
def test_legacy100_transform_keeps_existing_policy_pins_and_derivative_hash(monkeypatch, tmp_path, profile_id):
    original, backend, _ = _fixture(monkeypatch, tmp_path, profile_id)
    ProductionDockerExecutionEnvironmentRuntime(backend.spec)
    assert backend.profile.attempt_gateway_policy.model.max_provider_requests_per_attempt == 100
    assert backend.spec.declaration.attempt_gateway_policy_contracts == original.declaration.attempt_gateway_policy_contracts
    expected = {"schema": "memory-probe-profile-derivative/v1", "parent": original.declaration.configuration_sha256,
        "gateway_profiles": [asdict(p) for p in _pins(backend.spec.gateway_profiles, "profile")]}
    assert backend.spec.declaration.configuration_sha256 == hashlib.sha256(json.dumps(expected, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def test_project_imports_are_the_current_test_checkout():
    expected = Path(__file__).resolve().parents[2] / "src"
    assert Path(runtime.__file__).resolve().is_relative_to(expected)
