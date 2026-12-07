import json
from copy import deepcopy
from dataclasses import replace

import pytest

from tools.personal_memory import sequence_roles
from tools.personal_memory.mechanism_assessor_wire import AliasRequest
from tools.personal_memory.retrieval import Evidence, TaskContext, recall, retrieve
from tools.personal_memory.store import MemoryRecord, MemorySource


def _record(reference):
    return MemoryRecord(
        kind="lesson",
        scope="repository",
        rule="Keep an explicit value when a fallback only supplies missing values.",
        applies_when="The caller fills missing settings with a fallback.",
        avoid_when="The caller requests missing-only settings.",
        verification="Compare omitted input and explicit zero.",
        concepts=("explicit", "fallback", "values"),
        source=MemorySource(
            kind="task",
            reference=reference,
            evidence="T and R passed on the earlier source.",
            repository="example/settings",
            revision="earlier-revision",
            task_id="earlier-task",
            target_passed=True,
            regression_passed=True,
        ),
    )


def _request(*records, strict=True):
    context = TaskContext(
        repository="example/settings",
        task_id="later-task",
        revision="current-revision",
        objective="Keep an explicit zero when filling missing settings.",
        evidence=(
            Evidence("code", "code", "settings.py", "return default if value is None else value"),
        ),
    )
    return replace(recall(records, context), require_transfer_contract=strict)


def _decision(record, *, strict=True):
    result = {
        "memory_id": record.memory_id,
        "verdict": "applicable",
        "reason": "The current branch handles a missing value.",
        "action": "Verify that zero survives the fallback.",
        "evidence": [{"evidence_id": "code", "quote": "value is None"}],
    }
    if strict:
        result["transfer"] = {
            "rule_quote": record.rule,
            "scope": {"status": "established", "reason": "The current code fills missing values."},
            "exclusion": {"status": "clear", "reason": "Returned explicit values remain present."},
            "coverage": "direct",
            "mechanism": "The earlier rule covers the current missing-value branch.",
        }
    return result


def _batch(request, *decisions):
    return {"request_sha256": request.request_sha256, "decisions": list(decisions)}


def test_actual_one_character_id_mismatch_still_refused_alias_roundtrip(monkeypatch):
    # These exact two identifier strings were observed in the closed Sphinx request.
    expected = "a65179b7135724304ed367876e368856ac38c772a367b42fd602d0061d0a166c"
    misspelled = "a65179b7135724304ed387876e368856ac38c772a367b42fd602d0061d0a166c"
    assert sum(a != b for a, b in zip(expected, misspelled, strict=True)) == 1
    monkeypatch.setattr(MemoryRecord, "memory_id", property(lambda _: expected))
    card = _record("test-source")
    canonical = _request(card)
    with pytest.raises(ValueError, match="refer once"):
        retrieve(canonical, _batch(canonical, {**_decision(card), "memory_id": misspelled}))
    wire = AliasRequest(canonical)
    with pytest.raises(ValueError, match="refer once"):
        wire.normalize(_batch(wire, {**_decision(card), "memory_id": misspelled}))
    normalized = wire.normalize(_batch(wire, _decision(wire.candidates[0].record)))
    assert normalized["decisions"][0]["memory_id"] == expected
    assert retrieve(canonical, normalized)["selected"] == [
        {"memory_id": expected, "memory": card.to_dict()}
    ]


@pytest.mark.parametrize("strict", [True, False])
def test_alias_request_changes_only_wire_names_and_keeps_original_decisions(strict):
    canonical = _request(_record("one"), _record("two"), strict=strict)
    wire = AliasRequest(canonical)
    model_input = wire.judge_input()
    original = canonical.judge_input()
    assert wire.context is canonical.context and wire.require_transfer_contract is strict
    assert model_input["context"] == original["context"]
    assert model_input["request_sha256"] == wire.request_sha256 != canonical.request_sha256
    assert canonical.request_sha256 not in json.dumps(model_input)
    for expected_alias, received, row in zip(("M01", "M02"), model_input["candidates"],
                                            original["candidates"], strict=True):
        assert received == {**row, "memory_id": expected_alias}
        assert wire.binding()["aliases"][expected_alias] == row["memory_id"]
    assert wire.binding()["wire_request_sha256"] == wire.request_sha256
    assert wire.binding()["canonical_request_sha256"] == canonical.request_sha256

    response = _batch(wire, *[_decision(row.record, strict=strict) for row in wire.candidates])
    unchanged = deepcopy(response)
    normalized = wire.normalize(response)
    assert response == unchanged
    for actual, expected, original_decision in zip(
        normalized["decisions"], canonical.candidates, response["decisions"], strict=True,
    ):
        assert actual == {**original_decision, "memory_id": expected.record.memory_id}
    normalized["decisions"][0]["evidence"][0]["quote"] = "Changed in another local operation."
    assert response == unchanged


@pytest.mark.parametrize("identifier", ["M00", "M03", "M1", "m01", "M01 ", ["M01"], None])
def test_unknown_or_malformed_alias_never_repaired(identifier):
    wire = AliasRequest(_request(_record("one"), _record("two")))
    decision = _decision(wire.candidates[0].record)
    with pytest.raises(ValueError, match="refer once"):
        wire.normalize(_batch(wire, {**decision, "memory_id": identifier}))


def test_wrong_request_cannot_reuse_same_short_identifiers():
    canonical = _request(_record("one"), _record("two"))
    wire = AliasRequest(canonical)
    response = _batch(wire, _decision(wire.candidates[0].record))
    for another in (
        replace(canonical, context=replace(canonical.context, revision="changed")),
        replace(canonical, candidates=tuple(reversed(canonical.candidates))),
        replace(canonical, require_transfer_contract=False),
    ):
        other = AliasRequest(another)
        assert other.request_sha256 != wire.request_sha256
        with pytest.raises(ValueError, match="stale"):
            other.normalize(response)
    with pytest.raises(ValueError, match="stale"):
        wire.normalize(_batch(canonical, *response["decisions"]))


def test_repeated_alias_and_oversized_decision_never_normalized():
    wire = AliasRequest(_request(_record("one"), _record("two")))
    decision = _decision(wire.candidates[0].record)
    with pytest.raises(ValueError, match="refer once"):
        wire.normalize(_batch(wire, decision, decision))
    with pytest.raises(ValueError, match="1024 UTF-8 bytes"):
        wire.normalize(_batch(wire, {**decision, "action": "值" * 342}))
    invalid_transfer = {**decision["transfer"], "rule_quote": "值" * 1366}
    with pytest.raises(ValueError, match="4096 UTF-8 bytes"):
        wire.normalize(_batch(wire, {**decision, "transfer": invalid_transfer}))
    with pytest.raises(ValueError, match="wire assessment batch"):
        wire.normalize(None)


def test_existing_judge_uses_wire_hash_without_changing_response_budget(tmp_path, monkeypatch):
    wire = AliasRequest(_request(_record("one")))
    response = _batch(wire, _decision(wire.candidates[0].record))

    def fake_reply(role, cwd, prompt, max_bytes):
        assert role == "applicability" and cwd == tmp_path
        assert max_bytes == 64 * 1024
        sent = json.loads(prompt.split("\n", 1)[1])
        assert sent["request_sha256"] == wire.request_sha256
        assert "M01" in sent["instructions"]
        assert [row["memory_id"] for row in sent["candidates"]] == ["M01"]
        assert wire.canonical.request_sha256 not in prompt
        return json.dumps(response).encode(), {"completed": True}

    monkeypatch.setattr(sequence_roles, "_reply", fake_reply)
    received, terminal = sequence_roles.judge(wire, tmp_path)
    assert received == response and terminal["completed"] is True
    assert retrieve(wire.canonical, wire.normalize(received))["selected"]
