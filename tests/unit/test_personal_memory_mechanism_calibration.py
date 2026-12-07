from dataclasses import replace

import pytest

from tools.personal_memory import mechanism_calibration
from tools.personal_memory.retrieval import TaskContext, recall, retrieve
from tools.personal_memory.store import MemoryRecord


@pytest.fixture(scope="module")
def calibration():
    missing = [str(path) for path in mechanism_calibration._FIXED
               if not (mechanism_calibration._ROOT / path).is_file()]
    if missing:
        pytest.skip("historical calibration inputs unavailable: " + ", ".join(missing))
    return mechanism_calibration.load_calibration()


def test_retrospective_calibration_uses_disjoint_original_banks(calibration):
    assert calibration["scope"] == "retrospective_development_calibration"
    development, validation = calibration["development"], calibration["validation"]
    assert (len(development), len(validation)) == (7, 10)
    assert {case["context"]["repository"] for case in development} == {"jazzband/tablib"}
    assert {case["context"]["repository"] for case in validation} == {"eslint/doctrine", "jd/tenacity"}
    for case in development + validation:
        context = TaskContext.from_dict(case["context"])
        records = [MemoryRecord.from_dict(row) for row in case["records"]]
        assert {card.memory_id for card in records} == {label["memory_id"] for label in case["labels"]}
        assert all(card.source.repository == context.repository for card in records)
        assert all(card["source_position"] < case["provenance"]["target_position"]
                   for card in case["provenance"]["card_inputs"])
        assert all(row["delivery_verdict"] in {"applicable", "inapplicable", "unknown"}
                   for row in case["labels"])
        assert all(not row["replayable_decision"] for row in case["baseline_assessments"])


def test_recall_clues_and_confirmed_delivery_labels_are_independent(calibration):
    cases = {case["case_id"]: case for case in calibration["development"] + calibration["validation"]}
    expected = {
        ("cl:jazzband__tablib-596", "jazzband__tablib-595"): ("applicable", "unknown", "guard"),
        ("cl:jazzband__tablib-613", "jazzband__tablib-595"): ("applicable", "unknown", "guard"),
        ("cl:jd__tenacity-609", "jd__tenacity-606"): ("applicable", "applicable", "guard"),
        ("cl:jd__tenacity-615", "jd__tenacity-614"): ("unknown", "unknown", "diagnostic"),
        ("vibe:eslint__doctrine-134", "eslint__doctrine-139"): ("unknown", "unknown", "none"),
    }
    for (case_id, source_id), verdicts in expected.items():
        case = cases[case_id]
        memory_id = next(row["memory_id"] for row in case["provenance"]["card_inputs"]
                         if row["source_instance_id"] == source_id)
        label = next(row for row in case["labels"] if row["memory_id"] == memory_id)
        assert (label["verdict"], label["delivery_verdict"], label["coverage"]) == verdicts


def test_public_assessments_fit_strict_retrieval_without_promoting_partial_matches(calibration):
    by_case = {case["case_id"]: case for case in calibration["development"] + calibration["validation"]}
    expected = {"cl:jazzband__tablib-613": "uncertain", "cl:jd__tenacity-609": "selected",
                "vibe:eslint__doctrine-134": "not_applicable"}
    for case_id, status in expected.items():
        case = by_case[case_id]
        context = TaskContext.from_dict(case["context"])
        bank = [MemoryRecord.from_dict(record) for record in case["records"]]
        request = replace(recall(bank, context), require_transfer_contract=True)
        assessed = retrieve(request, {"request_sha256": request.request_sha256,
                                      "decisions": case["strict_assessments"]})
        decision = case["strict_assessments"][0]
        assert case["assessments"] == [{key: value for key, value in decision.items() if key != "transfer"}]
        assert next(item for item in assessed["audit"] if item["memory_id"] == decision["memory_id"])["status"] == status
        assert decision["transfer"]["coverage"] in {"supporting", "adjacent"}
    wrong = by_case["vibe:eslint__doctrine-134"]
    assert wrong["baseline_assessments"][0]["verdict"] == "applicable"
    assert wrong["provenance"]["historical_received_by_role"] == {
        "implementation": ["eslint__doctrine-139"], "review": ["eslint__doctrine-139"]}
