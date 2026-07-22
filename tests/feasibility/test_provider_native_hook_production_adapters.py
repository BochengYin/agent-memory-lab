from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

import pytest

from agent_memory_lab.execution.codex_workspace_write_seccomp import (
    CODEX_WORKSPACE_WRITE_SECCOMP_CONTENT_SHA256,
    CODEX_WORKSPACE_WRITE_SECCOMP_CONTRACT_ID,
    staged_codex_workspace_write_seccomp_security_opt,
)
from tools.feasibility_checks._support.container_credential_store import (
    CREDENTIAL_STORE_ROOT_CAPABILITIES,
)
from tools.feasibility_checks._support.device_authorization_bootstrap import (
    CODEX_DEVICE_AUTHORIZATION_URL,
    DeviceAuthorizationBootstrapFailure,
    DeviceAuthorizationBootstrapFailureKind,
    DeviceAuthorizationBootstrapResult,
    DeviceAuthorizationPrompt,
)
from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh.oauth_execution import (  # noqa: E501
    ClaudeSubscriptionLoginEvidence,
)
from tools.feasibility_checks.container_execution_hook_init_only import live_runner
from tools.feasibility_checks.container_execution_hook_init_only.claude_live_runner import (
    ClaudeOfficialUserAssistedOAuthBootstrap,
    ClaudeProductionHookAdapter,
    build_claude_production_hook_live_surface,
)
from tools.feasibility_checks.container_execution_hook_init_only.codex_live_runner import (
    CodexOfficialUserAssistedOAuthBootstrap,
    CodexProductionHookAdapter,
    build_codex_production_hook_live_surface,
)
from tools.feasibility_checks.container_execution_hook_init_only.context_nonce_contract import (
    CONTEXT_EFFECT_EVENTS,
    PRIVATE_STOP_MARKER_PATH,
    PrivateHookProbeStateDestroyEvidence,
    PrivateHookProbeStateStageEvidence,
    context_markers_by_event,
)
from tools.feasibility_checks.container_execution_hook_init_only.probe_asset_contract import (
    build_provider_hook_probe_assets,
)
from tools.feasibility_checks.container_execution_hook_init_only.production_live_adapter import (
    ProductionHookIsolationPlan,
    ProductionHookProviderCloseEvidence,
    ProductionHookRawCapture,
    ProductionHookRuntimeNames,
    ProductionHookStrategyCloseEvidence,
    ProductionHookStrategyPlan,
    build_production_hook_isolation_plan,
)


def _jsonl(*events: dict[str, object]) -> bytearray:
    return bytearray(
        "\n".join(json.dumps(event, separators=(",", ":")) for event in events).encode()
    )


def _claude_turn(
    nonce: str,
    *,
    session_id: str = "claude-live-session",
    events=CONTEXT_EFFECT_EVENTS,
) -> bytearray:
    markers_by_event = dict(context_markers_by_event(nonce))
    markers = " ".join(markers_by_event[event] for event in events)
    return _jsonl(
        {"type": "system", "session_id": session_id},
        {
            "type": "assistant",
            "session_id": session_id,
            "message": {
                "content": [
                    {"type": "tool_use", "id": "tool-1", "name": "Bash"},
                    {"type": "text", "text": markers},
                ]
            },
        },
        {
            "type": "result",
            "session_id": session_id,
            "subtype": "success",
            "is_error": False,
            "num_turns": 1,
            "result": markers,
        },
    )


def _codex_turn(
    nonce: str,
    *,
    thread_id: str = "codex-live-thread",
    events=CONTEXT_EFFECT_EVENTS,
) -> bytearray:
    markers_by_event = dict(context_markers_by_event(nonce))
    markers = " ".join(markers_by_event[event] for event in events)
    return _jsonl(
        {"type": "thread.started", "thread_id": thread_id},
        {
            "type": "item.completed",
            "item": {"id": "tool-1", "type": "command_execution"},
        },
        {
            "type": "item.completed",
            "item": {"id": "message-1", "type": "agent_message", "text": markers},
        },
        {"type": "turn.completed"},
    )


@dataclass
class _FakeProductionRuntime:
    provider: live_runner.HookLiveProvider
    long_lived_contract_proven: bool = True
    fail_bootstrap: bool = False
    bootstrap_failure_stage: str | None = None
    fail_activate: bool = False
    activation_failure_stage: str | None = None
    fail_execute: bool = False
    fail_barrier_action: str | None = None
    split_context_markers: bool = False
    omitted_context_event: str | None = None
    invalid_stage_proof: bool = False
    invalid_destroy_proof: bool = False
    export_gate_kind: str | None = None
    fail_export: bool = False

    def __post_init__(self) -> None:
        self.events: list[str] = []
        self.plans: list[ProductionHookStrategyPlan] = []
        self.raw_buffers: list[bytearray] = []
        self.stop_marker_present = False

    def open(self, *, request, probe_assets, isolation_plan) -> ProductionHookRuntimeNames:
        assert request.provider is self.provider
        assert probe_assets.provider == self.provider.value
        assert isolation_plan == build_production_hook_isolation_plan()
        self.events.append("open")
        return ProductionHookRuntimeNames(
            agent_container_name=f"{self.provider.value}-agent",
            model_gateway_name=f"{self.provider.value}-model",
            oauth_gateway_name=f"{self.provider.value}-oauth",
        )

    def prove_declared_routes(self) -> bool:
        self.events.append("routes")
        return True

    def bootstrap_official_user_assisted(self) -> bool:
        self.events.append("oauth")
        return not self.fail_bootstrap

    def supports_long_lived_command_contract(self) -> bool:
        self.events.append("long-lived-contract")
        return self.long_lived_contract_proven

    def activate_strategy(self, strategy, *, hard_timeout_seconds: int) -> bool:
        assert hard_timeout_seconds == 300
        self.events.append(f"activate:{strategy.value}")
        return not self.fail_activate

    def stage_private_hook_probe_state(self, strategy, *, plan):
        self.events.append(f"nonce-stage:{strategy.value}")
        assert self.stop_marker_present is False
        return PrivateHookProbeStateStageEvidence(
            context_nonce_sha256=(
                "0" * 64 if self.invalid_stage_proof else plan.context_nonce_sha256
            ),
            private_path=plan.private_path,
            file_mode="0600",
            owner_uid=0,
            owner_gid=0,
            created_with_o_excl=True,
            opened_with_o_nofollow=True,
            link_count_one=True,
            file_fsynced=True,
            parent_fsynced=True,
            agent_nonce_file_not_visible=True,
            socket_volume_nonce_file_absent=True,
            stop_marker_path=PRIVATE_STOP_MARKER_PATH,
            stop_marker_absent_before_strategy=True,
            stop_marker_reset_parent_fsynced=True,
        )

    def execute_strategy(
        self,
        plan: ProductionHookStrategyPlan,
    ) -> ProductionHookRawCapture:
        self.events.append(f"execute:{plan.strategy}")
        self.plans.append(plan)
        self.stop_marker_present = True
        if self.fail_execute:
            raise RuntimeError("raw-provider-secret")
        turn_factory = (
            _claude_turn if self.provider is live_runner.HookLiveProvider.CLAUDE else _codex_turn
        )
        admitted_events = tuple(
            event for event in CONTEXT_EFFECT_EVENTS if event != self.omitted_context_event
        )
        event_sets = (
            (admitted_events[:2], admitted_events[2:])
            if self.split_context_markers
            else (admitted_events, admitted_events)
        )
        turns = tuple(turn_factory(plan.context_nonce, events=events) for events in event_sets)
        stderr = bytearray(b"raw-provider-stderr")
        self.raw_buffers.extend((*turns, stderr))
        return ProductionHookRawCapture(turn_outputs=turns, stderr=stderr)

    def close_strategy(self, strategy, *, plan) -> ProductionHookStrategyCloseEvidence:
        self.events.append(f"revoke:{strategy.value}")
        if self.fail_barrier_action == "revoke":
            raise RuntimeError("revoke failed")
        self.events.append(f"stop:{strategy.value}")
        if self.fail_barrier_action == "stop":
            raise RuntimeError("stop failed")
        self.events.append(f"drain:{strategy.value}")
        if self.fail_barrier_action == "drain":
            raise RuntimeError("drain failed")
        self.events.append(f"nonce-destroy:{strategy.value}")
        stop_marker_was_present = self.stop_marker_present
        self.stop_marker_present = False
        private_state = PrivateHookProbeStateDestroyEvidence(
            context_nonce_sha256=(
                "0" * 64 if self.invalid_destroy_proof else plan.context_nonce_sha256
            ),
            private_path=plan.private_path,
            unlinked=True,
            parent_fsynced=True,
            lstat_absence_proven=True,
            stop_marker_path=PRIVATE_STOP_MARKER_PATH,
            stop_marker_was_present=stop_marker_was_present,
            stop_marker_unlinked=stop_marker_was_present,
            stop_marker_parent_fsynced=True,
            stop_marker_lstat_absence_proven=True,
        )
        if private_state.proves(plan) is not True:
            raise RuntimeError("private state destroy failed")
        self.events.append(f"seal:{strategy.value}")
        return ProductionHookStrategyCloseEvidence(
            provider=ProductionHookProviderCloseEvidence(
                barrier_completed=True,
                provider_lifecycle_end_observed=True,
                sealed_and_revoked=True,
            ),
            private_state=private_state,
        )

    def export_sanitized_capture(
        self,
        strategy,
        *,
        turn_observations,
        private_hook_probe_state_stage_evidence,
        private_hook_probe_state_destroy_evidence,
        provider_lifecycle_end_observed,
    ) -> bytes:
        assert all(buffer == bytearray() for buffer in self.raw_buffers)
        assert len(turn_observations) == 2
        assert turn_observations[0].provider_identity_sha256 == (
            turn_observations[1].provider_identity_sha256
        )
        assert all(
            any(dict(item.context_effect_observed_by_event)[event] for item in turn_observations)
            for event in CONTEXT_EFFECT_EVENTS
        )
        assert private_hook_probe_state_stage_evidence.file_mode == "0600"
        assert private_hook_probe_state_stage_evidence.stop_marker_absent_before_strategy is True
        assert private_hook_probe_state_destroy_evidence.lstat_absence_proven is True
        assert private_hook_probe_state_destroy_evidence.stop_marker_lstat_absence_proven is True
        assert provider_lifecycle_end_observed is True
        if self.export_gate_kind is not None:
            raise live_runner.ProviderHookLiveGateFailed(
                provider=self.provider,
                strategy=strategy,
                kind=self.export_gate_kind,
            )
        if self.fail_export:
            raise RuntimeError("raw-provider-secret")
        self.events.append(f"export:{strategy.value}")
        return f"sanitized:{strategy.value}".encode()

    def validate_model_gateway_capture(self, strategy, capture: bytes) -> bool:
        assert capture == f"sanitized:{strategy.value}".encode()
        self.events.append(f"model:{strategy.value}")
        return True

    def close_resources(self) -> bool:
        self.events.append("close")
        return True


def test_production_isolation_plan_is_exact_and_has_no_host_or_secret_source() -> None:
    plan = build_production_hook_isolation_plan()

    assert plan.agent_user == "10001:10001"
    assert plan.agent_read_only is True
    assert plan.agent_network_mode == "internal-declared-gateways-only"
    assert plan.agent_hook_socket_mount_read_only is True
    assert plan.agent_home_storage == "tmpfs"
    assert plan.agent_workspace_storage == "tmpfs"
    assert plan.agent_credential_storage == "tmpfs"
    assert plan.sidecar_user == "0:0"
    assert plan.sidecar_read_only is True
    assert plan.sidecar_network_mode == "none"
    assert plan.sidecar_private_state_storage == "tmpfs"
    assert plan.host_mounts == ()
    assert plan.log_driver == "none"
    assert plan.codex_agent_seccomp_contract_id == CODEX_WORKSPACE_WRITE_SECCOMP_CONTRACT_ID
    assert (
        plan.codex_agent_seccomp_profile_content_sha256
        == CODEX_WORKSPACE_WRITE_SECCOMP_CONTENT_SHA256
    )

    claude_agent_options = plan.build_agent_create_options(
        provider=live_runner.HookLiveProvider.CLAUDE,
        internal_network_name="aml-internal",
        socket_volume_name="aml-hook-socket",
    )
    with staged_codex_workspace_write_seccomp_security_opt() as security_opt:
        staged_profile = Path(security_opt.removeprefix("seccomp="))
        codex_agent_options = plan.build_agent_create_options(
            provider=live_runner.HookLiveProvider.CODEX,
            internal_network_name="aml-internal",
            socket_volume_name="aml-hook-socket",
            codex_seccomp_security_opt=security_opt,
        )
        assert staged_profile.is_file()
        assert staged_profile.stat().st_mode & 0o777 == 0o400
    assert not staged_profile.exists()
    sidecar_options = plan.build_sidecar_create_options(
        socket_volume_name="aml-hook-socket",
        source_volume_name="aml-hook-source",
    )
    assert "--read-only" in claude_agent_options
    assert "--read-only" in codex_agent_options
    assert "--read-only" in sidecar_options
    assert "--network" in claude_agent_options
    assert claude_agent_options[claude_agent_options.index("--network") + 1] == "aml-internal"
    assert codex_agent_options[codex_agent_options.index("--network") + 1] == "aml-internal"
    assert sidecar_options[sidecar_options.index("--network") + 1] == "none"
    claude_security_options = tuple(
        claude_agent_options[index + 1]
        for index, value in enumerate(claude_agent_options[:-1])
        if value == "--security-opt"
    )
    codex_security_options = tuple(
        codex_agent_options[index + 1]
        for index, value in enumerate(codex_agent_options[:-1])
        if value == "--security-opt"
    )
    sidecar_security_options = tuple(
        sidecar_options[index + 1]
        for index, value in enumerate(sidecar_options[:-1])
        if value == "--security-opt"
    )
    assert claude_security_options == ("no-new-privileges",)
    assert codex_security_options == (
        security_opt,
        "no-new-privileges",
    )
    assert sidecar_security_options == ("no-new-privileges",)
    assert not any(
        "unconfined" in value.casefold() or "bypass" in value.casefold()
        for value in (
            *claude_security_options,
            *codex_security_options,
            *sidecar_security_options,
        )
    )
    for options in (claude_agent_options, codex_agent_options, sidecar_options):
        assert "--privileged" not in options
    for agent_options in (claude_agent_options, codex_agent_options):
        assert agent_options[agent_options.index("--cap-drop") + 1] == "ALL"
        assert (
            tuple(
                agent_options[index + 1]
                for index, value in enumerate(agent_options[:-1])
                if value == "--cap-add"
            )
            == CREDENTIAL_STORE_ROOT_CAPABILITIES
        )
    assert "--cap-add" not in sidecar_options
    expected_raw_tool_mask = (
        "type=tmpfs,destination=/opt/agent-memory-lab/raw-tools,tmpfs-mode=0700,tmpfs-size=64k"
    )
    for agent_options in (claude_agent_options, codex_agent_options):
        tmpfs_options = tuple(
            agent_options[index + 1]
            for index, option in enumerate(agent_options[:-1])
            if option == "--tmpfs"
        )
        assert (
            "/credential-store:rw,nosuid,nodev,noexec,uid=0,gid=0,mode=0711,size=64m"
        ) in tmpfs_options
        assert len(tmpfs_options) == 4
        mount_options = tuple(
            agent_options[index + 1]
            for index, option in enumerate(agent_options[:-1])
            if option == "--mount"
        )
        assert mount_options.count(expected_raw_tool_mask) == 1
    assert "--pull" not in claude_agent_options
    assert "--name" not in claude_agent_options
    assert "create" not in claude_agent_options
    assert not any(value.startswith("sha256:") for value in claude_agent_options)
    assert not any(
        "type=bind" in value
        for value in (*claude_agent_options, *codex_agent_options, *sidecar_options)
    )
    assert not any(".codex" in value or ".claude" in value for value in sidecar_options)


@pytest.mark.parametrize(
    "overrides",
    (
        {"codex_agent_seccomp_contract_id": "different-contract"},
        {"codex_agent_seccomp_profile_content_sha256": "0" * 64},
    ),
)
def test_production_isolation_plan_rejects_codex_seccomp_pin_drift(
    overrides: dict[str, str],
) -> None:
    with pytest.raises(ValueError, match="isolation plan"):
        ProductionHookIsolationPlan(**overrides)


def test_production_isolation_plan_rejects_non_typed_provider() -> None:
    with pytest.raises(ValueError, match="provider"):
        build_production_hook_isolation_plan().build_agent_create_options(
            provider="codex",  # type: ignore[arg-type]
            internal_network_name="aml-internal",
            socket_volume_name="aml-hook-socket",
        )


def test_production_isolation_plan_requires_staged_seccomp_only_for_codex() -> None:
    plan = build_production_hook_isolation_plan()

    with pytest.raises(ValueError, match="staged seccomp"):
        plan.build_agent_create_options(
            provider=live_runner.HookLiveProvider.CODEX,
            internal_network_name="aml-internal",
            socket_volume_name="aml-hook-socket",
        )
    with pytest.raises(ValueError, match="Codex-only"):
        plan.build_agent_create_options(
            provider=live_runner.HookLiveProvider.CLAUDE,
            internal_network_name="aml-internal",
            socket_volume_name="aml-hook-socket",
            codex_seccomp_security_opt="seccomp=/tmp/profile.json",
        )
    for unsafe in ("seccomp=unconfined", "seccomp=/tmp/bypass-profile.json"):
        with pytest.raises(ValueError, match="staged seccomp"):
            plan.build_agent_create_options(
                provider=live_runner.HookLiveProvider.CODEX,
                internal_network_name="aml-internal",
                socket_volume_name="aml-hook-socket",
                codex_seccomp_security_opt=unsafe,
            )


def test_official_user_assisted_oauth_seams_accept_only_sanitized_success_evidence() -> None:
    claude_success = ClaudeSubscriptionLoginEvidence(
        official_claudeai_flow_used=True,
        user_assisted_handoff_completed=True,
        official_browser_url_allowlisted=True,
        pinned_authorization_query_shape_validated=True,
        one_time_values_registered_before_relay=True,
        raw_bootstrap_streams_not_persisted=True,
        credential_materialized_in_tmpfs=True,
        attempts_can_run_headless=True,
        post_login_retained_evidence_scanned=True,
        post_login_retained_evidence_secret_free=True,
        raw_output_bounded=True,
        raw_output_not_persisted=True,
        handoff_secrets_not_returned=True,
    )
    claude = ClaudeOfficialUserAssistedOAuthBootstrap(lambda: claude_success)
    assert claude.bootstrap_official_user_assisted() is True

    codex_success = DeviceAuthorizationBootstrapResult(
        prompt=DeviceAuthorizationPrompt(
            verification_url=CODEX_DEVICE_AUTHORIZATION_URL,
            user_code="ABCD-12345",
        )
    )
    codex = CodexOfficialUserAssistedOAuthBootstrap(lambda: codex_success)
    assert codex.bootstrap_official_user_assisted() is True

    codex_failure = DeviceAuthorizationBootstrapResult(
        prompt=None,
        failure=DeviceAuthorizationBootstrapFailure(
            DeviceAuthorizationBootstrapFailureKind.PROCESS_FAILED
        ),
    )
    assert (
        CodexOfficialUserAssistedOAuthBootstrap(
            lambda: codex_failure
        ).bootstrap_official_user_assisted()
        is False
    )


@pytest.mark.parametrize(
    ("provider", "adapter_type"),
    (
        (live_runner.HookLiveProvider.CLAUDE, ClaudeProductionHookAdapter),
        (live_runner.HookLiveProvider.CODEX, CodexProductionHookAdapter),
    ),
)
def test_concrete_adapter_proxies_closed_oauth_bootstrap_failure_stage(
    provider: live_runner.HookLiveProvider,
    adapter_type,
) -> None:
    runtime = _FakeProductionRuntime(
        provider,
        fail_bootstrap=True,
        bootstrap_failure_stage="credential_scan",
    )
    adapter = adapter_type(runtime=runtime)
    request = live_runner.build_provider_live_request(provider)
    adapter.open(request, build_provider_hook_probe_assets(provider.value))

    assert adapter.bootstrap_isolated(docker=adapter, request=request) is False
    assert adapter.bootstrap_failure_stage == "credential_scan"
    assert adapter.close() is True


@pytest.mark.parametrize(
    ("provider", "adapter_type"),
    (
        (live_runner.HookLiveProvider.CLAUDE, ClaudeProductionHookAdapter),
        (live_runner.HookLiveProvider.CODEX, CodexProductionHookAdapter),
    ),
)
def test_concrete_adapter_runs_both_exact_strategy_plans_and_closes_each_barrier(
    provider: live_runner.HookLiveProvider,
    adapter_type,
) -> None:
    runtime = _FakeProductionRuntime(provider)
    adapter = adapter_type(runtime=runtime)
    request = live_runner.build_provider_live_request(provider)
    adapter.open(request, build_provider_hook_probe_assets(provider.value))
    assert adapter.prove_declared_routes(docker=adapter, request=request) is True
    assert adapter.bootstrap_isolated(docker=adapter, request=request) is True

    for strategy in live_runner.HookImplementationStrategy:
        capture = adapter.run_strategy(request, strategy)
        assert capture == f"sanitized:{strategy.value}".encode()
        assert (
            adapter.validate_strategy_capture(
                docker=adapter,
                request=request,
                strategy=strategy,
                capture=capture,
            )
            is True
        )

    assert adapter.close() is True
    assert all(buffer == bytearray() for buffer in runtime.raw_buffers)
    assert [plan.strategy for plan in runtime.plans] == [
        "cli_resume",
        "long_lived_process",
    ]
    cli_resume, long_lived = runtime.plans
    assert len(cli_resume.docker_exec_argument_sets) == (
        2 if provider is live_runner.HookLiveProvider.CLAUDE else 1
    )
    assert len(long_lived.docker_exec_argument_sets) == 1
    assert cli_resume.prompts == (
        request.initial_task_prompt,
        request.public_feedback_prompt,
    )
    assert long_lived.prompts == cli_resume.prompts
    assert runtime.events == [
        "open",
        "routes",
        "oauth",
        "nonce-stage:cli_resume",
        "activate:cli_resume",
        "execute:cli_resume",
        "revoke:cli_resume",
        "stop:cli_resume",
        "drain:cli_resume",
        "nonce-destroy:cli_resume",
        "seal:cli_resume",
        "export:cli_resume",
        "model:cli_resume",
        "long-lived-contract",
        "nonce-stage:long_lived_process",
        "activate:long_lived_process",
        "execute:long_lived_process",
        "revoke:long_lived_process",
        "stop:long_lived_process",
        "drain:long_lived_process",
        "nonce-destroy:long_lived_process",
        "seal:long_lived_process",
        "export:long_lived_process",
        "model:long_lived_process",
        "close",
    ]


@pytest.mark.parametrize(
    ("provider", "adapter_type"),
    (
        (live_runner.HookLiveProvider.CLAUDE, ClaudeProductionHookAdapter),
        (live_runner.HookLiveProvider.CODEX, CodexProductionHookAdapter),
    ),
)
def test_adapter_aggregates_complementary_turns_but_requires_every_event_marker(
    provider: live_runner.HookLiveProvider,
    adapter_type,
) -> None:
    request = live_runner.build_provider_live_request(provider)
    runtime = _FakeProductionRuntime(provider, split_context_markers=True)
    adapter = adapter_type(runtime=runtime)
    adapter.open(request, build_provider_hook_probe_assets(provider.value))

    assert (
        adapter.run_strategy(request, live_runner.HookImplementationStrategy.CLI_RESUME)
        == b"sanitized:cli_resume"
    )
    assert adapter.close() is True

    missing_runtime = _FakeProductionRuntime(
        provider,
        split_context_markers=True,
        omitted_context_event="PostToolUse",
    )
    missing_adapter = adapter_type(runtime=missing_runtime)
    missing_request = live_runner.build_provider_live_request(provider)
    missing_adapter.open(
        missing_request,
        build_provider_hook_probe_assets(provider.value),
    )

    with pytest.raises(live_runner.ProviderHookLiveGateFailed) as raised:
        missing_adapter.run_strategy(
            missing_request,
            live_runner.HookImplementationStrategy.CLI_RESUME,
        )

    assert raised.value.kind == "provider_turn_observation_unproven"
    assert all(buffer == bytearray() for buffer in missing_runtime.raw_buffers)
    assert "export:cli_resume" not in missing_runtime.events
    assert missing_adapter.close() is True


def test_claude_adapter_uses_one_uuidv4_for_both_cli_resume_processes() -> None:
    runtime = _FakeProductionRuntime(live_runner.HookLiveProvider.CLAUDE)
    adapter = ClaudeProductionHookAdapter(
        runtime=runtime,
        session_id_factory=lambda: UUID("12345678-1234-4234-9234-123456789abc"),
    )
    request = live_runner.build_provider_live_request(live_runner.HookLiveProvider.CLAUDE)
    adapter.open(request, build_provider_hook_probe_assets("claude"))
    adapter.run_strategy(request, live_runner.HookImplementationStrategy.CLI_RESUME)

    first, second = runtime.plans[0].docker_exec_argument_sets
    assert first[-4:] == (
        "--session-id",
        "12345678-1234-4234-9234-123456789abc",
        "--",
        request.initial_task_prompt,
    )
    assert second[-4:] == (
        "--resume",
        "12345678-1234-4234-9234-123456789abc",
        "--",
        request.public_feedback_prompt,
    )


def test_codex_adapter_leaves_resume_thread_resolution_to_sanitized_runtime_boundary() -> None:
    runtime = _FakeProductionRuntime(live_runner.HookLiveProvider.CODEX)
    adapter = CodexProductionHookAdapter(runtime=runtime)
    request = live_runner.build_provider_live_request(live_runner.HookLiveProvider.CODEX)
    adapter.open(request, build_provider_hook_probe_assets("codex"))
    adapter.run_strategy(request, live_runner.HookImplementationStrategy.CLI_RESUME)

    (first,) = runtime.plans[0].docker_exec_argument_sets
    assert first[-2:] == ("--", request.initial_task_prompt)
    assert runtime.plans[0].resume_requires_first_turn_identity is True
    second = runtime.plans[0].build_deferred_resume_arguments("codex-live-thread")
    assert second[-3:] == (
        "codex-live-thread",
        "--",
        request.public_feedback_prompt,
    )


@pytest.mark.parametrize(
    ("provider", "adapter_type"),
    (
        (live_runner.HookLiveProvider.CLAUDE, ClaudeProductionHookAdapter),
        (live_runner.HookLiveProvider.CODEX, CodexProductionHookAdapter),
    ),
)
def test_execution_failure_still_revokes_stops_drains_and_seals_before_close(
    provider: live_runner.HookLiveProvider,
    adapter_type,
) -> None:
    runtime = _FakeProductionRuntime(provider, fail_execute=True)
    adapter = adapter_type(runtime=runtime)
    request = live_runner.build_provider_live_request(provider)
    adapter.open(request, build_provider_hook_probe_assets(provider.value))

    with pytest.raises(live_runner.ProviderHookLiveGateFailed) as raised:
        adapter.run_strategy(request, live_runner.HookImplementationStrategy.CLI_RESUME)

    assert raised.value.kind == "live_execution_failed"
    assert runtime.events[-5:] == [
        "revoke:cli_resume",
        "stop:cli_resume",
        "drain:cli_resume",
        "nonce-destroy:cli_resume",
        "seal:cli_resume",
    ]
    assert "raw-provider-secret" not in str(raised.value)
    assert adapter.close() is True
    assert runtime.events[-1] == "close"


def test_activation_failure_is_retained_as_the_cleanup_precondition() -> None:
    provider = live_runner.HookLiveProvider.CLAUDE
    runtime = _FakeProductionRuntime(
        provider,
        fail_activate=True,
        activation_failure_stage="dispatch_prefix",
    )
    adapter = ClaudeProductionHookAdapter(runtime=runtime)
    request = live_runner.build_provider_live_request(provider)
    adapter.open(request, build_provider_hook_probe_assets(provider.value))

    with pytest.raises(live_runner.ProviderHookLiveGateFailed) as raised:
        adapter.run_strategy(request, live_runner.HookImplementationStrategy.CLI_RESUME)

    assert raised.value.kind == "live_execution_failed"
    assert adapter.close() is True
    assert adapter.cleanup_failure_operation == "strategy_activation_dispatch_prefix"


@pytest.mark.parametrize("failed_action", ("revoke", "stop", "drain"))
def test_incomplete_barrier_prefix_never_seals_or_claims_revoked(failed_action: str) -> None:
    provider = live_runner.HookLiveProvider.CLAUDE
    runtime = _FakeProductionRuntime(provider, fail_barrier_action=failed_action)
    adapter = ClaudeProductionHookAdapter(runtime=runtime)
    request = live_runner.build_provider_live_request(provider)
    adapter.open(request, build_provider_hook_probe_assets(provider.value))

    with pytest.raises(live_runner.ProviderHookLiveGateFailed) as raised:
        adapter.run_strategy(request, live_runner.HookImplementationStrategy.CLI_RESUME)

    assert raised.value.kind == "cleanup_unproven"
    assert "revoke:cli_resume" in runtime.events
    assert ("stop:cli_resume" in runtime.events) is (failed_action != "revoke")
    assert ("drain:cli_resume" in runtime.events) is (failed_action == "drain")
    assert "seal:cli_resume" not in runtime.events
    assert adapter.close() is False
    assert adapter.cleanup_failure_operation == "strategy_close"
    assert runtime.events[-1] == "close"
    assert "seal:cli_resume" not in runtime.events


def test_nonce_stage_digest_mismatch_fails_context_gate_after_proven_absence() -> None:
    provider = live_runner.HookLiveProvider.CLAUDE
    runtime = _FakeProductionRuntime(provider, invalid_stage_proof=True)
    adapter = ClaudeProductionHookAdapter(runtime=runtime)
    request = live_runner.build_provider_live_request(provider)
    adapter.open(request, build_provider_hook_probe_assets(provider.value))

    with pytest.raises(live_runner.ProviderHookLiveGateFailed) as raised:
        adapter.run_strategy(request, live_runner.HookImplementationStrategy.CLI_RESUME)

    assert raised.value.kind == "context_injection_unproven"
    assert "activate:cli_resume" not in runtime.events
    assert runtime.events[-2:] == ["nonce-destroy:cli_resume", "seal:cli_resume"]
    assert adapter.close() is True


def test_nonce_absence_digest_mismatch_never_seals_and_cleanup_remains_unproven() -> None:
    provider = live_runner.HookLiveProvider.CLAUDE
    runtime = _FakeProductionRuntime(provider, invalid_destroy_proof=True)
    adapter = ClaudeProductionHookAdapter(runtime=runtime)
    request = live_runner.build_provider_live_request(provider)
    adapter.open(request, build_provider_hook_probe_assets(provider.value))

    with pytest.raises(live_runner.ProviderHookLiveGateFailed) as raised:
        adapter.run_strategy(request, live_runner.HookImplementationStrategy.CLI_RESUME)

    assert raised.value.kind == "cleanup_unproven"
    assert "seal:cli_resume" not in runtime.events
    assert adapter.close() is False
    assert runtime.events[-1] == "close"
    assert "seal:cli_resume" not in runtime.events


def test_missing_gateway_model_telemetry_is_preserved_as_one_typed_live_gate() -> None:
    provider = live_runner.HookLiveProvider.CLAUDE
    runtime = _FakeProductionRuntime(
        provider,
        export_gate_kind="model_runtime_telemetry_unavailable",
    )
    adapter = ClaudeProductionHookAdapter(runtime=runtime)
    request = live_runner.build_provider_live_request(provider)
    adapter.open(request, build_provider_hook_probe_assets(provider.value))

    with pytest.raises(live_runner.ProviderHookLiveGateFailed) as raised:
        adapter.run_strategy(
            request,
            live_runner.HookImplementationStrategy.CLI_RESUME,
        )

    assert raised.value.kind == "model_runtime_telemetry_unavailable"
    assert "seal:cli_resume" in runtime.events
    assert adapter.close() is True
    assert adapter.close() is False
    assert runtime.events[-1] == "close"


def test_unexpected_capture_export_failure_is_typed_without_raw_details() -> None:
    provider = live_runner.HookLiveProvider.CODEX
    runtime = _FakeProductionRuntime(provider, fail_export=True)
    adapter = CodexProductionHookAdapter(runtime=runtime)
    request = live_runner.build_provider_live_request(provider)
    adapter.open(request, build_provider_hook_probe_assets(provider.value))

    with pytest.raises(live_runner.ProviderHookLiveGateFailed) as raised:
        adapter.run_strategy(
            request,
            live_runner.HookImplementationStrategy.CLI_RESUME,
        )

    assert raised.value.kind == "sanitized_capture_export_unproven"
    assert "raw-provider-secret" not in str(raised.value)
    assert adapter.close() is True


@pytest.mark.parametrize(
    ("surface_builder", "provider"),
    (
        (build_claude_production_hook_live_surface, live_runner.HookLiveProvider.CLAUDE),
        (build_codex_production_hook_live_surface, live_runner.HookLiveProvider.CODEX),
    ),
)
def test_default_concrete_adapter_retains_sidecar_mount_gate_without_external_action(
    surface_builder,
    provider: live_runner.HookLiveProvider,
) -> None:
    surface = surface_builder()

    with pytest.raises(live_runner.ProviderHookLiveGateFailed) as raised:
        surface.run(live_runner.build_provider_live_request(provider))

    assert raised.value.kind == "hook_sidecar_mount_unproven"
    assert surface.close() is True
