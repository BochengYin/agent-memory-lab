from __future__ import annotations

import hashlib
import json
from pathlib import Path, PurePosixPath

from agent_memory_lab.models.audit import MemoryAuditStatus, MemoryAuditVerdict
from agent_memory_lab.models.benchmark import CodeStatePolicy, CodingTask, RepositoryScenario
from agent_memory_lab.models.evaluation import EvaluationInvocationPlan
from agent_memory_lab.models.metrics import (
    BenchmarkRunIdentity,
    BenchmarkRunSummary,
    RunRecordSourceSeal,
)
from agent_memory_lab.models.outcomes import (
    BenchmarkRunDisposition,
    CodingTaskResult,
    Completed,
    CompletedBenchmarkRun,
)
from agent_memory_lab.run_records.summary import produce_benchmark_run_summary


def synthetic_run_record_bytes(record_id: str) -> bytes:
    return (
        json.dumps(
            {
                "schema_version": 1,
                "record_id": record_id,
                "sequence_number": 1,
                "recorded_at_utc": "2026-07-15T00:00:00+00:00",
                "task_position": None,
                "payload_type": "SyntheticTestRecord",
                "payload": {},
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        + "\n"
    ).encode("utf-8")


def synthetic_run_record_source_seal(record_id: str) -> RunRecordSourceSeal:
    encoded = synthetic_run_record_bytes(record_id)
    return RunRecordSourceSeal(
        sha256=hashlib.sha256(encoded).hexdigest(),
        byte_count=len(encoded),
        record_count=1,
    )


def write_synthetic_run_record_source(path: Path, record_id: str) -> RunRecordSourceSeal:
    path.write_bytes(synthetic_run_record_bytes(record_id))
    path.chmod(0o600)
    return synthetic_run_record_source_seal(record_id)


def produce_committed_completed_run_evidence(
    root: Path,
    identity: BenchmarkRunIdentity,
) -> tuple[BenchmarkRunSummary, Path]:
    """Produce one real, terminal-commitment-bound completed run for CLI contracts."""

    if identity.scenario_task_count != 1:
        raise ValueError("the focused completed-run fixture supports exactly one CodingTask")
    # These mature public-recorder fixtures keep this CLI helper focused on evidence binding.
    from tests.integration.test_run_recorder import (
        record_successful_lifecycle_evidence,
        recorder_with_resolved_policies,
    )

    scenario = RepositoryScenario(
        schema_version=1,
        scenario_id=identity.scenario_id,
        version="1.0.0",
        source_revision="fixture-revision",
        bundle_root=root / "scenario",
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
    recorder = recorder_with_resolved_policies(root)
    position = recorder.open_position(1)
    record_successful_lifecycle_evidence(position, 1)
    position.record_raw_outcome(CodingTaskResult(1, 1, Completed()))
    position.seal()
    recorder.record_benchmark_run_outcome(CompletedBenchmarkRun())
    recorder.record_disposition(BenchmarkRunDisposition.SCORED)
    recorder.record_memory_audit(
        MemoryAuditVerdict(
            benchmark_run_id=identity.run_id,
            status=MemoryAuditStatus.CLEAN,
            actor=None,
            disposition=BenchmarkRunDisposition.SCORED,
            earliest_affected_task_position=None,
            reason=None,
        )
    )
    summary = produce_benchmark_run_summary(
        identity=identity,
        recorder=recorder,
        scenario=scenario,
    )
    return summary, root / "records.jsonl"
