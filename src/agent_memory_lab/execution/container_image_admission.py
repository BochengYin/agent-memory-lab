"""Trusted, credential-free admission of one immutable local container image."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import subprocess
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path, PurePosixPath
from typing import Any

from agent_memory_lab.models.agent_setup import ResolvedToolArtifact
from agent_memory_lab.models.memory import validate_stable_identifier

DockerCommandRunner = Callable[..., subprocess.CompletedProcess[str]]
ContainerIdentityFactory = Callable[[], tuple[str, str]]
MonotonicClock = Callable[[], float]
Sleeper = Callable[[float], None]

_DOCKER_COMMAND_TIMEOUT_SECONDS = 30.0
_AMBIGUOUS_CREATE_RECONCILIATION_SECONDS = 2 * _DOCKER_COMMAND_TIMEOUT_SECONDS
_RECONCILIATION_POLL_SECONDS = 0.05
_MAX_PROBE_OUTPUT_BYTES = 1024 * 1024
_IMAGE_REFERENCE = re.compile(r"[a-z0-9][a-z0-9._:/-]*@sha256:[0-9a-f]{64}")
_IMAGE_CONTENT_ID = re.compile(r"sha256:[0-9a-f]{64}")
_PLATFORM = re.compile(r"[a-z0-9][a-z0-9._-]*/[a-z0-9][a-z0-9._-]*")
_CONTAINER_ID = re.compile(r"[0-9a-f]{64}")
_CONTAINER_NAME = re.compile(r"[a-z0-9][a-z0-9_.-]{0,127}")
_OWNER_LABEL_KEY = "agent-memory-lab.image-admission-owner"
_TRUSTED_ADMISSION_TOKEN = object()

_IMAGE_PROBE_SCRIPT = r"""
import hashlib
import json
import platform
import subprocess
import shutil
from importlib import metadata
from pathlib import Path

MANIFEST_PATH = Path("/opt/agent-memory-lab/image-admission.json")
SAFE_ENV = {"HOME": "/tmp", "PATH": "/usr/local/bin:/usr/bin:/bin"}

manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
if manifest.get("schema_version") != 1:
    raise SystemExit("invalid image admission manifest schema")
if platform.python_version() != manifest.get("python_version"):
    raise SystemExit("Python version differs from image admission manifest")

def observed_version(entry):
    completed = subprocess.run(
        [entry["executable_path"], *entry.get("version_arguments", ["--version"])],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
        env=SAFE_ENV,
    )
    if completed.returncode != 0:
        raise SystemExit("version probe failed")
    value = completed.stdout.strip() or completed.stderr.strip()
    if value != entry["version"]:
        raise SystemExit("version differs from image admission manifest")
    return value

node = manifest["node"]
if node is None:
    if shutil.which("node", path=SAFE_ENV["PATH"]) is not None:
        raise SystemExit("Node exists but image admission manifest declares it absent")
    node_version = None
else:
    node_version = observed_version(
        {
            "executable_path": node["executable_path"],
            "version_arguments": node.get("version_arguments", ["--version"]),
            "version": node["version"],
        }
    )
cli_versions = []
for entry in manifest["cli_versions"]:
    cli_versions.append(
        {
            "cli_id": entry["cli_id"],
            "executable_path": entry["executable_path"],
            "version": observed_version(entry),
        }
    )
dependency_versions = []
for entry in manifest["dependency_versions"]:
    observed = metadata.version(entry["name"])
    if observed != entry["version"]:
        raise SystemExit("dependency differs from image admission manifest")
    dependency_versions.append({"name": entry["name"], "version": observed})
tools = []
for entry in manifest["tools"]:
    digest = hashlib.sha256()
    with Path(entry["container_path"]).open("rb") as source:
        while chunk := source.read(1024 * 1024):
            digest.update(chunk)
    observed = digest.hexdigest()
    if observed != entry["content_sha256"]:
        raise SystemExit("tool hash differs from image admission manifest")
    tools.append(
        {
            "executable": entry["executable"],
            "container_path": entry["container_path"],
            "content_sha256": observed,
            "version": entry["version"],
            "source_revision": entry["source_revision"],
        }
    )
print(
    json.dumps(
        {
            "schema_version": 1,
            "python_version": platform.python_version(),
            "node_version": node_version,
            "cli_versions": cli_versions,
            "dependency_versions": dependency_versions,
            "tools": tools,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
)
""".strip()


class ContainerImageAdmissionError(RuntimeError):
    """A local image could not produce complete, matching immutable evidence."""


class ContainerImageRole(StrEnum):
    AGENT = "agent"
    EVALUATOR = "evaluator"
    GATEWAY = "gateway"


@dataclass(frozen=True)
class ContainerCliVersion:
    cli_id: str
    executable_path: PurePosixPath
    version: str

    def __post_init__(self) -> None:
        validate_stable_identifier("cli_id", self.cli_id)
        _require_absolute_container_path("executable_path", self.executable_path)
        _require_safe_version("version", self.version)


@dataclass(frozen=True)
class ContainerDependencyVersion:
    name: str
    version: str

    def __post_init__(self) -> None:
        validate_stable_identifier("dependency name", self.name)
        _require_safe_version("version", self.version)


@dataclass(frozen=True)
class ContainerToolArtifact:
    executable: str
    container_path: PurePosixPath
    content_sha256: str
    version: str
    source_revision: str

    def __post_init__(self) -> None:
        validate_stable_identifier("executable", self.executable)
        _require_absolute_container_path("container_path", self.container_path)
        _require_sha256("content_sha256", self.content_sha256)
        _require_safe_version("version", self.version)
        _require_git_revision(self.source_revision)


@dataclass(frozen=True)
class ContainerImageAdmissionRequest:
    image_reference: str
    expected_platform: str
    expected_python_version: str
    expected_node_version: str | None
    expected_cli_versions: tuple[ContainerCliVersion, ...]
    expected_dependency_versions: tuple[ContainerDependencyVersion, ...]
    expected_tools: tuple[ContainerToolArtifact, ...]
    image_role: ContainerImageRole = ContainerImageRole.AGENT

    def __post_init__(self) -> None:
        if not isinstance(self.image_reference, str) or not self.image_reference:
            raise ValueError("image_reference must be a non-empty string")
        if not isinstance(self.expected_platform, str) or not self.expected_platform:
            raise ValueError("expected_platform must be a non-empty string")
        _require_safe_version("expected_python_version", self.expected_python_version)
        if type(self.image_role) is not ContainerImageRole:
            raise ValueError("image_role must be a ContainerImageRole")
        if self.expected_node_version is None:
            if self.image_role is not ContainerImageRole.EVALUATOR:
                raise ValueError("Agent image admission requires an exact Node version")
        else:
            _require_safe_version("expected_node_version", self.expected_node_version)
        _require_typed_unique_tuple(
            "expected_cli_versions",
            self.expected_cli_versions,
            ContainerCliVersion,
            lambda value: value.cli_id,
        )
        _require_typed_unique_tuple(
            "expected_dependency_versions",
            self.expected_dependency_versions,
            ContainerDependencyVersion,
            lambda value: value.name.casefold(),
        )
        _require_typed_unique_tuple(
            "expected_tools",
            self.expected_tools,
            ContainerToolArtifact,
            lambda value: value.executable,
        )


@dataclass(frozen=True)
class TrustedContainerImageAdmission:
    """Capability token created only after a restricted local image inspection."""

    image_reference: str
    image_content_id: str
    platform: str
    python_version: str
    node_version: str | None
    cli_versions: tuple[ContainerCliVersion, ...]
    dependency_versions: tuple[ContainerDependencyVersion, ...]
    verified_tool_artifacts: tuple[ResolvedToolArtifact, ...]
    _admission_token: object = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        token = self._admission_token
        if (
            type(token) is not tuple
            or len(token) != 2
            or token[0] is not _TRUSTED_ADMISSION_TOKEN
            or not isinstance(token[1], str)
            or not hmac.compare_digest(token[1], _trusted_image_evidence_sha256(self))
        ):
            raise TypeError(
                "TrustedContainerImageAdmission must be created by "
                "inspect_and_admit_container_image"
            )


def _trusted_image_evidence_sha256(
    admission: TrustedContainerImageAdmission,
) -> str:
    return _trusted_image_evidence_sha256_from_values(
        image_reference=admission.image_reference,
        image_content_id=admission.image_content_id,
        platform=admission.platform,
        python_version=admission.python_version,
        node_version=admission.node_version,
        cli_versions=admission.cli_versions,
        dependency_versions=admission.dependency_versions,
        verified_tool_artifacts=admission.verified_tool_artifacts,
    )


def _trusted_image_evidence_sha256_from_values(
    *,
    image_reference: str,
    image_content_id: str,
    platform: str,
    python_version: str,
    node_version: str | None,
    cli_versions: tuple[ContainerCliVersion, ...],
    dependency_versions: tuple[ContainerDependencyVersion, ...],
    verified_tool_artifacts: tuple[ResolvedToolArtifact, ...],
) -> str:
    payload = (
        image_reference,
        image_content_id,
        platform,
        python_version,
        node_version,
        tuple((value.cli_id, str(value.executable_path), value.version) for value in cli_versions),
        tuple((value.name, value.version) for value in dependency_versions),
        tuple(
            (
                value.evidence_id,
                value.executable,
                value.version,
                value.source_revision,
                str(value.container_path),
                value.content_sha256,
            )
            for value in verified_tool_artifacts
        ),
    )
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _trusted_image_admission_token(
    *,
    image_reference: str,
    image_content_id: str,
    platform: str,
    python_version: str,
    node_version: str | None,
    cli_versions: tuple[ContainerCliVersion, ...],
    dependency_versions: tuple[ContainerDependencyVersion, ...],
    verified_tool_artifacts: tuple[ResolvedToolArtifact, ...],
) -> tuple[object, str]:
    return _TRUSTED_ADMISSION_TOKEN, _trusted_image_evidence_sha256_from_values(
        image_reference=image_reference,
        image_content_id=image_content_id,
        platform=platform,
        python_version=python_version,
        node_version=node_version,
        cli_versions=cli_versions,
        dependency_versions=dependency_versions,
        verified_tool_artifacts=verified_tool_artifacts,
    )


def inspect_and_admit_container_image(
    request: ContainerImageAdmissionRequest,
    *,
    docker_client_root: Path,
) -> TrustedContainerImageAdmission:
    """Admit one local image through the production Docker inspection boundary."""

    return _inspect_and_admit_container_image(
        request,
        docker_client_root=docker_client_root,
        command_runner=subprocess.run,
        container_identity_factory=_default_container_identity,
        monotonic_clock=time.monotonic,
        sleeper=time.sleep,
        ambiguous_create_reconciliation_seconds=(_AMBIGUOUS_CREATE_RECONCILIATION_SECONDS),
    )


def _inspect_and_admit_container_image(
    request: ContainerImageAdmissionRequest,
    *,
    docker_client_root: Path,
    command_runner: DockerCommandRunner,
    container_identity_factory: ContainerIdentityFactory,
    monotonic_clock: MonotonicClock = time.monotonic,
    sleeper: Sleeper = time.sleep,
    ambiguous_create_reconciliation_seconds: float = (_AMBIGUOUS_CREATE_RECONCILIATION_SECONDS),
) -> TrustedContainerImageAdmission:
    """Credential-free inspector core with package-private test dependencies."""

    if type(request) is not ContainerImageAdmissionRequest:
        raise TypeError("request must be a ContainerImageAdmissionRequest")
    if not isinstance(docker_client_root, Path):
        raise TypeError("docker_client_root must be a Path")
    if (
        not isinstance(ambiguous_create_reconciliation_seconds, (int, float))
        or isinstance(ambiguous_create_reconciliation_seconds, bool)
        or ambiguous_create_reconciliation_seconds < _DOCKER_COMMAND_TIMEOUT_SECONDS
    ):
        raise ValueError("ambiguous create reconciliation must cover the Docker command timeout")
    if _IMAGE_REFERENCE.fullmatch(request.image_reference) is None:
        raise ContainerImageAdmissionError(
            "container image admission requires a digest-pinned image reference"
        )
    if _PLATFORM.fullmatch(request.expected_platform) is None:
        raise ContainerImageAdmissionError("expected image platform is invalid")

    environment = _prepare_isolated_docker_environment(docker_client_root)
    image_content_id, platform = _inspect_local_image(
        request.image_reference,
        command_runner=command_runner,
        environment=environment,
    )
    if platform != request.expected_platform:
        raise ContainerImageAdmissionError(
            f"image platform mismatch: expected {request.expected_platform}, observed {platform}"
        )

    container_name, owner_label_value = container_identity_factory()
    _require_container_identity(container_name, owner_label_value)
    container_id: str | None = None
    create_attempted = False
    try:
        create_attempted = True
        creation = _run_docker(
            command_runner,
            environment,
            _probe_container_create_arguments(
                request.image_reference,
                platform=request.expected_platform,
                container_name=container_name,
                owner_label_value=owner_label_value,
            ),
        )
        if creation.returncode != 0:
            raise ContainerImageAdmissionError("Docker could not create image inspection probe")
        container_id = creation.stdout.strip()
        if _CONTAINER_ID.fullmatch(container_id) is None:
            raise ContainerImageAdmissionError(
                "Docker image inspection probe returned an invalid container id"
            )
        probe = _run_docker(
            command_runner,
            environment,
            ("start", "--attach", container_id),
        )
        if probe.returncode != 0:
            raise ContainerImageAdmissionError("container image inspection probe failed")
        report = _parse_probe_report(probe.stdout)
        cli_versions, dependency_versions, tools = _require_expected_report(
            request,
            report,
        )
        verified_tools = tuple(
            ResolvedToolArtifact(
                evidence_id=(
                    f"image-tool:{image_content_id.removeprefix('sha256:')[:12]}:"
                    f"{tool.executable}"
                ),
                executable=tool.executable,
                version=tool.version,
                source_revision=tool.source_revision,
                container_path=tool.container_path,
                content_sha256=tool.content_sha256,
            )
            for tool in tools
        )
        return TrustedContainerImageAdmission(
            image_reference=request.image_reference,
            image_content_id=image_content_id,
            platform=platform,
            python_version=report["python_version"],
            node_version=report["node_version"],
            cli_versions=cli_versions,
            dependency_versions=dependency_versions,
            verified_tool_artifacts=verified_tools,
            _admission_token=_trusted_image_admission_token(
                image_reference=request.image_reference,
                image_content_id=image_content_id,
                platform=platform,
                python_version=report["python_version"],
                node_version=report["node_version"],
                cli_versions=cli_versions,
                dependency_versions=dependency_versions,
                verified_tool_artifacts=verified_tools,
            ),
        )
    finally:
        if container_id is not None:
            _remove_and_prove_absent(
                command_runner,
                environment,
                container_id,
            )
        elif create_attempted:
            _remove_ambiguously_created_probe(
                command_runner,
                environment,
                container_name=container_name,
                owner_label_value=owner_label_value,
                image_content_id=image_content_id,
                monotonic_clock=monotonic_clock,
                sleeper=sleeper,
                reconciliation_seconds=ambiguous_create_reconciliation_seconds,
            )


def _prepare_isolated_docker_environment(root: Path) -> dict[str, str]:
    if root.is_symlink():
        raise ContainerImageAdmissionError("docker_client_root cannot be a symlink")
    try:
        root.mkdir(parents=True, mode=0o700, exist_ok=True)
        home = _prepare_private_directory(root / "home")
        docker_config = _prepare_private_directory(root / "docker-config")
    except OSError as error:
        raise ContainerImageAdmissionError(
            "isolated Docker client directories are unavailable"
        ) from error
    return {
        "PATH": os.environ.get("PATH", os.defpath),
        "HOME": str(home),
        "DOCKER_CONFIG": str(docker_config),
    }


def _prepare_private_directory(path: Path) -> Path:
    if path.is_symlink():
        raise ContainerImageAdmissionError("isolated Docker client path cannot be a symlink")
    path.mkdir(mode=0o700, exist_ok=True)
    if not path.is_dir():
        raise ContainerImageAdmissionError("isolated Docker client path must be a directory")
    path.chmod(0o700)
    return path


def _inspect_local_image(
    image_reference: str,
    *,
    command_runner: DockerCommandRunner,
    environment: dict[str, str],
) -> tuple[str, str]:
    inspection = _run_docker(
        command_runner,
        environment,
        (
            "image",
            "inspect",
            "--format",
            "{{.Id}}\t{{.Os}}\t{{.Architecture}}",
            image_reference,
        ),
    )
    if inspection.returncode != 0:
        raise ContainerImageAdmissionError(
            "digest-pinned image is not already local or Docker inspection failed"
        )
    fields = inspection.stdout.rstrip("\r\n").split("\t")
    if len(fields) != 3:
        raise ContainerImageAdmissionError("Docker image inspection returned invalid identity")
    content_id, operating_system, architecture = fields
    platform = f"{operating_system}/{architecture}"
    if _IMAGE_CONTENT_ID.fullmatch(content_id) is None or _PLATFORM.fullmatch(platform) is None:
        raise ContainerImageAdmissionError("Docker image inspection returned invalid identity")
    return content_id, platform


def _probe_container_create_arguments(
    image_reference: str,
    *,
    platform: str,
    container_name: str,
    owner_label_value: str,
) -> tuple[str, ...]:
    return (
        "create",
        f"--name={container_name}",
        f"--label={_OWNER_LABEL_KEY}={owner_label_value}",
        "--pull=never",
        f"--platform={platform}",
        "--network=none",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--pids-limit=64",
        "--memory=256m",
        "--cpus=1",
        "--user=65534:65534",
        "--tmpfs=/tmp:rw,noexec,nosuid,nodev,size=16m",
        "--env=HOME=/tmp",
        "--entrypoint=/usr/local/bin/python",
        image_reference,
        "-I",
        "-c",
        _IMAGE_PROBE_SCRIPT,
    )


def _run_docker(
    runner: DockerCommandRunner,
    environment: dict[str, str],
    arguments: tuple[str, ...],
) -> subprocess.CompletedProcess[str]:
    try:
        result = runner(
            ["docker", *arguments],
            check=False,
            capture_output=True,
            text=True,
            timeout=_DOCKER_COMMAND_TIMEOUT_SECONDS,
            env=environment,
        )
    except (OSError, subprocess.TimeoutExpired, UnicodeError) as error:
        raise ContainerImageAdmissionError(
            "Docker image admission command failed or exceeded its deadline"
        ) from error
    if not isinstance(result, subprocess.CompletedProcess):
        raise ContainerImageAdmissionError("Docker runner returned an invalid result")
    if not isinstance(result.stdout, str) or not isinstance(result.stderr, str):
        raise ContainerImageAdmissionError("Docker runner must return text streams")
    if (
        len(result.stdout.encode("utf-8")) > _MAX_PROBE_OUTPUT_BYTES
        or len(result.stderr.encode("utf-8")) > _MAX_PROBE_OUTPUT_BYTES
    ):
        raise ContainerImageAdmissionError("Docker image inspection output exceeded its limit")
    return result


def _parse_probe_report(raw: str) -> dict[str, Any]:
    try:
        report = json.loads(
            raw,
            object_pairs_hook=_unique_json_object,
            parse_constant=_reject_json_constant,
        )
    except (json.JSONDecodeError, UnicodeError, ValueError) as error:
        raise ContainerImageAdmissionError(
            "container image inspection probe returned invalid JSON"
        ) from error
    if not isinstance(report, dict):
        raise ContainerImageAdmissionError(
            "container image inspection probe report must be an object"
        )
    expected_keys = {
        "schema_version",
        "python_version",
        "node_version",
        "cli_versions",
        "dependency_versions",
        "tools",
    }
    if set(report) != expected_keys or type(report["schema_version"]) is not int:
        raise ContainerImageAdmissionError(
            "container image inspection probe report has an invalid schema"
        )
    if report["schema_version"] != 1:
        raise ContainerImageAdmissionError(
            "container image inspection probe report has an invalid schema"
        )
    return report


def _require_expected_report(
    request: ContainerImageAdmissionRequest,
    report: dict[str, Any],
) -> tuple[
    tuple[ContainerCliVersion, ...],
    tuple[ContainerDependencyVersion, ...],
    tuple[ContainerToolArtifact, ...],
]:
    try:
        python_version = report["python_version"]
        node_version = report["node_version"]
        _require_safe_version("python_version", python_version)
        if node_version is not None:
            _require_safe_version("node_version", node_version)
        cli_versions = _load_report_tuple(
            report["cli_versions"],
            "cli_versions",
            _load_cli_version,
            lambda value: value.cli_id,
        )
        dependency_versions = _load_report_tuple(
            report["dependency_versions"],
            "dependency_versions",
            _load_dependency_version,
            lambda value: value.name.casefold(),
        )
        tools = _load_report_tuple(
            report["tools"],
            "tools",
            _load_tool_artifact,
            lambda value: value.executable,
        )
    except (KeyError, TypeError, ValueError) as error:
        raise ContainerImageAdmissionError(
            f"container image inspection report contains invalid evidence: {error}"
        ) from error

    if python_version != request.expected_python_version:
        raise ContainerImageAdmissionError("Python version does not match image admission plan")
    if node_version != request.expected_node_version:
        raise ContainerImageAdmissionError("Node version does not match image admission plan")
    if cli_versions != _sorted_cli_versions(request.expected_cli_versions):
        raise ContainerImageAdmissionError("CLI versions do not match image admission plan")
    if dependency_versions != _sorted_dependencies(request.expected_dependency_versions):
        raise ContainerImageAdmissionError("dependency versions do not match image admission plan")
    if tools != _sorted_tools(request.expected_tools):
        raise ContainerImageAdmissionError("tool artifacts do not match image admission plan")
    return cli_versions, dependency_versions, tools


def _load_report_tuple(
    raw: object,
    label: str,
    loader: Callable[[dict[str, Any]], Any],
    identity: Callable[[Any], str],
) -> tuple[Any, ...]:
    if not isinstance(raw, list):
        raise ValueError(f"{label} must be a list")
    values = []
    for entry in raw:
        if not isinstance(entry, dict):
            raise ValueError(f"{label} entries must be objects")
        values.append(loader(entry))
    identities = tuple(identity(value) for value in values)
    if len(identities) != len(set(identities)):
        raise ValueError(f"{label} identities must be unique")
    return tuple(sorted(values, key=identity))


def _load_cli_version(raw: dict[str, Any]) -> ContainerCliVersion:
    if set(raw) != {"cli_id", "executable_path", "version"}:
        raise ValueError("CLI version entry has unexpected fields")
    return ContainerCliVersion(
        cli_id=raw["cli_id"],
        executable_path=PurePosixPath(raw["executable_path"]),
        version=raw["version"],
    )


def _load_dependency_version(raw: dict[str, Any]) -> ContainerDependencyVersion:
    if set(raw) != {"name", "version"}:
        raise ValueError("dependency version entry has unexpected fields")
    return ContainerDependencyVersion(name=raw["name"], version=raw["version"])


def _load_tool_artifact(raw: dict[str, Any]) -> ContainerToolArtifact:
    if set(raw) != {
        "executable",
        "container_path",
        "content_sha256",
        "version",
        "source_revision",
    }:
        raise ValueError("tool artifact entry has unexpected fields")
    return ContainerToolArtifact(
        executable=raw["executable"],
        container_path=PurePosixPath(raw["container_path"]),
        content_sha256=raw["content_sha256"],
        version=raw["version"],
        source_revision=raw["source_revision"],
    )


def _remove_and_prove_absent(
    runner: DockerCommandRunner,
    environment: dict[str, str],
    container_id: str,
) -> None:
    _run_docker(runner, environment, ("rm", "--force", container_id))
    remaining = _run_docker(
        runner,
        environment,
        (
            "ps",
            "--all",
            "--quiet",
            "--no-trunc",
            "--filter",
            f"id={container_id}",
        ),
    )
    if remaining.returncode != 0 or remaining.stdout.strip():
        raise ContainerImageAdmissionError(
            "image inspection probe container absence could not be proven"
        )


def _remove_ambiguously_created_probe(
    runner: DockerCommandRunner,
    environment: dict[str, str],
    *,
    container_name: str,
    owner_label_value: str,
    image_content_id: str,
    monotonic_clock: MonotonicClock,
    sleeper: Sleeper,
    reconciliation_seconds: float,
) -> None:
    deadline = monotonic_clock() + reconciliation_seconds
    absence_observations = 0
    while True:
        inspection = _run_docker(
            runner,
            environment,
            ("container", "inspect", container_name),
        )
        if inspection.returncode == 0:
            container_id = _require_owned_container(
                inspection.stdout,
                container_name=container_name,
                owner_label_value=owner_label_value,
                image_content_id=image_content_id,
            )
            _remove_and_prove_absent(runner, environment, container_id)
            return
        lowered = f"{inspection.stdout}\n{inspection.stderr}".lower()
        if "no such container" not in lowered and "no such object" not in lowered:
            raise ContainerImageAdmissionError(
                "ambiguous image inspection probe cleanup could not inspect ownership"
            )
        absence_observations += 1
        if monotonic_clock() >= deadline and absence_observations >= 2:
            return
        sleeper(_RECONCILIATION_POLL_SECONDS)


def _require_owned_container(
    raw: str,
    *,
    container_name: str,
    owner_label_value: str,
    image_content_id: str,
) -> str:
    try:
        decoded = json.loads(raw)
    except json.JSONDecodeError as error:
        raise ContainerImageAdmissionError(
            "ambiguous probe ownership inspection returned invalid JSON"
        ) from error
    if not isinstance(decoded, list) or len(decoded) != 1 or not isinstance(decoded[0], dict):
        raise ContainerImageAdmissionError(
            "ambiguous probe ownership inspection returned an invalid envelope"
        )
    container = decoded[0]
    container_id = container.get("Id")
    config = container.get("Config")
    labels = config.get("Labels") if isinstance(config, dict) else None
    if (
        not isinstance(container_id, str)
        or _CONTAINER_ID.fullmatch(container_id) is None
        or container.get("Name") not in {container_name, f"/{container_name}"}
        or container.get("Image") != image_content_id
        or not isinstance(labels, dict)
        or labels.get(_OWNER_LABEL_KEY) != owner_label_value
    ):
        raise ContainerImageAdmissionError(
            "ambiguous image inspection probe does not match cleanup ownership"
        )
    return container_id


def _default_container_identity() -> tuple[str, str]:
    identity = uuid.uuid4().hex
    return f"agent-memory-lab-image-admission-{identity}", identity


def _require_container_identity(container_name: str, owner_label_value: str) -> None:
    if _CONTAINER_NAME.fullmatch(container_name) is None:
        raise ContainerImageAdmissionError("probe container name is invalid")
    validate_stable_identifier("owner_label_value", owner_label_value)


def _require_typed_unique_tuple(
    label: str,
    values: object,
    expected_type: type,
    identity: Callable[[Any], str],
) -> None:
    if type(values) is not tuple or any(type(value) is not expected_type for value in values):
        raise ValueError(f"{label} must be a tuple of {expected_type.__name__} values")
    identities = tuple(identity(value) for value in values)
    if len(identities) != len(set(identities)):
        raise ValueError(f"{label} identities must be unique")


def _sorted_cli_versions(
    values: tuple[ContainerCliVersion, ...],
) -> tuple[ContainerCliVersion, ...]:
    return tuple(sorted(values, key=lambda value: value.cli_id))


def _sorted_dependencies(
    values: tuple[ContainerDependencyVersion, ...],
) -> tuple[ContainerDependencyVersion, ...]:
    return tuple(sorted(values, key=lambda value: value.name.casefold()))


def _sorted_tools(
    values: tuple[ContainerToolArtifact, ...],
) -> tuple[ContainerToolArtifact, ...]:
    return tuple(sorted(values, key=lambda value: value.executable))


def _require_absolute_container_path(name: str, value: object) -> None:
    if (
        not isinstance(value, PurePosixPath)
        or not value.is_absolute()
        or value == PurePosixPath("/")
        or ".." in value.parts
        or "\x00" in str(value)
        or "," in str(value)
    ):
        raise ValueError(f"{name} must be a strict absolute POSIX path")


def _require_safe_version(name: str, value: object) -> None:
    if (
        not isinstance(value, str)
        or not value
        or len(value) > 255
        or "\x00" in value
        or "\n" in value
        or "\r" in value
    ):
        raise ValueError(f"{name} must be a bounded single-line string")


def _require_sha256(name: str, value: object) -> None:
    if (
        not isinstance(value, str)
        or len(value) != 64
        or any(character not in "0123456789abcdef" for character in value)
    ):
        raise ValueError(f"{name} must be a lowercase SHA-256 digest")


def _require_git_revision(value: object) -> None:
    if (
        not isinstance(value, str)
        or len(value) != 40
        or any(character not in "0123456789abcdef" for character in value)
    ):
        raise ValueError("source_revision must be a lowercase 40-character Git object id")


def _unique_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def _reject_json_constant(value: str) -> object:
    raise ValueError(f"non-finite JSON constant is forbidden: {value}")
