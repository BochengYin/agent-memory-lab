"""Run one new, sealed, offline Pandas goal calibration."""
from __future__ import annotations

import argparse
from dataclasses import asdict
import hashlib
import json
import math
from pathlib import Path
import re
import time
import uuid

from agent_memory_lab.experiment_orchestrator.memory_probe_application import (
    _write_json, _implementation_manifest, _archive_implementation_sources,
)
from agent_memory_lab.experiment_orchestrator.memory_probe_environment import admit_probe_solver_image
from agent_memory_lab.experiment_orchestrator.memory_probe_protocol import ProbePlan, ProbeEpisode, ProbeTask
from agent_memory_lab.experiment_orchestrator.memory_probe_runtime import ProductionProbeBackend
from agent_memory_lab.experiment_orchestrator.memory_probe_scenarios import probe_task_content_sha256
from agent_memory_lab.experiment_orchestrator.memory_probe_study import canonical_hash
from agent_memory_lab.experiment_orchestrator.pandas_goal_baseline import (
    SCENARIO_ID, TASK_ID, goal_baseline_manifest, goal_catalog, load_goal_task,
)
from agent_memory_lab.experiment_orchestrator.pandas_goal_control import PandasGoalControl
from agent_memory_lab.experiment_orchestrator.pandas_goal_gateway import pandas_goal_runtime_profile
from agent_memory_lab.experiment_orchestrator.pandas_goal_trace import GoalTraceRecorder

ROOT = Path(__file__).resolve().parents[3]


def _proof(relative):
    path = ROOT / relative
    raw = path.read_bytes()
    return json.loads(raw), {"path": relative, "sha256": hashlib.sha256(raw).hexdigest()}


def recovery_budget(previous: dict):
    if previous.get("cleanup_proven") is not True or previous.get("source_gate_passed") is True:
        raise ValueError("recovery requires a cleaned unsuccessful calibration")
    goal = previous["goal"]
    budget = goal["budget"]
    if budget.get("status") != "observed":
        raise ValueError("recovery cannot infer unobserved request spending")
    limits = {"turns": goal["max_outer_turns"] - len(goal["turns"]),
              "requests": goal["max_model_requests"] - budget["forwarded_model_requests"],
              "seconds": goal["max_total_seconds"] - math.ceil(previous["elapsed_seconds"])}
    if limits["turns"] < 1 or limits["requests"] < 1 or limits["seconds"] < 481:
        raise ValueError("authorized budget cannot fit a recovery")
    return limits


def run(stage: str, recover_from: str | None = None, *, astra_medium: bool = False,
        max_model_requests: int = 120, astra_high: bool = False, max_total_seconds: int = 3600):
    if re.fullmatch(r"goal-[a-z0-9-]{1,64}", stage) is None:
        raise ValueError("stage must be a bounded new goal-* identity")
    directory = ROOT / "artifacts/pandas-goal-v1/codex" / stage
    if directory.exists():
        raise ValueError("goal stage already exists; never rerun an uncertain or completed identity")
    if type(max_model_requests) is not int or not 1 <= max_model_requests <= 300:
        raise ValueError("request budget must be from 1 to 300")
    if astra_medium and astra_high:
        raise ValueError("choose one Astra effort")
    if type(max_total_seconds) is not int or not 481 <= max_total_seconds <= 3600:
        raise ValueError("total seconds must be from 481 to 3600")
    if recover_from is not None and (astra_medium or astra_high or max_model_requests != 120 or max_total_seconds != 3600):
        raise ValueError("recovery cannot change model or reset request budget")
    limits = {"turns": 6, "requests": max_model_requests, "seconds": max_total_seconds}
    effort = "high" if astra_high else "medium" if astra_medium else "low"
    recovery_pin = resource_pin = reaper_pin = None
    if recover_from is not None:
        if re.fullmatch(r"goal-[a-z0-9-]{1,64}", recover_from) is None:
            raise ValueError("recovery parent must be a goal stage")
        previous, recovery_pin = _proof(f"artifacts/pandas-goal-v1/codex/{recover_from}/result.json")
        limits = recovery_budget(previous)
        parent_plan, parent_plan_pin = _proof(f"artifacts/pandas-goal-v1/codex/{recover_from}/plan.json")
        parent_config = parent_plan["config"]
        astra_medium = parent_config.get("actual_model_runtime", {}).get("requested_model_id") == "gpt-6-astra"
        astra_high = astra_medium and parent_config.get("actual_diagnostic_effort") == "high"
        effort = "high" if astra_high else "medium" if astra_medium else "low"
        if parent_config.get("actual_diagnostic_effort") != effort:
            raise ValueError("recovery must preserve parent effort")
    resource_proof, resource_pin = _proof("artifacts/pandas-goal-v1/preflight/resource-proof-002/result.json")
    if any(resource_proof.get(k) is not True for k in (
        "treatment_success", "all_containers_removed", "all_containers_network_none", "baseline_unchanged"
    )) or any(resource_proof.get(k) is not False for k in ("provider_called", "credentials_used")):
        raise ValueError("solver thread resource preflight not proven")
    resource_admission, resource_manifest_pin = _proof("artifacts/pandas-goal-v1/preflight/resource-proof-002/manifest.json")
    if resource_manifest_pin["sha256"] != resource_proof["manifest_sha256"]:
        raise ValueError("solver resource proof manifest changed")
    reaper_proof, reaper_pin = _proof("artifacts/pandas-goal-v1/preflight/resource-reaper-proof-002/proof.json")
    if (reaper_proof.get("passed") is not True or reaper_proof.get("real_provider_calls") != 0
            or reaper_proof.get("credentials_mounted") is not False
            or any(c.get("cleanup_proven") is not True for c in reaper_proof["cases"])):
        raise ValueError("PID1 reaper preflight not proven")
    network, network_pin = _proof("artifacts/pandas-memory-v1/preflight/network-proof-003.json")
    if network.get("credentials_forwarded") is not False or len(network["providers"]) != 2:
        raise ValueError("offline network proof missing")
    for row in network["providers"]:
        checks = row["checks"]
        if not row["cleanup_proven"] or not row["agent_network_internal"]:
            raise ValueError("offline isolation is not proven")
        if checks["hosted_tool_statuses"] != [403, 403, 403] or any(
            not checks[key]["denied"] for key in ("public_dns_resolution", "public_ip_http",
            "public_ip_https", "external_hostname_https", "external_dns_tcp", "host_bridge_https")):
            raise ValueError("internet denial preflight failed")
    baseline, baseline_pin = _proof(
        "artifacts/pandas-goal-v1/preflight/baseline-evaluation-all-methods-001/result.json")
    guard_proof, guard_pin = _proof("artifacts/pandas-goal-v1/preflight/goal-gateway-proof-008.json")
    # These assertions bind actual local preflight output before credential use.
    if baseline.get("target_passed") is not False or baseline.get("regression_passed") is not True:
        raise ValueError("qualified baseline must fail target and pass regression")
    if baseline.get("infrastructure_failure_reason") is not None:
        raise ValueError("baseline evaluation failed infrastructure")
    if any(baseline.get(key) is not True for key in (
        "guard_assets_verified", "evaluator_containers_removed", "evaluator_quiescent",
        "baseline_copy_unchanged", "source_task_entry_unchanged", "all_evaluator_containers_network_none"
    )) or any(baseline.get(key) is not False for key in (
        "provider_called", "gateway_created", "credentials_used", "private_test_output_persisted"
    )):
        raise ValueError("baseline preflight isolation, integrity or cleanup not proven")
    if guard_proof.get("status") != "passed" or guard_proof.get("real_provider_requests") != 0:
        raise ValueError("credential-free cumulative gateway proof missing")
    for relative, expected in guard_proof["implementation_files"].items():
        if hashlib.sha256((ROOT / relative).read_bytes()).hexdigest() != expected:
            raise ValueError("gateway proof implementation changed")

    task = ProbeTask(SCENARIO_ID, TASK_ID)
    plan = ProbePlan("pandas-goal-v1", (ProbeEpisode("source", task,
        ProbeTask(SCENARIO_ID, "large-test-info")),), arms=("none",), source_effort=effort,
        writer_effort="low", reader_effort="low", source_max_attempts=limits["turns"],
        source_timeout_seconds=1800, reader_timeout_seconds=1800, capture_timeout_seconds=90,
        evaluation_timeout_seconds=180, total_wall_seconds=limits["seconds"])
    directory.mkdir(parents=True)
    if recover_from is not None:
        reservation = directory.parent.parent / "recoveries" / f"{recover_from}.json"
        reservation.parent.mkdir(exist_ok=True)
        with reservation.open("x") as stream:
            json.dump({"recovery_stage": stage, "parent_result": recovery_pin, "remaining": limits}, stream)
    lock = ROOT / "artifacts/memory-probe-pandas-v1/environment/build-001/solver-image.lock.json"
    (directory / "solver-image.lock.json").write_bytes(lock.read_bytes())
    image = admit_probe_solver_image(directory / "admission", lock_path=lock)
    recorder = GoalTraceRecorder(directory / "public-tool-trace", max_turns=limits["turns"])
    resource_observer = None
    resource_manifest = None
    def profile_transform(base):
        if astra_medium or astra_high:
            from agent_memory_lab.experiment_orchestrator.pandas_probe_policy import astra_medium_runtime_profile
            base = astra_medium_runtime_profile(base, effort=effort)
        profile = pandas_goal_runtime_profile(base, max_model_requests=limits["requests"],
                                               max_model_wall_seconds=limits["seconds"])
        from agent_memory_lab.experiment_orchestrator.pandas_goal_resources import resource_runtime_profile
        profile = resource_runtime_profile(profile)
        return profile
    from agent_memory_lab.experiment_orchestrator.pandas_goal_resources import (
        observe_goal_resources, resource_policy_manifest,
    )
    resource_observer = observe_goal_resources
    resource_manifest = resource_policy_manifest()
    if (resource_admission["thread_policy"]["environment"] != resource_manifest["environment"]
            or resource_admission["image_content_id"] != image.image_content_id
            or reaper_proof["resource_policy"] != resource_manifest
            or reaper_proof["image_content_id"] != image.image_content_id):
        raise ValueError("thread policy or solver image differs from resource proof")
    goal = PandasGoalControl(recorder, max_turns=limits["turns"], max_seconds=limits["seconds"],
                            max_requests=limits["requests"], resource_observer=resource_observer)
    backend = ProductionProbeBackend(plan, solver_image=image, catalog_builder=goal_catalog,
        scenario_loader=load_goal_task, profile_transform=profile_transform,
        diagnostic_idle_seconds=1799 if astra_medium or astra_high else 120,
        success_capture=False, goal_control=goal)
    base_profile = next(p for p in backend.runtime.execution_environment_runtime.construction_spec.gateway_profiles
                        if p.coding_agent_id == "codex")
    if pandas_goal_runtime_profile(base_profile).profile_content_sha256 != guard_proof["profile"]["profile_content_sha256"]:
        raise ValueError("gateway profile differs from cumulative budget preflight")
    if astra_medium or astra_high:
        from agent_memory_lab.experiment_orchestrator.pandas_probe_policy import astra_medium_runtime_profile
        from agent_memory_lab.experiment_orchestrator.pandas_goal_resources import resource_runtime_profile
        checked = resource_runtime_profile(pandas_goal_runtime_profile(
            astra_medium_runtime_profile(base_profile, effort=effort), max_model_requests=300))
        if checked.profile_content_sha256 != guard_proof["astra_high_profile" if astra_high else "astra_profile"]["profile_content_sha256"]:
            raise ValueError("Astra medium differs from preflighted model profile")
    scenario_root = backend.scenario_store / SCENARIO_ID
    scenario = load_goal_task(scenario_root, TASK_ID)
    catalog = goal_catalog(backend.spec.evaluator.catalog, SCENARIO_ID, scenario)
    baseline_manifest, baseline_manifest_pin = _proof(
        "artifacts/pandas-goal-v1/preflight/baseline-evaluation-all-methods-001/manifest.json")
    if (baseline_manifest_pin["sha256"] != baseline.get("manifest_sha256")
            or baseline_manifest.get("projection_sha256") != probe_task_content_sha256(scenario)):
        raise ValueError("qualified baseline does not bind the selected task projection")
    config = {"schema": "pandas-goal-v1.run/v1", "stage": stage, "plan": asdict(plan),
        "goal": "Target and initially-passing file-level regression checks both pass",
        "outer_turn_definition": "One native CLI invocation, same provider session; initial counts as turn 1",
        "max_model_requests": limits["requests"], "work_wall_includes": ["setup", "diagnostic", "evaluation", "cleanup"],
        "recovery_parent": recovery_pin, "recovery_parent_plan": parent_plan_pin if recover_from else None,
        "resource_preflight": resource_pin,
        "pid1_reaper_preflight": reaper_pin,
        "resource_policy": resource_manifest, "remaining_authorized_budget": limits,
        "preflight_outside_work_wall": True, "cleanup_evaluation_reserve_seconds": goal.RESERVE_SECONDS,
        "candidate_reuse": "Exact whole snapshot tree plus evaluation semantic commitment",
        "qualified_baseline": goal_baseline_manifest(scenario_root),
        "preflights": [network_pin, baseline_pin, baseline_manifest_pin, guard_pin],
        "projection_sha256": probe_task_content_sha256(scenario), "catalog_sha256": catalog.content_sha256,
        "solver_image": image.image_content_id, "base_model_runtime": asdict(backend.profile.model_runtime),
        "actual_diagnostic_effort": effort,
        "diagnostic_idle_timeout_seconds": 1799 if astra_medium or astra_high else 120,
        "actual_model_runtime": asdict(backend.profile.model_runtime),
        "gateway_profile_sha256": backend.profile.profile_content_sha256,
        "memory": "No memory injected or written; source solvability calibration only",
        "feedback": "Only existing sanitized target/regression pass-fail; no hidden test content",
        "public_trace": {"max_turns": limits["turns"], "max_records_per_turn": 256,
                         "max_turn_bytes": 1048576, "max_field_bytes": 16384},
        "formal_score_allowed": False}
    _write_json(directory / "plan.json", {"config": config, "sha256": canonical_hash(config)})
    implementation = _implementation_manifest()
    _write_json(directory / "implementation.json", implementation)
    _archive_implementation_sources(directory, implementation)
    run_id = "pandas-goal-" + uuid.uuid4().hex[:16]
    _write_json(directory / "result.json", {"status": "running", "run_id": run_id})
    started = time.monotonic()
    outcome = backend.execute(task=task, run_id=run_id, source=True, memory=None, memory_text=None,
                              work_root=directory / "work")
    telemetry = outcome.diagnostics or {}
    goal_result = telemetry.get("goal", {})
    trace = goal_result.get("public_tool_trace", {})
    trace_complete = bool(trace.get("turns")) and not trace.get("failures") and all(
        row.get("snapshot_persisted") is True and row.get("process_count", 0) > 0
        and not row.get("omissions") for row in trace.get("turns", ()))
    result = {"schema": "pandas-goal-v1.result/v1", "run_id": run_id,
        "status": outcome.status, "failure_reason": outcome.failure_reason,
        "target_pass": outcome.target_pass, "qualified_regression_pass": outcome.regression_pass,
        "cleanup_proven": telemetry.get("cleanup_proven", False),
        "elapsed_seconds": time.monotonic() - started, "goal": goal_result,
        "public_trace_complete_within_declared_bounds": trace_complete,
        "source_gate_passed": (outcome.status == "completed" and outcome.target_pass is True
            and outcome.regression_pass is True and telemetry.get("cleanup_proven") is True),
        "memory_written": False, "formal_score_allowed": False}
    _write_json(directory / "result.json", result)
    print(json.dumps({k: result[k] for k in ("run_id", "status", "failure_reason", "target_pass",
        "qualified_regression_pass", "cleanup_proven", "elapsed_seconds", "source_gate_passed")},
        sort_keys=True), flush=True)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", default="goal-001")
    parser.add_argument("--recover-from")
    parser.add_argument("--astra-medium", action="store_true")
    parser.add_argument("--astra-high", action="store_true")
    parser.add_argument("--max-total-seconds", type=int, default=3600)
    parser.add_argument("--max-model-requests", type=int, default=120)
    args = parser.parse_args()
    run(args.stage, args.recover_from, astra_medium=args.astra_medium,
        max_model_requests=args.max_model_requests, astra_high=args.astra_high, max_total_seconds=args.max_total_seconds)


if __name__ == "__main__":
    main()
