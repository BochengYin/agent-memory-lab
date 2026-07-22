from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml

from agent_memory_lab.cli.build_application import (
    ExecutionAgentImageBinding,
    ExecutionEnvironmentConstructionSpec,
    ExecutionEvaluatorBinding,
    FormalRuntimeBindings,
    admit_and_build_application,
    build_application,
)
from agent_memory_lab.execution.container_image_admission import (
    ContainerImageAdmissionRequest,
    TrustedContainerImageAdmission,
    _inspect_and_admit_container_image,
)
from agent_memory_lab.execution.environment_cleanup import EnvironmentCleanupCommand
from agent_memory_lab.experiment_orchestrator.execute_experiment import (
    FormalExperimentReachedAbort,
)
from agent_memory_lab.experiment_orchestrator.execute_run import (
    FormalRunAborted,
    FormalRunExecutionError,
    execute_run,
)
from agent_memory_lab.experiment_orchestrator.formal_admission import (
    FormalAgentRuntime,
    FormalExperimentAdmissionError,
    FormalExperimentAdmissionRequest,
    FormalMemoryMechanismFactory,
    admit_formal_experiment,
)
from agent_memory_lab.experiment_orchestrator.plan_experiment import plan_experiment
from agent_memory_lab.implementations.agents.reference_solution import ReferenceSolutionAgent
from agent_memory_lab.implementations.evaluators.pytest_evaluator import PytestEvaluator
from agent_memory_lab.implementations.memory_mechanisms.none import NoneMemoryMechanism
from agent_memory_lab.models.audit import MemoryAuditStatus, MemoryAuditVerdict
from agent_memory_lab.models.benchmark import GuardVisibility
from agent_memory_lab.models.evaluation import EvaluationPhase
from agent_memory_lab.models.memory import AppliedMemorySetupRecord, MemoryCleanupRecord
from agent_memory_lab.models.outcomes import (
    BenchmarkRunDisposition,
    BenchmarkRunIncident,
    Completed,
    CompletedBenchmarkRun,
    EffectiveCompletedBenchmarkRun,
    FailedAt,
    FailedBetweenPositions,
    IncidentActor,
    IncidentKind,
    ProtocolFailed,
    RunAbort,
)
from agent_memory_lab.models.run_records import (
    AttemptRecord,
    BenchmarkRunSummaryCommitment,
    EmergencyEnvironmentCleanupEvidence,
    EnvironmentCloseEvidence,
    EnvironmentResourceDisposition,
    PolicyResolutionRecord,
    PositionReached,
    PositionSealed,
)
from agent_memory_lab.run_records.recorder import RunRecordSecretFilteringError
from agent_memory_lab.run_records.summary import load_benchmark_run_summary
from tests.integration.test_diagnostic_run_multi_attempt import (
    GuardDivergenceThenCloseFailureEnvironment,
)
from tests.integration.test_diagnostic_run_incident import (
    PartialAgentCloseEnvironment,
)
from tests.support.credential_free_trace import CredentialFreeTraceEnvironment
from tests.support.formal_environment_runtime import (
    CredentialFreeFormalEnvironmentRuntime,
    formal_environment_runtime_declaration,
)


class _OrderedUtcClock:
    def __init__(self) -> None:
        self._value = 0

    def __call__(self) -> datetime:
        self._value += 1
        return datetime(2026, 7, 16, tzinfo=UTC) + timedelta(microseconds=self._value)


@dataclass(frozen=True)
class _NotReadyFormalEnvironmentRuntime(CredentialFreeFormalEnvironmentRuntime):
    """Runtime proving the formal pre-artifact readiness seam is authoritative."""

    def preflight_before_artifact_creation(self) -> None:
        raise FormalRunExecutionError("formal project OAuth source is not READY")


def _cleanup_command(
    cleanup_id: str,
    operation: str,
    order_path: Path,
    label: str,
) -> EnvironmentCleanupCommand:
    return EnvironmentCleanupCommand(
        cleanup_id=cleanup_id,
        arguments=(
            sys.executable,
            str(Path(__file__).parents[1] / "support/environment_cleanup_driver.py"),
            operation,
            str(order_path),
            label,
        ),
    )


class _TrustedImageRunner:
    def __init__(self, image_content_id: str) -> None:
        self._image_content_id = image_content_id

    def __call__(
        self,
        command: list[str],
        **kwargs: object,
    ) -> subprocess.CompletedProcess[str]:
        del kwargs
        arguments = command[1:]
        if arguments[:2] == ["image", "inspect"]:
            return subprocess.CompletedProcess(
                command,
                0,
                f"{self._image_content_id}\tlinux\tarm64\n",
                "",
            )
        if arguments and arguments[0] == "create":
            return subprocess.CompletedProcess(command, 0, "e" * 64 + "\n", "")
        if arguments[:2] == ["start", "--attach"]:
            return subprocess.CompletedProcess(
                command,
                0,
                json.dumps(
                    {
                        "schema_version": 1,
                        "python_version": "3.11.9",
                        "node_version": "v22.17.0",
                        "cli_versions": [],
                        "dependency_versions": [],
                        "tools": [],
                    },
                    sort_keys=True,
                )
                + "\n",
                "",
            )
        if arguments[:2] == ["rm", "--force"]:
            return subprocess.CompletedProcess(command, 0, "e" * 64 + "\n", "")
        if arguments and arguments[0] == "ps":
            return subprocess.CompletedProcess(command, 0, "", "")
        raise AssertionError(command)


def _trusted_image(
    tmp_path: Path,
    *,
    label: str,
    image_digest_character: str,
    content_digest_character: str,
) -> TrustedContainerImageAdmission:
    request = ContainerImageAdmissionRequest(
        image_reference=(f"example.invalid/{label}@sha256:" + image_digest_character * 64),
        expected_platform="linux/arm64",
        expected_python_version="3.11.9",
        expected_node_version="v22.17.0",
        expected_cli_versions=(),
        expected_dependency_versions=(),
        expected_tools=(),
    )
    return _inspect_and_admit_container_image(
        request,
        docker_client_root=tmp_path / "trusted-images" / label,
        command_runner=_TrustedImageRunner("sha256:" + content_digest_character * 64),
        container_identity_factory=lambda: (
            f"formal-trace-{label}",
            f"formal-trace-{label}",
        ),
    )


def _content_hash(root: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(candidate for candidate in root.rglob("*") if candidate.is_file()):
        digest.update(path.relative_to(root).as_posix().encode("utf-8"))
        digest.update(b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def _write_inputs(tmp_path: Path, *, comparative: bool = False):
    scenario_root = tmp_path / "scenarios/credential-free-trace"
    repository = scenario_root / "public/repository"
    tasks = scenario_root / "public/coding_tasks"
    visible_guards = scenario_root / "public/visible_guards"
    hidden_guards = scenario_root / "private/hidden_tests"
    reference_solution = scenario_root / "private/reference_solutions/set-answer"
    for directory in (
        repository,
        tasks,
        visible_guards,
        hidden_guards,
        reference_solution,
    ):
        directory.mkdir(parents=True)
    (repository / "product.py").write_text("answer = 0\n", encoding="utf-8")
    (tasks / "task.md").write_text("Set answer to 42.\n", encoding="utf-8")
    (reference_solution / "product.py").write_text("answer = 42\n", encoding="utf-8")
    visible_guard = visible_guards / "test_regression.py"
    hidden_guard = hidden_guards / "test_target.py"
    visible_guard.write_text("def test_regression():\n    assert True\n", encoding="utf-8")
    hidden_guard.write_text("def test_target():\n    assert True\n", encoding="utf-8")
    scenario = {
        "schema_version": 1,
        "scenario_id": "credential-free-trace",
        "version": "1",
        "source_revision": "0123456789abcdef",
        "repository_source_path": "public/repository",
        "code_state_policy": "reset",
        "coding_tasks": [
            {
                "coding_task_id": "set-answer",
                "position": 1,
                "specification_path": "public/coding_tasks/task.md",
                "reference_solution_path": ("private/reference_solutions/set-answer"),
            }
        ],
        "authoritative_guards": [
            {
                "guard_id": "visible-regression",
                "visibility": "visible",
                "source_path": "public/visible_guards/test_regression.py",
                "content_sha256": hashlib.sha256(visible_guard.read_bytes()).hexdigest(),
                "evaluator_mount_path": "/authoritative/visible/test_regression.py",
                "selector": "test_regression.py::test_regression",
                "role": "regression",
                "flaky_policy": "stable",
                "expected_phase": "all_snapshots",
            },
            {
                "guard_id": "hidden-target",
                "visibility": "hidden",
                "source_path": "private/hidden_tests/test_target.py",
                "content_sha256": hashlib.sha256(hidden_guard.read_bytes()).hexdigest(),
                "evaluator_mount_path": "/authoritative/hidden/test_target.py",
                "selector": "test_target.py::test_target",
                "role": "target",
                "flaky_policy": "stable",
                "expected_phase": "attempt",
            },
        ],
    }
    (scenario_root / "scenario.yaml").write_text(
        yaml.safe_dump(scenario, sort_keys=False),
        encoding="utf-8",
    )
    suite = {
        "schema_version": 1,
        "benchmark_id": "coding_agent_memory_continuity",
        "suite_id": "trace-v1",
        "version": "1.0.0",
        "scoring_protocol_id": "ordered-progress-v1",
        "feedback_policy": "sanitized_failure_feedback",
        "attempt_policy": {
            "max_attempts_per_coding_task": 1,
            "agent_phase_timeout_seconds": 7200,
        },
        "phase_deadline_policy": {
            "agent_phase_close_timeout_seconds": 120,
            "memory_setup_timeout_seconds": 600,
            "evaluation_invocation_timeout_seconds": 300,
            "evaluation_phase_timeout_seconds": 700,
            "evaluation_overhead_margin_seconds": 100,
            "finalization_timeout_seconds": 120,
            "memory_cleanup_timeout_seconds": 120,
            "environment_close_timeout_seconds": 60,
        },
        "repository_scenarios": [
            {
                "scenario_id": "credential-free-trace",
                "content_sha256": _content_hash(scenario_root),
            }
        ],
    }
    suite_path = tmp_path / "suite.yaml"
    suite_path.write_text(yaml.safe_dump(suite, sort_keys=False), encoding="utf-8")
    plan = {
        "schema_version": 1,
        "plan_id": "credential-free-formal-trace",
        "suite_id": "trace-v1",
        "suite_version": "1.0.0",
        "suite_content_sha256": hashlib.sha256(suite_path.read_bytes()).hexdigest(),
        "scenario_ids": ["credential-free-trace"],
        "coding_agent_ids": ["reference-solution"],
        "variants": (
            [
                {
                    "variant_id": "none-a",
                    "mechanism_id": "none",
                    "role": "production",
                },
                {
                    "variant_id": "none-b",
                    "mechanism_id": "none",
                    "role": "production",
                },
            ]
            if comparative
            else [
                {
                    "variant_id": "none-diagnostic",
                    "mechanism_id": "none",
                    "role": "diagnostic",
                }
            ]
        ),
        "repetitions": 2,
        "scheduling_policy": ("balanced_interleaved" if comparative else "sequential_diagnostic"),
        "randomization_seed": 731,
        "max_replacement_blocks": 0,
    }
    plan_path = tmp_path / "plan.yaml"
    plan_path.write_text(yaml.safe_dump(plan, sort_keys=False), encoding="utf-8")
    return plan_experiment(
        plan_manifest_path=plan_path,
        suite_manifest_path=suite_path,
        scenario_store=tmp_path / "scenarios",
    )


def _admit(tmp_path: Path, *, mechanism_create=None, comparative: bool = False):
    planned = _write_inputs(tmp_path, comparative=comparative)
    scenario = planned.expanded_suite.repository_scenarios[0]
    agent_image = _trusted_image(
        tmp_path,
        label="reference-agent",
        image_digest_character="a",
        content_digest_character="b",
    )
    evaluator_image = _trusted_image(
        tmp_path,
        label="trace-evaluator",
        image_digest_character="c",
        content_digest_character="d",
    )
    admission = admit_formal_experiment(
        FormalExperimentAdmissionRequest(
            planned_experiment=planned,
            agents=(
                FormalAgentRuntime(
                    coding_agent_id="reference-solution",
                    provider_id="reference-solution",
                    model_id="deterministic-local",
                    model_request_parameters=(),
                    agent=ReferenceSolutionAgent(
                        scenario.bundle_root / "private/reference_solutions"
                    ),
                    image=agent_image,
                ),
            ),
            memory_mechanisms=(
                FormalMemoryMechanismFactory(
                    mechanism_id="none",
                    configuration_sha256="0" * 64,
                    create=mechanism_create or NoneMemoryMechanism,
                ),
            ),
            evaluator_id="pytest",
            evaluator_configuration_sha256="1" * 64,
            evaluator_image=evaluator_image,
            execution_environment=formal_environment_runtime_declaration(),
        )
    )
    return planned, admission


def _persisted_run_records(artifact_root: Path, run_id: str) -> list[dict[str, object]]:
    record_path = artifact_root / "runs" / run_id / "records" / "records.jsonl"
    return [json.loads(line) for line in record_path.read_text(encoding="utf-8").splitlines()]


def _credential_free_formal_environment_runtime(
    admission,
) -> CredentialFreeFormalEnvironmentRuntime:
    return CredentialFreeFormalEnvironmentRuntime(
        construction_spec=ExecutionEnvironmentConstructionSpec(
            declaration=admission.runtime_declaration.execution_environment,
            agent_images=tuple(
                ExecutionAgentImageBinding(agent.coding_agent_id, agent.image)
                for agent in admission.agents
            ),
            evaluator=ExecutionEvaluatorBinding(
                evaluator_id=admission.runtime_declaration.evaluator.evaluator_id,
                configuration_sha256=(admission.runtime_declaration.evaluator.configuration_sha256),
                image=admission.evaluator_image,
                evaluator=PytestEvaluator(),
            ),
        )
    )


def test_build_application_rejects_a_bare_planned_experiment(tmp_path: Path) -> None:
    planned, _ = _admit(tmp_path)

    with pytest.raises(TypeError, match="FormalExperimentAdmission"):
        build_application(
            admission=planned,
            artifact_root=tmp_path / "artifacts",
            execution_environment_factory=lambda request: CredentialFreeTraceEnvironment(),
        )


def test_composition_repeats_plan_wide_admission_before_creating_artifacts(
    tmp_path: Path,
) -> None:
    planned, admission = _admit(tmp_path)
    artifact_root = tmp_path / "artifacts"
    task_specification = (
        planned.expanded_suite.repository_scenarios[0].bundle_root / "public/coding_tasks/task.md"
    )
    task_specification.write_text("Changed after the runtime was selected.\n", encoding="utf-8")

    with pytest.raises(FormalExperimentAdmissionError, match="scenario.*content"):
        admit_and_build_application(
            planned_experiment=planned,
            authorized_runtime_declaration=admission.runtime_declaration,
            artifact_root=artifact_root,
            runtime_bindings=FormalRuntimeBindings(
                agents=admission.agents,
                memory_mechanisms=admission.memory_mechanisms,
                execution_environment_runtime=_credential_free_formal_environment_runtime(
                    admission
                ),
            ),
        )

    assert not artifact_root.exists()


def test_formal_runtime_preflight_fails_before_experiment_artifact_creation(
    tmp_path: Path,
) -> None:
    planned, admission = _admit(tmp_path)
    artifact_root = tmp_path / "not-ready-artifacts"
    runtime = _credential_free_formal_environment_runtime(admission)

    with pytest.raises(
        FormalRunExecutionError,
        match="project OAuth source is not READY",
    ):
        admit_and_build_application(
            planned_experiment=planned,
            authorized_runtime_declaration=admission.runtime_declaration,
            artifact_root=artifact_root,
            runtime_bindings=FormalRuntimeBindings(
                agents=admission.agents,
                memory_mechanisms=admission.memory_mechanisms,
                execution_environment_runtime=(
                    _NotReadyFormalEnvironmentRuntime(construction_spec=runtime.construction_spec)
                ),
            ),
        ).execute()

    assert not artifact_root.exists()


def test_credential_free_formal_composition_seals_the_batch_before_reduction(
    tmp_path: Path,
) -> None:
    planned, admission = _admit(tmp_path)

    result = admit_and_build_application(
        planned_experiment=planned,
        authorized_runtime_declaration=admission.runtime_declaration,
        artifact_root=tmp_path / "artifacts",
        runtime_bindings=FormalRuntimeBindings(
            agents=admission.agents,
            memory_mechanisms=admission.memory_mechanisms,
            execution_environment_runtime=_credential_free_formal_environment_runtime(admission),
        ),
        recorder_clock=_OrderedUtcClock(),
    ).execute()

    assert result.manifest.schedule == admission.planned_experiment.schedule
    assert result.score.scheduled_run_count == 2
    assert len(result.runs) == 2
    assert all(
        isinstance(run.raw_execution.raw_benchmark_run_outcome, CompletedBenchmarkRun)
        for run in result.runs
    )
    assert all(
        isinstance(run.raw_execution.raw_coding_task_results[0].outcome, Completed)
        for run in result.runs
    )
    assert all(run.summary.disposition is BenchmarkRunDisposition.SCORED for run in result.runs)
    assert all(
        isinstance(
            run.summary.effective_benchmark_run_outcome,
            EffectiveCompletedBenchmarkRun,
        )
        for run in result.runs
    )
    assert all(
        run.summary.position_markers.reached_positions == (1,)
        and run.summary.position_markers.sealed_positions == (1,)
        for run in result.runs
    )
    assert all(load_benchmark_run_summary(run.summary_path) == run.summary for run in result.runs)
    assert all(run.raw_execution.materialized_task.candidate_source.exists() for run in result.runs)

    raw_seal_times = []
    audit_times = []
    for run in result.runs:
        payloads = [envelope.payload for envelope in run.recorder.envelopes]
        assert isinstance(payloads[-1], BenchmarkRunSummaryCommitment)
        policy = next(
            payload for payload in payloads if isinstance(payload, PolicyResolutionRecord)
        )
        assert policy.policies.attempt_policy.agent_phase_timeout_seconds == 7200
        assert policy.policies.phase_deadline_policy.agent_phase_close_timeout_seconds == 120
        assert sum(isinstance(payload, AppliedMemorySetupRecord) for payload in payloads) == 1
        assert sum(isinstance(payload, MemoryCleanupRecord) for payload in payloads) == 1
        attempt = next(payload for payload in payloads if isinstance(payload, AttemptRecord))
        attempt_evaluation = attempt.evaluation
        assert attempt_evaluation.snapshot.phase is EvaluationPhase.ATTEMPT
        assert attempt_evaluation.guard_assets_verified is True
        assert {
            observation.visibility for observation in attempt_evaluation.snapshot.observations
        } == {GuardVisibility.VISIBLE, GuardVisibility.HIDDEN}
        raw_seal_times.extend(
            envelope.recorded_at_utc
            for envelope in run.recorder.envelopes
            if isinstance(
                envelope.payload,
                (CompletedBenchmarkRun, FailedAt, FailedBetweenPositions),
            )
        )
        audit_times.extend(
            envelope.recorded_at_utc
            for envelope in run.recorder.envelopes
            if isinstance(envelope.payload, MemoryAuditVerdict)
        )
    assert len(raw_seal_times) == len(audit_times) == 2
    assert max(raw_seal_times) < min(audit_times)

    group = result.score.groups[0]
    assert group.outcomes.scheduled_run_count == 2
    assert group.outcomes.scored_run_count == 2
    assert group.outcomes.scenario_completion_rate.fraction == (2, 2)


def test_formal_batch_summarizes_a_safe_pre_position_abort_and_continues_schedule(
    tmp_path: Path,
) -> None:
    _, admission = _admit(tmp_path)
    scheduled_runs = admission.planned_experiment.schedule.runs
    environment_requests = []
    cleanup_order_path = tmp_path / "safe-abort-cleanup.txt"

    def create_environment(request):
        environment_requests.append(request)
        if request.scheduled_run == scheduled_runs[0]:
            request.register_environment_cleanup(
                _cleanup_command(
                    "first-run-environment",
                    "absent",
                    cleanup_order_path,
                    request.scheduled_run.run_id,
                )
            )
            raise OSError("synthetic first-run environment failure")
        return CredentialFreeTraceEnvironment()

    result = build_application(
        admission=admission,
        artifact_root=tmp_path / "abort-and-continue-artifacts",
        execution_environment_factory=create_environment,
        recorder_clock=_OrderedUtcClock(),
    ).execute()

    assert [request.scheduled_run for request in environment_requests] == list(scheduled_runs)
    assert cleanup_order_path.read_text(encoding="utf-8").splitlines() == [scheduled_runs[0].run_id]
    assert len(result.runs) == 2

    aborted, completed = result.runs
    assert aborted.raw_execution is None
    assert aborted.summary.disposition is BenchmarkRunDisposition.INFRASTRUCTURE_INVALID
    assert aborted.summary.raw_coding_task_results is None
    assert aborted.summary.raw_benchmark_run_outcome is None
    assert aborted.summary.effective_coding_task_results is None
    assert aborted.summary.effective_benchmark_run_outcome is None
    assert aborted.summary.run_abort is not None
    assert aborted.summary.run_abort.target_task_position == 1
    assert aborted.summary.run_abort.reached_task_position is None
    assert aborted.summary.position_markers.reached_positions == ()
    assert aborted.summary.position_markers.sealed_positions == ()
    assert aborted.summary.audit_verdict.status is MemoryAuditStatus.RECORD_INVALID
    assert aborted.summary.audit_verdict.actor is IncidentActor.INFRASTRUCTURE
    assert load_benchmark_run_summary(aborted.summary_path) == aborted.summary
    assert isinstance(aborted.recorder.envelopes[-1].payload, BenchmarkRunSummaryCommitment)

    assert completed.raw_execution is not None
    assert isinstance(
        completed.raw_execution.raw_benchmark_run_outcome,
        CompletedBenchmarkRun,
    )
    assert completed.summary.disposition is BenchmarkRunDisposition.SCORED
    assert result.score.groups[0].outcomes.scheduled_run_count == 2
    assert result.score.groups[0].outcomes.scored_run_count == 1


def test_execute_run_retains_direct_failure_semantics_with_typed_abort_evidence(
    tmp_path: Path,
) -> None:
    _, admission = _admit(tmp_path)
    scheduled_run = admission.planned_experiment.schedule.runs[0]

    with pytest.raises(FormalRunAborted, match="environment preparation failed") as raised:
        execute_run(
            admission=admission,
            run_id=scheduled_run.run_id,
            artifact_root=tmp_path / "typed-abort-artifacts",
            execution_environment_factory=lambda request: (_ for _ in ()).throw(
                OSError("synthetic environment failure")
            ),
            recorder_clock=_OrderedUtcClock(),
        )

    assert raised.value.run.scheduled_run == scheduled_run
    assert raised.value.run.raw_execution is None
    assert raised.value.continuation_safe is True


def test_formal_batch_stops_when_pre_position_cleanup_is_not_proven(
    tmp_path: Path,
) -> None:
    _, admission = _admit(tmp_path)
    scheduled_runs = admission.planned_experiment.schedule.runs
    attempted_run_ids: list[str] = []

    def fail_with_unproven_cleanup(request):
        attempted_run_ids.append(request.scheduled_run.run_id)
        request.register_environment_cleanup(
            _cleanup_command(
                "unproven-environment",
                "unproven",
                tmp_path / "unproven-cleanup.txt",
                "environment",
            )
        )
        raise OSError("synthetic cleanup uncertainty")

    artifact_root = tmp_path / "unsafe-abort-artifacts"
    with pytest.raises(FormalRunAborted) as raised:
        build_application(
            admission=admission,
            artifact_root=artifact_root,
            execution_environment_factory=fail_with_unproven_cleanup,
            recorder_clock=_OrderedUtcClock(),
        ).execute()

    assert raised.value.continuation_safe is False
    assert attempted_run_ids == [scheduled_runs[0].run_id]
    assert not (raised.value.run.run_root / "summary.json").exists()
    payloads = [envelope.payload for envelope in raised.value.run.recorder.envelopes]
    assert not any(isinstance(payload, MemoryAuditVerdict) for payload in payloads)
    assert not any(isinstance(payload, BenchmarkRunSummaryCommitment) for payload in payloads)


def test_formal_batch_stops_after_raw_seal_when_environment_isolation_is_unproven(
    tmp_path: Path,
) -> None:
    _, admission = _admit(tmp_path)
    scheduled_runs = admission.planned_experiment.schedule.runs
    attempted_run_ids: list[str] = []

    def create_environment(request):
        attempted_run_ids.append(request.scheduled_run.run_id)
        return GuardDivergenceThenCloseFailureEnvironment()

    artifact_root = tmp_path / "close-isolation-unproven"
    result = build_application(
        admission=admission,
        artifact_root=artifact_root,
        execution_environment_factory=create_environment,
        recorder_clock=_OrderedUtcClock(),
    ).execute()

    assert attempted_run_ids == [scheduled_runs[0].run_id]
    assert result.scheduler_stop is not None
    assert result.scheduler_stop.after_run_id == scheduled_runs[0].run_id
    assert result.scheduler_stop.contaminated_run_ids == (scheduled_runs[1].run_id,)
    isolated, contaminated = result.runs
    assert isolated.run.raw_execution is not None
    close_evidence = tuple(
        envelope.payload
        for envelope in isolated.run.recorder.envelopes
        if isinstance(envelope.payload, EnvironmentCloseEvidence)
    )
    assert len(close_evidence) == 1
    assert close_evidence[0].resource_disposition is (
        EnvironmentResourceDisposition.DESTRUCTION_UNPROVEN
    )
    assert close_evidence[0].evidence_integrity is False
    assert isinstance(isolated.run.raw_execution.raw_benchmark_run_outcome, FailedAt)
    assert isinstance(
        isolated.run.raw_execution.raw_benchmark_run_outcome.outcome,
        ProtocolFailed,
    )
    assert not any(
        isinstance(envelope.payload, RunAbort) for envelope in isolated.run.recorder.envelopes
    )
    infrastructure_incidents = tuple(
        envelope.payload
        for envelope in isolated.run.recorder.envelopes
        if isinstance(envelope.payload, BenchmarkRunIncident)
        and envelope.payload.kind is IncidentKind.INFRASTRUCTURE
    )
    assert len(infrastructure_incidents) == 1
    assert infrastructure_incidents[0].evidence_integrity is False
    assert isolated.summary.disposition is BenchmarkRunDisposition.SCORED
    assert contaminated.raw_execution is None
    assert contaminated.summary.disposition is (BenchmarkRunDisposition.EXPERIMENT_CONTAMINATED)
    assert contaminated.summary.position_markers.reached_positions == ()
    assert contaminated.summary.run_abort is not None
    assert contaminated.summary.run_abort.reached_task_position is None
    assert any(
        isinstance(envelope.payload, EmergencyEnvironmentCleanupEvidence)
        and not envelope.payload.batch_continuation_safe
        for envelope in isolated.run.recorder.envelopes
    )


def test_reached_excluded_abort_with_safe_cleanup_stops_before_audit_and_summary(
    tmp_path: Path,
) -> None:
    _, admission = _admit(tmp_path)
    scheduled_runs = admission.planned_experiment.schedule.runs
    attempted_run_ids: list[str] = []

    def create_environment(request):
        attempted_run_ids.append(request.scheduled_run.run_id)
        request.register_environment_cleanup(
            _cleanup_command(
                "formal-environment",
                "absent",
                tmp_path / "reached-abort-cleanup.txt",
                "formal-environment",
            )
        )
        return PartialAgentCloseEnvironment()

    artifact_root = tmp_path / "reached-abort-artifacts"
    with pytest.raises(FormalExperimentReachedAbort) as raised:
        build_application(
            admission=admission,
            artifact_root=artifact_root,
            execution_environment_factory=create_environment,
            recorder_clock=_OrderedUtcClock(),
        ).execute()

    assert attempted_run_ids == [scheduled_runs[0].run_id]
    assert raised.value.remaining_run_ids == tuple(
        run.run_id for run in scheduled_runs[1:]
    )
    reached_abort = raised.value.run
    assert reached_abort.raw_execution is None
    assert any(
        envelope.payload is BenchmarkRunDisposition.INFRASTRUCTURE_INVALID
        for envelope in reached_abort.recorder.envelopes
    )
    aborts = tuple(
        envelope.payload
        for envelope in reached_abort.recorder.envelopes
        if isinstance(envelope.payload, RunAbort)
    )
    assert len(aborts) == 1
    assert aborts[0].reached_task_position == 1
    assert not any(
        isinstance(envelope.payload, MemoryAuditVerdict)
        for envelope in reached_abort.recorder.envelopes
    )
    assert not (reached_abort.run_root / "summary.json").exists()
    assert not any(
        (artifact_root / "runs" / run.run_id).exists()
        for run in scheduled_runs[1:]
    )


def test_isolation_stop_contaminates_the_same_block_and_every_later_block(
    tmp_path: Path,
) -> None:
    _, admission = _admit(tmp_path, comparative=True)
    scheduled = admission.planned_experiment.schedule.runs
    attempted_run_ids: list[str] = []

    def create_environment(request):
        attempted_run_ids.append(request.scheduled_run.run_id)
        return GuardDivergenceThenCloseFailureEnvironment()

    result = build_application(
        admission=admission,
        artifact_root=tmp_path / "comparative-isolation-stop",
        execution_environment_factory=create_environment,
        recorder_clock=_OrderedUtcClock(),
    ).execute()

    assert scheduled[1].block_id == scheduled[0].block_id
    assert any(run.block_id != scheduled[0].block_id for run in scheduled[2:])
    assert attempted_run_ids == [scheduled[0].run_id]
    assert result.scheduler_stop is not None
    assert result.scheduler_stop.contaminated_run_ids == tuple(run.run_id for run in scheduled[1:])
    assert [run.run.scheduled_run.run_id for run in result.runs] == [
        run.run_id for run in scheduled
    ]
    assert result.runs[0].summary.disposition is BenchmarkRunDisposition.SCORED
    assert all(
        run.raw_execution is None
        and run.summary.disposition is BenchmarkRunDisposition.EXPERIMENT_CONTAMINATED
        and run.summary.position_markers.reached_positions == ()
        for run in result.runs[1:]
    )
    assert all(
        run.recorder.envelopes[-1].payload_type == BenchmarkRunSummaryCommitment.__name__
        and run.summary.record_source_seal.record_count == len(run.recorder.envelopes)
        for run in result.runs
    )
    scores = {group.identity.variant_id: group for group in result.score.groups}
    failing = scores[scheduled[0].variant_id]
    other = scores[scheduled[1].variant_id]
    assert (
        failing.outcomes.scored_run_count,
        failing.outcomes.disposition_counts.experiment_contaminated,
    ) == (1, 1)
    assert (
        other.outcomes.scored_run_count,
        other.outcomes.disposition_counts.experiment_contaminated,
    ) == (0, 2)


def test_failed_cleanup_command_still_attempts_remaining_lifo_and_stops_batch(
    tmp_path: Path,
) -> None:
    _, admission = _admit(tmp_path)
    scheduled_runs = admission.planned_experiment.schedule.runs
    attempted_run_ids: list[str] = []
    cleanup_order_path = tmp_path / "failed-cleanup-order.txt"

    def fail_after_registering_cleanup(request):
        attempted_run_ids.append(request.scheduled_run.run_id)
        request.register_environment_cleanup(
            _cleanup_command("gateway", "absent", cleanup_order_path, "gateway")
        )
        request.register_environment_cleanup(
            _cleanup_command("fatal", "fatal", cleanup_order_path, "fatal")
        )
        request.register_environment_cleanup(
            _cleanup_command(
                "credential-store",
                "absent",
                cleanup_order_path,
                "credential-store",
            )
        )
        raise OSError("synthetic environment failure")

    with pytest.raises(FormalRunAborted) as raised:
        build_application(
            admission=admission,
            artifact_root=tmp_path / "failed-cleanup-command",
            execution_environment_factory=fail_after_registering_cleanup,
            recorder_clock=_OrderedUtcClock(),
        ).execute()

    assert cleanup_order_path.read_text(encoding="utf-8").splitlines() == [
        "credential-store",
        "fatal",
        "gateway",
    ]
    assert raised.value.continuation_safe is False
    assert attempted_run_ids == [scheduled_runs[0].run_id]


def test_formal_composition_rejects_a_registered_runtime_gateway_identity(
    tmp_path: Path,
) -> None:
    _, admission = _admit(tmp_path)
    run = admission.planned_experiment.schedule.runs[0]
    credential = "synthetic-formal-provider-credential"
    gateway_identity = f"{run.run_id}:task-1:attempt-1:grant"
    captured_request_repr = ""

    def create_environment(request):
        nonlocal captured_request_repr
        request.register_run_record_secret_values((credential, gateway_identity))
        captured_request_repr = repr(request)
        return CredentialFreeTraceEnvironment()

    artifact_root = tmp_path / "secret-filtered-artifacts"
    with pytest.raises(RunRecordSecretFilteringError) as error:
        build_application(
            admission=admission,
            artifact_root=artifact_root,
            execution_environment_factory=create_environment,
            recorder_clock=_OrderedUtcClock(),
        ).execute()

    persisted = artifact_root / "runs" / run.run_id / "records" / "records.jsonl"
    assert credential not in captured_request_repr
    assert gateway_identity not in captured_request_repr
    assert credential not in str(error.value)
    assert gateway_identity not in str(error.value)
    assert error.value.__cause__ is None
    assert error.value.__context__ is None
    assert credential not in persisted.read_text(encoding="utf-8")
    assert gateway_identity not in persisted.read_text(encoding="utf-8")


def test_environment_factory_failure_cleans_registered_resources_and_seals_unreached_abort(
    tmp_path: Path,
) -> None:
    _, admission = _admit(tmp_path)
    scheduled_run = admission.planned_experiment.schedule.runs[0]
    cleanup_order_path = tmp_path / "factory-failure-cleanup-order.txt"

    def fail_after_acquiring_resources(request):
        request.register_environment_cleanup(
            _cleanup_command("gateway", "absent", cleanup_order_path, "gateway")
        )
        request.register_environment_cleanup(
            _cleanup_command(
                "credential-store",
                "absent",
                cleanup_order_path,
                "credential-store",
            )
        )
        raise OSError("synthetic environment factory failure")

    artifact_root = tmp_path / "factory-failure-artifacts"
    with pytest.raises(FormalRunExecutionError, match="environment preparation failed"):
        execute_run(
            admission=admission,
            run_id=scheduled_run.run_id,
            artifact_root=artifact_root,
            execution_environment_factory=fail_after_acquiring_resources,
            recorder_clock=_OrderedUtcClock(),
        )

    records = _persisted_run_records(artifact_root, scheduled_run.run_id)
    assert cleanup_order_path.read_text(encoding="utf-8").splitlines() == [
        "credential-store",
        "gateway",
    ]
    assert [record["payload_type"] for record in records] == [
        EmergencyEnvironmentCleanupEvidence.__name__,
        BenchmarkRunIncident.__name__,
        RunAbort.__name__,
        BenchmarkRunDisposition.__name__,
    ]
    assert [record["sequence_number"] for record in records] == [1, 2, 3, 4]
    assert all(record["task_position"] is None for record in records)
    assert records[0]["payload"]["registered_cleanup_ids"] == [
        "gateway",
        "credential-store",
    ]
    assert [attempt["cleanup_id"] for attempt in records[0]["payload"]["attempts"]] == [
        "credential-store",
        "gateway",
    ]
    assert records[0]["payload"]["resource_cleanup_safe"] is True
    assert records[0]["payload"]["batch_continuation_safe"] is True
    assert records[2]["payload"] == {
        "evidence_integrity": False,
        "partial_state": "not_started",
        "phase": "workspace_prepare",
        "reached_task_position": None,
        "target_task_position": 1,
    }
    assert records[3]["payload"] == BenchmarkRunDisposition.INFRASTRUCTURE_INVALID.value
    assert not any(
        record["payload_type"] in {PositionReached.__name__, PositionSealed.__name__}
        for record in records
    )


@pytest.mark.parametrize(
    "invalid_operation",
    ("unproven", "invalid", "duplicate", "bool-schema", "stderr"),
)
def test_environment_cleanup_requires_exact_absence_proof_and_continues_lifo_commands(
    tmp_path: Path,
    invalid_operation: str,
) -> None:
    _, admission = _admit(tmp_path)
    scheduled_run = admission.planned_experiment.schedule.runs[0]
    cleanup_order_path = tmp_path / f"invalid-{invalid_operation}-cleanup-order.txt"

    def fail_after_acquiring_resources(request):
        request.register_environment_cleanup(
            _cleanup_command("gateway", "absent", cleanup_order_path, "gateway")
        )
        request.register_environment_cleanup(
            _cleanup_command(
                "invalid-result",
                invalid_operation,
                cleanup_order_path,
                "invalid-result",
            )
        )
        request.register_environment_cleanup(
            _cleanup_command(
                "credential-store",
                "absent",
                cleanup_order_path,
                "credential-store",
            )
        )
        raise OSError("synthetic environment factory failure")

    artifact_root = tmp_path / f"invalid-cleanup-{invalid_operation}"
    with pytest.raises(FormalRunExecutionError, match="environment preparation failed"):
        execute_run(
            admission=admission,
            run_id=scheduled_run.run_id,
            artifact_root=artifact_root,
            execution_environment_factory=fail_after_acquiring_resources,
            recorder_clock=_OrderedUtcClock(),
        )

    records = _persisted_run_records(artifact_root, scheduled_run.run_id)
    assert cleanup_order_path.read_text(encoding="utf-8").splitlines() == [
        "credential-store",
        "invalid-result",
        "gateway",
    ]
    incident = next(
        record for record in records if record["payload_type"] == BenchmarkRunIncident.__name__
    )
    assert "registered resource cleanup was not proven" in incident["payload"]["reason"]


@pytest.mark.parametrize("per_run_failure", ("factory_error", "changed_identity"))
def test_per_run_mechanism_construction_failure_seals_unreached_abort_after_admission(
    tmp_path: Path,
    per_run_failure: str,
) -> None:
    admission_call_count = 2
    create_calls = 0

    def stateful_mechanism_factory():
        nonlocal create_calls
        create_calls += 1
        if create_calls > admission_call_count:
            if per_run_failure == "factory_error":
                raise RuntimeError("synthetic per-run mechanism factory failure")
            mechanism = NoneMemoryMechanism()
            mechanism.mechanism_id = "changed-after-admission"
            return mechanism
        return NoneMemoryMechanism()

    _, admission = _admit(tmp_path, mechanism_create=stateful_mechanism_factory)
    scheduled_run = admission.planned_experiment.schedule.runs[0]
    artifact_root = tmp_path / "mechanism-factory-failure-artifacts"

    with pytest.raises(FormalRunExecutionError, match="mechanism construction failed"):
        execute_run(
            admission=admission,
            run_id=scheduled_run.run_id,
            artifact_root=artifact_root,
            execution_environment_factory=lambda request: pytest.fail(
                f"environment factory must not run: {request!r}"
            ),
            recorder_clock=_OrderedUtcClock(),
        )

    records = _persisted_run_records(artifact_root, scheduled_run.run_id)
    assert create_calls == admission_call_count + 1
    assert [record["payload_type"] for record in records] == [
        EmergencyEnvironmentCleanupEvidence.__name__,
        BenchmarkRunIncident.__name__,
        RunAbort.__name__,
        BenchmarkRunDisposition.__name__,
    ]
    assert records[2]["payload"]["target_task_position"] == 1
    assert records[2]["payload"]["reached_task_position"] is None
    assert not any(
        record["payload_type"] in {PositionReached.__name__, PositionSealed.__name__}
        for record in records
    )


def test_existing_run_artifact_root_is_rejected_without_run_records(tmp_path: Path) -> None:
    _, admission = _admit(tmp_path)
    scheduled_run = admission.planned_experiment.schedule.runs[0]
    artifact_root = tmp_path / "existing-artifacts"
    run_root = artifact_root / "runs" / scheduled_run.run_id
    run_root.mkdir(parents=True)
    sentinel = run_root / "owned-by-prior-run"
    sentinel.write_text("preserve\n", encoding="utf-8")

    with pytest.raises(FormalRunExecutionError, match="run artifact root already exists"):
        execute_run(
            admission=admission,
            run_id=scheduled_run.run_id,
            artifact_root=artifact_root,
            execution_environment_factory=lambda request: pytest.fail(
                f"environment factory must not run: {request!r}"
            ),
            recorder_clock=_OrderedUtcClock(),
        )

    assert sentinel.read_text(encoding="utf-8") == "preserve\n"
    assert not (run_root / "records").exists()


@pytest.mark.parametrize("failing_dependency", ("RunMemoryStateStore", "WorkspaceManager"))
def test_pre_position_run_setup_failure_cleans_environment_and_seals_unreached_abort(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failing_dependency: str,
) -> None:
    _, admission = _admit(tmp_path)
    scheduled_run = admission.planned_experiment.schedule.runs[0]
    cleanup_order_path = tmp_path / f"{failing_dependency}-cleanup.txt"

    def fail_before_position_reached(*args, **kwargs):
        del args, kwargs
        raise OSError(f"synthetic {failing_dependency} failure")

    monkeypatch.setattr(
        f"agent_memory_lab.experiment_orchestrator.execute_diagnostic_run.{failing_dependency}",
        fail_before_position_reached,
    )

    def create_environment(request):
        request.register_environment_cleanup(
            _cleanup_command("environment", "absent", cleanup_order_path, "environment")
        )
        return CredentialFreeTraceEnvironment()

    artifact_root = tmp_path / f"{failing_dependency}-failure-artifacts"
    with pytest.raises(FormalRunExecutionError, match="run preparation failed"):
        execute_run(
            admission=admission,
            run_id=scheduled_run.run_id,
            artifact_root=artifact_root,
            execution_environment_factory=create_environment,
            recorder_clock=_OrderedUtcClock(),
        )

    records = _persisted_run_records(artifact_root, scheduled_run.run_id)
    payload_types = [record["payload_type"] for record in records]
    assert cleanup_order_path.read_text(encoding="utf-8").splitlines() == ["environment"]
    assert payload_types == [
        PolicyResolutionRecord.__name__,
        EmergencyEnvironmentCleanupEvidence.__name__,
        BenchmarkRunIncident.__name__,
        RunAbort.__name__,
        BenchmarkRunDisposition.__name__,
    ]
    assert PositionReached.__name__ not in payload_types
    assert PositionSealed.__name__ not in payload_types
    assert records[-2]["payload"]["reached_task_position"] is None
    assert records[-2]["payload"]["target_task_position"] == 1
    assert records[-1]["payload"] == BenchmarkRunDisposition.INFRASTRUCTURE_INVALID.value
