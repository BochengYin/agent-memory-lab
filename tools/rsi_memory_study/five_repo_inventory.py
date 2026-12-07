"""Explicit, pinned extension of the unchanged original four-repository scope.

Activation is process-local and never inferred from a repository name. The
manifest contains public RepoSpec metadata only; native qualification and image
admission remain separate gates. Private oracle and reference bodies are not read.
"""
from __future__ import annotations

from dataclasses import fields
import hashlib
import json
from pathlib import Path, PurePosixPath
import re

from tools.rsi_memory_study import multirepo_inventory as base

SCHEMA = "rsi-memory-v1.five-repo-scope-extension/v1"
NEW_REPO_IDS = ("pytest", "pylint", "scikit-learn", "matplotlib", "astropy")
_HASH = re.compile(r"[a-f0-9]{64}\Z")
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,159}\Z")
_active = None


def _require(value, message):
    if not value:
        raise ValueError(message)


def _relative(value):
    _require(type(value) is str and value and "\\" not in value and "\0" not in value,
             "ordinary relative extension path required")
    path = PurePosixPath(value)
    _require(not path.is_absolute() and path.as_posix() == value and ".." not in path.parts,
             "ordinary relative extension path required")
    return value


def _raw_pin(path, digest):
    _require(type(digest) is str and _HASH.fullmatch(digest), "exact extension SHA256 required")
    path = Path(path)
    path = path if path.is_absolute() else base.ROOT / path
    _require(path.is_relative_to(base.ROOT) and ".." not in path.parts,
             "repository-contained extension manifest required")
    relative = _relative(path.relative_to(base.ROOT).as_posix())
    raw = base._read(relative)
    _require(hashlib.sha256(raw).hexdigest() == digest, "scope extension manifest changed")
    return {"path": relative, "sha256": digest}, raw


def _document(raw):
    def pairs(items):
        result = {}
        for key, value in items:
            _require(key not in result, "duplicate scope extension field")
            result[key] = value
        return result
    value = json.loads(raw, object_pairs_hook=pairs,
        parse_constant=lambda _: (_ for _ in ()).throw(ValueError("nonfinite scope extension field")))
    _require(type(value) is dict and set(value) == {"schema", "repositories"}
             and value["schema"] == SCHEMA, "unsupported scope extension manifest")
    rows = value["repositories"]
    _require(type(rows) is list and len(rows) == len(NEW_REPO_IDS)
             and all(type(row) is dict for row in rows)
             and tuple(row.get("repo_id") for row in rows) == NEW_REPO_IDS,
             "exact ordered five-repository extension required")
    result = []
    keys = {field.name for field in fields(base.RepoSpec)}
    for row in rows:
        _require(set(row) == keys, "exact public RepoSpec fields required")
        _require(type(row["qualification"]) is bool and row["qualification"] is False
                 and row["scenario_id"] == "swe-context-" + row["repo_id"] + "-online10-v1"
                 and type(row["task_ids"]) is list and len(row["task_ids"]) == 10
                 and all(type(item) is str and _ID.fullmatch(item) for item in row["task_ids"])
                 and len(set(row["task_ids"])) == 10,
                 "ten unique public tasks and a nonqualification repository required")
        _require(row["catalog_mode"] == "task-environment"
                 and type(row["evaluator_binding_ids"]) is list and len(row["evaluator_binding_ids"]) == 1
                 and all(type(item) is str and _ID.fullmatch(item) for item in row["evaluator_binding_ids"]),
                 "one qualified task-environment parent route required")
        for key in ("scenario_manifest_sha256", "solver_lock_sha256", "task_environment_manifest_sha256"):
            _require(type(row[key]) is str and _HASH.fullmatch(row[key]), "real exact extension artifact SHA256 required")
        _require(type(row["image_content_id"]) is str and row["image_content_id"].startswith("sha256:")
                 and _HASH.fullmatch(row["image_content_id"][7:]), "exact extension image content ID required")
        for key in ("solver_lock_path", "task_environment_manifest_path"):
            _relative(row[key])
        _require(type(row["guidance"]) is str and row["guidance"].strip()
                 and len(row["guidance"].encode()) <= 4096 and "\0" not in row["guidance"],
                 "bounded public extension guidance required")
        result.append(base.RepoSpec(**{**row, "task_ids": tuple(row["task_ids"]),
                                      "evaluator_binding_ids": tuple(row["evaluator_binding_ids"])}))
    _require(len({spec.scenario_id for spec in result}) == len(result)
             and not {spec.scenario_id for spec in result} & {spec.scenario_id for spec in base.REPO_SPECS},
             "extension scenarios must be separate from original repositories")
    return tuple(result)


def load_extension(path, sha256):
    """Activate exactly one caller-pinned five-repository scope in this process."""
    global _active
    pin, raw = _raw_pin(path, sha256)
    specs = _document(raw)
    _require(_active is None or _active == (pin, specs), "another scope extension is already active")
    prior = _active
    _active = (pin, specs)
    try:
        for spec in specs:
            base.verify_repo_files(spec)
    except Exception:
        _active = prior
        raise
    return specs


def active_extension():
    """Recheck immutable manifest bytes on every use, including qualification."""
    if _active is None:
        return None
    pin, specs = _active
    _, raw = _raw_pin(pin["path"], pin["sha256"])
    _require(_document(raw) == specs, "active scope extension changed")
    from tools.rsi_memory_study.five_repo_qualification import qualification_admission_policy
    return {"manifest": dict(pin), "repo_ids": list(NEW_REPO_IDS), "schema": SCHEMA,
        "qualification_admission_policy": qualification_admission_policy()}


def active_specs():
    active_extension()
    return () if _active is None else _active[1]


def configuration_extension():
    value = active_extension()
    if value is None:
        return {}
    from tools.rsi_memory_study.evaluation_scalar_audit import CONTRACT
    return {"scope_extension": value, "evaluation_scalar_diagnostics_contract": dict(CONTRACT)}


def verify_configuration_extension(config):
    expected = configuration_extension()
    return (config.get("scope_extension") == expected.get("scope_extension")
            and config.get("evaluation_scalar_diagnostics_contract") == expected.get("evaluation_scalar_diagnostics_contract"))


def archive_extension(output, config):
    _require(verify_configuration_extension(config), "configuration scope extension differs")
    extension = active_extension()
    if extension is not None:
        pin = extension["manifest"]
        _, raw = _raw_pin(pin["path"], pin["sha256"])
        with (Path(output) / "scope-extension-manifest.json").open("xb") as stream:
            stream.write(raw)


def verify_archived_extension(output, config):
    if not verify_configuration_extension(config):
        return False
    extension = active_extension()
    if extension is None:
        return True
    pin = extension["manifest"]
    path = Path(output) / "scope-extension-manifest.json"
    return (path.is_file() and not path.is_symlink() and path.stat().st_size <= 16777216
            and hashlib.sha256(path.read_bytes()).hexdigest() == pin["sha256"])
