import hashlib
import json

import pytest

from agent_memory_lab.experiment_orchestrator.memory_probe_memory import MemoryCardError
from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import (
    CAPTURE_SCHEMA_V2,
    MAX_PROMPT_BYTES_V2,
    PROTOCOL_VARIANT_IDS,
    TransferableLessonMemory,
    build_transferable_capture_prompt,
    concept_overlap,
    read_transferable_capture,
    render_lessons_prompt,
    select_cards,
)

CONTENT = {
    "invariant": "normalize_path(p) is idempotent and collapses repeated separators for any input.",
    "concepts": ["normalize_path", "separator", "PathLike"],
    "affected_surfaces": ["paths.normalize_path", "callers that join user paths"],
    "trigger": "A request that some path form is not normalized as expected.",
    "verification_contexts": [
        "paths nested inside larger joined paths",
        "PathLike objects as well as plain strings",
    ],
    "change_summary": "Moved separator collapsing into normalize_path itself.",
    "preserve": "Leading double slash on UNC-style paths.",
    "do_not_apply_when": "Inputs are URLs rather than filesystem paths.",
}
IDENTITY = dict(
    memory_id="m-1", source_task_id="exp-1", source_revision="rev-1",
    source_target_passed=True, source_regression_passed=True,
    source_outcome="first_try_success",
)


def card(**overrides):
    content = {**CONTENT, **overrides}
    for key in ("concepts", "affected_surfaces", "verification_contexts"):
        content[key] = tuple(content[key])
    return TransferableLessonMemory(**IDENTITY, **content)


def test_card_round_trips_through_capture_file(tmp_path):
    (tmp_path / "cap.json").write_text(
        json.dumps({"schema": CAPTURE_SCHEMA_V2, **CONTENT}), encoding="utf-8"
    )
    admitted = read_transferable_capture(tmp_path, "cap.json", **IDENTITY)
    assert admitted == card()
    assert admitted.to_dict()["schema"] == "memory-probe/transferable-lesson/v2"
    assert len(admitted.content_sha256) == 64


@pytest.mark.parametrize("passed", [(False, True), (True, False)])
def test_failed_source_cannot_be_admitted(tmp_path, passed):
    (tmp_path / "cap.json").write_text(
        json.dumps({"schema": CAPTURE_SCHEMA_V2, **CONTENT}), encoding="utf-8"
    )
    identity = {**IDENTITY, "source_target_passed": passed[0],
                "source_regression_passed": passed[1]}
    with pytest.raises(MemoryCardError):
        read_transferable_capture(tmp_path, "cap.json", **identity)


def test_capture_rejects_extra_or_missing_fields(tmp_path):
    (tmp_path / "a.json").write_text(
        json.dumps({"schema": CAPTURE_SCHEMA_V2, **CONTENT, "patch": "x"}), encoding="utf-8"
    )
    with pytest.raises(MemoryCardError):
        read_transferable_capture(tmp_path, "a.json", **IDENTITY)
    partial = {k: v for k, v in CONTENT.items() if k != "invariant"}
    (tmp_path / "b.json").write_text(
        json.dumps({"schema": CAPTURE_SCHEMA_V2, **partial}), encoding="utf-8"
    )
    with pytest.raises(MemoryCardError):
        read_transferable_capture(tmp_path, "b.json", **IDENTITY)


def test_v1_capture_schema_is_rejected(tmp_path):
    (tmp_path / "cap.json").write_text(
        json.dumps({"schema": "memory-probe/success-capture/v1", **CONTENT}), encoding="utf-8"
    )
    with pytest.raises(MemoryCardError):
        read_transferable_capture(tmp_path, "cap.json", **IDENTITY)


@pytest.mark.parametrize("overrides", [
    {"concepts": ()},
    {"concepts": ("has space",)},
    {"verification_contexts": ("only one",)},
    {"concepts": ("a", "a")},
    {"invariant": ""},
    {"invariant": "x" * 769},
])
def test_invalid_cards_are_rejected(overrides):
    with pytest.raises(MemoryCardError):
        card(**overrides)


def test_concept_overlap_uses_whole_tokens_and_dotted_parts():
    c = card(concepts=("normalize_path", "paths.join", "sep"))
    assert concept_overlap(c, "Calling normalize_path('a//b') keeps //") == ("normalize_path",)
    assert concept_overlap(c, "paths and join differ") == ("paths.join",)
    assert concept_overlap(c, "separator handling") == ()


def test_selection_drops_unrelated_and_ranks_by_overlap():
    weak = card(concepts=("normalize_path",))
    strong = TransferableLessonMemory(
        **{**IDENTITY, "memory_id": "m-2"},
        **{**CONTENT, "concepts": ("normalize_path", "PathLike"),
           "affected_surfaces": tuple(CONTENT["affected_surfaces"]),
           "verification_contexts": tuple(CONTENT["verification_contexts"])},
    )
    unrelated = card(concepts=("tokenizer",))
    task = "normalize_path should accept PathLike values"
    assert select_cards((weak, unrelated, strong), task) == (strong, weak)
    assert select_cards((unrelated,), task) == ()
    assert select_cards((weak, strong), task, limit=1) == (strong,)
    with pytest.raises(MemoryCardError):
        select_cards((weak,), task, limit=0)


def test_render_contains_protocol_and_matched_concepts_and_is_bounded():
    task = "normalize_path drops a separator"
    prompt = render_lessons_prompt((card(),), task)
    assert "How to use these lessons" in prompt
    assert "verification_contexts" in prompt
    payload = json.loads(prompt[prompt.index("[{"):])
    assert payload[0]["matched_concepts"] == ["normalize_path", "separator"]
    assert len(prompt.encode("utf-8")) <= MAX_PROMPT_BYTES_V2
    assert render_lessons_prompt((), task) == ""


def test_default_render_and_capture_match_prechange_hashes():
    prompt = render_lessons_prompt((card(),), "normalize_path drops a separator")
    explicit = render_lessons_prompt(
        (card(),), "normalize_path drops a separator", protocol_variant="transferable-lesson-v2"
    )
    assert prompt == explicit
    assert hashlib.sha256(prompt.encode()).hexdigest() == (
        "c58750987a68f22dd0315e63568882773be8c8eb2d0fa9a0b53e43fa3c1e8250"
    )
    protocol = prompt[prompt.index("How to use these lessons"):prompt.index("[{")]
    assert hashlib.sha256(protocol.encode()).hexdigest() == (
        "5755d03c9367638f97e1f2b24b597ed63393beada71ec775e94d020a25e51904"
    )
    capture = build_transferable_capture_prompt(
        output_path="memory/capture.json", source_outcome="first_try_success"
    )
    assert hashlib.sha256(capture.encode()).hexdigest() == (
        "6acad98f230882fa55d607a73163184ef8f0d6053579b37fadd48e79bbcde200"
    )


def test_paths_protocol_adds_only_the_declared_step_three_extension():
    extension = (
        "Derive an expected behavior for one small, structurally different composition or nested "
        "use from the current public contract and any applicable invariant before running the "
        "check; never take the implementation's output as the expected result. Also identify "
        "any dispatch or early-return path that can bypass the change, and check one nearby "
        "equivalent input form through each applicable path. If public evidence does not "
        "justify such a check, state the limitation rather than inventing a requirement."
    )
    old = render_lessons_prompt((card(),), "normalize_path")
    new = render_lessons_prompt(
        (card(),), "normalize_path", protocol_variant="transferable-lesson-paths-v1"
    )
    assert new == old.replace("\n4. ", " " + extension + "\n4. ", 1)
    assert json.loads(new[new.index("[{"):]) == json.loads(old[old.index("[{"):])
    assert render_lessons_prompt(
        (), "normalize_path", protocol_variant="transferable-lesson-paths-v1"
    ) == ""


def test_parameter_protocol_adds_only_the_declared_extension_to_paths():
    extension = (
        "When public evidence justifies instantiating an applicable invariant's input parameter, "
        "substitute one small structured input using the default types and only justified "
        "assumptions. Record its exact construction and derive the expected behavior before "
        "evaluating it; reuse the unchanged check after the change. If applicability cannot be "
        "justified, state the limitation."
    )
    paths = render_lessons_prompt(
        (card(),), "normalize_path", protocol_variant="transferable-lesson-paths-v1"
    )
    parameter = render_lessons_prompt(
        (card(),), "normalize_path", protocol_variant="transferable-lesson-parameter-v1"
    )
    assert parameter == paths.replace("\n4. ", " " + extension + "\n4. ", 1)
    assert json.loads(parameter[parameter.index("[{"):]) == json.loads(paths[paths.index("[{"):])
    assert render_lessons_prompt(
        (), "normalize_path", protocol_variant="transferable-lesson-parameter-v1"
    ) == ""


@pytest.mark.parametrize("variant", [None, True, [], "", "transferable-lesson-paths-v2",
                                     "transferable-lesson-parameter-v1.empty"])
@pytest.mark.parametrize("empty", [False, True])
def test_protocol_variant_fails_closed_even_for_an_empty_bank(variant, empty):
    with pytest.raises(MemoryCardError, match="unknown lesson protocol variant"):
        render_lessons_prompt(() if empty else (card(),), "normalize_path",
                              protocol_variant=variant)


@pytest.mark.parametrize("variant", PROTOCOL_VARIANT_IDS)
def test_render_protocol_is_task_agnostic(variant):
    # The fixed protocol must not carry content from any benchmark task.
    prompt = render_lessons_prompt((card(),), "normalize_path", protocol_variant=variant)
    protocol = prompt.split("[{")[0].lower()
    for leaked in ("sympy", "sign", "abs(", "simplify", "django", "sphinx"):
        assert leaked not in protocol


def test_capture_prompt_requests_lesson_not_patch_and_validates_path():
    prompt = build_transferable_capture_prompt(
        output_path="memory/capture.json", source_outcome="first_try_success"
    )
    assert CAPTURE_SCHEMA_V2 in prompt
    assert "not how to re-apply this patch" in prompt
    for bad in ("../x.json", "memory/x.txt", "a\\b.json"):
        with pytest.raises(MemoryCardError):
            build_transferable_capture_prompt(output_path=bad, source_outcome="first_try_success")
    with pytest.raises(MemoryCardError):
        build_transferable_capture_prompt(output_path="m.json", source_outcome="unknown")
