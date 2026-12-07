"""Read independent writer evidence into a ledger separate from coding scores.

Only sealed inputs, published writer outputs and JSON diagnostics are read.
Private candidate snapshots, test bodies and provider payloads are not read.
Writer format acceptance is neither coding success nor memory efficacy.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from tools.rsi_memory_study.report import (
    _complete_sum, _gateway_identity, _metric, _number, _object, _objects, _phase_records, _read, _text,
    canonical_hash,
)

SCHEMA = "rsi-memory-v1.writer-ledger/v1"
_VARIANTS = {"summary", "contrast", "scoped"}


def _file(path: Path, root: Path) -> dict | None:
    if (path.is_symlink() or not path.resolve().is_relative_to(root.resolve())
            or not path.is_file() or path.stat().st_size > 2_000_000):
        return None
    return {"path": path.relative_to(root).as_posix(),
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def _source_root(root: Path, declared: object) -> Path | None:
    if not isinstance(declared, str):
        return None
    parts = Path(declared).parts
    if (parts[:2] != ("artifacts", "rsi-memory-v1") or ".." in parts
            or any(part.startswith("private") for part in parts)):
        return None
    result = root.joinpath(*parts[2:])
    return result if result.resolve().is_relative_to(root) else None


def _sealed_inputs(directory: Path, root: Path, request: dict, issues: list) -> tuple[bool, dict]:
    seal = _object(_read(directory / "request-seal.json", root, issues))
    files = _object(seal.get("files"))
    required = {"request.json", "source-cell.json", "original-card.json", "source-evidence.json",
                "budget-evidence.json", "selected-runtime.json", "model-profile.json",
                "input-seal.json", "run_writer.py"}
    valid = (seal.get("schema") == "rsi-memory-v1.writer-seal/v1"
             and seal.get("request_sha256") == canonical_hash(request)
             and required <= files.keys())
    refs = []
    for name, expected in files.items():
        if (not isinstance(name, str) or Path(name).is_absolute() or ".." in Path(name).parts
                or any(part.startswith("private") for part in Path(name).parts)):
            valid = False
            continue
        reference = _file(directory / name, root)
        valid = valid and reference is not None and reference["sha256"] == expected
        if reference:
            refs.append(reference)
    original = _object(_read(directory / "original-card.json", root, issues))
    source = _object(request.get("source"))
    evidence = _object(_read(directory / "source-evidence.json", root, issues))
    evidence_ref = _file(directory / "source-evidence.json", root)
    source_cell = _object(_read(directory / "source-cell.json", root, issues))
    source_root = _source_root(root, source.get("root"))
    capture_ref = None
    if source_root is not None:
        declared = source.get("memory_file")
        relative = Path(declared) if isinstance(declared, str) else Path()
        if (relative.is_absolute() or ".." in relative.parts or "memories" not in relative.parts
                or relative.suffix != ".json" or any(part.startswith("private") for part in relative.parts)):
            valid = False
        else:
            capture_ref = _file(source_root / relative, root)
            capture = _object(_read(source_root / relative, root, issues))
            cells = _objects(_read(source_root / "cells.json", root, issues))
            source_request = _object(_read(source_root / "request.json", root, issues))
            source_seal = _object(_read(source_root / "request-seal.json", root, issues))
            valid = valid and (
                capture.get("card") == original and capture.get("content_sha256") == source.get("sha256")
                and source_cell in cells and source_cell.get("stage") == source.get("stage")
                and source_cell.get("cell_id") == source.get("cell_id")
                and source_cell.get("memory_file") == source.get("memory_file")
                and canonical_hash(source_request) == source.get("request_sha256")
                == source_seal.get("request_sha256"))
    else:
        valid = False
    valid = valid and (
        bool(original) and canonical_hash(original) == source.get("sha256") == seal.get("source_memory_sha256")
        and original.get("source_task_id") == source_cell.get("task_id")
        and source_cell.get("role") == source_cell.get("arm") == "source"
        and source_cell.get("status") == "completed"
        and all(source_cell.get(key) is True for key in ("source", "target_pass", "regression_pass", "cleanup_proven"))
        and evidence.get("source_memory_sha256") == source.get("sha256")
        and evidence_ref is not None and evidence_ref["sha256"] == seal.get("source_evidence_sha256"))
    if not valid:
        issues.append({"code": "writer_sealed_source_inputs_unproven"})
    return bool(valid), {
        "source_task_id": source_cell.get("task_id"), "source_cell_id": source.get("cell_id"),
        "source_run_id": source_cell.get("run_id"), "source_revision": original.get("source_revision"),
        "source_request_sha256": source.get("request_sha256"),
        "source_episode_count": 1 if valid else None, "source_outcome": original.get("source_outcome"),
        "source_memory_canonical_sha256": source.get("sha256"),
        "source_card_archive_raw_sha256": files.get("original-card.json"),
        "source_capture_file": capture_ref,
        "source_evidence_raw_sha256": evidence_ref["sha256"] if evidence_ref else None,
        "source_evidence_canonical_json_sha256": canonical_hash(evidence) if evidence else None,
        "recorded_source_submission_count": len(evidence["attempts"])
            if isinstance(evidence.get("attempts"), list) else None,
        "input_artifact_refs": refs,
    }


def _diagnostics(root: Path, directory: Path, variant: str, ceiling: int | None, issues: list) -> list[dict]:
    result = []
    prefix = "artifacts/rsi-memory-v1/" + directory.relative_to(root).as_posix() + f"/writers/work/{variant}/"
    for path in sorted((root / "diagnostics").glob("writer-*.json")):
        value = _object(_read(path, root, issues))
        declared = _text(value.get("source_snapshot_path")) or ""
        if (value.get("schema") != "rsi-memory-v1.writer-output-diagnostic/v1"
                or value.get("variant") != variant or not declared.startswith(prefix)
                or not declared.endswith("/memory.txt") or ".." in Path(declared).parts
                or value.get("configured_proxy_ceiling") != ceiling):
            continue
        # This is an independently retained post-run diagnostic. Do not read
        # its private snapshot path or promote the rejected body to an output.
        result.append({"artifact": _file(path, root),
            "provenance": "posthoc_diagnostic_not_target_admission",
            "candidate_body_raw_sha256": value.get("body_sha256"),
            "body_bytes": _number(value.get("bytes"), integer=True),
            "proxy_tokens": _number(value.get("proxy_tokens"), integer=True),
            "configured_proxy_ceiling": ceiling,
            "exceeds_proxy_ceiling": value.get("exceeds_proxy_ceiling") is True,
            "original_result_unchanged": value.get("original_result_unchanged") is True})
    return result


def summarize_writer(directory: Path, root: Path) -> dict:
    directory, root = directory.resolve(), root.resolve()
    issues = []
    request = _object(_read(directory / "request.json", root, issues, required=True))
    if request.get("schema") != "rsi-memory-v1.writer-config/v1":
        raise ValueError("not an independent writer campaign")
    variants = request.get("variants")
    if (not isinstance(variants, list) or not variants or len(variants) > 3
            or any(not isinstance(value, str) or value not in _VARIANTS for value in variants)
            or len(set(variants)) != len(variants)):
        raise ValueError("writer assignments must be finite and unique")
    sealed, source = _sealed_inputs(directory, root, request, issues)
    terminal = _object(_read(directory / "terminal.json", root, issues))
    report = _object(_read(directory / "writers/writer-report.json", root, issues))
    report_source_ok = (report.get("schema_version") == "memory-probe-independent-writer/v1"
                        and report.get("source_memory_sha256") == source["source_memory_canonical_sha256"]
                        and report.get("source_evidence_sha256") == source["source_evidence_raw_sha256"]
                        and report.get("coding_metrics") is False)
    rows = _objects(report.get("variants"))
    budget = _object(_read(directory / "budget-evidence.json", root, issues))
    records = []
    for variant in variants:
        matching = [row for row in rows if row.get("variant") == variant]
        if len(matching) > 1:
            issues.append({"code": "duplicate_writer_result_assignment", "variant": variant})
        row = matching[0] if len(matching) == 1 else {}
        telemetry_path = directory / "writers/work" / variant / "telemetry.json"
        telemetry = _object(_read(telemetry_path, root, issues))
        binding_path = telemetry_path.with_name("probe-binding.json")
        binding = _object(_read(binding_path, root, issues))
        phases = [phase for phase in _objects(telemetry.get("phases")) if phase.get("stage") == "diagnostic"]
        gateways = [_object(phase.get("gateway_runtime")) for phase in phases]
        model, effort, observed = _gateway_identity(gateways)
        observation = _object(row.get("observation"))
        output_path = directory / "writers" / f"{variant}.memory.txt"
        output = _file(output_path, root) if row.get("output_file") == f"{variant}.memory.txt" else None
        body_valid = bool(output) and output["sha256"] == observation.get("body_sha256")
        proxy = _number(observation.get("proxy_tokens"), integer=True)
        ceiling = _number(request.get("proxy_token_budget"), integer=True)
        lifecycle = row.get("cleanup_proven") is True and telemetry.get("cleanup_proven") is True
        source_match = observation.get("source_evidence_sha256") == source["source_evidence_raw_sha256"]
        format_status = "unknown"
        if sealed and report_source_ok and len(matching) == 1 and lifecycle and source_match:
            if (row.get("runtime_status") == "completed" and row.get("status") == "completed"
                    and observation.get("status") == "writer_output_valid" and body_valid
                    and observation.get("source_evidence_unchanged") is True
                    and proxy is not None and ceiling is not None and proxy <= ceiling
                    and output_path.stat().st_size == observation.get("body_bytes")):
                format_status = "pass"
            elif (row.get("runtime_status") == "completed" and row.get("status") == "failed"
                  and observation.get("status") == "writer_output_invalid"):
                format_status = "fail"
        diagnostics = _diagnostics(root, directory, variant, ceiling, issues)
        records.append({"variant": variant, "reported_status": row.get(
                "status", "result_unavailable" if telemetry else "not_started"),
            "runtime_status": row.get("runtime_status"), "format_status": format_status,
            "collector_status": observation.get("status"), "cleanup_proven": lifecycle,
            "actual_model": model, "actual_effort": effort, **observed,
            "runtime_run_id": _text(_object(binding.get("run")).get("run_id")),
            "runtime_binding": _file(binding_path, root),
            "phase_usage": _phase_records(
                directory.relative_to(root).as_posix() + "/" + variant, "independent_writer", telemetry),
            "session_id": _text(telemetry.get("session_id")) or _text(observation.get("session_id")),
            "proxy_tokens": proxy, "proxy_ceiling": ceiling,
            "published_output_raw_sha256": output["sha256"] if output else None,
            "published_output": output, "posthoc_diagnostics": diagnostics,
            "phase_seconds": _complete_sum([_number(phase.get("elapsed_seconds")) for phase in phases]),
            "elapsed_seconds": _number(row.get("elapsed_seconds")),
            "usage": {key: _complete_sum([_number(gateway.get(key), integer=key != "cost_usd")
                         if gateway.get("status") == "observed" else None for gateway in gateways])
                      for key in ("model_request_count", "input_tokens", "output_tokens", "cost_usd")},
            "telemetry": _file(telemetry_path, root), "coding_metrics": False,
            "semantic_faithfulness": "not_automatically_certified", "memory_efficacy": "not_evaluated",
            "target_memory_admission": "not_performed_by_writer"})
    counts = Counter(row["format_status"] for row in records)
    sessions = [row["session_id"] for row in records if row["session_id"]]
    return {"campaign": directory.relative_to(root).as_posix(), "terminal_status": terminal.get("status", "unknown"),
        "campaign_elapsed_seconds": _number(terminal.get("elapsed_seconds")),
        "reported_all_outputs_format_valid": terminal.get("all_outputs_format_valid"),
        "sealed_inputs_verified": sealed, "source": source, "assigned_writers": len(records),
        "format_passed": counts["pass"], "format_rejected": counts["fail"], "format_unknown": counts["unknown"],
        "distinct_observed_sessions": len(set(sessions)), "session_ids_complete": len(sessions) == len(records),
        "session_reuse_observed": len(set(sessions)) != len(sessions),
        "budget_evidence": budget, "budget_comparability_across_campaigns": "not_assessed",
        "records": records, "issues": issues, "coding_metrics": False,
        "semantic_faithfulness": "not_automatically_certified", "memory_efficacy": "not_evaluated"}


def build_writer_report(root: Path) -> dict:
    root = root.resolve()
    campaigns = [summarize_writer(path.parent, root) for path in sorted((root / "writers").glob("*/request.json"))
                 if _object(_read(path, root, [])).get("schema") == "rsi-memory-v1.writer-config/v1"]
    records = [row for campaign in campaigns for row in campaign["records"]]
    return {"schema": SCHEMA, "generated_at": datetime.now(timezone.utc).isoformat(),
        "campaign_count": len(campaigns), "assigned_writers": len(records),
        "format_passed": sum(row["format_status"] == "pass" for row in records),
        "format_rejected": sum(row["format_status"] == "fail" for row in records),
        "format_unknown": sum(row["format_status"] == "unknown" for row in records),
        "usage": {key: _metric([row["usage"][key] for row in records])
                  for key in ("model_request_count", "input_tokens", "output_tokens", "cost_usd")},
        "interpretation": "Independent source-only writer format ledger. Not coding success, "
            "memory efficacy, factual certification, RSI, or target-lineage admission. "
            "Original card canonical hashes and writer body raw hashes are different identities.",
        "campaigns": campaigns}


def render_writer_markdown(report: dict) -> str:
    lines = ["**独立 writer 账本：格式验证与用量**", "",
        f"Campaign {report['campaign_count']}；预定 writer {report['assigned_writers']}；"
        f"格式合法 {report['format_passed']}、拒绝 {report['format_rejected']}、未知 {report['format_unknown']}。", "",
        "格式通过不代表代码任务成功、经验真实完整或迁移收益，也不自动获得 target 准入。"
        "writer 使用同一 source-only 历史；原始 source card 的 canonical SHA 与新正文 raw SHA 分别保留。", "",
        "| Campaign / variant | 实测模型 / effort | 格式 | proxy / 上限 | 请求 | 正文 raw SHA |",
        "|---|---|---|---:|---:|---|"]
    for campaign in report["campaigns"]:
        for row in campaign["records"]:
            proxy = row["proxy_tokens"]
            raw_hash = row["published_output_raw_sha256"]
            if proxy is None and row["posthoc_diagnostics"]:
                proxy = row["posthoc_diagnostics"][0]["proxy_tokens"]
                raw_hash = row["posthoc_diagnostics"][0]["candidate_body_raw_sha256"]
            status = {"pass": "合法", "fail": "拒绝", "unknown": "未知"}[row["format_status"]]
            lines.append(f"| {campaign['campaign']}/{row['variant']} | {row['actual_model']} / "
                f"{row['actual_effort'] or '未知'} | {status} | {proxy if proxy is not None else '未知'} / "
                f"{row['proxy_ceiling']} | {row['usage']['model_request_count']} | {(raw_hash or '未知')[:12]} |")
        elapsed = campaign["campaign_elapsed_seconds"]
        elapsed_text = f"{elapsed:.2f}" if elapsed is not None else "未知"
        lines.extend(["", f"{campaign['campaign']}：campaign 状态 {campaign['terminal_status']}；"
            f"campaign 耗时 {elapsed_text} 秒；"
            f"原始 source card canonical SHA `{campaign['source']['source_memory_canonical_sha256']}`。"])
    lines.extend(["", "拒绝正文的长度/hash 来自独立保留的事后诊断，未重读 private snapshot，"
                  "也未将拒绝正文当作已发布记忆。完整 hash、证据来源和缺失用量见 writer-ledger.json。", ""])
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path("artifacts/rsi-memory-v1"))
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    report = build_writer_report(args.root)
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "writer-ledger.json").write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n")
    (args.output / "writer-ledger.zh.md").write_text(render_writer_markdown(report))
    print(json.dumps({key: report[key] for key in ("campaign_count", "assigned_writers", "format_passed", "format_rejected", "format_unknown")}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
