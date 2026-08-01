"""Canonical manifest for the versioned evaluation-driven learning protocol."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from enum import Enum
from itertools import product
from typing import Any

from agent_memory_lab.benchmark_suite.validation import decode_benchmark_suite
from agent_memory_lab.models.benchmark import ExpandedBenchmarkSuite, LearningBenchmarkSuite
from agent_memory_lab.models.experiment import (
    FormalExecutionDispatchPolicy,
    FormalExecutionLane,
    FormalExecutionLaneProtocol,
)
from agent_memory_lab.models.learning_evidence import EvaluationSemanticCommitment
from agent_memory_lab.models.learning_plan import (
    LearningPositionPlan,
    LearningRunPlan,
    learning_run_plan_payload,
)
from agent_memory_lab.models.learning_protocol import (
    CANONICAL_LEARNING_V1_POLICY,
    LEARNING_CAPTURE_PROMPT_TEMPLATE_SHA256,
    LEARNING_CAPTURE_READ_ONLY_WORKSPACE_POLICY_ID,
    LearningEvaluationPolicy,
    LearningFeedbackPolicy,
    LearningPhaseEffort,
    LearningPhasePolicy,
)
from agent_memory_lab.models.learning_runtime import (
    LearningPhaseRuntimeProfile,
    LearningRuntimeBinding,
    LearningWorkPhase,
    admit_learning_runtime,
)
from agent_memory_lab.models.learning_validation import (
    require_lowercase_sha256 as _require_sha256,
)
from agent_memory_lab.models.memory import validate_stable_identifier
from agent_memory_lab.models.policies import PhaseDeadlinePolicy

LEARNING_PROTOCOL_MANIFEST_SCHEMA_VERSION = 1
EVALUATION_REUSE_POLICY_ID = "exact-candidate-semantics-v1"
TIMING_EVIDENCE_SCHEMA_ID = "measured-reused-not-run-v1"
DIAGNOSTIC_STOP_CONTROL_POLICY_ID = "equal-four-step-bounded-v1"
_MAX_CANONICAL_MANIFEST_BYTES = 4 * 1024 * 1024


class LearningScheduleScope(str, Enum):
    """Whether the manifest covers the full declared comparative matrix."""

    FULL_DECLARED_MATRIX = "full_declared_matrix"
    DIAGNOSTIC_SUBSET = "diagnostic_subset"


@dataclass(frozen=True)
class LearningProtocolManifest:
    schema_version: int
    suite_id: str
    suite_version: str
    suite_content_sha256: str
    scoring_protocol_id: str
    coding_agent_ids: tuple[str, ...]
    runs: tuple[LearningRunPlan, ...]
    lane_protocol: FormalExecutionLaneProtocol
    learning_policy: LearningEvaluationPolicy
    phase_deadline_policy: PhaseDeadlinePolicy
    runtime_bindings: tuple[LearningRuntimeBinding, ...]
    capture_prompt_sha256: str
    evaluation_reuse_policy_id: str
    timing_evidence_schema_id: str
    capture_workspace_policy_id: str = (
        LEARNING_CAPTURE_READ_ONLY_WORKSPACE_POLICY_ID
    )
    diagnostic_stop_control_policy_id: str = DIAGNOSTIC_STOP_CONTROL_POLICY_ID
    schedule_scope: LearningScheduleScope = LearningScheduleScope.DIAGNOSTIC_SUBSET

    def __post_init__(self) -> None:
        if self.schema_version != LEARNING_PROTOCOL_MANIFEST_SCHEMA_VERSION:
            raise ValueError("unsupported learning protocol manifest schema")
        for name in (
            "suite_id",
            "suite_version",
            "scoring_protocol_id",
            "evaluation_reuse_policy_id",
            "timing_evidence_schema_id",
            "capture_workspace_policy_id",
            "diagnostic_stop_control_policy_id",
        ):
            validate_stable_identifier(name, getattr(self, name))
        _require_sha256("suite_content_sha256", self.suite_content_sha256)
        _require_sha256("capture_prompt_sha256", self.capture_prompt_sha256)
        if self.capture_prompt_sha256 != LEARNING_CAPTURE_PROMPT_TEMPLATE_SHA256:
            raise ValueError("capture prompt commitment is not the current protocol template")
        if self.evaluation_reuse_policy_id != EVALUATION_REUSE_POLICY_ID:
            raise ValueError("evaluation reuse policy id is not supported")
        if self.timing_evidence_schema_id != TIMING_EVIDENCE_SCHEMA_ID:
            raise ValueError("timing evidence schema id is not supported")
        if (
            self.capture_workspace_policy_id
            != LEARNING_CAPTURE_READ_ONLY_WORKSPACE_POLICY_ID
        ):
            raise ValueError("capture workspace policy is not supported")
        if (
            self.diagnostic_stop_control_policy_id
            != DIAGNOSTIC_STOP_CONTROL_POLICY_ID
        ):
            raise ValueError("diagnostic stop control policy is not supported")
        if type(self.schedule_scope) is not LearningScheduleScope:
            raise ValueError("schedule_scope must be a LearningScheduleScope")
        if type(self.coding_agent_ids) is not tuple or not self.coding_agent_ids:
            raise ValueError("coding_agent_ids must be a non-empty tuple")
        for coding_agent_id in self.coding_agent_ids:
            validate_stable_identifier("coding_agent_id", coding_agent_id)
        if self.coding_agent_ids != tuple(sorted(set(self.coding_agent_ids))):
            raise ValueError("coding_agent_ids must be unique and sorted")
        if type(self.learning_policy) is not LearningEvaluationPolicy:
            raise ValueError("learning_policy must be a LearningEvaluationPolicy")
        if self.learning_policy != CANONICAL_LEARNING_V1_POLICY:
            raise ValueError("manifest must use the canonical learning-v1 policy")
        if type(self.phase_deadline_policy) is not PhaseDeadlinePolicy:
            raise ValueError("phase_deadline_policy must be a PhaseDeadlinePolicy")
        if type(self.runs) is not tuple or not self.runs or any(
            type(run) is not LearningRunPlan for run in self.runs
        ):
            raise ValueError("runs must contain LearningRunPlan values")
        if tuple(run.planned_ordinal for run in self.runs) != tuple(
            range(1, len(self.runs) + 1)
        ):
            raise ValueError("learning run ordinals must be consecutive from 1")
        run_ids = tuple(run.run_id for run in self.runs)
        if len(run_ids) != len(set(run_ids)):
            raise ValueError("learning run ids must be unique")
        schedule_keys = tuple(
            (
                run.coding_agent_id,
                run.variant_id,
                run.mechanism_id,
                run.scenario_id,
                run.repetition,
            )
            for run in self.runs
        )
        if len(schedule_keys) != len(set(schedule_keys)):
            raise ValueError("learning run schedule identities must be unique")
        run_agent_ids = tuple(sorted({run.coding_agent_id for run in self.runs}))
        if run_agent_ids != self.coding_agent_ids:
            raise ValueError("learning runs must exactly cover declared CodingAgents")
        if (
            self.schedule_scope is LearningScheduleScope.FULL_DECLARED_MATRIX
            and not _is_balanced_declared_matrix(self.coding_agent_ids, self.runs)
        ):
            raise ValueError(
                "full learning schedule must cover the balanced declared matrix"
            )
        if type(self.lane_protocol) is not FormalExecutionLaneProtocol:
            raise ValueError("lane_protocol must be a FormalExecutionLaneProtocol")
        lane_run_ids = tuple(
            run_id
            for lane in self.lane_protocol.lanes
            for run_id in lane.ordered_run_ids
        )
        if set(lane_run_ids) != set(run_ids) or len(lane_run_ids) != len(run_ids):
            raise ValueError("provider lanes must exactly partition learning runs")
        run_by_id = {run.run_id: run for run in self.runs}
        for lane in self.lane_protocol.lanes:
            if any(
                run_by_id[run_id].coding_agent_id != lane.coding_agent_id
                for run_id in lane.ordered_run_ids
            ):
                raise ValueError("provider lane run does not match its CodingAgent")
            expected_lane_order = tuple(
                run.run_id
                for run in self.runs
                if run.coding_agent_id == lane.coding_agent_id
            )
            if lane.ordered_run_ids != expected_lane_order:
                raise ValueError(
                    "provider lane FIFO order must match manifest ordinal projection"
                )
        if type(self.runtime_bindings) is not tuple or any(
            type(binding) is not LearningRuntimeBinding for binding in self.runtime_bindings
        ):
            raise ValueError("runtime_bindings must contain LearningRuntimeBinding values")
        binding_ids = tuple(binding.coding_agent_id for binding in self.runtime_bindings)
        if binding_ids != tuple(sorted(set(binding_ids))):
            raise ValueError("runtime_bindings must be unique and sorted by CodingAgent")
        if not set(binding_ids).issubset(self.coding_agent_ids):
            raise ValueError("runtime binding references an undeclared CodingAgent")
        for binding in self.runtime_bindings:
            admit_learning_runtime(self.learning_policy, binding)
            lane = next(
                lane
                for lane in self.lane_protocol.lanes
                if lane.coding_agent_id == binding.coding_agent_id
            )
            if binding.provider_id != lane.provider_id:
                raise ValueError("runtime binding provider drifted from its manifest lane")

    @property
    def phase_runtime_profiles_declared(self) -> bool:
        return tuple(binding.coding_agent_id for binding in self.runtime_bindings) == (
            self.coding_agent_ids
        )

    @property
    def production_execution_admitted(self) -> bool:
        """This version has no authority to turn declared hashes into live admission."""

        return False

    @property
    def diagnostic_control_step_timeout_seconds(self) -> float:
        """Manifest-bound equal share of the aggregate Agent close budget."""

        return self.phase_deadline_policy.agent_phase_close_timeout_seconds / 4

    def require_production_runtime(self) -> tuple[LearningRuntimeBinding, ...]:
        raise ValueError(
            "formal learning execution requires fresh exact authorization and verified "
            "phase-specific live runtime evidence"
        )


def _is_balanced_declared_matrix(
    coding_agent_ids: tuple[str, ...],
    runs: tuple[LearningRunPlan, ...],
) -> bool:
    methods = tuple(sorted({(run.variant_id, run.mechanism_id) for run in runs}))
    scenarios = tuple(sorted({run.scenario_id for run in runs}))
    repetitions = tuple(sorted({run.repetition for run in runs}))
    if repetitions != tuple(range(1, len(repetitions) + 1)):
        return False
    expected = set(product(coding_agent_ids, methods, scenarios, repetitions))
    actual = {
        (
            run.coding_agent_id,
            (run.variant_id, run.mechanism_id),
            run.scenario_id,
            run.repetition,
        )
        for run in runs
    }
    return actual == expected and len(actual) == len(runs)


def build_learning_protocol_manifest(
    *,
    suite_bytes: bytes,
    expanded_suite: ExpandedBenchmarkSuite,
    coding_agent_ids: tuple[str, ...],
    runs: tuple[LearningRunPlan, ...],
    lane_protocol: FormalExecutionLaneProtocol,
    runtime_bindings: tuple[LearningRuntimeBinding, ...],
) -> LearningProtocolManifest:
    if type(suite_bytes) is not bytes:
        raise ValueError("suite_bytes must be exact bytes")
    suite = decode_benchmark_suite(suite_bytes, name="learning suite bytes")
    if type(suite) is not LearningBenchmarkSuite:
        raise ValueError("learning protocol manifest requires a schema-2 learning suite")
    if type(expanded_suite) is not ExpandedBenchmarkSuite or expanded_suite.suite != suite:
        raise ValueError("expanded learning suite must match the exact suite bytes")
    if type(runs) is not tuple or any(type(run) is not LearningRunPlan for run in runs):
        raise ValueError("runs must be a tuple of LearningRunPlan values")
    suite_scenarios = {
        reference.scenario_id: reference.content_sha256
        for reference in suite.repository_scenarios
    }
    for run in runs:
        if run.scenario_id not in suite_scenarios:
            raise ValueError("learning run scenario is not a suite member")
        if run.scenario_content_sha256 != suite_scenarios[run.scenario_id]:
            raise ValueError("learning run scenario content commitment drifted")
    manifest = LearningProtocolManifest(
        schema_version=LEARNING_PROTOCOL_MANIFEST_SCHEMA_VERSION,
        suite_id=suite.suite_id,
        suite_version=suite.version,
        suite_content_sha256=hashlib.sha256(suite_bytes).hexdigest(),
        scoring_protocol_id=suite.scoring_protocol_id,
        coding_agent_ids=coding_agent_ids,
        runs=runs,
        lane_protocol=lane_protocol,
        learning_policy=suite.learning_policy,
        phase_deadline_policy=suite.phase_deadline_policy,
        runtime_bindings=runtime_bindings,
        capture_prompt_sha256=LEARNING_CAPTURE_PROMPT_TEMPLATE_SHA256,
        evaluation_reuse_policy_id=EVALUATION_REUSE_POLICY_ID,
        timing_evidence_schema_id=TIMING_EVIDENCE_SCHEMA_ID,
        schedule_scope=(
            LearningScheduleScope.DIAGNOSTIC_SUBSET
            if expanded_suite.is_subset
            else LearningScheduleScope.FULL_DECLARED_MATRIX
        ),
    )
    validate_learning_protocol_manifest_expansion(manifest, expanded_suite)
    return manifest


def validate_learning_protocol_manifest_suite(
    manifest: LearningProtocolManifest,
    suite_bytes: bytes,
) -> None:
    if type(manifest) is not LearningProtocolManifest:
        raise ValueError("manifest must be a LearningProtocolManifest")
    if type(suite_bytes) is not bytes:
        raise ValueError("suite_bytes must be exact bytes")
    if hashlib.sha256(suite_bytes).hexdigest() != manifest.suite_content_sha256:
        raise ValueError("learning manifest suite bytes commitment drifted")
    suite = decode_benchmark_suite(suite_bytes, name="current learning suite bytes")
    if type(suite) is not LearningBenchmarkSuite or (
        suite.suite_id != manifest.suite_id
        or suite.version != manifest.suite_version
        or suite.scoring_protocol_id != manifest.scoring_protocol_id
        or suite.learning_policy != manifest.learning_policy
    ):
        raise ValueError("learning manifest suite bytes semantics drifted")


def validate_learning_protocol_manifest_expansion(
    manifest: LearningProtocolManifest,
    expanded_suite: ExpandedBenchmarkSuite,
) -> None:
    """Bind every run position to the hash-validated expanded scenario."""

    if type(manifest) is not LearningProtocolManifest:
        raise ValueError("manifest must be a LearningProtocolManifest")
    if type(expanded_suite) is not ExpandedBenchmarkSuite or type(
        expanded_suite.suite
    ) is not LearningBenchmarkSuite:
        raise ValueError("expanded_suite must be an expanded learning suite")
    suite = expanded_suite.suite
    if (
        suite.suite_id != manifest.suite_id
        or suite.version != manifest.suite_version
        or suite.learning_policy != manifest.learning_policy
        or suite.phase_deadline_policy != manifest.phase_deadline_policy
    ):
        raise ValueError("expanded learning suite semantics drifted from the manifest")
    scenario_by_id = {
        scenario.scenario_id: scenario for scenario in expanded_suite.repository_scenarios
    }
    run_scenario_ids = {run.scenario_id for run in manifest.runs}
    if run_scenario_ids != set(scenario_by_id):
        raise ValueError("learning runs must exactly cover expanded scenarios")
    reference_hashes = {
        reference.scenario_id: reference.content_sha256
        for reference in suite.repository_scenarios
    }
    for run in manifest.runs:
        scenario = scenario_by_id[run.scenario_id]
        expected_task_ids = tuple(task.coding_task_id for task in scenario.coding_tasks)
        if run.coding_task_ids != expected_task_ids:
            raise ValueError(
                f"learning run {run.run_id} positions drift from expanded scenario tasks"
            )
        if run.scenario_content_sha256 != reference_hashes[run.scenario_id]:
            raise ValueError(
                f"learning run {run.run_id} scenario content drifted from expanded suite"
            )


def encode_learning_protocol_manifest(manifest: LearningProtocolManifest) -> bytes:
    if type(manifest) is not LearningProtocolManifest:
        raise TypeError("manifest must be a LearningProtocolManifest")
    return (
        json.dumps(
            _manifest_json(manifest),
            sort_keys=True,
            indent=2,
            ensure_ascii=False,
            allow_nan=False,
        )
        + "\n"
    ).encode("utf-8")


def decode_learning_protocol_manifest(encoded: bytes) -> LearningProtocolManifest:
    if type(encoded) is not bytes:
        raise ValueError("encoded manifest must be exact bytes")
    if not encoded or len(encoded) > _MAX_CANONICAL_MANIFEST_BYTES:
        raise ValueError("encoded manifest must be non-empty and size-bounded")
    try:
        raw = json.loads(
            encoded.decode("utf-8"),
            object_pairs_hook=_unique_object,
            parse_constant=lambda value: (_raise(f"non-finite JSON number: {value}")),
        )
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError("invalid learning protocol manifest JSON") from error
    root = _mapping(raw, "manifest")
    _exact_fields(
        root,
        {
            "schema_version",
            "suite_id",
            "suite_version",
            "suite_content_sha256",
            "scoring_protocol_id",
            "coding_agent_ids",
            "runs",
            "lane_protocol",
            "learning_policy",
            "phase_deadline_policy",
            "runtime_bindings",
            "capture_prompt_sha256",
            "evaluation_reuse_policy_id",
            "timing_evidence_schema_id",
            "capture_workspace_policy_id",
            "diagnostic_stop_control_policy_id",
            "schedule_scope",
        },
        "manifest",
    )
    manifest = LearningProtocolManifest(
        schema_version=_integer(root["schema_version"], "schema_version"),
        suite_id=_string(root["suite_id"], "suite_id"),
        suite_version=_string(root["suite_version"], "suite_version"),
        suite_content_sha256=_string(
            root["suite_content_sha256"],
            "suite_content_sha256",
        ),
        scoring_protocol_id=_string(root["scoring_protocol_id"], "scoring_protocol_id"),
        coding_agent_ids=tuple(
            _string(value, "coding_agent_id")
            for value in _list(root["coding_agent_ids"], "coding_agent_ids")
        ),
        runs=tuple(
            _decode_learning_run_plan(value)
            for value in _list(root["runs"], "runs")
        ),
        lane_protocol=_decode_lane_protocol(root["lane_protocol"]),
        learning_policy=_decode_policy(root["learning_policy"]),
        phase_deadline_policy=_decode_phase_deadline_policy(
            root["phase_deadline_policy"]
        ),
        runtime_bindings=tuple(
            _decode_runtime_binding(value)
            for value in _list(root["runtime_bindings"], "runtime_bindings")
        ),
        capture_prompt_sha256=_string(
            root["capture_prompt_sha256"],
            "capture_prompt_sha256",
        ),
        evaluation_reuse_policy_id=_string(
            root["evaluation_reuse_policy_id"],
            "evaluation_reuse_policy_id",
        ),
        timing_evidence_schema_id=_string(
            root["timing_evidence_schema_id"],
            "timing_evidence_schema_id",
        ),
        capture_workspace_policy_id=_string(
            root["capture_workspace_policy_id"],
            "capture_workspace_policy_id",
        ),
        diagnostic_stop_control_policy_id=_string(
            root["diagnostic_stop_control_policy_id"],
            "diagnostic_stop_control_policy_id",
        ),
        schedule_scope=LearningScheduleScope(
            _string(root["schedule_scope"], "schedule_scope")
        ),
    )
    if encode_learning_protocol_manifest(manifest) != encoded:
        raise ValueError("learning protocol manifest bytes must be canonical")
    return manifest


def _manifest_json(manifest: LearningProtocolManifest) -> dict[str, object]:
    return {
        "schema_version": manifest.schema_version,
        "suite_id": manifest.suite_id,
        "suite_version": manifest.suite_version,
        "suite_content_sha256": manifest.suite_content_sha256,
        "scoring_protocol_id": manifest.scoring_protocol_id,
        "coding_agent_ids": list(manifest.coding_agent_ids),
        "runs": [learning_run_plan_payload(run) for run in manifest.runs],
        "lane_protocol": _lane_protocol_json(manifest.lane_protocol),
        "learning_policy": _policy_json(manifest.learning_policy),
        "phase_deadline_policy": _phase_deadline_policy_json(
            manifest.phase_deadline_policy
        ),
        "runtime_bindings": [
            _runtime_binding_json(binding) for binding in manifest.runtime_bindings
        ],
        "capture_prompt_sha256": manifest.capture_prompt_sha256,
        "evaluation_reuse_policy_id": manifest.evaluation_reuse_policy_id,
        "timing_evidence_schema_id": manifest.timing_evidence_schema_id,
        "capture_workspace_policy_id": manifest.capture_workspace_policy_id,
        "diagnostic_stop_control_policy_id": (
            manifest.diagnostic_stop_control_policy_id
        ),
        "schedule_scope": manifest.schedule_scope.value,
    }


def _policy_json(policy: LearningEvaluationPolicy) -> dict[str, object]:
    return {
        "max_diagnostic_attempts_per_coding_task": (
            policy.max_diagnostic_attempts_per_coding_task
        ),
        "diagnostic": _phase_policy_json(policy.diagnostic),
        "capture": _phase_policy_json(policy.capture),
        "unchanged_candidate_limit": policy.unchanged_candidate_limit,
        "ordinary_unsolved_continues": policy.ordinary_unsolved_continues,
        "feedback_policy": policy.feedback_policy.value,
    }


def _phase_policy_json(policy: LearningPhasePolicy) -> dict[str, object]:
    return {
        "effort": policy.effort.value,
        "absolute_timeout_seconds": policy.absolute_timeout_seconds,
        "no_progress_timeout_seconds": policy.no_progress_timeout_seconds,
    }


def _phase_deadline_policy_json(policy: PhaseDeadlinePolicy) -> dict[str, object]:
    return {
        "agent_phase_close_timeout_seconds": policy.agent_phase_close_timeout_seconds,
        "memory_setup_timeout_seconds": policy.memory_setup_timeout_seconds,
        "evaluation_invocation_timeout_seconds": (
            policy.evaluation_invocation_timeout_seconds
        ),
        "evaluation_phase_timeout_seconds": policy.evaluation_phase_timeout_seconds,
        "evaluation_overhead_margin_seconds": policy.evaluation_overhead_margin_seconds,
        "finalization_timeout_seconds": policy.finalization_timeout_seconds,
        "memory_cleanup_timeout_seconds": policy.memory_cleanup_timeout_seconds,
        "environment_close_timeout_seconds": policy.environment_close_timeout_seconds,
    }


def _runtime_binding_json(binding: LearningRuntimeBinding) -> dict[str, object]:
    return {
        "coding_agent_id": binding.coding_agent_id,
        "provider_id": binding.provider_id,
        "profiles": [
            {
                "phase": profile.phase.value,
                "requested_model_id": profile.requested_model_id,
                "resolved_model_id": profile.resolved_model_id,
                "reasoning_effort": profile.reasoning_effort.value,
                "absolute_timeout_seconds": profile.absolute_timeout_seconds,
                "no_progress_timeout_seconds": profile.no_progress_timeout_seconds,
                "invocation_profile_sha256": profile.invocation_profile_sha256,
                "live_evidence_sha256": profile.live_evidence_sha256,
            }
            for profile in binding.profiles
        ],
    }


def _lane_protocol_json(protocol: FormalExecutionLaneProtocol) -> dict[str, object]:
    return {
        "dispatch_policy": protocol.dispatch_policy.value,
        "max_concurrent_benchmark_runs": protocol.max_concurrent_benchmark_runs,
        "max_concurrent_per_lane": protocol.max_concurrent_per_lane,
        "strict_serial_per_provider": protocol.strict_serial_per_provider,
        "lanes": [
            {
                "lane_id": lane.lane_id,
                "lane_ordinal": lane.lane_ordinal,
                "coding_agent_id": lane.coding_agent_id,
                "provider_id": lane.provider_id,
                "ordered_run_ids": list(lane.ordered_run_ids),
            }
            for lane in protocol.lanes
        ],
    }


def _decode_lane_protocol(value: object) -> FormalExecutionLaneProtocol:
    raw = _mapping(value, "lane_protocol")
    _exact_fields(
        raw,
        {
            "dispatch_policy",
            "max_concurrent_benchmark_runs",
            "max_concurrent_per_lane",
            "strict_serial_per_provider",
            "lanes",
        },
        "lane_protocol",
    )
    return FormalExecutionLaneProtocol(
        dispatch_policy=FormalExecutionDispatchPolicy(
            _string(raw["dispatch_policy"], "dispatch_policy")
        ),
        max_concurrent_benchmark_runs=_integer(
            raw["max_concurrent_benchmark_runs"],
            "max_concurrent_benchmark_runs",
        ),
        max_concurrent_per_lane=_integer(
            raw["max_concurrent_per_lane"],
            "max_concurrent_per_lane",
        ),
        strict_serial_per_provider=_boolean(
            raw["strict_serial_per_provider"],
            "strict_serial_per_provider",
        ),
        lanes=tuple(
            _decode_lane(lane) for lane in _list(raw["lanes"], "lanes")
        ),
    )


def _decode_lane(value: object) -> FormalExecutionLane:
    raw = _mapping(value, "lane")
    _exact_fields(
        raw,
        {
            "lane_id",
            "lane_ordinal",
            "coding_agent_id",
            "provider_id",
            "ordered_run_ids",
        },
        "lane",
    )
    return FormalExecutionLane(
        lane_id=_string(raw["lane_id"], "lane_id"),
        lane_ordinal=_integer(raw["lane_ordinal"], "lane_ordinal"),
        coding_agent_id=_string(raw["coding_agent_id"], "coding_agent_id"),
        provider_id=_string(raw["provider_id"], "provider_id"),
        ordered_run_ids=tuple(
            _string(run_id, "run_id")
            for run_id in _list(raw["ordered_run_ids"], "ordered_run_ids")
        ),
    )


def _decode_learning_run_plan(value: object) -> LearningRunPlan:
    raw = _mapping(value, "learning run")
    _exact_fields(
        raw,
        {
            "run_id",
            "planned_ordinal",
            "scenario_id",
            "scenario_content_sha256",
            "coding_agent_id",
            "variant_id",
            "mechanism_id",
            "repetition",
            "positions",
        },
        "learning run",
    )
    return LearningRunPlan(
        run_id=_string(raw["run_id"], "run_id"),
        planned_ordinal=_integer(raw["planned_ordinal"], "planned_ordinal"),
        scenario_id=_string(raw["scenario_id"], "scenario_id"),
        scenario_content_sha256=_string(
            raw["scenario_content_sha256"],
            "scenario_content_sha256",
        ),
        coding_agent_id=_string(raw["coding_agent_id"], "coding_agent_id"),
        variant_id=_string(raw["variant_id"], "variant_id"),
        mechanism_id=_string(raw["mechanism_id"], "mechanism_id"),
        repetition=_integer(raw["repetition"], "repetition"),
        positions=tuple(
            _decode_learning_position_plan(position)
            for position in _list(raw["positions"], "positions")
        ),
    )


def _decode_learning_position_plan(value: object) -> LearningPositionPlan:
    raw = _mapping(value, "learning position")
    _exact_fields(
        raw,
        {
            "task_position",
            "coding_task_id",
            "evaluation_semantic_commitment",
        },
        "learning position",
    )
    return LearningPositionPlan(
        task_position=_integer(raw["task_position"], "task_position"),
        coding_task_id=_string(raw["coding_task_id"], "coding_task_id"),
        evaluation_semantic_commitment=_decode_semantic_commitment(
            raw["evaluation_semantic_commitment"]
        ),
    )


def _decode_semantic_commitment(value: object) -> EvaluationSemanticCommitment:
    raw = _mapping(value, "evaluation semantic commitment")
    _exact_fields(
        raw,
        {
            "evaluator_id",
            "evaluator_runtime_sha256",
            "evaluator_configuration_sha256",
            "invocation_plan_sha256",
            "authoritative_guard_assets_sha256",
            "evaluation_request_context_sha256",
        },
        "evaluation semantic commitment",
    )
    return EvaluationSemanticCommitment(
        evaluator_id=_string(raw["evaluator_id"], "evaluator_id"),
        evaluator_runtime_sha256=_string(
            raw["evaluator_runtime_sha256"],
            "evaluator_runtime_sha256",
        ),
        evaluator_configuration_sha256=_string(
            raw["evaluator_configuration_sha256"],
            "evaluator_configuration_sha256",
        ),
        invocation_plan_sha256=_string(
            raw["invocation_plan_sha256"],
            "invocation_plan_sha256",
        ),
        authoritative_guard_assets_sha256=_string(
            raw["authoritative_guard_assets_sha256"],
            "authoritative_guard_assets_sha256",
        ),
        evaluation_request_context_sha256=_string(
            raw["evaluation_request_context_sha256"],
            "evaluation_request_context_sha256",
        ),
    )


def _decode_policy(value: object) -> LearningEvaluationPolicy:
    raw = _mapping(value, "learning_policy")
    _exact_fields(
        raw,
        {
            "max_diagnostic_attempts_per_coding_task",
            "diagnostic",
            "capture",
            "unchanged_candidate_limit",
            "ordinary_unsolved_continues",
            "feedback_policy",
        },
        "learning_policy",
    )
    return LearningEvaluationPolicy(
        max_diagnostic_attempts_per_coding_task=_integer(
            raw["max_diagnostic_attempts_per_coding_task"],
            "max_diagnostic_attempts_per_coding_task",
        ),
        diagnostic=_decode_phase_policy(raw["diagnostic"], "diagnostic"),
        capture=_decode_phase_policy(raw["capture"], "capture"),
        unchanged_candidate_limit=_integer(
            raw["unchanged_candidate_limit"],
            "unchanged_candidate_limit",
        ),
        ordinary_unsolved_continues=_boolean(
            raw["ordinary_unsolved_continues"],
            "ordinary_unsolved_continues",
        ),
        feedback_policy=LearningFeedbackPolicy(
            _string(raw["feedback_policy"], "feedback_policy")
        ),
    )


def _decode_phase_policy(value: object, label: str) -> LearningPhasePolicy:
    raw = _mapping(value, label)
    _exact_fields(
        raw,
        {"effort", "absolute_timeout_seconds", "no_progress_timeout_seconds"},
        label,
    )
    no_progress = raw["no_progress_timeout_seconds"]
    return LearningPhasePolicy(
        effort=LearningPhaseEffort(_string(raw["effort"], "effort")),
        absolute_timeout_seconds=_integer(
            raw["absolute_timeout_seconds"],
            "absolute_timeout_seconds",
        ),
        no_progress_timeout_seconds=(
            None
            if no_progress is None
            else _integer(no_progress, "no_progress_timeout_seconds")
        ),
    )


def _decode_phase_deadline_policy(value: object) -> PhaseDeadlinePolicy:
    raw = _mapping(value, "phase_deadline_policy")
    fields = {
        "agent_phase_close_timeout_seconds",
        "memory_setup_timeout_seconds",
        "evaluation_invocation_timeout_seconds",
        "evaluation_phase_timeout_seconds",
        "evaluation_overhead_margin_seconds",
        "finalization_timeout_seconds",
        "memory_cleanup_timeout_seconds",
        "environment_close_timeout_seconds",
    }
    _exact_fields(raw, fields, "phase_deadline_policy")
    return PhaseDeadlinePolicy(
        **{
            field: _integer(raw[field], field)
            for field in fields
        }
    )


def _decode_runtime_binding(value: object) -> LearningRuntimeBinding:
    raw = _mapping(value, "runtime binding")
    _exact_fields(raw, {"coding_agent_id", "provider_id", "profiles"}, "runtime binding")
    return LearningRuntimeBinding(
        coding_agent_id=_string(raw["coding_agent_id"], "coding_agent_id"),
        provider_id=_string(raw["provider_id"], "provider_id"),
        profiles=tuple(
            _decode_runtime_profile(profile)
            for profile in _list(raw["profiles"], "profiles")
        ),
    )


def _decode_runtime_profile(value: object) -> LearningPhaseRuntimeProfile:
    raw = _mapping(value, "runtime profile")
    _exact_fields(
        raw,
        {
            "phase",
            "requested_model_id",
            "resolved_model_id",
            "reasoning_effort",
            "absolute_timeout_seconds",
            "no_progress_timeout_seconds",
            "invocation_profile_sha256",
            "live_evidence_sha256",
        },
        "runtime profile",
    )
    no_progress = raw["no_progress_timeout_seconds"]
    return LearningPhaseRuntimeProfile(
        phase=LearningWorkPhase(_string(raw["phase"], "phase")),
        requested_model_id=_string(raw["requested_model_id"], "requested_model_id"),
        resolved_model_id=_string(raw["resolved_model_id"], "resolved_model_id"),
        reasoning_effort=LearningPhaseEffort(
            _string(raw["reasoning_effort"], "reasoning_effort")
        ),
        absolute_timeout_seconds=_integer(
            raw["absolute_timeout_seconds"],
            "absolute_timeout_seconds",
        ),
        no_progress_timeout_seconds=(
            None
            if no_progress is None
            else _integer(no_progress, "no_progress_timeout_seconds")
        ),
        invocation_profile_sha256=_string(
            raw["invocation_profile_sha256"],
            "invocation_profile_sha256",
        ),
        live_evidence_sha256=_string(
            raw["live_evidence_sha256"],
            "live_evidence_sha256",
        ),
    )


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def _mapping(value: object, label: str) -> dict[str, Any]:
    if not isinstance(value, dict) or not all(type(key) is str for key in value):
        raise ValueError(f"{label} must be a string-keyed object")
    return value


def _list(value: object, label: str) -> list[Any]:
    if not isinstance(value, list):
        raise ValueError(f"{label} must be a list")
    return value


def _string(value: object, label: str) -> str:
    if type(value) is not str or not value:
        raise ValueError(f"{label} must be a non-empty string")
    return value


def _integer(value: object, label: str) -> int:
    if type(value) is not int or value <= 0:
        raise ValueError(f"{label} must be a positive integer")
    return value


def _boolean(value: object, label: str) -> bool:
    if type(value) is not bool:
        raise ValueError(f"{label} must be a bool")
    return value


def _exact_fields(raw: dict[str, Any], expected: set[str], label: str) -> None:
    if set(raw) != expected:
        raise ValueError(f"{label} fields must match exactly")


def _raise(message: str) -> None:
    raise ValueError(message)
