"""Bounded native scratch reaches actual fake Docker commands, with no actor."""
from dataclasses import replace
import hashlib
import json
from pathlib import PurePosixPath
import subprocess
from types import SimpleNamespace

import pytest

from agent_memory_lab.execution.new_five_native_build import (
    BUILD_ROOT, NewFiveNativeBuildScope, native_build_execution, native_resources,
    validate_native_build_execution, scope_from_core, formal_native_command_observation,
    formal_native_policy_observation,
)
from agent_memory_lab.implementations.evaluators.swebench_evaluator import SWEBenchEvaluator
from agent_memory_lab.implementations.execution.docker import DockerExecutionEnvironment, RepositoryRevisionEvaluatorBinding
from agent_memory_lab.models.benchmark import TaskRepositorySource, RepositoryTestPlan, RepositoryTestRunner
from agent_memory_lab.models.execution import OpenAgentPhaseRequest
from agent_memory_lab.models.evaluator_catalog import EvaluatorResourceProfile
from agent_memory_lab.models.evaluation import TestOutcome as Outcome
from tests.unit import test_docker_evaluation_control_plane as formal
from tests.unit import test_docker_agent_phase_control_plane as diagnostic
from tests.unit.test_rsi_task_environment import fixture, _record, _write, _pin, _bind
from tools.rsi_memory_study import task_environment as environment
from tools.rsi_memory_study.five_repo_qualification import qualification_admission_policy

FORMAL_IMAGE = "sha256:" + "b" * 64
AGENT_IMAGE = "sha256:" + "c" * 64
REVISION = "a" * 40
SCENARIO = "swe-context-astropy-online10-v1"


@pytest.fixture(autouse=True)
def deny_actors(monkeypatch):
    def denied(*args, **kwargs):
        raise AssertionError("only synthetic Docker command runners are allowed")
    monkeypatch.setattr(subprocess, "run", denied)
    monkeypatch.setattr(subprocess, "Popen", denied)


def scope():
    return NewFiveNativeBuildScope("astropy", SCENARIO, ("seq-synthetic",), (REVISION,), FORMAL_IMAGE, AGENT_IMAGE)


def test_native_projection_uses_actual_bundle_revision_not_diagnostic_source_commitment():
    projection = SimpleNamespace(source_revision="memory-probe-v1:sha256:" + "d" * 64,
        coding_tasks=(SimpleNamespace(coding_task_id="seq-synthetic", repository_source=SimpleNamespace(revision=REVISION)),))
    scope().require_projected_repository(projection, "seq-synthetic")
    projection.source_revision = REVISION
    projection.coding_tasks[0].repository_source.revision = "e" * 40
    with pytest.raises(ValueError, match="bundled repository"):
        scope().require_projected_repository(projection, "seq-synthetic")


@pytest.mark.parametrize("repo", ["astropy", "matplotlib", "scikit-learn"])
def test_exact_bounded_policy_and_scientific_scope_only(repo):
    policy = native_build_execution(repo)
    assert validate_native_build_execution(policy, scenario_id="swe-context-" + repo + "-online10-v1") is policy
    assert native_resources(policy) == {"memory": "2g", "tmpfs_size": "64m", "pids_limit": 512}
    for key, value in (("memory", "4g"), ("tmpfs_size", "4g"), ("cpus", "8"), ("pids_limit", True),
                       ("build_directory", "/tmp"), ("formal_seconds_unchanged", 900)):
        with pytest.raises(ValueError):
            validate_native_build_execution({**policy, key: value}, scenario_id="swe-context-" + repo + "-online10-v1")
    with pytest.raises(ValueError):
        validate_native_build_execution(policy, scenario_id="swe-context-django-heldout")


@pytest.mark.parametrize("repo", ["pytest", "pylint", "sympy", "sphinx", "pandas", "xarray", "django"])
def test_native_scratch_cannot_be_enabled_for_other_repositories(repo):
    with pytest.raises(ValueError):
        native_build_execution(repo)


def test_other_scientific_policies_and_matplotlib_agent_arguments_match_verified_receipt009():
    # Derived only after reconstructing the complete receipt009 module from
    # its pinned delta and verifying its raw source hash. These are immutable
    # compatibility contracts for already measured non-Matplotlib controls.
    digest = lambda value: hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    assert digest(native_build_execution("astropy")) == "a1ff215fc3b20c390b0ff35c21c5825bc75ced48c9fa2e6378eefe939e2f03ff"
    assert digest(native_build_execution("scikit-learn")) == "d0dd5a9a58ad64fada9623b1c107ffdfbd026ebef647fa772c0073ce8454e82d"
    from agent_memory_lab.execution.new_five_native_build import native_container_arguments
    mpl = NewFiveNativeBuildScope("matplotlib", "swe-context-matplotlib-online10-v1", ("synthetic",),
        (REVISION,), FORMAL_IMAGE, AGENT_IMAGE)
    assert digest(native_container_arguments(mpl)) == "ed46a4f5b5b50c5719e948c35bafb2d8f69ecffe5142a3869f3c144fb4d75278"


def formal_environment(runner, *, enabled, bare_images=False):
    env = DockerExecutionEnvironment(agent_image=AGENT_IMAGE if bare_images else "agent@" + AGENT_IMAGE,
        evaluator_bindings=(RepositoryRevisionEvaluatorBinding(REVISION, FORMAL_IMAGE if bare_images else "formal@" + FORMAL_IMAGE, formal.PartitionRecordingEvaluator(),
            EvaluatorResourceProfile(**native_resources(native_build_execution("astropy")))),),
        command_runner=runner, monotonic_clock=lambda: runner.clock[0])
    if enabled:
        env.configure_new_five_native_build(scope())
    return env


def formal_request(tmp_path):
    request = formal.evaluation_request(tmp_path)
    return replace(request, repository_source=TaskRepositorySource(PurePosixPath("private/repository_bundles/synthetic.bundle"),
        "d" * 64, REVISION, "e" * 40))


@pytest.mark.parametrize("exit_code", [0, 1, 2, 5])
@pytest.mark.parametrize("bare_images", [False, True])
def test_formal_resource_mount_policy_and_compiler_nonzero_remain_quality_outcomes(tmp_path, exit_code, bare_images):
    runner = formal.ScriptedDockerRunner(wait_exit_codes=[exit_code])
    env = formal_environment(runner, enabled=True, bare_images=bare_images)
    result = env.run_evaluation_phase(formal_request(tmp_path)).result
    create = next(call for call in runner.calls if call[:2] == ("docker", "create"))
    assert formal_native_command_observation(create) == formal_native_policy_observation()
    assert result.infrastructure_failure_reason is None
    assert all(row.outcome is (Outcome.PASS if exit_code == 0 else Outcome.FAIL) for row in result.snapshot.observations)
    guard = replace(formal_request(tmp_path / "swe-classifier").authoritative_guards[0], repository_test=RepositoryTestPlan(
        RepositoryTestRunner.SWEBENCH_PYTEST, ("test_guard.py::test_guard",)))
    assert SWEBenchEvaluator().classify_completed_process(exit_code, "", guard=guard) is {
        0: Outcome.PASS, 1: Outcome.FAIL, 2: Outcome.ERROR, 5: Outcome.FAIL}[exit_code]
    assert env.learning_evaluation_quiescent is True
    assert len([call for call in runner.calls if call[:3] == ("docker", "rm", "-f")]) == 1
    with pytest.raises(ValueError, match="immutable"):
        env.configure_new_five_native_build(scope())


@pytest.mark.parametrize("repo", ["astropy", "matplotlib", "scikit-learn"])
@pytest.mark.parametrize("provider", ["claude-parent", "codex-overlay"])
@pytest.mark.parametrize("bare_images", [False, True])
def test_actual_native_scope_configuration_accepts_production_ids_and_rejects_wrong_roles(repo, provider, bare_images):
    agent = FORMAL_IMAGE if provider == "claude-parent" else AGENT_IMAGE
    bound = NewFiveNativeBuildScope(repo, "swe-context-" + repo + "-online10-v1",
        ("seq-synthetic",), (REVISION,), FORMAL_IMAGE, agent)
    env = DockerExecutionEnvironment(agent_image=agent if bare_images else "agent@" + agent,
        evaluator_image=FORMAL_IMAGE, evaluator=SWEBenchEvaluator(),
        command_runner=lambda *a: pytest.fail("identity setup must not run Docker"))
    assert env.configure_new_five_native_build(bound) == bound.metadata()
    for formal_image in (False, True):
        expected = bound.formal_image_content_id if formal_image else bound.agent_image_content_id
        for accepted in (expected, "pinned@" + expected):
            bound.require_image(accepted, formal=formal_image)
        foreign = "sha256:" + "f" * 64
        for rejected in (foreign, "pinned@" + foreign, "pinned:latest", expected + "suffix", "pinned@" + expected + "suffix", True):
            with pytest.raises(ValueError, match="image"):
                bound.require_image(rejected, formal=formal_image)
    if provider == "codex-overlay":
        with pytest.raises(ValueError, match="image"):
            bound.require_image(FORMAL_IMAGE)
        with pytest.raises(ValueError, match="image"):
            bound.require_image(AGENT_IMAGE, formal=True)


def test_no_policy_leaves_legacy_formal_tmp_noexec_and_no_extra_execution_mount(tmp_path):
    runner = formal.ScriptedDockerRunner()
    env = formal_environment(runner, enabled=False)
    env.run_evaluation_phase(formal_request(tmp_path))
    create = next(call for call in runner.calls if call[:2] == ("docker", "create"))
    assert "--cpus" not in create and not any(BUILD_ROOT in value for value in create)
    assert "/tmp:rw,noexec,nosuid,nodev,size=64m" in create and "--read-only" in create


def test_diagnostic_scratch_has_scoped_resources_and_capture_workspace_stays_readonly(tmp_path):
    runner = diagnostic.AgentControlPlaneRunner([0.0])
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    env = DockerExecutionEnvironment(agent_image="agent@" + AGENT_IMAGE, evaluator_image="formal@" + FORMAL_IMAGE,
        evaluator=SWEBenchEvaluator(), command_runner=runner, agent_process_runner=runner.run_agent_process,
        monotonic_clock=lambda: runner.clock[0])
    env.configure_new_five_native_build(scope())
    request = replace(diagnostic.coding_task_request(candidate), coding_task_id="seq-synthetic")
    task = env.open_coding_task_environment(request)
    with task.agent_phase(OpenAgentPhaseRequest("attempt-synthetic", request.policies.attempt_policy,
            request.policies.phase_deadline_policy)):
        pass
    with task.finalization_phase(replace(diagnostic.finalization_request(), coding_task_id="seq-synthetic")):
        pass
    creates = [call for call in runner.calls if call[:2] == ("docker", "create")]
    assert len(creates) == 2
    for create in creates:
        assert create[create.index("--cpus") + 1] == "2"
        assert create[create.index("--memory") + 1] == "2g"
        assert create[create.index("--pids-limit") + 1] == "512"
        assert "TMPDIR=" + BUILD_ROOT in create
        assert "/tmp:rw,noexec,nosuid,nodev,size=64m" in create
        assert "--read-only" in create
        assert not any(value.startswith("type=volume") and BUILD_ROOT in value for value in create)
    mounts = [next(value for value in create if "dst=/workspace" in value) for create in creates]
    assert not mounts[0].endswith(",readonly") and mounts[1].endswith(",readonly")
    assert task.close().close_evidence.environment_closed is True


def test_scoped_image_task_and_revision_mismatch_refuse_before_docker(tmp_path):
    runner = formal.ScriptedDockerRunner()
    env = formal_environment(runner, enabled=False)
    with pytest.raises(ValueError):
        env.configure_new_five_native_build(replace(scope(), agent_image_content_id=FORMAL_IMAGE))
    assert not runner.calls
    env.configure_new_five_native_build(scope())
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    with pytest.raises(ValueError, match="task"):
        env.open_coding_task_environment(replace(diagnostic.coding_task_request(candidate), coding_task_id="old-four-task"))
    assert not runner.calls


def native_fixture(f, monkeypatch, repo="astropy"):
    scenario_id = "swe-context-" + repo + "-online10-v1"
    link_policy = None
    if repo == "matplotlib":
        from agent_memory_lab.execution.new_five_public_links import public_link_policy
        link_policy = public_link_policy(repo)
    monkeypatch.setattr(environment, "load_repository_scenario", lambda path: SimpleNamespace(scenario_id=scenario_id,
        code_state_policy=SimpleNamespace(value="reset"), coding_tasks=tuple(SimpleNamespace(coding_task_id=k) for k in f.core["tasks"])))
    recipe = environment.make_recipe(f.root, scenario_id=scenario_id, scenario_root=f.core["scenario_root"],
        solver_lock_path=f.core["solver_lock"]["path"], native_build_execution=native_build_execution(repo),
        public_repository_links=link_policy)
    core = {key: value for key, value in recipe.items() if key != "schema"}
    native = scope_from_core(core, formal_image_content_id=f.image.image_content_id)
    link_scope = None
    if link_policy is not None:
        from agent_memory_lab.execution.new_five_public_links import scope_from_core as link_scope_from_core
        link_scope = link_scope_from_core(core)
    qualifications, count_rows, stream_rows = {}, [], []
    for task_id in core["tasks"]:
        qualifications[task_id] = {}
        for kind in ("baseline", "reference"):
            pin = _record(f.root, f.root / "native-qualification" / task_id / kind, core, f.parent, f.image,
                f.projections[task_id], task_id, kind)
            result_path = f.root / pin["path"]
            request_path = result_path.parent / "request.json"
            request = json.loads(request_path.read_bytes())
            request["new_five_native_build_scope"] = native.metadata()
            if link_scope is not None:
                request["public_repository_link_scope"] = link_scope.metadata()
            request["evaluation_timeout_seconds"] = 180
            request_sha = _write(request_path, request)
            result = json.loads(result_path.read_bytes())
            result.update(request_sha256=request_sha, new_five_native_build_scope=native.metadata())
            if link_scope is not None:
                result["public_repository_link_scope"] = link_scope.metadata()
            result["owned_evaluator_cleanup"] *= 2
            for row in result["owned_evaluator_cleanup"]:
                row["native_build_execution"] = formal_native_policy_observation(repo)
            qualifications[task_id][kind] = {"path": pin["path"], "sha256": _write(result_path, result)}
            for partition in ("target", "regression"):
                ordinal = len(count_rows) + 1
                failed = kind == "baseline" and partition == "target"
                digest = hashlib.sha256((task_id + kind + partition).encode()).hexdigest()
                count_rows.append({"ordinal": ordinal, "task_id": task_id, "kind": kind, "partition": partition,
                    "junit_present": True, "junit_sha256": digest, "testcase_count": 1, "executed": 1,
                    "passed": 0 if failed else 1, "failures": 1 if failed else 0, "errors": 0, "skipped": 0})
                stream_rows.append({"ordinal": ordinal, "invocation_ordinal": ordinal, "docker_logs_exit_code": 0,
                    "process_exit_code": 1 if failed else 0,
                    "stdout": {"sha256": digest, "bytes": 0}, "stderr": {"sha256": digest, "bytes": 0}})
    f.core, f.recipe = core, recipe
    numeric_path = f.root / "native-qualification/scalar-observations.json"
    _write(numeric_path, {"schema": "rsi-memory-v1.opaque-grader-streams/v1", "provider_called": False,
        "qualification_admission_policy": qualification_admission_policy(),
        "raw_content_displayed": False, "junit_counts": count_rows, "streams": stream_rows})
    f.manifest = {"schema": environment.MANIFEST_SCHEMA, **core, "qualifications": qualifications,
        "qualification_observations": _pin(f.root, numeric_path)}
    _write(f.path, f.manifest)
    f.pin = _pin(f.root, f.path)
    return f, native


def test_recipe_formal_commitment_qualification_and_runtime_bind_same_native_policy(fixture, monkeypatch):
    f, native = native_fixture(fixture, monkeypatch)
    proof = environment.verify_task_environment(f.root, f.pin)
    assert proof["core"]["resources"] == {"memory": "2g", "tmpfs_size": "64m", "pids_limit": 512}
    catalog = environment._build_catalog(f.parent, SCENARIO, f.projections["exp-one"], f.core, f.image)
    assert catalog.routes[0].resources.memory == "2g" and catalog.routes[0].resources.pids_limit == 512
    output, study, config, proof, guard, _ = _bind(f)
    assert study.backend.new_five_native_build_scope == native
    guard()
    spec = SimpleNamespace(task_environment_manifest_path=f.pin["path"], task_environment_manifest_sha256=f.pin["sha256"],
        image_content_id=f.image.image_content_id)
    assert environment.verify_native_build_telemetry(f.root, spec, {"new_five_native_build_scope": native.metadata()},
        agent_image_content_id=f.image.image_content_id) == native.metadata()
    with pytest.raises(environment.TaskEnvironmentError):
        environment.verify_native_build_telemetry(f.root, spec, {}, agent_image_content_id=f.image.image_content_id)
    study.backend.new_five_native_build_scope = None
    with pytest.raises(environment.TaskEnvironmentError):
        guard()


def test_only_matplotlib_formal_output_exception_changes_evaluator_configuration(fixture, monkeypatch):
    f, native = native_fixture(fixture, monkeypatch, repo="matplotlib")
    proof = environment.verify_task_environment(f.root, f.pin)
    catalog = environment._build_catalog(f.parent, native.scenario_id, f.projections["exp-one"], f.core, f.image)
    assert catalog.configuration_sha256 == proof["evaluator_configuration_sha256"]
    assert catalog.configuration_sha256 != f.parent.configuration_sha256
    assert native.metadata()["policy"]["formal_test_artifact_directory"] == "/workspace/result_images"
    for repo in ("astropy", "scikit-learn"):
        legacy = {**f.core, "scenario_id": "swe-context-" + repo + "-online10-v1",
            "native_build_execution": native_build_execution(repo)}
        assert environment._effective_evaluator_configuration(f.parent, legacy) == f.parent.configuration_sha256


def test_native_qualification_without_actual_finite_command_observation_cannot_admit(fixture, monkeypatch):
    f, _ = native_fixture(fixture, monkeypatch)
    pin = f.manifest["qualifications"]["exp-one"]["baseline"]
    path = f.root / pin["path"]
    result = json.loads(path.read_bytes())
    result["owned_evaluator_cleanup"][0].pop("native_build_execution")
    pin["sha256"] = _write(path, result)
    _write(f.path, f.manifest)
    with pytest.raises(environment.TaskEnvironmentError, match="every formal guard"):
        environment.verify_task_environment(f.root, _pin(f.root, f.path))


def test_matplotlib_binder_freezes_native_execution_and_public_link_preservation_together(fixture, monkeypatch):
    from agent_memory_lab.execution.new_five_public_links import scope_from_core as link_scope_from_core
    f, native = native_fixture(fixture, monkeypatch, repo="matplotlib")
    links = link_scope_from_core(f.core)
    output, study, config, proof, guard, _ = _bind(f)
    assert study.backend.new_five_native_build_scope == native
    assert study.backend.public_repository_link_scope == links
    spec = SimpleNamespace(task_environment_manifest_path=f.pin["path"], task_environment_manifest_sha256=f.pin["sha256"],
        image_content_id=f.image.image_content_id)
    assert environment.verify_public_link_telemetry(f.root, spec,
        {"public_repository_link_scope": links.metadata()}) == links.metadata()
    guard()
    study.backend.public_repository_link_scope = None
    with pytest.raises(environment.TaskEnvironmentError): guard()
