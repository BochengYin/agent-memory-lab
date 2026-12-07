"""Attach verified, bounded public source-tool observations to writer evidence.

This reads only the recorder's allowlisted JSON projection, never raw CLI,
stderr, reasoning or evaluator output. A caller-held index commitment is
required: the original recorder index has no independent run/session signature.
"""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path

from agent_memory_lab.experiment_orchestrator import memory_probe_writer_evidence as safe
from agent_memory_lab.experiment_orchestrator.memory_probe_memory import read_memory_card
from agent_memory_lab.experiment_orchestrator.memory_probe_writer import source_evidence_bytes
from tools.rsi_memory_study.source_evidence import (
    SourceEvidenceError, _sealed_stage, build_source_evidence,
)

MAX_EXPORT_BYTES = 64 * 1024
MAX_EXPORT_RECORDS = 64
MAX_EXPORT_FIELD_BYTES = 4096
_SCHEMA = "agent-memory-lab.pandas-public-tool-trace/v1"
_HELPERS = {"run_stage.py", "profiles.py", "diagnostics.py", "source_evidence.py", "source_trace.py"}
_TRACE_HELPER_INVENTORIES = (
    frozenset(_HELPERS),
    frozenset(_HELPERS | {"mechanisms.py"}),
    frozenset(_HELPERS | {"mechanisms.py", "equality_curriculum.py"}),
    frozenset(_HELPERS | {"mechanisms.py", "task_environment.py"}),
)
_OMISSIONS = {"oversized_event", "malformed_event", "entry_rejected", "observation_failed",
    "tool_schema_invalid", "tool_payload_unavailable", "change_count_limit",
    "record_count_limit", "turn_byte_limit"}


def _require(condition: bool, reason: str):
    if not condition:
        raise SourceEvidenceError(reason)


def _int(value, minimum=0, maximum=2**63 - 1):
    return type(value) is int and minimum <= value <= maximum


def _without_text(value):
    if type(value) is dict:
        return {key: _without_text(item) for key, item in value.items() if key != "text"}
    if type(value) is list:
        return [_without_text(item) for item in value]
    return value


def _field(value: dict, limit: int) -> dict:
    _require(type(value) is dict and set(value) == {
        "text", "sha256", "original_bytes", "retained_bytes", "truncated"}, "invalid tool text projection")
    text = value["text"]
    _require(type(text) is str and isinstance(value["sha256"], str)
             and safe._HASH.fullmatch(value["sha256"])
             and _int(value["original_bytes"]) and _int(value["retained_bytes"], maximum=limit)
             and type(value["truncated"]) is bool, "invalid tool text metadata")
    raw = text.encode("utf-8")
    _require(len(raw) == value["retained_bytes"] <= value["original_bytes"]
             and value["truncated"] is (value["original_bytes"] > limit), "tool text byte counts differ")
    if not value["truncated"]:
        _require(value["sha256"] == safe._sha(raw), "tool text hash differs")
    retained = raw[:MAX_EXPORT_FIELD_BYTES].decode("utf-8", errors="ignore")
    return {**value, "text": retained, "retained_bytes": len(retained.encode("utf-8")),
            "truncated": value["truncated"] or len(raw) > MAX_EXPORT_FIELD_BYTES,
            "recorder_retained_bytes": len(raw), "recorder_truncated": value["truncated"]}


def _record(value: dict, limit: int) -> dict:
    _require(type(value) is dict, "invalid public tool record")
    common = {"event", "kind", "source_line", "process_number"}
    _require(common.issubset(value)
             and value["event"] in ("item.started", "item.updated", "item.completed")
             and value["kind"] in ("command_execution", "file_change")
             and _int(value["source_line"], 1) and _int(value["process_number"], 1)
             and ("status" not in value or value["status"] in
                  ("in_progress", "completed", "failed", "declined")), "invalid public tool envelope")
    result = {key: value[key] for key in common}
    if "status" in value:
        result["status"] = value["status"]
    if value["kind"] == "command_execution":
        _require(not set(value) - common - {"status", "command", "aggregated_output", "exit_code"}
                 and ("command" in value or "aggregated_output" in value), "non-whitelisted tool field")
        for key in ("command", "aggregated_output"):
            if key in value:
                result[key] = _field(value[key], limit)
        if "exit_code" in value:
            _require(value["exit_code"] is None or type(value["exit_code"]) is int, "invalid tool exit code")
            result["exit_code"] = value["exit_code"]
    else:
        changes = value.get("changes")
        _require(not set(value) - common - {"status", "changes"}
                 and type(changes) is list and len(changes) <= 128, "invalid file-change projection")
        result["changes"] = []
        for change in changes:
            _require(type(change) is dict and set(change) == {"path", "kind"}
                     and change["kind"] in ("add", "delete", "update"), "invalid file-change field")
            result["changes"].append({"kind": change["kind"], "path": _field(change["path"], limit)})
    return result


def _limits(attempts: int) -> dict:
    return {"max_diagnostic_phases": attempts, "max_records_per_phase": 128,
        "max_total_records": attempts * 128, "max_phase_bytes": 256 * 1024,
        "max_total_tool_file_bytes": attempts * 256 * 1024,
        "max_index_bytes": attempts * 256 * 1024 + 64 * 1024, "max_field_bytes": 8192}


def _tools(root: Path, cell: dict, base: dict, expected_index: str, allow_legacy: bool) -> dict:
    _require(isinstance(expected_index, str) and safe._HASH.fullmatch(expected_index),
             "caller trace-index commitment is required")
    request, stage = _sealed_stage(root, cell, base["source"]["request_sha256"])
    _require(request.get("source_trace") is True
             and all(row.get("role") == "source" for row in request["cells"]), "source trace was not opted in")
    terminal = safe._json(root, "terminal.json")
    _require(terminal.get("status") == "finished"
             and _int(terminal.get("completed_cells"), 1, 12)
             and _int(terminal.get("recorded_cells"), 1, 12)
             and terminal.get("completed_cells") == terminal.get("recorded_cells") == len(request["cells"]),
             "source stage is not completely terminal")
    seal = safe._json(root, "request-seal.json")
    helpers = seal.get("execution_helpers")
    # _sealed_stage already verifies the exact request-specific inventory,
    # environment/package admission and every archived helper commitment.
    # Retain only these explicit trace-capable histories, never an open superset.
    _require(seal.get("source_trace_enabled") is True and type(helpers) is dict
             and frozenset(helpers) in _TRACE_HELPER_INVENTORIES,
             "source trace implementation was not sealed")
    for name, digest in helpers.items():
        _require(type(digest) is str and safe._HASH.fullmatch(digest)
                 and safe._sha(safe._read(root, name, safe.MAX_FILE_BYTES)) == digest,
                 "frozen source helper hash differs")
    plan_raw = safe._read(root, "source-trace-plan.json", safe.MAX_JSON_BYTES)
    _require(safe._sha(plan_raw) == stage["config"]["notes"].get("source_trace_plan_sha256"),
             "source trace plan seal differs")
    plan = safe._json(root, "source-trace-plan.json")
    expected_cells = {row["cell_id"] for row in request["cells"]}
    _require(plan.get("schema") == "rsi-memory-v1.source-trace-plan/v1"
             and plan.get("enabled") is True and type(plan.get("cells")) is dict
             and set(plan["cells"]) == expected_cells, "source trace assignments differ")
    assignment = plan["cells"][cell["cell_id"]]
    prefix = f"{cell['stage']}/source-tools/{cell['cell_id']}"
    index_path = prefix + "/source-trace-index.json"
    limits = _limits(request["source_attempts"])
    _require(assignment == {"index": index_path, "limits": limits}
             and all(type(value) is int for value in assignment["limits"].values()),
             "source trace location or limits differ")
    index_raw = safe._read(root, index_path, limits["max_index_bytes"])
    _require(safe._sha(index_raw) == expected_index, "caller trace-index commitment differs")
    index = safe._json(root, index_path)
    expected_keys = {"schema", "role", "agent_protocol", "source_task", "source_learning_episodes",
        "diagnostic_phases_seen", "diagnostic_phases_observed", "skipped_phases", "limits",
        "observation_failed", "interpretation", "authoritative_test_results_collected",
        "capture_is_learning_episode", "trace"}
    identity = index.get("source_identity")
    if "source_identity" in index:
        _require(identity == {"run_id": cell["run_id"],
                             "agent_session_id": base["source"]["session_id"]},
                 "source trace run or session identity differs")
        identity_assurance = "recorded_run_and_session_match_with_caller_index_pin"
    else:
        _require(allow_legacy, "legacy task-bound trace requires explicit opt-in")
        identity_assurance = "legacy_task_path_and_caller_index_pin_only"
    phases = len(base["attempts"])
    _require(type(index) is dict and set(index) == expected_keys | ({"source_identity"} if identity is not None else set())
             and index["schema"] == "rsi-memory-v1.source-public-tools/v1"
             and index["role"] == "source" and index["agent_protocol"] == "codex_jsonl"
             and index["source_task"] == {"scenario_id": cell["scenario_id"], "coding_task_id": cell["task_id"]}
             and index["limits"] == limits and index["observation_failed"] is False
             and all(type(value) is int for value in index["limits"].values())
             and _int(index["source_learning_episodes"], 1, 1)
             and _int(index["diagnostic_phases_seen"], 1, request["source_attempts"])
             and _int(index["diagnostic_phases_observed"], 1, request["source_attempts"])
             and index["diagnostic_phases_seen"] == index["diagnostic_phases_observed"] == phases
             and index["capture_is_learning_episode"] is False
             and index["authoritative_test_results_collected"] is False
             and index["skipped_phases"] == {"capture": 1}
             and type(index["skipped_phases"]["capture"]) is int, "source trace lifecycle differs")
    trace = index["trace"]
    _require(type(trace) is dict and set(trace) == {"schema_version", "turns", "failures"}
             and trace["schema_version"] == _SCHEMA and trace["failures"] == {}
             and type(trace["turns"]) is list and len(trace["turns"]) == phases,
             "source trace is incomplete or degraded")
    result = {"schema": "rsi-memory-v1.writer-public-tools/v1",
        "evidence_kind": "untrusted_observed_public_source_tools_not_correctness_proof",
        "source_run_id": cell["run_id"], "source_session_id": base["source"]["session_id"],
        "identity_assurance": identity_assurance,
        "trace_index_sha256": expected_index, "source_trace_plan_sha256": safe._sha(plan_raw),
        "source_learning_episodes": 1, "formal_submission_count": phases,
        "capture_is_learning_episode": False, "authoritative_test_results_collected": False,
        "limits": {"max_bytes": MAX_EXPORT_BYTES, "max_records": MAX_EXPORT_RECORDS,
                   "max_field_bytes": MAX_EXPORT_FIELD_BYTES},
        "omissions": {"noncompleted_records": 0, "export_limit_records": 0},
        "phases": [], "records": [],
        "limitations": [
            "Public command text, output, file changes and exit codes are untrusted observations; they do not prove tests passed or a causal correction.",
            "Ordering is retained within each diagnostic phase; first formal submission success can contain observed public tool failures.",
            "Fields and the total export are bounded; omitted or truncated content is unavailable.",
            "The recorder index is not independently signed; the caller-held index hash is required.",
        ]}
    if identity is None:
        result["limitations"].append("Legacy trace has no recorded run/session identity; only sealed task/path association and the caller index commitment establish its attribution.")
    total_bytes = total_records = 0
    for number, meta in enumerate(trace["turns"], 1):
        _require(type(meta) is dict and meta.get("turn_number") == number
                 and type(meta.get("turn_number")) is int
                 and meta.get("file_name") == f"turn-{number:02d}.public-tools.json"
                 and meta.get("snapshot_persisted") is True, "source tool phase identity differs")
        relative = prefix + "/" + meta["file_name"]
        raw = safe._read(root, relative, limits["max_phase_bytes"])
        digest = safe._sha(raw)
        _require(digest == meta.get("sha256") == meta.get("expected_sha256")
                 and len(raw) == meta.get("bytes"), "source tool file hash differs")
        data = safe._json(root, relative)
        _require(type(data) is dict and set(data) == {"schema_version", "turn_number", "records",
            "omissions", "process_count", "partial_process_count", "limits"}
                 and data["schema_version"] == _SCHEMA and data["turn_number"] == number
                 and type(data["turn_number"]) is int
                 and data["limits"] == {"max_records": 128, "max_turn_bytes": 256 * 1024, "max_field_bytes": 8192}
                 and type(data["records"]) is list and len(data["records"]) == meta.get("record_count")
                 and len(data["records"]) <= limits["max_records_per_phase"]
                 and type(meta.get("record_count")) is int
                 and _without_text(data["records"]) == meta.get("records")
                 and type(data["omissions"]) is dict
                 and not set(data["omissions"]) - _OMISSIONS
                 and all(type(key) is str and _int(value, 1) for key, value in data["omissions"].items())
                 and data["omissions"] == meta.get("omissions")
                 and _int(data["process_count"], 1) and data["process_count"] == meta.get("process_count")
                 and _int(data["partial_process_count"], maximum=data["process_count"])
                 and data["partial_process_count"] == meta.get("partial_process_count"),
                 "source tool file metadata differs")
        total_bytes += len(raw)
        total_records += len(data["records"])
        result["phases"].append({"attempt_id": base["attempts"][number - 1]["attempt_id"],
            "file_sha256": digest, "recorded_records": len(data["records"]),
            "recorder_omissions": data["omissions"], "partial_process_count": data["partial_process_count"]})
        previous = (0, 0)
        for record in data["records"]:
            projected = _record(record, limits["max_field_bytes"])
            ordering = (record["process_number"], record["source_line"])
            _require(ordering > previous and ordering[0] <= data["process_count"], "source tool ordering differs")
            previous = ordering
            if record["event"] != "item.completed":
                result["omissions"]["noncompleted_records"] += 1
                continue
            projected["attempt_id"] = base["attempts"][number - 1]["attempt_id"]
            result["records"].append(projected)
            if (len(result["records"]) > MAX_EXPORT_RECORDS
                    or len(safe._canonical(result)) > MAX_EXPORT_BYTES - 4096):
                result["records"].pop()
                result["omissions"]["export_limit_records"] += 1
    _require(total_bytes <= limits["max_total_tool_file_bytes"]
             and total_records <= limits["max_total_records"], "source trace exceeds total bounds")
    _require(safe._sha(safe._read(root, index_path, limits["max_index_bytes"])) == expected_index,
             "source trace index changed during extraction")
    _require(len(safe._canonical(result)) <= MAX_EXPORT_BYTES, "public tool export exceeds bound")
    return result


def build_source_evidence_with_tools(study_root: Path, cell: dict, *,
        production_allowlist: tuple[str, ...], expected_trace_index_sha256: str,
        expected_request_sha256: str | None = None,
        allow_legacy_task_bound_trace: bool = False) -> dict:
    """Return writer-compatible history plus its opt-in public tool evidence.

    Full source history is independently verified by the existing exporter.
    This function never writes artifacts or starts an agent. A source stage
    without a pre-execution trace opt-in is rejected; no retrospective trace is
    inferred from candidate snapshots or capture prose.
    """
    try:
        _require(type(allow_legacy_task_bound_trace) is bool, "legacy admission requires an explicit bool")
        root = Path(study_root).absolute()
        base = build_source_evidence(root, cell, production_allowlist=production_allowlist,
                                    expected_request_sha256=expected_request_sha256)
        result = deepcopy(base)
        result["public_tool_observations"] = _tools(root, cell, base, expected_trace_index_sha256,
                                                   allow_legacy_task_bound_trace)
        result["limitations"] = [item for item in result["limitations"]
            if item != "Only recorded source submissions; internal trial-and-error is unobserved."]
        result["limitations"].append("Formal source submissions and bounded opt-in public tool observations are separate evidence; unobserved internal work remains unknown.")
        safe.canonical_writer_source_evidence_bytes(result)
        source_evidence_bytes(read_memory_card(root, cell["memory_file"]), result)
        return result
    except SourceEvidenceError:
        raise
    except (safe.WriterSourceEvidenceError, OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        raise SourceEvidenceError("source public tool evidence unavailable or invalid") from None
