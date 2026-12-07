"""Read-only presentation of the environment-qualified Xarray four-cell epoch."""

from __future__ import annotations

import csv
import io
import json
import re
from hashlib import sha256
from pathlib import Path
from types import FunctionType

from . import mechanism_fourcell_reporting as previous

SCHEMA = "personal-memory/four-cell-environment/v1"
_VALIDATION = "personal-memory/full-role-validation/v1"
_JOURNAL = "personal-memory/validation-evidence/v2"
_DIAGNOSTICS = "local-evaluator-failure-diagnostics/full-v1"
_PREPARE = re.compile(r"prepare-[0-9]{3}\Z")
_CHECK_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")
_JOURNAL_FILE = re.compile(r"verification/(implementation|review)/(?:manifest\.json|"
                           r"(?:client|service)-source\.py|events/[0-9]{6}\.json|"
                           r"runs/[0-9]{6}(?:\.json|\.(?:stdout|stderr)\.txt)|"
                           r"scripts/[A-Za-z0-9][A-Za-z0-9_-]{0,63}(?:\.py|\.expected\.txt))\Z")
_MAX_BYTES = 64 * 1024 * 1024
_ROLES = previous._ROLES
_ROOT = previous._REPO_ROOT


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _ordinary(path, *, optional=False):
    _require(path.resolve() == path and not path.is_symlink(), "noncanonical report evidence path")
    if optional and not path.exists():
        return False
    _require(path.is_file() and path.stat().st_size <= _MAX_BYTES, "missing or oversized report evidence")
    return True


def _digest(path):
    _ordinary(path)
    with path.open("rb") as handle:
        raw = handle.read(_MAX_BYTES + 1)
    _require(len(raw) <= _MAX_BYTES, "report evidence exceeds the digest bound")
    return sha256(raw).hexdigest()


def _read(path, *, optional=False, live=False):
    if not _ordinary(path, optional=optional):
        return None, None
    with path.open("rb") as handle:
        raw = handle.read(_MAX_BYTES + 1)
    _require(len(raw) <= _MAX_BYTES, "report evidence exceeds the read bound")
    try:
        value = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError):
        if live:
            return None, None
        raise
    _require(type(value) is dict, "report JSON must be an object")
    return value, sha256(raw).hexdigest()


def _compatible(function, **changes):
    """Reuse the previous immutable reporter's exact common invariants."""
    clone = FunctionType(function.__code__, {**function.__globals__, **changes}, function.__name__,
                         function.__defaults__, function.__closure__)
    clone.__kwdefaults__ = function.__kwdefaults__
    return clone


def _campaign_ref(campaign, ref, expected_relative):
    path = campaign / expected_relative
    _require(type(ref) is dict and set(ref) == {"path", "sha256"}
             and ref["path"] in (str(path), str(path.relative_to(_ROOT))), "campaign reference differs")
    value, pin = _read(path)
    _require(pin == ref["sha256"], "campaign reference digest differs")
    return value, pin


def _plan_for_report(campaign, request, expected_plan_sha256):
    registered_pin = request.get("plan_sha256") if request is not None else expected_plan_sha256
    _require(isinstance(registered_pin, str) and previous._SHA256.fullmatch(registered_pin)
             and (expected_plan_sha256 is None or expected_plan_sha256 == registered_pin),
             "report needs the controller's plan digest or an explicit matching pending digest")
    declared = request.get("plan_path") if request is not None else None
    if declared is not None:
        _require(isinstance(declared, str), "registered plan path must be text")
        path = Path(declared)
        _require(".." not in path.parts, "registered plan path is not canonical")
        if not path.is_absolute():
            base = campaign if len(path.parts) == 2 and _PREPARE.fullmatch(path.parts[0]) else _ROOT
            path = base / path
        _require(path.parent.parent == campaign and _PREPARE.fullmatch(path.parent.name) and path.name == "plan.json",
                 "registered plan is outside the fixed campaign prepare directories")
        plan, pin = _read(path)
        _require(pin == registered_pin, "registered plan contents differ from its digest")
        return path, plan, pin
    matches = []
    for directory in sorted(campaign.iterdir()):
        if _PREPARE.fullmatch(directory.name):
            path = directory / "plan.json"
            plan, pin = _read(path, optional=True)
            if pin == registered_pin:
                matches.append((path, plan, pin))
    _require(len(matches) == 1, "plan digest does not resolve to one fixed campaign prepare artifact")
    return matches[0]


def _environment(campaign, plan):
    env, pin = _campaign_ref(campaign, plan["environment"], "environment/manifest.json")
    file_pins = env["file_pins"]
    _require(env["schema"] == "personal-memory/xarray-solver-environment/v1"
             and env["status"] == "provider_free_sandbox_verified"
             and env["shared_across_four_cells_and_both_roles"] is True
             and type(file_pins) is dict and len(file_pins) == 377
             and all(previous._SHA256.fullmatch(value) for value in file_pins.values()),
             "shared solver environment does not match the qualified 377-pin manifest")
    smoke, smoke_pin = _campaign_ref(campaign, env["evidence"]["qualified_sandbox"],
                                     "environment-discovery/native-sandbox-probe-005/receipt.json")
    _require(smoke["schema"] == "local-codex-sandbox-public-xarray-execution/v1" and smoke["verified"] is True
             and smoke["provider_calls"] == smoke["docker_calls"] == 0
             and smoke["actual_wait_exit_codes"] == [0, 0, 0, 0, 0, 1],
             "qualified native sandbox evidence is not the actual public smoke run")
    return {"manifest_sha256": pin, "python_version": env["python_version"], "runtime_file_pins": len(file_pins),
            "public_native_smoke_verified": True, "public_smoke_receipt_sha256": smoke_pin,
            "public_smoke_expected_baseline_failure": smoke["expected_public_issue_failure_is_bug_witness"] is True}


def _preflight(campaign):
    prefix = "prelaunch-formal-diagnostics-001/"
    closed, closed_pin = _read(campaign / (prefix + "closed.json"))
    independent, independent_pin = _read(campaign / (prefix + "independent-closure.json"))
    receipt, receipt_pin = _read(campaign / (prefix + "evaluation/diagnostics-receipt.json"))
    result_path = campaign / (prefix + "evaluation/result.json")
    source = independent["source_result"]
    _require(closed["schema"] == "fourcell-full-diagnostics-preflight/v1"
             and independent["verified"] is True and independent["formal_test_reruns"] == 0
             and closed["candidate_unchanged"] is True and closed["formal_calls"] == 1 and closed["provider_calls"] == 0
             and closed["diagnostic_receipt_sha256"] == receipt_pin and receipt["schema"] == _DIAGNOSTICS
             and source["path"] == str(result_path.relative_to(_ROOT))
             and source["sha256"] == _digest(result_path) == receipt["score_receipt_sha256"]
             and closed["target"] is source["target"] is receipt["target"] is False
             and closed["regression"] is source["regression"] is receipt["regression"] is True
             and closed["projection_complete"] is receipt["projection_complete"] is True
             and closed["failure_count"] == 1,
             "unchanged baseline diagnostic qualification differs")
    return {"target": False, "regression": True, "failure_count": 1,
            "closed_sha256": closed_pin, "diagnostics_receipt_sha256": receipt_pin,
            "independent_closure_sha256": independent_pin, "included_in_trial_scores": False}


def _pins(directory, evidence):
    checked = {}
    for raw_path, pin in evidence.items():
        path = Path(raw_path)
        if path.is_absolute() or path.parts[:1] == ("artifacts",):
            path = (_ROOT / path).relative_to(directory)
        key = path.as_posix()
        _require((key in previous._EVIDENCE_FILES or _JOURNAL_FILE.fullmatch(key)) and key not in checked,
                 "unapproved or duplicate report evidence pin")
        _require(_digest(directory / key) == pin, "independent evidence pin differs")
        checked[key] = pin
    return checked


def _ref_file(directory, pins, relative, pin):
    _require(isinstance(pin, str) and previous._SHA256.fullmatch(pin) is not None
             and pins.get(relative) == pin, "unsealed trusted validation reference")
    return {"path": str((directory / relative).relative_to(_ROOT)), "sha256": pin}


def _trusted(directory, pins, role, reference):
    prefix = f"verification/{role}"
    manifest_path = directory / prefix / "manifest.json"
    sealed_manifest = _ref_file(directory, pins, prefix + "/manifest.json", reference["manifest_sha256"])
    _require(reference["manifest_path"] in (str(manifest_path), sealed_manifest["path"]), "manifest path differs")
    manifest, pin = _read(manifest_path)
    _require(pin == sealed_manifest["sha256"] and manifest["schema"] == _JOURNAL and manifest["role"] == role
             and manifest["scope"] == "registered_validation_only" and manifest["semantic_use_inferred"] is False
             and manifest["unmediated_execution_coverage"] == "unknown"
             and type(manifest["complete"]) is bool and manifest["complete"] is reference["complete"]
             and manifest["status"] == reference["status"] == ("complete" if manifest["complete"] else "incomplete"),
             "trusted validation scope or completion differs")
    for source in ("client", "service"):
        _ref_file(directory, pins, f"{prefix}/{source}-source.py", manifest[f"{source}_source_sha256"])
    saved_checks, checks = {}, {}
    for check in manifest["checks"]:
        identity = check["check_id"]
        _require(isinstance(identity, str) and _CHECK_ID.fullmatch(identity) is not None
                 and identity not in checks and check["mode"] in ("python", "pytest"), "invalid trusted check")
        script, expected = f"scripts/{identity}.py", f"scripts/{identity}.expected.txt"
        _require(check["script_path"] == script and check["expected_path"] == expected,
                 "trusted script or expectation path differs")
        saved_checks[identity] = {"check_id": identity, "mode": check["mode"],
                                  "script": _ref_file(directory, pins, f"{prefix}/{script}", check["script_sha256"]),
                                  "expected": _ref_file(directory, pins, f"{prefix}/{expected}", check["expected_sha256"])}
        checks[identity] = check
    event_documents = {}
    for number, entry in enumerate(manifest["events"], 1):
        event_path = f"events/{number:06d}.json"
        _require(entry["path"] == event_path, "trusted event sequence has a gap")
        relative = f"{prefix}/{event_path}"
        _ref_file(directory, pins, relative, entry["sha256"])
        event, observed = _read(directory / relative)
        _require(observed == entry["sha256"] and event["schema"] == _JOURNAL
                 and event["session_id"] == manifest["session_id"] and event["sequence"] == number,
                 "trusted event is misbound")
        event_documents[number] = event
    runs, saved_runs = {}, {}
    for number, run in enumerate(manifest["runs"], 1):
        _require(run["run"] == number and run["check_id"] in checks and type(run["complete"]) is bool,
                 "invalid trusted run sequence")
        identity = run["check_id"]
        check = checks[identity]
        script_pin, expectation_pin = check["script_sha256"], check["expected_sha256"]
        _require(run["script_sha256"] == script_pin and run["expected_sha256"] == expectation_pin
                 and run["registration_sequence"] == check["registration_sequence"]
                 and run["registration_sequence"] < run["start_sequence"] < run["end_sequence"],
                 "trusted run altered the registered script, expectation or ordering")
        registration, start, end = (event_documents.get(run[key], {}) for key in
                                     ("registration_sequence", "start_sequence", "end_sequence"))
        _require(registration.get("kind") == "check_registered" and registration.get("check_id") == identity
                 and registration.get("script_sha256") == script_pin and registration.get("expected_sha256") == expectation_pin
                 and registration.get("registration_snapshot") == check["registration_snapshot"]
                 and start.get("kind") == "execution_started" and start.get("run") == number
                 and start.get("check_id") == identity and start.get("source_snapshot") == run["source_start_sha256"]
                 and start.get("script_sha256") == script_pin and start.get("expected_sha256") == expectation_pin
                 and end.get("kind") == "execution_finished" and end.get("run") == number
                 and end.get("check_id") == identity and end.get("source_snapshot") == run["source_end_sha256"]
                 and end.get("exit_code") == run["exit_code"] and end.get("complete") is run["complete"],
                 "trusted execution is detached from its dated source events")
        run_file = f"{prefix}/runs/{number:06d}.json"
        record, record_pin = _read(directory / run_file)
        _ref_file(directory, pins, run_file, record_pin)
        _require(record == run, "trusted run contradicts its own receipt")
        streams = {}
        for stream in ("stdout", "stderr"):
            output = run["outputs"][stream]
            complete = output["complete"]
            _require(type(complete) is bool and type(output["redacted"]) is bool,
                     "trusted output completion is not typed")
            streams[stream] = {"complete": complete, "redacted": output["redacted"], "artifact": None}
            if complete:
                name = f"runs/{number:06d}.{stream}.txt"
                _require(output["path"] == name and output["observed_bytes"] == output["captured_bytes"],
                         "trusted output has incomplete byte capture")
                streams[stream]["artifact"] = _ref_file(directory, pins, f"{prefix}/{name}", output["saved_sha256"])
            else:
                _require(output["path"] is None and output["saved_sha256"] is None,
                         "unverified trusted output must not claim a sealed file")
        if run["complete"]:
            _require(all(value["complete"] for value in streams.values()) and type(run["exit_code"]) is int
                     and run["process_reaped"] is True and run["process_group_absent"] is True,
                     "complete trusted run lacks exit, capture or owned cleanup evidence")
        runs[number] = run
        saved_runs[number] = {"run": number, "check_id": identity, "exit_code": run["exit_code"],
                              "complete": run["complete"], "outputs": streams}
    pairs = _pairs(manifest, checks, runs)
    summary = {"registered_checks": len(checks), "runs": len(runs),
               "proven_pairs": sum(p["status"] == "proven" for p in pairs),
               "unknown_pairs": sum(p["status"] == "unknown" for p in pairs)}
    expected_complete = bool(runs) and all(r["complete"] for r in runs.values()) and not manifest["issues"] and not manifest["unprocessed_requests"]
    _require(reference["summary"] == summary and manifest["complete"] is expected_complete,
             "trusted completion summary differs from its journal")
    return {"scope": "registered_validation_only", "coverage_of_unmediated_shell": "unknown",
            "status": manifest["status"], "complete": manifest["complete"], "manifest": sealed_manifest,
            "summary": summary, "checks": list(saved_checks.values()), "runs": list(saved_runs.values()), "pairs": pairs}


def _pairs(manifest, checks, runs):
    seen, pairs = set(), []
    entry, final = manifest["role_entry_snapshot"], manifest["role_final_snapshot"]
    for pair in manifest["pairs"]:
        identity, status = pair["check_id"], pair["status"]
        before_id, after_id = pair["before_run"], pair["after_run"]
        _require(identity in checks and identity not in seen and status in ("proven", "unknown"), "invalid pair roster")
        seen.add(identity)
        if status == "unknown":
            _require(before_id is None and after_id is None and pair["source_changed"] is None,
                     "unknown pair contains unverified timing claims")
            pairs.append({"check_id": identity, "status": status})
            continue
        before, after, check = runs[before_id], runs[after_id], checks[identity]
        _require(before["check_id"] == after["check_id"] == identity
                 and before["complete"] is after["complete"] is True
                 and before["source_unchanged"] is after["source_unchanged"] is True
                 and before["role_entry_match"] is True and check["registration_snapshot"] == entry
                 and before["source_start_sha256"] == before["source_end_sha256"] == entry
                 and after["source_start_sha256"] == after["source_end_sha256"] == final
                 and before["end_sequence"] < after["start_sequence"]
                 and before["script_sha256"] == after["script_sha256"] == check["script_sha256"]
                 and before["expected_sha256"] == after["expected_sha256"] == check["expected_sha256"]
                 and before_id == min(n for n, run in runs.items() if run["check_id"] == identity)
                 and pair["source_changed"] is (entry != final),
                 "proven pair lacks same frozen check and entry/final source evidence")
        pairs.append({"check_id": identity, "status": status, "before_run": before_id, "after_run": after_id,
                      "before_exit": before["exit_code"], "after_exit": after["exit_code"],
                      "source_changed": pair["source_changed"]})
    _require(seen == checks.keys(), "not every registered check has an explicit pair status")
    return pairs


def _role(directory, pins, name, role, validation, exposure, *, candidate, expected_ids, environment_pin):
    reused = _compatible(previous._role, _read=_read)
    row = reused(directory, name, role, pins, validation, exposure, candidate=candidate, expected_ids=expected_ids)
    document, pin = _read(directory / f"validation/{name}-validation.json")
    trusted = document["trusted_verification"]
    _require(pin == row["validation_sha256"] and document["schema"] == _VALIDATION
             and document["environment_manifest_sha256"] == validation["environment_manifest_sha256"] == environment_pin
             and trusted == validation["trusted_verification"]
             and document["complete_underlying_shell_streams"] is False
             and type(document["observed_event_projection_complete"]) is bool,
             "role projection, environment or trusted manifest binding differs")
    events = document["events"]
    _require(type(events) is list and all(e["kind"] in ("command_execution", "agent_message") for e in events)
             and all(e.get("execution_scope") == "unmediated" for e in events if e["kind"] == "command_execution"),
             "role projection has an unauthorized event type or provenance")
    message = document["final_message_observed"]
    _require(message is None or type(message) is bool, "role message observation is untyped")
    row.update(final_message_observed=message, summary_present=False if candidate and message is False else None,
               observed_event_projection_complete=document["observed_event_projection_complete"],
               projected_command_events=sum(e["kind"] == "command_execution" for e in events),
               projected_message_events=sum(e["kind"] == "agent_message" for e in events),
               cli_aggregate_coverage="may_be_truncated_or_omit_stderr",
               trusted_verification=_trusted(directory, pins, name, trusted))
    return row


def _formal_diagnostics(directory, pins, audit, cell):
    prefix = "evaluation/"
    name = prefix + "diagnostics-receipt.json"
    receipt, receipt_pin = _read(directory / name)
    diagnostic = _ref_file(directory, pins, prefix + "diagnostics.json", receipt["diagnostics_sha256"])
    sealed_receipt = _ref_file(directory, pins, name, receipt_pin)
    report, observed = _read(_ROOT / diagnostic["path"])
    _require(receipt_pin == audit["diagnostic_receipt_sha256"] and receipt["schema"] == _DIAGNOSTICS
             and report["schema"] == _DIAGNOSTICS and observed == diagnostic["sha256"]
             and receipt["scope"] == report["scope"] == "local_research_only"
             and receipt["score_receipt_sha256"] == audit["evaluation_receipt_sha256"]
             and receipt["repo_id"] == cell["case"]["repo_id"] and receipt["task_id"] == cell["case"]["task_id"]
             and receipt["candidate_tree_sha256"] == audit["candidate_tree_sha256"]
             and receipt["target"] is audit["target"] and receipt["regression"] is audit["regression"]
             and all(receipt[key] is False for key in ("provider_called", "reference_solution_loaded",
                                                     "solver_card_optimizer_exported", "original_scores_mutated"))
             and receipt["projection_complete"] is report["projection_complete"]
             and type(report["projection_complete"]) is bool
             and receipt["incomplete_reasons"] == report["incomplete_reasons"],
             "formal diagnostics differ from the immutable score and observed text projection")
    failures = [failure for invocation in report["invocations"] for failure in invocation["failures"]]
    _require(all("node_id" not in failure for failure in failures), "formal projection includes private node identifiers")
    return {"receipt": sealed_receipt, "artifact": diagnostic, "projection_complete": report["projection_complete"],
            "failure_count": len(failures), "assertion_lines": sum(len(f["assertions"]) for f in failures),
            "error_detail_lines": sum(len(f["error_detail_lines"]) for f in failures),
            "failures_without_expected": sum(f["expected"] is None for f in failures),
            "failures_without_actual": sum(f["actual"] is None for f in failures)}


def _cell(execution, cell, closed_cell, *, execution_closed, original, environment_pin):
    identity, protocol, arm = (cell[key] for key in ("cell_id", "protocol", "arm"))
    directory = execution / "cells" / identity / "xarray" / arm
    request, request_pin = _read(directory / "request.json", optional=True, live=not execution_closed)
    audit, audit_pin = _read(directory / "independent-audit.json", optional=True, live=not execution_closed)
    _require(closed_cell is None or audit == closed_cell, "controller close cell differs from independent audit")
    state = "pending" if request is None else "closed_unscored" if execution_closed else "registered_unverified"
    row = {"cell_id": identity, "protocol": protocol, "arm": arm, "state": state, "target": None,
           "regression": None, "roles": {}, "independent_audit_sha256": audit_pin,
           "formal_evaluation_sha256": None, "diagnostics_receipt_sha256": None, "formal_diagnostics": None}
    if audit is None:
        return row
    _require(request is not None and audit["request_sha256"] == request_pin
             and audit["cell_id"] == identity and audit["protocol"] == protocol and audit["arm"] == arm
             and audit["case_id"] == cell["case"]["case_id"] and audit["directory"] == str(directory.relative_to(_ROOT))
             and audit["owned_absence_verified"] is True, "independent cell audit does not match its registration")
    pins = _pins(directory, audit["evidence_pins"])
    _ref_file(directory, pins, "request.json", request_pin)
    expected_ids = [original["memory_id"]] if arm == "memory" else []
    expected_selection = [{"memory_id": original["memory_id"], "source_task_id": original["source_task_id"],
                           "content_sha256": original["card_content_sha256"]}] if expected_ids else []
    roles, validation = audit["roles"], audit["validation"]
    _require(audit["selected"] == expected_selection and set(roles) <= set(_ROLES) and roles.keys() == validation.keys(),
             "independent role identities or original card differ")
    row["roles"] = {name: _role(directory, pins, name, roles[name], validation[name],
                                cell["case"]["exposure"][arm][name], candidate=protocol == "candidate",
                                expected_ids=expected_ids, environment_pin=environment_pin) for name in roles}
    if audit["status"] != "scored":
        row["state"] = "closed_unscored"
        return row
    score, score_pin = _read(directory / "evaluation/result.json")
    _ref_file(directory, pins, "evaluation/result.json", score_pin)
    _require(score_pin == audit["evaluation_receipt_sha256"] and score["target"] is audit["target"]
             and score["regression"] is audit["regression"] and type(score["target"]) is bool
             and (score["regression"] is None or type(score["regression"]) is bool)
             and audit["credit_stop"] is False and set(row["roles"]) == set(_ROLES)
             and all(item["stdin_submitted"] is True and item["original_card_sent"] is bool(expected_ids)
                     for item in row["roles"].values()), "cell T/R does not come from its own sealed formal evaluation")
    diagnostics = _formal_diagnostics(directory, pins, audit, cell)
    row.update(state="scored", target=score["target"], regression=score["regression"],
               formal_evaluation_sha256=score_pin, diagnostics_receipt_sha256=diagnostics["receipt"]["sha256"],
               formal_diagnostics=diagnostics)
    return row


def _link(campaign, ref, title):
    path = (_ROOT / ref["path"]).relative_to(campaign).as_posix()
    return f"[{title}](../{path})"


def _methods(campaign, snapshot):
    env, cells = snapshot["environment"], snapshot["cells"]
    lines = ["# 环境修复后二次四格确认 · 方法与证据", "",
             f"- Python `{env['python_version']}` 和 377 项公共运行文件指纹在四格两角色共用。已封公共 native 沙箱试运行含依赖导入、pytest smoke、工作区外写入和运行包写入控制。公开原版问题见证的预期失败独立于试验 T/R。",
             "- 这是同一公开 Xarray 任务的失败启发开发确认。四格解题以同一已核验的公共环境重新开始。旧实验及试运行不进入本轮正式指标。",
             "- 只有注册到 host 验证服务的公开脚本获得独立运行回执。脚本、预期、标准输出和标准错误以本地文件和 SHA-256 保存。独立复核享有自己的一份记录。",
             "- 只有 `pairs` 标为 `proven` 且脚本、预期、时序和角色起点/终点源码指纹匹配时，才能报告这一检查的前后对照。`source_changed=false` 表示两个源快照相同。退出码的变化属于该公开检查。是否使用替身或是否覆盖真实库行为仍取决于脚本内容。",
             "- 自由终端事件属于未经中介的过程记录。CLI 聚合输出可能截断或省略 stderr。注册日志完整也无法覆盖自由终端。实际送达原卡由标准输入承诺证明，卡是否参与实际推理由本试验无法测得。",
             "- 原正式评估器评分独立于诊断与公开检查。正式诊断只保存可识别的经过脱敏的断言和错误细节，私有节点用哈希。缺失的 expected 或 actual 继续为空。采纳依据为正式 T，R 仅观察。", "",
             "- 原版预审独立闭合并产生一条正式失败诊断。其 T 失败、R 通过，作为诊断采集的资格证据。", "",
             "## 逐角色注册检查", ""]
    for cell in cells:
        lines += [f"### {previous._ARM_LABEL[cell['cell_id']]}", ""]
        for role in _ROLES:
            details = cell["roles"].get(role, {}).get("trusted_verification")
            label = "实现" if role == "implementation" else "复核"
            if not details:
                lines.append(f"- {label}缺少可核验的注册检查日志。")
                continue
            counts = details["summary"]
            lines.append(f"- {label}注册 {counts['registered_checks']} 项，运行 {counts['runs']} 次，"
                         f"前后配对已证实 {counts['proven_pairs']} 项，未知 {counts['unknown_pairs']} 项。"
                         f" {_link(campaign, details['manifest'], '核验清单')}")
            pair_by_check = {item["check_id"]: item for item in details["pairs"]}
            for item in details["checks"]:
                pair = pair_by_check[item["check_id"]]
                status = (f"前后退出码 {pair['before_exit']} → {pair['after_exit']}，源码变化 {pair['source_changed']}"
                          if pair["status"] == "proven" else "前后配对未知")
                lines.append(f"  - `{item['check_id']}`，{status}。 {_link(campaign, item['script'], '冻结脚本')} · "
                             f"{_link(campaign, item['expected'], '登记预期')}")
            for run in details["runs"]:
                links = [_link(campaign, item["artifact"], stream) for stream, item in run["outputs"].items() if item["artifact"]]
                outputs = " · ".join(links) if links else "无已封存输出"
                lines.append(f"  - 第 {run['run']} 次运行 `{run['check_id']}`，退出码 {run['exit_code']}。 {outputs}")
        if formal := cell["formal_diagnostics"]:
            lines.append(f"- 正式评估诊断有 {formal['failure_count']} 条可观察失败，"
                         f"投影{'完整' if formal['projection_complete'] else '有缺口'}。 "
                         f"{_link(campaign, formal['artifact'], '受控断言与错误文本')}")
        lines.append("")
    return "\n".join(lines) + "\n"


def _render(campaign, snapshot):
    output = previous._render(snapshot)
    output["report.zh.md"] = output["report.zh.md"].replace("# Xarray 验证协议 · 四格对照", "# Xarray · 公共执行环境修复后的四格对照", 1)
    output["report.zh.md"] += "\n## 注册检查的实际前后配对\n\n| 单元 | 角色 | 注册检查 | 运行 | 已证实配对 | 配对未知 | CLI 观察事件投影 |\n| --- | --- | --- | --- | --- | --- | --- |\n"
    counts_by_cell = {}
    for row in snapshot["cells"]:
        counts_by_cell[row["cell_id"]] = {}
        for role in _ROLES:
            evidence = row["roles"].get(role, {})
            trusted = evidence.get("trusted_verification")
            counts = trusted["summary"] if trusted else {}
            complete = evidence.get("observed_event_projection_complete")
            counts_by_cell[row["cell_id"]][role] = {**counts, "cli_observed_projection_complete": complete,
                                                    "cli_command_events": evidence.get("projected_command_events")}
            fields = [str(counts.get(key, "—")) for key in ("registered_checks", "runs", "proven_pairs", "unknown_pairs")]
            fields.append("完整" if complete is True else "有缺口" if complete is False else "—")
            label = "实现" if role == "implementation" else "复核"
            output["report.zh.md"] += "| " + " | ".join([previous._ARM_LABEL[row["cell_id"]], label, *fields]) + " |\n"
    output["report.zh.md"] += "\n配对统计覆盖 host 注册检查。完整日志可以只有单次运行。CLI 命令计数按观察事件累加，可能包含同一命令的开始、更新和结束。自由终端完整输出范围未知。 [方法与本地证据索引](methods.zh.md)\n"
    reader = csv.DictReader(io.StringIO(output["results.csv"]))
    fields = reader.fieldnames or []
    dimensions = ("registered_checks", "runs", "proven_pairs", "unknown_pairs")
    extra = [f"{role}_{key}" for role in _ROLES for key in (
        *(f"trusted_{key}" for key in dimensions), "cli_observed_projection_complete", "cli_command_events")]
    csv_file = io.StringIO(newline="")
    writer = csv.DictWriter(csv_file, fieldnames=[*fields, *extra], lineterminator="\n")
    writer.writeheader()
    for row in reader:
        counts = counts_by_cell[row["cell"]]
        verification = {f"{role}_trusted_{key}": counts[role].get(key) for role in _ROLES for key in dimensions}
        cli = {f"{role}_{key}": counts[role].get(key) for role in _ROLES
               for key in ("cli_observed_projection_complete", "cli_command_events")}
        writer.writerow({**row, **verification, **cli})
    output["results.csv"] = csv_file.getvalue()
    output["methods.zh.md"] = _methods(campaign, snapshot)
    return output


def build_report(campaign: Path, execution_name: str, *, final_closure: dict | None = None,
                 expected_plan_sha256: str | None = None) -> dict[str, str]:
    """Read fixed local artifacts and return Markdown, CSV, JSON and methods. No writes."""
    _require(isinstance(execution_name, str) and previous._EXECUTION.fullmatch(execution_name), "expected execution-NNN")
    campaign = Path(campaign).resolve(strict=True)
    execution = campaign / execution_name
    request, _ = _read(execution / "request.json", optional=True, live=final_closure is None)
    plan_path, plan, pin = _plan_for_report(campaign, request, expected_plan_sha256)
    cell_plan = _compatible(previous._plan_cells, _SCHEMA=SCHEMA)(plan)
    environment = _environment(campaign, plan)
    qualification = _preflight(campaign)
    closed, closed_pin = _read(execution / "closed.json", optional=True, live=final_closure is None)
    verified = _compatible(previous._check_controller, _SCHEMA=SCHEMA)(pin, request, closed, closed_pin, final_closure)
    indexed = previous._closed_cell_index(closed)
    rows = [_cell(execution, cell, indexed.get(identity), execution_closed=closed is not None,
                  original=plan["original_card"], environment_pin=environment["manifest_sha256"])
            for identity, cell in cell_plan.items()]
    if closed is not None:
        _require({row["cell_id"] for row in rows if row["state"] == "scored"} <= indexed.keys(),
                 "scored cell omitted from controller close")
        previous._check_closed_decision(closed, rows)
    status = closed["status"] if closed else None
    desc = "尚待实际正式评分及独立关闭凭证。"
    if verified:
        desc = f"已核验真实 OS 退出码 {final_closure['controller_os_exit']} 及登记资源清理。终态为 `{previous._token(status)}`。"
    elif closed:
        desc = "控制器已写出终止记录。实际 OS 退出与资源清理待独立核验。"
    provenance = {"冻结计划": pin, "公共环境清单": environment["manifest_sha256"],
                  "公共 native 验证": environment["public_smoke_receipt_sha256"],
                  "原版诊断预审独立关闭": qualification["independent_closure_sha256"]}
    if closed_pin:
        provenance["控制器终止记录"] = closed_pin
    return _render(campaign, {"schema": "personal-memory/environment-fourcell-display/v1", "execution": execution_name,
                              "plan_path": str(plan_path.relative_to(_ROOT)),
                              "controller_closure_verified": verified, "controller_status": status, "closure_description": desc,
                              "method": previous._method(plan), "environment": environment, "preflight": qualification,
                              "provenance": provenance, "cells": rows})
