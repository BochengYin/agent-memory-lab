"""Safe, deterministic CLI projection for formal benchmark execution status."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Literal

from agent_memory_lab.models.experiment_execution import (
    ExperimentExecutionCompleted,
    ExperimentExecutionStatus,
    ExperimentPauseBlocked,
    ExperimentPaused,
    LaneNotStartedSuffix,
    ProtocolFailedEvidence,
)

FORMAL_BENCHMARK_STATUS_RELATIVE_DIRECTORY = Path("formal-benchmark-execution/status")

_PAUSE_EPOCH_NAME = re.compile(r"epoch-([1-9][0-9]*)\.json")


def resolve_formal_benchmark_status_path(artifact_root: Path) -> Path:
    """Resolve the protocol-current status artifact under an execution root."""

    status_root = artifact_root / FORMAL_BENCHMARK_STATUS_RELATIVE_DIRECTORY
    completed = status_root / "completed.json"
    if os.path.lexists(completed):
        return completed

    paused_epochs: list[tuple[int, Path]] = []
    try:
        children = tuple(status_root.iterdir())
    except OSError as error:
        raise FileNotFoundError(
            f"no formal benchmark execution status artifact under {status_root}"
        ) from error
    for child in children:
        match = _PAUSE_EPOCH_NAME.fullmatch(child.name)
        if match is not None:
            paused_epochs.append((int(match.group(1)), child))
    if not paused_epochs:
        raise FileNotFoundError(
            f"no formal benchmark execution status artifact under {status_root}"
        )
    return max(paused_epochs, key=lambda item: item[0])[1]


def render_formal_benchmark_status(
    status: ExperimentExecutionStatus,
    output_format: Literal["json", "text"],
) -> str:
    """Render only the public status fields approved for CLI output."""

    if type(status) not in (
        ExperimentExecutionCompleted,
        ExperimentPaused,
        ExperimentPauseBlocked,
    ):
        raise TypeError("status must be an exact ExperimentExecutionStatus")
    payload = _public_status_payload(status)
    if output_format == "json":
        return (
            json.dumps(
                payload,
                allow_nan=False,
                ensure_ascii=True,
                separators=(",", ":"),
                sort_keys=True,
            )
            + "\n"
        )
    if output_format == "text":
        return _render_text(status)
    raise ValueError("status output format must be json or text")


def _public_status_payload(status: ExperimentExecutionStatus) -> dict[str, Any]:
    partial = status if type(status) in (ExperimentPaused, ExperimentPauseBlocked) else None
    blocked = status if type(status) is ExperimentPauseBlocked else None
    closing_runs = () if partial is None else partial.closing_runs
    paused_runs = () if partial is None else partial.paused_runs
    blocked_runs = () if blocked is None else blocked.blocked_runs
    timed_out_runs = () if blocked is None else blocked.timed_out_runs
    worker_exited_unsealed_runs = (
        () if blocked is None else blocked.worker_exited_unsealed_runs
    )
    not_started = () if partial is None else partial.not_started_by_lane
    run_counts = {
        "completed": len(status.completed_run_ids),
        "closing": len(closing_runs),
        "neutral_partial": len(paused_runs),
        "not_started": sum(len(item.run_ids) for item in not_started),
    }
    if blocked is not None:
        run_counts["blocked_partial"] = len(blocked_runs)
        run_counts["pause_drain_timed_out"] = len(timed_out_runs)
        run_counts["worker_exited_unsealed"] = len(worker_exited_unsealed_runs)
    payload: dict[str, Any] = {
        "workflow": "formal_benchmark_execution",
        "status": (
            "pause_blocked"
            if blocked is not None
            else "paused"
            if partial is not None
            else "completed"
        ),
        "manifest_source": {
            "sha256": status.manifest_source.sha256,
            "byte_count": status.manifest_source.byte_count,
        },
        "completed_run_ids": list(status.completed_run_ids),
        "closing_runs": [
            {
                "run_id": item.run_id,
                "lane_id": item.lane_id,
                "manifest_ordinal": item.manifest_ordinal,
                "requested_seam": item.requested_seam.value,
            }
            for item in closing_runs
        ],
        "paused_runs": [
            {
                "run_id": item.run_id,
                "lane_id": item.lane_id,
                "manifest_ordinal": item.manifest_ordinal,
                "sealed_at_seam": item.sealed_at_seam.value,
                "state": item.state.value,
            }
            for item in paused_runs
        ],
        "not_started_by_lane": [
            {"lane_id": item.lane_id, "run_ids": list(item.run_ids)} for item in not_started
        ],
        "run_counts": run_counts,
        "pause": (
            None
            if partial is None
            else {
                "trigger_run_id": partial.trigger_run_id,
                "task_position": partial.trigger_outcome.task_position,
                "outcome_type": _public_outcome_type(partial.trigger_outcome.outcome),
                "failed_at_run_ids": [item.run_id for item in partial.failed_at_runs],
            }
        ),
        "memory_audit_completed": status.memory_audit_completed,
        "summary_generated": status.summary_generated,
        "formal_score_generated": status.formal_score_generated,
    }
    if blocked is not None:
        payload.update(
            {
                "blocked_runs": [
                    {
                        "run_id": item.run_id,
                        "lane_id": item.lane_id,
                        "manifest_ordinal": item.manifest_ordinal,
                        "sealed_at_seam": item.sealed_at_seam.value,
                        "state": item.state.value,
                    }
                    for item in blocked_runs
                ],
                "non_resumable_completed_run_ids": list(blocked.non_resumable_completed_run_ids),
                "timed_out_runs": [
                    {
                        "run_id": item.run_id,
                        "lane_id": item.lane_id,
                        "manifest_ordinal": item.manifest_ordinal,
                        "worker_process_reaped": item.worker_process_reaped,
                        "safe_lifecycle_seam_proven": item.safe_lifecycle_seam_proven,
                    }
                    for item in timed_out_runs
                ],
                "worker_exited_unsealed_runs": [
                    {
                        "run_id": item.run_id,
                        "lane_id": item.lane_id,
                        "manifest_ordinal": item.manifest_ordinal,
                        "worker_exit_code": item.worker_exit_code,
                        "worker_process_reaped": item.worker_process_reaped,
                        "safe_lifecycle_seam_proven": item.safe_lifecycle_seam_proven,
                    }
                    for item in worker_exited_unsealed_runs
                ],
                "resume_permitted": blocked.resume_permitted,
            }
        )
    return payload


def _render_text(status: ExperimentExecutionStatus) -> str:
    partial = status if type(status) in (ExperimentPaused, ExperimentPauseBlocked) else None
    blocked = status if type(status) is ExperimentPauseBlocked else None
    closing_runs = () if partial is None else partial.closing_runs
    paused_runs = () if partial is None else partial.paused_runs
    blocked_runs = () if blocked is None else blocked.blocked_runs
    timed_out_runs = () if blocked is None else blocked.timed_out_runs
    worker_exited_unsealed_runs = (
        () if blocked is None else blocked.worker_exited_unsealed_runs
    )
    not_started = () if partial is None else partial.not_started_by_lane
    not_started_count = sum(len(item.run_ids) for item in not_started)
    if partial is None:
        pause_trigger = "none"
    else:
        pause_trigger = (
            f"{partial.trigger_run_id} at CodingTask position "
            f"{partial.trigger_outcome.task_position} "
            f"({_public_outcome_type(partial.trigger_outcome.outcome)})"
        )
    status_label = (
        "PAUSE_BLOCKED" if blocked is not None else "PAUSED" if partial is not None else "COMPLETED"
    )
    lines = [
        "Formal benchmark execution status: " + status_label,
        (
            f"Manifest: sha256={status.manifest_source.sha256} "
            f"bytes={status.manifest_source.byte_count}"
        ),
        _run_id_line("Completed", status.completed_run_ids),
        _run_id_line("Closing", tuple(item.run_id for item in closing_runs)),
        _run_id_line("Neutral partial", tuple(item.run_id for item in paused_runs)),
    ]
    if blocked is not None:
        lines.extend(
            [
                _run_id_line(
                    "Blocked partial",
                    tuple(item.run_id for item in blocked_runs),
                ),
                _run_id_line(
                    "Non-resumable completed",
                    blocked.non_resumable_completed_run_ids,
                ),
                _run_id_line(
                    "Pause-drain timed out",
                    tuple(item.run_id for item in timed_out_runs),
                ),
                _run_id_line(
                    "Worker exited unsealed",
                    tuple(item.run_id for item in worker_exited_unsealed_runs),
                ),
            ]
        )
    lines.extend(
        [
            (
                f"NotStarted BenchmarkRuns ({not_started_count}): "
                f"{_not_started_text(not_started)}"
            ),
            f"Pause trigger: {pause_trigger}",
        ]
    )
    if blocked is not None:
        lines.append(f"Resume permitted: {_yes_no(blocked.resume_permitted)}")
    lines.extend(
        [
            f"MemoryAudit completed: {_yes_no(status.memory_audit_completed)}",
            f"Complete summary generated: {_yes_no(status.summary_generated)}",
            f"Formal score generated: {_yes_no(status.formal_score_generated)}",
        ]
    )
    return "\n".join(lines) + "\n"


def _run_id_line(label: str, run_ids: tuple[str, ...]) -> str:
    rendered = ", ".join(run_ids) if run_ids else "none"
    return f"{label} BenchmarkRuns ({len(run_ids)}): {rendered}"


def _not_started_text(suffixes: tuple[LaneNotStartedSuffix, ...]) -> str:
    if not suffixes:
        return "none"
    return "; ".join(f"{item.lane_id}=[{', '.join(item.run_ids)}]" for item in suffixes)


def _yes_no(value: bool) -> str:
    return "yes" if value else "no"


def _public_outcome_type(outcome: object) -> str:
    if type(outcome) is ProtocolFailedEvidence:
        return "ProtocolFailed"
    return type(outcome).__name__
