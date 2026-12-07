"""Optional handoff of same-arm public check definitions between fresh roles."""

from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import stat
from types import FunctionType
from typing import Callable
import uuid

from .validation_evidence_v2 import (
    MAX_REQUEST_BYTES,
    QUEUE_NAME,
    ValidationSession,
    _ID,
    _REQUEST_ID,
    _json,
    _read_at,
    _redact,
    _sha,
    _write,
    _write_at,
)


_ACTIONS = frozenset({"handoff-list", "handoff-get", "handoff-import"})
_SCRIPT_PATH = re.compile(r"\.lab_validation/checks/([A-Za-z0-9][A-Za-z0-9_.-]{0,63}\.py)\Z")
_CLIENT_NAME = "handoff.py"
_CLIENT = b'''"""Read or import approved public definitions from this review's handoff."""
import argparse
import json
import os
from pathlib import Path
import time
import uuid


def main():
    folder = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("list")
    commands.add_parser("get").add_argument("handle")
    importer = commands.add_parser("import")
    importer.add_argument("handle")
    importer.add_argument("--as", dest="check_id", required=True)
    importer.add_argument("--qualified", action="store_true", required=True)
    importer.add_argument("--ledger", type=json.loads, required=True)
    args = vars(parser.parse_args())
    request_id = uuid.uuid4().hex
    request = {"request_id": request_id,
               "session_id": json.loads((folder / "owner.json").read_bytes())["session_id"],
               "operation": "handoff-" + args.pop("action"), **args}
    temporary = folder / "requests" / (request_id + ".tmp")
    with temporary.open("x", encoding="utf-8") as stream:
        json.dump(request, stream, ensure_ascii=False, allow_nan=False)
        stream.flush()
        os.fsync(stream.fileno())
    temporary.rename(folder / "requests" / (request_id + ".json"))
    response = folder / "responses" / (request_id + ".json")
    deadline = time.monotonic() + 70
    while time.monotonic() < deadline:
        if response.is_file() and not response.is_symlink():
            result = json.loads(response.read_bytes())
            if result.get("request_id") != request_id:
                raise SystemExit("handoff response identity differs")
            print(json.dumps(result, ensure_ascii=False))
            if result.get("ok") is not True:
                return 1
            if result.get("complete") is not True:
                return 124
            code = result.get("exit_code", 0)
            return code if type(code) is int and 0 <= code <= 125 else 1
        time.sleep(0.05)
    print(json.dumps({"ok": False, "status": "client_wait_timeout", "request_id": request_id}))
    return 124


if __name__ == "__main__":
    raise SystemExit(main())
'''


@dataclass(frozen=True)
class HandoffScope:
    epoch: str
    round_number: int
    task_id: str
    cell_id: str
    arm: str


@dataclass(frozen=True)
class PublicWitnessDefinition:
    scope: HandoffScope
    source_path: str
    script: bytes
    expected: str
    mode: str
    script_sha256: str
    expected_sha256: str

    def descriptor(self):
        return {"script_sha256": self.script_sha256, "expected_sha256": self.expected_sha256,
                "script_bytes": len(self.script), "expected_bytes": len(self.expected.encode()),
                "mode": self.mode, "source_path": self.source_path}


def _identity(info):
    if not stat.S_ISDIR(info.st_mode):
        raise ValueError("handoff workspace must be an ordinary directory")
    return info.st_dev, info.st_ino


class HandoffCoordinator:
    """Host-owned offer state for one workspace and its two registered role sessions."""

    def __init__(self, scope: HandoffScope, workspace: Path, *,
                 allows: Callable[[PublicWitnessDefinition], bool]):
        if (type(scope) is not HandoffScope or type(scope.round_number) is not int or scope.round_number < 1
                or not all(type(x) is str and 0 < len(x) <= 128
                           for x in (scope.epoch, scope.task_id, scope.cell_id, scope.arm)) or not callable(allows)):
            raise ValueError("handoff needs typed host scope and eligibility policy")
        self.scope = scope
        self.workspace = Path(workspace).resolve(strict=True)
        self.workspace_lifetime_id = uuid.uuid4().hex
        self._allows = allows
        self._fd = os.open(self.workspace, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        self._sessions = {}
        self._implementation_closed = False
        self._offers = {}
        self._used = set()
        self._implementation_manifest_sha256 = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def close(self):
        if self._fd is not None:
            os.close(self._fd)
            self._fd = None
        self._offers.clear()
        self._sessions.clear()
        self._used.clear()

    def _verify_workspace(self, session):
        if self._fd is None or session.workspace != self.workspace:
            raise ValueError("handoff workspace binding differs")
        identity = _identity(os.fstat(self._fd))
        if _identity(self.workspace.lstat()) != identity:
            raise ValueError("handoff workspace identity changed")
        fd = session._fds.get("workspace")
        if fd is not None and _identity(os.fstat(fd)) != identity:
            raise ValueError("handoff session workspace differs")

    def _attach(self, session):
        self._verify_workspace(session)
        if session.role in self._sessions or (session.role == "review" and not self._implementation_closed):
            raise ValueError("handoff role ownership or chronology differs")
        self._sessions[session.role] = session.session_id

    def _check_role(self, session, role):
        if session.role != role or self._sessions.get(role) != session.session_id:
            raise ValueError("handoff role binding differs")

    def _capture(self, session):
        self._check_role(session, "implementation")
        self._verify_workspace(session)
        receipt = session._final_result
        offers = {}
        if receipt["complete"]:
            for check in session._checks.values():
                if _SCRIPT_PATH.fullmatch(check.source_path) is None:
                    continue
                definition = PublicWitnessDefinition(
                    self.scope, check.source_path, check.script, check.expected, check.mode,
                    check.script_sha256, check.expected_sha256,
                )
                if self._allows(definition) is True:
                    offers[uuid.uuid4().hex] = (check.check_id, definition)
        self._offers = offers
        self._implementation_manifest_sha256 = receipt["manifest_sha256"]
        self._implementation_closed = True


class HandoffValidationMixin:
    """Keep the original local client, registry and validation manifest semantics."""

    def __init__(self, *args, handoff: HandoffCoordinator, **kwargs):
        super().__init__(*args, **kwargs)
        self.handoff = handoff
        self._handoff_client_installed = False
        self._handoff_events = []
        self._claimed_contexts = 0
        self._claimed_attempts = 0

    def start(self):
        self.handoff._attach(self)
        super().start()
        try:
            self.handoff._verify_workspace(self)
            _write_at(self._fds["queue"], _CLIENT_NAME, _CLIENT, mode=0o444)
            self._handoff_client_installed = True
        except Exception:
            self.finalize()
            super().cleanup_workspace()
            raise
        return self

    def _helper_intact(self):
        if not super()._helper_intact():
            return False
        return (not self._handoff_client_installed
                or _read_at(self._fds["queue"], _CLIENT_NAME, len(_CLIENT)) == _CLIENT)

    def _eligible(self, definition):
        return all(_redact(text, self.secret_filter) == text
                   for text in (definition.source_path, definition.script.decode(), definition.expected))

    def _handle(self, path):
        if not _REQUEST_ID.fullmatch(path.name):
            return super()._handle(path)
        try:
            request = json.loads(_read_at(self._fds["requests"], path.name, MAX_REQUEST_BYTES))
        except (OSError, ValueError, RecursionError):
            return super()._handle(path)
        operation = request.get("operation") if type(request) is dict else None
        if type(operation) is not str or operation not in _ACTIONS:
            return super()._handle(path)

        response = {"ok": False, "status": "handoff_unavailable", "request_id": path.stem}
        try:
            self.handoff._check_role(self, "review")
            if request.get("request_id") != path.stem or request.get("session_id") != self.session_id:
                raise ValueError("handoff request identity differs")
            try:
                self.handoff._verify_workspace(self)
            except Exception as exc:
                self._issues.append("handoff_workspace_integrity_failure:" + type(exc).__name__)
                raise
            try:
                if not self._handoff_client_installed or not self._helper_intact():
                    raise ValueError("handoff helper integrity changed")
            except Exception as exc:
                self._issues.append("handoff_helper_integrity_failure:" + type(exc).__name__)
                raise
            content = self._handoff_action(operation, request)
            response = {"ok": True, "complete": True, "request_id": path.stem, **content}
        except (OSError, ValueError, KeyError, RecursionError) as exc:
            self._handoff_events.append({"request_id": path.stem, "operation": operation,
                                         "status": "unavailable", "reason_type": type(exc).__name__})
        encoded = _json(response)
        _write_at(self._fds["responses"], path.name, encoded)
        self._handoff_events.append({"request_id": path.stem, "operation": operation,
                                     "response_written": True, "response_status": response["status"],
                                     "response_sha256": _sha(encoded), "response_bytes": len(encoded)})

    def _handoff_action(self, operation, request):
        fields = {"operation", "request_id", "session_id"}
        if operation != "handoff-list":
            fields.add("handle")
        if operation == "handoff-import":
            fields.update(("check_id", "qualified", "ledger"))
        if set(request) != fields:
            raise ValueError("handoff request shape differs")
        if operation == "handoff-list":
            offers = [{"handle": handle, **definition.descriptor()}
                      for handle, (_, definition) in self.handoff._offers.items() if self._eligible(definition)]
            self._handoff_events.append({"request_id": request["request_id"], "operation": operation,
                                         "offers": offers})
            return {"status": "handoff_listed", "offers": offers}

        handle = request["handle"]
        if type(handle) is not str or not re.fullmatch(r"[0-9a-f]{32}", handle):
            raise ValueError("handoff handle shape differs")
        producer_check_id, definition = self.handoff._offers[handle]
        if not self._eligible(definition):
            raise ValueError("handoff definition unavailable")
        event = {"request_id": request["request_id"], "operation": operation,
                 "handle": handle, **definition.descriptor()}
        if operation == "handoff-get":
            self._handoff_events.append(event)
            return {"status": "handoff_read", "definition": {
                **definition.descriptor(), "script": definition.script.decode(), "expected": definition.expected,
            }}

        check_id = request["check_id"]
        if (type(check_id) is not str or not _ID.fullmatch(check_id)
                or check_id == producer_check_id or check_id in self._checks):
            raise ValueError("fresh local check identity required")
        ledger = request["ledger"]
        if request["qualified"] is not True or type(ledger) is not dict or set(ledger) != {"new_contexts", "case_attempts", "basis"}:
            raise ValueError("an explicit review classification is required")
        contexts, attempts, basis = ledger["new_contexts"], ledger["case_attempts"], ledger["basis"]
        if (type(contexts) is not int or contexts < 0 or type(attempts) is not int or attempts < 1
                or type(basis) is not str or not basis.strip() or len(basis.encode()) > 4096
                or _redact(basis, self.secret_filter) != basis):
            raise ValueError("review classification shape differs")
        self._handoff_events.append({**event, "review_check_id": check_id, "role_classification": ledger,
                                     "classification_semantically_verified": False})
        if contexts < self._claimed_contexts or attempts <= self._claimed_attempts:
            raise ValueError("declared cumulative classification cannot reset")
        self._claimed_contexts, self._claimed_attempts = contexts, attempts
        if contexts > 2 or attempts > 4 or handle in self.handoff._used:
            raise ValueError("handoff unavailable under the declared classification or prior use")
        check = self._import_definition(definition, check_id)
        self.handoff._used.add(handle)
        try:
            result = self._execute(check)
        except Exception as exc:
            self._issues.append("handoff_execution_failure:" + type(exc).__name__)
            raise
        self._handoff_events.append({**event, "review_check_id": check_id,
                                     "registration_sequence": check.registration_sequence,
                                     "registration_snapshot": check.registration_snapshot,
                                     "registered_run": result["run"]})
        return {**result, "local_run_status": result["status"], "status": "handoff_imported"}

    def _import_definition(self, definition, check_id):
        match = _SCRIPT_PATH.fullmatch(definition.source_path)
        filename = match.group(1)
        fd = self._fds["checks"]
        try:
            _write_at(fd, filename, definition.script, mode=0o444)
        except FileExistsError:
            raise
        except OSError as exc:
            self._issues.append("handoff_staging_failure:" + type(exc).__name__)
            raise

        def read_exact(directory_fd, parts, limit):
            if (directory_fd != self._fds["workspace"] or tuple(parts) != (QUEUE_NAME, "checks", filename)
                    or _read_at(fd, filename, limit) != definition.script):
                raise ValueError("staged handoff definition differs")
            return definition.script

        # Reuse registration and its original evidence shape. This request is
        # already bound to immutable bytes and a separately checked logical path.
        register = ValidationSession._register
        register_exact = FunctionType(register.__code__, {**register.__globals__, "_read_beneath": read_exact})
        try:
            return register_exact(self, {"check_id": check_id, "script": definition.source_path,
                                         "expected": definition.expected, "mode": definition.mode})
        except Exception as exc:
            self._issues.append("handoff_registration_failure:" + type(exc).__name__)
            raise

    def cleanup_workspace(self):
        result = super().cleanup_workspace()
        if self.role == "implementation":
            self.handoff._capture(self)
        receipt = {"schema": "personal-memory/validation-handoff/v1", "role": self.role,
                   "session_id": self.session_id, "scope": vars(self.handoff.scope),
                   "workspace_lifetime_id": self.handoff.workspace_lifetime_id,
                   "implementation_manifest_sha256": self.handoff._implementation_manifest_sha256,
                   "local_validation_manifest_sha256": self._final_result["manifest_sha256"],
                   "events": self._handoff_events, "semantic_classification_verified": False,
                   "provider_delivery_verified": False}
        _write(self.evidence_root / "handoff-receipt.json", _json(receipt))
        if self.role == "review":
            self.handoff.close()
        return result


class HandoffValidationSession(HandoffValidationMixin, ValidationSession):
    """Validation entry point for a host with public handoff enabled."""
