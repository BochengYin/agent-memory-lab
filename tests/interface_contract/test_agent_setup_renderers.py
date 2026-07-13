from __future__ import annotations

from pathlib import PurePosixPath

import pytest

from agent_memory_lab.implementations.agents.claude_code.renderer import (
    ClaudeCodeAgentSetupRenderer,
)
from agent_memory_lab.implementations.agents.codex.renderer import CodexAgentSetupRenderer
from agent_memory_lab.interfaces.agent_setup_renderer import AgentSetupRenderError
from agent_memory_lab.models.agent_setup import (
    AgentHook,
    AgentHookBundle,
    AgentHookEvent,
    AgentInstructions,
    LocalHookHandler,
    ToolCategory,
)


def local_handler(relative_path: str) -> LocalHookHandler:
    return LocalHookHandler(
        relative_path=PurePosixPath(relative_path),
        content=b"#!/bin/sh\nexit 0\n",
        timeout_seconds=30,
    )


@pytest.mark.parametrize(
    ("renderer", "target_path"),
    (
        (ClaudeCodeAgentSetupRenderer(), PurePosixPath("CLAUDE.md")),
        (CodexAgentSetupRenderer(), PurePosixPath("AGENTS.md")),
    ),
)
def test_instructions_render_as_a_managed_block_in_the_provider_project_source(
    renderer: ClaudeCodeAgentSetupRenderer | CodexAgentSetupRenderer,
    target_path: PurePosixPath,
) -> None:
    contribution = AgentInstructions(
        contribution_id="memory-workflow",
        owner="memory-mechanism",
        managed_block_id="memory-workflow-v1",
        content="Review durable guidance before editing.",
    )

    rendered = renderer.render_instructions(contribution)

    assert rendered.contribution_id == "memory-workflow"
    assert rendered.owner == "memory-mechanism"
    assert rendered.target_path == target_path
    assert rendered.managed_block_id == "memory-workflow-v1"
    assert rendered.content == (
        b"<!-- agent-memory-lab:memory-workflow:memory-workflow-v1:start -->\n"
        b"Review durable guidance before editing.\n"
        b"<!-- agent-memory-lab:memory-workflow:memory-workflow-v1:end -->\n"
    )


def test_instruction_marker_identity_includes_the_unique_contribution_id() -> None:
    renderer = CodexAgentSetupRenderer()
    first = renderer.render_instructions(
        AgentInstructions("first", "mechanism", "shared-block", "First.")
    )
    second = renderer.render_instructions(
        AgentInstructions("second", "mechanism", "shared-block", "Second.")
    )

    assert first.content != second.content
    assert b"agent-memory-lab:first:shared-block" in first.content
    assert b"agent-memory-lab:second:shared-block" in second.content


def test_instruction_marker_encoding_is_injective_when_ids_contain_colons() -> None:
    renderer = CodexAgentSetupRenderer()

    first = renderer.render_instructions(
        AgentInstructions("a:b", "mechanism", "c", "First.")
    )
    second = renderer.render_instructions(
        AgentInstructions("a", "mechanism", "b:c", "Second.")
    )

    assert first.content != second.content
    assert b"agent-memory-lab:a%3Ab:c" in first.content
    assert b"agent-memory-lab:a:b%3Ac" in second.content


@pytest.mark.parametrize(
    (
        "renderer",
        "config_path",
        "shell_matcher",
        "required_feature_flags",
        "provider_id",
        "native_hook_contract_version",
    ),
    (
        (
            ClaudeCodeAgentSetupRenderer(
                native_hook_contract_version="claude-code-hooks-contract-fixture-v1",
            ),
            PurePosixPath(".claude/settings.json"),
            "Bash",
            (),
            "claude-code",
            "claude-code-hooks-contract-fixture-v1",
        ),
        (
            CodexAgentSetupRenderer(
                native_hook_contract_version="codex-hooks-contract-fixture-v1",
                shell_tool_names=("exec_command", "write_stdin"),
            ),
            PurePosixPath(".codex/hooks.json"),
            "^(?:exec_command|write_stdin)$",
            ("features.hooks",),
            "codex",
            "codex-hooks-contract-fixture-v1",
        ),
    ),
)
def test_hook_bundle_resolves_provider_events_matchers_and_local_handlers(
    renderer: ClaudeCodeAgentSetupRenderer | CodexAgentSetupRenderer,
    config_path: PurePosixPath,
    shell_matcher: str,
    required_feature_flags: tuple[str, ...],
    provider_id: str,
    native_hook_contract_version: str,
) -> None:
    contribution = AgentHookBundle(
        contribution_id="learning-hooks",
        owner="memory-mechanism",
        hooks=(
            AgentHook(
                hook_id="pre-flight",
                event=AgentHookEvent.SESSION_START,
                handler=local_handler(".memory/hooks/pre-flight.sh"),
            ),
            AgentHook(
                hook_id="error-detector",
                event=AgentHookEvent.POST_TOOL_USE,
                handler=local_handler(".memory/hooks/error-detector.sh"),
                tool_category=ToolCategory.SHELL_COMMAND,
            ),
        ),
    )

    rendered = renderer.render_hook_bundle(contribution)

    assert rendered.provider_id == provider_id
    assert rendered.native_hook_contract_version == native_hook_contract_version
    assert rendered.config_path == config_path
    assert rendered.required_feature_flags == required_feature_flags
    assert tuple(
        (
            hook.hook_id,
            hook.native_event,
            hook.native_matcher,
            hook.handler_path,
            hook.handler_content_sha256,
        )
        for hook in rendered.resolved_hooks
    ) == (
        (
            "pre-flight",
            "SessionStart",
            None,
            PurePosixPath(".memory/hooks/pre-flight.sh"),
            "306c6ca7407560340797866e077e053627ad409277d1b9da58106fce4cf717cb",
        ),
        (
            "error-detector",
            "PostToolUse",
            shell_matcher,
            PurePosixPath(".memory/hooks/error-detector.sh"),
            "306c6ca7407560340797866e077e053627ad409277d1b9da58106fce4cf717cb",
        ),
    )
    assert tuple(
        (handler.relative_path, handler.content) for handler in rendered.handler_files
    ) == (
        (PurePosixPath(".memory/hooks/pre-flight.sh"), b"#!/bin/sh\nexit 0\n"),
        (PurePosixPath(".memory/hooks/error-detector.sh"), b"#!/bin/sh\nexit 0\n"),
    )
    expected_configuration = (
        '{"hooks":{"PostToolUse":[{"hooks":[{"command":"./.memory/hooks/'
        'error-detector.sh","timeout":30,"type":"command"}],"matcher":"'
        + shell_matcher
        + '"}],"SessionStart":[{"hooks":[{"command":"./.memory/hooks/pre-flight.sh",'
        '"timeout":30,"type":"command"}]}]}}\n'
    ).encode()
    assert rendered.configuration == expected_configuration


def test_codex_rejects_unsupported_session_end_without_dropping_the_hook() -> None:
    contribution = AgentHookBundle(
        contribution_id="finalization-hooks",
        owner="memory-mechanism",
        hooks=(
            AgentHook(
                hook_id="session-finalizer",
                event=AgentHookEvent.SESSION_END,
                handler=local_handler(".memory/hooks/finalize.sh"),
            ),
        ),
    )

    claude_rendered = ClaudeCodeAgentSetupRenderer(
        native_hook_contract_version="claude-code-hooks-contract-fixture-v1"
    ).render_hook_bundle(contribution)
    assert claude_rendered.resolved_hooks[0].native_event == "SessionEnd"

    with pytest.raises(
        AgentSetupRenderError,
        match="session-finalizer.*session_end",
    ):
        CodexAgentSetupRenderer(
            native_hook_contract_version="codex-hooks-contract-fixture-v1"
        ).render_hook_bundle(contribution)


@pytest.mark.parametrize(
    "renderer",
    (ClaudeCodeAgentSetupRenderer(), CodexAgentSetupRenderer()),
)
def test_hook_renderer_requires_an_explicit_native_contract_pin(
    renderer: ClaudeCodeAgentSetupRenderer | CodexAgentSetupRenderer,
) -> None:
    contribution = AgentHookBundle(
        contribution_id="session-hooks",
        owner="memory-mechanism",
        hooks=(
            AgentHook(
                hook_id="session-observer",
                event=AgentHookEvent.SESSION_START,
                handler=local_handler(".memory/hooks/session.sh"),
            ),
        ),
    )

    with pytest.raises(AgentSetupRenderError, match="native hook contract version"):
        renderer.render_hook_bundle(contribution)


def test_codex_refuses_to_guess_shell_tool_names_before_contract_pin() -> None:
    contribution = AgentHookBundle(
        contribution_id="shell-hooks",
        owner="memory-mechanism",
        hooks=(
            AgentHook(
                hook_id="shell-observer",
                event=AgentHookEvent.POST_TOOL_USE,
                handler=local_handler(".memory/hooks/shell.sh"),
                tool_category=ToolCategory.SHELL_COMMAND,
            ),
        ),
    )

    with pytest.raises(
        AgentSetupRenderError,
        match="shell-observer.*shell_command",
    ):
        CodexAgentSetupRenderer(
            native_hook_contract_version="codex-hooks-contract-fixture-v1"
        ).render_hook_bundle(contribution)


def test_hook_renderer_rejects_handler_path_that_contains_the_native_config() -> None:
    contribution = AgentHookBundle(
        contribution_id="overlapping-hooks",
        owner="memory-mechanism",
        hooks=(
            AgentHook(
                hook_id="overlap",
                event=AgentHookEvent.SESSION_START,
                handler=local_handler(".claude"),
            ),
        ),
    )

    with pytest.raises(AgentSetupRenderError, match="paths must not overlap"):
        ClaudeCodeAgentSetupRenderer(
            native_hook_contract_version="claude-code-hooks-contract-fixture-v1"
        ).render_hook_bundle(contribution)
