"""Prospective output isolation through the real environment-creation boundary."""
from dataclasses import replace
from pathlib import PurePosixPath
import pytest
import threading

from agent_memory_lab.execution.new_five_matplotlib_artifacts import MatplotlibDiagnosticArtifactScope
from agent_memory_lab.execution.new_five_native_build import MPL_ARTIFACT_TMPFS
from agent_memory_lab.implementations.execution.docker import DockerExecutionEnvironment
from agent_memory_lab.implementations.evaluators.swebench_evaluator import SWEBenchEvaluator
from agent_memory_lab.workspace import WorkspaceManager
from tests.unit.test_new_five_public_links_pipeline import fixture
from tests.unit import test_docker_agent_phase_control_plane as diagnostic

IMAGE = "sha256:" + "c" * 64


def environment(tmp_path, *, prepare=True):
    scenario, links, _, revision, _ = fixture(tmp_path, "matplotlib")
    manager = WorkspaceManager(scenario=scenario, work_root=tmp_path / "work", public_repository_link_scope=links)
    manager.materialize_coding_task(task_position=1)
    scope = MatplotlibDiagnosticArtifactScope(scenario.scenario_id, ("synthetic",), (revision,), IMAGE, IMAGE)
    runner = diagnostic.AgentControlPlaneRunner([0.0])
    env = DockerExecutionEnvironment(agent_image=IMAGE, evaluator_image=IMAGE, evaluator=SWEBenchEvaluator(),
        command_runner=runner, agent_process_runner=runner.run_agent_process, monotonic_clock=lambda: runner.clock[0])
    env.configure_matplotlib_diagnostic_artifacts(scope)
    if prepare:
        env.prepare_matplotlib_diagnostic_artifacts(manager)
    return env, manager, runner


def test_new_diagnostic_policy_mounts_output_tmpfs_in_actual_initial_container(tmp_path):
    env, manager, runner = environment(tmp_path)
    request = replace(diagnostic.coding_task_request(manager.candidate_source, learning_session=True),
        coding_task_id="synthetic")
    task = env.open_coding_task_environment(request)
    try:
        create = next(call for call in runner.calls if call[:2] == ("docker", "create"))
        assert MPL_ARTIFACT_TMPFS in create
        assert "--read-only" in create
    finally:
        task.close()


@pytest.mark.parametrize("target", ["result_images", "result_images/state"])
@pytest.mark.parametrize("kind", ["overlay", "state"])
def test_actual_uninstalled_reservations_cannot_be_hidden(tmp_path, target, kind):
    env, manager, runner = environment(tmp_path, prepare=False)
    if kind == "overlay":
        manager.prepare_workspace_overlay(contribution_id="public-reservation", target_paths=(PurePosixPath(target),))
    else:
        manager.prepare_memory_state_mount(contribution_id="public-reservation", target_path=PurePosixPath(target))
    with pytest.raises(ValueError, match="protected runtime target"):
        env.prepare_matplotlib_diagnostic_artifacts(manager)
    assert not (manager.candidate_source / "result_images").exists()
    assert not runner.calls


@pytest.mark.parametrize("kind", ["symlink", "regular", "nonempty"])
def test_prepare_does_not_remove_existing_output_surface(tmp_path, kind):
    env, manager, runner = environment(tmp_path, prepare=False)
    point = manager.candidate_source / "result_images"
    if kind == "symlink":
        point.symlink_to("missing-public-target")
    elif kind == "regular":
        point.write_bytes(b"PUBLIC_SENTINEL")
    else:
        point.mkdir(); (point / "figure.png").write_bytes(b"PUBLIC_SENTINEL")
    with pytest.raises(ValueError):
        env.prepare_matplotlib_diagnostic_artifacts(manager)
    assert point.is_symlink() if kind == "symlink" else point.exists()
    assert not runner.calls


@pytest.mark.parametrize("defect", ["point_identity", "new_entry", "late_reservation", "binding"])
def test_changed_preparation_refuses_before_docker(tmp_path, defect):
    env, manager, runner = environment(tmp_path)
    point = manager.candidate_source / "result_images"
    mounts = ()
    if defect == "point_identity":
        point.rename(point.with_name("original-empty-output")); point.mkdir()
    elif defect == "new_entry":
        (point / "source.py").write_text("PUBLIC = True\n")
    elif defect == "late_reservation":
        manager.prepare_workspace_overlay(contribution_id="late", target_paths=(PurePosixPath("future.txt"),))
    else:
        from agent_memory_lab.models.execution import HarnessMemoryMountBinding
        host = tmp_path / "public-state"; host.mkdir()
        mounts = (HarnessMemoryMountBinding(host, PurePosixPath("result_images/state"), False),)
    request = replace(diagnostic.coding_task_request(manager.candidate_source, learning_session=True,
        memory_mount_bindings=mounts), coding_task_id="synthetic")
    with pytest.raises(ValueError):
        env.open_coding_task_environment(request)
    assert not runner.calls


@pytest.mark.parametrize("learning,initial,readonly,capture,enabled", [
    (True,True,False,False,True), (False,True,False,False,False),
    (True,False,True,True,False), (True,False,True,False,False),
    (True,True,True,False,False), (True,True,False,True,False)])
def test_phase_gate_is_exact(tmp_path, learning, initial, readonly, capture, enabled):
    from agent_memory_lab.execution.new_five_matplotlib_artifacts import diagnostic_container_arguments
    env, _, _ = environment(tmp_path)
    actual = diagnostic_container_arguments(env.matplotlib_diagnostic_artifact_scope,
        learning_session=learning, initial_environment=initial, candidate_read_only=readonly, learning_capture=capture)
    assert actual == (("--tmpfs", MPL_ARTIFACT_TMPFS) if enabled else ())


def test_diagnostic_phases_share_initial_container_but_capture_and_finalization_do_not_get_rw_output(tmp_path):
    from agent_memory_lab.models.learning_production import ExternallySupervisedOpenAgentPhaseRequest
    from agent_memory_lab.models.learning_runtime import LearningWorkPhase
    env, manager, runner = environment(tmp_path)
    request = replace(diagnostic.coding_task_request(manager.candidate_source, learning_session=True), coding_task_id="synthetic")
    task = env.open_coding_task_environment(request)
    for name in ("implementation", "review"):
        with task.agent_phase(ExternallySupervisedOpenAgentPhaseRequest(name,
                request.policies.attempt_policy, request.policies.phase_deadline_policy,
                learning_phase=LearningWorkPhase.DIAGNOSTIC, pause_signal=threading.Event())):
            pass
    assert len([c for c in runner.calls if c[:2] == ("docker", "create")]) == 1
    with task.agent_phase(ExternallySupervisedOpenAgentPhaseRequest("capture",
            request.policies.attempt_policy, request.policies.phase_deadline_policy,
            learning_phase=LearningWorkPhase.CAPTURE, pause_signal=threading.Event())):
        pass
    creates = [c for c in runner.calls if c[:2] == ("docker", "create")]
    assert len(creates) == 2
    assert MPL_ARTIFACT_TMPFS in creates[0] and MPL_ARTIFACT_TMPFS not in creates[1]
    assert any("dst=/workspace,readonly" in c for c in creates[1])
    task.close()


def test_legacy_initial_and_ordinary_finalization_remain_without_diagnostic_tmpfs(tmp_path):
    candidate = tmp_path / "legacy"; candidate.mkdir()
    runner = diagnostic.AgentControlPlaneRunner([0.0])
    env = DockerExecutionEnvironment(agent_image=IMAGE, evaluator_image=IMAGE, evaluator=SWEBenchEvaluator(),
        command_runner=runner, agent_process_runner=runner.run_agent_process, monotonic_clock=lambda: runner.clock[0])
    task = env.open_coding_task_environment(diagnostic.coding_task_request(candidate))
    from agent_memory_lab.models.execution import OpenAgentPhaseRequest
    policies = diagnostic.resolved_policies()
    with task.agent_phase(OpenAgentPhaseRequest("legacy-implementation", policies.attempt_policy,
            policies.phase_deadline_policy)):
        pass
    with task.finalization_phase(diagnostic.finalization_request()):
        pass
    assert all(MPL_ARTIFACT_TMPFS not in c for c in runner.calls if c[:2] == ("docker", "create"))
    task.close()
