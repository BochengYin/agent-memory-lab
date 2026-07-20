from __future__ import annotations

from pathlib import PurePosixPath

import pytest

from agent_memory_lab.implementations.agents.claude_code.agent import ClaudeCodeAgent
from agent_memory_lab.implementations.agents.claude_code.renderer import (
    ClaudeCodeAgentSetupRenderer,
)
from agent_memory_lab.implementations.agents.codex.agent import CodexCodingAgent
from agent_memory_lab.implementations.agents.codex.renderer import CodexAgentSetupRenderer
from agent_memory_lab.interfaces.agent_setup_renderer import AgentSetupRenderError
from agent_memory_lab.models.agent import AgentCapability
from agent_memory_lab.models.agent_setup import (
    AgentHook,
    AgentHookBundle,
    AgentHookEvent,
    AgentInstructions,
    LocalHookHandler,
    SkillBundle,
    ToolCategory,
)
from agent_memory_lab.models.hook_dispatch import (
    HookCadenceEffectEvidence,
    HookDispatchDeduplicationPolicy,
    HookEffectPolicy,
    HookEventIdentitySource,
)
from agent_memory_lab.models.memory import DeterministicFile


def local_handler(
    relative_path: str,
    *,
    content: bytes = b"#!/bin/sh\nexit 0\n",
    effect_policy: HookEffectPolicy = HookEffectPolicy.CONTEXT_ONLY_READ_ONLY,
) -> LocalHookHandler:
    return LocalHookHandler(
        relative_path=PurePosixPath(relative_path),
        content=content,
        timeout_seconds=30,
        effect_policy=effect_policy,
    )


def test_production_agents_expose_their_setup_renderer_and_admitted_capabilities() -> None:
    claude = ClaudeCodeAgent()
    codex = CodexCodingAgent()

    assert isinstance(claude.setup_renderer, ClaudeCodeAgentSetupRenderer)
    assert claude.capabilities == frozenset(
        {
            AgentCapability.INSTRUCTIONS,
            AgentCapability.SKILLS,
            AgentCapability.HOOKS,
            AgentCapability.DURABLE_STATE,
        }
    )
    assert isinstance(codex.setup_renderer, CodexAgentSetupRenderer)
    assert codex.capabilities == frozenset(
        {
            AgentCapability.INSTRUCTIONS,
            AgentCapability.SKILLS,
            AgentCapability.DURABLE_STATE,
        }
    )
    assert AgentCapability.TOOLS in ClaudeCodeAgent(externally_sandboxed=True).capabilities
    assert AgentCapability.TOOLS in CodexCodingAgent(externally_sandboxed=True).capabilities
    assert AgentCapability.HOOKS not in CodexCodingAgent(externally_sandboxed=True).capabilities


@pytest.mark.parametrize(
    ("renderer_type", "provider_id", "contract_version"),
    (
        (
            ClaudeCodeAgentSetupRenderer,
            "claude-code",
            "claude-code-2.1.185-hooks",
        ),
        (CodexAgentSetupRenderer, "codex", "codex-cli-0.144.1-hooks"),
    ),
)
def test_pinned_cadence_effect_evidence_makes_read_only_hooks_formally_admissible(
    renderer_type: type[ClaudeCodeAgentSetupRenderer] | type[CodexAgentSetupRenderer],
    provider_id: str,
    contract_version: str,
) -> None:
    evidence = HookCadenceEffectEvidence(
        evidence_id=f"{provider_id}-hook-cadence-effect",
        provider_id=provider_id,
        native_hook_contract_version=contract_version,
        content_sha256="a" * 64,
    )
    renderer = renderer_type(cadence_effect_evidence=evidence)
    contribution = AgentHookBundle(
        contribution_id="learning-hooks",
        owner="memory-mechanism",
        hooks=(
            AgentHook(
                hook_id="pre-flight",
                event=AgentHookEvent.SESSION_START,
                handler=local_handler(".memory/hooks/pre-flight.sh"),
            ),
        ),
    )

    rendered = renderer.render_hook_bundle(contribution)

    assert rendered.resolved_hooks[0].dispatch_policy.cadence_effect_evidence == evidence
    assert rendered.resolved_hooks[0].dispatch_policy.formal_admission_ready is True
    if provider_id == "codex":
        assert (
            AgentCapability.HOOKS
            in CodexCodingAgent(hook_cadence_effect_evidence=evidence).capabilities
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

    first = renderer.render_instructions(AgentInstructions("a:b", "mechanism", "c", "First."))
    second = renderer.render_instructions(AgentInstructions("a", "mechanism", "b:c", "Second."))

    assert first.content != second.content
    assert b"agent-memory-lab:a%3Ab:c" in first.content
    assert b"agent-memory-lab:a:b%3Ac" in second.content


@pytest.mark.parametrize(
    ("renderer", "provider_id", "skill_root"),
    (
        (
            ClaudeCodeAgentSetupRenderer(),
            "claude-code",
            PurePosixPath(".claude/skills"),
        ),
        (
            CodexAgentSetupRenderer(),
            "codex",
            PurePosixPath(".agents/skills"),
        ),
    ),
)
def test_skill_bundle_resolves_below_the_selected_agent_skill_root(
    renderer: ClaudeCodeAgentSetupRenderer | CodexAgentSetupRenderer,
    provider_id: str,
    skill_root: PurePosixPath,
) -> None:
    contribution = SkillBundle(
        contribution_id="memory-skills",
        owner="memory-mechanism",
        files=(
            DeterministicFile(
                PurePosixPath("remember/SKILL.md"),
                b"# Remember\n",
            ),
            DeterministicFile(
                PurePosixPath("remember/references/policy.md"),
                b"Only use declared state.\n",
            ),
        ),
    )

    rendered = renderer.render_skill_bundle(contribution)

    assert rendered.contribution_id == contribution.contribution_id
    assert rendered.owner == contribution.owner
    assert rendered.provider_id == provider_id
    assert rendered.files == (
        DeterministicFile(skill_root / "remember/SKILL.md", b"# Remember\n"),
        DeterministicFile(
            skill_root / "remember/references/policy.md",
            b"Only use declared state.\n",
        ),
    )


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
            ClaudeCodeAgentSetupRenderer(),
            PurePosixPath(".claude/settings.json"),
            "Bash",
            (),
            "claude-code",
            "claude-code-2.1.185-hooks",
        ),
        (
            CodexAgentSetupRenderer(),
            PurePosixPath(".codex/hooks.json"),
            "Bash",
            ("features.hooks",),
            "codex",
            "codex-cli-0.144.1-hooks",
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
    assert str(rendered.relay_entrypoint) == ("/opt/agent-memory-lab/bin/hook-dispatch-relay")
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
        (
            hook.dispatch_policy.effect_policy,
            hook.dispatch_policy.identity_source,
            hook.dispatch_policy.deduplication_policy,
            hook.dispatch_policy.provider_exactly_once_claimed,
            hook.dispatch_policy.formal_admission_ready,
        )
        for hook in rendered.resolved_hooks
    ) == (
        (
            HookEffectPolicy.CONTEXT_ONLY_READ_ONLY,
            HookEventIdentitySource.HARNESS_DISPATCH_ID,
            HookDispatchDeduplicationPolicy.SAME_DISPATCH_ID_TRANSPORT_RETRY_ONLY,
            False,
            False,
        ),
        (
            HookEffectPolicy.CONTEXT_ONLY_READ_ONLY,
            HookEventIdentitySource.HARNESS_DISPATCH_ID,
            HookDispatchDeduplicationPolicy.SAME_DISPATCH_ID_TRANSPORT_RETRY_ONLY,
            False,
            False,
        ),
    )
    assert tuple(hook.relay_command for hook in rendered.resolved_hooks) == (
        (
            "/opt/agent-memory-lab/bin/hook-dispatch-relay",
            "--provider-id",
            provider_id,
            "--contribution-id",
            "learning-hooks",
            "--hook-id",
            "pre-flight",
        ),
        (
            "/opt/agent-memory-lab/bin/hook-dispatch-relay",
            "--provider-id",
            provider_id,
            "--contribution-id",
            "learning-hooks",
            "--hook-id",
            "error-detector",
        ),
    )
    assert tuple(
        (handler.relative_path, handler.content) for handler in rendered.handler_files
    ) == (
        (PurePosixPath(".memory/hooks/pre-flight.sh"), b"#!/bin/sh\nexit 0\n"),
        (PurePosixPath(".memory/hooks/error-detector.sh"), b"#!/bin/sh\nexit 0\n"),
    )
    relay_prefix = (
        "/opt/agent-memory-lab/bin/hook-dispatch-relay --provider-id "
        f"{provider_id} --contribution-id learning-hooks --hook-id "
    )
    expected_configuration = (
        '{"hooks":{"PostToolUse":[{"hooks":[{"command":"'
        + relay_prefix
        + 'error-detector","timeout":30,"type":"command"}],"matcher":"'
        + shell_matcher
        + '"}],"SessionStart":[{"hooks":[{"command":"'
        + relay_prefix
        + 'pre-flight","timeout":30,"type":"command"}]}]}}\n'
    ).encode()
    assert rendered.configuration == expected_configuration


@pytest.mark.parametrize(
    "renderer",
    (ClaudeCodeAgentSetupRenderer(), CodexAgentSetupRenderer()),
)
def test_hook_renderer_fails_closed_for_a_mutating_hook_without_native_event_id(
    renderer: ClaudeCodeAgentSetupRenderer | CodexAgentSetupRenderer,
) -> None:
    contribution = AgentHookBundle(
        contribution_id="mutating-hooks",
        owner="future-mechanism",
        hooks=(
            AgentHook(
                hook_id="mutate-memory",
                event=AgentHookEvent.STOP,
                handler=local_handler(
                    ".memory/hooks/mutate.sh",
                    effect_policy=HookEffectPolicy.MEMORY_STATE_MUTATING,
                ),
            ),
        ),
    )

    with pytest.raises(AgentSetupRenderError, match="native event id"):
        renderer.render_hook_bundle(contribution)


@pytest.mark.parametrize(
    "renderer",
    (ClaudeCodeAgentSetupRenderer(), CodexAgentSetupRenderer()),
)
def test_rendered_hook_bundle_carries_an_exact_hash_for_every_owned_handler(
    renderer: ClaudeCodeAgentSetupRenderer | CodexAgentSetupRenderer,
) -> None:
    contribution = AgentHookBundle(
        contribution_id="hash-evidence-hooks",
        owner="memory-mechanism",
        hooks=(
            AgentHook(
                hook_id="pre-flight",
                event=AgentHookEvent.SESSION_START,
                handler=local_handler(
                    ".memory/hooks/pre-flight.sh",
                    content=b"#!/bin/sh\nprintf pre-flight\n",
                ),
            ),
            AgentHook(
                hook_id="error-detector",
                event=AgentHookEvent.POST_TOOL_USE,
                handler=local_handler(
                    ".memory/hooks/error-detector.sh",
                    content=b"#!/bin/sh\nprintf error-detector\n",
                ),
                tool_category=ToolCategory.SHELL_COMMAND,
            ),
        ),
    )

    rendered = renderer.render_hook_bundle(contribution)

    assert tuple(
        (hook.hook_id, hook.handler_content_sha256) for hook in rendered.resolved_hooks
    ) == (
        (
            "pre-flight",
            "5a94cdb9f216f145de8641d721306a28ad5e1c2e954fd05e7c50f0d9ceb335d7",
        ),
        (
            "error-detector",
            "6d8059a10e02c0f2903da6a43555c00484006bcac7be9728d3b708c36d97e42a",
        ),
    )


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

    claude_rendered = ClaudeCodeAgentSetupRenderer().render_hook_bundle(contribution)
    assert claude_rendered.resolved_hooks[0].native_event == "SessionEnd"

    with pytest.raises(
        AgentSetupRenderError,
        match="session-finalizer.*session_end",
    ):
        CodexAgentSetupRenderer().render_hook_bundle(contribution)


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
        ClaudeCodeAgentSetupRenderer().render_hook_bundle(contribution)
