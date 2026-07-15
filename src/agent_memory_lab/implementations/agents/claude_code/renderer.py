"""Pure Claude Code setup renderer."""

from pathlib import PurePosixPath

from agent_memory_lab.implementations.agents.rendering import (
    render_managed_instructions,
    render_native_hook_bundle,
    render_skill_bundle,
)
from agent_memory_lab.interfaces.agent_setup_renderer import AgentSetupRenderer
from agent_memory_lab.models.agent_setup import (
    AgentHookBundle,
    AgentHookEvent,
    AgentInstructions,
    RenderedAgentHookBundle,
    RenderedAgentInstructions,
    RenderedSkillBundle,
    SkillBundle,
    ToolCategory,
)

_EVENT_NAMES = {
    AgentHookEvent.SESSION_START: "SessionStart",
    AgentHookEvent.USER_PROMPT_SUBMIT: "UserPromptSubmit",
    AgentHookEvent.PRE_TOOL_USE: "PreToolUse",
    AgentHookEvent.POST_TOOL_USE: "PostToolUse",
    AgentHookEvent.STOP: "Stop",
    AgentHookEvent.SESSION_END: "SessionEnd",
}
_MATCHER_NAMES = {ToolCategory.SHELL_COMMAND: "Bash"}
_NATIVE_HOOK_CONTRACT_VERSION = "claude-code-2.1.185-hooks"


class ClaudeCodeAgentSetupRenderer(AgentSetupRenderer):
    def render_instructions(
        self,
        contribution: AgentInstructions,
    ) -> RenderedAgentInstructions:
        return render_managed_instructions(
            contribution,
            target_path=PurePosixPath("CLAUDE.md"),
        )

    def render_skill_bundle(self, contribution: SkillBundle) -> RenderedSkillBundle:
        return render_skill_bundle(
            contribution,
            provider_id="claude-code",
            skill_root=PurePosixPath(".claude/skills"),
        )

    def render_hook_bundle(
        self,
        contribution: AgentHookBundle,
    ) -> RenderedAgentHookBundle:
        return render_native_hook_bundle(
            contribution,
            config_path=PurePosixPath(".claude/settings.json"),
            provider_id="claude-code",
            native_hook_contract_version=_NATIVE_HOOK_CONTRACT_VERSION,
            event_names=_EVENT_NAMES,
            matcher_names=_MATCHER_NAMES,
        )
