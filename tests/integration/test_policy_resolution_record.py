import json
from pathlib import Path

import pytest

from agent_memory_lab.models.feedback import FeedbackPolicy
from agent_memory_lab.models.lifecycle import (
    DeadlinePolicyField,
    LifecyclePhaseEvidence,
    LifecycleTerminationReason,
)
from agent_memory_lab.models.outcomes import IncidentActor
from agent_memory_lab.models.policies import (
    AttemptPolicy,
    PhaseDeadlinePolicy,
    PolicySource,
    ResolvedPolicies,
)
from agent_memory_lab.models.run_records import PolicyResolutionRecord
from agent_memory_lab.run_records.recorder import PositionJournalStateError, RunRecorder


def resolved_policies(*, overridden: bool = False) -> ResolvedPolicies:
    suite_attempt_policy = AttemptPolicy()
    suite_deadline_policy = PhaseDeadlinePolicy(2, 3, 4, 10, 2, 5, 6, 7)
    return ResolvedPolicies(
        attempt_policy=(
            AttemptPolicy(max_attempts_per_coding_task=2, agent_phase_timeout_seconds=5)
            if overridden
            else suite_attempt_policy
        ),
        phase_deadline_policy=suite_deadline_policy,
        feedback_policy=FeedbackPolicy.SANITIZED_FAILURE_FEEDBACK,
        suite_attempt_policy=suite_attempt_policy,
        suite_phase_deadline_policy=suite_deadline_policy,
        source=(PolicySource.EXPLICIT_OVERRIDE if overridden else PolicySource.SUITE_CANONICAL),
        canonical=not overridden,
        comparative=not overridden,
    )


def policy_record(*, overridden: bool = False) -> PolicyResolutionRecord:
    return PolicyResolutionRecord(
        policy_resolution_id="run-1:policy-resolution",
        policies=resolved_policies(overridden=overridden),
    )


def setup_phase_evidence(**changes: object) -> LifecyclePhaseEvidence:
    values: dict[str, object] = {
        "evidence_id": "run-1:task-1:setup:evidence",
        "phase_instance_id": "run-1:task-1:setup",
        "task_position": 1,
        "policy_resolution_id": "run-1:policy-resolution",
        "policy_source": PolicySource.SUITE_CANONICAL,
        "policy_field": DeadlinePolicyField.MEMORY_SETUP,
        "resolved_timeout_seconds": 3,
        "started_monotonic": 10.0,
        "deadline_monotonic": 13.0,
        "ended_monotonic": 11.0,
        "actual_duration_seconds": 1.0,
        "termination_reason": LifecycleTerminationReason.COMPLETED,
        "attribution": None,
    }
    values.update(changes)
    return LifecyclePhaseEvidence(**values)  # type: ignore[arg-type]


def test_run_recorder_requires_policy_resolution_before_reaching_a_position(
    tmp_path: Path,
) -> None:
    recorder = RunRecorder(tmp_path / "records")

    with pytest.raises(PositionJournalStateError, match="PolicyResolutionRecord"):
        recorder.open_position(1)


def test_run_recorder_allows_exactly_one_policy_resolution_record(tmp_path: Path) -> None:
    recorder = RunRecorder(tmp_path / "records")
    recorder.record_policy_resolution(policy_record())

    with pytest.raises(RuntimeError, match="already recorded"):
        recorder.record_policy_resolution(policy_record(overridden=True))


def test_policy_resolution_record_cannot_follow_position_reached(tmp_path: Path) -> None:
    recorder = RunRecorder(tmp_path / "records")
    recorder.record_policy_resolution(policy_record())
    recorder.open_position(1)

    with pytest.raises(PositionJournalStateError, match="cannot follow PositionReached"):
        recorder.record_policy_resolution(policy_record(overridden=True))


def test_position_journal_appends_policy_linked_lifecycle_evidence(tmp_path: Path) -> None:
    recorder = RunRecorder(tmp_path / "records")
    recorder.record_policy_resolution(policy_record())
    position = recorder.open_position(1)

    position.record_lifecycle_phase(setup_phase_evidence())

    assert [envelope.payload_type for envelope in recorder.envelopes] == [
        "PolicyResolutionRecord",
        "PositionReached",
        "LifecyclePhaseEvidence",
    ]


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"task_position": 2}, "position"),
        ({"policy_resolution_id": "other-policy"}, "policy resolution"),
        ({"policy_source": PolicySource.EXPLICIT_OVERRIDE}, "policy source"),
        (
            {
                "resolved_timeout_seconds": 4,
                "deadline_monotonic": 14.0,
            },
            "memory_setup_timeout_seconds",
        ),
    ],
)
def test_position_journal_rejects_lifecycle_evidence_outside_the_resolved_run_contract(
    tmp_path: Path,
    changes: dict[str, object],
    message: str,
) -> None:
    recorder = RunRecorder(tmp_path / "records")
    recorder.record_policy_resolution(policy_record())
    position = recorder.open_position(1)

    with pytest.raises(PositionJournalStateError, match=message):
        position.record_lifecycle_phase(setup_phase_evidence(**changes))

    assert len(recorder.envelopes) == 2


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        (
            {
                "phase_instance_id": "run-1:task-1:setup-2",
                "started_monotonic": 20.0,
                "deadline_monotonic": 23.0,
                "ended_monotonic": 21.0,
            },
            "evidence id",
        ),
        (
            {
                "evidence_id": "run-1:task-1:setup:evidence-2",
                "started_monotonic": 20.0,
                "deadline_monotonic": 23.0,
                "ended_monotonic": 21.0,
            },
            "phase instance id",
        ),
    ],
)
def test_run_recorder_rejects_duplicate_lifecycle_evidence_identity(
    tmp_path: Path,
    changes: dict[str, object],
    message: str,
) -> None:
    recorder = RunRecorder(tmp_path / "records")
    recorder.record_policy_resolution(policy_record())
    position = recorder.open_position(1)
    position.record_lifecycle_phase(setup_phase_evidence())

    with pytest.raises(PositionJournalStateError, match=message):
        position.record_lifecycle_phase(setup_phase_evidence(**changes))

    assert len(recorder.envelopes) == 3


def test_lifecycle_failure_evidence_can_be_sealed_before_a_terminal_event(
    tmp_path: Path,
) -> None:
    recorder = RunRecorder(tmp_path / "records")
    recorder.record_policy_resolution(policy_record())
    position = recorder.open_position(1)

    position.record_lifecycle_phase(
        setup_phase_evidence(
            ended_monotonic=13.0,
            actual_duration_seconds=3.0,
            termination_reason=LifecycleTerminationReason.DEADLINE,
            attribution=IncidentActor.MECHANISM,
        )
    )

    assert recorder.envelopes[-1].payload.termination_reason is (
        LifecycleTerminationReason.DEADLINE
    )


@pytest.mark.parametrize(
    ("overridden", "expected_source", "expected_canonical"),
    [
        (False, "suite_canonical", True),
        (True, "explicit_override", False),
    ],
)
def test_policy_resolution_record_persists_resolved_and_suite_values(
    tmp_path: Path,
    overridden: bool,
    expected_source: str,
    expected_canonical: bool,
) -> None:
    recorder = RunRecorder(tmp_path / f"records-{expected_source}")
    recorder.record_policy_resolution(policy_record(overridden=overridden))

    persisted = json.loads((recorder.root / "records.jsonl").read_text(encoding="utf-8").strip())
    payload = persisted["payload"]

    assert persisted["payload_type"] == "PolicyResolutionRecord"
    assert payload["policy_resolution_id"] == "run-1:policy-resolution"
    assert payload["policies"]["source"] == expected_source
    assert payload["policies"]["canonical"] is expected_canonical
    assert payload["policies"]["comparative"] is expected_canonical
    assert payload["policies"]["attempt_policy"]["agent_phase_timeout_seconds"] == (
        5 if overridden else 7200
    )
    assert payload["policies"]["suite_attempt_policy"]["agent_phase_timeout_seconds"] == 7200
