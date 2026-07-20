from __future__ import annotations

from dataclasses import replace
from pathlib import PurePosixPath

import pytest

from agent_memory_lab.authentication import (
    AgentProvider,
    CodingTaskGatewayIdentity,
    ContainerCredentialStoreTarget,
    CredentialBootstrapEvidence,
    CredentialBootstrapMethod,
    CredentialMaterializationEvidence,
    CredentialMaterializationPlan,
    CredentialMaterializationResult,
    CredentialSecretGeneration,
    CredentialSecretRegistrar,
    CredentialSecretRegistrationEvidence,
    CredentialStoreKind,
    DestroyableCredentialSecretOwner,
    OwnedSecretRegistryCapability,
    SecretRegistrationFailed,
    build_provider_credential_plan,
    credential_registration_context_sha256,
)
from agent_memory_lab.run_records.secret_filtering import (
    RejectingExactValueRunRecordSecretFilter,
)

PROFILE_ID = "provider-credential-profile"
PROFILE_SHA = "a" * 64


def test_project_oauth_source_bootstrap_method_has_exact_stable_value() -> None:
    assert (
        CredentialBootstrapMethod.APPROVED_PROJECT_OAUTH_SOURCE.value
        == "approved_project_oauth_source"
    )


def test_provider_credential_plan_uses_only_the_project_source_without_a_host_mount() -> None:
    identity = CodingTaskGatewayIdentity(
        identity_id="gateway-task-1",
        coding_task_id="task-1",
        provider=AgentProvider.CLAUDE_CODE,
    )

    plan = build_provider_credential_plan(
        identity=identity,
        target=ContainerCredentialStoreTarget(
            agent_container_id="c" * 64,
            gateway_identity=identity,
        ),
        profile_contract_id=PROFILE_ID,
        profile_content_sha256=PROFILE_SHA,
        requested_scopes=("profile", "user:inference"),
        bootstrap_method=CredentialBootstrapMethod.APPROVED_PROJECT_OAUTH_SOURCE,
    )

    assert plan.provider is AgentProvider.CLAUDE_CODE
    assert plan.container_credential_root == PurePosixPath("/credential-store/.claude")
    assert plan.store_kind is CredentialStoreKind.ISOLATED_TMPFS
    assert plan.ambient_provider_credential_source_read is False
    assert plan.project_credential_source_read is True
    assert plan.host_credential_source_mounted is False
    assert plan.project_credential_source_persisted is True
    assert plan.raw_credential_values_persisted_in_run_artifacts is False
    assert plan.destroy_at_coding_task_end is True
    assert plan.gateway_identity is identity
    assert plan.target.tmpfs_mount_root == PurePosixPath("/credential-store")
    assert plan.target.host_source_mounted is False
    assert plan.target.privileged_bootstrap_only is True
    assert not hasattr(plan, "private_host_root")
    assert not hasattr(plan, "host_credential_source_read")
    assert not hasattr(plan, "raw_credential_values_persisted")


@pytest.mark.parametrize(
    ("provider", "expected_root"),
    (
        (AgentProvider.CLAUDE_CODE, PurePosixPath("/credential-store/.claude")),
        (AgentProvider.CODEX, PurePosixPath("/credential-store/.codex")),
    ),
)
def test_supported_providers_have_exact_separate_credential_roots(
    provider: AgentProvider,
    expected_root: PurePosixPath,
) -> None:
    identity = CodingTaskGatewayIdentity("gateway-task-1", "task-1", provider)

    plan = build_provider_credential_plan(
        identity=identity,
        target=ContainerCredentialStoreTarget(
            agent_container_id="c" * 64,
            gateway_identity=identity,
        ),
        profile_contract_id=PROFILE_ID,
        profile_content_sha256=PROFILE_SHA,
        requested_scopes=("scope-a",),
        bootstrap_method=CredentialBootstrapMethod.APPROVED_PROJECT_OAUTH_SOURCE,
    )

    assert plan.container_credential_root == expected_root
    assert plan.bootstrap_method is CredentialBootstrapMethod.APPROVED_PROJECT_OAUTH_SOURCE


def test_materialization_registers_secret_values_before_returning_and_does_not_retain_them() -> (
    None
):
    secret = "never-persist-this-refresh-token"
    secret_filter = RejectingExactValueRunRecordSecretFilter()
    identity = CodingTaskGatewayIdentity(
        "gateway-task-1",
        "task-1",
        AgentProvider.CODEX,
    )
    plan = build_provider_credential_plan(
        identity=identity,
        target=ContainerCredentialStoreTarget(
            agent_container_id="c" * 64,
            gateway_identity=identity,
        ),
        profile_contract_id=PROFILE_ID,
        profile_content_sha256=PROFILE_SHA,
        requested_scopes=("openid",),
        bootstrap_method=CredentialBootstrapMethod.APPROVED_PROJECT_OAUTH_SOURCE,
    )

    owner = DestroyableCredentialSecretOwner((bytearray(secret, "utf-8"),))
    registration = CredentialSecretRegistrar(
        secret_filter.credential_secret_registry_capability(),
        registration_context_sha256=credential_registration_context_sha256(plan),
    ).register(
        owner=owner,
        generation=CredentialSecretGeneration.INITIAL_BOOTSTRAP,
        generation_id="bootstrap-task-1",
    )
    result = CredentialMaterializationResult.registered(
        plan=plan,
        bootstrap_evidence=CredentialBootstrapEvidence.registered(
            plan=plan,
            secret_registration=registration,
            credential_materialized_in_isolated_store=True,
            ambient_provider_credential_source_read=False,
            project_credential_source_read=True,
            host_credential_source_mounted=False,
            project_credential_source_persisted=True,
            raw_credential_values_persisted_in_run_artifacts=False,
            raw_process_output_persisted=False,
            bounded_secret_buffers_cleared=True,
        ),
    )

    with pytest.raises(RuntimeError, match="registered secret"):
        secret_filter.filter_text(secret)
    assert result.secret_registration_completed is True
    assert result.evidence.credential_materialized_in_isolated_store is True
    assert result.evidence.project_credential_source_persisted is True
    assert result.evidence.raw_credential_values_persisted_in_run_artifacts is False
    assert result.evidence.raw_process_output_persisted is False
    assert result.evidence.bounded_secret_buffers_cleared is True
    assert result.evidence.ambient_provider_credential_source_read is False
    assert result.evidence.project_credential_source_read is True
    assert result.evidence.host_credential_source_mounted is False
    assert not hasattr(result.evidence, "host_credential_source_read")
    assert not hasattr(result.evidence, "raw_credential_values_persisted")
    assert secret not in repr(result)
    assert secret not in repr(result.evidence)
    assert secret not in repr(registration)
    assert owner.destroyed is True
    assert plan.target.agent_container_id not in repr(result)
    with pytest.raises(TypeError):
        CredentialMaterializationResult(
            plan=plan,
            secret_registration_completed=True,
            evidence=result.evidence,
        )


def test_materialization_does_not_exist_when_secret_registration_fails() -> None:
    identity = CodingTaskGatewayIdentity(
        "gateway-task-1",
        "task-1",
        AgentProvider.CODEX,
    )
    plan = build_provider_credential_plan(
        identity=identity,
        target=ContainerCredentialStoreTarget(
            agent_container_id="c" * 64,
            gateway_identity=identity,
        ),
        profile_contract_id=PROFILE_ID,
        profile_content_sha256=PROFILE_SHA,
        requested_scopes=("openid",),
        bootstrap_method=CredentialBootstrapMethod.APPROVED_PROJECT_OAUTH_SOURCE,
    )

    owner = DestroyableCredentialSecretOwner((bytearray(b"opaque-value"),))
    secret_filter = RejectingExactValueRunRecordSecretFilter()
    capability = secret_filter.credential_secret_registry_capability()
    capability._register = lambda _values: (_ for _ in ()).throw(  # type: ignore[attr-defined]
        RuntimeError("registration unavailable")
    )
    with pytest.raises(SecretRegistrationFailed, match="secret registration failed") as captured:
        CredentialSecretRegistrar(
            capability,
            registration_context_sha256=credential_registration_context_sha256(plan),
        ).register(
            owner=owner,
            generation=CredentialSecretGeneration.INITIAL_BOOTSTRAP,
            generation_id="bootstrap-task-1",
        )
    assert "opaque-value" not in str(captured.value)
    assert "opaque-value" not in repr(owner)
    assert owner.destroyed is True


def test_materialization_result_rejects_bootstrap_evidence_for_another_identity() -> None:
    identity = CodingTaskGatewayIdentity(
        "gateway-task-1",
        "task-1",
        AgentProvider.CODEX,
    )
    plan = build_provider_credential_plan(
        identity=identity,
        target=ContainerCredentialStoreTarget(
            agent_container_id="c" * 64,
            gateway_identity=identity,
        ),
        profile_contract_id=PROFILE_ID,
        profile_content_sha256=PROFILE_SHA,
        requested_scopes=("openid",),
        bootstrap_method=CredentialBootstrapMethod.APPROVED_PROJECT_OAUTH_SOURCE,
    )
    other_identity = CodingTaskGatewayIdentity(
        "gateway-task-other", "task-other", AgentProvider.CODEX
    )
    other_plan = build_provider_credential_plan(
        identity=other_identity,
        target=ContainerCredentialStoreTarget(
            agent_container_id="d" * 64,
            gateway_identity=other_identity,
        ),
        profile_contract_id=PROFILE_ID,
        profile_content_sha256=PROFILE_SHA,
        requested_scopes=("openid",),
        bootstrap_method=CredentialBootstrapMethod.OFFICIAL_BROWSER_CODE_ASSISTED,
    )
    registration = CredentialSecretRegistrar(
        RejectingExactValueRunRecordSecretFilter().credential_secret_registry_capability(),
        registration_context_sha256=credential_registration_context_sha256(other_plan),
    ).register(
        owner=DestroyableCredentialSecretOwner((bytearray(b"opaque-value"),)),
        generation=CredentialSecretGeneration.INITIAL_BOOTSTRAP,
        generation_id="bootstrap-task-other",
    )
    with pytest.raises(ValueError, match="match its materialization plan"):
        CredentialMaterializationResult.registered(
            plan=plan,
            bootstrap_evidence=CredentialBootstrapEvidence.registered(
                plan=other_plan,
                secret_registration=registration,
                credential_materialized_in_isolated_store=True,
                ambient_provider_credential_source_read=False,
                project_credential_source_read=True,
                host_credential_source_mounted=False,
                project_credential_source_persisted=True,
                raw_credential_values_persisted_in_run_artifacts=False,
                raw_process_output_persisted=False,
                bounded_secret_buffers_cleared=True,
            ),
        )


def test_credential_plan_rejects_identity_mismatch_and_noncanonical_scope_order() -> None:
    identity = CodingTaskGatewayIdentity(
        "gateway-task-1",
        "task-1",
        AgentProvider.CLAUDE_CODE,
    )

    with pytest.raises(ValueError, match="provider must match"):
        mismatched_target = ContainerCredentialStoreTarget(
            agent_container_id="c" * 64,
            gateway_identity=CodingTaskGatewayIdentity(
                "gateway-task-2",
                "task-1",
                AgentProvider.CODEX,
            ),
        )
        CredentialMaterializationPlan(
            coding_task_id="task-1",
            provider=AgentProvider.CODEX,
            gateway_identity=identity,
            target=mismatched_target,
            container_credential_root=PurePosixPath("/credential-store/.codex"),
            profile_contract_id=PROFILE_ID,
            profile_content_sha256=PROFILE_SHA,
            requested_scopes=("scope-a",),
            bootstrap_method=CredentialBootstrapMethod.OFFICIAL_BROWSER_CODE_ASSISTED,
            ambient_provider_credential_source_read=False,
            project_credential_source_read=True,
            host_credential_source_mounted=False,
            project_credential_source_persisted=True,
            raw_credential_values_persisted_in_run_artifacts=False,
        )

    with pytest.raises(ValueError, match="canonical unique order"):
        build_provider_credential_plan(
            identity=identity,
            target=ContainerCredentialStoreTarget(
                agent_container_id="c" * 64,
                gateway_identity=identity,
            ),
            profile_contract_id=PROFILE_ID,
            profile_content_sha256=PROFILE_SHA,
            requested_scopes=("scope-z", "scope-a"),
            bootstrap_method=CredentialBootstrapMethod.OFFICIAL_BROWSER_CODE_ASSISTED,
        )


def test_gateway_identity_rejects_unsupported_provider_string() -> None:
    with pytest.raises(ValueError, match="provider must be an AgentProvider"):
        CodingTaskGatewayIdentity("gateway-task-1", "task-1", "other")  # type: ignore[arg-type]


def test_container_credential_target_rejects_host_bind_or_non_tmpfs_semantics() -> None:
    identity = CodingTaskGatewayIdentity(
        "gateway-task-1",
        "task-1",
        AgentProvider.CODEX,
    )

    with pytest.raises(ValueError, match="host source mounts are forbidden"):
        ContainerCredentialStoreTarget(
            agent_container_id="c" * 64,
            gateway_identity=identity,
            host_source_mounted=True,
        )
    with pytest.raises(ValueError, match="privileged bootstrap"):
        ContainerCredentialStoreTarget(
            agent_container_id="c" * 64,
            gateway_identity=identity,
            privileged_bootstrap_only=False,
        )


def test_rotation_registration_consumes_and_destroys_the_only_raw_secret_owner() -> None:
    secret = "rotation-access-value"
    secret_filter = RejectingExactValueRunRecordSecretFilter()
    owner = DestroyableCredentialSecretOwner((bytearray(secret, "utf-8"),))

    evidence = CredentialSecretRegistrar(
        secret_filter.credential_secret_registry_capability(),
        registration_context_sha256="b" * 64,
    ).register(
        owner=owner,
        generation=CredentialSecretGeneration.OAUTH_ROTATION,
        generation_id="rotation-attempt-1-request-1",
    )

    with pytest.raises(RuntimeError, match="registered secret"):
        secret_filter.filter_text(secret)
    assert evidence.generation is CredentialSecretGeneration.OAUTH_ROTATION
    assert evidence.raw_owner_destroyed is True
    assert owner.destroyed is True
    assert secret not in repr(owner)
    assert secret not in repr(evidence)
    with pytest.raises(SecretRegistrationFailed, match="already consumed") as captured:
        CredentialSecretRegistrar(
            secret_filter.credential_secret_registry_capability(),
            registration_context_sha256="b" * 64,
        ).register(
            owner=owner,
            generation=CredentialSecretGeneration.OAUTH_ROTATION,
            generation_id="rotation-attempt-1-request-2",
        )
    assert secret not in str(captured.value)


def test_success_evidence_cannot_be_forged_without_registrar_capability() -> None:
    with pytest.raises(TypeError):
        CredentialBootstrapEvidence(  # type: ignore[call-arg]
            coding_task_id="task-1",
            gateway_identity_id="gateway-task-1",
            secret_registration=object(),
            credential_materialized_in_isolated_store=True,
            raw_process_output_persisted=False,
            bounded_secret_buffers_cleared=True,
        )

    with pytest.raises(TypeError):
        CredentialSecretRegistrationEvidence(  # type: ignore[call-arg]
            generation=CredentialSecretGeneration.INITIAL_BOOTSTRAP,
            generation_id="forged",
            registered_value_count=1,
            secret_registration_completed=True,
            raw_owner_destroyed=True,
            registration_context_sha256="a" * 64,
        )


def test_owned_secret_registry_capability_cannot_be_forged_from_arbitrary_callback() -> None:
    def callback(_values: object) -> None:
        return None

    with pytest.raises(TypeError, match="registry authority"):
        OwnedSecretRegistryCapability(callback, _authority=object())
    with pytest.raises(TypeError, match="OwnedSecretRegistryCapability"):
        CredentialSecretRegistrar(  # type: ignore[arg-type]
            callback,
            registration_context_sha256="a" * 64,
        )


@pytest.mark.parametrize(
    "mutate",
    (
        lambda plan: replace(
            plan,
            target=ContainerCredentialStoreTarget(
                agent_container_id="d" * 64,
                gateway_identity=plan.gateway_identity,
            ),
        ),
        lambda plan: replace(plan, profile_content_sha256="b" * 64),
        lambda plan: replace(plan, requested_scopes=("profile",)),
        lambda plan: replace(
            plan,
            bootstrap_method=CredentialBootstrapMethod.APPROVED_REFRESH_TOKEN_SOURCE,
        ),
    ),
)
def test_registration_receipt_cannot_replay_across_exact_target_profile_or_method(
    mutate,
) -> None:
    identity = CodingTaskGatewayIdentity("gateway-task-1", "task-1", AgentProvider.CODEX)
    plan = build_provider_credential_plan(
        identity=identity,
        target=ContainerCredentialStoreTarget(
            agent_container_id="c" * 64,
            gateway_identity=identity,
        ),
        profile_contract_id=PROFILE_ID,
        profile_content_sha256=PROFILE_SHA,
        requested_scopes=("openid",),
        bootstrap_method=CredentialBootstrapMethod.APPROVED_PROJECT_OAUTH_SOURCE,
    )
    receipt = CredentialSecretRegistrar(
        RejectingExactValueRunRecordSecretFilter().credential_secret_registry_capability(),
        registration_context_sha256=credential_registration_context_sha256(plan),
    ).register(
        owner=DestroyableCredentialSecretOwner((bytearray(b"opaque-value"),)),
        generation=CredentialSecretGeneration.INITIAL_BOOTSTRAP,
        generation_id="bootstrap-task-1",
    )

    with pytest.raises(ValueError, match="exact target"):
        CredentialBootstrapEvidence.registered(
            plan=mutate(plan),
            secret_registration=receipt,
            credential_materialized_in_isolated_store=True,
            ambient_provider_credential_source_read=False,
            project_credential_source_read=True,
            host_credential_source_mounted=False,
            project_credential_source_persisted=True,
            raw_credential_values_persisted_in_run_artifacts=False,
            raw_process_output_persisted=False,
            bounded_secret_buffers_cleared=True,
        )


@pytest.mark.parametrize(
    ("field_name", "invalid_value", "message"),
    (
        (
            "ambient_provider_credential_source_read",
            True,
            "ambient provider credential source reads are forbidden",
        ),
        (
            "project_credential_source_read",
            False,
            "project credential source must be read",
        ),
        (
            "host_credential_source_mounted",
            True,
            "host credential source mounts are forbidden",
        ),
        (
            "project_credential_source_persisted",
            False,
            "project credential source must remain persisted",
        ),
        (
            "raw_credential_values_persisted_in_run_artifacts",
            True,
            "run artifacts cannot persist raw credential values",
        ),
    ),
)
def test_credential_plan_rejects_inexact_project_source_truths(
    field_name: str,
    invalid_value: bool,
    message: str,
) -> None:
    identity = CodingTaskGatewayIdentity(
        "gateway-task-1",
        "task-1",
        AgentProvider.CODEX,
    )
    plan = build_provider_credential_plan(
        identity=identity,
        target=ContainerCredentialStoreTarget(
            agent_container_id="c" * 64,
            gateway_identity=identity,
        ),
        profile_contract_id=PROFILE_ID,
        profile_content_sha256=PROFILE_SHA,
        requested_scopes=("openid",),
        bootstrap_method=CredentialBootstrapMethod.APPROVED_PROJECT_OAUTH_SOURCE,
    )

    with pytest.raises(ValueError, match=message):
        replace(plan, **{field_name: invalid_value})


@pytest.mark.parametrize(
    ("field_name", "invalid_value", "message"),
    (
        (
            "ambient_provider_credential_source_read",
            True,
            "ambient provider credential source reads are forbidden",
        ),
        (
            "project_credential_source_read",
            False,
            "project credential source read must be proven",
        ),
        (
            "host_credential_source_mounted",
            True,
            "host credential source mounts are forbidden",
        ),
        (
            "project_credential_source_persisted",
            False,
            "project credential source persistence must be proven",
        ),
        (
            "raw_credential_values_persisted_in_run_artifacts",
            True,
            "raw credential values cannot be persisted in run artifacts",
        ),
    ),
)
def test_bootstrap_evidence_rejects_inexact_project_source_truths(
    field_name: str,
    invalid_value: bool,
    message: str,
) -> None:
    identity = CodingTaskGatewayIdentity(
        "gateway-task-1",
        "task-1",
        AgentProvider.CODEX,
    )
    plan = build_provider_credential_plan(
        identity=identity,
        target=ContainerCredentialStoreTarget(
            agent_container_id="c" * 64,
            gateway_identity=identity,
        ),
        profile_contract_id=PROFILE_ID,
        profile_content_sha256=PROFILE_SHA,
        requested_scopes=("openid",),
        bootstrap_method=CredentialBootstrapMethod.APPROVED_PROJECT_OAUTH_SOURCE,
    )
    registration = CredentialSecretRegistrar(
        RejectingExactValueRunRecordSecretFilter().credential_secret_registry_capability(),
        registration_context_sha256=credential_registration_context_sha256(plan),
    ).register(
        owner=DestroyableCredentialSecretOwner((bytearray(b"opaque-value"),)),
        generation=CredentialSecretGeneration.INITIAL_BOOTSTRAP,
        generation_id="bootstrap-task-1",
    )
    source_truths = {
        "ambient_provider_credential_source_read": False,
        "project_credential_source_read": True,
        "host_credential_source_mounted": False,
        "project_credential_source_persisted": True,
        "raw_credential_values_persisted_in_run_artifacts": False,
    }
    source_truths[field_name] = invalid_value

    with pytest.raises(ValueError, match=message):
        CredentialBootstrapEvidence.registered(
            plan=plan,
            secret_registration=registration,
            credential_materialized_in_isolated_store=True,
            raw_process_output_persisted=False,
            bounded_secret_buffers_cleared=True,
            **source_truths,
        )


@pytest.mark.parametrize(
    ("field_name", "invalid_value", "message"),
    (
        (
            "ambient_provider_credential_source_read",
            True,
            "ambient provider source reads",
        ),
        (
            "project_credential_source_read",
            False,
            "project source read",
        ),
        (
            "host_credential_source_mounted",
            True,
            "host credential source mount",
        ),
        (
            "project_credential_source_persisted",
            False,
            "project credential source persistence",
        ),
        (
            "raw_credential_values_persisted_in_run_artifacts",
            True,
            "raw credential values in run artifacts",
        ),
    ),
)
def test_persistable_evidence_rejects_inexact_project_source_truths(
    field_name: str,
    invalid_value: bool,
    message: str,
) -> None:
    evidence = CredentialMaterializationEvidence(
        coding_task_id="task-1",
        provider=AgentProvider.CODEX,
        gateway_identity_id="gateway-task-1",
        container_credential_root=PurePosixPath("/credential-store/.codex"),
        store_kind=CredentialStoreKind.ISOLATED_TMPFS,
        secret_registration_completed=True,
        credential_materialized_in_isolated_store=True,
        ambient_provider_credential_source_read=False,
        project_credential_source_read=True,
        host_credential_source_mounted=False,
        project_credential_source_persisted=True,
        raw_credential_values_persisted_in_run_artifacts=False,
        raw_process_output_persisted=False,
        bounded_secret_buffers_cleared=True,
        destroy_at_coding_task_end=True,
    )

    with pytest.raises(ValueError, match=message):
        replace(evidence, **{field_name: invalid_value})
