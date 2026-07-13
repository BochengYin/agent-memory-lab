"""Provider-neutral CodingAgent and transport request/result models."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from pathlib import PurePosixPath

from agent_memory_lab.models.feedback import PublicFeedback
from agent_memory_lab.models.policies import AttemptPolicy


class AgentCapability(str, Enum):
    INSTRUCTIONS = "instructions"
    SKILLS = "skills"
    TOOLS = "tools"
    HOOKS = "hooks"
    SIDECARS = "sidecars"
    DURABLE_STATE = "durable_state"


class AgentPhaseTerminationReason(str, Enum):
    COMPLETED = "completed"
    TIMEOUT = "timeout"
    ERROR = "error"


class AgentPhaseErrorKind(str, Enum):
    PARSER = "parser"
    TRANSPORT = "transport"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class StartCodingTaskSessionRequest:
    benchmark_run_id: str
    scenario_id: str
    coding_task_id: str
    task_position: int
    initial_input: str
    agent_capabilities: frozenset[AgentCapability] = frozenset()

    def __post_init__(self) -> None:
        for name in (
            "benchmark_run_id",
            "scenario_id",
            "coding_task_id",
            "initial_input",
        ):
            if not getattr(self, name):
                raise ValueError(f"{name} must not be empty")
        if (
            isinstance(self.task_position, bool)
            or not isinstance(self.task_position, int)
            or self.task_position <= 0
        ):
            raise ValueError("task_position must be a positive integer")


@dataclass(frozen=True)
class AgentPhaseRequest:
    attempt_id: str
    input_text: str
    attempt_policy: AttemptPolicy
    public_feedback: PublicFeedback | None = None

    def __post_init__(self) -> None:
        if not self.attempt_id or not self.input_text:
            raise ValueError("attempt_id and input_text must not be empty")
        if (
            self.public_feedback is not None
            and self.input_text != self.public_feedback.rendered_text
        ):
            raise ValueError("feedback input text must be rendered from PublicFeedback")


@dataclass(frozen=True)
class AgentPhaseResult:
    agent_session_id: str
    attempt_id: str
    termination_reason: AgentPhaseTerminationReason
    model_turn_count: int = 0
    tool_action_count: int = 0
    error_kind: AgentPhaseErrorKind | None = None

    def __post_init__(self) -> None:
        if not self.agent_session_id or not self.attempt_id:
            raise ValueError("agent_session_id and attempt_id must not be empty")
        if not isinstance(self.termination_reason, AgentPhaseTerminationReason):
            raise ValueError("termination_reason must be an AgentPhaseTerminationReason")
        if self.error_kind is not None and not isinstance(self.error_kind, AgentPhaseErrorKind):
            raise ValueError("error_kind must be an AgentPhaseErrorKind or None")
        for field_name, value in (
            ("model_turn_count", self.model_turn_count),
            ("tool_action_count", self.tool_action_count),
        ):
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"{field_name} must be a non-negative integer")
        error_termination = self.termination_reason is AgentPhaseTerminationReason.ERROR
        if error_termination != (self.error_kind is not None):
            raise ValueError("error_kind must be present exactly for an error termination")


@dataclass(frozen=True)
class FinalizeCodingTaskSessionRequest:
    coding_task_id: str

    def __post_init__(self) -> None:
        if not self.coding_task_id:
            raise ValueError("coding_task_id must not be empty")


@dataclass(frozen=True)
class CodingTaskSessionSummary:
    agent_session_id: str
    coding_task_id: str
    finalized: bool
    model_usage: int

    def __post_init__(self) -> None:
        if not self.agent_session_id:
            raise ValueError("agent_session_id must not be empty")
        if not self.coding_task_id:
            raise ValueError("coding_task_id must not be empty")
        if isinstance(self.model_usage, bool) or self.model_usage != 0:
            raise ValueError("model_usage must be zero during local-only finalization")


@dataclass(frozen=True)
class AgentProcessRequest:
    arguments: tuple[str, ...]
    working_directory: PurePosixPath = PurePosixPath(".")
    environment: tuple[tuple[str, str], ...] = ()

    def __post_init__(self) -> None:
        if not self.arguments or any(not argument for argument in self.arguments):
            raise ValueError("arguments must contain non-empty process arguments")


@dataclass(frozen=True)
class AgentProcessResult:
    exit_code: int
    stdout: str
    stderr: str
