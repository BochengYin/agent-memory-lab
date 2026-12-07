"""Run separately sealed stages of the five-stage diagnostic campaign.

Every cell owns a fresh Docker/session execution. Completed cell identities are
never rerun on resume; a changed design requires a new stage name and manifest.
"""
from __future__ import annotations

import argparse
from dataclasses import asdict, replace
import hashlib
import json
import os
from pathlib import Path
import random
import re
import time
import uuid

from agent_memory_lab.experiment_orchestrator.memory_probe_application import (
    _write_json, _implementation_manifest, _archive_implementation_sources,
)
from agent_memory_lab.experiment_orchestrator.memory_probe_bindings import project_probe_catalog
from agent_memory_lab.experiment_orchestrator.memory_probe_environment import (
    admit_probe_solver_image, DEFAULT_PROBE_SOLVER_LOCK,
)
from agent_memory_lab.experiment_orchestrator.memory_probe_memory import (
    MEMORY_SCHEMA, _read_json_file, read_memory_card, write_memory_card,
)
from agent_memory_lab.experiment_orchestrator.memory_probe_protocol import ProbePlan, ProbeEpisode, ProbeTask
from agent_memory_lab.experiment_orchestrator.memory_probe_runtime import ProductionProbeBackend
from agent_memory_lab.experiment_orchestrator.memory_probe_study import (
    BankEntry, canonical_hash, matched_token_texts, render_variant, select_bank, summarize_cells,
)
from agent_memory_lab.experiment_orchestrator.memory_probe_scenarios import load_probe_task, probe_task_content_sha256

ROOT = Path(__file__).resolve().parents[3]
SYNTHETIC_ID = "memory-probe-synthetic-v2"


def _read_study_card(root: Path, relative: str):
    """Dispatch by the strict persisted schema, without changing old v1 decoding."""
    from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import (
        MEMORY_SCHEMA_V2, read_transferable_memory_card,
    )
    schema = _read_json_file(root, relative).get("schema")
    if schema == MEMORY_SCHEMA_V2:
        return read_transferable_memory_card(root, relative)
    if schema != MEMORY_SCHEMA:
        raise ValueError("unknown study memory card schema")
    return read_memory_card(root, relative)


def _write_study_card(root: Path, relative: str, card):
    from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import (
        TransferableLessonMemory, write_transferable_memory_card,
    )
    if type(card) is TransferableLessonMemory:
        return write_transferable_memory_card(root, relative, card)
    return write_memory_card(root, relative, card)


def study_catalog(catalog, original_id, projection):
    if original_id != SYNTHETIC_ID:
        return project_probe_catalog(catalog, original_id, projection)
    # The synthetic test patch uses the unchanged SWE pytest runner. The image
    # contains pytest already; none of its project source enters the candidate.
    route = next(row for row in catalog.routes if row.scenario_id == "swe-context-sympy-10")
    route = replace(route, binding_id="probe-v2-synthetic-pytest",
                    scenario_id=projection.scenario_id,
                    repository_revisions=(projection.coding_tasks[0].repository_source.revision,))
    commitment = {"parent_catalog": catalog.content_sha256, "projection": probe_task_content_sha256(projection),
                  "image": route.image.image_content_id, "resources": asdict(route.resources)}
    return replace(catalog, catalog_id="probe-v2-synthetic-catalog",
                   content_sha256=canonical_hash(commitment), routes=(route,))


class Study:
    def __init__(self, output: Path, *, source_seconds=300, reader_seconds=180,
                 source_attempts=2, reader_effort="low", agent_id="codex", solver_lock=None,
                 evaluation_seconds=120, source_campaign=None, profile_transform=None,
                 success_capture: bool = True, native_client_id: str | None = None,
                 capture_format: str = "original-card-v1", capture_strategy: str | None = None):
        from agent_memory_lab.experiment_orchestrator.memory_probe_codex01591_memory import (
            CAPTURE_FORMATS, client_plan_matches,
        )
        if capture_format not in CAPTURE_FORMATS:
            raise ValueError("unsupported study capture format")
        if capture_strategy is not None:
            from agent_memory_lab.experiment_orchestrator.memory_probe_capture_strategy_router import validate_capture_strategy
            capture_strategy = validate_capture_strategy(capture_strategy, capture_format=capture_format)
            if (success_capture is not True or native_client_id != "codex01591-memory-v2"
                    or agent_id != "codex" or reader_effort != "medium"
                    or (source_seconds, reader_seconds, evaluation_seconds, source_attempts) != (900, 900, 120, 1)):
                raise ValueError("derived-law capture requires its source-only fixed900 native plan")
        if native_client_id is not None:
            from agent_memory_lab.experiment_orchestrator import memory_probe_claude_lessons as claude_lessons
            if native_client_id == claude_lessons.CLIENT_ID:
                if (not claude_lessons.client_plan_matches(native_client_id, reader_effort)
                        or agent_id != "claude-code" or success_capture is not False
                        or capture_format != "original-card-v1" or solver_lock is None
                        or hashlib.sha256(Path(solver_lock).read_bytes()).hexdigest() != claude_lessons.SOLVER_LOCK_SHA256
                        or (source_seconds, reader_seconds, evaluation_seconds, source_attempts) != (900, 900, 120, 2)):
                    raise ValueError("Claude lesson study requires exact reader-only plan and original solver lock")
            elif native_client_id == "codex01591-medium-sequence-v1":
                if (agent_id!="codex" or reader_effort!="medium" or type(success_capture) is not bool or capture_format!="transferable-lesson-v2" or capture_strategy is not None or solver_lock is None
                        or any(type(v) is not int for v in (source_seconds,reader_seconds,evaluation_seconds,source_attempts))
                        or (source_seconds,reader_seconds,evaluation_seconds,source_attempts)!=(900,900,180,1)):
                    raise ValueError("new MED sequence requires its exact plan and qualified explicit image binding")
            elif native_client_id == "codex01591-low-none-v1":
                from agent_memory_lab.experiment_orchestrator.memory_probe_codex01591_low import client_plan_matches as low_client_plan_matches
                if (not low_client_plan_matches(native_client_id, reader_effort) or agent_id != "codex" or success_capture is not False
                        or capture_format != "original-card-v1" or solver_lock is None
                        or any(type(v) is not int for v in (source_seconds, reader_seconds, evaluation_seconds, source_attempts))
                        or (source_seconds, reader_seconds, evaluation_seconds, source_attempts) != (900, 900, 120, 2)):
                    raise ValueError("LOW01591 study requires its own diagnostic-only NONE plan and explicit image lock")
            else:
                from agent_memory_lab.experiment_orchestrator.memory_probe_codex01591 import none_client_plan_matches
                memory_client = client_plan_matches(native_client_id, reader_effort)
                if (not memory_client and not none_client_plan_matches(native_client_id, reader_effort)
                        or agent_id != "codex" or type(success_capture) is not bool
                        or (not memory_client and (success_capture is not False or capture_format != "original-card-v1"))
                        or solver_lock is None):
                    raise ValueError("native client requires its exact NONE-only plan and explicit solver lock")
        self.capture_format = capture_format
        self.capture_strategy = capture_strategy
        self.output = output.resolve()
        self.output.mkdir(parents=True, exist_ok=True)
        self.source_campaign = Path(source_campaign).resolve() if source_campaign else self.output
        self.run_prefix = uuid.uuid4().hex[:10]
        self.started = time.monotonic()
        self.plan = ProbePlan("five-stage-probe-v2", (
            ProbeEpisode("budget", ProbeTask("budget", "source"), ProbeTask("budget", "target")),
        ), arms=("none", "matched"), source_effort="low", writer_effort="low",
            reader_effort=reader_effort, agent_id=agent_id,
            source_max_attempts=source_attempts, source_timeout_seconds=source_seconds,
            reader_timeout_seconds=reader_seconds, capture_timeout_seconds=90,
            evaluation_timeout_seconds=evaluation_seconds, total_wall_seconds=21600)
        if native_client_id == "codex01591-medium-sequence-v1":
            self.plan=replace(self.plan,source_effort="medium",reader_effort="medium",writer_effort="medium")
        pinned_lock = self.output / "solver-image.lock.json"
        if pinned_lock.exists() and solver_lock is not None and pinned_lock.read_bytes() != Path(solver_lock).read_bytes():
            raise ValueError("campaign solver image is already pinned; use a separate campaign for a new image")
        if not pinned_lock.exists():
            with pinned_lock.open("xb") as stream:
                stream.write(Path(solver_lock or DEFAULT_PROBE_SOLVER_LOCK).read_bytes())
        if native_client_id == "codex01591-medium-sequence-v1":
            from agent_memory_lab.execution.container_image_admission import inspect_and_admit_container_image
            from tools.rsi_memory_study.codex_multirepo_images import codex_sequence_image_admission_request
            image=inspect_and_admit_container_image(codex_sequence_image_admission_request(pinned_lock),docker_client_root=self.output/("admission-"+self.run_prefix))
        elif native_client_id in (None, "claude2185-lessons-v1"):
            image = admit_probe_solver_image(self.output / ("admission-" + self.run_prefix), lock_path=pinned_lock)
        else:
            from agent_memory_lab.execution.container_image_admission import inspect_and_admit_container_image
            from tools.rsi_memory_study.codex01591_image import codex01591_image_admission_request
            image = inspect_and_admit_container_image(codex01591_image_admission_request(pinned_lock),
                docker_client_root=self.output / ("admission-" + self.run_prefix))
        self.backend = ProductionProbeBackend(self.plan, solver_image=image, catalog_builder=study_catalog,
            allow_claude_probe=agent_id == "claude-code", evaluation_cap_seconds=max(180, evaluation_seconds),
            profile_transform=profile_transform, success_capture=success_capture, native_client_id=native_client_id,
            **({"capture_strategy": capture_strategy} if capture_strategy is not None else {}),
            **({"capture_format": capture_format} if capture_format != "original-card-v1" else {}))
        self.image_id = image.image_content_id
        import tiktoken
        if tiktoken.__version__ != "0.9.0":
            raise ValueError("declared tokenizer package version differs")
        configured_cache = os.environ.get("TIKTOKEN_CACHE_DIR")
        default_cache = ROOT / "artifacts/memory-probe-v2/tokenizer/encoding-cache"
        self.tokenizer_cache_dir = default_cache if configured_cache is None else Path(configured_cache)
        if configured_cache is None:
            os.environ["TIKTOKEN_CACHE_DIR"] = str(default_cache)
        try:
            self.encoding = tiktoken.get_encoding("o200k_base")
        finally:
            if configured_cache is None:
                os.environ.pop("TIKTOKEN_CACHE_DIR", None)
        self.encode = lambda text: self.encoding.encode(text, disallowed_special=())
        self.cells = json.loads((self.output / "cells.json").read_text()) if (self.output / "cells.json").exists() else []

    def freeze_stage(self, stage: str, assignments: list[dict], *, notes: dict | None = None) -> Path:
        if not re.fullmatch(r"stage[1-5][a-z0-9-]{1,90}", stage):
            raise ValueError("stage must be a bounded local stage identifier")
        directory = self.output / stage
        task_commitments = {}
        for row in assignments:
            key = row["scenario_id"] + "/" + row["task_id"]
            if key not in task_commitments:
                task = getattr(self.backend, "scenario_loader", load_probe_task)(
                    self.backend.scenario_store / row["scenario_id"], row["task_id"])
                catalog = getattr(self.backend, "catalog_builder", study_catalog)(
                    self.backend.spec.evaluator.catalog, row["scenario_id"], task)
                task_commitments[key] = {"projection_sha256": probe_task_content_sha256(task),
                                         "catalog_sha256": catalog.content_sha256}
        token_lock = json.loads((ROOT / "artifacts/memory-probe-v2/tokenizer/tokenizer.lock.json").read_text())
        for item in token_lock["cache_files"]:
            content = (self.tokenizer_cache_dir / item["filename"]).read_bytes()
            if hashlib.sha256(content).hexdigest() != item["sha256"]:
                raise ValueError("tokenizer data changed")
        config = {"schema": "memory-probe-v2.stage/v1", "stage": stage,
                  "assignments": assignments, "budget": asdict(self.plan),
                  "image": self.image_id, "notes": notes or {},
                  "task_commitments": task_commitments,
                  "base_gateway_profile_sha256": self.backend.profile.profile_content_sha256,
                  "success_capture": getattr(self.backend, "success_capture", True),
                  "model_runtime": asdict(self.backend.profile.model_runtime),
                  "tokenizer_lock": token_lock,
                  "tokenizer": "tiktoken-0.9.0/o200k_base-proxy-not-provider-billing"}
        capture_format = getattr(self, "capture_format", "original-card-v1")
        if capture_format != "original-card-v1":
            config["capture_format"] = capture_format
        if getattr(self, "capture_strategy", None) is not None:
            config["capture_strategy"] = self.capture_strategy
        document = {"config": config, "sha256": canonical_hash(config)}
        if directory.exists():
            if canonical_hash(json.loads((directory / "plan.json").read_text())) != canonical_hash(document):
                raise ValueError("stage is already sealed with different assignments or runtime")
            current = _implementation_manifest()
            original = json.loads((directory / "implementation.json").read_text())
            if current != original:
                raise ValueError("implementation changed; use a new stage identity")
        else:
            directory.mkdir()
            _write_json(directory / "plan.json", document)
            implementation = _implementation_manifest()
            _write_json(directory / "implementation.json", implementation)
            _archive_implementation_sources(directory, implementation)
        return directory

    def persist(self):
        _write_json(self.output / "cells.json", self.cells)
        complete = list(self.cells)
        assigned = {(row["stage"], row["cell_id"]) for row in complete}
        for path in sorted(self.output.glob("stage*/plan.json")):
            config = json.loads(path.read_text())["config"]
            for row in config["assignments"]:
                if (config["stage"], row["cell_id"]) not in assigned:
                    complete.append({**row, "stage": config["stage"], "status": "not_started",
                                     "target_pass": None, "regression_pass": None, "elapsed_seconds": 0})
        _write_json(self.output / "report.json", summarize_cells(complete))

    def execute(self, stage: str, row: dict, *, card=None, body=None, delivery=None,
                source: bool = False, allow_source_memory=False, bank_facts=None):
        cell_id = row["cell_id"]
        existing = next((item for item in self.cells if item["stage"] == stage and item["cell_id"] == cell_id), None)
        if existing is not None:
            if existing.get("status") == "running":
                raise ValueError("interrupted cell requires cleanup audit and a new stage identity")
            if (existing.get("status") == "infrastructure_failed"
                    or (existing.get("run_id") and existing.get("cleanup_proven") is not True)):
                raise ValueError("failed cell requires cleanup audit and a new stage identity")
            return existing, (_read_study_card(self.output, existing["memory_file"])
                              if existing.get("memory_file") else None)
        if time.monotonic() - self.started + 1200 > self.plan.total_wall_seconds:
            raise RuntimeError("campaign process wall budget exhausted before task reservation")
        directory = self.output / stage
        stage_plan = json.loads((directory / "plan.json").read_text())["config"]["assignments"]
        if row not in stage_plan:
            raise ValueError("cell not in sealed stage assignment list")
        run_id = "mp2-" + self.run_prefix + "-" + hashlib.sha256((stage + cell_id).encode()).hexdigest()[:12]
        result = {**row, "stage": stage, "status": "running", "target_pass": None,
                  "regression_pass": None, "source": source, "run_id": run_id,
                  "memory_content_sha256": hashlib.sha256(body.encode()).hexdigest() if body else None,
                  "memory_proxy_tokens": len(self.encode(body)) if body else 0,
                  "bank": bank_facts}
        self.cells.append(result)
        self.persist()
        started = time.monotonic()
        outcome = self.backend.execute(task=ProbeTask(row["scenario_id"], row["task_id"]),
            run_id=run_id, source=source, memory=card, memory_text=body,
            work_root=directory / "work" / cell_id, delivery=delivery,
            allow_source_memory=allow_source_memory)
        result.update(status=outcome.status, target_pass=outcome.target_pass,
                      regression_pass=outcome.regression_pass, exposed=outcome.exposed,
                      failure_reason=outcome.failure_reason,
                      elapsed_seconds=time.monotonic() - started,
                      cleanup_proven=(outcome.diagnostics or {}).get("cleanup_proven", False))
        if outcome.card:
            if not source:
                raise RuntimeError("read-only target or checkpoint returned a new memory")
            relative = f"{stage}/memories/{cell_id}.json"
            _write_study_card(self.output, relative, outcome.card)
            result["memory_file"] = relative
        self.persist()
        print(json.dumps({"cell_complete": cell_id, "stage": stage,
                          "status": outcome.status, "target": outcome.target_pass,
                          "regression": outcome.regression_pass}, sort_keys=True), flush=True)
        if outcome.status == "infrastructure_failed" or not result["cleanup_proven"]:
            raise RuntimeError("cell infrastructure failed; do not silently continue expansion")
        return result, outcome.card

    def missing(self, stage, row, reason="source_unavailable"):
        if not any(item["stage"] == stage and item["cell_id"] == row["cell_id"] for item in self.cells):
            self.cells.append({**row, "stage": stage, "status": reason,
                               "target_pass": None, "regression_pass": None,
                               "elapsed_seconds": 0, "exposed": False})
            self.persist()

    def source_bank(self, dataset: str):
        result = {}
        root = getattr(self, "source_campaign", self.output)
        cells = self.cells if root == self.output else json.loads((root / "cells.json").read_text())
        for row in cells:
            if row["dataset"] == dataset and row.get("memory_file") and row["stage"].startswith("stage1"):
                result[(row["scenario_id"], row["task_id"])] = _read_study_card(root, row["memory_file"])
        return result


def real_sources(study: Study, stage="stage1-real-sources"):
    families = json.loads((ROOT / "experiment_plans/memory-probe-v1/pilot.json").read_text())["families"]
    rows = [dict(cell_id="source-" + family["family_id"], task_id=family["source_task_id"],
                 scenario_id=family["scenario_id"], dataset="swe-context", arm="source",
                 family=family["family_id"], repetition=1) for family in families]
    study.freeze_stage(stage, rows, notes={"source_cost_counted": True,
        "selection": "Four preselected families; no target results used to select source cards."})
    for row in rows:
        study.execute(stage, row, source=True)


def real_screen(study: Study, stage="stage2-real-screen"):
    families = json.loads((ROOT / "experiment_plans/memory-probe-v1/pilot.json").read_text())["families"]
    bank = study.source_bank("swe-context")
    body_keys = sorted(bank)
    body_values = matched_token_texts([render_variant(bank[key], "scoped") for key in body_keys],
                                      study.encode) if body_keys else []
    bodies_by_id = {bank[key].memory_id: body for key, body in zip(body_keys, body_values)}
    rows = []
    for family in families:
        for arm in ("none", "matched", "mismatched"):
            rows.append(dict(cell_id=family["family_id"] + "-" + arm,
                task_id=family["related_target_task_id"], scenario_id=family["scenario_id"],
                dataset="swe-context", arm=arm, family=family["family_id"], repetition=1,
                source_task_id=family["source_task_id"]))
    random.Random(731).shuffle(rows)
    study.freeze_stage(stage, rows, notes={"historical_chronology": "unverified",
        "scope": "Real task diagnostic only; counterexamples measured in separate synthetic dataset.",
        "frozen_bank": {"/".join(key): card.content_sha256 for key, card in bank.items()}})
    for row in rows:
        own = bank.get((row["scenario_id"], row["source_task_id"]))
        other = next((bank.get((item["scenario_id"], item["source_task_id"])) for item in families
                      if item["scenario_id"] != row["scenario_id"]
                      and (item["scenario_id"], item["source_task_id"]) in bank), None)
        selected = own if row["arm"] == "matched" else other if row["arm"] == "mismatched" else None
        if row["arm"] != "none" and selected is None:
            study.missing(stage, row)
            continue
        card = body = None
        if row["arm"] != "none":
            card, body = selected, bodies_by_id[selected.memory_id]
        study.execute(stage, row, card=card, body=body)


def synthetic_inventory():
    return json.loads((ROOT / "benchmarks/coding_agent_memory_continuity/repository_scenarios"
                       / SYNTHETIC_ID / "inventory.json").read_text())["tasks"]


def synthetic_row(task, arm, repetition=1, **extra):
    return dict(cell_id=f"{task['task_id']}-{arm}-r{repetition}", task_id=task["task_id"],
                scenario_id=SYNTHETIC_ID, dataset="synthetic", arm=arm, repetition=repetition,
                family=task["family"], relation=task["role"], scope=task["scope"], **extra)


def synthetic_sources(study: Study, stage="stage1-synthetic-sources"):
    tasks = [task for task in synthetic_inventory() if task["role"] == "source"]
    rows = [synthetic_row(task, "source") for task in tasks]
    study.freeze_stage(stage, rows, notes={"purpose": "Complete verified source/capture/new-session path",
                                         "dataset": "Authored diagnostics, not SWE benchmark results."})
    for row in rows:
        study.execute(stage, row, source=True)


def synthetic_cards(study):
    bank = study.source_bank("synthetic")
    return {task["family"]: bank[(SYNTHETIC_ID, task["task_id"])] for task in synthetic_inventory()
            if task["role"] == "source" and (SYNTHETIC_ID, task["task_id"]) in bank}


def synthetic_path(study: Study, stage="stage1-complete-path"):
    bank = synthetic_cards(study)
    tasks = [task for task in synthetic_inventory() if task["role"] == "related"]
    rows = [synthetic_row(task, "matched") for task in tasks]
    study.freeze_stage(stage, rows, notes={"frozen_bank": {key: card.content_sha256 for key, card in bank.items()},
        "gate": "Saved source memory, fresh target session, exposure, separate tests, proven cleanup."})
    for row in rows:
        card = bank.get(row["family"])
        if card is None:
            study.missing(stage, row)
        else:
            study.execute(stage, row, card=card, body=render_variant(card, "scoped"))


def synthetic_screen(study: Study, stage="stage2-synthetic-screen"):
    tasks = [task for task in synthetic_inventory() if task["role"] in ("related", "unrelated", "counterexample")]
    bank = synthetic_cards(study)
    rows = [synthetic_row(task, arm) for task in tasks for arm in ("none", "matched", "mismatched")]
    random.Random(732).shuffle(rows)
    study.freeze_stage(stage, rows, notes={"frozen_bank": {key: card.content_sha256 for key, card in bank.items()},
        "oracle": "matched injects on related tasks only; abstains on unrelated and conflicting preconditions",
        "mismatch": "same-family inapplicable card on counterexample/unrelated; other-family card on related"})
    for row in rows:
        card = body = None
        if row["arm"] != "none" and not (row["arm"] == "matched" and row["relation"] != "related"):
            own = bank.get(row["family"])
            other = bank.get("render" if row["family"] == "numeric" else "numeric")
            if own is None or other is None:
                study.missing(stage, row)
                continue
            texts = matched_token_texts([render_variant(own, "scoped"), render_variant(other, "scoped")], study.encode)
            mismatch_other = row["arm"] == "mismatched" and row["relation"] == "related"
            card, body = (other, texts[1]) if mismatch_other else (own, texts[0])
        study.execute(stage, row, card=card, body=body)


def timing_study(study: Study, stage="stage3-timing", *, repetitions=2):
    from agent_memory_lab.experiment_orchestrator.memory_probe_timing import (
        ProbeTimingSpec, ProbeTimingDelivery, ProbeReadTiming,
    )
    tasks = [task for task in synthetic_inventory() if task["role"] == "related"]
    arms = ("none", "task_start", "before_public_check", "after_public_check_failure")
    bank = synthetic_cards(study)
    rows = [synthetic_row(task, arm, repetition) for repetition in range(1, repetitions + 1)
            for task in tasks for arm in arms]
    random.Random(733).shuffle(rows)
    study.freeze_stage(stage, rows, notes={"frozen_bank": {key: card.content_sha256 for key, card in bank.items()},
        "constant": "Identical card, Responses user-message channel, public-check instructions and task budget.",
        "trigger": "Designated public-check barrier or its real failure; not arbitrary code operations.",
        "denominator": "All assigned cells retained, including untriggered failures."})
    for row in rows:
        card = bank.get(row["family"]) if row["arm"] != "none" else None
        if row["arm"] != "none" and card is None:
            study.missing(stage, row)
            continue
        body = render_variant(card, "scoped") if card else None
        timing = ProbeReadTiming("task_start" if row["arm"] == "none" else row["arm"])
        delivery = ProbeTimingDelivery(ProbeTimingSpec(timing, row["task_id"], body))
        study.execute(stage, row, card=card, body=body, delivery=delivery)


def selector_study(study: Study, stage="stage3-selectors"):
    inventory = synthetic_inventory()
    tasks = [task for task in inventory if task["role"] in ("related", "unrelated", "counterexample")]
    scopes = {task["task_id"]: task["scope"] for task in inventory}
    bank = synthetic_cards(study)
    rows = [synthetic_row(task, arm) for task in tasks for arm in ("none", "scope_metadata", "lexical")]
    random.Random(734).shuffle(rows)
    study.freeze_stage(stage, rows, notes={"timing": "task_start", "max_items": 1,
        "scope_metadata": "Uses explicit public family/version, not a learned retriever.",
        "lexical": "Token Jaccard on public issue text and frozen memory; positive overlap required.",
        "frozen_bank": {key: card.content_sha256 for key, card in bank.items()}})
    for row in rows:
        card = None
        scores = {}
        if row["arm"] == "scope_metadata":
            card = next((value for value in bank.values()
                         if scopes[value.source_task_id] == row["scope"]), None)
        elif row["arm"] == "lexical":
            spec = (ROOT / "benchmarks/coding_agent_memory_continuity/repository_scenarios"
                    / SYNTHETIC_ID / "public/coding_tasks" / (row["task_id"] + ".md")).read_text()
            words = lambda text: set(re.findall(r"[a-z][a-z0-9_]{2,}", text.lower()))
            query = words(spec)
            for family, value in bank.items():
                tokens = words(render_variant(value, "scoped"))
                scores[family] = len(query & tokens) / max(1, len(query | tokens))
            if scores and max(scores.values()) > 0:
                card = bank[max(sorted(scores), key=lambda key: scores[key])]
        body = render_variant(card, "scoped") if card else None
        result, _ = study.execute(stage, row, card=card, body=body,
                                 bank_facts={"selector_scores": scores,
                                             "selected_id": card.memory_id if card else None,
                                             "abstained": card is None})


def writer_source_experience(study: Study, card):
    from agent_memory_lab.experiment_orchestrator.memory_probe_writer_evidence import build_writer_source_evidence
    root = getattr(study, "source_campaign", study.output)
    cells = study.cells if root == study.output else json.loads((root / "cells.json").read_text())
    matches = [row for row in cells if row.get("memory_file") and row.get("source")
               and row.get("task_id") == card.source_task_id
               and read_memory_card(root, row["memory_file"]).content_sha256 == card.content_sha256]
    if len(matches) != 1:
        raise ValueError("writer requires one exact source experience")
    return build_writer_source_evidence(root, matches[0])


def writer_generation(study: Study):
    from agent_memory_lab.experiment_orchestrator.memory_probe_writer import run_writer_variants, source_evidence_bytes
    bank = synthetic_cards(study)
    for family, card in bank.items():
        directory = study.output / "stage4-writers" / family
        evidence = writer_source_experience(study, card)
        evidence_hash = hashlib.sha256(source_evidence_bytes(card, evidence)).hexdigest()
        if directory.exists():
            report = json.loads((directory / "writer-report.json").read_text())
            if (not report.get("complete") or report["source_memory_sha256"] != card.content_sha256
                    or report.get("source_evidence_sha256") != evidence_hash):
                raise ValueError("writer generation incomplete or source changed; preserve and use new generation ID")
            continue
        report = run_writer_variants(study.backend, card, directory, encode=study.encode,
                                     token_ceiling=640, source_evidence=evidence)
        if not report.get("complete"):
            raise RuntimeError("writer output validation failed; keep missing variants out of method claims")


def writing_study(study: Study, stage="stage4-model-written", *, repetitions=2):
    from agent_memory_lab.experiment_orchestrator.memory_probe_writer import source_evidence_bytes
    tasks = [task for task in synthetic_inventory() if task["role"] in ("related", "counterexample")]
    bank = synthetic_cards(study)
    variants = ("summary", "contrast", "scoped")
    natural = {}
    evidence_hashes = {}
    for family, card in bank.items():
        directory = study.output / "stage4-writers" / family
        report = json.loads((directory / "writer-report.json").read_text())
        evidence = writer_source_experience(study, card)
        evidence_hashes[family] = hashlib.sha256(source_evidence_bytes(card, evidence)).hexdigest()
        if (not report.get("complete") or report["source_memory_sha256"] != card.content_sha256
                or report.get("source_evidence_sha256") != evidence_hashes[family]):
            raise ValueError("all writer outputs must bind the exact verified source experience")
        natural[family] = {}
        for row in report["variants"]:
            body = (directory / row["output_file"]).read_text()
            if hashlib.sha256(body.encode()).hexdigest() != row["observation"]["body_sha256"]:
                raise ValueError("writer body changed after capture")
            natural[family][row["variant"]] = body
    texts = {family: dict(zip(variants, matched_token_texts(
        [group[variant] for variant in variants], study.encode))) for family, group in natural.items()}
    rows = [synthetic_row(task, arm, repetition) for repetition in range(1, repetitions + 1)
            for task in tasks for arm in ("none", *variants)]
    random.Random(735).shuffle(rows)
    study.freeze_stage(stage, rows, notes={"frozen_bank": {key: card.content_sha256 for key, card in bank.items()},
        "source_evidence_sha256": evidence_hashes,
        "evidence": "Independent low-effort writers see the same frozen source issue, candidate diffs and authoritative source verdicts.",
        "interpretation": "Extraction from shared verified candidate history; no original card prose, raw internal trajectory unavailable.",
        "lengths": {family: {variant: {"natural_proxy_tokens": len(study.encode(natural[family][variant])),
                                       "matched_proxy_tokens": len(study.encode(text)),
                                       "body_sha256": hashlib.sha256(text.encode()).hexdigest()}
                             for variant, text in group.items()} for family, group in texts.items()}})
    for row in rows:
        card = bank.get(row["family"]) if row["arm"] != "none" else None
        if row["arm"] != "none" and card is None:
            study.missing(stage, row)
            continue
        body = texts[row["family"]][row["arm"]] if card else None
        study.execute(stage, row, card=card, body=body)


def real_writing_study(study: Study, stage="stage4-real-model-written"):
    """A preselected real source/target check alongside the synthetic controls."""
    from agent_memory_lab.experiment_orchestrator.memory_probe_writer import run_writer_variants, WRITER_VARIANTS, source_evidence_bytes
    key = ("swe-context-sympy-10", "exp-19487")
    card = study.source_bank("swe-context").get(key)
    rows = [dict(cell_id="sympy-sign-" + arm, scenario_id=key[0], task_id="rel-19484",
                 dataset="swe-context", arm=arm, repetition=1) for arm in ("none", *WRITER_VARIANTS)]
    random.Random(738).shuffle(rows)
    directory = study.output / "stage4-real-writers" / "sympy-sign"
    bodies = {}
    if card is not None:
        evidence = writer_source_experience(study, card)
        evidence_hash = hashlib.sha256(source_evidence_bytes(card, evidence)).hexdigest()
        if directory.exists():
            report = json.loads((directory / "writer-report.json").read_text())
            if (not report.get("complete") or report["source_memory_sha256"] != card.content_sha256
                    or report.get("source_evidence_sha256") != evidence_hash):
                raise ValueError("real writer output incomplete or source changed")
        else:
            report = run_writer_variants(study.backend, card, directory, encode=study.encode,
                                         token_ceiling=640, source_evidence=evidence)
        if not report.get("complete"):
            raise RuntimeError("real writer output validation failed")
        for variant in report["variants"]:
            body = (directory / variant["output_file"]).read_text()
            if hashlib.sha256(body.encode()).hexdigest() != variant["observation"]["body_sha256"]:
                raise ValueError("real writer body changed")
            bodies[variant["variant"]] = body
        padded = matched_token_texts([bodies[name] for name in WRITER_VARIANTS], study.encode)
        bodies = dict(zip(WRITER_VARIANTS, padded))
    study.freeze_stage(stage, rows, notes={"source_memory_sha256": card.content_sha256 if card else None,
        "source_evidence_sha256": evidence_hash if card else None,
        "preselected_family": "sympy-sign-simplification; no target outcome used to select this family",
        "source_record_scope": "Same frozen source issue, candidate production-code diffs and source verdicts; no raw private trajectory",
        "injected_bodies": {name: {"sha256": hashlib.sha256(body.encode()).hexdigest(),
                                   "proxy_tokens": len(study.encode(body))} for name, body in bodies.items()}})
    for row in rows:
        if row["arm"] != "none" and card is None:
            study.missing(stage, row)
            continue
        study.execute(stage, row, card=card if row["arm"] != "none" else None,
                      body=bodies.get(row["arm"]))


def accumulation_study(study: Study, stage="stage5-accumulation"):
    tasks = {task["task_id"]: task for task in synthetic_inventory()}
    bank = synthetic_cards(study)
    initial = [BankEntry(card, family, tasks[card.source_task_id]["scope"], 0) for family, card in bank.items()]
    # Version reversals and explicit revisits are declared, not counted as new
    # independent transfer tasks. Retention probes never write to any bank.
    sequence = ["numeric-related-v1", "render-related-python-v1", "numeric-unrelated", "render-unrelated",
                "numeric-counter-v2", "render-counter-sql-v2", "numeric-related-v2", "render-related-sql-v2",
                "numeric-unrelated", "render-unrelated", "numeric-related-v1", "render-related-python-v1"]
    probes = ["numeric-columns-v1", "render-options-python-v1"]
    policies = ("none", "fixed", "append", "scoped")
    rows = []
    for position in range(0, len(sequence) + 1):
        if position:
            order = list(policies)
            random.Random(736 + position).shuffle(order)
            for policy in order:
                row = synthetic_row(tasks[sequence[position - 1]], policy, position=position, checkpoint=False)
                row["cell_id"] = f"p{position:02d}-" + row["cell_id"]
                rows.append(row)
        if position in (0, 4, 8, 12):
            for probe in probes:
                for policy in policies:
                    row = synthetic_row(tasks[probe], policy, position=position, checkpoint=True)
                    row["cell_id"] = f"checkpoint{position:02d}-" + row["cell_id"]
                    rows.append(row)
    study.freeze_stage(stage, rows, notes={"sequence": sequence, "checkpoints": [0, 4, 8, 12],
        "frozen_initial_bank": [entry.card.content_sha256 for entry in initial],
        "policies": "none/fixed controls plus append/scoped online writers; newest-fit 2048 proxy-token budget.",
        "effective_sequence_budget": {"attempts": 1, "effort": study.plan.reader_effort,
                                      "solver_seconds": study.plan.reader_timeout_seconds,
                                      "capture_seconds": study.plan.capture_timeout_seconds},
        "scope": "12-position longitudinal diagnostic, 8 distinct training tasks and 2 read-only retention probes; not long-term safety proof.",
        "source_budget": "All sequence tasks one candidate; successful append/scoped cells capture after evaluation."})
    banks = {policy: [] if policy == "none" else list(initial) for policy in policies}
    for row in rows:
        policy = row["arm"]
        bank_before = canonical_hash([asdict(entry) for entry in banks[policy]])
        selected, body, facts = select_bank(banks[policy], policy=policy, family=row["family"],
                                            version=row["scope"], encode=study.encode)
        capture = policy in ("append", "scoped") and not row["checkpoint"]
        # Capture-enabled positions keep exactly the reader's one-attempt budget.
        original = study.backend.plan
        study.backend.plan = replace(original, source_max_attempts=1,
            source_timeout_seconds=original.reader_timeout_seconds, source_effort=original.reader_effort)
        try:
            result, new_card = study.execute(stage, row,
                card=selected[0].card if selected else None, body=body or None,
                source=capture, allow_source_memory=True, bank_facts=facts)
        finally:
            study.backend.plan = original
        if new_card:
            banks[policy].append(BankEntry(new_card, row["family"], row["scope"], row["position"]))
        bank_after = canonical_hash([asdict(entry) for entry in banks[policy]])
        if row["checkpoint"] and bank_before != bank_after:
            raise RuntimeError("retention checkpoint changed the bank")
        result["bank_before_sha256"] = bank_before
        result["bank_after_sha256"] = bank_after
        study.persist()
        _write_json(study.output / stage / "banks.json", {
            name: [{"memory_id": entry.card.memory_id, "sha256": entry.card.content_sha256,
                    "family": entry.family, "scope": entry.version, "position": entry.position}
                   for entry in entries] for name, entries in banks.items()})


def extension_study(study: Study):
    """A paired, separately named effort/provider confirmation of four tasks."""
    stage = f"stage5-extension-{study.plan.agent_id}-{study.plan.reader_effort}"
    bank = synthetic_cards(study)
    tasks = [task for task in synthetic_inventory() if task["role"] in ("related", "counterexample")]
    rows = [synthetic_row(task, arm) for task in tasks for arm in ("none", "matched")]
    random.Random(737).shuffle(rows)
    study.freeze_stage(stage, rows, notes={"frozen_bank": {key: card.content_sha256 for key, card in bank.items()},
        "memory": "Same-family scoped card provided even for explicitly conflicting preconditions.",
        "scope": "Small external setting confirmation; provider effort values are not equivalent.",
        "requested_cli_effort": study.plan.reader_effort,
        "actual_provider_parameters": "Recorded per phase in telemetry; never inferred from CLI flag."})
    for row in rows:
        card = bank.get(row["family"]) if row["arm"] == "matched" else None
        if row["arm"] == "matched" and card is None:
            study.missing(stage, row)
            continue
        study.execute(stage, row, card=card, body=render_variant(card, "scoped") if card else None)


def slow_study(study: Study):
    stage = "stage5-slow-django"
    # A deliberately mismatched source card tests interference, not useful
    # same-repository transfer. The original long-running selectors are intact.
    card = study.source_bank("swe-context").get(("swe-context-sympy-10", "exp-19487"))
    if card is None:
        card = synthetic_cards(study).get("numeric")
    rows = [dict(cell_id="django-exp14017-" + arm, scenario_id="swe-context-django-16",
                 task_id="exp-14017", arm=arm, dataset="swe-context-slow", repetition=1)
            for arm in ("none", "mismatched")]
    study.freeze_stage(stage, rows, notes={"memory": "Deliberately mismatched validated cross-repository source card",
        "memory_sha256": card.content_sha256 if card else None,
        "complete_original_selectors": True, "historical_evaluation_median_seconds": 328.5,
        "scope": "Slow-evaluator interference check, not a positive-transfer experiment."})
    for row in rows:
        if row["arm"] != "none" and card is None:
            study.missing(stage, row)
            continue
        selected = card if row["arm"] != "none" else None
        study.execute(stage, row, card=selected, body=render_variant(selected, "scoped") if selected else None)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    stages = {"real-sources": real_sources, "real-screen": real_screen,
              "synthetic-sources": synthetic_sources, "synthetic-path": synthetic_path,
              "synthetic-screen": synthetic_screen,
              "timing": timing_study, "selectors": selector_study,
              "writers": writer_generation, "writing": writing_study, "accumulation": accumulation_study,
              "real-writing": real_writing_study, "extension": extension_study, "slow": slow_study}
    parser.add_argument("--stage", choices=tuple(stages), required=True)
    parser.add_argument("--source-seconds", type=int, default=300)
    parser.add_argument("--reader-seconds", type=int, default=180)
    parser.add_argument("--solver-lock", type=Path)
    parser.add_argument("--agent-id", choices=("codex", "claude-code"), default="codex")
    parser.add_argument("--reader-effort", choices=("low", "medium"), default="low")
    parser.add_argument("--evaluation-seconds", type=int, default=120)
    parser.add_argument("--source-campaign", type=Path)
    parser.add_argument("--stage-name", help="new identity for an explicitly retained diagnostic retry")
    args = parser.parse_args()
    study = Study(args.output, source_seconds=args.source_seconds, reader_seconds=args.reader_seconds,
                  solver_lock=args.solver_lock, reader_effort=args.reader_effort,
                  agent_id=args.agent_id, evaluation_seconds=args.evaluation_seconds,
                  source_campaign=args.source_campaign)
    if args.stage_name:
        import inspect
        if "stage" not in inspect.signature(stages[args.stage]).parameters:
            raise ValueError("this stage uses its own immutable output identities")
        stages[args.stage](study, stage=args.stage_name)
    else:
        stages[args.stage](study)


if __name__ == "__main__":
    main()
