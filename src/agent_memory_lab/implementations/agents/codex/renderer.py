"""Pure Codex setup renderer."""

import re
from pathlib import PurePosixPath

from agent_memory_lab.implementations.agents.rendering import (
    render_managed_instructions,
    render_native_hook_bundle,
)
from agent_memory_lab.interfaces.agent_setup_renderer import (
    AgentSetupRenderer,
    AgentSetupRenderError,
)
from agent_memory_lab.models.agent_setup import (
    AgentHookBundle,
    AgentHookEvent,
    AgentInstructions,
    RenderedAgentHookBundle,
    RenderedAgentInstructions,
    ToolCategory,
)
from agent_memory_lab.models.memory import validate_stable_identifier

_EVENT_NAMES = {
    AgentHookEvent.SESSION_START: "SessionStart",
    AgentHookEvent.USER_PROMPT_SUBMIT: "UserPromptSubmit",
    AgentHookEvent.PRE_TOOL_USE: "PreToolUse",
    AgentHookEvent.POST_TOOL_USE: "PostToolUse",
    AgentHookEvent.STOP: "Stop",
}


class CodexAgentSetupRenderer(AgentSetupRenderer):
    def __init__(
        self,
        *,
        native_hook_contract_version: str | None = None,
        shell_tool_names: tuple[str, ...] = (),
    ) -> None:
        if native_hook_contract_version is not None:
            validate_stable_identifier(
                "native_hook_contract_version", native_hook_contract_version
            )
        if type(shell_tool_names) is not tuple or any(
            type(tool_name) is not str for tool_name in shell_tool_names
        ):
            raise ValueError("shell_tool_names must be an immutable tuple of stable names")
        for tool_name in shell_tool_names:
            validate_stable_identifier("shell tool name", tool_name)
        if len(shell_tool_names) != len(set(shell_tool_names)):
            raise ValueError("shell_tool_names must be unique")
        self._native_hook_contract_version = native_hook_contract_version
        self._shell_tool_names = tuple(sorted(shell_tool_names))

    def render_instructions(
        self,
        contribution: AgentInstructions,
    ) -> RenderedAgentInstructions:
        return render_managed_instructions(
            contribution,
            target_path=PurePosixPath("AGENTS.md"),
        )

    def render_hook_bundle(
        self,
        contribution: AgentHookBundle,
    ) -> RenderedAgentHookBundle:
        if self._native_hook_contract_version is None:
            raise AgentSetupRenderError(
                "Codex hook rendering requires an explicit native hook contract version"
            )
        matcher_names = {}
        if self._shell_tool_names:
            alternatives = "|".join(re.escape(name) for name in self._shell_tool_names)
            matcher_names[ToolCategory.SHELL_COMMAND] = f"^(?:{alternatives})$"
        return render_native_hook_bundle(
            contribution,
            config_path=PurePosixPath(".codex/hooks.json"),
            provider_id="codex",
            native_hook_contract_version=self._native_hook_contract_version,
            event_names=_EVENT_NAMES,
            matcher_names=matcher_names,
            required_feature_flags=("features.hooks",),
        )
