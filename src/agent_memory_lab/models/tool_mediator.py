"""Immutable authorization data for harness-owned tool mediation."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from enum import StrEnum
from pathlib import PurePosixPath

from agent_memory_lab.models.memory import validate_stable_identifier


class ToolMediatorDenialPolicy(StrEnum):
    """Closed-world policy attached to every authoritative tool descriptor."""

    EXACT_ARGV_PREFIX_FAIL_CLOSED = "exact_argv_prefix_fail_closed"


@dataclass(frozen=True)
class AuthoritativeToolDescriptor:
    """One exact public argv surface resolved to one immutable image artifact."""

    contribution_id: str
    public_executable: str
    mediator_implementation_id: str
    mediator_implementation_version: str
    mediator_configuration_sha256: str
    artifact_evidence_id: str
    artifact_executable: str
    artifact_version: str
    artifact_source_revision: str
    artifact_path: PurePosixPath
    artifact_content_sha256: str
    allowed_argv_prefixes: tuple[tuple[str, ...], ...]
    denial_policy: ToolMediatorDenialPolicy

    def __post_init__(self) -> None:
        for name in (
            "contribution_id",
            "public_executable",
            "mediator_implementation_id",
            "mediator_implementation_version",
            "artifact_evidence_id",
            "artifact_executable",
        ):
            validate_stable_identifier(name, getattr(self, name))
        if self.artifact_executable != self.public_executable:
            raise ValueError("artifact_executable must match public_executable")
        if not isinstance(self.artifact_version, str) or not self.artifact_version:
            raise ValueError("artifact_version must be a non-empty string")
        if (
            not isinstance(self.artifact_source_revision, str)
            or len(self.artifact_source_revision) != 40
            or any(
                character not in "0123456789abcdef" for character in self.artifact_source_revision
            )
        ):
            raise ValueError("artifact_source_revision must be a lowercase Git object id")
        if (
            type(self.artifact_path) is not PurePosixPath
            or not self.artifact_path.is_absolute()
            or self.artifact_path == PurePosixPath("/")
            or ".." in self.artifact_path.parts
            or "\x00" in str(self.artifact_path)
        ):
            raise ValueError("artifact_path must be a strict absolute POSIX path")
        _require_sha256("artifact_content_sha256", self.artifact_content_sha256)
        _require_sha256(
            "mediator_configuration_sha256",
            self.mediator_configuration_sha256,
        )
        if type(self.denial_policy) is not ToolMediatorDenialPolicy:
            raise ValueError("denial_policy must be a ToolMediatorDenialPolicy")
        _validate_argv_prefixes(self.allowed_argv_prefixes, self.public_executable)
        expected_configuration_sha256 = calculate_tool_mediator_configuration_sha256(
            contribution_id=self.contribution_id,
            public_executable=self.public_executable,
            mediator_implementation_id=self.mediator_implementation_id,
            mediator_implementation_version=self.mediator_implementation_version,
            artifact_evidence_id=self.artifact_evidence_id,
            artifact_executable=self.artifact_executable,
            artifact_version=self.artifact_version,
            artifact_source_revision=self.artifact_source_revision,
            artifact_path=self.artifact_path,
            artifact_content_sha256=self.artifact_content_sha256,
            allowed_argv_prefixes=self.allowed_argv_prefixes,
            denial_policy=self.denial_policy,
        )
        if self.mediator_configuration_sha256 != expected_configuration_sha256:
            raise ValueError("mediator_configuration_sha256 does not match descriptor content")


@dataclass(frozen=True)
class CodingTaskToolAuthorization:
    """Closed-world authoritative descriptors admitted for one CodingTask."""

    coding_task_id: str
    descriptors: tuple[AuthoritativeToolDescriptor, ...]

    def __post_init__(self) -> None:
        validate_stable_identifier("coding_task_id", self.coding_task_id)
        if type(self.descriptors) is not tuple or any(
            type(descriptor) is not AuthoritativeToolDescriptor
            for descriptor in self.descriptors
        ):
            raise ValueError(
                "descriptors must be a tuple of AuthoritativeToolDescriptor values"
            )
        identities = tuple(
            descriptor.contribution_id for descriptor in self.descriptors
        )
        if identities != tuple(sorted(identities)) or len(identities) != len(
            set(identities)
        ):
            raise ValueError("descriptors must have unique canonical contribution ids")


def calculate_tool_mediator_configuration_sha256(
    *,
    contribution_id: str,
    public_executable: str,
    mediator_implementation_id: str,
    mediator_implementation_version: str,
    artifact_evidence_id: str,
    artifact_executable: str,
    artifact_version: str,
    artifact_source_revision: str,
    artifact_path: PurePosixPath,
    artifact_content_sha256: str,
    allowed_argv_prefixes: tuple[tuple[str, ...], ...],
    denial_policy: ToolMediatorDenialPolicy,
) -> str:
    """Hash the complete mediator configuration without trusting a supplied digest."""

    encoded = json.dumps(
        {
            "allowed_argv_prefixes": [list(prefix) for prefix in allowed_argv_prefixes],
            "artifact": {
                "container_path": str(artifact_path),
                "content_sha256": artifact_content_sha256,
                "evidence_id": artifact_evidence_id,
                "executable": artifact_executable,
                "source_revision": artifact_source_revision,
                "version": artifact_version,
            },
            "contribution_id": contribution_id,
            "denial_policy": denial_policy.value,
            "mediator_implementation_id": mediator_implementation_id,
            "mediator_implementation_version": mediator_implementation_version,
            "public_executable": public_executable,
            "schema_version": 1,
        },
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _validate_argv_prefixes(
    prefixes: tuple[tuple[str, ...], ...],
    public_executable: str,
) -> None:
    if (
        type(prefixes) is not tuple
        or not prefixes
        or any(
            type(prefix) is not tuple
            or len(prefix) < 2
            or prefix[0] != public_executable
            or any(
                type(token) is not str
                or not token
                or "\x00" in token
                or any(character.isspace() for character in token)
                for token in prefix
            )
            for prefix in prefixes
        )
    ):
        raise ValueError(
            "allowed_argv_prefixes must be non-empty immutable prefixes for public_executable"
        )
    if prefixes != tuple(sorted(prefixes)) or len(prefixes) != len(set(prefixes)):
        raise ValueError("allowed_argv_prefixes must be unique and canonically sorted")
    try:
        for prefix in prefixes:
            for token in prefix:
                if token.startswith("-"):
                    raise ValueError("argv prefix tokens must not begin with '-'")
                validate_stable_identifier("argv prefix token", token)
    except ValueError as error:
        raise ValueError("allowed_argv_prefixes contain an unsafe token") from error
    for index, prefix in enumerate(prefixes):
        for other in prefixes[index + 1 :]:
            if other[: len(prefix)] == prefix:
                raise ValueError("allowed_argv_prefixes must not overlap")


def _require_sha256(name: str, value: object) -> None:
    if (
        not isinstance(value, str)
        or len(value) != 64
        or any(character not in "0123456789abcdef" for character in value)
    ):
        raise ValueError(f"{name} must be a lowercase SHA-256 digest")
