"""Transport facts and opt-in sanitized native errors, never evaluator content."""

from __future__ import annotations

import io
import hashlib
import json
from contextlib import nullcontext
from datetime import datetime, timezone
import os
from pathlib import Path, PurePosixPath
import tempfile
import time
import traceback
import uuid

from agent_memory_lab.interfaces.coding_agent import CodingAgent, CodingTaskSession
from agent_memory_lab.interfaces.transport import AgentProcessTransport
from agent_memory_lab.models.agent import AgentPhaseRequest, AgentProcessRequest, StartCodingTaskSessionRequest
from agent_memory_lab.run_records.secret_filtering import RejectingExactValueRunRecordSecretFilter


def _bind_run_filter(owner, secret_filter):
    if type(secret_filter) is not RejectingExactValueRunRecordSecretFilter:
        raise TypeError("diagnostics require the run's exact credential registry")
    previous = getattr(owner, "_secret_filter", None)
    if previous is not None and previous is not secret_filter:
        raise ValueError("diagnostics cannot be rebound to another run")
    owner._secret_filter = secret_filter


# Exact rust-v0.159.1 exec_events.rs ThreadItemDetails/status enums.
# Source SHA256 dafa872d7e86a099e56e28a329dcb9c03db90ed768c3b88cca8c91d46dc1d0e5.
MAX_CODEX_ITEM_LINES = 20_000
MAX_CODEX_ITEM_LINE_BYTES = 1_048_576
MAX_CODEX_ITEM_COUNT = 1_000_000
_CODEX_ITEM_TYPES = ("agent_message", "reasoning", "command_execution", "file_change",
    "mcp_tool_call", "collab_tool_call", "web_search", "todo_list", "error")
_CODEX_ITEM_STATUSES = {
    "command_execution": ("in_progress", "completed", "failed", "declined"),
    "file_change": ("in_progress", "completed", "failed"),
    "mcp_tool_call": ("in_progress", "completed", "failed"),
    "collab_tool_call": ("in_progress", "completed", "failed"),
}
_CODEX_TOP_EVENTS = frozenset(("thread.started", "turn.started", "turn.completed",
    "turn.failed", "item.started", "item.updated", "item.completed", "error"))


def _codex_item_observation_flag(value):
    if value is not True and value is not False and value is not None:
        raise TypeError("observe_codex_items must be bool or None")
    return value is True


def _codex_unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON field")
        result[key] = value
    return result


def _codex_nonfinite(_value):
    raise ValueError("nonfinite JSON")


def _codex_completed_item_counts(stdout):
    """Bounded event occurrences only; never retain IDs or item payload fields.

    File entry counts are array lengths, not validated paths or unique files.
    This is deliberately not a full item-schema validator or completion signal.
    """
    counters = dict.fromkeys(("completed_item_events", "malformed_lines",
        "malformed_completed_items", "oversize_lines", "unknown_event_types",
        "unknown_completed_item_types", "unknown_statuses"), 0)
    items = dict.fromkeys(_CODEX_ITEM_TYPES, 0)
    statuses = {kind: dict.fromkeys((*values, "unknown"), 0)
                for kind, values in _CODEX_ITEM_STATUSES.items()}
    exits = dict.fromkeys(("zero", "nonzero", "unknown"), 0)
    entries = {"count": 0}
    lines_examined, scan_truncated, saturated = 0, False, False

    def count(mapping, key, amount=1):
        nonlocal saturated
        value = mapping[key] + amount
        saturated |= value > MAX_CODEX_ITEM_COUNT
        mapping[key] = min(value, MAX_CODEX_ITEM_COUNT)

    for index, line in enumerate(io.StringIO(stdout)):
        if index >= MAX_CODEX_ITEM_LINES:
            scan_truncated = True
            break
        lines_examined += 1
        line = line.rstrip("\r\n")
        if (len(line) > MAX_CODEX_ITEM_LINE_BYTES
                or len(line.encode()) > MAX_CODEX_ITEM_LINE_BYTES):
            count(counters, "oversize_lines")
            continue
        if not line.strip():
            continue
        try:
            event = json.loads(line, object_pairs_hook=_codex_unique_object,
                               parse_constant=_codex_nonfinite)
        except (ValueError, TypeError, RecursionError):
            count(counters, "malformed_lines")
            continue
        if type(event) is not dict or type(event.get("type")) is not str:
            count(counters, "malformed_lines")
            continue
        kind = event["type"]
        if kind != "item.completed":
            if kind not in _CODEX_TOP_EVENTS:
                count(counters, "unknown_event_types")
            continue
        count(counters, "completed_item_events")
        item = event.get("item")
        if type(item) is not dict or type(item.get("type")) is not str:
            count(counters, "malformed_completed_items")
            continue
        item_type = item["type"]
        if item_type not in items:
            count(counters, "unknown_completed_item_types")
            continue
        count(items, item_type)
        malformed = type(item.get("id")) is not str or not item["id"]
        if item_type in statuses:
            status = item.get("status")
            if type(status) is str and status in _CODEX_ITEM_STATUSES[item_type]:
                count(statuses[item_type], status)
            else:
                count(statuses[item_type], "unknown")
                count(counters, "unknown_statuses")
                malformed |= type(status) is not str
        if item_type == "command_execution":
            code = item.get("exit_code")
            if type(code) is int and -(2**31) <= code < 2**31:
                count(exits, "zero" if code == 0 else "nonzero")
            else:
                count(exits, "unknown")
                malformed |= code is not None
        if item_type == "file_change":
            changes = item.get("changes")
            if type(changes) is list:
                count(entries, "count", len(changes))
            else:
                malformed = True
        if malformed:
            count(counters, "malformed_completed_items")
    return {"schema": "rsi-memory-v1.codex-completed-item-counts/v1", "status": "observed",
        "scope": "Retained stdout event occurrences only; not unique tools/files or exhaustive filesystem writes, edit correctness, persistence, completion or failure evidence.",
        "schema_source_sha256": "dafa872d7e86a099e56e28a329dcb9c03db90ed768c3b88cca8c91d46dc1d0e5",
        "counters": counters, "items_by_type": items, "statuses_by_type": statuses,
        "command_exits": exits, "file_change_items": items["file_change"],
        "file_change_entries": entries["count"], "lines_examined": lines_examined,
        "scan_truncated": scan_truncated, "count_saturated": saturated,
        "bounds": {"lines": MAX_CODEX_ITEM_LINES, "line_bytes": MAX_CODEX_ITEM_LINE_BYTES,
                   "counter_value": MAX_CODEX_ITEM_COUNT}}


def classify_process_output(stdout: str, stderr: str, *, observe_codex_items=False) -> dict:
    """Release counts and fixed categories; retain no output or exception text."""
    observe_codex_items = _codex_item_observation_flag(observe_codex_items)
    text = (stdout + "\n" + stderr).lower()
    patterns = {
        "cli_option_rejected": ("unexpected argument", "unrecognized argument", "unknown option"),
        "model_unavailable": ("model is not supported", "model does not exist", "model not found"),
        "authentication_failed": ("refresh token", "unauthorized", "authentication failed", "401 unauthorized"),
        "provider_quota": ("usage limit", "usage_limit", "quota exceeded", "hit your limit"),
        "permission_denied": ("permission denied", "operation not permitted"),
        "connection_failed": ("connection refused", "failed to connect", "connection reset"),
        "cli_configuration_rejected": ("error loading config", "error parsing config", "invalid configuration"),
    }
    event_counts = {}
    allowed = {"thread.started", "turn.started", "turn.completed", "turn.failed", "error"}
    for line in stdout.splitlines():
        if len(line) > 1_048_576:
            continue
        try:
            event = json.loads(line)
        except (ValueError, TypeError):
            continue
        if (isinstance(event, dict) and isinstance(event.get("type"), str)
                and event["type"] in allowed):
            kind = event["type"]
            event_counts[kind] = event_counts.get(kind, 0) + 1
    facts = {"stdout_bytes": len(stdout.encode()), "stderr_bytes": len(stderr.encode()),
            "failure_categories": sorted(k for k, values in patterns.items()
                                         if any(value in text for value in values)),
            "event_counts": event_counts}
    if observe_codex_items:
        try:
            facts["codex_completed_items"] = _codex_completed_item_counts(stdout)
        except Exception:
            facts["codex_completed_items"] = {"schema": "rsi-memory-v1.codex-completed-item-counts/v1",
                "status": "unavailable", "reason": "counter_observation_failed"}
    return facts


class DiagnosticAgent(CodingAgent):
    def __init__(self, delegate: CodingAgent, output: Path, *, observe_codex_items=False,
            observe_codex_public_argument=False, observe_public_checker_challenges=False,
            observe_claude_review_workflow=False, observe_codex_low_review_workflow=False, observe_codex_medium_sequence_workflow=False):
        self.delegate, self.output = delegate, output
        self._observe_codex_items = _codex_item_observation_flag(observe_codex_items)
        self._observe_codex_public_argument = _codex_public_argument_observation_flag(observe_codex_public_argument)
        self._observe_public_checker_challenges = _codex_public_argument_observation_flag(observe_public_checker_challenges)
        self._observe_claude_review_workflow = _claude_review_observation_flag(observe_claude_review_workflow)
        if type(observe_codex_low_review_workflow) is not bool:
            raise TypeError("observe_codex_low_review_workflow must be bool")
        self._observe_codex_low_review_workflow = observe_codex_low_review_workflow
        if type(observe_codex_medium_sequence_workflow) is not bool:
            raise TypeError("observe_codex_medium_sequence_workflow must be bool")
        self._observe_codex_medium_sequence_workflow=observe_codex_medium_sequence_workflow
        self._secret_filter = None

    def bind_secret_filter(self, secret_filter):
        _bind_run_filter(self, secret_filter)

    @property
    def capabilities(self):
        return self.delegate.capabilities

    @property
    def setup_renderer(self):
        return self.delegate.setup_renderer

    def start_coding_task_session(self, request):
        child = self.delegate.start_coding_task_session(request)
        context = {}
        if self._observe_codex_medium_sequence_workflow and type(request) is StartCodingTaskSessionRequest:
            try:
                context = {"run_id": request.benchmark_run_id,
                    "scenario_id": request.scenario_id,
                    "coding_task_id": request.coding_task_id, "task_position": request.task_position,
                    "agent_session_id": child.agent_session_id}
            except Exception:
                context = {"status": "identity_unavailable"}
        return _DiagnosticSession(child, self.output,
            secret_filter=self._secret_filter,
            diagnostic_context=context,
            observe_codex_items=self._observe_codex_items,
            observe_codex_public_argument=self._observe_codex_public_argument,
            observe_public_checker_challenges=self._observe_public_checker_challenges,
            observe_claude_review_workflow=self._observe_claude_review_workflow,
            observe_codex_low_review_workflow=self._observe_codex_low_review_workflow, observe_codex_medium_sequence_workflow=self._observe_codex_medium_sequence_workflow)


class _DiagnosticSession(CodingTaskSession):
    def __init__(self, delegate, output, *, observe_codex_items=False, observe_codex_public_argument=False,
            observe_public_checker_challenges=False, observe_claude_review_workflow=False, observe_codex_low_review_workflow=False, observe_codex_medium_sequence_workflow=False,
            secret_filter=None, diagnostic_context=None):
        self.delegate, self.output = delegate, output
        self._secret_filter, self._diagnostic_context = secret_filter, diagnostic_context or {}
        self._observe_codex_items = _codex_item_observation_flag(observe_codex_items)
        self._observe_codex_public_argument = _codex_public_argument_observation_flag(observe_codex_public_argument)
        self._observe_public_checker_challenges = _codex_public_argument_observation_flag(observe_public_checker_challenges)
        self._observe_claude_review_workflow = _claude_review_observation_flag(observe_claude_review_workflow)
        if type(observe_codex_low_review_workflow) is not bool:
            raise TypeError("observe_codex_low_review_workflow must be bool")
        self._observe_codex_low_review_workflow = observe_codex_low_review_workflow
        if type(observe_codex_medium_sequence_workflow) is not bool:
            raise TypeError("observe_codex_medium_sequence_workflow must be bool")
        self._observe_codex_medium_sequence_workflow=observe_codex_medium_sequence_workflow
        self.public_checker_records = []
        self.records = []
        self.recording_state = {"failed": False}

    @property
    def agent_session_id(self):
        return self.delegate.agent_session_id

    def run_agent_phase(self, request, transport):
        context = dict(self._diagnostic_context)
        sensitive_texts = ()
        if self._observe_codex_medium_sequence_workflow and type(request) is AgentPhaseRequest:
            context["attempt_id"] = request.attempt_id
            sensitive_texts = (request.input_text,)
        return self.delegate.run_agent_phase(request, DiagnosticTransport(transport, self.output, self.records,
            secret_filter=self._secret_filter,
            diagnostic_context=context,
            sensitive_texts=sensitive_texts,
            recording_state=self.recording_state, observe_codex_items=self._observe_codex_items,
            observe_codex_public_argument=self._observe_codex_public_argument,
            observe_public_checker_challenges=self._observe_public_checker_challenges,
            public_checker_records=self.public_checker_records,
            observe_claude_review_workflow=self._observe_claude_review_workflow,
            observe_codex_low_review_workflow=self._observe_codex_low_review_workflow, observe_codex_medium_sequence_workflow=self._observe_codex_medium_sequence_workflow))

    def finalize(self, request, transport):
        return self.delegate.finalize(request, transport)


def _claude_public_native_argument(request):
    """Hash only the exact original-client first-session public input slot.

    This observes the CodingAgent -> trusted transport argument, not a provider
    wire prompt or compliance with the instruction. No raw input/argv is kept.
    """
    prefix = ("/usr/local/bin/claude", "--print", "--output-format", "stream-json",
        "--verbose", "--include-hook-events", "--permission-mode", "bypassPermissions",
        "--dangerously-skip-permissions", "--model", "claude-sonnet-4-5", "--session-id")
    if (type(request) is not AgentProcessRequest
            or request.working_directory != PurePosixPath(".")
            or request.environment != (("CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC", "1"),
                                      ("DISABLE_AUTOUPDATER", "1"))
            or request.arguments[:-3] != prefix or request.arguments[-2] != "--"):
        return None
    session_id = request.arguments[-3]
    try:
        parsed = uuid.UUID(session_id)
    except ValueError:
        return None
    if str(parsed) != session_id or parsed.version != 4:
        return None
    raw = request.arguments[-1].encode()
    return {"schema": "rsi-memory-v1.claude-public-native-argument/v1",
        "scope": "public_native_argument_not_provider_wire_prompt",
        "input_sha256": hashlib.sha256(raw).hexdigest(), "input_bytes": len(raw)}


def _with_claude_public_native_argument(row, request):
    facts = _claude_public_native_argument(request)
    if facts is not None:
        row["claude_public_native_argument"] = facts
    return row


def _codex_public_argument_observation_flag(value):
    if type(value) is not bool:
        raise TypeError("observe_codex_public_argument must be bool")
    return value


def _codex_public_native_argument(request):
    """Observe only the exact frozen public first-exec input slot, not wire text."""
    prefix = ("/usr/local/bin/codex", "--ask-for-approval", "never", "--sandbox", "workspace-write",
        "exec", "--json", "--ignore-user-config", "--skip-git-repo-check", "--model", "gpt-5.6-sol")
    if (type(request) is not AgentProcessRequest or request.working_directory != PurePosixPath(".")
            or request.environment != () or request.arguments[:-2] != prefix or request.arguments[-2] != "--"):
        return None
    raw = request.arguments[-1].encode()
    return {"schema": "rsi-memory-v1.codex-public-native-argument/v1",
        "scope": "public_native_argument_not_provider_wire_prompt",
        "input_sha256": hashlib.sha256(raw).hexdigest(), "input_bytes": len(raw)}


def _with_public_native_arguments(row, request, observe_codex_public_argument):
    row = _with_claude_public_native_argument(row, request)
    if observe_codex_public_argument:
        facts = _codex_public_native_argument(request)
        if facts is not None:
            row["codex_public_native_argument"] = facts
    return row


def _claude_review_observation_flag(value):
    if type(value) is not bool:
        raise TypeError("observe_claude_review_workflow must be bool")
    return value


def _with_claude_review_native(row, request, stdout, enabled):
    """Only the separately registered workflow opts into fresh-session metadata.

    The frozen src observer returns bounded hashes/counts, never message text.
    Observation failures remain unproven and cannot alter solver execution.
    """
    if not enabled:
        return row
    if _claude_public_native_argument(request) is None:
        row["claude_review_native"] = {"schema": "rsi-memory-v1.claude-review-native/v1",
            "status": "unproven", "error": "native_argument_invalid"}
        return row
    from agent_memory_lab.experiment_orchestrator.memory_probe_claude_review_workflow import (
        claude_review_native_observation,
    )
    from agent_memory_lab.interfaces.coding_agent import CodingAgentError
    try:
        facts = claude_review_native_observation(request.arguments, stdout)
    except (CodingAgentError, ValueError, TypeError, KeyError, UnicodeError, OverflowError, RecursionError):
        facts = {"schema": "rsi-memory-v1.claude-review-native/v1",
            "status": "unproven", "error": "native_observation_invalid"}
    row["claude_review_native"] = facts
    return row


def _with_codex_low_review_native(row, request, stdout, enabled):
    if not enabled:
        return row
    from agent_memory_lab.interfaces.coding_agent import CodingAgentError
    from agent_memory_lab.experiment_orchestrator.memory_probe_codex_low_review_workflow import codex_low_review_native_observation, codex_low_review_native_argument_observation
    try:
        row['codex_low_review_native']=codex_low_review_native_observation(request.arguments,stdout)
        row['codex_low_review_native_argument']=codex_low_review_native_argument_observation(request.arguments,layer='sdk')
    except (CodingAgentError,ValueError,TypeError,KeyError,UnicodeError,OverflowError,RecursionError):
        row['codex_low_review_native']={'schema':'rsi-memory-v1.codex-low-review-native/v1','status':'unproven','error':'native_observation_invalid'}
    return row


def _with_codex_medium_sequence_native(row,request,stdout,enabled):
    if not enabled:return row
    from agent_memory_lab.experiment_orchestrator import memory_probe_codex_medium_sequence_workflow as w
    capture=type(request.arguments) is tuple and request.arguments[5:7]==('exec','resume')
    key='codex_medium_sequence_capture_native' if capture else 'codex_medium_sequence_native'
    # A failed native stream must not erase the independently valid request
    # identity. In particular exit1 often has no completed-turn usage to parse.
    for field, observe, arguments in (
            (key + '_argument', w.codex_medium_sequence_capture_native_argument_observation if capture else w.codex_medium_sequence_native_argument_observation, (request.arguments,)),
            (key, w.codex_medium_sequence_capture_native_observation if capture else w.codex_medium_sequence_native_observation, (request.arguments, stdout))):
        try:
            row[field] = observe(*arguments, **({'layer': 'sdk'} if field.endswith('_argument') else {}))
        except Exception:
            row[field]={'schema':w.CAPTURE_OBSERVATION_SCHEMA if capture else w.NATIVE_OBSERVATION_SCHEMA,'status':'unproven','error':'native_observation_invalid'}
    return row


def _with_codex_terminal_errors(row, stdout, enabled):
    if not enabled or row.get("status") != "returned":
        return row
    from tools.rsi_memory_study.native_terminal_errors import SCHEMA, classify_terminal_events
    try:
        row["codex_terminal_errors"] = classify_terminal_events(stdout, exit_code=row["exit_code"])
    except Exception:
        row["codex_terminal_errors"] = {
            "schema": SCHEMA, "status": "unproven", "reason": "native_terminal_observation_invalid"}
    return row


class DiagnosticTransport(AgentProcessTransport):
    def __init__(self, delegate, output: Path, records: list, *, recording_state=None, observe_codex_items=False,
            observe_codex_public_argument=False, observe_public_checker_challenges=False,
            public_checker_records=None, observe_claude_review_workflow=False, observe_codex_low_review_workflow=False, observe_codex_medium_sequence_workflow=False,
            secret_filter=None, diagnostic_context=None, sensitive_texts=()):
        self.delegate, self.output, self.records = delegate, output, records
        self._secret_filter = None
        if secret_filter is not None:
            self.bind_secret_filter(secret_filter)
        self._diagnostic_context = diagnostic_context or {}
        self._sensitive_texts = sensitive_texts
        self.recording_state = recording_state if recording_state is not None else {"failed": False}
        self._observe_codex_items = _codex_item_observation_flag(observe_codex_items)
        self._observe_codex_public_argument = _codex_public_argument_observation_flag(observe_codex_public_argument)
        self._observe_public_checker_challenges = _codex_public_argument_observation_flag(observe_public_checker_challenges)
        self._observe_claude_review_workflow = _claude_review_observation_flag(observe_claude_review_workflow)
        if type(observe_codex_low_review_workflow) is not bool:
            raise TypeError("observe_codex_low_review_workflow must be bool")
        self._observe_codex_low_review_workflow = observe_codex_low_review_workflow
        if type(observe_codex_medium_sequence_workflow) is not bool:
            raise TypeError("observe_codex_medium_sequence_workflow must be bool")
        self._observe_codex_medium_sequence_workflow=observe_codex_medium_sequence_workflow
        self.public_checker_records = [] if public_checker_records is None else public_checker_records

    def bind_secret_filter(self, secret_filter):
        _bind_run_filter(self, secret_filter)

    @property
    def recording_failed(self):
        """An in-memory flag survives failed disk writes and later source phases."""
        return self.recording_state["failed"]

    @property
    def model_request_limit_exhausted(self):
        return self.delegate.model_request_limit_exhausted

    def _record(self, row):
        if row is not None:
            self.records.append(row)
        payload = {"schema": "rsi-memory-v1.transport-diagnostics/v1",
                   "recording_failed": self.recording_failed, "processes": self.records}
        if self.public_checker_records:
            payload["public_checker_batches"] = self.public_checker_records
        temporary = None
        seal = (self._secret_filter.candidate_evidence_seal()
                if self._secret_filter is not None else nullcontext())
        try:
            with seal:
                if self._secret_filter is not None:
                    def inspect(value):
                        if type(value) is str:
                            self._secret_filter.reject_bytes(value.encode())
                        elif type(value) is dict:
                            for key, item in value.items():
                                inspect(key)
                                inspect(item)
                        elif type(value) in (list, tuple):
                            for item in value:
                                inspect(item)
                    # Check decoded values as well: JSON escaping must not hide
                    # a newly registered/rotated secret in an earlier row.
                    inspect(payload)
                raw = (json.dumps(payload, indent=2, ensure_ascii=False) + "\n").encode()
                if self._secret_filter is not None:
                    self._secret_filter.reject_bytes(raw)
                self.output.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                if any(path.is_symlink() for path in (self.output, *self.output.parents)):
                    raise ValueError("diagnostic path must not traverse a symlink")
                fd, temporary = tempfile.mkstemp(dir=self.output.parent, prefix=self.output.name + ".", suffix=".tmp")
                with os.fdopen(fd, "wb") as stream:
                    stream.write(raw)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary, self.output)
                temporary = None
        finally:
            if temporary is not None:
                Path(temporary).unlink(missing_ok=True)

    def _observe(self, build_row):
        # Observation failure must neither replace an original transport error
        # nor turn a successful solver result into an adapter failure. Missing
        # diagnostics remain unknown; a later successful write retains the flag.
        try:
            self._record(build_row())
        except Exception:
            self.recording_state["failed"] = True

    def execute_agent_process(self, request):
        self.recording_state["calls"] = self.recording_state.get("calls", 0) + 1
        ordinal = self.recording_state["calls"]
        try:
            started, started_utc = time.monotonic(), datetime.now(timezone.utc).isoformat()
        except Exception:
            self.recording_state["failed"] = True
            started, started_utc = None, None
        def decorate(row, stdout, stderr="", error=None):
            if self._observe_codex_medium_sequence_workflow:
                from tools.rsi_memory_study.native_failure_details import SCHEMA, observe_native_failure, safe_text
                row.update(process_ordinal=ordinal, context=dict(self._diagnostic_context))
                row["legacy_failure_categories_scope"] = "Mixed stdout/stderr keyword signals; not a terminal cause."
                try:
                    ended = time.monotonic()
                    row["timing"] = {"started_at_utc": started_utc,
                        "finished_at_utc": datetime.now(timezone.utc).isoformat(),
                        "transport_call_started_monotonic": started,
                        "transport_call_finished_monotonic": ended,
                        "elapsed_seconds": max(0, ended - started) if started is not None else None,
                        "scope": "Host transport-call interval, not native PID or exact provider request timing."}
                except Exception:
                    self.recording_state["failed"] = True
                    row["timing"] = {"status": "unavailable"}
                # This is call order in the fixed two-role workflow, not an
                # inference from untrusted stdout or an arbitrary command.
                row["workflow_role_by_call_order"] = {1: "implementation", 2: "review", 3: "capture"}.get(ordinal, "unknown")
                try:
                    row["native_failure"] = observe_native_failure(stdout, stderr,
                        exit_code=row.get("exit_code", 1), secret_filter=self._secret_filter,
                        sensitive_texts=self._sensitive_texts)
                except Exception:
                    self.recording_state["failed"] = True
                    row["native_failure"] = {"schema": SCHEMA, "status": "unavailable",
                                             "reason": "native_failure_observation_failed"}
                if error is not None:
                    try:
                        message = safe_text(str(error), self._secret_filter, sensitive_texts=self._sensitive_texts)
                    except Exception:
                        message = {"status": "suppressed", "reason": "exception_message_unavailable"}
                    row["native_failure"]["transport_exception_message"] = message
                    row["native_failure"]["partial_streams"] = True
            row=_with_public_native_arguments(row,request,self._observe_codex_public_argument)
            row=_with_claude_review_native(row,request,stdout,self._observe_claude_review_workflow)
            row=_with_codex_low_review_native(row,request,stdout,self._observe_codex_low_review_workflow)
            row=_with_codex_terminal_errors(row,stdout,self._observe_codex_medium_sequence_workflow)
            return _with_codex_medium_sequence_native(row,request,stdout,self._observe_codex_medium_sequence_workflow)
        try:
            result=self.delegate.execute_agent_process(request)
        except Exception as error:
            def observe_error():
                partial_out, partial_err = getattr(error, "partial_stdout", ""), getattr(error, "partial_stderr", "")
                return decorate({"status":"transport_exception","exception_type":type(error).__name__,"frames":[{"file":Path(frame.f_code.co_filename).name,"function":frame.f_code.co_name,"line":line} for frame,line in list(traceback.walk_tb(error.__traceback__))[-12:]]},
                    partial_out if type(partial_out) is str else "", partial_err if type(partial_err) is str else "", error)
            self._observe(observe_error)
            raise
        self._observe(lambda:decorate({"status":"returned","exit_code":result.exit_code,**classify_process_output(result.stdout,result.stderr,observe_codex_items=self._observe_codex_items)},result.stdout,result.stderr))
        return result

    def execute_public_checker_challenges(self, request):
        """Observe the separately opted-in typed local port, outside native counts."""
        from dataclasses import asdict
        from agent_memory_lab.execution.public_checker_challenges import (
            PublicCheckerChallengeRequest, PublicCheckerChallengeResult,
        )
        if (not self._observe_public_checker_challenges
                or not self._observe_codex_items or not self._observe_codex_public_argument
                or type(request) is not PublicCheckerChallengeRequest
                or not callable(getattr(self.delegate, "execute_public_checker_challenges", None))):
            raise ValueError("public checker diagnostics require the finite typed opt-in")
        result = self.delegate.execute_public_checker_challenges(request)
        if type(result) is not PublicCheckerChallengeResult:
            raise TypeError("public checker diagnostics require the exact typed result")
        self.public_checker_records.append({"request": asdict(request), "receipt": result.as_dict()})
        # Reuse the same registry gate and atomic private write, without adding
        # a fake native-process row or bypassing rotation checks on older rows.
        self._observe(lambda: None)
        return result
