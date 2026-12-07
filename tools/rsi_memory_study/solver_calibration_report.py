"""Read-only, conservative summaries of sealed solver calibration evidence."""

from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path, PurePosixPath

from tools.rsi_memory_study.profiles import get_profile_spec


def read(path: Path, default=None):
    return json.loads(path.read_bytes()) if path.is_file() else default


def canonical_sha256(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False, allow_nan=False).encode()).hexdigest()


def component(value: str) -> str:
    if not isinstance(value, str) or value in ("", ".", "..") or Path(value).name != value:
        raise ValueError("evidence identities must be single path components")
    return value


def positive(value) -> bool:
    return type(value) is int and value > 0


STAGE_FILES = {"request-seal.json", "terminal.json", "budget-evidence.json", "cells.json", "plan.json"}
CONTROL_FILES = {"request.json", "summary.json", "cleanup.json", "run_control.py",
                 "synthetic-cli-stdout.jsonl", "synthetic-cli-stderr.txt", "docker-stdout.json", "docker-stderr.txt"}
FAILED_CONTROL_FILES = (CONTROL_FILES - {"synthetic-cli-stdout.jsonl", "synthetic-cli-stderr.txt"}) | {"cleanup-recovery.json"}
FAILED_CONTROL_DIRECTORIES = (
    "synthetic-profile", "synthetic-profile/admission", "synthetic-profile/admission/codex-gateway",
    "synthetic-profile/admission/codex-gateway/docker-config", "synthetic-profile/admission/codex-gateway/home",
)


def sha256_string(value):
    return isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value)


def relative_evidence_path(value):
    return (isinstance(value, str) and bool(value) and "\\" not in value
            and not PurePosixPath(value).is_absolute()
            and all(p not in ("", ".", "..") for p in value.split("/")))


def has_stage_footprints(directory, request):
    # Stage evidence wins even when a directory also contains a control manifest.
    return (any(key in request for key in ("stage", "schema", "cells"))
            or any(p.name in STAGE_FILES for p in directory.rglob("*")))


def summarize_failed_control(directory, request):
    """Recognize only a sealed Docker-connect failure before any native turn."""
    def require(condition):
        if not condition:
            raise ValueError(f"unverified failed offline control evidence: {directory}")

    revision_path = directory / "failed-control-manifest-002.json"
    revision = revision_path.exists() or revision_path.is_symlink()
    manifest_path = revision_path if revision else directory / "failed-control-manifest.json"
    expected_files = FAILED_CONTROL_FILES | {"failed-control-manifest.json"} if revision else FAILED_CONTROL_FILES
    require(manifest_path.is_file() and not manifest_path.is_symlink())
    if revision:
        entries = list(directory.rglob("*"))
        require(all(not p.is_symlink() and (p.is_file() or p.is_dir()) for p in entries)
                and {p.relative_to(directory).as_posix() for p in entries if p.is_file()}
                    == expected_files | {manifest_path.name}
                and {p.relative_to(directory).as_posix() for p in entries if p.is_dir()}
                    == set(FAILED_CONTROL_DIRECTORIES))
    else:
        require({p.name for p in directory.iterdir()} == expected_files | {manifest_path.name})
    manifest = read(manifest_path)
    require(isinstance(manifest, dict)
            and manifest.get("schema") == "rsi-memory-v1.native-natural-control-failure-manifest/" + ("v2" if revision else "v1")
            and manifest.get("status") == "fixture_infrastructure_failed"
            and manifest.get("failure_kind") == "docker_socket_permission_denied_before_container_start")
    files, pins = manifest.get("files"), manifest.get("source_pins")
    require(isinstance(files, dict) and set(files) == expected_files)
    for name, digest in files.items():
        path = directory / name
        require(sha256_string(digest) and path.is_file() and not path.is_symlink()
                and hashlib.sha256(path.read_bytes()).hexdigest() == digest)
    if revision:
        previous = read(directory / "failed-control-manifest.json")
        require(manifest.get("directories") == list(FAILED_CONTROL_DIRECTORIES)
                and manifest.get("previous_manifest_sha256") == files["failed-control-manifest.json"]
                and isinstance(previous, dict)
                and previous.get("schema") == "rsi-memory-v1.native-natural-control-failure-manifest/v1"
                and previous.get("files") == {name: files[name] for name in FAILED_CONTROL_FILES})
    require(isinstance(pins, dict) and bool(pins)
            and all(relative_evidence_path(p) and sha256_string(d) for p, d in pins.items())
            and all(isinstance(manifest.get(k), str) and bool(manifest[k])
                    for k in ("recorded_at_utc", "scope")))
    summary, cleanup, recovery = (read(directory / name) for name in
                                 ("summary.json", "cleanup.json", "cleanup-recovery.json"))
    require(all(isinstance(value, dict) for value in (summary, cleanup, recovery)))
    require(request.get("real_provider_called") is False and request.get("network") == "none"
            and request.get("host_mounts") is False and request.get("credentials") == "synthetic-only"
            and request.get("stdin") == "DEVNULL"
            and request.get("limits") == "768MiB/1CPU/128pids/readonly/tmpfs"
            and isinstance(request.get("arguments"), list)
            and all(isinstance(arg, str) for arg in request["arguments"])
            and request["arguments"][-2:] == ["--", "Reply with exactly OK."])
    require(all(isinstance(request.get(k), str) and bool(request[k])
                and request[k] == summary.get(k) for k in ("image", "profile_id")))
    require(set(summary) == {"scope", "image", "profile_id", "real_provider_called", "docker_exit_code",
                            "elapsed_total_seconds", "container_absence_proven", "status", "native_sol61_support"}
            and summary.get("status") == "fixture_infrastructure_failed"
            and summary.get("native_sol61_support") == "not_established"
            and summary.get("real_provider_called") is False
            and type(summary.get("docker_exit_code")) is int and summary["docker_exit_code"] == 126
            and summary.get("container_absence_proven") is False
            and type(summary.get("elapsed_total_seconds")) in (int, float)
            and 0 <= summary["elapsed_total_seconds"] < float("inf"))
    name, label = request.get("container_name"), request.get("ownership_label")
    require(isinstance(name, str) and bool(name)
            and label == "agent-memory-lab.synthetic-control=" + name
            and all(e.get("container_name") == name and e.get("ownership_label") == label
                    for e in (cleanup, recovery)))
    require(cleanup.get("absence_proven") is False and cleanup.get("remaining_exact_name_count") is None
            and type(cleanup.get("rm_exit_code")) is int and cleanup["rm_exit_code"] == 1
            and type(cleanup.get("exact_name_list_exit_code")) is int and cleanup["exact_name_list_exit_code"] == 1
            and cleanup.get("networks_or_volumes_created") is False)
    require(recovery.get("schema") == "rsi-memory-v1.synthetic-control-cleanup-recovery/v1"
            and isinstance(recovery.get("recorded_at_utc"), str) and bool(recovery["recorded_at_utc"])
            and recovery.get("original_cleanup_sha256") == files["cleanup.json"]
            and recovery.get("verification_read_only") is True and recovery.get("docker_mutations_performed") is False
            and recovery.get("absence_proven") is True and recovery.get("original_cleanup_was_unknown_preserved") is True
            and recovery.get("networks_or_volumes_created") is False
            and all(type(recovery.get(k)) is int and recovery[k] == 0
                    for k in ("remaining_exact_name_count", "remaining_exact_owner_label_count")))
    queries = recovery.get("queries")
    require(isinstance(queries, list) and len(queries) == 2
            and all(isinstance(query, dict) for query in queries)
            and [query.get("query") for query in queries] == ["exact_name", "exact_owner_label"])
    require(all(all(type(query.get(k)) is int and query[k] == 0
                    for k in ("exit_code", "matching_count", "stderr_bytes"))
                and query.get("stdout_sha256") == hashlib.sha256(b"").hexdigest() for query in queries))
    endpoint = recovery.get("daemon_endpoint")
    require(isinstance(endpoint, str) and endpoint.startswith("unix:///")
            and not any(c.isspace() for c in endpoint))
    stderr = (directory / "docker-stderr.txt").read_bytes()
    require((directory / "docker-stdout.json").read_bytes() == b""
            and stderr.startswith(b"docker: permission denied while trying to connect to the Docker daemon socket at "
                                  + endpoint.encode() + b": ")
            and b"/_ping" in stderr and b": dial unix " in stderr
            and any(error in stderr for error in (b"connect: operation not permitted", b"connect: permission denied")))
    expected = {"docker_exit_code": 126, "native_cli_started": False, "real_provider_called": False,
                "fake_provider_requests": 0, "exact_container_name": name, "exact_owned_container_absent": True,
                "original_cleanup_absence_proven": False, "recovery_cleanup_absence_proven": True}
    results = manifest.get("results")
    require(isinstance(results, dict) and set(results) == set(expected)
            and all(type(results[k]) is type(value) and results[k] == value for k, value in expected.items()))
    return {"directory": directory.name, "path": str(directory), "scope": manifest["scope"],
            "manifest_path": str(manifest_path), "manifest_sha256": hashlib.sha256(manifest_path.read_bytes()).hexdigest(),
            "files": files, "source_pins": pins, "status": "fixture_infrastructure_failed",
            "failure_kind": manifest["failure_kind"], "native_cli_started": False,
            "original_cleanup_absence_proven": False, "recovery_cleanup_absence_proven": True,
            "excluded_from": ["solver_selection", "main_usage"]}


def summarize_control(directory, request):
    """Exclude only explicitly sealed offline controls, never an unknown request."""
    if ((directory / "failed-control-manifest.json").exists()
            or (directory / "failed-control-manifest-002.json").exists()
            or (directory / "failed-control-manifest-002.json").is_symlink()):
        return summarize_failed_control(directory, request)
    def require(condition):
        if not condition:
            raise ValueError(f"unverified non-stage control evidence: {directory}")

    manifest_path = directory / "control-manifest.json"
    require(manifest_path.is_file() and not manifest_path.is_symlink())
    manifest = read(manifest_path)
    require(isinstance(manifest, dict)
            and manifest.get("schema") == "rsi-memory-v1.native-natural-control-manifest/v1")
    files, pins = manifest.get("files"), manifest.get("source_pins")
    require(isinstance(files, dict) and set(files) == CONTROL_FILES)
    for name, digest in files.items():
        path = directory / name
        require(sha256_string(digest) and path.is_file() and not path.is_symlink()
                and hashlib.sha256(path.read_bytes()).hexdigest() == digest)
    # Pins attest the historical control source. Comparing today's tree would invalidate
    # a valid old control after an unrelated profile integration.
    require(isinstance(pins, dict) and bool(pins)
            and all(relative_evidence_path(p) and sha256_string(d) for p, d in pins.items()))
    require(all(isinstance(manifest.get(k), str) and bool(manifest[k])
                for k in ("recorded_at_utc", "scope")))
    summary, cleanup = read(directory / "summary.json"), read(directory / "cleanup.json")
    require(isinstance(summary, dict) and isinstance(cleanup, dict))
    for evidence in (request, summary):
        require(evidence.get("real_provider_called") is False and evidence.get("network") == "none"
                and evidence.get("host_mounts") is False and evidence.get("credentials") == "synthetic-only")
    require(all(isinstance(request.get(k), str) and bool(request[k])
                and request[k] == summary.get(k) for k in ("image", "profile_id")))
    name = request.get("container_name")
    require(isinstance(name, str) and bool(name)
            and request.get("ownership_label") == "agent-memory-lab.synthetic-control=" + name
            and cleanup.get("container_name") == name
            and cleanup.get("ownership_label") == request["ownership_label"])
    results = manifest.get("results")
    require(isinstance(results, dict) and results.get("exact_container_name") == name
            and results.get("exact_owned_container_absent") is True
            and summary.get("container_absence_proven") is True and cleanup.get("absence_proven") is True
            and type(cleanup.get("remaining_exact_name_count")) is int and cleanup["remaining_exact_name_count"] == 0
            and cleanup.get("networks_or_volumes_created") is False)
    require(summary.get("status") == "passed" and summary.get("natural_exit") is True
            and summary.get("turn_completed_observed") is True)
    for result_key, value in (
        ("cli_exit_code", summary.get("cli_exit_code")),
        ("cli_elapsed_seconds", summary.get("cli_elapsed_seconds")),
        ("turn_completed_count", summary.get("cli_event_counts", {}).get("turn.completed")),
        ("fake_provider_requests", summary.get("fake_provider_request_count")),
    ):
        require(type(value) in (int, float) and results.get(result_key) == value)
    require(summary["cli_exit_code"] == 0 and positive(summary["cli_event_counts"]["turn.completed"])
            and positive(summary["fake_provider_request_count"]) and summary["cli_elapsed_seconds"] >= 0)
    return {"directory": directory.name, "path": str(directory), "scope": manifest["scope"],
            "manifest_path": str(manifest_path), "manifest_sha256": hashlib.sha256(manifest_path.read_bytes()).hexdigest(),
            "files": files, "source_pins": pins, "status": summary["status"],
            "excluded_from": ["solver_selection", "main_usage"]}


def configured_agent_policy(protocol):
    if "agent_policy" not in protocol:
        return None
    from agent_memory_lab.experiment_orchestrator.memory_probe_agent_policy import policy_descriptor
    try:
        return policy_descriptor(protocol["agent_policy"])
    except (ValueError, TypeError):
        return {"status": "unknown_or_invalid_policy"}


def configured_none_rendering(protocol):
    if "none_prompt_rendering" not in protocol:
        return None
    from agent_memory_lab.experiment_orchestrator.memory_probe_agent_policy import none_rendering_descriptor
    try:
        return none_rendering_descriptor(protocol["none_prompt_rendering"])
    except (ValueError, TypeError):
        return {"status": "unknown_or_invalid_rendering"}


def _observed_none_rendering(directory, stage, cell_id, row, telemetry, attempt, policy_receipt, protocol):
    configured = configured_none_rendering(protocol)
    observed = {"status": "missing_or_invalid", "paired_rendering_verified": False}
    metadata = telemetry.get("agent_policy", {}).get("none_prompt_rendering", {})
    path = directory.resolve() / stage / "none-prompt-rendering-receipts" / (cell_id + ".json")
    try:
        if (not path.is_file() or path.is_symlink() or path.stat().st_size > 65536
                or configured.get("status") == "unknown_or_invalid_rendering"):
            return False, {"configured": configured, "observed": observed}
        raw = path.read_bytes(); receipt = json.loads(raw)
        allowed = {"schema", "rendering", "run_id", "scenario_id", "coding_task_id", "task_position",
            "agent_session_id", "attempt_id", "original_input_sha256", "original_input_bytes",
            "guidance_sha256", "guidance_bytes", "separator_sha256", "separator_bytes",
            "frame_sha256", "frame_bytes", "suppressed_frame_count",
            "counterfactual_framed_input_sha256", "counterfactual_framed_input_bytes",
            "clean_input_sha256", "clean_input_bytes", "session_start_input_sha256", "session_start_input_bytes",
            "original_task_preserved", "guidance_preserved", "render_count", "phase_call_count", "application_status",
            "scope", "initial_phase_input_sha256", "initial_phase_request_observed", "paired_input_hashes_match", "delegate_result_returned",
            "local_finalization_returned", "delegate_failed", "receipt_recording_failed"}
        if type(receipt) is not dict or set(receipt) - allowed:
            return False, {"configured": configured, "observed": observed}
        digest = hashlib.sha256(raw).hexdigest()
        clean = receipt.get("clean_input_sha256")
        original_bytes, clean_bytes = receipt.get("original_input_bytes"), receipt.get("clean_input_bytes")
        ok = (receipt.get("schema") == "rsi-memory-v1.none-prompt-rendering-receipt/v1"
            and receipt.get("rendering") == configured == metadata.get("configured")
            and metadata.get("receipt_path") == str(path) and metadata.get("receipt_sha256") == digest
            and metadata.get("observed_receipt") == receipt
            and metadata.get("application_status") == receipt.get("application_status") == "paired_initial_request_observed"
            and receipt.get("run_id") == policy_receipt.get("run_id") == row.get("run_id")
            and receipt.get("scenario_id") == policy_receipt.get("scenario_id")
            and receipt.get("coding_task_id") == policy_receipt.get("coding_task_id")
            and type(receipt.get("task_position")) is int and receipt["task_position"] == 1
            and receipt.get("agent_session_id") == policy_receipt.get("agent_session_id") == telemetry.get("session_id")
                == attempt.get("agent_session_id")
            and bool(receipt.get("attempt_id")) and receipt.get("attempt_id") == policy_receipt.get("attempt_id") == attempt.get("attempt_id")
            and sha256_string(receipt.get("original_input_sha256"))
            and sha256_string(receipt.get("counterfactual_framed_input_sha256")) and sha256_string(clean)
            and type(original_bytes) is int and original_bytes > 0 and type(clean_bytes) is int
            and receipt.get("guidance_sha256") == configured.get("guidance_sha256")
            and type(receipt.get("guidance_bytes")) is int and receipt["guidance_bytes"] == configured.get("guidance_bytes")
            and receipt.get("separator_sha256") == configured.get("separator_sha256")
            and type(receipt.get("separator_bytes")) is int and receipt["separator_bytes"] == configured.get("separator_bytes") == 2
            and receipt.get("frame_sha256") == configured.get("frame_sha256")
            and type(receipt.get("frame_bytes")) is int and receipt["frame_bytes"] == configured.get("frame_bytes")
            and type(receipt.get("suppressed_frame_count")) is int and receipt["suppressed_frame_count"] == 2
            and clean_bytes == original_bytes + receipt["separator_bytes"] + receipt["guidance_bytes"]
            and type(receipt.get("counterfactual_framed_input_bytes")) is int
            and receipt["counterfactual_framed_input_bytes"] == clean_bytes - receipt["separator_bytes"] + 2 * receipt["frame_bytes"]
            and receipt.get("session_start_input_sha256") == receipt.get("initial_phase_input_sha256") == clean
                == policy_receipt.get("baseline_input_sha256")
            and type(receipt.get("session_start_input_bytes")) is int
            and receipt["session_start_input_bytes"] == clean_bytes == policy_receipt.get("baseline_input_bytes")
            and type(receipt.get("render_count")) is int and receipt["render_count"] == 1
            and type(receipt.get("phase_call_count")) is int and receipt["phase_call_count"] == 1
            and all(receipt.get(k) is True for k in ("original_task_preserved", "guidance_preserved",
                "initial_phase_request_observed", "paired_input_hashes_match", "delegate_result_returned", "local_finalization_returned"))
            and receipt.get("delegate_failed", False) is False and receipt.get("receipt_recording_failed", False) is False)
        observed.update(status="verified" if ok else "missing_or_invalid", paired_rendering_verified=ok,
            receipt_path=str(path), receipt_sha256=digest)
        if ok:
            observed.update(original_input_sha256=receipt["original_input_sha256"], clean_input_sha256=clean,
                counterfactual_framed_input_sha256=receipt["counterfactual_framed_input_sha256"],
                counterfactual_scope="reconstructed from trusted P/F/G segments, not historical observation")
        return ok, {"configured": configured, "observed": observed}
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        return False, {"configured": configured, "observed": observed}


def _observed_claude_low_policy(directory, stage, cell_id, assignment, row, telemetry, attempt, wire, protocol, spec):
    """Finite original-client Claude LOW proof; no Codex event or prompt-body claim."""
    from agent_memory_lab.experiment_orchestrator.memory_probe_agent_policy import (
        CONTRACT_CONTRASTS_POLICY_ID, policy_suffix,
    )
    configured = configured_agent_policy(protocol)
    observed = {"status": "missing_or_invalid", "paired_application_verified": False}
    path = directory.resolve() / stage / "agent-policy-receipts" / (cell_id + ".json")
    metadata = telemetry.get("agent_policy", {})
    try:
        if (not path.is_file() or path.is_symlink() or path.stat().st_size > 65536
                or configured.get("status") == "unknown_or_invalid_policy"):
            return False, {"configured": configured, "observed": observed}
        raw = path.read_bytes()
        receipt = json.loads(raw)
        allowed_receipt_fields = {"schema", "policy", "run_id", "scenario_id", "coding_task_id", "task_position",
            "agent_session_id", "attempt_id", "baseline_input_sha256", "baseline_input_bytes",
            "session_start_input_sha256", "session_start_input_bytes", "original_prefix_preserved",
            "policy_append_count", "policy_at_session_start", "initial_phase_request_observed",
            "phase_call_count", "application_status", "scope", "initial_phase_input_sha256",
            "paired_input_hashes_match", "delegate_result_returned", "local_finalization_returned", "delegate_failed",
            "receipt_recording_failed"}
        if type(receipt) is not dict or set(receipt) - allowed_receipt_fields:
            return False, {"configured": configured, "observed": observed}
        observed["receipt_sha256"] = hashlib.sha256(raw).hexdigest()
        observed["receipt_path"] = str(path)
        prefix, composed = receipt.get("baseline_input_sha256"), receipt.get("session_start_input_sha256")
        diagnostics = read(directory / stage / "diagnostics" / (cell_id + ".json"), {})
        processes = diagnostics.get("processes", [])
        parameters = wire.get("parameters", {})
        expected_parameters = {"effort": "low", "max_tokens": 32000, "thinking_type": "adaptive"}
        image = protocol.get("image", {})
        image_id = "sha256:782cacda4d45d4ec3430a31fecc46bad31421e6a7c33d8439001eb67ef118a41"
        budget = read(directory / "budget-evidence.json", {})
        model_budget = budget.get("attempt_policy", {}).get("model", {})
        benchmark = protocol.get("benchmark", {})
        runtime_scenario_id = (
            f"memory-probe-v1-{benchmark.get('scenario_id')}-{benchmark.get('task_id')}")
        ok = (configured.get("policy_id") == CONTRACT_CONTRASTS_POLICY_ID
            and spec.profile_id == protocol.get("profile_id") == "claude-sonnet5-low"
            and spec.agent_id == protocol.get("agent") == "claude-code"
            and spec.model_id == protocol.get("model") == "claude-sonnet-5"
            and spec.provider_effort == protocol.get("effort") == "low"
            and spec.plan_diagnostic_effort == protocol.get("neutral_plan_diagnostic_effort") == "high"
            and not any(k in protocol for k in ("native_client", "native_client_solver_lock", "expected_native_client_binding"))
            and telemetry.get("native_client") is None
            and receipt.get("schema") == "rsi-memory-v1.agent-policy-application-receipt/v1"
            and receipt.get("policy") == configured == metadata.get("configured")
            and metadata.get("observed_receipt") == receipt
            and metadata.get("receipt_path") == str(path)
            and metadata.get("receipt_sha256") == observed["receipt_sha256"]
            and metadata.get("application_status") == receipt.get("application_status") == "paired_initial_request_observed"
            and receipt.get("run_id") == row.get("run_id") and bool(row.get("run_id"))
            and receipt.get("scenario_id") == runtime_scenario_id
            and receipt.get("coding_task_id") == assignment.get("task_id")
            and type(receipt.get("task_position")) is int and receipt["task_position"] == 1
            and receipt.get("agent_session_id") == telemetry.get("session_id") == attempt.get("agent_session_id")
            and bool(attempt.get("attempt_id")) and receipt.get("attempt_id") == attempt["attempt_id"]
            and sha256_string(prefix) and sha256_string(composed)
            and receipt.get("initial_phase_input_sha256") == composed
            and type(receipt.get("baseline_input_bytes")) is int and receipt["baseline_input_bytes"] > 0
            and type(receipt.get("session_start_input_bytes")) is int
            and receipt["session_start_input_bytes"] == receipt["baseline_input_bytes"] + len(policy_suffix(protocol["agent_policy"]).encode())
            and type(receipt.get("policy_append_count")) is int and receipt["policy_append_count"] == 1
            and type(receipt.get("phase_call_count")) is int and receipt["phase_call_count"] == 1
            and all(receipt.get(key) is True for key in ("original_prefix_preserved", "policy_at_session_start",
                "initial_phase_request_observed", "paired_input_hashes_match", "delegate_result_returned",
                "local_finalization_returned")) and receipt.get("delegate_failed", False) is False
            and receipt.get("receipt_recording_failed", False) is False
            and diagnostics.get("recording_failed") is False and len(processes) == 1
            and processes[0].get("status") == "returned" and type(processes[0].get("exit_code")) is int
            and processes[0]["exit_code"] == 0
            and processes[0].get("claude_public_native_argument") == {
                "schema": "rsi-memory-v1.claude-public-native-argument/v1",
                "scope": "public_native_argument_not_provider_wire_prompt",
                "input_sha256": composed, "input_bytes": receipt["session_start_input_bytes"]}
            and type(image) is dict and image.get("image_content_id") == image_id
            and image.get("image_reference") == "agent-memory-lab-memory-probe-solver@" + image_id
            and image.get("pinned_cli_version") == "2.1.185 (Claude Code)"
            and image.get("new_native_client_or_catalog") is False
            and telemetry.get("provenance", {}).get("agent_image") == image_id
            and wire.get("status") == "observed"
            and wire.get("requested_model_id") == wire.get("resolved_model_id") == "claude-sonnet-5"
            and parameters == protocol.get("expected_provider_parameters") == expected_parameters
            and type(parameters["max_tokens"]) is int
            and type(protocol["expected_provider_parameters"]["max_tokens"]) is int
            and wire.get("inference_parameter_capture_complete") is True
            and positive(wire.get("inference_request_count")) and wire["inference_request_count"] <= 100
            and type(model_budget.get("max_provider_requests_per_attempt")) is int
            and model_budget["max_provider_requests_per_attempt"] == 100
            and type(model_budget.get("max_concurrent_provider_requests")) is int
            and model_budget["max_concurrent_provider_requests"] == 4
            and type(protocol.get("fixed_budget", {}).get("max_concurrent_provider_requests")) is int
            and protocol["fixed_budget"]["max_concurrent_provider_requests"] == 4)
        if "none_prompt_rendering" in protocol:
            rendering_ok, rendering = _observed_none_rendering(directory, stage, cell_id, row, telemetry, attempt, receipt, protocol)
            observed["none_prompt_rendering"] = rendering
            ok = ok and rendering_ok
        elif "none_prompt_rendering" in metadata:
            ok = False
        observed.update(status="verified" if ok else "missing_or_invalid", paired_application_verified=ok)
        if ok:
            observed.update(baseline_input_sha256=prefix, initial_input_sha256=composed,
                policy_append_count=1, phase_call_count=1, one_native_process_verified=True)
        return ok, {"configured": configured, "observed": observed}
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        return False, {"configured": configured, "observed": observed}


def _observed_codex_clean_rendering(directory, stage, cell_id, row, telemetry, attempt, receipt, processes, wire, protocol, spec):
    from agent_memory_lab.experiment_orchestrator.memory_probe_agent_policy import CONTRACT_CONTRASTS_POLICY_ID
    rendering_ok, rendering = _observed_none_rendering(directory, stage, cell_id, row, telemetry, attempt, receipt, protocol)
    budget = read(directory / "budget-evidence.json", {})
    model_budget = budget.get("attempt_policy", {}).get("model", {})
    expected_parameters = {"parallel_tool_calls": False, "reasoning_context": "all_turns",
        "reasoning_effort": "medium", "verbosity": "low"}
    ok = (rendering_ok and spec.profile_id == protocol.get("profile_id") == "codex-sol61-medium-cli01591"
        and spec.agent_id == protocol.get("agent") == "codex"
        and spec.model_id == protocol.get("model") == "gpt-6.1-sol"
        and spec.provider_effort == protocol.get("effort") == "medium"
        and spec.plan_diagnostic_effort == protocol.get("neutral_plan_diagnostic_effort") == "medium"
        and protocol.get("native_client") == "codex01591-none-v1"
        and configured_agent_policy(protocol).get("policy_id") == CONTRACT_CONTRASTS_POLICY_ID
        and len(processes) == 1 and processes[0].get("codex_public_native_argument") == {
            "schema": "rsi-memory-v1.codex-public-native-argument/v1",
            "scope": "public_native_argument_not_provider_wire_prompt",
            "input_sha256": receipt["session_start_input_sha256"], "input_bytes": receipt["session_start_input_bytes"]}
        and wire.get("status") == "observed" and wire.get("inference_parameter_capture_complete") is True
        and wire.get("requested_model_id") == wire.get("resolved_model_id") == "gpt-6.1-sol"
        and wire.get("parameters") == protocol.get("declared_full_parameters") == expected_parameters
        and positive(wire.get("inference_request_count")) and wire["inference_request_count"] <= 100
        and type(model_budget.get("max_provider_requests_per_attempt")) is int
        and model_budget["max_provider_requests_per_attempt"] == 100
        and type(model_budget.get("max_concurrent_provider_requests")) is int
        and model_budget["max_concurrent_provider_requests"] == 4
        and type(protocol.get("fixed_budget", {}).get("max_concurrent_provider_requests")) is int
        and protocol["fixed_budget"]["max_concurrent_provider_requests"] == 4)
    return ok, rendering


def observed_agent_policy(directory, stage, cell_id, assignment, row, telemetry, attempt, wire, protocol, spec):
    """Verify a paired-input host receipt; never emit model text or inferred thought."""
    if spec.profile_id == "claude-sonnet5-low":
        return _observed_claude_low_policy(directory, stage, cell_id, assignment, row, telemetry, attempt, wire, protocol, spec)
    from agent_memory_lab.experiment_orchestrator.memory_probe_agent_policy import policy_suffix
    configured = configured_agent_policy(protocol)
    observed = {"status": "missing_or_invalid", "paired_application_verified": False}
    path = directory.resolve() / stage / "agent-policy-receipts" / (cell_id + ".json")
    metadata = telemetry.get("agent_policy", {})
    try:
        if (not path.is_file() or path.is_symlink() or path.stat().st_size > 65536
                or configured.get("status") == "unknown_or_invalid_policy"):
            return False, {"configured": configured, "observed": observed}
        raw = path.read_bytes()
        receipt = json.loads(raw)
        allowed_receipt_fields = {"schema", "policy", "run_id", "scenario_id", "coding_task_id", "task_position",
            "agent_session_id", "attempt_id", "baseline_input_sha256", "baseline_input_bytes",
            "session_start_input_sha256", "session_start_input_bytes", "original_prefix_preserved",
            "policy_append_count", "policy_at_session_start", "initial_phase_request_observed",
            "phase_call_count", "application_status", "scope", "initial_phase_input_sha256",
            "paired_input_hashes_match", "delegate_result_returned", "local_finalization_returned", "delegate_failed",
            "receipt_recording_failed"}
        if type(receipt) is not dict or set(receipt) - allowed_receipt_fields:
            return False, {"configured": configured, "observed": observed}
        observed["receipt_sha256"] = hashlib.sha256(raw).hexdigest()
        observed["receipt_path"] = str(path)
        prefix, composed = receipt.get("baseline_input_sha256"), receipt.get("session_start_input_sha256")
        diagnostics = read(directory / stage / "diagnostics" / (cell_id + ".json"), {})
        processes = diagnostics.get("processes", [])
        parameters = wire.get("parameters", {})
        binding = protocol.get("expected_native_client_binding")
        # Actor sessions use the deterministic single-task projection identity.
        # summarize_cell still binds assignment/task to the authoritative
        # original benchmark projection, catalog, source and evaluator semantics.
        benchmark = protocol.get("benchmark", {})
        runtime_scenario_id = (
            f"memory-probe-v1-{benchmark.get('scenario_id')}-{benchmark.get('task_id')}")
        ok = (receipt.get("schema") == "rsi-memory-v1.agent-policy-application-receipt/v1"
            and receipt.get("policy") == configured == metadata.get("configured")
            and metadata.get("observed_receipt") == receipt
            and metadata.get("receipt_path") == str(path)
            and metadata.get("receipt_sha256") == observed["receipt_sha256"]
            and metadata.get("application_status") == receipt.get("application_status") == "paired_initial_request_observed"
            and receipt.get("run_id") == row.get("run_id") and bool(row.get("run_id"))
            and receipt.get("scenario_id") == runtime_scenario_id
            and receipt.get("coding_task_id") == assignment.get("task_id")
            and type(receipt.get("task_position")) is int and receipt["task_position"] == 1
            and receipt.get("agent_session_id") == telemetry.get("session_id") == attempt.get("agent_session_id")
            and bool(attempt.get("attempt_id")) and receipt.get("attempt_id") == attempt["attempt_id"]
            and sha256_string(prefix) and sha256_string(composed)
            and receipt.get("initial_phase_input_sha256") == composed
            and type(receipt.get("baseline_input_bytes")) is int and receipt["baseline_input_bytes"] > 0
            and type(receipt.get("session_start_input_bytes")) is int
            and receipt["session_start_input_bytes"] == receipt["baseline_input_bytes"] + len(policy_suffix(protocol["agent_policy"]).encode())
            and type(receipt.get("policy_append_count")) is int and receipt["policy_append_count"] == 1
            and type(receipt.get("phase_call_count")) is int and receipt["phase_call_count"] == 1
            and all(receipt.get(key) is True for key in ("original_prefix_preserved", "policy_at_session_start",
                "initial_phase_request_observed", "paired_input_hashes_match", "delegate_result_returned",
                "local_finalization_returned")) and receipt.get("delegate_failed", False) is False
            and receipt.get("receipt_recording_failed", False) is False
            and diagnostics.get("recording_failed") is False and len(processes) == 1
            and processes[0].get("status") == "returned" and type(processes[0].get("exit_code")) is int
            and processes[0]["exit_code"] == 0
            and type(binding) is dict and bool(binding) and telemetry.get("native_client") == binding
            and binding.get("client_id") == protocol.get("native_client")
            and binding.get("profile_id") == spec.profile_id
            and binding.get("cli_version") == "codex-cli 0.159.1" and binding.get("platform") == "linux/arm64"
            and binding.get("image_content_id") == "sha256:77a8902d8bcb2264a9b02a4b408eabc3bc9d02b53bf3eb65f5eb93fa29537858"
            and telemetry.get("provenance", {}).get("agent_image") == binding.get("image_content_id")
                == protocol.get("actual_admitted_image_content_id")
            and parameters == protocol.get("declared_full_parameters")
            and set(parameters) == {"parallel_tool_calls", "reasoning_context", "reasoning_effort", "verbosity"}
            and parameters.get("parallel_tool_calls") is False and parameters.get("reasoning_context") == "all_turns"
            and parameters.get("verbosity") == "low" and positive(wire.get("inference_request_count"))
            and wire["inference_request_count"] <= 100)
        if "none_prompt_rendering" in protocol:
            rendering_ok, rendering = _observed_codex_clean_rendering(
                directory, stage, cell_id, row, telemetry, attempt, receipt, processes, wire, protocol, spec)
            observed["none_prompt_rendering"] = rendering
            ok = ok and rendering_ok
        elif "none_prompt_rendering" in metadata:
            ok = False
        observed.update(status="verified" if ok else "missing_or_invalid", paired_application_verified=ok)
        if ok:
            observed.update(baseline_input_sha256=prefix, initial_input_sha256=composed,
                policy_append_count=1, phase_call_count=1, one_native_process_verified=True)
        return ok, {"configured": configured, "observed": observed}
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        return False, {"configured": configured, "observed": observed}


def _workflow_module(selection):
    if type(selection) is dict and selection.get("workflow_id") in ("codex-test-first-observed-v1", "codex-test-first-oracle-observed-v1", "codex-test-first-oracle-review-observed-v1"):
        from agent_memory_lab.experiment_orchestrator import memory_probe_codex_test_first_workflow
        return memory_probe_codex_test_first_workflow
    from agent_memory_lab.experiment_orchestrator import memory_probe_codex_review_workflow
    return memory_probe_codex_review_workflow


def configured_agent_workflow(protocol):
    if "agent_workflow" not in protocol:
        return None
    workflow_descriptor = _workflow_module(protocol["agent_workflow"]).workflow_descriptor
    try:
        return workflow_descriptor(protocol["agent_workflow"])
    except (ValueError, TypeError):
        return {"status": "unknown_or_invalid_workflow"}


def observed_agent_workflow(directory, stage, cell_id, assignment, row, telemetry, attempt, wire, protocol, spec):
    if (type(protocol.get("agent_workflow")) is dict
            and protocol["agent_workflow"].get("workflow_id") in ("codex-test-first-observed-v1", "codex-test-first-oracle-observed-v1", "codex-test-first-oracle-review-observed-v1")):
        return observed_test_first_agent_workflow(directory, stage, cell_id, assignment, row, telemetry, attempt, wire, protocol, spec)
    configured = configured_agent_workflow(protocol)
    observed = {"status": "missing_or_invalid", "workflow_verified": False}
    path = directory.resolve() / stage / "workflow-receipts" / (cell_id + ".json")
    try:
        if (not path.is_file() or path.is_symlink() or path.stat().st_size > 65536
                or configured.get("status") == "unknown_or_invalid_workflow"):
            return False, {"configured": configured, "observed": observed}
        raw = path.read_bytes(); receipt = json.loads(raw)
        allowed = {"schema", "workflow", "run_id", "scenario_id", "coding_task_id", "task_position", "outer_session_id",
            "attempt_id", "original_input_sha256", "original_input_bytes", "baseline_input_sha256", "baseline_input_bytes",
            "review_input_precommitted", "proposer_output_forwarded", "formal_phase_call_count", "completed",
            "local_finalization_returned", "stages", "failed", "finalization_failed", "receipt_recording_failed"}
        if type(receipt) is not dict or set(receipt) - allowed:
            return False, {"configured": configured, "observed": observed}
        metadata = telemetry.get("agent_workflow", {})
        diagnostics = read(directory / stage / "diagnostics" / (cell_id + ".json"), {})
        processes = diagnostics.get("processes", [])
        phases = telemetry.get("phases", [])
        diagnostic = [p for p in phases if p.get("stage") == "diagnostic"]
        shared = diagnostic[0].get("workflow_shared_phase", {}) if len(diagnostic) == 1 else {}
        records = shared.get("transcripts", [])
        stages = receipt.get("stages", [])
        binding = protocol.get("expected_native_client_binding")
        expected = {"parallel_tool_calls": False, "reasoning_context": "all_turns", "reasoning_effort": "medium", "verbosity": "low"}
        budget = read(directory / "budget-evidence.json", {}).get("attempt_policy", {}).get("model", {})
        image = "sha256:77a8902d8bcb2264a9b02a4b408eabc3bc9d02b53bf3eb65f5eb93fa29537858"
        ok = (receipt.get("schema") == "rsi-memory-v1.codex-review-workflow-receipt/v1"
            and receipt.get("workflow") == configured == metadata.get("configured")
            and metadata.get("receipt_path") == str(path) and metadata.get("observed_receipt") == receipt
            and metadata.get("receipt_sha256") == hashlib.sha256(raw).hexdigest() and metadata.get("application_status") == "completed"
            and spec.profile_id == protocol.get("profile_id") == "codex-sol61-medium-cli01591"
            and spec.agent_id == protocol.get("agent") == "codex" and spec.model_id == protocol.get("model") == "gpt-6.1-sol"
            and spec.provider_effort == protocol.get("effort") == "medium" and protocol.get("native_client") == "codex01591-none-v1"
            and spec.plan_diagnostic_effort == protocol.get("neutral_plan_diagnostic_effort") == "medium"
            and not any(k in protocol for k in ("agent_policy", "none_prompt_rendering"))
            and telemetry.get("agent_policy") is None
            and receipt.get("run_id") == row.get("run_id") and bool(row.get("run_id"))
            and receipt.get("scenario_id") == telemetry.get("provenance", {}).get("scenario_id")
            and receipt.get("coding_task_id") == assignment.get("task_id")
            and type(receipt.get("task_position")) is int and receipt["task_position"] == 1
            and bool(receipt.get("outer_session_id")) and receipt.get("outer_session_id") == telemetry.get("session_id") == attempt.get("agent_session_id")
            and bool(receipt.get("attempt_id")) and receipt.get("attempt_id") == attempt.get("attempt_id")
            and sha256_string(receipt.get("original_input_sha256")) and sha256_string(receipt.get("baseline_input_sha256"))
            and type(receipt.get("original_input_bytes")) is int and receipt["original_input_bytes"] > 0
            and type(receipt.get("baseline_input_bytes")) is int
            and receipt["baseline_input_bytes"] == receipt["original_input_bytes"] + 2 * configured["frame_bytes"] + configured["guidance_bytes"]
            and receipt.get("review_input_precommitted") is True and receipt.get("proposer_output_forwarded") is False
            and type(receipt.get("formal_phase_call_count")) is int and receipt["formal_phase_call_count"] == 1
            and receipt.get("completed") is True and receipt.get("local_finalization_returned") is True
            and all(receipt.get(k, False) is False for k in ("failed", "finalization_failed", "receipt_recording_failed"))
            and type(stages) is list and len(stages) == 2 and type(processes) is list and len(processes) == 2
            and diagnostics.get("recording_failed") is False
            and shared.get("schema") == "rsi-memory-v1.workflow-shared-phase-evidence/v1" and shared.get("status") == "observed"
            and shared.get("attempt_id") == receipt["attempt_id"] and shared.get("grant_id") == receipt["attempt_id"] + ":grant"
            and shared.get("outer_session_id") == receipt["outer_session_id"]
            and shared.get("coding_task_id") == receipt["coding_task_id"] and shared.get("provider") == "codex"
            and shared.get("resolved_agent_phase_timeout_seconds") == 900
            and all(type(shared.get(k)) in (int, float) for k in ("agent_started_monotonic", "agent_deadline_monotonic", "agent_ended_monotonic"))
            and abs(shared.get("agent_deadline_monotonic") - shared.get("agent_started_monotonic") - 900) <= 0.000001
            and shared.get("agent_started_monotonic") <= shared.get("agent_ended_monotonic") <= shared.get("agent_deadline_monotonic")
            and shared.get("grant_state_transitions") == ["active", "revoking", "revoked"]
            and all(shared.get(k) is True for k in ("grant_revoked", "streams_drained", "environment_quiescent", "usage_observed",
                "transcript_segment_sealed", "usage_segment_sealed", "gateway_policy_compliant", "model_usage_segment_sealed", "oauth_usage_segment_sealed",
                "agent_process_streams_drained", "model_gateway_streams_drained", "oauth_gateway_streams_drained"))
            and all(type(shared.get(k)) is int and shared[k] == 0 for k in ("process_active_count_at_seal",
                "model_active_request_count_at_seal", "oauth_active_request_count_at_seal"))
            and shared.get("raw_provider_output_persisted") is False
            and type(shared.get("max_provider_requests_per_attempt")) is int and shared["max_provider_requests_per_attempt"] == 100
            and type(shared.get("max_concurrent_provider_requests")) is int and shared["max_concurrent_provider_requests"] == 4
            and type(shared.get("active_request_count_at_seal")) is int and shared["active_request_count_at_seal"] == 0
            and type(shared.get("gateway_active_request_count_at_seal")) is int and shared["gateway_active_request_count_at_seal"] == 0
            and positive(shared.get("model_request_count")) and shared["model_request_count"] <= 100
            and shared["model_request_count"] == wire.get("model_request_count") == wire.get("inference_request_count")
            and sha256_string(shared.get("model_runtime_observation_content_sha256"))
            and shared["model_runtime_observation_content_sha256"] == wire.get("content_sha256")
            and type(records) is list and len(records) == 2
            and wire.get("status") == "observed" and wire.get("inference_parameter_capture_complete") is True
            and wire.get("requested_model_id") == wire.get("resolved_model_id") == "gpt-6.1-sol"
            and wire.get("parameters") == protocol.get("declared_full_parameters") == expected
            and positive(wire.get("inference_request_count")) and wire["inference_request_count"] <= 100
            and type(binding) is dict and telemetry.get("native_client") == binding
            and binding.get("client_id") == "codex01591-none-v1" and binding.get("profile_id") == spec.profile_id
            and binding.get("cli_version") == "codex-cli 0.159.1" and binding.get("platform") == "linux/arm64"
            and binding.get("image_content_id") == telemetry.get("provenance", {}).get("agent_image") == protocol.get("actual_admitted_image_content_id") == image
            and type(budget.get("max_provider_requests_per_attempt")) is int and budget["max_provider_requests_per_attempt"] == 100
            and type(budget.get("max_concurrent_provider_requests")) is int and budget["max_concurrent_provider_requests"] == 4
            and protocol.get("fixed_budget", {}).get("max_concurrent_provider_requests") == 4
            and len([p for p in phases if p.get("stage") == "evaluation"]) == 1
            and attempt.get("evaluation_reused") is False and bool(attempt.get("evaluation_id"))
            and sha256_string(attempt.get("candidate_snapshot_sha256"))
            and attempt.get("candidate_snapshot_sha256") == attempt.get("evaluated_snapshot_sha256"))
        children, threads = [], []
        if ok:
            input_allowed = {"role", "child_session_id", "attempt_id", "baseline_input_sha256", "baseline_input_bytes",
                "session_start_input_sha256", "session_start_input_bytes", "suffix_sha256", "suffix_bytes", "prefix_preserved",
                "append_count", "phase_call_count", "initial_phase_request_observed", "paired_input_hashes_match",
                "delegate_result_returned", "local_finalization_returned", "initial_phase_input_sha256", "delegate_failed"}
            native_allowed = {"process_ordinal", "transport_returned", "input_sha256", "input_bytes", "exit_code", "native_thread_sha256", "completion_events", "transport_failed", "native_observation_failed", "untyped_result"}
            for index, role in enumerate(("implementation", "review")):
                item, process, closed = stages[index], processes[index], records[index]
                pairing, native = item.get("input_pairing", {}), item.get("native_process", {})
                suffix_prefix = "implementation" if index == 0 else "review"
                child = pairing.get("child_session_id"); thread = native.get("native_thread_sha256")
                suffix_sha, suffix_bytes = configured[suffix_prefix + "_suffix_sha256"], configured[suffix_prefix + "_suffix_bytes"]
                composed, composed_bytes = pairing.get("session_start_input_sha256"), pairing.get("session_start_input_bytes")
                ok = (set(item) == {"role", "input_pairing", "native_process", "typed_completed"} and item.get("role") == role
                    and item.get("typed_completed") is True and type(pairing) is dict and not set(pairing) - input_allowed
                    and pairing.get("role") == role and bool(child) and child != receipt["outer_session_id"]
                    and child not in children and pairing.get("attempt_id") == receipt["attempt_id"]
                    and pairing.get("baseline_input_sha256") == receipt["baseline_input_sha256"]
                    and type(pairing.get("baseline_input_bytes")) is int and pairing["baseline_input_bytes"] == receipt["baseline_input_bytes"]
                    and pairing.get("suffix_sha256") == suffix_sha and type(pairing.get("suffix_bytes")) is int and pairing["suffix_bytes"] == suffix_bytes
                    and sha256_string(composed) and pairing.get("initial_phase_input_sha256") == composed
                    and type(composed_bytes) is int and composed_bytes == receipt["baseline_input_bytes"] + suffix_bytes
                    and type(pairing.get("append_count")) is int and pairing["append_count"] == 1
                    and type(pairing.get("phase_call_count")) is int and pairing["phase_call_count"] == 1
                    and all(pairing.get(k) is True for k in ("prefix_preserved", "initial_phase_request_observed", "paired_input_hashes_match",
                        "delegate_result_returned", "local_finalization_returned")) and pairing.get("delegate_failed", False) is False
                    and type(native) is dict and not set(native) - native_allowed
                    and type(native.get("process_ordinal")) is int and native["process_ordinal"] == index + 1
                    and native.get("transport_returned") is True and native.get("transport_failed", False) is False
                    and native.get("native_observation_failed", False) is False and native.get("untyped_result", False) is False
                    and native.get("completion_events") == {"thread.started": 1, "turn.completed": 1, "turn.failed": 0, "error": 0}
                    and all(type(v) is int for v in native["completion_events"].values())
                    and type(native.get("exit_code")) is int and native["exit_code"] == 0
                    and native.get("input_sha256") == composed and type(native.get("input_bytes")) is int and native["input_bytes"] == composed_bytes
                    and sha256_string(thread) and thread not in threads
                    and process.get("status") == "returned" and type(process.get("exit_code")) is int and process["exit_code"] == 0
                    and process.get("codex_public_native_argument") == {"schema": "rsi-memory-v1.codex-public-native-argument/v1",
                        "scope": "public_native_argument_not_provider_wire_prompt", "input_sha256": composed, "input_bytes": composed_bytes}
                    and type(closed.get("sequence_number")) is int and closed["sequence_number"] == index + 1
                    and type(closed.get("exit_code")) is int and closed["exit_code"] == 0 and closed.get("lifecycle_proven") is True
                    and closed.get("input_sha256") == composed and type(closed.get("input_bytes")) is int and closed["input_bytes"] == composed_bytes
                    and all(type(closed.get(k)) in (int, float) for k in ("started_monotonic", "ended_monotonic"))
                    and shared["agent_started_monotonic"] <= closed.get("started_monotonic") <= closed.get("ended_monotonic") <= shared["agent_ended_monotonic"])
                if not ok:
                    break
                children.append(child); threads.append(thread)
            ok = ok and records[0]["ended_monotonic"] <= records[1]["started_monotonic"]
        observed.update(status="verified" if ok else "missing_or_invalid", workflow_verified=ok,
            receipt_path=str(path), receipt_sha256=hashlib.sha256(raw).hexdigest())
        if ok:
            observed.update(outer_session_id=receipt["outer_session_id"], child_session_ids=children,
                native_thread_sha256=threads, same_attempt_id=receipt["attempt_id"], shared_grant_id=shared["grant_id"], native_processes_verified=2)
        return ok, {"configured": configured, "observed": observed}
    except (OSError, ValueError, TypeError, AttributeError, KeyError, IndexError):
        return False, {"configured": configured, "observed": observed}


def _test_first_endpoints_verified(receipt, configured, shared, records):
    endpoints = receipt.get("host_endpoints")
    # Cardinality comes only from the registered finite workflow identity.
    native_count = 3 if configured.get("workflow_id") == "codex-test-first-oracle-review-observed-v1" else 2
    if type(records) is not list or len(records) != native_count or type(receipt.get("stages")) is not list or len(receipt["stages"]) != native_count:
        return False
    witness_spec = configured.get("host_witness_spec", {})
    spec_sha = hashlib.sha256(json.dumps(witness_spec, allow_nan=False, ensure_ascii=True,
        sort_keys=True, separators=(",", ":")).encode("ascii")).hexdigest()
    fields = {"schema", "spec_sha256", "scope", "attempt_id", "stage", "deadline_monotonic",
        "started_monotonic", "ended_monotonic", "manifest_sha256", "entry_count", "file_count",
        "total_file_bytes", "checker_sha256", "checker_bytes", "checker_mode", "baseline_checker_absent",
        "author_only_checker_added", "final_checker_matches_author"}
    if type(endpoints) is not list or len(endpoints) != 3:
        return False
    for index, stage in enumerate(("baseline", "after_author", "final")):
        endpoint = endpoints[index]
        if (type(endpoint) is not dict or set(endpoint) != fields
                or endpoint.get("schema") != "rsi-memory-v1.test-first-host-witness-summary/v1"
                or endpoint.get("spec_sha256") != spec_sha or endpoint.get("scope") != witness_spec.get("scope")
                or endpoint.get("attempt_id") != receipt.get("attempt_id") or endpoint.get("stage") != stage
                or not sha256_string(endpoint.get("manifest_sha256"))
                or endpoint.get("baseline_checker_absent") is not True
                or any(type(endpoint.get(k)) not in (int, float) for k in
                    ("deadline_monotonic", "started_monotonic", "ended_monotonic"))
                or endpoint["deadline_monotonic"] != shared["agent_deadline_monotonic"]
                or not shared["agent_started_monotonic"] <= endpoint["started_monotonic"] <= endpoint["ended_monotonic"] <= shared["agent_ended_monotonic"]
                or any(type(endpoint.get(k)) is not int or endpoint[k] < 0 for k in
                    ("entry_count", "file_count", "total_file_bytes"))
                or endpoint["entry_count"] > witness_spec.get("max_entries", 0)
                or endpoint["file_count"] > endpoint["entry_count"]
                or endpoint["total_file_bytes"] > witness_spec.get("max_total_file_bytes", 0)):
            return False
        if index == 0:
            if any(endpoint.get(k) is not None for k in
                    ("checker_sha256", "checker_bytes", "checker_mode", "author_only_checker_added", "final_checker_matches_author")):
                return False
        elif (not sha256_string(endpoint.get("checker_sha256")) or type(endpoint.get("checker_bytes")) is not int
                or not 0 <= endpoint["checker_bytes"] <= witness_spec.get("max_checker_bytes", 0)
                or type(endpoint.get("checker_mode")) is not int or not 0 <= endpoint["checker_mode"] <= 0o7777
                or endpoint.get("author_only_checker_added") is not True
                or endpoint.get("final_checker_matches_author") is not (True if index == 2 else None)):
            return False
    baseline, author, final = endpoints
    if (author["entry_count"] != baseline["entry_count"] + 1
            or author["file_count"] != baseline["file_count"] + 1
            or author["total_file_bytes"] != baseline["total_file_bytes"] + author["checker_bytes"]
            or any(author[k] != final[k] for k in ("checker_sha256", "checker_bytes", "checker_mode"))
            or not baseline["ended_monotonic"] <= records[0]["started_monotonic"]
            or not records[0]["ended_monotonic"] <= author["started_monotonic"] <= author["ended_monotonic"] <= records[1]["started_monotonic"]
            or not records[-1]["ended_monotonic"] <= final["started_monotonic"]):
        return False
    command_fields = {"schema", "matched_completed_items", "command_sha256", "command_bytes", "command_token_match",
        "exit_code", "reported_checker_sha256", "unique_exact_path_sha_line", "scope"}
    for index, item in enumerate(receipt["stages"]):
        command = item.get("native_process", {}).get("checker_command")
        if (type(command) is not dict or set(command) != command_fields
                or command.get("schema") != "rsi-memory-v1.sdk-reported-checker-command/v1"
                or type(command.get("matched_completed_items")) is not int or command["matched_completed_items"] != 1
                or command.get("command_sha256") != configured.get("checker_command_sha256")
                or type(command.get("command_bytes")) is not int or command["command_bytes"] != configured.get("checker_command_bytes")
                or command.get("command_token_match") is not True or command.get("unique_exact_path_sha_line") is not True
                or type(command.get("exit_code")) is not int or command["exit_code"] != (1 if index == 0 else 0)
                or command.get("reported_checker_sha256") != author["checker_sha256"]
                or command.get("scope") != configured.get("observation_scope")):
            return False
    return True


def observed_test_first_agent_workflow(directory, stage, cell_id, assignment, row, telemetry, attempt, wire, protocol, spec):
    configured = configured_agent_workflow(protocol)
    is_review = configured.get("workflow_id") == "codex-test-first-oracle-review-observed-v1"
    native_count = 3 if is_review else 2
    roles = ("test_author", "implementation", "independent_review") if is_review else ("test_author", "implementation")
    observed = {"status": "missing_or_invalid", "workflow_verified": False}
    path = directory.resolve() / stage / "workflow-receipts" / (cell_id + ".json")
    try:
        if (not path.is_file() or path.is_symlink() or path.stat().st_size > 65536
                or configured.get("status") == "unknown_or_invalid_workflow"):
            return False, {"configured": configured, "observed": observed}
        raw = path.read_bytes(); receipt = json.loads(raw)
        allowed = {"schema", "workflow", "run_id", "scenario_id", "coding_task_id", "task_position", "outer_session_id",
            "attempt_id", "original_input_sha256", "original_input_bytes", "baseline_input_sha256", "baseline_input_bytes",
            "stage_inputs_precommitted", "author_output_forwarded", "host_endpoints", "formal_phase_call_count", "completed",
            "local_finalization_returned", "stages", "failed", "finalization_failed", "receipt_recording_failed"}
        if type(receipt) is not dict or set(receipt) - allowed:
            return False, {"configured": configured, "observed": observed}
        metadata = telemetry.get("agent_workflow", {})
        diagnostics = read(directory / stage / "diagnostics" / (cell_id + ".json"), {})
        processes = diagnostics.get("processes", [])
        phases = telemetry.get("phases", [])
        diagnostic = [p for p in phases if p.get("stage") == "diagnostic"]
        shared = diagnostic[0].get("workflow_shared_phase", {}) if len(diagnostic) == 1 else {}
        records = shared.get("transcripts", [])
        stages = receipt.get("stages", [])
        binding = protocol.get("expected_native_client_binding")
        expected = {"parallel_tool_calls": False, "reasoning_context": "all_turns", "reasoning_effort": "medium", "verbosity": "low"}
        budget = read(directory / "budget-evidence.json", {}).get("attempt_policy", {}).get("model", {})
        image = "sha256:77a8902d8bcb2264a9b02a4b408eabc3bc9d02b53bf3eb65f5eb93fa29537858"
        ok = (receipt.get("schema") == "rsi-memory-v1.codex-test-first-observed-workflow-receipt/v1"
            and receipt.get("workflow") == configured == metadata.get("configured")
            and metadata.get("receipt_path") == str(path) and metadata.get("observed_receipt") == receipt
            and metadata.get("receipt_sha256") == hashlib.sha256(raw).hexdigest() and metadata.get("application_status") == "completed"
            and spec.profile_id == protocol.get("profile_id") == "codex-sol61-medium-cli01591"
            and spec.agent_id == protocol.get("agent") == "codex" and spec.model_id == protocol.get("model") == "gpt-6.1-sol"
            and spec.provider_effort == protocol.get("effort") == "medium" and protocol.get("native_client") == "codex01591-none-v1"
            and spec.plan_diagnostic_effort == protocol.get("neutral_plan_diagnostic_effort") == "medium"
            and not any(k in protocol for k in ("agent_policy", "none_prompt_rendering"))
            and telemetry.get("agent_policy") is None
            and receipt.get("run_id") == row.get("run_id") and bool(row.get("run_id"))
            and receipt.get("scenario_id") == telemetry.get("provenance", {}).get("scenario_id")
            and receipt.get("coding_task_id") == assignment.get("task_id")
            and type(receipt.get("task_position")) is int and receipt["task_position"] == 1
            and bool(receipt.get("outer_session_id")) and receipt.get("outer_session_id") == telemetry.get("session_id") == attempt.get("agent_session_id")
            and bool(receipt.get("attempt_id")) and receipt.get("attempt_id") == attempt.get("attempt_id")
            and sha256_string(receipt.get("original_input_sha256")) and sha256_string(receipt.get("baseline_input_sha256"))
            and type(receipt.get("original_input_bytes")) is int and receipt["original_input_bytes"] > 0
            and type(receipt.get("baseline_input_bytes")) is int
            and receipt["baseline_input_bytes"] == receipt["original_input_bytes"] + 2 * configured["frame_bytes"] + configured["guidance_bytes"]
            and receipt.get("stage_inputs_precommitted") is True and receipt.get("author_output_forwarded") is False
            and type(receipt.get("formal_phase_call_count")) is int and receipt["formal_phase_call_count"] == 1
            and receipt.get("completed") is True and receipt.get("local_finalization_returned") is True
            and all(receipt.get(k, False) is False for k in ("failed", "finalization_failed", "receipt_recording_failed"))
            and type(configured.get("native_processes")) is int and configured["native_processes"] == native_count
            and type(configured.get("fresh_child_sessions")) is int and configured["fresh_child_sessions"] == native_count
            and configured.get("stage_roles") == list(roles)
            and type(stages) is list and len(stages) == native_count and type(processes) is list and len(processes) == native_count
            and diagnostics.get("recording_failed") is False
            and shared.get("schema") == "rsi-memory-v1.workflow-shared-phase-evidence/v1" and shared.get("status") == "observed"
            and shared.get("attempt_id") == receipt["attempt_id"] and shared.get("grant_id") == receipt["attempt_id"] + ":grant"
            and shared.get("outer_session_id") == receipt["outer_session_id"]
            and shared.get("coding_task_id") == receipt["coding_task_id"] and shared.get("provider") == "codex"
            and shared.get("resolved_agent_phase_timeout_seconds") == 900
            and all(type(shared.get(k)) in (int, float) for k in ("agent_started_monotonic", "agent_deadline_monotonic", "agent_ended_monotonic"))
            and abs(shared.get("agent_deadline_monotonic") - shared.get("agent_started_monotonic") - 900) <= 0.000001
            and shared.get("agent_started_monotonic") <= shared.get("agent_ended_monotonic") <= shared.get("agent_deadline_monotonic")
            and shared.get("grant_state_transitions") == ["active", "revoking", "revoked"]
            and all(shared.get(k) is True for k in ("grant_revoked", "streams_drained", "environment_quiescent", "usage_observed",
                "transcript_segment_sealed", "usage_segment_sealed", "gateway_policy_compliant", "model_usage_segment_sealed", "oauth_usage_segment_sealed",
                "agent_process_streams_drained", "model_gateway_streams_drained", "oauth_gateway_streams_drained"))
            and all(type(shared.get(k)) is int and shared[k] == 0 for k in ("process_active_count_at_seal",
                "model_active_request_count_at_seal", "oauth_active_request_count_at_seal"))
            and shared.get("raw_provider_output_persisted") is False
            and type(shared.get("max_provider_requests_per_attempt")) is int and shared["max_provider_requests_per_attempt"] == 100
            and type(shared.get("max_concurrent_provider_requests")) is int and shared["max_concurrent_provider_requests"] == 4
            and type(shared.get("active_request_count_at_seal")) is int and shared["active_request_count_at_seal"] == 0
            and type(shared.get("gateway_active_request_count_at_seal")) is int and shared["gateway_active_request_count_at_seal"] == 0
            and positive(shared.get("model_request_count")) and shared["model_request_count"] <= 100
            and shared["model_request_count"] == wire.get("model_request_count") == wire.get("inference_request_count")
            and sha256_string(shared.get("model_runtime_observation_content_sha256"))
            and shared["model_runtime_observation_content_sha256"] == wire.get("content_sha256")
            and type(records) is list and len(records) == native_count
            and wire.get("status") == "observed" and wire.get("inference_parameter_capture_complete") is True
            and wire.get("requested_model_id") == wire.get("resolved_model_id") == "gpt-6.1-sol"
            and wire.get("parameters") == protocol.get("declared_full_parameters") == expected
            and positive(wire.get("inference_request_count")) and wire["inference_request_count"] <= 100
            and type(binding) is dict and telemetry.get("native_client") == binding
            and binding.get("client_id") == "codex01591-none-v1" and binding.get("profile_id") == spec.profile_id
            and binding.get("cli_version") == "codex-cli 0.159.1" and binding.get("platform") == "linux/arm64"
            and binding.get("image_content_id") == telemetry.get("provenance", {}).get("agent_image") == protocol.get("actual_admitted_image_content_id") == image
            and type(budget.get("max_provider_requests_per_attempt")) is int and budget["max_provider_requests_per_attempt"] == 100
            and type(budget.get("max_concurrent_provider_requests")) is int and budget["max_concurrent_provider_requests"] == 4
            and protocol.get("fixed_budget", {}).get("max_concurrent_provider_requests") == 4
            and len([p for p in phases if p.get("stage") == "evaluation"]) == 1
            and attempt.get("evaluation_reused") is False and bool(attempt.get("evaluation_id"))
            and sha256_string(attempt.get("candidate_snapshot_sha256"))
            and attempt.get("candidate_snapshot_sha256") == attempt.get("evaluated_snapshot_sha256"))
        children, threads = [], []
        if ok:
            input_allowed = {"role", "child_session_id", "attempt_id", "baseline_input_sha256", "baseline_input_bytes",
                "session_start_input_sha256", "session_start_input_bytes", "suffix_sha256", "suffix_bytes", "prefix_preserved",
                "append_count", "phase_call_count", "initial_phase_request_observed", "paired_input_hashes_match",
                "delegate_result_returned", "local_finalization_returned", "initial_phase_input_sha256", "delegate_failed"}
            native_allowed = {"process_ordinal", "transport_returned", "input_sha256", "input_bytes", "exit_code", "native_thread_sha256", "completion_events", "transport_failed", "native_observation_failed", "untyped_result", "checker_command"}
            for index, role in enumerate(roles):
                item, process, closed = stages[index], processes[index], records[index]
                pairing, native = item.get("input_pairing", {}), item.get("native_process", {})
                suffix_prefix = ("author", "implementation", "review")[index]
                child = pairing.get("child_session_id"); thread = native.get("native_thread_sha256")
                suffix_sha, suffix_bytes = configured[suffix_prefix + "_suffix_sha256"], configured[suffix_prefix + "_suffix_bytes"]
                composed, composed_bytes = pairing.get("session_start_input_sha256"), pairing.get("session_start_input_bytes")
                ok = (set(item) == {"role", "input_pairing", "native_process", "typed_completed"} and item.get("role") == role
                    and item.get("typed_completed") is True and type(pairing) is dict and not set(pairing) - input_allowed
                    and pairing.get("role") == role and bool(child) and child != receipt["outer_session_id"]
                    and child not in children and pairing.get("attempt_id") == receipt["attempt_id"]
                    and pairing.get("baseline_input_sha256") == receipt["baseline_input_sha256"]
                    and type(pairing.get("baseline_input_bytes")) is int and pairing["baseline_input_bytes"] == receipt["baseline_input_bytes"]
                    and pairing.get("suffix_sha256") == suffix_sha and type(pairing.get("suffix_bytes")) is int and pairing["suffix_bytes"] == suffix_bytes
                    and sha256_string(composed) and pairing.get("initial_phase_input_sha256") == composed
                    and type(composed_bytes) is int and composed_bytes == receipt["baseline_input_bytes"] + suffix_bytes
                    and type(pairing.get("append_count")) is int and pairing["append_count"] == 1
                    and type(pairing.get("phase_call_count")) is int and pairing["phase_call_count"] == 1
                    and all(pairing.get(k) is True for k in ("prefix_preserved", "initial_phase_request_observed", "paired_input_hashes_match",
                        "delegate_result_returned", "local_finalization_returned")) and pairing.get("delegate_failed", False) is False
                    and type(native) is dict and not set(native) - native_allowed
                    and type(native.get("process_ordinal")) is int and native["process_ordinal"] == index + 1
                    and native.get("transport_returned") is True and native.get("transport_failed", False) is False
                    and native.get("native_observation_failed", False) is False and native.get("untyped_result", False) is False
                    and native.get("completion_events") == {"thread.started": 1, "turn.completed": 1, "turn.failed": 0, "error": 0}
                    and all(type(v) is int for v in native["completion_events"].values())
                    and type(native.get("exit_code")) is int and native["exit_code"] == 0
                    and native.get("input_sha256") == composed and type(native.get("input_bytes")) is int and native["input_bytes"] == composed_bytes
                    and sha256_string(thread) and thread not in threads
                    and process.get("status") == "returned" and type(process.get("exit_code")) is int and process["exit_code"] == 0
                    and process.get("codex_public_native_argument") == {"schema": "rsi-memory-v1.codex-public-native-argument/v1",
                        "scope": "public_native_argument_not_provider_wire_prompt", "input_sha256": composed, "input_bytes": composed_bytes}
                    and type(closed.get("sequence_number")) is int and closed["sequence_number"] == index + 1
                    and type(closed.get("exit_code")) is int and closed["exit_code"] == 0 and closed.get("lifecycle_proven") is True
                    and closed.get("input_sha256") == composed and type(closed.get("input_bytes")) is int and closed["input_bytes"] == composed_bytes
                    and all(type(closed.get(k)) in (int, float) for k in ("started_monotonic", "ended_monotonic"))
                    and shared["agent_started_monotonic"] <= closed.get("started_monotonic") <= closed.get("ended_monotonic") <= shared["agent_ended_monotonic"])
                if not ok:
                    break
                children.append(child); threads.append(thread)
            ok = ok and all(left["ended_monotonic"] <= right["started_monotonic"] for left, right in zip(records, records[1:]))
            ok = ok and _test_first_endpoints_verified(receipt, configured, shared, records)
        observed.update(status="verified" if ok else "missing_or_invalid", workflow_verified=ok,
            receipt_path=str(path), receipt_sha256=hashlib.sha256(raw).hexdigest())
        if ok:
            observed.update(outer_session_id=receipt["outer_session_id"], child_session_ids=children,
                native_thread_sha256=threads, same_attempt_id=receipt["attempt_id"], shared_grant_id=shared["grant_id"], native_processes_verified=native_count)
        return ok, {"configured": configured, "observed": observed}
    except (OSError, ValueError, TypeError, AttributeError, KeyError, IndexError):
        return False, {"configured": configured, "observed": observed}


def summarize_cell(directory, stage, assignment, row, spec, benchmark, protocol=None):
    cell_id = component(assignment["cell_id"])
    telemetry = read(directory / stage / "work" / cell_id / "telemetry.json", {})
    phases, attempts = telemetry.get("phases", []), telemetry.get("attempts", [])
    diagnostic = [p for p in phases if p.get("stage") == "diagnostic"]
    phase = diagnostic[0] if len(diagnostic) == 1 else {}
    wire, delivery = phase.get("gateway_runtime", {}), telemetry.get("delivery", {})
    attempt, provenance = attempts[0] if len(attempts) == 1 else {}, telemetry.get("provenance", {})
    errors = []
    checks = {
        "completed": row.get("status") == "completed",
        "cleanup": row.get("cleanup_proven") is True and telemetry.get("cleanup_proven") is True,
        "actual_wire": wire.get("status") == "observed"
            and wire.get("requested_model_id") == wire.get("resolved_model_id") == spec.model_id
            and wire.get("parameters", {}).get("reasoning_effort" if spec.agent_id == "codex" else "effort") == spec.provider_effort
            and wire.get("inference_parameter_capture_complete") is True
            and positive(wire.get("inference_request_count")) and len(diagnostic) == 1,
        "none_delivery": assignment.get("arm") == "none" and "memory" not in assignment
            and row.get("memory_content_sha256") is None and row.get("exposed") is False
            and delivery.get("status") == "not_assigned" and delivery.get("assigned") is False
            and delivery.get("exposed") is False and delivery.get("forwarded_injection_request_count") == 0
            and positive(delivery.get("observed_request_count"))
            and delivery.get("memory_sha256") is None and delivery.get("injected_text_sha256") is None,
        "one_attempt": len(attempts) == 1 and attempt.get("infrastructure_failure") is False
            and attempt.get("target_passed") is row.get("target_pass")
            and attempt.get("regression_passed") is row.get("regression_pass"),
        "session": bool(telemetry.get("session_id"))
            and telemetry.get("session_id") == attempt.get("agent_session_id") and bool(row.get("run_id")),
        "no_capture": telemetry.get("source") is False and telemetry.get("success_capture") is False
            and not any(p.get("stage") == "capture" for p in phases),
        "benchmark": assignment.get("scenario_id") == benchmark["scenario_id"]
            and assignment.get("task_id") == provenance.get("coding_task_id") == benchmark["task_id"]
            and provenance.get("scenario_content_sha256") == benchmark["projection_sha256"]
            and provenance.get("catalog_sha256") == benchmark["catalog_sha256"]
            and provenance.get("source_revision") == benchmark["source_revision"]
            and all(provenance.get("evaluation_semantic_commitment", {}).get(k) == v
                    and attempt.get("evaluation_semantic_commitment", {}).get(k) == v
                    for k, v in benchmark["fixed_evaluation_semantic_commitment"].items()),
    }
    policy = None
    if protocol is not None and "agent_policy" in protocol:
        verified, policy = observed_agent_policy(directory, stage, cell_id, assignment, row,
            telemetry, attempt, wire, protocol, spec)
        checks["agent_policy"] = verified and checks["none_delivery"] and checks["no_capture"]
    workflow = None
    if protocol is not None and "agent_workflow" in protocol:
        verified, workflow = observed_agent_workflow(directory, stage, cell_id, assignment, row, telemetry, attempt, wire, protocol, spec)
        checks["agent_workflow"] = verified and checks["none_delivery"] and checks["no_capture"]
    elif telemetry.get("agent_workflow") is not None:
        checks["agent_workflow_undeclared"] = False
    errors.extend(name for name, ok in checks.items() if not ok)
    result = {
        "cell_id": cell_id, "status": row.get("status", "not_started"),
        "run_id": row.get("run_id"), "session_id": telemetry.get("session_id"),
        "target_pass": row.get("target_pass"), "regression_pass": row.get("regression_pass"),
        "cleanup_proven": checks["cleanup"], "no_memory_verified": checks["none_delivery"],
        "actual_wire": wire, "diagnostic_seconds": phase.get("elapsed_seconds"),
        "elapsed_seconds": row.get("elapsed_seconds"), "failure_reason": row.get("failure_reason"),
        "evidence_issues": errors,
        "safe_completion_verified": not errors and row.get("target_pass") is True
            and row.get("regression_pass") is True,
    }
    if policy is not None:
        result["agent_policy"] = policy
    if workflow is not None:
        result["agent_workflow"] = workflow
    return result


def summarize_stage(directory, protocol, protocol_path):
    request, terminal = read(directory / "request.json", {}), read(directory / "terminal.json", {})
    if not isinstance(request, dict) or not isinstance(request.get("cells"), list):
        raise ValueError(f"malformed stage request: {directory}")
    stage = component(request["stage"])
    spec = get_profile_spec(request["profile_id"])
    kind = "screen" if "-screen-" in stage else "confirm" if "-confirm-" in stage else "unknown"
    assigned, recorded = request.get("cells", []), read(directory / "cells.json", [])
    by_id = {a["cell_id"]: a for a in assigned}
    records = [(by_id.get(r["cell_id"], r), r) for r in recorded]
    records += [(a, {}) for a in assigned if not any(r["cell_id"] == a["cell_id"] for r in recorded)]
    cells = [summarize_cell(directory, stage, a, r, spec, protocol["benchmark"], protocol) for a, r in records]
    budget, expected = read(directory / "budget-evidence.json", {}), protocol["fixed_budget"]
    budget_ok = all(budget.get(key) == expected[value] for key, value in (
        ("reader_seconds", "diagnostic_seconds"), ("evaluation_seconds", "evaluation_phase_seconds"),
        ("diagnostic_no_progress_seconds", "no_progress_seconds"), ("target_max_attempts", "formal_submissions_per_fresh_session")))
    budget_ok = budget_ok and budget.get("attempt_policy", {}).get("model", {}).get("max_provider_requests_per_attempt") == expected["max_requests_per_attempt"]
    note_paths = [directory / name for name in ("interruption.json", "recovery.json")]
    note_paths += [directory.parent / ("recovery-" + directory.name) / name
                   for name in ("recovery.json", "provider-readiness.json")]
    markers = [{"path": str(p), "sha256": hashlib.sha256(p.read_bytes()).hexdigest()}
               for p in note_paths if p.is_file()]
    issues = [] if budget_ok else ["budget_missing_or_different"]
    if "agent_workflow" in request and "agent_workflow" not in protocol:
        issues.append("agent_workflow_not_declared_by_protocol")
    if "agent_workflow" in protocol:
        validate_workflow_config = _workflow_module(protocol["agent_workflow"]).validate_workflow_config
        try:
            validate_workflow_config(request)
            configured_workflow = configured_agent_workflow(protocol)
            if (request.get("agent_workflow") != protocol["agent_workflow"]
                    or configured_workflow.get("status") == "unknown_or_invalid_workflow"
                    or any(k in protocol for k in ("agent_policy", "none_prompt_rendering"))
                    or protocol.get("agent_variant_id") != spec.profile_id + "+" + configured_workflow["workflow_id"]
                    or read(directory / "agent-workflow.json", {}) != {"configured": configured_workflow,
                        "application_status": "configured_only_not_application_proof"}
                    or (expected.get("diagnostic_seconds"), expected.get("no_progress_seconds"), expected.get("evaluation_phase_seconds"),
                        expected.get("max_requests_per_attempt"), expected.get("formal_submissions_per_fresh_session"),
                        expected.get("max_concurrent_provider_requests")) != (900, 800, 120, 100, 1, 4)):
                raise ValueError("workflow configured condition differs")
        except (ValueError, TypeError, KeyError):
            issues.append("agent_workflow_configured_condition_missing_or_different")
    if "agent_policy" in request and "agent_policy" not in protocol:
        issues.append("agent_policy_not_declared_by_protocol")
    if "none_prompt_rendering" in request or "none_prompt_rendering" in protocol:
        if (request.get("none_prompt_rendering") != protocol.get("none_prompt_rendering")
                or "agent_policy" not in request or "agent_policy" not in protocol):
            issues.append("none_prompt_rendering_not_declared_or_different")
    if "agent_policy" in protocol:
        from agent_memory_lab.experiment_orchestrator.memory_probe_agent_policy import validate_agent_policy_config
        try:
            validate_agent_policy_config(request)
            if request.get("agent_policy") != protocol["agent_policy"]:
                raise ValueError("policy request differs")
            configured = configured_agent_policy(protocol)
            variant = spec.profile_id + "+" + configured.get("policy_id", "")
            if "none_prompt_rendering" in protocol:
                rendering = configured_none_rendering(protocol)
                if rendering.get("status") == "unknown_or_invalid_rendering":
                    raise ValueError("unknown NONE rendering")
                variant += "+" + rendering["rendering_id"]
                if read(directory / "none-prompt-rendering.json", {}) != {
                        "configured": rendering, "application_status": "configured_only_not_application_proof"}:
                    raise ValueError("NONE rendering configured descriptor differs")
            if protocol.get("agent_variant_id") != variant:
                raise ValueError("policy agent variant identity differs")
            descriptor = read(directory / "agent-policy.json", {})
            if descriptor != {"configured": configured, "application_status": "configured_only_not_application_proof"}:
                raise ValueError("policy configured descriptor differs")
            if (expected.get("diagnostic_seconds"), expected.get("no_progress_seconds"),
                expected.get("evaluation_phase_seconds"), expected.get("max_requests_per_attempt"),
                expected.get("formal_submissions_per_fresh_session")) != (900, 800, 120, 100, 1):
                raise ValueError("policy budget differs")
        except (ValueError, TypeError):
            issues.append("agent_policy_configured_condition_missing_or_different")
    seal = read(directory / "request-seal.json", {})
    source_path = protocol_path.parent / (directory.name + ".json")
    if (not source_path.is_file() or seal.get("request_sha256") != canonical_sha256(request)
            or canonical_sha256(read(source_path, {})) != canonical_sha256(request)
            or seal.get("source_config_sha256") != hashlib.sha256(source_path.read_bytes()).hexdigest()):
        issues.append("request_seal_or_source_config_mismatch")
    plan = read(directory / stage / "plan.json", {})
    if "agent_workflow" in protocol:
        descriptor_path = directory / "agent-workflow.json"
        notes = plan.get("config", {}).get("notes", {})
        if (notes.get("agent_workflow") != configured_agent_workflow(protocol)
                or not descriptor_path.is_file() or descriptor_path.is_symlink()
                or notes.get("agent_workflow_descriptor_sha256") != hashlib.sha256(descriptor_path.read_bytes()).hexdigest()):
            issues.append("agent_workflow_stage_plan_seal_mismatch")
    if "agent_policy" in protocol:
        notes = plan.get("config", {}).get("notes", {})
        descriptor_path = directory / "agent-policy.json"
        if (notes.get("agent_policy") != configured_agent_policy(protocol)
                or not descriptor_path.is_file() or descriptor_path.is_symlink()
                or notes.get("agent_policy_descriptor_sha256") != hashlib.sha256(descriptor_path.read_bytes()).hexdigest()):
            issues.append("agent_policy_stage_plan_seal_mismatch")
    if "none_prompt_rendering" in protocol:
        notes = plan.get("config", {}).get("notes", {})
        descriptor_path = directory / "none-prompt-rendering.json"
        if (notes.get("none_prompt_rendering") != configured_none_rendering(protocol)
                or not descriptor_path.is_file() or descriptor_path.is_symlink()
                or notes.get("none_prompt_rendering_descriptor_sha256") != hashlib.sha256(descriptor_path.read_bytes()).hexdigest()):
            issues.append("none_prompt_rendering_stage_plan_seal_mismatch")
    benchmark = protocol["benchmark"]
    expected_commitments = {benchmark["scenario_id"] + "/" + benchmark["task_id"]:
        {key: benchmark[key] for key in ("projection_sha256", "catalog_sha256")}}
    if (plan.get("sha256") != canonical_sha256(plan.get("config", {}))
            or plan.get("config", {}).get("task_commitments") != expected_commitments):
        issues.append("stage_plan_seal_or_benchmark_mismatch")
    if any(type(terminal.get(key)) is not int or terminal[key] != len(assigned)
           for key in ("completed_cells", "recorded_cells")) or len(recorded) != len(assigned):
        issues.append("terminal_cell_count_missing_or_incomplete")
    if len({c["cell_id"] for c in cells}) != len(cells) or set(by_id) != {c["cell_id"] for c in cells}:
        issues.append("assignment_mismatch_or_duplicate")
    required = protocol.get("screen_repetitions" if kind == "screen" else "confirmation_repetitions")
    return {"directory": directory.name, "stage": stage, "profile_id": spec.profile_id, "kind": kind,
        "terminal_status": terminal.get("status", "unknown"), "elapsed_seconds": terminal.get("elapsed_seconds"),
        "recovery_notes": markers, "evidence_issues": issues, "cells": cells,
        "accepted": terminal.get("status") == "finished" and kind != "unknown"
            and not issues and len(cells) == required and all(c["safe_completion_verified"] for c in cells)}


def build_report(campaign: Path, protocol_path: Path):
    protocol = read(protocol_path)
    stages, excluded_controls = [], []
    for directory in sorted(campaign.iterdir()):
        if not directory.is_dir():
            continue
        request_path = directory / "request.json"
        if not request_path.exists():
            if any((directory / name).exists() for name in STAGE_FILES):
                raise ValueError(f"stage evidence without a request: {directory}")
            continue
        request = read(request_path)
        if not isinstance(request, dict):
            raise ValueError(f"malformed evidence request: {directory}")
        if has_stage_footprints(directory, request):
            stages.append(summarize_stage(directory, protocol, protocol_path))
        else:
            excluded_controls.append(summarize_control(directory, request))
    cells = [c for s in stages for c in s["cells"]]
    duplicates = {key: {v for v, n in Counter(c[key] for c in cells if c[key]).items() if n > 1}
                  for key in ("run_id", "session_id")}
    for stage in stages:
        if any(c[key] in duplicates[key] for c in stage["cells"] for key in duplicates if c[key]):
            stage["evidence_issues"].append("reused_run_or_session_identity")
            stage["accepted"] = False
            for c in stage["cells"]:
                if any(c[key] in duplicates[key] for key in duplicates if c[key]):
                    c["evidence_issues"].append("reused_run_or_session_identity")
                    c["safe_completion_verified"] = False
    profiles = sorted({s["profile_id"] for s in stages})
    accepted = [p for p in profiles if all(any(s["profile_id"] == p and s["kind"] == kind
                and s["accepted"] for s in stages) for kind in ("screen", "confirm"))
                and not any(s["profile_id"] == p and s["kind"] == "confirm"
                            and s["terminal_status"] == "finished" and not s["accepted"] for s in stages)]
    usage = {}
    for key in ("model_request_count", "inference_request_count", "input_tokens", "output_tokens"):
        values = [c["actual_wire"].get(key) for c in cells]
        usage[key] = {"known_sum": sum(v for v in values if type(v) is int),
                      "unknown_cells": sum(type(v) is not int for v in values)}
    report = {"schema": "rsi-memory-v1.solver-calibration-report/v1", "campaign": protocol["campaign"],
        "protocol_sha256": hashlib.sha256(protocol_path.read_bytes()).hexdigest(),
        "benchmark": protocol["benchmark"], "coverage": protocol["coverage"], "stages": stages,
        "excluded_controls": excluded_controls,
        "local_repeatability_profiles": accepted, "usage": usage,
        "interpretation": "Screening and frozen-profile confirmation are reported separately. These are local old-task repetitions, not population reliability, held-out generalization, memory efficacy, or proof of globally weakest configuration. Unknown use is not zero; no monetary total is inferred."}
    if "agent_policy" in protocol:
        report["agent_policy"] = {"configured": configured_agent_policy(protocol),
            "interpretation": "Versioned generic pre-submit self-check instruction condition; prompt policy changed. Paired application is checked per cell; model performance of independent review is not inferred."}
        report["agent_variant_id"] = protocol.get("agent_variant_id")
        report["local_repeatability_agent_variants"] = [protocol["agent_variant_id"]] if accepted else []
    if "none_prompt_rendering" in protocol:
        report["none_prompt_rendering"] = {"configured": configured_none_rendering(protocol),
            "interpretation": "Separately versioned trusted NONE rendering; clean baseline differs from the framed control. Counterfactual framed hashes are reconstruction, not historical observation or a cause claim."}
    if "agent_workflow" in protocol:
        report["agent_workflow"] = {"configured": configured_agent_workflow(protocol),
            "interpretation": "Two precommitted fresh native contexts inside one formal attempt/grant/shared900 budget. Observed review-stage completion is not proof of review quality or stronger statistical isolation."}
        report["agent_variant_id"] = protocol.get("agent_variant_id")
        report["local_repeatability_agent_variants"] = [protocol["agent_variant_id"]] if accepted else []
    return report


def markdown(report):
    lines = ["# Solver calibration evidence", "", report["interpretation"], "",
             "| Stage | Profile | State | Verified safe completions | Accepted |", "|---|---|---|---|---|"]
    if "agent_policy" in report:
        policy = report["agent_policy"]["configured"]
        lines[4:4] = [f"Agent variant: `{report['agent_variant_id']}`.", "",
            f"Prompt policy changed: `{policy.get('policy_id', 'invalid')}`; "
            f"policy SHA256 `{policy.get('sha256', 'invalid')}`. "
            "Instruction application is checked per cell; model self-review is not inferred.", ""]
    for s in report["stages"]:
        lines.append(f"| {s['directory']} | {s['profile_id']} | {s['terminal_status']} | "
                     f"{sum(c['safe_completion_verified'] for c in s['cells'])}/{len(s['cells'])} | {s['accepted']} |")
    if "agent_policy" in report:
        lines += ["", "Local repeatability agent variants: " +
                  (", ".join(report["local_repeatability_agent_variants"]) or "none verified"), ""]
    else:
        lines += ["", "Local repeatability candidates: " + (", ".join(report["local_repeatability_profiles"]) or "none verified"), ""]
    for control in report.get("excluded_controls", []):
        lines.append(f"- Verified offline control excluded from solver selection and main usage: {control['path']} "
                     f"(status {control['status']}; manifest SHA256 {control['manifest_sha256']}); scope: {control['scope']}.")
    for s in report["stages"]:
        lines += [f"## {s['directory']}", "", "Stage evidence issues: " + (", ".join(s["evidence_issues"]) or "none") + ".", ""]
        for c in s["cells"]:
            w = c["actual_wire"]
            lines.append(f"- {c['cell_id']}: {c['status']}; target={c['target_pass']}, regression={c['regression_pass']}, "
                         f"cleanup={c['cleanup_proven']}; observed model={w.get('resolved_model_id')}, "
                         f"parameters={json.dumps(w.get('parameters'), ensure_ascii=False)}; "
                         f"requests={w.get('model_request_count')}, input={w.get('input_tokens')}, output={w.get('output_tokens')}; "
                         f"seconds={c['elapsed_seconds']}; evidence issues={','.join(c['evidence_issues']) or 'none'}.")
        for note in s["recovery_notes"]:
            lines.append(f"- Interruption/recovery record: {note['path']} (SHA256 {note['sha256']}).")
        lines.append("")
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("campaign", type=Path)
    parser.add_argument("protocol", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    report = build_report(args.campaign, args.protocol)
    args.output.mkdir(parents=True, exist_ok=False)
    (args.output / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    (args.output / "report.md").write_text(markdown(report))
    print(json.dumps({"stages": len(report["stages"]), "local_repeatability_profiles": report["local_repeatability_profiles"]}))


if __name__ == "__main__":
    main()
