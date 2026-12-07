"""Finite, paired SymPy task sequence with a fresh, online v2 memory bank.

This is an initial development experiment, not a held-out or stability claim.
Each task gets its own original checkout and native sessions. Only admitted
cards from earlier positions of the memory arm can cross task boundaries.
"""
from __future__ import annotations

import argparse
from dataclasses import asdict, replace
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import time

from agent_memory_lab.experiment_orchestrator.memory_probe_application import _write_json
from agent_memory_lab.experiment_orchestrator.memory_probe_memory import MemoryCardError
from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import (
    concept_overlap, render_lessons_prompt, select_cards,
)

ROOT = Path(__file__).resolve().parents[2]
SCENARIO = "swe-context-sympy-10"
TASKS = ("exp-18199", "exp-19487", "exp-21055", "rel-17377", "rel-18212",
         "rel-19558", "rel-19484", "rel-21203", "rel-21309", "rel-9384")
PROFILE = "claude-sonnet5-low-sequence-v1"
SCHEMA = "rsi-memory-v1.sympy-sequence/v1"


def canonical(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                    ensure_ascii=False, allow_nan=False).encode()).hexdigest()


def file_sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def source_pins():
    files = sorted((*ROOT.joinpath("src").rglob("*.py"),
                    *ROOT.joinpath("tools/rsi_memory_study").glob("*.py")))
    return {str(p.relative_to(ROOT)): file_sha(p) for p in files if not p.is_symlink()}


def assignments(*, qualification=False):
    if qualification:
        # Repeated public task here qualifies the plumbing, not coding accuracy.
        # These cells are excluded from the ten-position result denominator.
        return [dict(cell_id="qualification-memory", scenario_id="memory-probe-synthetic-v2",
                     task_id="numeric-related-v1", role="source", arm="memory",
                     position=1, repetition=1, family="qualification", dataset="qualification"),
                dict(cell_id="qualification-read", scenario_id="memory-probe-synthetic-v2",
                     task_id="numeric-columns-v1", role="target", arm="memory",
                     position=2, repetition=1, family="qualification", dataset="qualification"),
                dict(cell_id="qualification-none", scenario_id="memory-probe-synthetic-v2",
                     task_id="numeric-columns-v1", role="target", arm="none",
                     position=2, repetition=1, family="qualification", dataset="qualification")]
    rows = []
    for position, task in enumerate(TASKS, 1):
        order = ("none", "memory") if position % 2 else ("memory", "none")
        for arm in order:
            rows.append(dict(cell_id=f"p{position:02d}-{arm}-{task}", scenario_id=SCENARIO,
                task_id=task, role="source" if arm == "memory" else "target", arm=arm,
                position=position, repetition=1, family="sympy-sequence", dataset="development"))
    return rows


def choose_memory(bank, task_text, encode):
    """The selector only sees the current public request, never its evaluation."""
    selected = select_cards(tuple(item["card"] for item in bank), task_text, limit=2)
    dropped = []
    while selected:
        try:
            body = render_lessons_prompt(selected, task_text)
            if len(encode(body)) <= 2048:
                break
        except MemoryCardError:
            pass
        dropped.append(selected[-1].memory_id)
        selected = selected[:-1]
    else:
        body = ""
    facts = {
        "bank_size_before": len(bank),
        "bank_before": [{k: v for k, v in item.items() if k != "card"} for item in bank],
        "selected": [{"memory_id": c.memory_id, "sha256": c.content_sha256,
                      "source_task_id": c.source_task_id,
                      "matched_concepts": list(concept_overlap(c, task_text))} for c in selected],
        "dropped_for_budget": dropped,
        "body_sha256": hashlib.sha256(body.encode()).hexdigest() if body else None,
        "body_bytes": len(body.encode()), "proxy_tokens": len(encode(body)),
        "selector": "v2-public-concept-overlap-chronological-ties-max2-2048tokens-6000bytes",
    }
    return selected, body, facts


def bank_record(card, row, result):
    return {"card": card, "memory_id": card.memory_id, "sha256": card.content_sha256,
            "source_task_id": row["task_id"], "source_position": row["position"],
            "source_cell_id": row["cell_id"], "source_run_id": result["run_id"],
            "memory_file": result["memory_file"]}


def check_bank(bank, row):
    if row["arm"] == "none" and bank:
        raise ValueError("NONE must never consume or accumulate a bank")
    if any(item["source_position"] >= row["position"] for item in bank):
        raise ValueError("memory must come strictly from earlier task positions")
    if any(item["card"].source_task_id != item["source_task_id"] for item in bank):
        raise ValueError("memory lineage differs from its admitted card")


def public_task_text(row):
    path = ROOT / "benchmarks/coding_agent_memory_continuity/repository_scenarios" / row["scenario_id"]
    return (path / "public/coding_tasks" / (row["task_id"] + ".md")).read_text()


def make_study(output):
    from agent_memory_lab.experiment_orchestrator.memory_probe_study_run import Study
    from tools.rsi_memory_study.profiles import build_rsi_profile

    def profile_transform(profile):
        return build_rsi_profile(profile, PROFILE, role="source", inline_capture=True).gateway_profile
    study = Study(output, source_seconds=900, reader_seconds=900, source_attempts=1,
        reader_effort="high", agent_id="claude-code", evaluation_seconds=120,
        profile_transform=profile_transform, success_capture=True, capture_format="transferable-lesson-v2")
    study.plan = replace(study.plan, source_effort="high", total_wall_seconds=43200)
    study.backend.plan = study.plan
    study.backend.diagnostic_idle_seconds = 800
    return study


def expected_task_semantics(study, rows):
    """Freeze evaluator hashes before solving; evaluator bodies stay opaque."""
    from agent_memory_lab.experiment_orchestrator.memory_probe_bindings import build_probe_run_plan, probe_policies
    result = {}
    for row in rows:
        key = row["scenario_id"] + "/" + row["task_id"]
        if key in result:
            continue
        task = study.backend.scenario_loader(study.backend.scenario_store / row["scenario_id"], row["task_id"])
        catalog = study.backend.catalog_builder(study.backend.spec.evaluator.catalog, row["scenario_id"], task)
        policies, _ = probe_policies(study.plan, source=False, diagnostic_idle_seconds=800,
            required_invocation_count=task.learning_evaluation_invocation_plan_for_task(1).required_invocation_count,
            evaluation_cap_seconds=study.backend.evaluation_cap_seconds)
        plan = build_probe_run_plan("sequence-precommitment", task, "claude-code", "none", catalog, policies)
        fixed = asdict(plan.positions[0].evaluation_semantic_commitment)
        fixed.pop("evaluation_request_context_sha256")
        result[key] = {"source_revision": task.source_revision, "fixed_evaluation": fixed}
    return result


def configuration(*, qualification=False):
    from agent_memory_lab.experiment_orchestrator.memory_probe_claude_sequence_workflow import workflow_selection
    return {"schema": SCHEMA, "scenario": SCENARIO, "qualification": qualification,
        "profile_id": PROFILE, "agent_workflow": workflow_selection(),
        "task_order": list(TASKS), "assignments": assignments(qualification=qualification),
        "solver_seconds": 900, "evaluation_seconds": 120, "capture_seconds": 90,
        "formal_attempts": 1, "max_requests_per_phase": 100, "max_concurrency": 4,
        "initial_bank": [], "memory_format": "transferable-lesson-v2",
        "retrieval_limit": 2, "memory_proxy_tokens_max": 2048,
        "writeback_rule": "both_authoritative_checks_pass_valid_capture_cleanup_proven",
        "ordinary_failure_continues": True, "source_code_reset_each_task": True,
        "external_past_cards_allowed": False, "heldout": False,
        "scope": "one initial complete task sequence per arm; no stability or equal-cost claim"}


def validate_public_inventory():
    import yaml
    path = ROOT / "benchmarks/coding_agent_memory_continuity/repository_scenarios" / SCENARIO / "scenario.yaml"
    metadata = yaml.safe_load(path.read_text())
    if metadata["code_state_policy"] != "reset" or tuple(
            x["coding_task_id"] for x in metadata["coding_tasks"]) != TASKS:
        raise ValueError("public task inventory/order changed")
    return {"scenario_manifest_sha256": file_sha(path), "public_tasks": {
        task: file_sha(path.parent / "public/coding_tasks" / (task + ".md")) for task in TASKS}}


def phase_evidence(telemetry):
    return [{"stage": p.get("stage"), "result": p.get("result"),
             "elapsed_seconds": p.get("elapsed_seconds"), "gateway_runtime": p.get("gateway_runtime"),
             "workflow_shared_phase": p.get("workflow_shared_phase")} for p in telemetry.get("phases", [])]


def run(output, *, qualification=False, qualification_proof=None):
    from agent_memory_lab.experiment_orchestrator import memory_probe_claude_sequence_workflow as workflow
    from tools.rsi_memory_study.diagnostics import DiagnosticAgent
    from agent_memory_lab.experiment_orchestrator.memory_probe_study_run import _read_study_card
    from tools.rsi_memory_study.sequence_audit import audit_cell, audit_sequence

    config = configuration(qualification=qualification)
    inventory = validate_public_inventory()
    qualification_ref = None
    if not qualification:
        if qualification_proof is None:
            raise ValueError("a completed native sequence qualification is required")
        proof_path = Path(qualification_proof).resolve()
        if not proof_path.is_relative_to(ROOT / "artifacts/rsi-memory-v1") or proof_path.is_symlink():
            raise ValueError("qualification proof must be an owned study artifact")
        proof = json.loads(proof_path.read_text())
        prior = json.loads((proof_path.parent / "sequence-seal.json").read_text())
        if (proof.get("proof_valid") is not True or proof.get("registered_cells") != 3
                or prior["config"]["qualification"] is not True or prior["source_pins"] != source_pins()
                or prior["config"]["agent_workflow"] != config["agent_workflow"]):
            raise ValueError("qualification did not prove this exact frozen sequence implementation")
        fresh = build_report(proof_path.parent)
        recheck = audit_sequence(proof_path.parent, prior["config"]["assignments"], fresh["rows"])
        if recheck["proof_valid"] is not True:
            raise ValueError("native qualification changed or is incomplete")
        qualification_ref = {"path": str(proof_path.relative_to(ROOT)), "sha256": file_sha(proof_path)}
    # Exclusive reservation precedes image/provider admission. Re-running an
    # already reserved folder cannot silently replace any historical sample.
    output.mkdir(parents=True, exist_ok=False)
    pins = source_pins()
    seal = {"schema": SCHEMA, "config": config, "config_sha256": canonical(config),
            "inventory": inventory, "source_pins": pins, "source_pins_sha256": canonical(pins),
            "native_qualification": qualification_ref,
            "created_at_utc": datetime.now(timezone.utc).isoformat(),
            "started_monotonic": time.monotonic(), "pid": os.getpid()}
    _write_json(output / "sequence-seal.json", seal)
    for name in ("src", "tools"):
        for relative, digest in pins.items():
            if relative.split("/")[0] != name:
                continue
            destination = output / "source-archive" / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            raw = (ROOT / relative).read_bytes()
            if hashlib.sha256(raw).hexdigest() != digest:
                raise ValueError("source changed while archiving")
            destination.write_bytes(raw)
    study = make_study(output)
    stage = "stage5-sequence-qualification" if qualification else "stage5-sympy-online-sequence"
    rows = config["assignments"]
    _write_json(output / "expected-task-semantics.json", expected_task_semantics(study, rows))
    study.freeze_stage(stage, rows, notes={"sequence_config_sha256": seal["config_sha256"],
        "purpose": config["scope"], "inventory": inventory,
        "capture_availability": "per-row source MEMORY only; NONE and qualification readers disabled",
        "expected_task_semantics_sha256": file_sha(output / "expected-task-semantics.json")})
    bank = []
    results = []
    for row in rows:
        if source_pins() != pins or validate_public_inventory() != inventory:
            raise ValueError("execution source or public inventory changed during frozen sequence")
        active_bank = bank if row["arm"] == "memory" else []
        check_bank(active_bank, row)
        selected, body, facts = choose_memory(active_bank, public_task_text(row), study.encode)
        if qualification and row["cell_id"] == "qualification-read" and not selected:
            raise ValueError("qualification did not select a past lesson for actual delivery")
        directory = output / stage
        (directory / "selections").mkdir(exist_ok=True)
        _write_json(directory / "selections" / (row["cell_id"] + ".json"), facts)
        if body:
            exposure = directory / "exposures" / (row["cell_id"] + ".txt")
            exposure.parent.mkdir(parents=True, exist_ok=True)
            exposure.write_text(body)
        diagnostic = lambda agent, cid=row["cell_id"]: DiagnosticAgent(agent,
            directory / "diagnostics" / (cid + ".json"), observe_claude_review_workflow=True)
        capture = row["role"] == "source"
        study.backend.success_capture = capture
        study.backend.agent_wrapper = workflow.ClaudeSequenceWorkflowWrapper(
            workflow.workflow_selection(), diagnostic,
            receipt_path=(directory / "workflow-receipts" / (row["cell_id"] + ".json")).resolve(),
            memory_text=body or None, selected_memory_ids=tuple(c.memory_id for c in selected),
            memory_manifest_sha256=canonical(facts), capture_enabled=capture)
        before = [{k: v for k, v in item.items() if k != "card"} for item in bank]
        _write_json(output / "live-status.json", {"status": "RUNNING", "cell": row,
            "completed": len(results), "bank_size": len(bank), "pid": os.getpid(),
            "at_utc": datetime.now(timezone.utc).isoformat(), "monotonic": time.monotonic()})
        try:
            result, new_card = study.execute(stage, row, card=selected[0] if selected else None,
                body=body or None, source=capture, allow_source_memory=capture, bank_facts=facts)
        except Exception:
            failed = next((c for c in study.cells if c["cell_id"] == row["cell_id"]), {})
            telemetry_path = directory / "work" / row["cell_id"] / "telemetry.json"
            telemetry = json.loads(telemetry_path.read_text()) if telemetry_path.is_file() else {}
            attempts = telemetry.get("attempts", [])
            capture_only = (failed.get("cleanup_proven") is True
                and failed.get("failure_reason") == "capture_validation_failed"
                and telemetry.get("capture_candidate_unchanged") is True and len(attempts) == 1
                and attempts[0].get("target_passed") is True and attempts[0].get("regression_passed") is True
                and attempts[0].get("infrastructure_failure") is False)
            if not capture_only:
                _write_json(output / "live-status.json", {"status": "STOPPED_INFRASTRUCTURE_REQUIRES_AUDIT",
                    "cell": row, "completed": len(results), "pid": os.getpid(),
                    "at_utc": datetime.now(timezone.utc).isoformat()})
                build_report(output)
                raise
            # Preserve the failed capture record and coding verdict without
            # retrying the task, fabricating a card, or dropping the position.
            result, new_card = failed, None
            result["capture_only_failure_continued"] = True
        result["memory_written"] = new_card is not None
        telemetry = json.loads((directory / "work" / row["cell_id"] / "telemetry.json").read_text())
        result["sequence_audit"] = audit_cell(output, row, result, telemetry, facts)
        study.persist()
        if new_card is not None and result["sequence_audit"]["capture_admitted"] is True:
            if not (capture and result.get("target_pass") is True and result.get("regression_pass") is True
                    and result.get("cleanup_proven") is True):
                raise ValueError("only a safe, successful memory-arm task may write back")
            persisted = _read_study_card(output, result["memory_file"])
            if persisted != new_card:
                raise ValueError("persisted memory differs from captured card")
            bank.append(bank_record(new_card, row, result))
            result["memory_admitted"] = True
        else:
            result["memory_admitted"] = False
        after = [{k: v for k, v in item.items() if k != "card"} for item in bank]
        has_bank = row["arm"] == "memory"
        result.update(bank_before_sha256=canonical(before) if has_bank else canonical([]),
                      bank_after_sha256=canonical(after) if has_bank else canonical([]),
                      bank_size_before=len(before) if has_bank else 0,
                      bank_size_after=len(after) if has_bank else 0,
                      memory_written=new_card is not None)
        study.persist()
        _write_json(output / "bank.json", {"schema": SCHEMA, "arm": "memory", "entries": after})
        results.append(result)
        build_report(output)
        if qualification and (result["sequence_audit"]["proof_valid"] is not True
                or capture and result["sequence_audit"]["capture_admitted"] is not True):
            raise ValueError("qualification did not prove valid v2 read-only capture")
        if result["status"] == "completed" and result["sequence_audit"]["proof_valid"] is not True:
            raise ValueError("completed coding execution has unproven metadata; expansion requires audit")
    if source_pins() != pins:
        raise ValueError("source changed before sequence close")
    _write_json(output / "sequence-closed.json", {"schema": SCHEMA, "status": "COMPLETED",
        "expected_cells": len(rows), "completed_cells": len(results),
        "source_pins_unchanged": True, "bank_size": len(bank),
        "ended_at_utc": datetime.now(timezone.utc).isoformat(), "ended_monotonic": time.monotonic(),
        "elapsed_seconds": time.monotonic() - seal["started_monotonic"],
        "cells_sha256": file_sha(output / "cells.json"), "bank_sha256": file_sha(output / "bank.json")})
    _write_json(output / "live-status.json", {"status": "COMPLETED", "completed": len(results),
        "bank_size": len(bank), "pid": os.getpid(), "at_utc": datetime.now(timezone.utc).isoformat()})
    report = build_report(output)
    audit = audit_sequence(output, rows, report["rows"])
    _write_json(output / "sequence-independent-audit.json", audit)
    if not audit["proof_valid"]:
        raise ValueError("closed sequence evidence did not pass independent audit")
    return report


def build_report(output):
    from tools.rsi_memory_study.sequence_audit import audit_cell
    seal = json.loads((output / "sequence-seal.json").read_text())
    cells = json.loads((output / "cells.json").read_text()) if (output / "cells.json").exists() else []
    planned = seal["config"]["assignments"]
    indexed = {cell["cell_id"]: cell for cell in cells}
    report_rows = []
    for row in planned:
        cell = indexed.get(row["cell_id"], {})
        path = output / cell.get("stage", "") / "work" / row["cell_id"] / "telemetry.json"
        telemetry = json.loads(path.read_text()) if path.is_file() else {}
        attempts = telemetry.get("attempts", [])
        verdicts = [event for event in telemetry.get("events", []) if event.get("event") == "evaluation_verdict"]
        # A capture error must not erase a completed formal coding evaluation.
        target, regression = cell.get("target_pass"), cell.get("regression_pass")
        if len(attempts) == 1:
            target = attempts[0].get("target_passed", target)
            regression = attempts[0].get("regression_passed", regression)
        if len(verdicts) == 1:
            target = verdicts[0].get("target_pass", target)
            regression = verdicts[0].get("regression_pass", regression)
        proof = cell.get("sequence_audit", {})
        selection_path = output / cell.get("stage", "") / "selections" / (row["cell_id"] + ".json")
        if telemetry and selection_path.is_file():
            selection = json.loads(selection_path.read_text())
            proof = audit_cell(output, row, cell, telemetry, selection)
        raw_safe_pass = target is True and regression is True and cell.get("cleanup_proven") is True
        safe_pass = raw_safe_pass and proof.get("proof_valid") is True
        report_rows.append({**row, "status": cell.get("status", "not_started"),
            "target_pass": target, "regression_pass": regression, "safe_pass": safe_pass,
            "raw_safe_pass": raw_safe_pass, "sequence_audit": proof,
            "cleanup_proven": cell.get("cleanup_proven"), "run_id": cell.get("run_id"),
            "failure_reason": cell.get("failure_reason"), "elapsed_seconds": cell.get("elapsed_seconds"),
            "bank_size_before": cell.get("bank_size_before"), "bank_size_after": cell.get("bank_size_after"),
            "selected": (cell.get("bank") or {}).get("selected", []), "memory_exposed": cell.get("exposed"),
            "memory_written": cell.get("memory_written", False), "memory_file": cell.get("memory_file"),
            "memory_admitted": cell.get("memory_admitted", False),
            "capture_candidate_unchanged": telemetry.get("capture_candidate_unchanged"),
            "formal_attempts_observed": len(attempts), "phases": phase_evidence(telemetry)})
    summaries = {}
    for arm in ("none", "memory"):
        arm_rows = [r for r in report_rows if r["arm"] == arm]
        summaries[arm] = {"planned": len(arm_rows),
            "terminal": sum(r["status"] not in ("not_started", "running") for r in arm_rows),
            "target_pass": sum(r["target_pass"] is True for r in arm_rows),
            "regression_pass": sum(r["regression_pass"] is True for r in arm_rows),
            "safe_pass": sum(r["safe_pass"] for r in arm_rows),
            "proof_valid": sum(r["sequence_audit"].get("proof_valid") is True for r in arm_rows),
            "memory_written": sum(r["memory_written"] for r in arm_rows),
            "memory_admitted": sum(r["memory_admitted"] for r in arm_rows),
            "memory_selected_tasks": sum(bool(r["selected"]) for r in arm_rows)}
        summaries[arm]["costs_by_phase"] = {}
        for phase in ("diagnostic", "capture", "evaluation", "close"):
            observed = [p for r in arm_rows for p in r["phases"] if p["stage"] == phase]
            wire = [p["gateway_runtime"] for p in observed if (p.get("gateway_runtime") or {}).get("status") == "observed"]
            summaries[arm]["costs_by_phase"][phase] = {
                "phases": len(observed), "elapsed_seconds": sum(p.get("elapsed_seconds") or 0 for p in observed),
                "observed_wire_phases": len(wire),
                **{k: sum(w.get(k) or 0 for w in wire) for k in ("model_request_count", "input_tokens", "output_tokens")}}
    paired = []
    for task in TASKS:
        pair = {r["arm"]: r for r in report_rows if r["task_id"] == task}
        if set(pair) != {"none", "memory"}:
            continue
        both_evaluated = all(pair[a]["target_pass"] is not None and pair[a]["regression_pass"] is not None
                             for a in ("none", "memory"))
        paired.append({"task_id": task, "both_evaluated": both_evaluated,
            "none_safe_pass": pair["none"]["safe_pass"], "memory_safe_pass": pair["memory"]["safe_pass"],
            "memory_only_pass": both_evaluated and pair["memory"]["safe_pass"] and not pair["none"]["safe_pass"],
            "none_only_pass": both_evaluated and pair["none"]["safe_pass"] and not pair["memory"]["safe_pass"]})
    report = {"schema": SCHEMA, "scope": seal["config"]["scope"], "summaries": summaries,
        "rows": report_rows, "paired": paired, "closed": (output / "sequence-closed.json").is_file(),
        "evaluation_identity_groups": [dict(canonical_task_id=task,
            task_ids=[task, "rel-9384"] if task == "rel-21309" else [task]) for task in TASKS if task != "rel-9384"],
        "limitations": ["One initial sequence per arm; not stable rates or causal generalization.",
            "All ten task IDs retained; known rel-21309/rel-9384 shared evaluation identity limits independence.",
            "Only fixed benchmark regressions; not all upstream SymPy tests.",
            "Capture has separate cost; no equal total compute claim.",
            "Native prompt delivery proves exposure, not semantic adoption."]}
    _write_json(output / "sequence-report.json", report)
    lines = ["# SymPy 完整任务序列初试", "", "两组使用相同 Claude Sonnet 5 / LOW、每题900秒求解、一次正式评测。",
        "记忆组从空库开始；成功后最多90秒写回，成本单列。这是一遍初试，不是稳定性或 held-out 结论。", "",
        "| 位置 | 任务 | 无记忆 目标/回归 | 有记忆 目标/回归 | 记忆库 前→后 | 选中记忆来源 |", "|---|---|---|---|---|---|"]
    def score(row):
        if not row: return "未开始"
        return "/".join("通过" if row[k] is True else "失败" if row[k] is False else "未知"
                        for k in ("target_pass", "regression_pass"))
    for position, task in enumerate(TASKS, 1):
        pair = {r["arm"]: r for r in report_rows if r["task_id"] == task}
        memory = pair.get("memory", {})
        sources = ", ".join(r["source_task_id"] for r in memory.get("selected", [])) or "无"
        lines.append(f"| {position} | {task} | {score(pair.get('none'))} | {score(memory)} | "
                     f"{memory.get('bank_size_before', '—')}→{memory.get('bank_size_after', '—')} | {sources} |")
    lines += ["", "```json", json.dumps(summaries, ensure_ascii=False, indent=2), "```", "",
        "保留全部任务及失败记录。回归范围是各任务固定的 benchmark 检查，不是上游 SymPy 全量测试套件。",
        "rel-21309 与 rel-9384 的既有评测别名关系使10个位置不能视为10个独立任务证据。"]
    (output / "sequence-report.zh.md").write_text("\n".join(lines) + "\n")
    return report


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    parser.add_argument("--qualification", action="store_true")
    parser.add_argument("--report-only", action="store_true")
    parser.add_argument("--plan-only", action="store_true")
    parser.add_argument("--qualification-proof", type=Path)
    args = parser.parse_args()
    output = args.output.resolve()
    if not output.is_relative_to(ROOT / "artifacts/rsi-memory-v1"):
        raise ValueError("sequence output must be in the study artifact tree")
    if args.plan_only:
        print(json.dumps({"config": configuration(qualification=args.qualification),
                          "inventory": validate_public_inventory()}, indent=2))
    else:
        report = build_report(output) if args.report_only else run(output, qualification=args.qualification,
                                                                  qualification_proof=args.qualification_proof)
        print(json.dumps({"closed": report["closed"], "summaries": report["summaries"]}, sort_keys=True))


if __name__ == "__main__":
    main()
