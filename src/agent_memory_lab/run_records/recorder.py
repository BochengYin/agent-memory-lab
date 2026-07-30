"""Atomic JSONL RunRecorder with per-position append-only journals."""

from __future__ import annotations

import os
import stat
import threading
import uuid
import weakref
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from math import isclose
from pathlib import Path

from agent_memory_lab.models.audit import MemoryAuditBoundaryEvidence, MemoryAuditVerdict
from agent_memory_lab.models.candidate_evidence import (
    AttemptCandidateEvidence,
    CandidateEvidenceRetentionClass,
)
from agent_memory_lab.models.evaluation import (
    EvaluationExecutionResult,
    EvaluationPhase,
    TestOutcome,
)
from agent_memory_lab.models.execution import FinalizationEvidence
from agent_memory_lab.models.lifecycle import (
    DeadlinePolicyField,
    LifecyclePhaseEvidence,
    LifecycleTerminationReason,
)
from agent_memory_lab.models.memory import (
    AppliedMemorySetupRecord,
    MemoryCleanupRecord,
    MemoryCleanupStatus,
    MemorySetupStatus,
)
from agent_memory_lab.models.memory_observation import (
    MemoryObservationEvidence,
    MemoryObservationPoint,
)
from agent_memory_lab.models.outcomes import (
    BenchmarkRunDisposition,
    BenchmarkRunIncident,
    BenchmarkRunOutcome,
    CodingTaskResult,
    Completed,
    Exhausted,
    FailedBetweenPositions,
    IncidentActor,
    IncidentKind,
    NotReached,
    ProtocolActor,
    RunAbort,
    RunPartialState,
    RunPhase,
    TerminalCodingTaskFailure,
    TerminalCodingTaskFailureEvent,
    reduce_terminal_coding_task_outcome,
)
from agent_memory_lab.models.regressions import ScenarioRegressionLedger
from agent_memory_lab.models.run_records import (
    AgentPhaseClosePartialRecord,
    AttemptRecord,
    BenchmarkRunPauseEvidence,
    BenchmarkRunPauseRequest,
    BenchmarkRunPauseSeam,
    BenchmarkRunSummaryCommitment,
    EmergencyEnvironmentCleanupEvidence,
    EnvironmentCloseEvidence,
    EnvironmentResourceDisposition,
    PartialAttemptRecord,
    PolicyResolutionRecord,
    PositionReached,
    PositionSealed,
    RunRecordEnvelope,
    RunRecordPayload,
)
from agent_memory_lab.run_records.candidate_evidence import CandidateEvidenceStore
from agent_memory_lab.run_records.encoding import encode_run_record_envelope
from agent_memory_lab.run_records.secret_filtering import (
    ExactValueRunRecordSecretFilter,
    RunRecordSecretFilter,
    filter_run_record_envelope,
)
from agent_memory_lab.run_records.source_seal import build_run_record_source_seal


class RunRecorderError(RuntimeError):
    pass


class RunRecordSecretFilteringError(RunRecorderError):
    pass


class PositionJournalStateError(RunRecorderError):
    pass


class PositionJournalSealedError(PositionJournalStateError):
    pass


@dataclass(frozen=True)
class _RecordFileSeal:
    device: int
    inode: int
    file_type: int
    mode: int
    owner: int

    @classmethod
    def from_metadata(cls, metadata: os.stat_result) -> _RecordFileSeal:
        return cls(
            metadata.st_dev,
            metadata.st_ino,
            stat.S_IFMT(metadata.st_mode),
            stat.S_IMODE(metadata.st_mode),
            metadata.st_uid,
        )


class CodingTaskPositionJournal:
    """Append-only raw history opened by PositionReached and closed by PositionSealed."""

    def __init__(self, recorder: RunRecorder, task_position: int) -> None:
        self._recorder = recorder
        self.task_position = task_position
        self._sealed = False
        self._terminal_recorded = False
        self._raw_coding_task_result: CodingTaskResult | None = None
        self._terminal_failure_events: list[TerminalCodingTaskFailureEvent] = []
        self._cleanup_record: MemoryCleanupRecord | None = None
        self._environment_close_evidence: EnvironmentCloseEvidence | None = None
        self._memory_setup_record: AppliedMemorySetupRecord | None = None
        self._evaluation_results: list[EvaluationExecutionResult] = []
        self._attempt_records: list[AttemptRecord] = []
        self._candidate_evidence_by_attempt: dict[int, AttemptCandidateEvidence] = {}
        self._partial_attempt_record: PartialAttemptRecord | None = None
        self._agent_phase_close_partial_record: AgentPhaseClosePartialRecord | None = None
        self._pause_request: BenchmarkRunPauseRequest | None = None
        self._pause_evidence: BenchmarkRunPauseEvidence | None = None
        self._attempt_grant_ids: set[str] = set()
        self._gateway_identity_id: str | None = None
        self._finalization_evidence: FinalizationEvidence | None = None
        self._memory_observations: list[MemoryObservationEvidence] = []
        self._incidents: list[BenchmarkRunIncident] = []

    @property
    def sealed(self) -> bool:
        return self._sealed

    @property
    def terminal_failure_events(self) -> tuple[TerminalCodingTaskFailureEvent, ...]:
        return tuple(self._terminal_failure_events)

    def record_terminal_failure(
        self, event_id: str, failure: TerminalCodingTaskFailure
    ) -> TerminalCodingTaskFailureEvent:
        self._ensure_open()
        if self._agent_phase_close_partial_record is not None:
            raise PositionJournalStateError("terminal failure cannot follow a partial Agent close")
        if self._terminal_recorded:
            raise PositionJournalStateError(
                "terminal failure cannot be appended after raw outcome or RunAbort"
            )
        if self._cleanup_record is not None:
            raise PositionJournalStateError(
                "terminal failure must be sealed before MemoryCleanupRecord"
            )
        if isinstance(failure, Exhausted):
            self._validate_exhausted_failure(failure)
        event = self._recorder._append_terminal_failure(
            event_id=event_id, failure=failure, task_position=self.task_position
        )
        self._terminal_failure_events.append(event)
        return event

    def record_lifecycle_phase(self, evidence: LifecyclePhaseEvidence) -> None:
        """Append one sealed non-Agent phase interval before any referencing record."""
        self._ensure_open()
        if self._terminal_recorded:
            raise PositionJournalStateError(
                "lifecycle evidence cannot follow a raw outcome or RunAbort"
            )
        if evidence.task_position != self.task_position:
            raise PositionJournalStateError(
                "LifecyclePhaseEvidence position does not match journal"
            )
        self._recorder._record_lifecycle_phase(evidence)

    def record_evaluation(self, result: EvaluationExecutionResult) -> None:
        self._ensure_open()
        if self._terminal_recorded:
            raise PositionJournalStateError("evaluation cannot follow a terminal record")
        self._ensure_accepts_new_work("evaluation")
        snapshot = result.snapshot
        if snapshot.phase is EvaluationPhase.ATTEMPT:
            raise PositionJournalStateError(
                "Attempt evaluation must be sealed inside one AttemptRecord"
            )
        if snapshot.task_position != self.task_position:
            raise PositionJournalStateError("EvaluationSnapshot position does not match journal")
        phases = [existing.snapshot.phase for existing in self._evaluation_results]
        if not phases and snapshot.phase is not EvaluationPhase.PRE_SETUP:
            raise PositionJournalStateError("first evaluation must be PreSetupEvaluation")
        if phases == [EvaluationPhase.PRE_SETUP] and (
            snapshot.phase is not EvaluationPhase.TASK_ENTRY
        ):
            raise PositionJournalStateError("TaskEntryEvaluation must follow PreSetupEvaluation")
        if snapshot.phase is EvaluationPhase.TASK_ENTRY and self._memory_setup_record is None:
            raise PositionJournalStateError("TaskEntryEvaluation requires AppliedMemorySetupRecord")
        if len(phases) >= 2:
            raise PositionJournalStateError(
                "PreSetupEvaluation and TaskEntryEvaluation are already recorded"
            )
        lifecycle_evidence = self._recorder._validate_evaluation_lifecycle(
            result,
            task_position=self.task_position,
        )
        self._recorder._validate_snapshot_id(result.snapshot.snapshot_id)
        self._recorder._append(result, task_position=self.task_position)
        self._recorder._consume_lifecycle_evidence(lifecycle_evidence)
        self._recorder._record_snapshot_id(result.snapshot.snapshot_id)
        self._evaluation_results.append(result)

    def record_memory_setup(self, setup: AppliedMemorySetupRecord) -> None:
        self._ensure_open()
        if self._terminal_recorded:
            raise PositionJournalStateError("memory setup cannot follow a terminal record")
        self._ensure_accepts_new_work("memory setup")
        if [result.snapshot.phase for result in self._evaluation_results] != [
            EvaluationPhase.PRE_SETUP
        ]:
            raise PositionJournalStateError(
                "AppliedMemorySetupRecord must follow PreSetupEvaluation"
            )
        if self._memory_setup_record is not None:
            raise PositionJournalStateError("position already has AppliedMemorySetupRecord")
        lifecycle_evidence = self._recorder._validate_lifecycle_reference(
            setup.phase_evidence_id,
            expected_field=DeadlinePolicyField.MEMORY_SETUP,
            task_position=self.task_position,
        )
        self._validate_setup_termination(setup, lifecycle_evidence)
        self._recorder._append(setup, task_position=self.task_position)
        self._recorder._consume_lifecycle_evidence((lifecycle_evidence,))
        self._memory_setup_record = setup

    def record_attempt(self, attempt: AttemptRecord) -> None:
        self._ensure_open()
        if self._terminal_recorded:
            raise PositionJournalStateError("Attempt cannot follow a terminal record")
        self._ensure_accepts_new_work("Attempt")
        if self._partial_attempt_record is not None:
            raise PositionJournalStateError("Attempt cannot follow a partial Attempt")
        if self._finalization_evidence is not None:
            raise PositionJournalStateError("Attempt cannot follow FinalizationEvidence")
        if self._cleanup_record is not None:
            raise PositionJournalStateError("Attempt cannot follow MemoryCleanupRecord")
        if len(self._evaluation_results) != 2:
            raise PositionJournalStateError(
                "Attempt requires PreSetupEvaluation and TaskEntryEvaluation"
            )
        if attempt.task_position != self.task_position:
            raise PositionJournalStateError("AttemptRecord position does not match journal")
        sealed_candidate_evidence = self._candidate_evidence_by_attempt.get(attempt.attempt_number)
        if attempt.candidate_evidence is not None and sealed_candidate_evidence is None:
            raise PositionJournalStateError(
                "AttemptRecord candidate evidence was not sealed independently"
            )
        if (
            sealed_candidate_evidence is not None
            and attempt.candidate_evidence != sealed_candidate_evidence
        ):
            raise PositionJournalStateError(
                "AttemptRecord must reference its sealed candidate evidence"
            )
        self._recorder._validate_attempt_policy(attempt)
        expected_number = len(self._attempt_records) + 1
        if attempt.attempt_number != expected_number:
            raise PositionJournalStateError(f"next Attempt number must be {expected_number}")
        if not self._attempt_records:
            if attempt.input_feedback_source_attempt_id is not None:
                raise PositionJournalStateError("first Attempt cannot consume PublicFeedback")
        else:
            previous = self._attempt_records[-1]
            if previous.published_feedback is None:
                raise PositionJournalStateError(
                    "a later Attempt requires feedback from the previous Attempt"
                )
            if attempt.input_feedback_source_attempt_id != previous.attempt_id:
                raise PositionJournalStateError(
                    "Attempt input must consume the previous Attempt's PublicFeedback"
                )
            if attempt.agent_result.agent_session_id != previous.agent_result.agent_session_id:
                raise PositionJournalStateError(
                    "Attempts in one CodingTask must preserve agent session id"
                )
        if attempt.phase_evidence.grant_id in self._attempt_grant_ids:
            raise PositionJournalStateError("each Attempt requires a new AttemptGrant")
        gateway = attempt.phase_evidence.authoritative_gateway_close
        if gateway is not None:
            self._validate_gateway_identity(
                coding_task_id=gateway.coding_task_id,
                gateway_identity_id=gateway.gateway_identity_id,
            )
        self._recorder._validate_attempt_identity(attempt)
        lifecycle_evidence = self._recorder._validate_evaluation_lifecycle(
            attempt.evaluation,
            task_position=self.task_position,
        )
        self._recorder._validate_snapshot_id(attempt.evaluation.snapshot.snapshot_id)
        self._recorder._append(attempt, task_position=self.task_position)
        self._recorder._consume_lifecycle_evidence(lifecycle_evidence)
        self._recorder._record_attempt_identity(attempt)
        self._recorder._record_snapshot_id(attempt.evaluation.snapshot.snapshot_id)
        self._attempt_records.append(attempt)
        self._attempt_grant_ids.add(attempt.phase_evidence.grant_id)
        if gateway is not None:
            self._gateway_identity_id = gateway.gateway_identity_id

    def record_partial_attempt(self, attempt: PartialAttemptRecord) -> None:
        self._ensure_open()
        if self._terminal_recorded:
            raise PositionJournalStateError("partial Attempt cannot follow a terminal record")
        self._ensure_accepts_new_work("partial Attempt")
        if self._partial_attempt_record is not None:
            raise PositionJournalStateError("position already has a partial Attempt")
        if self._finalization_evidence is not None:
            raise PositionJournalStateError("partial Attempt cannot follow FinalizationEvidence")
        if len(self._evaluation_results) != 2:
            raise PositionJournalStateError(
                "partial Attempt requires PreSetupEvaluation and TaskEntryEvaluation"
            )
        if attempt.task_position != self.task_position:
            raise PositionJournalStateError("PartialAttemptRecord position does not match journal")
        sealed_candidate_evidence = self._candidate_evidence_by_attempt.get(attempt.attempt_number)
        if attempt.candidate_evidence is not None and sealed_candidate_evidence is None:
            raise PositionJournalStateError(
                "PartialAttemptRecord candidate evidence was not sealed independently"
            )
        if (
            sealed_candidate_evidence is not None
            and attempt.candidate_evidence != sealed_candidate_evidence
        ):
            raise PositionJournalStateError(
                "PartialAttemptRecord must reference its sealed candidate evidence"
            )
        self._recorder._validate_attempt_policy(attempt)
        expected_number = len(self._attempt_records) + 1
        if attempt.attempt_number != expected_number:
            raise PositionJournalStateError(
                f"next partial Attempt number must be {expected_number}"
            )
        if not self._attempt_records:
            if attempt.input_feedback_source_attempt_id is not None:
                raise PositionJournalStateError(
                    "first partial Attempt cannot consume PublicFeedback"
                )
        else:
            previous = self._attempt_records[-1]
            if previous.published_feedback is None:
                raise PositionJournalStateError(
                    "a later partial Attempt requires feedback from the previous Attempt"
                )
            if attempt.input_feedback_source_attempt_id != previous.attempt_id:
                raise PositionJournalStateError(
                    "partial Attempt input must consume the previous Attempt's PublicFeedback"
                )
            if attempt.agent_result.agent_session_id != previous.agent_result.agent_session_id:
                raise PositionJournalStateError(
                    "Attempts in one CodingTask must preserve agent session id"
                )
        if attempt.phase_evidence.grant_id in self._attempt_grant_ids:
            raise PositionJournalStateError("each Attempt requires a new AttemptGrant")
        gateway = attempt.phase_evidence.authoritative_gateway_close
        if gateway is not None:
            self._validate_gateway_identity(
                coding_task_id=gateway.coding_task_id,
                gateway_identity_id=gateway.gateway_identity_id,
            )
        self._recorder._validate_attempt_identity(attempt)
        self._recorder._append(attempt, task_position=self.task_position)
        self._recorder._record_attempt_identity(attempt)
        self._partial_attempt_record = attempt
        self._attempt_grant_ids.add(attempt.phase_evidence.grant_id)
        if gateway is not None:
            self._gateway_identity_id = gateway.gateway_identity_id

    def record_candidate_evidence(self, evidence: AttemptCandidateEvidence) -> None:
        """Append a sealed snapshot reference before invoking the private evaluator."""

        self._ensure_open()
        if self._terminal_recorded:
            raise PositionJournalStateError("candidate evidence cannot follow a terminal record")
        pause_accepts_candidate = (
            self._pause_request is not None
            and self._pause_request.seam
            in {
                BenchmarkRunPauseSeam.AGENT_PHASE_CLOSE,
                BenchmarkRunPauseSeam.AFTER_AGENT_PHASE,
            }
            and self._pause_request.attempt_number == evidence.attempt_number
            and self._pause_request.agent_phase_evidence is not None
            and self._pause_request.agent_phase_evidence.attempt_id == evidence.attempt_id
        )
        if not pause_accepts_candidate:
            self._ensure_accepts_new_work("candidate evidence")
        if len(self._evaluation_results) != 2:
            raise PositionJournalStateError(
                "candidate evidence requires PreSetupEvaluation and TaskEntryEvaluation"
            )
        if evidence.task_position != self.task_position:
            raise PositionJournalStateError("candidate evidence position does not match journal")
        expected_number = len(self._attempt_records) + 1
        if evidence.attempt_number != expected_number:
            raise PositionJournalStateError(
                f"next candidate evidence Attempt number must be {expected_number}"
            )
        if evidence.attempt_number in self._candidate_evidence_by_attempt:
            raise PositionJournalStateError("candidate evidence is already sealed for this Attempt")
        self._recorder._append(evidence, task_position=self.task_position)
        self._candidate_evidence_by_attempt[evidence.attempt_number] = evidence

    def record_agent_phase_close_partial(
        self,
        record: AgentPhaseClosePartialRecord,
    ) -> None:
        """Append an unsealed Agent close safe-prefix before its incident."""

        self._ensure_open()
        pause_accepts_partial = (
            self._pause_request is not None
            and self._pause_request.seam is BenchmarkRunPauseSeam.AGENT_PHASE_CLOSE
            and self._pause_request.agent_phase_evidence is None
            and record.attempt_id.endswith(f":attempt-{self._pause_request.attempt_number}")
        )
        if not pause_accepts_partial:
            self._ensure_accepts_new_work("partial Agent close")
        if type(record) is not AgentPhaseClosePartialRecord:
            raise TypeError("record must be AgentPhaseClosePartialRecord")
        if record.task_position != self.task_position:
            raise PositionJournalStateError(
                "AgentPhaseClosePartialRecord position does not match journal"
            )
        if self._agent_phase_close_partial_record is not None:
            raise PositionJournalStateError("position already has an AgentPhaseClosePartialRecord")
        if self._finalization_evidence is not None or self._cleanup_record is not None:
            raise PositionJournalStateError(
                "partial Agent close must precede finalization and cleanup"
            )
        if self._incidents:
            raise PositionJournalStateError(
                "partial Agent close must be appended before its incident"
            )
        prerequisite_phases = tuple(
            result.snapshot.phase for result in self._evaluation_results[:2]
        )
        if prerequisite_phases != (
            EvaluationPhase.PRE_SETUP,
            EvaluationPhase.TASK_ENTRY,
        ):
            raise PositionJournalStateError(
                "partial Agent close requires PreSetupEvaluation and TaskEntryEvaluation"
            )
        resolution = self._recorder._policy_resolution_record
        if resolution is None or record.policy_resolution_id != resolution.policy_resolution_id:
            raise PositionJournalStateError(
                "partial Agent close policy resolution does not match the run"
            )
        if (
            record.partial_evidence.agent_phase.resolved_timeout_seconds
            != resolution.policies.attempt_policy.agent_phase_timeout_seconds
            or record.partial_evidence.resolved_close_timeout_seconds
            != resolution.policies.phase_deadline_policy.agent_phase_close_timeout_seconds
        ):
            raise PositionJournalStateError(
                "partial Agent close does not match the resolved timeout policy"
            )
        if (
            record.attempt_id in self._recorder._attempt_ids
            or record.grant_id in self._attempt_grant_ids
        ):
            raise PositionJournalStateError(
                "partial Agent close requires a new Attempt and AttemptGrant"
            )
        binding = record.partial_evidence.agent_phase.binding
        self._validate_gateway_identity(
            coding_task_id=binding.coding_task_id,
            gateway_identity_id=binding.gateway_identity_id,
        )
        self._recorder._append(record, task_position=self.task_position)
        self._agent_phase_close_partial_record = record
        self._recorder._attempt_ids.add(record.attempt_id)
        self._attempt_grant_ids.add(record.grant_id)
        self._gateway_identity_id = binding.gateway_identity_id

    def record_pause_request(self, request: BenchmarkRunPauseRequest) -> None:
        """Persist a neutral pause observation before lifecycle cleanup begins."""

        self._ensure_open()
        self._ensure_accepts_new_work("pause request")
        if type(request) is not BenchmarkRunPauseRequest:
            raise TypeError("request must be a BenchmarkRunPauseRequest")
        if request.target_task_position != self.task_position:
            raise PositionJournalStateError("pause target does not match the position journal")
        if request.completed_task_positions != tuple(range(1, self.task_position)):
            raise PositionJournalStateError("pause completed prefix does not match the run")
        if self._pause_request is not None or self._recorder._pause_request is not None:
            raise PositionJournalStateError("run already has a pause request")
        if self._finalization_evidence is not None or self._cleanup_record is not None:
            raise PositionJournalStateError("pause request must precede finalization and cleanup")
        if self._terminal_failure_events or self._incidents:
            raise PositionJournalStateError(
                "pause request cannot follow terminal failure or incident evidence"
            )
        prerequisite_phases = tuple(
            result.snapshot.phase for result in self._evaluation_results[:2]
        )
        if prerequisite_phases != (
            EvaluationPhase.PRE_SETUP,
            EvaluationPhase.TASK_ENTRY,
        ):
            raise PositionJournalStateError(
                "reached pause requires PreSetupEvaluation and TaskEntryEvaluation"
            )
        completed_attempt_count = len(self._attempt_records)
        expected_attempt = (
            completed_attempt_count
            if request.seam is BenchmarkRunPauseSeam.AFTER_ATTEMPT
            else completed_attempt_count + 1
        )
        if request.attempt_number != expected_attempt:
            raise PositionJournalStateError("pause Attempt number is not the next safe seam")
        phase_evidence = request.agent_phase_evidence
        if phase_evidence is not None:
            resolution = self._recorder._policy_resolution_record
            if resolution is None:
                raise PositionJournalStateError("Agent pause requires a recorded policy resolution")
            if (
                phase_evidence.resolved_agent_phase_timeout_seconds
                != resolution.policies.attempt_policy.agent_phase_timeout_seconds
                or phase_evidence.resolved_agent_phase_close_timeout_seconds
                != resolution.policies.phase_deadline_policy.agent_phase_close_timeout_seconds
            ):
                raise PositionJournalStateError(
                    "Agent pause evidence does not match resolved timeout policy"
                )
            if (
                phase_evidence.attempt_id in self._recorder._attempt_ids
                or phase_evidence.grant_id in self._attempt_grant_ids
                or phase_evidence.evidence_segment_id in self._recorder._agent_evidence_segment_ids
            ):
                raise PositionJournalStateError(
                    "Agent pause requires a new AttemptGrant and evidence segment"
                )
            gateway = phase_evidence.authoritative_gateway_close
            if gateway is not None:
                self._validate_gateway_identity(
                    coding_task_id=gateway.coding_task_id,
                    gateway_identity_id=gateway.gateway_identity_id,
                )
        self._recorder._append(request, task_position=self.task_position)
        self._pause_request = request
        self._recorder._pause_request = request
        if phase_evidence is not None:
            self._recorder._attempt_ids.add(phase_evidence.attempt_id)
            self._recorder._agent_evidence_segment_ids.add(phase_evidence.evidence_segment_id)
            self._attempt_grant_ids.add(phase_evidence.grant_id)
            gateway = phase_evidence.authoritative_gateway_close
            if gateway is not None:
                self._gateway_identity_id = gateway.gateway_identity_id

    def record_pause_evidence(self, evidence: BenchmarkRunPauseEvidence) -> None:
        """Seal one reached partial run after cleanup and environment close."""

        self._ensure_open()
        if type(evidence) is not BenchmarkRunPauseEvidence:
            raise TypeError("evidence must be BenchmarkRunPauseEvidence")
        if self._pause_request is None or evidence.request != self._pause_request:
            raise PositionJournalStateError("pause evidence must match the recorded request")
        if self._pause_evidence is not None:
            raise PositionJournalStateError("position already has pause evidence")
        if self._cleanup_record is None or self._environment_close_evidence is None:
            raise PositionJournalStateError(
                "pause evidence requires cleanup and environment-close evidence"
            )
        cleanup_complete = self._cleanup_record.status is not MemoryCleanupStatus.CLEANUP_FAILED
        close = self._environment_close_evidence
        sealed_candidate = self._candidate_evidence_by_attempt.get(evidence.attempt_number or -1)
        candidate_matches = (
            evidence.candidate_evidence is not None
            and evidence.candidate_evidence == sealed_candidate
        )
        expected_integrity = close.evidence_integrity and (
            candidate_matches
            if evidence.seam
            in {
                BenchmarkRunPauseSeam.AGENT_PHASE_CLOSE,
                BenchmarkRunPauseSeam.AFTER_AGENT_PHASE,
            }
            else evidence.candidate_evidence is None
        )
        if (
            evidence.memory_cleanup_phase_evidence_id != self._cleanup_record.phase_evidence_id
            or evidence.environment_close_phase_evidence_id != close.phase_evidence_id
            or evidence.memory_cleanup_complete is not cleanup_complete
            or evidence.environment_closed is not close.environment_closed
            or evidence.credential_state_destroyed is not close.credential_state_destroyed
            or evidence.evidence_integrity is not expected_integrity
        ):
            raise PositionJournalStateError(
                "pause evidence must exactly project cleanup and close records"
            )
        self._recorder._append(evidence, task_position=self.task_position)
        self._pause_evidence = evidence
        self._recorder._pause_evidence = evidence
        self._terminal_recorded = True

    def record_finalization(self, evidence: FinalizationEvidence) -> None:
        self._ensure_open()
        if self._agent_phase_close_partial_record is not None:
            raise PositionJournalStateError(
                "FinalizationEvidence cannot follow a partial Agent close"
            )
        if self._cleanup_record is not None:
            raise PositionJournalStateError(
                "FinalizationEvidence cannot follow MemoryCleanupRecord"
            )
        if [result.snapshot.phase for result in self._evaluation_results] != [
            EvaluationPhase.PRE_SETUP,
            EvaluationPhase.TASK_ENTRY,
        ]:
            raise PositionJournalStateError("FinalizationEvidence requires TaskEntryEvaluation")
        if evidence.task_position != self.task_position:
            raise PositionJournalStateError("FinalizationEvidence position does not match journal")
        if evidence.session_summary.coding_task_id != self._memory_setup_record.coding_task_id:
            raise PositionJournalStateError(
                "FinalizationEvidence coding task id does not match memory setup"
            )
        last_attempt = (
            self._partial_attempt_record
            if self._partial_attempt_record is not None
            else (self._attempt_records[-1] if self._attempt_records else None)
        )
        if (
            last_attempt is not None
            and evidence.session_summary.agent_session_id
            != last_attempt.agent_result.agent_session_id
        ):
            raise PositionJournalStateError(
                "FinalizationEvidence agent session id does not match Attempts"
            )
        if self._finalization_evidence is not None:
            raise PositionJournalStateError("position already has FinalizationEvidence")
        lifecycle_evidence = self._recorder._validate_lifecycle_reference(
            evidence.phase_evidence_id,
            expected_field=DeadlinePolicyField.FINALIZATION,
            task_position=self.task_position,
        )
        self._require_completed_phase("FinalizationEvidence", lifecycle_evidence)
        self._recorder._append(evidence, task_position=self.task_position)
        self._recorder._consume_lifecycle_evidence((lifecycle_evidence,))
        self._finalization_evidence = evidence

    def record_memory_audit_evidence(self, evidence: MemoryAuditBoundaryEvidence) -> None:
        self._ensure_open()
        if evidence.task_position not in {None, self.task_position}:
            raise PositionJournalStateError("MemoryAudit evidence position does not match journal")
        self._recorder._append(evidence, task_position=self.task_position)

    def record_memory_observation(self, evidence: MemoryObservationEvidence) -> None:
        """Append a setup/finalization/cleanup observer snapshot in lifecycle order."""
        self._ensure_open()
        if self._terminal_recorded:
            raise PositionJournalStateError(
                "memory observation cannot follow a raw outcome or RunAbort"
            )
        if evidence.task_position != self.task_position:
            raise PositionJournalStateError(
                "MemoryObservationEvidence position does not match journal"
            )
        if any(
            prior.observation_point is evidence.observation_point
            for prior in self._memory_observations
        ):
            raise PositionJournalStateError(
                f"{evidence.observation_point.value} memory observation is already recorded"
            )

        point = evidence.observation_point
        if point is MemoryObservationPoint.AFTER_SETUP:
            if self._memory_setup_record is None:
                raise PositionJournalStateError(
                    "after-setup observation requires AppliedMemorySetupRecord"
                )
            if len(self._evaluation_results) != 1:
                raise PositionJournalStateError(
                    "after-setup observation must be recorded before TaskEntryEvaluation"
                )
            if self._memory_observations:
                raise PositionJournalStateError(
                    "after-setup observation must be the first memory observation"
                )
        elif point is MemoryObservationPoint.AFTER_FINALIZATION:
            if self._finalization_evidence is None:
                raise PositionJournalStateError(
                    "after-finalization observation requires FinalizationEvidence"
                )
            if self._cleanup_record is not None:
                raise PositionJournalStateError(
                    "after-finalization observation must precede MemoryCleanupRecord"
                )
            self._validate_memory_observation_predecessor(evidence)
        else:
            if self._cleanup_record is None:
                raise PositionJournalStateError(
                    "after-cleanup observation requires MemoryCleanupRecord"
                )
            if self._environment_close_evidence is not None:
                raise PositionJournalStateError(
                    "after-cleanup observation must precede environment-close evidence"
                )
            if self._finalization_evidence is not None and (
                not self._memory_observations
                or self._memory_observations[-1].observation_point
                is not MemoryObservationPoint.AFTER_FINALIZATION
            ):
                raise PositionJournalStateError(
                    "after-cleanup observation cannot skip after-finalization observation"
                )
            self._validate_memory_observation_predecessor(evidence)

        self._recorder._append(evidence, task_position=self.task_position)
        self._memory_observations.append(evidence)

    def _validate_memory_observation_predecessor(
        self,
        evidence: MemoryObservationEvidence,
    ) -> None:
        if not self._memory_observations:
            raise PositionJournalStateError(
                "later memory observation requires after-setup observation"
            )
        previous = self._memory_observations[-1]
        if evidence.compared_to is not previous.observation_point:
            raise PositionJournalStateError(
                "memory observation predecessor does not match the journal"
            )
        diff = evidence.diff_from_previous
        if diff is None or diff.before != previous.snapshot:
            raise PositionJournalStateError(
                "memory observation diff does not use the previous snapshot"
            )

    def record_incident(self, incident: BenchmarkRunIncident) -> None:
        self._ensure_open()
        if self._terminal_recorded:
            raise PositionJournalStateError(
                "BenchmarkRunIncident must be sealed before terminal records"
            )
        if self._cleanup_record is not None and incident.kind is not IncidentKind.INFRASTRUCTURE:
            raise PositionJournalStateError(
                "only an environment-close infrastructure incident may follow cleanup"
            )
        self._recorder._append(incident, task_position=self.task_position)
        self._incidents.append(incident)

    def record_raw_outcome(self, result: CodingTaskResult) -> None:
        self._ensure_open()
        if self._agent_phase_close_partial_record is not None:
            raise PositionJournalStateError(
                "partial Agent close requires RunAbort, not CodingTaskResult"
            )
        if result.task_position != self.task_position:
            raise PositionJournalStateError("CodingTaskResult position does not match journal")
        if isinstance(result.outcome, NotReached):
            raise PositionJournalStateError(
                "NotReached cannot be recorded after PositionReached exists"
            )
        reduction = reduce_terminal_coding_task_outcome(
            tuple(self._terminal_failure_events),
            first_green_attempt=result.first_green_attempt,
        )
        if (
            result.outcome != reduction.outcome
            or result.primary_failure_event_id != reduction.primary_failure_event_id
        ):
            raise PositionJournalStateError(
                "CodingTaskResult must match the terminal failure reducer"
            )
        self._record_terminal(result)

    def record_memory_cleanup(self, cleanup: MemoryCleanupRecord) -> None:
        self._ensure_open()
        if self._terminal_recorded:
            raise PositionJournalStateError(
                "MemoryCleanupRecord must be recorded before raw outcome or RunAbort"
            )
        if (
            self._finalization_evidence is None
            and not self._terminal_failure_events
            and not self._incidents
            and self._pause_request is None
        ):
            raise PositionJournalStateError(
                "MemoryCleanupRecord requires FinalizationEvidence, terminal failure, "
                "or pause evidence"
            )
        if self._cleanup_record is not None:
            raise PositionJournalStateError("position already has MemoryCleanupRecord")
        if (
            self._memory_setup_record is not None
            and cleanup.coding_task_id != self._memory_setup_record.coding_task_id
        ):
            raise PositionJournalStateError(
                "MemoryCleanupRecord coding task id does not match memory setup"
            )
        lifecycle_evidence = self._recorder._validate_lifecycle_reference(
            cleanup.phase_evidence_id,
            expected_field=DeadlinePolicyField.MEMORY_CLEANUP,
            task_position=self.task_position,
        )
        if cleanup.status is MemoryCleanupStatus.CLEANUP_FAILED:
            self._require_failed_phase("failed MemoryCleanupRecord", lifecycle_evidence)
        else:
            self._require_completed_phase("successful MemoryCleanupRecord", lifecycle_evidence)
        self._recorder._append(cleanup, task_position=self.task_position)
        self._recorder._consume_lifecycle_evidence((lifecycle_evidence,))
        self._cleanup_record = cleanup

    def record_environment_close(self, evidence: EnvironmentCloseEvidence) -> None:
        self._ensure_open()
        if self._terminal_recorded:
            raise PositionJournalStateError(
                "environment-close evidence must be recorded before raw outcome or RunAbort"
            )
        if self._cleanup_record is None:
            raise PositionJournalStateError(
                "environment-close evidence requires MemoryCleanupRecord"
            )
        if evidence.task_position != self.task_position:
            raise PositionJournalStateError(
                "EnvironmentCloseEvidence position does not match journal"
            )
        if self._environment_close_evidence is not None:
            raise PositionJournalStateError("position already has environment-close evidence")
        if evidence.resource_disposition is EnvironmentResourceDisposition.NOT_CREATED:
            self._recorder._append(evidence, task_position=self.task_position)
            self._environment_close_evidence = evidence
            return
        lifecycle_evidence = self._recorder._validate_lifecycle_reference(
            evidence.phase_evidence_id,
            expected_field=DeadlinePolicyField.ENVIRONMENT_CLOSE,
            task_position=self.task_position,
        )
        close_succeeded = (
            evidence.environment_closed
            and evidence.credential_state_destroyed
            and evidence.evidence_integrity
        )
        if close_succeeded:
            self._require_completed_phase("successful EnvironmentCloseEvidence", lifecycle_evidence)
        else:
            self._require_failed_phase("failed EnvironmentCloseEvidence", lifecycle_evidence)
            if lifecycle_evidence.attribution is not ProtocolActor.INFRASTRUCTURE:
                raise PositionJournalStateError(
                    "failed EnvironmentCloseEvidence must be infrastructure-attributed"
                )
        self._recorder._append(evidence, task_position=self.task_position)
        self._recorder._consume_lifecycle_evidence((lifecycle_evidence,))
        self._environment_close_evidence = evidence

    def record_run_abort(self, abort: RunAbort) -> None:
        self._ensure_open()
        if self._pause_request is not None:
            raise PositionJournalStateError("pause request excludes RunAbort")
        if abort.reached_task_position != self.task_position:
            raise PositionJournalStateError("reached RunAbort position does not match journal")
        self._ensure_terminal_evidence()
        self._recorder._record_reached_run_abort(
            abort,
            task_position=self.task_position,
            incidents=tuple(self._incidents),
        )
        self._terminal_recorded = True

    def seal(self) -> None:
        self._ensure_open()
        if not self._terminal_recorded:
            raise PositionJournalStateError(
                "position cannot seal before raw outcome, RunAbort, or pause evidence"
            )
        if self._cleanup_record is None or self._environment_close_evidence is None:
            raise PositionJournalStateError(
                "position cannot seal before cleanup and environment-close evidence"
            )
        self._recorder._append(PositionSealed(self.task_position), task_position=self.task_position)
        self._sealed = True

    def _record_terminal(self, payload: CodingTaskResult | RunAbort) -> None:
        if self._pause_request is not None:
            raise PositionJournalStateError("pause request excludes CodingTaskResult and RunAbort")
        if self._terminal_recorded:
            raise PositionJournalStateError("position already has a raw outcome or RunAbort")
        self._ensure_terminal_evidence()
        if isinstance(payload, CodingTaskResult):
            first_passing_attempt = next(
                (
                    attempt.attempt_number
                    for attempt in self._attempt_records
                    if attempt.evaluation.passed
                ),
                None,
            )
            if isinstance(payload.outcome, Completed) and first_passing_attempt is None:
                raise PositionJournalStateError("Completed requires a passing AttemptRecord")
            if payload.first_green_attempt != first_passing_attempt:
                raise PositionJournalStateError(
                    "first_green_attempt must match the first passing Attempt"
                )
        if isinstance(payload, CodingTaskResult) and isinstance(payload.outcome, Completed):
            if self._finalization_evidence is None:
                raise PositionJournalStateError(
                    "Completed requires successful FinalizationEvidence"
                )
            close = self._environment_close_evidence
            if (
                self._cleanup_record.status is not MemoryCleanupStatus.CLEANED
                or not close.environment_closed
                or not close.credential_state_destroyed
                or not close.evidence_integrity
            ):
                raise PositionJournalStateError(
                    "Completed requires successful cleanup and trustworthy close evidence"
                )
        self._recorder._append(payload, task_position=self.task_position)
        self._terminal_recorded = True
        if isinstance(payload, CodingTaskResult):
            self._raw_coding_task_result = payload

    def _ensure_terminal_evidence(self) -> None:
        if self._cleanup_record is None or self._environment_close_evidence is None:
            raise PositionJournalStateError(
                "raw outcome or RunAbort requires cleanup and environment-close evidence"
            )

    def _ensure_accepts_new_work(self, action: str) -> None:
        if self._pause_request is not None:
            raise PositionJournalStateError(f"{action} cannot follow a pause request")
        if self._agent_phase_close_partial_record is not None:
            raise PositionJournalStateError(f"{action} cannot follow a partial Agent close")
        if self._terminal_failure_events:
            raise PositionJournalStateError(f"{action} cannot follow a terminal failure event")

    def _validate_gateway_identity(
        self,
        *,
        coding_task_id: str,
        gateway_identity_id: str,
    ) -> None:
        setup = self._memory_setup_record
        if setup is None or coding_task_id != setup.coding_task_id:
            raise PositionJournalStateError(
                "gateway evidence coding task id does not match memory setup"
            )
        if (
            self._gateway_identity_id is not None
            and gateway_identity_id != self._gateway_identity_id
        ):
            raise PositionJournalStateError(
                "Attempts in one CodingTask must preserve gateway identity"
            )

    def _validate_exhausted_failure(self, failure: Exhausted) -> None:
        resolution = self._recorder._policy_resolution_record
        if resolution is None:
            raise PositionJournalStateError("Exhausted requires resolved AttemptPolicy")
        resolved_maximum = resolution.policies.attempt_policy.max_attempts_per_coding_task
        if failure.max_attempts != resolved_maximum:
            raise PositionJournalStateError(
                "Exhausted max_attempts must match the resolved AttemptPolicy"
            )
        if self._partial_attempt_record is not None:
            raise PositionJournalStateError("Exhausted cannot follow a partial Attempt")
        if len(self._attempt_records) != resolved_maximum:
            raise PositionJournalStateError(
                "Exhausted requires exactly the resolved maximum AttemptRecords"
            )
        if any(attempt.evaluation.passed for attempt in self._attempt_records):
            raise PositionJournalStateError(
                "Exhausted requires every recorded Attempt to be non-passing"
            )

    @staticmethod
    def _validate_setup_termination(
        setup: AppliedMemorySetupRecord,
        evidence: LifecyclePhaseEvidence,
    ) -> None:
        expected = {
            MemorySetupStatus.COMPLETE: LifecycleTerminationReason.COMPLETED,
            MemorySetupStatus.PARTIAL_FAILED: LifecycleTerminationReason.ERROR,
            MemorySetupStatus.PARTIAL_TIMEOUT: LifecycleTerminationReason.DEADLINE,
        }[setup.setup_status]
        if evidence.termination_reason is not expected:
            raise PositionJournalStateError(
                "AppliedMemorySetupRecord status does not match lifecycle termination"
            )

    @staticmethod
    def _require_completed_phase(label: str, evidence: LifecyclePhaseEvidence) -> None:
        if evidence.termination_reason is not LifecycleTerminationReason.COMPLETED:
            raise PositionJournalStateError(f"{label} requires completed lifecycle evidence")

    @staticmethod
    def _require_failed_phase(label: str, evidence: LifecyclePhaseEvidence) -> None:
        if evidence.termination_reason is LifecycleTerminationReason.COMPLETED:
            raise PositionJournalStateError(f"{label} requires failed lifecycle evidence")

    def _ensure_open(self) -> None:
        if self._sealed:
            raise PositionJournalSealedError(
                f"position {self.task_position} is sealed and rejects raw appends"
            )


class RunRecorder:
    """Own sequence allocation and fsync every immutable record envelope.

    Credential-bearing composition must inject a secret filter backed by the materialized
    secret source.  The default empty exact-value filter is only for credential-free runs.
    """

    def __init__(
        self,
        root: Path,
        *,
        clock: Callable[[], datetime] | None = None,
        record_id_factory: Callable[[], str] | None = None,
        secret_filter: RunRecordSecretFilter | None = None,
        candidate_evidence_retention: CandidateEvidenceRetentionClass = (
            CandidateEvidenceRetentionClass.DIAGNOSTIC_90_DAYS
        ),
    ) -> None:
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)
        self._record_file = self.root / "records.jsonl"
        (
            self._record_file_descriptor,
            self._record_file_seal,
            self._record_file_name_needs_fsync,
        ) = _open_sealed_record_file(self._record_file)
        self._record_file_finalizer = weakref.finalize(
            self,
            os.close,
            self._record_file_descriptor,
        )
        self._persistence_failed = False
        self._clock = clock or (lambda: datetime.now(UTC))
        self._record_id_factory = record_id_factory or (lambda: str(uuid.uuid4()))
        self._secret_filter = (
            secret_filter if secret_filter is not None else ExactValueRunRecordSecretFilter(())
        )
        if type(candidate_evidence_retention) is not CandidateEvidenceRetentionClass:
            raise TypeError(
                "candidate_evidence_retention must be a CandidateEvidenceRetentionClass"
            )
        self._candidate_evidence_retention = candidate_evidence_retention
        self._candidate_evidence_store: CandidateEvidenceStore | None = None
        self._lock = threading.Lock()
        self._envelopes: list[RunRecordEnvelope] = []
        self._journals: dict[int, CodingTaskPositionJournal] = {}
        self._raw_benchmark_run_outcome: BenchmarkRunOutcome | None = None
        self._run_abort: RunAbort | None = None
        self._pause_request: BenchmarkRunPauseRequest | None = None
        self._pause_evidence: BenchmarkRunPauseEvidence | None = None
        self._required_abort_disposition: BenchmarkRunDisposition | None = None
        self._disposition: BenchmarkRunDisposition | None = None
        self._memory_audit_verdict: MemoryAuditVerdict | None = None
        self._summary_commitment: BenchmarkRunSummaryCommitment | None = None
        self._scenario_regression_ledger: ScenarioRegressionLedger | None = None
        self._policy_resolution_record: PolicyResolutionRecord | None = None
        self._emergency_environment_cleanup: EmergencyEnvironmentCleanupEvidence | None = None
        self._lifecycle_evidence: dict[str, LifecyclePhaseEvidence] = {}
        self._lifecycle_phase_instance_ids: set[str] = set()
        self._consumed_lifecycle_evidence_ids: set[str] = set()
        self._attempt_ids: set[str] = set()
        self._agent_evidence_segment_ids: set[str] = set()
        self._evaluation_snapshot_ids: set[str] = set()

    @property
    def envelopes(self) -> tuple[RunRecordEnvelope, ...]:
        return tuple(self._envelopes)

    def seal_candidate_evidence(
        self,
        *,
        task_position: int,
        attempt_number: int,
        attempt_id: str,
        baseline_revision: str,
        task_entry_snapshot: Path,
        previous_snapshot: Path,
        evaluator_snapshot: Path,
    ) -> AttemptCandidateEvidence:
        """Seal private candidate artifacts before mutable run resources are cleaned."""

        if self._persistence_failed:
            raise RunRecorderError("recorder persistence failed before candidate evidence capture")
        if self._candidate_evidence_store is None:
            self._candidate_evidence_store = CandidateEvidenceStore(
                self.root,
                secret_filter=self._secret_filter,
                retention_class=self._candidate_evidence_retention,
                clock=self._clock,
            )
        return self._candidate_evidence_store.seal_attempt(
            task_position=task_position,
            attempt_number=attempt_number,
            attempt_id=attempt_id,
            baseline_revision=baseline_revision,
            task_entry_snapshot=task_entry_snapshot,
            previous_snapshot=previous_snapshot,
            evaluator_snapshot=evaluator_snapshot,
        )

    @property
    def reached_positions(self) -> tuple[int, ...]:
        return tuple(
            envelope.payload.task_position
            for envelope in self._envelopes
            if isinstance(envelope.payload, PositionReached)
        )

    def position_reached(self, task_position: int) -> bool:
        return task_position in self.reached_positions

    @property
    def persistence_intact(self) -> bool:
        """Whether durable appends still have a trustworthy in-memory classification."""

        return not self._persistence_failed

    def open_position(self, task_position: int) -> CodingTaskPositionJournal:
        if (
            isinstance(task_position, bool)
            or not isinstance(task_position, int)
            or task_position <= 0
        ):
            raise ValueError("task_position must be a positive integer")
        if self._scenario_regression_ledger is not None:
            raise PositionJournalStateError(
                "ScenarioRegressionLedger prevents reaching another position"
            )
        if self._raw_benchmark_run_outcome is not None or self._run_abort is not None:
            raise PositionJournalStateError(
                "a terminal BenchmarkRunOutcome or RunAbort prevents reaching another position"
            )
        if self._pause_request is not None:
            raise PositionJournalStateError("a pause request prevents reaching another position")
        if self._policy_resolution_record is None:
            raise PositionJournalStateError(
                "PolicyResolutionRecord must be recorded before PositionReached"
            )
        expected_position = len(self._journals) + 1
        if task_position != expected_position:
            raise PositionJournalStateError(
                f"next position must be {expected_position}, got {task_position}"
            )
        if self._journals and not self._journals[task_position - 1].sealed:
            raise PositionJournalStateError(
                "previous position must seal before the next is reached"
            )
        journal = CodingTaskPositionJournal(self, task_position)
        self._append(PositionReached(task_position), task_position=task_position)
        self._journals[task_position] = journal
        return journal

    def record_policy_resolution(self, record: PolicyResolutionRecord) -> None:
        if self.reached_positions:
            raise PositionJournalStateError("PolicyResolutionRecord cannot follow PositionReached")
        if self._policy_resolution_record is not None:
            raise RunRecorderError("PolicyResolutionRecord is already recorded")
        self._append(record, task_position=None)
        self._policy_resolution_record = record

    def record_pause_before_coding_task_request(
        self,
        request: BenchmarkRunPauseRequest,
    ) -> None:
        """Persist a pause observed before opening the next CodingTask position."""

        if type(request) is not BenchmarkRunPauseRequest:
            raise TypeError("request must be a BenchmarkRunPauseRequest")
        if request.seam is not BenchmarkRunPauseSeam.BEFORE_CODING_TASK:
            raise PositionJournalStateError(
                "run-level pause request must use BEFORE_CODING_TASK seam"
            )
        if self._pause_request is not None:
            raise PositionJournalStateError("run already has a pause request")
        if self._policy_resolution_record is None:
            raise PositionJournalStateError("pause request requires a recorded policy resolution")
        expected_target = len(self._journals) + 1
        if request.target_task_position != expected_target:
            raise PositionJournalStateError("pause target must be the next CodingTask")
        if self.reached_positions != tuple(range(1, expected_target)):
            raise PositionJournalStateError("pause requires an exact reached-position prefix")
        if any(not journal.sealed for journal in self._journals.values()):
            raise PositionJournalStateError("pause requires every reached position to be sealed")
        if any(
            journal._raw_coding_task_result is None
            or not isinstance(journal._raw_coding_task_result.outcome, Completed)
            for journal in self._journals.values()
        ):
            raise PositionJournalStateError(
                "pause before a CodingTask requires a completed prior prefix"
            )
        if self._raw_benchmark_run_outcome is not None or self._run_abort is not None:
            raise PositionJournalStateError("terminal run evidence excludes pause")
        self._append(request, task_position=None)
        self._pause_request = request

    def record_pause_before_coding_task_evidence(
        self,
        evidence: BenchmarkRunPauseEvidence,
    ) -> None:
        """Seal a run-level pause at a resource-free CodingTask boundary."""

        if type(evidence) is not BenchmarkRunPauseEvidence:
            raise TypeError("evidence must be BenchmarkRunPauseEvidence")
        if self._pause_request is None or evidence.request != self._pause_request:
            raise PositionJournalStateError("pause evidence must match the recorded request")
        if evidence.seam is not BenchmarkRunPauseSeam.BEFORE_CODING_TASK:
            raise PositionJournalStateError(
                "run-level pause evidence must use BEFORE_CODING_TASK seam"
            )
        if self._pause_evidence is not None:
            raise PositionJournalStateError("run already has pause evidence")
        self._append(evidence, task_position=None)
        self._pause_evidence = evidence

    @property
    def pause_evidence(self) -> BenchmarkRunPauseEvidence | None:
        return self._pause_evidence

    def record_emergency_environment_cleanup(
        self,
        evidence: EmergencyEnvironmentCleanupEvidence,
    ) -> None:
        """Fsync secret-free emergency close evidence before formal continuation."""

        if type(evidence) is not EmergencyEnvironmentCleanupEvidence:
            raise TypeError("evidence must be EmergencyEnvironmentCleanupEvidence")
        if self._emergency_environment_cleanup is not None:
            raise RunRecorderError("emergency environment cleanup is already recorded")
        if self._memory_audit_verdict is not None:
            raise PositionJournalStateError("emergency environment cleanup must precede audit")
        if evidence.batch_continuation_safe and self.reached_positions:
            raise PositionJournalStateError(
                "batch continuation cannot be safe after a reached-position failure"
            )
        self._append(evidence, task_position=None)
        self._emergency_environment_cleanup = evidence

    def _validate_attempt_policy(self, attempt: AttemptRecord | PartialAttemptRecord) -> None:
        resolution = self._policy_resolution_record
        if resolution is None:
            raise PositionJournalStateError("Attempt requires a recorded PolicyResolutionRecord")
        if attempt.policy_resolution_id != resolution.policy_resolution_id:
            raise PositionJournalStateError(
                "Attempt policy resolution does not match the run policy resolution"
            )
        attempt_policy = resolution.policies.attempt_policy
        deadline_policy = resolution.policies.phase_deadline_policy
        if attempt.attempt_number > attempt_policy.max_attempts_per_coding_task:
            raise PositionJournalStateError(
                "Attempt number exceeds resolved maximum of "
                f"{attempt_policy.max_attempts_per_coding_task}"
            )
        if (
            attempt.phase_evidence.resolved_agent_phase_timeout_seconds
            != attempt_policy.agent_phase_timeout_seconds
            or attempt.phase_evidence.resolved_agent_phase_close_timeout_seconds
            != deadline_policy.agent_phase_close_timeout_seconds
        ):
            raise PositionJournalStateError(
                "Attempt evidence does not match the resolved timeout policy"
            )

    def _record_lifecycle_phase(self, evidence: LifecyclePhaseEvidence) -> None:
        with self._lock:
            resolution = self._policy_resolution_record
            if resolution is None:
                raise PositionJournalStateError(
                    "LifecyclePhaseEvidence requires a recorded policy resolution"
                )
            if evidence.policy_resolution_id != resolution.policy_resolution_id:
                raise PositionJournalStateError(
                    "LifecyclePhaseEvidence policy resolution does not match the run"
                )
            try:
                evidence.validate_against(resolution.policies)
            except ValueError as error:
                raise PositionJournalStateError(str(error)) from error
            if evidence.evidence_id in self._lifecycle_evidence:
                raise PositionJournalStateError("LifecyclePhaseEvidence evidence id must be unique")
            if evidence.phase_instance_id in self._lifecycle_phase_instance_ids:
                raise PositionJournalStateError(
                    "LifecyclePhaseEvidence phase instance id must be unique"
                )
            self._append_locked(evidence, task_position=evidence.task_position)
            self._lifecycle_evidence[evidence.evidence_id] = evidence
            self._lifecycle_phase_instance_ids.add(evidence.phase_instance_id)

    def _validate_lifecycle_reference(
        self,
        evidence_id: str,
        *,
        expected_field: DeadlinePolicyField,
        task_position: int,
    ) -> LifecyclePhaseEvidence:
        try:
            evidence = self._lifecycle_evidence[evidence_id]
        except KeyError as error:
            raise PositionJournalStateError(
                f"LifecyclePhaseEvidence {evidence_id!r} was not recorded before its domain record"
            ) from error
        if evidence_id in self._consumed_lifecycle_evidence_ids:
            raise PositionJournalStateError(
                f"LifecyclePhaseEvidence {evidence_id!r} was already consumed"
            )
        if evidence.task_position != task_position:
            raise PositionJournalStateError(
                "LifecyclePhaseEvidence position does not match its domain record"
            )
        if evidence.policy_field is not expected_field:
            raise PositionJournalStateError(
                "domain record requires " f"{expected_field.value} lifecycle evidence"
            )
        return evidence

    def _validate_evaluation_lifecycle(
        self,
        result: EvaluationExecutionResult,
        *,
        task_position: int,
    ) -> tuple[LifecyclePhaseEvidence, ...]:
        parent = self._validate_lifecycle_reference(
            result.phase_evidence_id,
            expected_field=DeadlinePolicyField.EVALUATION_PHASE,
            task_position=task_position,
        )
        children = tuple(
            self._validate_lifecycle_reference(
                evidence_id,
                expected_field=DeadlinePolicyField.EVALUATION_INVOCATION,
                task_position=task_position,
            )
            for evidence_id in result.invocation_evidence_ids
        )
        if result.phase_evidence_id in result.invocation_evidence_ids:
            raise PositionJournalStateError(
                "evaluation phase and invocation evidence ids must be distinct"
            )
        prior_ended = parent.started_monotonic
        for child in children:
            if child.parent_phase_instance_id != parent.phase_instance_id or not isclose(
                child.parent_deadline_monotonic,
                parent.deadline_monotonic,
            ):
                raise PositionJournalStateError(
                    "evaluation invocation evidence does not reference its parent phase"
                )
            if (
                child.started_monotonic < prior_ended
                or child.ended_monotonic > parent.ended_monotonic
            ):
                raise PositionJournalStateError(
                    "evaluation invocation evidence is not an ordered parent-bounded prefix"
                )
            prior_ended = child.ended_monotonic

        details = result.private_result.details
        if len(children) != len(details):
            raise PositionJournalStateError(
                "evaluation invocation evidence must match the started invocation prefix"
            )
        for child, observation in zip(
            children,
            result.snapshot.observations[: len(children)],
            strict=True,
        ):
            if observation.outcome is TestOutcome.TIMEOUT:
                if (
                    child.termination_reason is not LifecycleTerminationReason.DEADLINE
                    or child.attribution is not ProtocolActor.CANDIDATE
                ):
                    raise PositionJournalStateError(
                        "candidate TIMEOUT requires candidate-attributed invocation deadline"
                    )
            elif observation.outcome is TestOutcome.NOT_RUN:
                if (
                    child.termination_reason is LifecycleTerminationReason.COMPLETED
                    or child.attribution is not ProtocolActor.INFRASTRUCTURE
                ):
                    raise PositionJournalStateError(
                        "started NOT_RUN invocation requires infrastructure failure evidence"
                    )
            elif child.termination_reason is not LifecycleTerminationReason.COMPLETED:
                raise PositionJournalStateError(
                    "completed evaluation observation requires completed invocation evidence"
                )

        if result.infrastructure_failure_reason is None:
            if parent.termination_reason is not LifecycleTerminationReason.COMPLETED:
                raise PositionJournalStateError(
                    "successful evaluation result requires completed phase evidence"
                )
        elif (
            parent.termination_reason is LifecycleTerminationReason.COMPLETED
            or parent.attribution is not ProtocolActor.INFRASTRUCTURE
        ):
            raise PositionJournalStateError(
                "infrastructure evaluation result requires failed infrastructure phase evidence"
            )
        return (*children, parent)

    def _consume_lifecycle_evidence(
        self,
        evidence: tuple[LifecyclePhaseEvidence, ...],
    ) -> None:
        self._consumed_lifecycle_evidence_ids.update(item.evidence_id for item in evidence)

    def _validate_attempt_identity(
        self,
        attempt: AttemptRecord | PartialAttemptRecord,
    ) -> None:
        if attempt.attempt_id in self._attempt_ids:
            raise PositionJournalStateError("Attempt id must be unique within the run")
        if attempt.phase_evidence.evidence_segment_id in self._agent_evidence_segment_ids:
            raise PositionJournalStateError("Agent evidence segment id must be globally unique")

    def _record_attempt_identity(
        self,
        attempt: AttemptRecord | PartialAttemptRecord,
    ) -> None:
        self._attempt_ids.add(attempt.attempt_id)
        self._agent_evidence_segment_ids.add(attempt.phase_evidence.evidence_segment_id)

    def _validate_snapshot_id(self, snapshot_id: str) -> None:
        if snapshot_id in self._evaluation_snapshot_ids:
            raise PositionJournalStateError("EvaluationSnapshot id must be globally unique")

    def _record_snapshot_id(self, snapshot_id: str) -> None:
        self._evaluation_snapshot_ids.add(snapshot_id)

    def record_benchmark_run_outcome(self, outcome: BenchmarkRunOutcome) -> None:
        if self._pause_request is not None:
            raise PositionJournalStateError("pause evidence excludes BenchmarkRunOutcome")
        if isinstance(outcome, FailedBetweenPositions):
            raise RunRecorderError(
                "use record_failed_between_positions so the incident is sealed first"
            )
        if self._run_abort is not None:
            raise PositionJournalStateError("RunAbort excludes a raw BenchmarkRunOutcome")
        if self._raw_benchmark_run_outcome is not None:
            raise RunRecorderError("raw BenchmarkRunOutcome is already recorded")
        self._append(outcome, task_position=None)
        self._raw_benchmark_run_outcome = outcome

    def record_run_abort(self, abort: RunAbort) -> None:
        if self._pause_request is not None:
            raise PositionJournalStateError("pause evidence excludes RunAbort")
        if abort.reached_task_position is not None:
            raise RunRecorderError("a reached RunAbort must be recorded in its position journal")
        self._validate_unreached_abort_target(abort)
        self._append(abort, task_position=None)
        self._run_abort = abort

    def record_unreached_abort(
        self,
        *,
        incident: BenchmarkRunIncident,
        abort: RunAbort,
    ) -> None:
        """Seal one position-targeted excluded incident before its unreached RunAbort."""

        if abort.reached_task_position is not None:
            raise PositionJournalStateError(
                "record_unreached_abort requires reached_task_position=None"
            )
        if abort.target_task_position is None:
            raise PositionJournalStateError(
                "record_unreached_abort requires a target_task_position"
            )
        if abort.phase is not RunPhase.WORKSPACE_PREPARE:
            raise PositionJournalStateError(
                "an unreached position-targeted abort must use workspace_prepare"
            )
        if abort.partial_state not in {
            RunPartialState.NOT_STARTED,
            RunPartialState.WORKSPACE_PREPARED,
        }:
            raise PositionJournalStateError(
                "an unreached position-targeted abort has invalid partial state"
            )
        self._validate_unreached_abort_target(abort)

        required_disposition = self._excluded_incident_disposition(
            incident,
            abort_label="unreached RunAbort",
        )
        if incident.earliest_affected_task_position != abort.target_task_position:
            raise PositionJournalStateError(
                "incident earliest position must match the abort target"
            )
        if incident.evidence_integrity is not abort.evidence_integrity:
            raise PositionJournalStateError("incident and RunAbort evidence integrity must agree")

        self._append(incident, task_position=None)
        self._append(abort, task_position=None)
        self._run_abort = abort
        self._required_abort_disposition = required_disposition

    def _validate_unreached_abort_target(self, abort: RunAbort) -> None:
        if self._pause_request is not None:
            raise PositionJournalStateError("pause evidence excludes RunAbort")
        if self._run_abort is not None or self._raw_benchmark_run_outcome is not None:
            raise RunRecorderError("run already has BenchmarkRunOutcome or RunAbort")
        reached_positions = self.reached_positions
        if reached_positions != tuple(self._journals):
            raise PositionJournalStateError(
                "durable PositionReached evidence has no usable position journal"
            )
        if abort.target_task_position is None and reached_positions:
            raise PositionJournalStateError(
                "a RunAbort after PositionReached must target the reached position "
                "and be recorded in its journal"
            )
        if abort.target_task_position is not None:
            expected_position = len(reached_positions) + 1
            if abort.target_task_position != expected_position:
                raise PositionJournalStateError(
                    "an unreached RunAbort must target the next position " f"{expected_position}"
                )
            if reached_positions and not self._journals[expected_position - 1].sealed:
                raise PositionJournalStateError(
                    "an unreached RunAbort requires the previous position to be sealed"
                )
            if reached_positions:
                previous = self._journals[expected_position - 1]
                if previous._raw_coding_task_result is None or not isinstance(
                    previous._raw_coding_task_result.outcome, Completed
                ):
                    raise PositionJournalStateError(
                        "an unreached RunAbort requires a completed previous position"
                    )

    def record_disposition(self, disposition: BenchmarkRunDisposition) -> None:
        if type(disposition) is not BenchmarkRunDisposition:
            raise ValueError("disposition must be a BenchmarkRunDisposition")
        if self._disposition is not None:
            raise RunRecorderError("BenchmarkRunDisposition is already recorded")
        if self._pause_request is not None:
            raise RunRecorderError("pause evidence excludes BenchmarkRunDisposition")
        if self._raw_benchmark_run_outcome is None and self._run_abort is None:
            raise RunRecorderError("disposition requires BenchmarkRunOutcome or RunAbort")
        if self._run_abort is not None and disposition is BenchmarkRunDisposition.SCORED:
            raise PositionJournalStateError("RunAbort requires an excluded disposition")
        if (
            self._required_abort_disposition is not None
            and disposition is not self._required_abort_disposition
        ):
            raise PositionJournalStateError(
                "RunAbort incident requires "
                f"{self._required_abort_disposition.value} disposition"
            )
        self._append(disposition, task_position=None)
        self._disposition = disposition

    def record_memory_audit(self, verdict: MemoryAuditVerdict) -> None:
        if self._disposition is None:
            raise RunRecorderError("MemoryAudit requires a sealed run disposition")
        if verdict.disposition is not self._disposition:
            raise RunRecorderError("MemoryAudit disposition must match the sealed run disposition")
        if any(not journal.sealed for journal in self._journals.values()):
            raise RunRecorderError("MemoryAudit requires every reached position to be sealed")
        if self._memory_audit_verdict is not None:
            raise RunRecorderError("MemoryAuditVerdict is already recorded")
        self._append(verdict, task_position=None)
        self._memory_audit_verdict = verdict

    def record_summary_commitment(
        self,
        commitment: BenchmarkRunSummaryCommitment,
    ) -> None:
        """Fsync the one terminal summary commitment after all run facts are sealed."""

        if type(commitment) is not BenchmarkRunSummaryCommitment:
            raise TypeError("commitment must be a BenchmarkRunSummaryCommitment")
        with self._lock:
            if self._summary_commitment is not None:
                raise RunRecorderError("BenchmarkRunSummaryCommitment is already recorded")
            if self._disposition is None:
                raise RunRecorderError("summary commitment requires a sealed disposition")
            if self._memory_audit_verdict is None:
                raise RunRecorderError("summary commitment requires a sealed MemoryAudit")
            if any(not journal.sealed for journal in self._journals.values()):
                raise RunRecorderError(
                    "summary commitment requires every reached position to be sealed"
                )
            prefix = build_run_record_source_seal(tuple(self._envelopes))
            if (
                commitment.prefix_sha256 != prefix.sha256
                or commitment.prefix_byte_count != prefix.byte_count
                or commitment.prefix_record_count != prefix.record_count
            ):
                raise RunRecorderError(
                    "summary commitment prefix does not match current run records"
                )
            self._persist_envelope_locked(commitment, task_position=None)
            self._summary_commitment = commitment

    def record_scenario_regression_ledger(self, ledger: ScenarioRegressionLedger) -> None:
        if self._pause_request is not None:
            raise RunRecorderError("pause evidence excludes ScenarioRegressionLedger")
        if any(not journal.sealed for journal in self._journals.values()):
            raise RunRecorderError(
                "ScenarioRegressionLedger requires every reached position to be sealed"
            )
        if self._scenario_regression_ledger is not None:
            raise RunRecorderError("ScenarioRegressionLedger is already recorded")
        self._append(ledger, task_position=None)
        self._scenario_regression_ledger = ledger

    def record_failed_between_positions(
        self,
        *,
        after_task_position: int,
        before_task_position: int,
        incident: BenchmarkRunIncident,
    ) -> FailedBetweenPositions:
        if self._pause_request is not None:
            raise PositionJournalStateError("pause evidence excludes boundary failure")
        prior = self._journals.get(after_task_position)
        if prior is None or not prior.sealed:
            raise PositionJournalStateError("boundary failure requires a sealed prior position")
        if prior._raw_coding_task_result is None or not isinstance(
            prior._raw_coding_task_result.outcome, Completed
        ):
            raise PositionJournalStateError("boundary failure requires a completed prior position")
        if self.position_reached(before_task_position):
            raise PositionJournalStateError("boundary failure cannot reach the next position")
        if incident.kind is not IncidentKind.PROTOCOL or incident.actor not in {
            ProtocolActor.CANDIDATE,
            ProtocolActor.MECHANISM,
            ProtocolActor.UNKNOWN,
        }:
            raise PositionJournalStateError(
                "FailedBetweenPositions is only for candidate/mechanism protocol incidents"
            )
        if incident.earliest_affected_task_position is None or not incident.evidence_integrity:
            raise PositionJournalStateError(
                "boundary protocol incident requires trustworthy earliest-position evidence"
            )
        if incident.earliest_affected_task_position > after_task_position:
            raise PositionJournalStateError(
                "boundary incident earliest affected position must be an already sealed position"
            )
        if self._raw_benchmark_run_outcome is not None or self._run_abort is not None:
            raise PositionJournalStateError("raw BenchmarkRunOutcome is already recorded")
        outcome = FailedBetweenPositions(
            after_task_position=after_task_position,
            before_task_position=before_task_position,
            incident_id=incident.incident_id,
        )
        self._append(incident, task_position=None)
        self._append(outcome, task_position=None)
        self._raw_benchmark_run_outcome = outcome
        return outcome

    def _append(self, payload: RunRecordPayload, *, task_position: int | None) -> None:
        with self._lock:
            self._append_locked(payload, task_position=task_position)

    def _append_terminal_failure(
        self,
        *,
        event_id: str,
        failure: TerminalCodingTaskFailure,
        task_position: int,
    ) -> TerminalCodingTaskFailureEvent:
        with self._lock:
            event = TerminalCodingTaskFailureEvent(
                event_id=event_id,
                sequence_number=len(self._envelopes) + 1,
                failure=failure,
            )
            self._append_locked(event, task_position=task_position)
            return event

    def _record_reached_run_abort(
        self,
        abort: RunAbort,
        *,
        task_position: int,
        incidents: tuple[BenchmarkRunIncident, ...],
    ) -> None:
        if self._pause_request is not None:
            raise PositionJournalStateError("pause evidence excludes RunAbort")
        if self._run_abort is not None or self._raw_benchmark_run_outcome is not None:
            raise PositionJournalStateError("run already has BenchmarkRunOutcome or RunAbort")
        excluded_incidents = tuple(
            incident for incident in incidents if incident.kind is not IncidentKind.PROTOCOL
        )
        if not excluded_incidents:
            raise PositionJournalStateError(
                "reached RunAbort requires a recorded excluded incident"
            )
        matching_incidents = tuple(
            incident
            for incident in excluded_incidents
            if incident.evidence_integrity is abort.evidence_integrity
        )
        if not matching_incidents:
            raise PositionJournalStateError(
                "excluded incident and reached RunAbort evidence integrity must agree"
            )
        required_dispositions = {
            self._excluded_incident_disposition(
                incident,
                abort_label="reached RunAbort",
            )
            for incident in matching_incidents
        }
        if len(required_dispositions) != 1:
            raise PositionJournalStateError(
                "reached RunAbort has conflicting excluded incident dispositions"
            )
        required_disposition = required_dispositions.pop()
        self._append(abort, task_position=task_position)
        self._run_abort = abort
        self._required_abort_disposition = required_disposition

    @staticmethod
    def _excluded_incident_disposition(
        incident: BenchmarkRunIncident,
        *,
        abort_label: str,
    ) -> BenchmarkRunDisposition:
        disposition_by_kind = {
            IncidentKind.INFRASTRUCTURE: BenchmarkRunDisposition.INFRASTRUCTURE_INVALID,
            IncidentKind.BENCHMARK: BenchmarkRunDisposition.BENCHMARK_INVALID,
            IncidentKind.CONTAMINATION: BenchmarkRunDisposition.EXPERIMENT_CONTAMINATED,
        }
        actor_by_kind = {
            IncidentKind.INFRASTRUCTURE: IncidentActor.INFRASTRUCTURE,
            IncidentKind.BENCHMARK: IncidentActor.BENCHMARK,
            IncidentKind.CONTAMINATION: IncidentActor.EXPERIMENT,
        }
        required_disposition = disposition_by_kind.get(incident.kind)
        if required_disposition is None:
            raise PositionJournalStateError(
                f"{abort_label} requires an excluded infrastructure, benchmark, "
                "or contamination incident"
            )
        if incident.actor is not actor_by_kind[incident.kind]:
            raise PositionJournalStateError("incident actor does not match its excluded kind")
        return required_disposition

    def _append_locked(self, payload: RunRecordPayload, *, task_position: int | None) -> None:
        if self._summary_commitment is not None:
            raise RunRecorderError("summary commitment rejects every later record append")
        if isinstance(payload, BenchmarkRunSummaryCommitment):
            raise RunRecorderError(
                "BenchmarkRunSummaryCommitment must use record_summary_commitment"
            )
        self._persist_envelope_locked(payload, task_position=task_position)

    def _persist_envelope_locked(
        self,
        payload: RunRecordPayload,
        *,
        task_position: int | None,
    ) -> None:
        if self._persistence_failed:
            raise RunRecorderError("record persistence failed; recorder rejects every later append")
        candidate_envelope = RunRecordEnvelope(
            schema_version=1,
            record_id=self._record_id_factory(),
            sequence_number=len(self._envelopes) + 1,
            recorded_at_utc=self._clock(),
            task_position=task_position,
            payload=payload,
        )
        envelope: RunRecordEnvelope | None = None
        try:
            envelope = filter_run_record_envelope(candidate_envelope, self._secret_filter)
        except Exception:
            self._reject_future_persistence_locked()
        except BaseException:
            self._reject_future_persistence_locked()
            raise
        if envelope is None:
            raise RunRecordSecretFilteringError("run record secret inspection failed")
        encoded_envelope = encode_run_record_envelope(envelope)
        try:
            _require_record_file_seal(
                self._record_file,
                self._record_file_descriptor,
                self._record_file_seal,
            )
            _write_all(
                self._record_file_descriptor,
                encoded_envelope,
            )
            os.fsync(self._record_file_descriptor)
            _require_record_file_seal(
                self._record_file,
                self._record_file_descriptor,
                self._record_file_seal,
            )
            if self._record_file_name_needs_fsync:
                _fsync_directory(self._record_file.parent)
                self._record_file_name_needs_fsync = False
            self._envelopes.append(envelope)
        except BaseException:
            self._reject_future_persistence_locked()
            raise

    def _reject_future_persistence_locked(self) -> None:
        self._persistence_failed = True
        if self._record_file_finalizer.alive:
            with suppress(OSError):
                self._record_file_finalizer()


def _open_sealed_record_file(path: Path) -> tuple[int, _RecordFileSeal, bool]:
    no_follow = getattr(os, "O_NOFOLLOW", None)
    if no_follow is None:
        raise RunRecorderError("records.jsonl requires O_NOFOLLOW support")
    existing_metadata: os.stat_result | None
    try:
        existing_metadata = path.lstat()
    except FileNotFoundError:
        existing_metadata = None
    if existing_metadata is not None:
        if stat.S_ISLNK(existing_metadata.st_mode):
            raise RunRecorderError("records.jsonl must not be a symbolic link")
        if not stat.S_ISREG(existing_metadata.st_mode):
            raise RunRecorderError("records.jsonl must be a regular file")
        if existing_metadata.st_size:
            raise RunRecorderError("refusing to append without recovering an existing recorder")

    flags = os.O_WRONLY | os.O_APPEND | no_follow
    if existing_metadata is None:
        flags |= os.O_CREAT | os.O_EXCL
    try:
        descriptor = os.open(path, flags, 0o600)
    except OSError as error:
        raise RunRecorderError(
            "records.jsonl could not be opened without link following"
        ) from error
    try:
        opened_metadata = os.fstat(descriptor)
        path_metadata = path.lstat()
        seal = _RecordFileSeal.from_metadata(opened_metadata)
        if seal.file_type != stat.S_IFREG:
            raise RunRecorderError("records.jsonl must be a regular file")
        if seal.owner != os.geteuid():
            raise RunRecorderError("records.jsonl must be owned by the recorder process user")
        if seal.mode & 0o077:
            raise RunRecorderError("records.jsonl must use a private mode")
        if opened_metadata.st_size:
            raise RunRecorderError("refusing to append without recovering an existing recorder")
        if (
            existing_metadata is not None
            and _RecordFileSeal.from_metadata(existing_metadata) != seal
        ):
            raise RunRecorderError("records.jsonl identity changed while opening")
        if _RecordFileSeal.from_metadata(path_metadata) != seal:
            raise RunRecorderError("records.jsonl identity changed while opening")
        return descriptor, seal, existing_metadata is None
    except BaseException:
        os.close(descriptor)
        raise


def _require_record_file_seal(
    path: Path,
    descriptor: int,
    expected: _RecordFileSeal,
) -> None:
    try:
        path_metadata = path.lstat()
        opened_metadata = os.fstat(descriptor)
    except OSError as error:
        raise RunRecorderError(
            "records.jsonl identity changed after recorder initialization"
        ) from error
    path_seal = _RecordFileSeal.from_metadata(path_metadata)
    opened_seal = _RecordFileSeal.from_metadata(opened_metadata)
    if path_seal.file_type != stat.S_IFREG or (
        path_seal.device != expected.device
        or path_seal.inode != expected.inode
        or opened_seal.device != expected.device
        or opened_seal.inode != expected.inode
        or opened_seal.file_type != stat.S_IFREG
    ):
        raise RunRecorderError("records.jsonl identity changed after recorder initialization")
    if path_seal.mode != expected.mode or opened_seal.mode != expected.mode:
        raise RunRecorderError("records.jsonl mode changed after recorder initialization")
    if path_seal.owner != expected.owner or opened_seal.owner != expected.owner:
        raise RunRecorderError("records.jsonl owner changed after recorder initialization")


def _write_all(descriptor: int, payload: bytes) -> None:
    remaining = memoryview(payload)
    while remaining:
        written = os.write(descriptor, remaining)
        if written <= 0:
            raise RunRecorderError("records.jsonl stopped accepting append bytes")
        remaining = remaining[written:]


def _fsync_directory(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
