"""Freeze the 2 × 4 same-repository memory experiment from reviewed public metadata."""

from __future__ import annotations

import hashlib
from dataclasses import asdict, dataclass
from pathlib import Path

from tools.memory_rule_search.loop import digest, parse_json
from tools.memory_rule_search.repo_eval import SOLVER_SECONDS
from tools.memory_rule_search.repo_matrix_solvers import MODEL_SETTINGS

from . import external_history_cli as external

SCHEMA = "personal-memory/semantic-matrix-cohort/v1"
RECEIPT_SCHEMA = "personal-memory/semantic-matrix-preflight/v1"
REPETITIONS = 3
DELIVERY_TOKENS = 2048
GROUPS = ("A1", "B1", "C1", "D1", "A2", "B2", "C2", "D2")
# An even Williams design: rotate labels across targets and repetitions.
_ORDER = (0, 1, 7, 2, 6, 3, 5, 4)


@dataclass(frozen=True)
class Task:
    instance_id: str
    repository: str
    base_commit: str
    position: int
    question: str


@dataclass(frozen=True)
class Target:
    task: Task
    sources: tuple[str, ...]
    rationale: str


@dataclass(frozen=True)
class Cohort:
    sources: dict[str, Task]
    targets: tuple[Target, ...]
    manifest: dict
    specification_sha256: str

    @property
    def tasks(self) -> tuple[Task, ...]:
        return (*self.sources.values(), *(target.task for target in self.targets))


def arm_order(target_index: int, repetition: int) -> tuple[str, ...]:
    return tuple(GROUPS[(index + target_index + repetition) % len(GROUPS)] for index in _ORDER)


def load_cohort(path: Path) -> Cohort:
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 1024 * 1024:
        raise ValueError("expected an ordinary bounded cohort file")
    raw = path.read_bytes()
    document = parse_json(raw)
    study = external.STUDIES["vibemembench"]
    manifest = external._manifest(study)
    if (
        set(document) != {"schema", "manifest_sha256", "targets"}
        or document["schema"] != SCHEMA
        or document["manifest_sha256"] != study.manifest_sha
        or type(document["targets"]) is not list
        or len(document["targets"]) != 8
    ):
        raise ValueError("expected eight tasks bound to the current reviewed Vibe intake")
    intake = external._read(study.intake / "receipt.json", study.intake_sha)
    projection = external._read(
        study.intake / "solver-input-projection.json",
        intake["output_sha256"]["solver-input-projection.json"],
    )["tasks"]
    rows = {row["instance_id"]: row for row in manifest["rows"]}

    def task(instance_id: str, phase: str) -> Task:
        if type(instance_id) is not str or instance_id not in rows:
            raise ValueError("task is outside the reviewed public scope")
        row, item = rows[instance_id], projection[instance_id]
        question = item["problem_statement"]
        if (
            row["phase"] != phase
            or row["base_commit"] != item["base_commit"]
            or hashlib.sha256(question.encode()).hexdigest() != row["public_question_sha256"]
        ):
            raise ValueError(f"public task binding differs: {instance_id}")
        return Task(instance_id, row["repository"], row["base_commit"], row["position"], question)

    sources = {}
    targets = []
    for entry in document["targets"]:
        if (
            type(entry) is not dict
            or set(entry) != {"instance_id", "sources", "rationale"}
            or type(entry["sources"]) is not list
            or not entry["sources"]
            or any(type(item) is not str for item in entry["sources"])
            or len(set(entry["sources"])) != len(entry["sources"])
            or type(entry["rationale"]) is not str
            or not entry["rationale"].strip()
        ):
            raise ValueError("incomplete task or source selection rationale")
        target = task(entry["instance_id"], "paired_target")
        allowed = rows[target.instance_id]["arms"][0]["allowed_same_repository_source_ids"]
        for source_id in entry["sources"]:
            source = task(source_id, "history_source")
            if (
                source_id not in allowed
                or source.repository != target.repository
                or source.position >= target.position
            ):
                raise ValueError(f"invalid historical edge: {source_id} -> {target.instance_id}")
            sources[source_id] = source
        targets.append(
            Target(
                target,
                tuple(sorted(entry["sources"], key=lambda key: sources[key].position)),
                entry["rationale"],
            )
        )
    if (
        len({target.task.instance_id for target in targets}) != 8
        or len({t.task.repository for t in targets}) < 3
    ):
        raise ValueError("cohort needs eight distinct targets across at least three repositories")
    return Cohort(
        dict(sorted(sources.items(), key=lambda entry: entry[1].position)),
        tuple(targets),
        manifest,
        hashlib.sha256(raw).hexdigest(),
    )


def schedule(cohort: Cohort) -> dict:
    return {
        "cohort_sha256": cohort.specification_sha256,
        "upstream_manifest": cohort.manifest["upstream_intake"]["receipt_sha256"],
        "model": MODEL_SETTINGS["codex"],
        "solver_seconds": SOLVER_SECONDS,
        "writeback": {
            "trigger": "verified_target_and_regression_pass",
            "scope": "earlier_same_repository",
            "per_source": "shared_read_only_capture",
            "rows": {"1": "first_admitted", "2": "all_admitted"},
        },
        "retrieval": {
            "A": "none",
            "B": "reference_and_term_rank_then_assess_up_to_1",
            "C": "semantic_prefix_up_to_1",
            "D": "same_semantic_assessment_prefix_up_to_5",
            "delivery_proxy_token_budget": DELIVERY_TOKENS,
            "roles": ["implementation", "review"],
        },
        "repetitions": REPETITIONS,
        "sources": [
            {key: value for key, value in asdict(item).items() if key != "question"}
            for item in cohort.sources.values()
        ],
        "targets": [
            {
                "instance_id": target.task.instance_id,
                "repo": target.task.repository,
                "base_commit": target.task.base_commit,
                "sources": list(target.sources),
                "rationale": target.rationale,
                "arm_order": [list(arm_order(index, repeat)) for repeat in range(REPETITIONS)],
            }
            for index, target in enumerate(cohort.targets)
        ],
    }


def environment_digest(schedule_document: dict, evaluator_bindings: dict, controls: dict) -> str:
    return digest(
        {"schedule": schedule_document, "bindings": evaluator_bindings, "controls": controls}
    )
