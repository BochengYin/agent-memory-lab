"""Rebuild the VibeBench intake after resolving the public lexical holds."""

from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path

from . import vibemembench_intake as intake


SCOPE_PINS = {
    "candidate-delta.json": "728bda58c7f0ec8450a1a3f80872627ebba651f62c46f17549a6ca3f90c123f6",
    "delta-merge-facts.json": "53eada38fc3214df6a87aebe19cba1cfebfde00fabd69b5ef0d1c3376a0c8a42",
    "delta-github-api-exact-facts.json": "bf7553a7be9ab26002918c7933e2fc778a9a3baf1d8c636180d7be1357409fec",
}
RESOLVED_SCOPE_PINS = {
    "reviewed-candidate-edges.json": "ba1e4bd019fccb3366a08b9f0b09e31c9b64572f4fc46044719f8bff636d02ee",
    "pending-case-merge-facts.json": "a5cd2c7226b3a80292a1c78ca3f5cef35de2a91a4b9b4e3c03045c79ee164574",
    "public-scope-review.json": "ea7ca9921794169fa9e129b2f8d170b97acef43b506a5a14561513e8428b986f",
}


def revised_history(resolved_scope=False):
    root = intake.PREFLIGHT
    directory = root / "scope-review-003"
    for path, digest in SCOPE_PINS.items():
        intake.require_digest(directory / path, digest)
    delta = intake.load_json(directory / "candidate-delta.json")
    archive = intake.load_json(directory / "delta-merge-facts.json")
    github = intake.load_json(directory / "delta-github-api-exact-facts.json")
    discovered = set(delta["new_unique_source_ids_requiring_merge_attestation"])
    public_facts = archive["source_facts"] | github["facts"]
    if len(discovered) != 35 or set(public_facts) != discovered:
        raise ValueError("scope delta merge receipts do not cover the added source candidates")
    facts = intake.load_json(root / "chronology-001/source-merge-facts.json")["sources"]
    facts.update(intake.load_json(root / "chronology-002/replacement-merge-facts.json")["source_replacements"])
    if set(facts) & discovered:
        raise ValueError("scope delta overwrote previously attested source records")
    facts.update(public_facts)

    held = set(delta["remaining_specific_review_ids"])
    review, additions = {}, {}
    if resolved_scope:
        final_dir = root / "scope-review-004"
        for path, sha in RESOLVED_SCOPE_PINS.items():
            intake.require_digest(final_dir / path, sha)
        additions = intake.load_json(final_dir / "reviewed-candidate-edges.json")["extra_candidate_edges_by_target"]
        reviewed_facts = intake.load_json(final_dir / "pending-case-merge-facts.json")["source_facts"]
        review = intake.load_json(final_dir / "public-scope-review.json")["cases"]
        if set(review) != held or set(reviewed_facts) != held or held & set(facts):
            raise ValueError("reviewed public source metadata differs from the held scope")
        facts.update(reviewed_facts)
        held.clear()

    targets, selected, late = {}, set(), 0
    for target in delta["target_records"]:
        key, date = target["target_id"], target["created_at"]
        cutoff = intake.utc(date).timestamp()
        eligible = []
        for source in target["candidate_source_ids"] + additions.get(key, []):
            fact = facts[source]
            if (source in held or fact["status"] != "PUBLIC_MERGE_TIMESTAMP_VERIFIED"
                    or not intake.COMMIT.fullmatch(fact.get("merge_commit_sha") or "")):
                raise ValueError("candidate lacks an exact admitted merged-source receipt")
            if fact["merge_epoch"] < cutoff:
                eligible.append(source)
            else:
                late += 1
        if not eligible or key in targets or key in held:
            raise ValueError("target lacks a valid distinct chronological history")
        targets[key] = {"target_id": key, "target_created_at_utc": date,
                        "allowed_prior_source_ids": sorted(eligible, key=lambda source: (facts[source]["merge_epoch"], source))}
        selected.update(eligible)
    if len(held) != (0 if resolved_scope else 8) or len(targets) != 111 or set(targets) & selected:
        raise ValueError("revised chronology differs from the reviewed scope")
    return targets, {source: facts[source] for source in selected}, held, late, review


def _adapt_statement(row, review):
    statement = row["problem_statement"]
    lines = statement.splitlines(keepends=True)
    for part in sorted(review.get("replace_lines", ()), key=lambda item: item["first"], reverse=True):
        first, last = part["first"] - 1, part["last"]
        if hashlib.sha256("".join(lines[first:last]).encode()).hexdigest() != part["sha256"]:
            raise ValueError("public statement's reviewed external-operation lines differ")
        lines[first:last] = [part["replacement"]]
    return review.get("local_scope_prefix", "") + "".join(lines)


def build(targets_path, sources_path, output, resolved_scope=False):
    output = output.resolve()
    if output.parent != intake.PREFLIGHT or output.exists():
        raise ValueError("scope intake output must be a new child of the VibeMemBench preflight directory")
    receipts = intake.verify_inputs()
    target_pin, source_pin, _ = receipts["metadata-preflight-receipt-001.json"]["inputs"]
    targets, sources, held, late, review = revised_history(resolved_scope)
    target_rows = intake.read_public_rows(targets_path, set(targets), target_pin)
    source_rows = intake.read_public_rows(sources_path, set(sources), source_pin)
    rows = target_rows | source_rows
    rewritten = {}
    for key, decision in review.items():
        if key not in rows:
            continue
        row = rows[key]
        original = row["problem_statement"]
        row["problem_statement"] = _adapt_statement(row, decision)
        if row["problem_statement"] != original:
            rewritten[key] = {"original_sha256": hashlib.sha256(original.encode()).hexdigest(),
                              "projection_sha256": hashlib.sha256(row["problem_statement"].encode()).hexdigest()}
    events = intake.build_sequence(targets, sources, rows)
    signals = intake.relation_signals(events, rows)
    artifacts = {
        "ordered-sequence.json": {"status": "METADATA_TIMELINE_ONLY", "dispatch_allowed": False,
                                  "expected_initial_memory": "EMPTY_PER_REPOSITORY",
                                  "required_target_conditions": ["WITH_HISTORY", "NO_HISTORY"], "events": events},
        "solver-input-projection.json": {"status": "OPERATOR_STORE_EXACT_ROW_PROJECTION", "dispatch_allowed": False,
                                         "tasks": {key: {f: row[f] for f in intake.PUBLIC_FIELDS} for key, row in rows.items()}},
        "evaluator-availability.json": {"status": "SCHEMA_AND_EXACT_TASK_RECORD_AVAILABILITY_VERIFIED",
                                        "dispatch_allowed": False,
                                        "evaluator_only_inputs_must_be_provisioned_from_pinned_parquets": [
                                            intake.availability(targets_path, target_pin, set(targets)),
                                            intake.availability(sources_path, source_pin, set(sources)),
                                        ]},
        "public-relation-signals.json": signals,
    }
    output.mkdir(mode=0o700)
    for name, content in artifacts.items():
        intake.save(output / name, content)
    receipt = {
        "status": "INTAKE_AND_CHRONOLOGY_VERIFIED", "dispatch_allowed": False,
        "inputs": {**intake.RECEIPT_PINS, **{f"scope-review-003/{key}": value for key, value in SCOPE_PINS.items()}},
        "tool_sha256": intake.sha256(Path(__file__)),
        "source_candidate_count": len(sources), "paired_target_count": len(targets),
        "chronological_edge_count": sum(len(row["allowed_prior_source_ids"]) for row in targets.values()),
        "late_edges_excluded": late, "excluded_safety_target_count": 0,
        "excluded_safety_source_count": len(held), "remaining_specific_review_ids": sorted(held),
        "reviewed_public_statement_changes": rewritten,
        "repository_count": len({row["repository"] for row in events}),
        "source_language_counts": dict(Counter(row["language"] for row in source_rows.values())),
        "target_language_counts": dict(Counter(row["language"] for row in target_rows.values())),
        "targets_with_public_pattern_signal": signals["targets_with_at_least_one_pattern_signal"],
        "model_calls": 0, "docker_image_pulls": 0, "docker_container_runs": 0, "tests_executed": 0,
        "output_sha256": {name: intake.sha256(output / name) for name in artifacts},
    }
    if resolved_scope:
        receipt["inputs"].update({f"scope-review-004/{key}": value for key, value in RESOLVED_SCOPE_PINS.items()})
    intake.save(output / "receipt.json", receipt)
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--targets-parquet", type=Path, required=True)
    parser.add_argument("--sources-parquet", type=Path, required=True)
    parser.add_argument("--resolved-scope", action="store_true")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(build(args.targets_parquet, args.sources_parquet, args.output, args.resolved_scope), sort_keys=True))


if __name__ == "__main__":
    main()
