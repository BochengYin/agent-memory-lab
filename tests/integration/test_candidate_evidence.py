from __future__ import annotations

import io
import json
import signal
import stat
from contextlib import contextmanager, nullcontext
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePosixPath

import pytest

import agent_memory_lab.experiment_orchestrator.execute_diagnostic_run as diagnostic_run_module
from agent_memory_lab.cli.main import main
from agent_memory_lab.execution.host_deadline import HostDeadlineExpired
from agent_memory_lab.experiment_orchestrator.execute_diagnostic_run import (
    DiagnosticRunError,
    DiagnosticRunRequest,
    execute_diagnostic_run,
)
from agent_memory_lab.feedback.sanitized_failure_feedback import (
    SanitizedFailureFeedbackProjector,
)
from agent_memory_lab.interfaces.execution_environment import ExecutionEnvironmentError
from agent_memory_lab.models.candidate_evidence import (
    AttemptCandidateEvidence,
    CandidateEvidenceRetentionClass,
)
from agent_memory_lab.models.evaluation import EvaluationPhase, EvaluationPhaseRequest
from agent_memory_lab.models.metrics import BenchmarkRunIdentity
from agent_memory_lab.models.outcomes import RunAbort
from agent_memory_lab.run_records.candidate_evidence import (
    CandidateEvidenceError,
    CandidateEvidenceStore,
    CandidateEvidenceVerificationError,
    replay_candidate_evidence,
)
from agent_memory_lab.run_records.recorder import RunRecorder
from agent_memory_lab.run_records.secret_filtering import (
    RejectingExactValueRunRecordSecretFilter,
)
from agent_memory_lab.run_records.summary import (
    produce_benchmark_run_summary,
    write_benchmark_run_summary,
)
from tests.integration.test_diagnostic_run_multi_attempt import (
    CountingMemoryMechanism,
    FakeCodingTaskEnvironment,
    RecordingAgent,
    SequencedEvaluationEnvironment,
    diagnostic_inputs,
)


class _SecretWritingTaskEnvironment(FakeCodingTaskEnvironment):
    def __init__(self, secret: bytes) -> None:
        super().__init__()
        self._secret = secret

    @contextmanager
    def agent_phase(self, request):
        assert self.open_request is not None
        (self.open_request.candidate_source / "accidental-secret.txt").write_bytes(self._secret)
        with super().agent_phase(request) as lease:
            yield lease


class _AttemptEvaluationFailureEnvironment(SequencedEvaluationEnvironment):
    def run_evaluation_phase(self, request: EvaluationPhaseRequest):
        if request.phase is EvaluationPhase.ATTEMPT:
            raise ExecutionEnvironmentError("synthetic evaluator control failure")
        return super().run_evaluation_phase(request)


class _CountingCandidateSecretFilter:
    def __init__(self) -> None:
        self.scanned_byte_counts: list[int] = []

    def filter_text(self, text: str) -> str:
        return text

    def reject_bytes(self, content: bytes) -> None:
        self.scanned_byte_counts.append(len(content))

    def reject_bytes_since(self, content: bytes, *, after_generation: int) -> int:
        if after_generation < 1:
            self.reject_bytes(content)
        return 1

    def candidate_evidence_seal(self):
        return nullcontext()


def _write_tree(root: Path, files: dict[str, bytes]) -> None:
    for relative_path, content in files.items():
        target = root / relative_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)


def test_attempt_evidence_replays_delta_and_cumulative_candidate_state(
    tmp_path: Path,
) -> None:
    task_entry = tmp_path / "task-entry"
    previous = tmp_path / "previous"
    candidate = tmp_path / "candidate"
    _write_tree(task_entry, {"app.py": b"value = 1\n", "deleted.txt": b"old\n"})
    _write_tree(previous, {"app.py": b"value = 2\n", "deleted.txt": b"old\n"})
    _write_tree(candidate, {"app.py": b"value = 3\n", "nested/new.bin": b"\x00\xff"})

    evidence_root = tmp_path / "records"
    store = CandidateEvidenceStore(
        evidence_root,
        secret_filter=RejectingExactValueRunRecordSecretFilter(),
    )
    first_evidence = store.seal_attempt(
        task_position=1,
        attempt_number=1,
        attempt_id="run:task-1:attempt-1",
        baseline_revision="baseline-revision",
        task_entry_snapshot=task_entry,
        previous_snapshot=task_entry,
        evaluator_snapshot=previous,
    )
    evidence = store.seal_attempt(
        task_position=1,
        attempt_number=2,
        attempt_id="run:task-1:attempt-2",
        baseline_revision="baseline-revision",
        task_entry_snapshot=task_entry,
        previous_snapshot=previous,
        evaluator_snapshot=candidate,
    )

    assert evidence.attempt_delta.changed_paths == (
        PurePosixPath("app.py"),
        PurePosixPath("deleted.txt"),
        PurePosixPath("nested"),
        PurePosixPath("nested/new.bin"),
    )
    assert evidence.task_cumulative.changed_paths == evidence.attempt_delta.changed_paths
    assert evidence.evaluator_snapshot_tree_sha256 == evidence.task_cumulative.result_tree_sha256
    for artifact in (
        evidence.task_entry_snapshot,
        evidence.attempt_delta,
        evidence.task_cumulative,
    ):
        artifact_path = evidence_root / artifact.relative_path
        assert stat.S_IMODE(artifact_path.stat().st_mode) == 0o400
        assert artifact_path.read_bytes()[9] == 255
    assert (
        stat.S_IMODE((evidence_root / evidence.attempt_delta.relative_path.parent).stat().st_mode)
        == 0o500
    )

    replay_root = tmp_path / "replayed"
    result = replay_candidate_evidence(
        evidence_root=evidence_root,
        evidence=evidence,
        previous_evidence=first_evidence,
        destination=replay_root,
    )

    assert result.attempt_delta_verified is True
    assert result.task_cumulative_verified is True
    assert result.evaluator_snapshot_tree_sha256 == evidence.evaluator_snapshot_tree_sha256
    assert (replay_root / "app.py").read_bytes() == b"value = 3\n"
    assert (replay_root / "nested/new.bin").read_bytes() == b"\x00\xff"
    assert not (replay_root / "deleted.txt").exists()
    assert not (replay_root / "app.py").stat().st_mode & (
        stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH
    )
    assert not (replay_root / "nested").stat().st_mode & (
        stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH
    )
    with pytest.raises(PermissionError):
        (replay_root / "app.py").write_bytes(b"changed\n")
    with pytest.raises(PermissionError):
        (replay_root / "nested/extra.py").write_text("changed\n", encoding="utf-8")


def test_attempt_evidence_replay_rejects_a_tampered_patch(tmp_path: Path) -> None:
    task_entry = tmp_path / "task-entry"
    candidate = tmp_path / "candidate"
    _write_tree(task_entry, {"app.py": b"value = 1\n"})
    _write_tree(candidate, {"app.py": b"value = 2\n"})
    evidence_root = tmp_path / "records"
    evidence = CandidateEvidenceStore(
        evidence_root,
        secret_filter=RejectingExactValueRunRecordSecretFilter(),
    ).seal_attempt(
        task_position=1,
        attempt_number=1,
        attempt_id="run:task-1:attempt-1",
        baseline_revision="baseline-revision",
        task_entry_snapshot=task_entry,
        previous_snapshot=task_entry,
        evaluator_snapshot=candidate,
    )
    patch = evidence_root / evidence.task_cumulative.relative_path
    patch.chmod(0o600)
    patch.write_bytes(patch.read_bytes() + b"tampered")
    patch.chmod(0o400)

    with pytest.raises(CandidateEvidenceVerificationError, match="(size|hash) mismatch"):
        replay_candidate_evidence(
            evidence_root=evidence_root,
            evidence=evidence,
            destination=tmp_path / "replayed",
        )


def test_attempt_evidence_replay_rejects_changed_path_metadata_drift(
    tmp_path: Path,
) -> None:
    task_entry = tmp_path / "task-entry"
    candidate = tmp_path / "candidate"
    _write_tree(task_entry, {"app.py": b"value = 1\n"})
    _write_tree(candidate, {"app.py": b"value = 2\n"})
    evidence_root = tmp_path / "records"
    evidence = CandidateEvidenceStore(
        evidence_root,
        secret_filter=RejectingExactValueRunRecordSecretFilter(),
    ).seal_attempt(
        task_position=1,
        attempt_number=1,
        attempt_id="run:task-1:attempt-1",
        baseline_revision="baseline-revision",
        task_entry_snapshot=task_entry,
        previous_snapshot=task_entry,
        evaluator_snapshot=candidate,
    )
    drifted = replace(
        evidence,
        task_cumulative=replace(evidence.task_cumulative, changed_paths=()),
    )

    with pytest.raises(CandidateEvidenceVerificationError, match="changed paths"):
        replay_candidate_evidence(
            evidence_root=evidence_root,
            evidence=drifted,
            destination=tmp_path / "replayed",
        )


def test_attempt_evidence_replay_rejects_an_intermediate_directory_symlink(
    tmp_path: Path,
) -> None:
    task_entry = tmp_path / "task-entry"
    candidate = tmp_path / "candidate"
    _write_tree(task_entry, {"app.py": b"value = 1\n"})
    _write_tree(candidate, {"app.py": b"value = 2\n"})
    evidence_root = tmp_path / "records"
    evidence = CandidateEvidenceStore(
        evidence_root,
        secret_filter=RejectingExactValueRunRecordSecretFilter(),
    ).seal_attempt(
        task_position=1,
        attempt_number=1,
        attempt_id="run:task-1:attempt-1",
        baseline_revision="baseline-revision",
        task_entry_snapshot=task_entry,
        previous_snapshot=task_entry,
        evaluator_snapshot=candidate,
    )
    attempt_root = evidence_root / evidence.task_cumulative.relative_path.parent
    moved_root = tmp_path / "moved-attempt"
    attempt_root.chmod(0o700)
    attempt_root.rename(moved_root)
    moved_root.chmod(0o500)
    attempt_root.symlink_to(moved_root, target_is_directory=True)

    with pytest.raises(CandidateEvidenceVerificationError, match="unsafe"):
        replay_candidate_evidence(
            evidence_root=evidence_root,
            evidence=evidence,
            destination=tmp_path / "replayed",
        )


def test_attempt_evidence_replay_verifies_the_previous_attempt_artifact_seal(
    tmp_path: Path,
) -> None:
    task_entry = tmp_path / "task-entry"
    previous = tmp_path / "previous"
    candidate = tmp_path / "candidate"
    _write_tree(task_entry, {"app.py": b"value = 1\n"})
    _write_tree(previous, {"app.py": b"value = 2\n"})
    _write_tree(candidate, {"app.py": b"value = 3\n"})
    evidence_root = tmp_path / "records"
    store = CandidateEvidenceStore(
        evidence_root,
        secret_filter=RejectingExactValueRunRecordSecretFilter(),
    )
    first_evidence = store.seal_attempt(
        task_position=1,
        attempt_number=1,
        attempt_id="run:task-1:attempt-1",
        baseline_revision="baseline-revision",
        task_entry_snapshot=task_entry,
        previous_snapshot=task_entry,
        evaluator_snapshot=previous,
    )
    second_evidence = store.seal_attempt(
        task_position=1,
        attempt_number=2,
        attempt_id="run:task-1:attempt-2",
        baseline_revision="baseline-revision",
        task_entry_snapshot=task_entry,
        previous_snapshot=previous,
        evaluator_snapshot=candidate,
    )
    previous_patch = evidence_root / first_evidence.task_cumulative.relative_path
    previous_patch.chmod(0o600)
    previous_patch.write_bytes(previous_patch.read_bytes() + b"tampered")
    previous_patch.chmod(0o400)

    with pytest.raises(CandidateEvidenceVerificationError, match="(size|hash) mismatch"):
        replay_candidate_evidence(
            evidence_root=evidence_root,
            evidence=second_evidence,
            previous_evidence=first_evidence,
            destination=tmp_path / "replayed",
        )


def test_diagnostic_candidate_evidence_has_a_ninety_day_non_destructive_retention_gate(
    tmp_path: Path,
) -> None:
    task_entry = tmp_path / "task-entry"
    candidate = tmp_path / "candidate"
    _write_tree(task_entry, {"app.py": b"value = 1\n"})
    _write_tree(candidate, {"app.py": b"value = 2\n"})
    sealed_at = datetime(2026, 7, 25, 1, 2, 3, tzinfo=UTC)

    evidence = CandidateEvidenceStore(
        tmp_path / "records",
        secret_filter=RejectingExactValueRunRecordSecretFilter(),
        retention_class=CandidateEvidenceRetentionClass.DIAGNOSTIC_90_DAYS,
        clock=lambda: sealed_at,
    ).seal_attempt(
        task_position=1,
        attempt_number=1,
        attempt_id="run:task-1:attempt-1",
        baseline_revision="baseline-revision",
        task_entry_snapshot=task_entry,
        previous_snapshot=task_entry,
        evaluator_snapshot=candidate,
    )

    assert evidence.retention.retention_class is (
        CandidateEvidenceRetentionClass.DIAGNOSTIC_90_DAYS
    )
    assert evidence.retention.sealed_at_utc == sealed_at
    assert evidence.retention.expires_at_utc == sealed_at + timedelta(days=90)
    assert evidence.retention.prune_requires_encrypted_archive is True

    formal = CandidateEvidenceStore(
        tmp_path / "formal-records",
        secret_filter=RejectingExactValueRunRecordSecretFilter(),
        retention_class=CandidateEvidenceRetentionClass.FORMAL_INDEFINITE,
        clock=lambda: sealed_at,
    ).seal_attempt(
        task_position=1,
        attempt_number=1,
        attempt_id="formal-run:task-1:attempt-1",
        baseline_revision="baseline-revision",
        task_entry_snapshot=task_entry,
        previous_snapshot=task_entry,
        evaluator_snapshot=candidate,
    )
    assert formal.retention.retention_class is (CandidateEvidenceRetentionClass.FORMAL_INDEFINITE)
    assert formal.retention.expires_at_utc is None


def test_candidate_capture_reuses_previously_scanned_unchanged_file_content(
    tmp_path: Path,
) -> None:
    task_entry = tmp_path / "task-entry"
    first_candidate = tmp_path / "first-candidate"
    second_candidate = tmp_path / "second-candidate"
    unchanged = b"u" * (1024 * 1024)
    _write_tree(task_entry, {"large.bin": unchanged, "app.py": b"x"})
    _write_tree(first_candidate, {"large.bin": unchanged, "app.py": b"yy"})
    _write_tree(second_candidate, {"large.bin": unchanged, "app.py": b"zzz"})
    secret_filter = _CountingCandidateSecretFilter()
    store = CandidateEvidenceStore(
        tmp_path / "records",
        secret_filter=secret_filter,
    )

    store.seal_attempt(
        task_position=1,
        attempt_number=1,
        attempt_id="run:task-1:attempt-1",
        baseline_revision="baseline-revision",
        task_entry_snapshot=task_entry,
        previous_snapshot=task_entry,
        evaluator_snapshot=first_candidate,
    )
    store.seal_attempt(
        task_position=1,
        attempt_number=2,
        attempt_id="run:task-1:attempt-2",
        baseline_revision="baseline-revision",
        task_entry_snapshot=task_entry,
        previous_snapshot=first_candidate,
        evaluator_snapshot=second_candidate,
    )

    assert secret_filter.scanned_byte_counts.count(len(unchanged)) == 1
    assert secret_filter.scanned_byte_counts.count(1) == 1
    assert secret_filter.scanned_byte_counts.count(2) == 1
    assert secret_filter.scanned_byte_counts.count(3) == 1


def test_unchanged_candidate_bytes_are_rescanned_for_new_registry_generations(
    tmp_path: Path,
) -> None:
    secret = "synthetic-later-rotation-secret"
    task_entry = tmp_path / "task-entry"
    candidate = tmp_path / "candidate"
    _write_tree(task_entry, {"app.py": secret.encode("utf-8")})
    _write_tree(candidate, {"app.py": secret.encode("utf-8")})
    secret_filter = RejectingExactValueRunRecordSecretFilter()
    store = CandidateEvidenceStore(
        tmp_path / "records",
        secret_filter=secret_filter,
    )
    store.seal_attempt(
        task_position=1,
        attempt_number=1,
        attempt_id="run:task-1:attempt-1",
        baseline_revision="baseline-revision",
        task_entry_snapshot=task_entry,
        previous_snapshot=task_entry,
        evaluator_snapshot=candidate,
    )
    secret_filter.register_secret_values((secret,))

    with pytest.raises(CandidateEvidenceError, match="inspection failed"):
        store.seal_attempt(
            task_position=1,
            attempt_number=2,
            attempt_id="run:task-1:attempt-2",
            baseline_revision="baseline-revision",
            task_entry_snapshot=task_entry,
            previous_snapshot=candidate,
            evaluator_snapshot=candidate,
        )


def test_cli_replays_an_attempt_only_after_verifying_its_sealed_record_source(
    tmp_path: Path,
) -> None:
    scenario, policies = diagnostic_inputs(max_attempts=2)
    recorder = RunRecorder(tmp_path / "run-records")
    execute_diagnostic_run(
        DiagnosticRunRequest(
            benchmark_run_id="replay-run",
            scenario=scenario,
            task_position=1,
            work_root=tmp_path / "work",
            policies=policies,
            agent=RecordingAgent(),
            memory_mechanism=CountingMemoryMechanism(),
            execution_environment=SequencedEvaluationEnvironment(),
            feedback_projector=SanitizedFailureFeedbackProjector(),
            recorder=recorder,
        )
    )
    summary = produce_benchmark_run_summary(
        identity=BenchmarkRunIdentity(
            run_id="replay-run",
            plan_id="replay-plan",
            suite_id="replay-suite",
            suite_version="1.0.0",
            suite_content_sha256="a" * 64,
            scenario_id=scenario.scenario_id,
            scenario_content_sha256="b" * 64,
            coding_agent_id="test-agent",
            variant_id="test-variant",
            mechanism_id="counting-memory",
            block_id="block-1",
            repetition=1,
            planned_ordinal=1,
            scenario_task_count=1,
        ),
        recorder=recorder,
        scenario=replace(scenario, coding_tasks=scenario.coding_tasks[:1]),
    )
    summary_path = tmp_path / "summary.json"
    write_benchmark_run_summary(summary, summary_path)
    summary_text = summary_path.read_text(encoding="utf-8")
    assert "private-candidate-evidence" not in summary_text
    persisted_attempts = [
        json.loads(line)["payload"]
        for line in (recorder.root / "records.jsonl").read_text(encoding="utf-8").splitlines()
        if json.loads(line)["payload_type"] == "AttemptRecord"
    ]
    assert set(persisted_attempts[1]["candidate_evidence"]) == {
        "attempt_delta",
        "attempt_id",
        "attempt_number",
        "baseline_revision",
        "evaluator_snapshot_tree_sha256",
        "excluded_control_paths",
        "retention",
        "schema_version",
        "task_cumulative",
        "task_entry_snapshot",
        "task_position",
    }
    output_path = tmp_path / "replayed"
    stdout = io.StringIO()
    stderr = io.StringIO()

    exit_code = main(
        [
            "replay-attempt",
            "--run-summary",
            str(summary_path),
            "--run-record-file",
            str(recorder.root / "records.jsonl"),
            "--task-position",
            "1",
            "--attempt-number",
            "2",
            "--output",
            str(output_path),
        ],
        stdout=stdout,
        stderr=stderr,
    )

    assert exit_code == 0
    assert stderr.getvalue() == ""
    result = json.loads(stdout.getvalue())
    assert result == {
        "attempt_delta_verified": True,
        "attempt_number": 2,
        "evaluator_snapshot_tree_sha256": result["evaluator_snapshot_tree_sha256"],
        "record_source_verified": True,
        "recorded_correctness": "pass",
        "recorded_evaluation_available": True,
        "recorded_test_outcome_counts": {"FAIL": 0, "PASS": 3},
        "task_cumulative_verified": True,
        "task_position": 1,
    }
    assert output_path.is_dir()


def test_registered_secret_in_candidate_evidence_fails_closed_before_cleanup(
    tmp_path: Path,
) -> None:
    secret = b"synthetic-registered-candidate-secret"
    scenario, policies = diagnostic_inputs(max_attempts=1)
    secret_filter = RejectingExactValueRunRecordSecretFilter((secret.decode("ascii"),))
    recorder = RunRecorder(tmp_path / "run-records", secret_filter=secret_filter)
    environment = SequencedEvaluationEnvironment(passing_attempt=1)
    environment.task_environment = _SecretWritingTaskEnvironment(secret)

    with pytest.raises(DiagnosticRunError, match="candidate evidence") as raised:
        execute_diagnostic_run(
            DiagnosticRunRequest(
                benchmark_run_id="secret-rejection-run",
                scenario=scenario,
                task_position=1,
                work_root=tmp_path / "work",
                policies=policies,
                agent=RecordingAgent(),
                memory_mechanism=CountingMemoryMechanism(),
                execution_environment=environment,
                feedback_projector=SanitizedFailureFeedbackProjector(),
                recorder=recorder,
            )
        )

    assert secret.decode("ascii") not in str(raised.value)
    assert environment.task_environment.closed is True
    assert not tuple((recorder.root / "private-candidate-evidence").rglob("*.patch.json.gz"))


def test_evaluator_failure_seals_candidate_evidence_before_runtime_cleanup(
    tmp_path: Path,
) -> None:
    scenario, policies = diagnostic_inputs(max_attempts=1)
    recorder = RunRecorder(tmp_path / "run-records")
    environment = _AttemptEvaluationFailureEnvironment()

    with pytest.raises(DiagnosticRunError, match="synthetic evaluator control failure"):
        execute_diagnostic_run(
            DiagnosticRunRequest(
                benchmark_run_id="evaluation-failure-evidence-run",
                scenario=scenario,
                task_position=1,
                work_root=tmp_path / "work",
                policies=policies,
                agent=RecordingAgent(),
                memory_mechanism=CountingMemoryMechanism(),
                execution_environment=environment,
                feedback_projector=SanitizedFailureFeedbackProjector(),
                recorder=recorder,
            )
        )

    evidence_envelope = next(
        envelope
        for envelope in recorder.envelopes
        if isinstance(envelope.payload, AttemptCandidateEvidence)
    )
    abort_envelope = next(
        envelope for envelope in recorder.envelopes if isinstance(envelope.payload, RunAbort)
    )
    assert evidence_envelope.sequence_number < abort_envelope.sequence_number
    assert (recorder.root / evidence_envelope.payload.task_cumulative.relative_path).is_file()
    assert environment.task_environment.closed is True


def test_candidate_evidence_seal_deadline_aborts_before_evaluator_execution(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scenario, policies = diagnostic_inputs(max_attempts=1)
    recorder = RunRecorder(tmp_path / "run-records")
    environment = SequencedEvaluationEnvironment()
    real_deadline = diagnostic_run_module.interrupt_at_host_deadline

    @contextmanager
    def expire_candidate_evidence_deadline(**arguments):
        if arguments["phase_label"] == "candidate evidence seal":
            raise HostDeadlineExpired("synthetic candidate evidence deadline")
        with real_deadline(**arguments):
            yield

    monkeypatch.setattr(
        diagnostic_run_module,
        "interrupt_at_host_deadline",
        expire_candidate_evidence_deadline,
    )

    with pytest.raises(DiagnosticRunError, match="safety deadline"):
        execute_diagnostic_run(
            DiagnosticRunRequest(
                benchmark_run_id="candidate-evidence-deadline-run",
                scenario=scenario,
                task_position=1,
                work_root=tmp_path / "work",
                policies=policies,
                agent=RecordingAgent(),
                memory_mechanism=CountingMemoryMechanism(),
                execution_environment=environment,
                feedback_projector=SanitizedFailureFeedbackProjector(),
                recorder=recorder,
            )
        )

    assert not any(
        isinstance(envelope.payload, AttemptCandidateEvidence) for envelope in recorder.envelopes
    )
    assert environment.task_environment.closed is True


def test_candidate_evidence_journal_append_runs_after_the_alarm_is_disarmed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scenario, policies = diagnostic_inputs(max_attempts=1)
    recorder = RunRecorder(tmp_path / "run-records")
    real_append = RunRecorder._append
    observed_evidence_append = False

    def assert_disarmed_append(
        self: RunRecorder,
        payload,
        *,
        task_position: int | None,
    ) -> None:
        nonlocal observed_evidence_append
        if isinstance(payload, AttemptCandidateEvidence):
            observed_evidence_append = True
            assert signal.getitimer(signal.ITIMER_REAL)[0] == 0.0
        real_append(self, payload, task_position=task_position)

    monkeypatch.setattr(RunRecorder, "_append", assert_disarmed_append)

    execute_diagnostic_run(
        DiagnosticRunRequest(
            benchmark_run_id="candidate-evidence-disarmed-append-run",
            scenario=scenario,
            task_position=1,
            work_root=tmp_path / "work",
            policies=policies,
            agent=RecordingAgent(),
            memory_mechanism=CountingMemoryMechanism(),
            execution_environment=SequencedEvaluationEnvironment(passing_attempt=1),
            feedback_projector=SanitizedFailureFeedbackProjector(),
            recorder=recorder,
        )
    )

    assert observed_evidence_append is True
