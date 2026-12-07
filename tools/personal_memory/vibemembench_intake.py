"""Prepare the pinned VibeMemBench online sequence without models or containers."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from collections import Counter, defaultdict
from datetime import UTC, datetime
from pathlib import Path

import pyarrow.parquet as parquet

WORKSPACE = Path(__file__).resolve().parents[2]
PREFLIGHT = WORKSPACE / "artifacts/memory-rule-search/vibemembench-online-20261124-001/preflight"
RECEIPT_PINS = {
    "metadata-preflight-receipt-001.json": (
        "acf6fe56f51007705c2b48f85b354a427320b8f72a706e044f515be040293a67"
    ),
    "chronology-001/receipt.json": (
        "16ef87dfad034f5f347a982fad5846bb05319d9f7d4d1ca01012e6607f2ed777"
    ),
    "chronology-002/receipt.json": (
        "aa244e419ff45ee0962c9250db83d6908992e3d32a259fdedfc8cfc818ca4450"
    ),
}
PUBLIC_FIELDS = ("problem_statement", "base_commit", "image_name")
IDENTITY_FIELDS = ("instance_id", "repo", "language", "created_at")
EVALUATOR_FIELDS = ("test_patch", "FAIL_TO_PASS", "PASS_TO_PASS", "install_config")
COMMIT = re.compile(r"[0-9a-f]{40}\Z")
IMAGE = re.compile(r"docker\.io/swerebenchv2/[a-z0-9_.-]+:[A-Za-z0-9_.-]+\Z")
PR_LINK = re.compile(r"https?://github\.com/([\w.-]+/[\w.-]+)/(?:pull|issues)/(\d+)")
FILE_PATH = re.compile(r"(?<![\w./])(?:[\w.+-]+/)+[\w.+-]+\.(?:py|go|rs|ts|js|kt|swift|java|php)\b")
CODE_IDENTIFIER = re.compile(
    r"\b(?:[a-zA-Z][a-zA-Z0-9]*(?:_[a-zA-Z0-9]+)+|[A-Z][a-zA-Z0-9]+Error|[A-Z]+\d{3,})\b"
)
COMMON_IDENTIFIERS = {"AssertionError", "NameError", "RuntimeError", "TypeError", "ValueError"}


def sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def load_json(path: Path) -> dict:
    return json.loads(path.read_bytes())


def require_digest(path: Path, expected: str) -> None:
    if sha256(path) != expected:
        raise ValueError(f"Input digest does not match its pinned value: {path.name}")


def verify_inputs() -> dict[str, dict]:
    receipts = {}
    for name, digest in RECEIPT_PINS.items():
        path = PREFLIGHT / name
        require_digest(path, digest)
        receipt = load_json(path)
        receipts[name] = receipt
        outputs = receipt["outputs"]
        if isinstance(outputs, list):
            outputs = {item["artifact"]: item["sha256"] for item in outputs}
        for artifact, artifact_sha in outputs.items():
            require_digest(path.parent / artifact, artifact_sha)
    return receipts


def utc(value: datetime | str) -> datetime:
    when = datetime.fromisoformat(value) if isinstance(value, str) else value
    if when.tzinfo is None:
        return when.replace(tzinfo=UTC)
    return when.astimezone(UTC)


def read_public_rows(path: Path, ids: set[str], expected: dict) -> dict[str, dict]:
    filespec = path.resolve(strict=True)
    if filespec.is_relative_to(WORKSPACE):
        raise ValueError("Canonical Parquet must reside outside the solver workspace")
    require_digest(filespec, expected["sha256"])
    selected = parquet.read_table(
        filespec,
        columns=[*IDENTITY_FIELDS, *PUBLIC_FIELDS],
        filters=[[("instance_id", "in", sorted(ids))]],
    ).to_pylist()
    rows = {row["instance_id"]: row for row in selected}
    if set(rows) != ids or len(rows) != len(selected):
        raise ValueError("Pinned public rows do not provide exactly the requested distinct IDs")
    for instance, row in rows.items():
        if (
            not COMMIT.fullmatch(row["base_commit"])
            or not IMAGE.fullmatch(row["image_name"])
            or not isinstance(row["problem_statement"], str)
            or not row["problem_statement"].strip()
            or not row["repo"]
            or not row["language"]
            or row["created_at"] is None
        ):
            raise ValueError(f"Public identity is incomplete or malformed: {instance}")
    return rows


def availability(path: Path, input_pin: dict, eligible_ids: set[str]) -> dict:
    """Inspect only the footer schema and the IDs already proved public and present."""
    file = parquet.ParquetFile(path)
    schema = file.schema_arrow
    schema_types = {name: str(schema.field(name).type) for name in EVALUATOR_FIELDS}
    return {
        "dataset_revision": input_pin["dataset_revision"],
        "dataset_uri": input_pin["url"],
        "sha256": input_pin["sha256"],
        "schema_availability": schema_types,
        "eligible_task_count": len(eligible_ids),
        "eligible_ids_sha256": hashlib.sha256("\n".join(sorted(eligible_ids)).encode()).hexdigest(),
    }


def frozen_history() -> tuple[dict[str, dict], dict[str, dict], set[str], set[str]]:
    index = load_json(PREFLIGHT / "candidate-index-001.json")
    holds = load_json(PREFLIGHT / "safety-review-holds-001.json")
    target_holds = {row["target_id"] for row in holds["target_holds"]}
    source_holds = set(holds["unique_source_holds"])
    sources = load_json(PREFLIGHT / "chronology-001/source-merge-facts.json")["sources"]
    deltas = load_json(PREFLIGHT / "chronology-002/replacement-merge-facts.json")
    sources.update(deltas["source_replacements"])
    verified = load_json(PREFLIGHT / "chronology-002/target-edge-chronology.json")["targets"]
    targets = {row["target_id"]: row for row in verified}
    original = {row["target_id"]: row for row in index["target_records"]}
    if len(targets) != len(verified) or set(targets) != set(original):
        raise ValueError("Chronology does not cover the exact pinned target set")

    selected_sources = set()
    edge_count = 0
    for instance, target in targets.items():
        edges = target["edge_ids_by_status"]
        if set(edges) - {"MERGED_BEFORE_TARGET_CREATED", "MERGED_AT_OR_AFTER_TARGET_CREATED"}:
            raise ValueError(f"Unresolved edge in the pinned chronology: {instance}")
        earlier = edges.get("MERGED_BEFORE_TARGET_CREATED", [])
        late = edges.get("MERGED_AT_OR_AFTER_TARGET_CREATED", [])
        if (
            not earlier
            or len(earlier) + len(late) != len(set(earlier + late))
            or set(earlier + late) != set(original[instance]["strictly_earlier_candidate_ids"])
        ):
            raise ValueError(f"Chronology must partition every frozen candidate edge: {instance}")
        cutoff = utc(target["target_created_at_utc"]).timestamp()
        for source in earlier + late:
            fact = sources[source]
            if fact["status"] != "PUBLIC_MERGE_TIMESTAMP_VERIFIED" or (
                fact["merge_epoch"] < cutoff
            ) != (source in earlier):
                raise ValueError(f"Edge does not match its pinned timestamp: {instance}")
        target["allowed_prior_source_ids"] = sorted(
            earlier, key=lambda source: (sources[source]["merge_epoch"], source)
        )
        selected_sources.update(earlier)
        edge_count += len(earlier)

    if (
        (len(targets), len(selected_sources), edge_count) != (110, 2362, 3680)
        or (len(target_holds), len(source_holds)) != (1, 35)
        or (set(targets) | selected_sources) & (target_holds | source_holds)
        or set(targets) & selected_sources
    ):
        raise ValueError("Frozen VibeMemBench history coverage or exclusions differ")
    return (
        targets,
        {source: sources[source] for source in selected_sources},
        target_holds,
        source_holds,
    )


def build_sequence(targets: dict, sources: dict, public_rows: dict[str, dict]) -> list[dict]:
    events = []
    for instance, fact in sources.items():
        events.append(
            {
                "role": "history_source",
                "instance_id": instance,
                "repository": public_rows[instance]["repo"],
                "language": public_rows[instance]["language"],
                "available_from_utc": utc(fact["merge_time_utc"]).isoformat(),
                "merge_commit": fact["merge_commit_sha"],
            }
        )
    for instance, target in targets.items():
        item = public_rows[instance]
        cutoff = utc(target["target_created_at_utc"])
        if cutoff != utc(item["created_at"]):
            raise ValueError(f"Target timestamp drift: {instance}")
        for source_id in target["allowed_prior_source_ids"]:
            source = public_rows[source_id]
            if (
                source["repo"] != item["repo"]
                or source["language"] != item["language"]
                or utc(source["created_at"]) >= cutoff
            ):
                raise ValueError(f"Cross-context or late history: {instance}")
        events.append(
            {
                "role": "paired_target",
                "instance_id": instance,
                "repository": item["repo"],
                "language": item["language"],
                "available_from_utc": cutoff.isoformat(),
                "allowed_prior_source_ids": target["allowed_prior_source_ids"],
            }
        )

    events.sort(
        key=lambda event: (
            utc(event["available_from_utc"]),
            event["role"] == "history_source",
            event["instance_id"],
        )
    )
    prior = set()
    for position, event in enumerate(events, start=1):
        event["position"] = position
        if event["role"] == "history_source":
            prior.add(event["instance_id"])
        elif not set(event["allowed_prior_source_ids"]).issubset(prior):
            raise ValueError("History source must appear before each allowed target")
    return events


def relation_signals(events: list[dict], public_rows: dict[str, dict]) -> dict:
    file_paths = {}
    identifiers = {}
    frequency = defaultdict(Counter)
    for instance, row in public_rows.items():
        statement = row["problem_statement"]
        file_paths[instance] = set(FILE_PATH.findall(statement))
        identifiers[instance] = set(CODE_IDENTIFIER.findall(statement)) - COMMON_IDENTIFIERS
        frequency[row["repo"]].update(identifiers[instance])

    targets = []
    for event in events:
        if event["role"] != "paired_target":
            continue
        instance = event["instance_id"]
        repo = event["repository"]
        text = public_rows[instance]["problem_statement"]
        links = {
            (owner_repo.casefold(), int(number)) for owner_repo, number in PR_LINK.findall(text)
        }
        hints = []
        for source_id in event["allowed_prior_source_ids"]:
            source_number = int(source_id.rsplit("-", maxsplit=1)[-1])
            direct_link = (repo.casefold(), source_number) in links
            paths = file_paths[instance] & file_paths[source_id]
            common = identifiers[instance] & identifiers[source_id]
            rare = {identifier for identifier in common if frequency[repo][identifier] <= 3}
            if direct_link or paths or rare:
                hints.append(
                    {
                        "source_id": source_id,
                        "explicit_same_repo_issue_link": direct_link,
                        "shared_file_path_count": len(paths),
                        "shared_repo_rare_identifier_count": len(rare),
                    }
                )
        targets.append(
            {
                "target_id": instance,
                "sources_with_public_pattern_signal": hints,
                "earlier_source_count": len(event["allowed_prior_source_ids"]),
            }
        )
    return {
        "status": "PUBLIC_TEXT_RELATION_HINTS_ONLY",
        "dispatch_allowed": False,
        "method": (
            "Exact same-repository issue link, shared repository-style file path, or shared "
            "structured identifier occurring in at most three audited inputs in that repository."
        ),
        "limit": "These signals do not establish shared behavior, implementation use, or a gain.",
        "target_count": len(targets),
        "targets_with_at_least_one_pattern_signal": sum(
            bool(row["sources_with_public_pattern_signal"]) for row in targets
        ),
        "targets": targets,
    }


def save(path: Path, document: dict) -> None:
    with path.open("x", encoding="utf-8") as output:
        json.dump(document, output, ensure_ascii=False, sort_keys=True, indent=2)
        output.write("\n")


def build_intake(targets_parquet: Path, sources_parquet: Path, output: Path) -> dict:
    output = output.resolve()
    if output.parent != PREFLIGHT or output.exists():
        raise ValueError("Output must be a new child of the VibeMemBench preflight directory")
    receipts = verify_inputs()
    target_pin, source_pin, _ = receipts["metadata-preflight-receipt-001.json"]["inputs"]
    targets, sources, target_holds, source_holds = frozen_history()
    target_rows = read_public_rows(targets_parquet, set(targets), target_pin)
    source_rows = read_public_rows(sources_parquet, set(sources), source_pin)
    rows = target_rows | source_rows
    events = build_sequence(targets, sources, rows)
    signals = relation_signals(events, rows)
    evaluator = {
        "status": "SCHEMA_AND_EXACT_TASK_RECORD_AVAILABILITY_VERIFIED",
        "dispatch_allowed": False,
        "evaluator_only_inputs_must_be_provisioned_from_pinned_parquets": [
            availability(targets_parquet, target_pin, set(targets)),
            availability(sources_parquet, source_pin, set(sources)),
        ],
        "limits": [
            "This verifies canonical task ID coverage and field schemas using Parquet metadata.",
            "Exact test identifiers and test patches were not decoded or exported.",
            "Per-row tests, image availability, execution, and isolation remain pending.",
        ],
    }
    output.mkdir()
    artifacts = {
        "ordered-sequence.json": {
            "status": "METADATA_TIMELINE_ONLY",
            "dispatch_allowed": False,
            "expected_initial_memory": "EMPTY_PER_REPOSITORY",
            "required_target_conditions": ["WITH_HISTORY", "NO_HISTORY"],
            "limits": [
                "Install no historical cards before a source task executes and writes one.",
                "A target can receive only a card from a source in its exact allowed list.",
                "A target's two arms may not write back to later target runs.",
                "Task safety and lesson applicability require independent review.",
            ],
            "events": events,
        },
        "solver-input-projection.json": {
            "status": "OPERATOR_STORE_EXACT_ROW_PROJECTION",
            "dispatch_allowed": False,
            "mount_policy": "Project only the current row into the solver workspace.",
            "tasks": {
                instance: {field: row[field] for field in PUBLIC_FIELDS}
                for instance, row in rows.items()
            },
        },
        "evaluator-availability.json": evaluator,
        "public-relation-signals.json": signals,
    }
    for filename, document in artifacts.items():
        save(output / filename, document)
    receipt = {
        "status": "INTAKE_AND_CHRONOLOGY_VERIFIED",
        "dispatch_allowed": False,
        "inputs": RECEIPT_PINS,
        "tool_sha256": sha256(Path(__file__)),
        "source_candidate_count": len(sources),
        "paired_target_count": len(targets),
        "chronological_edge_count": sum(
            len(row["allowed_prior_source_ids"]) for row in targets.values()
        ),
        "excluded_safety_target_count": len(target_holds),
        "excluded_safety_source_count": len(source_holds),
        "repository_count": len({row["repository"] for row in events}),
        "source_language_counts": dict(Counter(row["language"] for row in source_rows.values())),
        "target_language_counts": dict(Counter(row["language"] for row in target_rows.values())),
        "targets_with_public_pattern_signal": signals["targets_with_at_least_one_pattern_signal"],
        "model_calls": 0,
        "docker_image_pulls": 0,
        "docker_container_runs": 0,
        "tests_executed": 0,
        "output_sha256": {name: sha256(output / name) for name in artifacts},
    }
    save(output / "receipt.json", receipt)
    return receipt


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--targets-parquet", required=True, type=Path)
    parser.add_argument("--sources-parquet", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    options = parser.parse_args()
    receipt = build_intake(options.targets_parquet, options.sources_parquet, options.output)
    print(json.dumps(receipt, ensure_ascii=False, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
