"""The new writeback strategy needs observed source capture, not just a v2 card."""
from dataclasses import replace
import json
from pathlib import Path

import pytest

from agent_memory_lab.experiment_orchestrator import memory_probe_capture_strategy as strategy
from agent_memory_lab.experiment_orchestrator import memory_probe_codex01591_memory as client
from agent_memory_lab.experiment_orchestrator import memory_probe_memory_v2 as memory_v2
from agent_memory_lab.experiment_orchestrator.memory_probe_protocol import ProbeTask
from tests.unit.test_rsi_codex01591_memory import _config
from tests.unit.test_rsi_source_evidence import source  # noqa: F401: fixture dependency
from tests.unit.test_rsi_transferable_source_admission import v2source  # noqa: F401
from tools.rsi_memory_study import source_evidence as evidence


def _write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value))


def _read(path):
    return json.loads(path.read_bytes())


def _reseal(root, cell):
    request = _read(root / "request.json")
    seal = _read(root / "request-seal.json")
    seal["request_sha256"] = evidence.safe._sha(evidence.safe._canonical(request))
    _write(root / "request-seal.json", seal)
    plan = _read(root / cell["stage"] / "plan.json")
    plan["config"]["notes"]["request_sha256"] = seal["request_sha256"]
    plan["sha256"] = evidence.safe._sha(evidence.safe._canonical(plan["config"]))
    _write(root / cell["stage"] / "plan.json", plan)


@pytest.fixture
def derived_source(v2source):
    root, _, work, original_card = v2source
    # Reidentify this synthetic fixture as an admitted public-only source. No
    # actual benchmark/source artifacts or candidate contents are consulted.
    for path in root.rglob("*"):
        if path.is_file() and path.suffix == ".json":
            path.write_text(path.read_text().replace("new-real-repo", "memory-probe-synthetic-v2")
                            .replace("exp-111", "numeric-source-v1"))
    public_root = evidence.PUBLIC_SCENARIO_ROOT
    package = public_root / "new-real-repo"
    package.rename(public_root / "memory-probe-synthetic-v2")
    package = public_root / "memory-probe-synthetic-v2"
    spec = package / "public/coding_tasks/exp-111.md"
    spec.rename(spec.with_name("numeric-source-v1.md"))
    scenario = package / "scenario.yaml"
    scenario.write_text(scenario.read_text().replace("new-real-repo", "memory-probe-synthetic-v2")
                        .replace("exp-111", "numeric-source-v1"))
    cell = _read(root / "cells.json")[0]
    card = replace(original_card, source_task_id=cell["task_id"], source_outcome="first_try_success")
    (root / cell["memory_file"]).unlink()
    memory_v2.write_transferable_memory_card(root, cell["memory_file"], card)
    _write(work / "memory-state/run-one/memory-probe/capture.json", evidence._capture_payload(card))
    descriptor = strategy.capture_strategy_descriptor(strategy.CAPTURE_STRATEGY_ID)
    request = _read(root / "request.json")
    assignment = request["cells"]
    request.update(_config(source=True), cells=assignment, capture_strategy=strategy.CAPTURE_STRATEGY_ID)
    _write(root / "request.json", request)
    helpers = {"run_stage.py", "profiles.py", "diagnostics.py", "source_evidence.py", "source_trace.py",
               "mechanisms.py", "codex01591_image.py", "lesson_stage.py", "transferable_lessons.py", "legacy_source.py"}
    for name in helpers - {"run_stage.py", "diagnostics.py"}:
        (root / name).write_text("# frozen synthetic helper\n")
    seal = _read(root / "request-seal.json")
    seal["execution_helpers"] = {name: evidence.safe._sha((root / name).read_bytes()) for name in helpers}
    _write(root / "request-seal.json", seal)
    plan = _read(root / cell["stage"] / "plan.json")
    config = plan["config"]
    config["capture_strategy"] = strategy.CAPTURE_STRATEGY_ID
    config["notes"]["capture_strategy"] = descriptor
    config["image"] = client.IMAGE_ID
    config["budget"].update(source_timeout_seconds=900, reader_timeout_seconds=900,
        source_max_attempts=1, capture_timeout_seconds=90, evaluation_timeout_seconds=120,
        agent_id="codex", source_effort="medium", reader_effort="medium", writer_effort="low")
    _write(root / cell["stage"] / "plan.json", plan)
    _reseal(root, cell)
    binding = _read(work / "probe-binding.json")
    binding["agent_image"] = client.IMAGE_ID
    _write(work / "probe-binding.json", binding)
    telemetry = _read(work / "telemetry.json")
    attempt = telemetry["attempts"][0]
    attempt.update(target_passed=True, regression_passed=True)
    telemetry["attempts"] = [attempt]
    capture_after = work / "private-candidate-snapshots/position-1/capture-after/package/core.py"
    capture_after.write_bytes((capture_after.parents[2] / "attempt-1/package/core.py").read_bytes())
    telemetry["provenance"]["agent_image"] = client.IMAGE_ID
    telemetry["capture_strategy"] = descriptor
    low = {"parallel_tool_calls": False, "reasoning_context": "all_turns", "reasoning_effort": "low", "verbosity": "low"}
    telemetry["native_client"] = {"client_id": client.CLIENT_ID, "profile_id": client.PROFILE_ID,
        "capture_format": "transferable-lesson-v2", "capture_strategy": descriptor, "expected_capture_parameters": low}
    gateway = {"status": "observed", "requested_model_id": "gpt-6.1-sol", "resolved_model_id": "gpt-6.1-sol",
        "parameters": low, "inference_parameter_capture_complete": True, "inference_request_count": 2,
        "model_request_count": 2, "content_sha256": "9" * 64}
    capture_evidence = {"capture_id": "run-one-capture", "task_position": 1,
        "source_attempt_id": attempt["attempt_id"], "source_feedback_id": "validated-success:" + attempt["evaluation_id"],
        "agent_session_id": telemetry["session_id"], "read_only_workspace_lease_id": "capture-read-only-lease:run-one-capture",
        "read_only_workspace_enforcement_evidence_id": "capture-read-only-enforcement:run-one-capture",
        "read_only_workspace_lease_activated_before_agent": True, "candidate_write_capability_absent_throughout": True,
        "candidate_write_attempt_count": 0, "read_only_workspace_lease_closed": True,
        "candidate_tree_before_sha256": attempt["candidate_snapshot_sha256"],
        "candidate_tree_after_sha256": attempt["candidate_snapshot_sha256"], "reasoning_effort": "low",
        "absolute_timeout_seconds": 90, "grant_revoked": True, "process_reaped": True, "streams_drained": True}
    prompt = strategy.build_derived_laws_capture_prompt(output_path="memory-probe/capture.json", source_outcome="first_try_success")
    telemetry["phases"] = [{"stage": "diagnostic", "result": "CandidateCompleted",
        "gateway_runtime": {**gateway, "parameters": {**low, "reasoning_effort": "medium"}}},
        {"stage": "evaluation", "result": "LearningOperationCompleted"},
        {"stage": "capture", "result": "LearningOperationCompleted", "gateway_runtime": gateway,
         "capture_strategy_id": strategy.CAPTURE_STRATEGY_ID, "capture_strategy_sha256": descriptor["sha256"],
         "capture_prompt_sha256": evidence.safe._sha(prompt.encode()), "capture_evidence": capture_evidence},
        {"stage": "close", "result": "LearningOperationCompleted"}]
    telemetry["capture_card"] = {"schema": memory_v2.MEMORY_SCHEMA_V2, "memory_id": card.memory_id,
        "content_sha256": card.content_sha256, "source_task_id": card.source_task_id, "source_revision": card.source_revision}
    _write(work / "telemetry.json", telemetry)
    files = {}
    for module in (strategy, memory_v2):
        relative = "experiment_orchestrator/" + Path(module.__file__).name
        raw = Path(module.__file__).read_bytes()
        files[relative] = evidence.safe._sha(raw)
        destination = root / cell["stage"] / "implementation-source" / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(raw)
    _write(root / cell["stage"] / "implementation.json", {"schema_version": "memory-probe-local-implementation-v1",
        "source_archive": "implementation-source", "files": files})
    return root, cell, work, card


def _admit(fixture):
    root, cell, _, card = fixture
    return evidence.admit_transferable_source_memory(root, cell["memory_file"], card.content_sha256,
        target_scenario_id=cell["scenario_id"], target_task_id="numeric-related-v1", arm="matched",
        declared_edges_path=root / "discovery.json")


def test_v3_source_admission_replays_exact_prompt_and_keeps_card_schema(derived_source):
    card, proof = _admit(derived_source)
    assert card == derived_source[3]
    observed = proof["source_capture_strategy"]
    assert observed["strategy_id"] == strategy.CAPTURE_STRATEGY_ID
    assert observed["strategy_sha256"] == strategy.capture_strategy_descriptor(strategy.CAPTURE_STRATEGY_ID)["sha256"]
    assert set(observed["prompt_builder_sources"]) == {
        "experiment_orchestrator/memory_probe_capture_strategy.py", "experiment_orchestrator/memory_probe_memory_v2.py"}
    assert proof["schema_version"] == "rsi-memory-v1.transferable-source-admission/v2"
    assert card.to_dict()["schema"] == memory_v2.MEMORY_SCHEMA_V2


@pytest.mark.parametrize("damage", ["prompt", "phase_strategy", "descriptor", "card", "capture_id", "feedback",
    "snapshot", "lease_closed", "write_count_bool", "capture_budget", "capture_effort", "diagnostic_wire",
    "boolean_wire", "request_count_bool", "request_count_mismatch", "capture_incomplete", "model", "source_attempts",
    "missing_strategy", "target_role", "builder_archive", "builder_manifest", "missing_helpers",
    "phase_order", "isolated_capture", "evaluation_type", "close_type"])
def test_v3_cannot_mint_a_card_from_mismatched_source_evidence(derived_source, damage):
    root, cell, work, _ = derived_source
    path = work / "telemetry.json"
    value = _read(path)
    capture = value["phases"][2]
    ev = capture["capture_evidence"]
    if damage == "prompt": capture["capture_prompt_sha256"] = "0" * 64
    elif damage == "phase_strategy": capture["capture_strategy_id"] = "transferable-lesson-v2"
    elif damage == "descriptor": value["capture_strategy"]["reader_schema_changed"] = 0
    elif damage == "card": value["capture_card"]["content_sha256"] = "0" * 64
    elif damage == "capture_id": ev["capture_id"] = "different-capture"
    elif damage == "feedback": ev["source_feedback_id"] = "validated-success:other"
    elif damage == "snapshot": ev["candidate_tree_after_sha256"] = "0" * 64
    elif damage == "lease_closed": ev["read_only_workspace_lease_closed"] = False
    elif damage == "write_count_bool": ev["candidate_write_attempt_count"] = False
    elif damage == "capture_budget": ev["absolute_timeout_seconds"] = 900
    elif damage == "capture_effort": ev["reasoning_effort"] = "medium"
    elif damage == "diagnostic_wire": value["phases"][0]["gateway_runtime"]["parameters"]["reasoning_effort"] = "low"
    elif damage == "boolean_wire": capture["gateway_runtime"]["parameters"]["parallel_tool_calls"] = 0
    elif damage == "request_count_bool": capture["gateway_runtime"]["inference_request_count"] = True
    elif damage == "request_count_mismatch": capture["gateway_runtime"]["model_request_count"] += 1
    elif damage == "capture_incomplete": capture["gateway_runtime"]["inference_parameter_capture_complete"] = False
    elif damage == "model": capture["gateway_runtime"]["resolved_model_id"] = "other"
    elif damage == "phase_order": value["phases"][1:3] = [value["phases"][2], value["phases"][1]]
    elif damage == "isolated_capture": value["phases"] = [capture]
    elif damage == "evaluation_type": value["phases"][1]["result"] = "LearningOperationStopped"
    elif damage == "close_type": value["phases"][3]["result"] = "LearningOperationFailed"
    elif damage in ("source_attempts", "missing_strategy", "target_role"):
        request = _read(root / "request.json")
        plan = _read(root / cell["stage"] / "plan.json")
        if damage == "source_attempts":
            request["source_attempts"] = plan["config"]["budget"]["source_max_attempts"] = 2
        elif damage == "missing_strategy": del request["capture_strategy"]
        else: request["cells"][0]["role"] = "target"
        _write(root / "request.json", request)
        _write(root / cell["stage"] / "plan.json", plan)
        _reseal(root, cell)
    elif damage == "builder_archive":
        (root / cell["stage"] / "implementation-source/experiment_orchestrator/memory_probe_capture_strategy.py").write_text("# other")
    elif damage == "builder_manifest":
        p = root / cell["stage"] / "implementation.json"
        manifest = _read(p)
        manifest["files"]["experiment_orchestrator/memory_probe_memory_v2.py"] = "0" * 64
        _write(p, manifest)
    else:
        p = root / "request-seal.json"
        seal = _read(p); del seal["execution_helpers"]; _write(p, seal)
    _write(path, value)
    with pytest.raises(evidence.SourceEvidenceError):
        _admit(derived_source)


def test_default_v2_does_not_call_new_builder_or_add_strategy_proof(v2source, monkeypatch):
    monkeypatch.setattr(strategy, "build_derived_laws_capture_prompt", lambda **kwargs: pytest.fail("new builder used by old source"))
    root, cell, _, card = v2source
    _, proof = evidence.admit_transferable_source_memory(root, cell["memory_file"], card.content_sha256,
        target_scenario_id=cell["scenario_id"], target_task_id="rel-222", arm="matched", declared_edges_path=root / "discovery.json")
    assert "source_capture_strategy" not in proof


@pytest.mark.parametrize("location", ["plan", "native", "phase"])
def test_unrequested_strategy_metadata_cannot_be_admitted_as_legacy_v2(v2source, location):
    root, cell, work, card = v2source
    if location == "plan":
        path = root / cell["stage"] / "plan.json"
        plan = _read(path)
        plan["config"]["capture_strategy"] = strategy.CAPTURE_STRATEGY_ID
        _write(path, plan)
        _reseal(root, cell)
    else:
        path = work / "telemetry.json"
        telemetry = _read(path)
        if location == "native":
            telemetry["native_client"] = {"capture_strategy": strategy.capture_strategy_descriptor(strategy.CAPTURE_STRATEGY_ID)}
        else:
            telemetry["phases"] = [{"stage": "capture", "capture_evidence": {"capture_id": "unexpected"}}]
        _write(path, telemetry)
    with pytest.raises(evidence.SourceEvidenceError, match="unrequested capture strategy"):
        evidence.admit_transferable_source_memory(root, cell["memory_file"], card.content_sha256,
            target_scenario_id=cell["scenario_id"], target_task_id="rel-222", arm="matched",
            declared_edges_path=root / "discovery.json")


@pytest.mark.parametrize("damage", [None, "reader", "two_attempts", "v1", "null", "unknown"])
def test_strategy_config_is_a_finite_source_only_opt_in(damage):
    config = _config(source=True)
    config["capture_strategy"] = strategy.CAPTURE_STRATEGY_ID
    if damage == "reader": config = {**_config(), "capture_strategy": strategy.CAPTURE_STRATEGY_ID}
    elif damage == "two_attempts": config["source_attempts"] = 2
    elif damage == "v1": config["capture_format"] = "original-card-v1"
    elif damage == "null": config["capture_strategy"] = None
    elif damage == "unknown": config["capture_strategy"] = "other"
    if damage is None:
        client.require_memory_client_config(config)
    else:
        with pytest.raises(ValueError): client.require_memory_client_config(config)


def test_strategy_execution_rejects_reader_and_preserves_old_target():
    base = dict(memory=None, memory_text=None, allow_source_memory=False, delivery=None,
        capture_format="transferable-lesson-v2")
    source = dict(base, task=ProbeTask("swe-context-sympy-10", "exp-19487"), source=True, success_capture=True)
    client.require_memory_client_execution(**source, capture_strategy=strategy.CAPTURE_STRATEGY_ID)
    target = dict(base, task=ProbeTask("swe-context-sympy-10", "rel-19484"), source=False, success_capture=False)
    client.require_memory_client_execution(**target)
    with pytest.raises(ValueError):
        client.require_memory_client_execution(**target, capture_strategy=strategy.CAPTURE_STRATEGY_ID)


def test_strategy_binding_adds_only_explicit_source_descriptor(tmp_path):
    from agent_memory_lab.experiment_orchestrator.formal_admission import FormalAgentRuntime
    from agent_memory_lab.implementations.agents.codex.agent import CodexCodingAgent
    from tests.unit.test_rsi_codex01591_memory import _image
    from tests.unit.test_rsi_memory_profiles import _base
    from tools.rsi_memory_study.profiles import build_rsi_profile
    runtime = FormalAgentRuntime("codex", "codex", "gpt-5.6-sol", (), CodexCodingAgent(), _image(tmp_path))
    profile = build_rsi_profile(_base(tmp_path, client.PROFILE_ID), client.PROFILE_ID,
                                role="source", inline_capture=True).gateway_profile
    arguments = dict(client_id=client.CLIENT_ID, success_capture=True,
                     reader_effort="medium", capture_format="transferable-lesson-v2")
    _, original = client.bind_memory_client_agent(runtime, profile, **arguments)
    _, explicit = client.bind_memory_client_agent(runtime, profile, **arguments,
                                                  capture_strategy=strategy.CAPTURE_STRATEGY_ID)
    assert "capture_strategy" not in original
    assert explicit == {**original, "capture_strategy": strategy.capture_strategy_descriptor(strategy.CAPTURE_STRATEGY_ID)}
    with pytest.raises(ValueError):
        client.bind_memory_client_agent(runtime, profile, **{**arguments, "success_capture": False},
                                        capture_strategy=strategy.CAPTURE_STRATEGY_ID)
