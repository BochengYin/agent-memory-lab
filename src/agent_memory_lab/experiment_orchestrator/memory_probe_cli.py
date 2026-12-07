"""CLI planning and reporting for bounded diagnostic memory probes."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import TextIO

from agent_memory_lab.experiment_orchestrator.memory_probe_protocol import (
    ProbeEpisode,
    ProbePlan,
    ProbeTask,
    build_probe_report,
    build_probe_schedule,
    dump_probe_plan,
    load_probe_plan,
    probe_cell_result_from_dict,
    probe_plan_to_dict,
    seal_probe_plan,
)
from agent_memory_lab.experiment_orchestrator.memory_probe_scenarios import (
    load_probe_pairs,
    load_probe_task,
    probe_task_content_sha256,
)

_ROOT = Path(__file__).resolve().parents[3]
_INVENTORY = _ROOT / "experiment_plans/memory-probe-v1/pilot.json"
_SCENARIO_STORE = _ROOT / "benchmarks/coding_agent_memory_continuity/repository_scenarios"
_BUDGETS = (
    "source_max_attempts", "source_timeout_seconds", "reader_timeout_seconds",
    "capture_timeout_seconds", "evaluation_timeout_seconds", "total_wall_seconds",
    "max_memory_chars",
)


def add_memory_probe_parser(subparsers: argparse._SubParsersAction) -> None:
    parser = subparsers.add_parser(
        "memory-probe", help="plan, validate, and report small diagnostic memory probes"
    )
    commands = parser.add_subparsers(dest="memory_probe_command", required=True)
    plan = commands.add_parser("plan", help="seal a smoke or two-family diagnostic pilot")
    plan.add_argument("--stage", choices=("smoke", "pilot"), default="smoke")
    plan.add_argument("--inventory", type=Path, default=_INVENTORY)
    plan.add_argument("--output", type=Path, required=True)
    plan.add_argument("--plan-id")
    plan.add_argument("--agent-id", choices=("codex", "claude-code"), default="codex")
    plan.add_argument("--seed", type=int, default=731)
    plan.add_argument("--repetitions", type=int, default=1)
    for role in ("source", "writer", "reader"):
        plan.add_argument(f"--{role}-effort", choices=("low", "medium"), default="low")
    for name in _BUDGETS:
        plan.add_argument("--" + name.replace("_", "-"), type=int)
    validate = commands.add_parser("validate", help="validate sealed plan and original task guards")
    validate.add_argument("--plan", type=Path, required=True)
    validate.add_argument("--scenario-store", type=Path, default=_SCENARIO_STORE)
    report = commands.add_parser("report", help="report outcomes including absent assigned cells")
    report.add_argument("--plan", type=Path, required=True)
    report.add_argument("--results", type=Path, required=True)
    report.add_argument("--output", type=Path)
    run = commands.add_parser("run", help="execute one bounded sealed diagnostic probe")
    run.add_argument("--plan", type=Path, required=True)
    run.add_argument("--output-dir", type=Path, required=True)


def _inventory_plan(args: argparse.Namespace) -> ProbePlan:
    inventory = json.loads(args.inventory.read_text(encoding="utf-8"))
    if (
        type(inventory) is not dict
        or inventory.get("schema_version") != 1
        or inventory.get("document_kind") != "candidate_inventory"
        or inventory.get("suite_id") != "memory-probe-v1"
    ):
        raise ValueError("unsupported memory-probe candidate inventory")
    families = inventory.get("families")
    if type(families) is not list or not families:
        raise ValueError("inventory must contain candidate families")
    indexed = {}
    for family in families:
        if type(family) is not dict or type(family.get("family_id")) is not str:
            raise ValueError("invalid candidate family")
        if family["family_id"] in indexed:
            raise ValueError("candidate family ids must be unique")
        indexed[family["family_id"]] = family
    if args.stage == "smoke":
        selected = (inventory.get("stage_0_family_id"),)
        counterparts = {}
        arms = ("none", "matched")
    else:
        stress = inventory.get("unrelated_stress_candidates")
        if type(stress) is not list or not stress:
            raise ValueError("pilot requires explicit candidate mismatches")
        first = stress[0]
        if type(first) is not dict:
            raise ValueError("invalid pilot stress candidate")
        selected = (first.get("source_family_id"), first.get("target_family_id"))
        if selected[0] == selected[1] or any(type(item) is not str for item in selected):
            raise ValueError("pilot stress candidate must name different source families")
        # Both directions must be explicitly declared; no automatic claim that a
        # random alternative source is a meaningful counterexample.
        required = {(selected[0], selected[1]), (selected[1], selected[0])}
        declared = {
            (entry.get("source_family_id"), entry.get("target_family_id"))
            for entry in stress if type(entry) is dict and entry.get("counterexample") is False
        }
        if not required.issubset(declared):
            raise ValueError("pilot requires both explicit unrelated stress directions")
        counterparts = {selected[0]: selected[1], selected[1]: selected[0]}
        arms = ("none", "matched", "mismatched")
    episodes = []
    for family_id in selected:
        if family_id not in indexed:
            raise ValueError("selected family is absent from inventory")
        family = indexed[family_id]
        try:
            source = ProbeTask(family["scenario_id"], family["source_task_id"])
            target = ProbeTask(family["scenario_id"], family["related_target_task_id"])
        except KeyError as error:
            raise ValueError("candidate family lacks task identity") from error
        episodes.append(ProbeEpisode(
            family_id, source, target, memory_source_episode_id=counterparts.get(family_id)
        ))
    overrides = {name: getattr(args, name) for name in _BUDGETS if getattr(args, name) is not None}
    return ProbePlan(
        plan_id=args.plan_id or f"memory-probe-{args.stage}-v1",
        episodes=tuple(episodes), agent_id=args.agent_id, arms=arms,
        seed=args.seed, repetitions=args.repetitions,
        source_effort=args.source_effort, writer_effort=args.writer_effort,
        reader_effort=args.reader_effort, **overrides,
    )


def handle_memory_probe(args: argparse.Namespace, *, stdout: TextIO = sys.stdout) -> int:
    """Execute local protocol operations; the parent CLI owns error formatting."""
    exit_code = 0
    if args.memory_probe_command == "plan":
        plan = _inventory_plan(args)
        if args.output.exists():
            raise ValueError("output plan already exists; choose a new plan path")
        args.output.parent.mkdir(parents=True, exist_ok=True)
        dump_probe_plan(plan, args.output)
        value = {
            **probe_plan_to_dict(plan),
            "assigned_cells": len(build_probe_schedule(plan)),
            "scope": "diagnostic calibration; chronology and counterexample coverage unverified",
        }
    elif args.memory_probe_command == "validate":
        plan = load_probe_plan(args.plan)
        task_hashes = {}
        pairs_by_scenario = {}
        for episode in plan.episodes:
            for task in (episode.source, episode.target):
                key = f"{task.scenario_id}/{task.coding_task_id}"
                if key not in task_hashes:
                    projected = load_probe_task(
                        args.scenario_store / task.scenario_id, task.coding_task_id
                    )
                    task_hashes[key] = probe_task_content_sha256(projected)
            if episode.relation == "related":
                if episode.source.scenario_id != episode.target.scenario_id:
                    raise ValueError("related episode must match an explicit within-scenario pair")
                scenario_id = episode.source.scenario_id
                if scenario_id not in pairs_by_scenario:
                    pairs_by_scenario[scenario_id] = load_probe_pairs(
                        args.scenario_store / scenario_id
                    )
                if not any(
                    pair.source_task_id == episode.source.coding_task_id
                    and pair.target_task_id == episode.target.coding_task_id
                    for pair in pairs_by_scenario[scenario_id]
                ):
                    raise ValueError("related episode is absent from declared pair_map")
        value = {
            "plan_id": plan.plan_id, "plan_seal": seal_probe_plan(plan),
            "assigned_cells": len(build_probe_schedule(plan)),
            "validation": "structural_only", "provider_effort_verified": False,
            "executable_runtime_verified": False, "task_content_sha256": task_hashes,
        }
    elif args.memory_probe_command == "report":
        plan = load_probe_plan(args.plan)
        payload = json.loads(args.results.read_text(encoding="utf-8"))
        if type(payload) is dict:
            if payload.get("plan_seal") != seal_probe_plan(plan):
                raise ValueError("result document does not bind this sealed plan")
            payload = payload.get("cells")
        if type(payload) is not list:
            raise ValueError("results must be a JSON array or a sealed report with cells")
        value = build_probe_report(plan, [probe_cell_result_from_dict(item) for item in payload])
        if args.output is not None:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(
                json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8"
            )
    elif args.memory_probe_command == "run":
        from agent_memory_lab.experiment_orchestrator.memory_probe_application import (
            run_memory_probe,
        )

        report = run_memory_probe(plan_path=args.plan, output_dir=args.output_dir)
        exit_code = 2 if report.get("stop_reason") else 0
        value = {
            "plan_id": report.get("plan_id"),
            "plan_seal": report.get("plan_seal"),
            "assigned_cells": report.get("assigned_cells"),
            "per_arm": report.get("per_arm"),
            "stop_reason": report.get("stop_reason"),
            "preflight": report.get("diagnostics", {}).get("preflight"),
            "report_path": str(args.output_dir / "report.json"),
        }
    else:
        raise ValueError("unsupported memory-probe command")
    stdout.write(json.dumps(value, indent=2, sort_keys=True) + "\n")
    return exit_code
