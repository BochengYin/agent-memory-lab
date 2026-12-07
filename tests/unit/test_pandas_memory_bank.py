from dataclasses import FrozenInstanceError, replace
import json
from pathlib import Path

import pytest

from agent_memory_lab.experiment_orchestrator.pandas_memory_bank import (
    BankSnapshot,
    CuratorDecision,
    CuratorExecutionAborted,
    MAX_OVERLAPS,
    MemoryCard,
    PublicMemoryQuery,
    SourceEvidence,
    StoredCard,
    accumulate,
    initialize_bank,
    render_card,
    retrieve,
    validate_card,
)


def count(text):
    return len(text.split())


def source(task="source-1", **changes):
    return SourceEvidence(**{
        "source_task": task,
        "source_baseline_hash": "a" * 64,
        "successful_candidate_hash": "b" * 64,
        "session_id": "session-" + task,
        "evidence_refs": ("candidate.json", "verdict.json"),
        "target_passed": True,
        "regression_passed": True,
        **changes,
    })


def card(card_id="c1", **changes):
    return MemoryCard(**{
        "id": card_id,
        "repo": "pandas",
        "upstream_revision": "revision-1",
        "paths": ("pandas/core/groupby/groupby.py",),
        "symbols": ("DataFrame.groupby",),
        "trigger_keywords": ("groupby", "missing", "alignment"),
        "preconditions": ("dropna=False",),
        "observed_failed_attempt": "Dropped missing groups.",
        "correction": "Preserve missing groups in the output.",
        "preserve": ("Preserve index alignment.",),
        "avoid": ("Do not apply with dropna=True.",),
        "sources": (source(),),
        **changes,
    })


def query(**changes):
    return PublicMemoryQuery(**{
        "repo": "pandas", "upstream_revision": "revision-1",
        "paths": (), "symbols": ("DataFrame.groupby",), "keywords": (), **changes,
    })


def feed(bank, *cards, curator=None, event_id="feed-1", write_enabled=True):
    return accumulate(bank, cards, event_id=event_id, token_count=count,
                      curator=curator, write_enabled=write_enabled)


@pytest.mark.parametrize("field,value", [
    ("target_passed", False), ("regression_passed", False),
    ("target_passed", 1), ("regression_passed", "true"),
    ("evidence_refs", ()), ("source_baseline_hash", "unknown"),
])
def test_only_verified_source_evidence_is_admitted(field, value):
    with pytest.raises(ValueError):
        source(**{field: value})


def test_card_freezes_normalized_fields_and_does_not_invent_failure():
    paths = ["./pandas\\core\\groupby\\groupby.py"]
    original = card(paths=paths, observed_failed_attempt=None,
                    trigger_keywords=("GroupBy", "MISSING", "index-alignment"))
    paths.append("other.py")
    assert original.paths == ("pandas/core/groupby/groupby.py",)
    assert original.trigger_keywords == ("alignment", "groupby", "index", "missing")
    assert "not observed; do not infer one" in render_card(original)
    with pytest.raises(FrozenInstanceError):
        original.correction = "mutated"
    assert MemoryCard.from_dict(json.loads(json.dumps(original.to_dict()))) == original


def test_card_requires_limits_scope_and_all_readable_restrictions():
    original = card()
    assert validate_card(original, lambda _: 250) == 250
    with pytest.raises(ValueError, match="250"):
        validate_card(original, lambda _: 251)
    for field in ("preconditions", "preserve", "avoid"):
        with pytest.raises(ValueError):
            card(**{field: ()})
    for changes in ({"trigger_keywords": ("one", "two")},
                    {"paths": ("../secret.py",)}, {"paths": (), "symbols": ()},
                    {"validation_status": "transfer_validated"}):
        with pytest.raises(ValueError):
            card(**changes)


def test_public_query_keeps_complete_symbols_and_explicit_paths():
    result = PublicMemoryQuery.from_description(repo="pandas", upstream_revision="revision-1",
        description="Fix `DataFrame.groupby` in pandas/core/groupby/groupby.py: missing alignment")
    assert "DataFrame.groupby" in result.symbols
    assert "groupby" not in result.symbols  # No partial-match expansion of the complete symbol.
    assert result.paths == ("pandas/core/groupby/groupby.py",)
    assert "missing" in result.keywords


def test_public_query_maps_runtime_paths_and_ignores_urls_and_narrative_symbols():
    result = PublicMemoryQuery.from_description(repo="pandas", upstream_revision="revision-1",
        description="""Missing values need care; `missing` is not a named function.
Path: `/testbed/pandas/core/groupby/generic.py`
Path: `/workspace/pandas/core/groupby/groupby.py`
See https://github.com/pandas-dev/pandas/blob/main/pandas/fake.py#missing
Unsupported `/home/person/private.py` must not become a relative path.
```python
class DataFrameGroupBy:
    def sum(self):
        return self._aggregate()
```
Also inspect `DataFrame.groupby` and `read_csv()`.
""")
    assert result.paths == ("pandas/core/groupby/generic.py", "pandas/core/groupby/groupby.py")
    assert {"DataFrameGroupBy", "DataFrameGroupBy.sum", "sum", "DataFrame.groupby", "read_csv"} <= set(result.symbols)
    assert "missing" not in result.symbols and "values" not in result.symbols
    assert "github.com" not in result.symbols and "github" not in result.keywords
    assert "private.py" not in result.symbols


def test_real_pandas_public_task_paths_are_retrievable_with_same_query_for_every_arm():
    issue = Path(__file__).resolve().parents[2] / "benchmarks/coding_agent_memory_continuity/repository_scenarios/featurebench-pandas-large-3/public/coding_tasks/large-test-all-methods.md"
    result = PublicMemoryQuery.from_description(repo="pandas", upstream_revision="revision-1",
                                                description=issue.read_text())
    assert result.paths == ("pandas/core/groupby/generic.py", "pandas/core/groupby/groupby.py")
    assert "DataFrameGroupBy" in result.symbols
    assert not any("github" in path for path in result.paths)
    path_card = card(symbols=(), trigger_keywords=("groupby", "dataframe", "missing"))
    for arm in ("fixed", "append", "maintained"):
        selected = retrieve(initialize_bank(arm, (path_card,), count), result, count)
        assert selected.selected_ids == ("c1",)


def test_narrative_words_cannot_bypass_symbol_gate_even_for_a_trusted_card():
    word_card = card(symbols=("missing",))
    public = PublicMemoryQuery.from_description(repo="pandas", upstream_revision="revision-1",
                                                description="Fix missing values, preserving alignment.")
    assert retrieve(initialize_bank("fixed", (word_card,), count), public, count).abstain


def test_r0_requires_complete_symbol_or_exact_file_plus_two_keywords():
    bank = initialize_bank("fixed", (card(),), count)
    assert retrieve(bank, query(), count).selected_ids == ("c1",)
    assert retrieve(bank, query(symbols=("groupby",)), count).abstain
    assert retrieve(bank, query(symbols=(), paths=("pandas/core/groupby/other.py",),
                               keywords=("groupby", "missing", "alignment")), count).abstain
    assert retrieve(bank, query(symbols=(), paths=card().paths, keywords=("missing",)), count).abstain
    selected = retrieve(bank, query(symbols=(), paths=card().paths,
                                    keywords=("missing", "alignment")), count)
    assert selected.selected_ids == ("c1",)
    assert selected.decisions[0].score == pytest.approx(2 + 2 / 3)
    assert "check" in selected.body and "Preserve index alignment" in selected.body


def test_r0_filters_repository_version_and_disputed_memories():
    entries = (StoredCard(card("repo", repo="other")),
               StoredCard(card("version", upstream_revision="other")),
               StoredCard(card("conflict"), state="disputed"),
               StoredCard(card("merged"), state="merged"),
               StoredCard(card("old"), state="superseded"))
    result = retrieve(BankSnapshot("maintained", entries), query(), count)
    assert result.abstain and result.tokens == 0 and result.body == ""
    assert {d.reason for d in result.decisions} == {
        "wrong_repo", "wrong_revision", "disputed", "merged", "superseded"}


def test_r0_stable_order_top_three_and_wrapper_inclusive_whole_card_budget():
    bank = BankSnapshot("append", tuple(StoredCard(card(cid)) for cid in ("c4", "c2", "c1", "c3")))
    all_result = retrieve(bank, query(), count)
    assert all_result.selected_ids == ("c1", "c2", "c3")
    first = retrieve(bank, query(), count, max_cards=1)
    assert first.tokens == count(first.body)
    exact = retrieve(bank, query(), count, token_budget=first.tokens)
    assert exact.selected_ids == ("c1",)
    assert retrieve(bank, query(), count, token_budget=first.tokens - 1).abstain
    with pytest.raises(ValueError):
        retrieve(bank, query(), count, token_budget=1201)


def test_r0_skips_oversized_whole_card_and_can_select_later_shorter_card():
    big = card("a", correction="large " * 100)
    small = card("b")
    bank = initialize_bank("append", (big, small), count)
    small_size = retrieve(initialize_bank("append", (small,), count), query(), count).tokens
    result = retrieve(bank, query(), count, token_budget=small_size)
    assert result.selected_ids == ("b",)
    assert result.decisions[0].reason == "token_budget"


@pytest.mark.parametrize("arm", ["none", "fixed"])
def test_frozen_arms_keep_memory_hash_but_audit_ignored_feed(arm):
    before = initialize_bank(arm, (card(),), count)
    after = feed(before, card("c2", sources=(source("source-2"),)))
    assert after.content_sha256 == before.content_sha256
    assert after.audit_sha256 != before.audit_sha256
    assert before.history == ()
    assert after.history[0].input_card_hashes[0][0] == "c2"
    assert retrieve(after, query(), count).abstain is (arm == "none")


@pytest.mark.parametrize("arm", ["none", "fixed", "append", "maintained"])
def test_probe_writes_are_disabled_for_every_arm(arm):
    bank = initialize_bank(arm, (card(),), count)
    after = feed(bank, card("c2"), write_enabled=False,
                 curator=lambda _: pytest.fail("probe must not call a curator"))
    assert after.content_sha256 == bank.content_sha256
    assert after.history[-1].changes == ("probe_write_disabled",)


def test_identical_candidate_feed_distinguishes_append_from_exact_dedup():
    seed, incoming = card(), card("c2", sources=(source("source-2"),))
    appended = feed(initialize_bank("append", (seed,), count), incoming)
    maintained = feed(initialize_bank("maintained", (seed,), count), incoming,
                      curator=lambda _: pytest.fail("exact duplicate requires no curator"))
    assert len(appended.entries) == 2
    assert len(maintained.entries) == 1
    assert len(maintained.entries[0].card.sources) == 2
    assert maintained.entries[0].version == 2
    assert maintained.history[0].previous_entries[0].card.sources == seed.sources
    assert appended.history[0].input_card_hashes == maintained.history[0].input_card_hashes
    assert BankSnapshot.from_dict(json.loads(json.dumps(maintained.to_dict()))) == maintained
    with pytest.raises(ValueError, match="single use"):
        feed(maintained, incoming)


def test_nonoverlapping_cards_do_not_call_curator():
    bank = initialize_bank("maintained", (card(),), count)
    different = card("c2", paths=("pandas/io/csv.py",), symbols=("read_csv",))
    after = feed(bank, different, curator=lambda _: pytest.fail("no shared symbol or exact path"))
    assert len(after.entries) == 2


def test_curator_overlap_request_is_bounded_and_stably_sorted():
    bank = BankSnapshot("maintained", tuple(StoredCard(card(f"c{i:02}", correction=f"Fix {i}")) for i in reversed(range(12))))
    requests = []
    def curator(request):
        requests.append(request)
        return CuratorDecision("KEEP")
    result = feed(bank, card("new", correction="Another fix"), curator=curator)
    assert len(requests) == 1
    assert [c.id for c in requests[0].overlapping_cards] == [f"c{i:02}" for i in range(MAX_OVERLAPS)]
    assert len(requests[0].overlapping_cards) + 1 <= 9
    assert len(result.entries) == 13


def test_conflict_isolation_is_audited_judgment_and_not_a_verified_fact():
    seed = card()
    incoming = card("c2", correction="Drop missing groups.", sources=(source("source-2"),))
    bank = feed(initialize_bank("maintained", (seed,), count), incoming,
                curator=lambda _: CuratorDecision("FLAG_CONFLICT", ("c1",), rationale="Opposite corrections under identical premises."))
    assert all(entry.state == "disputed" for entry in bank.entries)
    assert all(entry.maintenance_status == "curator_judgment_unverified" for entry in bank.entries)
    assert retrieve(bank, query(), count).abstain
    audit = json.loads(bank.history[-1].curator_records[0])
    assert audit["validation"] == "structural_only_not_semantic"
    assert audit["request"]["new_card"]["correction"] == incoming.correction


def test_different_preconditions_cannot_be_merged_or_marked_conflicting():
    seed = card()
    incoming = card("c2", preconditions=("dropna=True",))
    bank = feed(initialize_bank("maintained", (seed,), count), incoming,
                curator=lambda _: CuratorDecision("FLAG_CONFLICT", ("c1",), rationale="Looks similar"))
    assert all(entry.state == "active" for entry in bank.entries)
    assert bank.history[-1].changes == ("curation_rejected_keep:c2",)
    assert "different preconditions" in bank.history[-1].curator_records[0]


def test_merge_preserves_old_versions_all_sources_and_unverified_status():
    seed, incoming = card(), card("c2", correction="Retain missing group keys.", sources=(source("source-2"),))
    merged = replace(incoming, correction="Preserve missing groups and their keys.", sources=seed.sources + incoming.sources)
    bank = feed(initialize_bank("maintained", (seed,), count), incoming,
                curator=lambda _: CuratorDecision("MERGE", ("c1",), merged, "Compatible evidence"))
    assert bank.entries[0].state == "merged"
    assert bank.entries[0].card == seed
    assert bank.entries[1].card == merged
    assert bank.entries[1].maintenance_status == "curator_judgment_unverified"
    assert retrieve(bank, query(), count).selected_ids == ("c2",)
    assert bank.history[-1].previous_entries[0].card == seed


@pytest.mark.parametrize("changes", [
    {"preserve": ("A different invariant",)},
    {"avoid": ("A weaker restriction",)},
    {"paths": ("pandas/core/groupby/groupby.py", "pandas/io/csv.py")},
    {"symbols": ("DataFrame.groupby", "read_csv")},
    {"observed_failed_attempt": None},
    {"sources": (source(),)},
    {"id": "invented-by-curator"},
    {"correction": "long " * 300},
])
def test_invalid_merges_retain_originals_and_record_rejection(changes):
    seed, incoming = card(), card("c2", correction="Retain keys", sources=(source("source-2"),))
    merged = replace(incoming, sources=seed.sources + incoming.sources, **changes) if "sources" not in changes else replace(incoming, **changes)
    bank = feed(initialize_bank("maintained", (seed,), count), incoming,
                curator=lambda _: CuratorDecision("MERGE", ("c1",), merged, "Proposed synthesis"))
    assert [entry.card for entry in bank.entries] == [seed, incoming]
    assert all(entry.state == "active" for entry in bank.entries)
    assert bank.history[-1].changes == ("curation_rejected_keep:c2",)


def test_unavailable_card_reference_and_callback_error_keep_cards_without_stale_decision():
    requests = []
    def curator(request):
        requests.append(request)
        if len(requests) == 1:
            return CuratorDecision("KEEP")
        raise RuntimeError("provider unavailable")
    bank = feed(initialize_bank("maintained", (card(),), count),
                card("c2", correction="second"), card("c3", correction="third"), curator=curator)
    assert len(bank.entries) == 3
    last = json.loads(bank.history[-1].curator_records[-1])
    assert last["decision"] is None and "provider unavailable" in last["error"]
    another = feed(bank, card("c4", correction="fourth"), event_id="feed-2",
                   curator=lambda _: CuratorDecision("FLAG_CONFLICT", ("unknown",), rationale="guess"))
    assert another.history[-1].changes == ("curation_rejected_keep:c4",)


def test_curator_infrastructure_abort_propagates_without_calling_later_cards():
    bank = initialize_bank("maintained", (card(),), count)
    before = bank.content_sha256
    calls = []
    failure = CuratorExecutionAborted("cleanup has not been proven")
    def curator(request):
        calls.append(request.new_card.id)
        raise failure
    with pytest.raises(CuratorExecutionAborted) as raised:
        feed(bank, card("first", correction="New observation"),
             card("later", correction="Another observation"), curator=curator)
    assert raised.value is failure
    assert calls == ["first"]
    assert bank.content_sha256 == before and bank.history == ()
    assert tuple(entry.card.id for entry in bank.entries) == ("c1",)
