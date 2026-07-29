from __future__ import annotations

from pathlib import Path

import pytest

from agent_memory_lab.benchmark_suite.expansion import expand_benchmark_suite
from agent_memory_lab.repository_scenario.evaluator_catalog import (
    EvaluatorCatalogValidationError,
    load_evaluator_catalog,
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
BENCHMARK_ROOT = PROJECT_ROOT / "benchmarks/coding_agent_memory_continuity"
CATALOG = BENCHMARK_ROOT / "suites/long-v1/evaluator-catalog.yaml"


def test_long_v1_evaluator_catalog_exactly_covers_all_45_task_revisions() -> None:
    expanded = expand_benchmark_suite(
        BENCHMARK_ROOT / "suites/long-v1/suite.yaml",
        BENCHMARK_ROOT / "repository_scenarios",
    )

    catalog = load_evaluator_catalog(CATALOG, expanded_suite=expanded)

    assert catalog.catalog_id == "long-v1-evaluators-20260725"
    assert catalog.suite_id == "long-v1"
    assert catalog.suite_version == "1.0.0"
    assert catalog.evaluator_id == "swebench"
    assert len(catalog.bindings) == 12
    assert sum(len(binding.repository_revisions) for binding in catalog.bindings) == 45
    assert {
        scenario_id: sum(
            len(binding.repository_revisions)
            for binding in catalog.bindings
            if binding.scenario_id == scenario_id
        )
        for scenario_id in (
            "swe-context-django-16",
            "swe-context-sympy-10",
            "swe-context-sphinx-16",
            "featurebench-pandas-large-3",
        )
    } == {
        "swe-context-django-16": 16,
        "swe-context-sympy-10": 10,
        "swe-context-sphinx-16": 16,
        "featurebench-pandas-large-3": 3,
    }
    assert all(
        binding.image_reference.endswith(binding.image_content_id)
        for binding in catalog.bindings
    )
    assert all(binding.dependencies for binding in catalog.bindings)
    pandas = next(binding for binding in catalog.bindings if binding.binding_id == "pandas311")
    assert pandas.resources.memory == "4g"
    assert pandas.resources.tmpfs_size == "1g"
    assert pandas.resources.pids_limit == 512
    assert tuple(value.name for value in pandas.dependencies) == (
        "Cython",
        "hypothesis",
        "Jinja2",
        "meson",
        "meson-python",
        "ninja",
        "numpy",
        "pandas",
        "pytest",
        "python-dateutil",
        "pytz",
        "tabulate",
        "tzdata",
        "versioneer",
        "wheel",
    )


def test_evaluator_catalog_parses_the_same_bytes_that_supply_its_digest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    expanded = expand_benchmark_suite(
        BENCHMARK_ROOT / "suites/long-v1/suite.yaml",
        BENCHMARK_ROOT / "repository_scenarios",
    )

    def reject_second_path_read(*_args: object, **_kwargs: object) -> str:
        raise AssertionError("catalog bytes must not be reopened for parsing")

    monkeypatch.setattr(Path, "read_text", reject_second_path_read)

    catalog = load_evaluator_catalog(CATALOG, expanded_suite=expanded)

    assert catalog.content_sha256


def test_long_v1_evaluator_catalog_fails_closed_on_missing_revision(
    tmp_path: Path,
) -> None:
    expanded = expand_benchmark_suite(
        BENCHMARK_ROOT / "suites/long-v1/suite.yaml",
        BENCHMARK_ROOT / "repository_scenarios",
    )
    encoded = CATALOG.read_text(encoding="utf-8").replace(
        "      - e1b51edc7e9ac740bc42bc274b11b1521d72399d\n",
        "",
        1,
    )
    changed = tmp_path / "evaluator-catalog.yaml"
    changed.write_text(encoded, encoding="utf-8")

    with pytest.raises(EvaluatorCatalogValidationError, match="exactly cover"):
        load_evaluator_catalog(changed, expanded_suite=expanded)
