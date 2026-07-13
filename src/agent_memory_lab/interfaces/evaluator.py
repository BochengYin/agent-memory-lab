"""Evaluator contract for building and normalizing one guard invocation."""

from abc import ABC, abstractmethod

from agent_memory_lab.models.benchmark import AuthoritativeGuardDescriptor
from agent_memory_lab.models.evaluation import TestOutcome


class Evaluator(ABC):
    @abstractmethod
    def build_process_arguments(self, guard: AuthoritativeGuardDescriptor) -> tuple[str, ...]:
        """Build the harness-owned command for one authoritative guard."""

    @abstractmethod
    def classify_completed_process(self, exit_code: int, output: str) -> TestOutcome:
        """Normalize a completed evaluator invocation without changing attribution."""
