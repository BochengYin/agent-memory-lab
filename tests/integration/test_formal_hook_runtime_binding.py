from __future__ import annotations

from pathlib import Path, PurePosixPath

from agent_memory_lab.experiment_orchestrator.execute_diagnostic_run import (
    DiagnosticRunRequest,
    execute_diagnostic_run,
)
from agent_memory_lab.feedback.sanitized_failure_feedback import (
    SanitizedFailureFeedbackProjector,
)
from agent_memory_lab.implementations.agents.codex.renderer import (
    CodexAgentSetupRenderer,
)
from agent_memory_lab.interfaces.memory_mechanism import MemoryMechanism
from agent_memory_lab.models.agent import AgentCapability
from agent_memory_lab.models.agent_setup import (
    AgentHook,
    AgentHookBundle,
    AgentHookEvent,
    LocalHookHandler,
)
from agent_memory_lab.models.execution import (
    AuthoritativeHookDescriptor,
    CodingTaskHookAuthorization,
)
from agent_memory_lab.models.hook_dispatch import (
    HookCadenceEffectEvidence,
    HookEffectPolicy,
)
from agent_memory_lab.models.memory import (
    MemoryAuditPolicy,
    MemorySetupContext,
    MemorySetupPlan,
)
from agent_memory_lab.models.outcomes import Completed, IncidentActor, ProtocolFailed
from agent_memory_lab.run_records.recorder import RunRecorder
from tests.integration.test_diagnostic_run_multi_attempt import (
    RecordingAgent,
    SequencedEvaluationEnvironment,
    diagnostic_inputs,
)

_HOOK_CONTRACT_VERSION = "codex-cli-0.144.1-hooks"


def _cadence_evidence() -> HookCadenceEffectEvidence:
    return HookCadenceEffectEvidence(
        evidence_id="hook-live-v4",
        provider_id="codex",
        native_hook_contract_version=_HOOK_CONTRACT_VERSION,
        content_sha256=("7eebca5c8eb7e3379949a36ed3e285130654d3c34ce93bcdd0e1acca69bc249d"),
    )


class _HookAwareAgent(RecordingAgent):
    def __init__(self) -> None:
        super().__init__()
        self._renderer = CodexAgentSetupRenderer(cadence_effect_evidence=_cadence_evidence())

    @property
    def capabilities(self) -> frozenset[AgentCapability]:
        return frozenset({AgentCapability.HOOKS})

    @property
    def setup_renderer(self) -> CodexAgentSetupRenderer:
        return self._renderer


class _HookMechanism(MemoryMechanism):
    mechanism_id = "hook-memory"

    def __init__(self, bundle: AgentHookBundle) -> None:
        self._bundle = bundle

    def build_coding_task_setup(self, context: MemorySetupContext) -> MemorySetupPlan:
        return MemorySetupPlan(
            mechanism_id=self.mechanism_id,
            coding_task_id=context.coding_task_id,
            contributions=(self._bundle,),
            state_scopes=(),
            required_agent_capabilities=frozenset({AgentCapability.HOOKS}),
            audit_policy=MemoryAuditPolicy.NO_EXTERNAL_STATE,
        )


def _bundle(*, content: bytes) -> AgentHookBundle:
    return AgentHookBundle(
        contribution_id="hook-bundle",
        owner="hook-memory",
        hooks=(
            AgentHook(
                hook_id="context",
                event=AgentHookEvent.SESSION_START,
                handler=LocalHookHandler(
                    relative_path=PurePosixPath("hook-bundle/context.sh"),
                    content=content,
                    timeout_seconds=5,
                    effect_policy=HookEffectPolicy.CONTEXT_ONLY_READ_ONLY,
                ),
            ),
        ),
    )


def _authorizations(scenario, agent: _HookAwareAgent, bundle: AgentHookBundle):
    rendered = agent.setup_renderer.render_hook_bundle(bundle)
    descriptors = tuple(
        AuthoritativeHookDescriptor(
            contribution_id=bundle.contribution_id,
            provider_id=rendered.provider_id,
            resolved_hook=hook,
        )
        for hook in rendered.resolved_hooks
    )
    return tuple(
        CodingTaskHookAuthorization(task.coding_task_id, descriptors)
        for task in scenario.coding_tasks
    )


def test_formal_hook_drift_is_rejected_before_agent_execution(tmp_path: Path) -> None:
    scenario, policies = diagnostic_inputs(max_attempts=1)
    agent = _HookAwareAgent()
    admitted = _bundle(content=b"#!/bin/sh\nprintf admitted\\n\n")
    drifted = _bundle(content=b"#!/bin/sh\nprintf drifted\\n\n")

    result = execute_diagnostic_run(
        DiagnosticRunRequest(
            benchmark_run_id="formal-hook-drift",
            scenario=scenario,
            task_position=1,
            work_root=tmp_path / "work",
            policies=policies,
            agent=agent,
            memory_mechanism=_HookMechanism(drifted),
            execution_environment=SequencedEvaluationEnvironment(passing_attempt=1),
            feedback_projector=SanitizedFailureFeedbackProjector(),
            recorder=RunRecorder(tmp_path / "records"),
            formal_hook_authorizations=_authorizations(scenario, agent, admitted),
        )
    )

    assert isinstance(result.raw_coding_task_result.outcome, ProtocolFailed)
    assert result.raw_coding_task_result.outcome.actor is IncidentActor.MECHANISM
    assert agent.start_count == 0


def test_admitted_hook_is_bound_privately_into_the_task_environment_request(
    tmp_path: Path,
) -> None:
    scenario, policies = diagnostic_inputs(max_attempts=1)
    agent = _HookAwareAgent()
    bundle = _bundle(content=b"#!/bin/sh\nprintf admitted\\n\n")
    environment = SequencedEvaluationEnvironment(passing_attempt=1)

    result = execute_diagnostic_run(
        DiagnosticRunRequest(
            benchmark_run_id="formal-hook-bound",
            scenario=scenario,
            task_position=1,
            work_root=tmp_path / "work",
            policies=policies,
            agent=agent,
            memory_mechanism=_HookMechanism(bundle),
            execution_environment=environment,
            feedback_projector=SanitizedFailureFeedbackProjector(),
            recorder=RunRecorder(tmp_path / "records"),
            formal_hook_authorizations=_authorizations(scenario, agent, bundle),
        )
    )

    assert isinstance(result.raw_coding_task_result.outcome, Completed)
    open_request = environment.task_environment.open_request
    assert open_request is not None
    assert open_request.coding_task_id == scenario.coding_tasks[0].coding_task_id
    assert len(open_request.authoritative_hook_handlers) == 1
    handler_binding = open_request.authoritative_hook_handlers[0]
    assert handler_binding.source_file_seal.mode == 0o555
    assert handler_binding.host_source not in tuple(
        binding.host_source for binding in open_request.memory_mount_bindings
    )
    assert (
        handler_binding.descriptor
        == _authorizations(
            scenario,
            agent,
            bundle,
        )[
            0
        ].descriptors[0]
    )
