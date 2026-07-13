"""Pure Claude Code setup renderer."""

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
    AgentHookEvent.SESSION_END: "SessionEnd",
}
_MATCHER_NAMES = {ToolCategory.SHELL_COMMAND: "Bash"}


class ClaudeCodeAgentSetupRenderer(AgentSetupRenderer):
    def __init__(self, *, native_hook_contract_version: str | None = None) -> None:
        if native_hook_contract_version is not None:
            validate_stable_identifier(
                "native_hook_contract_version", native_hook_contract_version
            )
        self._native_hook_contract_version = native_hook_contract_version

    def render_instructions(
        self,
        contribution: AgentInstructions,
    ) -> RenderedAgentInstructions:
        return render_managed_instructions(
            contribution,
            target_path=PurePosixPath("CLAUDE.md"),
        )

    def render_hook_bundle(
        self,
        contribution: AgentHookBundle,
    ) -> RenderedAgentHookBundle:
        if self._native_hook_contract_version is None:
            raise AgentSetupRenderError(
                "Claude Code hook rendering requires an explicit native hook contract version"
            )
        return render_native_hook_bundle(
            contribution,
            config_path=PurePosixPath(".claude/settings.json"),
            provider_id="claude-code",
            native_hook_contract_version=self._native_hook_contract_version,
            event_names=_EVENT_NAMES,
            matcher_names=_MATCHER_NAMES,
        )
