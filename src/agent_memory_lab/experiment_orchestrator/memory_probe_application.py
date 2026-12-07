"""Budgeted, restart-explicit diagnostic memory experiments.

Sources are executed once and frozen before target execution. Every target cell
gets a fresh session and repository. Only the source is permitted to capture.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Protocol

from agent_memory_lab.experiment_orchestrator.memory_probe_memory import (
    SourceValidatedMemory, render_memory_prompt, write_memory_card,
)
from agent_memory_lab.experiment_orchestrator.memory_probe_protocol import (
    ProbePlan, ProbeTask, ProbeCellResult, build_probe_report, build_probe_schedule,
    dump_probe_plan, load_probe_plan, seal_probe_plan,
)


@dataclass(frozen=True)
class ProbeExecution:
    status: str
    target_pass: bool | None = None
    regression_pass: bool | None = None
    card: SourceValidatedMemory | None = None
    exposed: bool = False
    failure_reason: str | None = None
    diagnostics: dict | None = None


class ProbeBackend(Protocol):
    def execute(self, *, task: ProbeTask, run_id: str, source: bool,
                memory: SourceValidatedMemory | None, memory_text: str | None,
                work_root: Path) -> ProbeExecution: ...


def _write_json(path: Path, value: object) -> None:
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2,
                         allow_nan=False) + "\n"
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(encoded)
    temporary.replace(path)


def _task_key(task: ProbeTask) -> str:
    return hashlib.sha256(f"{task.scenario_id}/{task.coding_task_id}".encode()).hexdigest()[:16]


def _implementation_manifest() -> dict:
    """Identify selected local module bytes for the run-owned source archive."""
    package_root = Path(__file__).resolve().parents[1]
    files = set((package_root / "experiment_orchestrator").glob("memory_probe*.py"))
    files.update((package_root / "experiment_orchestrator").glob("pandas_*.py"))
    files.update(package_root / relative for relative in (
        "execution/learning_production_source.py",
        "execution/public_checker_challenges.py",
        "execution/test_first_host_witness.py",
        "implementations/execution/docker.py",
        "implementations/execution/production_docker.py",
        "models/learning_production.py",
        "implementations/agents/codex/learning_declared_gateway.py",
        "implementations/agents/claude_code/learning_declared_gateway.py",
    ))
    return {
        "schema_version": "memory-probe-local-implementation-v1",
        "scope": "Selected local Python modules; not canonical learning-v1 admission.",
        "source_archive": "implementation-source",
        "files": {
            path.relative_to(package_root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(files)
        },
    }


def _archive_implementation_sources(output_dir: Path, manifest: dict) -> None:
    """Copy exactly the declared module bytes and verify their committed hashes."""
    package_root = Path(__file__).resolve().parents[1]
    archive_root = output_dir / "implementation-source"
    for relative, expected_digest in manifest["files"].items():
        source = package_root / relative
        content = source.read_bytes()
        if hashlib.sha256(content).hexdigest() != expected_digest:
            raise ValueError("local implementation changed before source archival")
        destination = archive_root / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        with destination.open("xb") as stream:
            stream.write(content)
        if hashlib.sha256(destination.read_bytes()).hexdigest() != expected_digest:
            raise ValueError("archived implementation does not match committed module bytes")


def run_memory_probe(*, plan_path: Path, output_dir: Path,
                     backend: ProbeBackend | None = None,
                     clock: Callable[[], float] = time.monotonic) -> dict:
    plan = load_probe_plan(Path(plan_path))
    output_dir = Path(output_dir).resolve()
    if output_dir.exists():
        raise ValueError("probe output directory must be new; completed cells are never overwritten")
    output_dir.mkdir(parents=True)
    dump_probe_plan(plan, output_dir / "plan.json")
    execution_id = str(uuid.uuid4())
    implementation_path = output_dir / "implementation.json"
    implementation = _implementation_manifest()
    _archive_implementation_sources(output_dir, implementation)
    _write_json(implementation_path, implementation)
    implementation_sha256 = hashlib.sha256(implementation_path.read_bytes()).hexdigest()
    started = clock()
    cells: list[ProbeCellResult] = []
    source_records: list[dict] = []
    diagnostics: dict[str, dict] = {}
    cards: dict[ProbeTask, SourceValidatedMemory] = {}
    stop_reason: str | None = None

    def persist() -> dict:
        report = build_probe_report(plan, cells)
        report.update({
            "sources": source_records, "diagnostics": diagnostics,
            "elapsed_seconds": max(0, clock() - started), "stop_reason": stop_reason,
            "protocol_stage": "diagnostic_only",
            "execution_id": execution_id,
            "implementation_sha256": implementation_sha256,
            "memory_applied": "unobserved",
            "length_control": "UTF-8 byte padding across frozen cards; token counts are not equated",
            "counterexample_coverage": any(e.relation == "counterexample" for e in plan.episodes),
        })
        _write_json(output_dir / "report.json", report)
        return report

    persist()
    if backend is None:
        try:
            from agent_memory_lab.experiment_orchestrator.memory_probe_runtime import (
                ProductionProbeBackend,
            )
            backend = ProductionProbeBackend(plan)
        except Exception as exc:
            stop_reason = "runtime_preflight_failed"
            diagnostics["preflight"] = {"exception_type": type(exc).__name__}
            return persist()

    def fits(source: bool) -> bool:
        # Reserve the complete worst-case task, including cleanup, before starting.
        # Phases have independent real supervisors, not merely a pre-task timer.
        work = ((plan.source_timeout_seconds + plan.evaluation_timeout_seconds)
                * plan.source_max_attempts + plan.capture_timeout_seconds
                if source else plan.reader_timeout_seconds + plan.evaluation_timeout_seconds)
        return clock() - started + work + 180 <= plan.total_wall_seconds

    def execute(*, task: ProbeTask, run_id: str, source: bool,
                memory: SourceValidatedMemory | None, memory_text: str | None,
                work_root: Path) -> ProbeExecution:
        try:
            outcome = backend.execute(
                task=task, run_id=run_id, source=source, memory=memory,
                memory_text=memory_text, work_root=work_root,
            )
            if type(outcome) is not ProbeExecution:
                raise TypeError("backend result must be ProbeExecution")
            if outcome.status not in ("completed", "timeout", "infrastructure_failed"):
                raise ValueError("backend returned an unsupported status")
            for value in (outcome.target_pass, outcome.regression_pass):
                if outcome.status == "completed" and type(value) is not bool:
                    raise ValueError("completed backend result requires both test outcomes")
                if outcome.status != "completed" and value is not None:
                    raise ValueError("incomplete backend result cannot claim test outcomes")
            if type(outcome.exposed) is not bool or (outcome.exposed and memory is None):
                raise ValueError("exposure requires assigned memory")
            if outcome.failure_reason is not None and (
                type(outcome.failure_reason) is not str
                or re.fullmatch(r"[a-z][a-z0-9_-]{0,127}", outcome.failure_reason) is None
                or outcome.status == "completed"
            ):
                raise ValueError("failure reasons must be payload-free infrastructure codes")
            if outcome.diagnostics is not None and type(outcome.diagnostics) is not dict:
                raise TypeError("backend diagnostics must be an object")
            json.dumps(outcome.diagnostics, allow_nan=False)
            if not source and outcome.card is not None:
                return ProbeExecution(
                    "infrastructure_failed", failure_reason="target_memory_write_forbidden"
                )
            if outcome.card is not None:
                if (type(outcome.card) is not SourceValidatedMemory
                        or outcome.status != "completed" or outcome.target_pass is not True
                        or outcome.regression_pass is not True
                        or outcome.card.source_task_id != task.coding_task_id):
                    raise ValueError("backend supplied memory without verified source success")
                if any(card.memory_id == outcome.card.memory_id for card in cards.values()):
                    raise ValueError("source memory identities must be unique")
            return outcome
        except Exception as exc:
            return ProbeExecution(
                "infrastructure_failed", failure_reason="backend_execution_failed",
                diagnostics={"exception_type": type(exc).__name__},
            )

    run_prefix = f"mp-{seal_probe_plan(plan)[:8]}-{execution_id.replace('-', '')[:12]}"
    for task in dict.fromkeys(e.source for e in plan.episodes):
        if not fits(True):
            stop_reason = "wall_budget_reserved_for_cleanup"
            return persist()
        key = _task_key(task)
        run_id = f"{run_prefix}-source-{key}"
        before = clock()
        outcome = execute(task=task, run_id=run_id, source=True,
                                  memory=None, memory_text=None,
                                  work_root=output_dir / "work" / run_id)
        record = {"task": {"scenario_id": task.scenario_id, "coding_task_id": task.coding_task_id},
                  "status": outcome.status, "target_pass": outcome.target_pass,
                  "regression_pass": outcome.regression_pass,
                  "elapsed_seconds": max(0, clock() - before),
                  "failure_reason": outcome.failure_reason, "memory_id": None}
        if outcome.card is not None:
            if len(render_memory_prompt(outcome.card).encode("utf-8")) > plan.max_memory_chars:
                record["failure_reason"] = "memory_budget_exceeded"
            else:
                write_memory_card(output_dir, f"memories/{key}.json", outcome.card)
                cards[task] = outcome.card
                record["memory_id"] = outcome.card.memory_id
                record["memory_content_sha256"] = outcome.card.content_sha256
        source_records.append(record)
        diagnostics[run_id] = outcome.diagnostics or {}
        persist()
        if outcome.status == "infrastructure_failed":
            stop_reason = "source_infrastructure_failed"
            return persist()

    # Source production ends here. Targets cannot change this bank.
    frozen_prompts = {task: render_memory_prompt(card) for task, card in cards.items()}
    width = max((len(text.encode("utf-8")) for text in frozen_prompts.values()), default=0)
    frozen_prompts = {task: text + " " * (width - len(text.encode("utf-8")))
                      for task, text in frozen_prompts.items()}
    episodes = {e.episode_id: e for e in plan.episodes}
    for cell in build_probe_schedule(plan):
        if not fits(False):
            stop_reason = "wall_budget_reserved_for_cleanup"
            break
        episode = episodes[cell.episode_id]
        memory_task = None
        if cell.arm == "matched" and episode.relation == "related":
            memory_task = episode.source
        elif cell.arm == "mismatched":
            memory_task = episodes[episode.memory_source_episode_id].source
        card = cards.get(memory_task)
        if memory_task is not None and card is None:
            cells.append(ProbeCellResult(cell.cell_id, cell.episode_id, cell.arm, cell.repetition,
                                         "source_unavailable", None, None, 0,
                                         failure_reason="no_validated_source_memory"))
            persist()
            continue
        run_id = f"{run_prefix}-target-{hashlib.sha256(cell.cell_id.encode()).hexdigest()[:16]}"
        before = clock()
        outcome = execute(task=episode.target, run_id=run_id, source=False,
                                  memory=card, memory_text=frozen_prompts.get(memory_task),
                                  work_root=output_dir / "work" / run_id)
        selected = () if card is None else (card.memory_id,)
        cells.append(ProbeCellResult(
            cell.cell_id, cell.episode_id, cell.arm, cell.repetition,
            outcome.status, outcome.target_pass, outcome.regression_pass,
            max(0, clock() - before), selected,
            selected if outcome.exposed else (), outcome.failure_reason,
        ))
        diagnostics[run_id] = outcome.diagnostics or {}
        persist()
        if outcome.status == "infrastructure_failed":
            stop_reason = "target_infrastructure_failed"
            break
    return persist()
