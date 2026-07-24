from __future__ import annotations

import subprocess
from pathlib import Path

from agent_memory_lab.benchmark_suite.expansion import expand_benchmark_suite

PROJECT_ROOT = Path(__file__).resolve().parents[2]
BENCHMARK_ROOT = PROJECT_ROOT / "benchmarks/coding_agent_memory_continuity"


def test_long_v1_is_a_new_hash_pinned_suite_without_mutating_core_v1() -> None:
    long_suite = expand_benchmark_suite(
        BENCHMARK_ROOT / "suites/long-v1/suite.yaml",
        BENCHMARK_ROOT / "repository_scenarios",
    )
    core_suite = expand_benchmark_suite(
        BENCHMARK_ROOT / "suites/core-v1/suite.yaml",
        BENCHMARK_ROOT / "repository_scenarios",
    )

    assert long_suite.suite.suite_id == "long-v1"
    assert [scenario.scenario_id for scenario in long_suite.repository_scenarios] == [
        "swe-context-django-16",
        "swe-context-sympy-10",
        "swe-context-sphinx-16",
        "featurebench-pandas-large-3",
    ]
    assert [len(scenario.coding_tasks) for scenario in long_suite.repository_scenarios] == [
        16,
        10,
        16,
        3,
    ]
    assert all(scenario.schema_version == 2 for scenario in long_suite.repository_scenarios)
    featurebench = long_suite.repository_scenarios[-1]
    assert {
        task.repository_source.upstream_revision
        for task in featurebench.coding_tasks
        if task.repository_source is not None
    } == {"82fa27153e5b646ecdb78cfc6ecf3e1750443892"}
    assert core_suite.suite.suite_id == "core-v1"
    assert [scenario.scenario_id for scenario in core_suite.repository_scenarios] == [
        "flask-extension-sequence"
    ]


def test_long_v1_repository_bundles_cover_every_declared_task_revision() -> None:
    expanded = expand_benchmark_suite(
        BENCHMARK_ROOT / "suites/long-v1/suite.yaml",
        BENCHMARK_ROOT / "repository_scenarios",
    )

    for scenario in expanded.repository_scenarios:
        sources = tuple(task.repository_source for task in scenario.coding_tasks)
        assert all(source is not None for source in sources)
        assert all(guard.repository_test is not None for guard in scenario.authoritative_guards)
        assert len(scenario.authoritative_guards) == len(scenario.coding_tasks)
        first_source = sources[0]
        assert first_source is not None
        bundle_path = scenario.bundle_root / first_source.bundle_path
        completed = subprocess.run(
            ("git", "bundle", "list-heads", str(bundle_path)),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
        assert completed.returncode == 0
        bundled_revisions = {
            line.split(maxsplit=1)[0]
            for line in completed.stdout.splitlines()
            if line.strip()
        }
        assert bundled_revisions == {
            source.revision for source in sources if source is not None
        }
