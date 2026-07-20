from __future__ import annotations

import hashlib
import json
from importlib import resources
from pathlib import PurePosixPath

from agent_memory_lab.implementations.memory_mechanisms.self_improvement_loop import (
    SELF_IMPROVEMENT_COMMIT,
    SELF_IMPROVEMENT_FINAL_BUNDLE_SHA256,
    SELF_IMPROVEMENT_TRANSFORM_ID,
    SELF_IMPROVEMENT_TRANSFORM_SHA256,
    SelfImprovementLoopMemory,
)
from agent_memory_lab.models.agent import AgentCapability
from agent_memory_lab.models.agent_setup import (
    AgentHookBundle,
    AgentHookEvent,
    AgentInstructions,
    HookHandlerExecutionPolicy,
    SkillBundle,
    ToolCategory,
)
from agent_memory_lab.models.hook_dispatch import HookEffectPolicy
from agent_memory_lab.models.memory import (
    DeterministicFile,
    MemoryAuditPolicy,
    MemoryMountTarget,
    MemorySetupContext,
    MemoryStateMount,
    MemoryStateScopeView,
    MemoryStateView,
)

PINNED_ASSET_PACKAGE = (
    "agent_memory_lab.implementations.memory_mechanisms.pinned_assets."
    "pskoett_self_improvement_20e64cec"
)
EXPECTED_FINAL_BUNDLE_SHA256 = "d17a2f71b0f38d69b34ddb6c2a67bf339cd465d19cd6e4ff28edd4c0c91d1244"
EXPECTED_TRANSFORM_SHA256 = "ff49651f630885407b03b8a7ccdecd71ff833d08dd89f7e4e15a8702087a0de0"


def setup_context(
    *,
    coding_task_id: str = "task-1",
    with_prior_state: bool = False,
) -> MemorySetupContext:
    state_view = (
        MemoryStateView(
            scopes=(
                MemoryStateScopeView(
                    scope_id="self-improvement-learnings-state",
                    content_sha256="a" * 64,
                ),
            )
        )
        if with_prior_state
        else MemoryStateView(scopes=())
    )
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
                AgentCapability.HOOKS,
                AgentCapability.DURABLE_STATE,
            }
        ),
        memory_state_view=state_view,
    )


def test_self_improvement_loop_builds_the_canonical_full_hooks_profile() -> None:
    plan = SelfImprovementLoopMemory().build_coding_task_setup(setup_context())

    assert SELF_IMPROVEMENT_COMMIT == "20e64cec1529d9c371fdcc20c751b7ef10b68af7"
    assert plan.mechanism_id == "pskoett_self_improvement_loop@20e64cec-full-hooks-v1"
    assert plan.coding_task_id == "task-1"
    assert plan.audit_policy is MemoryAuditPolicy.DECLARED_STATE_ONLY
    assert plan.required_agent_capabilities == frozenset(
        {
            AgentCapability.INSTRUCTIONS,
            AgentCapability.SKILLS,
            AgentCapability.HOOKS,
            AgentCapability.DURABLE_STATE,
        }
    )

    mount = next(
        contribution
        for contribution in plan.contributions
        if isinstance(contribution, MemoryStateMount)
    )
    assert mount.mount_target is MemoryMountTarget.WORKSPACE
    assert mount.mount_path == PurePosixPath(".learnings")
    assert mount.state_scope_id == "self-improvement-learnings-state"
    assert mount.initializer is not None
    assert tuple(file.relative_path for file in mount.initializer.files) == (
        PurePosixPath("ERRORS.md"),
        PurePosixPath("FEATURE_REQUESTS.md"),
        PurePosixPath("LEARNINGS.md"),
        PurePosixPath("PROMOTED.md"),
    )

    assert len(plan.state_scopes) == 1
    scope = plan.state_scopes[0]
    assert scope.scope_id == mount.state_scope_id
    assert scope.relative_path == PurePosixPath("self-improvement/learnings")
    assert scope.writable
    assert scope.path_policy is not None
    assert scope.path_policy.writable_files == tuple(
        file.relative_path for file in mount.initializer.files
    )
    assert scope.path_policy.writable_directories == ()
    assert scope.path_policy.package_managed_readonly_paths == ()


def test_transformed_skill_bundle_matches_the_frozen_golden_contract() -> None:
    plan = SelfImprovementLoopMemory().build_coding_task_setup(setup_context())
    bundle = next(
        contribution for contribution in plan.contributions if isinstance(contribution, SkillBundle)
    )

    assert tuple(file.relative_path for file in bundle.files) == (
        PurePosixPath("pre-flight-check/SKILL.md"),
        PurePosixPath("pre-flight-check/scripts/pre-flight.sh"),
        PurePosixPath("self-improvement/SKILL.md"),
        PurePosixPath("self-improvement/assets/ERRORS.md"),
        PurePosixPath("self-improvement/assets/FEATURE_REQUESTS.md"),
        PurePosixPath("self-improvement/assets/LEARNINGS.md"),
        PurePosixPath("self-improvement/hooks/openclaw/HOOK.md"),
        PurePosixPath("self-improvement/hooks/openclaw/handler.ts"),
        PurePosixPath("self-improvement/references/examples.md"),
        PurePosixPath("self-improvement/references/hooks-setup.md"),
        PurePosixPath("self-improvement/references/openclaw-integration.md"),
        PurePosixPath("self-improvement/scripts/activator.sh"),
        PurePosixPath("self-improvement/scripts/error-detector.sh"),
    )
    assert _file_set_sha256(bundle.files) == EXPECTED_FINAL_BUNDLE_SHA256
    assert SELF_IMPROVEMENT_FINAL_BUNDLE_SHA256 == EXPECTED_FINAL_BUNDLE_SHA256
    assert SELF_IMPROVEMENT_TRANSFORM_ID == "agent-memory-lab-full-hooks-v1"
    assert SELF_IMPROVEMENT_TRANSFORM_SHA256 == EXPECTED_TRANSFORM_SHA256

    combined = b"\n".join(file.content for file in bundle.files).decode("utf-8")
    for forbidden in (
        "CLAUDE.md",
        "AGENTS.md",
        "SOUL.md",
        "TOOLS.md",
        ".github/copilot-instructions.md",
        "copilot-instructions.md",
        "extract-skill.sh",
        "SKILL-TEMPLATE.md",
        "Automatic Skill Extraction",
        "skill extraction",
        "promoted_to_skill",
        "Skill-Path",
        "extractable knowledge",
        "Promote high-value learnings to skills",
        "gh skill install",
        "npx skills add",
        "clawd skill install",
        "Create a skill from this solution",
        "Create skill following agentskills.io spec",
        "Publishing Skills",
        "~/clawd/.learnings/PROMOTED.md",
    ):
        assert forbidden.casefold() not in combined.casefold()
    assert "All durable promotion writes MUST target `.learnings/PROMOTED.md`." in combined
    assert "Creating or extracting new skill files is disabled in this profile." in combined
    assert "PROMOTED.md" not in combined.replace(".learnings/PROMOTED.md", "")


def test_hooks_are_local_only_and_use_the_exact_pinned_transformed_scripts() -> None:
    plan = SelfImprovementLoopMemory().build_coding_task_setup(setup_context())
    bundle = next(
        contribution for contribution in plan.contributions if isinstance(contribution, SkillBundle)
    )
    files = {file.relative_path: file.content for file in bundle.files}
    hooks = next(
        contribution
        for contribution in plan.contributions
        if isinstance(contribution, AgentHookBundle)
    ).hooks

    assert tuple((hook.hook_id, hook.event, hook.tool_category) for hook in hooks) == (
        ("self-improvement-pre-flight", AgentHookEvent.SESSION_START, None),
        ("self-improvement-activator", AgentHookEvent.USER_PROMPT_SUBMIT, None),
        (
            "self-improvement-error-detector",
            AgentHookEvent.POST_TOOL_USE,
            ToolCategory.SHELL_COMMAND,
        ),
    )
    assert tuple(hook.handler.relative_path for hook in hooks) == (
        PurePosixPath("self-improvement-loop-hooks/pre-flight.sh"),
        PurePosixPath("self-improvement-loop-hooks/activator.sh"),
        PurePosixPath("self-improvement-loop-hooks/error-detector.sh"),
    )
    assert tuple(hook.handler.content for hook in hooks) == (
        files[PurePosixPath("pre-flight-check/scripts/pre-flight.sh")],
        files[PurePosixPath("self-improvement/scripts/activator.sh")],
        files[PurePosixPath("self-improvement/scripts/error-detector.sh")],
    )
    assert all(
        hook.handler.execution_policy is HookHandlerExecutionPolicy.LOCAL_ONLY for hook in hooks
    )
    assert all(
        hook.handler.effect_policy is HookEffectPolicy.CONTEXT_ONLY_READ_ONLY for hook in hooks
    )
    assert tuple(hook.handler.timeout_seconds for hook in hooks) == (5, 5, 5)


def test_instructions_use_agent_side_retrieval_when_state_view_is_hash_only() -> None:
    mechanism = SelfImprovementLoopMemory()
    empty = mechanism.build_coding_task_setup(setup_context())
    prior = mechanism.build_coding_task_setup(setup_context(with_prior_state=True))
    empty_instructions = next(
        contribution
        for contribution in empty.contributions
        if isinstance(contribution, AgentInstructions)
    )
    prior_instructions = next(
        contribution
        for contribution in prior.contributions
        if isinstance(contribution, AgentInstructions)
    )

    assert empty_instructions == prior_instructions
    assert empty_instructions.managed_block_id == "self-improvement-loop-workflow"
    assert "read `.learnings/PROMOTED.md`" in empty_instructions.content
    assert "read relevant entries in `.learnings/`" in empty_instructions.content
    assert "/tmp/" not in empty_instructions.content
    assert "a" * 64 not in empty_instructions.content


def test_plan_is_deterministic_across_rebuilds_and_coding_tasks() -> None:
    mechanism = SelfImprovementLoopMemory()

    first = mechanism.build_coding_task_setup(setup_context(coding_task_id="task-1"))
    repeated = mechanism.build_coding_task_setup(setup_context(coding_task_id="task-1"))
    second = mechanism.build_coding_task_setup(setup_context(coding_task_id="task-2"))

    assert first == repeated
    assert first.contributions == second.contributions
    assert first.state_scopes == second.state_scopes
    assert second.coding_task_id == "task-2"


def test_manifest_records_exact_upstream_trees_files_hooks_and_transform() -> None:
    package = resources.files(PINNED_ASSET_PACKAGE)
    manifest = json.loads(package.joinpath("manifest.json").read_text())

    assert manifest["repository"] == "pskoett/pskoett-ai-skills"
    assert manifest["commit"] == SELF_IMPROVEMENT_COMMIT
    assert manifest["upstream_trees"] == {
        "skills/pre-flight-check": "a80878805cc02454675e062fb711d5f5c3db1815",
        "skills/self-improvement": "2e3f284e630e296b3b566a0f1803cf6c5fe4e5f3",
    }
    assert len(manifest["upstream_files"]) == 15
    assert all(len(digest) == 64 for digest in manifest["upstream_files"].values())
    assert hashlib.sha256(package.joinpath("LICENSE").read_bytes()).hexdigest() == (
        manifest["license_sha256"]
    )
    assert manifest["enabled_hooks"] == [
        {
            "event": "SessionStart",
            "matcher": None,
            "source": "skills/pre-flight-check/scripts/pre-flight.sh",
        },
        {
            "event": "UserPromptSubmit",
            "matcher": None,
            "source": "skills/self-improvement/scripts/activator.sh",
        },
        {
            "event": "PostToolUse",
            "matcher": "SHELL_COMMAND",
            "source": "skills/self-improvement/scripts/error-detector.sh",
        },
    ]
    assert manifest["adapter_transform"] == {
        "id": SELF_IMPROVEMENT_TRANSFORM_ID,
        "sha256": SELF_IMPROVEMENT_TRANSFORM_SHA256,
        "final_bundle_sha256": SELF_IMPROVEMENT_FINAL_BUNDLE_SHA256,
        "promotion_target": ".learnings/PROMOTED.md",
        "skill_extraction_enabled": False,
    }


def _file_set_sha256(files: tuple[DeterministicFile, ...]) -> str:
    digest = hashlib.sha256()
    for file in files:
        digest.update(str(file.relative_path).encode("utf-8"))
        digest.update(b"\0")
        digest.update(file.content)
        digest.update(b"\0")
    return digest.hexdigest()
