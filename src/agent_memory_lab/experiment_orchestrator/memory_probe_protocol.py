"""Small, sealed memory probes, deliberately separate from learning-v1.

The schedule randomizes complete comparison blocks and rotates arm positions.
The report preserves assigned denominators, including absent and interrupted
cells.  Exposure is an observation about supplied context, never proof of use.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import asdict, dataclass, fields
from pathlib import Path
from typing import Literal

from agent_memory_lab.models.memory import validate_stable_identifier

PROBE_SCHEMA_VERSION = "memory-probe-v1"
ProbeArm = Literal["none", "matched", "mismatched"]
ProbeRelation = Literal["related", "unrelated", "counterexample"]
ProbeStatus = Literal[
    "completed", "timeout", "infrastructure_failed", "not_started", "source_unavailable"
]
_ARMS = ("none", "matched", "mismatched")
_STATUSES = ("completed", "timeout", "infrastructure_failed", "not_started", "source_unavailable")
_FAILURE_CODE = re.compile(r"[a-z][a-z0-9_-]{0,127}\Z")


def _identifier(name: str, value: object) -> None:
    if type(value) is not str:
        raise ValueError(f"{name} must be a string")
    validate_stable_identifier(name, value)


def _integer(name: str, value: object, *, minimum: int = 1) -> None:
    if type(value) is not int or value < minimum:
        raise ValueError(f"{name} must be an integer >= {minimum}")


def _choice(name: str, value: object, choices: tuple[str, ...]) -> None:
    if type(value) is not str or value not in choices:
        raise ValueError(f"unsupported {name}")


@dataclass(frozen=True)
class ProbeTask:
    scenario_id: str
    coding_task_id: str

    def __post_init__(self) -> None:
        _identifier("scenario_id", self.scenario_id)
        _identifier("coding_task_id", self.coding_task_id)


@dataclass(frozen=True)
class ProbeEpisode:
    episode_id: str
    source: ProbeTask
    target: ProbeTask
    relation: ProbeRelation = "related"
    memory_source_episode_id: str | None = None

    def __post_init__(self) -> None:
        _identifier("episode_id", self.episode_id)
        if type(self.source) is not ProbeTask or type(self.target) is not ProbeTask:
            raise ValueError("source and target must be ProbeTask values")
        if self.source == self.target:
            raise ValueError("source and target must be different tasks")
        _choice("relation", self.relation, ("related", "unrelated", "counterexample"))
        if self.memory_source_episode_id is not None:
            _identifier("memory_source_episode_id", self.memory_source_episode_id)
            if self.memory_source_episode_id == self.episode_id:
                raise ValueError("mismatched memory must name a different episode")


@dataclass(frozen=True)
class ProbePlan:
    plan_id: str
    episodes: tuple[ProbeEpisode, ...]
    agent_id: str = "codex"
    arms: tuple[ProbeArm, ...] = ("none", "matched", "mismatched")
    repetitions: int = 1
    seed: int = 0
    source_effort: str = "low"
    writer_effort: str = "low"
    reader_effort: str = "low"
    source_max_attempts: int = 2
    source_timeout_seconds: int = 300
    reader_timeout_seconds: int = 300
    capture_timeout_seconds: int = 90
    evaluation_timeout_seconds: int = 180
    total_wall_seconds: int = 14_400
    max_memory_chars: int = 6_000

    def __post_init__(self) -> None:
        _identifier("plan_id", self.plan_id)
        _choice("agent_id", self.agent_id, ("codex", "claude-code"))
        if type(self.episodes) is not tuple or not self.episodes:
            raise ValueError("episodes must be a non-empty tuple")
        if any(type(episode) is not ProbeEpisode for episode in self.episodes):
            raise ValueError("episodes must contain ProbeEpisode values")
        ids = {episode.episode_id for episode in self.episodes}
        if len(ids) != len(self.episodes):
            raise ValueError("episode ids must be unique")
        if type(self.arms) is not tuple or not self.arms:
            raise ValueError("arms must be a non-empty tuple")
        for arm in self.arms:
            _choice("arm", arm, _ARMS)
        if len(self.arms) != len(set(self.arms)):
            raise ValueError("arms must be unique")
        for episode in self.episodes:
            other = episode.memory_source_episode_id
            if other is not None and other not in ids:
                raise ValueError("memory_source_episode_id must name a declared episode")
            if "mismatched" in self.arms and other is None:
                raise ValueError("mismatched arm requires explicit memory_source_episode_id")
            if other is not None:
                other_source = next(
                    item.source for item in self.episodes if item.episode_id == other
                )
                if other_source in (episode.source, episode.target):
                    raise ValueError(
                        "mismatched source must differ from the source and target task"
                    )
        _integer("seed", self.seed, minimum=0)
        for name in (
            "repetitions", "source_max_attempts", "source_timeout_seconds",
            "reader_timeout_seconds", "capture_timeout_seconds", "evaluation_timeout_seconds",
            "total_wall_seconds", "max_memory_chars",
        ):
            _integer(name, getattr(self, name))
        for name in ("source_effort", "writer_effort", "reader_effort"):
            _choice(name, getattr(self, name), ("low", "medium", "high"))


@dataclass(frozen=True)
class ProbeCell:
    cell_id: str
    episode_id: str
    arm: ProbeArm
    repetition: int

    def __post_init__(self) -> None:
        _identifier("cell_id", self.cell_id)
        _identifier("episode_id", self.episode_id)
        _choice("arm", self.arm, _ARMS)
        _integer("repetition", self.repetition)


@dataclass(frozen=True)
class ProbeCellResult:
    cell_id: str
    episode_id: str
    arm: ProbeArm
    repetition: int
    status: ProbeStatus
    target_pass: bool | None
    regression_pass: bool | None
    elapsed_seconds: float
    selected_memory_ids: tuple[str, ...] = ()
    exposed_memory_ids: tuple[str, ...] = ()
    failure_reason: str | None = None

    def __post_init__(self) -> None:
        ProbeCell(self.cell_id, self.episode_id, self.arm, self.repetition)
        _choice("status", self.status, _STATUSES)
        for name in ("target_pass", "regression_pass"):
            value = getattr(self, name)
            if self.status == "completed":
                if type(value) is not bool:
                    raise ValueError("completed results require both test outcomes")
            elif value is not None:
                raise ValueError("incomplete results cannot claim test outcomes")
        if (
            type(self.elapsed_seconds) not in (int, float)
            or not math.isfinite(self.elapsed_seconds)
            or self.elapsed_seconds < 0
        ):
            raise ValueError("elapsed_seconds must be finite and non-negative")
        for name in ("selected_memory_ids", "exposed_memory_ids"):
            values = getattr(self, name)
            if type(values) is not tuple:
                raise ValueError(f"{name} must be a tuple")
            for value in values:
                _identifier(name, value)
            if len(values) != len(set(values)):
                raise ValueError(f"{name} must be unique")
        if not set(self.exposed_memory_ids).issubset(self.selected_memory_ids):
            raise ValueError("exposed memory must first be selected")
        if self.arm == "none" and self.selected_memory_ids:
            raise ValueError("none arm cannot select or expose memory")
        if self.failure_reason is not None and (
            type(self.failure_reason) is not str
            or _FAILURE_CODE.fullmatch(self.failure_reason) is None
        ):
            raise ValueError("failure_reason must be a payload-free failure code")
        if self.status == "completed" and self.failure_reason is not None:
            raise ValueError("completed results cannot carry infrastructure failure reasons")


def _canonical(value: object) -> str:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False
    )


def _plan_payload(plan: ProbePlan) -> dict[str, object]:
    if type(plan) is not ProbePlan:
        raise ValueError("plan must be a ProbePlan")
    # A JSON round trip makes the in-memory wire representation JSON-native too.
    return json.loads(_canonical(asdict(plan)))


def seal_probe_plan(plan: ProbePlan) -> str:
    """Commit every declared variable; never include outputs in the commitment."""
    payload = {"schema_version": PROBE_SCHEMA_VERSION, "plan": _plan_payload(plan)}
    return hashlib.sha256(_canonical(payload).encode("utf-8")).hexdigest()


def probe_plan_to_dict(plan: ProbePlan) -> dict[str, object]:
    return {
        "schema_version": PROBE_SCHEMA_VERSION,
        "plan": _plan_payload(plan),
        "seal": seal_probe_plan(plan),
    }


def _object(value: object, names: set[str], label: str) -> dict:
    if type(value) is not dict or set(value) != names:
        raise ValueError(f"{label} must have exactly the declared fields")
    return value


def _field_names(cls: type) -> set[str]:
    return {field.name for field in fields(cls)}


def probe_plan_from_dict(value: object) -> ProbePlan:
    envelope = _object(value, {"schema_version", "plan", "seal"}, "probe plan envelope")
    if envelope["schema_version"] != PROBE_SCHEMA_VERSION:
        raise ValueError("unsupported probe schema_version")
    payload = dict(_object(envelope["plan"], _field_names(ProbePlan), "probe plan"))
    if type(payload["episodes"]) is not list or type(payload["arms"]) is not list:
        raise ValueError("episodes and arms must be JSON arrays")
    episodes = []
    for value in payload["episodes"]:
        episode = dict(_object(value, _field_names(ProbeEpisode), "probe episode"))
        for name in ("source", "target"):
            task = _object(episode[name], _field_names(ProbeTask), "probe task")
            episode[name] = ProbeTask(**task)
        episodes.append(ProbeEpisode(**episode))
    payload["episodes"] = tuple(episodes)
    payload["arms"] = tuple(payload["arms"])
    plan = ProbePlan(**payload)
    if type(envelope["seal"]) is not str or envelope["seal"] != seal_probe_plan(plan):
        raise ValueError("probe plan seal does not match its contents")
    return plan


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON object key")
        result[key] = value
    return result


def _reject_constant(value: str) -> None:
    raise ValueError("non-finite JSON numbers are unsupported")


def dump_probe_plan(plan: ProbePlan, path: Path | str) -> None:
    Path(path).write_text(_canonical(probe_plan_to_dict(plan)) + "\n", encoding="utf-8")


def load_probe_plan(path: Path | str) -> ProbePlan:
    value = json.loads(
        Path(path).read_text(encoding="utf-8"),
        object_pairs_hook=_unique_object,
        parse_constant=_reject_constant,
    )
    return probe_plan_from_dict(value)


def build_probe_schedule(plan: ProbePlan) -> tuple[ProbeCell, ...]:
    """Interleave complete episode/repetition blocks with balanced arm positions.

    All arms occur once per block; positions differ by at most one across all
    blocks. Hash ordering makes replay independent of Python's random module.
    Repetitions are one-based and cell identities bind the sealed plan.
    """
    seal = seal_probe_plan(plan)

    def order_key(value: object) -> str:
        return hashlib.sha256(_canonical([plan.seed, value]).encode()).hexdigest()

    blocks = sorted(
        ((episode.episode_id, repetition) for episode in plan.episodes
         for repetition in range(1, plan.repetitions + 1)),
        key=order_key,
    )
    arms = sorted(plan.arms, key=order_key)
    cells = []
    for block_index, (episode_id, repetition) in enumerate(blocks):
        offset = block_index % len(arms)
        for arm in arms[offset:] + arms[:offset]:
            identity = _canonical([seal, episode_id, arm, repetition])
            cell_id = "probe-" + hashlib.sha256(identity.encode()).hexdigest()[:24]
            cells.append(ProbeCell(cell_id, episode_id, arm, repetition))
    return tuple(cells)


def probe_cell_result_to_dict(result: ProbeCellResult) -> dict[str, object]:
    if type(result) is not ProbeCellResult:
        raise ValueError("result must be a ProbeCellResult")
    return json.loads(_canonical(asdict(result)))


def probe_cell_result_from_dict(value: object) -> ProbeCellResult:
    payload = dict(_object(value, _field_names(ProbeCellResult), "probe cell result"))
    for name in ("selected_memory_ids", "exposed_memory_ids"):
        if type(payload[name]) is not list:
            raise ValueError(f"{name} must be a JSON array")
        payload[name] = tuple(payload[name])
    return ProbeCellResult(**payload)


def _rate(numerator: int, denominator: int) -> float | None:
    return numerator / denominator if denominator else None


def _safe_success(result: ProbeCellResult) -> bool:
    return result.target_pass is True and result.regression_pass is True


def _arm_summary(results: list[ProbeCellResult]) -> dict[str, object]:
    evaluable = [result for result in results if result.status == "completed"]
    assigned = len(results)
    safe = sum(_safe_success(result) for result in evaluable)
    regression = sum(result.regression_pass is False for result in evaluable)
    counts = Counter(result.status for result in results)
    return {
        "assigned": assigned,
        "evaluable": len(evaluable),
        "coverage": _rate(len(evaluable), assigned),
        "status_counts": {status: counts[status] for status in _STATUSES},
        "safe_success": {
            "count": safe,
            "rate_all_assigned": _rate(safe, assigned),
            "rate_evaluable": _rate(safe, len(evaluable)),
        },
        "patch_regression": {
            "count": regression,
            "rate_all_assigned": _rate(regression, assigned),
            "rate_evaluable": _rate(regression, len(evaluable)),
        },
        "memory_selected_cells": sum(bool(result.selected_memory_ids) for result in results),
        "memory_exposed_cells": sum(bool(result.exposed_memory_ids) for result in results),
        "elapsed_seconds": sum(result.elapsed_seconds for result in results),
    }


def build_probe_report(
    plan: ProbePlan, results: Iterable[ProbeCellResult]
) -> dict[str, object]:
    """Account for every assigned cell and only compare fully evaluated pairs."""
    schedule = build_probe_schedule(plan)
    expected = {cell.cell_id: cell for cell in schedule}
    supplied = {}
    for result in results:
        if type(result) is not ProbeCellResult:
            raise ValueError("results must contain ProbeCellResult values")
        cell = expected.get(result.cell_id)
        if cell is None:
            raise ValueError("result cell is not assigned by this sealed plan")
        if (result.episode_id, result.arm, result.repetition) != (
            cell.episode_id, cell.arm, cell.repetition
        ):
            raise ValueError("result identity does not match the assigned cell")
        if result.cell_id in supplied:
            raise ValueError("duplicate result cell")
        supplied[result.cell_id] = result
    complete = [
        supplied.get(cell.cell_id) or ProbeCellResult(
            cell.cell_id, cell.episode_id, cell.arm, cell.repetition,
            "not_started", None, None, 0.0,
        )
        for cell in schedule
    ]
    by_key = {(result.episode_id, result.repetition, result.arm): result for result in complete}
    paired = {}
    if "none" in plan.arms:
        for arm in plan.arms:
            if arm == "none":
                continue
            counts: Counter[str] = Counter()
            for episode in plan.episodes:
                for repetition in range(1, plan.repetitions + 1):
                    baseline = by_key[(episode.episode_id, repetition, "none")]
                    memory = by_key[(episode.episode_id, repetition, arm)]
                    if baseline.status != "completed" or memory.status != "completed":
                        continue
                    counts["evaluable_pairs"] += 1
                    before, after = _safe_success(baseline), _safe_success(memory)
                    counts["gains"] += int(not before and after)
                    counts["losses"] += int(before and not after)
                    counts["both_success"] += int(before and after)
                    counts["both_failure"] += int(not before and not after)
            assigned = len(plan.episodes) * plan.repetitions
            paired[arm] = {
                "assigned_pairs": assigned,
                **{name: counts[name] for name in (
                    "evaluable_pairs", "gains", "losses", "both_success", "both_failure"
                )},
                "pair_coverage": _rate(counts["evaluable_pairs"], assigned),
                "loss_rate_all_assigned_pairs": _rate(counts["losses"], assigned),
                "loss_rate_evaluable_pairs": _rate(counts["losses"], counts["evaluable_pairs"]),
            }
    return {
        "schema_version": PROBE_SCHEMA_VERSION,
        "plan_id": plan.plan_id,
        "plan_seal": seal_probe_plan(plan),
        "assigned_cells": len(schedule),
        "recorded_cells": len(supplied),
        "per_arm": {
            arm: _arm_summary([result for result in complete if result.arm == arm])
            for arm in plan.arms
        },
        "paired_vs_none": paired,
        "cells": [probe_cell_result_to_dict(result) for result in complete],
        "interpretation": {
            "safe_success": "Both target and regression test sets passed in the same cell.",
            "missing_outcomes": "Missing or interrupted cells never count as passes; rates among "
            "evaluable cells are reported separately from rates over all assigned cells.",
            "patch_regression": "All-assigned regression rates count observed regressions only; "
            "they are lower bounds when evaluation coverage is incomplete.",
            "paired_losses": "Paired gains/losses use only pairs with both outcomes evaluated; "
            "small stochastic samples do not establish causation or long-term safety.",
            "memory_exposure": "Selected/exposed IDs describe supplied context, not reading, "
            "application, or causal usefulness. Application remains unknown.",
        },
    }
