from __future__ import annotations

import hashlib
import json
import os
import threading
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

import pytest

from agent_memory_lab.authentication.models import (
    CredentialSecretGeneration,
    CredentialSecretRegistrationEvidence,
)
from agent_memory_lab.models.audit import MemoryAuditStatus, MemoryAuditVerdict
from agent_memory_lab.models.benchmark import CodeStatePolicy, CodingTask, RepositoryScenario
from agent_memory_lab.models.evaluation import EvaluationInvocationPlan
from agent_memory_lab.models.metrics import BenchmarkRunIdentity, RunRecordSourceSeal
from agent_memory_lab.models.outcomes import (
    BenchmarkRunDisposition,
    BenchmarkRunIncident,
    CodingTaskResult,
    Completed,
    CompletedBenchmarkRun,
    IncidentActor,
    IncidentKind,
    RunAbort,
    RunPartialState,
    RunPhase,
)
from agent_memory_lab.models.run_records import (
    BenchmarkRunPauseEvidence,
    BenchmarkRunPauseRequest,
    BenchmarkRunPauseSeam,
    BenchmarkRunSummaryCommitment,
    EmergencyEnvironmentCleanupEvidence,
    PositionReached,
    PositionSealed,
    RunRecordEnvelope,
)
from agent_memory_lab.run_records.encoding import encode_run_record_envelope
from agent_memory_lab.run_records.resume import (
    RawRunRecordPrefixError,
    archive_rooted_run_tree,
    read_rooted_bounded_run_record_bytes,
    reopen_raw_run_record_prefix,
    seal_raw_run_record_prefix,
    seal_rooted_raw_run_record_prefix,
    verify_raw_run_record_prefix,
)
from agent_memory_lab.run_records.source_seal import (
    build_run_record_source_seal,
    verify_run_record_source,
)
from agent_memory_lab.run_records.summary import produce_benchmark_run_summary
from tests.integration.test_run_recorder import (
    attempt_record,
    record_abort_incident,
    record_close_evidence,
    record_successful_lifecycle_evidence,
    recorder_with_resolved_policies,
)
from tests.unit.test_authoritative_gateway_evidence import (
    _agent_phase_evidence,
    _evidence,
    _rotation_registration,
)


def _raw_completed_records(tmp_path: Path):
    recorder = recorder_with_resolved_policies(tmp_path / "live-records")
    position = recorder.open_position(1)
    record_successful_lifecycle_evidence(position, 1)
    position.record_raw_outcome(CodingTaskResult(1, 1, Completed()))
    position.seal()
    recorder.record_benchmark_run_outcome(CompletedBenchmarkRun())
    return recorder.envelopes


def _write_records(path: Path, records) -> bytes:
    encoded = b"".join(encode_run_record_envelope(record) for record in records)
    path.write_bytes(encoded)
    path.chmod(0o600)
    return encoded


def _identity() -> BenchmarkRunIdentity:
    return BenchmarkRunIdentity(
        run_id="run-1",
        plan_id="plan-1",
        suite_id="long-v1",
        suite_version="1.0.0",
        suite_content_sha256="a" * 64,
        scenario_id="scenario-1",
        scenario_content_sha256="b" * 64,
        coding_agent_id="codex",
        variant_id="variant-1",
        mechanism_id="mechanism-1",
        block_id="block-1",
        repetition=1,
        planned_ordinal=1,
        scenario_task_count=1,
    )


def _scenario(tmp_path: Path) -> RepositoryScenario:
    return RepositoryScenario(
        schema_version=1,
        scenario_id="scenario-1",
        version="1.0.0",
        source_revision="revision-1",
        bundle_root=tmp_path / "scenario",
        repository_source_path=PurePosixPath("public/repository"),
        code_state_policy=CodeStatePolicy.CONTINUE,
        coding_tasks=(
            CodingTask(
                coding_task_id="task-1",
                position=1,
                specification_path=PurePosixPath("task-1.md"),
                specification="Complete task one.",
            ),
        ),
        authoritative_guards=(),
        evaluation_invocation_plan=EvaluationInvocationPlan.sequential(()),
    )


def _clean_audit() -> MemoryAuditVerdict:
    return MemoryAuditVerdict(
        benchmark_run_id="run-1",
        status=MemoryAuditStatus.CLEAN,
        actor=None,
        disposition=BenchmarkRunDisposition.SCORED,
        earliest_affected_task_position=None,
        reason=None,
    )


def _record_invalid_audit() -> MemoryAuditVerdict:
    return MemoryAuditVerdict(
        benchmark_run_id="run-1",
        status=MemoryAuditStatus.RECORD_INVALID,
        actor=IncidentActor.INFRASTRUCTURE,
        disposition=BenchmarkRunDisposition.INFRASTRUCTURE_INVALID,
        earliest_affected_task_position=None,
        reason="run stopped before a scored outcome",
    )


def test_raw_prefix_verification_decodes_canonical_records_without_terminal_summary(
    tmp_path: Path,
) -> None:
    records = _raw_completed_records(tmp_path)
    source = tmp_path / "records.jsonl"
    encoded = _write_records(source, records)
    expected = build_run_record_source_seal(records)

    verified = verify_raw_run_record_prefix(source, expected)

    assert verified.envelopes == records
    assert verified.source_seal == expected
    assert verified.encoded_records == encoded
    assert not any(
        isinstance(record.payload, BenchmarkRunSummaryCommitment) for record in verified.envelopes
    )


def test_rooted_raw_prefix_verification_uses_artifact_relative_path(tmp_path: Path) -> None:
    from agent_memory_lab.run_records import resume

    records = _raw_completed_records(tmp_path)
    artifact_root = tmp_path / "artifacts"
    records_root = artifact_root / "runs" / "run-1" / "records"
    records_root.mkdir(parents=True)
    source = records_root / "records.jsonl"
    _write_records(source, records)
    expected = build_run_record_source_seal(records)

    verified = resume.verify_rooted_raw_run_record_prefix(
        artifact_root,
        Path("runs/run-1/records/records.jsonl"),
        expected,
    )

    assert verified.source_seal == expected
    assert verified.envelopes == records


def test_raw_prefix_sealing_safely_derives_the_first_durable_commitment(
    tmp_path: Path,
) -> None:
    records = _raw_completed_records(tmp_path)
    source = tmp_path / "records.jsonl"
    encoded = _write_records(source, records)

    sealed = seal_raw_run_record_prefix(source)

    assert sealed.source_seal == build_run_record_source_seal(records)
    assert sealed.envelopes == records
    assert sealed.encoded_records == encoded


def test_rooted_raw_prefix_sealing_derives_commitment_below_pinned_artifact_root(
    tmp_path: Path,
) -> None:
    records = _raw_completed_records(tmp_path)
    artifact_root = tmp_path / "artifacts"
    records_root = artifact_root / "runs" / "run-1" / "records"
    records_root.mkdir(parents=True)
    source = records_root / "records.jsonl"
    encoded = _write_records(source, records)

    sealed = seal_rooted_raw_run_record_prefix(
        artifact_root,
        Path("runs/run-1/records/records.jsonl"),
    )

    assert sealed.source_seal == build_run_record_source_seal(records)
    assert sealed.envelopes == records
    assert sealed.encoded_records == encoded


def test_rooted_raw_prefix_sealing_rejects_a_symlinked_records_ancestor(
    tmp_path: Path,
) -> None:
    records = _raw_completed_records(tmp_path)
    artifact_root = tmp_path / "artifacts"
    run_root = artifact_root / "runs" / "run-1"
    run_root.mkdir(parents=True)
    external_records = tmp_path / "external-records"
    external_records.mkdir()
    _write_records(external_records / "records.jsonl", records)
    (run_root / "records").symlink_to(external_records, target_is_directory=True)

    with pytest.raises(RawRunRecordPrefixError, match="ancestor"):
        seal_rooted_raw_run_record_prefix(
            artifact_root,
            Path("runs/run-1/records/records.jsonl"),
        )


def test_rooted_bounded_record_bytes_are_read_through_the_pinned_chain(
    tmp_path: Path,
) -> None:
    records = _raw_completed_records(tmp_path)
    artifact_root = tmp_path / "artifacts"
    records_root = artifact_root / "runs" / "run-1" / "records"
    records_root.mkdir(parents=True)
    encoded = _write_records(records_root / "records.jsonl", records)

    observed = read_rooted_bounded_run_record_bytes(
        artifact_root,
        Path("runs/run-1/records/records.jsonl"),
        max_byte_count=len(encoded),
    )

    assert observed == encoded


def test_rooted_bounded_record_bytes_report_a_missing_final_file(tmp_path: Path) -> None:
    artifact_root = tmp_path / "artifacts"
    (artifact_root / "runs" / "run-1" / "records").mkdir(parents=True)

    observed = read_rooted_bounded_run_record_bytes(
        artifact_root,
        Path("runs/run-1/records/records.jsonl"),
        max_byte_count=1,
    )

    assert observed is None


def test_rooted_run_archive_rejects_a_symlinked_namespace(tmp_path: Path) -> None:
    artifact_root = tmp_path / "artifacts"
    source = artifact_root / "runs" / "run-1"
    source.mkdir(parents=True)
    external = tmp_path / "external-archive"
    external.mkdir()
    (artifact_root / "paused-runs").symlink_to(external, target_is_directory=True)

    with pytest.raises(RawRunRecordPrefixError, match="archive ancestor"):
        archive_rooted_run_tree(
            artifact_root,
            run_id="run-1",
            archive_namespace="paused-runs",
        )

    assert source.is_dir()
    assert list(external.iterdir()) == []


def test_rooted_run_archive_never_replaces_an_existing_epoch(tmp_path: Path) -> None:
    artifact_root = tmp_path / "artifacts"
    source = artifact_root / "runs" / "run-1"
    source.mkdir(parents=True)
    occupied = artifact_root / "paused-runs" / "run-1" / "epoch-1"
    occupied.mkdir(parents=True)
    sentinel = occupied / "sentinel"
    sentinel.write_text("preserve", encoding="utf-8")

    relative = archive_rooted_run_tree(
        artifact_root,
        run_id="run-1",
        archive_namespace="paused-runs",
    )

    assert relative == PurePosixPath("paused-runs/run-1/epoch-2")
    assert sentinel.read_text(encoding="utf-8") == "preserve"
    assert not source.exists()
    assert artifact_root.joinpath(*relative.parts).is_dir()


def test_rooted_run_archive_retries_an_epoch_creation_race_without_replace(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agent_memory_lab.run_records import resume

    artifact_root = tmp_path / "artifacts"
    source = artifact_root / "runs" / "run-1"
    source.mkdir(parents=True)
    original = resume._rename_directory_noreplace
    raced = False

    def race_once(
        source_descriptor: int,
        source_name: str,
        destination_descriptor: int,
        destination_name: str,
    ) -> None:
        nonlocal raced
        if not raced:
            raced = True
            os.mkdir(destination_name, mode=0o700, dir_fd=destination_descriptor)
        original(
            source_descriptor,
            source_name,
            destination_descriptor,
            destination_name,
        )

    monkeypatch.setattr(resume, "_rename_directory_noreplace", race_once)

    relative = archive_rooted_run_tree(
        artifact_root,
        run_id="run-1",
        archive_namespace="blocked-runs",
    )

    assert raced
    assert relative == PurePosixPath("blocked-runs/run-1/epoch-2")
    assert (artifact_root / "blocked-runs" / "run-1" / "epoch-1").is_dir()
    assert artifact_root.joinpath(*relative.parts).is_dir()


def test_rooted_run_archive_fsyncs_new_ancestor_entries_before_source_move(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agent_memory_lab.run_records import resume

    artifact_root = tmp_path / "artifacts"
    source = artifact_root / "runs" / "run-1"
    source.mkdir(parents=True)
    events: list[tuple[str, int | str]] = []
    original_mkdir = resume.os.mkdir
    original_fsync = resume.os.fsync
    original_rename = resume._rename_directory_noreplace

    def observe_mkdir(path, mode=0o777, *, dir_fd=None) -> None:
        original_mkdir(path, mode=mode, dir_fd=dir_fd)
        if path in {"paused-runs", "run-1"}:
            assert dir_fd is not None
            events.append(("mkdir", dir_fd))

    def observe_fsync(descriptor: int) -> None:
        events.append(("fsync", descriptor))
        original_fsync(descriptor)

    def observe_rename(
        source_descriptor: int,
        source_name: str,
        destination_descriptor: int,
        destination_name: str,
    ) -> None:
        events.append(("rename", destination_name))
        original_rename(
            source_descriptor,
            source_name,
            destination_descriptor,
            destination_name,
        )

    monkeypatch.setattr(resume.os, "mkdir", observe_mkdir)
    monkeypatch.setattr(resume.os, "fsync", observe_fsync)
    monkeypatch.setattr(resume, "_rename_directory_noreplace", observe_rename)

    archive_rooted_run_tree(
        artifact_root,
        run_id="run-1",
        archive_namespace="paused-runs",
    )

    rename_index = next(index for index, event in enumerate(events) if event[0] == "rename")
    created_parent_descriptors = {
        descriptor for event, descriptor in events[:rename_index] if event == "mkdir"
    }
    fsynced_before_move = {
        descriptor for event, descriptor in events[:rename_index] if event == "fsync"
    }
    assert created_parent_descriptors
    assert created_parent_descriptors <= fsynced_before_move


def test_rooted_run_archive_fsyncs_preexisting_ancestor_links_before_source_move(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agent_memory_lab.run_records import resume

    artifact_root = tmp_path / "artifacts"
    (artifact_root / "runs" / "run-1").mkdir(parents=True)
    (artifact_root / "paused-runs" / "run-1").mkdir(parents=True)
    events: list[str] = []
    original_fsync = resume.os.fsync
    original_rename = resume._rename_directory_noreplace

    def observe_fsync(descriptor: int) -> None:
        events.append("fsync")
        original_fsync(descriptor)

    def observe_rename(
        source_descriptor: int,
        source_name: str,
        destination_descriptor: int,
        destination_name: str,
    ) -> None:
        events.append("rename")
        original_rename(
            source_descriptor,
            source_name,
            destination_descriptor,
            destination_name,
        )

    monkeypatch.setattr(resume.os, "fsync", observe_fsync)
    monkeypatch.setattr(resume, "_rename_directory_noreplace", observe_rename)

    archive_rooted_run_tree(
        artifact_root,
        run_id="run-1",
        archive_namespace="paused-runs",
    )

    rename_index = events.index("rename")
    assert events[:rename_index].count("fsync") >= 4


def test_archive_child_open_closes_its_descriptor_when_parent_fsync_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agent_memory_lab.run_records import resume

    artifact_root = tmp_path / "artifacts"
    (artifact_root / "runs").mkdir(parents=True)
    flags = (
        os.O_RDONLY
        | getattr(os, "O_DIRECTORY")
        | getattr(os, "O_NOFOLLOW")
        | getattr(os, "O_CLOEXEC", 0)
    )
    parent_descriptor = os.open(artifact_root, flags)
    child_descriptors: list[int] = []
    original_open = resume.os.open

    def observe_open(path, flags, mode=0o777, *, dir_fd=None):
        descriptor = original_open(path, flags, mode, dir_fd=dir_fd)
        if path == "runs":
            child_descriptors.append(descriptor)
        return descriptor

    monkeypatch.setattr(resume.os, "open", observe_open)
    monkeypatch.setattr(
        resume.os,
        "fsync",
        lambda descriptor: (_ for _ in ()).throw(OSError("synthetic fsync failure")),
    )
    try:
        with pytest.raises(OSError, match="synthetic fsync failure"):
            resume._open_archive_child_directory(
                parent_descriptor,
                "runs",
                flags=flags,
                create=False,
            )
        assert child_descriptors
        with pytest.raises(OSError):
            os.fstat(child_descriptors[0])
    finally:
        os.close(parent_descriptor)


def test_raw_prefix_sealing_rejects_an_explicit_oversized_source_before_loading(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agent_memory_lab.run_records import resume

    source = tmp_path / "records.jsonl"
    source.write_bytes(b"x" * 17)
    source.chmod(0o600)

    def fail_if_loaded(*args, **kwargs) -> bytes:
        del args, kwargs
        raise AssertionError("oversized records source was loaded")

    monkeypatch.setattr(resume, "_read_descriptor_bytes", fail_if_loaded)

    with pytest.raises(RawRunRecordPrefixError, match="byte limit"):
        seal_raw_run_record_prefix(source, max_byte_count=16)


def test_raw_prefix_sealing_strictly_decodes_neutral_pause_evidence(
    tmp_path: Path,
) -> None:
    recorder = recorder_with_resolved_policies(tmp_path / "live-records")
    request = BenchmarkRunPauseRequest(
        benchmark_run_id="run-1",
        seam=BenchmarkRunPauseSeam.BEFORE_CODING_TASK,
        target_task_position=1,
        completed_task_positions=(),
    )
    evidence = BenchmarkRunPauseEvidence(
        request=request,
        candidate_evidence=None,
        memory_cleanup_phase_evidence_id=None,
        environment_close_phase_evidence_id=None,
        memory_cleanup_complete=True,
        environment_closed=True,
        credential_state_destroyed=True,
        evidence_integrity=True,
        isolation_proven=True,
    )
    recorder.record_pause_before_coding_task_request(request)
    recorder.record_pause_before_coding_task_evidence(evidence)
    records = recorder.envelopes
    source = tmp_path / "records.jsonl"
    _write_records(source, records)

    sealed = seal_raw_run_record_prefix(source)

    assert sealed.envelopes == records
    assert [type(record.payload) for record in sealed.envelopes[-2:]] == [
        BenchmarkRunPauseRequest,
        BenchmarkRunPauseEvidence,
    ]
    with pytest.raises(RawRunRecordPrefixError, match="terminal run source"):
        reopen_raw_run_record_prefix(source, sealed.source_seal)


def test_raw_prefix_sealing_decodes_unproven_agent_close_pause_without_live_evidence(
    tmp_path: Path,
) -> None:
    request = BenchmarkRunPauseRequest(
        benchmark_run_id="run-1",
        seam=BenchmarkRunPauseSeam.AGENT_PHASE_CLOSE,
        target_task_position=1,
        completed_task_positions=(),
        attempt_number=1,
        agent_phase_evidence=None,
    )
    evidence = BenchmarkRunPauseEvidence(
        request=request,
        candidate_evidence=None,
        memory_cleanup_phase_evidence_id="cleanup-phase-1",
        environment_close_phase_evidence_id="close-phase-1",
        memory_cleanup_complete=True,
        environment_closed=True,
        credential_state_destroyed=True,
        evidence_integrity=False,
        isolation_proven=False,
    )
    recorded_at = datetime(2026, 7, 30, tzinfo=UTC)
    records = (
        RunRecordEnvelope(
            schema_version=1,
            record_id="pause-request",
            sequence_number=1,
            recorded_at_utc=recorded_at,
            task_position=1,
            payload=request,
        ),
        RunRecordEnvelope(
            schema_version=1,
            record_id="pause-evidence",
            sequence_number=2,
            recorded_at_utc=recorded_at,
            task_position=1,
            payload=evidence,
        ),
    )
    source = tmp_path / "records.jsonl"
    _write_records(source, records)

    sealed = seal_raw_run_record_prefix(source)

    assert sealed.envelopes == records
    with pytest.raises(RawRunRecordPrefixError, match="terminal run source"):
        reopen_raw_run_record_prefix(source, sealed.source_seal)


def test_raw_prefix_sealing_rejects_symlink_without_reading_target(tmp_path: Path) -> None:
    records = _raw_completed_records(tmp_path)
    target = tmp_path / "target.jsonl"
    _write_records(target, records)
    source = tmp_path / "records.jsonl"
    source.symlink_to(target)

    with pytest.raises(RawRunRecordPrefixError, match="symbolic link"):
        seal_raw_run_record_prefix(source)


def test_raw_prefix_sealing_rejects_hard_link_aliases(tmp_path: Path) -> None:
    records = _raw_completed_records(tmp_path)
    source = tmp_path / "records.jsonl"
    _write_records(source, records)
    alias = tmp_path / "records-alias.jsonl"
    alias.hardlink_to(source)

    with pytest.raises(RawRunRecordPrefixError, match="hard-link"):
        seal_raw_run_record_prefix(source)


def test_raw_prefix_sealing_requires_exact_private_0600_mode(tmp_path: Path) -> None:
    records = _raw_completed_records(tmp_path)
    source = tmp_path / "records.jsonl"
    _write_records(source, records)
    source.chmod(0o400)

    with pytest.raises(RawRunRecordPrefixError, match="0600"):
        seal_raw_run_record_prefix(source)


def test_raw_prefix_sealing_rejects_path_replacement_during_read(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agent_memory_lab.run_records import resume

    records = _raw_completed_records(tmp_path)
    source = tmp_path / "records.jsonl"
    encoded = _write_records(source, records)
    replacement = tmp_path / "replacement.jsonl"
    replacement.write_bytes(encoded)
    replacement.chmod(0o600)
    original_read = resume._read_descriptor_bytes

    def read_then_replace(descriptor: int) -> bytes:
        payload = original_read(descriptor)
        os.replace(replacement, source)
        return payload

    monkeypatch.setattr(resume, "_read_descriptor_bytes", read_then_replace)

    with pytest.raises(RawRunRecordPrefixError, match="identity changed"):
        seal_raw_run_record_prefix(source)


@pytest.mark.parametrize("field", ("sha256", "byte_count", "record_count"))
def test_raw_prefix_verification_rejects_every_source_commitment_drift(
    tmp_path: Path,
    field: str,
) -> None:
    records = _raw_completed_records(tmp_path)
    source = tmp_path / "records.jsonl"
    _write_records(source, records)
    expected = build_run_record_source_seal(records)
    values = {
        "sha256": expected.sha256,
        "byte_count": expected.byte_count,
        "record_count": expected.record_count,
    }
    values[field] = "f" * 64 if field == "sha256" else int(values[field]) + 1

    with pytest.raises(RawRunRecordPrefixError, match=field.replace("_", " ")):
        verify_raw_run_record_prefix(source, RunRecordSourceSeal(**values))


def test_raw_prefix_verification_rejects_unknown_nested_fields_even_with_matching_seal(
    tmp_path: Path,
) -> None:
    records = _raw_completed_records(tmp_path)
    lines = [json.loads(encode_run_record_envelope(record)) for record in records]
    lines[0]["payload"]["unknown_future_field"] = "must-not-be-inferred"
    encoded = b"".join(
        (json.dumps(line, sort_keys=True, separators=(",", ":")) + "\n").encode() for line in lines
    )
    source = tmp_path / "records.jsonl"
    source.write_bytes(encoded)
    source.chmod(0o600)
    expected = RunRecordSourceSeal(
        sha256=hashlib.sha256(encoded).hexdigest(),
        byte_count=len(encoded),
        record_count=len(lines),
    )

    with pytest.raises(RawRunRecordPrefixError, match="canonical schema"):
        verify_raw_run_record_prefix(source, expected)


def test_raw_prefix_verification_rejects_symlinks_without_reading_the_target(
    tmp_path: Path,
) -> None:
    records = _raw_completed_records(tmp_path)
    target = tmp_path / "target.jsonl"
    _write_records(target, records)
    source = tmp_path / "records.jsonl"
    source.symlink_to(target)

    with pytest.raises(RawRunRecordPrefixError, match="symbolic link"):
        verify_raw_run_record_prefix(source, build_run_record_source_seal(records))


def test_raw_prefix_verification_rejects_path_replacement_during_read(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agent_memory_lab.run_records import resume

    records = _raw_completed_records(tmp_path)
    source = tmp_path / "records.jsonl"
    encoded = _write_records(source, records)
    replacement = tmp_path / "replacement.jsonl"
    replacement.write_bytes(encoded)
    replacement.chmod(0o600)
    original_read = resume._read_descriptor_bytes

    def read_then_replace(descriptor: int) -> bytes:
        payload = original_read(descriptor)
        os.replace(replacement, source)
        return payload

    monkeypatch.setattr(resume, "_read_descriptor_bytes", read_then_replace)

    with pytest.raises(RawRunRecordPrefixError, match="identity changed"):
        verify_raw_run_record_prefix(source, build_run_record_source_seal(records))


def test_verified_prefix_decodes_only_sanitized_registration_receipt_fields(
    tmp_path: Path,
) -> None:
    phase = _agent_phase_evidence(
        authoritative_gateway_close=_evidence(),
        credential_rotation_registration=_rotation_registration(),
    )
    base_attempt = attempt_record()
    attempt = replace(
        base_attempt,
        attempt_id="attempt-1",
        phase_evidence=phase,
        agent_result=replace(base_attempt.agent_result, attempt_id="attempt-1"),
    )
    record = RunRecordEnvelope(
        schema_version=1,
        record_id="attempt-record",
        sequence_number=1,
        recorded_at_utc=datetime(2026, 7, 30, tzinfo=UTC),
        task_position=1,
        payload=attempt,
    )
    source = tmp_path / "records.jsonl"
    _write_records(source, (record,))

    verified = verify_raw_run_record_prefix(
        source,
        build_run_record_source_seal((record,)),
    )

    decoded_attempt = verified.envelopes[0].payload
    rotation = decoded_attempt.phase_evidence.credential_rotation_registration
    assert rotation is not None
    persisted_receipt = rotation.secret_registration
    assert type(persisted_receipt) is CredentialSecretRegistrationEvidence
    assert persisted_receipt.generation is CredentialSecretGeneration.OAUTH_ROTATION
    assert persisted_receipt.secret_registration_completed is True
    assert persisted_receipt.raw_owner_destroyed is True
    assert "_authority" not in repr(persisted_receipt)


def test_reopened_raw_prefix_appends_only_finalization_records_and_produces_summary(
    tmp_path: Path,
) -> None:
    records = _raw_completed_records(tmp_path)
    source = tmp_path / "records.jsonl"
    original = _write_records(source, records)
    expected = build_run_record_source_seal(records)

    with reopen_raw_run_record_prefix(
        source,
        expected,
        clock=lambda: datetime(2026, 7, 30, tzinfo=UTC),
        record_id_factory=iter(("disposition", "audit", "commitment")).__next__,
    ) as finalizer:
        finalizer.record_disposition(BenchmarkRunDisposition.SCORED)
        finalizer.record_memory_audit(_clean_audit())
        summary = produce_benchmark_run_summary(
            identity=_identity(),
            recorder=finalizer,
            scenario=_scenario(tmp_path),
        )

    persisted = source.read_bytes()
    assert persisted.startswith(original)
    assert [type(record.payload) for record in finalizer.envelopes[-3:]] == [
        BenchmarkRunDisposition,
        MemoryAuditVerdict,
        BenchmarkRunSummaryCommitment,
    ]
    verified = verify_run_record_source(source, summary.record_source_seal)
    assert verified.summary_commitment == finalizer.envelopes[-1].payload


def test_reopened_raw_prefix_enforces_finalization_order(tmp_path: Path) -> None:
    records = _raw_completed_records(tmp_path)
    source = tmp_path / "records.jsonl"
    _write_records(source, records)

    with reopen_raw_run_record_prefix(
        source,
        build_run_record_source_seal(records),
    ) as finalizer:
        with pytest.raises(RawRunRecordPrefixError, match="disposition"):
            finalizer.record_memory_audit(_clean_audit())
        finalizer.record_disposition(BenchmarkRunDisposition.SCORED)
        with pytest.raises(RawRunRecordPrefixError, match="MemoryAudit"):
            finalizer.record_summary_commitment(
                BenchmarkRunSummaryCommitment(
                    commitment_version=1,
                    prefix_sha256="a" * 64,
                    prefix_byte_count=1,
                    prefix_record_count=1,
                    summary_semantic_sha256="b" * 64,
                )
            )


def test_reopen_preserves_run_abort_disposition_and_appends_only_audit_and_commitment(
    tmp_path: Path,
) -> None:
    recorder = recorder_with_resolved_policies(tmp_path / "live-records")
    recorder.record_unreached_abort(
        incident=BenchmarkRunIncident(
            incident_id="workspace-prepare-abort",
            kind=IncidentKind.INFRASTRUCTURE,
            reason="workspace preparation stopped",
            actor=IncidentActor.INFRASTRUCTURE,
            earliest_affected_task_position=1,
            evidence_integrity=False,
        ),
        abort=RunAbort(
            phase=RunPhase.WORKSPACE_PREPARE,
            target_task_position=1,
            reached_task_position=None,
            partial_state=RunPartialState.NOT_STARTED,
            evidence_integrity=False,
        ),
    )
    recorder.record_disposition(BenchmarkRunDisposition.INFRASTRUCTURE_INVALID)
    records = recorder.envelopes
    source = tmp_path / "records.jsonl"
    original = _write_records(source, records)

    with reopen_raw_run_record_prefix(
        source,
        build_run_record_source_seal(records),
        clock=lambda: datetime(2026, 7, 30, tzinfo=UTC),
        record_id_factory=iter(("audit", "commitment")).__next__,
    ) as finalizer:
        with pytest.raises(RawRunRecordPrefixError, match="already recorded"):
            finalizer.record_disposition(BenchmarkRunDisposition.INFRASTRUCTURE_INVALID)
        finalizer.record_memory_audit(_record_invalid_audit())
        summary = produce_benchmark_run_summary(
            identity=_identity(),
            recorder=finalizer,
            scenario=_scenario(tmp_path),
        )

    assert source.read_bytes().startswith(original)
    assert [type(record.payload) for record in finalizer.envelopes[-3:]] == [
        BenchmarkRunDisposition,
        MemoryAuditVerdict,
        BenchmarkRunSummaryCommitment,
    ]
    assert summary.disposition is BenchmarkRunDisposition.INFRASTRUCTURE_INVALID
    assert summary.run_abort is not None


def test_reopen_accepts_sealed_reached_run_abort_with_existing_disposition(
    tmp_path: Path,
) -> None:
    recorder = recorder_with_resolved_policies(tmp_path / "live-records")
    position = recorder.open_position(1)
    record_abort_incident(position, 1)
    record_close_evidence(position, 1)
    position.record_run_abort(
        RunAbort(
            phase=RunPhase.AGENT,
            target_task_position=1,
            reached_task_position=1,
            partial_state=RunPartialState.AGENT_PARTIAL,
            evidence_integrity=False,
        )
    )
    position.seal()
    recorder.record_disposition(BenchmarkRunDisposition.INFRASTRUCTURE_INVALID)
    recorder.record_emergency_environment_cleanup(
        EmergencyEnvironmentCleanupEvidence(
            evidence_id="run-1:emergency-environment-cleanup",
            resolved_timeout_seconds=60,
            started_monotonic=10.0,
            deadline_monotonic=70.0,
            ended_monotonic=11.0,
            registered_cleanup_ids=(),
            attempts=(),
            clock_integrity=True,
            resource_cleanup_safe=True,
            batch_continuation_safe=False,
        )
    )
    records = recorder.envelopes
    source = tmp_path / "records.jsonl"
    _write_records(source, records)

    with reopen_raw_run_record_prefix(
        source,
        build_run_record_source_seal(records),
    ) as finalizer:
        finalizer.record_memory_audit(_record_invalid_audit())
        summary = produce_benchmark_run_summary(
            identity=_identity(),
            recorder=finalizer,
            scenario=_scenario(tmp_path),
        )

    assert summary.run_abort is not None
    assert summary.run_abort.reached_task_position == 1


def test_reopen_rejects_reached_run_abort_without_its_excluded_incident(
    tmp_path: Path,
) -> None:
    recorder = recorder_with_resolved_policies(tmp_path / "live-records")
    position = recorder.open_position(1)
    record_abort_incident(position, 1)
    record_close_evidence(position, 1)
    position.record_run_abort(
        RunAbort(
            phase=RunPhase.AGENT,
            target_task_position=1,
            reached_task_position=1,
            partial_state=RunPartialState.AGENT_PARTIAL,
            evidence_integrity=False,
        )
    )
    position.seal()
    without_incident = tuple(
        replace(record, sequence_number=sequence_number)
        for sequence_number, record in enumerate(
            (
                record
                for record in recorder.envelopes
                if type(record.payload) is not BenchmarkRunIncident
            ),
            start=1,
        )
    )
    source = tmp_path / "records.jsonl"
    _write_records(source, without_incident)

    with pytest.raises(RawRunRecordPrefixError, match="excluded incident"):
        reopen_raw_run_record_prefix(
            source,
            build_run_record_source_seal(without_incident),
        )


def test_reopen_rejects_unsealed_or_already_finalized_prefixes(tmp_path: Path) -> None:
    records = _raw_completed_records(tmp_path)

    unsealed = records[:-1]
    unsealed_path = tmp_path / "unsealed.jsonl"
    _write_records(unsealed_path, unsealed)
    with pytest.raises(RawRunRecordPrefixError, match="terminal"):
        reopen_raw_run_record_prefix(
            unsealed_path,
            build_run_record_source_seal(unsealed),
        )

    finalized = (
        *records,
        type(records[0])(
            schema_version=1,
            record_id="disposition",
            sequence_number=len(records) + 1,
            recorded_at_utc=datetime(2026, 7, 30, tzinfo=UTC),
            task_position=None,
            payload=BenchmarkRunDisposition.SCORED,
        ),
    )
    finalized_path = tmp_path / "finalized.jsonl"
    _write_records(finalized_path, finalized)
    with pytest.raises(RawRunRecordPrefixError, match="raw prefix"):
        reopen_raw_run_record_prefix(
            finalized_path,
            build_run_record_source_seal(finalized),
        )


def test_reopen_rejects_next_position_reached_before_prior_position_sealed(
    tmp_path: Path,
) -> None:
    reordered = list(_raw_completed_records(tmp_path))
    first_seal_index = next(
        index
        for index, record in enumerate(reordered)
        if type(record.payload) is PositionSealed and record.payload.task_position == 1
    )
    terminal_index = next(
        index
        for index, record in enumerate(reordered)
        if type(record.payload) is CompletedBenchmarkRun
    )
    recorded_at = datetime(2026, 7, 30, tzinfo=UTC)
    reordered.insert(
        first_seal_index,
        RunRecordEnvelope(
            schema_version=1,
            record_id="position-2-reached",
            sequence_number=1,
            recorded_at_utc=recorded_at,
            task_position=2,
            payload=PositionReached(2),
        ),
    )
    terminal_index += 1
    reordered[terminal_index:terminal_index] = (
        RunRecordEnvelope(
            schema_version=1,
            record_id="position-2-result",
            sequence_number=1,
            recorded_at_utc=recorded_at,
            task_position=2,
            payload=CodingTaskResult(2, 1, Completed()),
        ),
        RunRecordEnvelope(
            schema_version=1,
            record_id="position-2-sealed",
            sequence_number=1,
            recorded_at_utc=recorded_at,
            task_position=2,
            payload=PositionSealed(2),
        ),
    )
    malformed = tuple(
        replace(record, sequence_number=sequence_number)
        for sequence_number, record in enumerate(reordered, start=1)
    )
    source = tmp_path / "records.jsonl"
    _write_records(source, malformed)

    with pytest.raises(RawRunRecordPrefixError, match="prior PositionSealed"):
        reopen_raw_run_record_prefix(
            source,
            build_run_record_source_seal(malformed),
        )


def test_reopened_prefix_rejects_path_replacement_before_append(tmp_path: Path) -> None:
    records = _raw_completed_records(tmp_path)
    source = tmp_path / "records.jsonl"
    original_bytes = _write_records(source, records)
    finalizer = reopen_raw_run_record_prefix(
        source,
        build_run_record_source_seal(records),
    )
    opened_file = tmp_path / "opened-records.jsonl"
    source.rename(opened_file)
    source.write_bytes(b"")
    source.chmod(0o600)

    try:
        with pytest.raises(RawRunRecordPrefixError, match="identity changed"):
            finalizer.record_disposition(BenchmarkRunDisposition.SCORED)
    finally:
        finalizer.close()

    assert source.read_bytes() == b""
    assert opened_file.read_bytes() == original_bytes


@pytest.mark.parametrize(
    "operation_name",
    (
        "verify_rooted_raw_run_record_prefix",
        "reopen_rooted_raw_run_record_prefix",
    ),
)
def test_rooted_prefix_operation_rejects_ancestor_replacement_during_open(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    operation_name: str,
) -> None:
    from agent_memory_lab.run_records import resume

    records = _raw_completed_records(tmp_path)
    artifact_root = tmp_path / "artifacts"
    run_root = artifact_root / "runs" / "run-1"
    records_root = run_root / "records"
    records_root.mkdir(parents=True)
    source = records_root / "records.jsonl"
    _write_records(source, records)
    expected = build_run_record_source_seal(records)
    escaped_run_root = tmp_path / "escaped-run-1"
    original_open = resume.os.open
    replaced = False

    def replace_ancestor_before_open(
        path,
        flags: int,
        mode: int = 0o777,
        *,
        dir_fd: int | None = None,
    ) -> int:
        nonlocal replaced
        if path == "run-1" and dir_fd is not None and not replaced:
            replaced = True
            run_root.rename(escaped_run_root)
            run_root.symlink_to(escaped_run_root, target_is_directory=True)
        return original_open(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr(resume.os, "open", replace_ancestor_before_open)

    with pytest.raises(RawRunRecordPrefixError, match="ancestor"):
        operation = getattr(resume, operation_name)
        operation(
            artifact_root,
            Path("runs/run-1/records/records.jsonl"),
            expected,
        )

    assert replaced is True
    assert (escaped_run_root / "records" / "records.jsonl").stat().st_size == expected.byte_count


def test_rooted_reopen_holds_directory_chain_through_append_and_close(tmp_path: Path) -> None:
    from agent_memory_lab.run_records import resume

    records = _raw_completed_records(tmp_path)
    artifact_root = tmp_path / "artifacts"
    records_root = artifact_root / "runs" / "run-1" / "records"
    records_root.mkdir(parents=True)
    source = records_root / "records.jsonl"
    _write_records(source, records)
    expected = build_run_record_source_seal(records)

    with resume.reopen_rooted_raw_run_record_prefix(
        artifact_root,
        Path("runs/run-1/records/records.jsonl"),
        expected,
    ) as finalizer:
        finalizer.record_disposition(BenchmarkRunDisposition.SCORED)
        assert type(finalizer.envelopes[-1].payload) is BenchmarkRunDisposition

    assert source.stat().st_size > expected.byte_count


def test_rooted_reopen_allows_owner_controlled_sibling_artifacts(tmp_path: Path) -> None:
    from agent_memory_lab.run_records import resume

    records = _raw_completed_records(tmp_path)
    artifact_root = tmp_path / "artifacts"
    run_root = artifact_root / "runs" / "run-1"
    records_root = run_root / "records"
    records_root.mkdir(parents=True)
    source = records_root / "records.jsonl"
    _write_records(source, records)
    expected = build_run_record_source_seal(records)

    with resume.reopen_rooted_raw_run_record_prefix(
        artifact_root,
        Path("runs/run-1/records/records.jsonl"),
        expected,
    ) as finalizer:
        (run_root / "summary").mkdir()
        finalizer.record_disposition(BenchmarkRunDisposition.SCORED)

    assert source.stat().st_size > expected.byte_count


def test_rooted_reopen_rejects_ancestor_replacement_before_append(tmp_path: Path) -> None:
    from agent_memory_lab.run_records import resume

    records = _raw_completed_records(tmp_path)
    artifact_root = tmp_path / "artifacts"
    run_root = artifact_root / "runs" / "run-1"
    records_root = run_root / "records"
    records_root.mkdir(parents=True)
    source = records_root / "records.jsonl"
    _write_records(source, records)
    expected = build_run_record_source_seal(records)
    finalizer = resume.reopen_rooted_raw_run_record_prefix(
        artifact_root,
        Path("runs/run-1/records/records.jsonl"),
        expected,
    )
    escaped_run_root = tmp_path / "escaped-run-1"
    run_root.rename(escaped_run_root)
    run_root.symlink_to(escaped_run_root, target_is_directory=True)

    try:
        with pytest.raises(RawRunRecordPrefixError, match="ancestor identity changed"):
            finalizer.record_disposition(BenchmarkRunDisposition.SCORED)
    finally:
        finalizer.close()

    assert (escaped_run_root / "records" / "records.jsonl").stat().st_size == expected.byte_count


def test_rooted_reopen_validates_ancestor_chain_on_close(tmp_path: Path) -> None:
    from agent_memory_lab.run_records import resume

    records = _raw_completed_records(tmp_path)
    artifact_root = tmp_path / "artifacts"
    run_root = artifact_root / "runs" / "run-1"
    records_root = run_root / "records"
    records_root.mkdir(parents=True)
    source = records_root / "records.jsonl"
    _write_records(source, records)
    expected = build_run_record_source_seal(records)
    finalizer = resume.reopen_rooted_raw_run_record_prefix(
        artifact_root,
        Path("runs/run-1/records/records.jsonl"),
        expected,
    )
    escaped_run_root = tmp_path / "escaped-run-1"
    run_root.rename(escaped_run_root)
    run_root.symlink_to(escaped_run_root, target_is_directory=True)

    with pytest.raises(RawRunRecordPrefixError, match="ancestor identity changed"):
        finalizer.close()

    assert (escaped_run_root / "records" / "records.jsonl").stat().st_size == expected.byte_count


def test_reopened_prefix_is_poisoned_if_private_mode_changes_during_append(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agent_memory_lab.run_records import resume

    records = _raw_completed_records(tmp_path)
    source = tmp_path / "records.jsonl"
    _write_records(source, records)
    finalizer = reopen_raw_run_record_prefix(
        source,
        build_run_record_source_seal(records),
    )
    original_write = resume._write_all

    def write_then_relax_mode(descriptor: int, payload: bytes) -> None:
        original_write(descriptor, payload)
        source.chmod(0o640)

    monkeypatch.setattr(resume, "_write_all", write_then_relax_mode)
    try:
        with pytest.raises(RawRunRecordPrefixError, match="identity changed"):
            finalizer.record_disposition(BenchmarkRunDisposition.SCORED)
        with pytest.raises(RawRunRecordPrefixError, match="closed"):
            finalizer.record_disposition(BenchmarkRunDisposition.SCORED)
    finally:
        finalizer.close()
        source.chmod(0o600)


def test_reopened_prefix_serializes_concurrent_finalization_appends(tmp_path: Path) -> None:
    records = _raw_completed_records(tmp_path)
    source = tmp_path / "records.jsonl"
    _write_records(source, records)
    errors: list[RawRunRecordPrefixError] = []

    with reopen_raw_run_record_prefix(
        source,
        build_run_record_source_seal(records),
    ) as finalizer:

        def append_disposition() -> None:
            try:
                finalizer.record_disposition(BenchmarkRunDisposition.SCORED)
            except RawRunRecordPrefixError as error:
                errors.append(error)

        threads = [threading.Thread(target=append_disposition) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        assert len(errors) == 1
        assert "already recorded" in str(errors[0])
        assert (
            sum(type(record.payload) is BenchmarkRunDisposition for record in finalizer.envelopes)
            == 1
        )


def test_reopened_prefix_allows_only_one_process_level_finalizer(tmp_path: Path) -> None:
    records = _raw_completed_records(tmp_path)
    source = tmp_path / "records.jsonl"
    _write_records(source, records)
    expected = build_run_record_source_seal(records)

    first = reopen_raw_run_record_prefix(source, expected)
    try:
        with pytest.raises(RawRunRecordPrefixError, match="locked"):
            reopen_raw_run_record_prefix(source, expected)
    finally:
        first.close()

    with reopen_raw_run_record_prefix(source, expected):
        pass
