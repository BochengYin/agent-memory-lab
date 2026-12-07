from dataclasses import replace

import pytest

from agent_memory_lab.experiment_orchestrator.memory_probe_study import (
    BankEntry, matched_token_texts, render_variant, select_bank, summarize_cells,
)
from tests.unit.test_memory_probe_memory import _card


def test_variants_share_only_frozen_evidence_and_do_not_invent_failures():
    card = replace(_card(), failed_approach="", source_outcome="first_try_success")
    assert "No unsuccessful approach was observed" in render_variant(card, "contrast")
    assert card.correction in render_variant(card, "summary")
    assert "do_not_apply_when" not in render_variant(card, "summary")
    assert "do_not_apply_when" in render_variant(card, "scoped")
    with pytest.raises(ValueError):
        render_variant(card, "gold-answer")


def test_scoped_bank_rejects_incompatible_versions_but_audit_keeps_every_record():
    entries = [BankEntry(replace(_card(), memory_id="old"), "numeric", "v1", 1),
               BankEntry(replace(_card(), memory_id="new"), "numeric", "v2", 2)]
    encode = lambda value: value.split()
    selected, body, facts = select_bank(entries, policy="scoped", family="numeric",
                                         version="v1", encode=encode)
    assert [entry.card.memory_id for entry in selected] == ["old"]
    assert facts["stored_entries"] == 2 and facts["ineligible_entries"] == 1
    assert len(entries) == 2
    selected, _, _ = select_bank(entries, policy="append", family="numeric", version="v1", encode=encode)
    assert len(selected) == 2


def test_bank_budget_never_silently_truncates_a_card():
    entries = [BankEntry(_card(), "f", "v", 1)]
    selected, body, facts = select_bank(entries, policy="append", family="f", version="v",
                                        encode=list, token_budget=1)
    assert selected == [] and body == ""
    assert facts["capacity_excluded_entries"] == 1


def test_none_bank_has_no_injected_memory():
    selected, body, facts = select_bank([BankEntry(_card(), "f", "v", 1)], policy="none",
                                        family="f", version="v", encode=list)
    assert not selected and not body and facts["proxy_tokens"] == 0


def test_report_separates_missing_regression_and_paired_interference():
    common = dict(stage="stage2", dataset="synthetic", task_id="target", elapsed_seconds=1)
    rows = [{**common, "arm": "none", "status": "completed", "target_pass": True, "regression_pass": True},
            {**common, "arm": "matched", "status": "completed", "target_pass": True, "regression_pass": False},
            {**common, "arm": "mismatched", "status": "source_unavailable", "target_pass": None, "regression_pass": None}]
    report = summarize_cells(rows)
    matched = next(row for row in report["groups"] if row["arm"] == "matched")
    assert matched["safe_success_count"] == 0 and matched["patch_regression_count"] == 1
    missing = next(row for row in report["groups"] if row["arm"] == "mismatched")
    assert missing["assigned"] == 1 and missing["evaluable"] == 0
    pairs = report["paired_comparisons"]
    assert pairs[0]["interference"] is True
    assert pairs[1]["interference"] is None and not pairs[1]["evaluable_pair"]


def test_pairing_keeps_checkpoints_positions_and_repetitions_distinct():
    common = dict(stage="stage5", dataset="synthetic", task_id="task", status="completed",
                  target_pass=True, regression_pass=True, arm="none")
    summarize_cells([{**common, "position": 1}, {**common, "position": 2},
                     {**common, "position": 2, "checkpoint": True}])
    with pytest.raises(ValueError, match="ambiguous"):
        summarize_cells([common, common])


def test_token_matching_preserves_every_original_body():
    # A local tokenizer stub models one token per whitespace-separated word.
    encode = lambda text: text.split()
    bodies = ["one two", "one two three four five"]
    matched = matched_token_texts(bodies, encode)
    assert len(encode(matched[0])) == len(encode(matched[1]))
    assert all(text.startswith(original) for text, original in zip(matched, bodies))
    with pytest.raises(ValueError, match="ceiling"):
        matched_token_texts(bodies, encode, ceiling=2)
