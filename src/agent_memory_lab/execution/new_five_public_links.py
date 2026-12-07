"""Explicit preservation of the finite committed Pylint/Matplotlib file links.

This is a capability passed at the production boundary, never a filesystem or
repository-name discovery rule. Missing policy means no capability. Literal
targets are immutable; remaining links must resolve through real directories
to a contained regular file, with no chain, directory link, or escaped target.
The ordinary candidate inventory separately hashes the target file's bytes.
"""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path, PurePosixPath
import posixpath
import re
import stat

POLICY_SCHEMA = "rsi-memory-v1.new-five-public-repository-links/v1"
SCOPE_SCHEMA = "rsi-memory-v1.new-five-public-link-scope/v1"
_REVISION = re.compile(r"[a-f0-9]{40}\Z")
_TASK = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,159}\Z")
_LINKS = {
    "pylint": (
        ("tests/functional/s/symlink/_binding/__init__.py", "../symlink_module/__init__.py"),
        ("tests/functional/s/symlink/_binding/symlink_module.py", "../symlink_module/symlink_module.py"),
    ),
    "matplotlib": tuple((f"lib/matplotlib/mpl-data/images/{name}-symbolic.svg", f"{name}.svg")
                        for name in ("back", "filesave", "forward", "help", "home", "move", "subplots", "zoom_to_rect")),
}


def public_link_policy(repo_id: str) -> dict:
    """Return a fresh exact declaration; only these two finite repos qualify."""
    if type(repo_id) is not str or repo_id not in _LINKS:
        raise ValueError("finite Pylint or Matplotlib public link policy required")
    return {"schema": POLICY_SCHEMA, "repo_id": repo_id,
            "scenario_id": f"swe-context-{repo_id}-online10-v1", "links": dict(_LINKS[repo_id])}


def validate_public_link_policy(value: dict, *, scenario_id: str) -> dict:
    if (type(value) is not dict or set(value) != {"schema", "repo_id", "scenario_id", "links"}
            or type(value.get("repo_id")) is not str or value["repo_id"] not in _LINKS
            or type(value.get("schema")) is not str or type(value.get("scenario_id")) is not str
            or type(scenario_id) is not str or scenario_id != value.get("scenario_id")
            or type(value.get("links")) is not dict
            or any(type(key) is not str or type(target) is not str for key, target in value["links"].items())
            or value != public_link_policy(value["repo_id"])):
        raise ValueError("exact finite public file-link declaration required")
    return value


def _identity(metadata):
    return (metadata.st_dev, metadata.st_ino, metadata.st_mode, metadata.st_size,
            metadata.st_mtime_ns, metadata.st_ctime_ns)


@dataclass(frozen=True, slots=True)
class NewFivePublicLinkScope:
    repo_id: str
    scenario_id: str
    task_revisions: tuple[tuple[str, str], ...]

    def __post_init__(self):
        if (type(self.repo_id) is not str or self.repo_id not in _LINKS
                or type(self.scenario_id) is not str
                or self.scenario_id != public_link_policy(self.repo_id)["scenario_id"]
                or type(self.task_revisions) is not tuple or not 1 <= len(self.task_revisions) <= 12
                or any(type(pair) is not tuple or len(pair) != 2
                       or type(pair[0]) is not str or not _TASK.fullmatch(pair[0])
                       or type(pair[1]) is not str or not _REVISION.fullmatch(pair[1])
                       for pair in self.task_revisions)
                or len({pair[0] for pair in self.task_revisions}) != len(self.task_revisions)):
            raise ValueError("exact typed finite public-link task/revision scope required")

    def metadata(self) -> dict:
        return {"schema": SCOPE_SCHEMA, "policy": public_link_policy(self.repo_id),
                "task_revisions": [{"task_id": task, "repository_revision": revision}
                                   for task, revision in self.task_revisions]}

    def require_scenario(self, scenario) -> None:
        from agent_memory_lab.models.benchmark import CodeStatePolicy, CodingTask, RepositoryScenario, TaskRepositorySource
        if (type(scenario) is not RepositoryScenario or type(scenario.coding_tasks) is not tuple or not scenario.coding_tasks
                or scenario.code_state_policy is not CodeStatePolicy.RESET):
            raise ValueError("public-link scope requires its exact typed repository scenario")
        expected = dict(self.task_revisions)
        tasks = scenario.coding_tasks
        if (any(type(task) is not CodingTask for task in tasks)
                or len({task.coding_task_id for task in tasks}) != len(tasks)
                or any(task.coding_task_id not in expected or type(task.repository_source) is not TaskRepositorySource
                       or task.repository_source.revision != expected[task.coding_task_id] for task in tasks)):
            raise ValueError("public-link task or bundled revision is outside its explicit scope")
        projected_id = (f"memory-probe-v1-{self.scenario_id}-{tasks[0].coding_task_id}"
                        if len(tasks) == 1 else None)
        if scenario.scenario_id != self.scenario_id and scenario.scenario_id != projected_id:
            raise ValueError("public-link scenario must be original or its exact single-task projection")

    def validate_public_link(self, root: Path, path: Path) -> dict:
        """Describe one unchanged allowed link without following any link.

        Parent-directory descriptors and O_NOFOLLOW anchor both the link and
        target. Pre/post lstat/fstat observations reject replacement races;
        only a literal, contained, direct regular-file target is admitted.
        """
        if not isinstance(root, Path):
            raise ValueError("public-link root must be a Path")
        if not isinstance(path, Path) or not root.is_absolute() or not path.is_absolute():
            raise ValueError("absolute ordinary public-link root and path required")
        if root.is_symlink() or not root.is_dir():
            raise ValueError("public-link root must be an ordinary real directory")
        # tempfile may return an OS ancestor alias such as /var -> /private/var.
        # Canonicalize the already-real root; all paths *inside* it are opened
        # component-by-component without following links below this boundary.
        canonical_root = root.resolve(strict=True)
        try:
            relative = path.relative_to(root)
        except ValueError:
            raise ValueError("public file link escaped its candidate root") from None
        name = relative.as_posix()
        expected = dict(_LINKS[self.repo_id]).get(name)
        if (expected is None or ".." in relative.parts or "." in relative.parts
                or PurePosixPath(name).as_posix() != name):
            raise ValueError("candidate link is outside the finite committed public allowlist")
        if not hasattr(os, "O_NOFOLLOW") or not hasattr(os, "O_DIRECTORY"):
            raise ValueError("nofollow directory descriptors required for public links")
        directory_flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY
        root_before = root.lstat()
        descriptors = []
        named_directories = []
        try:
            root_fd = os.open(canonical_root, directory_flags)
            descriptors.append(root_fd)
            if _identity(os.fstat(root_fd)) != _identity(root_before):
                raise ValueError("public-link root changed while opening")

            def parent(parts):
                current = root_fd
                for part in parts[:-1]:
                    before = os.stat(part, dir_fd=current, follow_symlinks=False)
                    if not stat.S_ISDIR(before.st_mode):
                        raise ValueError("public file-link ancestors must be real directories")
                    opened = os.open(part, directory_flags, dir_fd=current)
                    descriptors.append(opened)
                    if _identity(os.fstat(opened)) != _identity(before):
                        raise ValueError("public file-link ancestor changed while opening")
                    named_directories.append((current, part, before))
                    current = opened
                return current, parts[-1]

            link_parent, leaf = parent(relative.parts)
            link_before = os.stat(leaf, dir_fd=link_parent, follow_symlinks=False)
            if not stat.S_ISLNK(link_before.st_mode):
                raise ValueError("public file-link observation requires an actual symlink")
            literal = os.readlink(leaf, dir_fd=link_parent)
            if literal != expected or PurePosixPath(literal).is_absolute():
                raise ValueError("committed public file-link literal changed")
            target_relative = PurePosixPath(posixpath.normpath((PurePosixPath(name).parent / literal).as_posix()))
            if target_relative.is_absolute() or ".." in target_relative.parts or not target_relative.parts:
                raise ValueError("public file-link target escaped its root")
            target_parent, target_leaf = parent(target_relative.parts)
            target_before = os.stat(target_leaf, dir_fd=target_parent, follow_symlinks=False)
            if not stat.S_ISREG(target_before.st_mode):
                raise ValueError("public file-link target must be a direct regular file")
            target_fd = os.open(target_leaf, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=target_parent)
            descriptors.append(target_fd)
            if _identity(os.fstat(target_fd)) != _identity(target_before):
                raise ValueError("public file-link target changed while opening")
            if (_identity(os.stat(leaf, dir_fd=link_parent, follow_symlinks=False)) != _identity(link_before)
                    or os.readlink(leaf, dir_fd=link_parent) != literal
                    or _identity(os.stat(target_leaf, dir_fd=target_parent, follow_symlinks=False)) != _identity(target_before)
                    or _identity(os.fstat(target_fd)) != _identity(target_before)
                    or _identity(root.lstat()) != _identity(root_before)):
                raise ValueError("public file-link observation changed while validating")
            for descriptor, part, before in named_directories:
                if _identity(os.stat(part, dir_fd=descriptor, follow_symlinks=False)) != _identity(before):
                    raise ValueError("public file-link ancestor changed while validating")
            return {"path": name, "kind": "public-file-symlink", "mode": stat.S_IMODE(link_before.st_mode), "target": literal}
        except (OSError, RuntimeError) as error:
            raise ValueError("public file-link validation failed closed") from error
        finally:
            for descriptor in reversed(descriptors):
                os.close(descriptor)


def scope_from_core(core: dict) -> NewFivePublicLinkScope | None:
    if type(core) is not dict:
        raise ValueError("typed task-environment core required")
    if "public_repository_links" not in core:
        return None
    policy = validate_public_link_policy(core["public_repository_links"], scenario_id=core.get("scenario_id"))
    tasks = core.get("tasks")
    if type(tasks) is not dict or not tasks or any(type(value) is not dict for value in tasks.values()):
        raise ValueError("public-link core requires exact task/revision metadata")
    return NewFivePublicLinkScope(policy["repo_id"], core["scenario_id"],
                                 tuple((task, row.get("repository_revision")) for task, row in sorted(tasks.items())))
