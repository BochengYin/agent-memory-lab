"""Strict, crash-recoverable write-ahead journal for memory setup materialization."""

from __future__ import annotations

import json
import os
import stat
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from agent_memory_lab.execution.tool_mediator import (
    authoritative_tool_descriptor_json,
    decode_authoritative_tool_descriptor,
)
from agent_memory_lab.models.memory import (
    AppliedMemorySetupRecord,
    ContributionCleanupDescriptor,
    ContributionSetupRecordEntry,
    MemoryCleanupResourceKind,
    MemoryIntegrationPoint,
    MemorySetupPlan,
    MemorySetupStatus,
    PreparedContributionRecordEntry,
    validate_optional_sha256,
)

_SCHEMA_VERSION = 1
_EVENT_KEYS = frozenset({"schema_version", "sequence_number", "event_type", "payload"})


class MemorySetupJournalError(RuntimeError):
    """The setup WAL could not be durably written or strictly replayed."""


class MemorySetupJournalSealedError(MemorySetupJournalError):
    """A caller attempted to mutate a terminal setup journal."""


@dataclass
class _ReplayedJournal:
    mechanism_id: str
    coding_task_id: str
    declared: tuple[tuple[str, MemoryIntegrationPoint], ...]
    entries: list[ContributionSetupRecordEntry]
    event_sequence: int
    setup_status: MemorySetupStatus | None = None
    phase_evidence_id: str | None = None

    @property
    def sealed(self) -> bool:
        return self.setup_status is not None

    def to_record(self) -> AppliedMemorySetupRecord:
        if self.setup_status is None or self.phase_evidence_id is None:
            raise MemorySetupJournalError("an open setup journal has no terminal record")
        return AppliedMemorySetupRecord(
            mechanism_id=self.mechanism_id,
            coding_task_id=self.coding_task_id,
            entries=tuple(self.entries),
            setup_status=self.setup_status,
            phase_evidence_id=self.phase_evidence_id,
        )


class AppliedMemorySetupJournal:
    """Persist cleanup evidence before each contribution can mutate an external surface."""

    def __init__(self, path: Path, plan: MemorySetupPlan) -> None:
        if not isinstance(path, Path):
            raise MemorySetupJournalError("setup journal path must be a Path")
        if not isinstance(plan, MemorySetupPlan):
            raise MemorySetupJournalError("setup journal plan must be a MemorySetupPlan")
        self.path = path
        try:
            _create_directory_durably(self.path.parent)
        except OSError as error:
            raise MemorySetupJournalError(
                f"could not create the setup journal parent durably: {error}"
            ) from error
        if os.path.lexists(self.path):
            raise MemorySetupJournalError("refusing to overwrite an existing setup journal")
        self.plan = plan
        self._declared = {
            contribution.contribution_id: contribution.integration_point
            for contribution in plan.contributions
        }
        self._declared_order = tuple(self._declared)
        self._entries: list[ContributionSetupRecordEntry] = []
        self._entry_indexes: dict[str, int] = {}
        self._event_sequence = 0
        self._sealed = False
        self._append(
            "SetupJournalOpened",
            {
                "mechanism_id": plan.mechanism_id,
                "coding_task_id": plan.coding_task_id,
                "declared_contributions": [
                    {
                        "contribution_id": contribution_id,
                        "integration_point": self._declared[contribution_id].value,
                    }
                    for contribution_id in self._declared_order
                ],
            },
            create=True,
        )

    @classmethod
    def recover_setup_record(
        cls,
        path: Path,
        *,
        interrupted_phase_evidence_id: str | None = None,
        interrupted_status: MemorySetupStatus = MemorySetupStatus.PARTIAL_FAILED,
    ) -> AppliedMemorySetupRecord:
        """Replay a closed WAL, or durably seal an interrupted open WAL as partial.

        Repeating recovery is read-only after the first successful seal and therefore cannot add
        cleanup descriptors or widen rollback beyond the prepares already present in the WAL.
        """

        if not isinstance(path, Path):
            raise MemorySetupJournalError("setup journal path must be a Path")
        replayed = _replay(path)
        if replayed.sealed:
            return replayed.to_record()
        phase_evidence_id = _validate_phase_evidence_id(interrupted_phase_evidence_id)
        if interrupted_status not in (
            MemorySetupStatus.PARTIAL_FAILED,
            MemorySetupStatus.PARTIAL_TIMEOUT,
        ):
            raise MemorySetupJournalError("an interrupted journal must recover as a partial setup")
        payload = {
            "setup_status": interrupted_status.value,
            "phase_evidence_id": phase_evidence_id,
        }
        _append_recovery_event(
            path,
            sequence_number=replayed.event_sequence + 1,
            event_type="SetupJournalSealed",
            payload=payload,
        )
        replayed.event_sequence += 1
        replayed.setup_status = interrupted_status
        replayed.phase_evidence_id = phase_evidence_id
        return replayed.to_record()

    def prepare(self, prepared: PreparedContributionRecordEntry) -> None:
        self._ensure_open()
        if not isinstance(prepared, PreparedContributionRecordEntry):
            raise MemorySetupJournalError(
                "prepared entry must be a PreparedContributionRecordEntry"
            )
        expected_point = self._declared.get(prepared.contribution_id)
        if expected_point is None:
            raise MemorySetupJournalError(
                f"contribution is not declared by the setup plan: {prepared.contribution_id}"
            )
        if expected_point is not prepared.integration_point:
            raise MemorySetupJournalError("prepared integration point differs from setup plan")
        if prepared.contribution_id in self._entry_indexes:
            raise MemorySetupJournalError("contribution was already prepared")
        if len(self._entries) >= len(self._declared_order) or (
            prepared.contribution_id != self._declared_order[len(self._entries)]
        ):
            raise MemorySetupJournalError("contributions must be prepared in setup-plan order")
        if self._entries and self._entries[-1].applied_sequence_number is None:
            raise MemorySetupJournalError(
                "the previous contribution must be applied before preparing the next"
            )
        payload: dict[str, object] = {
            "contribution_id": prepared.contribution_id,
            "integration_point": prepared.integration_point.value,
            "owner": prepared.owner,
            "cleanup_descriptor": {
                "resource_kind": prepared.cleanup_descriptor.resource_kind.value,
                "resource_id": prepared.cleanup_descriptor.resource_id,
                "prior_content_sha256": prepared.cleanup_descriptor.prior_content_sha256,
            },
        }
        if prepared.authoritative_tool_descriptor is not None:
            payload["authoritative_tool_descriptor"] = authoritative_tool_descriptor_json(
                prepared.authoritative_tool_descriptor
            )
        sequence_number = self._append("ContributionPrepared", payload)
        self._entry_indexes[prepared.contribution_id] = len(self._entries)
        self._entries.append(
            ContributionSetupRecordEntry(
                contribution_id=prepared.contribution_id,
                integration_point=prepared.integration_point,
                owner=prepared.owner,
                cleanup_descriptor=prepared.cleanup_descriptor,
                prepared_sequence_number=sequence_number,
                applied_sequence_number=None,
                applied_content_sha256=None,
                authoritative_tool_descriptor=prepared.authoritative_tool_descriptor,
            )
        )

    def mark_applied(self, contribution_id: str, *, applied_content_sha256: str | None) -> None:
        self._ensure_open()
        try:
            validate_optional_sha256("applied_content_sha256", applied_content_sha256)
        except (TypeError, ValueError) as error:
            raise MemorySetupJournalError(str(error)) from error
        try:
            entry_index = self._entry_indexes[contribution_id]
        except KeyError as error:
            raise MemorySetupJournalError("contribution must be prepared before apply") from error
        entry = self._entries[entry_index]
        if entry_index != len(self._entries) - 1:
            raise MemorySetupJournalError("only the most recently prepared contribution can apply")
        if entry.applied_sequence_number is not None:
            raise MemorySetupJournalError("contribution was already applied")
        sequence_number = self._append(
            "ContributionApplied",
            {
                "contribution_id": contribution_id,
                "applied_content_sha256": applied_content_sha256,
            },
        )
        self._entries[entry_index] = replace(
            entry,
            applied_sequence_number=sequence_number,
            applied_content_sha256=applied_content_sha256,
        )

    def seal(
        self,
        status: MemorySetupStatus,
        *,
        phase_evidence_id: str,
    ) -> AppliedMemorySetupRecord:
        self._ensure_open()
        if not isinstance(status, MemorySetupStatus):
            raise MemorySetupJournalError("setup status must be a MemorySetupStatus")
        _validate_phase_evidence_id(phase_evidence_id)
        if status is MemorySetupStatus.COMPLETE and (
            set(self._entry_indexes) != set(self._declared)
            or any(entry.applied_sequence_number is None for entry in self._entries)
        ):
            raise MemorySetupJournalError(
                "complete setup requires every declared contribution to be applied"
            )
        self._append(
            "SetupJournalSealed",
            {
                "setup_status": status.value,
                "phase_evidence_id": phase_evidence_id,
            },
        )
        self._sealed = True
        return self._record(status, phase_evidence_id=phase_evidence_id)

    def partial_record(
        self,
        status: MemorySetupStatus,
        *,
        phase_evidence_id: str,
    ) -> AppliedMemorySetupRecord:
        """Project the durably prepared prefix for emergency rollback.

        This does not append or claim that the journal was sealed. It exists so a journal/fsync
        failure can still carry the exact cleanup descriptors that were durable before mutation.
        """

        if status not in (
            MemorySetupStatus.PARTIAL_FAILED,
            MemorySetupStatus.PARTIAL_TIMEOUT,
        ):
            raise MemorySetupJournalError("an emergency rollback record must be partial")
        return self._record(status, phase_evidence_id=phase_evidence_id)

    def _record(
        self,
        status: MemorySetupStatus,
        *,
        phase_evidence_id: str,
    ) -> AppliedMemorySetupRecord:
        _validate_phase_evidence_id(phase_evidence_id)
        return AppliedMemorySetupRecord(
            mechanism_id=self.plan.mechanism_id,
            coding_task_id=self.plan.coding_task_id,
            entries=tuple(self._entries),
            setup_status=status,
            phase_evidence_id=phase_evidence_id,
        )

    def _append(
        self,
        event_type: str,
        payload: dict[str, object],
        *,
        create: bool = False,
    ) -> int:
        sequence_number = self._event_sequence + 1
        event = {
            "schema_version": _SCHEMA_VERSION,
            "sequence_number": sequence_number,
            "event_type": event_type,
            "payload": payload,
        }
        try:
            _write_event(self.path, event, create=create)
            if create:
                _fsync_directory(self.path.parent)
        except (OSError, TypeError, ValueError) as error:
            raise MemorySetupJournalError(
                f"could not durably append {event_type}: {error}"
            ) from error
        self._event_sequence = sequence_number
        return sequence_number

    def _ensure_open(self) -> None:
        if self._sealed:
            raise MemorySetupJournalSealedError("memory setup journal is sealed")


def _replay(path: Path) -> _ReplayedJournal:
    try:
        raw_bytes = path.read_bytes()
        raw_text = raw_bytes.decode("utf-8")
    except (OSError, UnicodeError) as error:
        raise MemorySetupJournalError(f"could not read setup journal: {error}") from error
    if not raw_bytes:
        raise MemorySetupJournalError("setup journal must contain at least one event")
    if not raw_bytes.endswith(b"\n"):
        raise MemorySetupJournalError("setup journal ends with an incomplete JSONL event")
    raw_lines = raw_text.splitlines()

    replayed: _ReplayedJournal | None = None
    for expected_sequence, raw_line in enumerate(raw_lines, start=1):
        if not raw_line:
            raise MemorySetupJournalError("setup journal cannot contain blank events")
        try:
            event = json.loads(raw_line, object_pairs_hook=_strict_json_object)
        except (json.JSONDecodeError, UnicodeError) as error:
            raise MemorySetupJournalError(
                f"setup journal event {expected_sequence} is not valid JSON"
            ) from error
        _require_exact_object(event, _EVENT_KEYS, f"event {expected_sequence}")
        schema_version = event["schema_version"]
        if (
            not isinstance(schema_version, int)
            or isinstance(schema_version, bool)
            or schema_version != _SCHEMA_VERSION
        ):
            raise MemorySetupJournalError("unsupported setup journal schema_version")
        sequence_number = event["sequence_number"]
        if (
            not isinstance(sequence_number, int)
            or isinstance(sequence_number, bool)
            or sequence_number != expected_sequence
        ):
            raise MemorySetupJournalError("setup journal sequence numbers must be contiguous")
        event_type = event["event_type"]
        if not isinstance(event_type, str) or not event_type:
            raise MemorySetupJournalError("setup journal event_type must be a non-empty string")
        payload = event["payload"]
        if not isinstance(payload, dict):
            raise MemorySetupJournalError("setup journal payload must be an object")

        if expected_sequence == 1:
            if event_type != "SetupJournalOpened":
                raise MemorySetupJournalError("the first setup journal event must open the journal")
            replayed = _replay_opened(payload)
            replayed.event_sequence = expected_sequence
            continue
        if replayed is None:
            raise AssertionError("the first event must initialize replay state")
        if replayed.sealed:
            raise MemorySetupJournalError("a sealed setup journal cannot contain later events")
        if event_type == "ContributionPrepared":
            _replay_prepared(replayed, payload, expected_sequence)
        elif event_type == "ContributionApplied":
            _replay_applied(replayed, payload, expected_sequence)
        elif event_type == "SetupJournalSealed":
            _replay_sealed(replayed, payload)
        else:
            raise MemorySetupJournalError(f"unknown setup journal event_type: {event_type}")
        replayed.event_sequence = expected_sequence

    if replayed is None:
        raise AssertionError("non-empty replay must produce state")
    return replayed


def _replay_opened(payload: dict[str, Any]) -> _ReplayedJournal:
    _require_exact_object(
        payload,
        frozenset({"mechanism_id", "coding_task_id", "declared_contributions"}),
        "SetupJournalOpened payload",
    )
    mechanism_id = _require_non_empty_string(payload["mechanism_id"], "mechanism_id")
    coding_task_id = _require_non_empty_string(payload["coding_task_id"], "coding_task_id")
    raw_declarations = payload["declared_contributions"]
    if not isinstance(raw_declarations, list):
        raise MemorySetupJournalError("declared_contributions must be a list")
    declared: list[tuple[str, MemoryIntegrationPoint]] = []
    for index, raw_declaration in enumerate(raw_declarations):
        _require_exact_object(
            raw_declaration,
            frozenset({"contribution_id", "integration_point"}),
            f"declared contribution {index}",
        )
        contribution_id = _require_non_empty_string(
            raw_declaration["contribution_id"],
            "contribution_id",
        )
        integration_point = _parse_enum(
            MemoryIntegrationPoint,
            raw_declaration["integration_point"],
            "integration_point",
        )
        declared.append((contribution_id, integration_point))
    ids = [contribution_id for contribution_id, _ in declared]
    if len(ids) != len(set(ids)):
        raise MemorySetupJournalError("declared contribution ids must be unique")
    return _ReplayedJournal(
        mechanism_id=mechanism_id,
        coding_task_id=coding_task_id,
        declared=tuple(declared),
        entries=[],
        event_sequence=0,
    )


def _replay_prepared(
    replayed: _ReplayedJournal,
    payload: dict[str, Any],
    sequence_number: int,
) -> None:
    base_keys = frozenset({"contribution_id", "integration_point", "owner", "cleanup_descriptor"})
    if set(payload) not in (base_keys, base_keys | {"authoritative_tool_descriptor"}):
        raise MemorySetupJournalError(
            "ContributionPrepared payload must contain exactly the required fields"
        )
    if replayed.entries and replayed.entries[-1].applied_sequence_number is None:
        raise MemorySetupJournalError(
            "the previous contribution must be applied before preparing the next"
        )
    if len(replayed.entries) >= len(replayed.declared):
        raise MemorySetupJournalError("journal prepared more contributions than the plan declared")
    contribution_id = _require_non_empty_string(payload["contribution_id"], "contribution_id")
    integration_point = _parse_enum(
        MemoryIntegrationPoint,
        payload["integration_point"],
        "integration_point",
    )
    expected_id, expected_point = replayed.declared[len(replayed.entries)]
    if contribution_id != expected_id or integration_point is not expected_point:
        raise MemorySetupJournalError("prepared contribution differs from setup-plan order")
    owner = _require_non_empty_string(payload["owner"], "owner")
    raw_cleanup = payload["cleanup_descriptor"]
    _require_exact_object(
        raw_cleanup,
        frozenset({"resource_kind", "resource_id", "prior_content_sha256"}),
        "cleanup_descriptor",
    )
    resource_kind = _parse_enum(
        MemoryCleanupResourceKind,
        raw_cleanup["resource_kind"],
        "resource_kind",
    )
    resource_id = _require_non_empty_string(raw_cleanup["resource_id"], "resource_id")
    prior_content_sha256 = raw_cleanup["prior_content_sha256"]
    if prior_content_sha256 is not None and not isinstance(prior_content_sha256, str):
        raise MemorySetupJournalError("prior_content_sha256 must be a string or null")
    try:
        raw_authoritative_descriptor = payload.get("authoritative_tool_descriptor")
        if "authoritative_tool_descriptor" in payload and raw_authoritative_descriptor is None:
            raise ValueError("authoritative_tool_descriptor must not be null")
        authoritative_tool_descriptor = (
            decode_authoritative_tool_descriptor(raw_authoritative_descriptor)
            if raw_authoritative_descriptor is not None
            else None
        )
        validate_optional_sha256("prior_content_sha256", prior_content_sha256)
        cleanup = ContributionCleanupDescriptor(
            contribution_id=contribution_id,
            integration_point=integration_point,
            resource_kind=resource_kind,
            resource_id=resource_id,
            owner=owner,
            prior_content_sha256=prior_content_sha256,
        )
    except (TypeError, ValueError) as error:
        raise MemorySetupJournalError(str(error)) from error
    replayed.entries.append(
        ContributionSetupRecordEntry(
            contribution_id=contribution_id,
            integration_point=integration_point,
            owner=owner,
            cleanup_descriptor=cleanup,
            prepared_sequence_number=sequence_number,
            applied_sequence_number=None,
            applied_content_sha256=None,
            authoritative_tool_descriptor=authoritative_tool_descriptor,
        )
    )


def _replay_applied(
    replayed: _ReplayedJournal,
    payload: dict[str, Any],
    sequence_number: int,
) -> None:
    _require_exact_object(
        payload,
        frozenset({"contribution_id", "applied_content_sha256"}),
        "ContributionApplied payload",
    )
    if not replayed.entries:
        raise MemorySetupJournalError("a contribution cannot apply before it is prepared")
    contribution_id = _require_non_empty_string(payload["contribution_id"], "contribution_id")
    entry = replayed.entries[-1]
    if contribution_id != entry.contribution_id:
        raise MemorySetupJournalError("only the most recently prepared contribution can apply")
    if entry.applied_sequence_number is not None:
        raise MemorySetupJournalError("a contribution cannot be applied twice")
    applied_content_sha256 = payload["applied_content_sha256"]
    if applied_content_sha256 is not None and not isinstance(applied_content_sha256, str):
        raise MemorySetupJournalError("applied_content_sha256 must be a string or null")
    try:
        validate_optional_sha256("applied_content_sha256", applied_content_sha256)
    except (TypeError, ValueError) as error:
        raise MemorySetupJournalError(str(error)) from error
    replayed.entries[-1] = replace(
        entry,
        applied_sequence_number=sequence_number,
        applied_content_sha256=applied_content_sha256,
    )


def _replay_sealed(replayed: _ReplayedJournal, payload: dict[str, Any]) -> None:
    _require_exact_object(
        payload,
        frozenset({"setup_status", "phase_evidence_id"}),
        "SetupJournalSealed payload",
    )
    status = _parse_enum(MemorySetupStatus, payload["setup_status"], "setup_status")
    phase_evidence_id = _require_non_empty_string(
        payload["phase_evidence_id"],
        "phase_evidence_id",
    )
    if status is MemorySetupStatus.COMPLETE and (
        len(replayed.entries) != len(replayed.declared)
        or any(entry.applied_sequence_number is None for entry in replayed.entries)
    ):
        raise MemorySetupJournalError(
            "complete setup requires every declared contribution to be applied"
        )
    replayed.setup_status = status
    replayed.phase_evidence_id = phase_evidence_id


def _append_recovery_event(
    path: Path,
    *,
    sequence_number: int,
    event_type: str,
    payload: dict[str, object],
) -> None:
    event = {
        "schema_version": _SCHEMA_VERSION,
        "sequence_number": sequence_number,
        "event_type": event_type,
        "payload": payload,
    }
    try:
        _write_event(path, event, create=False)
        _fsync_directory(path.parent)
    except (OSError, TypeError, ValueError) as error:
        raise MemorySetupJournalError(
            f"could not durably seal recovered setup journal: {error}"
        ) from error


def _write_event(path: Path, event: dict[str, object], *, create: bool) -> None:
    serialized = json.dumps(event, sort_keys=True, separators=(",", ":")) + "\n"
    with path.open("x" if create else "a", encoding="utf-8") as stream:
        stream.write(serialized)
        stream.flush()
        os.fsync(stream.fileno())


def _create_directory_durably(path: Path) -> None:
    missing: list[Path] = []
    cursor = path
    while not os.path.lexists(cursor):
        missing.append(cursor)
        parent = cursor.parent
        if parent == cursor:
            break
        cursor = parent
    if os.path.lexists(cursor):
        mode = cursor.lstat().st_mode
        if stat.S_ISLNK(mode) or not stat.S_ISDIR(mode):
            raise NotADirectoryError(f"setup journal parent is not a real directory: {cursor}")
    for directory in reversed(missing):
        directory.mkdir()
        _fsync_directory(directory.parent)


def _fsync_directory(path: Path) -> None:
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
    file_descriptor = os.open(path, flags)
    try:
        os.fsync(file_descriptor)
    finally:
        os.close(file_descriptor)


def _require_exact_object(value: object, keys: frozenset[str], label: str) -> None:
    if not isinstance(value, dict) or set(value) != keys:
        raise MemorySetupJournalError(f"{label} must contain exactly {sorted(keys)}")


def _strict_json_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise MemorySetupJournalError(f"setup journal JSON contains duplicate field: {key}")
        result[key] = value
    return result


def _require_non_empty_string(value: object, label: str) -> str:
    if not isinstance(value, str) or not value:
        raise MemorySetupJournalError(f"{label} must be a non-empty string")
    return value


def _parse_enum(enum_type: type[Any], value: object, label: str) -> Any:
    if not isinstance(value, str):
        raise MemorySetupJournalError(f"{label} must be a string")
    try:
        return enum_type(value)
    except ValueError as error:
        raise MemorySetupJournalError(f"{label} has an unknown value: {value}") from error


def _validate_phase_evidence_id(phase_evidence_id: object) -> str:
    if not isinstance(phase_evidence_id, str) or not phase_evidence_id:
        raise MemorySetupJournalError(
            "phase_evidence_id must be a non-empty string before journal seal"
        )
    return phase_evidence_id
