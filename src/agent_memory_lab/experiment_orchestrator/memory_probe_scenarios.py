"""Diagnostic single-task projections and explicit SWE-ContextBench pair edges.

The projection is deliberately a different scenario identity from learning-v1.
Only the selected task and its existing guards reach the normal materializer;
pair metadata and other task specifications remain harness-side. No evaluation
selectors, repository revisions, test patches, or reference solutions are edited.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, replace
from pathlib import Path, PurePath

from agent_memory_lab.manifest_validation import ManifestReader
from agent_memory_lab.models.benchmark import CodeStatePolicy, RepositoryScenario
from agent_memory_lab.models.evaluation import EvaluationInvocationPlan
from agent_memory_lab.repository_scenario.validation import load_repository_scenario


class MemoryProbeScenarioError(ValueError):
    """A requested diagnostic task or declared source-target edge is invalid."""


_READER = ManifestReader(MemoryProbeScenarioError)
_PROJECTION_VERSION = "memory-probe-v1"


@dataclass(frozen=True)
class ProbeTaskPair:
    """A declared experience-to-related edge, not proof of useful transfer.

    Positions establish ordering in the benchmark episode only. They do not
    establish publication chronology or rule out overlapping reference patches.
    This model contains identifiers, never task answers or target test contents.
    """

    scenario_id: str
    source_task_id: str
    target_task_id: str
    source_position: int
    target_position: int


def load_probe_task(scenario_root: Path, coding_task_id: str) -> RepositoryScenario:
    """Load one reset task with its full authoritative evaluation at position 1.

    A continue-policy sequence cannot be projected this way because its entry
    code depends on preceding candidate patches; reject it instead of silently
    changing the task. The original bundle remains read-only and host-side.
    """

    _READER.required_identifier({"coding_task_id": coding_task_id}, "coding_task_id")
    original = load_repository_scenario(scenario_root)
    if original.code_state_policy is not CodeStatePolicy.RESET:
        raise MemoryProbeScenarioError("single-task probes require code_state_policy reset")
    task = next(
        (task for task in original.coding_tasks if task.coding_task_id == coding_task_id),
        None,
    )
    if task is None:
        raise MemoryProbeScenarioError(f"unknown coding_task_id: {coding_task_id}")
    guards = tuple(
        replace(guard, active_task_positions=(1,))
        for guard in original.guards_for_task(task.position)
    )
    projection = replace(
        original,
        scenario_id=f"{_PROJECTION_VERSION}-{original.scenario_id}-{coding_task_id}",
        version="1.0.0",
        coding_tasks=(replace(task, position=1),),
        authoritative_guards=guards,
        evaluation_invocation_plan=EvaluationInvocationPlan.sequential(guards),
    )
    # Bind the selected task's original source identity and exact evaluation
    # semantics before replacing source_revision with a diagnostic commitment.
    commitment = probe_task_content_sha256(projection)
    return replace(
        projection,
        source_revision=f"{_PROJECTION_VERSION}:sha256:{commitment}",
    )


def probe_task_content_sha256(scenario: RepositoryScenario) -> str:
    """Hash the projection semantics without making identity depend on its path.

    This is a probe model commitment, not calculate_scenario_content_hash of the
    original on-disk bundle. Repository bundle and guard bytes retain their
    existing validated hashes. For unbundled scenarios, bind the public seed
    files too; otherwise two seed trees could have the same projection digest.
    """

    if len(scenario.coding_tasks) != 1 or scenario.coding_tasks[0].position != 1:
        raise MemoryProbeScenarioError("probe content identity requires one task at position 1")
    value = asdict(scenario)
    value.pop("bundle_root")
    if scenario.coding_tasks[0].repository_source is None:
        repository = scenario.bundle_root / scenario.repository_source_path
        value["public_repository_files"] = _tree_hashes(repository)
    encoded = json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        default=_json_value,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def load_probe_pairs(scenario_root: Path) -> tuple[ProbeTaskPair, ...]:
    """Read and validate the explicit related->experience pair_map.

    Return source->target edges ordered by source then target position. The map
    is harness metadata; it must never be appended to a source agent's prompt.
    """

    scenario = load_repository_scenario(scenario_root)
    metadata_path = scenario.bundle_root / "private/source_metadata.json"
    try:
        metadata = _READER.mapping(
            json.loads(metadata_path.read_text(encoding="utf-8")),
            "source_metadata",
        )
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise MemoryProbeScenarioError("cannot read valid source_metadata.json") from error
    if _READER.required_positive_int(metadata, "schema_version") != 1:
        raise MemoryProbeScenarioError("unsupported source_metadata schema_version")
    # Upstream world names may differ from local scenario IDs (e.g. swecb-sympy).
    _READER.required_identifier(metadata, "source_world")
    source_chain = _READER.required_sha256(metadata, "source_chain_sha256")
    if scenario.source_revision != f"membench-chain-sha256:{source_chain}":
        raise MemoryProbeScenarioError("source_chain_sha256 must match scenario source_revision")
    mapping = _READER.required_mapping(metadata, "pair_map")
    if not mapping:
        raise MemoryProbeScenarioError("pair_map must not be empty")
    tasks = {task.coding_task_id: task for task in scenario.coding_tasks}
    roles: dict[str, str] = {}
    for raw_step in _READER.required_list(metadata, "steps"):
        step = _READER.mapping(raw_step, "step")
        task_id = _READER.required_identifier(step, "coding_task_id")
        if task_id not in tasks or task_id in roles:
            raise MemoryProbeScenarioError("metadata steps must name unique existing tasks")
        role = _READER.required_string(step, "role")
        if role not in {"experience", "related"}:
            raise MemoryProbeScenarioError("metadata role must be experience or related")
        roles[task_id] = role
        source = tasks[task_id].repository_source
        if source is not None and step.get("upstream_revision") != source.upstream_revision:
            raise MemoryProbeScenarioError("metadata upstream_revision differs from task source")
    if roles.keys() != tasks.keys():
        raise MemoryProbeScenarioError("metadata steps must cover every scenario task")
    edges: list[ProbeTaskPair] = []
    for target_id, source_id in mapping.items():
        _READER.required_identifier({"target_task_id": target_id}, "target_task_id")
        _READER.required_identifier({"source_task_id": source_id}, "source_task_id")
        if source_id not in tasks or target_id not in tasks:
            raise MemoryProbeScenarioError("pair_map refers to an unknown task")
        if roles[source_id] != "experience" or roles[target_id] != "related":
            raise MemoryProbeScenarioError("pair_map must map related tasks to experience tasks")
        source_position = tasks[source_id].position
        target_position = tasks[target_id].position
        if source_position >= target_position:
            raise MemoryProbeScenarioError("pair source must precede target in episode order")
        edges.append(
            ProbeTaskPair(
                scenario_id=scenario.scenario_id,
                source_task_id=source_id,
                target_task_id=target_id,
                source_position=source_position,
                target_position=target_position,
            )
        )
    if set(mapping) != {task_id for task_id, role in roles.items() if role == "related"}:
        raise MemoryProbeScenarioError("pair_map must cover every related task")
    return tuple(sorted(edges, key=lambda edge: (edge.source_position, edge.target_position)))


def _tree_hashes(root: Path) -> dict[str, str]:
    return {
        path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _json_value(value: object) -> object:
    if isinstance(value, PurePath):
        return value.as_posix()
    if isinstance(value, frozenset):
        return sorted(value)
    raise TypeError(f"unsupported probe identity value: {type(value).__name__}")
