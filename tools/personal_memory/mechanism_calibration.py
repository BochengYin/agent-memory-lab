"""Load prior-only public calibration cases without loading a benchmark runtime."""

from __future__ import annotations

import json
from datetime import datetime
from hashlib import sha256
from pathlib import Path

from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import read_transferable_memory_card

from .retrieval import TaskContext
from .v2 import from_card


_ROOT = Path(__file__).resolve().parents[2]
_STUDIES = Path("artifacts/memory-rule-search")
_CL = _STUDIES / "continual-learning-bench-20261124-001"
_VIBE = _STUDIES / "vibemembench-online-20261124-001"
_CL_AUDIT = _STUDIES / "transfer-precheck-20261126-001/cl/audit.json"
_CL_PUBLIC = _CL / "preflight/official-public-manifest.json"
_CL_LEDGER = _CL / "native-001/receipt.json"
_VIBE_PLAN = _VIBE / "preflight/arm-plan-004/arm-manifest.json"
_VIBE_PUBLIC = _VIBE / "preflight/intake-004/solver-input-projection.json"
_FIXED = {
    _CL_AUDIT: "1626031ca9f1dbd12afc456d02b39d2c29f03def5cad45dabda839dc37841997",
    _CL_PUBLIC: "221f5c5c87d539864031a8ec6612c4c4aa2bcd32153136e61557f23686dc0075",
    _CL_LEDGER: "0e0de8c51b7fd5628ea1b3bec70215b9b775232561d1fc55882f8d788019760d",
    _VIBE_PLAN: "1e79b1fe4439708755fd2c23948cb4fb064d764e8903ecd61eec8adaa7752a63",
    _VIBE_PUBLIC: "d26cf9628b4dfc0c589544956dde4dbfc508aacf08555eaf1df7483dec7273ad",
}
_DOCTRINE = "eslint__doctrine-134"
_DOCTRINE_WRONG_SOURCE = "eslint__doctrine-139"
_DOCTRINE_REQUEST_SHA = "5aa9114fa697b02696965ba0820148ec26a8f1919ab25b94839ae3e281cc5205"
_DOCTRINE_RESULT_SHA = "c54951a777553f4681d6ef63fe8c0900c9f414606aed4fe3f96ea600a04b6320"
# Slot, source result digest, admitted card file digest, from the frozen ledger.
_DOCTRINE_SOURCES = (
    (11, "47fc0440af2bcbc01b5e0420338033ced209f4197cbaeb1da70e061e9b552447",
     "4c42fd17b94be123478c1d342356a9b17ff446ee83ec91123fd8c7c91024abe4"),
    (12, "c97c33cd0bfa81f35bd98e429984a4789aff9b147d21680b715000dd79c845fa",
     "f89858e31fdf1092592098317ce54f8d6e0c0662d5003ae4f8a7a45ed17a831e"),
    (15, "f4a299f7bc0004677fbe841b215a8bcb55320cfa467c745f9feed418de3c57e7",
     "f987a5c6a6dc8497b315fcb01ac3b56cb2f0c9f7ef6c1a3752cdb2733edf1ecf"),
    (16, "60032ac6c2313ed4d28d2185fa8f8d3823ea4a5a4674be07fb3661348374eee8",
     "b64543d6433ddeb4c7850e40840789859ee0fb1e0b3d502a1c7f58a7522eb894"),
    (17, "d01031cb57ef96d33bdb5e34bdc2642d9e19e348cb01bffb95285ee2dd460058",
     "ad62d383f07de14ee2caff68bd878da46734777a1c626a5116f5a26a7a9b5825"),
)
# Clear negative pairs from the public relevance review. Other non-positive
# edges remain unknown instead of inheriting the historical judge's verdict.
_CL_NEGATIVES = {
    ("jazzband__tablib-613", "jazzband__tablib-584"),
    ("jd__tenacity-609", "jd__tenacity-597"),
    ("jd__tenacity-628", "jd__tenacity-614"),
}
# The public bounds establish the supporting rule for this pair. Other partial
# matches can be recall positives while their delivery suitability stays unknown.
_CL_CONFIRMED_DELIVERY = {("jd__tenacity-609", "jd__tenacity-606")}


def _need(condition, reason):
    if not condition:
        raise ValueError(reason)


def _pinned(root, relative, expected):
    path = root / relative
    _need(path.is_file() and path.resolve() == path and path.stat().st_size <= 32 * 1024 * 1024,
          f"calibration input unavailable: {relative}")
    raw = path.read_bytes()
    _need(sha256(raw).hexdigest() == expected, f"calibration digest differs: {relative}")
    return path, raw


def _json(root, relative, expected=None):
    return json.loads(_pinned(root, relative, expected or _FIXED[relative])[1])


def _context(repository, task, base, question, expected):
    _need(sha256(question.encode()).hexdigest() == expected, f"public calibration prompt changed: {task}")
    # Every included question fits the existing objective bound verbatim.
    value = {"repository": repository, "task_id": task, "revision": base,
             "objective": question, "evidence": []}
    TaskContext.from_dict(value)
    return value


def _record(root, relative, raw_sha, content_sha, repository, revision):
    path, _ = _pinned(root, relative, raw_sha)
    card = read_transferable_memory_card(path.parent, path.name)
    _need(card.content_sha256 == content_sha and card.source_revision == revision,
          "calibration card differs from the original admitted card")
    return from_card(card, repository, "repository")


def _decision(record, question, *, verdict, source_quote, current_quote, coverage, reason,
              scope, exclusion, action):
    """Keep the fixture assessor independent from the outcome label table."""
    _need(source_quote in record.rule and current_quote in question, "calibration quote did not match evidence")
    return {"memory_id": record.memory_id, "verdict": verdict, "reason": reason, "action": action,
            "evidence": [{"evidence_id": "task", "quote": current_quote}], "transfer": {
                "rule_quote": source_quote, "coverage": coverage,
                "scope": {"status": scope[0], "reason": scope[1]},
                "exclusion": {"status": exclusion[0], "reason": exclusion[1]}, "mechanism": reason,
            }}


def _cl_assessments(target, source, record, question):
    if (target, source) == ("jazzband__tablib-613", "jazzband__tablib-595"):
        return _decision(
            record, question, verdict="uncertain", coverage="supporting",
            source_quote="choose an ODS value attribute and its lexical encoding from the cell's declared type",
            current_quote="When saving data containing the empty string to ODS format, the resulting ODS file is not loadable by tablib.",
            reason="Compare the attribute used for the declared cell type after a round trip. The recorded encoding examples cover temporal cells.",
            scope=("unknown", "The current issue demonstrates a text cell; the source trigger describes temporal cells."),
            exclusion=("unknown", "The public symptom does not establish which recorded encoding branch applies."),
            action="Inspect the declared cell type and value attribute in an export/reload check of the public example.",
        )
    if (target, source) == ("jd__tenacity-609", "jd__tenacity-606"):
        return _decision(
            record, question, verdict="applicable", coverage="supporting",
            source_quote="Composition between retry_base strategies preserves reflected dispatch.",
            current_quote="return other.__ror__(self)",
            reason="Check that flattening a same-kind chain still preserves reflected dispatch for strategy operands.",
            scope=("established", "The public example combines synchronous built-in retry strategies."),
            exclusion=("clear", "The example combines synchronous built-in retry strategies."),
            action="Check reflected dispatch and left-to-right evaluation when flattening a synchronous strategy chain.",
        )
    return None


def _historical(record, status, *, rank=None):
    historical_verdict = {"selected": "applicable", "not_applicable": "not_applicable", "uncertain": "uncertain"}
    return {"memory_id": record.memory_id, "verdict": historical_verdict.get(status),
            "original_status": status, "rank": rank, "replayable_decision": False}


def _legacy_projection(decisions):
    """Present today's independent review to the legacy validation interface."""
    return [{key: value for key, value in decision.items() if key != "transfer"}
            for decision in decisions]


def _cl_cases(root):
    audit = _json(root, _CL_AUDIT)
    public = {row["instance_id"]: row for row in _json(root, _CL_PUBLIC)["public_tasks"]}
    results = {row["task"]: row for row in _json(root, _CL_LEDGER)["results"] if row["arm"] == "memory"}
    cache = {}
    for row in audit["rows"]:
        target, repository = row["instance_id"], row["repository"]
        current = public[target]
        question = current["problem_statement"]
        context = _context(repository, "seq-" + target.rsplit("-", 1)[1],
                           current["base_commit"], question, row["public_question_sha256"])
        records, labels, assessments, baseline, citations = [], [], [], [], []
        _need(len(row["bank_before"]) == len(results[target]["bank_before"]), "CL audit lost original bank entries")
        for entry, origin in zip(row["bank_before"], results[target]["bank_before"], strict=True):
            sid = entry["source_instance_id"]
            earlier = public[sid]
            path = _CL / entry["source_card_file"]
            _need(entry["source_position"] < row["position"] and earlier["repo"] == repository
                  and datetime.fromisoformat(earlier["created_at"]) < datetime.fromisoformat(current["created_at"]),
                  "CL audit contains a future or cross-repository card")
            _need(entry["source_card_content_sha256"] == origin["card_sha256"]
                  and results[sid]["writeback"]["status"] == "admitted", "CL card lacks original admission")
            if sid not in cache:
                cache[sid] = _record(root, path, entry["source_card_raw_sha256"], origin["card_sha256"],
                                     repository, earlier["base_commit"])
            record = cache[sid]
            records.append(record.to_dict())
            baseline.append(_historical(record, entry["original_applicability"], rank=entry["rank"]))
            relevance = entry["relevance"]
            partial_coverage = "diagnostic" if target == "jd__tenacity-615" else "guard"
            coverage = {"direct": "core", "partial": partial_coverage}.get(relevance, "none")
            verdict = ("applicable" if coverage in ("core", "guard") else
                       "inapplicable" if (target, sid) in _CL_NEGATIVES else "unknown")
            delivery_verdict = ("applicable" if (target, sid) in _CL_CONFIRMED_DELIVERY else
                                "inapplicable" if verdict == "inapplicable" else "unknown")
            labels.append({"memory_id": record.memory_id, "verdict": verdict,
                           "delivery_verdict": delivery_verdict, "coverage": coverage,
                           "reason": entry["reason"]})
            if decision := _cl_assessments(target, sid, record, question):
                assessments.append(decision)
            citations.append({"memory_id": record.memory_id, "source_instance_id": sid,
                              "source_position": entry["source_position"], "card_path": str(path),
                              "card_sha256": entry["source_card_raw_sha256"],
                              "content_sha256": entry["source_card_content_sha256"]})
        yield {"case_id": f"cl:{target}", "context": context, "records": records, "labels": labels,
               "assessments": _legacy_projection(assessments), "strict_assessments": assessments,
               "baseline_assessments": baseline,
               "provenance": {"target_position": row["position"], "public_question_sha256": row["public_question_sha256"],
                              "bank_kind": "original_admitted_same_repository", "card_inputs": citations,
                              "historical_received_by_role": row["original_received_by_role"],
                              "source_without_card": row["topic_link_from_unwritten_card"]}}


def _vibe_slot(slot, filename):
    return _VIBE / f"native-001/arm-{slot:05d}" / filename


def _doctrine_case(root):
    plan = _json(root, _VIBE_PLAN)
    public = _json(root, _VIBE_PUBLIC)["tasks"]
    flat = [(row, arm) for row in plan["rows"] for arm in row["arms"]]
    current, arm = flat[18]
    _need(current["instance_id"] == _DOCTRINE and arm["condition"] == "ACQUIRE_FRESH_HISTORY",
          "Doctrine calibration target differs from original schedule")
    request = _json(root, _vibe_slot(19, "request.json"), _DOCTRINE_REQUEST_SHA)
    result = _json(root, _vibe_slot(19, "result.json"), _DOCTRINE_RESULT_SHA)
    encoded = json.dumps(request, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    _need(result["request_sha256"] == sha256(encoded).hexdigest() and result["stop"] is None
          and request["arm_id"] == result["arm_id"] == arm["arm_id"], "Doctrine target was not verified closed")
    question = public[_DOCTRINE]["problem_statement"]
    context = _context(current["repository"], _DOCTRINE, current["base_commit"], question,
                       current["public_question_sha256"])
    records, labels, assessments, baseline, citations, offers = [], [], [], [], [], []
    for slot, result_sha, card_sha in _DOCTRINE_SOURCES:
        row, source_arm = flat[slot - 1]
        source = row["instance_id"]
        _need(source in arm["allowed_same_repository_source_ids"] and row["position"] < current["position"]
              and row["repository"] == current["repository"]
              and datetime.fromisoformat(row["available_from_utc"]) < datetime.fromisoformat(current["available_from_utc"]),
              "Doctrine card source is outside original history")
        prior = _json(root, _vibe_slot(slot, "result.json"), result_sha)
        offer = prior["written_card"]
        _need(offer["instance_id"] == source and prior["arm_id"] == source_arm["arm_id"]
              and prior["admission"]["status"] == "admitted" and prior["capture_unchanged"] is True,
              "Doctrine source lacks original admitted card")
        path = _vibe_slot(slot, "memory-card.json")
        record = _record(root, path, card_sha, offer["card_sha256"], current["repository"], row["base_commit"])
        offers.append(offer)
        records.append(record.to_dict())
        wrong = source == _DOCTRINE_WRONG_SOURCE
        # A fresh public-only review found that the example's literal CRLF and
        # following @returns could support a tag-boundary check. Prior review
        # disputed relevance to caption extraction. Keep that disagreement out
        # of hard-negative metrics; neither review establishes a T effect.
        verdict = "unknown"
        labels.append({"memory_id": record.memory_id, "verdict": verdict, "delivery_verdict": verdict,
                       "coverage": "none", "reason": ("The card governs CRLF counting and comment unwrapping; "
                       "caption extraction is new, while a new reviewer proposes preserving the CRLF @returns boundary. "
                       "Reviewers disagree on sufficient current applicability; retain UNKNOWN.") if wrong else "No independent label.",
                       **({"review_disagreement": True} if wrong else {})})
        if wrong:
            assessments.append(_decision(
                record, question, verdict="not_applicable", coverage="adjacent",
                source_quote="treat CRLF as one logical line break in both cursor advancement and tag-boundary scanning",
                current_quote="it's valid to caption an example tag with `<caption>...</caption>`",
                reason="The card gives a newline accounting rule. The issue requests extracting a caption from an example tag.",
                scope=("contradicted", "The issue reproduces caption recognition without line-number drift or unwrap failure."),
                exclusion=("unknown", "The caption example does not identify the conditions for the recorded newline behavior."),
                action=None,
            ))
            _need(result["selected_card"] == offer and result["received_cards"] == {
                "implementation": [offer], "review": [offer]}, "Doctrine original two-role delivery differs")
            baseline.append(_historical(record, "selected"))
        citations.append({"memory_id": record.memory_id, "source_instance_id": source,
                          "source_position": row["position"], "card_path": str(path), "card_sha256": card_sha,
                          "content_sha256": offer["card_sha256"], "source_result_sha256": result_sha})
    _need(request["offered_cards"] == offers, "Doctrine bank differs from original request")
    return {"case_id": f"vibe:{_DOCTRINE}", "context": context, "records": records, "labels": labels,
            "assessments": _legacy_projection(assessments), "strict_assessments": assessments,
            "baseline_assessments": baseline,
            "provenance": {"target_position": current["position"], "public_question_sha256": current["public_question_sha256"],
                           "bank_kind": "original_admitted_same_repository", "card_inputs": citations,
                           "original_request_sha256": _DOCTRINE_REQUEST_SHA, "original_result_sha256": _DOCTRINE_RESULT_SHA,
                           "historical_received_by_role": {role: [card["instance_id"] for card in cards]
                                                           for role, cards in result["received_cards"].items()}}}


def load_calibration(root: Path = _ROOT) -> dict:
    """Return repository-disjoint retrospective splits and independently bound observations."""
    root = Path(root).resolve(strict=True)
    cases = list(_cl_cases(root))
    development = [case for case in cases if case["context"]["repository"] == "jazzband/tablib"]
    validation = [case for case in cases if case["context"]["repository"] == "jd/tenacity"]
    _need(len(development) == 7 and len(validation) == 9, "original CL calibration population changed")
    validation.append(_doctrine_case(root))
    return {"schema": "personal-memory/mechanism-calibration/v1",
            "scope": "retrospective_development_calibration", "development": development, "validation": validation,
            "provenance": {"input_sha256_by_path": {str(path): pin for path, pin in _FIXED.items()},
                           "label_scope": {"verdict": "recall relevance", "delivery_verdict": "public scope established for delivery"},
                           "assessment_scope": "separately authored public-review decisions; omitted when unavailable",
                           "legacy_projection_scope": "same current public-review decisions without transfer metadata",
                           "historical_assessment_scope": "observed verdict or selection only; not a replayable decision batch"}}
