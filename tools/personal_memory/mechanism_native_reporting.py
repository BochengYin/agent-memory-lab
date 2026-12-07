"""Render the native RSI metadata without invoking the runtime or the provider."""

from __future__ import annotations

import json
import re
from hashlib import sha256
from pathlib import Path

_ARMS = {"none": "N", "incumbent": "I", "candidate": "C"}
_ROLES = {"implementation": "实现", "review": "复核"}
_ROUND = re.compile(r"round-([0-9]{2})\Z")
_EXECUTION = re.compile(r"execution-[0-9]{3}\Z")
_PREPARE = re.compile(r"(?:prepare|refreeze)-[0-9]{3}\Z")
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*\Z")
_HASH = re.compile(r"[a-f0-9]{64}\Z")
_NATIVE_SCHEMA = "personal-memory/native-rsi/v1"
_GOVERNED_SCHEMA = "personal-memory/native-rsi-governed/v1"
_SKIPPED_NO_CONTRAST = "skipped_no_new_packet_contrast"
_REPO_ROOT = Path(__file__).resolve().parents[2]
_MAX_METADATA_BYTES = 16 * 1024 * 1024
_STATES = {
    "completed": "控制器已写完计划中的轮次",
    "candidate_space_exhausted": "控制器已用尽符合条件的候选改动",
    "stopped_credit_exhausted": "确认 Codex 额度耗尽，已停止",
    "stopped_existing_credit_marker": "已有额度停止记录，本次未启动模型",
    "stopped_execution_exception": "执行异常，后续单元暂停",
    "stopped_applicability_execution_or_response": "适用性判断未完成，后续单元暂停",
    "stopped_render_budget_evidence": "卡片超出提交预算，后续单元暂停",
    "stopped_new_packet_comparison_evidence": "新增输入对照缺少可核验凭证，后续单元暂停",
}
_ACTIONS = {"recommend_adopt": "建议采纳", "retain": "保留现行规则", "inconclusive": "证据不足"}


def _metadata(path: Path) -> tuple[dict | None, str | None]:
    if not path.exists() and not path.is_symlink():
        return None, None
    if path.resolve() != path or not path.is_file():
        raise ValueError(f"expected an ordinary metadata file: {path.name}")
    with path.open("rb") as handle:
        raw = handle.read(_MAX_METADATA_BYTES + 1)
    if len(raw) > _MAX_METADATA_BYTES:
        raise ValueError(f"metadata size exceeds the report bound: {path.name}")
    try:
        data = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError):
        # A running controller can expose a new file before finishing its write.
        return None, None
    if type(data) is not dict:
        raise ValueError(f"expected metadata object: {path.name}")
    return data, sha256(raw).hexdigest()


def _directory(path: Path) -> bool:
    if path.is_symlink() or path.resolve() != path:
        raise ValueError(f"expected an ordinary directory: {path.name}")
    return path.is_dir()


def _display(value, *, maximum=600) -> str:
    return str(value).replace("\r", " ").replace("\n", " ").replace("|", "\\|")[:maximum]


def _score(value) -> str:
    return "P" if value is True else "F" if value is False else "U"


def _plan(campaign, request):
    expected = request.get("plan_sha256")
    if not isinstance(expected, str) or not _HASH.fullmatch(expected):
        return {}, None
    for directory in sorted(campaign.iterdir()):
        if _PREPARE.fullmatch(directory.name) and _directory(directory):
            data, pin = _metadata(directory / "plan.json")
            if pin == expected:
                if data.get("schema") != request.get("schema"):
                    raise ValueError("frozen plan and execution registration have different schemas")
                if data.get("schema") == _GOVERNED_SCHEMA:
                    return _governed_plan(campaign, request, data, pin)
                return data, None
    return {}, None


def _governed_plan(campaign, request, outer, outer_pin):
    reference = outer.get("base_plan")
    if not isinstance(reference, dict) or set(reference) != {"path", "sha256"}:
        raise ValueError("governed plan must pin one original native plan")
    raw_path, base_pin = reference["path"], reference["sha256"]
    if (not isinstance(raw_path, str) or not isinstance(base_pin, str)
            or not _HASH.fullmatch(base_pin) or request.get("base_plan_sha256") != base_pin):
        raise ValueError("governed base plan pin differs from its execution registration")
    relative = Path(raw_path)
    if relative.is_absolute() or ".." in relative.parts:
        raise ValueError("governed base plan path must be repository-relative")
    path = _REPO_ROOT / relative
    if path.parent.parent != campaign or not _PREPARE.fullmatch(path.parent.name) or path.name != "plan.json":
        raise ValueError("governed base plan must be a fixed plan in this campaign")
    base, observed_pin = _metadata(path)
    if observed_pin != base_pin or base.get("schema") != _NATIVE_SCHEMA:
        raise ValueError("governed base plan is missing or differs from its native pin")
    prior = outer.get("prior_rounds")
    limit, base_limit = outer.get("round_limit"), base.get("round_limit")
    if (not isinstance(prior, list) or type(limit) is not int or type(base_limit) is not int
            or not 1 <= len(prior) < limit <= base_limit):
        raise ValueError("governed round numbering differs from its original plan")
    protected_count = _protected_proposals(campaign, outer, len(prior))
    prior_proposal_count = len(prior) + protected_count
    if prior_proposal_count >= limit:
        raise ValueError("governed plan has no remaining proposal numbers")
    return {**base, "round_limit": limit}, {
        "prior_round_count": len(prior), "outer_plan_sha256": outer_pin, "base_plan_sha256": base_pin,
        "prior_proposal_count": prior_proposal_count, "protected_count": protected_count,
    }


def _protected_proposals(campaign, outer, prior_round_count):
    protected = outer.get("protected_partials", [])
    if not isinstance(protected, list):
        raise ValueError("governed partial rounds must be a list")
    if not protected:
        return 0
    closure = outer.get("prior_closure")
    if not isinstance(closure, dict) or not isinstance(closure.get("path"), str):
        raise ValueError("governed partial rounds lack their previous execution")
    relative = Path(closure["path"])
    previous = _REPO_ROOT / relative.parent
    if (relative.is_absolute() or ".." in relative.parts or previous.parent != campaign
            or not _EXECUTION.fullmatch(previous.name)):
        raise ValueError("governed partial rounds must belong to the prior campaign execution")
    for number, item in enumerate(protected, start=prior_round_count + 1):
        proposal = item.get("proposal") if isinstance(item, dict) else None
        path = previous / f"round-{number:02d}" / "proposal.json"
        if (not isinstance(proposal, dict) or set(proposal) != {"path", "sha256"}
                or proposal["path"] != str(path.relative_to(_REPO_ROOT))
                or not isinstance(proposal["sha256"], str) or not _HASH.fullmatch(proposal["sha256"])):
            raise ValueError("protected proposal reference differs from the next prior round")
        document, observed_pin = _metadata(path)
        if observed_pin != proposal["sha256"] or document.get("round") != number:
            raise ValueError("protected proposal metadata is missing or differs from its pin")
    return len(protected)


def _cohort(plan):
    cases = {}
    for row in plan.get("cases", []):
        case_id, repo, task = (row[key] for key in ("case_id", "repo_id", "task_id"))
        if not all(isinstance(key, str) and _NAME.fullmatch(key) for key in (repo, task)):
            raise ValueError("invalid repo or task coordinate in frozen metadata")
        if case_id in cases:
            raise ValueError("duplicate case coordinate in frozen metadata")
        cases[case_id] = repo, task
    return cases


def _arm(round_directory, repo, task, arm, case_id):
    directory = round_directory / "cases" / f"{repo}-{task}" / repo / arm
    request, request_pin = _metadata(directory / "request.json")
    if request is None:
        return None
    if request.get("case_id") != case_id or request.get("arm") != arm:
        raise ValueError("arm registration does not match the frozen coordinate")
    audit, _ = _metadata(directory / "independent-audit.json")
    if audit is not None and (audit.get("request_sha256") != request_pin
                              or audit.get("case_id") != case_id or audit.get("arm") != arm):
        raise ValueError("independent arm audit differs from its registration")
    return {"physical_arm": arm, "audit": audit}


def _role_card(arm, role):
    audit = arm["audit"] if arm else None
    if audit is None:
        return "送达未核实"
    observed = audit.get("roles", {}).get(role)
    if observed is None:
        return "无角色回执"
    packet = observed.get("packet")
    if observed.get("stdin_submitted") is not True or not isinstance(packet, dict):
        return "未证实提交"
    sources = {card["memory_id"]: card["source_task_id"] for card in audit.get("selected", [])}
    delivered = packet.get("memory_ids")
    if not isinstance(delivered, list) or any(card not in sources for card in delivered):
        return "来源未核实"
    return "空包" if not delivered else "、".join(_display(sources[card]) for card in delivered)


def _arm_cell(arm, *, logical, unstarted):
    if arm is None:
        return unstarted
    audit = arm["audit"]
    if audit is None:
        return "已登记，评分和送达待核实"
    tag = f"共享 {_ARMS[arm['physical_arm']]} 的同一次求解 · " if arm["physical_arm"] != logical else ""
    state = audit.get("status")
    if state == "scored":
        outcome = f"T {_score(audit.get('target'))} · R {_score(audit.get('regression'))}"
    else:
        cause = {"credit_stop": "额度停止", "budget_unknown": "共享预算耗尽"}.get(state, "评分未知")
        outcome = f"{cause} · T U · R U"
    selected = "、".join(_display(card["source_task_id"]) for card in audit.get("selected", [])) or "无"
    roles = " · ".join(f"{label} {_role_card(arm, role)}" for role, label in _ROLES.items())
    return f"{tag}{outcome} · 选卡 {selected} · {roles}"


def _summary_stats(summary):
    if not isinstance(summary, dict) or not isinstance(summary.get("target"), dict):
        return "没有已核验的不同输入配对。"
    target = summary["target"]
    totals = {key: target.get(key) for key in ("gain", "reverse", "tie", "unknown")}
    if any(type(value) is not int or value < 0 for value in totals.values()):
        return "配对计数待核验。"
    if not sum(totals.values()):
        return "没有已核验的不同输入配对。"
    return (f"增益 {totals['gain']}，反转 {totals['reverse']}，打平 {totals['tie']}，"
            f"未知 {totals['unknown']}。")


def _value(policy, setting):
    value = policy.get(setting, policy.get("recall", {}).get(setting))
    return "开启" if value is True else "关闭" if value is False else _display(value)


def _collect_rounds(execution, plan, terminal, prior_proposal_count):
    collected = []
    cases = _cohort(plan)
    terminal_rows = {row["round"]: row for row in (terminal or {}).get("closed_rounds", [])}
    for folder in sorted(execution.iterdir()):
        match = _ROUND.fullmatch(folder.name)
        if not match or not _directory(folder):
            continue
        number = int(match[1])
        proposal, _ = _metadata(folder / "proposal.json")
        closed, _ = _metadata(folder / "closed.json")
        round_plan, _ = _metadata(folder / "plan.json")
        if proposal is None:
            continue
        if (number != prior_proposal_count + len(collected) + 1 or proposal.get("round") != number
                or (closed and closed.get("round") != number)):
            raise ValueError("round metadata differs from its registered coordinate")
        if terminal is not None and closed != terminal_rows.get(number):
            raise ValueError("round close and controller close disagree")
        roster = _cohort(round_plan or {}) or cases
        close_by_case = {row["case_id"]: row for row in (closed or {}).get("results", [])}
        data = []
        for case_id, (repo, task) in roster.items():
            physical = {arm: run for arm in _ARMS
                        if (run := _arm(folder, repo, task, arm, case_id)) is not None}
            case_result = close_by_case.get(case_id, {})
            actual = dict(physical)
            by_run = {value["audit"]["run_id"]: value for value in physical.values()
                      if value["audit"] and isinstance(value["audit"].get("run_id"), str)}
            for arm, run_id in case_result.get("logical_to_actual_run", {}).items():
                if arm not in _ARMS or run_id not in by_run:
                    raise ValueError("logical alias lacks a matching independent physical arm")
                actual[arm] = by_run[run_id]
                audit = actual[arm]["audit"]
                if (audit["target"] != case_result["targets"][arm]
                        or audit["regression"] != case_result["regression"][arm]
                        or audit["selected"] != case_result["selected"][arm]):
                    raise ValueError("logical outcome differs from its independent physical arm")
            data.append({"case_id": case_id, "run": actual, "attempts": len(physical),
                         "audits": len(by_run), "case_status": case_result.get("status")})
        collected.append((number, proposal, closed, data))
    if terminal is not None and set(terminal_rows) != {row[0] for row in collected if row[2]}:
        raise ValueError("controller close refers to a missing round close")
    return collected


def _run_closure(lines, terminal, closed_pin, request, final_closure):
    if terminal is None:
        lines.append("**尚无控制器终止文件。以下为当前可见记录。**")
        return
    state = terminal.get("status", "unknown")
    description = _STATES.get(state, _display(state))
    evidence = final_closure or {}
    exit_code = evidence.get("controller_os_exit")
    pid = request.get("os_pid")
    verified = (type(exit_code) is int and type(pid) is int
                and evidence.get("controller_pid") == pid and evidence.get("closed_sha256") == closed_pin
                and evidence.get("independent_pid_query_empty") is True
                and evidence.get("owned_absence_verified") is True)
    if not verified:
        lines.append(f"**{description}。** 外部 OS 退出与独立清理凭证待核验。")
        return
    count = evidence.get("exact_owned_container_count")
    containers = (f"，{count} 个精确登记容器均已查询为空"
                  if type(count) is int and count >= 0 else "，已核实登记资源清理")
    lines.append(f"**{description}。** 已核实控制器 PID {pid} 的 OS 退出码 {exit_code}，"
                 f"独立 PID 查询为空{containers}。")


def build_report(campaign: Path, execution_name: str, *, final_closure: dict | None = None) -> str:
    """Summarize only fixed public metadata. A controller receipt cannot prove its OS closure."""
    if not isinstance(execution_name, str) or not _EXECUTION.fullmatch(execution_name):
        raise ValueError("execution_name must be an exact execution-NNN directory name")
    campaign = Path(campaign).resolve(strict=True)
    execution = campaign / execution_name
    if not _directory(execution):
        raise ValueError("execution directory does not exist")
    request, _ = _metadata(execution / "request.json")
    terminal, closed_pin = _metadata(execution / "closed.json")
    progress, _ = _metadata(execution / "progress.json")
    if request is None:
        raise ValueError("execution registration has not been written")
    if terminal is not None and terminal.get("plan_sha256", request.get("plan_sha256")) != request.get("plan_sha256"):
        raise ValueError("controller close refers to another plan")
    plan, governed = _plan(campaign, request)
    if request.get("schema") == _GOVERNED_SCHEMA and governed is None:
        raise ValueError("cannot find the governed plan pinned in the execution registration")
    prior_round_count = (governed or {}).get("prior_round_count", 0)
    prior_proposal_count = (governed or {}).get("prior_proposal_count", 0)
    if governed and terminal is not None:
        if (terminal.get("prior_round_count") != prior_round_count
                or terminal.get("prior_proposal_count", prior_round_count) != prior_proposal_count):
            raise ValueError("controller close and governed plan disagree about earlier rounds")
    rounds = _collect_rounds(execution, plan, terminal, prior_proposal_count)
    lines = ["# Codex 真实仓库记忆 RSI 报告", ""]
    _run_closure(lines, terminal, closed_pin, request, final_closure)
    coded = sum(any(case["attempts"] for case in row[3]) for row in rounds)
    coded_closed = sum(bool(row[2] and row[2].get("coding_launched")) for row in rounds)
    count = sum(case["attempts"] for row in rounds for case in row[3])
    audits = sum(case["audits"] for row in rounds for case in row[3])
    closed = sum(bool(row[2]) for row in rounds)
    if governed:
        protected = governed["protected_count"]
        protected_note = f"另有 {protected} 轮中止，保留为未评分 UNKNOWN。" if protected else ""
        lines += [f"此前执行段已闭合 {prior_round_count} 轮。{protected_note}"
                  f"本执行段从第 {prior_proposal_count + 1} 轮起。以下计数只包括本段。", ""]
    lines += [f"本执行段共提出 {len(rounds)} 轮，其中 {coded} 轮已登记求解，{coded_closed} 轮有求解且写出轮闭合。"
              f" 共见 {count} 个独立求解登记、{audits} 个独立单臂审计、{closed} 个轮闭合文件。", ""]
    if terminal and terminal.get("production_promoted") is False:
        lines += ["候选规则的采纳只影响本次研究。生产规则未更新。", ""]
    if terminal is None and progress:
        phase, case_id = progress.get("phase"), progress.get("case_id")
        lines += [f"最近登记的阶段为 `{_display(phase)}`"
                  + (f"，题目为 `{_display(case_id)}`。" if case_id else "。"), ""]
    for number, proposal, summary, cases in rounds:
        setting = proposal.get("setting")
        before = _value(proposal.get("incumbent", {}), setting)
        after = _value(proposal.get("candidate", {}), setting)
        lines += [f"## 第 {number} 轮", "",
                  f"`{_display(setting)}` 从 {before} 改为 {after}。{_display(proposal.get('reason', ''))}", ""]
        if summary is None:
            lines += ["本轮缺少闭合文件。只展示现有登记和独立单臂回执，配对收益与采纳状态待定。", ""]
        elif summary.get("status") == _SKIPPED_NO_CONTRAST:
            lines += ["本轮没有新增的输入对照，因此未再次求解。没有本轮 T/R 测量，配对增益与反转无从计算。现行规则保留。", ""]
        else:
            rule, memory = summary.get("rule_comparison"), summary.get("memory_vs_none")
            decision = _ACTIONS.get((rule or {}).get("decision"), "采纳状态待核验")
            lines += [f"- **规则 C 对 I**。{_summary_stats(rule)} {decision}。",
                      f"- **记忆 C 对 N**。{_summary_stats(memory)}", ""]
        if cases:
            lines += ["| 后题 | N 无卡 | I 现行规则 | C 候选规则 |", "| --- | --- | --- | --- |"]
            for case in cases:
                unstarted = {
                    "not_started_empty_in_all_arms": "三组为空包，按计划未启动",
                    _SKIPPED_NO_CONTRAST: "无新增输入对照，未再次求解",
                }.get(case["case_status"], "未见独立启动登记")
                cells = [_arm_cell(case["run"].get(arm), logical=arm, unstarted=unstarted) for arm in _ARMS]
                lines.append("| " + " | ".join([_display(case["case_id"]), *cells]) + " |")
            lines.append("")
    lines += ["## 方法与口径", ""]
    if governed:
        lines += [f"- 本执行段计划 SHA-256 `{governed['outer_plan_sha256']}`。",
                  f"- 原任务、预算与卡库来自计划 SHA-256 `{governed['base_plan_sha256']}`。",
                  "- 本段分别检查 C 对 I、C 对 N 是否出现此前未对比过的输入。同一道题可只为其中一项对照新增证据。"]
    if plan:
        model = plan.get("model", {})
        bank = [f"{_display(row['case_id'])} {len(plan.get('card_provenance', {}).get(row['case_id'], {}).get('original_earlier_bank', []))} 张"
                for row in plan.get("cases", [])]
        packet = plan.get("packet_policy", {})
        lines += [f"- Codex `{_display(model.get('model'))}`，effort `{_display(model.get('effort'))}`。"
                  f"每次求解的实现和新复核共用 {_display(plan.get('solver_seconds'))} 秒。"
                  f"本地正式评估限时 {_display(plan.get('evaluation_seconds'))} 秒。"
                  f"冻结计划最多 {_display(plan.get('round_limit'))} 轮，单个角色输入最多 {_display(packet.get('max_cards'))} 张卡。"]
        lines.append("- 适用性判断在求解之外单独计时。本轮比较冻结的原卡投递规则，两组保留相同的求解预算。")
        if bank:
            lines.append("- 原卡库在首次配对前已核实，按历史同仓库 Codex 写回顺序冻结。" + "、".join(bank) + "。")
        if plan.get("transport_correction", {}).get("coding_started_in_prior_attempt") == 0:
            lines.append("- 本执行段继承同一批本机未修复基线。先前的传输修正段没有启动求解。")
    else:
        lines.append("- 当前未找到与执行登记哈希一致的冻结输入计划，模型、预算和原卡库规模待核验。")
    lines += [
        "- P 表示通过，F 表示失败，U 表示未知。表中 T 是修复后的目标测试，R 是独立观察的回归测试。"
        "下一轮采用候选规则需要 C 对 I 的不同输入配对出现 T 增益、无反转，且纳入的 T 已知。",
        "- C 对 N 检验收到原卡的差异。两组复用同一求解时只计一个物理运行。相同输入、未运行以及未闭合的单元缺少可汇总的不同输入配对。",
        "- 送达来自每个角色的提交回执。卡是否参与实际推理目前没有测量。研究者查看过公共题面和原卡，因此完全盲测为否。"
        "结果描述这批已查看题目与有限规则，跨仓库一般性仍需新样本。",
    ]
    return "\n".join(lines) + "\n"
