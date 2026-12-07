"""Opt-in, source-only public tool observations for later memory writers.

The existing Codex GoalTraceRecorder supplies the allowlist and exact-value
secret filtering. Only its public-tool stdout projection is used; its separate
CLI error-message collector is intentionally never called. No evaluator
transport, process stderr, reasoning, assistant messages or capture phase enters
this evidence. Tool output and exit codes remain observations, not test proof.
"""

from __future__ import annotations

from collections import Counter
import json
import os
from pathlib import Path
import re

from agent_memory_lab.experiment_orchestrator.memory_probe_protocol import ProbeTask
from agent_memory_lab.experiment_orchestrator.pandas_goal_trace import GoalTraceRecorder
from agent_memory_lab.interfaces.coding_agent import CodingAgent, CodingTaskSession
from agent_memory_lab.interfaces.execution_environment import (
    AgentProcessDeadlineExceeded, AgentProcessOutputLimitExceeded,
)
from agent_memory_lab.interfaces.transport import AgentProcessTransport
from agent_memory_lab.run_records.secret_filtering import RejectingExactValueRunRecordSecretFilter


class SourceTraceWrapper:
    """Callable backend agent wrapper; allocate a fresh instance for each source.

    The backend must call ``bind_secret_filter(secret_filter)`` with its own
    rejecting filter before applying this wrapper. ``agent_wrapper`` optionally
    composes a payload-free observer such as DiagnosticAgent. The currently
    supported native stdout protocol is Codex JSONL; Claude is rejected rather
    than silently reported as an empty tool history.
    """

    source_only = True

    def __init__(self, output: Path, *, source_task: ProbeTask, role: str,
                 agent_id: str = "codex", max_diagnostic_phases: int = 3,
                 max_records_per_phase: int = 128, max_phase_bytes: int = 256 * 1024,
                 max_field_bytes: int = 8 * 1024, agent_wrapper=None):
        if role != "source" or type(source_task) is not ProbeTask:
            raise ValueError("public tool tracing requires an explicit source task")
        if agent_id != "codex":
            raise ValueError("source trace currently supports only Codex JSONL")
        for name, value, minimum, maximum in (
            ("max_diagnostic_phases", max_diagnostic_phases, 1, 6),
            ("max_records_per_phase", max_records_per_phase, 1, 256),
            ("max_phase_bytes", max_phase_bytes, 4097, 1024 * 1024),
            ("max_field_bytes", max_field_bytes, 1, 16 * 1024),
        ):
            if type(value) is not int or not minimum <= value <= maximum:
                raise ValueError(f"{name} is outside the bounded source trace limits")
        self.output, self.source_task = Path(output), source_task
        self.agent_wrapper = agent_wrapper
        self.recorder = GoalTraceRecorder(self.output, max_turns=max_diagnostic_phases,
            max_records_per_turn=max_records_per_phase, max_turn_bytes=max_phase_bytes,
            max_field_bytes=max_field_bytes)
        self.limits = {"max_diagnostic_phases": max_diagnostic_phases,
            "max_records_per_phase": max_records_per_phase,
            "max_total_records": max_diagnostic_phases * max_records_per_phase,
            "max_phase_bytes": max_phase_bytes,
            "max_total_tool_file_bytes": max_diagnostic_phases * max_phase_bytes,
            "max_index_bytes": max_diagnostic_phases * max_phase_bytes + 64 * 1024,
            "max_field_bytes": max_field_bytes}
        self._secret_filter = None
        self._applied = False
        self._session_started = False
        self._phases = 0
        self._diagnostic_phases_seen = 0
        self._skipped = Counter()
        self._observation_failed = False
        self._source_identity = None

    def bind_secret_filter(self, secret_filter: RejectingExactValueRunRecordSecretFilter):
        self.recorder.bind_secret_filter(secret_filter)
        self._secret_filter = secret_filter

    def __call__(self, delegate: CodingAgent) -> CodingAgent:
        if self._secret_filter is None:
            raise RuntimeError("source trace must bind the run's exact secret filter first")
        if self._applied:
            raise ValueError("source trace wrapper cannot be reused across executions")
        self._applied = True
        if self.agent_wrapper is not None:
            delegate = self.agent_wrapper(delegate)
        return _SourceTraceAgent(delegate, self)

    def metadata(self) -> dict:
        return {"schema": "rsi-memory-v1.source-public-tools/v1",
            "role": "source", "agent_protocol": "codex_jsonl",
            "source_task": {"scenario_id": self.source_task.scenario_id,
                            "coding_task_id": self.source_task.coding_task_id},
            "source_identity": dict(self._source_identity) if self._source_identity is not None else None,
            "source_learning_episodes": int(self._diagnostic_phases_seen > 0),
            "diagnostic_phases_seen": self._diagnostic_phases_seen,
            "diagnostic_phases_observed": self._phases,
            "skipped_phases": dict(self._skipped),
            "limits": dict(self.limits), "observation_failed": self._observation_failed,
            "interpretation": "Untrusted public tool observations; command text, output and exit codes do not prove correctness or a causal correction.",
            "authoritative_test_results_collected": False,
            "capture_is_learning_episode": False,
            "trace": self.recorder.metadata()}

    def _persist_index(self):
        temporary = self.output / "source-trace-index.tmp"
        created = False
        try:
            with self._secret_filter.candidate_evidence_seal():
                content = (json.dumps(self.metadata(), ensure_ascii=False, sort_keys=True,
                                      separators=(",", ":")) + "\n").encode()
                # Metadata is independently bounded, including all projected
                # field hashes and counts, and contains no retained text.
                if len(content) > self.limits["max_index_bytes"]:
                    raise ValueError("source trace index exceeds its bound")
                self._secret_filter.reject_bytes(content)
                self.output.mkdir(parents=True, exist_ok=True, mode=0o700)
                if self.output.is_symlink():
                    raise ValueError("source trace root must not be a symlink")
                fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                created = True
                with os.fdopen(fd, "wb") as stream:
                    stream.write(content)
                os.replace(temporary, self.output / "source-trace-index.json")
        except Exception:
            self._observation_failed = True
            if created:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass

    def _observe(self, stdout: str, *, partial=False):
        try:
            self.recorder.observe_stdout(stdout, partial=partial)
        except Exception:
            self._observation_failed = True

    def _bind_identity(self, run_id, session):
        try:
            session_id = session.agent_session_id
            if not all(type(value) is str and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", value)
                       for value in (run_id, session_id)):
                raise ValueError("source trace identity must be exact bounded identifiers")
            self._source_identity = {"run_id": run_id, "agent_session_id": session_id}
        except Exception:
            # Observation failures must preserve the delegate session and never
            # stringify an invalid identity or persist an exception message.
            self._observation_failed = True
        self._persist_index()


class _SourceTraceAgent(CodingAgent):
    def __init__(self, delegate, owner):
        self.delegate, self.owner = delegate, owner

    @property
    def capabilities(self):
        return self.delegate.capabilities

    @property
    def setup_renderer(self):
        return self.delegate.setup_renderer

    def start_coding_task_session(self, request):
        expected = self.owner.source_task
        if (request.coding_task_id != expected.coding_task_id
                or request.scenario_id != f"memory-probe-v1-{expected.scenario_id}-{expected.coding_task_id}"):
            raise ValueError("source trace session does not match its declared source task")
        if self.owner._session_started:
            raise ValueError("source trace permits only one source session")
        self.owner._session_started = True
        session = self.delegate.start_coding_task_session(request)
        self.owner._bind_identity(request.benchmark_run_id, session)
        return _SourceTraceSession(session, self.owner, request.benchmark_run_id)


class _SourceTraceSession(CodingTaskSession):
    def __init__(self, delegate, owner, run_id):
        self.delegate, self.owner, self.run_id = delegate, owner, run_id

    @property
    def agent_session_id(self):
        return self.delegate.agent_session_id

    def run_agent_phase(self, request, transport):
        owner = self.owner
        if request.attempt_id == f"{self.run_id}-capture":
            owner._skipped["capture"] += 1
            try:
                return self.delegate.run_agent_phase(request, transport)
            finally:
                owner._persist_index()
        match = re.fullmatch(re.escape(self.run_id) + r"-attempt-([1-9][0-9]*)", request.attempt_id)
        number = int(match[1]) if match else None
        if (number is None or number != owner._diagnostic_phases_seen + 1
                or number > owner.limits["max_diagnostic_phases"]):
            owner._skipped["unmatched_or_over_limit"] += 1
            try:
                return self.delegate.run_agent_phase(request, transport)
            finally:
                owner._persist_index()
        owner._diagnostic_phases_seen = number
        try:
            owner.recorder.begin_turn(number)
        except Exception:
            owner._observation_failed = True
            owner._skipped["recorder_start_failed"] += 1
            try:
                return self.delegate.run_agent_phase(request, transport)
            finally:
                owner._persist_index()
        owner._phases = number
        try:
            return self.delegate.run_agent_phase(request, _SourceTraceTransport(transport, owner))
        finally:
            owner._persist_index()

    def finalize(self, request, transport):
        try:
            return self.delegate.finalize(request, transport)
        finally:
            self.owner._persist_index()


class _SourceTraceTransport(AgentProcessTransport):
    def __init__(self, delegate, owner):
        self.delegate, self.owner = delegate, owner

    @property
    def model_request_limit_exhausted(self):
        return self.delegate.model_request_limit_exhausted

    def execute_agent_process(self, request):
        try:
            result = self.delegate.execute_agent_process(request)
        except (AgentProcessDeadlineExceeded, AgentProcessOutputLimitExceeded) as error:
            self.owner._observe(error.partial_stdout, partial=True)
            raise
        self.owner._observe(result.stdout)
        return result
