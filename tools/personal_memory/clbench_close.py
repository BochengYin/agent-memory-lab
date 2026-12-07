"""Independently audit the closed CL Bench run without calling a model or evaluator."""

from __future__ import annotations

import argparse
from collections import Counter
import csv
import hashlib
import json
from pathlib import Path
import re
import subprocess

from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import (
    TransferableLessonMemory, read_transferable_memory_card, render_lessons_prompt,
)
from tools.memory_rule_search.capture_admission import SourceCaptureEvidence
from tools.memory_rule_search.loop import canonical, digest
from tools.memory_rule_search.native_eval import _role_prompt
from tools.memory_rule_search.repo_pair_absence import _metadata, _observe_docker, _ordinary_path
from . import store, v2


RUN_SCHEMA = "personal-memory/clbench-online-pair/v1"
AUDIT_SCHEMA = "personal-memory/clbench-closure-audit/v1"
ROLES = ("implementation", "review")
HASH = re.compile(r"[0-9a-f]{64}\Z")
NAME = re.compile(r"aml-clbench-[0-9a-f]{32}\Z")
TOKEN = re.compile(r"[0-9a-f]{32}\Z")
TASK = re.compile(r"(?:jazzband__tablib|jd__tenacity)-[0-9]+\Z")
ARMS = {"memory", "none"}
REPORT_HEADER = ["仓库", "题目", "有卡 T", "有卡 R", "无卡 T", "无卡 R", "有卡状态", "无卡状态",
                 "有卡各角色实际收到的前题", "无卡各角色实际收到的前题", "配对 T"]
REPORT_OUTCOMES = ("增益", "反转", "打平", "未知")
VERDICTS = {True: "通过", False: "失败", None: "未知"}


def _require(condition, reason):
    if not condition:
        raise ValueError(reason)


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _card_metadata(card):
    return {"source_task_id": card.source_task_id, "source_revision": card.source_revision,
            "memory_id": card.memory_id, "card_sha256": card.content_sha256}


def _schedule(plan, projection, controls):
    _require(plan["schema"] == RUN_SCHEMA and plan["provider"] == "codex"
             and plan["starting_bank"] == "empty_per_repository" and plan["stop_on_credit_exhaustion"] is True
             and plan["regression_metric"] == "observation_only" and plan["target_metric"] == "T",
             "unexpected frozen CL Bench protocol")
    rows = plan["rows"]
    public = projection["public_tasks"]
    ids = [row["instance_id"] for row in rows]
    _require(len(rows) == len(set(ids)) == 19 and ids == [item["instance_id"] for item in public],
             "public and frozen task identities differ")
    eligible = {row["instance_id"] for row in rows if row["status"] == "eligible"}
    control_rows = controls["results"]
    _require(len(eligible) == 18 and set(control_rows) == eligible, "formal controls lack eligible coverage")
    expected, questions = [], {}
    for row, item in zip(rows, public, strict=True):
        task = row["instance_id"]
        _require(TASK.fullmatch(task) and task == f'{row["repo_id"].replace("/", "__")}-{row["task_id"].removeprefix("seq-")}',
                 "invalid CL Bench row identity")
        if task not in eligible:
            _require(task == "jazzband__tablib-540" and not row["arm_order"] and not item.get("problem_statement"),
                     "excluded task gained a solver arm or public prompt")
            continue
        question = item["problem_statement"]
        original = control_rows[task]
        base, ref = original["unmodified"], original["reference"]
        _require(item["base_commit"] == row["repository_revision"] and _sha(question.encode()) == row["task_sha256"]
                 and row["base_tree_sha256"] == original["base_tree_sha256"]
                 and all(x["provider_called"] is False and x["owned_absence_verified"] is True for x in (base, ref))
                 and base["target"] is False and ref["target"] is True,
                 "target question or failed-base/passing-reference control differs")
        arms = row["arm_order"]
        _require(arms == ["memory"] if row["position"] == 1 else len(arms) == 2 and set(arms) == ARMS,
                 "seed or paired treatment differs")
        expected.extend((row, arm) for arm in arms)
        questions[task] = question
    return expected, questions


def _journal(directory, request_file, closure_file, row):
    request = _metadata(directory / request_file, optional=True)
    closure = _metadata(directory / closure_file, optional=True)
    if request is None:
        _require(closure is None, "cleanup has no original container registration")
        return None
    name, token = request["name"], request["token"]
    _require(NAME.fullmatch(name) and TOKEN.fullmatch(token) and request["network"] == "none"
             and request["image_id"] == row["evaluator_image"] and request["instance_id"] == row["instance_id"],
             "container registration lacks exact frozen ownership")
    if closure is not None:
        container_id = closure.get("container_id")
        _require(closure["name"] == name and type(closure["absent"]) is bool
                 and (container_id is None or HASH.fullmatch(container_id)), "container closure differs from request")
    return {"name": name, "instance_id": row["instance_id"], "stage": request_file,
            "terminal_reported_absence": closure.get("absent") if closure is not None else None}


def _native_terminal(terminal, role, model):
    _require(terminal["provider"] == "codex" and terminal["role"] == role
             and all(terminal[key] == model[key] for key in ("model", "effort"))
             and all(type(terminal[key]) is bool for key in ("stdin_submitted", "completed", "owned_process_group_absent"))
             and all(HASH.fullmatch(key) for key in terminal["thread_sha256s"]), "invalid native terminal identity")
    if terminal["completed"]:
        _require(terminal["stdin_submitted"] and terminal["stop_cause"] is None
                 and len(terminal["thread_sha256s"]) == 1, "completed native role lacks a unique submitted session")


def _writeback(result, row, arm, directory, card_ids):
    saved = _ordinary_path(directory / "memory-card.json")
    capture = result.get("capture_role")
    formal = result.get("formal") or {}
    decision = result["writeback"]
    if capture is not None:
        _require(arm == "memory" and formal.get("target") is True and formal.get("regression") is True,
                 "capture did not follow frozen passing T and R")
    if decision is None:
        _require(not saved.exists(), "memory card lacks an admission result")
        return None
    evidence_result = {**result, "writeback": None}
    evidence_result.pop("stop")
    evidence = SourceCaptureEvidence(row["task_id"], result["run_id"], row["repository_revision"],
                                     "first_try_success", True, True, True, True, capture["completed"],
                                     digest(evidence_result))
    _require(capture["owned_process_group_absent"] is True and decision["source_binding_sha256"] == evidence.source_binding_sha256
             and decision["source_evidence_sha256"] == evidence.evidence_sha256,
             "capture is not bound to the source result")
    if decision["status"] == "abstained":
        _require(not saved.exists() and decision["memory_id"] is None and decision["card_sha256"] is None,
                 "abstained capture left a card")
        return None
    _require(decision["status"] == "admitted" and capture["completed"] and capture["stdin_submitted"]
             and capture["response_status"] == "json_object" and decision["raw_sha256"] == capture["response_sha256"]
             and decision["raw_bytes"] == capture["response_bytes"], "card lacks a complete exact capture receipt")
    card = read_transferable_memory_card(directory, saved.name)
    _require(card.memory_id == decision["memory_id"] == evidence.memory_id and card.memory_id not in card_ids
             and card.content_sha256 == decision["card_sha256"] and card.source_task_id == row["task_id"]
             and card.source_revision == row["repository_revision"], "card source or content differs from its admission")
    card_ids.add(card.memory_id)
    return card


def _audit_arm(run, row, arm, result, question, bank, plan, plan_sha, card_ids):
    task = row["instance_id"]
    directory = run / task / arm
    _require(_metadata(directory / "request.json") == {"task": task, "arm": arm, "plan_sha256": plan_sha},
             "arm registration differs from frozen schedule")
    formal = _metadata(directory / "evaluation" / "receipt.json", optional=True)
    journals = [journal for parent, request, closure in (
        (directory, "checkout-request.json", "checkout.json"),
        (directory / "evaluation", "container-request.json", "container-cleanup.json"),
    ) if (journal := _journal(parent, request, closure, row)) is not None]
    terminal_rows = {role: item for role in ROLES
                     if (item := _metadata(directory / f"{role}.json", optional=True)) is not None}
    _require(tuple(terminal_rows) == ROLES[:len(terminal_rows)], "solving roles are out of sequence")
    for role, terminal in terminal_rows.items():
        _native_terminal(terminal, role, plan["model"])
    observation = {"task": task, "arm": arm, "complete": result is not None, "journaled_containers": journals,
                   "submitted": {}, "terminal_count": len(terminal_rows)}
    if result is None:
        return observation, list(terminal_rows.values()), None

    _require(_metadata(directory / "result.json") == result and result["roles"] == terminal_rows
             and result["formal"] == formal and result["run_id"] == f"clbench-{plan_sha[:12]}-{task}-{arm}",
             "arm result differs from independent role or evaluator receipts")
    own_bank = bank if arm == "memory" else []
    by_id = {card.memory_id: card for card in own_bank}
    _require(result["bank_before"] == [_card_metadata(card) for card in own_bank], "starting bank has unregistered content")
    for key in ("ranked", "selected"):
        entries = result.get(key, [])
        _require(len({entry["memory_id"] for entry in entries}) == len(entries)
                 and all(entry["memory_id"] in by_id and entry == _card_metadata(by_id[entry["memory_id"]])
                         for entry in entries), "candidate cards are outside the prior same-repository bank")
    selected = tuple(by_id[entry["memory_id"]] for entry in result["selected"])
    ranked = [entry["memory_id"] for entry in result.get("ranked", [])]
    # The applicability trace identifies projected records. Card receipts retain capture IDs.
    ranked_projection = {v2.from_card(by_id[memory_id], row["repo_id"], "repository").memory_id: memory_id
                         for memory_id in ranked}
    _require(len(ranked_projection) == len(ranked), "ranked cards have ambiguous applicability identities")
    trace = result.get("applicability", [])
    if "applicability" in result:
        _require([entry["memory_id"] for entry in trace] == list(ranked_projection),
                 "applicability trace differs from the projected ranked cards")
    admitted = [ranked_projection[entry["memory_id"]] for entry in trace if entry["status"] == "selected"]
    _require(len(admitted) <= plan["packet_policy"]["max_cards"], "applicability exceeds the delivery limit")
    if result.get("selection_status") == "render_budget_exceeded":
        _require(not selected, "render budget abstention has a selected card")
        admitted = []
    _require(len(selected) <= plan["packet_policy"]["max_cards"] and {card.memory_id for card in selected} <= set(ranked)
             and [card.memory_id for card in selected] == admitted, "delivered selection lacks recorded applicability admission")

    body = render_lessons_prompt(selected, question) if selected else ""
    delivery = plan["packet_policy"]["role_delivery"]
    expected, received = {}, {}
    for role in ROLES:
        message = body if delivery in ("both", role) else ""
        payload = message.encode("utf-8")
        expected[role] = {"sha256": _sha(payload), "bytes": len(payload),
                          "stdin_sha256": _sha(_role_prompt(question, role, message).encode("utf-8")),
                          "card_sha256s": [card.content_sha256 for card in selected] if payload else [],
                          "card_source_ids": [card.source_task_id for card in selected] if payload else []}
        terminal = terminal_rows.get(role)
        if terminal is None:
            continue
        _require(terminal["stdin_sha256"] == expected[role]["stdin_sha256"]
                 and terminal["memory_sha256"] == expected[role]["sha256"], "native input does not match reconstructed packet")
        if terminal["stdin_submitted"]:
            received[role] = expected[role]["card_source_ids"]
    if result.get("exposure") is not None:
        _require(result["base_tree_sha256"] == row["base_tree_sha256"] and result["exposure"] == expected
                 and _metadata(directory / "input.json") == {"base_tree_sha256": row["base_tree_sha256"], "exposure": expected}
                 and journals and journals[0]["stage"] == "checkout-request.json", "submitted input or fresh base commitment differs")
    else:
        _require(not terminal_rows and not selected and not received, "native work lacks a recorded original input")
    _require(result["received"] == received, "reported deliveries do not match native stdin receipts")
    observation["submitted"] = received
    if formal is not None:
        cleanup = _metadata(directory / "evaluation" / "container-cleanup.json")
        _require(formal["instance_id"] == task and formal["mode"] == "candidate" and formal["provider_called"] is False
                 and len(terminal_rows) == 2 and all(t["completed"] for t in terminal_rows.values())
                 and formal["owned_evaluator_cleanup"] == [cleanup]
                 and formal["owned_absence_verified"] == formal["lifecycle"]["exact_owned_absence"] == cleanup["absent"]
                 and all(formal[metric] is None or type(formal[metric]) is bool for metric in ("target", "regression")),
                 "formal score has no corresponding closed provider-free evaluator")
        for metric in ("target", "regression"):
            if formal[metric] is not None:
                counts = formal[f"{metric}_counts"]
                _require(counts["unknown"] == 0 and counts["passed"] + counts["failed"] > 0
                         and formal[metric] is (counts["failed"] == 0), "score differs from formal test counts")

    roles = list(terminal_rows.values())
    if (applicability := result.get("applicability_role")) is not None:
        _require(arm == "memory" and ranked, "applicability ran outside the prior-card arm")
        _native_terminal(applicability, "applicability", plan["model"])
        roles.insert(0, applicability)
    if (capture := result.get("capture_role")) is not None:
        _native_terminal(capture, "capture", plan["model"])
        roles.append(capture)
    return observation, roles, _writeback(result, row, arm, directory, card_ids)


def _audit_reports(plan, receipt, run):
    results = {(result["task"], result["arm"]): result for result in receipt["results"]}
    lines, paired, delivered = [REPORT_HEADER], Counter(), Counter()
    for row in plan["rows"]:
        observations = {}
        for arm in ("memory", "none"):
            result = results.get((row["instance_id"], arm))
            formal = (result or {}).get("formal") or {}
            scored = formal.get("owned_absence_verified") is True and formal.get("provider_called") is False
            target = formal["target"] if scored else None
            regression = formal["regression"] if scored else None
            if result is not None:
                status = "scored" if target is not None else result["stop"] or result.get("solver_status") or "unscored"
            elif row["status"] != "eligible":
                status = row["status"]
            else:
                status = "not_started" if arm in row["arm_order"] else "seed_only"
            observations[arm] = (target, regression, status, (result or {}).get("received", {}))
        mt, mr, ms, mp = observations["memory"]
        nt, nr, ns, np = observations["none"]
        if len(row["arm_order"]) == 2:
            outcome = "未知" if mt is None or nt is None else "打平" if mt == nt else "增益" if mt else "反转"
            paired[outcome] += 1
            if all(mp.get(role) for role in ROLES):
                delivered[outcome] += 1
        else:
            outcome = "种子题" if row["arm_order"] else "未运行"
        lines.append([row["repo_id"], row["instance_id"], *(VERDICTS[x] for x in (mt, mr, nt, nr)),
                      ms, ns, canonical(mp), canonical(np), outcome])
    csv_path, md_path = (_ordinary_path(run / name) for name in ("report.csv", "report.zh.md"))
    with csv_path.open(encoding="utf-8-sig", newline="") as file:
        _require(list(csv.reader(file)) == lines, "CSV does not reproduce the checked task outcomes")
    markdown = md_path.read_text(encoding="utf-8")
    table = [lines[0], ["---"] * len(REPORT_HEADER), *lines[1:]]
    _require([line for line in markdown.splitlines() if line.startswith("| ")]
             == ["| " + " | ".join(row) + " |" for row in table], "Markdown table differs from checked task outcomes")
    for prefix, counter in (("全部计划配对有", paired), ("两角色均实际收到历史卡的子集有", delivered)):
        summary = prefix + "、".join(f"{counter[key]} 对{key}" for key in REPORT_OUTCOMES) + "。"
        _require(summary in markdown.splitlines(), "Markdown pairing summary differs from checked observations")
    _require(f"终止状态 `{receipt['status']}`。" in markdown, "Markdown stop status differs from receipt")
    return {"paired": dict(paired), "both_roles_submitted": dict(delivered),
            "sha256": {path.name: _sha(path.read_bytes()) for path in (csv_path, md_path)}}


def audit(plan_path, plan_sha, public_path, controls_path, receipt_path, receipt_sha, controller_os_exit,
          *, docker_run=subprocess.run):
    _require(HASH.fullmatch(plan_sha) and HASH.fullmatch(receipt_sha) and type(controller_os_exit) is int,
             "exact commitments and externally observed controller OS exit required")
    plan = _metadata(plan_path)
    _require(digest(plan) == plan_sha, "canonical plan commitment differs")
    for source in (v2, store):
        source_path = Path(source.__file__)
        _require(_sha(source_path.read_bytes()) == plan["source_pins"][source_path.name],
                 "applicability identity projection differs from its frozen source")
    projection = _metadata(public_path, digest=plan["public_projection_sha256"])
    controls = _metadata(controls_path, digest=plan["controls_sha256"])
    receipt = _metadata(receipt_path, digest=receipt_sha)
    run = _ordinary_path(receipt_path).parent
    request = _metadata(run / "request.json")
    _require(receipt["schema"] == request["schema"] == RUN_SCHEMA
             and receipt["plan_sha256"] == request["plan_sha256"] == plan_sha
             and type(request["pid"]) is int and request["pid"] > 0, "controller registration or receipt differs")
    schedule, questions = _schedule(plan, projection, controls)
    expected = [{"task": row["instance_id"], "arm": arm} for row, arm in schedule]
    results, status, active = receipt["results"], receipt["status"], receipt["registered_unclosed"]
    actual = [{"task": result["task"], "arm": result["arm"]} for result in results]
    _require(actual == expected[:len(actual)] and (active is None or
             len(actual) < len(expected) and active == expected[len(actual)]), "receipt is outside frozen arm order")
    _require((status == "completed" and active is None and len(actual) == len(expected)) or status.startswith("stopped_"),
             "controller completion does not cover its scheduled work")
    if status != "stopped_execution_exception":
        _require(active is None and all(result["stop"] is None for result in results[:-1])
                 and bool(results) and results[-1]["stop"] == (None if status == "completed" else status),
                 "terminal stop does not match the last registered arm")

    banks: dict[str, list[TransferableLessonMemory]] = {}
    card_ids, all_roles, arms = set(), [], []
    registered_count = len(results) + int(active is not None)
    for index, (row, arm) in enumerate(schedule):
        if index >= registered_count:
            _require(not _ordinary_path(run / row["instance_id"] / arm).exists(), "unexpected later arm work after closure")
            continue
        bank = banks.setdefault(row["repo_id"], [])
        result = results[index] if index < len(results) else None
        observed, terminals, card = _audit_arm(run, row, arm, result, questions[row["instance_id"]],
                                                bank, plan, plan_sha, card_ids)
        arms.append(observed)
        all_roles.extend(terminals)
        if card is not None:
            bank.append(card)
    names = [item["name"] for arm in arms for item in arm["journaled_containers"]]
    _require(len(set(names)) == len(names), "reused container name across registered operations")
    threads = [sha for role in all_roles for sha in role["thread_sha256s"]]
    _require(len(set(threads)) == len(threads), "native thread appears in more than one role")
    if status == "stopped_credit_exhausted":
        _require(any(role["stop_cause"] == "provider_credit_exhausted" and role["credit_observation"] == "confirmed"
                     for role in all_roles), "credit stop lacks native confirmation")
    docker = _observe_docker(sorted(names), run=docker_run)
    reports = _audit_reports(plan, receipt, run)
    os_matches = controller_os_exit == int(status != "completed")
    groups_absent = all(role["owned_process_group_absent"] for role in all_roles)
    local_evaluator_absence = all(item["terminal_reported_absence"] is True for arm in arms for item in arm["journaled_containers"])
    ordinary_close = status != "stopped_execution_exception" and active is None
    closed = (ordinary_close and os_matches and groups_absent and local_evaluator_absence
              and docker["status"] in {"absent", "no_journaled_names"})
    return {"schema": AUDIT_SCHEMA, "closure_status": "verified" if closed else "incomplete",
            "plan_sha256": plan_sha, "native_receipt_sha256": receipt_sha, "controller_pid": request["pid"],
            "controller_os_exit": controller_os_exit, "controller_os_exit_matches_status": os_matches,
            "native_status": status, "registered_unclosed_arm": active,
            "planned_arms": len(schedule), "closed_arms": len(results), "audited_arms": arms,
            "journaled_container_name_count": len(names), "docker_exact_name_query": docker,
            "native_terminal_count": len(all_roles), "native_terminal_reported_absence": groups_absent,
            "fresh_cards_by_repository": {repo: [_card_metadata(card) for card in cards] for repo, cards in banks.items()},
            "reports": reports, "os_exit_evidence_scope": "supplied_by_process_waiter",
            "delivery_evidence_scope": "exact_successfully_submitted_native_stdin_not_semantic_use",
            "resource_evidence_scope": "exact_journaled_container_names_and_native_terminal_process_groups"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("plan", "public", "controls", "receipt", "output"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    parser.add_argument("--plan-sha256", required=True)
    parser.add_argument("--receipt-sha256", required=True)
    parser.add_argument("--controller-os-exit", type=int, required=True)
    args = parser.parse_args()
    output = _ordinary_path(args.output)
    _require(not output.exists(), "closure audit output already exists")
    audit_result = audit(args.plan, args.plan_sha256, args.public, args.controls, args.receipt,
                         args.receipt_sha256, args.controller_os_exit)
    with output.open("x", encoding="utf-8") as handle:
        json.dump(audit_result, handle, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)
        handle.write("\n")
    print(canonical({"closure_status": audit_result["closure_status"], "native_status": audit_result["native_status"],
                     "closed_arms": audit_result["closed_arms"], "audit_sha256": _sha(output.read_bytes())}))
    return int(audit_result["closure_status"] != "verified")


if __name__ == "__main__":
    raise SystemExit(main())
