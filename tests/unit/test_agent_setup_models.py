from __future__ import annotations

from pathlib import PurePosixPath

import pytest

from agent_memory_lab.models.agent import AgentCapability
from agent_memory_lab.models.agent_setup import (
    AgentHook,
    AgentHookBundle,
    AgentHookEvent,
    AgentInstructions,
    HookHandlerExecutionPolicy,
    LocalHookHandler,
    RenderedAgentHookBundle,
    ResolvedAgentHook,
    SkillBundle,
    ToolBundle,
    ToolCategory,
)
from agent_memory_lab.models.hook_dispatch import (
    HOOK_DISPATCH_RELAY_ENTRYPOINT,
    HookEffectPolicy,
    resolve_hook_dispatch_policy,
)
from agent_memory_lab.models.memory import (
    DeterministicFile,
    MemoryAuditPolicy,
    MemoryIntegrationPoint,
    MemorySetupContext,
    MemorySetupPlan,
    MemoryStateView,
)


def local_handler(relative_path: str) -> LocalHookHandler:
    return LocalHookHandler(
        relative_path=PurePosixPath(relative_path),
        content=b"#!/bin/sh\nexit 0\n",
        timeout_seconds=30,
        effect_policy=HookEffectPolicy.CONTEXT_ONLY_READ_ONLY,
    )


@pytest.mark.parametrize(
    "capabilities",
    (
        set(),
        frozenset({"instructions"}),
    ),
)
def test_memory_setup_context_requires_typed_frozen_capabilities(
    capabilities: object,
) -> None:
    with pytest.raises(ValueError, match="agent_capabilities"):
        MemorySetupContext(
            benchmark_run_id="run-1",
            scenario_id="scenario-1",
            coding_task_id="task-1",
            task_position=1,
            public_task_specification="Fix the task",
            agent_capabilities=capabilities,  # type: ignore[arg-type]
            memory_state_view=MemoryStateView(()),
        )


def test_instruction_content_cannot_forge_managed_block_markers() -> None:
    with pytest.raises(ValueError, match="managed block marker"):
        AgentInstructions(
            contribution_id="instructions",
            owner="mechanism",
            managed_block_id="memory-v1",
            content=("Safe text.\n" "<!-- agent-memory-lab:memory-v1:end -->\n" "Unmanaged text."),
        )


def test_agent_setup_contributions_are_typed_for_memory_setup_plans() -> None:
    instructions = AgentInstructions(
        contribution_id="instructions",
        owner="mechanism",
        managed_block_id="memory-v1",
        content="Review memory.",
    )
    hooks = AgentHookBundle(
        contribution_id="hooks",
        owner="mechanism",
        hooks=(
            AgentHook(
                hook_id="errors",
                event=AgentHookEvent.POST_TOOL_USE,
                handler=local_handler(".memory/hooks/errors.sh"),
                tool_category=ToolCategory.SHELL_COMMAND,
            ),
        ),
    )

    plan = MemorySetupPlan(
        mechanism_id="mechanism",
        coding_task_id="coding-task",
        contributions=(instructions, hooks),
        state_scopes=(),
        required_agent_capabilities=frozenset(
            {AgentCapability.INSTRUCTIONS, AgentCapability.HOOKS}
        ),
        audit_policy=MemoryAuditPolicy.DECLARED_STATE_ONLY,
    )

    assert instructions.integration_point is MemoryIntegrationPoint.AGENT_INSTRUCTIONS
    assert hooks.integration_point is MemoryIntegrationPoint.AGENT_NATIVE_HOOKS
    assert plan.contributions == (instructions, hooks)


@pytest.mark.parametrize(
    ("contribution", "required_capability"),
    (
        (
            AgentInstructions(
                contribution_id="instructions",
                owner="mechanism",
                managed_block_id="memory-v1",
                content="Review memory.",
            ),
            AgentCapability.INSTRUCTIONS,
        ),
        (
            AgentHookBundle(
                contribution_id="hooks",
                owner="mechanism",
                hooks=(
                    AgentHook(
                        hook_id="errors",
                        event=AgentHookEvent.POST_TOOL_USE,
                        handler=local_handler(".memory/hooks/errors.sh"),
                        tool_category=ToolCategory.SHELL_COMMAND,
                    ),
                ),
            ),
            AgentCapability.HOOKS,
        ),
    ),
)
def test_memory_setup_plan_requires_the_capability_used_by_agent_setup_contributions(
    contribution: AgentInstructions | AgentHookBundle,
    required_capability: AgentCapability,
) -> None:
    with pytest.raises(ValueError, match=required_capability.value):
        MemorySetupPlan(
            mechanism_id="mechanism",
            coding_task_id="coding-task",
            contributions=(contribution,),
            state_scopes=(),
            required_agent_capabilities=frozenset(),
            audit_policy=MemoryAuditPolicy.DECLARED_STATE_ONLY,
        )


def test_memory_setup_plan_allows_only_one_instruction_contribution_in_v1() -> None:
    contributions = tuple(
        AgentInstructions(
            contribution_id=contribution_id,
            owner="mechanism",
            managed_block_id="shared-block",
            content=content,
        )
        for contribution_id, content in (("first", "First."), ("second", "Second."))
    )

    with pytest.raises(ValueError, match="at most one agent instructions contribution"):
        MemorySetupPlan(
            mechanism_id="mechanism",
            coding_task_id="coding-task",
            contributions=contributions,
            state_scopes=(),
            required_agent_capabilities=frozenset({AgentCapability.INSTRUCTIONS}),
            audit_policy=MemoryAuditPolicy.DECLARED_STATE_ONLY,
        )


def test_memory_setup_plan_allows_only_one_native_hook_bundle_in_v1() -> None:
    contributions = tuple(
        AgentHookBundle(
            contribution_id=f"hooks-{hook_id}",
            owner="mechanism",
            hooks=(
                AgentHook(
                    hook_id=hook_id,
                    event=AgentHookEvent.SESSION_START,
                    handler=local_handler(f".memory/hooks/{hook_id}.sh"),
                ),
            ),
        )
        for hook_id in ("first", "second")
    )

    with pytest.raises(ValueError, match="at most one agent-native hook contribution"):
        MemorySetupPlan(
            mechanism_id="mechanism",
            coding_task_id="coding-task",
            contributions=contributions,
            state_scopes=(),
            required_agent_capabilities=frozenset({AgentCapability.HOOKS}),
            audit_policy=MemoryAuditPolicy.DECLARED_STATE_ONLY,
        )


def test_tool_matchers_are_valid_only_for_tool_use_events() -> None:
    with pytest.raises(ValueError, match="only for tool-use"):
        AgentHook(
            hook_id="invalid-matcher",
            event=AgentHookEvent.SESSION_START,
            handler=local_handler(".memory/hooks/start.sh"),
            tool_category=ToolCategory.SHELL_COMMAND,
        )


def test_hook_bundle_rejects_duplicate_hook_identities() -> None:
    hook = AgentHook(
        hook_id="duplicate",
        event=AgentHookEvent.STOP,
        handler=local_handler(".memory/hooks/stop.sh"),
    )

    with pytest.raises(ValueError, match="hook ids must be unique"):
        AgentHookBundle(
            contribution_id="hooks",
            owner="mechanism",
            hooks=(hook, hook),
        )


def test_local_hook_handler_requires_immutable_owned_content() -> None:
    with pytest.raises(ValueError, match="content must be non-empty immutable bytes"):
        LocalHookHandler(
            relative_path=PurePosixPath(".memory/hooks/start.sh"),
            content="#!/bin/sh\nexit 0\n",  # type: ignore[arg-type]
            timeout_seconds=30,
            effect_policy=HookEffectPolicy.CONTEXT_ONLY_READ_ONLY,
        )


def test_local_hook_handler_has_a_non_overridable_local_only_policy() -> None:
    handler = local_handler(".memory/hooks/start.sh")

    assert handler.execution_policy is HookHandlerExecutionPolicy.LOCAL_ONLY


def test_hook_bundle_rejects_one_path_with_different_handler_content() -> None:
    first = local_handler(".memory/hooks/shared.sh")
    second = LocalHookHandler(
        relative_path=first.relative_path,
        content=b"#!/bin/sh\nexit 1\n",
        timeout_seconds=30,
        effect_policy=HookEffectPolicy.CONTEXT_ONLY_READ_ONLY,
    )

    with pytest.raises(ValueError, match="different local content"):
        AgentHookBundle(
            contribution_id="hooks",
            owner="mechanism",
            hooks=(
                AgentHook("first", AgentHookEvent.SESSION_START, first),
                AgentHook("second", AgentHookEvent.STOP, second),
            ),
        )


def test_hook_bundle_rejects_distinct_handler_paths_with_an_ancestor_overlap() -> None:
    with pytest.raises(ValueError, match="distinct local hook handler paths must not overlap"):
        AgentHookBundle(
            contribution_id="hooks",
            owner="mechanism",
            hooks=(
                AgentHook(
                    "ancestor",
                    AgentHookEvent.SESSION_START,
                    local_handler(".memory/hooks"),
                ),
                AgentHook(
                    "descendant",
                    AgentHookEvent.STOP,
                    local_handler(".memory/hooks/stop.sh"),
                ),
            ),
        )


def test_skill_bundle_rejects_file_and_parent_collisions() -> None:
    with pytest.raises(ValueError, match="parent of another file"):
        SkillBundle(
            contribution_id="skills",
            owner="mechanism",
            files=(
                DeterministicFile(PurePosixPath("skill/SKILL.md"), b"# Skill\n"),
                DeterministicFile(PurePosixPath("skill/SKILL.md/nested"), b"invalid\n"),
            ),
        )


def test_tool_bundle_rejects_host_path_tokens() -> None:
    with pytest.raises(ValueError, match="safe stable command tokens"):
        ToolBundle(
            contribution_id="tools",
            owner="mechanism",
            executable="tool",
            version="1.0.0",
            source_revision="a" * 40,
            allowed_subcommands=(("run", "/host/credentials"),),
        )


def test_rendered_hook_hash_must_match_the_owned_handler_bytes() -> None:
    handler_path = PurePosixPath(".memory/hooks/start.sh")

    with pytest.raises(ValueError, match="hash must match"):
        RenderedAgentHookBundle(
            contribution_id="hooks",
            owner="mechanism",
            provider_id="synthetic-agent",
            native_hook_contract_version="synthetic-hooks-v1",
            config_path=PurePosixPath(".synthetic/hooks.json"),
            configuration=b"{}\n",
            resolved_hooks=(
                ResolvedAgentHook(
                    hook_id="start",
                    native_event="SessionStart",
                    native_matcher=None,
                    handler_path=handler_path,
                    handler_content_sha256="0" * 64,
                    handler_execution_policy=HookHandlerExecutionPolicy.LOCAL_ONLY,
                    timeout_seconds=30,
                    dispatch_policy=resolve_hook_dispatch_policy(
                        provider_id="synthetic-agent",
                        native_hook_contract_version="synthetic-hooks-v1",
                        effect_policy=HookEffectPolicy.CONTEXT_ONLY_READ_ONLY,
                        provider_native_event_id_available=True,
                    ),
                    relay_command=(str(HOOK_DISPATCH_RELAY_ENTRYPOINT), "--hook-id", "start"),
                ),
            ),
            handler_files=(DeterministicFile(handler_path, b"#!/bin/sh\nexit 0\n"),),
            relay_entrypoint=HOOK_DISPATCH_RELAY_ENTRYPOINT,
        )
