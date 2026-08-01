from dataclasses import replace

import pytest

from agent_memory_lab.execution.learning_liveness import (
    AgentPhaseLivenessController,
    AgentPhaseStopEvidence,
    AgentPhaseStopReason,
    TrustedProgressEvent,
    TrustedProgressKind,
)


def test_no_progress_timeout_fires_at_600_seconds_before_absolute_1200() -> None:
    controller = AgentPhaseLivenessController(
        started_monotonic=100.0,
        absolute_timeout_seconds=1200,
        no_progress_timeout_seconds=600,
    )

    assert controller.stop_evidence(now_monotonic=699.999) is None
    stopped = controller.stop_evidence(now_monotonic=700.0)

    assert stopped is not None
    assert stopped.reason is AgentPhaseStopReason.NO_PROGRESS_TIMEOUT
    assert stopped.stopped_monotonic == 700.0
    assert stopped.last_trusted_progress_monotonic == 100.0


def test_only_typed_sequenced_control_plane_progress_resets_inactivity() -> None:
    controller = AgentPhaseLivenessController(
        started_monotonic=0.0,
        absolute_timeout_seconds=1200,
        no_progress_timeout_seconds=600,
    )
    controller.observe(
        TrustedProgressEvent(
            sequence_number=1,
            observed_monotonic=500.0,
            kind=TrustedProgressKind.MODEL_RESPONSE_COMPLETED,
        )
    )

    assert controller.stop_evidence(now_monotonic=1099.999) is None
    stopped = controller.stop_evidence(now_monotonic=1100.0)
    assert stopped is not None
    assert stopped.reason is AgentPhaseStopReason.NO_PROGRESS_TIMEOUT
    assert stopped.last_trusted_progress_sequence_number == 1
    assert stopped.last_trusted_progress_kind is TrustedProgressKind.MODEL_RESPONSE_COMPLETED


def test_duplicate_out_of_order_and_future_progress_events_fail_closed() -> None:
    controller = AgentPhaseLivenessController(
        started_monotonic=0.0,
        absolute_timeout_seconds=1200,
        no_progress_timeout_seconds=600,
    )
    controller.observe(
        TrustedProgressEvent(
            1,
            10.0,
            TrustedProgressKind.AUTHORITATIVE_TOOL_ACTION_COMPLETED,
        )
    )

    with pytest.raises(ValueError, match="sequence"):
        controller.observe(
            TrustedProgressEvent(
                1,
                11.0,
                TrustedProgressKind.MODEL_RESPONSE_COMPLETED,
            )
        )
    with pytest.raises(ValueError, match="monotonic"):
        controller.observe(
            TrustedProgressEvent(
                2,
                9.0,
                TrustedProgressKind.MODEL_RESPONSE_COMPLETED,
            )
        )


def test_absolute_timeout_has_deterministic_priority_when_deadlines_coincide() -> None:
    controller = AgentPhaseLivenessController(
        started_monotonic=5.0,
        absolute_timeout_seconds=600,
        no_progress_timeout_seconds=600,
    )

    stopped = controller.stop_evidence(now_monotonic=605.0)

    assert stopped is not None
    assert stopped.reason is AgentPhaseStopReason.ABSOLUTE_TIMEOUT


def test_delayed_poll_attributes_the_stop_to_the_earliest_crossed_deadline() -> None:
    controller = AgentPhaseLivenessController(
        started_monotonic=0.0,
        absolute_timeout_seconds=1200,
        no_progress_timeout_seconds=600,
    )

    stopped = controller.stop_evidence(now_monotonic=1300.0)

    assert stopped is not None
    assert stopped.reason is AgentPhaseStopReason.NO_PROGRESS_TIMEOUT


def test_arbitrary_stream_bytes_are_not_a_progress_api() -> None:
    assert not hasattr(AgentPhaseLivenessController, "observe_stdout")
    assert not hasattr(AgentPhaseLivenessController, "heartbeat")


def test_stop_observation_cannot_precede_the_last_trusted_progress_event() -> None:
    controller = AgentPhaseLivenessController(
        started_monotonic=0.0,
        absolute_timeout_seconds=1200,
        no_progress_timeout_seconds=600,
    )
    controller.observe(
        TrustedProgressEvent(
            1,
            500.0,
            TrustedProgressKind.MODEL_RESPONSE_COMPLETED,
        )
    )

    with pytest.raises(ValueError, match="last trusted progress"):
        controller.stop_evidence(now_monotonic=100.0)


def test_stop_evidence_rejects_forged_deadlines_reason_and_progress_state() -> None:
    valid = AgentPhaseLivenessController(
        started_monotonic=0.0,
        absolute_timeout_seconds=1200,
        no_progress_timeout_seconds=600,
    ).stop_evidence(now_monotonic=600.0)
    assert type(valid) is AgentPhaseStopEvidence

    invalid_changes = (
        {"absolute_deadline_monotonic": 1201.0},
        {"inactivity_deadline_monotonic": 601.0},
        {"stopped_monotonic": 599.0},
        {"reason": AgentPhaseStopReason.ABSOLUTE_TIMEOUT},
        {"last_trusted_progress_monotonic": 1.0},
    )
    for changes in invalid_changes:
        with pytest.raises(ValueError):
            replace(valid, **changes)
