"""Run the fixed CL Bench sequence with Codex and freshly written lesson cards."""

from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import csv
from dataclasses import asdict
import json
import os
from pathlib import Path
import re
import signal
from tempfile import TemporaryDirectory
import time

from tools.memory_rule_search import repo_pair, selection_trial
from tools.memory_rule_search.loop import canonical, digest
from tools.memory_rule_search.native_eval import _ACTIVE_PROCESSES, _interrupted, _kill_owned, _sha, _write
from tools.memory_rule_search.policy import Selection
from tools.memory_rule_search.repo_eval import REVIEW_RESERVE_SECONDS, SOLVER_SECONDS, _codec
from tools.memory_rule_search.repo_matrix_solvers import MODEL_SETTINGS

from . import clbench_checks as checks
from . import nine_repo_sequence as online
from .sequence_roles import AUX_SECONDS


SCHEMA = "personal-memory/clbench-online-pair/v1"
INSTANCES = {
    "jazzband/tablib": (534, 540, 547, 579, 584, 594, 595, 596, 613),
    "jd/tenacity": (597, 603, 604, 606, 609, 610, 611, 614, 615, 628),
}
EXCLUDED = "jazzband__tablib-540"
ENVIRONMENT_OVERRIDES = {"jazzband__tablib-534", "jazzband__tablib-547"}
DATASET_SHA = "1c52e4104140d5a3539af68d4b34e16ea71c2d9a5fb1743aca18d58a8f30b533"
SCHEDULE_SHA = "1bb8047f43b08a3d07435f3e0feb040854d8d3074044de3fc791e84f22f9e5e0"
IMAGE_ID = re.compile(r"sha256:[a-f0-9]{64}\Z")


def _public_question(source):
    original = source["problem_statement"]
    selectors = tuple(node for partition in ("FAIL_TO_PASS", "PASS_TO_PASS") for node in source[partition]
                      if node in original)
    return "".join(line for line in original.splitlines(keepends=True)
                   if not any(selector in line for selector in selectors))


def _pins():
    return {**online._pins(), **{
        path.name: _sha(path.read_bytes()) for path in (Path(__file__), Path(checks.__file__))
    }}


def _prepare(dataset, projection, images, preflight):
    public_bytes = projection.read_bytes()
    public = json.loads(public_bytes)
    if (public["dataset_sha256"] != DATASET_SHA or public["schedule_sha256"] != SCHEDULE_SHA
            or not set(INSTANCES) <= set(images) <= set(INSTANCES) | ENVIRONMENT_OVERRIDES
            or any(not IMAGE_ID.fullmatch(x) for x in images.values())):
        raise ValueError("data, schedule, or image commitments differ")
    private = checks.load_dataset(dataset)
    ordered = [f"{repo.replace('/', '__')}-{number}" for repo, numbers in INSTANCES.items()
               for number in numbers]
    if set(private) != set(ordered) - {EXCLUDED}:
        raise ValueError("evaluator dataset contains a missing or out-of-scope task")
    if [item["instance_id"] for item in public["public_tasks"]] != ordered:
        raise ValueError("public task order differs from the registered sequence")

    rows, questions = [], {}
    for item in public["public_tasks"]:
        task = item["instance_id"]
        repo = next(repo for repo in INSTANCES if task.startswith(repo.replace("/", "__") + "-"))
        number = int(task.rsplit("-", 1)[1])
        position = INSTANCES[repo].index(number) + 1
        row = {"instance_id": task, "repo_id": repo, "task_id": f"seq-{number}", "position": position}
        if task == EXCLUDED:
            if item.get("problem_statement"):
                raise ValueError("excluded task must have no public solver prompt")
            rows.append({**row, "arm_order": [], "status": "excluded_security_sensitive"})
            continue
        source = private[task]
        if (any(source[key] != item[key] for key in ("repo", "base_commit", "image_name"))
                or _public_question(source) != item["problem_statement"]):
            raise ValueError("public inputs differ from the corresponding evaluator identity")
        question = item["problem_statement"]
        row.update(repository_revision=item["base_commit"], task_sha256=_sha(question.encode()),
                   evaluator_image=images.get(task, images[repo]), status="eligible")
        control = preflight.get(task)
        if control:
            row["base_tree_sha256"] = control["base_tree_sha256"]
            row["arm_order"] = (["memory"] if position == 1 else
                                ["none", "memory"] if position % 2 == 0 else ["memory", "none"])
        rows.append(row)
        online._context(row, question)
        questions[task] = question
    return {
        "schema": SCHEMA, "provider": "codex", "model": MODEL_SETTINGS["codex"],
        "dataset_sha256": DATASET_SHA, "schedule_sha256": SCHEDULE_SHA,
        "public_projection_sha256": _sha(public_bytes), "source_pins": _pins(), "images": images,
        "solver_seconds": SOLVER_SECONDS, "auxiliary_seconds": AUX_SECONDS,
        "recall_policy": asdict(online.POLICY),
        "packet_policy": online.PACKET_POLICY, "starting_bank": "empty_per_repository",
        "target_metric": "T", "regression_metric": "observation_only",
        "writeback": "memory arm only after dual pass and readonly capture",
        "stop_on_credit_exhaustion": True, "rows": rows,
    }, private, questions


def _control_proven(check):
    return check.get("owned_absence_verified") is True and check.get("provider_called") is False


def controls(dataset, projection, images, output):
    plan, private, _ = _prepare(dataset, projection, images, {})
    output = repo_pair._new_output(output)

    def qualify(row):
        task = row["instance_id"]
        directory = output / task
        directory.mkdir()
        source, image = private[task], row["evaluator_image"]
        with TemporaryDirectory(prefix="clbench-state-") as temporary:
            base = checks.checkout(source, image, Path(temporary) / "repo", directory / "checkout.json")
        unmodified = checks.evaluate(source, image, None, directory / "unmodified")
        reference = checks.evaluate(source, image, None, directory / "reference", reference=True)
        result = {"base_tree_sha256": base, "unmodified": unmodified, "reference": reference}
        _write(directory / "result.json", result)
        print(canonical({"task": task, "base_T": unmodified["target"],
                         "reference_T": reference["target"], "reference_R": reference["regression"],
                         "owned_absence_verified": all(map(_control_proven, (unmodified, reference)))}), flush=True)
        return task, result

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = dict(executor.map(qualify, (row for row in plan["rows"] if row["status"] == "eligible")))
    document = {"input_plan_sha256": digest(plan), "results": results}
    _write(output / "controls.json", document)
    return document


def _freeze(dataset, projection, images, control_receipt):
    raw, _, _ = _prepare(dataset, projection, images, {})
    ctrl = json.loads(control_receipt.read_bytes())
    eligible = {row["instance_id"] for row in raw["rows"] if row["status"] == "eligible"}
    if ctrl["input_plan_sha256"] != digest(raw) or set(ctrl["results"]) != eligible:
        raise ValueError("preflight does not cover the frozen task set")
    for task, row in ctrl["results"].items():
        base, reference = row["unmodified"], row["reference"]
        if (not all(map(_control_proven, (base, reference))) or type(base["target"]) is not bool
                or reference["target"] is not True):
            raise ValueError(f"formal controls do not qualify {task}")
    plan, private, questions = _prepare(dataset, projection, images, ctrl["results"])
    return {**plan, "controls_sha256": _sha(control_receipt.read_bytes())}, private, questions


def _capture(row, question, workspace, directory, result):
    from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import write_transferable_memory_card
    from tools.memory_rule_search.capture_admission import SourceCaptureEvidence, admit_capture
    from .sequence_roles import capture

    raw, terminal = capture(question, workspace)
    result["capture_role"] = terminal
    if checks.tree_sha256(workspace) != result["candidate_tree_sha256"]:
        return None, "stopped_candidate_integrity"
    if stop := online._aux_stop(terminal):
        return None, stop
    evidence = SourceCaptureEvidence(row["task_id"], result["run_id"], row["repository_revision"],
                                     "first_try_success", True, True, True, True, terminal["completed"],
                                     digest(result))
    decision = admit_capture(raw, evidence)
    result["writeback"] = decision.metadata()
    if decision.card:
        write_transferable_memory_card(directory.resolve(), "memory-card.json", decision.card)
    return decision.card, None


def _solve(row, source, question, selection, arm, directory, result, observer, deadlines):
    with TemporaryDirectory(prefix="clbench-codex-") as temporary:
        workspace = Path(temporary) / "repository"
        image = row["evaluator_image"]
        base = checks.checkout(source, image, workspace, directory / "checkout.json")
        if base != row["base_tree_sha256"]:
            return None, "stopped_base_tree_mismatch"
        result["base_tree_sha256"] = base
        result["exposure"] = repo_pair._packet_evidence(online.PACKET_POLICY, selection, question)
        _write(directory / "input.json", {key: result[key] for key in ("base_tree_sha256", "exposure")})
        started = time.monotonic()
        for role in repo_pair.ROLES:
            seconds = SOLVER_SECONDS - (time.monotonic() - started)
            if seconds <= 0:
                break
            if role == "implementation":
                seconds = min(seconds, SOLVER_SECONDS - REVIEW_RESERVE_SECONDS)
            terminal = observer.run_role("codex", workspace, question, role, selection.body, seconds)
            result["roles"][role] = terminal
            _write(directory / f"{role}.json", terminal)
            expected = result["exposure"][role]
            if (terminal["stdin_sha256"] != expected["stdin_sha256"] or terminal["memory_sha256"] != expected["sha256"]
                    or terminal["role"] != role or terminal["model"] != MODEL_SETTINGS["codex"]["model"]
                    or terminal["effort"] != MODEL_SETTINGS["codex"]["effort"]):
                return None, "stopped_delivery_evidence"
            if terminal["stdin_submitted"]:
                result["received"][role] = expected["card_source_ids"]
            if terminal["stop_cause"] or not all(terminal[key] for key in (
                    "completed", "stdin_submitted", "owned_process_group_absent")):
                break
        terminals = list(result["roles"].values())
        if len(terminals) != 2 or not all(t["completed"] and t["owned_process_group_absent"] for t in terminals):
            stop = selection_trial._unscored_status({"roles": terminals, "checks": None,
                                                      "candidate_tree_sha256": None}, deadlines)
            result["solver_status"] = stop
            return None, None if stop == "budget_unknown" else stop or "stopped_native_solver"
        result["candidate_tree_sha256"] = checks.tree_sha256(workspace)
        formal = checks.evaluate(source, image, workspace, directory / "evaluation")
        result["formal"] = formal
        if not _control_proven(formal) or checks.tree_sha256(workspace) != result["candidate_tree_sha256"]:
            return None, "stopped_evaluator_evidence"
        if arm == "memory" and formal["target"] is True and formal["regression"] is True:
            return _capture(row, question, workspace, directory, result)
    return None, None


def run(plan, private, questions, output):
    observer = repo_pair._helper("credit_role_v3.py")
    deadlines = repo_pair._helper("continue-003.py")
    encode = _codec()
    output = repo_pair._new_output(output)
    plan_sha = digest(plan)
    _write(output / "request.json", {"schema": SCHEMA, "plan_sha256": plan_sha, "pid": os.getpid()})
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, _interrupted)
    banks = {repo: [] for repo in INSTANCES}
    rows, active, stop, error = [], None, None, None
    try:
        for row in plan["rows"]:
            task = row["instance_id"]
            if row["status"] != "eligible":
                continue
            pending_card = None
            question, bank = questions[task], banks[row["repo_id"]]
            for arm in row["arm_order"]:
                if _pins() != plan["source_pins"]:
                    raise ValueError("runner changed while executing frozen inputs")
                directory = output / task / arm
                directory.mkdir(parents=True, exist_ok=False)
                active = {"task": task, "arm": arm}
                result = {**active, "run_id": f"clbench-{plan_sha[:12]}-{task}-{arm}",
                          "bank_before": [online._card_metadata(card) for card in bank] if arm == "memory" else [],
                          "selected": [], "roles": {}, "received": {}, "formal": None, "writeback": None}
                _write(directory / "request.json", {**active, "plan_sha256": plan_sha})
                print(canonical({**active, "status": "registered"}), flush=True)
                selected = Selection((), "")
                if arm == "memory":
                    with TemporaryDirectory(prefix="clbench-applicability-") as temporary:
                        selected, stop = online._select(row, question, tuple(bank), Path(temporary), encode, result)
                if not stop:
                    card, stop = _solve(row, private[task], question, selected, arm, directory, result,
                                        observer, deadlines)
                    if card is not None:
                        pending_card = card
                result["stop"] = stop
                _write(directory / "result.json", result)
                rows.append(result)
                active = None
                if stop:
                    break
            if pending_card is not None:
                bank.append(pending_card)
            if stop:
                break
    except (Exception, SystemExit) as exc:
        stop, error = "stopped_execution_exception", type(exc).__name__
    finally:
        for process in tuple(_ACTIVE_PROCESSES):
            _kill_owned(process)
    receipt = {"schema": SCHEMA, "plan_sha256": plan_sha, "results": rows, "registered_unclosed": active,
               "status": stop or "completed", "error_type": error}
    _write(output / "receipt.json", receipt)
    write_report(plan, receipt, output)
    print(canonical({"status": receipt["status"], "results": len(rows), "registered_unclosed": active}), flush=True)
    return int(stop is not None)


def write_report(plan, receipt, output):
    completed = {(r["task"], r["arm"]): r for r in receipt["results"]}
    counts, delivered_counts, table = Counter(), Counter(), []
    for row in plan["rows"]:
        states, arm_status, delivered = {}, {}, {}
        for arm in ("memory", "none"):
            run = completed.get((row["instance_id"], arm))
            formal = (run or {}).get("formal") or {}
            states[arm] = [formal.get(key) if _control_proven(formal) else None
                           for key in ("target", "regression")]
            arm_status[arm] = ("scored" if states[arm][0] is not None else (run.get("stop") or
                               run.get("solver_status") or "unscored")) if run else (
                                   row["status"] if row["status"] != "eligible" else
                                   "not_started" if arm in row["arm_order"] else "seed_only")
            delivered[arm] = (run or {}).get("received", {})
        left, right = states["memory"][0], states["none"][0]
        if len(row["arm_order"]) < 2:
            paired = "种子题" if row["arm_order"] else "未运行"
        elif left is None or right is None:
            paired = "未知"
        elif left == right:
            paired = "打平"
        else:
            paired = "增益" if left else "反转"
        counts[paired] += 1
        memory_receipts = delivered["memory"]
        if len(row["arm_order"]) == 2 and all(memory_receipts.get(role) for role in repo_pair.ROLES):
            delivered_counts[paired] += 1
        table.append([row["repo_id"], row["instance_id"], *states["memory"], *states["none"],
                      arm_status["memory"], arm_status["none"], *(canonical(delivered[arm]) for arm in ("memory", "none")), paired])
    header = ["仓库", "题目", "有卡 T", "有卡 R", "无卡 T", "无卡 R", "有卡状态", "无卡状态",
              "有卡各角色实际收到的前题", "无卡各角色实际收到的前题", "配对 T"]
    verdict = {True: "通过", False: "失败", None: "未知"}
    printable = [[*row[:2], *(verdict[x] for x in row[2:6]), *row[6:]] for row in table]
    with (output / "report.csv").open("x", newline="", encoding="utf-8-sig") as stream:
        csv.writer(stream).writerows([header, *printable])
    with (output / "report.zh.md").open("x", encoding="utf-8") as stream:
        stream.write("# CL Bench 的 Codex 记忆对照\n\n")
        stream.write(f"终止状态 `{receipt['status']}`。以修复后 T 配对判断，R 单独观察。"
                     "从空库积累，只有记忆组通过写回准入后才继续积累。\n\n")
        outcomes = ("增益", "反转", "打平", "未知")
        stream.write("全部计划配对有" + "、".join(f"{counts[key]} 对{key}" for key in outcomes) + "。\n\n")
        stream.write("两角色均实际收到历史卡的子集有" +
                     "、".join(f"{delivered_counts[key]} 对{key}" for key in outcomes) + "。\n\n")
        for row in [header, ["---"] * len(header), *printable]:
            stream.write("| " + " | ".join(row) + " |\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("controls", "freeze", "run"))
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--public", type=Path, required=True)
    parser.add_argument("--images", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--controls", type=Path)
    parser.add_argument("--plan", type=Path)
    args = parser.parse_args()
    images = json.loads(args.images.read_bytes())
    if args.action == "controls":
        controls(args.dataset, args.public, images, args.output)
        return 0
    if args.controls is None:
        parser.error("freeze and run require verified controls")
    plan, private, questions = _freeze(args.dataset, args.public, images, args.controls)
    if args.action == "freeze":
        output = repo_pair._new_output(args.output)
        _write(output / "plan.json", plan)
        print(canonical({"plan_sha256": digest(plan), "tasks": len(plan["rows"]),
                         "arms": sum(len(row["arm_order"]) for row in plan["rows"])}))
        return 0
    if args.plan is None or json.loads(args.plan.read_bytes()) != plan:
        parser.error("run requires a matching frozen plan")
    return run(plan, private, questions, args.output)


if __name__ == "__main__":
    raise SystemExit(main())
