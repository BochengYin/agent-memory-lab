"""Strict loader and suite-coverage gate for evaluator image catalogs."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from agent_memory_lab.manifest_validation import ManifestReader
from agent_memory_lab.models.benchmark import ExpandedBenchmarkSuite
from agent_memory_lab.models.evaluator_catalog import (
    EvaluatorBuildSource,
    EvaluatorCatalog,
    EvaluatorCatalogBinding,
    EvaluatorDependencyVersion,
    EvaluatorResourceProfile,
)


class EvaluatorCatalogValidationError(ValueError):
    """An evaluator catalog is malformed or does not exactly cover its suite."""


MANIFEST = ManifestReader(EvaluatorCatalogValidationError)


def load_evaluator_catalog(
    path: Path,
    *,
    expanded_suite: ExpandedBenchmarkSuite,
) -> EvaluatorCatalog:
    if not isinstance(expanded_suite, ExpandedBenchmarkSuite):
        raise TypeError("expanded_suite must be an ExpandedBenchmarkSuite")
    catalog = load_evaluator_catalog_metadata(path)
    _require_exact_suite_coverage(catalog, expanded_suite)
    return catalog


def load_evaluator_catalog_metadata(path: Path) -> EvaluatorCatalog:
    """Parse exact catalog bytes without opening any scenario or task asset.

    This validates the declaration only. Formal suite admission must still use
    ``load_evaluator_catalog`` and its exact expanded-suite coverage check.
    """
    if not path.is_file():
        raise EvaluatorCatalogValidationError(f"missing manifest: {path}")
    encoded = path.read_bytes()
    raw = MANIFEST.load_mapping_bytes(encoded, name=str(path))
    _require_fields(
        raw,
        {"schema_version", "catalog_id", "suite_id", "suite_version", "evaluator", "bindings"},
        "evaluator catalog",
    )
    evaluator = MANIFEST.required_mapping(raw, "evaluator")
    _require_fields(
        evaluator,
        {"evaluator_id", "configuration_sha256", "configuration"},
        "evaluator",
    )
    configuration = MANIFEST.required_mapping(evaluator, "configuration")
    observed_configuration_sha256 = hashlib.sha256(
        json.dumps(
            configuration,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode("utf-8")
    ).hexdigest()
    declared_configuration_sha256 = MANIFEST.required_sha256(
        evaluator,
        "configuration_sha256",
    )
    if observed_configuration_sha256 != declared_configuration_sha256:
        raise EvaluatorCatalogValidationError(
            "evaluator configuration_sha256 does not bind its exact configuration"
        )
    bindings = tuple(
        sorted(
            (
                _load_binding(entry, index)
                for index, entry in enumerate(MANIFEST.required_list(raw, "bindings"))
            ),
            key=lambda value: value.binding_id,
        )
    )
    try:
        catalog = EvaluatorCatalog(
            schema_version=MANIFEST.required_schema_version(raw),
            catalog_id=MANIFEST.required_identifier(raw, "catalog_id"),
            content_sha256=hashlib.sha256(encoded).hexdigest(),
            suite_id=MANIFEST.required_identifier(raw, "suite_id"),
            suite_version=MANIFEST.required_string(raw, "suite_version"),
            evaluator_id=MANIFEST.required_identifier(evaluator, "evaluator_id"),
            evaluator_configuration_sha256=declared_configuration_sha256,
            bindings=bindings,
        )
    except ValueError as error:
        raise EvaluatorCatalogValidationError(str(error)) from error
    return catalog


def _load_binding(value: object, index: int) -> EvaluatorCatalogBinding:
    label = f"bindings[{index}]"
    raw = MANIFEST.mapping(value, label)
    _require_fields(
        raw,
        {
            "binding_id",
            "scenario_id",
            "repository_revisions",
            "image_reference",
            "image_content_id",
            "platform",
            "python_version",
            "node_version",
            "dependencies",
            "resources",
            "build_sources",
        },
        label,
    )
    resources = MANIFEST.required_mapping(raw, "resources")
    _require_fields(resources, {"memory", "tmpfs_size", "pids_limit"}, f"{label}.resources")
    raw_sources = MANIFEST.required_list(raw, "build_sources")
    sources = []
    for source_index, source_value in enumerate(raw_sources):
        source = MANIFEST.mapping(source_value, f"{label}.build_sources[{source_index}]")
        _require_fields(
            source,
            {"kind", "reference"},
            f"{label}.build_sources[{source_index}]",
        )
        sources.append(
            EvaluatorBuildSource(
                kind=MANIFEST.required_identifier(source, "kind"),
                reference=MANIFEST.required_string(source, "reference"),
            )
        )
    dependencies = []
    for dependency_index, dependency_value in enumerate(
        MANIFEST.required_list(raw, "dependencies")
    ):
        dependency = MANIFEST.mapping(
            dependency_value,
            f"{label}.dependencies[{dependency_index}]",
        )
        _require_fields(
            dependency,
            {"name", "version"},
            f"{label}.dependencies[{dependency_index}]",
        )
        dependencies.append(
            EvaluatorDependencyVersion(
                name=MANIFEST.required_identifier(dependency, "name"),
                version=MANIFEST.required_string(dependency, "version"),
            )
        )
    try:
        node_version = raw["node_version"]
        if node_version is not None and not isinstance(node_version, str):
            raise ValueError("node_version must be a string or null")
        return EvaluatorCatalogBinding(
            binding_id=MANIFEST.required_identifier(raw, "binding_id"),
            scenario_id=MANIFEST.required_identifier(raw, "scenario_id"),
            repository_revisions=tuple(
                MANIFEST.required_string({"revision": item}, "revision")
                for item in MANIFEST.required_list(raw, "repository_revisions")
            ),
            image_reference=MANIFEST.required_string(raw, "image_reference"),
            image_content_id=MANIFEST.required_string(raw, "image_content_id"),
            platform=MANIFEST.required_string(raw, "platform"),
            python_version=MANIFEST.required_string(raw, "python_version"),
            node_version=node_version,
            dependencies=tuple(dependencies),
            resources=EvaluatorResourceProfile(
                memory=MANIFEST.required_string(resources, "memory"),
                tmpfs_size=MANIFEST.required_string(resources, "tmpfs_size"),
                pids_limit=MANIFEST.required_positive_int(resources, "pids_limit"),
            ),
            build_sources=tuple(sources),
        )
    except ValueError as error:
        raise EvaluatorCatalogValidationError(str(error)) from error


def _require_exact_suite_coverage(
    catalog: EvaluatorCatalog,
    expanded_suite: ExpandedBenchmarkSuite,
) -> None:
    if (
        catalog.suite_id != expanded_suite.suite.suite_id
        or catalog.suite_version != expanded_suite.suite.version
    ):
        raise EvaluatorCatalogValidationError("evaluator catalog suite identity mismatch")
    expected = {
        (scenario.scenario_id, task.repository_source.revision)
        for scenario in expanded_suite.repository_scenarios
        for task in scenario.coding_tasks
        if task.repository_source is not None
    }
    if len(expected) != sum(
        len(scenario.coding_tasks) for scenario in expanded_suite.repository_scenarios
    ):
        raise EvaluatorCatalogValidationError(
            "every catalog-covered CodingTask must declare a repository revision"
        )
    observed = {
        (binding.scenario_id, revision)
        for binding in catalog.bindings
        for revision in binding.repository_revisions
    }
    if observed != expected:
        raise EvaluatorCatalogValidationError(
            "evaluator catalog must exactly cover every selected suite task revision"
        )


def _require_fields(mapping: dict[str, object], expected: set[str], label: str) -> None:
    if set(mapping) != expected:
        raise EvaluatorCatalogValidationError(f"{label} fields must be exact")
