from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
import yaml

from agent_memory_lab.experiment_orchestrator.manifest import (
    ExperimentManifestWireError,
    build_experiment_manifest,
    load_experiment_manifest,
    write_experiment_manifest,
)
from agent_memory_lab.experiment_orchestrator.plan_experiment import (
    ExperimentPlanValidationError,
    load_experiment_plan_manifest,
    plan_experiment,
)
from agent_memory_lab.models.experiment import SchedulingPolicy, VariantRole
from agent_memory_lab.models.policies import PolicySource

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
SUITE_MANIFEST = (
    REPOSITORY_ROOT
    / "benchmarks"
    / "coding_agent_memory_continuity"
    / "suites"
    / "core-v1"
    / "suite.yaml"
)
SCENARIO_STORE = (
    REPOSITORY_ROOT / "benchmarks" / "coding_agent_memory_continuity" / "repository_scenarios"
)


def write_plan(
    path: Path,
    *,
    suite_hash: str | None = None,
    scenario_ids: list[str] | None = None,
    scheduling_policy: str = "balanced_interleaved",
    overrides: dict[str, object] | None = None,
) -> Path:
    manifest: dict[str, object] = {
        "schema_version": 1,
        "plan_id": "core-v1-batch-1-contract",
        "suite_id": "core-v1",
        "suite_version": "1.0.0",
        "suite_content_sha256": suite_hash
        or hashlib.sha256(SUITE_MANIFEST.read_bytes()).hexdigest(),
        "scenario_ids": scenario_ids or ["flask-extension-sequence"],
        "coding_agent_ids": ["claude-code"],
        "variants": [
            {
                "variant_id": "none-calibration",
                "mechanism_id": "none",
                "role": "calibration",
            },
            {
                "variant_id": "ai-wiki",
                "mechanism_id": "ai_wiki_no_router@b6607b0-default-v1",
                "role": "production",
            },
            {
                "variant_id": "self-improvement",
                "mechanism_id": ("pskoett_self_improvement_loop@20e64cec-full-hooks-v1"),
                "role": "production",
            },
        ],
        "repetitions": 2,
        "scheduling_policy": scheduling_policy,
        "randomization_seed": 731,
        "max_replacement_blocks": 0,
    }
    if overrides:
        manifest.update(overrides)
    path.write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")
    return path


def test_plan_manifest_pins_suite_and_typed_variant_roles(tmp_path: Path) -> None:
    plan, suite = load_experiment_plan_manifest(
        write_plan(tmp_path / "plan.yaml"),
        SUITE_MANIFEST,
    )

    assert suite.suite_id == plan.suite_id == "core-v1"
    assert plan.scheduling_policy is SchedulingPolicy.BALANCED_INTERLEAVED
    assert [variant.role for variant in plan.variants] == [
        VariantRole.CALIBRATION,
        VariantRole.PRODUCTION,
        VariantRole.PRODUCTION,
    ]
    assert plan.policy_overrides_present is False


def test_plan_manifest_rejects_suite_hash_or_membership_drift(tmp_path: Path) -> None:
    with pytest.raises(ExperimentPlanValidationError, match="suite content hash"):
        load_experiment_plan_manifest(
            write_plan(tmp_path / "bad-hash.yaml", suite_hash="0" * 64),
            SUITE_MANIFEST,
        )

    with pytest.raises(ExperimentPlanValidationError, match="not suite members"):
        load_experiment_plan_manifest(
            write_plan(
                tmp_path / "bad-scenario.yaml",
                scenario_ids=["not-in-suite"],
            ),
            SUITE_MANIFEST,
        )


def test_policy_override_plan_is_typed_and_non_comparative(tmp_path: Path) -> None:
    plan, _ = load_experiment_plan_manifest(
        write_plan(
            tmp_path / "diagnostic.yaml",
            scheduling_policy="sequential_diagnostic",
            overrides={
                "attempt_policy_override": {
                    "max_attempts_per_coding_task": 2,
                    "agent_phase_timeout_seconds": 5,
                },
                "phase_deadline_policy_override": {
                    "agent_phase_close_timeout_seconds": 2,
                    "memory_setup_timeout_seconds": 3,
                    "evaluation_invocation_timeout_seconds": 1,
                    "evaluation_phase_timeout_seconds": 20,
                    "evaluation_overhead_margin_seconds": 1,
                    "finalization_timeout_seconds": 2,
                    "memory_cleanup_timeout_seconds": 2,
                    "environment_close_timeout_seconds": 2,
                },
            },
        ),
        SUITE_MANIFEST,
    )

    assert plan.policy_overrides_present is True
    assert plan.comparative is False


def test_plan_experiment_expands_schedule_and_estimates_all_phase_ceilings(
    tmp_path: Path,
) -> None:
    planned = plan_experiment(
        plan_manifest_path=write_plan(tmp_path / "plan.yaml"),
        suite_manifest_path=SUITE_MANIFEST,
        scenario_store=SCENARIO_STORE,
    )

    assert planned.resolved_policies.source is PolicySource.SUITE_CANONICAL
    assert planned.resolved_policies.attempt_policy.agent_phase_timeout_seconds == 7200
    assert planned.expanded_suite.is_subset is False
    assert planned.resolved_run_count == 6
    assert len(planned.schedule.blocks) == 2
    assert planned.estimated_max_duration_seconds == 6 * 4 * (
        600 + 2 * 1600 + 10 * (7200 + 120 + 120 + 1600) + 120 + 120 + 60
    )
    assert tuple(run.planned_ordinal for run in planned.schedule.runs) == tuple(range(1, 7))


def test_planned_experiment_manifest_round_trips_schedule_and_policy_source(
    tmp_path: Path,
) -> None:
    planned = plan_experiment(
        plan_manifest_path=write_plan(tmp_path / "plan.yaml"),
        suite_manifest_path=SUITE_MANIFEST,
        scenario_store=SCENARIO_STORE,
    )
    manifest = build_experiment_manifest(planned)
    destination = tmp_path / "experiment-manifest.json"

    write_experiment_manifest(manifest, destination)
    loaded = load_experiment_manifest(destination)

    assert loaded == manifest
    assert loaded.resolved_policies.source is PolicySource.SUITE_CANONICAL
    assert loaded.resolved_policies.canonical is True
    assert loaded.resolved_policies.attempt_policy.agent_phase_timeout_seconds == 7200
    assert loaded.resolved_policies.phase_deadline_policy.agent_phase_close_timeout_seconds == 120
    assert tuple(run.run_id for run in loaded.schedule.runs) == tuple(
        run.run_id for run in planned.schedule.runs
    )
    assert loaded.scenario_content_pins[0].scenario_id == "flask-extension-sequence"
    assert loaded.scenario_content_pins[0].coding_task_count == 4
    assert loaded.scenario_content_pins[0].code_state_policy.value == "reset"
    assert loaded.suite_is_subset is False

    wire = yaml.safe_load(destination.read_text(encoding="utf-8"))
    assert wire["schema_version"] == 3
    assert "execution_lane_protocol" not in wire
    assert wire["policy_resolution"]["source"] == "suite_canonical"
    assert wire["schedule"]["runs"][0]["planned_ordinal"] == 1
    assert "formal_execution_authorized" not in wire


def test_experiment_manifest_rejects_schedule_identity_drift(tmp_path: Path) -> None:
    planned = plan_experiment(
        plan_manifest_path=write_plan(tmp_path / "plan.yaml"),
        suite_manifest_path=SUITE_MANIFEST,
        scenario_store=SCENARIO_STORE,
    )
    destination = tmp_path / "experiment-manifest.json"
    write_experiment_manifest(build_experiment_manifest(planned), destination)
    wire = yaml.safe_load(destination.read_text(encoding="utf-8"))
    wire["schedule"]["runs"][0]["variant_id"] = "not-in-plan"
    destination.write_text(json.dumps(wire), encoding="utf-8")

    with pytest.raises(ExperimentManifestWireError, match="deterministic schedule"):
        load_experiment_manifest(destination)


def test_experiment_manifest_rejects_incomplete_deterministic_schedule(
    tmp_path: Path,
) -> None:
    planned = plan_experiment(
        plan_manifest_path=write_plan(tmp_path / "plan.yaml"),
        suite_manifest_path=SUITE_MANIFEST,
        scenario_store=SCENARIO_STORE,
    )
    destination = tmp_path / "experiment-manifest.json"
    write_experiment_manifest(build_experiment_manifest(planned), destination)
    wire = json.loads(destination.read_text(encoding="utf-8"))
    wire["schedule"]["runs"] = [
        run for run in wire["schedule"]["runs"] if run["planned_block_ordinal"] == 1
    ]
    destination.write_text(json.dumps(wire), encoding="utf-8")

    with pytest.raises(ExperimentManifestWireError, match="deterministic schedule"):
        load_experiment_manifest(destination)
