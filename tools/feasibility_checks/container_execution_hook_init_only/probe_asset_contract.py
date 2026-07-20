"""Canonical context/effect and cadence assets for provider-native H2 evidence."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from agent_memory_lab.implementations.agents.claude_code.renderer import (
    ClaudeCodeAgentSetupRenderer,
)
from agent_memory_lab.implementations.agents.codex.renderer import (
    CodexAgentSetupRenderer,
)
from agent_memory_lab.models.agent_setup import (
    AgentHook,
    AgentHookBundle,
    AgentHookEvent,
    LocalHookHandler,
    ToolCategory,
)
from agent_memory_lab.models.hook_dispatch import HookEffectPolicy
from agent_memory_lab.models.memory import DeterministicFile
from tools.feasibility_checks.container_execution_hook_init_only.context_nonce_contract import (
    CONTEXT_EFFECT_EVENTS,
)

HOOK_PROBE_CONTRIBUTION_ID = "agent-memory-lab-context-stop-probe"
HOOK_PROBE_HOOK_IDS = (
    "synthetic-session-start-context",
    "synthetic-user-prompt-context",
    "synthetic-post-tool-context",
    "synthetic-stop-block-once",
    "synthetic-session-end-cadence",
)
CADENCE_ONLY_PROBE_EVENTS = ("SessionEnd",)
_PROBE_EVENTS_BY_PROVIDER = {
    "claude": (*CONTEXT_EFFECT_EVENTS, *CADENCE_ONLY_PROBE_EVENTS),
    "codex": CONTEXT_EFFECT_EVENTS,
}
_AGENT_HOOK_EVENT_BY_NATIVE_EVENT = {
    "SessionStart": AgentHookEvent.SESSION_START,
    "UserPromptSubmit": AgentHookEvent.USER_PROMPT_SUBMIT,
    "PostToolUse": AgentHookEvent.POST_TOOL_USE,
    "Stop": AgentHookEvent.STOP,
    "SessionEnd": AgentHookEvent.SESSION_END,
}
HOOK_PROBE_HANDLER_RELATIVE_PATH = PurePosixPath("agent-memory-lab-feasibility-hooks/hook_probe.py")
HOOK_PROBE_HANDLER_SOURCE = Path(__file__).with_name("probe_assets") / "hook_probe.py"

# Literal pins come from the reviewed canonical bytes. The loader verifies them before
# returning any asset to a Docker/OAuth/model composition.
EXPECTED_HOOK_PROBE_HANDLER_SHA256 = (
    "b85f26c1c7cc443db0b3a37c90a4dc3e9c0c7e675d34bae3e658daf86f27c208"
)
EXPECTED_HOOK_PROBE_CONFIGURATION_SHA256 = {
    "claude": "b9b29ea8f94abc9792ce2770ae435464aef6b3c56e945c07ba36f84bd13af956",
    "codex": "2ec2b50b517136d7ab5d2b02fa36beb2ee54784e03c2dba3428c4c71eb8c832d",
}


class HookProbeAssetContractError(ValueError):
    """The single canonical feasibility-probe asset set was missing or changed."""


@dataclass(frozen=True)
class ProviderHookProbeAssets:
    """Exact provider config plus its one private context/cadence executable."""

    provider: str
    config_path: PurePosixPath
    configuration: bytes
    executables: tuple[DeterministicFile, ...]

    @property
    def probe_configuration_sha256(self) -> str:
        return hashlib.sha256(self.configuration).hexdigest()

    @property
    def probe_handler_sha256(self) -> str:
        if len(self.executables) != 1:
            raise HookProbeAssetContractError("the hook probe must contain exactly one executable")
        return hashlib.sha256(self.executables[0].content).hexdigest()


def probe_events_for_provider(provider: str) -> tuple[str, ...]:
    """Return the exact registered events for one pinned provider contract."""

    try:
        return _PROBE_EVENTS_BY_PROVIDER[provider]
    except KeyError as error:
        raise HookProbeAssetContractError("unsupported hook probe provider") from error


def build_provider_hook_probe_assets(provider: str) -> ProviderHookProbeAssets:
    """Render and validate the only admitted synthetic hook probe for one provider."""

    assets = _render_provider_hook_probe_assets(provider)
    validate_provider_hook_probe_assets(assets)
    return assets


def validate_provider_hook_probe_assets(assets: ProviderHookProbeAssets) -> None:
    """Reject altered, missing, or additional probe configuration/executables."""

    if type(assets) is not ProviderHookProbeAssets:
        raise HookProbeAssetContractError("hook probe assets must use the exact typed contract")
    canonical = _render_provider_hook_probe_assets(assets.provider)
    if assets != canonical:
        raise HookProbeAssetContractError("hook probe assets differ from canonical bytes")
    if assets.probe_handler_sha256 != EXPECTED_HOOK_PROBE_HANDLER_SHA256:
        raise HookProbeAssetContractError("hook probe handler hash differs from its pin")
    if (
        assets.probe_configuration_sha256
        != EXPECTED_HOOK_PROBE_CONFIGURATION_SHA256[assets.provider]
    ):
        raise HookProbeAssetContractError(
            "hook probe configuration hash differs from its provider pin"
        )


def _render_provider_hook_probe_assets(provider: str) -> ProviderHookProbeAssets:
    if provider == "claude":
        renderer = ClaudeCodeAgentSetupRenderer()
    elif provider == "codex":
        renderer = CodexAgentSetupRenderer()
    else:
        raise HookProbeAssetContractError("unsupported hook probe provider")
    try:
        handler_content = HOOK_PROBE_HANDLER_SOURCE.read_bytes()
    except OSError as error:
        raise HookProbeAssetContractError("hook probe handler source is unavailable") from error
    handler = LocalHookHandler(
        relative_path=HOOK_PROBE_HANDLER_RELATIVE_PATH,
        content=handler_content,
        timeout_seconds=5,
        effect_policy=HookEffectPolicy.CONTEXT_ONLY_READ_ONLY,
    )
    bundle = AgentHookBundle(
        contribution_id=HOOK_PROBE_CONTRIBUTION_ID,
        owner="agent-memory-lab-feasibility",
        hooks=tuple(
            AgentHook(
                hook_id=hook_id,
                event=_AGENT_HOOK_EVENT_BY_NATIVE_EVENT[event],
                handler=handler,
                tool_category=(ToolCategory.SHELL_COMMAND if event == "PostToolUse" else None),
            )
            for hook_id, event in zip(
                HOOK_PROBE_HOOK_IDS[: len(probe_events_for_provider(provider))],
                probe_events_for_provider(provider),
                strict=True,
            )
        ),
    )
    rendered = renderer.render_hook_bundle(bundle)
    return ProviderHookProbeAssets(
        provider=provider,
        config_path=rendered.config_path,
        configuration=rendered.configuration,
        executables=rendered.handler_files,
    )
