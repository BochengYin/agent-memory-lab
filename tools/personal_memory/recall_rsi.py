"""Search generic recall policies with repository-disjoint validation."""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict, dataclass, fields, replace
from fractions import Fraction
from pathlib import Path

from .delivery_rsi import propose_delivery
from .ranking import RecallPolicy, _is_explicit, _issue_references, recall_ranked
from .retrieval import TaskContext, _digest, _visible, retrieve
from .store import MemoryRecord

_EXPLANATIONS = {
    "prioritize_references": "Prioritize explicit project-scoped references to earlier tasks.",
    "prioritize_conditions": "Rank overlap with applicability conditions before topic overlap.",
    "weight_rare_terms": "Give more weight to terms found in fewer records in the current bank.",
}


@dataclass(frozen=True)
class RecallCase:
    context: TaskContext
    records: tuple[MemoryRecord, ...]
    applicable: frozenset[str]
    inapplicable: frozenset[str] = frozenset()
    delivery_assessment: dict | None = None
    historical_delivery: tuple[str, ...] | None = None

    def __post_init__(self):
        if type(self.records) is not tuple or any(type(record) is not MemoryRecord for record in self.records):
            raise ValueError("calibration cases need an immutable bank of validated records")
        if (type(self.applicable) is not frozenset or type(self.inapplicable) is not frozenset
                or self.applicable & self.inapplicable or not (self.applicable or self.inapplicable)):
            raise ValueError("calibration needs explicit, non-conflicting applicability labels")
        visible = {record.memory_id for record in self.records if _visible(record, self.context)}
        if not (self.applicable | self.inapplicable) <= visible:
            raise ValueError("calibration labels must name an in-scope record")
        if self.delivery_assessment is not None and (
            type(self.delivery_assessment) is not dict
            or set(self.delivery_assessment) != {"request_sha256", "decisions"}
        ):
            raise ValueError("delivery assessment must be a context-bound decision batch")
        delivered = self.historical_delivery
        if delivered is not None and (
            type(delivered) is not tuple or any(type(item) is not str for item in delivered)
            or len(delivered) != len(set(delivered)) or not set(delivered) <= visible
        ):
            raise ValueError("historical delivery must use unique and in-scope cards")

    @classmethod
    def from_dict(cls, value: object) -> RecallCase:
        required = {"context", "records", "applicable", "inapplicable"}
        optional = {"delivery_assessment", "historical_delivery"}
        if type(value) is not dict or not required <= set(value) <= required | optional:
            raise ValueError("each suite row needs context, records, applicable and inapplicable")
        for name in ("records", "applicable", "inapplicable"):
            if type(value[name]) is not list:
                raise ValueError(f"{name} must be an array")
        if any(type(item) is not str for key in ("applicable", "inapplicable") for item in value[key]):
            raise ValueError("applicability labels must use record content IDs")
        delivered = value.get("historical_delivery")
        if delivered is not None and type(delivered) is not list:
            raise ValueError("historical_delivery must be an array")
        return cls(TaskContext.from_dict(value["context"]),
                   tuple(MemoryRecord.from_dict(item) for item in value["records"]),
                   frozenset(value["applicable"]), frozenset(value["inapplicable"]),
                   value.get("delivery_assessment"), tuple(delivered) if delivered is not None else None)


def _measure(cases, policy, limit):
    rows = []
    reciprocal = Fraction(0)
    exposure = []
    for case in cases:
        context = case.context
        request = recall_ranked(case.records, context, policy=policy, limit=limit)
        ids = tuple(item.record.memory_id for item in request.candidates)
        exposure.append(ids)
        first = ids[0] if ids else None
        rank = next((i for i, memory_id in enumerate(ids, 1) if memory_id in case.applicable), None)
        if rank is not None:
            reciprocal += Fraction(1, rank)
        rows.append({"repository": context.repository, "task_id": context.task_id,
                     "applicable_record_count": len(case.applicable), "first_applicable_rank": rank,
                     "top_is_known_inapplicable": first in case.inapplicable,
                     "count_candidates": len(ids)})
    positives = sum(bool(case.applicable) for case in cases)
    hit1 = sum(row["first_applicable_rank"] == 1 for row in rows)
    hitk = sum(row["first_applicable_rank"] is not None for row in rows)
    bad = sum(row["top_is_known_inapplicable"] for row in rows)
    report = {"tasks": len(rows), "positive_tasks": positives, "hit_at_1": hit1,
              "hit_at_limit": hitk, "mean_reciprocal_rank": float(reciprocal / positives),
              "known_inapplicable_at_1": bad, "rows": rows}
    return (hitk, hit1, reciprocal, -bad), report, tuple(exposure)


def _cohort_identity(cases) -> str:
    return _digest([
        {"context": asdict(case.context), "bank": [record.memory_id for record in case.records],
         "applicable": sorted(case.applicable), "inapplicable": sorted(case.inapplicable),
         **({"delivery_assessment": case.delivery_assessment} if case.delivery_assessment else {}),
         **({"historical_delivery": case.historical_delivery} if case.historical_delivery is not None else {})}
        for case in cases
    ])


def _diagnose_delivery(cases, policy, limit: int, delivery_limit: int) -> tuple[dict, list[dict]]:
    requests = []
    rows = []
    stale = 0
    for case in cases:
        request = recall_ranked(case.records, case.context, policy=policy, limit=limit)
        assessment = case.delivery_assessment
        if assessment is not None and assessment["request_sha256"] != request.request_sha256:
            stale += 1
            assessment = None
        requests.append((request, assessment))
        result = retrieve(request, assessment, limit=delivery_limit)
        ranks = {item.record.memory_id: index for index, item in enumerate(request.candidates, start=1)}
        statuses = {item["memory_id"]: item["status"] for item in result["audit"]}
        delivered = case.historical_delivery
        for record in case.records:
            memory_id = record.memory_id
            if memory_id not in case.applicable:
                continue
            rank = ranks.get(memory_id)
            status = statuses.get(memory_id, "outside_candidate_window")
            action = {
                "outside_candidate_window": "repair_candidate_recall",
                "unassessed": "obtain_context_bound_assessment",
                "delivery_limit": "evaluate_delivery_limit",
                "selected": "verify_receipt_and_measure_paired_t",
            }.get(status, "review_applicability_judgment")
            rows.append({"repository": case.context.repository, "task_id": case.context.task_id,
                         "source_task_id": record.source.task_id, "memory_id": memory_id,
                         "request_sha256": request.request_sha256, "candidate_rank": rank,
                         "retrieval_status": status, "next_action": action,
                         "historically_delivered": memory_id in delivered if delivered is not None else None})
        if not case.applicable:
            rows.append({"repository": case.context.repository, "task_id": case.context.task_id,
                         "next_action": "establish_applicability_if_needed"})
    delivery = propose_delivery(requests, current_limit=delivery_limit)
    return ({**delivery, "stale_assessments": stale,
             "tasks_with_multiple_labeled_cards": sum(len(case.applicable) > 1 for case in cases)}, rows)


def _replay_reference_repair(cases, rows, policy, limit: int) -> dict | None:
    """Check an explicit prior-task link when old delivery missed it and current ranking buries it."""
    if policy.prioritize_references:
        return None
    tasks = {(case.context.repository, case.context.task_id): case for case in cases}
    triggers = []
    for row in rows:
        if row.get("historically_delivered") is not False or row["candidate_rank"] == 1:
            continue
        case = tasks[(row["repository"], row["task_id"])]
        record = next(record for record in case.records if record.memory_id == row["memory_id"])
        references = _issue_references(case.context.objective, case.context.repository)
        if _is_explicit(record, case.context, references):
            triggers.append(row)
    if not triggers:
        return None

    trial = replace(policy, prioritize_references=True)
    _, before, _ = _measure(cases, policy, limit)
    _, after, _ = _measure(cases, trial, limit)
    changes = []
    for row in triggers:
        case = tasks[(row["repository"], row["task_id"])]
        request = recall_ranked(case.records, case.context, policy=trial, limit=limit)
        rank = next((i for i, item in enumerate(request.candidates, start=1)
                     if item.record.memory_id == row["memory_id"]), None)
        changes.append({"repository": row["repository"], "task_id": row["task_id"],
                        "source_task_id": row["source_task_id"], "memory_id": row["memory_id"],
                        "before_rank": row["candidate_rank"], "after_rank": rank,
                        "trial_request_sha256": request.request_sha256})
    return {"setting": "prioritize_references", "policy": asdict(trial),
            "reason": "A missed prior card is explicitly linked by the current task. Test prioritizing exact links.",
            "scope": "retrospective_diagnostic_replay", "adopted": False, "changes": changes,
            "before_hit_at_1": before["hit_at_1"], "after_hit_at_1": after["hit_at_1"],
            "positive_tasks": before["positive_tasks"],
            "request_reassessment_required": True, "paired_t_measured": False}


def search(development, validation, *, rounds: int = 10, limit: int = 8,
           delivery_limit: int = 1) -> dict:
    """Tune only on development results, then evaluate one finalist on held-out repos."""
    if type(rounds) is not int or rounds < 1:
        raise ValueError("rounds must be a positive integer")
    if type(limit) is not int or not 1 <= limit <= 32:
        raise ValueError("candidate limit must be between 1 and 32")
    if type(delivery_limit) is not int or not 1 <= delivery_limit <= 8:
        raise ValueError("delivery limit must be between 1 and 8")
    development, validation = tuple(development), tuple(validation)
    groups = []
    for cohort in (development, validation):
        coordinates = {(case.context.repository.casefold(), case.context.task_id) for case in cohort}
        if len(coordinates) != len(cohort) or not any(case.applicable for case in cohort):
            raise ValueError("each cohort needs unique targets and at least one labeled positive")
        groups.append({repo for repo, _ in coordinates})
    if groups[0] & groups[1]:
        raise ValueError("development and validation repositories must be disjoint")

    baseline = incumbent = RecallPolicy()
    score, starting, baseline_exposure = _measure(development, incumbent, limit)
    tried = {incumbent}
    previous_exposures = {baseline_exposure}
    history = []
    development_summary = starting
    for number in range(1, rounds + 1):
        rank_issues = [row["task_id"] for row in development_summary["rows"]
                       if ((row["applicable_record_count"] and row["first_applicable_rank"] != 1)
                           or row["top_is_known_inapplicable"])]
        if not rank_issues:
            break
        comparisons = []
        eligible = []
        for field in fields(RecallPolicy):
            name = field.name
            candidate = replace(incumbent, **{name: not getattr(incumbent, name)})
            if candidate in tried:
                continue
            tried.add(candidate)
            metrics, summary, exposure = _measure(development, candidate, limit)
            repeated = exposure in previous_exposures
            previous_exposures.add(exposure)
            comparisons.append({"setting": name, "policy": asdict(candidate),
                                "reason": _EXPLANATIONS[name], "distinct_exposure": not repeated,
                                "development": summary})
            if not repeated and metrics > score:
                eligible.append((metrics, candidate, summary))
        winner = max(eligible, key=lambda row: row[0]) if eligible else None
        history.append({"round": number, "diagnosed_tasks": rank_issues, "comparisons": comparisons,
                        "advance": asdict(winner[1]) if winner else None})
        if winner is None:
            break
        score, incumbent, development_summary = winner

    old_score, old_eval, _ = _measure(validation, baseline, limit)
    new_score, new_eval, _ = _measure(validation, incumbent, limit)
    coverage_preserved = all(
        left["first_applicable_rank"] is None or right["first_applicable_rank"] is not None
        for left, right in zip(old_eval["rows"], new_eval["rows"], strict=True)
    )
    verified = new_score > old_score and coverage_preserved
    validated_policy = incumbent if verified else baseline
    cases = development + validation
    delivery, diagnostics = _diagnose_delivery(cases, validated_policy, limit, delivery_limit)
    reference_replay = _replay_reference_repair(cases, diagnostics, validated_policy, limit)
    return {"schema": "personal-memory/recall-rsi/v1", "round_limit": rounds,
            "candidate_limit": limit, "rounds": history, "development_baseline": starting,
            "development_sha256": _cohort_identity(development),
            "validation_sha256": _cohort_identity(validation),
            "finalist_policy": asdict(incumbent), "validated_policy": asdict(validated_policy),
            "validated_improvement": verified,
            "validation": {"baseline": old_eval, "finalist": new_eval,
                           "per_task_coverage_preserved": coverage_preserved},
            "delivery_search": delivery,
            "diagnosis": {"rows": diagnostics, "reference_replay": reference_replay,
                          "delivery_limit_trials": [entry for entry in delivery["proposals"]
                                                   if entry["status"] == "ready_for_paired_t"]},
            "metrics_scope": "rank of existing manually labeled applicable memory; no coding T/R"}


def _read_suite(path: Path):
    with path.open(encoding="utf-8") as stream:
        document = json.load(stream)
    if type(document) is not dict or set(document) != {"development", "validation"}:
        raise ValueError("suite requires development and validation arrays")
    if any(type(document[key]) is not list for key in ("development", "validation")):
        raise ValueError("development and validation must be arrays")
    return tuple(RecallCase.from_dict(row) for row in document["development"]), tuple(
        RecallCase.from_dict(row) for row in document["validation"]
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--suite", type=Path)
    source.add_argument("--sealed-replay", action="store_true")
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--rounds", type=int, default=10)
    parser.add_argument("--candidate-limit", type=int, default=8)
    parser.add_argument("--delivery-limit", type=int, default=1, help="incumbent delivery limit")
    args = parser.parse_args()
    try:
        if args.sealed_replay:
            from .recall_calibration import load_calibration

            development, validation = load_calibration()
        else:
            development, validation = _read_suite(args.suite)
        result = search(development, validation, rounds=args.rounds, limit=args.candidate_limit,
                        delivery_limit=args.delivery_limit)
        args.output.mkdir(parents=True, exist_ok=False)
        for name, data in (("report.json", result), ("policy.json", result["validated_policy"])):
            with (args.output / name).open("x", encoding="utf-8") as stream:
                json.dump(data, stream, ensure_ascii=False, indent=2)
                stream.write("\n")
    except (OSError, ValueError) as error:
        sys.stderr.write(f"error: {error}\n")
        return 2
    print(json.dumps({"validated_improvement": result["validated_improvement"],
                      "policy": result["validated_policy"], "rounds": len(result["rounds"])}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
