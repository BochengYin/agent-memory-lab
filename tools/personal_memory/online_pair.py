"""Compare a freshly written source card with empty memory on matched Codex tasks."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import signal

from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import (
    read_transferable_memory_card, render_lessons_prompt,
)
from tools.memory_rule_search import repo_matrix, repo_pair, repo_pair_absence, selection_trial
from tools.memory_rule_search.loop import canonical, digest
from tools.memory_rule_search.native_eval import _ACTIVE_PROCESSES, _interrupted, _kill_owned, _sha, _write
from tools.memory_rule_search.policy import Selection
from tools.memory_rule_search.repo_eval import ROOT, SOLVER_SECONDS, TEST_SECONDS, _case
from tools.memory_rule_search.repo_matrix_solvers import MODEL_SETTINGS

from . import nine_repo_sequence as online

SOURCE = ROOT / "artifacts/memory-rule-search/full-online-nine-repos-20261124-001"
SOURCE_PINS = {
    "plan/plan.json": "cad8c3509b0ad515eaa7feb73dba9bf643d580c3a9a9d816232b1ff8d10d1c20",
    "native/receipt.json": "853b491441427b3fd8cf7d72895ceb23de175a71d2909ac332aeed55923ef2ed",
    "report/closure.json": "804731a60d156a4eda77cc77dd821d90c28a5df0e74cd7b08768a070a8b8e3df",
}
SCHEMA = "personal-memory/frozen-online-card-versus-empty/v1"
ARMS = ("incumbent", "candidate")  # empty, original card


def _pins():
    return {**online._pins(), **{
        name: _sha(Path(__file__).with_name(name).read_bytes())
        for name in ("online_pair.py", "online_pair_report.py")
    }}


def _source_inputs():
    source_plan, receipt, closure = (repo_pair._read_bound(SOURCE / name, sha)
                                    for name, sha in SOURCE_PINS.items())
    if (receipt["status"] != "completed" or receipt["plan_sha256"] != SOURCE_PINS["plan/plan.json"]
            or closure["receipt_sha256"] != SOURCE_PINS["native/receipt.json"]
            or closure["owned_absence_verified"] is not True or closure["controller_exit"] != 0
            or closure["plan_sha256"] != SOURCE_PINS["plan/plan.json"]
            or source_plan["model"] != MODEL_SETTINGS["codex"]
            or source_plan["solver_seconds"] != SOLVER_SECONDS or source_plan["evaluation_seconds"] != TEST_SECONDS
            or source_plan["repository_extension_sha256"] != repo_matrix.EXTENSION_SHA256
            or source_plan["source_pins"] != online._pins()
            or [online._key(row) for row in receipt["rows"]] != [online._key(row) for row in source_plan["cases"]]):
        raise ValueError("original online campaign is not a closed matching source")
    runner = repo_matrix._source_pins()
    if any(source_plan["source_pins"].get(name) != value for name, value in runner.items()):
        raise ValueError("native solver or evaluator changed since the source campaign")
    return source_plan, receipt["rows"], runner


def prepare():
    repo_matrix.load_extension(repo_matrix.EXTENSION, repo_matrix.EXTENSION_SHA256)
    original, rows, runner = _source_inputs()
    coordinates = {(row["repo_id"], row["task_id"]): row for row in rows}
    policies = {arm: online.PACKET_POLICY for arm in ARMS}
    case_rows, inputs = [], {}
    for meta, row in zip(original["cases"], rows, strict=True):
        if not (row["selected"] and all(row["delivered"].get(role) is True for role in repo_pair.ROLES)):
            continue
        selected, = row["selected"]
        repo, task = row["repo_id"], row["task_id"]
        source = coordinates[(repo, selected["source_task_id"])]
        if (source["writeback"]["status"] != "admitted" or source["position"] >= row["position"]
                or source["checks"]["target"] is not True or source["checks"]["regression"] is not True):
            raise ValueError("card source was not a dual-PASS earlier task")
        path = online._directory(SOURCE / "native", source)
        card = read_transferable_memory_card(path.resolve(), "memory-card.json")
        if (online._card_metadata(card) != selected or card.memory_id != source["writeback"]["memory_id"]
                or card.content_sha256 != source["writeback"]["card_sha256"]
                or online._card_metadata(card) not in row["bank_before"]):
            raise ValueError("recorded card identity differs from its original writeback")
        if repo_pair_absence._metadata(online._directory(SOURCE / "native", row) / "result.json") != row:
            raise ValueError("source receiving task receipt differs")
        spec, text, actual = _case(repo, task)
        if {**actual, "repo_id": repo} != meta:
            raise ValueError("public target, base revision or environment changed")
        selection = {"candidate": Selection((card,), render_lessons_prompt((card,), text)),
                     "incumbent": Selection((), "")}
        exposure = {arm: repo_pair._packet_evidence(policies[arm], selection[arm], text) for arm in ARMS}
        if exposure["candidate"] != row["exposure"] or any(
            not _receipt_matches(exposure["candidate"][role], row["roles"][role]) for role in repo_pair.ROLES
        ):
            raise ValueError("source card was not delivered exactly to both original roles")
        checks = row["checks"]
        if (checks is None or checks["target"] is None or checks["repo_id"] != repo or checks["task_id"] != task
                or checks["adapter_sha256"] != runner["repo_checks.py"] or not checks["lifecycle"]
                or not all(value is True for value in checks["lifecycle"].values())
                or checks["commitments"]["supplied_candidate_sha256"] != row["candidate_tree_sha256"]
                or checks["provider_called"] is not False):
            raise ValueError("source evaluator commitments are not verified")
        case_id = f"{repo}/codex/{task}"
        case_rows.append({**meta, "case_id": case_id, "provider": "codex",
                          "source_task_id": card.source_task_id, "card_sha256": card.content_sha256,
                          "base_tree_sha256": row["base_tree_sha256"], "exposure": exposure,
                          "evaluator_commitments_sha256": digest(checks["commitments"])})
        inputs[case_id] = (spec, text, selection, checks)

    if len(case_rows) != 13 or len(inputs) != len(case_rows):
        raise ValueError("exactly the 13 verified original receiving tasks are required")
    seed = "online-card-v-none-v1:" + SOURCE_PINS["native/receipt.json"]
    balanced = sorted(case_rows, key=lambda row: _sha((seed + row["case_id"]).encode()))
    for index, row in enumerate(balanced):
        row["arm_order"] = list(ARMS if index % 2 == 0 else ARMS[::-1])
    plan = {"schema": SCHEMA, "provider": "codex", "model": MODEL_SETTINGS["codex"],
            "source_refs": SOURCE_PINS, "source_pins": _pins(), "source_runner_pins": runner,
            "policies": policies, "policy_sha256s": {arm: digest(policy) for arm, policy in policies.items()},
            "solver_seconds": SOLVER_SECONDS, "evaluation_seconds": TEST_SECONDS,
            "arm_order_seed": seed, "regression_decision_weight": "observation_only",
            "unrepaired_controls": {}, "cases": case_rows}
    return plan, inputs


def _receipt_matches(expected, terminal):
    return (terminal.get("stdin_submitted") is True and terminal.get("completed") is True
            and terminal.get("owned_process_group_absent") is True
            and terminal.get("stdin_sha256") == expected["stdin_sha256"]
            and terminal.get("memory_sha256") == expected["sha256"])


def _parent(root, case):
    return online._directory(root, case)


def run(frozen, plan_sha, output):
    plan, inputs = prepare()
    if plan != frozen:
        raise ValueError("frozen paired inputs differ")
    output = repo_pair._new_output(output)
    _write(output / "request.json", {"schema": SCHEMA, "plan_sha256": plan_sha,
                                    "provider": "codex", "os_pid": os.getpid()})
    observer = repo_pair._helper("credit_role_v3.py")
    deadlines = repo_pair._helper("continue-003.py")
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, _interrupted)
    results, budget = [], []
    status, registered, directory, error = "completed", None, None, None
    try:
        for case in plan["cases"]:
            case_id = case["case_id"]
            spec, question, selected, baseline = inputs[case_id]
            pair = _parent(output, case) / case["repo_id"]
            pair.mkdir(parents=True, exist_ok=False)
            for arm in case["arm_order"]:
                if _pins() != plan["source_pins"]:
                    raise ValueError("source changed during pairing")
                directory = pair / arm
                registered = {"case_id": case_id, "arm": arm}
                print(canonical({**registered, "status": "starting"}), flush=True)
                result = repo_pair._arm(plan, case, spec, question, arm, selected[arm], baseline,
                                        directory, observer.run_role)
                results.append(result)
                stop = selection_trial._unscored_status(result, deadlines)
                if stop == "budget_unknown":
                    budget.append(registered)
                checks = result["checks"] or {}
                print(canonical({**registered, "status": stop or "scored", "target": checks.get("target"),
                                 "regression": checks.get("regression")}), flush=True)
                registered = None
                if stop and stop != "budget_unknown":
                    status = stop
                    break
            if status != "completed":
                break
    except (Exception, SystemExit) as exc:
        status, error = "stopped_execution_exception", type(exc).__name__
        print(canonical({"status": status, "error_type": error, "registration": registered}), flush=True)
    finally:
        for process in tuple(_ACTIVE_PROCESSES):
            _kill_owned(process)
    if directory is None or not (directory / "request.json").is_file():
        registered = None
    path = output / "receipt.json"
    _write(path, {"schema": SCHEMA, "plan_sha256": plan_sha, "provider": "codex", "status": status,
                  "results": results, "budget_unknown": budget, "registered_unclosed_arm": registered,
                  "error_type": error})
    print(canonical({"status": status, "attempted": len(results), "receipt_sha256": _sha(path.read_bytes())}))
    return int(status != "completed")


def close(plan, plan_sha, receipt_path, receipt_sha, exit_code, output):
    from .online_pair_report import write_report

    receipt_path = repo_pair_absence._ordinary_path(receipt_path)
    receipt = repo_pair_absence._metadata(receipt_path, digest=receipt_sha)
    native = receipt_path.parent
    request = repo_pair_absence._metadata(native / "request.json")
    if (receipt["schema"] != SCHEMA or request["schema"] != SCHEMA or plan["schema"] != SCHEMA
            or receipt["plan_sha256"] != plan_sha or request["plan_sha256"] != plan_sha
            or receipt["provider"] != "codex" or request["provider"] != "codex"
            or exit_code != int(receipt["status"] != "completed")):
        raise ValueError("closure receipt differs from the plan or observed controller exit")
    schedule = [(case, arm) for case in plan["cases"] for arm in case["arm_order"]]
    coordinates = [{"case_id": case["case_id"], "arm": arm} for case, arm in schedule]
    results = receipt["results"]
    observed = [{key: row[key] for key in ("case_id", "arm")} for row in results]
    registered = receipt["registered_unclosed_arm"]
    if (observed != coordinates[:len(observed)] or (receipt["status"] == "completed" and observed != coordinates)
            or (registered and (len(observed) >= len(schedule) or registered != coordinates[len(observed)]))):
        raise ValueError("started arms do not match the frozen paired schedule")
    audited = [repo_pair_absence._arm_audit(_parent(native, case), plan, case, arm, result)
               for (case, arm), result in zip(schedule, results)]
    if registered:
        case, arm = schedule[len(observed)]
        audited.append(repo_pair_absence._arm_audit(_parent(native, case), plan, case, arm, None))
    names = [item["name"] for row in audited for item in row["journaled_evaluators"]]
    if len(names) != len(set(names)):
        raise ValueError("duplicate evaluator identity")
    docker = repo_pair_absence._observe_docker(sorted(names))
    verified = (registered is None and receipt["status"] != "stopped_execution_exception"
                and docker["status"] in ("absent", "no_journaled_names")
                and all(role["terminal_reported_group_absent"] for row in audited for role in row["role_terminals"]))
    destination = repo_pair._new_output(output)
    _write(destination / "closure.json", {"plan_sha256": plan_sha, "receipt_sha256": receipt_sha,
           "controller_exit": exit_code, "closure_verified": verified, "audited_arms": audited,
           "docker": docker, "registered_unclosed_arm": registered})
    write_report(destination, plan, {**receipt, "closure_verified": verified})
    return int(not verified)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("plan", "run", "close"))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--plan", type=Path)
    parser.add_argument("--plan-sha256")
    parser.add_argument("--receipt", type=Path)
    parser.add_argument("--receipt-sha256")
    parser.add_argument("--exit-code", type=int)
    args = parser.parse_args()
    if args.action == "plan":
        plan, _ = prepare()
        path = repo_pair._new_output(args.output) / "plan.json"
        _write(path, plan)
        print(canonical({"pairs": len(plan["cases"]), "plan_sha256": _sha(path.read_bytes())}))
        return 0
    if not args.plan or not args.plan_sha256:
        parser.error("run and close require --plan and --plan-sha256")
    plan = repo_pair._read_bound(args.plan, args.plan_sha256)
    if args.action == "run":
        return run(plan, args.plan_sha256, args.output)
    if not args.receipt or not args.receipt_sha256 or args.exit_code is None:
        parser.error("close requires --receipt, --receipt-sha256 and --exit-code")
    return close(plan, args.plan_sha256, args.receipt, args.receipt_sha256, args.exit_code, args.output)


if __name__ == "__main__":
    raise SystemExit(main())
