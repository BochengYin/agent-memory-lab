"""The additional-repository intake keeps selection public and answers opaque."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from tools.rsi_memory_study import five_repo_intake as intake


def synthetic_public_rows():
    rows = []
    for repo_id, repo in intake.REPOSITORIES.items():
        for position, (number, _strand) in enumerate((*intake.PRIMARY[repo_id], *intake.RESERVES[repo_id])):
            rows.append({"repo": repo, "instance_id": repo.replace("/", "__") + f"-{number}",
                         "problem_statement": f"Public request {number}",
                         "base_commit": f"{position:040x}", "version": "1.0",
                         "created_at": f"2020-01-{position + 1:02d}T00:00:00Z",
                         "environment_setup_commit": f"{position:040x}", "source_table": "Experience"})
    return rows


def test_prepare_is_public_chronological_and_preregisters_every_reserve(tmp_path, monkeypatch):
    monkeypatch.setattr(intake, "public_rows", lambda source: list(reversed(synthetic_public_rows())))
    monkeypatch.setattr(intake, "public_relationships", lambda source, rows: [])
    manifest = intake.prepare(tmp_path / "source", tmp_path / "output")
    assert manifest["models_dispatched"] is False
    assert manifest["private_bodies_exported"] is False
    assert len(manifest["repositories"]) == 5
    for repo in manifest["repositories"]:
        assert len(repo["selected"]) == 10
        assert len(repo["reserves"]) >= 5
        assert [task["created_at"] for task in repo["selected"]] == sorted(task["created_at"] for task in repo["selected"])
        assert 2 <= len({task["api_strand"] for task in repo["selected"]}) <= 3
        assert not {"patch", "test_patch", "FAIL_TO_PASS", "PASS_TO_PASS"}.intersection(repo["selected"][0])
    assert json.loads((tmp_path / "output/public-intake-manifest.json").read_bytes()) == manifest
    with pytest.raises(FileExistsError):
        intake.prepare(tmp_path / "source", tmp_path / "output")


def test_public_arrow_projection_filters_before_materializing(tmp_path, monkeypatch):
    calls = []
    rows = synthetic_public_rows()[:1]
    def read_table(path, *, columns, filters):
        calls.append((columns, filters))
        return SimpleNamespace(to_pylist=lambda: rows)
    parquet = SimpleNamespace(read_table=read_table)
    monkeypatch.setitem(sys.modules, "pyarrow", SimpleNamespace(parquet=parquet))
    monkeypatch.setitem(sys.modules, "pyarrow.parquet", parquet)
    monkeypatch.setattr(intake, "_tables", lambda source: [("Experience", tmp_path / "source.parquet")])
    assert intake.public_rows(tmp_path)[0]["repo"] == "pytest-dev/pytest"
    assert calls == [(list(intake.PUBLIC_COLUMNS), [("repo", "in", list(intake.REPOSITORIES.values()))])]
    rows[0] = {**rows[0], "repo": "django/django"}
    with pytest.raises(ValueError, match="non-allowlisted"):
        intake.public_rows(tmp_path)


def test_replacement_requires_ranked_reserve_before_model_and_hashed_evidence(tmp_path, monkeypatch):
    monkeypatch.setattr(intake, "public_rows", lambda source: synthetic_public_rows())
    monkeypatch.setattr(intake, "public_relationships", lambda source, rows: [])
    manifest = intake.prepare(tmp_path / "source", tmp_path / "output")
    repo = manifest["repositories"][0]
    evidence = tmp_path / "qualification.json"
    evidence.write_text('{"status":"environment_qualification_failure"}\n')
    replacement = {"excluded_instance_id": repo["selected"][0]["instance_id"],
                   "reserve_instance_id": repo["reserves"][0]["instance_id"],
                   "reason": "environment_qualification_failure",
                   "evidence_path": str(evidence), "evidence_sha256": intake.digest(evidence.read_bytes()),
                   "before_first_model": True}
    tasks = intake.chosen_tasks(manifest, "pytest", [replacement])
    assert len(tasks) == 10
    assert replacement["excluded_instance_id"] not in {task["instance_id"] for task in tasks}
    assert replacement["reserve_instance_id"] in {task["instance_id"] for task in tasks}
    for change, message in [({"before_first_model": False}, "pre-model"),
                            ({"reason": "model_failed"}, "pre-model"),
                            ({"reserve_instance_id": repo["reserves"][1]["instance_id"]}, "reserve rank"),
                            ({"evidence_sha256": "0" * 64}, "evidence differs")]:
        with pytest.raises(ValueError, match=message):
            intake.chosen_tasks(manifest, "pytest", [{**replacement, **change}])


def test_source_fingerprints_are_required_before_projection(tmp_path):
    (tmp_path / "SWEContextBench_Experience.parquet").write_bytes(b"different bytes")
    with pytest.raises(ValueError, match="fingerprint"):
        list(intake._tables(tmp_path))


def test_official_dag_preserves_reverse_time_edge_and_records_cycle():
    rows = synthetic_public_rows()[:3]
    a, b, c = rows
    a["created_at"], b["created_at"], c["created_at"] = "2023-01-01", "2022-01-01", "2021-01-01"
    relations = [{"experience_instance_id": a["instance_id"], "related_instance_id": b["instance_id"]},
                 {"experience_instance_id": b["instance_id"], "related_instance_id": c["instance_id"]}]
    ordered, edges, excluded = intake.official_dag(rows, rows, relations)
    assert ordered == rows
    assert all(edge["reverse_created_at"] for edge in edges)
    assert not excluded
    relations.append({"experience_instance_id": c["instance_id"], "related_instance_id": a["instance_id"]})
    ordered, edges, excluded = intake.official_dag(rows, rows, relations)
    assert len(ordered) == 3 and len(edges) == 2 and len(excluded) == 1
    assert excluded[0]["reason"] == "cycle_in_official_relationship_graph"


def test_equal_public_base_never_substitutes_an_official_relationship_id():
    a, b, alias = synthetic_public_rows()[:3]
    alias["base_commit"] = b["base_commit"]
    relation = {"experience_instance_id": a["instance_id"], "related_instance_id": b["instance_id"]}
    _ordered, edges, excluded = intake.official_dag([a, alias], [a, b, alias], [relation])
    assert edges == [] and excluded == []


def test_target_contract_distinguishes_target_nodes_assets_and_only_regression_changes():
    row = {"base_commit": "a" * 40, "test_patch": "opaque asset", "FAIL_TO_PASS": '["target-a","target-b"]',
           "PASS_TO_PASS": '["regression-a","regression-b"]'}
    definition = {"runner": "fixed"}
    target, full = intake.target_contract(row, repo_id="pytest", evaluator_definition=definition)
    changed_target, changed_full = intake.target_contract({**row, "PASS_TO_PASS": '["regression-c"]'}, repo_id="pytest", evaluator_definition=definition)
    assert changed_target == target and changed_full != full
    for change in ({"test_patch": "different asset"}, {"FAIL_TO_PASS": '["different target"]'}, {"base_commit": "b" * 40}):
        assert intake.target_contract({**row, **change}, repo_id="pytest", evaluator_definition=definition)[0] != target
    assert intake.target_contract(row, repo_id="pytest", evaluator_definition={"runner": "changed"})[0] != target


def test_opaque_projection_is_exact_ids_and_private_fields_stay_out_of_public_rows(tmp_path, monkeypatch):
    task = intake._task(synthetic_public_rows()[0], strand="skip-state", rank=1)
    calls = []
    source = {key: task[key] for key in intake.PUBLIC_COLUMNS}
    source.update(patch="opaque reference", test_patch="opaque tests", FAIL_TO_PASS='["target"]', PASS_TO_PASS='["regression"]')
    def read_table(path, *, columns, filters):
        calls.append((columns, filters))
        return SimpleNamespace(to_pylist=lambda: [source])
    parquet = SimpleNamespace(read_table=read_table)
    monkeypatch.setitem(sys.modules, "pyarrow", SimpleNamespace(parquet=parquet))
    monkeypatch.setitem(sys.modules, "pyarrow.parquet", parquet)
    monkeypatch.setattr(intake, "_tables", lambda source: [("Experience", tmp_path / "source.parquet")])
    result = intake._opaque_rows(tmp_path, [task])
    assert set(result) == {task["instance_id"]}
    assert calls[0][1] == [("instance_id", "in", [task["instance_id"]]), ("repo", "in", list(intake.REPOSITORIES.values()))]
    assert not {"patch", "test_patch", "FAIL_TO_PASS", "PASS_TO_PASS"}.intersection(task)


def test_real_import_keeps_new_reference_files_full_targets_and_bounded_regressions(tmp_path, monkeypatch):
    """A synthetic Git repository exercises the actual shared scenario builder."""
    import yaml
    work = tmp_path / "public-work"
    work.mkdir()
    def git(*args):
        return subprocess.run(["git", "-C", str(work), *args], check=True, capture_output=True, text=True).stdout.strip()
    git("init", "--quiet")
    git("config", "user.name", "Synthetic Test")
    git("config", "user.email", "test@invalid.example")
    tasks = []
    private_rows = {}
    for public in synthetic_public_rows()[:10]:
        (work / "src").mkdir(exist_ok=True)
        (work / "src/demo.py").write_text(f"value = {len(tasks)}\n")
        git("add", ".")
        git("-c", "commit.gpgsign=false", "commit", "--quiet", "-m", "synthetic public base")
        task = intake._task({**public, "base_commit": git("rev-parse", "HEAD")}, strand="skip-state", rank=len(tasks) + 1)
        tasks.append(task)
        row = {key: task[key] for key in intake.PUBLIC_COLUMNS}
        row.update(patch="diff --git a/src/addition.py b/src/addition.py\nnew file mode 100644\n--- /dev/null\n+++ b/src/addition.py\n@@ -0,0 +1 @@\n+value = 100\n",
                   test_patch="diff --git a/tests/test_demo.py b/tests/test_demo.py\nnew file mode 100644\n--- /dev/null\n+++ b/tests/test_demo.py\n@@ -0,0 +1 @@\n+def test_demo(): assert True\n",
                   FAIL_TO_PASS=json.dumps([f"synthetic-target-{i}" for i in range(11)]),
                   PASS_TO_PASS=json.dumps([f"synthetic-regression-{i:02d}" for i in reversed(range(12))]))
        private_rows[task["instance_id"]] = row
    mirror = tmp_path / "public-mirror.git"
    subprocess.run(["git", "clone", "--bare", "--quiet", str(work), str(mirror)], check=True, capture_output=True)
    manifest = {"source": {"table_sha256": intake.TABLE_HASHES},
                "repositories": [{"repo_id": "pytest", "scenario_id": "synthetic-ten-task-intake",
                                  "selected": tasks, "reserves": []}],
                "public_identity_index": tasks, "public_relationships": []}
    path = tmp_path / "public-manifest.json"
    path.write_bytes(intake.encode(manifest))
    monkeypatch.setattr(intake, "_opaque_rows", lambda *args, **kwargs: private_rows)
    destination = tmp_path / "scenario"
    audit = intake.build(source=tmp_path / "source", mirror=mirror, manifest_path=path,
                         manifest_sha256=intake.digest(path.read_bytes()), repo_id="pytest",
                         destination=destination, output=tmp_path / "audit")
    scenario = yaml.safe_load((destination / "scenario.yaml").read_bytes())
    from agent_memory_lab.repository_scenario.validation import load_repository_scenario
    assert len(load_repository_scenario(destination).coding_tasks) == 10
    assert scenario["code_state_policy"] == "reset" and scenario["candidate_python_path"] == "src"
    assert len(scenario["coding_tasks"]) == 10
    assert all(len(guard["repository_test"]["fail_to_pass"]) == 11 for guard in scenario["authoritative_guards"])
    assert all(guard["repository_test"]["pass_to_pass"] == [f"synthetic-regression-{i:02d}" for i in range(8)] for guard in scenario["authoritative_guards"])
    assert all((destination / "private/reference_solutions" / task["task_id"] / "src/addition.py").is_file() for task in tasks)
    assert "synthetic-target" not in json.dumps(audit)
    assert "synthetic-regression" not in json.dumps(audit)
    assert all("value = 100" not in file.read_text() for file in (destination / "public").rglob("*.md"))
