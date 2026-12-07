"""Provider-free evaluator for the pinned CL Bench Python repository sequence."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import posixpath
import re
import stat
import subprocess
import tarfile
from typing import Any, Iterator
from uuid import uuid4
import xml.etree.ElementTree as ET

from agent_memory_lab.repository_scenario.test_patch import (
    is_repository_test_path,
    repository_test_patch_targets,
)

DATASET_SHA256 = "1c52e4104140d5a3539af68d4b34e16ea71c2d9a5fb1743aca18d58a8f30b533"
EXCLUDED = "jazzband__tablib-540"
REPOSITORIES = {"jazzband/tablib", "jd/tenacity"}
PARTITIONS = {"target": "FAIL_TO_PASS", "regression": "PASS_TO_PASS"}
WORKDIR = "/testbed"
OWNER_LABEL = "org.agent-memory-lab.clbench-owner"
CANDIDATE_ROOT = "/tmp/clbench-candidate"
XML_PATH = "/tmp/clbench-evaluation.xml"
XML_LIMIT = 4 * 1024 * 1024
IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}\Z")
COMMIT = re.compile(r"[0-9a-f]{40}\Z")
GENERATED = {".git", ".pytest_cache", ".mypy_cache", ".ruff_cache", "__pycache__"}
TEST_CONFIG = {"pytest.ini", "pyproject.toml", "setup.cfg", "tox.ini", ".coveragerc"}


class CLBenchEvaluationError(RuntimeError):
    """A local evaluator operation or its evidence did not close."""


def _valid_row(row: dict) -> None:
    repo = row.get("repo")
    instance = row.get("instance_id", "")
    if (repo not in REPOSITORIES or instance == EXCLUDED
            or not re.fullmatch(re.escape(repo.replace("/", "__")) + r"-\d+", instance)):
        raise ValueError("unsupported CL Bench instance")
    if (not COMMIT.fullmatch(row.get("base_commit", ""))
            or row.get("runtime_mode") != "git_pr" or row.get("workdir") != WORKDIR
            or row.get("init_submodules") is not False or row.get("test_command") != "pytest"
            or row.get("test_timeout") not in (180, 240, 300)):
        raise ValueError("unexpected pinned CL Bench runtime")


def load_dataset(path: Path) -> dict[str, dict]:
    """Accept only the pinned official file and return the admitted rows."""
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != DATASET_SHA256:
        raise ValueError("official CL Bench dataset bytes differ from pin")
    rows: dict[str, dict] = {}
    for line in raw.splitlines():
        row = json.loads(line)
        instance = row["instance_id"]
        if instance == EXCLUDED:
            continue
        _valid_row(row)
        if instance in rows:
            raise ValueError("duplicate CL Bench instance")
        rows[instance] = row
    if len(rows) != 18:
        raise ValueError("unexpected admitted CL Bench dataset size")
    return rows


def _docker(*args: str, data: bytes | None = None, timeout: int = 120,
            quiet: bool = False) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        ("docker", *args), input=data, stdin=subprocess.DEVNULL if data is None else None,
        stdout=subprocess.DEVNULL if quiet else subprocess.PIPE, stderr=subprocess.DEVNULL,
        timeout=timeout, check=False,
    )


def _require(result: subprocess.CompletedProcess[bytes], stage: str) -> bytes:
    if result.returncode:
        raise CLBenchEvaluationError(stage)
    return result.stdout or b""


def _save(path: Path, body: dict) -> None:
    with path.open("x", encoding="utf-8") as file:
        json.dump(body, file, sort_keys=True, indent=2)
        file.write("\n")


@dataclass
class _Container:
    name: str = field(default_factory=lambda: "aml-clbench-" + uuid4().hex)
    token: str = field(default_factory=lambda: uuid4().hex)

    def execute(self, *argv: str, data: bytes | None = None, cwd: str = WORKDIR,
                timeout: int = 120, quiet: bool = False, env: tuple[str, ...] = ()):
        return _docker(
            "exec", "-i", "-w", cwd, *(arg for item in env for arg in ("-e", item)),
            self.name, "/bin/bash", "-lc", 'exec "$@"', "clbench", *argv,
            data=data, timeout=timeout, quiet=quiet,
        )

    def _matching_ids(self, *, owned: bool) -> list[str]:
        args = ["ps", "-aq", "--no-trunc", "--filter", f"name=^/{self.name}$"]
        if owned:
            args.extend(("--filter", f"label={OWNER_LABEL}={self.token}"))
        out = _require(_docker(*args), "docker_exact_query_failed").decode("ascii").splitlines()
        if len(out) > 1 or any(not re.fullmatch(r"[0-9a-f]{64}", entry) for entry in out):
            raise CLBenchEvaluationError("unexpected_docker_exact_query")
        return out

    def cleanup(self) -> dict:
        owned = self._matching_ids(owned=True)
        removal = _docker("rm", "-f", "-v", owned[0]).returncode if owned else None
        absent = not self._matching_ids(owned=False)
        return {"name": self.name, "container_id": owned[0] if owned else None,
                "remove_exit": removal, "absent": absent}


@contextmanager
def _container(row: dict, image_id: str, request: Path, closure: Path) -> Iterator[_Container]:
    if not IMAGE_ID.fullmatch(image_id):
        raise ValueError("expected immutable local Docker image ID")
    item = _Container()
    _save(request, {"name": item.name, "token": item.token, "image_id": image_id,
                    "instance_id": row["instance_id"], "network": "none"})
    try:
        _require(_docker(
            "create", "--pull=never", "--network=none", "--cap-drop=ALL", "--pids-limit", "256",
            "--security-opt=no-new-privileges:true", "--name", item.name,
            "--label", f"{OWNER_LABEL}={item.token}", "-w", WORKDIR,
            "--entrypoint", "/bin/sleep", image_id, "7200",
        ), "docker_create_failed")
        _require(_docker("start", item.name), "docker_start_failed")
        _require(item.execute("git", "-c", f"safe.directory={WORKDIR}", "checkout",
                              "--detach", "--force", row["base_commit"]), "base_checkout_failed")
        checked = _require(item.execute("git", "-c", f"safe.directory={WORKDIR}",
                                        "rev-parse", "HEAD"), "base_head_unavailable")
        if checked.decode("ascii").strip() != row["base_commit"]:
            raise CLBenchEvaluationError("base_head_mismatch")
        _require(item.execute("git", "-c", f"safe.directory={WORKDIR}", "clean", "-fd"),
                 "base_clean_failed")
        yield item
    finally:
        try:
            result = item.cleanup()
        except (CLBenchEvaluationError, OSError, subprocess.TimeoutExpired):
            result = {"name": item.name, "absent": False, "reason": "cleanup_unverified"}
        _save(closure, result)


def _entries(root: Path) -> Iterator[tuple[Path, str, int, bytes]]:
    if root.is_symlink() or not root.is_dir():
        raise ValueError("expected ordinary candidate directory")
    for parent, directories, filenames in os.walk(root, followlinks=False):
        folder = Path(parent)
        files = [name for name in filenames if name not in GENERATED]
        for name in tuple(directories):
            if name in GENERATED or (folder / name).is_symlink():
                directories.remove(name)
                if name not in GENERATED:
                    files.append(name)
        for name in sorted(files):
            file = folder / name
            path = file.relative_to(root)
            mode = file.lstat().st_mode
            if stat.S_ISREG(mode):
                yield path, "file", 0o755 if mode & 0o111 else 0o644, file.read_bytes()
            elif stat.S_ISLNK(mode):
                link = os.readlink(file)
                target = PurePosixPath(posixpath.normpath(posixpath.join(path.parent.as_posix(), link)))
                if target.is_absolute() or target.parts[:1] == ("..",):
                    raise ValueError("candidate link escapes repository")
                yield path, "link", 0o777, os.fsencode(link)
            else:
                raise ValueError("candidate contains unsupported file type")
        directories.sort()


def tree_sha256(workspace: Path) -> str:
    digest = hashlib.sha256()
    for path, kind, mode, data in _entries(workspace):
        digest.update(json.dumps((path.as_posix(), kind, mode, len(data))).encode("ascii") + b"\n")
        digest.update(data)
    return digest.hexdigest()


def checkout(row: dict, image_id: str, dest: Path, audit: Path) -> str:
    """Export only the official base commit's source tree to a new solver workspace."""
    _valid_row(row)
    if dest.exists() or dest.is_symlink() or audit.exists() or audit.is_symlink():
        raise ValueError("checkout workspace and audit must be exclusive")
    request = audit.with_name(audit.stem + "-request.json")
    try:
        with _container(row, image_id, request, audit) as item:
            archive = _require(item.execute("git", "-c", f"safe.directory={WORKDIR}", "archive",
                                            "--format=tar", row["base_commit"]), "base_archive_failed")
            dest.mkdir(parents=True, mode=0o700)
            with tarfile.open(fileobj=io.BytesIO(archive), mode="r:") as source:
                members = source.getmembers()
                if any(".git" in PurePosixPath(member.name).parts for member in members):
                    raise CLBenchEvaluationError("solver_archive_contains_git_metadata")
                source.extractall(dest, members=members, filter="data")
    except (OSError, subprocess.TimeoutExpired, tarfile.TarError):
        raise CLBenchEvaluationError("solver_checkout_unavailable") from None
    if json.loads(audit.read_text())["absent"] is not True:
        raise CLBenchEvaluationError("solver_checkout_cleanup_unverified")
    return tree_sha256(dest)


def _apply(item: _Container, patch: bytes, stage: str) -> None:
    if patch:
        _require(item.execute("git", "-c", f"safe.directory={WORKDIR}", "apply",
                              "--whitespace=nowarn", "-", data=patch), stage)


def _base_links(item: _Container) -> dict[str, bytes]:
    git = ("git", "-c", f"safe.directory={WORKDIR}")
    entries = _require(item.execute(*git, "ls-tree", "-rz", "HEAD"), "base_tree_unavailable")
    result = {}
    for entry in entries.split(b"\0"):
        if entry.startswith(b"120000 blob "):
            source, path = entry.split(b"\t", 1)
            blob = source.rsplit(b" ", 1)[-1].decode("ascii")
            result[os.fsdecode(path)] = _require(
                item.execute(*git, "cat-file", "blob", blob), "base_link_unavailable",
            )
    return result


def _candidate_patch(item: _Container, candidate: Path, protected: set[str]) -> tuple[bytes, int]:
    tar_data = io.BytesIO()
    links = {}
    with tarfile.open(fileobj=tar_data, mode="w") as archive:
        for path, kind, mode, data in _entries(candidate):
            member = tarfile.TarInfo(path.as_posix())
            member.mode = mode
            if kind == "link":
                member.type = tarfile.SYMTYPE
                member.linkname = os.fsdecode(data)
                archive.addfile(member)
                links[path.as_posix()] = data
            else:
                member.size = len(data)
                archive.addfile(member, io.BytesIO(data))
    if links != _base_links(item):
        raise CLBenchEvaluationError("candidate_links_differ_from_base")
    _require(item.execute("mkdir", "-m", "700", CANDIDATE_ROOT), "candidate_stage_create_failed")
    _require(item.execute("tar", "-xf", "-", "--no-same-owner", "-C", CANDIDATE_ROOT,
                          data=tar_data.getvalue()), "candidate_stage_extract_failed")
    git = ("git", "-c", f"safe.directory={WORKDIR}", "-c", "core.autocrlf=false",
           "-c", "core.filemode=true", "--git-dir=/testbed/.git", f"--work-tree={CANDIDATE_ROOT}")
    env = ("GIT_INDEX_FILE=/tmp/clbench-candidate.index",)
    cwd = CANDIDATE_ROOT
    _require(item.execute(*git, "read-tree", "HEAD", cwd=cwd, env=env), "candidate_index_failed")
    _require(item.execute(*git, "add", "-A", "--", ".", cwd=cwd, env=env), "candidate_index_add_failed")
    changed = _require(item.execute(*git, "diff", "--cached", "--name-only", "-z", "--no-renames",
                                    "HEAD", "--", ".", cwd=cwd, env=env), "candidate_path_query_failed")
    paths = [os.fsdecode(path) for path in changed.split(b"\0") if path]
    ignored = [path for path in paths if path in protected or PurePosixPath(path).name in TEST_CONFIG
               or is_repository_test_path(PurePosixPath(path))]
    exclusions = [f":(exclude,literal){path}" for path in ignored]
    patch = _require(item.execute(*git, "diff", "--cached", "--binary", "--no-renames", "--no-ext-diff",
                                  "HEAD", "--", ".", *exclusions, cwd=cwd, env=env), "candidate_diff_failed")
    return patch, len(ignored)


def _targets(row: dict, key: str) -> tuple[str, ...]:
    nodes = tuple(row[key])
    if len(set(nodes)) != len(nodes):
        raise CLBenchEvaluationError("duplicate_declared_test_nodes")
    for node in nodes:
        path, marker, suffix = node.partition("::")
        relative = PurePosixPath(path)
        if (not marker or not suffix or path.startswith("-") or relative.is_absolute()
                or ".." in relative.parts or relative.suffix != ".py"):
            raise CLBenchEvaluationError("invalid_declared_test_node")
    return nodes


def _xml_key(node: str) -> tuple[str, str]:
    path, bracket, parameters = node.partition("[")
    names = path.split("::")
    names[0] = names[0].removesuffix(".py").replace("/", ".")
    return ".".join(names[:-1]), names[-1] + bracket + parameters


def _scores(xml: bytes, partitions: dict[str, tuple[str, ...]], exit_code: int) -> dict[str, Any]:
    tests: dict[tuple[str | None, str | None], list[str]] = {}
    for case in ET.fromstring(xml).iter("testcase"):
        status = "pass"
        if case.find("error") is not None or case.find("skipped") is not None:
            status = "unknown"
        elif case.find("failure") is not None:
            status = "fail"
        tests.setdefault((case.get("classname"), case.get("name")), []).append(status)
    expected = {_xml_key(node) for nodes in partitions.values() for node in nodes}
    complete_exit = exit_code in (0, 1) and tests.keys() <= expected
    result: dict[str, Any] = {}
    for partition, nodes in partitions.items():
        outcomes = [tests.get(_xml_key(node), []) for node in nodes]
        passed = outcomes.count(["pass"])
        failed = outcomes.count(["fail"])
        unknown = len(nodes) - passed - failed
        known = bool(nodes) and complete_exit and not unknown
        result[partition] = not failed if known else None
        result[f"{partition}_counts"] = {"passed": passed, "failed": failed, "unknown": unknown}
    if (exit_code == 0 and any(result[part] is False for part in partitions)
            or exit_code == 1 and all(result[part] is True for part in partitions)):
        result.update(dict.fromkeys(partitions))
    return result


def _run_tests(item: _Container, row: dict) -> dict:
    partitions = {partition: _targets(row, key) for partition, key in PARTITIONS.items()}
    any_nodes = tuple(dict.fromkeys(node for nodes in partitions.values() for node in nodes))
    if not any_nodes:
        raise CLBenchEvaluationError("no_exact_test_nodes")
    if len({_xml_key(node) for node in any_nodes}) != len(any_nodes):
        raise CLBenchEvaluationError("ambiguous_junit_test_identity")
    timeout = row["test_timeout"]
    ordered = {}
    wanted = set(any_nodes)
    for file in dict.fromkeys(node.split("::", 1)[0] for node in any_nodes):
        collection = item.execute("pytest", "--collect-only", "-q", "--color=no", file,
                                  timeout=timeout)
        if collection.returncode:
            ordered.clear()
            break
        for line in collection.stdout.decode("utf-8", errors="replace").splitlines():
            node = line.strip()
            if node in wanted:
                ordered[node] = None
    ordered.update(dict.fromkeys(any_nodes))
    execution = item.execute("pytest", f"--junitxml={XML_PATH}", *ordered.keys(),
                             timeout=timeout, quiet=True)
    xml = _require(item.execute("head", "-c", str(XML_LIMIT + 1), XML_PATH), "junit_missing")
    if len(xml) > XML_LIMIT:
        raise CLBenchEvaluationError("junit_exceeds_limit")
    return {**_scores(xml, partitions, execution.returncode), "pytest_exit": execution.returncode,
            "junit_sha256": hashlib.sha256(xml).hexdigest()}


def evaluate(row: dict, image_id: str, candidate: Path | None, output: Path,
             *, reference: bool = False) -> dict:
    """Evaluate only in the owned, isolated image and close its exact identity."""
    _valid_row(row)
    if reference and candidate is not None:
        raise ValueError("reference evaluation and candidate evaluation are mutually exclusive")
    if not IMAGE_ID.fullmatch(image_id):
        raise ValueError("expected immutable local Docker image ID")
    output.mkdir(parents=True, exist_ok=False, mode=0o700)
    audit = output / "container-cleanup.json"
    result: dict[str, Any] = {"instance_id": row["instance_id"], "provider_called": False,
                              "target": None, "regression": None,
                              "mode": "reference" if reference else "candidate" if candidate else "base"}
    try:
        with _container(row, image_id, output / "container-request.json", audit) as item:
            test_patch = row["test_patch"]
            protected = {path.as_posix() for path in repository_test_patch_targets(test_patch)}
            protected.update(node.split("::", 1)[0] for key in PARTITIONS.values() for node in _targets(row, key))
            if candidate is not None:
                patch, ignored = _candidate_patch(item, candidate, protected)
                _apply(item, patch, "candidate_patch_failed")
                result["candidate_patch_sha256"] = hashlib.sha256(patch).hexdigest()
                result["ignored_protected_file_count"] = ignored
            elif reference:
                _apply(item, row["patch"].encode("utf-8"), "reference_patch_failed")
            _apply(item, test_patch.encode("utf-8"), "official_test_patch_failed")
            result.update(_run_tests(item, row))
    except CLBenchEvaluationError as exc:
        result["reason"] = str(exc)
    except subprocess.TimeoutExpired:
        result["reason"] = "evaluation_timeout"
    except (OSError, ValueError, ET.ParseError):
        result["reason"] = "evaluation_input_or_evidence_unavailable"
    cleanup = json.loads(audit.read_text()) if audit.is_file() else {"absent": False}
    absent = cleanup.get("absent") is True
    if not absent:
        result.update({"target": None, "regression": None, "reason": "evaluator_cleanup_unverified"})
    result["owned_evaluator_cleanup"] = [cleanup]
    result["owned_absence_verified"] = absent
    result["lifecycle"] = {"exact_owned_absence": absent}
    result["evaluator_absence"] = {"status": "absent" if absent else "unverified"}
    _save(output / "receipt.json", result)
    return result
