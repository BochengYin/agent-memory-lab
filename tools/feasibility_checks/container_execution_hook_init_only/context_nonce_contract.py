"""Private context-nonce contract for the provider-native H2 live probe."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

PRIVATE_CONTEXT_NONCE_PATH = "/run/agent-memory-lab/hook-dispatch/context-nonce"
PRIVATE_STOP_MARKER_PATH = "/run/agent-memory-lab/hook-dispatch/stop-probe-fired"
CONTEXT_EFFECT_EVENTS = (
    "SessionStart",
    "UserPromptSubmit",
    "PostToolUse",
    "Stop",
)
_EVENT_TAGS = {
    "SessionStart": "session-start",
    "UserPromptSubmit": "user-prompt-submit",
    "PostToolUse": "post-tool-use",
    "Stop": "stop",
}
_CONTEXT_NONCE_PATTERN = re.compile(r"AML-HOOK-CONTEXT-[0-9a-f]{32}")


def validate_context_nonce(context_nonce: str) -> str:
    """Return one exact base nonce or reject an ambiguous value."""

    if type(context_nonce) is not str or _CONTEXT_NONCE_PATTERN.fullmatch(context_nonce) is None:
        raise ValueError("context nonce is invalid")
    return context_nonce


def derive_context_marker(context_nonce: str, event: str) -> str:
    """Derive the event-tagged marker emitted by the canonical probe executable."""

    validate_context_nonce(context_nonce)
    if type(event) is not str or event not in _EVENT_TAGS:
        raise ValueError("context marker event is invalid")
    return f"{context_nonce}:{_EVENT_TAGS[event]}"


def context_markers_by_event(context_nonce: str) -> tuple[tuple[str, str], ...]:
    """Return the exact four values expected only inside the raw-output owner."""

    return tuple(
        (event, derive_context_marker(context_nonce, event)) for event in CONTEXT_EFFECT_EVENTS
    )


def context_marker_sha256_by_event(context_nonce: str) -> tuple[tuple[str, str], ...]:
    """Return canonical per-event marker digests without retaining marker values."""

    return tuple(
        (
            event,
            hashlib.sha256(derive_context_marker(context_nonce, event).encode("utf-8")).hexdigest(),
        )
        for event in CONTEXT_EFFECT_EVENTS
    )


@dataclass(frozen=True)
class PrivateContextNoncePlan:
    """Sanitized description of one root-private nonce materialization."""

    context_nonce: str
    private_path: str = PRIVATE_CONTEXT_NONCE_PATH

    def __post_init__(self) -> None:
        validate_context_nonce(self.context_nonce)
        if self.private_path != PRIVATE_CONTEXT_NONCE_PATH:
            raise ValueError("private context nonce path must remain exact")

    @property
    def context_nonce_sha256(self) -> str:
        return hashlib.sha256(self.context_nonce.encode("utf-8")).hexdigest()

    @property
    def marker_sha256_by_event(self) -> tuple[tuple[str, str], ...]:
        return context_marker_sha256_by_event(self.context_nonce)

    @property
    def markers_by_event(self) -> tuple[tuple[str, str], ...]:
        return context_markers_by_event(self.context_nonce)

    @property
    def serialized_file_content(self) -> bytes:
        return self.context_nonce.encode("ascii") + b"\n"


@dataclass(frozen=True)
class PrivateHookProbeStateStageEvidence:
    """Typed proof returned after nonce creation and Stop-state reset."""

    context_nonce_sha256: str
    private_path: str
    file_mode: str
    owner_uid: int
    owner_gid: int
    created_with_o_excl: bool
    opened_with_o_nofollow: bool
    link_count_one: bool
    file_fsynced: bool
    parent_fsynced: bool
    agent_nonce_file_not_visible: bool
    socket_volume_nonce_file_absent: bool
    stop_marker_path: str
    stop_marker_absent_before_strategy: bool
    stop_marker_reset_parent_fsynced: bool

    def __post_init__(self) -> None:
        _validate_sha256(self.context_nonce_sha256)
        if (
            self.private_path != PRIVATE_CONTEXT_NONCE_PATH
            or self.stop_marker_path != PRIVATE_STOP_MARKER_PATH
            or self.file_mode != "0600"
            or type(self.owner_uid) is not int
            or self.owner_uid != 0
            or type(self.owner_gid) is not int
            or self.owner_gid != 0
            or any(
                value is not True
                for value in (
                    self.created_with_o_excl,
                    self.opened_with_o_nofollow,
                    self.link_count_one,
                    self.file_fsynced,
                    self.parent_fsynced,
                    self.agent_nonce_file_not_visible,
                    self.socket_volume_nonce_file_absent,
                    self.stop_marker_absent_before_strategy,
                    self.stop_marker_reset_parent_fsynced,
                )
            )
        ):
            raise ValueError("private hook probe state stage evidence is invalid")

    def proves(self, plan: PrivateContextNoncePlan) -> bool:
        return (
            type(plan) is PrivateContextNoncePlan
            and self.context_nonce_sha256 == plan.context_nonce_sha256
            and self.private_path == plan.private_path
        )


@dataclass(frozen=True)
class PrivateHookProbeStateDestroyEvidence:
    """Typed proof after nonce and Stop-marker unlink, fsync, and absence."""

    context_nonce_sha256: str
    private_path: str
    unlinked: bool
    parent_fsynced: bool
    lstat_absence_proven: bool
    stop_marker_path: str
    stop_marker_was_present: bool
    stop_marker_unlinked: bool
    stop_marker_parent_fsynced: bool
    stop_marker_lstat_absence_proven: bool

    def __post_init__(self) -> None:
        _validate_sha256(self.context_nonce_sha256)
        if (
            self.private_path != PRIVATE_CONTEXT_NONCE_PATH
            or self.stop_marker_path != PRIVATE_STOP_MARKER_PATH
            or self.unlinked is not True
            or self.parent_fsynced is not True
            or self.lstat_absence_proven is not True
            or type(self.stop_marker_was_present) is not bool
            or type(self.stop_marker_unlinked) is not bool
            or self.stop_marker_unlinked is not self.stop_marker_was_present
            or self.stop_marker_parent_fsynced is not True
            or self.stop_marker_lstat_absence_proven is not True
        ):
            raise ValueError("private hook probe state destruction evidence is invalid")

    def proves(self, plan: PrivateContextNoncePlan) -> bool:
        return (
            type(plan) is PrivateContextNoncePlan
            and self.context_nonce_sha256 == plan.context_nonce_sha256
            and self.private_path == plan.private_path
        )


def _validate_sha256(value: str) -> None:
    if (
        type(value) is not str
        or len(value) != 64
        or any(character not in "0123456789abcdef" for character in value)
    ):
        raise ValueError("SHA-256 digest is invalid")
