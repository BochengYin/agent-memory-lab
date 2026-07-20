"""Bounded emergency cleanup for resources acquired before a formal run position."""

from __future__ import annotations

import json
import os
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from math import isfinite
from pathlib import Path

from agent_memory_lab.execution.bounded_subprocess import (
    BoundedSubprocessEvidenceUnproven,
    BoundedSubprocessOutputLimitExceeded,
    BoundedSubprocessTimeoutExpired,
    run_bounded_subprocess,
)
from agent_memory_lab.models.execution import AgentProcessOutputEvidence
from agent_memory_lab.models.memory import validate_stable_identifier
from agent_memory_lab.models.run_records import EmergencyEnvironmentCleanupFailureKind

_CLEANUP_OUTPUT_LIMIT_BYTES = 4096
_MIN_PROCESS_BUDGET_SECONDS = 0.05


@dataclass(frozen=True)
class EnvironmentCleanupCommand:
    """One idempotent, externally supervised absence-proof command.

    The command must emit exactly one strict JSON object on stdout and nothing on
    stderr.  It never receives a shell or the host environment.  Production factories
    register only fixed package-owned cleanup drivers; the orchestrator owns process
    supervision and interprets no provider-controlled text.
    """

    cleanup_id: str
    arguments: tuple[str, ...] = field(repr=False)
    maximum_duration_seconds: float = 1.0
    working_directory: Path = Path("/")

    def __post_init__(self) -> None:
        validate_stable_identifier("cleanup_id", self.cleanup_id)
        if (
            type(self.arguments) is not tuple
            or not self.arguments
            or any(
                type(argument) is not str or not argument or "\x00" in argument
                for argument in self.arguments
            )
        ):
            raise ValueError("cleanup arguments must be non-empty process arguments")
        if not Path(self.arguments[0]).is_absolute():
            raise ValueError("cleanup command requires an absolute executable path")
        if not isinstance(self.working_directory, Path) or not self.working_directory.is_absolute():
            raise ValueError("cleanup working_directory must be an absolute Path")
        if (
            isinstance(self.maximum_duration_seconds, bool)
            or not isinstance(self.maximum_duration_seconds, (int, float))
            or not isfinite(self.maximum_duration_seconds)
            or self.maximum_duration_seconds <= 0
        ):
            raise ValueError("maximum_duration_seconds must be a positive finite number")


@dataclass(frozen=True)
class EnvironmentCleanupAttemptEvidence:
    cleanup_id: str
    resource_absent: bool
    termination_requested: bool
    process_reaped: bool
    streams_drained: bool
    process_group_quiescent: bool
    failure_kind: EmergencyEnvironmentCleanupFailureKind | None

    def __post_init__(self) -> None:
        validate_stable_identifier("cleanup_id", self.cleanup_id)
        for name in (
            "resource_absent",
            "termination_requested",
            "process_reaped",
            "streams_drained",
            "process_group_quiescent",
        ):
            if type(getattr(self, name)) is not bool:
                raise ValueError(f"{name} must be a bool")
        if self.failure_kind is not None and type(self.failure_kind) is not (
            EmergencyEnvironmentCleanupFailureKind
        ):
            raise ValueError("failure_kind must be an allowlisted cleanup failure or None")
        if self.resource_absent != (self.failure_kind is None):
            raise ValueError("resource absence and cleanup failure must be exact complements")
        if self.resource_absent and (
            not self.process_reaped or not self.streams_drained or not self.process_group_quiescent
        ):
            raise ValueError("resource absence requires complete process lifecycle evidence")


@dataclass(frozen=True)
class EnvironmentCleanupResult:
    resolved_timeout_seconds: int
    started_monotonic: float
    deadline_monotonic: float
    ended_monotonic: float
    attempts: tuple[EnvironmentCleanupAttemptEvidence, ...]
    clock_integrity: bool
    continuation_safe: bool

    def __post_init__(self) -> None:
        if type(self.resolved_timeout_seconds) is not int or self.resolved_timeout_seconds <= 0:
            raise ValueError("resolved_timeout_seconds must be a positive int")
        for name in ("started_monotonic", "deadline_monotonic", "ended_monotonic"):
            value = getattr(self, name)
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not isfinite(value)
            ):
                raise ValueError(f"{name} must be a finite number")
        if self.deadline_monotonic != self.started_monotonic + self.resolved_timeout_seconds:
            raise ValueError("cleanup deadline must derive from its resolved timeout")
        if self.ended_monotonic < self.started_monotonic:
            raise ValueError("cleanup cannot end before it starts")
        if type(self.attempts) is not tuple or any(
            type(attempt) is not EnvironmentCleanupAttemptEvidence for attempt in self.attempts
        ):
            raise ValueError("attempts must be cleanup evidence values")
        if type(self.clock_integrity) is not bool:
            raise ValueError("clock_integrity must be a bool")
        if type(self.continuation_safe) is not bool:
            raise ValueError("continuation_safe must be a bool")
        if self.continuation_safe != (
            self.clock_integrity
            and self.ended_monotonic < self.deadline_monotonic
            and all(attempt.resource_absent for attempt in self.attempts)
        ):
            raise ValueError("continuation safety must equal exact resource-absence proof")


def execute_environment_cleanup_commands(
    commands: tuple[EnvironmentCleanupCommand, ...],
    *,
    resolved_timeout_seconds: int,
    monotonic_clock: Callable[[], float] = time.monotonic,
) -> EnvironmentCleanupResult:
    """Execute LIFO cleanup under one independent environment-close clock."""

    if type(commands) is not tuple or any(
        type(command) is not EnvironmentCleanupCommand for command in commands
    ):
        raise TypeError("commands must be EnvironmentCleanupCommand values")
    if type(resolved_timeout_seconds) is not int or resolved_timeout_seconds <= 0:
        raise ValueError("resolved_timeout_seconds must be a positive int")
    if not callable(monotonic_clock):
        raise ValueError("monotonic_clock must be callable")
    started = monotonic_clock()
    if isinstance(started, bool) or not isinstance(started, (int, float)) or not isfinite(started):
        raise ValueError("monotonic_clock must return a finite number")
    last_observed = started
    clock_integrity = True

    def observe_clock() -> float:
        nonlocal last_observed, clock_integrity
        observed = monotonic_clock()
        if (
            isinstance(observed, bool)
            or not isinstance(observed, (int, float))
            or not isfinite(observed)
        ):
            clock_integrity = False
            return last_observed
        if observed < last_observed:
            clock_integrity = False
            return last_observed
        last_observed = observed
        return observed

    deadline = started + resolved_timeout_seconds
    pending = list(reversed(commands))
    attempts: list[EnvironmentCleanupAttemptEvidence] = []
    for index, command in enumerate(pending):
        remaining = deadline - observe_clock()
        remaining_slots = len(pending) - index
        if remaining <= 2 * _MIN_PROCESS_BUDGET_SECONDS:
            attempts.append(_not_started_attempt(command.cleanup_id))
            continue
        allocated = min(command.maximum_duration_seconds, remaining / remaining_slots)
        if allocated <= 2 * _MIN_PROCESS_BUDGET_SECONDS:
            attempts.append(_not_started_attempt(command.cleanup_id))
            continue
        termination_timeout = max(_MIN_PROCESS_BUDGET_SECONDS, allocated / 3)
        execution_timeout = max(
            _MIN_PROCESS_BUDGET_SECONDS,
            allocated - termination_timeout,
        )
        attempts.append(
            _execute_cleanup_command(
                command,
                timeout_seconds=execution_timeout,
                termination_timeout_seconds=termination_timeout,
            )
        )
    ended = observe_clock()
    evidence = tuple(attempts)
    return EnvironmentCleanupResult(
        resolved_timeout_seconds=resolved_timeout_seconds,
        started_monotonic=started,
        deadline_monotonic=deadline,
        ended_monotonic=ended,
        attempts=evidence,
        clock_integrity=clock_integrity,
        continuation_safe=(
            clock_integrity
            and ended < deadline
            and all(attempt.resource_absent for attempt in evidence)
        ),
    )


def _execute_cleanup_command(
    command: EnvironmentCleanupCommand,
    *,
    timeout_seconds: float,
    termination_timeout_seconds: float,
) -> EnvironmentCleanupAttemptEvidence:
    try:
        completed = run_bounded_subprocess(
            command.arguments,
            timeout_seconds=timeout_seconds,
            termination_timeout_seconds=termination_timeout_seconds,
            output_limit_bytes=_CLEANUP_OUTPUT_LIMIT_BYTES,
            environment=_cleanup_environment(),
            working_directory=command.working_directory,
        )
    except BoundedSubprocessEvidenceUnproven as error:
        return _failed_attempt(
            command.cleanup_id,
            EmergencyEnvironmentCleanupFailureKind.EVIDENCE_UNPROVEN,
            error.output_evidence,
        )
    except BoundedSubprocessOutputLimitExceeded as error:
        return _failed_attempt(
            command.cleanup_id,
            EmergencyEnvironmentCleanupFailureKind.OUTPUT_LIMIT_EXCEEDED,
            error.output_evidence,
        )
    except BoundedSubprocessTimeoutExpired as error:
        return _failed_attempt(
            command.cleanup_id,
            EmergencyEnvironmentCleanupFailureKind.TIMEOUT_EXPIRED,
            error.output_evidence,
        )
    except BaseException:
        return _control_failed_attempt(command.cleanup_id)
    evidence = completed.output_evidence
    if completed.returncode != 0:
        return _failed_attempt(
            command.cleanup_id,
            EmergencyEnvironmentCleanupFailureKind.NON_ZERO_EXIT,
            evidence,
        )
    if completed.stderr or not _is_exact_absence_proof(completed.stdout):
        return _failed_attempt(
            command.cleanup_id,
            EmergencyEnvironmentCleanupFailureKind.INVALID_ABSENCE_PROOF,
            evidence,
        )
    return EnvironmentCleanupAttemptEvidence(
        cleanup_id=command.cleanup_id,
        resource_absent=True,
        termination_requested=evidence.termination_requested,
        process_reaped=evidence.process_reaped,
        streams_drained=evidence.streams_drained,
        process_group_quiescent=evidence.process_group_quiescent,
        failure_kind=None,
    )


def _failed_attempt(
    cleanup_id: str,
    failure_kind: EmergencyEnvironmentCleanupFailureKind,
    evidence: AgentProcessOutputEvidence,
) -> EnvironmentCleanupAttemptEvidence:
    return EnvironmentCleanupAttemptEvidence(
        cleanup_id=cleanup_id,
        resource_absent=False,
        termination_requested=evidence.termination_requested,
        process_reaped=evidence.process_reaped,
        streams_drained=evidence.streams_drained,
        process_group_quiescent=evidence.process_group_quiescent,
        failure_kind=failure_kind,
    )


def _not_started_attempt(cleanup_id: str) -> EnvironmentCleanupAttemptEvidence:
    return EnvironmentCleanupAttemptEvidence(
        cleanup_id=cleanup_id,
        resource_absent=False,
        termination_requested=False,
        process_reaped=False,
        streams_drained=False,
        process_group_quiescent=False,
        failure_kind=(EmergencyEnvironmentCleanupFailureKind.ENVIRONMENT_CLOSE_DEADLINE_EXPIRED),
    )


def _control_failed_attempt(cleanup_id: str) -> EnvironmentCleanupAttemptEvidence:
    return EnvironmentCleanupAttemptEvidence(
        cleanup_id=cleanup_id,
        resource_absent=False,
        termination_requested=False,
        process_reaped=False,
        streams_drained=False,
        process_group_quiescent=False,
        failure_kind=EmergencyEnvironmentCleanupFailureKind.CLEANUP_CONTROL_ERROR,
    )


def _cleanup_environment() -> dict[str, str]:
    return {
        "HOME": "/nonexistent",
        "LANG": "C",
        "LC_ALL": "C",
        "PATH": os.defpath,
    }


def _is_exact_absence_proof(output: str) -> bool:
    try:
        value = json.loads(
            output,
            object_pairs_hook=_object_without_duplicate_keys,
            parse_constant=_reject_non_finite_number,
        )
    except (TypeError, ValueError, json.JSONDecodeError):
        return False
    return (
        type(value) is dict
        and set(value) == {"resource_absent", "schema_version"}
        and type(value["resource_absent"]) is bool
        and value["resource_absent"] is True
        and type(value["schema_version"]) is int
        and value["schema_version"] == 1
    )


def _object_without_duplicate_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    value: dict[str, object] = {}
    for name, item in pairs:
        if name in value:
            raise ValueError("cleanup evidence contains a duplicate key")
        value[name] = item
    return value


def _reject_non_finite_number(value: str) -> object:
    raise ValueError(f"cleanup evidence contains non-finite number {value}")
