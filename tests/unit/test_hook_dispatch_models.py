from __future__ import annotations

from pathlib import PurePosixPath

import pytest

from agent_memory_lab.models.agent_setup import LocalHookHandler
from agent_memory_lab.models.hook_dispatch import (
    HookCadenceEffectEvidence,
    HookDispatchAdmissionError,
    HookDispatchDeduplicationPolicy,
    HookEffectPolicy,
    HookEventIdentitySource,
    require_formal_hook_dispatch_admission,
    resolve_hook_dispatch_policy,
)


def test_readonly_hook_without_native_event_id_uses_only_dispatch_id_deduplication() -> None:
    policy = resolve_hook_dispatch_policy(
        provider_id="claude-code",
        native_hook_contract_version="claude-code-2.1.185-hooks",
        effect_policy=HookEffectPolicy.CONTEXT_ONLY_READ_ONLY,
        provider_native_event_id_available=False,
    )

    assert policy.identity_source is HookEventIdentitySource.HARNESS_DISPATCH_ID
    assert (
        policy.deduplication_policy
        is HookDispatchDeduplicationPolicy.SAME_DISPATCH_ID_TRANSPORT_RETRY_ONLY
    )
    assert policy.provider_exactly_once_claimed is False
    assert policy.cadence_effect_evidence is None
    assert policy.formal_admission_ready is False


@pytest.mark.parametrize(
    "effect_policy",
    (
        HookEffectPolicy.MEMORY_STATE_MUTATING,
        HookEffectPolicy.WORKSPACE_MUTATING,
    ),
)
def test_mutating_hook_without_native_event_id_fails_closed(
    effect_policy: HookEffectPolicy,
) -> None:
    with pytest.raises(HookDispatchAdmissionError, match="native event id"):
        resolve_hook_dispatch_policy(
            provider_id="claude-code",
            native_hook_contract_version="claude-code-2.1.185-hooks",
            effect_policy=effect_policy,
            provider_native_event_id_available=False,
        )


def test_readonly_fallback_requires_matching_pinned_cadence_and_effect_evidence() -> None:
    evidence = HookCadenceEffectEvidence(
        evidence_id="claude-2-1-185-live-hook-cadence",
        provider_id="claude-code",
        native_hook_contract_version="claude-code-2.1.185-hooks",
        content_sha256="a" * 64,
    )
    policy = resolve_hook_dispatch_policy(
        provider_id="claude-code",
        native_hook_contract_version="claude-code-2.1.185-hooks",
        effect_policy=HookEffectPolicy.CONTEXT_ONLY_READ_ONLY,
        provider_native_event_id_available=False,
        cadence_effect_evidence=evidence,
    )

    require_formal_hook_dispatch_admission(policy)

    assert policy.cadence_effect_evidence == evidence
    assert policy.formal_admission_ready is True


def test_unproven_readonly_fallback_is_rejected_at_the_formal_admission_seam() -> None:
    policy = resolve_hook_dispatch_policy(
        provider_id="codex",
        native_hook_contract_version="codex-cli-0.144.1-hooks",
        effect_policy=HookEffectPolicy.CONTEXT_ONLY_READ_ONLY,
        provider_native_event_id_available=False,
    )

    with pytest.raises(HookDispatchAdmissionError, match="cadence/effect evidence"):
        require_formal_hook_dispatch_admission(policy)


def test_readonly_native_event_id_still_requires_cadence_and_effect_evidence() -> None:
    policy = resolve_hook_dispatch_policy(
        provider_id="native-provider",
        native_hook_contract_version="native-provider-v1-hooks",
        effect_policy=HookEffectPolicy.CONTEXT_ONLY_READ_ONLY,
        provider_native_event_id_available=True,
    )

    assert policy.identity_source is HookEventIdentitySource.PROVIDER_NATIVE_EVENT_ID
    assert policy.formal_admission_ready is False
    with pytest.raises(HookDispatchAdmissionError, match="cadence/effect evidence"):
        require_formal_hook_dispatch_admission(policy)


def test_mutating_native_event_id_is_the_required_identity_evidence() -> None:
    policy = resolve_hook_dispatch_policy(
        provider_id="native-provider",
        native_hook_contract_version="native-provider-v1-hooks",
        effect_policy=HookEffectPolicy.MEMORY_STATE_MUTATING,
        provider_native_event_id_available=True,
    )

    require_formal_hook_dispatch_admission(policy)

    assert policy.identity_source is HookEventIdentitySource.PROVIDER_NATIVE_EVENT_ID
    assert policy.formal_admission_ready is True


def test_cadence_evidence_cannot_be_reused_for_another_provider_contract() -> None:
    evidence = HookCadenceEffectEvidence(
        evidence_id="other-provider-evidence",
        provider_id="codex",
        native_hook_contract_version="codex-cli-0.144.1-hooks",
        content_sha256="b" * 64,
    )

    with pytest.raises(HookDispatchAdmissionError, match="does not match"):
        resolve_hook_dispatch_policy(
            provider_id="claude-code",
            native_hook_contract_version="claude-code-2.1.185-hooks",
            effect_policy=HookEffectPolicy.CONTEXT_ONLY_READ_ONLY,
            provider_native_event_id_available=False,
            cadence_effect_evidence=evidence,
        )


def test_local_hook_handler_requires_an_explicit_effect_policy() -> None:
    with pytest.raises(TypeError, match="effect_policy"):
        LocalHookHandler(  # type: ignore[call-arg]
            relative_path=PurePosixPath("hooks/read-only.sh"),
            content=b"#!/bin/sh\nexit 0\n",
            timeout_seconds=5,
        )
