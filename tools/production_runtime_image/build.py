"""Prepare an exact build context and build the pinned production Agent image."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import tarfile
import tempfile
import uuid
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from tools.production_runtime_image.constants import (
    AI_WIKI_ARCHIVE_PREFIX,
    AI_WIKI_ARCHIVE_SHA256,
    AI_WIKI_COMMIT,
    DEFAULT_EVALUATOR_IMAGE_TAG,
    DEFAULT_IMAGE_TAG,
    DERIVATIVE_ROOTFS_DIFF_ID,
    EVALUATOR_BASE_CONTENT_ID,
    EVALUATOR_BASE_LOCAL_TAG,
    PARENT_RUNTIME_PARENT_IMAGE_CONTENT_ID,
    PARENT_RUNTIME_ROOTFS_DIFF_IDS,
    PROVIDER_BASE_CONTENT_ID,
    PROVIDER_BASE_LOCAL_TAG,
    TARGET_PLATFORM,
)
from tools.production_runtime_image.lock import (
    LOCK_PATH as LOCK_PATH,
    ProductionImageLock,
    load_production_image_lock,
)

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
TOOL_ROOT = Path(__file__).resolve().parent
_BUILD_ASSETS = (
    "Dockerfile",
    "agent-image-admission.json",
    "assemble_ai_wiki.py",
    "deterministic_zipapp.py",
    "production-image.lock.json",
    "requirements.lock",
    "evaluator-image-admission.json",
    "validate_build_outputs.py",
)
_HARNESS_SOURCE_FILES = (
    Path("src/agent_memory_lab/__init__.py"),
    Path("src/agent_memory_lab/authentication/__init__.py"),
    Path("src/agent_memory_lab/authentication/models.py"),
    Path("src/agent_memory_lab/authentication/official_oauth.py"),
    Path("src/agent_memory_lab/execution/__init__.py"),
    Path("src/agent_memory_lab/execution/agent_session_trace.py"),
    Path("src/agent_memory_lab/execution/bounded_subprocess.py"),
    Path("src/agent_memory_lab/execution/hook_dispatch_evidence.py"),
    Path("src/agent_memory_lab/execution/hook_dispatch_relay.py"),
    Path("src/agent_memory_lab/execution/host_deadline.py"),
    Path("src/agent_memory_lab/execution/tool_mediator.py"),
    Path("src/agent_memory_lab/models/__init__.py"),
    Path("src/agent_memory_lab/models/agent.py"),
    Path("src/agent_memory_lab/models/agent_setup.py"),
    Path("src/agent_memory_lab/models/execution.py"),
    Path("src/agent_memory_lab/models/feedback.py"),
    Path("src/agent_memory_lab/models/hook_dispatch.py"),
    Path("src/agent_memory_lab/models/immutability.py"),
    Path("src/agent_memory_lab/models/memory.py"),
    Path("src/agent_memory_lab/models/policies.py"),
    Path("src/agent_memory_lab/models/tool_mediator.py"),
)
_RUNTIME_SOURCE_FILES = (
    "aiwiki_toolkit_client.py",
    "aiwiki_toolkit_mediator_server.py",
    "hook_dispatch_client.py",
    "hook_dispatch_mediator_server.py",
)
CommandRunner = Callable[..., subprocess.CompletedProcess[str]]
_PARENT_HARNESS_SOURCE_PROBE = r"""
import hashlib
import json
from pathlib import Path

root = Path("/opt/agent-memory-lab/harness-src")
entries = tuple(sorted(root.rglob("*"), key=lambda path: path.as_posix()))
if not root.is_dir() or any(
    path.is_symlink() or not (path.is_dir() or path.is_file())
    for path in entries
):
    raise SystemExit(70)
files = tuple(path for path in entries if path.is_file())
path_digest = hashlib.sha256()
source_digest = hashlib.sha256()
described = []
for path in files:
    relative = path.relative_to(root).as_posix()
    content = path.read_bytes()
    path_digest.update(relative.encode("utf-8"))
    path_digest.update(b"\0")
    source_digest.update(relative.encode("utf-8"))
    source_digest.update(b"\0")
    source_digest.update(content)
    source_digest.update(b"\0")
    described.append({
        "path": relative,
        "sha256": hashlib.sha256(content).hexdigest(),
    })
print(json.dumps({
    "file_count": len(files),
    "files": described,
    "path_set_sha256": path_digest.hexdigest(),
    "source_sha256": source_digest.hexdigest(),
}, sort_keys=True, separators=(",", ":")))
""".strip()


@dataclass(frozen=True)
class HarnessSourceClosureDescriptor:
    """Content and path commitments for one complete harness source closure."""

    files: tuple[tuple[str, str], ...]
    file_count: int
    path_set_sha256: str
    source_sha256: str


@dataclass(frozen=True)
class _TemporaryImageTagIntent:
    scope: str
    tag: str
    expected_content_id: str


def compute_harness_source_sha256() -> str:
    """Hash the exact harness source closure without mutating the filesystem."""

    return _compute_harness_source_sha256(read_harness_source_closure())


def compute_harness_source_path_set_sha256() -> str:
    """Hash the canonical complete set of paths independently of file contents."""

    return describe_harness_source_closure(read_harness_source_closure()).path_set_sha256


def read_harness_source_closure() -> tuple[tuple[Path, bytes], ...]:
    """Read every file that must be present in the production harness closure."""

    entries = [
        (relative_path.relative_to("src"), (REPOSITORY_ROOT / relative_path).read_bytes())
        for relative_path in sorted(
            set(_HARNESS_SOURCE_FILES),
            key=lambda path: path.as_posix(),
        )
    ]
    entries.extend(
        (Path("runtime") / name, (TOOL_ROOT / "runtime" / name).read_bytes())
        for name in _RUNTIME_SOURCE_FILES
    )
    return tuple(entries)


def describe_harness_source_closure(
    source_closure: tuple[tuple[Path, bytes], ...],
) -> HarnessSourceClosureDescriptor:
    """Return canonical path, per-file, and full-content commitments."""

    canonical = tuple(sorted(source_closure, key=lambda entry: entry[0].as_posix()))
    paths = tuple(path.as_posix() for path, _content in canonical)
    if (
        not canonical
        or len(paths) != len(set(paths))
        or any(
            path.is_absolute() or ".." in path.parts or not path.parts
            for path, _content in canonical
        )
    ):
        raise ValueError("harness source closure paths are invalid")
    path_digest = hashlib.sha256()
    for path in paths:
        path_digest.update(path.encode("utf-8"))
        path_digest.update(b"\0")
    return HarnessSourceClosureDescriptor(
        files=tuple(
            (path.as_posix(), hashlib.sha256(content).hexdigest()) for path, content in canonical
        ),
        file_count=len(canonical),
        path_set_sha256=path_digest.hexdigest(),
        source_sha256=_compute_harness_source_sha256(canonical),
    )


def validate_harness_source_derivative(
    *,
    parent: HarnessSourceClosureDescriptor,
    current: HarnessSourceClosureDescriptor,
    lock: ProductionImageLock,
) -> tuple[str, ...]:
    """Require the same complete path set and exactly the locked replacements."""

    if (
        type(parent) is not HarnessSourceClosureDescriptor
        or type(current) is not HarnessSourceClosureDescriptor
        or type(lock) is not ProductionImageLock
    ):
        raise TypeError("derivative source validation inputs are invalid")
    if (
        parent.file_count != lock.parent_harness_source_file_count
        or current.file_count != lock.harness_source_file_count
        or parent.path_set_sha256 != lock.parent_harness_source_path_set_sha256
        or current.path_set_sha256 != lock.harness_source_path_set_sha256
        or tuple(path for path, _digest in parent.files)
        != tuple(path for path, _digest in current.files)
    ):
        raise RuntimeError("parent and current harness source path sets differ")
    if (
        parent.source_sha256 != lock.parent_harness_source_sha256
        or current.source_sha256 != lock.harness_source_sha256
    ):
        raise RuntimeError("parent or current full harness source closure differs")
    changes = tuple(
        (path, parent_digest, current_digest)
        for (path, parent_digest), (current_path, current_digest) in zip(
            parent.files,
            current.files,
            strict=True,
        )
        if parent_digest != current_digest and path == current_path
    )
    expected = tuple(
        (entry.path, entry.parent_content_sha256, entry.content_sha256)
        for entry in lock.harness_source_overlay
    )
    if changes != expected:
        raise RuntimeError("harness source changes are not exactly the locked overlay")
    return tuple(path for path, _parent, _current in changes)


def expected_parent_runtime_labels(
    lock: ProductionImageLock,
) -> dict[str, str]:
    """Return the exact label set cryptographically bound by the parent ID."""

    if type(lock) is not ProductionImageLock:
        raise TypeError("lock must be a ProductionImageLock")
    return {
        "org.agent-memory-lab.ai-wiki-archive-sha256": lock.ai_wiki_archive_sha256,
        "org.agent-memory-lab.ai-wiki-artifact-sha256": lock.ai_wiki_artifact_sha256,
        "org.agent-memory-lab.ai-wiki-commit": lock.ai_wiki_commit,
        "org.agent-memory-lab.harness-source-sha256": (lock.parent_harness_source_sha256),
        "org.agent-memory-lab.image-role": "formal-agent-runtime",
        "org.agent-memory-lab.parent-runtime-image-content-id": (
            PARENT_RUNTIME_PARENT_IMAGE_CONTENT_ID
        ),
        "org.agent-memory-lab.provider-base-image": lock.provider_base_image,
        "org.agent-memory-lab.python-builder-image": lock.python_builder_image,
        "org.agent-memory-lab.target-platform": lock.target_platform,
        "org.agent-memory-lab.tool-surface": ("aiwiki-toolkit:record-reuse,record-reuse-check"),
    }


def expected_derivative_runtime_labels(
    lock: ProductionImageLock,
) -> dict[str, str]:
    """Return the exact inherited-plus-derivative label set for the current image."""

    labels = expected_parent_runtime_labels(lock)
    labels["org.agent-memory-lab.harness-source-sha256"] = lock.harness_source_sha256
    labels["org.agent-memory-lab.parent-runtime-image-content-id"] = (
        lock.parent_runtime_image_content_id
    )
    return labels


def validate_parent_runtime_image_inspection(
    inspection: dict[str, object],
    lock: ProductionImageLock,
) -> None:
    """Require the exact immutable parent, including all provider and runtime layers."""

    _validate_image_identity_and_platform(
        inspection,
        expected_content_id=lock.parent_runtime_image_content_id,
        expected_platform=lock.target_platform,
        role="parent runtime",
    )
    if _inspection_labels(inspection) != expected_parent_runtime_labels(lock):
        raise RuntimeError("parent runtime image labels differ from the exact contract")
    if _inspection_layers(inspection) != PARENT_RUNTIME_ROOTFS_DIFF_IDS:
        raise RuntimeError("parent runtime image full rootfs differs from the exact contract")


def validate_derivative_runtime_image_inspection(
    inspection: dict[str, object],
    lock: ProductionImageLock,
) -> None:
    """Require the parent layer closure plus the sole exact derivative layer."""

    _validate_image_identity_and_platform(
        inspection,
        expected_content_id=lock.image_content_id,
        expected_platform=lock.target_platform,
        role="derivative runtime",
    )
    if _inspection_labels(inspection) != expected_derivative_runtime_labels(lock):
        raise RuntimeError("derivative runtime image labels differ from the exact contract")
    expected_layers = (*PARENT_RUNTIME_ROOTFS_DIFF_IDS, DERIVATIVE_ROOTFS_DIFF_ID)
    if _inspection_layers(inspection) != expected_layers:
        raise RuntimeError("derivative runtime image full rootfs differs from the exact contract")


def derivative_build_command(
    *,
    build_context: Path,
    current_harness_context: Path,
    image_archive: Path,
    image_tag: str,
    parent_oci_layout: Path,
    lock: ProductionImageLock,
) -> list[str]:
    """Construct the fixed offline build command for one reproducibility pass."""

    return [
        "docker",
        "build",
        "--network=none",
        "--no-cache",
        "--platform",
        lock.target_platform,
        "--pull=false",
        "--provenance=false",
        (f"--output=type=docker,dest={image_archive},rewrite-timestamp=true"),
        "--build-context",
        f"current-harness={current_harness_context}",
        "--build-context",
        (
            f"verified-parent=oci-layout://{parent_oci_layout}"
            f"@{lock.parent_runtime_image_content_id}"
        ),
        "--build-arg",
        f"HARNESS_SOURCE_SHA256={lock.harness_source_sha256}",
        "--build-arg",
        "PARENT_IMAGE=verified-parent",
        "--build-arg",
        f"PARENT_IMAGE_CONTENT_ID={lock.parent_runtime_image_content_id}",
        "--build-arg",
        f"SOURCE_DATE_EPOCH={lock.source_date_epoch}",
        "--tag",
        image_tag,
        "--file",
        str(build_context / "Dockerfile"),
        str(build_context),
    ]


def _validate_image_identity_and_platform(
    inspection: dict[str, object],
    *,
    expected_content_id: str,
    expected_platform: str,
    role: str,
) -> None:
    if type(inspection) is not dict:
        raise RuntimeError(f"{role} image inspection is invalid")
    platform = f"{inspection.get('Os')}/{inspection.get('Architecture')}"
    if inspection.get("Id") != expected_content_id or platform != expected_platform:
        raise RuntimeError(f"{role} image identity or platform differs")


def _inspection_labels(inspection: dict[str, object]) -> dict[str, str]:
    config = inspection.get("Config")
    if type(config) is not dict or type(config.get("Labels")) is not dict:
        raise RuntimeError("image inspection labels are invalid")
    labels = config["Labels"]
    if any(type(key) is not str or type(value) is not str for key, value in labels.items()):
        raise RuntimeError("image inspection labels are invalid")
    return labels


def _inspection_layers(inspection: dict[str, object]) -> tuple[str, ...]:
    rootfs = inspection.get("RootFS")
    if type(rootfs) is not dict or type(rootfs.get("Layers")) is not list:
        raise RuntimeError("image inspection rootfs is invalid")
    layers = rootfs["Layers"]
    if any(type(value) is not str for value in layers):
        raise RuntimeError("image inspection rootfs is invalid")
    return tuple(layers)


def prepare_build_context(
    *,
    ai_wiki_repository: Path,
    output_root: Path,
    runner: CommandRunner = subprocess.run,
) -> str:
    """Create a disposable context without reading AI Wiki working-tree files."""

    if not ai_wiki_repository.is_dir() or not (ai_wiki_repository / ".git").exists():
        raise ValueError("ai_wiki_repository must be a Git worktree")
    if output_root.exists() and any(output_root.iterdir()):
        raise ValueError("output_root must be absent or empty")
    output_root.mkdir(parents=True, exist_ok=True)
    archive_path = output_root / "ai-wiki-toolkit-b6607b0.tar"
    git_environment = {
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "HOME": str(output_root / "git-home"),
        "LC_ALL": "C",
        "PATH": os.environ.get("PATH", os.defpath),
    }
    Path(git_environment["HOME"]).mkdir(mode=0o700)
    runner(
        [
            "git",
            "-C",
            str(ai_wiki_repository),
            "cat-file",
            "-e",
            f"{AI_WIKI_COMMIT}^{{commit}}",
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=15,
        env=git_environment,
    )
    runner(
        [
            "git",
            "-C",
            str(ai_wiki_repository),
            "archive",
            "--format=tar",
            f"--prefix={AI_WIKI_ARCHIVE_PREFIX}",
            f"--output={archive_path}",
            AI_WIKI_COMMIT,
            "pyproject.toml",
            "LICENSE",
            "src",
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
        env=git_environment,
    )
    if _sha256(archive_path) != AI_WIKI_ARCHIVE_SHA256:
        raise RuntimeError("exact AI Wiki Git archive hash mismatch")
    _validate_archive_members(archive_path)

    for name in _BUILD_ASSETS:
        shutil.copy2(TOOL_ROOT / name, output_root / name)
    shutil.copytree(
        TOOL_ROOT / "runtime",
        output_root / "runtime",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )

    source_closure = _read_harness_source_closure()
    harness_root = output_root / "harness-src"
    manifest_files: list[dict[str, str]] = []
    for destination_relative, content in source_closure:
        destination = harness_root / destination_relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(content)
        destination.chmod(0o444)
        manifest_files.append(
            {
                "path": destination_relative.as_posix(),
                "sha256": hashlib.sha256(content).hexdigest(),
            }
        )
    harness_source_sha256 = _compute_harness_source_sha256(source_closure)
    (output_root / "harness-source-manifest.json").write_text(
        json.dumps(
            {
                "files": manifest_files,
                "harness_source_sha256": harness_source_sha256,
                "schema_version": "agent-memory-lab.harness-image-source/v1",
            },
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        + "\n",
        encoding="utf-8",
    )
    return harness_source_sha256


def _read_harness_source_closure() -> tuple[tuple[Path, bytes], ...]:
    return read_harness_source_closure()


def _compute_harness_source_sha256(
    source_closure: tuple[tuple[Path, bytes], ...],
) -> str:
    digest = hashlib.sha256()
    for destination_relative, content in source_closure:
        digest.update(destination_relative.as_posix().encode("utf-8"))
        digest.update(b"\0")
        digest.update(content)
        digest.update(b"\0")
    return digest.hexdigest()


def resolve_artifact_sha256(
    *,
    ai_wiki_repository: Path,
    runner: CommandRunner = subprocess.run,
) -> str:
    """Build only the unpinned export so its deterministic hash can be reviewed."""

    with tempfile.TemporaryDirectory(prefix="aml-production-image-resolve-") as directory:
        root = Path(directory)
        context = root / "context"
        output = root / "output"
        prepare_build_context(
            ai_wiki_repository=ai_wiki_repository,
            output_root=context,
            runner=runner,
        )
        environment = _docker_environment(root)
        _require_local_provider_image(runner=runner, environment=environment)
        runner(
            [
                "docker",
                "build",
                "--platform",
                TARGET_PLATFORM,
                "--pull=false",
                "--provenance=false",
                "--target",
                "unpinned-artifact-export",
                "--output",
                f"type=local,dest={output}",
                str(context),
            ],
            check=True,
            text=True,
            timeout=300,
            env=environment,
        )
        artifact = output / "aiwiki-toolkit.pyz"
        contract = json.loads((output / "tool-contract.json").read_bytes())
        observed = _sha256(artifact)
        if contract.get("content_sha256") != observed:
            raise RuntimeError("exported artifact and contract hashes differ")
        return observed


def build_image(
    *,
    image_tag: str = DEFAULT_IMAGE_TAG,
    evaluator_image_tag: str = DEFAULT_EVALUATOR_IMAGE_TAG,
    runner: CommandRunner = subprocess.run,
) -> dict[str, str]:
    """Build twice from one verified parent, then atomically promote the exact result."""

    lock = _load_lock(require_artifact_pin=True)
    with tempfile.TemporaryDirectory(prefix="aml-production-image-derivative-") as directory:
        root = Path(directory)
        build_context, current_harness, current = prepare_derivative_build_context(root / "source")
        environment = _docker_environment(root)
        parent_inspection = _inspect_local_image(
            lock.parent_runtime_image_content_id,
            runner=runner,
            environment=environment,
        )
        validate_parent_runtime_image_inspection(parent_inspection, lock)
        evaluator_inspection = _inspect_local_image(
            evaluator_image_tag,
            runner=runner,
            environment=environment,
        )
        validate_evaluator_runtime_image_inspection(evaluator_inspection, lock)
        previous_promotion_target = _capture_verified_promotion_target(
            image_tag,
            runner=runner,
            environment=environment,
            lock=lock,
        )
        parent_oci_layout = _export_verified_parent_oci_layout(
            output_root=root / "parent-oci-export",
            runner=runner,
            environment=environment,
            lock=lock,
        )
        parent = _probe_parent_harness_source(
            lock.parent_runtime_image_content_id,
            runner=runner,
            environment=environment,
        )
        validate_harness_source_derivative(
            parent=parent,
            current=current,
            lock=lock,
        )

        scope = uuid.uuid4().hex
        build_tags = (
            f"agent-memory-lab-derivative-build:{scope}-one",
            f"agent-memory-lab-derivative-build:{scope}-two",
        )
        cleanup_intents: list[_TemporaryImageTagIntent] = []
        failure: BaseException | None = None
        result: dict[str, str] | None = None
        try:
            built_content_ids: list[str] = []
            for index, build_tag in enumerate(build_tags, start=1):
                _require_temporary_image_tag_absent(
                    build_tag,
                    runner=runner,
                    environment=environment,
                )
                archive = root / f"agent-image-{index}.tar"
                runner(
                    derivative_build_command(
                        build_context=build_context,
                        current_harness_context=current_harness,
                        image_archive=archive,
                        image_tag=build_tag,
                        parent_oci_layout=parent_oci_layout,
                        lock=lock,
                    ),
                    check=True,
                    text=True,
                    timeout=300,
                    env=environment,
                )
                cleanup_intents.append(
                    _TemporaryImageTagIntent(
                        scope=scope,
                        tag=build_tag,
                        expected_content_id=lock.image_content_id,
                    )
                )
                runner(
                    ["docker", "image", "load", "--input", str(archive)],
                    check=True,
                    capture_output=True,
                    text=True,
                    timeout=120,
                    env=environment,
                )
                inspection = _inspect_local_image(
                    build_tag,
                    runner=runner,
                    environment=environment,
                )
                validate_derivative_runtime_image_inspection(inspection, lock)
                built_content_ids.append(inspection["Id"])
            if len(set(built_content_ids)) != 1 or built_content_ids[0] != lock.image_content_id:
                raise RuntimeError(
                    "two no-cache derivative builds did not produce one locked identity"
                )
            _promote_derivative_image(
                image_tag=image_tag,
                previous_content_id=previous_promotion_target,
                runner=runner,
                environment=environment,
                lock=lock,
            )
            result = {
                "ai_wiki_artifact_sha256": lock.ai_wiki_artifact_sha256,
                "harness_source_sha256": lock.harness_source_sha256,
                "image_content_id": lock.image_content_id,
                "image_tag": image_tag,
                "platform": lock.target_platform,
                "evaluator_image_content_id": lock.evaluator_image_content_id,
                "evaluator_image_tag": evaluator_image_tag,
            }
        except BaseException as error:
            failure = error
        cleanup_failure = _remove_temporary_image_tags(
            cleanup_intents,
            runner=runner,
            environment=environment,
        )
        if cleanup_failure is not None:
            raise cleanup_failure from failure
        if failure is not None:
            raise failure
        if result is None:
            raise RuntimeError("derivative image build did not produce a result")
        return result


def prepare_derivative_build_context(
    output_root: Path,
) -> tuple[Path, Path, HarnessSourceClosureDescriptor]:
    """Stage the exact recipe and complete current closure in a disposable root."""

    if output_root.exists() and any(output_root.iterdir()):
        raise ValueError("output_root must be absent or empty")
    build_context = output_root / "build"
    current_harness = output_root / "current-harness"
    build_context.mkdir(parents=True)
    current_harness.mkdir(parents=True)
    shutil.copy2(TOOL_ROOT / "Derivative.Dockerfile", build_context / "Dockerfile")
    source_closure = read_harness_source_closure()
    for relative_path, content in source_closure:
        destination = current_harness / relative_path
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(content)
        destination.chmod(0o444)
    return (
        build_context,
        current_harness,
        describe_harness_source_closure(source_closure),
    )


def _export_verified_parent_oci_layout(
    *,
    output_root: Path,
    runner: CommandRunner,
    environment: dict[str, str],
    lock: ProductionImageLock,
) -> Path:
    """Export the exact local parent into a validated registry-free OCI layout."""

    output_root.mkdir(parents=True)
    archive_path = output_root / "parent-image.tar"
    layout_root = output_root / "layout"
    runner(
        [
            "docker",
            "image",
            "save",
            "--output",
            str(archive_path),
            lock.parent_runtime_image_content_id,
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=180,
        env=environment,
    )
    _extract_and_validate_parent_oci_archive(
        archive_path=archive_path,
        layout_root=layout_root,
        lock=lock,
    )
    return layout_root


def _extract_and_validate_parent_oci_archive(
    *,
    archive_path: Path,
    layout_root: Path,
    lock: ProductionImageLock,
) -> None:
    """Extract only a bounded OCI layout and verify every content-addressed blob."""

    try:
        archive = tarfile.open(archive_path, "r:*")  # noqa: SIM115
    except (OSError, tarfile.TarError):
        raise RuntimeError("exact parent OCI archive is invalid") from None
    with archive:
        members = archive.getmembers()
        normalized_names: list[str] = []
        total_size = 0
        for member in members:
            name = member.name.rstrip("/")
            path = PurePosixPath(name)
            valid_blob = (
                len(path.parts) == 3
                and path.parts[:2] == ("blobs", "sha256")
                and _is_sha256(path.parts[2])
            )
            valid_directory = name in {"blobs", "blobs/sha256"} and member.isdir()
            valid_top_file = (
                name in {"index.json", "manifest.json", "oci-layout"} and member.isfile()
            )
            if (
                not name
                or path.is_absolute()
                or ".." in path.parts
                or name != path.as_posix()
                or not (valid_blob or valid_directory or valid_top_file)
                or (valid_blob and not member.isfile())
                or member.issym()
                or member.islnk()
            ):
                raise RuntimeError("exact parent OCI archive contains an unsafe member")
            normalized_names.append(name)
            if member.isfile():
                total_size += member.size
        if (
            not members
            or len(normalized_names) != len(set(normalized_names))
            or len(members) > 64
            or total_size > 1024 * 1024 * 1024
            or not {"index.json", "manifest.json", "oci-layout"}.issubset(normalized_names)
        ):
            raise RuntimeError("exact parent OCI archive is incomplete")
        layout_root.mkdir(parents=True)
        for member, name in zip(members, normalized_names, strict=True):
            destination = layout_root.joinpath(*PurePosixPath(name).parts)
            if member.isdir():
                destination.mkdir(parents=True, exist_ok=True)
                continue
            source = archive.extractfile(member)
            if source is None:
                raise RuntimeError("exact parent OCI archive is invalid")
            destination.parent.mkdir(parents=True, exist_ok=True)
            with source, destination.open("wb") as output:
                shutil.copyfileobj(source, output, length=1024 * 1024)
            destination.chmod(0o444)
    _validate_parent_oci_layout(layout_root, lock)


def _validate_parent_oci_layout(
    layout_root: Path,
    lock: ProductionImageLock,
) -> None:
    layout = _read_json_value(layout_root / "oci-layout")
    index = _read_json_value(layout_root / "index.json")
    legacy_manifest = _read_json_value(layout_root / "manifest.json")
    if layout != {"imageLayoutVersion": "1.0.0"}:
        raise RuntimeError("exact parent OCI layout version is invalid")
    if (
        type(index) is not dict
        or set(index) != {"manifests", "mediaType", "schemaVersion"}
        or not _is_oci_schema_version_two(index.get("schemaVersion"))
        or index.get("mediaType") != "application/vnd.oci.image.index.v1+json"
        or type(index.get("manifests")) is not list
        or len(index["manifests"]) != 1
        or type(legacy_manifest) is not list
        or len(legacy_manifest) != 1
    ):
        raise RuntimeError("exact parent OCI index is invalid")
    manifest_descriptor = _validate_oci_descriptor(
        index["manifests"][0],
        expected_media_type="application/vnd.docker.distribution.manifest.v2+json",
    )
    if manifest_descriptor["digest"] != lock.parent_runtime_image_content_id:
        raise RuntimeError("exact parent OCI manifest identity differs")
    manifest_path = _blob_path(layout_root, manifest_descriptor["digest"])
    if (
        manifest_path.stat().st_size != manifest_descriptor["size"]
        or f"sha256:{_sha256(manifest_path)}" != manifest_descriptor["digest"]
    ):
        raise RuntimeError("exact parent OCI manifest blob differs")
    manifest = _read_json_value(manifest_path)
    if (
        type(manifest) is not dict
        or set(manifest) != {"config", "layers", "mediaType", "schemaVersion"}
        or not _is_oci_schema_version_two(manifest["schemaVersion"])
        or manifest["mediaType"] != "application/vnd.docker.distribution.manifest.v2+json"
        or type(manifest["layers"]) is not list
        or len(manifest["layers"]) != len(PARENT_RUNTIME_ROOTFS_DIFF_IDS)
    ):
        raise RuntimeError("exact parent OCI manifest is invalid")
    config_descriptor = _validate_oci_descriptor(
        manifest["config"],
        expected_media_type="application/vnd.docker.container.image.v1+json",
    )
    layer_descriptors = tuple(
        _validate_oci_descriptor(
            descriptor,
            expected_media_type=("application/vnd.docker.image.rootfs.diff.tar.gzip"),
        )
        for descriptor in manifest["layers"]
    )
    legacy_entry = legacy_manifest[0]
    if (
        type(legacy_entry) is not dict
        or set(legacy_entry) != {"Config", "Layers", "RepoTags"}
        or legacy_entry["Config"]
        != ("blobs/sha256/" + str(config_descriptor["digest"]).removeprefix("sha256:"))
        or legacy_entry["Layers"]
        != [
            "blobs/sha256/" + str(descriptor["digest"]).removeprefix("sha256:")
            for descriptor in layer_descriptors
        ]
        or legacy_entry["RepoTags"] is not None
    ):
        raise RuntimeError("exact parent OCI legacy manifest differs")
    descriptors = (config_descriptor, *layer_descriptors)
    referenced_blobs = {manifest_descriptor["digest"]}
    for descriptor in descriptors:
        blob_path = _blob_path(layout_root, descriptor["digest"])
        if (
            blob_path.stat().st_size != descriptor["size"]
            or f"sha256:{_sha256(blob_path)}" != descriptor["digest"]
        ):
            raise RuntimeError("exact parent OCI referenced blob differs")
        referenced_blobs.add(descriptor["digest"])
    config = _read_json_value(_blob_path(layout_root, config_descriptor["digest"]))
    _validate_parent_oci_config(config, lock)
    observed_blobs = {
        f"sha256:{path.name}"
        for path in (layout_root / "blobs" / "sha256").iterdir()
        if path.is_file()
    }
    if observed_blobs != referenced_blobs:
        raise RuntimeError("exact parent OCI layout contains unreferenced blobs")


def _validate_parent_oci_config(
    value: object,
    lock: ProductionImageLock,
) -> None:
    """Bind OCI config semantics to the already-inspected exact parent contract."""

    if type(value) is not dict:
        raise RuntimeError("exact parent OCI config is invalid")
    runtime_config = value.get("config")
    rootfs = value.get("rootfs")
    expected_os, expected_architecture = lock.target_platform.split("/", maxsplit=1)
    if (
        value.get("os") != expected_os
        or value.get("architecture") != expected_architecture
        or type(runtime_config) is not dict
        or runtime_config.get("Labels") != expected_parent_runtime_labels(lock)
        or type(rootfs) is not dict
        or set(rootfs) != {"diff_ids", "type"}
        or rootfs.get("type") != "layers"
        or type(rootfs.get("diff_ids")) is not list
        or tuple(rootfs["diff_ids"]) != PARENT_RUNTIME_ROOTFS_DIFF_IDS
    ):
        raise RuntimeError("exact parent OCI config differs from the parent contract")


def _is_oci_schema_version_two(value: object) -> bool:
    return type(value) is int and value == 2


def _validate_oci_descriptor(
    value: object,
    *,
    expected_media_type: str,
) -> dict[str, object]:
    if (
        type(value) is not dict
        or not {"digest", "mediaType", "size"}.issubset(value)
        or not set(value).issubset({"annotations", "digest", "mediaType", "size"})
        or value["mediaType"] != expected_media_type
        or type(value["digest"]) is not str
        or not value["digest"].startswith("sha256:")
        or not _is_sha256(value["digest"].removeprefix("sha256:"))
        or type(value["size"]) is not int
        or value["size"] <= 0
        or (
            "annotations" in value
            and (
                type(value["annotations"]) is not dict
                or any(
                    type(key) is not str or type(item) is not str
                    for key, item in value["annotations"].items()
                )
            )
        )
    ):
        raise RuntimeError("exact parent OCI descriptor is invalid")
    return value


def _blob_path(layout_root: Path, digest: object) -> Path:
    if (
        type(digest) is not str
        or not digest.startswith("sha256:")
        or not _is_sha256(digest.removeprefix("sha256:"))
    ):
        raise RuntimeError("exact parent OCI blob digest is invalid")
    path = layout_root / "blobs" / "sha256" / digest.removeprefix("sha256:")
    if not path.is_file():
        raise RuntimeError("exact parent OCI referenced blob is unavailable")
    return path


def _read_json_value(path: Path) -> object:
    try:
        return json.loads(
            path.read_bytes(),
            object_pairs_hook=_unique_json_object,
            parse_constant=lambda _value: (_ for _ in ()).throw(ValueError()),
        )
    except (OSError, TypeError, ValueError, json.JSONDecodeError):
        raise RuntimeError("exact parent OCI JSON is invalid") from None


def _unique_json_object(
    pairs: list[tuple[str, object]],
) -> dict[str, object]:
    value: dict[str, object] = {}
    for key, item in pairs:
        if type(key) is not str or key in value:
            raise ValueError
        value[key] = item
    return value


def validate_evaluator_runtime_image_inspection(
    inspection: dict[str, object],
    lock: ProductionImageLock,
) -> None:
    """Cross-check the existing evaluator without rebuilding or retagging it."""

    _validate_image_identity_and_platform(
        inspection,
        expected_content_id=lock.evaluator_image_content_id,
        expected_platform=lock.target_platform,
        role="evaluator runtime",
    )


def _inspect_local_image(
    reference: str,
    *,
    runner: CommandRunner,
    environment: dict[str, str],
) -> dict[str, object]:
    completed = runner(
        [
            "docker",
            "image",
            "inspect",
            "--format",
            "{{json .}}",
            reference,
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=15,
        env=environment,
    )
    try:
        value = json.loads(completed.stdout)
    except (TypeError, ValueError, json.JSONDecodeError):
        raise RuntimeError("local image inspection is invalid") from None
    if type(value) is not dict:
        raise RuntimeError("local image inspection is invalid")
    return value


def _inspect_optional_local_image(
    reference: str,
    *,
    runner: CommandRunner,
    environment: dict[str, str],
) -> dict[str, object] | None:
    completed = runner(
        [
            "docker",
            "image",
            "inspect",
            "--format",
            "{{json .}}",
            reference,
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=15,
        env=environment,
    )
    if completed.returncode != 0:
        if "no such image" in completed.stderr.lower():
            return None
        raise RuntimeError("local image presence inspection is ambiguous")
    try:
        value = json.loads(completed.stdout)
    except (TypeError, ValueError, json.JSONDecodeError):
        raise RuntimeError("local image presence inspection is invalid") from None
    if type(value) is not dict:
        raise RuntimeError("local image presence inspection is invalid")
    return value


def _capture_verified_promotion_target(
    image_tag: str,
    *,
    runner: CommandRunner,
    environment: dict[str, str],
    lock: ProductionImageLock,
) -> str | None:
    inspection = _inspect_optional_local_image(
        image_tag,
        runner=runner,
        environment=environment,
    )
    if inspection is None:
        return None
    content_id = inspection.get("Id")
    if content_id == lock.parent_runtime_image_content_id:
        validate_parent_runtime_image_inspection(inspection, lock)
    elif content_id == lock.image_content_id:
        validate_derivative_runtime_image_inspection(inspection, lock)
    else:
        raise RuntimeError("promotion target is bound to an unrecognized local image")
    return content_id


def _promote_derivative_image(
    *,
    image_tag: str,
    previous_content_id: str | None,
    runner: CommandRunner,
    environment: dict[str, str],
    lock: ProductionImageLock,
) -> None:
    current_content_id = _capture_verified_promotion_target(
        image_tag,
        runner=runner,
        environment=environment,
        lock=lock,
    )
    if current_content_id != previous_content_id:
        raise RuntimeError("promotion target changed before promotion")
    arguments = [
        "docker",
        "image",
        "tag",
        lock.image_content_id,
        image_tag,
    ]
    try:
        runner(
            arguments,
            check=True,
            capture_output=True,
            text=True,
            timeout=15,
            env=environment,
        )
    except Exception as error:
        observed = _inspect_optional_local_image(
            image_tag,
            runner=runner,
            environment=environment,
        )
        observed_content_id = None if observed is None else observed.get("Id")
        if observed_content_id == lock.image_content_id:
            validate_derivative_runtime_image_inspection(observed, lock)
            return
        if observed_content_id == previous_content_id:
            raise
        raise RuntimeError(
            "promotion target changed concurrently after an ambiguous failure"
        ) from error
    promoted = _inspect_local_image(
        image_tag,
        runner=runner,
        environment=environment,
    )
    validate_derivative_runtime_image_inspection(promoted, lock)


def _probe_parent_harness_source(
    parent_image: str,
    *,
    runner: CommandRunner,
    environment: dict[str, str],
) -> HarnessSourceClosureDescriptor:
    completed = runner(
        [
            "docker",
            "run",
            "--rm",
            "--network",
            "none",
            "--pull",
            "never",
            "--read-only",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--entrypoint",
            "python",
            parent_image,
            "-c",
            _PARENT_HARNESS_SOURCE_PROBE,
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
        env=environment,
    )
    try:
        value = json.loads(completed.stdout)
    except (TypeError, ValueError, json.JSONDecodeError):
        raise RuntimeError("parent harness source probe is invalid") from None
    return _parse_harness_source_descriptor(value)


def _parse_harness_source_descriptor(
    value: object,
) -> HarnessSourceClosureDescriptor:
    if (
        type(value) is not dict
        or set(value) != {"file_count", "files", "path_set_sha256", "source_sha256"}
        or type(value["file_count"]) is not int
        or type(value["files"]) is not list
        or not _is_sha256(value["path_set_sha256"])
        or not _is_sha256(value["source_sha256"])
    ):
        raise RuntimeError("parent harness source probe is invalid")
    files: list[tuple[str, str]] = []
    for item in value["files"]:
        if (
            type(item) is not dict
            or set(item) != {"path", "sha256"}
            or type(item["path"]) is not str
            or not item["path"]
            or item["path"].startswith("/")
            or ".." in Path(item["path"]).parts
            or not _is_sha256(item["sha256"])
        ):
            raise RuntimeError("parent harness source probe is invalid")
        files.append((item["path"], item["sha256"]))
    if value["file_count"] != len(files) or tuple(path for path, _digest in files) != tuple(
        sorted({path for path, _digest in files})
    ):
        raise RuntimeError("parent harness source probe is invalid")
    path_digest = hashlib.sha256()
    for path, _digest in files:
        path_digest.update(path.encode("utf-8"))
        path_digest.update(b"\0")
    if path_digest.hexdigest() != value["path_set_sha256"]:
        raise RuntimeError("parent harness source probe is invalid")
    return HarnessSourceClosureDescriptor(
        files=tuple(files),
        file_count=value["file_count"],
        path_set_sha256=value["path_set_sha256"],
        source_sha256=value["source_sha256"],
    )


def _remove_temporary_image_tags(
    intents: list[_TemporaryImageTagIntent],
    *,
    runner: CommandRunner,
    environment: dict[str, str],
) -> RuntimeError | None:
    failed: list[str] = []
    for intent in reversed(intents):
        if not intent.tag.startswith(f"agent-memory-lab-derivative-build:{intent.scope}-"):
            failed.append(intent.tag)
            continue
        try:
            observed = _inspect_optional_image_content_id(
                intent.tag,
                runner=runner,
                environment=environment,
            )
        except BaseException:
            failed.append(intent.tag)
            continue
        if observed is None:
            continue
        if observed != intent.expected_content_id:
            failed.append(intent.tag)
            continue
        with suppress(Exception):
            runner(
                ["docker", "image", "rm", intent.tag],
                check=False,
                capture_output=True,
                text=True,
                timeout=30,
                env=environment,
            )
        try:
            remaining = _inspect_optional_image_content_id(
                intent.tag,
                runner=runner,
                environment=environment,
            )
        except BaseException:
            failed.append(intent.tag)
        else:
            if remaining is not None:
                failed.append(intent.tag)
    if failed:
        return RuntimeError("temporary derivative image tags were not removed")
    return None


def _require_temporary_image_tag_absent(
    tag: str,
    *,
    runner: CommandRunner,
    environment: dict[str, str],
) -> None:
    if (
        _inspect_optional_image_content_id(
            tag,
            runner=runner,
            environment=environment,
        )
        is not None
    ):
        raise RuntimeError("temporary derivative image tag already exists")


def _inspect_optional_image_content_id(
    tag: str,
    *,
    runner: CommandRunner,
    environment: dict[str, str],
) -> str | None:
    completed = runner(
        [
            "docker",
            "image",
            "inspect",
            "--format",
            "{{.Id}}",
            tag,
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=15,
        env=environment,
    )
    if completed.returncode != 0:
        if "no such image" in completed.stderr.lower():
            return None
        raise RuntimeError("temporary image tag inspection is ambiguous")
    content_id = completed.stdout.strip()
    if not content_id.startswith("sha256:") or not _is_sha256(content_id.removeprefix("sha256:")):
        raise RuntimeError("temporary image tag inspection is invalid")
    return content_id


def _load_lock(*, require_artifact_pin: bool) -> ProductionImageLock:
    lock = load_production_image_lock()
    if require_artifact_pin and lock.ai_wiki_artifact_sha256 == "0" * 64:
        raise RuntimeError("production image lock does not contain an exact artifact hash")
    return lock


def _validate_archive_members(archive_path: Path) -> None:
    with tarfile.open(archive_path, "r:") as archive:
        members = archive.getmembers()
    if not members or any(
        (
            member.name != AI_WIKI_ARCHIVE_PREFIX.rstrip("/")
            and not member.name.startswith(AI_WIKI_ARCHIVE_PREFIX)
        )
        or member.name.startswith("/")
        or ".." in Path(member.name).parts
        or member.issym()
        or member.islnk()
        or not (member.isdir() or member.isfile())
        for member in members
    ):
        raise RuntimeError("exact AI Wiki archive contains an unsafe member")
    required = {
        f"{AI_WIKI_ARCHIVE_PREFIX}LICENSE",
        f"{AI_WIKI_ARCHIVE_PREFIX}pyproject.toml",
        f"{AI_WIKI_ARCHIVE_PREFIX}src/ai_wiki_toolkit/cli.py",
    }
    if not required.issubset({member.name for member in members}):
        raise RuntimeError("exact AI Wiki archive is incomplete")


def _docker_environment(root: Path) -> dict[str, str]:
    home = root / "docker-home"
    configuration = root / "docker-config"
    home.mkdir(mode=0o700)
    configuration.mkdir(mode=0o700)
    desktop_buildx = Path("/Applications/Docker.app/Contents/Resources/cli-plugins/docker-buildx")
    if desktop_buildx.is_file():
        plugin_root = configuration / "cli-plugins"
        plugin_root.mkdir(mode=0o700)
        (plugin_root / "docker-buildx").symlink_to(desktop_buildx)
    return {
        "DOCKER_BUILDKIT": "1",
        "DOCKER_CONFIG": str(configuration),
        "HOME": str(home),
        "PATH": os.environ.get("PATH", os.defpath),
    }


def _require_local_provider_image(
    *,
    runner: CommandRunner,
    environment: dict[str, str],
) -> None:
    inspection = runner(
        [
            "docker",
            "image",
            "inspect",
            "--format",
            "{{.Id}} {{.Os}}/{{.Architecture}}",
            PROVIDER_BASE_LOCAL_TAG,
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=15,
        env=environment,
    )
    if inspection.stdout.strip() != f"{PROVIDER_BASE_CONTENT_ID} {TARGET_PLATFORM}":
        raise RuntimeError("local provider tag differs from the exact production base digest")


def _require_local_evaluator_image(
    *,
    runner: CommandRunner,
    environment: dict[str, str],
) -> None:
    inspection = runner(
        [
            "docker",
            "image",
            "inspect",
            "--format",
            "{{.Id}} {{.Os}}/{{.Architecture}}",
            EVALUATOR_BASE_LOCAL_TAG,
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=15,
        env=environment,
    )
    if inspection.stdout.strip() != f"{EVALUATOR_BASE_CONTENT_ID} {TARGET_PLATFORM}":
        raise RuntimeError("local evaluator base differs from its exact digest")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _is_sha256(value: object) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(character in "0123456789abcdef" for character in value)
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--ai-wiki-repository", type=Path)
    parser.add_argument("--tag", default=DEFAULT_IMAGE_TAG)
    parser.add_argument("--evaluator-tag", default=DEFAULT_EVALUATOR_IMAGE_TAG)
    parser.add_argument("--resolve-artifact-sha256", action="store_true")
    arguments = parser.parse_args()
    if arguments.resolve_artifact_sha256:
        if arguments.ai_wiki_repository is None:
            parser.error("--ai-wiki-repository is required only to resolve an artifact hash")
        result = {
            "ai_wiki_artifact_sha256": resolve_artifact_sha256(
                ai_wiki_repository=arguments.ai_wiki_repository
            )
        }
    else:
        result = build_image(
            image_tag=arguments.tag,
            evaluator_image_tag=arguments.evaluator_tag,
        )
    print(json.dumps(result, allow_nan=False, sort_keys=True, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
