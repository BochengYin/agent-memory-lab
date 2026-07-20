from __future__ import annotations

import pytest

from tools.feasibility_checks._support.isolated_credential_store_observer import (
    IsolatedCredentialStoreObservation,
    IsolatedCredentialStoreObserver,
)


def test_observer_distinguishes_forced_expiry_from_provider_refresh() -> None:
    state = {
        "store": "credential-baseline-snapshot",
        "outside": "outside-baseline-snapshot",
        "forced_expiry_marker": False,
    }

    def force_expiry() -> None:
        state["store"] = "credential-expired-snapshot"
        state["forced_expiry_marker"] = True

    def run_provider_refresh() -> None:
        state["store"] = "credential-refreshed-snapshot"
        state["forced_expiry_marker"] = False

    observer = IsolatedCredentialStoreObserver(
        store_snapshot_command=lambda: state["store"],
        outside_store_snapshot_command=lambda: state["outside"],
        store_private_command=lambda: True,
        forced_expiry_marker_command=lambda: state["forced_expiry_marker"],
        force_expiry_command=force_expiry,
        provider_refresh_command=run_provider_refresh,
    )

    observation = observer.observe_forced_refresh()

    assert observation == IsolatedCredentialStoreObservation(
        observation_completed=True,
        credential_store_private=True,
        forced_expiry_mutation_observed=True,
        provider_refresh_mutation_observed=True,
        forced_expiry_marker_observed=True,
        forced_expiry_marker_cleared_by_provider=True,
        changes_confined_to_credential_store=True,
    )
    assert "credential-baseline-snapshot" not in repr(observation)
    assert "outside-baseline-snapshot" not in repr(observation)


def test_observer_fails_closed_without_returning_command_failure_data() -> None:
    secret = "synthetic-snapshot-command-secret-1234567890"
    state = {"store": "baseline", "outside": "unchanged", "marker": False}

    def force_expiry() -> None:
        state["store"] = "expired"
        state["marker"] = True

    def fail_provider_refresh() -> None:
        raise RuntimeError(secret)

    observer = IsolatedCredentialStoreObserver(
        store_snapshot_command=lambda: state["store"],
        outside_store_snapshot_command=lambda: state["outside"],
        store_private_command=lambda: True,
        forced_expiry_marker_command=lambda: state["marker"],
        force_expiry_command=force_expiry,
        provider_refresh_command=fail_provider_refresh,
    )

    observation = observer.observe_forced_refresh()

    assert observation == IsolatedCredentialStoreObservation(
        observation_completed=False,
        credential_store_private=False,
        forced_expiry_mutation_observed=False,
        provider_refresh_mutation_observed=False,
        forced_expiry_marker_observed=False,
        forced_expiry_marker_cleared_by_provider=False,
        changes_confined_to_credential_store=False,
    )
    assert secret not in repr(observer)
    assert secret not in repr(observation)


def test_observer_rejects_non_boolean_store_privacy_probe() -> None:
    state = {"store": "baseline", "outside": "unchanged"}

    def force_expiry() -> None:
        state["store"] = "expired"

    def run_provider_refresh() -> None:
        state["store"] = "refreshed"

    observer = IsolatedCredentialStoreObserver(
        store_snapshot_command=lambda: state["store"],
        outside_store_snapshot_command=lambda: state["outside"],
        store_private_command=lambda: "true",  # type: ignore[arg-type,return-value]
        forced_expiry_marker_command=lambda: False,
        force_expiry_command=force_expiry,
        provider_refresh_command=run_provider_refresh,
    )

    observation = observer.observe_forced_refresh()

    assert observation == IsolatedCredentialStoreObservation(
        observation_completed=False,
        credential_store_private=False,
        forced_expiry_mutation_observed=False,
        provider_refresh_mutation_observed=False,
        forced_expiry_marker_observed=False,
        forced_expiry_marker_cleared_by_provider=False,
        changes_confined_to_credential_store=False,
    )


def test_observer_rejects_raw_output_from_mutation_command() -> None:
    secret = b"synthetic-command-output-secret-1234567890"
    state = {"store": "baseline", "outside": "unchanged", "marker": False}

    def force_expiry() -> None:
        state["store"] = "expired"
        state["marker"] = True

    def run_provider_refresh() -> bytes:
        state["store"] = "refreshed"
        state["marker"] = False
        return secret

    observer = IsolatedCredentialStoreObserver(
        store_snapshot_command=lambda: state["store"],
        outside_store_snapshot_command=lambda: state["outside"],
        store_private_command=lambda: True,
        forced_expiry_marker_command=lambda: state["marker"],
        force_expiry_command=force_expiry,
        provider_refresh_command=run_provider_refresh,  # type: ignore[arg-type]
    )

    observation = observer.observe_forced_refresh()

    assert observation.observation_completed is False
    assert secret.decode() not in repr(observer)
    assert secret.decode() not in repr(observation)


def test_observer_does_not_claim_changes_were_confined_when_outside_state_changed() -> None:
    state = {"store": "baseline", "outside": "outside-baseline", "marker": False}

    def force_expiry() -> None:
        state["store"] = "expired"
        state["marker"] = True

    def run_provider_refresh() -> None:
        state["store"] = "refreshed"
        state["outside"] = "outside-changed"
        state["marker"] = False

    observer = IsolatedCredentialStoreObserver(
        store_snapshot_command=lambda: state["store"],
        outside_store_snapshot_command=lambda: state["outside"],
        store_private_command=lambda: True,
        forced_expiry_marker_command=lambda: state["marker"],
        force_expiry_command=force_expiry,
        provider_refresh_command=run_provider_refresh,
    )

    observation = observer.observe_forced_refresh()

    assert observation.observation_completed is True
    assert observation.forced_expiry_mutation_observed is True
    assert observation.provider_refresh_mutation_observed is True
    assert observation.changes_confined_to_credential_store is False


def test_observer_stops_before_mutation_when_baseline_store_is_not_private() -> None:
    mutation_ran = False
    refresh_ran = False

    def force_expiry() -> None:
        nonlocal mutation_ran
        mutation_ran = True

    def run_provider_refresh() -> None:
        nonlocal refresh_ran
        refresh_ran = True

    observer = IsolatedCredentialStoreObserver(
        store_snapshot_command=lambda: "store-snapshot",
        outside_store_snapshot_command=lambda: "outside-snapshot",
        store_private_command=lambda: False,
        forced_expiry_marker_command=lambda: False,
        force_expiry_command=force_expiry,
        provider_refresh_command=run_provider_refresh,
    )

    observation = observer.observe_forced_refresh()

    assert observation.observation_completed is False
    assert mutation_ran is False
    assert refresh_ran is False


def test_observer_stops_before_refresh_when_expired_store_is_not_private() -> None:
    privacy_results = iter((True, False))
    state = {"store": "baseline", "outside": "unchanged"}
    refresh_ran = False

    def force_expiry() -> None:
        state["store"] = "expired"

    def run_provider_refresh() -> None:
        nonlocal refresh_ran
        refresh_ran = True

    observer = IsolatedCredentialStoreObserver(
        store_snapshot_command=lambda: state["store"],
        outside_store_snapshot_command=lambda: state["outside"],
        store_private_command=lambda: next(privacy_results),
        forced_expiry_marker_command=lambda: False,
        force_expiry_command=force_expiry,
        provider_refresh_command=run_provider_refresh,
    )

    observation = observer.observe_forced_refresh()

    assert observation.observation_completed is False
    assert refresh_ran is False


def test_observer_keeps_missing_mutations_as_negative_evidence() -> None:
    marker = {"present": False}

    def force_expiry() -> None:
        marker["present"] = True

    def run_provider_refresh() -> None:
        marker["present"] = False

    observer = IsolatedCredentialStoreObserver(
        store_snapshot_command=lambda: "unchanged-store",
        outside_store_snapshot_command=lambda: "unchanged-outside",
        store_private_command=lambda: True,
        forced_expiry_marker_command=lambda: marker["present"],
        force_expiry_command=force_expiry,
        provider_refresh_command=run_provider_refresh,
    )

    observation = observer.observe_forced_refresh()

    assert observation == IsolatedCredentialStoreObservation(
        observation_completed=True,
        credential_store_private=True,
        forced_expiry_mutation_observed=False,
        provider_refresh_mutation_observed=False,
        forced_expiry_marker_observed=True,
        forced_expiry_marker_cleared_by_provider=True,
        changes_confined_to_credential_store=True,
    )


@pytest.mark.parametrize("marker_sequence", ((False, False), (False, True, True)))
def test_observer_fails_closed_without_exact_forced_expiry_marker_transition(
    marker_sequence: tuple[bool, ...],
) -> None:
    markers = iter(marker_sequence)
    state = {"store": "baseline"}

    def force_expiry() -> None:
        state["store"] = "expired"

    def provider_refresh() -> None:
        state["store"] = "refreshed"

    observer = IsolatedCredentialStoreObserver(
        store_snapshot_command=lambda: state["store"],
        outside_store_snapshot_command=lambda: "unchanged",
        store_private_command=lambda: True,
        forced_expiry_marker_command=lambda: next(markers),
        force_expiry_command=force_expiry,
        provider_refresh_command=provider_refresh,
    )

    assert observer.observe_forced_refresh().observation_completed is False


def test_incomplete_observation_cannot_make_positive_security_claims() -> None:
    with pytest.raises(ValueError, match="cannot make positive security claims"):
        IsolatedCredentialStoreObservation(
            observation_completed=False,
            credential_store_private=True,
            forced_expiry_mutation_observed=False,
            provider_refresh_mutation_observed=False,
            forced_expiry_marker_observed=False,
            forced_expiry_marker_cleared_by_provider=False,
            changes_confined_to_credential_store=False,
        )
