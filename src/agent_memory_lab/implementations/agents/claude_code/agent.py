"""Claude Code CLI implementation of the provider-neutral CodingAgent contract."""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass

from agent_memory_lab.implementations.agents.claude_code.renderer import (
    ClaudeCodeAgentSetupRenderer,
)
from agent_memory_lab.interfaces.coding_agent import (
    AgentOutputParserError,
    AgentSessionContinuityError,
    AgentTransportError,
    CodingAgent,
    CodingAgentError,
    CodingTaskSession,
)
from agent_memory_lab.interfaces.execution_environment import (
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


@dataclass(frozen=True)
class _ParsedClaudeCodeTurn:
    session_id: str
    model_turn_count: int
    tool_action_count: int


class ClaudeCodeAgent(CodingAgent):
    """Create one resumable Claude Code provider session per CodingTask."""

    @property
    def capabilities(self) -> frozenset[AgentCapability]:
        capabilities = {
            AgentCapability.INSTRUCTIONS,
            AgentCapability.SKILLS,
            AgentCapability.HOOKS,
            AgentCapability.DURABLE_STATE,
        }
        if self._externally_sandboxed:
            capabilities.add(AgentCapability.TOOLS)
        return frozenset(capabilities)

    @property
    def setup_renderer(self) -> ClaudeCodeAgentSetupRenderer:
        return self._setup_renderer

    def __init__(
        self,
        *,
        executable: str = "claude",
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
        self._setup_renderer = ClaudeCodeAgentSetupRenderer(
            cadence_effect_evidence=hook_cadence_effect_evidence
        )

    def start_coding_task_session(
        self, request: StartCodingTaskSessionRequest
    ) -> CodingTaskSession:
        return _ClaudeCodeCodingTaskSession(
            logical_session_id=str(uuid.uuid4()),
            provider_session_id=str(uuid.uuid4()),
            coding_task_id=request.coding_task_id,
            initial_input=request.initial_input,
            executable=self._executable,
            model=self._model,
            externally_sandboxed=self._externally_sandboxed,
        )


class _ClaudeCodeCodingTaskSession(CodingTaskSession):
    def __init__(
        self,
        *,
        logical_session_id: str,
        provider_session_id: str,
        coding_task_id: str,
        initial_input: str,
        executable: str,
        model: str | None,
        externally_sandboxed: bool,
    ) -> None:
        self._logical_session_id = logical_session_id
        self._provider_session_id = provider_session_id
        self._coding_task_id = coding_task_id
        self._initial_input = initial_input
        self._executable = executable
        self._model = model
        self._externally_sandboxed = externally_sandboxed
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
            raise CodingAgentError("Claude Code CodingTask session is already finalized")
        if request.attempt_id in self._attempt_ids:
            raise CodingAgentError("Claude Code Attempt id has already been executed")
        if not self._provider_invocation_started and request.input_text != self._initial_input:
            raise CodingAgentError("first Claude Code phase must use the CodingTask initial input")

        arguments = self._build_arguments(request.input_text)
        self._provider_invocation_started = True
        self._attempt_ids.add(request.attempt_id)
        try:
            process_result = transport.execute_agent_process(
                AgentProcessRequest(
                    arguments=arguments,
                    environment=(
                        ("CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC", "1"),
                        ("DISABLE_AUTOUPDATER", "1"),
                    ),
                )
            )
        except AgentProcessOutputLimitExceeded:
            raise
        except ExecutionEnvironmentError:
            raise
        except Exception:
            raise AgentSessionContinuityError(
                "Claude Code provider session could not be proven"
            ) from None
        observed_session_id = _extract_claude_code_session_id_best_effort(process_result.stdout)
        if observed_session_id is None:
            raise AgentSessionContinuityError("Claude Code provider session could not be proven")
        if observed_session_id != self._provider_session_id:
            raise AgentSessionContinuityError(
                "Claude Code session identity changed during CodingTask"
            )
        if process_result.exit_code != 0:
            try:
                parsed = _parse_claude_code_turn(
                    process_result.stdout,
                    allow_result_error_flag=(transport.model_request_limit_exhausted),
                )
            except AgentOutputParserError as error:
                raise AgentTransportError(
                    "Claude Code process exited unsuccessfully",
                    safe_reason_code=error.safe_reason_code,
                ) from None
        else:
            parsed = _parse_claude_code_turn(process_result.stdout)
        if parsed.session_id != self._provider_session_id:
            raise AgentSessionContinuityError(
                "Claude Code session identity changed during CodingTask"
            )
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
            raise CodingAgentError(
                "Claude Code finalization CodingTask id does not match the session"
            )
        if self._final_summary is None:
            self._final_summary = CodingTaskSessionSummary(
                agent_session_id=self.agent_session_id,
                coding_task_id=self._coding_task_id,
                finalized=True,
                model_usage=0,
            )
        return self._final_summary

    def _build_arguments(self, input_text: str) -> tuple[str, ...]:
        permissions = (
            (
                "--permission-mode",
                "bypassPermissions",
                "--dangerously-skip-permissions",
            )
            if self._externally_sandboxed
            else ("--permission-mode", "dontAsk", "--tools=")
        )
        common = (
            "--print",
            "--output-format",
            "stream-json",
            "--verbose",
            "--include-hook-events",
            *permissions,
        )
        model = ("--model", self._model) if self._model is not None else ()
        session = (
            ("--resume", self._provider_session_id)
            if self._provider_invocation_started
            else ("--session-id", self._provider_session_id)
        )
        return (self._executable, *common, *model, *session, "--", input_text)


def _extract_claude_code_session_id_best_effort(output: str) -> str | None:
    session_ids: set[str] = set()
    for line in output.splitlines():
        try:
            event = json.loads(line)
        except (json.JSONDecodeError, TypeError):
            continue
        if not isinstance(event, dict):
            continue
        session_id = event.get("session_id")
        if isinstance(session_id, str) and session_id:
            session_ids.add(session_id)
    if len(session_ids) != 1:
        return None
    return next(iter(session_ids))


def _parse_claude_code_turn(
    output: str,
    *,
    allow_result_error_flag: bool = False,
) -> _ParsedClaudeCodeTurn:
    if type(allow_result_error_flag) is not bool:
        raise ValueError("allow_result_error_flag must be a bool")
    session_ids: set[str] = set()
    result_event: dict[str, object] | None = None
    tool_ids: set[str] = set()
    lines = output.splitlines()
    if not lines:
        raise AgentOutputParserError(
            "Claude Code output schema is invalid",
            safe_reason_code="event_schema_invalid",
        )
    try:
        for line in lines:
            event = json.loads(line)
            if not isinstance(event, dict) or not isinstance(event.get("type"), str):
                raise AgentOutputParserError(
                    "Claude Code output schema is invalid",
                    safe_reason_code="event_schema_invalid",
                )
            session_id = event.get("session_id")
            if session_id is not None:
                if not isinstance(session_id, str) or not session_id:
                    raise AgentOutputParserError(
                        "Claude Code output schema is invalid",
                        safe_reason_code="session_identity_invalid",
                    )
                session_ids.add(session_id)
            if event["type"] == "assistant":
                message = event.get("message")
                if not isinstance(message, dict):
                    raise AgentOutputParserError(
                        "Claude Code output schema is invalid",
                        safe_reason_code="tool_action_schema_invalid",
                    )
                content = message.get("content", [])
                if not isinstance(content, list):
                    raise AgentOutputParserError(
                        "Claude Code output schema is invalid",
                        safe_reason_code="tool_action_schema_invalid",
                    )
                for block in content:
                    if not isinstance(block, dict) or block.get("type") != "tool_use":
                        continue
                    tool_id = block.get("id")
                    if not isinstance(tool_id, str) or not tool_id:
                        raise AgentOutputParserError(
                            "Claude Code output schema is invalid",
                            safe_reason_code="tool_action_schema_invalid",
                        )
                    tool_ids.add(tool_id)
            elif event["type"] == "result":
                # Pinned Claude stream JSON can replay an identical terminal
                # object.  Collapse only exact replays; divergent terminals
                # remain an invalid provider response.
                if result_event is not None and event != result_event:
                    raise AgentOutputParserError(
                        "Claude Code output schema is invalid",
                        safe_reason_code="result_cardinality_invalid",
                    )
                if result_event is None:
                    result_event = event
        if len(session_ids) != 1:
            raise AgentOutputParserError(
                "Claude Code output schema is invalid",
                safe_reason_code="session_identity_invalid",
            )
        if result_event is None:
            raise AgentOutputParserError(
                "Claude Code output schema is invalid",
                safe_reason_code="result_cardinality_invalid",
            )
        result_session_id = result_event.get("session_id")
        subtype = result_event.get("subtype")
        model_turn_count = result_event.get("num_turns")
        if (
            (
                result_event.get("is_error") is not False
                and not (
                    allow_result_error_flag
                    and result_event.get("is_error") is True
                )
            )
            or not isinstance(subtype, str)
            or not subtype.startswith("success")
        ):
            raise AgentOutputParserError(
                "Claude Code output schema is invalid",
                safe_reason_code="result_status_invalid",
            )
        if result_session_id not in session_ids:
            raise AgentOutputParserError(
                "Claude Code output schema is invalid",
                safe_reason_code="session_identity_invalid",
            )
        if (
            isinstance(model_turn_count, bool)
            or not isinstance(model_turn_count, int)
            or model_turn_count <= 0
        ):
            raise AgentOutputParserError(
                "Claude Code output schema is invalid",
                safe_reason_code="model_turn_count_invalid",
            )
    except (json.JSONDecodeError, TypeError, ValueError):
        raise AgentOutputParserError(
            "Claude Code output schema is invalid",
            safe_reason_code="event_schema_invalid",
        ) from None
    return _ParsedClaudeCodeTurn(
        session_id=next(iter(session_ids)),
        model_turn_count=model_turn_count,
        tool_action_count=len(tool_ids),
    )
