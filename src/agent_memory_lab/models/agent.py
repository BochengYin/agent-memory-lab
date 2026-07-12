"""Provider-neutral CodingAgent and transport request/result models."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from pathlib import PurePosixPath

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


@dataclass(frozen=True)
class StartCodingTaskSessionRequest:
    benchmark_run_id: str
    scenario_id: str
    coding_task_id: str
    task_position: int
    initial_input: str
    agent_capabilities: frozenset[AgentCapability] = frozenset()


@dataclass(frozen=True)
class AgentPhaseRequest:
    attempt_id: str
    input_text: str
    attempt_policy: AttemptPolicy


@dataclass(frozen=True)
class AgentPhaseResult:
    agent_session_id: str
    attempt_id: str
    termination_reason: AgentPhaseTerminationReason
    model_turn_count: int = 0
    tool_action_count: int = 0


@dataclass(frozen=True)
class FinalizeCodingTaskSessionRequest:
    coding_task_id: str


@dataclass(frozen=True)
class CodingTaskSessionSummary:
    agent_session_id: str
    coding_task_id: str
    finalized: bool
    model_usage: int

    def __post_init__(self) -> None:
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
