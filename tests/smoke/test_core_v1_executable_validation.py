from __future__ import annotations

import hashlib
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from agent_memory_lab.benchmark_suite.expansion import expand_benchmark_suite
from agent_memory_lab.benchmark_suite.policy_resolution import resolve_suite_policies
from agent_memory_lab.repository_scenario.executable_validation import (
    RepositoryScenarioExecutionValidationError,
    validate_repository_scenario_with_local_docker,
)
from agent_memory_lab.repository_scenario.validation import load_repository_scenario

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
BENCHMARK_ROOT = REPOSITORY_ROOT / "benchmarks/coding_agent_memory_continuity"
SUITE_MANIFEST = BENCHMARK_ROOT / "suites/core-v1/suite.yaml"
SCENARIO_STORE = BENCHMARK_ROOT / "repository_scenarios"
FLASK_SCENARIO = SCENARIO_STORE / "flask-extension-sequence"
FLASK_IMAGE = "swe-chain@sha256:b5bf087e258648eb81438dab7a8b8a841" "309202899e65ff6f4f3143ebde72d0f"


def flask_image_is_ready() -> bool:
    if shutil.which("docker") is None:
        return False
    return (
        subprocess.run(
            ["docker", "image", "inspect", FLASK_IMAGE],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        ).returncode
        == 0
    )


pytestmark = pytest.mark.skipif(
    not flask_image_is_ready(),
    reason="pinned local Flask 2.3.3 diagnostic image absent",
)


def test_core_v1_executable_validation_runs_every_pristine_baseline() -> None:
    expanded = expand_benchmark_suite(SUITE_MANIFEST, SCENARIO_STORE)

    validate_repository_scenario_with_local_docker(
        scenario=expanded.repository_scenarios[0],
        policies=resolve_suite_policies(expanded.suite),
        evaluator_image=FLASK_IMAGE,
    )


def test_executable_validation_rejects_a_structurally_valid_broken_guard(
    tmp_path: Path,
) -> None:
    scenario_root = tmp_path / "flask-extension-sequence"
    shutil.copytree(FLASK_SCENARIO, scenario_root)
    guard = scenario_root / "public/visible_guards/test_flask_public_surface.py"
    guard.write_text("def broken(:\n", encoding="utf-8")
    manifest_path = scenario_root / "scenario.yaml"
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    manifest["authoritative_guards"][0]["content_sha256"] = hashlib.sha256(
        guard.read_bytes()
    ).hexdigest()
    manifest_path.write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")
    scenario = load_repository_scenario(scenario_root)
    suite = expand_benchmark_suite(SUITE_MANIFEST, SCENARIO_STORE).suite

    with pytest.raises(
        RepositoryScenarioExecutionValidationError,
        match="observations must finish as PASS or FAIL",
    ):
        validate_repository_scenario_with_local_docker(
            scenario=scenario,
            policies=resolve_suite_policies(suite),
            evaluator_image=FLASK_IMAGE,
        )
