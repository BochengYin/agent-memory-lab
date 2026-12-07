from __future__ import annotations

import hashlib
import json
import threading
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.learning_runtime_fixtures import load_available_learning_runtime

from agent_memory_lab.authentication.project_oauth_keychain_store import (
    ProjectOAuthKeychainStore,
)
from agent_memory_lab.benchmark_suite.expansion import expand_benchmark_suite
from agent_memory_lab.cli.production_runtime import (
    ProductionRuntimeGate,
    ProductionRuntimeGateError,
    load_production_formal_runtime,
)
from agent_memory_lab.execution.learning_diagnostic_supervisor import (
    DiagnosticActivityKind,
    DiagnosticActivityObservation,
    DiagnosticActivitySource,
    DiagnosticAgentCloseFailureCategory,
    DiagnosticAgentCloseFailureObservation,
    DiagnosticAgentCloseOperation,
    DiagnosticControlStep,
    DiagnosticControlStepEvidence,
    DiagnosticControlStepStatus,
)
from agent_memory_lab.execution.learning_production_source import (
    remove_learning_transient_tree,
)
from agent_memory_lab.execution.learning_lifecycle_trace import (
    LearningLifecycleObservation,
    LearningLifecycleStage,
    LearningLifecycleStatus,
)
from agent_memory_lab.experiment_orchestrator.learning_evaluation import (
    LearningAgentPhaseCloseFailureCategory,
    LearningAgentPhaseCloseOperation,
    LearningFinalizationFailureReason,
    LearningPartialReason,
    LearningSequenceFinished,
    LearningSequencePartial,
)
from agent_memory_lab.models.learning_execution import LearningPartialSubreason
from agent_memory_lab.experiment_orchestrator.learning_manifest import (
    encode_learning_protocol_manifest,
)
from agent_memory_lab.experiment_orchestrator.learning_closed_loop_authorization import (
    build_learning_closed_loop_authorization,
    encode_learning_closed_loop_authorization,
    require_learning_closed_loop_static_scope,
)
from agent_memory_lab.experiment_orchestrator.learning_closed_loop_controller import (
    LearningClosedLoopJournal,
    LearningClosedLoopStage,
    execute_learning_closed_loop_cycle,
)
from agent_memory_lab.experiment_orchestrator.learning_production_admission import (
    build_learning_production_manifest,
    decode_learning_production_manifest,
    encode_learning_production_manifest,
)
from agent_memory_lab.experiment_orchestrator.learning_production_application import (
    PreparedLearningProduction,
    prepare_learning_production,
)
from agent_memory_lab.experiment_orchestrator.learning_production_dispatcher import (
    LearningProductionDispatchResult,
    LearningProductionDispatcher,
    LearningProductionRunPublicState,
    _SafeArtifactWriter,
)
from agent_memory_lab.experiment_orchestrator.learning_production_planner import (
    build_exact_learning_production_protocol_manifest,
)
from agent_memory_lab.experiment_orchestrator.learning_production_runtime import (
    build_learning_gateway_profile_set,
    build_learning_runtime_bindings,
    canonical_learning_agent_adapter_bindings,
    canonical_learning_evaluator_adapter_binding,
    canonical_learning_execution_adapter_binding,
)
from agent_memory_lab.experiment_orchestrator.plan_experiment import plan_experiment
from agent_memory_lab.implementations.agents.claude_code.learning_declared_gateway import (
    CLAUDE_LEARNING_GATEWAY_INVOCATION_PROFILE_CONTENT_SHA256,
)
from agent_memory_lab.implementations.agents.codex.learning_declared_gateway import (
    CODEX_LEARNING_GATEWAY_INVOCATION_PROFILE_CONTENT_SHA256,
)
from agent_memory_lab.implementations.execution.production_docker import (
    LearningRunEnvironmentRequest,
)
from agent_memory_lab.model_gateway.production_sidecar import (
    PRODUCTION_GATEWAY_SIDECAR_SOURCE_SHA256,
)
from agent_memory_lab.model_gateway.attempt_grant import AgentPhaseCloseFailureReason
from agent_memory_lab.models.experiment import RuntimeContractPin
from agent_memory_lab.models.learning_plan import learning_run_plan_sha256
from agent_memory_lab.models.learning_production import (
    LEARNING_FRESH_RUNTIME_EVIDENCE_SCHEMA_VERSION,
    LearningFreshRuntimeEvidence,
    encode_learning_fresh_runtime_evidence,
)
from agent_memory_lab.models.learning_runtime import LearningWorkPhase
from agent_memory_lab.repository_scenario.evaluator_catalog import load_evaluator_catalog
from agent_memory_lab.metrics.learning_scoring import summarize_learning_experiment
from agent_memory_lab.run_records.secret_filtering import (
    RejectingExactValueRunRecordSecretFilter,
)
from tests.unit.test_learning_status_wire import _partial_result, _solved_position


ROOT = Path(__file__).resolve().parents[2]
BENCHMARKS = ROOT / "benchmarks/coding_agent_memory_continuity"
LEARNING_SUITE = BENCHMARKS / "suites/learning-v1/suite.yaml"
LONG_SUITE = BENCHMARKS / "suites/long-v1/suite.yaml"
SCENARIOS = BENCHMARKS / "repository_scenarios"
CATALOG = BENCHMARKS / "suites/long-v1/evaluator-catalog.yaml"
LONG_PLAN = ROOT / "experiment_plans/long-v1/batch-1-preflight-proposal.yaml"
NOW = datetime(2026, 8, 3, 1, 0, tzinfo=UTC)


def test_learning_runtime_base_rebinds_current_sidecar_without_formal_lock_reuse() -> None:
    runtime = load_available_learning_runtime()
    profiles = runtime.execution_environment_runtime.construction_spec.gateway_profiles
    assert len(profiles) == 2
    assert all(
        profile.sidecar_program.server_source_sha256 == PRODUCTION_GATEWAY_SIDECAR_SOURCE_SHA256
        for profile in profiles
    )
    declaration = runtime.execution_environment_runtime.construction_spec.declaration
    assert declaration.gateway_profile_contracts == tuple(
        sorted(
            (
                RuntimeContractPin(
                    profile.profile_contract_id,
                    profile.profile_content_sha256,
                )
                for profile in profiles
            ),
            key=lambda item: item.contract_id,
        )
    )


def test_formal_runtime_does_not_reuse_historical_admission_for_current_sidecar() -> None:
    planned = plan_experiment(
        plan_manifest_path=LONG_PLAN,
        suite_manifest_path=LONG_SUITE,
        scenario_store=SCENARIOS,
    )

    with pytest.raises(ProductionRuntimeGateError) as raised:
        load_production_formal_runtime(planned)

    assert raised.value.gate is ProductionRuntimeGate.RUNTIME_LOCK_INVALID


def test_safe_writer_fsyncs_payload_free_live_diagnostic_trace(tmp_path: Path) -> None:
    writer = _SafeArtifactWriter(
        root=tmp_path / "public",
        production_manifest_bytes=b"{}",
        protocol_manifest_bytes=b"{}",
    )
    plan = SimpleNamespace(run_id="run-safe", planned_ordinal=1)
    writer.append_diagnostic_activity(
        plan=plan,
        task_position=1,
        attempt_number=1,
        observation=DiagnosticActivityObservation(
            sequence_number=1,
            source_sequence_number=1,
            observed_monotonic=10.0,
            source=DiagnosticActivitySource.AGENT_PROCESS,
            kind=DiagnosticActivityKind.AGENT_PROCESS_OUTPUT_OBSERVED,
            trusted_progress_sequence_number=None,
        ),
    )
    writer.append_diagnostic_activity(
        plan=plan,
        task_position=1,
        attempt_number=1,
        observation=DiagnosticActivityObservation(
            sequence_number=2,
            source_sequence_number=2,
            observed_monotonic=11.0,
            source=DiagnosticActivitySource.AGENT_PROCESS,
            kind=DiagnosticActivityKind.AGENT_PROCESS_COMPLETED,
            trusted_progress_sequence_number=1,
        ),
    )

    trace_path = writer.root / "runs/001/diagnostic-activity.jsonl"
    physical_lines = trace_path.read_text().splitlines()
    assert len(physical_lines) == 2
    payload = json.loads(physical_lines[0])
    completion = json.loads(physical_lines[1])
    assert payload["kind"] == "agent_process_output_observed"
    assert payload["source"] == "agent_process"
    assert payload["trusted_progress_sequence_number"] is None
    assert payload["formal_score_allowed"] is False
    assert set(payload) == {
        "artifact_kind",
        "attempt_number",
        "formal_score_allowed",
        "kind",
        "observed_monotonic",
        "run_id",
        "schema_version",
        "sequence_number",
        "source",
        "source_sequence_number",
        "task_position",
        "trusted_progress_sequence_number",
    }
    assert completion["kind"] == "agent_process_completed"
    assert completion["sequence_number"] == 2
    assert completion["trusted_progress_sequence_number"] == 1


def test_safe_writer_fsyncs_payload_free_diagnostic_control_trace(tmp_path: Path) -> None:
    writer = _SafeArtifactWriter(
        root=tmp_path / "public",
        production_manifest_bytes=b"{}",
        protocol_manifest_bytes=b"{}",
    )
    plan = SimpleNamespace(run_id="run-safe", planned_ordinal=1)
    writer.append_diagnostic_control(
        plan=plan,
        task_position=1,
        attempt_number=1,
        evidence=DiagnosticControlStepEvidence(
            step=DiagnosticControlStep.REVOKE,
            status=DiagnosticControlStepStatus.COMPLETED,
            started_monotonic=600.0,
            deadline_monotonic=630.0,
            ended_monotonic=601.0,
        ),
    )

    trace_path = writer.root / "runs/001/diagnostic-control.jsonl"
    physical_lines = trace_path.read_text().splitlines()
    assert len(physical_lines) == 1
    payload = json.loads(physical_lines[0])
    assert payload == {
        "artifact_kind": "diagnostic_control",
        "attempt_number": 1,
        "deadline_monotonic": 630.0,
        "ended_monotonic": 601.0,
        "formal_score_allowed": False,
        "run_id": "run-safe",
        "schema_version": "agent-memory-lab.learning-diagnostic-control-trace/v1",
        "started_monotonic": 600.0,
        "status": "completed",
        "step": "revoke",
        "task_position": 1,
    }


def test_safe_writer_retains_allowlisted_diagnostic_close_failure(tmp_path: Path) -> None:
    writer = _SafeArtifactWriter(
        root=tmp_path / "public",
        production_manifest_bytes=b"{}",
        protocol_manifest_bytes=b"{}",
    )
    plan = SimpleNamespace(run_id="run-safe", planned_ordinal=1)
    writer.append_diagnostic_control(
        plan=plan,
        task_position=1,
        attempt_number=1,
        evidence=DiagnosticControlStepEvidence(
            step=DiagnosticControlStep.REVOKE,
            status=DiagnosticControlStepStatus.COMPLETION_UNPROVEN,
            started_monotonic=600.0,
            deadline_monotonic=630.0,
            ended_monotonic=602.0,
            agent_close_failure=DiagnosticAgentCloseFailureObservation(
                category=(DiagnosticAgentCloseFailureCategory.OPERATION_FAILED),
                failed_operation=DiagnosticAgentCloseOperation.USAGE_SEALED,
                failure_reason=(
                    AgentPhaseCloseFailureReason.MODEL_OBSERVATION_INEXACT
                ),
                completed_operation_count=6,
            ),
        ),
    )

    trace_path = writer.root / "runs/001/diagnostic-control.jsonl"
    payload = json.loads(trace_path.read_text().strip())
    assert payload["agent_close_failure"] == {
        "category": "operation_failed",
        "completed_operation_count": 6,
        "failed_operation": "usage_sealed",
        "failure_reason": "model_observation_inexact",
    }
    assert "private" not in trace_path.read_text()


def test_safe_writer_fsyncs_payload_free_position_lifecycle_trace(tmp_path: Path) -> None:
    writer = _SafeArtifactWriter(
        root=tmp_path / "public",
        production_manifest_bytes=b"{}",
        protocol_manifest_bytes=b"{}",
    )
    plan = SimpleNamespace(run_id="run-safe", planned_ordinal=1)
    writer.append_position_lifecycle(
        plan=plan,
        task_position=1,
        observation=LearningLifecycleObservation(
            sequence_number=1,
            observed_monotonic=700.0,
            stage=LearningLifecycleStage.MEMORY_CLEANUP,
            status=LearningLifecycleStatus.FAILED,
            reason=LearningPartialSubreason.RECONCILIATION_HARNESS_FAILED,
        ),
    )

    trace_path = writer.root / "runs/001/position-lifecycle.jsonl"
    physical_lines = trace_path.read_text().splitlines()
    assert len(physical_lines) == 1
    payload = json.loads(physical_lines[0])
    assert payload == {
        "artifact_kind": "position_lifecycle",
        "formal_score_allowed": False,
        "observed_monotonic": 700.0,
        "run_id": "run-safe",
        "reason": "reconciliation_harness_failed",
        "schema_version": "agent-memory-lab.learning-position-lifecycle-trace/v2",
        "sequence_number": 1,
        "stage": "memory_cleanup",
        "status": "failed",
        "task_position": 1,
    }


@pytest.mark.parametrize(
    "stage,status,reason",
    (
        (
            LearningLifecycleStage.MEMORY_CLEANUP,
            LearningLifecycleStatus.FAILED,
            "private cleanup detail",
        ),
        (
            LearningLifecycleStage.MEMORY_CLEANUP,
            LearningLifecycleStatus.SUCCEEDED,
            LearningPartialSubreason.RECONCILIATION_HARNESS_FAILED,
        ),
        (
            LearningLifecycleStage.FINALIZATION,
            LearningLifecycleStatus.FAILED,
            LearningPartialSubreason.RECONCILIATION_HARNESS_FAILED,
        ),
    ),
)
def test_position_lifecycle_reason_projection_fails_closed(
    stage: LearningLifecycleStage,
    status: LearningLifecycleStatus,
    reason: object,
) -> None:
    with pytest.raises(ValueError, match="reason"):
        LearningLifecycleObservation(
            sequence_number=1,
            observed_monotonic=700.0,
            stage=stage,
            status=status,
            reason=reason,  # type: ignore[arg-type]
        )


@pytest.fixture(scope="module")
def admitted_inputs():
    suite_bytes = LEARNING_SUITE.read_bytes()
    expanded = expand_benchmark_suite(LEARNING_SUITE, SCENARIOS)
    long_expanded = expand_benchmark_suite(LONG_SUITE, SCENARIOS)
    catalog = load_evaluator_catalog(CATALOG, expanded_suite=long_expanded)
    runtime = load_available_learning_runtime()
    construction = runtime.execution_environment_runtime.construction_spec
    profiles = build_learning_gateway_profile_set(construction)
    image_by_agent = {
        binding.coding_agent_id: binding.image.image_content_id.removeprefix("sha256:")
        for binding in construction.agent_images
    }
    provider_by_agent = {agent.coding_agent_id: agent.provider_id for agent in runtime.agents}
    invocation_by_agent = {
        "claude-code": CLAUDE_LEARNING_GATEWAY_INVOCATION_PROFILE_CONTENT_SHA256,
        "codex": CODEX_LEARNING_GATEWAY_INVOCATION_PROFILE_CONTENT_SHA256,
    }
    phase_policy = {
        LearningWorkPhase.DIAGNOSTIC: expanded.suite.learning_policy.diagnostic,
        LearningWorkPhase.CAPTURE: expanded.suite.learning_policy.capture,
    }
    evidence = []
    for phase_profiles in profiles:
        agent = phase_profiles.diagnostic.coding_agent_id
        for phase in LearningWorkPhase:
            gateway = phase_profiles.for_phase(phase)
            policy = phase_policy[phase]
            adapter = next(
                item
                for item in canonical_learning_agent_adapter_bindings()
                if item.coding_agent_id == agent
            )
            evidence.append(
                LearningFreshRuntimeEvidence(
                    schema_version=LEARNING_FRESH_RUNTIME_EVIDENCE_SCHEMA_VERSION,
                    evidence_id=f"test-live:{agent}:{phase.value}",
                    coding_agent_id=agent,
                    provider_id=provider_by_agent[agent],
                    phase=phase,
                    requested_model_id=gateway.model_runtime.requested_model_id,
                    resolved_model_id=gateway.model_runtime.resolved_model_id,
                    model_request_parameters=(gateway.model_runtime.model_request_parameters),
                    reasoning_effort=policy.effort,
                    absolute_timeout_seconds=policy.absolute_timeout_seconds,
                    no_progress_timeout_seconds=policy.no_progress_timeout_seconds,
                    invocation_profile_sha256=invocation_by_agent[agent],
                    agent_image_sha256=image_by_agent[agent],
                    adapter_profile_sha256=(
                        adapter.diagnostic_handle_adapter_sha256
                        if phase is LearningWorkPhase.DIAGNOSTIC
                        else adapter.capture_operation_adapter_sha256
                    ),
                    gateway_sidecar_source_sha256=(
                        PRODUCTION_GATEWAY_SIDECAR_SOURCE_SHA256
                    ),
                    provider_session_freshness_proven=True,
                    cancellable_operation_proven=True,
                    credential_payload_persisted=False,
                    provider_payload_persisted=False,
                    collected_at_utc=NOW,
                    expires_at_utc=NOW + timedelta(hours=6),
                    passed=True,
                )
            )
    evidence_bytes = tuple(encode_learning_fresh_runtime_evidence(item) for item in evidence)
    protocol = build_exact_learning_production_protocol_manifest(
        suite_bytes=suite_bytes,
        expanded_suite=expanded,
        evaluator_catalog=catalog,
        runtime_bindings=build_learning_runtime_bindings(
            fresh_runtime_evidence_bytes=evidence_bytes,
            construction_spec=construction,
        ),
        plan_id="learning-v1-production-dispatch-test",
        randomization_seed=731,
    )
    manifest = build_learning_production_manifest(
        protocol_manifest_bytes=encode_learning_protocol_manifest(protocol),
        agent_adapters=canonical_learning_agent_adapter_bindings(),
        evaluator_adapter=canonical_learning_evaluator_adapter_binding(construction),
        execution_adapter=canonical_learning_execution_adapter_binding(),
        fresh_runtime_evidence_bytes=evidence_bytes,
        created_at_utc=NOW,
        now_utc=NOW,
    )
    return (
        suite_bytes,
        expanded,
        runtime,
        encode_learning_production_manifest(manifest),
        evidence_bytes,
    )


def test_closed_loop_static_scope_is_checked_before_fresh_provider_work(
    admitted_inputs,
) -> None:
    suite_bytes, expanded, runtime, manifest_bytes, _evidence_bytes = admitted_inputs
    authorization = build_learning_closed_loop_authorization(
        decode_learning_production_manifest(manifest_bytes),
        authorization_id="learning-v1-static-preflight-test",
    )

    assert require_learning_closed_loop_static_scope(
        authorization,
        suite_bytes=suite_bytes,
        expanded_suite=expanded,
        runtime=runtime,
    ) == authorization

    with pytest.raises(ValueError, match="suite scope drifted before provider work"):
        require_learning_closed_loop_static_scope(
            authorization,
            suite_bytes=suite_bytes + b"\n",
            expanded_suite=expanded,
            runtime=runtime,
        )


def test_closed_loop_cycle_hands_exact_sha_to_dispatch_without_a_second_grant(
    tmp_path: Path,
    admitted_inputs,
) -> None:
    suite_bytes, expanded, runtime, manifest_bytes, _evidence_bytes = admitted_inputs
    manifest = decode_learning_production_manifest(manifest_bytes)
    authorization_bytes = encode_learning_closed_loop_authorization(
        build_learning_closed_loop_authorization(
            manifest,
            authorization_id="learning-v1-cycle-controller-test",
        )
    )
    authorization_sha256 = hashlib.sha256(authorization_bytes).hexdigest()
    journal = LearningClosedLoopJournal.initialize(
        root=tmp_path / "journal",
        authorization_bytes=authorization_bytes,
        authorized_authorization_sha256=authorization_sha256,
        observed_at_utc=NOW,
    )
    prepared = PreparedLearningProduction(
        suite_bytes=suite_bytes,
        expanded_suite=expanded,
        runtime=runtime,
        manifest=manifest,
        manifest_bytes=manifest_bytes,
        manifest_sha256=hashlib.sha256(manifest_bytes).hexdigest(),
    )
    results = tuple(_finished(plan) for plan in manifest.protocol_manifest.runs)
    lane_by_run = {
        run_id: lane.lane_id
        for lane in manifest.protocol_manifest.lane_protocol.lanes
        for run_id in lane.ordered_run_ids
    }
    states = tuple(
        LearningProductionRunPublicState(
            run_id=plan.run_id,
            planned_ordinal=plan.planned_ordinal,
            lane_id=lane_by_run[plan.run_id],
            planned=True,
            started=True,
            completed=True,
            partial=False,
            not_started=False,
            completed_position_count=len(plan.positions),
            solved_position_count=len(plan.positions),
            unsolved_position_count=0,
            typed_failure_reason=None,
            observability=None,
            result_seal=None,
        )
        for plan in manifest.protocol_manifest.runs
    )
    observed_dispatch_sha256 = []

    def dispatch(_prepared, exact_manifest_sha256):
        observed_dispatch_sha256.append(exact_manifest_sha256)
        return LearningProductionDispatchResult(
            production_manifest_sha256=exact_manifest_sha256,
            artifact_root=tmp_path / "dispatch",
            results=results,
            states=states,
            failures=(),
            report=summarize_learning_experiment(
                manifest.protocol_manifest,
                results,
            ),
        )

    outcome = execute_learning_closed_loop_cycle(
        journal=journal,
        authorization_bytes=authorization_bytes,
        authorized_authorization_sha256=authorization_sha256,
        suite_bytes=suite_bytes,
        expanded_suite=expanded,
        runtime=runtime,
        now_utc=lambda: NOW,
        probe_operation=lambda: object(),
        prepare_operation=lambda _probe: prepared,
        dispatch_operation=dispatch,
    )

    assert observed_dispatch_sha256 == [prepared.manifest_sha256]
    assert outcome.terminal_event.stage is LearningClosedLoopStage.EXPERIMENT_COMPLETED
    assert len(journal.events) == 7


def test_closed_loop_cycle_rejects_bad_outer_grant_before_probe(
    tmp_path: Path,
    admitted_inputs,
) -> None:
    suite_bytes, expanded, runtime, manifest_bytes, _evidence_bytes = admitted_inputs
    authorization_bytes = encode_learning_closed_loop_authorization(
        build_learning_closed_loop_authorization(
            decode_learning_production_manifest(manifest_bytes),
            authorization_id="learning-v1-cycle-controller-test",
        )
    )
    authorization_sha256 = hashlib.sha256(authorization_bytes).hexdigest()
    journal = LearningClosedLoopJournal.initialize(
        root=tmp_path / "journal",
        authorization_bytes=authorization_bytes,
        authorized_authorization_sha256=authorization_sha256,
        observed_at_utc=NOW,
    )
    probe_called = False

    def probe():
        nonlocal probe_called
        probe_called = True
        return object()

    with pytest.raises(ValueError, match="closed-loop authorization is absent"):
        execute_learning_closed_loop_cycle(
            journal=journal,
            authorization_bytes=authorization_bytes,
            authorized_authorization_sha256="0" * 64,
            suite_bytes=suite_bytes,
            expanded_suite=expanded,
            runtime=runtime,
            now_utc=lambda: NOW,
            probe_operation=probe,
            prepare_operation=lambda _probe: None,
            dispatch_operation=lambda _prepared, _sha256: None,
        )

    assert probe_called is False
    assert len(journal.events) == 1


def _finished(plan) -> LearningSequenceFinished:
    return LearningSequenceFinished(
        run_id=plan.run_id,
        run_plan_sha256=learning_run_plan_sha256(plan),
        positions=tuple(
            _solved_position(
                plan,
                position,
                candidate_tree_sha256=hashlib.sha256(
                    f"{plan.run_id}:{position}".encode("utf-8")
                ).hexdigest(),
            )
            for position in plan.task_positions
        ),
        learning_traces=(),
    )


def test_exact_transient_cleanup_removes_frozen_read_only_tree(
    tmp_path: Path,
) -> None:
    run_root = tmp_path / "run-001"
    run_root.mkdir()
    frozen_candidate = run_root / "candidate.py"
    frozen_candidate.write_text("public fixture\n")
    frozen_candidate.chmod(0o400)
    run_root.chmod(0o500)

    try:
        remove_learning_transient_tree(run_root)
    finally:
        if run_root.exists():
            run_root.chmod(0o700)

    assert not run_root.exists()


def test_frozen_learning_environment_factory_composes_without_auth_action(
    admitted_inputs,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _suite_bytes, expanded, runtime, manifest_bytes, _evidence_bytes = admitted_inputs
    manifest = decode_learning_production_manifest(manifest_bytes)
    plan = manifest.protocol_manifest.runs[0]
    scenario = next(
        item for item in expanded.repository_scenarios if item.scenario_id == plan.scenario_id
    )
    agent = next(item for item in runtime.agents if item.coding_agent_id == plan.coding_agent_id)
    evaluator = runtime.execution_environment_runtime.construction_spec.evaluator
    secret_filter = RejectingExactValueRunRecordSecretFilter()
    cleanup = []
    profiles = next(
        item
        for item in build_learning_gateway_profile_set(
            runtime.execution_environment_runtime.construction_spec
        )
        if item.diagnostic.coding_agent_id == plan.coding_agent_id
    )

    def auth_action_forbidden(*_args, **_kwargs):
        raise AssertionError("learning environment composition cannot perform auth")

    monkeypatch.setattr(ProjectOAuthKeychainStore, "require_ready", auth_action_forbidden)
    monkeypatch.setattr(ProjectOAuthKeychainStore, "acquire", auth_action_forbidden)

    environment = runtime.execution_environment_runtime.create_learning(
        LearningRunEnvironmentRequest(
            run_id=plan.run_id,
            coding_agent_id=plan.coding_agent_id,
            scenario=scenario,
            agent_image=agent.image,
            evaluator_catalog=evaluator.catalog,
            learning_gateway_profiles=profiles,
            register_secret_values=secret_filter.register_secret_values,
            register_owned_secret_values=secret_filter.register_owned_secret_values,
            secret_registry=secret_filter.credential_secret_registry_capability(),
            register_environment_cleanup=cleanup.append,
        )
    )

    assert environment.agent_image_content_id == agent.image.image_content_id
    assert len(environment.evaluator_image_content_ids) > 0
    assert len(cleanup) == 1


def test_application_composes_the_same_exact_manifest_from_safe_phase_evidence(
    admitted_inputs,
) -> None:
    _suite_bytes, _expanded, runtime, manifest_bytes, evidence_bytes = admitted_inputs

    prepared = prepare_learning_production(
        fresh_runtime_evidence_bytes=evidence_bytes,
        created_at_utc=NOW,
        now_utc=NOW,
        runtime=runtime,
        plan_id="learning-v1-production-dispatch-test",
        randomization_seed=731,
    )

    assert prepared.manifest_bytes == manifest_bytes
    assert prepared.manifest_sha256 == hashlib.sha256(manifest_bytes).hexdigest()
    assert prepared.manifest.production_execution_admitted is True
    assert prepared.manifest.formal_score_allowed is False


def test_exact_authorization_precedes_artifact_creation_and_full_two_lane_cover(
    tmp_path: Path,
    admitted_inputs,
) -> None:
    suite_bytes, expanded, runtime, manifest_bytes, _evidence_bytes = admitted_inputs
    public = tmp_path / "public"
    private = tmp_path / "private"
    with pytest.raises(ValueError, match="authorization"):
        LearningProductionDispatcher(
            production_manifest_bytes=manifest_bytes,
            suite_bytes=suite_bytes,
            expanded_suite=expanded,
            runtime=runtime,
            artifact_root=public,
            transient_root=private,
            authorized_manifest_sha256="0" * 64,
            now_utc=NOW,
            run_executor=lambda **values: _finished(values["plan"]),
        )
    assert not public.exists()
    assert not private.exists()

    active = 0
    maximum_active = 0
    active_by_agent = {"claude-code": 0, "codex": 0}
    starts_by_agent = {"claude-code": [], "codex": []}
    lock = threading.Lock()
    first_run_barrier = threading.Barrier(2)

    def execute(**values):
        nonlocal active, maximum_active
        plan = values["plan"]
        values["diagnostic_activity_observer"](
            1,
            1,
            DiagnosticActivityObservation(
                sequence_number=1,
                source_sequence_number=1,
                observed_monotonic=10.0,
                source=DiagnosticActivitySource.MODEL_GATEWAY,
                kind=DiagnosticActivityKind.MODEL_REQUEST_ADMITTED,
                trusted_progress_sequence_number=None,
            ),
        )
        values["capture_activity_observer"](
            1,
            DiagnosticActivityObservation(
                sequence_number=1,
                source_sequence_number=1,
                observed_monotonic=20.0,
                source=DiagnosticActivitySource.MODEL_GATEWAY,
                kind=DiagnosticActivityKind.MODEL_REQUEST_ADMITTED,
                trusted_progress_sequence_number=None,
            ),
        )
        with lock:
            active += 1
            active_by_agent[plan.coding_agent_id] += 1
            maximum_active = max(maximum_active, active)
            assert active_by_agent[plan.coding_agent_id] == 1
            starts_by_agent[plan.coding_agent_id].append(plan.run_id)
            first_for_agent = len(starts_by_agent[plan.coding_agent_id]) == 1
        if first_for_agent:
            first_run_barrier.wait(timeout=2)
        time.sleep(0.001)
        result = _finished(plan)
        with lock:
            active_by_agent[plan.coding_agent_id] -= 1
            active -= 1
        return result

    result = LearningProductionDispatcher(
        production_manifest_bytes=manifest_bytes,
        suite_bytes=suite_bytes,
        expanded_suite=expanded,
        runtime=runtime,
        artifact_root=public,
        transient_root=private,
        authorized_manifest_sha256=hashlib.sha256(manifest_bytes).hexdigest(),
        now_utc=NOW,
        run_executor=execute,
    ).execute()

    assert len(result.results) == 24
    assert len(result.states) == 24
    assert all(state.completed for state in result.states)
    assert result.failures == ()
    assert result.report is not None
    assert result.report.formal_score_allowed is False
    assert maximum_active == 2
    assert result.report.completed_run_count == 24
    protocol = json.loads((public / "protocol-manifest.json").read_text())
    for lane in protocol["lane_protocol"]["lanes"]:
        assert starts_by_agent[lane["coding_agent_id"]] == lane["ordered_run_ids"]
    assert (public / "non-formal-learning-report.json").is_file()
    diagnostic_lines = (
        public / "runs/001/diagnostic-activity.jsonl"
    ).read_text().splitlines()
    assert len(diagnostic_lines) == 1
    trace = json.loads(diagnostic_lines[0])
    assert trace == {
        "artifact_kind": "diagnostic_activity",
        "attempt_number": 1,
        "formal_score_allowed": False,
        "kind": "model_request_admitted",
        "observed_monotonic": 10.0,
        "run_id": decode_learning_production_manifest(manifest_bytes)
        .protocol_manifest.runs[0]
        .run_id,
        "schema_version": "agent-memory-lab.learning-diagnostic-live-trace/v1",
        "sequence_number": 1,
        "source": "model_gateway",
        "source_sequence_number": 1,
        "task_position": 1,
        "trusted_progress_sequence_number": None,
    }
    capture_lines = (public / "runs/001/capture-activity.jsonl").read_text().splitlines()
    assert len(capture_lines) == 1
    capture_trace = json.loads(capture_lines[0])
    assert capture_trace == {
        "artifact_kind": "capture_activity",
        "formal_score_allowed": False,
        "kind": "model_request_admitted",
        "observed_monotonic": 20.0,
        "run_id": decode_learning_production_manifest(manifest_bytes)
        .protocol_manifest.runs[0]
        .run_id,
        "schema_version": "agent-memory-lab.learning-capture-live-trace/v1",
        "sequence_number": 1,
        "source": "model_gateway",
        "source_sequence_number": 1,
        "task_position": 1,
        "trusted_progress_sequence_number": None,
    }
    assert not private.exists()


def test_dispatch_rejects_relative_roots_before_artifact_creation(
    tmp_path: Path,
    admitted_inputs,
) -> None:
    suite_bytes, expanded, runtime, manifest_bytes, _evidence_bytes = admitted_inputs
    cases = (
        (Path("relative-public"), tmp_path / "absolute-private"),
        (tmp_path / "absolute-public", Path("relative-private")),
    )

    for artifact_root, transient_root in cases:
        with pytest.raises(ValueError, match="absolute Paths"):
            LearningProductionDispatcher(
                production_manifest_bytes=manifest_bytes,
                suite_bytes=suite_bytes,
                expanded_suite=expanded,
                runtime=runtime,
                artifact_root=artifact_root,
                transient_root=transient_root,
                authorized_manifest_sha256=hashlib.sha256(manifest_bytes).hexdigest(),
                now_utc=NOW,
                run_executor=lambda **values: _finished(values["plan"]),
            )

        assert not artifact_root.exists()
        assert not transient_root.exists()


def test_partial_stops_new_runs_and_never_generates_report(
    tmp_path: Path,
    admitted_inputs,
) -> None:
    suite_bytes, expanded, runtime, manifest_bytes, _evidence_bytes = admitted_inputs
    first_by_agent: dict[str, str] = {}
    started: list[str] = []
    barrier = threading.Barrier(2)
    protocol = json.loads(
        encode_learning_protocol_manifest(
            decode_learning_production_manifest(manifest_bytes).protocol_manifest
        )
    )
    for lane in protocol["lane_protocol"]["lanes"]:
        first_by_agent[lane["coding_agent_id"]] = lane["ordered_run_ids"][0]

    def execute(**values):
        plan = values["plan"]
        started.append(plan.run_id)
        barrier.wait(timeout=2)
        if plan.coding_agent_id == "claude-code":
            return replace(
                _partial_result(
                    plan,
                    active_task_position=1,
                    active_candidate_tree_sha256="a" * 64,
                ),
                failure_code=LearningPartialReason.POSITION_CLOSE_UNPROVEN,
                close_evidence=None,
            )
        time.sleep(0.02)
        return _finished(plan)

    public = tmp_path / "public"
    result = LearningProductionDispatcher(
        production_manifest_bytes=manifest_bytes,
        suite_bytes=suite_bytes,
        expanded_suite=expanded,
        runtime=runtime,
        artifact_root=public,
        transient_root=tmp_path / "private",
        authorized_manifest_sha256=hashlib.sha256(manifest_bytes).hexdigest(),
        now_utc=NOW,
        run_executor=execute,
    ).execute()

    assert set(started) == set(first_by_agent.values())
    assert any(type(item) is LearningSequencePartial for item in result.results)
    assert result.report is None
    assert not (public / "non-formal-learning-report.json").exists()
    status = json.loads((public / "dispatch-status.json").read_text())
    assert sum(item["started"] for item in status["runs"]) == 2
    assert sum(item["not_started"] for item in status["runs"]) == 22
    partial_state = next(item for item in status["runs"] if item["partial"])
    assert partial_state["typed_failure_reason"] == "position_close_unproven"
    assert partial_state["observability"]["partial_reason"] == (
        "position_close_unproven"
    )
    assert partial_state["observability"]["agent_timing"]["measured_count"] == 1
    assert status["formal_score_allowed"] is False


def test_safe_partial_continues_all_runs_without_cancelling_in_flight_peer(
    tmp_path: Path,
    admitted_inputs,
) -> None:
    suite_bytes, expanded, runtime, manifest_bytes, _evidence_bytes = admitted_inputs
    barrier = threading.Barrier(2)
    partial_returned = threading.Event()
    peer_observed_cancellation: list[bool] = []
    started: list[str] = []
    partial_run_id: list[str] = []

    def execute(**values):
        plan = values["plan"]
        started.append(plan.run_id)
        if len(started) <= 2:
            barrier.wait(timeout=2)
        if plan.coding_agent_id == "claude-code" and not partial_run_id:
            partial_run_id.append(plan.run_id)
            partial_returned.set()
            return _partial_result(
                plan,
                active_task_position=1,
                active_candidate_tree_sha256="a" * 64,
            )
        if plan.coding_agent_id == "codex" and not peer_observed_cancellation:
            assert partial_returned.wait(timeout=2)
            peer_observed_cancellation.append(values["pause_signal"].wait(timeout=0.5))
        return _finished(plan)

    result = LearningProductionDispatcher(
        production_manifest_bytes=manifest_bytes,
        suite_bytes=suite_bytes,
        expanded_suite=expanded,
        runtime=runtime,
        artifact_root=tmp_path / "public",
        transient_root=tmp_path / "private",
        authorized_manifest_sha256=hashlib.sha256(manifest_bytes).hexdigest(),
        now_utc=NOW,
        run_executor=execute,
    ).execute()

    assert peer_observed_cancellation == [False]
    assert len(started) == 24
    assert sum(type(item) is LearningSequencePartial for item in result.results) == 1
    assert sum(type(item) is LearningSequenceFinished for item in result.results) == 23
    assert result.report is None


def test_isolation_safe_partial_continues_without_claiming_protocol_close(
    tmp_path: Path,
    admitted_inputs,
) -> None:
    suite_bytes, expanded, runtime, manifest_bytes, _evidence_bytes = admitted_inputs
    started: list[str] = []
    partial_run_id: list[str] = []

    def execute(**values):
        plan = values["plan"]
        started.append(plan.run_id)
        if plan.coding_agent_id == "claude-code" and not partial_run_id:
            partial_run_id.append(plan.run_id)
            baseline = _partial_result(
                plan,
                active_task_position=1,
                active_candidate_tree_sha256="a" * 64,
            )
            assert baseline.close_evidence is not None
            close = replace(
                baseline.close_evidence,
                agent_phase_close_completed=False,
                agent_write_grant_revoked=False,
                finalization_completed=False,
                finalization_failure_reason=(
                    LearningFinalizationFailureReason.ENVIRONMENT_PHASE_ENTER_FAILED
                ),
                agent_phase_close_failure_category=(
                    LearningAgentPhaseCloseFailureCategory.OPERATION_FAILED
                ),
                agent_phase_close_failed_operation=(
                    LearningAgentPhaseCloseOperation.USAGE_SEALED
                ),
                agent_phase_close_failure_reason=(
                    AgentPhaseCloseFailureReason.RESPONSE_MODEL_INEXACT
                ),
            )
            assert close.continuation_safe is False
            assert close.isolation_continuation_safe is True
            return replace(
                baseline,
                failure_code=LearningPartialReason.POSITION_CLOSE_UNPROVEN,
                close_evidence=close,
            )
        return _finished(plan)

    result = LearningProductionDispatcher(
        production_manifest_bytes=manifest_bytes,
        suite_bytes=suite_bytes,
        expanded_suite=expanded,
        runtime=runtime,
        artifact_root=tmp_path / "public",
        transient_root=tmp_path / "private",
        authorized_manifest_sha256=hashlib.sha256(manifest_bytes).hexdigest(),
        now_utc=NOW,
        run_executor=execute,
    ).execute()

    assert len(started) == 24
    assert sum(type(item) is LearningSequencePartial for item in result.results) == 1
    assert sum(type(item) is LearningSequenceFinished for item in result.results) == 23
    assert result.report is None


def test_partial_closes_admission_before_cleanup_and_publication(
    tmp_path: Path,
    admitted_inputs,
) -> None:
    suite_bytes, expanded, runtime, manifest_bytes, _evidence_bytes = admitted_inputs
    barrier = threading.Barrier(2)
    cleanup_entered = threading.Event()
    peer_first_returning = threading.Event()
    peer_second_started = threading.Event()
    second_started_during_cleanup: list[bool] = []
    starts_by_agent = {"claude-code": 0, "codex": 0}

    def execute(**values):
        plan = values["plan"]
        starts_by_agent[plan.coding_agent_id] += 1
        if starts_by_agent[plan.coding_agent_id] == 1:
            barrier.wait(timeout=2)
        if plan.coding_agent_id == "claude-code" and starts_by_agent["claude-code"] == 1:
            return _partial_result(
                plan,
                active_task_position=1,
                active_candidate_tree_sha256="a" * 64,
            )
        if starts_by_agent[plan.coding_agent_id] == 1:
            assert cleanup_entered.wait(timeout=2)
            peer_first_returning.set()
        else:
            peer_second_started.set()
        return _finished(plan)

    dispatcher = LearningProductionDispatcher(
        production_manifest_bytes=manifest_bytes,
        suite_bytes=suite_bytes,
        expanded_suite=expanded,
        runtime=runtime,
        artifact_root=tmp_path / "public",
        transient_root=tmp_path / "private",
        authorized_manifest_sha256=hashlib.sha256(manifest_bytes).hexdigest(),
        now_utc=NOW,
        run_executor=execute,
    )

    def cleanup_while_peer_finishes(_commands) -> bool:
        cleanup_entered.set()
        assert peer_first_returning.wait(timeout=2)
        second_started_during_cleanup.append(peer_second_started.wait(timeout=0.2))
        return True

    dispatcher._emergency_cleanup = cleanup_while_peer_finishes
    result = dispatcher.execute()

    assert second_started_during_cleanup == [False]
    assert starts_by_agent == {"claude-code": 12, "codex": 12}
    assert sum(type(item) is LearningSequencePartial for item in result.results) == 1
    assert sum(type(item) is LearningSequenceFinished for item in result.results) == 23
