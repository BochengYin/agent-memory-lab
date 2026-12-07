"""Original public fixture links survive materialization, freezing and grading."""
from __future__ import annotations
import hashlib
import os
from pathlib import Path, PurePosixPath
import subprocess
from types import SimpleNamespace

import pytest
import yaml

from agent_memory_lab.execution.learning_production_source import (
    ProductionLearningPositionSource, candidate_tree_sha256,
)
from agent_memory_lab.execution.new_five_public_links import NewFivePublicLinkScope, public_link_policy
from agent_memory_lab.implementations.evaluators.swebench_staging import stage_repository_test_candidate
from agent_memory_lab.models.benchmark import RepositoryTestPlan, RepositoryTestRunner
from agent_memory_lab.models.evaluation import GuardAssetDivergence
from agent_memory_lab.repository_scenario.validation import load_repository_scenario
from agent_memory_lab.workspace import WorkspaceManager


def fixture(tmp_path, repo):
    source = tmp_path / "original"
    source.mkdir()
    for relative, target in public_link_policy(repo)["links"].items():
        path = source / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        destination = path.parent / target
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text("PUBLIC_FIXTURE = True\n")
        path.symlink_to(target)
    (source / "product.py").write_text("VALUE = 1\n")
    (source / "tests").mkdir(exist_ok=True)
    (source / "tests/test_feature.py").write_text("BASE = True\n")
    (source / "tests/test_regression.py").write_text("REGRESSION = True\n")
    for args in (("init", "-q"), ("config", "user.name", "Test"), ("config", "user.email", "test@example.invalid"),
                 ("add", "--all"), ("commit", "-q", "-m", "public fixture")):
        subprocess.run(("git", "-C", str(source), *args), check=True, capture_output=True)
    revision = subprocess.run(("git", "-C", str(source), "rev-parse", "HEAD"), check=True, capture_output=True, text=True).stdout.strip()
    root = tmp_path / "scenario"
    (root / "public/repository").mkdir(parents=True)
    (root / "public/repository/product.py").write_text("VALUE = 1\n")
    (root / "public/coding_tasks").mkdir()
    (root / "public/coding_tasks/task.md").write_text("Implement the synthetic fixture.\n")
    (root / "public/visible_guards").mkdir()
    visible = root / "public/visible_guards/test_visible.py"
    visible.write_text("def test_visible(): assert True\n")
    bundle = root / "private/repository_bundles/repository.bundle"
    bundle.parent.mkdir(parents=True)
    subprocess.run(("git", "-C", str(source), "bundle", "create", str(bundle), "--all"), check=True, capture_output=True)
    bundle_sha = hashlib.sha256(bundle.read_bytes()).hexdigest()
    scenario_id = f"swe-context-{repo}-online10-v1"
    manifest = {"schema_version": 2, "scenario_id": scenario_id, "version": "1", "source_revision": revision,
        "repository_source_path": "public/repository", "code_state_policy": "reset",
        "coding_tasks": [{"coding_task_id": "synthetic", "position": 1, "specification_path": "public/coding_tasks/task.md",
            "repository_source": {"bundle_path": "private/repository_bundles/repository.bundle", "content_sha256": bundle_sha,
                "revision": revision, "upstream_revision": revision}}],
        "authoritative_guards": [{"guard_id": "visible", "visibility": "visible", "source_path": "public/visible_guards/test_visible.py",
            "content_sha256": hashlib.sha256(visible.read_bytes()).hexdigest(), "evaluator_mount_path": "/authoritative/visible/test_visible.py",
            "selector": "test_visible.py::test_visible", "role": "regression", "flaky_policy": "stable", "expected_phase": "all_snapshots"}]}
    (root / "scenario.yaml").write_text(yaml.safe_dump(manifest, sort_keys=False))
    scenario = load_repository_scenario(root)
    scope = NewFivePublicLinkScope(repo, scenario_id, (("synthetic", revision),))
    return scenario, scope, bundle, revision, bundle_sha


@pytest.mark.parametrize("repo", ("pylint", "matplotlib"))
def test_links_preserved_through_source_snapshot_and_authoritative_test_staging(tmp_path, repo):
    scenario, scope, bundle, revision, bundle_sha = fixture(tmp_path, repo)
    manager = WorkspaceManager(scenario=scenario, work_root=tmp_path / "run", public_repository_link_scope=scope)
    materialized = manager.materialize_coding_task(task_position=1)
    snapshot = manager.freeze_evaluation_snapshot(destination=tmp_path / "run/snapshot")
    source = object.__new__(ProductionLearningPositionSource)
    source._owner = SimpleNamespace(_public_repository_link_scope=scope)
    before = source._candidate_tree_sha256(snapshot)
    assert before == candidate_tree_sha256(snapshot, public_repository_link_scope=scope)
    patch = tmp_path / "synthetic.patch"
    patch.write_text("diff --git a/tests/test_feature.py b/tests/test_feature.py\n--- a/tests/test_feature.py\n+++ b/tests/test_feature.py\n@@ -1 +1,2 @@\n BASE = True\n+PATCHED = True\n")
    staged = stage_repository_test_candidate(candidate=snapshot, patch=patch, destination=tmp_path / "staged",
        baseline_bundle=bundle, baseline_revision=revision, baseline_sha256=bundle_sha,
        test_plan=RepositoryTestPlan(runner=RepositoryTestRunner.SWEBENCH_PYTEST,
            fail_to_pass=("tests/test_feature.py::test_feature",), pass_to_pass=("tests/test_regression.py::test_regression",),
            test_file_paths=(PurePosixPath("tests/test_feature.py"), PurePosixPath("tests/test_regression.py"))),
        public_repository_link_scope=scope)
    for relative, target in public_link_policy(repo)["links"].items():
        for root in (materialized.candidate_source, snapshot, staged):
            assert (root / relative).is_symlink()
            assert os.readlink(root / relative) == target
            assert (root / relative).read_text() == "PUBLIC_FIXTURE = True\n"
    assert (staged / "tests/test_feature.py").read_text() == "BASE = True\nPATCHED = True\n"
    assert (snapshot / "tests/test_feature.py").read_text() == "BASE = True\n"
    assert source._candidate_tree_sha256(snapshot) == before


@pytest.mark.parametrize("repo", ("pylint", "matplotlib"))
def test_scoped_retarget_refused_while_unscoped_materialization_keeps_legacy_flattening(tmp_path, repo):
    scenario, scope, _, _, _ = fixture(tmp_path, repo)
    default = WorkspaceManager(scenario=scenario, work_root=tmp_path / "legacy")
    legacy = default.materialize_coding_task(task_position=1)
    for relative in public_link_policy(repo)["links"]:
        assert (legacy.candidate_source / relative).is_file() and not (legacy.candidate_source / relative).is_symlink()
    manager = WorkspaceManager(scenario=scenario, work_root=tmp_path / "scoped", public_repository_link_scope=scope)
    materialized = manager.materialize_coding_task(task_position=1)
    relative = next(iter(public_link_policy(repo)["links"]))
    path = materialized.candidate_source / relative
    path.unlink()
    path.symlink_to("/etc/hosts")
    with pytest.raises(GuardAssetDivergence):
        manager.freeze_evaluation_snapshot(destination=tmp_path / "scoped/rejected")
