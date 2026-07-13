"""High-level execution-environment requests and finalization evidence."""

from dataclasses import dataclass
from pathlib import Path

from agent_memory_lab.models.agent import CodingTaskSessionSummary
from agent_memory_lab.models.policies import AttemptPolicy, PhaseDeadlinePolicy


@dataclass(frozen=True)
class OpenCodingTaskEnvironmentRequest:
    candidate_source: Path


@dataclass(frozen=True)
class OpenAgentPhaseRequest:
    attempt_id: str
    attempt_policy: AttemptPolicy
    phase_deadline_policy: PhaseDeadlinePolicy

    def __post_init__(self) -> None:
        if not self.attempt_id:
            raise ValueError("attempt_id must not be empty")


@dataclass(frozen=True)
class OpenFinalizationPhaseRequest:
    coding_task_id: str
    phase_deadline_policy: PhaseDeadlinePolicy

    def __post_init__(self) -> None:
        if not self.coding_task_id:
            raise ValueError("coding_task_id must not be empty")


@dataclass(frozen=True)
class FinalizationEvidence:
    task_position: int
    session_summary: CodingTaskSessionSummary
    finalize_call_count: int
    candidate_code_read_only: bool
    network_disabled: bool
    model_gateway_available: bool

    def __post_init__(self) -> None:
        if self.task_position <= 0:
            raise ValueError("task_position must be positive")
        if self.finalize_call_count != 1:
            raise ValueError("finalize_call_count must be exactly one")
        if not self.candidate_code_read_only or not self.network_disabled:
            raise ValueError("finalization must be read-only and network-free")
        if self.model_gateway_available or self.session_summary.model_usage != 0:
            raise ValueError("finalization cannot have a model grant or model usage")
