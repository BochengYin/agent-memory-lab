import copy
import hashlib
import json
import re

import pytest

from agent_memory_lab.experiment_orchestrator import memory_probe_capture_strategy as v3
from agent_memory_lab.experiment_orchestrator import memory_probe_capture_strategy_bounded as bounded
from agent_memory_lab.experiment_orchestrator import memory_probe_capture_strategy_router as router
from agent_memory_lab.experiment_orchestrator import memory_probe_memory_v2 as memory
from agent_memory_lab.experiment_orchestrator.memory_probe_memory import MemoryCardError


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


@pytest.fixture
def check():
    # Execute the exact trusted program delivered in the prompt, not a mirror
    # validator with potentially different limits. No model or workspace lease.
    namespace = {}
    exec(bounded.CAPTURE_VALIDATION_PROGRAM, namespace)
    return namespace["checked_capture_bytes"]


@pytest.fixture
def card():
    return {
        "schema": memory.CAPTURE_SCHEMA_V2,
        "invariant": "Observed: a public contract. Inferred (domain/conditions): one conditional consequence.",
        "trigger": "A related public concept occurs.",
        "concepts": ["contract", "public_value"],
        "affected_surfaces": ["Observed public consumer."],
        "verification_contexts": ["Observed boundary check.", "Not yet verified composition check."],
        "change_summary": "One public behavior was repaired.",
        "preserve": "Preserve unrelated behavior.",
        "do_not_apply_when": "The domain or public contract differs.",
    }


def test_actual_prompt_validator_round_trips_without_changing_card(check, card):
    before = copy.deepcopy(card)
    raw = check(card)
    assert type(raw) is bytes
    assert json.loads(raw) == card == before
    assert check(json.loads(raw)) == raw


def test_rejected_214_byte_context_requires_writer_revision_not_host_truncation(check, card):
    card["verification_contexts"][0] = "x" * 214
    before = copy.deepcopy(card)
    with pytest.raises(ValueError, match="UTF-8 byte"):
        check(card)
    assert card == before
    card["verification_contexts"][0] = "x" * 200
    assert json.loads(check(card))["verification_contexts"][0] == "x" * 200


def test_multibyte_text_is_counted_as_utf8_not_python_characters(check, card):
    card["verification_contexts"][0] = "界" * 67
    assert len(card["verification_contexts"][0]) == 67
    assert len(card["verification_contexts"][0].encode()) == 201
    with pytest.raises(ValueError, match="UTF-8 byte"):
        check(card)
    card["verification_contexts"][0] = "界" * 66 + "aa"
    assert len(card["verification_contexts"][0].encode()) == 200
    check(card)


@pytest.mark.parametrize("field,limit", list(memory._CONTENT_LIMITS_V2.items()))
def test_every_scalar_field_boundary_matches_existing_card_limits(check, card, field, limit):
    card[field] = "x" * limit
    check(card)
    card[field] += "x"
    with pytest.raises(ValueError, match="UTF-8 byte"):
        check(card)


@pytest.mark.parametrize("field,limits", list(memory._LIST_LIMITS_V2.items()))
def test_every_list_count_and_item_byte_boundary_is_executed(check, card, field, limits):
    low, high, limit = limits
    card[field] = ["x" * (limit - 1) + str(i) for i in range(low)]
    check(card)
    card[field][0] += "x"
    with pytest.raises(ValueError, match="UTF-8 byte"):
        check(card)
    card[field] = ["x" + str(i) for i in range(low - 1)]
    with pytest.raises(ValueError, match="list item count"):
        check(card)
    card[field] = ["x" + str(i) for i in range(high + 1)]
    with pytest.raises(ValueError, match="list item count"):
        check(card)


@pytest.mark.parametrize("mutation", [
    lambda x: x.update(extra="not permitted"),
    lambda x: x.pop("preserve"),
    lambda x: x.update(schema="another-schema"),
    lambda x: x.update(verification_contexts="text, not a list"),
    lambda x: x.update(verification_contexts=["duplicate", "duplicate"]),
    lambda x: x.update(concepts=["not a concept identifier"]),
    lambda x: x.update(invariant=True),
    lambda x: x.update(invariant=" \n\t"),
    lambda x: x.update(invariant="text\x00"),
    lambda x: x.update(invariant="\ud800"),
])
def test_shape_types_identity_text_and_unicode_are_validated(check, card, mutation):
    mutation(card)
    with pytest.raises((ValueError, UnicodeError)):
        check(card)


def test_text_controls_match_existing_parser_including_allowed_tab_newline_and_del(check, card):
    card["invariant"] = "allowed\ntext\t\x7f"
    check(card)
    card["invariant"] += "\x1f"
    with pytest.raises(ValueError, match="control character"):
        check(card)


def sized_card(card, size):
    # Fill otherwise legal fields to exercise total bytes independently of
    # scalar/item boundaries, including the exact 4500-byte writing target.
    result = copy.deepcopy(card)
    for key, limit in memory._CONTENT_LIMITS_V2.items():
        result[key] = "x" * limit
    result["affected_surfaces"] = [str(i) + "x" * 159 for i in range(6)]
    result["verification_contexts"] = [str(i) for i in range(6)]
    for i in range(6):
        current = len(json.dumps(result, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode())
        remaining = size - current
        if remaining <= 0:
            break
        result["verification_contexts"][i] += "x" * min(remaining, 200 - len(result["verification_contexts"][i]))
    assert len(json.dumps(result, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()) == size
    return result


def test_total_serialization_target_allows_4500_and_rejects_4501_without_parser_changes(check, card):
    assert len(check(sized_card(card, 4500))) == 4500
    with pytest.raises(ValueError, match="4500-byte serialization target"):
        check(sized_card(card, 4501))
    assert memory.MAX_CARD_BYTES_V2 == 5200
    assert memory.MAX_PROMPT_BYTES_V2 == 6000


@pytest.mark.parametrize("capture_format", ["original-card-v1", "transferable-lesson-v2"])
def test_absent_strategy_router_matches_old_validation(capture_format):
    assert router.validate_capture_strategy(None, capture_format=capture_format) is None


@pytest.mark.parametrize("value", [None, "", True, {}, [], "unregistered", "transferable-lesson-v2"])
def test_builder_and_descriptor_cannot_turn_unknown_or_none_into_a_strategy(value):
    with pytest.raises(ValueError):
        router.capture_prompt_builder(value)
    with pytest.raises(ValueError):
        router.capture_strategy_descriptor(value)


@pytest.mark.parametrize("capture_format", ["original-card-v1", None, [], "unregistered"])
def test_new_strategy_cannot_select_a_different_capture_format(capture_format):
    with pytest.raises(ValueError):
        router.validate_capture_strategy(router.BOUNDED_CAPTURE_STRATEGY_ID, capture_format=capture_format)


def test_routing_preserves_exact_v3_callable_descriptor_and_default_bytes():
    assert router.capture_prompt_builder(v3.CAPTURE_STRATEGY_ID) is v3.build_derived_laws_capture_prompt
    assert router.capture_strategy_descriptor(v3.CAPTURE_STRATEGY_ID) == v3.capture_strategy_descriptor(v3.CAPTURE_STRATEGY_ID)
    assert router.capture_strategy_descriptor(v3.CAPTURE_STRATEGY_ID)["sha256"] == "6209153cf56bafa4ca76cfdadb6ecbd4a3a86b31ed7b5a4901d908bdabf477c3"
    assert router.capture_prompt_builder(bounded.CAPTURE_STRATEGY_ID) is bounded.build_bounded_derived_laws_capture_prompt
    assert router.validate_capture_strategy(bounded.CAPTURE_STRATEGY_ID, capture_format="transferable-lesson-v2") == bounded.CAPTURE_STRATEGY_ID


@pytest.mark.parametrize("outcome,default_sha", [
    ("first_try_success", "8e02208ff7475d48d5c3461939b9064bc97549f52336bfcdc78d42ca0b47439e"),
    ("success_after_failure", "f565dec044efee7040ff703fed5989a21a77c8a3bcdd5b94f3e7a074647908e5"),
])
def test_new_prompt_is_exact_append_and_old_default_goldens_remain(outcome, default_sha):
    arguments = {"output_path": "/workspace/capture.json", "source_outcome": outcome}
    assert sha(memory.build_transferable_capture_prompt(**arguments)) == default_sha
    result = bounded.build_bounded_derived_laws_capture_prompt(**arguments)
    assert result == v3.build_derived_laws_capture_prompt(**arguments) + bounded.BOUNDED_CAPTURE_PROTOCOL
    assert result.count(bounded.CAPTURE_VALIDATION_PROGRAM) == 1
    assert len(result.encode()) <= 16000
    descriptor = router.capture_strategy_descriptor(bounded.CAPTURE_STRATEGY_ID)
    assert descriptor["reader_schema_changed"] is False
    definition = {key: value for key, value in descriptor.items() if key != "sha256"}
    assert descriptor["sha256"] == sha(json.dumps(definition, ensure_ascii=False, sort_keys=True, separators=(",", ":")))
    assert descriptor["protocol_sha256"] == sha(bounded.BOUNDED_CAPTURE_PROTOCOL)
    assert descriptor["protocol_bytes"] == len(bounded.BOUNDED_CAPTURE_PROTOCOL.encode())
    descriptor["protocol"] = "a caller cannot mutate the fixed protocol"
    assert router.capture_strategy_descriptor(bounded.CAPTURE_STRATEGY_ID)["protocol"] == bounded.BOUNDED_CAPTURE_PROTOCOL


@pytest.mark.parametrize("path,outcome", [
    ("/workspace/../capture.json", "first_try_success"),
    ("/workspace/capture.txt", "first_try_success"),
    ("/workspace/capture.json", "unknown"),
])
def test_new_builder_retains_old_path_and_outcome_validation(path, outcome):
    with pytest.raises(MemoryCardError):
        bounded.build_bounded_derived_laws_capture_prompt(output_path=path, source_outcome=outcome)


def test_combined_prompt_still_has_the_original_request_byte_bound(monkeypatch):
    monkeypatch.setattr(v3, "build_derived_laws_capture_prompt", lambda **_: "x" * 16000)
    with pytest.raises(ValueError, match="existing request bound"):
        bounded.build_bounded_derived_laws_capture_prompt(output_path="/workspace/capture.json", source_outcome="first_try_success")


def test_protocol_is_generic_and_does_not_claim_execution_or_semantic_proof():
    fixed = bounded.BOUNDED_CAPTURE_PROTOCOL
    assert not re.search(r"\b(?:sympy|django|sphinx|sign|abs|simplify|exp[-_]\d+|rel[-_]\d+)\b", fixed, re.I)
    for term in ("same read-only capture phase", "UTF-8", "same allowed file", "raise limits",
                 "new attempt", "serialization compliance only", "not establish a law's"):
        assert term in fixed
