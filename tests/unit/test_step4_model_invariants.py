from __future__ import annotations

from dataclasses import replace
from pathlib import PurePosixPath

import pytest

from agent_memory_lab.models.agent import (
    AgentCapability,
    AgentPhaseErrorKind,
    AgentPhaseRequest,
    AgentPhaseResult,
    AgentPhaseTerminationReason,
    AgentProcessResult,
    CodingTaskSessionSummary,
    FinalizeCodingTaskSessionRequest,
    StartCodingTaskSessionRequest,
)
from agent_memory_lab.models.benchmark import GuardVisibility
from agent_memory_lab.models.evaluation import (
    EvaluationAttribution,
    EvaluationExecutionResult,
    EvaluationPhase,
    EvaluationSnapshot,
    GuardAssetDivergenceEvidence,
    GuardAssetDivergenceOrigin,
    PrivateEvaluationResult,
    TaskCorrectnessVerdict,
    TestExecutionState as ObservationExecutionState,
    TestObservation as Observation,
    TestOutcome as ObservationOutcome,
)
from agent_memory_lab.models.execution import (
    AgentPhaseEvidence,
    AgentPhaseExitReason,
    AgentProcessTranscriptEntry,
    AttemptGrantState,
)
from agent_memory_lab.models.feedback import PublicFeedback
from agent_memory_lab.models.experiment import RuntimeContainerImageDeclaration
from agent_memory_lab.models.outcomes import IncidentActor
from agent_memory_lab.models.policies import AttemptPolicy
from agent_memory_lab.models.regressions import (
    BehaviorRegression,
    RegressionKind,
    RegressionTimeline,
)
from agent_memory_lab.models.run_records import AttemptRecord


def test_runtime_image_declaration_represents_an_absent_node_runtime() -> None:
    image = RuntimeContainerImageDeclaration(
        reference="example.invalid/evaluator@sha256:" + "a" * 64,
        content_id="sha256:" + "b" * 64,
        platform="linux/arm64",
        python_version="3.9.25",
        node_version=None,
        cli_versions=(),
        dependency_versions=(),
        tools=(),
    )

    assert image.node_version is None
    with pytest.raises(ValueError, match="node_version"):
        replace(image, node_version="")


def phase_evidence_with_transcript(
    transcript: tuple[AgentProcessTranscriptEntry, ...],
) -> AgentPhaseEvidence:
    return AgentPhaseEvidence(
        attempt_id="attempt-1",
        grant_id="grant-1",
        evidence_segment_id="segment-1",
        grant_state=AttemptGrantState.REVOKED,
        evidence_segment_sealed=True,
        environment_quiescent=True,
        active_request_count_at_seal=0,
        exit_reason=AgentPhaseExitReason.NORMAL,
        resolved_agent_phase_timeout_seconds=5,
        resolved_agent_phase_close_timeout_seconds=2,
        agent_started_monotonic=10,
        agent_deadline_monotonic=15,
        agent_ended_monotonic=11,
        close_started_monotonic=11,
        close_deadline_monotonic=13,
        close_ended_monotonic=12,
        process_transcript=transcript,
    )


def attempt_record(
    *,
    exit_reason: AgentPhaseExitReason = AgentPhaseExitReason.NORMAL,
    termination_reason: AgentPhaseTerminationReason = AgentPhaseTerminationReason.COMPLETED,
    feedback: PublicFeedback | None = None,
) -> AttemptRecord:
    phase_evidence = phase_evidence_with_transcript(())
    if exit_reason is AgentPhaseExitReason.DEADLINE:
        phase_evidence = replace(
            phase_evidence,
            exit_reason=exit_reason,
            agent_ended_monotonic=15,
            close_started_monotonic=15,
            close_deadline_monotonic=17,
            close_ended_monotonic=16,
        )
    return AttemptRecord(
        task_position=1,
        attempt_number=1,
        attempt_id="attempt-1",
        policy_resolution_id="policy-1",
        input_feedback_source_attempt_id=None,
        phase_evidence=phase_evidence,
        agent_result=AgentPhaseResult(
            agent_session_id="session-1",
            attempt_id="attempt-1",
            termination_reason=termination_reason,
        ),
        evaluation=EvaluationExecutionResult(
            private_result=PrivateEvaluationResult(
                snapshot=EvaluationSnapshot(
                    snapshot_id="attempt-1",
                    phase=EvaluationPhase.ATTEMPT,
                    task_position=1,
                    attempt_number=1,
                    observations=(),
                ),
                correctness=TaskCorrectnessVerdict.FAIL,
                details=(),
            ),
            guard_assets_verified=True,
            evaluator_containers_removed=True,
            phase_evidence_id="attempt-1:phase:evidence",
            invocation_evidence_ids=(),
        ),
        published_feedback=feedback,
    )


def test_attempt_record_rejects_feedback_that_claims_a_different_verdict() -> None:
    feedback = PublicFeedback(
        source_attempt_id="attempt-1",
        task_position=1,
        task_passed=True,
        visible_failure_count=0,
    )

    with pytest.raises(ValueError, match="feedback verdict"):
        attempt_record(feedback=feedback)


def test_evaluation_snapshot_requires_unique_stable_test_ids() -> None:
    observations = tuple(
        Observation(
            invocation_id=invocation_id,
            test_id="stable-guard",
            visibility=GuardVisibility.VISIBLE,
            outcome=ObservationOutcome.PASS,
            execution_state=ObservationExecutionState.COMPLETED,
            attribution=EvaluationAttribution.CANDIDATE,
        )
        for invocation_id in ("guard:first", "guard:second")
    )

    with pytest.raises(ValueError, match="test ids must be unique"):
        EvaluationSnapshot(
            snapshot_id="attempt-1",
            phase=EvaluationPhase.ATTEMPT,
            task_position=1,
            attempt_number=1,
            observations=observations,
        )


def test_pristine_guard_divergence_requires_trustworthy_evidence() -> None:
    with pytest.raises(ValueError, match="trustworthy evidence"):
        GuardAssetDivergenceEvidence(
            reason="pristine guard hash changed",
            origin=GuardAssetDivergenceOrigin.PRISTINE_BUNDLE,
            actor=IncidentActor.BENCHMARK,
            evidence_integrity=False,
        )


@pytest.mark.parametrize(
    ("exit_reason", "termination_reason"),
    (
        (AgentPhaseExitReason.DEADLINE, AgentPhaseTerminationReason.COMPLETED),
        (AgentPhaseExitReason.NORMAL, AgentPhaseTerminationReason.TIMEOUT),
    ),
)
def test_attempt_record_requires_deadline_exit_and_timeout_result_to_agree(
    exit_reason: AgentPhaseExitReason,
    termination_reason: AgentPhaseTerminationReason,
) -> None:
    with pytest.raises(ValueError, match="deadline exit and timeout termination"):
        attempt_record(exit_reason=exit_reason, termination_reason=termination_reason)


@pytest.mark.parametrize(
    ("started_monotonic", "ended_monotonic"),
    ((9.0, 10.0), (11.0, 12.5)),
)
def test_agent_process_transcript_must_stay_inside_its_evidence_segment(
    started_monotonic: float, ended_monotonic: float
) -> None:
    transcript = AgentProcessTranscriptEntry(
        sequence_number=1,
        arguments=("agent",),
        working_directory=PurePosixPath("."),
        started_monotonic=started_monotonic,
        ended_monotonic=ended_monotonic,
        exit_code=0,
        stdout="",
        stderr="",
    )

    with pytest.raises(ValueError, match="evidence segment"):
        phase_evidence_with_transcript((transcript,))


def test_agent_process_transcript_sequence_must_be_contiguous_from_one() -> None:
    transcript = AgentProcessTranscriptEntry(
        sequence_number=2,
        arguments=("agent",),
        working_directory=PurePosixPath("."),
        started_monotonic=10,
        ended_monotonic=11,
        exit_code=0,
        stdout="",
        stderr="",
    )

    with pytest.raises(ValueError, match="sequence must be contiguous"):
        phase_evidence_with_transcript((transcript,))


@pytest.mark.parametrize(
    ("termination_reason", "error_kind"),
    (
        (AgentPhaseTerminationReason.ERROR, None),
        (AgentPhaseTerminationReason.COMPLETED, AgentPhaseErrorKind.PARSER),
        (AgentPhaseTerminationReason.TIMEOUT, AgentPhaseErrorKind.TRANSPORT),
    ),
)
def test_agent_phase_result_requires_error_details_exactly_for_error_termination(
    termination_reason: AgentPhaseTerminationReason,
    error_kind: AgentPhaseErrorKind | None,
) -> None:
    with pytest.raises(ValueError, match="error_kind"):
        AgentPhaseResult(
            agent_session_id="session-1",
            attempt_id="attempt-1",
            termination_reason=termination_reason,
            error_kind=error_kind,
        )


@pytest.mark.parametrize(
    ("overrides", "expected_error"),
    (
        ({"termination_reason": "completed"}, "termination_reason"),
        (
            {
                "termination_reason": AgentPhaseTerminationReason.ERROR,
                "error_kind": "parser",
            },
            "error_kind",
        ),
        ({"model_turn_count": True}, "model_turn_count"),
        ({"model_turn_count": 1.5}, "model_turn_count"),
        ({"tool_action_count": True}, "tool_action_count"),
        ({"tool_action_count": 1.5}, "tool_action_count"),
    ),
)
def test_agent_phase_result_requires_exact_typed_values(
    overrides: dict[str, object],
    expected_error: str,
) -> None:
    values: dict[str, object] = {
        "agent_session_id": "session-1",
        "attempt_id": "attempt-1",
        "termination_reason": AgentPhaseTerminationReason.COMPLETED,
        "model_turn_count": 0,
        "tool_action_count": 0,
        "error_kind": None,
    }
    values.update(overrides)

    with pytest.raises(ValueError, match=expected_error):
        AgentPhaseResult(**values)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("overrides", "expected_error"),
    (
        ({"benchmark_run_id": ""}, "benchmark_run_id"),
        ({"benchmark_run_id": 1}, "benchmark_run_id"),
        ({"scenario_id": ""}, "scenario_id"),
        ({"coding_task_id": ""}, "coding_task_id"),
        ({"task_position": 0}, "task_position"),
        ({"task_position": True}, "task_position"),
        ({"initial_input": ""}, "initial_input"),
        ({"initial_input": 1}, "initial_input"),
    ),
)
def test_start_coding_task_session_request_requires_complete_identity(
    overrides: dict[str, object], expected_error: str
) -> None:
    values: dict[str, object] = {
        "benchmark_run_id": "run-1",
        "scenario_id": "scenario-1",
        "coding_task_id": "task-1",
        "task_position": 1,
        "initial_input": "Fix the task",
    }
    values.update(overrides)

    with pytest.raises(ValueError, match=expected_error):
        StartCodingTaskSessionRequest(**values)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "capabilities",
    (
        set(),
        frozenset({"instructions"}),
    ),
)
def test_start_coding_task_session_request_requires_typed_frozen_capabilities(
    capabilities: object,
) -> None:
    with pytest.raises(ValueError, match="agent_capabilities"):
        StartCodingTaskSessionRequest(
            benchmark_run_id="run-1",
            scenario_id="scenario-1",
            coding_task_id="task-1",
            task_position=1,
            initial_input="Fix the task",
            agent_capabilities=capabilities,  # type: ignore[arg-type]
        )

    assert StartCodingTaskSessionRequest(
        benchmark_run_id="run-1",
        scenario_id="scenario-1",
        coding_task_id="task-1",
        task_position=1,
        initial_input="Fix the task",
        agent_capabilities=frozenset({AgentCapability.INSTRUCTIONS}),
    ).agent_capabilities == frozenset({AgentCapability.INSTRUCTIONS})


@pytest.mark.parametrize(
    ("field_name", "invalid_value"),
    (
        ("task_position", 1.0),
        ("attempt_number", 1.0),
        ("attempt_id", 1),
        ("policy_resolution_id", 1),
    ),
)
def test_attempt_record_requires_exact_identity_types(
    field_name: str,
    invalid_value: object,
) -> None:
    with pytest.raises(ValueError, match=field_name):
        replace(attempt_record(), **{field_name: invalid_value})


def test_finalize_request_and_session_summary_require_nonempty_identity() -> None:
    with pytest.raises(ValueError, match="coding_task_id"):
        FinalizeCodingTaskSessionRequest("")

    with pytest.raises(ValueError, match="coding_task_id"):
        FinalizeCodingTaskSessionRequest(1)  # type: ignore[arg-type]

    with pytest.raises(ValueError, match="agent_session_id"):
        CodingTaskSessionSummary("", "task-1", True, 0)

    with pytest.raises(ValueError, match="coding_task_id"):
        CodingTaskSessionSummary("session-1", "", True, 0)


@pytest.mark.parametrize(
    ("overrides", "expected_error"),
    (
        ({"attempt_id": 1}, "attempt_id"),
        ({"input_text": 1}, "input_text"),
        ({"attempt_policy": "policy"}, "attempt_policy"),
        ({"public_feedback": "feedback"}, "public_feedback"),
    ),
)
def test_agent_phase_request_requires_exact_transport_types(
    overrides: dict[str, object], expected_error: str
) -> None:
    values: dict[str, object] = {
        "attempt_id": "attempt-1",
        "input_text": "Fix the task",
        "attempt_policy": AttemptPolicy(),
        "public_feedback": None,
    }
    values.update(overrides)

    with pytest.raises(ValueError, match=expected_error):
        AgentPhaseRequest(**values)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "build",
    (
        lambda: AgentProcessResult(True, "", ""),
        lambda: AgentProcessResult(0, [], ""),  # type: ignore[arg-type]
        lambda: AgentProcessResult(0, "", 7),  # type: ignore[arg-type]
    ),
)
def test_agent_process_result_requires_exact_transport_types(build) -> None:
    with pytest.raises(ValueError):
        build()


def test_regression_timeline_requires_every_unrecovered_attempt_regression_to_remain_open() -> None:
    regression = BehaviorRegression(
        regression_id="attempt-regression",
        task_position=1,
        guard_id="stable-guard",
        visibility=GuardVisibility.VISIBLE,
        kind=RegressionKind.NEW_ATTEMPT,
        before_snapshot_id="task-entry",
        after_snapshot_id="attempt-1",
        introduced_at_attempt=1,
    )

    with pytest.raises(ValueError, match="exactly the unrecovered"):
        RegressionTimeline(
            regressions=(regression,),
            recoveries=(),
            open_regression_ids=frozenset(),
            coverage_incomplete_guard_ids=frozenset(),
        )
