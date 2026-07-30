"""Typed status and resume evidence for formal benchmark execution.

These models live above BenchmarkRun lifecycle outcomes.  In particular, a
neutral experiment pause does not manufacture a RunAbort or an invalid run
disposition for a peer lane that stopped at a safe lifecycle seam.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import Enum
from pathlib import PurePosixPath
from typing import Literal, Protocol, TypeAlias, TypeVar

from agent_memory_lab.models.execution import OpenAgentPhaseRequest
from agent_memory_lab.models.memory import validate_stable_identifier
from agent_memory_lab.models.metrics import RunRecordSourceSeal
from agent_memory_lab.models.outcomes import (
    Exhausted,
    FailedAt,
    IncidentActor,
    MechanismFailed,
    ProtocolFailed,
)


class PauseSignal(Protocol):
    """Process-safe scheduler signal observed only by host execution code."""

    def is_set(self) -> bool:
        ...


class ExperimentPauseGate(PauseSignal, Protocol):
    """Shared gate that reserves lifecycle starts without locking their I/O."""

    def set(self) -> None:
        ...

    def wait(self, timeout: float | None = None) -> bool:
        ...

    def begin_unless_paused(self, begin: Callable[[], object]) -> tuple[bool, object | None]:
        ...


_StartedValue = TypeVar("_StartedValue")


def pause_is_requested(signal: PauseSignal | None) -> bool:
    """Read a scheduler pause signal without leaking it into frozen run models."""

    if signal is None:
        return False
    is_set = getattr(signal, "is_set", None)
    if not callable(is_set):
        raise TypeError("pause_signal must expose callable is_set()")
    requested = is_set()
    if type(requested) is not bool:
        raise TypeError("pause_signal.is_set() must return an exact bool")
    return requested


def begin_unless_paused(
    signal: PauseSignal | None,
    begin: Callable[[], _StartedValue],
) -> tuple[bool, _StartedValue | None]:
    """Reserve a start seam atomically, then perform its lifecycle work unlocked."""

    if not callable(begin):
        raise TypeError("begin must be callable")
    if signal is None:
        return True, begin()
    atomic_begin = getattr(signal, "begin_unless_paused", None)
    if callable(atomic_begin):
        started, value = atomic_begin(begin)
        if type(started) is not bool:
            raise TypeError("pause gate begin result must contain an exact bool")
        return started, value
    if pause_is_requested(signal):
        return False, None
    return True, begin()


@dataclass(frozen=True)
class PausableOpenAgentPhaseRequest(OpenAgentPhaseRequest):
    """Host-only Agent request carrying cooperative scheduler control state."""

    pause_signal: PauseSignal = field(repr=False, compare=False)

    def __post_init__(self) -> None:
        super().__post_init__()
        if not callable(getattr(self.pause_signal, "is_set", None)):
            raise ValueError("pause_signal must expose callable is_set()")


class PauseLifecycleSeam(str, Enum):
    """A lifecycle point after which no new benchmark work has started."""

    BEFORE_CODING_TASK = "before_coding_task"
    BEFORE_ATTEMPT = "before_attempt"
    AGENT_PHASE_CLOSE = "agent_phase_close"
    AFTER_AGENT_PHASE = "after_agent_phase"
    AFTER_ATTEMPT = "after_attempt"
    BENCHMARK_RUN_TERMINAL = "benchmark_run_terminal"


class PausedRunState(str, Enum):
    """The only current terminal state for a started peer stopped by pause."""

    NEUTRAL_PARTIAL = "neutral_partial"


class PauseBlockReason(str, Enum):
    """Closed reasons why a neutral partial experiment cannot be resumed."""

    PEER_PAUSE_ISOLATION_UNPROVEN = "peer_pause_isolation_unproven"
    COMPLETED_RUN_ISOLATION_UNPROVEN = "completed_run_isolation_unproven"
    PAUSE_DRAIN_DEADLINE_EXCEEDED = "pause_drain_deadline_exceeded"
    WORKER_EXITED_WITHOUT_SEALED_EVIDENCE = "worker_exited_without_sealed_evidence"


class InterruptedRecordsState(str, Enum):
    """What could be proven about a force-stopped run's durable journal."""

    SEALED_BYTES = "sealed_bytes"
    MISSING = "missing"
    UNSAFE_OR_UNSTABLE = "unsafe_or_unstable"


class WorkerStopDisposition(str, Enum):
    """Bounded host action used to reap a non-cooperative lane worker."""

    ALREADY_EXITED = "already_exited"
    TERMINATED = "terminated"
    KILLED = "killed"


@dataclass(frozen=True)
class ArtifactSourceSeal:
    """Exact-byte binding for a canonical manifest or status artifact."""

    sha256: str
    byte_count: int

    def __post_init__(self) -> None:
        _validate_sha256("sha256", self.sha256)
        _validate_positive("byte_count", self.byte_count)


@dataclass(frozen=True)
class ProtocolFailedEvidence:
    """Allowlisted public projection of a protocol failure without its raw reason."""

    actor: IncidentActor

    def __post_init__(self) -> None:
        if type(self.actor) is not IncidentActor or self.actor not in {
            IncidentActor.CANDIDATE,
            IncidentActor.MECHANISM,
            IncidentActor.UNKNOWN,
        }:
            raise ValueError(
                "ProtocolFailedEvidence actor must be candidate, mechanism, or unknown"
            )


PublicTerminalFailure: TypeAlias = Exhausted | MechanismFailed | ProtocolFailedEvidence


@dataclass(frozen=True)
class FailedAtEvidence:
    """Bounded status-safe projection of a raw ``FailedAt`` outcome."""

    task_position: int
    outcome: PublicTerminalFailure

    def __post_init__(self) -> None:
        _validate_positive("task_position", self.task_position)
        if type(self.outcome) not in {
            Exhausted,
            MechanismFailed,
            ProtocolFailedEvidence,
        }:
            raise ValueError("FailedAtEvidence requires an allowlisted terminal outcome")


def project_failed_at_evidence(value: FailedAt) -> FailedAtEvidence:
    """Remove arbitrary failure detail before experiment-control persistence."""

    if type(value) is not FailedAt:
        raise TypeError("value must be an exact FailedAt")
    outcome = value.outcome
    if type(outcome) is ProtocolFailed:
        projected: PublicTerminalFailure = ProtocolFailedEvidence(outcome.actor)
    elif type(outcome) in {Exhausted, MechanismFailed}:
        projected = outcome
    else:  # pragma: no cover - FailedAt construction excludes this path
        raise TypeError("FailedAt contains an unsupported terminal outcome")
    return FailedAtEvidence(value.task_position, projected)


@dataclass(frozen=True)
class RunRecordsCommitment:
    """Manifest identity and exact current records.jsonl source commitment."""

    run_id: str
    lane_id: str
    manifest_ordinal: int
    source_seal: RunRecordSourceSeal
    records_relative_path: PurePosixPath

    def __post_init__(self) -> None:
        _validate_identifier("run_id", self.run_id)
        _validate_identifier("lane_id", self.lane_id)
        _validate_positive("manifest_ordinal", self.manifest_ordinal)
        if type(self.source_seal) is not RunRecordSourceSeal:
            raise ValueError("source_seal must be a RunRecordSourceSeal")
        if type(self.records_relative_path) is not PurePosixPath:
            raise ValueError("records_relative_path must be an exact PurePosixPath")
        if self.records_relative_path != PurePosixPath(
            "runs",
            self.run_id,
            "records",
            "records.jsonl",
        ):
            raise ValueError(
                "completed records_relative_path must be canonical "
                "runs/<run-id>/records/records.jsonl"
            )


@dataclass(frozen=True)
class FailedAtRunEvidence:
    """One concurrently observed FailedAt result eligible to trigger pause."""

    run_id: str
    lane_id: str
    manifest_ordinal: int
    outcome: FailedAtEvidence

    def __post_init__(self) -> None:
        _validate_identifier("run_id", self.run_id)
        _validate_identifier("lane_id", self.lane_id)
        _validate_positive("manifest_ordinal", self.manifest_ordinal)
        if type(self.outcome) is not FailedAtEvidence:
            raise ValueError("outcome must be an exact FailedAtEvidence")


@dataclass(frozen=True)
class ClosingRunEvidence:
    """Immutable trigger-time snapshot of a peer lane entering pause close."""

    run_id: str
    lane_id: str
    manifest_ordinal: int
    requested_seam: PauseLifecycleSeam
    records_prefix: RunRecordSourceSeal

    def __post_init__(self) -> None:
        _validate_identifier("run_id", self.run_id)
        _validate_identifier("lane_id", self.lane_id)
        _validate_positive("manifest_ordinal", self.manifest_ordinal)
        if type(self.requested_seam) is not PauseLifecycleSeam:
            raise ValueError("requested_seam must be a PauseLifecycleSeam")
        if type(self.records_prefix) is not RunRecordSourceSeal:
            raise ValueError("records_prefix must be a RunRecordSourceSeal")


@dataclass(frozen=True)
class PausedRunEvidence:
    """Final neutral partial seal for a peer stopped because of experiment pause."""

    run_id: str
    lane_id: str
    manifest_ordinal: int
    sealed_at_seam: PauseLifecycleSeam
    records: RunRecordSourceSeal
    records_relative_path: PurePosixPath
    state: PausedRunState = PausedRunState.NEUTRAL_PARTIAL
    run_abort_recorded: Literal[False] = False
    failure_disposition_recorded: Literal[False] = False

    def __post_init__(self) -> None:
        _validate_identifier("run_id", self.run_id)
        _validate_identifier("lane_id", self.lane_id)
        _validate_positive("manifest_ordinal", self.manifest_ordinal)
        if type(self.sealed_at_seam) is not PauseLifecycleSeam:
            raise ValueError("sealed_at_seam must be a PauseLifecycleSeam")
        if type(self.records) is not RunRecordSourceSeal:
            raise ValueError("records must be a RunRecordSourceSeal")
        if type(self.records_relative_path) is not PurePosixPath:
            raise ValueError("records_relative_path must be an exact PurePosixPath")
        parts = self.records_relative_path.parts
        if (
            self.records_relative_path.is_absolute()
            or len(parts) != 5
            or parts[0] != "paused-runs"
            or parts[1] != self.run_id
            or re.fullmatch(r"epoch-[1-9][0-9]*", parts[2]) is None
            or parts[3:] != ("records", "records.jsonl")
        ):
            raise ValueError(
                "records_relative_path must be canonical paused-runs/<run-id>/"
                "epoch-<positive>/records/records.jsonl"
            )
        if self.state is not PausedRunState.NEUTRAL_PARTIAL:
            raise ValueError("paused run state must be neutral_partial")
        if self.run_abort_recorded is not False:
            raise ValueError("an experiment pause must not be recorded as RunAbort")
        if self.failure_disposition_recorded is not False:
            raise ValueError("an experiment pause must not be recorded as a failure disposition")


@dataclass(frozen=True)
class NonResumablePausedRunEvidence:
    """Neutral partial records whose cleanup cannot authorize later execution."""

    run_id: str
    lane_id: str
    manifest_ordinal: int
    sealed_at_seam: PauseLifecycleSeam
    records: RunRecordSourceSeal
    records_relative_path: PurePosixPath
    reason: PauseBlockReason
    state: PausedRunState = PausedRunState.NEUTRAL_PARTIAL
    isolation_proven: Literal[False] = False
    resumable: Literal[False] = False
    run_abort_recorded: Literal[False] = False
    failure_disposition_recorded: Literal[False] = False

    def __post_init__(self) -> None:
        _validate_identifier("run_id", self.run_id)
        _validate_identifier("lane_id", self.lane_id)
        _validate_positive("manifest_ordinal", self.manifest_ordinal)
        if type(self.sealed_at_seam) is not PauseLifecycleSeam:
            raise ValueError("sealed_at_seam must be a PauseLifecycleSeam")
        if type(self.records) is not RunRecordSourceSeal:
            raise ValueError("records must be a RunRecordSourceSeal")
        if type(self.records_relative_path) is not PurePosixPath:
            raise ValueError("records_relative_path must be an exact PurePosixPath")
        parts = self.records_relative_path.parts
        if (
            self.records_relative_path.is_absolute()
            or len(parts) != 5
            or parts[0] != "blocked-runs"
            or parts[1] != self.run_id
            or re.fullmatch(r"epoch-[1-9][0-9]*", parts[2]) is None
            or parts[3:] != ("records", "records.jsonl")
        ):
            raise ValueError(
                "records_relative_path must be canonical blocked-runs/<run-id>/"
                "epoch-<positive>/records/records.jsonl"
            )
        if type(self.reason) is not PauseBlockReason:
            raise ValueError("reason must be a PauseBlockReason")
        if self.state is not PausedRunState.NEUTRAL_PARTIAL:
            raise ValueError("blocked run state must be neutral_partial")
        if self.isolation_proven is not False or self.resumable is not False:
            raise ValueError("blocked neutral evidence must be non-resumable and unproven")
        if self.run_abort_recorded is not False:
            raise ValueError("an experiment pause must not be recorded as RunAbort")
        if self.failure_disposition_recorded is not False:
            raise ValueError("an experiment pause must not be recorded as a failure disposition")


@dataclass(frozen=True)
class PauseDrainTimedOutRunEvidence:
    """Force-stopped active run with no claimed safe lifecycle seam."""

    run_id: str
    lane_id: str
    manifest_ordinal: int
    records_state: InterruptedRecordsState
    records_relative_path: PurePosixPath
    records_sha256: str | None
    records_byte_count: int | None
    canonical_record_count: int | None
    worker_stop_disposition: WorkerStopDisposition
    reason: PauseBlockReason = PauseBlockReason.PAUSE_DRAIN_DEADLINE_EXCEEDED
    pause_requested: Literal[True] = True
    worker_process_reaped: Literal[True] = True
    safe_lifecycle_seam_proven: Literal[False] = False
    credential_state_destroyed_proven: Literal[False] = False
    environment_closed_proven: Literal[False] = False
    isolation_proven: Literal[False] = False
    resumable: Literal[False] = False
    run_abort_recorded: Literal[False] = False
    failure_disposition_recorded: Literal[False] = False

    def __post_init__(self) -> None:
        _validate_identifier("run_id", self.run_id)
        _validate_identifier("lane_id", self.lane_id)
        _validate_positive("manifest_ordinal", self.manifest_ordinal)
        if type(self.records_state) is not InterruptedRecordsState:
            raise ValueError("records_state must be an InterruptedRecordsState")
        if type(self.records_relative_path) is not PurePosixPath:
            raise ValueError("records_relative_path must be an exact PurePosixPath")
        parts = self.records_relative_path.parts
        if (
            self.records_relative_path.is_absolute()
            or len(parts) != 5
            or parts[0] != "blocked-runs"
            or parts[1] != self.run_id
            or re.fullmatch(r"epoch-[1-9][0-9]*", parts[2]) is None
            or parts[3:] != ("records", "records.jsonl")
        ):
            raise ValueError(
                "records_relative_path must be canonical blocked-runs/<run-id>/"
                "epoch-<positive>/records/records.jsonl"
            )
        if self.records_state is InterruptedRecordsState.SEALED_BYTES:
            _validate_sha256("records_sha256", self.records_sha256)
            if type(self.records_byte_count) is not int or self.records_byte_count < 0:
                raise ValueError("records_byte_count must be a non-negative integer")
            if self.canonical_record_count is not None and (
                type(self.canonical_record_count) is not int
                or self.canonical_record_count < 0
            ):
                raise ValueError(
                    "canonical_record_count must be a non-negative integer or None"
                )
        elif any(
            value is not None
            for value in (
                self.records_sha256,
                self.records_byte_count,
                self.canonical_record_count,
            )
        ):
            raise ValueError("unavailable interrupted records cannot claim a source seal")
        if type(self.worker_stop_disposition) is not WorkerStopDisposition:
            raise ValueError("worker_stop_disposition must be a WorkerStopDisposition")
        if self.reason is not PauseBlockReason.PAUSE_DRAIN_DEADLINE_EXCEEDED:
            raise ValueError("timed-out evidence requires pause_drain_deadline_exceeded")
        required_true = (self.pause_requested, self.worker_process_reaped)
        if any(value is not True for value in required_true):
            raise ValueError("timed-out evidence requires pause request and process reap")
        required_false = (
            self.safe_lifecycle_seam_proven,
            self.credential_state_destroyed_proven,
            self.environment_closed_proven,
            self.isolation_proven,
            self.resumable,
            self.run_abort_recorded,
            self.failure_disposition_recorded,
        )
        if any(value is not False for value in required_false):
            raise ValueError("timed-out evidence cannot claim cleanup, failure, or resume")


@dataclass(frozen=True)
class WorkerExitedUnsealedRunEvidence:
    """Reaped lane worker whose records do not prove one accepted lifecycle terminal."""

    run_id: str
    lane_id: str
    manifest_ordinal: int
    records_state: InterruptedRecordsState
    records_relative_path: PurePosixPath
    records_sha256: str | None
    records_byte_count: int | None
    canonical_record_count: int | None
    worker_exit_code: int
    reason: PauseBlockReason = PauseBlockReason.WORKER_EXITED_WITHOUT_SEALED_EVIDENCE
    pause_requested: Literal[True] = True
    worker_process_reaped: Literal[True] = True
    safe_lifecycle_seam_proven: Literal[False] = False
    credential_state_destroyed_proven: Literal[False] = False
    environment_closed_proven: Literal[False] = False
    isolation_proven: Literal[False] = False
    resumable: Literal[False] = False
    run_abort_recorded: Literal[False] = False
    failure_disposition_recorded: Literal[False] = False

    def __post_init__(self) -> None:
        _validate_identifier("run_id", self.run_id)
        _validate_identifier("lane_id", self.lane_id)
        _validate_positive("manifest_ordinal", self.manifest_ordinal)
        if type(self.records_state) is not InterruptedRecordsState:
            raise ValueError("records_state must be an InterruptedRecordsState")
        if type(self.records_relative_path) is not PurePosixPath:
            raise ValueError("records_relative_path must be an exact PurePosixPath")
        parts = self.records_relative_path.parts
        if (
            self.records_relative_path.is_absolute()
            or len(parts) != 5
            or parts[0] != "blocked-runs"
            or parts[1] != self.run_id
            or re.fullmatch(r"epoch-[1-9][0-9]*", parts[2]) is None
            or parts[3:] != ("records", "records.jsonl")
        ):
            raise ValueError(
                "records_relative_path must be canonical blocked-runs/<run-id>/"
                "epoch-<positive>/records/records.jsonl"
            )
        if self.records_state is InterruptedRecordsState.SEALED_BYTES:
            _validate_sha256("records_sha256", self.records_sha256)
            if type(self.records_byte_count) is not int or self.records_byte_count < 0:
                raise ValueError("records_byte_count must be a non-negative integer")
            if self.canonical_record_count is not None and (
                type(self.canonical_record_count) is not int
                or self.canonical_record_count < 0
            ):
                raise ValueError(
                    "canonical_record_count must be a non-negative integer or None"
                )
        elif any(
            value is not None
            for value in (
                self.records_sha256,
                self.records_byte_count,
                self.canonical_record_count,
            )
        ):
            raise ValueError("unavailable interrupted records cannot claim a source seal")
        if (
            type(self.worker_exit_code) is not int
            or not -255 <= self.worker_exit_code <= 255
        ):
            raise ValueError("worker_exit_code must be a bounded multiprocessing exit code")
        if self.reason is not PauseBlockReason.WORKER_EXITED_WITHOUT_SEALED_EVIDENCE:
            raise ValueError(
                "unsealed worker evidence requires worker_exited_without_sealed_evidence"
            )
        required_true = (self.pause_requested, self.worker_process_reaped)
        if any(value is not True for value in required_true):
            raise ValueError("unsealed worker evidence requires pause request and process reap")
        required_false = (
            self.safe_lifecycle_seam_proven,
            self.credential_state_destroyed_proven,
            self.environment_closed_proven,
            self.isolation_proven,
            self.resumable,
            self.run_abort_recorded,
            self.failure_disposition_recorded,
        )
        if any(value is not False for value in required_false):
            raise ValueError(
                "unsealed worker evidence cannot claim cleanup, failure, or resume"
            )


@dataclass(frozen=True)
class LaneNotStartedSuffix:
    """The exact lane-local manifest suffix whose runs never started."""

    lane_id: str
    run_ids: tuple[str, ...]

    def __post_init__(self) -> None:
        _validate_identifier("lane_id", self.lane_id)
        _validate_identifier_tuple("run_ids", self.run_ids, allow_empty=True)


@dataclass(frozen=True)
class LaneResumeSuffix:
    """Resume prefix: one neutral partial run, then distinct NotStarted runs."""

    lane_id: str
    paused_run_id: str | None
    not_started_run_ids: tuple[str, ...]

    def __post_init__(self) -> None:
        _validate_identifier("lane_id", self.lane_id)
        if self.paused_run_id is not None:
            _validate_identifier("paused_run_id", self.paused_run_id)
        _validate_identifier_tuple(
            "not_started_run_ids",
            self.not_started_run_ids,
            allow_empty=True,
        )
        if self.paused_run_id in self.not_started_run_ids:
            raise ValueError("a paused run cannot be represented as NotStarted")


@dataclass(frozen=True)
class ExperimentExecutionCompleted:
    """All manifest runs reached protocol terminal states and reduction completed."""

    manifest_source: ArtifactSourceSeal
    completed_run_ids: tuple[str, ...]
    completed_run_records: tuple[RunRecordsCommitment, ...]
    memory_audit_completed: Literal[True] = True
    summary_generated: Literal[True] = True
    formal_score_generated: Literal[True] = True

    def __post_init__(self) -> None:
        _validate_manifest_source(self.manifest_source)
        _validate_completed_runs(self.completed_run_ids, self.completed_run_records)
        if self.memory_audit_completed is not True:
            raise ValueError("completed execution requires MemoryAudit")
        if self.summary_generated is not True:
            raise ValueError("completed execution requires a summary")
        if self.formal_score_generated is not True:
            raise ValueError("completed execution requires a formal score")


@dataclass(frozen=True)
class ExperimentPaused:
    """Final partial-progress artifact after all active lanes reached a safe seam."""

    manifest_source: ArtifactSourceSeal
    trigger_run_id: str
    trigger_outcome: FailedAtEvidence
    failed_at_runs: tuple[FailedAtRunEvidence, ...]
    completed_run_ids: tuple[str, ...]
    completed_run_records: tuple[RunRecordsCommitment, ...]
    closing_runs: tuple[ClosingRunEvidence, ...]
    paused_runs: tuple[PausedRunEvidence, ...]
    not_started_by_lane: tuple[LaneNotStartedSuffix, ...]
    memory_audit_completed: Literal[False] = False
    summary_generated: Literal[False] = False
    formal_score_generated: Literal[False] = False

    def __post_init__(self) -> None:
        _validate_manifest_source(self.manifest_source)
        _validate_identifier("trigger_run_id", self.trigger_run_id)
        if type(self.trigger_outcome) is not FailedAtEvidence:
            raise ValueError("trigger_outcome must be an exact FailedAtEvidence")
        _validate_completed_runs(self.completed_run_ids, self.completed_run_records)
        self._validate_failed_at_runs()
        self._validate_lane_state()
        if self.memory_audit_completed is not False:
            raise ValueError("a paused experiment cannot complete MemoryAudit")
        if self.summary_generated is not False:
            raise ValueError("a paused experiment cannot generate a complete summary")
        if self.formal_score_generated is not False:
            raise ValueError("a paused experiment cannot generate a formal score")

    def _validate_failed_at_runs(self) -> None:
        _validate_failed_at_status(self)

    def _validate_lane_state(self) -> None:
        _validate_run_evidence_tuple("closing_runs", self.closing_runs, ClosingRunEvidence)
        _validate_run_evidence_tuple("paused_runs", self.paused_runs, PausedRunEvidence)
        suffixes = self.not_started_by_lane
        if (
            type(suffixes) is not tuple
            or not suffixes
            or any(type(item) is not LaneNotStartedSuffix for item in suffixes)
        ):
            raise ValueError("not_started_by_lane must contain LaneNotStartedSuffix values")
        lane_ids = tuple(item.lane_id for item in suffixes)
        if lane_ids != tuple(sorted(set(lane_ids))):
            raise ValueError("not_started_by_lane must use canonical unique lane order")

        completed_ids = set(self.completed_run_ids)
        paused_ids = {item.run_id for item in self.paused_runs}
        not_started_ids = {
            run_id for suffix in self.not_started_by_lane for run_id in suffix.run_ids
        }
        if len(not_started_ids) != sum(len(item.run_ids) for item in self.not_started_by_lane):
            raise ValueError("NotStarted run ids must be globally unique")
        if (
            completed_ids & paused_ids
            or completed_ids & not_started_ids
            or paused_ids & not_started_ids
        ):
            raise ValueError("completed, paused, and NotStarted final states must be disjoint")

        completed_by_id = {item.run_id: item for item in self.completed_run_records}
        paused_by_id = {item.run_id: item for item in self.paused_runs}
        final_started = completed_ids | paused_ids
        closing_ids = {item.run_id for item in self.closing_runs}
        if not paused_ids <= closing_ids:
            raise ValueError("every paused run must have closing evidence")
        for closing in self.closing_runs:
            if closing.run_id not in final_started:
                raise ValueError("every closing run must have a completed or paused final state")
            final = completed_by_id.get(closing.run_id) or paused_by_id[closing.run_id]
            if (
                final.lane_id != closing.lane_id
                or final.manifest_ordinal != closing.manifest_ordinal
            ):
                raise ValueError("closing run identity must match its final state")
            final_seal = final.source_seal if type(final) is RunRecordsCommitment else final.records
            if (
                closing.records_prefix.byte_count > final_seal.byte_count
                or closing.records_prefix.record_count > final_seal.record_count
            ):
                raise ValueError("closing records prefix cannot exceed the final records seal")

        all_evidence_lanes = (
            {item.lane_id for item in self.completed_run_records}
            | {item.lane_id for item in self.closing_runs}
            | {item.lane_id for item in self.paused_runs}
        )
        suffix_by_lane = {item.lane_id: item for item in suffixes}
        if not all_evidence_lanes <= set(lane_ids):
            raise ValueError("every evidence lane must have a NotStarted suffix")
        if any(
            not suffix_by_lane[lane_id].run_ids
            for lane_id in set(lane_ids) - all_evidence_lanes
        ):
            raise ValueError(
                "a lane without started-run evidence must retain a non-empty NotStarted suffix"
            )


@dataclass(frozen=True)
class ExperimentPauseBlocked:
    """Typed, scoreless partial status that cannot authorize a resume."""

    manifest_source: ArtifactSourceSeal
    trigger_run_id: str
    trigger_outcome: FailedAtEvidence
    failed_at_runs: tuple[FailedAtRunEvidence, ...]
    completed_run_ids: tuple[str, ...]
    completed_run_records: tuple[RunRecordsCommitment, ...]
    closing_runs: tuple[ClosingRunEvidence, ...]
    paused_runs: tuple[PausedRunEvidence, ...]
    blocked_runs: tuple[NonResumablePausedRunEvidence, ...]
    non_resumable_completed_run_ids: tuple[str, ...]
    not_started_by_lane: tuple[LaneNotStartedSuffix, ...]
    timed_out_runs: tuple[PauseDrainTimedOutRunEvidence, ...] = ()
    worker_exited_unsealed_runs: tuple[WorkerExitedUnsealedRunEvidence, ...] = ()
    resume_permitted: Literal[False] = False
    memory_audit_completed: Literal[False] = False
    summary_generated: Literal[False] = False
    formal_score_generated: Literal[False] = False

    def __post_init__(self) -> None:
        _validate_manifest_source(self.manifest_source)
        _validate_identifier("trigger_run_id", self.trigger_run_id)
        if type(self.trigger_outcome) is not FailedAtEvidence:
            raise ValueError("trigger_outcome must be an exact FailedAtEvidence")
        _validate_completed_runs(self.completed_run_ids, self.completed_run_records)
        _validate_failed_at_status(self)
        _validate_run_evidence_tuple("closing_runs", self.closing_runs, ClosingRunEvidence)
        _validate_run_evidence_tuple("paused_runs", self.paused_runs, PausedRunEvidence)
        _validate_run_evidence_tuple(
            "blocked_runs",
            self.blocked_runs,
            NonResumablePausedRunEvidence,
        )
        _validate_identifier_tuple(
            "non_resumable_completed_run_ids",
            self.non_resumable_completed_run_ids,
            allow_empty=True,
        )
        _validate_run_evidence_tuple(
            "timed_out_runs",
            self.timed_out_runs,
            PauseDrainTimedOutRunEvidence,
        )
        _validate_run_evidence_tuple(
            "worker_exited_unsealed_runs",
            self.worker_exited_unsealed_runs,
            WorkerExitedUnsealedRunEvidence,
        )
        if (
            not self.blocked_runs
            and not self.non_resumable_completed_run_ids
            and not self.timed_out_runs
            and not self.worker_exited_unsealed_runs
        ):
            raise ValueError("pause-blocked status requires non-resumable run evidence")
        completed_ids = set(self.completed_run_ids)
        if not set(self.non_resumable_completed_run_ids) <= completed_ids:
            raise ValueError("non-resumable completed runs must be completed run ids")
        if self.non_resumable_completed_run_ids != tuple(
            run_id
            for run_id in self.completed_run_ids
            if run_id in set(self.non_resumable_completed_run_ids)
        ):
            raise ValueError("non-resumable completed runs must use manifest order")

        suffixes = self.not_started_by_lane
        if (
            type(suffixes) is not tuple
            or not suffixes
            or any(type(item) is not LaneNotStartedSuffix for item in suffixes)
        ):
            raise ValueError("not_started_by_lane must contain LaneNotStartedSuffix values")
        lane_ids = tuple(item.lane_id for item in suffixes)
        if lane_ids != tuple(sorted(set(lane_ids))):
            raise ValueError("not_started_by_lane must use canonical unique lane order")
        paused_ids = {item.run_id for item in self.paused_runs}
        blocked_ids = {item.run_id for item in self.blocked_runs}
        timed_out_ids = {item.run_id for item in self.timed_out_runs}
        worker_unsealed_ids = {
            item.run_id for item in self.worker_exited_unsealed_runs
        }
        not_started_ids = {run_id for suffix in suffixes for run_id in suffix.run_ids}
        if len(not_started_ids) != sum(len(item.run_ids) for item in suffixes):
            raise ValueError("NotStarted run ids must be globally unique")
        partitions = (
            completed_ids,
            paused_ids,
            blocked_ids,
            timed_out_ids,
            worker_unsealed_ids,
            not_started_ids,
        )
        if any(
            left & right
            for index, left in enumerate(partitions)
            for right in partitions[index + 1 :]
        ):
            raise ValueError(
                "completed, paused, blocked, and NotStarted final states must be disjoint"
            )
        active_lane_ids = tuple(
            item.lane_id
            for item in (
                *self.paused_runs,
                *self.blocked_runs,
                *self.timed_out_runs,
                *self.worker_exited_unsealed_runs,
            )
        )
        if len(active_lane_ids) != len(set(active_lane_ids)):
            raise ValueError("a lane can contain at most one paused or blocked run")

        completed_by_id = {item.run_id: item for item in self.completed_run_records}
        partial_by_id = {item.run_id: item for item in (*self.paused_runs, *self.blocked_runs)}
        final_started = completed_ids | paused_ids | blocked_ids
        closing_ids = {item.run_id for item in self.closing_runs}
        if not (paused_ids | blocked_ids) <= closing_ids:
            raise ValueError("every paused or blocked run must have closing evidence")
        for closing in self.closing_runs:
            if closing.run_id not in final_started:
                raise ValueError("every closing run must have a completed or partial final state")
            final = completed_by_id.get(closing.run_id) or partial_by_id[closing.run_id]
            if (
                final.lane_id != closing.lane_id
                or final.manifest_ordinal != closing.manifest_ordinal
            ):
                raise ValueError("closing run identity must match its final state")
            final_seal = final.source_seal if type(final) is RunRecordsCommitment else final.records
            if (
                closing.records_prefix.byte_count > final_seal.byte_count
                or closing.records_prefix.record_count > final_seal.record_count
            ):
                raise ValueError("closing records prefix cannot exceed final records seal")
        evidence_lanes = (
            {item.lane_id for item in self.completed_run_records}
            | {item.lane_id for item in self.closing_runs}
            | {item.lane_id for item in self.paused_runs}
            | {item.lane_id for item in self.blocked_runs}
            | {item.lane_id for item in self.timed_out_runs}
            | {item.lane_id for item in self.worker_exited_unsealed_runs}
        )
        suffix_by_lane = {item.lane_id: item for item in suffixes}
        if not evidence_lanes <= set(lane_ids):
            raise ValueError("every evidence lane must have a NotStarted suffix")
        if any(
            not suffix_by_lane[lane_id].run_ids
            for lane_id in set(lane_ids) - evidence_lanes
        ):
            raise ValueError(
                "a lane without started-run evidence must retain a non-empty NotStarted suffix"
            )
        if self.resume_permitted is not False:
            raise ValueError("pause-blocked status cannot authorize resume")
        if self.memory_audit_completed is not False:
            raise ValueError("a partial experiment cannot complete MemoryAudit")
        if self.summary_generated is not False:
            raise ValueError("a partial experiment cannot generate a complete summary")
        if self.formal_score_generated is not False:
            raise ValueError("a partial experiment cannot generate a formal score")


ExperimentExecutionStatus: TypeAlias = (
    ExperimentExecutionCompleted | ExperimentPaused | ExperimentPauseBlocked
)


@dataclass(frozen=True)
class ResumeAuthorizationRequest:
    """Exact artifact requested for a new, explicitly authorized resume."""

    original_manifest_source: ArtifactSourceSeal
    paused_status_source: ArtifactSourceSeal
    completed_run_ids: tuple[str, ...]
    completed_run_records: tuple[RunRecordsCommitment, ...]
    paused_runs: tuple[PausedRunEvidence, ...]
    remaining_by_lane: tuple[LaneResumeSuffix, ...]
    previous_authorizations_consumed: Literal[True] = True
    exact_authorization_required: Literal[True] = True

    def __post_init__(self) -> None:
        _validate_manifest_source(self.original_manifest_source)
        if type(self.paused_status_source) is not ArtifactSourceSeal:
            raise ValueError("paused_status_source must be an ArtifactSourceSeal")
        _validate_completed_runs(self.completed_run_ids, self.completed_run_records)
        _validate_run_evidence_tuple("paused_runs", self.paused_runs, PausedRunEvidence)
        suffixes = self.remaining_by_lane
        if (
            type(suffixes) is not tuple
            or not suffixes
            or any(type(item) is not LaneResumeSuffix for item in suffixes)
        ):
            raise ValueError("remaining_by_lane must contain LaneResumeSuffix values")
        lane_ids = tuple(item.lane_id for item in suffixes)
        if lane_ids != tuple(sorted(set(lane_ids))):
            raise ValueError("remaining_by_lane must use canonical unique lane order")
        paused_by_lane = {item.lane_id: item for item in self.paused_runs}
        if len(paused_by_lane) != len(self.paused_runs):
            raise ValueError("resume can contain at most one paused run per lane")
        completed_ids = set(self.completed_run_ids)
        paused_ids = {item.run_id for item in self.paused_runs}
        not_started_ids = {run_id for suffix in suffixes for run_id in suffix.not_started_run_ids}
        if len(not_started_ids) != sum(len(item.not_started_run_ids) for item in suffixes):
            raise ValueError("resume NotStarted run ids must be globally unique")
        if (
            completed_ids & paused_ids
            or completed_ids & not_started_ids
            or paused_ids & not_started_ids
        ):
            raise ValueError("resume completed, paused, and NotStarted runs must be disjoint")
        for suffix in suffixes:
            expected_paused = paused_by_lane.get(suffix.lane_id)
            expected_id = None if expected_paused is None else expected_paused.run_id
            if suffix.paused_run_id != expected_id:
                raise ValueError("remaining lane prefix must name its exact neutral paused run")
        evidence_lanes = {item.lane_id for item in self.completed_run_records} | set(paused_by_lane)
        suffix_by_lane = {item.lane_id: item for item in suffixes}
        if not evidence_lanes <= set(lane_ids):
            raise ValueError("every resume evidence lane must have a remaining suffix")
        if any(
            not suffix_by_lane[lane_id].not_started_run_ids
            for lane_id in set(lane_ids) - evidence_lanes
        ):
            raise ValueError(
                "a resume lane without started-run evidence must retain NotStarted runs"
            )
        if self.previous_authorizations_consumed is not True:
            raise ValueError("all previous authorizations must be recorded as consumed")
        if self.exact_authorization_required is not True:
            raise ValueError("resume requires a new exact authorization")


def _validate_failed_at_status(
    status: ExperimentPaused | ExperimentPauseBlocked,
) -> None:
    failures = status.failed_at_runs
    if (
        type(failures) is not tuple
        or not failures
        or any(type(item) is not FailedAtRunEvidence for item in failures)
    ):
        raise ValueError("failed_at_runs must contain FailedAtRunEvidence values")
    _validate_canonical_run_evidence("failed_at_runs", failures)
    failure_lane_ids = tuple(item.lane_id for item in failures)
    if len(failure_lane_ids) != len(set(failure_lane_ids)):
        raise ValueError("simultaneous FailedAt evidence can contain at most one run per lane")
    trigger = failures[0]
    if status.trigger_run_id != trigger.run_id or status.trigger_outcome != trigger.outcome:
        raise ValueError("pause trigger must be the FailedAt with the lowest manifest ordinal")
    completed_ids = set(status.completed_run_ids)
    if any(failure.run_id not in completed_ids for failure in failures):
        raise ValueError("every FailedAt run must remain a completed run")
    completed_by_id = {item.run_id: item for item in status.completed_run_records}
    if any(
        completed_by_id[failure.run_id].lane_id != failure.lane_id
        or completed_by_id[failure.run_id].manifest_ordinal != failure.manifest_ordinal
        for failure in failures
    ):
        raise ValueError("FailedAt identity must match completed run records")


def _validate_manifest_source(value: object) -> None:
    if type(value) is not ArtifactSourceSeal:
        raise ValueError("manifest_source must be an ArtifactSourceSeal")


def _validate_completed_runs(
    run_ids: tuple[str, ...],
    records: tuple[RunRecordsCommitment, ...],
) -> None:
    _validate_identifier_tuple("completed_run_ids", run_ids, allow_empty=False)
    if (
        type(records) is not tuple
        or not records
        or any(type(item) is not RunRecordsCommitment for item in records)
    ):
        raise ValueError("completed_run_records must contain RunRecordsCommitment values")
    _validate_canonical_run_evidence("completed_run_records", records)
    if run_ids != tuple(item.run_id for item in records):
        raise ValueError("completed_run_ids must match completed_run_records in manifest order")


def _validate_run_evidence_tuple(name: str, values: object, expected_type: type[object]) -> None:
    if type(values) is not tuple or any(type(item) is not expected_type for item in values):
        raise ValueError(f"{name} must contain exact {expected_type.__name__} values")
    _validate_canonical_run_evidence(name, values)
    lane_ids = tuple(item.lane_id for item in values)
    if len(lane_ids) != len(set(lane_ids)):
        raise ValueError(f"{name} can contain at most one current run per lane")


def _validate_canonical_run_evidence(name: str, values: object) -> None:
    identities = tuple((item.manifest_ordinal, item.run_id) for item in values)
    if identities != tuple(sorted(set(identities))):
        raise ValueError(f"{name} must use canonical unique manifest order")
    if len({item.run_id for item in values}) != len(identities):
        raise ValueError(f"{name} run ids must be unique")


def _validate_identifier_tuple(name: str, values: object, *, allow_empty: bool) -> None:
    if type(values) is not tuple or (not allow_empty and not values):
        raise ValueError(f"{name} must be {'a' if allow_empty else 'a non-empty'} tuple")
    for value in values:
        _validate_identifier(name, value)
    if len(values) != len(set(values)):
        raise ValueError(f"{name} must be unique")


def _validate_identifier(name: str, value: object) -> None:
    if type(value) is not str:
        raise ValueError(f"{name} must be an exact string identifier")
    validate_stable_identifier(name, value)


def _validate_sha256(name: str, value: object) -> None:
    if (
        type(value) is not str
        or len(value) != 64
        or any(character not in "0123456789abcdef" for character in value)
    ):
        raise ValueError(f"{name} must be a lowercase SHA-256 digest")


def _validate_positive(name: str, value: object) -> None:
    if type(value) is not int or value <= 0:
        raise ValueError(f"{name} must be a positive integer")
