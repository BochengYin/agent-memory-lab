"""Finite serial four-repository Codex MEDIUM campaign; read-only preview.

Qualified image bindings, new environment preflights and a fresh native
three-cell proof are mandatory before reserving any parent or child output.
Pending overlays never acquire an image identity or inherit Claude evidence.
"""
from __future__ import annotations
import argparse
import os
from pathlib import Path
import re
import subprocess
import time
from tools.rsi_memory_study.multirepo_inventory import ROOT, REPO_IDS, repo_spec, qualification_spec, verify_repo_files
from tools.rsi_memory_study.run_multirepo_suite import (
    _require, _canonical, _inside, _sha, _read, _ref, _read_ref, _utc, _exclusive,
)

CAMPAIGN_PATH = "artifacts/rsi-memory-v1/multirepo-codex-medium-target-primary-20261115-001"
QUEUE = ("xarray", "pandas", "sympy", "sphinx")
MAX_ACTIVE = 1
SCHEMA = "rsi-memory-v1.codex-multirepo-parent-campaign/v1"


def _current_pins():
    from tools.rsi_memory_study.run_multirepo_codex import source_pins
    return source_pins()


def _configuration(spec, binding):
    from tools.rsi_memory_study.run_multirepo_codex import configuration
    return configuration(spec, binding)


def _replay(output, spec):
    from tools.rsi_memory_study.multirepo_codex_audit import audit_sequence
    seal = _read(output / "sequence-seal.json"); report = _read(output / "sequence-report.json")
    return audit_sequence(output, seal["config"]["assignments"], report["rows"], spec)


def _bindings(paths):
    from tools.rsi_memory_study.codex_multirepo_images import read_image_binding, validate_image_binding
    _require(type(paths) is dict and set(paths) == set(REPO_IDS), "all four explicit qualified Codex image binding locks required")
    result = {}
    for repo in QUEUE:
        path = _inside(paths[repo], file=True)
        binding = read_image_binding(path, data_root=ROOT)
        validate_image_binding(binding, repo_spec=repo_spec(repo), require_qualified=True)
        result[repo] = binding
    return result


def _environment(campaign, spec, binding, closure_path):
    from tools.rsi_memory_study.run_multirepo_codex import require_preflight
    closure_path = _inside(closure_path)
    folder = closure_path.parent
    _require(closure_path.name == "closure.json" and folder.name == spec.repo_id and folder.parent.parent == campaign
        and re.fullmatch("environment-preflight-[0-9]{3}", folder.parent.name), "explicit own-cohort Codex environment closure required")
    require_preflight(closure_path, spec, verify_repo_files(spec), binding)
    results = _read(folder / "results.json")
    refs = {"closure": _ref(closure_path), "results": _ref(folder / "results.json"), "inventory": _ref(folder / "inventory.json")}
    for task in results["tasks"]:
        refs[task["task_id"] + ":baseline"] = task["baseline_result"]
        refs[task["task_id"] + ":smoke"] = task["solver_smoke"]
    return refs


def _qualification(campaign, path, pins, binding):
    from tools.rsi_memory_study.run_multirepo_codex import require_qualification
    expected = _inside(path)
    _require(expected.name == "sequence-independent-audit.json" and expected.parent.parent == campaign
        and re.fullmatch("qualification-[0-9]{3}", expected.parent.name), "exact own-cohort Codex qualification required")
    spec = qualification_spec(); config = _configuration(spec, binding)
    require_qualification(expected, config, pins)
    proof = _read(expected); seal = _read(expected.parent / "sequence-seal.json")
    report = _read(expected.parent / "sequence-report.json"); closed = _read(expected.parent / "sequence-closed.json")
    _require(proof.get("proof_valid") is True and proof.get("issues") == [] and proof.get("repo_spec") == spec.metadata()
        and type(proof.get("registered_cells")) is int and proof["registered_cells"] == 3
        and type(proof.get("recorded_cells")) is int and proof["recorded_cells"] == 3
        and seal.get("config") == config and seal.get("config_sha256") == _canonical(config)
        and seal.get("source_pins") == pins and seal.get("source_pins_sha256") == _canonical(pins)
        and closed.get("status") == "COMPLETED" and closed.get("source_pins_unchanged") is True
        and report.get("closed") is True and len(report.get("rows", [])) == 3 and _replay(expected.parent, spec).get("proof_valid") is True,
        "fresh native Codex qualification does not prove exact images/sources/capture/later exposure")
    return {name: _ref(expected.parent / filename) for name, filename in {
        "audit": "sequence-independent-audit.json", "seal": "sequence-seal.json", "report": "sequence-report.json", "closed": "sequence-closed.json"}.items()}


def build_plan(campaign, qualification_proof, *, image_bindings, environment_preflights):
    campaign = _inside(campaign)
    _require(campaign == ROOT / CAMPAIGN_PATH and campaign.is_dir(), "finite new Codex campaign root required")
    _require(not any((campaign / name).exists() for name in ("campaign-plan.json", "campaign-events", "campaign-closed.json", "runs", "owned-logs")), "campaign was already reserved; no retries/output reuse")
    bindings = _bindings(image_bindings)  # Resolve ALL four before qualification/any reservation.
    _require(type(environment_preflights) is dict and set(environment_preflights) == set(REPO_IDS), "all four fresh Codex preflights required")
    pins = _current_pins(); qualification = _qualification(campaign, qualification_proof, pins, bindings["sympy"])
    repositories = []
    for repo in QUEUE:
        spec, binding = repo_spec(repo), bindings[repo]
        repositories.append({"repo_id": repo, "repo_spec": spec.metadata(), "codex_image_binding": binding.metadata(),
            "configuration": _configuration(spec, binding), "environment": _environment(campaign, spec, binding, environment_preflights[repo]),
            "output": (campaign / "runs" / (repo + "-001")).relative_to(ROOT).as_posix()})
    _require(sum(len(item["configuration"]["assignments"]) for item in repositories) == 62, "finite 62 assignment cover changed")
    return {"schema": SCHEMA, "status": "SEALED_PARENT_PLAN", "queue": list(QUEUE), "max_active": MAX_ACTIVE,
        "campaign": campaign.relative_to(ROOT).as_posix(), "qualification": qualification, "repositories": repositories,
        "source_pins": pins, "source_pins_sha256": _canonical(pins), "registered_cells": 62, "planned_tasks_per_arm": 31,
        "historical_samples_pooled": False, "restart_or_retry_allowed": False, "initial_bank_per_child": [],
        "primary_metric": "verified_target_PASS/all_planned; regression_reported_independently",
        "created_at_utc": _utc(), "created_at_monotonic_seconds": time.monotonic()}


def _command(item, qualification):
    return [str(ROOT / ".venv/bin/python"), "-B", "-m", "tools.rsi_memory_study.run_multirepo_codex", item["repo_id"],
        str(ROOT / item["output"]), "--image-binding-lock", str(ROOT / item["codex_image_binding"]["solver_lock_path"]),
        "--qualification-proof", str(ROOT / qualification["audit"]["path"]),
        "--environment-preflight", str(ROOT / item["environment"]["closure"]["path"]), "--run"]


def _closed_child(campaign, item, plan):
    output = _inside(item["output"]); spec = repo_spec(item["repo_id"])
    from tools.rsi_memory_study.codex_multirepo_images import read_image_binding
    binding = read_image_binding(ROOT / item["codex_image_binding"]["solver_lock_path"], data_root=ROOT)
    _require(binding.metadata() == item["codex_image_binding"], "child overlay binding changed")
    proof = _read(output / "sequence-independent-audit.json"); seal = _read(output / "sequence-seal.json")
    report = _read(output / "sequence-report.json"); closed = _read(output / "sequence-closed.json")
    _require(proof.get("schema") == "rsi-memory-v1.codex-multirepo-sequence-close-proof/v1"
        and proof.get("proof_valid") is True and proof.get("issues") == [] and proof.get("repo_spec") == spec.metadata()
        and proof.get("registered_cells") == proof.get("recorded_cells") == 2 * len(spec.task_ids)
        and seal.get("source_pins") == plan["source_pins"] and seal.get("config") == item["configuration"]
        and seal.get("native_qualification") == plan["qualification"]["audit"]
        and seal.get("environment_preflight") == item["environment"]["closure"]
        and closed.get("status") == "COMPLETED" and closed.get("source_pins_unchanged") is True
        and report.get("closed") is True and report.get("repo_spec") == spec.metadata()
        and len(report.get("rows", [])) == 2 * len(spec.task_ids) and _replay(output, spec).get("proof_valid") is True,
        "complete independently replayed Codex child is unproven")
    return report, {key: _ref(output / filename) for key, filename in {
        "audit": "sequence-independent-audit.json", "report": "sequence-report.json", "closed": "sequence-closed.json", "seal": "sequence-seal.json"}.items()}


def _metrics(rows, planned):
    from tools.rsi_memory_study.sequence_declared_budget_stop import budget_metrics
    # Only independently closed rows are passed here. Missing rows stay unknown.
    valid = [r for r in rows if r.get("formal_evidence_valid") is True and r.get("sequence_audit", {}).get("proof_valid") is True]
    target = sum(r.get("target_pass") is True for r in valid)
    return {"planned": planned, "formal_evaluations": len(valid), "target_pass": target,
        "target_fail": sum(r.get("target_pass") is False for r in valid), "target_unknown": planned - len(valid)
            + sum(r.get("target_pass") is None for r in valid),
        "target_completion_rate_assigned": target / planned if planned else None,
        "capture_timeouts": sum(r.get("sequence_audit", {}).get("capture_budget_stop_proven") is True for r in rows),
        "evaluation_coverage": len(valid) / planned if planned else None,
        "regression_pass": sum(r.get("regression_pass") is True for r in valid),
        "regression_fail": sum(r.get("regression_pass") is False for r in valid),
        "regression_unknown": planned - len(valid) + sum(r.get("regression_pass") is None for r in valid),
        "joint_pass": sum(r.get("target_pass") is True and r.get("regression_pass") is True for r in valid),
        "timeouts": sum(r.get("status") == "timeout" for r in rows), **budget_metrics(rows)}

def aggregate(plan, states):
    per_repo, combined = {}, {arm: [] for arm in ("none", "memory")}
    for item in plan["repositories"]:
        repo_id = item["repo_id"]; state = states.get(repo_id, {})
        rows = state.get("accepted_report", {}).get("rows", [])
        count = len(item["repo_spec"]["task_ids"])
        summaries = {arm: _metrics([r for r in rows if r.get("arm") == arm], count) for arm in combined}
        for arm in combined:
            combined[arm].extend(r for r in rows if r.get("arm") == arm)
        per_repo[repo_id] = {"process_status": state.get("status", "not_started"), "returncode": state.get("returncode"),
            "closed_evidence_valid": state.get("closed_evidence_valid", False), "summaries": summaries}
    return {"per_repo": per_repo, "micro31_per_arm": {arm: _metrics(rows, 31) for arm, rows in combined.items()},
        "macro4_per_arm": {arm: sum(per_repo[repo]["summaries"][arm]["target_completion_rate_assigned"] for repo in QUEUE) / 4
            for arm in combined}, "limitations": ["One sequence per arm and repository; task positions are not independent samples.",
            "Unknown and unstarted outcomes are not test failures. Primary target score does not require regression PASS.",
            "Only independently closed child reports contribute verified formal outcomes; incomplete raw child files are retained."]}

def run_campaign(campaign, qualification_proof, *, image_bindings, environment_preflights, popen=None, sleep=None, poll_seconds=5):
    popen = subprocess.Popen if popen is None else popen
    sleep = time.sleep if sleep is None else sleep
    _require(type(poll_seconds) in (int, float) and 0 < poll_seconds <= 60, "bounded positive poll interval required")
    plan = build_plan(campaign, qualification_proof, image_bindings=image_bindings, environment_preflights=environment_preflights); campaign = _inside(campaign)
    _require(_current_pins() == plan["source_pins"], "sources changed before campaign reservation")
    plan_ref = _exclusive(campaign / "campaign-plan.json", plan)
    logs, events, runs = (campaign / name for name in ("owned-logs", "campaign-events", "runs"))
    for folder in (logs, events, runs): folder.mkdir(exist_ok=False)
    pending = list(plan["repositories"]); active = {}; states = {}; stop_reason = None; sequence = 0
    def event(kind, value):
        nonlocal sequence
        sequence += 1
        _exclusive(events / (str(sequence).zfill(3) + "-" + kind + ".json"), {"schema": SCHEMA,
            "event": kind, "recorded_at_utc": _utc(), "recorded_at_monotonic_seconds": time.monotonic(), **value})
    def reap():
        nonlocal stop_reason
        for repo_id, (process, handles, item) in list(active.items()):
            code = process.poll()
            if code is None: continue
            _require(type(code) is int, "Popen.poll must provide an authoritative integer return code")
            for handle in handles: handle.close()
            state = states[repo_id]; state.update(status="exited", returncode=code)
            try:
                report, refs = _closed_child(campaign, item, plan)
                state.update(closed_evidence_valid=True, accepted_report=report, closed_refs=refs)
            except Exception as error:
                state.update(closed_evidence_valid=False, closure_error_type=type(error).__name__, closure_error=str(error))
            if code != 0 or state["closed_evidence_valid"] is not True:
                stop_reason = stop_reason or ("child_nonzero:" if code != 0 else "child_closed_evidence_unproven:") + repo_id
            event("exited", {"repo_id": repo_id, "pid": process.pid, "returncode": code,
                "closed_evidence_valid": state["closed_evidence_valid"], "closed_refs": state.get("closed_refs")})
            del active[repo_id]
    while pending or active:
        reap()
        while pending and len(active) < MAX_ACTIVE and stop_reason is None:
            # Check all already-owned children immediately before another launch.
            reap()
            if stop_reason is not None: break
            item = pending[0]; repo_id = item["repo_id"]
            handles = []; popen_attempted = False
            try:
                _require(_current_pins() == plan["source_pins"], "sources changed before child launch")
                for ref in plan["qualification"].values(): _read_ref(ref)
                _require(_environment(campaign, repo_spec(repo_id), _bindings({entry["repo_id"]: entry["codex_image_binding"]["solver_lock_path"] for entry in plan["repositories"]})[repo_id], item["environment"]["closure"]["path"]) == item["environment"],
                    "environment changed before child launch")
                _require(not _inside(item["output"]).exists(), "child output already exists; never retry")
                command = _command(item, plan["qualification"])
                stdout_path, stderr_path = logs / (repo_id + ".stdout.log"), logs / (repo_id + ".stderr.log")
                handles = [stdout_path.open("xb"), stderr_path.open("xb")]
                event("launch-reserved", {"repo_id": repo_id, "argv": command, "output": item["output"],
                    "stdout": str(stdout_path.relative_to(ROOT)), "stderr": str(stderr_path.relative_to(ROOT)), "retry": False})
                env = dict(os.environ); env.pop("PYTHONOPTIMIZE", None)
                env.update(PYTHONPATH="src:.", PYTHONDONTWRITEBYTECODE="1")
                env.setdefault("TIKTOKEN_CACHE_DIR", str(ROOT / "artifacts/memory-probe-v2/tokenizer/encoding-cache"))
                popen_attempted = True
                process = popen(command, cwd=ROOT, env=env, stdin=subprocess.DEVNULL,
                    stdout=handles[0], stderr=handles[1], start_new_session=True)
                states[repo_id] = {"status": "running", "pid": process.pid, "argv": command,
                    "stdout": str(stdout_path.relative_to(ROOT)), "stderr": str(stderr_path.relative_to(ROOT))}
                active[repo_id] = (process, handles, item); pending.pop(0)
                event("started", {"repo_id": repo_id, "pid": process.pid, "active_count": len(active)})
            except Exception as error:
                for handle in handles: handle.close()
                states.setdefault(repo_id, {}).update(status="launch_failed", returncode=None, error_type=type(error).__name__, error=str(error))
                states[repo_id]["popen_attempted"] = popen_attempted
                stop_reason = "launch_unproven:" + repo_id
                event("launch-failed", {"repo_id": repo_id, "error_type": type(error).__name__, "error": str(error)})
        if not active and (not pending or stop_reason is not None): break
        if active: sleep(poll_seconds)
    source_unchanged = _current_pins() == plan["source_pins"]
    complete = stop_reason is None and source_unchanged and len(states) == 4 and all(
        state.get("returncode") == 0 and state.get("closed_evidence_valid") is True for state in states.values())
    if not source_unchanged: stop_reason = stop_reason or "source_changed_before_close"
    result = {"schema": SCHEMA, "status": "COMPLETED" if complete else "INCOMPLETE", "plan": plan_ref,
        "source_pins_unchanged": source_unchanged, "stop_reason": stop_reason, "created_at_utc": _utc(),
        "states": {repo: {k:v for k,v in state.items() if k != "accepted_report"} for repo,state in states.items()},
        "unstarted_repositories": [item["repo_id"] for item in plan["repositories"] if item["repo_id"] not in states],
        "all_owned_children_exited": not active and not any(s.get("popen_attempted") is True and s.get("returncode") is None for s in states.values()),
        "all_returned_owned_children_exited": not active, "model_processes_restarted": 0, **aggregate(plan, states)}
    _exclusive(campaign / "campaign-closed.json", result)
    return result

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("campaign", nargs="?", type=Path, default=Path(CAMPAIGN_PATH))
    parser.add_argument("--qualification-proof", type=Path, required=True)
    parser.add_argument("--image-binding", action="append", required=True, metavar="REPO=LOCK")
    parser.add_argument("--environment-preflight", action="append", required=True, metavar="REPO=PATH")
    parser.add_argument("--run", action="store_true"); parser.add_argument("--poll-seconds", type=float, default=5)
    args = parser.parse_args()
    def mapping(items):
        result = {}
        for value in items:
            repo, sep, path = value.partition("=")
            _require(sep and repo in REPO_IDS and repo not in result and path, "unique finite REPO=PATH required")
            result[repo] = Path(path)
        _require(set(result) == set(REPO_IDS), "complete four-repo inputs required")
        return result
    kwargs = dict(image_bindings=mapping(args.image_binding), environment_preflights=mapping(args.environment_preflight))
    if args.run:
        result = run_campaign(args.campaign, args.qualification_proof, **kwargs, poll_seconds=args.poll_seconds)
        print({"status": result["status"], "stop_reason": result["stop_reason"]})
        raise SystemExit(0 if result["status"] == "COMPLETED" else 1)
    plan = build_plan(args.campaign, args.qualification_proof, **kwargs)
    print({"status": "PREVIEW_ZERO_WRITES_ZERO_PROCESSES", "registered_cells": plan["registered_cells"], "queue": plan["queue"]})


if __name__ == "__main__": main()
