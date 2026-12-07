"""Predeclared controls and honest denominators for the five-stage probe study.

These utilities do not execute models. Synthetic diagnostic results stay separate
from SWE tasks. A tokenizer proxy is explicitly not provider billing telemetry.
"""
from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from dataclasses import dataclass
from typing import Callable

from agent_memory_lab.experiment_orchestrator.memory_probe_memory import SourceValidatedMemory


def canonical_hash(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False, allow_nan=False).encode()).hexdigest()


def render_variant(card: SourceValidatedMemory, variant: str) -> str:
    """Three deterministic reductions of exactly one frozen source evidence card.

    This compares representations, not independently trained extraction models.
    Missing failure evidence remains missing; no trial-and-error is manufactured.
    """
    common = {"source_task": card.source_task_id, "source_validation": "target and regression passed"}
    if variant == "summary":
        content = {"result": card.correction, "explanation": card.explanation}
    elif variant == "contrast":
        content = {"observed_failure": card.failed_approach or "No unsuccessful approach was observed.",
                   "successful_correction": card.correction, "explanation": card.explanation}
    elif variant == "scoped":
        content = {name: getattr(card, name) for name in (
            "trigger", "scope", "failed_approach", "correction", "explanation",
            "preserve", "do_not_apply_when")}
    else:
        raise ValueError("unknown source evidence representation")
    return json.dumps({**common, **content}, ensure_ascii=False, sort_keys=True, indent=2)


def matched_token_texts(texts: list[str], encode: Callable, *, ceiling: int = 2048) -> list[str]:
    """Equalize the entire rendered body under one declared tokenizer proxy.

    No semantic field is truncated to meet a budget. Padding is explicitly inert.
    The encoding itself and its data hash must be pinned by the calling campaign.
    """
    if not texts or any(not isinstance(text, str) or not text for text in texts):
        raise ValueError("nonempty memory texts are required")
    wrapped = [text + "\n\n[Inert length-control padding; ignore:" for text in texts]
    target = max(len(encode(text + "]")) for text in wrapped) + 8
    if target > ceiling:
        raise ValueError("memory exceeds token ceiling; do not silently truncate evidence")
    result = []
    for text in wrapped:
        # In o200k_base a separate ' .' contributes one token. Verify rather
        # than assume token additivity at the prefix and suffix boundaries.
        candidates = (text + " ." * count + "]" for count in range(target + 2))
        padded = next((item for item in candidates if len(encode(item)) == target), None)
        if padded is None:
            raise ValueError("could not exactly match declared proxy token counts")
        result.append(padded)
    return result


@dataclass(frozen=True)
class BankEntry:
    card: SourceValidatedMemory
    family: str
    version: str
    position: int


def select_bank(entries: list[BankEntry], *, policy: str, family: str, version: str,
                encode: Callable, token_budget: int = 2048) -> tuple[list[BankEntry], str, dict]:
    """An append-only stress baseline and an explicit scope/version controller.

    Scope/version are public task declarations, never hidden-test verdicts. The
    controller is an oracle metadata policy, not an evaluated learned retriever.
    Old records remain in the audit bank even when ineligible for current use.
    """
    if policy not in {"none", "fixed", "append", "scoped"}:
        raise ValueError("unsupported bank policy")
    eligible = [] if policy == "none" else list(entries)
    if policy == "scoped":
        eligible = [item for item in entries if item.family == family and item.version == version]
        # Keep one newest record per source task; older records remain auditable.
        seen = set()
        deduplicated = []
        for item in reversed(eligible):
            if item.card.source_task_id not in seen:
                seen.add(item.card.source_task_id)
                deduplicated.append(item)
        eligible = list(reversed(deduplicated))
    selected: list[BankEntry] = []
    body = ""
    for item in reversed(eligible):
        candidate = "\n\n".join(render_variant(entry.card, "scoped")
                                for entry in [item, *selected])
        if len(encode(candidate)) <= token_budget:
            selected.insert(0, item)
            body = candidate
    return selected, body, {
        "stored_entries": len(entries), "eligible_entries": len(eligible),
        "selected_entries": len(selected), "proxy_tokens": len(encode(body)),
        "ineligible_entries": len(entries) - len(eligible),
        "capacity_excluded_entries": len(eligible) - len(selected),
        "selected_ids": [entry.card.memory_id for entry in selected],
        "content_sha256": hashlib.sha256(body.encode()).hexdigest(),
    }


def summarize_cells(cells: list[dict]) -> dict:
    """Separate target correctness, regression, and paired negative transfer."""
    groups = defaultdict(list)
    for cell in cells:
        groups[(cell["stage"], cell["dataset"], cell["arm"])].append(cell)
    by_group = []
    for (stage, dataset, arm), rows in sorted(groups.items()):
        evaluable = [row for row in rows if row.get("status") == "completed"
                     and type(row.get("target_pass")) is bool
                     and type(row.get("regression_pass")) is bool]
        safe = sum(row["target_pass"] and row["regression_pass"] for row in evaluable)
        regression = sum(not row["regression_pass"] for row in evaluable)
        by_group.append({"stage": stage, "dataset": dataset, "arm": arm,
                         "assigned": len(rows), "evaluable": len(evaluable),
                         "safe_success_count": safe,
                         "safe_success_rate_evaluable": safe / len(evaluable) if evaluable else None,
                         "safe_success_rate_assigned": safe / len(rows),
                         "patch_regression_count": regression,
                         "patch_regression_rate": regression / len(evaluable) if evaluable else None,
                         "exposed": sum(row.get("exposed") is True for row in rows),
                         "elapsed_seconds": sum(row.get("elapsed_seconds", 0) for row in rows)})
    baselines = {}
    for row in cells:
        if row["arm"] == "none":
            key = (row["stage"], row["dataset"], row.get("scenario_id"), row["task_id"], row.get("repetition", 1),
                   row.get("position", 0), row.get("checkpoint", False))
            if key in baselines:
                raise ValueError("ambiguous paired baseline")
            baselines[key] = row
    pairs = []
    for row in cells:
        if row["arm"] == "none":
            continue
        key = (row["stage"], row["dataset"], row.get("scenario_id"), row["task_id"], row.get("repetition", 1),
               row.get("position", 0), row.get("checkpoint", False))
        base = baselines.get(key)
        if base is None:
            continue
        valid = (base.get("status") == row.get("status") == "completed"
                 and all(type(value.get(field)) is bool for value in (base, row)
                         for field in ("target_pass", "regression_pass")))
        base_safe = base.get("target_pass") is True and base.get("regression_pass") is True
        memory_safe = row.get("target_pass") is True and row.get("regression_pass") is True
        pairs.append({"stage": row["stage"], "dataset": row["dataset"], "arm": row["arm"],
                      "scenario_id": row.get("scenario_id"), "task_id": row["task_id"],
                      "position": row.get("position", 0),
                      "checkpoint": row.get("checkpoint", False), "evaluable_pair": valid,
                      "gain": (not base_safe and memory_safe) if valid else None,
                      "interference": (base_safe and not memory_safe) if valid else None})
    return {"groups": by_group, "paired_comparisons": pairs,
            "memory_applied": "unobserved",
            "statistical_scope": "Exploratory diagnostic; zero observed regressions is not noninferiority."}
