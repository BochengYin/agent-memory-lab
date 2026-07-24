"""Derive and verify the binding between a summary and its records.jsonl source."""

from __future__ import annotations

import hashlib
import json
import os
import stat
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, get_args

from agent_memory_lab.models.metrics import RunRecordSourceSeal
from agent_memory_lab.models.outcomes import BenchmarkRunDisposition
from agent_memory_lab.models.run_records import (
    BenchmarkRunSummaryCommitment,
    RunRecordEnvelope,
    RunRecordPayload,
)
from agent_memory_lab.run_records.encoding import encode_run_record_envelope


class RunRecordSourceVerificationError(ValueError):
    """A records.jsonl file is unsafe, malformed, or does not match its summary."""


_KNOWN_PAYLOAD_TYPES = frozenset(
    payload_type.__name__ for payload_type in get_args(RunRecordPayload)
)


@dataclass(frozen=True)
class VerifiedRunRecordSource:
    """The terminal semantic commitment from one safely verified records source."""

    summary_commitment: BenchmarkRunSummaryCommitment
    encoded_records: bytes = field(default=b"", repr=False, compare=False)


@dataclass(frozen=True)
class _ParsedRunRecordSource:
    envelopes: tuple[dict[str, Any], ...]
    raw_lines: tuple[bytes, ...]


@dataclass(frozen=True)
class _SourceFileIdentity:
    device: int
    inode: int
    file_type: int
    mode: int
    owner: int
    size: int
    modified_at_ns: int
    changed_at_ns: int

    @classmethod
    def from_metadata(cls, metadata: os.stat_result) -> _SourceFileIdentity:
        return cls(
            device=metadata.st_dev,
            inode=metadata.st_ino,
            file_type=stat.S_IFMT(metadata.st_mode),
            mode=stat.S_IMODE(metadata.st_mode),
            owner=metadata.st_uid,
            size=metadata.st_size,
            modified_at_ns=metadata.st_mtime_ns,
            changed_at_ns=metadata.st_ctime_ns,
        )


def build_run_record_source_seal(
    records: tuple[RunRecordEnvelope, ...],
) -> RunRecordSourceSeal:
    """Seal the canonical bytes that RunRecorder writes for a typed record sequence."""

    if type(records) is not tuple or any(
        type(record) is not RunRecordEnvelope for record in records
    ):
        raise TypeError("records must be a tuple of RunRecordEnvelope values")
    if not records:
        raise ValueError("records must not be empty")
    sequence_numbers = tuple(record.sequence_number for record in records)
    if sequence_numbers != tuple(range(1, len(records) + 1)):
        raise ValueError("run record sequence numbers must be consecutive from one")
    record_ids = tuple(record.record_id for record in records)
    if len(record_ids) != len(set(record_ids)):
        raise ValueError("run record ids must be unique")
    encoded = b"".join(encode_run_record_envelope(record) for record in records)
    return RunRecordSourceSeal(
        sha256=hashlib.sha256(encoded).hexdigest(),
        byte_count=len(encoded),
        record_count=len(records),
    )


def verify_run_record_source(
    path: Path,
    expected: RunRecordSourceSeal,
) -> VerifiedRunRecordSource:
    """Safely read, source-seal, and terminal-commitment verify one JSONL file."""

    if not isinstance(path, Path):
        raise TypeError("path must be a Path")
    if type(expected) is not RunRecordSourceSeal:
        raise TypeError("expected must be a RunRecordSourceSeal")
    encoded = _read_stable_regular_file(path, expected.byte_count)
    parsed = _parse_jsonl_envelopes(encoded)
    if len(parsed.envelopes) != expected.record_count:
        raise RunRecordSourceVerificationError(
            "records.jsonl record count does not match the summary source seal"
        )
    if len(encoded) != expected.byte_count:
        raise RunRecordSourceVerificationError(
            "records.jsonl byte count does not match the summary source seal"
        )
    if hashlib.sha256(encoded).hexdigest() != expected.sha256:
        raise RunRecordSourceVerificationError(
            "records.jsonl SHA-256 does not match the summary source seal"
        )
    verified = _verify_terminal_summary_commitment(parsed)
    return VerifiedRunRecordSource(
        summary_commitment=verified.summary_commitment,
        encoded_records=encoded,
    )


def _read_stable_regular_file(path: Path, expected_byte_count: int) -> bytes:
    no_follow = getattr(os, "O_NOFOLLOW", None)
    if no_follow is None:
        raise RunRecordSourceVerificationError("records.jsonl verification requires O_NOFOLLOW")
    try:
        path_metadata = path.lstat()
    except OSError as error:
        raise RunRecordSourceVerificationError("records.jsonl cannot be inspected") from error
    if stat.S_ISLNK(path_metadata.st_mode):
        raise RunRecordSourceVerificationError("records.jsonl must not be a symbolic link")
    if not stat.S_ISREG(path_metadata.st_mode):
        raise RunRecordSourceVerificationError("records.jsonl must be a regular file")

    descriptor: int | None = None
    try:
        descriptor = os.open(path, os.O_RDONLY | no_follow)
        opened_metadata = os.fstat(descriptor)
        expected_identity = _SourceFileIdentity.from_metadata(opened_metadata)
        if expected_identity.file_type != stat.S_IFREG:
            raise RunRecordSourceVerificationError("records.jsonl must be a regular file")
        if expected_identity.owner != os.geteuid():
            raise RunRecordSourceVerificationError(
                "records.jsonl must be owned by the verification process user"
            )
        if expected_identity.mode & 0o077:
            raise RunRecordSourceVerificationError(
                "records.jsonl must not be accessible by group or other users"
            )
        if expected_identity.size != expected_byte_count:
            raise RunRecordSourceVerificationError(
                "records.jsonl byte count does not match the summary source seal"
            )
        if _SourceFileIdentity.from_metadata(path_metadata) != expected_identity:
            raise RunRecordSourceVerificationError("records.jsonl identity changed while opening")
        encoded = _read_descriptor_bytes(descriptor)
        if _SourceFileIdentity.from_metadata(os.fstat(descriptor)) != expected_identity:
            raise RunRecordSourceVerificationError("records.jsonl identity changed during read")
        if _SourceFileIdentity.from_metadata(path.lstat()) != expected_identity:
            raise RunRecordSourceVerificationError("records.jsonl identity changed during read")
        return encoded
    except RunRecordSourceVerificationError:
        raise
    except OSError as error:
        raise RunRecordSourceVerificationError(
            "records.jsonl could not be read without following links"
        ) from error
    finally:
        if descriptor is not None:
            os.close(descriptor)


def _read_descriptor_bytes(descriptor: int) -> bytes:
    chunks = []
    while True:
        chunk = os.read(descriptor, 1024 * 1024)
        if not chunk:
            return b"".join(chunks)
        chunks.append(chunk)


def _parse_jsonl_envelopes(encoded: bytes) -> _ParsedRunRecordSource:
    if not encoded.endswith(b"\n"):
        raise RunRecordSourceVerificationError("records.jsonl must end with a final newline")
    lines_without_newlines = encoded.split(b"\n")[:-1]
    if not lines_without_newlines or any(not line for line in lines_without_newlines):
        raise RunRecordSourceVerificationError("records.jsonl contains an empty JSONL record")
    raw_lines = tuple(line + b"\n" for line in lines_without_newlines)
    record_ids = set()
    envelopes = []
    for expected_sequence_number, raw_line in enumerate(raw_lines, start=1):
        try:
            value = json.loads(
                raw_line.decode("utf-8"),
                object_pairs_hook=_mapping_without_duplicate_keys,
            )
        except (
            UnicodeDecodeError,
            json.JSONDecodeError,
            RunRecordSourceVerificationError,
        ) as error:
            raise RunRecordSourceVerificationError(
                "each records.jsonl line must contain valid JSON"
            ) from error
        _validate_envelope(value, expected_sequence_number)
        record_id = value["record_id"]
        if record_id in record_ids:
            raise RunRecordSourceVerificationError("records.jsonl record ids must be unique")
        record_ids.add(record_id)
        envelopes.append(value)
    return _ParsedRunRecordSource(tuple(envelopes), raw_lines)


def _verify_terminal_summary_commitment(
    source: _ParsedRunRecordSource,
) -> VerifiedRunRecordSource:
    commitment_type = BenchmarkRunSummaryCommitment.__name__
    commitment_indices = tuple(
        index
        for index, envelope in enumerate(source.envelopes)
        if envelope["payload_type"] == commitment_type
    )
    if len(commitment_indices) != 1:
        raise RunRecordSourceVerificationError(
            "records.jsonl must contain exactly one BenchmarkRunSummaryCommitment"
        )
    commitment_index = commitment_indices[0]
    if commitment_index != len(source.envelopes) - 1:
        raise RunRecordSourceVerificationError(
            "BenchmarkRunSummaryCommitment must be the final record"
        )
    commitment_envelope = source.envelopes[commitment_index]
    if commitment_envelope["task_position"] is not None:
        raise RunRecordSourceVerificationError(
            "BenchmarkRunSummaryCommitment task_position must be null"
        )
    commitment = _decode_summary_commitment(commitment_envelope["payload"])
    prefix = b"".join(source.raw_lines[:commitment_index])
    if hashlib.sha256(prefix).hexdigest() != commitment.prefix_sha256:
        raise RunRecordSourceVerificationError(
            "BenchmarkRunSummaryCommitment prefix SHA-256 does not match records"
        )
    if len(prefix) != commitment.prefix_byte_count:
        raise RunRecordSourceVerificationError(
            "BenchmarkRunSummaryCommitment prefix byte count does not match records"
        )
    if commitment_index != commitment.prefix_record_count:
        raise RunRecordSourceVerificationError(
            "BenchmarkRunSummaryCommitment prefix record count does not match records"
        )
    return VerifiedRunRecordSource(summary_commitment=commitment)


def _decode_summary_commitment(value: Any) -> BenchmarkRunSummaryCommitment:
    if not isinstance(value, dict):
        raise RunRecordSourceVerificationError(
            "BenchmarkRunSummaryCommitment payload must be an object"
        )
    required_fields = {
        "commitment_version",
        "prefix_sha256",
        "prefix_byte_count",
        "prefix_record_count",
        "summary_semantic_sha256",
    }
    if set(value) != required_fields:
        raise RunRecordSourceVerificationError(
            "BenchmarkRunSummaryCommitment fields do not match the canonical schema"
        )
    try:
        return BenchmarkRunSummaryCommitment(
            commitment_version=value["commitment_version"],
            prefix_sha256=value["prefix_sha256"],
            prefix_byte_count=value["prefix_byte_count"],
            prefix_record_count=value["prefix_record_count"],
            summary_semantic_sha256=value["summary_semantic_sha256"],
        )
    except (TypeError, ValueError) as error:
        raise RunRecordSourceVerificationError(str(error)) from error


def _mapping_without_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = {}
    for key, value in pairs:
        if key in result:
            raise RunRecordSourceVerificationError(
                "records.jsonl envelope must not contain duplicate keys"
            )
        result[key] = value
    return result


def _validate_envelope(value: Any, expected_sequence_number: int) -> None:
    if not isinstance(value, dict):
        raise RunRecordSourceVerificationError("records.jsonl line must be an envelope object")
    required_fields = {
        "schema_version",
        "record_id",
        "sequence_number",
        "recorded_at_utc",
        "task_position",
        "payload_type",
        "payload",
    }
    if set(value) != required_fields:
        raise RunRecordSourceVerificationError(
            "records.jsonl envelope fields do not match the canonical schema"
        )
    if type(value["schema_version"]) is not int or value["schema_version"] != 1:
        raise RunRecordSourceVerificationError("records.jsonl envelope schema_version must be 1")
    if not isinstance(value["record_id"], str) or not value["record_id"]:
        raise RunRecordSourceVerificationError("records.jsonl record_id must not be empty")
    sequence_number = value["sequence_number"]
    if type(sequence_number) is not int or sequence_number != expected_sequence_number:
        raise RunRecordSourceVerificationError(
            "records.jsonl sequence numbers must be consecutive from one"
        )
    recorded_at = value["recorded_at_utc"]
    if not isinstance(recorded_at, str):
        raise RunRecordSourceVerificationError("records.jsonl recorded_at_utc must be a timestamp")
    try:
        parsed_timestamp = datetime.fromisoformat(recorded_at)
    except ValueError as error:
        raise RunRecordSourceVerificationError(
            "records.jsonl recorded_at_utc must be an ISO timestamp"
        ) from error
    if parsed_timestamp.tzinfo is None:
        raise RunRecordSourceVerificationError(
            "records.jsonl recorded_at_utc must include timezone"
        )
    task_position = value["task_position"]
    if task_position is not None and (
        isinstance(task_position, bool) or not isinstance(task_position, int) or task_position <= 0
    ):
        raise RunRecordSourceVerificationError(
            "records.jsonl task_position must be a positive integer or null"
        )
    payload_type = value["payload_type"]
    if not isinstance(payload_type, str) or not payload_type:
        raise RunRecordSourceVerificationError("records.jsonl payload_type must not be empty")
    if payload_type not in _KNOWN_PAYLOAD_TYPES:
        raise RunRecordSourceVerificationError(
            f"records.jsonl contains unknown payload_type: {payload_type}"
        )
    payload = value["payload"]
    if payload_type == BenchmarkRunDisposition.__name__:
        if not isinstance(payload, str) or payload not in {
            disposition.value for disposition in BenchmarkRunDisposition
        }:
            raise RunRecordSourceVerificationError(
                "BenchmarkRunDisposition payload must be a strict enum string"
            )
        return
    if not isinstance(payload, dict):
        raise RunRecordSourceVerificationError("records.jsonl payload must be an object")
