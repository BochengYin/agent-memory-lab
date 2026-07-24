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


def _pytest_arguments(plan: RepositoryTestPlan, guard_id: str) -> tuple[str, ...]:
    selectors = (*plan.fail_to_pass, *plan.pass_to_pass)
    bare_names = tuple(selector for selector in selectors if re.fullmatch(r"\w+", selector))
    if not bare_names:
        return selectors
    if not plan.test_file_paths:
        raise ValueError(f"guard has bare pytest selectors but no test patch paths: {guard_id}")
    selected_names = list(bare_names)
    for selector in selectors:
        if "::" not in selector:
            continue
        name = selector.rsplit("::", 1)[-1].split("[", 1)[0]
        if re.fullmatch(r"\w+", name) and name not in selected_names:
            selected_names.append(name)
    return (
        *(str(path) for path in plan.test_file_paths),
        "-k",
        " or ".join(selected_names),
    )


def _django_test_label(value: str) -> str | None:
    value = value.strip()
    if "::" in value:
        path, *members = value.split("::")
        module = path[:-3] if path.endswith(".py") else path
        return ".".join((module.replace("/", "."), *members))
    match = re.fullmatch(r"([A-Za-z0-9_]+) \(([A-Za-z0-9_.]+)\)", value)
    if match is None:
        return value if re.fullmatch(r"[A-Za-z0-9_.]+", value) else None
    method, owner = match.groups()
    return owner if owner.endswith(f".{method}") else f"{owner}.{method}"


@dataclass(frozen=True)
class SWEBenchEvaluator(Evaluator):
    """Build argv-only invocations for a hash-pinned SWE-bench test patch."""

    def build_process_arguments(self, guard: AuthoritativeGuardDescriptor) -> tuple[str, ...]:
        plan = guard.repository_test
        if plan is None:
            raise ValueError(f"guard requires repository_test metadata: {guard.guard_id}")
        selectors = (*plan.fail_to_pass, *plan.pass_to_pass)
        if plan.runner is RepositoryTestRunner.SWEBENCH_PYTEST:
            return (
                "python",
                "-m",
                "pytest",
                "-q",
                "--no-header",
                "-p",
                "no:cacheprovider",
                *_pytest_arguments(plan, guard.guard_id),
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
