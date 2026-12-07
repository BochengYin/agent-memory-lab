from copy import deepcopy
from dataclasses import asdict, replace
import json

import pytest

from tools.personal_memory.__main__ import main
from tools.personal_memory.mechanism_rsi import MechanismPolicy, attach_reviews, measure, review_requests, search
from tools.personal_memory.retrieval import TaskContext, retrieve
from tools.personal_memory.store import MemoryRecord, MemorySource, PersonalMemoryStore


def _record(repo, task, concepts):
    return MemoryRecord(
        "lesson", "repository", "Preserve callback order.", "When callbacks are composed.",
        "Do not apply to unordered callbacks.", "Compare observable callback order.", concepts,
        MemorySource("task", "closed-source.json", "Source checks passed.", repo,
                     "earlier-base", task, True, True),
    )


def _case(repo):
    decoy = _record(repo, "11", ("parser", "command"))
    positive = _record(repo, "12", ("callbacks",))
    context = TaskContext(repo, "later", "later-base", "Fix command parser after #12.", ())
    decision = {"memory_id": positive.memory_id, "verdict": "applicable",
                "reason": "The explicit earlier task supplies the callback ordering check.",
                "action": "Compare callback order.",
                "evidence": [{"evidence_id": "task", "quote": "after #12"}]}
    strict = {**decision, "transfer": {
        "rule_quote": positive.rule,
        "scope": {"status": "established", "reason": "The current public example composes callbacks."},
        "exclusion": {"status": "clear", "reason": "The current public example specifies an order."},
        "coverage": "supporting", "mechanism": "Use the recorded ordering invariant as a check.",
    }}
    negative = {"memory_id": decoy.memory_id, "verdict": "not_applicable",
                "reason": "The shared parser topic does not establish the callback contract.",
                "action": None, "evidence": []}
    strict_negative = {**negative, "transfer": {
        "rule_quote": decoy.rule,
        "scope": {"status": "unknown", "reason": "No current callback path is established."},
        "exclusion": {"status": "unknown", "reason": "Ordering prerequisites remain unknown."},
        "coverage": "adjacent", "mechanism": "No concrete current use is established.",
    }}
    return {"case_id": repo, "context": {**asdict(context), "evidence": []},
            "records": [decoy.to_dict(), positive.to_dict()],
            "labels": [{"memory_id": positive.memory_id, "verdict": "applicable"},
                       {"memory_id": decoy.memory_id, "verdict": "inapplicable"}],
            "assessments": [negative, decision], "strict_assessments": [strict_negative, strict]}


def _suite():
    return {"development": [_case("team/dev")], "validation": [_case("team/validation")]}


def test_loop_resumes_the_same_trials_and_only_exports_a_local_candidate(tmp_path):
    baseline = MechanismPolicy(candidate_limit=1)
    suite = _suite()
    first = search(suite, state=tmp_path, rounds=10, baseline=baseline)
    first_raw = (tmp_path / "report.json").read_bytes()
    second = search(suite, state=tmp_path, rounds=10, baseline=baseline)
    assert first == second
    assert first_raw == (tmp_path / "report.json").read_bytes()
    assert first["rounds_completed"] < 10
    assert first["rounds"][0]["setting"] == "prioritize_references"
    assert first["rounds"][0]["decision"] == "advance_local_draft"
    assert first["production_policy"] == asdict(baseline)
    assert first["production_promoted"] is first["coding_t_measured"] is False
    assert first["ready_for_paired_t"] is True
    assert len(first["validation_packet_contrasts"]) == 1
    assert first["validation"]["finalist"]["relevant_selected"] == 1
    for row in first["rounds"]:
        old, new = row["from_policy"], row["policy"]
        changes = sum(old[key] != new[key] for key in old)
        assert changes == 1


def test_labels_never_create_applicability_judgments(tmp_path):
    suite = _suite()
    for case in suite["development"] + suite["validation"]:
        case.pop("assessments")
        case.pop("strict_assessments")
    result = search(suite, state=tmp_path, rounds=10, baseline=MechanismPolicy(candidate_limit=1))
    assert result["ready_for_paired_t"] is False
    assert result["development_finalist"]["relevant_selected"] == 0
    assert result["development_finalist"]["missing_assessments"] == 1


def test_recall_clue_without_confirmed_scope_is_diagnosed_as_unknown_delivery():
    case = _case("team/dev")
    case["labels"][0]["delivery_verdict"] = "unknown"
    result = measure([case], MechanismPolicy())
    row = result["rows"][0]
    assert result["relevant_recalled"] == 1
    assert result["relevant_selected"] == 0
    assert result["unjudged_selected"] == 1
    assert any(item["stage"] == "applicability_not_established" for item in row["diagnosis"])


def test_missing_strict_reviews_cannot_be_rewarded_as_fewer_false_deliveries(tmp_path):
    suite = _suite()
    for case in suite["development"] + suite["validation"]:
        card = MemoryRecord.from_dict(case["records"][0])
        case["assessments"] = [{"memory_id": card.memory_id, "verdict": "applicable",
                               "reason": "Adjacent theme was called applicable by a weak reviewer.",
                               "action": "Inspect parser behavior.",
                               "evidence": [{"evidence_id": "task", "quote": "command parser"}]}]
        case["strict_assessments"] = []
    result = search(suite, state=tmp_path, rounds=10)
    strict = next(row for row in result["rounds"] if row["setting"] == "require_transfer_contract")
    assert strict["development"]["false_selected"] == 0
    assert strict["decision"] == "retain_local_draft"
    assert result["ready_for_paired_t"] is False


def test_no_distinct_validation_packet_cannot_be_called_ready(tmp_path):
    suite = _suite()
    suite["validation"][0]["assessments"] = []
    suite["validation"][0]["strict_assessments"] = []
    result = search(suite, state=tmp_path, rounds=10, baseline=MechanismPolicy(candidate_limit=1))
    assert result["candidate_policy"] != result["production_policy"]
    assert result["ready_for_paired_t"] is False
    assert result["validation_packet_contrasts"] == []


def test_unreviewed_baseline_cannot_create_a_real_empty_packet_contrast(tmp_path):
    suite = _suite()
    suite["validation"][0]["assessments"].pop(0)
    result = search(suite, state=tmp_path, rounds=10, baseline=MechanismPolicy(candidate_limit=1))
    assert result["validation_packet_contrasts"]
    assert result["ready_for_paired_t"] is False
    assert result["next_action"] == "needs_assessments"


@pytest.mark.parametrize("field", ["suite", "audit", "implementation"])
def test_resume_rejects_changed_inputs_or_implementation(tmp_path, monkeypatch, field):
    suite = _suite()
    search(suite, state=tmp_path)
    extra = {}
    if field == "suite":
        suite["scope"] = "changed"
    elif field == "audit":
        extra["writeback"] = {"written": 2}
    else:
        monkeypatch.setattr("tools.personal_memory.mechanism_rsi._implementation_identity", lambda: {})
    with pytest.raises(ValueError, match="state is pinned"):
        search(suite, state=tmp_path, **extra)


@pytest.mark.parametrize("where", ["label", "assessment", "outside_window"])
def test_bad_inputs_fail_before_a_pending_trial_is_persisted(tmp_path, where):
    suite = deepcopy(_suite())
    case = suite["development"][0]
    if where == "label":
        case["labels"][0]["memory_id"] = []
    elif where == "assessment":
        case["assessments"][0]["memory_id"] = []
    else:
        case["assessments"][0]["unexpected"] = "bad shape"
    with pytest.raises(ValueError):
        search(suite, state=tmp_path, baseline=MechanismPolicy(candidate_limit=1))
    assert not (tmp_path / "ledger.sqlite3").exists()


def test_cross_repository_validation_is_required(tmp_path):
    suite = _suite()
    suite["validation"] = [deepcopy(suite["development"][0])]
    suite["validation"][0]["case_id"] = "second"
    suite["validation"][0]["context"]["task_id"] = "other"
    with pytest.raises(ValueError, match="repositories must be disjoint"):
        search(suite, state=tmp_path)


def test_cli_policy_applies_to_candidates_and_delivery_with_original_card_only(tmp_path, capsys):
    case = _case("team/live")
    store_path = tmp_path / "memory.sqlite3"
    store = PersonalMemoryStore(store_path)
    for data in case["records"]:
        store.remember(MemoryRecord.from_dict(data))
    policy = MechanismPolicy(require_transfer_contract=True)
    policy_path, context_path = tmp_path / "policy.json", tmp_path / "context.json"
    policy_path.write_text(json.dumps(asdict(policy)))
    context_path.write_text(json.dumps(case["context"]))
    flags = ["--context", str(context_path), "--mechanism-policy", str(policy_path)]
    assert main(["--store", str(store_path), "candidates", *flags]) == 0
    request = json.loads(capsys.readouterr().out)
    assert "rule_quote" in request["instructions"]
    batch = {"request_sha256": request["request_sha256"], "decisions": case["strict_assessments"]}
    judgment = tmp_path / "assessment.json"
    judgment.write_text(json.dumps(batch))
    assert main(["--store", str(store_path), "retrieve", *flags, "--assessments", str(judgment)]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["selected"][0]["memory"] == case["records"][1]
    assert set(result["selected"][0]) == {"memory_id", "memory"}
    assert main(["--store", str(store_path), "retrieve", *flags, "--limit", "2"]) == 2
    assert "omit overrides" in capsys.readouterr().err


def test_runtime_policy_never_reuses_an_old_assessment_mode():
    case = _case("team/live")
    context = TaskContext.from_dict(case["context"])
    records = tuple(MemoryRecord.from_dict(row) for row in case["records"])
    old = MechanismPolicy().request(records, context)
    new = MechanismPolicy(require_transfer_contract=True).request(records, context)
    assert old.request_sha256 != new.request_sha256
    with pytest.raises(ValueError, match="stale"):
        retrieve(new, {"request_sha256": old.request_sha256, "decisions": case["assessments"]})


def _review_document(suite):
    import hashlib

    prepared = review_requests(suite)
    by_id = {case["case_id"]: case for key in ("development", "validation") for case in suite[key]}
    return {"schema": "public-card-applicability-review-result/v1",
            "input_raw_sha256": hashlib.sha256(json.dumps(prepared, ensure_ascii=False, indent=2).encode()).hexdigest(),
            "cases": [{"case_id": case["case_id"], "request_sha256": case["request"]["request_sha256"],
                       "decisions": by_id[case["case_id"]]["strict_assessments"]} for case in prepared["cases"]]}


def test_reviewer_export_hides_labels_and_import_rejects_forged_quotes():
    suite = _suite()
    prepared = review_requests(suite)
    assert all(set(case) == {"case_id", "request"} for case in prepared["cases"])
    assert all(set(case["request"]) == {"request_sha256", "instructions", "context", "candidates"}
               for case in prepared["cases"])
    document = _review_document(suite)
    attached = attach_reviews(suite, document)
    document["cases"][0]["decisions"][1]["transfer"]["rule_quote"] = "invented future hint"
    assert attached["development"][0]["strict_assessments"][1]["transfer"]["rule_quote"] != "invented future hint"
    with pytest.raises(ValueError, match="unverified original-rule"):
        attach_reviews(suite, document)


def test_attachment_requires_all_cards_to_have_explicit_judgments():
    suite = _suite()
    document = _review_document(suite)
    document["cases"][0]["decisions"].pop()
    with pytest.raises(ValueError, match="every prepared candidate"):
        attach_reviews(suite, document)


def test_large_banks_are_reviewed_in_bounded_pages_without_losing_lower_ranked_cards():
    import hashlib

    suite = _suite()
    case = suite["development"][0]
    base = MemoryRecord.from_dict(case["records"][0])
    records = [replace(base, source=replace(base.source, task_id=f"earlier-{i}")) for i in range(40)]
    case["records"] = [row.to_dict() for row in records]
    case["labels"] = [{"memory_id": row.memory_id, "verdict": "unknown"} for row in records]
    case["assessments"] = []
    case["strict_assessments"] = []
    prepared = review_requests(suite)
    pages = prepared["cases"][0]["requests"]
    assert [len(page["candidates"]) for page in pages] == [32, 8]
    assert len({row["memory_id"] for page in pages for row in page["candidates"]}) == 40
    template = _case("team/dev")["strict_assessments"][0]
    response = {"schema": "public-card-applicability-review-result/v1",
                "input_raw_sha256": hashlib.sha256(json.dumps(prepared, ensure_ascii=False, indent=2).encode()).hexdigest(),
                "cases": [
                    {"case_id": case["case_id"], "requests": [
                        {"request_sha256": page["request_sha256"], "decisions": [
                            {**template, "memory_id": row["memory_id"]} for row in page["candidates"]]}
                        for page in pages]},
                    {"case_id": suite["validation"][0]["case_id"],
                     "request_sha256": prepared["cases"][1]["request"]["request_sha256"],
                     "decisions": suite["validation"][0]["strict_assessments"]},
                ]}
    attached = attach_reviews(suite, response)
    assert len(attached["development"][0]["strict_assessments"]) == 40


def test_interrupted_measurement_resumes_the_committed_trial(tmp_path, monkeypatch):
    import tools.personal_memory.mechanism_rsi as rsi

    original = rsi.measure

    def interrupt(cases, policy):
        if policy.recall.prioritize_references:
            raise RuntimeError("interrupted during the first proposed measurement")
        return original(cases, policy)

    monkeypatch.setattr(rsi, "measure", interrupt)
    with pytest.raises(RuntimeError, match="interrupted"):
        rsi.search(_suite(), state=tmp_path, baseline=MechanismPolicy(candidate_limit=1))
    monkeypatch.setattr(rsi, "measure", original)
    resumed = rsi.search(_suite(), state=tmp_path, baseline=MechanismPolicy(candidate_limit=1))
    assert resumed["rounds"][0]["round"] == 1
    assert resumed["rounds"][0]["setting"] == "prioritize_references"
    assert resumed["rounds"][0]["decision"] == "advance_local_draft"
