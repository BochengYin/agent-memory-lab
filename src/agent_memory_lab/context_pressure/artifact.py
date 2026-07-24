"""Verify a pinned LongCodeBench artifact without loading model inputs."""

from __future__ import annotations

import json
import stat
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from agent_memory_lab._filesystem_safety import copy_verified_regular_file
from agent_memory_lab.context_pressure.validation import ContextPressureDiagnostic


class ContextPressureArtifactError(ValueError):
    """A context-pressure dataset artifact did not match its sealed manifest."""


@dataclass(frozen=True)
class ContextPressureArtifactInspection:
    diagnostic_id: str
    artifact_sha256: str
    compressed_bytes: int
    verified_tier_fingerprints: tuple[tuple[int, str], ...]


def _safe_zip_members(archive: zipfile.ZipFile) -> frozenset[str]:
    names: set[str] = set()
    for member in archive.infolist():
        path = PurePosixPath(member.filename)
        if (
            not member.filename
            or path.is_absolute()
            or ".." in path.parts
            or "." in path.parts
            or "\x00" in member.filename
            or member.flag_bits & 0x1
        ):
            raise ContextPressureArtifactError("artifact contains an unsafe ZIP member")
        file_type = (member.external_attr >> 16) & 0o170000
        if file_type == stat.S_IFLNK:
            raise ContextPressureArtifactError("artifact ZIP members cannot be symlinks")
        names.add(member.filename.rstrip("/"))
    return frozenset(names)


def _load_zip_mapping(
    archive: zipfile.ZipFile,
    member: str,
) -> dict[str, object]:
    try:
        raw = archive.read(member)
        value = json.loads(raw)
    except (KeyError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ContextPressureArtifactError(f"artifact metadata is invalid: {member}") from error
    if not isinstance(value, dict):
        raise ContextPressureArtifactError(f"artifact metadata must be an object: {member}")
    return value


def verify_context_pressure_artifact(
    diagnostic: ContextPressureDiagnostic,
    artifact_path: Path,
) -> ContextPressureArtifactInspection:
    """Verify exact artifact bytes and each declared Hugging Face Dataset fingerprint."""

    try:
        metadata = artifact_path.lstat()
    except OSError as error:
        raise ContextPressureArtifactError("context-pressure artifact is unavailable") from error
    if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISREG(metadata.st_mode):
        raise ContextPressureArtifactError("context-pressure artifact must be a regular file")
    if metadata.st_size != diagnostic.compressed_bytes:
        raise ContextPressureArtifactError("context-pressure artifact size mismatch")
    with tempfile.TemporaryDirectory(prefix="agent-memory-lab-context-pressure-") as raw:
        sealed_artifact = Path(raw) / diagnostic.artifact
        try:
            copy_verified_regular_file(
                artifact_path,
                sealed_artifact,
                expected_sha256=diagnostic.artifact_sha256,
            )
            sealed_metadata = sealed_artifact.lstat()
            if sealed_metadata.st_size != diagnostic.compressed_bytes:
                raise ContextPressureArtifactError("context-pressure artifact size mismatch")
            archive = zipfile.ZipFile(sealed_artifact)
        except ContextPressureArtifactError:
            raise
        except OSError as error:
            raise ContextPressureArtifactError(
                "context-pressure artifact hash or identity mismatch"
            ) from error
        except zipfile.BadZipFile as error:
            raise ContextPressureArtifactError(
                "context-pressure artifact is not a valid ZIP"
            ) from error
        verified: list[tuple[int, str]] = []
        with archive:
            members = _safe_zip_members(archive)
            for tier in diagnostic.tiers:
                prefix = str(tier.dataset_path)
                state_member = f"{prefix}/state.json"
                info_member = f"{prefix}/dataset_info.json"
                if state_member not in members or info_member not in members:
                    raise ContextPressureArtifactError(
                        f"artifact is missing tier metadata: {tier.context_tokens}"
                    )
                state = _load_zip_mapping(archive, state_member)
                if state.get("_fingerprint") != tier.dataset_fingerprint:
                    raise ContextPressureArtifactError(
                        f"artifact tier fingerprint mismatch: {tier.context_tokens}"
                    )
                data_files = state.get("_data_files")
                if not isinstance(data_files, list) or not data_files:
                    raise ContextPressureArtifactError(
                        f"artifact tier has no declared data files: {tier.context_tokens}"
                    )
                for index, raw_file in enumerate(data_files):
                    if not isinstance(raw_file, dict) or set(raw_file) != {"filename"}:
                        raise ContextPressureArtifactError(
                            f"artifact tier data file is invalid: {tier.context_tokens}:{index}"
                        )
                    filename = raw_file["filename"]
                    if not isinstance(filename, str):
                        raise ContextPressureArtifactError(
                            f"artifact tier data filename is invalid: "
                            f"{tier.context_tokens}:{index}"
                        )
                    relative = PurePosixPath(filename)
                    if (
                        relative.is_absolute()
                        or ".." in relative.parts
                        or len(relative.parts) != 1
                    ):
                        raise ContextPressureArtifactError(
                            f"artifact tier data filename is unsafe: "
                            f"{tier.context_tokens}:{index}"
                        )
                    if f"{prefix}/{filename}" not in members:
                        raise ContextPressureArtifactError(
                            f"artifact tier data file is missing: "
                            f"{tier.context_tokens}:{index}"
                        )
                verified.append((tier.context_tokens, tier.dataset_fingerprint))
    return ContextPressureArtifactInspection(
        diagnostic_id=diagnostic.diagnostic_id,
        artifact_sha256=diagnostic.artifact_sha256,
        compressed_bytes=diagnostic.compressed_bytes,
        verified_tier_fingerprints=tuple(verified),
    )
