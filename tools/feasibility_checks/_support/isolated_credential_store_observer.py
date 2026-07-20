"""Opaque mutation evidence for one disposable credential store."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class IsolatedCredentialStoreObservation:
    """Boolean-only forced-refresh evidence safe for logs and records."""

    observation_completed: bool
    credential_store_private: bool
    forced_expiry_mutation_observed: bool
    provider_refresh_mutation_observed: bool
    forced_expiry_marker_observed: bool
    forced_expiry_marker_cleared_by_provider: bool
    changes_confined_to_credential_store: bool

    def __post_init__(self) -> None:
        for name in (
            "observation_completed",
            "credential_store_private",
            "forced_expiry_mutation_observed",
            "provider_refresh_mutation_observed",
            "forced_expiry_marker_observed",
            "forced_expiry_marker_cleared_by_provider",
            "changes_confined_to_credential_store",
        ):
            if type(getattr(self, name)) is not bool:
                raise ValueError(f"{name} must be a bool")
        if not self.observation_completed and any(
            (
                self.credential_store_private,
                self.forced_expiry_mutation_observed,
                self.provider_refresh_mutation_observed,
                self.forced_expiry_marker_observed,
                self.forced_expiry_marker_cleared_by_provider,
                self.changes_confined_to_credential_store,
            )
        ):
            raise ValueError("an incomplete observation cannot make positive security claims")


class IsolatedCredentialStoreObserver:
    """Observe three opaque snapshots around forced expiry and provider refresh."""

    def __init__(
        self,
        *,
        store_snapshot_command: Callable[[], Any],
        outside_store_snapshot_command: Callable[[], Any],
        store_private_command: Callable[[], bool],
        forced_expiry_marker_command: Callable[[], bool],
        force_expiry_command: Callable[[], None],
        provider_refresh_command: Callable[[], None],
    ) -> None:
        commands = (
            store_snapshot_command,
            outside_store_snapshot_command,
            store_private_command,
            forced_expiry_marker_command,
            force_expiry_command,
            provider_refresh_command,
        )
        if any(not callable(command) for command in commands):
            raise TypeError("credential store observer commands must be callable")
        self._store_snapshot_command = store_snapshot_command
        self._outside_store_snapshot_command = outside_store_snapshot_command
        self._store_private_command = store_private_command
        self._forced_expiry_marker_command = forced_expiry_marker_command
        self._force_expiry_command = force_expiry_command
        self._provider_refresh_command = provider_refresh_command

    def __repr__(self) -> str:
        return "IsolatedCredentialStoreObserver(<injected-commands>)"

    def observe_forced_refresh(self) -> IsolatedCredentialStoreObservation:
        try:
            _require_private_store(self._store_private_command())
            baseline_store = self._store_snapshot_command()
            baseline_outside = self._outside_store_snapshot_command()
            _require_forced_expiry_marker(
                self._forced_expiry_marker_command(),
                expected=False,
            )

            _require_no_command_output(self._force_expiry_command())
            _require_private_store(self._store_private_command())
            expired_store = self._store_snapshot_command()
            expired_outside = self._outside_store_snapshot_command()
            _require_forced_expiry_marker(
                self._forced_expiry_marker_command(),
                expected=True,
            )

            _require_no_command_output(self._provider_refresh_command())
            _require_private_store(self._store_private_command())
            refreshed_store = self._store_snapshot_command()
            refreshed_outside = self._outside_store_snapshot_command()
            _require_forced_expiry_marker(
                self._forced_expiry_marker_command(),
                expected=False,
            )

            return IsolatedCredentialStoreObservation(
                observation_completed=True,
                credential_store_private=True,
                forced_expiry_mutation_observed=baseline_store != expired_store,
                provider_refresh_mutation_observed=expired_store != refreshed_store,
                forced_expiry_marker_observed=True,
                forced_expiry_marker_cleared_by_provider=True,
                changes_confined_to_credential_store=(
                    baseline_outside == expired_outside == refreshed_outside
                ),
            )
        except BaseException:
            return IsolatedCredentialStoreObservation(
                observation_completed=False,
                credential_store_private=False,
                forced_expiry_mutation_observed=False,
                provider_refresh_mutation_observed=False,
                forced_expiry_marker_observed=False,
                forced_expiry_marker_cleared_by_provider=False,
                changes_confined_to_credential_store=False,
            )


def _require_private_store(value: object) -> None:
    if type(value) is not bool:
        raise TypeError("credential store privacy probe must return a bool")
    if value is not True:
        raise ValueError("credential store privacy could not be proven")


def _require_forced_expiry_marker(value: object, *, expected: bool) -> None:
    if type(value) is not bool:
        raise TypeError("forced-expiry marker probe must return a bool")
    if value is not expected:
        raise ValueError("forced-expiry marker transition could not be proven")


def _require_no_command_output(value: object) -> None:
    if value is not None:
        raise TypeError("credential store mutation command must not return output")
