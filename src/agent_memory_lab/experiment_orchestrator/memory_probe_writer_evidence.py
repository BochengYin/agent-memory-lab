"""Bounded source-only writer inputs from verified, frozen candidate history.

No card prose, provider transcript, target specification or evaluator test body
is an input. Full source snapshots are hashed for integrity; only explicitly
allowed production-file diffs and released verdict booleans are exported.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat

from agent_memory_lab.execution.learning_production_source import candidate_tree_sha256
from agent_memory_lab.experiment_orchestrator.memory_probe_memory import read_memory_card

SCHEMA = "memory-probe-source-experience/v1"
EVIDENCE_KIND = "verified_source_candidate_history_not_raw_trajectory"
PUBLIC_SCENARIO_ROOT = Path(__file__).resolve().parents[3] / "benchmarks/coding_agent_memory_continuity/repository_scenarios"
MAX_JSON_BYTES = 4 * 1024 * 1024
MAX_FILE_BYTES = 1024 * 1024
MAX_ISSUE_BYTES = 32 * 1024
MAX_DIFF_BYTES = 64 * 1024
MAX_EVIDENCE_BYTES = 256 * 1024
MAX_TREE_BYTES = 128 * 1024 * 1024
MAX_TREE_FILES = 12000
_COMPONENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")
_HASH = re.compile(r"[a-f0-9]{64}\Z")
_SOURCES = {
    ("memory-probe-synthetic-v2", "numeric-source-v1"): (
        "probe_project/__init__.py", "probe_project/numeric.py", "probe_project/utilities.py"),
    ("memory-probe-synthetic-v2", "render-source-python-v1"): (
        "probe_project/__init__.py", "probe_project/rendering.py", "probe_project/utilities.py"),
    ("swe-context-sympy-10", "exp-19487"): ("sympy/functions/elementary/complexes.py",),
}


class WriterSourceEvidenceError(ValueError):
    """Source history cannot be verified without exceeding its boundary."""


def _require(condition, reason):
    if not condition:
        raise WriterSourceEvidenceError(reason)


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False).encode("utf-8")


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _path(root: Path, relative: str, *, directory=False) -> Path:
    parts = PurePosixPath(relative).parts
    _require(bool(parts) and not PurePosixPath(relative).is_absolute()
             and all(part not in (".", "..") for part in parts), "invalid relative evidence path")
    current = root
    _require(stat.S_ISDIR(root.lstat().st_mode), "evidence root must be an ordinary directory")
    for number, part in enumerate(parts):
        current = current / part
        mode = current.lstat().st_mode
        expected = stat.S_ISDIR if number < len(parts) - 1 or directory else stat.S_ISREG
        _require(expected(mode) and not stat.S_ISLNK(mode), "evidence path contains link or special file")
    return current


def _read(root, relative, limit):
    _path(root, relative)
    parts = (*root.parts[1:], *PurePosixPath(relative).parts)
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    parent = os.open("/", flags)
    try:
        for part in parts[:-1]:
            child = os.open(part, flags, dir_fd=parent)
            os.close(parent)
            parent = child
        descriptor = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        with os.fdopen(descriptor, "rb") as stream:
            before = os.fstat(stream.fileno())
            _require(stat.S_ISREG(before.st_mode) and before.st_nlink == 1 and before.st_size <= limit,
                     "evidence file exceeds limit or has aliases")
            value = stream.read(limit + 1)
            after = os.fstat(stream.fileno())
    finally:
        os.close(parent)
    _require(len(value) <= limit and (before.st_size, before.st_mtime_ns, before.st_ctime_ns)
             == (after.st_size, after.st_mtime_ns, after.st_ctime_ns), "evidence file changed while reading")
    return value


def _json(root, relative):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            _require(key not in result, "duplicate evidence JSON field")
            result[key] = value
        return result
    return json.loads(_read(root, relative, MAX_JSON_BYTES), object_pairs_hook=unique)


def _text(value):
    text = value.decode("utf-8")
    _require(not any(ord(char) < 32 and char not in "\n\r\t" for char in text), "nontext source evidence")
    return text


def _tree_hash(root):
    count = size = 0
    for current, directories, files in os.walk(root, followlinks=False):
        directories[:] = sorted(name for name in directories if not (Path(current) == root and name == ".git"))
        for name in directories + files:
            path = Path(current) / name
            info = path.lstat()
            _require(not stat.S_ISLNK(info.st_mode)
                     and (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)), "snapshot contains special file")
            if stat.S_ISREG(info.st_mode):
                count += 1
                size += info.st_size
                _require(count <= MAX_TREE_FILES and size <= MAX_TREE_BYTES,
                         "source snapshot exceeds integrity hashing budget")
    return candidate_tree_sha256(root)


def canonical_writer_source_evidence_bytes(evidence: dict) -> bytes:
    """Stable bytes to freeze once and give unchanged to each writer variant."""
    _require(type(evidence) is dict and evidence.get("schema_version") == SCHEMA
             and evidence.get("evidence_kind") == EVIDENCE_KIND, "unsupported writer evidence")
    encoded = _canonical(evidence) + b"\n"
    _require(len(encoded) <= MAX_EVIDENCE_BYTES, "writer source evidence exceeds total budget")
    return encoded


def build_writer_source_evidence(campaign_root: Path, cell: dict) -> dict:
    """Verify one completed admitted source and export its observed submissions.

    A cell must exactly match the campaign's recorded row. Histories are bounded
    to four completed submissions. Intermediate private actions are unknown.
    """
    try:
        root = Path(campaign_root).absolute()
        for key in ("stage", "cell_id", "run_id", "scenario_id", "task_id"):
            _require(isinstance(cell.get(key), str) and _COMPONENT.fullmatch(cell[key]), "invalid source identity")
        allowed = _SOURCES.get((cell["scenario_id"], cell["task_id"]))
        _require(allowed is not None, "source not admitted for writer evidence")
        rows = _json(root, "cells.json")
        matching = [row for row in rows if row.get("stage") == cell["stage"] and row.get("cell_id") == cell["cell_id"]]
        _require(len(matching) == 1 and matching[0] == cell, "source cell differs from recorded identity")
        _require(cell.get("status") == "completed" and cell.get("arm") == "source"
                 and all(cell.get(key) is True for key in ("source", "target_pass", "regression_pass", "cleanup_proven")),
                 "writer evidence requires a completed safe source")
        stage = _json(root, cell["stage"] + "/plan.json")
        config = stage["config"]
        _require(_sha(_canonical(config)) == stage["sha256"] and config["stage"] == cell["stage"], "source stage seal differs")
        assigned = [row for row in config["assignments"] if row.get("cell_id") == cell["cell_id"]]
        _require(len(assigned) == 1 and all(cell.get(key) == value for key, value in assigned[0].items()), "source assignment differs")
        prefix = f"{cell['stage']}/work/{cell['cell_id']}"
        telemetry = _json(root, prefix + "/telemetry.json")
        binding = _json(root, prefix + "/probe-binding.json")
        provenance, run = telemetry["provenance"], binding["run"]
        projected_id = f"memory-probe-v1-{cell['scenario_id']}-{cell['task_id']}"
        session = telemetry["session_id"]
        _require(isinstance(session, str) and _COMPONENT.fullmatch(session), "invalid source session")
        _require(telemetry.get("source") is True and telemetry.get("cleanup_proven") is True
                 and telemetry.get("capture_candidate_unchanged") is True, "source lifecycle unproven")
        _require(run["run_id"] == cell["run_id"] and run["scenario_id"] == projected_id
                 and provenance["scenario_id"] == projected_id and provenance["coding_task_id"] == cell["task_id"], "source provenance differs")
        positions = run["positions"]
        _require(len(positions) == 1 and positions[0]["coding_task_id"] == cell["task_id"]
                 and positions[0]["task_position"] == 1, "source position differs")
        commitment = positions[0]["evaluation_semantic_commitment"]
        _require(commitment == provenance["evaluation_semantic_commitment"], "source evaluator commitment differs")
        planned = config["task_commitments"][cell["scenario_id"] + "/" + cell["task_id"]]
        _require(planned["projection_sha256"] == run["scenario_content_sha256"] == provenance["scenario_content_sha256"]
                 and planned["catalog_sha256"] == binding["catalog_sha256"] == provenance["catalog_sha256"], "source runtime commitment differs")
        _require(config["image"] == binding["agent_image"] == provenance["agent_image"], "source image commitment differs")
        _path(root, cell["memory_file"])
        card = read_memory_card(root, cell["memory_file"])
        _require(card.source_task_id == cell["task_id"] and card.source_revision == provenance["source_revision"]
                 and card.memory_id == cell["run_id"] + "-memory", "source memory identity differs")
        issue = _read(root, prefix + "/coding-tasks/position-1/materialized-task/coding_task/specification.md", MAX_ISSUE_BYTES)
        public_issue = _read(PUBLIC_SCENARIO_ROOT, f"{cell['scenario_id']}/public/coding_tasks/{cell['task_id']}.md", MAX_ISSUE_BYTES)
        _require(issue == public_issue, "source public specification differs from materialized issue")
        snapshots = prefix + "/private-candidate-snapshots/position-1"
        baseline = _path(root, snapshots + "/task-entry", directory=True)
        baseline_hash = _tree_hash(baseline)
        attempts = telemetry["attempts"]
        _require(type(attempts) is list and 1 <= len(attempts) <= 4, "invalid source submission count")
        exported = []
        previous = baseline_hash
        for number, attempt in enumerate(attempts, 1):
            attempt_id = f"{cell['run_id']}-attempt-{number}"
            candidate_hash = attempt["candidate_snapshot_sha256"]
            _require(isinstance(candidate_hash, str) and _HASH.fullmatch(candidate_hash)
                     and attempt["attempt_id"] == attempt_id and attempt["agent_session_id"] == session
                     and attempt["delta_base_tree_sha256"] == previous
                     and attempt["evaluated_snapshot_sha256"] == candidate_hash
                     and attempt["evaluation_id"] == f"candidate:{cell['run_id']}:task-1:attempt-{number}:evaluation:evidence"
                     and attempt["evaluation_semantic_commitment"] == commitment
                     and attempt["infrastructure_failure"] is False
                     and all(type(attempt.get(key)) is bool for key in ("target_passed", "regression_passed")), "source attempt provenance or verdict differs")
            candidate = _path(root, snapshots + f"/attempt-{number}", directory=True)
            _require(_tree_hash(candidate) == candidate_hash, "candidate snapshot hash differs")
            changes = []
            for relative in allowed:
                before = _read(baseline, relative, MAX_FILE_BYTES)
                after = _read(candidate, relative, MAX_FILE_BYTES)
                if before == after:
                    continue
                diff = "".join(difflib.unified_diff(_text(before).splitlines(keepends=True),
                    _text(after).splitlines(keepends=True), fromfile="task-entry/" + relative,
                    tofile=f"attempt-{number}/" + relative, n=3))
                _require(len(diff.encode("utf-8")) <= MAX_DIFF_BYTES, "source production diff exceeds budget")
                changes.append({"path": relative, "before_sha256": _sha(before), "after_sha256": _sha(after), "diff": diff})
            _require(_tree_hash(candidate) == candidate_hash, "candidate changed during evidence extraction")
            exported.append({"attempt_number": number, "attempt_id": attempt_id,
                "candidate_snapshot_sha256": candidate_hash, "evaluation_id": attempt["evaluation_id"],
                "target_passed": attempt["target_passed"], "regression_passed": attempt["regression_passed"],
                "production_changes_from_task_entry": changes})
            previous = candidate_hash
        _require(exported[-1]["target_passed"] and exported[-1]["regression_passed"], "last source submission did not pass")
        _require(not any(item["target_passed"] and item["regression_passed"] for item in exported[:-1])
                 and card.source_outcome == ("first_try_success" if len(exported) == 1 else "success_after_failure"),
                 "source success history differs from capture metadata")
        _require(_tree_hash(baseline) == baseline_hash, "source entry changed during extraction")
        _require(_tree_hash(_path(root, snapshots + "/capture-after", directory=True)) == previous, "capture changed source candidate")
        evidence = {"schema_version": SCHEMA, "evidence_kind": EVIDENCE_KIND,
            "source_task_id": cell["task_id"], "source_memory_sha256": card.content_sha256,
            "source": {"scenario_id": cell["scenario_id"], "run_id": cell["run_id"],
                "stage": cell["stage"], "cell_id": cell["cell_id"], "session_id": session,
                "source_revision": card.source_revision, "source_memory_id": card.memory_id,
                "stage_plan_sha256": stage["sha256"], "task_entry_snapshot_sha256": baseline_hash},
            "public_issue": {"text": _text(issue), "sha256": _sha(issue)},
            "production_diff_allowlist": list(allowed), "attempts": exported,
            "limitations": ["Only recorded source candidate submissions; internal trial-and-error is unobserved.",
                "Verdicts do not identify which hidden assertion failed; no evaluator test contents are included.",
                "Diffs cover the explicit production allowlist; full trees are integrity-hashed but not supplied.",
                "The source memory card contributes identity/hash only; its prose is not factual evidence."]}
        canonical_writer_source_evidence_bytes(evidence)
        return evidence
    except WriterSourceEvidenceError:
        raise
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        raise WriterSourceEvidenceError("source evidence unavailable or invalid") from None
