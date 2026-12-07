"""MEDIUM paired repository sequences with target and regression kept separate.

Every invocation owns one repository, output directory and empty memory bank.
Model sessions and code reset per task. V2 writeback remains dual-PASS; that
admission rule must never turn a target PASS into a target FAIL in reporting.
"""
from __future__ import annotations

import argparse
from dataclasses import replace
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
from agent_memory_lab.experiment_orchestrator.memory_probe_medium_sequence_limits import MAX_PROVIDER_REQUESTS
import time

from agent_memory_lab.experiment_orchestrator.memory_probe_application import _write_json
from tools.rsi_memory_study.multirepo_inventory import (
    ROOT, REPO_IDS, SCENARIO_ROOT, RepoSpec, repo_spec, qualification_spec,
    validate_repo_spec, verify_repo_files,
)
from tools.rsi_memory_study.run_sequence import (
    canonical, file_sha, source_pins, choose_memory, expected_task_semantics, phase_evidence,
)

PROFILE = "claude-sonnet5-medium-multirepo-sequence-v1"
SCHEMA = "rsi-memory-v1.multirepo-medium-sequence/v1"
EVALUATION_SECONDS = 180


def assignments(spec):
    validate_repo_spec(spec)
    if spec.qualification:
        return [dict(cell_id="qualification-memory", scenario_id=spec.scenario_id,
            task_id="numeric-related-v1", role="source", arm="memory", position=1,
            repetition=1, family="qualification", dataset="qualification"),
            dict(cell_id="qualification-read", scenario_id=spec.scenario_id,
            task_id="numeric-columns-v1", role="target", arm="memory", position=2,
            repetition=1, family="qualification", dataset="qualification"),
            dict(cell_id="qualification-none", scenario_id=spec.scenario_id,
            task_id="numeric-columns-v1", role="target", arm="none", position=2,
            repetition=1, family="qualification", dataset="qualification")]
    return [dict(cell_id=f"p{position:02d}-{arm}-{task}", scenario_id=spec.scenario_id,
        task_id=task, role="source" if arm == "memory" else "target", arm=arm,
        position=position, repetition=1, family=spec.repo_id + "-sequence", dataset="development")
        for position, task in enumerate(spec.task_ids, 1)
        for arm in (("none", "memory") if position % 2 else ("memory", "none"))]


def configuration(spec, *, trial_identity=None):
    from agent_memory_lab.experiment_orchestrator.memory_probe_claude_medium_sequence_workflow import workflow_selection
    validate_repo_spec(spec)
    config = {"schema": SCHEMA, "repo_spec": spec.metadata(), "qualification": spec.qualification,
        "profile_id": PROFILE, "agent_workflow": workflow_selection(), "assignments": assignments(spec),
        "task_order": list(spec.task_ids), "solver_seconds": 900, "evaluation_seconds": EVALUATION_SECONDS,
        "capture_seconds_separate": 90, "formal_attempts": 1,
        "max_requests_per_phase": MAX_PROVIDER_REQUESTS, "max_concurrency": 4,
        "primary_metric": "verified_target_PASS_divided_by_all_planned_tasks; regression_independent",
        "secondary_metrics": ["target_PASS_divided_by_valid_formal_evaluations", "evaluation_coverage",
            "regression_PASS_FAIL_UNKNOWN", "joint_target_and_regression_PASS", "timeouts", "infrastructure"],
        "initial_bank": [], "memory_format": "transferable-lesson-v2", "retrieval_limit": 2,
        "memory_proxy_tokens_max": 2048, "writeback_rule": "dual_PASS_valid_readonly_capture_cleanup",
        "same_repo_earlier_memory_arm_only": True, "historical_cards_allowed": False,
        "capture_timeout_policy": "preserve_verified_formal_results_after_typed_90_second_stop_and_final_cleanup; no_card",
        "ordinary_failure_continues": True, "code_and_sessions_reset_each_task": True,
        "formal_feedback_repair": False, "heldout": False,
        "scope": "one complete initial sequence per arm; no stable rate or equal-total-cost claim"}
    if spec.task_environment_manifest_path is not None:
        config["task_environment"] = {"path": spec.task_environment_manifest_path,
                                      "sha256": spec.task_environment_manifest_sha256}
    from tools.rsi_memory_study.five_repo_inventory import configuration_extension
    config.update(configuration_extension())
    from tools.rsi_memory_study.codex_continuation import trial_configuration
    return trial_configuration(config, trial_identity)


def make_study(output, spec, config):
    from agent_memory_lab.experiment_orchestrator.memory_probe_study_run import Study
    from tools.rsi_memory_study.profiles import build_rsi_profile
    study = Study(output, source_seconds=900, reader_seconds=900, source_attempts=1,
        reader_effort="high", agent_id="claude-code", evaluation_seconds=EVALUATION_SECONDS,
        solver_lock=ROOT / spec.solver_lock_path,
        profile_transform=lambda p: build_rsi_profile(p, PROFILE, role="source", inline_capture=True).gateway_profile,
        success_capture=True, capture_format="transferable-lesson-v2")
    study.plan = replace(study.plan, source_effort="high", total_wall_seconds=86400)
    study.backend.plan = study.plan
    study.backend.diagnostic_idle_seconds = 800
    require_environment = lambda: None
    if spec.catalog_mode == "task-environment":
        from tools.rsi_memory_study.task_environment import verify_task_environment, bind_environment
        config["task_environment"] = {"path": spec.task_environment_manifest_path,
                                      "sha256": spec.task_environment_manifest_sha256}
        proof = verify_task_environment(ROOT, config["task_environment"], expected_scenario_id=spec.scenario_id)
        require_environment, _ = bind_environment(study, output, config, proof)
    return study, require_environment


def public_task_text(row):
    return (ROOT / SCENARIO_ROOT / row["scenario_id"] / "public/coding_tasks" / (row["task_id"] + ".md")).read_text()


def bank_record(card, row, result):
    return {"card": card, "memory_id": card.memory_id, "sha256": card.content_sha256,
        "source_scenario_id": row["scenario_id"], "source_task_id": row["task_id"],
        "source_position": row["position"], "source_cell_id": row["cell_id"],
        "source_run_id": result["run_id"], "memory_file": result["memory_file"]}


def check_bank(bank, row):
    if row["arm"] == "none" and bank:
        raise ValueError("NONE cannot read or build memory")
    for item in bank:
        if (item["source_scenario_id"] != row["scenario_id"] or item["source_position"] >= row["position"]
                or item["source_task_id"] != item["card"].source_task_id):
            raise ValueError("memory must be admitted from this repo/arm at an earlier position")


def _write_status(output, status, results, bank, row=None):
    _write_json(output / "live-status.json", {"status": status, "cell": row,
        "completed": len(results), "bank_size": len(bank), "pid": os.getpid(),
        "at_utc": datetime.now(timezone.utc).isoformat(), "monotonic": time.monotonic()})


def require_qualification(path, config, pins):
    from tools.rsi_memory_study.multirepo_audit import audit_sequence
    if path is None:
        raise ValueError("new MED native qualification is required")
    path = Path(path).resolve()
    if not path.is_relative_to(ROOT / "artifacts/rsi-memory-v1") or path.is_symlink():
        raise ValueError("qualification must be a run-owned ordinary study artifact")
    qspec = qualification_spec()
    proof = json.loads(path.read_text())
    prior = json.loads((path.parent / "sequence-seal.json").read_text())
    if (proof.get("proof_valid") is not True or prior["config"]["repo_spec"] != qspec.metadata()
            or prior["source_pins"] != pins
            or prior["config"].get("scope_extension") != config.get("scope_extension")
            or prior["config"]["agent_workflow"] != config["agent_workflow"]):
        raise ValueError("native qualification does not bind this frozen MED implementation")
    if config.get("trial_identity") is not None and prior["config"].get("trial_identity") != config["trial_identity"]:
        raise ValueError("fresh qualification trial identity differs")
    report = build_report(path.parent, qspec)
    replay = audit_sequence(path.parent, prior["config"]["assignments"], report["rows"], qspec)
    if replay.get("proof_valid") is not True:
        raise ValueError("native qualification replay is incomplete")
    return {"path": str(path.relative_to(ROOT)), "sha256": file_sha(path)}


def require_preflight(path, spec, inventory):
    if path is None:
        raise ValueError("a complete provider-free repository environment preflight is required")
    path = Path(path).resolve()
    if not path.is_relative_to(ROOT / "artifacts/rsi-memory-v1") or path.is_symlink():
        raise ValueError("preflight must be an ordinary owned study artifact")
    closed = json.loads(path.read_text())
    results_path, inventory_path = path.parent / "results.json", path.parent / "inventory.json"
    results = json.loads(results_path.read_text())
    if (closed.get("status") != "READY" or closed.get("repo") != spec.repo_id
            or closed.get("planned_tasks") != len(spec.task_ids) or closed.get("checked_tasks") != len(spec.task_ids)
            or closed.get("provider_called") is not False or closed.get("reference_loaded") is not False
            or closed.get("results_sha256") != file_sha(results_path)
            or closed.get("inventory_sha256") != file_sha(inventory_path)
            or json.loads(inventory_path.read_text()) != inventory
            or results.get("repo_spec") != spec.metadata()
            or tuple(x.get("task_id") for x in results.get("tasks", [])) != spec.task_ids
            or any(x.get("ready") is not True for x in results["tasks"])):
        raise ValueError("preflight did not admit this entire task/environment inventory")
    for row in results["tasks"]:
        for key in ("baseline_result", "solver_smoke"):
            ref = row[key]
            target = ROOT / ref["path"]
            if (not target.resolve().is_relative_to(path.parent) or target.is_symlink()
                    or file_sha(target) != ref["sha256"]):
                raise ValueError("environment preflight evidence changed")
    return {"path": str(path.relative_to(ROOT)), "sha256": file_sha(path)}, results["tasks"]


def run(output, spec, *, qualification_proof=None, environment_preflight=None, trial_identity=None):
    from agent_memory_lab.experiment_orchestrator import memory_probe_claude_medium_sequence_workflow as workflow
    from agent_memory_lab.experiment_orchestrator.memory_probe_study_run import _read_study_card
    from tools.rsi_memory_study.diagnostics import DiagnosticAgent
    from tools.rsi_memory_study.multirepo_audit import audit_cell, audit_sequence

    validate_repo_spec(spec)
    config = configuration(spec, trial_identity=trial_identity)
    pins, inventory = source_pins(), verify_repo_files(spec)
    qualification_ref = None if spec.qualification else require_qualification(qualification_proof, config, pins)
    preflight_ref, initial_tasks = (None, []) if spec.qualification else require_preflight(
        environment_preflight, spec, inventory)
    output.mkdir(parents=True, exist_ok=False)
    seal = {"schema": SCHEMA, "config": config, "config_sha256": canonical(config),
        "inventory": inventory, "source_pins": pins, "source_pins_sha256": canonical(pins),
        "native_qualification": qualification_ref, "pid": os.getpid(),
        "environment_preflight": preflight_ref, "initial_task_observations": initial_tasks,
        "created_at_utc": datetime.now(timezone.utc).isoformat(), "started_monotonic": time.monotonic()}
    _write_json(output / "sequence-seal.json", seal)
    from tools.rsi_memory_study.five_repo_inventory import archive_extension
    archive_extension(output, config)
    for relative, digest in pins.items():
        destination = output / "source-archive" / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        raw = (ROOT / relative).read_bytes()
        if hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError("execution source changed while archiving")
        destination.write_bytes(raw)
    study, require_environment = make_study(output, spec, config)
    if canonical(config) != seal["config_sha256"]:
        raise ValueError("environment binder changed sealed configuration")
    stage = "stage5-med-qualification" if spec.qualification else "stage5-medium-" + spec.repo_id
    rows = config["assignments"]
    _write_json(output / "expected-task-semantics.json", expected_task_semantics(study, rows))
    # Finalize this pre-provider seal only after the environment route has
    # compiled every fixed evaluator commitment. No model call has started.
    seal["expected_task_semantics_sha256"] = file_sha(output / "expected-task-semantics.json")
    _write_json(output / "sequence-seal.json", seal)
    study.freeze_stage(stage, rows, notes={"sequence_config_sha256": seal["config_sha256"],
        "repo_spec": spec.metadata(), "inventory": inventory, "capture_availability": "source MEMORY only",
        "expected_task_semantics_sha256": file_sha(output / "expected-task-semantics.json")})
    (output / stage / "selections").mkdir()
    bank, results = [], []
    for row in rows:
        if source_pins() != pins or verify_repo_files(spec) != inventory:
            raise ValueError("frozen execution source or public environment inventory changed")
        require_environment()
        active_bank = bank if row["arm"] == "memory" else []
        check_bank(active_bank, row)
        selected, body, facts = choose_memory(active_bank, public_task_text(row), study.encode)
        facts["repo_spec_sha256"] = canonical(spec.metadata())
        if spec.qualification and row["cell_id"] == "qualification-read" and not selected:
            raise ValueError("qualification needs actual earlier-card delivery")
        directory = output / stage
        _write_json(directory / "selections" / (row["cell_id"] + ".json"), facts)
        if body:
            exposure = directory / "exposures" / (row["cell_id"] + ".txt")
            exposure.parent.mkdir(exist_ok=True)
            exposure.write_text(body)
        capture = row["role"] == "source"
        study.backend.success_capture = capture
        diagnostic = lambda agent, cid=row["cell_id"]: DiagnosticAgent(
            agent, directory / "diagnostics" / (cid + ".json"))
        study.backend.agent_wrapper = workflow.ClaudeMediumSequenceWorkflowWrapper(
            workflow.workflow_selection(), diagnostic, repo_spec=spec,
            receipt_path=(directory / "workflow-receipts" / (row["cell_id"] + ".json")).resolve(),
            memory_text=body or None, selected_memory_ids=tuple(c.memory_id for c in selected),
            memory_manifest_sha256=canonical(facts), capture_enabled=capture)
        before = [{k: v for k, v in item.items() if k != "card"} for item in bank]
        _write_status(output, "RUNNING", results, bank, row)
        try:
            result, card = study.execute(stage, row, card=selected[0] if selected else None,
                body=body or None, source=capture, allow_source_memory=capture, bank_facts=facts)
        except Exception:
            failed = next((c for c in study.cells if c["cell_id"] == row["cell_id"]), {})
            tpath = directory / "work" / row["cell_id"] / "telemetry.json"
            t = json.loads(tpath.read_text()) if tpath.is_file() else {}
            attempts = t.get("attempts", [])
            capture_only = (failed.get("cleanup_proven") is True
                and failed.get("failure_reason") == "capture_validation_failed"
                and t.get("capture_candidate_unchanged") is True and len(attempts) == 1
                and attempts[0].get("target_passed") is True and attempts[0].get("regression_passed") is True
                and attempts[0].get("infrastructure_failure") is False)
            budget_proof = audit_cell(output, row, failed, t, facts, spec)
            declared_only = (budget_proof.get("proof_valid") is True
                and budget_proof.get("gateway_budget_stop_proven") is True
                and budget_proof.get("formal_evidence_valid") is False)
            if not capture_only and not declared_only:
                _write_status(output, "STOPPED_INFRASTRUCTURE_REQUIRES_AUDIT", results, bank, row)
                build_report(output, spec)
                raise
            result, card = failed, None
            if declared_only:
                result["declared_budget_stop_continued"] = True
                result["declared_budget_stop_kind"] = budget_proof["budget_stop_kind"]
                result["declared_budget_stop_trigger"] = budget_proof.get("budget_stop_trigger")
            else:
                result["capture_only_failure_continued"] = True
        result["memory_written"] = card is not None
        telemetry = json.loads((directory / "work" / row["cell_id"] / "telemetry.json").read_text())
        result["sequence_audit"] = audit_cell(output, row, result, telemetry, facts, spec)
        study.persist()
        proof = result["sequence_audit"]
        if card is not None and proof["capture_admitted"] is True:
            if not (capture and result.get("target_pass") is result.get("regression_pass") is True
                    and result.get("cleanup_proven") is True):
                raise ValueError("v2 bank requires dual-PASS, readonly capture and cleanup")
            if _read_study_card(output, result["memory_file"]) != card:
                raise ValueError("persisted card differs from captured source")
            bank.append(bank_record(card, row, result))
            result["memory_admitted"] = True
        else:
            result["memory_admitted"] = False
        after = [{k: v for k, v in item.items() if k != "card"} for item in bank]
        has_bank = row["arm"] == "memory"
        result.update(bank_before_sha256=canonical(before) if has_bank else canonical([]),
            bank_after_sha256=canonical(after) if has_bank else canonical([]),
            bank_size_before=len(before) if has_bank else 0, bank_size_after=len(after) if has_bank else 0)
        study.persist()
        _write_json(output / "bank.json", {"schema": SCHEMA, "repo_spec": spec.metadata(),
            "arm": "memory", "entries": after})
        results.append(result)
        build_report(output, spec)
        if (proof["proof_valid"] is not True
                or spec.qualification and capture and proof["capture_admitted"] is not True):
            _write_status(output, "STOPPED_EVIDENCE_REQUIRES_AUDIT", results, bank, row)
            raise ValueError("execution/capture qualification evidence is incomplete; no expansion")
    require_environment()
    if source_pins() != pins or verify_repo_files(spec) != inventory:
        raise ValueError("source/environment changed before close")
    _write_json(output / "sequence-closed.json", {"schema": SCHEMA, "status": "COMPLETED",
        "expected_cells": len(rows), "completed_cells": len(results), "source_pins_unchanged": True,
        "bank_size": len(bank), "ended_at_utc": datetime.now(timezone.utc).isoformat(),
        "ended_monotonic": time.monotonic(), "elapsed_seconds": time.monotonic() - seal["started_monotonic"],
        "cells_sha256": file_sha(output / "cells.json"), "bank_sha256": file_sha(output / "bank.json")})
    _write_status(output, "AUDITING_CLOSED_SEQUENCE", results, bank)
    report = build_report(output, spec)
    audit = audit_sequence(output, rows, report["rows"], spec)
    _write_json(output / "sequence-independent-audit.json", audit)
    if audit.get("proof_valid") is not True:
        closed = json.loads((output / "sequence-closed.json").read_text())
        closed.update(status="AUDIT_FAILED", independent_audit_valid=False)
        _write_json(output / "sequence-closed.json", closed)
        _write_status(output, "STOPPED_EVIDENCE_REQUIRES_AUDIT", results, bank)
        build_report(output, spec)
        raise ValueError("whole-sequence metadata audit did not pass")
    _write_status(output, "COMPLETED", results, bank)
    return build_report(output, spec)


def rate(numerator, denominator):
    return numerator / denominator if denominator else None


def summarize(rows):
    """Regression has no influence on target success or either T denominator."""
    from tools.rsi_memory_study.sequence_declared_budget_stop import budget_metrics
    target_pass = sum(x.get("target_success") is True for x in rows)
    evaluated = sum(x.get("formal_evidence_valid") is True for x in rows)
    return {"planned": len(rows), "closed": sum(x.get("status") not in ("not_started", "running") for x in rows),
        "formal_evaluations": evaluated, "target_pass": target_pass,
        "target_fail": sum(x.get("formal_evidence_valid") is True and x.get("target_pass") is False for x in rows),
        "target_unknown": sum(x.get("formal_evidence_valid") is not True or x.get("target_pass") is None for x in rows),
        "target_completion_rate_assigned": rate(target_pass, len(rows)),
        "target_pass_rate_evaluated": rate(target_pass, evaluated),
        "evaluation_coverage": rate(evaluated, len(rows)),
        "regression_pass": sum(x.get("formal_evidence_valid") is True and x.get("regression_pass") is True for x in rows),
        "regression_fail": sum(x.get("formal_evidence_valid") is True and x.get("regression_pass") is False for x in rows),
        "regression_unknown": sum(x.get("formal_evidence_valid") is not True or x.get("regression_pass") is None for x in rows),
        "joint_pass": sum(x.get("joint_success") is True for x in rows),
        "target_pass_regression_fail": sum(x.get("target_success") is True and x.get("regression_pass") is False for x in rows),
        "timeouts": sum(x.get("status") == "timeout" for x in rows),
        "capture_timeouts": sum(x.get("sequence_audit", {}).get("capture_budget_stop_proven") is True for x in rows),
        "not_started": sum(x.get("status") == "not_started" for x in rows),
        "memory_admitted": sum(x.get("memory_admitted") is True for x in rows),
        "memory_selected_tasks": sum(bool(x.get("selected")) for x in rows), **budget_metrics(rows)}


def build_report(output, spec):
    from tools.rsi_memory_study.multirepo_audit import audit_cell
    output = Path(output)
    seal = json.loads((output / "sequence-seal.json").read_text())
    initial = {x["task_id"]: x for x in seal.get("initial_task_observations", [])}
    cells = json.loads((output / "cells.json").read_text()) if (output / "cells.json").exists() else []
    indexed = {x["cell_id"]: x for x in cells}
    rows = []
    for row in seal["config"]["assignments"]:
        cell = indexed.get(row["cell_id"], {})
        stage = output / cell.get("stage", "")
        tpath, spath = stage / "work" / row["cell_id"] / "telemetry.json", stage / "selections" / (row["cell_id"] + ".json")
        t = json.loads(tpath.read_text()) if tpath.is_file() else {}
        proof = cell.get("sequence_audit", {})
        if t and spath.is_file():
            proof = audit_cell(output, row, cell, t, json.loads(spath.read_text()), spec)
        attempts = t.get("attempts", [])
        target, regression = cell.get("target_pass"), cell.get("regression_pass")
        if len(attempts) == 1:
            target = attempts[0].get("target_passed", target)
            regression = attempts[0].get("regression_passed", regression)
        formal_valid = proof.get("formal_evidence_valid") is True and proof.get("proof_valid") is True
        target_success = formal_valid and target is True
        rows.append({**row, "status": cell.get("status", "not_started"),
            "target_pass": target, "regression_pass": regression,
            "initial_target": initial.get(row["task_id"], {}).get("initial_target"),
            "initial_regression": initial.get(row["task_id"], {}).get("initial_regression"),
            "regression_worsened_from_entry": (formal_valid and regression is False
                and initial.get(row["task_id"], {}).get("initial_regression") == "pass"),
            "target_success": target_success, "joint_success": target_success and regression is True,
            "formal_evidence_valid": formal_valid, "sequence_audit": proof,
            "budget_stop_kind": proof.get("budget_stop_kind"), "budget_stop_trigger": proof.get("budget_stop_trigger"),
            "cleanup_proven": cell.get("cleanup_proven"), "run_id": cell.get("run_id"),
            "failure_reason": cell.get("failure_reason"), "elapsed_seconds": cell.get("elapsed_seconds"),
            "bank_size_before": cell.get("bank_size_before"), "bank_size_after": cell.get("bank_size_after"),
            "selected": (cell.get("bank") or {}).get("selected", []), "memory_exposed": cell.get("exposed"),
            "memory_written": cell.get("memory_written", False), "memory_admitted": cell.get("memory_admitted", False),
            "memory_file": cell.get("memory_file"), "formal_attempts_observed": len(attempts),
            "capture_candidate_unchanged": t.get("capture_candidate_unchanged"), "phases": phase_evidence(t)})
    summaries = {arm: summarize([x for x in rows if x["arm"] == arm]) for arm in ("none", "memory")}
    pairs = []
    for task in spec.task_ids:
        pair = {x["arm"]: x for x in rows if x["task_id"] == task}
        if set(pair) == {"none", "memory"}:
            both = all(x["formal_evidence_valid"] for x in pair.values())
            pairs.append({"task_id": task, "both_formally_evaluated": both,
                "none_target_success": pair["none"]["target_success"],
                "memory_target_success": pair["memory"]["target_success"],
                "memory_only_target_pass": both and pair["memory"]["target_success"] and not pair["none"]["target_success"],
                "none_only_target_pass": both and pair["none"]["target_success"] and not pair["memory"]["target_success"]})
    close_path, audit_path = output / "sequence-closed.json", output / "sequence-independent-audit.json"
    closed = (close_path.is_file() and audit_path.is_file()
        and json.loads(close_path.read_text()).get("status") == "COMPLETED"
        and json.loads(audit_path.read_text()).get("proof_valid") is True)
    report = {"schema": SCHEMA, "repo_spec": spec.metadata(), "summaries": summaries, "rows": rows,
        "paired": pairs, "closed": closed,
        "primary_metric": seal["config"]["primary_metric"],
        "limitations": ["One initial sequence per arm, not stable rates or proof of causal gain.",
            "Task IDs need not be independent evaluation contracts; scores retain every original position.",
            "Original fixed regressions only, independently reported; no full upstream suite claim.",
            "Final formal feedback is not followed by an automatic repair attempt.",
            "Strict dual-PASS memory admission is independent of target scoring.",
            "Capture costs extra; cached billing totals are not inferred from base input-token fields."]}
    _write_json(output / "sequence-report.json", report)
    text = [f"# {spec.repo_id} MEDIUM 顺序对照", "", "主指标：目标PASS/计划题数，回归不参与目标分子。", "",
        "| 条件 | 目标PASS/计划 | 正式评测/计划 | 回归PASS/FAIL/未知 | 双PASS | 超时 |",
        "|---|---|---|---|---|---|"]
    for arm, s in summaries.items():
        text.append(f"| {arm} | {s['target_pass']}/{s['planned']} | {s['formal_evaluations']}/{s['planned']} | "
            f"{s['regression_pass']}/{s['regression_fail']}/{s['regression_unknown']} | {s['joint_pass']} | {s['timeouts']} |")
    text += ["", "| 位置 | 任务 | 条件 | 目标 | 回归 | 经验来源 | 库前→后 |", "|---|---|---|---|---|---|---|"]
    label = lambda v: "通过" if v is True else "失败" if v is False else "未知"
    for x in rows:
        text.append(f"| {x['position']} | {x['task_id']} | {x['arm']} | {label(x['target_pass'])} | "
            f"{label(x['regression_pass'])} | {', '.join(s['source_task_id'] for s in x['selected']) or '无'} | "
            f"{x['bank_size_before']}→{x['bank_size_after']} |")
    text += ["", "目标通过但回归失败仍算目标通过。未知不是实际测试失败；请同时阅读评测覆盖、超时和基础设施状态。",
        "v2只将双PASS经验加入可信库；这是写回规则，不是目标评分门槛。"]
    (output / "sequence-report.zh.md").write_text("\n".join(text) + "\n")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repo", choices=(*REPO_IDS, "qualification"))
    parser.add_argument("output", type=Path)
    parser.add_argument("--qualification-proof", type=Path)
    parser.add_argument("--environment-preflight", type=Path)
    parser.add_argument("--plan-only", action="store_true")
    parser.add_argument("--report-only", action="store_true")
    args = parser.parse_args()
    spec = qualification_spec() if args.repo == "qualification" else repo_spec(args.repo)
    output = args.output.resolve()
    if not output.is_relative_to(ROOT / "artifacts/rsi-memory-v1"):
        raise ValueError("output must be in the run-owned study artifact tree")
    if args.plan_only:
        print(json.dumps({"config": configuration(spec), "inventory": verify_repo_files(spec)}, indent=2))
    else:
        report = build_report(output, spec) if args.report_only else run(output, spec,
            qualification_proof=args.qualification_proof, environment_preflight=args.environment_preflight)
        print(json.dumps({"repo": spec.repo_id, "closed": report["closed"], "summaries": report["summaries"]}, sort_keys=True))


if __name__ == "__main__":
    main()
