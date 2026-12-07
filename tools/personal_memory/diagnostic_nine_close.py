"""Close the nine-repository Codex diagnostic rerun after the controller exits."""

from __future__ import annotations

from tools.memory_rule_search import repo_pair, repo_pair_absence, repo_pair_results, selection_trial
from tools.memory_rule_search.loop import canonical
from tools.memory_rule_search.native_eval import _write


_INCUMBENT = "incumbent"
_CANDIDATE = "candidate"
_STATUS = {
    "completed": "已完成",
    "stopped_credit_exhausted": "额度耗尽，已停",
    "stopped_unscored_evidence": "评分证据不足，已停",
    "stopped_execution_exception": "执行异常，已停",
}
_RESULT = {True: "通过", False: "失败", None: "未知"}
_COMPARISON = {"gain": "正向", "reverse": "反向", "tie": "打平",
               "unknown": "未知", "unchanged": "输入相同"}


def _baseline(plan):
    expected = {
        "baseline_plan_sha256": selection_trial.PREVIOUS_PLAN_SHA,
        "baseline_receipt_sha256": selection_trial.PREVIOUS_RECEIPT_SHA,
        "baseline_absence_sha256": selection_trial.PREVIOUS_ABSENCE_SHA,
    }
    if any(plan.get(name) != sha for name, sha in expected.items()):
        raise ValueError("historical comparator differs from the sealed Codex round")
    source = selection_trial.PREVIOUS
    prior_plan = repo_pair_absence._metadata(source / "round-001-plan/plan.json",
                                            digest=expected["baseline_plan_sha256"])
    receipt = repo_pair_absence._metadata(source / "round-001-native/receipt.json",
                                          digest=expected["baseline_receipt_sha256"])
    absence = repo_pair_absence._metadata(source / "round-001-owned-absence.json",
                                          digest=expected["baseline_absence_sha256"])
    if (prior_plan["model"] != plan["model"] or prior_plan["provider"] != plan["provider"]
            or prior_plan["source_runner_pins"] != plan["source_runner_pins"]
            or receipt["status"] != "completed" or receipt["provider"] != plan["provider"]
            or receipt["plan_sha256"] != expected["baseline_plan_sha256"]
            or absence["closure_status"] != "observed" or absence["controller_os_exit"] != 0
            or absence["plan_sha256"] != expected["baseline_plan_sha256"]
            or absence["native_receipt_sha256"] != expected["baseline_receipt_sha256"]):
        raise ValueError("historical comparator closed under different conditions")
    for prior, current in zip(prior_plan["cases"], plan["cases"], strict=True):
        coordinates = ("case_id", "repo_id", "task_id", "provider", "base_tree_sha256",
                       "task_sha256", "public_bundle_sha256")
        if (any(prior.get(name) != current.get(name) for name in coordinates)
                or prior["exposure"][_INCUMBENT] != current["exposure"][_INCUMBENT]):
            raise ValueError("planned comparator differs from the sealed inputs")
    results = [row for row in receipt["results"] if row["arm"] == _INCUMBENT]
    if [row["case_id"] for row in results] != [row["case_id"] for row in plan["cases"]]:
        raise ValueError("missing or out of order historical comparator rows")
    return results


def _scores(arm):
    return f"{_RESULT[arm['target']]}／{_RESULT[arm['regression']]}" if arm["started"] else "未运行"


def _delivery(arm):
    roles = arm["roles"]
    displays = []
    for role in repo_pair.ROLES:
        ids = roles[role]["card_source_ids"]
        displays.append("未证实" if ids is None else ", ".join(f"`{item}`" for item in ids) or "空")
    return "／".join(displays)


def _render(path, summary, closure):
    status = _STATUS[summary["status"]]
    counts = summary["counts"]
    compared = summary["verified_changed_pairs"]
    planned_changes = summary["planned_changed_pairs"]
    rows_closed = closure["closure_status"] == "observed"
    lines = [
        "# Codex 九仓库记忆诊断重跑", "",
        f"新规则计划运行 {summary['planned_pairs']} 道题，实际归档 {summary['attempted_arms']} 个新运行。"
        f"控制器状态为{status}，闭合证据{'通过' if rows_closed else '不足'}。", "",
        f"有 {planned_changes} 道题的计划输入不同，其中 {compared} 道有可比较的 T 和两角色送达记录。"
        f"观察到 {counts['gain']} 个正向、{counts['reverse']} 个反向、{counts['tie']} 个打平和"
        f"{counts['unknown']} 个未知。{counts['unchanged']} 道题的两侧输入相同。", "",
        "旧结果来自此前已闭合的同模型、同题面、同基线运行。两次运行时间不同，差异按描述性结果呈现。"
        "R 独立记录。是否采纳仍以新配对的修复后 T 为准。", "",
        "| 仓库／任务 | 未修复 T／R | 旧卡实际实现／复核 | 旧规则 T／R | 新卡实际实现／复核 | 新规则 T／R | T 比较 |",
        "|---|---|---|---|---|---|---|",
    ]
    unclosed = summary["registered_unclosed_arm"] or {}
    for row in summary["rows"]:
        old, new = (row["arms"][arm] for arm in (_INCUMBENT, _CANDIDATE))
        base = f"{_RESULT[row['baseline_target']]}／{_RESULT[row['baseline_regression']]}"
        new_score = "已登记，未闭合" if unclosed.get("case_id") == row["case_id"] else _scores(new)
        lines.append(f"| {row['repo_id']}／`{row['task_id']}` | {base} | {_delivery(old)} | {_scores(old)} | "
                     f"{_delivery(new)} | {new_score} | {_COMPARISON[row['comparison']]} |")
    lines.extend(["", "空表示角色输入经过校验且为空。未证实表示缺少相应角色的送达证明。", ""])
    with path.open("x", encoding="utf-8") as stream:
        stream.write("\n".join(lines))


def close(plan, plan_sha, receipt_path, receipt_sha, exit_code, output):
    """Bind actual role evidence, query exact owned Docker names, and report the comparison."""
    if (plan.get("provider") != "codex" or type(exit_code) is not int
            or any(type(sha) is not str or not repo_pair_absence.HASH.fullmatch(sha)
                   for sha in (plan_sha, receipt_sha))):
        raise ValueError("frozen Codex plan, exact receipt digest and observed OS exit required")
    receipt_path = repo_pair_absence._ordinary_path(receipt_path)
    if receipt_path.name != "receipt.json":
        raise ValueError("native receipt path required")
    native = receipt_path.parent
    receipt = repo_pair_absence._metadata(receipt_path, digest=receipt_sha)
    request = repo_pair_absence._metadata(native / "request.json")
    if (receipt["schema"] != plan["schema"] or receipt["provider"] != "codex"
            or receipt["plan_sha256"] != plan_sha or request["plan_sha256"] != plan_sha
            or request["provider"] != "codex" or type(request["os_pid"]) is not int
            or request["os_pid"] <= 0):
        raise ValueError("native request or receipt is outside the frozen plan")
    cases = plan["cases"]
    if (tuple(case["repo_id"] for case in cases) != repo_pair_absence.REPOSITORIES
            or any(case["arm_order"] != [_CANDIDATE] or case["provider"] != "codex"
                   or case["case_id"] != f"{case['repo_id']}/codex/{case['task_id']}" for case in cases)):
        raise ValueError("the candidate arm for each registered repository must run exactly once")
    results = receipt["results"]
    expected = [(case["case_id"], _CANDIDATE) for case in cases]
    actual = [(row["case_id"], row["arm"]) for row in results]
    status = receipt["status"]
    unclosed = receipt["registered_unclosed_arm"]
    if (actual != expected[:len(actual)] or status not in _STATUS
            or (status == "completed" and actual != expected)
            or (unclosed is not None and (status != "stopped_execution_exception"
                or len(results) == len(cases)
                or (unclosed["case_id"], unclosed["arm"]) != expected[len(results)]))):
        raise ValueError("observed starts or terminal status differ from the frozen schedule")

    baseline = _baseline(plan)
    audited = [repo_pair_absence._arm_audit(native, plan, case, _CANDIDATE, result)
               for case, result in zip(cases, results)]
    if unclosed is not None:
        audited.append(repo_pair_absence._arm_audit(native, plan, cases[len(results)], _CANDIDATE, None))
    names = [row["name"] for arm in audited for row in arm["journaled_evaluators"]]
    if len(names) != len(set(names)):
        raise ValueError("duplicate evaluator container identity")
    roles = [row for arm in audited for row in arm["role_terminals"]]
    docker = repo_pair_absence._observe_docker(sorted(names))
    groups_absent = all(role["terminal_reported_group_absent"] for role in roles)
    verified = (docker["status"] in ("absent", "no_journaled_names") and groups_absent
                and exit_code == int(status != "completed") and status != "stopped_execution_exception")
    closure = {"schema": "personal-memory/diagnostic-nine-owned-absence/v1",
               "closure_status": "observed" if verified else "incomplete", "native_status": status,
               "plan_sha256": plan_sha, "native_receipt_sha256": receipt_sha,
               "controller_os_exit": exit_code, "controller_pid": request["os_pid"],
               "all_recorded_native_groups_absent": groups_absent,
               "registered_unclosed_arm": unclosed, "audited_arms": audited,
               "journaled_evaluator_names": sorted(names), "docker_exact_name_query": docker}
    summary = repo_pair_results.summarize(cases, plan["unrepaired_controls"], baseline + results, status=status)
    summary.update(decision="historical_comparison_only", attempted_arms=len(results),
                   new_graded_arms=sum(row["arms"][_CANDIDATE]["target"] is not None for row in summary["rows"]),
                   comparator="sealed_earlier_same_model", closure_verified=verified,
                   plan_sha256=plan_sha, native_receipt_sha256=receipt_sha,
                   baseline_receipt_sha256=plan["baseline_receipt_sha256"],
                   budget_unknown=receipt["budget_unknown"], registered_unclosed_arm=unclosed)
    out = repo_pair._new_output(output)
    _write(out / "owned-absence.json", closure)
    _write(out / "summary.json", summary)
    _render(out / "report.zh.md", summary, closure)
    print(canonical({"status": status, "closure_verified": verified,
                     "new_arms": len(results), "counts": summary["counts"]}))
    return int(not verified)
