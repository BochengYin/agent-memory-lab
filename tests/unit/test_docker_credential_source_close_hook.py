from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path

import pytest

from agent_memory_lab.execution.bounded_subprocess import BoundedSubprocessResult
from agent_memory_lab.implementations.execution.docker import (
    DockerExecutionError,
    _DockerCodingTaskEnvironment,
)
from agent_memory_lab.models.execution import (
    AgentProcessOutputEvidence,
    AgentProcessStreamCaptureEvidence,
)
from agent_memory_lab.models.feedback import FeedbackPolicy
from agent_memory_lab.models.policies import (
    AttemptPolicy,
    PhaseDeadlinePolicy,
    PolicySource,
    ResolvedPolicies,
)


class _CloseRunner:
    def __init__(self, events: list[str], *, fail_agent_removal: bool = False) -> None:
        self._events = events
        self._fail_agent_removal = fail_agent_removal

    def __call__(
        self,
        arguments: tuple[str, ...],
        _timeout: float | None,
    ) -> subprocess.CompletedProcess[str]:
        if arguments[1:3] == ("rm", "-f"):
            identity = arguments[-1]
            self._events.append(f"remove:{identity}")
            if identity == "agent" and self._fail_agent_removal:
                return subprocess.CompletedProcess(
                    arguments,
                    1,
                    "",
                    "synthetic removal failure",
                )
            return subprocess.CompletedProcess(arguments, 0, identity + "\n", "")
        if arguments[1:4] == ("volume", "rm", "--force"):
            self._events.append(f"remove:{arguments[-1]}")
            return subprocess.CompletedProcess(arguments, 0, arguments[-1] + "\n", "")
        if arguments[1:3] == ("volume", "inspect"):
            return subprocess.CompletedProcess(arguments, 1, "", "no such volume")
        raise AssertionError(arguments)


class _CredentialSourceCloseEnvironment(_DockerCodingTaskEnvironment):
    def __init__(
        self,
        *,
        candidate_source: Path,
        events: list[str],
        credential_source_close_succeeds: bool,
        fail_agent_removal: bool = False,
    ) -> None:
        self._events = events
        self._credential_source_close_succeeds = credential_source_close_succeeds
        super().__init__(
            candidate_source=candidate_source,
            visible_guard_root=None,
            memory_mount_bindings=(),
            bind_source_seals=(),
            image="example.invalid/agent@sha256:" + "a" * 64,
            command_runner=_CloseRunner(
                events,
                fail_agent_removal=fail_agent_removal,
            ),
            agent_process_runner=_unused_agent_process_runner,
            agent_process_output_limit_bytes=1024,
            monotonic_clock=lambda: 0.0,
            task_position=1,
            policy_resolution_id="policy-1",
            policies=_resolved_policies(),
            coding_task_id="task-1",
            production_run_id="run-1",
            authoritative_tool_mediator_enabled=False,
            authoritative_hook_handlers=(),
        )
        self._tool_mediator_container_id = "mediator"
        self._hook_dispatch_container_id = "hook"
        self._runtime_socket_volume_name = "socket-volume"

    def _create_container(
        self,
        *,
        candidate_read_only: bool,
        initial_environment: bool,
    ) -> str:
        assert candidate_read_only is False
        assert initial_environment is True
        return "agent"

    def _finalize_credential_source_after_agent_container_removal(
        self,
        *,
        agent_container_removed: bool,
        session_state_removed: bool,
        close_deadline: float,
    ) -> bool:
        assert close_deadline == 2.0
        self._events.append(
            "credential-source:"
            f"{str(agent_container_removed).lower()}:"
            f"{str(session_state_removed).lower()}"
        )
        return self._credential_source_close_succeeds

    def _destroy_additional_resources(self, close_deadline: float) -> bool:
        assert close_deadline == 2.0
        self._events.append("additional-resources")
        return True


def test_close_finalizes_credential_source_after_all_session_state_is_removed(
    tmp_path: Path,
) -> None:
    events: list[str] = []
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    environment = _CredentialSourceCloseEnvironment(
        candidate_source=candidate,
        events=events,
        credential_source_close_succeeds=True,
    )

    result = environment.close()

    assert result.close_evidence.environment_closed is True
    assert events == [
        "remove:agent",
        "remove:mediator",
        "remove:hook",
        "remove:socket-volume",
        "credential-source:true:true",
        "additional-resources",
    ]


def test_credential_source_close_failure_makes_environment_destruction_unproven(
    tmp_path: Path,
) -> None:
    events: list[str] = []
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    environment = _CredentialSourceCloseEnvironment(
        candidate_source=candidate,
        events=events,
        credential_source_close_succeeds=False,
    )

    with pytest.raises(
        DockerExecutionError,
        match="environment destruction was not proven",
    ) as raised:
        environment.close()

    assert raised.value.evidence_integrity is False
    components = environment.last_destruction_component_evidence
    assert components.agent_container_removed is True
    assert components.session_state_removed is True
    assert components.credential_source_finalized is False
    assert events[:4] == [
        "remove:agent",
        "remove:mediator",
        "remove:hook",
        "remove:socket-volume",
    ]
    assert events[-2] == "credential-source:true:true"
    assert events[-1] == "additional-resources"


def test_agent_removal_failure_is_reported_to_credential_source_hook(
    tmp_path: Path,
) -> None:
    events: list[str] = []
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    environment = _CredentialSourceCloseEnvironment(
        candidate_source=candidate,
        events=events,
        credential_source_close_succeeds=False,
        fail_agent_removal=True,
    )

    with pytest.raises(DockerExecutionError):
        environment.close()

    components = environment.last_destruction_component_evidence
    assert components.agent_container_removed is False
    assert components.credential_source_finalized is False
    assert events[:4] == [
        "remove:agent",
        "remove:mediator",
        "remove:hook",
        "remove:socket-volume",
    ]
    assert events[-2] == "credential-source:false:true"


def _resolved_policies() -> ResolvedPolicies:
    attempt = AttemptPolicy(1, 5)
    deadlines = PhaseDeadlinePolicy(2, 2, 2, 4, 2, 2, 2, 2)
    return ResolvedPolicies(
        attempt,
        deadlines,
        FeedbackPolicy.SANITIZED_FAILURE_FEEDBACK,
        attempt,
        deadlines,
        PolicySource.SUITE_CANONICAL,
        True,
        True,
    )


def _unused_agent_process_runner(
    _arguments: tuple[str, ...],
    _timeout: float,
    output_limit_bytes: int,
    _termination_timeout_seconds: float,
) -> BoundedSubprocessResult:
    empty_sha256 = hashlib.sha256(b"").hexdigest()
    return BoundedSubprocessResult(
        0,
        "",
        "",
        AgentProcessOutputEvidence(
            output_limit_bytes=output_limit_bytes,
            stdout=AgentProcessStreamCaptureEvidence(
                0,
                0,
                empty_sha256,
                False,
            ),
            stderr=AgentProcessStreamCaptureEvidence(
                0,
                0,
                empty_sha256,
                False,
            ),
            output_limit_exceeded=False,
            termination_requested=False,
            process_reaped=True,
            streams_drained=True,
            process_group_quiescent=True,
        ),
    )
