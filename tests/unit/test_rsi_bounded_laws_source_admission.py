"""v4 reuses source admission without weakening v3 provenance or byte limits."""
from pathlib import Path

import pytest

from agent_memory_lab.experiment_orchestrator import memory_probe_capture_strategy as v3
from agent_memory_lab.experiment_orchestrator import memory_probe_capture_strategy_bounded as v4
from agent_memory_lab.experiment_orchestrator import memory_probe_capture_strategy_router as router
from agent_memory_lab.experiment_orchestrator import memory_probe_codex01591_memory as client
from agent_memory_lab.experiment_orchestrator import memory_probe_memory_v2 as memory_v2
from agent_memory_lab.experiment_orchestrator.memory_probe_protocol import ProbeTask
from tests.unit.test_rsi_codex01591_memory import _config
from tests.unit.test_rsi_derived_laws_source_admission import (
    _admit, _read, _reseal, _write, derived_source, source, v2source,
)
from tools.rsi_memory_study import source_evidence as evidence


@pytest.fixture
def bounded_source(derived_source):
    root, cell, work, card = derived_source
    strategy_id = router.BOUNDED_CAPTURE_STRATEGY_ID
    descriptor = router.capture_strategy_descriptor(strategy_id)
    request = _read(root / "request.json")
    request["capture_strategy"] = strategy_id
    _write(root / "request.json", request)
    path = root / cell["stage"] / "plan.json"
    plan = _read(path)
    plan["config"]["capture_strategy"] = strategy_id
    plan["config"]["notes"]["capture_strategy"] = descriptor
    _write(path, plan)
    _reseal(root, cell)
    telemetry = _read(work / "telemetry.json")
    telemetry["capture_strategy"] = descriptor
    telemetry["native_client"]["capture_strategy"] = descriptor
    capture = telemetry["phases"][2]
    capture.update(capture_strategy_id=strategy_id, capture_strategy_sha256=descriptor["sha256"],
        capture_prompt_sha256=evidence.safe._sha(router.capture_prompt_builder(strategy_id)(
            output_path="memory-probe/capture.json", source_outcome="first_try_success").encode()))
    _write(work / "telemetry.json", telemetry)
    path = root / cell["stage"] / "implementation.json"
    implementation = _read(path)
    for module in (v4, router):
        relative = "experiment_orchestrator/" + Path(module.__file__).name
        raw = Path(module.__file__).read_bytes()
        implementation["files"][relative] = evidence.safe._sha(raw)
        destination = root / cell["stage"] / "implementation-source" / relative
        destination.write_bytes(raw)
    _write(path, implementation)
    return root, cell, work, card


def test_v4_admission_replays_exact_actual_builder_and_three_supplier_sources(bounded_source):
    card, proof = _admit(bounded_source)
    assert card == bounded_source[3]
    actual = proof["source_capture_strategy"]
    assert set(actual) == {"strategy_id", "strategy_sha256", "capture_prompt_sha256",
                           "capture_evidence_sha256", "prompt_builder_sources"}
    assert actual["strategy_id"] == router.BOUNDED_CAPTURE_STRATEGY_ID
    assert actual["strategy_sha256"] == router.capture_strategy_descriptor(router.BOUNDED_CAPTURE_STRATEGY_ID)["sha256"]
    assert actual["prompt_builder_sources"] == {"experiment_orchestrator/" + Path(module.__file__).name:
        evidence.safe._sha(Path(module.__file__).read_bytes()) for module in (v3, memory_v2, v4)}
    assert "experiment_orchestrator/memory_probe_capture_strategy_router.py" not in actual["prompt_builder_sources"]
    assert "self_validation_executed" not in actual
    assert proof["capture_format"] == "transferable-lesson-v2"


def test_router_keeps_v3_proof_exactly_two_original_supplier_modules(derived_source):
    root, cell, work, _ = derived_source
    _, proof = _admit(derived_source)
    capture = _read(work / "telemetry.json")["phases"][2]
    assert router.capture_prompt_builder(v3.CAPTURE_STRATEGY_ID) is v3.build_derived_laws_capture_prompt
    assert router.capture_strategy_descriptor(v3.CAPTURE_STRATEGY_ID) == v3.capture_strategy_descriptor(v3.CAPTURE_STRATEGY_ID)
    assert proof["source_capture_strategy"] == {
        "strategy_id": v3.CAPTURE_STRATEGY_ID,
        "strategy_sha256": v3.capture_strategy_descriptor(v3.CAPTURE_STRATEGY_ID)["sha256"],
        "capture_prompt_sha256": capture["capture_prompt_sha256"],
        "capture_evidence_sha256": evidence.safe._sha(evidence.safe._canonical(capture["capture_evidence"])),
        "prompt_builder_sources": {"experiment_orchestrator/" + Path(module.__file__).name:
            evidence.safe._sha(Path(module.__file__).read_bytes()) for module in (v3, memory_v2)},
    }
    assert proof["source_stage_plan_sha256"] == _read(root / cell["stage"] / "plan.json")["sha256"]


@pytest.mark.parametrize("damage", ["v3_prompt", "v3_descriptor", "wrong_actual_builder", "missing_bounded_archive",
    "changed_bounded_archive", "bounded_manifest", "missing_router_archive", "changed_router_archive",
    "router_manifest", "capture_budget", "source_attempts", "unsupported_strategy"])
def test_v4_does_not_admit_an_unexecuted_or_mismatched_capture_path(bounded_source, monkeypatch, damage):
    root, cell, work, _ = bounded_source
    if damage == "wrong_actual_builder":
        monkeypatch.setattr(router, "capture_prompt_builder", lambda _: v3.build_derived_laws_capture_prompt)
    elif damage in {"missing_bounded_archive", "changed_bounded_archive", "missing_router_archive", "changed_router_archive"}:
        name = "memory_probe_capture_strategy_router.py" if "router" in damage else "memory_probe_capture_strategy_bounded.py"
        path = root / cell["stage"] / "implementation-source/experiment_orchestrator" / name
        if damage.startswith("missing_"): path.unlink()
        else: path.write_text("# wrong bounded source\n")
    elif damage in {"bounded_manifest", "router_manifest"}:
        path = root / cell["stage"] / "implementation.json"
        name = "memory_probe_capture_strategy_router.py" if damage == "router_manifest" else "memory_probe_capture_strategy_bounded.py"
        value = _read(path); value["files"]["experiment_orchestrator/" + name] = "0" * 64
        _write(path, value)
    elif damage in {"source_attempts", "unsupported_strategy"}:
        path = root / "request.json"; value = _read(path)
        plan_path = root / cell["stage"] / "plan.json"; plan = _read(plan_path)
        if damage == "source_attempts":
            value["source_attempts"] = plan["config"]["budget"]["source_max_attempts"] = 2
        else: value["capture_strategy"] = "transferable-derived-laws-unregistered-v5"
        _write(path, value); _write(plan_path, plan); _reseal(root, cell)
    else:
        path = work / "telemetry.json"; value = _read(path); capture = value["phases"][2]
        if damage == "v3_prompt":
            capture["capture_prompt_sha256"] = evidence.safe._sha(v3.build_derived_laws_capture_prompt(
                output_path="memory-probe/capture.json", source_outcome="first_try_success").encode())
        elif damage == "v3_descriptor": value["native_client"]["capture_strategy"] = v3.capture_strategy_descriptor(v3.CAPTURE_STRATEGY_ID)
        else: capture["capture_evidence"]["absolute_timeout_seconds"] = 180
        _write(path, value)
    with pytest.raises(evidence.SourceEvidenceError):
        _admit(bounded_source)


def test_v4_does_not_raise_or_truncate_the_existing_200_byte_item_limit(bounded_source):
    root, cell, work, card = bounded_source
    path = root / cell["memory_file"]
    value = _read(path)
    # A compact synthetic raw card whose single item is exactly 214 UTF-8
    # bytes. The bound remains 200 and the source's actual formal flags remain
    # true; admission failure cannot turn it into a repaired/passing card.
    item = "界" * 71 + "x"
    assert len(item.encode()) == 214
    value["card"]["verification_contexts"][0] = item
    value["content_sha256"] = evidence.safe._sha(evidence.safe._canonical(value["card"]))
    _write(path, value)
    before = path.read_bytes()
    with pytest.raises(evidence.SourceEvidenceError):
        _admit(bounded_source)
    assert path.read_bytes() == before
    actual = _read(work / "telemetry.json")["attempts"][0]
    assert actual["target_passed"] is actual["regression_passed"] is True
    assert len(card.verification_contexts[0].encode()) <= 200


@pytest.mark.parametrize("damage", [None, "target", "v1", "two_attempts", "null"])
def test_bounded_strategy_is_still_one_attempt_source_only(damage):
    config = _config(source=True)
    config["capture_strategy"] = router.BOUNDED_CAPTURE_STRATEGY_ID
    if damage == "target": config = {**_config(), "capture_strategy": router.BOUNDED_CAPTURE_STRATEGY_ID}
    elif damage == "v1": config["capture_format"] = "original-card-v1"
    elif damage == "two_attempts": config["source_attempts"] = 2
    elif damage == "null": config["capture_strategy"] = None
    if damage is None: client.require_memory_client_config(config)
    else:
        with pytest.raises(ValueError): client.require_memory_client_config(config)


def test_bounded_strategy_does_not_open_target_execution_or_writer_only_binding():
    arguments = dict(memory=None, memory_text=None, allow_source_memory=False, delivery=None,
                     capture_format="transferable-lesson-v2", capture_strategy=router.BOUNDED_CAPTURE_STRATEGY_ID)
    client.require_memory_client_execution(task=ProbeTask("swe-context-sympy-10", "exp-19487"),
        source=True, success_capture=True, **arguments)
    with pytest.raises(ValueError):
        client.require_memory_client_execution(task=ProbeTask("swe-context-sympy-10", "rel-19484"),
            source=False, success_capture=False, **arguments)
