"""Typed harness observations of installed memory surfaces and durable state."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from agent_memory_lab.models.memory import (
    MemoryIntegrationPoint,
    MemoryStateView,
    validate_optional_sha256,
    validate_stable_identifier,
)


class MemorySurfaceKind(StrEnum):
    ABSENT = "absent"
    REGULAR_FILE = "regular_file"
    DIRECTORY_TREE = "directory_tree"
    SYMBOLIC_LINK = "symbolic_link"
    OTHER = "other"


class MemoryObservationPoint(StrEnum):
    AFTER_SETUP = "after_setup"
    AFTER_FINALIZATION = "after_finalization"
    AFTER_CLEANUP = "after_cleanup"


@dataclass(frozen=True)
class HarnessOwnedMemorySurface:
    """One declared contribution path selected by the harness for observation."""

    contribution_id: str
    integration_point: MemoryIntegrationPoint
    path: Path

    def __post_init__(self) -> None:
        validate_stable_identifier("contribution_id", self.contribution_id)
        if not isinstance(self.integration_point, MemoryIntegrationPoint):
            raise ValueError("integration_point must be a MemoryIntegrationPoint")
        if (
            not isinstance(self.path, Path)
            or not self.path.is_absolute()
            or ".." in self.path.parts
        ):
            raise ValueError("path must be an absolute harness-owned Path without '..'")


@dataclass(frozen=True)
class MemorySurfaceObservation:
    contribution_id: str
    integration_point: MemoryIntegrationPoint
    path: Path
    present: bool
    kind: MemorySurfaceKind
    content_sha256: str | None

    def __post_init__(self) -> None:
        HarnessOwnedMemorySurface(
            contribution_id=self.contribution_id,
            integration_point=self.integration_point,
            path=self.path,
        )
        if not isinstance(self.present, bool):
            raise ValueError("present must be a bool")
        if not isinstance(self.kind, MemorySurfaceKind):
            raise ValueError("kind must be a MemorySurfaceKind")
        validate_optional_sha256("content_sha256", self.content_sha256)
        if self.present != (self.kind is not MemorySurfaceKind.ABSENT):
            raise ValueError("present must agree with the observed surface kind")
        if self.kind is MemorySurfaceKind.ABSENT and self.content_sha256 is not None:
            raise ValueError("an absent surface cannot have a content hash")
        if self.kind not in {MemorySurfaceKind.ABSENT, MemorySurfaceKind.OTHER} and (
            self.content_sha256 is None
        ):
            raise ValueError("a hashable present surface requires a content hash")


@dataclass(frozen=True)
class MemorySurfaceSnapshot:
    surfaces: tuple[MemorySurfaceObservation, ...]
    memory_state_view: MemoryStateView

    def __post_init__(self) -> None:
        if not isinstance(self.surfaces, tuple) or any(
            not isinstance(surface, MemorySurfaceObservation) for surface in self.surfaces
        ):
            raise ValueError("surfaces must be a tuple of MemorySurfaceObservation values")
        if not isinstance(self.memory_state_view, MemoryStateView):
            raise ValueError("memory_state_view must be a MemoryStateView")
        identities = tuple(
            (surface.contribution_id, surface.integration_point, surface.path)
            for surface in self.surfaces
        )
        if len(identities) != len(set(identities)):
            raise ValueError("snapshot contribution paths must be unique")


@dataclass(frozen=True)
class MemorySurfaceDiff:
    before: MemorySurfaceSnapshot
    after: MemorySurfaceSnapshot
    changed_contribution_ids: tuple[str, ...]
    changed_memory_state_scope_ids: tuple[str, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.before, MemorySurfaceSnapshot) or not isinstance(
            self.after, MemorySurfaceSnapshot
        ):
            raise ValueError("before and after must be MemorySurfaceSnapshot values")
        expected_contributions = _changed_contribution_ids(self.before, self.after)
        expected_state_scopes = _changed_memory_state_scope_ids(self.before, self.after)
        if self.changed_contribution_ids != expected_contributions:
            raise ValueError("changed_contribution_ids does not match the snapshots")
        if self.changed_memory_state_scope_ids != expected_state_scopes:
            raise ValueError("changed_memory_state_scope_ids does not match the state views")

    @classmethod
    def between(
        cls,
        before: MemorySurfaceSnapshot,
        after: MemorySurfaceSnapshot,
    ) -> MemorySurfaceDiff:
        return cls(
            before=before,
            after=after,
            changed_contribution_ids=_changed_contribution_ids(before, after),
            changed_memory_state_scope_ids=_changed_memory_state_scope_ids(before, after),
        )


@dataclass(frozen=True)
class MemoryObservationEvidence:
    """One position-local snapshot and its typed link to the preceding snapshot."""

    task_position: int
    observation_point: MemoryObservationPoint
    snapshot: MemorySurfaceSnapshot
    compared_to: MemoryObservationPoint | None
    diff_from_previous: MemorySurfaceDiff | None

    def __post_init__(self) -> None:
        if (
            isinstance(self.task_position, bool)
            or not isinstance(self.task_position, int)
            or self.task_position <= 0
        ):
            raise ValueError("task_position must be positive")
        if not isinstance(self.observation_point, MemoryObservationPoint):
            raise ValueError("observation_point must be a MemoryObservationPoint")
        if not isinstance(self.snapshot, MemorySurfaceSnapshot):
            raise ValueError("snapshot must be a MemorySurfaceSnapshot")
        if self.observation_point is MemoryObservationPoint.AFTER_SETUP:
            if self.compared_to is not None or self.diff_from_previous is not None:
                raise ValueError("after-setup observation is the first position snapshot")
            return
        if self.observation_point is MemoryObservationPoint.AFTER_FINALIZATION:
            allowed_predecessors = {MemoryObservationPoint.AFTER_SETUP}
        else:
            allowed_predecessors = {
                MemoryObservationPoint.AFTER_SETUP,
                MemoryObservationPoint.AFTER_FINALIZATION,
            }
        if self.compared_to not in allowed_predecessors:
            raise ValueError("observation predecessor does not follow lifecycle order")
        if not isinstance(self.diff_from_previous, MemorySurfaceDiff):
            raise ValueError("a later observation requires a MemorySurfaceDiff")
        if self.diff_from_previous.after != self.snapshot:
            raise ValueError("observation snapshot must be the after side of its diff")


def _changed_contribution_ids(
    before: MemorySurfaceSnapshot,
    after: MemorySurfaceSnapshot,
) -> tuple[str, ...]:
    def identity(surface: MemorySurfaceObservation) -> tuple[object, ...]:
        return (surface.contribution_id, surface.integration_point, surface.path)

    before_by_id = {identity(surface): surface for surface in before.surfaces}
    after_by_id = {identity(surface): surface for surface in after.surfaces}
    if set(before_by_id) != set(after_by_id):
        raise ValueError(
            "surface snapshots must observe the same contribution ids and paths"
        )
    return tuple(
        sorted(
            {
                before_surface.contribution_id
                for surface_identity, before_surface in before_by_id.items()
                if before_surface != after_by_id[surface_identity]
            }
        )
    )


def _changed_memory_state_scope_ids(
    before: MemorySurfaceSnapshot,
    after: MemorySurfaceSnapshot,
) -> tuple[str, ...]:
    before_by_id = {
        scope.scope_id: scope.content_sha256 for scope in before.memory_state_view.scopes
    }
    after_by_id = {scope.scope_id: scope.content_sha256 for scope in after.memory_state_view.scopes}
    return tuple(
        sorted(
            scope_id
            for scope_id in before_by_id.keys() | after_by_id.keys()
            if before_by_id.get(scope_id) != after_by_id.get(scope_id)
        )
    )
