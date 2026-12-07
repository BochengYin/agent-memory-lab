from __future__ import annotations

import copy
from dataclasses import replace
import hashlib

import pytest

from agent_memory_lab.experiment_orchestrator.memory_probe_memory import render_memory_prompt
from tests.unit.test_rsi_source_evidence import source as verified_source
from tools.rsi_memory_study import mechanisms
from tools.rsi_memory_study.source_evidence import build_source_evidence


def _encode(text):
    return list(range((len(text.encode("utf-8")) + 3) // 4))


@pytest.fixture
def source(verified_source):
    root, cell, _, card, _ = verified_source
    evidence = build_source_evidence(root, cell, production_allowlist=("package/core.py",))
    return card, evidence


def _render(source, variant_id="successful-diff-v1", **kwargs):
    card, evidence = source
    return mechanisms.render_memory_variant(
        card, evidence, variant_id=variant_id, encode=_encode,
        tokenizer_id="unit-fixed-four-byte-proxy", **kwargs,
    )


def test_original_body_is_unchanged_with_distinct_body_and_source_hashes(source):
    card, _ = source
    result = _render(source, "original-card-v1")
    assert result.body == render_memory_prompt(card)
    assert result.body_sha256 == hashlib.sha256(result.body.encode()).hexdigest()
    assert result.source_memory_sha256 == card.content_sha256
    assert result.body_sha256 != result.source_memory_sha256
    assert result.truncated is False
    assert result.payload_truncated_bytes == 0
    assert result.selected_attempt_numbers == ()
    assert result.excluded_change_count == 2
    assert result.token_count_kind == "caller_frozen_proxy_not_provider_billing"


def test_successful_diff_projects_only_successful_source_production(source):
    card, evidence = source
    result = _render(source)
    assert result == _render(source)
    assert card.source_revision in result.body
    assert "not a patch against the current task" in result.body
    assert "return value / 2" in result.body
    assert "return value / 1" not in result.body
    assert "MUST_NOT_BE_EXPORTED" not in result.body
    assert evidence["public_issue"]["text"] not in result.body
    assert result.selected_attempt_numbers == (2,)
    assert result.excluded_attempt_count == 1
    assert result.excluded_change_count == 1
    assert len(result.renderer_sha256) == 64
    assert result.source_evidence_sha256 == mechanisms.safe._sha(
        mechanisms.safe.canonical_writer_source_evidence_bytes(evidence))


def test_failure_success_comparison_preserves_observed_outcomes_without_inventing_errors(source):
    result = _render(source, "failure-success-diff-v1")
    assert "Source submission 1: target-check=FAIL, regression-check=PASS" in result.body
    assert "Source submission 2: target-check=PASS, regression-check=PASS" in result.body
    assert "return value / 1" in result.body and "return value / 2" in result.body
    assert "hidden assertions" in result.body
    assert "MUST_NOT_BE_EXPORTED" not in result.body
    assert result.observed_failed_submission is True
    assert result.selected_attempt_numbers == (1, 2)
    assert result.excluded_attempt_count == result.excluded_change_count == 0


def test_first_submission_success_explicitly_reports_no_observed_failure(source):
    card, evidence = copy.deepcopy(source)
    card = replace(card, source_outcome="first_try_success", failed_approach="")
    evidence["source_memory_sha256"] = card.content_sha256
    evidence["attempts"] = evidence["attempts"][:1]
    evidence["attempts"][0]["target_passed"] = True
    result = _render((card, evidence), "failure-success-diff-v1")
    assert "No failed evaluator submission was recorded" in result.body
    assert "target-check=FAIL" not in result.body
    assert result.observed_failed_submission is False
    assert result.selected_attempt_numbers == (1,)


def test_truncation_obeys_both_ceilings_and_accounts_for_prefix_exclusion(source):
    success = _render(source)
    max_bytes = success.byte_count + len(mechanisms._CONTRAST_MARKER.encode()) + 80
    result = _render(source, "failure-success-diff-v1", max_bytes=max_bytes, max_tokens=4096)
    assert result.truncated is True
    assert "Failed source submission prefix truncated" in result.body
    assert result.byte_count <= max_bytes and result.proxy_tokens <= 4096
    assert result.proxy_tokens == len(_encode(result.body))
    assert result.payload_retained_bytes + result.payload_truncated_bytes == result.payload_total_bytes
    assert result.payload_retained_lines + result.payload_truncated_lines == result.payload_total_lines
    assert result.payload_truncated_bytes > 0
    assert result.fully_retained_attempt_numbers == (2,)
    assert result.body.endswith(mechanisms._submission_payload(source[1]["attempts"][-1]))
    assert result == _render(source, "failure-success-diff-v1", max_bytes=max_bytes, max_tokens=4096)
    with pytest.raises(mechanisms.MemoryRenderError, match="refusing to truncate"):
        _render(source, "original-card-v1", max_bytes=600, max_tokens=140)


def test_contrast_rejects_a_budget_that_would_hide_the_successful_submission(source):
    success = _render(source)
    with pytest.raises(mechanisms.MemoryRenderError, match="complete successful submission"):
        _render(source, "failure-success-diff-v1", max_bytes=success.byte_count - 1, max_tokens=4096)


@pytest.mark.parametrize("change", [
    "task", "card_hash", "source_revision", "schema", "source_extra", "top_extra",
    "attempt_extra", "unsafe_path", "last_failure", "early_success", "ordering",
    "entry_hash", "diff_header", "issue_hash",
])
def test_fails_closed_on_source_binding_history_or_field_boundary_mismatch(source, change):
    card, evidence = copy.deepcopy(source)
    if change == "task":
        evidence["source_task_id"] = "future-task"
    elif change == "card_hash":
        evidence["source_memory_sha256"] = "0" * 64
    elif change == "source_revision":
        evidence["source"]["source_revision"] = "another-revision"
    elif change == "schema":
        evidence["schema_version"] = "other-schema"
    elif change == "source_extra":
        evidence["source"]["future_target"] = "forbidden"
    elif change == "top_extra":
        evidence["target_audit"] = {"solution": "forbidden"}
    elif change == "attempt_extra":
        evidence["attempts"][0]["provider_trace"] = "forbidden"
    elif change == "unsafe_path":
        evidence["production_diff_allowlist"] = ["private/reference_solution.py"]
        evidence["attempts"][0]["production_changes_from_task_entry"][0]["path"] = "private/reference_solution.py"
    elif change == "last_failure":
        evidence["attempts"][-1]["regression_passed"] = False
    elif change == "early_success":
        evidence["attempts"][0]["target_passed"] = True
    elif change == "ordering":
        evidence["attempts"].reverse()
    elif change == "entry_hash":
        evidence["attempts"][-1]["production_changes_from_task_entry"][0]["before_sha256"] = "9" * 64
    elif change == "diff_header":
        evidence["attempts"][-1]["production_changes_from_task_entry"][0]["diff"] = "--- private/answer.py\n+++ future.py\n@@ -1 +1 @@\n-answer\n+answer\n"
    else:
        evidence["public_issue"]["text"] = "future issue substituted"
    with pytest.raises(mechanisms.MemoryRenderError):
        _render((card, evidence), "failure-success-diff-v1")


def test_refuses_wrong_evidence_pin_and_invalid_proxy_or_impossible_budget(source):
    with pytest.raises(mechanisms.MemoryRenderError, match="evidence commitment"):
        _render(source, expected_evidence_sha256="0" * 64)
    with pytest.raises(mechanisms.MemoryRenderError, match="source header"):
        _render(source, max_bytes=256, max_tokens=16)
    card, evidence = source
    with pytest.raises(mechanisms.MemoryRenderError, match="integer token IDs"):
        mechanisms.render_memory_variant(card, evidence, variant_id="successful-diff-v1",
                                         encode=lambda text: list(text), tokenizer_id="invalid")
