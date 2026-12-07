import pytest

from agent_memory_lab.models.learning_protocol import (
    CANONICAL_LEARNING_V1_POLICY,
    LearningPhaseEffort,
)
from agent_memory_lab.models.learning_runtime import (
    LearningPhaseRuntimeProfile,
    LearningRuntimeBinding,
    LearningWorkPhase,
    admit_learning_runtime,
)


def profile(
    phase: LearningWorkPhase,
    effort: str,
) -> LearningPhaseRuntimeProfile:
    return LearningPhaseRuntimeProfile(
        phase=phase,
        requested_model_id="gpt-5.6-sol",
        resolved_model_id="gpt-5.6-sol",
        reasoning_effort=LearningPhaseEffort(effort),
        absolute_timeout_seconds=(
            1800 if phase is LearningWorkPhase.DIAGNOSTIC else 90
        ),
        no_progress_timeout_seconds=(
            600 if phase is LearningWorkPhase.DIAGNOSTIC else None
        ),
        invocation_profile_sha256=("a" if phase is LearningWorkPhase.DIAGNOSTIC else "b")
        * 64,
        live_evidence_sha256=("c" if phase is LearningWorkPhase.DIAGNOSTIC else "d") * 64,
    )


def test_learning_runtime_binds_exact_medium_diagnostic_and_low_capture_profiles() -> None:
    binding = LearningRuntimeBinding(
        coding_agent_id="codex",
        provider_id="codex",
        profiles=(
            profile(LearningWorkPhase.DIAGNOSTIC, "medium"),
            profile(LearningWorkPhase.CAPTURE, "low"),
        ),
    )

    admitted = admit_learning_runtime(CANONICAL_LEARNING_V1_POLICY, binding)

    assert admitted is binding
    assert (
        admitted.profile_for(LearningWorkPhase.DIAGNOSTIC).reasoning_effort
        is LearningPhaseEffort.MEDIUM
    )
    assert (
        admitted.profile_for(LearningWorkPhase.CAPTURE).reasoning_effort
        is LearningPhaseEffort.LOW
    )


@pytest.mark.parametrize(
    "profiles",
    (
        (profile(LearningWorkPhase.DIAGNOSTIC, "low"), profile(LearningWorkPhase.CAPTURE, "low")),
        (profile(LearningWorkPhase.DIAGNOSTIC, "medium"),),
        (
            profile(LearningWorkPhase.DIAGNOSTIC, "medium"),
            profile(LearningWorkPhase.DIAGNOSTIC, "medium"),
        ),
    ),
)
def test_learning_runtime_rejects_effort_drift_and_missing_or_duplicate_phase(profiles) -> None:
    with pytest.raises(ValueError):
        binding = LearningRuntimeBinding("codex", "codex", profiles)
        admit_learning_runtime(CANONICAL_LEARNING_V1_POLICY, binding)


def test_learning_runtime_requires_fresh_phase_specific_live_evidence() -> None:
    with pytest.raises(ValueError, match="live_evidence"):
        profile = LearningPhaseRuntimeProfile(
            phase=LearningWorkPhase.DIAGNOSTIC,
            requested_model_id="gpt-5.6-sol",
            resolved_model_id="gpt-5.6-sol",
            reasoning_effort=LearningPhaseEffort.MEDIUM,
            absolute_timeout_seconds=1800,
            no_progress_timeout_seconds=600,
            invocation_profile_sha256="a" * 64,
            live_evidence_sha256=None,
        )
        LearningRuntimeBinding("codex", "codex", (profile,))
