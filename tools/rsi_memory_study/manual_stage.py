"""Stage binding for verifiable manual excerpts and their empty-history control."""
from __future__ import annotations

import hashlib
import json

from agent_memory_lab.experiment_orchestrator import memory_probe_writer_evidence as safe
from agent_memory_lab.experiment_orchestrator.memory_probe_memory import SourceValidatedMemory, read_memory_card
from tools.rsi_memory_study.source_evidence import _allowlist, build_source_evidence


_HELPERS = ("manual_stage.py", "manual_memory.py", "source_tools_evidence.py")


def _memory(row):
    memory = row.get("memory")
    if memory is None:
        return {}
    if type(memory) is not dict:
        raise ValueError("manual memory provenance must be an object")
    return memory


def is_manual(row):
    return "memory_control" in row or "manual" in _memory(row)


def validate_manual(row):
    control = row.get("memory_control")
    memory = _memory(row)
    manual = memory.get("manual")
    if control is not None:
        if (row["role"] == "source" or row["arm"] != "none" or memory
                or type(control) is not dict or set(control) != {"variant_id", "applicability_prefix"}
                or control["variant_id"] != "manual-selected-source-v1.empty"
                or control["applicability_prefix"] is not True):
            raise ValueError("empty history control cannot carry source memory")
    if manual is not None:
        required = {"selection", "production_allowlist", "max_bytes", "max_tokens", "source_evidence_sha256"}
        if (row["role"] == "source" or row["arm"] not in ("matched", "mismatched")
                or "render" in memory or type(manual) is not dict
                or not required <= manual.keys() or set(manual) - required - {"public_tools"}):
            raise ValueError("manual memory must select one original source history")
        if type(manual["production_allowlist"]) is not list:
            raise ValueError("manual source needs a production allowlist")
        _allowlist(tuple(manual["production_allowlist"]))
        from tools.rsi_memory_study.run_stage import _artifact_pin
        _artifact_pin(manual["selection"], path_key="path",
                      prefix=("artifacts", "rsi-memory-v1", "source-evidence"))
        if (type(manual["max_bytes"]) is not int or not 256 <= manual["max_bytes"] <= 6000
                or type(manual["max_tokens"]) is not int or not 16 <= manual["max_tokens"] <= 1024
                or type(manual["source_evidence_sha256"]) is not str
                or not safe._HASH.fullmatch(manual["source_evidence_sha256"])):
            raise ValueError("manual source budgets or evidence pin are invalid")
        if "public_tools" in manual:
            tools = manual["public_tools"]
            if (type(tools) is not dict or set(tools) != {"trace_index_sha256"}
                    or type(tools["trace_index_sha256"]) is not str
                    or not safe._HASH.fullmatch(tools["trace_index_sha256"])):
                raise ValueError("manual public observations require an exact trace pin")
    if "memory_control" in row and control is None or "manual" in memory and manual is None:
        raise ValueError("manual condition cannot be null")


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _source_binding(row, card, audit, evidence=None):
    memory = _memory(row)
    if (type(card) is not SourceValidatedMemory or type(audit) is not dict
            or audit.get("schema_version") != "rsi-memory-v1.source-admission/v1"
            or audit.get("audience") != "harness_only_never_writer"
            or audit.get("arm") != row["arm"]
            or audit.get("target_scenario_id") != row["scenario_id"]
            or audit.get("target_task_id") != row["task_id"]
            or audit.get("source_task_id") != card.source_task_id
            or audit.get("source_revision") != card.source_revision
            or audit.get("source_memory_file") != memory["relative_path"]
            or audit.get("source_memory_sha256") != card.content_sha256
            or card.content_sha256 != memory["sha256"]
            or any(audit.get(key) is not True for key in (
                "source_target_passed", "source_regression_passed", "source_cleanup_proven",
                "source_capture_candidate_unchanged"))):
        raise ValueError("manual memory differs from original source admission")
    if evidence is not None:
        source = evidence["source"]
        if (source["scenario_id"] != audit["source_scenario_id"]
                or source["cell_id"] != audit["source_cell_id"]
                or source["run_id"] != audit["source_run_id"]
                or source["request_sha256"] != audit["source_request_sha256"]
                or source["stage_plan_sha256"] != audit["source_stage_plan_sha256"]
                or source["task_entry_snapshot_sha256"] != audit["source_task_entry_snapshot_sha256"]
                or evidence["attempts"][-1]["candidate_snapshot_sha256"]
                != audit["source_evaluated_snapshot_sha256"]):
            raise ValueError("manual source history differs from original admission")


def _render(card, evidence, selection, row, encode, tokenizer_id):
    from tools.rsi_memory_study.manual_memory import render_empty_memory_control, render_selected_source_memory
    if "memory_control" in row:
        return render_empty_memory_control(encode=encode, tokenizer_id=tokenizer_id)
    config = row["memory"]["manual"]
    return render_selected_source_memory(card, evidence, selection, encode=encode,
        expected_evidence_sha256=config["source_evidence_sha256"],
        tokenizer_id=tokenizer_id, max_bytes=config["max_bytes"], max_tokens=config["max_tokens"])


def freeze_manual_cell(output, row, card, audit, *, root, encode, helper_bytes, tokenizer_id):
    validate_manual(row)
    if not is_manual(row):
        raise ValueError("not a manual condition")
    directory = output / "memory-renders" / row["cell_id"]
    directory.mkdir(parents=True, exist_ok=False)
    files, evidence, selection = {}, None, None

    def write(name, raw):
        path = directory / name
        path.write_bytes(raw)
        files[path.relative_to(output).as_posix()] = _sha(raw)

    if "manual" in _memory(row):
        memory, config = row["memory"], row["memory"]["manual"]
        _source_binding(row, card, audit)
        source_root = root / memory["root"]
        matches = [cell for cell in safe._json(source_root, "cells.json")
                   if cell.get("cell_id") == audit["source_cell_id"]
                   and cell.get("run_id") == audit["source_run_id"]
                   and cell.get("memory_file") == audit["source_memory_file"]]
        if len(matches) != 1:
            raise ValueError("manual memory source is not unique")
        kwargs = {"production_allowlist": tuple(config["production_allowlist"]),
                  "expected_request_sha256": audit["source_request_sha256"]}
        if "public_tools" in config:
            from tools.rsi_memory_study.source_tools_evidence import build_source_evidence_with_tools
            evidence = build_source_evidence_with_tools(source_root, matches[0], **kwargs,
                expected_trace_index_sha256=config["public_tools"]["trace_index_sha256"],
                allow_legacy_task_bound_trace=False)
        else:
            evidence = build_source_evidence(source_root, matches[0], **kwargs)
        _source_binding(row, card, audit, evidence)
        evidence_raw = safe.canonical_writer_source_evidence_bytes(evidence)
        if _sha(evidence_raw) != config["source_evidence_sha256"]:
            raise ValueError("manual source evidence differs")
        selection_raw = safe._read(root, config["selection"]["path"], safe.MAX_JSON_BYTES)
        if _sha(selection_raw) != config["selection"]["sha256"]:
            raise ValueError("manual selection differs")
        selection = safe._json(root, config["selection"]["path"])
        write("source-evidence.json", evidence_raw)
        write("selection.json", selection_raw)
        card_raw = safe._read(source_root, memory["relative_path"], safe.MAX_JSON_BYTES)
        if read_memory_card(source_root, memory["relative_path"]) != card:
            raise ValueError("manual source card changed after admission")
        write("original-card.json", card_raw)
    elif card is not None or audit is not None:
        raise ValueError("empty control acquired history")
    rendered = _render(card, evidence, selection, row, encode, tokenizer_id)
    if rendered.renderer_sha256 != _sha(helper_bytes["manual_memory.py"]):
        raise ValueError("manual renderer differs from archived helper")
    write("body.txt", rendered.body.encode())
    body_path = (directory / "body.txt").relative_to(output).as_posix()
    metadata = rendered.to_dict()
    del metadata["body"]
    manifest = {"schema": "rsi-memory-v1.manual-stage-render/v1", "cell": row,
        "mechanism_id": rendered.mechanism_id, "source_memory_sha256": card.content_sha256 if card else None,
        "body_sha256": _sha(rendered.body.encode()), "body_path": body_path,
        "body_file_sha256": _sha(rendered.body.encode()), "tokenizer_id": tokenizer_id,
        "proxy_tokens": len(encode(rendered.body)), "byte_count": len(rendered.body.encode()),
        "procedure_sha256": rendered.procedure_sha256, "render_metadata": metadata,
        "renderer_helper": "manual_memory.py", "renderer_sha256": rendered.renderer_sha256,
        "source_memory_file_sha256": files.get(body_path.replace("body.txt", "original-card.json")),
        "files": files, "helpers": {name: _sha(helper_bytes[name]) for name in _HELPERS}}
    if evidence is not None:
        evidence_path = (directory / "source-evidence.json").relative_to(output).as_posix()
        selection_path = (directory / "selection.json").relative_to(output).as_posix()
        manifest.update(source_evidence_path=evidence_path,
                        source_evidence_sha256=files[evidence_path],
                        selection_path=selection_path, selection_file_sha256=files[selection_path])
    manifest_path = (directory / "manifest.json").relative_to(output).as_posix()
    raw = (json.dumps(manifest, sort_keys=True, indent=2) + "\n").encode()
    (output / manifest_path).write_bytes(raw)
    entry = {**{k: manifest[k] for k in ("mechanism_id", "source_memory_sha256", "body_sha256",
                                      "body_path", "body_file_sha256")},
            "renderer_kind": "verified_manual_source_selection", "manifest_path": manifest_path,
            "manifest_sha256": _sha(raw)}
    if evidence is not None:
        entry.update(source_evidence_path=manifest["source_evidence_path"],
                     source_evidence_sha256=manifest["source_evidence_sha256"])
    return entry


def require_manual_cell(output, entry, row, audit, *, root, encode):
    validate_manual(row)
    directory = "memory-renders/" + row["cell_id"]
    if (not is_manual(row) or entry["manifest_path"] != directory + "/manifest.json"
            or entry["renderer_kind"] != "verified_manual_source_selection"):
        raise ValueError("manual render does not match its assigned condition")
    raw = safe._read(output, entry["manifest_path"], safe.MAX_JSON_BYTES)
    if _sha(raw) != entry["manifest_sha256"]:
        raise ValueError("manual render manifest changed")
    manifest = json.loads(raw)
    if (manifest["schema"] != "rsi-memory-v1.manual-stage-render/v1"
            or manifest["cell"] != row or set(manifest["helpers"]) != set(_HELPERS)
            or manifest["renderer_helper"] != "manual_memory.py"
            or manifest["renderer_sha256"] != manifest["helpers"]["manual_memory.py"]
            or manifest["body_path"] != directory + "/body.txt"):
        raise ValueError("manual assignment changed")
    expected_files = {directory + "/body.txt"}
    if "manual" in _memory(row):
        expected_files.update(directory + "/" + name for name in (
            "original-card.json", "selection.json", "source-evidence.json"))
    if set(manifest["files"]) != expected_files:
        raise ValueError("manual render has unexpected history or missing inputs")
    for name, digest in manifest["files"].items():
        if _sha(safe._read(output, name, safe.MAX_EVIDENCE_BYTES)) != digest:
            raise ValueError("manual render input changed")
    for name, digest in manifest["helpers"].items():
        if _sha(safe._read(output, name, safe.MAX_FILE_BYTES)) != digest:
            raise ValueError("manual render helper changed")
    card, evidence, selection = None, None, None
    if "manual" in _memory(row):
        memory, config = row["memory"], row["memory"]["manual"]
        card = read_memory_card(output, directory + "/original-card.json")
        live_raw = safe._read(root / memory["root"], memory["relative_path"], safe.MAX_JSON_BYTES)
        _source_binding(row, card, audit)
        if (_sha(live_raw) != manifest["files"][directory + "/original-card.json"]
                or manifest["source_memory_file_sha256"] != _sha(live_raw)):
            raise ValueError("manual original source differs")
        if (manifest["files"][directory + "/selection.json"] != config["selection"]["sha256"]
                or manifest["files"][directory + "/source-evidence.json"] != config["source_evidence_sha256"]):
            raise ValueError("manual evidence or selection pins differ")
        evidence = json.loads(safe._read(output, directory + "/source-evidence.json", safe.MAX_EVIDENCE_BYTES))
        selection = safe._json(output, directory + "/selection.json")
        _source_binding(row, card, audit, evidence)
        if (manifest["source_evidence_path"] != directory + "/source-evidence.json"
                or manifest["source_evidence_sha256"] != config["source_evidence_sha256"]
                or entry["source_evidence_path"] != manifest["source_evidence_path"]
                or entry["source_evidence_sha256"] != config["source_evidence_sha256"]
                or manifest["selection_path"] != directory + "/selection.json"
                or manifest["selection_file_sha256"] != config["selection"]["sha256"]
                or _sha(safe._read(root, config["selection"]["path"], safe.MAX_JSON_BYTES))
                != config["selection"]["sha256"]):
            raise ValueError("manual evidence or selection file commitment differs")
    elif audit is not None:
        raise ValueError("empty control acquired source admission")
    elif (manifest["source_memory_file_sha256"] is not None
            or any(key in manifest or key in entry for key in (
                "source_evidence_path", "source_evidence_sha256", "selection_path", "selection_file_sha256"))):
        raise ValueError("empty control acquired history commitments")
    rendered = _render(card, evidence, selection, row, encode, manifest["tokenizer_id"])
    body = safe._read(output, entry["body_path"], 6000).decode()
    metadata = rendered.to_dict()
    del metadata["body"]
    if (rendered.body != body or _sha(body.encode()) != entry["body_sha256"]
            or rendered.mechanism_id != entry["mechanism_id"]
            or rendered.source_memory_sha256 != entry["source_memory_sha256"]
            or manifest["render_metadata"] != json.loads(json.dumps(metadata))
            or rendered.procedure_sha256 != manifest["procedure_sha256"]
            or manifest["proxy_tokens"] != len(encode(body))
            or manifest["byte_count"] != len(body.encode())
            or any(entry[key] != manifest[key] for key in ("mechanism_id", "source_memory_sha256",
                "body_sha256", "body_path", "body_file_sha256"))):
        raise ValueError("manual body is not the exact reconstructed source selection")
    return body
