from __future__ import annotations

import json
import stat
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

import pytest

from agent_memory_lab.models.audit import MemoryAuditStatus, MemoryAuditVerdict
from agent_memory_lab.models.benchmark import (
    AuthoritativeGuardDescriptor,
    CodeStatePolicy,
    CodingTask,
    ExpectedEvaluationPhase,
    FlakyPolicy,
    GuardRole,
    GuardVisibility,
    RepositoryScenario,
)
from agent_memory_lab.models.evaluation import EvaluationInvocationPlan
from agent_memory_lab.models.metrics import (
    BenchmarkRunIdentity,
    BenchmarkRunSummary,
    RunPositionMarkers,
    RunRegressionEvidence,
)
from agent_memory_lab.models.outcomes import (
    BenchmarkRunDisposition,
    BenchmarkRunIncident,
    CodingTaskResult,
    Completed,
    CompletedBenchmarkRun,
    EffectiveCodingTaskResult,
    EffectiveCompletedBenchmarkRun,
    EffectiveFailedAt,
    Exhausted,
    FailedAt,
    FailedBetweenPositions,
    IncidentActor,
    IncidentKind,
    NotReached,
    ProtocolFailed,
    RunAbort,
    RunPartialState,
    RunPhase,
)
from agent_memory_lab.models.regressions import ScenarioRegressionLedger
from agent_memory_lab.models.run_records import (
    BenchmarkRunSummaryCommitment,
    RunRecordEnvelope,
)
from agent_memory_lab.run_records.recorder import RunRecorder, RunRecorderError
from agent_memory_lab.run_records.source_seal import build_run_record_source_seal
from agent_memory_lab.run_records.summary import (
    RunSummaryWireError,
    benchmark_run_summary_semantic_sha256,
    load_benchmark_run_summary,
    produce_benchmark_run_summary,
    validate_benchmark_run_summary_integrity,
    write_benchmark_run_summary,
)
from tests.helpers.run_record_sources import synthetic_run_record_source_seal
from tests.integration.test_run_recorder import (
    record_successful_lifecycle_evidence,
    recorder_with_resolved_policies,
)


def two_task_scenario() -> RepositoryScenario:
    visible = AuthoritativeGuardDescriptor(
        guard_id="visible-regression",
        visibility=GuardVisibility.VISIBLE,
        source_path=PurePosixPath("public/visible_guards/test_guard.py"),
        content_sha256="c" * 64,
        evaluator_mount_path=PurePosixPath("/authoritative/visible/test_guard.py"),
        selector="test_guard.py::test_guard",
        role=GuardRole.REGRESSION,
        flaky_policy=FlakyPolicy.STABLE,
        expected_phase=ExpectedEvaluationPhase.ALL_SNAPSHOTS,
    )
    return RepositoryScenario(
        schema_version=1,
        scenario_id="scenario-1",
        version="1.0.0",
        source_revision="revision-1",
        bundle_root=Path("scenario"),
        repository_source_path=PurePosixPath("public/repository"),
        code_state_policy=CodeStatePolicy.RESET,
        coding_tasks=(
            CodingTask("task-1", 1, PurePosixPath("task-1.md"), "Task one"),
            CodingTask("task-2", 2, PurePosixPath("task-2.md"), "Task two"),
        ),
        authoritative_guards=(visible,),
        evaluation_invocation_plan=EvaluationInvocationPlan.sequential((visible,)),
    )


def marker(sequence: int, payload: object) -> RunRecordEnvelope:
    return RunRecordEnvelope(
        schema_version=1,
        record_id=f"record-{sequence}",
        sequence_number=sequence,
        recorded_at_utc=datetime(2026, 7, 15, tzinfo=UTC),
        task_position=1,
        payload=payload,  # type: ignore[arg-type]
    )


def run_identity(run_id: str = "run-1") -> BenchmarkRunIdentity:
    return BenchmarkRunIdentity(
        run_id=run_id,
        plan_id="plan-1",
        suite_id="core-v1",
        suite_version="1.0.0",
        suite_content_sha256="a" * 64,
        scenario_id="scenario-1",
        scenario_content_sha256="b" * 64,
        coding_agent_id="codex",
        variant_id="memory-a",
        mechanism_id="mechanism-a",
        block_id="block-1",
        repetition=1,
        planned_ordinal=1,
        scenario_task_count=2,
    )


def clean_audit_verdict(run_id: str = "run-1") -> MemoryAuditVerdict:
    return MemoryAuditVerdict(
        benchmark_run_id=run_id,
        status=MemoryAuditStatus.CLEAN,
        actor=None,
        disposition=BenchmarkRunDisposition.SCORED,
        earliest_affected_task_position=None,
        reason=None,
    )


def abort_only_recorder(tmp_path: Path) -> RunRecorder:
    recorder = RunRecorder(tmp_path / "run-records")
    recorder.record_run_abort(
        RunAbort(
            phase=RunPhase.PRE_RUN,
            target_task_position=None,
            reached_task_position=None,
            partial_state=RunPartialState.NOT_STARTED,
            evidence_integrity=True,
        )
    )
    recorder.record_disposition(BenchmarkRunDisposition.BENCHMARK_INVALID)
    recorder.record_memory_audit(
        MemoryAuditVerdict(
            benchmark_run_id="run-1",
            status=MemoryAuditStatus.RECORD_INVALID,
            actor=IncidentActor.BENCHMARK,
            disposition=BenchmarkRunDisposition.BENCHMARK_INVALID,
            earliest_affected_task_position=None,
            reason="benchmark source could not be trusted",
        )
    )
    return recorder


def empty_regression_ledger() -> ScenarioRegressionLedger:
    return ScenarioRegressionLedger(
        episodes=(),
        recoveries=(),
        closures=(),
        open_episode_ids=frozenset(),
        recovery_unknown_episode_ids=frozenset(),
        coverage_incomplete_guards=(),
    )


def failed_between_recorder(
    tmp_path: Path,
    *,
    audit_status: MemoryAuditStatus = MemoryAuditStatus.CLEAN,
) -> RunRecorder:
    recorder = recorder_with_resolved_policies(tmp_path / "run-records")
    position = recorder.open_position(1)
    record_successful_lifecycle_evidence(position, 1)
    position.record_raw_outcome(CodingTaskResult(1, 1, Completed()))
    position.seal()
    recorder.record_failed_between_positions(
        after_task_position=1,
        before_task_position=2,
        incident=BenchmarkRunIncident(
            incident_id="incident-1",
            kind=IncidentKind.PROTOCOL,
            reason="stale contribution",
            actor=IncidentActor.MECHANISM,
            earliest_affected_task_position=1,
            evidence_integrity=True,
        ),
    )
    recorder.record_disposition(BenchmarkRunDisposition.SCORED)
    recorder.record_memory_audit(
        MemoryAuditVerdict(
            benchmark_run_id="run-1",
            status=audit_status,
            actor=(
                IncidentActor.MECHANISM
                if audit_status is MemoryAuditStatus.PROTOCOL_VIOLATION
                else None
            ),
            disposition=BenchmarkRunDisposition.SCORED,
            earliest_affected_task_position=(
                1 if audit_status is MemoryAuditStatus.PROTOCOL_VIOLATION else None
            ),
            reason=(
                "stale contribution"
                if audit_status is MemoryAuditStatus.PROTOCOL_VIOLATION
                else None
            ),
        )
    )
    return recorder


def test_summary_commitment_model_rejects_noncanonical_hashes_and_counts() -> None:
    with pytest.raises(ValueError, match="prefix_sha256"):
        BenchmarkRunSummaryCommitment(1, "A" * 64, 100, 1, "b" * 64)
    with pytest.raises(ValueError, match="summary_semantic_sha256"):
        BenchmarkRunSummaryCommitment(1, "a" * 64, 100, 1, "not-a-hash")
    with pytest.raises(ValueError, match="commitment_version"):
        BenchmarkRunSummaryCommitment(True, "a" * 64, 100, 1, "b" * 64)
    with pytest.raises(ValueError, match="prefix_record_count"):
        BenchmarkRunSummaryCommitment(1, "a" * 64, 100, 0, "b" * 64)


def test_producer_appends_terminal_prefix_bound_summary_commitment(
    tmp_path: Path,
) -> None:
    recorder = abort_only_recorder(tmp_path)
    prefix_records = recorder.envelopes
    prefix_seal = build_run_record_source_seal(prefix_records)

    summary = produce_benchmark_run_summary(
        identity=run_identity(),
        recorder=recorder,
        scenario=two_task_scenario(),
    )

    commitment = recorder.envelopes[-1].payload
    assert isinstance(commitment, BenchmarkRunSummaryCommitment)
    assert commitment.commitment_version == 1
    assert commitment.prefix_sha256 == prefix_seal.sha256
    assert commitment.prefix_byte_count == prefix_seal.byte_count
    assert commitment.prefix_record_count == prefix_seal.record_count
    assert commitment.summary_semantic_sha256 == (benchmark_run_summary_semantic_sha256(summary))
    assert recorder.envelopes[-1].payload_type == "BenchmarkRunSummaryCommitment"
    assert summary.record_source_seal == build_run_record_source_seal(recorder.envelopes)
    assert summary.record_source_seal.record_count == prefix_seal.record_count + 1
    persisted_commitment = json.loads(
        (tmp_path / "run-records/records.jsonl").read_text(encoding="utf-8").splitlines()[-1]
    )
    assert persisted_commitment["payload_type"] == "BenchmarkRunSummaryCommitment"
    assert persisted_commitment["payload"]["prefix_sha256"] == prefix_seal.sha256

    with pytest.raises(RunRecorderError, match="summary commitment"):
        recorder.record_scenario_regression_ledger(empty_regression_ledger())
    with pytest.raises(ValueError, match="already recorded"):
        produce_benchmark_run_summary(
            identity=run_identity(),
            recorder=recorder,
            scenario=two_task_scenario(),
        )


def test_summary_commitment_rejects_early_wrong_prefix_and_duplicate(
    tmp_path: Path,
) -> None:
    early = RunRecorder(tmp_path / "early")
    early_seal = build_run_record_source_seal(
        (
            marker(
                1,
                RunAbort(
                    RunPhase.PRE_RUN,
                    None,
                    None,
                    RunPartialState.NOT_STARTED,
                    True,
                ),
            ),
        )
    )
    commitment = BenchmarkRunSummaryCommitment(
        1,
        early_seal.sha256,
        early_seal.byte_count,
        early_seal.record_count,
        "c" * 64,
    )
    with pytest.raises(RunRecorderError, match="disposition"):
        early.record_summary_commitment(commitment)

    awaiting_audit = RunRecorder(tmp_path / "awaiting-audit")
    awaiting_audit.record_run_abort(
        RunAbort(
            RunPhase.PRE_RUN,
            None,
            None,
            RunPartialState.NOT_STARTED,
            True,
        )
    )
    awaiting_audit.record_disposition(BenchmarkRunDisposition.BENCHMARK_INVALID)
    awaiting_audit_prefix = build_run_record_source_seal(awaiting_audit.envelopes)
    with pytest.raises(RunRecorderError, match="MemoryAudit"):
        awaiting_audit.record_summary_commitment(
            BenchmarkRunSummaryCommitment(
                1,
                awaiting_audit_prefix.sha256,
                awaiting_audit_prefix.byte_count,
                awaiting_audit_prefix.record_count,
                "c" * 64,
            )
        )

    recorder = abort_only_recorder(tmp_path / "complete")
    prefix_seal = build_run_record_source_seal(recorder.envelopes)
    wrong_prefix = BenchmarkRunSummaryCommitment(
        1,
        "d" * 64,
        prefix_seal.byte_count,
        prefix_seal.record_count,
        "e" * 64,
    )
    with pytest.raises(RunRecorderError, match="prefix"):
        recorder.record_summary_commitment(wrong_prefix)

    valid = BenchmarkRunSummaryCommitment(
        1,
        prefix_seal.sha256,
        prefix_seal.byte_count,
        prefix_seal.record_count,
        "e" * 64,
    )
    recorder.record_summary_commitment(valid)
    with pytest.raises(RunRecorderError, match="already recorded"):
        recorder.record_summary_commitment(valid)


def test_recorder_rejects_memory_audit_with_a_different_disposition(
    tmp_path: Path,
) -> None:
    recorder = RunRecorder(tmp_path / "run-records")
    recorder.record_run_abort(
        RunAbort(
            RunPhase.PRE_RUN,
            None,
            None,
            RunPartialState.NOT_STARTED,
            True,
        )
    )
    recorder.record_disposition(BenchmarkRunDisposition.INFRASTRUCTURE_INVALID)

    with pytest.raises(RunRecorderError, match="must match"):
        recorder.record_memory_audit(
            MemoryAuditVerdict(
                benchmark_run_id="run-1",
                status=MemoryAuditStatus.RECORD_INVALID,
                actor=IncidentActor.BENCHMARK,
                disposition=BenchmarkRunDisposition.BENCHMARK_INVALID,
                earliest_affected_task_position=None,
                reason="benchmark evidence invalid",
            )
        )


def test_producer_does_not_accept_caller_supplied_terminal_facts(tmp_path: Path) -> None:
    recorder = abort_only_recorder(tmp_path)

    with pytest.raises(TypeError, match="unexpected keyword argument"):
        produce_benchmark_run_summary(
            identity=run_identity(),
            recorder=recorder,
            scenario=two_task_scenario(),
            disposition=BenchmarkRunDisposition.SCORED,  # type: ignore[call-arg]
        )


def test_summary_semantic_hash_changes_with_every_metric_semantic_group() -> None:
    base = BenchmarkRunSummary(
        identity=run_identity(),
        record_source_seal=synthetic_run_record_source_seal("semantic-base"),
        disposition=BenchmarkRunDisposition.SCORED,
        audit_verdict=clean_audit_verdict(),
        position_markers=RunPositionMarkers((1, 2), (1, 2)),
        raw_coding_task_results=(
            CodingTaskResult(1, 1, Completed()),
            CodingTaskResult(2, 1, Completed()),
        ),
        raw_benchmark_run_outcome=CompletedBenchmarkRun(),
        effective_coding_task_results=(
            EffectiveCodingTaskResult(1, 1, Completed()),
            EffectiveCodingTaskResult(2, 1, Completed()),
        ),
        effective_benchmark_run_outcome=EffectiveCompletedBenchmarkRun(),
        regression_evidence=RunRegressionEvidence.empty(),
    )
    baseline = benchmark_run_summary_semantic_sha256(base)

    changed = (
        replace(base, raw_benchmark_run_outcome=FailedAt(1, Exhausted(10))),
        replace(
            base,
            regression_evidence=replace(
                base.regression_evidence,
                coverage_incomplete_guard_ids=("guard-1",),
            ),
        ),
        replace(
            base,
            efficiency_evidence=replace(
                base.efficiency_evidence,
                end_to_end_latency_seconds=1.0,
            ),
        ),
        replace(
            base,
            disposition=BenchmarkRunDisposition.EXPERIMENT_CONTAMINATED,
            audit_verdict=MemoryAuditVerdict(
                benchmark_run_id="run-1",
                status=MemoryAuditStatus.CONTAMINATED,
                actor=IncidentActor.EXPERIMENT,
                disposition=BenchmarkRunDisposition.EXPERIMENT_CONTAMINATED,
                earliest_affected_task_position=1,
                reason="cross-run contamination",
            ),
        ),
    )

    assert all(benchmark_run_summary_semantic_sha256(item) != baseline for item in changed)
    assert (
        benchmark_run_summary_semantic_sha256(
            replace(
                base,
                record_source_seal=synthetic_run_record_source_seal("another-source"),
            )
        )
        == baseline
    )


def test_summary_rejects_failed_between_positions_when_next_position_was_reached() -> None:
    incident = BenchmarkRunIncident(
        incident_id="incident-1",
        kind=IncidentKind.PROTOCOL,
        reason="stale contribution",
        actor=IncidentActor.MECHANISM,
        earliest_affected_task_position=1,
        evidence_integrity=True,
    )
    summary = BenchmarkRunSummary(
        identity=run_identity(),
        record_source_seal=synthetic_run_record_source_seal("source-failed-between"),
        disposition=BenchmarkRunDisposition.SCORED,
        audit_verdict=clean_audit_verdict(),
        position_markers=RunPositionMarkers((1, 2), (1, 2)),
        raw_coding_task_results=(
            CodingTaskResult(1, 1, Completed()),
            CodingTaskResult(2, 1, Completed()),
        ),
        raw_benchmark_run_outcome=FailedBetweenPositions(1, 2, incident.incident_id),
        effective_coding_task_results=(
            EffectiveCodingTaskResult(
                1,
                1,
                ProtocolFailed(IncidentActor.MECHANISM, "stale contribution"),
            ),
            EffectiveCodingTaskResult(2, None, NotReached()),
        ),
        effective_benchmark_run_outcome=EffectiveFailedAt(
            1,
            ProtocolFailed(IncidentActor.MECHANISM, "stale contribution"),
        ),
        regression_evidence=RunRegressionEvidence.empty(),
        effective_outcome_incident=incident,
    )

    with pytest.raises(RunSummaryWireError, match="before position must not be reached"):
        validate_benchmark_run_summary_integrity(summary)


def test_summary_rejects_completed_run_outcomes_with_a_failed_task_vector() -> None:
    summary = BenchmarkRunSummary(
        identity=run_identity(),
        record_source_seal=synthetic_run_record_source_seal("source-completed-vector"),
        disposition=BenchmarkRunDisposition.SCORED,
        audit_verdict=clean_audit_verdict(),
        position_markers=RunPositionMarkers((1,), (1,)),
        raw_coding_task_results=(
            CodingTaskResult(1, None, Exhausted(10), "failure-1"),
            CodingTaskResult(2, None, NotReached()),
        ),
        raw_benchmark_run_outcome=CompletedBenchmarkRun(),
        effective_coding_task_results=(
            EffectiveCodingTaskResult(1, None, Exhausted(10)),
            EffectiveCodingTaskResult(2, None, NotReached()),
        ),
        effective_benchmark_run_outcome=EffectiveCompletedBenchmarkRun(),
        regression_evidence=RunRegressionEvidence.empty(),
    )

    with pytest.raises(RunSummaryWireError, match="CompletedBenchmarkRun.*Completed"):
        validate_benchmark_run_summary_integrity(summary)


def test_excluded_run_abort_round_trips_without_fabricated_outcomes(tmp_path: Path) -> None:
    recorder = abort_only_recorder(tmp_path)
    summary = produce_benchmark_run_summary(
        identity=run_identity(),
        recorder=recorder,
        scenario=two_task_scenario(),
    )
    destination = tmp_path / "excluded-run-summary.json"

    write_benchmark_run_summary(summary, destination)
    loaded = load_benchmark_run_summary(destination)

    assert loaded == summary
    assert stat.S_IMODE(destination.stat().st_mode) == 0o600
    wire = json.loads(destination.read_text(encoding="utf-8"))
    assert wire["record_source_seal"] == {
        "sha256": summary.record_source_seal.sha256,
        "byte_count": summary.record_source_seal.byte_count,
        "record_count": summary.record_source_seal.record_count,
    }
    assert wire["raw"] is None
    assert wire["effective"] is None
    assert wire["run_abort"] == {
        "evidence_integrity": True,
        "partial_state": "not_started",
        "phase": "pre_run",
        "reached_task_position": None,
        "target_task_position": None,
    }


def test_scored_summary_cannot_omit_terminal_outcomes() -> None:
    summary = BenchmarkRunSummary(
        identity=run_identity(),
        record_source_seal=synthetic_run_record_source_seal("source-scored-no-outcome"),
        disposition=BenchmarkRunDisposition.SCORED,
        audit_verdict=clean_audit_verdict(),
        position_markers=RunPositionMarkers((), ()),
        raw_coding_task_results=None,
        raw_benchmark_run_outcome=None,
        effective_coding_task_results=None,
        effective_benchmark_run_outcome=None,
        regression_evidence=RunRegressionEvidence.empty(),
    )

    with pytest.raises(RunSummaryWireError, match="Scored.*complete raw/effective outcomes"):
        validate_benchmark_run_summary_integrity(summary)


def test_excluded_summary_cannot_omit_both_terminal_sources() -> None:
    summary = BenchmarkRunSummary(
        identity=run_identity(),
        record_source_seal=synthetic_run_record_source_seal("source-excluded-no-terminal"),
        disposition=BenchmarkRunDisposition.INFRASTRUCTURE_INVALID,
        audit_verdict=MemoryAuditVerdict(
            benchmark_run_id="run-1",
            status=MemoryAuditStatus.RECORD_INVALID,
            actor=IncidentActor.INFRASTRUCTURE,
            disposition=BenchmarkRunDisposition.INFRASTRUCTURE_INVALID,
            earliest_affected_task_position=None,
            reason="provider failed before run start",
        ),
        position_markers=RunPositionMarkers((), ()),
        raw_coding_task_results=None,
        raw_benchmark_run_outcome=None,
        effective_coding_task_results=None,
        effective_benchmark_run_outcome=None,
        regression_evidence=RunRegressionEvidence.empty(),
    )

    with pytest.raises(RunSummaryWireError, match="exactly one terminal source"):
        validate_benchmark_run_summary_integrity(summary)


def test_summary_rejects_effective_failed_at_that_contradicts_its_vector() -> None:
    summary = BenchmarkRunSummary(
        identity=run_identity(),
        record_source_seal=synthetic_run_record_source_seal("source-effective-vector"),
        disposition=BenchmarkRunDisposition.SCORED,
        audit_verdict=clean_audit_verdict(),
        position_markers=RunPositionMarkers((1,), (1,)),
        raw_coding_task_results=(
            CodingTaskResult(1, None, Exhausted(10), "failure-1"),
            CodingTaskResult(2, None, NotReached()),
        ),
        raw_benchmark_run_outcome=FailedAt(1, Exhausted(10)),
        effective_coding_task_results=(
            EffectiveCodingTaskResult(1, None, Exhausted(10)),
            EffectiveCodingTaskResult(2, None, NotReached()),
        ),
        effective_benchmark_run_outcome=EffectiveFailedAt(
            1,
            ProtocolFailed(IncidentActor.MECHANISM, "fabricated effective failure"),
        ),
        regression_evidence=RunRegressionEvidence.empty(),
    )

    with pytest.raises(RunSummaryWireError, match="EffectiveFailedAt.*vector"):
        validate_benchmark_run_summary_integrity(summary)


def test_late_audit_exclusion_may_retain_a_complete_outcome_bundle() -> None:
    verdict = MemoryAuditVerdict(
        benchmark_run_id="run-1",
        status=MemoryAuditStatus.RECORD_INVALID,
        actor=IncidentActor.INFRASTRUCTURE,
        disposition=BenchmarkRunDisposition.INFRASTRUCTURE_INVALID,
        earliest_affected_task_position=None,
        reason="sealed evidence later became unverifiable",
    )
    summary = BenchmarkRunSummary(
        identity=run_identity(),
        record_source_seal=synthetic_run_record_source_seal("source-late-audit"),
        disposition=BenchmarkRunDisposition.INFRASTRUCTURE_INVALID,
        audit_verdict=verdict,
        position_markers=RunPositionMarkers((1,), (1,)),
        raw_coding_task_results=(
            CodingTaskResult(1, None, Exhausted(10), "failure-1"),
            CodingTaskResult(2, None, NotReached()),
        ),
        raw_benchmark_run_outcome=FailedAt(1, Exhausted(10)),
        effective_coding_task_results=(
            EffectiveCodingTaskResult(1, None, Exhausted(10)),
            EffectiveCodingTaskResult(2, None, NotReached()),
        ),
        effective_benchmark_run_outcome=EffectiveFailedAt(1, Exhausted(10)),
        regression_evidence=RunRegressionEvidence.empty(),
    )

    validate_benchmark_run_summary_integrity(summary)


def test_excluded_summary_rejects_run_abort_with_retained_outcomes() -> None:
    verdict = MemoryAuditVerdict(
        benchmark_run_id="run-1",
        status=MemoryAuditStatus.RECORD_INVALID,
        actor=IncidentActor.INFRASTRUCTURE,
        disposition=BenchmarkRunDisposition.INFRASTRUCTURE_INVALID,
        earliest_affected_task_position=None,
        reason="sealed evidence later became unverifiable",
    )
    summary = BenchmarkRunSummary(
        identity=run_identity(),
        record_source_seal=synthetic_run_record_source_seal("source-abort-and-outcome"),
        disposition=BenchmarkRunDisposition.INFRASTRUCTURE_INVALID,
        audit_verdict=verdict,
        position_markers=RunPositionMarkers((1,), (1,)),
        raw_coding_task_results=(
            CodingTaskResult(1, None, Exhausted(10), "failure-1"),
            CodingTaskResult(2, None, NotReached()),
        ),
        raw_benchmark_run_outcome=FailedAt(1, Exhausted(10)),
        effective_coding_task_results=(
            EffectiveCodingTaskResult(1, None, Exhausted(10)),
            EffectiveCodingTaskResult(2, None, NotReached()),
        ),
        effective_benchmark_run_outcome=EffectiveFailedAt(1, Exhausted(10)),
        regression_evidence=RunRegressionEvidence.empty(),
        run_abort=RunAbort(
            RunPhase.ENVIRONMENT_CLOSE,
            1,
            1,
            RunPartialState.AGENT_PARTIAL,
            False,
        ),
    )

    with pytest.raises(RunSummaryWireError, match="exactly one terminal source"):
        validate_benchmark_run_summary_integrity(summary)


@pytest.mark.parametrize(
    ("disposition", "status", "actor"),
    (
        (
            BenchmarkRunDisposition.INFRASTRUCTURE_INVALID,
            MemoryAuditStatus.RECORD_INVALID,
            IncidentActor.BENCHMARK,
        ),
        (
            BenchmarkRunDisposition.BENCHMARK_INVALID,
            MemoryAuditStatus.RECORD_INVALID,
            IncidentActor.INFRASTRUCTURE,
        ),
        (
            BenchmarkRunDisposition.EXPERIMENT_CONTAMINATED,
            MemoryAuditStatus.CONTAMINATED,
            IncidentActor.MECHANISM,
        ),
    ),
)
def test_abort_only_summary_rejects_audit_source_mismatched_to_disposition(
    disposition: BenchmarkRunDisposition,
    status: MemoryAuditStatus,
    actor: IncidentActor,
) -> None:
    summary = BenchmarkRunSummary(
        identity=run_identity(),
        record_source_seal=synthetic_run_record_source_seal("source-bad-audit-source"),
        disposition=disposition,
        audit_verdict=MemoryAuditVerdict(
            benchmark_run_id="run-1",
            status=status,
            actor=actor,
            disposition=disposition,
            earliest_affected_task_position=(
                1 if status is MemoryAuditStatus.CONTAMINATED else None
            ),
            reason="mismatched excluded source",
        ),
        position_markers=RunPositionMarkers((), ()),
        raw_coding_task_results=None,
        raw_benchmark_run_outcome=None,
        effective_coding_task_results=None,
        effective_benchmark_run_outcome=None,
        regression_evidence=RunRegressionEvidence.empty(),
        run_abort=RunAbort(
            RunPhase.PRE_RUN,
            None,
            None,
            RunPartialState.NOT_STARTED,
            True,
        ),
    )

    with pytest.raises(RunSummaryWireError, match="status/actor"):
        validate_benchmark_run_summary_integrity(summary)


def test_run_summary_round_trip_keeps_tagged_outcomes_and_marker_only_reach(
    tmp_path: Path,
) -> None:
    recorder = failed_between_recorder(tmp_path)
    summary = produce_benchmark_run_summary(
        identity=run_identity(),
        recorder=recorder,
        scenario=two_task_scenario(),
    )
    destination = tmp_path / "run-summary.json"

    write_benchmark_run_summary(summary, destination)
    loaded = load_benchmark_run_summary(destination)

    assert loaded == summary
    assert loaded.position_markers.reached_positions == (1,)
    assert isinstance(loaded.raw_coding_task_results[0].outcome, Completed)
    assert isinstance(loaded.raw_coding_task_results[1].outcome, NotReached)
    assert isinstance(
        loaded.effective_coding_task_results[0].outcome,
        ProtocolFailed,
    )
    wire = json.loads(destination.read_text(encoding="utf-8"))
    assert wire["disposition"] == "Scored"
    assert wire["position_markers"] == {
        "reached_positions": [1],
        "sealed_positions": [1],
    }
    assert wire["raw"]["coding_task_results"][0]["outcome"] == {"type": "Completed"}
    assert wire["raw"]["coding_task_results"][1]["outcome"] == {"type": "NotReached"}
    assert wire["effective"]["coding_task_results"][0]["outcome"]["type"] == ("ProtocolFailed")
    assert wire["regression_evidence"]["episodes"] == []
    assert wire["efficiency_evidence"] == {
        "agent_model_turn_count": None,
        "agent_tool_action_count": None,
        "end_to_end_latency_seconds": None,
        "total_cost_usd": None,
        "total_token_usage": None,
    }

    missing_source_seal = dict(wire)
    missing_source_seal.pop("record_source_seal")
    missing_seal_path = tmp_path / "missing-source-seal.json"
    missing_seal_path.write_text(json.dumps(missing_source_seal), encoding="utf-8")
    with pytest.raises(RunSummaryWireError, match="record_source_seal"):
        load_benchmark_run_summary(missing_seal_path)

    wire["efficiency_evidence"]["total_token_usage"] = 0
    destination.write_text(json.dumps(wire), encoding="utf-8")
    with pytest.raises(RunSummaryWireError, match="sealed source evidence"):
        load_benchmark_run_summary(destination)

    wire["efficiency_evidence"]["total_token_usage"] = None
    wire["run_efficiency_measurement"] = {
        "run_started_monotonic": 0.0,
        "run_ended_monotonic": 10.0,
    }
    destination.write_text(json.dumps(wire), encoding="utf-8")
    with pytest.raises(RunSummaryWireError, match="no authoritative producer"):
        load_benchmark_run_summary(destination)


def test_run_summary_rejects_an_ambiguous_outcome_without_a_variant_tag(
    tmp_path: Path,
) -> None:
    path = tmp_path / "ambiguous.json"
    path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "identity": {},
                "disposition": "Scored",
                "audit_verdict": {},
                "position_markers": {
                    "reached_positions": [1],
                    "sealed_positions": [1],
                },
                "raw": {
                    "coding_task_results": [
                        {
                            "task_position": 1,
                            "first_green_attempt": 1,
                            "primary_failure_event_id": None,
                            "outcome": {},
                        }
                    ],
                    "benchmark_run_outcome": {"type": "CompletedBenchmarkRun"},
                },
                "effective": {
                    "coding_task_results": [],
                    "benchmark_run_outcome": {"type": "EffectiveCompletedBenchmarkRun"},
                },
                "regression_evidence": {},
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(RunSummaryWireError, match="outcome type"):
        load_benchmark_run_summary(path)


def test_run_summary_rejects_effective_outcome_not_derived_from_audit(
    tmp_path: Path,
) -> None:
    recorder = failed_between_recorder(
        tmp_path,
        audit_status=MemoryAuditStatus.PROTOCOL_VIOLATION,
    )
    summary = produce_benchmark_run_summary(
        identity=run_identity(),
        recorder=recorder,
        scenario=two_task_scenario(),
    )
    destination = tmp_path / "tampered-summary.json"
    write_benchmark_run_summary(summary, destination)
    wire = json.loads(destination.read_text(encoding="utf-8"))
    wire["effective"]["coding_task_results"][0]["outcome"] = {"type": "Completed"}
    wire["effective"]["coding_task_results"][1]["first_green_attempt"] = 1
    wire["effective"]["coding_task_results"][1]["outcome"] = {"type": "Completed"}
    wire["effective"]["benchmark_run_outcome"] = {"type": "EffectiveCompletedBenchmarkRun"}
    destination.write_text(json.dumps(wire), encoding="utf-8")

    with pytest.raises(RunSummaryWireError, match="deterministic MemoryAudit derivation"):
        load_benchmark_run_summary(destination)
