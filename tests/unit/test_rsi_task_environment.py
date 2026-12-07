"""Diagnostic environment pins and opaque qualification stay outside prompts."""
from dataclasses import replace
import hashlib
import json
import subprocess
from pathlib import Path, PurePosixPath
from types import SimpleNamespace

import pytest

from agent_memory_lab.experiment_orchestrator.formal_admission import (
    FormalEvaluatorCatalog, FormalEvaluatorCatalogRoute,
)
from agent_memory_lab.models.evaluator_catalog import EvaluatorResourceProfile
from agent_memory_lab.models.evaluation import (
    EvaluationPartition, EvaluationPartitionStatus, EvaluationInvocation, EvaluationInvocationPlan,
)
from tests.unit.test_trusted_container_image_admission import FakeDockerRunner, _admit
from tests.unit.test_rsi_qualify import FakeDocker, _install_baseline_fixture
from tools.rsi_memory_study import task_environment as env, qualify


def _write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, sort_keys=True, indent=2) + "\n")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _pin(root, path):
    return {"path": path.relative_to(root).as_posix(), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def _record(root, destination, core, parent, image, projection, task_id, kind, **changes):
    destination.mkdir(parents=True)
    helper = b"trusted synthetic qualifier fixture\n"
    (destination / "qualify.py").write_bytes(helper)
    request = {
        "schema": "rsi-memory-v1.baseline-qualification/v1", "scenario_id": core["scenario_id"],
        "task_id": task_id, "projection_sha256": core["tasks"][task_id]["projection_sha256"],
        "revision": core["tasks"][task_id]["repository_revision"],
        "evaluator_catalog_sha256": env._sha(env._canonical(env._commitment(
            parent, core, task_id, projection, image.image_content_id))),
        "image_content_id": image.image_content_id, "provider_called": False,
        "qualification_kind": kind, "reference_content_exported": False,
        "qualifier_sha256": hashlib.sha256(helper).hexdigest(), "evaluation_timeout_seconds": 120,
    }
    request_sha = _write(destination / "request.json", request)
    result = {
        "schema": "rsi-memory-v1.baseline-result/v1", "scenario_id": core["scenario_id"],
        "task_id": task_id, "request_sha256": request_sha, "snapshot_sha256": "a" * 64,
        "partition_statuses": {EvaluationPartition.TARGET.value: "fail" if kind == "baseline" else "pass",
                               EvaluationPartition.REGRESSION.value: "pass"},
        "status": "completed", "infrastructure_failure_reason": None, "exception_type": None,
        "provider_called": False, "hidden_test_content_exported": False,
        "guard_assets_verified": True, "evaluator_containers_removed": True,
        "evaluator_quiescent": True, "owned_cleanup_proven": True, "snapshot_unchanged": True,
        "all_evaluators_network_none": True,
        "owned_evaluator_cleanup": [{"created": True, "removed": True, "network_none": True}],
        "elapsed_seconds": 1.0,
    }
    if kind == "reference":
        result.update(qualification_kind=kind, reference_content_exported=False, reference_candidate_removed=True)
    result.update(changes)
    _write(destination / "result.json", result)
    return _pin(root, destination / "result.json")


@pytest.fixture
def fixture(tmp_path, monkeypatch):
    image = _admit(tmp_path / "admitted", FakeDockerRunner())
    parent = FormalEvaluatorCatalog("parent", "c" * 64, "swebench", "d" * 64, (
        FormalEvaluatorCatalogRoute("parent-binding", "swe-context-sympy-10", ("f" * 40,),
                                    image, EvaluatorResourceProfile()),))
    monkeypatch.setattr(env, "_catalog", lambda: parent)
    monkeypatch.setattr(env, "_ROOT", tmp_path)
    monkeypatch.setattr(env, "probe_solver_admission_request", lambda path: SimpleNamespace(
        image_reference=image.image_reference))
    lock = tmp_path / "artifacts/environment/solver.lock.json"
    _write(lock, {"schema_version": "synthetic-fixture", "image_reference": image.image_reference,
                  "image_content_id": image.image_content_id})
    scenario_root = "benchmarks/scenario"
    _write(tmp_path / scenario_root / "scenario.yaml", {"scenario": "example"})
    secret = tmp_path / scenario_root / "private/guard.bin"
    secret.parent.mkdir()
    secret.write_bytes(b"private sentinel never exported")
    tasks = ["exp-one", "rel-two"]
    projections = {}
    for i, task_id in enumerate(tasks):
        projections[task_id] = SimpleNamespace(
            digest=str(i + 1) * 64, scenario_id="memory-probe-v1-example-" + task_id,
            coding_tasks=(SimpleNamespace(coding_task_id=task_id, repository_source=SimpleNamespace(
                revision=str(i + 1) * 40, upstream_revision=str(i + 3) * 40)),))
    monkeypatch.setattr(env, "load_repository_scenario", lambda path: SimpleNamespace(
        scenario_id="example", code_state_policy=SimpleNamespace(value="reset"),
        coding_tasks=tuple(SimpleNamespace(coding_task_id=k) for k in tasks)))
    monkeypatch.setattr(env, "load_probe_task", lambda path, task_id: projections[task_id])
    monkeypatch.setattr(env, "probe_task_content_sha256", lambda projection: projection.digest)
    recipe = env.make_recipe(tmp_path, scenario_id="example", scenario_root=scenario_root,
                             solver_lock_path=lock.relative_to(tmp_path).as_posix())
    core = {k: recipe[k] for k in env._CORE_KEYS}
    quals = {task_id: {kind: _record(tmp_path, tmp_path / "artifacts/qualification" / task_id / kind,
                core, parent, image, projections[task_id], task_id, kind)
                for kind in ("baseline", "reference")} for task_id in tasks}
    manifest = {"schema": env.MANIFEST_SCHEMA, **core, "qualifications": quals}
    path = tmp_path / "artifacts/environment/manifest.json"
    _write(path, manifest)
    return SimpleNamespace(root=tmp_path, image=image, parent=parent, core=core, recipe=recipe,
                           projections=projections, manifest=manifest, path=path, pin=_pin(tmp_path, path),
                           lock=lock, secret=secret)


def test_full_proof_is_stable_across_source_and_target_assignment_subsets(fixture):
    f = fixture
    source = env.verify_task_environment(f.root, f.pin, expected_scenario_id="example",
                                        expected_task_ids=("exp-one",))
    target = env.verify_task_environment(f.root, f.pin, expected_scenario_id="example",
                                        expected_task_ids=("rel-two",))
    assert source == target
    assert source["solver_lock_path"] == "artifacts/environment/solver.lock.json"
    assert set(source["qualifications"]) == {"exp-one", "rel-two"}
    assert "private sentinel" not in json.dumps(source)


@pytest.mark.parametrize("scenario,tasks", [("wrong", ()), ("example", ("unknown",))])
def test_assignment_not_covered_by_manifest_fails(fixture, scenario, tasks):
    with pytest.raises(env.TaskEnvironmentError, match="assignments"):
        env.verify_task_environment(fixture.root, fixture.pin, expected_scenario_id=scenario,
                                    expected_task_ids=tasks)


@pytest.mark.parametrize("field,value", [
    ("guard_assets_verified", False), ("owned_cleanup_proven", False),
    ("snapshot_unchanged", False), ("all_evaluators_network_none", False),
    ("provider_called", True), ("status", "infrastructure_failed"),
    ("partition_statuses", {"target": "pass", "regression": "pass"}),
])
def test_bad_qualification_cannot_be_admitted_even_after_outer_pin_update(fixture, field, value):
    f = fixture
    pin = f.manifest["qualifications"]["exp-one"]["baseline"]
    path = f.root / pin["path"]
    result = json.loads(path.read_bytes())
    result[field] = value
    pin["sha256"] = _write(path, result)
    _write(f.path, f.manifest)
    with pytest.raises(env.TaskEnvironmentError):
        env.verify_task_environment(f.root, _pin(f.root, f.path))


def test_reference_candidate_must_be_removed(fixture):
    f = fixture
    reference = f.root / f.manifest["qualifications"]["rel-two"]["reference"]["path"]
    (reference.parent / "candidate").mkdir()
    with pytest.raises(env.TaskEnvironmentError, match="private candidate"):
        env.verify_task_environment(f.root, f.pin)


@pytest.mark.parametrize("which", ["lock", "qualifier", "request", "manifest"])
def test_tampered_raw_bytes_fail_original_pin(fixture, which):
    f = fixture
    q = f.root / f.manifest["qualifications"]["exp-one"]["baseline"]["path"]
    path = {"lock": f.lock, "qualifier": q.parent / "qualify.py",
            "request": q.parent / "request.json", "manifest": f.path}[which]
    path.write_bytes(path.read_bytes() + b"\n")
    with pytest.raises(env.TaskEnvironmentError):
        env.verify_task_environment(f.root, f.pin)


def test_symlink_and_traversal_paths_are_rejected(fixture):
    f = fixture
    link = f.root / "artifacts/environment/link.json"
    link.symlink_to(f.path)
    with pytest.raises(Exception):
        env.verify_task_environment(f.root, {"path": link.relative_to(f.root).as_posix(),
                                            "sha256": f.pin["sha256"]})
    with pytest.raises(env.TaskEnvironmentError):
        env.verify_task_environment(f.root, {"path": "artifacts/../manifest.json", "sha256": "a" * 64})


def _bind(f):
    output = f.root / "campaign"
    output.mkdir()
    (output / "solver-image.lock.json").write_bytes(f.lock.read_bytes())
    study = SimpleNamespace(image_id=f.image.image_content_id,
        backend=SimpleNamespace(agent_runtime=SimpleNamespace(image=f.image),
            spec=SimpleNamespace(evaluator=SimpleNamespace(catalog=f.parent))))
    config = {"task_environment": f.pin, "cells": [{"task_id": "exp-one"}]}
    proof = env.verify_task_environment(f.root, f.pin)
    guard, digest = env.bind_environment(study, output, config, proof)
    return output, study, config, proof, guard, digest


def test_runtime_binding_uses_exact_solver_image_and_new_semantic_commitment(fixture):
    output, study, config, proof, guard, digest = _bind(fixture)
    loader, builder = study.backend.scenario_loader, study.backend.catalog_builder
    task = loader(study.backend.scenario_store / "example", "exp-one")
    catalog = builder(fixture.parent, "example", task)
    assert catalog.routes[0].image is fixture.image
    assert catalog.routes[0].repository_revisions == ("1" * 40,)
    assert catalog.routes[0].scenario_id == task.scenario_id
    assert catalog.content_sha256 != fixture.parent.content_sha256
    assert study.backend.public_solver_hint == env.PUBLIC_SOLVER_HINT
    assert "python -m pytest" in study.backend.public_solver_hint
    assert "python3.9" not in study.backend.public_solver_hint
    assert digest == hashlib.sha256((output / "task-environment-admission.json").read_bytes()).hexdigest()
    guard()
    with pytest.raises(env.TaskEnvironmentError):
        loader(study.backend.scenario_store / "wrong", "exp-one")


@pytest.mark.parametrize("mutation", ["archive", "config", "image", "loader", "scenario", "parent", "public_hint"])
def test_per_cell_guard_detects_frozen_binding_mutation(fixture, mutation):
    f = fixture
    output, study, config, proof, guard, _ = _bind(f)
    if mutation == "archive":
        path = output / "task-environment/environment-manifest.json"
        path.write_bytes(path.read_bytes() + b"\n")
    elif mutation == "config":
        config["new"] = True
    elif mutation == "image":
        study.backend.agent_runtime = SimpleNamespace(image=object())
    elif mutation == "loader":
        study.backend.scenario_loader = lambda *args: f.projections["exp-one"]
    elif mutation == "scenario":
        f.secret.write_bytes(b"changed private bytes")
    elif mutation == "parent":
        study.backend.spec.evaluator.catalog = replace(f.parent, content_sha256="e" * 64)
    elif mutation == "public_hint":
        study.backend.public_solver_hint = "Use an unqualified interpreter"
    with pytest.raises(env.TaskEnvironmentError):
        guard()


def test_qualify_orchestrates_every_task_and_mode_before_final_manifest(fixture, monkeypatch):
    f = fixture
    recipe = f.root / "artifacts/environment/recipe.json"
    _write(recipe, f.recipe)
    monkeypatch.setattr(env, "admit_probe_solver_image", lambda *args, **kwargs: f.image)
    calls = []
    def run(scenario_id, task_id, output, **kwargs):
        kind = "reference" if kwargs["reference_smoke"] else "baseline"
        calls.append((task_id, kind, kwargs["evaluation_timeout_seconds"]))
        pin = _record(f.root, output, f.core, f.parent, f.image, f.projections[task_id], task_id, kind)
        return json.loads((f.root / pin["path"]).read_bytes())
    monkeypatch.setattr(qualify, "qualify_task", run)
    path = env.qualify_environment(f.root, _pin(f.root, recipe), f.root / "fresh-qualification")
    assert calls == [("exp-one", "baseline", 120), ("exp-one", "reference", 120),
                     ("rel-two", "baseline", 120), ("rel-two", "reference", 120)]
    assert env.verify_task_environment(f.root, _pin(f.root, path))["core"] == f.core


def test_qualification_stops_at_ceiling_and_retains_failure_without_manifest(fixture, monkeypatch):
    f = fixture
    recipe = f.root / "artifacts/environment/recipe.json"
    _write(recipe, f.recipe)
    monkeypatch.setattr(env, "admit_probe_solver_image", lambda *args, **kwargs: f.image)
    calls = []
    def run(scenario_id, task_id, output, **kwargs):
        calls.append(task_id)
        output.mkdir(parents=True)
        _write(output / "result.json", {"partition_statuses": {"target": "pass", "regression": "pass"}})
        return json.loads((output / "result.json").read_bytes())
    monkeypatch.setattr(qualify, "qualify_task", run)
    output = f.root / "ceiling"
    with pytest.raises(env.TaskEnvironmentError, match="verdict"):
        env.qualify_environment(f.root, _pin(f.root, recipe), output)
    assert calls == ["exp-one"]
    assert (output / "exp-one-baseline/result.json").exists()
    assert not (output / "environment-manifest.json").exists()


def test_opaque_reference_qualification_exports_no_solution_and_removes_candidate(tmp_path, monkeypatch):
    class NativePartitionDocker(FakeDocker):
        def __call__(self, arguments, timeout):
            result = super().__call__(arguments, timeout)
            if arguments[1] == "create":
                # Each native target/regression invocation owns a fresh ID.
                name = arguments[arguments.index("--name") + 1]
                return subprocess.CompletedProcess(arguments, 0, hashlib.sha256(name.encode()).hexdigest() + "\n", "")
            return result
    docker = NativePartitionDocker()
    _install_baseline_fixture(monkeypatch, tmp_path, docker)
    scenario = qualify.load_probe_task(tmp_path / "fixture", "task")
    guard = scenario.guards_for_task(1)[0]
    invocation_plan = EvaluationInvocationPlan(
        invocations=tuple(EvaluationInvocation(
            "guard:" + guard.guard_id + ":" + partition.value,
            guard.guard_id, guard.visibility, position, partition=partition)
            for position, partition in enumerate((EvaluationPartition.TARGET, EvaluationPartition.REGRESSION), 1)),
        required_partitions=frozenset({guard.visibility}))
    scenario.learning_evaluation_invocation_plan_for_task = lambda position: invocation_plan
    secret = "private reference sentinel"
    monkeypatch.setattr(qualify.ReferenceSolutionAgent, "_load_solution",
        lambda self, task_id: ((PurePosixPath("package/code.py"), secret),))
    result = qualify.qualify_task("scenario", "task", tmp_path / "reference",
                                  scenario_root=tmp_path / "fixture", reference_smoke=True)
    assert result["reference_candidate_removed"] is True
    assert result["qualification_kind"] == "reference"
    assert result["partition_statuses"] == {
        EvaluationPartition.TARGET.value: EvaluationPartitionStatus.PASS.value,
        EvaluationPartition.REGRESSION.value: EvaluationPartitionStatus.PASS.value}
    # Exercise the actual qualifier's serialized result, rather than an
    # invented fixture label which once concealed target/targeted mismatch.
    assert env._expected_verdicts("reference") == result["partition_statuses"]
    assert env._expected_verdicts("baseline") == {"target": "fail", "regression": "pass"}
    assert not (tmp_path / "reference/candidate").exists()
    assert secret not in (tmp_path / "reference/result.json").read_text()
    assert secret not in (tmp_path / "reference/request.json").read_text()


def test_opaque_reference_traversal_cannot_write_outside_owned_candidate(tmp_path, monkeypatch):
    docker = FakeDocker()
    _install_baseline_fixture(monkeypatch, tmp_path, docker)
    monkeypatch.setattr(qualify.ReferenceSolutionAgent, "_load_solution",
        lambda self, task_id: ((PurePosixPath("../../escaped.py"), "private sentinel"),))
    with pytest.raises(RuntimeError, match="baseline qualification"):
        qualify.qualify_task("scenario", "task", tmp_path / "reference",
                              scenario_root=tmp_path / "fixture", reference_smoke=True)
    assert not (tmp_path / "escaped.py").exists()
    assert "private sentinel" not in (tmp_path / "reference/result.json").read_text()
