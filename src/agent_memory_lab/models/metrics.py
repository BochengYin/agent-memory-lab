"""Typed sealed-run evidence and aggregate metric results."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from enum import Enum
from math import isfinite

from agent_memory_lab.models.audit import MemoryAuditVerdict
from agent_memory_lab.models.benchmark import CodeStatePolicy, GuardVisibility
from agent_memory_lab.models.experiment import VariantRole
from agent_memory_lab.models.memory import validate_stable_identifier
from agent_memory_lab.models.outcomes import (
    BenchmarkRunDisposition,
    BenchmarkRunIncident,
    BenchmarkRunOutcome,
    CodingTaskResult,
    EffectiveBenchmarkRunOutcome,
    EffectiveCodingTaskResult,
    RunAbort,
)
from agent_memory_lab.models.policies import PolicySource


def _validate_sha256(name: str, value: str) -> None:
    if len(value) != 64 or any(character not in "0123456789abcdef" for character in value):
        raise ValueError(f"{name} must be a lowercase SHA-256 digest")


def _validate_positive(name: str, value: int) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{name} must be a positive integer")


@dataclass(frozen=True)
class BenchmarkRunIdentity:
    run_id: str
    plan_id: str
    suite_id: str
    suite_version: str
    suite_content_sha256: str
    scenario_id: str
    scenario_content_sha256: str
    coding_agent_id: str
    variant_id: str
    mechanism_id: str
    block_id: str
    repetition: int
    planned_ordinal: int
    scenario_task_count: int

    def __post_init__(self) -> None:
        for name in (
            "run_id",
            "plan_id",
            "suite_id",
            "suite_version",
            "scenario_id",
            "coding_agent_id",
            "variant_id",
            "mechanism_id",
            "block_id",
        ):
            validate_stable_identifier(name, getattr(self, name))
        _validate_sha256("suite_content_sha256", self.suite_content_sha256)
        _validate_sha256("scenario_content_sha256", self.scenario_content_sha256)
        _validate_positive("repetition", self.repetition)
        _validate_positive("planned_ordinal", self.planned_ordinal)
        _validate_positive("scenario_task_count", self.scenario_task_count)


@dataclass(frozen=True)
class RunPositionMarkers:
    """Sealed marker evidence; reached positions come only from PositionReached."""

    reached_positions: tuple[int, ...]
    sealed_positions: tuple[int, ...]

    def __post_init__(self) -> None:
        for name, positions in (
            ("reached_positions", self.reached_positions),
            ("sealed_positions", self.sealed_positions),
        ):
            if type(positions) is not tuple or any(
                isinstance(position, bool) or not isinstance(position, int) or position <= 0
                for position in positions
            ):
                raise ValueError(f"{name} must be a tuple of positive integers")
            if positions != tuple(range(1, len(positions) + 1)):
                raise ValueError(f"{name} must be a consecutive prefix from position one")
        if self.sealed_positions != self.reached_positions:
            raise ValueError("a sealed run summary requires every reached position to be sealed")

    def reached(self, task_position: int) -> bool:
        return task_position in self.reached_positions


class RegressionComparisonKind(str, Enum):
    SETUP = "setup"
    ATTEMPT = "attempt"


class RegressionEpisodeOutcome(str, Enum):
    RECOVERED = "recovered"
    PERSISTENT = "persistent"
    RECOVERY_UNKNOWN = "recovery_unknown"
    RESET_BOUNDARY = "reset_boundary"
    GUARD_RETIRED = "guard_retired"


@dataclass(frozen=True)
class RegressionEpisodeEvidence:
    """One sealed candidate regression episode and its terminal run state."""

    episode_id: str
    visibility: GuardVisibility
    outcome: RegressionEpisodeOutcome
    recovery_attempts: int | None

    def __post_init__(self) -> None:
        if not isinstance(self.episode_id, str) or not self.episode_id:
            raise ValueError("episode_id must be a non-empty string")
        if type(self.visibility) is not GuardVisibility:
            raise ValueError("visibility must be a GuardVisibility")
        if type(self.outcome) is not RegressionEpisodeOutcome:
            raise ValueError("outcome must be a RegressionEpisodeOutcome")
        if self.outcome is RegressionEpisodeOutcome.RECOVERED:
            if (
                isinstance(self.recovery_attempts, bool)
                or not isinstance(self.recovery_attempts, int)
                or self.recovery_attempts < 0
            ):
                raise ValueError("a recovered episode requires non-negative recovery_attempts")
        elif self.recovery_attempts is not None:
            raise ValueError("only a recovered episode can record recovery_attempts")


@dataclass(frozen=True)
class RegressionComparisonEvidence:
    kind: RegressionComparisonKind
    task_position: int
    attempt_number: int | None
    required_partitions: frozenset[GuardVisibility]
    comparable_partitions: frozenset[GuardVisibility]
    introduced_partitions: frozenset[GuardVisibility]

    def __post_init__(self) -> None:
        if type(self.kind) is not RegressionComparisonKind:
            raise ValueError("kind must be a RegressionComparisonKind")
        _validate_positive("task_position", self.task_position)
        if self.kind is RegressionComparisonKind.SETUP:
            if self.attempt_number is not None:
                raise ValueError("setup comparison cannot have an Attempt number")
        else:
            if self.attempt_number is None:
                raise ValueError("Attempt comparison requires an Attempt number")
            _validate_positive("attempt_number", self.attempt_number)
        for name in (
            "required_partitions",
            "comparable_partitions",
            "introduced_partitions",
        ):
            partitions = getattr(self, name)
            if type(partitions) is not frozenset or any(
                type(partition) is not GuardVisibility for partition in partitions
            ):
                raise ValueError(f"{name} must contain GuardVisibility values")
        if not self.required_partitions:
            raise ValueError("required_partitions must not be empty")
        if not self.comparable_partitions.issubset(self.required_partitions):
            raise ValueError("comparable partitions must be required")
        if not self.introduced_partitions.issubset(self.comparable_partitions):
            raise ValueError("introduced partitions must be comparable")

    @property
    def fully_comparable(self) -> bool:
        return self.comparable_partitions == self.required_partitions


@dataclass(frozen=True)
class RunRegressionEvidence:
    """Source-separated comparison evidence derived from sealed snapshots."""

    comparisons: tuple[RegressionComparisonEvidence, ...]
    coverage_incomplete_guard_ids: tuple[str, ...]
    persistent_visible_count: int
    persistent_hidden_count: int
    episodes: tuple[RegressionEpisodeEvidence, ...] = ()

    @classmethod
    def empty(cls) -> RunRegressionEvidence:
        return cls((), (), 0, 0)

    def __post_init__(self) -> None:
        if type(self.comparisons) is not tuple or any(
            type(comparison) is not RegressionComparisonEvidence for comparison in self.comparisons
        ):
            raise ValueError("comparisons must contain RegressionComparisonEvidence values")
        if type(self.coverage_incomplete_guard_ids) is not tuple or any(
            not isinstance(guard_id, str) or not guard_id
            for guard_id in self.coverage_incomplete_guard_ids
        ):
            raise ValueError("coverage_incomplete_guard_ids must contain guard ids")
        if self.coverage_incomplete_guard_ids != tuple(
            sorted(set(self.coverage_incomplete_guard_ids))
        ):
            raise ValueError("coverage-incomplete guard ids must be sorted and unique")
        for name in ("persistent_visible_count", "persistent_hidden_count"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"{name} must be a non-negative integer")
        if type(self.episodes) is not tuple or any(
            type(episode) is not RegressionEpisodeEvidence for episode in self.episodes
        ):
            raise ValueError("episodes must contain RegressionEpisodeEvidence values")
        episode_ids = tuple(episode.episode_id for episode in self.episodes)
        if len(episode_ids) != len(set(episode_ids)):
            raise ValueError("regression episode ids must be unique")

    @property
    def coverage_incomplete(self) -> bool:
        return (
            not self.comparisons
            or bool(self.coverage_incomplete_guard_ids)
            or any(not comparison.fully_comparable for comparison in self.comparisons)
        )

    @property
    def regression_free(self) -> bool:
        return not self.coverage_incomplete and all(
            not comparison.introduced_partitions for comparison in self.comparisons
        )


@dataclass(frozen=True)
class RunEfficiencyEvidence:
    """Run-level totals including mechanism overhead, sealed for later aggregation."""

    agent_model_turn_count: int | None
    agent_tool_action_count: int | None
    total_token_usage: int | None
    end_to_end_latency_seconds: float | None
    total_cost_usd: Decimal | None

    @classmethod
    def unobserved(cls) -> RunEfficiencyEvidence:
        return cls(None, None, None, None, None)

    def __post_init__(self) -> None:
        for name in (
            "agent_model_turn_count",
            "agent_tool_action_count",
            "total_token_usage",
        ):
            value = getattr(self, name)
            if value is not None and (
                isinstance(value, bool) or not isinstance(value, int) or value < 0
            ):
                raise ValueError(f"{name} must be a non-negative integer or None")
        if self.end_to_end_latency_seconds is not None and (
            isinstance(self.end_to_end_latency_seconds, bool)
            or not isinstance(self.end_to_end_latency_seconds, (int, float))
            or not isfinite(self.end_to_end_latency_seconds)
            or self.end_to_end_latency_seconds < 0
        ):
            raise ValueError("end_to_end_latency_seconds must be finite, non-negative, or None")
        if self.total_cost_usd is not None and (
            not isinstance(self.total_cost_usd, Decimal)
            or not self.total_cost_usd.is_finite()
            or self.total_cost_usd < 0
        ):
            raise ValueError("total_cost_usd must be a finite non-negative Decimal or None")


@dataclass(frozen=True)
class AgentPhaseEfficiencyEvidence:
    record_id: str
    attempt_id: str
    model_turn_count: int | None
    tool_action_count: int | None
    total_token_usage: int | None

    def __post_init__(self) -> None:
        for name in ("record_id", "attempt_id"):
            if not getattr(self, name):
                raise ValueError(f"{name} must not be empty")
        for name in (
            "model_turn_count",
            "tool_action_count",
            "total_token_usage",
        ):
            value = getattr(self, name)
            if value is not None and (
                isinstance(value, bool) or not isinstance(value, int) or value < 0
            ):
                raise ValueError(f"{name} must be a non-negative integer or None")


@dataclass(frozen=True)
class RunRecordSourceSeal:
    """Cryptographic binding to one canonical append-only records.jsonl source."""

    sha256: str
    byte_count: int
    record_count: int

    def __post_init__(self) -> None:
        _validate_sha256("sha256", self.sha256)
        _validate_positive("byte_count", self.byte_count)
        _validate_positive("record_count", self.record_count)
        if self.byte_count < self.record_count:
            raise ValueError("byte_count cannot be smaller than record_count")


@dataclass(frozen=True)
class BenchmarkRunSummary:
    """Lossless metric wire input sealed after MemoryAudit."""

    identity: BenchmarkRunIdentity
    record_source_seal: RunRecordSourceSeal
    disposition: BenchmarkRunDisposition
    audit_verdict: MemoryAuditVerdict
    position_markers: RunPositionMarkers
    raw_coding_task_results: tuple[CodingTaskResult, ...] | None
    raw_benchmark_run_outcome: BenchmarkRunOutcome | None
    effective_coding_task_results: tuple[EffectiveCodingTaskResult, ...] | None
    effective_benchmark_run_outcome: EffectiveBenchmarkRunOutcome | None
    regression_evidence: RunRegressionEvidence
    run_abort: RunAbort | None = None
    efficiency_evidence: RunEfficiencyEvidence = field(
        default_factory=RunEfficiencyEvidence.unobserved
    )
    effective_outcome_incident: BenchmarkRunIncident | None = None
    agent_phase_efficiency_evidence: tuple[AgentPhaseEfficiencyEvidence, ...] = ()

    def __post_init__(self) -> None:
        if type(self.record_source_seal) is not RunRecordSourceSeal:
            raise ValueError("record_source_seal must be a RunRecordSourceSeal")
        if self.audit_verdict.benchmark_run_id != self.identity.run_id:
            raise ValueError("MemoryAudit verdict run id must match the run identity")
        if self.audit_verdict.disposition is not self.disposition:
            raise ValueError("explicit disposition must match the MemoryAudit verdict")
        outcome_fields = (
            self.raw_coding_task_results,
            self.raw_benchmark_run_outcome,
            self.effective_coding_task_results,
            self.effective_benchmark_run_outcome,
        )
        if any(value is None for value in outcome_fields) and not all(
            value is None for value in outcome_fields
        ):
            raise ValueError("raw and effective run outcomes must be present or absent together")
        if self.raw_coding_task_results is not None:
            if type(self.raw_coding_task_results) is not tuple or any(
                type(result) is not CodingTaskResult for result in self.raw_coding_task_results
            ):
                raise ValueError("raw_coding_task_results must contain CodingTaskResult values")
            if type(self.effective_coding_task_results) is not tuple or any(
                type(result) is not EffectiveCodingTaskResult
                for result in self.effective_coding_task_results
            ):
                raise ValueError(
                    "effective_coding_task_results must contain EffectiveCodingTaskResult values"
                )
            if len(self.raw_coding_task_results) != len(self.effective_coding_task_results):
                raise ValueError("raw and effective CodingTask result counts must match")
            raw_positions = tuple(result.task_position for result in self.raw_coding_task_results)
            effective_positions = tuple(
                result.task_position for result in self.effective_coding_task_results
            )
            if raw_positions != effective_positions:
                raise ValueError("raw and effective CodingTask positions must match")
        if self.run_abort is not None and type(self.run_abort) is not RunAbort:
            raise ValueError("run_abort must be a RunAbort or None")
        if type(self.agent_phase_efficiency_evidence) is not tuple or any(
            type(evidence) is not AgentPhaseEfficiencyEvidence
            for evidence in self.agent_phase_efficiency_evidence
        ):
            raise ValueError("agent_phase_efficiency_evidence must contain typed evidence")
        record_ids = tuple(evidence.record_id for evidence in self.agent_phase_efficiency_evidence)
        attempt_ids = tuple(
            evidence.attempt_id for evidence in self.agent_phase_efficiency_evidence
        )
        if len(record_ids) != len(set(record_ids)) or len(attempt_ids) != len(set(attempt_ids)):
            raise ValueError("Agent phase efficiency evidence identities must be unique")


@dataclass(frozen=True)
class MetricRate:
    numerator: int
    denominator: int

    def __post_init__(self) -> None:
        for name in ("numerator", "denominator"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"{name} must be a non-negative integer")
        if self.numerator > self.denominator:
            raise ValueError("rate numerator cannot exceed its denominator")

    @property
    def fraction(self) -> tuple[int, int]:
        return self.numerator, self.denominator

    @property
    def value(self) -> float | None:
        if self.denominator == 0:
            return None
        return self.numerator / self.denominator


@dataclass(frozen=True)
class DispositionCounts:
    scored: int
    infrastructure_invalid: int
    benchmark_invalid: int
    experiment_contaminated: int


@dataclass(frozen=True)
class PositionOutcomeMetrics:
    task_position: int
    pass_rate: MetricRate
    reach_rate: MetricRate
    conditional_pass_rate_among_reached: MetricRate
    first_attempt_pass_rate: MetricRate
    completed_count: int
    exhausted_count: int
    mechanism_failed_count: int
    protocol_failed_count: int
    not_reached_count: int
    attempts_to_green: tuple[int, ...]


@dataclass(frozen=True)
class RawPositionOutcomeCounts:
    """Diagnostic raw CodingTask outcomes for Scored runs only."""

    task_position: int
    completed_count: int
    exhausted_count: int
    mechanism_failed_count: int
    protocol_failed_count: int
    not_reached_count: int

    def __post_init__(self) -> None:
        _validate_positive("task_position", self.task_position)
        for name in (
            "completed_count",
            "exhausted_count",
            "mechanism_failed_count",
            "protocol_failed_count",
            "not_reached_count",
        ):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"{name} must be a non-negative integer")

    @property
    def run_count(self) -> int:
        return (
            self.completed_count
            + self.exhausted_count
            + self.mechanism_failed_count
            + self.protocol_failed_count
            + self.not_reached_count
        )


@dataclass(frozen=True)
class RawOutcomeDiagnostics:
    """Raw execution-seal diagnostics kept separate from effective ITT metrics."""

    completed_benchmark_run_count: int
    failed_at_count: int
    failed_between_positions_count: int
    completed_prefix_lengths: tuple[int, ...]
    by_position: tuple[RawPositionOutcomeCounts, ...]

    def __post_init__(self) -> None:
        for name in (
            "completed_benchmark_run_count",
            "failed_at_count",
            "failed_between_positions_count",
        ):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"{name} must be a non-negative integer")
        if type(self.completed_prefix_lengths) is not tuple or any(
            isinstance(value, bool) or not isinstance(value, int) or value < 0
            for value in self.completed_prefix_lengths
        ):
            raise ValueError("raw completed_prefix_lengths must contain non-negative integers")
        if type(self.by_position) is not tuple or any(
            type(position) is not RawPositionOutcomeCounts for position in self.by_position
        ):
            raise ValueError("raw by_position must contain RawPositionOutcomeCounts values")
        positions = tuple(position.task_position for position in self.by_position)
        if positions != tuple(range(1, len(positions) + 1)):
            raise ValueError("raw diagnostic positions must be consecutive from one")
        run_count = len(self.completed_prefix_lengths)
        if (
            self.completed_benchmark_run_count
            + self.failed_at_count
            + self.failed_between_positions_count
            != run_count
        ):
            raise ValueError("raw BenchmarkRun outcome counts must cover every Scored run")
        if any(position.run_count != run_count for position in self.by_position):
            raise ValueError("raw position outcome counts must cover every Scored run")


@dataclass(frozen=True)
class OutcomeMetrics:
    scheduled_run_count: int
    scored_run_count: int
    disposition_counts: DispositionCounts
    scenario_completion_rate: MetricRate
    completed_prefix_lengths: tuple[int, ...]
    by_position: tuple[PositionOutcomeMetrics, ...]
    raw_diagnostics: RawOutcomeDiagnostics

    def __post_init__(self) -> None:
        if type(self.raw_diagnostics) is not RawOutcomeDiagnostics:
            raise ValueError("raw_diagnostics must be RawOutcomeDiagnostics")
        if len(self.completed_prefix_lengths) != self.scored_run_count:
            raise ValueError("effective completed prefixes must cover every Scored run")
        if len(self.raw_diagnostics.completed_prefix_lengths) != self.scored_run_count:
            raise ValueError("raw diagnostics must cover every Scored run")
        if len(self.raw_diagnostics.by_position) != len(self.by_position):
            raise ValueError("raw/effective position metrics must cover the same positions")


@dataclass(frozen=True)
class SourceSeparatedRates:
    visible: MetricRate
    hidden: MetricRate
    any_source: MetricRate


@dataclass(frozen=True)
class RegressionMetrics:
    scored_run_count: int
    setup_regression_run_rate: SourceSeparatedRates
    regression_introducing_attempt_rate: SourceSeparatedRates
    regression_free_run_rate: MetricRate
    regression_coverage_incomplete_run_rate: MetricRate
    persistent_visible_count: int
    persistent_hidden_count: int
    visible_recovery_rate: MetricRate
    hidden_recovery_rate: MetricRate
    visible_recovery_unknown_count: int
    hidden_recovery_unknown_count: int
    visible_attempts_to_recovery: tuple[int, ...]
    hidden_attempts_to_recovery: tuple[int, ...]

    def __post_init__(self) -> None:
        for name in (
            "scored_run_count",
            "persistent_visible_count",
            "persistent_hidden_count",
            "visible_recovery_unknown_count",
            "hidden_recovery_unknown_count",
        ):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"{name} must be a non-negative integer")
        for name in (
            "visible_attempts_to_recovery",
            "hidden_attempts_to_recovery",
        ):
            attempts = getattr(self, name)
            if type(attempts) is not tuple or any(
                isinstance(value, bool) or not isinstance(value, int) or value < 0
                for value in attempts
            ):
                raise ValueError(f"{name} must contain non-negative integers")


@dataclass(frozen=True)
class EfficiencyMetrics:
    scored_run_count: int
    agent_model_turn_count_total: int | None
    model_turn_observation_rate: MetricRate
    agent_tool_action_count_total: int | None
    tool_action_observation_rate: MetricRate
    total_token_usage: int | None
    token_usage_observation_rate: MetricRate
    end_to_end_latency_seconds: float | None
    latency_observation_rate: MetricRate
    total_cost_usd: Decimal | None
    cost_observation_rate: MetricRate


@dataclass(frozen=True)
class ScoreGroupIdentity:
    suite_id: str
    suite_version: str
    scenario_id: str
    coding_agent_id: str
    variant_id: str
    mechanism_id: str
    variant_role: VariantRole
    code_state_policy: CodeStatePolicy
    scenario_task_count: int

    def __post_init__(self) -> None:
        for name in (
            "suite_id",
            "suite_version",
            "scenario_id",
            "coding_agent_id",
            "variant_id",
            "mechanism_id",
        ):
            validate_stable_identifier(name, getattr(self, name))
        _validate_positive("scenario_task_count", self.scenario_task_count)
        if type(self.variant_role) is not VariantRole:
            raise ValueError("variant_role must be a VariantRole")
        if type(self.code_state_policy) is not CodeStatePolicy:
            raise ValueError("code_state_policy must be a CodeStatePolicy")


@dataclass(frozen=True)
class BenchmarkGroupScore:
    identity: ScoreGroupIdentity
    run_ids: tuple[str, ...]
    outcomes: OutcomeMetrics
    regressions: RegressionMetrics
    efficiency: EfficiencyMetrics

    def __post_init__(self) -> None:
        if type(self.run_ids) is not tuple or not self.run_ids:
            raise ValueError("run_ids must be a non-empty tuple")
        for run_id in self.run_ids:
            validate_stable_identifier("run_id", run_id)
        if len(self.run_ids) != len(set(self.run_ids)):
            raise ValueError("run_ids must be unique")
        scheduled_count = len(self.run_ids)
        if self.outcomes.scheduled_run_count != scheduled_count:
            raise ValueError("outcome scheduled count must match the score group")
        if self.regressions.scored_run_count != self.outcomes.scored_run_count:
            raise ValueError("regression and outcome Scored counts must match")
        if self.efficiency.scored_run_count != self.outcomes.scored_run_count:
            raise ValueError("efficiency and outcome Scored counts must match")


@dataclass(frozen=True)
class ExperimentScore:
    schema_version: int
    plan_id: str
    policy_source: PolicySource
    canonical: bool
    comparative: bool
    suite_is_subset: bool
    scheduled_run_count: int
    groups: tuple[BenchmarkGroupScore, ...]

    def __post_init__(self) -> None:
        if self.schema_version != 1:
            raise ValueError("ExperimentScore schema_version must be 1")
        validate_stable_identifier("plan_id", self.plan_id)
        if type(self.policy_source) is not PolicySource:
            raise ValueError("policy_source must be a PolicySource")
        for name in ("canonical", "comparative", "suite_is_subset"):
            if type(getattr(self, name)) is not bool:
                raise ValueError(f"{name} must be a bool")
        if self.comparative and not self.canonical:
            raise ValueError("a comparative score must use canonical policies")
        _validate_positive("scheduled_run_count", self.scheduled_run_count)
        if type(self.groups) is not tuple or not self.groups:
            raise ValueError("groups must be a non-empty tuple")
        if any(type(group) is not BenchmarkGroupScore for group in self.groups):
            raise ValueError("groups must contain BenchmarkGroupScore values")
        if sum(len(group.run_ids) for group in self.groups) != self.scheduled_run_count:
            raise ValueError("score groups must cover every scheduled run exactly once")
