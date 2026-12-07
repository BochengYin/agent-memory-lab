"""Bounded common-experience Pandas replay, with a read-only repeated probe.

This is overlap-labelled related-task reuse, not a clean transfer benchmark or
long-term accumulation study. Every file/stage is new; failed or partial runs
require a separate replay identity and an explicit recovery decision.
"""
from __future__ import annotations

import argparse
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import re
from typing import Callable

from agent_memory_lab.experiment_orchestrator.memory_probe_application import (
    _archive_implementation_sources, _implementation_manifest,
)
from agent_memory_lab.experiment_orchestrator.memory_probe_study_run import ROOT, Study
from agent_memory_lab.experiment_orchestrator.pandas_memory_bank import (
    BankSnapshot, CuratorDecision, CuratorRequest, PublicMemoryQuery, accumulate,
    initialize_bank,
)
from agent_memory_lab.experiment_orchestrator.pandas_memory_delivery import freeze_selection
from agent_memory_lab.experiment_orchestrator.pandas_probe_policy import pandas_runtime_profile
from agent_memory_lab.experiment_orchestrator.pandas_probe_writer_run import run_capture

SCENARIO = "featurebench-pandas-large-3"
SOURCE = "large-test-all-methods"
UPDATE = "large-test-describe"
PROBE = "large-test-info"
UPSTREAM = "82fa27153e5b646ecdb78cfc6ecf3e1750443892"
ARMS = ("none", "fixed", "append", "maintained")
LIMITATIONS = (
    "Related-task reuse diagnostic with known missing-definition overlap; not clean transfer.",
    "C0 and C1 repeat one info probe; they are not additional independent task instances.",
    "Describe and info both lack consensus_name_attr and concat_compat; direct repair reuse is possible.",
    "Info already defines all 29 all-methods public interfaces; seed usefulness is not guaranteed.",
    "No claim about unrelated tasks, counterexamples, or long-term regression risk.",
)


def _canonical(value) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n").encode()


def _hash(value) -> str:
    return hashlib.sha256(_canonical(value)).hexdigest()


def _create_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as stream:
        stream.write(_canonical(value))


def _safe_source(cell: dict, task: str) -> bool:
    return (cell.get("scenario_id") == SCENARIO and cell.get("task_id") == task
            and cell.get("source") is True and cell.get("status") == "completed"
            and cell.get("target_pass") is True and cell.get("regression_pass") is True
            and cell.get("cleanup_proven") is True)


def public_probe_query(scenario_root: Path) -> tuple[PublicMemoryQuery, dict]:
    """Read only public task text and repository-source metadata, once per replay."""
    import yaml
    metadata = yaml.safe_load((scenario_root / "scenario.yaml").read_text())
    tasks = {task["coding_task_id"]: task for task in metadata["coding_tasks"]}
    if metadata["scenario_id"] != SCENARIO or not {SOURCE, UPDATE, PROBE} <= tasks.keys():
        raise ValueError("Pandas public task inventory differs")
    if any(tasks[task]["repository_source"]["upstream_revision"] != UPSTREAM
           for task in (SOURCE, UPDATE, PROBE)):
        raise ValueError("Pandas tasks must share the declared upstream revision")
    path = scenario_root / tasks[PROBE]["specification_path"]
    if not path.resolve().is_relative_to((scenario_root / "public").resolve()):
        raise ValueError("probe query must come exclusively from a public specification")
    raw = path.read_bytes()
    query = PublicMemoryQuery.from_description(repo="pandas", upstream_revision=UPSTREAM,
                                              description=raw.decode("utf-8"))
    facts = {"query": asdict(query), "query_sha256": _hash(asdict(query)),
             "specification_path": tasks[PROBE]["specification_path"],
             "specification_sha256": hashlib.sha256(raw).hexdigest(),
             "probe_baseline_revision": tasks[PROBE]["repository_source"]["revision"],
             "upstream_revision": UPSTREAM, "source": "public_description_only"}
    return query, facts


def _assignment(replay_id: str, checkpoint: str, arm: str) -> dict:
    return {"cell_id": f"{replay_id}-{checkpoint}-{arm}", "task_id": PROBE,
            "scenario_id": SCENARIO, "dataset": "featurebench-pandas",
            "arm": arm, "family": "pandas-groupby", "repetition": 1,
            "checkpoint": checkpoint, "probe_write_enabled": False,
            "interpretation": "related_reuse_repeated_probe_not_independent_new_task"}


def run_replay(study, *, replay_id: str,
               curator: Callable[[CuratorRequest], CuratorDecision],
               capture=run_capture, seed_source_stage: str | None = None,
               query_loader=public_probe_query) -> dict:
    """Execute source A -> C0 -> common update -> C1 with isolated writer calls.

    ``curator`` must invoke an actual independent writer. It receives only its
    source-derived CuratorRequest, never a probe cell/result. Missing callbacks
    fail before starting any work. A rejected candidate remains an audited
    maintenance failure; infrastructure exceptions stop C1, not fake KEEP.
    """
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,31}", replay_id):
        raise ValueError("replay_id must be a new bounded lowercase local identity")
    if not callable(curator) or not callable(capture):
        raise ValueError("replay requires independent capture and curator callbacks")
    if getattr(study.backend, "success_capture", None) is not False:
        raise ValueError("Pandas replay requires independent success_capture=False")
    plan = study.plan
    if any(getattr(plan, name) != "low" for name in ("source_effort", "reader_effort", "writer_effort")):
        raise ValueError("all Pandas roles require minimum effort")
    if (plan.source_max_attempts != 2 or plan.source_timeout_seconds != 600
            or plan.reader_timeout_seconds != 600):
        raise ValueError("Pandas replay requires two 600-second source attempts and one 600-second target")
    if getattr(study.backend.profile, "profile_contract_id", None) != "pandas-offline-minimum-v1":
        raise ValueError("replay requires the offline minimum-effort gateway profile")
    stages = {"c0": f"stage2-pandas-{replay_id}-c0",
              "update": f"stage3-pandas-{replay_id}-update",
              "c1": f"stage4-pandas-{replay_id}-c1"}
    if any((study.output / stage).exists() for stage in stages.values()):
        raise FileExistsError("replay stage exists; use a new identity after recovery audit")
    directory = study.output / "replays" / replay_id
    directory.mkdir(parents=True, exist_ok=False)
    query, query_facts = query_loader(study.backend.scenario_store / SCENARIO)
    _create_json(directory / "public-query.json", query_facts)
    manifest = {"schema": "pandas-common-experience-replay/v1", "replay_id": replay_id,
                "tasks": {"seed": SOURCE, "common_update": UPDATE, "probe": PROBE},
                "stage_names": stages, "query_sha256": query_facts["query_sha256"],
                "upstream_revision": UPSTREAM, "probe_writes": False,
                "planned_probe_cells": {"c0": ["none", "fixed"], "c1": list(ARMS)},
                "common_update_memory": "none", "source_max_attempts": 2,
                "source_attempt_seconds": 600, "probe_candidates": 1, "probe_seconds": 600,
                "gateway_profile_sha256": study.backend.profile.profile_content_sha256,
                "limitations": list(LIMITATIONS)}
    _create_json(directory / "plan.json", manifest)
    implementation = _implementation_manifest()
    _create_json(directory / "implementation.json", implementation)
    _archive_implementation_sources(directory, implementation)
    events = []

    def event(name: str, **facts):
        payload = {"event": name, **facts}
        events.append(payload)
        _create_json(directory / "events" / f"{len(events):03}-{name}.json", payload)

    def finish(status: str, *, not_started: list[str], **facts):
        summary = {"schema": "pandas-replay-result/v1", "status": status,
                   "replay_id": replay_id, "not_started": not_started,
                   "events": events, "limitations": list(LIMITATIONS), **facts}
        _create_json(directory / "result.json", summary)
        return summary

    def snapshot(checkpoint: str, banks: dict[str, BankSnapshot]):
        for arm, bank in banks.items():
            _create_json(directory / "banks" / checkpoint / f"{arm}.json", bank.to_dict())

    def checkpoint(name: str, arms: tuple[str, ...], banks: dict[str, BankSnapshot]):
        rows = [_assignment(replay_id, name, arm) for arm in arms]
        frozen = {}
        for arm in arms:
            selected, audit = freeze_selection(banks[arm], query, lambda text: len(study.encode(text)))
            audit = {**audit, "query_sha256": query_facts["query_sha256"],
                     "bank_before_sha256": banks[arm].content_sha256,
                     "bank_after_sha256": banks[arm].content_sha256, "write_enabled": False}
            _create_json(directory / "retrieval" / name / f"{arm}.json", audit)
            frozen[arm] = (selected, audit)
        stage_notes = {"query_sha256": query_facts["query_sha256"], "checkpoint": name,
            "bank_hashes": {arm: banks[arm].content_sha256 for arm in arms},
            "selection_hashes": {arm: frozen[arm][1]["body_sha256"] for arm in arms},
            "selection_artifacts": {arm: str((directory / "retrieval" / name / f"{arm}.json").relative_to(study.output)) for arm in arms},
            "probe_write_enabled": False, "memory_timing": "task_start", "limitations": list(LIMITATIONS)}
        study.freeze_stage(stages[name], rows, notes=stage_notes)
        cells = []
        for row in rows:
            bank = banks[row["arm"]]
            before = bank.content_sha256
            selected, audit = frozen[row["arm"]]
            cell, returned_card = study.execute(stages[name], row, source=False,
                card=selected, body=None if selected is None else selected.body, bank_facts=audit)
            if returned_card is not None or bank.content_sha256 != before:
                raise RuntimeError("probe produced memory or modified its frozen bank")
            cells.append({"stage": cell["stage"], "cell_id": cell["cell_id"]})
        event(name + "_completed", cells=cells, query_sha256=query_facts["query_sha256"],
              bank_hashes_unchanged=True)

    try:
        sources = [cell for cell in study.cells if _safe_source(cell, SOURCE)
                   and (seed_source_stage is None or cell.get("stage") == seed_source_stage)]
        if not sources:
            event("seed_source_unavailable")
            return finish("stopped_no_safe_seed_source", not_started=["seed_writer", "c0", "common_update", "update_writer", "c1"])
        if len(sources) != 1:
            raise ValueError("multiple safe seed sources; specify one exact seed source stage")
        seed_source = sources[0]
        event("seed_source_selected", stage=seed_source["stage"], cell_id=seed_source["cell_id"])
        # Never pass Study.cells or a probe result into either writer callback.
        seed_cards = tuple(capture(study, dict(seed_source), writer_id=f"{replay_id}-seed", upstream_revision=UPSTREAM))
        if not seed_cards:
            event("seed_cards_empty")
            return finish("stopped_no_usable_seed", not_started=["c0", "common_update", "update_writer", "c1"])
        banks = {arm: initialize_bank(arm, seed_cards, lambda text: len(study.encode(text))) for arm in ARMS}
        snapshot("c0", banks)
        event("seed_admitted", source_card_hashes=[card.content_sha256 for card in seed_cards])
        checkpoint("c0", ("none", "fixed"), banks)
        update_row = {"cell_id": f"{replay_id}-common-update", "task_id": UPDATE,
            "scenario_id": SCENARIO, "dataset": "featurebench-pandas", "arm": "source",
            "family": "pandas-groupby", "repetition": 1, "checkpoint": "common_update"}
        study.freeze_stage(stages["update"], [update_row], notes={
            "purpose": "Single common source experience; no probe feedback or memory input",
            "memory": "none", "probe_feedback_forbidden": True, "limitations": list(LIMITATIONS)})
        update, _ = study.execute(stages["update"], update_row, source=True)
        if not _safe_source(update, UPDATE):
            event("common_update_not_safe", stage=stages["update"], cell_id=update_row["cell_id"])
            return finish("stopped_no_safe_update", not_started=["update_writer", "c1"])
        new_cards = tuple(capture(study, dict(update), writer_id=f"{replay_id}-update", upstream_revision=UPSTREAM))
        if not new_cards:
            event("update_cards_empty")
            return finish("stopped_no_usable_update", not_started=["c1"])
        curator_errors, curator_rejections = [], []
        def audited_curator(request):
            if curator_errors:
                raise RuntimeError("prior curator infrastructure failure forbids further writer calls")
            try:
                return curator(request)
            except ValueError as error:
                # The concrete runner uses ValueError for a completed but
                # inadmissible writer. The engine records rejection and retains
                # originals; this is not a fabricated valid KEEP judgment.
                curator_rejections.append(type(error).__name__)
                raise
            except Exception as error:
                curator_errors.append(type(error).__name__)
                raise
        next_banks = {arm: accumulate(bank, new_cards, event_id=f"{replay_id}-shared-update",
            token_count=lambda text: len(study.encode(text)), curator=audited_curator if arm == "maintained" else None)
            for arm, bank in banks.items()}
        snapshot("c1", next_banks)
        event("common_feed_applied", input_card_hashes=[card.content_sha256 for card in new_cards],
              bank_hashes={arm: bank.content_sha256 for arm, bank in next_banks.items()})
        if curator_rejections:
            event("curator_candidates_rejected", error_types=curator_rejections,
                  treatment="audited_rejection_keep_originals_not_valid_KEEP")
        if curator_errors:
            event("curator_execution_failed", error_types=curator_errors)
            return finish("stopped_curator_failed", not_started=["c1"])
        checkpoint("c1", ARMS, next_banks)
        return finish("completed", not_started=[], independent_probe_tasks=1,
                      probe_cells=6, common_source_tasks=2)
    except Exception as error:
        event("replay_interrupted", error_type=type(error).__name__)
        finish("interrupted", not_started=["remaining_steps_require_explicit_recovery"],
               error_type=type(error).__name__)
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--agent", choices=("codex", "claude-code"), default="codex")
    parser.add_argument("--replay-id", required=True)
    parser.add_argument("--seed-source-stage")
    args = parser.parse_args()
    # The concrete isolated curator runner is supplied by the writer runtime.
    # No implicit fallback is permitted if that integration is unavailable.
    from agent_memory_lab.experiment_orchestrator.pandas_probe_writer_run import run_curator
    study = Study(ROOT / "artifacts/pandas-memory-v1" / args.agent,
        source_seconds=600, reader_seconds=600, source_attempts=2, reader_effort="low",
        agent_id=args.agent, evaluation_seconds=180,
        solver_lock=ROOT / "artifacts/memory-probe-pandas-v1/environment/build-001/solver-image.lock.json",
        profile_transform=pandas_runtime_profile, success_capture=False)
    result = run_replay(study, replay_id=args.replay_id, seed_source_stage=args.seed_source_stage,
        curator=lambda request: run_curator(study, request,
            writer_id=f"{args.replay_id}-curator-{request.new_card.id}"))
    print(json.dumps(result, sort_keys=True), flush=True)


if __name__ == "__main__":
    main()
