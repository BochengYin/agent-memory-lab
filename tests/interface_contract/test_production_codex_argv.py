from __future__ import annotations

from pathlib import PurePosixPath

from agent_memory_lab.cli.production_runtime import _build_agent, _LockedAgent, _LockedImage
from agent_memory_lab.execution.container_image_admission import (
    ContainerCliVersion,
    ContainerImageAdmissionRequest,
    ContainerImageRole,
)
from agent_memory_lab.interfaces.transport import AgentProcessTransport
from agent_memory_lab.models.agent import (
    AgentPhaseRequest,
    AgentProcessRequest,
    AgentProcessResult,
    StartCodingTaskSessionRequest,
)
from agent_memory_lab.models.hook_dispatch import HookCadenceEffectEvidence
from agent_memory_lab.models.policies import AttemptPolicy


class _RecordingCodexTransport(AgentProcessTransport):
    def __init__(self) -> None:
        self.requests: list[AgentProcessRequest] = []

    def execute_agent_process(self, request: AgentProcessRequest) -> AgentProcessResult:
        self.requests.append(request)
        output = (
            '{"type":"thread.started","thread_id":"formal-codex-thread"}\n'
            '{"type":"turn.started"}\n'
            '{"type":"turn.completed"}\n'
        )
        return AgentProcessResult(0, output, "")


def test_formal_codex_composition_never_bypasses_the_inner_workspace_sandbox() -> None:
    image = _LockedImage(
        evidence_pin_id="production-agent-image",
        expected_content_id="sha256:" + "a" * 64,
        request=ContainerImageAdmissionRequest(
            image_reference="example.invalid/formal-codex@sha256:" + "b" * 64,
            expected_platform="linux/arm64",
            expected_python_version="3.11.9",
            expected_node_version="v22.17.0",
            expected_cli_versions=(
                ContainerCliVersion(
                    "codex",
                    PurePosixPath("/usr/local/bin/codex"),
                    "0.144.1",
                ),
            ),
            expected_dependency_versions=(),
            expected_tools=(),
            image_role=ContainerImageRole.AGENT,
        ),
    )
    locked = _LockedAgent(
        coding_agent_id="codex",
        provider_id="codex",
        executable_path="/usr/local/bin/codex",
        requested_model_id="gpt-5.4",
        resolved_model_id="gpt-5.4",
        model_request_parameters=(),
        model_evidence_pin_id="codex-model-configuration",
        hook_evidence=HookCadenceEffectEvidence(
            evidence_id="codex-live-hooks-v1",
            provider_id="codex",
            native_hook_contract_version="codex-cli-0.144.1-hooks",
            content_sha256="9" * 64,
        ),
        hook_evidence_pin_id="codex-provider-native-hook-cadence-effect",
        image=image,
    )
    agent = _build_agent(locked)
    session = agent.start_coding_task_session(
        StartCodingTaskSessionRequest(
            benchmark_run_id="formal-run-1",
            scenario_id="scenario-1",
            coding_task_id="coding-task-1",
            task_position=1,
            initial_input="Implement the task.",
        )
    )
    transport = _RecordingCodexTransport()

    session.run_agent_phase(
        AgentPhaseRequest(
            attempt_id="attempt-1",
            input_text="Implement the task.",
            attempt_policy=AttemptPolicy(),
        ),
        transport,
    )

    arguments = transport.requests[0].arguments
    assert arguments[:7] == (
        "/usr/local/bin/codex",
        "--ask-for-approval",
        "never",
        "--sandbox",
        "workspace-write",
        "exec",
        "--json",
    )
    assert "--dangerously-bypass-approvals-and-sandbox" not in arguments
