from pathlib import PurePosixPath

from agent_memory_lab.implementations.memory_mechanisms.seeded_readonly import (
    SeededReadonlyMemoryMechanism,
    SeedProvenance,
)
from agent_memory_lab.implementations.memory_mechanisms.synthetic_setup import (
    SyntheticSetupMechanism,
)
from agent_memory_lab.models.memory import (
    DeterministicFile,
    MemoryAuditPolicy,
    MemorySetupContext,
    MemoryStateMount,
    MemoryStateView,
    WorkspaceOverlay,
)


def _context(*, task_position: int = 1) -> MemorySetupContext:
    return MemorySetupContext(
        benchmark_run_id="run-1",
        scenario_id="scenario-1",
        coding_task_id=f"task-{task_position}",
        task_position=task_position,
        public_task_specification="Fix the public behavior.",
        agent_capabilities=frozenset(),
        memory_state_view=MemoryStateView(scopes=()),
    )


def test_seeded_readonly_declares_one_readonly_workspace_overlay_with_provenance() -> None:
    mechanism = SeededReadonlyMemoryMechanism(
        provenance=SeedProvenance(
            seed_id="public-diagnostic-seed",
            source_revision="fixture-v1",
        ),
        files=(
            DeterministicFile(
                PurePosixPath(".agent-memory/seeded/guidance.md"),
                b"Public diagnostic guidance.\n",
            ),
        ),
    )

    plan = mechanism.build_coding_task_setup(_context())

    assert plan.mechanism_id == "seeded-readonly:public-diagnostic-seed"
    assert plan.audit_policy is MemoryAuditPolicy.DECLARED_STATE_ONLY
    assert plan.state_scopes == ()
    assert len(plan.contributions) == 1
    overlay = plan.contributions[0]
    assert isinstance(overlay, WorkspaceOverlay)
    assert overlay.files[0].content == b"Public diagnostic guidance.\n"
    assert mechanism.provenance.source_revision == "fixture-v1"


def test_synthetic_setup_declares_task_local_overlay_and_run_durable_mount() -> None:
    mechanism = SyntheticSetupMechanism()

    first = mechanism.build_coding_task_setup(_context(task_position=1))
    second = mechanism.build_coding_task_setup(_context(task_position=2))

    assert first.mechanism_id == second.mechanism_id == "synthetic-setup-v1"
    assert len(first.state_scopes) == 1
    assert first.state_scopes == second.state_scopes
    assert first.state_scopes[0].writable is True
    first_overlay = next(
        contribution
        for contribution in first.contributions
        if isinstance(contribution, WorkspaceOverlay)
    )
    second_overlay = next(
        contribution
        for contribution in second.contributions
        if isinstance(contribution, WorkspaceOverlay)
    )
    mount = next(
        contribution
        for contribution in first.contributions
        if isinstance(contribution, MemoryStateMount)
    )
    assert first_overlay.files[0].content == b"task-position=1\n"
    assert second_overlay.files[0].content == b"task-position=2\n"
    assert mount.state_scope_id == first.state_scopes[0].scope_id
    assert mount.initializer is not None
    assert mount.initializer.files[0].content == b"synthetic-state-v1\n"
