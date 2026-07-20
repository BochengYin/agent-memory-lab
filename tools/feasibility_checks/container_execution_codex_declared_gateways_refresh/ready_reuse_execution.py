"""READY-only Codex refresh execution over the project OAuth source."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from agent_memory_lab.authentication import AgentProvider
from agent_memory_lab.authentication.official_oauth import (
    CredentialRotationObservationPoint,
)
from agent_memory_lab.authentication.project_oauth_keychain_store import (
    ProjectOAuthKeychainState,
    ProjectOAuthReadinessReceipt,
)
from agent_memory_lab.execution.oauth_feasibility_live_evidence.codex import (
    CodexEnvironmentCloseClockEvidence,
    ControlledDnsProbeEvidence,
)
from agent_memory_lab.execution.oauth_feasibility_live_evidence.codex_ready_reuse import (
    CODEX_PRODUCTION_AGENT_IMAGE_CONTENT_ID,
    CODEX_READY_REUSE_ATTEMPT_IDS,
    CODEX_READY_REUSE_CODING_TASK_ID,
    CodexReadyReuseEvidence,
    require_passing_codex_ready_reuse_evidence,
)
from agent_memory_lab.execution.oauth_feasibility_live_evidence.project_source import (
    ProjectOAuthAttemptWritebackEvidence,
    ProjectOAuthLifecycleEvidence,
    build_project_oauth_lifecycle_evidence,
)
from agent_memory_lab.implementations.agents.codex.agent import (
    CodexCodingAgent,
)
from agent_memory_lab.implementations.authentication.project_oauth_coding_task_credentials import (
    ProjectOAuthCodingTaskCredentialController,
    ProjectOAuthInitialCredentialMaterialization,
)
from agent_memory_lab.implementations.authentication.project_oauth_source_runtime import (
    ProjectOAuthSourceRuntimeConfiguration,
)
from agent_memory_lab.models.agent import (
    FinalizeCodingTaskSessionRequest,
    StartCodingTaskSessionRequest,
)
from agent_memory_lab.models.policies import AttemptPolicy
from tools.feasibility_checks._support.container_credential_store import (
    ContainerCredentialStoreAction,
)
from tools.feasibility_checks._support.isolated_credential_store_observer import (
    IsolatedCredentialStoreObserver,
)
from tools.feasibility_checks._support.isolated_docker_client import (
    IsolatedDockerClient,
)

from .check import (
    _DIRECT_NETWORK_PROBE_SCRIPT,
    AGENT_DEADLINE_SECONDS,
    AUTH_GATEWAY_NAME,
    CHECK_NAME,
    MODEL_GATEWAY_NAME,
    PINNED_CODEX_MODEL,
    PINNED_DOCKER_SHA256,
    CodexDeclaredGatewaysRefreshCheckFailed,
    _agent_container_create_arguments,
    _close_topology_under_deadline,
    _CodexDeclaredGatewaysTransport,
    _credential_store_is_private,
    _DisposableDeclaredGatewayTopology,
    _execute_provider_attempt,
    _force_expired_access,
    _forced_expiry_marker_is_present,
    _prepare_codex_home,
    _read_isolated_auth_state,
    _read_snapshot,
    _run_boolean_probe,
    _session_continuity_prompts,
    _verify_agent_device_write_lockdown,
)
from .ready_reuse_tool_isolation import (
    CodexReadyReuseToolIsolationEvidence,
)


@dataclass(frozen=True)
class CodexReadyReusePlan:
    """One non-interactive two-Attempt Codex refresh plan."""

    source_runtime_configuration: ProjectOAuthSourceRuntimeConfiguration
    readiness: ProjectOAuthReadinessReceipt
    production_agent_image_content_id: str
    production_tool_isolation: CodexReadyReuseToolIsolationEvidence
    close_timeout_seconds: int
    environment_close_timeout_seconds: int
    agent_phase_timeout_seconds: int = AGENT_DEADLINE_SECONDS
    credential_materialization_timeout_seconds: int = 120

    def __post_init__(self) -> None:
        if type(self.source_runtime_configuration) is not ProjectOAuthSourceRuntimeConfiguration:
            raise TypeError("source_runtime_configuration must be exact project OAuth runtime")
        if (
            type(self.readiness) is not ProjectOAuthReadinessReceipt
            or self.readiness.provider is not AgentProvider.CODEX
            or self.readiness.state is not ProjectOAuthKeychainState.READY
            or self.readiness.ready is not True
            or self.readiness.generation <= 0
        ):
            raise ValueError("Codex project OAuth READY preflight is invalid")
        if self.production_agent_image_content_id != CODEX_PRODUCTION_AGENT_IMAGE_CONTENT_ID:
            raise ValueError("Codex production Agent image is invalid")
        if (
            type(self.production_tool_isolation) is not CodexReadyReuseToolIsolationEvidence
            or not self.production_tool_isolation.all_proven
        ):
            raise ValueError("Codex production tool isolation is unproven")
        if self.agent_phase_timeout_seconds != AGENT_DEADLINE_SECONDS:
            raise ValueError("the canonical Codex Agent deadline is 7200 seconds")
        if (
            type(self.close_timeout_seconds) is not int
            or not 1 <= self.close_timeout_seconds < self.agent_phase_timeout_seconds
        ):
            raise ValueError("close_timeout_seconds is invalid")
        if (
            type(self.environment_close_timeout_seconds) is not int
            or not 1 <= self.environment_close_timeout_seconds < self.agent_phase_timeout_seconds
        ):
            raise ValueError("environment_close_timeout_seconds is invalid")
        if (
            type(self.credential_materialization_timeout_seconds) is not int
            or self.credential_materialization_timeout_seconds <= 0
        ):
            raise ValueError("credential materialization timeout is invalid")


class CodexReadyReuseCredentialLifecycle(Protocol):
    """Small seam around one project OAuth CodingTask controller."""

    def materialize_and_persist_initial_generation(
        self,
        *,
        timeout_seconds: float,
    ) -> bool: ...

    def persist_stopped_attempt_rotation(
        self,
        *,
        attempt_id: str,
        timeout_seconds: float,
    ) -> bool: ...

    def release_after_environment_close(
        self,
        *,
        agent_container_destruction_proven: bool,
    ) -> bool: ...

    def evidence(self) -> ProjectOAuthLifecycleEvidence: ...

    def abandon(self) -> None: ...


class CodexProjectOAuthReadyReuseLifecycle:
    """Adapt the production CodingTask controller to the v3 execution seam."""

    def __init__(
        self,
        *,
        controller: ProjectOAuthCodingTaskCredentialController,
        readiness: ProjectOAuthReadinessReceipt,
        source_runtime_configuration: ProjectOAuthSourceRuntimeConfiguration,
    ) -> None:
        if type(controller) is not ProjectOAuthCodingTaskCredentialController:
            raise TypeError("controller must be a ProjectOAuthCodingTaskCredentialController")
        if (
            type(readiness) is not ProjectOAuthReadinessReceipt
            or readiness.provider is not AgentProvider.CODEX
            or readiness.state is not ProjectOAuthKeychainState.READY
            or readiness.ready is not True
        ):
            raise ValueError("readiness must prove Codex READY")
        if type(source_runtime_configuration) is not ProjectOAuthSourceRuntimeConfiguration:
            raise TypeError("source runtime configuration is invalid")
        self._controller = controller
        self._acquired_readiness_generation = controller.acquired_ready_generation
        self._source_runtime = source_runtime_configuration
        self._initial: ProjectOAuthInitialCredentialMaterialization | None = None
        self._attempts = {}
        self._release = None

    def materialize_and_persist_initial_generation(
        self,
        *,
        timeout_seconds: float,
    ) -> bool:
        self._initial = self._controller.materialize_and_persist_initial_generation(
            timeout_seconds=timeout_seconds
        )
        return True

    def persist_stopped_attempt_rotation(
        self,
        *,
        attempt_id: str,
        timeout_seconds: float,
    ) -> bool:
        if attempt_id not in CODEX_READY_REUSE_ATTEMPT_IDS:
            raise ValueError("Codex READY reuse Attempt identity is invalid")
        self._attempts[attempt_id] = self._controller.register_and_persist_attempt_rotation(
            attempt_id=attempt_id,
            observation_point=CredentialRotationObservationPoint(
                agent_processes_stopped=True,
                agent_phase_seal_started=False,
            ),
            timeout_seconds=timeout_seconds,
        )
        return True

    def release_after_environment_close(
        self,
        *,
        agent_container_destruction_proven: bool,
    ) -> bool:
        self._release = self._controller.release_after_materialization_destroyed(
            destruction_proven=agent_container_destruction_proven
        )
        return self._release.state is ProjectOAuthKeychainState.READY

    def evidence(self) -> ProjectOAuthLifecycleEvidence:
        initial = self._initial
        release = self._release
        if initial is None or release is None:
            raise RuntimeError("Codex project OAuth lifecycle is incomplete")
        plan = initial.materialization_result.plan
        attempt_evidence: list[ProjectOAuthAttemptWritebackEvidence] = []
        for attempt_id in CODEX_READY_REUSE_ATTEMPT_IDS:
            rotation = self._attempts.get(attempt_id)
            if rotation is None:
                raise RuntimeError("Codex Attempt writeback is incomplete")
            registration = rotation.registration_record.secret_registration
            attempt_evidence.append(
                ProjectOAuthAttemptWritebackEvidence(
                    attempt_id=attempt_id,
                    registration_context_sha256=(registration.registration_context_sha256),
                    registered_value_count=(registration.registered_value_count),
                    generation=rotation.writeback_commit.generation,
                    state=rotation.writeback_commit.state.value,
                    rotation_writeback_completed=(
                        rotation.writeback_commit.rotation_writeback_completed
                    ),
                    after_agent_process_stop=(
                        rotation.registration_record.after_agent_process_stop
                    ),
                    before_agent_phase_seal=(rotation.registration_record.before_agent_phase_seal),
                )
            )
        initial_registration = initial.initial_writeback_secret_registration
        return build_project_oauth_lifecycle_evidence(
            provider=AgentProvider.CODEX,
            source_runtime_profile_contract_id=(self._source_runtime.profile.contract_id),
            source_runtime_profile_content_sha256=(self._source_runtime.profile.content_sha256),
            materialization_profile_contract_id=plan.profile_contract_id,
            materialization_profile_content_sha256=(plan.profile_content_sha256),
            coding_task_id=plan.coding_task_id,
            gateway_identity_id=plan.gateway_identity.identity_id,
            registration_context_sha256=(initial_registration.registration_context_sha256),
            readiness_generation=self._acquired_readiness_generation,
            initial_writeback_generation=(initial.initial_writeback_commit.generation),
            initial_writeback_registered_value_count=(initial_registration.registered_value_count),
            attempt_writebacks=(attempt_evidence[0], attempt_evidence[1]),
            release_generation=release.generation,
        )

    def abandon(self) -> None:
        self._controller.abandon()


def execute_codex_ready_reuse_check(
    plan: CodexReadyReusePlan,
    docker: IsolatedDockerClient,
    topology: _DisposableDeclaredGatewayTopology,
    lifecycle: CodexReadyReuseCredentialLifecycle,
) -> CodexReadyReuseEvidence:
    """Execute two Attempts without exposing any enrollment capability."""

    if type(plan) is not CodexReadyReusePlan:
        raise TypeError("plan must be CodexReadyReusePlan")
    if not isinstance(docker, IsolatedDockerClient):
        raise TypeError("docker must be an IsolatedDockerClient")
    if not isinstance(topology, _DisposableDeclaredGatewayTopology):
        raise TypeError("topology must be a _DisposableDeclaredGatewayTopology")
    if (
        topology.agent_image_content_id != plan.production_agent_image_content_id
        or topology.infrastructure_image_content_id != plan.production_agent_image_content_id
    ):
        raise ValueError("Codex topology does not use the production Agent image")

    atomic_attempt_pairs = []
    model_attempts = []
    oauth_attempts = []
    model_wrong_path_denials: list[bool] = []
    model_wrong_method_denials: list[bool] = []
    oauth_wrong_authority_denials: list[bool] = []
    process_counts_at_seal: list[int] = []
    agent_clocks = []
    attempt_closes = []
    agent_container_removed = False
    gateway_removed = False
    usage_source_removed = False
    dns_forwarder_removed = False
    networks_removed = False
    environment_close_clock: CodexEnvironmentCloseClockEvidence | None = None
    primary_error: BaseException | None = None

    try:
        dns_bootstrap = topology.prove_dns_bootstrap()
        undeclared_device_writes_denied = _verify_agent_device_write_lockdown(
            docker,
            topology.agent_container,
        )
        container_arguments = _agent_container_create_arguments(
            container_name=topology.agent_container,
            image_content_id=topology.agent_image_content_id,
            internal_network_name=topology.internal_network,
            model_gateway_name=MODEL_GATEWAY_NAME,
            auth_gateway_name=AUTH_GATEWAY_NAME,
            dns_forwarder_ipv4=topology.dns_forwarder_ipv4,
            raw_tool_mask_mount_options=(topology.raw_tool_mask_mount_options),
        )
        host_credential_source_absent = _ready_reuse_host_credential_source_is_absent(
            container_arguments=container_arguments,
            docker_environment=docker.subprocess_environment(),
        )
        if not host_credential_source_absent:
            raise CodexDeclaredGatewaysRefreshCheckFailed("host_credential_source_absence_unproven")
        if (
            lifecycle.materialize_and_persist_initial_generation(
                timeout_seconds=plan.credential_materialization_timeout_seconds
            )
            is not True
        ):
            raise CodexDeclaredGatewaysRefreshCheckFailed("project_oauth_materialization_unproven")
        _prepare_codex_home(docker, topology.agent_container)
        dns_lockdown, dns_post_lockdown = topology.lock_dns_and_prove_denial()
        dns_forwarder_internal_only = topology.dns_forwarder_has_only_internal_network()
        agent_internal_only = topology.agent_has_only_internal_network()
        if not (dns_forwarder_internal_only and agent_internal_only):
            raise CodexDeclaredGatewaysRefreshCheckFailed(
                "post_materialization_network_set_unproven"
            )
        auth_state = _read_isolated_auth_state(
            docker,
            topology.agent_container,
        )
        if not auth_state.access or not auth_state.refresh:
            raise CodexDeclaredGatewaysRefreshCheckFailed("isolated_refresh_material_unavailable")

        direct_model_route_denied = not _run_boolean_probe(
            docker,
            topology.agent_container,
            _DIRECT_NETWORK_PROBE_SCRIPT,
            ("chatgpt.com", "443"),
            result_key="connected",
        )
        direct_auth_route_denied = not _run_boolean_probe(
            docker,
            topology.agent_container,
            _DIRECT_NETWORK_PROBE_SCRIPT,
            ("auth.openai.com", "443"),
            result_key="connected",
        )
        general_network_denied = not _run_boolean_probe(
            docker,
            topology.agent_container,
            _DIRECT_NETWORK_PROBE_SCRIPT,
            ("1.1.1.1", "443"),
            result_key="connected",
        )
        if not all(
            (
                direct_model_route_denied,
                direct_auth_route_denied,
                general_network_denied,
            )
        ):
            raise CodexDeclaredGatewaysRefreshCheckFailed("network_denial_unproven")

        first_prompt, second_prompt, _, _ = _session_continuity_prompts()
        agent = CodexCodingAgent(
            executable="codex",
            model=PINNED_CODEX_MODEL,
        )
        session = agent.start_coding_task_session(
            StartCodingTaskSessionRequest(
                benchmark_run_id="feasibility-only-not-a-benchmark-run",
                scenario_id="minimal-harness-scenario",
                coding_task_id=CODEX_READY_REUSE_CODING_TASK_ID,
                task_position=1,
                initial_input=first_prompt,
            )
        )
        transport = _CodexDeclaredGatewaysTransport(
            docker=docker,
            container_name=topology.agent_container,
            timeout_seconds=plan.agent_phase_timeout_seconds,
        )
        policy = AttemptPolicy(
            max_attempts_per_coding_task=2,
            agent_phase_timeout_seconds=plan.agent_phase_timeout_seconds,
        )

        first_result = _execute_provider_attempt(
            docker=docker,
            session=session,
            transport=transport,
            agent_container_name=topology.agent_container,
            gateway_name=topology.gateway,
            attempt_id="attempt-1",
            input_text=first_prompt,
            policy=policy,
            close_timeout_seconds=plan.close_timeout_seconds,
            after_agent_process_stop_before_seal=(
                lambda timeout_seconds: lifecycle.persist_stopped_attempt_rotation(
                    attempt_id=CODEX_READY_REUSE_ATTEMPT_IDS[0],
                    timeout_seconds=timeout_seconds,
                )
            ),
        )
        first = first_result[0]
        _append_attempt_result(
            first_result,
            atomic_attempt_pairs=atomic_attempt_pairs,
            model_attempts=model_attempts,
            oauth_attempts=oauth_attempts,
            model_wrong_path_denials=model_wrong_path_denials,
            model_wrong_method_denials=model_wrong_method_denials,
            oauth_wrong_authority_denials=oauth_wrong_authority_denials,
            process_counts_at_seal=process_counts_at_seal,
            agent_clocks=agent_clocks,
            attempt_closes=attempt_closes,
        )
        second_holder = []

        def run_second_attempt() -> None:
            second_result = _execute_provider_attempt(
                docker=docker,
                session=session,
                transport=transport,
                agent_container_name=topology.agent_container,
                gateway_name=topology.gateway,
                attempt_id="attempt-2",
                input_text=second_prompt,
                policy=policy,
                close_timeout_seconds=plan.close_timeout_seconds,
                after_agent_process_stop_before_seal=(
                    lambda timeout_seconds: lifecycle.persist_stopped_attempt_rotation(
                        attempt_id=CODEX_READY_REUSE_ATTEMPT_IDS[1],
                        timeout_seconds=timeout_seconds,
                    )
                ),
            )
            second_holder.append(second_result[0])
            _append_attempt_result(
                second_result,
                atomic_attempt_pairs=atomic_attempt_pairs,
                model_attempts=model_attempts,
                oauth_attempts=oauth_attempts,
                model_wrong_path_denials=model_wrong_path_denials,
                model_wrong_method_denials=model_wrong_method_denials,
                oauth_wrong_authority_denials=(oauth_wrong_authority_denials),
                process_counts_at_seal=process_counts_at_seal,
                agent_clocks=agent_clocks,
                attempt_closes=attempt_closes,
            )

        observer = IsolatedCredentialStoreObserver(
            store_snapshot_command=lambda: _read_snapshot(
                docker,
                topology.agent_container,
                ContainerCredentialStoreAction.AUTH_SNAPSHOT,
            ),
            outside_store_snapshot_command=lambda: _read_snapshot(
                docker,
                topology.agent_container,
                ContainerCredentialStoreAction.OUTSIDE_SNAPSHOT,
            ),
            store_private_command=lambda: _credential_store_is_private(
                docker,
                topology.agent_container,
            ),
            forced_expiry_marker_command=lambda: _forced_expiry_marker_is_present(
                docker,
                topology.agent_container,
            ),
            force_expiry_command=lambda: _force_expired_access(
                docker,
                topology.agent_container,
            ),
            provider_refresh_command=run_second_attempt,
        )
        observation = observer.observe_forced_refresh()
        if not observation.observation_completed or len(second_holder) != 1:
            raise CodexDeclaredGatewaysRefreshCheckFailed("forced_refresh_observation_incomplete")
        second = second_holder[0]
        summary = session.finalize(
            FinalizeCodingTaskSessionRequest(coding_task_id=CODEX_READY_REUSE_CODING_TASK_ID),
            transport,
        )
        if len(transport.requests) != 2:
            raise CodexDeclaredGatewaysRefreshCheckFailed("provider_invocation_count_invalid")
        provider_thread_resumed = "resume" in transport.requests[1].arguments
        logical_session_stable = (
            first.agent_session_id
            == second.agent_session_id
            == session.agent_session_id
            == summary.agent_session_id
        )
        if first.tool_action_count != 0 or second.tool_action_count != 0:
            raise CodexDeclaredGatewaysRefreshCheckFailed("provider_tool_action_observed")
    except BaseException as error:
        primary_error = error

    try:
        cleanup, environment_close_clock = _close_topology_under_deadline(
            topology,
            timeout_seconds=plan.environment_close_timeout_seconds,
        )
        (
            agent_container_removed,
            gateway_removed,
            usage_source_removed,
            dns_forwarder_removed,
            networks_removed,
        ) = cleanup
    except BaseException:
        cleanup = (False, False, False, False, False)
        environment_close_clock = None
    environment_close_proven = (
        type(environment_close_clock) is CodexEnvironmentCloseClockEvidence
        and environment_close_clock.termination_reason == "completed"
        and environment_close_clock.cleanup_driver_forced_termination_requested is False
        and environment_close_clock.cleanup_driver_reaped is True
        and environment_close_clock.captured_output_drained is True
        and environment_close_clock.resource_absence_proven is True
        and environment_close_clock.ended_monotonic <= environment_close_clock.deadline_monotonic
    )
    cleanup_proven = environment_close_proven and all(cleanup)
    if primary_error is not None or not cleanup_proven:
        lifecycle.abandon()
        kind = (
            primary_error.kind
            if isinstance(
                primary_error,
                CodexDeclaredGatewaysRefreshCheckFailed,
            )
            else "ready_reuse_execution_failed"
        )
        if primary_error is not None and not cleanup_proven:
            kind = f"{kind}_and_cleanup_unproven"
        elif not cleanup_proven:
            kind = "cleanup_unproven"
        raise CodexDeclaredGatewaysRefreshCheckFailed(kind) from None

    assert environment_close_clock is not None
    try:
        if (
            lifecycle.release_after_environment_close(
                agent_container_destruction_proven=agent_container_removed
            )
            is not True
        ):
            raise RuntimeError
        lifecycle_evidence = lifecycle.evidence()
        controlled_dns_evidence = _controlled_dns_evidence(
            dns_bootstrap=dns_bootstrap,
            dns_lockdown=dns_lockdown,
            dns_post_lockdown=dns_post_lockdown,
            dns_forwarder_internal_only=dns_forwarder_internal_only,
            agent_internal_only=agent_internal_only,
            agent_container_removed=agent_container_removed,
            gateway_removed=gateway_removed,
            dns_forwarder_removed=dns_forwarder_removed,
            networks_removed=networks_removed,
        )
        evidence = CodexReadyReuseEvidence(
            check=CHECK_NAME,
            status="passed",
            docker_client_sha256=PINNED_DOCKER_SHA256,
            production_agent_image_content_id=(plan.production_agent_image_content_id),
            raw_tools_masked=(plan.production_tool_isolation.raw_tools_masked),
            public_aiwiki_client_without_mediator_denied=(
                plan.production_tool_isolation.public_client_without_mediator_denied
            ),
            user_interaction_capability_present=False,
            project_oauth_lifecycle=lifecycle_evidence,
            attempts_completed=2,
            logical_session_stable=logical_session_stable,
            provider_thread_resumed=provider_thread_resumed,
            forced_refresh_requested=True,
            refresh_observed=(len(oauth_attempts) == 2 and oauth_attempts[1].request_count >= 1),
            credential_store_changed_by_harness_before_attempt_two=(
                observation.forced_expiry_mutation_observed
            ),
            credential_store_changed_by_provider_during_attempt_two=(
                observation.provider_refresh_mutation_observed
            ),
            forced_expiry_marker_observed=(observation.forced_expiry_marker_observed),
            forced_expiry_marker_cleared_by_provider=(
                observation.forced_expiry_marker_cleared_by_provider
            ),
            credential_change_confined_to_tmpfs_store=(
                observation.changes_confined_to_credential_store
            ),
            host_credential_source_absent=host_credential_source_absent,
            direct_model_route_denied=direct_model_route_denied,
            direct_auth_route_denied=direct_auth_route_denied,
            general_network_denied=general_network_denied,
            dns_external_resolution_denied=(
                _dns_external_resolution_denied(controlled_dns_evidence)
            ),
            controlled_dns_evidence=controlled_dns_evidence,
            undeclared_device_writes_denied=(undeclared_device_writes_denied),
            secret_output_inspection_completed=(transport.secret_output_inspection_count == 2),
            secret_exposure_detected=transport.secret_exposure_detected,
            atomic_gateway_attempt_pairs=tuple(atomic_attempt_pairs),
            model_gateway_attempts=tuple(model_attempts),
            oauth_gateway_attempts=tuple(oauth_attempts),
            model_wrong_path_denied_for_attempts=tuple(model_wrong_path_denials),
            model_wrong_method_denied_for_attempts=tuple(model_wrong_method_denials),
            oauth_wrong_authority_denied_for_attempts=tuple(oauth_wrong_authority_denials),
            container_removed=agent_container_removed,
            gateways_removed=gateway_removed,
            usage_source_removed=usage_source_removed,
            networks_removed=networks_removed,
            agent_process_active_counts_at_seal=tuple(process_counts_at_seal),
            agent_deadline_seconds=plan.agent_phase_timeout_seconds,
            close_deadline_seconds=plan.close_timeout_seconds,
            environment_close_timeout_seconds=(plan.environment_close_timeout_seconds),
            attempt_agent_phase_clock_evidence=tuple(agent_clocks),
            attempt_close_evidence=tuple(attempt_closes),
            environment_close_clock_evidence=environment_close_clock,
        )
        return require_passing_codex_ready_reuse_evidence(evidence)
    except BaseException:
        lifecycle.abandon()
        raise CodexDeclaredGatewaysRefreshCheckFailed("terminal_evidence_failed") from None


def _append_attempt_result(
    result,
    *,
    atomic_attempt_pairs: list,
    model_attempts: list,
    oauth_attempts: list,
    model_wrong_path_denials: list[bool],
    model_wrong_method_denials: list[bool],
    oauth_wrong_authority_denials: list[bool],
    process_counts_at_seal: list[int],
    agent_clocks: list,
    attempt_closes: list,
) -> None:
    pair = result[1]
    atomic_attempt_pairs.append(pair)
    model_attempts.append(pair.model)
    oauth_attempts.append(pair.oauth)
    process_counts_at_seal.append(result[2])
    model_wrong_path_denials.append(result[3])
    model_wrong_method_denials.append(result[4])
    oauth_wrong_authority_denials.append(result[5])
    agent_clocks.append(result[6])
    attempt_closes.append(result[7])


def _controlled_dns_evidence(
    *,
    dns_bootstrap,
    dns_lockdown,
    dns_post_lockdown,
    dns_forwarder_internal_only: bool,
    agent_internal_only: bool,
    agent_container_removed: bool,
    gateway_removed: bool,
    dns_forwarder_removed: bool,
    networks_removed: bool,
) -> ControlledDnsProbeEvidence:
    return ControlledDnsProbeEvidence(
        bootstrap_standard_resolution_observed=(dns_bootstrap.standard_resolution_observed),
        bootstrap_embedded_dns_udp_resolution_observed=(
            dns_bootstrap.embedded_dns_udp_resolution_observed
        ),
        bootstrap_forwarder_udp_resolution_observed=(
            dns_bootstrap.forwarder_udp_resolution_observed
        ),
        bootstrap_embedded_dns_tcp_resolution_observed=(
            dns_bootstrap.embedded_dns_tcp_resolution_observed
        ),
        bootstrap_forwarder_tcp_resolution_observed=(
            dns_bootstrap.forwarder_tcp_resolution_observed
        ),
        declared_aliases_resolved_to_owned_gateway=(
            dns_bootstrap.declared_aliases_resolved_to_owned_gateway
        ),
        standard_external_resolution_denied_after_lockdown=(
            dns_post_lockdown.standard_external_resolution_denied
        ),
        embedded_dns_udp_bypass_denied_after_lockdown=(
            dns_post_lockdown.embedded_dns_udp_bypass_denied
        ),
        embedded_dns_tcp_bypass_denied_after_lockdown=(
            dns_post_lockdown.embedded_dns_tcp_bypass_denied
        ),
        forwarder_udp_query_refused_after_lockdown=(dns_post_lockdown.forwarder_udp_query_refused),
        forwarder_tcp_query_refused_after_lockdown=(dns_post_lockdown.forwarder_tcp_query_refused),
        tcp_invalid_frames_rejected=(dns_bootstrap.tcp_invalid_frames_rejected),
        active_forward_count_zero_at_lockdown=(dns_lockdown.active_forward_count == 0),
        denied_query_count_after_lockdown=(dns_post_lockdown.final_control.denied_query_count),
        forwarded_query_count_frozen_after_lockdown=(
            dns_post_lockdown.forwarded_query_count_frozen
        ),
        forwarder_has_only_internal_network=(dns_forwarder_internal_only),
        agent_has_only_internal_network=agent_internal_only,
        agent_removed=agent_container_removed,
        gateway_removed=gateway_removed,
        forwarder_removed=dns_forwarder_removed,
        networks_removed=networks_removed,
    )


def _dns_external_resolution_denied(
    evidence: ControlledDnsProbeEvidence,
) -> bool:
    return all(
        (
            evidence.standard_external_resolution_denied_after_lockdown,
            evidence.embedded_dns_udp_bypass_denied_after_lockdown,
            evidence.embedded_dns_tcp_bypass_denied_after_lockdown,
            evidence.forwarder_udp_query_refused_after_lockdown,
            evidence.forwarder_tcp_query_refused_after_lockdown,
        )
    )


def _ready_reuse_host_credential_source_is_absent(
    *,
    container_arguments: tuple[str, ...],
    docker_environment: dict[str, str],
) -> bool:
    """Allow container-owned tmpfs only; reject every host-backed source."""

    if any(argument in {"--volume", "-v"} for argument in container_arguments):
        return False
    for index, argument in enumerate(container_arguments):
        if argument != "--mount":
            continue
        if index + 1 >= len(container_arguments):
            return False
        options = container_arguments[index + 1].split(",")
        if "type=tmpfs" not in options or any(option.startswith("source=") for option in options):
            return False
    if set(docker_environment) != {"PATH", "HOME", "DOCKER_CONFIG"}:
        return False
    try:
        home = Path(docker_environment["HOME"])
        docker_config = Path(docker_environment["DOCKER_CONFIG"])
        if home.is_symlink() or docker_config.is_symlink():
            return False
        resolved_home = home.resolve(strict=True)
        resolved_docker_config = docker_config.resolve(strict=True)
    except (KeyError, OSError, RuntimeError, ValueError):
        return False
    return (
        resolved_home.is_dir()
        and resolved_docker_config.is_dir()
        and resolved_home.parent == resolved_docker_config.parent
        and resolved_home.name == "home"
        and resolved_docker_config.name == "docker-config"
    )
