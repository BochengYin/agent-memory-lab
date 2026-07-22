"""Claude-specific adapter for the provider-native hook live runner."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol
from uuid import UUID, uuid4

from agent_memory_lab.execution.provider_hook_live_evidence import (
    ProjectOAuthProviderLifecycleEvidence,
)
from agent_memory_lab.implementations.agents.claude_code.agent import (
    _parse_claude_code_turn,
)
from agent_memory_lab.implementations.authentication.project_oauth_source_runtime import (
    ProjectOAuthSourceRuntimeConfiguration,
)
from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh.check import (  # noqa: E501
    MODEL_GATEWAY_PORT,
    OAUTH_GATEWAY_PORT,
)
from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh.oauth_execution import (  # noqa: E501
    ClaudeSubscriptionLoginEvidence,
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


class ClaudeProviderNativeHookLiveSurface(Protocol):
    def run(
        self,
        request: ProviderHookLiveRequest,
    ) -> tuple[bytes, ...]: ...

    def close(self) -> bool: ...

    def project_oauth_source_lifecycle_evidence(
        self,
    ) -> ProjectOAuthProviderLifecycleEvidence: ...


class ClaudeProductionHookDocker(Protocol):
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


class ClaudeProductionHookOAuth(Protocol):
    """Bootstrap only the isolated in-container Claude subscription credential store."""

    def bootstrap_isolated(
        self,
        *,
        docker: ClaudeProductionHookDocker,
        request: ProviderHookLiveRequest,
    ) -> bool: ...


class ClaudeProductionHookModelGateway(Protocol):
    """Prove declared routing and attest sanitized model runtime observations."""

    def prove_declared_routes(
        self,
        *,
        docker: ClaudeProductionHookDocker,
        request: ProviderHookLiveRequest,
    ) -> bool: ...

    def validate_strategy_capture(
        self,
        *,
        docker: ClaudeProductionHookDocker,
        request: ProviderHookLiveRequest,
        strategy: HookImplementationStrategy,
        capture: bytes,
    ) -> bool: ...


class ClaudeProductionHookLiveSurface:
    """Compose production Docker, isolated OAuth, and declared model gateway seams."""

    def __init__(
        self,
        *,
        docker: ClaudeProductionHookDocker,
        oauth: ClaudeProductionHookOAuth,
        model_gateway: ClaudeProductionHookModelGateway,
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
            or request.provider is not HookLiveProvider.CLAUDE
        ):
            raise ValueError("Claude production surface requires one Claude request")
        if self._run_started or self._closed:
            raise RuntimeError("Claude production surface is single-use")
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


ClaudeLiveSurfaceFactory = Callable[[], ClaudeProviderNativeHookLiveSurface]
_MAXIMUM_PROVIDER_OUTPUT_BYTES = 16 * 1024 * 1024


def build_claude_hook_cli_resume_arguments(
    *,
    container_name: str,
    model_gateway_name: str,
    oauth_gateway_name: str,
    session_id: UUID,
    attempt_number: int,
    prompt: str,
) -> tuple[str, ...]:
    """Build one hook-bearing Claude CLI process behind declared gateways."""

    _require_container_inputs(
        container_name=container_name,
        model_gateway_name=model_gateway_name,
        oauth_gateway_name=oauth_gateway_name,
        session_id=session_id,
        prompt=prompt,
    )
    if type(attempt_number) is not int or attempt_number not in {1, 2}:
        raise ValueError("attempt_number must be 1 or 2")
    session_arguments = (
        ("--session-id", str(session_id)) if attempt_number == 1 else ("--resume", str(session_id))
    )
    return (
        "exec",
        "--workdir",
        "/workspace",
        "--env",
        f"ANTHROPIC_BASE_URL=http://{model_gateway_name}:{MODEL_GATEWAY_PORT}",
        "--env",
        f"HTTPS_PROXY=http://{oauth_gateway_name}:{OAUTH_GATEWAY_PORT}",
        "--env",
        f"HTTP_PROXY=http://{oauth_gateway_name}:{OAUTH_GATEWAY_PORT}",
        "--env",
        f"NO_PROXY={model_gateway_name}",
        "--env",
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1",
        "--env",
        "DISABLE_AUTOUPDATER=1",
        container_name,
        "claude",
        "--print",
        "--output-format",
        "stream-json",
        "--verbose",
        "--include-hook-events",
        "--model",
        "claude-sonnet-4-5",
        "--permission-mode",
        "dontAsk",
        "--allowedTools",
        "Bash",
        "--tools",
        "Bash",
        *session_arguments,
        "--",
        prompt,
    )


def build_claude_hook_long_lived_arguments(
    *,
    container_name: str,
    model_gateway_name: str,
    oauth_gateway_name: str,
    session_id: UUID,
) -> tuple[str, ...]:
    """Build the pinned streaming-input candidate for one long-lived Claude process."""

    _require_container_inputs(
        container_name=container_name,
        model_gateway_name=model_gateway_name,
        oauth_gateway_name=oauth_gateway_name,
        session_id=session_id,
        prompt="streamed-separately",
    )
    arguments = build_claude_hook_cli_resume_arguments(
        container_name=container_name,
        model_gateway_name=model_gateway_name,
        oauth_gateway_name=oauth_gateway_name,
        session_id=session_id,
        attempt_number=1,
        prompt="streamed-separately",
    )
    prompt_index = len(arguments) - 2
    return (
        arguments[0],
        "--interactive",
        *arguments[1:prompt_index],
        "--input-format",
        "stream-json",
    )


@dataclass(frozen=True)
class ClaudeSanitizedTurnObservation:
    session_identity_sha256: str
    model_turn_count: int
    tool_action_count: int
    assistant_message_count: int
    context_effect_observed_by_event: tuple[tuple[str, bool], ...]


def sanitize_claude_hook_turn_output(
    raw_output: bytearray,
    *,
    context_nonce: str,
) -> ClaudeSanitizedTurnObservation:
    """Reduce bounded Claude JSONL and clear its mutable caller-owned buffer.

    Clearing the bytearray is a bounded-ownership/non-persistence measure, not a
    claim that immutable Python decoder intermediates were erased from memory.
    """

    if type(raw_output) is not bytearray or not raw_output:
        raise ValueError("Claude hook turn output is invalid")
    try:
        validate_context_nonce(context_nonce)
    except ValueError:
        raise ValueError("Claude context nonce is invalid") from None
    try:
        if len(raw_output) > _MAXIMUM_PROVIDER_OUTPUT_BYTES:
            raise ValueError
        text = bytes(raw_output).decode("utf-8")
        parsed = _parse_claude_code_turn(text)
        assistant_text: list[str] = []
        assistant_message_count = 0
        for line in text.splitlines():
            event = json.loads(line)
            if event.get("type") == "assistant":
                assistant_message_count += 1
                message = event.get("message")
                content = message.get("content") if isinstance(message, dict) else None
                if not isinstance(content, list):
                    raise ValueError
                for block in content:
                    if not isinstance(block, dict):
                        raise ValueError
                    if block.get("type") == "text":
                        value = block.get("text")
                        if not isinstance(value, str):
                            raise ValueError
                        assistant_text.append(value)
            elif event.get("type") == "result":
                result = event.get("result")
                if isinstance(result, str):
                    assistant_text.append(result)
        if assistant_message_count <= 0:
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
        return ClaudeSanitizedTurnObservation(
            session_identity_sha256=hashlib.sha256(parsed.session_id.encode("utf-8")).hexdigest(),
            model_turn_count=parsed.model_turn_count,
            tool_action_count=parsed.tool_action_count,
            assistant_message_count=assistant_message_count,
            context_effect_observed_by_event=context_effect_observed_by_event,
        )
    except BaseException:
        raise ValueError("Claude hook turn output is invalid") from None
    finally:
        raw_output[:] = b"\x00" * len(raw_output)
        raw_output.clear()


class ClaudeProductionHookAdapter(ProductionHookAdapter):
    """Concrete Claude command/sanitization/lifecycle adapter over one live runtime."""

    def __init__(
        self,
        *,
        runtime: ProductionHookRuntime,
        session_id_factory: Callable[[], UUID] = uuid4,
    ) -> None:
        if not callable(session_id_factory):
            raise TypeError("session_id_factory must be callable")
        self._session_id_factory = session_id_factory
        super().__init__(
            provider=HookLiveProvider.CLAUDE,
            runtime=runtime,
            strategy_plan_builder=self._build_strategy_plan,
            turn_sanitizer=_sanitize_claude_production_turn,
        )

    def _build_strategy_plan(
        self,
        request: ProviderHookLiveRequest,
        strategy: HookImplementationStrategy,
        names: ProductionHookRuntimeNames,
    ) -> ProductionHookStrategyPlan:
        session_id = self._session_id_factory()
        if type(session_id) is not UUID or session_id.version != 4:
            raise ValueError("session_id_factory must return one UUIDv4")
        if strategy is HookImplementationStrategy.CLI_RESUME:
            argument_sets = (
                build_claude_hook_cli_resume_arguments(
                    container_name=names.agent_container_name,
                    model_gateway_name=names.model_gateway_name,
                    oauth_gateway_name=names.oauth_gateway_name,
                    session_id=session_id,
                    attempt_number=1,
                    prompt=request.initial_task_prompt,
                ),
                build_claude_hook_cli_resume_arguments(
                    container_name=names.agent_container_name,
                    model_gateway_name=names.model_gateway_name,
                    oauth_gateway_name=names.oauth_gateway_name,
                    session_id=session_id,
                    attempt_number=2,
                    prompt=request.public_feedback_prompt,
                ),
            )
        else:
            argument_sets = (
                build_claude_hook_long_lived_arguments(
                    container_name=names.agent_container_name,
                    model_gateway_name=names.model_gateway_name,
                    oauth_gateway_name=names.oauth_gateway_name,
                    session_id=session_id,
                ),
            )
        return ProductionHookStrategyPlan(
            provider=HookLiveProvider.CLAUDE,
            strategy=strategy,
            docker_exec_argument_sets=argument_sets,
            prompts=(request.initial_task_prompt, request.public_feedback_prompt),
            context_nonce=request.context_nonce,
            hard_timeout_seconds=request.hard_timeout_seconds,
            maximum_model_turns=request.maximum_model_turns_per_scenario,
        )


class ClaudeOfficialUserAssistedOAuthBootstrap:
    """Reduce the reviewed Claude relay to one secret-free success capability."""

    def __init__(
        self,
        bootstrap: Callable[[], ClaudeSubscriptionLoginEvidence],
    ) -> None:
        if not callable(bootstrap):
            raise TypeError("bootstrap must be callable")
        self._bootstrap = bootstrap

    def bootstrap_official_user_assisted(self) -> bool:
        try:
            evidence = self._bootstrap()
        except BaseException:
            return False
        return type(evidence) is ClaudeSubscriptionLoginEvidence and all(
            (
                evidence.official_claudeai_flow_used,
                evidence.user_assisted_handoff_completed,
                evidence.official_browser_url_allowlisted,
                evidence.pinned_authorization_query_shape_validated,
                evidence.one_time_values_registered_before_relay,
                evidence.raw_bootstrap_streams_not_persisted,
                evidence.credential_materialized_in_tmpfs,
                evidence.attempts_can_run_headless,
                evidence.post_login_retained_evidence_scanned,
                evidence.post_login_retained_evidence_secret_free,
                evidence.raw_output_bounded,
                evidence.raw_output_not_persisted,
                evidence.handoff_secrets_not_returned,
            )
        )


def _sanitize_claude_production_turn(
    raw_output: bytearray,
    context_nonce: str,
) -> ProductionHookTurnObservation:
    observation = sanitize_claude_hook_turn_output(
        raw_output,
        context_nonce=context_nonce,
    )
    return ProductionHookTurnObservation(
        provider_identity_sha256=observation.session_identity_sha256,
        model_turn_count=observation.model_turn_count,
        tool_action_count=observation.tool_action_count,
        assistant_message_count=observation.assistant_message_count,
        context_effect_observed_by_event=observation.context_effect_observed_by_event,
    )


def _require_container_inputs(
    *,
    container_name: str,
    model_gateway_name: str,
    oauth_gateway_name: str,
    session_id: UUID,
    prompt: str,
) -> None:
    safe = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.-")
    for name, value in (
        ("container_name", container_name),
        ("model_gateway_name", model_gateway_name),
        ("oauth_gateway_name", oauth_gateway_name),
    ):
        if (
            not isinstance(value, str)
            or not value
            or not value[0].isalnum()
            or any(character not in safe for character in value)
        ):
            raise ValueError(f"{name} is invalid")
    if model_gateway_name == oauth_gateway_name:
        raise ValueError("model and OAuth gateway names must differ")
    if type(session_id) is not UUID or session_id.version != 4:
        raise ValueError("session_id must be one UUIDv4")
    if not isinstance(prompt, str) or not prompt or "\x00" in prompt or len(prompt) > 65_536:
        raise ValueError("prompt must be one bounded string")


class ClaudeProviderNativeHookLiveDriver:
    """Own the disposable Claude declared-gateway hook surface lazily."""

    provider = HookLiveProvider.CLAUDE

    def __init__(
        self,
        *,
        surface_factory: ClaudeLiveSurfaceFactory | None = None,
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
            lambda: _build_claude_live_surface(project_oauth_source=project_oauth_source)
        )
        self._surface: ClaudeProviderNativeHookLiveSurface | None = None
        self._closed = False

    def run(
        self,
        request: ProviderHookLiveRequest,
    ) -> tuple[ProviderHookStrategyEvidence, ...]:
        if type(request) is not ProviderHookLiveRequest or request.provider is not self.provider:
            raise ValueError("Claude driver requires one Claude provider request")
        if self._closed or self._surface is not None:
            raise RuntimeError("Claude live driver is single-use")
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


def build_claude_production_hook_live_surface(
    *,
    provider_runtime: ProductionHookProviderRuntime | None = None,
    private_state_factory: PrivateHookProbeStateFactory | None = None,
) -> ClaudeProductionHookLiveSurface:
    """Build the v5 lifecycle, remaining inert until the returned surface runs."""

    if (provider_runtime is None) is not (private_state_factory is None):
        raise ValueError("Claude provider runtime and private-state factory must be paired")
    runtime: ProductionHookRuntime
    if provider_runtime is None:
        runtime = DeclaredGatewayHookSubstrateGateRuntime(HookLiveProvider.CLAUDE)
    else:
        assert private_state_factory is not None
        runtime = PrivateStateBoundProductionHookRuntime(
            provider=HookLiveProvider.CLAUDE,
            provider_runtime=provider_runtime,
            private_state_factory=private_state_factory,
        )
    adapter = ClaudeProductionHookAdapter(runtime=runtime)
    return ClaudeProductionHookLiveSurface(
        docker=adapter,
        oauth=adapter,
        model_gateway=adapter,
    )


def _build_claude_live_surface(
    *,
    project_oauth_source: ProjectOAuthSourceRuntimeConfiguration | None = None,
) -> ClaudeProviderNativeHookLiveSurface:
    provider_runtime, private_state_factory = build_default_production_hook_dependencies(
        HookLiveProvider.CLAUDE,
        project_oauth_source=project_oauth_source,
    )
    return build_claude_production_hook_live_surface(
        provider_runtime=provider_runtime,
        private_state_factory=private_state_factory,
    )
