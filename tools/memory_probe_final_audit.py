#!/usr/bin/env python3
"""Read-only metadata audit. Prints JSON; never starts an experiment.

Default inputs: synthetic-002, real-002, slow-001. Override with repeated
--campaign LABEL=PATH. Missing campaigns/stages are not_started, not failures.
Reads only plans, cells, telemetry, writer reports/manifests and bank metadata.
Does not open memory prose, writer bodies, source evidence, test files, prompts,
provider transcripts, candidate repositories or credentials.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(ROOT / "src"))
from agent_memory_lab.experiment_orchestrator import memory_probe_study_report as report

HEX = re.compile(r"[0-9a-f]{64}\Z")
NAME = re.compile(r"[A-Za-z0-9_.:-]+\Z")
VARIANTS = {"summary", "contrast", "scoped"}
TIMINGS = {"task_start", "before_public_check", "after_public_check_failure"}


def all_known(values):
    if not values:
        return None
    return False if False in values else True if all(v is True for v in values) else None


def same_known(values):
    known = [value for value in values if value is not None]
    if len(set(known)) > 1:
        return False
    return True if values and len(known) == len(values) else None


def coverage(values, complete):
    return values if complete else [*values, None]


def digest(value):
    return value if isinstance(value, str) and HEX.fullmatch(value) else None


def safe_json(root, relative):
    """Bounded metadata-only path resolver, with no symlink traversal."""
    path = root / relative
    if not path.resolve().is_relative_to(root) or ".." in Path(relative).parts:
        raise ValueError("metadata path escapes campaign")
    for item in (path, *path.parents):
        if item == root:
            break
        if item.is_symlink():
            raise ValueError("metadata symlink rejected")
    if not path.exists():
        return None
    if path.stat().st_size > 16_000_000:
        raise ValueError("metadata exceeds audit size limit")
    return json.loads(path.read_text(encoding="utf-8"))


def load_records(root):
    issues = []
    # Validate before delegating to report helpers, whose readers permit some
    # in-root parent symlinks. No helper may read metadata before this guard.
    for path in root.glob("*/plan.json"):
        safe_json(root, path.relative_to(root))
    assignments, plans = report._load_assignments(root, issues)
    cells = safe_json(root, "cells.json") or []
    if not isinstance(cells, list):
        raise ValueError("cells must be a list")
    results = {}
    for row in cells:
        key = row["stage"], row["cell_id"]
        if key in results:
            raise ValueError("duplicate cell identity")
        results[key] = row
    rows, seen = [], set()
    for assigned in assignments:
        key = assigned["stage"], assigned["cell_id"]
        if key in seen:
            raise ValueError("duplicate assignment identity")
        seen.add(key)
        actual = results.pop(key, None)
        if actual is None:
            rows.append({**assigned, "status": "not_started", "elapsed_seconds": 0})
            continue
        mismatch = any(k in assigned and actual.get(k) != assigned[k] for k in report._IDENTITY)
        rows.append({**assigned, **actual, "assignment_state": assigned["assignment_state"],
                     **({"status": "assignment_mismatch", "recorded_status": actual.get("status")}
                        if mismatch else {})})
    rows += [{**row, "assignment_state": "unsealed"} for row in results.values()]
    records, telemetry = [], {}
    plan_by_stage = {p["stage"]: p for p in plans}
    for row in rows:
        if not all(isinstance(row.get(k), str) and NAME.fullmatch(row[k]) for k in ("stage", "cell_id")):
            raise ValueError("invalid stage/cell metadata identity")
        # _record's ordinary source-card reader is deliberately disabled here.
        # The file's existence indicator is metadata; its contents are not read.
        sanitized = {k: v for k, v in row.items() if k != "memory_file"}
        relative = f"{row['stage']}/work/{row['cell_id']}/telemetry.json"
        data = safe_json(root, relative) or {}
        record = report._record(root, sanitized, issues)
        record["memory_record_declared"] = bool(row.get("memory_file"))
        commitment = (plan_by_stage.get(row["stage"], {}).get("task_commitments") or {}).get(
            str(row.get("scenario_id")) + "/" + str(row.get("task_id")), {})
        for planned, observed in (("projection_sha256", "scenario_content_sha256"), ("catalog_sha256", "catalog_sha256")):
            actual = record["runtime_provenance"].get(observed)
            if commitment.get(planned) and actual and commitment[planned] != actual:
                record["status"] = "provenance_mismatch"
                issues.append({"code": "runtime_commitment_mismatch", "stage": row["stage"], "cell_id": row["cell_id"]})
        records.append(record)
        telemetry[(row["stage"], row["cell_id"])] = data
    return plans, records, telemetry, issues


def timing_order(row, delivery):
    events = delivery.get("events") or []
    def first(name):
        return next((e.get("request_sequence") for e in events
                     if isinstance(e, dict) and e.get("event") == name), None)
    start, pending, executed, failed = (first(k) for k in (
        "memory_forwarded", "public_check_pending", "public_check_executed", "public_check_failed"))
    index = {name: next((i for i, e in enumerate(events) if isinstance(e, dict) and e.get("event") == name), None)
             for name in ("memory_forwarded", "public_check_pending", "public_check_failed", "public_check_executed")}
    observed = None
    if row["arm"] == "task_start" and type(start) is int:
        observed = start == 1
    elif row["arm"] == "before_public_check" and all(type(v) is int for v in (start, pending, executed)):
        observed = (pending <= start < executed and index["public_check_pending"] < index["memory_forwarded"])
    elif row["arm"] == "after_public_check_failure" and all(type(v) is int for v in (start, failed, executed)):
        observed = (executed <= failed <= start and index["public_check_failed"] < index["memory_forwarded"]
                    and index["public_check_executed"] < index["memory_forwarded"])
    if row["arm"] == "before_public_check" and type(start) is int:
        if ((type(executed) is int and executed <= start) or (type(pending) is int and pending > start)
                or (index["public_check_pending"] is not None and index["public_check_pending"] >= index["memory_forwarded"])):
            observed = False
    if row["arm"] == "after_public_check_failure" and type(start) is int:
        if any(type(value) is int and value > start for value in (failed, executed)):
            observed = False
        if any(index[name] is not None and index[name] >= index["memory_forwarded"]
               for name in ("public_check_failed", "public_check_executed")):
            observed = False
    if row["delivery_classification"] == "invalid":
        observed = False
    return {"ordering_valid": observed, "first_forward_request": start, "first_pending_request": pending,
            "first_execution_request": executed, "first_failure_request": failed,
            "exposure_sequence_agrees": start == delivery.get("first_exposure_request_sequence")
                if type(start) is int and type(delivery.get("first_exposure_request_sequence")) is int else None}


def audit_timing(records, telemetry):
    rows = [r for r in records if r["stage"] == "stage3-timing"]
    if not rows:
        return {"state": "not_started", "groups": [], "cells": []}
    cells, groups = [], defaultdict(list)
    for row in rows:
        if row["arm"] not in TIMINGS:
            continue
        data = telemetry[(row["stage"], row["cell_id"])]
        delivery = data.get("delivery") or {}
        check = data.get("public_check_integrity") or {}
        entry, candidate = digest(check.get("task_entry")), digest(check.get("candidate"))
        value = {"cell": row["cell_id"], "scenario": row["scenario_id"], "task": row["task_id"], "arm": row["arm"], "repetition": row["repetition"],
            "status": row["status"], "actual_exposed": row["actual_exposed"],
            "delivery_classification": row["delivery_classification"],
            "body_sha256": digest(row["memory_content_sha256"]),
            "delivery_body_sha256": digest(delivery.get("memory_sha256")),
            "injected_text_sha256": digest(delivery.get("injected_text_sha256")),
            "channel": delivery.get("injection_channel"),
            "public_check_snapshot_hash_equal": entry == candidate if entry and candidate else None,
            **timing_order(row, delivery)}
        cells.append(value)
        groups[(row["scenario_id"], row["task_id"], row["repetition"])].append(value)
    summaries = []
    for (_, task, repetition), group in sorted(groups.items()):
        complete = {r["arm"] for r in group} == TIMINGS and len(group) == 3
        summaries.append({"task": task, "repetition": repetition, "assigned_memory_arms": len(group),
            "same_assigned_body": same_known(coverage([r["body_sha256"] for r in group], complete)),
            "same_delivery_body": same_known(coverage([r["delivery_body_sha256"] for r in group], complete)),
            "body_matches_delivery": all_known([r["body_sha256"] == r["delivery_body_sha256"]
                if r["body_sha256"] and r["delivery_body_sha256"] else None for r in group]),
            "same_injected_text": same_known(coverage([r["injected_text_sha256"] for r in group], complete)),
            "same_channel": same_known(coverage([r["channel"] for r in group], complete)),
            "expected_channel": all_known([r["channel"] == "responses_input_user_message" if r["channel"] else None for r in group])})
    tasks = defaultdict(list)
    for cell in cells:
        tasks[(cell["scenario"], cell["task"])].append(cell)
    return {"state": "observed" if any(r["started"] for r in rows) else "not_started",
            "groups": summaries, "cells": cells,
            "across_repetitions": [{"scenario": scenario, "task": task,
                "same_assigned_body": same_known([c["body_sha256"] for c in group]),
                "same_injected_text": same_known([c["injected_text_sha256"] for c in group])}
                for (scenario, task), group in sorted(tasks.items())],
            "scope": "Sidecar metadata and designated-check ordering; no claim of memory application, identical full prompts, or resistance to forged stdout."}


def audit_writers(root, records, plans):
    groups = []
    for path in sorted(root.glob("stage4*/*/writer-report.json")):
        document = safe_json(root, path.relative_to(root))
        variants = document.get("variants") or []
        expected_hash = digest(document.get("source_evidence_sha256"))
        observed = [v.get("observation") or {} for v in variants]
        complete = {v.get("variant") for v in variants} == VARIANTS and len(variants) == 3
        sessions = [o.get("session_id") for o in observed]
        known_sessions = [s for s in sessions if s]
        distinct_sessions = (False if len(set(known_sessions)) < len(known_sessions) else
                             True if complete and len(known_sessions) == 3 else None)
        session_correspondence = []
        for variant, observation in zip(variants, observed):
            name = variant.get("variant")
            if name not in VARIANTS:
                session_correspondence.append(False)
                continue
            runtime = safe_json(root, (path.parent / "work" / name / "telemetry.json").relative_to(root)) or {}
            actual_session = runtime.get("session_id")
            session_correspondence.append(actual_session == observation.get("session_id")
                if actual_session and observation.get("session_id") else None)
        manifest_paths = list(path.parent.glob("scenarios/*/writer-input-manifest.json"))
        manifest = safe_json(root, manifest_paths[0].relative_to(root)) if len(manifest_paths) == 1 else {}
        groups.append({"stage": path.parent.parent.name, "family": path.parent.name,
            "complete": document.get("complete"), "variants_present": [v.get("variant") for v in variants],
            "source_evidence_sha256": expected_hash, "source_record_scope": document.get("source_record_scope"),
            "manifest_hash_agrees": expected_hash == manifest.get("evidence_sha256") if expected_hash and manifest else None,
            "same_input_hash_three_writers": all_known(coverage([digest(o.get("source_evidence_sha256")) == expected_hash
                if digest(o.get("source_evidence_sha256")) and expected_hash else None for o in observed], complete)),
            "all_inputs_unchanged": all_known(coverage([o.get("source_evidence_unchanged") for o in observed], complete)),
            "session_ids": sessions,
            "three_distinct_sessions": distinct_sessions,
            "sessions_match_runtime": all_known(coverage(session_correspondence, complete)),
            "all_cleanup_proven": all_known(coverage([v.get("cleanup_proven") for v in variants], complete)),
            "semantic_faithfulness": "not_automatically_certified"})
    plan_map = {p["stage"]: p for p in plans}
    reader_groups = defaultdict(list)
    for row in records:
        if row["stage"].startswith("stage4") and row["arm"] in VARIANTS:
            reader_groups[(row["stage"], row["scenario_id"], row["task_id"], row["repetition"])].append(row)
    lengths = []
    for (stage, _, task, repetition), group in sorted(reader_groups.items()):
        complete = {r["arm"] for r in group} == VARIANTS and len(group) == 3
        notes = plan_map.get(stage, {}).get("notes") or {}
        source_hash = notes.get("source_evidence_sha256")
        family = group[0].get("family")
        reader_source_hash = digest(source_hash.get(family)) if isinstance(source_hash, dict) else digest(source_hash)
        writer_candidates = [w for w in groups if (w["family"] == family if family else w["stage"] == "stage4-real-writers")]
        writer_source_hash = writer_candidates[0]["source_evidence_sha256"] if len(writer_candidates) == 1 else None
        entries = []
        for row in group:
            planned = ((notes.get("lengths") or {}).get(row.get("family"), {}).get(row["arm"])
                       or (notes.get("injected_bodies") or {}).get(row["arm"]) or {})
            length = planned.get("matched_proxy_tokens", planned.get("proxy_tokens"))
            body_hash = planned.get("body_sha256", planned.get("sha256"))
            entries.append({"arm": row["arm"], "actual_proxy_tokens": row["memory_proxy_tokens"],
                "planned_proxy_tokens": length, "actual_body_sha256": row["memory_content_sha256"],
                "matches_frozen_length": row["memory_proxy_tokens"] == length
                    if row["memory_proxy_tokens"] is not None and length is not None else None,
                "matches_frozen_hash": row["memory_content_sha256"] == body_hash
                    if row["memory_content_sha256"] and body_hash else None})
        lengths.append({"stage": stage, "task": task, "repetition": repetition, "variants": entries,
            "reader_source_evidence_sha256": reader_source_hash,
            "reader_source_matches_writer": reader_source_hash == writer_source_hash if reader_source_hash and writer_source_hash else None,
            "equal_injected_proxy_lengths": same_known(coverage([e["actual_proxy_tokens"] for e in entries], complete)),
            "matches_frozen_plan": all_known([v for e in entries for v in (e["matches_frozen_length"], e["matches_frozen_hash"])])})
    return {"state": "observed" if groups or reader_groups else "not_started", "writer_groups": groups,
            "reader_length_groups": lengths, "scope": "Hash/session/length metadata only; does not inspect writer prose or establish semantic faithfulness."}


def audit_accumulation(root, records, plans):
    rows = [r for r in records if r["stage"] == "stage5-accumulation"]
    if not rows:
        return {"state": "not_started", "assigned": None, "positions": [], "bank_growth": []}
    plan = next((p for p in plans if p["stage"] == "stage5-accumulation"), {})
    banks = safe_json(root, "stage5-accumulation/banks.json")
    positions, checks, policies = [], [], defaultdict(list)
    for row in sorted(rows, key=lambda r: (r["position"], bool(r["checkpoint"]), r["task_id"], r["arm"])):
        bank = row.get("bank") or {}
        before, after = digest(row["bank_before_sha256"]), digest(row["bank_after_sha256"])
        unchanged = before == after if before and after else None
        patch = row["last_candidate_patch"]
        value = {"position": row["position"], "policy": row["arm"], "task_or_probe": row["task_id"],
            "checkpoint": bool(row["checkpoint"]), "status": row["status"],
            "assigned_safe": report._completion_value(row), "patch_evaluable": report._patch_evaluable(row),
            "patch_target": patch.get("target_pass"), "patch_regression": patch.get("regression_pass"),
            "bank_stored_before": bank.get("stored_entries"), "bank_eligible": bank.get("eligible_entries"),
            "selected_entries": bank.get("selected_entries"), "selected_proxy_tokens": bank.get("proxy_tokens"),
            "capacity_excluded_entries": bank.get("capacity_excluded_entries"),
            "memory_record_declared": row["memory_record_declared"],
            "bank_hash_unchanged": unchanged if row["checkpoint"] else None}
        positions.append(value)
        policies[row["arm"]].append(value)
        if row["checkpoint"]:
            checks.append(False if row["memory_record_declared"] else unchanged)
    growth = [{"policy": policy, "initial_observed_entries": next((r["bank_stored_before"] for r in group
                if r["bank_stored_before"] is not None), None),
        "latest_observed_entries_before_cell": next((r["bank_stored_before"] for r in reversed(group)
                if r["bank_stored_before"] is not None), None),
        "declared_new_memory_records": sum(r["memory_record_declared"] for r in group),
        "persisted_bank_entries": len(banks[policy]) if isinstance(banks, dict) and isinstance(banks.get(policy), list) else None}
        for policy, group in sorted(policies.items())]
    return {"state": "observed" if any(r["started"] for r in rows) else "not_started", "assigned": len(rows),
        "training_assigned": sum(not r["checkpoint"] for r in rows), "checkpoint_assigned": len(checks),
        "checkpoint_checks": dict(Counter("unchanged" if v is True else "changed_or_wrote" if v is False else "unknown" for v in checks)),
        "all_checkpoint_banks_unchanged": all_known(checks), "frozen_notes": plan.get("notes"),
        "positions": positions, "bank_growth": growth,
        "scope": "Persisted bank is a snapshot until completion; selected proxy tokens are not provider billing."}


def audit_campaign(label, path):
    root = Path(path).resolve()
    if not root.is_dir():
        return {"label": label, "path": str(root), "state": "not_started", "reason": "campaign_absent",
                "stages": [{"number": n, "state": "not_started", "assigned": None} for n in range(1, 6)]}
    plans, records, telemetry, issues = load_records(root)
    effectiveness, pairs = report._effectiveness(records, issues)
    stages = []
    for n in range(1, 6):
        matching = [p for p in plans if re.match(rf"stage{n}(?:-|$)", p["stage"])]
        group = [r for r in records if re.match(rf"stage{n}(?:-|$)", r["stage"])]
        stages.append({"number": n, "state": "observed" if any(r["started"] for r in group) else "not_started",
            "assigned": sum(r["assignment_state"] == "sealed" for r in group) if matching else None,
            "sealed_stages": [{"stage": p["stage"], "seal_valid": p["seal_valid"]} for p in matching],
            "statuses": dict(Counter(r["status"] for r in group))})
    groups = [{k: group[k] for k in ("stage", "dataset", "arm", "checkpoint", "assigned", "status_counts",
               "assigned_completion", "assigned_completion_pairing", "patch_quality", "patch_pairing", "exposure_counts")}
              for group in effectiveness]
    sessions = defaultdict(list)
    for row in records:
        for session in row["session_ids"]:
            sessions[session].append(row["stage"] + "/" + row["cell_id"])
    writers = audit_writers(root, records, plans)
    for group in writers["writer_groups"]:
        for index, session in enumerate(group["session_ids"]):
            if session:
                sessions[session].append(group["stage"] + "/" + group["family"] + "/" + str(index))
    duplicates = {s: ids for s, ids in sessions.items() if len(ids) > 1}
    for group in writers["writer_groups"]:
        group["fresh_against_other_sessions_in_campaign"] = (False if any(s in duplicates for s in group["session_ids"])
                                                             else group["three_distinct_sessions"])
        group["fresh_three_sessions_proven"] = all_known([group["three_distinct_sessions"],
            group["sessions_match_runtime"], group["fresh_against_other_sessions_in_campaign"]])
    for stage in stages:
        stage["coding_state"] = stage["state"]
        if stage["number"] == 4 and writers["writer_groups"]:
            stage["state"] = "observed"
            stage["writer_groups_present"] = len(writers["writer_groups"])
    return {"label": label, "path": str(root), "state": "observed" if records else "not_started",
        "stages": stages, "outcomes": groups, "timing": audit_timing(records, telemetry), "stage4": writers,
        "stage5": audit_accumulation(root, records, plans),
        "cleanup": {"started": sum(r["started"] for r in records),
                    "proven": sum(r["started"] and r["cleanup_proven"] is True for r in records),
                    "unknown_or_unproven": sum(r["started"] and r["cleanup_proven"] is not True for r in records)},
        "duplicate_session_ids": duplicates, "integrity_issues": issues}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--campaign", action="append", metavar="LABEL=PATH")
    parser.add_argument("--compact", action="store_true")
    args = parser.parse_args(argv)
    specs = args.campaign or [f"{label}={ROOT / 'artifacts/memory-probe-v2' / ('campaign-' + name)}"
        for label, name in (("synthetic002", "synthetic-002"), ("real002", "real-002"), ("slow001", "slow-001"))]
    campaigns = []
    labels, paths = set(), set()
    for value in specs:
        label, sep, path = value.partition("=")
        if not sep or not label or not path or label in labels or str(Path(path).resolve()) in paths:
            parser.error("use unique LABEL=PATH campaign inputs")
        labels.add(label)
        paths.add(str(Path(path).resolve()))
        try:
            campaigns.append(audit_campaign(label, path))
        except (OSError, ValueError, KeyError, TypeError) as error:
            campaigns.append({"label": label, "path": str(Path(path).resolve()), "state": "audit_error",
                              "error_type": type(error).__name__})
    print(json.dumps({"schema": "memory-probe-v2.final-metadata-audit/v1",
        "generated_at": datetime.now(timezone.utc).isoformat(), "campaigns": campaigns,
        "limits": ["No cross-campaign outcome pooling or baseline substitution.",
                   "No private-test, source-evidence, memory-prose or provider-text reads.",
                   "Absent future plans are not_started with unknown assignment count.",
                   "Use the study report for full costs; this audit does not trace imported source cost.",
                   "Short synthetic sequences and zero observed regression do not prove long-term noninferiority."]},
        ensure_ascii=False, indent=None if args.compact else 2, allow_nan=False))


if __name__ == "__main__":
    main()
