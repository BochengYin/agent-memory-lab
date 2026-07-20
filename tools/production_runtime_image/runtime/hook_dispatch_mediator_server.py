"""Root-owned private sidecar for admitted provider-native hook handlers."""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import socket
import stat
from pathlib import Path

from agent_memory_lab.execution.hook_dispatch_relay import (
    HARNESS_HOOK_RELAY_PROFILE_CONTENT_SHA256,
    HookDispatchRelay,
    export_sanitized_hook_dispatch_evidence,
)
from agent_memory_lab.models.hook_dispatch import (
    HookCadenceEffectEvidence,
    HookDispatchDeduplicationPolicy,
    HookDispatchPolicy,
    HookDispatchRequest,
    HookEffectPolicy,
    HookEventIdentitySource,
    HookHandlerDescriptor,
)

SOCKET_PATH = Path("/run/agent-memory-lab/hook-dispatch.sock")
PRIVATE_ROOT = Path("/run/agent-memory-lab/hook-dispatch")
LEDGER_PATH = PRIVATE_ROOT / "dispatch.jsonl"
DESCRIPTOR_PATH = PRIVATE_ROOT / "descriptor.json"
WORKSPACE_ROOT = Path("/workspace")
MANIFEST_ENV = "AGENT_MEMORY_LAB_HOOK_MANIFEST_B64"
MAX_MANIFEST_BYTES = 256 * 1024
MAX_REQUEST_BYTES = 128 * 1024
AGENT_UID_GID = 10001
AUDIT_OWNER_UID = 0
AUDIT_OWNER_GID = 0
DISPATCH_AUDIT_ROOT = PRIVATE_ROOT / "dispatch-audit"
DISPATCH_AUDIT_SCHEMA_VERSION = "agent-memory-lab.h2-hook-dispatch-audit/v1"
STRATEGY_DISPATCH_EVIDENCE_SCHEMA_VERSION = (
    "agent-memory-lab.h2-hook-strategy-dispatch-evidence/v1"
)
_AUDIT_STRATEGIES = ("cli_resume", "long_lived_process")
_AUDIT_PROVIDER_BY_ID = {
    "claude-code": "claude",
    "codex": "codex",
}
_AUDIT_HANDLER_CONTENT = b"""#!/usr/bin/python3
import json
import os
import sys

value = json.load(sys.stdin)
if (
    type(value) is not dict
    or set(value) != {"audit", "hook_event_name", "session_id", "strategy"}
    or value["audit"] != "identical-payload"
    or value["hook_event_name"] != "DispatchAudit"
    or type(value["session_id"]) is not str
    or not value["session_id"]
    or value["strategy"] not in {"cli_resume", "long_lived_process"}
):
    raise SystemExit(64)
root = os.path.dirname(__file__)
path = root + "/" + value["strategy"] + ".executions"
descriptor = os.open(
    path,
    os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0),
    0o600,
)
try:
    os.fchmod(descriptor, 0o600)
    os.fchown(descriptor, 0, 0)
    if os.write(descriptor, b"executed\\n") != len(b"executed\\n"):
        raise OSError
    os.fsync(descriptor)
finally:
    os.close(descriptor)
parent = os.open(root, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
try:
    os.fsync(parent)
finally:
    os.close(parent)
sys.stdout.write("audit-ok\\n")
"""
DISPATCH_AUDIT_HANDLER_SHA256 = (
    "cdd52130abcbde56c2cc1ddf760f36618c41870499472c568120b8fc558dec90"
)
if hashlib.sha256(_AUDIT_HANDLER_CONTENT).hexdigest() != DISPATCH_AUDIT_HANDLER_SHA256:
    raise RuntimeError("dispatch audit handler bytes differ from the frozen pin")


class _ServerError(RuntimeError):
    pass


def main() -> int:
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--export-evidence", action="store_true")
    parser.add_argument("--audit-strategy", choices=_AUDIT_STRATEGIES)
    arguments = parser.parse_args()
    if arguments.audit_strategy is not None and not arguments.export_evidence:
        parser.error("--audit-strategy requires --export-evidence")
    if arguments.export_evidence:
        provider_dispatch_evidence = export_sanitized_hook_dispatch_evidence(
            ledger_path=LEDGER_PATH,
            coding_task_id=_persisted_coding_task_id(),
        )
        evidence = provider_dispatch_evidence
        if arguments.audit_strategy is not None:
            evidence = {
                "schema_version": STRATEGY_DISPATCH_EVIDENCE_SCHEMA_VERSION,
                "provider_dispatch_evidence": provider_dispatch_evidence,
                "dispatch_audit": _run_dispatch_audit(arguments.audit_strategy),
            }
        print(
            json.dumps(
                evidence,
                allow_nan=False,
                sort_keys=True,
                separators=(",", ":"),
            )
        )
        return 0

    manifest = _load_manifest()
    _prepare_private_root()
    handlers = _stage_handlers(manifest["handlers"])
    _persist_descriptor(manifest)
    relay = HookDispatchRelay(
        ledger_path=LEDGER_PATH,
        workspace_root=WORKSPACE_ROOT,
        candidate_visible_roots=(WORKSPACE_ROOT,),
        handlers=handlers,
    )
    handlers_by_identity = {
        (handler.provider_id, handler.contribution_id, handler.hook_id): handler
        for handler in handlers
    }
    _serve(relay, handlers_by_identity, manifest["coding_task_id"])
    return 0


def _run_dispatch_audit(strategy: str) -> dict[str, object]:
    """Exercise exact relay retry semantics in a separate private append-only ledger."""

    if strategy not in _AUDIT_STRATEGIES:
        raise _ServerError("hook dispatch audit strategy is invalid")
    manifest = _persisted_manifest()
    coding_task_id = _required_string(manifest.get("coding_task_id"))
    handlers = manifest.get("handlers")
    if type(handlers) is not list or not handlers or not isinstance(handlers[0], dict):
        raise _ServerError("hook dispatch audit descriptor is unavailable")
    provider_id = _required_string(handlers[0].get("provider_id"))
    try:
        provider = _AUDIT_PROVIDER_BY_ID[provider_id]
    except KeyError:
        raise _ServerError("hook dispatch audit provider is unsupported") from None
    raw_policy = handlers[0].get("dispatch_policy")
    if not isinstance(raw_policy, dict):
        raise _ServerError("hook dispatch audit policy is unavailable")
    native_contract = _required_string(raw_policy.get("native_hook_contract_version"))
    if any(
        not isinstance(handler, dict)
        or handler.get("provider_id") != provider_id
        or not isinstance(handler.get("dispatch_policy"), dict)
        or handler["dispatch_policy"].get("native_hook_contract_version")
        != native_contract
        for handler in handlers
    ):
        raise _ServerError("hook dispatch audit provider identity changed")

    _prepare_dispatch_audit_root()
    handler_path = DISPATCH_AUDIT_ROOT / f"{strategy}.py"
    ledger_path = DISPATCH_AUDIT_ROOT / f"{strategy}.jsonl"
    execution_path = DISPATCH_AUDIT_ROOT / f"{strategy}.executions"
    sealed_path = DISPATCH_AUDIT_ROOT / f"{strategy}.sealed.json"
    if (
        execution_path.exists()
        or ledger_path.exists()
        or handler_path.exists()
        or sealed_path.exists()
    ):
        raise _ServerError("hook dispatch audit is single-use per strategy")
    _write_private_file_exclusive(handler_path, _AUDIT_HANDLER_CONTENT, mode=0o500)
    handler_sha256 = DISPATCH_AUDIT_HANDLER_SHA256
    policy = HookDispatchPolicy(
        provider_id=provider_id,
        native_hook_contract_version=native_contract,
        effect_policy=HookEffectPolicy.CONTEXT_ONLY_READ_ONLY,
        identity_source=HookEventIdentitySource.HARNESS_DISPATCH_ID,
        deduplication_policy=(
            HookDispatchDeduplicationPolicy.SAME_DISPATCH_ID_TRANSPORT_RETRY_ONLY
        ),
        cadence_effect_evidence=None,
        provider_exactly_once_claimed=False,
    )
    relay = HookDispatchRelay(
        ledger_path=ledger_path,
        workspace_root=WORKSPACE_ROOT,
        candidate_visible_roots=(WORKSPACE_ROOT,),
        handlers=(
            HookHandlerDescriptor(
                provider_id=provider_id,
                contribution_id="agent-memory-lab-h2-dispatch-audit",
                hook_id="h2-dispatch-audit",
                native_event="DispatchAudit",
                handler_path=handler_path,
                handler_content_sha256=handler_sha256,
                effect_policy=HookEffectPolicy.CONTEXT_ONLY_READ_ONLY,
                dispatch_policy=policy,
                timeout_seconds=5.0,
                termination_timeout_seconds=1.0,
                input_limit_bytes=4096,
                output_limit_bytes=4096,
                allowed_exit_codes=(0,),
            ),
        ),
    )
    session_id = f"h2-dispatch-audit-{strategy}"
    provider_payload = (
        json.dumps(
            {
                "audit": "identical-payload",
                "hook_event_name": "DispatchAudit",
                "session_id": session_id,
                "strategy": strategy,
            },
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        + b"\n"
    )

    def request(transport_dispatch_id: str | None = None) -> HookDispatchRequest:
        return HookDispatchRequest(
            provider_id=provider_id,
            contribution_id="agent-memory-lab-h2-dispatch-audit",
            hook_id="h2-dispatch-audit",
            coding_task_id=coding_task_id,
            provider_session_id=session_id,
            native_event="DispatchAudit",
            provider_native_event_id=None,
            provider_payload=provider_payload,
            transport_dispatch_id=transport_dispatch_id,
        )

    first = relay.dispatch(request())
    second = relay.dispatch(request())
    ledger_before_retry = ledger_path.read_bytes()
    executions_before_retry = execution_path.read_bytes()
    retry = relay.dispatch(request(second.hook_dispatch_id))
    ledger_after_retry = ledger_path.read_bytes()
    executions_after_retry = execution_path.read_bytes()
    sanitized = export_sanitized_hook_dispatch_evidence(
        ledger_path=ledger_path,
        coding_task_id=coding_task_id,
    )
    identical_payload_dispatches_not_merged = (
        first.hook_dispatch_id != second.hook_dispatch_id
        and (first.dispatch_sequence, second.dispatch_sequence) == (1, 2)
        and first.stdout == second.stdout == b"audit-ok\n"
        and sanitized["dispatch_count"] == 2
        and sanitized["unique_hook_dispatch_id_count"] == 2
        and sanitized["completed_dispatch_count"] == 2
    )
    handler_execution_count = len(executions_before_retry.splitlines())
    same_dispatch_transport_retry_replayed = (
        retry.hook_dispatch_id == second.hook_dispatch_id
        and retry.dispatch_sequence == second.dispatch_sequence
        and retry.stdout == second.stdout
        and retry.stderr == second.stderr
        and retry.handler_exit_code == second.handler_exit_code
        and retry.transport_retry_replayed is True
        and ledger_before_retry == ledger_after_retry
        and executions_before_retry == executions_after_retry
        and executions_before_retry == b"executed\nexecuted\n"
        and handler_execution_count == 2
    )
    if (
        identical_payload_dispatches_not_merged is not True
        or same_dispatch_transport_retry_replayed is not True
        or provider_payload in ledger_before_retry
        or provider_payload in executions_before_retry
        or base64.b64encode(provider_payload) in ledger_before_retry
        or base64.b64encode(provider_payload) in executions_before_retry
    ):
        raise _ServerError("hook dispatch audit failed")
    audit_ledger_sha256 = hashlib.sha256(ledger_before_retry).hexdigest()
    execution_counter_sha256 = hashlib.sha256(executions_before_retry).hexdigest()
    _destroy_dispatch_audit_state(
        (handler_path, ledger_path, execution_path),
    )
    audit_without_hash = {
        "schema_version": DISPATCH_AUDIT_SCHEMA_VERSION,
        "provider": provider,
        "provider_id": provider_id,
        "native_hook_contract_version": native_contract,
        "implementation_strategy": strategy,
        "coding_task_identity_sha256": hashlib.sha256(
            coding_task_id.encode("utf-8")
        ).hexdigest(),
        "relay_profile_sha256": HARNESS_HOOK_RELAY_PROFILE_CONTENT_SHA256,
        "audit_handler_sha256": handler_sha256,
        "distinct_dispatch_count": 2,
        "unique_hook_dispatch_id_count": 2,
        "handler_execution_count": handler_execution_count,
        "audit_ledger_sha256": audit_ledger_sha256,
        "execution_counter_sha256": execution_counter_sha256,
        "same_dispatch_transport_retry_replayed": True,
        "identical_payload_dispatches_not_merged": True,
        "retry_left_append_only_ledger_unchanged": True,
        "provider_exactly_once_claimed": False,
        "raw_provider_payload_persisted": False,
        "provider_payload_base64_persisted": False,
        "private_audit_transient_state_destroyed": True,
        "sealed_audit_record_persisted": True,
    }
    canonical_dispatch_audit_sha256 = hashlib.sha256(
        json.dumps(
            audit_without_hash,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    audit = {
        **audit_without_hash,
        "canonical_dispatch_audit_sha256": canonical_dispatch_audit_sha256,
    }
    _write_private_file_exclusive(
        sealed_path,
        (
            json.dumps(
                audit,
                allow_nan=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
            + b"\n"
        ),
        mode=0o600,
    )
    return audit


def _prepare_dispatch_audit_root() -> None:
    try:
        DISPATCH_AUDIT_ROOT.mkdir(mode=0o700, exist_ok=True)
    except OSError as error:
        raise _ServerError("hook dispatch audit root is unavailable") from error
    metadata = DISPATCH_AUDIT_ROOT.lstat()
    if (
        not stat.S_ISDIR(metadata.st_mode)
        or stat.S_ISLNK(metadata.st_mode)
        or stat.S_IMODE(metadata.st_mode) != 0o700
        or metadata.st_uid != 0
        or metadata.st_gid != 0
    ):
        raise _ServerError("hook dispatch audit root is not private")


def _write_private_file_exclusive(path: Path, content: bytes, *, mode: int) -> None:
    descriptor = os.open(
        path,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
        mode,
    )
    try:
        _write_all(descriptor, content)
        os.fchmod(descriptor, mode)
        os.fchown(descriptor, 0, 0)
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
    parent = os.open(path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(parent)
    finally:
        os.close(parent)


def _destroy_dispatch_audit_state(paths: tuple[Path, ...]) -> None:
    for path in paths:
        metadata = path.lstat()
        if (
            not stat.S_ISREG(metadata.st_mode)
            or stat.S_ISLNK(metadata.st_mode)
            or metadata.st_uid != AUDIT_OWNER_UID
            or metadata.st_gid != AUDIT_OWNER_GID
            or metadata.st_nlink != 1
        ):
            raise _ServerError("hook dispatch audit state identity changed")
        path.unlink()
    parent = os.open(
        DISPATCH_AUDIT_ROOT,
        os.O_RDONLY | getattr(os, "O_DIRECTORY", 0),
    )
    try:
        os.fsync(parent)
    finally:
        os.close(parent)
    if any(path.exists() for path in paths):
        raise _ServerError("hook dispatch audit state destruction is unproven")


def _serve(
    relay: HookDispatchRelay,
    handlers: dict[tuple[str, str, str], HookHandlerDescriptor],
    coding_task_id: str,
) -> None:
    parent = SOCKET_PATH.parent
    parent.chmod(0o710)
    os.chown(parent, 0, AGENT_UID_GID)
    if os.path.lexists(SOCKET_PATH):
        metadata = SOCKET_PATH.lstat()
        if not stat.S_ISSOCK(metadata.st_mode):
            raise _ServerError("hook dispatch socket path is occupied")
        SOCKET_PATH.unlink()
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
        server.bind(str(SOCKET_PATH))
        os.chown(SOCKET_PATH, 0, AGENT_UID_GID)
        SOCKET_PATH.chmod(0o660)
        server.listen(16)
        while True:
            connection, _ = server.accept()
            with connection:
                try:
                    request = _receive_request(
                        connection,
                        handlers=handlers,
                        coding_task_id=coding_task_id,
                    )
                    result = relay.dispatch(request)
                    response = {
                        "dispatch_sequence": result.dispatch_sequence,
                        "handler_exit_code": result.handler_exit_code,
                        "hook_dispatch_id": result.hook_dispatch_id,
                        "schema_version": 1,
                        "status": "completed",
                        "stderr_base64": base64.b64encode(result.stderr).decode("ascii"),
                        "stdout_base64": base64.b64encode(result.stdout).decode("ascii"),
                        "transport_retry_replayed": result.transport_retry_replayed,
                    }
                except Exception:
                    response = {"schema_version": 1, "status": "failed"}
                connection.sendall(
                    json.dumps(
                        response,
                        allow_nan=False,
                        sort_keys=True,
                        separators=(",", ":"),
                    ).encode("utf-8")
                    + b"\n"
                )


def _receive_request(
    connection: socket.socket,
    *,
    handlers: dict[tuple[str, str, str], HookHandlerDescriptor],
    coding_task_id: str,
) -> HookDispatchRequest:
    raw = _receive_line(connection)
    value = json.loads(raw, object_pairs_hook=_unique_object)
    expected_keys = {
        "contribution_id",
        "hook_id",
        "provider_id",
        "provider_payload_base64",
        "schema_version",
        "transport_dispatch_id",
    }
    if (
        not isinstance(value, dict)
        or set(value) != expected_keys
        or value["schema_version"] != 1
    ):
        raise _ServerError("hook dispatch request schema is invalid")
    identity = (
        _required_string(value["provider_id"]),
        _required_string(value["contribution_id"]),
        _required_string(value["hook_id"]),
    )
    try:
        descriptor = handlers[identity]
    except KeyError as error:
        raise _ServerError("hook dispatch request is not admitted") from error
    payload = _decode_canonical_base64(value["provider_payload_base64"])
    payload_value = json.loads(payload, object_pairs_hook=_unique_object)
    if not isinstance(payload_value, dict):
        raise _ServerError("provider payload must be a JSON object")
    session_id = _required_string(payload_value.get("session_id"))
    native_event = _required_string(payload_value.get("hook_event_name"))
    transport_dispatch_id = value["transport_dispatch_id"]
    if transport_dispatch_id is not None:
        transport_dispatch_id = _required_string(transport_dispatch_id)
    return HookDispatchRequest(
        provider_id=identity[0],
        contribution_id=identity[1],
        hook_id=identity[2],
        coding_task_id=coding_task_id,
        provider_session_id=session_id,
        native_event=native_event,
        provider_native_event_id=None,
        provider_payload=payload,
        transport_dispatch_id=transport_dispatch_id,
    )


def _receive_line(connection: socket.socket) -> bytes:
    content = bytearray()
    while b"\n" not in content:
        chunk = connection.recv(64 * 1024)
        if not chunk:
            break
        content.extend(chunk)
        if len(content) > MAX_REQUEST_BYTES:
            raise _ServerError("hook dispatch request exceeds quota")
    if not content.endswith(b"\n") or content.count(b"\n") != 1:
        raise _ServerError("hook dispatch request framing is invalid")
    return bytes(content)


def _load_manifest() -> dict[str, object]:
    encoded = os.environ.get(MANIFEST_ENV)
    raw = _decode_canonical_base64(encoded)
    if len(raw) > MAX_MANIFEST_BYTES:
        raise _ServerError("hook dispatch manifest exceeds quota")
    value = json.loads(raw, object_pairs_hook=_unique_object)
    if (
        not isinstance(value, dict)
        or set(value) != {"coding_task_id", "handlers", "schema_version"}
        or value["schema_version"] != 1
        or type(value["handlers"]) is not list
        or not value["handlers"]
    ):
        raise _ServerError("hook dispatch manifest schema is invalid")
    _required_string(value["coding_task_id"])
    return value


def _prepare_private_root() -> None:
    metadata = PRIVATE_ROOT.lstat()
    if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
        raise _ServerError("hook dispatch private root is unavailable")
    PRIVATE_ROOT.chmod(0o700)
    os.chown(PRIVATE_ROOT, 0, 0)
    (PRIVATE_ROOT / "handlers").mkdir(mode=0o700, exist_ok=False)


def _stage_handlers(raw_handlers: object) -> tuple[HookHandlerDescriptor, ...]:
    if type(raw_handlers) is not list:
        raise _ServerError("hook handler manifest is invalid")
    handlers: list[HookHandlerDescriptor] = []
    for raw in raw_handlers:
        if not isinstance(raw, dict):
            raise _ServerError("hook handler manifest is invalid")
        source = Path(_required_string(raw.get("source_path")))
        target = Path(_required_string(raw.get("private_handler_path")))
        expected_hash = _required_sha256(raw.get("handler_content_sha256"))
        if target.parent != PRIVATE_ROOT / "handlers":
            raise _ServerError("private hook handler path escaped its root")
        _copy_verified_handler(source, target, expected_hash)
        policy = _dispatch_policy(raw.get("dispatch_policy"))
        handlers.append(
            HookHandlerDescriptor(
                provider_id=_required_string(raw.get("provider_id")),
                contribution_id=_required_string(raw.get("contribution_id")),
                hook_id=_required_string(raw.get("hook_id")),
                native_event=_required_string(raw.get("native_event")),
                handler_path=target,
                handler_content_sha256=expected_hash,
                effect_policy=HookEffectPolicy(_required_string(raw.get("effect_policy"))),
                dispatch_policy=policy,
                timeout_seconds=_positive_number(raw.get("timeout_seconds")),
                termination_timeout_seconds=_positive_number(
                    raw.get("termination_timeout_seconds")
                ),
                input_limit_bytes=_positive_int(raw.get("input_limit_bytes")),
                output_limit_bytes=_positive_int(raw.get("output_limit_bytes")),
                allowed_exit_codes=_exit_codes(raw.get("allowed_exit_codes")),
            )
        )
    return tuple(handlers)


def _dispatch_policy(raw: object) -> HookDispatchPolicy:
    if not isinstance(raw, dict):
        raise _ServerError("hook dispatch policy is invalid")
    cadence_raw = raw.get("cadence_effect_evidence")
    cadence = None
    if cadence_raw is not None:
        if not isinstance(cadence_raw, dict):
            raise _ServerError("hook cadence evidence is invalid")
        cadence = HookCadenceEffectEvidence(
            evidence_id=_required_string(cadence_raw.get("evidence_id")),
            provider_id=_required_string(cadence_raw.get("provider_id")),
            native_hook_contract_version=_required_string(
                cadence_raw.get("native_hook_contract_version")
            ),
            content_sha256=_required_sha256(cadence_raw.get("content_sha256")),
        )
    return HookDispatchPolicy(
        provider_id=_required_string(raw.get("provider_id")),
        native_hook_contract_version=_required_string(
            raw.get("native_hook_contract_version")
        ),
        effect_policy=HookEffectPolicy(_required_string(raw.get("effect_policy"))),
        identity_source=HookEventIdentitySource(
            _required_string(raw.get("identity_source"))
        ),
        deduplication_policy=HookDispatchDeduplicationPolicy(
            _required_string(raw.get("deduplication_policy"))
        ),
        cadence_effect_evidence=cadence,
        provider_exactly_once_claimed=raw.get("provider_exactly_once_claimed"),
    )


def _copy_verified_handler(source: Path, target: Path, expected_hash: str) -> None:
    metadata = source.lstat()
    if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISREG(metadata.st_mode):
        raise _ServerError("hook handler source is unavailable")
    descriptor = os.open(source, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    try:
        opened = os.fstat(descriptor)
        if opened.st_dev != metadata.st_dev or opened.st_ino != metadata.st_ino:
            raise _ServerError("hook handler source identity changed")
        target_descriptor = os.open(
            target,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
            0o500,
        )
        digest = hashlib.sha256()
        try:
            while chunk := os.read(descriptor, 1024 * 1024):
                digest.update(chunk)
                _write_all(target_descriptor, chunk)
            os.fchmod(target_descriptor, 0o500)
            os.fchown(target_descriptor, 0, 0)
            os.fsync(target_descriptor)
        finally:
            os.close(target_descriptor)
    finally:
        os.close(descriptor)
    if digest.hexdigest() != expected_hash:
        target.unlink(missing_ok=True)
        raise _ServerError("hook handler content differs from admission")


def _persist_descriptor(manifest: dict[str, object]) -> None:
    content = (
        json.dumps(
            manifest,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        + b"\n"
    )
    descriptor = os.open(
        DESCRIPTOR_PATH,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
        0o600,
    )
    try:
        _write_all(descriptor, content)
        os.fchmod(descriptor, 0o600)
        os.fchown(descriptor, 0, 0)
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _persisted_coding_task_id() -> str:
    value = _persisted_manifest()
    return _required_string(value.get("coding_task_id"))


def _persisted_manifest() -> dict[str, object]:
    value = json.loads(DESCRIPTOR_PATH.read_bytes(), object_pairs_hook=_unique_object)
    if not isinstance(value, dict):
        raise _ServerError("hook dispatch descriptor is invalid")
    return value


def _decode_canonical_base64(value: object) -> bytes:
    if type(value) is not str:
        raise _ServerError("value is not canonical base64")
    try:
        content = base64.b64decode(value, validate=True)
    except ValueError as error:
        raise _ServerError("value is not canonical base64") from error
    if base64.b64encode(content).decode("ascii") != value:
        raise _ServerError("value is not canonical base64")
    return content


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _required_string(value: object) -> str:
    if type(value) is not str or not value or "\x00" in value:
        raise _ServerError("required string is invalid")
    return value


def _required_sha256(value: object) -> str:
    if (
        type(value) is not str
        or len(value) != 64
        or any(character not in "0123456789abcdef" for character in value)
    ):
        raise _ServerError("required hash is invalid")
    return value


def _positive_number(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        raise _ServerError("required positive number is invalid")
    return float(value)


def _positive_int(value: object) -> int:
    if type(value) is not int or value <= 0:
        raise _ServerError("required positive int is invalid")
    return value


def _exit_codes(value: object) -> tuple[int, ...]:
    if type(value) is not list:
        raise _ServerError("allowed exit codes are invalid")
    result = tuple(value)
    if any(type(code) is not int for code in result):
        raise _ServerError("allowed exit codes are invalid")
    return result


def _write_all(descriptor: int, content: bytes) -> None:
    remaining = memoryview(content)
    while remaining:
        written = os.write(descriptor, remaining)
        if written <= 0:
            raise _ServerError("private hook file write made no progress")
        remaining = remaining[written:]


if __name__ == "__main__":
    raise SystemExit(main())
