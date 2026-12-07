"""Authored source packaging preserves lineage and keeps old tests as regressions."""

from dataclasses import dataclass, replace
from pathlib import Path
from types import SimpleNamespace
import json
import subprocess

import pytest
import yaml

from agent_memory_lab.execution.learning_production_source import candidate_tree_sha256
from agent_memory_lab.models.evaluator_catalog import EvaluatorResourceProfile
from tests.unit.test_rsi_source_evidence import source, _write
from tools.rsi_memory_study import equality_curriculum as curriculum


@pytest.fixture
def parent(source, tmp_path, monkeypatch):
    root, cell, work, card, request_hash = source
    monkeypatch.setattr(curriculum, "ROOT", tmp_path)
    monkeypatch.setattr(curriculum, "_SOURCE", (cell["scenario_id"], cell["task_id"]))
    monkeypatch.setattr(curriculum, "_ALLOWLIST", ("package/core.py",))
    package = curriculum.source_evidence.PUBLIC_SCENARIO_ROOT / cell["scenario_id"]
    manifest_path = package / "scenario.yaml"
    manifest = yaml.safe_load(manifest_path.read_text())
    manifest["coding_tasks"][0]["position"] = 1
    opaque = (b"diff --git a/tests/test_opaque.py b/tests/test_opaque.py\nnew file mode 100644\n"
              b"--- /dev/null\n+++ b/tests/test_opaque.py\n@@ -0,0 +1,4 @@\n"
              b"+def test_original_fix():\n+    assert True\n+def test_original_preserve():\n+    assert True\n")
    patch_path = package / "private/hidden_tests/original.patch"
    patch_path.parent.mkdir(parents=True)
    patch_path.write_bytes(opaque)
    manifest["authoritative_guards"] = [{"active_task_positions": [1], "role": "both",
        "source_path": "private/hidden_tests/original.patch", "content_sha256": curriculum.safe._sha(opaque),
        "repository_test": {"runner": "swebench_pytest",
            "fail_to_pass": ["tests/test_opaque.py::test_original_fix"],
            "pass_to_pass": ["tests/test_opaque.py::test_original_preserve"]}}]
    manifest_path.write_text(yaml.safe_dump(manifest))
    catalog = {"evaluator": {"evaluator_id": "swebench", "configuration_sha256": "c" * 64},
        "bindings": [{"binding_id": "fixture", "scenario_id": cell["scenario_id"],
            "repository_revisions": ["1" * 40], "image_reference": "fixture@sha256:" + "e" * 64,
            "image_content_id": "sha256:" + "e" * 64,
            "resources": {"memory": "512m", "tmpfs_size": "64m", "pids_limit": 128}}]}
    catalog_path = tmp_path / "catalog.yaml"
    catalog_path.write_text(yaml.safe_dump(catalog))
    telemetry = json.loads((work / "telemetry.json").read_text())
    kwargs = dict(curriculum_id="unit-equality-v1", expected_request_sha256=request_hash,
        expected_memory_sha256=card.content_sha256,
        expected_final_tree_sha256=telemetry["attempts"][-1]["candidate_snapshot_sha256"],
        original_catalog_path=catalog_path)
    return root, cell, work, kwargs, opaque


def _build(parent, **changes):
    root, cell, _, kwargs, _ = parent
    return curriculum.build_equality_curriculum(root, cell, **{**kwargs, **changes})


def test_builds_distinct_immutable_source_without_target_or_reference_material(parent):
    root, cell, work, _, opaque = parent
    original_hash = candidate_tree_sha256(work / "private-candidate-snapshots/position-1/attempt-2")
    result = _build(parent)
    output = Path(result["root"])
    scenario, requirements = curriculum.verify_curriculum_package(output, result["package_seal_sha256"])
    assert scenario.scenario_id != cell["scenario_id"] and scenario.coding_tasks[0].reference_solution_path is None
    assert result["admission_status"] == "not_yet_qualified"
    assert requirements["parent_scenario_id"] == cell["scenario_id"]
    assert requirements["repository_revision"] == scenario.coding_tasks[0].repository_source.revision
    guard = scenario.authoritative_guards[0]
    assert tuple(guard.repository_test.fail_to_pass) == curriculum.TARGET_TESTS
    assert list(guard.repository_test.pass_to_pass) == [
        "tests/test_opaque.py::test_original_fix", "tests/test_opaque.py::test_original_preserve", *curriculum.CONTROL_TESTS]
    combined = (output / "scenario/private/hidden_tests/equality-curriculum-v2.patch").read_bytes()
    assert combined.startswith(opaque) and combined.endswith(curriculum._authored_patch())
    specification = scenario.coding_tasks[0].specification
    assert "Public source issue" in specification and "Additional authored equality contract" in specification
    for forbidden in ("rel-21309", "rel-9384", "is_ge", "is_le", "is_gt", "is_lt", "CARD_PROSE_MUST_NOT_BE_EXPORTED"):
        assert forbidden not in specification
        assert forbidden not in curriculum.AUTHORED_TESTS
    lineage = json.loads((output / "lineage.json").read_text())
    assert lineage["parent_final_tree_sha256"] == original_hash
    assert lineage["source_changed_paths"] == ["package/core.py"]
    assert lineage["nonproduction_source_changes"] == [] and lineage["reconstructed_matches_filtered_final"] is True
    assert lineage["original_score_unchanged"] and not lineage["reference_solution_used"]
    assert candidate_tree_sha256(work / "private-candidate-snapshots/position-1/attempt-2") == original_hash
    with pytest.raises(curriculum.CurriculumError, match="already exists"):
        _build(parent)


def test_public_contract_and_authored_controls_preserve_insufficient_assumptions():
    assert "Q.eq(x, y) | Q.eq(x, 0)" in curriculum.CONTRACT
    assert "Q.real(x), Q.eq(x, 0)" in curriculum.CONTRACT
    assert "test_unknown_assumption_controls" in curriculum.AUTHORED_TESTS
    assert "Q.eq(x, y) | Q.eq(x, S.Zero)" in curriculum.AUTHORED_TESTS
    assert curriculum.CONTROL_TESTS[-1].endswith("::test_unknown_assumption_controls")


@pytest.mark.parametrize("field", ["expected_request_sha256", "expected_memory_sha256", "expected_final_tree_sha256"])
def test_caller_source_commitments_are_checked_before_new_package(parent, field):
    with pytest.raises((curriculum.CurriculumError, curriculum.source_evidence.SourceEvidenceError)):
        _build(parent, **{field: "0" * 64})
    assert not (curriculum.ROOT / "artifacts/rsi-memory-v1/curriculum/unit-equality-v1").exists()


def test_rejects_source_test_or_debug_modifications_even_with_valid_recorded_snapshots(parent):
    _, _, work, kwargs, _ = parent
    snapshots = work / "private-candidate-snapshots/position-1"
    for name in ("attempt-2", "capture-after"):
        (snapshots / name / "tests/untrusted_debug.py").write_text("PRIVATE_MODEL_TEST = True\n")
    new_hash = candidate_tree_sha256(snapshots / "attempt-2")
    path = work / "telemetry.json"
    telemetry = json.loads(path.read_text())
    telemetry["attempts"][-1].update(candidate_snapshot_sha256=new_hash, evaluated_snapshot_sha256=new_hash)
    _write(path, telemetry)
    with pytest.raises(curriculum.CurriculumError, match="nonproduction"):
        _build(parent, expected_final_tree_sha256=new_hash)
    rejection = json.loads((curriculum.ROOT / "artifacts/rsi-memory-v1/curriculum" /
                            kwargs["curriculum_id"] / "build-result.json").read_text())
    assert rejection["rejected_paths"] == ["tests/untrusted_debug.py"]
    assert rejection["provider_called"] is False


def test_seed_excludes_tool_cache_trees_and_never_imports_them(tmp_path):
    source = tmp_path / "seed"
    (source / "package").mkdir(parents=True)
    (source / "package/core.py").write_text("value = 1\n")
    (source / ".git").mkdir()
    (source / ".git/private").write_text("PRIVATE_CACHE")
    (source / "package/__pycache__").mkdir()
    (source / "package/__pycache__/private.pyc").write_bytes(b"PRIVATE_CACHE")
    target = tmp_path / "copy"
    omitted = curriculum._copy_seed(source, target)
    assert set(omitted) == {".git", "package/__pycache__"}
    assert list(p.relative_to(target).as_posix() for p in target.rglob("*") if p.is_file()) == ["package/core.py"]


def test_package_mutation_is_rejected_before_evaluation(parent, monkeypatch):
    result = _build(parent)
    output = Path(result["root"])
    (output / "scenario/public/coding_tasks" / (curriculum.TASK_ID + ".md")).write_text("changed")
    monkeypatch.setattr(curriculum, "load_frozen_learning_runtime", lambda: pytest.fail("runtime admitted"))
    with pytest.raises(curriculum.CurriculumError, match="sealed file changed"):
        curriculum.qualify_equality_curriculum(output, expected_seal_sha256=result["package_seal_sha256"])


@pytest.fixture
def package_binding(parent, tmp_path, monkeypatch):
    """The pure admission verifier has its own tests; exercise runtime binding after admission."""
    from tools.rsi_memory_study import run_stage
    result = _build(parent)
    package = Path(result["root"])
    qualification = package / "qualification/result.json"
    qualification.parent.mkdir()
    qualification.write_bytes(b'{"fixture_admission": true}\n')
    requirements = result["catalog_binding_requirements"]
    proof = {"scenario_id": result["scenario_id"], "task_id": result["task_id"],
             "qualification_result_sha256": curriculum.safe._sha(qualification.read_bytes())}
    config = {"source_package": {"root": package.relative_to(tmp_path).as_posix(),
                                  "seal_sha256": result["package_seal_sha256"]}}
    monkeypatch.setattr(run_stage, "ROOT", tmp_path)
    monkeypatch.setattr(run_stage, "source_package_proof", lambda value: proof)
    @dataclass(frozen=True)
    class Route:
        binding_id: str
        scenario_id: str
        repository_revisions: tuple
        image: object
        resources: object
    @dataclass(frozen=True)
    class Catalog:
        catalog_id: str
        content_sha256: str
        evaluator_id: str
        configuration_sha256: str
        routes: tuple
    route = Route(requirements["parent_binding_id"], requirements["parent_scenario_id"],
        (requirements["parent_repository_revision"],), SimpleNamespace(
            image_reference=requirements["image_reference"], image_content_id=requirements["image_content_id"]),
        EvaluatorResourceProfile(**requirements["resources"]))
    catalog = Catalog("parent", requirements["parent_catalog_sha256"], requirements["evaluator_id"],
                      requirements["evaluator_configuration_sha256"], (route,))
    policy = object()
    study = SimpleNamespace(backend=SimpleNamespace(spec=SimpleNamespace(evaluator=SimpleNamespace(catalog=catalog)),
                                                   profile=policy))
    output = tmp_path / "stage"
    output.mkdir()
    return run_stage, study, output, config, proof, result, policy


def test_authored_binding_reuses_fixed_route_and_freezes_an_independent_projection(package_binding):
    run_stage, study, output, config, proof, result, policy = package_binding
    parent_catalog = study.backend.spec.evaluator.catalog
    guard, admission_hash = run_stage.bind_source_package(study, output, config, proof)
    guard()
    backend = study.backend
    task = backend.scenario_loader(backend.scenario_store / proof["scenario_id"], proof["task_id"])
    catalog = backend.catalog_builder(parent_catalog, proof["scenario_id"], task)
    assert backend.profile is policy and backend.spec.evaluator.catalog is parent_catalog
    assert task.bundle_root == output / "source-package/scenario"
    assert task.coding_tasks[0].repository_source.revision == result["repository_revision"]
    assert catalog.content_sha256 != parent_catalog.content_sha256
    assert catalog.routes[0].scenario_id == task.scenario_id
    assert catalog.routes[0].repository_revisions == (result["repository_revision"],)
    assert catalog.routes[0].image is parent_catalog.routes[0].image
    assert catalog.routes[0].resources is parent_catalog.routes[0].resources
    assert admission_hash == curriculum.safe._sha((output / "source-package-admission.json").read_bytes())
    assert json.loads((output / "source-package-admission.json").read_bytes()) == proof
    with pytest.raises(ValueError, match="another task"):
        backend.scenario_loader(backend.scenario_store / proof["scenario_id"], "other-task")
    with pytest.raises(ValueError, match="parent catalog"):
        backend.catalog_builder(parent_catalog, "other-scenario", task)


@pytest.mark.parametrize("change", ["archive", "qualification", "admission", "loader", "catalog", "image", "resources", "evaluator", "profile_source"])
def test_authored_binding_rejects_archive_admission_or_route_drift(package_binding, change):
    run_stage, study, output, config, proof, result, _ = package_binding
    guard, _ = run_stage.bind_source_package(study, output, config, proof)
    backend = study.backend
    catalog = backend.spec.evaluator.catalog
    route = catalog.routes[0]
    if change == "archive":
        (output / "source-package/scenario/scenario.yaml").write_bytes(b"changed")
    elif change == "qualification":
        (output / "source-package/qualification/result.json").write_bytes(b"changed")
    elif change == "admission":
        (output / "source-package-admission.json").write_bytes(b"changed")
    elif change == "loader":
        backend.scenario_loader = lambda *args: None
    elif change == "catalog":
        backend.catalog_builder = lambda *args: None
    elif change == "image":
        backend.spec.evaluator.catalog = replace(catalog, routes=(replace(route,
            image=SimpleNamespace(image_reference="different", image_content_id="sha256:" + "d" * 64)),))
    elif change == "resources":
        backend.spec.evaluator.catalog = replace(catalog, routes=(replace(route,
            resources=EvaluatorResourceProfile(memory="1g")),))
    elif change == "evaluator":
        backend.spec.evaluator.catalog = replace(catalog, evaluator_id="different")
    else:
        proof["qualification_result_sha256"] = "0" * 64
    with pytest.raises(ValueError):
        guard()


def test_authored_source_orchestration_seals_package_before_the_only_source_cell(package_binding, monkeypatch):
    import copy
    import time
    run_stage, bound, _, package_config, proof, _, _ = package_binding
    root = run_stage.ROOT
    config = dict(schema="rsi-memory-v1.stage-config/v1", stage="stage1-authored-source-unit",
        output="artifacts/rsi-memory-v1/calibration/authored-source-unit", source_seconds=300,
        reader_seconds=300, source_attempts=2, evaluation_seconds=120,
        purpose="Isolated authored source integration without a provider", **package_config,
        cells=[dict(cell_id="source-only", scenario_id=proof["scenario_id"], task_id=proof["task_id"],
                    family="authored", role="source", arm="source", repetition=1)])
    declaration = root / "artifacts/rsi-memory-v1/discovery/task-candidates.json"
    declaration.parent.mkdir(parents=True)
    declaration.write_bytes(b'{"harness_only": true}\n')
    profile = SimpleNamespace(profile_content_sha256="1" * 64,
        attempt_gateway_policy=SimpleNamespace(canonical_bytes=b"{}", canonical_sha256="2" * 64))
    resolution = SimpleNamespace(gateway_profile=profile, metadata=lambda: {"offline_test": True})
    monkeypatch.setattr(run_stage, "build_rsi_profile", lambda *a, **kw: resolution)
    implementation = {"offline_test": True}
    monkeypatch.setattr(run_stage, "_implementation_manifest", lambda: implementation)
    called = []
    frozen = []
    @dataclass
    class Plan:
        source_effort: str = "low"
        capture_timeout_seconds: int = 90
        total_wall_seconds: int = 21600
    class OfflineStudy:
        def __init__(self, output, **kwargs):
            self.output, self.started, self.plan = output, time.monotonic(), Plan()
            self.encode = lambda text: list(text.encode())
            self.backend = SimpleNamespace(spec=bound.backend.spec,
                profile=kwargs["profile_transform"](profile))
        def freeze_stage(self, stage, assignments, *, notes):
            assert self.backend.scenario_loader(self.backend.scenario_store / proof["scenario_id"],
                                               proof["task_id"]).bundle_root == self.output / "source-package/scenario"
            frozen.append((copy.deepcopy(assignments), copy.deepcopy(notes)))
            directory = self.output / stage
            directory.mkdir()
            (directory / "implementation.json").write_text(json.dumps(implementation))
        def execute(self, stage, row, *, source, card, body, delivery):
            assert source is True and card is body is delivery is None
            assert self.backend.profile is profile
            called.append(row["cell_id"])
            (self.output / "cells.json").write_text(json.dumps([{"cell_id": row["cell_id"]}]))
            return {}, None
    monkeypatch.setattr(run_stage, "Study", OfflineStudy)
    path = root / "authored-config.json"
    path.write_text(json.dumps(config))
    terminal = run_stage.run_stage(path)
    assert terminal["status"] == "finished" and terminal["completed_cells"] == terminal["recorded_cells"] == 1
    assert called == ["source-only"] and len(frozen) == 1
    output = root / config["output"]
    assert frozen[0][1]["source_package_admission_sha256"] == curriculum.safe._sha(
        (output / "source-package-admission.json").read_bytes())
    assert json.loads((output / "source-package-admission.json").read_bytes()) == proof
    assert set(json.loads((output / "request-seal.json").read_bytes())["execution_helpers"]) == {
        "run_stage.py", "profiles.py", "diagnostics.py", "source_evidence.py", "source_trace.py",
        "mechanisms.py", "equality_curriculum.py"}


@pytest.mark.parametrize("target_status,cleanup_ok,expected", [("fail", True, "admitted"), ("pass", True, "rejected"), ("fail", False, "rejected")])
def test_baseline_admission_requires_new_failure_old_regression_success_and_owned_cleanup(
    parent, monkeypatch, target_status, cleanup_ok, expected,
):
    result = _build(parent)
    output = Path(result["root"])
    requirements = result["catalog_binding_requirements"]
    resources = EvaluatorResourceProfile()
    route = SimpleNamespace(binding_id=requirements["parent_binding_id"], scenario_id=requirements["parent_scenario_id"],
        repository_revisions=(requirements["parent_repository_revision"],), resources=resources,
        image=SimpleNamespace(image_reference=requirements["image_reference"], image_content_id=requirements["image_content_id"]))
    catalog = SimpleNamespace(content_sha256=requirements["parent_catalog_sha256"], routes=(route,), evaluator_id="swebench", configuration_sha256="c" * 64)
    monkeypatch.setattr(curriculum, "load_frozen_learning_runtime", lambda: SimpleNamespace(
        execution_environment_runtime=SimpleNamespace(construction_spec=SimpleNamespace(evaluator=SimpleNamespace(catalog=catalog)))))
    def docker(arguments, timeout):
        if arguments[1] == "create":return subprocess.CompletedProcess(arguments, 0, "a" * 64 + "\n", "")
        assert arguments[1] == "rm"
        return subprocess.CompletedProcess(arguments, 0 if cleanup_ok else 1, "", "")
    monkeypatch.setattr(curriculum, "_subprocess_runner", docker)
    class Environment:
        learning_evaluation_quiescent = True
        def __init__(self, **kwargs):self.runner=kwargs["command_runner"]
        def run_evaluation_phase(self, request):
            assert request.repository_source.revision == requirements["repository_revision"]
            self.runner(("docker", "create", "--name", "agent-memory-lab-evaluator-" + "f" * 32,
                         "--network", "none", "fixture"), 1)
            return SimpleNamespace(result=SimpleNamespace(infrastructure_failure_reason=None,
                guard_assets_verified=True, evaluator_containers_removed=True,
                private_result=SimpleNamespace(snapshot=SimpleNamespace(observations=()))))
    monkeypatch.setattr(curriculum, "DockerExecutionEnvironment", Environment)
    monkeypatch.setattr(curriculum, "validate_evaluation_result_for_request", lambda *args: None)
    monkeypatch.setattr(curriculum, "derive_evaluation_partition_verdicts", lambda observations: [
        SimpleNamespace(partition=SimpleNamespace(value="target"), status=SimpleNamespace(value=target_status)),
        SimpleNamespace(partition=SimpleNamespace(value="regression"), status=SimpleNamespace(value="pass"))])
    admission = curriculum.qualify_equality_curriculum(output, expected_seal_sha256=result["package_seal_sha256"])
    assert admission["status"] == expected
    assert admission["owned_cleanup_proven"] is cleanup_ok
    assert admission["snapshot_unchanged"] is True
    assert not admission["provider_called"]
