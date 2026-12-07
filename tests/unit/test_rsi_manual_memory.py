from copy import deepcopy
import hashlib

import pytest

from tests.unit.test_rsi_source_evidence import source
from tests.unit.test_rsi_source_tools_evidence import traced
from tools.rsi_memory_study import manual_memory as manual
from tools.rsi_memory_study.source_evidence import build_source_evidence
from tools.rsi_memory_study.source_tools_evidence import build_source_evidence_with_tools


def _sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _encode(text):
    return list(range((len(text.encode("utf-8")) + 3) // 4))


def _pin(evidence):
    return manual.safe._sha(manual.safe.canonical_writer_source_evidence_bytes(evidence))


def _excerpt(path, text, start=1, end=None):
    lines = text.splitlines(keepends=True)
    end = len(lines) if end is None else end
    return dict(path=path, field_sha256=_sha(text), start_line=start, end_line=end,
                excerpt_sha256=_sha("".join(lines[start - 1:end])))


def _selection(card, evidence, excerpts=None):
    return dict(schema=manual.SELECTION_SCHEMA, source_memory_sha256=card.content_sha256,
                source_evidence_sha256=_pin(evidence), applicability_prefix=True,
                excerpts=excerpts or [_excerpt("/public_issue/text", evidence["public_issue"]["text"])])


def _render(card, evidence, selection=None, **kwargs):
    return manual.render_selected_source_memory(
        card, evidence, selection or _selection(card, evidence),
        expected_evidence_sha256=kwargs.pop("expected_evidence_sha256", _pin(evidence)),
        encode=_encode, tokenizer_id="unit-fixed-four-byte-proxy", **kwargs)


def _evidence(source):
    root, cell, _, card, _ = source
    return card, build_source_evidence(root, cell, production_allowlist=("package/core.py",))


def test_rebuilds_only_selected_source_lines_with_three_distinct_commitments(source):
    card, evidence = _evidence(source)
    paths = [f"/attempts/{number}/production_changes_from_task_entry/0/diff" for number in (0, 1)]
    excerpts = [_excerpt(path, attempt["production_changes_from_task_entry"][0]["diff"])
                for path, attempt in zip(paths, evidence["attempts"])]
    selection = _selection(card, evidence, excerpts)
    result = _render(card, evidence, selection)
    assert result == _render(card, evidence, selection)
    assert "return value / 1" in result.body and "return value / 2" in result.body
    assert "target-check=FAIL, regression-check=PASS" in result.body
    assert "target-check=PASS, regression-check=PASS" in result.body
    assert "MUST_NOT_BE_EXPORTED" not in result.body
    assert evidence["public_issue"]["text"] not in result.body
    assert result.source_memory_sha256 == card.content_sha256
    assert result.source_evidence_sha256 == _pin(evidence)
    assert result.body_sha256 == _sha(result.body)
    assert len({result.source_memory_sha256, result.source_evidence_sha256, result.body_sha256}) == 3
    assert result.selection_sha256 == manual.safe._sha(manual.safe._canonical(selection))
    assert [item.path for item in result.citations] == paths
    assert result.to_dict()["citations"][0]["excerpt_sha256"] == excerpts[0]["excerpt_sha256"]
    assert result.byte_count == len(result.body.encode("utf-8"))
    assert result.proxy_tokens == len(_encode(result.body))
    assert result.truncated is False


def test_external_evidence_pin_cannot_be_replaced_by_self_consistent_selection(source):
    card, evidence = _evidence(source)
    original_pin = _pin(evidence)
    changed = deepcopy(evidence)
    changed["public_issue"]["text"] += "A changed source field.\n"
    changed["public_issue"]["sha256"] = _sha(changed["public_issue"]["text"])
    with pytest.raises(manual.ManualMemoryError, match="evidence commitment differs"):
        _render(card, changed, _selection(card, changed), expected_evidence_sha256=original_pin)


@pytest.mark.parametrize("mutation", [
    "free_body", "free_excerpt", "target_path", "card_prose_path", "traversal", "bad_field_hash",
    "bad_excerpt_hash", "zero_line", "bool_line", "outside_lines", "duplicate_span", "source_hash",
])
def test_rejects_free_prose_unadmitted_paths_and_changed_or_invalid_references(source, mutation):
    card, evidence = _evidence(source)
    selection = _selection(card, evidence)
    item = selection["excerpts"][0]
    if mutation == "free_body":
        selection["body"] = "TARGET_ANSWER_MUST_NOT_ENTER"
    elif mutation == "free_excerpt":
        item["text"] = "TARGET_ANSWER_MUST_NOT_ENTER"
    elif mutation in ("target_path", "card_prose_path", "traversal"):
        item["path"] = {"target_path": "/target/specification/text",
                        "card_prose_path": "/source/correction",
                        "traversal": "/attempts/0/../../private/text"}[mutation]
    elif mutation == "bad_field_hash":
        item["field_sha256"] = "0" * 64
    elif mutation == "bad_excerpt_hash":
        item["excerpt_sha256"] = "0" * 64
    elif mutation == "zero_line":
        item["start_line"] = 0
    elif mutation == "bool_line":
        item["start_line"] = True
    elif mutation == "outside_lines":
        item["end_line"] = 999
    elif mutation == "duplicate_span":
        selection["excerpts"].append(deepcopy(item))
    elif mutation == "source_hash":
        selection["source_memory_sha256"] = "0" * 64
    with pytest.raises(manual.ManualMemoryError) as error:
        _render(card, evidence, selection)
    assert "TARGET_ANSWER_MUST_NOT_ENTER" not in str(error.value)


def test_line_subset_is_verbatim_and_budget_excess_never_silently_truncates(source):
    card, evidence = _evidence(source)
    diff = evidence["attempts"][-1]["production_changes_from_task_entry"][0]["diff"]
    selected = _excerpt("/attempts/1/production_changes_from_task_entry/0/diff", diff, 3, 4)
    result = _render(card, evidence, _selection(card, evidence, [selected]))
    assert "".join(diff.splitlines(keepends=True)[2:4]) in result.body
    assert "+++ attempt-2" not in result.body
    assert result.citations[0].start_line == 3 and result.citations[0].end_line == 4
    for limit in ({"max_bytes": 256}, {"max_tokens": 16}, {"max_tokens": 1025}):
        with pytest.raises(manual.ManualMemoryError):
            _render(card, evidence, **limit)


def test_empty_control_contains_same_procedure_and_no_source_commitment(source):
    card, evidence = _evidence(source)
    selected = _render(card, evidence)
    empty = manual.render_empty_memory_control(encode=_encode, tokenizer_id="unit-fixed-four-byte-proxy")
    assert selected.body.startswith(manual.APPLICABILITY_PREFIX)
    assert empty.body.startswith(manual.APPLICABILITY_PREFIX)
    assert selected.procedure_sha256 == empty.procedure_sha256 == _sha(manual.APPLICABILITY_PREFIX)
    assert empty.mechanism_id == "manual-selected-source-v1.empty"
    assert empty.source_memory_sha256 is empty.source_evidence_sha256 is empty.selection_sha256 is None
    assert empty.citations == () and "Historical memory bank: empty." in empty.body
    assert "generic instruction, not historical evidence" in empty.body
    assert card.source_task_id not in empty.body
    without_prefix = _selection(card, evidence)
    without_prefix["applicability_prefix"] = False
    assert not _render(card, evidence, without_prefix).body.startswith(manual.APPLICABILITY_PREFIX)


def test_selects_verified_public_tool_observation_and_retains_caution(traced):
    root, cell, card, output = traced
    index_pin = manual.safe._sha((output / "source-trace-index.json").read_bytes())
    evidence = build_source_evidence_with_tools(
        root, cell, production_allowlist=("package/core.py",), expected_trace_index_sha256=index_pin,
        allow_legacy_task_bound_trace=True)
    field = evidence["public_tool_observations"]["records"][0]["aggregated_output"]
    selection = _selection(card, evidence, [_excerpt(
        "/public_tool_observations/records/0/aggregated_output/text", field["text"])])
    result = _render(card, evidence, selection)
    assert "observed failure" in result.body and "exit_code=1" in result.body
    assert "not correctness or causal proof" in result.body
    assert "exported_field_truncated=false" in result.body
    assert result.citations[0].observation_original_sha256 == field["sha256"]
    assert result.citations[0].observation_truncated is False
    assert "PRIVATE_CANARY" not in result.body and "CAPTURE_COMMAND_CANARY" not in result.body
    evidence["public_tool_observations"]["records"][0]["event"] = "item.started"
    with pytest.raises(manual.ManualMemoryError, match="not a completed source observation"):
        _render(card, evidence, _selection(card, evidence))
