from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path, PurePosixPath

import pytest

from agent_memory_lab.implementations.evaluators.swebench_staging import (
    RepositoryTestStagingError,
    stage_repository_test_candidate,
)
from agent_memory_lab.models.benchmark import RepositoryTestPlan, RepositoryTestRunner


PATCH = """diff --git a/tests/test_feature.py b/tests/test_feature.py
index f2c35d3..abb50b0 100644
--- a/tests/test_feature.py
+++ b/tests/test_feature.py
@@ -1 +1,2 @@
 BASE = True
+PATCHED = True
"""


def _candidate(root: Path) -> Path:
    root.mkdir()
    (root / "tests").mkdir()
    target = root / "tests/test_feature.py"
    target.write_text("BASE = True\n", encoding="utf-8")
    (root / "tests/test_regression.py").write_text(
        "REGRESSION = True\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=root, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.invalid"], cwd=root, check=True)
    subprocess.run(["git", "add", "--all"], cwd=root, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "base"], cwd=root, check=True)
    return root


def _freeze_candidate(root: Path) -> None:
    for path in (root, *root.rglob("*")):
        path.chmod(path.stat().st_mode & ~0o222)


def _bundle(candidate: Path, destination: Path) -> tuple[Path, str, str]:
    revision = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=candidate,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    subprocess.run(
        ["git", "bundle", "create", str(destination), "--all"],
        cwd=candidate,
        check=True,
    )
    return destination, revision, hashlib.sha256(destination.read_bytes()).hexdigest()


def test_staging_restores_test_targets_then_applies_the_authoritative_patch(
    tmp_path: Path,
) -> None:
    candidate = _candidate(tmp_path / "candidate")
    patch = tmp_path / "task.patch"
    patch.write_text(PATCH, encoding="utf-8")
    bundle, revision, bundle_hash = _bundle(candidate, tmp_path / "repository.bundle")
    target = candidate / "tests/test_feature.py"
    target.write_text("AGENT_TAMPERED = True\n", encoding="utf-8")
    (candidate / "tests/test_regression.py").write_text(
        "AGENT_TAMPERED = True\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "--all"], cwd=candidate, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "tamper baseline"], cwd=candidate, check=True)
    _freeze_candidate(candidate)

    staged = stage_repository_test_candidate(
        candidate=candidate,
        patch=patch,
        destination=tmp_path / "staged",
        baseline_bundle=bundle,
        baseline_revision=revision,
        baseline_sha256=bundle_hash,
        test_plan=RepositoryTestPlan(
            runner=RepositoryTestRunner.SWEBENCH_PYTEST,
            fail_to_pass=("tests/test_feature.py::test_feature",),
            pass_to_pass=("tests/test_regression.py::test_regression",),
            test_file_paths=(
                PurePosixPath("tests/test_feature.py"),
                PurePosixPath("tests/test_regression.py"),
            ),
        ),
    )

    assert (staged / "tests/test_feature.py").read_text(encoding="utf-8") == (
        "BASE = True\nPATCHED = True\n"
    )
    assert (candidate / "tests/test_feature.py").read_text(encoding="utf-8") == (
        "AGENT_TAMPERED = True\n"
    )
    assert (staged / "tests/test_regression.py").read_text(encoding="utf-8") == (
        "REGRESSION = True\n"
    )


def test_staging_rejects_a_patch_outside_test_paths(tmp_path: Path) -> None:
    candidate = _candidate(tmp_path / "candidate")
    patch = tmp_path / "task.patch"
    patch.write_text(PATCH.replace("tests/test_feature.py", "src/feature.py"), encoding="utf-8")
    bundle, revision, bundle_hash = _bundle(candidate, tmp_path / "repository.bundle")
    _freeze_candidate(candidate)

    with pytest.raises(RepositoryTestStagingError, match="test file paths"):
        stage_repository_test_candidate(
            candidate=candidate,
            patch=patch,
            destination=tmp_path / "staged",
            baseline_bundle=bundle,
            baseline_revision=revision,
            baseline_sha256=bundle_hash,
            test_plan=RepositoryTestPlan(
                runner=RepositoryTestRunner.SWEBENCH_PYTEST,
                fail_to_pass=("tests/test_feature.py::test_feature",),
                test_file_paths=(PurePosixPath("tests/test_feature.py"),),
            ),
        )


def test_staging_rejects_an_unparsed_quoted_patch_header(tmp_path: Path) -> None:
    candidate = _candidate(tmp_path / "candidate")
    patch = tmp_path / "task.patch"
    patch.write_text(
        PATCH
        + 'diff --git "a/tests/with space.py" "b/tests/with space.py"\n'
        + '--- "a/tests/with space.py"\n'
        + '+++ "b/tests/with space.py"\n',
        encoding="utf-8",
    )
    bundle, revision, bundle_hash = _bundle(candidate, tmp_path / "repository.bundle")

    with pytest.raises(RepositoryTestStagingError, match="unsupported or quoted"):
        stage_repository_test_candidate(
            candidate=candidate,
            patch=patch,
            destination=tmp_path / "staged",
            baseline_bundle=bundle,
            baseline_revision=revision,
            baseline_sha256=bundle_hash,
            test_plan=RepositoryTestPlan(
                runner=RepositoryTestRunner.SWEBENCH_PYTEST,
                fail_to_pass=("tests/test_feature.py::test_feature",),
                test_file_paths=(PurePosixPath("tests/test_feature.py"),),
            ),
        )


def test_staging_rejects_a_symlinked_baseline_bundle(tmp_path: Path) -> None:
    candidate = _candidate(tmp_path / "candidate")
    patch = tmp_path / "task.patch"
    patch.write_text(PATCH, encoding="utf-8")
    bundle, revision, bundle_hash = _bundle(candidate, tmp_path / "repository.bundle")
    link = tmp_path / "linked.bundle"
    link.symlink_to(bundle.name)

    with pytest.raises(RepositoryTestStagingError, match="baseline clone failed"):
        stage_repository_test_candidate(
            candidate=candidate,
            patch=patch,
            destination=tmp_path / "staged",
            baseline_bundle=link,
            baseline_revision=revision,
            baseline_sha256=bundle_hash,
            test_plan=RepositoryTestPlan(
                runner=RepositoryTestRunner.SWEBENCH_PYTEST,
                fail_to_pass=("tests/test_feature.py::test_feature",),
                test_file_paths=(PurePosixPath("tests/test_feature.py"),),
            ),
        )


def test_repository_plan_rejects_non_test_selector_paths() -> None:
    with pytest.raises(ValueError, match="Python test paths"):
        RepositoryTestPlan(
            runner=RepositoryTestRunner.SWEBENCH_PYTEST,
            fail_to_pass=("src/product.py::test_feature",),
            test_file_paths=(PurePosixPath("src/product.py"),),
        )
