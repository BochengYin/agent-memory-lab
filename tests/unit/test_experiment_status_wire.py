from __future__ import annotations

import hashlib
import json
import os
import stat
from dataclasses import FrozenInstanceError, replace
from pathlib import Path, PurePosixPath

import pytest

from agent_memory_lab.experiment_orchestrator import experiment_status as status_wire
from agent_memory_lab.experiment_orchestrator.experiment_status import (
    ExperimentStatusWireError,
    build_resume_authorization_request,
    decode_experiment_execution_status,
    decode_resume_authorization_request,
    encode_experiment_execution_status,
    encode_resume_authorization_request,
    load_experiment_execution_status,
    load_resume_authorization_request,
    write_experiment_execution_status,
    write_resume_authorization_request,
)
from agent_memory_lab.models.experiment_execution import (
    ArtifactSourceSeal,
    ClosingRunEvidence,
    ExperimentExecutionCompleted,
    ExperimentPauseBlocked,
    ExperimentPaused,
    FailedAtEvidence,
    FailedAtRunEvidence,
    InterruptedRecordsState,
    LaneNotStartedSuffix,
    LaneResumeSuffix,
    NonResumablePausedRunEvidence,
    PauseBlockReason,
    PauseDrainTimedOutRunEvidence,
    PausedRunEvidence,
    PausedRunState,
    PauseLifecycleSeam,
    ProtocolFailedEvidence,
    ResumeAuthorizationRequest,
    RunRecordsCommitment,
    WorkerExitedUnsealedRunEvidence,
    WorkerStopDisposition,
    project_failed_at_evidence,
)
from agent_memory_lab.models.metrics import RunRecordSourceSeal
from agent_memory_lab.models.outcomes import (
    Exhausted,
    FailedAt,
    IncidentActor,
    MechanismFailed,
    MechanismFailurePhase,
    ProtocolFailed,
)


def _artifact_seal(value: bytes) -> ArtifactSourceSeal:
    return ArtifactSourceSeal(hashlib.sha256(value).hexdigest(), len(value))


def _records_seal(marker: str, byte_count: int, record_count: int) -> RunRecordSourceSeal:
    return RunRecordSourceSeal(marker * 64, byte_count, record_count)


def _run_records(
    run_id: str,
    lane_id: str,
    manifest_ordinal: int,
    marker: str,
) -> RunRecordsCommitment:
    return RunRecordsCommitment(
        run_id=run_id,
        lane_id=lane_id,
        manifest_ordinal=manifest_ordinal,
        source_seal=_records_seal(marker, 100 + manifest_ordinal, 10 + manifest_ordinal),
        records_relative_path=PurePosixPath(
            "runs", run_id, "records", "records.jsonl"
        ),
    )


def _paused_status() -> ExperimentPaused:
    failed = FailedAtRunEvidence(
        run_id="run-2",
        lane_id="claude",
        manifest_ordinal=2,
        outcome=FailedAtEvidence(1, Exhausted(5)),
    )
    return ExperimentPaused(
        manifest_source=ArtifactSourceSeal("a" * 64, 4096),
        trigger_run_id="run-2",
        trigger_outcome=FailedAtEvidence(1, Exhausted(5)),
        failed_at_runs=(failed,),
        completed_run_ids=("run-1", "run-2"),
        completed_run_records=(
            _run_records("run-1", "codex", 1, "1"),
            _run_records("run-2", "claude", 2, "2"),
        ),
        closing_runs=(
            ClosingRunEvidence(
                run_id="run-3",
                lane_id="codex",
                manifest_ordinal=3,
                requested_seam=PauseLifecycleSeam.AFTER_ATTEMPT,
                records_prefix=_records_seal("3", 80, 8),
            ),
        ),
        paused_runs=(
            PausedRunEvidence(
                run_id="run-3",
                lane_id="codex",
                manifest_ordinal=3,
                sealed_at_seam=PauseLifecycleSeam.AFTER_ATTEMPT,
                records=_records_seal("4", 120, 12),
                records_relative_path=PurePosixPath(
                    "paused-runs/run-3/epoch-1/records/records.jsonl"
                ),
                state=PausedRunState.NEUTRAL_PARTIAL,
            ),
        ),
        not_started_by_lane=(
            LaneNotStartedSuffix("claude", ("run-4",)),
            LaneNotStartedSuffix("codex", ("run-5",)),
        ),
    )


def _blocked_status() -> ExperimentPauseBlocked:
    paused = _paused_status()
    blocked = NonResumablePausedRunEvidence(
        run_id="run-3",
        lane_id="codex",
        manifest_ordinal=3,
        sealed_at_seam=PauseLifecycleSeam.AFTER_ATTEMPT,
        records=_records_seal("4", 120, 12),
        records_relative_path=PurePosixPath("blocked-runs/run-3/epoch-1/records/records.jsonl"),
        reason=PauseBlockReason.PEER_PAUSE_ISOLATION_UNPROVEN,
    )
    return ExperimentPauseBlocked(
        manifest_source=paused.manifest_source,
        trigger_run_id=paused.trigger_run_id,
        trigger_outcome=paused.trigger_outcome,
        failed_at_runs=paused.failed_at_runs,
        completed_run_ids=paused.completed_run_ids,
        completed_run_records=paused.completed_run_records,
        closing_runs=paused.closing_runs,
        paused_runs=(),
        blocked_runs=(blocked,),
        non_resumable_completed_run_ids=(),
        not_started_by_lane=paused.not_started_by_lane,
    )


def test_completed_status_has_one_small_canonical_wire_shape() -> None:
    status = ExperimentExecutionCompleted(
        manifest_source=ArtifactSourceSeal("a" * 64, 17),
        completed_run_ids=("run-1",),
        completed_run_records=(_run_records("run-1", "claude", 1, "b"),),
    )

    encoded = encode_experiment_execution_status(status)

    expected = (
        b'{"completed_run_ids":["run-1"],"completed_run_records":['
        b'{"lane_id":"claude","manifest_ordinal":1,"records_relative_path":'
        b'"runs/run-1/records/records.jsonl","records_source":'
        b'{"byte_count":101,"record_count":11,"sha256":"'
        + b"b" * 64
        + b'"},"run_id":"run-1"}],"formal_score_generated":true,'
        b'"manifest_source":{"byte_count":17,"sha256":"'
        + b"a" * 64
        + b'"},"memory_audit_completed":true,"schema_version":'
        b'"agent-memory-lab.formal-benchmark-execution-status/v1",'
        b'"status":"completed","summary_generated":true,'
        b'"workflow":"formal_benchmark_execution"}'
    )
    assert encoded == expected
    assert decode_experiment_execution_status(encoded) == status
    with pytest.raises(FrozenInstanceError):
        status.completed_run_ids = ()  # type: ignore[misc]


def test_paused_status_round_trips_typed_trigger_and_neutral_partial_evidence() -> None:
    status = _paused_status()

    encoded = encode_experiment_execution_status(status)
    decoded = decode_experiment_execution_status(encoded)

    assert decoded == status
    assert isinstance(decoded, ExperimentPaused)
    assert decoded.trigger_outcome == FailedAtEvidence(1, Exhausted(5))
    assert decoded.closing_runs[0].records_prefix.byte_count == 80
    assert decoded.paused_runs[0].records.byte_count == 120
    assert decoded.paused_runs[0].records_relative_path == PurePosixPath(
        "paused-runs/run-3/epoch-1/records/records.jsonl"
    )
    assert decoded.paused_runs[0].state is PausedRunState.NEUTRAL_PARTIAL
    assert decoded.paused_runs[0].run_abort_recorded is False
    assert decoded.paused_runs[0].failure_disposition_recorded is False
    assert decoded.memory_audit_completed is False
    assert decoded.summary_generated is False
    assert decoded.formal_score_generated is False


def test_paused_status_never_persists_arbitrary_protocol_failure_reason() -> None:
    raw = FailedAt(
        2,
        ProtocolFailed(IncidentActor.CANDIDATE, "RAW PRIVATE PROVIDER DETAIL"),
    )
    projected = project_failed_at_evidence(raw)
    status = _paused_status()
    changed = replace(
        status,
        trigger_outcome=projected,
        failed_at_runs=(replace(status.failed_at_runs[0], outcome=projected),),
    )

    encoded = encode_experiment_execution_status(changed)

    assert b"RAW PRIVATE PROVIDER DETAIL" not in encoded
    assert b'"kind":"ProtocolFailed"' in encoded
    assert b'"actor":"candidate"' in encoded
    assert b'"reason"' not in encoded
    assert decode_experiment_execution_status(encoded) == changed


def test_pause_blocked_status_round_trips_without_resume_or_score_authority() -> None:
    status = _blocked_status()

    encoded = encode_experiment_execution_status(status)
    decoded = decode_experiment_execution_status(encoded)

    assert decoded == status
    assert isinstance(decoded, ExperimentPauseBlocked)
    assert decoded.resume_permitted is False
    assert decoded.blocked_runs[0].isolation_proven is False
    assert decoded.blocked_runs[0].resumable is False
    assert decoded.formal_score_generated is False
    with pytest.raises(TypeError, match="ExperimentPaused"):
        build_resume_authorization_request(
            status,  # type: ignore[arg-type]
            original_manifest_bytes=b"manifest",
            paused_status_bytes=encoded,
        )


def test_pause_drain_timeout_round_trips_without_claiming_safe_cleanup() -> None:
    timed_out = PauseDrainTimedOutRunEvidence(
        run_id="run-3",
        lane_id="codex",
        manifest_ordinal=3,
        records_state=InterruptedRecordsState.SEALED_BYTES,
        records_relative_path=PurePosixPath(
            "blocked-runs/run-3/epoch-1/records/records.jsonl"
        ),
        records_sha256="f" * 64,
        records_byte_count=0,
        canonical_record_count=None,
        worker_stop_disposition=WorkerStopDisposition.KILLED,
    )
    status = replace(
        _blocked_status(),
        closing_runs=(),
        blocked_runs=(),
        timed_out_runs=(timed_out,),
    )

    encoded = encode_experiment_execution_status(status)
    decoded = decode_experiment_execution_status(encoded)

    assert decoded == status
    assert isinstance(decoded, ExperimentPauseBlocked)
    assert decoded.timed_out_runs == (timed_out,)
    assert decoded.timed_out_runs[0].safe_lifecycle_seam_proven is False
    assert decoded.timed_out_runs[0].credential_state_destroyed_proven is False
    assert decoded.timed_out_runs[0].environment_closed_proven is False
    assert decoded.resume_permitted is False
    assert decoded.formal_score_generated is False


def test_worker_exited_unsealed_round_trips_with_bounded_truthful_exit_code() -> None:
    unsealed = WorkerExitedUnsealedRunEvidence(
        run_id="run-3",
        lane_id="codex",
        manifest_ordinal=3,
        records_state=InterruptedRecordsState.SEALED_BYTES,
        records_relative_path=PurePosixPath(
            "blocked-runs/run-3/epoch-1/records/records.jsonl"
        ),
        records_sha256="e" * 64,
        records_byte_count=12,
        canonical_record_count=None,
        worker_exit_code=0,
    )
    status = replace(
        _blocked_status(),
        closing_runs=(),
        blocked_runs=(),
        worker_exited_unsealed_runs=(unsealed,),
    )

    encoded = encode_experiment_execution_status(status)
    decoded = decode_experiment_execution_status(encoded)

    assert decoded == status
    assert isinstance(decoded, ExperimentPauseBlocked)
    assert decoded.worker_exited_unsealed_runs == (unsealed,)
    assert decoded.worker_exited_unsealed_runs[0].worker_exit_code == 0
    assert decoded.worker_exited_unsealed_runs[0].safe_lifecycle_seam_proven is False
    assert decoded.worker_exited_unsealed_runs[0].credential_state_destroyed_proven is False
    assert decoded.worker_exited_unsealed_runs[0].environment_closed_proven is False
    assert decoded.resume_permitted is False
    assert decoded.formal_score_generated is False


@pytest.mark.parametrize("exit_code", (True, -256, 256))
def test_worker_exited_unsealed_rejects_non_multiprocessing_exit_codes(
    exit_code: object,
) -> None:
    with pytest.raises(ValueError, match="bounded multiprocessing exit code"):
        WorkerExitedUnsealedRunEvidence(
            run_id="run-3",
            lane_id="codex",
            manifest_ordinal=3,
            records_state=InterruptedRecordsState.MISSING,
            records_relative_path=PurePosixPath(
                "blocked-runs/run-3/epoch-1/records/records.jsonl"
            ),
            records_sha256=None,
            records_byte_count=None,
            canonical_record_count=None,
            worker_exit_code=exit_code,  # type: ignore[arg-type]
        )


@pytest.mark.parametrize(
    "outcome",
    (
        FailedAtEvidence(2, Exhausted(5)),
        FailedAtEvidence(2, MechanismFailed(MechanismFailurePhase.CLEANUP)),
        FailedAtEvidence(2, ProtocolFailedEvidence(IncidentActor.CANDIDATE)),
    ),
)
def test_paused_status_preserves_every_typed_failed_at_outcome(
    outcome: FailedAtEvidence,
) -> None:
    status = _paused_status()
    failure = replace(status.failed_at_runs[0], outcome=outcome)
    changed = replace(
        status,
        trigger_outcome=outcome,
        failed_at_runs=(failure,),
    )

    decoded = decode_experiment_execution_status(encode_experiment_execution_status(changed))

    assert isinstance(decoded, ExperimentPaused)
    assert decoded.trigger_outcome == outcome
    assert decoded.failed_at_runs == (failure,)


def test_simultaneous_failed_at_uses_lowest_manifest_ordinal_and_keeps_all_completed() -> None:
    status = _paused_status()
    earlier = FailedAtRunEvidence(
        "run-2",
        "claude",
        2,
        FailedAtEvidence(1, Exhausted(5)),
    )
    later = FailedAtRunEvidence(
        "run-3",
        "codex",
        3,
        FailedAtEvidence(4, ProtocolFailedEvidence(IncidentActor.MECHANISM)),
    )
    completed = replace(
        status,
        failed_at_runs=(earlier, later),
        completed_run_ids=("run-1", "run-2", "run-3"),
        completed_run_records=status.completed_run_records
        + (_run_records("run-3", "codex", 3, "3"),),
        closing_runs=(),
        paused_runs=(),
    )

    assert (
        decode_experiment_execution_status(encode_experiment_execution_status(completed))
        == completed
    )

    with pytest.raises(ValueError, match="lowest manifest ordinal"):
        replace(
            completed,
            trigger_run_id="run-3",
            trigger_outcome=later.outcome,
        )


@pytest.mark.parametrize(
    "mutate",
    (
        lambda value: replace(value, memory_audit_completed=True),
        lambda value: replace(value, summary_generated=True),
        lambda value: replace(value, formal_score_generated=True),
        lambda value: replace(
            value,
            paused_runs=(replace(value.paused_runs[0], run_abort_recorded=True),),
        ),
        lambda value: replace(
            value,
            paused_runs=(replace(value.paused_runs[0], failure_disposition_recorded=True),),
        ),
    ),
)
def test_pause_cannot_be_constructed_as_a_failure_or_complete_result(mutate) -> None:
    with pytest.raises(ValueError):
        mutate(_paused_status())


def test_paused_status_rejects_overlap_drift_and_unsealed_closing_run() -> None:
    status = _paused_status()

    with pytest.raises(ValueError, match="completed_run_ids"):
        replace(status, completed_run_ids=("run-2", "run-1"))
    with pytest.raises(ValueError, match="final state"):
        replace(
            status,
            not_started_by_lane=(
                LaneNotStartedSuffix("claude", ("run-4",)),
                LaneNotStartedSuffix("codex", ("run-3", "run-5")),
            ),
        )
    with pytest.raises(ValueError, match="closing run"):
        replace(status, paused_runs=())
    with pytest.raises(ValueError, match="paused run must have closing"):
        replace(status, closing_runs=())
    with pytest.raises(ValueError, match="prefix"):
        replace(
            status,
            paused_runs=(replace(status.paused_runs[0], records=_records_seal("4", 70, 7)),),
        )


@pytest.mark.parametrize(
    "path",
    (
        PurePosixPath("/paused-runs/run-3/epoch-1/records/records.jsonl"),
        PurePosixPath("paused-runs/../run-3/epoch-1/records/records.jsonl"),
        PurePosixPath("paused-runs/other-run/epoch-1/records/records.jsonl"),
        PurePosixPath("paused-runs/run-3/epoch-0/records/records.jsonl"),
        PurePosixPath("runs/run-3/records/records.jsonl"),
    ),
)
def test_paused_records_path_is_canonical_run_scoped_and_epoch_scoped(
    path: PurePosixPath,
) -> None:
    status = _paused_status()

    with pytest.raises(ValueError, match="records_relative_path"):
        replace(
            status.paused_runs[0],
            records_relative_path=path,
        )


def test_paused_records_path_wire_rejects_noncanonical_spelling() -> None:
    encoded = encode_experiment_execution_status(_paused_status())
    changed = encoded.replace(
        b"paused-runs/run-3/epoch-1/records/records.jsonl",
        b"paused-runs//run-3/epoch-1/records/records.jsonl",
    )

    with pytest.raises(ExperimentStatusWireError, match="canonical"):
        decode_experiment_execution_status(changed)


def test_resume_request_places_partial_run_before_distinct_not_started_suffix() -> None:
    manifest_bytes = b'{"exact":"manifest"}'
    status = replace(_paused_status(), manifest_source=_artifact_seal(manifest_bytes))
    status_bytes = encode_experiment_execution_status(status)

    request = build_resume_authorization_request(
        status,
        original_manifest_bytes=manifest_bytes,
        paused_status_bytes=status_bytes,
    )

    assert request.remaining_by_lane == (
        LaneResumeSuffix("claude", None, ("run-4",)),
        LaneResumeSuffix("codex", "run-3", ("run-5",)),
    )
    assert request.paused_runs == status.paused_runs
    assert request.completed_run_ids == status.completed_run_ids
    assert request.previous_authorizations_consumed is True
    assert request.exact_authorization_required is True
    encoded = encode_resume_authorization_request(request)
    assert (
        decode_resume_authorization_request(
            encoded,
            original_manifest_bytes=manifest_bytes,
            paused_status_bytes=status_bytes,
        )
        == request
    )


def test_pause_and_resume_allow_an_untouched_lane_with_only_a_not_started_suffix() -> None:
    manifest_bytes = b'{"exact":"manifest"}'
    failure = FailedAtEvidence(1, Exhausted(5))
    status = ExperimentPaused(
        manifest_source=_artifact_seal(manifest_bytes),
        trigger_run_id="run-claude-1",
        trigger_outcome=failure,
        failed_at_runs=(
            FailedAtRunEvidence(
                run_id="run-claude-1",
                lane_id="claude",
                manifest_ordinal=1,
                outcome=failure,
            ),
        ),
        completed_run_ids=("run-claude-1",),
        completed_run_records=(
            _run_records("run-claude-1", "claude", 1, "1"),
        ),
        closing_runs=(),
        paused_runs=(),
        not_started_by_lane=(
            LaneNotStartedSuffix("claude", ("run-claude-2",)),
            LaneNotStartedSuffix(
                "codex",
                ("run-codex-1", "run-codex-2"),
            ),
        ),
    )
    status_bytes = encode_experiment_execution_status(status)

    request = build_resume_authorization_request(
        status,
        original_manifest_bytes=manifest_bytes,
        paused_status_bytes=status_bytes,
    )

    assert decode_experiment_execution_status(status_bytes) == status
    assert request.remaining_by_lane == (
        LaneResumeSuffix("claude", None, ("run-claude-2",)),
        LaneResumeSuffix("codex", None, ("run-codex-1", "run-codex-2")),
    )
    assert (
        decode_resume_authorization_request(
            encode_resume_authorization_request(request),
            original_manifest_bytes=manifest_bytes,
            paused_status_bytes=status_bytes,
        )
        == request
    )


def test_pause_blocked_allows_an_untouched_lane_with_only_a_not_started_suffix() -> None:
    failure = FailedAtEvidence(1, Exhausted(5))
    status = ExperimentPauseBlocked(
        manifest_source=ArtifactSourceSeal("a" * 64, 4096),
        trigger_run_id="run-claude-1",
        trigger_outcome=failure,
        failed_at_runs=(
            FailedAtRunEvidence(
                run_id="run-claude-1",
                lane_id="claude",
                manifest_ordinal=1,
                outcome=failure,
            ),
        ),
        completed_run_ids=("run-claude-1",),
        completed_run_records=(
            _run_records("run-claude-1", "claude", 1, "1"),
        ),
        closing_runs=(),
        paused_runs=(),
        blocked_runs=(),
        non_resumable_completed_run_ids=("run-claude-1",),
        not_started_by_lane=(
            LaneNotStartedSuffix("claude", ("run-claude-2",)),
            LaneNotStartedSuffix(
                "codex",
                ("run-codex-1", "run-codex-2"),
            ),
        ),
    )

    assert (
        decode_experiment_execution_status(encode_experiment_execution_status(status))
        == status
    )
    assert status.resume_permitted is False
    assert status.formal_score_generated is False


def test_resume_decode_rejects_manifest_status_records_and_suffix_drift() -> None:
    manifest_bytes = b'{"exact":"manifest"}'
    status = replace(_paused_status(), manifest_source=_artifact_seal(manifest_bytes))
    status_bytes = encode_experiment_execution_status(status)
    request = build_resume_authorization_request(
        status,
        original_manifest_bytes=manifest_bytes,
        paused_status_bytes=status_bytes,
    )
    encoded = encode_resume_authorization_request(request)

    with pytest.raises(ExperimentStatusWireError, match="manifest.*drift"):
        decode_resume_authorization_request(
            encoded,
            original_manifest_bytes=manifest_bytes + b" ",
            paused_status_bytes=status_bytes,
        )
    with pytest.raises(ExperimentStatusWireError, match="status.*drift"):
        decode_resume_authorization_request(
            encoded,
            original_manifest_bytes=manifest_bytes,
            paused_status_bytes=status_bytes + b" ",
        )

    raw = json.loads(encoded)
    raw["completed_run_records"][0]["records_source"]["sha256"] = "f" * 64
    drifted_records = json.dumps(raw, sort_keys=True, separators=(",", ":")).encode()
    with pytest.raises(ExperimentStatusWireError, match="completed.*drift"):
        decode_resume_authorization_request(
            drifted_records,
            original_manifest_bytes=manifest_bytes,
            paused_status_bytes=status_bytes,
        )

    raw = json.loads(encoded)
    raw["remaining_by_lane"][1]["not_started_run_ids"] = ["run-6"]
    drifted_suffix = json.dumps(raw, sort_keys=True, separators=(",", ":")).encode()
    with pytest.raises(ExperimentStatusWireError, match="remaining.*drift"):
        decode_resume_authorization_request(
            drifted_suffix,
            original_manifest_bytes=manifest_bytes,
            paused_status_bytes=status_bytes,
        )


@pytest.mark.parametrize("artifact_kind", ("status", "resume"))
def test_wire_rejects_unknown_duplicate_noncanonical_and_unbounded_json(
    artifact_kind: str,
) -> None:
    manifest_bytes = b'{"exact":"manifest"}'
    status = replace(_paused_status(), manifest_source=_artifact_seal(manifest_bytes))
    status_bytes = encode_experiment_execution_status(status)
    request = build_resume_authorization_request(
        status,
        original_manifest_bytes=manifest_bytes,
        paused_status_bytes=status_bytes,
    )
    if artifact_kind == "status":
        encoded = status_bytes

        def decode(value: bytes):
            return decode_experiment_execution_status(value)

    else:
        encoded = encode_resume_authorization_request(request)

        def decode(value: bytes):
            return decode_resume_authorization_request(
                value,
                original_manifest_bytes=manifest_bytes,
                paused_status_bytes=status_bytes,
            )

    raw = json.loads(encoded)
    raw["unknown"] = False
    unknown = json.dumps(raw, sort_keys=True, separators=(",", ":")).encode()
    with pytest.raises(ExperimentStatusWireError, match="schema"):
        decode(unknown)

    duplicate = encoded.replace(b'{"', b'{"schema_version":null,"', 1)
    with pytest.raises(ExperimentStatusWireError, match="invalid"):
        decode(duplicate)

    noncanonical = json.dumps(json.loads(encoded), indent=2).encode()
    with pytest.raises(ExperimentStatusWireError, match="canonical"):
        decode(noncanonical)

    with pytest.raises(ExperimentStatusWireError, match="bounded"):
        decode(b" " * (1024 * 1024 + 1))


def test_resume_authorization_constants_cannot_be_disabled() -> None:
    manifest_bytes = b'{"exact":"manifest"}'
    status = replace(_paused_status(), manifest_source=_artifact_seal(manifest_bytes))
    status_bytes = encode_experiment_execution_status(status)
    request = build_resume_authorization_request(
        status,
        original_manifest_bytes=manifest_bytes,
        paused_status_bytes=status_bytes,
    )

    with pytest.raises(ValueError, match="previous authorizations"):
        replace(request, previous_authorizations_consumed=False)
    with pytest.raises(ValueError, match="exact authorization"):
        replace(request, exact_authorization_required=False)
    assert isinstance(request, ResumeAuthorizationRequest)


def test_status_writer_exclusively_seals_and_stably_loads_canonical_bytes(
    tmp_path: Path,
) -> None:
    status = _paused_status()
    destination = tmp_path / "formal-benchmark-execution-status.json"

    write_experiment_execution_status(status, destination)

    assert destination.read_bytes() == encode_experiment_execution_status(status)
    assert stat.S_IMODE(destination.stat().st_mode) == 0o600
    assert load_experiment_execution_status(destination) == status
    with pytest.raises(FileExistsError):
        write_experiment_execution_status(status, destination)
    assert destination.read_bytes() == encode_experiment_execution_status(status)


@pytest.mark.skipif(not hasattr(os, "fork"), reason="requires POSIX fork crash injection")
def test_status_writer_never_exposes_partial_final_name_after_mid_write_crash(
    tmp_path: Path,
) -> None:
    status = _paused_status()
    destination = tmp_path / "epoch-1.json"
    child = os.fork()
    if child == 0:

        def crash_after_partial_write(descriptor: int, value: bytes) -> None:
            os.write(descriptor, value[:1])
            os._exit(73)

        status_wire._write_all = crash_after_partial_write
        write_experiment_execution_status(status, destination)
        os._exit(74)

    _, wait_status = os.waitpid(child, 0)
    assert os.WIFEXITED(wait_status)
    assert os.WEXITSTATUS(wait_status) == 73
    assert not destination.exists()
    assert tuple(path for path in tmp_path.iterdir() if path.name.startswith(".epoch-1.json."))

    write_experiment_execution_status(status, destination)

    assert destination.read_bytes() == encode_experiment_execution_status(status)


def test_resume_writer_exclusively_seals_and_stably_loads_canonical_bytes(
    tmp_path: Path,
) -> None:
    manifest_bytes = b'{"exact":"manifest"}'
    status = replace(_paused_status(), manifest_source=_artifact_seal(manifest_bytes))
    status_bytes = encode_experiment_execution_status(status)
    request = build_resume_authorization_request(
        status,
        original_manifest_bytes=manifest_bytes,
        paused_status_bytes=status_bytes,
    )
    destination = tmp_path / "formal-benchmark-execution-resume-request.json"

    write_resume_authorization_request(request, destination)

    assert destination.read_bytes() == encode_resume_authorization_request(request)
    assert stat.S_IMODE(destination.stat().st_mode) == 0o600
    assert (
        load_resume_authorization_request(
            destination,
            original_manifest_bytes=manifest_bytes,
            paused_status_bytes=status_bytes,
        )
        == request
    )
    with pytest.raises(FileExistsError):
        write_resume_authorization_request(request, destination)


@pytest.mark.parametrize("artifact_kind", ("status", "resume"))
def test_artifact_loader_rejects_symlinks_nonregular_files_and_permission_drift(
    tmp_path: Path,
    artifact_kind: str,
) -> None:
    manifest_bytes = b'{"exact":"manifest"}'
    status = replace(_paused_status(), manifest_source=_artifact_seal(manifest_bytes))
    status_bytes = encode_experiment_execution_status(status)
    request = build_resume_authorization_request(
        status,
        original_manifest_bytes=manifest_bytes,
        paused_status_bytes=status_bytes,
    )
    source = tmp_path / "source.json"
    if artifact_kind == "status":
        write_experiment_execution_status(status, source)

        def load(path: Path):
            return load_experiment_execution_status(path)

    else:
        write_resume_authorization_request(request, source)

        def load(path: Path):
            return load_resume_authorization_request(
                path,
                original_manifest_bytes=manifest_bytes,
                paused_status_bytes=status_bytes,
            )

    link = tmp_path / "link.json"
    link.symlink_to(source)
    with pytest.raises(ExperimentStatusWireError, match="symbolic link"):
        load(link)

    directory = tmp_path / "directory.json"
    directory.mkdir()
    with pytest.raises(ExperimentStatusWireError, match="regular file"):
        load(directory)

    hard_link = tmp_path / "hard-link.json"
    hard_link.hardlink_to(source)
    with pytest.raises(ExperimentStatusWireError, match="hard-link"):
        load(source)
    hard_link.unlink()

    os.chmod(source, 0o644)
    with pytest.raises(ExperimentStatusWireError, match="group or other"):
        load(source)
