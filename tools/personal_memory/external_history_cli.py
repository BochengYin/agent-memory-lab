"""Operator entry point for bound VibeMemBench and EvoAgentBench runs."""

from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import asdict, dataclass
import hashlib
import json
import os
from pathlib import Path

from tools.memory_rule_search.loop import canonical, digest, parse_json
from tools.memory_rule_search.repo_eval import REVIEW_RESERVE_SECONDS, SOLVER_SECONDS
from tools.memory_rule_search.repo_pair_absence import _observe_docker
from tools.memory_rule_search.repo_matrix_solvers import MODEL_SETTINGS

from . import (
    clbench_close, evo_source_21_unknown, vibe_source_78_unknown, vibe_source_80_unknown, vibe_source_81_deadline,
    vibe_source_95_evaluator_timeout, vibe_source_96_partial_score, vibe_source_97_partial_score,
    vibe_source_100_review_unknown,
    external_history_backend, external_history_run,
    vibe_source_26_hold, vibe_source_30_hold, vibe_source_38_hold, vibe_source_44_hold, vibe_source_51_hold, vibe_source_62_hold,
    vibe_source_99_hold,
)
from .external_history_plan import BENCHMARKS, ROOT, SHA256
from .external_history_run import AUTH_SCHEMA, HistoryRun


ARTIFACTS = ROOT / "artifacts/memory-rule-search"
GUARD = ARTIFACTS / "external-history-dispatch-guard"
CL = ARTIFACTS / "continual-learning-bench-20261124-001"
REPORT_SCHEMA = "personal-memory/external-history-replay-report/v1"
SESSION_SCHEMA = "personal-memory/external-history-session/v1"
CAMPAIGN_SCHEMA = "personal-memory/external-history-campaign/v1"
COMPLETED_WINDOW_STATES = {
    "all_arms_closed", "all_runnable_arms_accounted_for", "next_arm_lacks_authorization",
    evo_source_21_unknown.FINISHED, vibe_source_78_unknown.FINISHED,
}


@dataclass(frozen=True)
class Study:
    name: str
    intake_version: str
    plan_version: str
    manifest_sha: str
    intake_sha: str

    @property
    def root(self):
        return ARTIFACTS / f"{self.name}-online-20261124-001"

    @property
    def preflight(self):
        return self.root / "preflight"

    @property
    def intake(self):
        return self.preflight / f"intake-{self.intake_version}"

    @property
    def manifest(self):
        return self.preflight / f"arm-plan-{self.plan_version}" / "arm-manifest.json"


STUDIES = {
    "vibemembench": Study("vibemembench", "004", "004",
        "1e79b1fe4439708755fd2c23948cb4fb064d764e8903ecd61eec8adaa7752a63",
        "d956f5ade5c297472ba6959eabffa0cecb46b34573c596c0ec44d72eee70a7ee"),
    "evoagentbench": Study("evoagentbench", "003", "001",
        "a3f685d8aaa065007cf2f886f79b9b81a533e2cb0810cc9a9d009c2283a5460a",
        "9f95ae456c5b247c87e82705ae60e4e693ef2a5e36766fa4af41fa643315d5ae"),
}
VIBE_IMAGE_SHA = "e78cca7514af06c5a4861d80b3efca0c67b5f1ec7a527e56bc3a79a547672e29"
VIBE_COMMAND_SHA = "f04ad7e611c18a01ced775271725f58cfff57d6d729dfc898696874d390b4523"


def _require(condition, error):
    if not condition:
        raise ValueError(error)


def _sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _path(value, root):
    path = Path(value).absolute()
    _require(path.is_relative_to(root) and path != root and path.resolve() == path,
             "operator path must be an ordinary child of the study directory")
    return path


def _ledger(value, study):
    ledger = _path(value, study.root)
    _require(ledger == study.root / "native-001", "this study has one canonical execution journal")
    return ledger


def _output(value, study, ledger):
    path = _path(value, study.root)
    _require(not path.exists() and not path.is_relative_to(ledger), "operator output must be new and outside the arm journal")
    return path


def _read(path, expected=None):
    _require(path.is_file() and not path.is_symlink() and path.stat().st_size <= 32 * 1024 * 1024,
             "expected ordinary bounded operator metadata")
    raw = path.read_bytes()
    _require(expected is None or SHA256.fullmatch(expected) and hashlib.sha256(raw).hexdigest() == expected,
             "operator metadata no longer matches its committed SHA-256")
    return parse_json(raw)


def _write(path, data):
    with path.open("x", encoding="utf-8") as handle:
        handle.write(canonical(data) + "\n")
        handle.flush()
        os.fsync(handle.fileno())


def _manifest(study):
    receipt = _read(study.manifest.parent / "receipt.json")
    _require(receipt["dispatch_allowed"] is False and receipt["docker_calls"] == receipt["model_calls"] == 0
             and receipt["arm_manifest_sha256"] == study.manifest_sha
             and receipt["intake_receipt_sha256"] == study.intake_sha,
             "arm-plan receipt does not bind the active intake")
    manifest = _read(study.manifest, study.manifest_sha)
    _require(manifest["benchmark"] == study.name and manifest["dispatch_allowed"] is False
             and manifest["upstream_intake"]["receipt_sha256"] == study.intake_sha,
             "not the active provider-free manifest")
    return manifest


def _backend(study, manifest, qualification, args):
    if study.name == "vibemembench":
        from .vibemembench_runtime import VibeRuntime

        _require(args.targets_parquet is not None and args.sources_parquet is not None,
                 "Vibe requires paths to the two pinned operator-only Parquets")
        runtime = VibeRuntime(targets_parquet=args.targets_parquet, sources_parquet=args.sources_parquet,
                              intake=study.intake, intake_sha=study.intake_sha,
                              image_pins=study.preflight / "image-pins-003/image-pins.json", image_pins_sha=VIBE_IMAGE_SHA,
                              command_preflight=study.preflight / "command-preflight-004", command_receipt_sha=VIBE_COMMAND_SHA)
    else:
        from .evoagentbench_runtime_v5 import Runtime

        _require(args.targets_parquet is None and args.sources_parquet is None, "Evo uses its fixed evaluator inputs")
        runtime = Runtime.load(study.root)
    return external_history_backend.ExternalHistoryBackend(study.name, runtime, manifest, qualification)


def _sources():
    directory = Path(__file__).parent
    files = ("external_history_cli.py", "external_history_backend.py", "external_history_run.py",
             "external_codex_roles.py", "external_history_plan.py", "external_history_images.py",
             "sequence_roles.py", "vibemembench_runtime.py",
             "vibemembench_scoring.py", "evoagentbench_runtime.py", "evoagentbench_runtime_v2.py",
             "evoagentbench_runtime_v3.py", "evoagentbench_runtime_v4.py", "evoagentbench_runtime_v5.py",
             "evoagentbench_sphinx_8056.py", "evoagentbench_astropy_legacy.py",
             "evoagentbench_httpbin.py", "evoagentbench_checks.py", "clbench_checks.py", "vibe_source_26_hold.py",
             "vibe_source_30_hold.py", "vibe_source_38_hold.py", "vibe_source_44_hold.py",                   "vibe_source_51_hold.py", "vibe_source_62_hold.py", "vibe_source_99_hold.py",
                  "evo_source_21_unknown.py",
                  "vibe_source_78_unknown.py", "vibe_source_80_unknown.py", "vibe_source_81_deadline.py",
                  "vibe_source_95_evaluator_timeout.py", "vibe_source_96_partial_score.py", "vibe_source_97_partial_score.py", "vibe_source_100_review_unknown.py")
    return {name: _sha(directory / name) for name in files}


def _cl_gate(path, sha):
    proof = _read(_path(path, CL), sha)
    plan = _read(CL / "plan-001/plan.json")
    request = _read(CL / "native-001/request.json")
    receipt = _read(CL / "native-001/receipt.json", proof["native_receipt_sha256"])
    slots = [(row["instance_id"], arm) for row in plan["rows"] for arm in row["arm_order"]]
    _require(proof["schema"] == clbench_close.AUDIT_SCHEMA and proof["closure_status"] == "verified"
             and proof["native_status"] == receipt["status"] == "completed"
             and proof["plan_sha256"] == receipt["plan_sha256"] == request["plan_sha256"] == digest(plan)
             and proof["controller_pid"] == request["pid"] and proof["controller_os_exit"] == 0
             and proof["controller_os_exit_matches_status"] is True and proof["native_terminal_reported_absence"] is True
             and proof["docker_exact_name_query"]["status"] == "absent"
             and proof["registered_unclosed_arm"] is receipt["registered_unclosed"] is None
             and proof["closed_arms"] == proof["planned_arms"] == len(slots) == 34
             and [(row["task"], row["arm"]) for row in receipt["results"]] == slots,
             "CL Bench lacks independent verified full execution closure")
    for name in ("report.csv", "report.zh.md"):
        _require(_sha(CL / "native-001" / name) == proof["reports"]["sha256"][name], "CL report differs from its closure audit")
    return {"path": str(Path(path).absolute()), "closure_sha256": sha, "native_receipt_sha256": proof["native_receipt_sha256"]}


def _reported_hashes(ledger, history):
    paths = (f"arm-{index + 1:05d}/result.json" for index in history.executed_slots) if history else ()
    return {path: _sha(ledger / path) for path in paths}


def _replay(study, ledger):
    if not ledger.exists():
        return None
    _require(ledger.is_dir() and not ledger.is_symlink(), "existing execution journal must be an ordinary directory")
    archives = sorted(ledger.glob("authorization-*.json"))
    if not archives:
        _require(not list(ledger.glob("arm-*")), "arm records exist without their archived authorizations")
        return None
    authority = archives[0]
    sha = authority.name.removeprefix("authorization-").removesuffix(".json")
    return HistoryRun(study.manifest, study.manifest_sha, study.intake, authority, sha, ledger, GUARD, None)


def _full(history, planned):
    return (history is not None and history.pending is None and not history.unavailable_sources
            and len(history.closed) == planned
            and all(item["stop"] is None for item in history.closed))


def _runnable_covered(history, planned):
    return (history is not None and history.pending is None and history.frontier == planned
            and all(result["stop"] is None for result in history.closed))


def _attempted_with_protected_unknown(history, planned):
    if history is None or history.pending is not None or not history.protected_unknowns:
        return False
    original_stops = {slot: (result["arm_id"], result["stop"]) for slot, result in history.executed_slots.items()
                      if result["stop"] is not None}
    reviewed_stops = {slot: (record["arm_id"], record["original_stop"])
                      for slot, record in history.protected_unknowns.items()}
    return (history.frontier == planned and len(history.closed) == planned - len(history.unavailable_sources)
            and original_stops == reviewed_stops)


def clear_evo_source_21_unknown(ledger_path):
    return _clear_protected_unknown(STUDIES["evoagentbench"], ledger_path, evo_source_21_unknown)


def clear_vibe_source_78_unknown(ledger_path):
    return _clear_protected_unknown(STUDIES["vibemembench"], ledger_path, vibe_source_78_unknown)


def clear_vibe_source_80_unknown(ledger_path):
    return _clear_protected_unknown(STUDIES["vibemembench"], ledger_path, vibe_source_80_unknown)


def clear_vibe_source_81_deadline(ledger_path):
    return _clear_protected_unknown(STUDIES["vibemembench"], ledger_path, vibe_source_81_deadline)


def clear_vibe_source_95_evaluator_timeout(ledger_path):
    return _clear_protected_unknown(STUDIES["vibemembench"], ledger_path, vibe_source_95_evaluator_timeout)


def clear_vibe_source_96_partial_score(ledger_path):
    return _clear_protected_unknown(STUDIES["vibemembench"], ledger_path, vibe_source_96_partial_score)


def clear_vibe_source_97_partial_score(ledger_path):
    return _clear_protected_unknown(STUDIES["vibemembench"], ledger_path, vibe_source_97_partial_score)


def clear_vibe_source_100_review_unknown(ledger_path):
    return _clear_protected_unknown(STUDIES["vibemembench"], ledger_path, vibe_source_100_review_unknown)

def _clear_protected_unknown(study, ledger_path, spec):
    ledger = _ledger(ledger_path, study)
    with external_history_run._lock(GUARD / "campaign"):
        history = _replay(study, ledger)
        _require(history is not None, "the named protected source attempt is missing")
        record = history._clear_protected_unknown(spec)
    path = ledger / spec.RECORD_NAME
    return {"clearance_sha256": _sha(path), "protected_attempt": record,
            "verified_closed_arms": len(history.closed), "accounted_schedule_arms": history.frontier}


def hold_vibe_source_26(ledger_path):
    return hold_vibe_source(ledger_path, vibe_source_26_hold)


def hold_vibe_source(ledger_path, source):
    study = STUDIES["vibemembench"]
    ledger = _ledger(ledger_path, study)
    with external_history_run._lock(GUARD / "campaign"):
        history = _replay(study, ledger)
        _require(history is not None, "source hold requires the existing canonical ledger")
        record = history.hold_vibe_source(source.SLOT_INDEX)
    path = ledger / source.RECORD_NAME
    return {"record": str(path), "record_sha256": _sha(path),
            "status": record["status"], "arm_id": record["arm_id"], "closed_arms": len(history.closed),
            "accounted_schedule_arms": history.frontier, "provider_calls": record["provider_calls"]}


def _vibe_gate(path, sha):
    study = STUDIES["vibemembench"]
    proof = _read(_path(path, study.root), sha)
    manifest = _manifest(study)
    ledger = _ledger(proof["ledger"], study)
    history = _replay(study, ledger)
    closure = proof.get("campaign_closure") or {}
    _require(proof["schema"] == REPORT_SCHEMA and proof["benchmark"] == study.name
             and proof["manifest_sha256"] == study.manifest_sha and proof["full_execution_verified"] is True
             and closure.get("controller_os_exit") == 0 and closure.get("verified") is True
             and _full(history, manifest["counts"]["planned_arms"])
             and proof["closed_arm_result_sha256"] == _reported_hashes(ledger, history),
             "VibeMemBench lacks verified coverage of every planned arm")
    campaign_dir = _path(closure["campaign_dir"], study.root)
    _read(campaign_dir / "request.json", closure["request_sha256"])
    _read(campaign_dir / "closed.json", closure["closed_sha256"])
    return {"path": str(Path(path).absolute()), "replay_report_sha256": sha, "ledger": str(ledger)}


def _predecessors(study, args):
    result = {"clbench": _cl_gate(args.cl_closure, args.cl_closure_sha256)}
    if study.name == "evoagentbench" and (args.vibe_report is not None or args.vibe_report_sha256 is not None):
        _require(args.vibe_report is not None and args.vibe_report_sha256 is not None,
                 "optional Vibe evidence requires a complete report and its SHA-256")
        result["vibemembench"] = _vibe_gate(args.vibe_report, args.vibe_report_sha256)
    return result


def _window(manifest, start, end):
    _require(type(start) is type(end) is int and 1 <= start <= end <= len(manifest["rows"]),
             "explicit whole-task window is outside the planned positions")
    rows = manifest["rows"][start - 1:end]
    _require([row["position"] for row in rows] == list(range(start, end + 1)), "unexpected gap in registered task positions")
    return rows, [arm["arm_id"] for row in rows for arm in row["arms"]]


def _qualified(backend, rows):
    return {row["instance_id"]: digest(asdict(backend.environment(row["instance_id"]))) for row in rows}


def _authorization(study, ledger, backend, rows, arms, predecessors, sources):
    return {"schema": AUTH_SCHEMA, "formal_dispatch_authorized": True, "manifest_sha256": study.manifest_sha,
            "provider": "codex", "model": MODEL_SETTINGS["codex"],
            "shared_guard_location_sha256": hashlib.sha256(str(GUARD.resolve()).encode()).hexdigest(),
            "solver_seconds": SOLVER_SECONDS, "review_reserve_seconds": REVIEW_RESERVE_SECONDS,
            "arm_ids": arms, "environment_sha256_by_instance": _qualified(backend, rows),
            "qualification_directory": str(backend.qualifications), "ledger": str(ledger),
            "predecessors": predecessors, "source_sha256": sources}


def _prepare_inputs(study, args):
    manifest = _manifest(study)
    ledger = _ledger(args.ledger, study)
    qualification = _path(args.qualification_dir, study.preflight)
    _require(qualification.is_dir(), "operator must select the directory containing exact local qualifications")
    rows, arms = _window(manifest, args.start_position, args.end_position)
    predecessors = _predecessors(study, args)
    _require(not (GUARD / "credit-stop.json").exists(), "shared Codex quota stop prohibits further dispatch")
    backend = _backend(study, manifest, qualification, args)
    return manifest, ledger, backend, _authorization(study, ledger, backend, rows, arms, predecessors, _sources())


def freeze(study, args):
    manifest, ledger, _, authorization = _prepare_inputs(study, args)
    replay = _replay(study, ledger)
    schedule = [arm["arm_id"] for row in manifest["rows"] for arm in row["arms"]]
    closed = len(replay.closed) if replay is not None else 0
    frontier = replay.frontier if replay is not None else 0
    _require((replay is None or replay.pending is None and replay.blocking_stop is None)
             and frontier < len(schedule) and authorization["arm_ids"][0] == schedule[frontier],
             "authorization window must start at the next genuinely unstarted whole task")
    path = _output(args.output, study, ledger)
    _write(path, authorization)
    return {"authorization_sha256": _sha(path), "authorized_arms": len(authorization["arm_ids"]),
            "previously_closed_arms": closed, "previously_accounted_schedule_arms": frontier}


def run(study, args):
    GUARD.mkdir(mode=0o700, exist_ok=True)
    with external_history_run._lock(GUARD / "campaign"):
        return _run_window(study, args)


def _run_window(study, args):
    _, ledger, backend, expected = _prepare_inputs(study, args)
    authority = _path(args.authorization, study.root)
    _require(_read(authority, args.authorization_sha256) == expected,
             "run inputs differ from the exact qualified and frozen window")
    output = _output(args.output, study, ledger)
    history = HistoryRun(study.manifest, study.manifest_sha, study.intake, authority, args.authorization_sha256,
                         ledger, GUARD, backend.environment)
    before = len(history.closed)
    status = "execution_fault"
    try:
        status = _drive_window(history, backend)
    finally:
        _write(output, {"schema": SESSION_SCHEMA, "benchmark": study.name, "manifest_sha256": study.manifest_sha,
                        "authorization_sha256": args.authorization_sha256, "ledger": str(ledger), "status": status,
                        "pid": os.getpid(), "previously_closed_arms": before, "closed_arms": len(history.closed),
                        "accounted_schedule_arms": history.frontier, "pending_arm": history.pending})
    return {"status": status, "closed_arms": len(history.closed), "accounted_schedule_arms": history.frontier}


def _drive_window(history, backend):
    while True:
        observed = history.execute_next(backend)
        if observed["status"] != "arm_closed":
            return observed["status"]
        print(canonical({"arm_id": observed["result"]["arm_id"], "closed_arms": len(history.closed)}), flush=True)


def campaign(study, args):
    """Qualify and run every remaining whole task in the pinned schedule."""
    from .external_history_images import provision_image, retire_image

    manifest = _manifest(study)
    ledger = _ledger(args.ledger, study)
    output = _output(args.output, study, ledger)
    qualification = _path(args.qualification_dir, study.preflight)
    _require(qualification.is_dir(), "operator must select the exact local qualification directory")
    predecessors = _predecessors(study, args)
    sources = _sources()
    backend = _backend(study, manifest, qualification, args)
    GUARD.mkdir(mode=0o700, exist_ok=True)
    with external_history_run._lock(GUARD / "campaign"):
        history = _replay(study, ledger)
        before = len(history.closed) if history else 0
        frontier = history.frontier if history else 0
        _require(history is None or history.pending is None,
                 "campaign cannot resume a registered arm without closure")
        planned = manifest["counts"]["planned_arms"]
        prefix = 0
        remaining = []
        for row in manifest["rows"]:
            size = len(row["arms"])
            _require(not prefix < frontier < prefix + size, "campaign cannot split a previously started task")
            if prefix >= frontier:
                remaining.append((prefix, row))
            prefix += size
        _require(prefix == planned and frontier <= planned, "replayed coverage differs from the pinned schedule")

        output.mkdir(mode=0o700, exist_ok=False)
        _write(output / "request.json", {"schema": CAMPAIGN_SCHEMA, "benchmark": study.name,
                "manifest_sha256": study.manifest_sha, "ledger": str(ledger), "pid": os.getpid(),
                "qualification_directory": str(qualification),
                "previously_closed_arms": before, "previously_accounted_schedule_arms": frontier, "planned_arms": planned,
                "predecessors": predecessors, "source_sha256": sources})
        status, position, task, phase = "all_arms_closed", None, None, "start"
        try:
            if not remaining and history:
                covered = _runnable_covered(history, planned) or _attempted_with_protected_unknown(history, planned)
                status = history.finished_status if covered else history.blocking_stop or "unclosed_or_external_arm"
            for offset, row in remaining:
                if (GUARD / "credit-stop.json").exists():
                    status = "provider_credit_or_quota_stop"
                    break
                if history and history.blocking_stop is not None:
                    status = history.blocking_stop
                    break
                position, task = row["position"], row["instance_id"]
                phase = "environment"
                _require(_sources() == sources, "campaign code differs from its launch pins")
                work = output / f"task-{position:05d}"
                work.mkdir(mode=0o700)
                image_id = provision_image(backend, task, work / "image.json")
                environment = (backend.environment(task) if (qualification / task).exists()
                               else backend.qualify(task))
                _require(environment.image_id == image_id, "qualified environment uses a different image identity")
                phase = "authorize"
                arms = [arm["arm_id"] for arm in row["arms"]]
                authority = work / "authorization.json"
                _write(authority, _authorization(study, ledger, backend, (row,), arms, predecessors, sources))
                authority_sha = _sha(authority)
                if history is None:
                    history = HistoryRun(study.manifest, study.manifest_sha, study.intake, authority, authority_sha,
                                         ledger, GUARD, backend.environment)
                else:
                    history.authorize_next(authority, authority_sha, backend.environment)
                _require(history.pending is None and history.frontier == offset,
                         "next task differs from the campaign's replayed position")
                phase = "dispatch"
                status = _drive_window(history, backend)
                if status in COMPLETED_WINDOW_STATES:
                    _require(history.frontier == offset + len(arms) and history.pending is None,
                             "whole-task execution did not close its authorized window")
                    phase = "cache_retirement"
                    image_audit = work / "image.json"
                    if _read(image_audit).get("cached_before") is False:
                        proof = _read(qualification / task / "qualification.json", environment.controls_receipt_sha256)
                        names = list(proof["names"])
                        for index in range(offset, offset + len(arms)):
                            names.extend(_arm_resource_names(study, ledger, history, index, row))
                        _require(len(names) == len(set(names)) and all(external_history_backend.OWNED_NAME.fullmatch(name)
                                                                      for name in names),
                                 "invalid registered resource roster for cache retirement")
                        absence = _observe_docker(names)
                        _write(work / "before-cache-retirement.json", {"exact_names": names, "independent_query": absence})
                        _require(absence["status"] == "absent", "task containers still unverified after arm closure")
                    retire_image(backend, task, image_audit, work / "cache-retirement.json")
                if status != "next_arm_lacks_authorization":
                    break
            if status == "all_arms_closed":
                _require(_full(history, planned), "campaign lacks full verified execution")
            if status == "all_runnable_arms_accounted_for":
                _require(_runnable_covered(history, planned) and history.unavailable_sources,
                         "campaign lacks complete runnable coverage with its explicit unavailable source")
            if status in (evo_source_21_unknown.FINISHED, vibe_source_78_unknown.FINISHED):
                _require(_attempted_with_protected_unknown(history, planned),
                         "campaign lacks attempted coverage with the protected UNKNOWN")
        except Exception:
            status = "execution_fault"
            raise
        finally:
            observed = len(history.closed) if history else 0
            _write(output / "closed.json", {"schema": CAMPAIGN_SCHEMA, "benchmark": study.name,
                    "manifest_sha256": study.manifest_sha, "status": status, "phase": phase,
                    "position": position, "instance_id": task, "prev_closed_arms": before,
                    "prev_accounted_schedule_arms": frontier, "closed_arms": observed,
                    "accounted_schedule_arms": history.frontier if history else 0,
                    "pending_arm": history.pending if history else None})
    return {"status": status, "closed_arms": observed, "accounted_schedule_arms": history.frontier if history else 0}


def _score_counts(values):
    labels = {True: "pass", False: "fail", None: "unknown"}
    counts = Counter(labels[value] for value in values)
    return {label: counts[label] for label in labels.values()}


def _delivery(case):
    received = case["received_cards"]
    roles = external_history_run.ROLES
    sent = sum(bool(received.get(role)) for role in roles)
    if sent:
        return "both_roles" if sent == len(roles) else "one_role"
    return "empty_packets" if all(role in received for role in roles) else "not_observed"


def _summarize_pairs(rows):
    scores = {}
    for label in ("WITH_HISTORY", "NO_HISTORY"):
        scores[label] = {metric: _score_counts(row["conditions"][label][metric] for row in rows)
                         for metric in ("target", "regression")}
    strata = {status: Counter() for status in ("both_roles", "one_role", "empty_packets", "not_observed")}
    for row in rows:
        strata[row["conditions"]["WITH_HISTORY"]["delivery"]][row["outcome"]] += 1
    return scores, {status: {outcome: counts[outcome] for outcome in ("gain", "reverse", "tie", "unknown")}
                    for status, counts in strata.items()}


def _resource_name(request_path, cleanup_path, study, task, base):
    request, cleanup = _read(request_path), _read(cleanup_path)
    name = request["name"]
    prefix = "aml-vibe-" if study.name == "vibemembench" else "aml-evo-"
    _require(external_history_backend.OWNED_NAME.fullmatch(name) and name.startswith(prefix)
             and request["instance_id"] == task and request["base_commit"] == base
             and request["network"] == "none" and cleanup["name"] == name and cleanup["absent"] is True,
             "container cleanup differs from its exact task registration")
    return name


def _arm_resource_names(study, ledger, history, index, row):
    arm = ledger / f"arm-{index + 1:05d}"
    task, base = row["instance_id"], row["base_commit"]
    names = [_resource_name(arm / "checkout-request.json", arm / "checkout.json", study, task, base)]
    if history.executed_slots[index]["formal"] is not None:
        evaluation = arm / "evaluation"
        names.append(_resource_name(evaluation / "container-request.json", evaluation / "container-cleanup.json",
                                    study, task, base))
    return names


def _campaign_closure(study, ledger, manifest, history, args):
    directory = getattr(args, "campaign_dir", None)
    exit_code = getattr(args, "controller_os_exit", None)
    closed_sha = getattr(args, "campaign_closed_sha256", None)
    if directory is exit_code is closed_sha is None:
        return None
    _require(directory is not None and type(exit_code) is int and closed_sha is not None,
             "campaign closure requires its directory, pinned terminal receipt and actual OS exit")
    directory = _path(directory, study.root)
    request_path = directory / "request.json"
    request = _read(request_path)
    terminal = _read(directory / "closed.json", closed_sha)
    planned = manifest["counts"]["planned_arms"]
    on_hold = history is not None and bool(history.unavailable_sources)
    protected = history is not None and bool(history.protected_unknowns)
    coverage = "full"
    _require(request["schema"] == terminal["schema"] == CAMPAIGN_SCHEMA
             and request["benchmark"] == terminal["benchmark"] == study.name
             and request["manifest_sha256"] == terminal["manifest_sha256"] == study.manifest_sha
             and request["ledger"] == str(ledger) and request["planned_arms"] == planned
             and request["previously_closed_arms"] == terminal["prev_closed_arms"]
             and terminal["pending_arm"] is None and exit_code == 0,
             "campaign process terminal differs from the replayed journal")
    if protected:
        _require(terminal["status"] == history.finished_status
                 and terminal["closed_arms"] == len(history.closed)
                 and terminal["accounted_schedule_arms"] == planned
                 and request["previously_accounted_schedule_arms"] == terminal["prev_accounted_schedule_arms"]
                 and _attempted_with_protected_unknown(history, planned),
                 "campaign lacks closure with the protected UNKNOWN")
        coverage = "runnable_attempted_with_protected_unknown" if on_hold else "attempted_with_protected_unknown"
    elif on_hold:
        _require(terminal["status"] == "all_runnable_arms_accounted_for"
                 and terminal["closed_arms"] == len(history.closed)
                 and terminal["accounted_schedule_arms"] == planned
                 and request["previously_accounted_schedule_arms"] == terminal["prev_accounted_schedule_arms"]
                 and _runnable_covered(history, planned), "campaign lacks verified runnable closure")
        coverage = "runnable"
    else:
        _require(terminal["status"] == "all_arms_closed" and terminal["closed_arms"] == planned
                 and _full(history, planned), "campaign lacks full verified execution")
    names = []
    controls_seen = {}
    for index in history.executed_slots:
        row, _ = history.slots[index]
        arm_dir = ledger / f"arm-{index + 1:05d}"
        arm_request = _read(arm_dir / "request.json")
        task, base = row["instance_id"], row["base_commit"]
        control_sha = arm_request["environment"]["controls_receipt_sha256"]
        names.extend(_arm_resource_names(study, ledger, history, index, row))
        if task in controls_seen:
            _require(controls_seen[task] == control_sha, "matched arms used different controls")
            continue
        controls_seen[task] = control_sha
        authority_sha = arm_request["authorization_sha256"]
        authority = _read(ledger / f"authorization-{authority_sha}.json", authority_sha)
        qualification = _path(authority["qualification_directory"], study.preflight)
        case = qualification / task
        proof = _read(case / "qualification.json", control_sha)
        _require(proof["instance_id"] == task and proof["verified"] is True and proof["provider_called"] is False,
                 "used controls differ from the registered task")
        case_names = [_resource_name(case / "checkout-request.json", case / "checkout.json", study, task, base)]
        case_names.extend(_resource_name(case / mode / "container-request.json", case / mode / "container-cleanup.json",
                                         study, task, base) for mode in ("base", "reference"))
        _require(proof["names"] == case_names, "exact control resource list differs from the qualification")
        names.extend(case_names)
    _require(len(names) == len(set(names)), "multiple stages claimed the same Docker resource")
    checks = [_observe_docker(names[start:start + 100]) for start in range(0, len(names), 100)]
    _require(bool(checks) and all(check["status"] == "absent" for check in checks),
             "independent lookup did not confirm absence of all registered containers")
    return {"verified": True, "coverage": coverage, "campaign_dir": str(directory),
            "request_sha256": _sha(request_path),
            "closed_sha256": closed_sha, "controller_pid": request["pid"], "controller_os_exit": exit_code,
            "verified_task_controls": len(controls_seen), "exact_container_names": len(names),
            "exact_container_names_sha256": digest(sorted(names)), "independent_queries": checks}


def report(study, args):
    ledger = _ledger(args.ledger, study)
    manifest = _manifest(study)
    history = _replay(study, ledger)
    if history is None:
        rows = [{"instance_id": row["instance_id"], "outcome": "unknown", "conditions": {
            arm["condition"]: {"target": None, "regression": None, "received_cards": {}} for arm in row["arms"]}}
            for row in manifest["rows"] if row["phase"] == "paired_target"]
    else:
        rows = history.pairs()
    observed = {entry["arm_id"]: entry for entry in history.closed} if history is not None else {}
    pending = history.pending if history is not None else None
    held = list(history.unavailable_sources.values()) if history is not None else []
    held_sources = {record["instance_id"] for record in held}
    planned_pairs = (row for row in manifest["rows"] if row["phase"] == "paired_target")
    for pair, plan_row in zip(rows, planned_pairs, strict=True):
        _require(pair["instance_id"] == plan_row["instance_id"], "target replay row is out of manifest order")
        for arm in plan_row["arms"]:
            condition = pair["conditions"][arm["condition"]]
            arm_id = arm["arm_id"]
            scored = observed.get(arm_id)
            if scored is None:
                state = "registered_unclosed" if arm_id == pending else "not_started"
            else:
                state = "scored" if condition["target"] is not None else scored.get("solver_status") or scored["stop"] or "unscored"
            condition.update(arm_id=arm_id, state=state, delivery=_delivery(condition),
                             selected_card=scored.get("selected_card") if scored else None)
            if held_sources:
                allowed = arm["allowed_same_repository_source_ids"] + arm["allowed_cross_repository_source_ids"]
                condition["unavailable_eligible_sources"] = sorted(held_sources.intersection(allowed))
    closed = 0 if history is None else len(history.closed)
    planned = manifest["counts"]["planned_arms"]
    closure = _campaign_closure(study, ledger, manifest, history, args)
    scores, stratified_outcomes = _summarize_pairs(rows)
    sources = [observed.get(arm["arm_id"]) or {} for row in manifest["rows"] if row["phase"] == "history_source"
               for arm in row["arms"]]
    source_scores = [item.get("formal") or {} for item in sources]
    omissions = [{"position": row["position"], "phase": row["phase"], "instance_id": row["instance_id"],
                  "unavailable_eligible_sources": eligible}
                 for row in manifest["rows"] if (eligible := sorted(held_sources.intersection(
                     source for arm in row["arms"] for source in (arm["allowed_same_repository_source_ids"]
                                                                 + arm["allowed_cross_repository_source_ids"]))))]
    data = {"schema": REPORT_SCHEMA, "benchmark": study.name, "manifest_sha256": study.manifest_sha,
            "target_metric": "T_only_for_paired_effect", "regression_metric": "R_observed_separately",
            "source_writeback_gate": "T_and_R_pass_then_readonly_capture_admission",
            "ledger": str(ledger), "campaign_closure": closure,
            "full_execution_verified": closure is not None and _full(history, planned),
            "runnable_execution_verified": closure is not None and _runnable_covered(history, planned),
            "planned_arms": planned, "runnable_planned_arms": planned - len(held), "verified_closed_arms": closed,
            "accounted_schedule_arms": history.frontier if history else 0,
            "unavailable_sources": held, "unavailable_source_bank_omissions": omissions,
            "original_paired_target_population": manifest["counts"]["paired_targets"],
            "pending_arm": pending,
            "terminal_stop": history.closed[-1]["stop"] if history and history.closed else None,
            "closed_arm_result_sha256": _reported_hashes(ledger, history), "paired_T_outcomes": dict(Counter(row["outcome"] for row in rows)),
            "paired_scores_by_condition": scores, "paired_T_outcomes_by_delivery": stratified_outcomes,
            "source_acquisition": {"planned": len(sources), "runnable_planned": len(sources) - len(held),
                                   "not_executed_environment_unavailable": len(held),
                                   "closed": sum(bool(item) for item in sources),
                                   "target": _score_counts(score.get("target") for score in source_scores),
                                   "regression": _score_counts(score.get("regression") for score in source_scores),
                                   "written_cards": sum(bool(item.get("written_card")) for item in sources)},
            "excluded_provenance": manifest["excluded_provenance"], "rows": rows}
    if history is not None and history.protected_unknowns:
        protected_attempts = list(history.protected_unknowns.values())
        if len(protected_attempts) == 1:
            data["protected_unknown_source_attempt"] = protected_attempts[0]
        else:
            data["protected_unknown_source_attempts"] = protected_attempts
        attempted_key = ("runnable_attempted_with_protected_unknown_verified" if held
                         else "attempted_with_protected_unknown_verified")
        data[attempted_key] = closure is not None and _attempted_with_protected_unknown(history, planned)
    output = _output(args.output, study, ledger)
    _write(output, data)
    return {"report_sha256": _sha(output), "full_execution_verified": data["full_execution_verified"],
            "runnable_execution_verified": data["runnable_execution_verified"],
            "accounted_schedule_arms": data["accounted_schedule_arms"], "unavailable_source_count": len(held),
            "paired_T_outcomes": data["paired_T_outcomes"], "verified_closed_arms": closed}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    known_holds = {26: vibe_source_26_hold, 30: vibe_source_30_hold, 38: vibe_source_38_hold,
                   44: vibe_source_44_hold, 51: vibe_source_51_hold, 62: vibe_source_62_hold, 99: vibe_source_99_hold}
    hold_actions = {f"hold-vibe-source-{position}": source for position, source in known_holds.items()}
    for position in known_holds:
        hold = actions.add_parser(f"hold-vibe-source-{position}", help=f"Record the verified non-execution of Vibe source #{position}")
        hold.add_argument("--ledger", required=True, type=Path)
    clear = actions.add_parser("clear-evo-source-21-unknown",
                               help="Record continuation past the exact attempted Evo source #21 UNKNOWN")
    clear.add_argument("--ledger", required=True, type=Path)
    clear_vibe = actions.add_parser("clear-vibe-source-78-unknown",
                                    help="Record continuation past the exact attempted Vibe source #78 UNKNOWN")
    clear_vibe.add_argument("--ledger", required=True, type=Path)
    clear_vibe_80 = actions.add_parser("clear-vibe-source-80-unknown",
                                       help="Record continuation past the exact attempted Vibe source #80 UNKNOWN")
    clear_vibe_80.add_argument("--ledger", required=True, type=Path)
    clear_vibe_81 = actions.add_parser("clear-vibe-source-81-deadline",
                                       help="Record continuation past the exact attempted Vibe source #81 deadline")
    clear_vibe_81.add_argument("--ledger", required=True, type=Path)
    clear_vibe_95 = actions.add_parser("clear-vibe-source-95-evaluator-timeout",
                                       help="Record continuation past the exact attempted Vibe source #95 evaluator timeout")
    clear_vibe_95.add_argument("--ledger", required=True, type=Path)
    clear_vibe_96 = actions.add_parser("clear-vibe-source-96-partial-score",
                                       help="Record continuation past the exact attempted Vibe source #96 partial score")
    clear_vibe_96.add_argument("--ledger", required=True, type=Path)
    clear_vibe_97 = actions.add_parser("clear-vibe-source-97-partial-score",
                                       help="Record continuation past the exact attempted Vibe source #97 partial score")
    clear_vibe_97.add_argument("--ledger", required=True, type=Path)
    clear_vibe_100 = actions.add_parser("clear-vibe-source-100-review-unknown",
                                        help="Record the exact attempted Vibe source #100 unclassified review")
    clear_vibe_100.add_argument("--ledger", required=True, type=Path)
    for name in ("freeze", "run", "campaign", "report"):
        action = actions.add_parser(name)
        action.add_argument("--benchmark", required=True, choices=BENCHMARKS)
        action.add_argument("--ledger", required=True, type=Path)
        action.add_argument("--output", required=True, type=Path)
        if name != "report":
            for option in ("qualification-dir", "cl-closure"):
                action.add_argument(f"--{option}", required=True, type=Path)
            action.add_argument("--cl-closure-sha256", required=True)
            for option in ("vibe-report", "targets-parquet", "sources-parquet"):
                action.add_argument(f"--{option}", type=Path)
            action.add_argument("--vibe-report-sha256")
        if name in ("freeze", "run"):
            for option in ("start-position", "end-position"):
                action.add_argument(f"--{option}", required=True, type=int)
        if name == "run":
            action.add_argument("--authorization", required=True, type=Path)
            action.add_argument("--authorization-sha256", required=True)
        if name == "report":
            action.add_argument("--campaign-dir", type=Path)
            action.add_argument("--campaign-closed-sha256")
            action.add_argument("--controller-os-exit", type=int)
    args = parser.parse_args()
    if args.action in hold_actions:
        print(json.dumps(hold_vibe_source(args.ledger, hold_actions[args.action]), ensure_ascii=False, sort_keys=True))
        return 0
    clear_actions = {"clear-evo-source-21-unknown": clear_evo_source_21_unknown,
                     "clear-vibe-source-78-unknown": clear_vibe_source_78_unknown,
                     "clear-vibe-source-80-unknown": clear_vibe_source_80_unknown,
                     "clear-vibe-source-81-deadline": clear_vibe_source_81_deadline,
                     "clear-vibe-source-95-evaluator-timeout": clear_vibe_source_95_evaluator_timeout,
                     "clear-vibe-source-96-partial-score": clear_vibe_source_96_partial_score,
                     "clear-vibe-source-97-partial-score": clear_vibe_source_97_partial_score,
                     "clear-vibe-source-100-review-unknown": clear_vibe_source_100_review_unknown}
    if args.action in clear_actions:
        print(json.dumps(clear_actions[args.action](args.ledger), ensure_ascii=False, sort_keys=True))
        return 0
    result = {"freeze": freeze, "run": run, "campaign": campaign, "report": report}[args.action](STUDIES[args.benchmark], args)
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return int(args.action in ("run", "campaign") and result["status"] not in COMPLETED_WINDOW_STATES)


if __name__ == "__main__":
    raise SystemExit(main())
