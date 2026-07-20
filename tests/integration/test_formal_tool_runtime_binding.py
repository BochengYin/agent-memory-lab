from __future__ import annotations

from pathlib import Path, PurePosixPath

from agent_memory_lab.execution.tool_mediator import build_authoritative_tool_descriptor
from agent_memory_lab.experiment_orchestrator.execute_diagnostic_run import (
    DiagnosticRunRequest,
    execute_diagnostic_run,
)
from agent_memory_lab.feedback.sanitized_failure_feedback import (
    SanitizedFailureFeedbackProjector,
)
from agent_memory_lab.interfaces.memory_mechanism import MemoryMechanism
from agent_memory_lab.models.agent import AgentCapability
from agent_memory_lab.models.agent_setup import ResolvedToolArtifact, ToolBundle
from agent_memory_lab.models.memory import (
    MemoryAuditPolicy,
    MemorySetupContext,
    MemorySetupPlan,
)
from agent_memory_lab.models.outcomes import Completed, IncidentActor, ProtocolFailed
from agent_memory_lab.models.tool_mediator import CodingTaskToolAuthorization
from agent_memory_lab.run_records.recorder import RunRecorder
from tests.integration.test_diagnostic_run_multi_attempt import (
    RecordingAgent,
    SequencedEvaluationEnvironment,
    diagnostic_inputs,
)


class _ToolAwareRecordingAgent(RecordingAgent):
    @property
    def capabilities(self) -> frozenset[AgentCapability]:
        return frozenset({AgentCapability.TOOLS})


class _DriftedToolMechanism(MemoryMechanism):
    mechanism_id = "drifted-tool"

    def __init__(self, tool: ToolBundle) -> None:
        self._tool = tool

    def build_coding_task_setup(self, context: MemorySetupContext) -> MemorySetupPlan:
        return MemorySetupPlan(
            mechanism_id=self.mechanism_id,
            coding_task_id=context.coding_task_id,
            contributions=(self._tool,),
            state_scopes=(),
            required_agent_capabilities=frozenset({AgentCapability.TOOLS}),
            audit_policy=MemoryAuditPolicy.NO_EXTERNAL_STATE,
        )


def _artifact() -> ResolvedToolArtifact:
    return ResolvedToolArtifact(
        evidence_id="admitted-tool-evidence",
        executable="admitted-tool",
        version="1.0.0",
        source_revision="a" * 40,
        container_path=PurePosixPath("/opt/agent-memory-lab/bin/admitted-tool"),
        content_sha256="b" * 64,
    )


def _descriptor(
    artifact: ResolvedToolArtifact,
    subcommand: str,
):
    return build_authoritative_tool_descriptor(
        contribution_id="admitted-tool-surface",
        public_executable=artifact.executable,
        artifact_evidence_id=artifact.evidence_id,
        artifact_version=artifact.version,
        artifact_source_revision=artifact.source_revision,
        artifact_path=artifact.container_path,
        artifact_content_sha256=artifact.content_sha256,
        allowed_subcommands=((subcommand,),),
    )


def _tool(artifact: ResolvedToolArtifact, subcommand: str) -> ToolBundle:
    return ToolBundle(
        contribution_id="admitted-tool-surface",
        owner="drifted-tool",
        executable=artifact.executable,
        version=artifact.version,
        source_revision=artifact.source_revision,
        allowed_subcommands=((subcommand,),),
    )


def _authorizations(scenario, descriptor):
    return tuple(
        CodingTaskToolAuthorization(task.coding_task_id, (descriptor,))
        for task in scenario.coding_tasks
    )


def test_runtime_toolbundle_drift_is_rejected_before_agent_execution(tmp_path: Path) -> None:
    scenario, policies = diagnostic_inputs(max_attempts=1)
    artifact = _artifact()
    admitted_descriptor = _descriptor(artifact, "record-reuse")
    drifted_tool = _tool(artifact, "route")
    agent = _ToolAwareRecordingAgent()

    result = execute_diagnostic_run(
        DiagnosticRunRequest(
            benchmark_run_id="formal-tool-drift",
            scenario=scenario,
            task_position=1,
            work_root=tmp_path / "work",
            policies=policies,
            agent=agent,
            memory_mechanism=_DriftedToolMechanism(drifted_tool),
            execution_environment=SequencedEvaluationEnvironment(passing_attempt=1),
            feedback_projector=SanitizedFailureFeedbackProjector(),
            recorder=RunRecorder(tmp_path / "records"),
            verified_tool_artifacts=(artifact,),
            formal_tool_authorizations=_authorizations(scenario, admitted_descriptor),
        )
    )

    assert isinstance(result.raw_coding_task_result.outcome, ProtocolFailed)
    assert result.raw_coding_task_result.outcome.actor is IncidentActor.MECHANISM
    assert agent.start_count == 0


def test_admitted_descriptor_is_bound_into_the_task_environment_request(
    tmp_path: Path,
) -> None:
    scenario, policies = diagnostic_inputs(max_attempts=1)
    artifact = _artifact()
    descriptor = _descriptor(artifact, "record-reuse")
    agent = _ToolAwareRecordingAgent()
    environment = SequencedEvaluationEnvironment(passing_attempt=1)

    result = execute_diagnostic_run(
        DiagnosticRunRequest(
            benchmark_run_id="formal-tool-bound",
            scenario=scenario,
            task_position=1,
            work_root=tmp_path / "work",
            policies=policies,
            agent=agent,
            memory_mechanism=_DriftedToolMechanism(_tool(artifact, "record-reuse")),
            execution_environment=environment,
            feedback_projector=SanitizedFailureFeedbackProjector(),
            recorder=RunRecorder(tmp_path / "records"),
            verified_tool_artifacts=(artifact,),
            formal_tool_authorizations=_authorizations(scenario, descriptor),
        )
    )

    assert isinstance(result.raw_coding_task_result.outcome, Completed)
    assert environment.task_environment.open_request is not None
    assert environment.task_environment.open_request.authoritative_tool_descriptors == (descriptor,)
