"""Codex CLI implementation of the provider-neutral CodingAgent contract."""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass

from agent_memory_lab.implementations.agents.codex.renderer import CodexAgentSetupRenderer
from agent_memory_lab.interfaces.coding_agent import (
    AgentOutputParserError,
    AgentSessionContinuityError,
    AgentTransportError,
    CodingAgent,
    CodingAgentError,
    CodingTaskSession,
)
from agent_memory_lab.interfaces.execution_environment import (
    AgentProcessDeadlineExceeded,
    AgentProcessOutputLimitExceeded,
    ExecutionEnvironmentError,
)
from agent_memory_lab.interfaces.transport import AgentProcessTransport
from agent_memory_lab.models.agent import (
    AgentCapability,
    AgentPhaseRequest,
    AgentPhaseResult,
    AgentPhaseTerminationReason,
    AgentProcessRequest,
    CodingTaskSessionSummary,
    FinalizeCodingTaskSessionRequest,
    StartCodingTaskSessionRequest,
)
from agent_memory_lab.models.hook_dispatch import HookCadenceEffectEvidence

_TOOL_ITEM_TYPES = frozenset(
    {
        "collab_tool_call",
        "command_execution",
        "file_change",
        "mcp_tool_call",
        "tool_call",
    }
)
_NON_TOOL_ITEM_TYPES = frozenset(
    {
        "agent_message",
        "error",
        "reasoning",
        "todo_list",
        "web_search",
    }
)
_KNOWN_ITEM_TYPES = _TOOL_ITEM_TYPES | _NON_TOOL_ITEM_TYPES
_ITEM_LIFECYCLE_EVENT_TYPES = frozenset(
    {
        "item.started",
        "item.updated",
        "item.completed",
    }
)


@dataclass(frozen=True)
class _ParsedCodexTurn:
    thread_id: str
    model_turn_count: int
    tool_action_count: int


class CodexCodingAgent(CodingAgent):
    """Create one resumable Codex CLI thread per logical CodingTask session."""

    @property
    def capabilities(self) -> frozenset[AgentCapability]:
        # Native hook hash trust is intentionally not admitted until the frozen
        # Codex hook feasibility gate has positive evidence.
        capabilities = {
            AgentCapability.INSTRUCTIONS,
            AgentCapability.SKILLS,
            AgentCapability.DURABLE_STATE,
        }
        if self._hook_cadence_effect_evidence is not None:
            capabilities.add(AgentCapability.HOOKS)
        if self._externally_sandboxed:
            capabilities.add(AgentCapability.TOOLS)
        return frozenset(capabilities)

    @property
    def setup_renderer(self) -> CodexAgentSetupRenderer:
        return self._setup_renderer

    def __init__(
        self,
        *,
        executable: str = "codex",
        model: str | None = None,
        externally_sandboxed: bool = False,
        hook_cadence_effect_evidence: HookCadenceEffectEvidence | None = None,
    ) -> None:
        if not executable or "\x00" in executable:
            raise ValueError("executable must be a non-empty process argument")
        if model is not None and (not model or "\x00" in model):
            raise ValueError("model must be a non-empty process argument or None")
        if type(externally_sandboxed) is not bool:
            raise ValueError("externally_sandboxed must be a boolean")
        self._executable = executable
        self._model = model
        self._externally_sandboxed = externally_sandboxed
        self._setup_renderer = CodexAgentSetupRenderer(
            cadence_effect_evidence=hook_cadence_effect_evidence
        )
        self._hook_cadence_effect_evidence = hook_cadence_effect_evidence

    def start_coding_task_session(
        self, request: StartCodingTaskSessionRequest
    ) -> CodingTaskSession:
        return _CodexCodingTaskSession(
            logical_session_id=str(uuid.uuid4()),
            coding_task_id=request.coding_task_id,
            initial_input=request.initial_input,
            executable=self._executable,
            model=self._model,
            externally_sandboxed=self._externally_sandboxed,
        )


class _CodexCodingTaskSession(CodingTaskSession):
    def __init__(
        self,
        *,
        logical_session_id: str,
        coding_task_id: str,
        initial_input: str,
        executable: str,
        model: str | None,
        externally_sandboxed: bool,
    ) -> None:
        self._logical_session_id = logical_session_id
        self._coding_task_id = coding_task_id
        self._initial_input = initial_input
        self._executable = executable
        self._model = model
        self._externally_sandboxed = externally_sandboxed
        self._provider_thread_id: str | None = None
        self._provider_invocation_started = False
        self._attempt_ids: set[str] = set()
        self._final_summary: CodingTaskSessionSummary | None = None

    @property
    def agent_session_id(self) -> str:
        return self._logical_session_id

    def run_agent_phase(
        self, request: AgentPhaseRequest, transport: AgentProcessTransport
    ) -> AgentPhaseResult:
        if self._final_summary is not None:
            raise CodingAgentError("Codex CodingTask session is already finalized")
        if request.attempt_id in self._attempt_ids:
            raise CodingAgentError("Codex Attempt id has already been executed")
        if not self._provider_invocation_started and request.input_text != self._initial_input:
            raise CodingAgentError("first Codex phase must use the CodingTask initial input")
        if self._provider_invocation_started and self._provider_thread_id is None:
            raise AgentSessionContinuityError(
                "Codex provider thread could not be proven after its first invocation"
            )
        arguments = self._build_arguments(request.input_text)
        self._provider_invocation_started = True
        self._attempt_ids.add(request.attempt_id)
        try:
            process_result = transport.execute_agent_process(
                AgentProcessRequest(arguments=arguments)
            )
        except (AgentProcessDeadlineExceeded, AgentProcessOutputLimitExceeded) as error:
            observed_thread_id = _extract_thread_id_best_effort(error.partial_stdout)
            if observed_thread_id is not None:
                if self._provider_thread_id is None:
                    self._provider_thread_id = observed_thread_id
                elif observed_thread_id != self._provider_thread_id:
                    raise AgentSessionContinuityError(
                        "Codex thread identity changed during CodingTask"
                    ) from None
            raise
        except ExecutionEnvironmentError:
            raise
        except CodingAgentError:
            raise
        except Exception as error:
            raise AgentTransportError("Codex process transport failed") from error

        observed_thread_id = _extract_thread_id_best_effort(process_result.stdout)
        if process_result.exit_code != 0 and observed_thread_id is None:
            raise AgentTransportError("Codex process exited unsuccessfully")
        if observed_thread_id is None:
            raise AgentSessionContinuityError("Codex provider thread could not be proven")
        if self._provider_thread_id is None:
            self._provider_thread_id = observed_thread_id
        elif observed_thread_id != self._provider_thread_id:
            raise AgentSessionContinuityError("Codex thread identity changed during CodingTask")
        if process_result.exit_code != 0:
            if not transport.model_request_limit_exhausted:
                raise AgentTransportError("Codex process exited unsuccessfully")
            try:
                parsed = _parse_codex_turn(
                    process_result.stdout,
                    allow_failed_turn=True,
                )
            except AgentOutputParserError as error:
                raise AgentTransportError(
                    "Codex process exited unsuccessfully",
                    safe_reason_code=error.safe_reason_code,
                ) from None
        else:
            parsed = _parse_codex_turn(process_result.stdout)
        if parsed.thread_id != self._provider_thread_id:
            raise AgentSessionContinuityError("Codex thread identity changed during CodingTask")
        return AgentPhaseResult(
            agent_session_id=self.agent_session_id,
            attempt_id=request.attempt_id,
            termination_reason=AgentPhaseTerminationReason.COMPLETED,
            model_turn_count=parsed.model_turn_count,
            tool_action_count=parsed.tool_action_count,
            model_turn_count_observed=True,
            tool_action_count_observed=True,
        )

    def finalize(
        self, request: FinalizeCodingTaskSessionRequest, transport: AgentProcessTransport
    ) -> CodingTaskSessionSummary:
        del transport
        if request.coding_task_id != self._coding_task_id:
            raise CodingAgentError("Codex finalization CodingTask id does not match the session")
        if self._final_summary is None:
            self._final_summary = CodingTaskSessionSummary(
                agent_session_id=self.agent_session_id,
                coding_task_id=self._coding_task_id,
                finalized=True,
                model_usage=0,
            )
        return self._final_summary

    def _build_arguments(self, input_text: str) -> tuple[str, ...]:
        sandbox = "workspace-write" if self._externally_sandboxed else "read-only"
        safety = (
            "--ask-for-approval",
            "never",
            "--sandbox",
            sandbox,
        )
        common = (
            "--json",
            "--ignore-user-config",
            "--skip-git-repo-check",
        )
        model = ("--model", self._model) if self._model is not None else ()
        if self._provider_thread_id is None:
            return (
                self._executable,
                *safety,
                "exec",
                *common,
                *model,
                "--",
                input_text,
            )
        return (
            self._executable,
            *safety,
            "exec",
            "resume",
            *common,
            *model,
            self._provider_thread_id,
            "--",
            input_text,
        )


def _extract_thread_id_best_effort(output: str) -> str | None:
    observed: str | None = None
    for line in output.splitlines():
        try:
            event = json.loads(line)
        except (json.JSONDecodeError, TypeError):
            continue
        if not isinstance(event, dict) or event.get("type") != "thread.started":
            continue
        thread_id = event.get("thread_id")
        if not isinstance(thread_id, str) or not thread_id:
            continue
        if observed is not None and observed != thread_id:
            return None
        observed = thread_id
    return observed


def _parse_codex_turn(
    output: str,
    *,
    allow_failed_turn: bool = False,
) -> _ParsedCodexTurn:
    thread_id: str | None = None
    completed_turns = 0
    failed_turns = 0
    tool_item_ids: set[str] = set()
    lines = output.splitlines()
    if not lines:
        raise AgentOutputParserError(
            "Codex output schema is invalid",
            safe_reason_code="event_schema_invalid",
        )
    for line in lines:
        try:
            event = json.loads(line)
        except (json.JSONDecodeError, TypeError):
            raise AgentOutputParserError(
                "Codex output schema is invalid",
                safe_reason_code="event_schema_invalid",
            ) from None
        if not isinstance(event, dict) or not isinstance(event.get("type"), str):
            raise AgentOutputParserError(
                "Codex output schema is invalid",
                safe_reason_code="event_schema_invalid",
            )
        event_type = event["type"]
        if event_type == "thread.started":
            observed = event.get("thread_id")
            if not isinstance(observed, str) or not observed:
                raise AgentOutputParserError(
                    "Codex output schema is invalid",
                    safe_reason_code="session_identity_invalid",
                )
            if thread_id is not None and thread_id != observed:
                raise AgentOutputParserError(
                    "Codex output schema is invalid",
                    safe_reason_code="session_identity_invalid",
                )
            thread_id = observed
        elif event_type == "turn.completed":
            completed_turns += 1
        elif event_type == "turn.failed":
            failed_turns += 1
        elif event_type in _ITEM_LIFECYCLE_EVENT_TYPES:
            item = event.get("item")
            if not isinstance(item, dict):
                raise AgentOutputParserError(
                    "Codex output schema is invalid",
                    safe_reason_code="tool_action_schema_invalid",
                )
            item_type = item.get("type")
            if item_type not in _KNOWN_ITEM_TYPES:
                raise AgentOutputParserError(
                    "Codex output schema is invalid",
                    safe_reason_code="tool_action_schema_invalid",
                )
            if item_type not in _TOOL_ITEM_TYPES:
                continue
            item_id = item.get("id")
            if not isinstance(item_id, str) or not item_id:
                raise AgentOutputParserError(
                    "Codex output schema is invalid",
                    safe_reason_code="tool_action_schema_invalid",
                )
            tool_item_ids.add(item_id)
    if thread_id is None:
        raise AgentOutputParserError(
            "Codex output schema is invalid",
            safe_reason_code="session_identity_invalid",
        )
    terminal_turns = completed_turns + failed_turns
    if terminal_turns != 1 or (failed_turns and not allow_failed_turn):
        raise AgentOutputParserError(
            "Codex output schema is invalid",
            safe_reason_code="model_turn_count_invalid",
        )
    return _ParsedCodexTurn(
        thread_id=thread_id,
        model_turn_count=terminal_turns,
        tool_action_count=len(tool_item_ids),
    )
