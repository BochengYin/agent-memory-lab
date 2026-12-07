"""Finite proof joins for the explicit Claude LOW v2 lesson reader.

This verifies public metadata and hash commitments only.  The pre-existing
report renderer must first verify the frozen bank, original card provenance,
selector and render archive.  No candidate, transcript, reference or private
test is opened here.  A verified chain proves a native Messages egress text
observation; model attention and application remain unknown. Raw first/last
block and prefix hashes stay distinct from the narrowly versioned comparison
that ignores only documented ephemeral cache hints on user text blocks. An
optional TTL must be the observed literal 5m or 1h; absent counters are unknown.
"""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
import re


SCHEMA = "rsi-memory-v1.claude-lessons-proof/v1"
CLIENT_ID = "claude2185-lessons-v1"
PROFILE_ID = "claude-sonnet5-low-lessons-v1"
CHANNEL = "native_argument_messages_observed"
CACHE_COMPARISON_POLICY = "claude2185-user-text-ephemeral-ttl-cache-v1"
_CACHE_FORMS = {"ephemeral_default", "ephemeral_5m", "ephemeral_1h"}
IMAGE = "sha256:782cacda4d45d4ec3430a31fecc46bad31421e6a7c33d8439001eb67ef118a41"
LOCK = "0ce39e8ceec2df547f63894791c096221d73a793f9e7b4bdb59fb8b757977f0e"
PARAMETERS = {"effort": "low", "max_tokens": 32000, "thinking_type": "adaptive"}
_HEX = re.compile(r"[0-9a-f]{64}\Z")
_COMPONENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,100}\Z")
_SEMANTIC = {
    "evaluator_id", "evaluator_runtime_sha256", "evaluator_configuration_sha256",
    "invocation_plan_sha256", "authoritative_guard_assets_sha256",
    "evaluation_request_context_sha256",
}
_PAIRED_FIELDS = {
    "schema", "client_id", "profile_id", "base_condition", "run_id", "scenario_id",
    "coding_task_id", "task_position", "agent_session_id", "attempt_id",
    "original_input_sha256", "original_input_bytes", "base_input_sha256", "base_input_bytes",
    "variant_id", "bank_sha256", "source_admission_sha256", "render_metadata_sha256",
    "selected_memory_ids", "admitted_source_task_ids", "body_sha256", "body_bytes", "context_sha256", "context_bytes",
    "session_start_input_sha256", "session_start_input_bytes", "initial_phase_input_sha256",
    "initial_phase_input_bytes", "lesson_append_count", "phase_call_count",
    "original_prefix_preserved", "base_prefix_preserved", "paired_input_hashes_match",
    "initial_phase_request_observed", "application_status", "delegate_result_returned",
    "local_finalization_returned", "delegate_failed", "receipt_recording_failed",
}


def _object(value):
    return value if type(value) is dict else {}


def _objects(value):
    return value if type(value) is list and all(type(item) is dict for item in value) else []


def _hash(value):
    return type(value) is str and _HEX.fullmatch(value) is not None


def _text(value):
    return type(value) is str and bool(value.strip())


def _int(value, minimum=0, maximum=None):
    return (type(value) is int and value >= minimum
            and (maximum is None or value <= maximum))


def _cache_counts(value, maximum):
    return (type(value) is dict and set(value) == _CACHE_FORMS
            and all(_int(count, 0, maximum) for count in value.values()))


def _seconds(value, maximum):
    return type(value) in (int, float) and math.isfinite(value) and 0 <= value <= maximum


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _canonical(value):
    return _sha(json.dumps(value, sort_keys=True, separators=(",", ":"),
                           ensure_ascii=False, allow_nan=False).encode())


def _read(path, directory, issues, code, *, json_value=True, limit=1_048_576):
    try:
        # Reject a symlink at every level, not only the final filename.
        relative = path.relative_to(directory)
        if any((directory / Path(*relative.parts[:i])).is_symlink()
               for i in range(1, len(relative.parts) + 1)):
            raise ValueError("symlink")
        if (not path.resolve().is_relative_to(directory.resolve())
                or not path.is_file() or path.stat().st_size > limit):
            raise ValueError("missing, unsafe or oversized")
        raw = path.read_bytes()
        return (json.loads(raw), raw) if json_value else (raw, raw)
    except (OSError, ValueError, TypeError, UnicodeError):
        issues.append(code)
        return None, None


def _require(issues, code, value):
    if not value and code not in issues:
        issues.append(code)


def _selection(assignment, variant, directory, issues):
    """Consume the old strict render proof, then bind its frozen text metadata."""
    memory = assignment.get("memory")
    expected = {"variant_id": "none", "bank_sha256": None,
                "source_admission_sha256": None, "render_metadata_sha256": None,
                "selected_memory_ids": [], "admitted_source_task_ids": [], "body_sha256": None, "body_bytes": 0,
                "context_sha256": None, "context_bytes": 0,
                "assigned_bank": memory is not None, "rendered_body_sha256": None}
    _require(issues, "frozen_render_unproven", variant.get("status") == "verified")
    if memory is None:
        _require(issues, "none_assignment_invalid", assignment.get("arm") == "none"
                 and variant.get("mechanism_id") == "none"
                 and variant.get("body_sha256") is None)
        return expected
    memory = _object(memory)
    selected = variant.get("selected_memory_ids")
    selected_valid = (type(selected) is list and len(selected) <= 1
                      and all(_text(item) for item in selected)
                      and len(set(selected)) == len(selected))
    _require(issues, "lesson_variant_invalid",
             set(memory) == {"variant_id", "cards", "max_bytes", "max_tokens"}
             and memory.get("variant_id") == "transferable-lesson-v2"
             and variant.get("mechanism_id") in {
                 "transferable-lesson-v2", "transferable-lesson-v2.empty"}
             and _int(memory.get("max_bytes"), 256, 6000)
             and _int(memory.get("max_tokens"), 16, 2048)
             and selected_valid)
    prefix = directory / "memory-renders" / assignment["cell_id"]
    manifest, raw = _read(prefix / "manifest.json", directory, issues, "render_manifest_missing")
    manifest = _object(manifest)
    metadata = _object(manifest.get("render_metadata"))
    admission, admission_raw = _read(prefix / "source-admissions.json", directory, issues,
                                     "source_admission_missing")
    body, _ = _read(prefix / "body.txt", directory, issues, "render_body_missing",
                    json_value=False, limit=6000)
    if body is None:
        body = b""
    exposed = bool(selected) if selected_valid else None
    rendered_hash = _sha(body)
    _require(issues, "render_metadata_join_invalid", raw is not None and admission_raw is not None
             and _sha(raw) == variant.get("manifest_sha256")
             and _object(manifest.get("files")).get("source-admissions.json") == _sha(admission_raw)
             and _object(manifest.get("files")).get("body.txt") == rendered_hash
             and metadata.get("body_sha256") == manifest.get("body_sha256")
             == variant.get("rendered_body_sha256") == rendered_hash
             and metadata.get("bank_sha256") == variant.get("bank_sha256")
             and _hash(variant.get("bank_sha256"))
             and metadata.get("selected_memory_ids") == selected
             and metadata.get("selected_card_sha256s") == variant.get("selected_card_sha256s")
             and metadata.get("variant_id") == "transferable-lesson-v2"
             and metadata.get("byte_count") == len(body)
             and _int(metadata.get("byte_count"), 0, 6000)
             and _int(metadata.get("proxy_tokens"), 0, 2048)
             and metadata.get("exposed") is exposed
             and manifest.get("exposed") is exposed
             and variant.get("selection_nonempty") is exposed
             and bool(body) is exposed)
    expected.update(variant_id="transferable-lesson-v2" if exposed else "transferable-lesson-v2.empty",
                    bank_sha256=variant.get("bank_sha256"),
                    source_admission_sha256=_canonical(admission),
                    render_metadata_sha256=_canonical(metadata),
                    selected_memory_ids=selected if selected_valid else [],
                    admitted_source_task_ids=[row.get("source_task_id")
                                              for row in _objects(variant.get("admitted_cards"))],
                    rendered_body_sha256=rendered_hash)
    _require(issues, "admitted_source_task_join_invalid",
             metadata.get("admitted_cards") == variant.get("admitted_cards")
             and len(expected["admitted_source_task_ids"]) == 1
             and expected["admitted_source_task_ids"][0] != assignment["task_id"])
    original = assignment["scenario_id"] == "swe-context-sympy-10"
    _require(issues, "finite_source_task_invalid",
             expected["admitted_source_task_ids"] == ["exp-19487"] if original else
             len(expected["admitted_source_task_ids"]) == 1
             and expected["admitted_source_task_ids"][0] in {"numeric-source-v1", "render-source-python-v1"})
    if original:
        _require(issues, "original_card_identity_invalid",
                 len(_objects(variant.get("admitted_cards"))) == 1
                 and variant["admitted_cards"][0].get("card_sha256")
                 == "3fbfa79d6d2f4a879529229932567f9b4c31f627cf2fea0a7e594676c09aafa9")
    if exposed:
        from agent_memory_lab.experiment_orchestrator.memory_probe_claude_lessons import context_text
        try:
            context = context_text(body.decode("utf-8")).encode("utf-8")
        except (UnicodeError, TypeError, ValueError):
            issues.append("render_context_invalid")
            context = b""
        expected.update(body_sha256=rendered_hash, body_bytes=len(body),
                        context_sha256=_sha(context), context_bytes=len(context))
    else:
        _require(issues, "empty_selection_not_true_zero", not body
                 and metadata.get("proxy_tokens") == 0
                 and variant.get("body_sha256") is None)
    return expected


def _helpers(directory, stage, seal, issues):
    helpers = _object(seal.get("execution_helpers"))
    for name in ("claude_lessons_stage.py", "claude_lessons_report.py", "profiles.py", "diagnostics.py"):
        _, raw = _read(directory / name, directory, issues, "sealed_helper_missing", json_value=False)
        _require(issues, "sealed_helper_hash_invalid", raw is not None
                 and _hash(helpers.get(name)) and _sha(raw) == helpers.get(name))
    implementation_path = directory / stage / "implementation.json"
    implementation, _ = _read(implementation_path, directory, issues, "implementation_archive_missing")
    implementation = _object(implementation)
    _require(issues, "implementation_archive_invalid",
             implementation.get("schema_version") == "memory-probe-local-implementation-v1"
             and implementation.get("source_archive") == "implementation-source")
    for name in ("memory_probe_claude_lessons.py", "memory_probe_claude_lesson_delivery.py"):
        relative = "experiment_orchestrator/" + name
        _, raw = _read(implementation_path.parent / "implementation-source" / relative,
                       directory, issues, "implementation_module_missing", json_value=False)
        _require(issues, "implementation_module_hash_invalid", raw is not None
                 and _hash(_object(implementation.get("files")).get(relative))
                 and _sha(raw) == implementation["files"][relative])


def _budget(request, plan, verified_budget, issues):
    budget = _object(verified_budget)
    planned = _object(plan.get("budget"))
    model = _object(_object(budget.get("attempt_policy")).get("model"))
    _require(issues, "finite_budget_unproven", bool(budget)
             and request.get("reader_seconds") == budget.get("reader_seconds") == 900
             and request.get("idle_seconds") == budget.get("diagnostic_no_progress_seconds") == 800
             and request.get("evaluation_seconds") == budget.get("evaluation_seconds") == 120
             and request.get("source_attempts") == budget.get("source_max_attempts") == 2
             and _int(budget.get("target_max_attempts"), 1, 1)
             and request.get("source_seconds") == budget.get("source_seconds") == 900
             and planned.get("reader_timeout_seconds") == 900
             and planned.get("source_timeout_seconds") == 900
             and planned.get("evaluation_timeout_seconds") == 120
             and planned.get("source_max_attempts") == 2
             and planned.get("agent_id") == "claude-code"
             and planned.get("reader_effort") == "high"
             and _int(model.get("max_provider_requests_per_attempt"), 100, 100)
             and _int(model.get("max_concurrent_provider_requests"), 4, 4))


def _binding(directory, telemetry, plan, issues):
    binding, raw = _read(directory / "native-client.json", directory, issues, "native_client_binding_missing")
    expected = {"schema": "rsi-memory-v1.claude-lesson-client-binding/v1",
        "client_id": CLIENT_ID, "profile_id": PROFILE_ID, "agent_id": "claude-code",
        "image_content_id": IMAGE, "cli_version": "2.1.185 (Claude Code)",
        "solver_lock_sha256": LOCK, "requested_model_id": "claude-sonnet-5",
        "resolved_model_id": "claude-sonnet-5", "expected_parameters": PARAMETERS,
        "neutral_plan_effort": "high", "profile_content_sha256": plan.get("base_gateway_profile_sha256"),
        "hook_support": "unsupported_no_new_native_hook_evidence",
        "memory_support": "native_argument_messages_observation_requires_separate_qualification",
        "capture_support": "unsupported_reader_only", "held_out_admitted": False,
        "historical_qualification_inherited": False}
    _require(issues, "native_client_binding_invalid", raw is not None
             and binding == telemetry.get("native_client") == expected
             and _hash(plan.get("base_gateway_profile_sha256"))
             and _object(plan.get("notes")).get("native_client_sha256") == _sha(raw)
             and plan.get("image") == IMAGE)


def _paired(expected, assignment, actual, telemetry, directory, stage, issues):
    from agent_memory_lab.experiment_orchestrator.memory_probe_claude_lessons import base_descriptor
    metadata = _object(telemetry.get("claude_lesson_input"))
    path = directory / stage / "claude-lesson-input-receipts" / (assignment["cell_id"] + ".json")
    receipt, raw = _read(path, directory, issues, "paired_receipt_missing", limit=65536)
    receipt = _object(receipt)
    configured = base_descriptor()
    _require(issues, "paired_receipt_metadata_invalid", raw is not None
             and set(metadata) == {"schema", "client_id", "configured", "receipt_path",
                                   "receipt_sha256", "application_status", "observed_receipt"}
             and metadata.get("schema") == "rsi-memory-v1.claude-lesson-wrapper/v1"
             and metadata.get("receipt_path") == str(path)
             and metadata.get("receipt_sha256") == _sha(raw)
             and metadata.get("observed_receipt") == receipt
             and metadata.get("configured") == configured
             and metadata.get("client_id") == CLIENT_ID
             and metadata.get("application_status") == receipt.get("application_status")
             == "paired_initial_request_observed")
    _require(issues, "paired_receipt_identity_invalid",
             set(receipt) == _PAIRED_FIELDS
             and receipt.get("schema") == "rsi-memory-v1.claude-lesson-input-receipt/v1"
             and receipt.get("client_id") == CLIENT_ID and receipt.get("profile_id") == PROFILE_ID
             and receipt.get("base_condition") == configured
             and receipt.get("run_id") == actual.get("run_id") and _text(actual.get("run_id"))
             and receipt.get("coding_task_id") == assignment.get("task_id")
             and receipt.get("scenario_id") == "memory-probe-v1-" + assignment["scenario_id"] + "-" + assignment["task_id"]
             and _int(receipt.get("task_position"), 1, 1)
             and receipt.get("agent_session_id") == telemetry.get("session_id")
             and _text(telemetry.get("session_id")) and _text(receipt.get("attempt_id")))
    _require(issues, "paired_memory_join_invalid", all(receipt.get(key) == expected[key] for key in (
        "variant_id", "bank_sha256", "source_admission_sha256", "render_metadata_sha256",
        "selected_memory_ids", "admitted_source_task_ids", "body_sha256", "body_bytes", "context_sha256", "context_bytes")))
    base_size, initial_size = receipt.get("base_input_bytes"), receipt.get("session_start_input_bytes")
    _require(issues, "paired_input_join_invalid",
             all(_hash(receipt.get(key)) for key in ("original_input_sha256", "base_input_sha256",
                                                    "session_start_input_sha256", "initial_phase_input_sha256"))
             and _int(receipt.get("original_input_bytes"), 1)
             and _int(base_size, 1) and _int(initial_size, 1)
             and base_size == receipt["original_input_bytes"] + configured["base_suffix_bytes"]
             and initial_size == base_size + expected["context_bytes"]
             and receipt.get("initial_phase_input_bytes") == initial_size
             and receipt.get("initial_phase_input_sha256") == receipt.get("session_start_input_sha256")
             and (expected["context_bytes"] > 0 or receipt.get("base_input_sha256")
                  == receipt.get("session_start_input_sha256"))
             and _int(receipt.get("lesson_append_count"), int(bool(expected["context_bytes"])),
                      int(bool(expected["context_bytes"])))
             and _int(receipt.get("phase_call_count"), 1, 1)
             and all(receipt.get(key) is True for key in ("paired_input_hashes_match",
                 "initial_phase_request_observed", "original_prefix_preserved", "base_prefix_preserved",
                 "delegate_result_returned", "local_finalization_returned"))
             and receipt.get("delegate_failed") is False
             and receipt.get("receipt_recording_failed") is False)
    return receipt


def _native(receipt, directory, stage, cell_id, issues):
    diagnostics, _ = _read(directory / stage / "diagnostics" / (cell_id + ".json"),
                           directory, issues, "native_diagnostics_missing")
    diagnostics = _object(diagnostics)
    processes = _objects(diagnostics.get("processes"))
    process = processes[0] if len(processes) == 1 else {}
    argument = _object(process.get("claude_public_native_argument"))
    _require(issues, "actual_native_argument_unproven", diagnostics.get("recording_failed") is False
             and len(processes) == 1 and process.get("status") == "returned"
             and _int(process.get("exit_code"), 0, 0)
             and argument == {"schema": "rsi-memory-v1.claude-public-native-argument/v1",
                "scope": "public_native_argument_not_provider_wire_prompt",
                "input_sha256": receipt.get("session_start_input_sha256"),
                "input_bytes": receipt.get("session_start_input_bytes")})
    return argument


def _observer(expected, receipt, telemetry, wire, issues):
    delivery = _object(telemetry.get("delivery"))
    from agent_memory_lab.experiment_orchestrator.memory_probe_claude_lesson_delivery import (
        validate_observation, validate_observation_metadata,
    )
    metadata_valid = validate_observation_metadata(delivery)
    observation_valid = validate_observation(delivery)
    _require(issues, "messages_observer_receipt_invalid", observation_valid)
    assigned = bool(expected["body_bytes"])
    count = delivery.get("committed_request_count")
    _require(issues, "messages_observer_identity_invalid", delivery.get("client_id") == CLIENT_ID
             and delivery.get("delivery_channel") == CHANNEL
             and delivery.get("operation_id") == "rsi-real-task"
             and delivery.get("assigned") is assigned
             and delivery.get("exposed") is assigned
             and delivery.get("body_sha256") == expected["body_sha256"]
             and delivery.get("body_bytes") == expected["body_bytes"]
             and delivery.get("context_sha256") == expected["context_sha256"]
             and delivery.get("context_bytes") == expected["context_bytes"]
             and delivery.get("status") == ("observed" if assigned else "not_assigned")
             and delivery.get("error") is None)
    _require(issues, "messages_cache_comparison_policy_invalid",
             delivery.get("schema_version") == "rsi-memory-v1.claude-lesson-messages-observation/v3"
             and delivery.get("anchor_comparison_policy") == CACHE_COMPARISON_POLICY)
    _require(issues, "messages_first_request_or_commit_unproven",
             _int(count, 1, 100)
             and _int(delivery.get("first_inference_sequence"), 1, 1)
             and _int(delivery.get("first_committed_sequence"), 1, 1)
             and delivery.get("observed_request_count") == delivery.get("prepared_request_count") == count
             and delivery.get("pending_request_count") == 0
             and delivery.get("response_started_count") == delivery.get("response_completed_count")
             == delivery.get("closed_request_count") == count
             and _int(delivery.get("history_anchor_checks"), count - 1 if _int(count, 1) else 0,
                      count - 1 if _int(count, 1) else 0)
             and delivery.get("context_occurrences") == int(assigned)
             and wire.get("inference_request_count") == count)
    raw_hashes = ("anchor_block_sha256", "last_anchor_block_sha256", "history_prefix_sha256",
                  "last_history_prefix_sha256", "stable_anchor_block_sha256", "stable_history_prefix_sha256",
                  "first_cache_metadata_sha256", "last_cache_metadata_sha256")
    historical_counters = ("cache_metadata_change_count", "raw_anchor_block_change_count",
                           "raw_history_prefix_change_count")
    _require(issues, "messages_cache_history_unproven",
             _int(count, 1, 100)
             and all(_hash(delivery.get(key)) for key in raw_hashes)
             and all(_int(delivery.get(key), 0, count - 1) for key in historical_counters)
             and delivery["raw_anchor_block_change_count"] <= delivery["raw_history_prefix_change_count"]
             == delivery["cache_metadata_change_count"]
             and all(delivery.get(counter) != 0 or delivery.get(first) == delivery.get(last)
                     for counter, first, last in (
                         ("cache_metadata_change_count", "first_cache_metadata_sha256", "last_cache_metadata_sha256"),
                         ("raw_anchor_block_change_count", "anchor_block_sha256", "last_anchor_block_sha256"),
                         ("raw_history_prefix_change_count", "history_prefix_sha256", "last_history_prefix_sha256")))
             and all(delivery.get(counter) != 1 or delivery.get(first) != delivery.get(last)
                     for counter, first, last in (
                         ("cache_metadata_change_count", "first_cache_metadata_sha256", "last_cache_metadata_sha256"),
                         ("raw_anchor_block_change_count", "anchor_block_sha256", "last_anchor_block_sha256"),
                         ("raw_history_prefix_change_count", "history_prefix_sha256", "last_history_prefix_sha256"))))
    first, last, total = (delivery.get(key) for key in (
        "first_recognized_cache_counts", "last_recognized_cache_counts", "recognized_cache_counts"))
    _require(issues, "messages_recognized_cache_values_unproven",
             metadata_valid and _int(count, 1, 100)
             and _cache_counts(first, 1_000_000) and _cache_counts(last, 1_000_000)
             and _cache_counts(total, count * 1_000_000)
             and delivery.get("unsupported_cache_shape") is None
             and ((count == 1 and first == last == total)
                  or (count >= 2 and all(first[key] + last[key] <= total[key]
                      <= first[key] + last[key] + (count - 2) * 1_000_000 for key in _CACHE_FORMS)))
             and (delivery.get("cache_metadata_change_count") != 0
                  or first == last and all(total[key] == count * first[key] for key in _CACHE_FORMS)))
    _require(issues, "messages_native_argument_join_invalid",
             delivery.get("native_input_sha256") == delivery.get("anchor_text_sha256")
             == receipt.get("session_start_input_sha256")
             and delivery.get("native_input_bytes") == receipt.get("session_start_input_bytes")
             and delivery.get("base_input_sha256") == receipt.get("base_input_sha256")
             and delivery.get("base_input_bytes") == receipt.get("base_input_bytes")
             and delivery.get("public_input_sha256") == receipt.get("original_input_sha256")
             and delivery.get("public_input_bytes") == receipt.get("original_input_bytes")
             and _hash(delivery.get("anchor_block_sha256"))
             and _int(delivery.get("anchor_message_index"))
             and (delivery.get("anchor_block_index") is None
                  or _int(delivery.get("anchor_block_index")))
             and delivery.get("anchor_content_kind") in {"string", "text_block"})
    _require(issues, "gateway_injection_counter_conflated",
             delivery.get("gateway_injection_count") is None
             and delivery.get("forwarded_injection_request_count") is None)
    return delivery, metadata_valid, observation_valid


def _execution(assignment, actual, telemetry, receipt, request, plan, issues):
    phases = _objects(telemetry.get("phases"))
    _require(issues, "typed_phase_chain_invalid", len(phases) == 3
             and [(phase.get("stage"), phase.get("result")) for phase in phases] == [
                 ("diagnostic", "CandidateCompleted"), ("evaluation", "LearningOperationCompleted"),
                 ("close", "LearningOperationCompleted")]
             and all(_seconds(phase.get("elapsed_seconds"), bound)
                     for phase, bound in zip(phases, (900, 120, 120))))
    diagnostic = phases[0] if phases else {}
    wire = _object(diagnostic.get("gateway_runtime"))
    _require(issues, "actual_low_wire_unproven", wire.get("status") == "observed"
             and wire.get("requested_model_id") == wire.get("resolved_model_id") == "claude-sonnet-5"
             and wire.get("parameters") == PARAMETERS
             and type(_object(wire.get("parameters")).get("max_tokens")) is int
             and wire.get("inference_parameter_capture_complete") is True
             and _int(wire.get("inference_request_count"), 1, 100)
             and _int(wire.get("model_request_count"), 1, 100))
    attempts = _objects(telemetry.get("attempts"))
    attempt = attempts[0] if len(attempts) == 1 else {}
    provenance = _object(telemetry.get("provenance"))
    semantic = _object(attempt.get("evaluation_semantic_commitment"))
    commitment = _object(_object(plan.get("task_commitments")).get(
        assignment["scenario_id"] + "/" + assignment["task_id"]))
    _require(issues, "fresh_evaluation_or_snapshot_unproven", len(attempts) == 1
             and _text(attempt.get("evaluation_id")) and attempt.get("evaluation_reused") is False
             and attempt.get("infrastructure_failure") is False
             and _hash(attempt.get("candidate_snapshot_sha256"))
             and attempt.get("candidate_snapshot_sha256") == attempt.get("evaluated_snapshot_sha256")
             and attempt.get("attempt_id") == receipt.get("attempt_id")
             and attempt.get("agent_session_id") == receipt.get("agent_session_id")
             and attempt.get("requested_effort") == "high"
             and all(type(attempt.get(key)) is bool for key in ("target_passed", "regression_passed"))
             and attempt.get("target_passed") is actual.get("target_pass")
             and attempt.get("regression_passed") is actual.get("regression_pass"))
    _require(issues, "within_run_evaluation_context_unproven", set(semantic) == _SEMANTIC
             and _text(semantic.get("evaluator_id"))
             and all(_hash(semantic.get(key)) for key in _SEMANTIC - {"evaluator_id"})
             and semantic == provenance.get("evaluation_semantic_commitment")
             and provenance.get("coding_task_id") == assignment["task_id"]
             and _text(provenance.get("source_revision"))
             and _hash(commitment.get("projection_sha256"))
             and _hash(commitment.get("catalog_sha256"))
             and provenance.get("scenario_content_sha256") == commitment.get("projection_sha256")
             and provenance.get("catalog_sha256") == commitment.get("catalog_sha256"))
    _require(issues, "reader_cleanup_or_capture_invalid", actual.get("status") == "completed"
             and actual.get("cleanup_proven") is True and telemetry.get("cleanup_proven") is True
             and telemetry.get("source") is False and telemetry.get("success_capture") is False
             and telemetry.get("exception_type") is None and not telemetry.get("exception_frames")
             and telemetry.get("infrastructure_failure") is not True
             and provenance.get("agent_image") == IMAGE
             and actual.get("memory_file") is None)
    return wire


def verify_claude_lesson_chain(*, assignment, actual, telemetry, directory, root, seal, variant,
                               request=None, plan=None, verified_budget=None):
    """Return explicit issues instead of treating missing evidence as success.

    ``variant`` is the existing report's strict frozen-render result, never a
    runtime self-report. ``verified_budget`` is its sealed structured policy.
    The caller retains raw quality verdicts even when this proof is unproven.
    """
    issues = []
    result = {"schema": SCHEMA, "client_id": CLIENT_ID, "channel": CHANNEL,
              "status": "unproven", "evidence_issues": issues,
              "assigned_bank": None, "assigned": None, "exposed": None,
              "messages_observer_schema": None, "messages_observer_error": "metadata_unproven",
              "first_recognized_cache_counts": None, "last_recognized_cache_counts": None,
              "recognized_cache_counts": None, "unsupported_cache_shape": None, "cache_1h_observed": None,
              "model_attention": "unknown", "model_application": "unknown",
              "gateway_forwarded_injection_request_count": None,
              "gateway_injection_count_reason": "NOT_APPLICABLE_NATIVE_ARGUMENT_COMPOSITION"}
    assignment, actual, telemetry, seal, variant = map(_object, (assignment, actual, telemetry, seal, variant))
    try:
        directory, root = Path(directory), Path(root)
        if not directory.resolve().is_relative_to(root.resolve()):
            issues.append("stage_directory_unsafe")
            return result
        if request is None:
            request, _ = _read(directory / "request.json", directory, issues, "stage_request_missing")
        request = _object(request)
        stage, cell_id = request.get("stage"), assignment.get("cell_id")
        if not all(type(value) is str and _COMPONENT.fullmatch(value)
                   for value in (stage, cell_id, assignment.get("scenario_id"), assignment.get("task_id"))):
            issues.append("stage_or_assignment_identity_invalid")
            return result
        if plan is None:
            envelope, _ = _read(directory / stage / "plan.json", directory, issues, "stage_plan_missing")
            plan = _object(envelope).get("config")
        plan = _object(plan)
        from agent_memory_lab.experiment_orchestrator.memory_probe_claude_lessons import require_config, task_allowed
        try:
            require_config(request)
        except (ValueError, TypeError, KeyError, AttributeError):
            issues.append("finite_reader_configuration_invalid")
        _require(issues, "explicit_reader_configuration_invalid",
                 request.get("native_client") == CLIENT_ID and request.get("profile_id") == PROFILE_ID
                 and _object(request.get("native_client_solver_lock")).get("sha256") == LOCK
                 and assignment.get("role") in {"calibration", "target"}
                 and task_allowed(assignment.get("scenario_id"), assignment.get("task_id"))
                 and not any(key in request for key in ("agent_policy", "none_prompt_rendering",
                    "agent_workflow", "source_trace", "memory_delivery", "delivery_timing", "suffix"))
                 and plan.get("success_capture") is False)
        _require(issues, "request_plan_seal_invalid", seal.get("request_sha256") == _canonical(request)
                 and _object(plan.get("notes")).get("request_sha256") == _canonical(request))
        _helpers(directory, stage, seal, issues)
        _budget(request, plan, verified_budget, issues)
        _binding(directory, telemetry, plan, issues)
        expected = _selection(assignment, variant, directory, issues)
        result.update(assigned_bank=expected["assigned_bank"], assigned=bool(expected["body_bytes"]),
                      variant_id=expected["variant_id"], bank_sha256=expected["bank_sha256"],
                      source_admission_sha256=expected["source_admission_sha256"],
                      render_metadata_sha256=expected["render_metadata_sha256"],
                      selected_memory_ids=expected["selected_memory_ids"],
                      rendered_body_sha256=expected["rendered_body_sha256"],
                      body_sha256=expected["body_sha256"], context_sha256=expected["context_sha256"])
        receipt = _paired(expected, assignment, actual, telemetry, directory, stage, issues)
        argument = _native(receipt, directory, stage, cell_id, issues)
        wire = _execution(assignment, actual, telemetry, receipt, request, plan, issues)
        observation, observer_metadata_valid, observer_valid = _observer(expected, receipt, telemetry, wire, issues)
        _require(issues, "actual_memory_identity_invalid",
                 actual.get("memory_content_sha256") == expected["body_sha256"]
                 and actual.get("exposed") is bool(expected["body_bytes"]))
        result.update(native_argument_sha256=argument.get("input_sha256"),
                      base_input_sha256=receipt.get("base_input_sha256"),
                      native_messages_text_sha256=observation.get("native_input_sha256"),
                      native_messages_block_sha256=observation.get("anchor_block_sha256"),
                      native_messages_history_prefix_sha256=observation.get("history_prefix_sha256"),
                      native_messages_block_hash_scope="first_raw_designated_user_block",
                      native_messages_history_prefix_hash_scope="first_raw_messages_prefix",
                      native_messages_last_raw_block_sha256=observation.get("last_anchor_block_sha256"),
                      native_messages_last_raw_history_prefix_sha256=observation.get("last_history_prefix_sha256"),
                      native_messages_stable_block_sha256=observation.get("stable_anchor_block_sha256"),
                      native_messages_stable_history_prefix_sha256=observation.get("stable_history_prefix_sha256"),
                      anchor_comparison_policy=observation.get("anchor_comparison_policy"),
                      first_cache_metadata_sha256=observation.get("first_cache_metadata_sha256"),
                      last_cache_metadata_sha256=observation.get("last_cache_metadata_sha256"),
                      cache_metadata_change_count=observation.get("cache_metadata_change_count"),
                      raw_anchor_block_change_count=observation.get("raw_anchor_block_change_count"),
                      raw_history_prefix_change_count=observation.get("raw_history_prefix_change_count"),
                      committed_request_count=observation.get("committed_request_count"),
                      first_inference_sequence=observation.get("first_inference_sequence"))
        if observer_metadata_valid:
            result.update(messages_observer_schema=observation["schema_version"],
                          messages_observer_error=observation["error"],
                          first_recognized_cache_counts=observation["first_recognized_cache_counts"],
                          last_recognized_cache_counts=observation["last_recognized_cache_counts"],
                          recognized_cache_counts=observation["recognized_cache_counts"],
                          unsupported_cache_shape=observation["unsupported_cache_shape"],
                          cache_1h_observed=(observation["recognized_cache_counts"]["ephemeral_1h"] > 0
                                             if observer_valid else None))
        else:
            result.update(messages_observer_schema=None, messages_observer_error="metadata_unproven",
                          first_recognized_cache_counts=None, last_recognized_cache_counts=None,
                          recognized_cache_counts=None, unsupported_cache_shape=None, cache_1h_observed=None)
        if not issues:
            result.update(status="verified", exposed=bool(expected["body_bytes"]))
    except (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError, UnicodeError):
        if "malformed_public_evidence" not in issues:
            issues.append("malformed_public_evidence")
    return result
