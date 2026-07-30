from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path, PurePosixPath

from agent_memory_lab.cli.main import main
from agent_memory_lab.experiment_orchestrator.experiment_status import (
    write_experiment_execution_status,
)
from agent_memory_lab.models.experiment_execution import (
    ArtifactSourceSeal,
    ClosingRunEvidence,
    ExperimentExecutionCompleted,
    ExperimentPauseBlocked,
    ExperimentPaused,
    FailedAtEvidence,
    FailedAtRunEvidence,
    LaneNotStartedSuffix,
    NonResumablePausedRunEvidence,
    PauseBlockReason,
    PausedRunEvidence,
    PauseLifecycleSeam,
    ProtocolFailedEvidence,
    RunRecordsCommitment,
)
from agent_memory_lab.models.metrics import RunRecordSourceSeal
from agent_memory_lab.models.outcomes import IncidentActor


def _invoke(*arguments: str) -> tuple[int, str, str]:
    stdout = io.StringIO()
    stderr = io.StringIO()
    result = main(list(arguments), stdout=stdout, stderr=stderr)
    return result, stdout.getvalue(), stderr.getvalue()


def _records_seal(marker: str, byte_count: int) -> RunRecordSourceSeal:
    return RunRecordSourceSeal(marker * 64, byte_count, 3)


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
        source_seal=_records_seal(marker, 100 + manifest_ordinal),
        records_relative_path=PurePosixPath(
            "runs", run_id, "records", "records.jsonl"
        ),
    )


def _paused_status() -> ExperimentPaused:
    trigger_outcome = FailedAtEvidence(
        1, ProtocolFailedEvidence(IncidentActor.CANDIDATE)
    )
    return ExperimentPaused(
        manifest_source=ArtifactSourceSeal("a" * 64, 4096),
        trigger_run_id="run-2",
        trigger_outcome=trigger_outcome,
        failed_at_runs=(
            FailedAtRunEvidence(
                run_id="run-2",
                lane_id="claude",
                manifest_ordinal=2,
                outcome=trigger_outcome,
            ),
        ),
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
                records_prefix=_records_seal("3", 80),
            ),
        ),
        paused_runs=(
            PausedRunEvidence(
                run_id="run-3",
                lane_id="codex",
                manifest_ordinal=3,
                sealed_at_seam=PauseLifecycleSeam.AFTER_ATTEMPT,
                records=_records_seal("4", 120),
                records_relative_path=PurePosixPath(
                    "paused-runs/run-3/epoch-1/records/records.jsonl"
                ),
            ),
        ),
        not_started_by_lane=(
            LaneNotStartedSuffix("claude", ("run-4",)),
            LaneNotStartedSuffix("codex", ("run-5", "run-6")),
        ),
    )


def _completed_status() -> ExperimentExecutionCompleted:
    return ExperimentExecutionCompleted(
        manifest_source=ArtifactSourceSeal("b" * 64, 8192),
        completed_run_ids=("run-1", "run-2"),
        completed_run_records=(
            _run_records("run-1", "claude", 1, "5"),
            _run_records("run-2", "codex", 2, "6"),
        ),
    )


def _blocked_status() -> ExperimentPauseBlocked:
    paused = _paused_status()
    return ExperimentPauseBlocked(
        manifest_source=paused.manifest_source,
        trigger_run_id=paused.trigger_run_id,
        trigger_outcome=paused.trigger_outcome,
        failed_at_runs=paused.failed_at_runs,
        completed_run_ids=paused.completed_run_ids,
        completed_run_records=paused.completed_run_records,
        closing_runs=paused.closing_runs,
        paused_runs=(),
        blocked_runs=(
            NonResumablePausedRunEvidence(
                run_id="run-3",
                lane_id="codex",
                manifest_ordinal=3,
                sealed_at_seam=PauseLifecycleSeam.AFTER_ATTEMPT,
                records=_records_seal("7", 140),
                records_relative_path=PurePosixPath(
                    "blocked-runs/run-3/epoch-1/records/records.jsonl"
                ),
                reason=PauseBlockReason.PEER_PAUSE_ISOLATION_UNPROVEN,
            ),
        ),
        non_resumable_completed_run_ids=(),
        not_started_by_lane=paused.not_started_by_lane,
    )


def test_pause_blocked_status_has_a_safe_non_resumable_scoreless_json_projection(
    tmp_path: Path,
) -> None:
    status_root = tmp_path / "formal-benchmark-execution" / "status"
    status_root.mkdir(parents=True)
    write_experiment_execution_status(_blocked_status(), status_root / "epoch-1.json")

    result, rendered, stderr = _invoke(
        "status",
        "--artifact-root",
        str(tmp_path),
        "--format",
        "json",
    )

    assert result == 0
    assert stderr == ""
    assert json.loads(rendered) == {
        "blocked_runs": [
            {
                "lane_id": "codex",
                "manifest_ordinal": 3,
                "run_id": "run-3",
                "sealed_at_seam": "after_attempt",
                "state": "neutral_partial",
            }
        ],
        "completed_run_ids": ["run-1", "run-2"],
        "closing_runs": [
            {
                "lane_id": "codex",
                "manifest_ordinal": 3,
                "requested_seam": "after_attempt",
                "run_id": "run-3",
            }
        ],
        "formal_score_generated": False,
        "manifest_source": {"byte_count": 4096, "sha256": "a" * 64},
        "memory_audit_completed": False,
        "non_resumable_completed_run_ids": [],
        "not_started_by_lane": [
            {"lane_id": "claude", "run_ids": ["run-4"]},
            {"lane_id": "codex", "run_ids": ["run-5", "run-6"]},
        ],
        "pause": {
            "failed_at_run_ids": ["run-2"],
            "outcome_type": "ProtocolFailed",
            "task_position": 1,
            "trigger_run_id": "run-2",
        },
        "paused_runs": [],
        "timed_out_runs": [],
        "worker_exited_unsealed_runs": [],
        "resume_permitted": False,
        "run_counts": {
            "blocked_partial": 1,
            "closing": 1,
            "completed": 2,
            "neutral_partial": 0,
            "not_started": 3,
            "pause_drain_timed_out": 0,
            "worker_exited_unsealed": 0,
        },
        "status": "pause_blocked",
        "summary_generated": False,
        "workflow": "formal_benchmark_execution",
    }
    assert (
        rendered
        == json.dumps(
            json.loads(rendered),
            sort_keys=True,
            separators=(",", ":"),
        )
        + "\n"
    )
    assert "RAW PRIVATE PROVIDER DETAIL" not in rendered
    assert "peer_pause_isolation_unproven" not in rendered
    assert "blocked-runs" not in rendered
    assert "records.jsonl" not in rendered
    assert "records_source" not in rendered


def test_pause_blocked_status_text_is_explicitly_non_resumable_and_scoreless(
    tmp_path: Path,
) -> None:
    status_path = tmp_path / "pause-blocked.json"
    write_experiment_execution_status(_blocked_status(), status_path)

    result, rendered, stderr = _invoke(
        "status",
        "--status-path",
        str(status_path),
        "--format",
        "text",
    )

    assert result == 0
    assert stderr == ""
    assert rendered == (
        "Formal benchmark execution status: PAUSE_BLOCKED\n"
        f"Manifest: sha256={'a' * 64} bytes=4096\n"
        "Completed BenchmarkRuns (2): run-1, run-2\n"
        "Closing BenchmarkRuns (1): run-3\n"
        "Neutral partial BenchmarkRuns (0): none\n"
        "Blocked partial BenchmarkRuns (1): run-3\n"
        "Non-resumable completed BenchmarkRuns (0): none\n"
        "Pause-drain timed out BenchmarkRuns (0): none\n"
        "Worker exited unsealed BenchmarkRuns (0): none\n"
        "NotStarted BenchmarkRuns (3): claude=[run-4]; codex=[run-5, run-6]\n"
        "Pause trigger: run-2 at CodingTask position 1 (ProtocolFailed)\n"
        "Resume permitted: no\n"
        "MemoryAudit completed: no\n"
        "Complete summary generated: no\n"
        "Formal score generated: no\n"
    )
    assert "RAW PRIVATE PROVIDER DETAIL" not in rendered
    assert "peer_pause_isolation_unproven" not in rendered
    assert "blocked-runs" not in rendered
    assert "records" not in rendered.lower()


def test_resume_rejects_pause_blocked_status_before_loading_runtime_or_dispatch(
    tmp_path: Path,
) -> None:
    status_path = (
        tmp_path
        / "formal-benchmark-execution"
        / "status"
        / "epoch-1.json"
    )
    status_path.parent.mkdir(parents=True)
    write_experiment_execution_status(_blocked_status(), status_path)
    request_path = (
        tmp_path
        / "formal-benchmark-execution"
        / "resume-authorization-request"
        / "epoch-1.json"
    )
    request_path.parent.mkdir(parents=True)
    request_bytes = b'{"scope":"synthetic-nonauthority"}'
    request_path.write_bytes(request_bytes)
    request_path.chmod(0o600)

    result, stdout, stderr = _invoke(
        "resume",
        "--artifact-root",
        str(tmp_path),
        "--paused-status",
        str(status_path),
        "--resume-authorization-request",
        str(request_path),
        "--plan",
        str(tmp_path / "must-not-load-plan.yaml"),
        "--suite",
        str(tmp_path / "must-not-load-suite.yaml"),
        "--scenario-store",
        str(tmp_path / "must-not-load-scenarios"),
        "--authorize-exact-resume-request-sha256",
        hashlib.sha256(request_bytes).hexdigest(),
    )

    assert result == 2
    assert stdout == ""
    assert "pause-blocked" in stderr
    assert "cannot be resumed" in stderr
    assert "did not start any BenchmarkRun" in stderr
    assert "peer_pause_isolation_unproven" not in stderr
    assert "RAW PRIVATE PROVIDER DETAIL" not in stderr


def test_status_reads_latest_paused_status_from_artifact_root_as_safe_json(
    tmp_path: Path,
) -> None:
    status_root = tmp_path / "formal-benchmark-execution" / "status"
    status_root.mkdir(parents=True)
    (status_root / "epoch-1.json").write_text("older invalid status\n", encoding="utf-8")
    write_experiment_execution_status(_paused_status(), status_root / "epoch-2.json")

    result, stdout, stderr = _invoke(
        "status",
        "--artifact-root",
        str(tmp_path),
        "--format",
        "json",
    )

    assert result == 0
    assert stderr == ""
    assert json.loads(stdout) == {
        "completed_run_ids": ["run-1", "run-2"],
        "closing_runs": [
            {
                "lane_id": "codex",
                "manifest_ordinal": 3,
                "requested_seam": "after_attempt",
                "run_id": "run-3",
            }
        ],
        "formal_score_generated": False,
        "manifest_source": {"byte_count": 4096, "sha256": "a" * 64},
        "memory_audit_completed": False,
        "not_started_by_lane": [
            {"lane_id": "claude", "run_ids": ["run-4"]},
            {"lane_id": "codex", "run_ids": ["run-5", "run-6"]},
        ],
        "pause": {
            "failed_at_run_ids": ["run-2"],
            "outcome_type": "ProtocolFailed",
            "task_position": 1,
            "trigger_run_id": "run-2",
        },
        "paused_runs": [
            {
                "lane_id": "codex",
                "manifest_ordinal": 3,
                "run_id": "run-3",
                "sealed_at_seam": "after_attempt",
                "state": "neutral_partial",
            }
        ],
        "run_counts": {
            "closing": 1,
            "completed": 2,
            "not_started": 3,
            "neutral_partial": 1,
        },
        "status": "paused",
        "summary_generated": False,
        "workflow": "formal_benchmark_execution",
    }
    assert (
        stdout
        == json.dumps(
            json.loads(stdout),
            sort_keys=True,
            separators=(",", ":"),
        )
        + "\n"
    )
    assert "RAW PRIVATE PROVIDER DETAIL" not in stdout
    assert "records.jsonl" not in stdout
    assert "records_source" not in stdout


def test_status_reads_completed_status_from_explicit_path_as_deterministic_text(
    tmp_path: Path,
) -> None:
    status_path = tmp_path / "completed.json"
    write_experiment_execution_status(_completed_status(), status_path)

    result, stdout, stderr = _invoke(
        "status",
        "--status-path",
        str(status_path),
        "--format",
        "text",
    )

    assert result == 0
    assert stderr == ""
    assert stdout == (
        "Formal benchmark execution status: COMPLETED\n"
        f"Manifest: sha256={'b' * 64} bytes=8192\n"
        "Completed BenchmarkRuns (2): run-1, run-2\n"
        "Closing BenchmarkRuns (0): none\n"
        "Neutral partial BenchmarkRuns (0): none\n"
        "NotStarted BenchmarkRuns (0): none\n"
        "Pause trigger: none\n"
        "MemoryAudit completed: yes\n"
        "Complete summary generated: yes\n"
        "Formal score generated: yes\n"
    )
    assert "records" not in stdout.lower()


def test_status_rejects_noncanonical_status_without_echoing_payload(tmp_path: Path) -> None:
    status_path = tmp_path / "status.json"
    status_path.write_text('{"private":"DO NOT ECHO"}\n', encoding="utf-8")
    status_path.chmod(0o600)

    result, stdout, stderr = _invoke(
        "status",
        "--status-path",
        str(status_path),
        "--format",
        "json",
    )

    assert result == 2
    assert stdout == ""
    assert "DO NOT ECHO" not in stderr
    assert "status" in stderr


def test_cli_help_uses_formal_benchmark_execution_name(capsys) -> None:
    try:
        main(["run", "--help"])
    except SystemExit as error:
        assert error.code == 0

    help_text = capsys.readouterr().out
    assert "formal benchmark execution" in help_text
    assert "formal experiment" not in help_text
    assert "Step 10" not in help_text
