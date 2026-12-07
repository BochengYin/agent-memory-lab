from __future__ import annotations

import hashlib
import json
import os
import stat
from pathlib import Path, PurePosixPath

import pytest

from agent_memory_lab.implementations.agents.claude_code.renderer import (
    ClaudeCodeAgentSetupRenderer,
)
from agent_memory_lab.implementations.agents.codex.renderer import CodexAgentSetupRenderer
from agent_memory_lab.implementations.memory_mechanisms.self_improvement_loop import (
    SelfImprovementLoopMemory,
)
from agent_memory_lab.interfaces.agent_setup_renderer import AgentSetupRenderer
from agent_memory_lab.memory.agent_setup_contributions import SkillBundleApplier
from agent_memory_lab.memory.filesystem_contributions import (
    FilesystemContributionContext,
    create_filesystem_memory_setup_manager,
    recover_workspace_manager_for_cleanup,
)
from agent_memory_lab.memory.setup_journal import (
    AppliedMemorySetupJournal,
    MemorySetupJournalError,
)
from agent_memory_lab.memory.setup_manager import MemorySetupTransactionFailed
from agent_memory_lab.memory.state_store import RunMemoryStateStore
from agent_memory_lab.models.agent import AgentCapability
from agent_memory_lab.models.agent_setup import (
    AgentHook,
    AgentHookBundle,
    AgentHookEvent,
    AgentInstructions,
    LocalHookHandler,
    ResolvedToolArtifact,
    SkillBundle,
    ToolBundle,
)
from agent_memory_lab.models.benchmark import CodeStatePolicy, CodingTask, RepositoryScenario
from agent_memory_lab.models.evaluation import EvaluationInvocationPlan
from agent_memory_lab.models.hook_dispatch import HookEffectPolicy
from agent_memory_lab.models.memory import (
    DeterministicFile,
    MemoryAuditPolicy,
    MemoryCleanupAttribution,
    MemoryCleanupStatus,
    MemorySetupContext,
    MemorySetupPlan,
    MemorySetupStatus,
    MemoryStateScope,
    MemoryStateView,
)
from agent_memory_lab.workspace import WorkspaceManager


def _scenario(tmp_path: Path) -> RepositoryScenario:
    bundle_root = tmp_path / "scenario"
    repository = bundle_root / "public/repository"
    repository.mkdir(parents=True)
    (repository / "AGENTS.md").write_bytes(b"# Repository guidance\n")
    return RepositoryScenario(
        schema_version=1,
        scenario_id="agent-setup-scenario",
        version="1",
        source_revision="0123456789abcdef",
        bundle_root=bundle_root,
        repository_source_path=PurePosixPath("public/repository"),
        code_state_policy=CodeStatePolicy.RESET,
        coding_tasks=(
            CodingTask(
                coding_task_id="task-1",
                position=1,
                specification_path=PurePosixPath("public/coding_tasks/task.md"),
                specification="Implement the task.\n",
            ),
        ),
        authoritative_guards=(),
        evaluation_invocation_plan=EvaluationInvocationPlan((), frozenset()),
    )


def _context(
    tmp_path: Path,
    *,
    scenario: RepositoryScenario,
    workspace_manager: WorkspaceManager | None = None,
    renderer: AgentSetupRenderer | None = None,
    verified_tool_artifacts: tuple[ResolvedToolArtifact, ...] = (),
    state_scopes: tuple[MemoryStateScope, ...] = (),
) -> FilesystemContributionContext:
    if workspace_manager is None:
        workspace_manager = WorkspaceManager(
            scenario=scenario,
            work_root=tmp_path / "workspace",
        )
        workspace_manager.materialize_coding_task(task_position=1)
    task_surface_root = tmp_path / "task-surfaces"
    task_surface_root.parent.mkdir(parents=True, exist_ok=True)
    return FilesystemContributionContext(
        benchmark_run_id="run-1",
        coding_task_id="task-1",
        workspace_manager=workspace_manager,
        task_surface_root=task_surface_root,
        memory_state_store=RunMemoryStateStore(
            tmp_path / "memory-state",
            benchmark_run_id="run-1",
        ),
        state_scopes=state_scopes,
        agent_setup_renderer=renderer,
        verified_tool_artifacts=verified_tool_artifacts,
    )


def _instruction_plan() -> MemorySetupPlan:
    return MemorySetupPlan(
        mechanism_id="memory@v1",
        coding_task_id="task-1",
        contributions=(
            AgentInstructions(
                contribution_id="memory-instructions",
                owner="memory@v1",
                managed_block_id="workflow-v1",
                content="Read durable memory before editing.",
            ),
        ),
        state_scopes=(),
        required_agent_capabilities=frozenset({AgentCapability.INSTRUCTIONS}),
        audit_policy=MemoryAuditPolicy.DECLARED_STATE_ONLY,
    )


def _skill_plan() -> MemorySetupPlan:
    return MemorySetupPlan(
        mechanism_id="memory@v1",
        coding_task_id="task-1",
        contributions=(
            SkillBundle(
                contribution_id="memory-skills",
                owner="memory@v1",
                files=(
                    DeterministicFile(
                        PurePosixPath("remember/SKILL.md"),
                        b"# Remember\n",
                    ),
                    DeterministicFile(
                        PurePosixPath("remember/references/policy.md"),
                        b"Use declared state only.\n",
                    ),
                ),
            ),
        ),
        state_scopes=(),
        required_agent_capabilities=frozenset({AgentCapability.SKILLS}),
        audit_policy=MemoryAuditPolicy.DECLARED_STATE_ONLY,
    )


def test_agent_instructions_are_wal_first_and_bind_a_merged_readonly_file(
    tmp_path: Path,
) -> None:
    scenario = _scenario(tmp_path)
    context = _context(
        tmp_path,
        scenario=scenario,
        renderer=CodexAgentSetupRenderer(),
    )
    original = b"# Repository guidance\n"
    journal_path = tmp_path / "setup.jsonl"
    manager = create_filesystem_memory_setup_manager()

    setup = manager.materialize(
        _instruction_plan(),
        journal_path=journal_path,
        apply_context=context,
        setup_phase_evidence_id="task-1:setup",
    )

    (binding,) = context.resolved_agent_setup_bindings
    assert setup.setup_status is MemorySetupStatus.COMPLETE
    assert context.candidate_source.joinpath("AGENTS.md").read_bytes() == original
    assert binding.workspace_relative_target == PurePosixPath("AGENTS.md")
    assert binding.source_path.read_bytes() == (
        original
        + b"\n<!-- agent-memory-lab:memory-instructions:workflow-v1:start -->\n"
        + b"Read durable memory before editing.\n"
        + b"<!-- agent-memory-lab:memory-instructions:workflow-v1:end -->\n"
    )
    assert stat.S_IMODE(binding.source_path.stat().st_mode) == 0o444
    assert (
        setup.entries[0].cleanup_descriptor.prior_content_sha256
        == hashlib.sha256(original).hexdigest()
    )
    assert [
        json.loads(line)["event_type"]
        for line in journal_path.read_text(encoding="utf-8").splitlines()
    ] == [
        "SetupJournalOpened",
        "ContributionPrepared",
        "ContributionApplied",
        "SetupJournalSealed",
    ]

    cleanup = manager.reconcile(
        setup,
        removal_context=context,
        cleanup_phase_evidence_id="task-1:cleanup",
    )

    assert cleanup.status is MemoryCleanupStatus.CLEANED
    assert cleanup.removed_contribution_ids == ("memory-instructions",)
    assert context.resolved_agent_setup_bindings == ()
    assert context.candidate_source.joinpath("AGENTS.md").read_bytes() == original
    assert not binding.source_path.exists()


def test_agent_instruction_cleanup_recovers_from_the_sealed_wal_only(
    tmp_path: Path,
) -> None:
    scenario = _scenario(tmp_path)
    context = _context(
        tmp_path,
        scenario=scenario,
        renderer=CodexAgentSetupRenderer(),
    )
    journal_path = tmp_path / "setup.jsonl"
    manager = create_filesystem_memory_setup_manager()
    manager.materialize(
        _instruction_plan(),
        journal_path=journal_path,
        apply_context=context,
        setup_phase_evidence_id="task-1:setup",
    )
    recovered_setup = AppliedMemorySetupJournal.recover_setup_record(journal_path)
    recovered_workspace = recover_workspace_manager_for_cleanup(
        scenario=scenario,
        work_root=tmp_path / "workspace",
        task_position=1,
        setup_record=recovered_setup,
    )
    recovered_context = _context(
        tmp_path,
        scenario=scenario,
        workspace_manager=recovered_workspace,
    )

    cleanup = manager.reconcile(
        recovered_setup,
        removal_context=recovered_context,
        cleanup_phase_evidence_id="task-1:recovered-cleanup",
    )

    assert cleanup.status is MemoryCleanupStatus.CLEANED
    assert cleanup.removed_contribution_ids == ("memory-instructions",)
    assert recovered_context.candidate_source.joinpath("AGENTS.md").read_bytes() == (
        b"# Repository guidance\n"
    )
    assert not (tmp_path / "task-surfaces").exists()


def test_skill_bundle_is_rendered_to_readonly_provider_skill_bindings(
    tmp_path: Path,
) -> None:
    scenario = _scenario(tmp_path)
    context = _context(
        tmp_path,
        scenario=scenario,
        renderer=CodexAgentSetupRenderer(),
    )
    plan = _skill_plan()
    manager = create_filesystem_memory_setup_manager()

    setup = manager.materialize(
        plan,
        journal_path=tmp_path / "skills.jsonl",
        apply_context=context,
        setup_phase_evidence_id="task-1:skills-setup",
    )

    assert tuple(
        (binding.workspace_relative_target, binding.source_path.read_bytes())
        for binding in context.resolved_agent_setup_bindings
    ) == (
        (PurePosixPath(".agents/skills/remember/SKILL.md"), b"# Remember\n"),
        (
            PurePosixPath(".agents/skills/remember/references/policy.md"),
            b"Use declared state only.\n",
        ),
    )
    assert all(
        stat.S_IMODE(binding.source_path.stat().st_mode) == 0o444
        for binding in context.resolved_agent_setup_bindings
    )
    reserved_targets = tuple(
        context.candidate_source.joinpath(*binding.workspace_relative_target.parts)
        for binding in context.resolved_agent_setup_bindings
    )
    assert all(target.is_file() and target.read_bytes() == b"" for target in reserved_targets)
    assert all(stat.S_IMODE(target.stat().st_mode) == 0o444 for target in reserved_targets)

    cleanup = manager.reconcile(
        setup,
        removal_context=context,
        cleanup_phase_evidence_id="task-1:skills-cleanup",
    )

    assert cleanup.status is MemoryCleanupStatus.CLEANED
    assert context.resolved_agent_setup_bindings == ()
    assert not (context.candidate_source / ".agents").exists()


def test_absent_nested_skill_reservations_recover_and_cleanup_from_wal(
    tmp_path: Path,
) -> None:
    scenario = _scenario(tmp_path)
    context = _context(
        tmp_path,
        scenario=scenario,
        renderer=CodexAgentSetupRenderer(),
    )
    manager = create_filesystem_memory_setup_manager()
    journal_path = tmp_path / "skills-recovery.jsonl"
    setup = manager.materialize(
        _skill_plan(),
        journal_path=journal_path,
        apply_context=context,
        setup_phase_evidence_id="task-1:skills-setup",
    )
    descriptor = json.loads(
        __import__("base64").urlsafe_b64decode(setup.entries[0].cleanup_descriptor.resource_id)
    )
    assert descriptor["prior_targets"] == [
        {
            "content_sha256": None,
            "mode": None,
            "path": ".agents/skills/remember/SKILL.md",
        },
        {
            "content_sha256": None,
            "mode": None,
            "path": ".agents/skills/remember/references/policy.md",
        },
    ]
    assert descriptor["created_parent_paths"] == [
        ".agents",
        ".agents/skills",
        ".agents/skills/remember",
        ".agents/skills/remember/references",
    ]

    recovered_setup = AppliedMemorySetupJournal.recover_setup_record(journal_path)
    recovered_workspace = recover_workspace_manager_for_cleanup(
        scenario=scenario,
        work_root=tmp_path / "workspace",
        task_position=1,
        setup_record=recovered_setup,
    )
    recovered_context = _context(
        tmp_path,
        scenario=scenario,
        workspace_manager=recovered_workspace,
    )
    cleanup = manager.reconcile(
        recovered_setup,
        removal_context=recovered_context,
        cleanup_phase_evidence_id="task-1:recovered-skills-cleanup",
    )

    assert cleanup.status is MemoryCleanupStatus.CLEANED
    assert not (recovered_context.candidate_source / ".agents").exists()
    assert not recovered_context.task_surface_root.exists()


def test_hook_bundle_records_exact_resolution_and_preserves_existing_config(
    tmp_path: Path,
) -> None:
    scenario = _scenario(tmp_path)
    context = _context(
        tmp_path,
        scenario=scenario,
        renderer=CodexAgentSetupRenderer(),
    )
    config = context.candidate_source / ".codex/hooks.json"
    config.parent.mkdir(parents=True)
    config.write_text(
        '{"model":"fixture","hooks":{"Stop":[{"hooks":[]}]}}\n',
        encoding="utf-8",
    )
    plan = MemorySetupPlan(
        mechanism_id="memory@v1",
        coding_task_id="task-1",
        contributions=(
            AgentHookBundle(
                contribution_id="memory-hooks",
                owner="memory@v1",
                hooks=(
                    AgentHook(
                        hook_id="pre-flight",
                        event=AgentHookEvent.SESSION_START,
                        handler=LocalHookHandler(
                            PurePosixPath(".memory/hooks/pre-flight.sh"),
                            b"#!/bin/sh\nexit 0\n",
                            20,
                            HookEffectPolicy.CONTEXT_ONLY_READ_ONLY,
                        ),
                    ),
                ),
            ),
        ),
        state_scopes=(),
        required_agent_capabilities=frozenset({AgentCapability.HOOKS}),
        audit_policy=MemoryAuditPolicy.DECLARED_STATE_ONLY,
    )
    manager = create_filesystem_memory_setup_manager()

    setup = manager.materialize(
        plan,
        journal_path=tmp_path / "hooks.jsonl",
        apply_context=context,
        setup_phase_evidence_id="task-1:hooks-setup",
    )

    bindings = {
        binding.workspace_relative_target: binding
        for binding in context.resolved_agent_setup_bindings
    }
    rendered_config = json.loads(
        bindings[PurePosixPath(".codex/hooks.json")].source_path.read_bytes()
    )
    config_binding = bindings[PurePosixPath(".codex/hooks.json")]
    handler_binding = bindings[PurePosixPath(".memory/hooks/pre-flight.sh")]
    handler = handler_binding.source_path
    descriptor = json.loads(
        __import__("base64").urlsafe_b64decode(setup.entries[0].cleanup_descriptor.resource_id)
    )
    assert rendered_config["model"] == "fixture"
    assert rendered_config["hooks"]["Stop"] == [{"hooks": []}]
    assert rendered_config["hooks"]["SessionStart"][0]["hooks"][0]["timeout"] == 20
    assert config_binding.source_mode == 0o444
    assert handler_binding.source_mode == 0o555
    assert stat.S_IMODE(handler.stat().st_mode) == 0o555
    assert descriptor["resolution_evidence"] == {
        "native_hook_contract_version": "codex-cli-0.144.1-hooks",
        "provider_id": "codex",
        "relay_entrypoint": "/opt/agent-memory-lab/bin/hook-dispatch-relay",
        "required_feature_flags": ["features.hooks"],
        "resolved_hooks": [
            {
                "dispatch_policy": {
                    "cadence_effect_evidence": None,
                    "deduplication_policy": "same_dispatch_id_transport_retry_only",
                    "effect_policy": "context_only_read_only",
                    "formal_admission_ready": False,
                    "identity_source": "harness_dispatch_id",
                    "provider_exactly_once_claimed": False,
                },
                "handler_content_sha256": (
                    "306c6ca7407560340797866e077e053627ad409277d1b9da58106fce4cf717cb"
                ),
                "handler_path": ".memory/hooks/pre-flight.sh",
                "hook_id": "pre-flight",
                "native_event": "SessionStart",
                "native_matcher": None,
                "relay_command": [
                    "/opt/agent-memory-lab/bin/hook-dispatch-relay",
                    "--provider-id",
                    "codex",
                    "--contribution-id",
                    "memory-hooks",
                    "--hook-id",
                    "pre-flight",
                ],
                "timeout_seconds": 20,
            }
        ],
    }
    snapshot = context.workspace_manager.freeze_evaluation_snapshot(
        destination=tmp_path / "workspace/snapshots/hooks",
    )
    assert (snapshot / ".memory/hooks/pre-flight.sh").read_bytes() == (b"#!/bin/sh\nexit 0\n")

    cleanup = manager.reconcile(
        setup,
        removal_context=context,
        cleanup_phase_evidence_id="task-1:hooks-cleanup",
    )

    assert cleanup.status is MemoryCleanupStatus.CLEANED
    assert config.read_text(encoding="utf-8") == (
        '{"model":"fixture","hooks":{"Stop":[{"hooks":[]}]}}\n'
    )


def test_tool_bundle_fails_closed_without_exact_image_artifact_evidence(
    tmp_path: Path,
) -> None:
    scenario = _scenario(tmp_path)
    context = _context(
        tmp_path,
        scenario=scenario,
        renderer=CodexAgentSetupRenderer(),
    )
    tool = ToolBundle(
        contribution_id="memory-tool",
        owner="memory@v1",
        executable="memory-cli",
        version="1.2.3",
        source_revision="a" * 40,
        allowed_subcommands=(("record",),),
    )
    plan = MemorySetupPlan(
        mechanism_id="memory@v1",
        coding_task_id="task-1",
        contributions=(tool,),
        state_scopes=(),
        required_agent_capabilities=frozenset({AgentCapability.TOOLS}),
        audit_policy=MemoryAuditPolicy.DECLARED_STATE_ONLY,
    )

    with pytest.raises(MemorySetupTransactionFailed, match="exact image-provided"):
        create_filesystem_memory_setup_manager().materialize(
            plan,
            journal_path=tmp_path / "tool-missing.jsonl",
            apply_context=context,
            setup_phase_evidence_id="task-1:tool-setup",
        )


def test_tool_bundle_materializes_an_authoritative_mediator_descriptor_from_verified_evidence(
    tmp_path: Path,
) -> None:
    scenario = _scenario(tmp_path)
    evidence = ResolvedToolArtifact(
        evidence_id="agent-image:memory-cli:1.2.3",
        executable="memory-cli",
        version="1.2.3",
        source_revision="a" * 40,
        container_path=PurePosixPath("/opt/agent-memory-lab/bin/memory-cli"),
        content_sha256="b" * 64,
    )
    context = _context(
        tmp_path,
        scenario=scenario,
        renderer=CodexAgentSetupRenderer(),
        verified_tool_artifacts=(evidence,),
    )
    tool = ToolBundle(
        contribution_id="memory-tool",
        owner="memory@v1",
        executable="memory-cli",
        version="1.2.3",
        source_revision="a" * 40,
        allowed_subcommands=(("record",),),
    )
    plan = MemorySetupPlan(
        mechanism_id="memory@v1",
        coding_task_id="task-1",
        contributions=(tool,),
        state_scopes=(),
        required_agent_capabilities=frozenset({AgentCapability.TOOLS}),
        audit_policy=MemoryAuditPolicy.DECLARED_STATE_ONLY,
    )
    manager = create_filesystem_memory_setup_manager()

    setup = manager.materialize(
        plan,
        journal_path=tmp_path / "tool.jsonl",
        apply_context=context,
        setup_phase_evidence_id="task-1:tool-setup",
    )

    (binding,) = context.resolved_agent_setup_bindings
    declaration = json.loads(binding.source_path.read_bytes())
    assert binding.workspace_relative_target == PurePosixPath(
        ".agent-memory-lab/tool-declarations/memory-tool.json"
    )
    assert declaration == {
        "schema_version": 1,
        "authoritative_descriptor": {
            "allowed_argv_prefixes": [["memory-cli", "record"]],
            "artifact": {
                "container_path": "/opt/agent-memory-lab/bin/memory-cli",
                "content_sha256": "b" * 64,
                "evidence_id": "agent-image:memory-cli:1.2.3",
                "executable": "memory-cli",
                "source_revision": "a" * 40,
                "version": "1.2.3",
            },
            "contribution_id": "memory-tool",
            "denial_policy": "exact_argv_prefix_fail_closed",
            "mediator_configuration_sha256": setup.entries[
                0
            ].authoritative_tool_descriptor.mediator_configuration_sha256,
            "mediator_implementation_id": "agent-memory-lab-tool-mediator",
            "mediator_implementation_version": "1",
            "public_executable": "memory-cli",
        },
    }
    assert setup.entries[0].authoritative_tool_descriptor is not None
    assert setup.entries[0].authoritative_tool_descriptor.allowed_argv_prefixes == (
        ("memory-cli", "record"),
    )
    recovered = AppliedMemorySetupJournal.recover_setup_record(tmp_path / "tool.jsonl")
    assert recovered.entries[0].authoritative_tool_descriptor == (
        setup.entries[0].authoritative_tool_descriptor
    )
    events = [
        json.loads(line)
        for line in (tmp_path / "tool.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    prepared_event = next(
        event for event in events if event["event_type"] == "ContributionPrepared"
    )
    prepared_event["payload"]["authoritative_tool_descriptor"]["allowed_argv_prefixes"][0][
        1
    ] = "route"
    tampered_journal = tmp_path / "tool-tampered.jsonl"
    tampered_journal.write_text(
        "".join(
            json.dumps(event, sort_keys=True, separators=(",", ":")) + "\n" for event in events
        ),
        encoding="utf-8",
    )
    with pytest.raises(MemorySetupJournalError, match="configuration_sha256"):
        AppliedMemorySetupJournal.recover_setup_record(tampered_journal)

    cleanup = manager.reconcile(
        setup,
        removal_context=context,
        cleanup_phase_evidence_id="task-1:tool-cleanup",
    )
    assert cleanup.status is MemoryCleanupStatus.CLEANED


def test_cleanup_refuses_to_overwrite_repository_content_changed_behind_binding(
    tmp_path: Path,
) -> None:
    scenario = _scenario(tmp_path)
    context = _context(
        tmp_path,
        scenario=scenario,
        renderer=CodexAgentSetupRenderer(),
    )
    manager = create_filesystem_memory_setup_manager()
    setup = manager.materialize(
        _instruction_plan(),
        journal_path=tmp_path / "changed-target.jsonl",
        apply_context=context,
        setup_phase_evidence_id="task-1:setup",
    )
    context.candidate_source.joinpath("AGENTS.md").write_bytes(b"changed behind mount\n")

    cleanup = manager.reconcile(
        setup,
        removal_context=context,
        cleanup_phase_evidence_id="task-1:cleanup",
    )

    assert cleanup.status is MemoryCleanupStatus.CLEANUP_FAILED
    assert cleanup.attribution is MemoryCleanupAttribution.PROTOCOL_DIVERGENCE
    assert cleanup.removed_contribution_ids == ()
    assert context.resolved_agent_setup_bindings


def test_applied_cleanup_refuses_a_fully_missing_staging_surface(
    tmp_path: Path,
) -> None:
    scenario = _scenario(tmp_path)
    context = _context(
        tmp_path,
        scenario=scenario,
        renderer=CodexAgentSetupRenderer(),
    )
    manager = create_filesystem_memory_setup_manager()
    setup = manager.materialize(
        _instruction_plan(),
        journal_path=tmp_path / "missing-staged.jsonl",
        apply_context=context,
        setup_phase_evidence_id="task-1:setup",
    )
    (binding,) = context.resolved_agent_setup_bindings
    binding.source_path.unlink()
    binding.source_path.parent.rmdir()

    cleanup = manager.reconcile(
        setup,
        removal_context=context,
        cleanup_phase_evidence_id="task-1:cleanup",
    )

    assert cleanup.status is MemoryCleanupStatus.CLEANUP_FAILED
    assert cleanup.attribution is MemoryCleanupAttribution.PROTOCOL_DIVERGENCE
    assert context.resolved_agent_setup_bindings


def test_recovered_prepared_skill_cleanup_is_idempotent_when_fully_absent(
    tmp_path: Path,
) -> None:
    scenario = _scenario(tmp_path)
    context = _context(
        tmp_path,
        scenario=scenario,
        renderer=CodexAgentSetupRenderer(),
    )
    plan = _skill_plan()
    journal_path = tmp_path / "prepared-only.jsonl"
    journal = AppliedMemorySetupJournal(journal_path, plan)
    prepared = SkillBundleApplier().prepare(plan.contributions[0], context)
    journal.prepare(prepared)
    recovered_setup = AppliedMemorySetupJournal.recover_setup_record(
        journal_path,
        interrupted_phase_evidence_id="task-1:interrupted-setup",
    )
    recovered_workspace = recover_workspace_manager_for_cleanup(
        scenario=scenario,
        work_root=tmp_path / "workspace",
        task_position=1,
        setup_record=recovered_setup,
    )
    recovered_context = _context(
        tmp_path,
        scenario=scenario,
        workspace_manager=recovered_workspace,
    )
    manager = create_filesystem_memory_setup_manager()

    first_cleanup = manager.rollback(
        recovered_setup,
        removal_context=recovered_context,
        cleanup_phase_evidence_id="task-1:cleanup",
    )
    second_cleanup = manager.rollback(
        recovered_setup,
        removal_context=recovered_context,
        cleanup_phase_evidence_id="task-1:cleanup-again",
    )

    assert first_cleanup.status is MemoryCleanupStatus.ROLLED_BACK
    assert second_cleanup.status is MemoryCleanupStatus.ROLLED_BACK
    assert not recovered_context.task_surface_root.exists()


def test_recovered_prepared_skill_removes_a_partial_staging_write(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scenario = _scenario(tmp_path)
    context = _context(
        tmp_path,
        scenario=scenario,
        renderer=CodexAgentSetupRenderer(),
    )
    plan = _skill_plan()
    applier = SkillBundleApplier()
    journal_path = tmp_path / "partial-write.jsonl"
    journal = AppliedMemorySetupJournal(journal_path, plan)
    prepared = applier.prepare(plan.contributions[0], context)
    journal.prepare(prepared)
    real_write = os.write
    write_calls = 0

    def fail_after_one_byte(descriptor: int, content: bytes | memoryview) -> int:
        nonlocal write_calls
        write_calls += 1
        if write_calls == 1:
            return real_write(descriptor, bytes(content[:1]))
        raise OSError("agent setup staging write interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(os, "write", fail_after_one_byte)
        with pytest.raises(OSError, match="staging write interrupted"):
            applier.apply(prepared, context)

    partial_source = next(path for path in context.task_surface_root.rglob("*") if path.is_file())
    assert partial_source.read_bytes() == b"#"
    recovered_setup = AppliedMemorySetupJournal.recover_setup_record(
        journal_path,
        interrupted_phase_evidence_id="task-1:interrupted-setup",
    )
    recovered_workspace = recover_workspace_manager_for_cleanup(
        scenario=scenario,
        work_root=tmp_path / "workspace",
        task_position=1,
        setup_record=recovered_setup,
    )
    recovered_context = _context(
        tmp_path,
        scenario=scenario,
        workspace_manager=recovered_workspace,
    )

    cleanup = create_filesystem_memory_setup_manager().rollback(
        recovered_setup,
        removal_context=recovered_context,
        cleanup_phase_evidence_id="task-1:cleanup",
    )

    assert cleanup.status is MemoryCleanupStatus.ROLLED_BACK
    assert not recovered_context.task_surface_root.exists()
    assert recovered_workspace.unresolved_task_surface_ids == ()


def test_applied_skill_cleanup_refuses_a_missing_reserved_placeholder(
    tmp_path: Path,
) -> None:
    scenario = _scenario(tmp_path)
    context = _context(
        tmp_path,
        scenario=scenario,
        renderer=CodexAgentSetupRenderer(),
    )
    manager = create_filesystem_memory_setup_manager()
    setup = manager.materialize(
        _skill_plan(),
        journal_path=tmp_path / "missing-placeholder.jsonl",
        apply_context=context,
        setup_phase_evidence_id="task-1:setup",
    )
    targets = {
        binding.workspace_relative_target: context.candidate_source.joinpath(
            *binding.workspace_relative_target.parts
        )
        for binding in context.resolved_agent_setup_bindings
    }
    targets[PurePosixPath(".agents/skills/remember/references/policy.md")].unlink()

    cleanup = manager.reconcile(
        setup,
        removal_context=context,
        cleanup_phase_evidence_id="task-1:cleanup",
    )

    assert cleanup.status is MemoryCleanupStatus.CLEANUP_FAILED
    assert cleanup.attribution is MemoryCleanupAttribution.PROTOCOL_DIVERGENCE
    assert targets[PurePosixPath(".agents/skills/remember/SKILL.md")].exists()
    assert all(binding.source_path.exists() for binding in context.resolved_agent_setup_bindings)


def test_cleanup_refuses_a_partially_missing_applied_staging_surface(
    tmp_path: Path,
) -> None:
    scenario = _scenario(tmp_path)
    context = _context(
        tmp_path,
        scenario=scenario,
        renderer=CodexAgentSetupRenderer(),
    )
    plan = _skill_plan()
    manager = create_filesystem_memory_setup_manager()
    journal_path = tmp_path / "partial-missing.jsonl"
    manager.materialize(
        plan,
        journal_path=journal_path,
        apply_context=context,
        setup_phase_evidence_id="task-1:setup",
    )
    recovered_setup = AppliedMemorySetupJournal.recover_setup_record(journal_path)
    recovered_workspace = recover_workspace_manager_for_cleanup(
        scenario=scenario,
        work_root=tmp_path / "workspace",
        task_position=1,
        setup_record=recovered_setup,
    )
    recovered_context = _context(
        tmp_path,
        scenario=scenario,
        workspace_manager=recovered_workspace,
    )
    missing_binding = next(
        binding
        for binding in context.resolved_agent_setup_bindings
        if binding.workspace_relative_target.name == "policy.md"
    )
    missing_binding.source_path.unlink()

    cleanup = manager.reconcile(
        recovered_setup,
        removal_context=recovered_context,
        cleanup_phase_evidence_id="task-1:cleanup",
    )

    assert cleanup.status is MemoryCleanupStatus.CLEANUP_FAILED
    assert cleanup.attribution is MemoryCleanupAttribution.PROTOCOL_DIVERGENCE
    retained_binding = next(
        binding
        for binding in context.resolved_agent_setup_bindings
        if binding.workspace_relative_target.name == "SKILL.md"
    )
    assert retained_binding.source_path.read_bytes() == b"# Remember\n"


def test_multiple_skill_contributions_share_only_the_harness_namespace(
    tmp_path: Path,
) -> None:
    scenario = _scenario(tmp_path)
    context = _context(
        tmp_path,
        scenario=scenario,
        renderer=CodexAgentSetupRenderer(),
    )
    contributions = tuple(
        SkillBundle(
            contribution_id=f"{name}-skills",
            owner="memory@v1",
            files=(
                DeterministicFile(
                    PurePosixPath(f"{name}/SKILL.md"),
                    f"# {name}\n".encode(),
                ),
            ),
        )
        for name in ("first", "second")
    )
    plan = MemorySetupPlan(
        mechanism_id="memory@v1",
        coding_task_id="task-1",
        contributions=contributions,
        state_scopes=(),
        required_agent_capabilities=frozenset({AgentCapability.SKILLS}),
        audit_policy=MemoryAuditPolicy.DECLARED_STATE_ONLY,
    )
    manager = create_filesystem_memory_setup_manager()

    setup = manager.materialize(
        plan,
        journal_path=tmp_path / "multiple-skills.jsonl",
        apply_context=context,
        setup_phase_evidence_id="task-1:setup",
    )
    cleanup = manager.reconcile(
        setup,
        removal_context=context,
        cleanup_phase_evidence_id="task-1:cleanup",
    )

    assert cleanup.status is MemoryCleanupStatus.CLEANED
    assert cleanup.removed_contribution_ids == ("second-skills", "first-skills")
    assert not context.task_surface_root.exists()


def test_hook_setup_rejects_ambiguous_existing_json_before_wal_apply(
    tmp_path: Path,
) -> None:
    scenario = _scenario(tmp_path)
    context = _context(
        tmp_path,
        scenario=scenario,
        renderer=CodexAgentSetupRenderer(),
    )
    config = context.candidate_source / ".codex/hooks.json"
    config.parent.mkdir(parents=True)
    config.write_text('{"hooks":{},"hooks":{}}\n', encoding="utf-8")
    plan = MemorySetupPlan(
        mechanism_id="memory@v1",
        coding_task_id="task-1",
        contributions=(
            AgentHookBundle(
                contribution_id="memory-hooks",
                owner="memory@v1",
                hooks=(
                    AgentHook(
                        hook_id="start",
                        event=AgentHookEvent.SESSION_START,
                        handler=LocalHookHandler(
                            PurePosixPath(".memory/hooks/start.sh"),
                            b"#!/bin/sh\nexit 0\n",
                            10,
                            HookEffectPolicy.CONTEXT_ONLY_READ_ONLY,
                        ),
                    ),
                ),
            ),
        ),
        state_scopes=(),
        required_agent_capabilities=frozenset({AgentCapability.HOOKS}),
        audit_policy=MemoryAuditPolicy.DECLARED_STATE_ONLY,
    )

    with pytest.raises(MemorySetupTransactionFailed, match="strict JSON") as failure:
        create_filesystem_memory_setup_manager().materialize(
            plan,
            journal_path=tmp_path / "duplicate-hook-json.jsonl",
            apply_context=context,
            setup_phase_evidence_id="task-1:setup",
        )

    assert failure.value.setup_record.entries == ()
    assert not context.task_surface_root.exists()


def test_self_improvement_plan_materializes_all_provider_surfaces_and_reconciles(
    tmp_path: Path,
) -> None:
    mechanism = SelfImprovementLoopMemory()
    capabilities = frozenset(
        {
            AgentCapability.INSTRUCTIONS,
            AgentCapability.SKILLS,
            AgentCapability.HOOKS,
            AgentCapability.DURABLE_STATE,
        }
    )
    plan = mechanism.build_coding_task_setup(
        MemorySetupContext(
            benchmark_run_id="run-1",
            scenario_id="agent-setup-scenario",
            coding_task_id="task-1",
            task_position=1,
            public_task_specification="Implement the task.",
            agent_capabilities=capabilities,
            memory_state_view=MemoryStateView(()),
        )
    )
    scenario = _scenario(tmp_path)
    context = _context(
        tmp_path,
        scenario=scenario,
        renderer=ClaudeCodeAgentSetupRenderer(),
        state_scopes=plan.state_scopes,
    )
    manager = create_filesystem_memory_setup_manager()

    setup = manager.materialize(
        plan,
        journal_path=tmp_path / "self-improvement.jsonl",
        apply_context=context,
        setup_phase_evidence_id="task-1:setup",
    )

    targets = {
        binding.workspace_relative_target for binding in context.resolved_agent_setup_bindings
    }
    assert setup.setup_status is MemorySetupStatus.COMPLETE
    assert tuple(entry.integration_point for entry in setup.entries) == tuple(
        contribution.integration_point for contribution in plan.contributions
    )
    assert PurePosixPath("CLAUDE.md") in targets
    assert PurePosixPath(".claude/settings.json") in targets
    assert PurePosixPath(".claude/skills/self-improvement/SKILL.md") in targets
    assert PurePosixPath("self-improvement-loop-hooks/pre-flight.sh") in targets
    assert tuple(binding.relative_target for binding in context.resolved_mount_bindings) == (
        PurePosixPath(".learnings"),
    )

    cleanup = manager.reconcile(
        setup,
        removal_context=context,
        cleanup_phase_evidence_id="task-1:cleanup",
    )

    assert cleanup.status is MemoryCleanupStatus.CLEANED
    assert context.resolved_agent_setup_bindings == ()
    assert context.resolved_mount_bindings == ()
    assert not context.task_surface_root.exists()


def test_self_improvement_managed_surface_rejects_candidate_drift_and_reconciles(
    tmp_path: Path,
) -> None:
    mechanism = SelfImprovementLoopMemory()
    capabilities = frozenset(
        {
            AgentCapability.INSTRUCTIONS,
            AgentCapability.SKILLS,
            AgentCapability.HOOKS,
            AgentCapability.DURABLE_STATE,
        }
    )
    plan = mechanism.build_coding_task_setup(
        MemorySetupContext(
            benchmark_run_id="run-1",
            scenario_id="agent-setup-scenario",
            coding_task_id="task-1",
            task_position=1,
            public_task_specification="Implement the task.",
            agent_capabilities=capabilities,
            memory_state_view=MemoryStateView(()),
        )
    )
    scenario = _scenario(tmp_path)
    context = _context(
        tmp_path,
        scenario=scenario,
        renderer=ClaudeCodeAgentSetupRenderer(),
        state_scopes=plan.state_scopes,
    )
    manager = create_filesystem_memory_setup_manager()
    setup = manager.materialize(
        plan,
        journal_path=tmp_path / "self-improvement-drift.jsonl",
        apply_context=context,
        setup_phase_evidence_id="task-1:setup",
    )
    with pytest.raises(PermissionError):
        context.candidate_source.joinpath("CLAUDE.md").write_bytes(b"candidate drift\n")

    cleanup = manager.reconcile(
        setup,
        removal_context=context,
        cleanup_phase_evidence_id="task-1:cleanup",
    )

    assert cleanup.status is MemoryCleanupStatus.CLEANED
