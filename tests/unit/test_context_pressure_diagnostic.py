from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path

import pytest
import yaml

from agent_memory_lab.context_pressure.validation import (
    ContextPressureDiagnosticValidationError,
    load_context_pressure_diagnostic,
)
from agent_memory_lab.context_pressure.artifact import (
    ContextPressureArtifactError,
    verify_context_pressure_artifact,
)
from agent_memory_lab.context_pressure.cli import main as context_pressure_main
from agent_memory_lab.context_pressure.reporting import (
    ContextPressureResultError,
    build_context_pressure_report,
    calculate_task_identity_sha256,
    load_context_pressure_results,
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
MANIFEST = PROJECT_ROOT / "benchmarks/context_pressure/longcodebench-v1/diagnostic.yaml"


def _synthetic_diagnostic(tmp_path: Path) -> tuple[Path, Path]:
    artifact = tmp_path / "longcodebench.zip"
    tiers = ((32000, "32K", "1" * 16), (64000, "64K", "2" * 16))
    with zipfile.ZipFile(artifact, "w", compression=zipfile.ZIP_STORED) as archive:
        for _, label, fingerprint in tiers:
            prefix = f"LongSWE_Bench/{label}/test"
            archive.writestr(
                f"{prefix}/state.json",
                json.dumps(
                    {
                        "_fingerprint": fingerprint,
                        "_data_files": [{"filename": "data.arrow"}],
                    }
                ),
            )
            archive.writestr(f"{prefix}/dataset_info.json", "{}")
            archive.writestr(f"{prefix}/data.arrow", f"sealed-{label}")
    artifact_content = artifact.read_bytes()
    manifest = {
        "schema_version": 1,
        "diagnostic_id": "synthetic-context-pressure",
        "version": "1.0.0",
        "score_namespace": "context-pressure",
        "included_in_memory_score": False,
        "source": {
            "dataset_id": "example/sealed",
            "revision": "3" * 40,
            "artifact": artifact.name,
            "content_sha256": hashlib.sha256(artifact_content).hexdigest(),
            "compressed_bytes": len(artifact_content),
            "license": "apache-2.0",
        },
        "protocol": {
            "retrieval_strategy": "random",
            "tasks_per_tier": 2,
            "report_metric": "resolved-rate-by-context-tier",
            "tiers": [
                {
                    "context_tokens": tokens,
                    "dataset_path": f"LongSWE_Bench/{label}/test",
                    "dataset_fingerprint": fingerprint,
                    "task_identity_sha256": calculate_task_identity_sha256(
                        [("task-a", 1), ("task-b", 2)]
                        if tokens == 32000
                        else [("task-c", 3), ("task-d", 4)]
                    ),
                }
                for tokens, label, fingerprint in tiers
            ],
        },
    }
    manifest_path = tmp_path / "diagnostic.yaml"
    manifest_path.write_text(yaml.safe_dump(manifest, sort_keys=False), encoding="utf-8")
    return manifest_path, artifact


def _write_results(path: Path, *, diagnostic_id: str, artifact_sha256: str) -> None:
    records = []
    for context_tokens in (32000, 64000):
        verdicts = (
            (("task-a", True), ("task-b", True))
            if context_tokens == 32000
            else (("task-c", True), ("task-d", False))
        )
        for instance_id, num_files, resolved in (
            (verdicts[0][0], 1 if context_tokens == 32000 else 3, verdicts[0][1]),
            (verdicts[1][0], 2 if context_tokens == 32000 else 4, verdicts[1][1]),
        ):
            records.append(
                {
                    "schema_version": 1,
                    "diagnostic_id": diagnostic_id,
                    "source_revision": "3" * 40,
                    "artifact_sha256": artifact_sha256,
                    "context_tokens": context_tokens,
                    "instance_id": instance_id,
                    "num_files": num_files,
                    "resolved": resolved,
                }
            )
    path.write_text(
        "".join(json.dumps(record, sort_keys=True) + "\n" for record in records),
        encoding="utf-8",
    )


def test_longcodebench_is_separate_from_memory_scoring() -> None:
    diagnostic = load_context_pressure_diagnostic(MANIFEST)

    assert diagnostic.diagnostic_id == "longcodebench-v1"
    assert diagnostic.score_namespace == "context-pressure"
    assert diagnostic.included_in_memory_score is False
    assert [tier.context_tokens for tier in diagnostic.tiers] == [
        32000,
        64000,
        128000,
        256000,
        512000,
        1000000,
    ]
    assert diagnostic.tasks_per_tier == 100


def test_context_pressure_manifest_cannot_opt_into_the_memory_score(tmp_path: Path) -> None:
    raw = yaml.safe_load(MANIFEST.read_text(encoding="utf-8"))
    raw["included_in_memory_score"] = True
    path = tmp_path / "diagnostic.yaml"
    path.write_text(yaml.safe_dump(raw, sort_keys=False), encoding="utf-8")

    with pytest.raises(
        ContextPressureDiagnosticValidationError,
        match="must remain excluded from memory scoring",
    ):
        load_context_pressure_diagnostic(path)


def test_context_pressure_artifact_verifies_exact_tier_fingerprints(tmp_path: Path) -> None:
    manifest_path, artifact = _synthetic_diagnostic(tmp_path)
    diagnostic = load_context_pressure_diagnostic(manifest_path)

    inspection = verify_context_pressure_artifact(diagnostic, artifact)

    assert inspection.artifact_sha256 == diagnostic.artifact_sha256
    assert inspection.verified_tier_fingerprints == (
        (32000, "1" * 16),
        (64000, "2" * 16),
    )


def test_context_pressure_artifact_rejects_byte_drift(tmp_path: Path) -> None:
    manifest_path, artifact = _synthetic_diagnostic(tmp_path)
    diagnostic = load_context_pressure_diagnostic(manifest_path)
    artifact.write_bytes(artifact.read_bytes() + b"drift")

    with pytest.raises(ContextPressureArtifactError, match="size mismatch"):
        verify_context_pressure_artifact(diagnostic, artifact)


def test_context_pressure_report_is_commitment_bound_and_separately_namespaced(
    tmp_path: Path,
) -> None:
    manifest_path, artifact = _synthetic_diagnostic(tmp_path)
    diagnostic = load_context_pressure_diagnostic(manifest_path)
    results_path = tmp_path / "results.jsonl"
    _write_results(
        results_path,
        diagnostic_id=diagnostic.diagnostic_id,
        artifact_sha256=diagnostic.artifact_sha256,
    )

    report = build_context_pressure_report(
        diagnostic,
        load_context_pressure_results(results_path, diagnostic),
    )

    assert report.score_namespace == "context-pressure"
    assert report.included_in_memory_score is False
    assert [tier.resolved_rate for tier in report.tiers] == [1.0, 0.5]
    assert context_pressure_main(
        [
            "report",
            "--diagnostic",
            str(manifest_path),
            "--artifact",
            str(artifact),
            "--results",
            str(results_path),
        ]
    ) == 0


def test_context_pressure_report_rejects_a_changed_commitment(tmp_path: Path) -> None:
    manifest_path, _ = _synthetic_diagnostic(tmp_path)
    diagnostic = load_context_pressure_diagnostic(manifest_path)
    results_path = tmp_path / "results.jsonl"
    _write_results(
        results_path,
        diagnostic_id=diagnostic.diagnostic_id,
        artifact_sha256="0" * 64,
    )

    with pytest.raises(ContextPressureResultError, match="diagnostic commitment"):
        load_context_pressure_results(results_path, diagnostic)


def test_context_pressure_report_rejects_uncommitted_task_identities(tmp_path: Path) -> None:
    manifest_path, _ = _synthetic_diagnostic(tmp_path)
    diagnostic = load_context_pressure_diagnostic(manifest_path)
    results_path = tmp_path / "results.jsonl"
    _write_results(
        results_path,
        diagnostic_id=diagnostic.diagnostic_id,
        artifact_sha256=diagnostic.artifact_sha256,
    )
    content = results_path.read_text(encoding="utf-8").replace("task-d", "task-x")
    results_path.write_text(content, encoding="utf-8")

    with pytest.raises(ContextPressureResultError, match="task identities"):
        build_context_pressure_report(
            diagnostic,
            load_context_pressure_results(results_path, diagnostic),
        )
