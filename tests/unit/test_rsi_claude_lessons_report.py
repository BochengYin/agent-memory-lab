from __future__ import annotations

from copy import deepcopy
import hashlib
import json

import pytest

from agent_memory_lab.experiment_orchestrator import memory_probe_claude_lessons as reader
from tools.rsi_memory_study.claude_lessons_report import verify_claude_lesson_chain

_PUBLIC = "Public task. Unicode: 雪. Literal marker [Transferable lesson: v2] stays in P."


def _sha(value):
    return hashlib.sha256(value if type(value) is bytes else value.encode()).hexdigest()


def _canonical(value):
    return _sha(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False))


def _write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, sort_keys=True, ensure_ascii=False) + "\n")
    return _sha(path.read_bytes())


def _fixture(tmp_path, condition="positive"):
    """Stub only the caller's prior strict card-admission/render verification.

    Actual receipt files, source-archive files, hashes, input composition and
    all cross-layer joins are exercised by this helper's own verifier.
    """
    root, directory, stage = tmp_path, tmp_path / "stage", "stage2-test"
    row = {"cell_id": "cell", "scenario_id": "memory-probe-synthetic-v2",
           "task_id": "numeric-related-v1", "family": "numeric", "role": "calibration",
           "arm": "none" if condition == "none" else "matched", "repetition": 1}
    metadata, admission = None, None
    variant = {"status": "verified", "mechanism_id": "none", "body_sha256": None}
    body = "Preserve numeric values while normalizing their representation."
    if condition != "none":
        row["memory"] = {"variant_id": "transferable-lesson-v2",
            "cards": [{"root": "artifacts/rsi-memory-v1/public-source",
                       "relative_path": "stage1/memories/card.json", "sha256": "c" * 64}],
            "max_bytes": 6000, "max_tokens": 2048}
        raw_body = body.encode() if condition == "positive" else b""
        selected = ["public-card"] if raw_body else []
        admitted = [{"memory_id": "public-card", "source_task_id": "numeric-source-v1",
                     "source_revision": "fixed", "card_sha256": "c" * 64,
                     "matched_concepts": ["numeric"] if selected else [],
                     "selected": bool(selected),
                     "exclusion_reason": None if selected else "zero_concept_overlap"}]
        metadata = {"variant_id": "transferable-lesson-v2", "body_sha256": _sha(raw_body),
            "bank_sha256": "b" * 64, "selected_memory_ids": selected,
            "selected_card_sha256s": ["c" * 64] if selected else [],
            "byte_count": len(raw_body), "proxy_tokens": 12 if raw_body else 0,
            "exposed": bool(raw_body), "admitted_cards": admitted}
        admission = {"schema": "rsi-memory-v1.transferable-bank-admission/v2",
                     "cards": [{"fixture": "already strictly verified distinct source"}]}
        prefix = directory / "memory-renders" / row["cell_id"]
        admission_hash = _write(prefix / "source-admissions.json", admission)
        (prefix / "body.txt").write_bytes(raw_body)
        manifest = {"files": {"source-admissions.json": admission_hash, "body.txt": _sha(raw_body)},
                    "body_sha256": _sha(raw_body), "render_metadata": metadata, "exposed": bool(raw_body)}
        manifest_hash = _write(prefix / "manifest.json", manifest)
        variant = {"status": "verified", "mechanism_id": "transferable-lesson-v2" + ("" if raw_body else ".empty"),
            "body_sha256": _sha(raw_body) if raw_body else None, "rendered_body_sha256": _sha(raw_body),
            "manifest_sha256": manifest_hash, "bank_sha256": metadata["bank_sha256"],
            "selected_memory_ids": selected, "selected_card_sha256s": metadata["selected_card_sha256s"],
            "admitted_cards": admitted, "selection_nonempty": bool(raw_body)}
    if condition != "positive":
        body = None
    public = _PUBLIC
    base, composed, context = reader.base_input(public), reader.compose_input(public, body), reader.context_text(body)
    receipt = {"schema": reader.RECEIPT_SCHEMA, "client_id": reader.CLIENT_ID, "profile_id": reader.PROFILE_ID,
        "base_condition": reader.base_descriptor(), "run_id": "run", "scenario_id": "memory-probe-v1-" + row["scenario_id"] + "-" + row["task_id"],
        "coding_task_id": row["task_id"], "task_position": 1, "agent_session_id": "session", "attempt_id": "attempt",
        "original_input_sha256": _sha(public), "original_input_bytes": len(public.encode()),
        "base_input_sha256": _sha(base), "base_input_bytes": len(base.encode()),
        "variant_id": variant["mechanism_id"], "bank_sha256": (metadata or {}).get("bank_sha256"),
        "source_admission_sha256": _canonical(admission) if admission else None,
        "render_metadata_sha256": _canonical(metadata) if metadata else None,
        "selected_memory_ids": (metadata or {}).get("selected_memory_ids", []),
        "admitted_source_task_ids": ["numeric-source-v1"] if metadata else [],
        "body_sha256": _sha(body) if body else None, "body_bytes": len(body.encode()) if body else 0,
        "context_sha256": _sha(context) if context else None, "context_bytes": len(context.encode()) if context else 0,
        "session_start_input_sha256": _sha(composed), "session_start_input_bytes": len(composed.encode()),
        "initial_phase_input_sha256": _sha(composed), "initial_phase_input_bytes": len(composed.encode()),
        "lesson_append_count": int(body is not None), "phase_call_count": 1,
        "original_prefix_preserved": True, "base_prefix_preserved": True,
        "paired_input_hashes_match": True, "initial_phase_request_observed": True,
        "application_status": "paired_initial_request_observed", "delegate_result_returned": True,
        "local_finalization_returned": True, "delegate_failed": False, "receipt_recording_failed": False}
    request = {"stage": stage, "native_client": reader.CLIENT_ID, "profile_id": reader.PROFILE_ID,
        "native_client_solver_lock": {"path": reader.SOLVER_LOCK_PATH, "sha256": reader.SOLVER_LOCK_SHA256},
        "source_seconds": 900, "reader_seconds": 900, "idle_seconds": 800,
        "evaluation_seconds": 120, "source_attempts": 2, "cells": [row]}
    plan = {"image": reader.IMAGE_ID, "base_gateway_profile_sha256": "f" * 64,
        "success_capture": False, "notes": {"request_sha256": _canonical(request)},
        "task_commitments": {row["scenario_id"] + "/" + row["task_id"]: {
            "projection_sha256": "1" * 64, "catalog_sha256": "2" * 64}},
        "budget": {"agent_id": "claude-code", "reader_effort": "high", "reader_timeout_seconds": 900,
            "source_timeout_seconds": 900, "evaluation_timeout_seconds": 120, "source_max_attempts": 2}}
    budget = {"source_seconds": 900, "reader_seconds": 900, "diagnostic_no_progress_seconds": 800,
        "evaluation_seconds": 120, "source_max_attempts": 2, "target_max_attempts": 1,
        "attempt_policy": {"model": {"max_provider_requests_per_attempt": 100,
                                     "max_concurrent_provider_requests": 4}}}
    seal = {"request_sha256": _canonical(request), "execution_helpers": {}}
    for name in ("claude_lessons_stage.py", "claude_lessons_report.py", "profiles.py", "diagnostics.py"):
        raw = ("# frozen " + name).encode()
        path = directory / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
        seal["execution_helpers"][name] = _sha(raw)
    files = {}
    for name in ("memory_probe_claude_lessons.py", "memory_probe_claude_lesson_delivery.py"):
        relative = "experiment_orchestrator/" + name
        path = directory / stage / "implementation-source" / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(("# frozen " + name).encode())
        files[relative] = _sha(path.read_bytes())
    _write(directory / stage / "implementation.json", {"schema_version": "memory-probe-local-implementation-v1",
        "source_archive": "implementation-source", "files": files})
    binding = {"schema": "rsi-memory-v1.claude-lesson-client-binding/v1", "client_id": reader.CLIENT_ID,
        "profile_id": reader.PROFILE_ID, "agent_id": "claude-code", "image_content_id": reader.IMAGE_ID,
        "cli_version": reader.CLI_VERSION, "solver_lock_sha256": reader.SOLVER_LOCK_SHA256,
        "requested_model_id": "claude-sonnet-5", "resolved_model_id": "claude-sonnet-5",
        "expected_parameters": reader.PARAMETERS, "neutral_plan_effort": "high", "profile_content_sha256": "f" * 64,
        "hook_support": "unsupported_no_new_native_hook_evidence",
        "memory_support": "native_argument_messages_observation_requires_separate_qualification",
        "capture_support": "unsupported_reader_only", "held_out_admitted": False, "historical_qualification_inherited": False}
    plan["notes"]["native_client_sha256"] = _write(directory / "native-client.json", binding)
    semantic = {"evaluator_id": "public-evaluator", **{key: "e" * 64 for key in (
        "evaluator_runtime_sha256", "evaluator_configuration_sha256", "invocation_plan_sha256",
        "authoritative_guard_assets_sha256", "evaluation_request_context_sha256")}}
    wire = {"status": "observed", "requested_model_id": "claude-sonnet-5", "resolved_model_id": "claude-sonnet-5",
        "parameters": reader.PARAMETERS, "inference_parameter_capture_complete": True,
        "inference_request_count": 2, "model_request_count": 2}
    delivery = {"schema_version": "rsi-memory-v1.claude-lesson-messages-observation/v3",
        "client_id": reader.CLIENT_ID, "delivery_channel": "native_argument_messages_observed",
        "operation_id": "rsi-real-task", "assigned": bool(body), "body_sha256": receipt["body_sha256"],
        "body_bytes": receipt["body_bytes"], "context_sha256": receipt["context_sha256"], "context_bytes": receipt["context_bytes"],
        "base_suffix_sha256": _sha(reader.BASE_SUFFIX), "base_suffix_bytes": len(reader.BASE_SUFFIX.encode()),
        "status": "observed" if body else "not_assigned", "error": None,
        "observed_request_count": 2, "prepared_request_count": 2, "committed_request_count": 2,
        "response_started_count": 2, "response_completed_count": 2, "closed_request_count": 2,
        "pending_request_count": 0, "first_inference_sequence": 1, "first_committed_sequence": 1,
        "native_input_sha256": _sha(composed), "native_input_bytes": len(composed.encode()),
        "base_input_sha256": _sha(base), "base_input_bytes": len(base.encode()),
        "public_input_sha256": _sha(public), "public_input_bytes": len(public.encode()),
        "anchor_message_index": 0, "anchor_block_index": 0, "anchor_content_kind": "text_block",
        "anchor_text_sha256": _sha(composed), "anchor_block_sha256": _canonical({"type": "text", "text": composed}),
        "history_prefix_sha256": "a" * 64, "history_prefix_message_count": 1,
        "anchor_comparison_policy": "claude2185-user-text-ephemeral-ttl-cache-v1",
        "last_anchor_block_sha256": _canonical({"type": "text", "text": composed}),
        "last_history_prefix_sha256": "a" * 64,
        "stable_anchor_block_sha256": _canonical({"type": "text", "text": composed}),
        "stable_history_prefix_sha256": "a" * 64,
        "first_cache_metadata_sha256": "c" * 64, "last_cache_metadata_sha256": "c" * 64,
        "cache_metadata_change_count": 0, "raw_anchor_block_change_count": 0, "raw_history_prefix_change_count": 0,
        "first_recognized_cache_counts": {"ephemeral_default": 0, "ephemeral_5m": 0, "ephemeral_1h": 0},
        "last_recognized_cache_counts": {"ephemeral_default": 0, "ephemeral_5m": 0, "ephemeral_1h": 0},
        "recognized_cache_counts": {"ephemeral_default": 0, "ephemeral_5m": 0, "ephemeral_1h": 0},
        "unsupported_cache_shape": None,
        "history_anchor_checks": 1, "context_occurrences": int(bool(body)),
        "application_status": "unobserved", "gateway_injection_count": None, "exposed": bool(body)}
    actual = {**row, "run_id": "run", "status": "completed", "cleanup_proven": True,
              "memory_content_sha256": receipt["body_sha256"], "exposed": bool(body),
              "target_pass": True, "regression_pass": True}
    telemetry = {"session_id": "session", "native_client": binding, "cleanup_proven": True,
        "source": False, "success_capture": False, "delivery": delivery,
        "phases": [{"stage": "diagnostic", "result": "CandidateCompleted", "elapsed_seconds": 10, "gateway_runtime": wire},
            {"stage": "evaluation", "result": "LearningOperationCompleted", "elapsed_seconds": 3},
            {"stage": "close", "result": "LearningOperationCompleted", "elapsed_seconds": 1}],
        "attempts": [{"attempt_id": "attempt", "agent_session_id": "session", "requested_effort": "high",
            "evaluation_id": "evaluation", "evaluation_reused": False, "infrastructure_failure": False,
            "candidate_snapshot_sha256": "d" * 64, "evaluated_snapshot_sha256": "d" * 64,
            "evaluation_semantic_commitment": semantic, "target_passed": True, "regression_passed": True}],
        "provenance": {"coding_task_id": row["task_id"], "source_revision": "fixed", "agent_image": reader.IMAGE_ID,
            "scenario_content_sha256": "1" * 64, "catalog_sha256": "2" * 64, "evaluation_semantic_commitment": semantic}}
    receipt_path = directory / stage / "claude-lesson-input-receipts" / "cell.json"
    telemetry["claude_lesson_input"] = {"schema": reader.WRAPPER_SCHEMA, "client_id": reader.CLIENT_ID,
        "configured": reader.base_descriptor(), "receipt_path": str(receipt_path),
        "receipt_sha256": _write(receipt_path, receipt), "application_status": receipt["application_status"],
        "observed_receipt": receipt}
    diagnostics = {"recording_failed": False, "processes": [{"status": "returned", "exit_code": 0,
        "claude_public_native_argument": {"schema": "rsi-memory-v1.claude-public-native-argument/v1",
            "scope": "public_native_argument_not_provider_wire_prompt", "input_sha256": _sha(composed),
            "input_bytes": len(composed.encode())}}]}
    _write(directory / stage / "diagnostics" / "cell.json", diagnostics)
    return {"assignment": row, "actual": actual, "telemetry": telemetry, "directory": directory,
            "root": root, "seal": seal, "variant": variant, "request": request, "plan": plan,
            "verified_budget": budget}


@pytest.mark.parametrize("condition", ["none", "positive", "zero"])
def test_new_reader_chain_closes_exact_native_and_messages_joins(tmp_path, condition):
    facts = _fixture(tmp_path, condition)
    result = verify_claude_lesson_chain(**facts)
    assert result["evidence_issues"] == []
    assert result["status"] == "verified"
    assert result["exposed"] is (condition == "positive")
    assert result["assigned_bank"] is (condition != "none")
    assert result["gateway_forwarded_injection_request_count"] is None
    assert result["model_attention"] == result["model_application"] == "unknown"
    assert result["cache_1h_observed"] is False
    if condition == "zero":
        assert result["bank_sha256"] == "b" * 64
        assert result["rendered_body_sha256"] == _sha(b"")
        assert result["body_sha256"] is result["context_sha256"] is None
        assert result["base_input_sha256"] == result["native_argument_sha256"]


@pytest.mark.parametrize("tamper,issue", [
    ("body", "render_metadata_join_invalid"), ("argv", "actual_native_argument_unproven"),
    ("variant", "lesson_variant_invalid"), ("context", "messages_observer_identity_invalid"),
    ("first", "messages_first_request_or_commit_unproven"), ("anchor", "messages_native_argument_join_invalid"),
    ("fake_forward", "messages_first_request_or_commit_unproven"),
    ("missing_native", "actual_native_argument_unproven"),
    ("snapshot", "fresh_evaluation_or_snapshot_unproven"),
    ("semantic", "within_run_evaluation_context_unproven"),
    ("no_finalize", "paired_input_join_invalid"), ("legacy_counter", "gateway_injection_counter_conflated"),
    ("wrong_channel", "messages_observer_identity_invalid"),
    ("wrong_operation", "messages_observer_identity_invalid"),
    ("admission", "paired_memory_join_invalid"),
    ("unknown_receipt_field", "paired_receipt_identity_invalid"),
    ("missing_cache_policy", "messages_cache_comparison_policy_invalid"),
    ("old_observer_schema", "messages_cache_comparison_policy_invalid"),
    ("missing_raw_digest", "messages_cache_history_unproven"),
    ("missing_history_counter", "messages_cache_history_unproven"),
    ("bool_history_counter", "messages_cache_history_unproven"),
    ("raw_change_without_cache_counter", "messages_cache_history_unproven"),
    ("missing_recognized_counts", "messages_recognized_cache_values_unproven"),
    ("forged_extra_1h_observation", "messages_recognized_cache_values_unproven"),
    ("bool_recognized_counts", "messages_recognized_cache_values_unproven"),
])
def test_cross_layer_tampering_stays_unproven_without_erasing_quality(tmp_path, tamper, issue):
    facts = _fixture(tmp_path)
    directory, telemetry = facts["directory"], facts["telemetry"]
    diagnostics_path = directory / facts["request"]["stage"] / "diagnostics/cell.json"
    if tamper == "body":
        (directory / "memory-renders/cell/body.txt").write_text("edited after freeze")
    elif tamper in {"argv", "missing_native"}:
        diagnostics = json.loads(diagnostics_path.read_bytes())
        if tamper == "argv":
            diagnostics["processes"][0]["claude_public_native_argument"]["input_sha256"] = "0" * 64
        else:
            diagnostics["processes"] = []
        _write(diagnostics_path, diagnostics)
    elif tamper == "variant":
        facts["assignment"]["memory"]["variant_id"] = "transferable-lesson-paths-v1"
    elif tamper == "context":
        telemetry["delivery"]["context_sha256"] = "0" * 64
    elif tamper == "first":
        telemetry["delivery"]["first_inference_sequence"] = 2
    elif tamper == "anchor":
        telemetry["delivery"]["anchor_text_sha256"] = "0" * 64
    elif tamper == "fake_forward":
        telemetry["delivery"].update(committed_request_count=0, pending_request_count=2,
                                      first_committed_sequence=None)
    elif tamper == "snapshot":
        telemetry["attempts"][0]["evaluated_snapshot_sha256"] = "0" * 64
    elif tamper == "semantic":
        telemetry["attempts"][0]["evaluation_semantic_commitment"] = {
            **telemetry["attempts"][0]["evaluation_semantic_commitment"], "evaluation_request_context_sha256": "0" * 64}
    elif tamper == "no_finalize":
        metadata = telemetry["claude_lesson_input"]
        receipt = deepcopy(metadata["observed_receipt"])
        receipt["local_finalization_returned"] = False
        metadata.update(observed_receipt=receipt,
                        receipt_sha256=_write(directory / facts["request"]["stage"] / "claude-lesson-input-receipts/cell.json", receipt))
    elif tamper == "legacy_counter":
        telemetry["delivery"]["forwarded_injection_request_count"] = 1
    elif tamper == "wrong_channel":
        telemetry["delivery"]["delivery_channel"] = "gateway_forwarded"
    elif tamper == "wrong_operation":
        telemetry["delivery"]["operation_id"] = "different-operation"
    elif tamper in {"admission", "unknown_receipt_field"}:
        metadata = telemetry["claude_lesson_input"]
        receipt = deepcopy(metadata["observed_receipt"])
        if tamper == "admission":
            receipt["source_admission_sha256"] = "0" * 64
        else:
            receipt["claimed_provider_received"] = True
        metadata.update(observed_receipt=receipt,
                        receipt_sha256=_write(directory / facts["request"]["stage"] / "claude-lesson-input-receipts/cell.json", receipt))
    elif tamper == "missing_cache_policy":
        telemetry["delivery"].pop("anchor_comparison_policy")
    elif tamper == "old_observer_schema":
        telemetry["delivery"]["schema_version"] = "rsi-memory-v1.claude-lesson-messages-observation/v2"
    elif tamper == "missing_raw_digest":
        telemetry["delivery"].pop("last_anchor_block_sha256")
    elif tamper == "missing_history_counter":
        telemetry["delivery"].pop("raw_history_prefix_change_count")
    elif tamper == "bool_history_counter":
        telemetry["delivery"]["cache_metadata_change_count"] = False
    elif tamper == "raw_change_without_cache_counter":
        telemetry["delivery"].update(last_anchor_block_sha256="0" * 64,
                                     last_history_prefix_sha256="0" * 64,
                                     raw_anchor_block_change_count=1, raw_history_prefix_change_count=1)
    elif tamper == "missing_recognized_counts":
        telemetry["delivery"].pop("recognized_cache_counts")
    elif tamper == "forged_extra_1h_observation":
        telemetry["delivery"]["recognized_cache_counts"]["ephemeral_1h"] = 1
    elif tamper == "bool_recognized_counts":
        telemetry["delivery"]["recognized_cache_counts"]["ephemeral_1h"] = False
    result = verify_claude_lesson_chain(**facts)
    assert result["status"] == "unproven"
    assert issue in result["evidence_issues"]
    assert result["exposed"] is None
    assert facts["actual"]["target_pass"] is True


def test_failed_quality_partition_is_still_a_valid_observed_chain(tmp_path):
    facts = _fixture(tmp_path)
    facts["actual"]["target_pass"] = False
    facts["telemetry"]["attempts"][0]["target_passed"] = False
    assert verify_claude_lesson_chain(**facts)["status"] == "verified"


@pytest.mark.parametrize("bad", [None, {}, [], {"delivery": []}, {"claude_lesson_input": {"observed_receipt": []}}])
def test_missing_or_malformed_evidence_is_unknown_not_zero_or_success(tmp_path, bad):
    facts = _fixture(tmp_path, "zero")
    facts["telemetry"] = bad
    result = verify_claude_lesson_chain(**facts)
    assert result["status"] == "unproven"
    assert result["exposed"] is None
    assert result["evidence_issues"]
    assert result["cache_1h_observed"] is None


def test_missing_first_request_cannot_be_replaced_with_a_later_match(tmp_path):
    facts = _fixture(tmp_path)
    facts["telemetry"]["delivery"].update(first_inference_sequence=2, first_committed_sequence=2,
        observed_request_count=3, prepared_request_count=2, committed_request_count=2)
    result = verify_claude_lesson_chain(**facts)
    assert "messages_first_request_or_commit_unproven" in result["evidence_issues"]
    assert result["status"] == "unproven"


@pytest.mark.parametrize("started", [True, False])
def test_main_report_enforces_unproven_chain_even_when_completed_run_id_is_missing(tmp_path, monkeypatch, started):
    from tools.rsi_memory_study import claude_lessons_report, report

    facts = _fixture(tmp_path, "none")
    _write(facts["directory"] / facts["request"]["stage"] / "work/cell/telemetry.json", facts["telemetry"])
    actual = {key: value for key, value in facts["actual"].items() if key != "run_id"} if started else {}
    monkeypatch.setattr(claude_lessons_report, "verify_claude_lesson_chain", lambda **_: {
        "status": "unproven", "evidence_issues": ["paired_receipt_identity_invalid"], "exposed": None})
    issues = []
    evidence, record, _ = report._map_cell(
        facts["assignment"], actual, root=facts["root"], directory=facts["directory"],
        request=facts["request"], plan=facts["plan"], seal=facts["seal"], render_index=None,
        task_origin={"kind": "benchmark_task_development"}, seals_valid=True,
        assignment_valid=True, repo_names={}, verified_budget=None, issues=issues)
    assert evidence.validity == ("infra_invalid" if started else "unknown")
    assert record["safe_success"] != "pass"
    assert record["historical_memory_exposure"] is None
    if started:
        assert record["cell_recorded_target"] == "pass"
        assert "claude_lesson_chain_unproven" in record["exclusion_reasons"]
        assert {"code": "claude_lesson_paired_receipt_identity_invalid", "cell_id": "cell"} in issues
    else:
        assert "not_started" in record["exclusion_reasons"]
        assert "claude_lesson_chain_unproven" not in record["exclusion_reasons"]


def _controller_envelopes(facts, condition):
    body = ((facts["directory"] / "memory-renders/cell/body.txt").read_text()
            if condition == "positive" else None)
    first = {"messages": [{"role": "user", "content": [{"type": "text",
        "text": reader.compose_input(_PUBLIC, body), "cache_control": {"type": "ephemeral"}}]}]}
    later = deepcopy(first)
    later["messages"][0]["content"][0].pop("cache_control")
    later["messages"] += [{"role": "assistant", "content": [{"type": "tool_use", "name": "Bash", "id": "t", "input": {}}]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t", "content": "local tool response"}]}]
    return body, first, later


@pytest.mark.parametrize("condition", ["none", "positive", "zero"])
def test_controller_cache_hint_removal_keeps_raw_and_normalized_report_proofs_distinct(tmp_path, condition):
    from tests.unit.test_memory_probe_claude_lesson_delivery import _run

    facts = _fixture(tmp_path, condition)
    body, first, later = _controller_envelopes(facts, condition)
    before = deepcopy([first, later])
    observed, _ = _run([first, later], body, operation_id="rsi-real-task")
    facts["telemetry"]["delivery"] = observed["evidence"]
    result = verify_claude_lesson_chain(**facts)
    assert result["evidence_issues"] == []
    assert result["status"] == "verified" and result["exposed"] is (condition == "positive")
    assert [first, later] == before and observed["unchanged"] == [True, True]
    assert result["native_messages_block_sha256"] != result["native_messages_last_raw_block_sha256"]
    assert result["native_messages_history_prefix_sha256"] != result["native_messages_last_raw_history_prefix_sha256"]
    assert result["anchor_comparison_policy"] == "claude2185-user-text-ephemeral-ttl-cache-v1"
    assert result["cache_metadata_change_count"] == result["raw_history_prefix_change_count"] == 1
    assert result["raw_anchor_block_change_count"] == 1
    assert result["native_messages_block_hash_scope"] == "first_raw_designated_user_block"
    assert result["first_cache_metadata_sha256"] != result["last_cache_metadata_sha256"]
    assert result["model_attention"] == result["model_application"] == "unknown"


@pytest.mark.parametrize("tamper", ["ttl", "unknown_cache_field", "text", "uncommitted_later_request"])
def test_cache_comparison_does_not_admit_text_or_unknown_cache_changes_or_fake_forward(tmp_path, tamper):
    from tests.unit.test_memory_probe_claude_lesson_delivery import _run

    facts = _fixture(tmp_path)
    body, first, later = _controller_envelopes(facts, "positive")
    block = later["messages"][0]["content"][0]
    actions = None
    if tamper == "ttl":
        block["cache_control"] = {"type": "ephemeral", "ttl": "2h"}
    elif tamper == "unknown_cache_field":
        block["cache_control"] = {"type": "ephemeral", "unexpected": True}
    elif tamper == "text":
        block["text"] = "changed public prefix" + block["text"]
    else:
        actions = [{"kind": "prepare", "index": 0}, {"kind": "commit", "index": 0},
            {"kind": "responseStarted", "index": 0}, {"kind": "close", "index": 0},
            {"kind": "prepare", "index": 1}]
    observed, _ = _run([first, later], body, actions=actions, operation_id="rsi-real-task")
    facts["telemetry"]["delivery"] = observed["evidence"]
    result = verify_claude_lesson_chain(**facts)
    assert result["status"] == "unproven" and result["exposed"] is None
    assert "messages_observer_receipt_invalid" in result["evidence_issues"]
    assert result["gateway_forwarded_injection_request_count"] is None
    assert observed["unchanged"] == [True, True]


def test_observed_cache_hint_cycle_retains_two_changes_even_when_raw_endpoints_match(tmp_path):
    from tests.unit.test_memory_probe_claude_lesson_delivery import _run

    facts = _fixture(tmp_path)
    body, first, later = _controller_envelopes(facts, "positive")
    third = deepcopy(later)
    third["messages"][0]["content"][0]["cache_control"] = {"type": "ephemeral"}
    observed, _ = _run([first, later, third], body, operation_id="rsi-real-task")
    facts["telemetry"]["delivery"] = observed["evidence"]
    facts["telemetry"]["phases"][0]["gateway_runtime"].update(inference_request_count=3, model_request_count=3)
    result = verify_claude_lesson_chain(**facts)
    assert result["evidence_issues"] == [] and result["status"] == "verified"
    assert result["raw_history_prefix_change_count"] == result["raw_anchor_block_change_count"] == 2
    assert result["cache_metadata_change_count"] == 2
    assert result["native_messages_block_sha256"] == result["native_messages_last_raw_block_sha256"]
    assert result["first_cache_metadata_sha256"] == result["last_cache_metadata_sha256"]
    assert result["committed_request_count"] == 3 and observed["unchanged"] == [True, True, True]


@pytest.mark.parametrize("condition", ["none", "positive", "zero"])
@pytest.mark.parametrize("first_ttl,last_ttl", [(None, "5m"), ("5m", "1h"), ("1h", None)])
def test_documented_ttl_forms_are_observed_without_changing_memory_exposure(tmp_path, condition, first_ttl, last_ttl):
    from tests.unit.test_memory_probe_claude_lesson_delivery import _run

    facts = _fixture(tmp_path, condition)
    body, first, later = _controller_envelopes(facts, condition)
    if first_ttl is not None:
        first["messages"][0]["content"][0]["cache_control"]["ttl"] = first_ttl
    if last_ttl is not None:
        later["messages"][0]["content"][0]["cache_control"] = {"type": "ephemeral", "ttl": last_ttl}
    observed, _ = _run([first, later], body, operation_id="rsi-real-task")
    facts["telemetry"]["delivery"] = observed["evidence"]
    result = verify_claude_lesson_chain(**facts)
    assert result["evidence_issues"] == [] and result["status"] == "verified"
    assert result["exposed"] is (condition == "positive")
    expected = {"ephemeral_default": int(first_ttl is None), "ephemeral_5m": 0, "ephemeral_1h": 0}
    for ttl in (first_ttl, last_ttl):
        if ttl is not None:
            expected["ephemeral_" + ttl] += 1
    assert result["recognized_cache_counts"] == expected
    assert result["cache_1h_observed"] is ("1h" in (first_ttl, last_ttl))
    assert result["unsupported_cache_shape"] is None and observed["unchanged"] == [True, True]
    assert result["model_attention"] == result["model_application"] == "unknown"


@pytest.mark.parametrize("invalid", ["unknown_ttl", "unknown_key"])
def test_unknown_cache_shape_is_bounded_metadata_with_no_raw_unknown_value(tmp_path, invalid):
    from tests.unit.test_memory_probe_claude_lesson_delivery import _run

    facts = _fixture(tmp_path)
    body, first, later = _controller_envelopes(facts, "positive")
    secret_value = "UNKNOWN_VALUE_MUST_NEVER_BE_ECHOED"
    secret_key = "UNKNOWN_KEY_MUST_NEVER_BE_ECHOED"
    first["messages"][0]["content"][0]["cache_control"] = (
        {"type": "ephemeral", "ttl": secret_value} if invalid == "unknown_ttl"
        else {"type": "ephemeral", secret_key: secret_value})
    observed, _ = _run([first, later], body, operation_id="rsi-real-task")
    facts["telemetry"]["delivery"] = observed["evidence"]
    result = verify_claude_lesson_chain(**facts)
    assert result["status"] == "unproven" and result["exposed"] is None
    assert result["cache_1h_observed"] is None
    assert result["messages_observer_error"] == "cache_metadata_shape_invalid"
    summary = result["unsupported_cache_shape"]
    assert summary["request_sequence"] == 1 and summary["value_kind"] == "object"
    assert summary["object_key_count"] == 2 and len(summary["key_descriptors"]) == 2
    assert summary["key_descriptors"][1]["known_name"] == ("ttl" if invalid == "unknown_ttl" else None)
    assert summary["key_descriptors"][1]["recognized_value"] is None
    assert summary["key_descriptors"][1]["value_sha256"] == _sha(json.dumps(secret_value))
    encoded = json.dumps(result)
    assert secret_value not in encoded and secret_key not in encoded and _PUBLIC not in encoded


def test_malformed_unknown_cache_diagnostic_cannot_echo_arbitrary_payload(tmp_path):
    facts = _fixture(tmp_path)
    secret_value = "DO_NOT_ECHO_MALFORMED_CACHE_DIAGNOSTIC"
    facts["telemetry"]["delivery"]["unsupported_cache_shape"] = {"raw_payload": secret_value}
    result = verify_claude_lesson_chain(**facts)
    assert result["status"] == "unproven" and result["cache_1h_observed"] is None
    assert result["unsupported_cache_shape"] is None
    assert secret_value not in json.dumps(result)
