from __future__ import annotations

import hashlib
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from inspect import signature

import pytest

from agent_memory_lab.experiment_orchestrator.learning_manifest import (
    LearningProtocolManifest,
    LearningScheduleScope,
    encode_learning_protocol_manifest,
)
from agent_memory_lab.experiment_orchestrator.learning_closed_loop_authorization import (
    authorize_learning_production_manifest,
    build_learning_closed_loop_authorization,
    encode_learning_closed_loop_authorization,
    require_learning_closed_loop_authorization,
    require_learning_closed_loop_runtime_scope,
)
from agent_memory_lab.experiment_orchestrator.learning_production_admission import (
    build_learning_production_manifest,
    decode_learning_production_manifest,
    encode_learning_production_manifest,
    require_current_learning_production_admission,
)
from agent_memory_lab.experiment_orchestrator.learning_production_probe import (
    LearningRuntimeProbeResult,
    write_learning_runtime_probe_evidence,
)
from agent_memory_lab.experiment_orchestrator.learning_production_runtime import (
    build_fresh_learning_runtime_evidence,
)
from agent_memory_lab.models.experiment import (
    FormalExecutionDispatchPolicy,
    FormalExecutionLane,
    FormalExecutionLaneProtocol,
    ModelRequestParameter,
)
from agent_memory_lab.models.learning_evidence import EvaluationSemanticCommitment
from agent_memory_lab.models.learning_plan import LearningPositionPlan, LearningRunPlan
from agent_memory_lab.models.learning_production import (
    LEARNING_FRESH_RUNTIME_EVIDENCE_SCHEMA_VERSION,
    MAX_LEARNING_RUNTIME_EVIDENCE_VALIDITY,
    LearningFreshRuntimeEvidence,
    LearningProductionAgentAdapterBinding,
    LearningProductionExecutionAdapterBinding,
    LearningProductionEvaluatorAdapterBinding,
    encode_learning_fresh_runtime_evidence,
)
from agent_memory_lab.models.learning_protocol import (
    CANONICAL_LEARNING_V1_POLICY,
    LEARNING_CAPTURE_PROMPT_TEMPLATE_SHA256,
    LearningPhaseEffort,
)
from agent_memory_lab.models.learning_runtime import (
    LearningPhaseRuntimeProfile,
    LearningRuntimeBinding,
    LearningWorkPhase,
)
from agent_memory_lab.models.policies import PhaseDeadlinePolicy

NOW = datetime(2026, 8, 2, 12, 0, tzinfo=UTC)


def test_fresh_probe_validity_survives_bounded_asynchronous_authorization() -> None:
    validity = signature(build_fresh_learning_runtime_evidence).parameters[
        "validity"
    ].default

    assert validity == MAX_LEARNING_RUNTIME_EVIDENCE_VALIDITY
    assert validity == timedelta(hours=24)


def _fresh_evidence(
    agent: str,
    provider: str,
    phase: LearningWorkPhase,
    *,
    collected_at: datetime = NOW,
) -> LearningFreshRuntimeEvidence:
    diagnostic = phase is LearningWorkPhase.DIAGNOSTIC
    model_request_parameters = (
        (
            ModelRequestParameter("max_tokens", 32000),
            ModelRequestParameter(
                "thinking_budget_tokens",
                31999,
            ),
        )
        if agent == "claude-code"
        else (
            ModelRequestParameter("parallel_tool_calls", False),
            ModelRequestParameter(
                "reasoning_effort",
                "medium" if diagnostic else "low",
            ),
            ModelRequestParameter("verbosity", "low"),
        )
    )
    return LearningFreshRuntimeEvidence(
        schema_version=LEARNING_FRESH_RUNTIME_EVIDENCE_SCHEMA_VERSION,
        evidence_id=f"fresh-runtime:{agent}:{phase.value}:20260802",
        coding_agent_id=agent,
        provider_id=provider,
        phase=phase,
        requested_model_id=("claude-opus-4-1" if agent == "claude-code" else "gpt-5.6-sol"),
        resolved_model_id=("claude-opus-4-1" if agent == "claude-code" else "gpt-5.6-sol"),
        model_request_parameters=model_request_parameters,
        reasoning_effort=(LearningPhaseEffort.MEDIUM if diagnostic else LearningPhaseEffort.LOW),
        absolute_timeout_seconds=1800 if diagnostic else 90,
        no_progress_timeout_seconds=600 if diagnostic else None,
        invocation_profile_sha256=("1" if diagnostic else "2") * 64,
        agent_image_sha256="a" * 64,
        adapter_profile_sha256=("d" if diagnostic else "e") * 64,
        gateway_sidecar_source_sha256="7" * 64,
        provider_session_freshness_proven=True,
        cancellable_operation_proven=True,
        credential_payload_persisted=False,
        provider_payload_persisted=False,
        collected_at_utc=collected_at,
        expires_at_utc=collected_at + timedelta(hours=6),
        passed=True,
    )


def _protocol_manifest(
    evidence: tuple[LearningFreshRuntimeEvidence, ...],
) -> LearningProtocolManifest:
    semantics = EvaluationSemanticCommitment(
        evaluator_id="swebench",
        evaluator_runtime_sha256="5" * 64,
        evaluator_configuration_sha256="6" * 64,
        invocation_plan_sha256="7" * 64,
        authoritative_guard_assets_sha256="8" * 64,
        evaluation_request_context_sha256="9" * 64,
    )
    providers = {"claude-code": "anthropic", "codex": "codex"}
    runs = tuple(
        LearningRunPlan(
            run_id=f"learning-run-{ordinal}",
            planned_ordinal=ordinal,
            scenario_id="scenario-1",
            scenario_content_sha256="b" * 64,
            coding_agent_id=agent,
            variant_id="none",
            mechanism_id="none",
            repetition=1,
            positions=(LearningPositionPlan(1, "task-1", semantics),),
        )
        for ordinal, agent in enumerate(("claude-code", "codex"), start=1)
    )
    bindings = []
    for agent in ("claude-code", "codex"):
        agent_evidence = tuple(item for item in evidence if item.coding_agent_id == agent)
        bindings.append(
            LearningRuntimeBinding(
                coding_agent_id=agent,
                provider_id=providers[agent],
                profiles=tuple(
                    LearningPhaseRuntimeProfile(
                        phase=item.phase,
                        requested_model_id=item.requested_model_id,
                        resolved_model_id=item.resolved_model_id,
                        reasoning_effort=item.reasoning_effort,
                        absolute_timeout_seconds=item.absolute_timeout_seconds,
                        no_progress_timeout_seconds=item.no_progress_timeout_seconds,
                        invocation_profile_sha256=item.invocation_profile_sha256,
                        live_evidence_sha256=hashlib.sha256(
                            encode_learning_fresh_runtime_evidence(item)
                        ).hexdigest(),
                    )
                    for item in agent_evidence
                ),
            )
        )
    lanes = tuple(
        FormalExecutionLane(
            lane_id=f"lane:{providers[run.coding_agent_id]}:{run.coding_agent_id}",
            lane_ordinal=run.planned_ordinal,
            coding_agent_id=run.coding_agent_id,
            provider_id=providers[run.coding_agent_id],
            ordered_run_ids=(run.run_id,),
        )
        for run in runs
    )
    return LearningProtocolManifest(
        schema_version=1,
        suite_id="learning-v1",
        suite_version="1.0.0",
        suite_content_sha256="c" * 64,
        scoring_protocol_id="evaluation-driven-learning-v1",
        coding_agent_ids=("claude-code", "codex"),
        runs=runs,
        lane_protocol=FormalExecutionLaneProtocol(
            dispatch_policy=FormalExecutionDispatchPolicy.PROVIDER_LANES_FIFO,
            max_concurrent_benchmark_runs=2,
            max_concurrent_per_lane=1,
            strict_serial_per_provider=True,
            lanes=lanes,
        ),
        learning_policy=CANONICAL_LEARNING_V1_POLICY,
        phase_deadline_policy=PhaseDeadlinePolicy(120, 60, 60, 190, 10, 60, 60, 60),
        runtime_bindings=tuple(bindings),
        capture_prompt_sha256=LEARNING_CAPTURE_PROMPT_TEMPLATE_SHA256,
        evaluation_reuse_policy_id="exact-candidate-semantics-v1",
        timing_evidence_schema_id="measured-reused-not-run-v1",
        schedule_scope=LearningScheduleScope.FULL_DECLARED_MATRIX,
    )


def _agent_adapters() -> tuple[LearningProductionAgentAdapterBinding, ...]:
    return tuple(
        LearningProductionAgentAdapterBinding(
            coding_agent_id=agent,
            diagnostic_handle_adapter_id=f"{agent}-learning-diagnostic-v1",
            diagnostic_handle_adapter_sha256="d" * 64,
            capture_operation_adapter_id=f"{agent}-learning-capture-v1",
            capture_operation_adapter_sha256="e" * 64,
            capture_workspace_adapter_id=f"{agent}-capture-workspace-v1",
            capture_workspace_adapter_sha256="c" * 64,
            session_close_adapter_id=f"{agent}-learning-close-v1",
            session_close_adapter_sha256="f" * 64,
        )
        for agent in ("claude-code", "codex")
    )


def _evaluator_adapter() -> LearningProductionEvaluatorAdapterBinding:
    return LearningProductionEvaluatorAdapterBinding(
        evaluator_adapter_id="learning-evaluator-operation-v1",
        evaluator_adapter_sha256="0" * 64,
        evaluator_catalog_sha256="1" * 64,
        evaluator_image_sha256s=tuple(
            sorted(hashlib.sha256(str(index).encode()).hexdigest() for index in range(12))
        ),
    )


def _execution_adapter() -> LearningProductionExecutionAdapterBinding:
    return LearningProductionExecutionAdapterBinding(
        position_source_adapter_id="learning-position-source-v1",
        position_source_adapter_sha256="2" * 64,
        environment_factory_adapter_id="learning-environment-factory-v1",
        environment_factory_adapter_sha256="3" * 64,
        gateway_sidecar_source_sha256="7" * 64,
        dispatcher_adapter_id="learning-dispatcher-v1",
        dispatcher_adapter_sha256="4" * 64,
        artifact_writer_adapter_id="learning-artifact-writer-v1",
        artifact_writer_adapter_sha256="5" * 64,
        transient_cleanup_adapter_id="learning-transient-cleanup-v1",
        transient_cleanup_adapter_sha256="6" * 64,
    )


def _admitted_manifest():
    evidence = tuple(
        _fresh_evidence(agent, provider, phase)
        for agent, provider in (("claude-code", "anthropic"), ("codex", "codex"))
        for phase in LearningWorkPhase
    )
    return build_learning_production_manifest(
        protocol_manifest_bytes=encode_learning_protocol_manifest(
            _protocol_manifest(evidence)
        ),
        agent_adapters=_agent_adapters(),
        evaluator_adapter=_evaluator_adapter(),
        execution_adapter=_execution_adapter(),
        fresh_runtime_evidence_bytes=tuple(
            encode_learning_fresh_runtime_evidence(item) for item in evidence
        ),
        created_at_utc=NOW,
        now_utc=NOW,
    )


def test_closed_loop_authorization_preserves_exact_inner_manifest_authorization() -> None:
    manifest = _admitted_manifest()
    manifest_bytes = encode_learning_production_manifest(manifest)
    authorization = build_learning_closed_loop_authorization(
        manifest,
        authorization_id="learning-v1-closed-loop-test",
    )
    authorization_bytes = encode_learning_closed_loop_authorization(authorization)

    actual_manifest_sha256 = authorize_learning_production_manifest(
        authorization_bytes=authorization_bytes,
        authorized_authorization_sha256=hashlib.sha256(authorization_bytes).hexdigest(),
        production_manifest_bytes=manifest_bytes,
        now_utc=NOW,
    )

    assert actual_manifest_sha256 == hashlib.sha256(manifest_bytes).hexdigest()
    assert authorization.allow_production_dispatch is True
    assert authorization.allow_manifest_regeneration is True
    assert authorization.allow_fresh_runtime_probes is True
    assert authorization.allow_typed_stop_repair is True
    assert authorization.allow_existing_source_credential_recovery is True
    assert authorization.allow_interactive_credential_enrollment is False
    assert authorization.allow_h2 is False
    assert authorization.allow_image_mutation is False
    assert authorization.allow_push is False
    assert authorization.formal_score_allowed is False


def test_closed_loop_authorization_rejects_ungranted_authorization_bytes() -> None:
    manifest = _admitted_manifest()
    manifest_bytes = encode_learning_production_manifest(manifest)
    authorization_bytes = encode_learning_closed_loop_authorization(
        build_learning_closed_loop_authorization(
            manifest,
            authorization_id="learning-v1-closed-loop-test",
        )
    )

    with pytest.raises(ValueError, match="closed-loop authorization is absent"):
        authorize_learning_production_manifest(
            authorization_bytes=authorization_bytes,
            authorized_authorization_sha256="0" * 64,
            production_manifest_bytes=manifest_bytes,
            now_utc=NOW,
        )


def test_closed_loop_authorization_can_be_verified_before_provider_work() -> None:
    manifest = _admitted_manifest()
    authorization = build_learning_closed_loop_authorization(
        manifest,
        authorization_id="learning-v1-closed-loop-test",
    )
    authorization_bytes = encode_learning_closed_loop_authorization(authorization)

    assert require_learning_closed_loop_authorization(
        authorization_bytes=authorization_bytes,
        authorized_authorization_sha256=hashlib.sha256(authorization_bytes).hexdigest(),
    ) == authorization

    with pytest.raises(ValueError, match="closed-loop authorization is absent"):
        require_learning_closed_loop_authorization(
            authorization_bytes=authorization_bytes,
            authorized_authorization_sha256="0" * 64,
        )


def test_closed_loop_authorization_binds_provider_model_profiles_before_probes() -> None:
    authorization = build_learning_closed_loop_authorization(
        _admitted_manifest(),
        authorization_id="learning-v1-closed-loop-test",
    )

    assert tuple(
        (profile.coding_agent_id, profile.phase)
        for profile in authorization.runtime_profiles
    ) == tuple(
        (agent, phase)
        for agent in ("claude-code", "codex")
        for phase in LearningWorkPhase
    )
    assert all(
        len(profile.model_request_parameters_sha256) == 64
        for profile in authorization.runtime_profiles
    )
    drifted = (
        replace(authorization.runtime_profiles[0], provider_id="openai"),
        *authorization.runtime_profiles[1:],
    )

    with pytest.raises(ValueError, match="provider/model runtime scope drifted"):
        require_learning_closed_loop_runtime_scope(
            authorization,
            observed_profiles=drifted,
        )

    assert require_learning_closed_loop_runtime_scope(
        authorization,
        observed_profiles=authorization.runtime_profiles,
    ) == authorization


def test_closed_loop_authorization_rejects_manifest_scope_drift() -> None:
    manifest = _admitted_manifest()
    authorization = build_learning_closed_loop_authorization(
        manifest,
        authorization_id="learning-v1-closed-loop-test",
    )
    authorization_bytes = encode_learning_closed_loop_authorization(authorization)
    drifted_protocol = replace(
        manifest.protocol_manifest,
        phase_deadline_policy=replace(
            manifest.protocol_manifest.phase_deadline_policy,
            finalization_timeout_seconds=(
                manifest.protocol_manifest.phase_deadline_policy.finalization_timeout_seconds
                + 1
            ),
        ),
    )
    drifted_protocol_bytes = encode_learning_protocol_manifest(drifted_protocol)
    drifted_manifest = replace(
        manifest,
        protocol_manifest=drifted_protocol,
        protocol_manifest_source_sha256=hashlib.sha256(drifted_protocol_bytes).hexdigest(),
        protocol_manifest_source_byte_count=len(drifted_protocol_bytes),
    )

    with pytest.raises(ValueError, match="closed-loop production scope drifted"):
        authorize_learning_production_manifest(
            authorization_bytes=authorization_bytes,
            authorized_authorization_sha256=hashlib.sha256(
                authorization_bytes
            ).hexdigest(),
            production_manifest_bytes=encode_learning_production_manifest(
                drifted_manifest
            ),
            now_utc=NOW,
        )


def test_closed_loop_authorization_allows_fresh_evidence_rotation_within_scope() -> None:
    manifest = _admitted_manifest()
    authorization = build_learning_closed_loop_authorization(
        manifest,
        authorization_id="learning-v1-closed-loop-test",
    )
    authorization_bytes = encode_learning_closed_loop_authorization(authorization)
    rotated_evidence = tuple(
        replace(
            commitment.evidence,
            evidence_id=(
                f"rotated:{commitment.evidence.coding_agent_id}:"
                f"{commitment.evidence.phase.value}"
            ),
        )
        for commitment in manifest.fresh_runtime_evidence
    )
    rotated_evidence_bytes = tuple(
        encode_learning_fresh_runtime_evidence(item) for item in rotated_evidence
    )
    rotated_runtime_bindings = tuple(
        replace(
            binding,
            profiles=tuple(
                replace(
                    profile,
                    live_evidence_sha256=hashlib.sha256(
                        next(
                            encoded
                            for evidence, encoded in zip(
                                rotated_evidence,
                                rotated_evidence_bytes,
                                strict=True,
                            )
                            if evidence.coding_agent_id == binding.coding_agent_id
                            and evidence.phase is profile.phase
                        )
                    ).hexdigest(),
                )
                for profile in binding.profiles
            ),
        )
        for binding in manifest.protocol_manifest.runtime_bindings
    )
    rotated_protocol = replace(
        manifest.protocol_manifest,
        runtime_bindings=rotated_runtime_bindings,
    )
    rotated_manifest = build_learning_production_manifest(
        protocol_manifest_bytes=encode_learning_protocol_manifest(rotated_protocol),
        agent_adapters=manifest.agent_adapters,
        evaluator_adapter=manifest.evaluator_adapter,
        execution_adapter=manifest.execution_adapter,
        fresh_runtime_evidence_bytes=rotated_evidence_bytes,
        created_at_utc=NOW,
        now_utc=NOW,
    )
    rotated_manifest_bytes = encode_learning_production_manifest(rotated_manifest)

    assert authorize_learning_production_manifest(
        authorization_bytes=authorization_bytes,
        authorized_authorization_sha256=hashlib.sha256(authorization_bytes).hexdigest(),
        production_manifest_bytes=rotated_manifest_bytes,
        now_utc=NOW,
    ) == hashlib.sha256(rotated_manifest_bytes).hexdigest()


def test_exact_production_manifest_admits_only_complete_fresh_cancellable_runtime() -> None:
    evidence = tuple(
        _fresh_evidence(agent, provider, phase)
        for agent, provider in (("claude-code", "anthropic"), ("codex", "codex"))
        for phase in LearningWorkPhase
    )
    protocol = _protocol_manifest(evidence)
    manifest = build_learning_production_manifest(
        protocol_manifest_bytes=encode_learning_protocol_manifest(protocol),
        agent_adapters=_agent_adapters(),
        evaluator_adapter=_evaluator_adapter(),
        execution_adapter=_execution_adapter(),
        fresh_runtime_evidence_bytes=tuple(
            encode_learning_fresh_runtime_evidence(item) for item in evidence
        ),
        created_at_utc=NOW,
        now_utc=NOW,
    )

    encoded = encode_learning_production_manifest(manifest)
    decoded = decode_learning_production_manifest(encoded)

    assert decoded == manifest
    assert decoded.production_execution_admitted is True
    assert decoded.formal_score_allowed is False
    assert (
        decoded.fresh_runtime_evidence[0].evidence.model_runtime.model_request_parameters
        == evidence[0].model_request_parameters
    )
    assert protocol.production_execution_admitted is False
    assert require_current_learning_production_admission(decoded, now_utc=NOW) is decoded


def test_production_admission_rejects_stale_phase_evidence() -> None:
    evidence = tuple(
        _fresh_evidence(
            agent,
            provider,
            phase,
            collected_at=NOW - timedelta(days=2),
        )
        for agent, provider in (("claude-code", "anthropic"), ("codex", "codex"))
        for phase in LearningWorkPhase
    )

    with pytest.raises(ValueError, match="fresh runtime evidence"):
        build_learning_production_manifest(
            protocol_manifest_bytes=encode_learning_protocol_manifest(_protocol_manifest(evidence)),
            agent_adapters=_agent_adapters(),
            evaluator_adapter=_evaluator_adapter(),
            execution_adapter=_execution_adapter(),
            fresh_runtime_evidence_bytes=tuple(
                encode_learning_fresh_runtime_evidence(item) for item in evidence
            ),
            created_at_utc=NOW,
            now_utc=NOW,
        )


def test_production_admission_rejects_gateway_sidecar_evidence_drift() -> None:
    evidence = tuple(
        _fresh_evidence(agent, provider, phase)
        for agent, provider in (("claude-code", "anthropic"), ("codex", "codex"))
        for phase in LearningWorkPhase
    )
    drifted = (replace(evidence[0], gateway_sidecar_source_sha256="8" * 64),) + evidence[1:]

    with pytest.raises(ValueError, match="gateway sidecar drifted"):
        build_learning_production_manifest(
            protocol_manifest_bytes=encode_learning_protocol_manifest(
                _protocol_manifest(drifted)
            ),
            agent_adapters=_agent_adapters(),
            evaluator_adapter=_evaluator_adapter(),
            execution_adapter=_execution_adapter(),
            fresh_runtime_evidence_bytes=tuple(
                encode_learning_fresh_runtime_evidence(item) for item in drifted
            ),
            created_at_utc=NOW,
            now_utc=NOW,
        )


def test_production_admission_rejects_missing_agent_adapter() -> None:
    evidence = tuple(
        _fresh_evidence(agent, provider, phase)
        for agent, provider in (("claude-code", "anthropic"), ("codex", "codex"))
        for phase in LearningWorkPhase
    )

    with pytest.raises(ValueError, match="agent adapter"):
        build_learning_production_manifest(
            protocol_manifest_bytes=encode_learning_protocol_manifest(_protocol_manifest(evidence)),
            agent_adapters=_agent_adapters()[:1],
            evaluator_adapter=_evaluator_adapter(),
            execution_adapter=_execution_adapter(),
            fresh_runtime_evidence_bytes=tuple(
                encode_learning_fresh_runtime_evidence(item) for item in evidence
            ),
            created_at_utc=NOW,
            now_utc=NOW,
        )


def test_production_admission_rejects_uncancellable_live_evidence() -> None:
    evidence = tuple(
        _fresh_evidence(agent, provider, phase)
        for agent, provider in (("claude-code", "anthropic"), ("codex", "codex"))
        for phase in LearningWorkPhase
    )
    with pytest.raises(ValueError, match="cancellable"):
        replace(evidence[0], cancellable_operation_proven=False)


def test_fresh_runtime_evidence_rejects_noncanonical_model_parameters() -> None:
    evidence = _fresh_evidence("codex", "codex", LearningWorkPhase.DIAGNOSTIC)

    with pytest.raises(ValueError, match="canonical"):
        replace(
            evidence,
            model_request_parameters=tuple(reversed(evidence.model_request_parameters)),
        )


def test_runtime_probe_writer_persists_only_canonical_safe_evidence(tmp_path) -> None:
    evidence = tuple(
        _fresh_evidence(agent, provider, phase)
        for agent, provider in (("claude-code", "anthropic"), ("codex", "codex"))
        for phase in LearningWorkPhase
    )
    encoded = tuple(encode_learning_fresh_runtime_evidence(item) for item in evidence)
    output = tmp_path / "public"

    seals = write_learning_runtime_probe_evidence(
        LearningRuntimeProbeResult(encoded, (), ()),
        output_directory=output,
    )

    assert tuple(item.relative_path for item in seals) == (
        "claude-code-diagnostic.json",
        "claude-code-capture.json",
        "codex-diagnostic.json",
        "codex-capture.json",
    )
    assert tuple((output / item.relative_path).read_bytes() for item in seals) == encoded
