"""Read-only metadata checks for the finite, online SymPy sequence.

Coding quality, native input delivery and capture admission are separate facts.
Capture failure never erases a completed authoritative coding evaluation.
"""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[2]
SCHEMA = "rsi-memory-v1.sequence-cell-proof/v1"
PARAMETERS = {"effort": "low", "max_tokens": 32000, "thinking_type": "adaptive"}
SEMANTIC = {"evaluator_id", "evaluator_runtime_sha256", "evaluator_configuration_sha256",
            "invocation_plan_sha256", "authoritative_guard_assets_sha256", "evaluation_request_context_sha256"}


def _sha(value):
    return hashlib.sha256(value if isinstance(value, bytes) else value.encode()).hexdigest()


def _canonical(value):
    return _sha(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False))


def _hash(value):
    return type(value) is str and re.fullmatch("[0-9a-f]{64}", value) is not None


def _int(value, low=0, high=None):
    return type(value) is int and value >= low and (high is None or value <= high)


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def _uuid(value):
    return type(value) is str and re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}", value) is not None


def _read(path, root, *, text=False, limit=16777216):
    path, root = Path(path), Path(root).resolve()
    if not path.is_absolute():
        path = root / path
    if (not path.resolve().is_relative_to(root) or any(p.is_symlink() for p in (path, *path.parents))
            or not path.is_file() or path.stat().st_size > limit):
        raise ValueError("bounded ordinary file inside its owned root required")
    raw = path.read_bytes()
    if text:
        return raw.decode("utf-8"), raw
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError("duplicate metadata key")
            result[key] = value
        return result
    return json.loads(raw, object_pairs_hook=pairs,
                      parse_constant=lambda _: (_ for _ in ()).throw(ValueError("nonfinite metadata"))), raw


def _wire(value, minimum=1):
    return (type(value) is dict and value.get("status") == "observed"
            and value.get("requested_model_id") == value.get("resolved_model_id") == "claude-sonnet-5"
            and _canonical(value.get("parameters")) == _canonical(PARAMETERS)
            and value.get("inference_parameter_capture_complete") is True
            and _int(value.get("inference_request_count"), minimum, 100)
            and value.get("model_request_count") == value.get("inference_request_count")
            and _hash(value.get("content_sha256")))


def _native(value, *, capture=False):
    if type(value) is not dict:
        return False
    schema = "rsi-memory-v1.claude-sequence-capture-native/v1" if capture else "rsi-memory-v1.claude-review-native/v1"
    fields = {"schema", "status", "scope", "requested_session_sha256", "completed_session_sha256",
              "first_session_id_flag", "resume", "input_sha256", "input_bytes", "stream_sha256", "stream_bytes",
              "init_count", "result_count", "raw_result_count", "exact_result_replay_count", "root_error_count",
              "assistant_message_count", "result_success", "result_num_turns", "result_input_tokens", "result_output_tokens",
              "result_cache_creation_input_tokens", "result_cache_read_input_tokens", "tool_action_count"}
    scope = "continued_review_CLI_session_and_usage; success_readonly_LOW90_proven_externally" if capture else "native_cli_session_and_usage_not_provider_prompt_or_semantic_checks"
    return (set(value) == fields and value.get("schema") == schema and value.get("status") == "observed" and value.get("scope") == scope
            and value.get("first_session_id_flag") is (not capture) and value.get("resume") is capture
            and _hash(value.get("requested_session_sha256"))
            and value.get("requested_session_sha256") == value.get("completed_session_sha256")
            and all(_hash(value.get(k)) for k in ("input_sha256", "stream_sha256"))
            and _int(value.get("input_bytes"), 1, 120000) and _int(value.get("stream_bytes"), 1, 16777216)
            and _int(value.get("init_count"), 1, 1) and _int(value.get("result_count"), 1, 1)
            and _int(value.get("exact_result_replay_count"), 0, 20000)
            and value.get("raw_result_count") == 1 + value.get("exact_result_replay_count", -1)
            and _int(value.get("root_error_count"), 0, 0) and value.get("result_success") is True
            and _int(value.get("assistant_message_count"), 1, 20000)
            and _int(value.get("result_num_turns"), 1, 1000000)
            and _int(value.get("result_output_tokens"), 1, 10**12)
            and all(_int(value.get(k), 0, 10**12) for k in ("result_input_tokens",
                "result_cache_creation_input_tokens", "result_cache_read_input_tokens", "tool_action_count")))


def _budget_stop(cell, telemetry):
    """Replay typed timeout/close data, without inventing a coding verdict."""
    if cell.get("status") not in ("timeout", "budget_exhausted"):
        return None
    from agent_memory_lab.execution.learning_liveness import AgentPhaseStopEvidence, AgentPhaseStopReason, TrustedProgressKind
    from agent_memory_lab.execution.learning_diagnostic_supervisor import (
        DiagnosticControlStep, DiagnosticControlStepStatus, DiagnosticControlStepEvidence, DiagnosticStopLifecycleEvidence,
    )
    phases = telemetry.get("phases", [])
    if ([p.get("stage") for p in phases] != ["diagnostic", "close"]
            or phases[0].get("result") != "DiagnosticStopped" or phases[1].get("result") != "LearningOperationCompleted"
            or cell.get("cleanup_proven") is not True or telemetry.get("cleanup_proven") is not True
            or any(a.get("evaluation_id") is not None for a in telemetry.get("attempts", []))):
        return False
    raw = phases[0]["stop_evidence"]
    stop = AgentPhaseStopEvidence(**{**raw, "reason": AgentPhaseStopReason(raw["reason"]),
        "last_trusted_progress_kind": TrustedProgressKind(raw["last_trusted_progress_kind"]) if raw["last_trusted_progress_kind"] is not None else None})
    raw_life = phases[0]["stop_lifecycle"]
    life = DiagnosticStopLifecycleEvidence(**{**raw_life, "steps": tuple(DiagnosticControlStepEvidence(**{
        **s, "step": DiagnosticControlStep(s["step"]), "status": DiagnosticControlStepStatus(s["status"])
    }) for s in raw_life["steps"])})
    wire = phases[0].get("gateway_runtime", {})
    return (stop.absolute_timeout_seconds == 900 and stop.no_progress_timeout_seconds == 800
            and life.completed and _wire(wire)
            and wire.get("evidence_source") == "stopped_active_diagnostic_phase"
            and cell.get("target_pass") is cell.get("regression_pass") is None
            and not cell.get("memory_written") and cell.get("memory_file") is None)


def audit_cell(output, row, cell, telemetry, selection):
    """Check one owned cell without invoking a provider, evaluator or CLI.

    ``proof_valid`` covers coding execution/evaluation/cleanup. A successful
    capture additionally needs ``capture_admitted`` before any bank append.
    Persist this return value as the cell's ``sequence_audit`` for later sources.
    """
    output = Path(output).resolve()
    issues, capture_issues = [], []
    checks = {}
    result = {"schema": SCHEMA, "issues": issues, "capture_issues": capture_issues,
              "proof_valid": False, "formal_evidence_valid": False, "delivery_proven": False,
              "raw_quality_pass": False, "verified_quality_pass": False, "capture_admitted": False,
              "target_pass": None, "regression_pass": None, "checks": checks}
    def check(name, condition):
        checks[name] = bool(condition)
        if not condition:
            issues.append(name)
    try:
        stopped = _budget_stop(cell, telemetry)
        if stopped is not None:
            result.update(proof_valid=stopped, budget_stop_proven=stopped,
                          mechanism_complete=False, quality_status="unevaluated_budget_stop",
                          execution_completed=stopped)
            if not stopped:
                issues.append("budget_stop_unproven")
            return result
        from agent_memory_lab.experiment_orchestrator import memory_probe_claude_sequence_workflow as flow
        from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import (
            read_transferable_memory_card, render_lessons_prompt,
        )
        stage = output / cell["stage"]
        t = telemetry
        phases = t.get("phases", [])
        attempts = t.get("attempts", [])
        attempt = attempts[0] if len(attempts) == 1 else {}
        target, regression = attempt.get("target_passed"), attempt.get("regression_passed")
        result.update(target_pass=target, regression_pass=regression,
                      raw_quality_pass=target is regression is True)
        plan_envelope, _ = _read(stage / "plan.json", output)
        plan = plan_envelope["config"]
        expected, expected_raw = _read(output / "expected-task-semantics.json", output)
        expected = expected[row["scenario_id"] + "/" + row["task_id"]]
        binding, _ = _read(stage / "work" / row["cell_id"] / "probe-binding.json", output)
        positions = binding.get("run", {}).get("positions", [])
        semantic = attempt.get("evaluation_semantic_commitment", {})
        pv = t.get("provenance", {})
        commitment = plan.get("task_commitments", {}).get(row["scenario_id"] + "/" + row["task_id"])
        check("precommitted_task_semantics", plan.get("notes", {}).get("expected_task_semantics_sha256") == _sha(expected_raw)
              and set(semantic) == SEMANTIC and all(_hash(semantic[k]) for k in SEMANTIC - {"evaluator_id"})
              and all(semantic.get(k) == v for k, v in expected["fixed_evaluation"].items())
              and set(expected["fixed_evaluation"]) == SEMANTIC - {"evaluation_request_context_sha256"}
              and pv.get("source_revision") == expected["source_revision"])
        check("single_fresh_final_evaluation", len(attempts) == 1 and attempt.get("infrastructure_failure") is False
              and attempt.get("evaluation_reused") is False and bool(attempt.get("evaluation_id"))
              and type(target) is type(regression) is bool
              and _hash(attempt.get("candidate_snapshot_sha256"))
              and attempt.get("candidate_snapshot_sha256") == attempt.get("evaluated_snapshot_sha256")
              and attempt.get("agent_session_id") == t.get("session_id")
              and semantic == pv.get("evaluation_semantic_commitment")
              and len(positions) == 1 and semantic == positions[0].get("evaluation_semantic_commitment")
              and commitment == {"projection_sha256": pv.get("scenario_content_sha256"), "catalog_sha256": pv.get("catalog_sha256")}
              and binding.get("run", {}).get("scenario_content_sha256") == pv.get("scenario_content_sha256"))
        for key, observed in (("target_pass", target), ("regression_pass", regression)):
            check("cell_" + key + "_not_conflicting", cell.get(key) is None or cell.get(key) is observed)
        check("final_cleanup", cell.get("cleanup_proven") is t.get("cleanup_proven") is True)
        check("correct_runtime_row_scope", type(t.get("source")) is type(t.get("success_capture")) is bool
              and t.get("source") is cell.get("source", False)
              and (row["arm"] != "none" or t.get("source") is t.get("success_capture") is False)
              and pv.get("agent_image") == flow.IMAGE_ID)
        stage_names = [p.get("stage") for p in phases]
        check("typed_ordered_lifecycle", stage_names in (["diagnostic", "evaluation", "close"], ["diagnostic", "evaluation", "capture", "close"])
              and phases[0].get("result") == "CandidateCompleted" and phases[1].get("result") == phases[-1].get("result") == "LearningOperationCompleted"
              and all(_number(p.get("elapsed_seconds")) and 0 <= p["elapsed_seconds"]
                      and (p["stage"] == "capture" or p["elapsed_seconds"] <= (900 if p["stage"] == "diagnostic" else 120)) for p in phases))
        meta = t.get("agent_workflow", {})
        r, receipt_raw = _read(stage / "workflow-receipts" / (row["cell_id"] + ".json"), output, limit=65536)
        check("actual_receipt", r.get("schema") == flow.RECEIPT_SCHEMA
              and r.get("workflow") == meta.get("configured") == flow.workflow_descriptor(flow.workflow_selection())
              and meta.get("observed_receipt") == r and meta.get("receipt_sha256") == _sha(receipt_raw)
              and meta.get("application_status") == "completed" and r.get("run_id") == cell.get("run_id")
              and r.get("coding_task_id") == row["task_id"] and r.get("outer_session_id") == t.get("session_id")
              and r.get("attempt_id") == attempt.get("attempt_id") and _uuid(r.get("outer_session_id")))
        bank = selection.get("bank_before", [])
        selected = selection.get("selected", [])
        check("NONE_has_no_bank_or_body", row["arm"] != "none" or not bank and not selected
              and selection.get("body_sha256") is None and selection.get("body_bytes") == 0)
        check("causal_bank_positions", type(bank) is list and all(_int(x.get("source_position"), 1, row["position"] - 1)
              and x.get("source_task_id") != row["task_id"] for x in bank))
        all_cells, _ = _read(output / "cells.json", output)
        sources = {c["cell_id"]: c for c in all_cells}
        admitted = {}
        for item in bank:
            source = sources[item["source_cell_id"]]
            card = read_transferable_memory_card(output, item["memory_file"])
            if not (source.get("arm") == "memory" and source.get("position") == item["source_position"]
                    and source.get("run_id") == item["source_run_id"] and source.get("memory_file") == item["memory_file"]
                    and source.get("sequence_audit", {}).get("capture_admitted") is True
                    and card.memory_id == item["memory_id"] and card.content_sha256 == item["sha256"]
                    and card.source_task_id == item["source_task_id"]):
                raise ValueError("unadmitted or foreign prior source")
            admitted[card.memory_id] = card
        cards = tuple(admitted[x["memory_id"]] for x in selected)
        check("selection_bounded_unique", len(cards) <= 2 and len({c.memory_id for c in cards}) == len(cards)
              and selection.get("bank_size_before") == len(bank)
              and all(c.content_sha256 == x.get("sha256") for c, x in zip(cards, selected)))
        public_path = ROOT / "benchmarks/coding_agent_memory_continuity/repository_scenarios" / row["scenario_id"] / "public/coding_tasks" / (row["task_id"] + ".md")
        public, _ = _read(public_path, ROOT, text=True, limit=120000)
        from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import select_cards
        expected_cards = select_cards(tuple(admitted.values()), public, limit=2)
        check("public_concept_selection", cards == expected_cards[:len(cards)] and bool(cards) == bool(expected_cards)
              or not cards and bool(expected_cards) and bool(selection.get("dropped_for_budget")))
        body = render_lessons_prompt(cards, public) if cards else ""
        if body:
            exposed, _ = _read(stage / "exposures" / (row["cell_id"] + ".txt"), output, text=True, limit=6000)
            check("exact_whole_card_render", exposed == body and selection.get("body_sha256") == _sha(body)
                  and selection.get("body_bytes") == len(body.encode()) and _int(selection.get("proxy_tokens"), 1, 2048))
        else:
            check("empty_selection_abstains", not selected and selection.get("body_sha256") is None
                  and selection.get("body_bytes") == selection.get("proxy_tokens") == 0)
        incoming = public + (flow.MEMORY_PREFIX + body if body else "")
        baseline = incoming + flow.BASE_SUFFIX
        check("memory_body_and_public_input", r.get("public_input_sha256") == _sha(public)
              and r.get("public_input_bytes") == len(public.encode())
              and r.get("original_input_sha256") == _sha(incoming) and r.get("original_input_bytes") == len(incoming.encode())
              and r.get("baseline_input_sha256") == _sha(baseline) and r.get("baseline_input_bytes") == len(baseline.encode())
              and r.get("memory", {}).get("body_sha256") == (_sha(body) if body else None)
              and r.get("memory", {}).get("selected_memory_ids") == [c.memory_id for c in cards]
              and r.get("memory", {}).get("manifest_sha256") == _canonical(selection)
              and r.get("memory", {}).get("native_argument_inclusion") is bool(body))
        diag = phases[0] if phases else {}
        shared = diag.get("workflow_shared_phase", {})
        wire = diag.get("gateway_runtime", {})
        check("actual_diagnostic_LOW3", _wire(wire, 2))
        start, end, deadline = (shared.get(k) for k in ("agent_started_monotonic", "agent_ended_monotonic", "agent_deadline_monotonic"))
        check("shared_parent900_100_4", shared.get("status") == "observed" and shared.get("workflow_id") == flow.WORKFLOW_ID
              and shared.get("provider") == "claude_code" and shared.get("attempt_id") == attempt.get("attempt_id")
              and shared.get("outer_session_id") == t.get("session_id") and shared.get("coding_task_id") == row["task_id"]
              and all(_number(v) for v in (start, end, deadline)) and start <= end <= deadline
              and abs(deadline - start - 900) < 1e-6 and _int(shared.get("resolved_agent_phase_timeout_seconds"), 900, 900)
              and _int(shared.get("max_provider_requests_per_attempt"), 100, 100)
              and _int(shared.get("max_concurrent_provider_requests"), 4, 4)
              and shared.get("model_request_count") == wire.get("model_request_count")
              and shared.get("model_runtime_observation_content_sha256") == wire.get("content_sha256"))
        flags = ("grant_revoked", "streams_drained", "environment_quiescent", "usage_observed", "transcript_segment_sealed",
                 "usage_segment_sealed", "gateway_policy_compliant", "model_usage_segment_sealed", "oauth_usage_segment_sealed",
                 "agent_process_streams_drained", "model_gateway_streams_drained", "oauth_gateway_streams_drained")
        check("typed_parent_close", all(shared.get(k) is True for k in flags)
              and shared.get("grant_state_transitions") == ["active", "revoking", "revoked"]
              and all(_int(shared.get(k), 0, 0) for k in ("active_request_count_at_seal", "gateway_active_request_count_at_seal",
                  "process_active_count_at_seal", "model_active_request_count_at_seal", "oauth_active_request_count_at_seal")))
        diagnostics, _ = _read(stage / "diagnostics" / (row["cell_id"] + ".json"), output)
        stages, transcripts, processes = r.get("stages", []), shared.get("transcripts", []), diagnostics.get("processes", [])
        check("two_complete_native_roles", len(stages) == len(transcripts) == 2 and len(processes) in (2, 3)
              and r.get("completed") is r.get("local_finalization_returned") is r.get("review_input_precommitted") is True
              and r.get("failed") is r.get("formal_feedback_forwarded") is r.get("proposer_output_forwarded") is False
              and _int(r.get("formal_phase_call_count"), 1, 1) and diagnostics.get("recording_failed") is False)
        children, native_sessions = [], []
        for i, (role, suffix) in enumerate((("implementation", flow.IMPLEMENTATION_SUFFIX), ("review", flow.REVIEW_SUFFIX))):
            st, tr, process = stages[i], transcripts[i], processes[i]
            pair, native = st.get("input_pairing", {}), st.get("native_process", {})
            obs = native.get("claude_review_native", {})
            full = baseline + suffix
            children.append(pair.get("child_session_id")); native_sessions.append(obs.get("completed_session_sha256"))
            check(role + "_actual_input_and_inference", st.get("role") == pair.get("role") == role and st.get("typed_completed") is True
                  and _uuid(children[-1]) and pair.get("attempt_id") == attempt.get("attempt_id")
                  and pair.get("baseline_input_sha256") == _sha(baseline) and pair.get("baseline_input_bytes") == len(baseline.encode())
                  and pair.get("suffix_sha256") == _sha(suffix) and pair.get("suffix_bytes") == len(suffix.encode())
                  and pair.get("session_start_input_sha256") == pair.get("initial_phase_input_sha256") == native.get("input_sha256") == tr.get("input_sha256") == _sha(full)
                  and pair.get("session_start_input_bytes") == pair.get("initial_phase_input_bytes") == native.get("input_bytes") == tr.get("input_bytes") == len(full.encode())
                  and all(pair.get(k) is True for k in ("prefix_preserved", "initial_phase_request_observed", "paired_input_hashes_match", "delegate_result_returned", "local_finalization_returned"))
                  and _int(pair.get("append_count"), 1, 1) and _int(pair.get("phase_call_count"), 1, 1)
                  and _native(obs) and obs == tr.get("claude_review_native") == process.get("claude_review_native")
                  and obs.get("input_sha256") == _sha(full) and obs.get("input_bytes") == len(full.encode())
                  and obs.get("stream_sha256") == tr.get("stdout_sha256") and obs.get("stream_bytes") == tr.get("stdout_bytes") == process.get("stdout_bytes")
                  and process.get("status") == "returned" and _int(process.get("exit_code"), 0, 0)
                  and native.get("transport_returned") is True and _int(native.get("exit_code"), 0, 0)
                  and _int(native.get("process_ordinal"), i + 1, i + 1))
            check(role + "_remaining_parent", _int(tr.get("sequence_number"), i + 1, i + 1)
                  and tr.get("lifecycle_proven") is True and all(_number(tr.get(k)) for k in ("started_monotonic", "ended_monotonic", "remaining_parent_seconds_at_start"))
                  and start <= tr["started_monotonic"] <= tr["ended_monotonic"] <= end
                  and abs(tr["remaining_parent_seconds_at_start"] - (deadline - tr["started_monotonic"])) < 1e-6
                  and tr["remaining_parent_seconds_at_start"] > 0 and (i == 0 or transcripts[i - 1]["ended_monotonic"] <= tr["started_monotonic"]))
        check("fresh_logical_and_native_sessions", len(set(children + [t.get("session_id")])) == 3
              and all(_hash(x) for x in native_sessions) and len(set(native_sessions)) == 2)
        result["formal_evidence_valid"] = checks["precommitted_task_semantics"] and checks["single_fresh_final_evaluation"]
        result["delivery_proven"] = all(checks.get(k) for k in ("memory_body_and_public_input", "implementation_actual_input_and_inference", "review_actual_input_and_inference"))
        result["proof_valid"] = all(checks.values())
        result["verified_quality_pass"] = result["proof_valid"] and result["raw_quality_pass"]
        result.update(execution_completed=result["proof_valid"], mechanism_complete=result["proof_valid"],
                      quality_status="evaluated" if result["formal_evidence_valid"] else "unproven")
        capture_enabled = row["arm"] == "memory" and cell.get("source", True)
        cap = r.get("capture", {})
        check("configured_capture_matches_row", cap.get("enabled") is capture_enabled)
        cap_phases = [p for p in phases if p.get("stage") == "capture"]
        if not capture_enabled or not result["raw_quality_pass"]:
            check("no_unearned_capture", not cap_phases and len(processes) == 2 and _int(cap.get("phase_call_count"), 0, 0) and cap.get("completed") is False)
        else:
            try:
                from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import build_transferable_capture_prompt
                from agent_memory_lab.experiment_orchestrator.memory_probe_mechanism import CAPTURE_WORKSPACE_PATH
                expected_prompt = build_transferable_capture_prompt(output_path=str(CAPTURE_WORKSPACE_PATH), source_outcome="first_try_success")
                phase = cap_phases[0] if len(cap_phases) == 1 else {}
                ev = phase.get("capture_evidence", {})
                evidence_fields = {"capture_id", "task_position", "source_attempt_id", "source_feedback_id", "agent_session_id",
                    "read_only_workspace_lease_id", "read_only_workspace_enforcement_evidence_id", "read_only_workspace_lease_activated_before_agent",
                    "candidate_write_capability_absent_throughout", "candidate_write_attempt_count", "read_only_workspace_lease_closed",
                    "candidate_tree_before_sha256", "candidate_tree_after_sha256", "absolute_timeout_seconds", "grant_revoked", "process_reaped", "streams_drained", "reasoning_effort"}
                obs = cap.get("native_process", {}).get("claude_sequence_capture_native", {})
                snapshot = attempt.get("candidate_snapshot_sha256")
                if not (result["verified_quality_pass"] and cap.get("completed") is True and cap.get("failed") is False
                        and _int(cap.get("phase_call_count"), 1, 1) and cap.get("review_child_session_id") == children[1]
                        and _native(obs, capture=True) and obs.get("completed_session_sha256") == native_sessions[1]
                        and set(ev) == evidence_fields and _int(ev.get("task_position"), 1, 1)
                        and all(type(ev.get(k)) is str and ev[k] for k in ("read_only_workspace_lease_id", "read_only_workspace_enforcement_evidence_id"))
                        and cap.get("input_sha256") == phase.get("capture_prompt_sha256") == obs.get("input_sha256") == _sha(expected_prompt)
                        and cap.get("input_bytes") == obs.get("input_bytes") == len(expected_prompt.encode())
                        and phase.get("result") == "LearningOperationCompleted" and _wire(phase.get("gateway_runtime", {}))
                        and len(processes) == 3 and processes[2].get("status") == "returned" and _int(processes[2].get("exit_code"), 0, 0)
                        and processes[2].get("stdout_bytes") == obs.get("stream_bytes")
                        and cap.get("native_process", {}).get("transport_returned") is True
                        and _int(cap.get("native_process", {}).get("exit_code"), 0, 0)
                        and _number(phase.get("elapsed_seconds")) and phase["elapsed_seconds"] >= 0
                        and _int(ev.get("absolute_timeout_seconds"), 90, 90) and ev.get("reasoning_effort") == "low"
                        and ev.get("source_attempt_id") == attempt.get("attempt_id")
                        and ev.get("source_feedback_id") == "validated-success:" + attempt["evaluation_id"]
                        and ev.get("capture_id") == cap.get("capture_id") and ev.get("agent_session_id") == t.get("session_id")
                        and all(ev.get(k) is True for k in ("read_only_workspace_lease_activated_before_agent", "candidate_write_capability_absent_throughout", "read_only_workspace_lease_closed", "grant_revoked", "process_reaped", "streams_drained"))
                        and _int(ev.get("candidate_write_attempt_count"), 0, 0)
                        and ev.get("candidate_tree_before_sha256") == ev.get("candidate_tree_after_sha256") == snapshot
                        and t.get("capture_candidate_unchanged") is True):
                    raise ValueError("read-only capture execution not proved")
                card = read_transferable_memory_card(output, cell["memory_file"])
                if not (card.source_task_id == row["task_id"] and card.source_revision == pv.get("source_revision")
                        and t.get("capture_card", {}).get("content_sha256") == card.content_sha256
                        and card.source_target_passed is card.source_regression_passed is True):
                    raise ValueError("captured card lineage differs")
                result["capture_admitted"] = True
            except (OSError, ValueError, KeyError, TypeError, IndexError) as exc:
                capture_issues.append("capture_unproven:" + type(exc).__name__)
        result["proof_valid"] = all(checks.values())
        result["verified_quality_pass"] = result["proof_valid"] and result["raw_quality_pass"]
        if not result["verified_quality_pass"]:
            result["capture_admitted"] = False
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError, OverflowError) as exc:
        issues.append("metadata_unproven:" + type(exc).__name__)
        result["proof_valid"] = result["verified_quality_pass"] = False
    return result


def audit_sequence(output, rows, report_rows):
    """Validate a whole registered phase, including every retained failed cell."""
    output = Path(output).resolve()
    issues = []
    seal, _ = _read(output / "sequence-seal.json", output)
    closed, _ = _read(output / "sequence-closed.json", output)
    cells, cells_raw = _read(output / "cells.json", output)
    if not (rows == seal["config"]["assignments"] and len(cells) == len(report_rows) == len(rows)
            and len({c["cell_id"] for c in cells}) == len(rows)
            and {c["cell_id"] for c in cells} == {r["cell_id"] for r in rows}
            and closed.get("status") == "COMPLETED" and closed.get("completed_cells") == closed.get("expected_cells") == len(rows)
            and closed.get("cells_sha256") == _sha(cells_raw)):
        issues.append("closed_assignment_cover_unproven")
    for relative, digest in seal.get("source_pins", {}).items():
        try:
            _, raw = _read(ROOT / relative, ROOT, text=True, limit=67108864)
            _, archived = _read(output / "source-archive" / relative, output, text=True, limit=67108864)
            if _sha(raw) != digest or _sha(archived) != digest:
                issues.append("frozen_source_changed:" + relative)
        except (OSError, ValueError, UnicodeError):
            issues.append("frozen_source_unavailable:" + relative)
    if not seal.get("source_pins"):
        issues.append("source_inventory_missing")
    for row in report_rows:
        proof = row.get("sequence_audit", {})
        if proof.get("proof_valid") is not True:
            issues.append("cell_unproven:" + row["cell_id"])
    return {"schema": "rsi-memory-v1.sequence-close-proof/v1", "issues": issues,
            "proof_valid": not issues, "registered_cells": len(rows), "recorded_cells": len(cells)}
