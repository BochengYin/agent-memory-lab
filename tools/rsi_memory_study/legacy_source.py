"""Admit the one historical pilot card as an explicit development control.

The pilot predates RSI Study requests and cell seals. Its evidence is verified
in its own format, without manufacturing a modern source cell or re-minting
the original memory. This finite bridge is not a generic legacy importer.
"""

from __future__ import annotations

from pathlib import Path

from agent_memory_lab.experiment_orchestrator import memory_probe_writer_evidence as safe
from agent_memory_lab.experiment_orchestrator.memory_probe_memory import (
    read_memory_card, read_success_capture,
)
from agent_memory_lab.experiment_orchestrator.memory_probe_protocol import (
    probe_plan_from_dict, seal_probe_plan,
)
from tools.rsi_memory_study.source_evidence import SourceEvidenceError

PILOT_ROOT = "artifacts/memory-probe-v1/20260918-pilot-001"
PILOT_MEMORY = "memories/d9ac53ab170db9ef.json"
PILOT_MEMORY_SHA256 = "93a1db364d5b269ac87f591dc870bf038743d76a764802b588e41a38acafe0e9"
PILOT_RUN = "mp-4dae99e8-95b4de796e13-source-d9ac53ab170db9ef"
PILOT_PLAN_SEAL = "4dae99e8f79a7f6c3cd9688be5e08fd851c47d24cb3ec7435457b95976447449"
_PREFIX = "work/" + PILOT_RUN
_CAPTURE = _PREFIX + "/memory-state/" + PILOT_RUN + "/memory-probe/capture.json"
_ISSUE = _PREFIX + "/coding-tasks/position-1/materialized-task/coding_task/specification.md"
_PUBLIC_ISSUE = ("benchmarks/coding_agent_memory_continuity/repository_scenarios/"
                 "swe-context-sympy-10/public/coding_tasks/exp-19487.md")
_PINNED_METADATA = {
    "plan.json": "3fececf64b18ac187230c21bd5b4f2433243059ca9670e9fa7e370dcf35fb3c7",
    "report.json": "60c4dac2f871ce7f39b5b0fae406839c80a88a5ee2cbe8534b5db2bf66fe7ff6",
    "implementation.json": "5f9c8f7772b174d26e9c1eb49e6c5871ba85a2cb5203e4bffd7cb780023dade7",
    PILOT_MEMORY: "43c14e34878d2abb653bdb7acd53b847d9a803d70e194ae7a10703f32cc33668",
    _PREFIX + "/telemetry.json": "e12239dd797a1332b334be1c5bdf0fc85499f258fc7cf5dd45cd9f5982c1bf69",
    _PREFIX + "/probe-binding.json": "296a323303bc13ec5c5bda110382aba3c3cc2b4c9d8f0337950cf04c94a006d4",
    _CAPTURE: "b3137a6808f28f9018752bbc922d3aa7d07d2ce91faea6b3d349e6ae30973da9",
    _ISSUE: "952916114c86699067118d754821defba5fcf4a05261c08528721d0f90508e4d",
}


def _require(condition, reason):
    if not condition:
        raise SourceEvidenceError(reason)


def _verify_snapshot_hashes(root: Path, baseline: str, candidate: str) -> dict[str, str]:
    """Independently hash the three retained trees, without exporting content."""
    snapshots = _PREFIX + "/private-candidate-snapshots/position-1/"
    expected = {"task-entry": baseline, "attempt-1": candidate, "capture-after": candidate}
    observed = {}
    for name, digest in expected.items():
        tree = safe._path(root, snapshots + name, directory=True)
        observed[name] = safe._tree_hash(tree)
        _require(observed[name] == digest, "legacy source snapshot hash differs")
    return observed


def admit_legacy_pilot_memory(
    project_root: Path, provenance: dict, *, target_scenario_id: str,
    target_task_id: str, arm: str,
):
    """Verify the exact pilot source and return its unchanged v1 card/audit.

    Only the pilot's declared matched development edge is permitted. No
    held-out material, target candidate, hidden test or reference is opened.
    """
    try:
        _require(type(provenance) is dict and provenance == {
            "root": PILOT_ROOT, "relative_path": PILOT_MEMORY,
            "sha256": PILOT_MEMORY_SHA256, "legacy_pilot": True,
        } and type(provenance.get("legacy_pilot")) is bool,
            "unsupported historical pilot provenance")
        _require((target_scenario_id, target_task_id, arm)
                 == ("swe-context-sympy-10", "rel-19484", "matched"),
                 "legacy pilot is restricted to its declared development edge")
        project = Path(project_root).absolute()
        root = safe._path(project, PILOT_ROOT, directory=True)
        raw = {}
        for relative, expected in _PINNED_METADATA.items():
            raw[relative] = safe._read(root, relative, safe.MAX_JSON_BYTES)
            _require(safe._sha(raw[relative]) == expected,
                     "historical pilot metadata differs from the original bytes")
        plan_wire = safe._json(root, "plan.json")
        plan = probe_plan_from_dict(plan_wire)
        _require(seal_probe_plan(plan) == PILOT_PLAN_SEAL == plan_wire["seal"],
                 "historical pilot plan seal differs")
        edges = [episode for episode in plan.episodes
                 if episode.source.scenario_id == "swe-context-sympy-10"
                 and episode.source.coding_task_id == "exp-19487"
                 and episode.target.scenario_id == target_scenario_id
                 and episode.target.coding_task_id == target_task_id]
        _require(len(edges) == 1 and "matched" in plan.arms,
                 "historical source-to-target edge is not declared")
        report = safe._json(root, "report.json")
        implementation = safe._json(root, "implementation.json")
        telemetry = safe._json(root, _PREFIX + "/telemetry.json")
        binding = safe._json(root, _PREFIX + "/probe-binding.json")
        _require(report["schema_version"] == "memory-probe-v1"
                 and report["plan_id"] == plan.plan_id
                 and report["plan_seal"] == PILOT_PLAN_SEAL
                 and report["protocol_stage"] == "diagnostic_only"
                 and report["stop_reason"] is None
                 and report["implementation_sha256"] == _PINNED_METADATA["implementation.json"]
                 and report["diagnostics"][PILOT_RUN] == telemetry,
                 "historical pilot report does not bind its source evidence")
        _require(implementation["source_archive"] == "implementation-source"
                 and type(implementation["files"]) is dict
                 and 1 <= len(implementation["files"]) <= 128,
                 "historical implementation archive is unproven")
        for relative, digest in implementation["files"].items():
            _require(type(digest) is str and safe._HASH.fullmatch(digest),
                     "invalid archived implementation commitment")
            archived = safe._read(root, "implementation-source/" + relative, safe.MAX_FILE_BYTES)
            _require(safe._sha(archived) == digest, "historical implementation archive differs")
        _require(all(telemetry.get(key) is True for key in (
            "source", "cleanup_proven", "capture_candidate_unchanged"))
            and telemetry["events"] == [] and telemetry["exposure_status"] == "not_assigned",
            "historical source lifecycle is unproven")
        provenance_wire, run = telemetry["provenance"], binding["run"]
        _require(run["run_id"] == PILOT_RUN and run["coding_agent_id"] == "codex"
                 and run["variant_id"] == "memory-probe-v1"
                 and run["mechanism_id"] == "memory-probe-capture-v1"
                 and run["scenario_id"] == provenance_wire["scenario_id"]
                 == "memory-probe-v1-swe-context-sympy-10-exp-19487"
                 and provenance_wire["coding_task_id"] == "exp-19487"
                 and run["scenario_content_sha256"] == provenance_wire["scenario_content_sha256"]
                 and binding["agent_image"] == provenance_wire["agent_image"]
                 and binding["catalog_sha256"] == provenance_wire["catalog_sha256"],
                 "historical source runtime identity differs")
        _require(binding["requested_effort"] == provenance_wire["source_or_reader_effort"]
                 == plan.source_effort == "medium"
                 and binding["writer_effort"] == provenance_wire["writer_effort"]
                 == plan.writer_effort == "low"
                 and provenance_wire["requested_model_id"]
                 == provenance_wire["resolved_model_id"] == "gpt-5.6-sol",
                 "historical source model or effort differs")
        positions = run["positions"]
        _require(type(positions) is list and len(positions) == 1
                 and positions[0]["coding_task_id"] == "exp-19487"
                 and positions[0]["task_position"] == 1
                 and positions[0]["evaluation_semantic_commitment"]
                 == provenance_wire["evaluation_semantic_commitment"],
                 "historical source position or evaluator identity differs")
        card = read_memory_card(root, PILOT_MEMORY)
        _require(card.content_sha256 == PILOT_MEMORY_SHA256
                 and card.memory_id == PILOT_RUN + "-memory"
                 and card.source_task_id == "exp-19487"
                 and card.source_revision == provenance_wire["source_revision"]
                 and card.source_outcome == "first_try_success",
                 "historical card identity differs")
        source_rows = [row for row in report["sources"] if row["task"] == {
            "scenario_id": "swe-context-sympy-10", "coding_task_id": "exp-19487"}]
        _require(len(source_rows) == 1, "historical source report is ambiguous")
        source_row = source_rows[0]
        _require(source_row["status"] == "completed" and source_row["failure_reason"] is None
                 and source_row["target_pass"] is True and source_row["regression_pass"] is True
                 and source_row["memory_id"] == card.memory_id
                 and source_row["memory_content_sha256"] == card.content_sha256,
                 "historical source did not safely produce this card")
        attempts = telemetry["attempts"]
        _require(type(attempts) is list and len(attempts) == 1,
                 "historical source submission count differs")
        attempt = attempts[0]
        _require(attempt["attempt_id"] == PILOT_RUN + "-attempt-1"
                 and attempt["agent_session_id"] == telemetry["session_id"]
                 and attempt["evaluation_id"] == f"candidate:{PILOT_RUN}:task-1:attempt-1:evaluation:evidence"
                 and attempt["candidate_snapshot_sha256"] == attempt["evaluated_snapshot_sha256"]
                 and attempt["evaluation_semantic_commitment"]
                 == provenance_wire["evaluation_semantic_commitment"]
                 and attempt["requested_effort"] == "medium"
                 and attempt["infrastructure_failure"] is False
                 and attempt["target_passed"] is True and attempt["regression_passed"] is True
                 and all(type(attempt[key]) is str and safe._HASH.fullmatch(attempt[key])
                         for key in ("delta_base_tree_sha256", "candidate_snapshot_sha256")),
                 "historical evaluated candidate or verdict differs")
        phases = telemetry["phases"]
        _require([phase["stage"] for phase in phases] == ["diagnostic", "evaluation", "capture", "close"]
                 and phases[0]["result"] == "CandidateCompleted"
                 and all(phase["result"] == "LearningOperationCompleted" for phase in phases[1:]),
                 "historical capture lifecycle did not complete")
        for phase, effort in ((phases[0], "medium"), (phases[2], "low")):
            wire = phase["gateway_runtime"]
            _require(wire["status"] == "observed"
                     and wire["inference_parameter_capture_complete"] is True
                     and type(wire["inference_request_count"]) is int
                     and wire["inference_request_count"] > 0
                     and wire["requested_model_id"] == wire["resolved_model_id"] == "gpt-5.6-sol"
                     and wire["parameters"] == {
                         "parallel_tool_calls": False, "reasoning_effort": effort, "verbosity": "low"},
                     "historical source phase wire identity differs")
        captured = read_success_capture(root, _CAPTURE, memory_id=card.memory_id,
            source_task_id=card.source_task_id, source_revision=card.source_revision,
            source_target_passed=True, source_regression_passed=True,
            source_outcome=card.source_outcome)
        _require(captured == card, "historical card differs from the admitted source capture")
        issue = safe._read(root, _ISSUE, safe.MAX_ISSUE_BYTES)
        _require(issue == safe._read(project, _PUBLIC_ISSUE, safe.MAX_ISSUE_BYTES),
                 "historical source public specification differs")
        trees = _verify_snapshot_hashes(root, attempt["delta_base_tree_sha256"],
                                        attempt["candidate_snapshot_sha256"])
        _require(all(safe._sha(safe._read(root, rel, safe.MAX_JSON_BYTES)) == expected
                     for rel, expected in _PINNED_METADATA.items()),
                 "historical pilot metadata changed during verification")
        audit = {
            "schema_version": "rsi-memory-v1.legacy-pilot-source-admission/v1",
            "audience": "harness_only_never_writer", "arm": arm,
            "source_origin_kind": "legacy_pilot_capture_development_only",
            "development_only": True, "legacy_pilot": True,
            "source_root": PILOT_ROOT, "source_memory_file": PILOT_MEMORY,
            "source_memory_sha256": card.content_sha256, "source_memory_id": card.memory_id,
            "source_run_id": PILOT_RUN, "source_scenario_id": "swe-context-sympy-10",
            "source_task_id": "exp-19487", "source_revision": card.source_revision,
            "target_scenario_id": target_scenario_id, "target_task_id": target_task_id,
            "source_plan_seal": PILOT_PLAN_SEAL,
            "source_plan_file_sha256": _PINNED_METADATA["plan.json"],
            "source_report_sha256": _PINNED_METADATA["report.json"],
            "source_implementation_sha256": _PINNED_METADATA["implementation.json"],
            "source_telemetry_sha256": _PINNED_METADATA[_PREFIX + "/telemetry.json"],
            "source_binding_sha256": _PINNED_METADATA[_PREFIX + "/probe-binding.json"],
            "source_capture_sha256": _PINNED_METADATA[_CAPTURE],
            "source_public_spec_sha256": safe._sha(issue),
            "source_task_entry_snapshot_sha256": trees["task-entry"],
            "source_evaluated_snapshot_sha256": trees["attempt-1"],
            "source_capture_after_snapshot_sha256": trees["capture-after"],
            "source_target_passed": True, "source_regression_passed": True,
            "source_cleanup_proven": True, "source_capture_candidate_unchanged": True,
            "source_budget": {"model": "gpt-5.6-sol", "diagnostic_effort": "medium",
                "writer_effort": "low", "diagnostic_seconds": plan.source_timeout_seconds,
                "capture_seconds": plan.capture_timeout_seconds},
            "qualification_not_claimed": True,
            "confounds": ["Historical source model, image and solve budget differ from the new v2 source.",
                "This pilot is a historical v1 development control, not a newly run same-source ablation.",
                "The legacy artifact format has no RSI Study request, source-cell or stage seal; none is manufactured."],
        }
        return card, audit
    except SourceEvidenceError:
        raise
    except (safe.WriterSourceEvidenceError, OSError, ValueError, KeyError, TypeError, AttributeError):
        raise SourceEvidenceError("historical pilot source evidence unavailable or invalid") from None
