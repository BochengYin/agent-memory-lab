"""One independent minimum-effort writer, admitted only after evaluation and cleanup."""
from __future__ import annotations

import copy
from dataclasses import asdict, replace
import hashlib
import time
import uuid

from agent_memory_lab.experiment_orchestrator.memory_probe_application import (
    _archive_implementation_sources, _implementation_manifest, _write_json,
)
from agent_memory_lab.experiment_orchestrator.memory_probe_protocol import ProbeTask
from agent_memory_lab.experiment_orchestrator.pandas_memory_bank import (
    CuratorExecutionAborted, SourceEvidence,
)
from agent_memory_lab.experiment_orchestrator.pandas_memory_writer import (
    PandasWriterOutputCollector, build_pandas_writer_bundle, capture_cards, curator_decision,
    pandas_writer_catalog,
)
from agent_memory_lab.experiment_orchestrator.pandas_source_evidence import (
    build_pandas_source_evidence, canonical_pandas_source_evidence_bytes,
)


def run_capture(study, source_cell, *, writer_id, upstream_revision):
    evidence = build_pandas_source_evidence(study.output, source_cell)
    if evidence["source"]["upstream_revision"] != upstream_revision:
        raise ValueError("writer version differs from the verified source revision")
    raw = canonical_pandas_source_evidence_bytes(evidence)
    directory = study.output / "writers" / writer_id
    directory.mkdir(parents=True, exist_ok=False)
    (directory / "source-evidence.json").write_bytes(raw)
    source = evidence["source"]
    provenance = SourceEvidence(source_task=source["task_id"],
        source_baseline_hash=source["task_entry_snapshot_sha256"],
        successful_candidate_hash=source["successful_candidate_sha256"],
        session_id=source["session_id"], evidence_refs=(
            str((directory / "source-evidence.json").relative_to(study.output)),
            "sha256:" + hashlib.sha256(raw).hexdigest()), target_passed=True, regression_passed=True)
    bundle = build_pandas_writer_bundle(directory / "bundles", evidence)
    collector = PandasWriterOutputCollector(bundle, admit=lambda payload: capture_cards(
        payload, source=provenance, repo="pandas", upstream_revision=upstream_revision,
        card_id_prefix=writer_id, token_count=lambda text: len(study.encode(text)),
        allowed_symbols=evidence["supported_symbols"],
        allowed_paths=evidence["production_diff_allowlist"]))
    backend = copy.copy(study.backend)
    if study.plan.writer_effort != "low":
        raise ValueError("Pandas writers require minimum effort")
    backend.plan = replace(study.plan, reader_timeout_seconds=180,
                           reader_effort=study.plan.writer_effort)
    backend.scenario_store = bundle.scenario_root.parent
    backend.catalog_builder = pandas_writer_catalog
    backend.success_capture = False
    run_id = "pandas-writer-" + uuid.uuid4().hex[:16]
    _write_json(directory / "plan.json", {
        "schema": "pandas-independent-capture/v1", "source": asdict(provenance),
        "input_sha256": bundle.source_evidence_sha256,
        "budget": asdict(backend.plan), "gateway_profile": backend.profile.profile_content_sha256,
        "coding_metrics": False, "max_cards": 3, "max_rendered_tokens_per_card": 250,
        "acceptance": "format target AND input integrity regression AND healthy cleanup AND engine admission",
    })
    manifest = _implementation_manifest()
    _write_json(directory / "implementation.json", manifest)
    _archive_implementation_sources(directory, manifest)
    started = time.monotonic()
    outcome = backend.execute(task=ProbeTask(bundle.scenario_id, bundle.task_id), run_id=run_id,
        source=False, memory=None, memory_text=None, work_root=directory / "work", delivery=collector)
    diagnostics = outcome.diagnostics or {}
    accepted = (outcome.status == "completed" and outcome.target_pass is True
        and outcome.regression_pass is True and diagnostics.get("cleanup_proven") is True
        and collector.value is not None)
    cards = collector.value if accepted else ()
    _write_json(directory / "result.json", {"run_id": run_id, "accepted": accepted,
        "status": outcome.status, "format_pass": outcome.target_pass,
        "input_integrity_pass": outcome.regression_pass, "diagnostics": diagnostics,
        "elapsed_seconds": time.monotonic() - started,
        "cards": [card.to_dict() for card in cards], "coding_metrics": False,
        "retry_policy": "one writer candidate; failed output preserved and not silently retried"})
    if collector.body is not None:
        (directory / "writer-output.json").write_text(collector.body)
    return cards


def run_curator(study, request, *, writer_id):
    """One source-only curation decision; invalid output raises for audited KEEP."""
    if study.plan.writer_effort != "low":
        raise ValueError("Pandas curators require minimum effort")
    directory = study.output / "writers" / writer_id
    directory.mkdir(parents=True, exist_ok=False)
    evidence = {"kind": "source-only-curation", "new_card": request.new_card.to_dict(),
                "overlapping_cards": [card.to_dict() for card in request.overlapping_cards],
                "future_target_or_probe_results": "not_provided"}
    bundle = build_pandas_writer_bundle(directory / "bundles", evidence, kind="curate")
    collector = PandasWriterOutputCollector(bundle, admit=lambda payload: curator_decision(
        payload, request=request, token_count=lambda text: len(study.encode(text))))
    backend = copy.copy(study.backend)
    backend.plan = replace(study.plan, reader_timeout_seconds=180, reader_effort="low")
    backend.scenario_store = bundle.scenario_root.parent
    backend.catalog_builder = pandas_writer_catalog
    backend.success_capture = False
    run_id = "pandas-curator-" + uuid.uuid4().hex[:16]
    _write_json(directory / "plan.json", {"schema": "pandas-independent-curator/v1",
        "input_sha256": bundle.source_evidence_sha256, "budget": asdict(backend.plan),
        "gateway_profile": backend.profile.profile_content_sha256, "coding_metrics": False,
        "acceptance": "format AND input integrity AND cleanup AND conservative engine validation"})
    manifest = _implementation_manifest()
    _write_json(directory / "implementation.json", manifest)
    _archive_implementation_sources(directory, manifest)
    started = time.monotonic()
    outcome = backend.execute(task=ProbeTask(bundle.scenario_id, bundle.task_id), run_id=run_id,
        source=False, memory=None, memory_text=None, work_root=directory / "work", delivery=collector)
    diagnostics = outcome.diagnostics or {}
    accepted = (outcome.status == "completed" and outcome.target_pass is True
        and outcome.regression_pass is True and diagnostics.get("cleanup_proven") is True
        and collector.value is not None)
    _write_json(directory / "result.json", {"run_id": run_id, "accepted": accepted,
        "status": outcome.status, "format_pass": outcome.target_pass,
        "input_integrity_pass": outcome.regression_pass, "diagnostics": diagnostics,
        "elapsed_seconds": time.monotonic() - started, "coding_metrics": False,
        "decision": asdict(collector.value) if accepted else None,
        "retry_policy": "one curator candidate; rejected decision retained without silent retry"})
    if collector.body is not None:
        (directory / "writer-output.json").write_text(collector.body)
    if outcome.status == "infrastructure_failed" or diagnostics.get("cleanup_proven") is not True:
        raise CuratorExecutionAborted("Pandas curator infrastructure or cleanup failed")
    if not accepted:
        raise ValueError("Pandas curator output did not pass admission")
    return collector.value
