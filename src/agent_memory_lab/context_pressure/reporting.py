"""Strict, separately namespaced reporting for context-pressure harness results."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from pathlib import Path

from agent_memory_lab.context_pressure.validation import ContextPressureDiagnostic


class ContextPressureResultError(ValueError):
    """Context-pressure result evidence is malformed, incomplete, or unbound."""


@dataclass(frozen=True)
class ContextPressureTaskResult:
    context_tokens: int
    instance_id: str
    num_files: int
    resolved: bool


@dataclass(frozen=True)
class ContextPressureTierReport:
    context_tokens: int
    resolved_tasks: int
    total_tasks: int
    resolved_rate: float


@dataclass(frozen=True)
class ContextPressureReport:
    schema_version: int
    diagnostic_id: str
    score_namespace: str
    included_in_memory_score: bool
    source_revision: str
    artifact_sha256: str
    report_metric: str
    tiers: tuple[ContextPressureTierReport, ...]

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


def _strict_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    value: dict[str, object] = {}
    for key, member in pairs:
        if key in value:
            raise ContextPressureResultError(f"result JSON has a duplicate key: {key}")
        value[key] = member
    return value


def _instance_id(value: object, line_number: int) -> str:
    try:
        encoded = value.encode("utf-8") if isinstance(value, str) else b""
    except UnicodeEncodeError:
        encoded = b""
    if (
        not isinstance(value, str)
        or not value
        or not encoded
        or len(encoded) > 256
        or any(ord(character) < 32 for character in value)
    ):
        raise ContextPressureResultError(f"result line {line_number} has an invalid instance_id")
    return value


def calculate_task_identity_sha256(identities: list[tuple[str, int]]) -> str:
    """Hash canonical sorted ``[instance_id, num_files]`` row identities."""

    ordered = sorted(
        identities,
        key=lambda value: (value[0].encode("utf-8"), value[1]),
    )
    canonical = json.dumps(
        [[instance_id, num_files] for instance_id, num_files in ordered],
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def load_context_pressure_results(
    path: Path,
    diagnostic: ContextPressureDiagnostic,
) -> tuple[ContextPressureTaskResult, ...]:
    expected_keys = {
        "schema_version",
        "diagnostic_id",
        "source_revision",
        "artifact_sha256",
        "context_tokens",
        "instance_id",
        "num_files",
        "resolved",
    }
    results: list[ContextPressureTaskResult] = []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as error:
        raise ContextPressureResultError("context-pressure result file is unavailable") from error
    if not lines:
        raise ContextPressureResultError("context-pressure result file is empty")
    for line_number, line in enumerate(lines, start=1):
        try:
            raw = json.loads(line, object_pairs_hook=_strict_object)
        except json.JSONDecodeError as error:
            raise ContextPressureResultError(
                f"result line {line_number} is not valid JSON"
            ) from error
        if not isinstance(raw, dict) or set(raw) != expected_keys:
            raise ContextPressureResultError(
                f"result line {line_number} does not match the exact result schema"
            )
        if (
            raw["schema_version"] != 1
            or raw["diagnostic_id"] != diagnostic.diagnostic_id
            or raw["source_revision"] != diagnostic.source_revision
            or raw["artifact_sha256"] != diagnostic.artifact_sha256
        ):
            raise ContextPressureResultError(
                f"result line {line_number} does not match the diagnostic commitment"
            )
        context_tokens = raw["context_tokens"]
        num_files = raw["num_files"]
        resolved = raw["resolved"]
        if isinstance(context_tokens, bool) or not isinstance(context_tokens, int):
            raise ContextPressureResultError(
                f"result line {line_number} has invalid context_tokens"
            )
        if not isinstance(resolved, bool):
            raise ContextPressureResultError(
                f"result line {line_number} has an invalid resolved verdict"
            )
        if isinstance(num_files, bool) or not isinstance(num_files, int) or num_files <= 0:
            raise ContextPressureResultError(
                f"result line {line_number} has invalid num_files"
            )
        results.append(
            ContextPressureTaskResult(
                context_tokens=context_tokens,
                instance_id=_instance_id(raw["instance_id"], line_number),
                num_files=num_files,
                resolved=resolved,
            )
        )
    return tuple(results)


def build_context_pressure_report(
    diagnostic: ContextPressureDiagnostic,
    results: tuple[ContextPressureTaskResult, ...],
) -> ContextPressureReport:
    expected_tiers = {tier.context_tokens for tier in diagnostic.tiers}
    observed_tiers = {result.context_tokens for result in results}
    if observed_tiers != expected_tiers:
        raise ContextPressureResultError("results do not cover the exact context tiers")
    reports: list[ContextPressureTierReport] = []
    for tier in diagnostic.tiers:
        tier_results = tuple(
            result for result in results if result.context_tokens == tier.context_tokens
        )
        identities = [
            (result.instance_id, result.num_files)
            for result in tier_results
        ]
        if (
            len(identities) != diagnostic.tasks_per_tier
            or len(set(identities)) != len(identities)
        ):
            raise ContextPressureResultError(
                f"tier {tier.context_tokens} must contain exactly "
                f"{diagnostic.tasks_per_tier} unique task results"
            )
        if calculate_task_identity_sha256(identities) != tier.task_identity_sha256:
            raise ContextPressureResultError(
                f"tier {tier.context_tokens} task identities do not match the commitment"
            )
        resolved_tasks = sum(result.resolved for result in tier_results)
        reports.append(
            ContextPressureTierReport(
                context_tokens=tier.context_tokens,
                resolved_tasks=resolved_tasks,
                total_tasks=len(tier_results),
                resolved_rate=resolved_tasks / len(tier_results),
            )
        )
    return ContextPressureReport(
        schema_version=1,
        diagnostic_id=diagnostic.diagnostic_id,
        score_namespace=diagnostic.score_namespace,
        included_in_memory_score=False,
        source_revision=diagnostic.source_revision,
        artifact_sha256=diagnostic.artifact_sha256,
        report_metric=diagnostic.report_metric,
        tiers=tuple(reports),
    )
