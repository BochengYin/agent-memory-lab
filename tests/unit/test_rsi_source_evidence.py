from __future__ import annotations

import hashlib
import json
from pathlib import Path
import shutil
from dataclasses import replace

import pytest
import yaml

from agent_memory_lab.execution.learning_production_source import candidate_tree_sha256
from agent_memory_lab.experiment_orchestrator.memory_probe_memory import write_memory_card
from agent_memory_lab.experiment_orchestrator.memory_probe_writer import source_evidence_bytes
from tests.unit.test_memory_probe_memory import _card
from tools.rsi_memory_study import source_evidence as evidence


def _write(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value))


@pytest.fixture
def source(tmp_path, monkeypatch):
    root = tmp_path / "study"
    root.mkdir()
    requested = dict(cell_id="source-new", scenario_id="new-real-repo", task_id="exp-111",
                     family="new-family", role="source", arm="source", repetition=1)
    cell = dict(**requested, dataset="rsi-development", stage="stage1-source", run_id="run-one",
                source=True, status="completed", target_pass=True, regression_pass=True,
                cleanup_proven=True, memory_file="stage1-source/memories/source-new.json")
    _write(root / "cells.json", [cell])
    request = dict(schema="rsi-memory-v1.stage-config/v1", stage=cell["stage"],
                   output="artifacts/rsi-memory-v1/fixture", source_seconds=300, reader_seconds=300,
                   source_attempts=2, evaluation_seconds=120, cells=[requested],
                   purpose="UNRELATED_TARGET_METADATA_MUST_NOT_BE_EXPORTED")
    _write(root / "request.json", request)
    runner, diagnostic = b"# frozen runner\n", b"# frozen diagnostics\n"
    (root / "run_stage.py").write_bytes(runner)
    (root / "diagnostics.py").write_bytes(diagnostic)
    request_hash = evidence.safe._sha(evidence.safe._canonical(request))
    runner_hash = hashlib.sha256(runner).hexdigest()
    _write(root / "request-seal.json", dict(request_sha256=request_hash,
           runner_sha256=runner_hash, diagnostics_sha256=hashlib.sha256(diagnostic).hexdigest()))
    projected = "memory-probe-v1-new-real-repo-exp-111"
    revision = "memory-probe-v1:sha256:" + "d" * 64
    commitment = dict(evaluator_id="isolated-fixture", evaluator_configuration_sha256="c" * 64)
    config = dict(schema="memory-probe-v2.stage/v1", stage=cell["stage"], success_capture=True,
                  assignments=[{**requested, "dataset": "rsi-development"}],
                  notes=dict(request_sha256=request_hash, runner_sha256=runner_hash),
                  budget=dict(source_timeout_seconds=300, reader_timeout_seconds=300,
                              source_max_attempts=2, evaluation_timeout_seconds=120),
                  image="sha256:" + "f" * 64,
                  task_commitments={"new-real-repo/exp-111":
                                    dict(projection_sha256="a" * 64, catalog_sha256="b" * 64)})
    _write(root / cell["stage"] / "plan.json",
           dict(config=config, sha256=evidence.safe._sha(evidence.safe._canonical(config))))
    work = root / cell["stage"] / "work" / cell["cell_id"]
    snapshots = work / "private-candidate-snapshots/position-1"
    baseline = snapshots / "task-entry"
    for relative, body in {
        "package/core.py": "def convert(value):\n    return value\n",
        "package/excluded.py": "EXCLUDED_PRODUCTION_MUST_NOT_BE_EXPORTED = True\n",
        "tests/test_example.py": "TEST_BODY_MUST_NOT_BE_EXPORTED = True\n",
        "private/note.py": "PRIVATE_BODY_MUST_NOT_BE_EXPORTED = True\n",
    }.items():
        path = baseline / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body)
    previous = candidate_tree_sha256(baseline)
    attempts = []
    for number in (1, 2):
        candidate = snapshots / f"attempt-{number}"
        shutil.copytree(baseline, candidate)
        (candidate / "package/core.py").write_text(f"def convert(value):\n    return value / {number}\n")
        digest = candidate_tree_sha256(candidate)
        attempts.append(dict(attempt_id=f"run-one-attempt-{number}", agent_session_id="session-one",
                             candidate_snapshot_sha256=digest, evaluated_snapshot_sha256=digest,
                             delta_base_tree_sha256=previous, evaluation_semantic_commitment=commitment,
                             evaluation_id=f"candidate:run-one:task-1:attempt-{number}:evaluation:evidence",
                             target_passed=number == 2, regression_passed=True,
                             infrastructure_failure=False,
                             raw_trace="RAW_PROVIDER_TRACE_MUST_NOT_BE_EXPORTED"))
        previous = digest
    shutil.copytree(snapshots / "attempt-2", snapshots / "capture-after")
    provenance = dict(scenario_id=projected, coding_task_id=cell["task_id"], source_revision=revision,
                      evaluation_semantic_commitment=commitment, scenario_content_sha256="a" * 64,
                      catalog_sha256="b" * 64, agent_image=config["image"])
    _write(work / "telemetry.json", dict(source=True, success_capture=True, cleanup_proven=True,
           capture_candidate_unchanged=True, session_id="session-one", provenance=provenance,
           attempts=attempts, target="FUTURE_TASK_MUST_NOT_BE_EXPORTED"))
    _write(work / "probe-binding.json", dict(agent_image=config["image"], catalog_sha256="b" * 64,
           run=dict(run_id="run-one", scenario_id=projected, scenario_content_sha256="a" * 64,
                    positions=[dict(coding_task_id=cell["task_id"], task_position=1,
                                    evaluation_semantic_commitment=commitment)])))
    issue = "Public source issue: convert the supplied value.\n"
    spec = work / "coding-tasks/position-1/materialized-task/coding_task/specification.md"
    spec.parent.mkdir(parents=True)
    spec.write_text(issue)
    public = tmp_path / "public-scenarios"
    frozen_spec = public / cell["scenario_id"] / "public/coding_tasks" / (cell["task_id"] + ".md")
    frozen_spec.parent.mkdir(parents=True)
    frozen_spec.write_text(issue)
    monkeypatch.setattr(evidence, "PUBLIC_SCENARIO_ROOT", public)
    card = _card(memory_id="run-one-memory", source_task_id=cell["task_id"], source_revision=revision,
                 failed_approach="CARD_PROSE_MUST_NOT_BE_EXPORTED")
    write_memory_card(root, cell["memory_file"], card)
    capture = {"schema": "memory-probe/success-capture/v1", **{
        key: value for key, value in card.to_dict().items() if key in {
            "trigger", "scope", "failed_approach", "correction", "explanation",
            "preserve", "do_not_apply_when",
        }
    }}
    _write(work / "memory-state/run-one/memory-probe/capture.json", capture)
    package = public / cell["scenario_id"]
    (package / "scenario.yaml").write_text(yaml.safe_dump({
        "scenario_id": cell["scenario_id"], "coding_tasks": [{
            "coding_task_id": cell["task_id"],
            "specification_path": "public/coding_tasks/exp-111.md",
            "repository_source": {"revision": "1" * 40, "upstream_revision": "2" * 40},
        }],
    }))
    _write(root / "discovery.json", {
        "schema_version": "agent-memory-lab.rsi-task-discovery/v1", "candidates": [{
            "candidate_id": "fixture-transfer", "scenario_id": cell["scenario_id"],
            "repository": "example/package", "source": {
                "coding_task_id": cell["task_id"], "snapshot_revision": "1" * 40,
                "upstream_revision": "2" * 40,
                "public_specification_sha256": hashlib.sha256(issue.encode()).hexdigest(),
                "production_file_sha256": {
                    "package/core.py": hashlib.sha256((baseline / "package/core.py").read_bytes()).hexdigest(),
                },
            }, "target": {"coding_task_id": "rel-222"},
        }],
    })
    return root, cell, work, card, request_hash


def _build(source, **kwargs):
    root, cell, *_ = source
    return evidence.build_source_evidence(root, cell, production_allowlist=("package/core.py",), **kwargs)


def test_new_source_family_exports_only_admitted_history_and_is_writer_compatible(source):
    _, cell, _, card, request_hash = source
    result = _build(source, expected_request_sha256=request_hash)
    encoded = source_evidence_bytes(card, result)
    assert result["source_task_id"] == cell["task_id"]
    assert result["source_memory_sha256"] == card.content_sha256
    assert result["source"]["request_sha256"] == request_hash
    assert result == _build(source)
    assert [attempt["target_passed"] for attempt in result["attempts"]] == [False, True]
    assert b"return value / 1" in encoded and b"return value / 2" in encoded
    assert b"MUST_NOT_BE_EXPORTED" not in encoded
    assert result["production_diff_allowlist"] == ["package/core.py"]
    assert result["public_issue"]["sha256"] == hashlib.sha256(
        result["public_issue"]["text"].encode()).hexdigest()


@pytest.mark.parametrize("relative", [
    "tests/test_example.py", "private/note.py", "reference_solutions/answer.py",
    "package/test_core.py", "package/core_test.py", "package/../core.py", "./package/core.py",
    "/package/core.py", "package\\core.py", "package/core.py/", "package/README.md",
])
def test_rejects_nonproduction_and_traversing_allowlists_before_reading(source, relative):
    root, cell, *_ = source
    with pytest.raises(evidence.SourceEvidenceError, match="allowlist"):
        evidence.build_source_evidence(root, cell, production_allowlist=(relative,))


@pytest.mark.parametrize("mutation", ["request", "stage", "assignment", "runner", "pin"])
def test_rejects_tampered_request_stage_or_assignment(source, mutation):
    root, cell, *_ = source
    if mutation == "request":
        path = root / "request.json"
        data = json.loads(path.read_text())
        data["source_seconds"] += 1
        _write(path, data)
    elif mutation in ("stage", "assignment"):
        path = root / cell["stage"] / "plan.json"
        data = json.loads(path.read_text())
        data["config"]["assignments"][0]["task_id"] = "future-task"
        if mutation == "assignment":
            data["sha256"] = evidence.safe._sha(evidence.safe._canonical(data["config"]))
        _write(path, data)
    elif mutation == "runner":
        (root / "run_stage.py").write_text("# changed\n")
    else:
        with pytest.raises(evidence.SourceEvidenceError, match="caller request"):
            _build(source, expected_request_sha256="0" * 64)
        return
    with pytest.raises(evidence.SourceEvidenceError):
        _build(source)


@pytest.mark.parametrize("mutation", ["candidate", "capture", "session", "evaluated", "verdict", "public_issue"])
def test_rejects_changed_source_or_unproven_evaluation(source, mutation):
    root, _, work, *_ = source
    if mutation in ("candidate", "capture"):
        snapshot = "attempt-1" if mutation == "candidate" else "capture-after"
        path = work / "private-candidate-snapshots/position-1" / snapshot / "package/core.py"
        path.write_text("tampered = True\n")
    elif mutation == "public_issue":
        (work / "coding-tasks/position-1/materialized-task/coding_task/specification.md").write_text(
            "substituted task")
    else:
        path = work / "telemetry.json"
        data = json.loads(path.read_text())
        key, value = {"session": ("agent_session_id", "other-session"),
                      "evaluated": ("evaluated_snapshot_sha256", "0" * 64),
                      "verdict": ("regression_passed", False)}[mutation]
        data["attempts"][-1][key] = value
        _write(path, data)
    with pytest.raises(evidence.SourceEvidenceError):
        _build(source)


@pytest.mark.parametrize("location", ["metadata", "production", "directory"])
def test_rejects_symlinked_evidence_and_source_files(source, location):
    root, _, work, *_ = source
    if location == "metadata":
        path = root / "request.json"
    elif location == "production":
        path = work / "private-candidate-snapshots/position-1/attempt-1/package/core.py"
    else:
        path = work / "private-candidate-snapshots/position-1/attempt-1/package"
    replacement = root / "aliased-input"
    path.rename(replacement)
    path.symlink_to(replacement, target_is_directory=replacement.is_dir())
    with pytest.raises(evidence.SourceEvidenceError):
        _build(source)


def _admit(source, **kwargs):
    root, cell, _, card, _ = source
    arguments = dict(target_scenario_id=cell["scenario_id"], target_task_id="rel-222",
                     arm="matched", declared_edges_path=root / "discovery.json")
    arguments.update(kwargs)
    return evidence.admit_source_memory(
        root, cell["memory_file"], card.content_sha256, **arguments,
    )


def test_admits_exact_recorded_source_and_freezes_harness_only_edge_proof(source):
    root, cell, _, original, _ = source
    descriptor_hash = hashlib.sha256((root / "discovery.json").read_bytes()).hexdigest()
    card, audit = _admit(source, expected_descriptor_sha256=descriptor_hash)
    assert card == original
    assert audit["source_memory_file"] == cell["memory_file"]
    assert audit["descriptor_sha256"] == descriptor_hash
    assert audit["declared_edge_id"] == "fixture-transfer"
    assert audit["source_package"]["snapshot_revision"] == "1" * 40
    assert audit["source_capture_candidate_unchanged"] is True
    assert audit["audience"] == "harness_only_never_writer"
    assert "MUST_NOT_BE_EXPORTED" not in json.dumps(audit)


def test_rejects_copied_card_even_when_its_hash_is_valid(source):
    root, cell, _, card, _ = source
    copied = "stage1-source/memories/copied.json"
    shutil.copyfile(root / cell["memory_file"], root / copied)
    with pytest.raises(evidence.SourceEvidenceError, match="exactly one recorded"):
        evidence.admit_source_memory(root, copied, card.content_sha256,
                                     target_scenario_id=cell["scenario_id"], target_task_id="rel-222",
                                     arm="matched", declared_edges_path=root / "discovery.json")


@pytest.mark.parametrize("change", ["prose", "identity"])
def test_rejects_self_consistent_card_hash_relabeling(source, change):
    root, cell, _, card, _ = source
    changed = replace(card, **({"correction": "A future target answer copied into a source card"}
                              if change == "prose" else {"source_task_id": "rel-222"}))
    (root / cell["memory_file"]).unlink()
    write_memory_card(root, cell["memory_file"], changed)
    with pytest.raises(evidence.SourceEvidenceError, match="capture"):
        evidence.admit_source_memory(root, cell["memory_file"], changed.content_sha256,
                                     target_scenario_id=cell["scenario_id"], target_task_id="rel-222",
                                     arm="matched", declared_edges_path=root / "discovery.json")


@pytest.mark.parametrize("field,value", [
    ("status", "running"), ("role", "target"), ("source", False),
    ("target_pass", False), ("regression_pass", False), ("cleanup_proven", False),
])
def test_rejects_incomplete_or_target_cell_as_source(source, field, value):
    root, cell, *_ = source
    _write(root / "cells.json", [{**cell, field: value}])
    with pytest.raises(evidence.SourceEvidenceError, match="completed safely"):
        _admit(source)


def test_rejects_duplicate_ownership_or_source_as_own_target(source):
    root, cell, *_ = source
    with pytest.raises(evidence.SourceEvidenceError, match="own source"):
        _admit(source, target_task_id=cell["task_id"])
    _write(root / "cells.json", [cell, {**cell, "cell_id": "another-cell"}])
    with pytest.raises(evidence.SourceEvidenceError, match="exactly one recorded"):
        _admit(source)


def test_requires_declared_matched_edge_but_accepts_unrelated_control(source):
    with pytest.raises(evidence.SourceEvidenceError, match="declared source-to-target edge"):
        _admit(source, target_task_id="rel-999")
    with pytest.raises(evidence.SourceEvidenceError, match="declared source-to-target edge"):
        _admit(source, target_scenario_id="another-repo")
    card, audit = _admit(source, target_scenario_id="another-repo", target_task_id="rel-999",
                         arm="mismatched")
    assert card.source_task_id == "exp-111"
    assert audit["declared_edge_id"] is None
    with pytest.raises(evidence.SourceEvidenceError, match="mismatched arm"):
        _admit(source, arm="mismatched")


def test_allows_cross_repo_matched_only_when_the_exact_edge_is_declared(source):
    root, *_ = source
    path = root / "discovery.json"
    descriptor = json.loads(path.read_text())
    descriptor["candidates"][0]["target"].update(
        scenario_id="another-repo", coding_task_id="rel-999", repository="example/other",
    )
    _write(path, descriptor)
    _, audit = _admit(source, target_scenario_id="another-repo", target_task_id="rel-999")
    assert audit["declared_edge_id"] == "fixture-transfer"


@pytest.mark.parametrize("change", ["descriptor_pin", "revision", "production", "capture"])
def test_rejects_changed_source_package_or_capture_proof(source, change):
    root, _, work, *_ = source
    if change == "descriptor_pin":
        with pytest.raises(evidence.SourceEvidenceError, match="descriptor commitment"):
            _admit(source, expected_descriptor_sha256="0" * 64)
        return
    if change in ("revision", "production"):
        path = root / "discovery.json"
        descriptor = json.loads(path.read_text())
        declared = descriptor["candidates"][0]["source"]
        if change == "revision":
            declared["snapshot_revision"] = "9" * 40
        else:
            declared["production_file_sha256"]["package/core.py"] = "9" * 64
        _write(path, descriptor)
    else:
        path = work / "memory-state/run-one/memory-probe/capture.json"
        capture = json.loads(path.read_text())
        capture["correction"] = "Changed original capture"
        _write(path, capture)
    with pytest.raises(evidence.SourceEvidenceError):
        _admit(source)


def _helper_inventory(root, count):
    names = ["run_stage.py", "profiles.py", "diagnostics.py", "source_evidence.py",
             "source_trace.py", "mechanisms.py", "equality_curriculum.py"][:count]
    hashes = {}
    for name in names:
        path = root / name
        if not path.exists():
            path.write_text("# frozen unit helper " + name)
        hashes[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    seal = json.loads((root / "request-seal.json").read_text())
    seal["execution_helpers"] = hashes
    _write(root / "request-seal.json", seal)


@pytest.mark.parametrize("count", [4, 5, 6])
def test_static_source_accepts_only_explicit_historical_helper_inventories(source, count):
    root, *_ = source
    _helper_inventory(root, count)
    assert _build(source)["source_task_id"] == "exp-111"


def test_static_source_rejects_arbitrary_helper_inventory_expansion(source):
    root, *_ = source
    _helper_inventory(root, 7)
    with pytest.raises(evidence.SourceEvidenceError, match="helper inventory"):
        _build(source)


@pytest.fixture
def authored_context(source, monkeypatch):
    """Exercise archived package routing separately from the package validator."""
    root, cell, work, _, _ = source
    package = root / "source-package"
    shutil.copytree(evidence.PUBLIC_SCENARIO_ROOT / cell["scenario_id"], package / "scenario")
    issue = "AUTHORED_PUBLIC_SOURCE_ONLY: convert the supplied value.\n"
    relative_spec = f"public/coding_tasks/{cell['task_id']}.md"
    (package / "scenario" / relative_spec).write_text(issue)
    (work / "coding-tasks/position-1/materialized-task/coding_task/specification.md").write_text(issue)
    _write(package / "qualification/result.json", {"status": "admitted", "fixture": "source-only qualification"})
    names = ["scenario/scenario.yaml", "scenario/" + relative_spec]
    package_seal = {"schema": "rsi-memory-v1.curriculum-package/v1",
                    "files": {name: evidence.safe._sha((package / name).read_bytes()) for name in names}}
    _write(package / "package-seal.json", package_seal)
    package_spec = {"root": "artifacts/rsi-memory-v1/curriculum/unit-authored-v2",
                    "seal_sha256": evidence.safe._sha((package / "package-seal.json").read_bytes())}
    proof = {"schema_version": "rsi-memory-v1.authored-source-package-admission/v1",
        "root": package_spec["root"], "package_seal_sha256": package_spec["seal_sha256"],
        "scenario_id": cell["scenario_id"], "task_id": cell["task_id"], "repository": "sympy/sympy",
        "lineage_sha256": "8" * 64, "qualification_result_sha256": evidence.safe._sha(
            (package / "qualification/result.json").read_bytes()), "development_only": True}
    calls = []

    def verify(selected, **kwargs):
        assert selected == package_spec
        assert kwargs == {"expected_scenario_id": cell["scenario_id"], "expected_task_id": cell["task_id"]}
        calls.append(selected)
        return proof

    monkeypatch.setattr(evidence, "verify_authored_source_package", verify)
    _write(root / "source-package-admission.json", proof)
    request = json.loads((root / "request.json").read_text())
    request["source_package"] = package_spec
    _write(root / "request.json", request)
    request_hash = evidence.safe._sha(evidence.safe._canonical(request))
    seal = json.loads((root / "request-seal.json").read_text())
    seal["request_sha256"] = request_hash
    _write(root / "request-seal.json", seal)
    _helper_inventory(root, 7)
    stage_path = root / cell["stage"] / "plan.json"
    stage = json.loads(stage_path.read_text())
    stage["config"]["notes"].update(request_sha256=request_hash,
        source_package_admission_sha256=evidence.safe._sha((root / "source-package-admission.json").read_bytes()))
    stage["sha256"] = evidence.safe._sha(evidence.safe._canonical(stage["config"]))
    _write(stage_path, stage)
    descriptor = json.loads((root / "discovery.json").read_text())
    declared = descriptor["candidates"][0]
    declared["repository"] = "sympy/sympy"
    declared["source"].update(public_specification_sha256=evidence.safe._sha(issue.encode()),
        authored_package_root=package_spec["root"], authored_package_seal_sha256=package_spec["seal_sha256"])
    _write(root / "discovery.json", descriptor)
    return source, proof, calls, issue


def test_authored_source_exports_only_archived_public_issue_and_source_diffs(authored_context):
    source, proof, calls, issue = authored_context
    result = _build(source)
    assert result["public_issue"]["text"] == issue
    assert calls
    assert set(result) == {"schema_version", "evidence_kind", "source_task_id", "source_memory_sha256",
                           "source", "public_issue", "production_diff_allowlist", "attempts", "limitations"}
    raw = source_evidence_bytes(source[3], result)
    for excluded in ["qualification", "authored_package", "FUTURE_TASK", "CARD_PROSE", "PRIVATE_BODY", "TEST_BODY"]:
        assert excluded not in raw.decode()
    _, audit = _admit(source)
    assert audit["source_package"]["kind"] == "authored_equality_curriculum_v2"
    assert audit["source_package"]["authored_package_root"] == proof["root"]
    assert audit["source_package"]["qualification_result_sha256"] == proof["qualification_result_sha256"]


@pytest.mark.parametrize("change", ["admission", "archived_issue", "qualification", "seal", "helpers", "declared_root"])
def test_authored_source_requires_frozen_admission_archive_and_explicit_declared_edge(authored_context, change):
    source, _, _, _ = authored_context
    root, cell, *_ = source
    if change == "helpers":
        _helper_inventory(root, 6)
    elif change == "declared_root":
        path = root / "discovery.json"
        descriptor = json.loads(path.read_text())
        descriptor["candidates"][0]["source"]["authored_package_root"] += "-different"
        _write(path, descriptor)
    else:
        path = {"admission": root / "source-package-admission.json",
            "archived_issue": root / "source-package/scenario/public/coding_tasks" / (cell["task_id"] + ".md"),
            "qualification": root / "source-package/qualification/result.json",
            "seal": root / "source-package/package-seal.json"}[change]
        with path.open("ab") as stream:
            stream.write(b" ")
    with pytest.raises(evidence.SourceEvidenceError):
        _admit(source)


@pytest.fixture
def authored_package(tmp_path, monkeypatch):
    """Package-validator seam with an explicitly mocked native qualification."""
    from types import SimpleNamespace as Namespace
    from agent_memory_lab.models.evaluator_catalog import EvaluatorResourceProfile
    from agent_memory_lab.experiment_orchestrator import learning_production_application as application
    from tools.rsi_memory_study import equality_curriculum as curriculum
    monkeypatch.setattr(evidence, "PROJECT_ROOT", tmp_path)
    relative = "artifacts/rsi-memory-v1/curriculum/unit-qualified-v2"
    package = tmp_path / relative
    baseline = package / "qualification/candidate"
    (baseline / "package").mkdir(parents=True)
    (baseline / "package/core.py").write_text("def convert(value): return value\n")
    baseline_hash = candidate_tree_sha256(baseline)
    lineage = {"schema": "rsi-memory-v1.equality-curriculum-lineage/v1", "development_only": True,
        "original_score_unchanged": True, "reference_solution_used": False, "provider_called": False,
        "nonproduction_source_changes": [], "reconstructed_matches_filtered_final": True,
        "new_revision": "1" * 40, "authored_tests_sha256": evidence.safe._sha(curriculum.AUTHORED_TESTS.encode()),
        "new_target_selectors": list(curriculum.TARGET_TESTS), "filtered_seed_tree_sha256": baseline_hash,
        "production_allowlist": ["package/core.py"]}
    _write(package / "lineage.json", lineage)
    seal = {"lineage_sha256": evidence.safe._sha((package / "lineage.json").read_bytes())}
    _write(package / "package-seal.json", seal)
    digest = evidence.safe._sha((package / "package-seal.json").read_bytes())
    source = Namespace(revision="1" * 40, upstream_revision="2" * 40)
    task = Namespace(coding_task_id="equality-binary-assumptions-v2", reference_solution_path=None,
        repository_source=source, specification_path="public/coding_tasks/equality-binary-assumptions-v2.md")
    scenario = Namespace(source_revision="authored-equality-curriculum-v2:sha256:" + evidence.safe._sha(
        evidence.safe._canonical(lineage)), coding_tasks=[task], code_state_policy=Namespace(value="reset"),
        scenario_id="unit-authored-source-v2", bundle_root=package / "scenario")
    issue = scenario.bundle_root / task.specification_path
    issue.parent.mkdir(parents=True)
    issue.write_text("Public authored equality source only.\n")
    _write(package / "scenario/scenario.yaml", {"scenario_id": scenario.scenario_id})
    (package / "equality_curriculum.py").write_bytes(Path(curriculum.__file__).read_bytes())
    resources = EvaluatorResourceProfile()
    route = Namespace(binding_id="parent", scenario_id="parent-source", repository_revisions=("3" * 40,),
        image=Namespace(image_content_id="sha256:" + "4" * 64, image_reference="fixed@sha256:" + "4" * 64),
        resources=resources)
    catalog = Namespace(routes=[route], content_sha256="5" * 64, evaluator_id="swebench",
                        configuration_sha256="6" * 64)
    from dataclasses import asdict
    requirements = {"repository_revision": source.revision, "scenario_id": scenario.scenario_id,
        "parent_binding_id": "parent", "parent_scenario_id": "parent-source",
        "parent_repository_revision": "3" * 40, "parent_catalog_sha256": "5" * 64,
        "evaluator_id": "swebench", "evaluator_configuration_sha256": "6" * 64,
        "image_content_id": route.image.image_content_id, "image_reference": route.image.image_reference,
        "resources": asdict(resources)}

    def verify(root, expected):
        assert root == package and expected == digest
        return scenario, requirements

    monkeypatch.setattr(curriculum, "verify_curriculum_package", verify)
    monkeypatch.setattr(application, "load_frozen_learning_runtime", lambda: Namespace(
        execution_environment_runtime=Namespace(construction_spec=Namespace(evaluator=Namespace(catalog=catalog)))))
    qualification = {"schema": "rsi-memory-v1.curriculum-baseline-admission/v1", "status": "admitted",
        "provider_called": False, "private_output_exported": False, "benchmark_score_eligible": False,
        "exception_type": None, "package_seal_sha256": digest,
        "partition_statuses": {"target": "fail", "regression": "pass"},
        "evaluation_evidence_verified": True, "snapshot_unchanged": True, "owned_cleanup_proven": True,
        "snapshot_sha256": baseline_hash, "owned_evaluator_cleanup": [
            {"created": True, "removed": True, "network_none": True, "container_id": char * 64}
            for char in "ab"]}
    _write(package / "qualification/result.json", qualification)
    return package, {"root": relative, "seal_sha256": digest}, scenario, route


def test_authored_package_verifies_version_route_baseline_and_emits_metadata_only(authored_package):
    _, selected, scenario, _ = authored_package
    proof = evidence.verify_authored_source_package(selected, expected_scenario_id=scenario.scenario_id,
                                                   expected_task_id="equality-binary-assumptions-v2")
    assert proof["development_only"] is True
    assert proof["root"] == selected["root"]
    assert set(proof["production_file_sha256"]) == {"package/core.py"}
    assert "Public authored equality" not in json.dumps(proof)
    assert "selectors" not in json.dumps(proof)


@pytest.mark.parametrize("change", ["target_pass", "regression_fail", "cleanup", "network", "seed",
    "old_version", "continue", "multiple_tasks", "builder", "route", "seal_pin"])
def test_authored_package_rejects_unqualified_old_or_changed_source(authored_package, change):
    package, selected, scenario, route = authored_package
    if change in {"target_pass", "regression_fail", "cleanup", "network"}:
        path = package / "qualification/result.json"
        value = json.loads(path.read_text())
        if change == "target_pass":
            value["partition_statuses"]["target"] = "pass"
        elif change == "regression_fail":
            value["partition_statuses"]["regression"] = "fail"
        elif change == "cleanup":
            value["owned_cleanup_proven"] = False
        else:
            value["owned_evaluator_cleanup"][0]["network_none"] = False
        _write(path, value)
    elif change == "seed":
        (package / "qualification/candidate/package/core.py").write_text("changed seed")
    elif change == "old_version":
        scenario.source_revision = scenario.source_revision.replace("v2:", "v1:")
    elif change == "continue":
        scenario.code_state_policy.value = "continue"
    elif change == "multiple_tasks":
        scenario.coding_tasks.append(scenario.coding_tasks[0])
    elif change == "builder":
        (package / "equality_curriculum.py").write_text("changed builder")
    elif change == "route":
        route.image.image_content_id = "sha256:" + "0" * 64
    else:
        selected["seal_sha256"] = "0" * 64
    with pytest.raises(evidence.SourceEvidenceError):
        evidence.verify_authored_source_package(selected)
