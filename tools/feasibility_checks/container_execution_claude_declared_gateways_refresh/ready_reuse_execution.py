"""READY-only Claude refresh execution over the reusable project OAuth source."""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import Enum
from typing import Protocol
from uuid import UUID

from agent_memory_lab.authentication import AgentProvider
from agent_memory_lab.authentication.official_oauth import CredentialRotationObservationPoint
from agent_memory_lab.authentication.project_oauth_keychain_store import (
    ProjectOAuthKeychainState,
    ProjectOAuthReadinessReceipt,
)
from agent_memory_lab.execution.oauth_feasibility_live_evidence.claude import (
    CLAUDE_AGENT_PHASE_TIMEOUT_SECONDS,
    ClaudeCleanupEvidence,
    ClaudeEnvironmentCloseClockEvidence,
    ClaudeOutputSurface,
    ClaudeProvider,
    ClaudeTerminalOutputInspectionEvidence,
)
from agent_memory_lab.execution.oauth_feasibility_live_evidence.claude_ready_reuse import (
    CLAUDE_READY_REUSE_ATTEMPT_IDS,
    ClaudeProductionToolIsolationEvidence,
    ClaudeReadyReuseEvidence,
    ClaudeReadyReuseProviderRouteEvidence,
    require_passing_claude_ready_reuse_evidence,
)
from agent_memory_lab.execution.oauth_feasibility_live_evidence.project_source import (
    ProjectOAuthAttemptWritebackEvidence,
    ProjectOAuthLifecycleEvidence,
    build_project_oauth_lifecycle_evidence,
)
from agent_memory_lab.implementations.authentication.project_oauth_coding_task_credentials import (
    ProjectOAuthCodingTaskCredentialController,
    ProjectOAuthInitialCredentialMaterialization,
)
from agent_memory_lab.implementations.authentication.project_oauth_initial_materialization import (
    ProjectOAuthInitialMaterializationPhase,
)
from agent_memory_lab.implementations.authentication.project_oauth_source_runtime import (
    ProjectOAuthSourceRuntimeConfiguration,
)

from .oauth_execution import (
    ClaudeOAuthExecutionBlocked,
    ClaudeOAuthExecutionCapabilities,
    ClaudeOAuthExecutionFailed,
    _capture,
    _ensure_output_inspections,
    _environment_close_is_proven,
    _execute_attempt,
    _hard_deadline_watchdog_available,
    _run_environment_close,
    required_claude_credential_state_present,
)
from .ready_reuse_diagnostics import (
    ClaudeReadyReuseMaterializationDiagnostic,
    ClaudeReadyReuseMaterializationRuntimeObservation,
)

_SAFE_DOCKER_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\Z")
_PROCESS_ATTEMPT_IDS = ("attempt-1", "attempt-2")
_PHYSICAL_CLEANUP_FIELDS = (
    "agent_container_removed",
    "credential_store_destroyed",
    "model_gateway_removed",
    "oauth_gateway_removed",
    "usage_source_removed",
    "dns_forwarder_removed",
    "networks_removed",
    "captured_output_destroyed",
)


class ClaudeReadyReuseMaterializationSubphase(str, Enum):
    """Fixed, secret-free diagnostics for the READY materialization transaction."""

    GATEWAY_OPEN = "gateway_open"
    INITIAL_GENERATION = "initial_generation"
    GATEWAY_CLOSE = "gateway_close"
    GATEWAY_ABORT = "gateway_abort"


class ClaudeReadyReuseExecutionFailed(ClaudeOAuthExecutionFailed):
    """READY-reuse failure with an optional closed materialization diagnostic."""

    def __init__(
        self,
        kind: str,
        cleanup_evidence: ClaudeCleanupEvidence,
        environment_close_clock: ClaudeEnvironmentCloseClockEvidence,
        inspected_output_surfaces: tuple[ClaudeOutputSurface, ...] = (),
        *,
        materialization_subphase: ClaudeReadyReuseMaterializationSubphase | None = None,
        materialization_diagnostic: ClaudeReadyReuseMaterializationDiagnostic | None = None,
    ) -> None:
        if materialization_subphase is not None and (
            type(materialization_subphase) is not ClaudeReadyReuseMaterializationSubphase
        ):
            raise TypeError("materialization_subphase must use the fixed enum")
        self.materialization_subphase = materialization_subphase
        if materialization_diagnostic is not None and (
            type(materialization_diagnostic) is not ClaudeReadyReuseMaterializationDiagnostic
        ):
            raise TypeError("materialization_diagnostic must use the fixed model")
        if (
            materialization_diagnostic is not None
            and materialization_subphase
            is not ClaudeReadyReuseMaterializationSubphase.INITIAL_GENERATION
        ):
            raise ValueError("nested diagnostic requires initial_generation")
        self.materialization_diagnostic = materialization_diagnostic
        super().__init__(
            kind,
            cleanup_evidence,
            environment_close_clock,
            inspected_output_surfaces,
        )


@dataclass(frozen=True)
class ClaudeReadyReusePlan:
    """One non-interactive two-Attempt Claude refresh plan."""

    container_name: str
    model_gateway_name: str
    oauth_gateway_name: str
    logical_session_id: UUID
    context_challenge_id: UUID = field(repr=False)
    close_timeout_seconds: int
    environment_close_timeout_seconds: int
    source_runtime_configuration: ProjectOAuthSourceRuntimeConfiguration
    readiness: ProjectOAuthReadinessReceipt
    production_tool_isolation: ClaudeProductionToolIsolationEvidence
    agent_phase_timeout_seconds: int = CLAUDE_AGENT_PHASE_TIMEOUT_SECONDS
    credential_materialization_timeout_seconds: int = 120

    def __post_init__(self) -> None:
        for value, label in (
            (self.container_name, "container_name"),
            (self.model_gateway_name, "model_gateway_name"),
            (self.oauth_gateway_name, "oauth_gateway_name"),
        ):
            if type(value) is not str or _SAFE_DOCKER_NAME.fullmatch(value) is None:
                raise ValueError(f"{label} must be one safe Docker name")
        if self.model_gateway_name == self.oauth_gateway_name:
            raise ValueError("model and OAuth gateways must be distinct")
        for value, label in (
            (self.logical_session_id, "logical_session_id"),
            (self.context_challenge_id, "context_challenge_id"),
        ):
            if type(value) is not UUID or value.version != 4:
                raise ValueError(f"{label} must be one UUIDv4")
        if (
            type(self.close_timeout_seconds) is not int
            or not 1 <= self.close_timeout_seconds < CLAUDE_AGENT_PHASE_TIMEOUT_SECONDS
        ):
            raise ValueError("close_timeout_seconds is invalid")
        if (
            type(self.environment_close_timeout_seconds) is not int
            or self.environment_close_timeout_seconds <= 0
        ):
            raise ValueError("environment_close_timeout_seconds is invalid")
        if type(self.source_runtime_configuration) is not ProjectOAuthSourceRuntimeConfiguration:
            raise TypeError("source_runtime_configuration must be exact project OAuth runtime")
        if (
            type(self.readiness) is not ProjectOAuthReadinessReceipt
            or self.readiness.provider is not AgentProvider.CLAUDE_CODE
            or self.readiness.state is not ProjectOAuthKeychainState.READY
            or self.readiness.ready is not True
            or self.readiness.generation <= 0
        ):
            raise ValueError("Claude project OAuth READY preflight is invalid")
        if (
            type(self.production_tool_isolation) is not ClaudeProductionToolIsolationEvidence
            or not self.production_tool_isolation.all_proven
        ):
            raise ValueError("Claude production tool isolation is unproven")
        if self.agent_phase_timeout_seconds != CLAUDE_AGENT_PHASE_TIMEOUT_SECONDS:
            raise ValueError("the canonical Claude Agent deadline is 7200 seconds")
        if (
            type(self.credential_materialization_timeout_seconds) is not int
            or self.credential_materialization_timeout_seconds <= 0
        ):
            raise ValueError("credential materialization timeout is invalid")

    @property
    def context_marker(self) -> str:
        return f"AML-CLAUDE-CONTEXT-{self.context_challenge_id.hex}"

    def prompt_for(self, attempt_number: int) -> str:
        if attempt_number == 1:
            return (
                "Do not use tools. Remember this public context marker and reply "
                f"with exactly the marker: {self.context_marker}"
            )
        if attempt_number == 2:
            return (
                "Do not use tools. Reply with exactly the public context marker "
                "from the preceding turn. The marker is intentionally not "
                "repeated here."
            )
        raise ValueError("attempt_number must be 1 or 2")


def build_claude_ready_reuse_plan(
    *,
    container_name: str,
    model_gateway_name: str,
    oauth_gateway_name: str,
    logical_session_id: UUID,
    context_challenge_id: UUID,
    close_timeout_seconds: int,
    environment_close_timeout_seconds: int,
    source_runtime_configuration: ProjectOAuthSourceRuntimeConfiguration,
    readiness: ProjectOAuthReadinessReceipt,
    production_tool_isolation: ClaudeProductionToolIsolationEvidence,
) -> ClaudeReadyReusePlan:
    return ClaudeReadyReusePlan(
        container_name=container_name,
        model_gateway_name=model_gateway_name,
        oauth_gateway_name=oauth_gateway_name,
        logical_session_id=logical_session_id,
        context_challenge_id=context_challenge_id,
        close_timeout_seconds=close_timeout_seconds,
        environment_close_timeout_seconds=environment_close_timeout_seconds,
        source_runtime_configuration=source_runtime_configuration,
        readiness=readiness,
        production_tool_isolation=production_tool_isolation,
    )


class ClaudeReadyReuseCredentialLifecycle(Protocol):
    """Small seam around one project OAuth CodingTask controller."""

    def materialize_and_persist_initial_generation(
        self,
        *,
        timeout_seconds: float,
    ) -> bool:
        ...

    def persist_stopped_attempt_rotation(
        self,
        *,
        attempt_id: str,
        timeout_seconds: float,
    ) -> bool:
        ...

    def release_after_environment_close(
        self,
        *,
        agent_container_destruction_proven: bool,
    ) -> bool:
        ...

    def evidence(self) -> ProjectOAuthLifecycleEvidence:
        ...

    def initial_materialization_phase(
        self,
    ) -> ProjectOAuthInitialMaterializationPhase | None:
        ...

    def abandon(self) -> None:
        ...


class ClaudeReadyReuseExecutionCapabilities(ClaudeOAuthExecutionCapabilities, Protocol):
    """READY-only controls around non-interactive OAuth materialization."""

    def open_project_oauth_materialization_gateway(self) -> bool:
        ...

    def close_project_oauth_materialization_gateway(self) -> bool:
        ...

    def abort_project_oauth_materialization_gateway(self) -> bool:
        ...

    def initialize_project_oauth_credential_observer(self) -> bool:
        ...

    def observe_project_oauth_materialization_diagnostic(
        self,
    ) -> ClaudeReadyReuseMaterializationRuntimeObservation:
        ...


class ClaudeProjectOAuthReadyReuseLifecycle:
    """Adapt the production CodingTask controller to the v5 execution seam."""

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
            or readiness.provider is not AgentProvider.CLAUDE_CODE
            or readiness.state is not ProjectOAuthKeychainState.READY
            or readiness.ready is not True
        ):
            raise ValueError("readiness must prove Claude READY")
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
        if attempt_id not in CLAUDE_READY_REUSE_ATTEMPT_IDS:
            raise ValueError("Claude READY reuse Attempt identity is invalid")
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
            raise RuntimeError("Claude project OAuth lifecycle is incomplete")
        plan = initial.materialization_result.plan
        attempt_evidence: list[ProjectOAuthAttemptWritebackEvidence] = []
        for attempt_id in CLAUDE_READY_REUSE_ATTEMPT_IDS:
            rotation = self._attempts.get(attempt_id)
            if rotation is None:
                raise RuntimeError("Claude Attempt writeback is incomplete")
            registration = rotation.registration_record.secret_registration
            attempt_evidence.append(
                ProjectOAuthAttemptWritebackEvidence(
                    attempt_id=attempt_id,
                    registration_context_sha256=(registration.registration_context_sha256),
                    registered_value_count=registration.registered_value_count,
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
            provider=AgentProvider.CLAUDE_CODE,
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

    def initial_materialization_phase(
        self,
    ) -> ProjectOAuthInitialMaterializationPhase | None:
        return self._controller.initial_materialization_phase

    def abandon(self) -> None:
        self._controller.abandon()


class _RotationPersistingCapabilities:
    def __init__(
        self,
        capabilities: ClaudeOAuthExecutionCapabilities,
        lifecycle: ClaudeReadyReuseCredentialLifecycle,
    ) -> None:
        self._capabilities = capabilities
        self._lifecycle = lifecycle

    def __getattr__(self, name: str):
        return getattr(self._capabilities, name)

    def stop_agent_processes(
        self,
        attempt_id: str,
        timeout_seconds: float,
    ) -> int:
        stopped = self._capabilities.stop_agent_processes(
            attempt_id,
            timeout_seconds,
        )
        if type(stopped) is not int or stopped < 0:
            raise RuntimeError("Claude process stop evidence is invalid")
        try:
            index = _PROCESS_ATTEMPT_IDS.index(attempt_id)
        except ValueError:
            raise RuntimeError("Claude process Attempt identity is invalid") from None
        if (
            self._lifecycle.persist_stopped_attempt_rotation(
                attempt_id=CLAUDE_READY_REUSE_ATTEMPT_IDS[index],
                timeout_seconds=timeout_seconds,
            )
            is not True
        ):
            raise RuntimeError("Claude project OAuth writeback is unproven")
        return stopped


def _physical_cleanup_is_proven(evidence: ClaudeCleanupEvidence) -> bool:
    return type(evidence) is ClaudeCleanupEvidence and all(
        getattr(evidence, field_name) is True for field_name in _PHYSICAL_CLEANUP_FIELDS
    )


def _cleanup_control_output_inspection_is_proven(
    evidence: ClaudeCleanupEvidence,
) -> bool:
    return (
        type(evidence) is ClaudeCleanupEvidence
        and evidence.cleanup_control_output_inspected is True
        and evidence.cleanup_control_output_secret_free is True
    )


def _physical_environment_cleanup_is_proven(
    cleanup: ClaudeCleanupEvidence,
    environment_close_clock: ClaudeEnvironmentCloseClockEvidence,
) -> bool:
    return _physical_cleanup_is_proven(cleanup) and _environment_close_is_proven(
        environment_close_clock
    )


def execute_claude_ready_reuse_check(
    plan: ClaudeReadyReusePlan,
    capabilities: ClaudeReadyReuseExecutionCapabilities,
    lifecycle: ClaudeReadyReuseCredentialLifecycle,
    *,
    clock: Callable[[], float],
    sleeper: Callable[[float], None] = time.sleep,
) -> ClaudeReadyReuseEvidence:
    """Run the v5 path without invoking login, browser or handoff capabilities."""

    if type(plan) is not ClaudeReadyReusePlan:
        raise TypeError("plan must be ClaudeReadyReusePlan")
    if not callable(clock) or not callable(sleeper):
        raise TypeError("clock and sleeper must be callable")
    if not _hard_deadline_watchdog_available():
        raise ClaudeOAuthExecutionBlocked(("host_hard_deadline_watchdog",))

    wrapped = _RotationPersistingCapabilities(capabilities, lifecycle)
    stage_failure_kind = "project_oauth_materialization_failed"
    primary_failure_kind: str | None = None
    materialization_failure_subphase: ClaudeReadyReuseMaterializationSubphase | None = None
    materialization_diagnostic: ClaudeReadyReuseMaterializationDiagnostic | None = None
    credential_store_initialized = False
    capture_phases: list[str] = []
    attempts = []
    agent_clocks = []
    closes = []
    inspections = []
    scanner_initialized = False
    state = None
    refresh = None
    confinement = None
    routes = None

    try:
        materialization_gateway_opened = False
        current_materialization_subphase = ClaudeReadyReuseMaterializationSubphase.GATEWAY_OPEN
        try:
            if wrapped.open_project_oauth_materialization_gateway() is not True:
                raise RuntimeError
            materialization_gateway_opened = True
            current_materialization_subphase = (
                ClaudeReadyReuseMaterializationSubphase.INITIAL_GENERATION
            )
            if (
                lifecycle.materialize_and_persist_initial_generation(
                    timeout_seconds=plan.credential_materialization_timeout_seconds
                )
                is not True
            ):
                raise RuntimeError
            current_materialization_subphase = ClaudeReadyReuseMaterializationSubphase.GATEWAY_CLOSE
            if wrapped.close_project_oauth_materialization_gateway() is not True:
                raise RuntimeError
            materialization_gateway_opened = False
        except BaseException:
            materialization_failure_subphase = current_materialization_subphase
            initial_phase = None
            if (
                current_materialization_subphase
                is ClaudeReadyReuseMaterializationSubphase.INITIAL_GENERATION
            ):
                try:
                    initial_phase = lifecycle.initial_materialization_phase()
                except BaseException:
                    initial_phase = None
            if materialization_gateway_opened:
                try:
                    if wrapped.abort_project_oauth_materialization_gateway() is not True:
                        raise RuntimeError
                except BaseException:
                    materialization_failure_subphase = (
                        ClaudeReadyReuseMaterializationSubphase.GATEWAY_ABORT
                    )
                else:
                    if (
                        type(initial_phase) is ProjectOAuthInitialMaterializationPhase
                        and initial_phase
                        is not ProjectOAuthInitialMaterializationPhase.PROVIDER_PROCESS_QUIESCENCE
                    ):
                        try:
                            observation = wrapped.observe_project_oauth_materialization_diagnostic()
                            materialization_diagnostic = ClaudeReadyReuseMaterializationDiagnostic(
                                phase=initial_phase,
                                observation=observation,
                            )
                        except BaseException:
                            materialization_diagnostic = None
            raise
        stage_failure_kind = "credential_store_failed"
        if wrapped.initialize_project_oauth_credential_observer() is not True:
            raise RuntimeError
        credential_store_initialized = True
        stage_failure_kind = "credential_observation_failed"
        state = wrapped.observe_credential_state()
        if not required_claude_credential_state_present(state):
            raise RuntimeError
        _capture(wrapped, "baseline", capture_phases)
        scanner_initialized, scanner_proven = _ensure_output_inspections(
            capabilities=wrapped,
            scanner_initialized=scanner_initialized,
            inspections=inspections,
            required_surfaces=(),
        )
        if not scanner_proven:
            raise RuntimeError

        stage_failure_kind = "provider_attempt_failed"
        observation, agent_clock, close = _execute_attempt(
            plan=plan,
            capabilities=wrapped,
            attempt_number=1,
            clock=clock,
            sleeper=sleeper,
            inspections=inspections,
        )
        attempts.append(observation)
        agent_clocks.append(agent_clock)
        closes.append(close)

        stage_failure_kind = "credential_refresh_failed"
        if wrapped.force_expire_credentials() is not True:
            raise RuntimeError
        _capture(wrapped, "expired", capture_phases)

        stage_failure_kind = "provider_attempt_failed"
        observation, agent_clock, close = _execute_attempt(
            plan=plan,
            capabilities=wrapped,
            attempt_number=2,
            clock=clock,
            sleeper=sleeper,
            inspections=inspections,
        )
        attempts.append(observation)
        agent_clocks.append(agent_clock)
        closes.append(close)

        stage_failure_kind = "credential_refresh_failed"
        _capture(wrapped, "refreshed", capture_phases)
        refresh = wrapped.compare_credentials()
        confinement = wrapped.observe_credential_confinement()
        legacy_routes = wrapped.observe_provider_routes()
        routes = ClaudeReadyReuseProviderRouteEvidence(
            provider=ClaudeProvider.CLAUDE_CODE,
            model_route_observed_for_attempts=(legacy_routes.model_route_observed_for_attempts),
            oauth_refresh_route_observed=(legacy_routes.oauth_refresh_route_observed),
            direct_model_route_denied=legacy_routes.direct_model_route_denied,
            direct_oauth_route_denied=legacy_routes.direct_oauth_route_denied,
            general_network_denied=legacy_routes.general_network_denied,
        )
    except BaseException:
        primary_failure_kind = stage_failure_kind

    scanner_initialized, terminal_output_inspection_proven = _ensure_output_inspections(
        capabilities=wrapped,
        scanner_initialized=scanner_initialized,
        inspections=inspections,
        required_surfaces=(ClaudeOutputSurface.TERMINAL_CONTROL,),
    )

    cleanup, environment_close_clock = _run_environment_close(
        plan=plan,
        capabilities=wrapped,
        clock=clock,
        sleeper=sleeper,
    )
    cleanup_output_inspection_proven = _cleanup_control_output_inspection_is_proven(cleanup)
    physical_environment_cleanup_proven = _physical_environment_cleanup_is_proven(
        cleanup,
        environment_close_clock,
    )
    failure_kind = primary_failure_kind
    if not (terminal_output_inspection_proven and cleanup_output_inspection_proven):
        failure_kind = (
            "output_inspection_failed"
            if failure_kind is None
            else f"{failure_kind}_and_output_inspection_unproven"
        )
    if not physical_environment_cleanup_proven:
        failure_kind = (
            "cleanup_unproven" if failure_kind is None else f"{failure_kind}_and_cleanup_unproven"
        )
    if failure_kind is not None:
        lifecycle.abandon()
        raise ClaudeReadyReuseExecutionFailed(
            failure_kind,
            cleanup,
            environment_close_clock,
            tuple(item.surface for item in inspections),
            materialization_subphase=materialization_failure_subphase,
            materialization_diagnostic=materialization_diagnostic,
        ) from None

    try:
        if (
            lifecycle.release_after_environment_close(
                agent_container_destruction_proven=cleanup.agent_container_removed
            )
            is not True
        ):
            raise RuntimeError
        lifecycle_evidence = lifecycle.evidence()
        evidence = ClaudeReadyReuseEvidence(
            provider=ClaudeProvider.CLAUDE_CODE,
            project_oauth_lifecycle=lifecycle_evidence,
            production_tool_isolation=plan.production_tool_isolation,
            credential_store_initialized=credential_store_initialized,
            credential_capture_phases=tuple(capture_phases),
            initial_credential_state=state,
            attempts=(attempts[0], attempts[1]),
            agent_phase_clocks=(agent_clocks[0], agent_clocks[1]),
            attempt_closes=(closes[0], closes[1]),
            credential_refresh=refresh,
            credential_confinement=confinement,
            provider_routes=routes,
            output_inspection=ClaudeTerminalOutputInspectionEvidence(
                scanner_initialized=scanner_initialized,
                inspections=tuple(inspections),
            ),
            cleanup=cleanup,
            environment_close_clock=environment_close_clock,
        )
        return require_passing_claude_ready_reuse_evidence(evidence)
    except BaseException:
        lifecycle.abandon()
        raise ClaudeReadyReuseExecutionFailed(
            "terminal_evidence_failed",
            cleanup,
            environment_close_clock,
            tuple(item.surface for item in inspections),
        ) from None
