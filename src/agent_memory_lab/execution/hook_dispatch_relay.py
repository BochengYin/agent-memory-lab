"""Harness-owned provider-native hook relay with a durable append-only dispatch ledger."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import stat
import threading
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from agent_memory_lab.execution.bounded_subprocess import (
    BoundedSubprocessEvidenceUnproven,
    BoundedSubprocessOutputLimitExceeded,
    BoundedSubprocessTimeoutExpired,
    run_bounded_subprocess,
)
from agent_memory_lab.models.hook_dispatch import (
    HookDispatchRequest,
    HookDispatchResult,
    HookEventIdentitySource,
    HookHandlerDescriptor,
)
from agent_memory_lab.models.memory import validate_stable_identifier

_SCHEMA_VERSION = 2
_EVENT_KEYS = frozenset({"schema_version", "event_sequence", "event_type", "payload"})

HARNESS_HOOK_RELAY_IMPLEMENTATION_ID = "agent-memory-lab-hook-dispatch-relay"
HARNESS_HOOK_RELAY_IMPLEMENTATION_VERSION = "1"
HOOK_DISPATCH_SANITIZED_EVIDENCE_SCHEMA_VERSION = (
    "agent-memory-lab.hook-dispatch-sanitized-evidence/v1"
)
HARNESS_HOOK_RELAY_PROFILE_CONTENT_SHA256 = hashlib.sha256(
    json.dumps(
        {
            "candidate_access": "relay-ledger-and-handler-descriptors-unmounted",
            "deduplication": "same-hook-dispatch-id-transport-retry-only",
            "handler_process": "fixed-argv-bounded-stdin-stdout-process-group",
            "handler_environment": {
                "HOME": "/nonexistent",
                "LANG": "C.UTF-8",
                "LC_ALL": "C.UTF-8",
                "PATH": "/usr/bin:/bin",
                "TMPDIR": "/tmp",
            },
            "implementation_id": HARNESS_HOOK_RELAY_IMPLEMENTATION_ID,
            "implementation_version": HARNESS_HOOK_RELAY_IMPLEMENTATION_VERSION,
            "ledger": "append-only-fsync-before-handler",
            "model_access": "none",
            "network_mode": "none",
            "payload_wire": "strict-json-object",
            "provider_exactly_once_claimed": False,
            "schema_version": 1,
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
).hexdigest()


class HookDispatchRelayError(RuntimeError):
    """The relay could not preserve its strict dispatch contract."""


class HookDispatchTransportRetryError(HookDispatchRelayError):
    """A supplied transport dispatch id is unknown or does not match its claim."""


@dataclass
class _DispatchState:
    request_identity: tuple[str, ...]
    provider_payload_sha256: str
    provider_payload_key_set: tuple[str, ...]
    dispatch_sequence: int
    stdout: bytes | None = None
    stderr: bytes | None = None
    handler_exit_code: int | None = None
    failure_reason: str | None = None


class _AppendOnlyHookDispatchLedger:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._states: dict[str, _DispatchState] = {}
        self._event_sequence = 0
        if self.path.exists():
            _require_private_regular_ledger(self.path)
            self._replay()

    @property
    def next_dispatch_sequence(self) -> int:
        return len(self._states) + 1

    def state(self, hook_dispatch_id: str) -> _DispatchState | None:
        return self._states.get(hook_dispatch_id)

    def claim(
        self,
        *,
        hook_dispatch_id: str,
        request: HookDispatchRequest,
        provider_payload_sha256: str,
        provider_payload_key_set: tuple[str, ...],
    ) -> _DispatchState:
        state = _DispatchState(
            request_identity=_request_identity(request),
            provider_payload_sha256=provider_payload_sha256,
            provider_payload_key_set=provider_payload_key_set,
            dispatch_sequence=self.next_dispatch_sequence,
        )
        self._append(
            "HookDispatchClaimed",
            {
                "coding_task_id": request.coding_task_id,
                "contribution_id": request.contribution_id,
                "dispatch_sequence": state.dispatch_sequence,
                "hook_dispatch_id": hook_dispatch_id,
                "hook_id": request.hook_id,
                "native_event": request.native_event,
                "provider_id": request.provider_id,
                "provider_native_event_id": request.provider_native_event_id,
                "provider_payload_key_set": list(provider_payload_key_set),
                "provider_payload_sha256": provider_payload_sha256,
                "provider_session_id": request.provider_session_id,
            },
        )
        self._states[hook_dispatch_id] = state
        return state

    def complete(
        self,
        hook_dispatch_id: str,
        *,
        stdout: bytes,
        stderr: bytes,
        handler_exit_code: int,
    ) -> None:
        state = self._states[hook_dispatch_id]
        self._append(
            "HookDispatchCompleted",
            {
                "dispatch_sequence": state.dispatch_sequence,
                "handler_exit_code": handler_exit_code,
                "hook_dispatch_id": hook_dispatch_id,
                "stderr_base64": base64.b64encode(stderr).decode("ascii"),
                "stderr_sha256": hashlib.sha256(stderr).hexdigest(),
                "stdout_base64": base64.b64encode(stdout).decode("ascii"),
                "stdout_sha256": hashlib.sha256(stdout).hexdigest(),
            },
        )
        state.stdout = stdout
        state.stderr = stderr
        state.handler_exit_code = handler_exit_code

    def fail(self, hook_dispatch_id: str, reason: str) -> None:
        state = self._states[hook_dispatch_id]
        self._append(
            "HookDispatchFailed",
            {
                "dispatch_sequence": state.dispatch_sequence,
                "hook_dispatch_id": hook_dispatch_id,
                "reason": reason,
            },
        )
        state.failure_reason = reason

    def _append(self, event_type: str, payload: dict[str, object]) -> None:
        event = {
            "schema_version": _SCHEMA_VERSION,
            "event_sequence": self._event_sequence + 1,
            "event_type": event_type,
            "payload": payload,
        }
        serialized = json.dumps(event, sort_keys=True, separators=(",", ":")) + "\n"
        create = not self.path.exists()
        flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
        file_descriptor = os.open(self.path, flags, 0o600)
        try:
            metadata = os.fstat(file_descriptor)
            if not stat.S_ISREG(metadata.st_mode) or stat.S_IMODE(metadata.st_mode) != 0o600:
                raise HookDispatchRelayError("hook dispatch ledger must be a private regular file")
            _write_all(file_descriptor, serialized.encode("utf-8"))
            os.fsync(file_descriptor)
        finally:
            os.close(file_descriptor)
        if create:
            _fsync_directory(self.path.parent)
        self._event_sequence += 1

    def _replay(self) -> None:
        try:
            raw = self.path.read_bytes()
        except OSError as error:
            raise HookDispatchRelayError("could not read hook dispatch ledger") from error
        if not raw or not raw.endswith(b"\n"):
            raise HookDispatchRelayError("hook dispatch ledger is empty or torn")
        for expected_event_sequence, line in enumerate(raw.splitlines(), start=1):
            try:
                event = json.loads(line, object_pairs_hook=_strict_object)
            except (UnicodeError, json.JSONDecodeError) as error:
                raise HookDispatchRelayError(
                    "hook dispatch ledger contains invalid JSON"
                ) from error
            if not isinstance(event, dict) or set(event) != _EVENT_KEYS:
                raise HookDispatchRelayError("hook dispatch ledger event has an invalid schema")
            if (
                type(event["schema_version"]) is not int
                or event["schema_version"] != _SCHEMA_VERSION
                or type(event["event_sequence"]) is not int
                or event["event_sequence"] != expected_event_sequence
            ):
                raise HookDispatchRelayError("hook dispatch ledger sequence is invalid")
            event_type = event["event_type"]
            payload = event["payload"]
            if not isinstance(payload, dict):
                raise HookDispatchRelayError("hook dispatch ledger payload must be an object")
            if event_type == "HookDispatchClaimed":
                self._replay_claim(payload)
            elif event_type == "HookDispatchCompleted":
                self._replay_completion(payload)
            elif event_type == "HookDispatchFailed":
                self._replay_failure(payload)
            else:
                raise HookDispatchRelayError("hook dispatch ledger event type is invalid")
            self._event_sequence = expected_event_sequence

    def _replay_claim(self, payload: dict[str, Any]) -> None:
        required = {
            "coding_task_id",
            "contribution_id",
            "dispatch_sequence",
            "hook_dispatch_id",
            "hook_id",
            "native_event",
            "provider_id",
            "provider_native_event_id",
            "provider_payload_key_set",
            "provider_payload_sha256",
            "provider_session_id",
        }
        if set(payload) != required:
            raise HookDispatchRelayError("hook dispatch claim has an invalid schema")
        hook_dispatch_id = _required_string(payload["hook_dispatch_id"], "hook_dispatch_id")
        if hook_dispatch_id in self._states:
            raise HookDispatchRelayError("hook dispatch id was reused")
        dispatch_sequence = payload["dispatch_sequence"]
        if type(dispatch_sequence) is not int or dispatch_sequence != len(self._states) + 1:
            raise HookDispatchRelayError("hook dispatch sequence is not contiguous")
        native_event_id = payload["provider_native_event_id"]
        if native_event_id is not None and type(native_event_id) is not str:
            raise HookDispatchRelayError("provider native event id is invalid")
        identity = tuple(
            _required_string(payload[name], name)
            for name in (
                "provider_id",
                "contribution_id",
                "hook_id",
                "coding_task_id",
                "provider_session_id",
                "native_event",
            )
        ) + ((native_event_id or ""),)
        payload_sha256 = _required_string(
            payload["provider_payload_sha256"], "provider_payload_sha256"
        )
        _require_sha256(payload_sha256, "provider_payload_sha256")
        provider_payload_key_set = payload["provider_payload_key_set"]
        if (
            type(provider_payload_key_set) is not list
            or any(type(key) is not str or not key for key in provider_payload_key_set)
            or provider_payload_key_set != sorted(set(provider_payload_key_set))
        ):
            raise HookDispatchRelayError("provider payload key set is invalid")
        self._states[hook_dispatch_id] = _DispatchState(
            request_identity=identity,
            provider_payload_sha256=payload_sha256,
            provider_payload_key_set=tuple(provider_payload_key_set),
            dispatch_sequence=dispatch_sequence,
        )

    def _replay_completion(self, payload: dict[str, Any]) -> None:
        if set(payload) != {
            "dispatch_sequence",
            "handler_exit_code",
            "hook_dispatch_id",
            "stderr_base64",
            "stderr_sha256",
            "stdout_base64",
            "stdout_sha256",
        }:
            raise HookDispatchRelayError("hook dispatch completion has an invalid schema")
        hook_dispatch_id = _required_string(payload["hook_dispatch_id"], "hook_dispatch_id")
        state = self._states.get(hook_dispatch_id)
        if state is None or state.stdout is not None or state.failure_reason is not None:
            raise HookDispatchRelayError("hook dispatch completion has no unique claim")
        if payload["dispatch_sequence"] != state.dispatch_sequence:
            raise HookDispatchRelayError("hook dispatch completion sequence differs from claim")
        stdout = _decode_ledger_bytes(payload, "stdout")
        stderr = _decode_ledger_bytes(payload, "stderr")
        handler_exit_code = payload["handler_exit_code"]
        if type(handler_exit_code) is not int or handler_exit_code < 0 or handler_exit_code > 255:
            raise HookDispatchRelayError("hook dispatch handler exit code is invalid")
        state.stdout = stdout
        state.stderr = stderr
        state.handler_exit_code = handler_exit_code

    def _replay_failure(self, payload: dict[str, Any]) -> None:
        if set(payload) != {"dispatch_sequence", "hook_dispatch_id", "reason"}:
            raise HookDispatchRelayError("hook dispatch failure has an invalid schema")
        hook_dispatch_id = _required_string(payload["hook_dispatch_id"], "hook_dispatch_id")
        state = self._states.get(hook_dispatch_id)
        if state is None or state.stdout is not None or state.failure_reason is not None:
            raise HookDispatchRelayError("hook dispatch failure has no unique open claim")
        if payload["dispatch_sequence"] != state.dispatch_sequence:
            raise HookDispatchRelayError("hook dispatch failure sequence differs from claim")
        state.failure_reason = _required_string(payload["reason"], "reason")


def export_sanitized_hook_dispatch_evidence(
    *,
    ledger_path: Path,
    coding_task_id: str,
) -> dict[str, object]:
    """Replay a private ledger and export only fixed dispatch metadata."""

    if not isinstance(ledger_path, Path) or not ledger_path.is_absolute():
        raise ValueError("ledger_path must be an absolute Path")
    validate_stable_identifier("coding_task_id", coding_task_id)
    ledger = _AppendOnlyHookDispatchLedger(ledger_path)
    ordered_states = sorted(
        ledger._states.items(),
        key=lambda item: item[1].dispatch_sequence,
    )
    dispatches: list[dict[str, object]] = []
    completed_dispatch_count = 0
    failed_dispatch_count = 0
    for hook_dispatch_id, state in ordered_states:
        (
            provider_id,
            contribution_id,
            hook_id,
            observed_coding_task_id,
            _provider_session_id,
            native_event,
            provider_native_event_id,
        ) = state.request_identity
        if observed_coding_task_id != coding_task_id:
            raise HookDispatchRelayError(
                "hook dispatch ledger differs from the requested coding task"
            )
        if state.stdout is not None:
            if state.handler_exit_code is None or state.failure_reason is not None:
                raise HookDispatchRelayError("completed hook dispatch state is inconsistent")
            terminal_status = "completed"
            handler_exit_code: int | None = state.handler_exit_code
            completed_dispatch_count += 1
        elif state.failure_reason is not None:
            if state.handler_exit_code is not None:
                raise HookDispatchRelayError("failed hook dispatch state is inconsistent")
            terminal_status = "failed"
            handler_exit_code = None
            failed_dispatch_count += 1
        else:
            if state.handler_exit_code is not None:
                raise HookDispatchRelayError("claimed hook dispatch state is inconsistent")
            terminal_status = "claimed"
            handler_exit_code = None
        dispatches.append(
            {
                "dispatch_sequence": state.dispatch_sequence,
                "hook_dispatch_id": hook_dispatch_id,
                "provider_id": provider_id,
                "contribution_id": contribution_id,
                "hook_id": hook_id,
                "native_event": native_event,
                "provider_native_event_id_present": bool(provider_native_event_id),
                "provider_payload_key_set": list(state.provider_payload_key_set),
                "handler_exit_code": handler_exit_code,
                "terminal_status": terminal_status,
            }
        )
    dispatch_sequences = tuple(
        state.dispatch_sequence for _hook_dispatch_id, state in ordered_states
    )
    dispatch_count = len(dispatches)
    hook_dispatch_ids = tuple(
        hook_dispatch_id for hook_dispatch_id, _state in ordered_states
    )
    return {
        "schema_version": HOOK_DISPATCH_SANITIZED_EVIDENCE_SCHEMA_VERSION,
        "relay": {
            "implementation_id": HARNESS_HOOK_RELAY_IMPLEMENTATION_ID,
            "implementation_version": HARNESS_HOOK_RELAY_IMPLEMENTATION_VERSION,
            "profile_sha256": HARNESS_HOOK_RELAY_PROFILE_CONTENT_SHA256,
        },
        "coding_task_identity_sha256": hashlib.sha256(
            coding_task_id.encode("utf-8")
        ).hexdigest(),
        "dispatch_count": dispatch_count,
        "unique_hook_dispatch_id_count": len(set(hook_dispatch_ids)),
        "dispatch_sequences_contiguous": dispatch_sequences
        == tuple(range(1, dispatch_count + 1)),
        "completed_dispatch_count": completed_dispatch_count,
        "failed_dispatch_count": failed_dispatch_count,
        "dispatches": dispatches,
    }


class HookDispatchRelay:
    """Claim, execute, and complete one hook behind a single harness-owned interface."""

    def __init__(
        self,
        *,
        ledger_path: Path,
        workspace_root: Path,
        candidate_visible_roots: tuple[Path, ...],
        handlers: tuple[HookHandlerDescriptor, ...],
    ) -> None:
        if not isinstance(ledger_path, Path) or not ledger_path.is_absolute():
            raise ValueError("ledger_path must be an absolute Path")
        if not isinstance(workspace_root, Path) or not workspace_root.is_absolute():
            raise ValueError("workspace_root must be an absolute Path")
        if type(candidate_visible_roots) is not tuple or any(
            not isinstance(path, Path) or not path.is_absolute() for path in candidate_visible_roots
        ):
            raise ValueError("candidate_visible_roots must contain absolute Paths")
        workspace_root = _require_real_directory(workspace_root, "workspace_root")
        candidate_visible_roots = tuple(
            _require_real_directory(root, "candidate visible root")
            for root in candidate_visible_roots
        )
        _create_private_directory_without_symlinks(ledger_path.parent)
        ledger_parent = _require_real_directory(ledger_path.parent, "hook dispatch ledger parent")
        ledger_path = ledger_parent / ledger_path.name
        if any(_paths_overlap(ledger_path, root) for root in candidate_visible_roots):
            raise ValueError("hook dispatch ledger must be candidate-inaccessible")
        if (
            type(handlers) is not tuple
            or not handlers
            or any(type(handler) is not HookHandlerDescriptor for handler in handlers)
        ):
            raise ValueError("handlers must be a non-empty tuple of HookHandlerDescriptor values")
        identities = tuple(_handler_identity(handler) for handler in handlers)
        if len(identities) != len(set(identities)):
            raise ValueError("hook handler identities must be unique")
        for handler in handlers:
            resolved_handler = _require_real_regular_file(
                handler.handler_path,
                "hook handler",
            )
            if any(_paths_overlap(resolved_handler, root) for root in candidate_visible_roots):
                raise ValueError("hook handlers must be candidate-inaccessible")
        self._workspace_root = workspace_root
        self._handlers = dict(zip(identities, handlers, strict=True))
        self._ledger = _AppendOnlyHookDispatchLedger(ledger_path)
        self._lock = threading.Lock()

    def dispatch(self, request: HookDispatchRequest) -> HookDispatchResult:
        if type(request) is not HookDispatchRequest:
            raise HookDispatchRelayError("request must be a HookDispatchRequest")
        try:
            descriptor = self._handlers[
                (request.provider_id, request.contribution_id, request.hook_id)
            ]
        except KeyError as error:
            raise HookDispatchRelayError("hook request has no admitted handler") from error
        if request.native_event != descriptor.native_event:
            raise HookDispatchRelayError("hook request native event differs from its descriptor")
        canonical_payload = _canonical_payload(
            request.provider_payload,
            input_limit_bytes=descriptor.input_limit_bytes,
        )
        provider_payload_key_set = tuple(sorted(json.loads(canonical_payload)))
        payload_sha256 = hashlib.sha256(canonical_payload).hexdigest()
        _require_payload_identity(request, canonical_payload)
        _require_event_identity_policy(request, descriptor)

        with self._lock:
            if request.transport_dispatch_id is not None:
                return self._replay_transport_retry(
                    request,
                    payload_sha256=payload_sha256,
                )
            hook_dispatch_id = self._new_dispatch_id()
            state = self._ledger.claim(
                hook_dispatch_id=hook_dispatch_id,
                request=request,
                provider_payload_sha256=payload_sha256,
                provider_payload_key_set=provider_payload_key_set,
            )
            try:
                stdout, stderr, handler_exit_code = self._execute_handler(
                    descriptor,
                    canonical_payload,
                )
            except Exception as error:
                self._ledger.fail(hook_dispatch_id, _failure_reason(error))
                raise
            self._ledger.complete(
                hook_dispatch_id,
                stdout=stdout,
                stderr=stderr,
                handler_exit_code=handler_exit_code,
            )
            return HookDispatchResult(
                hook_dispatch_id=hook_dispatch_id,
                dispatch_sequence=state.dispatch_sequence,
                stdout=stdout,
                stderr=stderr,
                handler_exit_code=handler_exit_code,
                transport_retry_replayed=False,
            )

    def _replay_transport_retry(
        self,
        request: HookDispatchRequest,
        *,
        payload_sha256: str,
    ) -> HookDispatchResult:
        assert request.transport_dispatch_id is not None
        state = self._ledger.state(request.transport_dispatch_id)
        if state is None:
            raise HookDispatchTransportRetryError("transport dispatch id is unknown")
        if (
            state.request_identity != _request_identity(request)
            or state.provider_payload_sha256 != payload_sha256
        ):
            raise HookDispatchTransportRetryError(
                "transport dispatch id cannot be reused for different hook input"
            )
        if state.stdout is None:
            if state.failure_reason is not None:
                raise HookDispatchRelayError(
                    f"hook dispatch previously failed: {state.failure_reason}"
                )
            raise HookDispatchTransportRetryError(
                "transport dispatch outcome is indeterminate and cannot be re-executed"
            )
        if state.stderr is None or state.handler_exit_code is None:
            raise HookDispatchTransportRetryError(
                "transport dispatch outcome is incomplete and cannot be replayed"
            )
        return HookDispatchResult(
            hook_dispatch_id=request.transport_dispatch_id,
            dispatch_sequence=state.dispatch_sequence,
            stdout=state.stdout,
            stderr=state.stderr,
            handler_exit_code=state.handler_exit_code,
            transport_retry_replayed=True,
        )

    def _new_dispatch_id(self) -> str:
        for _ in range(16):
            candidate = f"hook-dispatch-{uuid.uuid4().hex}"
            if self._ledger.state(candidate) is None:
                return candidate
        raise HookDispatchRelayError("could not allocate a unique hook dispatch id")

    def _execute_handler(
        self,
        descriptor: HookHandlerDescriptor,
        canonical_payload: bytes,
    ) -> tuple[bytes, bytes, int]:
        _verify_handler(descriptor)
        result = run_bounded_subprocess(
            (str(descriptor.handler_path),),
            timeout_seconds=descriptor.timeout_seconds,
            termination_timeout_seconds=descriptor.termination_timeout_seconds,
            input_bytes=canonical_payload,
            input_limit_bytes=descriptor.input_limit_bytes,
            output_limit_bytes=descriptor.output_limit_bytes,
            environment={
                "HOME": "/nonexistent",
                "LANG": "C.UTF-8",
                "LC_ALL": "C.UTF-8",
                "PATH": "/usr/bin:/bin",
                "TMPDIR": "/tmp",
            },
            working_directory=self._workspace_root,
        )
        if result.returncode not in descriptor.allowed_exit_codes:
            raise HookDispatchRelayError("hook handler failed under the bounded relay")
        stdout = result.stdout.encode("utf-8")
        stderr = result.stderr.encode("utf-8")
        if (
            "\x00" in result.stdout
            or "\x00" in result.stderr
            or len(stdout) != result.output_evidence.stdout.observed_bytes
            or len(stderr) != result.output_evidence.stderr.observed_bytes
            or hashlib.sha256(stdout).hexdigest() != result.output_evidence.stdout.observed_sha256
            or hashlib.sha256(stderr).hexdigest()
            != result.output_evidence.stderr.observed_sha256
        ):
            raise HookDispatchRelayError("hook handler output is not strict UTF-8 text")
        if result.returncode == 0 and stderr:
            raise HookDispatchRelayError("successful hook handler must not emit stderr")
        return stdout, stderr, result.returncode


def _canonical_payload(raw: bytes, *, input_limit_bytes: int) -> bytes:
    if len(raw) > input_limit_bytes:
        raise HookDispatchRelayError("provider hook payload exceeds the bounded input quota")
    try:
        value = json.loads(
            raw,
            object_pairs_hook=_strict_object,
            parse_constant=lambda value: (_ for _ in ()).throw(
                ValueError(f"invalid JSON constant: {value}")
            ),
        )
    except (UnicodeError, json.JSONDecodeError, ValueError) as error:
        raise HookDispatchRelayError("provider hook payload is not strict JSON") from error
    if not isinstance(value, dict):
        raise HookDispatchRelayError("provider hook payload must be a JSON object")
    return (
        json.dumps(value, allow_nan=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        + b"\n"
    )


def _require_payload_identity(request: HookDispatchRequest, payload: bytes) -> None:
    value = json.loads(payload)
    if value.get("session_id") != request.provider_session_id:
        raise HookDispatchRelayError("provider hook payload session identity differs from request")
    if value.get("hook_event_name") != request.native_event:
        raise HookDispatchRelayError("provider hook payload event identity differs from request")


def _require_event_identity_policy(
    request: HookDispatchRequest,
    descriptor: HookHandlerDescriptor,
) -> None:
    source = descriptor.dispatch_policy.identity_source
    if source is HookEventIdentitySource.HARNESS_DISPATCH_ID:
        if request.provider_native_event_id is not None:
            raise HookDispatchRelayError(
                "harness-dispatch fallback must not invent a provider native event id"
            )
    elif request.provider_native_event_id is None:
        raise HookDispatchRelayError("provider native event id is required by dispatch policy")


def _verify_handler(descriptor: HookHandlerDescriptor) -> None:
    try:
        metadata = descriptor.handler_path.lstat()
    except OSError as error:
        raise HookDispatchRelayError("hook handler is unavailable") from error
    if (
        stat.S_ISLNK(metadata.st_mode)
        or not stat.S_ISREG(metadata.st_mode)
        or stat.S_IMODE(metadata.st_mode) & 0o022
        or stat.S_IMODE(metadata.st_mode) & 0o111 == 0
    ):
        raise HookDispatchRelayError("hook handler must be immutable and executable")
    digest = hashlib.sha256(descriptor.handler_path.read_bytes()).hexdigest()
    if digest != descriptor.handler_content_sha256:
        raise HookDispatchRelayError("hook handler content differs from admission")


def _handler_identity(handler: HookHandlerDescriptor) -> tuple[str, str, str]:
    return (handler.provider_id, handler.contribution_id, handler.hook_id)


def _request_identity(request: HookDispatchRequest) -> tuple[str, ...]:
    return (
        request.provider_id,
        request.contribution_id,
        request.hook_id,
        request.coding_task_id,
        request.provider_session_id,
        request.native_event,
        request.provider_native_event_id or "",
    )


def _paths_overlap(first: Path, second: Path) -> bool:
    return first == second or first in second.parents or second in first.parents


def _require_real_directory(path: Path, label: str) -> Path:
    if _contains_symbolic_link(path):
        raise ValueError(f"{label} must not contain a symbolic link")
    try:
        metadata = path.lstat()
        resolved = path.resolve(strict=True)
    except OSError as error:
        raise ValueError(f"{label} must be an existing real directory") from error
    if not stat.S_ISDIR(metadata.st_mode):
        raise ValueError(f"{label} must be an existing real directory")
    return resolved


def _require_real_regular_file(path: Path, label: str) -> Path:
    if _contains_symbolic_link(path):
        raise ValueError(f"{label} must not contain a symbolic link")
    try:
        metadata = path.lstat()
        resolved = path.resolve(strict=True)
    except OSError as error:
        raise ValueError(f"{label} must be an existing real file") from error
    if not stat.S_ISREG(metadata.st_mode):
        raise ValueError(f"{label} must be an existing real file")
    return resolved


def _create_private_directory_without_symlinks(path: Path) -> None:
    missing: list[Path] = []
    cursor = path
    while not os.path.lexists(cursor):
        missing.append(cursor)
        parent = cursor.parent
        if parent == cursor:
            break
        cursor = parent
    if _contains_symbolic_link(cursor):
        raise ValueError("hook dispatch ledger parent must be candidate-inaccessible")
    if not stat.S_ISDIR(cursor.lstat().st_mode):
        raise ValueError("hook dispatch ledger parent must be a real directory")
    for directory in reversed(missing):
        directory.mkdir(mode=0o700)
        _fsync_directory(directory.parent)
    metadata = path.lstat()
    if stat.S_IMODE(metadata.st_mode) & 0o077:
        raise ValueError("hook dispatch ledger parent must be candidate-inaccessible")


def _contains_symbolic_link(path: Path) -> bool:
    cursor = Path(path.anchor)
    for part in path.parts[1:]:
        cursor /= part
        if not os.path.lexists(cursor):
            return False
        if stat.S_ISLNK(cursor.lstat().st_mode):
            return True
    return False


def _require_private_regular_ledger(path: Path) -> None:
    if _contains_symbolic_link(path):
        raise HookDispatchRelayError("hook dispatch ledger must not contain a symbolic link")
    metadata = path.lstat()
    if not stat.S_ISREG(metadata.st_mode) or stat.S_IMODE(metadata.st_mode) != 0o600:
        raise HookDispatchRelayError("hook dispatch ledger must be a private regular file")


def _strict_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON object key")
        result[key] = value
    return result


def _required_string(value: object, label: str) -> str:
    if type(value) is not str or not value:
        raise HookDispatchRelayError(f"{label} must be a non-empty string")
    return value


def _require_sha256(value: object, label: str) -> None:
    if (
        type(value) is not str
        or len(value) != 64
        or any(character not in "0123456789abcdef" for character in value)
    ):
        raise HookDispatchRelayError(f"{label} must be a lowercase SHA-256 digest")


def _decode_ledger_bytes(payload: dict[str, Any], label: str) -> bytes:
    encoded = payload[f"{label}_base64"]
    if type(encoded) is not str:
        raise HookDispatchRelayError(f"{label}_base64 must be a string")
    _require_sha256(payload[f"{label}_sha256"], f"{label}_sha256")
    try:
        content = base64.b64decode(encoded, validate=True)
    except ValueError as error:
        raise HookDispatchRelayError(
            f"hook dispatch {label} is not canonical base64"
        ) from error
    if base64.b64encode(content).decode("ascii") != encoded:
        raise HookDispatchRelayError(f"hook dispatch {label} is not canonical base64")
    if hashlib.sha256(content).hexdigest() != payload[f"{label}_sha256"]:
        raise HookDispatchRelayError(f"hook dispatch {label} hash differs from content")
    return content


def _fsync_directory(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _write_all(file_descriptor: int, content: bytes) -> None:
    remaining = memoryview(content)
    while remaining:
        written = os.write(file_descriptor, remaining)
        if written <= 0:
            raise HookDispatchRelayError("hook dispatch ledger append made no progress")
        remaining = remaining[written:]


def _failure_reason(error: Exception) -> str:
    if isinstance(error, BoundedSubprocessTimeoutExpired):
        return "handler_timeout"
    if isinstance(error, BoundedSubprocessOutputLimitExceeded):
        return "handler_output_limit"
    if isinstance(error, BoundedSubprocessEvidenceUnproven):
        return "handler_lifecycle_unproven"
    return "handler_failed"
