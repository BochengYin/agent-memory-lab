"""Verify the published intake and register chronological Codex history arms."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re


SCHEMA = "personal-memory/external-history-arm-manifest/v1"
EVO_INTAKE_SCHEMA = "personal-memory/evoagentbench-swe-intake/v1"
BENCHMARKS = ("vibemembench", "evoagentbench")
ROOT = Path(__file__).resolve().parents[2]
SHA256 = re.compile(r"[0-9a-f]{64}\Z")
COMMIT = re.compile(r"[0-9a-f]{40}\Z")
REPOSITORY = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*/[A-Za-z0-9_][A-Za-z0-9_.-]*\Z")
INSTANCE = re.compile(r"[A-Za-z0-9_.-]+__[A-Za-z0-9_.-]+-[0-9]+\Z")
SOURCE = "history_source"
TARGET = "paired_target"
CONDITIONS = {"seed": "ACQUIRE_FRESH_HISTORY", "memory": "WITH_HISTORY", "none": "NO_HISTORY"}


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _sha(content):
    return hashlib.sha256(content).hexdigest()


def _read(path, expected):
    _require(path.is_file() and not path.is_symlink(), f"missing ordinary intake file: {path.name}")
    raw = path.read_bytes()
    _require(SHA256.fullmatch(expected) and _sha(raw) == expected, f"intake checksum differs: {path.name}")
    document = json.loads(raw)
    _require(type(document) is dict, f"expected a metadata object: {path.name}")
    return document


def _utc(value):
    timestamp = datetime.fromisoformat(value)
    _require(timestamp.tzinfo is not None, "intake timestamp must declare its UTC offset")
    return timestamp.astimezone(timezone.utc)


def _vibe_scope(receipt):
    _require(receipt["status"] == "INTAKE_AND_CHRONOLOGY_VERIFIED" and receipt["dispatch_allowed"] is False
             and all(receipt[key] == 0 for key in ("model_calls", "docker_image_pulls", "docker_container_runs", "tests_executed")),
             "registered Vibe intake must be provider-free and chronology-verified")
    sources, targets = receipt["source_candidate_count"], receipt["paired_target_count"]
    _require(targets + receipt["excluded_safety_target_count"] == 111,
             "Vibe target counts do not account for the official population")
    exclusions = {
        "safety_held_sources": receipt["excluded_safety_source_count"],
        "safety_held_targets": receipt["excluded_safety_target_count"],
        "upstream_provenance_pins": receipt["inputs"],
    }
    return (sources, targets), exclusions


def _evo_scope(receipt, metadata, events):
    _require(receipt["schema"] == metadata["schema"] == EVO_INTAKE_SCHEMA and receipt["dispatch_allowed"] is False
             and receipt["provider_calls"] == receipt["docker_calls"] == 0,
             "registered Evo intake must remain provider-free")
    lists = {"train": SOURCE, "test": TARGET}
    if "scope_review_sha256" in receipt:
        _require(SHA256.fullmatch(receipt["scope_review_sha256"]), "invalid Evo scope-review commitment")
        admitted_status = "needs_environment_controls"
    else:
        admitted_status = "needs_environment_and_chronology"
    eligible, excluded, counts, seen = {}, [], Counter(), set()
    for row in metadata["tasks"]:
        task, split, status = (row[key] for key in ("instance_id", "split", "status"))
        _require(INSTANCE.fullmatch(task) and task not in seen and split in lists, "invalid Evo membership record")
        seen.add(task)
        counts[split, "official"] += 1
        if status == admitted_status:
            eligible[task] = (lists[split], row["repository"])
            counts[split, "projected"] += 1
        else:
            counts[split, status] += 1
            excluded.append({"instance_id": task, "split": split, "reason": status})
    actual = {split: {status: count for (phase, status), count in counts.items() if phase == split} for split in lists}
    for split, official in (("train", 87), ("test", 56)):
        _require(actual[split]["official"] == official and
                 {key: value for key, value in receipt["counts"][split].items() if value} == actual[split],
                 "Evo inclusion and omission counts disagree with official membership")
    event_membership = {event["instance_id"]: (event["role"], event["repository"]) for event in events}
    _require(eligible == event_membership, "Evo schedule contains an excluded or misrouted instance")
    return tuple(counts[split, "projected"] for split in lists), {
        "official_split_counts": receipt["counts"], "rows": excluded,
        "upstream_chronology_receipt_sha256": receipt["chronology_sha256"],
    }


def _ordered_inputs(benchmark, events, tasks, expected_counts):
    _require(type(events) is list and type(tasks) is dict and "" not in tasks, "missing sequence or public projection")
    seen = {}
    ordered = []
    roles = Counter()
    for position, event in enumerate(events, 1):
        task, repo, role = (event[key] for key in ("instance_id", "repository", "role"))
        _require(INSTANCE.fullmatch(task) and REPOSITORY.fullmatch(repo) and task not in seen and task in tasks
                 and task.rsplit("-", 1)[0].casefold() == repo.replace("/", "__").casefold()
                 and type(event["position"]) is int and event["position"] == position and role in (SOURCE, TARGET),
                 "duplicate, out-of-position, or mismatched task identity")
        source = tasks[task]
        _require(set(source) == {"base_commit", "image_name", "problem_statement"}
                 and COMMIT.fullmatch(source["base_commit"]) and bool(source["image_name"].strip())
                 and bool(source["problem_statement"].strip()), "invalid exact-row public projection")
        timestamp = _utc(event["available_from_utc"])
        tie = (role == SOURCE,) if benchmark == "vibemembench" else ()
        ordered.append((timestamp, *tie, task))
        if role == SOURCE:
            _require(COMMIT.fullmatch(event["merge_commit"]) and "allowed_prior_source_ids" not in event,
                     "source lacks its immutable merge identity")
        seen[task] = (event, timestamp)
        roles[role] += 1
    _require(set(seen) == set(tasks) and (roles[SOURCE], roles[TARGET]) == expected_counts
             and ordered == sorted(ordered), "sequence population or independently checked dates differ")
    return seen


def _target_history(benchmark, event, source_records, seen):
    eligible = event["allowed_prior_source_ids"]
    _require(type(eligible) is list and len(set(eligible)) == len(eligible), "invalid declared history set")
    _, cutoff = seen[event["instance_id"]]
    allowed = set(eligible)
    earlier = {task for task, timestamp in source_records if timestamp < cutoff}
    _require(allowed <= earlier, "target references an unregistered, tied, or later source")
    own_repository = event["repository"].casefold()
    same = [task for task in eligible if seen[task][0]["repository"].casefold() == own_repository]
    cross = [task for task in eligible if seen[task][0]["repository"].casefold() != own_repository]
    if benchmark == "vibemembench":
        _require(not cross and all(seen[task][0]["language"] == event["language"] for task in same),
                 "Vibe target history crosses its repository or language")
    else:
        _require(allowed == earlier and event["same_repository_source_ids"] == same
                 and event["cross_repository_source_ids"] == cross, "Evo chronology or repository partitions differ")
    return same, cross


def _arm(benchmark, task, label, same, cross):
    writeback = label == "seed"
    return {
        "arm_id": f"{benchmark}/{task}/{label}",
        "condition": CONDITIONS[label],
        "allowed_same_repository_source_ids": same,
        "allowed_cross_repository_source_ids": cross,
        "bank_writes": "source_repository_only_after_existing_capture_admission" if writeback else "disabled",
        "state": "awaiting_local_evaluator_and_image_evidence",
    }


def build(benchmark, directory: Path, intake_receipt_sha256: str):
    _require(benchmark in BENCHMARKS, "unsupported external benchmark")
    receipt = _read(directory / "receipt.json", intake_receipt_sha256)
    pins = receipt["output_sha256" if benchmark == "vibemembench" else "projection_files"]
    sequence = _read(directory / "ordered-sequence.json", pins["ordered-sequence.json"])
    projection = _read(directory / "solver-input-projection.json", pins["solver-input-projection.json"])
    availability = _read(directory / "evaluator-availability.json", pins["evaluator-availability.json"])
    events, tasks = sequence["events"], projection["tasks"]
    if benchmark == "vibemembench":
        _require(sequence["dispatch_allowed"] is projection["dispatch_allowed"] is availability["dispatch_allowed"] is False
                 and sequence["expected_initial_memory"] == "EMPTY_PER_REPOSITORY"
                 and sequence["required_target_conditions"] == ["WITH_HISTORY", "NO_HISTORY"], "Vibe intake protocol differs")
        counts, exclusions = _vibe_scope(receipt)
        _require(len({event["repository"] for event in events}) == receipt["repository_count"] and all(
            Counter(event["language"] for event in events if event["role"] == phase) == receipt[f"{label}_language_counts"]
            for phase, label in ((SOURCE, "source"), (TARGET, "target"))
        ), "Vibe population differs by repository or language")
    else:
        metadata = _read(directory / "task-metadata.json", pins["task-metadata.json"])
        _require(sequence["schema"] == projection["schema"] == availability["schema"] == EVO_INTAKE_SCHEMA
                 and set(availability["test_specs"]) == set(tasks), "Evo evaluator inventory differs")
        counts, exclusions = _evo_scope(receipt, metadata, events)
        for event in events:
            task = event["instance_id"]
            spec = availability["test_specs"][task]
            _require(spec["repository"] == event["repository"] and spec["image_name"] == tasks[task]["image_name"]
                     and SHA256.fullmatch(spec["evaluation_script_sha256"]) and spec["declared_target_nodes"] > 0,
                     "Evo published evaluator identity is incomplete")

    seen = _ordered_inputs(benchmark, events, tasks, counts)
    known_source_records = []
    bank_histories = defaultdict(list)
    rows, pair_orders = [], Counter()
    pair_index = chronological_edges = cross_edges = 0
    for event in events:
        task, repo = event["instance_id"], event["repository"]
        _, timestamp = seen[task]
        scope = f"{benchmark}/{repo.casefold()}"
        public = tasks[task]
        if event["role"] == SOURCE:
            earlier = [source for source, available in bank_histories[scope] if available < timestamp]
            arms = [_arm(benchmark, task, "seed", earlier, [])]
            known_source_records.append((task, timestamp))
            bank_histories[scope].append((task, timestamp))
        else:
            same, cross = _target_history(benchmark, event, known_source_records, seen)
            memory = _arm(benchmark, task, "memory", same, cross)
            none = _arm(benchmark, task, "none", [], [])
            arms = [memory, none] if pair_index % 2 == 0 else [none, memory]
            pair_orders[arms[0]["condition"]] += 1
            pair_index += 1
            chronological_edges += len(same) + len(cross)
            cross_edges += len(cross)
        identity = {"position": event["position"], "instance_id": task, "repository": repo,
                    "available_from_utc": timestamp.isoformat(), "phase": event["role"]}
        if event["role"] == SOURCE:
            identity["merge_commit"] = event["merge_commit"]
        rows.append({**identity, "persona_repository_scope": scope, "base_commit": public["base_commit"],
                     "public_question_sha256": _sha(public["problem_statement"].encode()),
                     "official_image_tag": public["image_name"], "arms": arms})
    if benchmark == "vibemembench":
        _require(chronological_edges == receipt["chronological_edge_count"] and cross_edges == 0,
                 "Vibe history edge counts differ from intake")

    return {
        "schema": SCHEMA,
        "benchmark": benchmark,
        "provider": "codex",
        "status": "verified_schedule_pending_local_evaluator_and_image_evidence",
        "dispatch_allowed": False,
        "upstream_intake": {"receipt_sha256": intake_receipt_sha256, "receipt": receipt, "file_sha256": pins},
        "excluded_provenance": exclusions,
        "counts": {"source_seeds": counts[0], "paired_targets": counts[1], "planned_arms": counts[0] + 2 * counts[1],
                   "chronological_target_edges": chronological_edges, "cross_repository_target_edges": cross_edges,
                   "first_condition": dict(pair_orders)},
        "policy": {"initial_bank": "empty_per_benchmark_and_source_repository", "import_existing_cards": False,
                   "source_reads": "earlier_admitted_same_repository_sources_only",
                   "target_reads": "only_fresh_admitted_cards_from_each_arm_authorized_sources",
                   "cross_repository_reads": "none" if benchmark == "vibemembench" else "listed_transferable_cards_with_current_public_code_evidence",
                   "target_writeback": False, "solver_session": "fresh_per_role", "target_metric": "T",
                   "regression_metric": "observation_only", "stop_on_credit_exhaustion": True,
                   "pair_order": "alternate_by_frozen_target_order_starting_with_history",
                   "matched_pair_fields": ["model", "effort", "budget", "base_commit", "tools", "local_evaluator_spec"],
                   "delivery_evidence": "per_role_submitted_prompt_and_exact_card_digests"},
        "runtime_bindings_pending": ["local_evaluator_spec_and_sealed_controls", "immutable_local_image_and_base_tree"],
        "rows": rows,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--benchmark", required=True, choices=BENCHMARKS)
    parser.add_argument("--intake", required=True, type=Path)
    parser.add_argument("--intake-receipt-sha256", required=True)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    preflight = ROOT / "artifacts/memory-rule-search" / f"{args.benchmark}-online-20261124-001" / "preflight"
    intake, output = args.intake.resolve(strict=True), args.output.resolve()
    _require(intake.is_dir() and intake.parent == output.parent == preflight
             and not args.intake.is_symlink() and not args.output.is_symlink(), "intake and new output must be scoped to the registered benchmark")
    document = build(args.benchmark, intake, args.intake_receipt_sha256)
    raw = (json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n").encode()
    output.mkdir(mode=0o700, exist_ok=False)
    (output / "arm-manifest.json").write_bytes(raw)
    receipt = {"status": document["status"], "dispatch_allowed": False, "benchmark": args.benchmark,
               "intake_receipt_sha256": args.intake_receipt_sha256, "arm_manifest_sha256": _sha(raw),
               "planner_sha256": _sha(Path(__file__).read_bytes()), "counts": document["counts"],
               "model_calls": 0, "docker_calls": 0}
    (output / "receipt.json").write_text(json.dumps(receipt, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(receipt, sort_keys=True))


if __name__ == "__main__":
    main()
