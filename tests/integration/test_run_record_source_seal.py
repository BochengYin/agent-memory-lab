from __future__ import annotations

import hashlib
import json
import os
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from agent_memory_lab.models.metrics import RunRecordSourceSeal
from agent_memory_lab.models.outcomes import BenchmarkRunDisposition
from agent_memory_lab.models.run_records import (
    BenchmarkRunSummaryCommitment,
    PositionReached,
    RunRecordEnvelope,
)
from agent_memory_lab.run_records.encoding import encode_run_record_envelope
from agent_memory_lab.run_records.source_seal import (
    RunRecordSourceVerificationError,
    build_run_record_source_seal,
    verify_run_record_source,
)


def record(sequence_number: int = 1) -> RunRecordEnvelope:
    return RunRecordEnvelope(
        schema_version=1,
        record_id=f"record-{sequence_number}",
        sequence_number=sequence_number,
        recorded_at_utc=datetime(2026, 7, 15, tzinfo=UTC),
        task_position=sequence_number,
        payload=PositionReached(sequence_number),
    )


def write_source(path: Path, *records: RunRecordEnvelope) -> bytes:
    encoded = b"".join(encode_run_record_envelope(item) for item in records)
    path.write_bytes(encoded)
    path.chmod(0o600)
    return encoded


def committed_records(
    *prefix: RunRecordEnvelope,
    summary_semantic_sha256: str = "d" * 64,
) -> tuple[RunRecordEnvelope, ...]:
    prefix_seal = build_run_record_source_seal(tuple(prefix))
    commitment = RunRecordEnvelope(
        schema_version=1,
        record_id=f"record-{len(prefix) + 1}",
        sequence_number=len(prefix) + 1,
        recorded_at_utc=datetime(2026, 7, 15, tzinfo=UTC),
        task_position=None,
        payload=BenchmarkRunSummaryCommitment(
            commitment_version=1,
            prefix_sha256=prefix_seal.sha256,
            prefix_byte_count=prefix_seal.byte_count,
            prefix_record_count=prefix_seal.record_count,
            summary_semantic_sha256=summary_semantic_sha256,
        ),
    )
    return (*prefix, commitment)


@pytest.mark.parametrize(
    "arguments",
    (
        ("A" * 64, 10, 1),
        ("a" * 64, 0, 1),
        ("a" * 64, 10, 0),
        ("a" * 64, True, 1),
    ),
)
def test_run_record_source_seal_is_strictly_typed(arguments: tuple[object, ...]) -> None:
    with pytest.raises(ValueError):
        RunRecordSourceSeal(*arguments)  # type: ignore[arg-type]


def test_source_seal_uses_the_exact_recorder_encoding(tmp_path: Path) -> None:
    records = committed_records(record(1), record(2))
    encoded = write_source(tmp_path / "records.jsonl", *records)

    seal = build_run_record_source_seal(records)

    assert seal == RunRecordSourceSeal(
        sha256=hashlib.sha256(encoded).hexdigest(),
        byte_count=len(encoded),
        record_count=3,
    )
    verified = verify_run_record_source(tmp_path / "records.jsonl", seal)

    assert verified.summary_commitment == records[-1].payload


def test_source_verification_accepts_the_typed_disposition_enum_wire_value(
    tmp_path: Path,
) -> None:
    disposition = RunRecordEnvelope(
        schema_version=1,
        record_id="record-2",
        sequence_number=2,
        recorded_at_utc=datetime(2026, 7, 15, tzinfo=UTC),
        task_position=None,
        payload=BenchmarkRunDisposition.SCORED,
    )
    source = tmp_path / "records.jsonl"
    records = committed_records(record(1), disposition)
    write_source(source, *records)

    verify_run_record_source(
        source,
        build_run_record_source_seal(records),
    )


@pytest.mark.parametrize("invalid_payload", ("Unknown", {}, 1))
def test_source_verification_rejects_non_enum_disposition_payloads(
    tmp_path: Path,
    invalid_payload: object,
) -> None:
    disposition = RunRecordEnvelope(
        schema_version=1,
        record_id="record-2",
        sequence_number=2,
        recorded_at_utc=datetime(2026, 7, 15, tzinfo=UTC),
        task_position=None,
        payload=BenchmarkRunDisposition.SCORED,
    )
    lines = [
        json.loads(encode_run_record_envelope(item))
        for item in committed_records(record(1), disposition)
    ]
    lines[1]["payload"] = invalid_payload
    encoded = b"".join(
        (json.dumps(line, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")
        for line in lines
    )
    source = tmp_path / "invalid-disposition.jsonl"
    source.write_bytes(encoded)
    source.chmod(0o600)
    seal = RunRecordSourceSeal(hashlib.sha256(encoded).hexdigest(), len(encoded), 3)

    with pytest.raises(RunRecordSourceVerificationError, match="strict enum string"):
        verify_run_record_source(source, seal)


def test_source_verification_rejects_unknown_payload_types(tmp_path: Path) -> None:
    source = tmp_path / "records.jsonl"
    value = json.loads(encode_run_record_envelope(record()))
    value["payload_type"] = "SyntheticTestRecord"
    encoded = (json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")
    source.write_bytes(encoded)
    source.chmod(0o600)
    matching_seal = RunRecordSourceSeal(
        hashlib.sha256(encoded).hexdigest(),
        len(encoded),
        1,
    )

    with pytest.raises(RunRecordSourceVerificationError, match="unknown payload_type"):
        verify_run_record_source(source, matching_seal)


def test_source_verification_requires_one_terminal_summary_commitment(
    tmp_path: Path,
) -> None:
    missing_source = tmp_path / "missing.jsonl"
    missing_encoded = write_source(missing_source, record())
    missing_seal = RunRecordSourceSeal(
        hashlib.sha256(missing_encoded).hexdigest(),
        len(missing_encoded),
        1,
    )

    with pytest.raises(RunRecordSourceVerificationError, match="exactly one"):
        verify_run_record_source(missing_source, missing_seal)

    first_commitment = committed_records(record())[1]
    duplicate_prefix = (record(), first_commitment)
    second_prefix_seal = build_run_record_source_seal(duplicate_prefix)
    second_commitment = replace(
        first_commitment,
        record_id="record-3",
        sequence_number=3,
        payload=replace(
            first_commitment.payload,
            prefix_sha256=second_prefix_seal.sha256,
            prefix_byte_count=second_prefix_seal.byte_count,
            prefix_record_count=second_prefix_seal.record_count,
        ),
    )
    duplicate_source = tmp_path / "duplicate.jsonl"
    duplicate_encoded = write_source(
        duplicate_source,
        *duplicate_prefix,
        second_commitment,
    )
    duplicate_seal = RunRecordSourceSeal(
        hashlib.sha256(duplicate_encoded).hexdigest(),
        len(duplicate_encoded),
        3,
    )

    with pytest.raises(RunRecordSourceVerificationError, match="exactly one"):
        verify_run_record_source(duplicate_source, duplicate_seal)

    nonterminal_records = (
        record(),
        first_commitment,
        replace(record(2), record_id="record-3", sequence_number=3),
    )
    nonterminal_source = tmp_path / "nonterminal.jsonl"
    nonterminal_encoded = write_source(nonterminal_source, *nonterminal_records)
    nonterminal_seal = RunRecordSourceSeal(
        hashlib.sha256(nonterminal_encoded).hexdigest(),
        len(nonterminal_encoded),
        3,
    )

    with pytest.raises(RunRecordSourceVerificationError, match="final record"):
        verify_run_record_source(nonterminal_source, nonterminal_seal)


@pytest.mark.parametrize(
    ("field_name", "wrong_value", "message"),
    (
        ("prefix_sha256", "e" * 64, "prefix SHA-256"),
        ("prefix_byte_count", 1, "prefix byte count"),
        ("prefix_record_count", 2, "prefix record count"),
    ),
)
def test_source_verification_checks_the_exact_precommitment_prefix(
    tmp_path: Path,
    field_name: str,
    wrong_value: object,
    message: str,
) -> None:
    records = committed_records(record())
    commitment = records[-1]
    malformed = replace(
        commitment,
        payload=replace(commitment.payload, **{field_name: wrong_value}),
    )
    source = tmp_path / f"wrong-{field_name}.jsonl"
    encoded = write_source(source, records[0], malformed)
    seal = RunRecordSourceSeal(hashlib.sha256(encoded).hexdigest(), len(encoded), 2)

    with pytest.raises(RunRecordSourceVerificationError, match=message):
        verify_run_record_source(source, seal)


@pytest.mark.parametrize(
    ("mutation", "message"),
    (
        ({"commitment_version": 2}, "commitment_version"),
        ({"commitment_version": True}, "commitment_version"),
        ({"prefix_sha256": "D" * 64}, "prefix_sha256"),
        ({"prefix_byte_count": 1.0}, "prefix_byte_count"),
        ({"prefix_record_count": True}, "prefix_record_count"),
        ({"summary_semantic_sha256": "not-a-digest"}, "summary_semantic_sha256"),
        ({"extra": "field"}, "fields"),
    ),
)
def test_source_verification_strictly_decodes_the_commitment_payload(
    tmp_path: Path,
    mutation: dict[str, object],
    message: str,
) -> None:
    records = committed_records(record())
    lines = [json.loads(encode_run_record_envelope(item)) for item in records]
    lines[-1]["payload"].update(mutation)
    encoded = b"".join(
        (json.dumps(line, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")
        for line in lines
    )
    source = tmp_path / "malformed-commitment.jsonl"
    source.write_bytes(encoded)
    source.chmod(0o600)
    seal = RunRecordSourceSeal(hashlib.sha256(encoded).hexdigest(), len(encoded), 2)

    with pytest.raises(RunRecordSourceVerificationError, match=message):
        verify_run_record_source(source, seal)


def test_source_verification_rejects_missing_commitment_fields_and_task_position(
    tmp_path: Path,
) -> None:
    records = committed_records(record())
    lines = [json.loads(encode_run_record_envelope(item)) for item in records]
    del lines[-1]["payload"]["prefix_sha256"]
    encoded = b"".join(
        (json.dumps(line, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")
        for line in lines
    )
    missing_field_source = tmp_path / "missing-field.jsonl"
    missing_field_source.write_bytes(encoded)
    missing_field_source.chmod(0o600)
    missing_field_seal = RunRecordSourceSeal(
        hashlib.sha256(encoded).hexdigest(),
        len(encoded),
        2,
    )

    with pytest.raises(RunRecordSourceVerificationError, match="fields"):
        verify_run_record_source(missing_field_source, missing_field_seal)

    positioned = replace(records[-1], task_position=1)
    positioned_source = tmp_path / "positioned.jsonl"
    positioned_encoded = write_source(positioned_source, records[0], positioned)
    positioned_seal = RunRecordSourceSeal(
        hashlib.sha256(positioned_encoded).hexdigest(),
        len(positioned_encoded),
        2,
    )

    with pytest.raises(RunRecordSourceVerificationError, match="task_position must be null"):
        verify_run_record_source(positioned_source, positioned_seal)


@pytest.mark.parametrize(
    ("mutator", "message"),
    (
        (lambda payload: payload.removesuffix(b"\n"), "final newline"),
        (lambda payload: payload + b"\n", "empty JSONL record"),
        (lambda payload: b"not-json\n", "valid JSON"),
        (
            lambda payload: json.dumps(
                {
                    **json.loads(payload),
                    "sequence_number": 2,
                },
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
            + b"\n",
            "consecutive from one",
        ),
        (
            lambda payload: json.dumps(
                {**json.loads(payload), "schema_version": 1.0},
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
            + b"\n",
            "schema_version",
        ),
        (
            lambda payload: json.dumps(
                {**json.loads(payload), "sequence_number": 1.0},
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
            + b"\n",
            "consecutive from one",
        ),
    ),
)
def test_source_verification_rejects_noncanonical_jsonl_structure(
    tmp_path: Path,
    mutator,
    message: str,
) -> None:
    source = tmp_path / "records.jsonl"
    original = encode_run_record_envelope(record())
    source.write_bytes(mutator(original))
    source.chmod(0o600)
    matching_bytes = source.read_bytes()
    matching_seal = RunRecordSourceSeal(
        hashlib.sha256(matching_bytes).hexdigest(),
        len(matching_bytes),
        1,
    )

    with pytest.raises(RunRecordSourceVerificationError, match=message):
        verify_run_record_source(source, matching_seal)


def test_source_verification_rejects_tampering_and_wrong_pair(tmp_path: Path) -> None:
    first_source = tmp_path / "first.jsonl"
    second_source = tmp_path / "second.jsonl"
    write_source(first_source, record(1))
    second_record = RunRecordEnvelope(
        schema_version=1,
        record_id="record-x",
        sequence_number=1,
        recorded_at_utc=datetime(2026, 7, 15, tzinfo=UTC),
        task_position=1,
        payload=PositionReached(1),
    )
    write_source(second_source, second_record)
    first_seal = build_run_record_source_seal((record(1),))

    with pytest.raises(RunRecordSourceVerificationError, match="SHA-256"):
        verify_run_record_source(second_source, first_seal)

    first_source.write_bytes(first_source.read_bytes().replace(b"record-1", b"record-x"))
    with pytest.raises(RunRecordSourceVerificationError, match="SHA-256"):
        verify_run_record_source(first_source, first_seal)


def test_source_verification_rejects_record_count_mismatch(tmp_path: Path) -> None:
    source = tmp_path / "records.jsonl"
    encoded = write_source(source, record())
    wrong_count = RunRecordSourceSeal(
        hashlib.sha256(encoded).hexdigest(),
        len(encoded),
        2,
    )

    with pytest.raises(RunRecordSourceVerificationError, match="record count"):
        verify_run_record_source(source, wrong_count)


def test_source_seal_and_verifier_reject_duplicate_record_ids(tmp_path: Path) -> None:
    duplicate = replace(record(2), record_id="record-1")

    with pytest.raises(ValueError, match="ids must be unique"):
        build_run_record_source_seal((record(1), duplicate))

    source = tmp_path / "records.jsonl"
    encoded = write_source(source, record(1), duplicate)
    seal = RunRecordSourceSeal(hashlib.sha256(encoded).hexdigest(), len(encoded), 2)
    with pytest.raises(RunRecordSourceVerificationError, match="ids must be unique"):
        verify_run_record_source(source, seal)


def test_source_verification_rejects_group_readable_files(tmp_path: Path) -> None:
    source = tmp_path / "records.jsonl"
    encoded = write_source(source, record())
    source.chmod(0o640)
    seal = RunRecordSourceSeal(hashlib.sha256(encoded).hexdigest(), len(encoded), 1)

    with pytest.raises(RunRecordSourceVerificationError, match="group or other"):
        verify_run_record_source(source, seal)


def test_source_verification_rejects_symlinks(tmp_path: Path) -> None:
    real_source = tmp_path / "real-records.jsonl"
    write_source(real_source, record())
    link = tmp_path / "records.jsonl"
    link.symlink_to(real_source)

    with pytest.raises(RunRecordSourceVerificationError, match="symbolic link"):
        verify_run_record_source(link, build_run_record_source_seal((record(),)))


def test_source_verification_rejects_path_replacement_during_read(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agent_memory_lab.run_records import source_seal

    path = tmp_path / "records.jsonl"
    encoded = write_source(path, record())
    replacement = tmp_path / "replacement.jsonl"
    replacement.write_bytes(encoded)
    replacement.chmod(0o600)
    original_read = source_seal._read_descriptor_bytes

    def read_then_replace(descriptor: int) -> bytes:
        payload = original_read(descriptor)
        os.replace(replacement, path)
        return payload

    monkeypatch.setattr(source_seal, "_read_descriptor_bytes", read_then_replace)

    with pytest.raises(RunRecordSourceVerificationError, match="identity changed"):
        verify_run_record_source(path, build_run_record_source_seal((record(),)))
