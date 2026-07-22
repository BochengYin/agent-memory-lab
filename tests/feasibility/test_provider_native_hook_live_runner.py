from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from uuid import UUID

import pytest

from agent_memory_lab.authentication import AgentProvider
from agent_memory_lab.execution.provider_hook_live_evidence import (
    PROVIDER_HOOK_DISPATCH_AUDIT_HANDLER_SHA256,
    PROVIDER_HOOK_LIVE_CONTRACT_SHA256,
    PROVIDER_HOOK_LIVE_RESULT_SCHEMA_VERSION,
    PROVIDER_HOOK_PROVIDER_EVIDENCE_SCHEMA_VERSION,
    ProjectOAuthAttemptWritebackEvidence,
    ProjectOAuthProviderLifecycleEvidence,
    ProviderHookDispatchAuditEvidence,
    build_project_oauth_provider_lifecycle_evidence,
    parse_provider_hook_live_result,
)
from agent_memory_lab.execution.provider_process_control import (
    PROVIDER_PROCESS_CONTROL_INVOCATION_CONTRACT_ID,
    PROVIDER_PROCESS_CONTROL_INVOCATION_SHA256,
    provider_process_control_invocation_descriptor,
)
from agent_memory_lab.implementations.authentication.project_oauth_materialization import (
    build_project_oauth_materialization_profile,
)
from agent_memory_lab.implementations.authentication.project_oauth_source_runtime import (
    ProjectOAuthSourceRuntimeConfiguration,
    build_project_oauth_source_runtime_configuration,
)
from agent_memory_lab.model_gateway import (
    GatewayModelRuntimeObservationEvidence,
    ModelResolutionObservationSource,
    ModelRuntimeDeclaration,
    PRODUCTION_GATEWAY_SIDECAR_SOURCE_SHA256,
)
from agent_memory_lab.models.experiment import ModelRequestParameter
from agent_memory_lab.models.memory import DeterministicFile
from tools.feasibility_checks._support.isolated_docker_client import IsolatedDockerClient
from tools.feasibility_checks.container_execution_hook_init_only import live_runner
from tools.feasibility_checks.container_execution_hook_init_only.claude_live_runner import (
    ClaudeProductionHookLiveSurface,
    ClaudeProviderNativeHookLiveDriver,
    build_claude_hook_cli_resume_arguments,
    build_claude_hook_long_lived_arguments,
    build_claude_production_hook_live_surface,
    sanitize_claude_hook_turn_output,
)
from tools.feasibility_checks.container_execution_hook_init_only.codex_live_runner import (
    CodexProductionHookLiveSurface,
    CodexProviderNativeHookLiveDriver,
    build_codex_hook_cli_resume_arguments,
    build_codex_hook_long_lived_arguments,
    build_codex_production_hook_live_surface,
    sanitize_codex_hook_turn_output,
)
from tools.feasibility_checks.container_execution_hook_init_only.context_nonce_contract import (
    CONTEXT_EFFECT_EVENTS,
    PRIVATE_CONTEXT_NONCE_PATH,
    PrivateContextNoncePlan,
    context_markers_by_event,
)
from tools.feasibility_checks.container_execution_hook_init_only.probe_asset_contract import (
    EXPECTED_HOOK_PROBE_CONFIGURATION_SHA256,
    EXPECTED_HOOK_PROBE_HANDLER_SHA256,
    HOOK_PROBE_HOOK_IDS,
    HookProbeAssetContractError,
    ProviderHookProbeAssets,
    build_provider_hook_probe_assets,
    probe_events_for_provider,
    validate_provider_hook_probe_assets,
)
from tools.feasibility_checks.container_execution_hook_init_only.production_topology import (
    _h2_model_runtime,
)
from tools.production_runtime_image.build import LOCK_PATH
from tools.production_runtime_image.constants import (
    DEFAULT_IMAGE_TAG,
    TARGET_PLATFORM,
)

EXPECTED_HANDLER_HASHES = (
    (
        "self-improvement-activator",
        "a3851f4db5df500b93dbdc444ca17efb650831edd1693197b12fff8f22279133",
    ),
    (
        "self-improvement-error-detector",
        "e5a7b7394dd6a73b17165d6abd5183eb02a3fdf66ced0f3980365625db8cf866",
    ),
    (
        "self-improvement-pre-flight",
        "4f339551703b4cf812a14a0aeb0be87ff1a83e41f3b61595bb0e0b908504a605",
    ),
)

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
LIVE_RUNNER_PATH = (
    REPOSITORY_ROOT / "tools/feasibility_checks/container_execution_hook_init_only/live_runner.py"
)


def _project_oauth_source() -> ProjectOAuthSourceRuntimeConfiguration:
    return build_project_oauth_source_runtime_configuration(
        helper_executable=Path("/tmp/agent-memory-lab-test/agent-memory-lab-oauth-keychain"),
        helper_content_sha256="f" * 64,
        lock_root=Path("/tmp/agent-memory-lab-test/locks"),
    )


def _live_arguments() -> list[str]:
    source = _project_oauth_source()
    return [
        live_runner.LIVE_ACKNOWLEDGEMENT,
        live_runner.PROJECT_OAUTH_HELPER_EXECUTABLE_ARGUMENT,
        str(source.helper_executable),
        live_runner.PROJECT_OAUTH_HELPER_CONTENT_SHA256_ARGUMENT,
        source.helper_content_sha256,
        live_runner.PROJECT_OAUTH_LOCK_ROOT_ARGUMENT,
        str(source.lock_root),
    ]


def _dispatch_audit(
    provider: live_runner.HookLiveProvider,
    strategy: live_runner.HookImplementationStrategy,
) -> ProviderHookDispatchAuditEvidence:
    provider_id, native_contract = {
        live_runner.HookLiveProvider.CLAUDE: (
            "claude-code",
            "claude-code-2.1.185-hooks",
        ),
        live_runner.HookLiveProvider.CODEX: (
            "codex",
            "codex-cli-0.144.1-hooks",
        ),
    }[provider]
    coding_task_identity_sha256 = hashlib.sha256(
        f"h2-{provider.value}-hook-probe".encode()
    ).hexdigest()
    without_hash = {
        "schema_version": "agent-memory-lab.h2-hook-dispatch-audit/v1",
        "provider": provider.value,
        "provider_id": provider_id,
        "native_hook_contract_version": native_contract,
        "implementation_strategy": strategy.value,
        "coding_task_identity_sha256": coding_task_identity_sha256,
        "relay_profile_sha256": (
            "3f55cf987d62106bf157a16c111aaec14dd308c4b42adfb0047eaf7a3b657d5b"
        ),
        "audit_handler_sha256": PROVIDER_HOOK_DISPATCH_AUDIT_HANDLER_SHA256,
        "distinct_dispatch_count": 2,
        "unique_hook_dispatch_id_count": 2,
        "handler_execution_count": 2,
        "audit_ledger_sha256": "b" * 64,
        "execution_counter_sha256": "c" * 64,
        "same_dispatch_transport_retry_replayed": True,
        "identical_payload_dispatches_not_merged": True,
        "retry_left_append_only_ledger_unchanged": True,
        "provider_exactly_once_claimed": False,
        "raw_provider_payload_persisted": False,
        "provider_payload_base64_persisted": False,
        "private_audit_transient_state_destroyed": True,
        "sealed_audit_record_persisted": True,
    }
    canonical_sha256 = hashlib.sha256(
        json.dumps(
            without_hash,
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()
    return ProviderHookDispatchAuditEvidence(
        provider=provider.value,
        provider_id=provider_id,
        native_hook_contract_version=native_contract,
        implementation_strategy=strategy.value,
        coding_task_identity_sha256=coding_task_identity_sha256,
        relay_profile_sha256=without_hash["relay_profile_sha256"],
        audit_handler_sha256=PROVIDER_HOOK_DISPATCH_AUDIT_HANDLER_SHA256,
        distinct_dispatch_count=2,
        unique_hook_dispatch_id_count=2,
        handler_execution_count=2,
        audit_ledger_sha256="b" * 64,
        execution_counter_sha256="c" * 64,
        same_dispatch_transport_retry_replayed=True,
        identical_payload_dispatches_not_merged=True,
        retry_left_append_only_ledger_unchanged=True,
        provider_exactly_once_claimed=False,
        raw_provider_payload_persisted=False,
        provider_payload_base64_persisted=False,
        private_audit_transient_state_destroyed=True,
        sealed_audit_record_persisted=True,
        canonical_dispatch_audit_sha256=canonical_sha256,
    )


class _FakeDriver:
    def __init__(
        self,
        provider: live_runner.HookLiveProvider,
        evidence: tuple[live_runner.ProviderHookStrategyEvidence, ...],
        *,
        failure: live_runner.ProviderHookLiveGateFailed | None = None,
        cleanup_proven: bool = True,
        source_configuration: ProjectOAuthSourceRuntimeConfiguration | None = None,
    ) -> None:
        self.provider = provider
        self.evidence = evidence
        self.failure = failure
        self.cleanup_proven = cleanup_proven
        self.requests: list[live_runner.ProviderHookLiveRequest] = []
        self.close_count = 0
        self.source_evidence = _source_evidence(
            provider,
            source_configuration=source_configuration,
        )

    def run(
        self,
        request: live_runner.ProviderHookLiveRequest,
    ) -> tuple[live_runner.ProviderHookStrategyEvidence, ...]:
        self.requests.append(request)
        if self.failure is not None:
            raise self.failure
        return self.evidence

    def close(self) -> bool:
        self.close_count += 1
        return self.cleanup_proven

    def project_oauth_source_lifecycle_evidence(
        self,
    ) -> ProjectOAuthProviderLifecycleEvidence:
        if self.close_count != 1 or self.cleanup_proven is not True:
            raise RuntimeError("source evidence is unavailable before proven close")
        return self.source_evidence


def _source_evidence(
    provider: live_runner.HookLiveProvider,
    *,
    source_configuration: ProjectOAuthSourceRuntimeConfiguration | None = None,
) -> ProjectOAuthProviderLifecycleEvidence:
    selected_source = source_configuration or _project_oauth_source()
    agent_provider = (
        AgentProvider.CLAUDE_CODE
        if provider is live_runner.HookLiveProvider.CLAUDE
        else AgentProvider.CODEX
    )
    profile = build_project_oauth_materialization_profile(agent_provider)
    registration_context_sha256 = hashlib.sha256(
        f"h2-{provider.value}-oauth-registration".encode()
    ).hexdigest()
    readiness_generation = 3
    initial_generation = readiness_generation + 1
    attempts = tuple(
        ProjectOAuthAttemptWritebackEvidence(
            implementation_strategy=strategy.value,
            attempt_id=(f"h2-{provider.value}-{strategy.value}-attempt"),
            registration_context_sha256=registration_context_sha256,
            registered_value_count=2,
            state="IN_USE",
            generation=initial_generation + index,
            rotation_writeback_completed=True,
            after_agent_process_stop=True,
            before_agent_phase_seal=True,
        )
        for index, strategy in enumerate(
            live_runner.HookImplementationStrategy,
            start=1,
        )
    )
    return build_project_oauth_provider_lifecycle_evidence(
        provider=provider.value,
        source_runtime_profile_contract_id=(selected_source.profile.contract_id),
        source_runtime_profile_content_sha256=(selected_source.profile.content_sha256),
        profile_contract_id=profile.profile_contract_id,
        profile_content_sha256=profile.profile_content_sha256,
        coding_task_id=f"h2-{provider.value}-hook-probe",
        registration_context_sha256=registration_context_sha256,
        readiness_state="READY",
        readiness_generation=readiness_generation,
        initial_writeback_state="IN_USE",
        initial_writeback_generation=initial_generation,
        initial_writeback_registered_value_count=2,
        initial_writeback_completed=True,
        attempt_writebacks=attempts,
        release_state="READY",
        release_generation=attempts[-1].generation,
        release_rotation_writeback_completed=True,
        materialization_destruction_proven=True,
        ambient_provider_credential_source_read=False,
        project_credential_source_read=True,
        host_credential_source_mounted=False,
        project_credential_source_persisted=True,
        raw_credential_values_persisted_in_run_artifacts=False,
    )


def _evidence(
    provider: live_runner.HookLiveProvider,
    strategy: live_runner.HookImplementationStrategy,
    *,
    context_nonce: str = "AML-HOOK-CONTEXT-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
) -> live_runner.ProviderHookStrategyEvidence:
    if provider is live_runner.HookLiveProvider.CLAUDE:
        events = (
            (
                "SessionStart",
                "UserPromptSubmit",
                "PostToolUse",
                "Stop",
                "Stop",
                "SessionEnd",
                "SessionStart",
                "UserPromptSubmit",
                "PostToolUse",
                "Stop",
                "SessionEnd",
            )
            if strategy is live_runner.HookImplementationStrategy.CLI_RESUME
            else (
                "SessionStart",
                "UserPromptSubmit",
                "PostToolUse",
                "Stop",
                "Stop",
                "UserPromptSubmit",
                "PostToolUse",
                "Stop",
                "SessionEnd",
            )
        )
        cli_version = "2.1.185"
        configuration_sha256 = "721b67034fc32fdc57bb421b8c9260eca1a28e5ac830bf856f4b37fd4533dac1"
        trust = (None, None)
        session_end_status = live_runner.SessionEndNativeHookStatus.DELIVERY_OBSERVED
        model_runtime = (
            "claude-sonnet-4-5",
            "claude-sonnet-4-5-20250929",
            (
                ModelRequestParameter("max_tokens", 32000),
                ModelRequestParameter("thinking_budget_tokens", 31999),
            ),
        )
    else:
        events = (
            (
                "SessionStart",
                "UserPromptSubmit",
                "PostToolUse",
                "Stop",
                "Stop",
                "SessionStart",
                "UserPromptSubmit",
                "PostToolUse",
                "Stop",
            )
            if strategy is live_runner.HookImplementationStrategy.CLI_RESUME
            else (
                "SessionStart",
                "UserPromptSubmit",
                "PostToolUse",
                "Stop",
                "Stop",
                "UserPromptSubmit",
                "PostToolUse",
                "Stop",
            )
        )
        cli_version = "0.144.1"
        configuration_sha256 = "02d971fbbb39e4ca3b2a9097bd5d4e24b88d08f018b718c9b6b0b5290a7558cb"
        trust = (True, True)
        session_end_status = live_runner.SessionEndNativeHookStatus.NATIVE_EVENT_UNAVAILABLE
        model_runtime = (
            "gpt-5.6-sol",
            "gpt-5.6-sol",
            (
                ModelRequestParameter("parallel_tool_calls", False),
                ModelRequestParameter("reasoning_effort", "high"),
                ModelRequestParameter("verbosity", "low"),
            ),
        )
    counts = tuple((event, events.count(event)) for event in dict.fromkeys(events))
    payload_key_sets = tuple((event, ("hook_event_name", "session_id")) for event, _count in counts)
    deliveries = len(events)
    nonce_plan = PrivateContextNoncePlan(context_nonce)
    dispatch_audit = _dispatch_audit(provider, strategy)
    declared_model_runtime = ModelRuntimeDeclaration(
        requested_model_id=model_runtime[0],
        resolved_model_id=model_runtime[1],
        model_request_parameters=model_runtime[2],
    )
    is_codex = provider is live_runner.HookLiveProvider.CODEX
    if is_codex:
        if strategy is live_runner.HookImplementationStrategy.CLI_RESUME:
            model_gateway_counts = (10, 5, 5)
            catalog_fallback_count = 5
            catalog_fallback_sequence = (2, 0, 0, 3, 0)
        else:
            model_gateway_counts = (8, 5, 3)
            catalog_fallback_count = 3
            catalog_fallback_sequence = (2, 0, 0, 1, 0)
        model_denial_category_counts = (("local_catalog_fallback", model_gateway_counts[2]),)
    else:
        catalog_fallback_count = 0
        if strategy is live_runner.HookImplementationStrategy.CLI_RESUME:
            model_gateway_counts = (5, 5, 0)
            catalog_fallback_sequence = (0, 0, 0, 0, 0)
            model_denial_category_counts = ()
        else:
            model_gateway_counts = (5, 5, 0)
            catalog_fallback_sequence = (0, 0, 0, 0, 0)
            model_denial_category_counts = ()
    model_runtime_observation = GatewayModelRuntimeObservationEvidence(
        provider=(AgentProvider.CODEX if is_codex else AgentProvider.CLAUDE_CODE),
        model_runtime=declared_model_runtime,
        inference_request_count=model_gateway_counts[1],
        request_envelope_observed_count=model_gateway_counts[1],
        response_model_observed_count=(0 if is_codex else model_gateway_counts[1]),
        resolution_source=(
            ModelResolutionObservationSource.REQUEST_MODEL_IDENTITY
            if is_codex
            else ModelResolutionObservationSource.RESPONSE_ENVELOPE
        ),
        requested_model_observed_at_gateway=True,
        resolved_model_observed_at_gateway=True,
        inference_parameter_capture_complete=True,
        raw_request_bodies_persisted=False,
        local_catalog_fallback_request_count=catalog_fallback_count,
        local_catalog_fallback_request_counts_before_inference_request=(catalog_fallback_sequence),
    )
    return live_runner.ProviderHookStrategyEvidence(
        provider=provider,
        implementation_strategy=strategy,
        resolved_image_content_id="sha256:" + ("a" * 64),
        cli_version=cli_version,
        configuration_sha256=configuration_sha256,
        handler_sha256=EXPECTED_HANDLER_HASHES,
        probe_configuration_sha256=(EXPECTED_HOOK_PROBE_CONFIGURATION_SHA256[provider.value]),
        probe_handler_sha256=EXPECTED_HOOK_PROBE_HANDLER_SHA256,
        coding_task_identity_sha256=(dispatch_audit.coding_task_identity_sha256),
        provider_session_continuity=True,
        session_end_native_hook_status=session_end_status,
        event_order=events,
        event_counts=counts,
        payload_key_sets=payload_key_sets,
        context_nonce_sha256=nonce_plan.context_nonce_sha256,
        context_marker_sha256_by_event=nonce_plan.marker_sha256_by_event,
        context_effect_observed_by_event=tuple((event, True) for event in CONTEXT_EFFECT_EVENTS),
        stop_block_observed=True,
        provider_deliveries_observed=deliveries,
        unique_hook_dispatch_ids_observed=deliveries,
        same_dispatch_transport_retry_replayed=True,
        identical_payload_dispatches_not_merged=True,
        dispatch_audit_evidence=dispatch_audit,
        dispatch_audit_evidence_sha256=(dispatch_audit.canonical_dispatch_audit_sha256),
        codex_project_trust_preseeded=trust[0],
        codex_exact_hook_hash_trust_preseeded=trust[1],
        requested_model_id=model_runtime[0],
        resolved_model_id=model_runtime[1],
        model_request_parameters=model_runtime[2],
        model_runtime_observation=model_runtime_observation,
        model_runtime_observation_sha256=(model_runtime_observation.canonical_sha256),
        model_received_request_count=model_gateway_counts[0],
        model_provider_request_count=model_gateway_counts[1],
        model_denied_request_count=model_gateway_counts[2],
        model_denial_category_counts=model_denial_category_counts,
        model_runtime_observed_at_gateway=True,
        inference_parameter_capture_complete=True,
        model_turn_count=2,
        declared_gateway_only=True,
        isolated_credential_bootstrap=True,
        ambient_provider_credential_source_read=False,
        project_credential_source_read=True,
        host_credential_source_mounted=False,
        project_credential_source_persisted=True,
        raw_credential_values_persisted_in_run_artifacts=False,
        raw_provider_output_persisted=False,
        handler_network_access_denied=True,
        handler_model_access_denied=True,
        private_context_nonce_file_proven=True,
        private_context_nonce_file_destroyed=True,
        private_stop_state_reset_proven=True,
        private_stop_state_destroyed=True,
        provider_lifecycle_end_observed=True,
        hard_timeout_seconds=300,
    )


def _replace_resolved_model(
    evidence: live_runner.ProviderHookStrategyEvidence,
    resolved_model_id: str,
) -> live_runner.ProviderHookStrategyEvidence:
    observation = replace(
        evidence.model_runtime_observation,
        model_runtime=replace(
            evidence.model_runtime_observation.model_runtime,
            resolved_model_id=resolved_model_id,
        ),
    )
    return replace(
        evidence,
        resolved_model_id=resolved_model_id,
        model_runtime_observation=observation,
        model_runtime_observation_sha256=observation.canonical_sha256,
    )


def _drivers(
    source_configuration: ProjectOAuthSourceRuntimeConfiguration | None = None,
) -> tuple[_FakeDriver, _FakeDriver]:
    return (
        _FakeDriver(
            live_runner.HookLiveProvider.CLAUDE,
            tuple(
                _evidence(live_runner.HookLiveProvider.CLAUDE, strategy)
                for strategy in live_runner.HookImplementationStrategy
            ),
            source_configuration=source_configuration,
        ),
        _FakeDriver(
            live_runner.HookLiveProvider.CODEX,
            tuple(
                _evidence(live_runner.HookLiveProvider.CODEX, strategy)
                for strategy in live_runner.HookImplementationStrategy
            ),
            source_configuration=source_configuration,
        ),
    )


@pytest.mark.parametrize(
    "arguments",
    (
        [],
        ["--unexpected"],
        [live_runner.LIVE_ACKNOWLEDGEMENT, "--extra"],
    ),
)
def test_live_entrypoint_refuses_before_constructing_drivers_without_exact_ack(
    arguments: list[str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    constructed = False

    def unexpected_factory(_source: object) -> object:
        nonlocal constructed
        constructed = True
        raise AssertionError("live drivers must not be constructed")

    monkeypatch.setattr(live_runner, "build_provider_live_drivers", unexpected_factory)

    assert live_runner.main(arguments) == 2

    assert constructed is False
    assert json.loads(capsys.readouterr().out) == {
        "gate": ("exact_live_acknowledgement_and_project_oauth_source_required"),
        "schema_version": live_runner.LIVE_RESULT_SCHEMA_VERSION,
        "status": "blocked",
    }


def test_direct_live_entrypoint_uses_one_type_universe_and_fails_at_exact_next_gate(
    tmp_path: Path,
) -> None:
    docker = IsolatedDockerClient(tmp_path / "direct-entrypoint-fixture")
    try:
        production_image_lock = json.loads(LOCK_PATH.read_text(encoding="utf-8"))
        agent_image = docker.resolve_local_image(DEFAULT_IMAGE_TAG)
    except (OSError, RuntimeError, subprocess.SubprocessError):
        production_image_lock = {}
        agent_image = None
    exact_fixture_available = (
        agent_image is not None
        and agent_image.content_id == production_image_lock.get("image_content_id")
        and agent_image.platform == TARGET_PLATFORM
    )
    completed = subprocess.run(
        [sys.executable, str(LIVE_RUNNER_PATH), *_live_arguments()],
        cwd=REPOSITORY_ROOT,
        env={
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "PYTHONDONTWRITEBYTECODE": "1",
        },
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )

    assert completed.returncode == 1
    assert completed.stderr == ""
    assert json.loads(completed.stdout) == {
        "cleanup_proven": True,
        "gate": (
            "claude_isolated_credential_bootstrap_unproven"
            if exact_fixture_available
            else "claude_pinned_image_missing"
        ),
        "provider": "claude",
        "schema_version": live_runner.LIVE_RESULT_SCHEMA_VERSION,
        "status": "failed",
    }


def test_acknowledged_runner_uses_exact_budgets_and_emits_only_sanitized_fields(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    drivers = _drivers()
    configured_sources: list[ProjectOAuthSourceRuntimeConfiguration] = []

    def build_drivers(
        source: ProjectOAuthSourceRuntimeConfiguration,
    ) -> tuple[_FakeDriver, _FakeDriver]:
        configured_sources.append(source)
        return drivers

    monkeypatch.setattr(
        live_runner,
        "build_provider_live_drivers",
        build_drivers,
    )

    assert live_runner.main(_live_arguments()) == 0

    payload = json.loads(capsys.readouterr().out)
    assert configured_sources == [_project_oauth_source()]
    assert payload["status"] == "passed"
    assert payload["gate"] == "none"
    assert payload["cleanup_proven"] is True
    assert len(payload["provider_evidence"]) == 4
    assert len(payload["project_oauth_source_evidence"]) == 2
    assert all(
        item["source_runtime_profile"]
        == {
            "contract_id": _project_oauth_source().profile.contract_id,
            "content_sha256": (_project_oauth_source().profile.content_sha256),
        }
        for item in payload["project_oauth_source_evidence"]
    )
    allowed = set(live_runner.SANITIZED_PROVIDER_EVIDENCE_FIELDS)
    assert all(set(item) == allowed for item in payload["provider_evidence"])
    assert "raw-provider-secret" not in json.dumps(payload)
    assert "AML-HOOK-CONTEXT-" not in json.dumps(payload)
    assert tuple(item["provider"] for item in payload["provider_evidence"]) == (
        "claude",
        "claude",
        "codex",
        "codex",
    )
    assert tuple(item["implementation_strategy"] for item in payload["provider_evidence"]) == (
        "cli_resume",
        "long_lived_process",
        "cli_resume",
        "long_lived_process",
    )
    for item in payload["provider_evidence"]:
        canonical = dict(item)
        evidence_sha256 = canonical.pop("canonical_evidence_sha256")
        assert (
            evidence_sha256
            == hashlib.sha256(
                json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode()
            ).hexdigest()
        )
        assert item["safety"] == {
            "ambient_provider_credential_source_read": False,
            "declared_gateway_only": True,
            "handler_model_access_denied": True,
            "handler_network_access_denied": True,
            "hard_timeout_seconds": 300,
            "host_credential_source_mounted": False,
            "inference_parameter_capture_complete": True,
            "isolated_credential_bootstrap": True,
            "model_runtime_observed_at_gateway": True,
            "model_turn_count": 2,
            "private_context_nonce_file_destroyed": True,
            "private_context_nonce_file_proven": True,
            "private_stop_state_destroyed": True,
            "private_stop_state_reset_proven": True,
            "project_credential_source_persisted": True,
            "project_credential_source_read": True,
            "provider_lifecycle_end_observed": True,
            "raw_credential_values_persisted_in_run_artifacts": False,
            "raw_provider_output_persisted": False,
        }
        assert item["session_end_native_hook_status"] == (
            "native_hook_delivery_observed"
            if item["provider"] == "claude"
            else "native_event_unavailable"
        )
        assert set(item["model_runtime"]) == {
            "model_request_parameters",
            "requested_model_id",
            "resolved_model_id",
        }
        observation = item["model_runtime_observation"]
        assert isinstance(observation, dict)
        assert (
            item["model_runtime_observation_sha256"]
            == hashlib.sha256(
                json.dumps(
                    observation,
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode()
            ).hexdigest()
        )
        assert observation["raw_request_bodies_persisted"] is False
        expected_gateway_policy = {
                ("claude", "cli_resume"): (
                    5,
                    5,
                    0,
                    {},
                    0,
                    [0, 0, 0, 0, 0],
            ),
            ("claude", "long_lived_process"): (
                5,
                5,
                0,
                {},
                0,
                [0, 0, 0, 0, 0],
            ),
            ("codex", "cli_resume"): (
                10,
                5,
                5,
                {"local_catalog_fallback": 5},
                5,
                [2, 0, 0, 3, 0],
            ),
            ("codex", "long_lived_process"): (
                8,
                5,
                3,
                {"local_catalog_fallback": 3},
                3,
                [2, 0, 0, 1, 0],
            ),
        }[(item["provider"], item["implementation_strategy"])]
        assert (
            item["model_received_request_count"],
            item["model_provider_request_count"],
            item["model_denied_request_count"],
            item["model_denial_category_counts"],
            observation["local_catalog_fallback_request_count"],
            observation["local_catalog_fallback_request_counts_before_" "inference_request"],
        ) == expected_gateway_policy
    for driver in drivers:
        assert driver.close_count == 1
        assert len(driver.requests) == 1
        request = driver.requests[0]
        assert request.provider is driver.provider
        assert request.hard_timeout_seconds == 300
        assert request.maximum_model_turns_per_scenario == 5
        assert request.host_mounts == ()
        assert request.host_credential_path is None
        assert request.persist_raw_provider_output is False
        assert request.hook_handler_network_mode == "none"
        assert request.hook_handler_model_access == "none"
        assert request.expected_probe_configuration_sha256 == (
            EXPECTED_HOOK_PROBE_CONFIGURATION_SHA256[request.provider.value]
        )
        assert request.expected_probe_handler_sha256 == (EXPECTED_HOOK_PROBE_HANDLER_SHA256)
        assert (
            request.context_nonce_sha256
            == PrivateContextNoncePlan(request.context_nonce).context_nonce_sha256
        )
        assert request.private_context_nonce_path == PRIVATE_CONTEXT_NONCE_PATH
        assert request.context_nonce not in request.initial_task_prompt
        assert request.context_nonce not in request.public_feedback_prompt


def test_installable_live_result_parser_returns_model_and_cadence_runtime_locks() -> None:
    drivers = _drivers()
    payload, exit_code = live_runner.run_acknowledged(drivers)

    assert exit_code == 0
    assert payload["schema_version"] == ("agent-memory-lab.provider-native-hook-live-result/v10")
    assert live_runner.LIVE_RESULT_SCHEMA_VERSION == (PROVIDER_HOOK_LIVE_RESULT_SCHEMA_VERSION)
    assert live_runner.SANITIZED_CAPTURE_SCHEMA_VERSION == (
        "agent-memory-lab.provider-native-hook-sanitized-capture/v8"
    )
    assert PROVIDER_HOOK_PROVIDER_EVIDENCE_SCHEMA_VERSION == (
        "agent-memory-lab.provider-native-hook-provider-evidence/v8"
    )
    assert payload["contract_sha256"] == PROVIDER_HOOK_LIVE_CONTRACT_SHA256
    assert payload["production_gateway_sidecar_source_sha256"] == (
        PRODUCTION_GATEWAY_SIDECAR_SOURCE_SHA256
    )
    parsed = parse_provider_hook_live_result(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    )

    assert tuple(item.provider for item in parsed.providers) == ("claude", "codex")
    assert parsed.production_gateway_sidecar_source_sha256 == (
        PRODUCTION_GATEWAY_SIDECAR_SOURCE_SHA256
    )
    assert all(
        isinstance(
            item.dispatch_audit_evidence,
            ProviderHookDispatchAuditEvidence,
        )
        and item.dispatch_audit_evidence_sha256
        == item.dispatch_audit_evidence.canonical_dispatch_audit_sha256
        and isinstance(
            item.model_runtime_observation,
            GatewayModelRuntimeObservationEvidence,
        )
        and item.model_runtime_observation_sha256 == item.model_runtime_observation.canonical_sha256
        and item.model_provider_request_count
        == item.model_runtime_observation.inference_request_count
        and item.model_received_request_count
        == item.model_provider_request_count + item.model_denied_request_count
        for item in parsed.strategies
    )
    claude, codex = parsed.providers
    assert claude.provider_id == "claude-code"
    assert claude.native_hook_contract_version == "claude-code-2.1.185-hooks"
    assert claude.resolved_image_content_id == "sha256:" + "a" * 64
    assert claude.requested_model_id == "claude-sonnet-4-5"
    assert claude.resolved_model_id == "claude-sonnet-4-5-20250929"
    assert codex.provider_id == "codex"
    assert codex.native_hook_contract_version == "codex-cli-0.144.1-hooks"
    assert codex.resolved_image_content_id == "sha256:" + "a" * 64
    assert tuple(
        (
            item.provider,
            item.resolved_image_content_id,
            item.probe_configuration_sha256,
            item.probe_handler_sha256,
            tuple(event for event, _digest in item.context_marker_sha256_by_event),
        )
        for item in parsed.strategies
    ) == tuple(
        (
            provider,
            "sha256:" + "a" * 64,
            EXPECTED_HOOK_PROBE_CONFIGURATION_SHA256[provider],
            EXPECTED_HOOK_PROBE_HANDLER_SHA256,
            CONTEXT_EFFECT_EVENTS,
        )
        for provider in ("claude", "claude", "codex", "codex")
    )
    canonical_provider = {
        "schema_version": PROVIDER_HOOK_PROVIDER_EVIDENCE_SCHEMA_VERSION,
        "contract_sha256": parsed.contract_sha256,
        "provider": claude.provider,
        "project_oauth_source_evidence_sha256": (claude.project_oauth_source_evidence_sha256),
        "strategy_evidence": [
            {
                "implementation_strategy": strategy,
                "canonical_evidence_sha256": digest,
            }
            for strategy, digest in claude.strategy_evidence_sha256
        ],
    }
    assert (
        claude.hook_cadence_effect_content_sha256
        == hashlib.sha256(
            json.dumps(
                canonical_provider,
                sort_keys=True,
                separators=(",", ":"),
            ).encode()
        ).hexdigest()
    )


def test_installable_live_result_parser_rejects_the_superseded_contract_hash() -> None:
    payload, exit_code = live_runner.run_acknowledged(_drivers())
    assert exit_code == 0
    payload["contract_sha256"] = "74259b7694ab1fe3ce36e33cfa1af1b544db8731c07c40616e8ea8039ec71dbf"

    with pytest.raises(ValueError, match="provider hook live result"):
        parse_provider_hook_live_result(
            json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        )


@pytest.mark.parametrize(
    "mutated_digest",
    (
        None,
        "899dca84d594d67b1a7e6146a6d0c3eac765d74be0b34ec6558244010a20a4be",
        "0" * 64,
    ),
)
def test_installable_live_result_parser_rejects_missing_or_stale_gateway_program(
    mutated_digest: str | None,
) -> None:
    payload, exit_code = live_runner.run_acknowledged(_drivers())
    assert exit_code == 0
    if mutated_digest is None:
        del payload["production_gateway_sidecar_source_sha256"]
    else:
        payload["production_gateway_sidecar_source_sha256"] = mutated_digest

    with pytest.raises(ValueError, match="provider hook live result"):
        parse_provider_hook_live_result(
            json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        )


def test_installable_parser_rejects_superseded_ambiguous_credential_truth_fields() -> None:
    payload, exit_code = live_runner.run_acknowledged(_drivers())
    assert exit_code == 0
    items = payload["provider_evidence"]
    assert isinstance(items, list)
    safety = items[0]["safety"]
    assert isinstance(safety, dict)
    for field in (
        "ambient_provider_credential_source_read",
        "project_credential_source_read",
        "host_credential_source_mounted",
        "project_credential_source_persisted",
        "raw_credential_values_persisted_in_run_artifacts",
    ):
        del safety[field]
    safety["host_credential_source_read"] = False
    safety["raw_credential_values_persisted"] = False
    _recompute_strategy_hash(items[0])

    with pytest.raises(ValueError, match="provider hook live result"):
        parse_provider_hook_live_result(
            json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        )


@pytest.mark.parametrize(
    ("field", "unsafe_value"),
    (
        ("ambient_provider_credential_source_read", True),
        ("project_credential_source_read", False),
        ("host_credential_source_mounted", True),
        ("project_credential_source_persisted", False),
        ("raw_credential_values_persisted_in_run_artifacts", True),
    ),
)
def test_installable_parser_rejects_each_project_credential_source_truth_drift(
    field: str,
    unsafe_value: bool,
) -> None:
    payload, exit_code = live_runner.run_acknowledged(_drivers())
    assert exit_code == 0
    items = payload["provider_evidence"]
    assert isinstance(items, list)
    safety = items[0]["safety"]
    assert isinstance(safety, dict)
    safety[field] = unsafe_value
    _recompute_strategy_hash(items[0])

    with pytest.raises(ValueError, match="provider hook live result"):
        parse_provider_hook_live_result(
            json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        )


def test_provider_cadence_digest_transitively_binds_both_probe_hashes() -> None:
    payload, exit_code = live_runner.run_acknowledged(_drivers())
    assert exit_code == 0
    parsed = parse_provider_hook_live_result(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    )
    claude = parsed.providers[0]
    strategy_items = payload["provider_evidence"]
    assert isinstance(strategy_items, list)
    mutated = dict(strategy_items[0])
    mutated["probe_configuration_sha256"] = "0" * 64
    _recompute_strategy_hash(mutated)
    changed_provider_payload = {
        "schema_version": PROVIDER_HOOK_PROVIDER_EVIDENCE_SCHEMA_VERSION,
        "contract_sha256": parsed.contract_sha256,
        "provider": "claude",
        "project_oauth_source_evidence_sha256": (claude.project_oauth_source_evidence_sha256),
        "strategy_evidence": [
            {
                "implementation_strategy": "cli_resume",
                "canonical_evidence_sha256": mutated["canonical_evidence_sha256"],
            },
            {
                "implementation_strategy": "long_lived_process",
                "canonical_evidence_sha256": claude.strategy_evidence_sha256[1][1],
            },
        ],
    }

    assert (
        hashlib.sha256(
            json.dumps(
                changed_provider_payload,
                sort_keys=True,
                separators=(",", ":"),
            ).encode()
        ).hexdigest()
        != claude.hook_cadence_effect_content_sha256
    )


def _recompute_strategy_hash(item: dict[str, object]) -> None:
    canonical = dict(item)
    canonical.pop("canonical_evidence_sha256", None)
    item["canonical_evidence_sha256"] = hashlib.sha256(
        json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _recompute_project_oauth_lifecycle_hash(
    item: dict[str, object],
) -> None:
    canonical = dict(item)
    canonical.pop("canonical_evidence_sha256", None)
    item["canonical_evidence_sha256"] = hashlib.sha256(
        json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


@pytest.mark.parametrize(
    "mutation",
    (
        "source_contract",
        "materialization_profile",
        "coding_task",
        "readiness_state",
        "readiness_generation",
        "initial_writeback",
        "attempt_order",
        "attempt_generation",
        "attempt_identity",
        "attempt_registration",
        "after_stop",
        "before_seal",
        "release_state",
        "release_generation",
        "destruction",
        "credential_source",
    ),
)
def test_installable_parser_rejects_rehashed_project_oauth_lifecycle_drift(
    mutation: str,
) -> None:
    payload, exit_code = live_runner.run_acknowledged(_drivers())
    assert exit_code == 0
    sources = payload["project_oauth_source_evidence"]
    assert isinstance(sources, list)
    lifecycle = sources[0]
    assert isinstance(lifecycle, dict)
    if mutation == "source_contract":
        lifecycle["source_runtime_profile"]["contract_id"] = "wrong-source"
    elif mutation == "materialization_profile":
        lifecycle["profile_content_sha256"] = "0" * 64
    elif mutation == "coding_task":
        lifecycle["coding_task_id"] = "other-coding-task"
    elif mutation == "readiness_state":
        lifecycle["readiness"]["state"] = "UNCERTAIN"
    elif mutation == "readiness_generation":
        lifecycle["readiness"]["generation"] += 1
    elif mutation == "initial_writeback":
        lifecycle["initial_writeback"]["rotation_writeback_completed"] = False
    elif mutation == "attempt_order":
        lifecycle["attempt_writebacks"].reverse()
    elif mutation == "attempt_generation":
        lifecycle["attempt_writebacks"][0]["generation"] += 1
    elif mutation == "attempt_identity":
        lifecycle["attempt_writebacks"][0]["attempt_id"] = "other-attempt"
    elif mutation == "attempt_registration":
        lifecycle["attempt_writebacks"][0]["registration_context_sha256"] = "0" * 64
    elif mutation == "after_stop":
        lifecycle["attempt_writebacks"][0]["after_agent_process_stop"] = False
    elif mutation == "before_seal":
        lifecycle["attempt_writebacks"][0]["before_agent_phase_seal"] = False
    elif mutation == "release_state":
        lifecycle["release"]["state"] = "IN_USE"
    elif mutation == "release_generation":
        lifecycle["release"]["generation"] += 1
    elif mutation == "destruction":
        lifecycle["release"]["materialization_destruction_proven"] = False
    else:
        lifecycle["credential_source"]["project_credential_source_persisted"] = False
    _recompute_project_oauth_lifecycle_hash(lifecycle)

    with pytest.raises(ValueError, match="provider hook live result"):
        parse_provider_hook_live_result(
            json.dumps(
                payload,
                sort_keys=True,
                separators=(",", ":"),
            ).encode()
        )


def _recompute_dispatch_audit_hash(item: dict[str, object]) -> None:
    canonical = dict(item)
    canonical.pop("canonical_dispatch_audit_sha256", None)
    item["canonical_dispatch_audit_sha256"] = hashlib.sha256(
        json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _recompute_model_runtime_observation_hash(
    strategy: dict[str, object],
) -> None:
    observation = strategy["model_runtime_observation"]
    assert isinstance(observation, dict)
    strategy["model_runtime_observation_sha256"] = hashlib.sha256(
        json.dumps(
            observation,
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()


@pytest.mark.parametrize(
    ("field", "value"),
    (
        ("handler_execution_count", 3),
        ("raw_provider_payload_persisted", True),
        ("provider_payload_base64_persisted", True),
        ("relay_profile_sha256", "0" * 64),
        ("coding_task_identity_sha256", "0" * 64),
    ),
)
def test_installable_parser_rejects_nested_dispatch_audit_tamper_even_after_rehash(
    field: str,
    value: object,
) -> None:
    payload, exit_code = live_runner.run_acknowledged(_drivers())
    assert exit_code == 0
    items = payload["provider_evidence"]
    assert isinstance(items, list)
    strategy = items[0]
    audit = strategy["dispatch_audit_evidence"]
    assert isinstance(audit, dict)

    audit[field] = value
    _recompute_dispatch_audit_hash(audit)
    strategy["dispatch_audit_evidence_sha256"] = audit["canonical_dispatch_audit_sha256"]
    _recompute_strategy_hash(strategy)

    with pytest.raises(ValueError, match="provider hook live result"):
        parse_provider_hook_live_result(
            json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        )


def test_installable_parser_rejects_cross_provider_dispatch_audit_copy_after_rehash() -> None:
    payload, exit_code = live_runner.run_acknowledged(_drivers())
    assert exit_code == 0
    items = payload["provider_evidence"]
    assert isinstance(items, list)
    claude_strategy = items[0]
    codex_strategy = items[2]
    copied_audit = json.loads(json.dumps(codex_strategy["dispatch_audit_evidence"]))
    copied_audit["implementation_strategy"] = "cli_resume"
    _recompute_dispatch_audit_hash(copied_audit)
    claude_strategy["dispatch_audit_evidence"] = copied_audit
    claude_strategy["dispatch_audit_evidence_sha256"] = copied_audit[
        "canonical_dispatch_audit_sha256"
    ]
    _recompute_strategy_hash(claude_strategy)

    with pytest.raises(ValueError, match="provider hook live result"):
        parse_provider_hook_live_result(
            json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        )


@pytest.mark.parametrize(
    ("field", "value"),
    (
        ("raw_request_bodies_persisted", True),
        ("provider", "codex"),
        ("inference_parameter_capture_complete", False),
    ),
)
def test_installable_parser_rejects_nested_model_observation_tamper_after_rehash(
    field: str,
    value: object,
) -> None:
    payload, exit_code = live_runner.run_acknowledged(_drivers())
    assert exit_code == 0
    strategies = payload["provider_evidence"]
    assert isinstance(strategies, list)
    strategy = strategies[0]
    observation = strategy["model_runtime_observation"]
    assert isinstance(observation, dict)

    observation[field] = value
    _recompute_model_runtime_observation_hash(strategy)
    _recompute_strategy_hash(strategy)

    with pytest.raises(ValueError, match="provider hook live result"):
        parse_provider_hook_live_result(
            json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        )


@pytest.mark.parametrize(
    ("field", "value"),
    (
        ("model_received_request_count", 6),
        ("model_provider_request_count", 1),
        ("model_denied_request_count", 4),
        (
            "model_denial_category_counts",
            {"local_catalog_fallback": 4, "route_not_declared": 1},
        ),
    ),
)
def test_installable_parser_rejects_model_gateway_policy_tamper_after_rehash(
    field: str,
    value: object,
) -> None:
    payload, exit_code = live_runner.run_acknowledged(_drivers())
    assert exit_code == 0
    strategies = payload["provider_evidence"]
    assert isinstance(strategies, list)
    codex_cli = strategies[2]
    codex_cli[field] = value
    _recompute_strategy_hash(codex_cli)

    with pytest.raises(ValueError, match="provider hook live result"):
        parse_provider_hook_live_result(
            json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        )


@pytest.mark.parametrize(
    ("field", "value"),
    (
        ("local_catalog_fallback_request_count", 4),
        (
            "local_catalog_fallback_request_counts_before_inference_request",
            [2, 2],
        ),
    ),
)
def test_installable_parser_rejects_catalog_sequence_tamper_after_rehash(
    field: str,
    value: object,
) -> None:
    payload, exit_code = live_runner.run_acknowledged(_drivers())
    assert exit_code == 0
    strategies = payload["provider_evidence"]
    assert isinstance(strategies, list)
    codex_cli = strategies[2]
    observation = codex_cli["model_runtime_observation"]
    assert isinstance(observation, dict)
    observation[field] = value
    _recompute_model_runtime_observation_hash(codex_cli)
    _recompute_strategy_hash(codex_cli)

    with pytest.raises(ValueError, match="provider hook live result"):
        parse_provider_hook_live_result(
            json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        )


def test_installable_parser_rejects_cross_provider_model_observation_copy_after_rehash() -> None:
    payload, exit_code = live_runner.run_acknowledged(_drivers())
    assert exit_code == 0
    strategies = payload["provider_evidence"]
    assert isinstance(strategies, list)
    claude_strategy = strategies[0]
    codex_strategy = strategies[2]

    claude_strategy["model_runtime_observation"] = json.loads(
        json.dumps(codex_strategy["model_runtime_observation"])
    )
    _recompute_model_runtime_observation_hash(claude_strategy)
    _recompute_strategy_hash(claude_strategy)

    with pytest.raises(ValueError, match="provider hook live result"):
        parse_provider_hook_live_result(
            json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        )


def test_installable_parser_rejects_contract_model_drift_in_both_strategies() -> None:
    payload, exit_code = live_runner.run_acknowledged(_drivers())
    assert exit_code == 0
    strategies = payload["provider_evidence"]
    assert isinstance(strategies, list)
    for strategy in strategies[2:]:
        model_runtime = strategy["model_runtime"]
        observation = strategy["model_runtime_observation"]
        assert isinstance(model_runtime, dict)
        assert isinstance(observation, dict)
        observed_runtime = observation["model_runtime"]
        assert isinstance(observed_runtime, dict)
        for runtime in (model_runtime, observed_runtime):
            runtime["requested_model_id"] = "gpt-5.5-codex"
            runtime["resolved_model_id"] = "gpt-5.5-codex"
        _recompute_model_runtime_observation_hash(strategy)
        _recompute_strategy_hash(strategy)

    with pytest.raises(ValueError, match="provider hook live result"):
        parse_provider_hook_live_result(
            json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        )


@pytest.mark.parametrize(
    "mutation",
    (
        "unsafe",
        "unknown",
        "missing",
        "reordered",
        "model",
        "probe",
        "marker",
        "capability",
        "lifecycle",
        "cadence_extra",
        "cadence_reordered",
        "cadence_count",
    ),
)
def test_installable_parser_rejects_invalid_pins_schema_or_canonical_integrity(
    mutation: str,
) -> None:
    payload, exit_code = live_runner.run_acknowledged(_drivers())
    assert exit_code == 0
    items = payload["provider_evidence"]
    assert isinstance(items, list)
    if mutation == "unsafe":
        safety = items[0]["safety"]
        assert isinstance(safety, dict)
        safety["handler_network_access_denied"] = False
        _recompute_strategy_hash(items[0])
    elif mutation == "unknown":
        items[0]["raw_provider_output"] = "raw-provider-secret"
        _recompute_strategy_hash(items[0])
    elif mutation == "missing":
        items.pop()
    elif mutation == "reordered":
        items[0], items[1] = items[1], items[0]
    elif mutation == "probe":
        items[0]["probe_handler_sha256"] = "0" * 64
        _recompute_strategy_hash(items[0])
    elif mutation == "marker":
        marker_digests = items[0]["context_marker_sha256_by_event"]
        assert isinstance(marker_digests, dict)
        marker_digests["PostToolUse"] = "0" * 64
    elif mutation == "capability":
        items[0]["session_end_native_hook_status"] = "native_event_unavailable"
        _recompute_strategy_hash(items[0])
    elif mutation == "lifecycle":
        safety = items[2]["safety"]
        assert isinstance(safety, dict)
        safety["provider_lifecycle_end_observed"] = False
        _recompute_strategy_hash(items[2])
    elif mutation in {"cadence_extra", "cadence_reordered", "cadence_count"}:
        event_order = items[2]["event_order"]
        event_counts = items[2]["event_counts"]
        assert isinstance(event_order, list)
        assert isinstance(event_counts, dict)
        if mutation == "cadence_extra":
            event_order.insert(0, "SessionStart")
            event_counts["SessionStart"] += 1
            items[2]["provider_deliveries_observed"] += 1
            items[2]["unique_hook_dispatch_ids_observed"] += 1
        elif mutation == "cadence_reordered":
            event_order[0], event_order[1] = event_order[1], event_order[0]
        else:
            event_counts["Stop"] += 1
        _recompute_strategy_hash(items[2])
    else:
        model_runtime = items[1]["model_runtime"]
        assert isinstance(model_runtime, dict)
        model_runtime["requested_model_id"] = "different-model"
        _recompute_strategy_hash(items[1])

    with pytest.raises(ValueError, match="provider hook live result"):
        parse_provider_hook_live_result(
            json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        )


def test_installable_live_result_parser_rejects_duplicate_json_keys() -> None:
    with pytest.raises(ValueError, match="provider hook live result"):
        parse_provider_hook_live_result(b'{"schema_version":"x","schema_version":"x"}')


def test_strategy_failure_is_typed_sanitized_and_still_cleans_up(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    claude, codex = _drivers()
    claude.failure = live_runner.ProviderHookLiveGateFailed(
        provider=live_runner.HookLiveProvider.CLAUDE,
        strategy=live_runner.HookImplementationStrategy.LONG_LIVED_PROCESS,
        kind="long_lived_strategy_unsupported",
    )
    monkeypatch.setattr(
        live_runner,
        "build_provider_live_drivers",
        lambda _source: (claude, codex),
    )

    assert live_runner.main(_live_arguments()) == 1

    assert json.loads(capsys.readouterr().out) == {
        "cleanup_proven": True,
        "gate": "claude_long_lived_strategy_unsupported",
        "provider": "claude",
        "schema_version": live_runner.LIVE_RESULT_SCHEMA_VERSION,
        "status": "failed",
    }
    assert claude.close_count == 1
    assert codex.close_count == 0


def test_model_policy_failure_retains_only_bounded_count_diagnostic(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    claude, codex = _drivers()
    codex.failure = live_runner.ProviderHookLiveGateFailed(
        provider=live_runner.HookLiveProvider.CODEX,
        strategy=live_runner.HookImplementationStrategy.CLI_RESUME,
        kind="model_gateway_policy_evidence_mismatch",
        diagnostic=live_runner.ModelGatewayPolicyFailureDiagnostic(
            implementation_strategy=live_runner.HookImplementationStrategy.CLI_RESUME,
            model_received_request_count=16,
            model_provider_request_count=5,
            model_denied_request_count=11,
            model_denial_category_counts=(("local_catalog_fallback", 11),),
            local_catalog_fallback_request_count=11,
            local_catalog_fallback_request_counts_before_inference_request=(3, 2, 2, 3, 1),
        ),
    )
    monkeypatch.setattr(
        live_runner,
        "build_provider_live_drivers",
        lambda _source: (claude, codex),
    )

    assert live_runner.main(_live_arguments()) == 1

    payload = json.loads(capsys.readouterr().out)
    assert payload == {
        "cleanup_proven": True,
        "diagnostic": {
            "implementation_strategy": "cli_resume",
            "local_catalog_fallback_request_count": 11,
            "local_catalog_fallback_request_counts_before_inference_request": [
                3,
                2,
                2,
                3,
                1,
            ],
            "model_denial_category_counts": {"local_catalog_fallback": 11},
            "model_denied_request_count": 11,
            "model_provider_request_count": 5,
            "model_received_request_count": 16,
        },
        "gate": "codex_model_gateway_policy_evidence_mismatch",
        "provider": "codex",
        "schema_version": live_runner.LIVE_RESULT_SCHEMA_VERSION,
        "status": "failed",
    }
    assert "raw-provider-secret" not in json.dumps(payload)
    assert claude.close_count == 1
    assert codex.close_count == 1


def test_cleanup_failure_overrides_provider_failure_without_leaking_details(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    claude, codex = _drivers()
    claude.failure = live_runner.ProviderHookLiveGateFailed(
        provider=live_runner.HookLiveProvider.CLAUDE,
        strategy=live_runner.HookImplementationStrategy.CLI_RESUME,
        kind="provider_event_contract_mismatch",
    )
    claude.cleanup_proven = False
    monkeypatch.setattr(
        live_runner,
        "build_provider_live_drivers",
        lambda _source: (claude, codex),
    )

    assert live_runner.main(_live_arguments()) == 1

    payload = json.loads(capsys.readouterr().out)
    assert payload == {
        "cleanup_proven": False,
        "gate": "claude_cleanup_unproven",
        "provider": "claude",
        "schema_version": live_runner.LIVE_RESULT_SCHEMA_VERSION,
        "status": "failed",
    }
    assert "provider_event_contract_mismatch" not in json.dumps(payload)


def test_cleanup_failure_retains_only_one_closed_operation_name(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    claude, codex = _drivers()
    claude.failure = live_runner.ProviderHookLiveGateFailed(
        provider=live_runner.HookLiveProvider.CLAUDE,
        strategy=live_runner.HookImplementationStrategy.LONG_LIVED_PROCESS,
        kind="live_execution_failed",
    )
    claude.cleanup_proven = False
    claude.cleanup_failure_operation = "before_usage_seal_completed"
    monkeypatch.setattr(
        live_runner,
        "build_provider_live_drivers",
        lambda _source: (claude, codex),
    )

    assert live_runner.main(_live_arguments()) == 1

    assert json.loads(capsys.readouterr().out) == {
        "cleanup_proven": False,
        "gate": "claude_cleanup_unproven_before_usage_seal_completed",
        "provider": "claude",
        "schema_version": live_runner.LIVE_RESULT_SCHEMA_VERSION,
        "status": "failed",
    }


def test_cross_strategy_model_runtime_mismatch_is_a_typed_provider_gate() -> None:
    claude, codex = _drivers()
    claude.evidence = (
        claude.evidence[0],
        _replace_resolved_model(
            claude.evidence[1],
            "claude-sonnet-4-6-20260101",
        ),
    )

    payload, exit_code = live_runner.run_acknowledged((claude, codex))

    assert exit_code == 1
    assert payload == {
        "cleanup_proven": True,
        "gate": "claude_model_runtime_inconsistent_across_strategies",
        "provider": "claude",
        "schema_version": live_runner.LIVE_RESULT_SCHEMA_VERSION,
        "status": "failed",
    }
    assert claude.close_count == 1
    assert codex.close_count == 0


def test_run_wide_model_turn_budget_accepts_sixteen_and_rejects_seventeen() -> None:
    claude, codex = _drivers()
    claude.evidence = tuple(
        replace(item, model_turn_count=5) for item in claude.evidence
    )
    codex.evidence = tuple(
        replace(item, model_turn_count=3) for item in codex.evidence
    )

    passed, passed_exit_code = live_runner.run_acknowledged((claude, codex))

    assert passed_exit_code == 0
    assert passed["gate"] == "none"

    claude, codex = _drivers()
    claude.evidence = tuple(
        replace(item, model_turn_count=5) for item in claude.evidence
    )
    codex.evidence = (
        replace(codex.evidence[0], model_turn_count=3),
        replace(codex.evidence[1], model_turn_count=4),
    )

    failed, failed_exit_code = live_runner.run_acknowledged((claude, codex))

    assert failed_exit_code == 1
    assert failed == {
        "cleanup_proven": True,
        "gate": "codex_model_turn_bound_exceeded",
        "provider": "codex",
        "schema_version": live_runner.LIVE_RESULT_SCHEMA_VERSION,
        "status": "failed",
    }
    assert claude.close_count == 1
    assert codex.close_count == 1


def test_installed_parser_rejects_run_wide_model_turn_budget_drift() -> None:
    payload, exit_code = live_runner.run_acknowledged(_drivers())
    assert exit_code == 0
    items = payload["provider_evidence"]
    assert isinstance(items, list)
    for item, model_turn_count in zip(items, (5, 5, 3, 4), strict=True):
        safety = item["safety"]
        assert isinstance(safety, dict)
        safety["model_turn_count"] = model_turn_count
        _recompute_strategy_hash(item)

    with pytest.raises(ValueError, match="provider hook live result"):
        parse_provider_hook_live_result(
            json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        )


@pytest.mark.parametrize(
    ("mutation", "gate"),
    (
        ({"provider_session_continuity": False}, "provider_session_continuity_unproven"),
        ({"provider_lifecycle_end_observed": False}, "provider_lifecycle_end_unproven"),
        (
            {
                "context_effect_observed_by_event": tuple(
                    (event, event != "PostToolUse") for event in CONTEXT_EFFECT_EVENTS
                )
            },
            "context_injection_unproven",
        ),
        ({"stop_block_observed": False}, "stop_block_unproven"),
        ({"same_dispatch_transport_retry_replayed": False}, "dispatch_retry_unproven"),
        (
            {"identical_payload_dispatches_not_merged": False},
            "identical_payload_dispatches_merged",
        ),
        ({"handler_network_access_denied": False}, "handler_network_denial_unproven"),
        ({"handler_model_access_denied": False}, "handler_model_denial_unproven"),
        ({"raw_provider_output_persisted": True}, "raw_provider_output_persisted"),
        (
            {"ambient_provider_credential_source_read": True},
            "ambient_provider_credential_source_read",
        ),
        (
            {"project_credential_source_read": False},
            "project_credential_source_read_unproven",
        ),
        (
            {"host_credential_source_mounted": True},
            "host_credential_source_mounted",
        ),
        (
            {"project_credential_source_persisted": False},
            "project_credential_source_persistence_unproven",
        ),
        (
            {"raw_credential_values_persisted_in_run_artifacts": True},
            "raw_credential_values_persisted_in_run_artifacts",
        ),
        ({"private_stop_state_reset_proven": False}, "context_injection_unproven"),
        ({"private_stop_state_destroyed": False}, "context_injection_unproven"),
        ({"model_turn_count": 6}, "model_turn_bound_exceeded"),
        ({"model_runtime_observed_at_gateway": False}, "model_runtime_lock_unproven"),
        (
            {"inference_parameter_capture_complete": False},
            "model_request_parameters_unproven",
        ),
        ({"probe_configuration_sha256": "0" * 64}, "stop_probe_asset_mismatch"),
        ({"probe_handler_sha256": "0" * 64}, "stop_probe_asset_mismatch"),
    ),
)
def test_invalid_or_unsafe_provider_evidence_fails_closed(
    mutation: dict[str, object],
    gate: str,
) -> None:
    evidence = replace(
        _evidence(
            live_runner.HookLiveProvider.CLAUDE,
            live_runner.HookImplementationStrategy.CLI_RESUME,
        ),
        **mutation,
    )

    with pytest.raises(live_runner.ProviderHookLiveGateFailed) as raised:
        live_runner.validate_provider_strategy_evidence(evidence)

    assert raised.value.kind == gate


@pytest.mark.parametrize(
    ("provider", "wrong_status"),
    (
        (
            live_runner.HookLiveProvider.CLAUDE,
            live_runner.SessionEndNativeHookStatus.NATIVE_EVENT_UNAVAILABLE,
        ),
        (
            live_runner.HookLiveProvider.CODEX,
            live_runner.SessionEndNativeHookStatus.DELIVERY_OBSERVED,
        ),
    ),
)
def test_session_end_capability_finding_is_provider_specific_and_fail_closed(
    provider: live_runner.HookLiveProvider,
    wrong_status: live_runner.SessionEndNativeHookStatus,
) -> None:
    evidence = replace(
        _evidence(provider, live_runner.HookImplementationStrategy.CLI_RESUME),
        session_end_native_hook_status=wrong_status,
    )

    with pytest.raises(live_runner.ProviderHookLiveGateFailed) as raised:
        live_runner.validate_provider_strategy_evidence(evidence)

    assert raised.value.kind == "session_end_capability_mismatch"


def test_safety_model_runtime_and_probe_hashes_are_byte_bound_into_canonical_evidence() -> None:
    baseline = _evidence(
        live_runner.HookLiveProvider.CLAUDE,
        live_runner.HookImplementationStrategy.CLI_RESUME,
    )
    changed_safety = replace(baseline, model_turn_count=4)
    changed_model = _replace_resolved_model(
        baseline,
        "claude-sonnet-4-6-20260101",
    )
    changed_probe = replace(baseline, probe_handler_sha256="0" * 64)

    assert baseline.sanitized()["canonical_evidence_sha256"] != (
        changed_safety.sanitized()["canonical_evidence_sha256"]
    )
    assert baseline.sanitized()["canonical_evidence_sha256"] != (
        changed_model.sanitized()["canonical_evidence_sha256"]
    )
    assert baseline.sanitized()["canonical_evidence_sha256"] != (
        changed_probe.sanitized()["canonical_evidence_sha256"]
    )


@pytest.mark.parametrize("provider", ("claude", "codex"))
def test_hook_probe_asset_contract_uses_typed_renderer_and_exact_single_executable(
    provider: str,
) -> None:
    assets = build_provider_hook_probe_assets(provider)
    configuration = json.loads(assets.configuration)

    assert assets.probe_configuration_sha256 == (EXPECTED_HOOK_PROBE_CONFIGURATION_SHA256[provider])
    assert assets.probe_handler_sha256 == EXPECTED_HOOK_PROBE_HANDLER_SHA256
    assert len(assets.executables) == 1
    assert tuple(configuration) == ("hooks",)
    expected_events = probe_events_for_provider(provider)
    assert set(configuration["hooks"]) == set(expected_events)
    for event, hook_id in zip(
        expected_events,
        HOOK_PROBE_HOOK_IDS[: len(expected_events)],
        strict=True,
    ):
        command = configuration["hooks"][event][0]["hooks"][0]["command"]
        assert "hook-dispatch-relay" in command
        assert hook_id in command


def test_hook_probe_handler_is_exact_private_state_four_event_asset() -> None:
    assets = build_provider_hook_probe_assets("claude")
    source = assets.executables[0].content

    assert (
        source
        == Path(
            "tools/feasibility_checks/container_execution_hook_init_only/"
            "probe_assets/hook_probe.py"
        ).read_bytes()
    )
    assert b"/run/agent-memory-lab/hook-dispatch/stop-probe-fired" in source
    assert b"O_EXCL" in source
    assert b"O_NOFOLLOW" in source
    assert b"return 2" in source
    assert b"_existing_stop_marker_is_exact" in source
    for forbidden in (
        b"subprocess",
        b"socket",
        b"urllib",
        b"requests",
        b"auth.json",
        b".credentials.json",
    ):
        assert forbidden not in source


@pytest.mark.parametrize("mutation", ("configuration", "missing", "extra"))
def test_hook_probe_asset_contract_rejects_tampered_missing_or_extra_executables(
    mutation: str,
) -> None:
    assets = build_provider_hook_probe_assets("claude")
    if mutation == "configuration":
        changed = replace(assets, configuration=assets.configuration + b" ")
    elif mutation == "missing":
        changed = replace(assets, executables=())
    else:
        changed = replace(
            assets,
            executables=(
                *assets.executables,
                DeterministicFile(
                    relative_path=assets.executables[0].relative_path.with_name("extra.py"),
                    content=b"#!/usr/bin/python3\n",
                ),
            ),
        )

    with pytest.raises(HookProbeAssetContractError):
        validate_provider_hook_probe_assets(changed)


def test_model_request_parameters_are_typed_canonical_and_sanitized() -> None:
    baseline = _evidence(
        live_runner.HookLiveProvider.CODEX,
        live_runner.HookImplementationStrategy.CLI_RESUME,
    )

    with pytest.raises(ValueError, match="model_request_parameters"):
        replace(
            baseline,
            model_request_parameters=(
                ModelRequestParameter("temperature", 0.0),
                ModelRequestParameter("reasoning_effort", "high"),
            ),
        )
    with pytest.raises(ValueError, match="inference-affecting"):
        replace(
            baseline,
            model_request_parameters=(ModelRequestParameter("prompt", "secret"),),
        )


def test_missing_extra_or_inconsistent_events_fail_closed() -> None:
    baseline = _evidence(
        live_runner.HookLiveProvider.CODEX,
        live_runner.HookImplementationStrategy.CLI_RESUME,
    )
    missing_stop = tuple(event for event in baseline.event_order if event != "Stop")
    missing_counts = tuple(
        (event, missing_stop.count(event)) for event in dict.fromkeys(missing_stop)
    )
    with pytest.raises(live_runner.ProviderHookLiveGateFailed) as missing:
        live_runner.validate_provider_strategy_evidence(
            replace(
                baseline,
                event_order=missing_stop,
                event_counts=missing_counts,
                payload_key_sets=tuple(
                    item for item in baseline.payload_key_sets if item[0] != "Stop"
                ),
                provider_deliveries_observed=len(missing_stop),
                unique_hook_dispatch_ids_observed=len(missing_stop),
            )
        )
    assert missing.value.kind == "provider_event_contract_mismatch"

    with pytest.raises(live_runner.ProviderHookLiveGateFailed) as inconsistent:
        live_runner.validate_provider_strategy_evidence(
            replace(baseline, event_counts=(("SessionStart", 99),))
        )
    assert inconsistent.value.kind == "provider_event_count_mismatch"


@pytest.mark.parametrize("mutation", ("extra", "reordered"))
def test_exact_provider_cadence_rejects_extra_or_reordered_events(
    mutation: str,
) -> None:
    baseline = _evidence(
        live_runner.HookLiveProvider.CODEX,
        live_runner.HookImplementationStrategy.CLI_RESUME,
    )
    events = list(baseline.event_order)
    if mutation == "extra":
        events.insert(0, "SessionStart")
    else:
        events[0], events[1] = events[1], events[0]
    event_order = tuple(events)
    event_counts = tuple((event, event_order.count(event)) for event in dict.fromkeys(event_order))
    changed = replace(
        baseline,
        event_order=event_order,
        event_counts=event_counts,
        provider_deliveries_observed=len(event_order),
        unique_hook_dispatch_ids_observed=len(event_order),
    )

    with pytest.raises(live_runner.ProviderHookLiveGateFailed) as raised:
        live_runner.validate_provider_strategy_evidence(changed)

    assert raised.value.kind == "provider_event_contract_mismatch"


def test_contract_hash_is_bound_into_each_live_request() -> None:
    request = live_runner.build_provider_live_request(live_runner.HookLiveProvider.CLAUDE)
    canonical = json.dumps(
        live_runner.build_contract(), sort_keys=True, separators=(",", ":")
    ).encode()

    assert request.contract_sha256 == hashlib.sha256(canonical).hexdigest()

    with pytest.raises(ValueError, match="probe hashes"):
        replace(request, expected_probe_handler_sha256="0" * 64)
    with pytest.raises(ValueError, match="context nonce"):
        replace(request, context_nonce_sha256="0" * 64)
    with pytest.raises(ValueError, match="context nonce"):
        replace(request, private_context_nonce_path="/workspace/context-nonce")
    with pytest.raises(ValueError, match="context nonce"):
        replace(
            request,
            initial_task_prompt=(
                request.initial_task_prompt
                + " "
                + dict(PrivateContextNoncePlan(request.context_nonce).markers_by_event)[
                    "SessionStart"
                ]
            ),
        )


def test_contract_pins_the_complete_provider_process_control_invocation() -> None:
    pins = live_runner.build_contract()["pins"]

    assert pins["provider_process_control_invocation"] == (
        provider_process_control_invocation_descriptor()
    )
    assert pins["provider_process_control_invocation_contract_id"] == (
        PROVIDER_PROCESS_CONTROL_INVOCATION_CONTRACT_ID
    )
    assert pins["provider_process_control_invocation_sha256"] == (
        PROVIDER_PROCESS_CONTROL_INVOCATION_SHA256
    )


@pytest.mark.parametrize(
    ("driver_type", "provider"),
    (
        (ClaudeProviderNativeHookLiveDriver, live_runner.HookLiveProvider.CLAUDE),
        (CodexProviderNativeHookLiveDriver, live_runner.HookLiveProvider.CODEX),
    ),
)
def test_provider_local_driver_constructs_its_live_surface_only_on_run(
    driver_type: type[ClaudeProviderNativeHookLiveDriver] | type[CodexProviderNativeHookLiveDriver],
    provider: live_runner.HookLiveProvider,
) -> None:
    events: list[str] = []
    request = live_runner.build_provider_live_request(provider)
    expected = tuple(
        _evidence(provider, strategy, context_nonce=request.context_nonce)
        for strategy in live_runner.HookImplementationStrategy
    )

    class _Surface:
        def run(
            self,
            request: live_runner.ProviderHookLiveRequest,
        ) -> tuple[bytes, ...]:
            assert request.provider is provider
            events.append("run")
            return tuple(_capture_wire(item) for item in expected)

        def close(self) -> bool:
            events.append("close")
            return True

    def factory() -> _Surface:
        events.append("construct")
        return _Surface()

    driver = driver_type(surface_factory=factory)
    assert events == []

    observed = driver.run(request)

    assert observed == expected
    assert events == ["construct", "run"]
    assert driver.close() is True
    assert events == ["construct", "run", "close"]


@pytest.mark.parametrize(
    ("driver_type", "provider"),
    (
        (ClaudeProviderNativeHookLiveDriver, live_runner.HookLiveProvider.CLAUDE),
        (CodexProviderNativeHookLiveDriver, live_runner.HookLiveProvider.CODEX),
    ),
)
def test_provider_local_driver_rejects_nonserialized_or_raw_capture_wire(
    driver_type: type[ClaudeProviderNativeHookLiveDriver] | type[CodexProviderNativeHookLiveDriver],
    provider: live_runner.HookLiveProvider,
) -> None:
    class _Surface:
        def run(self, request: live_runner.ProviderHookLiveRequest) -> tuple[object, ...]:
            del request
            return ({"raw_provider_output": "raw-provider-secret"}, object())

        def close(self) -> bool:
            return True

    driver = driver_type(surface_factory=_Surface)

    with pytest.raises(live_runner.ProviderHookLiveGateFailed) as raised:
        driver.run(live_runner.build_provider_live_request(provider))

    assert raised.value.kind == "sanitized_capture_envelope_unproven"
    assert "raw-provider-secret" not in str(raised.value)
    assert driver.close() is True


@pytest.mark.parametrize(
    ("surface_type", "provider"),
    (
        (ClaudeProductionHookLiveSurface, live_runner.HookLiveProvider.CLAUDE),
        (CodexProductionHookLiveSurface, live_runner.HookLiveProvider.CODEX),
    ),
)
def test_production_composition_sequences_fake_docker_oauth_and_model_gateway(
    surface_type: type[ClaudeProductionHookLiveSurface] | type[CodexProductionHookLiveSurface],
    provider: live_runner.HookLiveProvider,
) -> None:
    events: list[str] = []
    evidence = tuple(
        _evidence(provider, strategy) for strategy in live_runner.HookImplementationStrategy
    )

    class _Docker:
        def open(
            self,
            request: live_runner.ProviderHookLiveRequest,
            probe_assets: ProviderHookProbeAssets,
        ) -> None:
            assert request.provider is provider
            assert probe_assets.provider == provider.value
            assert probe_assets.probe_configuration_sha256 == (
                request.expected_probe_configuration_sha256
            )
            assert probe_assets.probe_handler_sha256 == (request.expected_probe_handler_sha256)
            events.append("docker:open")

        def run_strategy(
            self,
            request: live_runner.ProviderHookLiveRequest,
            strategy: live_runner.HookImplementationStrategy,
        ) -> bytes:
            assert request.provider is provider
            events.append(f"docker:run:{strategy.value}")
            strategy_index = tuple(live_runner.HookImplementationStrategy).index(strategy)
            return _capture_wire(evidence[strategy_index])

        def close(self) -> bool:
            events.append("docker:close")
            return True

    class _OAuth:
        def bootstrap_isolated(
            self,
            *,
            docker: object,
            request: live_runner.ProviderHookLiveRequest,
        ) -> bool:
            assert isinstance(docker, _Docker)
            assert request.provider is provider
            events.append("oauth:bootstrap")
            return True

    class _ModelGateway:
        def prove_declared_routes(
            self,
            *,
            docker: object,
            request: live_runner.ProviderHookLiveRequest,
        ) -> bool:
            assert isinstance(docker, _Docker)
            assert request.provider is provider
            events.append("model:routes")
            return True

        def validate_strategy_capture(
            self,
            *,
            docker: object,
            request: live_runner.ProviderHookLiveRequest,
            strategy: live_runner.HookImplementationStrategy,
            capture: bytes,
        ) -> bool:
            assert isinstance(docker, _Docker)
            assert request.provider is provider
            assert capture == _capture_wire(
                evidence[tuple(live_runner.HookImplementationStrategy).index(strategy)]
            )
            events.append(f"model:validate:{strategy.value}")
            return True

    surface = surface_type(
        docker=_Docker(),
        oauth=_OAuth(),
        model_gateway=_ModelGateway(),
    )
    request = live_runner.build_provider_live_request(provider)

    captures = surface.run(request)

    assert captures == tuple(_capture_wire(item) for item in evidence)
    assert events == [
        "docker:open",
        "model:routes",
        "oauth:bootstrap",
        "docker:run:cli_resume",
        "model:validate:cli_resume",
        "docker:run:long_lived_process",
        "model:validate:long_lived_process",
    ]
    assert surface.close() is True
    assert events[-1] == "docker:close"


@pytest.mark.parametrize(
    ("surface_type", "provider"),
    (
        (ClaudeProductionHookLiveSurface, live_runner.HookLiveProvider.CLAUDE),
        (CodexProductionHookLiveSurface, live_runner.HookLiveProvider.CODEX),
    ),
)
def test_production_composition_retains_closed_oauth_bootstrap_failure_phase(
    surface_type: type[ClaudeProductionHookLiveSurface] | type[CodexProductionHookLiveSurface],
    provider: live_runner.HookLiveProvider,
) -> None:
    class _Docker:
        def open(self, *_args: object, **_kwargs: object) -> None:
            return None

        def close(self) -> bool:
            return True

    class _OAuth:
        bootstrap_failure_stage = "provider_refresh_process"

        def bootstrap_isolated(self, **_kwargs: object) -> bool:
            return False

    class _ModelGateway:
        def prove_declared_routes(self, **_kwargs: object) -> bool:
            return True

    surface = surface_type(
        docker=_Docker(),
        oauth=_OAuth(),
        model_gateway=_ModelGateway(),
    )

    with pytest.raises(live_runner.ProviderHookLiveGateFailed) as raised:
        surface.run(live_runner.build_provider_live_request(provider))

    assert (
        raised.value.kind
        == "isolated_credential_bootstrap_unproven_provider_refresh_process"
    )
    assert surface.close() is True


@pytest.mark.parametrize(
    ("surface_builder", "provider"),
    (
        (build_claude_production_hook_live_surface, live_runner.HookLiveProvider.CLAUDE),
        (build_codex_production_hook_live_surface, live_runner.HookLiveProvider.CODEX),
    ),
)
def test_default_production_composition_validates_probe_then_fails_before_external_actions(
    surface_builder,
    provider: live_runner.HookLiveProvider,
) -> None:
    surface = surface_builder()

    with pytest.raises(live_runner.ProviderHookLiveGateFailed) as raised:
        surface.run(live_runner.build_provider_live_request(provider))

    assert raised.value.kind == "hook_sidecar_mount_unproven"
    assert surface.close() is True


@pytest.mark.parametrize(
    ("surface_type", "provider"),
    (
        (ClaudeProductionHookLiveSurface, live_runner.HookLiveProvider.CLAUDE),
        (CodexProductionHookLiveSurface, live_runner.HookLiveProvider.CODEX),
    ),
)
def test_production_composition_rejects_probe_tamper_before_docker_oauth_or_model(
    surface_type: type[ClaudeProductionHookLiveSurface] | type[CodexProductionHookLiveSurface],
    provider: live_runner.HookLiveProvider,
) -> None:
    events: list[str] = []
    canonical = build_provider_hook_probe_assets(provider.value)
    tampered = replace(canonical, configuration=canonical.configuration + b" ")

    class _Docker:
        def open(self, *args: object, **kwargs: object) -> None:
            del args, kwargs
            events.append("docker")

        def run_strategy(self, *args: object, **kwargs: object) -> bytes:
            del args, kwargs
            raise AssertionError("strategy must not run")

        def close(self) -> bool:
            events.append("close")
            return True

    class _OAuth:
        def bootstrap_isolated(self, **kwargs: object) -> bool:
            del kwargs
            events.append("oauth")
            return True

    class _Model:
        def prove_declared_routes(self, **kwargs: object) -> bool:
            del kwargs
            events.append("model")
            return True

        def validate_strategy_capture(self, **kwargs: object) -> bool:
            del kwargs
            raise AssertionError("capture must not exist")

    surface = surface_type(
        docker=_Docker(),
        oauth=_OAuth(),
        model_gateway=_Model(),
        probe_asset_loader=lambda _provider: tampered,
    )

    with pytest.raises(live_runner.ProviderHookLiveGateFailed) as raised:
        surface.run(live_runner.build_provider_live_request(provider))

    assert raised.value.kind == "stop_probe_asset_mismatch"
    assert events == []
    assert surface.close() is True
    assert events == ["close"]


@pytest.mark.parametrize(
    ("driver", "wrong_provider"),
    (
        (
            ClaudeProviderNativeHookLiveDriver(surface_factory=lambda: None),
            live_runner.HookLiveProvider.CODEX,
        ),
        (
            CodexProviderNativeHookLiveDriver(surface_factory=lambda: None),
            live_runner.HookLiveProvider.CLAUDE,
        ),
    ),
)
def test_provider_local_driver_rejects_cross_provider_request_before_surface_creation(
    driver: ClaudeProviderNativeHookLiveDriver | CodexProviderNativeHookLiveDriver,
    wrong_provider: live_runner.HookLiveProvider,
) -> None:
    with pytest.raises(ValueError, match="provider request"):
        driver.run(live_runner.build_provider_live_request(wrong_provider))

    assert driver.close() is True


def _capture_wire(evidence: live_runner.ProviderHookStrategyEvidence) -> bytes:
    return (
        json.dumps(
            {
                "schema_version": live_runner.SANITIZED_CAPTURE_SCHEMA_VERSION,
                **evidence.sanitized(),
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
        + b"\n"
    )


def test_strict_sanitized_capture_parser_reconstructs_only_typed_evidence() -> None:
    expected = _evidence(
        live_runner.HookLiveProvider.CLAUDE,
        live_runner.HookImplementationStrategy.CLI_RESUME,
    )

    observed = live_runner.parse_provider_hook_sanitized_capture(
        _capture_wire(expected),
        expected_provider=expected.provider,
        expected_strategy=expected.implementation_strategy,
    )

    assert observed == expected

    with pytest.raises(ValueError, match="sanitized capture") as raised:
        live_runner.parse_provider_hook_sanitized_capture(
            _capture_wire(expected),
            expected_provider=expected.provider,
            expected_strategy=expected.implementation_strategy,
            expected_context_nonce_sha256="0" * 64,
            expected_context_marker_sha256_by_event=expected.context_marker_sha256_by_event,
        )
    assert raised.value.stage == "request_binding"

    mutated = json.loads(_capture_wire(expected))
    mutated["context_marker_sha256_by_event"]["PostToolUse"] = "0" * 64
    _recompute_strategy_hash(mutated)
    with pytest.raises(ValueError, match="sanitized capture"):
        live_runner.parse_provider_hook_sanitized_capture(
            json.dumps(mutated, sort_keys=True, separators=(",", ":")).encode(),
            expected_provider=expected.provider,
            expected_strategy=expected.implementation_strategy,
            expected_context_nonce_sha256=expected.context_nonce_sha256,
            expected_context_marker_sha256_by_event=expected.context_marker_sha256_by_event,
        )


@pytest.mark.parametrize(
    "mutation",
    (
        {"raw_provider_output": "raw-provider-secret"},
        {"provider": "codex"},
        {"implementation_strategy": "long_lived_process"},
        {"schema_version": "unsupported"},
        {"canonical_evidence_sha256": "0" * 64},
    ),
)
def test_sanitized_capture_rejects_unknown_or_mismatched_wire(
    mutation: dict[str, object],
) -> None:
    expected = _evidence(
        live_runner.HookLiveProvider.CLAUDE,
        live_runner.HookImplementationStrategy.CLI_RESUME,
    )
    payload = json.loads(_capture_wire(expected))
    payload.update(mutation)

    with pytest.raises(ValueError, match="sanitized capture"):
        live_runner.parse_provider_hook_sanitized_capture(
            json.dumps(payload).encode(),
            expected_provider=expected.provider,
            expected_strategy=expected.implementation_strategy,
        )


def test_sanitized_capture_rejects_superseded_ambiguous_credential_truth_fields() -> None:
    expected = _evidence(
        live_runner.HookLiveProvider.CLAUDE,
        live_runner.HookImplementationStrategy.CLI_RESUME,
    )
    payload = json.loads(_capture_wire(expected))
    safety = payload["safety"]
    assert isinstance(safety, dict)
    for field in (
        "ambient_provider_credential_source_read",
        "project_credential_source_read",
        "host_credential_source_mounted",
        "project_credential_source_persisted",
        "raw_credential_values_persisted_in_run_artifacts",
    ):
        del safety[field]
    safety["host_credential_source_read"] = False
    safety["raw_credential_values_persisted"] = False
    _recompute_strategy_hash(payload)

    with pytest.raises(ValueError, match="sanitized capture"):
        live_runner.parse_provider_hook_sanitized_capture(
            json.dumps(payload).encode(),
            expected_provider=expected.provider,
            expected_strategy=expected.implementation_strategy,
        )


def test_sanitized_capture_preserves_one_typed_policy_gate_without_details() -> None:
    expected = _evidence(
        live_runner.HookLiveProvider.CODEX,
        live_runner.HookImplementationStrategy.CLI_RESUME,
    )
    payload = json.loads(_capture_wire(expected))
    safety = payload["safety"]
    assert isinstance(safety, dict)
    safety["declared_gateway_only"] = False
    _recompute_strategy_hash(payload)

    with pytest.raises(live_runner.ProviderHookLiveGateFailed) as raised:
        live_runner.parse_provider_hook_sanitized_capture(
            json.dumps(payload).encode(),
            expected_provider=expected.provider,
            expected_strategy=expected.implementation_strategy,
        )

    assert raised.value.kind == "declared_gateway_route_unproven"
    assert str(raised.value) == "declared_gateway_route_unproven"


def test_sanitized_capture_rejects_duplicate_keys_and_oversize_input() -> None:
    with pytest.raises(ValueError, match="sanitized capture"):
        live_runner.parse_provider_hook_sanitized_capture(
            b'{"schema_version":"x","schema_version":"x"}',
            expected_provider=live_runner.HookLiveProvider.CLAUDE,
            expected_strategy=live_runner.HookImplementationStrategy.CLI_RESUME,
        )
    with pytest.raises(ValueError, match="sanitized capture"):
        live_runner.parse_provider_hook_sanitized_capture(
            b"{" + (b"x" * (64 * 1024)) + b"}",
            expected_provider=live_runner.HookLiveProvider.CLAUDE,
            expected_strategy=live_runner.HookImplementationStrategy.CLI_RESUME,
        )


def test_claude_provider_output_is_reduced_to_four_effect_bits_without_retention() -> None:
    nonce = "AML-HOOK-CONTEXT-cccccccccccccccccccccccccccccccc"
    markers = " ".join(marker for _event, marker in context_markers_by_event(nonce))
    raw = bytearray(
        "\n".join(
            json.dumps(event, separators=(",", ":"))
            for event in (
                {"type": "system", "session_id": "claude-session"},
                {
                    "type": "hook_response",
                    "session_id": "claude-session",
                    "raw_hook_output": "must-not-be-retained",
                },
                {
                    "type": "assistant",
                    "session_id": "claude-session",
                    "message": {"content": [{"type": "tool_use", "id": "tool-1", "name": "Bash"}]},
                },
                {
                    "type": "assistant",
                    "session_id": "claude-session",
                    "message": {"content": [{"type": "text", "text": markers}]},
                },
                {
                    "type": "result",
                    "session_id": "claude-session",
                    "subtype": "success",
                    "is_error": False,
                    "num_turns": 3,
                    "result": markers,
                },
            )
        ).encode()
    )

    observation = sanitize_claude_hook_turn_output(raw, context_nonce=nonce)

    assert observation.model_turn_count == 3
    assert observation.tool_action_count == 1
    assert observation.assistant_message_count == 2
    assert observation.context_effect_observed_by_event == tuple(
        (event, True) for event in CONTEXT_EFFECT_EVENTS
    )
    assert len(observation.session_identity_sha256) == 64
    assert raw == bytearray()
    assert "claude-session" not in repr(observation)
    assert nonce not in repr(observation)


def test_codex_provider_output_is_reduced_to_four_effect_bits_without_retention() -> None:
    nonce = "AML-HOOK-CONTEXT-dddddddddddddddddddddddddddddddd"
    markers = " ".join(marker for _event, marker in context_markers_by_event(nonce))
    raw = bytearray(
        "\n".join(
            json.dumps(event, separators=(",", ":"))
            for event in (
                {"type": "thread.started", "thread_id": "codex-thread"},
                {
                    "type": "item.completed",
                    "item": {"id": "tool-1", "type": "command_execution"},
                },
                {
                    "type": "hook_response",
                    "raw_hook_output": "must-not-be-retained",
                },
                {
                    "type": "item.completed",
                    "item": {
                        "id": "message-1",
                        "type": "agent_message",
                        "text": markers,
                    },
                },
                {"type": "turn.completed"},
            )
        ).encode()
    )

    observation = sanitize_codex_hook_turn_output(raw, context_nonce=nonce)

    assert observation.completed_turn_count == 1
    assert observation.tool_action_count == 1
    assert observation.assistant_message_count == 1
    assert observation.context_effect_observed_by_event == tuple(
        (event, True) for event in CONTEXT_EFFECT_EVENTS
    )
    assert len(observation.thread_identity_sha256) == 64
    assert raw == bytearray()
    assert "codex-thread" not in repr(observation)
    assert nonce not in repr(observation)


@pytest.mark.parametrize(
    ("sanitizer", "label"),
    (
        (sanitize_claude_hook_turn_output, "Claude"),
        (sanitize_codex_hook_turn_output, "Codex"),
    ),
)
def test_provider_output_sanitizer_clears_owned_invalid_buffer_and_returns_fixed_error(
    sanitizer,
    label: str,
) -> None:
    raw = bytearray(b"raw-provider-secret")

    with pytest.raises(ValueError, match=f"{label} hook turn output is invalid") as raised:
        sanitizer(raw, context_nonce="AML-HOOK-CONTEXT-eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee")

    assert raw == bytearray()
    assert "raw-provider-secret" not in str(raised.value)


def test_claude_cli_resume_builder_keeps_hooks_tools_and_declared_gateways_exact() -> None:
    session_id = UUID("12345678-1234-4234-9234-123456789abc")

    first = build_claude_hook_cli_resume_arguments(
        container_name="claude-agent",
        model_gateway_name="claude-model",
        oauth_gateway_name="claude-oauth",
        session_id=session_id,
        attempt_number=1,
        prompt="first prompt",
    )
    second = build_claude_hook_cli_resume_arguments(
        container_name="claude-agent",
        model_gateway_name="claude-model",
        oauth_gateway_name="claude-oauth",
        session_id=session_id,
        attempt_number=2,
        prompt="second prompt",
    )

    assert first[:3] == ("exec", "--workdir", "/workspace")
    assert first[-4:] == ("--session-id", str(session_id), "--", "first prompt")
    assert second[-4:] == ("--resume", str(session_id), "--", "second prompt")
    assert "--include-hook-events" in first
    assert first[first.index("--model") : first.index("--model") + 2] == (
        "--model",
        "claude-sonnet-4-5",
    )
    assert first[first.index("--allowedTools") : first.index("--allowedTools") + 2] == (
        "--allowedTools",
        "Bash",
    )
    assert "--dangerously-skip-permissions" not in first
    assert "--mount" not in first
    assert "ANTHROPIC_BASE_URL=http://claude-model:8080" in first
    assert "HTTPS_PROXY=http://claude-oauth:8082" in first


def test_claude_long_lived_builder_is_one_streaming_process_without_prompt() -> None:
    arguments = build_claude_hook_long_lived_arguments(
        container_name="claude-agent",
        model_gateway_name="claude-model",
        oauth_gateway_name="claude-oauth",
        session_id=UUID("12345678-1234-4234-9234-123456789abc"),
    )

    assert arguments[:4] == ("exec", "--interactive", "--workdir", "/workspace")
    assert arguments[-2:] == ("--input-format", "stream-json")
    assert "--include-hook-events" in arguments
    assert arguments[arguments.index("--model") : arguments.index("--model") + 2] == (
        "--model",
        "claude-sonnet-4-5",
    )
    assert "streamed-separately" not in arguments
    assert "--resume" not in arguments


def test_codex_cli_resume_builder_keeps_hooks_config_and_declared_gateways_exact() -> None:
    first = build_codex_hook_cli_resume_arguments(
        container_name="codex-agent",
        model_gateway_name="codex-model",
        oauth_gateway_name="codex-oauth",
        prompt="first prompt",
        provider_thread_id=None,
    )
    second = build_codex_hook_cli_resume_arguments(
        container_name="codex-agent",
        model_gateway_name="codex-model",
        oauth_gateway_name="codex-oauth",
        prompt="second prompt",
        provider_thread_id="thread-123",
    )

    assert first[:3] == ("exec", "--workdir", "/workspace")
    assert "HTTPS_PROXY=http://codex-oauth:8082" in first
    codex_index = first.index("codex")
    assert first[codex_index + 1 : codex_index + 21] == (
        "--disable",
        "plugins",
        "--disable",
        "remote_plugin",
        "--disable",
        "apps",
        "--config",
        'model_provider="aml_local"',
        "--config",
        'model_providers.aml_local.name="AML Local"',
        "--config",
        'model_providers.aml_local.base_url="http://codex-model:8080/backend-api/codex"',
        "--config",
        'model_providers.aml_local.wire_api="responses"',
        "--config",
        "model_providers.aml_local.requires_openai_auth=true",
        "--config",
        "model_providers.aml_local.supports_websockets=false",
        "--config",
        'model_reasoning_effort="high"',
    )
    assert first[first.index("--model") : first.index("--model") + 2] == (
        "--model",
        "gpt-5.6-sol",
    )
    assert all("chatgpt_base_url" not in argument for argument in first)
    assert all("model_catalog_json" not in argument for argument in first)
    assert first[-2:] == ("--", "first prompt")
    assert "resume" not in first
    assert second[-3:] == ("thread-123", "--", "second prompt")
    assert "resume" in second
    assert "--ignore-user-config" not in first
    assert "--dangerously-bypass-approvals-and-sandbox" not in first
    assert "--dangerously-bypass-hook-trust" not in first
    assert "--mount" not in first


def test_codex_long_lived_builder_uses_pinned_app_server_stdio_candidate() -> None:
    arguments = build_codex_hook_long_lived_arguments(
        container_name="codex-agent",
        model_gateway_name="codex-model",
        oauth_gateway_name="codex-oauth",
    )

    assert arguments[:4] == ("exec", "--interactive", "--workdir", "/workspace")
    assert arguments[-3:] == ("app-server", "--listen", "stdio://")
    assert arguments.count("--disable") == 3
    assert all(value in arguments for value in ("plugins", "remote_plugin", "apps"))
    assert 'model_provider="aml_local"' in arguments
    assert (
        "model_providers.aml_local.base_url=" '"http://codex-model:8080/backend-api/codex"'
    ) in arguments
    assert "model_providers.aml_local.requires_openai_auth=true" in arguments
    assert "model_providers.aml_local.supports_websockets=false" in arguments
    assert all("chatgpt_base_url" not in argument for argument in arguments)
    assert all("model_catalog_json" not in argument for argument in arguments)
    assert "--dangerously-bypass-approvals-and-sandbox" not in arguments


def test_h2_model_runtime_matches_pinned_live_request_envelopes() -> None:
    claude = _h2_model_runtime(live_runner.HookLiveProvider.CLAUDE)
    codex = _h2_model_runtime(live_runner.HookLiveProvider.CODEX)

    assert claude == ModelRuntimeDeclaration(
        requested_model_id="claude-sonnet-4-5",
        resolved_model_id="claude-sonnet-4-5-20250929",
        model_request_parameters=(
            ModelRequestParameter("max_tokens", 32000),
            ModelRequestParameter("thinking_budget_tokens", 31999),
        ),
    )
    assert codex == ModelRuntimeDeclaration(
        requested_model_id="gpt-5.6-sol",
        resolved_model_id="gpt-5.6-sol",
        model_request_parameters=(
            ModelRequestParameter("parallel_tool_calls", False),
            ModelRequestParameter("reasoning_effort", "high"),
            ModelRequestParameter("verbosity", "low"),
        ),
    )
