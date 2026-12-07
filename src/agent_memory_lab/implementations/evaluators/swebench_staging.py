"""Create a private, patched evaluator copy of a frozen candidate snapshot."""

from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
from pathlib import Path, PurePosixPath

from agent_memory_lab._filesystem_safety import copy_verified_regular_file
from agent_memory_lab.models.benchmark import RepositoryTestPlan, RepositoryTestRunner
from agent_memory_lab.repository_scenario.test_patch import (
    RepositoryTestPatchError,
    is_repository_test_path,
    repository_test_patch_targets,
)


class RepositoryTestStagingError(ValueError):
    """An authoritative repository test patch could not be staged safely."""


def _validate_formal_artifact_directory(root: Path) -> bool:
    """Recognize only ordinary Matplotlib output files, never hidden code."""
    from agent_memory_lab.execution.new_five_native_build import MPL_ARTIFACT_SUFFIXES
    try:
        root_metadata = root.lstat()
    except FileNotFoundError:
        return False
    except OSError:
        raise RepositoryTestStagingError("formal test artifact directory is unavailable") from None
    if not stat.S_ISDIR(root_metadata.st_mode) or stat.S_ISLNK(root_metadata.st_mode):
        raise RepositoryTestStagingError("formal test artifact path must be a real directory")
    try:
        for path in root.rglob("*"):
            metadata = path.lstat()
            if stat.S_ISDIR(metadata.st_mode):
                continue
            if not stat.S_ISREG(metadata.st_mode) or path.suffix.lower() not in MPL_ARTIFACT_SUFFIXES:
                raise RepositoryTestStagingError("formal test artifact path contains source or an unsafe entry")
    except OSError:
        raise RepositoryTestStagingError("formal test artifact tree is unavailable") from None
    return True


def _make_tree_writable(root: Path, *, public_repository_link_scope=None) -> None:
    for path in (root, *root.rglob("*")):
        if path.is_symlink() and public_repository_link_scope is not None:
            public_repository_link_scope.validate_public_link(root, path)
            continue
        mode = stat.S_IMODE(path.stat().st_mode)
        if path.is_dir():
            path.chmod(mode | stat.S_IRUSR | stat.S_IWUSR | stat.S_IXUSR)
        else:
            path.chmod(mode | stat.S_IRUSR | stat.S_IWUSR)


def _git_environment(home: Path) -> dict[str, str]:
    return {
        "PATH": os.defpath,
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home / "xdg"),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_TERMINAL_PROMPT": "0",
        "LC_ALL": "C",
        "TZ": "UTC",
    }


def _run_git(
    repository: Path,
    arguments: tuple[str, ...],
    *,
    environment: dict[str, str],
    input_text: str | None = None,
) -> subprocess.CompletedProcess[str]:
    git_executable = shutil.which("git", path=os.defpath)
    if git_executable is None:
        raise RepositoryTestStagingError("Git is required to stage repository tests")
    try:
        return subprocess.run(
            (git_executable, "-C", str(repository), *arguments),
            env=environment,
            input=input_text,
            stdin=None if input_text is not None else subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=False,
            timeout=120,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise RepositoryTestStagingError("repository test patch staging failed") from error


def _django_selector_path(
    repository: Path,
    selector: str,
    *,
    environment: dict[str, str],
) -> PurePosixPath | None:
    if "::" in selector:
        return PurePosixPath(selector.split("::", 1)[0])
    match = re.fullmatch(r"[A-Za-z0-9_]+ \(([A-Za-z0-9_.]+)\)", selector.strip())
    if match is None:
        return None
    owner_parts = match.group(1).split(".")
    for length in range(len(owner_parts), 0, -1):
        candidate = PurePosixPath("tests", *owner_parts[:length]).with_suffix(".py")
        exists = _run_git(
            repository,
            ("cat-file", "-e", f"HEAD:{candidate}"),
            environment=environment,
        )
        if exists.returncode == 0:
            return candidate
    raise RepositoryTestStagingError("Django test selector has no baseline module")


def _authoritative_test_paths(
    repository: Path,
    patch_targets: tuple[PurePosixPath, ...],
    plan: RepositoryTestPlan,
    *,
    environment: dict[str, str],
) -> tuple[PurePosixPath, ...]:
    targets = list(patch_targets)
    if plan.runner is RepositoryTestRunner.SWEBENCH_PYTEST:
        additional_paths = plan.test_file_paths
    else:
        additional_paths = tuple(
            path
            for selector in (*plan.fail_to_pass, *plan.pass_to_pass)
            if (path := _django_selector_path(repository, selector, environment=environment))
            is not None
        )
    for path in additional_paths:
        if (
            path.is_absolute()
            or ".." in path.parts
            or path.suffix != ".py"
            or not is_repository_test_path(path)
        ):
            raise RepositoryTestStagingError("repository test selector has an unsafe path")
        if path not in targets:
            targets.append(path)
    return tuple(targets)


def stage_repository_test_candidate(
    *,
    candidate: Path,
    patch: Path,
    destination: Path,
    baseline_bundle: Path,
    baseline_revision: str,
    baseline_sha256: str,
    test_plan: RepositoryTestPlan,
    public_repository_link_scope=None,
    formal_test_artifact_directory=None,
) -> Path:
    """Stage candidate code over an authoritative bundle baseline, then add sealed tests."""

    if destination.exists():
        raise RepositoryTestStagingError("repository test staging destination already exists")
    if not isinstance(test_plan, RepositoryTestPlan):
        raise RepositoryTestStagingError("repository test plan is invalid")
    if public_repository_link_scope is not None:
        from agent_memory_lab.execution.new_five_public_links import NewFivePublicLinkScope
        if (type(public_repository_link_scope) is not NewFivePublicLinkScope
                or baseline_revision not in dict(public_repository_link_scope.task_revisions).values()):
            raise RepositoryTestStagingError("exact public repository link scope and revision required")
    artifact_name = None
    if formal_test_artifact_directory is not None:
        from agent_memory_lab.execution.new_five_native_build import MPL_ARTIFACT_DIRECTORY
        if (type(formal_test_artifact_directory) is not str
                or formal_test_artifact_directory != MPL_ARTIFACT_DIRECTORY
                or public_repository_link_scope is None
                or public_repository_link_scope.repo_id != "matplotlib"):
            raise RepositoryTestStagingError("only the exact finite Matplotlib output directory is admitted")
        artifact_name = "result_images"
    try:
        candidate_metadata = candidate.lstat()
    except OSError as error:
        raise RepositoryTestStagingError("candidate snapshot is unavailable") from error
    if stat.S_ISLNK(candidate_metadata.st_mode) or not stat.S_ISDIR(
        candidate_metadata.st_mode
    ):
        raise RepositoryTestStagingError("candidate snapshot must be a real directory")
    if artifact_name is not None:
        _validate_formal_artifact_directory(candidate / artifact_name)
    try:
        patch_text = patch.read_text(encoding="utf-8")
    except OSError as error:
        raise RepositoryTestStagingError("repository test patch is unavailable") from error
    try:
        patch_targets = repository_test_patch_targets(patch_text)
    except RepositoryTestPatchError as error:
        raise RepositoryTestStagingError(str(error)) from error
    if len(baseline_revision) != 40 or any(
        character not in "0123456789abcdef" for character in baseline_revision
    ):
        raise RepositoryTestStagingError("repository baseline revision is invalid")
    for source in candidate.rglob("*"):
        relative_source = source.relative_to(candidate)
        if relative_source.parts[0] == ".git":
            continue
        try:
            metadata = source.lstat()
        except OSError as error:
            raise RepositoryTestStagingError(
                "candidate snapshot changed during staging"
            ) from error
        if stat.S_ISLNK(metadata.st_mode) and public_repository_link_scope is not None:
            public_repository_link_scope.validate_public_link(candidate, source)
            continue
        if stat.S_ISLNK(metadata.st_mode) or not (
            stat.S_ISDIR(metadata.st_mode) or stat.S_ISREG(metadata.st_mode)
        ):
            raise RepositoryTestStagingError("candidate snapshot has an unsafe file type")
    control_home = destination.parent / f"{destination.name}-git-control-home"
    control_home.mkdir(mode=0o700)
    environment = _git_environment(control_home)
    git_executable = shutil.which("git", path=os.defpath)
    if git_executable is None:
        raise RepositoryTestStagingError("Git is required to stage repository tests")
    verified_bundle = control_home / "verified-repository.bundle"
    try:
        copy_verified_regular_file(
            baseline_bundle,
            verified_bundle,
            expected_sha256=baseline_sha256,
        )
        cloned = subprocess.run(
            (
                git_executable,
                "clone",
                "--quiet",
                "--no-checkout",
                "--no-local",
                str(verified_bundle),
                str(destination),
            ),
            env=environment,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=False,
            timeout=120,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise RepositoryTestStagingError("repository baseline clone failed") from error
    if cloned.returncode != 0:
        raise RepositoryTestStagingError("repository baseline clone failed")
    checked_out = _run_git(
        destination,
        ("checkout", "--quiet", "--detach", baseline_revision),
        environment=environment,
    )
    if checked_out.returncode != 0:
        raise RepositoryTestStagingError("repository baseline revision is unavailable")
    if artifact_name is not None:
        tracked = _run_git(destination, ("ls-tree", "-r", "--name-only", "HEAD", "--", artifact_name),
                           environment=environment)
        if tracked.returncode != 0 or tracked.stdout.strip():
            raise RepositoryTestStagingError("formal test artifact path must contain no tracked repository source")
    targets = _authoritative_test_paths(
        destination,
        patch_targets,
        test_plan,
        environment=environment,
    )
    for target in destination.iterdir():
        if target.name == ".git":
            continue
        if target.is_symlink() or target.is_file():
            target.unlink()
        else:
            shutil.rmtree(target)
    try:
        for source in candidate.iterdir():
            if source.name == ".git":
                continue
            target = destination / source.name
            if source.is_dir():
                shutil.copytree(source, target,
                    **({"symlinks": True} if public_repository_link_scope is not None else {}))
            else:
                shutil.copy2(source, target,
                    **({"follow_symlinks": False} if public_repository_link_scope is not None else {}))
    except OSError as error:
        raise RepositoryTestStagingError("candidate snapshot could not be staged") from error
    _make_tree_writable(destination,
        **({"public_repository_link_scope": public_repository_link_scope}
           if public_repository_link_scope is not None else {}))
    for target in targets:
        listed = _run_git(
            destination,
            ("ls-tree", "--name-only", "HEAD", "--", str(target)),
            environment=environment,
        )
        if listed.returncode != 0:
            raise RepositoryTestStagingError(
                "repository baseline test path could not be inspected"
            )
        if listed.stdout.strip() == str(target):
            completed = _run_git(
                destination,
                ("checkout", "--quiet", "HEAD", "--", str(target)),
                environment=environment,
            )
            if completed.returncode != 0:
                raise RepositoryTestStagingError(
                    "repository baseline test path could not be restored"
                )
            continue
        candidate_target = destination / Path(*target.parts)
        if candidate_target.is_dir():
            shutil.rmtree(candidate_target)
        elif candidate_target.exists():
            candidate_target.unlink()
    applied = _run_git(
        destination,
        ("apply", "--whitespace=nowarn", "-"),
        environment=environment,
        input_text=patch_text,
    )
    if applied.returncode != 0:
        raise RepositoryTestStagingError("authoritative repository test patch did not apply")
    if artifact_name is not None:
        output_directory = destination / artifact_name
        if _validate_formal_artifact_directory(output_directory):
            shutil.rmtree(output_directory)
        output_directory.mkdir(mode=0o755)
    if public_repository_link_scope is not None:
        for source in destination.rglob("*"):
            if source.is_symlink():
                public_repository_link_scope.validate_public_link(destination, source)
    return destination
