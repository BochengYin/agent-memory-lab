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
    RESOURCE_LIMIT = "resource_limit"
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
            if type(getattr(self, name)) is not str or not getattr(self, name):
                raise ValueError(f"{name} must be a non-empty string")
        if (
            isinstance(self.task_position, bool)
            or not isinstance(self.task_position, int)
            or self.task_position <= 0
        ):
            raise ValueError("task_position must be a positive integer")
        if type(self.agent_capabilities) is not frozenset or any(
            type(capability) is not AgentCapability for capability in self.agent_capabilities
        ):
            raise ValueError("agent_capabilities must be a frozenset of AgentCapability values")


@dataclass(frozen=True)
class AgentPhaseRequest:
    attempt_id: str
    input_text: str
    attempt_policy: AttemptPolicy
    public_feedback: PublicFeedback | None = None

    def __post_init__(self) -> None:
        for name in ("attempt_id", "input_text"):
            if type(getattr(self, name)) is not str or not getattr(self, name):
                raise ValueError(f"{name} must be a non-empty string")
        if type(self.attempt_policy) is not AttemptPolicy:
            raise ValueError("attempt_policy must be an AttemptPolicy")
        if self.public_feedback is not None and type(self.public_feedback) is not PublicFeedback:
            raise ValueError("public_feedback must be a PublicFeedback or None")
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
    model_turn_count_observed: bool = False
    tool_action_count_observed: bool = False

    def __post_init__(self) -> None:
        for name in ("agent_session_id", "attempt_id"):
            if type(getattr(self, name)) is not str or not getattr(self, name):
                raise ValueError(f"{name} must be a non-empty string")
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
        for field_name in (
            "model_turn_count_observed",
            "tool_action_count_observed",
        ):
            if type(getattr(self, field_name)) is not bool:
                raise ValueError(f"{field_name} must be a bool")
        for value_name, observed_name in (
            ("model_turn_count", "model_turn_count_observed"),
            ("tool_action_count", "tool_action_count_observed"),
        ):
            if not getattr(self, observed_name) and getattr(self, value_name) != 0:
                raise ValueError(f"unobserved {value_name} cannot contain a numeric claim")


@dataclass(frozen=True)
class FinalizeCodingTaskSessionRequest:
    coding_task_id: str

    def __post_init__(self) -> None:
        if type(self.coding_task_id) is not str or not self.coding_task_id:
            raise ValueError("coding_task_id must be a non-empty string")


@dataclass(frozen=True)
class CodingTaskSessionSummary:
    agent_session_id: str
    coding_task_id: str
    finalized: bool
    model_usage: int

    def __post_init__(self) -> None:
        for name in ("agent_session_id", "coding_task_id"):
            if type(getattr(self, name)) is not str or not getattr(self, name):
                raise ValueError(f"{name} must be a non-empty string")
        if type(self.finalized) is not bool:
            raise ValueError("finalized must be a bool")
        if type(self.model_usage) is not int or self.model_usage != 0:
            raise ValueError("model_usage must be zero during local-only finalization")


@dataclass(frozen=True)
class AgentProcessRequest:
    arguments: tuple[str, ...]
    working_directory: PurePosixPath = PurePosixPath(".")
    environment: tuple[tuple[str, str], ...] = ()

    def __post_init__(self) -> None:
        if (
            type(self.arguments) is not tuple
            or not self.arguments
            or any(type(argument) is not str or not argument for argument in self.arguments)
        ):
            raise ValueError("arguments must contain non-empty process arguments")
        if (
            type(self.working_directory) is not PurePosixPath
            or self.working_directory.is_absolute()
            or ".." in self.working_directory.parts
            or "\x00" in str(self.working_directory)
        ):
            raise ValueError("working_directory must be a strict relative POSIX path")
        if type(self.environment) is not tuple or any(
            type(entry) is not tuple
            or len(entry) != 2
            or type(entry[0]) is not str
            or not entry[0]
            or "=" in entry[0]
            or "\x00" in entry[0]
            or type(entry[1]) is not str
            or "\x00" in entry[1]
            for entry in self.environment
        ):
            raise ValueError("environment must be an immutable tuple of string pairs")


@dataclass(frozen=True)
class AgentProcessResult:
    exit_code: int
    stdout: str
    stderr: str

    def __post_init__(self) -> None:
        if type(self.exit_code) is not int:
            raise ValueError("exit_code must be an integer")
        for name in ("stdout", "stderr"):
            if type(getattr(self, name)) is not str:
                raise ValueError(f"{name} must be a string")
