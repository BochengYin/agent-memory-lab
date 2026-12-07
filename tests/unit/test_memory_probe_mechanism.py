from pathlib import Path, PurePosixPath

import pytest

from agent_memory_lab.experiment_orchestrator.memory_probe_mechanism import (
    CAPTURE_RELATIVE_PATH,
    CAPTURE_WORKSPACE_PATH,
    MemoryProbeCaptureMechanism,
    prepare_probe_sandbox_directories,
)
from agent_memory_lab.memory.filesystem_contributions import (
    FilesystemContributionContext,
    create_filesystem_memory_setup_manager,
)
from agent_memory_lab.memory.state_store import RunMemoryStateStore
from agent_memory_lab.models.agent import AgentCapability
from agent_memory_lab.models.benchmark import CodeStatePolicy, CodingTask, RepositoryScenario
from agent_memory_lab.models.evaluation import EvaluationInvocationPlan
from agent_memory_lab.models.memory import (
    MemoryAuditPolicy,
    MemoryCleanupStatus,
    MemorySetupContext,
    MemorySetupStatus,
    MemoryStateMount,
    MemoryStateView,
)
from agent_memory_lab.workspace import WorkspaceManager


def _setup_context() -> MemorySetupContext:
    return MemorySetupContext(
        benchmark_run_id="probe-source-1", scenario_id="scenario-1", coding_task_id="source-1",
        task_position=1, public_task_specification="Preserve the public contract.",
        agent_capabilities=frozenset({AgentCapability.DURABLE_STATE}),
        memory_state_view=MemoryStateView(scopes=()),
    )


def test_probe_capture_has_one_declared_file_and_no_retrieval_contributions() -> None:
    plan = MemoryProbeCaptureMechanism().build_coding_task_setup(_setup_context())
    assert plan.audit_policy is MemoryAuditPolicy.DECLARED_STATE_ONLY
    assert len(plan.contributions) == len(plan.state_scopes) == 1
    mount = plan.contributions[0]
    assert isinstance(mount, MemoryStateMount)
    assert mount.mount_path / CAPTURE_RELATIVE_PATH == CAPTURE_WORKSPACE_PATH
    assert mount.initializer is not None
    assert mount.initializer.files[0].content == b""
    policy = plan.state_scopes[0].path_policy
    assert policy is not None
    assert policy.writable_files == (CAPTURE_RELATIVE_PATH,)
    assert policy.writable_directories == ()
    assert plan.required_agent_capabilities == frozenset({AgentCapability.DURABLE_STATE})


def test_setup_cleanup_keeps_capture_in_run_owned_store_outside_candidate(tmp_path: Path) -> None:
    plan = MemoryProbeCaptureMechanism().build_coding_task_setup(_setup_context())
    source = tmp_path / "scenario/public/repository"
    source.mkdir(parents=True)
    (source / "candidate.py").write_text("value = 1\n")
    scenario = RepositoryScenario(
        schema_version=1, scenario_id="scenario-1", version="1", source_revision="fixture-v1",
        bundle_root=tmp_path / "scenario",
        repository_source_path=PurePosixPath("public/repository"),
        code_state_policy=CodeStatePolicy.RESET,
        coding_tasks=(CodingTask(
            coding_task_id="source-1", position=1,
            specification_path=PurePosixPath("public/coding_tasks/task.md"),
            specification="Preserve the public contract.",
        ),),
        authoritative_guards=(),
        evaluation_invocation_plan=EvaluationInvocationPlan((), frozenset()),
    )
    workspace = WorkspaceManager(scenario=scenario, work_root=tmp_path / "workspace")
    workspace.materialize_coding_task(task_position=1)
    store = RunMemoryStateStore(tmp_path / "state", benchmark_run_id="probe-source-1")
    context = FilesystemContributionContext(
        benchmark_run_id="probe-source-1", coding_task_id="source-1",
        workspace_manager=workspace, task_surface_root=tmp_path / "surfaces",
        memory_state_store=store, state_scopes=plan.state_scopes,
    )
    manager = create_filesystem_memory_setup_manager()
    setup = manager.materialize(
        plan, journal_path=tmp_path / "setup.jsonl", apply_context=context,
        setup_phase_evidence_id="source-1:setup",
    )
    assert setup.setup_status is MemorySetupStatus.COMPLETE
    (binding,) = context.resolved_mount_bindings
    assert binding.relative_target == CAPTURE_WORKSPACE_PATH.parent
    assert binding.path_policy == plan.state_scopes[0].path_policy
    capture = binding.source_root / CAPTURE_RELATIVE_PATH
    assert capture.read_bytes() == b""
    assert context.candidate_source not in capture.parents
    capture.write_bytes(b'{"public":"source observation"}\n')
    cleanup = manager.reconcile(
        setup, removal_context=context, cleanup_phase_evidence_id="source-1:cleanup"
    )
    assert cleanup.status is MemoryCleanupStatus.CLEANED
    assert not (context.candidate_source / CAPTURE_WORKSPACE_PATH.parent).exists()
    assert capture.read_bytes() == b'{"public":"source observation"}\n'
    assert (context.candidate_source / "candidate.py").read_text() == "value = 1\n"
    second_store = RunMemoryStateStore(tmp_path / "state", benchmark_run_id="probe-source-2")
    second_capture_root = second_store.materialize_mount(
        plan.state_scopes[0], plan.contributions[0]
    )
    assert (second_capture_root / CAPTURE_RELATIVE_PATH).read_bytes() == b""


def test_sandbox_preparation_only_creates_missing_empty_mount_targets(tmp_path):
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    (candidate / ".git").mkdir()
    (candidate / ".git/config").write_text("existing repository metadata")
    (candidate / "module.py").write_text("value = 1\n")
    assert prepare_probe_sandbox_directories(candidate) == (".codex", ".agents")
    assert tuple((candidate / ".codex").iterdir()) == ()
    assert tuple((candidate / ".agents").iterdir()) == ()
    assert (candidate / ".git/config").read_text() == "existing repository metadata"
    assert (candidate / "module.py").read_text() == "value = 1\n"
    assert prepare_probe_sandbox_directories(candidate) == ()
    assert not (candidate / ".aws").exists()


def test_codex01591_prepares_the_observed_additional_readonly_mount_target(tmp_path):
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    (candidate / ".git").mkdir()
    (candidate / "module.py").write_text("value = 1\n")
    assert prepare_probe_sandbox_directories(candidate, codex_cli_version="0.159.1") == (
        ".codex", ".agents", ".aws")
    assert tuple((candidate / ".aws").iterdir()) == ()
    assert (candidate / "module.py").read_text() == "value = 1\n"
    assert prepare_probe_sandbox_directories(candidate, codex_cli_version="0.159.1") == ()


@pytest.mark.parametrize("version", ("0.159.2", "0.144.1", "latest", True, 1591))
def test_unqualified_sandbox_versions_are_rejected_without_creating_paths(tmp_path, version):
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    with pytest.raises(ValueError, match="sandbox version"):
        prepare_probe_sandbox_directories(candidate, codex_cli_version=version)
    assert tuple(candidate.iterdir()) == ()


@pytest.mark.parametrize("conflict", ("file", "symlink"))
def test_codex01591_refuses_aws_conflicts_before_creating_other_mount_targets(tmp_path, conflict):
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    if conflict == "file":
        (candidate / ".aws").write_text("preserve existing file")
    else:
        outside = tmp_path / "outside"
        outside.mkdir()
        (candidate / ".aws").symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError, match="real directories"):
        prepare_probe_sandbox_directories(candidate, codex_cli_version="0.159.1")
    assert not (candidate / ".git").exists()
    assert not (candidate / ".codex").exists()
    assert not (candidate / ".agents").exists()
    assert (candidate / ".aws").exists()


@pytest.mark.parametrize("conflict", ["file", "symlink"])
def test_sandbox_preparation_refuses_conflicting_paths_before_creating_anything(tmp_path, conflict):
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    if conflict == "file":
        (candidate / ".agents").write_text("preserve this file")
    else:
        outside = tmp_path / "outside"
        outside.mkdir()
        (candidate / ".agents").symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError, match="real directories"):
        prepare_probe_sandbox_directories(candidate)
    assert not (candidate / ".git").exists()
    assert not (candidate / ".codex").exists()
    assert (candidate / ".agents").exists()


def test_sandbox_preparation_refuses_symlink_candidate_root(tmp_path):
    target = tmp_path / "real"
    target.mkdir()
    candidate = tmp_path / "candidate"
    candidate.symlink_to(target, target_is_directory=True)
    with pytest.raises(ValueError, match="existing real directory"):
        prepare_probe_sandbox_directories(candidate)
    assert tuple(target.iterdir()) == ()
