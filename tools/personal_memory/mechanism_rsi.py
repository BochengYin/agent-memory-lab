"""Evidence-driven, resumable local search across personal-memory mechanisms.

Local replay proposes candidates, not coding-performance claims or live promotions.
The labels used to score recall never manufacture applicability assessments.
"""

from __future__ import annotations

import argparse
from copy import deepcopy
import fcntl
import hashlib
import json
import sqlite3
import sys
import tempfile
from collections import Counter
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass, field, replace
from fractions import Fraction
from pathlib import Path

from .ranking import RecallPolicy, recall_ranked
from .retrieval import Candidate, RetrievalRequest, TaskContext, _assessments, _digest, _visible, retrieve
from .store import MemoryRecord

SCHEMA = "personal-memory/mechanism-rsi/v1"
_INVALID_REVIEW = {"missing_action_or_evidence", "unverified_quote", "unverified_rule_quote",
                   "missing_current_behavior_evidence", "cross_repository_code_evidence_required"}


@dataclass(frozen=True)
class MechanismPolicy:
    recall: RecallPolicy = field(default_factory=RecallPolicy)
    require_transfer_contract: bool = False
    candidate_limit: int = 8
    delivery_limit: int = 1

    def __post_init__(self):
        if type(self.recall) is not RecallPolicy or type(self.require_transfer_contract) is not bool:
            raise ValueError("mechanism policy needs a validated recall policy and Boolean contract")
        for name, maximum in (("candidate_limit", 32), ("delivery_limit", 8)):
            value = getattr(self, name)
            if type(value) is not int or not 1 <= value <= maximum:
                raise ValueError(f"{name} must be between 1 and {maximum}")

    @classmethod
    def from_dict(cls, value):
        if type(value) is not dict or set(value) != {
            "recall", "require_transfer_contract", "candidate_limit", "delivery_limit"
        }:
            raise ValueError("mechanism policy requires exactly the documented settings")
        return cls(**{**value, "recall": RecallPolicy.from_dict(value["recall"])})

    def request(self, records, context):
        request = recall_ranked(records, context, policy=self.recall, limit=self.candidate_limit)
        return replace(request, require_transfer_contract=self.require_transfer_contract)


def _validate_suite(document):
    if type(document) is not dict or not {"development", "validation"} <= document.keys():
        raise ValueError("suite needs development and validation arrays")
    seen, repos = set(), []
    for cohort in ("development", "validation"):
        if type(document[cohort]) is not list or not document[cohort]:
            raise ValueError("both cohorts need at least one case")
        group = set()
        for case in document[cohort]:
            if type(case) is not dict or not {"case_id", "context", "records", "labels"} <= case.keys():
                raise ValueError("case needs case_id, context, records and labels")
            if type(case["case_id"]) is not str or not case["case_id"].strip():
                raise ValueError("case_id must be nonempty text")
            context = TaskContext.from_dict(case["context"])
            coordinate = (context.repository.casefold(), context.task_id)
            if case["case_id"] in seen or coordinate in seen:
                raise ValueError("case identities must be unique")
            seen.update((case["case_id"], coordinate))
            group.add(context.repository.casefold())
            if type(case["records"]) is not list or type(case["labels"]) is not list:
                raise ValueError("records and labels must be arrays")
            records = tuple(MemoryRecord.from_dict(item) for item in case["records"])
            visible = {item.memory_id for item in records if _visible(item, context)}
            if len({item.memory_id for item in records}) != len(records):
                raise ValueError("case bank has duplicate cards")
            labels = set()
            for label in case["labels"]:
                if (type(label) is not dict or not {"memory_id", "verdict"} <= label.keys()
                        or type(label["memory_id"]) is not str
                        or label["memory_id"] not in visible or label["memory_id"] in labels
                        or type(label["verdict"]) is not str
                        or label["verdict"] not in {"applicable", "inapplicable", "unknown"}):
                    raise ValueError("labels must uniquely name visible cards with explicit verdicts")
                labels.add(label["memory_id"])
                if ("delivery_verdict" in label and
                        (type(label["delivery_verdict"]) is not str or label["delivery_verdict"] not in
                         {"applicable", "inapplicable", "unknown"})):
                    raise ValueError("delivery_verdict must keep an explicit applicability verdict")
            for key in ("assessments", "strict_assessments"):
                if key not in case:
                    continue
                if type(case[key]) is not list:
                    raise ValueError(f"{key} must be an array of independent reviewed decisions")
                ids = [row.get("memory_id") for row in case[key] if type(row) is dict]
                if (len(ids) != len(case[key]) or any(type(item) is not str for item in ids)
                        or len(ids) != len(set(ids)) or not set(ids) <= visible):
                    raise ValueError("assessment decisions must uniquely name visible cards")
                validation_request = RetrievalRequest(context, tuple(Candidate(row, ()) for row in records
                                                                     if row.memory_id in visible),
                                                      require_transfer_contract=key == "strict_assessments")
                _assessments(validation_request, {"request_sha256": validation_request.request_sha256,
                                                  "decisions": case[key]})
        repos.append(group)
    if repos[0] & repos[1]:
        raise ValueError("development and validation repositories must be disjoint")


def _replay(case, policy):
    context = TaskContext.from_dict(case["context"])
    records = tuple(MemoryRecord.from_dict(item) for item in case["records"])
    request = policy.request(records, context)
    # These are explicitly offline, independent per-card reviews. They are not
    # native request-bound judgments and must never be exported as live proof.
    key = "strict_assessments" if policy.require_transfer_contract else "assessments"
    ids = {item.record.memory_id for item in request.candidates}
    decisions = [row for row in case.get(key, ()) if row["memory_id"] in ids]
    result = retrieve(request, {"request_sha256": request.request_sha256, "decisions": decisions},
                      limit=policy.delivery_limit)
    selected_order = [item["memory_id"] for item in result["selected"]]
    selected = set(selected_order)
    labels = {row["memory_id"]: row["verdict"] for row in case["labels"]}
    delivery_labels = {row["memory_id"]: row.get("delivery_verdict", row["verdict"])
                       for row in case["labels"]}
    positives = {key for key, verdict in labels.items() if verdict == "applicable"}
    delivery_positives = {key for key, verdict in delivery_labels.items() if verdict == "applicable"}
    false = {key for key in selected if delivery_labels.get(key) == "inapplicable"}
    unknown = {key for key in selected if delivery_labels.get(key, "unknown") == "unknown"}
    first_rank = next((index for index, item in enumerate(request.candidates, 1)
                       if item.record.memory_id in positives), None)
    core = {row["memory_id"] for row in case["labels"]
            if row.get("coverage") in ("core", "direct") and row["memory_id"] in delivery_positives}
    statuses = {row["memory_id"]: row["status"] for row in result["audit"]}
    diagnosis = []
    for memory_id in sorted(delivery_positives - selected):
        diagnosis.append({"memory_id": memory_id,
                          "stage": statuses.get(memory_id, "outside_candidate_window")})
    for memory_id in sorted(positives - delivery_positives):
        diagnosis.append({"memory_id": memory_id, "stage": "applicability_not_established",
                          "retrieval_status": statuses.get(memory_id, "outside_candidate_window"),
                          "delivery_verdict": delivery_labels[memory_id]})
    if not delivery_positives:
        diagnosis.append({"stage": "no_confirmed_applicable_card"})
    return {"case_id": case["case_id"], "request_sha256": request.request_sha256,
            "recalled": [item.record.memory_id for item in request.candidates],
            "selected": selected_order, "relevant_selected": sorted(selected & delivery_positives),
            "false_selected": sorted(false), "unjudged_selected": sorted(unknown),
            "relevant_recalled": sorted(ids & positives), "diagnosis": diagnosis,
            "first_relevant_rank": first_rank, "core_selected": sorted(selected & core),
            "audit": result["audit"], "assessment_source": "offline_independent_review",
            "assessed": [row["memory_id"] for row in result["audit"]
                         if row["status"] != "unassessed" and row["status"] not in _INVALID_REVIEW],
            "missing_assessments": sum(row["status"] == "unassessed" for row in result["audit"]),
            "invalid_assessments": sum(row["status"] in _INVALID_REVIEW for row in result["audit"])}


def _review_pages(case):
    remaining = tuple(MemoryRecord.from_dict(item) for item in case["records"])
    context = TaskContext.from_dict(case["context"])
    policy = MechanismPolicy(require_transfer_contract=True, candidate_limit=32)
    pages = []
    while True:
        request = policy.request(remaining, context)
        if not request.candidates and pages:
            break
        pages.append(request)
        selected = {item.record.memory_id for item in request.candidates}
        remaining = tuple(record for record in remaining if record.memory_id not in selected)
        if not selected or not remaining:
            break
    return pages


def review_requests(suite):
    """Prepare public context and existing cards, excluding target labels and outcomes."""
    _validate_suite(suite)
    cases = []
    for cohort in ("development", "validation"):
        for case in suite[cohort]:
            pages = _review_pages(case)
            entry = ({"request": pages[0].judge_input()} if len(pages) == 1 else
                     {"requests": [request.judge_input() for request in pages]})
            cases.append({"case_id": case["case_id"], **entry})
    return {"schema": "public-card-applicability-review/v1", "scope": "retrospective_local_review",
            "cases": cases}


def attach_reviews(suite, document):
    """Validate a new reviewer response against its exact label-free input snapshot.

    Per-card decisions are rebound only inside local replay, never emitted as
    native proofs or sent to a live implementation role as generated hints.
    """
    prepared = review_requests(suite)
    raw = json.dumps(prepared, ensure_ascii=False, indent=2).encode("utf-8")
    if (type(document) is not dict or document.get("schema") != "public-card-applicability-review-result/v1"
            or document.get("input_raw_sha256") != hashlib.sha256(raw).hexdigest()
            or type(document.get("cases")) is not list):
        raise ValueError("review response differs from the exact public input snapshot")
    expected = {case["case_id"]: case for case in prepared["cases"]}
    cases = document["cases"]
    ids = [case.get("case_id") for case in cases if type(case) is dict]
    if (len(ids) != len(cases) or any(type(item) is not str for item in ids)
            or len(ids) != len(set(ids)) or set(ids) != set(expected)):
        raise ValueError("review must cover the prepared case identities exactly once")
    result = deepcopy(suite)
    by_id = {case["case_id"]: case for key in ("development", "validation") for case in result[key]}
    for item in cases:
        case = by_id[item["case_id"]]
        requests = _review_pages(case)
        pages = [item] if len(requests) == 1 else item.get("requests")
        if type(pages) is not list or len(pages) != len(requests):
            raise ValueError("review must cover every prepared page")
        decisions = []
        for request, page in zip(requests, pages, strict=True):
            if type(page) is not dict or page.get("request_sha256") != request.request_sha256:
                raise ValueError("review belongs to another task or card set")
            if type(page.get("decisions")) is not list:
                raise ValueError("review must provide a decision array")
            _assessments(request, {"request_sha256": page["request_sha256"], "decisions": page["decisions"]})
            if {row["memory_id"] for row in page["decisions"]} != {row.record.memory_id for row in request.candidates}:
                raise ValueError("review must judge every prepared candidate; unresolved must be explicit")
            original = {row.record.memory_id: row.record for row in request.candidates}
            excerpts = {row.evidence_id: row.text for row in request.context.evidence}
            excerpts["task"] = request.context.objective
            for row in page["decisions"]:
                if (row["transfer"]["rule_quote"] not in original[row["memory_id"]].rule
                        or any(citation["evidence_id"] not in excerpts
                               or citation["quote"] not in excerpts[citation["evidence_id"]]
                               for citation in row["evidence"])):
                    raise ValueError("review contains an unverified original-rule or current-evidence quote")
            checked = retrieve(request, {"request_sha256": page["request_sha256"],
                                         "decisions": page["decisions"]}, limit=8)
            if any(row["status"] in _INVALID_REVIEW for row in checked["audit"]):
                raise ValueError("review lacks verifiable applicability evidence")
            decisions.extend(page["decisions"])
        case["strict_assessments"] = deepcopy(decisions)
        case["assessments"] = [{key: value for key, value in row.items() if key != "transfer"}
                               for row in deepcopy(decisions)]
        case["assessment_provenance"] = "new_public_only_review_not_historical_solver_judgment"
    result["review_sha256"] = _digest(document)
    return result


def measure(cases, policy):
    rows = [_replay(case, policy) for case in cases]
    return {"tasks": len(rows),
            **{key: sum(len(row[key]) for row in rows) for key in
               ("relevant_selected", "false_selected", "unjudged_selected", "relevant_recalled")},
            "core_selected": sum(len(row["core_selected"]) for row in rows),
            "hit_at_1": sum(row["first_relevant_rank"] == 1 for row in rows),
            "missing_assessments": sum(row["missing_assessments"] for row in rows),
            "invalid_assessments": sum(row["invalid_assessments"] for row in rows), "rows": rows}


def _score(summary):
    return (-summary["false_selected"], -summary["unjudged_selected"],
            summary["core_selected"], summary["relevant_selected"], summary["relevant_recalled"],
            sum((Fraction(1, row["first_relevant_rank"]) for row in summary["rows"]
                 if row["first_relevant_rank"] is not None), Fraction()))


def _preserved(before, after):
    # Aggregate wins must not conceal a task losing useful delivery/coverage.
    # A different, better supported card may replace a supporting card.
    return all(len(left["relevant_selected"]) <= len(right["relevant_selected"])
               and len(left["core_selected"]) <= len(right["core_selected"])
               and set(left["relevant_recalled"]) <= set(right["relevant_recalled"])
               and set(right["false_selected"]) <= set(left["false_selected"])
               and set(right["unjudged_selected"]) <= set(left["unjudged_selected"])
               and (set(left["assessed"]) & set(right["recalled"])) <= set(right["assessed"])
               for left, right in zip(before["rows"], after["rows"], strict=True))


def propose(policy, diagnosis):
    """Generic finite search space; never hardcode a project, task or card ID."""
    for name, reason in (
        ("prioritize_references", "优先检索当前题面明确引用的前题，仍需单独验证原卡适用性。"),
        ("prioritize_conditions", "优先匹配原卡适用条件，减少只共享主题词的候选挤占。"),
        ("weight_rare_terms", "降低卡库共有词的影响，突出具体行为和接口术语。"),
    ):
        if not getattr(policy.recall, name):
            yield name, replace(policy, recall=replace(policy.recall, **{name: True})), reason
    if not policy.require_transfer_contract:
        yield ("require_transfer_contract", replace(policy, require_transfer_contract=True),
               "引用原卡规则并核查当前行为、适用范围和排除条件；相邻主题保持弃权。")
    statuses = Counter(item["stage"] for row in diagnosis["rows"] for item in row["diagnosis"])
    if statuses["outside_candidate_window"] and policy.candidate_limit < 32:
        yield ("candidate_limit", replace(policy, candidate_limit=min(32, policy.candidate_limit * 2)),
               "已确认适用的原卡落在候选窗口外，验证扩大召回窗口。")
    if statuses["delivery_limit"] and policy.delivery_limit < 8:
        yield ("delivery_limit", replace(policy, delivery_limit=policy.delivery_limit + 1),
               "已有适用卡通过审核却被数量上限挡住，验证多送一张原卡。")


def _encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


@contextmanager
def _session_lock(state):
    with (state / ".lock").open("a") as stream:
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ValueError("another RSI controller owns this state") from error
        try:
            yield
        finally:
            fcntl.flock(stream, fcntl.LOCK_UN)


def _implementation_identity():
    parent = Path(__file__).parent
    return {name: hashlib.sha256((parent / name).read_bytes()).hexdigest()
            for name in ("mechanism_rsi.py", "retrieval.py", "ranking.py", "store.py")}


def _export(state, name, text):
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=state,
                                     prefix=".export-", delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(text)
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
    try:
        temporary.replace(state / name)
    finally:
        temporary.unlink(missing_ok=True)


def _markdown(report):
    names = {"prioritize_references": "优先明确的前题引用", "prioritize_conditions": "优先适用条件",
             "weight_rare_terms": "提高具体少见术语的权重", "require_transfer_contract": "严格核查迁移依据",
             "candidate_limit": "扩大候选窗口", "delivery_limit": "调整送卡数量"}
    lines = ["# 记忆机制 RSI 本地回放", "",
             f"本次上限 {report['round_limit']} 轮，实际比较 {report['rounds_completed']} 个候选规则。"
             "每个候选只改变一项设置。开发数据决定下一候选，最后才查看其他仓库的校准结果。", "",
             "这些案例此前已被研究侧检查，属于回顾性校准；不构成新的盲测。", "",
             "| 次序 | 候选改动 | 为什么试 | 本地决定 |", "|---|---|---|---|"]
    for row in report["rounds"]:
        decision = "推进本地候选" if row["decision"] == "advance_local_draft" else "保留原本地规则"
        lines.append(f"| {row['round']} | {names[row['setting']]} | {row['reason']} | {decision} |")
    lines.extend(["", "原卡缺少当前问题需要的规则时，不会为了提高覆盖数而放宽为相邻主题。"
                  "缺少新判断也不能计为误选减少。", "",
                  f"正式 T 尚未运行；生产规则未被替换。后续状态为 `{report['next_action']}`。"
                  "候选方案仍需由正式执行器完成新配对、两角色送达及闭合核验，才能按修复后 T 决定是否采纳。"
                  "R 和开销只观察，源卡的既有准入条件保持不变。", "",
                  "逐卡排名、拒绝阶段、送卡 ID、输入摘要和每轮指标见同目录 `report.json`。", ""])
    return "\n".join(lines)


def search(suite, *, state: Path, rounds=10, baseline=None, writeback=None):
    """Persist every tested hypothesis, resume exactly, freeze validation until finalist.

    The local draft can advance between rounds. The production incumbent remains
    unchanged until an external, independently verified repaired-T experiment.
    """
    _validate_suite(suite)
    if type(rounds) is not int or not 1 <= rounds <= 1000:
        raise ValueError("rounds must be between 1 and 1000")
    baseline = baseline or MechanismPolicy()
    if type(baseline) is not MechanismPolicy:
        raise ValueError("baseline must be a validated mechanism policy")
    if writeback is not None and type(writeback) is not dict:
        raise ValueError("writeback audit must be a metadata object")
    identity = {"schema": SCHEMA, "suite_sha256": _digest(suite), "round_limit": rounds,
                "baseline": asdict(baseline), "writeback_sha256": _digest(writeback),
                "implementation": _implementation_identity()}
    state = Path(state)
    state.mkdir(parents=True, exist_ok=True)
    for name in ("ledger.sqlite3", ".lock", "report.json", "candidate-policy.json", "production-policy.json"):
        if (state / name).is_symlink():
            raise ValueError("state files must not be symlinks")
    with _session_lock(state), closing(sqlite3.connect(state / "ledger.sqlite3")) as db:
        db.execute("CREATE TABLE IF NOT EXISTS session (id INTEGER PRIMARY KEY, document TEXT NOT NULL)")
        db.execute("""CREATE TABLE IF NOT EXISTS rounds (
            number INTEGER PRIMARY KEY, policy_sha256 TEXT UNIQUE NOT NULL,
            proposal TEXT NOT NULL, observation TEXT, verdict TEXT)""")
        with db:
            db.execute("INSERT OR IGNORE INTO session VALUES (1, ?)", (_encoded(identity),))
        if db.execute("SELECT document FROM session WHERE id=1").fetchone()[0] != _encoded(identity):
            raise ValueError("state is pinned to another suite, baseline, audit, implementation or round limit")
        incumbent = baseline
        initial = current = measure(suite["development"], baseline)
        tried = {_digest(asdict(baseline))}
        history = []
        for number, sha, raw, observation, verdict in db.execute("SELECT * FROM rounds ORDER BY number"):
            proposal = json.loads(raw)
            candidate = MechanismPolicy.from_dict(proposal["policy"])
            if (number != len(history) + 1 or sha != _digest(asdict(candidate))
                    or proposal["policy_sha256"] != sha or proposal["from_policy"] != asdict(incumbent)
                    or (observation is None) != (verdict is None)
                    or verdict not in (None, "advance_local_draft", "retain_local_draft")):
                raise ValueError("persisted RSI round is inconsistent with its pinned parent")
            if observation is None:
                observed = measure(suite["development"], candidate)
                advanced = _preserved(current, observed) and _score(observed) > _score(current)
                verdict = "advance_local_draft" if advanced else "retain_local_draft"
                with db:
                    db.execute("UPDATE rounds SET observation=?,verdict=? WHERE number=?",
                               (_encoded(observed), verdict, number))
            else:
                observed = json.loads(observation)
            tried.add(sha)
            history.append({"round": number, **proposal, "development": observed, "decision": verdict})
            if verdict == "advance_local_draft":
                incumbent, current = candidate, observed
        while len(history) < rounds:
            proposals = [row for row in propose(incumbent, current)
                         if _digest(asdict(row[1])) not in tried]
            if not proposals:
                break
            # A hypothesis is committed before measurement. Later rounds may use
            # development feedback, never validation scores.
            name, candidate, reason = proposals[0]
            number = len(history) + 1
            sha = _digest(asdict(candidate))
            proposal = {"setting": name, "from_policy": asdict(incumbent),
                        "policy": asdict(candidate), "policy_sha256": sha, "reason": reason,
                        "prediction": "降低已知误选且不丢失已确认适用的卡，或提高相关卡召回/送达。"}
            with db:
                db.execute("INSERT INTO rounds(number,policy_sha256,proposal) VALUES (?,?,?)",
                           (number, sha, _encoded(proposal)))
            observed = measure(suite["development"], candidate)
            advanced = _preserved(current, observed) and _score(observed) > _score(current)
            verdict = "advance_local_draft" if advanced else "retain_local_draft"
            with db:
                db.execute("UPDATE rounds SET observation=?,verdict=? WHERE number=?",
                           (_encoded(observed), verdict, number))
            history.append({"round": number, **proposal, "development": observed, "decision": verdict})
            tried.add(sha)
            if advanced:
                incumbent, current = candidate, observed
        old = measure(suite["validation"], baseline)
        new = measure(suite["validation"], incumbent)
        eligible = (_preserved(old, new) and _score(new) >= _score(old)
                    and incumbent != baseline)
        contrasts = [{"case_id": left["case_id"], "baseline": left["selected"],
                      "candidate": right["selected"]}
                     for left, right in zip(old["rows"], new["rows"], strict=True)
                     if left["selected"] != right["selected"]]
        unresolved = any(row["missing_assessments"] or row["invalid_assessments"]
                         for summary in (old, new) for row in summary["rows"])
        ready = eligible and bool(contrasts) and not unresolved
        next_action = ("fresh_paired_t" if ready else "needs_assessments" if unresolved
                       else "no_distinct_payload" if eligible else "collect_new_development_evidence")
        report = {**identity, "scope": suite.get("scope", "local_development_replay"),
                  "rounds_completed": len(history), "rounds": history,
                  "stop_reason": "round_limit" if len(history) == rounds else "no_new_supported_proposal",
                  "development_baseline": initial, "development_finalist": current,
                  "validation": {"baseline": old, "finalist": new,
                                 "known_coverage_preserved": _preserved(old, new)},
                  "candidate_policy": asdict(incumbent), "production_policy": asdict(baseline),
                  "ready_for_paired_t": ready, "next_action": next_action,
                  "validation_packet_contrasts": contrasts, "coding_t_measured": False,
                  "production_promoted": False, "writeback": writeback,
                  "writeback_gate_changed": False,
                  "limits": ["Local relevance metrics do not demonstrate repaired-T gain.",
                             "Quoted mappings are assessor judgments, not proof of semantic use.",
                             "Missing assessments remain unknown; labels never generate decisions.",
                             "Inspected calibration tasks are not fresh held-out coding evaluation."]}
        for name, value in (("report.json", report), ("candidate-policy.json", report["candidate_policy"]),
                            ("production-policy.json", report["production_policy"])):
            _export(state, name, json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
        _export(state, "report.zh.md", _markdown(report))
        return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--suite", type=Path)
    source.add_argument("--calibration", action="store_true")
    parser.add_argument("--state", type=Path)
    parser.add_argument("--prepare-reviews", type=Path, help="export label-free reviewer inputs and stop")
    parser.add_argument("--reviews", type=Path, help="new independent public-only reviewer response")
    parser.add_argument("--rounds", type=int, default=10)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--writeback-audit", type=Path)
    args = parser.parse_args()
    try:
        if args.calibration:
            from .mechanism_calibration import load_calibration
            suite = load_calibration()
        else:
            suite = json.loads(args.suite.read_text(encoding="utf-8"))
        if args.prepare_reviews:
            if args.reviews or args.state:
                raise ValueError("prepare-reviews is a separate step; omit state and reviews")
            with args.prepare_reviews.open("x", encoding="utf-8") as stream:
                json.dump(review_requests(suite), stream, ensure_ascii=False, indent=2)
            print(json.dumps({"prepared": str(args.prepare_reviews), "labels_or_target_scores_exported": False}))
            return 0
        if not args.state:
            raise ValueError("search needs --state")
        if args.reviews:
            suite = attach_reviews(suite, json.loads(args.reviews.read_text(encoding="utf-8")))
        baseline = (MechanismPolicy.from_dict(json.loads(args.baseline.read_text(encoding="utf-8")))
                    if args.baseline else None)
        audit = json.loads(args.writeback_audit.read_text(encoding="utf-8")) if args.writeback_audit else None
        report = search(suite, state=args.state, rounds=args.rounds, baseline=baseline, writeback=audit)
    except (OSError, ValueError, sqlite3.Error) as error:
        sys.stderr.write(f"error: {error}\n")
        return 2
    print(json.dumps({"rounds": report["rounds_completed"], "stop": report["stop_reason"],
                      "ready_for_paired_t": report["ready_for_paired_t"], "production_promoted": False}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
