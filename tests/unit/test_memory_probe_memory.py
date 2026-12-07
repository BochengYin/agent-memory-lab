import json
import os
from dataclasses import FrozenInstanceError, replace
from pathlib import Path

import pytest

from agent_memory_lab.experiment_orchestrator.memory_probe_memory import (
    CAPTURE_SCHEMA,
    MAX_CARD_BYTES,
    MAX_FILE_BYTES,
    MAX_PROMPT_BYTES,
    MAX_PROMPT_TOKEN_UPPER_BOUND,
    MemoryCardError,
    MemoryExposureEvent,
    SourceValidatedMemory,
    build_success_capture_prompt,
    make_memory_event,
    read_memory_card,
    read_success_capture,
    render_memory_prompt,
    write_memory_card,
)


def _card(**changes: object) -> SourceValidatedMemory:
    values = {
        "memory_id": "example-source-1",
        "source_task_id": "example/exp-1",
        "source_revision": "a" * 64,
        "trigger": "An optional argument changes parser behavior.",
        "scope": ("example 1.2", "parser module; omitted optional argument"),
        "failed_approach": "Using truthiness erased an explicitly supplied empty value.",
        "correction": "Distinguish an omitted argument from a supplied empty value.",
        "explanation": "The visible empty-value check failed before and passed afterward.",
        "preserve": "Preserve the meaning of explicitly supplied empty values.",
        "do_not_apply_when": "Do not use when empty and omitted values are equivalent by contract.",
        "source_target_passed": True,
        "source_regression_passed": True,
        "source_outcome": "success_after_failure",
    }
    values.update(changes)
    return SourceValidatedMemory(**values)


def _capture_payload(card: SourceValidatedMemory | None = None) -> dict:
    payload = (card or _card()).to_dict()
    for key in (
        "memory_id", "source_task_id", "source_revision", "source_target_passed",
        "source_regression_passed", "source_outcome",
    ):
        payload.pop(key)
    return {"schema": CAPTURE_SCHEMA, **payload}


def _admit(tmp_path: Path, **changes: object) -> SourceValidatedMemory:
    provenance = {
        "memory_id": "example-source-1",
        "source_task_id": "example/exp-1",
        "source_revision": "a" * 64,
        "source_target_passed": True,
        "source_regression_passed": True,
        "source_outcome": "success_after_failure",
    }
    provenance.update(changes)
    return read_success_capture(tmp_path, "capture.json", **provenance)


def test_card_roundtrip_is_canonical_and_immutable(tmp_path: Path) -> None:
    card = _card()
    stored = write_memory_card(tmp_path, "cards/source.json", card)
    assert read_memory_card(tmp_path, "cards/source.json") == card
    document = json.loads(stored.read_bytes())
    assert document["content_sha256"] == card.content_sha256
    assert stored.read_bytes() == (
        json.dumps(document, sort_keys=True, ensure_ascii=False, separators=(",", ":")) + "\n"
    ).encode("utf-8")
    with pytest.raises(FrozenInstanceError):
        card.correction = "changed"
    with pytest.raises(MemoryCardError):
        write_memory_card(tmp_path, "cards/source.json", card)


@pytest.mark.parametrize(
    "changes",
    [
        {"source_target_passed": False},
        {"source_regression_passed": False},
        {"source_target_passed": 1},
        {"source_regression_passed": "true"},
        {"source_outcome": "unresolved_failure"},
        {"failed_approach": ""},
        {"scope": ["mutable list"]},
        {"scope": ()},
        {"scope": ("duplicate", "duplicate")},
        {"scope": ("x",) * 9},
        {"trigger": ""},
        {"trigger": "hidden\x00text"},
        {"correction": "x" * 1025},
        {"trigger": "中" * 171},
        {"explanation": "\ud800"},
    ],
)
def test_card_refuses_unvalidated_or_unbounded_content(changes: dict) -> None:
    with pytest.raises(MemoryCardError):
        _card(**changes)


def test_first_try_success_does_not_require_inventing_a_failure() -> None:
    card = _card(source_outcome="first_try_success", failed_approach="")
    assert card.failed_approach == ""


def test_whole_card_budget_is_enforced_even_when_fields_fit() -> None:
    with pytest.raises(MemoryCardError, match="total byte budget"):
        _card(
            trigger="t" * 512,
            scope=tuple(str(index) + "s" * 127 for index in range(8)),
            failed_approach="f" * 768,
            correction="c" * 1024,
            explanation="e" * 768,
            preserve="p" * 512,
            do_not_apply_when="d" * 512,
        )


@pytest.mark.parametrize("field", ["correction", "source_revision"])
def test_digest_detects_changed_content(tmp_path: Path, field: str) -> None:
    stored = write_memory_card(tmp_path, "source.json", _card())
    document = json.loads(stored.read_text())
    document["card"][field] = "tampered"
    stored.write_text(json.dumps(document))
    with pytest.raises(MemoryCardError, match="digest mismatch"):
        read_memory_card(tmp_path, "source.json")


@pytest.mark.parametrize("location", ["envelope", "card"])
def test_persisted_card_rejects_unexpected_keys(tmp_path: Path, location: str) -> None:
    stored = write_memory_card(tmp_path, "source.json", _card())
    document = json.loads(stored.read_text())
    payload = document if location == "envelope" else document["card"]
    payload["hidden_test_details"] = "must not cross the schema boundary"
    stored.write_text(json.dumps(document))
    with pytest.raises(MemoryCardError, match="unexpected fields"):
        read_memory_card(tmp_path, "source.json")


@pytest.mark.parametrize(
    "raw", [b"{} trailing", b"\xff", b'{"schema":1,"schema":2}', b'{"x":NaN}']
)
def test_capture_rejects_malformed_duplicate_or_nonfinite_json(tmp_path: Path, raw: bytes) -> None:
    (tmp_path / "capture.json").write_bytes(raw)
    with pytest.raises(MemoryCardError):
        _admit(tmp_path)


@pytest.mark.parametrize(
    "path", ["../outside.json", "/absolute.json", "a/../b.json", "a//b.json",
             "./a.json", "a\\b.json", "file\n.json", "source.txt"]
)
def test_memory_file_paths_refuse_traversal_and_ambiguity(tmp_path: Path, path: str) -> None:
    with pytest.raises(MemoryCardError):
        write_memory_card(tmp_path, path, _card())
    with pytest.raises(MemoryCardError):
        read_memory_card(tmp_path, path)


@pytest.mark.parametrize("location", ["root", "parent", "file"])
def test_memory_files_do_not_follow_symlinks(tmp_path: Path, location: str) -> None:
    real = tmp_path / "real"
    real.mkdir()
    write_memory_card(real, "source.json", _card())
    if location == "root":
        link = tmp_path / "linked-root"
        link.symlink_to(real, target_is_directory=True)
        root, relative = link, "source.json"
    elif location == "parent":
        (tmp_path / "linked-parent").symlink_to(real, target_is_directory=True)
        root, relative = tmp_path, "linked-parent/source.json"
    else:
        (tmp_path / "linked.json").symlink_to(real / "source.json")
        root, relative = tmp_path, "linked.json"
    with pytest.raises(MemoryCardError):
        read_memory_card(root, relative)
    with pytest.raises(MemoryCardError):
        write_memory_card(root, relative, _card())


def test_nonregular_aliased_and_oversized_files_are_refused(tmp_path: Path) -> None:
    stored = write_memory_card(tmp_path, "source.json", _card())
    os.link(stored, tmp_path / "alias.json")
    with pytest.raises(MemoryCardError, match="without aliases"):
        read_memory_card(tmp_path, "alias.json")
    os.mkfifo(tmp_path / "pipe.json")
    with pytest.raises(MemoryCardError, match="regular file"):
        read_memory_card(tmp_path, "pipe.json")
    (tmp_path / "big.json").write_bytes(b" " * (MAX_FILE_BYTES + 1))
    with pytest.raises(MemoryCardError, match="byte budget"):
        read_memory_card(tmp_path, "big.json")


def test_success_capture_uses_caller_owned_provenance(tmp_path: Path) -> None:
    (tmp_path / "capture.json").write_text(json.dumps(_capture_payload()))
    card = _admit(tmp_path)
    assert card == _card()
    assert card.content_sha256 == _card().content_sha256
    with pytest.raises(MemoryCardError, match="both pass"):
        _admit(tmp_path, source_regression_passed=False)


@pytest.mark.parametrize(
    "forged_field", ["source_target_passed", "source_task_id", "source_outcome", "hidden_tests"]
)
def test_agent_capture_cannot_author_its_own_validation(tmp_path: Path, forged_field: str) -> None:
    (tmp_path / "capture.json").write_text(
        json.dumps({**_capture_payload(), forged_field: True})
    )
    with pytest.raises(MemoryCardError, match="unexpected fields"):
        _admit(tmp_path)


def test_capture_prompt_exposes_only_released_status_and_declared_output() -> None:
    prompt = build_success_capture_prompt(
        output_path="/capture/one.json", source_outcome="success_after_failure"
    )
    assert '"/capture/one.json"' in prompt
    assert "Do not modify the candidate" in prompt
    assert "publicly observable trial-and-error" in prompt
    assert "both check groups passed" in prompt
    assert len(prompt.encode()) < MAX_PROMPT_BYTES
    with pytest.raises(MemoryCardError):
        build_success_capture_prompt(
            output_path="../outside.json", source_outcome="first_try_success"
        )


def test_rendering_retains_conditions_with_a_conservative_token_bound() -> None:
    card = _card()
    prompt = render_memory_prompt(card)
    assert card.do_not_apply_when in prompt
    assert card.preserve in prompt
    assert "transfer usefulness is unknown" in prompt
    assert len(prompt.encode()) <= MAX_PROMPT_BYTES == MAX_PROMPT_TOKEN_UPPER_BOUND
    assert len(json.dumps(card.to_dict()).encode()) < MAX_CARD_BYTES


def test_selection_alone_is_never_reported_as_exposure_or_application() -> None:
    card = _card()
    events = ()
    assert not any(event.event_type == "memory_exposed" for event in events)
    selected = make_memory_event(
        card, task_id="target-1", event_type="memory_selected", stage="task_start",
        occurred_at="2026-09-18T08:00:00+00:00",
    )
    events = (selected,)
    assert not any(event.event_type == "memory_exposed" for event in events)
    assert set(selected.to_dict()) == {
        "schema", "task_id", "memory_id", "content_sha256", "event_type", "stage", "occurred_at"
    }
    assert card.correction not in json.dumps(selected.to_dict())
    exposed = make_memory_event(
        card, task_id="target-1", event_type="memory_exposed", stage="task_start"
    )
    assert exposed.content_sha256 == selected.content_sha256
    with pytest.raises(FrozenInstanceError):
        exposed.event_type = "memory_applied"
    with pytest.raises(MemoryCardError, match="cannot claim"):
        replace(exposed, event_type="memory_applied")


def test_exposure_requires_a_timezone_and_known_stage() -> None:
    with pytest.raises(MemoryCardError, match="timezone"):
        MemoryExposureEvent(
            "task", "memory", "a" * 64, "memory_exposed", "task_start", "2026-09-18T08:00:00"
        )
    with pytest.raises(MemoryCardError, match="unknown memory exposure stage"):
        make_memory_event(_card(), task_id="task", event_type="memory_selected", stage="applied")
