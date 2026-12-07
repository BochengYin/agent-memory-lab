"""Run only the applicable memory arm on the previously authorized Codex tasks."""

from __future__ import annotations

import argparse
import os
import signal
from pathlib import Path

from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import render_lessons_prompt

from tools.memory_rule_search import repo_matrix_history as history
from tools.memory_rule_search import repo_pair, repo_pair_absence, selection_trial
from tools.memory_rule_search.loop import canonical, digest
from tools.memory_rule_search.native_eval import _ACTIVE_PROCESSES, _interrupted, _kill_owned, _sha, _write
from tools.memory_rule_search.policy import Selection
from tools.memory_rule_search.repo_matrix_solvers import MODEL_SETTINGS

from .retrieval import Evidence, TaskContext, recall, retrieve
from .v2 import from_card

SCHEMA = "memory-rule-search.personal-memory-nine-repo-single-arm/v1"
ARM = "memory"
REVIEW = {
    "xarray": ("exp-6461", "Coordinate attributes should be preserved.",
               "The earlier where contract distinguishes the data variable and coordinate attributes.",
               "Check both attribute sources when where uses keep_attrs=True."),
    "pandas": ("large-test-info", "numbers given to the groups match the order in which the groups",
               "The earlier GroupBy contract keeps resolved group codes in iteration order.",
               "Check ngroup numbering and the treatment of unobserved categories in size."),
    "sympy": ("exp-19487", "I would expect the result to be just `x`.",
              "The sign and absolute-value invariant applies to the same composition.",
              "Check the simplification for positive and negative real values and zero."),
    "sphinx": (None, "the links lead to a 404 page.",
               "The approved autodoc type identity card does not govern relative SVG link bases.", None),
    "pytest": (None, "is only about xfail and should not affect this at all.",
               "The approved teardown and condition-cache cards do not govern skip reporting locations.", None),
    "pylint": (None, "The calculated number should never be 0.",
               "The approved CLI arguments cards do not govern CPU quota to worker conversion.", None),
    "scikit-learn": (None, "could not broadcast input array from shape (20,1) into shape (20,)",
                     "Retaining pandas metadata during feature selection does not govern this ndarray assignment.", None),
    "matplotlib": (None, "have NaNs at the extremities, no bar is displayed.",
                   "The approved BoundaryNorm cursor lesson does not govern bar coordinates.", None),
    "astropy": (None, "Specifically the order of the division seems to be jumbled.",
                "The RST header and QDP case lessons do not govern CDS composite unit division.", None),
}


def _pins() -> dict:
    return {**selection_trial._pins(), **{
        name: _sha(Path(__file__).with_name(name).read_bytes())
        for name in ("nine_repo_rerun.py", "retrieval.py", "store.py", "v2.py")
    }}


def _historical_controls() -> dict:
    snapshot = history._Snapshot()
    old = snapshot.document(history.OLD_REPORT)["providers"]["codex"]["repositories"]
    rows = {}
    for group in old:
        for row in group["rows"]:
            if row["arm"] == "none":
                valid = row["formal_evidence_valid"] is True
                rows[(group["repo_id"], row["task_id"])] = {
                    "target": row["raw_target_pass"] if valid else None,
                    "regression": row["raw_regression_pass"] if valid else None,
                    "evidence": "sealed-original-cohort",
                }
    normalized = snapshot.document(history._history.FINAL + "audit-evidence.json")["normalized_evidence"]
    for row in normalized["old_records"] + normalized["new_records"]:
        task = row["assignment"]
        if task["arm"] == "none" and task["provider"] == "codex":
            key = task["repo_id"], task["task_id"]
            if key in rows:
                raise ValueError("duplicate historical no-memory control")
            valid = row["formal_evidence_valid"] is True
            rows[key] = {"target": row["target_pass"] if valid else None,
                         "regression": row["regression_pass"] if valid else None,
                         "evidence": "sealed-followup-cohort"}
    snapshot.reader.unchanged()
    return rows


def _choose(case):
    original = case.original
    question = case.question
    repo = original["repo_id"]
    source, quote, reason, action = REVIEW[repo]
    start = question.index(quote)
    if len(question.encode("utf-8")) <= 16_384:
        objective, excerpts, evidence_id = question, (), "task"
    else:
        objective = "\n".join(question.splitlines()[:6])
        end = start + len(quote)
        excerpts = (Evidence("public-issue", "documentation", original["task_id"],
                             question[max(0, start - 480):end + 480]),)
        evidence_id = "public-issue"
    context = TaskContext(repo, original["task_id"], original["repository_revision"], objective, excerpts)
    pairs = [(card, from_card(card, repo, "repository")) for card in case.bank
             if card.content_sha256 in case.approved]
    request = recall((record for _, record in pairs), context)
    assessment = {"request_sha256": request.request_sha256, "decisions": [
        {"memory_id": item.record.memory_id,
         "verdict": "applicable" if item.record.source.task_id == source else "not_applicable",
         "reason": reason if not source or item.record.source.task_id == source
         else "This candidate does not constrain the current behavior.",
         "action": action if item.record.source.task_id == source else None,
         "evidence": [{"evidence_id": evidence_id, "quote": quote}]}
        for item in request.candidates
    ]}
    result = retrieve(request, assessment)
    winners = {row["memory_id"] for row in result["selected"]}
    chosen = [card for card, record in pairs if record.memory_id in winners]
    if [card.source_task_id for card in chosen] != ([source] if source else []):
        raise ValueError("approved review and applicability-gated delivery disagree")
    return chosen, {"source": source, "reason": reason, "quote": quote, "action": action,
                    "requested_assessments": assessment, "gate": result["audit"]}


def prepare():
    context = selection_trial.scope()
    policy = context.initial_rule
    controls = _historical_controls()
    plan = {"schema": SCHEMA, "provider": "codex", "model": MODEL_SETTINGS["codex"],
            "historical_model": "gpt-6.1-sol", "source_pins": _pins(),
            "source_runner_pins": context.source_runner_pins,
            "policies": {ARM: policy}, "policy_sha256s": {ARM: digest(policy)},
            "controls_sha256": repo_pair.CONTROLS_SHA,
            "source_plan_sha256": repo_pair.SOURCE_PLAN_SHA,
            "cases": []}
    inputs = {}
    for case in context.cases:
        original = case.original
        repo, task, case_id = (original[key] for key in ("repo_id", "task_id", "case_id"))
        chosen, review = _choose(case)
        row = {"case_id": case_id, "repo_id": repo, "task_id": task, "provider": "codex",
               "task_sha256": original["task_sha256"], "base_tree_sha256": context.bases[case_id]["base_tree_sha256"],
               "public_bundle_sha256": original["public_bundle_sha256"], "historical_no_memory": controls[(repo, task)],
               "review": review, "arm_order": [], "exposure": {}}
        if chosen:
            body = render_lessons_prompt(tuple(chosen), case.question)
            if len(context.encode(body)) > policy["proxy_token_budget"]:
                raise ValueError("the applicable original card exceeds the frozen delivery budget")
            selected = Selection(cards=tuple(chosen), body=body)
            row["arm_order"] = [ARM]
            row["exposure"] = {ARM: repo_pair._packet_evidence(policy, selected, case.question)}
            inputs[case_id] = (case, selected)
        plan["cases"].append(row)
    return plan, inputs, context.bases


def _check_sources(plan):
    if plan["source_pins"] != _pins():
        raise ValueError("memory-only runner source differs")
    repo_pair._plan(repo_pair.HISTORY / "plan-002/plan.json", repo_pair.SOURCE_PLAN_SHA)


def run(frozen, plan_sha, destination):
    plan, inputs, bases = prepare()
    if plan != frozen:
        raise ValueError("fixed tasks, applicability decisions or scope changed")
    output = repo_pair._new_output(destination)
    _write(output / "request.json", {"plan_sha256": plan_sha, "provider": "codex", "os_pid": os.getpid()})
    observer = repo_pair._helper("credit_role_v3.py")
    deadlines = repo_pair._helper("continue-003.py")
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, _interrupted)
    status, error, registered, directory = "completed", None, None, None
    results, budget = [], []
    try:
        for row in plan["cases"]:
            if row["arm_order"] != [ARM]:
                continue
            _check_sources(plan)
            case_id = row["case_id"]
            case, selection = inputs[case_id]
            parent = output / row["repo_id"]
            parent.mkdir()
            directory = parent / ARM
            registered = {"case_id": case_id, "arm": ARM}
            result = repo_pair._arm(plan, row, case.spec, case.question, ARM, selection,
                                    bases[case_id]["checks"], directory, observer.run_role)
            results.append(result)
            stop = selection_trial._unscored_status(result, deadlines)
            if stop == "budget_unknown":
                budget.append(registered)
            registered = None
            print(canonical({"case_id": case_id, "status": stop or "scored"}), flush=True)
            if stop and stop != "budget_unknown":
                status = stop
                break
            _check_sources(plan)
    except (Exception, SystemExit) as exc:
        status, error = "stopped_execution_exception", type(exc).__name__
    finally:
        for process in tuple(_ACTIVE_PROCESSES):
            _kill_owned(process)
    if directory is None or not (directory / "request.json").is_file():
        registered = None
    receipt = {"schema": SCHEMA, "plan_sha256": plan_sha, "status": status, "provider": "codex",
               "results": results, "budget_unknown": budget, "registered_unclosed_arm": registered,
               "error_type": error}
    _write(output / "receipt.json", receipt)
    print(canonical({"status": status, "attempted": len(results),
                     "receipt_sha256": _sha((output / "receipt.json").read_bytes())}))
    return int(status != "completed")


def close(plan, plan_sha, receipt_path, receipt_sha, exit_code, destination):
    _check_sources(plan)
    receipt = repo_pair._read_bound(receipt_path, receipt_sha)
    native = receipt_path.parent
    request = repo_pair._read_bound(native / "request.json", _sha((native / "request.json").read_bytes()))
    if (receipt["schema"] != SCHEMA or receipt["plan_sha256"] != plan_sha
            or request["plan_sha256"] != plan_sha or receipt["provider"] != request["provider"]
            or request["provider"] != "codex"):
        raise ValueError("native execution does not match the frozen request")
    cases = [row for row in plan["cases"] if row["arm_order"] == [ARM]]
    results = receipt["results"]
    expected = [(row["case_id"], ARM) for row in cases]
    actual = [(row["case_id"], row["arm"]) for row in results]
    registered = receipt["registered_unclosed_arm"]
    if (actual != expected[:len(actual)] or (receipt["status"] == "completed" and actual != expected)
            or (registered and (len(actual) == len(expected)
                or (registered["case_id"], registered["arm"]) != expected[len(actual)]))):
        raise ValueError("actual starts differ from the eligible memory-only schedule")
    audited = [repo_pair_absence._arm_audit(native, plan, case, ARM, result)
               for case, result in zip(cases, results)]
    if registered:
        audited.append(repo_pair_absence._arm_audit(native, plan, cases[len(results)], ARM, None))
    roles = [row for arm in audited for row in arm["role_terminals"]]
    names = [row["name"] for arm in audited for row in arm["journaled_evaluators"]]
    if len(names) != len(set(names)):
        raise ValueError("duplicate evaluator container identity")
    docker = repo_pair_absence._observe_docker(sorted(names))
    verified = (docker["status"] in ("absent", "no_journaled_names")
                and all(row["terminal_reported_group_absent"] for row in roles)
                and exit_code == int(receipt["status"] != "completed")
                and receipt["status"] != "stopped_execution_exception")
    output = repo_pair._new_output(destination)
    _write(output / "owned-absence.json", {
        "status": "observed" if verified else "incomplete", "plan_sha256": plan_sha,
        "native_receipt_sha256": receipt_sha, "controller_os_exit": exit_code,
        "native_status": receipt["status"], "journaled_evaluators": sorted(names),
        "docker_exact_name_query": docker, "audited_arms": audited,
    })
    _write_report(output, plan, receipt, verified)
    print(canonical({"verified": verified, "status": receipt["status"], "evaluators": len(names)}))
    return int(not verified)


def _write_report(output, plan, receipt, verified):
    outcomes = {True: "通过", False: "失败", None: "未知"}
    indexed = {row["case_id"]: row for row in receipt["results"]}
    registered = receipt["registered_unclosed_arm"] or {}
    lines = ["# Codex 九库适用性筛选重跑", "",
             f"闭合状态为 {'已验证' if verified else '证据不足'}。本次只运行有适用卡的组。", "",
             "历史无卡组使用 `gpt-6.1-sol`，本次使用 `gpt-6.2-sol / medium`。旧成绩供描述性参考。",
             "",
             "| 仓库／任务 | 预检卡片 | 实现／复核实际送达 | 新记忆 T／R | 历史无卡 T／R |",
             "|---|---|---|---|---|"]
    for case in plan["cases"]:
        result = indexed.get(case["case_id"])
        source = case["review"]["source"]
        old = case["historical_no_memory"]
        if result:
            checks = result["checks"] or {}
            done = {row["role"]: row for row in result["roles"]}
            expected = case["exposure"][ARM]
            delivered = [source if role in done and done[role]["stdin_submitted"] is True
                         and done[role]["stdin_sha256"] == expected[role]["stdin_sha256"]
                         and done[role]["memory_sha256"] == expected[role]["sha256"] else "未证实"
                         for role in repo_pair.ROLES]
            delivery = "／".join(delivered)
            score = "／".join(outcomes[checks.get(key)] for key in ("target", "regression"))
        else:
            delivery = "未闭合" if registered.get("case_id") == case["case_id"] else "未运行"
            score = "弃权" if not source else "未知"
        prior = "／".join(outcomes[old[key]] for key in ("target", "regression"))
        lines.append(f"| {case['repo_id']}／`{case['task_id']}` | {source or '无适用卡'} | "
                     f"{delivery} | {score} | {prior} |")
    lines.extend(["", "适用性由独立角色根据公开题面和既有卡判断。本地校验引用和原卡身份。", ""])
    with (output / "report.zh.md").open("x", encoding="utf-8") as stream:
        stream.write("\n".join(lines))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("plan", "run", "close"))
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--plan", type=Path)
    parser.add_argument("--plan-sha256")
    parser.add_argument("--receipt", type=Path)
    parser.add_argument("--receipt-sha256")
    parser.add_argument("--exit-code", type=int)
    args = parser.parse_args()
    if args.action == "plan":
        plan, inputs, _ = prepare()
        path = repo_pair._new_output(args.output) / "plan.json"
        _write(path, plan)
        print(canonical({"eligible": sorted(inputs), "plan_sha256": _sha(path.read_bytes())}))
        return 0
    if args.plan is None or args.plan_sha256 is None:
        parser.error("run and close require --plan and --plan-sha256")
    frozen = repo_pair._read_bound(args.plan, args.plan_sha256)
    if args.action == "run":
        return run(frozen, args.plan_sha256, args.output)
    if args.receipt is None or args.receipt_sha256 is None or args.exit_code is None:
        parser.error("close requires --receipt, --receipt-sha256 and --exit-code")
    return close(frozen, args.plan_sha256, args.receipt, args.receipt_sha256,
                 args.exit_code, args.output)


if __name__ == "__main__":
    raise SystemExit(main())
