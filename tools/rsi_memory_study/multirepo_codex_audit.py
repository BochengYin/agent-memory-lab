"""Independent Codex MEDIUM SDK/effective/thread/wire and causal-v2 audits.

Only provider-agnostic verdict, coverage and typed capture-stop helpers are
shared. Codex native observations use their own exact schemas and four actual
wire parameters. This module never runs an evaluator, CLI or image admission.
"""
from pathlib import Path
from agent_memory_lab.experiment_orchestrator.memory_probe_medium_sequence_limits import MAX_PROVIDER_REQUESTS
from tools.rsi_memory_study.sequence_audit import (
    SEMANTIC, _sha, _canonical, _hash, _int, _number, _uuid, _read,
)
from tools.rsi_memory_study.multirepo_audit import _registered_cover, _capture_budget_stop, _verdict

ROOT = Path(__file__).resolve().parents[2]
SCHEMA = "rsi-memory-v1.codex-multirepo-sequence-cell-proof/v1"
PARAMETERS = {"parallel_tool_calls": False, "reasoning_context": "all_turns", "reasoning_effort": "medium", "verbosity": "low"}


def _binding(seal, spec):
    from tools.rsi_memory_study.codex_multirepo_images import read_image_binding, validate_image_binding
    metadata = seal["config"]["codex_image_binding"]
    binding = read_image_binding(ROOT / metadata["solver_lock_path"], data_root=ROOT)
    validate_image_binding(binding, repo_spec=spec, require_qualified=True)
    if binding.metadata() != metadata: raise ValueError("exact qualified Codex image binding changed")
    return binding


def _wire(value, minimum=1):
    return (type(value) is dict and value.get("status") == "observed"
        and value.get("requested_model_id") == value.get("resolved_model_id") == "gpt-6.1-sol"
        and _canonical(value.get("parameters")) == _canonical(PARAMETERS)
        and value.get("inference_parameter_capture_complete") is True
        and _int(value.get("inference_request_count"), minimum, MAX_PROVIDER_REQUESTS)
        and value.get("model_request_count") == value.get("inference_request_count")
        and _hash(value.get("content_sha256")))


def _native(value, *, capture=False):
    from agent_memory_lab.experiment_orchestrator import memory_probe_codex_medium_sequence_workflow as flow
    fields = {"schema", "status", "scope", "native_thread_sha256", "first_exec", "resume", "input_sha256", "input_bytes",
        "stream_sha256", "stream_bytes", "completion_events", "assistant_message_count", "result_input_tokens",
        "result_cached_input_tokens", "result_output_tokens"}
    schema = flow.CAPTURE_OBSERVATION_SCHEMA if capture else flow.NATIVE_OBSERVATION_SCHEMA
    return (type(value) is dict and set(value) == fields and value.get("schema") == schema and value.get("status") == "observed"
        and value.get("scope") == "native_cli_thread_usage_not_provider_prompt_or_semantic_checks"
        and value.get("first_exec") is (not capture) and value.get("resume") is capture
        and all(_hash(value.get(key)) for key in ("native_thread_sha256", "input_sha256", "stream_sha256"))
        and _int(value.get("input_bytes"), 1, 128000) and _int(value.get("stream_bytes"), 1, 16777216)
        and _canonical(value.get("completion_events")) == _canonical({"thread.started": 1, "turn.completed": 1, "turn.failed": 0, "error": 0})
        and _int(value.get("assistant_message_count"), 1, 20000)
        and all(_int(value.get(key), 0, 10**12) for key in ("result_input_tokens", "result_cached_input_tokens"))
        and _int(value.get("result_output_tokens"), 1, 10**12))


def _argument(value, *, layer, text_hash, text_bytes, capture=False):
    return (type(value) is dict and set(value) == {"schema", "scope", "layer", "input_sha256", "input_bytes", "argv_sha256", "first_exec", "resume"}
        and value.get("schema") == "rsi-memory-v1.codex-medium-sequence-native-argument/v1"
        and value.get("scope") == "native_argument_hash_not_provider_wire_prompt" and value.get("layer") == layer
        and value.get("input_sha256") == text_hash and _int(value.get("input_bytes"), 1, 128000) and value.get("input_bytes") == text_bytes and _hash(value.get("argv_sha256"))
        and value.get("first_exec") is (not capture) and value.get("resume") is capture)


def _role_argument_hashes(sdk, effective, text):
    from agent_memory_lab.experiment_orchestrator.memory_probe_codex_medium_sequence_profile import SDK_PREFIX, expected_effective_arguments
    return (sdk.get("argv_sha256") == _canonical([*SDK_PREFIX, "--", text])
        and effective.get("argv_sha256") == _canonical(list(expected_effective_arguments(text))))


def _capture_outer90(phase, capture, telemetry):
    value = phase.get("capture_operation_timing", {})
    fields = {"schema", "status", "phase", "capture_id", "source_attempt_id", "source_feedback_id", "agent_session_id",
        "clock_domain_id", "started_monotonic", "completed_monotonic", "deadline_monotonic", "absolute_timeout_seconds", "scope"}
    attempts = telemetry.get("attempts", [])
    attempt = attempts[0] if len(attempts) == 1 else {}
    start, complete, deadline = (value.get(key) for key in ("started_monotonic", "completed_monotonic", "deadline_monotonic"))
    return (set(value) == fields and value.get("schema") == "rsi-memory-v1.codex-medium-sequence-capture-operation/v1"
        and value.get("status") == "observed" and value.get("phase") == "capture"
        and value.get("scope") == "typed_outer_supervisor90; transport_attempt_policy_ceiling_reported_separately"
        and value.get("clock_domain_id") == "learning-operation-supervisor-monotonic"
        and value.get("capture_id") == capture.get("capture_id") and value.get("agent_session_id") == telemetry.get("session_id")
        and value.get("source_attempt_id") == attempt.get("attempt_id")
        and value.get("source_feedback_id") == "validated-success:" + attempt.get("evaluation_id", "")
        and _int(value.get("absolute_timeout_seconds"), 90, 90) and all(_number(v) for v in (start, complete, deadline))
        and start <= complete < deadline and abs(deadline-start-90) < 1e-6)


def _capture_projection(phase, sdk_native, capture, telemetry, row):
    value = phase.get("codex_medium_sequence_capture_phase", {})
    if not _capture_outer90(phase, capture, telemetry): return False
    outer = phase["capture_operation_timing"]
    records = value.get("transcripts", [])
    if len(records) != 1: return False
    record = records[0]; wire = phase.get("gateway_runtime", {})
    start, end, deadline = (value.get(key) for key in ("agent_started_monotonic", "agent_ended_monotonic", "agent_deadline_monotonic"))
    flags = ("grant_revoked", "streams_drained", "environment_quiescent", "usage_observed", "transcript_segment_sealed",
        "usage_segment_sealed", "gateway_policy_compliant", "model_usage_segment_sealed", "oauth_usage_segment_sealed",
        "agent_process_streams_drained", "model_gateway_streams_drained", "oauth_gateway_streams_drained")
    zeros = ("active_request_count_at_seal", "gateway_active_request_count_at_seal", "process_active_count_at_seal",
        "model_active_request_count_at_seal", "oauth_active_request_count_at_seal")
    return (value.get("schema") == "rsi-memory-v1.codex-medium-sequence-capture-phase/v1" and value.get("status") == "observed"
        and value.get("workflow_id") == "codex-medium-multirepo-sequence-v1" and value.get("provider") == "codex"
        and value.get("attempt_id") == capture.get("capture_id") and value.get("grant_id") == capture.get("capture_id") + ":grant"
        and value.get("outer_session_id") == telemetry.get("session_id") and value.get("coding_task_id") == row["task_id"]
        and _int(value.get("resolved_agent_phase_timeout_seconds"), 900, 900) and all(_number(v) for v in (start, end, deadline))
        and start <= end <= deadline and abs(deadline-start-900) < 1e-6
        and outer["started_monotonic"] <= start <= end <= outer["completed_monotonic"]
        and _int(value.get("capture_supervisor_absolute_timeout_seconds"), 90, 90)
        and value.get("capture_transport_ceiling_scope") == "original900_attempt_policy; hard90_from_typed_supervisor"
        and all(_number(value.get(key)) for key in ("close_started_monotonic", "close_deadline_monotonic", "close_ended_monotonic"))
        and outer["started_monotonic"] <= value["close_started_monotonic"] <= value["close_ended_monotonic"] <= outer["completed_monotonic"]
        and value["close_ended_monotonic"] <= value["close_deadline_monotonic"]
        and all(value.get(k) is True for k in flags) and all(_int(value.get(k), 0, 0) for k in zeros)
        and value.get("grant_state_transitions") == ["active", "revoking", "revoked"]
        and value.get("raw_provider_output_persisted") is False
        and value.get("max_provider_requests_per_attempt") == MAX_PROVIDER_REQUESTS and value.get("max_concurrent_provider_requests") == 4
        and value.get("model_runtime_observation_content_sha256") == wire.get("content_sha256")
        and value.get("model_request_count") == wire.get("model_request_count")
        and record.get("codex_medium_sequence_capture_native") == sdk_native
        and _argument(record.get("native_argument"), layer="effective", text_hash=sdk_native["input_sha256"], text_bytes=sdk_native["input_bytes"], capture=True)
        and record.get("input_sha256") == sdk_native["input_sha256"] and record.get("input_bytes") == sdk_native["input_bytes"]
        and record.get("stdout_sha256") == sdk_native["stream_sha256"] and record.get("stdout_bytes") == sdk_native["stream_bytes"]
        and record.get("sequence_number") == 1 and record.get("exit_code") == 0 and record.get("lifecycle_proven") is True
        and all(_number(record.get(key)) for key in ("started_monotonic", "ended_monotonic", "remaining_parent_seconds_at_start"))
        and start <= record["started_monotonic"] <= record["ended_monotonic"] <= end
        and abs(record["remaining_parent_seconds_at_start"]-(deadline-record["started_monotonic"])) < 1e-6)


def _frozen_checks(output, spec):
    """Verify the full dynamic source set and its ordinary-file archive."""
    from tools.rsi_memory_study.multirepo_inventory import verify_repo_files
    seal, _ = _read(output / "sequence-seal.json", output)
    config = seal.get("config", {})
    from tools.rsi_memory_study.codex_continuation_v4 import checkpoint_for_config
    checkpoint = checkpoint_for_config(config, spec)
    pins = seal.get("source_pins", {})
    expected, expected_raw = _read(output / "expected-task-semantics.json", output)
    paths = sorted((*ROOT.joinpath("src").rglob("*.py"),
                    *ROOT.joinpath("tools/rsi_memory_study").glob("*.py")))
    current = {str(p.relative_to(ROOT)) for p in paths if not p.is_symlink()}
    checks = {"frozen_config_and_full_task_cover": seal.get("config_sha256") == _canonical(config)
              and config.get("repo_spec") == spec.metadata()
              and (_registered_cover(config.get("assignments"), spec) if checkpoint is None
                   else config.get("assignments") == checkpoint.document["assignments"]),
              "public_inventory_exact": seal.get("inventory") == verify_repo_files(spec),
              "complete_frozen_task_semantics": seal.get("expected_task_semantics_sha256") == _sha(expected_raw)
              and set(expected) == {spec.scenario_id + "/" + task for task in
                  (spec.task_ids if checkpoint is None else {r["task_id"] for r in checkpoint.document["assignments"]})}
              and all(type(value.get("source_revision")) is str and bool(value["source_revision"])
                      and set(value.get("fixed_evaluation", {})) == SEMANTIC - {"evaluation_request_context_sha256"}
                      for value in expected.values()),
              "complete_source_inventory": type(pins) is dict and bool(pins) and set(pins) == current
              and seal.get("source_pins_sha256") == _canonical(pins)}
    unchanged = True
    for relative, digest in pins.items():
        try:
            _, raw = _read(ROOT / relative, ROOT, text=True, limit=67108864)
            _, archived = _read(output / "source-archive" / relative, output, text=True, limit=67108864)
            unchanged = unchanged and _hash(digest) and _sha(raw) == digest == _sha(archived)
        except (OSError, ValueError, UnicodeError):
            unchanged = False
    checks["current_and_archived_sources_unchanged"] = unchanged
    from tools.rsi_memory_study.five_repo_inventory import verify_archived_extension
    checks["explicit_pinned_scope_extension"] = verify_archived_extension(output, config)
    binding = _binding(seal, spec)
    checks["qualified_codex_image_binding"] = binding.metadata() == config.get("codex_image_binding")
    from agent_memory_lab.experiment_orchestrator.memory_probe_codex_medium_sequence_workflow import workflow_selection
    checks["independent_codex_configuration"] = (config.get("schema") == "rsi-memory-v1.codex-multirepo-medium-sequence/v1"
        and config.get("profile_id") == "codex-sol61-medium-multirepo-sequence-v1"
        and config.get("native_client_id") == "codex01591-medium-sequence-v1"
        and config.get("agent_workflow") == workflow_selection()
        and (config.get("initial_bank") == [] and config.get("historical_cards_allowed") is False if checkpoint is None
             else config.get("initial_bank") == checkpoint.initial_bank()
                  and config.get("historical_cards_allowed") == ("only_explicit_pinned_restored_checkpoint_v4" if config.get("restored_checkpoint_v4") is not None
                      else "only_explicit_pinned_restored_checkpoint_v3" if config.get("restored_checkpoint_v3") is not None
                      else "only_explicit_pinned_restored_checkpoint_v2" if config.get("restored_checkpoint_v2") is not None
                      else "only_explicit_pinned_restored_checkpoint"))
        and config.get("source_effort") == config.get("reader_effort") == config.get("writer_effort") == "medium"
        and config.get("solver_seconds") == 900 and config.get("evaluation_seconds") == 180
        and config.get("capture_seconds_separate") == 90 and config.get("formal_attempts") == 1
        and config.get("max_requests_per_phase") == MAX_PROVIDER_REQUESTS and config.get("max_concurrency") == 4)
    if spec.catalog_mode == "task-environment":
        from tools.rsi_memory_study.codex_multirepo_environment import verify_codex_environment_record
        verify_codex_environment_record(output, config, spec, binding)
    return seal, checks

def _budget_stop(cell, telemetry):
    """Replay typed timeout/close data, without inventing a coding verdict."""
    if cell.get("status") not in ("timeout", "budget_exhausted"):
        return None
    # A later capture timeout must replay the completed formal evaluation,
    # rather than enter the diagnostic-only, unevaluated timeout path.
    if (cell.get("failure_reason") == "capture_failed"
            and [p.get("stage") for p in telemetry.get("phases", [])]
            == ["diagnostic", "evaluation", "capture", "close"]):
        return None
    from agent_memory_lab.execution.learning_liveness import AgentPhaseStopEvidence, AgentPhaseStopReason, TrustedProgressKind
    from agent_memory_lab.execution.learning_diagnostic_supervisor import (
        DiagnosticControlStep, DiagnosticControlStepStatus, DiagnosticControlStepEvidence, DiagnosticStopLifecycleEvidence,
    )
    phases = telemetry.get("phases", [])
    if ([p.get("stage") for p in phases] != ["diagnostic", "close"]
            or phases[0].get("result") != "DiagnosticStopped" or phases[1].get("result") != "LearningOperationCompleted"
            or cell.get("cleanup_proven") is not True or telemetry.get("cleanup_proven") is not True
            or any(a.get("evaluation_id") is not None or a.get("target_passed") is not None
                   or a.get("regression_passed") is not None for a in telemetry.get("attempts", []))):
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

def _memory_input(output, row, cell, selection, repo_spec, check):
    from agent_memory_lab.experiment_orchestrator import memory_probe_codex_medium_sequence_workflow as flow
    from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import (
        read_transferable_memory_card, render_lessons_prompt,
    )
    stage = output / cell["stage"]
    bank = selection["bank_before"]
    selected = selection["selected"]
    check("NONE_has_no_bank_or_body", row["arm"] != "none" or not bank and not selected
          and selection.get("body_sha256") is None and selection.get("body_bytes") == 0)
    check("causal_bank_positions", type(bank) is list and all(_int(x.get("source_position"), 1, row["position"] - 1)
          and x.get("source_scenario_id") == repo_spec.scenario_id
          and x.get("source_task_id") in repo_spec.task_ids and x.get("source_task_id") != row["task_id"]
          and x.get("source_position") == repo_spec.task_ids.index(x["source_task_id"]) + 1 for x in bank))
    check("unique_bank_sources", len({x["memory_id"] for x in bank}) == len(bank)
          and len({x["source_cell_id"] for x in bank}) == len(bank))
    all_cells, _ = _read(output / "cells.json", output)
    sources = {c["cell_id"]: c for c in all_cells}
    admitted = {}
    from tools.rsi_memory_study.codex_continuation_v4 import checkpoint_for_config, verify_restored_entry
    seal, _ = _read(output / "sequence-seal.json", output)
    checkpoint = checkpoint_for_config(seal["config"], repo_spec)
    restored = {x["source_cell_id"] for x in checkpoint.initial_bank()} if checkpoint else set()
    for item in bank:
        card = read_transferable_memory_card(output, item["memory_file"])
        if item["source_cell_id"] in restored:
            verify_restored_entry(output, item, checkpoint)
            if not (card.memory_id == item["memory_id"] and card.content_sha256 == item["sha256"]
                    and card.source_task_id == item["source_task_id"]
                    and card.source_target_passed is card.source_regression_passed is True):
                raise ValueError("restored source card identity differs")
            admitted[card.memory_id] = card
            continue
        source = sources[item["source_cell_id"]]
        proof = source.get("sequence_audit", {})
        if not (source.get("arm") == "memory" and source.get("memory_admitted") is True and source.get("position") == item["source_position"]
                and source.get("scenario_id") == repo_spec.scenario_id
                and source.get("repo_id", repo_spec.repo_id) == repo_spec.repo_id
                and source.get("task_id") == item["source_task_id"]
                and source.get("run_id") == item["source_run_id"] and source.get("memory_file") == item["memory_file"]
                and proof.get("schema") == SCHEMA and proof.get("proof_valid") is True
                and proof.get("capture_admitted") is proof.get("joint_success") is True
                and card.memory_id == item["memory_id"] and card.content_sha256 == item["sha256"]
                and card.source_task_id == item["source_task_id"]
                and card.source_target_passed is card.source_regression_passed is True):
            raise ValueError("unadmitted or foreign prior source")
        admitted[card.memory_id] = card
    cards = tuple(admitted[x["memory_id"]] for x in selected)
    check("selection_bounded_unique", len(cards) <= 2 and len({c.memory_id for c in cards}) == len(cards)
          and selection.get("bank_size_before") == len(bank)
          and all(c.content_sha256 == x.get("sha256") for c, x in zip(cards, selected)))
    public_path = ROOT / "benchmarks/coding_agent_memory_continuity/repository_scenarios" / row["scenario_id"] / "public/coding_tasks" / (row["task_id"] + ".md")
    public, _ = _read(public_path, ROOT, text=True, limit=128000)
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
    baseline = incoming + flow._repo_base_suffix(repo_spec)
    return public, incoming, baseline, cards, body

def audit_cell(output, row, cell, telemetry, selection, repo_spec):
    """Check one owned cell without invoking a provider, evaluator or CLI.

    ``proof_valid`` covers coding execution/evaluation/cleanup. A successful
    capture additionally needs ``capture_admitted`` before any bank append.
    Persist this return value as the cell's ``sequence_audit`` for later sources.
    """
    output = Path(output).resolve()
    issues, capture_issues = [], []
    checks = {}
    observed = telemetry.get("attempts", [])
    observed = observed[0] if type(observed) is list and len(observed) == 1 and type(observed[0]) is dict else {}
    target = observed.get("target_passed", cell.get("target_pass"))
    regression = observed.get("regression_passed", cell.get("regression_pass"))
    result = {"schema": SCHEMA, "issues": issues, "capture_issues": capture_issues,
              "proof_valid": False, "formal_evidence_valid": False, "delivery_proven": False,
              "budget_stop_proven": False, "gateway_budget_stop_proven": False, "budget_stop_kind": None,
              "budget_stop_trigger": None, "reason_request_limit": False, "reason_rate_limit": False,
              "raw_quality_pass": target is regression is True, "verified_quality_pass": False, "capture_admitted": False,
              "target_pass": target, "regression_pass": regression,
              "quality_status": "unproven", "checks": checks}
    def check(name, condition):
        checks[name] = bool(condition)
        if not condition:
            issues.append(name)
    try:
        from agent_memory_lab.experiment_orchestrator import memory_probe_codex_medium_sequence_workflow as flow
        from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import read_transferable_memory_card
        from tools.rsi_memory_study.multirepo_inventory import validate_repo_spec
        validate_repo_spec(repo_spec)
        seal, frozen = _frozen_checks(output, repo_spec)
        if seal["config"].get("restored_checkpoint") is not None:
            result["restored_checkpoint"] = seal["config"]["restored_checkpoint"]
        if seal["config"].get("restored_checkpoint_v4") is not None:
            result["restored_checkpoint_v4"] = seal["config"]["restored_checkpoint_v4"]
        if seal["config"].get("restored_checkpoint_v3") is not None:
            result["restored_checkpoint_v3"] = seal["config"]["restored_checkpoint_v3"]
        if seal["config"].get("restored_checkpoint_v2") is not None:
            result["restored_checkpoint_v2"] = seal["config"]["restored_checkpoint_v2"]
        from tools.rsi_memory_study.evaluation_scalar_audit import audit_scalars
        result["evaluation_scalar_diagnostics"] = audit_scalars(telemetry,
            required=seal["config"].get("scope_extension") is not None)
        check("scalar_diagnostics_allowlist_and_identity", True)
        from tools.rsi_memory_study.task_environment import verify_native_build_telemetry
        result["new_five_native_build_scope"] = verify_native_build_telemetry(ROOT, repo_spec, telemetry,
            agent_image_content_id=seal["config"]["codex_image_binding"]["image_content_id"])
        check("native_build_execution_pinned_or_absent", True)
        from tools.rsi_memory_study.task_environment import verify_pytest_cache_telemetry
        result["pytest_cache_execution_scope"] = verify_pytest_cache_telemetry(ROOT, repo_spec, telemetry,
            agent_image_content_id=seal["config"]["codex_image_binding"]["image_content_id"])
        check("pytest_cache_execution_pinned_or_absent", True)
        from tools.rsi_memory_study.task_environment import verify_public_link_telemetry
        result["public_repository_link_scope"] = verify_public_link_telemetry(ROOT, repo_spec, telemetry)
        check("public_link_preservation_pinned_or_absent", True)
        for name, condition in frozen.items():
            check(name, condition)
        check("registered_cell_scope", row in seal["config"]["assignments"]
              and all(cell.get(k) == row[k] for k in ("cell_id", "scenario_id", "task_id", "position", "arm")))
        public, incoming, baseline, cards, body = _memory_input(output, row, cell, selection, repo_spec, check)
        stage = output / cell["stage"]
        plan_envelope, _ = _read(stage / "plan.json", output)
        plan = plan_envelope["config"]
        image_binding = _binding(seal, repo_spec)
        budget = plan.get("budget", {})
        check("declared_fresh_900_and_evaluation180", plan.get("image") == image_binding.image_content_id
              and budget.get("agent_id") == "codex" and budget.get("reader_effort") == "medium"
              and budget.get("source_effort") == budget.get("writer_effort") == "medium"
              and _int(budget.get("reader_timeout_seconds"), 900, 900)
              and _int(budget.get("source_timeout_seconds"), 900, 900)
              and _int(budget.get("evaluation_timeout_seconds"), 180, 180)
              and _int(budget.get("source_max_attempts"), 1, 1))
        check("stage_joins_frozen_config_and_semantics", plan.get("notes", {}).get("sequence_config_sha256") == seal.get("config_sha256")
              and plan.get("notes", {}).get("expected_task_semantics_sha256") == seal.get("expected_task_semantics_sha256"))
        check("correct_runtime_row_scope", type(telemetry.get("source")) is type(telemetry.get("success_capture")) is bool
              and telemetry.get("source") is cell.get("source", False)
              and (row["arm"] != "none" or telemetry.get("source") is telemetry.get("success_capture") is False)
              and telemetry.get("provenance", {}).get("agent_image") == image_binding.image_content_id)
        if cell.get("status") == "infrastructure_failed":
            meta = telemetry.get("agent_workflow", {})
            partial, partial_raw = _read(stage / "workflow-receipts" / (row["cell_id"] + ".json"), output, limit=65536)
            check("partial_failed_workflow_receipt", partial.get("schema") == flow.RECEIPT_SCHEMA
                and partial.get("workflow") == meta.get("configured") == flow.workflow_descriptor(flow.workflow_selection())
                and partial.get("repo_spec") == repo_spec.metadata() and partial.get("codex_image_binding") == image_binding.metadata()
                and meta.get("observed_receipt") == partial
                and meta.get("receipt_sha256") == _sha(partial_raw) and meta.get("application_status") == "not_completed"
                and partial.get("completed") is False and partial.get("failed") is True
                and [s.get("role") for s in partial.get("stages", [])] == ["implementation", "review"]
                and any(s.get("typed_completed") is not True for s in partial["stages"])
                and partial.get("receipt_recording_failed") is False and partial.get("run_id") == cell.get("run_id")
                and partial.get("coding_task_id") == row["task_id"] and partial.get("outer_session_id") == telemetry.get("session_id")
                and partial.get("attempt_id") == cell.get("run_id") + "-attempt-1"
                and _int(partial.get("formal_phase_call_count"), 1, 1)
                and _int(partial.get("capture", {}).get("phase_call_count"), 0, 0) and partial.get("capture", {}).get("completed") is False)
            check("partial_budget_input_contract", partial.get("public_input_sha256") == _sha(public)
                and partial.get("public_input_bytes") == len(public.encode())
                and partial.get("original_input_sha256") == _sha(incoming) and partial.get("original_input_bytes") == len(incoming.encode())
                and partial.get("baseline_input_sha256") == _sha(baseline) and partial.get("baseline_input_bytes") == len(baseline.encode())
                and partial.get("memory", {}).get("body_sha256") == (_sha(body) if body else None)
                and partial.get("memory", {}).get("selected_memory_ids") == [card.memory_id for card in cards]
                and partial.get("memory", {}).get("manifest_sha256") == _canonical(selection)
                and partial.get("memory", {}).get("native_argument_inclusion") is bool(body))
            from tools.rsi_memory_study.sequence_declared_budget_stop import declared_budget_stop
            local = declared_budget_stop(row, cell, telemetry, provider="codex", model_id="gpt-6.1-sol", parameters=PARAMETERS)
            check("owned_declared_gateway_budget_stop", local["gateway_budget_stop_proven"])
            valid_stop = all(checks.values())
            result.update(local, proof_valid=valid_stop, budget_stop_proven=valid_stop, gateway_budget_stop_proven=valid_stop,
                budget_stop_kind=local["budget_stop_kind"] if valid_stop else None,
                budget_stop_trigger=local.get("budget_stop_trigger") if valid_stop else None,
                reason_request_limit=valid_stop and local["reason_request_limit"], reason_rate_limit=valid_stop and local["reason_rate_limit"],
                execution_completed=False, mechanism_complete=False,
                execution_status="stopped_by_declared_budget" if valid_stop else "unproven_infrastructure_failure",
                quality_status="unevaluated_declared_budget_stop" if valid_stop else "unproven")
            return _verdict(result)
        stopped = _budget_stop(cell, telemetry)
        if stopped is not None:
            check("budget_stop_typed_close_MEDIUM4", stopped)
            stop_kind = ("wall_timeout" if telemetry["phases"][0]["stop_evidence"]["reason"] == "absolute_timeout" else "no_progress_timeout") if stopped else None
            result.update(proof_valid=all(checks.values()), budget_stop_proven=stopped, budget_stop_kind=stop_kind, gateway_budget_stop_proven=False,
                          mechanism_complete=False, quality_status="unevaluated_budget_stop",
                          execution_completed=stopped)
            return _verdict(result)
        t = telemetry
        phases = t.get("phases", [])
        attempts = t.get("attempts", [])
        attempt = attempts[0] if len(attempts) == 1 else {}
        target, regression = attempt.get("target_passed"), attempt.get("regression_passed")
        result.update(target_pass=target, regression_pass=regression,
                      raw_quality_pass=target is regression is True)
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
        result["formal_evidence_valid"] = checks["precommitted_task_semantics"] and checks["single_fresh_final_evaluation"]
        for key, observed in (("target_pass", target), ("regression_pass", regression)):
            check("cell_" + key + "_not_conflicting", cell.get(key) is None or cell.get(key) is observed)
        check("final_cleanup", cell.get("cleanup_proven") is t.get("cleanup_proven") is True)
        stage_names = [p.get("stage") for p in phases]
        check("typed_ordered_lifecycle", stage_names in (["diagnostic", "evaluation", "close"], ["diagnostic", "evaluation", "capture", "close"])
              and phases[0].get("result") == "CandidateCompleted" and phases[1].get("result") == phases[-1].get("result") == "LearningOperationCompleted"
              and all(_number(p.get("elapsed_seconds")) and 0 <= p["elapsed_seconds"]
                      and (p["stage"] == "capture" or p["elapsed_seconds"] <= (900 if p["stage"] == "diagnostic" else (180 if p["stage"] == "evaluation" else 120))) for p in phases))
        if cell.get("status") in ("timeout", "budget_exhausted"):
            capture_stopped = _capture_budget_stop(cell, t)
            check("capture_timeout_typed_close_without_card", capture_stopped)
            result["capture_budget_stop_proven"] = capture_stopped
        meta = t.get("agent_workflow", {})
        r, receipt_raw = _read(stage / "workflow-receipts" / (row["cell_id"] + ".json"), output, limit=65536)
        check("actual_receipt", r.get("schema") == flow.RECEIPT_SCHEMA
              and r.get("repo_spec") == repo_spec.metadata() and r.get("codex_image_binding") == image_binding.metadata()
              and r.get("workflow") == meta.get("configured") == flow.workflow_descriptor(flow.workflow_selection())
              and meta.get("observed_receipt") == r and meta.get("receipt_sha256") == _sha(receipt_raw)
              and meta.get("application_status") == "completed" and r.get("run_id") == cell.get("run_id")
              and r.get("scenario_id") in (repo_spec.scenario_id, "memory-probe-v1-" + repo_spec.scenario_id + "-" + row["task_id"])
              and r.get("coding_task_id") == row["task_id"] and r.get("outer_session_id") == t.get("session_id")
              and r.get("attempt_id") == attempt.get("attempt_id") and _uuid(r.get("outer_session_id")))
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
        check("actual_diagnostic_MEDIUM4", _wire(wire, 2))
        start, end, deadline = (shared.get(k) for k in ("agent_started_monotonic", "agent_ended_monotonic", "agent_deadline_monotonic"))
        check("shared_parent900_300_4", shared.get("status") == "observed" and shared.get("workflow_id") == flow.WORKFLOW_ID
              and shared.get("provider") == "codex" and shared.get("attempt_id") == attempt.get("attempt_id")
              and shared.get("outer_session_id") == t.get("session_id") and shared.get("coding_task_id") == row["task_id"]
              and all(_number(v) for v in (start, end, deadline)) and start <= end <= deadline
              and abs(deadline - start - 900) < 1e-6 and _int(shared.get("resolved_agent_phase_timeout_seconds"), 900, 900)
              and _int(shared.get("max_provider_requests_per_attempt"), MAX_PROVIDER_REQUESTS, MAX_PROVIDER_REQUESTS)
              and _int(shared.get("max_concurrent_provider_requests"), 4, 4)
              and shared.get("model_request_count") == wire.get("model_request_count")
              and shared.get("model_runtime_observation_content_sha256") == wire.get("content_sha256"))
        flags = ("grant_revoked", "streams_drained", "environment_quiescent", "usage_observed", "transcript_segment_sealed",
                 "usage_segment_sealed", "gateway_policy_compliant", "model_usage_segment_sealed", "oauth_usage_segment_sealed",
                 "agent_process_streams_drained", "model_gateway_streams_drained", "oauth_gateway_streams_drained")
        check("typed_parent_close", shared.get("raw_provider_output_persisted") is False and all(shared.get(k) is True for k in flags)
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
            obs = native.get("codex_medium_sequence_native", {})
            full = baseline + suffix
            children.append(pair.get("child_session_id")); native_sessions.append(obs.get("native_thread_sha256"))
            check(role + "_actual_input_and_inference", st.get("role") == pair.get("role") == role and st.get("typed_completed") is True
                  and _uuid(children[-1]) and pair.get("attempt_id") == attempt.get("attempt_id")
                  and pair.get("baseline_input_sha256") == _sha(baseline) and pair.get("baseline_input_bytes") == len(baseline.encode())
                  and pair.get("suffix_sha256") == _sha(suffix) and pair.get("suffix_bytes") == len(suffix.encode())
                  and pair.get("session_start_input_sha256") == pair.get("initial_phase_input_sha256") == native.get("input_sha256") == tr.get("input_sha256") == _sha(full)
                  and pair.get("session_start_input_bytes") == pair.get("initial_phase_input_bytes") == native.get("input_bytes") == tr.get("input_bytes") == len(full.encode())
                  and all(pair.get(k) is True for k in ("prefix_preserved", "initial_phase_request_observed", "paired_input_hashes_match", "delegate_result_returned", "local_finalization_returned"))
                  and _int(pair.get("append_count"), 1, 1) and _int(pair.get("phase_call_count"), 1, 1)
                  and _native(obs) and obs == tr.get("codex_medium_sequence_native") == process.get("codex_medium_sequence_native")
                  and native.get("native_argument") == process.get("codex_medium_sequence_native_argument")
                  and _argument(native.get("native_argument"), layer="sdk", text_hash=_sha(full), text_bytes=len(full.encode()))
                  and _argument(tr.get("native_argument"), layer="effective", text_hash=_sha(full), text_bytes=len(full.encode()))
                  and _role_argument_hashes(native["native_argument"], tr["native_argument"], full)
                  and obs.get("input_sha256") == _sha(full) and obs.get("input_bytes") == len(full.encode())
                  and process.get("codex_public_native_argument", {}).get("input_sha256") == _sha(full)
                  and process.get("codex_public_native_argument", {}).get("input_bytes") == len(full.encode())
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
            check("no_unearned_capture", not cap_phases and len(processes) == 2 and _int(cap.get("phase_call_count"), 0, 0)
                  and cap.get("completed") is False and not cell.get("memory_written") and cell.get("memory_file") is None)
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
                obs = cap.get("native_process", {}).get("codex_medium_sequence_capture_native", {})
                snapshot = attempt.get("candidate_snapshot_sha256")
                if not (result["verified_quality_pass"] and cap.get("completed") is True and cap.get("failed") is False
                        and _int(cap.get("phase_call_count"), 1, 1) and cap.get("review_child_session_id") == children[1]
                        and _native(obs, capture=True) and obs.get("native_thread_sha256") == native_sessions[1]
                        and _capture_projection(phase, obs, cap, t, row)
                        and _argument(cap.get("native_process", {}).get("native_argument"), layer="sdk", text_hash=_sha(expected_prompt), text_bytes=len(expected_prompt.encode()), capture=True)

                        and set(ev) == evidence_fields and _int(ev.get("task_position"), 1, 1)
                        and all(type(ev.get(k)) is str and ev[k] for k in ("read_only_workspace_lease_id", "read_only_workspace_enforcement_evidence_id"))
                        and cap.get("input_sha256") == phase.get("capture_prompt_sha256") == obs.get("input_sha256") == _sha(expected_prompt)
                        and cap.get("input_bytes") == obs.get("input_bytes") == len(expected_prompt.encode())
                        and phase.get("result") == "LearningOperationCompleted" and _wire(phase.get("gateway_runtime", {}))
                        and len(processes) == 3 and processes[2].get("status") == "returned" and _int(processes[2].get("exit_code"), 0, 0)
                        and processes[2].get("stdout_bytes") == obs.get("stream_bytes")
                        and processes[2].get("codex_medium_sequence_capture_native") == obs
                        and processes[2].get("codex_medium_sequence_capture_native_argument") == cap.get("native_process", {}).get("native_argument")
                        and cap.get("native_process", {}).get("transport_returned") is True
                        and _int(cap.get("native_process", {}).get("exit_code"), 0, 0)
                        and _number(phase.get("elapsed_seconds")) and phase["elapsed_seconds"] >= 0
                        and _int(ev.get("absolute_timeout_seconds"), 90, 90) and ev.get("reasoning_effort") == "medium"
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
    return _verdict(result)

def _fresh_sequence_identities(records):
    outer = [value[0] for value in records]
    threads = [thread for _, values in records for thread in values]
    return (all(_uuid(value) for value in outer) and len(set(outer)) == len(outer)
        and all(len(values) in (0, 2) for _, values in records)
        and all(_hash(value) for value in threads) and len(set(threads)) == len(threads))


def audit_sequence(output, rows, report_rows, repo_spec):
    """Require the registered cover, including retained failures and unknowns.

    These task counts are a planned denominator, never an independence claim.
    Public overlap qualifications belong to the sealed study metadata.
    """
    output = Path(output).resolve()
    issues, cells, metadata, checkpoint = [], [], None, None
    try:
        from tools.rsi_memory_study.multirepo_inventory import validate_repo_spec
        validate_repo_spec(repo_spec)
        metadata = repo_spec.metadata()
        seal, checks = _frozen_checks(output, repo_spec)
        from tools.rsi_memory_study.codex_continuation_v4 import checkpoint_for_config, verify_restored_entry, verify_bank_evolution
        checkpoint = checkpoint_for_config(seal["config"], repo_spec)
        issues.extend(name for name, valid in checks.items() if not valid)
        closed, _ = _read(output / "sequence-closed.json", output)
        cells, cells_raw = _read(output / "cells.json", output)
        bank, bank_raw = _read(output / "bank.json", output)
        if not (rows == seal["config"]["assignments"] and (_registered_cover(rows, repo_spec) if checkpoint is None
                else rows == checkpoint.document["assignments"])
                and len(cells) == len(report_rows) == len(rows)
                and len({c["cell_id"] for c in cells}) == len(rows)
                and {c["cell_id"] for c in cells} == {r["cell_id"] for r in rows}
                and len({r["cell_id"] for r in report_rows}) == len(rows)
                and {r["cell_id"] for r in report_rows} == {r["cell_id"] for r in rows}
                and closed.get("status") == "COMPLETED"
                and closed.get("completed_cells") == closed.get("expected_cells") == len(rows)
                and closed.get("cells_sha256") == _sha(cells_raw) and closed.get("bank_sha256") == _sha(bank_raw)):

            issues.append("closed_assignment_cover_unproven")
        actual = {c["cell_id"]: c for c in cells}
        identities = ([(x["session_id"], tuple(x["native_thread_sha256s"]))
            for x in checkpoint.replay["records"] if x["proof"]["proof_valid"] is True
                or seal["config"].get("restored_checkpoint_v3") is not None
                or seal["config"].get("restored_checkpoint_v4") is not None] if checkpoint else [])
        protected_sessions = {x["session_id"] for x in checkpoint.replay["records"]} if checkpoint else set()
        for row in report_rows:
            proof = row.get("sequence_audit", {})
            source = actual.get(row["cell_id"], {})
            assignment = next(r for r in rows if r["cell_id"] == row["cell_id"])
            stage = output / source["stage"]
            telemetry, _ = _read(stage / "work" / row["cell_id"] / "telemetry.json", output)
            selection, _ = _read(stage / "selections" / (row["cell_id"] + ".json"), output)
            replay = audit_cell(output, assignment, source, telemetry, selection, repo_spec)
            role_threads = tuple(stage.get("native_process", {}).get("codex_medium_sequence_native", {}).get("native_thread_sha256")
                for stage in telemetry.get("agent_workflow", {}).get("observed_receipt", {}).get("stages", [])) if replay.get("formal_evidence_valid") else ()
            identities.append((telemetry.get("session_id"), role_threads))
            if telemetry.get("session_id") in protected_sessions:
                issues.append("protected_historical_session_reused:" + row["cell_id"])
            if (proof.get("schema") != SCHEMA or proof.get("proof_valid") is not True
                    or source.get("sequence_audit") != proof or replay != proof or replay.get("proof_valid") is not True
                    or row.get("formal_evidence_valid") is not replay.get("formal_evidence_valid")
                    or row.get("target_pass") is not replay.get("target_pass") or row.get("regression_pass") is not replay.get("regression_pass")
                    or row.get("target_success") is not replay.get("target_success") or row.get("joint_success") is not replay.get("joint_success")):
                issues.append("cell_unproven:" + row["cell_id"])
        if not _fresh_sequence_identities(identities): issues.append("fresh_cross_cell_sessions_unproven")
        admitted = {c["cell_id"]: c for c in cells if c.get("memory_admitted") is True}
        entries = bank.get("entries", [])
        restored = {x["source_cell_id"] for x in checkpoint.initial_bank()} if checkpoint else set()
        if (bank.get("repo_spec") != metadata or bank.get("arm") != "memory"
                or len(entries) != len(admitted) + len(restored) or len({x["memory_id"] for x in entries}) != len(entries)
                or {x["source_cell_id"] for x in entries} != set(admitted) | restored):
            issues.append("final_bank_cover_unproven")
        for item in entries:
            if item["source_cell_id"] in restored:
                verify_restored_entry(output, item, checkpoint)
                continue
            source = admitted[item["source_cell_id"]]
            from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import read_transferable_memory_card
            card = read_transferable_memory_card(output, item["memory_file"])
            if not (card.memory_id == item["memory_id"] and card.content_sha256 == item["sha256"]
                    and card.source_task_id == item["source_task_id"]): issues.append("final_bank_card_identity_unproven")
            if not (source.get("arm") == "memory" and source["sequence_audit"].get("capture_admitted") is source["sequence_audit"].get("joint_success") is True
                    and item["source_scenario_id"] == source["scenario_id"] and item["source_task_id"] == source["task_id"]
                    and item["source_position"] == source["position"] and item["source_run_id"] == source["run_id"] and item["memory_file"] == source["memory_file"]):
                issues.append("final_bank_lineage_unproven")
        if checkpoint:
            verify_bank_evolution(output, rows, cells, bank, checkpoint)
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError, OverflowError) as exc:
        issues.append("metadata_unproven:" + type(exc).__name__)
    result = {"schema": "rsi-memory-v1.codex-multirepo-sequence-close-proof/v1", "issues": issues,
            "proof_valid": not issues, "repo_spec": metadata,
            "registered_cells": len(rows), "recorded_cells": len(cells),
            "planned_tasks_per_arm": len(metadata["task_ids"]) if metadata else None,
            "independent_task_count_claimed": False}
    if checkpoint:
        field = ("restored_checkpoint_v4" if seal["config"].get("restored_checkpoint_v4") is not None
            else "restored_checkpoint_v3" if seal["config"].get("restored_checkpoint_v3") is not None
            else "restored_checkpoint_v2" if seal["config"].get("restored_checkpoint_v2") is not None else "restored_checkpoint")
        result.update({field: checkpoint.metadata()}, registered_segment_tasks_per_arm=len(rows) // 2,
            scope="append_only_suffix_not_complete_original_sequence")
        if field in ("restored_checkpoint_v2", "restored_checkpoint_v3", "restored_checkpoint_v4"):
            result.update(registered_segment_tasks_per_arm=None,
                registered_segment_cells_per_arm={arm: sum(r["arm"] == arm for r in rows) for arm in ("memory", "none")})
    return result
