"""Crash-recoverable, payload-free control journal for learning-v1 cycles."""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path

from agent_memory_lab.experiment_orchestrator.learning_closed_loop_authorization import (
    authorize_learning_production_manifest,
    require_learning_closed_loop_authorization,
    require_learning_closed_loop_static_scope,
)
from agent_memory_lab.experiment_orchestrator.learning_production_probe import (
    LearningRuntimeProbeError,
)
from agent_memory_lab.experiment_orchestrator.learning_production_dispatcher import (
    LearningProductionDispatchResult,
)
from agent_memory_lab.models.learning_validation import require_lowercase_sha256
from agent_memory_lab.models.memory import validate_stable_identifier


LEARNING_CLOSED_LOOP_EVENT_SCHEMA_VERSION = 1
_AUTHORIZATION_FILENAME = "authorization.json"
_EVENT_DIRECTORY = "events"
_MAX_CONTROL_BYTES = 1024 * 1024


class LearningClosedLoopStage(StrEnum):
    AUTHORIZATION_VERIFIED = "authorization_verified"
    PROBES_STARTED = "probes_started"
    PROBES_COMPLETED = "probes_completed"
    MANIFEST_ADMITTED = "manifest_admitted"
    DISPATCH_STARTED = "dispatch_started"
    DISPATCH_COMPLETED = "dispatch_completed"
    REPAIR_REQUIRED = "repair_required"
    EXPERIMENT_COMPLETED = "experiment_completed"


@dataclass(frozen=True)
class LearningClosedLoopEvent:
    """One sanitized state transition; never provider/evaluator/candidate payload."""

    schema_version: int
    event_ordinal: int
    cycle_ordinal: int
    stage: LearningClosedLoopStage
    observed_at_utc: datetime
    production_manifest_sha256: str | None
    planned_run_count: int
    started_run_count: int
    finished_run_count: int
    partial_run_count: int
    not_started_run_count: int
    typed_stop_reasons: tuple[str, ...]
    formal_score_allowed: bool = False

    def __post_init__(self) -> None:
        if self.schema_version != LEARNING_CLOSED_LOOP_EVENT_SCHEMA_VERSION:
            raise ValueError("unsupported learning closed-loop event schema")
        for name in ("event_ordinal", "planned_run_count"):
            value = getattr(self, name)
            if type(value) is not int or value <= 0:
                raise ValueError(f"{name} must be a positive integer")
        if type(self.cycle_ordinal) is not int or self.cycle_ordinal < 0:
            raise ValueError("cycle_ordinal must be a non-negative integer")
        if type(self.stage) is not LearningClosedLoopStage:
            raise ValueError("stage must be a LearningClosedLoopStage")
        observed = _utc_seconds("observed_at_utc", self.observed_at_utc)
        for name in (
            "started_run_count",
            "finished_run_count",
            "partial_run_count",
            "not_started_run_count",
        ):
            value = getattr(self, name)
            if type(value) is not int or value < 0:
                raise ValueError(f"{name} must be a non-negative integer")
        if self.started_run_count + self.not_started_run_count != self.planned_run_count:
            raise ValueError("started and NotStarted counts must partition planned runs")
        if self.finished_run_count + self.partial_run_count > self.started_run_count:
            raise ValueError("terminal run counts cannot exceed started runs")
        if (
            type(self.typed_stop_reasons) is not tuple
            or self.typed_stop_reasons != tuple(sorted(set(self.typed_stop_reasons)))
        ):
            raise ValueError("typed_stop_reasons must be a sorted unique tuple")
        for reason in self.typed_stop_reasons:
            validate_stable_identifier("typed_stop_reason", reason)
        if self.typed_stop_reasons and self.stage not in {
            LearningClosedLoopStage.DISPATCH_COMPLETED,
            LearningClosedLoopStage.REPAIR_REQUIRED,
        }:
            raise ValueError("typed stop reasons are invalid before a stopped result")
        manifest_required = self.stage in {
            LearningClosedLoopStage.MANIFEST_ADMITTED,
            LearningClosedLoopStage.DISPATCH_STARTED,
            LearningClosedLoopStage.DISPATCH_COMPLETED,
            LearningClosedLoopStage.EXPERIMENT_COMPLETED,
        }
        if manifest_required:
            require_lowercase_sha256(
                "production_manifest_sha256",
                self.production_manifest_sha256,
            )
        elif (
            self.stage is LearningClosedLoopStage.REPAIR_REQUIRED
            and self.production_manifest_sha256 is not None
        ):
            require_lowercase_sha256(
                "production_manifest_sha256",
                self.production_manifest_sha256,
            )
        elif self.production_manifest_sha256 is not None:
            raise ValueError("pre-manifest event cannot bind a production manifest")
        if self.stage is LearningClosedLoopStage.AUTHORIZATION_VERIFIED:
            if self.cycle_ordinal != 0 or any(
                (
                    self.started_run_count,
                    self.finished_run_count,
                    self.partial_run_count,
                )
            ):
                raise ValueError("authorization event must precede every execution cycle")
        elif self.cycle_ordinal <= 0:
            raise ValueError("execution event requires a positive cycle ordinal")
        if self.stage is LearningClosedLoopStage.EXPERIMENT_COMPLETED and (
            self.started_run_count != self.planned_run_count
            or self.finished_run_count != self.planned_run_count
            or self.partial_run_count != 0
            or self.not_started_run_count != 0
            or self.typed_stop_reasons
        ):
            raise ValueError("experiment completion requires exact all-Finished cover")
        if self.formal_score_allowed is not False:
            raise ValueError("closed-loop learning cannot authorize a formal score")
        object.__setattr__(self, "observed_at_utc", observed)


def _utc_seconds(name: str, value: datetime) -> datetime:
    if type(value) is not datetime or value.tzinfo is None:
        raise ValueError(f"{name} must be timezone-aware")
    normalized = value.astimezone(UTC)
    if normalized.microsecond:
        raise ValueError(f"{name} must use whole-second precision")
    return normalized


def _format_utc(value: datetime) -> str:
    return _utc_seconds("observed_at_utc", value).strftime("%Y-%m-%dT%H:%M:%SZ")


def _event_payload(event: LearningClosedLoopEvent) -> dict[str, object]:
    return {
        "schema_version": event.schema_version,
        "event_ordinal": event.event_ordinal,
        "cycle_ordinal": event.cycle_ordinal,
        "stage": event.stage.value,
        "observed_at_utc": _format_utc(event.observed_at_utc),
        "production_manifest_sha256": event.production_manifest_sha256,
        "run_counts": {
            "planned": event.planned_run_count,
            "started": event.started_run_count,
            "finished": event.finished_run_count,
            "partial": event.partial_run_count,
            "not_started": event.not_started_run_count,
        },
        "typed_stop_reasons": list(event.typed_stop_reasons),
        "formal_score_allowed": False,
    }


def encode_learning_closed_loop_event(event: LearningClosedLoopEvent) -> bytes:
    if type(event) is not LearningClosedLoopEvent:
        raise TypeError("event must be a LearningClosedLoopEvent")
    return (
        json.dumps(
            _event_payload(event),
            sort_keys=True,
            indent=2,
            ensure_ascii=True,
            allow_nan=False,
        )
        + "\n"
    ).encode("ascii")


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    value: dict[str, object] = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("duplicate JSON object key")
        value[key] = item
    return value


def decode_learning_closed_loop_event(encoded: bytes) -> LearningClosedLoopEvent:
    if type(encoded) is not bytes or not encoded or len(encoded) > _MAX_CONTROL_BYTES:
        raise ValueError("learning closed-loop event bytes are invalid")
    try:
        raw = json.loads(
            encoded.decode("ascii"),
            object_pairs_hook=_unique_object,
        )
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as error:
        raise ValueError("learning closed-loop event JSON is invalid") from error
    if type(raw) is not dict or set(raw) != {
        "schema_version",
        "event_ordinal",
        "cycle_ordinal",
        "stage",
        "observed_at_utc",
        "production_manifest_sha256",
        "run_counts",
        "typed_stop_reasons",
        "formal_score_allowed",
    }:
        raise ValueError("learning closed-loop event fields are invalid")
    counts = raw["run_counts"]
    reasons = raw["typed_stop_reasons"]
    if type(counts) is not dict or set(counts) != {
        "planned",
        "started",
        "finished",
        "partial",
        "not_started",
    }:
        raise ValueError("learning closed-loop run counts are invalid")
    if type(reasons) is not list or any(type(reason) is not str for reason in reasons):
        raise ValueError("learning closed-loop typed stop reasons are invalid")
    try:
        observed = datetime.strptime(
            raw["observed_at_utc"],
            "%Y-%m-%dT%H:%M:%SZ",
        ).replace(tzinfo=UTC)
        event = LearningClosedLoopEvent(
            schema_version=raw["schema_version"],
            event_ordinal=raw["event_ordinal"],
            cycle_ordinal=raw["cycle_ordinal"],
            stage=LearningClosedLoopStage(raw["stage"]),
            observed_at_utc=observed,
            production_manifest_sha256=raw["production_manifest_sha256"],
            planned_run_count=counts["planned"],
            started_run_count=counts["started"],
            finished_run_count=counts["finished"],
            partial_run_count=counts["partial"],
            not_started_run_count=counts["not_started"],
            typed_stop_reasons=tuple(reasons),
            formal_score_allowed=raw["formal_score_allowed"],
        )
    except (KeyError, TypeError, ValueError) as error:
        raise ValueError("learning closed-loop event semantics are invalid") from error
    if encode_learning_closed_loop_event(event) != encoded:
        raise ValueError("learning closed-loop event bytes must be canonical")
    return event


_ALLOWED_NEXT_STAGES = {
    LearningClosedLoopStage.AUTHORIZATION_VERIFIED: (
        LearningClosedLoopStage.PROBES_STARTED,
    ),
    LearningClosedLoopStage.PROBES_STARTED: (
        LearningClosedLoopStage.PROBES_COMPLETED,
        LearningClosedLoopStage.REPAIR_REQUIRED,
    ),
    LearningClosedLoopStage.PROBES_COMPLETED: (
        LearningClosedLoopStage.MANIFEST_ADMITTED,
        LearningClosedLoopStage.REPAIR_REQUIRED,
    ),
    LearningClosedLoopStage.MANIFEST_ADMITTED: (
        LearningClosedLoopStage.DISPATCH_STARTED,
    ),
    LearningClosedLoopStage.DISPATCH_STARTED: (
        LearningClosedLoopStage.DISPATCH_COMPLETED,
    ),
    LearningClosedLoopStage.DISPATCH_COMPLETED: (
        LearningClosedLoopStage.REPAIR_REQUIRED,
        LearningClosedLoopStage.EXPERIMENT_COMPLETED,
    ),
    LearningClosedLoopStage.REPAIR_REQUIRED: (
        LearningClosedLoopStage.PROBES_STARTED,
    ),
    LearningClosedLoopStage.EXPERIMENT_COMPLETED: (),
}


class LearningClosedLoopJournal:
    """Exclusive event files make dispatch/repair state recoverable after restart."""

    def __init__(
        self,
        *,
        root: Path,
        authorization_sha256: str,
        events: tuple[LearningClosedLoopEvent, ...],
    ) -> None:
        self._root = root
        self._authorization_sha256 = authorization_sha256
        self._events = events

    @property
    def events(self) -> tuple[LearningClosedLoopEvent, ...]:
        return self._events

    @classmethod
    def initialize(
        cls,
        *,
        root: Path,
        authorization_bytes: bytes,
        authorized_authorization_sha256: str,
        observed_at_utc: datetime,
    ) -> "LearningClosedLoopJournal":
        authorization = require_learning_closed_loop_authorization(
            authorization_bytes=authorization_bytes,
            authorized_authorization_sha256=authorized_authorization_sha256,
        )
        if not isinstance(root, Path) or root.exists() or root.is_symlink():
            raise ValueError("closed-loop journal root must be a new Path")
        root.mkdir(parents=True, exist_ok=False)
        events_root = root / _EVENT_DIRECTORY
        events_root.mkdir()
        _exclusive_write(root / _AUTHORIZATION_FILENAME, authorization_bytes)
        first = LearningClosedLoopEvent(
            schema_version=LEARNING_CLOSED_LOOP_EVENT_SCHEMA_VERSION,
            event_ordinal=1,
            cycle_ordinal=0,
            stage=LearningClosedLoopStage.AUTHORIZATION_VERIFIED,
            observed_at_utc=observed_at_utc,
            production_manifest_sha256=None,
            planned_run_count=authorization.run_count,
            started_run_count=0,
            finished_run_count=0,
            partial_run_count=0,
            not_started_run_count=authorization.run_count,
            typed_stop_reasons=(),
        )
        _exclusive_write(events_root / "000001.json", encode_learning_closed_loop_event(first))
        _fsync_directory(events_root)
        _fsync_directory(root)
        return cls(
            root=root,
            authorization_sha256=authorized_authorization_sha256,
            events=(first,),
        )

    @classmethod
    def open(
        cls,
        *,
        root: Path,
        authorization_bytes: bytes,
        authorized_authorization_sha256: str,
    ) -> "LearningClosedLoopJournal":
        require_learning_closed_loop_authorization(
            authorization_bytes=authorization_bytes,
            authorized_authorization_sha256=authorized_authorization_sha256,
        )
        if not isinstance(root, Path) or not root.is_dir() or root.is_symlink():
            raise ValueError("closed-loop journal root is unavailable")
        authorization_path = root / _AUTHORIZATION_FILENAME
        if authorization_path.is_symlink() or not authorization_path.is_file():
            raise ValueError("closed-loop journal authorization artifact is unavailable")
        retained_authorization = authorization_path.read_bytes()
        if retained_authorization != authorization_bytes:
            raise ValueError("closed-loop journal authorization bytes drifted")
        event_root = root / _EVENT_DIRECTORY
        if not event_root.is_dir() or event_root.is_symlink():
            raise ValueError("closed-loop event directory is unavailable")
        paths = sorted(event_root.iterdir())
        if not paths:
            raise ValueError("closed-loop journal has no authorization event")
        for ordinal, path in enumerate(paths, start=1):
            if path.is_symlink() or not path.is_file() or path.name != f"{ordinal:06d}.json":
                raise ValueError("closed-loop event path sequence drifted")
        events = tuple(decode_learning_closed_loop_event(path.read_bytes()) for path in paths)
        for ordinal, (path, event) in enumerate(zip(paths, events, strict=True), start=1):
            if event.event_ordinal != ordinal:
                raise ValueError("closed-loop event ordinal drifted")
            if ordinal == 1:
                if event.stage is not LearningClosedLoopStage.AUTHORIZATION_VERIFIED:
                    raise ValueError("closed-loop journal lacks initial authorization")
            else:
                _validate_transition(events[ordinal - 2], event)
        return cls(
            root=root,
            authorization_sha256=authorized_authorization_sha256,
            events=events,
        )

    def append(self, event: LearningClosedLoopEvent) -> None:
        if type(event) is not LearningClosedLoopEvent:
            raise TypeError("event must be a LearningClosedLoopEvent")
        previous = self._events[-1]
        if previous.stage is LearningClosedLoopStage.EXPERIMENT_COMPLETED:
            raise ValueError("closed-loop journal is already terminal")
        if event.event_ordinal != len(self._events) + 1:
            raise ValueError("closed-loop event ordinal must be consecutive")
        _validate_transition(previous, event)
        destination = self._root / _EVENT_DIRECTORY / f"{event.event_ordinal:06d}.json"
        _exclusive_write(destination, encode_learning_closed_loop_event(event))
        _fsync_directory(destination.parent)
        self._events = self._events + (event,)

    def begin_probes(self, *, observed_at_utc: datetime) -> LearningClosedLoopEvent:
        event = self._new_event(
            stage=LearningClosedLoopStage.PROBES_STARTED,
            observed_at_utc=observed_at_utc,
        )
        self.append(event)
        return event

    def complete_probes(self, *, observed_at_utc: datetime) -> LearningClosedLoopEvent:
        event = self._new_event(
            stage=LearningClosedLoopStage.PROBES_COMPLETED,
            observed_at_utc=observed_at_utc,
        )
        self.append(event)
        return event

    def admit_manifest(
        self,
        *,
        production_manifest_sha256: str,
        observed_at_utc: datetime,
    ) -> LearningClosedLoopEvent:
        event = self._new_event(
            stage=LearningClosedLoopStage.MANIFEST_ADMITTED,
            observed_at_utc=observed_at_utc,
            production_manifest_sha256=production_manifest_sha256,
        )
        self.append(event)
        return event

    def begin_dispatch(self, *, observed_at_utc: datetime) -> LearningClosedLoopEvent:
        event = self._new_event(
            stage=LearningClosedLoopStage.DISPATCH_STARTED,
            observed_at_utc=observed_at_utc,
            production_manifest_sha256=(
                self._events[-1].production_manifest_sha256
            ),
        )
        self.append(event)
        return event

    def require_repair(
        self,
        *,
        typed_stop_reasons: tuple[str, ...],
        observed_at_utc: datetime,
    ) -> LearningClosedLoopEvent:
        if not typed_stop_reasons:
            raise ValueError("repair transition requires a typed stop reason")
        previous = self._events[-1]
        event = self._new_event(
            stage=LearningClosedLoopStage.REPAIR_REQUIRED,
            observed_at_utc=observed_at_utc,
            production_manifest_sha256=previous.production_manifest_sha256,
            started_run_count=previous.started_run_count,
            finished_run_count=previous.finished_run_count,
            partial_run_count=previous.partial_run_count,
            not_started_run_count=previous.not_started_run_count,
            typed_stop_reasons=typed_stop_reasons,
        )
        self.append(event)
        return event

    def _new_event(
        self,
        *,
        stage: LearningClosedLoopStage,
        observed_at_utc: datetime,
        production_manifest_sha256: str | None = None,
        started_run_count: int = 0,
        finished_run_count: int = 0,
        partial_run_count: int = 0,
        not_started_run_count: int | None = None,
        typed_stop_reasons: tuple[str, ...] = (),
    ) -> LearningClosedLoopEvent:
        planned = self._events[0].planned_run_count
        cycle = (
            self._events[-1].cycle_ordinal + 1
            if stage is LearningClosedLoopStage.PROBES_STARTED
            else self._events[-1].cycle_ordinal
        )
        return LearningClosedLoopEvent(
            schema_version=LEARNING_CLOSED_LOOP_EVENT_SCHEMA_VERSION,
            event_ordinal=len(self._events) + 1,
            cycle_ordinal=cycle,
            stage=stage,
            observed_at_utc=observed_at_utc,
            production_manifest_sha256=production_manifest_sha256,
            planned_run_count=planned,
            started_run_count=started_run_count,
            finished_run_count=finished_run_count,
            partial_run_count=partial_run_count,
            not_started_run_count=(
                planned - started_run_count
                if not_started_run_count is None
                else not_started_run_count
            ),
            typed_stop_reasons=typed_stop_reasons,
        )

    def complete_dispatch(
        self,
        *,
        result: LearningProductionDispatchResult,
        observed_at_utc: datetime,
    ) -> LearningClosedLoopEvent:
        if type(result) is not LearningProductionDispatchResult:
            raise TypeError("result must be a LearningProductionDispatchResult")
        previous = self._events[-1]
        if previous.stage is not LearningClosedLoopStage.DISPATCH_STARTED:
            raise ValueError("dispatch completion requires a started dispatch")
        if result.production_manifest_sha256 != previous.production_manifest_sha256:
            raise ValueError("dispatch result manifest drifted from the admitted cycle")
        planned = self._events[0].planned_run_count
        if len(result.states) != planned:
            raise ValueError("dispatch result lacks exact planned run-state cover")
        started = sum(state.started for state in result.states)
        finished = sum(state.completed for state in result.states)
        partial = sum(state.partial for state in result.states)
        not_started = sum(state.not_started for state in result.states)
        reasons = tuple(
            sorted(
                {
                    state.typed_failure_reason.value
                    for state in result.states
                    if state.typed_failure_reason is not None
                }
                | {failure.reason.value for failure in result.failures}
            )
        )
        completed = self._new_event(
            stage=LearningClosedLoopStage.DISPATCH_COMPLETED,
            observed_at_utc=observed_at_utc,
            production_manifest_sha256=result.production_manifest_sha256,
            started_run_count=started,
            finished_run_count=finished,
            partial_run_count=partial,
            not_started_run_count=not_started,
            typed_stop_reasons=reasons,
        )
        self.append(completed)
        terminal_stage = (
            LearningClosedLoopStage.EXPERIMENT_COMPLETED
            if (
                result.report is not None
                and not result.failures
                and started == planned
                and finished == planned
                and partial == 0
                and not_started == 0
            )
            else LearningClosedLoopStage.REPAIR_REQUIRED
        )
        terminal_reasons = reasons
        if terminal_stage is LearningClosedLoopStage.REPAIR_REQUIRED and not terminal_reasons:
            terminal_reasons = ("incomplete_manifest_cover",)
        terminal = self._new_event(
            stage=terminal_stage,
            observed_at_utc=observed_at_utc,
            production_manifest_sha256=result.production_manifest_sha256,
            started_run_count=started,
            finished_run_count=finished,
            partial_run_count=partial,
            not_started_run_count=not_started,
            typed_stop_reasons=terminal_reasons,
        )
        self.append(terminal)
        return terminal


@dataclass(frozen=True)
class LearningClosedLoopCycleOutcome:
    terminal_event: LearningClosedLoopEvent
    dispatch_result: LearningProductionDispatchResult | None

    def __post_init__(self) -> None:
        if type(self.terminal_event) is not LearningClosedLoopEvent:
            raise ValueError("terminal_event must be a LearningClosedLoopEvent")
        if self.terminal_event.stage not in {
            LearningClosedLoopStage.REPAIR_REQUIRED,
            LearningClosedLoopStage.EXPERIMENT_COMPLETED,
        }:
            raise ValueError("closed-loop cycle outcome must be terminal for its cycle")
        if self.dispatch_result is not None and type(
            self.dispatch_result
        ) is not LearningProductionDispatchResult:
            raise ValueError("dispatch_result must be exact or None")
        if (
            self.terminal_event.stage is LearningClosedLoopStage.EXPERIMENT_COMPLETED
            and self.dispatch_result is None
        ):
            raise ValueError("experiment completion requires a dispatch result")


def execute_learning_closed_loop_cycle(
    *,
    journal: LearningClosedLoopJournal,
    authorization_bytes: bytes,
    authorized_authorization_sha256: str,
    suite_bytes: bytes,
    expanded_suite: object,
    runtime: object,
    now_utc: Callable[[], datetime],
    probe_operation: Callable[[], object],
    prepare_operation: Callable[[object], object],
    dispatch_operation: Callable[[object, str], LearningProductionDispatchResult],
) -> LearningClosedLoopCycleOutcome:
    """Run one authorized probe→manifest→dispatch cycle with exact handoff."""

    if type(journal) is not LearningClosedLoopJournal:
        raise TypeError("journal must be a LearningClosedLoopJournal")
    for name, operation in (
        ("now_utc", now_utc),
        ("probe_operation", probe_operation),
        ("prepare_operation", prepare_operation),
        ("dispatch_operation", dispatch_operation),
    ):
        if not callable(operation):
            raise TypeError(f"{name} must be callable")
    authorization = require_learning_closed_loop_authorization(
        authorization_bytes=authorization_bytes,
        authorized_authorization_sha256=authorized_authorization_sha256,
    )
    require_learning_closed_loop_static_scope(
        authorization,
        suite_bytes=suite_bytes,
        expanded_suite=expanded_suite,
        runtime=runtime,
    )
    journal.begin_probes(observed_at_utc=now_utc())
    try:
        probe_result = probe_operation()
    except LearningRuntimeProbeError as error:
        terminal = journal.require_repair(
            typed_stop_reasons=(
                f"probe:{error.coding_agent_id}:{error.failure.value}",
            ),
            observed_at_utc=now_utc(),
        )
        return LearningClosedLoopCycleOutcome(
            terminal_event=terminal,
            dispatch_result=None,
        )
    journal.complete_probes(observed_at_utc=now_utc())
    prepared = prepare_operation(probe_result)
    manifest_bytes = getattr(prepared, "manifest_bytes", None)
    manifest_sha256 = getattr(prepared, "manifest_sha256", None)
    if type(manifest_bytes) is not bytes or type(manifest_sha256) is not str:
        raise TypeError("prepare_operation must return exact prepared manifest bytes")
    exact_manifest_sha256 = authorize_learning_production_manifest(
        authorization_bytes=authorization_bytes,
        authorized_authorization_sha256=authorized_authorization_sha256,
        production_manifest_bytes=manifest_bytes,
        now_utc=now_utc(),
    )
    if exact_manifest_sha256 != manifest_sha256:
        raise ValueError("prepared manifest SHA drifted before dispatch")
    journal.admit_manifest(
        production_manifest_sha256=exact_manifest_sha256,
        observed_at_utc=now_utc(),
    )
    journal.begin_dispatch(observed_at_utc=now_utc())
    result = dispatch_operation(prepared, exact_manifest_sha256)
    terminal = journal.complete_dispatch(
        result=result,
        observed_at_utc=now_utc(),
    )
    return LearningClosedLoopCycleOutcome(
        terminal_event=terminal,
        dispatch_result=result,
    )


def _validate_transition(
    previous: LearningClosedLoopEvent,
    current: LearningClosedLoopEvent,
) -> None:
    if current.stage not in _ALLOWED_NEXT_STAGES[previous.stage]:
        raise ValueError("closed-loop stage transition is invalid")
    expected_cycle = (
        previous.cycle_ordinal + 1
        if current.stage is LearningClosedLoopStage.PROBES_STARTED
        else previous.cycle_ordinal
    )
    if current.cycle_ordinal != expected_cycle:
        raise ValueError("closed-loop cycle ordinal drifted")
    if current.observed_at_utc < previous.observed_at_utc:
        raise ValueError("closed-loop event time moved backwards")
    if current.planned_run_count != previous.planned_run_count:
        raise ValueError("closed-loop planned run count drifted")
    if (
        previous.cycle_ordinal == current.cycle_ordinal
        and previous.production_manifest_sha256 is not None
        and current.production_manifest_sha256 != previous.production_manifest_sha256
    ):
        raise ValueError("production manifest changed within one cycle")


def _exclusive_write(path: Path, encoded: bytes) -> None:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    descriptor = os.open(path, flags, 0o600)
    try:
        with os.fdopen(descriptor, "wb", closefd=False) as stream:
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
    finally:
        os.close(descriptor)


def _fsync_directory(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
