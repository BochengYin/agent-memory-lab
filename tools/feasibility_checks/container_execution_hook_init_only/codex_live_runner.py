"""Codex-specific adapter for the provider-native hook live runner."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from agent_memory_lab.execution.provider_hook_live_evidence import (
    ProjectOAuthProviderLifecycleEvidence,
)
from agent_memory_lab.implementations.agents.codex.agent import _parse_codex_turn
from agent_memory_lab.implementations.agents.codex.declared_gateway import (
    CODEX_DECLARED_GATEWAY_MODEL_ID,
)
from agent_memory_lab.implementations.authentication.project_oauth_source_runtime import (
    ProjectOAuthSourceRuntimeConfiguration,
)
from tools.feasibility_checks._support.device_authorization_bootstrap import (
    DeviceAuthorizationBootstrapResult,
)
from tools.feasibility_checks.container_execution_codex_declared_gateways_refresh.check import (  # noqa: E501
    _codex_exec_arguments,
)
from tools.feasibility_checks.container_execution_hook_init_only.context_nonce_contract import (
    CONTEXT_EFFECT_EVENTS,
    context_markers_by_event,
    validate_context_nonce,
)
from tools.feasibility_checks.container_execution_hook_init_only.live_runner import (
    HookImplementationStrategy,
    HookLiveProvider,
    ProviderHookLiveGateFailed,
    ProviderHookLiveRequest,
    ProviderHookStrategyEvidence,
    isolated_credential_bootstrap_failure_kind,
    parse_provider_hook_sanitized_capture,
    sanitized_capture_failure_kind,
)
from tools.feasibility_checks.container_execution_hook_init_only.probe_asset_contract import (
    HookProbeAssetContractError,
    ProviderHookProbeAssets,
    build_provider_hook_probe_assets,
    validate_provider_hook_probe_assets,
)
from tools.feasibility_checks.container_execution_hook_init_only.production_live_adapter import (
    DeclaredGatewayHookSubstrateGateRuntime,
    PrivateHookProbeStateFactory,
    PrivateStateBoundProductionHookRuntime,
    ProductionHookAdapter,
    ProductionHookProviderRuntime,
    ProductionHookRuntime,
    ProductionHookRuntimeNames,
    ProductionHookStrategyPlan,
    ProductionHookTurnObservation,
)
from tools.feasibility_checks.container_execution_hook_init_only.production_topology import (
    build_default_production_hook_dependencies,
)


class CodexProviderNativeHookLiveSurface(Protocol):
    def run(
        self,
        request: ProviderHookLiveRequest,
    ) -> tuple[bytes, ...]: ...

    def close(self) -> bool: ...

    def project_oauth_source_lifecycle_evidence(
        self,
    ) -> ProjectOAuthProviderLifecycleEvidence: ...


class CodexProductionHookDocker(Protocol):
    """Own the disposable production image, hook sidecar, and provider processes."""

    def open(
        self,
        request: ProviderHookLiveRequest,
        probe_assets: ProviderHookProbeAssets,
    ) -> None: ...

    def run_strategy(
        self,
        request: ProviderHookLiveRequest,
        strategy: HookImplementationStrategy,
    ) -> bytes: ...

    def close(self) -> bool: ...

    def project_oauth_source_lifecycle_evidence(
        self,
    ) -> ProjectOAuthProviderLifecycleEvidence: ...


class CodexProductionHookOAuth(Protocol):
    """Bootstrap only the isolated in-container Codex subscription credential store."""

    def bootstrap_isolated(
        self,
        *,
        docker: CodexProductionHookDocker,
        request: ProviderHookLiveRequest,
    ) -> bool: ...


class CodexProductionHookModelGateway(Protocol):
    """Prove declared routing and attest sanitized model runtime observations."""

    def prove_declared_routes(
        self,
        *,
        docker: CodexProductionHookDocker,
        request: ProviderHookLiveRequest,
    ) -> bool: ...

    def validate_strategy_capture(
        self,
        *,
        docker: CodexProductionHookDocker,
        request: ProviderHookLiveRequest,
        strategy: HookImplementationStrategy,
        capture: bytes,
    ) -> bool: ...


class CodexProductionHookLiveSurface:
    """Compose production Docker, isolated OAuth, and declared model gateway seams."""

    def __init__(
        self,
        *,
        docker: CodexProductionHookDocker,
        oauth: CodexProductionHookOAuth,
        model_gateway: CodexProductionHookModelGateway,
        probe_asset_loader: Callable[[str], ProviderHookProbeAssets] = (
            build_provider_hook_probe_assets
        ),
    ) -> None:
        self._docker = docker
        self._oauth = oauth
        self._model_gateway = model_gateway
        self._probe_asset_loader = probe_asset_loader
        self._run_started = False
        self._closed = False

    def run(self, request: ProviderHookLiveRequest) -> tuple[bytes, ...]:
        if (
            type(request) is not ProviderHookLiveRequest
            or request.provider is not HookLiveProvider.CODEX
        ):
            raise ValueError("Codex production surface requires one Codex request")
        if self._run_started or self._closed:
            raise RuntimeError("Codex production surface is single-use")
        self._run_started = True
        try:
            probe_assets = self._probe_asset_loader(request.provider.value)
            validate_provider_hook_probe_assets(probe_assets)
        except HookProbeAssetContractError:
            raise ProviderHookLiveGateFailed(
                provider=request.provider,
                strategy=None,
                kind="stop_probe_asset_mismatch",
            ) from None
        if (
            probe_assets.probe_configuration_sha256 != request.expected_probe_configuration_sha256
            or probe_assets.probe_handler_sha256 != request.expected_probe_handler_sha256
        ):
            raise ProviderHookLiveGateFailed(
                provider=request.provider,
                strategy=None,
                kind="stop_probe_asset_mismatch",
            )
        self._docker.open(request, probe_assets)
        if (
            self._model_gateway.prove_declared_routes(
                docker=self._docker,
                request=request,
            )
            is not True
        ):
            raise ProviderHookLiveGateFailed(
                provider=request.provider,
                strategy=None,
                kind="declared_gateway_route_unproven",
            )
        if (
            self._oauth.bootstrap_isolated(
                docker=self._docker,
                request=request,
            )
            is not True
        ):
            raise ProviderHookLiveGateFailed(
                provider=request.provider,
                strategy=None,
                kind=isolated_credential_bootstrap_failure_kind(
                    getattr(self._oauth, "bootstrap_failure_stage", None)
                ),
            )
        captures: list[bytes] = []
        for strategy in HookImplementationStrategy:
            capture = self._docker.run_strategy(request, strategy)
            if type(capture) is not bytes:
                raise ProviderHookLiveGateFailed(
                    provider=request.provider,
                    strategy=strategy,
                    kind="sanitized_capture_state_unproven",
                )
            if (
                self._model_gateway.validate_strategy_capture(
                    docker=self._docker,
                    request=request,
                    strategy=strategy,
                    capture=capture,
                )
                is not True
            ):
                raise ProviderHookLiveGateFailed(
                    provider=request.provider,
                    strategy=strategy,
                    kind="model_runtime_lock_unproven",
                )
            captures.append(capture)
        return tuple(captures)

    def close(self) -> bool:
        if self._closed:
            return False
        self._closed = True
        return self._docker.close() is True

    @property
    def cleanup_failure_operation(self) -> str | None:
        return getattr(self._docker, "cleanup_failure_operation", None)

    def project_oauth_source_lifecycle_evidence(
        self,
    ) -> ProjectOAuthProviderLifecycleEvidence:
        if self._closed is not True:
            raise RuntimeError("project OAuth source lifecycle evidence requires close")
        return self._docker.project_oauth_source_lifecycle_evidence()


CodexLiveSurfaceFactory = Callable[[], CodexProviderNativeHookLiveSurface]
_MAXIMUM_PROVIDER_OUTPUT_BYTES = 16 * 1024 * 1024


def build_codex_hook_cli_resume_arguments(
    *,
    container_name: str,
    model_gateway_name: str,
    oauth_gateway_name: str,
    prompt: str,
    provider_thread_id: str | None,
) -> tuple[str, ...]:
    """Build one hook-bearing Codex CLI process behind declared gateways."""

    if not isinstance(prompt, str) or not prompt or "\x00" in prompt or len(prompt) > 65_536:
        raise ValueError("prompt must be one bounded string")
    if provider_thread_id is not None and (
        not isinstance(provider_thread_id, str)
        or not provider_thread_id
        or "\x00" in provider_thread_id
        or any(character.isspace() for character in provider_thread_id)
    ):
        raise ValueError("provider_thread_id is invalid")
    resume = ("resume",) if provider_thread_id is not None else ()
    thread = (provider_thread_id,) if provider_thread_id is not None else ()
    arguments = _codex_exec_arguments(
        container_name=container_name,
        model_gateway_name=model_gateway_name,
        auth_gateway_name=oauth_gateway_name,
        provider_arguments=(
            "codex",
            "--ask-for-approval",
            "never",
            "--sandbox",
            "workspace-write",
            "exec",
            *resume,
            "--json",
            "--skip-git-repo-check",
            "--model",
            CODEX_DECLARED_GATEWAY_MODEL_ID,
            *thread,
            "--",
            prompt,
        ),
    )
    return arguments


def build_codex_hook_long_lived_arguments(
    *,
    container_name: str,
    model_gateway_name: str,
    oauth_gateway_name: str,
) -> tuple[str, ...]:
    """Build the pinned Codex app-server candidate for a long-lived process."""

    arguments = _codex_exec_arguments(
        container_name=container_name,
        model_gateway_name=model_gateway_name,
        auth_gateway_name=oauth_gateway_name,
        provider_arguments=(
            "codex",
            "app-server",
            "--listen",
            "stdio://",
        ),
    )
    return (arguments[0], "--interactive", *arguments[1:])


@dataclass(frozen=True)
class CodexSanitizedTurnObservation:
    thread_identity_sha256: str
    completed_turn_count: int
    tool_action_count: int
    assistant_message_count: int
    context_effect_observed_by_event: tuple[tuple[str, bool], ...]


def sanitize_codex_hook_turn_output(
    raw_output: bytearray,
    *,
    context_nonce: str,
) -> CodexSanitizedTurnObservation:
    """Reduce bounded Codex JSONL and clear its mutable caller-owned buffer.

    Clearing the bytearray is a bounded-ownership/non-persistence measure, not a
    claim that immutable Python decoder intermediates were erased from memory.
    """

    if type(raw_output) is not bytearray or not raw_output:
        raise ValueError("Codex hook turn output is invalid")
    try:
        validate_context_nonce(context_nonce)
    except ValueError:
        raise ValueError("Codex context nonce is invalid") from None
    try:
        if len(raw_output) > _MAXIMUM_PROVIDER_OUTPUT_BYTES:
            raise ValueError
        text = bytes(raw_output).decode("utf-8")
        parsed = _parse_codex_turn(text)
        assistant_text: list[str] = []
        assistant_message_ids: set[str] = set()
        for line in text.splitlines():
            event = json.loads(line)
            if event.get("type") not in {
                "item.started",
                "item.updated",
                "item.completed",
            }:
                continue
            item = event.get("item")
            if not isinstance(item, dict) or item.get("type") != "agent_message":
                continue
            item_id = item.get("id")
            message = item.get("text")
            if not isinstance(item_id, str) or not item_id or not isinstance(message, str):
                raise ValueError
            assistant_message_ids.add(item_id)
            assistant_text.append(message)
        if not assistant_message_ids:
            raise ValueError
        combined_assistant_text = "\n".join(assistant_text)
        context_effect_observed_by_event = tuple(
            (event, marker in combined_assistant_text)
            for event, marker in context_markers_by_event(context_nonce)
        )
        if tuple(event for event, _observed in context_effect_observed_by_event) != (
            CONTEXT_EFFECT_EVENTS
        ):
            raise ValueError
        return CodexSanitizedTurnObservation(
            thread_identity_sha256=hashlib.sha256(parsed.thread_id.encode("utf-8")).hexdigest(),
            completed_turn_count=parsed.model_turn_count,
            tool_action_count=parsed.tool_action_count,
            assistant_message_count=len(assistant_message_ids),
            context_effect_observed_by_event=context_effect_observed_by_event,
        )
    except BaseException:
        raise ValueError("Codex hook turn output is invalid") from None
    finally:
        raw_output[:] = b"\x00" * len(raw_output)
        raw_output.clear()


class CodexProductionHookAdapter(ProductionHookAdapter):
    """Concrete Codex command/sanitization/lifecycle adapter over one live runtime."""

    def __init__(self, *, runtime: ProductionHookRuntime) -> None:
        super().__init__(
            provider=HookLiveProvider.CODEX,
            runtime=runtime,
            strategy_plan_builder=self._build_strategy_plan,
            turn_sanitizer=_sanitize_codex_production_turn,
        )

    @staticmethod
    def _build_strategy_plan(
        request: ProviderHookLiveRequest,
        strategy: HookImplementationStrategy,
        names: ProductionHookRuntimeNames,
    ) -> ProductionHookStrategyPlan:
        if strategy is HookImplementationStrategy.CLI_RESUME:
            argument_sets = (
                build_codex_hook_cli_resume_arguments(
                    container_name=names.agent_container_name,
                    model_gateway_name=names.model_gateway_name,
                    oauth_gateway_name=names.oauth_gateway_name,
                    prompt=request.initial_task_prompt,
                    provider_thread_id=None,
                ),
            )

            def build_resume(provider_thread_id: str) -> tuple[str, ...]:
                return build_codex_hook_cli_resume_arguments(
                    container_name=names.agent_container_name,
                    model_gateway_name=names.model_gateway_name,
                    oauth_gateway_name=names.oauth_gateway_name,
                    prompt=request.public_feedback_prompt,
                    provider_thread_id=provider_thread_id,
                )

            deferred_resume_builder = build_resume
        else:
            argument_sets = (
                build_codex_hook_long_lived_arguments(
                    container_name=names.agent_container_name,
                    model_gateway_name=names.model_gateway_name,
                    oauth_gateway_name=names.oauth_gateway_name,
                ),
            )
            deferred_resume_builder = None
        return ProductionHookStrategyPlan(
            provider=HookLiveProvider.CODEX,
            strategy=strategy,
            docker_exec_argument_sets=argument_sets,
            prompts=(request.initial_task_prompt, request.public_feedback_prompt),
            context_nonce=request.context_nonce,
            hard_timeout_seconds=request.hard_timeout_seconds,
            maximum_model_turns=request.maximum_model_turns_per_scenario,
            resume_requires_first_turn_identity=(deferred_resume_builder is not None),
            deferred_resume_builder=deferred_resume_builder,
        )


class CodexOfficialUserAssistedOAuthBootstrap:
    """Reduce the reviewed container-local device flow to one success bit."""

    def __init__(
        self,
        bootstrap: Callable[[], DeviceAuthorizationBootstrapResult],
    ) -> None:
        if not callable(bootstrap):
            raise TypeError("bootstrap must be callable")
        self._bootstrap = bootstrap

    def bootstrap_official_user_assisted(self) -> bool:
        try:
            evidence = self._bootstrap()
        except BaseException:
            return False
        return type(evidence) is DeviceAuthorizationBootstrapResult and evidence.succeeded


def _sanitize_codex_production_turn(
    raw_output: bytearray,
    context_nonce: str,
) -> ProductionHookTurnObservation:
    observation = sanitize_codex_hook_turn_output(
        raw_output,
        context_nonce=context_nonce,
    )
    return ProductionHookTurnObservation(
        provider_identity_sha256=observation.thread_identity_sha256,
        model_turn_count=observation.completed_turn_count,
        tool_action_count=observation.tool_action_count,
        assistant_message_count=observation.assistant_message_count,
        context_effect_observed_by_event=observation.context_effect_observed_by_event,
    )


class CodexProviderNativeHookLiveDriver:
    """Own the disposable Codex declared-gateway hook surface lazily."""

    provider = HookLiveProvider.CODEX

    def __init__(
        self,
        *,
        surface_factory: CodexLiveSurfaceFactory | None = None,
        project_oauth_source: ProjectOAuthSourceRuntimeConfiguration | None = None,
    ) -> None:
        if surface_factory is not None and not callable(surface_factory):
            raise TypeError("surface_factory must be callable or None")
        if project_oauth_source is not None and (
            type(project_oauth_source) is not ProjectOAuthSourceRuntimeConfiguration
        ):
            raise TypeError(
                "project_oauth_source must be a " "ProjectOAuthSourceRuntimeConfiguration or None"
            )
        if surface_factory is not None and project_oauth_source is not None:
            raise ValueError("surface_factory and project_oauth_source are mutually exclusive")
        self._surface_factory = surface_factory or (
            lambda: _build_codex_live_surface(project_oauth_source=project_oauth_source)
        )
        self._surface: CodexProviderNativeHookLiveSurface | None = None
        self._closed = False

    def run(
        self,
        request: ProviderHookLiveRequest,
    ) -> tuple[ProviderHookStrategyEvidence, ...]:
        if type(request) is not ProviderHookLiveRequest or request.provider is not self.provider:
            raise ValueError("Codex driver requires one Codex provider request")
        if self._closed or self._surface is not None:
            raise RuntimeError("Codex live driver is single-use")
        self._surface = self._surface_factory()
        captures = self._surface.run(request)
        if type(captures) is not tuple or len(captures) != len(HookImplementationStrategy):
            raise ProviderHookLiveGateFailed(
                provider=self.provider,
                strategy=None,
                kind="sanitized_capture_state_unproven",
            )
        try:
            return tuple(
                parse_provider_hook_sanitized_capture(
                    capture,
                    expected_provider=self.provider,
                    expected_strategy=strategy,
                    expected_context_nonce_sha256=request.context_nonce_sha256,
                    expected_context_marker_sha256_by_event=(
                        request.context_marker_sha256_by_event
                    ),
                )
                for capture, strategy in zip(
                    captures,
                    HookImplementationStrategy,
                    strict=True,
                )
            )
        except ValueError as error:
            raise ProviderHookLiveGateFailed(
                provider=self.provider,
                strategy=None,
                kind=sanitized_capture_failure_kind(error),
            ) from None

    def close(self) -> bool:
        if self._closed:
            return False
        self._closed = True
        if self._surface is None:
            return True
        return self._surface.close() is True

    @property
    def cleanup_failure_operation(self) -> str | None:
        if self._surface is None:
            return None
        return getattr(self._surface, "cleanup_failure_operation", None)

    def project_oauth_source_lifecycle_evidence(
        self,
    ) -> ProjectOAuthProviderLifecycleEvidence:
        if self._closed is not True or self._surface is None:
            raise RuntimeError("project OAuth source lifecycle evidence is unavailable")
        return self._surface.project_oauth_source_lifecycle_evidence()


def build_codex_production_hook_live_surface(
    *,
    provider_runtime: ProductionHookProviderRuntime | None = None,
    private_state_factory: PrivateHookProbeStateFactory | None = None,
) -> CodexProductionHookLiveSurface:
    """Build the v5 lifecycle, remaining inert until the returned surface runs."""

    if (provider_runtime is None) is not (private_state_factory is None):
        raise ValueError("Codex provider runtime and private-state factory must be paired")
    runtime: ProductionHookRuntime
    if provider_runtime is None:
        runtime = DeclaredGatewayHookSubstrateGateRuntime(HookLiveProvider.CODEX)
    else:
        assert private_state_factory is not None
        runtime = PrivateStateBoundProductionHookRuntime(
            provider=HookLiveProvider.CODEX,
            provider_runtime=provider_runtime,
            private_state_factory=private_state_factory,
        )
    adapter = CodexProductionHookAdapter(runtime=runtime)
    return CodexProductionHookLiveSurface(
        docker=adapter,
        oauth=adapter,
        model_gateway=adapter,
    )


def _build_codex_live_surface(
    *,
    project_oauth_source: ProjectOAuthSourceRuntimeConfiguration | None = None,
) -> CodexProviderNativeHookLiveSurface:
    provider_runtime, private_state_factory = build_default_production_hook_dependencies(
        HookLiveProvider.CODEX,
        project_oauth_source=project_oauth_source,
    )
    return build_codex_production_hook_live_surface(
        provider_runtime=provider_runtime,
        private_state_factory=private_state_factory,
    )
