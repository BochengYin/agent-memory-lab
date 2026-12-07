"""Finite outer-pytest cache policy and real public fixture compatibility."""
from dataclasses import asdict, replace
import hashlib
import json
import os
from pathlib import PurePosixPath
import subprocess
import sys
from types import SimpleNamespace

import pytest

from agent_memory_lab.execution.new_five_pytest_cache import (
    CACHE_DIRECTORY, SCENARIO_ID, NewFivePytestCacheScope, pytest_cache_execution,
    validate_pytest_cache_execution, scope_from_core, formal_cache_command_observation,
)
from agent_memory_lab.implementations.evaluators.swebench_evaluator import SWEBenchEvaluator
from agent_memory_lab.implementations.execution.docker import DockerExecutionEnvironment, RepositoryRevisionEvaluatorBinding
from agent_memory_lab.models.benchmark import RepositoryTestPlan, RepositoryTestRunner, TaskRepositorySource
from agent_memory_lab.models.evaluation import EvaluationInvocationPlan, TestOutcome as Outcome
from agent_memory_lab.models.evaluator_catalog import EvaluatorResourceProfile
from tests.unit.test_new_five_public_links import scenario
from tests.unit import test_docker_evaluation_control_plane as formal
from tests.unit.test_rsi_task_environment import fixture, _record, _write, _pin, _bind
from tests.unit.test_rsi_qualify import FakeDocker, _install_baseline_fixture
from tools.rsi_memory_study import task_environment as environment, qualify
from tools.rsi_memory_study.five_repo_qualification import qualification_admission_policy

FORMAL_IMAGE = "sha256:" + "b" * 64
AGENT_IMAGE = "sha256:" + "c" * 64


def scope():
    return NewFivePytestCacheScope(SCENARIO_ID, (("seq-1", "a" * 40), ("seq-2", "b" * 40)), FORMAL_IMAGE, AGENT_IMAGE)


def test_policy_is_explicit_finite_and_exact():
    assert scope_from_core({}, formal_image_content_id=FORMAL_IMAGE) is None
    p = pytest_cache_execution()
    assert p["omit_no_header"] is True
    assert validate_pytest_cache_execution(p, scenario_id=SCENARIO_ID) is p
    for key, value in (("cache_directory", "/workspace/.pytest_cache"), ("inherited_environment_override", True),
                       ("formal_seconds_unchanged", True), ("plugin", "other"), ("omit_no_header", False)):
        with pytest.raises(ValueError):
            validate_pytest_cache_execution({**p, key: value}, scenario_id=SCENARIO_ID)
    for repo in ("sympy", "sphinx", "pandas", "xarray", "pylint", "scikit-learn", "matplotlib", "astropy", "django"):
        with pytest.raises(ValueError):
            validate_pytest_cache_execution(p, scenario_id=f"swe-context-{repo}-online10-v1")


def test_actual_typed_projected_task_revision_pair_and_alias_are_required(tmp_path):
    full = scenario(tmp_path, repo="pytest")
    scope().require_scenario(full)
    projected = replace(full, scenario_id=f"memory-probe-v1-{SCENARIO_ID}-seq-1",
        source_revision="memory-probe-v1:sha256:" + "d" * 64, coding_tasks=full.coding_tasks[:1])
    scope().require_scenario(projected)
    wrong_revision = replace(projected.coding_tasks[0].repository_source, revision="b" * 40)
    for changed in (replace(projected, scenario_id=f"memory-probe-v1-{SCENARIO_ID}-seq-2"),
                    replace(projected, coding_tasks=(replace(projected.coding_tasks[0], repository_source=wrong_revision),)),
                    replace(projected, code_state_policy="reset"), SimpleNamespace(coding_tasks=projected.coding_tasks)):
        with pytest.raises(ValueError):
            scope().require_scenario(changed)


def request(tmp_path):
    req = formal.evaluation_request(tmp_path)
    guard = replace(req.authoritative_guards[0], repository_test=RepositoryTestPlan(
        RepositoryTestRunner.SWEBENCH_PYTEST, ("test_guard.py::test_guard",)))
    return replace(req, authoritative_guards=(guard,), invocation_plan=EvaluationInvocationPlan.sequential((guard,)),
        repository_source=TaskRepositorySource(PurePosixPath("private/repository_bundles/synthetic.bundle"),
            "d" * 64, "a" * 40, "e" * 40))


@pytest.mark.parametrize("exit_code", [0, 1, 2, 5])
@pytest.mark.parametrize("image_form", ["bare", "qualified"])
def test_actual_owned_outer_command_and_quality_classification_unchanged(tmp_path, monkeypatch, exit_code, image_form):
    from agent_memory_lab.implementations.execution import docker
    monkeypatch.setattr(docker, "stage_repository_test_candidate", lambda **kw: kw["candidate"])
    runner = formal.ScriptedDockerRunner(wait_exit_codes=[exit_code])
    agent_image = AGENT_IMAGE if image_form == "bare" else "agent@" + AGENT_IMAGE
    formal_image = FORMAL_IMAGE if image_form == "bare" else "formal@" + FORMAL_IMAGE
    env = DockerExecutionEnvironment(agent_image=agent_image, evaluator_bindings=(
        RepositoryRevisionEvaluatorBinding("a" * 40, formal_image, SWEBenchEvaluator(), EvaluatorResourceProfile()),),
        command_runner=runner, monotonic_clock=lambda: runner.clock[0])
    env.configure_pytest_cache_execution(scope())
    req = request(tmp_path)
    result = env.run_evaluation_phase(req).result
    create = next(c for c in runner.calls if c[:2] == ("docker", "create"))
    assert formal_cache_command_observation(create, scope())["outer_argv_observed"] is True
    assert "no:cacheprovider" not in create and "cache_dir=" + CACHE_DIRECTORY in create
    assert "--no-header" not in create
    assert result.infrastructure_failure_reason is None
    assert result.snapshot.observations[0].outcome is {0: Outcome.PASS, 1: Outcome.FAIL, 2: Outcome.ERROR, 5: Outcome.FAIL}[exit_code]
    with pytest.raises(ValueError, match="immutable"):
        env.configure_pytest_cache_execution(scope())
    for forbidden in ("PYTEST_ADDOPTS=-o cache_dir=/tmp/other", "PYTEST_PLUGINS=cacheprovider"):
        contaminated = (*create[:2], "--env", forbidden, *create[2:])
        with pytest.raises(ValueError, match="trusted outer"):
            formal_cache_command_observation(contaminated, scope())
    with pytest.raises(ValueError, match="trusted outer"):
        formal_cache_command_observation((*create, "--no-header"), scope())
    for wrong in (AGENT_IMAGE, "formal:latest", FORMAL_IMAGE + "suffix", "formal@" + FORMAL_IMAGE + "suffix"):
        changed = tuple(wrong if item == formal_image else item for item in create)
        with pytest.raises(ValueError, match="wrong image"):
            formal_cache_command_observation(changed, scope())


@pytest.mark.parametrize("provider", ["claude-parent", "codex-overlay"])
@pytest.mark.parametrize("image_form", ["bare", "qualified"])
def test_production_image_representation_and_role_guards(provider, image_form):
    bound = replace(scope(), agent_image_content_id=FORMAL_IMAGE) if provider == "claude-parent" else scope()
    agent = bound.agent_image_content_id
    actual = agent if image_form == "bare" else "agent@" + agent
    env = DockerExecutionEnvironment(agent_image=actual, evaluator_image=FORMAL_IMAGE,
        evaluator=SWEBenchEvaluator(), command_runner=lambda *a: pytest.fail("identity setup must not run Docker"))
    assert env.configure_pytest_cache_execution(bound) == bound.metadata()
    for formal in (False, True):
        expected = bound.formal_image_content_id if formal else bound.agent_image_content_id
        for accepted in (expected, "pinned@" + expected):
            bound.require_image(accepted, formal=formal)
        foreign = "sha256:" + "f" * 64
        for rejected in (foreign, "pinned@" + foreign, "pinned:latest", expected + "suffix", "pinned@" + expected + "suffix", True):
            with pytest.raises(ValueError, match="image"):
                bound.require_image(rejected, formal=formal)
    if provider == "codex-overlay":
        with pytest.raises(ValueError, match="image"):
            bound.require_image(FORMAL_IMAGE)
        with pytest.raises(ValueError, match="image"):
            bound.require_image(AGENT_IMAGE, formal=True)


def test_default_swe_arguments_remain_exact_and_wrong_image_or_revision_rejected(tmp_path):
    guard = request(tmp_path).authoritative_guards[0]
    assert SWEBenchEvaluator().build_process_arguments(guard) == (
        "python", "-m", "pytest", "-q", "--no-header", "-p", "no:cacheprovider", "test_guard.py::test_guard")
    env = DockerExecutionEnvironment(agent_image="other@" + FORMAL_IMAGE,
        evaluator_image="formal@" + FORMAL_IMAGE, evaluator=SWEBenchEvaluator(), command_runner=lambda *a: pytest.fail("no actor"))
    with pytest.raises(ValueError, match="image"):
        env.configure_pytest_cache_execution(scope())
    with pytest.raises(ValueError, match="revision"):
        scope().require_revision("f" * 40)


def test_real_cache_fixture_and_nested_pytest_keep_independent_configuration(tmp_path):
    """Runs only synthetic local pytest, never Docker or a model."""
    outer = tmp_path / "outer"; outer.mkdir()
    inner = tmp_path / "inner"; inner.mkdir()
    (inner / "pytest.ini").write_text("[pytest]\ncache_dir = child-owned-cache\n")
    (inner / "test_child.py").write_text("def test_child(cache):\n    assert cache._cachedir.name == 'child-owned-cache'\n    cache.mkdir('public-child')\n")
    test = outer / "test_public_cache.py"
    test.write_text("import subprocess,sys\n"
        "def test_public_cache(cache):\n"
        "    assert cache.mkdir('public-fixture').is_dir()\n"
        f"    p=subprocess.run([sys.executable,'-B','-m','pytest','-q','-c',{str(inner / 'pytest.ini')!r},{str(inner / 'test_child.py')!r}],capture_output=True,text=True)\n"
        "    assert p.returncode==0,p.stdout+p.stderr\n")
    guard = replace(request(tmp_path / "guard").authoritative_guards[0], repository_test=RepositoryTestPlan(
        RepositoryTestRunner.SWEBENCH_PYTEST, (str(test),)))
    args = SWEBenchEvaluator().build_process_arguments(guard, pytest_cache_execution_scope=scope())
    # Use a local temp cache while preserving precisely the production argv seam.
    args = tuple("cache_dir=" + str(tmp_path / "outer-cache") if a == "cache_dir=" + CACHE_DIRECTORY else a for a in args)
    env = {k: v for k, v in os.environ.items() if k not in ("PYTEST_ADDOPTS", "PYTEST_PLUGINS")}
    env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    completed = subprocess.run((sys.executable, "-B", *args[1:], "-c", "/dev/null"),
        env=env, cwd=outer, capture_output=True, text=True, timeout=30)
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert (inner / "child-owned-cache").is_dir() and (tmp_path / "outer-cache").is_dir()


def cache_fixture(f, monkeypatch):
    monkeypatch.setattr(environment, "load_repository_scenario", lambda p: SimpleNamespace(scenario_id=SCENARIO_ID,
        code_state_policy=SimpleNamespace(value="reset"), coding_tasks=tuple(SimpleNamespace(coding_task_id=k) for k in f.core["tasks"])))
    recipe = environment.make_recipe(f.root, scenario_id=SCENARIO_ID, scenario_root=f.core["scenario_root"],
        solver_lock_path=f.core["solver_lock"]["path"], pytest_cache_execution=pytest_cache_execution())
    core = {k: v for k, v in recipe.items() if k != "schema"}
    cache = scope_from_core(core, formal_image_content_id=f.image.image_content_id)
    qualifications, counts, streams = {}, [], []
    for task in core["tasks"]:
        qualifications[task] = {}
        for kind in ("baseline", "reference"):
            pin = _record(f.root, f.root / "cache-qualification" / task / kind, core, f.parent, f.image, f.projections[task], task, kind)
            result_path = f.root / pin["path"]; request_path = result_path.parent / "request.json"
            req = json.loads(request_path.read_bytes()); req.update(evaluation_timeout_seconds=180, pytest_cache_execution_scope=cache.metadata())
            req_sha = _write(request_path, req)
            result = json.loads(result_path.read_bytes()); result.update(request_sha256=req_sha, pytest_cache_execution_scope=cache.metadata())
            result["owned_evaluator_cleanup"] *= 2
            for row in result["owned_evaluator_cleanup"]:
                row["pytest_cache_execution"] = {"policy": pytest_cache_execution(), "outer_argv_observed": True, "inherited_environment_override": False}
            qualifications[task][kind] = {"path": pin["path"], "sha256": _write(result_path, result)}
            for partition in ("target", "regression"):
                ordinal = len(counts) + 1; failed = kind == "baseline" and partition == "target"; digest = hashlib.sha256((task+kind+partition).encode()).hexdigest()
                counts.append({"ordinal": ordinal, "task_id": task, "kind": kind, "partition": partition, "junit_present": True,
                    "junit_sha256": digest, "testcase_count": 1, "executed": 1, "passed": 0 if failed else 1,
                    "failures": 1 if failed else 0, "errors": 0, "skipped": 0})
                streams.append({"ordinal": ordinal, "invocation_ordinal": ordinal, "docker_logs_exit_code": 0,
                    "process_exit_code": 1 if failed else 0, "stdout": {"sha256": digest, "bytes": 0}, "stderr": {"sha256": digest, "bytes": 0}})
    f.core, f.recipe = core, recipe
    numeric = f.root / "cache-qualification/scalars.json"
    _write(numeric, {"schema": "rsi-memory-v1.opaque-grader-streams/v1", "provider_called": False, "raw_content_displayed": False,
        "qualification_admission_policy": qualification_admission_policy(),
        "junit_counts": counts, "streams": streams})
    f.manifest = {"schema": environment.MANIFEST_SCHEMA, **core, "qualifications": qualifications, "qualification_observations": _pin(f.root, numeric)}
    _write(f.path, f.manifest); f.pin = _pin(f.root, f.path)
    return f, cache


def test_core_configuration_qualification_backend_and_auditor_bind_same_policy(fixture, monkeypatch):
    f, cache = cache_fixture(fixture, monkeypatch)
    proof = environment.verify_task_environment(f.root, f.pin)
    catalog = environment._build_catalog(f.parent, SCENARIO_ID, f.projections["exp-one"], f.core, f.image)
    assert catalog.configuration_sha256 != f.parent.configuration_sha256
    assert proof["evaluator_configuration_sha256"] == catalog.configuration_sha256
    output, study, config, proof, guard, _ = _bind(f)
    assert study.backend.pytest_cache_execution_scope == cache
    guard()
    spec = SimpleNamespace(task_environment_manifest_path=f.pin["path"], task_environment_manifest_sha256=f.pin["sha256"], image_content_id=f.image.image_content_id)
    assert environment.verify_pytest_cache_telemetry(f.root, spec, {"pytest_cache_execution_scope": cache.metadata()},
        agent_image_content_id=f.image.image_content_id) == cache.metadata()
    with pytest.raises(environment.TaskEnvironmentError):
        environment.verify_pytest_cache_telemetry(f.root, spec, {}, agent_image_content_id=f.image.image_content_id)
    study.backend.pytest_cache_execution_scope = None
    with pytest.raises(environment.TaskEnvironmentError):
        guard()


def test_qualification_needs_actual_outer_cache_command_observation(fixture, monkeypatch):
    f, _ = cache_fixture(fixture, monkeypatch)
    pin = f.manifest["qualifications"]["exp-one"]["baseline"]; path = f.root / pin["path"]
    result = json.loads(path.read_bytes()); result["owned_evaluator_cleanup"][0].pop("pytest_cache_execution")
    pin["sha256"] = _write(path, result); _write(f.path, f.manifest)
    with pytest.raises(environment.TaskEnvironmentError, match="outer-only"):
        environment.verify_task_environment(f.root, _pin(f.root, f.path))


def test_expected_and_live_evaluation_semantics_commit_the_actual_cache_policy(fixture, monkeypatch, tmp_path):
    from agent_memory_lab.experiment_orchestrator.memory_probe_scenarios import probe_task_content_sha256
    from agent_memory_lab.experiment_orchestrator.memory_probe_bindings import build_probe_run_plan, probe_policies
    from agent_memory_lab.experiment_orchestrator.memory_probe_protocol import ProbePlan, ProbeTask, ProbeEpisode
    from tools.rsi_memory_study.run_sequence import expected_task_semantics
    f = fixture
    full = scenario(tmp_path, repo="pytest")
    guard = request(tmp_path / "semantics").authoritative_guards[0]
    guard = replace(guard, repository_test=RepositoryTestPlan(RepositoryTestRunner.SWEBENCH_PYTEST,
        ("test_guard.py::test_target",), ("test_guard.py::test_regression",)))
    projection = replace(full, scenario_id=f"memory-probe-v1-{SCENARIO_ID}-seq-1",
        source_revision="memory-probe-v1:sha256:" + "d" * 64, coding_tasks=full.coding_tasks[:1],
        authoritative_guards=(guard,), evaluation_invocation_plan=EvaluationInvocationPlan.sequential((guard,)))
    core = {"scenario_id": SCENARIO_ID, "pytest_cache_execution": pytest_cache_execution(),
        "parent_catalog_sha256": f.parent.content_sha256, "parent_binding_id": f.parent.routes[0].binding_id,
        "resources": asdict(f.parent.routes[0].resources), "tasks": {"seq-1": {
            "projection_sha256": probe_task_content_sha256(projection), "repository_revision": "a" * 40}}}
    monkeypatch.setattr(environment, "probe_task_content_sha256", probe_task_content_sha256)
    builder = lambda parent, scenario_id, projected: environment._build_catalog(parent, scenario_id, projected, core, f.image)
    plan = ProbePlan("synthetic-cache", (ProbeEpisode("episode", ProbeTask(SCENARIO_ID,"seq-2"), ProbeTask(SCENARIO_ID,"seq-1")),),
        agent_id="claude-code", arms=("none",), reader_timeout_seconds=900)
    study = SimpleNamespace(plan=plan, backend=SimpleNamespace(scenario_store=tmp_path, scenario_loader=lambda *a: projection,
        catalog_builder=builder, spec=SimpleNamespace(evaluator=SimpleNamespace(catalog=f.parent)), evaluation_cap_seconds=180))
    expected = expected_task_semantics(study, [{"scenario_id": SCENARIO_ID, "task_id": "seq-1"}])
    catalog = builder(f.parent, SCENARIO_ID, projection)
    policies, _ = probe_policies(plan, source=False, diagnostic_idle_seconds=800,
        required_invocation_count=projection.learning_evaluation_invocation_plan_for_task(1).required_invocation_count, evaluation_cap_seconds=180)
    live = build_probe_run_plan("live-synthetic-cache", projection, "claude-code", "none", catalog, policies)
    fixed = asdict(live.positions[0].evaluation_semantic_commitment); fixed.pop("evaluation_request_context_sha256")
    assert expected[SCENARIO_ID + "/seq-1"]["fixed_evaluation"] == fixed
    assert fixed["evaluator_configuration_sha256"] == environment._effective_evaluator_configuration(f.parent, core)
    assert fixed["evaluator_configuration_sha256"] != f.parent.configuration_sha256


def test_codex_overlay_binds_same_cache_policy_with_distinct_formal_image(fixture, monkeypatch):
    from tests.unit.test_trusted_container_image_admission import FakeDockerRunner, _admit, _request
    from tools.rsi_memory_study import codex_multirepo_environment as adapter, codex_multirepo_images as images
    from agent_memory_lab.experiment_orchestrator import memory_probe_environment
    f, _ = cache_fixture(fixture, monkeypatch)
    class AgentAdmission(FakeDockerRunner):
        def __call__(self, command, **kwargs):
            if command[1:3] == ["image", "inspect"]:
                return subprocess.CompletedProcess(command, 0, AGENT_IMAGE + "\tlinux\tarm64\n", "")
            return super().__call__(command, **kwargs)
    agent = _admit(f.root / "admitted-overlay", AgentAdmission(), request=_request(image_reference="agent@" + AGENT_IMAGE))
    overlay = f.root / "overlay.lock.json"; _write(overlay, {"image_content_id": AGENT_IMAGE})
    spec = SimpleNamespace(repo_id="pytest", scenario_id=SCENARIO_ID, catalog_mode="task-environment", task_ids=tuple(f.core["tasks"]),
        task_environment_manifest_path=f.pin["path"], task_environment_manifest_sha256=f.pin["sha256"],
        solver_lock_path=f.core["solver_lock"]["path"], solver_lock_sha256=f.core["solver_lock"]["sha256"],
        image_content_id=f.image.image_content_id, metadata=lambda: {"repo_id": "pytest"})
    binding = images.CodexImageBinding("pytest", AGENT_IMAGE, "overlay.lock.json", _pin(f.root, overlay)["sha256"],
        f.image.image_content_id, spec.solver_lock_sha256, "build.json", "a" * 64, "qualification.json", "b" * 64, f.root)
    monkeypatch.setattr(adapter, "ROOT", f.root)
    monkeypatch.setattr(adapter, "validate_repo_spec", lambda spec: spec)
    monkeypatch.setattr(images, "validate_image_binding", lambda binding, **kw: binding)
    monkeypatch.setattr(images, "require_admitted_codex_image", lambda *a, **kw: None)
    monkeypatch.setattr(memory_probe_environment, "admit_probe_solver_image", lambda *a, **kw: f.image)
    output = f.root / "codex-cache"; output.mkdir(); (output / "solver-image.lock.json").write_bytes(overlay.read_bytes())
    study = SimpleNamespace(image_id=AGENT_IMAGE, backend=SimpleNamespace(agent_runtime=SimpleNamespace(image=agent),
        spec=SimpleNamespace(evaluator=SimpleNamespace(catalog=f.parent))))
    config = {"task_environment": f.pin, "codex_environment_mode": adapter.MODE, "codex_image_binding": binding.metadata()}
    guard = adapter.bind_codex_environment(study, output, config, spec, binding)
    expected = scope_from_core(f.core, formal_image_content_id=f.image.image_content_id, agent_image_content_id=AGENT_IMAGE)
    assert study.backend.pytest_cache_execution_scope == expected
    guard()
    study.backend.pytest_cache_execution_scope = None
    with pytest.raises(ValueError, match="binding changed"):
        guard()


def test_qualifier_source_snapshot_does_not_reread_mutable_path_per_task(tmp_path, monkeypatch):
    from pathlib import Path
    _install_baseline_fixture(monkeypatch, tmp_path, FakeDocker())
    original = Path.read_bytes
    def read(path):
        if path == Path(qualify.__file__):
            raise AssertionError("loaded qualifier must use its captured source bytes")
        return original(path)
    monkeypatch.setattr(Path, "read_bytes", read)
    output = tmp_path / "qualified"
    qualify.qualify_task("scenario", "task", output, scenario_root=tmp_path / "fixture/scenario")
    assert (output / "qualify.py").read_bytes() == qualify._QUALIFIER_SOURCE_BYTES
    assert json.loads((output / "request.json").read_bytes())["qualifier_sha256"] == hashlib.sha256(qualify._QUALIFIER_SOURCE_BYTES).hexdigest()


def test_real_qualifier_passes_cache_scope_to_owned_formal_commands(tmp_path, monkeypatch):
    """The real qualifier runs against synthetic Git/Docker delegates only."""
    from pathlib import Path
    from agent_memory_lab.implementations.execution import docker
    req = request(tmp_path / "qualifier-fixture")
    guard = replace(req.authoritative_guards[0], repository_test=RepositoryTestPlan(RepositoryTestRunner.SWEBENCH_PYTEST,
        ("test_guard.py::test_target",), ("test_guard.py::test_regression",)))
    full = scenario(req.scenario_bundle_root, repo="pytest")
    projection = replace(full, scenario_id=f"memory-probe-v1-{SCENARIO_ID}-seq-1",
        source_revision="memory-probe-v1:sha256:" + "d" * 64, coding_tasks=full.coding_tasks[:1],
        authoritative_guards=(guard,), evaluation_invocation_plan=EvaluationInvocationPlan.sequential((guard,)))
    route = SimpleNamespace(image=SimpleNamespace(image_reference="formal@" + FORMAL_IMAGE, image_content_id=FORMAL_IMAGE), resources=EvaluatorResourceProfile())
    catalog = SimpleNamespace(routes=(route,), content_sha256="c" * 64, evaluator_id="synthetic", configuration_sha256="d" * 64)
    runtime = SimpleNamespace(execution_environment_runtime=SimpleNamespace(construction_spec=SimpleNamespace(evaluator=SimpleNamespace(catalog=catalog))))
    monkeypatch.setattr(qualify, "load_probe_task", lambda *a: projection)
    monkeypatch.setattr(qualify, "load_frozen_learning_runtime", lambda: runtime)
    monkeypatch.setattr(qualify, "project_probe_catalog", lambda *a: catalog)
    class DistinctDocker(FakeDocker):
        def __call__(self, args, timeout):
            result = super().__call__(args, timeout)
            if args[1] == "create":
                ordinal = len([c for c in self.calls if c[1] == "create"])
                return subprocess.CompletedProcess(args, 0, f"{ordinal:064x}\n", "")
            return result
    monkeypatch.setattr(qualify, "_subprocess_runner", DistinctDocker())
    monkeypatch.setattr(docker, "stage_repository_test_candidate", lambda **kw: kw["candidate"])
    def git(args, **kw):
        assert args[0] == "git"
        if args[1] == "clone": Path(args[-1]).mkdir()
        return subprocess.CompletedProcess(args, 0, "", "")
    monkeypatch.setattr(qualify.subprocess, "run", git)
    local_scope = replace(scope(), agent_image_content_id=FORMAL_IMAGE)
    output = tmp_path / "actual-qualifier"
    result = qualify.qualify_task(SCENARIO_ID, "seq-1", output, scenario_root=req.scenario_bundle_root,
        evaluation_timeout_seconds=180, pytest_cache_execution_scope=local_scope)
    request_doc = json.loads((output / "request.json").read_bytes())
    assert request_doc["pytest_cache_execution_scope"] == result["pytest_cache_execution_scope"] == local_scope.metadata()
    assert len(result["owned_evaluator_cleanup"]) == 2
    assert all(row["pytest_cache_execution"]["outer_argv_observed"] for row in result["owned_evaluator_cleanup"])
    assert result["infrastructure_failure_reason"] is None
