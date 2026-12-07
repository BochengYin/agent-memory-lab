"""Synthetic capture bytes and source evidence; no provider or dataset access."""

from dataclasses import replace
import hashlib
import json

import pytest

from agent_memory_lab.experiment_orchestrator.memory_probe_memory import MAX_FILE_BYTES
from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import CAPTURE_SCHEMA_V2
from tools.memory_rule_search.capture_admission import SourceCaptureEvidence, admit_capture


@pytest.fixture
def evidence():
    return SourceCaptureEvidence(
        source_task_id="synthetic-task", source_run_id="synthetic-run",
        source_revision="synthetic-revision", source_outcome="first_try_success",
        target_passed=True, regression_passed=True, cleanup_proven=True,
        candidate_unchanged=True, capture_completed=True, evidence_sha256="a" * 64,
    )


@pytest.fixture
def content():
    return {
        "schema": CAPTURE_SCHEMA_V2,
        "invariant": "Synthetic normalization is idempotent within its stated domain.",
        "concepts": ["normalize", "synthetic_path"],
        "affected_surfaces": ["synthetic.normalize"],
        "trigger": "A synthetic path is normalized more than once.",
        "verification_contexts": ["a normalized synthetic path", "nested synthetic composition"],
        "change_summary": "Preserved normalized synthetic inputs.",
        "preserve": "Retain nonempty path components.",
        "do_not_apply_when": "The public input is not a synthetic path.",
    }


def _raw(content):
    return json.dumps(content).encode()


def test_admission_uses_host_identity_and_separately_commits_raw_and_card(evidence, content):
    raw = _raw(content)
    admitted = admit_capture(raw, evidence)
    assert admitted.status == "admitted"
    assert admitted.card.source_task_id == evidence.source_task_id
    assert admitted.card.source_revision == evidence.source_revision
    assert admitted.card.memory_id == evidence.memory_id
    assert admitted.card.source_target_passed is admitted.card.source_regression_passed is True
    assert admitted.raw_sha256 == hashlib.sha256(raw).hexdigest()
    assert admitted.raw_bytes == len(raw)
    assert admitted.source_evidence_sha256 == evidence.evidence_sha256
    assert admitted.metadata()["card_sha256"] == admitted.card.content_sha256
    assert "invariant" not in admitted.metadata()
    assert admit_capture(raw, evidence) == admitted


@pytest.mark.parametrize("field", ["target_passed", "regression_passed", "cleanup_proven",
                                   "candidate_unchanged", "capture_completed"])
@pytest.mark.parametrize("value", [False, None])
def test_every_source_gate_must_be_proven_before_capture_parsing(evidence, field, value):
    result = admit_capture(b"not-json", replace(evidence, **{field: value}))
    assert result.status == "abstained"
    assert result.card is None
    assert result.reason.startswith(("source_", "capture_completion_"))


def test_positive_flags_without_source_evidence_commitment_do_not_admit(evidence, content):
    result = admit_capture(_raw(content), replace(evidence, evidence_sha256=None))
    assert result.status == "abstained"
    assert result.reason == "source_evidence_commitment_missing"


@pytest.mark.parametrize("raw", [None, b"", b" \t\n"])
def test_absent_or_empty_capture_is_explicit_abstention(evidence, raw):
    result = admit_capture(raw, evidence)
    assert result.status == "abstained"
    assert result.card is None
    assert result.reason == "capture_absent_or_empty"


@pytest.mark.parametrize("change", ["extra_identity", "missing_field", "wrong_schema",
                                   "bad_concept", "oversized_field", "one_context"])
def test_existing_v2_schema_remains_authoritative(evidence, content, change):
    if change == "extra_identity":
        content["source_run_id"] = "forged-model-run"
    elif change == "missing_field":
        del content["preserve"]
    elif change == "wrong_schema":
        content["schema"] = "memory-probe/success-capture/v1"
    elif change == "bad_concept":
        content["concepts"] = ["not an identifier"]
    elif change == "oversized_field":
        content["invariant"] = "x" * 769
    else:
        content["verification_contexts"] = ["only one"]
    result = admit_capture(_raw(content), evidence)
    assert result.status == "abstained"
    assert result.card is None
    assert result.reason == "capture_invalid_v2"


@pytest.mark.parametrize("raw", [b"not-json", b"\xff", b"[]", b"{}",
                                 b'JSON: {"schema":"capture"}', b'{"x":1,"x":2}'])
def test_malformed_bytes_are_not_repaired_or_exported_as_messages(evidence, raw):
    result = admit_capture(raw, evidence)
    assert result.status == "abstained"
    assert result.reason == "capture_invalid_v2"
    assert result.raw_sha256 == hashlib.sha256(raw).hexdigest()
    assert raw.decode("utf-8", errors="replace") not in result.reason


def test_capture_file_limit_is_existing_parser_limit(evidence):
    result = admit_capture(b"x" * (MAX_FILE_BYTES + 1), evidence)
    assert result.status == "abstained"
    assert result.reason == "capture_exceeds_existing_file_limit"


def test_source_run_revision_and_task_each_bind_card_identity(evidence, content):
    first = admit_capture(_raw(content), evidence)
    for field in ("source_run_id", "source_revision", "source_task_id"):
        other = admit_capture(_raw(content), replace(evidence, **{field: "synthetic-other"}))
        assert other.card.memory_id != first.card.memory_id
        assert other.source_binding_sha256 != first.source_binding_sha256
        assert other.raw_sha256 == first.raw_sha256


@pytest.mark.parametrize("field,value", [("target_passed", 1), ("cleanup_proven", 0),
                                       ("source_task_id", "../bad id"),
                                       ("evidence_sha256", "A" * 64),
                                       ("source_outcome", "unknown")])
def test_invalid_caller_evidence_is_an_error_not_model_abstention(evidence, field, value):
    with pytest.raises(ValueError):
        replace(evidence, **{field: value})


def test_forged_frozen_evidence_is_revalidated_and_raw_must_be_bytes(evidence, content):
    with pytest.raises(ValueError):
        admit_capture(json.dumps(content), evidence)
    object.__setattr__(evidence, "cleanup_proven", 1)
    with pytest.raises(ValueError):
        admit_capture(_raw(content), evidence)
