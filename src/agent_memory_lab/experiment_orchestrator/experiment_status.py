"""Strict canonical wire contract for formal benchmark execution status and resume."""

from __future__ import annotations

import ctypes
import errno
import hashlib
import json
import os
import stat
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from agent_memory_lab.models.experiment_execution import (
    ArtifactSourceSeal,
    ClosingRunEvidence,
    ExperimentExecutionCompleted,
    ExperimentExecutionStatus,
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
)
from agent_memory_lab.models.metrics import RunRecordSourceSeal
from agent_memory_lab.models.outcomes import (
    Exhausted,
    IncidentActor,
    MechanismFailed,
    MechanismFailurePhase,
)

EXPERIMENT_STATUS_SCHEMA_VERSION = "agent-memory-lab.formal-benchmark-execution-status/v1"
RESUME_AUTHORIZATION_REQUEST_SCHEMA_VERSION = (
    "agent-memory-lab.formal-benchmark-execution-resume-authorization-request/v1"
)
FORMAL_BENCHMARK_EXECUTION_WORKFLOW = "formal_benchmark_execution"
FORMAL_BENCHMARK_RESUME_SCOPE = "formal_benchmark_execution_resume"

_MAX_CANONICAL_ARTIFACT_BYTES = 1024 * 1024


class ExperimentStatusWireError(ValueError):
    """A status or resume artifact is malformed, noncanonical, or drifted."""


def encode_experiment_execution_status(status: ExperimentExecutionStatus) -> bytes:
    """Return the unique canonical JSON bytes for an experiment execution status."""

    if type(status) not in (
        ExperimentExecutionCompleted,
        ExperimentPaused,
        ExperimentPauseBlocked,
    ):
        raise TypeError("status must be an exact ExperimentExecutionStatus")
    return _canonical_bytes(_status_payload(status))


def decode_experiment_execution_status(encoded: bytes) -> ExperimentExecutionStatus:
    """Strictly decode and re-encode-check one canonical status artifact."""

    try:
        raw = _strict_canonical_json(encoded)
        status_name = _require_string(raw.get("status"), "status")
        if status_name == "completed":
            status = _decode_completed_status(raw)
        elif status_name == "paused":
            status = _decode_paused_status(raw)
        elif status_name == "pause_blocked":
            status = _decode_pause_blocked_status(raw)
        else:
            raise ExperimentStatusWireError("status has an unexpected schema")
        if encode_experiment_execution_status(status) != encoded:
            raise ExperimentStatusWireError("experiment status bytes are not canonical")
        return status
    except ExperimentStatusWireError:
        raise
    except (TypeError, ValueError) as error:
        raise ExperimentStatusWireError(str(error)) from error


def write_experiment_execution_status(
    status: ExperimentExecutionStatus,
    destination: os.PathLike[str],
) -> None:
    """Exclusively create and fsync one canonical status artifact."""

    _write_canonical_artifact(
        destination,
        encode_experiment_execution_status(status),
        "experiment status",
    )


def load_experiment_execution_status(
    path: os.PathLike[str],
) -> ExperimentExecutionStatus:
    """Read one stable owner-only regular file and strictly decode its status."""

    return decode_experiment_execution_status(
        _read_stable_canonical_artifact(path, "experiment status")
    )


def read_experiment_execution_status(
    path: os.PathLike[str],
) -> tuple[ExperimentExecutionStatus, bytes]:
    """Return one status and the exact stable bytes used to decode it."""

    encoded = _read_stable_canonical_artifact(path, "experiment status")
    return decode_experiment_execution_status(encoded), encoded


def read_rooted_experiment_execution_status(
    artifact_root: Path,
    relative_path: PurePosixPath,
) -> tuple[ExperimentExecutionStatus, bytes, CanonicalArtifactIdentity]:
    """Read a status through a pinned, no-follow chain below ``artifact_root``."""

    encoded, identity = _read_rooted_stable_canonical_artifact(
        artifact_root,
        relative_path,
        "experiment status",
    )
    return decode_experiment_execution_status(encoded), encoded, identity


def build_resume_authorization_request(
    status: ExperimentPaused,
    *,
    original_manifest_bytes: bytes,
    paused_status_bytes: bytes,
) -> ResumeAuthorizationRequest:
    """Derive the only resume request permitted by exact paused status bytes."""

    if type(status) is not ExperimentPaused:
        raise TypeError("status must be an exact ExperimentPaused")
    manifest_source = _source_seal(original_manifest_bytes, "original manifest")
    if status.manifest_source != manifest_source:
        raise ExperimentStatusWireError("original manifest bytes drift from paused status")
    if type(paused_status_bytes) is not bytes or (
        encode_experiment_execution_status(status) != paused_status_bytes
    ):
        raise ExperimentStatusWireError("paused status bytes drift from ExperimentPaused")
    paused_by_lane = {run.lane_id: run for run in status.paused_runs}
    remaining = tuple(
        LaneResumeSuffix(
            lane_id=suffix.lane_id,
            paused_run_id=(
                None
                if suffix.lane_id not in paused_by_lane
                else paused_by_lane[suffix.lane_id].run_id
            ),
            not_started_run_ids=suffix.run_ids,
        )
        for suffix in status.not_started_by_lane
    )
    return ResumeAuthorizationRequest(
        original_manifest_source=manifest_source,
        paused_status_source=_source_seal(paused_status_bytes, "paused status"),
        completed_run_ids=status.completed_run_ids,
        completed_run_records=status.completed_run_records,
        paused_runs=status.paused_runs,
        remaining_by_lane=remaining,
    )


def encode_resume_authorization_request(request: ResumeAuthorizationRequest) -> bytes:
    """Return the exact artifact whose digest requires a new explicit authorization."""

    if type(request) is not ResumeAuthorizationRequest:
        raise TypeError("request must be an exact ResumeAuthorizationRequest")
    return _canonical_bytes(_resume_payload(request))


def write_resume_authorization_request(
    request: ResumeAuthorizationRequest,
    destination: os.PathLike[str],
) -> None:
    """Exclusively create and fsync one exact resume authorization request."""

    _write_canonical_artifact(
        destination,
        encode_resume_authorization_request(request),
        "resume authorization request",
    )


def decode_resume_authorization_request(
    encoded: bytes,
    *,
    original_manifest_bytes: bytes,
    paused_status_bytes: bytes,
) -> ResumeAuthorizationRequest:
    """Decode a request and verify every redundant binding against exact source bytes."""

    try:
        raw = _strict_canonical_json(encoded)
        request = _decode_resume_request(raw)
        if encode_resume_authorization_request(request) != encoded:
            raise ExperimentStatusWireError("resume authorization request bytes are not canonical")

        manifest_source = _source_seal(original_manifest_bytes, "original manifest")
        if request.original_manifest_source != manifest_source:
            raise ExperimentStatusWireError("original manifest bytes drift from resume request")
        try:
            status = decode_experiment_execution_status(paused_status_bytes)
        except ExperimentStatusWireError as error:
            raise ExperimentStatusWireError(
                "paused status bytes drift from canonical ExperimentPaused artifact"
            ) from error
        if type(status) is not ExperimentPaused:
            raise ExperimentStatusWireError("paused status bytes do not contain ExperimentPaused")
        status_source = _source_seal(paused_status_bytes, "paused status")
        if request.paused_status_source != status_source:
            raise ExperimentStatusWireError("paused status bytes drift from resume request")
        if status.manifest_source != manifest_source:
            raise ExperimentStatusWireError("original manifest bytes drift from paused status")
        if (
            request.completed_run_ids != status.completed_run_ids
            or request.completed_run_records != status.completed_run_records
        ):
            raise ExperimentStatusWireError("completed run commitments drift from paused status")
        if request.paused_runs != status.paused_runs:
            raise ExperimentStatusWireError("paused run commitments drift from paused status")
        expected = build_resume_authorization_request(
            status,
            original_manifest_bytes=original_manifest_bytes,
            paused_status_bytes=paused_status_bytes,
        )
        if request.remaining_by_lane != expected.remaining_by_lane:
            raise ExperimentStatusWireError("remaining lane suffixes drift from paused status")
        return request
    except ExperimentStatusWireError:
        raise
    except (TypeError, ValueError) as error:
        raise ExperimentStatusWireError(str(error)) from error


def load_resume_authorization_request(
    path: os.PathLike[str],
    *,
    original_manifest_bytes: bytes,
    paused_status_bytes: bytes,
) -> ResumeAuthorizationRequest:
    """Stably read and verify a resume request against both exact source artifacts."""

    return decode_resume_authorization_request(
        _read_stable_canonical_artifact(path, "resume authorization request"),
        original_manifest_bytes=original_manifest_bytes,
        paused_status_bytes=paused_status_bytes,
    )


def read_resume_authorization_request(
    path: os.PathLike[str],
    *,
    original_manifest_bytes: bytes,
    paused_status_bytes: bytes,
) -> tuple[ResumeAuthorizationRequest, bytes]:
    """Return one request and the exact stable bytes requiring authorization."""

    encoded = _read_stable_canonical_artifact(path, "resume authorization request")
    return (
        decode_resume_authorization_request(
            encoded,
            original_manifest_bytes=original_manifest_bytes,
            paused_status_bytes=paused_status_bytes,
        ),
        encoded,
    )


def read_rooted_resume_authorization_request(
    artifact_root: Path,
    relative_path: PurePosixPath,
    *,
    original_manifest_bytes: bytes,
    paused_status_bytes: bytes,
) -> tuple[ResumeAuthorizationRequest, bytes, CanonicalArtifactIdentity]:
    """Read a resume request through the same pinned artifact-root authority."""

    encoded, identity = _read_rooted_stable_canonical_artifact(
        artifact_root,
        relative_path,
        "resume authorization request",
    )
    return (
        decode_resume_authorization_request(
            encoded,
            original_manifest_bytes=original_manifest_bytes,
            paused_status_bytes=paused_status_bytes,
        ),
        encoded,
        identity,
    )


def read_rooted_resume_authorization_request_bytes(
    artifact_root: Path,
    relative_path: PurePosixPath,
) -> tuple[bytes, CanonicalArtifactIdentity]:
    """Boundedly read exact request bytes before CLI authorization comparison."""

    return _read_rooted_stable_canonical_artifact(
        artifact_root,
        relative_path,
        "resume authorization request",
    )


def _status_payload(status: ExperimentExecutionStatus) -> dict[str, Any]:
    common: dict[str, Any] = {
        "schema_version": EXPERIMENT_STATUS_SCHEMA_VERSION,
        "workflow": FORMAL_BENCHMARK_EXECUTION_WORKFLOW,
        "manifest_source": _artifact_source_payload(status.manifest_source),
        "completed_run_ids": list(status.completed_run_ids),
        "completed_run_records": [
            _run_records_payload(item) for item in status.completed_run_records
        ],
        "memory_audit_completed": status.memory_audit_completed,
        "summary_generated": status.summary_generated,
        "formal_score_generated": status.formal_score_generated,
    }
    if type(status) is ExperimentExecutionCompleted:
        return {**common, "status": "completed"}
    pause_payload = {
        **common,
        "trigger_run_id": status.trigger_run_id,
        "trigger_outcome": _failed_at_payload(status.trigger_outcome),
        "failed_at_runs": [_failed_at_run_payload(item) for item in status.failed_at_runs],
        "closing_runs": [_closing_run_payload(item) for item in status.closing_runs],
        "paused_runs": [_paused_run_payload(item) for item in status.paused_runs],
        "not_started_by_lane": [
            {"lane_id": item.lane_id, "run_ids": list(item.run_ids)}
            for item in status.not_started_by_lane
        ],
    }
    if type(status) is ExperimentPaused:
        return {**pause_payload, "status": "paused"}
    return {
        **pause_payload,
        "status": "pause_blocked",
        "blocked_runs": [_blocked_run_payload(item) for item in status.blocked_runs],
        "timed_out_runs": [
            _timed_out_run_payload(item) for item in status.timed_out_runs
        ],
        "worker_exited_unsealed_runs": [
            _worker_exited_unsealed_run_payload(item)
            for item in status.worker_exited_unsealed_runs
        ],
        "non_resumable_completed_run_ids": list(status.non_resumable_completed_run_ids),
        "resume_permitted": status.resume_permitted,
    }


def _resume_payload(request: ResumeAuthorizationRequest) -> dict[str, Any]:
    return {
        "schema_version": RESUME_AUTHORIZATION_REQUEST_SCHEMA_VERSION,
        "workflow": FORMAL_BENCHMARK_EXECUTION_WORKFLOW,
        "authorization_scope": FORMAL_BENCHMARK_RESUME_SCOPE,
        "original_manifest_source": _artifact_source_payload(request.original_manifest_source),
        "paused_status_source": _artifact_source_payload(request.paused_status_source),
        "completed_run_ids": list(request.completed_run_ids),
        "completed_run_records": [
            _run_records_payload(item) for item in request.completed_run_records
        ],
        "paused_runs": [_paused_run_payload(item) for item in request.paused_runs],
        "remaining_by_lane": [
            {
                "lane_id": item.lane_id,
                "paused_run_id": item.paused_run_id,
                "not_started_run_ids": list(item.not_started_run_ids),
            }
            for item in request.remaining_by_lane
        ],
        "previous_authorizations_consumed": request.previous_authorizations_consumed,
        "exact_authorization_required": request.exact_authorization_required,
    }


def _decode_completed_status(raw: dict[str, object]) -> ExperimentExecutionCompleted:
    _require_exact_fields(
        raw,
        {
            "schema_version",
            "workflow",
            "status",
            "manifest_source",
            "completed_run_ids",
            "completed_run_records",
            "memory_audit_completed",
            "summary_generated",
            "formal_score_generated",
        },
        "completed status",
    )
    _require_status_header(raw, "completed")
    return ExperimentExecutionCompleted(
        manifest_source=_decode_artifact_source(raw["manifest_source"], "manifest_source"),
        completed_run_ids=_decode_identifier_tuple(raw["completed_run_ids"], "completed_run_ids"),
        completed_run_records=_decode_run_records(raw["completed_run_records"]),
        memory_audit_completed=_require_boolean(
            raw["memory_audit_completed"], "memory_audit_completed"
        ),
        summary_generated=_require_boolean(raw["summary_generated"], "summary_generated"),
        formal_score_generated=_require_boolean(
            raw["formal_score_generated"], "formal_score_generated"
        ),
    )


def _decode_paused_status(raw: dict[str, object]) -> ExperimentPaused:
    _require_exact_fields(
        raw,
        {
            "schema_version",
            "workflow",
            "status",
            "manifest_source",
            "trigger_run_id",
            "trigger_outcome",
            "failed_at_runs",
            "completed_run_ids",
            "completed_run_records",
            "closing_runs",
            "paused_runs",
            "not_started_by_lane",
            "memory_audit_completed",
            "summary_generated",
            "formal_score_generated",
        },
        "paused status",
    )
    _require_status_header(raw, "paused")
    return ExperimentPaused(
        manifest_source=_decode_artifact_source(raw["manifest_source"], "manifest_source"),
        trigger_run_id=_require_string(raw["trigger_run_id"], "trigger_run_id"),
        trigger_outcome=_decode_failed_at(raw["trigger_outcome"]),
        failed_at_runs=tuple(
            _decode_failed_at_run(item)
            for item in _require_list(raw["failed_at_runs"], "failed_at_runs")
        ),
        completed_run_ids=_decode_identifier_tuple(raw["completed_run_ids"], "completed_run_ids"),
        completed_run_records=_decode_run_records(raw["completed_run_records"]),
        closing_runs=tuple(
            _decode_closing_run(item) for item in _require_list(raw["closing_runs"], "closing_runs")
        ),
        paused_runs=tuple(
            _decode_paused_run(item) for item in _require_list(raw["paused_runs"], "paused_runs")
        ),
        not_started_by_lane=tuple(
            _decode_not_started_suffix(item)
            for item in _require_list(raw["not_started_by_lane"], "not_started_by_lane")
        ),
        memory_audit_completed=_require_boolean(
            raw["memory_audit_completed"], "memory_audit_completed"
        ),
        summary_generated=_require_boolean(raw["summary_generated"], "summary_generated"),
        formal_score_generated=_require_boolean(
            raw["formal_score_generated"], "formal_score_generated"
        ),
    )


def _decode_pause_blocked_status(raw: dict[str, object]) -> ExperimentPauseBlocked:
    _require_exact_fields(
        raw,
        {
            "schema_version",
            "workflow",
            "status",
            "manifest_source",
            "trigger_run_id",
            "trigger_outcome",
            "failed_at_runs",
            "completed_run_ids",
            "completed_run_records",
            "closing_runs",
            "paused_runs",
            "blocked_runs",
            "timed_out_runs",
            "worker_exited_unsealed_runs",
            "non_resumable_completed_run_ids",
            "not_started_by_lane",
            "resume_permitted",
            "memory_audit_completed",
            "summary_generated",
            "formal_score_generated",
        },
        "pause-blocked status",
    )
    _require_status_header(raw, "pause_blocked")
    return ExperimentPauseBlocked(
        manifest_source=_decode_artifact_source(raw["manifest_source"], "manifest_source"),
        trigger_run_id=_require_string(raw["trigger_run_id"], "trigger_run_id"),
        trigger_outcome=_decode_failed_at(raw["trigger_outcome"]),
        failed_at_runs=tuple(
            _decode_failed_at_run(item)
            for item in _require_list(raw["failed_at_runs"], "failed_at_runs")
        ),
        completed_run_ids=_decode_identifier_tuple(raw["completed_run_ids"], "completed_run_ids"),
        completed_run_records=_decode_run_records(raw["completed_run_records"]),
        closing_runs=tuple(
            _decode_closing_run(item) for item in _require_list(raw["closing_runs"], "closing_runs")
        ),
        paused_runs=tuple(
            _decode_paused_run(item) for item in _require_list(raw["paused_runs"], "paused_runs")
        ),
        blocked_runs=tuple(
            _decode_blocked_run(item) for item in _require_list(raw["blocked_runs"], "blocked_runs")
        ),
        timed_out_runs=tuple(
            _decode_timed_out_run(item)
            for item in _require_list(raw["timed_out_runs"], "timed_out_runs")
        ),
        worker_exited_unsealed_runs=tuple(
            _decode_worker_exited_unsealed_run(item)
            for item in _require_list(
                raw["worker_exited_unsealed_runs"],
                "worker_exited_unsealed_runs",
            )
        ),
        non_resumable_completed_run_ids=_decode_identifier_tuple(
            raw["non_resumable_completed_run_ids"],
            "non_resumable_completed_run_ids",
        ),
        not_started_by_lane=tuple(
            _decode_not_started_suffix(item)
            for item in _require_list(raw["not_started_by_lane"], "not_started_by_lane")
        ),
        resume_permitted=_require_boolean(raw["resume_permitted"], "resume_permitted"),
        memory_audit_completed=_require_boolean(
            raw["memory_audit_completed"], "memory_audit_completed"
        ),
        summary_generated=_require_boolean(raw["summary_generated"], "summary_generated"),
        formal_score_generated=_require_boolean(
            raw["formal_score_generated"], "formal_score_generated"
        ),
    )


def _decode_resume_request(raw: dict[str, object]) -> ResumeAuthorizationRequest:
    _require_exact_fields(
        raw,
        {
            "schema_version",
            "workflow",
            "authorization_scope",
            "original_manifest_source",
            "paused_status_source",
            "completed_run_ids",
            "completed_run_records",
            "paused_runs",
            "remaining_by_lane",
            "previous_authorizations_consumed",
            "exact_authorization_required",
        },
        "resume authorization request",
    )
    if raw["schema_version"] != RESUME_AUTHORIZATION_REQUEST_SCHEMA_VERSION:
        raise ExperimentStatusWireError("resume authorization request schema_version is invalid")
    if raw["workflow"] != FORMAL_BENCHMARK_EXECUTION_WORKFLOW:
        raise ExperimentStatusWireError("resume authorization request workflow is invalid")
    if raw["authorization_scope"] != FORMAL_BENCHMARK_RESUME_SCOPE:
        raise ExperimentStatusWireError("resume authorization scope is invalid")
    return ResumeAuthorizationRequest(
        original_manifest_source=_decode_artifact_source(
            raw["original_manifest_source"], "original_manifest_source"
        ),
        paused_status_source=_decode_artifact_source(
            raw["paused_status_source"], "paused_status_source"
        ),
        completed_run_ids=_decode_identifier_tuple(raw["completed_run_ids"], "completed_run_ids"),
        completed_run_records=_decode_run_records(raw["completed_run_records"]),
        paused_runs=tuple(
            _decode_paused_run(item) for item in _require_list(raw["paused_runs"], "paused_runs")
        ),
        remaining_by_lane=tuple(
            _decode_resume_suffix(item)
            for item in _require_list(raw["remaining_by_lane"], "remaining_by_lane")
        ),
        previous_authorizations_consumed=_require_boolean(
            raw["previous_authorizations_consumed"],
            "previous_authorizations_consumed",
        ),
        exact_authorization_required=_require_boolean(
            raw["exact_authorization_required"],
            "exact_authorization_required",
        ),
    )


def _require_status_header(raw: dict[str, object], expected: str) -> None:
    if raw["schema_version"] != EXPERIMENT_STATUS_SCHEMA_VERSION:
        raise ExperimentStatusWireError("experiment status schema_version is invalid")
    if raw["workflow"] != FORMAL_BENCHMARK_EXECUTION_WORKFLOW:
        raise ExperimentStatusWireError("experiment status workflow is invalid")
    if raw["status"] != expected:
        raise ExperimentStatusWireError("experiment status discriminant is invalid")


def _artifact_source_payload(value: ArtifactSourceSeal) -> dict[str, object]:
    return {"sha256": value.sha256, "byte_count": value.byte_count}


def _records_source_payload(value: RunRecordSourceSeal) -> dict[str, object]:
    return {
        "sha256": value.sha256,
        "byte_count": value.byte_count,
        "record_count": value.record_count,
    }


def _run_records_payload(value: RunRecordsCommitment) -> dict[str, object]:
    return {
        "run_id": value.run_id,
        "lane_id": value.lane_id,
        "manifest_ordinal": value.manifest_ordinal,
        "records_source": _records_source_payload(value.source_seal),
        "records_relative_path": str(value.records_relative_path),
    }


def _failed_at_run_payload(value: FailedAtRunEvidence) -> dict[str, object]:
    return {
        "run_id": value.run_id,
        "lane_id": value.lane_id,
        "manifest_ordinal": value.manifest_ordinal,
        "outcome": _failed_at_payload(value.outcome),
    }


def _closing_run_payload(value: ClosingRunEvidence) -> dict[str, object]:
    return {
        "run_id": value.run_id,
        "lane_id": value.lane_id,
        "manifest_ordinal": value.manifest_ordinal,
        "requested_seam": value.requested_seam.value,
        "records_prefix": _records_source_payload(value.records_prefix),
    }


def _paused_run_payload(value: PausedRunEvidence) -> dict[str, object]:
    return {
        "run_id": value.run_id,
        "lane_id": value.lane_id,
        "manifest_ordinal": value.manifest_ordinal,
        "sealed_at_seam": value.sealed_at_seam.value,
        "records_source": _records_source_payload(value.records),
        "records_relative_path": str(value.records_relative_path),
        "state": value.state.value,
        "run_abort_recorded": value.run_abort_recorded,
        "failure_disposition_recorded": value.failure_disposition_recorded,
    }


def _blocked_run_payload(value: NonResumablePausedRunEvidence) -> dict[str, object]:
    return {
        "run_id": value.run_id,
        "lane_id": value.lane_id,
        "manifest_ordinal": value.manifest_ordinal,
        "sealed_at_seam": value.sealed_at_seam.value,
        "records_source": _records_source_payload(value.records),
        "records_relative_path": str(value.records_relative_path),
        "reason": value.reason.value,
        "state": value.state.value,
        "isolation_proven": value.isolation_proven,
        "resumable": value.resumable,
        "run_abort_recorded": value.run_abort_recorded,
        "failure_disposition_recorded": value.failure_disposition_recorded,
    }


def _timed_out_run_payload(value: PauseDrainTimedOutRunEvidence) -> dict[str, object]:
    records_source: dict[str, object] | None = None
    if value.records_state is InterruptedRecordsState.SEALED_BYTES:
        records_source = {
            "sha256": value.records_sha256,
            "byte_count": value.records_byte_count,
            "canonical_record_count": value.canonical_record_count,
        }
    return {
        "run_id": value.run_id,
        "lane_id": value.lane_id,
        "manifest_ordinal": value.manifest_ordinal,
        "records_state": value.records_state.value,
        "records_relative_path": str(value.records_relative_path),
        "records_source": records_source,
        "worker_stop_disposition": value.worker_stop_disposition.value,
        "reason": value.reason.value,
        "pause_requested": value.pause_requested,
        "worker_process_reaped": value.worker_process_reaped,
        "safe_lifecycle_seam_proven": value.safe_lifecycle_seam_proven,
        "credential_state_destroyed_proven": value.credential_state_destroyed_proven,
        "environment_closed_proven": value.environment_closed_proven,
        "isolation_proven": value.isolation_proven,
        "resumable": value.resumable,
        "run_abort_recorded": value.run_abort_recorded,
        "failure_disposition_recorded": value.failure_disposition_recorded,
    }


def _worker_exited_unsealed_run_payload(
    value: WorkerExitedUnsealedRunEvidence,
) -> dict[str, object]:
    records_source: dict[str, object] | None = None
    if value.records_state is InterruptedRecordsState.SEALED_BYTES:
        records_source = {
            "sha256": value.records_sha256,
            "byte_count": value.records_byte_count,
            "canonical_record_count": value.canonical_record_count,
        }
    return {
        "run_id": value.run_id,
        "lane_id": value.lane_id,
        "manifest_ordinal": value.manifest_ordinal,
        "records_state": value.records_state.value,
        "records_relative_path": str(value.records_relative_path),
        "records_source": records_source,
        "worker_exit_code": value.worker_exit_code,
        "reason": value.reason.value,
        "pause_requested": value.pause_requested,
        "worker_process_reaped": value.worker_process_reaped,
        "safe_lifecycle_seam_proven": value.safe_lifecycle_seam_proven,
        "credential_state_destroyed_proven": value.credential_state_destroyed_proven,
        "environment_closed_proven": value.environment_closed_proven,
        "isolation_proven": value.isolation_proven,
        "resumable": value.resumable,
        "run_abort_recorded": value.run_abort_recorded,
        "failure_disposition_recorded": value.failure_disposition_recorded,
    }


def _failed_at_payload(value: FailedAtEvidence) -> dict[str, object]:
    outcome = value.outcome
    if type(outcome) is Exhausted:
        outcome_payload: dict[str, object] = {
            "kind": "Exhausted",
            "max_attempts": outcome.max_attempts,
        }
    elif type(outcome) is MechanismFailed:
        outcome_payload = {"kind": "MechanismFailed", "phase": outcome.phase.value}
    elif type(outcome) is ProtocolFailedEvidence:
        outcome_payload = {
            "kind": "ProtocolFailed",
            "actor": outcome.actor.value,
        }
    else:  # pragma: no cover - model construction already excludes this path
        raise TypeError("FailedAt contains an unsupported CodingTask outcome")
    return {
        "kind": "FailedAt",
        "task_position": value.task_position,
        "outcome": outcome_payload,
    }


def _decode_artifact_source(value: object, label: str) -> ArtifactSourceSeal:
    raw = _require_mapping(value, label)
    _require_exact_fields(raw, {"sha256", "byte_count"}, label)
    return ArtifactSourceSeal(
        _require_string(raw["sha256"], f"{label}.sha256"),
        _require_positive_integer(raw["byte_count"], f"{label}.byte_count"),
    )


def _decode_records_source(value: object, label: str) -> RunRecordSourceSeal:
    raw = _require_mapping(value, label)
    _require_exact_fields(raw, {"sha256", "byte_count", "record_count"}, label)
    return RunRecordSourceSeal(
        _require_string(raw["sha256"], f"{label}.sha256"),
        _require_positive_integer(raw["byte_count"], f"{label}.byte_count"),
        _require_positive_integer(raw["record_count"], f"{label}.record_count"),
    )


def _decode_run_records(value: object) -> tuple[RunRecordsCommitment, ...]:
    return tuple(_decode_run_record(item) for item in _require_list(value, "completed_run_records"))


def _decode_run_record(value: object) -> RunRecordsCommitment:
    raw = _require_mapping(value, "completed run record")
    _require_exact_fields(
        raw,
        {
            "run_id",
            "lane_id",
            "manifest_ordinal",
            "records_source",
            "records_relative_path",
        },
        "completed run record",
    )
    return RunRecordsCommitment(
        run_id=_require_string(raw["run_id"], "run_id"),
        lane_id=_require_string(raw["lane_id"], "lane_id"),
        manifest_ordinal=_require_positive_integer(raw["manifest_ordinal"], "manifest_ordinal"),
        source_seal=_decode_records_source(raw["records_source"], "records_source"),
        records_relative_path=PurePosixPath(
            _require_string(raw["records_relative_path"], "records_relative_path")
        ),
    )


def _decode_failed_at_run(value: object) -> FailedAtRunEvidence:
    raw = _require_mapping(value, "FailedAt run")
    _require_exact_fields(
        raw,
        {"run_id", "lane_id", "manifest_ordinal", "outcome"},
        "FailedAt run",
    )
    return FailedAtRunEvidence(
        run_id=_require_string(raw["run_id"], "run_id"),
        lane_id=_require_string(raw["lane_id"], "lane_id"),
        manifest_ordinal=_require_positive_integer(raw["manifest_ordinal"], "manifest_ordinal"),
        outcome=_decode_failed_at(raw["outcome"]),
    )


def _decode_failed_at(value: object) -> FailedAtEvidence:
    raw = _require_mapping(value, "FailedAt")
    _require_exact_fields(raw, {"kind", "task_position", "outcome"}, "FailedAt")
    if raw["kind"] != "FailedAt":
        raise ExperimentStatusWireError("FailedAt kind is invalid")
    outcome_raw = _require_mapping(raw["outcome"], "CodingTask outcome")
    kind = outcome_raw.get("kind")
    if kind == "Exhausted":
        _require_exact_fields(
            outcome_raw,
            {"kind", "max_attempts"},
            "Exhausted outcome",
        )
        outcome = Exhausted(_require_positive_integer(outcome_raw["max_attempts"], "max_attempts"))
    elif kind == "MechanismFailed":
        _require_exact_fields(
            outcome_raw,
            {"kind", "phase"},
            "MechanismFailed outcome",
        )
        outcome = MechanismFailed(
            _require_enum(
                MechanismFailurePhase,
                outcome_raw["phase"],
                "mechanism failure phase",
            )
        )
    elif kind == "ProtocolFailed":
        _require_exact_fields(
            outcome_raw,
            {"kind", "actor"},
            "ProtocolFailed outcome",
        )
        outcome = ProtocolFailedEvidence(
            _require_enum(IncidentActor, outcome_raw["actor"], "protocol actor")
        )
    else:
        raise ExperimentStatusWireError("CodingTask outcome has an unexpected schema")
    return FailedAtEvidence(
        _require_positive_integer(raw["task_position"], "task_position"),
        outcome,
    )


def _decode_closing_run(value: object) -> ClosingRunEvidence:
    raw = _require_mapping(value, "closing run")
    _require_exact_fields(
        raw,
        {
            "run_id",
            "lane_id",
            "manifest_ordinal",
            "requested_seam",
            "records_prefix",
        },
        "closing run",
    )
    return ClosingRunEvidence(
        run_id=_require_string(raw["run_id"], "run_id"),
        lane_id=_require_string(raw["lane_id"], "lane_id"),
        manifest_ordinal=_require_positive_integer(raw["manifest_ordinal"], "manifest_ordinal"),
        requested_seam=_require_enum(
            PauseLifecycleSeam,
            raw["requested_seam"],
            "requested_seam",
        ),
        records_prefix=_decode_records_source(raw["records_prefix"], "records_prefix"),
    )


def _decode_paused_run(value: object) -> PausedRunEvidence:
    raw = _require_mapping(value, "paused run")
    _require_exact_fields(
        raw,
        {
            "run_id",
            "lane_id",
            "manifest_ordinal",
            "sealed_at_seam",
            "records_source",
            "records_relative_path",
            "state",
            "run_abort_recorded",
            "failure_disposition_recorded",
        },
        "paused run",
    )
    return PausedRunEvidence(
        run_id=_require_string(raw["run_id"], "run_id"),
        lane_id=_require_string(raw["lane_id"], "lane_id"),
        manifest_ordinal=_require_positive_integer(raw["manifest_ordinal"], "manifest_ordinal"),
        sealed_at_seam=_require_enum(
            PauseLifecycleSeam,
            raw["sealed_at_seam"],
            "sealed_at_seam",
        ),
        records=_decode_records_source(raw["records_source"], "records_source"),
        records_relative_path=PurePosixPath(
            _require_string(raw["records_relative_path"], "records_relative_path")
        ),
        state=_require_enum(PausedRunState, raw["state"], "paused run state"),
        run_abort_recorded=_require_boolean(raw["run_abort_recorded"], "run_abort_recorded"),
        failure_disposition_recorded=_require_boolean(
            raw["failure_disposition_recorded"],
            "failure_disposition_recorded",
        ),
    )


def _decode_blocked_run(value: object) -> NonResumablePausedRunEvidence:
    raw = _require_mapping(value, "blocked run")
    _require_exact_fields(
        raw,
        {
            "run_id",
            "lane_id",
            "manifest_ordinal",
            "sealed_at_seam",
            "records_source",
            "records_relative_path",
            "reason",
            "state",
            "isolation_proven",
            "resumable",
            "run_abort_recorded",
            "failure_disposition_recorded",
        },
        "blocked run",
    )
    return NonResumablePausedRunEvidence(
        run_id=_require_string(raw["run_id"], "run_id"),
        lane_id=_require_string(raw["lane_id"], "lane_id"),
        manifest_ordinal=_require_positive_integer(raw["manifest_ordinal"], "manifest_ordinal"),
        sealed_at_seam=_require_enum(
            PauseLifecycleSeam,
            raw["sealed_at_seam"],
            "sealed_at_seam",
        ),
        records=_decode_records_source(raw["records_source"], "records_source"),
        records_relative_path=PurePosixPath(
            _require_string(raw["records_relative_path"], "records_relative_path")
        ),
        reason=_require_enum(PauseBlockReason, raw["reason"], "pause block reason"),
        state=_require_enum(PausedRunState, raw["state"], "blocked run state"),
        isolation_proven=_require_boolean(raw["isolation_proven"], "isolation_proven"),
        resumable=_require_boolean(raw["resumable"], "resumable"),
        run_abort_recorded=_require_boolean(raw["run_abort_recorded"], "run_abort_recorded"),
        failure_disposition_recorded=_require_boolean(
            raw["failure_disposition_recorded"],
            "failure_disposition_recorded",
        ),
    )


def _decode_timed_out_run(value: object) -> PauseDrainTimedOutRunEvidence:
    raw = _require_mapping(value, "pause drain timed-out run")
    _require_exact_fields(
        raw,
        {
            "run_id",
            "lane_id",
            "manifest_ordinal",
            "records_state",
            "records_relative_path",
            "records_source",
            "worker_stop_disposition",
            "reason",
            "pause_requested",
            "worker_process_reaped",
            "safe_lifecycle_seam_proven",
            "credential_state_destroyed_proven",
            "environment_closed_proven",
            "isolation_proven",
            "resumable",
            "run_abort_recorded",
            "failure_disposition_recorded",
        },
        "pause drain timed-out run",
    )
    records_state = _require_enum(
        InterruptedRecordsState,
        raw["records_state"],
        "interrupted records state",
    )
    records_source = raw["records_source"]
    records_sha256: str | None = None
    records_byte_count: int | None = None
    canonical_record_count: int | None = None
    if records_state is InterruptedRecordsState.SEALED_BYTES:
        source = _require_mapping(records_source, "interrupted records source")
        _require_exact_fields(
            source,
            {"sha256", "byte_count", "canonical_record_count"},
            "interrupted records source",
        )
        records_sha256 = _require_string(source["sha256"], "records_sha256")
        records_byte_count = _require_non_negative_integer(
            source["byte_count"], "records_byte_count"
        )
        count = source["canonical_record_count"]
        canonical_record_count = (
            None
            if count is None
            else _require_non_negative_integer(count, "canonical_record_count")
        )
    elif records_source is not None:
        raise ExperimentStatusWireError(
            "unavailable interrupted records cannot contain records_source"
        )
    return PauseDrainTimedOutRunEvidence(
        run_id=_require_string(raw["run_id"], "run_id"),
        lane_id=_require_string(raw["lane_id"], "lane_id"),
        manifest_ordinal=_require_positive_integer(raw["manifest_ordinal"], "manifest_ordinal"),
        records_state=records_state,
        records_relative_path=PurePosixPath(
            _require_string(raw["records_relative_path"], "records_relative_path")
        ),
        records_sha256=records_sha256,
        records_byte_count=records_byte_count,
        canonical_record_count=canonical_record_count,
        worker_stop_disposition=_require_enum(
            WorkerStopDisposition,
            raw["worker_stop_disposition"],
            "worker stop disposition",
        ),
        reason=_require_enum(PauseBlockReason, raw["reason"], "pause block reason"),
        pause_requested=_require_boolean(raw["pause_requested"], "pause_requested"),
        worker_process_reaped=_require_boolean(
            raw["worker_process_reaped"], "worker_process_reaped"
        ),
        safe_lifecycle_seam_proven=_require_boolean(
            raw["safe_lifecycle_seam_proven"], "safe_lifecycle_seam_proven"
        ),
        credential_state_destroyed_proven=_require_boolean(
            raw["credential_state_destroyed_proven"],
            "credential_state_destroyed_proven",
        ),
        environment_closed_proven=_require_boolean(
            raw["environment_closed_proven"], "environment_closed_proven"
        ),
        isolation_proven=_require_boolean(raw["isolation_proven"], "isolation_proven"),
        resumable=_require_boolean(raw["resumable"], "resumable"),
        run_abort_recorded=_require_boolean(
            raw["run_abort_recorded"], "run_abort_recorded"
        ),
        failure_disposition_recorded=_require_boolean(
            raw["failure_disposition_recorded"], "failure_disposition_recorded"
        ),
    )


def _decode_worker_exited_unsealed_run(
    value: object,
) -> WorkerExitedUnsealedRunEvidence:
    raw = _require_mapping(value, "worker exited unsealed run")
    _require_exact_fields(
        raw,
        {
            "run_id",
            "lane_id",
            "manifest_ordinal",
            "records_state",
            "records_relative_path",
            "records_source",
            "worker_exit_code",
            "reason",
            "pause_requested",
            "worker_process_reaped",
            "safe_lifecycle_seam_proven",
            "credential_state_destroyed_proven",
            "environment_closed_proven",
            "isolation_proven",
            "resumable",
            "run_abort_recorded",
            "failure_disposition_recorded",
        },
        "worker exited unsealed run",
    )
    records_state = _require_enum(
        InterruptedRecordsState,
        raw["records_state"],
        "unsealed worker records state",
    )
    records_source = raw["records_source"]
    records_sha256: str | None = None
    records_byte_count: int | None = None
    canonical_record_count: int | None = None
    if records_state is InterruptedRecordsState.SEALED_BYTES:
        source = _require_mapping(records_source, "unsealed worker records source")
        _require_exact_fields(
            source,
            {"sha256", "byte_count", "canonical_record_count"},
            "unsealed worker records source",
        )
        records_sha256 = _require_string(source["sha256"], "records_sha256")
        records_byte_count = _require_non_negative_integer(
            source["byte_count"],
            "records_byte_count",
        )
        count = source["canonical_record_count"]
        canonical_record_count = (
            None
            if count is None
            else _require_non_negative_integer(count, "canonical_record_count")
        )
    elif records_source is not None:
        raise ExperimentStatusWireError(
            "unavailable unsealed worker records cannot contain records_source"
        )
    return WorkerExitedUnsealedRunEvidence(
        run_id=_require_string(raw["run_id"], "run_id"),
        lane_id=_require_string(raw["lane_id"], "lane_id"),
        manifest_ordinal=_require_positive_integer(
            raw["manifest_ordinal"],
            "manifest_ordinal",
        ),
        records_state=records_state,
        records_relative_path=PurePosixPath(
            _require_string(raw["records_relative_path"], "records_relative_path")
        ),
        records_sha256=records_sha256,
        records_byte_count=records_byte_count,
        canonical_record_count=canonical_record_count,
        worker_exit_code=_require_integer(raw["worker_exit_code"], "worker_exit_code"),
        reason=_require_enum(PauseBlockReason, raw["reason"], "pause block reason"),
        pause_requested=_require_boolean(raw["pause_requested"], "pause_requested"),
        worker_process_reaped=_require_boolean(
            raw["worker_process_reaped"],
            "worker_process_reaped",
        ),
        safe_lifecycle_seam_proven=_require_boolean(
            raw["safe_lifecycle_seam_proven"],
            "safe_lifecycle_seam_proven",
        ),
        credential_state_destroyed_proven=_require_boolean(
            raw["credential_state_destroyed_proven"],
            "credential_state_destroyed_proven",
        ),
        environment_closed_proven=_require_boolean(
            raw["environment_closed_proven"],
            "environment_closed_proven",
        ),
        isolation_proven=_require_boolean(raw["isolation_proven"], "isolation_proven"),
        resumable=_require_boolean(raw["resumable"], "resumable"),
        run_abort_recorded=_require_boolean(
            raw["run_abort_recorded"],
            "run_abort_recorded",
        ),
        failure_disposition_recorded=_require_boolean(
            raw["failure_disposition_recorded"],
            "failure_disposition_recorded",
        ),
    )


def _decode_not_started_suffix(value: object) -> LaneNotStartedSuffix:
    raw = _require_mapping(value, "NotStarted lane suffix")
    _require_exact_fields(raw, {"lane_id", "run_ids"}, "NotStarted lane suffix")
    return LaneNotStartedSuffix(
        lane_id=_require_string(raw["lane_id"], "lane_id"),
        run_ids=_decode_identifier_tuple(raw["run_ids"], "run_ids"),
    )


def _decode_resume_suffix(value: object) -> LaneResumeSuffix:
    raw = _require_mapping(value, "resume lane suffix")
    _require_exact_fields(
        raw,
        {"lane_id", "paused_run_id", "not_started_run_ids"},
        "resume lane suffix",
    )
    paused_run_id = raw["paused_run_id"]
    if paused_run_id is not None:
        paused_run_id = _require_string(paused_run_id, "paused_run_id")
    return LaneResumeSuffix(
        lane_id=_require_string(raw["lane_id"], "lane_id"),
        paused_run_id=paused_run_id,
        not_started_run_ids=_decode_identifier_tuple(
            raw["not_started_run_ids"], "not_started_run_ids"
        ),
    )


def _decode_identifier_tuple(value: object, label: str) -> tuple[str, ...]:
    return tuple(_require_string(item, label) for item in _require_list(value, label))


def _source_seal(value: bytes, label: str) -> ArtifactSourceSeal:
    if type(value) is not bytes or not value:
        raise ExperimentStatusWireError(f"{label} must be non-empty exact bytes")
    return ArtifactSourceSeal(hashlib.sha256(value).hexdigest(), len(value))


def _canonical_bytes(value: object) -> bytes:
    return json.dumps(
        value,
        allow_nan=False,
        ensure_ascii=True,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")


@dataclass(frozen=True)
class _ArtifactFileIdentity:
    device: int
    inode: int
    file_type: int
    mode: int
    owner: int
    link_count: int
    size: int
    modified_at_ns: int
    changed_at_ns: int

    @classmethod
    def from_metadata(cls, metadata: os.stat_result) -> _ArtifactFileIdentity:
        return cls(
            device=metadata.st_dev,
            inode=metadata.st_ino,
            file_type=stat.S_IFMT(metadata.st_mode),
            mode=stat.S_IMODE(metadata.st_mode),
            owner=metadata.st_uid,
            link_count=metadata.st_nlink,
            size=metadata.st_size,
            modified_at_ns=metadata.st_mtime_ns,
            changed_at_ns=metadata.st_ctime_ns,
        )


@dataclass(frozen=True)
class _ArtifactDirectoryIdentity:
    device: int
    inode: int
    file_type: int
    mode: int
    owner: int

    @classmethod
    def from_metadata(cls, metadata: os.stat_result) -> _ArtifactDirectoryIdentity:
        return cls(
            device=metadata.st_dev,
            inode=metadata.st_ino,
            file_type=stat.S_IFMT(metadata.st_mode),
            mode=stat.S_IMODE(metadata.st_mode),
            owner=metadata.st_uid,
        )


@dataclass(frozen=True)
class _PinnedArtifactDirectory:
    descriptor: int
    identity: _ArtifactDirectoryIdentity
    entry_name: str | None


@dataclass(frozen=True)
class CanonicalArtifactIdentity:
    """Exact file and ancestor authority observed during one rooted read."""

    directories: tuple[_ArtifactDirectoryIdentity, ...]
    file: _ArtifactFileIdentity


def _write_canonical_artifact(
    destination: os.PathLike[str],
    encoded: bytes,
    label: str,
) -> None:
    if type(encoded) is not bytes or not 0 < len(encoded) <= _MAX_CANONICAL_ARTIFACT_BYTES:
        raise ExperimentStatusWireError(f"{label} must be non-empty and bounded to 1 MiB")
    path = _require_artifact_path(destination, label)
    no_follow = getattr(os, "O_NOFOLLOW", None)
    if no_follow is None or getattr(os, "O_DIRECTORY", None) is None:
        raise ExperimentStatusWireError(f"{label} persistence requires O_NOFOLLOW and O_DIRECTORY")
    directories: tuple[_PinnedArtifactDirectory, ...] = ()
    descriptor: int | None = None
    staging_name: str | None = None
    published = False
    try:
        directories = _open_pinned_directory_chain(
            path.parent,
            label=label,
        )
        parent_descriptor = directories[-1].descriptor
        staging_name = f".{path.name}.{uuid.uuid4().hex}.tmp"
        descriptor = os.open(
            staging_name,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | no_follow,
            0o600,
            dir_fd=parent_descriptor,
        )
        os.fchmod(descriptor, 0o600)
        _write_all(descriptor, encoded)
        os.fsync(descriptor)
        staging_identity = _ArtifactFileIdentity.from_metadata(os.fstat(descriptor))
        staging_path_identity = _ArtifactFileIdentity.from_metadata(
            os.stat(staging_name, dir_fd=parent_descriptor, follow_symlinks=False)
        )
        if (
            staging_identity != staging_path_identity
            or staging_identity.file_type != stat.S_IFREG
            or staging_identity.owner != os.geteuid()
            or staging_identity.mode != 0o600
            or staging_identity.link_count != 1
            or staging_identity.size != len(encoded)
        ):
            raise ExperimentStatusWireError(f"{label} identity changed while sealing")
        _atomic_rename_noreplace(
            parent_descriptor,
            staging_name,
            path.name,
        )
        published = True
        identity = _ArtifactFileIdentity.from_metadata(os.fstat(descriptor))
        path_identity = _ArtifactFileIdentity.from_metadata(
            os.stat(path.name, dir_fd=parent_descriptor, follow_symlinks=False)
        )
        if identity != path_identity or identity.link_count != 1:
            raise ExperimentStatusWireError(f"{label} identity changed while publishing")
        os.fsync(parent_descriptor)
        _require_pinned_directory_chain(directories, label=label)
    except FileExistsError:
        raise
    except ExperimentStatusWireError:
        raise
    except OSError as error:
        raise ExperimentStatusWireError(
            f"{label} could not be exclusively created and fsynced"
        ) from error
    finally:
        if directories and staging_name is not None and not published:
            try:
                os.unlink(staging_name, dir_fd=directories[-1].descriptor)
            except FileNotFoundError:
                pass
        if descriptor is not None:
            os.close(descriptor)
        _close_pinned_directory_chain(directories)


def _read_stable_canonical_artifact(
    source: os.PathLike[str],
    label: str,
) -> bytes:
    path = _require_artifact_path(source, label)
    encoded, _ = _read_stable_canonical_path(path, label)
    return encoded


def _read_rooted_stable_canonical_artifact(
    artifact_root: Path,
    relative_path: PurePosixPath,
    label: str,
) -> tuple[bytes, CanonicalArtifactIdentity]:
    if not isinstance(artifact_root, Path):
        raise TypeError("artifact_root must be a Path")
    if type(relative_path) is not PurePosixPath or (
        relative_path.is_absolute()
        or not relative_path.parts
        or any(part in ("", ".", "..") for part in relative_path.parts)
    ):
        raise TypeError(f"{label} relative path must stay below artifact_root")
    root = Path(os.path.abspath(os.fspath(artifact_root)))
    path = root.joinpath(*relative_path.parts)
    try:
        if path.relative_to(root) != Path(*relative_path.parts):
            raise ValueError
    except ValueError as error:
        raise ExperimentStatusWireError(f"{label} path escaped artifact_root") from error
    return _read_stable_canonical_path(path, label)


def _read_stable_canonical_path(
    path: Path,
    label: str,
) -> tuple[bytes, CanonicalArtifactIdentity]:
    no_follow = getattr(os, "O_NOFOLLOW", None)
    if no_follow is None or getattr(os, "O_DIRECTORY", None) is None:
        raise ExperimentStatusWireError(f"{label} loading requires O_NOFOLLOW and O_DIRECTORY")
    directories: tuple[_PinnedArtifactDirectory, ...] = ()
    descriptor: int | None = None
    try:
        directories = _open_pinned_directory_chain(
            path.parent,
            label=label,
        )
        parent_descriptor = directories[-1].descriptor
        before = os.stat(path.name, dir_fd=parent_descriptor, follow_symlinks=False)
        if stat.S_ISLNK(before.st_mode):
            raise ExperimentStatusWireError(f"{label} must not be a symbolic link")
        if not stat.S_ISREG(before.st_mode):
            raise ExperimentStatusWireError(f"{label} must be a regular file")
        expected = _ArtifactFileIdentity.from_metadata(before)
        _validate_read_identity(expected, label)
        descriptor = os.open(
            path.name,
            os.O_RDONLY | no_follow,
            dir_fd=parent_descriptor,
        )
        if _ArtifactFileIdentity.from_metadata(os.fstat(descriptor)) != expected:
            raise ExperimentStatusWireError(f"{label} identity changed while opening")
        encoded = _read_all(descriptor)
        after_descriptor = _ArtifactFileIdentity.from_metadata(os.fstat(descriptor))
        after_path = _ArtifactFileIdentity.from_metadata(
            os.stat(path.name, dir_fd=parent_descriptor, follow_symlinks=False)
        )
        if after_descriptor != expected or after_path != expected:
            raise ExperimentStatusWireError(f"{label} identity changed during read")
        _require_pinned_directory_chain(directories, label=label)
        return encoded, CanonicalArtifactIdentity(
            directories=tuple(directory.identity for directory in directories),
            file=expected,
        )
    except ExperimentStatusWireError:
        raise
    except OSError as error:
        raise ExperimentStatusWireError(
            f"{label} could not be read as a stable regular file"
        ) from error
    finally:
        if descriptor is not None:
            os.close(descriptor)
        _close_pinned_directory_chain(directories)


def _validate_read_identity(identity: _ArtifactFileIdentity, label: str) -> None:
    if identity.owner != os.geteuid():
        raise ExperimentStatusWireError(f"{label} must be owned by the current user")
    if identity.mode & 0o077:
        raise ExperimentStatusWireError(f"{label} must not be accessible by group or other users")
    if identity.link_count != 1:
        raise ExperimentStatusWireError(f"{label} must not have hard-link aliases")
    if not 0 < identity.size <= _MAX_CANONICAL_ARTIFACT_BYTES:
        raise ExperimentStatusWireError(f"{label} must be non-empty bounded bytes")


def _open_pinned_directory_chain(
    directory: Path,
    *,
    label: str,
) -> tuple[_PinnedArtifactDirectory, ...]:
    """Open every absolute path component without following symbolic links."""

    absolute = Path(os.path.abspath(os.fspath(directory)))
    no_follow = getattr(os, "O_NOFOLLOW", None)
    directory_flag = getattr(os, "O_DIRECTORY", None)
    if no_follow is None or directory_flag is None:
        raise ExperimentStatusWireError(f"{label} requires safe directory open flags")
    flags = os.O_RDONLY | directory_flag | no_follow | getattr(os, "O_CLOEXEC", 0)
    opened: list[_PinnedArtifactDirectory] = []
    try:
        root_descriptor = os.open(absolute.anchor, flags)
        root_identity = _ArtifactDirectoryIdentity.from_metadata(os.fstat(root_descriptor))
        _validate_artifact_directory_identity(root_identity, label)
        opened.append(
            _PinnedArtifactDirectory(
                descriptor=root_descriptor,
                identity=root_identity,
                entry_name=None,
            )
        )
        for part in absolute.parts[1:]:
            parent_descriptor = opened[-1].descriptor
            before = os.stat(part, dir_fd=parent_descriptor, follow_symlinks=False)
            if stat.S_ISLNK(before.st_mode):
                raise ExperimentStatusWireError(
                    f"{label} ancestor must not be a symbolic link"
                )
            identity = _ArtifactDirectoryIdentity.from_metadata(before)
            _validate_artifact_directory_identity(identity, label)
            descriptor = os.open(part, flags, dir_fd=parent_descriptor)
            if _ArtifactDirectoryIdentity.from_metadata(os.fstat(descriptor)) != identity:
                os.close(descriptor)
                raise ExperimentStatusWireError(
                    f"{label} ancestor identity changed while opening"
                )
            opened.append(
                _PinnedArtifactDirectory(
                    descriptor=descriptor,
                    identity=identity,
                    entry_name=part,
                )
            )
        return tuple(opened)
    except ExperimentStatusWireError:
        _close_pinned_directory_chain(tuple(opened))
        raise
    except OSError as error:
        _close_pinned_directory_chain(tuple(opened))
        raise ExperimentStatusWireError(
            f"{label} ancestor chain could not be safely opened"
        ) from error


def _require_pinned_directory_chain(
    directories: tuple[_PinnedArtifactDirectory, ...],
    *,
    label: str,
) -> None:
    if not directories:
        raise ExperimentStatusWireError(f"{label} ancestor chain is empty")
    for index, directory in enumerate(directories):
        if _ArtifactDirectoryIdentity.from_metadata(os.fstat(directory.descriptor)) != (
            directory.identity
        ):
            raise ExperimentStatusWireError(f"{label} ancestor identity changed")
        if index == 0:
            continue
        assert directory.entry_name is not None
        try:
            path_identity = _ArtifactDirectoryIdentity.from_metadata(
                os.stat(
                    directory.entry_name,
                    dir_fd=directories[index - 1].descriptor,
                    follow_symlinks=False,
                )
            )
        except OSError as error:
            raise ExperimentStatusWireError(f"{label} ancestor binding changed") from error
        if path_identity != directory.identity:
            raise ExperimentStatusWireError(f"{label} ancestor binding changed")


def _validate_artifact_directory_identity(
    identity: _ArtifactDirectoryIdentity,
    label: str,
) -> None:
    if identity.file_type != stat.S_IFDIR:
        raise ExperimentStatusWireError(f"{label} ancestor must be a directory")


def _close_pinned_directory_chain(
    directories: tuple[_PinnedArtifactDirectory, ...],
) -> None:
    for directory in reversed(directories):
        os.close(directory.descriptor)


def _atomic_rename_noreplace(
    directory_descriptor: int,
    source_name: str,
    destination_name: str,
) -> None:
    """Atomically publish a complete same-directory staging file without replacement."""

    library = ctypes.CDLL(None, use_errno=True)
    source = os.fsencode(source_name)
    destination = os.fsencode(destination_name)
    if sys.platform == "darwin":
        operation = getattr(library, "renameatx_np", None)
        flag = 0x00000004  # RENAME_EXCL
    elif sys.platform.startswith("linux"):
        operation = getattr(library, "renameat2", None)
        flag = 0x00000001  # RENAME_NOREPLACE
    else:
        operation = None
        flag = 0
    if operation is None:
        raise ExperimentStatusWireError(
            "canonical artifact publication requires atomic no-replace rename support"
        )
    operation.argtypes = (
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_uint,
    )
    operation.restype = ctypes.c_int
    if operation(
        directory_descriptor,
        source,
        directory_descriptor,
        destination,
        flag,
    ) == 0:
        return
    error_number = ctypes.get_errno()
    if error_number == errno.EEXIST:
        raise FileExistsError(error_number, os.strerror(error_number), destination_name)
    raise OSError(error_number, os.strerror(error_number), destination_name)


def _require_artifact_path(value: os.PathLike[str], label: str) -> Path:
    if not isinstance(value, Path) or value.name in ("", ".", ".."):
        raise TypeError(f"{label} path must be a concrete Path")
    return value


def _write_all(descriptor: int, value: bytes) -> None:
    offset = 0
    while offset < len(value):
        written = os.write(descriptor, value[offset:])
        if written <= 0:
            raise OSError("artifact write made no progress")
        offset += written


def _read_all(descriptor: int) -> bytes:
    chunks: list[bytes] = []
    observed = 0
    while True:
        remaining = _MAX_CANONICAL_ARTIFACT_BYTES + 1 - observed
        chunk = os.read(descriptor, min(64 * 1024, remaining))
        if not chunk:
            return b"".join(chunks)
        chunks.append(chunk)
        observed += len(chunk)
        if observed > _MAX_CANONICAL_ARTIFACT_BYTES:
            raise ExperimentStatusWireError("canonical artifact must be bounded to 1 MiB")


def _strict_canonical_json(value: bytes) -> dict[str, object]:
    if type(value) is not bytes or not value:
        raise ExperimentStatusWireError("canonical artifact must be non-empty bounded bytes")
    if len(value) > _MAX_CANONICAL_ARTIFACT_BYTES:
        raise ExperimentStatusWireError("canonical artifact must be bounded to 1 MiB")
    try:
        decoded = json.loads(
            value.decode("utf-8"),
            object_pairs_hook=_unique_json_object,
            parse_constant=_reject_json_constant,
        )
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as error:
        raise ExperimentStatusWireError("canonical artifact JSON is invalid") from error
    return _require_mapping(decoded, "artifact")


def _unique_json_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON object key")
        result[key] = value
    return result


def _reject_json_constant(value: str) -> None:
    raise ValueError(f"invalid JSON constant: {value}")


def _require_exact_fields(
    value: dict[str, object],
    fields: set[str],
    label: str,
) -> None:
    if set(value) != fields:
        raise ExperimentStatusWireError(f"{label} has an unexpected schema")


def _require_mapping(value: object, label: str) -> dict[str, object]:
    if type(value) is not dict or any(type(key) is not str for key in value):
        raise ExperimentStatusWireError(f"{label} must be an object")
    return value


def _require_list(value: object, label: str) -> list[object]:
    if type(value) is not list:
        raise ExperimentStatusWireError(f"{label} must be a list")
    return value


def _require_string(value: object, label: str) -> str:
    if type(value) is not str or not value:
        raise ExperimentStatusWireError(f"{label} must be a non-empty string")
    return value


def _require_boolean(value: object, label: str) -> bool:
    if type(value) is not bool:
        raise ExperimentStatusWireError(f"{label} must be a bool")
    return value


def _require_positive_integer(value: object, label: str) -> int:
    if type(value) is not int or value <= 0:
        raise ExperimentStatusWireError(f"{label} must be a positive integer")
    return value


def _require_integer(value: object, label: str) -> int:
    if type(value) is not int:
        raise ExperimentStatusWireError(f"{label} must be an integer")
    return value


def _require_non_negative_integer(value: object, label: str) -> int:
    if type(value) is not int or value < 0:
        raise ExperimentStatusWireError(f"{label} must be a non-negative integer")
    return value


def _require_enum(enum_type: type[Any], value: object, label: str) -> Any:
    if type(value) is not str:
        raise ExperimentStatusWireError(f"{label} must be a string enum value")
    try:
        return enum_type(value)
    except ValueError:
        raise ExperimentStatusWireError(f"{label} is invalid") from None
