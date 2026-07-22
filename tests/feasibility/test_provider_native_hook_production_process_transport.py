from __future__ import annotations

import hashlib
import subprocess
from dataclasses import dataclass

import pytest

from agent_memory_lab.authentication import AgentProvider, CodingTaskGatewayIdentity
from agent_memory_lab.execution.bounded_subprocess import BoundedSubprocessResult
from agent_memory_lab.execution.provider_process_control import (
    PROVIDER_PROCESS_CONTROL_SCRIPT,
    PROVIDER_PROCESS_OBSERVE_COUNT_MODE,
    PROVIDER_PROCESS_STOP_COUNT_MODE,
    build_provider_process_control_python_arguments,
)
from agent_memory_lab.model_gateway.attempt_grant import AgentPhaseCloseEvidence
from agent_memory_lab.model_gateway.topology import build_declared_gateway_bundle
from agent_memory_lab.models.execution import (
    AgentProcessOutputEvidence,
    AgentProcessStreamCaptureEvidence,
)
from tools.feasibility_checks._support.isolated_docker_client import IsolatedDockerClient
from tools.feasibility_checks.container_execution_hook_init_only.claude_stream_json_session import (
    ClaudeStreamJsonTurnResult,
)
from tools.feasibility_checks.container_execution_hook_init_only.codex_app_server_session import (
    CodexAppServerTurnResult,
)
from tools.feasibility_checks.container_execution_hook_init_only.live_runner import (
    HookImplementationStrategy,
    HookLiveProvider,
)
from tools.feasibility_checks.container_execution_hook_init_only.production_live_adapter import (
    ProductionHookStrategyPlan,
)
from tools.feasibility_checks.container_execution_hook_init_only.production_topology import (
    CredentialFreeProductionHookProviderRuntime,
    DockerProductionHookProviderProcessCommandPort,
    ProductionHookProviderProcessTransport,
    ProductionProjectOAuthSourceBootstrap,
)


def _result(stdout: str, stderr: str = "", *, returncode: int = 0) -> BoundedSubprocessResult:
    stdout_bytes = stdout.encode("utf-8")
    stderr_bytes = stderr.encode("utf-8")

    def stream(value: bytes) -> AgentProcessStreamCaptureEvidence:
        return AgentProcessStreamCaptureEvidence(
            observed_bytes=len(value),
            captured_bytes=len(value),
            observed_sha256=hashlib.sha256(value).hexdigest(),
            truncated=False,
        )

    return BoundedSubprocessResult(
        returncode=returncode,
        stdout=stdout,
        stderr=stderr,
        output_evidence=AgentProcessOutputEvidence(
            output_limit_bytes=16 * 1024 * 1024,
            stdout=stream(stdout_bytes),
            stderr=stream(stderr_bytes),
            output_limit_exceeded=False,
            termination_requested=False,
            process_reaped=True,
            streams_drained=True,
            process_group_quiescent=True,
        ),
    )


def _codex_turn(thread_id: str, message_id: str) -> str:
    return (
        "\n".join(
            (
                f'{{"type":"thread.started","thread_id":"{thread_id}"}}',
                (
                    '{"type":"item.completed","item":{"id":"'
                    f'{message_id}","type":"agent_message","text":"ok"}}}}'
                ),
                '{"type":"turn.completed"}',
            )
        )
        + "\n"
    )


def _rotation_source(events: list[str] | None = None):
    source = object.__new__(ProductionProjectOAuthSourceBootstrap)
    source._record = None
    source.persist_attempt_rotation = lambda **_kwargs: (
        (events.append("rotation") if events is not None else None) or True
    )
    return source


def test_provider_process_command_port_uses_the_pinned_isolated_invocation(
    tmp_path,
) -> None:
    commands: list[tuple[str, ...]] = []

    def run(command, **_kwargs):
        commands.append(tuple(command))
        return subprocess.CompletedProcess(command, 0, "0\n", "")

    docker = IsolatedDockerClient(
        tmp_path / "docker-client",
        runner=run,
        docker_executable="/usr/local/bin/docker",
    )
    port = DockerProductionHookProviderProcessCommandPort(
        docker=docker,
        agent_container_name="agent-container",
    )

    assert port.stop_provider_processes(timeout_seconds=1.0) == 0
    assert port.observe_provider_process_count(timeout_seconds=1.0) == 0
    assert commands == [
        (
            "/usr/local/bin/docker",
            "exec",
            "--user",
            "0:0",
            "agent-container",
            *build_provider_process_control_python_arguments(mode=PROVIDER_PROCESS_STOP_COUNT_MODE),
        ),
        (
            "/usr/local/bin/docker",
            "exec",
            "--user",
            "0:0",
            "agent-container",
            *build_provider_process_control_python_arguments(
                mode=PROVIDER_PROCESS_OBSERVE_COUNT_MODE
            ),
        ),
    ]
    assert PROVIDER_PROCESS_CONTROL_SCRIPT in commands[0]


@dataclass
class _FixtureProcessPort:
    results: list[BoundedSubprocessResult]

    def __post_init__(self) -> None:
        self.calls: list[tuple[tuple[str, ...], bytes | None, float]] = []
        self.events: list[str] = []
        self.app_server_session = None
        self.claude_stream_session = None

    def open_codex_app_server(self, arguments: tuple[str, ...]):
        self.events.append("open-app-server")
        assert self.app_server_session is not None
        return self.app_server_session

    def open_claude_stream_session(self, arguments: tuple[str, ...]):
        self.events.append("open-claude-stream")
        assert self.claude_stream_session is not None
        return self.claude_stream_session

    def execute_bounded(
        self,
        arguments: tuple[str, ...],
        *,
        input_bytes: bytes | None,
        timeout_seconds: float,
    ) -> BoundedSubprocessResult:
        self.calls.append((arguments, input_bytes, timeout_seconds))
        self.events.append("execute")
        return self.results.pop(0)

    def stop_provider_processes(self, *, timeout_seconds: float) -> int:
        assert timeout_seconds > 0
        self.events.append("stop")
        return 0

    def observe_provider_process_count(self, *, timeout_seconds: float) -> int:
        assert timeout_seconds > 0
        self.events.append("observe")
        return 0


def test_codex_cli_resume_uses_strict_first_turn_identity_and_bounded_lifecycle() -> None:
    port = _FixtureProcessPort(
        [
            _result(_codex_turn("thread-123", "message-1")),
            _result(_codex_turn("thread-123", "message-2")),
        ]
    )
    transport = ProductionHookProviderProcessTransport(
        provider=HookLiveProvider.CODEX,
        command_port=port,
    )
    plan = ProductionHookStrategyPlan(
        provider=HookLiveProvider.CODEX,
        strategy=HookImplementationStrategy.CLI_RESUME,
        docker_exec_argument_sets=(("exec", "agent", "codex", "first"),),
        prompts=("first", "second"),
        context_nonce="AML-HOOK-CONTEXT-" + "a" * 32,
        hard_timeout_seconds=300,
        maximum_model_turns=5,
        resume_requires_first_turn_identity=True,
        deferred_resume_builder=lambda thread_id: (
            "exec",
            "agent",
            "codex",
            "resume",
            thread_id,
        ),
    )

    capture = transport.execute(plan)

    assert tuple(bytes(value) for value in capture.turn_outputs) == (
        _codex_turn("thread-123", "message-1").encode(),
        _codex_turn("thread-123", "message-2").encode(),
    )
    assert port.calls[1][0][-2:] == ("resume", "thread-123")
    assert all(input_bytes is None for _arguments, input_bytes, _timeout in port.calls)
    assert transport.drain_provider_streams(1.0) is True
    assert transport.observe_provider_process_count(1.0) == 0
    assert transport.stop_provider_processes(1.0) == 0


def test_codex_cli_resume_accepts_bounded_stderr_when_both_turns_succeed() -> None:
    port = _FixtureProcessPort(
        [
            _result(
                _codex_turn("thread-123", "message-1"),
                stderr="bounded official CLI diagnostic",
            ),
            _result(_codex_turn("thread-123", "message-2")),
        ]
    )
    transport = ProductionHookProviderProcessTransport(
        provider=HookLiveProvider.CODEX,
        command_port=port,
    )
    plan = ProductionHookStrategyPlan(
        provider=HookLiveProvider.CODEX,
        strategy=HookImplementationStrategy.CLI_RESUME,
        docker_exec_argument_sets=(("exec", "agent", "codex", "first"),),
        prompts=("first", "second"),
        context_nonce="AML-HOOK-CONTEXT-" + "f" * 32,
        hard_timeout_seconds=300,
        maximum_model_turns=5,
        resume_requires_first_turn_identity=True,
        deferred_resume_builder=lambda thread_id: (
            "exec",
            "agent",
            "codex",
            "resume",
            thread_id,
        ),
    )

    capture = transport.execute(plan)

    assert tuple(bytes(value) for value in capture.turn_outputs) == (
        _codex_turn("thread-123", "message-1").encode(),
        _codex_turn("thread-123", "message-2").encode(),
    )
    assert transport.drain_provider_streams(1.0) is True


def test_codex_cli_resume_rejects_a_changed_provider_thread() -> None:
    port = _FixtureProcessPort(
        [
            _result(_codex_turn("thread-123", "message-1")),
            _result(_codex_turn("thread-changed", "message-2")),
        ]
    )
    transport = ProductionHookProviderProcessTransport(
        provider=HookLiveProvider.CODEX,
        command_port=port,
    )
    plan = ProductionHookStrategyPlan(
        provider=HookLiveProvider.CODEX,
        strategy=HookImplementationStrategy.CLI_RESUME,
        docker_exec_argument_sets=(("exec", "agent", "codex", "first"),),
        prompts=("first", "second"),
        context_nonce="AML-HOOK-CONTEXT-" + "b" * 32,
        hard_timeout_seconds=300,
        maximum_model_turns=5,
        resume_requires_first_turn_identity=True,
        deferred_resume_builder=lambda thread_id: (
            "exec",
            "agent",
            "codex",
            "resume",
            thread_id,
        ),
    )

    with pytest.raises(RuntimeError, match="identity changed"):
        transport.execute(plan)

    assert transport.drain_provider_streams(1.0) is True


def test_cli_resume_processes_share_one_absolute_strategy_deadline() -> None:
    clock = [10.0]

    class AdvancingPort(_FixtureProcessPort):
        def execute_bounded(self, *arguments, **keywords):
            result = super().execute_bounded(*arguments, **keywords)
            clock[0] += 75.0
            return result

    port = AdvancingPort(
        [
            _result(_codex_turn("thread-123", "message-1")),
            _result(_codex_turn("thread-123", "message-2")),
        ]
    )
    transport = ProductionHookProviderProcessTransport(
        provider=HookLiveProvider.CODEX,
        command_port=port,
        monotonic_clock=lambda: clock[0],
    )
    plan = ProductionHookStrategyPlan(
        provider=HookLiveProvider.CODEX,
        strategy=HookImplementationStrategy.CLI_RESUME,
        docker_exec_argument_sets=(("exec", "agent", "codex", "first"),),
        prompts=("first", "second"),
        context_nonce="AML-HOOK-CONTEXT-" + "e" * 32,
        hard_timeout_seconds=300,
        maximum_model_turns=5,
        resume_requires_first_turn_identity=True,
        deferred_resume_builder=lambda thread_id: (
            "exec",
            "agent",
            "codex",
            "resume",
            thread_id,
        ),
    )

    transport.execute(plan, deadline_monotonic=190.0)

    assert [call[2] for call in port.calls] == [180.0, 105.0]


@pytest.mark.parametrize("deadline", (float("nan"), float("inf"), 311.0))
def test_provider_absolute_deadline_rejects_unbounded_values(deadline: float) -> None:
    port = _FixtureProcessPort([])
    transport = ProductionHookProviderProcessTransport(
        provider=HookLiveProvider.CODEX,
        command_port=port,
        monotonic_clock=lambda: 10.0,
    )
    plan = ProductionHookStrategyPlan(
        provider=HookLiveProvider.CODEX,
        strategy=HookImplementationStrategy.CLI_RESUME,
        docker_exec_argument_sets=(("exec", "agent", "codex", "first"),),
        prompts=("first", "second"),
        context_nonce="AML-HOOK-CONTEXT-" + "1" * 32,
        hard_timeout_seconds=300,
        maximum_model_turns=5,
        resume_requires_first_turn_identity=True,
        deferred_resume_builder=lambda thread_id: (
            "exec",
            "agent",
            "codex",
            "resume",
            thread_id,
        ),
    )

    with pytest.raises(ValueError, match="deadline"):
        transport.execute(plan, deadline_monotonic=deadline)

    assert port.calls == []


def test_claude_long_lived_process_sends_two_prompts_sequentially_in_one_session() -> None:
    first = (
        "\n".join(
            (
                '{"type":"system","session_id":"session-1"}',
                (
                    '{"type":"assistant","session_id":"session-1",'
                    '"message":{"content":[{"type":"text","text":"first"}]}}'
                ),
                '{"type":"result","session_id":"session-1","result":"first"}',
            )
        )
        + "\n"
    )
    second = (
        "\n".join(
            (
                (
                    '{"type":"assistant","session_id":"session-1",'
                    '"message":{"content":[{"type":"text","text":"second"}]}}'
                ),
                '{"type":"result","session_id":"session-1","result":"second"}',
            )
        )
        + "\n"
    )
    lifecycle = _result("").output_evidence

    class ClaudeStreamSession:
        output_evidence = None

        def run_two_turns(self, prompts, *, timeout_seconds):
            assert prompts == ("first prompt", "second prompt")
            assert 0 < timeout_seconds <= 300
            return ClaudeStreamJsonTurnResult(
                canonical_turn_outputs=(first, second),
                session_id="session-1",
                operations=(
                    "process/start",
                    "turn/completed:1",
                    "turn/completed:2",
                    "stdin/closed",
                    "process/exited",
                ),
            )

        def stop(self, timeout_seconds):
            assert timeout_seconds > 0
            port.events.append("claude-stream-stop")
            return 0

        def drain(self, timeout_seconds):
            assert timeout_seconds > 0
            port.events.append("claude-stream-drain")
            self.output_evidence = lifecycle
            return True

    port = _FixtureProcessPort([])
    port.claude_stream_session = ClaudeStreamSession()
    transport = ProductionHookProviderProcessTransport(
        provider=HookLiveProvider.CLAUDE,
        command_port=port,
    )
    plan = ProductionHookStrategyPlan(
        provider=HookLiveProvider.CLAUDE,
        strategy=HookImplementationStrategy.LONG_LIVED_PROCESS,
        docker_exec_argument_sets=(("exec", "agent", "claude", "--input-format", "stream-json"),),
        prompts=("first prompt", "second prompt"),
        context_nonce="AML-HOOK-CONTEXT-" + "c" * 32,
        hard_timeout_seconds=300,
        maximum_model_turns=5,
    )

    capture = transport.execute(plan)

    assert tuple(bytes(value) for value in capture.turn_outputs) == (
        first.encode(),
        second.encode(),
    )
    assert port.events == ["open-claude-stream"]
    assert transport.stop_provider_processes(1.0) == 0
    assert transport.drain_provider_streams(1.0) is True
    assert port.events == [
        "open-claude-stream",
        "claude-stream-stop",
        "stop",
        "claude-stream-drain",
    ]


def test_codex_long_lived_uses_one_interactive_session_for_two_turns_until_close() -> None:
    first = _codex_turn("thread-app-server", "message-1")
    second = _codex_turn("thread-app-server", "message-2")
    lifecycle = _result("").output_evidence

    class AppServerSession:
        output_evidence = None

        def run_two_turns(self, prompts, *, timeout_seconds):
            assert prompts == ("first", "second")
            assert 0 < timeout_seconds <= 300
            return CodexAppServerTurnResult(
                canonical_turn_outputs=(first, second),
                thread_id="thread-app-server",
                turn_ids=("turn-1", "turn-2"),
                operations=(
                    "initialize",
                    "initialized",
                    "thread/start",
                    "turn/start:1",
                    "turn/completed:1",
                    "turn/start:2",
                    "turn/completed:2",
                ),
            )

        def stop(self, timeout_seconds):
            assert timeout_seconds > 0
            port.events.append("app-server-stop")
            return 1

        def drain(self, timeout_seconds):
            assert timeout_seconds > 0
            port.events.append("app-server-drain")
            self.output_evidence = lifecycle
            return True

    port = _FixtureProcessPort([])
    port.app_server_session = AppServerSession()
    transport = ProductionHookProviderProcessTransport(
        provider=HookLiveProvider.CODEX,
        command_port=port,
    )
    plan = ProductionHookStrategyPlan(
        provider=HookLiveProvider.CODEX,
        strategy=HookImplementationStrategy.LONG_LIVED_PROCESS,
        docker_exec_argument_sets=(("exec", "agent", "codex", "app-server"),),
        prompts=("first", "second"),
        context_nonce="AML-HOOK-CONTEXT-" + "d" * 32,
        hard_timeout_seconds=300,
        maximum_model_turns=5,
    )

    capture = transport.execute(plan)

    assert tuple(bytes(value) for value in capture.turn_outputs) == (
        first.encode(),
        second.encode(),
    )
    assert port.events == ["open-app-server"]
    assert transport.stop_provider_processes(1.0) == 1
    assert transport.drain_provider_streams(1.0) is True
    assert port.events == [
        "open-app-server",
        "app-server-stop",
        "stop",
        "app-server-drain",
    ]


def test_topology_runtime_uses_independent_7200_agent_clock_and_d44_close_order() -> None:
    events: list[str] = []
    port = _FixtureProcessPort([])
    port.events = events
    transport = ProductionHookProviderProcessTransport(
        provider=HookLiveProvider.CLAUDE,
        command_port=port,
    )
    identity = CodingTaskGatewayIdentity(
        identity_id="h2-gateway",
        coding_task_id="h2-task",
        provider=AgentProvider.CLAUDE_CODE,
    )
    bundle = build_declared_gateway_bundle(
        identity=identity,
        image_ref="agent-memory-lab-runtime@sha256:" + "a" * 64,
        agent_network_name="h2-internal",
        egress_network_name="h2-egress",
        deployment_container_name="h2-gateway",
        model_network_alias="h2-model",
        oauth_network_alias="h2-oauth",
    )

    class Gateway:
        gateway_bundle = bundle

        def activate_attempt(self, **keywords):
            events.append("activate")
            self.activation_keywords = keywords
            return object()

        def close_attempt(
            self,
            *,
            stop_agent_processes,
            drain_agent_process_streams,
            observe_agent_process_count,
            before_usage_seal,
            **keywords,
        ):
            events.append("revoking")
            assert stop_agent_processes(9.0) == 0
            events.append("gateway-cancelled")
            assert drain_agent_process_streams(8.0) is True
            events.append("gateway-quiescent")
            assert observe_agent_process_count(7.0) == 0
            assert before_usage_seal(6.0) is True
            events.append("usage-sealed")
            self.close_keywords = keywords
            evidence = object.__new__(AgentPhaseCloseEvidence)
            object.__setattr__(
                evidence,
                "operations",
                (
                    "grant_revoke_started",
                    "agent_processes_stopped",
                    "inflight_requests_cancelled",
                    "streams_drained",
                    "quiescence_observed",
                    "before_usage_seal_completed",
                    "usage_sealed",
                    "grant_revoked",
                ),
            )
            return evidence

    gateway = Gateway()
    runtime = CredentialFreeProductionHookProviderRuntime(
        provider=HookLiveProvider.CLAUDE,
        oauth_bootstrap=_rotation_source(events),
        process_transport_factory=(lambda _provider, _docker, _container_name, _clock: transport),
    )
    runtime._opened = True
    runtime._gateway_runtime = gateway  # type: ignore[assignment]
    runtime._agent_container_id = "agent-id"
    runtime._agent_image_content_id = "sha256:" + "a" * 64
    runtime._runtime_names = object()  # type: ignore[assignment]

    assert (
        runtime.activate_strategy(
            HookImplementationStrategy.CLI_RESUME,
            hard_timeout_seconds=300,
        )
        is True
    )

    def destroy_private_state(_remaining: float) -> bool:
        events.append("private-state-destroyed")
        return True

    close = runtime.close_strategy(
        HookImplementationStrategy.CLI_RESUME,
        before_usage_seal=destroy_private_state,
    )

    assert gateway.activation_keywords["agent_phase_timeout_seconds"] == 7200
    assert gateway.activation_keywords["control_timeout_seconds"] == 30.0
    assert gateway.close_keywords["close_timeout_seconds"] == 20
    assert close.barrier_completed is True
    assert close.sealed_and_revoked is True
    assert events == [
        "activate",
        "revoking",
        "stop",
        "rotation",
        "gateway-cancelled",
        "gateway-quiescent",
        "observe",
        "private-state-destroyed",
        "usage-sealed",
    ]


def test_both_runtime_strategies_share_one_provider_absolute_deadline() -> None:
    clock = [100.0]
    first_port = _FixtureProcessPort([])
    long_lived_output = (
        '{"type":"result","session_id":"session-1","result":"first"}\n'
        '{"type":"result","session_id":"session-1","result":"second"}\n'
    )
    second_port = _FixtureProcessPort([])
    observed_long_lived_timeouts: list[float] = []
    lifecycle = _result("").output_evidence

    class ClaudeStreamSession:
        output_evidence = None

        def run_two_turns(self, _prompts, *, timeout_seconds):
            observed_long_lived_timeouts.append(timeout_seconds)
            first, second = long_lived_output.splitlines(keepends=True)
            return ClaudeStreamJsonTurnResult(
                canonical_turn_outputs=(first, second),
                session_id="session-1",
                operations=(
                    "process/start",
                    "turn/completed:1",
                    "turn/completed:2",
                    "stdin/closed",
                    "process/exited",
                ),
            )

        def stop(self, _timeout_seconds):
            return 0

        def drain(self, _timeout_seconds):
            self.output_evidence = lifecycle
            return True

    second_port.claude_stream_session = ClaudeStreamSession()
    ports = [first_port, second_port]
    transports: list[ProductionHookProviderProcessTransport] = []

    identity = CodingTaskGatewayIdentity(
        identity_id="h2-gateway-deadline",
        coding_task_id="h2-task-deadline",
        provider=AgentProvider.CLAUDE_CODE,
    )
    bundle = build_declared_gateway_bundle(
        identity=identity,
        image_ref="agent-memory-lab-runtime@sha256:" + "a" * 64,
        agent_network_name="h2-internal-deadline",
        egress_network_name="h2-egress-deadline",
        deployment_container_name="h2-gateway-deadline",
        model_network_alias="h2-model-deadline",
        oauth_network_alias="h2-oauth-deadline",
    )

    class Gateway:
        gateway_bundle = bundle

        def activate_attempt(self, **_keywords):
            return object()

        def close_attempt(
            self,
            *,
            stop_agent_processes,
            drain_agent_process_streams,
            observe_agent_process_count,
            before_usage_seal,
            **_keywords,
        ):
            assert stop_agent_processes(20.0) == 0
            assert drain_agent_process_streams(20.0) is True
            assert observe_agent_process_count(20.0) == 0
            assert before_usage_seal(20.0) is True
            evidence = object.__new__(AgentPhaseCloseEvidence)
            object.__setattr__(
                evidence,
                "operations",
                (
                    "grant_revoke_started",
                    "agent_processes_stopped",
                    "inflight_requests_cancelled",
                    "streams_drained",
                    "quiescence_observed",
                    "before_usage_seal_completed",
                    "usage_sealed",
                    "grant_revoked",
                ),
            )
            return evidence

    def build_transport(_provider, _docker, _container_name, monotonic_clock):
        transport = ProductionHookProviderProcessTransport(
            provider=HookLiveProvider.CLAUDE,
            command_port=ports[len(transports)],
            monotonic_clock=monotonic_clock,
        )
        transports.append(transport)
        return transport

    runtime = CredentialFreeProductionHookProviderRuntime(
        provider=HookLiveProvider.CLAUDE,
        oauth_bootstrap=_rotation_source(),
        process_transport_factory=build_transport,
        monotonic_clock=lambda: clock[0],
    )
    runtime._opened = True
    runtime._gateway_runtime = Gateway()  # type: ignore[assignment]
    runtime._agent_container_id = "agent-id"
    runtime._agent_image_content_id = "sha256:" + "a" * 64
    runtime._runtime_names = object()  # type: ignore[assignment]

    assert runtime.activate_strategy(
        HookImplementationStrategy.CLI_RESUME,
        hard_timeout_seconds=300,
    )
    runtime.close_strategy(
        HookImplementationStrategy.CLI_RESUME,
        before_usage_seal=lambda _remaining: True,
    )

    clock[0] = 175.0
    assert runtime.activate_strategy(
        HookImplementationStrategy.LONG_LIVED_PROCESS,
        hard_timeout_seconds=300,
    )
    plan = ProductionHookStrategyPlan(
        provider=HookLiveProvider.CLAUDE,
        strategy=HookImplementationStrategy.LONG_LIVED_PROCESS,
        docker_exec_argument_sets=(("exec", "agent", "claude"),),
        prompts=("first", "second"),
        context_nonce="AML-HOOK-CONTEXT-" + "f" * 32,
        hard_timeout_seconds=300,
        maximum_model_turns=5,
    )

    runtime.execute_strategy(plan)

    assert observed_long_lived_timeouts == [225.0]
    runtime.close_strategy(
        HookImplementationStrategy.LONG_LIVED_PROCESS,
        before_usage_seal=lambda _remaining: True,
    )
