"""SWE-bench command construction and result normalization."""

from __future__ import annotations

import re
from dataclasses import dataclass

from agent_memory_lab.interfaces.evaluator import Evaluator
from agent_memory_lab.models.benchmark import (
    AuthoritativeGuardDescriptor,
    RepositoryTestPlan,
    RepositoryTestRunner,
)
from agent_memory_lab.models.evaluation import TestOutcome
from agent_memory_lab.models.learning_feedback import EvaluationPartition

_SWE_CONTEXT_PSEUDO_NODE_MARKERS = frozenset({"context", "having"})


def _partition_selectors(
    plan: RepositoryTestPlan,
    partition: EvaluationPartition | None,
) -> tuple[str, ...]:
    if partition is None:
        return (*plan.fail_to_pass, *plan.pass_to_pass)
    if type(partition) is not EvaluationPartition:
        raise ValueError("partition must be an EvaluationPartition or None")
    selectors = (
        plan.fail_to_pass
        if partition is EvaluationPartition.TARGET
        else plan.pass_to_pass
    )
    if not selectors:
        raise ValueError(f"repository test plan has no {partition.value} selectors")
    return selectors


def _pytest_arguments(
    plan: RepositoryTestPlan,
    guard_id: str,
    partition: EvaluationPartition | None,
) -> tuple[str, ...]:
    selectors = _partition_selectors(plan, partition)
    selected_names: list[str] = []
    direct_selectors: list[str] = []
    has_bare_names = False
    for selector in selectors:
        if re.fullmatch(r"\w+", selector):
            has_bare_names = True
            if selector not in selected_names:
                selected_names.append(selector)
            continue
        if "::" in selector:
            raw_path, *members = selector.split("::")
            if raw_path.endswith(".py"):
                final_member = members[-1]
                if (
                    len(members) == 2
                    and members[0] in _SWE_CONTEXT_PSEUDO_NODE_MARKERS
                ):
                    fallback = "::".join((raw_path, final_member))
                    if fallback not in direct_selectors:
                        direct_selectors.append(fallback)
                    continue
                if final_member.count("[") > final_member.count("]"):
                    name = final_member.split("[", 1)[0]
                    if re.fullmatch(r"\w+", name):
                        fallback = "::".join((raw_path, *members[:-1], name))
                        if fallback not in direct_selectors:
                            direct_selectors.append(fallback)
                        continue
                if selector not in direct_selectors:
                    direct_selectors.append(selector)
                    continue
        if selector.endswith(".py") and "::" not in selector:
            if selector not in direct_selectors:
                direct_selectors.append(selector)
            continue
        direct_selectors.append(selector)
    test_paths: list[str] = []
    if has_bare_names:
        matching_paths = [
            str(path) for path in plan.test_file_paths if path.stem in selected_names
        ]
        test_paths = matching_paths or [str(path) for path in plan.test_file_paths]
    if selected_names and not test_paths:
        raise ValueError(f"guard has bare pytest selectors but no test patch paths: {guard_id}")
    if not test_paths:
        return tuple(direct_selectors)
    if not selected_names:
        return (*test_paths, *direct_selectors)
    for selector in direct_selectors:
        if selector.endswith(".py") and "::" not in selector:
            raise ValueError(
                f"guard mixes a bare pytest name with a whole-file selector: {guard_id}"
            )
        if "::" in selector:
            name = selector.rsplit("::", 1)[1].split("[", 1)[0]
            if re.fullmatch(r"\w+", name) and name not in selected_names:
                selected_names.append(name)
    return (
        *test_paths,
        *direct_selectors,
        "-k",
        " or ".join(selected_names),
    )


def _django_test_label(value: str) -> str | None:
    value = value.strip()
    if "::" in value:
        path, *members = value.split("::")
        module = path[:-3] if path.endswith(".py") else path
        if module.startswith("tests/"):
            module = module[len("tests/") :]
        return ".".join((module.replace("/", "."), *members))
    match = re.fullmatch(r"([A-Za-z0-9_]+) \(([A-Za-z0-9_.]+)\)", value)
    if match is None:
        return value if re.fullmatch(r"[A-Za-z0-9_.]+", value) else None
    method, owner = match.groups()
    return owner if owner.endswith(f".{method}") else f"{owner}.{method}"


@dataclass(frozen=True)
class SWEBenchEvaluator(Evaluator):
    """Build argv-only invocations for a hash-pinned SWE-bench test patch."""

    def build_process_arguments(
        self,
        guard: AuthoritativeGuardDescriptor,
        *,
        partition: EvaluationPartition | None = None,
    ) -> tuple[str, ...]:
        plan = guard.repository_test
        if plan is None:
            raise ValueError(f"guard requires repository_test metadata: {guard.guard_id}")
        selectors = _partition_selectors(plan, partition)
        if plan.runner is RepositoryTestRunner.SWEBENCH_PYTEST:
            return (
                "python",
                "-m",
                "pytest",
                "-q",
                "--no-header",
                "-p",
                "no:cacheprovider",
                *_pytest_arguments(plan, guard.guard_id, partition),
            )
        if plan.runner is RepositoryTestRunner.SWEBENCH_DJANGO:
            labels = tuple(
                label for selector in selectors if (label := _django_test_label(selector))
            )
            if not labels:
                raise ValueError(f"guard has no executable Django selectors: {guard.guard_id}")
            return (
                "python",
                "tests/runtests.py",
                "--settings=test_sqlite",
                "--parallel=1",
                "-v",
                "1",
                *labels,
            )
        raise ValueError(f"unsupported repository test runner: {plan.runner}")

    def classify_completed_process(self, exit_code: int, output: str) -> TestOutcome:
        del output
        if exit_code == 0:
            return TestOutcome.PASS
        if exit_code in {1, 5}:
            return TestOutcome.FAIL
        return TestOutcome.ERROR
