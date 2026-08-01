"""Immutable benchmark, scenario, CodingTask, and guard models."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from agent_memory_lab.models.evaluation import EvaluationInvocationPlan

from agent_memory_lab.models.feedback import FeedbackPolicy
from agent_memory_lab.models.learning_protocol import LearningEvaluationPolicy
from agent_memory_lab.models.policies import AttemptPolicy, PhaseDeadlinePolicy


class CodeStatePolicy(str, Enum):
    RESET = "reset"
    CONTINUE = "continue"


class GuardVisibility(str, Enum):
    VISIBLE = "visible"
    HIDDEN = "hidden"


class GuardRole(str, Enum):
    TARGET = "target"
    REGRESSION = "regression"
    BOTH = "both"


class FlakyPolicy(str, Enum):
    STABLE = "stable"
    EXCLUDED = "excluded"


class ExpectedEvaluationPhase(str, Enum):
    PRE_SETUP = "pre_setup"
    TASK_ENTRY = "task_entry"
    ATTEMPT = "attempt"
    ALL_SNAPSHOTS = "all_snapshots"


class RepositoryTestRunner(str, Enum):
    SWEBENCH_DJANGO = "swebench_django"
    SWEBENCH_PYTEST = "swebench_pytest"


@dataclass(frozen=True)
class TaskRepositorySource:
    bundle_path: PurePosixPath
    content_sha256: str
    revision: str
    upstream_revision: str

    def __post_init__(self) -> None:
        required_root = PurePosixPath("private/repository_bundles")
        if (
            not isinstance(self.bundle_path, PurePosixPath)
            or self.bundle_path.is_absolute()
            or ".." in self.bundle_path.parts
            or not self.bundle_path.is_relative_to(required_root)
        ):
            raise ValueError(
                "bundle_path must be a safe path under private/repository_bundles"
            )
        if (
            not isinstance(self.content_sha256, str)
            or len(self.content_sha256) != 64
            or any(character not in "0123456789abcdef" for character in self.content_sha256)
        ):
            raise ValueError("content_sha256 must be a lowercase SHA-256 digest")
        for field_name, revision in (
            ("revision", self.revision),
            ("upstream_revision", self.upstream_revision),
        ):
            if not isinstance(revision, str) or len(revision) != 40 or any(
                character not in "0123456789abcdef" for character in revision
            ):
                raise ValueError(f"{field_name} must be a lowercase 40-character Git object id")


@dataclass(frozen=True)
class RepositoryTestPlan:
    runner: RepositoryTestRunner
    fail_to_pass: tuple[str, ...]
    pass_to_pass: tuple[str, ...] = ()
    test_file_paths: tuple[PurePosixPath, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.runner, RepositoryTestRunner):
            raise ValueError("runner must be a RepositoryTestRunner")
        if not self.fail_to_pass:
            raise ValueError("fail_to_pass must not be empty")
        for field_name, values in (
            ("fail_to_pass", self.fail_to_pass),
            ("pass_to_pass", self.pass_to_pass),
        ):
            if not isinstance(values, tuple) or any(
                not isinstance(value, str)
                or not value.strip()
                or "\x00" in value
                or value.startswith("-")
                for value in values
            ):
                raise ValueError(
                    f"{field_name} must contain non-empty, non-option string selectors"
                )
        if not isinstance(self.test_file_paths, tuple) or any(
            not isinstance(path, PurePosixPath)
            or path.is_absolute()
            or ".." in path.parts
            or path.suffix != ".py"
            or not (
                "tests" in path.parts
                or path.name.startswith("test_")
                or path.name == "conftest.py"
            )
            for path in self.test_file_paths
        ):
            raise ValueError("test_file_paths must contain safe relative Python test paths")


@dataclass(frozen=True)
class CodingTask:
    coding_task_id: str
    position: int
    specification_path: PurePosixPath
    specification: str
    reference_solution_path: PurePosixPath | None = None
    repository_source: TaskRepositorySource | None = None


@dataclass(frozen=True)
class AuthoritativeGuardDescriptor:
    guard_id: str
    visibility: GuardVisibility
    source_path: PurePosixPath
    content_sha256: str
    evaluator_mount_path: PurePosixPath
    selector: str
    role: GuardRole
    flaky_policy: FlakyPolicy
    expected_phase: ExpectedEvaluationPhase
    active_task_positions: tuple[int, ...] | None = None
    repository_test: RepositoryTestPlan | None = None

    def __post_init__(self) -> None:
        positions = self.active_task_positions
        if positions is None:
            return
        if not isinstance(positions, tuple) or not positions:
            raise ValueError("active_task_positions must be a non-empty tuple")
        if any(
            isinstance(position, bool) or not isinstance(position, int) or position <= 0
            for position in positions
        ):
            raise ValueError("active_task_positions must contain positive integers")
        if positions != tuple(sorted(set(positions))):
            raise ValueError("active_task_positions must be sorted and unique")

    def is_active_for_task(self, task_position: int) -> bool:
        return self.active_task_positions is None or task_position in self.active_task_positions


@dataclass(frozen=True)
class RepositoryScenario:
    schema_version: int
    scenario_id: str
    version: str
    source_revision: str
    bundle_root: Path
    repository_source_path: PurePosixPath
    code_state_policy: CodeStatePolicy
    coding_tasks: tuple[CodingTask, ...]
    authoritative_guards: tuple[AuthoritativeGuardDescriptor, ...]
    evaluation_invocation_plan: EvaluationInvocationPlan
    candidate_python_path: PurePosixPath = PurePosixPath(".")

    def guards_for_task(self, task_position: int) -> tuple[AuthoritativeGuardDescriptor, ...]:
        if task_position not in {task.position for task in self.coding_tasks}:
            raise ValueError(f"unknown CodingTask position: {task_position}")
        return tuple(
            guard for guard in self.authoritative_guards if guard.is_active_for_task(task_position)
        )

    def evaluation_invocation_plan_for_task(self, task_position: int) -> EvaluationInvocationPlan:
        from agent_memory_lab.models.evaluation import EvaluationInvocationPlan

        return EvaluationInvocationPlan.sequential(self.guards_for_task(task_position))

    def learning_evaluation_invocation_plan_for_task(
        self,
        task_position: int,
    ) -> EvaluationInvocationPlan:
        """Build the learning-v1 target/regression plan without changing legacy plans."""

        from agent_memory_lab.models.evaluation import EvaluationInvocationPlan

        return EvaluationInvocationPlan.learning_target_regression(
            self.guards_for_task(task_position)
        )


@dataclass(frozen=True)
class RepositoryScenarioReference:
    scenario_id: str
    content_sha256: str


@dataclass(frozen=True)
class BenchmarkSuite:
    schema_version: int
    benchmark_id: str
    suite_id: str
    version: str
    scoring_protocol_id: str
    feedback_policy: FeedbackPolicy
    repository_scenarios: tuple[RepositoryScenarioReference, ...]
    attempt_policy: AttemptPolicy
    phase_deadline_policy: PhaseDeadlinePolicy


@dataclass(frozen=True)
class LearningBenchmarkSuite:
    """A schema-2 suite for failure diagnosis, capture, and later reuse."""

    schema_version: int
    benchmark_id: str
    suite_id: str
    version: str
    scoring_protocol_id: str
    repository_scenarios: tuple[RepositoryScenarioReference, ...]
    learning_policy: LearningEvaluationPolicy
    phase_deadline_policy: PhaseDeadlinePolicy


BenchmarkSuiteDefinition = BenchmarkSuite | LearningBenchmarkSuite


@dataclass(frozen=True)
class ExpandedBenchmarkSuite:
    suite: BenchmarkSuiteDefinition
    repository_scenarios: tuple[RepositoryScenario, ...]
    is_subset: bool


@dataclass(frozen=True)
class MaterializedCodingTask:
    coding_task: CodingTask
    root: Path
    candidate_source: Path
    specification_file: Path
    visible_guard_files: tuple[Path, ...]
    visible_guard_root: Path | None = None
