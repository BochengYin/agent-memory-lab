"""Manifest-gated experiment scoring for evaluation-driven learning."""

from __future__ import annotations

import hashlib
from collections import defaultdict
from dataclasses import dataclass
from math import isfinite

from agent_memory_lab.experiment_orchestrator.learning_evaluation import (
    LearningSequenceFinished,
    LearningSequencePartial,
    LearningSequenceResult,
    LearningSignalObservation,
    LearningTaskVerdict,
    summarize_learning_sequence,
)
from agent_memory_lab.experiment_orchestrator.learning_manifest import (
    LearningProtocolManifest,
    LearningScheduleScope,
    encode_learning_protocol_manifest,
)
from agent_memory_lab.models.learning_evidence import MeasuredTiming, NotRunTiming, ReusedTiming
from agent_memory_lab.models.learning_validation import (
    require_lowercase_sha256,
    require_positive_integer,
)
from agent_memory_lab.models.memory import validate_stable_identifier


@dataclass(frozen=True)
class LearningMethodPerformance:
    coding_agent_id: str
    variant_id: str
    mechanism_id: str
    run_count: int
    completed_position_count: int
    solved_position_count: int
    unsolved_position_count: int
    first_attempt_solved_count: int
    repaired_after_feedback_count: int
    infrastructure_failure_count: int
    diagnostic_attempt_count: int
    fresh_evaluation_count: int
    reused_evaluation_count: int
    capture_attempt_count: int
    memory_written_count: int
    captured_signal_count: int
    n_plus_1_observation_count: int
    recalled_at_next_position_count: int
    applied_at_next_position_count: int
    diagnostic_agent_seconds: float
    measured_evaluation_seconds: float
    measured_feedback_projection_seconds: float
    reused_feedback_projection_count: int
    feedback_projection_not_run_count: int
    capture_seconds: float
    capture_not_run_count: int
    position_close_seconds: float

    def __post_init__(self) -> None:
        for name in ("coding_agent_id", "variant_id", "mechanism_id"):
            validate_stable_identifier(name, getattr(self, name))
        require_positive_integer("run_count", self.run_count)
        count_fields = (
            "completed_position_count",
            "solved_position_count",
            "unsolved_position_count",
            "first_attempt_solved_count",
            "repaired_after_feedback_count",
            "infrastructure_failure_count",
            "diagnostic_attempt_count",
            "fresh_evaluation_count",
            "reused_evaluation_count",
            "capture_attempt_count",
            "memory_written_count",
            "captured_signal_count",
            "n_plus_1_observation_count",
            "recalled_at_next_position_count",
            "applied_at_next_position_count",
            "reused_feedback_projection_count",
            "feedback_projection_not_run_count",
            "capture_not_run_count",
        )
        for name in count_fields:
            value = getattr(self, name)
            if type(value) is not int or value < 0:
                raise ValueError(f"{name} must be a non-negative int")
        if (
            self.solved_position_count + self.unsolved_position_count
            != self.completed_position_count
        ):
            raise ValueError("position verdict counts must cover completed positions")
        if (
            self.fresh_evaluation_count + self.reused_evaluation_count
            != self.diagnostic_attempt_count
        ):
            raise ValueError("evaluation mode counts must cover diagnostic Attempts")
        if self.capture_attempt_count + self.capture_not_run_count != (
            self.completed_position_count
        ):
            raise ValueError("capture timing counts must cover completed positions")
        if not (
            self.captured_signal_count
            == self.memory_written_count
            <= self.capture_attempt_count
        ):
            raise ValueError("captured signal counts drifted from observed memory writes")
        if not (
            self.applied_at_next_position_count
            <= self.recalled_at_next_position_count
            <= self.n_plus_1_observation_count
            <= self.captured_signal_count
        ):
            raise ValueError("N+1 observation counts are inconsistent")
        if self.infrastructure_failure_count != 0:
            raise ValueError("completed method performance cannot contain infrastructure failure")
        for name in (
            "diagnostic_agent_seconds",
            "measured_evaluation_seconds",
            "measured_feedback_projection_seconds",
            "capture_seconds",
            "position_close_seconds",
        ):
            value = getattr(self, name)
            if type(value) not in (int, float) or not isfinite(value) or value < 0:
                raise ValueError(f"{name} must be a finite non-negative duration")


@dataclass(frozen=True)
class LearningExperimentReport:
    manifest_sha256: str
    completed_run_count: int
    method_groups: tuple[LearningMethodPerformance, ...]
    schedule_scope: LearningScheduleScope
    protocol_complete: bool = True
    formal_score_allowed: bool = False

    def __post_init__(self) -> None:
        require_lowercase_sha256("manifest_sha256", self.manifest_sha256)
        require_positive_integer("completed_run_count", self.completed_run_count)
        if type(self.method_groups) is not tuple or not self.method_groups or any(
            type(group) is not LearningMethodPerformance for group in self.method_groups
        ):
            raise ValueError(
                "method_groups must contain LearningMethodPerformance values"
            )
        group_keys = tuple(
            (group.coding_agent_id, group.variant_id, group.mechanism_id)
            for group in self.method_groups
        )
        if len(group_keys) != len(set(group_keys)):
            raise ValueError("method_groups must have unique method identities")
        if sum(group.run_count for group in self.method_groups) != self.completed_run_count:
            raise ValueError("completed run count drifted from method_groups")
        if type(self.schedule_scope) is not LearningScheduleScope:
            raise ValueError("schedule_scope must be a LearningScheduleScope")
        if self.protocol_complete is not True:
            raise ValueError("learning experiment report must be protocol-complete")
        if self.formal_score_allowed is not False:
            raise ValueError("learning experiment report cannot allow a formal score")


def summarize_learning_experiment(
    manifest: LearningProtocolManifest,
    results: tuple[LearningSequenceResult, ...],
) -> LearningExperimentReport:
    """Summarize an exact complete cover without claiming formal admission."""

    if type(manifest) is not LearningProtocolManifest:
        raise TypeError("manifest must be a LearningProtocolManifest")
    if type(results) is not tuple or any(
        type(result) not in (LearningSequenceFinished, LearningSequencePartial)
        for result in results
    ):
        raise TypeError("results must contain exact learning sequence result values")
    if any(type(result) is not LearningSequenceFinished for result in results):
        raise ValueError("learning summary requires complete manifest-bound runs")

    result_ids = tuple(result.run_id for result in results)
    if len(result_ids) != len(set(result_ids)):
        raise ValueError("duplicate learning run result")
    expected_ids = tuple(run.run_id for run in manifest.runs)
    if set(result_ids) != set(expected_ids) or len(result_ids) != len(expected_ids):
        raise ValueError("learning results must exactly cover manifest runs")
    by_id = {result.run_id: result for result in results}
    ordered = tuple(by_id[run_id] for run_id in expected_ids)
    for run_plan, result in zip(manifest.runs, ordered, strict=True):
        summarize_learning_sequence(run_plan, result)

    grouped: dict[tuple[str, str, str], list[LearningSequenceFinished]] = defaultdict(list)
    group_order: list[tuple[str, str, str]] = []
    for run_plan, result in zip(manifest.runs, ordered, strict=True):
        key = (
            run_plan.coding_agent_id,
            run_plan.variant_id,
            run_plan.mechanism_id,
        )
        if key not in grouped:
            group_order.append(key)
        grouped[key].append(result)

    return LearningExperimentReport(
        manifest_sha256=hashlib.sha256(
            encode_learning_protocol_manifest(manifest)
        ).hexdigest(),
        completed_run_count=len(ordered),
        method_groups=tuple(
            _aggregate_method_group(key, tuple(grouped[key])) for key in group_order
        ),
        schedule_scope=manifest.schedule_scope,
        protocol_complete=True,
        formal_score_allowed=False,
    )


def score_learning_experiment(
    manifest: LearningProtocolManifest,
    results: tuple[LearningSequenceResult, ...],
) -> None:
    """Fail closed until fresh exact authorization and live admission exist."""

    del results
    if type(manifest) is not LearningProtocolManifest:
        raise TypeError("manifest must be a LearningProtocolManifest")
    raise ValueError(
        "formal learning score requires fresh exact authorization and verified live admission"
    )


def _aggregate_method_group(
    key: tuple[str, str, str],
    runs: tuple[LearningSequenceFinished, ...],
) -> LearningMethodPerformance:
    positions = tuple(position for run in runs for position in run.positions)
    attempts = tuple(attempt for position in positions for attempt in position.attempts)
    traces = tuple(trace for run in runs for trace in run.learning_traces)
    captures = tuple(
        position.capture for position in positions if position.capture is not None
    )
    solved = tuple(
        position for position in positions if position.verdict is LearningTaskVerdict.SOLVED
    )
    return LearningMethodPerformance(
        coding_agent_id=key[0],
        variant_id=key[1],
        mechanism_id=key[2],
        run_count=len(runs),
        completed_position_count=len(positions),
        solved_position_count=len(solved),
        unsolved_position_count=len(positions) - len(solved),
        first_attempt_solved_count=sum(
            position.first_green_attempt == 1 for position in solved
        ),
        repaired_after_feedback_count=sum(
            position.first_green_attempt is not None
            and position.first_green_attempt > 1
            for position in solved
        ),
        infrastructure_failure_count=0,
        diagnostic_attempt_count=len(attempts),
        fresh_evaluation_count=sum(attempt.evaluation is not None for attempt in attempts),
        reused_evaluation_count=sum(
            attempt.evaluation_reuse is not None for attempt in attempts
        ),
        capture_attempt_count=len(captures),
        memory_written_count=sum(capture.memory_write_observed for capture in captures),
        captured_signal_count=sum(
            capture.memory_write_observed for capture in captures
        ),
        n_plus_1_observation_count=sum(
            trace.observed_task_position is not None for trace in traces
        ),
        recalled_at_next_position_count=sum(
            trace.recalled_at_next_position is LearningSignalObservation.OBSERVED
            for trace in traces
        ),
        applied_at_next_position_count=sum(
            trace.applied_at_next_position is LearningSignalObservation.OBSERVED
            for trace in traces
        ),
        diagnostic_agent_seconds=sum(
            attempt.candidate.timing.duration_seconds for attempt in attempts
        ),
        measured_evaluation_seconds=sum(
            attempt.evaluation.timing.duration_seconds
            for attempt in attempts
            if attempt.evaluation is not None
        ),
        measured_feedback_projection_seconds=sum(
            attempt.feedback_projection_timing.duration_seconds
            for attempt in attempts
            if type(attempt.feedback_projection_timing) is MeasuredTiming
        ),
        reused_feedback_projection_count=sum(
            type(attempt.feedback_projection_timing) is ReusedTiming
            for attempt in attempts
        ),
        feedback_projection_not_run_count=sum(
            type(attempt.feedback_projection_timing) is NotRunTiming
            for attempt in attempts
        ),
        capture_seconds=sum(capture.timing.duration_seconds for capture in captures),
        capture_not_run_count=sum(
            type(position.capture_timing) is NotRunTiming for position in positions
        ),
        position_close_seconds=sum(
            position.close_evidence.timing.duration_seconds for position in positions
        ),
    )
