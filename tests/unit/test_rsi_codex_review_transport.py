"""Offline transport/stream boundaries; no native process or gateway runs.

Requests, subprocess output proof and diagnostic event sink are real typed
objects. Activation/profile metadata, clock, observer thread and process runner
are fakes. This does not qualify a client, actual request ledger or model.
"""
from queue import Queue
from threading import Event, Thread as RealThread
from types import SimpleNamespace

import pytest

from agent_memory_lab.authentication import AgentProvider
from agent_memory_lab.execution.agent_session_trace import AgentSessionEventKind, AgentSessionJsonlProjector, AgentSessionProtocol
from agent_memory_lab.execution.bounded_subprocess import BoundedSubprocessResult
from agent_memory_lab.execution.learning_diagnostic_supervisor import DiagnosticActivityKind, DiagnosticEventSink
from agent_memory_lab.implementations.execution import production_docker as production
from agent_memory_lab.implementations.execution.docker import _captured_text_output_evidence
from agent_memory_lab.model_gateway.attempt_grant import AttemptGrantState
from agent_memory_lab.models.agent import AgentProcessRequest


class Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


class InlineObserver:
    """Run the injected single-poll observer without starting a thread."""
    instances = []

    def __init__(self, *, target, args=(), name, daemon):
        self.target, self.args = target, args
        self.joined = False
        self.instances.append(self)

    def start(self):
        self.target(*self.args)

    def join(self, timeout=None):
        self.joined = True

    def is_alive(self):
        return False


def request(label):
    return AgentProcessRequest(('/usr/local/bin/codex', '--ask-for-approval', 'never', '--sandbox',
        'workspace-write', 'exec', '--json', '--ignore-user-config', '--skip-git-repo-check',
        '--model', 'gpt-5.6-sol', '--', 'PUBLIC synthetic ' + label))


def lease_fixture(monkeypatch, *, fail_tail=False):
    clock, calls, observations, stop_signals = Clock(), [], [], []
    sink = DiagnosticEventSink(events=Queue(), monotonic_clock=clock, started_monotonic=clock())

    class RecordingSink:
        def observe_activity(self, kind, *, source_sequence_number, gateway_request_sequence_number=None):
            accepted = sink.observe_activity(kind, source_sequence_number=source_sequence_number,
                gateway_request_sequence_number=gateway_request_sequence_number)
            observations.append((kind, source_sequence_number))
            if fail_tail and kind is DiagnosticActivityKind.AGENT_SESSION_TURN_COMPLETED:
                raise RuntimeError('synthetic stream-boundary observation failure')
            return accepted

    def forbidden_command(*args, **kwargs):
        raise AssertionError('offline unit must not execute a Docker command')

    gateway = SimpleNamespace(close_attempt=forbidden_command)
    holder = {}

    def run_process(arguments, timeout_seconds, output_limit_bytes, termination_timeout_seconds):
        calls.append((arguments, timeout_seconds))
        payload = b'{"type":"thread.started","thread_id":"synthetic"}\n{"type":"turn.completed"}'
        # Deliberately omit the final newline: the process boundary must flush
        # this event before the next independent process feeds the same parser.
        holder['lease']._session_projector.observe_stdout_chunk(payload)
        clock.now += 200.0 if len(calls) == 1 else 100.0
        text = payload.decode()
        evidence = _captured_text_output_evidence(stdout=text, stderr='', output_limit_bytes=output_limit_bytes,
            streams_truncated=False, termination_requested=False, process_reaped=True,
            streams_drained=True, process_group_quiescent=True)
        return BoundedSubprocessResult(0, text, '', evidence)

    profile = SimpleNamespace(provider=AgentProvider.CODEX,
        attempt_gateway_policy=SimpleNamespace(model=SimpleNamespace(max_provider_requests_per_attempt=100)))
    activation = SimpleNamespace(agent_deadline_monotonic=1000.0)
    lease = production._ProductionGatewayAgentPhaseLease(activation=activation, profile=profile,
        learning_phase=None, gateway_runtime=gateway, diagnostic_event_sink=RecordingSink(),
        attempt_id='shared-attempt', container_id='synthetic-container', timeout_seconds=900,
        close_timeout_seconds=30, command_runner=forbidden_command, agent_process_runner=run_process,
        agent_process_output_limit_bytes=65536, agent_started_monotonic=100.0, monotonic_clock=clock)
    holder['lease'] = lease

    def progress(*, stop_signal=None):
        if stop_signal is not None:
            assert not stop_signal.is_set()
            stop_signals.append(stop_signal)
            return False  # One fake observer poll; never wait or start a thread.
        lease._progress_cursor += 1
        assert lease._publish_gateway_activity(DiagnosticActivityKind.MODEL_REQUEST_ADMITTED,
            source_sequence_number=lease._progress_cursor,
            gateway_request_sequence_number=lease._progress_cursor)
        return True

    lease._observe_gateway_progress_once_with_transport_retry = progress
    monkeypatch.setattr(production.threading, 'Thread', InlineObserver)
    InlineObserver.instances = []
    return lease, clock, calls, observations, stop_signals


def test_stream_boundary_preserves_sequence_and_permanent_finish_semantics():
    events = []
    projector = AgentSessionJsonlProjector(protocol=AgentSessionProtocol.CODEX_JSONL, observer=events.append)
    projector.observe_stdout_chunk(b'{"type":"thread.started","thread_id":"first"}')
    projector.finish_stream()
    assert projector.buffered_byte_count == 0
    projector.observe_stdout_chunk(b'{"type":"thread.started","thread_id":"second"}\n{"type":"turn.completed"}')
    projector.finish_stream()
    assert [event.sequence_number for event in events] == [1, 2, 3]
    assert [event.kind for event in events] == [AgentSessionEventKind.SESSION_INITIALIZED,
        AgentSessionEventKind.SESSION_INITIALIZED, AgentSessionEventKind.TURN_COMPLETED]
    projector.finish()
    projector.finish()  # Existing permanent finish remains idempotent.
    with pytest.raises(RuntimeError):
        projector.observe_stdout_chunk(b'{"type":"turn.started"}\n')
    with pytest.raises(RuntimeError):
        projector.finish_stream()


def test_stream_boundary_clears_oversize_discard_state_without_merging_processes():
    events = []
    projector = AgentSessionJsonlProjector(protocol=AgentSessionProtocol.CODEX_JSONL,
        observer=events.append, maximum_line_bytes=64)
    projector.observe_stdout_chunk(b'x' * 65)
    projector.finish_stream()
    projector.observe_stdout_chunk(b'{"type":"turn.completed"}')
    projector.finish_stream()
    assert [event.kind for event in events] == [AgentSessionEventKind.OVERSIZED_EVENT_OBSERVED,
        AgentSessionEventKind.TURN_COMPLETED]
    assert [event.sequence_number for event in events] == [1, 2]
    assert projector.buffered_byte_count == 0


def test_two_processes_share_deadline_counters_and_unsealed_phase_with_independent_observers(monkeypatch):
    lease, clock, calls, observations, stop_signals = lease_fixture(monkeypatch)
    original_projector = lease._session_projector
    assert type(original_projector) is AgentSessionJsonlProjector
    first = lease.execute_agent_process(request('writer'))
    assert first.exit_code == 0 and calls[0][1] == 900.0
    assert lease._grant_state is AttemptGrantState.ACTIVE and lease._segments_sealed is False
    assert lease._evidence is None and lease.active_request_count == 0
    assert lease._progress_cursor == lease._model_request_admitted_count == 1
    assert original_projector._finished is False and original_projector.buffered_byte_count == 0
    first_activity = lease._agent_activity_sequence
    assert stop_signals[0].is_set() and InlineObserver.instances[0].joined is True

    second = lease.execute_agent_process(request('reviewer'))
    assert second.exit_code == 0 and [timeout for _arguments, timeout in calls] == [900.0, 700.0]
    assert clock() == 400.0 and lease.agent_deadline_monotonic == 1000.0
    assert lease._session_projector is original_projector and original_projector._finished is False
    assert lease._progress_cursor == lease._model_request_admitted_count == 2
    assert lease._agent_activity_sequence > first_activity
    assert lease._profile.attempt_gateway_policy.model.max_provider_requests_per_attempt == 100
    assert lease.model_request_limit_exhausted is False
    assert stop_signals[0] is not stop_signals[1] and all(event.is_set() for event in stop_signals)
    assert lease._progress_stop.is_set() is False  # No-argument compatibility fallback was not reused.
    assert all(observer.joined for observer in InlineObserver.instances)
    session_sequences = [sequence for kind, sequence in observations if kind in (
        DiagnosticActivityKind.AGENT_SESSION_INITIALIZED, DiagnosticActivityKind.AGENT_SESSION_TURN_COMPLETED)]
    assert session_sequences == [1, 2, 3, 4]  # The real sink also rejects resets.
    assert [entry.sequence_number for entry in lease._process_transcript] == [1, 2]
    assert all(entry.output_evidence.lifecycle_proven for entry in lease._process_transcript)
    assert lease._grant_state is AttemptGrantState.ACTIVE and lease._segments_sealed is False
    assert lease._evidence is None  # No usage close, revoke, or new grant occurred between processes.
    lease._finish_session_projection(1.0)
    assert original_projector._finished is True


def test_stream_observation_error_remains_sticky_and_blocks_next_process_without_reset(monkeypatch):
    lease, _clock, calls, _observations, stop_signals = lease_fixture(monkeypatch, fail_tail=True)
    with pytest.raises(production.DockerExecutionError) as failed:
        lease.execute_agent_process(request('writer'))
    assert failed.value.evidence_integrity is False
    assert lease._progress_error is not None and len(calls) == 1
    assert stop_signals[0].is_set() and InlineObserver.instances[0].joined
    poison = lease._progress_error
    lease._model_request_admitted_count = 100  # A simulated cap observation remains sticky too.
    cursor, activity = lease._progress_cursor, lease._agent_activity_sequence
    with pytest.raises(production.DockerExecutionError):
        lease.execute_agent_process(request('must-not-start'))
    assert len(calls) == 1 and lease._progress_error is poison
    assert lease._progress_cursor == cursor and lease._agent_activity_sequence == activity
    assert lease._model_request_admitted_count == 100 and lease.model_request_limit_exhausted is True
    assert lease._grant_state is AttemptGrantState.ACTIVE and lease._segments_sealed is False


def test_permanent_projection_seal_failure_is_typed_and_blocks_future_execution(monkeypatch):
    lease, _clock, calls, _observations, _stop_signals = lease_fixture(monkeypatch, fail_tail=True)
    lease._session_projector.observe_stdout_chunk(b'{"type":"turn.completed"}')
    with pytest.raises(production.DockerExecutionError) as failed:
        lease._finish_session_projection(1.0)
    assert failed.value.evidence_integrity is False and lease._session_projector._finished is False
    assert lease._progress_error is not None
    with pytest.raises(production.DockerExecutionError):
        lease.execute_agent_process(request('must-not-start'))
    assert calls == []


def test_close_waits_for_observer_and_eof_tail_after_lower_active_count_is_zero(monkeypatch):
    lease, _clock, calls, observations, _signals = lease_fixture(monkeypatch)
    tail_blocked, release_tail, close_waiting = Event(), Event(), Event()
    errors, closed = [], []

    class BlockingObserver(InlineObserver):
        def join(self, timeout=None):
            tail_blocked.set()
            assert release_tail.wait(min(2.0, timeout))
            super().join(timeout)

    monkeypatch.setattr(production.threading, 'Thread', BlockingObserver)
    original_wait = lease._projection_condition.wait

    def observed_wait(timeout=None):
        close_waiting.set()
        return original_wait(timeout)

    lease._projection_condition.wait = observed_wait

    def run_writer():
        try:
            lease.execute_agent_process(request('writer'))
        except BaseException as error:
            errors.append(error)

    def close_projection():
        try:
            lease._finish_session_projection(1.0)
            closed.append(True)
        except BaseException as error:
            errors.append(error)

    worker, closer = RealThread(target=run_writer), RealThread(target=close_projection)
    worker.start()
    try:
        assert tail_blocked.wait(1.0)
        assert lease.active_request_count == 0 and lease._projection_tail_count == 1
        assert lease._session_projector.buffered_byte_count > 0
        closer.start()
        assert close_waiting.wait(1.0)
        assert lease._session_projector._finished is False and closed == []
    finally:
        release_tail.set()
        worker.join(2.0)
        if closer.ident is not None:
            closer.join(2.0)
    assert not worker.is_alive() and not closer.is_alive() and errors == []
    assert closed == [True] and len(calls) == 1 and lease._projection_tail_count == 0
    assert lease._session_projector._finished is True and lease._session_projector.buffered_byte_count == 0
    assert [sequence for kind, sequence in observations if kind in (
        DiagnosticActivityKind.AGENT_SESSION_INITIALIZED, DiagnosticActivityKind.AGENT_SESSION_TURN_COMPLETED)] == [1, 2]
    with pytest.raises(RuntimeError):
        lease._session_projector.observe_stdout_chunk(b'{"type":"turn.completed"}\n')
    with pytest.raises(production.DockerExecutionError):
        lease.execute_agent_process(request('late-process'))
    assert len(calls) == 1


def test_close_tail_deadline_fails_without_sealing_and_late_completion_cannot_promote_it(monkeypatch):
    lease, _clock, calls, _observations, _signals = lease_fixture(monkeypatch)
    with lease._projection_condition:
        lease._projection_tail_count = 1
    with pytest.raises(production.DockerExecutionError) as failed:
        lease._finish_session_projection(0.001)
    assert failed.value.evidence_integrity is False and lease._session_projector._finished is False
    assert lease._projection_closing is True and lease._progress_error is not None
    # A tail arriving after the bounded close timeout is still not a successful
    # permanent seal, and cannot authorize another process or a retry of close.
    lease._session_projector.observe_stdout_chunk(b'{"type":"turn.completed"}')
    lease._session_projector.finish_stream()
    with lease._projection_condition:
        lease._projection_tail_count = 0
        lease._projection_condition.notify_all()
    with pytest.raises(production.DockerExecutionError):
        lease._finish_session_projection(1.0)
    with pytest.raises(production.DockerExecutionError):
        lease.execute_agent_process(request('must-not-start'))
    assert lease._session_projector._finished is False and calls == []


def test_unproven_observer_stop_forbids_permanent_seal_and_second_process(monkeypatch):
    lease, _clock, calls, _observations, _signals = lease_fixture(monkeypatch)

    def unproven_stop(_observer, *, stop_signal, **kwargs):
        stop_signal.set()
        return False

    monkeypatch.setattr(production, '_stop_gateway_progress_observer', unproven_stop)
    with pytest.raises(production.DockerExecutionError):
        lease.execute_agent_process(request('writer'))
    assert lease._projection_tail_count == 0 and lease._progress_error is not None
    with pytest.raises(production.DockerExecutionError):
        lease._finish_session_projection(1.0)
    with pytest.raises(production.DockerExecutionError):
        lease.execute_agent_process(request('must-not-start'))
    assert lease._session_projector._finished is False and len(calls) == 1
