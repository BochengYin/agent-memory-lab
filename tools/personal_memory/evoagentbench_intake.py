"""Bind EvoAgentBench's public solver inputs to its official SWE test specifications."""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime
import hashlib
from importlib.metadata import version
import json
from pathlib import Path


VERIFIED_SHA256 = "a45b1fe4e2f0c8390b2b2938ac83e92ed5979000856808f3679c07812e9e6dcd"
ENRICHED_SHA256 = "030cfd7f2a704c4c0226e7f104c725a3b41230b1d3517f9c915ad7ea5be3fa25"
INVENTORY_SHA256 = "034964a8ed1f60c2a24cb53bc1b1117f1526f9e37aca31fba29a1eaa8f97ee93"
CHRONOLOGY_RECEIPT_SHA256 = "932fc3d611059cbfeed16063be3c472ad8af3fa068d40fb316d143c3c5f64170"
SCOPE_REVIEW_SHA256 = "dc72f94b12b5795b79c3983abfa4fa2aa493a49f284fa339de94656b93622cc5"
SCHEMA = "personal-memory/evoagentbench-swe-intake/v1"


def _sha256(content):
    return hashlib.sha256(content).hexdigest()


def _write(path, value):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, sort_keys=True)
        stream.write("\n")
    return _sha256(path.read_bytes())


def _sequence(directory, metadata, reinstated):
    receipt_raw = (directory / "receipt.json").read_bytes()
    if _sha256(receipt_raw) != CHRONOLOGY_RECEIPT_SHA256:
        raise ValueError("expected the independently audited merge chronology")
    receipt = json.loads(receipt_raw)
    inputs = {}
    for name in ("retained-target-chronology.json", "source-merge-facts.json"):
        raw = (directory / name).read_bytes()
        if _sha256(raw) != receipt["outputs"][name]:
            raise ValueError("published chronology output differs from its receipt")
        inputs[name] = json.loads(raw)

    sources = inputs["source-merge-facts.json"]["sources"]
    targets = {item["target_id"]: item for item in inputs["retained-target-chronology.json"]["targets"]}
    admitted = {task["instance_id"]: task for task in metadata if task["status"] == "needs_environment_controls"}
    source_ids = {key for key, row in admitted.items() if row["split"] == "train"}
    target_ids = set(admitted) - source_ids
    if set(targets) != target_ids - reinstated or not source_ids <= set(sources):
        raise ValueError("chronology and data intake disagree on task membership")

    events = []
    source_order = sorted(source_ids, key=lambda key: (sources[key]["merge_epoch"], key))
    for key in source_order:
        fact, row = sources[key], admitted[key]
        if (fact["repository"] != row["repository"] or fact["duplicate_of_prior_nine"]
                or bool(fact["held_for_safety_review"]) != (key in reinstated)):
            raise ValueError("chronology admitted an excluded source")
        events.append((fact["merge_epoch"], {"role": "history_source", "instance_id": key,
                       "repository": row["repository"], "available_from_utc": fact["merge_time_utc"],
                       "merge_commit": fact["merge_commit_sha"]}))
    for key in target_ids:
        row = admitted[key]
        created_at = row["created_at"]
        when = datetime.fromisoformat(created_at).timestamp()
        expected = [source for source in source_order if sources[source]["merge_epoch"] < when]
        same = [source for source in expected if sources[source]["repository"] == row["repository"]]
        different = [source for source in expected if sources[source]["repository"] != row["repository"]]
        if key in targets:
            target = targets[key]
            if (target["target_repository"] != row["repository"]
                    or when != datetime.fromisoformat(target["target_created_at_utc"]).timestamp()
                    or set(expected) - reinstated != set(target["verified_earlier_source_ids"])
                    or set(same) - reinstated != set(target["verified_earlier_same_repository_ids"])
                    or set(different) - reinstated != set(target["verified_earlier_cross_repository_ids"])):
                raise ValueError("declared target history or scope differs from audited times")
        events.append((when, {"role": "paired_target", "instance_id": key, "repository": row["repository"],
                       "available_from_utc": created_at, "allowed_prior_source_ids": expected,
                       "same_repository_source_ids": same, "cross_repository_source_ids": different}))
    ordered = sorted(events, key=lambda event: (event[0], event[1]["instance_id"]))
    return [{"position": index, **event} for index, (_, event) in enumerate(ordered, 1)]


def build(dataset_path, enriched_path, inventory_path, chronology, output, scope_review=None):
    import pyarrow.parquet as parquet

    dataset_sha = _sha256(dataset_path.read_bytes())
    enriched_sha = _sha256(enriched_path.read_bytes())
    inventory_bytes = inventory_path.read_bytes()
    if (version("swebench") != "3.0.0" or dataset_sha != VERIFIED_SHA256
            or enriched_sha != ENRICHED_SHA256
            or _sha256(inventory_bytes) != INVENTORY_SHA256):
        raise ValueError("expected the documented adapter runtime and pinned input inventory")
    inventory = json.loads(inventory_bytes)
    reviews = {}
    if scope_review is not None:
        review_raw = scope_review.read_bytes()
        if _sha256(review_raw) != SCOPE_REVIEW_SHA256:
            raise ValueError("expected the pinned public task scope review")
        reviews = json.loads(review_raw)["reviews"]
        if set(reviews) != {row["instance_id"] for row in inventory["tasks"] if row["security_review"]} or not all(
                item["allow"] is True for item in reviews.values()):
            raise ValueError("task scope review does not match the provisional holds")
    table = parquet.ParquetFile(dataset_path)
    if not {"patch", "test_patch", "FAIL_TO_PASS", "PASS_TO_PASS"} <= set(table.schema_arrow.names):
        raise ValueError("required evaluator material is missing")
    public_columns = ("instance_id", "repo", "base_commit", "problem_statement", "created_at")
    public = {row["instance_id"]: row for row in table.read(columns=public_columns).to_pylist()}
    evaluator_rows = {row["instance_id"]: row for row in table.read().to_pylist()}
    enriched_columns = ("instance_id", "repo", "base_commit", "image", "eval_script", "eval_type", "log_parser",
                        "FAIL_TO_PASS", "PASS_TO_PASS")
    enriched = {row["instance_id"]: row for row in parquet.ParquetFile(enriched_path).read(
        columns=enriched_columns).to_pylist()}
    if len(public) != table.metadata.num_rows or set(public) != set(evaluator_rows) or set(public) != set(enriched):
        raise ValueError("dataset contains ambiguous instance IDs")

    counts = Counter()
    metadata, solver_rows, test_specs = [], {}, {}
    for task in inventory["tasks"]:
        instance, split = task["instance_id"], task["split"]
        row = public[instance]
        if (split not in ("train", "test") or any(row[name] != task[name] for name in (
                "repo", "base_commit", "created_at"))):
            raise ValueError("official membership or identity changed")
        source = evaluator_rows[instance]
        declared = enriched[instance]
        for partition, count_key in (("FAIL_TO_PASS", "target_selector_count"),
                                     ("PASS_TO_PASS", "regression_selector_count")):
            nodes = json.loads(source[partition])
            if len(nodes) != task[count_key] or nodes != declared[partition]:
                raise ValueError("official test declarations differ")
        counts[(split, "official")] += 1
        if task["prior_nine_campaign_exact_or_alias"] or (task["security_review"] and instance not in reviews):
            reason = "duplicate_previous_campaign" if task["prior_nine_campaign_exact_or_alias"] else "security_review"
            metadata.append({"instance_id": instance, "split": split, "status": reason})
            counts[(split, reason)] += 1
            continue
        if (declared["repo"] != row["repo"] or declared["base_commit"] != row["base_commit"]
                or declared["image"] != task["image"] or task["image_platform_from_official_tag"] != "linux/amd64"
                or not all(declared[key] for key in ("eval_script", "eval_type", "log_parser"))):
            raise ValueError("published evaluator specifications differ")
        if not isinstance(row["problem_statement"], str) or not row["problem_statement"].strip():
            raise ValueError("official public statement missing")
        question = row["problem_statement"]
        redaction = None
        if reviews.get(instance, {}).get("discard_external_command_line"):
            lines = question.splitlines(keepends=True)
            removed = [line for line in lines if "curl -v --digest --user " in line]
            if len(removed) != 1:
                raise ValueError("expected one public external demonstration command line")
            question = "".join(line for line in lines if line != removed[0])
            redaction = _sha256(removed[0].encode())
        solver_rows[instance] = {"problem_statement": question,
                                 "base_commit": row["base_commit"], "image_name": task["image"]}
        metadata.append({"instance_id": instance, "split": split, "repository": row["repo"],
                         "created_at": row["created_at"], "status": "needs_environment_controls",
                         "scope_reviewed": instance in reviews, "removed_public_line_sha256": redaction})
        test_specs[instance] = {
            "repository": row["repo"], "image_name": declared["image"],
            "evaluation_script_sha256": _sha256(declared["eval_script"].encode()),
            "evaluation_type": declared["eval_type"], "log_parser": declared["log_parser"],
            "declared_target_nodes": task["target_selector_count"],
            "declared_regression_nodes": task["regression_selector_count"],
        }
        counts[(split, "projected")] += 1
    if counts[("train", "official")] != 87 or counts[("test", "official")] != 56:
        raise ValueError("public projection does not cover the full registered split")
    sequence = _sequence(chronology, metadata, set(reviews))

    output.mkdir(parents=True, mode=0o700, exist_ok=False)
    pins = {
        "solver-input-projection.json": _write(output / "solver-input-projection.json", {
            "schema": SCHEMA, "tasks": solver_rows,
        }),
        "task-metadata.json": _write(output / "task-metadata.json", {"schema": SCHEMA, "tasks": metadata}),
        "ordered-sequence.json": _write(output / "ordered-sequence.json", {"schema": SCHEMA, "events": sequence}),
        "evaluator-availability.json": _write(output / "evaluator-availability.json", {
            "schema": SCHEMA, "dataset_sha256": dataset_sha, "enriched_dataset_sha256": enriched_sha,
            "swebench_version": version("swebench"),
            "test_specs": test_specs,
        }),
    }
    receipt = {"schema": SCHEMA, "projection_files": pins, "provider_calls": 0, "docker_calls": 0,
               "chronology_sha256": CHRONOLOGY_RECEIPT_SHA256,
               "scope_review_sha256": SCOPE_REVIEW_SHA256 if reviews else None,
               "dispatch_allowed": False,
               "counts": {split: {status: count for (name, status), count in counts.items() if name == split}
                          for split in ("train", "test")}}
    _write(output / "receipt.json", receipt)
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--enriched", type=Path, required=True)
    parser.add_argument("--metadata", type=Path, required=True)
    parser.add_argument("--chronology", type=Path, required=True)
    parser.add_argument("--scope-review", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(build(args.dataset, args.enriched, args.metadata, args.chronology, args.output,
                           args.scope_review), sort_keys=True))


if __name__ == "__main__":
    main()
