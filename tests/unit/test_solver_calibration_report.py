"""Missing or contradictory runtime evidence must never create a passing solver."""

import json
import hashlib

import pytest

from tools.rsi_memory_study.solver_calibration_report import build_report, markdown


def _policy_stage(evidence, kind, count):
    """Synthetic reporter metadata only; never a solver or policy qualification."""
    from agent_memory_lab.experiment_orchestrator.memory_probe_agent_policy import (
        POLICY_SELECTION, POLICY_SUFFIX, policy_descriptor,
    )
    root, campaign, stage = evidence
    protocol_path = root / "protocol.json"
    protocol = json.loads(protocol_path.read_bytes())
    protocol.update(agent_policy=dict(POLICY_SELECTION), native_client="codex01591-max-none-v1",
        profile_id="codex-sol61-max-cli01591", agent_variant_id="codex-sol61-max-cli01591+" + POLICY_SELECTION["policy_id"],
        actual_admitted_image_content_id="sha256:77a8902d8bcb2264a9b02a4b408eabc3bc9d02b53bf3eb65f5eb93fa29537858",
        declared_full_parameters={"parallel_tool_calls": False, "reasoning_context": "all_turns",
            "reasoning_effort": "max", "verbosity": "low"},
        expected_native_client_binding={"client_id": "codex01591-max-none-v1", "profile_id": "codex-sol61-max-cli01591",
            "cli_version": "codex-cli 0.159.1",
            "image_content_id": "sha256:77a8902d8bcb2264a9b02a4b408eabc3bc9d02b53bf3eb65f5eb93fa29537858",
            "platform": "linux/arm64"})
    protocol["benchmark"]["scenario_id"] = "swe-context-sympy-10"
    protocol["fixed_budget"].update(diagnostic_seconds=900, no_progress_seconds=800)
    dump(protocol_path, protocol)
    directory, name = stage(kind, count)
    request = json.loads((directory / "request.json").read_bytes())
    request.update(profile_id="codex-sol61-max-cli01591", native_client="codex01591-max-none-v1",
        native_client_solver_lock={"path": "fixture-lock", "sha256": "a" * 64},
        source_seconds=900, reader_seconds=900, idle_seconds=800, evaluation_seconds=120,
        source_attempts=2, agent_policy=dict(POLICY_SELECTION))
    descriptor = policy_descriptor(POLICY_SELECTION)
    dump(directory / "agent-policy.json", {"configured": descriptor,
        "application_status": "configured_only_not_application_proof"})
    plan = json.loads((directory / name / "plan.json").read_bytes())
    plan["config"]["task_commitments"] = {"swe-context-sympy-10/rel-19484":
        {"projection_sha256": "projection", "catalog_sha256": "catalog"}}
    plan["config"]["notes"] = {"agent_policy": descriptor,
        "agent_policy_descriptor_sha256": hashlib.sha256((directory / "agent-policy.json").read_bytes()).hexdigest()}
    canonical = lambda value: hashlib.sha256(json.dumps(value, sort_keys=True,
        separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
    plan["sha256"] = canonical(plan["config"])
    dump(directory / name / "plan.json", plan)
    budget = json.loads((directory / "budget-evidence.json").read_bytes())
    budget.update(reader_seconds=900, diagnostic_no_progress_seconds=800)
    dump(directory / "budget-evidence.json", budget)
    rows = json.loads((directory / "cells.json").read_bytes())
    for assignment, row in zip(request["cells"], rows, strict=True):
        assignment.update(scenario_id="swe-context-sympy-10", role="calibration")
        row.update(scenario_id="swe-context-sympy-10", role="calibration")
        cell = assignment["cell_id"]
        path = directory / name / "work" / cell / "telemetry.json"
        telemetry = json.loads(path.read_bytes())
        telemetry["native_client"] = protocol["expected_native_client_binding"]
        telemetry["provenance"]["agent_image"] = protocol["actual_admitted_image_content_id"]
        telemetry["attempts"][0]["attempt_id"] = "attempt-" + cell
        wire = telemetry["phases"][0]["gateway_runtime"]
        wire.update(requested_model_id="gpt-6.1-sol", resolved_model_id="gpt-6.1-sol",
            parameters=protocol["declared_full_parameters"])
        receipt = {"schema": "rsi-memory-v1.agent-policy-application-receipt/v1", "policy": descriptor,
            "run_id": row["run_id"],
            "scenario_id": f"memory-probe-v1-{assignment['scenario_id']}-{assignment['task_id']}",
            "coding_task_id": "rel-19484",
            "task_position": 1, "agent_session_id": telemetry["session_id"], "attempt_id": "attempt-" + cell,
            "baseline_input_sha256": "b" * 64, "baseline_input_bytes": 20,
            "session_start_input_sha256": "c" * 64, "session_start_input_bytes": 20 + len(POLICY_SUFFIX.encode()),
            "initial_phase_input_sha256": "c" * 64, "original_prefix_preserved": True,
            "policy_append_count": 1, "policy_at_session_start": True,
            "initial_phase_request_observed": True, "phase_call_count": 1, "paired_input_hashes_match": True,
            "delegate_result_returned": True, "local_finalization_returned": True,
            "application_status": "paired_initial_request_observed", "scope": "synthetic paired API receipt"}
        receipt_path = directory.resolve() / name / "agent-policy-receipts" / (cell + ".json")
        dump(receipt_path, receipt)
        telemetry["agent_policy"] = {"configured": descriptor, "receipt_path": str(receipt_path),
            "receipt_sha256": hashlib.sha256(receipt_path.read_bytes()).hexdigest(),
            "application_status": receipt["application_status"], "observed_receipt": receipt}
        dump(path, telemetry)
        dump(directory / name / "diagnostics" / (cell + ".json"), {
            "schema": "rsi-memory-v1.transport-diagnostics/v1", "recording_failed": False,
            "processes": [{"status": "returned", "exit_code": 0}]})
    dump(directory / "cells.json", rows)
    dump(directory / "request.json", request)
    source_path = root / (directory.name + ".json")
    dump(source_path, request)
    dump(directory / "request-seal.json", {"request_sha256": canonical(request),
        "source_config_sha256": hashlib.sha256(source_path.read_bytes()).hexdigest()})
    return directory, name


def test_policy_condition_requires_observed_paired_receipts_in_all_eight_cells(evidence):
    root, campaign, _stage = evidence
    _policy_stage(evidence, "screen", 3)
    _policy_stage(evidence, "confirm", 5)
    report = build_report(campaign, root / "protocol.json")
    assert report["local_repeatability_profiles"] == ["codex-sol61-max-cli01591"]
    assert report["agent_policy"]["configured"]["prompt_policy_changed"] is True
    assert all(cell["agent_policy"]["observed"]["paired_application_verified"] is True
        for stage in report["stages"] for cell in stage["cells"])
    assert "independent review is not inferred" in report["agent_policy"]["interpretation"]


@pytest.mark.parametrize("damage", ["missing", "configured_only", "wrong_hash", "wrong_session", "wrong_attempt",
    "prefix_changed", "duplicate_application", "two_processes", "nonzero_exit", "provenance_image",
    "catalog_scenario_id", "wrong_compiled_scenario", "wrong_compiled_task",
    "unknown_field", "failed_delegate", "recording_failed", "no_native_binding"])
def test_policy_missing_or_contradictory_actual_receipt_cannot_accept_even_target_regression_pass(evidence, damage):
    root, campaign, _stage = evidence
    _policy_stage(evidence, "screen", 3)
    directory, name = _policy_stage(evidence, "confirm", 5)
    cell = "confirm-001-r0"
    path = directory / name / "work" / cell / "telemetry.json"
    telemetry = json.loads(path.read_bytes())
    receipt_path = directory / name / "agent-policy-receipts" / (cell + ".json")
    receipt = json.loads(receipt_path.read_bytes())
    if damage == "missing": receipt_path.unlink()
    elif damage == "configured_only": telemetry["agent_policy"] = {"configured": telemetry["agent_policy"]["configured"]}
    elif damage == "wrong_hash": telemetry["agent_policy"]["receipt_sha256"] = "0" * 64
    elif damage == "two_processes":
        dump(directory / name / "diagnostics" / (cell + ".json"), {"recording_failed": False,
            "processes": [{"status": "returned", "exit_code": 0}] * 2})
    elif damage == "nonzero_exit":
        dump(directory / name / "diagnostics" / (cell + ".json"), {"recording_failed": False,
            "processes": [{"status": "returned", "exit_code": 7}]})
    elif damage == "provenance_image": telemetry["provenance"]["agent_image"] = "different-image"
    elif damage == "no_native_binding": del telemetry["native_client"]
    else:
        if damage == "wrong_session": receipt["agent_session_id"] = "other-session"
        elif damage == "catalog_scenario_id": receipt["scenario_id"] = "swe-context-sympy-10"
        elif damage == "wrong_compiled_scenario": receipt["scenario_id"] = "memory-probe-v1-other-scenario-rel-19484"
        elif damage == "wrong_compiled_task": receipt["scenario_id"] = "memory-probe-v1-swe-context-sympy-10-other-task"
        elif damage == "wrong_attempt": receipt["attempt_id"] = "other-attempt"
        elif damage == "prefix_changed": receipt["original_prefix_preserved"] = False
        elif damage == "duplicate_application": receipt["policy_append_count"] = 2
        elif damage == "unknown_field": receipt["unrecognized_payload"] = "must-not-be-exported"
        elif damage == "recording_failed": receipt["receipt_recording_failed"] = True
        else: receipt["delegate_failed"] = True
        dump(receipt_path, receipt)
        telemetry["agent_policy"]["observed_receipt"] = receipt
        telemetry["agent_policy"]["receipt_sha256"] = hashlib.sha256(receipt_path.read_bytes()).hexdigest()
    dump(path, telemetry)
    report = build_report(campaign, root / "protocol.json")
    assert report["local_repeatability_profiles"] == []
    damaged = next(c for s in report["stages"] for c in s["cells"] if c["cell_id"] == cell)
    assert damaged["target_pass"] is damaged["regression_pass"] is True
    assert damaged["safe_completion_verified"] is False and "agent_policy" in damaged["evidence_issues"]
    assert "must-not-be-exported" not in json.dumps(report)


def test_policy_unknown_or_undeclared_condition_never_silently_uses_vanilla_acceptance(evidence):
    root, campaign, _stage = evidence
    _policy_stage(evidence, "screen", 3)
    _policy_stage(evidence, "confirm", 5)
    protocol_path = root / "protocol.json"
    protocol = json.loads(protocol_path.read_bytes())
    protocol["agent_policy"]["policy_id"] = "unknown-policy"
    dump(protocol_path, protocol)
    assert build_report(campaign, protocol_path)["local_repeatability_profiles"] == []
    del protocol["agent_policy"]
    dump(protocol_path, protocol)
    report = build_report(campaign, protocol_path)
    assert report["local_repeatability_profiles"] == []
    assert all("agent_policy_not_declared_by_protocol" in s["evidence_issues"] for s in report["stages"])


def dump(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value))


@pytest.fixture
def evidence(tmp_path):
    protocol = {
        "campaign": "fixture", "benchmark": {
            "scenario_id": "sympy", "task_id": "rel-19484", "projection_sha256": "projection",
            "catalog_sha256": "catalog", "source_revision": "revision",
            "fixed_evaluation_semantic_commitment": {"evaluator_id": "swebench"}},
        "coverage": {"target": 1, "regression": 8}, "fixed_budget": {
            "diagnostic_seconds": 450, "evaluation_phase_seconds": 120, "no_progress_seconds": 120,
            "formal_submissions_per_fresh_session": 1, "max_requests_per_attempt": 100},
        "screen_repetitions": 3, "confirmation_repetitions": 5,
    }
    dump(tmp_path / "protocol.json", protocol)
    campaign = tmp_path / "campaign"
    campaign.mkdir()

    def stage(kind, count, suffix="001"):
        directory = campaign / f"astra-high-{kind}-{suffix}"
        name = f"stage2-astra-high-{kind}-{suffix}"
        assignments = [{"cell_id": f"{kind}-{suffix}-r{i}", "arm": "none", "scenario_id": "sympy",
                        "task_id": "rel-19484"} for i in range(count)]
        request = {"stage": name, "profile_id": "codex-astra-high", "cells": assignments}
        dump(directory / "request.json", request)
        source_path = tmp_path / (directory.name + ".json")
        dump(source_path, request)
        digest = lambda value: hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
        dump(directory / "request-seal.json", {"request_sha256": digest(request),
            "source_config_sha256": hashlib.sha256(source_path.read_bytes()).hexdigest()})
        config = {"task_commitments": {"sympy/rel-19484": {"projection_sha256": "projection", "catalog_sha256": "catalog"}}}
        dump(directory / name / "plan.json", {"config": config, "sha256": digest(config)})
        dump(directory / "terminal.json", {"status": "finished", "completed_cells": count, "recorded_cells": count})
        dump(directory / "budget-evidence.json", {"reader_seconds": 450, "evaluation_seconds": 120,
            "diagnostic_no_progress_seconds": 120, "target_max_attempts": 1,
            "attempt_policy": {"model": {"max_provider_requests_per_attempt": 100}}})
        rows = []
        for assignment in assignments:
            identity = assignment["cell_id"]
            rows.append({**assignment, "status": "completed", "run_id": "run-" + identity,
                "target_pass": True, "regression_pass": True, "cleanup_proven": True,
                "memory_content_sha256": None, "exposed": False, "elapsed_seconds": 10})
            telemetry = {
                "session_id": "session-" + identity, "source": False, "success_capture": False,
                "cleanup_proven": True, "attempts": [{"agent_session_id": "session-" + identity,
                    "target_passed": True, "regression_passed": True, "infrastructure_failure": False,
                    "evaluation_semantic_commitment": {"evaluator_id": "swebench"}}],
                "delivery": {"status": "not_assigned", "assigned": False, "exposed": False,
                    "forwarded_injection_request_count": 0, "observed_request_count": 2,
                    "memory_sha256": None, "injected_text_sha256": None},
                "phases": [{"stage": "diagnostic", "elapsed_seconds": 8, "gateway_runtime": {
                    "status": "observed", "requested_model_id": "gpt-6-astra", "resolved_model_id": "gpt-6-astra",
                    "parameters": {"reasoning_effort": "high"}, "inference_parameter_capture_complete": True,
                    "inference_request_count": 2, "model_request_count": 2, "input_tokens": 100, "output_tokens": 5}}],
                "provenance": {"coding_task_id": "rel-19484", "scenario_content_sha256": "projection",
                    "catalog_sha256": "catalog", "source_revision": "revision",
                    "evaluation_semantic_commitment": {"evaluator_id": "swebench"}},
            }
            dump(directory / name / "work" / identity / "telemetry.json", telemetry)
        dump(directory / "cells.json", rows)
        return directory, name

    return tmp_path, campaign, stage


def test_requires_separate_screen_and_confirmation_with_actual_wire(evidence):
    root, campaign, stage = evidence
    stage("screen", 3)
    assert build_report(campaign, root / "protocol.json")["local_repeatability_profiles"] == []
    stage("confirm", 5)
    report = build_report(campaign, root / "protocol.json")
    assert report["local_repeatability_profiles"] == ["codex-astra-high"]
    assert report["usage"]["input_tokens"] == {"known_sum": 800, "unknown_cells": 0}
    assert "agent_policy" not in report and "agent_variant_id" not in report
    assert all("agent_policy" not in cell for s in report["stages"] for cell in s["cells"])


@pytest.mark.parametrize("damage", ["expected_only", "missing_cleanup", "injected_memory", "wrong_benchmark", "reused_session"])
def test_contradictory_or_missing_evidence_cannot_pass(evidence, damage):
    root, campaign, stage = evidence
    stage("screen", 3)
    directory, name = stage("confirm", 5)
    cell_id = "confirm-001-r0"
    path = directory / name / "work" / cell_id / "telemetry.json"
    data = json.loads(path.read_text())
    if damage == "expected_only":
        del data["phases"][0]["gateway_runtime"]
        dump(directory / "model-profile.json", {"expected_diagnostic_wire": {"resolved_model_id": "gpt-6-astra"}})
    elif damage == "missing_cleanup":
        del data["cleanup_proven"]
    elif damage == "injected_memory":
        data["delivery"]["forwarded_injection_request_count"] = 1
    elif damage == "wrong_benchmark":
        data["provenance"]["catalog_sha256"] = "different"
    else:
        data["session_id"] = data["attempts"][0]["agent_session_id"] = "session-screen-001-r0"
    dump(path, data)
    report = build_report(campaign, root / "protocol.json")
    assert report["local_repeatability_profiles"] == []
    if damage == "expected_only":
        assert report["usage"]["input_tokens"]["unknown_cells"] == 1


def test_running_or_interrupted_stage_is_preserved_and_not_accepted(evidence):
    root, campaign, stage = evidence
    directory, _ = stage("screen", 3)
    dump(directory / "terminal.json", {"status": "running"})
    dump(directory / "interruption.json", {"status": "interrupted"})
    report = build_report(campaign, root / "protocol.json")
    assert report["stages"][0]["terminal_status"] == "running"
    assert len(report["stages"][0]["cells"]) == 3
    assert report["stages"][0]["recovery_notes"]
    assert report["stages"][0]["accepted"] is False


def test_later_success_does_not_hide_failed_confirmation(evidence):
    root, campaign, stage = evidence
    stage("screen", 3)
    directory, name = stage("confirm", 5)
    rows = json.loads((directory / "cells.json").read_text())
    rows[0]["target_pass"] = False
    dump(directory / "cells.json", rows)
    path = directory / name / "work" / rows[0]["cell_id"] / "telemetry.json"
    data = json.loads(path.read_text())
    data["attempts"][0]["target_passed"] = False
    dump(path, data)
    stage("confirm", 5, "002")
    report = build_report(campaign, root / "protocol.json")
    assert len(report["stages"]) == 3
    assert report["local_repeatability_profiles"] == []


@pytest.mark.parametrize("damage", ["request_sha256", "source_config_sha256", "plan_commitment", "terminal_count"])
def test_seals_and_terminal_bookkeeping_must_match(evidence, damage):
    root, campaign, stage = evidence
    stage("screen", 3)
    directory, name = stage("confirm", 5)
    if damage in ("request_sha256", "source_config_sha256"):
        path = directory / "request-seal.json"
        data = json.loads(path.read_text())
        data[damage] = "corrupt"
    elif damage == "plan_commitment":
        path = directory / name / "plan.json"
        data = json.loads(path.read_text())
        data["config"]["task_commitments"]["sympy/rel-19484"]["projection_sha256"] = "other"
    else:
        path = directory / "terminal.json"
        data = json.loads(path.read_text())
        del data["recorded_cells"]
    dump(path, data)
    assert build_report(campaign, root / "protocol.json")["local_repeatability_profiles"] == []


def test_sibling_recovery_notes_are_linked_without_invalidating_replacement(evidence):
    root, campaign, stage = evidence
    stage("screen", 3)
    directory, _ = stage("confirm", 5)
    dump(campaign / ("recovery-" + directory.name) / "provider-readiness.json", {"ready": True})
    report = build_report(campaign, root / "protocol.json")
    assert report["local_repeatability_profiles"] == ["codex-astra-high"]
    confirm = next(s for s in report["stages"] if s["kind"] == "confirm")
    assert len(confirm["recovery_notes"]) == 1


def synthetic_control(directory, *, preserve_request=False):
    """A sealed offline control fixture; no CLI, container, or provider is run."""
    request = {"image": "image@sha256:" + "1" * 64, "profile_id": "codex-astra-max",
        "arguments": ["codex", "exec", "--", "Reply with exactly OK."],
        "container_name": "aml-fixture", "ownership_label": "agent-memory-lab.synthetic-control=aml-fixture",
        "network": "none", "host_mounts": False, "credentials": "synthetic-only", "real_provider_called": False}
    if not preserve_request:
        dump(directory / "request.json", request)
    summary = {"scope": "synthetic-only lifecycle control; excluded main usage",
        "image": request["image"], "profile_id": request["profile_id"],
        "network": "none", "host_mounts": False, "credentials": "synthetic-only", "real_provider_called": False,
        "status": "passed", "cli_exit_code": 0, "natural_exit": True, "cli_elapsed_seconds": 1.0,
        "container_absence_proven": True, "turn_completed_observed": True,
        "cli_event_counts": {"turn.completed": 1}, "fake_provider_request_count": 1}
    dump(directory / "summary.json", summary)
    dump(directory / "cleanup.json", {"container_name": request["container_name"],
        "ownership_label": request["ownership_label"], "absence_proven": True,
        "remaining_exact_name_count": 0, "networks_or_volumes_created": False})
    for name in ("run_control.py", "synthetic-cli-stdout.jsonl", "synthetic-cli-stderr.txt",
                 "docker-stdout.json", "docker-stderr.txt"):
        (directory / name).write_text("opaque fixture\n")
    manifest = {"schema": "rsi-memory-v1.native-natural-control-manifest/v1",
        "recorded_at_utc": "2026-11-09T00:00:00+00:00", "scope": summary["scope"], "files": {},
        # Historical pins intentionally do not match today's source tree.
        "source_pins": {"tools/historical.py": "7" * 64}, "results": {
            "cli_exit_code": 0, "turn_completed_count": 1, "cli_elapsed_seconds": 1.0,
            "fake_provider_requests": 1, "exact_container_name": request["container_name"],
            "exact_owned_container_absent": True}}
    names = ("request.json", "summary.json", "cleanup.json", "run_control.py",
        "synthetic-cli-stdout.jsonl", "synthetic-cli-stderr.txt", "docker-stdout.json", "docker-stderr.txt")
    manifest["files"] = {name: hashlib.sha256((directory / name).read_bytes()).hexdigest() for name in names}
    dump(directory / "control-manifest.json", manifest)
    return directory


def reseal_control(directory):
    path = directory / "control-manifest.json"
    manifest = json.loads(path.read_text())
    manifest["files"] = {name: hashlib.sha256((directory / name).read_bytes()).hexdigest()
                         for name in manifest["files"]}
    dump(path, manifest)


def test_verified_synthetic_control_is_excluded_with_seals_and_no_usage(evidence):
    root, campaign, stage = evidence
    stage("screen", 3)
    stage("confirm", 5)
    control = synthetic_control(campaign / "native-natural-control")
    report = build_report(campaign, root / "protocol.json")
    assert len(report["stages"]) == 2
    assert report["local_repeatability_profiles"] == ["codex-astra-high"]
    assert report["usage"]["input_tokens"] == {"known_sum": 800, "unknown_cells": 0}
    excluded, = report["excluded_controls"]
    assert excluded["path"] == str(control)
    assert excluded["scope"] == "synthetic-only lifecycle control; excluded main usage"
    assert excluded["manifest_sha256"] == hashlib.sha256((control / "control-manifest.json").read_bytes()).hexdigest()
    assert excluded["files"]["request.json"] == hashlib.sha256((control / "request.json").read_bytes()).hexdigest()
    assert excluded["source_pins"] == {"tools/historical.py": "7" * 64}
    assert str(control) in markdown(report)


@pytest.mark.parametrize("damage", ["file_hash", "schema", "missing_seal", "unsafe_pin", "provider", "network", "mounts", "credentials", "summary_provider", "identity", "cleanup"])
def test_unverified_or_unsafe_control_fails_closed(evidence, damage):
    root, campaign, _ = evidence
    control = synthetic_control(campaign / "native-natural-control")
    if damage in ("schema", "missing_seal", "unsafe_pin"):
        path = control / "control-manifest.json"
        data = json.loads(path.read_text())
        if damage == "schema":
            data["schema"] += "-unknown"
        elif damage == "missing_seal":
            del data["files"]["request.json"]
        else:
            data["source_pins"] = {"../outside.py": "7" * 64}
        dump(path, data)
    elif damage == "file_hash":
        (control / "run_control.py").write_text("tampered\n")
    else:
        filename = "summary.json" if damage in ("summary_provider", "identity") else "cleanup.json" if damage == "cleanup" else "request.json"
        path = control / filename
        data = json.loads(path.read_text())
        key, value = {"provider": ("real_provider_called", True), "network": ("network", "bridge"),
            "mounts": ("host_mounts", True), "credentials": ("credentials", "real"),
            "summary_provider": ("real_provider_called", True), "identity": ("profile_id", "different"),
            "cleanup": ("absence_proven", False)}[damage]
        data[key] = value
        dump(path, data)
        reseal_control(control)  # A valid checksum cannot bless unsafe semantics.
    with pytest.raises(ValueError):
        build_report(campaign, root / "protocol.json")


@pytest.mark.parametrize("footprint", ["stage", "schema", "cells", "request-seal.json", "terminal.json", "budget-evidence.json", "cells.json", "nested/plan.json"])
def test_stage_footprints_cannot_be_disguised_as_a_control(evidence, footprint):
    root, campaign, _ = evidence
    control = synthetic_control(campaign / "native-natural-control")
    if "." not in footprint:
        path = control / "request.json"
        data = json.loads(path.read_text())
        data[footprint] = None
        dump(path, data)
        reseal_control(control)
    else:
        dump(control / footprint, {})
    with pytest.raises((KeyError, ValueError)):
        build_report(campaign, root / "protocol.json")


@pytest.mark.parametrize("payload", [{"profile_id": "codex-astra-high"}, [], {"stage": None}])
def test_unknown_or_malformed_request_fails_closed(evidence, payload):
    root, campaign, _ = evidence
    dump(campaign / "unknown" / "request.json", payload)
    with pytest.raises((KeyError, ValueError)):
        build_report(campaign, root / "protocol.json")


def test_failed_stage_with_sealed_control_sidecars_is_still_reported(evidence):
    root, campaign, stage = evidence
    stage("screen", 3)
    directory, name = stage("confirm", 5)
    rows = json.loads((directory / "cells.json").read_text())
    rows[0]["target_pass"] = False
    dump(directory / "cells.json", rows)
    path = directory / name / "work" / rows[0]["cell_id"] / "telemetry.json"
    data = json.loads(path.read_text())
    data["attempts"][0]["target_passed"] = False
    dump(path, data)
    synthetic_control(directory, preserve_request=True)
    report = build_report(campaign, root / "protocol.json")
    assert len(report["stages"]) == 2
    assert report["excluded_controls"] == []
    assert report["local_repeatability_profiles"] == []
    confirm = next(s for s in report["stages"] if s["kind"] == "confirm")
    assert confirm["cells"][0]["target_pass"] is False


def failed_synthetic_control(directory, *, preserve_request=False):
    """Sealed Docker-connect failure plus later read-only exact absence evidence."""
    synthetic_control(directory, preserve_request=preserve_request)
    historical = json.loads((directory / "control-manifest.json").read_text())
    (directory / "control-manifest.json").unlink()
    for name in ("synthetic-cli-stdout.jsonl", "synthetic-cli-stderr.txt"):
        (directory / name).unlink()
    request = json.loads((directory / "request.json").read_text())
    if not preserve_request:
        request.update(stdin="DEVNULL", limits="768MiB/1CPU/128pids/readonly/tmpfs")
        dump(directory / "request.json", request)
    summary = json.loads((directory / "summary.json").read_text())
    summary = {k: summary[k] for k in ("scope", "image", "profile_id", "real_provider_called")}
    summary.update(status="fixture_infrastructure_failed", native_sol61_support="not_established",
        docker_exit_code=126, elapsed_total_seconds=0.4, container_absence_proven=False)
    dump(directory / "summary.json", summary)
    # The failure's original cleanup remains unknown; recovery never overwrites it.
    cleanup = {"container_name": "aml-fixture", "ownership_label": "agent-memory-lab.synthetic-control=aml-fixture",
        "rm_exit_code": 1, "exact_name_list_exit_code": 1, "remaining_exact_name_count": None,
        "absence_proven": False, "networks_or_volumes_created": False}
    dump(directory / "cleanup.json", cleanup)
    (directory / "docker-stdout.json").write_text("")
    endpoint = "unix:///fixture/docker.sock"
    (directory / "docker-stderr.txt").write_text(
        "docker: permission denied while trying to connect to the Docker daemon socket at "
        + endpoint + ': Head "http://%2Ffixture%2Fdocker.sock/_ping": dial unix /fixture/docker.sock: connect: operation not permitted\n')
    recovery = {"schema": "rsi-memory-v1.synthetic-control-cleanup-recovery/v1",
        "recorded_at_utc": "2026-11-09T00:00:01+00:00", "container_name": "aml-fixture",
        "ownership_label": cleanup["ownership_label"], "daemon_endpoint": endpoint,
        "original_cleanup_sha256": hashlib.sha256((directory / "cleanup.json").read_bytes()).hexdigest(),
        "verification_read_only": True, "docker_mutations_performed": False,
        "absence_proven": True, "remaining_exact_name_count": 0, "remaining_exact_owner_label_count": 0,
        "original_cleanup_was_unknown_preserved": True, "networks_or_volumes_created": False,
        "queries": [{"query": key, "exit_code": 0, "matching_count": 0, "stderr_bytes": 0,
                     "stdout_sha256": hashlib.sha256(b"").hexdigest()}
                    for key in ("exact_name", "exact_owner_label")]}
    dump(directory / "cleanup-recovery.json", recovery)
    manifest = {"schema": "rsi-memory-v1.native-natural-control-failure-manifest/v1",
        "recorded_at_utc": "2026-11-09T00:00:02+00:00", "scope": summary["scope"],
        "status": "fixture_infrastructure_failed",
        "failure_kind": "docker_socket_permission_denied_before_container_start",
        "files": {}, "source_pins": historical["source_pins"], "results": {
            "docker_exit_code": 126, "native_cli_started": False, "real_provider_called": False,
            "fake_provider_requests": 0, "exact_container_name": "aml-fixture",
            "exact_owned_container_absent": True, "original_cleanup_absence_proven": False,
            "recovery_cleanup_absence_proven": True}}
    names = ("request.json", "summary.json", "cleanup.json", "run_control.py",
             "docker-stdout.json", "docker-stderr.txt", "cleanup-recovery.json")
    manifest["files"] = {name: hashlib.sha256((directory / name).read_bytes()).hexdigest() for name in names}
    dump(directory / "failed-control-manifest.json", manifest)
    return directory


def reseal_failed_control(directory):
    path = directory / "failed-control-manifest.json"
    manifest = json.loads(path.read_text())
    manifest["files"] = {name: hashlib.sha256((directory / name).read_bytes()).hexdigest()
                         for name in manifest["files"] if (directory / name).is_file()}
    dump(path, manifest)


def test_failed_offline_fixture_is_retained_as_failure_without_changing_main_acceptance_or_usage(evidence):
    root, campaign, stage = evidence
    stage("screen", 3); stage("confirm", 5)
    control = failed_synthetic_control(campaign / "failed-native-control")
    originals = {name: (control / name).read_bytes() for name in
                 ("summary.json", "cleanup.json", "request.json", "run_control.py", "docker-stdout.json", "docker-stderr.txt")}
    report = build_report(campaign, root / "protocol.json")
    assert len(report["stages"]) == 2 and report["local_repeatability_profiles"] == ["codex-astra-high"]
    assert report["usage"]["input_tokens"] == {"known_sum": 800, "unknown_cells": 0}
    failed, = report["excluded_controls"]
    assert failed["status"] == "fixture_infrastructure_failed" and failed["native_cli_started"] is False
    assert failed["original_cleanup_absence_proven"] is False and failed["recovery_cleanup_absence_proven"] is True
    assert failed["manifest_sha256"] == hashlib.sha256((control / "failed-control-manifest.json").read_bytes()).hexdigest()
    assert "status fixture_infrastructure_failed" in markdown(report)
    assert all((control / name).read_bytes() == raw for name, raw in originals.items())


@pytest.mark.parametrize("damage", ["missing_recovery", "recovery_identity", "recovery_query", "recovery_hash",
    "native_started", "provider_request", "provider", "network", "prompt", "docker_stdout", "docker_stderr",
    "original_cleanup", "native_summary", "unsafe_pin", "extra_file", "file_hash"])
def test_failed_offline_fixture_needs_complete_safe_sealed_failure_and_exact_recovery(evidence, damage):
    root, campaign, _ = evidence
    control = failed_synthetic_control(campaign / "failed-native-control")
    if damage == "missing_recovery":
        (control / "cleanup-recovery.json").unlink()
    elif damage in {"docker_stdout", "docker_stderr", "extra_file", "file_hash"}:
        name = {"docker_stdout": "docker-stdout.json", "docker_stderr": "docker-stderr.txt",
                "extra_file": "synthetic-cli-stdout.jsonl", "file_hash": "run_control.py"}[damage]
        (control / name).write_text("unexpected native or altered evidence")
    else:
        name = ("cleanup-recovery.json" if damage.startswith("recovery_") else "cleanup.json" if damage == "original_cleanup"
                else "summary.json" if damage == "native_summary" else "request.json" if damage in {"provider", "network", "prompt"}
                else "failed-control-manifest.json")
        data = json.loads((control / name).read_text())
        if damage == "recovery_identity": data["container_name"] = "other"
        elif damage == "recovery_query": data["queries"][1]["matching_count"] = 1
        elif damage == "recovery_hash": data["original_cleanup_sha256"] = "0" * 64
        elif damage == "native_started": data["results"]["native_cli_started"] = True
        elif damage == "provider_request": data["results"]["fake_provider_requests"] = 1
        elif damage == "provider": data["real_provider_called"] = True
        elif damage == "network": data["network"] = "bridge"
        elif damage == "prompt": data["arguments"][-1] = "Actual coding task"
        elif damage == "original_cleanup": data["absence_proven"] = True
        elif damage == "native_summary": data["cli_exit_code"] = 0
        elif damage == "unsafe_pin": data["source_pins"] = {"../outside.py": "7" * 64}
        dump(control / name, data)
    if damage != "file_hash": reseal_failed_control(control)
    with pytest.raises(ValueError): build_report(campaign, root / "protocol.json")


@pytest.mark.parametrize("footprint", ["stage", "schema", "cells", "request-seal.json", "terminal.json", "budget-evidence.json", "cells.json", "nested/plan.json"])
def test_failed_control_seal_never_overrides_stage_footprints(evidence, footprint):
    root, campaign, _ = evidence
    control = failed_synthetic_control(campaign / "failed-native-control")
    if "." not in footprint:
        data = json.loads((control / "request.json").read_text()); data[footprint] = None
        dump(control / "request.json", data); reseal_failed_control(control)
    else: dump(control / footprint, {})
    with pytest.raises((KeyError, ValueError)): build_report(campaign, root / "protocol.json")


def test_failed_confirmation_cannot_hide_behind_failed_control_sidecars(evidence):
    root, campaign, stage = evidence
    stage("screen", 3)
    directory, _ = stage("confirm", 5)
    rows = json.loads((directory / "cells.json").read_text()); rows[0]["target_pass"] = False
    dump(directory / "cells.json", rows)
    failed_synthetic_control(directory, preserve_request=True)
    report = build_report(campaign, root / "protocol.json")
    assert len(report["stages"]) == 2 and report["excluded_controls"] == []
    assert report["local_repeatability_profiles"] == []
    assert next(s for s in report["stages"] if s["kind"] == "confirm")["cells"][0]["target_pass"] is False


def failed_control_with_empty_profile_tree(directory):
    """The exact actual fixture-init tree, containing directories but no files."""
    failed_synthetic_control(directory)
    from tools.rsi_memory_study.solver_calibration_report import FAILED_CONTROL_DIRECTORIES
    for name in FAILED_CONTROL_DIRECTORIES: (directory / name).mkdir(parents=True, exist_ok=True)
    previous = directory / "failed-control-manifest.json"
    manifest = json.loads(previous.read_text())
    manifest["schema"] = "rsi-memory-v1.native-natural-control-failure-manifest/v2"
    manifest["previous_manifest_sha256"] = hashlib.sha256(previous.read_bytes()).hexdigest()
    manifest["directories"] = list(FAILED_CONTROL_DIRECTORIES)
    manifest["files"][previous.name] = manifest["previous_manifest_sha256"]
    dump(directory / "failed-control-manifest-002.json", manifest)
    return directory


def test_exact_empty_fixture_tree_has_explicit_revision_without_mutating_prior_failure(evidence):
    root, campaign, _ = evidence
    control = failed_control_with_empty_profile_tree(campaign / "failed-native-control")
    originals = {p.name: p.read_bytes() for p in control.iterdir() if p.is_file()}
    report = build_report(campaign, root / "protocol.json")
    failed, = report["excluded_controls"]
    assert failed["status"] == "fixture_infrastructure_failed" and failed["native_cli_started"] is False
    assert failed["manifest_path"].endswith("failed-control-manifest-002.json")
    assert failed["files"]["failed-control-manifest.json"] == hashlib.sha256(originals["failed-control-manifest.json"]).hexdigest()
    assert report["stages"] == [] and report["local_repeatability_profiles"] == []
    assert all((control / name).read_bytes() == raw for name, raw in originals.items())


@pytest.mark.parametrize("damage", ["extra_directory", "populated_leaf", "symlink", "missing_leaf", "unsealed_inventory", "previous_manifest"])
def test_empty_fixture_tree_exception_is_exact_and_never_allows_extra_or_linked_content(evidence, damage):
    root, campaign, _ = evidence
    control = failed_control_with_empty_profile_tree(campaign / "failed-native-control")
    home = control / "synthetic-profile/admission/codex-gateway/home"
    if damage == "extra_directory": (control / "synthetic-profile/admission/extra").mkdir()
    elif damage == "populated_leaf": (home / "unexpected-file").write_text("synthetic extra content")
    elif damage == "symlink": home.rmdir(); home.symlink_to(root, target_is_directory=True)
    elif damage == "missing_leaf": home.rmdir()
    elif damage == "previous_manifest":
        p = control / "failed-control-manifest.json"; p.write_bytes(p.read_bytes() + b"\n")
    elif damage == "unsealed_inventory":
        p = control / "failed-control-manifest-002.json"; data = json.loads(p.read_text())
        data["directories"].append("unreviewed"); dump(p, data)
    with pytest.raises(ValueError): build_report(campaign, root / "protocol.json")


def test_stage_footprint_inside_sealed_empty_tree_still_takes_precedence(evidence):
    root, campaign, _ = evidence
    control = failed_control_with_empty_profile_tree(campaign / "failed-native-control")
    dump(control / "synthetic-profile/admission/codex-gateway/home/terminal.json", {})
    with pytest.raises((KeyError, ValueError)): build_report(campaign, root / "protocol.json")


def test_policy_compiled_receipt_does_not_replace_original_projection_semantics(evidence):
    root, campaign, _stage = evidence
    _policy_stage(evidence, "screen", 3)
    directory, name = _policy_stage(evidence, "confirm", 5)
    cell = "confirm-001-r0"
    path = directory / name / "work" / cell / "telemetry.json"
    telemetry = json.loads(path.read_bytes())
    telemetry["provenance"]["scenario_content_sha256"] = "unrelated-projection"
    dump(path, telemetry)
    report = build_report(campaign, root / "protocol.json")
    assert report["local_repeatability_profiles"] == []
    damaged = next(c for s in report["stages"] for c in s["cells"] if c["cell_id"] == cell)
    assert damaged["target_pass"] is damaged["regression_pass"] is True
    assert damaged["agent_policy"]["observed"]["paired_application_verified"] is True
    assert "benchmark" in damaged["evidence_issues"] and damaged["safe_completion_verified"] is False
