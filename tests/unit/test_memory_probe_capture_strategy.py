import hashlib
import json
import re

import pytest

from agent_memory_lab.experiment_orchestrator import memory_probe_capture_strategy as strategy
from agent_memory_lab.experiment_orchestrator import memory_probe_memory_v2 as original
from agent_memory_lab.experiment_orchestrator.memory_probe_memory import MemoryCardError


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


@pytest.mark.parametrize("capture_format", ["original-card-v1", "transferable-lesson-v2"])
def test_absent_strategy_preserves_existing_capture_selection(capture_format):
    assert strategy.validate_capture_strategy(None, capture_format=capture_format) is None


@pytest.mark.parametrize("value", ["", "default", "transferable-lesson-v2", "arbitrary-v3", True, {}, []])
def test_unknown_or_untyped_strategy_cannot_fall_back_to_an_existing_writer(value):
    with pytest.raises(ValueError):
        strategy.validate_capture_strategy(value, capture_format="transferable-lesson-v2")


@pytest.mark.parametrize("capture_format", ["original-card-v1", "unknown", None, True])
def test_opt_in_is_bound_to_exact_v2_format(capture_format):
    with pytest.raises(ValueError):
        strategy.validate_capture_strategy(strategy.CAPTURE_STRATEGY_ID, capture_format=capture_format)


@pytest.mark.parametrize("capture_format", [None, "unknown", []])
def test_none_does_not_legitimize_an_unknown_capture_format(capture_format):
    with pytest.raises(ValueError):
        strategy.validate_capture_strategy(None, capture_format=capture_format)


def test_descriptor_is_a_fresh_self_consistent_commitment_not_a_mutable_registry():
    descriptor = strategy.capture_strategy_descriptor(strategy.CAPTURE_STRATEGY_ID)
    definition = {k: v for k, v in descriptor.items() if k != "sha256"}
    assert descriptor["sha256"] == sha(json.dumps(definition, sort_keys=True,
        separators=(",", ":"), ensure_ascii=False, allow_nan=False))
    assert descriptor["protocol_sha256"] == sha(strategy.DERIVED_LAWS_PROTOCOL)
    assert descriptor["protocol_bytes"] == len(strategy.DERIVED_LAWS_PROTOCOL.encode())
    assert descriptor["capture_schema"] == original.CAPTURE_SCHEMA_V2
    assert descriptor["card_schema"] == original.MEMORY_SCHEMA_V2
    assert descriptor["reader_schema_changed"] is False
    descriptor["protocol"] = "a caller cannot rewrite the fixed writer"
    assert strategy.capture_strategy_descriptor(strategy.CAPTURE_STRATEGY_ID)["protocol"] == strategy.DERIVED_LAWS_PROTOCOL
    with pytest.raises(ValueError):
        strategy.capture_strategy_descriptor(None)


@pytest.mark.parametrize("outcome,expected", [
    ("first_try_success", "8e02208ff7475d48d5c3461939b9064bc97549f52336bfcdc78d42ca0b47439e"),
    ("success_after_failure", "f565dec044efee7040ff703fed5989a21a77c8a3bcdd5b94f3e7a074647908e5"),
])
def test_old_prompt_goldens_and_new_append_are_byte_exact(outcome, expected):
    base = original.build_transferable_capture_prompt(output_path="/workspace/capture.json", source_outcome=outcome)
    assert sha(base) == expected
    new = strategy.build_derived_laws_capture_prompt(output_path="/workspace/capture.json", source_outcome=outcome)
    assert new == base + strategy.DERIVED_LAWS_PROTOCOL
    assert new.count(strategy.DERIVED_LAWS_PROTOCOL) == 1
    assert len(new.encode()) <= 16000
    assert "invariant=768" in new and "4500" in new
    assert original.MAX_PROMPT_BYTES_V2 == 6000


@pytest.mark.parametrize("path,outcome", [
    ("/workspace/../capture.json", "first_try_success"),
    ("/workspace/capture.txt", "first_try_success"),
    ("/workspace/capture.json", "unvalidated"),
])
def test_new_builder_keeps_original_output_and_success_outcome_validation(path, outcome):
    with pytest.raises(MemoryCardError):
        strategy.build_derived_laws_capture_prompt(output_path=path, source_outcome=outcome)


def test_fixed_protocol_does_not_contain_development_task_or_api_answers():
    fixed = strategy.DERIVED_LAWS_PROTOCOL
    assert not re.search(r"\b(?:sympy|django|sphinx|sign|abs|simplify|exp[-_]\d+|rel[-_]\d+)\b", fixed, re.I)
    assert "Observed:" in fixed and "Inferred (domain/conditions):" in fixed
    for term in ("composition", "inverse only where defined", "roundtrip", "cancellation",
                 "not establish that all consumers", "not yet verified", "do not force every category",
                 "existing fields", "output-file-only"):
        assert term in fixed
    # Only the fixed suffix is guarded: a source-owned path may contain source identifiers.
    prompt = strategy.build_derived_laws_capture_prompt(output_path="/workspace/sympy-capture.json",
                                                       source_outcome="first_try_success")
    assert "sympy-capture.json" in prompt


def test_new_protocol_cannot_overflow_the_existing_capture_request_bound(monkeypatch):
    monkeypatch.setattr(strategy, "build_transferable_capture_prompt", lambda **kwargs: "x" * 16000)
    with pytest.raises(ValueError, match="existing request bound"):
        strategy.build_derived_laws_capture_prompt(output_path="/workspace/capture.json",
                                                  source_outcome="first_try_success")
