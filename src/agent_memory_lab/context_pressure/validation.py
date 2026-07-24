"""Load the isolated context-pressure diagnostic manifest."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from agent_memory_lab.manifest_validation import ManifestReader


class ContextPressureDiagnosticValidationError(ValueError):
    """A context-pressure diagnostic could contaminate or misidentify its score."""


MANIFEST = ManifestReader(ContextPressureDiagnosticValidationError)


@dataclass(frozen=True)
class ContextPressureTier:
    context_tokens: int
    dataset_path: PurePosixPath
    dataset_fingerprint: str
    task_identity_sha256: str


@dataclass(frozen=True)
class ContextPressureDiagnostic:
    schema_version: int
    diagnostic_id: str
    version: str
    score_namespace: str
    included_in_memory_score: bool
    dataset_id: str
    source_revision: str
    artifact: str
    artifact_sha256: str
    compressed_bytes: int
    license_id: str
    retrieval_strategy: str
    tasks_per_tier: int
    report_metric: str
    tiers: tuple[ContextPressureTier, ...]


def _exact_git_revision(value: str, name: str) -> str:
    if len(value) != 40 or any(character not in "0123456789abcdef" for character in value):
        raise ContextPressureDiagnosticValidationError(
            f"{name} must be a 40-character lowercase Git revision"
        )
    return value


def _fingerprint(value: object, name: str) -> str:
    if (
        not isinstance(value, str)
        or len(value) != 16
        or any(character not in "0123456789abcdef" for character in value)
    ):
        raise ContextPressureDiagnosticValidationError(
            f"{name} must be a 16-character lowercase dataset fingerprint"
        )
    return value


def _load_tiers(raw_tiers: list[Any]) -> tuple[ContextPressureTier, ...]:
    if not raw_tiers:
        raise ContextPressureDiagnosticValidationError("protocol.tiers must not be empty")
    tiers: list[ContextPressureTier] = []
    for index, raw_tier in enumerate(raw_tiers):
        tier = MANIFEST.mapping(raw_tier, f"protocol.tiers[{index}]")
        tiers.append(
            ContextPressureTier(
                context_tokens=MANIFEST.required_positive_int(tier, "context_tokens"),
                dataset_path=MANIFEST.relative_path(
                    MANIFEST.required_string(tier, "dataset_path"),
                    f"protocol.tiers[{index}].dataset_path",
                ),
                dataset_fingerprint=_fingerprint(
                    tier.get("dataset_fingerprint"),
                    f"protocol.tiers[{index}].dataset_fingerprint",
                ),
                task_identity_sha256=MANIFEST.required_sha256(
                    tier,
                    "task_identity_sha256",
                ),
            )
        )
    tokens = [tier.context_tokens for tier in tiers]
    if tokens != sorted(set(tokens)):
        raise ContextPressureDiagnosticValidationError(
            "protocol.tiers context_tokens must be strictly increasing"
        )
    return tuple(tiers)


def load_context_pressure_diagnostic(path: Path) -> ContextPressureDiagnostic:
    manifest = MANIFEST.load_mapping(path)
    source = MANIFEST.required_mapping(manifest, "source")
    protocol = MANIFEST.required_mapping(manifest, "protocol")
    namespace = MANIFEST.required_identifier(manifest, "score_namespace")
    if namespace != "context-pressure":
        raise ContextPressureDiagnosticValidationError(
            "context-pressure diagnostic must use the context-pressure score namespace"
        )
    included = manifest.get("included_in_memory_score")
    if included is not False:
        raise ContextPressureDiagnosticValidationError(
            "context-pressure diagnostic must remain excluded from memory scoring"
        )
    artifact = MANIFEST.required_string(source, "artifact")
    if PurePosixPath(artifact).name != artifact:
        raise ContextPressureDiagnosticValidationError("source.artifact must be a filename")
    return ContextPressureDiagnostic(
        schema_version=MANIFEST.required_schema_version(manifest),
        diagnostic_id=MANIFEST.required_identifier(manifest, "diagnostic_id"),
        version=MANIFEST.required_string(manifest, "version"),
        score_namespace=namespace,
        included_in_memory_score=included,
        dataset_id=MANIFEST.required_string(source, "dataset_id"),
        source_revision=_exact_git_revision(
            MANIFEST.required_string(source, "revision"),
            "source.revision",
        ),
        artifact=artifact,
        artifact_sha256=MANIFEST.required_sha256(source, "content_sha256"),
        compressed_bytes=MANIFEST.required_positive_int(source, "compressed_bytes"),
        license_id=MANIFEST.required_identifier(source, "license"),
        retrieval_strategy=MANIFEST.required_identifier(protocol, "retrieval_strategy"),
        tasks_per_tier=MANIFEST.required_positive_int(protocol, "tasks_per_tier"),
        report_metric=MANIFEST.required_identifier(protocol, "report_metric"),
        tiers=_load_tiers(MANIFEST.required_list(protocol, "tiers")),
    )
