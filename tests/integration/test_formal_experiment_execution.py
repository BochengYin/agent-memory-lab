from __future__ import annotations

import hashlib
import io
import json
import multiprocessing
import os
import stat
import subprocess
import sys
import time
from dataclasses import dataclass, replace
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
from agent_memory_lab.cli.main import main as memorylab_main
from agent_memory_lab.execution.container_image_admission import (
    ContainerImageAdmissionRequest,
    TrustedContainerImageAdmission,
    _inspect_and_admit_container_image,
)
from agent_memory_lab.execution.environment_cleanup import EnvironmentCleanupCommand
from agent_memory_lab.experiment_orchestrator import (
    execute_experiment as experiment_execution,
    formal_lane_process,
    formal_parallel,
)
from agent_memory_lab.experiment_orchestrator.execute_experiment import (
    FormalExperimentPauseBlockedExecutionResult,
    FormalExperimentPausedExecutionResult,
    FormalExperimentReachedAbort,
    resume_experiment,
)
from agent_memory_lab.experiment_orchestrator.execute_run import (
    FormalRunAborted,
    FormalRunExecutionError,
    FormalRunReachedAbort,
    execute_run,
)
from agent_memory_lab.experiment_orchestrator.experiment_status import (
    build_resume_authorization_request,
    encode_experiment_execution_status,
    encode_resume_authorization_request,
)
from agent_memory_lab.experiment_orchestrator.formal_admission import (
    FormalAgentRuntime,
    FormalExperimentAdmissionError,
    FormalExperimentAdmissionRequest,
    FormalMemoryMechanismFactory,
    admit_formal_experiment,
)
from agent_memory_lab.experiment_orchestrator.manifest import decode_experiment_manifest
from agent_memory_lab.experiment_orchestrator.plan_experiment import plan_experiment
from agent_memory_lab.implementations.agents.reference_solution import ReferenceSolutionAgent
from agent_memory_lab.implementations.evaluators.pytest_evaluator import PytestEvaluator
from agent_memory_lab.implementations.memory_mechanisms.none import NoneMemoryMechanism
from agent_memory_lab.models.audit import MemoryAuditStatus, MemoryAuditVerdict
from agent_memory_lab.models.benchmark import GuardVisibility
from agent_memory_lab.models.evaluation import EvaluationPhase
from agent_memory_lab.models.experiment_execution import (
    InterruptedRecordsState,
    PauseBlockReason,
)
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
    BenchmarkRunPauseEvidence,
    BenchmarkRunSummaryCommitment,
    EmergencyEnvironmentCleanupEvidence,
    EnvironmentCloseEvidence,
    EnvironmentResourceDisposition,
    PolicyResolutionRecord,
    PositionReached,
    PositionSealed,
)
from agent_memory_lab.run_records.recorder import RunRecordSecretFilteringError
from agent_memory_lab.run_records.resume import seal_raw_run_record_prefix
from agent_memory_lab.run_records.summary import load_benchmark_run_summary
from tests.integration.test_diagnostic_run_incident import (
    PartialAgentCloseEnvironment,
)
from tests.integration.test_diagnostic_run_multi_attempt import (
    GuardDivergenceThenCloseFailureEnvironment,
    SequencedEvaluationEnvironment,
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


def _write_inputs(
    tmp_path: Path,
    *,
    comparative: bool = False,
    coding_agent_ids: tuple[str, ...] = ("reference-solution",),
    coding_task_count: int = 1,
):
    scenario_root = tmp_path / "scenarios/credential-free-trace"
    repository = scenario_root / "public/repository"
    tasks = scenario_root / "public/coding_tasks"
    visible_guards = scenario_root / "public/visible_guards"
    hidden_guards = scenario_root / "private/hidden_tests"
    reference_solution = scenario_root / "private/reference_solutions/set-answer"
    second_reference_solution = scenario_root / "private/reference_solutions/set-answer-again"
    for directory in (
        repository,
        tasks,
        visible_guards,
        hidden_guards,
        reference_solution,
        *((second_reference_solution,) if coding_task_count == 2 else ()),
    ):
        directory.mkdir(parents=True)
    (repository / "product.py").write_text("answer = 0\n", encoding="utf-8")
    (tasks / "task.md").write_text("Set answer to 42.\n", encoding="utf-8")
    (reference_solution / "product.py").write_text("answer = 42\n", encoding="utf-8")
    if coding_task_count == 2:
        (tasks / "task-again.md").write_text("Keep answer set to 42.\n", encoding="utf-8")
        (second_reference_solution / "product.py").write_text(
            "answer = 42\n", encoding="utf-8"
        )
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
            },
            *(
                [
                    {
                        "coding_task_id": "set-answer-again",
                        "position": 2,
                        "specification_path": "public/coding_tasks/task-again.md",
                        "reference_solution_path": (
                            "private/reference_solutions/set-answer-again"
                        ),
                    }
                ]
                if coding_task_count == 2
                else []
            ),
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
        "coding_agent_ids": list(coding_agent_ids),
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


def _admit(
    tmp_path: Path,
    *,
    mechanism_create=None,
    comparative: bool = False,
    dual_lanes: bool = False,
    coding_task_count: int = 1,
):
    agent_identities = (
        (
            ("claude-code", "anthropic"),
            ("codex", "openai"),
        )
        if dual_lanes
        else (("reference-solution", "reference-solution"),)
    )
    planned = _write_inputs(
        tmp_path,
        comparative=comparative,
        coding_agent_ids=tuple(agent_id for agent_id, _ in agent_identities),
        coding_task_count=coding_task_count,
    )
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
            agents=tuple(
                FormalAgentRuntime(
                    coding_agent_id=agent_id,
                    provider_id=provider_id,
                    model_id="deterministic-local",
                    model_request_parameters=(),
                    agent=ReferenceSolutionAgent(
                        scenario.bundle_root / "private/reference_solutions"
                    ),
                    image=agent_image,
                )
                for agent_id, provider_id in agent_identities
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


def test_formal_execution_overlaps_one_run_in_each_manifest_provider_lane(
    tmp_path: Path,
) -> None:
    _, admission = _admit(tmp_path, dual_lanes=True)
    rendezvous = tmp_path / "provider-lane-rendezvous"
    rendezvous.mkdir()

    def create_environment(request):
        scheduled = request.scheduled_run
        marker = rendezvous / (f"{scheduled.coding_agent_id}-repetition-{scheduled.repetition}")
        marker.write_text(scheduled.run_id, encoding="utf-8")
        deadline = time.monotonic() + 5
        while len(tuple(rendezvous.glob(f"*-repetition-{scheduled.repetition}"))) < 2:
            if time.monotonic() >= deadline:
                raise RuntimeError("manifest provider lanes did not overlap")
            time.sleep(0.01)
        return CredentialFreeTraceEnvironment()

    result = build_application(
        admission=admission,
        artifact_root=tmp_path / "dual-lane-artifacts",
        execution_environment_factory=create_environment,
    ).execute()

    assert not isinstance(result, FormalExperimentPausedExecutionResult)
    protocol = result.manifest.execution_lane_protocol
    assert protocol is not None
    assert protocol.max_concurrent_benchmark_runs == 2
    assert protocol.max_concurrent_per_lane == 1
    assert protocol.strict_serial_per_provider is True
    assert tuple(lane.provider_id for lane in protocol.lanes) == (
        "anthropic",
        "openai",
    )
    assert len(result.runs) == 4
    assert result.status_path.name == "completed.json"


def test_fast_failed_at_can_leave_the_peer_lane_entirely_not_started(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, admission = _admit(tmp_path, dual_lanes=True)
    scheduled = admission.planned_experiment.schedule.runs
    claude_runs = tuple(run for run in scheduled if run.coding_agent_id == "claude-code")
    codex_runs = tuple(run for run in scheduled if run.coding_agent_id == "codex")
    factory_markers = tmp_path / "untouched-peer-lane-factories"
    factory_markers.mkdir()

    def create_environment(request):
        scheduled_run = request.scheduled_run
        (factory_markers / scheduled_run.run_id).write_text(
            scheduled_run.coding_agent_id,
            encoding="utf-8",
        )
        return SequencedEvaluationEnvironment()

    pool_type = formal_lane_process.ForkedFormalLaneProcessPool
    original_start = pool_type.start
    peer_start_blocked = False

    def start_after_first_lane_publishes_pause(self, *, lane_id: str, run_id: str):
        nonlocal peer_start_blocked
        if lane_id == "lane:openai:codex":
            deadline = time.monotonic() + 5
            while not self.pause_requested:
                if time.monotonic() >= deadline:
                    raise AssertionError("first lane did not publish its FailedAt pause gate")
                time.sleep(0.01)
            peer_start_blocked = True
        return original_start(self, lane_id=lane_id, run_id=run_id)

    monkeypatch.setattr(pool_type, "start", start_after_first_lane_publishes_pause)
    artifact_root = tmp_path / "untouched-peer-lane-artifacts"
    result = build_application(
        admission=admission,
        artifact_root=artifact_root,
        execution_environment_factory=create_environment,
    ).execute()

    assert peer_start_blocked is True
    assert isinstance(result, FormalExperimentPausedExecutionResult)
    assert result.status.completed_run_ids == (claude_runs[0].run_id,)
    assert result.status.closing_runs == ()
    assert result.status.paused_runs == ()
    assert tuple(
        (suffix.lane_id, suffix.run_ids) for suffix in result.status.not_started_by_lane
    ) == (
        ("lane:anthropic:claude-code", (claude_runs[1].run_id,)),
        (
            "lane:openai:codex",
            (codex_runs[0].run_id, codex_runs[1].run_id),
        ),
    )
    assert {path.name for path in factory_markers.iterdir()} == {
        claude_runs[0].run_id,
    }
    assert result.resume_authorization_request.remaining_by_lane[1].not_started_run_ids == (
        codex_runs[0].run_id,
        codex_runs[1].run_id,
    )
    assert result.resume_authorization_request_path.is_file()
    assert not hasattr(result, "score")


def test_failed_at_pauses_peer_lane_neutrally_and_leaves_both_suffixes_not_started(
    tmp_path: Path,
) -> None:
    _, admission = _admit(tmp_path, dual_lanes=True)
    factory_markers = tmp_path / "cross-lane-pause-factories"
    factory_markers.mkdir()

    def create_environment(request):
        scheduled = request.scheduled_run
        (factory_markers / scheduled.run_id).write_text(
            scheduled.coding_agent_id,
            encoding="utf-8",
        )
        if scheduled.coding_agent_id == "claude-code":
            return SequencedEvaluationEnvironment()
        time.sleep(0.5)
        return CredentialFreeTraceEnvironment()

    artifact_root = tmp_path / "cross-lane-pause-artifacts"
    result = build_application(
        admission=admission,
        artifact_root=artifact_root,
        execution_environment_factory=create_environment,
    ).execute()

    assert isinstance(result, FormalExperimentPausedExecutionResult)
    schedule = admission.planned_experiment.schedule.runs
    claude_runs = tuple(run for run in schedule if run.coding_agent_id == "claude-code")
    codex_runs = tuple(run for run in schedule if run.coding_agent_id == "codex")
    assert result.status.trigger_run_id == claude_runs[0].run_id
    assert result.status.completed_run_ids == (claude_runs[0].run_id,)
    assert {path.name for path in factory_markers.iterdir()} == {
        claude_runs[0].run_id,
        codex_runs[0].run_id,
    }
    assert len(result.status.closing_runs) == 1
    assert result.status.closing_runs[0].run_id == codex_runs[0].run_id
    assert len(result.status.paused_runs) == 1
    paused = result.status.paused_runs[0]
    assert paused.run_id == codex_runs[0].run_id
    assert tuple(
        (suffix.lane_id, suffix.run_ids) for suffix in result.status.not_started_by_lane
    ) == (
        (
            "lane:anthropic:claude-code",
            (claude_runs[1].run_id,),
        ),
        (
            "lane:openai:codex",
            (codex_runs[1].run_id,),
        ),
    )
    verified = seal_raw_run_record_prefix(artifact_root / Path(paused.records_relative_path))
    pause_evidence = next(
        envelope.payload
        for envelope in verified.envelopes
        if isinstance(envelope.payload, BenchmarkRunPauseEvidence)
    )
    assert pause_evidence.isolation_proven is True
    assert pause_evidence.environment_closed is True
    assert pause_evidence.credential_state_destroyed is True
    assert not any(
        isinstance(envelope.payload, (RunAbort, BenchmarkRunDisposition))
        for envelope in verified.envelopes
    )
    assert not (artifact_root / "formal-score.json").exists()
    assert not (artifact_root / "experiment-score.json").exists()


@pytest.mark.parametrize(
    ("archive_namespace", "isolation_proven"),
    (("paused-runs", True), ("blocked-runs", False)),
)
def test_peer_pause_archive_rejects_a_symlinked_namespace_without_external_move(
    tmp_path: Path,
    archive_namespace: str,
    isolation_proven: bool,
) -> None:
    _, admission = _admit(tmp_path, dual_lanes=True)
    artifact_root = tmp_path / f"symlinked-{archive_namespace}-artifacts"
    external_archive = tmp_path / f"external-{archive_namespace}"
    external_archive.mkdir()

    def create_environment(request):
        if request.scheduled_run.coding_agent_id == "claude-code":
            return SequencedEvaluationEnvironment()
        (artifact_root / archive_namespace).symlink_to(
            external_archive,
            target_is_directory=True,
        )
        if not isolation_proven:
            request.register_environment_cleanup(
                _cleanup_command(
                    "symlinked-archive-peer",
                    "unproven",
                    tmp_path / "symlinked-archive-cleanup.txt",
                    archive_namespace,
                )
            )
        time.sleep(0.5)
        return CredentialFreeTraceEnvironment()

    with pytest.raises(ValueError, match="run archive ancestor"):
        build_application(
            admission=admission,
            artifact_root=artifact_root,
            execution_environment_factory=create_environment,
        ).execute()

    assert tuple(external_archive.iterdir()) == ()
    codex_run = next(
        run
        for run in admission.planned_experiment.schedule.runs
        if run.coding_agent_id == "codex"
    )
    assert (artifact_root / "runs" / codex_run.run_id).is_dir()


def test_live_worker_recovery_rejects_a_symlinked_records_ancestor(
    tmp_path: Path,
) -> None:
    _, admission = _admit(tmp_path)
    scheduled = admission.planned_experiment.schedule.runs[0]
    external_root = tmp_path / "external-live-run"
    execute_run(
        admission=admission,
        run_id=scheduled.run_id,
        artifact_root=external_root,
        execution_environment_factory=lambda request: CredentialFreeTraceEnvironment(),
    )
    artifact_root = tmp_path / "symlinked-live-recovery"
    run_root = artifact_root / "runs" / scheduled.run_id
    run_root.mkdir(parents=True)
    (run_root / "records").symlink_to(
        external_root / "runs" / scheduled.run_id / "records",
        target_is_directory=True,
    )

    with pytest.raises(ValueError, match="records ancestor"):
        formal_parallel.recover_raw_formal_run(
            admission=admission,
            artifact_root=artifact_root,
            run_id=scheduled.run_id,
            uncommitted_records_max_byte_count=(
                formal_parallel.FORMAL_PAUSE_INTERRUPTED_RECORDS_MAX_BYTES
            ),
        )


def test_pause_checkpoint_does_not_publish_status_when_request_publish_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, admission = _admit(tmp_path)
    artifact_root = tmp_path / "pause-checkpoint-request-failure"

    def reject_request_publish(request, destination) -> None:
        del request, destination
        raise OSError("synthetic request publish failure")

    monkeypatch.setattr(
        experiment_execution,
        "write_resume_authorization_request",
        reject_request_publish,
    )

    with pytest.raises(OSError, match="synthetic request publish failure"):
        build_application(
            admission=admission,
            artifact_root=artifact_root,
            execution_environment_factory=lambda request: SequencedEvaluationEnvironment(),
        ).execute()

    status_root = artifact_root / "formal-benchmark-execution" / "status"
    assert not status_root.exists() or tuple(status_root.iterdir()) == ()


def test_pause_checkpoint_rejects_a_symlinked_control_root_without_external_write(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, admission = _admit(tmp_path)
    artifact_root = tmp_path / "pause-checkpoint-symlink"
    external_root = tmp_path / "external-control-root"
    external_root.mkdir()
    original_next_pause_epoch = experiment_execution._next_pause_epoch

    def replace_control_root(root: Path) -> int:
        epoch = original_next_pause_epoch(root)
        control_root = root / "formal-benchmark-execution"
        assert not os.path.lexists(control_root)
        control_root.symlink_to(external_root, target_is_directory=True)
        return epoch

    monkeypatch.setattr(
        experiment_execution,
        "_next_pause_epoch",
        replace_control_root,
    )

    with pytest.raises(ValueError, match="ancestor"):
        build_application(
            admission=admission,
            artifact_root=artifact_root,
            execution_environment_factory=lambda request: SequencedEvaluationEnvironment(),
        ).execute()

    assert tuple(external_root.iterdir()) == ()


def test_control_directory_retry_fsyncs_preexisting_ancestor_links(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    artifact_root = tmp_path / "control-directory-retry"
    status_root = artifact_root / "formal-benchmark-execution" / "status"
    status_root.mkdir(parents=True)
    fsynced_directory_inodes: list[int] = []
    original_fsync = experiment_execution.os.fsync

    def observe_fsync(descriptor: int) -> None:
        metadata = os.fstat(descriptor)
        if stat.S_ISDIR(metadata.st_mode):
            fsynced_directory_inodes.append(metadata.st_ino)
        original_fsync(descriptor)

    monkeypatch.setattr(experiment_execution.os, "fsync", observe_fsync)

    result = experiment_execution._ensure_formal_control_directory(
        artifact_root,
        "status",
    )

    assert result == status_root
    assert artifact_root.stat().st_ino in fsynced_directory_inodes
    assert (artifact_root / "formal-benchmark-execution").stat().st_ino in (
        fsynced_directory_inodes
    )


def test_pause_epoch_allocation_skips_orphan_request_namespace_entry(
    tmp_path: Path,
) -> None:
    artifact_root = tmp_path / "pause-epoch-allocation"
    request_root = (
        artifact_root
        / "formal-benchmark-execution"
        / "resume-authorization-request"
    )
    request_root.mkdir(parents=True)
    (request_root / "epoch-1.json").write_bytes(b"orphan")

    assert experiment_execution._next_pause_epoch(artifact_root) == 2


def test_unproven_peer_pause_is_sealed_scoreless_and_non_resumable(
    tmp_path: Path,
) -> None:
    _, admission = _admit(tmp_path, dual_lanes=True)
    factory_markers = tmp_path / "blocked-peer-factories"
    factory_markers.mkdir()
    cleanup_order = tmp_path / "blocked-peer-cleanup.txt"

    def create_environment(request):
        scheduled = request.scheduled_run
        (factory_markers / scheduled.run_id).write_text(
            scheduled.coding_agent_id,
            encoding="utf-8",
        )
        if scheduled.coding_agent_id == "claude-code":
            return SequencedEvaluationEnvironment()
        request.register_environment_cleanup(
            _cleanup_command(
                "peer-unproven",
                "unproven",
                cleanup_order,
                "peer-unproven",
            )
        )
        time.sleep(0.5)
        return CredentialFreeTraceEnvironment()

    artifact_root = tmp_path / "blocked-peer-artifacts"
    result = build_application(
        admission=admission,
        artifact_root=artifact_root,
        execution_environment_factory=create_environment,
    ).execute()

    assert isinstance(result, FormalExperimentPauseBlockedExecutionResult)
    schedule = admission.planned_experiment.schedule.runs
    claude_runs = tuple(run for run in schedule if run.coding_agent_id == "claude-code")
    codex_runs = tuple(run for run in schedule if run.coding_agent_id == "codex")
    assert result.status.trigger_run_id == claude_runs[0].run_id
    assert result.status.completed_run_ids == (claude_runs[0].run_id,)
    assert result.status.non_resumable_completed_run_ids == ()
    assert result.status.paused_runs == ()
    assert len(result.status.blocked_runs) == 1
    blocked = result.status.blocked_runs[0]
    assert blocked.run_id == codex_runs[0].run_id
    assert blocked.reason is PauseBlockReason.PEER_PAUSE_ISOLATION_UNPROVEN
    assert blocked.isolation_proven is False
    assert blocked.resumable is False
    assert result.status.resume_permitted is False
    assert {path.name for path in factory_markers.iterdir()} == {
        claude_runs[0].run_id,
        codex_runs[0].run_id,
    }
    assert tuple(
        run_id for suffix in result.status.not_started_by_lane for run_id in suffix.run_ids
    ) == (claude_runs[1].run_id, codex_runs[1].run_id)
    verified = seal_raw_run_record_prefix(artifact_root / Path(blocked.records_relative_path))
    assert any(
        isinstance(envelope.payload, BenchmarkRunPauseEvidence) for envelope in verified.envelopes
    )
    assert any(
        isinstance(envelope.payload, EmergencyEnvironmentCleanupEvidence)
        and envelope.payload.resource_cleanup_safe is False
        for envelope in verified.envelopes
    )
    assert not any(
        isinstance(envelope.payload, (RunAbort, BenchmarkRunDisposition))
        for envelope in verified.envelopes
    )
    assert not hasattr(result, "score")
    assert not hasattr(result, "resume_authorization_request")
    assert not (
        artifact_root / "formal-benchmark-execution" / "resume-authorization-request"
    ).exists()
    assert not (artifact_root / "formal-score.json").exists()
    assert not (artifact_root / "experiment-score.json").exists()


def test_child_pause_wakeup_starts_drain_deadline_before_timing_out_live_workers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, admission = _admit(tmp_path, dual_lanes=True)
    context = multiprocessing.get_context("fork")
    parent_entered_wait = context.Event()
    requested_wait_timeouts: list[float | None] = []
    wait_elapsed: list[float] = []
    workers_alive_at_wakeup: list[tuple[bool, ...]] = []

    def create_environment(request):
        assert parent_entered_wait.wait(5)
        if request.scheduled_run.coding_agent_id == "claude-code":
            return SequencedEvaluationEnvironment()
        return CredentialFreeTraceEnvironment()

    original_child_call = formal_parallel._FormalRunChildWorker.__call__

    def linger_after_durable_terminal(self, run_id, pause_signal):
        original_child_call(self, run_id, pause_signal)
        time.sleep(30)

    monkeypatch.setattr(
        formal_parallel._FormalRunChildWorker,
        "__call__",
        linger_after_durable_terminal,
    )
    pool_type = formal_lane_process.ForkedFormalLaneProcessPool
    original_wait = pool_type.wait_until_ready

    def observe_scheduler_wait(self, handles, *, timeout_seconds=None):
        requested_wait_timeouts.append(timeout_seconds)
        first_wait = len(requested_wait_timeouts) == 1
        if first_wait:
            parent_entered_wait.set()
        started_at = time.monotonic()
        ready = original_wait(
            self,
            handles,
            timeout_seconds=3 if first_wait else timeout_seconds,
        )
        wait_elapsed.append(time.monotonic() - started_at)
        if first_wait:
            workers_alive_at_wakeup.append(
                tuple(handle.process.is_alive() for handle in handles)
            )
        return ready

    monkeypatch.setattr(pool_type, "wait_until_ready", observe_scheduler_wait)
    monkeypatch.setattr(formal_parallel, "_pause_drain_timeout_seconds", lambda admission: 1)

    result = build_application(
        admission=admission,
        artifact_root=tmp_path / "pause-wakeup-drain-deadline",
        execution_environment_factory=create_environment,
    ).execute()

    assert isinstance(result, FormalExperimentPausedExecutionResult)
    assert requested_wait_timeouts[0] is None
    assert wait_elapsed[0] < 2
    assert workers_alive_at_wakeup == [(True, True)]
    assert len(requested_wait_timeouts) >= 2
    assert requested_wait_timeouts[1] is not None
    assert requested_wait_timeouts[1] > 0
    assert wait_elapsed[1] >= 0.5


def test_pause_drain_timeout_force_reaps_peer_and_seals_blocked_partial_status(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, admission = _admit(tmp_path, dual_lanes=True)
    peer_started = tmp_path / "pause-timeout-peer-started"
    peer_pid = tmp_path / "pause-timeout-peer-pid"

    def create_environment(request):
        scheduled = request.scheduled_run
        if scheduled.coding_agent_id == "codex":
            peer_pid.write_text(str(os.getpid()), encoding="utf-8")
            peer_started.write_text(scheduled.run_id, encoding="utf-8")
            time.sleep(30)
            raise AssertionError("force-stopped peer unexpectedly resumed")
        deadline = time.monotonic() + 5
        while not peer_started.is_file():
            if time.monotonic() >= deadline:
                raise AssertionError("peer lane did not reach its blocking factory")
            time.sleep(0.01)
        return SequencedEvaluationEnvironment()

    monkeypatch.setattr(formal_parallel, "_pause_drain_timeout_seconds", lambda admission: 1)
    artifact_root = tmp_path / "pause-drain-timeout-artifacts"
    result = build_application(
        admission=admission,
        artifact_root=artifact_root,
        execution_environment_factory=create_environment,
    ).execute()

    assert isinstance(result, FormalExperimentPauseBlockedExecutionResult)
    schedule = admission.planned_experiment.schedule.runs
    claude_runs = tuple(run for run in schedule if run.coding_agent_id == "claude-code")
    codex_runs = tuple(run for run in schedule if run.coding_agent_id == "codex")
    assert result.status.trigger_run_id == claude_runs[0].run_id
    assert result.status.completed_run_ids == (claude_runs[0].run_id,)
    assert result.status.paused_runs == ()
    assert result.status.blocked_runs == ()
    assert len(result.status.timed_out_runs) == 1
    timed_out = result.status.timed_out_runs[0]
    assert timed_out.run_id == codex_runs[0].run_id
    assert timed_out.worker_process_reaped is True
    assert timed_out.safe_lifecycle_seam_proven is False
    assert timed_out.credential_state_destroyed_proven is False
    assert timed_out.environment_closed_proven is False
    assert timed_out.isolation_proven is False
    assert timed_out.resumable is False
    assert timed_out.run_abort_recorded is False
    assert timed_out.failure_disposition_recorded is False
    assert tuple(
        run_id for suffix in result.status.not_started_by_lane for run_id in suffix.run_ids
    ) == (claude_runs[1].run_id, codex_runs[1].run_id)
    pid = int(peer_pid.read_text(encoding="utf-8"))
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)
    assert not hasattr(result, "resume_authorization_request")
    assert not (
        artifact_root / "formal-benchmark-execution" / "resume-authorization-request"
    ).exists()
    assert not (artifact_root / "formal-score.json").exists()
    assert not (artifact_root / "experiment-score.json").exists()


def test_pause_drain_timeout_bounds_recovery_before_loading_interrupted_records(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, admission = _admit(tmp_path, dual_lanes=True)
    artifact_root = tmp_path / "pause-drain-timeout-bounded-recovery"
    peer_started = tmp_path / "pause-timeout-bounded-peer-started"
    codex_run = next(
        run
        for run in admission.planned_experiment.schedule.runs
        if run.coding_agent_id == "codex"
    )
    oversized_records = (
        artifact_root / "runs" / codex_run.run_id / "records" / "records.jsonl"
    )

    def create_environment(request):
        scheduled = request.scheduled_run
        if scheduled.coding_agent_id == "codex":
            os.truncate(
                oversized_records,
                formal_parallel.FORMAL_PAUSE_INTERRUPTED_RECORDS_MAX_BYTES + 1,
            )
            peer_started.write_text(scheduled.run_id, encoding="utf-8")
            time.sleep(30)
            raise AssertionError("force-stopped peer unexpectedly resumed")
        deadline = time.monotonic() + 5
        while not peer_started.is_file():
            if time.monotonic() >= deadline:
                raise AssertionError("peer lane did not reach its blocking factory")
            time.sleep(0.01)
        return SequencedEvaluationEnvironment()

    original_read = formal_parallel.read_rooted_bounded_run_record_bytes
    observed_timeout_limits: list[int | None] = []

    def reject_unbounded_oversized_recovery(
        root: Path,
        relative_path: Path,
        *,
        max_byte_count,
    ):
        if root == artifact_root and codex_run.run_id in relative_path.parts:
            observed_timeout_limits.append(max_byte_count)
            if max_byte_count is None:
                raise AssertionError("timeout recovery attempted an unbounded records load")
        return original_read(
            root,
            relative_path,
            max_byte_count=max_byte_count,
        )

    monkeypatch.setattr(
        formal_parallel,
        "read_rooted_bounded_run_record_bytes",
        reject_unbounded_oversized_recovery,
    )
    monkeypatch.setattr(formal_parallel, "_pause_drain_timeout_seconds", lambda admission: 1)

    result = build_application(
        admission=admission,
        artifact_root=artifact_root,
        execution_environment_factory=create_environment,
    ).execute()

    assert isinstance(result, FormalExperimentPauseBlockedExecutionResult)
    assert observed_timeout_limits == [
        formal_parallel.FORMAL_PAUSE_INTERRUPTED_RECORDS_MAX_BYTES
    ]
    assert len(result.status.timed_out_runs) == 1
    timed_out = result.status.timed_out_runs[0]
    assert timed_out.records_state is InterruptedRecordsState.UNSAFE_OR_UNSTABLE
    assert timed_out.records_sha256 is None
    assert timed_out.records_byte_count is None
    assert timed_out.canonical_record_count is None


def test_pause_drain_deadline_edge_prefers_already_sealed_neutral_pause(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, admission = _admit(tmp_path, dual_lanes=True)
    scheduled = admission.planned_experiment.schedule.runs
    claude_run = next(run for run in scheduled if run.coding_agent_id == "claude-code")
    codex_run = next(run for run in scheduled if run.coding_agent_id == "codex")
    peer_started = tmp_path / "deadline-edge-peer-started"

    def create_environment(request):
        if request.scheduled_run.run_id == codex_run.run_id:
            peer_started.write_text("started", encoding="utf-8")
            time.sleep(1)
            return CredentialFreeTraceEnvironment()
        deadline = time.monotonic() + 5
        while not peer_started.is_file():
            if time.monotonic() >= deadline:
                raise AssertionError("peer lane did not start")
            time.sleep(0.01)
        return SequencedEvaluationEnvironment()

    pool_type = formal_lane_process.ForkedFormalLaneProcessPool
    original_wait = pool_type.wait_until_ready
    deadline_injected = False

    def report_deadline_after_peer_seal(self, handles, *, timeout_seconds=None):
        nonlocal deadline_injected
        ready = original_wait(self, handles, timeout_seconds=timeout_seconds)
        if (
            not deadline_injected
            and self.pause_requested
            and ready
            and all(handle.run_id != claude_run.run_id for handle in ready)
        ):
            deadline_injected = True
            return ()
        return ready

    monkeypatch.setattr(pool_type, "wait_until_ready", report_deadline_after_peer_seal)
    result = build_application(
        admission=admission,
        artifact_root=tmp_path / "pause-deadline-edge-artifacts",
        execution_environment_factory=create_environment,
    ).execute()

    assert deadline_injected is True
    assert isinstance(result, FormalExperimentPausedExecutionResult)
    assert result.status.trigger_run_id == claude_run.run_id
    assert tuple(item.run_id for item in result.status.paused_runs) == (codex_run.run_id,)
    assert not hasattr(result.status, "timed_out_runs")


def test_child_failed_at_gate_wins_before_parent_can_dispatch_a_peer_suffix(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reproduce the old parent-recovery window deterministically.

    Codex run 1 completes first. While the parent is recovering it, Claude run 1
    seals FailedAt and publishes the process-shared gate. The parent scheduler still
    appears RUNNING at that instant, but Codex run 2 must not cross process start.
    """

    _, admission = _admit(tmp_path, dual_lanes=True)
    scheduled = admission.planned_experiment.schedule.runs
    claude_runs = tuple(run for run in scheduled if run.coding_agent_id == "claude-code")
    codex_runs = tuple(run for run in scheduled if run.coding_agent_id == "codex")
    context = multiprocessing.get_context("fork")
    release_claude = context.Event()
    gate_published = tmp_path / "failed-at-gate-published"
    factory_markers = tmp_path / "failed-at-race-factories"
    factory_markers.mkdir()

    def create_environment(request):
        run = request.scheduled_run
        (factory_markers / run.run_id).write_text(run.coding_agent_id, encoding="utf-8")
        if run.run_id == claude_runs[0].run_id:
            assert release_claude.wait(5)
            return SequencedEvaluationEnvironment()
        return CredentialFreeTraceEnvironment()

    concrete_gate = formal_lane_process._ProcessSafeExperimentPauseGate
    original_gate_set = concrete_gate.set

    def publish_then_mark(self) -> None:
        original_gate_set(self)
        gate_published.write_text("published", encoding="utf-8")

    monkeypatch.setattr(concrete_gate, "set", publish_then_mark)
    original_recover = formal_parallel.recover_raw_formal_run

    def recover_while_failure_finishes(**kwargs):
        if kwargs["run_id"] == codex_runs[0].run_id:
            release_claude.set()
            deadline = time.monotonic() + 5
            while not gate_published.is_file():
                if time.monotonic() >= deadline:
                    raise AssertionError("Claude child did not publish FailedAt pause gate")
                time.sleep(0.01)
        return original_recover(**kwargs)

    monkeypatch.setattr(formal_parallel, "recover_raw_formal_run", recover_while_failure_finishes)
    result = build_application(
        admission=admission,
        artifact_root=tmp_path / "failed-at-race-artifacts",
        execution_environment_factory=create_environment,
    ).execute()

    assert isinstance(result, FormalExperimentPausedExecutionResult)
    assert result.status.trigger_run_id == claude_runs[0].run_id
    assert {path.name for path in factory_markers.iterdir()} == {
        claude_runs[0].run_id,
        codex_runs[0].run_id,
    }
    assert tuple(
        run_id for suffix in result.status.not_started_by_lane for run_id in suffix.run_ids
    ) == (claude_runs[1].run_id, codex_runs[1].run_id)


def test_reserved_peer_launch_failure_does_not_mask_concurrent_failed_at(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, admission = _admit(tmp_path, dual_lanes=True)
    scheduled = admission.planned_experiment.schedule.runs
    claude_runs = tuple(run for run in scheduled if run.coding_agent_id == "claude-code")
    codex_runs = tuple(run for run in scheduled if run.coding_agent_id == "codex")
    artifact_root = tmp_path / "reserved-launch-failure-artifacts"
    factory_markers = tmp_path / "reserved-launch-failure-factories"
    factory_markers.mkdir()
    parent_pid = os.getpid()
    parent_gate_calls = 0
    gate_type = formal_lane_process._ProcessSafeExperimentPauseGate
    original_begin = gate_type.begin_unless_paused

    def reserve_then_fail_after_pause(self, begin):
        nonlocal parent_gate_calls
        if os.getpid() != parent_pid:
            return original_begin(self, begin)
        parent_gate_calls += 1
        if parent_gate_calls != 2:
            return original_begin(self, begin)

        def fail_reserved_launch():
            deadline = time.monotonic() + 5
            while not self.is_set():
                if time.monotonic() >= deadline:
                    raise AssertionError("first lane did not publish its FailedAt pause gate")
                time.sleep(0.01)
            raise OSError("synthetic process-start failure after reservation")

        return original_begin(self, fail_reserved_launch)

    monkeypatch.setattr(gate_type, "begin_unless_paused", reserve_then_fail_after_pause)

    def create_environment(request):
        scheduled_run = request.scheduled_run
        (factory_markers / scheduled_run.run_id).write_text(
            scheduled_run.coding_agent_id,
            encoding="utf-8",
        )
        return SequencedEvaluationEnvironment()

    result = build_application(
        admission=admission,
        artifact_root=artifact_root,
        execution_environment_factory=create_environment,
    ).execute()

    assert isinstance(result, FormalExperimentPausedExecutionResult)
    assert parent_gate_calls == 2
    assert result.status.trigger_run_id == claude_runs[0].run_id
    assert result.status.completed_run_ids == (claude_runs[0].run_id,)
    assert result.status.closing_runs == ()
    assert result.status.paused_runs == ()
    assert tuple(
        (suffix.lane_id, suffix.run_ids) for suffix in result.status.not_started_by_lane
    ) == (
        ("lane:anthropic:claude-code", (claude_runs[1].run_id,)),
        ("lane:openai:codex", (codex_runs[0].run_id, codex_runs[1].run_id)),
    )
    assert {path.name for path in factory_markers.iterdir()} == {claude_runs[0].run_id}
    assert not (artifact_root / "runs" / codex_runs[0].run_id).exists()
    assert result.status_path.is_file()
    assert not hasattr(result, "score")


def _fail_parent_after_second_worker_has_exited(
    monkeypatch: pytest.MonkeyPatch,
) -> dict[str, int]:
    parent_pid = os.getpid()
    observed = {"parent_start_calls": 0}
    original_start = formal_lane_process.BaseProcess.start

    def start_then_raise_after_exit(self) -> None:
        if os.getpid() != parent_pid:
            return original_start(self)
        observed["parent_start_calls"] += 1
        original_start(self)
        if observed["parent_start_calls"] != 2:
            return
        self.join(5)
        if self.is_alive() or self.exitcode is None:
            raise AssertionError("uncertain-start worker did not seal and exit")
        raise OSError("synthetic launch error after worker exit")

    monkeypatch.setattr(
        formal_lane_process.BaseProcess,
        "start",
        start_then_raise_after_exit,
    )
    return observed


def test_uncertain_start_recovers_completed_records_before_peer_failed_at(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, admission = _admit(tmp_path, dual_lanes=True)
    scheduled = admission.planned_experiment.schedule.runs
    claude_run = next(run for run in scheduled if run.coding_agent_id == "claude-code")
    codex_run = next(run for run in scheduled if run.coding_agent_id == "codex")
    codex_terminal = multiprocessing.get_context("fork").Event()
    worker_type = formal_parallel._FormalRunChildWorker
    original_worker_call = worker_type.__call__

    def complete_codex_before_claude_failure(self, run_id, pause_signal):
        if run_id == claude_run.run_id:
            if not codex_terminal.wait(5):
                raise AssertionError("uncertain Codex worker did not seal Completed")
            return original_worker_call(self, run_id, pause_signal)
        result = original_worker_call(self, run_id, pause_signal)
        codex_terminal.set()
        return result

    monkeypatch.setattr(worker_type, "__call__", complete_codex_before_claude_failure)
    observed = _fail_parent_after_second_worker_has_exited(monkeypatch)

    def create_environment(request):
        if request.scheduled_run.run_id == codex_run.run_id:
            return CredentialFreeTraceEnvironment()
        return SequencedEvaluationEnvironment()

    result = build_application(
        admission=admission,
        artifact_root=tmp_path / "uncertain-start-completed",
        execution_environment_factory=create_environment,
    ).execute()

    assert observed["parent_start_calls"] == 2
    assert isinstance(result, FormalExperimentPausedExecutionResult)
    assert result.status.trigger_run_id == claude_run.run_id
    assert set(result.status.completed_run_ids) == {claude_run.run_id, codex_run.run_id}
    recovered_codex = next(
        run for run in result.runs if run.scheduled_run.run_id == codex_run.run_id
    )
    assert recovered_codex.raw_execution is not None
    assert isinstance(
        recovered_codex.raw_execution.raw_benchmark_run_outcome,
        CompletedBenchmarkRun,
    )
    assert not hasattr(result.status, "worker_exited_unsealed_runs")
    assert not hasattr(result, "score")


def test_uncertain_start_without_failed_at_preserves_the_launch_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, admission = _admit(tmp_path, dual_lanes=True)
    scheduled = admission.planned_experiment.schedule.runs
    claude_run = next(run for run in scheduled if run.coding_agent_id == "claude-code")
    codex_run = next(run for run in scheduled if run.coding_agent_id == "codex")
    codex_terminal = multiprocessing.get_context("fork").Event()
    worker_type = formal_parallel._FormalRunChildWorker
    original_worker_call = worker_type.__call__

    def complete_both_without_a_pause_trigger(self, run_id, pause_signal):
        if run_id == claude_run.run_id and not codex_terminal.wait(5):
            raise AssertionError("uncertain Codex worker did not seal Completed")
        result = original_worker_call(self, run_id, pause_signal)
        if run_id == codex_run.run_id:
            codex_terminal.set()
        return result

    monkeypatch.setattr(worker_type, "__call__", complete_both_without_a_pause_trigger)
    observed = _fail_parent_after_second_worker_has_exited(monkeypatch)
    artifact_root = tmp_path / "uncertain-start-no-failed-at"

    with pytest.raises(OSError, match="synthetic launch error after worker exit"):
        build_application(
            admission=admission,
            artifact_root=artifact_root,
            execution_environment_factory=lambda request: CredentialFreeTraceEnvironment(),
        ).execute()

    assert observed["parent_start_calls"] == 2
    assert (artifact_root / "runs" / claude_run.run_id / "records" / "records.jsonl").is_file()
    assert (artifact_root / "runs" / codex_run.run_id / "records" / "records.jsonl").is_file()
    status_root = artifact_root / "formal-benchmark-execution" / "status"
    assert not status_root.exists()
    assert not (artifact_root / "formal-score.json").exists()
    assert not (artifact_root / "experiment-score.json").exists()


def test_uncertain_start_recovers_its_own_failed_at_as_the_pause_trigger(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, admission = _admit(tmp_path, dual_lanes=True)
    scheduled = admission.planned_experiment.schedule.runs
    claude_run = next(run for run in scheduled if run.coding_agent_id == "claude-code")
    codex_run = next(run for run in scheduled if run.coding_agent_id == "codex")
    worker_type = formal_parallel._FormalRunChildWorker
    original_worker_call = worker_type.__call__

    def let_uncertain_codex_trigger_pause(self, run_id, pause_signal):
        if run_id == claude_run.run_id:
            if not pause_signal.wait(5):
                raise AssertionError("uncertain Codex worker did not publish FailedAt")
        return original_worker_call(self, run_id, pause_signal)

    monkeypatch.setattr(worker_type, "__call__", let_uncertain_codex_trigger_pause)
    observed = _fail_parent_after_second_worker_has_exited(monkeypatch)

    def create_environment(request):
        if request.scheduled_run.run_id == codex_run.run_id:
            return SequencedEvaluationEnvironment()
        return CredentialFreeTraceEnvironment()

    result = build_application(
        admission=admission,
        artifact_root=tmp_path / "uncertain-start-failed-at",
        execution_environment_factory=create_environment,
    ).execute()

    assert observed["parent_start_calls"] == 2
    assert isinstance(result, FormalExperimentPausedExecutionResult)
    assert result.status.trigger_run_id == codex_run.run_id
    assert result.status.completed_run_ids == (codex_run.run_id,)
    assert tuple(item.run_id for item in result.status.paused_runs) == (claude_run.run_id,)
    assert not hasattr(result.status, "worker_exited_unsealed_runs")
    assert not hasattr(result, "score")


def test_uncertain_start_recovers_neutral_pause_records_after_peer_failed_at(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, admission = _admit(tmp_path, dual_lanes=True)
    scheduled = admission.planned_experiment.schedule.runs
    claude_run = next(run for run in scheduled if run.coding_agent_id == "claude-code")
    codex_run = next(run for run in scheduled if run.coding_agent_id == "codex")
    worker_type = formal_parallel._FormalRunChildWorker
    original_worker_call = worker_type.__call__

    def pause_uncertain_codex_before_its_first_task(self, run_id, pause_signal):
        if run_id == codex_run.run_id and not pause_signal.wait(5):
            raise AssertionError("Claude worker did not publish FailedAt")
        return original_worker_call(self, run_id, pause_signal)

    monkeypatch.setattr(
        worker_type,
        "__call__",
        pause_uncertain_codex_before_its_first_task,
    )
    observed = _fail_parent_after_second_worker_has_exited(monkeypatch)

    def create_environment(request):
        if request.scheduled_run.run_id == claude_run.run_id:
            return SequencedEvaluationEnvironment()
        return CredentialFreeTraceEnvironment()

    result = build_application(
        admission=admission,
        artifact_root=tmp_path / "uncertain-start-neutral-pause",
        execution_environment_factory=create_environment,
    ).execute()

    assert observed["parent_start_calls"] == 2
    assert isinstance(result, FormalExperimentPausedExecutionResult)
    assert result.status.trigger_run_id == claude_run.run_id
    assert result.status.completed_run_ids == (claude_run.run_id,)
    assert tuple(item.run_id for item in result.status.paused_runs) == (codex_run.run_id,)
    assert not hasattr(result.status, "worker_exited_unsealed_runs")
    assert not hasattr(result, "score")


def test_partial_peer_process_start_cleanup_failure_is_not_hidden_as_not_started(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A conclusively reaped uncertain fork is blocked partial, never NotStarted."""

    _, admission = _admit(tmp_path, dual_lanes=True)
    scheduled = admission.planned_experiment.schedule.runs
    claude_run = next(run for run in scheduled if run.coding_agent_id == "claude-code")
    codex_run = next(run for run in scheduled if run.coding_agent_id == "codex")
    artifact_root = tmp_path / "partial-peer-process-start-artifacts"
    second_process_started = multiprocessing.get_context("fork").Event()
    partial_worker_started = multiprocessing.get_context("fork").Event()
    pause_published = multiprocessing.get_context("fork").Event()
    parent_pid = os.getpid()
    parent_start_calls = 0
    partial_process = None
    partial_process_pid: int | None = None
    fallback_cleanup_required = False

    worker_type = formal_parallel._FormalRunChildWorker
    original_worker_call = worker_type.__call__

    def leave_partial_worker_running(self, run_id, pause_signal):
        if run_id == codex_run.run_id:
            partial_worker_started.set()
            time.sleep(30)
            raise AssertionError("partially started peer unexpectedly resumed")
        return original_worker_call(self, run_id, pause_signal)

    monkeypatch.setattr(worker_type, "__call__", leave_partial_worker_running)

    gate_type = formal_lane_process._ProcessSafeExperimentPauseGate
    original_gate_set = gate_type.set

    def publish_pause(self) -> None:
        original_gate_set(self)
        pause_published.set()

    monkeypatch.setattr(gate_type, "set", publish_pause)

    original_process_start = formal_lane_process.BaseProcess.start

    def start_second_process_then_raise(self) -> None:
        nonlocal parent_start_calls, partial_process, partial_process_pid
        if os.getpid() != parent_pid:
            return original_process_start(self)
        parent_start_calls += 1
        original_process_start(self)
        if parent_start_calls != 2:
            return
        partial_process = self
        partial_process_pid = self.pid
        second_process_started.set()
        if not partial_worker_started.wait(5):
            raise AssertionError("partially started peer worker did not enter")
        if not pause_published.wait(5):
            raise AssertionError("first lane did not publish its FailedAt pause gate")
        raise OSError("synthetic error after peer process creation")

    monkeypatch.setattr(
        formal_lane_process.BaseProcess,
        "start",
        start_second_process_then_raise,
    )

    original_discard = formal_lane_process._discard_failed_process_start
    discard_calls = 0
    cleanup_exit_codes: list[int] = []

    def fail_first_partial_process_cleanup(owner, timeout_seconds):
        nonlocal discard_calls
        discard_calls += 1
        if discard_calls == 1:
            raise RuntimeError("synthetic first partial-start cleanup failure")
        exit_code = original_discard(owner, timeout_seconds)
        assert exit_code is not None
        cleanup_exit_codes.append(exit_code)
        return exit_code

    monkeypatch.setattr(
        formal_lane_process,
        "_discard_failed_process_start",
        fail_first_partial_process_cleanup,
    )

    def create_environment(request):
        if request.scheduled_run.run_id == claude_run.run_id:
            if not second_process_started.wait(5):
                raise AssertionError("peer process creation was not attempted")
            return SequencedEvaluationEnvironment()
        raise AssertionError("partially started peer reached its environment factory")

    try:
        result = build_application(
            admission=admission,
            artifact_root=artifact_root,
            execution_environment_factory=create_environment,
        ).execute()
    finally:
        if partial_process is not None:
            try:
                if partial_process.is_alive():
                    fallback_cleanup_required = True
                    partial_process.kill()
                partial_process.join(2)
            except ValueError:
                pass

    assert parent_start_calls == 2
    assert discard_calls == 2
    assert len(cleanup_exit_codes) == 1
    assert fallback_cleanup_required is False
    assert partial_process_pid is not None
    with pytest.raises(ProcessLookupError):
        os.kill(partial_process_pid, 0)
    assert isinstance(result, FormalExperimentPauseBlockedExecutionResult)
    assert result.status.trigger_run_id == claude_run.run_id
    assert result.status.completed_run_ids == (claude_run.run_id,)
    assert result.status.closing_runs == ()
    assert result.status.paused_runs == ()
    assert result.status.blocked_runs == ()
    assert result.status.timed_out_runs == ()
    assert len(result.status.worker_exited_unsealed_runs) == 1
    unsealed = result.status.worker_exited_unsealed_runs[0]
    assert unsealed.run_id == codex_run.run_id
    assert unsealed.worker_exit_code == cleanup_exit_codes[0]
    assert unsealed.records_state is InterruptedRecordsState.MISSING
    assert unsealed.worker_process_reaped is True
    assert unsealed.safe_lifecycle_seam_proven is False
    assert unsealed.credential_state_destroyed_proven is False
    assert unsealed.environment_closed_proven is False
    assert unsealed.isolation_proven is False
    assert unsealed.resumable is False
    assert unsealed.run_abort_recorded is False
    assert unsealed.failure_disposition_recorded is False
    claude_runs = tuple(
        run for run in scheduled if run.coding_agent_id == claude_run.coding_agent_id
    )
    codex_runs = tuple(run for run in scheduled if run.coding_agent_id == codex_run.coding_agent_id)
    assert tuple(
        (suffix.lane_id, suffix.run_ids) for suffix in result.status.not_started_by_lane
    ) == (
        ("lane:anthropic:claude-code", (claude_runs[1].run_id,)),
        ("lane:openai:codex", (codex_runs[1].run_id,)),
    )
    assert result.status_path.is_file()
    assert not (artifact_root / "formal-score.json").exists()
    assert not (artifact_root / "experiment-score.json").exists()
    assert not hasattr(result, "resume_authorization_request")


def test_reserved_launch_failure_remains_authoritative_without_recoverable_failed_at(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, admission = _admit(tmp_path, dual_lanes=True)
    scheduled = admission.planned_experiment.schedule.runs
    claude_run = next(run for run in scheduled if run.coding_agent_id == "claude-code")
    codex_run = next(run for run in scheduled if run.coding_agent_id == "codex")
    artifact_root = tmp_path / "reserved-launch-error-without-trigger"
    parent_pid = os.getpid()
    parent_gate_calls = 0
    gate_type = formal_lane_process._ProcessSafeExperimentPauseGate
    original_begin = gate_type.begin_unless_paused

    def reserve_then_fail_after_pause(self, begin):
        nonlocal parent_gate_calls
        if os.getpid() != parent_pid:
            return original_begin(self, begin)
        parent_gate_calls += 1
        if parent_gate_calls != 2:
            return original_begin(self, begin)

        def fail_reserved_launch():
            deadline = time.monotonic() + 5
            while not self.is_set():
                if time.monotonic() >= deadline:
                    raise AssertionError("active lane did not publish the synthetic pause gate")
                time.sleep(0.01)
            raise OSError("authoritative reserved process-start failure")

        return original_begin(self, fail_reserved_launch)

    monkeypatch.setattr(gate_type, "begin_unless_paused", reserve_then_fail_after_pause)
    worker_type = formal_parallel._FormalRunChildWorker
    original_worker_call = worker_type.__call__

    def exit_after_unbacked_pause(self, run_id, pause_signal):
        if run_id == claude_run.run_id:
            pause_signal.set()
            return None
        return original_worker_call(self, run_id, pause_signal)

    monkeypatch.setattr(worker_type, "__call__", exit_after_unbacked_pause)
    factory_calls: list[str] = []

    with pytest.raises(
        OSError,
        match="authoritative reserved process-start failure",
    ):
        build_application(
            admission=admission,
            artifact_root=artifact_root,
            execution_environment_factory=lambda request: factory_calls.append(
                request.scheduled_run.run_id
            ),
        ).execute()

    assert parent_gate_calls == 2
    assert factory_calls == []
    assert not (artifact_root / "runs" / codex_run.run_id).exists()
    assert not (artifact_root / "formal-benchmark-execution" / "status").exists()


def test_reserved_launch_failure_remains_authoritative_after_pause_drain_timeout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, admission = _admit(tmp_path, dual_lanes=True)
    scheduled = admission.planned_experiment.schedule.runs
    claude_run = next(run for run in scheduled if run.coding_agent_id == "claude-code")
    codex_run = next(run for run in scheduled if run.coding_agent_id == "codex")
    artifact_root = tmp_path / "reserved-launch-error-after-timeout"
    parent_pid = os.getpid()
    parent_gate_calls = 0
    gate_type = formal_lane_process._ProcessSafeExperimentPauseGate
    original_begin = gate_type.begin_unless_paused

    def reserve_then_fail_after_pause(self, begin):
        nonlocal parent_gate_calls
        if os.getpid() != parent_pid:
            return original_begin(self, begin)
        parent_gate_calls += 1
        if parent_gate_calls != 2:
            return original_begin(self, begin)

        def fail_reserved_launch():
            deadline = time.monotonic() + 5
            while not self.is_set():
                if time.monotonic() >= deadline:
                    raise AssertionError("active lane did not publish the synthetic pause gate")
                time.sleep(0.01)
            raise OSError("authoritative launch failure after pause-drain timeout")

        return original_begin(self, fail_reserved_launch)

    monkeypatch.setattr(gate_type, "begin_unless_paused", reserve_then_fail_after_pause)
    worker_type = formal_parallel._FormalRunChildWorker
    original_worker_call = worker_type.__call__

    def block_after_unbacked_pause(self, run_id, pause_signal):
        if run_id == claude_run.run_id:
            pause_signal.set()
            time.sleep(30)
            raise AssertionError("timed-out synthetic lane unexpectedly resumed")
        return original_worker_call(self, run_id, pause_signal)

    monkeypatch.setattr(worker_type, "__call__", block_after_unbacked_pause)
    monkeypatch.setattr(formal_parallel, "_pause_drain_timeout_seconds", lambda admission: 1)
    factory_calls: list[str] = []

    with pytest.raises(
        OSError,
        match="authoritative launch failure after pause-drain timeout",
    ):
        build_application(
            admission=admission,
            artifact_root=artifact_root,
            execution_environment_factory=lambda request: factory_calls.append(
                request.scheduled_run.run_id
            ),
        ).execute()

    assert parent_gate_calls == 2
    assert factory_calls == []
    assert not (artifact_root / "runs" / codex_run.run_id).exists()
    assert not (artifact_root / "formal-benchmark-execution" / "status").exists()


@pytest.mark.parametrize(
    "peer_terminal_kind",
    ("run_abort", "isolation_unproven"),
)
def test_ready_failed_at_dominates_concurrent_nonresumable_terminal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    peer_terminal_kind: str,
) -> None:
    _, admission = _admit(tmp_path, dual_lanes=True)
    scheduled = admission.planned_experiment.schedule.runs
    claude_runs = tuple(run for run in scheduled if run.coding_agent_id == "claude-code")
    codex_runs = tuple(run for run in scheduled if run.coding_agent_id == "codex")
    artifact_root = tmp_path / "mixed-terminal-pause-artifacts"
    claude_records = (
        artifact_root
        / "runs"
        / claude_runs[0].run_id
        / "records"
        / "records.jsonl"
    )
    peer_terminal_payload = (
        "RunAbort" if peer_terminal_kind == "run_abort" else "CompletedBenchmarkRun"
    )

    def create_environment(request):
        if request.scheduled_run.run_id == claude_runs[0].run_id:
            if peer_terminal_kind == "run_abort":
                return PartialAgentCloseEnvironment()
            return SequencedEvaluationEnvironment(passing_attempt=1)
        if request.scheduled_run.run_id == codex_runs[0].run_id:
            deadline = time.monotonic() + 5
            while True:
                try:
                    records_text = claude_records.read_text(encoding="utf-8")
                    if f'"payload_type":"{peer_terminal_payload}"' in records_text:
                        break
                except FileNotFoundError:
                    pass
                if time.monotonic() >= deadline:
                    raise AssertionError("Claude lane did not seal its non-resumable terminal")
                time.sleep(0.01)
            return SequencedEvaluationEnvironment()
        raise AssertionError("a manifest suffix started after the mixed terminal pause")

    pool_type = formal_lane_process.ForkedFormalLaneProcessPool

    def report_both_terminals_ready(self, handles, *, timeout_seconds=None):
        del timeout_seconds
        assert len(handles) == 2
        deadline = time.monotonic() + 5
        for handle in handles:
            handle.process.join(max(0.0, deadline - time.monotonic()))
        if any(handle.process.is_alive() for handle in handles):
            raise AssertionError("both lane terminals did not become ready")
        return handles

    monkeypatch.setattr(pool_type, "wait_until_ready", report_both_terminals_ready)
    original_isolation_proven = formal_parallel._isolation_proven

    def fail_completed_peer_isolation_proof(run):
        if (
            peer_terminal_kind == "isolation_unproven"
            and run.scheduled_run.run_id == claude_runs[0].run_id
        ):
            return False
        return original_isolation_proven(run)

    monkeypatch.setattr(formal_parallel, "_isolation_proven", fail_completed_peer_isolation_proof)

    result = build_application(
        admission=admission,
        artifact_root=artifact_root,
        execution_environment_factory=create_environment,
    ).execute()

    assert isinstance(result, FormalExperimentPauseBlockedExecutionResult)
    assert result.status.trigger_run_id == codex_runs[0].run_id
    assert result.status.completed_run_ids == (
        claude_runs[0].run_id,
        codex_runs[0].run_id,
    )
    assert result.status.non_resumable_completed_run_ids == (claude_runs[0].run_id,)
    assert tuple(
        run_id for suffix in result.status.not_started_by_lane for run_id in suffix.run_ids
    ) == (claude_runs[1].run_id, codex_runs[1].run_id)
    claude = next(run for run in result.runs if run.scheduled_run.run_id == claude_runs[0].run_id)
    abort_recorded = any(
        isinstance(envelope.payload, RunAbort)
        for envelope in claude.recorder.envelopes
    )
    assert abort_recorded is (peer_terminal_kind == "run_abort")
    if peer_terminal_kind == "isolation_unproven":
        assert claude.raw_execution is not None
        assert isinstance(
            claude.raw_execution.raw_benchmark_run_outcome,
            CompletedBenchmarkRun,
        )
    assert not hasattr(result, "score")
    assert not (artifact_root / "formal-score.json").exists()
    assert not (artifact_root / "experiment-score.json").exists()


@pytest.mark.parametrize(
    ("peer_worker_failure", "expected_exit_code", "expected_records_state"),
    (
        ("nonzero_exit", 70, InterruptedRecordsState.MISSING),
        ("zero_exit_oversized_records", 0, InterruptedRecordsState.UNSAFE_OR_UNSTABLE),
    ),
)
def test_ready_failed_at_dominates_concurrent_unsealed_worker_exit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    peer_worker_failure: str,
    expected_exit_code: int,
    expected_records_state: InterruptedRecordsState,
) -> None:
    _, admission = _admit(tmp_path, dual_lanes=True)
    scheduled = admission.planned_experiment.schedule.runs
    claude_runs = tuple(run for run in scheduled if run.coding_agent_id == "claude-code")
    codex_runs = tuple(run for run in scheduled if run.coding_agent_id == "codex")
    worker_exited = tmp_path / "unsealed-worker-exited"
    artifact_root = tmp_path / "unsealed-worker-pause-artifacts"
    claude_records = (
        artifact_root
        / "runs"
        / claude_runs[0].run_id
        / "records"
        / "records.jsonl"
    )

    worker_type = formal_parallel._FormalRunChildWorker
    original_worker_call = worker_type.__call__

    def exit_without_evidence(self, run_id, pause_signal):
        if run_id == claude_runs[0].run_id:
            if peer_worker_failure == "zero_exit_oversized_records":
                claude_records.parent.mkdir(parents=True)
                claude_records.touch(mode=0o600)
                claude_records.chmod(0o600)
                os.truncate(
                    claude_records,
                    formal_parallel.FORMAL_PAUSE_INTERRUPTED_RECORDS_MAX_BYTES + 1,
                )
            worker_exited.write_text(run_id, encoding="utf-8")
            if peer_worker_failure == "zero_exit_oversized_records":
                return None
            raise RuntimeError("synthetic child worker failure")
        return original_worker_call(self, run_id, pause_signal)

    monkeypatch.setattr(worker_type, "__call__", exit_without_evidence)
    original_seal = formal_parallel.seal_rooted_raw_run_record_prefix
    observed_recovery_limits: list[int | None] = []

    def observe_bounded_recovery(
        root: Path,
        relative_path: Path,
        *,
        max_byte_count=None,
    ):
        if root == artifact_root and claude_runs[0].run_id in relative_path.parts:
            observed_recovery_limits.append(max_byte_count)
        return original_seal(
            root,
            relative_path,
            max_byte_count=max_byte_count,
        )

    monkeypatch.setattr(
        formal_parallel,
        "seal_rooted_raw_run_record_prefix",
        observe_bounded_recovery,
    )

    def create_environment(request):
        if request.scheduled_run.run_id == codex_runs[0].run_id:
            deadline = time.monotonic() + 5
            while not worker_exited.is_file():
                if time.monotonic() >= deadline:
                    raise AssertionError("Claude worker did not exit before Codex FailedAt")
                time.sleep(0.01)
            return SequencedEvaluationEnvironment()
        raise AssertionError("a manifest suffix started after the mixed worker failure")

    pool_type = formal_lane_process.ForkedFormalLaneProcessPool

    def report_both_workers_ready(self, handles, *, timeout_seconds=None):
        del timeout_seconds
        assert len(handles) == 2
        deadline = time.monotonic() + 5
        for handle in handles:
            handle.process.join(max(0.0, deadline - time.monotonic()))
        if any(handle.process.is_alive() for handle in handles):
            raise AssertionError("both lane workers did not become ready")
        return handles

    monkeypatch.setattr(pool_type, "wait_until_ready", report_both_workers_ready)

    result = build_application(
        admission=admission,
        artifact_root=artifact_root,
        execution_environment_factory=create_environment,
    ).execute()

    assert isinstance(result, FormalExperimentPauseBlockedExecutionResult)
    assert result.status.trigger_run_id == codex_runs[0].run_id
    assert result.status.completed_run_ids == (codex_runs[0].run_id,)
    assert result.status.non_resumable_completed_run_ids == ()
    assert result.status.timed_out_runs == ()
    assert len(result.status.worker_exited_unsealed_runs) == 1
    unsealed = result.status.worker_exited_unsealed_runs[0]
    assert unsealed.run_id == claude_runs[0].run_id
    assert unsealed.worker_exit_code == expected_exit_code
    assert unsealed.records_state is expected_records_state
    assert observed_recovery_limits == [
        formal_parallel.FORMAL_PAUSE_INTERRUPTED_RECORDS_MAX_BYTES
    ]
    assert unsealed.worker_process_reaped is True
    assert unsealed.safe_lifecycle_seam_proven is False
    assert unsealed.credential_state_destroyed_proven is False
    assert unsealed.environment_closed_proven is False
    assert unsealed.isolation_proven is False
    assert unsealed.resumable is False
    assert unsealed.run_abort_recorded is False
    assert unsealed.failure_disposition_recorded is False
    assert tuple(
        run_id for suffix in result.status.not_started_by_lane for run_id in suffix.run_ids
    ) == (claude_runs[1].run_id, codex_runs[1].run_id)
    assert not hasattr(result, "score")
    assert not hasattr(result, "resume_authorization_request")
    assert not (artifact_root / "formal-score.json").exists()
    assert not (artifact_root / "experiment-score.json").exists()


def test_unsealed_worker_exit_without_recoverable_failed_at_preserves_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, admission = _admit(tmp_path, dual_lanes=True)
    scheduled = admission.planned_experiment.schedule.runs
    claude_run = next(run for run in scheduled if run.coding_agent_id == "claude-code")
    worker_exited = tmp_path / "unsealed-worker-without-failed-at"
    artifact_root = tmp_path / "unsealed-worker-error-artifacts"

    worker_type = formal_parallel._FormalRunChildWorker
    original_worker_call = worker_type.__call__

    def exit_without_evidence(self, run_id, pause_signal):
        if run_id == claude_run.run_id:
            worker_exited.write_text(run_id, encoding="utf-8")
            raise RuntimeError("synthetic child worker failure")
        return original_worker_call(self, run_id, pause_signal)

    monkeypatch.setattr(worker_type, "__call__", exit_without_evidence)

    def create_environment(request):
        deadline = time.monotonic() + 5
        while not worker_exited.is_file():
            if time.monotonic() >= deadline:
                raise AssertionError("Claude worker did not exit")
            time.sleep(0.01)
        return CredentialFreeTraceEnvironment()

    pool_type = formal_lane_process.ForkedFormalLaneProcessPool

    def report_both_workers_ready(self, handles, *, timeout_seconds=None):
        del timeout_seconds
        assert len(handles) == 2
        deadline = time.monotonic() + 5
        for handle in handles:
            handle.process.join(max(0.0, deadline - time.monotonic()))
        if any(handle.process.is_alive() for handle in handles):
            raise AssertionError("both lane workers did not become ready")
        return handles

    monkeypatch.setattr(pool_type, "wait_until_ready", report_both_workers_ready)

    with pytest.raises(
        FormalRunExecutionError,
        match="worker exited without sealed evidence",
    ):
        build_application(
            admission=admission,
            artifact_root=artifact_root,
            execution_environment_factory=create_environment,
        ).execute()

    assert not (artifact_root / "formal-benchmark-execution" / "status").exists()
    assert not (artifact_root / "formal-score.json").exists()
    assert not (artifact_root / "experiment-score.json").exists()


def test_execute_run_publishes_failed_at_to_mutable_pause_signal_before_return(
    tmp_path: Path,
) -> None:
    _, admission = _admit(tmp_path)
    pause_signal = multiprocessing.get_context("fork").Event()

    run = execute_run(
        admission=admission,
        run_id=admission.planned_experiment.schedule.runs[0].run_id,
        artifact_root=tmp_path / "failed-at-direct-gate",
        execution_environment_factory=lambda request: SequencedEvaluationEnvironment(),
        pause_signal=pause_signal,
    )

    assert run.raw_execution is not None
    assert isinstance(run.raw_execution.raw_benchmark_run_outcome, FailedAt)
    assert pause_signal.is_set() is True


def test_dual_lane_resume_restarts_only_neutral_peer_and_not_started_suffix(
    tmp_path: Path,
) -> None:
    _, admission = _admit(tmp_path, dual_lanes=True)
    artifact_root = tmp_path / "dual-lane-resume-artifacts"

    def create_initial_environment(request):
        if request.scheduled_run.coding_agent_id == "claude-code":
            return SequencedEvaluationEnvironment()
        time.sleep(0.5)
        return CredentialFreeTraceEnvironment()

    paused = build_application(
        admission=admission,
        artifact_root=artifact_root,
        execution_environment_factory=create_initial_environment,
    ).execute()
    assert isinstance(paused, FormalExperimentPausedExecutionResult)
    resumed_markers = tmp_path / "dual-lane-resumed-runs"
    resumed_markers.mkdir()

    def create_resume_environment(request):
        scheduled = request.scheduled_run
        (resumed_markers / scheduled.run_id).write_text(
            scheduled.coding_agent_id,
            encoding="utf-8",
        )
        return CredentialFreeTraceEnvironment()

    request_digest = hashlib.sha256(
        paused.resume_authorization_request_path.read_bytes()
    ).hexdigest()
    result = resume_experiment(
        admission=admission,
        artifact_root=artifact_root,
        paused_status_path=paused.status_path,
        resume_authorization_request_path=paused.resume_authorization_request_path,
        exact_resume_authorization_sha256=request_digest,
        execution_environment_factory=create_resume_environment,
    )

    schedule = admission.planned_experiment.schedule.runs
    assert not isinstance(result, FormalExperimentPausedExecutionResult)
    assert {path.name for path in resumed_markers.iterdir()} == {run.run_id for run in schedule[1:]}
    assert paused.status.completed_run_ids[0] not in {
        path.name for path in resumed_markers.iterdir()
    }
    assert result.status.completed_run_ids == tuple(run.run_id for run in schedule)
    assert len(result.runs) == 4
    archived = paused.status.paused_runs[0]
    assert (artifact_root / Path(archived.records_relative_path)).is_file()


def test_formal_experiment_stops_before_starting_another_run_after_failed_at(
    tmp_path: Path,
) -> None:
    _, admission = _admit(tmp_path)
    scheduled_runs = admission.planned_experiment.schedule.runs
    attempted_run_ids: list[str] = []

    def create_environment(request):
        attempted_run_ids.append(request.scheduled_run.run_id)
        return SequencedEvaluationEnvironment()

    artifact_root = tmp_path / "failed-at-pauses-experiment"
    result = build_application(
        admission=admission,
        artifact_root=artifact_root,
        execution_environment_factory=create_environment,
        recorder_clock=_OrderedUtcClock(),
    ).execute()

    assert attempted_run_ids == [scheduled_runs[0].run_id]
    assert isinstance(result, FormalExperimentPausedExecutionResult)
    assert result.status.trigger_run_id == scheduled_runs[0].run_id
    assert result.status.completed_run_ids == (scheduled_runs[0].run_id,)
    assert tuple(
        run_id for suffix in result.status.not_started_by_lane for run_id in suffix.run_ids
    ) == (scheduled_runs[1].run_id,)
    assert result.status.memory_audit_completed is False
    assert result.status.summary_generated is False
    assert result.status.formal_score_generated is False
    assert not hasattr(result, "score")
    assert result.status_path.is_file()
    assert result.resume_authorization_request_path.is_file()
    assert not (artifact_root / "runs" / scheduled_runs[0].run_id / "summary.json").exists()
    payloads = [envelope.payload for envelope in result.runs[0].recorder.envelopes]
    assert not any(isinstance(payload, MemoryAuditVerdict) for payload in payloads)
    assert not any(isinstance(payload, BenchmarkRunSummaryCommitment) for payload in payloads)


def test_manifest_bound_resume_skips_completed_run_and_finishes_remaining_suffix(
    tmp_path: Path,
) -> None:
    _, admission = _admit(tmp_path)
    schedule = admission.planned_experiment.schedule.runs
    artifact_root = tmp_path / "resume-artifacts"
    paused = build_application(
        admission=admission,
        artifact_root=artifact_root,
        execution_environment_factory=lambda request: SequencedEvaluationEnvironment(),
    ).execute()
    assert isinstance(paused, FormalExperimentPausedExecutionResult)
    resumed_run_ids: list[str] = []

    def create_resume_environment(request):
        resumed_run_ids.append(request.scheduled_run.run_id)
        return CredentialFreeTraceEnvironment()

    request_bytes = paused.resume_authorization_request_path.read_bytes()
    result = resume_experiment(
        admission=admission,
        artifact_root=artifact_root,
        paused_status_path=paused.status_path,
        resume_authorization_request_path=(paused.resume_authorization_request_path),
        exact_resume_authorization_sha256=hashlib.sha256(request_bytes).hexdigest(),
        execution_environment_factory=create_resume_environment,
    )

    assert resumed_run_ids == [schedule[1].run_id]
    assert len(result.runs) == 2
    assert isinstance(
        result.runs[0].raw_execution.raw_benchmark_run_outcome,
        FailedAt,
    )
    assert isinstance(
        result.runs[1].raw_execution.raw_benchmark_run_outcome,
        CompletedBenchmarkRun,
    )
    assert result.status.completed_run_ids == tuple(run.run_id for run in schedule)
    assert result.status.formal_score_generated is True
    assert result.status_path.name == "completed.json"


def _replace_paused_run_records_and_rebind_resume_request(
    *,
    artifact_root: Path,
    paused: FormalExperimentPausedExecutionResult,
    run_id: str,
    records_bytes: bytes,
) -> str:
    records_path = artifact_root / "runs" / run_id / "records" / "records.jsonl"
    records_path.write_bytes(records_bytes)
    source_seal = seal_raw_run_record_prefix(records_path).source_seal
    status = replace(
        paused.status,
        completed_run_records=tuple(
            replace(commitment, source_seal=source_seal)
            if commitment.run_id == run_id
            else commitment
            for commitment in paused.status.completed_run_records
        ),
    )
    status_bytes = encode_experiment_execution_status(status)
    paused.status_path.write_bytes(status_bytes)
    manifest_bytes = (artifact_root / "experiment-manifest.json").read_bytes()
    request = build_resume_authorization_request(
        status,
        original_manifest_bytes=manifest_bytes,
        paused_status_bytes=status_bytes,
    )
    request_bytes = encode_resume_authorization_request(request)
    paused.resume_authorization_request_path.write_bytes(request_bytes)
    return hashlib.sha256(request_bytes).hexdigest()


def test_resume_accepts_restored_pre_position_run_abort_with_isolated_cleanup_proof(
    tmp_path: Path,
) -> None:
    _, admission = _admit(tmp_path, comparative=True)
    schedule = admission.planned_experiment.schedule.runs
    artifact_root = tmp_path / "resume-safe-run-abort"
    initial_run_ids: list[str] = []

    def create_initial_environment(request):
        scheduled = request.scheduled_run
        initial_run_ids.append(scheduled.run_id)
        if scheduled == schedule[0]:
            request.register_environment_cleanup(
                _cleanup_command(
                    "safe-resume-abort",
                    "absent",
                    tmp_path / "safe-resume-abort-cleanup.txt",
                    scheduled.run_id,
                )
            )
            raise OSError("synthetic pre-position environment failure")
        return SequencedEvaluationEnvironment()

    paused = build_application(
        admission=admission,
        artifact_root=artifact_root,
        execution_environment_factory=create_initial_environment,
        recorder_clock=_OrderedUtcClock(),
    ).execute()
    assert isinstance(paused, FormalExperimentPausedExecutionResult)
    assert initial_run_ids == [schedule[0].run_id, schedule[1].run_id]
    resumed_run_ids: list[str] = []

    result = resume_experiment(
        admission=admission,
        artifact_root=artifact_root,
        paused_status_path=paused.status_path,
        resume_authorization_request_path=paused.resume_authorization_request_path,
        exact_resume_authorization_sha256=hashlib.sha256(
            paused.resume_authorization_request_path.read_bytes()
        ).hexdigest(),
        execution_environment_factory=lambda request: (
            resumed_run_ids.append(request.scheduled_run.run_id)
            or CredentialFreeTraceEnvironment()
        ),
    )

    assert resumed_run_ids == [run.run_id for run in schedule[2:]]
    assert result.status.completed_run_ids == tuple(run.run_id for run in schedule)


@pytest.mark.parametrize(
    "unsafe_abort",
    (
        "cleanup_not_continuable",
        "position_reached",
        "completed_position_prefix",
        "disposition_mismatch",
    ),
)
def test_resume_rejects_restored_run_abort_that_cannot_authorize_lane_continuation(
    tmp_path: Path,
    unsafe_abort: str,
) -> None:
    _, admission = _admit(tmp_path, coding_task_count=2)
    schedule = admission.planned_experiment.schedule.runs
    artifact_root = tmp_path / f"resume-unsafe-run-abort-{unsafe_abort}"

    def create_initial_environment(request):
        if request.scheduled_run == schedule[0]:
            request.register_environment_cleanup(
                _cleanup_command(
                    "safe-abort-source",
                    "absent",
                    tmp_path / "safe-abort-source-cleanup.txt",
                    schedule[0].run_id,
                )
            )
            raise OSError("synthetic pre-position environment failure")
        return SequencedEvaluationEnvironment()

    paused = build_application(
        admission=admission,
        artifact_root=artifact_root,
        execution_environment_factory=create_initial_environment,
        recorder_clock=_OrderedUtcClock(),
    ).execute()
    assert isinstance(paused, FormalExperimentPausedExecutionResult)
    assert paused.status.completed_run_ids == tuple(run.run_id for run in schedule)

    safe_abort_records = _persisted_run_records(artifact_root, schedule[0].run_id)
    if unsafe_abort == "cleanup_not_continuable":
        record_objects = safe_abort_records
        emergency = next(
            record
            for record in record_objects
            if record["payload_type"] == EmergencyEnvironmentCleanupEvidence.__name__
        )
        emergency["payload"]["batch_continuation_safe"] = False
        replacement_records = b"".join(
            (
                json.dumps(record, allow_nan=False, sort_keys=True, separators=(",", ":"))
                + "\n"
            ).encode()
            for record in record_objects
        )
    elif unsafe_abort == "position_reached":
        reached_root = tmp_path / "reached-run-abort-source"

        def create_reached_environment(request):
            request.register_environment_cleanup(
                _cleanup_command(
                    "reached-abort-source",
                    "absent",
                    tmp_path / "reached-abort-source-cleanup.txt",
                    schedule[0].run_id,
                )
            )
            return PartialAgentCloseEnvironment()

        with pytest.raises(FormalRunReachedAbort) as reached:
            execute_run(
                admission=admission,
                run_id=schedule[0].run_id,
                artifact_root=reached_root,
                execution_environment_factory=create_reached_environment,
                recorder_clock=_OrderedUtcClock(),
            )
        assert reached.value.run.emergency_cleanup is not None
        assert reached.value.run.emergency_cleanup.resource_cleanup_safe is True
        replacement_records = (
            reached_root
            / "runs"
            / schedule[0].run_id
            / "records"
            / "records.jsonl"
        ).read_bytes()
    elif unsafe_abort == "completed_position_prefix":
        completed_root = tmp_path / "completed-run-source"
        completed = execute_run(
            admission=admission,
            run_id=schedule[0].run_id,
            artifact_root=completed_root,
            execution_environment_factory=lambda request: CredentialFreeTraceEnvironment(),
            recorder_clock=_OrderedUtcClock(),
        )
        assert isinstance(completed.raw_execution.raw_benchmark_run_outcome, CompletedBenchmarkRun)
        completed_records = [
            record
            for record in _persisted_run_records(completed_root, schedule[0].run_id)
            if record["payload_type"] != CompletedBenchmarkRun.__name__
            and record["task_position"] != 2
        ]
        abort_tail = [
            record
            for record in safe_abort_records
            if record["payload_type"]
            in {
                EmergencyEnvironmentCleanupEvidence.__name__,
                BenchmarkRunIncident.__name__,
                RunAbort.__name__,
                BenchmarkRunDisposition.__name__,
            }
        ]
        incident = next(
            record
            for record in abort_tail
            if record["payload_type"] == BenchmarkRunIncident.__name__
        )
        incident["payload"]["earliest_affected_task_position"] = 2
        abort = next(
            record for record in abort_tail if record["payload_type"] == RunAbort.__name__
        )
        abort["payload"]["target_task_position"] = 2
        combined = completed_records + abort_tail
        for sequence_number, record in enumerate(combined, start=1):
            record["sequence_number"] = sequence_number
        replacement_records = b"".join(
            (
                json.dumps(record, allow_nan=False, sort_keys=True, separators=(",", ":"))
                + "\n"
            ).encode()
            for record in combined
        )
    else:
        disposition = next(
            record
            for record in safe_abort_records
            if record["payload_type"] == BenchmarkRunDisposition.__name__
        )
        assert disposition["payload"] == BenchmarkRunDisposition.INFRASTRUCTURE_INVALID.value
        disposition["payload"] = BenchmarkRunDisposition.BENCHMARK_INVALID.value
        replacement_records = b"".join(
            (
                json.dumps(record, allow_nan=False, sort_keys=True, separators=(",", ":"))
                + "\n"
            ).encode()
            for record in safe_abort_records
        )

    authorization_digest = _replace_paused_run_records_and_rebind_resume_request(
        artifact_root=artifact_root,
        paused=paused,
        run_id=schedule[0].run_id,
        records_bytes=replacement_records,
    )
    preflight_calls: list[bool] = []
    dispatched_run_ids: list[str] = []

    with pytest.raises(ValueError, match="RunAbort.*continuation"):
        resume_experiment(
            admission=admission,
            artifact_root=artifact_root,
            paused_status_path=paused.status_path,
            resume_authorization_request_path=paused.resume_authorization_request_path,
            exact_resume_authorization_sha256=authorization_digest,
            execution_environment_factory=lambda request: dispatched_run_ids.append(
                request.scheduled_run.run_id
            ),
            pre_artifact_runtime_preflight=lambda: preflight_calls.append(True),
        )

    assert preflight_calls == []
    assert dispatched_run_ids == []
    assert not (
        artifact_root / "formal-benchmark-execution" / "resume-authorization-consumed"
    ).exists()


def test_legacy_runtime_manifest_cannot_be_used_as_a_resume_checkpoint(
    tmp_path: Path,
) -> None:
    _, admission = _admit(tmp_path)
    artifact_root = tmp_path / "legacy-resume-artifacts"
    paused = build_application(
        admission=admission,
        artifact_root=artifact_root,
        execution_environment_factory=lambda request: SequencedEvaluationEnvironment(),
    ).execute()
    assert isinstance(paused, FormalExperimentPausedExecutionResult)
    manifest_path = artifact_root / "experiment-manifest.json"
    legacy_wire = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert legacy_wire["schema_version"] == 5
    legacy_wire["schema_version"] = 3
    legacy_wire.pop("execution_lane_protocol")
    legacy_bytes = (
        json.dumps(legacy_wire, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    ).encode("utf-8")
    manifest_path.write_bytes(legacy_bytes)
    legacy = decode_experiment_manifest(legacy_bytes)
    assert legacy.schema_version == 3
    assert legacy.execution_lane_protocol is None
    resumed_run_ids: list[str] = []

    with pytest.raises(ValueError, match="original manifest bytes drift"):
        resume_experiment(
            admission=admission,
            artifact_root=artifact_root,
            paused_status_path=paused.status_path,
            resume_authorization_request_path=(paused.resume_authorization_request_path),
            exact_resume_authorization_sha256=hashlib.sha256(
                paused.resume_authorization_request_path.read_bytes()
            ).hexdigest(),
            execution_environment_factory=lambda request: resumed_run_ids.append(
                request.scheduled_run.run_id
            ),
        )

    assert resumed_run_ids == []
    consumed_root = artifact_root / "formal-benchmark-execution" / "resume-authorization-consumed"
    assert not consumed_root.exists()


def test_resume_new_failed_at_creates_new_pause_epoch_without_reusing_old_trigger(
    tmp_path: Path,
) -> None:
    _, admission = _admit(tmp_path)
    artifact_root = tmp_path / "resume-repause-artifacts"
    first_pause = build_application(
        admission=admission,
        artifact_root=artifact_root,
        execution_environment_factory=lambda request: SequencedEvaluationEnvironment(),
    ).execute()
    assert isinstance(first_pause, FormalExperimentPausedExecutionResult)
    second_pause = resume_experiment(
        admission=admission,
        artifact_root=artifact_root,
        paused_status_path=first_pause.status_path,
        resume_authorization_request_path=(first_pause.resume_authorization_request_path),
        exact_resume_authorization_sha256=hashlib.sha256(
            first_pause.resume_authorization_request_path.read_bytes()
        ).hexdigest(),
        execution_environment_factory=lambda request: SequencedEvaluationEnvironment(),
    )

    schedule = admission.planned_experiment.schedule.runs
    assert isinstance(second_pause, FormalExperimentPausedExecutionResult)
    assert second_pause.status_path.name == "epoch-2.json"
    assert second_pause.status.trigger_run_id == schedule[1].run_id
    assert tuple(item.run_id for item in second_pause.status.failed_at_runs) == (
        schedule[1].run_id,
    )
    assert second_pause.status.completed_run_ids == tuple(run.run_id for run in schedule)
    assert all(not suffix.run_ids for suffix in second_pause.status.not_started_by_lane)

    unexpected_dispatch: list[str] = []
    completed = resume_experiment(
        admission=admission,
        artifact_root=artifact_root,
        paused_status_path=second_pause.status_path,
        resume_authorization_request_path=(second_pause.resume_authorization_request_path),
        exact_resume_authorization_sha256=hashlib.sha256(
            second_pause.resume_authorization_request_path.read_bytes()
        ).hexdigest(),
        execution_environment_factory=lambda request: unexpected_dispatch.append(
            request.scheduled_run.run_id
        ),
    )
    assert unexpected_dispatch == []
    assert not isinstance(completed, FormalExperimentPausedExecutionResult)
    assert completed.status.completed_run_ids == tuple(run.run_id for run in schedule)


def test_cli_resume_uses_new_exact_request_authorization_and_completes_suffix(
    tmp_path: Path,
) -> None:
    _, admission = _admit(tmp_path)
    artifact_root = tmp_path / "cli-resume-artifacts"
    paused = build_application(
        admission=admission,
        artifact_root=artifact_root,
        execution_environment_factory=lambda request: SequencedEvaluationEnvironment(),
    ).execute()
    assert isinstance(paused, FormalExperimentPausedExecutionResult)
    environment_runtime = _credential_free_formal_environment_runtime(admission)
    bindings = FormalRuntimeBindings(
        agents=admission.agents,
        memory_mechanisms=admission.memory_mechanisms,
        execution_environment_runtime=environment_runtime,
    )
    stdout = io.StringIO()
    stderr = io.StringIO()

    exit_code = memorylab_main(
        [
            "resume",
            "--artifact-root",
            str(artifact_root),
            "--paused-status",
            str(paused.status_path),
            "--resume-authorization-request",
            str(paused.resume_authorization_request_path),
            "--plan",
            str(tmp_path / "plan.yaml"),
            "--suite",
            str(tmp_path / "suite.yaml"),
            "--scenario-store",
            str(tmp_path / "scenarios"),
            "--authorize-exact-resume-request-sha256",
            hashlib.sha256(paused.resume_authorization_request_path.read_bytes()).hexdigest(),
        ],
        stdout=stdout,
        stderr=stderr,
        formal_runtime_loader=lambda planned: bindings,
    )

    assert exit_code == 0
    assert stderr.getvalue() == ""
    assert "Formal benchmark execution completed: 2 BenchmarkRuns" in stdout.getvalue()
    assert (artifact_root / "formal-benchmark-execution" / "status" / "completed.json").is_file()


@pytest.mark.parametrize("drift", ("manifest", "records", "suffix"))
def test_resume_rejects_manifest_records_or_suffix_drift_before_dispatch(
    tmp_path: Path,
    drift: str,
) -> None:
    _, admission = _admit(tmp_path)
    artifact_root = tmp_path / f"resume-{drift}-drift"
    paused = build_application(
        admission=admission,
        artifact_root=artifact_root,
        execution_environment_factory=lambda request: SequencedEvaluationEnvironment(),
    ).execute()
    assert isinstance(paused, FormalExperimentPausedExecutionResult)
    request_path = paused.resume_authorization_request_path
    if drift == "manifest":
        manifest_path = artifact_root / "experiment-manifest.json"
        manifest_path.write_bytes(manifest_path.read_bytes() + b" ")
    elif drift == "records":
        run_id = paused.status.completed_run_ids[0]
        records_path = artifact_root / "runs" / run_id / "records" / "records.jsonl"
        records_path.write_bytes(records_path.read_bytes() + b"\n")
    else:
        payload = json.loads(request_path.read_bytes())
        payload["remaining_by_lane"][0]["not_started_run_ids"][0] = "run:drifted"
        request_path.write_bytes(
            json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        )
    factory_calls: list[str] = []

    with pytest.raises(ValueError, match="drift"):
        resume_experiment(
            admission=admission,
            artifact_root=artifact_root,
            paused_status_path=paused.status_path,
            resume_authorization_request_path=request_path,
            exact_resume_authorization_sha256=hashlib.sha256(request_path.read_bytes()).hexdigest(),
            execution_environment_factory=lambda request: factory_calls.append(
                request.scheduled_run.run_id
            ),
        )

    assert factory_calls == []


def test_resume_rejects_old_manifest_authorization_and_consumed_resume_authorization(
    tmp_path: Path,
) -> None:
    _, admission = _admit(tmp_path)
    artifact_root = tmp_path / "resume-authorization-artifacts"
    paused = build_application(
        admission=admission,
        artifact_root=artifact_root,
        execution_environment_factory=lambda request: SequencedEvaluationEnvironment(),
    ).execute()
    assert isinstance(paused, FormalExperimentPausedExecutionResult)
    factory_calls: list[str] = []

    with pytest.raises(ValueError, match="resume authorization"):
        resume_experiment(
            admission=admission,
            artifact_root=artifact_root,
            paused_status_path=paused.status_path,
            resume_authorization_request_path=(paused.resume_authorization_request_path),
            exact_resume_authorization_sha256=hashlib.sha256(
                (artifact_root / "experiment-manifest.json").read_bytes()
            ).hexdigest(),
            execution_environment_factory=lambda request: factory_calls.append(
                request.scheduled_run.run_id
            ),
        )
    assert factory_calls == []

    request_digest = hashlib.sha256(
        paused.resume_authorization_request_path.read_bytes()
    ).hexdigest()
    resume_experiment(
        admission=admission,
        artifact_root=artifact_root,
        paused_status_path=paused.status_path,
        resume_authorization_request_path=paused.resume_authorization_request_path,
        exact_resume_authorization_sha256=request_digest,
        execution_environment_factory=lambda request: CredentialFreeTraceEnvironment(),
    )
    with pytest.raises(ValueError, match="already consumed"):
        resume_experiment(
            admission=admission,
            artifact_root=artifact_root,
            paused_status_path=paused.status_path,
            resume_authorization_request_path=(paused.resume_authorization_request_path),
            exact_resume_authorization_sha256=request_digest,
            execution_environment_factory=lambda request: factory_calls.append(
                request.scheduled_run.run_id
            ),
        )
    assert factory_calls == []


def test_resume_rejects_noncanonical_pause_epoch_paths_before_dispatch(
    tmp_path: Path,
) -> None:
    _, admission = _admit(tmp_path)
    artifact_root = tmp_path / "resume-noncanonical-epoch"
    paused = build_application(
        admission=admission,
        artifact_root=artifact_root,
        execution_environment_factory=lambda request: SequencedEvaluationEnvironment(),
    ).execute()
    assert isinstance(paused, FormalExperimentPausedExecutionResult)
    status_path = paused.status_path.with_name("epoch-01.json")
    request_path = paused.resume_authorization_request_path.with_name("epoch-01.json")
    status_path.write_bytes(paused.status_path.read_bytes())
    request_path.write_bytes(paused.resume_authorization_request_path.read_bytes())
    status_path.chmod(0o600)
    request_path.chmod(0o600)
    factory_calls: list[str] = []

    with pytest.raises(ValueError, match="canonical pause epoch"):
        resume_experiment(
            admission=admission,
            artifact_root=artifact_root,
            paused_status_path=status_path,
            resume_authorization_request_path=request_path,
            exact_resume_authorization_sha256=hashlib.sha256(request_path.read_bytes()).hexdigest(),
            execution_environment_factory=lambda request: factory_calls.append(
                request.scheduled_run.run_id
            ),
        )

    assert factory_calls == []


def test_resume_revalidates_exact_manifest_bytes_after_runtime_preflight(
    tmp_path: Path,
) -> None:
    _, admission = _admit(tmp_path)
    artifact_root = tmp_path / "resume-manifest-preflight-drift"
    paused = build_application(
        admission=admission,
        artifact_root=artifact_root,
        execution_environment_factory=lambda request: SequencedEvaluationEnvironment(),
    ).execute()
    assert isinstance(paused, FormalExperimentPausedExecutionResult)
    manifest_path = artifact_root / "experiment-manifest.json"
    original_manifest_bytes = manifest_path.read_bytes()
    factory_calls: list[str] = []

    def drift_manifest_after_authorization_consumption() -> None:
        manifest_path.write_bytes(original_manifest_bytes + b" ")

    with pytest.raises(ValueError, match="manifest.*drift"):
        resume_experiment(
            admission=admission,
            artifact_root=artifact_root,
            paused_status_path=paused.status_path,
            resume_authorization_request_path=paused.resume_authorization_request_path,
            exact_resume_authorization_sha256=hashlib.sha256(
                paused.resume_authorization_request_path.read_bytes()
            ).hexdigest(),
            execution_environment_factory=lambda request: factory_calls.append(
                request.scheduled_run.run_id
            ),
            pre_artifact_runtime_preflight=(drift_manifest_after_authorization_consumption),
        )

    assert factory_calls == []
    assert not (artifact_root / "formal-benchmark-execution" / "status" / "completed.json").exists()


def test_failed_runtime_preflight_does_not_consume_resume_authorization(
    tmp_path: Path,
) -> None:
    _, admission = _admit(tmp_path)
    artifact_root = tmp_path / "resume-preflight-retry"
    paused = build_application(
        admission=admission,
        artifact_root=artifact_root,
        execution_environment_factory=lambda request: SequencedEvaluationEnvironment(),
    ).execute()
    assert isinstance(paused, FormalExperimentPausedExecutionResult)
    request_digest = hashlib.sha256(
        paused.resume_authorization_request_path.read_bytes()
    ).hexdigest()
    factory_calls: list[str] = []

    with pytest.raises(ValueError, match="temporary runtime preflight failure"):
        resume_experiment(
            admission=admission,
            artifact_root=artifact_root,
            paused_status_path=paused.status_path,
            resume_authorization_request_path=paused.resume_authorization_request_path,
            exact_resume_authorization_sha256=request_digest,
            execution_environment_factory=lambda request: factory_calls.append(
                request.scheduled_run.run_id
            ),
            pre_artifact_runtime_preflight=lambda: (_ for _ in ()).throw(
                ValueError("temporary runtime preflight failure")
            ),
        )

    assert factory_calls == []
    assert not (
        artifact_root
        / "formal-benchmark-execution"
        / "resume-authorization-consumed"
        / f"{request_digest}.json"
    ).exists()

    resumed = resume_experiment(
        admission=admission,
        artifact_root=artifact_root,
        paused_status_path=paused.status_path,
        resume_authorization_request_path=paused.resume_authorization_request_path,
        exact_resume_authorization_sha256=request_digest,
        execution_environment_factory=lambda request: CredentialFreeTraceEnvironment(),
    )

    assert resumed.status_path.name == "completed.json"


def test_resume_revalidates_completed_records_after_runtime_preflight(
    tmp_path: Path,
) -> None:
    _, admission = _admit(tmp_path)
    artifact_root = tmp_path / "resume-records-preflight-drift"
    paused = build_application(
        admission=admission,
        artifact_root=artifact_root,
        execution_environment_factory=lambda request: SequencedEvaluationEnvironment(),
    ).execute()
    assert isinstance(paused, FormalExperimentPausedExecutionResult)
    completed_run_id = paused.status.completed_run_ids[0]
    records_path = artifact_root / "runs" / completed_run_id / "records" / "records.jsonl"
    original_records = records_path.read_bytes()
    factory_calls: list[str] = []

    def drift_records_after_authorization_consumption() -> None:
        records_path.write_bytes(original_records + b"\n")

    with pytest.raises(ValueError):
        resume_experiment(
            admission=admission,
            artifact_root=artifact_root,
            paused_status_path=paused.status_path,
            resume_authorization_request_path=paused.resume_authorization_request_path,
            exact_resume_authorization_sha256=hashlib.sha256(
                paused.resume_authorization_request_path.read_bytes()
            ).hexdigest(),
            execution_environment_factory=lambda request: factory_calls.append(
                request.scheduled_run.run_id
            ),
            pre_artifact_runtime_preflight=(drift_records_after_authorization_consumption),
        )

    assert factory_calls == []


def test_resume_revalidates_paused_records_after_runtime_preflight(
    tmp_path: Path,
) -> None:
    _, admission = _admit(tmp_path, dual_lanes=True)
    artifact_root = tmp_path / "resume-paused-records-preflight-drift"

    def create_initial_environment(request):
        if request.scheduled_run.coding_agent_id == "claude-code":
            return SequencedEvaluationEnvironment()
        time.sleep(0.5)
        return CredentialFreeTraceEnvironment()

    paused = build_application(
        admission=admission,
        artifact_root=artifact_root,
        execution_environment_factory=create_initial_environment,
    ).execute()
    assert isinstance(paused, FormalExperimentPausedExecutionResult)
    assert paused.status.paused_runs
    records_path = artifact_root / Path(paused.status.paused_runs[0].records_relative_path)
    original_records = records_path.read_bytes()
    factory_calls: list[str] = []

    def drift_paused_records_after_authorization_consumption() -> None:
        records_path.write_bytes(original_records + b"\n")

    with pytest.raises(ValueError, match="paused run records drift"):
        resume_experiment(
            admission=admission,
            artifact_root=artifact_root,
            paused_status_path=paused.status_path,
            resume_authorization_request_path=paused.resume_authorization_request_path,
            exact_resume_authorization_sha256=hashlib.sha256(
                paused.resume_authorization_request_path.read_bytes()
            ).hexdigest(),
            execution_environment_factory=lambda request: factory_calls.append(
                request.scheduled_run.run_id
            ),
            pre_artifact_runtime_preflight=(drift_paused_records_after_authorization_consumption),
        )

    assert factory_calls == []


@pytest.mark.parametrize("source_name", ("status", "request"))
def test_resume_revalidates_control_artifact_bytes_after_runtime_preflight(
    tmp_path: Path,
    source_name: str,
) -> None:
    _, admission = _admit(tmp_path)
    artifact_root = tmp_path / f"resume-{source_name}-preflight-drift"
    paused = build_application(
        admission=admission,
        artifact_root=artifact_root,
        execution_environment_factory=lambda request: SequencedEvaluationEnvironment(),
    ).execute()
    assert isinstance(paused, FormalExperimentPausedExecutionResult)
    source_path = (
        paused.status_path if source_name == "status" else paused.resume_authorization_request_path
    )
    original_bytes = source_path.read_bytes()
    factory_calls: list[str] = []

    def drift_control_artifact_after_authorization_consumption() -> None:
        source_path.write_bytes(original_bytes + b" ")

    with pytest.raises(ValueError):
        resume_experiment(
            admission=admission,
            artifact_root=artifact_root,
            paused_status_path=paused.status_path,
            resume_authorization_request_path=paused.resume_authorization_request_path,
            exact_resume_authorization_sha256=hashlib.sha256(
                paused.resume_authorization_request_path.read_bytes()
            ).hexdigest(),
            execution_environment_factory=lambda request: factory_calls.append(
                request.scheduled_run.run_id
            ),
            pre_artifact_runtime_preflight=(drift_control_artifact_after_authorization_consumption),
        )

    assert factory_calls == []


@pytest.mark.parametrize("source_name", ("status", "request"))
def test_resume_rejects_control_artifact_ancestor_symlink_before_preflight(
    tmp_path: Path,
    source_name: str,
) -> None:
    _, admission = _admit(tmp_path)
    artifact_root = tmp_path / f"resume-{source_name}-ancestor-symlink"
    paused = build_application(
        admission=admission,
        artifact_root=artifact_root,
        execution_environment_factory=lambda request: SequencedEvaluationEnvironment(),
    ).execute()
    assert isinstance(paused, FormalExperimentPausedExecutionResult)
    source_path = (
        paused.status_path if source_name == "status" else paused.resume_authorization_request_path
    )
    request_digest = hashlib.sha256(
        paused.resume_authorization_request_path.read_bytes()
    ).hexdigest()
    source_parent = source_path.parent
    escaped_parent = tmp_path / f"escaped-{source_name}-control-artifacts"
    source_parent.rename(escaped_parent)
    source_parent.symlink_to(escaped_parent, target_is_directory=True)
    preflight_calls: list[bool] = []
    factory_calls: list[str] = []

    with pytest.raises(ValueError, match="ancestor.*symbolic link"):
        resume_experiment(
            admission=admission,
            artifact_root=artifact_root,
            paused_status_path=paused.status_path,
            resume_authorization_request_path=paused.resume_authorization_request_path,
            exact_resume_authorization_sha256=request_digest,
            execution_environment_factory=lambda request: factory_calls.append(
                request.scheduled_run.run_id
            ),
            pre_artifact_runtime_preflight=lambda: preflight_calls.append(True),
        )

    assert preflight_calls == []
    assert factory_calls == []


@pytest.mark.parametrize("source_name", ("status", "request"))
def test_resume_rejects_control_artifact_ancestor_replacement_during_preflight(
    tmp_path: Path,
    source_name: str,
) -> None:
    _, admission = _admit(tmp_path)
    artifact_root = tmp_path / f"resume-{source_name}-ancestor-replacement"
    paused = build_application(
        admission=admission,
        artifact_root=artifact_root,
        execution_environment_factory=lambda request: SequencedEvaluationEnvironment(),
    ).execute()
    assert isinstance(paused, FormalExperimentPausedExecutionResult)
    source_path = (
        paused.status_path if source_name == "status" else paused.resume_authorization_request_path
    )
    source_bytes = source_path.read_bytes()
    request_digest = hashlib.sha256(
        paused.resume_authorization_request_path.read_bytes()
    ).hexdigest()
    source_parent = source_path.parent
    moved_parent = source_parent.with_name(f"{source_parent.name}-before-preflight")
    factory_calls: list[str] = []

    def replace_control_artifact_ancestor() -> None:
        source_parent.rename(moved_parent)
        source_parent.mkdir(mode=0o700)
        replacement = source_parent / source_path.name
        replacement.write_bytes(source_bytes)
        replacement.chmod(0o600)

    with pytest.raises(ValueError, match="drifted during.*preflight"):
        resume_experiment(
            admission=admission,
            artifact_root=artifact_root,
            paused_status_path=paused.status_path,
            resume_authorization_request_path=paused.resume_authorization_request_path,
            exact_resume_authorization_sha256=request_digest,
            execution_environment_factory=lambda request: factory_calls.append(
                request.scheduled_run.run_id
            ),
            pre_artifact_runtime_preflight=replace_control_artifact_ancestor,
        )

    assert factory_calls == []
    assert not (
        artifact_root / "formal-benchmark-execution" / "resume-authorization-consumed"
    ).exists()


def test_resume_never_rebinds_completed_status_to_post_authorization_manifest_bytes(
    tmp_path: Path,
) -> None:
    _, admission = _admit(tmp_path)
    artifact_root = tmp_path / "resume-manifest-dispatch-drift"
    paused = build_application(
        admission=admission,
        artifact_root=artifact_root,
        execution_environment_factory=lambda request: SequencedEvaluationEnvironment(),
    ).execute()
    assert isinstance(paused, FormalExperimentPausedExecutionResult)
    manifest_path = artifact_root / "experiment-manifest.json"
    original_manifest_bytes = manifest_path.read_bytes()

    def create_environment_after_manifest_drift(request):
        del request
        manifest_path.write_bytes(original_manifest_bytes + b" ")
        return CredentialFreeTraceEnvironment()

    with pytest.raises(ValueError, match="manifest.*drift"):
        resume_experiment(
            admission=admission,
            artifact_root=artifact_root,
            paused_status_path=paused.status_path,
            resume_authorization_request_path=paused.resume_authorization_request_path,
            exact_resume_authorization_sha256=hashlib.sha256(
                paused.resume_authorization_request_path.read_bytes()
            ).hexdigest(),
            execution_environment_factory=create_environment_after_manifest_drift,
        )

    assert not (artifact_root / "formal-benchmark-execution" / "status" / "completed.json").exists()


def test_resume_rejects_completed_records_reached_through_escaping_ancestor_symlink(
    tmp_path: Path,
) -> None:
    _, admission = _admit(tmp_path)
    artifact_root = tmp_path / "resume-completed-records-path-escape"
    paused = build_application(
        admission=admission,
        artifact_root=artifact_root,
        execution_environment_factory=lambda request: SequencedEvaluationEnvironment(),
    ).execute()
    assert isinstance(paused, FormalExperimentPausedExecutionResult)
    completed_run_id = paused.status.completed_run_ids[0]
    run_root = artifact_root / "runs" / completed_run_id
    escaped_run_root = tmp_path / "escaped-completed-run"
    run_root.rename(escaped_run_root)
    run_root.symlink_to(escaped_run_root, target_is_directory=True)
    factory_calls: list[str] = []

    with pytest.raises(ValueError, match="completed run records drift"):
        resume_experiment(
            admission=admission,
            artifact_root=artifact_root,
            paused_status_path=paused.status_path,
            resume_authorization_request_path=paused.resume_authorization_request_path,
            exact_resume_authorization_sha256=hashlib.sha256(
                paused.resume_authorization_request_path.read_bytes()
            ).hexdigest(),
            execution_environment_factory=lambda request: factory_calls.append(
                request.scheduled_run.run_id
            ),
        )

    assert factory_calls == []


def test_resume_rejects_paused_records_reached_through_escaping_ancestor_symlink(
    tmp_path: Path,
) -> None:
    _, admission = _admit(tmp_path, dual_lanes=True)
    artifact_root = tmp_path / "resume-paused-records-path-escape"

    def create_initial_environment(request):
        if request.scheduled_run.coding_agent_id == "claude-code":
            return SequencedEvaluationEnvironment()
        time.sleep(0.5)
        return CredentialFreeTraceEnvironment()

    paused = build_application(
        admission=admission,
        artifact_root=artifact_root,
        execution_environment_factory=create_initial_environment,
    ).execute()
    assert isinstance(paused, FormalExperimentPausedExecutionResult)
    paused_records_path = artifact_root / Path(paused.status.paused_runs[0].records_relative_path)
    paused_epoch_root = paused_records_path.parents[1]
    escaped_epoch_root = tmp_path / "escaped-paused-epoch"
    paused_epoch_root.rename(escaped_epoch_root)
    paused_epoch_root.symlink_to(escaped_epoch_root, target_is_directory=True)
    factory_calls: list[str] = []

    with pytest.raises(ValueError, match="paused run records drift"):
        resume_experiment(
            admission=admission,
            artifact_root=artifact_root,
            paused_status_path=paused.status_path,
            resume_authorization_request_path=paused.resume_authorization_request_path,
            exact_resume_authorization_sha256=hashlib.sha256(
                paused.resume_authorization_request_path.read_bytes()
            ).hexdigest(),
            execution_environment_factory=lambda request: factory_calls.append(
                request.scheduled_run.run_id
            ),
        )

    assert factory_calls == []


def test_resume_rejects_group_writable_authorization_consumption_directory(
    tmp_path: Path,
) -> None:
    _, admission = _admit(tmp_path)
    artifact_root = tmp_path / "resume-consumption-parent-mode"
    paused = build_application(
        admission=admission,
        artifact_root=artifact_root,
        execution_environment_factory=lambda request: SequencedEvaluationEnvironment(),
    ).execute()
    assert isinstance(paused, FormalExperimentPausedExecutionResult)
    consumption_root = (
        artifact_root / "formal-benchmark-execution" / "resume-authorization-consumed"
    )
    consumption_root.mkdir()
    consumption_root.chmod(0o770)
    preflight_calls: list[bool] = []
    factory_calls: list[str] = []

    with pytest.raises(ValueError, match="authorization consumption directory.*private"):
        resume_experiment(
            admission=admission,
            artifact_root=artifact_root,
            paused_status_path=paused.status_path,
            resume_authorization_request_path=paused.resume_authorization_request_path,
            exact_resume_authorization_sha256=hashlib.sha256(
                paused.resume_authorization_request_path.read_bytes()
            ).hexdigest(),
            execution_environment_factory=lambda request: factory_calls.append(
                request.scheduled_run.run_id
            ),
            pre_artifact_runtime_preflight=lambda: preflight_calls.append(True),
        )

    assert preflight_calls == []
    assert factory_calls == []


@pytest.mark.parametrize("alias_kind", ("symlink", "hardlink"))
def test_resume_rejects_manifest_alias_before_authorization_consumption(
    tmp_path: Path,
    alias_kind: str,
) -> None:
    _, admission = _admit(tmp_path)
    artifact_root = tmp_path / f"resume-manifest-{alias_kind}-alias"
    paused = build_application(
        admission=admission,
        artifact_root=artifact_root,
        execution_environment_factory=lambda request: SequencedEvaluationEnvironment(),
    ).execute()
    assert isinstance(paused, FormalExperimentPausedExecutionResult)
    manifest_path = artifact_root / "experiment-manifest.json"
    alias_target = artifact_root / "experiment-manifest-original.json"
    manifest_path.rename(alias_target)
    if alias_kind == "symlink":
        manifest_path.symlink_to(alias_target.name)
    else:
        os.link(alias_target, manifest_path)
    preflight_calls: list[bool] = []
    factory_calls: list[str] = []

    with pytest.raises(ValueError, match="manifest"):
        resume_experiment(
            admission=admission,
            artifact_root=artifact_root,
            paused_status_path=paused.status_path,
            resume_authorization_request_path=paused.resume_authorization_request_path,
            exact_resume_authorization_sha256=hashlib.sha256(
                paused.resume_authorization_request_path.read_bytes()
            ).hexdigest(),
            execution_environment_factory=lambda request: factory_calls.append(
                request.scheduled_run.run_id
            ),
            pre_artifact_runtime_preflight=lambda: preflight_calls.append(True),
        )

    assert preflight_calls == []
    assert factory_calls == []
    assert not (
        artifact_root / "formal-benchmark-execution" / "resume-authorization-consumed"
    ).exists()


def test_resume_rejects_symlinked_authorization_consumption_directory(
    tmp_path: Path,
) -> None:
    _, admission = _admit(tmp_path)
    artifact_root = tmp_path / "resume-consumption-parent-symlink"
    paused = build_application(
        admission=admission,
        artifact_root=artifact_root,
        execution_environment_factory=lambda request: SequencedEvaluationEnvironment(),
    ).execute()
    assert isinstance(paused, FormalExperimentPausedExecutionResult)
    external_consumption_root = tmp_path / "external-consumption-root"
    external_consumption_root.mkdir(mode=0o700)
    consumption_root = (
        artifact_root / "formal-benchmark-execution" / "resume-authorization-consumed"
    )
    consumption_root.symlink_to(external_consumption_root, target_is_directory=True)
    preflight_calls: list[bool] = []
    factory_calls: list[str] = []

    with pytest.raises(ValueError, match="authorization consumption"):
        resume_experiment(
            admission=admission,
            artifact_root=artifact_root,
            paused_status_path=paused.status_path,
            resume_authorization_request_path=paused.resume_authorization_request_path,
            exact_resume_authorization_sha256=hashlib.sha256(
                paused.resume_authorization_request_path.read_bytes()
            ).hexdigest(),
            execution_environment_factory=lambda request: factory_calls.append(
                request.scheduled_run.run_id
            ),
            pre_artifact_runtime_preflight=lambda: preflight_calls.append(True),
        )

    assert preflight_calls == []
    assert factory_calls == []
    assert tuple(external_consumption_root.iterdir()) == ()


def test_resume_consumption_retry_fsyncs_preexisting_workflow_link(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    artifact_root = tmp_path / "resume-consumption-retry"
    workflow_root = artifact_root / "formal-benchmark-execution"
    consumption_root = workflow_root / "resume-authorization-consumed"
    consumption_root.mkdir(parents=True, mode=0o700)
    consumption_root.chmod(0o700)
    digest = "a" * 64
    marker_path = consumption_root / f"{digest}.json"
    fsynced_directory_inodes: list[int] = []
    original_fsync = experiment_execution.os.fsync

    def observe_fsync(descriptor: int) -> None:
        metadata = os.fstat(descriptor)
        if stat.S_ISDIR(metadata.st_mode):
            fsynced_directory_inodes.append(metadata.st_ino)
        original_fsync(descriptor)

    monkeypatch.setattr(experiment_execution.os, "fsync", observe_fsync)

    experiment_execution._consume_resume_authorization(
        marker_path,
        artifact_root=artifact_root,
        manifest_sha256="b" * 64,
        paused_status_sha256="c" * 64,
        resume_request_sha256=digest,
    )

    assert marker_path.is_file()
    assert workflow_root.stat().st_ino in fsynced_directory_inodes


def test_resume_consumption_marker_is_private_single_link_and_digest_bound(
    tmp_path: Path,
) -> None:
    _, admission = _admit(tmp_path)
    artifact_root = tmp_path / "resume-consumption-marker-identity"
    paused = build_application(
        admission=admission,
        artifact_root=artifact_root,
        execution_environment_factory=lambda request: SequencedEvaluationEnvironment(),
    ).execute()
    assert isinstance(paused, FormalExperimentPausedExecutionResult)
    manifest_bytes = (artifact_root / "experiment-manifest.json").read_bytes()
    status_bytes = paused.status_path.read_bytes()
    request_bytes = paused.resume_authorization_request_path.read_bytes()
    request_sha256 = hashlib.sha256(request_bytes).hexdigest()

    resume_experiment(
        admission=admission,
        artifact_root=artifact_root,
        paused_status_path=paused.status_path,
        resume_authorization_request_path=paused.resume_authorization_request_path,
        exact_resume_authorization_sha256=request_sha256,
        execution_environment_factory=lambda request: CredentialFreeTraceEnvironment(),
    )

    consumption_root = (
        artifact_root / "formal-benchmark-execution" / "resume-authorization-consumed"
    )
    marker_path = consumption_root / f"{request_sha256}.json"
    root_metadata = consumption_root.stat()
    marker_metadata = marker_path.stat()
    assert stat.S_IMODE(root_metadata.st_mode) == 0o700
    assert root_metadata.st_uid == os.geteuid()
    assert stat.S_IMODE(marker_metadata.st_mode) == 0o600
    assert marker_metadata.st_uid == os.geteuid()
    assert marker_metadata.st_nlink == 1
    assert json.loads(marker_path.read_bytes()) == {
        "authorization_consumed": True,
        "authorization_scope": "formal_benchmark_execution_resume",
        "original_manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
        "paused_status_sha256": hashlib.sha256(status_bytes).hexdigest(),
        "resume_request_sha256": request_sha256,
        "schema_version": (
            "agent-memory-lab.formal-benchmark-execution-" "resume-authorization-consumption/v1"
        ),
    }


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


def test_failed_at_seals_non_resumable_pause_when_environment_isolation_is_unproven(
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
    assert isinstance(result, FormalExperimentPauseBlockedExecutionResult)
    assert result.status.trigger_run_id == scheduled_runs[0].run_id
    assert result.status.completed_run_ids == (scheduled_runs[0].run_id,)
    assert result.status.non_resumable_completed_run_ids == (scheduled_runs[0].run_id,)
    assert result.status.resume_permitted is False
    assert result.status.not_started_by_lane[0].run_ids == (scheduled_runs[1].run_id,)
    assert len(result.runs) == 1
    isolated = result.runs[0]
    assert isolated.raw_execution is not None
    close_evidence = tuple(
        envelope.payload
        for envelope in isolated.recorder.envelopes
        if isinstance(envelope.payload, EnvironmentCloseEvidence)
    )
    assert len(close_evidence) == 1
    assert close_evidence[0].resource_disposition is (
        EnvironmentResourceDisposition.DESTRUCTION_UNPROVEN
    )
    assert close_evidence[0].evidence_integrity is False
    assert isinstance(isolated.raw_execution.raw_benchmark_run_outcome, FailedAt)
    assert isinstance(
        isolated.raw_execution.raw_benchmark_run_outcome.outcome,
        ProtocolFailed,
    )
    assert not any(
        isinstance(envelope.payload, RunAbort) for envelope in isolated.recorder.envelopes
    )
    infrastructure_incidents = tuple(
        envelope.payload
        for envelope in isolated.recorder.envelopes
        if isinstance(envelope.payload, BenchmarkRunIncident)
        and envelope.payload.kind is IncidentKind.INFRASTRUCTURE
    )
    assert len(infrastructure_incidents) == 1
    assert infrastructure_incidents[0].evidence_integrity is False
    assert not hasattr(result, "score")
    assert not hasattr(result, "resume_authorization_request")
    assert not (
        artifact_root / "formal-benchmark-execution" / "resume-authorization-request"
    ).exists()
    assert not (isolated.run_root / "summary.json").exists()
    assert not (artifact_root / "runs" / scheduled_runs[1].run_id).exists()
    assert not any(
        envelope.payload is BenchmarkRunDisposition.EXPERIMENT_CONTAMINATED
        for envelope in isolated.recorder.envelopes
    )
    assert any(
        isinstance(envelope.payload, EmergencyEnvironmentCleanupEvidence)
        and not envelope.payload.batch_continuation_safe
        for envelope in isolated.recorder.envelopes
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
    assert raised.value.remaining_run_ids == tuple(run.run_id for run in scheduled_runs[1:])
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
    assert not any((artifact_root / "runs" / run.run_id).exists() for run in scheduled_runs[1:])


def test_failed_at_leaves_same_block_and_every_later_block_not_started(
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
    assert isinstance(result, FormalExperimentPauseBlockedExecutionResult)
    assert len(result.runs) == 1
    assert result.status.completed_run_ids == (scheduled[0].run_id,)
    assert result.status.non_resumable_completed_run_ids == (scheduled[0].run_id,)
    assert result.status.resume_permitted is False
    assert tuple(
        run_id for suffix in result.status.not_started_by_lane for run_id in suffix.run_ids
    ) == tuple(run.run_id for run in scheduled[1:])
    assert not hasattr(result, "score")
    assert not hasattr(result, "resume_authorization_request")
    assert not any((result.runs[0].run_root.parent / run.run_id).exists() for run in scheduled[1:])
    assert not any(
        isinstance(envelope.payload, BenchmarkRunSummaryCommitment)
        for envelope in result.runs[0].recorder.envelopes
    )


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
