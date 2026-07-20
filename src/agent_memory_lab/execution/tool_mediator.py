"""Harness-owned exact argv-prefix authorization and executable mediation."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import stat
import subprocess
import sys
from dataclasses import dataclass
from pathlib import PurePosixPath
from types import TracebackType
from typing import Any

from agent_memory_lab.models.tool_mediator import (
    AuthoritativeToolDescriptor,
    ToolMediatorDenialPolicy,
    calculate_tool_mediator_configuration_sha256,
)

HARNESS_TOOL_MEDIATOR_IMPLEMENTATION_ID = "agent-memory-lab-tool-mediator"
HARNESS_TOOL_MEDIATOR_IMPLEMENTATION_VERSION = "1"
HARNESS_TOOL_MEDIATOR_PROFILE_CONTENT_SHA256 = hashlib.sha256(
    json.dumps(
        {
            "denial_policy": ToolMediatorDenialPolicy.EXACT_ARGV_PREFIX_FAIL_CLOSED.value,
            "execution": "verified-open-file-descriptor-without-shell",
            "implementation_id": HARNESS_TOOL_MEDIATOR_IMPLEMENTATION_ID,
            "implementation_version": HARNESS_TOOL_MEDIATOR_IMPLEMENTATION_VERSION,
            "request_contract": "immutable-exact-argv-prefix",
            "schema_version": 1,
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
).hexdigest()


class ToolMediatorDenied(RuntimeError):
    """A request or resolved artifact did not satisfy the authoritative descriptor."""


def build_authoritative_tool_descriptor(
    *,
    contribution_id: str,
    public_executable: str,
    artifact_evidence_id: str,
    artifact_version: str,
    artifact_source_revision: str,
    artifact_path: PurePosixPath,
    artifact_content_sha256: str,
    allowed_subcommands: tuple[tuple[str, ...], ...],
) -> AuthoritativeToolDescriptor:
    """Resolve a declarative subcommand allowlist into canonical full argv prefixes."""

    prefixes = tuple(sorted((public_executable, *subcommand) for subcommand in allowed_subcommands))
    denial_policy = ToolMediatorDenialPolicy.EXACT_ARGV_PREFIX_FAIL_CLOSED
    configuration_sha256 = calculate_tool_mediator_configuration_sha256(
        contribution_id=contribution_id,
        public_executable=public_executable,
        mediator_implementation_id=HARNESS_TOOL_MEDIATOR_IMPLEMENTATION_ID,
        mediator_implementation_version=HARNESS_TOOL_MEDIATOR_IMPLEMENTATION_VERSION,
        artifact_evidence_id=artifact_evidence_id,
        artifact_executable=public_executable,
        artifact_version=artifact_version,
        artifact_source_revision=artifact_source_revision,
        artifact_path=artifact_path,
        artifact_content_sha256=artifact_content_sha256,
        allowed_argv_prefixes=prefixes,
        denial_policy=denial_policy,
    )
    return AuthoritativeToolDescriptor(
        contribution_id=contribution_id,
        public_executable=public_executable,
        mediator_implementation_id=HARNESS_TOOL_MEDIATOR_IMPLEMENTATION_ID,
        mediator_implementation_version=HARNESS_TOOL_MEDIATOR_IMPLEMENTATION_VERSION,
        mediator_configuration_sha256=configuration_sha256,
        artifact_evidence_id=artifact_evidence_id,
        artifact_executable=public_executable,
        artifact_version=artifact_version,
        artifact_source_revision=artifact_source_revision,
        artifact_path=artifact_path,
        artifact_content_sha256=artifact_content_sha256,
        allowed_argv_prefixes=prefixes,
        denial_policy=denial_policy,
    )


def authoritative_tool_descriptor_json(
    descriptor: AuthoritativeToolDescriptor,
) -> dict[str, object]:
    """Return the strict manifest/WAL representation of one descriptor."""

    if type(descriptor) is not AuthoritativeToolDescriptor:
        raise TypeError("descriptor must be an AuthoritativeToolDescriptor")
    return {
        "allowed_argv_prefixes": [list(prefix) for prefix in descriptor.allowed_argv_prefixes],
        "artifact": {
            "container_path": str(descriptor.artifact_path),
            "content_sha256": descriptor.artifact_content_sha256,
            "evidence_id": descriptor.artifact_evidence_id,
            "executable": descriptor.artifact_executable,
            "source_revision": descriptor.artifact_source_revision,
            "version": descriptor.artifact_version,
        },
        "contribution_id": descriptor.contribution_id,
        "denial_policy": descriptor.denial_policy.value,
        "mediator_configuration_sha256": descriptor.mediator_configuration_sha256,
        "mediator_implementation_id": descriptor.mediator_implementation_id,
        "mediator_implementation_version": descriptor.mediator_implementation_version,
        "public_executable": descriptor.public_executable,
    }


def decode_authoritative_tool_descriptor(
    value: object,
) -> AuthoritativeToolDescriptor:
    """Strictly decode untrusted JSON before reconstructing the typed descriptor."""

    raw = _exact_object(
        value,
        "authoritative tool descriptor",
        {
            "allowed_argv_prefixes",
            "artifact",
            "contribution_id",
            "denial_policy",
            "mediator_configuration_sha256",
            "mediator_implementation_id",
            "mediator_implementation_version",
            "public_executable",
        },
    )
    artifact = _exact_object(
        raw["artifact"],
        "authoritative tool artifact",
        {
            "container_path",
            "content_sha256",
            "evidence_id",
            "executable",
            "source_revision",
            "version",
        },
    )
    raw_prefixes = raw["allowed_argv_prefixes"]
    if not isinstance(raw_prefixes, list) or any(
        not isinstance(prefix, list) for prefix in raw_prefixes
    ):
        raise ValueError("allowed_argv_prefixes must be a JSON array of arrays")
    try:
        return AuthoritativeToolDescriptor(
            contribution_id=_string(raw["contribution_id"], "contribution_id"),
            public_executable=_string(raw["public_executable"], "public_executable"),
            mediator_implementation_id=_string(
                raw["mediator_implementation_id"],
                "mediator_implementation_id",
            ),
            mediator_implementation_version=_string(
                raw["mediator_implementation_version"],
                "mediator_implementation_version",
            ),
            mediator_configuration_sha256=_string(
                raw["mediator_configuration_sha256"],
                "mediator_configuration_sha256",
            ),
            artifact_evidence_id=_string(artifact["evidence_id"], "artifact evidence_id"),
            artifact_executable=_string(artifact["executable"], "artifact executable"),
            artifact_version=_string(artifact["version"], "artifact version"),
            artifact_source_revision=_string(
                artifact["source_revision"],
                "artifact source_revision",
            ),
            artifact_path=PurePosixPath(
                _string(artifact["container_path"], "artifact container_path")
            ),
            artifact_content_sha256=_string(
                artifact["content_sha256"],
                "artifact content_sha256",
            ),
            allowed_argv_prefixes=tuple(
                tuple(_string(token, "argv prefix token") for token in prefix)
                for prefix in raw_prefixes
            ),
            denial_policy=ToolMediatorDenialPolicy(_string(raw["denial_policy"], "denial_policy")),
        )
    except (TypeError, ValueError) as error:
        raise ValueError(f"invalid authoritative tool descriptor: {error}") from error


@dataclass
class AuthorizedToolInvocation:
    """A verified executable held open until the harness starts the child process."""

    descriptor: AuthoritativeToolDescriptor
    public_argv: tuple[str, ...]
    executable_file_descriptor: int
    executable_argv: tuple[str, ...]
    _closed: bool = False

    def close(self) -> None:
        if not self._closed:
            os.close(self.executable_file_descriptor)
            self._closed = True

    def __enter__(self) -> AuthorizedToolInvocation:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()


class ToolMediatorPolicy:
    """Closed-world mapping from public argv prefixes to verified image artifacts."""

    def __init__(self, descriptors: tuple[AuthoritativeToolDescriptor, ...]) -> None:
        if (
            type(descriptors) is not tuple
            or not descriptors
            or any(
                type(descriptor) is not AuthoritativeToolDescriptor for descriptor in descriptors
            )
        ):
            raise ValueError("descriptors must be a non-empty tuple of authoritative descriptors")
        if any(
            descriptor.mediator_implementation_id != HARNESS_TOOL_MEDIATOR_IMPLEMENTATION_ID
            or descriptor.mediator_implementation_version
            != HARNESS_TOOL_MEDIATOR_IMPLEMENTATION_VERSION
            or descriptor.denial_policy
            is not ToolMediatorDenialPolicy.EXACT_ARGV_PREFIX_FAIL_CLOSED
            for descriptor in descriptors
        ):
            raise ValueError("descriptors must target the harness-owned mediator contract")
        prefixes = [
            prefix for descriptor in descriptors for prefix in descriptor.allowed_argv_prefixes
        ]
        if len(prefixes) != len(set(prefixes)):
            raise ValueError("authoritative argv prefixes must be globally unique")
        for index, prefix in enumerate(prefixes):
            for other in prefixes[index + 1 :]:
                if prefix[: len(other)] == other or other[: len(prefix)] == prefix:
                    raise ValueError("authoritative argv prefixes must not overlap")
        artifact_by_public_executable: dict[str, tuple[object, ...]] = {}
        for descriptor in descriptors:
            artifact_identity = (
                descriptor.artifact_evidence_id,
                descriptor.artifact_path,
                descriptor.artifact_content_sha256,
            )
            prior_identity = artifact_by_public_executable.setdefault(
                descriptor.public_executable,
                artifact_identity,
            )
            if prior_identity != artifact_identity:
                raise ValueError(
                    "one public executable cannot resolve to multiple artifact identities"
                )
        self._descriptors = descriptors

    def authorize(self, requested_argv: tuple[str, ...]) -> AuthorizedToolInvocation:
        if isinstance(requested_argv, str):
            raise ToolMediatorDenied("shell strings are forbidden by the tool mediator")
        if (
            type(requested_argv) is not tuple
            or not requested_argv
            or any(
                type(token) is not str or not token or "\x00" in token for token in requested_argv
            )
        ):
            raise ToolMediatorDenied("requested argv must be a non-empty immutable token tuple")

        public_executables = {descriptor.public_executable for descriptor in self._descriptors}
        if requested_argv[0] not in public_executables:
            raise ToolMediatorDenied("argv[0] is not an authoritative public executable")
        descriptor = next(
            (
                candidate
                for candidate in self._descriptors
                if any(
                    requested_argv[: len(prefix)] == prefix
                    for prefix in candidate.allowed_argv_prefixes
                )
            ),
            None,
        )
        if descriptor is None:
            raise ToolMediatorDenied("request does not match an authoritative argv prefix")

        executable_file_descriptor = _open_verified_artifact(descriptor)
        descriptor_path = (
            f"/proc/self/fd/{executable_file_descriptor}"
            if sys.platform.startswith("linux")
            else f"/dev/fd/{executable_file_descriptor}"
        )
        return AuthorizedToolInvocation(
            descriptor=descriptor,
            public_argv=requested_argv,
            executable_file_descriptor=executable_file_descriptor,
            executable_argv=(descriptor_path, *requested_argv[1:]),
        )

    def execute(
        self,
        requested_argv: tuple[str, ...],
        *,
        timeout_seconds: float | None = None,
    ) -> subprocess.CompletedProcess[bytes]:
        """Run only an authorized fd-backed executable, never a shell command."""

        with self.authorize(requested_argv) as invocation:
            return subprocess.run(
                invocation.executable_argv,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                check=False,
                close_fds=True,
                pass_fds=(invocation.executable_file_descriptor,),
                shell=False,
                timeout=timeout_seconds,
            )


@dataclass(frozen=True)
class HarnessToolMediatorEntrypoint:
    """An entrypoint whose descriptor set is injected only by the harness."""

    policy: ToolMediatorPolicy

    def invoke(
        self,
        requested_argv: tuple[str, ...],
        *,
        timeout_seconds: float | None = None,
    ) -> subprocess.CompletedProcess[bytes]:
        if type(self.policy) is not ToolMediatorPolicy:
            raise TypeError("policy must be a ToolMediatorPolicy")
        return self.policy.execute(requested_argv, timeout_seconds=timeout_seconds)


def _open_verified_artifact(descriptor: AuthoritativeToolDescriptor) -> int:
    try:
        file_descriptor = _open_absolute_path_without_symlinks(descriptor.artifact_path)
    except OSError as error:
        raise ToolMediatorDenied(
            "artifact path contains a symbolic link or is not an exact regular file"
        ) from error
    try:
        metadata_before = os.fstat(file_descriptor)
        if not stat.S_ISREG(metadata_before.st_mode):
            raise ToolMediatorDenied("artifact is not an exact regular file")
        if stat.S_IMODE(metadata_before.st_mode) & 0o111 == 0:
            raise ToolMediatorDenied("artifact is not executable")
        digest = hashlib.sha256()
        while chunk := os.read(file_descriptor, 1024 * 1024):
            digest.update(chunk)
        metadata_after = os.fstat(file_descriptor)
        if (
            metadata_after.st_dev != metadata_before.st_dev
            or metadata_after.st_ino != metadata_before.st_ino
            or metadata_after.st_size != metadata_before.st_size
            or metadata_after.st_mtime_ns != metadata_before.st_mtime_ns
            or digest.hexdigest() != descriptor.artifact_content_sha256
        ):
            raise ToolMediatorDenied("artifact content identity differs from formal admission")
        os.lseek(file_descriptor, 0, os.SEEK_SET)
        if sys.platform.startswith("linux"):
            sealed_file_descriptor = _copy_to_sealed_executable(file_descriptor)
            os.close(file_descriptor)
            return sealed_file_descriptor
        return file_descriptor
    except BaseException:
        os.close(file_descriptor)
        raise


def _open_absolute_path_without_symlinks(path: PurePosixPath) -> int:
    parts = path.parts
    directory_file_descriptor = os.open(
        "/",
        os.O_RDONLY | getattr(os, "O_DIRECTORY", 0),
    )
    try:
        for part in parts[1:-1]:
            next_directory = os.open(
                part,
                os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0),
                dir_fd=directory_file_descriptor,
            )
            os.close(directory_file_descriptor)
            directory_file_descriptor = next_directory
        return os.open(
            parts[-1],
            os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0),
            dir_fd=directory_file_descriptor,
        )
    finally:
        os.close(directory_file_descriptor)


def _copy_to_sealed_executable(source_file_descriptor: int) -> int:
    if not hasattr(os, "memfd_create"):
        raise ToolMediatorDenied("Linux tool mediation requires sealed memfd support")
    required_constants = (
        "F_ADD_SEALS",
        "F_SEAL_GROW",
        "F_SEAL_SEAL",
        "F_SEAL_SHRINK",
        "F_SEAL_WRITE",
    )
    if any(not hasattr(fcntl, name) for name in required_constants):
        raise ToolMediatorDenied("Linux tool mediation requires memfd sealing support")
    flags = getattr(os, "MFD_CLOEXEC", 0) | getattr(os, "MFD_ALLOW_SEALING", 0)
    sealed_file_descriptor = os.memfd_create("agent-memory-lab-tool", flags)
    try:
        while chunk := os.read(source_file_descriptor, 1024 * 1024):
            view = memoryview(chunk)
            while view:
                written = os.write(sealed_file_descriptor, view)
                view = view[written:]
        os.fchmod(sealed_file_descriptor, 0o500)
        seals = (
            fcntl.F_SEAL_GROW
            | fcntl.F_SEAL_SEAL
            | fcntl.F_SEAL_SHRINK
            | fcntl.F_SEAL_WRITE
        )
        fcntl.fcntl(sealed_file_descriptor, fcntl.F_ADD_SEALS, seals)
        os.lseek(sealed_file_descriptor, 0, os.SEEK_SET)
        return sealed_file_descriptor
    except BaseException:
        os.close(sealed_file_descriptor)
        raise


def _exact_object(
    value: object,
    label: str,
    keys: set[str],
) -> dict[str, Any]:
    if (
        not isinstance(value, dict)
        or set(value) != keys
        or any(not isinstance(key, str) for key in value)
    ):
        raise ValueError(f"{label} must contain exactly the required fields")
    return value


def _string(value: object, label: str) -> str:
    if type(value) is not str or not value:
        raise ValueError(f"{label} must be a non-empty string")
    return value
