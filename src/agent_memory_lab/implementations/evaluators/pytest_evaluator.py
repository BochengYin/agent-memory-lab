"""Pytest command construction and result normalization."""

from dataclasses import dataclass
from pathlib import PurePosixPath

from agent_memory_lab.interfaces.evaluator import Evaluator
from agent_memory_lab.models.benchmark import AuthoritativeGuardDescriptor
from agent_memory_lab.models.evaluation import TestOutcome
from agent_memory_lab.models.learning_feedback import EvaluationPartition


@dataclass(frozen=True)
class PytestEvaluator(Evaluator):
    def build_process_arguments(
        self,
        guard: AuthoritativeGuardDescriptor,
        *,
        partition: EvaluationPartition | None = None,
    ) -> tuple[str, ...]:
        if partition is not None:
            raise ValueError("partitioned evaluation requires SWEBenchEvaluator")
        if guard.repository_test is not None:
            raise ValueError(f"repository test guard requires SWEBenchEvaluator: {guard.guard_id}")
        selector_parts = guard.selector.split("::", maxsplit=1)
        if PurePosixPath(selector_parts[0]).name != guard.evaluator_mount_path.name:
            raise ValueError(f"guard selector does not name its mounted source: {guard.guard_id}")
        selector = str(guard.evaluator_mount_path)
        if len(selector_parts) == 2:
            selector = f"{selector}::{selector_parts[1]}"
        return (
            "python",
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            selector,
        )

    def classify_completed_process(
        self,
        exit_code: int,
        output: str,
        *,
        guard: AuthoritativeGuardDescriptor,
        partition: EvaluationPartition | None = None,
    ) -> TestOutcome:
        del guard, partition
        if exit_code == 0:
            if " xfailed" in output:
                return TestOutcome.XFAIL
            if " skipped" in output:
                return TestOutcome.SKIP
            return TestOutcome.PASS
        if exit_code == 1:
            return TestOutcome.FAIL
        if exit_code == 5:
            return TestOutcome.NOT_COLLECTED
        return TestOutcome.ERROR
