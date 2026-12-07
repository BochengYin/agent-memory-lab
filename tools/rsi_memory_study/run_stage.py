"""Run one sealed diagnostic stage using the existing isolated probe runtime.

The JSON configuration is frozen before provider admission. Completed artifacts
are never overwritten, and an interrupted stage requires a separate identity.
This is not formal benchmark dispatch or a claim of memory effectiveness.
"""

from __future__ import annotations

import argparse
from dataclasses import asdict, replace
import hashlib
import json
from pathlib import Path
import time

from agent_memory_lab.experiment_orchestrator.memory_probe_application import (
    _implementation_manifest, _write_json,
)
from agent_memory_lab.experiment_orchestrator.memory_probe_memory import (
    MEMORY_SCHEMA, _decode_json as _decode_memory_json, render_memory_prompt,
)
from agent_memory_lab.experiment_orchestrator.memory_probe_study_run import Study
from agent_memory_lab.experiment_orchestrator.memory_probe_protocol import ProbeTask
from agent_memory_lab.experiment_orchestrator import memory_probe_writer_evidence as source_safe
from tools.rsi_memory_study.profiles import build_rsi_profile, get_profile_spec
from tools.rsi_memory_study.diagnostics import DiagnosticAgent
from tools.rsi_memory_study.mechanisms import VARIANT_IDS, render_memory_variant
from tools.rsi_memory_study.source_evidence import (
    _allowlist, admit_source_memory, build_source_evidence,
)
from tools.rsi_memory_study.source_trace import SourceTraceWrapper
from tools.rsi_memory_study.lesson_stage import (
    LESSON_VARIANT_IDS, is_lesson_memory, validate_lesson_memory, freeze_lesson_cell,
    require_lesson_cell,
)


ROOT = Path(__file__).resolve().parents[2]
TOKENIZER_ID = "tiktoken-0.9.0/o200k_base-proxy-not-provider-billing"


def canonical_hash(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False, allow_nan=False).encode()).hexdigest()


def cell_reservation_seconds(config: dict, cell: dict) -> int:
    """Reserve diagnostics, ALL evaluator invocations, capture and lifecycle work."""
    diagnostic = config["source_seconds"] if cell["role"] == "source" else config["reader_seconds"]
    attempts = config["source_attempts"] if cell["role"] == "source" else 1
    # Target and regression share this whole-phase cap (including overhead).
    # Reserve the complete phase for every possible submitted candidate.
    evaluation = config["evaluation_seconds"]
    capture = 90 if cell["role"] == "source" else 0
    return attempts * (diagnostic + evaluation) + capture + 240


def require_frozen_code(helper_bytes: dict[str, bytes], implementation: dict | None = None,
                        *, archive_root: Path | None = None) -> None:
    for name, expected in helper_bytes.items():
        if Path(__file__).with_name(name).read_bytes() != expected:
            raise ValueError("RSI execution helper changed after sealing; use a new stage")
        if (archive_root is not None
                and source_safe._read(archive_root, name, source_safe.MAX_FILE_BYTES) != expected):
            raise ValueError("archived RSI execution helper changed after sealing")
    if implementation is not None and _implementation_manifest() != implementation:
        raise ValueError("probe implementation changed after sealing; use a new stage")


def _artifact_pin(value: dict, *, path_key: str, prefix: tuple[str, ...]) -> None:
    if type(value) is not dict or set(value) != {path_key, "sha256"}:
        raise ValueError("artifact provenance requires an exact path and hash")
    path, digest = value[path_key], value["sha256"]
    if (type(path) is not str or "\\" in path or not path
            or Path(path).as_posix() != path or Path(path).is_absolute()
            or ".." in Path(path).parts or Path(path).parts[:len(prefix)] != prefix
            or len(Path(path).parts) <= len(prefix)
            or type(digest) is not str or not source_safe._HASH.fullmatch(digest)):
        raise ValueError("artifact path or content pin is invalid")


def declared_edges_bytes(config: dict) -> bytes:
    """Read a caller-pinned harness descriptor; its contents never enter a prompt."""
    declaration = config.get("declared_edges")
    if declaration is None:
        return source_safe._read(ROOT, "artifacts/rsi-memory-v1/discovery/task-candidates.json",
                                 source_safe.MAX_JSON_BYTES)
    _artifact_pin(declaration, path_key="path", prefix=("artifacts", "rsi-memory-v1", "discovery"))
    raw = source_safe._read(ROOT, declaration["path"], source_safe.MAX_JSON_BYTES)
    if hashlib.sha256(raw).hexdigest() != declaration["sha256"]:
        raise ValueError("declared edges descriptor changed")
    return raw


def source_package_proof(config: dict) -> dict | None:
    """Admit an explicitly authored, qualified source before constructing a runtime."""
    if "source_package" not in config:
        return None
    from tools.rsi_memory_study.source_evidence import verify_authored_source_package
    first = config["cells"][0]
    proof = verify_authored_source_package(config["source_package"],
        expected_scenario_id=first["scenario_id"], expected_task_id=first["task_id"])
    if any(row["role"] != "source" or row["scenario_id"] != proof["scenario_id"]
           or row["task_id"] != proof["task_id"] for row in config["cells"]):
        raise ValueError("authored source package must cover every source cell exactly")
    return proof


def bind_source_package(study, output: Path, config: dict, proof: dict):
    """Bind one qualified package through existing backend injections, with a frozen copy.

    The virtual store contains exactly one admitted identity. Only its task
    projection and public specification reach the normal materializer; lineage,
    qualification, and descriptor data remain harness-side.
    """
    from agent_memory_lab.experiment_orchestrator.memory_probe_scenarios import (
        load_probe_task, probe_task_content_sha256,
    )
    from tools.rsi_memory_study.equality_curriculum import verify_curriculum_package

    config_hash = canonical_hash(config)
    proof = json.loads(json.dumps(proof, sort_keys=True, allow_nan=False))
    original = ROOT / config["source_package"]["root"]
    seal_hash = config["source_package"]["seal_sha256"]
    archive = output / "source-package"
    archive.mkdir()
    seal_raw = source_safe._read(original, "package-seal.json", source_safe.MAX_JSON_BYTES)
    seal = json.loads(seal_raw)
    frozen = {"package-seal.json": seal_raw,
              "qualification/result.json": source_safe._read(
                  original, "qualification/result.json", source_safe.MAX_JSON_BYTES)}
    for name in seal["files"]:
        limit = source_safe.MAX_TREE_BYTES if name.endswith("repository.bundle") else source_safe.MAX_FILE_BYTES
        frozen[name] = source_safe._read(original, name, limit)
    for name, raw in frozen.items():
        path = archive / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
    _, requirements = verify_curriculum_package(archive, seal_hash)
    if hashlib.sha256(frozen["qualification/result.json"]).hexdigest() != proof["qualification_result_sha256"]:
        raise ValueError("authored qualification changed during runtime binding")
    virtual_store = output / "source-package-store"
    scenario_id, task_id = proof["scenario_id"], proof["task_id"]
    projection = load_probe_task(archive / "scenario", task_id)
    projection_hash = probe_task_content_sha256(projection)

    def require_archive():
        for name, raw in frozen.items():
            limit = source_safe.MAX_TREE_BYTES if name.endswith("repository.bundle") else source_safe.MAX_FILE_BYTES
            if source_safe._read(archive, name, limit) != raw:
                raise ValueError("archived authored source package changed after sealing")

    def loader(path, coding_task_id):
        if Path(path) != virtual_store / scenario_id or coding_task_id != task_id:
            raise ValueError("authored source loader cannot load another task or scenario")
        require_archive()
        task = load_probe_task(archive / "scenario", task_id)
        if probe_task_content_sha256(task) != projection_hash:
            raise ValueError("authored source projection changed")
        return task

    def catalog_builder(catalog, original_id, task):
        if (original_id != scenario_id or probe_task_content_sha256(task) != projection_hash
                or catalog.content_sha256 != requirements["parent_catalog_sha256"]
                or catalog.evaluator_id != requirements["evaluator_id"]
                or catalog.configuration_sha256 != requirements["evaluator_configuration_sha256"]):
            raise ValueError("authored source parent catalog or projection differs")
        matches = [route for route in catalog.routes
                   if route.binding_id == requirements["parent_binding_id"]
                   and route.scenario_id == requirements["parent_scenario_id"]
                   and requirements["parent_repository_revision"] in route.repository_revisions]
        if len(matches) != 1:
            raise ValueError("authored source needs exactly one parent evaluator route")
        route = matches[0]
        if (route.image.image_reference != requirements["image_reference"]
                or route.image.image_content_id != requirements["image_content_id"]
                or asdict(route.resources) != requirements["resources"]
                or task.coding_tasks[0].repository_source.revision != requirements["repository_revision"]):
            raise ValueError("authored source evaluator image, resources, or revision differs")
        commitment = {"schema": "rsi-memory-v1.authored-source-catalog/v1",
            "package_seal_sha256": seal_hash, "parent_catalog_sha256": catalog.content_sha256,
            "projection_sha256": projection_hash, "requirements": requirements}
        identity = "rsi-curriculum-" + canonical_hash(commitment)[:16]
        route = replace(route, binding_id=identity, scenario_id=task.scenario_id,
                        repository_revisions=(requirements["repository_revision"],))
        return replace(catalog, catalog_id=identity, content_sha256=canonical_hash(commitment), routes=(route,))

    study.backend.scenario_store = virtual_store
    study.backend.scenario_loader = loader
    study.backend.catalog_builder = catalog_builder
    # Exercise the exact frozen mapping without admitting any solver/provider.
    catalog_builder(study.backend.spec.evaluator.catalog, scenario_id,
                    loader(virtual_store / scenario_id, task_id))
    _write_json(output / "source-package-admission.json", proof)
    admission_raw = (output / "source-package-admission.json").read_bytes()

    def require_frozen_package():
        if (canonical_hash(config) != config_hash
                or study.backend.scenario_store != virtual_store or study.backend.scenario_loader is not loader
                or study.backend.catalog_builder is not catalog_builder
                or source_package_proof(config) != proof
                or source_safe._read(output, "source-package-admission.json", source_safe.MAX_JSON_BYTES) != admission_raw):
            raise ValueError("authored source admission or runtime binding changed after sealing")
        require_archive()
        catalog_builder(study.backend.spec.evaluator.catalog, scenario_id,
                        loader(virtual_store / scenario_id, task_id))
    return require_frozen_package, hashlib.sha256(admission_raw).hexdigest()


def _validate_render_config(render: dict) -> None:
    keys = {"variant_id", "production_allowlist", "max_bytes", "max_tokens",
            "source_evidence_sha256"}
    if type(render) is not dict or set(render) != keys:
        raise ValueError("memory render requires exact variant/allowlist/ceilings/evidence hash")
    if render["variant_id"] not in VARIANT_IDS:
        raise ValueError("unsupported finite memory render variant")
    if type(render["production_allowlist"]) is not list:
        raise ValueError("memory render requires a production allowlist")
    _allowlist(tuple(render["production_allowlist"]))
    # Keep the existing study memory byte budget. The token count is the
    # frozen Study proxy, not provider billing or an expansion of agent budget.
    if (type(render["max_bytes"]) is not int or not 256 <= render["max_bytes"] <= 6000
            or type(render["max_tokens"]) is not int or not 16 <= render["max_tokens"] <= 16384):
        raise ValueError("memory render ceilings exceed the bounded study budget")
    if not isinstance(render["source_evidence_sha256"], str) or not source_safe._HASH.fullmatch(
            render["source_evidence_sha256"]):
        raise ValueError("memory render source evidence must be content pinned")


def freeze_memory_renders(output: Path, rows: list[dict], memories: dict,
                          admissions: dict, *, encode, helper_bytes: dict[str, bytes],
                          tokenizer_id: str = TOKENIZER_ID) -> bytes:
    """Freeze bodies separately from admitted cards; never mint a new card.

    This runs before stage sealing or any cell. The source-only exporter is
    rederived from the unique cell named by admission, not from caller prose.
    Assignments stay byte-equivalent to the request's original rows.
    """
    index = {"schema": "rsi-memory-v1.memory-renders/v1", "cells": {},
             "memory_admissions_sha256": hashlib.sha256(
                 (output / "memory-admissions.json").read_bytes()).hexdigest(),
             "discovery_descriptor_sha256": hashlib.sha256(
                 (output / "discovery-descriptor.json").read_bytes()).hexdigest()}
    for row in rows:
        cell_id = row["cell_id"]
        card = memories.get(cell_id)
        if is_lesson_memory(row.get("memory")):
            index["cells"][cell_id] = freeze_lesson_cell(output, row, card, admissions[cell_id],
                root=ROOT, encode=encode, helper_bytes=helper_bytes, tokenizer_id=tokenizer_id)
            continue
        if "memory_control" in row or "manual" in (row.get("memory") or {}):
            from tools.rsi_memory_study.manual_stage import freeze_manual_cell
            index["cells"][cell_id] = freeze_manual_cell(
                output, row, card, admissions.get(cell_id), root=ROOT, encode=encode,
                helper_bytes=helper_bytes, tokenizer_id=tokenizer_id)
            continue
        if card is None:
            if row.get("memory") is not None or cell_id in admissions:
                raise ValueError("memory body requires an admitted original source card")
            index["cells"][cell_id] = {"mechanism_id": "none", "body_sha256": None,
                                        "source_memory_sha256": None}
            continue
        if row["role"] == "source" or row["arm"] not in ("matched", "mismatched"):
            raise ValueError("source or none cell cannot receive a rendered memory")
        provenance = row["memory"]
        audit = admissions[cell_id]
        source_root = ROOT / provenance["root"]
        if (audit["source_memory_file"] != provenance["relative_path"]
                or audit["source_memory_sha256"] != card.content_sha256
                or card.content_sha256 != provenance["sha256"]):
            raise ValueError("rendered memory differs from original source admission")
        card_raw = source_safe._read(source_root, provenance["relative_path"], source_safe.MAX_JSON_BYTES)
        card_document = _decode_memory_json(card_raw)
        if (type(card_document) is not dict
                or set(card_document) != {"schema", "content_sha256", "card"}
                or card_document["schema"] != MEMORY_SCHEMA
                or card_document["content_sha256"] != card.content_sha256
                or card_document["card"] != card.to_dict()):
            raise ValueError("source card file changed after admission")
        evidence_raw = None
        render_config = provenance.get("render")
        if render_config is None:
            body = render_memory_prompt(card)
            metadata = {"variant_id": "original-card-v1", "tokenizer_id": tokenizer_id,
                        "token_count_kind": "caller_frozen_proxy_not_provider_billing",
                        "proxy_tokens": len(encode(body)), "byte_count": len(body.encode("utf-8")),
                        "truncated": False}
            renderer_kind, renderer_helper = "native_original_card_prompt", "run_stage.py"
        else:
            _validate_render_config(render_config)
            cells = source_safe._json(source_root, "cells.json")
            matches = [cell for cell in cells if cell.get("cell_id") == audit["source_cell_id"]
                       and cell.get("run_id") == audit["source_run_id"]
                       and cell.get("memory_file") == audit["source_memory_file"]]
            if len(matches) != 1:
                raise ValueError("render source must be the unique admitted source cell and run")
            evidence = build_source_evidence(
                source_root, matches[0],
                production_allowlist=tuple(render_config["production_allowlist"]),
                expected_request_sha256=audit["source_request_sha256"],
            )
            source = evidence["source"]
            if (source["cell_id"] != audit["source_cell_id"]
                    or source["run_id"] != audit["source_run_id"]
                    or source["stage_plan_sha256"] != audit["source_stage_plan_sha256"]
                    or source["task_entry_snapshot_sha256"] != audit["source_task_entry_snapshot_sha256"]
                    or evidence["attempts"][-1]["candidate_snapshot_sha256"]
                    != audit["source_evaluated_snapshot_sha256"]):
                raise ValueError("render source history differs from original admission")
            evidence_raw = source_safe.canonical_writer_source_evidence_bytes(evidence)
            rendered = render_memory_variant(
                card, evidence, variant_id=render_config["variant_id"], encode=encode,
                tokenizer_id=tokenizer_id, max_bytes=render_config["max_bytes"],
                max_tokens=render_config["max_tokens"],
                expected_evidence_sha256=render_config["source_evidence_sha256"],
            )
            body = rendered.body
            metadata = rendered.to_dict()
            del metadata["body"]
            renderer_kind, renderer_helper = "verified_source_renderer", "mechanisms.py"
            if rendered.renderer_sha256 != hashlib.sha256(helper_bytes[renderer_helper]).hexdigest():
                raise ValueError("source renderer differs from archived helper")
        directory = output / "memory-renders" / cell_id
        directory.mkdir(parents=True, exist_ok=False)
        body_raw = body.encode("utf-8")
        body_hash = hashlib.sha256(body_raw).hexdigest()
        body_path = (directory / "body.txt").relative_to(output).as_posix()
        (output / body_path).write_bytes(body_raw)
        manifest = {
            "schema": "rsi-memory-v1.memory-render-manifest/v1", "cell_id": cell_id,
            "mechanism_id": metadata["variant_id"], "renderer_kind": renderer_kind,
            "renderer_helper": renderer_helper,
            "renderer_sha256": hashlib.sha256(helper_bytes[renderer_helper]).hexdigest(),
            "source_memory_sha256": card.content_sha256,
            "source_memory_file_sha256": hashlib.sha256(card_raw).hexdigest(),
            "body_sha256": body_hash, "body_path": body_path,
            "body_file_sha256": body_hash, "tokenizer_id": tokenizer_id,
            "proxy_tokens": metadata["proxy_tokens"], "byte_count": len(body_raw),
            "render_config": render_config, "render_metadata": metadata,
            "interpretation": "Source-only manual rendering; no efficacy or RSI claim. Card content and body hashes are distinct commitments.",
        }
        entry = {key: manifest[key] for key in ("mechanism_id", "source_memory_sha256",
                                                "body_sha256", "body_path", "body_file_sha256")}
        if evidence_raw is not None:
            path = (directory / "source-evidence.json").relative_to(output).as_posix()
            (output / path).write_bytes(evidence_raw)
            for document in (manifest, entry):
                document.update(source_evidence_path=path,
                                source_evidence_sha256=hashlib.sha256(evidence_raw).hexdigest())
        manifest_path = (directory / "manifest.json").relative_to(output).as_posix()
        _write_json(output / manifest_path, manifest)
        entry.update(manifest_path=manifest_path,
                     manifest_sha256=hashlib.sha256((output / manifest_path).read_bytes()).hexdigest())
        index["cells"][cell_id] = entry
    _write_json(output / "memory-renders.json", index)
    return (output / "memory-renders.json").read_bytes()


def require_frozen_memory_renders(output: Path, frozen_index: bytes, rows: list[dict], *, encode) -> dict:
    """Recheck every archived input and exact body before each cell admission."""
    if source_safe._read(output, "memory-renders.json", source_safe.MAX_JSON_BYTES) != frozen_index:
        raise ValueError("memory render index changed after sealing")
    index = json.loads(frozen_index)
    for name, key in (("memory-admissions.json", "memory_admissions_sha256"),
                      ("discovery-descriptor.json", "discovery_descriptor_sha256")):
        if hashlib.sha256(source_safe._read(output, name, source_safe.MAX_JSON_BYTES)).hexdigest() != index[key]:
            raise ValueError("memory admission or descriptor changed after sealing")
    admissions = source_safe._json(output, "memory-admissions.json")
    bodies = {}
    for row in rows:
        cell_id = row["cell_id"]
        entry = index["cells"][cell_id]
        if is_lesson_memory(row.get("memory")):
            bodies[cell_id] = require_lesson_cell(output, row, entry, admissions[cell_id],
                root=ROOT, encode=encode, tokenizer_id=TOKENIZER_ID)
            continue
        if "memory_control" in row or "manual" in (row.get("memory") or {}):
            from tools.rsi_memory_study.manual_stage import require_manual_cell
            bodies[cell_id] = require_manual_cell(output, entry, row, admissions.get(cell_id),
                                                  root=ROOT, encode=encode)
            continue
        if row.get("memory") is None:
            if entry != {"mechanism_id": "none", "body_sha256": None, "source_memory_sha256": None}:
                raise ValueError("unconditioned cell acquired a memory render")
            bodies[cell_id] = None
            continue
        raw = source_safe._read(output, entry["manifest_path"], source_safe.MAX_JSON_BYTES)
        if hashlib.sha256(raw).hexdigest() != entry["manifest_sha256"]:
            raise ValueError("memory render manifest changed after sealing")
        manifest = json.loads(raw)
        provenance = row["memory"]
        card_raw = source_safe._read(ROOT / provenance["root"], provenance["relative_path"],
                                     source_safe.MAX_JSON_BYTES)
        body_raw = source_safe._read(output, entry["body_path"], 6000)
        body = body_raw.decode("utf-8")
        renderer_helpers = {"native_original_card_prompt": "run_stage.py",
                            "verified_source_renderer": "mechanisms.py"}
        helper = renderer_helpers.get(manifest["renderer_kind"])
        if (manifest["cell_id"] != cell_id or manifest["renderer_helper"] != helper
                or helper is None or manifest["mechanism_id"] not in VARIANT_IDS
                or manifest["render_config"] != provenance.get("render")
                or manifest["mechanism_id"] != (provenance["render"]["variant_id"]
                    if "render" in provenance else "original-card-v1")
                or any(manifest[key] != entry[key] for key in (
                    "mechanism_id", "source_memory_sha256", "body_sha256", "body_path", "body_file_sha256"))
                or manifest["source_memory_sha256"] != provenance["sha256"]
                or manifest["source_memory_sha256"] != admissions[cell_id]["source_memory_sha256"]
                or manifest["source_memory_file_sha256"] != hashlib.sha256(card_raw).hexdigest()
                or manifest["renderer_sha256"] != hashlib.sha256(
                    source_safe._read(output, helper, source_safe.MAX_FILE_BYTES)).hexdigest()
                or manifest["body_sha256"] != hashlib.sha256(body_raw).hexdigest()
                or manifest["byte_count"] != len(body_raw)
                or manifest["proxy_tokens"] != len(encode(body))):
            raise ValueError("memory render no longer matches its sealed body or source")
        if "render" in provenance:
            evidence_raw = source_safe._read(output, entry["source_evidence_path"], source_safe.MAX_EVIDENCE_BYTES)
            evidence_hash = hashlib.sha256(evidence_raw).hexdigest()
            if (evidence_hash != entry["source_evidence_sha256"]
                    or evidence_hash != manifest["source_evidence_sha256"]
                    or evidence_hash != provenance["render"]["source_evidence_sha256"]):
                raise ValueError("source render evidence changed after sealing")
        bodies[cell_id] = body
    return bodies


def _workflow_module(selection):
    if type(selection) is dict and selection.get("workflow_id") == "codex-low-implement-review-v1":
        from agent_memory_lab.experiment_orchestrator import memory_probe_codex_low_review_workflow
        return memory_probe_codex_low_review_workflow
    if type(selection) is dict and selection.get("workflow_id") == "claude-low-implement-review-v1":
        from agent_memory_lab.experiment_orchestrator import memory_probe_claude_review_workflow
        return memory_probe_claude_review_workflow
    if type(selection) is dict and selection.get("workflow_id") == "codex-lessons-public-challenges-v1":
        from agent_memory_lab.experiment_orchestrator import memory_probe_codex_lessons_challenge_workflow
        return memory_probe_codex_lessons_challenge_workflow
    if type(selection) is dict and selection.get("workflow_id") == "codex-public-checker-challenges-v1":
        from agent_memory_lab.experiment_orchestrator import memory_probe_codex_challenge_workflow
        return memory_probe_codex_challenge_workflow
    if type(selection) is dict and selection.get("workflow_id") in ("codex-test-first-observed-v1", "codex-test-first-oracle-observed-v1", "codex-test-first-oracle-review-observed-v1"):
        from agent_memory_lab.experiment_orchestrator import memory_probe_codex_test_first_workflow
        return memory_probe_codex_test_first_workflow
    from agent_memory_lab.experiment_orchestrator import memory_probe_codex_review_workflow
    return memory_probe_codex_review_workflow


def freeze_workflow_contexts(config, rows, output, *, encode, descriptor_sha256, helper_bytes):
    """Seal source-derived context separately from the legacy NONE memory channel."""
    if config.get("agent_workflow", {}).get("workflow_id") != "codex-lessons-public-challenges-v1":
        return {}, None
    from tools.rsi_memory_study.workflow_lesson_context import freeze_workflow_lesson_context
    contexts, entries = {}, {}
    for row in rows:
        context, entry = freeze_workflow_lesson_context(
            output, row, config["workflow_context"], project_root=ROOT,
            declared_edges_path=output / "discovery-descriptor.json",
            expected_descriptor_sha256=descriptor_sha256, encode=encode,
            tokenizer_id=TOKENIZER_ID, helper_bytes=helper_bytes)
        contexts[row["cell_id"]], entries[row["cell_id"]] = context, entry
    _write_json(output / "workflow-context-index.json", {
        "schema": "rsi-memory-v1.workflow-context-index/v1",
        "workflow_id": "codex-lessons-public-challenges-v1",
        "context_config": config["workflow_context"], "cells": entries,
        "discovery_descriptor_sha256": descriptor_sha256,
        "legacy_memory_assigned": False,
    })
    return contexts, (output / "workflow-context-index.json").read_bytes()


def require_frozen_workflow_contexts(config, rows, output, frozen, *, encode,
                                     descriptor_sha256, helper_bytes):
    if frozen is None:
        if "workflow_context" in config:
            raise ValueError("workflow context is missing its frozen index")
        return {}
    if (source_safe._read(output, "workflow-context-index.json", source_safe.MAX_JSON_BYTES) != frozen):
        raise ValueError("workflow context index changed after sealing")
    index = json.loads(frozen)
    if (index["schema"] != "rsi-memory-v1.workflow-context-index/v1"
            or index["workflow_id"] != "codex-lessons-public-challenges-v1"
            or index["context_config"] != config["workflow_context"]
            or index["discovery_descriptor_sha256"] != descriptor_sha256
            or index["legacy_memory_assigned"] is not False
            or set(index["cells"]) != {r["cell_id"] for r in rows}):
        raise ValueError("workflow context assignments differ from the sealed stage")
    from tools.rsi_memory_study.workflow_lesson_context import require_workflow_lesson_context
    return {row["cell_id"]: require_workflow_lesson_context(
        output, row, config["workflow_context"], index["cells"][row["cell_id"]],
        project_root=ROOT, declared_edges_path=output / "discovery-descriptor.json",
        expected_descriptor_sha256=descriptor_sha256, encode=encode,
        tokenizer_id=TOKENIZER_ID, helper_bytes=helper_bytes) for row in rows}


def cell_agent_wrapper(config: dict, row: dict, directory: Path, *, workflow_context=None):
    """Allocate one sealed source trace sink, or the unchanged diagnostics wrapper."""
    diagnostics = directory / "diagnostics" / (row["cell_id"] + ".json")
    # Only the separately validated0.159.1 native binding opts into its item schema.
    diagnostic_options = {"observe_codex_items": config.get("native_client") in {
        "codex01591-none-v1", "codex01591-high-none-v1", "codex01591-xhigh-none-v1",
        "codex01591-max-none-v1", "codex01591-astra-max-none-v1",
        "codex01591-terra-medium-none-v1", "codex01591-memory-v2", "codex01591-low-none-v1"}}
    if (config.get("native_client") == "codex01591-none-v1"
            and ("none_prompt_rendering" in config or "agent_workflow" in config)):
        diagnostic_options["observe_codex_public_argument"] = True
    if config.get("agent_workflow", {}).get("workflow_id") in {
            "codex-public-checker-challenges-v1", "codex-lessons-public-challenges-v1"}:
        diagnostic_options["observe_public_checker_challenges"] = True
    if config.get("agent_workflow", {}).get("workflow_id") == "claude-low-implement-review-v1":
        diagnostic_options["observe_claude_review_workflow"] = True
    if config.get("agent_workflow", {}).get("workflow_id") == "codex-low-implement-review-v1":
        diagnostic_options["observe_codex_low_review_workflow"] = True
    diagnostic_wrapper = lambda agent: DiagnosticAgent(agent, diagnostics, **diagnostic_options)
    if "agent_workflow" in config:
        workflow_api = _workflow_module(config["agent_workflow"])
        workflow_api.validate_workflow_config(config)
        workflow_id = config["agent_workflow"]["workflow_id"]
        if workflow_id == "codex-lessons-public-challenges-v1":
            return workflow_api.CodexLessonsPublicChallengesWorkflowWrapper(
                config["agent_workflow"], diagnostic_wrapper, workflow_context=workflow_context,
                receipt_path=(directory / "workflow-receipts" / (row["cell_id"] + ".json")).resolve())
        if workflow_id == "codex-public-checker-challenges-v1":
            wrapper_type = workflow_api.CodexPublicCheckerChallengesWorkflowWrapper
        elif workflow_id == "codex-low-implement-review-v1":
            wrapper_type = workflow_api.CodexLowReviewWorkflowWrapper
        elif workflow_id == "claude-low-implement-review-v1":
            wrapper_type = workflow_api.ClaudeReviewWorkflowWrapper
        elif workflow_id in ("codex-test-first-observed-v1", "codex-test-first-oracle-observed-v1", "codex-test-first-oracle-review-observed-v1"):
            wrapper_type = workflow_api.CodexTestFirstWorkflowWrapper
        else:
            wrapper_type = workflow_api.CodexReviewWorkflowWrapper
        return wrapper_type(config["agent_workflow"], diagnostic_wrapper,
            receipt_path=(directory / "workflow-receipts" / (row["cell_id"] + ".json")).resolve())
    if "agent_policy" in config:
        from agent_memory_lab.experiment_orchestrator.memory_probe_agent_policy import AgentPolicyWrapper
        rendering = {} if "none_prompt_rendering" not in config else {
            "none_prompt_rendering": config["none_prompt_rendering"],
            "rendering_receipt_path": (directory / "none-prompt-rendering-receipts" / (row["cell_id"] + ".json")).resolve()}
        return AgentPolicyWrapper(config["agent_policy"], diagnostic_wrapper,
            receipt_path=(directory / "agent-policy-receipts" / (row["cell_id"] + ".json")).resolve(), **rendering)
    if not config.get("source_trace", False):
        return diagnostic_wrapper
    return SourceTraceWrapper(directory / "source-tools" / row["cell_id"],
        source_task=ProbeTask(row["scenario_id"], row["task_id"]), role=row["role"],
        agent_id=get_profile_spec(config.get("profile_id", "codex-pinned-low")).agent_id,
        max_diagnostic_phases=config["source_attempts"], agent_wrapper=diagnostic_wrapper)


def validate_config(config: dict) -> None:
    """Reject ambiguous or unbounded live stages before creating a runtime."""
    expected = {"schema", "stage", "output", "source_seconds", "reader_seconds",
                "source_attempts", "evaluation_seconds", "cells", "purpose"}
    if (type(config) is not dict or not expected.issubset(config)
            or set(config) - expected - {"profile_id", "idle_seconds", "source_trace",
                                        "source_package", "declared_edges", "task_environment",
                                        "native_client", "native_client_solver_lock", "agent_policy", "none_prompt_rendering", "agent_workflow", "workflow_context", "capture_format", "capture_strategy"}):
        raise ValueError("stage config has unexpected or missing fields")
    selected_workflow = config.get("agent_workflow")
    if ("workflow_context" in config and (type(selected_workflow) is not dict
            or selected_workflow.get("workflow_id") != "codex-lessons-public-challenges-v1")):
        raise ValueError("workflow context requires its separately admitted workflow")
    if config["schema"] != "rsi-memory-v1.stage-config/v1":
        raise ValueError("unsupported stage config")
    if "agent_workflow" in config:
        _workflow_module(config["agent_workflow"]).validate_workflow_config(config)
        if config["agent_workflow"]["workflow_id"] == "codex-lessons-public-challenges-v1":
            from tools.rsi_memory_study.workflow_lesson_context import validate_workflow_context_config
            validate_workflow_context_config(config["workflow_context"])
    if "agent_policy" in config or "none_prompt_rendering" in config:
        from agent_memory_lab.experiment_orchestrator.memory_probe_agent_policy import validate_agent_policy_config
        validate_agent_policy_config(config)
    import re
    if not re.fullmatch(r"stage[1-5][a-z0-9-]{1,90}", config["stage"]):
        raise ValueError("invalid stage identifier")
    output = Path(config["output"])
    if output.is_absolute() or ".." in output.parts or output.parts[:2] != ("artifacts", "rsi-memory-v1"):
        raise ValueError("stage output must be a new RSI artifact directory")
    for name in ("source_seconds", "reader_seconds", "evaluation_seconds"):
        if type(config[name]) is not int or not 30 <= config[name] <= 900:
            raise ValueError("stage phase limit must be between 30 and 900 seconds")
    if type(config["source_attempts"]) is not int or not 1 <= config["source_attempts"] <= 3:
        raise ValueError("source attempts must be between one and three")
    spec = get_profile_spec(config.get("profile_id", "codex-pinned-low"))
    idle = config.get("idle_seconds", 120)
    if type(idle) is not int or not 1 <= idle < min(config["source_seconds"], config["reader_seconds"]):
        raise ValueError("idle deadline must be positive and below both phase deadlines")
    if not isinstance(config["purpose"], str) or not config["purpose"].strip():
        raise ValueError("stage purpose is required")
    if type(config["cells"]) is not list or not 1 <= len(config["cells"]) <= 12:
        raise ValueError("stage must declare one to twelve cells")
    ids = set()
    if config.get("capture_format", "original-card-v1") not in ("original-card-v1", "transferable-lesson-v2"):
        raise ValueError("unknown source capture format")
    if "capture_format" in config and any(row.get("role") != "source" for row in config["cells"]):
        raise ValueError("capture format belongs to a source-only stage")
    if "capture_strategy" in config:
        from agent_memory_lab.experiment_orchestrator.memory_probe_capture_strategy_router import validate_capture_strategy
        if config["capture_strategy"] is None:
            raise ValueError("an explicit capture strategy must select the finite source strategy")
        validate_capture_strategy(config["capture_strategy"],
            capture_format=config.get("capture_format", "original-card-v1"))
        if (config.get("native_client") != "codex01591-memory-v2"
                or config.get("profile_id") != "codex-sol61-medium-memory-v2"
                or any(row.get("role") != "source" for row in config["cells"])
                or (config["source_seconds"], config["reader_seconds"], config["source_attempts"],
                    config["evaluation_seconds"], config.get("idle_seconds")) != (900, 900, 1, 120, 800)):
            raise ValueError("derived-law capture requires its source-only fixed900 native stage")
    for cell in config["cells"]:
        keys = {"cell_id", "scenario_id", "task_id", "family", "role", "arm", "repetition"}
        if type(cell) is not dict or not keys.issubset(cell) or set(cell) - keys - {"memory", "memory_control"}:
            raise ValueError("cell has unexpected or missing fields")
        for name in ("cell_id", "scenario_id", "task_id", "family"):
            if not isinstance(cell[name], str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,100}", cell[name]):
                raise ValueError("cell identifiers must be bounded path components")
        if cell["cell_id"] in ids:
            raise ValueError("cell identifiers must be unique")
        ids.add(cell["cell_id"])
        if cell["role"] not in ("source", "calibration", "target", "retention"):
            raise ValueError("unsupported cell role")
        if type(cell["repetition"]) is not int or not 1 <= cell["repetition"] <= 20:
            raise ValueError("invalid repetition")
        if cell["role"] == "source" and (cell["arm"] != "source" or cell.get("memory") is not None):
            raise ValueError("source may not see future target material or memory")
        if cell["role"] != "source" and cell["arm"] not in ("none", "matched", "mismatched"):
            raise ValueError("unsupported comparison arm")
        if (cell.get("memory") is not None) != (cell["arm"] in ("matched", "mismatched")):
            raise ValueError("memory arms require an exact frozen source card")
        if cell.get("memory") is not None:
            memory = cell["memory"]
            if (type(memory) is dict and "variant_id" in memory
                    and memory["variant_id"] not in LESSON_VARIANT_IDS):
                raise ValueError("unsupported finite lesson use protocol")
            if is_lesson_memory(memory):
                validate_lesson_memory(memory)
                if cell["arm"] != "matched":
                    raise ValueError("concept-retrieved lesson banks use the matched mechanism arm")
                continue
            if (type(memory) is not dict
                    or not {"root", "relative_path", "sha256"}.issubset(memory)
                    or set(memory) - {"root", "relative_path", "sha256", "render", "manual", "legacy_pilot"}):
                raise ValueError("memory provenance requires root/path/hash")
            if not re.fullmatch(r"[0-9a-f]{64}", memory["sha256"]):
                raise ValueError("memory must be content pinned")
            root = Path(memory["root"])
            relative = Path(memory["relative_path"])
            legacy = memory.get("legacy_pilot") is True
            if "legacy_pilot" in memory and (not legacy or set(memory) != {"root", "relative_path", "sha256", "legacy_pilot"}):
                raise ValueError("legacy pilot accepts only its original card")
            if (root.is_absolute() or ".." in root.parts
                    or (root.parts[:2] != ("artifacts", "rsi-memory-v1") and not (
                        legacy and memory["root"] == "artifacts/memory-probe-v1/20260918-pilot-001"
                        and memory["relative_path"] == "memories/d9ac53ab170db9ef.json"
                        and memory["sha256"] == "93a1db364d5b269ac87f591dc870bf038743d76a764802b588e41a38acafe0e9"))):
                raise ValueError("source card must belong to this study")
            if relative.is_absolute() or ".." in relative.parts:
                raise ValueError("memory path must be relative")
            if "render" in memory:
                _validate_render_config(memory["render"])
        if "memory_control" in cell or "manual" in (cell.get("memory") or {}):
            from tools.rsi_memory_study.manual_stage import validate_manual
            validate_manual(cell)
    sources = [cell["role"] == "source" for cell in config["cells"]]
    if any(sources) and not all(sources):
        raise ValueError("source formation and read-only comparisons need separate stages")
    if any(sources) and not spec.inline_capture_supported:
        raise ValueError("this profile needs a separate source writer; inline capture is unsupported")
    if "source_package" in config:
        package = config["source_package"]
        if type(package) is not dict or set(package) != {"root", "seal_sha256"}:
            raise ValueError("source_package requires an exact root and seal hash")
        _artifact_pin({"root": package["root"], "sha256": package["seal_sha256"]},
                      path_key="root", prefix=("artifacts", "rsi-memory-v1", "curriculum"))
        if not all(sources):
            raise ValueError("authored source_package is restricted to a source-only stage")
        if len({(cell["scenario_id"], cell["task_id"]) for cell in config["cells"]}) != 1:
            raise ValueError("authored source_package must name one exact source task")
    if "declared_edges" in config:
        _artifact_pin(config["declared_edges"], path_key="path",
                      prefix=("artifacts", "rsi-memory-v1", "discovery"))
    if "task_environment" in config:
        _artifact_pin(config["task_environment"], path_key="path",
                      prefix=("artifacts", "rsi-memory-v1", "environments"))
        if "source_package" in config:
            raise ValueError("task environment and authored source package are mutually exclusive")
    tracing = config.get("source_trace", False)
    if type(tracing) is not bool:
        raise ValueError("source_trace must be an explicit bool")
    if tracing and (not all(sources) or spec.agent_id != "codex"):
        raise ValueError("source_trace requires a Codex source-only stage")
    if ("native_client" in config or "native_client_solver_lock" in config
            or spec.profile_id in ("codex-sol61-low-cli01591", "codex-sol61-medium-cli01591", "codex-sol61-high-cli01591", "codex-sol61-xhigh-cli01591", "codex-sol61-max-cli01591", "codex-astra-max-cli01591", "codex-terra-medium-cli01591", "claude-sonnet5-low-lessons-v1")):
        from agent_memory_lab.experiment_orchestrator.memory_probe_codex01591 import require_none_client_config
        if (config.get("native_client") == "claude2185-lessons-v1"
                or spec.profile_id == "claude-sonnet5-low-lessons-v1"):
            from agent_memory_lab.experiment_orchestrator.memory_probe_claude_lessons import require_config
            require_config(config)
        elif (config.get("native_client") == "codex01591-low-none-v1"
                or spec.profile_id == "codex-sol61-low-cli01591"):
            from agent_memory_lab.experiment_orchestrator.memory_probe_codex01591_low import require_low_none_client_config
            require_low_none_client_config(config)
        elif config.get("native_client") == "codex01591-memory-v2":
            from agent_memory_lab.experiment_orchestrator.memory_probe_codex01591_memory import require_memory_client_config
            require_memory_client_config(config)
        elif "agent_workflow" not in config:
            require_none_client_config(config)
        _artifact_pin(config["native_client_solver_lock"], path_key="path",
                      prefix=("artifacts", "rsi-memory-v1"))
    from agent_memory_lab.experiment_orchestrator.memory_probe_codex01441_context import require_context01441_config
    require_context01441_config(config)


def run_stage(config_path: Path) -> dict:
    config_path = config_path.resolve()
    config = json.loads(config_path.read_bytes())
    validate_config(config)
    output = ROOT / config["output"]
    if output.exists():
        raise ValueError("stage output exists; inspect its terminal evidence before any new identity")
    output.mkdir(parents=True)
    helper_bytes = {name: Path(__file__).with_name(name).read_bytes()
                    for name in ("run_stage.py", "profiles.py", "diagnostics.py", "source_evidence.py",
                                 "source_trace.py", "mechanisms.py")}
    if "source_package" in config:
        helper_bytes["equality_curriculum.py"] = Path(__file__).with_name("equality_curriculum.py").read_bytes()
    if "task_environment" in config:
        helper_bytes["task_environment.py"] = Path(__file__).with_name("task_environment.py").read_bytes()
    if "native_client" in config and config["native_client"] != "claude2185-lessons-v1":
        helper_bytes["codex01591_image.py"] = Path(__file__).with_name("codex01591_image.py").read_bytes()
    if config.get("native_client") == "codex01591-memory-v2":
        for name in ("lesson_stage.py", "transferable_lessons.py", "legacy_source.py"):
            helper_bytes[name] = Path(__file__).with_name(name).read_bytes()
    if config.get("native_client") == "claude2185-lessons-v1":
        for name in ("lesson_stage.py", "transferable_lessons.py", "legacy_source.py",
                     "claude_lessons_stage.py", "claude_lessons_report.py", "report.py"):
            helper_bytes[name] = Path(__file__).with_name(name).read_bytes()
    if config.get("agent_workflow", {}).get("workflow_id") in {
            "codex-public-checker-challenges-v1", "codex-lessons-public-challenges-v1"}:
        for name in ("public_challenges_report.py", "report.py"):
            helper_bytes[name] = Path(__file__).with_name(name).read_bytes()
    if config.get("agent_workflow", {}).get("workflow_id") == "claude-low-implement-review-v1":
        for name in ("claude_review_workflow_report.py", "report.py"):
            helper_bytes[name] = Path(__file__).with_name(name).read_bytes()
    if config.get("agent_workflow", {}).get("workflow_id") == "codex-low-implement-review-v1":
        for name in ("codex_low_review_workflow_report.py", "report.py"):
            helper_bytes[name] = Path(__file__).with_name(name).read_bytes()
    if config.get("agent_workflow", {}).get("workflow_id") == "codex-lessons-public-challenges-v1":
        for name in ("workflow_lesson_context.py", "lessons_public_challenges_report.py",
                     "lesson_stage.py", "transferable_lessons.py", "legacy_source.py"):
            helper_bytes[name] = Path(__file__).with_name(name).read_bytes()
    if any("memory_control" in row or "manual" in (row.get("memory") or {}) for row in config["cells"]):
        for name in ("manual_stage.py", "manual_memory.py", "source_tools_evidence.py"):
            helper_bytes[name] = Path(__file__).with_name(name).read_bytes()
    runner_bytes = helper_bytes["run_stage.py"]
    profile_id = config.get("profile_id", "codex-pinned-low")
    profile_spec = get_profile_spec(profile_id)
    source_stage = all(cell["role"] == "source" for cell in config["cells"])
    for name, raw in helper_bytes.items():
        (output / name).write_bytes(raw)
    _write_json(output / "request.json", config)
    _write_json(output / "request-seal.json", {
        "request_sha256": canonical_hash(config),
        "runner_sha256": hashlib.sha256(runner_bytes).hexdigest(),
        "diagnostics_sha256": hashlib.sha256(helper_bytes["diagnostics.py"]).hexdigest(),
        "source_config_sha256": hashlib.sha256(config_path.read_bytes()).hexdigest(),
        "profile_id": profile_id,
        "model": profile_spec.model_id, "requested_effort": profile_spec.provider_effort,
        "profiles_sha256": hashlib.sha256(helper_bytes["profiles.py"]).hexdigest(),
        "execution_helpers": {name: hashlib.sha256(raw).hexdigest() for name, raw in helper_bytes.items()},
        "solver_internet": "disabled_by_hash_bound_gateway_and_process_policy",
        "benchmark_score_eligible": False,
        "source_capture": "successful_source_only; no future target evidence",
        "source_trace_enabled": config.get("source_trace", False),
        "budget_note": "Frozen gateway also limits each attempt to 100 model requests.",
    })
    started = time.monotonic()
    terminal = {"status": "running", "completed_cells": 0,
                "benchmark_score_eligible": False}
    _write_json(output / "terminal.json", terminal)
    try:
        resolution = None

        def transform(profile):
            nonlocal resolution
            resolution = build_rsi_profile(profile, profile_id,
                                           role="source" if source_stage else "reader",
                                           inline_capture=source_stage)
            return resolution.gateway_profile

        require_frozen_code(helper_bytes)
        package_proof = source_package_proof(config)
        environment_proof = None
        if "task_environment" in config:
            from tools.rsi_memory_study.task_environment import verify_task_environment
            scenarios = {row["scenario_id"] for row in config["cells"]}
            if len(scenarios) != 1:
                raise ValueError("an explicit task environment must cover one scenario")
            environment_proof = verify_task_environment(ROOT, config["task_environment"],
                expected_scenario_id=next(iter(scenarios)),
                expected_task_ids=tuple(sorted({row["task_id"] for row in config["cells"]})))
        descriptor_bytes = declared_edges_bytes(config)
        (output / "discovery-descriptor.json").write_bytes(descriptor_bytes)
        environment_args = ({"solver_lock": ROOT / environment_proof["solver_lock_path"]}
                            if environment_proof is not None else {})
        native_lock_raw = None
        native_lock_path = None
        if "native_client" in config:
            pin = config["native_client_solver_lock"]
            native_lock_path = ROOT / pin["path"]
            native_lock_raw = source_safe._read(ROOT, pin["path"], source_safe.MAX_JSON_BYTES)
            if hashlib.sha256(native_lock_raw).hexdigest() != pin["sha256"]:
                raise ValueError("native client solver lock changed")
            environment_args.update(solver_lock=native_lock_path, native_client_id=config["native_client"])
        study = Study(output, source_seconds=config["source_seconds"],
                      reader_seconds=config["reader_seconds"],
                      source_attempts=config["source_attempts"],
                      reader_effort=profile_spec.plan_diagnostic_effort,
                      agent_id=profile_spec.agent_id,
                      evaluation_seconds=config["evaluation_seconds"],
                      profile_transform=transform, success_capture=source_stage,
                      **({"capture_format": config["capture_format"]} if "capture_format" in config else {}),
                      **({"capture_strategy": config["capture_strategy"]} if "capture_strategy" in config else {}),
                      **environment_args)
        def native_client_guard():
            if native_lock_raw is not None and (
                    native_lock_path.read_bytes() != native_lock_raw
                    or (output / "solver-image.lock.json").read_bytes() != native_lock_raw
                    or study.backend.native_client_id != config["native_client"]
                    or study.backend.public_solver_hint is not None):
                raise ValueError("native client binding changed after sealing")
        native_client_guard()
        if native_lock_raw is not None:
            _write_json(output / "native-client.json", study.backend.native_client_binding)
        package_guard, package_admission_hash = None, None
        environment_guard, environment_admission_hash = None, None
        if environment_proof is not None:
            from tools.rsi_memory_study.task_environment import bind_environment
            environment_guard, environment_admission_hash = bind_environment(study, output, config, environment_proof)
        if package_proof is not None:
            package_guard, package_admission_hash = bind_source_package(study, output, config, package_proof)
        study.plan = replace(study.plan, source_effort=profile_spec.plan_diagnostic_effort)
        study.backend.plan = study.plan
        study.backend.diagnostic_idle_seconds = config.get("idle_seconds", 120)
        if resolution is None:
            raise RuntimeError("model profile was not resolved")
        _write_json(output / "model-profile.json", resolution.metadata())
        if "agent_policy" in config:
            from agent_memory_lab.experiment_orchestrator.memory_probe_agent_policy import policy_descriptor
            _write_json(output / "agent-policy.json", {
                "configured": policy_descriptor(config["agent_policy"]),
                "application_status": "configured_only_not_application_proof"})
        if "none_prompt_rendering" in config:
            from agent_memory_lab.experiment_orchestrator.memory_probe_agent_policy import none_rendering_descriptor
            _write_json(output / "none-prompt-rendering.json", {
                "configured": none_rendering_descriptor(config["none_prompt_rendering"]),
                "application_status": "configured_only_not_application_proof"})
        if "agent_workflow" in config:
            workflow_descriptor = _workflow_module(config["agent_workflow"]).workflow_descriptor
            _write_json(output / "agent-workflow.json", {
                "configured": workflow_descriptor(config["agent_workflow"]),
                "application_status": "configured_only_not_application_proof"})
        _write_json(output / "budget-evidence.json", {
            "schema": "rsi-memory-v1.effective-policy/v1",
            "profile_content_sha256": study.backend.profile.profile_content_sha256,
            "attempt_policy": json.loads(study.backend.profile.attempt_gateway_policy.canonical_bytes),
            "attempt_policy_sha256": study.backend.profile.attempt_gateway_policy.canonical_sha256,
            "diagnostic_no_progress_seconds": study.backend.diagnostic_idle_seconds,
            "source_seconds": config["source_seconds"],
            "reader_seconds": config["reader_seconds"],
            "source_max_attempts": config["source_attempts"],
            "target_max_attempts": 1,
            "capture_seconds": study.plan.capture_timeout_seconds,
            "evaluation_seconds": config["evaluation_seconds"],
        })
        rows = [{**cell, "dataset": "rsi-development"} for cell in config["cells"]]
        workflow_contexts, frozen_contexts = freeze_workflow_contexts(
            config, rows, output, encode=study.encode,
            descriptor_sha256=hashlib.sha256(descriptor_bytes).hexdigest(), helper_bytes=helper_bytes)
        wrappers = {row["cell_id"]: cell_agent_wrapper(config, row, output / config["stage"],
                        **({"workflow_context": workflow_contexts[row["cell_id"]]} if frozen_contexts is not None else {}))
                    for row in rows}
        trace_plan = {"schema": "rsi-memory-v1.source-trace-plan/v1",
            "enabled": config.get("source_trace", False),
            "interpretation": "Public tool observations only; no correctness or causal correction proof.",
            "cells": {row["cell_id"]: {
                "index": f"{config['stage']}/source-tools/{row['cell_id']}/source-trace-index.json",
                "limits": wrappers[row["cell_id"]].limits,
            } for row in rows if isinstance(wrappers[row["cell_id"]], SourceTraceWrapper)}}
        _write_json(output / "source-trace-plan.json", trace_plan)
        memories = {}
        memory_admissions = {}
        for row in rows:
            if row.get("memory") is not None:
                provenance = row["memory"]
                if is_lesson_memory(provenance):
                    from tools.rsi_memory_study.source_evidence import admit_transferable_source_memory
                    bank, proofs = [], []
                    for spec in provenance["cards"]:
                        lesson, proof = admit_transferable_source_memory(
                            ROOT / spec["root"], spec["relative_path"], spec["sha256"],
                            target_scenario_id=row["scenario_id"], target_task_id=row["task_id"],
                            arm=row["arm"], declared_edges_path=output / "discovery-descriptor.json",
                            expected_descriptor_sha256=hashlib.sha256(descriptor_bytes).hexdigest())
                        bank.append(lesson); proofs.append(proof)
                    memories[row["cell_id"]] = tuple(bank)
                    memory_admissions[row["cell_id"]] = {
                        "schema": "rsi-memory-v1.transferable-bank-admission/v2", "cards": proofs}
                    continue
                if provenance.get("legacy_pilot") is True:
                    from tools.rsi_memory_study.legacy_source import admit_legacy_pilot_memory
                    card, audit = admit_legacy_pilot_memory(ROOT, provenance,
                        target_scenario_id=row["scenario_id"], target_task_id=row["task_id"], arm=row["arm"])
                else:
                    card, audit = admit_source_memory(
                    ROOT / provenance["root"], provenance["relative_path"], provenance["sha256"],
                    target_scenario_id=row["scenario_id"], target_task_id=row["task_id"],
                    arm=row["arm"], declared_edges_path=output / "discovery-descriptor.json",
                    expected_descriptor_sha256=hashlib.sha256(descriptor_bytes).hexdigest(),
                )
                memories[row["cell_id"]] = card
                memory_admissions[row["cell_id"]] = audit
        _write_json(output / "memory-admissions.json", memory_admissions)
        frozen_renders = freeze_memory_renders(
            output, rows, memories, memory_admissions, encode=study.encode, helper_bytes=helper_bytes,
        )
        notes = {
            "purpose": config["purpose"], "request_sha256": canonical_hash(config),
            "runner_sha256": hashlib.sha256(runner_bytes).hexdigest(),
            "budget_evidence_sha256": hashlib.sha256((output / "budget-evidence.json").read_bytes()).hexdigest(),
            "model_profile_sha256": hashlib.sha256((output / "model-profile.json").read_bytes()).hexdigest(),
            "memory_admissions_sha256": hashlib.sha256((output / "memory-admissions.json").read_bytes()).hexdigest(),
            "memory_renders_sha256": hashlib.sha256(frozen_renders).hexdigest(),
            "source_trace_plan_sha256": hashlib.sha256((output / "source-trace-plan.json").read_bytes()).hexdigest(),
            "discovery_descriptor_sha256": hashlib.sha256(descriptor_bytes).hexdigest(),
            "regression_scope": "unchanged task-owned PASS_TO_PASS selectors",
            "selection_stage": "development; not final held-out confirmation",
        }
        if "capture_format" in config:
            notes["capture_format"] = config["capture_format"]
        if "capture_strategy" in config:
            from agent_memory_lab.experiment_orchestrator.memory_probe_capture_strategy_router import capture_strategy_descriptor
            notes["capture_strategy"] = capture_strategy_descriptor(config["capture_strategy"])
        if frozen_contexts is not None:
            notes["workflow_context_index_sha256"] = hashlib.sha256(frozen_contexts).hexdigest()
        if "agent_policy" in config:
            notes["agent_policy"] = policy_descriptor(config["agent_policy"])
            notes["agent_policy_descriptor_sha256"] = hashlib.sha256(
                (output / "agent-policy.json").read_bytes()).hexdigest()
        if "none_prompt_rendering" in config:
            notes["none_prompt_rendering"] = none_rendering_descriptor(config["none_prompt_rendering"])
            notes["none_prompt_rendering_descriptor_sha256"] = hashlib.sha256(
                (output / "none-prompt-rendering.json").read_bytes()).hexdigest()
        if "agent_workflow" in config:
            notes["agent_workflow"] = workflow_descriptor(config["agent_workflow"])
            notes["agent_workflow_descriptor_sha256"] = hashlib.sha256(
                (output / "agent-workflow.json").read_bytes()).hexdigest()
        if package_guard is not None:
            package_guard()
            notes["source_package_admission_sha256"] = package_admission_hash
            notes["regression_scope"] = "authored equality controls plus all original source F2P and P2P requirements"
        if environment_guard is not None:
            environment_guard()
            notes["task_environment_admission_sha256"] = environment_admission_hash
        if native_lock_raw is not None:
            native_client_guard()
            notes["native_client_sha256"] = hashlib.sha256((output / "native-client.json").read_bytes()).hexdigest()
        study.freeze_stage(config["stage"], rows, notes=notes)
        implementation = json.loads((output / config["stage"] / "implementation.json").read_bytes())
        for row in rows:
            require_frozen_code(helper_bytes, implementation, archive_root=output)
            native_client_guard()
            if package_guard is not None:
                package_guard()
            if environment_guard is not None:
                environment_guard()
            bodies = require_frozen_memory_renders(output, frozen_renders, rows, encode=study.encode)
            if require_frozen_workflow_contexts(config, rows, output, frozen_contexts,
                    encode=study.encode, descriptor_sha256=hashlib.sha256(descriptor_bytes).hexdigest(),
                    helper_bytes=helper_bytes) != workflow_contexts:
                raise ValueError("workflow context changed after wrapper construction")
            reservation = cell_reservation_seconds(config, row)
            if time.monotonic() - study.started + reservation > study.plan.total_wall_seconds:
                raise RuntimeError("complete next cell does not fit the remaining stage wall budget")
            card = memories.get(row["cell_id"])
            body = bodies[row["cell_id"]]
            if is_lesson_memory(row.get("memory")):
                selected = json.loads(frozen_renders)["cells"][row["cell_id"]]["selected_memory_ids"]
                card = next((item for item in card if item.memory_id in selected), None) if body else None
            delivery = None
            study.backend.agent_wrapper = wrappers[row["cell_id"]]
            if config.get("native_client") == "claude2185-lessons-v1":
                from tools.rsi_memory_study.claude_lessons_stage import build_cell_components
                study.backend.agent_wrapper, delivery = build_cell_components(
                    config, row, output=output, diagnostic_wrapper=wrappers[row["cell_id"]],
                    body=body, admission=memory_admissions.get(row["cell_id"]),
                    render_index=json.loads(frozen_renders))
            elif row["role"] != "source":
                from agent_memory_lab.experiment_orchestrator.memory_probe_timing import (
                    ProbeReadTiming, ProbeTimingDelivery, ProbeTimingSpec,
                )
                delivery = ProbeTimingDelivery(
                    ProbeTimingSpec(ProbeReadTiming.TASK_START, "rsi-real-task", body),
                    prompt_suffix="",
                )
            result, _ = study.execute(config["stage"], row, source=row["role"] == "source",
                                      card=card, body=body, delivery=delivery)
            terminal["completed_cells"] += 1
            _write_json(output / "terminal.json", terminal)
        terminal["status"] = "finished"
    except Exception as error:
        # Payload-free diagnostics only. Detailed owned telemetry stays in the
        # probe artifacts; provider errors and credentials are never printed.
        terminal.update(status="stopped", exception_type=type(error).__name__)
    finally:
        terminal["elapsed_seconds"] = time.monotonic() - started
        cells_path = output / "cells.json"
        terminal["recorded_cells"] = len(json.loads(cells_path.read_bytes())) if cells_path.exists() else 0
        _write_json(output / "terminal.json", terminal)
    print(json.dumps(terminal, sort_keys=True), flush=True)
    return terminal


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    args = parser.parse_args()
    terminal = run_stage(args.config)
    if terminal["status"] != "finished":
        raise SystemExit(2)


if __name__ == "__main__":
    main()
