"""Finite raw proof joins for two native contexts and executed public challenges.

This verifies execution and bounded public-input delivery, not the correctness
of a checker or its mutations. Quality, mechanical coverage, and proof validity
are separate. No candidate, private test, reference, or native prose is opened.
"""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
import re

SCHEMA = "rsi-memory-v1.public-challenge-proof/v1"
WORKFLOW_ID = "codex-public-checker-challenges-v1"
CLIENT_ID = "codex01591-none-v1"
PROFILE_ID = "codex-sol61-medium-cli01591"
IMAGE = "sha256:77a8902d8bcb2264a9b02a4b408eabc3bc9d02b53bf3eb65f5eb93fa29537858"
PARAMETERS = {"parallel_tool_calls": False, "reasoning_context": "all_turns", "reasoning_effort": "medium", "verbosity": "low"}
_HEX = re.compile(r"[0-9a-f]{64}\Z")
_COMPONENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,100}\Z")
_SEMANTIC = {"evaluator_id", "evaluator_runtime_sha256", "evaluator_configuration_sha256", "invocation_plan_sha256", "authoritative_guard_assets_sha256", "evaluation_request_context_sha256"}
_PORT_FIELDS = {"host_phase_deadline_monotonic", "host_process_sequence_number", "host_process_started_monotonic", "host_process_ended_monotonic", "host_process_output_evidence", "host_process_stdout_sha256", "host_process_stderr_sha256", "host_process_argv_sha256", "grant_id", "grant_reactivated", "native_process", "model_requests_added_by_host"}


def _object(value):
    return value if type(value) is dict else {}


def _objects(value):
    return value if type(value) is list and all(type(item) is dict for item in value) else []


def _hash(value):
    return type(value) is str and _HEX.fullmatch(value) is not None


def _text(value):
    return type(value) is str and bool(value.strip())


def _int(value, minimum=0, maximum=None):
    return type(value) is int and value >= minimum and (maximum is None or value <= maximum)


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def _sha(value):
    return hashlib.sha256(value if type(value) is bytes else value.encode()).hexdigest()


def _bytes(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()


def _canonical(value):
    return _sha(_bytes(value))


def _require(issues, code, value):
    if not value and code not in issues:
        issues.append(code)


def _read(path, directory, issues, code, *, json_value=True, limit=4194304):
    try:
        relative = path.relative_to(directory)
        if any((directory / Path(*relative.parts[:i])).is_symlink() for i in range(1, len(relative.parts) + 1)):
            raise ValueError("symlink")
        if not path.resolve().is_relative_to(directory.resolve()) or not path.is_file() or path.stat().st_size > limit:
            raise ValueError("unsafe or missing")
        raw = path.read_bytes()
        return (json.loads(raw), raw) if json_value else (raw, raw)
    except (OSError, ValueError, TypeError, UnicodeError):
        _require(issues, code, False)
        return None, None


def _archives(directory, stage, seal, issues, *, extra_helpers=(), extra_modules=()):
    helpers = _object(seal.get("execution_helpers"))
    for name in ("public_challenges_report.py", "report.py", "diagnostics.py", "profiles.py", *extra_helpers):
        _, raw = _read(directory / name, directory, issues, "sealed_helper_missing", json_value=False)
        _require(issues, "sealed_helper_hash_invalid", raw is not None and _hash(helpers.get(name)) and _sha(raw) == helpers[name])
    manifest, _ = _read(directory / stage / "implementation.json", directory, issues, "implementation_archive_missing")
    manifest = _object(manifest)
    _require(issues, "implementation_archive_invalid", manifest.get("schema_version") == "memory-probe-local-implementation-v1" and manifest.get("source_archive") == "implementation-source")
    for relative in ("experiment_orchestrator/memory_probe_codex_challenge_workflow.py", "execution/public_checker_challenges.py", "execution/test_first_host_witness.py", "implementations/execution/production_docker.py", *extra_modules):
        _, raw = _read(directory / stage / "implementation-source" / relative, directory, issues, "implementation_module_missing", json_value=False)
        _require(issues, "implementation_module_hash_invalid", raw is not None and _hash(_object(manifest.get("files")).get(relative)) and _sha(raw) == manifest["files"][relative])


def _configuration(request, plan, budget, variant, assignment, telemetry, directory, seal, api, issues):
    try:
        api.validate_workflow_config(request)
    except (TypeError, ValueError, KeyError, AttributeError):
        _require(issues, "finite_workflow_configuration_invalid", False)
    _require(issues, "explicit_workflow_configuration_invalid", request.get("agent_workflow") == api.workflow_selection() and request.get("native_client") == CLIENT_ID and request.get("profile_id") == PROFILE_ID)
    _require(issues, "request_plan_seal_invalid", seal.get("request_sha256") == _canonical(request) == _object(plan.get("notes")).get("request_sha256"))
    planned = _object(plan.get("budget"))
    model = _object(_object(budget.get("attempt_policy")).get("model"))
    _require(issues, "finite_budget_unproven", bool(budget) and all(_int(value, exact, exact) for value, exact in (
        (request.get("source_seconds"),900), (request.get("reader_seconds"),900), (request.get("idle_seconds"),800), (request.get("evaluation_seconds"),120), (request.get("source_attempts"),2),
        (budget.get("source_seconds"),900), (budget.get("reader_seconds"),900), (budget.get("diagnostic_no_progress_seconds"),800), (budget.get("evaluation_seconds"),120), (budget.get("source_max_attempts"),2), (budget.get("target_max_attempts"),1),
        (planned.get("reader_timeout_seconds"),900), (planned.get("source_timeout_seconds"),900), (planned.get("evaluation_timeout_seconds"),120), (planned.get("source_max_attempts"),2),
        (model.get("max_provider_requests_per_attempt"),100), (model.get("max_concurrent_provider_requests"),4))) and planned.get("agent_id") == "codex" and planned.get("reader_effort") == "medium")
    _require(issues, "none_memory_or_capture_invalid", assignment.get("arm") == "none" and assignment.get("role") in {"calibration", "target"} and not any(key in assignment for key in ("memory", "memory_control")) and variant.get("status") == "verified" and variant.get("mechanism_id") == "none" and variant.get("body_sha256") is None and plan.get("success_capture") is False and telemetry.get("source") is False and telemetry.get("success_capture") is False and telemetry.get("agent_policy") is None)
    binding, raw = _read(directory / "native-client.json", directory, issues, "native_client_binding_missing")
    binding = _object(binding)
    expected = {"client_id":CLIENT_ID,"profile_id":PROFILE_ID,"cli_version":"codex-cli 0.159.1","image_content_id":IMAGE,"platform":"linux/arm64","hook_support":"unsupported_unqualified","capture_support":"unsupported_unqualified","memory_support":"unsupported_unqualified","task_prompt_policy":"unchanged_original_solver_suffix","native_model_slot":"existing_trusted_gpt5.6_slot_to_exact_sol61_before_spawn"}
    _require(issues, "native_client_binding_invalid", binding == telemetry.get("native_client") == expected and raw is not None and _object(plan.get("notes")).get("native_client_sha256") == _sha(raw) and plan.get("image") == IMAGE and _hash(plan.get("base_gateway_profile_sha256")))


def _receipt(assignment, actual, telemetry, directory, stage, api, issues):
    path = directory / stage / "workflow-receipts" / (assignment["cell_id"] + ".json")
    configured = api.workflow_descriptor(api.workflow_selection())
    limit = api.MAX_WORKFLOW_RECEIPT_BYTES
    if not (_int(limit, 1048576, 1048576) and configured.get("max_workflow_receipt_bytes") == limit):
        _require(issues, "workflow_receipt_byte_budget_invalid", False)
        return {}
    value, raw = _read(path, directory, issues, "workflow_receipt_missing", limit=limit)
    value, metadata = _object(value), _object(telemetry.get("agent_workflow"))
    _require(issues, "workflow_receipt_metadata_invalid", set(metadata) == {"configured", "receipt_path", "receipt_sha256", "application_status", "observed_receipt"} and metadata.get("configured") == configured == value.get("workflow") and metadata.get("receipt_path") == str(path) and raw is not None and metadata.get("receipt_sha256") == _sha(raw) and metadata.get("observed_receipt") == value and metadata.get("application_status") == "completed")
    _require(issues, "workflow_receipt_identity_invalid", value.get("schema") == api.RECEIPT_SCHEMA and _text(actual.get("run_id")) and value.get("run_id") == actual.get("run_id") and value.get("scenario_id") == "memory-probe-v1-" + assignment["scenario_id"] + "-" + assignment["task_id"] and value.get("coding_task_id") == assignment["task_id"] and _int(value.get("task_position"),1,1) and _text(value.get("outer_session_id")) and value.get("outer_session_id") == telemetry.get("session_id") and _text(value.get("attempt_id")))
    _require(issues, "workflow_receipt_completion_unproven", _int(value.get("formal_phase_call_count"),1,1) and all(value.get(k) is True for k in ("completed","local_finalization_returned","host_public_results_forwarded")) and all(value.get(k) is False for k in ("author_output_forwarded","formal_feedback_forwarded","author_runtime_read_only_proven")) and all(value.get(k,False) is False for k in ("failed","finalization_failed","receipt_recording_failed")) and value.get("oracle_semantic_validity") == "unknown")
    return value


def _execution(assignment, actual, telemetry, receipt, plan, issues):
    phases = _objects(telemetry.get("phases"))
    _require(issues, "typed_phase_chain_invalid", len(phases) == 3 and [(p.get("stage"),p.get("result")) for p in phases] == [("diagnostic","CandidateCompleted"),("evaluation","LearningOperationCompleted"),("close","LearningOperationCompleted")] and all(_number(p.get("elapsed_seconds")) and 0 <= p["elapsed_seconds"] <= limit for p,limit in zip(phases,(900,120,120))))
    diagnostic = phases[0] if phases else {}
    wire = _object(diagnostic.get("gateway_runtime"))
    _require(issues, "actual_medium_wire_unproven", wire.get("status") == "observed" and wire.get("requested_model_id") == wire.get("resolved_model_id") == "gpt-6.1-sol" and wire.get("parameters") == PARAMETERS and wire.get("inference_parameter_capture_complete") is True and _int(wire.get("inference_request_count"),1,100) and _int(wire.get("model_request_count"),1,100) and wire.get("model_request_count") == wire.get("inference_request_count"))
    attempts = _objects(telemetry.get("attempts")); attempt = attempts[0] if len(attempts) == 1 else {}
    provenance = _object(telemetry.get("provenance")); semantic = _object(attempt.get("evaluation_semantic_commitment"))
    commitment = _object(_object(plan.get("task_commitments")).get(assignment["scenario_id"]+"/"+assignment["task_id"]))
    _require(issues, "fresh_evaluation_or_snapshot_unproven", len(attempts) == 1 and _text(attempt.get("evaluation_id")) and attempt.get("evaluation_reused") is False and attempt.get("infrastructure_failure") is False and _hash(attempt.get("candidate_snapshot_sha256")) and attempt.get("candidate_snapshot_sha256") == attempt.get("evaluated_snapshot_sha256") and attempt.get("attempt_id") == receipt.get("attempt_id") and attempt.get("agent_session_id") == receipt.get("outer_session_id") and attempt.get("requested_effort") == "medium" and all(type(attempt.get(k)) is bool for k in ("target_passed","regression_passed")) and attempt.get("target_passed") is actual.get("target_pass") and attempt.get("regression_passed") is actual.get("regression_pass"))
    _require(issues, "within_run_evaluation_context_unproven", set(semantic) == _SEMANTIC and _text(semantic.get("evaluator_id")) and all(_hash(semantic.get(k)) for k in _SEMANTIC-{"evaluator_id"}) and semantic == provenance.get("evaluation_semantic_commitment") and provenance.get("coding_task_id") == assignment["task_id"] and _text(provenance.get("source_revision")) and _hash(commitment.get("projection_sha256")) and _hash(commitment.get("catalog_sha256")) and provenance.get("scenario_content_sha256") == commitment.get("projection_sha256") and provenance.get("catalog_sha256") == commitment.get("catalog_sha256"))
    _require(issues, "cleanup_or_actual_identity_invalid", actual.get("status") == "completed" and actual.get("cleanup_proven") is True and telemetry.get("cleanup_proven") is True and telemetry.get("exception_type") is None and not telemetry.get("exception_frames") and telemetry.get("infrastructure_failure") is not True and provenance.get("agent_image") == IMAGE and actual.get("memory_file") is None and actual.get("memory_content_sha256") is None and actual.get("exposed") is False)
    return _object(diagnostic.get("workflow_shared_phase")), wire


def _shared(shared, receipt, wire, issues):
    _require(issues, "shared_phase_identity_invalid", shared.get("schema") == "rsi-memory-v1.public-checker-shared-phase-evidence/v1" and shared.get("status") == "observed" and shared.get("attempt_id") == receipt.get("attempt_id") and shared.get("grant_id") == str(receipt.get("attempt_id"))+":grant" and shared.get("outer_session_id") == receipt.get("outer_session_id") and shared.get("coding_task_id") == receipt.get("coding_task_id") and shared.get("provider") == "codex" and _hash(shared.get("model_runtime_observation_content_sha256")) and shared.get("model_runtime_observation_content_sha256") == wire.get("content_sha256"))
    start, end, deadline = (shared.get(k) for k in ("agent_started_monotonic","agent_ended_monotonic","agent_deadline_monotonic"))
    _require(issues, "single_900_grant_unproven", all(_number(x) for x in (start,end,deadline)) and start <= end <= deadline and abs(deadline-start-900) <= .000001 and _int(shared.get("resolved_agent_phase_timeout_seconds"),900,900) and shared.get("grant_state_transitions") == ["active","revoking","revoked"] and all(shared.get(k) is True for k in ("grant_revoked","streams_drained","environment_quiescent","usage_observed","transcript_segment_sealed","usage_segment_sealed","gateway_policy_compliant","model_usage_segment_sealed","oauth_usage_segment_sealed","agent_process_streams_drained","model_gateway_streams_drained","oauth_gateway_streams_drained")) and all(_int(shared.get(k),0,0) for k in ("active_request_count_at_seal","gateway_active_request_count_at_seal","process_active_count_at_seal","model_active_request_count_at_seal","oauth_active_request_count_at_seal")) and shared.get("raw_provider_output_persisted") is False and _int(shared.get("max_provider_requests_per_attempt"),100,100) and _int(shared.get("max_concurrent_provider_requests"),4,4) and _int(shared.get("model_request_count"),1,100) and shared.get("model_request_count") == wire.get("model_request_count") and _int(shared.get("native_processes"),2,2) and _int(shared.get("host_batch_processes"),2,2))
    rows = _objects(shared.get("transcripts"))
    _require(issues, "actual_four_process_chain_invalid", len(rows) == 4)
    for i,row in enumerate(rows):
        _require(issues, "actual_four_process_chain_invalid", i < 4 and _int(row.get("sequence_number"),i+1,i+1) and row.get("process_kind") == ("native" if i%2 == 0 else "host_public_checker") and _int(row.get("exit_code"),0,0) and row.get("lifecycle_proven") is True and all(_number(row.get(k)) for k in ("started_monotonic","ended_monotonic")) and _number(start) and _number(end) and start <= row["started_monotonic"] <= row["ended_monotonic"] <= end and all(_hash(row.get(k)) for k in ("arguments_sha256","stdout_sha256","stderr_sha256")) and all(_int(row.get(k)) for k in ("stdout_bytes","stderr_bytes")))
    _require(issues, "process_order_or_deadline_invalid", len(rows) == 4 and all(_number(a.get("ended_monotonic")) and _number(b.get("started_monotonic")) and a["ended_monotonic"] <= b["started_monotonic"] for a,b in zip(rows,rows[1:])))
    return rows


def _host_stream(payload):
    raw = {key:value for key,value in payload.items() if key not in _PORT_FIELDS}
    raw["runner_source_sha256"] = None
    raw["registered_test_paths_unchanged"] = None
    return _bytes(payload["precommit"]) + b"\n" + _bytes(raw) + b"\n"


def _host_batch(payload, diagnostic, row, receipt, shared, index, host, issues):
    try:
        host.validate_public_checker_receipt(payload)
        typed = host.PublicCheckerChallengeResult(payload)
    except (ValueError,TypeError,KeyError,AttributeError):
        _require(issues, "host_typed_batch_invalid", False)
        return None
    stage = "baseline" if index == 0 else "final"
    req = _object(payload.get("request"))
    diagnostic_request = {key:req.get(key) for key in ("run_id","attempt_id","stage","checker_sha256","expected_manifest_sha256","spec_sha256")}
    _require(issues, "host_independent_diagnostics_join_invalid", set(diagnostic) == {"request","receipt"} and diagnostic.get("receipt") == payload and diagnostic.get("request") == diagnostic_request)
    _require(issues, "host_request_or_grant_identity_invalid", req.get("run_id") == receipt.get("run_id") and req.get("attempt_id") == receipt.get("attempt_id") and req.get("stage") == stage and payload.get("grant_id") == shared.get("grant_id") and payload.get("grant_reactivated") is False and payload.get("native_process") is False and _int(payload.get("model_requests_added_by_host"),0,0) and payload.get("host_phase_deadline_monotonic") == shared.get("agent_deadline_monotonic") and _int(payload.get("host_process_sequence_number"),2+2*index,2+2*index) and row.get("stage") == stage and row.get("host_run_id") == req.get("run_id") and row.get("checker_sha256") == req.get("checker_sha256") and row.get("host_spec_sha256") == req.get("spec_sha256") and row.get("expected_manifest_sha256") == req.get("expected_manifest_sha256"))
    arguments = host.build_public_checker_process_arguments(host.PublicCheckerChallengeRequest(**diagnostic_request), remaining_seconds=req["remaining_seconds"])
    stdout = _host_stream(payload)
    _require(issues, "host_actual_argv_or_full_stream_unproven", payload.get("host_process_argv_sha256") == row.get("arguments_sha256") == _canonical(list(arguments)) and row.get("host_request_sha256") == payload.get("request_sha256") == _sha(arguments[-1]) and payload.get("host_process_stdout_sha256") == row.get("stdout_sha256") == _sha(stdout) and row.get("stdout_bytes") == len(stdout) and payload.get("host_process_stderr_sha256") == row.get("stderr_sha256") and payload.get("host_process_started_monotonic") == row.get("started_monotonic") and payload.get("host_process_ended_monotonic") == row.get("ended_monotonic"))
    output = _object(payload.get("host_process_output_evidence"))
    _require(issues, "host_outer_output_lifecycle_unproven", _int(output.get("output_limit_bytes"),1) and output.get("output_limit_exceeded") is False and output.get("termination_requested") is False and all(output.get(k) is True for k in ("process_reaped","streams_drained","process_group_quiescent")))
    for stream in ("stdout","stderr"):
        capture = _object(output.get(stream))
        _require(issues, "host_outer_output_lifecycle_unproven", capture.get("truncated") is False and _int(capture.get("observed_bytes")) and capture.get("observed_bytes") == capture.get("captured_bytes") == row.get(stream+"_bytes") and capture.get("observed_sha256") == row.get(stream+"_sha256"))
    precommit = _object(payload.get("precommit")); results = _objects(payload.get("results"))
    started,ended,deadline = (payload.get(k) for k in ("started_monotonic","ended_monotonic","runner_deadline_monotonic"))
    _require(issues, "host_precommit_or_runner_budget_invalid", payload.get("runner_clock_scope") == "container_monotonic; outer process is bounded by the original host lease deadline" and all(_number(x) for x in (started,ended,deadline,precommit.get("committed_monotonic"))) and started <= precommit["committed_monotonic"] <= ended <= deadline and abs(deadline-started-req["remaining_seconds"]) <= .000001 and payload.get("workspace_unchanged") is True and payload.get("registered_test_paths_batch_unchanged") is True)
    prior_end = precommit.get("committed_monotonic")
    variants = _object(payload.get("variant_manifest")).get("variants",[])
    source_hashes = [req.get("checker_sha256")] + [v.get("source_sha256") for v in _objects(variants)]
    for ordinal,result in enumerate(results):
        times = [result.get("started_monotonic"),result.get("ended_monotonic")]
        skipped = result.get("classification") == "not_run_deadline"
        known_unstarted = (skipped and result.get("sandbox_argv_sha256") is None
            and result.get("exit_code") is result.get("exception_type") is result.get("system_exit_code") is None
            and result.get("timed_out") is False and result.get("timeout_seconds") == 0
            and all(result.get(k) is False for k in ("process_reaped","streams_drained","process_group_quiescent"))
            and times[0] == times[1] and all(result.get(k) == "" and _int(result.get(k+"_bytes"),0,0)
                and result.get(k+"_sha256") == _sha(b"") and result.get(k+"_truncated") is False for k in ("stdout","stderr")))
        known_executed = (not skipped and _hash(result.get("sandbox_argv_sha256"))
            and all(result.get(k) is True for k in ("process_reaped","streams_drained","process_group_quiescent"))
            and _number(result.get("timeout_seconds")) and 0 < result["timeout_seconds"] <= 5)
        _require(issues, "host_child_execution_unproven", ordinal < len(source_hashes)
            and result.get("source_sha256") == source_hashes[ordinal] and all(_number(t) for t in times)
            and _number(prior_end) and _number(ended) and prior_end <= times[0] <= times[1] <= ended
            and (known_unstarted or known_executed))
        prior_end = result.get("ended_monotonic")
        for stream in ("stdout","stderr"):
            data = result.get(stream)
            _require(issues, "host_child_stream_commitment_invalid", type(data) is str and _int(result.get(stream+"_bytes")) and type(result.get(stream+"_truncated")) is bool and _hash(result.get(stream+"_sha256")) and result.get(stream+"_truncated") is (result.get(stream+"_bytes") > 2048) and (result.get(stream+"_bytes") != 0 or data == "" and result.get(stream+"_sha256") == _sha(b"")))
    _require(issues, "host_actual_child_count_invalid", _int(payload.get("registered_check_count"),len(results),len(results))
        and _int(payload.get("sandbox_child_process_count"),sum(row.get("sandbox_argv_sha256") is not None for row in results),sum(row.get("sandbox_argv_sha256") is not None for row in results)))
    return typed


def _inputs(receipt, diagnostics, rows, api, host_batches, issues, *, additional_prefix_bytes=0):
    stages, processes = _objects(receipt.get("stages")), _objects(diagnostics.get("processes"))
    _require(issues, "two_native_children_unproven", len(stages) == len(processes) == 2 and diagnostics.get("recording_failed") is False and diagnostics.get("schema") == "rsi-memory-v1.transport-diagnostics/v1")
    base = api.baseline_descriptor()
    _require(issues, "common_baseline_unproven", receipt.get("baseline_descriptor") == base and _hash(receipt.get("original_input_sha256")) and _hash(receipt.get("baseline_input_sha256")) and _int(receipt.get("original_input_bytes"),1) and _int(receipt.get("baseline_input_bytes"),1) and _int(additional_prefix_bytes) and receipt["baseline_input_bytes"] == receipt["original_input_bytes"] + base["base_suffix_bytes"] + additional_prefix_bytes)
    context = ""
    if host_batches and host_batches[0] is not None:
        report = host_batches[0].public_report
        context = api.HOST_CONTEXT_PREFIX + report + api.HOST_CONTEXT_SUFFIX
        expected = {"schema":"rsi-memory-v1.host-public-check-context/v1","report_sha256":_sha(report),"report_bytes":len(report.encode()),"frame_sha256":_sha(api.HOST_CONTEXT_PREFIX+api.HOST_CONTEXT_SUFFIX),"context_sha256":_sha(context),"context_bytes":len(context.encode()),"source":"baseline_host_batch","formal_feedback":False,"oracle":False}
        _require(issues, "actual_host_feedback_input_join_invalid", receipt.get("baseline_host_context") == expected and 0 < len(report.encode()) <= api.MAX_HOST_REPORT_BYTES)
    else:
        _require(issues, "actual_host_feedback_input_join_invalid", False)
    children,threads = [],[]
    for index,(stage,process) in enumerate(zip(stages,processes)):
        pairing,native = _object(stage.get("input_pairing")),_object(stage.get("native_process"))
        role = "test_author" if index == 0 else "implementation"
        suffix = api.AUTHOR_SUFFIX if index == 0 else api.IMPLEMENTER_SUFFIX+context
        row = rows[2*index] if len(rows) > 2*index else {}
        children.append(pairing.get("child_session_id")); threads.append(native.get("native_thread_sha256"))
        _require(issues, "paired_native_input_invalid", stage.get("role") == pairing.get("role") == role and stage.get("typed_completed") is True and _text(pairing.get("child_session_id")) and pairing.get("child_session_id") != receipt.get("outer_session_id") and pairing.get("attempt_id") == receipt.get("attempt_id") and pairing.get("baseline_input_sha256") == receipt.get("baseline_input_sha256") and pairing.get("baseline_input_bytes") == receipt.get("baseline_input_bytes") and pairing.get("suffix_sha256") == _sha(suffix) and pairing.get("suffix_bytes") == len(suffix.encode()) and _hash(pairing.get("session_start_input_sha256")) and pairing.get("session_start_input_sha256") == pairing.get("initial_phase_input_sha256") == native.get("input_sha256") == row.get("input_sha256") and _int(pairing.get("session_start_input_bytes"),1,api.MAX_NATIVE_INPUT_BYTES) and pairing.get("session_start_input_bytes") == pairing.get("initial_phase_input_bytes") == native.get("input_bytes") == row.get("input_bytes") == receipt.get("baseline_input_bytes",0)+len(suffix.encode()) and _int(pairing.get("append_count"),1,1) and _int(pairing.get("phase_call_count"),1,1) and all(pairing.get(k) is True for k in ("prefix_preserved","initial_phase_request_observed","paired_input_hashes_match","delegate_result_returned","local_finalization_returned")))
        _require(issues, "actual_native_argument_unproven", process.get("status") == "returned" and _int(process.get("exit_code"),0,0) and process.get("codex_public_native_argument") == {"schema":"rsi-memory-v1.codex-public-native-argument/v1","scope":"public_native_argument_not_provider_wire_prompt","input_sha256":pairing.get("session_start_input_sha256"),"input_bytes":pairing.get("session_start_input_bytes")} and process.get("stdout_bytes") == row.get("stdout_bytes") and process.get("stderr_bytes") == row.get("stderr_bytes"))
        events = _object(process.get("event_counts"))
        _require(issues, "native_completion_or_freshness_unproven", _int(native.get("process_ordinal"),index+1,index+1) and native.get("transport_returned") is True and _int(native.get("exit_code"),0,0) and _hash(native.get("native_thread_sha256")) and native.get("completion_events") == {"thread.started":1,"turn.completed":1,"turn.failed":0,"error":0} and all(_int(events.get(k,0),v,v) for k,v in (("thread.started",1),("turn.completed",1),("turn.failed",0),("error",0))) and all(native.get(k,False) is False for k in ("transport_failed","untyped_result","native_observation_failed")))
    _require(issues, "native_completion_or_freshness_unproven", len(children) == len(threads) == 2 and len(set(children)) == len(set(threads)) == 2)
    return children,threads


def _endpoints(receipt, shared, rows, configured, batches, issues):
    endpoints = _objects(receipt.get("host_endpoints"))
    spec = configured["host_witness_spec"]
    spec_sha = _sha(json.dumps(spec,sort_keys=True,separators=(",",":"),ensure_ascii=True,allow_nan=False))
    _require(issues,"host_endpoint_preservation_unproven",len(endpoints)==3)
    start,end,deadline = (shared.get(k) for k in ("agent_started_monotonic","agent_ended_monotonic","agent_deadline_monotonic"))
    fields={"schema","spec_sha256","scope","attempt_id","stage","deadline_monotonic","started_monotonic","ended_monotonic","manifest_sha256","entry_count","file_count","total_file_bytes","checker_sha256","checker_bytes","checker_mode","baseline_checker_absent","author_only_checker_added","final_checker_matches_author"}
    for index,endpoint in enumerate(endpoints):
        _require(issues,"host_endpoint_preservation_unproven",index<3 and set(endpoint)==fields and endpoint.get("schema")=="rsi-memory-v1.test-first-host-witness-summary/v1" and endpoint.get("spec_sha256")==spec_sha and endpoint.get("scope")==spec["scope"] and endpoint.get("attempt_id")==receipt.get("attempt_id") and endpoint.get("stage")==("baseline","after_author","final")[index] and endpoint.get("deadline_monotonic")==deadline and all(_number(x) for x in (start,end,endpoint.get("started_monotonic"),endpoint.get("ended_monotonic"))) and start<=endpoint["started_monotonic"]<=endpoint["ended_monotonic"]<=end and _hash(endpoint.get("manifest_sha256")) and endpoint.get("baseline_checker_absent") is True and _int(endpoint.get("entry_count"),0,spec["max_entries"]) and _int(endpoint.get("file_count"),0,endpoint.get("entry_count",0)) and _int(endpoint.get("total_file_bytes"),0,spec["max_total_file_bytes"]))
        if index==0:
            _require(issues,"host_endpoint_preservation_unproven",all(endpoint.get(k) is None for k in ("checker_sha256","checker_bytes","checker_mode","author_only_checker_added","final_checker_matches_author")))
        else:
            _require(issues,"host_endpoint_preservation_unproven",_hash(endpoint.get("checker_sha256")) and _int(endpoint.get("checker_bytes"),1,spec["max_checker_bytes"]) and _int(endpoint.get("checker_mode"),0,0o7777) and endpoint.get("author_only_checker_added") is True and endpoint.get("final_checker_matches_author") is (True if index==2 else None))
    if len(endpoints)==3 and len(rows)==4 and len(batches)==2:
        baseline,author,final=endpoints
        _require(issues,"host_endpoint_preservation_unproven",author["entry_count"]==baseline["entry_count"]+1 and author["file_count"]==baseline["file_count"]+1 and author["total_file_bytes"]==baseline["total_file_bytes"]+author["checker_bytes"] and all(author[k]==final[k] for k in ("checker_sha256","checker_bytes","checker_mode")))
        _require(issues,"endpoint_host_execution_join_invalid",all(_object(b.get("request")).get("checker_sha256")==author.get("checker_sha256")==final.get("checker_sha256") and _object(b.get("variant_manifest")).get("checker_bytes")==author.get("checker_bytes") for b in batches) and baseline["ended_monotonic"]<=rows[0]["started_monotonic"] and rows[0]["ended_monotonic"]<=author["started_monotonic"]<=author["ended_monotonic"]<=rows[1]["started_monotonic"] and rows[1]["ended_monotonic"]<=rows[2]["started_monotonic"]<=rows[2]["ended_monotonic"]<=final["started_monotonic"]<=final["ended_monotonic"]<=rows[3]["started_monotonic"])


def _verify_public_challenge_chain(*, assignment, actual, telemetry, directory, root, seal, variant, api, workflow_id, request=None, plan=None, verified_budget=None, initial_issues=(), additional_prefix_bytes=0, input_verifier=None, extra_helpers=(), extra_modules=(), host_api=None):
    """Return explicit unproven issues; never turn absent observations into zero.

    The caller first validates its strict NONE variant and sealed policy. This
    helper adds the finite workflow's actual native/host/feedback chain only.
    A verified proof can retain false formal quality or mechanical eligibility.
    """
    issues=list(initial_issues)
    result={"schema":SCHEMA,"workflow_id":workflow_id,"status":"unproven","evidence_issues":issues,"mechanism_eligible":None,"eligibility_reasons":["unobserved"],"checker_semantic_validity":"unknown","mutation_semantic_validity":"unknown","model_application":"unknown","author_runtime_readonly":"unknown_endpoint_observation_only","target_pass":_object(actual).get("target_pass"),"regression_pass":_object(actual).get("regression_pass")}
    assignment,actual,telemetry,seal,variant,request,plan,budget = map(_object,(assignment,actual,telemetry,seal,variant,request,plan,verified_budget))
    try:
        directory,root = Path(directory),Path(root)
        if not directory.resolve().is_relative_to(root.resolve()):
            issues.append("stage_directory_unsafe"); return result
        stage,cell = request.get("stage"),assignment.get("cell_id")
        if not all(type(v) is str and _COMPONENT.fullmatch(v) for v in (stage,cell,assignment.get("scenario_id"),assignment.get("task_id"))):
            issues.append("stage_or_assignment_identity_invalid"); return result
        if host_api is None:
            from agent_memory_lab.execution import public_checker_challenges as host
        else:
            host=host_api
        _configuration(request,plan,budget,variant,assignment,telemetry,directory,seal,api,issues)
        _archives(directory,stage,seal,issues,extra_helpers=extra_helpers,extra_modules=extra_modules)
        receipt=_receipt(assignment,actual,telemetry,directory,stage,api,issues)
        shared,wire=_execution(assignment,actual,telemetry,receipt,plan,issues)
        rows=_shared(shared,receipt,wire,issues)
        diagnostics,_=_read(directory/stage/"diagnostics"/(cell+".json"),directory,issues,"transport_diagnostics_missing")
        diagnostics=_object(diagnostics)
        batches,observations=_objects(receipt.get("host_batches")),_objects(diagnostics.get("public_checker_batches"))
        _require(issues,"two_host_batches_unproven",len(batches)==len(observations)==2)
        typed=[]
        for index,(batch,observation) in enumerate(zip(batches,observations)):
            typed.append(_host_batch(batch,observation,rows[1+index*2] if len(rows)>1+index*2 else {},receipt,shared,index,host,issues))
        if len(batches)==2:
            _require(issues,"host_final_manifest_or_registered_tests_changed",_object(batches[1].get("request")).get("expected_manifest_sha256")==batches[0].get("variant_manifest_sha256")==batches[1].get("variant_manifest_sha256") and batches[0].get("variant_manifest")==batches[1].get("variant_manifest") and batches[0].get("registered_test_paths_unchanged") is True and batches[1].get("registered_test_paths_unchanged") is (batches[0].get("registered_test_paths_manifest_sha256")==batches[1].get("registered_test_paths_manifest_sha256")))
        children,threads=_inputs(receipt,diagnostics,rows,api,typed,issues,additional_prefix_bytes=additional_prefix_bytes)
        if input_verifier is not None:
            result["workflow_context_observation"]=input_verifier(receipt=receipt,diagnostics=diagnostics,rows=rows,host_batches=typed,issues=issues)
        _endpoints(receipt,shared,rows,api.workflow_descriptor(api.workflow_selection()),batches,issues)
        eligible = len(typed)==2 and all(value is not None and value.mechanism_eligible is True for value in typed)
        reasons=[] if eligible else ["host_mechanical_coverage_or_preservation_not_met"]
        _require(issues,"mechanism_eligibility_selfreport_differs",receipt.get("mechanism_eligible") is eligible and receipt.get("eligibility_reasons")==reasons)
        result.update(run_id=receipt.get("run_id"),attempt_id=receipt.get("attempt_id"),outer_session_id=receipt.get("outer_session_id"),child_session_ids=children,native_thread_sha256s=threads,shared_grant_id=shared.get("grant_id"),resolved_agent_phase_timeout_seconds=shared.get("resolved_agent_phase_timeout_seconds"),actual_model_id=wire.get("resolved_model_id"),actual_parameters=wire.get("parameters"),native_process_count=len(_objects(diagnostics.get("processes"))),host_batch_count=len(batches),actual_phase_process_count=len(rows),host_runner_sha256=host.PUBLIC_CHECKER_RUNNER_SHA256,host_spec_sha256=host.PUBLIC_CHECKER_CHALLENGE_SPEC_SHA256,host_stdout_sha256s=[b.get("host_process_stdout_sha256") for b in batches],variant_manifest_sha256=batches[0].get("variant_manifest_sha256") if batches else None,generated_variant_count=len(_objects(_object(batches[0].get("variant_manifest")).get("variants"))) if batches else None,baseline_original_classification=_object(_objects(batches[0].get("results"))[0]).get("classification") if batches and _objects(batches[0].get("results")) else None,final_original_classification=_object(_objects(batches[-1].get("results"))[0]).get("classification") if batches and _objects(batches[-1].get("results")) else None,reported_mechanism_eligible=receipt.get("mechanism_eligible"),registered_check_counts=[b.get("registered_check_count") for b in batches],sandbox_child_process_counts=[b.get("sandbox_child_process_count") for b in batches],unstarted_check_counts=[sum(r.get("classification")=="not_run_deadline" for r in _objects(b.get("results"))) for b in batches],baseline_host_context_sha256=_object(receipt.get("baseline_host_context")).get("context_sha256"))
        if not issues:
            result.update(status="verified",mechanism_eligible=eligible,eligibility_reasons=reasons,protocol_violations=(["registered_test_paths_changed"] if len(batches)==2 and batches[1].get("registered_test_paths_unchanged") is False else []))
    except (OSError,ValueError,TypeError,KeyError,AttributeError,IndexError,UnicodeError,OverflowError,RecursionError):
        _require(issues,"malformed_public_evidence",False)
    return result



def verify_public_challenge_chain(*, assignment, actual, telemetry, directory, root, seal, variant, request=None, plan=None, verified_budget=None):
    """The original public entry remains bound to its exact original workflow.

    The private kernel also serves separately admitted compositions; callers
    cannot select an API, alter input geometry or bypass the old public entry.
    """
    from agent_memory_lab.experiment_orchestrator import memory_probe_codex_challenge_workflow as api
    return _verify_public_challenge_chain(assignment=assignment,actual=actual,telemetry=telemetry,
        directory=directory,root=root,seal=seal,variant=variant,request=request,plan=plan,
        verified_budget=verified_budget,api=api,workflow_id=WORKFLOW_ID)
