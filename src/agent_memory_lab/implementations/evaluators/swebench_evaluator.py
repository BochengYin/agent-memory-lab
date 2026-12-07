"""SWE-bench command construction and result normalization."""

from __future__ import annotations

import json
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
_DJANGO_LABEL_SEGMENT_START = "__agent_memory_lab_django_label_start__:"
_DJANGO_LABEL_SEGMENT_END = "__agent_memory_lab_django_label_end__:"
_DJANGO_MIXED_SELECTOR_SCRIPT = (
    "import json, subprocess, sys\n"
    "payload = json.loads(sys.argv[1])\n"
    "commands = payload['commands']\n"
    "full_command_count = payload['full_command_count']\n"
    "exit_codes = []\n"
    "for ordinal, command in enumerate(commands):\n"
    "    label_ordinal = ordinal - full_command_count + 1\n"
    "    if label_ordinal > 0:\n"
    f"        print('{_DJANGO_LABEL_SEGMENT_START}' + str(label_ordinal), flush=True)\n"
    "    completed = subprocess.run(command, check=False, capture_output=True, text=True)\n"
    "    for content in (completed.stdout, completed.stderr):\n"
    "        if content:\n"
    "            sys.stdout.write(content)\n"
    "            if not content.endswith('\\n'):\n"
    "                sys.stdout.write('\\n')\n"
    "    sys.stdout.flush()\n"
    "    if label_ordinal > 0:\n"
    f"        print('{_DJANGO_LABEL_SEGMENT_END}' + str(label_ordinal) + ':' + "
    "str(completed.returncode), flush=True)\n"
    "    exit_codes.append(completed.returncode)\n"
    "exit_code = 0\n"
    "for observed in exit_codes:\n"
    "    if observed not in (0, 1):\n"
    "        exit_code = 2\n"
    "        break\n"
    "    if observed == 1:\n"
    "        exit_code = 1\n"
    "raise SystemExit(exit_code)\n"
)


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


def _django_test_arguments(selectors: tuple[str, ...]) -> tuple[str, ...]:
    projected_labels = tuple(_django_test_label(selector) for selector in selectors)
    labels = tuple(label for label in projected_labels if label is not None)
    private_full_run = len(labels) != len(projected_labels)
    base = (
        "python",
        "tests/runtests.py",
        "--settings=test_sqlite",
        "--parallel=1",
    )
    if not labels:
        return (*base, "-v", "2")
    commands = (
        *(((*base, "-v", "2"),) if private_full_run else ()),
        *((*base, "-v", "2", label) for label in labels),
    )
    payload = {
        "commands": commands,
        "full_command_count": 1 if private_full_run else 0,
    }
    return (
        "python",
        "-c",
        _DJANGO_MIXED_SELECTOR_SCRIPT,
        json.dumps(payload, separators=(",", ":")),
    )


def _parse_django_test_results(output: str) -> dict[str, TestOutcome]:
    """Project private Django runner output into exact result-key statuses."""

    statuses: dict[str, TestOutcome] = {}
    previous_test: str | None = None
    pass_suffixes = (" ... ok", " ... OK", " ...  OK")
    for raw_line in output.splitlines():
        line = raw_line.strip()
        if " ... " in line:
            previous_test = line.split(" ... ", 1)[0]
        matched = False
        for suffix in pass_suffixes:
            if line.endswith(suffix):
                statuses[line.rsplit(suffix, 1)[0]] = TestOutcome.PASS
                matched = True
                break
        if matched:
            continue
        if " ... skipped" in line:
            statuses[line.split(" ... skipped", 1)[0]] = TestOutcome.SKIP
        elif line.endswith(" ... FAIL"):
            statuses[line.rsplit(" ... FAIL", 1)[0]] = TestOutcome.FAIL
        elif line.endswith(" ... ERROR"):
            statuses[line.rsplit(" ... ERROR", 1)[0]] = TestOutcome.ERROR
        elif line.startswith("FAIL:") or line.startswith("ERROR:"):
            parts = line.split()
            if len(parts) > 1:
                statuses[parts[1]] = (
                    TestOutcome.FAIL if line.startswith("FAIL:") else TestOutcome.ERROR
                )
        elif line in {"ok", "OK"} and previous_test is not None:
            statuses[previous_test] = TestOutcome.PASS
    return statuses


def _django_selector_outcome(
    statuses: dict[str, TestOutcome],
    selector: str,
) -> TestOutcome | None:
    exact = statuses.get(selector)
    if exact is not None:
        return exact
    label = _django_test_label(selector)
    if label is None:
        return None
    matches = tuple(
        outcome
        for result_key, outcome in statuses.items()
        if _django_test_label(result_key) == label
    )
    return matches[0] if len(matches) == 1 else None


def _django_mixed_label_evidence(output: str) -> tuple[tuple[int, int, int], ...]:
    active_ordinal: int | None = None
    active_lines: list[str] = []
    evidence: list[tuple[int, int, int]] = []
    for line in output.splitlines():
        if line.startswith(_DJANGO_LABEL_SEGMENT_START):
            if active_ordinal is not None:
                return ()
            raw_ordinal = line.removeprefix(_DJANGO_LABEL_SEGMENT_START)
            try:
                active_ordinal = int(raw_ordinal)
            except ValueError:
                return ()
            if active_ordinal <= 0:
                return ()
            active_lines = []
            continue
        if line.startswith(_DJANGO_LABEL_SEGMENT_END):
            if active_ordinal is None:
                return ()
            raw_end = line.removeprefix(_DJANGO_LABEL_SEGMENT_END)
            try:
                raw_ordinal, raw_exit_code = raw_end.split(":", 1)
                end_ordinal = int(raw_ordinal)
                exit_code = int(raw_exit_code)
            except ValueError:
                return ()
            if end_ordinal != active_ordinal:
                return ()
            statuses = _parse_django_test_results("\n".join(active_lines))
            evidence.append((active_ordinal, exit_code, len(statuses)))
            active_ordinal = None
            active_lines = []
            continue
        if active_ordinal is not None:
            active_lines.append(line)
    if active_ordinal is not None:
        return ()
    if tuple(item[0] for item in evidence) != tuple(range(1, len(evidence) + 1)):
        return ()
    return tuple(evidence)


@dataclass(frozen=True)
class SWEBenchEvaluator(Evaluator):
    """Build argv-only invocations for a hash-pinned SWE-bench test patch."""

    def build_process_arguments(
        self,
        guard: AuthoritativeGuardDescriptor,
        *,
        partition: EvaluationPartition | None = None,
        pytest_cache_execution_scope=None,
    ) -> tuple[str, ...]:
        plan = guard.repository_test
        if plan is None:
            raise ValueError(f"guard requires repository_test metadata: {guard.guard_id}")
        selectors = _partition_selectors(plan, partition)
        if plan.runner is RepositoryTestRunner.SWEBENCH_PYTEST:
            cache_arguments = ("-p", "no:cacheprovider")
            presentation_arguments = ("--no-header",)
            if pytest_cache_execution_scope is not None:
                from agent_memory_lab.execution.new_five_pytest_cache import outer_pytest_arguments
                cache_arguments = outer_pytest_arguments(pytest_cache_execution_scope)
                presentation_arguments = ()
            return (
                "python",
                "-m",
                "pytest",
                "-q",
                *presentation_arguments,
                *cache_arguments,
                *_pytest_arguments(plan, guard.guard_id, partition),
            )
        if plan.runner is RepositoryTestRunner.SWEBENCH_DJANGO:
            if pytest_cache_execution_scope is not None:
                raise ValueError("Pytest cache policy requires the finite Pytest runner")
            return _django_test_arguments(selectors)
        raise ValueError(f"unsupported repository test runner: {plan.runner}")

    def classify_completed_process(
        self,
        exit_code: int,
        output: str,
        *,
        guard: AuthoritativeGuardDescriptor,
        partition: EvaluationPartition | None = None,
    ) -> TestOutcome:
        plan = guard.repository_test
        if plan is None:
            raise ValueError("completed SWE-bench process requires repository test metadata")
        selectors = _partition_selectors(plan, partition)
        if plan.runner is RepositoryTestRunner.SWEBENCH_DJANGO:
            if exit_code not in {0, 1}:
                return TestOutcome.ERROR
            statuses = _parse_django_test_results(output)
            if not statuses:
                return TestOutcome.ERROR
            projected_labels = tuple(_django_test_label(selector) for selector in selectors)
            labels = tuple(label for label in projected_labels if label is not None)
            if labels:
                label_evidence = _django_mixed_label_evidence(output)
                if len(label_evidence) != len(labels):
                    return TestOutcome.ERROR
                labels_passed = all(
                    command_exit_code == 0 and parsed_status_count > 0
                    for _, command_exit_code, parsed_status_count in label_evidence
                )
            else:
                labels_passed = True
            return (
                TestOutcome.PASS
                if labels_passed
                and all(
                    _django_selector_outcome(statuses, selector) is TestOutcome.PASS
                    for selector, label in zip(selectors, projected_labels, strict=True)
                    if label is None
                )
                else TestOutcome.FAIL
            )
        if exit_code == 0:
            return TestOutcome.PASS
        if exit_code in {1, 5}:
            return TestOutcome.FAIL
        return TestOutcome.ERROR
