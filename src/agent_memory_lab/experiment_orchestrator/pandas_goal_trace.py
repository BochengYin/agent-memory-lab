"""Bounded public-tool evidence for the opt-in Pandas goal calibration.

The Codex adapter identifies tools in ``item.started/updated/completed`` JSONL
items (see implementations/agents/codex/agent.py). This projection admits only
command_execution's command/aggregated_output/exit_code/status and file_change's
changes[path,kind]/status. Unknown fields, reasoning, messages, process stderr,
provider identities and evaluator output are never persisted. The observer sees
only the solver process transport; it cannot see the private evaluator transport.

This is diagnostic evidence, not trusted execution feedback. In particular a
command mentioning pytest is not proof that a test passed.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
from collections import Counter
from pathlib import Path

from agent_memory_lab.interfaces.coding_agent import CodingAgent, CodingTaskSession
from agent_memory_lab.interfaces.execution_environment import (
    AgentProcessDeadlineExceeded,
    AgentProcessOutputLimitExceeded,
)
from agent_memory_lab.interfaces.transport import AgentProcessTransport
from agent_memory_lab.run_records.secret_filtering import RejectingExactValueRunRecordSecretFilter

_SCHEMA = "agent-memory-lab.pandas-public-tool-trace/v1"
_ITEM_EVENTS = frozenset(("item.started", "item.updated", "item.completed"))
_TOOL_TYPES = frozenset(("command_execution", "file_change"))
_STATUSES = frozenset(("in_progress", "completed", "failed", "declined"))
_CHANGE_KINDS = frozenset(("add", "delete", "update"))
_MAX_LINE_BYTES = 1024 * 1024
_ENVELOPE_RESERVE_BYTES = 4096


def _json_bytes(value: object) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate object field")
        result[key] = value
    return result


def _reject_constant(_value):
    raise ValueError("non-finite JSON value")


class GoalTraceRecorder:
    """A run-owned, explicitly bound sink outside the agent's mounted workspace."""

    def __init__(self, work_root: Path, *, max_turns: int = 6,
                 max_records_per_turn: int = 256, max_turn_bytes: int = 1024 * 1024,
                 max_field_bytes: int = 16 * 1024):
        for value in (max_turns, max_records_per_turn, max_turn_bytes, max_field_bytes):
            if type(value) is not int or value <= 0:
                raise ValueError("trace limits must be positive integers")
        if max_turn_bytes <= _ENVELOPE_RESERVE_BYTES:
            raise ValueError("trace byte limit must exceed its reserved envelope")
        self.work_root = Path(work_root)
        self.max_turns = max_turns
        self.max_records_per_turn = max_records_per_turn
        self.max_turn_bytes = max_turn_bytes
        self.max_field_bytes = max_field_bytes
        self._secret_filter = None
        self._turns: dict[int, dict] = {}
        self._current: int | None = None
        self._failures: Counter = Counter()

    def bind_secret_filter(self, secret_filter: RejectingExactValueRunRecordSecretFilter) -> None:
        if not isinstance(secret_filter, RejectingExactValueRunRecordSecretFilter):
            raise TypeError("trace requires the run's rejecting secret filter")
        if self._secret_filter is not None and self._secret_filter is not secret_filter:
            raise ValueError("trace secret filter cannot be rebound to a different run")
        self._secret_filter = secret_filter

    def begin_turn(self, turn_number: int) -> None:
        if self._secret_filter is None:
            raise RuntimeError("trace secret filter must be bound before use")
        if type(turn_number) is not int or not 1 <= turn_number <= self.max_turns:
            raise ValueError("turn number is outside the frozen trace limit")
        if turn_number in self._turns or turn_number != len(self._turns) + 1:
            raise ValueError("trace turns must be new consecutive turn numbers")
        self.work_root.mkdir(parents=True, exist_ok=True, mode=0o700)
        if self.work_root.is_symlink():
            raise ValueError("trace root must not be a symlink")
        if self._path(turn_number).exists():
            raise ValueError("trace turn artifact already exists")
        self._current = turn_number
        self._turns[turn_number] = {
            "schema_version": _SCHEMA, "turn_number": turn_number, "records": [],
            "omissions": {}, "process_count": 0, "partial_process_count": 0,
            "limits": {"max_records": self.max_records_per_turn,
                       "max_turn_bytes": self.max_turn_bytes,
                       "max_field_bytes": self.max_field_bytes},
        }
        self._persist()

    @property
    def records(self) -> tuple[dict, ...]:
        """Return defensive copies of this turn's admitted public tool records."""
        if self._current is None:
            return ()
        return tuple(json.loads(json.dumps(self._turns[self._current]["records"])))

    def observe_process_failure(self, result) -> None:
        """Retain bounded, secret-checked CLI error events; never stderr/reasoning."""
        if result.exit_code == 0 or self._secret_filter is None or self._current is None:
            return
        messages = []
        for line in io.StringIO(result.stdout):
            if len(line.encode()) > _MAX_LINE_BYTES:
                continue
            try:
                event = json.loads(line, object_pairs_hook=_unique_object)
                if not isinstance(event, dict):
                    continue
                if event.get("type") == "error":
                    payload = event
                elif event.get("type") == "turn.failed":
                    payload = event.get("error", {})
                elif event.get("type") == "item.completed" and event.get("item", {}).get("type") == "error":
                    payload = event["item"]
                else:
                    continue
                with self._secret_filter.candidate_evidence_seal():
                    self._secret_filter.reject_bytes(line.encode())
                    self._secret_filter.reject_bytes(_json_bytes(event))
                    message = payload.get("message")
                    if isinstance(message, str) and len(messages) < 8:
                        messages.append(message[:1024])
            except Exception:
                continue
        path = self.work_root / f"turn-{self._current:02d}.cli-failure.json"
        if not path.exists():
            path.write_bytes(_json_bytes({"exit_code": result.exit_code, "errors": messages}))

    def observe_stdout(self, stdout: str, *, partial: bool = False) -> None:
        """Consume transient stdout; observation failures never change solver semantics."""
        if self._secret_filter is None or self._current is None:
            # Deliberately retain no unfiltered input, even in memory.
            self._failures["recorder_unbound"] += 1
            return
        state = self._turns[self._current]
        state["process_count"] += 1
        state["partial_process_count"] += int(partial)
        try:
            # StringIO avoids making another unbounded list of all JSONL lines.
            for line_number, line in enumerate(io.StringIO(stdout), 1):
                if not line.strip():
                    continue
                if len(line.encode("utf-8")) > _MAX_LINE_BYTES:
                    self._omit("oversized_event")
                    continue
                try:
                    event = json.loads(line, object_pairs_hook=_unique_object,
                                       parse_constant=_reject_constant)
                except (ValueError, TypeError, RecursionError):
                    self._omit("malformed_event")
                    continue
                if not isinstance(event, dict) or event.get("type") not in _ITEM_EVENTS:
                    continue
                item = event.get("item")
                if not isinstance(item, dict) or item.get("type") not in _TOOL_TYPES:
                    continue
                # Inspect the entire entry *before* projection or truncation,
                # including ignored fields and decoded JSON escape sequences.
                try:
                    with self._secret_filter.candidate_evidence_seal():
                        self._secret_filter.reject_bytes(line.encode("utf-8"))
                        self._secret_filter.reject_bytes(_json_bytes(event))
                        record = self._project(event, line_number, state["process_count"])
                        if record is not None:
                            self._admit(record)
                except Exception:
                    # Never save an exception message: custom filters may echo input.
                    self._omit("entry_rejected")
        except Exception:
            self._omit("observation_failed")
        self._persist()

    def _project(self, event: dict, line_number: int, process_number: int) -> dict | None:
        item = event["item"]
        record = {"event": event["type"], "kind": item["type"],
                  "source_line": line_number, "process_number": process_number}
        if item.get("status") in _STATUSES:
            record["status"] = item["status"]
        if item["type"] == "command_execution":
            for name in ("command", "aggregated_output"):
                if name in item:
                    if type(item[name]) is not str:
                        self._omit("tool_schema_invalid")
                        return None
                    record[name] = self._text(item[name])
            if "exit_code" in item:
                if item["exit_code"] is not None and type(item["exit_code"]) is not int:
                    self._omit("tool_schema_invalid")
                    return None
                record["exit_code"] = item["exit_code"]
            if "command" not in record and "aggregated_output" not in record:
                self._omit("tool_payload_unavailable")
                return None
        else:
            changes = item.get("changes")
            if type(changes) is not list:
                self._omit("tool_schema_invalid")
                return None
            if len(changes) > 128:
                self._omit("change_count_limit")
                return None
            projected = []
            for change in changes:
                if (not isinstance(change, dict) or type(change.get("path")) is not str
                        or change.get("kind") not in _CHANGE_KINDS):
                    self._omit("tool_schema_invalid")
                    return None
                projected.append({"path": self._text(change["path"]), "kind": change["kind"]})
            record["changes"] = projected
        return record

    def _text(self, text: str) -> dict:
        raw = text.encode("utf-8")
        retained = raw[:self.max_field_bytes].decode("utf-8", errors="ignore")
        return {"text": retained, "sha256": hashlib.sha256(raw).hexdigest(),
                "original_bytes": len(raw), "retained_bytes": len(retained.encode("utf-8")),
                "truncated": len(raw) > self.max_field_bytes}

    def _admit(self, record: dict) -> None:
        state = self._turns[self._current]
        if len(state["records"]) >= self.max_records_per_turn:
            self._omit("record_count_limit")
            return
        encoded_size = sum(len(_json_bytes(value)) for value in state["records"])
        if encoded_size + len(_json_bytes(record)) > self.max_turn_bytes - _ENVELOPE_RESERVE_BYTES:
            self._omit("turn_byte_limit")
            return
        state["records"].append(record)

    def _omit(self, reason: str) -> None:
        omissions = self._turns[self._current]["omissions"]
        omissions[reason] = omissions.get(reason, 0) + 1

    def _path(self, turn: int) -> Path:
        return self.work_root / f"turn-{turn:02d}.public-tools.json"

    def _persist(self) -> None:
        path = self._path(self._current)
        temporary = path.with_suffix(".tmp")
        created = False
        try:
            with self._secret_filter.candidate_evidence_seal():
                content = _json_bytes(self._turns[self._current])
                if len(content) > self.max_turn_bytes:
                    raise ValueError("trace byte limit exceeded")
                self._secret_filter.reject_bytes(content)
                fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                created = True
                with os.fdopen(fd, "wb") as stream:
                    stream.write(content)
                os.replace(temporary, path)
        except Exception:
            # No exception text or raw content escapes this diagnostic observer.
            self._failures["persistence_failed"] += 1
            try:
                if created:
                    temporary.unlink(missing_ok=True)
            except OSError:
                pass

    def metadata(self) -> dict:
        """Payload-free summary; text lives only in the private per-turn files."""
        turns = []
        for turn, state in self._turns.items():
            path = self._path(turn)
            try:
                content = path.read_bytes() if path.is_file() else None
            except OSError:
                content = None
                self._failures["metadata_read_failed"] += 1
            expected = _json_bytes(state)
            def without_text(value):
                if isinstance(value, dict):
                    return {k: without_text(v) for k, v in value.items() if k != "text"}
                if isinstance(value, list):
                    return [without_text(v) for v in value]
                return value
            turns.append({"turn_number": turn, "file_name": path.name,
                          "sha256": hashlib.sha256(content).hexdigest() if content is not None else None,
                          "bytes": len(content) if content is not None else 0,
                          "snapshot_persisted": content == expected,
                          "expected_sha256": hashlib.sha256(expected).hexdigest(),
                          "record_count": len(state["records"]),
                          "process_count": state["process_count"],
                          "partial_process_count": state["partial_process_count"],
                          "omissions": dict(state["omissions"]),
                          "records": without_text(state["records"])})
        return {"schema_version": _SCHEMA, "turns": turns, "failures": dict(self._failures)}


class GoalTraceAgent(CodingAgent):
    def __init__(self, delegate: CodingAgent, recorder: GoalTraceRecorder):
        self.delegate, self.recorder = delegate, recorder

    @property
    def capabilities(self):
        return self.delegate.capabilities

    @property
    def setup_renderer(self):
        return self.delegate.setup_renderer

    def start_coding_task_session(self, request):
        return _TraceSession(self.delegate.start_coding_task_session(request), self.recorder)


class _TraceSession(CodingTaskSession):
    def __init__(self, delegate, recorder):
        self.delegate, self.recorder = delegate, recorder

    @property
    def agent_session_id(self):
        return self.delegate.agent_session_id

    def run_agent_phase(self, request, transport):
        return self.delegate.run_agent_phase(request, _TraceTransport(transport, self.recorder))

    def finalize(self, request, transport):
        return self.delegate.finalize(request, transport)


class _TraceTransport(AgentProcessTransport):
    def __init__(self, delegate, recorder):
        self.delegate, self.recorder = delegate, recorder

    @property
    def model_request_limit_exhausted(self):
        return self.delegate.model_request_limit_exhausted

    def execute_agent_process(self, request):
        try:
            result = self.delegate.execute_agent_process(request)
        except (AgentProcessDeadlineExceeded, AgentProcessOutputLimitExceeded) as error:
            self.recorder.observe_stdout(error.partial_stdout, partial=True)
            raise
        self.recorder.observe_stdout(result.stdout)
        self.recorder.observe_process_failure(result)
        return result
