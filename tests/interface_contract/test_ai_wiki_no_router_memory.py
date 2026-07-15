from pathlib import PurePosixPath

import pytest

from agent_memory_lab.implementations.memory_mechanisms import ai_wiki_no_router as ai_wiki_module
from agent_memory_lab.implementations.memory_mechanisms.ai_wiki_no_router import (
    AI_WIKI_COMMIT,
    AIWikiNoRouterMemory,
    AIWikiPinnedAssetError,
)
from agent_memory_lab.models.agent import AgentCapability
from agent_memory_lab.models.agent_setup import (
    AgentHookBundle,
    AgentInstructions,
    SkillBundle,
    ToolBundle,
)
from agent_memory_lab.models.memory import (
    MemoryAuditPolicy,
    MemoryMountTarget,
    MemorySetupContext,
    MemoryStateMount,
    MemoryStateView,
    WorkspaceOverlay,
)


def setup_context(*, coding_task_id: str = "task-1") -> MemorySetupContext:
    return MemorySetupContext(
        benchmark_run_id="run-1",
        scenario_id="scenario-1",
        coding_task_id=coding_task_id,
        task_position=1,
        public_task_specification="Implement the public task.",
        agent_capabilities=frozenset(
            {
                AgentCapability.INSTRUCTIONS,
                AgentCapability.SKILLS,
                AgentCapability.TOOLS,
                AgentCapability.DURABLE_STATE,
            }
        ),
        memory_state_view=MemoryStateView(scopes=()),
    )


def test_ai_wiki_no_router_builds_the_frozen_pinned_profile() -> None:
    mechanism = AIWikiNoRouterMemory()

    plan = mechanism.build_coding_task_setup(setup_context())

    assert AI_WIKI_COMMIT == "b6607b01140b095481a0aeaf733ae8553fea94e9"
    assert plan.mechanism_id == "ai_wiki_no_router@b6607b0-default-v1"
    assert plan.coding_task_id == "task-1"
    assert plan.audit_policy is MemoryAuditPolicy.DECLARED_STATE_ONLY
    assert plan.required_agent_capabilities == frozenset(
        {
            AgentCapability.INSTRUCTIONS,
            AgentCapability.SKILLS,
            AgentCapability.TOOLS,
            AgentCapability.DURABLE_STATE,
        }
    )

    mounts = tuple(
        contribution
        for contribution in plan.contributions
        if isinstance(contribution, MemoryStateMount)
    )
    assert tuple(
        (mount.mount_target, mount.mount_path, mount.state_scope_id) for mount in mounts
    ) == (
        (
            MemoryMountTarget.WORKSPACE,
            PurePosixPath("ai-wiki"),
            "ai-wiki-repository-state",
        ),
        (
            MemoryMountTarget.AGENT_HOME,
            PurePosixPath("ai-wiki/system"),
            "ai-wiki-system-state",
        ),
    )
    assert all(mount.initializer is not None for mount in mounts)
    assert len(mounts[0].initializer.files) == 20
    assert len(mounts[1].initializer.files) == 3

    scopes = {scope.scope_id: scope for scope in plan.state_scopes}
    assert scopes["ai-wiki-repository-state"].path_policy is not None
    assert scopes["ai-wiki-repository-state"].path_policy.writable_files == (
        PurePosixPath("constraints.md"),
        PurePosixPath("decisions.md"),
        PurePosixPath("index.md"),
        PurePosixPath("workflows.md"),
    )
    assert scopes["ai-wiki-repository-state"].path_policy.writable_directories == (
        PurePosixPath("conventions"),
        PurePosixPath("features"),
        PurePosixPath("memory"),
        PurePosixPath("metrics"),
        PurePosixPath("people"),
        PurePosixPath("problems"),
        PurePosixPath("review-patterns"),
        PurePosixPath("trails"),
        PurePosixPath("work"),
        PurePosixPath("_toolkit/metrics"),
    )
    assert scopes["ai-wiki-repository-state"].path_policy.package_managed_readonly_paths == (
        PurePosixPath("_toolkit/index.md"),
        PurePosixPath("_toolkit/schema"),
        PurePosixPath("_toolkit/system.md"),
        PurePosixPath("_toolkit/workflows.md"),
    )
    assert scopes["ai-wiki-system-state"].path_policy is not None
    assert scopes["ai-wiki-system-state"].path_policy.writable_paths == (
        PurePosixPath("index.md"),
        PurePosixPath("preferences.md"),
    )
    assert scopes["ai-wiki-system-state"].path_policy.package_managed_readonly_paths == (
        PurePosixPath("_toolkit/system.md"),
    )

    instructions = tuple(
        contribution
        for contribution in plan.contributions
        if isinstance(contribution, AgentInstructions)
    )
    assert len(instructions) == 1
    assert instructions[0].managed_block_id == "ai-wiki-no-router-workflow"
    assert "ai-wiki/_toolkit/system.md" in instructions[0].content

    skills = tuple(
        contribution for contribution in plan.contributions if isinstance(contribution, SkillBundle)
    )
    assert len(skills) == 1
    assert len(skills[0].files) == 25

    tools = tuple(
        contribution for contribution in plan.contributions if isinstance(contribution, ToolBundle)
    )
    assert len(tools) == 1
    assert tools[0].executable == "aiwiki-toolkit"
    assert tools[0].version == "0.1.40"
    assert tools[0].source_revision == AI_WIKI_COMMIT
    assert tools[0].allowed_subcommands == (
        ("record-reuse",),
        ("record-reuse-check",),
    )

    runtime_context = tuple(
        contribution
        for contribution in plan.contributions
        if isinstance(contribution, WorkspaceOverlay)
    )
    assert len(runtime_context) == 1
    assert runtime_context[0].files[0].relative_path == PurePosixPath(".env.aiwiki")
    assert runtime_context[0].files[0].content == (
        b"AIWIKI_TOOLKIT_LOCAL_IDENTITY_VERSION=1\n"
        b"AIWIKI_TOOLKIT_ACTOR_HANDLE=benchmark-agent\n"
        b"AIWIKI_TOOLKIT_IDENTITY_SOURCE=agent-memory-lab\n"
    )
    assert not any(isinstance(contribution, AgentHookBundle) for contribution in plan.contributions)


def test_ai_wiki_no_router_plan_is_deterministic_and_task_local() -> None:
    mechanism = AIWikiNoRouterMemory()

    first = mechanism.build_coding_task_setup(setup_context(coding_task_id="task-1"))
    repeated = mechanism.build_coding_task_setup(setup_context(coding_task_id="task-1"))
    second_task = mechanism.build_coding_task_setup(setup_context(coding_task_id="task-2"))

    assert first == repeated
    assert first.contributions == second_task.contributions
    assert first.state_scopes == second_task.state_scopes
    assert second_task.coding_task_id == "task-2"


def test_ai_wiki_pin_is_verified_before_vendored_python_is_executed(
    tmp_path,
    monkeypatch,
) -> None:
    content_path = tmp_path / "src/ai_wiki_toolkit/content.py"
    content_path.parent.mkdir(parents=True)
    sentinel = tmp_path / "executed"
    content_path.write_text(
        f"from pathlib import Path\nPath({str(sentinel)!r}).write_text('executed')\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(ai_wiki_module.resources, "files", lambda _: tmp_path)

    with pytest.raises(AIWikiPinnedAssetError, match="hash mismatch"):
        AIWikiNoRouterMemory().build_coding_task_setup(setup_context())

    assert not sentinel.exists()
