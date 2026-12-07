"""Frozen runtime composition must never expand or read scenario assets."""
from pathlib import Path
from pathlib import PurePosixPath
from dataclasses import replace
import builtins
import copy
import hashlib
import io
import json
import os

import pytest
import yaml

from agent_memory_lab.benchmark_suite.validation import load_benchmark_suite
from agent_memory_lab.cli import production_runtime as runtime_schema
from agent_memory_lab.experiment_orchestrator import learning_production_application as learning
from agent_memory_lab.models.benchmark import (
    CodeStatePolicy, CodingTask, ExpandedBenchmarkSuite, RepositoryScenario,
    RepositoryScenarioReference, TaskRepositorySource,
)
from agent_memory_lab.models.evaluation import EvaluationInvocationPlan
from agent_memory_lab.models.evaluator_catalog import EvaluatorCatalog
from agent_memory_lab.repository_scenario import evaluator_catalog as catalog_schema


ROOT = Path(__file__).resolve().parents[2]
SCENARIOS = ROOT / "benchmarks/coding_agent_memory_continuity/repository_scenarios"


class ScenarioBodyReadForbidden(AssertionError):
    pass


@pytest.fixture(autouse=True)
def forbid_scenario_asset_reads(monkeypatch):
    attempts = []
    original_builtin, original_io = builtins.open, io.open

    def checked(delegate):
        def open_file(file, *args, **kwargs):
            if isinstance(file, (str, bytes, os.PathLike)):
                if Path(os.fsdecode(file)).resolve().is_relative_to(SCENARIOS.resolve()):
                    attempts.append("scenario_asset_open")
                    raise ScenarioBodyReadForbidden("scenario_asset_open_forbidden_before_read")
            return delegate(file, *args, **kwargs)
        return open_file

    monkeypatch.setattr(builtins, "open", checked(original_builtin))
    monkeypatch.setattr(io, "open", checked(original_io))
    return attempts


def test_frozen_runtime_uses_real_metadata_without_any_scenario_asset_read(
    monkeypatch, forbid_scenario_asset_reads,
):
    composed = []
    result = object()

    def capture(runtime, *, evaluator_catalog, rebind_current_gateway_sidecar):
        assert type(runtime) is runtime_schema._LockedRuntime
        assert type(evaluator_catalog) is EvaluatorCatalog
        assert len(runtime.agents) == 2 and len(evaluator_catalog.bindings) == 12
        assert evaluator_catalog.content_sha256 == runtime_schema.LONG_V1_EVALUATOR_CATALOG_CONTENT_SHA256
        assert rebind_current_gateway_sidecar is True
        composed.append(True)
        return result

    monkeypatch.setattr(runtime_schema, "_compose_runtime_bindings", capture)
    assert learning.load_frozen_learning_runtime() is result
    assert composed == [True]
    assert forbid_scenario_asset_reads == []


def test_frozen_runtime_does_not_plan_or_expand_a_suite(monkeypatch):
    def denied(*args, **kwargs):
        raise AssertionError("suite planning or expansion is forbidden")

    monkeypatch.setattr(learning, "plan_experiment", denied)
    monkeypatch.setattr(learning, "expand_benchmark_suite", denied)
    marker = object()
    monkeypatch.setattr(runtime_schema, "_compose_runtime_bindings", lambda *args, **kwargs: marker)
    assert learning.load_frozen_learning_runtime() is marker


@pytest.mark.parametrize("target", ["catalog", "build_lock"])
def test_frozen_runtime_rejects_changed_exact_metadata_before_composition(
    monkeypatch, tmp_path, target,
):
    attribute = ("DEFAULT_LONG_V1_EVALUATOR_CATALOG_PATH" if target == "catalog"
                 else "DEFAULT_LONG_V1_EVALUATOR_IMAGE_BUILD_LOCK_PATH")
    original = getattr(runtime_schema, attribute)
    changed = tmp_path / original.name
    changed.write_bytes(original.read_bytes() + b"\n")
    monkeypatch.setattr(runtime_schema, attribute, changed)
    monkeypatch.setattr(runtime_schema, "_compose_runtime_bindings",
                        lambda *a, **k: pytest.fail("changed metadata reached image composition"))
    with pytest.raises(runtime_schema.ProductionRuntimeGateError) as caught:
        learning.load_frozen_learning_runtime()
    assert caught.value.gate is runtime_schema.ProductionRuntimeGate.RUNTIME_LOCK_INVALID


@pytest.mark.parametrize("change,gate", [
    ("plan", runtime_schema.ProductionRuntimeGate.UNSUPPORTED_PLAN),
    ("pin", runtime_schema.ProductionRuntimeGate.FEASIBILITY_EVIDENCE_INCOMPLETE),
    ("runtime", runtime_schema.ProductionRuntimeGate.RUNTIME_LOCK_INVALID),
])
def test_metadata_base_retains_frozen_lock_plan_and_real_runtime_gates(
    monkeypatch, tmp_path, change, gate,
):
    value = json.loads(runtime_schema.DEFAULT_PRODUCTION_RUNTIME_LOCK_PATH.read_bytes())
    if change == "plan":
        value["plan"]["scenario_ids"] = ["public-changed-plan"]
    elif change == "pin":
        value["required_pins"][0]["content_sha256"] = None
    else:
        value["runtime"]["agents"] = []
    path = tmp_path / "changed-runtime-lock.json"
    path.write_text(json.dumps(value))
    monkeypatch.setattr(runtime_schema, "_compose_runtime_bindings",
                        lambda *a, **k: pytest.fail("invalid declaration reached image composition"))
    with pytest.raises(runtime_schema.ProductionRuntimeGateError) as caught:
        runtime_schema.load_learning_production_runtime_metadata_base(
            historical_gateway_sidecar_source_sha256=learning._FROZEN_STATIC_RUNTIME_SIDECAR_SHA256,
            runtime_lock_path=path,
        )
    assert caught.value.gate is gate


def test_metadata_loader_hashes_and_parses_one_exact_buffer(monkeypatch):
    path = runtime_schema.DEFAULT_LONG_V1_EVALUATOR_CATALOG_PATH
    expected = hashlib.sha256(path.read_bytes()).hexdigest()

    def denied(*args, **kwargs):
        raise AssertionError("catalog parse must not reopen text")

    monkeypatch.setattr(Path, "read_text", denied)
    catalog = catalog_schema.load_evaluator_catalog_metadata(path)
    assert catalog.content_sha256 == expected


def test_metadata_loader_retains_configuration_digest_validation(tmp_path):
    value = yaml.safe_load(runtime_schema.DEFAULT_LONG_V1_EVALUATOR_CATALOG_PATH.read_bytes())
    value["evaluator"]["configuration"]["public_tamper_probe"] = True
    path = tmp_path / "changed-catalog.json"
    path.write_text(json.dumps(value))
    with pytest.raises(catalog_schema.EvaluatorCatalogValidationError, match="exact configuration"):
        catalog_schema.load_evaluator_catalog_metadata(path)


def test_formal_catalog_loader_still_requires_exact_expanded_suite_coverage(tmp_path):
    # An entirely public synthetic suite fixture; no repository assets are read.
    value = yaml.safe_load(runtime_schema.DEFAULT_LONG_V1_EVALUATOR_CATALOG_PATH.read_bytes())
    binding = copy.deepcopy(value["bindings"][0])
    binding.update(binding_id="public-fixture", scenario_id="public-fixture",
                   repository_revisions=["1" * 40])
    value["bindings"] = [binding]
    path = tmp_path / "public-catalog.json"
    path.write_text(json.dumps(value))
    suite = load_benchmark_suite(ROOT / "benchmarks/coding_agent_memory_continuity/suites/long-v1/suite.yaml")
    suite = replace(suite, repository_scenarios=(RepositoryScenarioReference("public-fixture", "1" * 64),))
    source = TaskRepositorySource(PurePosixPath("private/repository_bundles/public.bundle"),
                                  "1" * 64, "1" * 40, "1" * 40)
    scenario = RepositoryScenario(
        1, "public-fixture", "1.0.0", "public-fixture", tmp_path, PurePosixPath("repository"),
        CodeStatePolicy.RESET,
        (CodingTask("public-task", 1, PurePosixPath("public.md"), "Public fixture only.",
                    repository_source=source),), (), EvaluationInvocationPlan.sequential(()),
    )
    expanded = ExpandedBenchmarkSuite(suite, (scenario,), True)
    catalog = catalog_schema.load_evaluator_catalog(path, expanded_suite=expanded)
    assert catalog.bindings[0].repository_revisions == ("1" * 40,)
    missing = replace(scenario, coding_tasks=(replace(scenario.coding_tasks[0],
        repository_source=replace(source, revision="2" * 40)),))
    with pytest.raises(catalog_schema.EvaluatorCatalogValidationError, match="exactly cover"):
        catalog_schema.load_evaluator_catalog(path, expanded_suite=replace(expanded, repository_scenarios=(missing,)))
