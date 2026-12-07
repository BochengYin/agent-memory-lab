"""Bounded four-repository parent scheduler; preview is read-only by default.

Each child owns a fresh run directory and a separate initially empty bank.
Same-provider project OAuth leases are exclusive for the whole CodingTask, so
only one repository child may run. Internal provider concurrency remains four.
An unsuccessful child stops all future launches. No process identity is retried
or resumed by this module.
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import time

from tools.rsi_memory_study.multirepo_inventory import ROOT, REPO_IDS, repo_spec, qualification_spec, verify_repo_files


CAMPAIGN_PATH = "artifacts/rsi-memory-v1/multirepo-medium-target-primary-20261115-003"
QUEUE = ("xarray", "pandas", "sympy", "sphinx")
MAX_ACTIVE = 1
SCHEMA = "rsi-memory-v1.multirepo-parent-campaign/v1"


def _require(value, message):
    if not value:
        raise ValueError(message)


def _canonical(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def _encoded(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n").encode()


def _inside(value, *, file=False):
    p = Path(value)
    p = p if p.is_absolute() else ROOT / p
    _require(".." not in p.parts and p.is_relative_to(ROOT)
        and not any(q.is_symlink() for q in (p, *p.parents)), "ordinary repo-owned path required")
    if file:
        _require(p.is_file() and p.stat().st_size <= 67108864, "bounded ordinary file required")
    return p


def _sha(path):
    p = _inside(path, file=True); before = p.stat(); digest = hashlib.sha256(p.read_bytes()).hexdigest(); after = p.stat()
    _require((before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns)
        == (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns), "file changed during read")
    return digest


def _read(path):
    p = _inside(path, file=True)
    _require(p.suffix == ".json" and p.stat().st_size <= 16777216, "bounded JSON metadata required")
    def pairs(items):
        value = {}
        for key, item in items:
            _require(key not in value, "duplicate metadata key"); value[key] = item
        return value
    before = _sha(p)
    value = json.loads(p.read_bytes(), object_pairs_hook=pairs,
        parse_constant=lambda _: (_ for _ in ()).throw(ValueError("nonfinite metadata")))
    _require(_sha(p) == before, "metadata changed during read")
    return value


def _ref(path):
    p = _inside(path, file=True)
    return {"path": p.relative_to(ROOT).as_posix(), "sha256": _sha(p)}


def _read_ref(ref):
    _require(type(ref) is dict and set(ref) == {"path", "sha256"}
        and type(ref["sha256"]) is str and len(ref["sha256"]) == 64, "exact raw reference required")
    _require(_sha(ref["path"]) == ref["sha256"], "metadata reference changed")
    return _read(ref["path"])


def _utc():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def _exclusive(path, value):
    p = _inside(path); raw = _encoded(value)
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(raw); stream.flush(); os.fsync(stream.fileno())
    directory = os.open(p.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)
    return {"path": p.relative_to(ROOT).as_posix(), "sha256": hashlib.sha256(raw).hexdigest()}


def _current_pins():
    from tools.rsi_memory_study.run_multirepo import source_pins
    return source_pins()


def _configuration(spec):
    from tools.rsi_memory_study.run_multirepo import configuration
    return configuration(spec)


def _replay(output, spec):
    from tools.rsi_memory_study.multirepo_audit import audit_sequence
    seal = _read(output / "sequence-seal.json")
    report = _read(output / "sequence-report.json")
    return audit_sequence(output, seal["config"]["assignments"], report["rows"], spec)


def _environment(campaign, spec, closure_path=None):
    closure_path = _inside(closure_path) if closure_path is not None else campaign / "environment-preflight-001" / spec.repo_id / "closure.json"
    folder = closure_path.parent
    _require(closure_path.name == "closure.json" and folder.name == spec.repo_id
        and folder.parent.parent == campaign and re.fullmatch("environment-preflight-[0-9]{3}", folder.parent.name),
        "environment closure must be an explicit own-cohort version for this repository")
    closure = _read(folder / "closure.json")
    _require(closure.get("status") == "READY" and closure.get("repo") == spec.repo_id
        and type(closure.get("planned_tasks")) is int and closure["planned_tasks"] == len(spec.task_ids)
        and type(closure.get("checked_tasks")) is int and closure["checked_tasks"] == len(spec.task_ids)
        and closure.get("provider_called") is closure.get("reference_loaded") is False,
        "environment preflight is not completely READY")
    results = _read(folder / "results.json"); inventory = _read(folder / "inventory.json")
    _require(_sha(folder / "results.json") == closure["results_sha256"]
        and _sha(folder / "inventory.json") == closure["inventory_sha256"]
        and inventory == verify_repo_files(spec) and results.get("repo_spec") == spec.metadata(),
        "environment metadata or current public identities changed")
    tasks = results.get("tasks")
    _require(type(tasks) is list and len(tasks) == len(spec.task_ids)
        and [task.get("task_id") for task in tasks] == list(spec.task_ids), "environment task cover differs")
    refs = {"closure": _ref(folder / "closure.json"), "results": _ref(folder / "results.json"),
        "inventory": _ref(folder / "inventory.json")}
    for task in tasks:
        _require(task.get("repo") == spec.repo_id and task.get("ready") is True, "environment task is not ready")
        baseline = _read_ref(task["baseline_result"]); smoke = _read_ref(task["solver_smoke"])
        _require(baseline.get("status") == "completed" and baseline.get("owned_cleanup_proven") is True
            and smoke.get("cleanup_proven") is True and type(smoke.get("exit_code")) is int and smoke["exit_code"] == 0
            and smoke.get("result", {}).get("ok") is True, "environment task baseline/import closure unproven")
        refs[task["task_id"] + ":baseline"] = task["baseline_result"]
        refs[task["task_id"] + ":smoke"] = task["solver_smoke"]
    return refs


def _qualification(campaign, path, pins):
    expected = _inside(path)
    _require(expected.name == "sequence-independent-audit.json" and expected.parent.parent == campaign
        and re.fullmatch("qualification-[0-9]{3}", expected.parent.name), "exact own versioned qualification proof required")
    proof = _read(expected); seal = _read(expected.parent / "sequence-seal.json")
    report = _read(expected.parent / "sequence-report.json"); closed = _read(expected.parent / "sequence-closed.json")
    qspec = qualification_spec(); config = _configuration(qspec)
    _require(proof.get("proof_valid") is True and proof.get("issues") == []
        and proof.get("repo_spec") == qspec.metadata()
        and type(proof.get("registered_cells")) is int and proof["registered_cells"] == 3
        and type(proof.get("recorded_cells")) is int and proof["recorded_cells"] == 3
        and seal.get("config") == config and seal.get("config_sha256") == _canonical(config)
        and seal.get("source_pins") == pins and seal.get("source_pins_sha256") == _canonical(pins)
        and closed.get("status") == "COMPLETED" and closed.get("source_pins_unchanged") is True
        and len(report.get("rows", [])) == 3 and _replay(expected.parent, qspec).get("proof_valid") is True,
        "new three-cell qualification does not prove these exact frozen sources")
    return {name: _ref(expected.parent / filename) for name, filename in {
        "audit": "sequence-independent-audit.json", "seal": "sequence-seal.json", "report": "sequence-report.json",
        "closed": "sequence-closed.json"}.items()}


def build_plan(campaign, qualification_proof, *, environment_preflights=None):
    campaign = _inside(campaign)
    _require(campaign == ROOT / CAMPAIGN_PATH and campaign.is_dir(), "finite campaign root required")
    _require(set(QUEUE) == set(REPO_IDS) and len(QUEUE) == 4, "finite four-repo queue changed")
    _require(not any((campaign / name).exists() for name in ("campaign-plan.json", "campaign-events", "campaign-closed.json", "runs", "owned-logs")),
        "campaign was already reserved; no retry or output reuse")
    pins = _current_pins()
    qualification = _qualification(campaign, qualification_proof, pins)
    overrides = dict(environment_preflights or {})
    _require(set(overrides).issubset(REPO_IDS), "preflight override has an unknown repository")
    repositories = []
    for repo_id in QUEUE:
        spec = repo_spec(repo_id); config = _configuration(spec)
        environment = _environment(campaign, spec, overrides.get(repo_id))
        prior_attempts = []
        original = campaign / "environment-preflight-001" / repo_id / "closure.json"
        if original.exists() and original != ROOT / environment["closure"]["path"]:
            previous = _read(original)
            prior_attempts.append({"closure": _ref(original), "status": previous.get("status"),
                "checked_tasks": previous.get("checked_tasks"), "qualified_for_this_launch": False})
        repositories.append({"repo_id": repo_id, "repo_spec": spec.metadata(), "configuration": config,
            "environment": environment, "prior_environment_attempts": prior_attempts,
            "output": (campaign / "runs" / (repo_id + "-001")).relative_to(ROOT).as_posix()})
    _require(sum(len(item["configuration"]["assignments"]) for item in repositories) == 62,
        "registered assignment count differs from the four-repo protocol")
    return {"schema": SCHEMA, "status": "SEALED_PARENT_PLAN", "queue": list(QUEUE), "max_active": MAX_ACTIVE,
        "campaign": campaign.relative_to(ROOT).as_posix(), "qualification": qualification,
        "repositories": repositories, "source_pins": pins, "source_pins_sha256": _canonical(pins),
        "registered_cells": 62, "planned_tasks_per_arm": 31, "historical_samples_pooled": False,
        "restart_or_retry_allowed": False, "initial_bank_per_child": [],
        "primary_metric": "verified_target_PASS/all_planned; regression_reported_independently",
        "created_at_utc": _utc(), "created_at_monotonic_seconds": time.monotonic()}


def _command(item, qualification):
    return [str(ROOT / ".venv/bin/python"), "-B", "-m", "tools.rsi_memory_study.run_multirepo", item["repo_id"],
        str(ROOT / item["output"]), "--qualification-proof", str(ROOT / qualification["audit"]["path"]),
        "--environment-preflight", str(ROOT / item["environment"]["closure"]["path"])]


def _closed_child(campaign, item, plan):
    output = _inside(item["output"]); spec = repo_spec(item["repo_id"])
    audit = _read(output / "sequence-independent-audit.json")
    seal = _read(output / "sequence-seal.json"); report = _read(output / "sequence-report.json")
    _require(audit.get("proof_valid") is True and audit.get("issues") == []
        and audit.get("repo_spec") == spec.metadata()
        and audit.get("registered_cells") == audit.get("recorded_cells") == 2 * len(spec.task_ids)
        and seal.get("source_pins") == plan["source_pins"]
        and seal.get("config", {}).get("repo_spec") == spec.metadata()
        and seal.get("config", {}).get("assignments") == item["configuration"]["assignments"]
        and seal.get("native_qualification") == plan["qualification"]["audit"]
        and report.get("closed") is True and report.get("repo_spec") == spec.metadata()
        and len(report.get("rows", [])) == 2 * len(spec.task_ids)
        and _replay(output, spec).get("proof_valid") is True, "child's complete frozen audit is not valid")
    return report, {key: _ref(output / filename) for key, filename in {
        "audit": "sequence-independent-audit.json", "report": "sequence-report.json", "closed": "sequence-closed.json",
        "seal": "sequence-seal.json"}.items()}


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


def run_campaign(campaign, qualification_proof, *, environment_preflights=None, popen=None, sleep=None, poll_seconds=5):
    popen = subprocess.Popen if popen is None else popen
    sleep = time.sleep if sleep is None else sleep
    _require(type(poll_seconds) in (int, float) and 0 < poll_seconds <= 60, "bounded positive poll interval required")
    plan = build_plan(campaign, qualification_proof, environment_preflights=environment_preflights); campaign = _inside(campaign)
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
                for attempt in item["prior_environment_attempts"]: _read_ref(attempt["closure"])
                _require(_environment(campaign, repo_spec(repo_id), item["environment"]["closure"]["path"]) == item["environment"],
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
    parser.add_argument("--qualification-proof", type=Path)
    parser.add_argument("--run", action="store_true")
    parser.add_argument("--environment-preflight", action="append", default=[], metavar="REPO=PATH")
    parser.add_argument("--poll-seconds", type=float, default=5)
    args = parser.parse_args(); campaign = _inside(args.campaign)
    overrides = {}
    for value in args.environment_preflight:
        repo, sep, path = value.partition("=")
        _require(sep and repo in REPO_IDS and repo not in overrides and path, "unique REPO=PATH override required")
        overrides[repo] = Path(path)
    qualification = args.qualification_proof or campaign / "qualification-001" / "sequence-independent-audit.json"
    if args.run:
        result = run_campaign(campaign, qualification, environment_preflights=overrides, poll_seconds=args.poll_seconds)
        print(json.dumps({"status": result["status"], "stop_reason": result["stop_reason"],
            "closed": str(campaign / "campaign-closed.json")}, sort_keys=True))
        raise SystemExit(0 if result["status"] == "COMPLETED" else 1)
    plan = build_plan(campaign, qualification, environment_preflights=overrides)
    print(json.dumps({"status": "PREVIEW_ZERO_WRITES_ZERO_PROCESSES", "registered_cells": plan["registered_cells"],
        "queue": plan["queue"], "max_active": MAX_ACTIVE, "source_pins_sha256": plan["source_pins_sha256"]}, sort_keys=True))


if __name__ == "__main__":
    main()
