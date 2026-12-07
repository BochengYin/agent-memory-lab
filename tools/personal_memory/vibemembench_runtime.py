"""Offline evaluation for registered VibeMemBench tasks and candidate source trees."""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import selectors
import subprocess
import tarfile
import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path, PurePosixPath
from uuid import uuid4

import pyarrow.parquet as parquet

from . import clbench_checks as local
from .vibemembench_scoring import MAX_LOG_BYTES, score_vibemembench_log, supported_parser_names

WORKSPACE = Path(__file__).resolve().parents[2]
PREFLIGHT = WORKSPACE / "artifacts/memory-rule-search/vibemembench-online-20261124-001/preflight"
INTAKE_SHA = "e2097b514593a65ddd5344c76dc02a471cd9500a2d8cc0d68c1d9933cb926751"
IMAGE_PINS_SHA = "3ceb9e7d24a381a678b1b1601609ca9b9af34163ad3140b6785f9f4a6f863bd6"
COMMAND_RECEIPT_SHA = "fb2d04964b009df15e983708df0c077743dddceb6c2ef62eca809f1e38bc40ca"
SCORING_HELPER_SHA = "91c8a246dd6ad0bbbebea9a6986358c064f0adf493934b450cb5178cc2eb8ed6"
DATASET_SHAS = {
    "paired_target": "22238743ca143276e3ff4616f569b3921c42945bfee1a6aa8fa376a02feebb98",
    "history_source": "0e0bf9355f892ad74ae98d4e1c404f39fd6654a8e351ee3e6ab162e4a64cd3ad",
}
PATCH_OPTIONS = ("--3way", "--recount", "--ignore-space-change", "--whitespace=nowarn")
STAGING = "/tmp/aml-vibe-candidate"
INDEX = "/tmp/aml-vibe-candidate.index"
OWNER_LABEL = "org.agent-memory-lab.vibe-evaluator-owner"
REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\Z")
IMAGE = re.compile(r"docker\.io/swerebenchv2/[a-z0-9_.-]+:[A-Za-z0-9_.-]+\Z")

# Cargo's default stops after the first failing executable in this frozen case.
_TERA_43_COMMAND_SHA = "bdc1572a40de135658f38eabe77e5a312eb922556c57ce4fe667f90908f67e11"
_TERA_43_EFFECTIVE_COMMAND_SHA = "63279f6b8d7b85e52f53b948716535282d183848c0da9b0fb0e7b360528a996e"
_TERA_43_STOCK_EVIDENCE_SHA = "35b2ec7b32076d5889bf2f94b87147a4402bc0e2cdbed425579220786be87caf"
_TERA_43_CONTROL_EVIDENCE_SHA = "e2e1dd09462410420456e4086b9259faaff7aa8ebfedd769d8225511b2c6d190"

_PRETTIER_57 = "jlongster__prettier-57"
_PRETTIER_57_BASE = "0861f0a49bb887b379fbab088e4eeaf562c1f565"
_PRETTIER_57_COMMAND_SHA = "cfaacb3723965234c533f41cd3d5792a9c3f7d53cb58d256fcbe6f0fa4a0224d"
_PRETTIER_57_IMAGE = (
    "docker.io/swerebenchv2/jlongster-prettier@sha256:"
    "113f518d549dd2a9946ec94890ad2674c6d6ee84f39f30920ee37d0c5daca233"
)
_PRETTIER_57_STDERR_DIAGNOSIS_SHA = "a9cbcca5c0310d3b2faaf8231c7877e30d0cd7bf89fb780baae3be15d6f5dd5e"


# Exact evaluation route only. Each case still needs fresh controls and its own
# complete Jest reporter witness. This cohort does not include paired targets.
_PRETTIER_SOURCE_ROUTE_MANIFEST_SHA = "1e79b1fe4439708755fd2c23948cb4fb064d764e8903ecd61eec8adaa7752a63"
_PRETTIER_SOURCE_ROUTE_SHA = "2581ad3cac11e1b34255457aaf5c1795849b42e959d8c24cc85847083ee4d551"
_PRETTIER_LATER_SOURCE_ROUTE_SHA = "e4498a660fe9b205aa3701a9f88316032902e5bbc547fd403a5e6103fdbada5c"
_PRETTIER_LATER_SOURCE_ROUTE_POSITIONS = range(78, 126)
_PRETTIER_SOURCE_ROUTE_ROWS = {
    "jlongster__prettier-101": (
        71, "b37e8c4b361acbe08e716f0aa71f29b4b55fcb5b",
        "sha256:1b9b502f95d6dc0d3a55b7ff1bbab1d997988fd8573b332395ce674e4a750980",
    ),
    "jlongster__prettier-107": (
        72, "7a84cdbc3430441c992912c15509cfb788925084",
        "sha256:414cdca52ce3a96997d521b7071710cf73df94894e57c41a5d170c6316e2e79c",
    ),
    "jlongster__prettier-113": (
        73, "6557bc76b39d668254ee1847de3691044c71adc8",
        "sha256:fbfa94eef13827c16d79370629364f087d209814afde85fdbb31f4731a4903cd",
    ),
    "jlongster__prettier-142": (
        74, "d25881530f658cda4a516fbbbf60aea6182a1285",
        "sha256:37911bf0b69e72885d48b0f70037934000590bde663e041f1f795b8047201bde",
    ),
    "jlongster__prettier-185": (
        75, "60c0b52fed9c9e74530658793745af49f2cc6233",
        "sha256:ba08a00becff3d8f8f83570f91df3ce6866cc0504b2bc0058c662524c0d2e63a",
    ),
    "jlongster__prettier-194": (
        76, "60c0b52fed9c9e74530658793745af49f2cc6233",
        "sha256:0089a9b75d731b937a61deb0d64b2751f5c7d0673d89320fc50d5d281c335774",
    ),
    "jlongster__prettier-210": (
        77, "60c0b52fed9c9e74530658793745af49f2cc6233",
        "sha256:633285dad034cbbcbef8daeb2f9035ef1822d35a48e2902f40a5e967a1b4c767",
    ),
}

# Use clean child environments. Preserve only toolchain and cache paths from the pinned image.
TOOLCHAIN_ENV = (
    "PATH",
    "HOME",
    "LANG",
    "LC_ALL",
    "TZ",
    "JAVA_HOME",
    "MAVEN_HOME",
    "M2_HOME",
    "GRADLE_HOME",
    "GRADLE_USER_HOME",
    "GOPATH",
    "GOROOT",
    "GOCACHE",
    "GOMODCACHE",
    "CARGO_HOME",
    "RUSTUP_HOME",
    "SWIFT_HOME",
    "NODE_HOME",
    "NVM_DIR",
    "PNPM_HOME",
    "CONDA_PREFIX",
    "VIRTUAL_ENV",
    "COMPOSER_HOME",
    "XDG_CACHE_HOME",
)
_ENV = " ".join(f'{name}="${{{name}:-}}"' for name in TOOLCHAIN_ENV)
_EXEC = f'exec /usr/bin/env -i {_ENV} "$@"'
_TEST_DRIVER = (
    'tag="$1"; printf "__AML_VIBE_BEGIN_%s__\\n" "$tag"; '
    "/bin/bash --noprofile --norc -s; status=$?; "
    'printf "\\n__AML_VIBE_END_%s__=%s\\n" "$tag" "$status"; exit "$status"'
)
_OWNED_CONFIGS = local.TEST_CONFIG | {
    "jest.config.js",
    "jest.config.ts",
    "jest.config.cjs",
    "vitest.config.js",
    "vitest.config.ts",
    ".mocharc.json",
    ".mocharc.yml",
    ".mocharc.yaml",
    "phpunit.xml",
    "phpunit.xml.dist",
}


class VibeRuntimeError(RuntimeError):
    """An evaluator operation or its evidence could not be verified."""


@dataclass(frozen=True)
class VibeCase:
    instance_id: str
    role: str
    repository: str
    base_commit: str
    platform_image: str
    image_tag: str
    parser: str
    command_sha256: str
    command: str = field(repr=False)
    test_patch: bytes = field(repr=False)
    target_selectors: tuple[str, ...] = field(repr=False)
    regression_selectors: tuple[str, ...] = field(repr=False)

    @property
    def workdir(self) -> str:
        return "/" + self.repository.split("/", maxsplit=1)[-1]


def _hash(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _sha(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


def _pinned(path: Path, digest: str) -> dict:
    if _hash(path) != digest:
        raise ValueError(f"Vibe artifact differs from its pin: {path.name}")
    return json.loads(path.read_bytes())


def _exact_index(rows: list[dict], key: str, expected: set[str]) -> dict[str, dict]:
    index = {row[key]: row for row in rows}
    if len(index) != len(rows) or set(index) != expected:
        raise ValueError("Vibe scope is not an exact match across the frozen artifacts")
    return index


def _single_row(path: Path, case: str, columns: list[str]) -> dict:
    rows = parquet.read_table(
        path, columns=columns, filters=[("instance_id", "=", case)]
    ).to_pylist()
    if len(rows) != 1:
        raise ValueError("Expected exactly one pinned evaluator record")
    return rows[0]


class VibeRuntime:
    """Bind public scope, immutable images and evaluator inputs before creating workspaces."""

    def __init__(
        self,
        *,
        targets_parquet: Path,
        sources_parquet: Path,
        intake: Path = PREFLIGHT / "intake-001",
        intake_sha: str = INTAKE_SHA,
        image_pins: Path = PREFLIGHT / "image-pins-001/image-pins.json",
        image_pins_sha: str = IMAGE_PINS_SHA,
        command_preflight: Path = PREFLIGHT / "command-preflight-001",
        command_receipt_sha: str = COMMAND_RECEIPT_SHA,
    ) -> None:
        if _hash(Path(__file__).with_name("vibemembench_scoring.py")) != SCORING_HELPER_SHA:
            raise ValueError("Vibe runtime scorer differs from its source pin")
        evidence = _pinned(intake / "receipt.json", intake_sha)
        files = evidence["output_sha256"]
        self._public = _pinned(
            intake / "solver-input-projection.json",
            files["solver-input-projection.json"],
        )["tasks"]
        ids = set(self._public)
        self._events = _exact_index(
            _pinned(intake / "ordered-sequence.json", files["ordered-sequence.json"])["events"],
            "instance_id",
            ids,
        )
        images = _pinned(image_pins, image_pins_sha)
        if (
            images.get("projection_sha256") != files["solver-input-projection.json"]
            or images.get("registry_only") is not True
            or images.get("all_platform_digests_pinned") is not True
        ):
            raise ValueError("Vibe image digests do not cover the selected public projection")
        self._images = _exact_index(images["rows"], "instance_id", ids)
        commands = _pinned(command_preflight / "receipt.json", command_receipt_sha)
        if commands.get("intake_receipt_sha256") != intake_sha:
            raise ValueError("Vibe test command evidence does not bind the selected intake")
        self._commands = _exact_index(
            _pinned(
                command_preflight / "case-command-metadata.json",
                commands["case_metadata_sha256"],
            )["tasks"],
            "instance_id",
            ids,
        )
        self._parquets = {
            "paired_target": targets_parquet.resolve(),
            "history_source": sources_parquet.resolve(),
        }
        self._dataset_state = {}
        for role, path in self._parquets.items():
            if path.is_relative_to(WORKSPACE) or _hash(path) != DATASET_SHAS[role]:
                raise ValueError("Vibe canonical data must match pins outside the solver workspace")
            self._dataset_state[role] = self._stat(path)
        self._parsers = set(supported_parser_names())

    @staticmethod
    def _stat(path: Path) -> tuple[int, int, int, int]:
        stat = path.stat()
        return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns

    def _row(self, role: str, instance: str, columns: list[str]) -> dict:
        path = self._parquets[role]
        if self._stat(path) != self._dataset_state[role]:
            raise ValueError("Vibe canonical data changed after runtime initialization")
        row = _single_row(path, instance, columns)
        if self._stat(path) != self._dataset_state[role]:
            raise ValueError("Vibe canonical data changed while reading evaluator input")
        return row

    def case(self, instance_id: str) -> VibeCase:
        public = self._public[instance_id]
        event = self._events[instance_id]
        role = event["role"]
        image = self._images[instance_id]
        command_meta = self._commands[instance_id]
        row = self._row(
            role,
            instance_id,
            [
                "repo",
                "base_commit",
                "image_name",
                "language",
                "test_patch",
                "FAIL_TO_PASS",
                "PASS_TO_PASS",
                "install_config.test_cmd",
                "install_config.log_parser",
            ],
        )
        tag, base = public["image_name"], public["base_commit"]
        digest = image["platform_manifest_digest"]
        immutable = tag.rsplit(":", maxsplit=1)[0] + "@" + digest
        if (
            not IMAGE.fullmatch(tag)
            or not local.COMMIT.fullmatch(base)
            or not local.IMAGE_ID.fullmatch(digest)
            or not REPO.fullmatch(row["repo"])
            or row["repo"] != event["repository"]
            or row["language"] != event["language"]
            or row["base_commit"] != base
            or row["image_name"] != tag
            or image["platform"] != "linux/amd64"
            or image["status"] != "pinned"
            or image["immutable_image_name"] != immutable
            or image["image_name"] != tag
            or command_meta["role"] != role
            or command_meta["language"] != row["language"]
        ):
            raise ValueError("Vibe identity differs across public, evaluator or image pins")
        parser, command = row["log_parser"], row["test_cmd"]
        command_sha = _sha(command.encode())
        t = tuple(row["FAIL_TO_PASS"] or ())
        r = tuple(row["PASS_TO_PASS"] or ())
        if (
            parser not in self._parsers
            or parser != command_meta["official_parser"]
            or command_sha != command_meta["command_profile"]["command_sha256"]
            or not command.strip()
            or not row["test_patch"]
            or not t
            or len(t) != command_meta["T_selector_count"]
            or len(r) != (command_meta["R_selector_count"] or 0)
        ):
            raise ValueError("Vibe protected evaluator data does not match its command evidence")
        return VibeCase(
            instance_id,
            role,
            row["repo"],
            base,
            immutable,
            tag,
            parser,
            command_sha,
            command,
            row["test_patch"].encode(),
            t,
            r,
        )

    def checkout(self, case: VibeCase, destination: Path, audit: Path) -> str:
        self._verify_case(case)
        return _checkout(case, destination, audit)

    def evaluate(
        self, case: VibeCase, candidate: Path | None, output: Path, *, reference: bool = False
    ) -> dict:
        self._verify_case(case)
        patch = None
        if reference:
            if candidate is not None:
                raise ValueError("A reference control cannot accept a candidate tree")
            patch = self._row(case.role, case.instance_id, ["patch"])["patch"].encode()
            if not patch:
                raise ValueError("Vibe reference patch missing")
        return _evaluate(case, candidate, output, reference_patch=patch)

    def _verify_case(self, case: VibeCase) -> None:
        if case != self.case(case.instance_id):
            raise ValueError("Evaluator case does not match the registered Vibe pins")


def _require(result, stage: str) -> bytes:
    if result.returncode:
        raise VibeRuntimeError(stage)
    return result.stdout or b""


def _bounded_test_docker(*argv: str, data: bytes, timeout: int) -> subprocess.CompletedProcess[bytes]:
    """Collect one evaluator execution's two streams without storing raw output on disk."""
    args = ("docker", *argv)
    deadline = time.monotonic() + timeout
    buffers = {"stdout": bytearray(), "stderr": bytearray()}
    pending = memoryview(data)
    total = 0
    with subprocess.Popen(
        args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE
    ) as process:
        try:
            with selectors.DefaultSelector() as ready:
                if pending:
                    os.set_blocking(process.stdin.fileno(), False)
                    ready.register(process.stdin, selectors.EVENT_WRITE, "stdin")
                else:
                    process.stdin.close()
                for label, stream in (("stdout", process.stdout), ("stderr", process.stderr)):
                    os.set_blocking(stream.fileno(), False)
                    ready.register(stream, selectors.EVENT_READ, label)
                while ready.get_map():
                    remaining = deadline - time.monotonic()
                    events = ready.select(remaining) if remaining > 0 else []
                    if not events:
                        raise subprocess.TimeoutExpired("vibe-bounded-docker-exec", timeout)
                    for key, _ in events:
                        try:
                            if key.data == "stdin":
                                pending = pending[os.write(key.fd, pending[:65536]):]
                                if pending:
                                    continue
                            else:
                                chunk = os.read(key.fd, min(65536, MAX_LOG_BYTES - total + 1))
                                if chunk:
                                    total += len(chunk)
                                    if total > MAX_LOG_BYTES:
                                        raise VibeRuntimeError("vibe_prettier_57_test_output_limit_exceeded")
                                    buffers[key.data].extend(chunk)
                                    continue
                        except BlockingIOError:
                            continue
                        except BrokenPipeError:
                            raise VibeRuntimeError("vibe_prettier_57_test_input_incomplete") from None
                        ready.unregister(key.fileobj)
                        key.fileobj.close()
            code = process.wait(timeout=max(0, deadline - time.monotonic()))
        finally:
            if process.poll() is None:
                process.kill()
    return subprocess.CompletedProcess(args, code, bytes(buffers["stdout"]), bytes(buffers["stderr"]))


@dataclass(frozen=True)
class _Container:
    name: str
    token: str
    workdir: str

    def execute(self, *argv: str, data=None, cwd=None, index=False, timeout=120, capture_test_stderr=False):
        extra = (f"GIT_INDEX_FILE={INDEX}",) if index else ()
        docker = _bounded_test_docker if capture_test_stderr else local._docker
        return docker(
            "exec",
            "-i",
            "--workdir",
            cwd or self.workdir,
            self.name,
            "/bin/bash",
            "--noprofile",
            "--norc",
            "-c",
            _EXEC,
            "vibe",
            *extra,
            *argv,
            data=data,
            timeout=timeout,
        )

    def matching(self, *, owned: bool) -> list[str]:
        filters = ("--filter", f"label={OWNER_LABEL}={self.token}") if owned else ()
        result = (
            _require(
                local._docker(
                    "ps",
                    "-aq",
                    "--no-trunc",
                    "--filter",
                    f"name=^/{self.name}$",
                    *filters,
                ),
                "vibe_exact_container_query_failed",
            )
            .decode("ascii")
            .splitlines()
        )
        if len(result) > 1 or any(not re.fullmatch(r"[0-9a-f]{64}", value) for value in result):
            raise VibeRuntimeError("vibe_exact_container_query_invalid")
        return result

    def cleanup(self) -> dict:
        matches = self.matching(owned=True)
        remove = local._docker("rm", "-f", "-v", matches[0]).returncode if matches else None
        return {
            "name": self.name,
            "container_id": matches[0] if matches else None,
            "remove_exit": remove,
            "absent": not self.matching(owned=False),
        }


def _local_image_id(case: VibeCase) -> str:
    data = (
        _require(
            local._docker(
                "image",
                "inspect",
                "--format",
                "{{.Os}}/{{.Architecture}} {{.Id}}\n{{json .RepoDigests}}",
                case.platform_image,
            ),
            "vibe_platform_image_not_present",
        )
        .decode("ascii")
        .strip()
    )
    header, digests = data.splitlines()
    platform, image_id = header.split()
    available = {value.removeprefix("docker.io/") for value in json.loads(digests)}
    if (
        platform != "linux/amd64"
        or not local.IMAGE_ID.fullmatch(image_id)
        or case.platform_image.removeprefix("docker.io/") not in available
    ):
        raise VibeRuntimeError("vibe_local_image_digest_mismatch")
    return image_id


def _git(container: _Container) -> tuple[str, ...]:
    return ("git", "-c", f"safe.directory={container.workdir}", "-c", "core.hooksPath=/dev/null")


@contextmanager
def _container(case: VibeCase, request: Path, cleanup: Path):
    item = _Container("aml-vibe-" + uuid4().hex, uuid4().hex, case.workdir)
    local._save(
        request,
        {
            "name": item.name,
            "token": item.token,
            "instance_id": case.instance_id,
            "base_commit": case.base_commit,
            "platform_image": case.platform_image,
            "network": "none",
        },
    )
    try:
        image = _local_image_id(case)
        _require(
            local._docker(
                "create",
                "--pull=never",
                "--platform=linux/amd64",
                "--network=none",
                "--cap-drop=ALL",
                "--security-opt=no-new-privileges:true",
                "--pids-limit",
                "256",
                "--name",
                item.name,
                "--label",
                f"{OWNER_LABEL}={item.token}",
                "--workdir",
                item.workdir,
                "--entrypoint",
                "/bin/sleep",
                image,
                "7200",
            ),
            "vibe_container_create_failed",
        )
        isolation = (
            _require(
                local._docker(
                    "inspect",
                    "--format",
                    "{{.HostConfig.NetworkMode}} {{.Image}} {{json .Mounts}}",
                    item.name,
                ),
                "vibe_container_isolation_unknown",
            )
            .decode("ascii")
            .strip()
        )
        net, observed_image, mounts = isolation.split(maxsplit=2)
        if net != "none" or observed_image != image or json.loads(mounts):
            raise VibeRuntimeError("vibe_container_isolation_mismatch")
        _require(local._docker("start", item.name), "vibe_container_start_failed")
        _require(
            item.execute(*_git(item), "checkout", "--detach", "--force", case.base_commit),
            "vibe_base_checkout_failed",
        )
        head = _require(item.execute(*_git(item), "rev-parse", "HEAD"), "vibe_head_unavailable")
        if head.decode("ascii").strip() != case.base_commit:
            raise VibeRuntimeError("vibe_base_checkout_mismatch")
        yield item, image
    finally:
        try:
            closure = item.cleanup()
        except (VibeRuntimeError, subprocess.TimeoutExpired, OSError):
            closure = {"name": item.name, "absent": False, "reason": "cleanup_unverified"}
        local._save(cleanup, closure)


def _checkout(case: VibeCase, destination: Path, audit: Path) -> str:
    """Export the exact base source without Git metadata, hidden targets, or image state."""
    if destination.exists() or destination.is_symlink() or audit.exists() or audit.is_symlink():
        raise ValueError("Vibe workspace and audit must be exclusive")
    request = audit.with_name(audit.stem + "-request.json")
    with _container(case, request, audit) as (item, _):
        archive = _require(
            item.execute(
                *_git(item),
                "archive",
                "--format=tar",
                case.base_commit,
            ),
            "vibe_base_archive_failed",
        )
        destination.mkdir(parents=True, mode=0o700)
        with tarfile.open(fileobj=io.BytesIO(archive), mode="r:") as stream:
            entries = stream.getmembers()
            if any(".git" in PurePosixPath(member.name).parts for member in entries):
                raise VibeRuntimeError("vibe_solver_archive_contains_git_metadata")
            stream.extractall(destination, members=entries, filter="data")
    if json.loads(audit.read_bytes()).get("absent") is not True:
        raise VibeRuntimeError("vibe_checkout_cleanup_unverified")
    return local.tree_sha256(destination)


def _paths_from_test_patch(item: _Container, patch: bytes) -> set[str]:
    raw = _require(
        item.execute(
            *_git(item),
            "apply",
            "--numstat",
            "-z",
            "-",
            data=patch,
        ),
        "vibe_test_patch_paths_unavailable",
    )
    paths = set()
    entries = iter(raw.split(b"\0"))
    for record in entries:
        if not record:
            continue
        _, _, path = record.split(b"\t", maxsplit=2)
        names = (path,) if path else (next(entries), next(entries))
        for name in names:
            decoded = PurePosixPath(os.fsdecode(name))
            if (
                not name
                or decoded.is_absolute()
                or ".." in decoded.parts
                or ".git" in decoded.parts
            ):
                raise VibeRuntimeError("vibe_test_patch_has_invalid_path")
            paths.add(decoded.as_posix())
    if not paths:
        raise VibeRuntimeError("vibe_test_patch_paths_empty")
    return paths


def _candidate_patch(item: _Container, case: VibeCase, candidate: Path) -> tuple[bytes, int, str]:
    links = {}
    output = io.BytesIO()
    digest = hashlib.sha256()
    with tarfile.open(fileobj=output, mode="w") as archive:
        for path, kind, mode, data in local._entries(candidate):
            header = (path.as_posix(), kind, mode, len(data))
            digest.update(json.dumps(header).encode("ascii") + b"\n")
            digest.update(data)
            member = tarfile.TarInfo(path.as_posix())
            member.mode = mode
            if kind == "link":
                links[path.as_posix()] = data
                member.type = tarfile.SYMTYPE
                member.linkname = os.fsdecode(data)
                archive.addfile(member)
            else:
                member.size = len(data)
                archive.addfile(member, io.BytesIO(data))
    tracked = _require(item.execute(*_git(item), "ls-tree", "-rz", "HEAD"), "vibe_git_tree_missing")
    baseline_links = {}
    protected = _paths_from_test_patch(item, case.test_patch)
    for entry in tracked.split(b"\0"):
        if entry.startswith(b"120000 blob "):
            details, filename = entry.split(b"\t", maxsplit=1)
            blob = details.rsplit(b" ", maxsplit=1)[-1].decode("ascii")
            baseline_links[os.fsdecode(filename)] = _require(
                item.execute(*_git(item), "cat-file", "blob", blob),
                "vibe_base_link_unavailable",
            )
        elif entry.startswith(b"160000 commit "):
            protected.add(os.fsdecode(entry.split(b"\t", maxsplit=1)[1]))
    if links != baseline_links:
        raise VibeRuntimeError("vibe_candidate_links_differ_from_base")
    for selector in case.target_selectors + case.regression_selectors:
        if "::" in selector and selector.split("::", 1)[0].endswith(".py"):
            protected.add(PurePosixPath(selector.split("::", 1)[0]).as_posix())

    _require(item.execute("mkdir", "-m", "700", STAGING), "vibe_candidate_stage_create_failed")
    _require(
        item.execute(
            "tar",
            "-xf",
            "-",
            "--no-same-owner",
            "-C",
            STAGING,
            data=output.getvalue(),
        ),
        "vibe_candidate_stage_extract_failed",
    )
    git = (
        *_git(item),
        "-c",
        "core.autocrlf=false",
        "-c",
        "core.filemode=true",
        f"--git-dir={item.workdir}/.git",
        f"--work-tree={STAGING}",
    )
    _require(item.execute(*git, "read-tree", "HEAD", cwd=STAGING, index=True), "vibe_index_failed")
    _require(
        item.execute(*git, "add", "-A", "--", ".", cwd=STAGING, index=True), "vibe_index_add_failed"
    )
    raw = _require(
        item.execute(
            *git,
            "diff",
            "--cached",
            "--name-only",
            "-z",
            "--no-renames",
            "HEAD",
            "--",
            ".",
            cwd=STAGING,
            index=True,
        ),
        "vibe_candidate_paths_unavailable",
    )
    ignored = []
    for name in map(os.fsdecode, filter(None, raw.split(b"\0"))):
        path = PurePosixPath(name)
        if (
            name in protected
            or path.name in _OWNED_CONFIGS
            or "test" in path.parts
            or local.is_repository_test_path(path)
        ):
            ignored.append(name)
    exclusions = [f":(exclude,literal){name}" for name in ignored]
    patch = _require(
        item.execute(
            *git,
            "diff",
            "--cached",
            "--binary",
            "--no-renames",
            "--no-ext-diff",
            "HEAD",
            "--",
            ".",
            *exclusions,
            cwd=STAGING,
            index=True,
        ),
        "vibe_candidate_patch_unavailable",
    )
    return patch, len(ignored), digest.hexdigest()


def _apply(item: _Container, patch: bytes, reason: str) -> None:
    if patch:
        _require(item.execute(*_git(item), "apply", *PATCH_OPTIONS, "-", data=patch), reason)


def _effective_test_command(case: VibeCase) -> tuple[bytes, dict[str, str]]:
    command = case.command.encode()
    if case.instance_id != "keats__tera-43" or case.command_sha256 != _TERA_43_COMMAND_SHA:
        return command, {}
    if case.parser != "parse_log_cargo" or _sha(command) != _TERA_43_COMMAND_SHA:
        raise VibeRuntimeError("vibe_tera_43_official_command_mismatch")
    effective = command.replace(b"cargo test ", b"cargo test --no-fail-fast ", 1)
    if _sha(effective) != _TERA_43_EFFECTIVE_COMMAND_SHA:
        raise VibeRuntimeError("vibe_tera_43_effective_command_mismatch")
    return effective, {
        "effective_command_sha256": _TERA_43_EFFECTIVE_COMMAND_SHA,
        "command_adapter": "cargo-test-no-fail-fast",
        "command_adapter_stock_evidence_sha256": _TERA_43_STOCK_EVIDENCE_SHA,
        "command_adapter_control_evidence_sha256": _TERA_43_CONTROL_EVIDENCE_SHA,
    }


def _prettier_57_stderr_capture(case: VibeCase, command: bytes) -> bool:
    if case.instance_id != _PRETTIER_57:
        return False
    if (
        case.base_commit != _PRETTIER_57_BASE
        or case.platform_image != _PRETTIER_57_IMAGE
        or case.parser != "parse_log_js_4"
        or case.command_sha256 != _PRETTIER_57_COMMAND_SHA
        or _sha(command) != _PRETTIER_57_COMMAND_SHA
    ):
        raise VibeRuntimeError("vibe_prettier_57_reporter_binding_mismatch")
    return True



def _prettier_source_route(case: VibeCase, command: bytes) -> dict[str, str | int]:
    """Require the explicitly reviewed position, immutable case and unchanged command."""
    if case.instance_id == _PRETTIER_57 or not case.instance_id.startswith("jlongster__prettier-"):
        return {}
    manifest = _pinned(PREFLIGHT / "arm-plan-004/arm-manifest.json", _PRETTIER_SOURCE_ROUTE_MANIFEST_SHA)
    entry = _PRETTIER_SOURCE_ROUTE_ROWS.get(case.instance_id)
    profile_sha = _PRETTIER_SOURCE_ROUTE_SHA
    if entry is None:
        positions = _PRETTIER_LATER_SOURCE_ROUTE_POSITIONS
        cohort = manifest["rows"][positions.start - 1 : positions.stop - 1]
        by_id = {row["instance_id"]: row["position"] for row in cohort}
        if case.instance_id not in by_id:
            return {}
        profile_sha = _PRETTIER_LATER_SOURCE_ROUTE_SHA
        profile = _pinned(PREFLIGHT / "reporter-transport-profile-002/route-profile.json", profile_sha)
        route_rows = profile["rows"]
        if (
            profile["schema"] != "personal-memory/vibe-prettier-source-stderr-route/v1"
            or profile["manifest_sha256"] != _PRETTIER_SOURCE_ROUTE_MANIFEST_SHA
            or profile["image_platform"] != "linux/amd64"
            or profile["repository"] != "jlongster/prettier"
            or profile["phase"] != "history_source"
            or profile["official_parser"] != "parse_log_js_4"
            or profile["official_command_sha256"] != _PRETTIER_57_COMMAND_SHA
            or tuple(by_id.values()) != tuple(positions)
            or {instance_id: row[0] for instance_id, row in route_rows.items()} != by_id
        ):
            raise VibeRuntimeError("vibe_prettier_source_route_profile_mismatch")
        entry = route_rows[case.instance_id]
    position, base, digest = entry
    row = manifest["rows"][position - 1]
    if (
        manifest["benchmark"] != "vibemembench"
        or row["position"] != position
        or row["instance_id"] != case.instance_id
        or row["phase"] != case.role
        or case.role != "history_source"
        or row["repository"] != case.repository
        or case.repository != "jlongster/prettier"
        or row["base_commit"] != base
        or case.base_commit != base
        or row["official_image_tag"] != case.image_tag
        or case.platform_image != "docker.io/swerebenchv2/jlongster-prettier@" + digest
        or case.parser != "parse_log_js_4"
        or case.command_sha256 != _PRETTIER_57_COMMAND_SHA
        or _sha(command) != _PRETTIER_57_COMMAND_SHA
    ):
        raise VibeRuntimeError("vibe_prettier_source_route_binding_mismatch")
    return {
        "test_output_transport_profile_sha256": profile_sha,
        "test_output_transport_profile_position": position,
    }


def _score_test(case: VibeCase, item: _Container) -> dict:
    nonce = uuid4().hex
    command, command_evidence = _effective_test_command(case)
    source_route = _prettier_source_route(case, command)
    capture_stderr = _prettier_57_stderr_capture(case, command) or bool(source_route)
    transport_options = {"capture_test_stderr": True} if capture_stderr else {}
    run = item.execute(
        "/bin/bash",
        "--noprofile",
        "--norc",
        "-c",
        _TEST_DRIVER,
        "vibe-test",
        nonce,
        data=command if command.endswith(b"\n") else command + b"\n",
        timeout=600,
        **transport_options,
    )
    stdout, stderr = run.stdout or b"", run.stderr or b""
    begin = f"__AML_VIBE_BEGIN_{nonce}__\n".encode()
    end = f"\n__AML_VIBE_END_{nonce}__={run.returncode}\n".encode()
    witness = stdout.startswith(begin) and stdout.endswith(end) and stdout.count(begin) == 1
    witness = witness and stdout.count(end) == 1 and 0 <= run.returncode < 126
    transport_evidence = {}
    if capture_stderr:
        from .vibemembench_scoring import score_vibemembench_jest18_log

        log = stderr
        scores = score_vibemembench_jest18_log(
            stderr,
            witness_stdout=stdout[len(begin) : -len(end)] if witness else b"",
            expected_target=case.target_selectors,
            expected_regression=case.regression_selectors,
            test_execution_proven=witness,
        )
        transport_evidence = {
            "test_output_transport": "jest18-bounded-separate-stderr-v1",
            "official_passed_match_stream": "reporter_stderr_unadapted_js4",
            **(source_route or {"test_output_transport_diagnosis_sha256": _PRETTIER_57_STDERR_DIAGNOSIS_SHA}),
            "test_stdout_bytes": len(stdout),
            "test_stdout_sha256": _sha(stdout),
            "test_stderr_bytes": len(stderr),
            "test_stderr_sha256": _sha(stderr),
        }
    else:
        log = stdout[len(begin) : -len(end)] + stderr if witness else stdout + stderr
        scores = score_vibemembench_log(
            log,
            parser_name=case.parser,
            expected_target=case.target_selectors,
            expected_regression=case.regression_selectors,
            test_execution_proven=witness,
        )
    return {
        "official_command_sha256": case.command_sha256,
        **command_evidence,
        **transport_evidence,
        "official_parser": case.parser,
        "scoring_helper_sha256": SCORING_HELPER_SHA,
        "raw_test_log_sha256": _sha(log),
        "test_exit_code": run.returncode,
        "test_execution_witness": witness,
        "scoring_status": scores.status,
        "official_passed_match": scores.official_passed_match,
        "mocha_numbered_failed_fallback_count": scores.mocha_numbered_failed_fallback_count,
        "target": {"PASS": True, "FAIL": False}.get(scores.target.verdict),
        "regression": {"PASS": True, "FAIL": False}.get(scores.regression.verdict),
        "target_counts": asdict(scores.target),
        "regression_counts": asdict(scores.regression),
    }


def _evaluate(
    case: VibeCase, candidate: Path | None, output: Path, *, reference_patch: bytes | None
) -> dict:
    output.mkdir(parents=True, exist_ok=False, mode=0o700)
    audit = output / "container-cleanup.json"
    result = {
        "instance_id": case.instance_id,
        "provider_called": False,
        "mode": "reference"
        if reference_patch is not None
        else "candidate"
        if candidate
        else "base",
        "target": None,
        "regression": None,
        "base_commit": case.base_commit,
        "platform_image": case.platform_image,
    }
    try:
        with _container(case, output / "container-request.json", audit) as (item, image):
            patch = reference_patch or b""
            if candidate is not None:
                patch, ignored, tree_sha = _candidate_patch(item, case, candidate)
                result["candidate_tree_sha256"] = tree_sha
                result["ignored_protected_file_count"] = ignored
            _apply(item, patch, "vibe_reference_or_candidate_patch_failed")
            _apply(item, case.test_patch, "vibe_hidden_test_patch_apply_failed")
            result["applied_patch_sha256"] = _sha(patch)
            result["local_platform_config_id"] = image
            result.update(_score_test(case, item))
    except VibeRuntimeError as error:
        result["reason"] = str(error)
    except subprocess.TimeoutExpired:
        result["reason"] = "vibe_evaluation_timeout"
    except (OSError, ValueError, StopIteration):
        result["reason"] = "vibe_evaluation_input_or_evidence_unavailable"
    cleanup = json.loads(audit.read_bytes()) if audit.is_file() else {"absent": False}
    absent = cleanup.get("absent") is True
    if not absent:
        result.update(target=None, regression=None, reason="vibe_evaluator_cleanup_unverified")
    result["owned_evaluator_cleanup"] = [cleanup]
    result["owned_absence_verified"] = absent
    local._save(output / "receipt.json", result)
    return result
