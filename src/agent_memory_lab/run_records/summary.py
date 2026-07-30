"""Explicit, reversible JSON wire for sealed post-audit BenchmarkRun summaries."""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import Any

from agent_memory_lab.memory.audit import derive_effective_outcomes_from_audit
from agent_memory_lab.metrics.efficiency import derive_run_efficiency_evidence
from agent_memory_lab.metrics.run_evidence import derive_run_regression_evidence
from agent_memory_lab.models.audit import MemoryAuditStatus, MemoryAuditVerdict
from agent_memory_lab.models.benchmark import GuardVisibility, RepositoryScenario
from agent_memory_lab.models.metrics import (
    AgentPhaseEfficiencyEvidence,
    BenchmarkRunIdentity,
    BenchmarkRunSummary,
    RegressionComparisonEvidence,
    RegressionComparisonKind,
    RegressionEpisodeEvidence,
    RegressionEpisodeOutcome,
    RunEfficiencyEvidence,
    RunPositionMarkers,
    RunRecordSourceSeal,
    RunRegressionEvidence,
)
from agent_memory_lab.models.outcomes import (
    BenchmarkRunDisposition,
    BenchmarkRunIncident,
    BenchmarkRunOutcome,
    CodingTaskOutcome,
    CodingTaskResult,
    Completed,
    CompletedBenchmarkRun,
    EffectiveBenchmarkRunOutcome,
    EffectiveCodingTaskResult,
    EffectiveCompletedBenchmarkRun,
    EffectiveFailedAt,
    Exhausted,
    FailedAt,
    FailedBetweenPositions,
    IncidentActor,
    IncidentKind,
    MechanismFailed,
    MechanismFailurePhase,
    NotReached,
    ProtocolFailed,
    RunAbort,
    RunPartialState,
    RunPhase,
)
from agent_memory_lab.models.run_records import (
    AttemptRecord,
    BenchmarkRunSummaryCommitment,
    PartialAttemptRecord,
    PositionReached,
    PositionSealed,
    RunRecordEnvelope,
)
from agent_memory_lab.run_records.resume import BenchmarkRunFinalizationRecorder
from agent_memory_lab.run_records.source_seal import build_run_record_source_seal


class RunSummaryWireError(ValueError):
    """A sealed run summary cannot be decoded without inference."""


def produce_benchmark_run_summary(
    *,
    identity: BenchmarkRunIdentity,
    recorder: BenchmarkRunFinalizationRecorder,
    scenario: RepositoryScenario,
) -> BenchmarkRunSummary:
    """Derive, commit, and return one summary from recorder-owned run facts."""

    if type(identity) is not BenchmarkRunIdentity:
        raise TypeError("identity must be a BenchmarkRunIdentity")
    if not isinstance(recorder, BenchmarkRunFinalizationRecorder):
        raise TypeError("recorder must be a BenchmarkRunFinalizationRecorder")
    if type(scenario) is not RepositoryScenario:
        raise TypeError("scenario must be a RepositoryScenario")
    if identity.scenario_id != scenario.scenario_id:
        raise ValueError("run identity scenario does not match RepositoryScenario")
    if identity.scenario_task_count != len(scenario.coding_tasks):
        raise ValueError("run identity task count does not match RepositoryScenario")
    records = recorder.envelopes
    if any(isinstance(record.payload, BenchmarkRunSummaryCommitment) for record in records):
        raise ValueError("BenchmarkRun summary commitment is already recorded")
    prefix_seal = build_run_record_source_seal(records)
    disposition, verdict = _recorded_disposition_and_audit(records)
    markers = _recorded_position_markers(records, identity.scenario_task_count)
    raw_run_outcome, run_abort = _recorded_terminal_source(records, disposition)
    incidents = _recorded_incidents(records)
    if raw_run_outcome is None:
        if run_abort is None:
            raise ValueError("outcome-less summary requires a recorded RunAbort")
        _validate_abort_only_coding_task_results(records, markers, run_abort)
        raw_results = None
        effective_results = None
        effective_run_outcome = None
        effective_outcome_incident = None
    else:
        raw_results = _derive_raw_coding_task_results(
            records,
            markers,
            identity.scenario_task_count,
        )
        effective_outcome_incident = _referenced_incident(raw_run_outcome, records)
        try:
            effective_results, effective_run_outcome = derive_effective_outcomes_from_audit(
                verdict=verdict,
                raw_results=raw_results,
                raw_run_outcome=raw_run_outcome,
                incidents=incidents,
            )
        except (TypeError, ValueError) as error:
            raise ValueError(
                f"cannot derive effective outcomes from recorded facts: {error}"
            ) from error
    agent_efficiency = _agent_efficiency_evidence(records)
    derived_efficiency = derive_run_efficiency_evidence(agent_efficiency)
    provisional_summary = BenchmarkRunSummary(
        identity=identity,
        record_source_seal=prefix_seal,
        disposition=disposition,
        audit_verdict=verdict,
        position_markers=markers,
        raw_coding_task_results=raw_results,
        raw_benchmark_run_outcome=raw_run_outcome,
        effective_coding_task_results=effective_results,
        effective_benchmark_run_outcome=effective_run_outcome,
        regression_evidence=derive_run_regression_evidence(scenario, records),
        efficiency_evidence=derived_efficiency,
        effective_outcome_incident=effective_outcome_incident,
        agent_phase_efficiency_evidence=agent_efficiency,
        run_abort=run_abort,
    )
    validate_benchmark_run_summary_integrity(provisional_summary)
    commitment = BenchmarkRunSummaryCommitment(
        commitment_version=1,
        prefix_sha256=prefix_seal.sha256,
        prefix_byte_count=prefix_seal.byte_count,
        prefix_record_count=prefix_seal.record_count,
        summary_semantic_sha256=benchmark_run_summary_semantic_sha256(provisional_summary),
    )
    recorder.record_summary_commitment(commitment)
    summary = replace(
        provisional_summary,
        record_source_seal=build_run_record_source_seal(recorder.envelopes),
    )
    validate_benchmark_run_summary_integrity(summary)
    return summary


def benchmark_run_summary_semantic_sha256(summary: BenchmarkRunSummary) -> str:
    """Hash every score/report semantic while excluding only the final source seal."""

    if type(summary) is not BenchmarkRunSummary:
        raise TypeError("summary must be a BenchmarkRunSummary")
    semantic_projection = _summary_json(summary)
    del semantic_projection["record_source_seal"]
    encoded = json.dumps(
        semantic_projection,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _recorded_disposition_and_audit(
    records: tuple[RunRecordEnvelope, ...],
) -> tuple[BenchmarkRunDisposition, MemoryAuditVerdict]:
    dispositions = tuple(
        record for record in records if isinstance(record.payload, BenchmarkRunDisposition)
    )
    audits = tuple(record for record in records if isinstance(record.payload, MemoryAuditVerdict))
    if len(dispositions) != 1:
        raise ValueError("records require exactly one BenchmarkRunDisposition")
    if len(audits) != 1:
        raise ValueError("records require exactly one MemoryAuditVerdict")
    disposition_record = dispositions[0]
    audit_record = audits[0]
    if disposition_record.task_position is not None or audit_record.task_position is not None:
        raise ValueError("run disposition and MemoryAudit must be run-level records")
    if disposition_record.sequence_number >= audit_record.sequence_number:
        raise ValueError("MemoryAuditVerdict must follow BenchmarkRunDisposition")
    disposition = disposition_record.payload
    verdict = audit_record.payload
    if verdict.disposition is not disposition:
        raise ValueError("recorded disposition does not match MemoryAuditVerdict")
    return disposition, verdict


def _recorded_position_markers(
    records: tuple[RunRecordEnvelope, ...],
    task_count: int,
) -> RunPositionMarkers:
    reached: list[int] = []
    sealed: list[int] = []
    for record in records:
        payload = record.payload
        if isinstance(payload, PositionReached):
            if record.task_position != payload.task_position:
                raise ValueError("PositionReached envelope position does not match payload")
            reached.append(payload.task_position)
        elif isinstance(payload, PositionSealed):
            if record.task_position != payload.task_position:
                raise ValueError("PositionSealed envelope position does not match payload")
            sealed.append(payload.task_position)
    if reached and reached[-1] > task_count:
        raise ValueError("PositionReached exceeds the RepositoryScenario task count")
    return RunPositionMarkers(tuple(reached), tuple(sealed))


def _recorded_terminal_source(
    records: tuple[RunRecordEnvelope, ...],
    disposition: BenchmarkRunDisposition,
) -> tuple[BenchmarkRunOutcome | None, RunAbort | None]:
    outcome_records = tuple(
        record
        for record in records
        if isinstance(record.payload, (CompletedBenchmarkRun, FailedAt, FailedBetweenPositions))
    )
    abort_records = tuple(record for record in records if isinstance(record.payload, RunAbort))
    if len(outcome_records) > 1:
        raise ValueError("records contain multiple BenchmarkRunOutcome values")
    if len(abort_records) > 1:
        raise ValueError("records contain multiple RunAbort values")
    if len(outcome_records) + len(abort_records) != 1:
        raise ValueError("records require exactly one BenchmarkRunOutcome or RunAbort")
    if disposition is BenchmarkRunDisposition.SCORED and abort_records:
        raise ValueError("Scored BenchmarkRun cannot use RunAbort as its terminal source")
    disposition_sequence = next(
        record.sequence_number
        for record in records
        if isinstance(record.payload, BenchmarkRunDisposition)
    )
    terminal_record = outcome_records[0] if outcome_records else abort_records[0]
    if terminal_record.sequence_number >= disposition_sequence:
        raise ValueError("terminal run source must precede BenchmarkRunDisposition")
    if outcome_records and outcome_records[0].task_position is not None:
        raise ValueError("BenchmarkRunOutcome must be a run-level record")
    if abort_records:
        abort_record = abort_records[0]
        abort = abort_record.payload
        if abort_record.task_position != abort.reached_task_position:
            raise ValueError("RunAbort envelope position does not match reached_task_position")
    return (
        None if not outcome_records else outcome_records[0].payload,
        None if not abort_records else abort_records[0].payload,
    )


def _derive_raw_coding_task_results(
    records: tuple[RunRecordEnvelope, ...],
    markers: RunPositionMarkers,
    task_count: int,
) -> tuple[CodingTaskResult, ...]:
    by_position = _recorded_coding_task_results(records, markers)
    if set(by_position) != set(markers.reached_positions):
        raise ValueError("each PositionReached requires exactly one CodingTaskResult")
    return tuple(
        by_position.get(position, CodingTaskResult(position, None, NotReached()))
        for position in range(1, task_count + 1)
    )


def _validate_abort_only_coding_task_results(
    records: tuple[RunRecordEnvelope, ...],
    markers: RunPositionMarkers,
    abort: RunAbort,
) -> None:
    by_position = _recorded_coding_task_results(records, markers)
    expected_positions = markers.reached_positions
    if abort.reached_task_position is not None:
        if not expected_positions or expected_positions[-1] != abort.reached_task_position:
            raise ValueError("reached RunAbort must target the last PositionReached")
        expected_positions = expected_positions[:-1]
    if tuple(by_position) != expected_positions:
        raise ValueError("RunAbort records require an exact completed CodingTask prefix")
    if any(not isinstance(result.outcome, Completed) for result in by_position.values()):
        raise ValueError("CodingTask results before RunAbort must all be Completed")


def _recorded_coding_task_results(
    records: tuple[RunRecordEnvelope, ...],
    markers: RunPositionMarkers,
) -> dict[int, CodingTaskResult]:
    by_position: dict[int, CodingTaskResult] = {}
    for record in records:
        payload = record.payload
        if not isinstance(payload, CodingTaskResult):
            continue
        if record.task_position != payload.task_position:
            raise ValueError("CodingTaskResult envelope position does not match payload")
        if payload.task_position in by_position:
            raise ValueError("each reached position requires exactly one CodingTaskResult")
        if not markers.reached(payload.task_position):
            raise ValueError("CodingTaskResult cannot exist without PositionReached")
        by_position[payload.task_position] = payload
    return by_position


def _recorded_incidents(
    records: tuple[RunRecordEnvelope, ...],
) -> dict[str, BenchmarkRunIncident]:
    incidents: dict[str, BenchmarkRunIncident] = {}
    for record in records:
        payload = record.payload
        if not isinstance(payload, BenchmarkRunIncident):
            continue
        if payload.incident_id in incidents:
            raise ValueError("BenchmarkRunIncident ids must be unique within records")
        incidents[payload.incident_id] = payload
    return incidents


def write_benchmark_run_summary(
    summary: BenchmarkRunSummary,
    destination: Path,
) -> None:
    if type(summary) is not BenchmarkRunSummary:
        raise TypeError("summary must be a BenchmarkRunSummary")
    validate_benchmark_run_summary_integrity(summary)
    destination.parent.mkdir(parents=True, exist_ok=True)
    encoded = (
        json.dumps(
            _summary_json(summary),
            sort_keys=True,
            indent=2,
            ensure_ascii=False,
        )
        + "\n"
    )
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(destination, flags, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        stream.write(encoded)
        stream.flush()
        os.fsync(stream.fileno())


def load_benchmark_run_summary(path: Path) -> BenchmarkRunSummary:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        root = _mapping(value, "run summary")
        if root.get("schema_version") != 1:
            raise RunSummaryWireError("run summary schema_version must be 1")
        if "run_efficiency_measurement" in root:
            raise RunSummaryWireError("run efficiency measurement has no authoritative producer")
        raw_value = root.get("raw")
        effective_value = root.get("effective")
        if raw_value is None:
            raw = None
            raw_results = None
            raw_run_outcome = None
        else:
            raw = _mapping(raw_value, "raw")
            raw_results = tuple(
                _decode_raw_result(item)
                for item in _list(raw.get("coding_task_results"), "raw coding_task_results")
            )
            raw_run_outcome = _decode_raw_run_outcome(raw.get("benchmark_run_outcome"))
        if effective_value is None:
            effective = None
            effective_results = None
            effective_run_outcome = None
        else:
            effective = _mapping(effective_value, "effective")
            effective_results = tuple(
                _decode_effective_result(item)
                for item in _list(
                    effective.get("coding_task_results"),
                    "effective coding_task_results",
                )
            )
            effective_run_outcome = _decode_effective_run_outcome(
                effective.get("benchmark_run_outcome")
            )
        identity = _decode_identity(root.get("identity"))
        disposition = _enum(
            BenchmarkRunDisposition,
            root.get("disposition"),
            "disposition",
        )
        audit = _decode_audit(root.get("audit_verdict"))
        markers = _mapping(root.get("position_markers"), "position_markers")
        summary = BenchmarkRunSummary(
            identity=identity,
            record_source_seal=_decode_record_source_seal(root.get("record_source_seal")),
            disposition=disposition,
            audit_verdict=audit,
            position_markers=RunPositionMarkers(
                _integer_tuple(markers.get("reached_positions"), "reached_positions"),
                _integer_tuple(markers.get("sealed_positions"), "sealed_positions"),
            ),
            raw_coding_task_results=raw_results,
            raw_benchmark_run_outcome=raw_run_outcome,
            effective_coding_task_results=effective_results,
            effective_benchmark_run_outcome=effective_run_outcome,
            regression_evidence=_decode_regression_evidence(root.get("regression_evidence")),
            efficiency_evidence=_decode_efficiency_evidence(root.get("efficiency_evidence")),
            effective_outcome_incident=_decode_optional_incident(
                root.get("effective_outcome_incident")
            ),
            agent_phase_efficiency_evidence=_decode_agent_efficiency_evidence(
                root.get("agent_phase_efficiency_evidence")
            ),
            run_abort=_decode_optional_run_abort(root.get("run_abort")),
        )
        validate_benchmark_run_summary_integrity(summary)
        return summary
    except RunSummaryWireError:
        raise
    except (KeyError, TypeError, ValueError) as error:
        raise RunSummaryWireError(str(error)) from error


def validate_benchmark_run_summary_integrity(
    summary: BenchmarkRunSummary,
) -> None:
    if type(summary.record_source_seal) is not RunRecordSourceSeal:
        raise RunSummaryWireError("summary requires a typed record source seal")
    has_outcomes = summary.raw_coding_task_results is not None
    outcome_presence = (
        has_outcomes,
        summary.raw_benchmark_run_outcome is not None,
        summary.effective_coding_task_results is not None,
        summary.effective_benchmark_run_outcome is not None,
    )
    if len(set(outcome_presence)) != 1:
        raise RunSummaryWireError(
            "raw and effective CodingTask and BenchmarkRun outcomes must be present together"
        )
    if summary.disposition is BenchmarkRunDisposition.SCORED:
        if summary.run_abort is not None:
            raise RunSummaryWireError("Scored BenchmarkRun cannot retain a RunAbort")
        if not has_outcomes:
            raise RunSummaryWireError(
                "Scored BenchmarkRun requires complete raw/effective outcomes"
            )
    else:
        terminal_source_count = int(has_outcomes) + int(summary.run_abort is not None)
        if terminal_source_count != 1:
            raise RunSummaryWireError(
                "excluded BenchmarkRun requires exactly one terminal source: "
                "RunAbort or a complete outcome bundle"
            )
        if summary.run_abort is not None:
            _validate_abort_only_audit_source(summary)
            _validate_run_abort_against_markers(summary)

    incident = summary.effective_outcome_incident
    raw_outcome = summary.raw_benchmark_run_outcome
    if isinstance(raw_outcome, FailedBetweenPositions) and (
        incident is None or incident.incident_id != raw_outcome.incident_id
    ):
        raise RunSummaryWireError("FailedBetweenPositions must retain its sealed incident")
    if incident is not None and not isinstance(raw_outcome, FailedBetweenPositions):
        raise RunSummaryWireError("effective-outcome incident must match FailedBetweenPositions")
    if has_outcomes:
        raw_results = summary.raw_coding_task_results
        effective_results = summary.effective_coding_task_results
        effective_run_outcome = summary.effective_benchmark_run_outcome
        if (
            raw_results is None
            or raw_outcome is None
            or effective_results is None
            or effective_run_outcome is None
        ):
            raise RunSummaryWireError("outcome presence invariant was violated")
        _validate_result_positions(
            raw_results,
            summary.identity.scenario_task_count,
            "raw",
        )
        _validate_result_positions(
            effective_results,
            summary.identity.scenario_task_count,
            "effective",
        )
        if (
            len(raw_results) != summary.identity.scenario_task_count
            or len(effective_results) != summary.identity.scenario_task_count
        ):
            raise RunSummaryWireError(
                "a complete outcome bundle requires every CodingTask position"
            )
        if isinstance(raw_outcome, FailedBetweenPositions):
            if summary.position_markers.reached(raw_outcome.before_task_position):
                raise RunSummaryWireError(
                    "FailedBetweenPositions before position must not be reached"
                )
            if not summary.position_markers.reached(raw_outcome.after_task_position):
                raise RunSummaryWireError(
                    "FailedBetweenPositions after position must be reached and sealed"
                )
        _validate_raw_outcomes_against_markers(summary.position_markers, raw_results)
        _validate_raw_run_outcome(
            raw_outcome,
            raw_results,
            summary.identity.scenario_task_count,
        )
        _validate_effective_run_outcome(
            effective_run_outcome,
            effective_results,
            summary.identity.scenario_task_count,
        )
        incidents = {} if incident is None else {incident.incident_id: incident}
        try:
            expected_results, expected_run_outcome = derive_effective_outcomes_from_audit(
                verdict=summary.audit_verdict,
                raw_results=raw_results,
                raw_run_outcome=raw_outcome,
                incidents=incidents,
            )
        except (TypeError, ValueError) as error:
            raise RunSummaryWireError(
                f"cannot reproduce deterministic MemoryAudit derivation: {error}"
            ) from error
        if effective_results != expected_results or effective_run_outcome != expected_run_outcome:
            raise RunSummaryWireError(
                "effective outcomes do not match deterministic MemoryAudit derivation"
            )
    elif incident is not None:
        raise RunSummaryWireError("an outcome-less RunAbort cannot retain an outcome incident")
    expected_efficiency = derive_run_efficiency_evidence(summary.agent_phase_efficiency_evidence)
    if summary.efficiency_evidence != expected_efficiency:
        raise RunSummaryWireError("efficiency totals do not match sealed source evidence")
    persistent_outcomes = {
        RegressionEpisodeOutcome.PERSISTENT,
        RegressionEpisodeOutcome.RECOVERY_UNKNOWN,
    }
    expected_persistent_visible = sum(
        episode.visibility is GuardVisibility.VISIBLE and episode.outcome in persistent_outcomes
        for episode in summary.regression_evidence.episodes
    )
    expected_persistent_hidden = sum(
        episode.visibility is GuardVisibility.HIDDEN and episode.outcome in persistent_outcomes
        for episode in summary.regression_evidence.episodes
    )
    if (
        summary.regression_evidence.persistent_visible_count != expected_persistent_visible
        or summary.regression_evidence.persistent_hidden_count != expected_persistent_hidden
    ):
        raise RunSummaryWireError(
            "persistent regression counts do not match sealed episode evidence"
        )


def _validate_run_abort_against_markers(summary: BenchmarkRunSummary) -> None:
    abort = summary.run_abort
    if abort is None:
        raise RunSummaryWireError("excluded BenchmarkRun requires a sealed RunAbort")
    task_count = summary.identity.scenario_task_count
    for position in (abort.target_task_position, abort.reached_task_position):
        if position is not None and position > task_count:
            raise RunSummaryWireError("RunAbort position exceeds the scenario task count")
    reached_positions = summary.position_markers.reached_positions
    if abort.target_task_position is None:
        if reached_positions:
            raise RunSummaryWireError("a pre-run RunAbort cannot retain reached positions")
        return
    if abort.reached_task_position is None:
        if abort.target_task_position != len(reached_positions) + 1:
            raise RunSummaryWireError(
                "an unreached RunAbort must target the next position after the reached prefix"
            )
        return
    if not reached_positions or abort.reached_task_position != reached_positions[-1]:
        raise RunSummaryWireError(
            "a reached RunAbort must identify the last authoritative reached position"
        )


def _validate_abort_only_audit_source(summary: BenchmarkRunSummary) -> None:
    expected = {
        BenchmarkRunDisposition.INFRASTRUCTURE_INVALID: (
            MemoryAuditStatus.RECORD_INVALID,
            IncidentActor.INFRASTRUCTURE,
        ),
        BenchmarkRunDisposition.BENCHMARK_INVALID: (
            MemoryAuditStatus.RECORD_INVALID,
            IncidentActor.BENCHMARK,
        ),
        BenchmarkRunDisposition.EXPERIMENT_CONTAMINATED: (
            MemoryAuditStatus.CONTAMINATED,
            IncidentActor.EXPERIMENT,
        ),
    }
    expected_status, expected_actor = expected[summary.disposition]
    verdict = summary.audit_verdict
    if verdict.status is not expected_status or verdict.actor is not expected_actor:
        raise RunSummaryWireError(
            "abort-only excluded BenchmarkRun audit status/actor contradict its disposition"
        )


def _validate_result_positions(
    results: tuple[CodingTaskResult, ...] | tuple[EffectiveCodingTaskResult, ...],
    task_count: int,
    label: str,
) -> None:
    positions = tuple(result.task_position for result in results)
    if positions != tuple(range(1, len(results) + 1)):
        raise RunSummaryWireError(f"{label} CodingTask results must be a consecutive prefix")
    if len(results) > task_count:
        raise RunSummaryWireError(f"{label} CodingTask results exceed the scenario task count")


def _validate_raw_outcomes_against_markers(
    markers: RunPositionMarkers,
    results: tuple[CodingTaskResult, ...],
) -> None:
    for result in results:
        reached = markers.reached(result.task_position)
        not_reached = isinstance(result.outcome, NotReached)
        if reached == not_reached:
            raise RunSummaryWireError(
                "raw CodingTask outcomes contradict authoritative PositionReached markers"
            )


def _validate_raw_run_outcome(
    outcome: BenchmarkRunOutcome,
    results: tuple[CodingTaskResult, ...],
    task_count: int,
) -> None:
    if isinstance(outcome, CompletedBenchmarkRun):
        _validate_completed_run_results(outcome, results, task_count)
        return
    if isinstance(outcome, FailedAt):
        _validate_failed_at_results(outcome.task_position, outcome.outcome, results, "FailedAt")
        return
    _validate_failed_between_results(outcome, results)


def _validate_effective_run_outcome(
    outcome: EffectiveBenchmarkRunOutcome,
    results: tuple[EffectiveCodingTaskResult, ...],
    task_count: int,
) -> None:
    if isinstance(outcome, EffectiveCompletedBenchmarkRun):
        _validate_completed_run_results(outcome, results, task_count)
        return
    _validate_failed_at_results(
        outcome.task_position,
        outcome.outcome,
        results,
        "EffectiveFailedAt",
    )


def _validate_completed_run_results(
    outcome: CompletedBenchmarkRun | EffectiveCompletedBenchmarkRun,
    results: tuple[CodingTaskResult, ...] | tuple[EffectiveCodingTaskResult, ...],
    task_count: int,
) -> None:
    if len(results) != task_count or any(
        not isinstance(result.outcome, Completed) for result in results
    ):
        raise RunSummaryWireError(
            f"{type(outcome).__name__} requires every CodingTask result to be Completed"
        )


def _validate_failed_at_results(
    task_position: int,
    failure: CodingTaskOutcome,
    results: tuple[CodingTaskResult, ...] | tuple[EffectiveCodingTaskResult, ...],
    label: str,
) -> None:
    if task_position > len(results):
        raise RunSummaryWireError(f"{label} task position has no matching CodingTask result")
    for result in results:
        if result.task_position < task_position:
            matches = isinstance(result.outcome, Completed)
        elif result.task_position == task_position:
            matches = result.outcome == failure
        else:
            matches = isinstance(result.outcome, NotReached)
        if not matches:
            raise RunSummaryWireError(f"{label} contradicts its CodingTask result vector")


def _validate_failed_between_results(
    outcome: FailedBetweenPositions,
    results: tuple[CodingTaskResult, ...],
) -> None:
    if outcome.before_task_position > len(results):
        raise RunSummaryWireError(
            "FailedBetweenPositions before position has no raw CodingTask result"
        )
    for result in results:
        if result.task_position <= outcome.after_task_position:
            matches = isinstance(result.outcome, Completed)
        else:
            matches = isinstance(result.outcome, NotReached)
        if not matches:
            raise RunSummaryWireError(
                "FailedBetweenPositions contradicts its raw CodingTask result vector"
            )


def _referenced_incident(
    raw_outcome: BenchmarkRunOutcome,
    records: tuple[RunRecordEnvelope, ...],
) -> BenchmarkRunIncident | None:
    if not isinstance(raw_outcome, FailedBetweenPositions):
        return None
    matching = tuple(
        record.payload
        for record in records
        if isinstance(record.payload, BenchmarkRunIncident)
        and record.payload.incident_id == raw_outcome.incident_id
    )
    if len(matching) != 1:
        raise ValueError("FailedBetweenPositions requires exactly one matching sealed incident")
    return matching[0]


def _agent_efficiency_evidence(
    records: tuple[RunRecordEnvelope, ...],
) -> tuple[AgentPhaseEfficiencyEvidence, ...]:
    evidence = []
    for record in records:
        payload = record.payload
        if not isinstance(payload, (AttemptRecord, PartialAttemptRecord)):
            continue
        evidence.append(
            AgentPhaseEfficiencyEvidence(
                record_id=record.record_id,
                attempt_id=payload.attempt_id,
                model_turn_count=(
                    payload.agent_result.model_turn_count
                    if payload.agent_result.model_turn_count_observed
                    else None
                ),
                tool_action_count=(
                    payload.agent_result.tool_action_count
                    if payload.agent_result.tool_action_count_observed
                    else None
                ),
                total_token_usage=(
                    payload.phase_evidence.model_usage.total_tokens
                    if payload.phase_evidence.model_usage.usage_observed
                    else None
                ),
            )
        )
    return tuple(evidence)


def _summary_json(summary: BenchmarkRunSummary) -> dict[str, Any]:
    identity = summary.identity
    verdict = summary.audit_verdict
    return {
        "schema_version": 1,
        "record_source_seal": {
            "sha256": summary.record_source_seal.sha256,
            "byte_count": summary.record_source_seal.byte_count,
            "record_count": summary.record_source_seal.record_count,
        },
        "identity": {
            field: getattr(identity, field)
            for field in (
                "run_id",
                "plan_id",
                "suite_id",
                "suite_version",
                "suite_content_sha256",
                "scenario_id",
                "scenario_content_sha256",
                "coding_agent_id",
                "variant_id",
                "mechanism_id",
                "block_id",
                "repetition",
                "planned_ordinal",
                "scenario_task_count",
            )
        },
        "disposition": summary.disposition.value,
        "run_abort": _optional_run_abort_json(summary.run_abort),
        "audit_verdict": {
            "benchmark_run_id": verdict.benchmark_run_id,
            "status": verdict.status.value,
            "actor": None if verdict.actor is None else verdict.actor.value,
            "disposition": verdict.disposition.value,
            "earliest_affected_task_position": verdict.earliest_affected_task_position,
            "reason": verdict.reason,
        },
        "effective_outcome_incident": _optional_incident_json(summary.effective_outcome_incident),
        "agent_phase_efficiency_evidence": [
            {
                "record_id": evidence.record_id,
                "attempt_id": evidence.attempt_id,
                "model_turn_count": evidence.model_turn_count,
                "tool_action_count": evidence.tool_action_count,
                "total_token_usage": evidence.total_token_usage,
            }
            for evidence in summary.agent_phase_efficiency_evidence
        ],
        "position_markers": {
            "reached_positions": list(summary.position_markers.reached_positions),
            "sealed_positions": list(summary.position_markers.sealed_positions),
        },
        "raw": (
            None
            if summary.raw_coding_task_results is None
            else {
                "coding_task_results": [
                    _raw_result_json(result) for result in summary.raw_coding_task_results
                ],
                "benchmark_run_outcome": _raw_run_outcome_json(summary.raw_benchmark_run_outcome),
            }
        ),
        "effective": (
            None
            if summary.effective_coding_task_results is None
            else {
                "coding_task_results": [
                    _effective_result_json(result)
                    for result in summary.effective_coding_task_results
                ],
                "benchmark_run_outcome": _effective_run_outcome_json(
                    summary.effective_benchmark_run_outcome
                ),
            }
        ),
        "regression_evidence": _regression_evidence_json(summary.regression_evidence),
        "efficiency_evidence": {
            "agent_model_turn_count": (summary.efficiency_evidence.agent_model_turn_count),
            "agent_tool_action_count": (summary.efficiency_evidence.agent_tool_action_count),
            "total_token_usage": summary.efficiency_evidence.total_token_usage,
            "end_to_end_latency_seconds": (summary.efficiency_evidence.end_to_end_latency_seconds),
            "total_cost_usd": (
                None
                if summary.efficiency_evidence.total_cost_usd is None
                else str(summary.efficiency_evidence.total_cost_usd)
            ),
        },
    }


def _outcome_json(outcome: CodingTaskOutcome) -> dict[str, Any]:
    if isinstance(outcome, Completed):
        return {"type": "Completed"}
    if isinstance(outcome, Exhausted):
        return {"type": "Exhausted", "max_attempts": outcome.max_attempts}
    if isinstance(outcome, MechanismFailed):
        return {"type": "MechanismFailed", "phase": outcome.phase.value}
    if isinstance(outcome, ProtocolFailed):
        return {
            "type": "ProtocolFailed",
            "actor": outcome.actor.value,
            "reason": outcome.reason,
        }
    if isinstance(outcome, NotReached):
        return {"type": "NotReached"}
    raise TypeError(f"unsupported CodingTask outcome: {type(outcome).__name__}")


def _decode_outcome(value: Any) -> CodingTaskOutcome:
    raw = _mapping(value, "CodingTask outcome")
    outcome_type = raw.get("type")
    if not isinstance(outcome_type, str) or not outcome_type:
        raise RunSummaryWireError("CodingTask outcome type must be explicit")
    if outcome_type == "Completed":
        return Completed()
    if outcome_type == "Exhausted":
        return Exhausted(_integer(raw.get("max_attempts"), "max_attempts"))
    if outcome_type == "MechanismFailed":
        return MechanismFailed(_enum(MechanismFailurePhase, raw.get("phase"), "phase"))
    if outcome_type == "ProtocolFailed":
        actor = _enum(IncidentActor, raw.get("actor"), "actor")
        reason = raw.get("reason")
        if not isinstance(reason, str) or not reason:
            raise RunSummaryWireError("ProtocolFailed reason must be a string")
        return ProtocolFailed(actor, reason)
    if outcome_type == "NotReached":
        return NotReached()
    raise RunSummaryWireError(f"unsupported CodingTask outcome type: {outcome_type}")


def _raw_result_json(result: CodingTaskResult) -> dict[str, Any]:
    return {
        "task_position": result.task_position,
        "first_green_attempt": result.first_green_attempt,
        "primary_failure_event_id": result.primary_failure_event_id,
        "outcome": _outcome_json(result.outcome),
    }


def _decode_raw_result(value: Any) -> CodingTaskResult:
    raw = _mapping(value, "raw CodingTask result")
    return CodingTaskResult(
        task_position=_integer(raw.get("task_position"), "task_position"),
        first_green_attempt=_optional_integer(
            raw.get("first_green_attempt"),
            "first_green_attempt",
        ),
        outcome=_decode_outcome(raw.get("outcome")),
        primary_failure_event_id=_optional_string(
            raw.get("primary_failure_event_id"),
            "primary_failure_event_id",
        ),
    )


def _effective_result_json(result: EffectiveCodingTaskResult) -> dict[str, Any]:
    return {
        "task_position": result.task_position,
        "first_green_attempt": result.first_green_attempt,
        "outcome": _outcome_json(result.outcome),
    }


def _decode_effective_result(value: Any) -> EffectiveCodingTaskResult:
    raw = _mapping(value, "effective CodingTask result")
    return EffectiveCodingTaskResult(
        task_position=_integer(raw.get("task_position"), "task_position"),
        first_green_attempt=_optional_integer(
            raw.get("first_green_attempt"),
            "first_green_attempt",
        ),
        outcome=_decode_outcome(raw.get("outcome")),
    )


def _raw_run_outcome_json(outcome: BenchmarkRunOutcome) -> dict[str, Any]:
    if isinstance(outcome, CompletedBenchmarkRun):
        return {"type": "CompletedBenchmarkRun"}
    if isinstance(outcome, FailedAt):
        return {
            "type": "FailedAt",
            "task_position": outcome.task_position,
            "outcome": _outcome_json(outcome.outcome),
        }
    if isinstance(outcome, FailedBetweenPositions):
        return {
            "type": "FailedBetweenPositions",
            "after_task_position": outcome.after_task_position,
            "before_task_position": outcome.before_task_position,
            "incident_id": outcome.incident_id,
        }
    raise TypeError(f"unsupported raw run outcome: {type(outcome).__name__}")


def _decode_raw_run_outcome(value: Any) -> BenchmarkRunOutcome:
    raw = _mapping(value, "raw BenchmarkRun outcome")
    outcome_type = raw.get("type")
    if outcome_type == "CompletedBenchmarkRun":
        return CompletedBenchmarkRun()
    if outcome_type == "FailedAt":
        return FailedAt(
            _integer(raw.get("task_position"), "task_position"),
            _decode_outcome(raw.get("outcome")),
        )
    if outcome_type == "FailedBetweenPositions":
        return FailedBetweenPositions(
            _integer(raw.get("after_task_position"), "after_task_position"),
            _integer(raw.get("before_task_position"), "before_task_position"),
            _string(raw.get("incident_id"), "incident_id"),
        )
    raise RunSummaryWireError("raw BenchmarkRun outcome type must be explicit")


def _effective_run_outcome_json(
    outcome: EffectiveBenchmarkRunOutcome,
) -> dict[str, Any]:
    if isinstance(outcome, EffectiveCompletedBenchmarkRun):
        return {"type": "EffectiveCompletedBenchmarkRun"}
    if isinstance(outcome, EffectiveFailedAt):
        return {
            "type": "EffectiveFailedAt",
            "task_position": outcome.task_position,
            "outcome": _outcome_json(outcome.outcome),
        }
    raise TypeError(f"unsupported effective run outcome: {type(outcome).__name__}")


def _decode_effective_run_outcome(value: Any) -> EffectiveBenchmarkRunOutcome:
    raw = _mapping(value, "effective BenchmarkRun outcome")
    outcome_type = raw.get("type")
    if outcome_type == "EffectiveCompletedBenchmarkRun":
        return EffectiveCompletedBenchmarkRun()
    if outcome_type == "EffectiveFailedAt":
        return EffectiveFailedAt(
            _integer(raw.get("task_position"), "task_position"),
            _decode_outcome(raw.get("outcome")),
        )
    raise RunSummaryWireError("effective BenchmarkRun outcome type must be explicit")


def _optional_run_abort_json(abort: RunAbort | None) -> dict[str, Any] | None:
    if abort is None:
        return None
    return {
        "phase": abort.phase.value,
        "target_task_position": abort.target_task_position,
        "reached_task_position": abort.reached_task_position,
        "partial_state": abort.partial_state.value,
        "evidence_integrity": abort.evidence_integrity,
    }


def _decode_optional_run_abort(value: Any) -> RunAbort | None:
    if value is None:
        return None
    raw = _mapping(value, "run_abort")
    evidence_integrity = raw.get("evidence_integrity")
    if type(evidence_integrity) is not bool:
        raise RunSummaryWireError("RunAbort evidence_integrity must be a bool")
    return RunAbort(
        phase=_enum(RunPhase, raw.get("phase"), "RunAbort phase"),
        target_task_position=_optional_integer(
            raw.get("target_task_position"),
            "RunAbort target_task_position",
        ),
        reached_task_position=_optional_integer(
            raw.get("reached_task_position"),
            "RunAbort reached_task_position",
        ),
        partial_state=_enum(
            RunPartialState,
            raw.get("partial_state"),
            "RunAbort partial_state",
        ),
        evidence_integrity=evidence_integrity,
    )


def _optional_incident_json(
    incident: BenchmarkRunIncident | None,
) -> dict[str, Any] | None:
    if incident is None:
        return None
    return {
        "incident_id": incident.incident_id,
        "kind": incident.kind.value,
        "reason": incident.reason,
        "actor": incident.actor.value,
        "earliest_affected_task_position": (incident.earliest_affected_task_position),
        "evidence_integrity": incident.evidence_integrity,
    }


def _decode_optional_incident(value: Any) -> BenchmarkRunIncident | None:
    if value is None:
        return None
    raw = _mapping(value, "effective_outcome_incident")
    evidence_integrity = raw.get("evidence_integrity")
    if type(evidence_integrity) is not bool:
        raise RunSummaryWireError("incident evidence_integrity must be a bool")
    return BenchmarkRunIncident(
        incident_id=_string(raw.get("incident_id"), "incident_id"),
        kind=_enum(IncidentKind, raw.get("kind"), "incident kind"),
        reason=_string(raw.get("reason"), "incident reason"),
        actor=_enum(IncidentActor, raw.get("actor"), "incident actor"),
        earliest_affected_task_position=_optional_integer(
            raw.get("earliest_affected_task_position"),
            "earliest_affected_task_position",
        ),
        evidence_integrity=evidence_integrity,
    )


def _decode_agent_efficiency_evidence(
    value: Any,
) -> tuple[AgentPhaseEfficiencyEvidence, ...]:
    return tuple(
        AgentPhaseEfficiencyEvidence(
            record_id=_string(raw.get("record_id"), "record_id"),
            attempt_id=_string(raw.get("attempt_id"), "attempt_id"),
            model_turn_count=_optional_non_negative_integer(
                raw.get("model_turn_count"),
                "model_turn_count",
            ),
            tool_action_count=_optional_non_negative_integer(
                raw.get("tool_action_count"),
                "tool_action_count",
            ),
            total_token_usage=_optional_non_negative_integer(
                raw.get("total_token_usage"),
                "total_token_usage",
            ),
        )
        for raw in (
            _mapping(item, "Agent phase efficiency evidence")
            for item in _list(value, "agent_phase_efficiency_evidence")
        )
    )


def _regression_evidence_json(evidence: RunRegressionEvidence) -> dict[str, Any]:
    return {
        "comparisons": [
            {
                "kind": comparison.kind.value,
                "task_position": comparison.task_position,
                "attempt_number": comparison.attempt_number,
                "required_partitions": _partitions_json(comparison.required_partitions),
                "comparable_partitions": _partitions_json(comparison.comparable_partitions),
                "introduced_partitions": _partitions_json(comparison.introduced_partitions),
            }
            for comparison in evidence.comparisons
        ],
        "coverage_incomplete_guard_ids": list(evidence.coverage_incomplete_guard_ids),
        "persistent_visible_count": evidence.persistent_visible_count,
        "persistent_hidden_count": evidence.persistent_hidden_count,
        "episodes": [
            {
                "episode_id": episode.episode_id,
                "visibility": episode.visibility.value,
                "outcome": episode.outcome.value,
                "recovery_attempts": episode.recovery_attempts,
            }
            for episode in evidence.episodes
        ],
    }


def _decode_regression_evidence(value: Any) -> RunRegressionEvidence:
    raw = _mapping(value, "regression_evidence")
    comparisons = []
    for value in _list(raw.get("comparisons"), "regression comparisons"):
        comparison = _mapping(value, "regression comparison")
        comparisons.append(
            RegressionComparisonEvidence(
                kind=_enum(
                    RegressionComparisonKind,
                    comparison.get("kind"),
                    "comparison kind",
                ),
                task_position=_integer(
                    comparison.get("task_position"),
                    "task_position",
                ),
                attempt_number=_optional_integer(
                    comparison.get("attempt_number"),
                    "attempt_number",
                ),
                required_partitions=_decode_partitions(
                    comparison.get("required_partitions"),
                    "required_partitions",
                ),
                comparable_partitions=_decode_partitions(
                    comparison.get("comparable_partitions"),
                    "comparable_partitions",
                ),
                introduced_partitions=_decode_partitions(
                    comparison.get("introduced_partitions"),
                    "introduced_partitions",
                ),
            )
        )
    return RunRegressionEvidence(
        comparisons=tuple(comparisons),
        coverage_incomplete_guard_ids=_string_tuple(
            raw.get("coverage_incomplete_guard_ids"),
            "coverage_incomplete_guard_ids",
        ),
        persistent_visible_count=_non_negative_integer(
            raw.get("persistent_visible_count"),
            "persistent_visible_count",
        ),
        persistent_hidden_count=_non_negative_integer(
            raw.get("persistent_hidden_count"),
            "persistent_hidden_count",
        ),
        episodes=tuple(
            RegressionEpisodeEvidence(
                episode_id=_string(episode.get("episode_id"), "episode_id"),
                visibility=_enum(
                    GuardVisibility,
                    episode.get("visibility"),
                    "episode visibility",
                ),
                outcome=_enum(
                    RegressionEpisodeOutcome,
                    episode.get("outcome"),
                    "episode outcome",
                ),
                recovery_attempts=_optional_non_negative_integer(
                    episode.get("recovery_attempts"),
                    "recovery_attempts",
                ),
            )
            for episode in (
                _mapping(item, "regression episode")
                for item in _list(raw.get("episodes"), "regression episodes")
            )
        ),
    )


def _decode_efficiency_evidence(value: Any) -> RunEfficiencyEvidence:
    raw = _mapping(value, "efficiency_evidence")
    cost = raw.get("total_cost_usd")
    if cost is not None and (not isinstance(cost, str) or not cost):
        raise RunSummaryWireError("total_cost_usd must be a decimal string or null")
    latency = raw.get("end_to_end_latency_seconds")
    if latency is not None and (isinstance(latency, bool) or not isinstance(latency, (int, float))):
        raise RunSummaryWireError("end_to_end_latency_seconds must be numeric or null")
    return RunEfficiencyEvidence(
        agent_model_turn_count=_optional_non_negative_integer(
            raw.get("agent_model_turn_count"),
            "agent_model_turn_count",
        ),
        agent_tool_action_count=_optional_non_negative_integer(
            raw.get("agent_tool_action_count"),
            "agent_tool_action_count",
        ),
        total_token_usage=_optional_non_negative_integer(
            raw.get("total_token_usage"),
            "total_token_usage",
        ),
        end_to_end_latency_seconds=(None if latency is None else float(latency)),
        total_cost_usd=None if cost is None else Decimal(cost),
    )


def _decode_record_source_seal(value: Any) -> RunRecordSourceSeal:
    raw = _mapping(value, "record_source_seal")
    if set(raw) != {"sha256", "byte_count", "record_count"}:
        raise RunSummaryWireError("record_source_seal fields do not match the schema")
    return RunRecordSourceSeal(
        sha256=_string(raw.get("sha256"), "record source sha256"),
        byte_count=_integer(raw.get("byte_count"), "record source byte_count"),
        record_count=_integer(raw.get("record_count"), "record source record_count"),
    )


def _decode_identity(value: Any) -> BenchmarkRunIdentity:
    raw = _mapping(value, "identity")
    return BenchmarkRunIdentity(
        run_id=_string(raw.get("run_id"), "run_id"),
        plan_id=_string(raw.get("plan_id"), "plan_id"),
        suite_id=_string(raw.get("suite_id"), "suite_id"),
        suite_version=_string(raw.get("suite_version"), "suite_version"),
        suite_content_sha256=_string(
            raw.get("suite_content_sha256"),
            "suite_content_sha256",
        ),
        scenario_id=_string(raw.get("scenario_id"), "scenario_id"),
        scenario_content_sha256=_string(
            raw.get("scenario_content_sha256"),
            "scenario_content_sha256",
        ),
        coding_agent_id=_string(raw.get("coding_agent_id"), "coding_agent_id"),
        variant_id=_string(raw.get("variant_id"), "variant_id"),
        mechanism_id=_string(raw.get("mechanism_id"), "mechanism_id"),
        block_id=_string(raw.get("block_id"), "block_id"),
        repetition=_integer(raw.get("repetition"), "repetition"),
        planned_ordinal=_integer(raw.get("planned_ordinal"), "planned_ordinal"),
        scenario_task_count=_integer(
            raw.get("scenario_task_count"),
            "scenario_task_count",
        ),
    )


def _decode_audit(value: Any) -> MemoryAuditVerdict:
    raw = _mapping(value, "audit_verdict")
    actor_value = raw.get("actor")
    return MemoryAuditVerdict(
        benchmark_run_id=_string(
            raw.get("benchmark_run_id"),
            "benchmark_run_id",
        ),
        status=_enum(MemoryAuditStatus, raw.get("status"), "audit status"),
        actor=(None if actor_value is None else _enum(IncidentActor, actor_value, "audit actor")),
        disposition=_enum(
            BenchmarkRunDisposition,
            raw.get("disposition"),
            "audit disposition",
        ),
        earliest_affected_task_position=_optional_integer(
            raw.get("earliest_affected_task_position"),
            "earliest_affected_task_position",
        ),
        reason=_optional_string(raw.get("reason"), "audit reason"),
    )


def _partitions_json(partitions: frozenset[GuardVisibility]) -> list[str]:
    return sorted(partition.value for partition in partitions)


def _decode_partitions(value: Any, name: str) -> frozenset[GuardVisibility]:
    return frozenset(_enum(GuardVisibility, item, name) for item in _list(value, name))


def _mapping(value: Any, name: str) -> dict[str, Any]:
    if not isinstance(value, dict) or any(not isinstance(key, str) for key in value):
        raise RunSummaryWireError(f"{name} must be an object")
    return value


def _list(value: Any, name: str) -> list[Any]:
    if not isinstance(value, list):
        raise RunSummaryWireError(f"{name} must be a list")
    return value


def _string(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value:
        raise RunSummaryWireError(f"{name} must be a non-empty string")
    return value


def _optional_string(value: Any, name: str) -> str | None:
    if value is None:
        return None
    return _string(value, name)


def _integer(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise RunSummaryWireError(f"{name} must be a positive integer")
    return value


def _non_negative_integer(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise RunSummaryWireError(f"{name} must be a non-negative integer")
    return value


def _optional_non_negative_integer(value: Any, name: str) -> int | None:
    if value is None:
        return None
    return _non_negative_integer(value, name)


def _optional_integer(value: Any, name: str) -> int | None:
    if value is None:
        return None
    return _integer(value, name)


def _integer_tuple(value: Any, name: str) -> tuple[int, ...]:
    return tuple(_integer(item, name) for item in _list(value, name))


def _string_tuple(value: Any, name: str) -> tuple[str, ...]:
    return tuple(_string(item, name) for item in _list(value, name))


def _enum(enum_type: type[Any], value: Any, name: str) -> Any:
    try:
        return enum_type(value)
    except (TypeError, ValueError) as error:
        raise RunSummaryWireError(f"{name} is invalid") from error
