"""Freeze source-validated default-v2 context outside legacy memory delivery.

``require`` is an execution-window guard: it re-admits source history and
re-renders with the current frozen implementation. Historical reports instead
join the archived implementation and complete manifest without treating future
project source as their admission authority.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re

from agent_memory_lab.experiment_orchestrator import memory_probe_memory as card_io
from agent_memory_lab.experiment_orchestrator import memory_probe_memory_v2 as lessons
from agent_memory_lab.experiment_orchestrator import memory_probe_writer_evidence as safe
from agent_memory_lab.experiment_orchestrator import memory_probe_workflow_lesson_context as context
from tools.rsi_memory_study import source_evidence
from tools.rsi_memory_study import transferable_lessons


MAX_MANIFEST_BYTES = 1048576
_COMPONENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
_HASH = re.compile(r"[a-f0-9]{64}")
MANIFEST_FIELDS = frozenset({"schema", "cell_id", "scenario_id", "task_id", "actual_arm",
    "assignment", "public_task_sha256", "files", "source_admission", "render", "resolved",
    "implementation"})
RESOLVED_FIELDS = frozenset({"mode", "selection_status", "body_sha256", "body_bytes",
    "context_sha256", "context_bytes", "delivery_scope", "provider_user_message_observation",
    "model_application"})


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _json(value) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2,
                       allow_nan=False) + "\n").encode("utf-8")


def _require(ok, reason):
    if not ok:
        raise ValueError(reason)


def _relative(value: str) -> tuple[str, ...]:
    _require(type(value) is str and bool(value) and "\\" not in value
             and all(ord(v) >= 33 for v in value), "unsafe context path")
    parts = tuple(value.split("/"))
    _require(all(v not in ("", ".", "..") for v in parts)
             and PurePosixPath(value).as_posix() == value, "unsafe context path")
    return parts


def _root(value) -> Path:
    path = Path(value).absolute()
    _require(".." not in path.parts, "context root cannot traverse")
    return path


def validate_workflow_context_config(spec):
    """Two exact assignment shapes; source validity is established at freeze."""
    _require(type(spec) is dict, "explicit workflow context assignment required")
    if set(spec) == {"mode"} and type(spec["mode"]) is str and spec["mode"] == "none":
        return
    _require(set(spec) == {"mode", "variant_id", "cards", "max_bytes", "max_tokens"}
             and type(spec["mode"]) is str and spec["mode"] == "lesson"
             and type(spec["variant_id"]) is str and spec["variant_id"] == context.VARIANT_ID
             and type(spec["max_bytes"]) is int and spec["max_bytes"] == context.MAX_BODY_BYTES
             and type(spec["max_tokens"]) is int and spec["max_tokens"] == context.MAX_PROXY_TOKENS
             and type(spec["cards"]) is list and len(spec["cards"]) == 1,
             "workflow context requires one default-v2 card and fixed exposure budgets")
    card = spec["cards"][0]
    _require(type(card) is dict and set(card) == {"root", "relative_path", "sha256"},
             "exact workflow context source provenance required")
    root_parts, relative_parts = _relative(card["root"]), _relative(card["relative_path"])
    _require(root_parts[:2] == ("artifacts", "rsi-memory-v1") and len(root_parts) > 2
             and "memories" in relative_parts and relative_parts[-1].endswith(".json")
             and type(card["sha256"]) is str and _HASH.fullmatch(card["sha256"]),
             "unsafe workflow context source provenance")


def _row(row):
    _require(type(row) is dict and row.get("arm") == "none"
             and row.get("role") in ("calibration", "target")
             and not any(k in row for k in ("memory", "memory_control"))
             and all(type(row.get(k)) is str and _COMPONENT.fullmatch(row[k])
                     for k in ("cell_id", "scenario_id", "task_id")),
             "workflow context must retain an explicit legacy NONE target row")


def _implementation(helper_bytes):
    paths = {"context_module_sha256": Path(context.__file__),
             "stage_helper_sha256": Path(__file__),
             "source_evidence_helper_sha256": Path(source_evidence.__file__),
             "renderer_helper_sha256": Path(transferable_lessons.__file__),
             "lesson_module_sha256": Path(lessons.__file__)}
    raw = {key: path.read_bytes() for key, path in paths.items()}
    if helper_bytes is not None:
        _require(type(helper_bytes) is dict, "frozen helper bytes must be a mapping")
        for key in ("stage_helper_sha256", "source_evidence_helper_sha256", "renderer_helper_sha256"):
            _require(helper_bytes.get(paths[key].name) == raw[key], "workflow context helper bytes changed")
    return {**{key: _sha(value) for key, value in raw.items()},
            "definition_sha256": context.canonical_sha256(context.context_definition()),
            "frame_sha256": _sha((context.CONTEXT_PREFIX + context.CONTEXT_SUFFIX).encode())}


def _resolved(mode, status, body):
    frame = "" if body is None else context.CONTEXT_PREFIX + body + context.CONTEXT_SUFFIX
    return {"mode": mode, "selection_status": status,
        "body_sha256": _sha((body or "").encode()), "body_bytes": len((body or "").encode()),
        "context_sha256": _sha(frame.encode()), "context_bytes": len(frame.encode()),
        "delivery_scope": "native_argument_inclusion",
        "provider_user_message_observation": "not_observed", "model_application": "unknown"}


def _prepare(row, spec, *, project_root, declared_edges_path, expected_descriptor_sha256,
             encode, tokenizer_id, helper_bytes):
    _row(row)
    validate_workflow_context_config(spec)
    project_root = _root(project_root)
    public_relative = f"{row['scenario_id']}/public/coding_tasks/{row['task_id']}.md"
    public_raw = safe._read(safe.PUBLIC_SCENARIO_ROOT, public_relative, safe.MAX_ISSUE_BYTES)
    files = {"public-task.txt": public_raw}
    admission, render, body, metadata = None, None, None, None
    if spec["mode"] == "lesson":
        _require(type(expected_descriptor_sha256) is str and _HASH.fullmatch(expected_descriptor_sha256),
                 "exact source-pool descriptor SHA required")
        descriptor = _root(declared_edges_path)
        descriptor_raw = safe._read(descriptor.parent, descriptor.name, safe.MAX_JSON_BYTES)
        _require(_sha(descriptor_raw) == expected_descriptor_sha256, "source-pool descriptor changed")
        provenance = spec["cards"][0]
        source_root = project_root / provenance["root"]
        card, proof = source_evidence.admit_transferable_source_memory(
            source_root, provenance["relative_path"], provenance["sha256"],
            target_scenario_id=row["scenario_id"], target_task_id=row["task_id"],
            arm="matched", declared_edges_path=descriptor,
            expected_descriptor_sha256=expected_descriptor_sha256)
        _require(type(card) is lessons.TransferableLessonMemory
                 and proof.get("schema_version") == "rsi-memory-v1.transferable-source-admission/v2"
                 and proof.get("audience") == "harness_only_never_writer"
                 and proof.get("arm") == "matched"
                 and proof.get("capture_format") == context.VARIANT_ID
                 and proof.get("selection_rule") == "public_concept_overlap"
                 and proof.get("source_memory_sha256") == card.content_sha256 == provenance["sha256"]
                 and proof.get("source_memory_file") == provenance["relative_path"]
                 and proof.get("source_task_id") == card.source_task_id != row["task_id"]
                 and proof.get("source_revision") == card.source_revision
                 and proof.get("target_scenario_id") == row["scenario_id"]
                 and proof.get("target_task_id") == row["task_id"]
                 and proof.get("descriptor_sha256") == expected_descriptor_sha256
                 and all(proof.get(k) is True for k in ("source_target_passed", "source_regression_passed",
                     "source_cleanup_proven", "source_capture_candidate_unchanged")),
                 "source context admission identity or lifecycle differs")
        card_raw = safe._read(source_root, provenance["relative_path"], safe.MAX_JSON_BYTES)
        _require(lessons.read_transferable_memory_card(source_root, provenance["relative_path"]) == card,
                 "source context card changed after admission")
        bank_admission = {"schema": "rsi-memory-v1.transferable-bank-admission/v2", "cards": [proof]}
        admission = {"file": "source-admissions.json",
            "canonical_sha256": context.canonical_sha256(bank_admission),
            "selection_label": "matched", "selection_label_scope": "source-selection-only-not-experiment-arm"}
        rendered = transferable_lessons.render_transferable_lessons((card,), public_raw.decode("utf-8"),
            encode=encode, tokenizer_id=tokenizer_id, variant_id=context.VARIANT_ID,
            max_bytes=context.MAX_BODY_BYTES, max_tokens=context.MAX_PROXY_TOKENS)
        metadata = rendered.to_dict()
        metadata.pop("body")
        metadata = json.loads(json.dumps(metadata, ensure_ascii=False, allow_nan=False))
        body = rendered.body if rendered.exposed else None
        render = {"file": "render.json", "metadata_sha256": context.canonical_sha256(metadata),
            "variant_id": context.VARIANT_ID, "body_file": "body.txt", "body_sha256": rendered.body_sha256,
            "bank_sha256": rendered.bank_sha256, "selected_memory_ids": list(rendered.selected_memory_ids),
            "selected_card_sha256s": list(rendered.selected_card_sha256s), "byte_count": rendered.byte_count,
            "proxy_tokens": rendered.proxy_tokens, "max_bytes": context.MAX_BODY_BYTES,
            "max_tokens": context.MAX_PROXY_TOKENS, "tokenizer_id": tokenizer_id}
        files.update({"card-0.json": card_raw, "source-admissions.json": _json(bank_admission),
                      "render.json": _json(metadata), "body.txt": rendered.body.encode("utf-8")})
        _require(safe._read(source_root, provenance["relative_path"], safe.MAX_JSON_BYTES) == card_raw
                 and safe._read(descriptor.parent, descriptor.name, safe.MAX_JSON_BYTES) == descriptor_raw,
                 "source context changed during freeze verification")
    status = "not_assigned" if spec["mode"] == "none" else "selected" if body is not None else "abstained"
    manifest = {"schema": context.MANIFEST_SCHEMA, "cell_id": row["cell_id"],
        "scenario_id": row["scenario_id"], "task_id": row["task_id"], "actual_arm": "none",
        "assignment": json.loads(json.dumps(spec)), "public_task_sha256": _sha(public_raw),
        "files": {name: _sha(raw) for name, raw in files.items()}, "source_admission": admission,
        "render": render, "resolved": _resolved(spec["mode"], status, body),
        "implementation": _implementation(helper_bytes)}
    _require(safe._read(safe.PUBLIC_SCENARIO_ROOT, public_relative, safe.MAX_ISSUE_BYTES) == public_raw,
             "workflow context public query changed")
    return manifest, files


@contextmanager
def _directory(path):
    path = _root(path)
    fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for part in path.parts[1:]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def _new_directory(output, cell_id):
    with _directory(output) as fd:
        try:
            os.mkdir("workflow-contexts", 0o700, dir_fd=fd)
        except FileExistsError:
            pass
        child = os.open("workflow-contexts", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
        try:
            os.mkdir(cell_id, 0o700, dir_fd=child)
            os.fsync(child)
        finally:
            os.close(child)
        os.fsync(fd)


def _write_new(directory, name, raw):
    _require("/" not in name and name not in ("", ".", ".."), "invalid context filename")
    with _directory(directory) as parent:
        fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                     0o600, dir_fd=parent)
        try:
            with os.fdopen(fd, "wb", closefd=False) as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(fd)
        finally:
            os.close(fd)
        os.fsync(parent)


def _dto(manifest, body_raw, manifest_ref):
    render, admission = manifest["render"], manifest["source_admission"]
    return context.WorkflowLessonContext(mode=manifest["resolved"]["mode"],
        selection_status=manifest["resolved"]["selection_status"],
        public_task_sha256=manifest["public_task_sha256"], manifest_path=manifest_ref["path"],
        manifest_sha256=manifest_ref["sha256"], body=body_raw.decode("utf-8") if body_raw else None,
        bank_sha256=render["bank_sha256"] if render else None,
        selected_memory_ids=tuple(render["selected_memory_ids"]) if render else (),
        selected_card_sha256s=tuple(render["selected_card_sha256s"]) if render else (),
        source_admission_sha256=admission["canonical_sha256"] if admission else None,
        render_metadata_sha256=render["metadata_sha256"] if render else None)


def freeze_workflow_lesson_context(output, row, context_spec, *, project_root,
        declared_edges_path, expected_descriptor_sha256, encode, tokenizer_id, helper_bytes=None):
    """Admit, render and exclusively freeze; never assign legacy row memory."""
    output = _root(output)
    manifest, files = _prepare(row, context_spec, project_root=project_root,
        declared_edges_path=declared_edges_path, expected_descriptor_sha256=expected_descriptor_sha256,
        encode=encode, tokenizer_id=tokenizer_id, helper_bytes=helper_bytes)
    raw = _json(manifest)
    _require(len(raw) <= MAX_MANIFEST_BYTES, "workflow context manifest exceeds its bound")
    relative = f"workflow-contexts/{row['cell_id']}/manifest.json"
    _new_directory(output, row["cell_id"])
    directory = output / "workflow-contexts" / row["cell_id"]
    for name, data in files.items():
        _write_new(directory, name, data)
    _write_new(directory, "manifest.json", raw)
    ref = {"path": relative, "sha256": _sha(raw)}
    return _dto(manifest, files.get("body.txt"), ref), ref


def require_workflow_lesson_context(output, row, context_spec, manifest_ref, *, project_root,
        declared_edges_path, expected_descriptor_sha256, encode, tokenizer_id, helper_bytes=None):
    """Re-admit and deterministically rebuild all context facts before execution."""
    _row(row)
    output = _root(output)
    relative = f"workflow-contexts/{row['cell_id']}/manifest.json"
    _require(type(manifest_ref) is dict and set(manifest_ref) == {"path", "sha256"}
             and manifest_ref["path"] == relative and type(manifest_ref["sha256"]) is str
             and _HASH.fullmatch(manifest_ref["sha256"]), "workflow context manifest reference differs")
    raw = safe._read(output, relative, MAX_MANIFEST_BYTES)
    _require(_sha(raw) == manifest_ref["sha256"], "workflow context manifest changed")
    manifest = card_io._decode_json(raw)
    expected, files = _prepare(row, context_spec, project_root=project_root,
        declared_edges_path=declared_edges_path, expected_descriptor_sha256=expected_descriptor_sha256,
        encode=encode, tokenizer_id=tokenizer_id, helper_bytes=helper_bytes)
    _require(type(manifest) is dict and set(manifest) == MANIFEST_FIELDS and manifest == expected,
             "workflow context source, query, rendering or implementation changed")
    prefix = f"workflow-contexts/{row['cell_id']}/"
    for name, expected_raw in files.items():
        _require(safe._read(output, prefix + name, safe.MAX_JSON_BYTES) == expected_raw,
                 "workflow context archive changed")
    with _directory(output / "workflow-contexts" / row["cell_id"]) as fd:
        _require(set(os.listdir(fd)) == set(files) | {"manifest.json"},
                 "workflow context archive contains unregistered files")
    _require(safe._read(output, relative, MAX_MANIFEST_BYTES) == raw,
             "workflow context manifest changed during verification")
    return _dto(manifest, files.get("body.txt"), manifest_ref)
