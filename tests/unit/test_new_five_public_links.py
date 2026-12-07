"""Finite public link capability; all fixtures are synthetic ordinary files."""
from dataclasses import replace
import hashlib
import os
from pathlib import Path, PurePosixPath
import shutil
import subprocess
import tempfile
from types import SimpleNamespace

import pytest

from agent_memory_lab.execution.new_five_public_links import (
    NewFivePublicLinkScope, public_link_policy, scope_from_core, validate_public_link_policy,
)
from agent_memory_lab.models.benchmark import CodeStatePolicy, CodingTask, RepositoryScenario, TaskRepositorySource
from agent_memory_lab.models.evaluation import EvaluationInvocationPlan


def scope(repo="pylint"):
    return NewFivePublicLinkScope(repo, f"swe-context-{repo}-online10-v1", (("seq-1", "a" * 40), ("seq-2", "b" * 40)))


def plant(root, repo="pylint"):
    root.mkdir()
    paths = []
    for name, literal in public_link_policy(repo)["links"].items():
        link = root / name
        link.parent.mkdir(parents=True, exist_ok=True)
        target = Path(os.path.normpath(link.parent / literal))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("synthetic public target\n")
        link.symlink_to(literal)
        paths.append(link)
    return paths


def scenario(root, repo="pylint"):
    tasks = tuple(CodingTask(f"seq-{position}", position, PurePosixPath(f"public/coding_tasks/{position}.md"),
                    "Synthetic public request", repository_source=TaskRepositorySource(
                        PurePosixPath("private/repository_bundles/repository.bundle"), "c" * 64, revision, revision))
                  for position, revision in ((1, "a" * 40), (2, "b" * 40)))
    return RepositoryScenario(2, f"swe-context-{repo}-online10-v1", "1", "synthetic-public", root,
        PurePosixPath("public/repository"), CodeStatePolicy.RESET, tasks, (), EvaluationInvocationPlan.sequential(()))


@pytest.mark.parametrize("repo,count", [("pylint", 2), ("matplotlib", 8)])
def test_exact_finite_maps_and_fresh_metadata(repo, count):
    policy = public_link_policy(repo)
    assert len(policy["links"]) == count
    assert validate_public_link_policy(policy, scenario_id=policy["scenario_id"]) is policy
    policy["links"]["new-link"] = "target"
    with pytest.raises(ValueError):
        validate_public_link_policy(policy, scenario_id=policy["scenario_id"])
    assert len(public_link_policy(repo)["links"]) == count
    metadata = scope(repo).metadata()
    metadata["policy"]["links"].clear()
    assert len(scope(repo).metadata()["policy"]["links"]) == count


@pytest.mark.parametrize("repo", ["pytest", "astropy", "scikit-learn", "django", True, 1, None])
def test_other_repositories_and_nonstring_ids_cannot_borrow_policy(repo):
    with pytest.raises(ValueError):
        public_link_policy(repo)


def test_core_is_explicit_and_task_revisions_are_exact(tmp_path):
    assert scope_from_core({}) is None
    policy = public_link_policy("pylint")
    core = {"scenario_id": policy["scenario_id"], "public_repository_links": policy,
            "tasks": {"seq-1": {"repository_revision": "a" * 40}, "seq-2": {"repository_revision": "b" * 40}}}
    admitted = scope_from_core(core)
    assert admitted == scope()
    full = scenario(tmp_path)
    admitted.require_scenario(full)
    admitted.require_scenario(replace(full, coding_tasks=full.coding_tasks[1:]))
    projected = replace(full, scenario_id="memory-probe-v1-" + full.scenario_id + "-seq-2",
                        source_revision="memory-probe-v1:sha256:" + "d" * 64,
                        coding_tasks=(replace(full.coding_tasks[1], position=1),))
    admitted.require_scenario(projected)
    for changed in (replace(full, scenario_id="swe-context-pytest-online10-v1"),
                    replace(full, coding_tasks=()),
                    replace(projected, scenario_id="memory-probe-v1-" + full.scenario_id + "-seq-1"),
                    replace(full, scenario_id=projected.scenario_id),
                    replace(full, code_state_policy="reset"),
                    replace(full, code_state_policy=CodeStatePolicy.CONTINUE),
                    replace(full, coding_tasks=(replace(full.coding_tasks[0], coding_task_id="unregistered"),)),
                    replace(full, coding_tasks=(replace(full.coding_tasks[0], repository_source=replace(full.coding_tasks[0].repository_source, revision="d" * 40)),))):
        with pytest.raises(ValueError):
            admitted.require_scenario(changed)
    with pytest.raises(ValueError):
        scope_from_core({**core, "public_repository_links": None})
    with pytest.raises(ValueError):
        scope_from_core({**core, "scenario_id": "swe-context-matplotlib-online10-v1"})
    with pytest.raises(ValueError):
        NewFivePublicLinkScope("pylint", policy["scenario_id"], (("seq-1", True),))


@pytest.mark.parametrize("repo,count", [("pylint", 2), ("matplotlib", 8)])
def test_committed_literals_remain_links_and_are_described_without_target_prose(tmp_path, repo, count):
    root = tmp_path / "candidate"
    links = plant(root, repo)
    admitted = scope(repo)
    entries = [admitted.validate_public_link(root, link) for link in links]
    assert len(entries) == count and all(link.is_symlink() for link in links)
    assert all(set(entry) == {"path", "kind", "mode", "target"} and entry["kind"] == "public-file-symlink" for entry in entries)
    assert all("synthetic public target" not in str(entry) for entry in entries)


@pytest.mark.parametrize("mutation", ["new_path", "retarget", "equivalent_literal", "directory", "chain", "ancestor_link", "escape"])
def test_new_or_changed_links_directory_chains_and_escapes_fail_closed(tmp_path, mutation):
    root = tmp_path / "candidate"
    link = plant(root)[0]
    literal = os.readlink(link)
    target = link.resolve()
    if mutation == "new_path":
        link = root / "not-allowlisted"
        link.symlink_to("tests")
    elif mutation in ("retarget", "equivalent_literal", "escape"):
        link.unlink()
        new_target = "../symlink_module/symlink_module.py" if mutation == "retarget" else "../symlink_module/./__init__.py"
        link.symlink_to(str(tmp_path / "outside") if mutation == "escape" else new_target)
    elif mutation == "directory":
        target.unlink()
        target.mkdir()
    elif mutation == "chain":
        target.unlink()
        other = target.parent / "other.py"
        other.write_text("ordinary")
        target.symlink_to("other.py")
    else:
        directory = target.parent
        moved = directory.with_name(directory.name + "-moved")
        directory.rename(moved)
        directory.symlink_to(moved.name, target_is_directory=True)
    with pytest.raises(ValueError):
        scope().validate_public_link(root, link)


def test_root_link_and_link_outside_root_are_rejected(tmp_path):
    root = tmp_path / "candidate"
    link = plant(root)[0]
    alias = tmp_path / "alias"
    alias.symlink_to(root, target_is_directory=True)
    with pytest.raises(ValueError):
        scope().validate_public_link(alias, alias / link.relative_to(root))
    with pytest.raises(ValueError):
        scope().validate_public_link(root, tmp_path / "outside")


def test_ordinary_root_under_os_ancestor_alias_is_anchored_to_real_root(tmp_path):
    parent = tmp_path / "real-parent"
    parent.mkdir()
    root = parent / "candidate"
    link = plant(root)[0]
    alias = tmp_path / "os-ancestor-alias"
    alias.symlink_to(parent, target_is_directory=True)
    lexical_root = alias / "candidate"
    lexical_link = lexical_root / link.relative_to(root)
    assert not lexical_root.is_symlink()
    assert scope().validate_public_link(lexical_root, lexical_link)["target"] == os.readlink(link)


def test_replaced_link_race_rejected_by_pre_post_identity(tmp_path, monkeypatch):
    root = tmp_path / "candidate"
    link = plant(root)[0]
    original = os.readlink
    changed = False
    def racing_readlink(path, *, dir_fd=None):
        nonlocal changed
        target = original(path, dir_fd=dir_fd)
        if not changed:
            changed = True
            os.rename(path, str(path) + ".old", src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
            os.symlink(target, path, dir_fd=dir_fd)
        return target
    monkeypatch.setattr(os, "readlink", racing_readlink)
    with pytest.raises(ValueError):
        scope().validate_public_link(root, link)


@pytest.mark.parametrize("repo", ["pylint", "matplotlib"])
def test_explicit_source_hash_preserves_links_and_hashes_normal_target_bytes(tmp_path, repo):
    from agent_memory_lab.execution.learning_production_source import candidate_tree_sha256, LearningProductionSourceError
    root = tmp_path / "before"
    links = plant(root, repo)
    admitted = scope(repo)
    with pytest.raises(LearningProductionSourceError):
        candidate_tree_sha256(root)
    before = candidate_tree_sha256(root, public_repository_link_scope=admitted)
    after = tmp_path / "after"
    shutil.copytree(root, after, symlinks=True)
    assert candidate_tree_sha256(after, public_repository_link_scope=admitted) == before
    assert all((after / link.relative_to(root)).is_symlink() for link in links)
    links[0].resolve().write_text("changed normal target bytes\n")
    assert candidate_tree_sha256(root, public_repository_link_scope=admitted) != before
    literal = os.readlink(links[0])
    links[0].unlink()
    links[0].write_text("allowed ordinary replacement\n")
    assert candidate_tree_sha256(root, public_repository_link_scope=admitted) != before
    assert not links[0].is_symlink()
    assert literal


def test_inline_source_helper_uses_explicit_owner_scope_and_legacy_owner_has_none(tmp_path):
    from agent_memory_lab.execution.learning_production_source import (
        candidate_tree_sha256, ProductionLearningPositionSource, LearningProductionSourceError,
    )
    root = tmp_path / "candidate"
    plant(root)
    admitted = scope()
    position = SimpleNamespace(_owner=SimpleNamespace(_public_repository_link_scope=admitted))
    observed = ProductionLearningPositionSource._candidate_tree_sha256(position, root)
    assert observed == candidate_tree_sha256(root, public_repository_link_scope=admitted)
    legacy = SimpleNamespace(_owner=SimpleNamespace())
    with pytest.raises(LearningProductionSourceError):
        ProductionLearningPositionSource._candidate_tree_sha256(legacy, root)


def test_actual_docker_staging_context_preserves_links_under_tempfile_ancestor_alias():
    """Exercise the real context's mkdtemp path without starting any Docker."""
    from agent_memory_lab.implementations.execution.docker import DockerExecutionEnvironment
    from agent_memory_lab.models.benchmark import RepositoryTestPlan, RepositoryTestRunner
    with tempfile.TemporaryDirectory(prefix="aml-public-link-stage-fixture-") as raw:
        directory = Path(raw).resolve()
        candidate = directory / "public-repository"
        links = plant(candidate)
        test_file = candidate / "tests/test_synthetic.py"
        test_file.write_text("def test_public():\n    assert 1 == 1\n")
        environment = {"PATH": os.defpath, "HOME": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
                       "GIT_AUTHOR_NAME": "Synthetic", "GIT_AUTHOR_EMAIL": "test@invalid.example",
                       "GIT_COMMITTER_NAME": "Synthetic", "GIT_COMMITTER_EMAIL": "test@invalid.example"}
        def git(*arguments):
            return subprocess.run(["git", "-C", str(candidate), *arguments], env=environment,
                capture_output=True, text=True, check=True).stdout.strip()
        git("init", "--quiet")
        git("add", ".")
        git("-c", "commit.gpgsign=false", "commit", "--quiet", "-m", "synthetic public baseline")
        revision = git("rev-parse", "HEAD")
        scenario_root = directory / "scenario"
        bundle = scenario_root / "private/repository_bundles/repository.bundle"
        bundle.parent.mkdir(parents=True)
        git("bundle", "create", str(bundle), "--all")
        source = TaskRepositorySource(PurePosixPath("private/repository_bundles/repository.bundle"),
            hashlib.sha256(bundle.read_bytes()).hexdigest(), revision, revision)
        admitted = NewFivePublicLinkScope("pylint", "swe-context-pylint-online10-v1", (("seq-1", revision),))
        overlay = directory / "overlay/hidden"
        overlay.mkdir(parents=True)
        (overlay / "synthetic.patch").write_text("diff --git a/tests/test_synthetic.py b/tests/test_synthetic.py\n"
            "--- a/tests/test_synthetic.py\n+++ b/tests/test_synthetic.py\n@@ -1,2 +1,2 @@\n"
            " def test_public():\n-    assert 1 == 1\n+    assert 2 == 2\n")
        guard = SimpleNamespace(evaluator_mount_path=PurePosixPath("/authoritative/hidden/synthetic.patch"),
            repository_test=RepositoryTestPlan(RepositoryTestRunner.SWEBENCH_PYTEST, ("tests/test_synthetic.py::test_public",)))
        owner = SimpleNamespace(_public_repository_link_scope=admitted)
        with DockerExecutionEnvironment._evaluation_candidate_for_guard(owner, candidate=candidate,
                guard_overlay=overlay.parent, guard=guard, repository_source=source, scenario_root=scenario_root) as staged:
            for link in links:
                copied = staged / link.relative_to(candidate)
                assert copied.is_symlink() and os.readlink(copied) == os.readlink(link)
                admitted.validate_public_link(staged, copied)
            assert "assert 2 == 2" in (staged / "tests/test_synthetic.py").read_text()
