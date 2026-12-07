"""Codex agent overlay with the original canonical Xarray formal environment.

This is a separate adapter, not a change to legacy task-environment guards.
Binding performs fresh trusted admission of both image identities. Verification
reads bounded metadata only; it never admits an image or loads a runtime.
"""
from __future__ import annotations
from pathlib import Path

from tools.rsi_memory_study.multirepo_inventory import ROOT, validate_repo_spec
from tools.rsi_memory_study.run_sequence import canonical, file_sha
from agent_memory_lab.experiment_orchestrator.memory_probe_application import _write_json

SCHEMA = "rsi-memory-v1.codex-agent-original-formal-environment/v1"
MODE = "qualified_codex_agent_overlay_original_fixed_parent_formal_image"


def _require(value, reason):
    if not value: raise ValueError(reason)


def parent_environment_pin(spec):
    validate_repo_spec(spec)
    _require(spec.catalog_mode == "task-environment" and spec.task_environment_manifest_path is not None
             and spec.task_environment_manifest_sha256 is not None,
             "exact qualified canonical task environment required")
    return {"path": spec.task_environment_manifest_path, "sha256": spec.task_environment_manifest_sha256}


def _observation(image):
    from agent_memory_lab.execution.container_image_admission import TrustedContainerImageAdmission, _trusted_image_evidence_sha256
    _require(type(image) is TrustedContainerImageAdmission, "fresh trusted image admission required")
    return {"image_content_id": image.image_content_id, "image_reference": image.image_reference,
        "platform": image.platform, "python_version": image.python_version,
        "cli_versions": [{"cli_id": row.cli_id, "executable_path": str(row.executable_path), "version": row.version} for row in image.cli_versions],
        "dependency_versions": [{"name": row.name, "version": row.version} for row in image.dependency_versions],
        "trusted_admission_evidence_sha256": _trusted_image_evidence_sha256(image)}


def verify_codex_environment_record(output, config, spec, binding):
    """Check a source-pinned adapter record without reconstructing admissions."""
    from tools.rsi_memory_study.codex_multirepo_images import validate_image_binding
    from tools.rsi_memory_study.sequence_audit import _read, _sha, _hash
    validate_image_binding(binding, repo_spec=spec, require_qualified=True)
    _require(config.get("task_environment") == parent_environment_pin(spec)
        and config.get("codex_environment_mode") == MODE and config.get("codex_image_binding") == binding.metadata(),
        "Codex adapter config differs from canonical parent environment and qualified overlay")
    value, _ = _read(Path(output) / "codex-task-environment-admission.json", Path(output))
    agent, formal = value.get("agent_image", {}), value.get("formal_image", {})
    parent_document, parent_raw = _read(ROOT / spec.task_environment_manifest_path, ROOT)
    _require(_sha(parent_raw) == spec.task_environment_manifest_sha256, "canonical parent environment changed")
    _require(value.get("schema") == SCHEMA and value.get("mode") == MODE
        and value.get("repo_spec") == spec.metadata() and value.get("codex_image_binding") == binding.metadata()
        and value.get("config_sha256") == canonical(config) and value.get("parent_environment") == parent_environment_pin(spec)
        and value.get("formal_image_unchanged") is True and value.get("separate_image_admissions") is True
        and value.get("formal_catalog_uses_parent_image") is True
        and value.get("task_ids") == list(spec.task_ids) and value.get("network_none") is True
        and formal.get("image_content_id") == spec.image_content_id == binding.parent_solver_image_content_id
        and agent.get("image_content_id") == binding.image_content_id and agent.get("image_content_id") != formal.get("image_content_id")
        and agent.get("platform") == formal.get("platform") == "linux/arm64"
        and agent.get("python_version") == formal.get("python_version")
        and agent.get("dependency_versions") == formal.get("dependency_versions")
        and value.get("resources") == parent_document.get("resources")
        and _hash(agent.get("trusted_admission_evidence_sha256")) and _hash(formal.get("trusted_admission_evidence_sha256")),
        "two-image adapter admission or resource isolation unproven")
    for name, expected in (("parent-environment.json", spec.task_environment_manifest_sha256),
            ("parent-solver.lock.json", spec.solver_lock_sha256), ("codex-solver.lock.json", binding.solver_lock_sha256)):
        _, raw = _read(Path(output) / "codex-task-environment" / name, Path(output))
        _require(_sha(raw) == expected, "archived adapter identity changed")
    return value


def bind_codex_environment(study, output, config, spec, binding):
    from agent_memory_lab.execution.container_image_admission import TrustedContainerImageAdmission
    from agent_memory_lab.experiment_orchestrator.memory_probe_environment import admit_probe_solver_image
    from tools.rsi_memory_study.codex_multirepo_images import require_admitted_codex_image, validate_image_binding
    from tools.rsi_memory_study.task_environment import (
        verify_task_environment, _build_catalog, PUBLIC_SOLVER_HINT, load_probe_task, probe_task_content_sha256,
    )
    output = Path(output); pin = parent_environment_pin(spec)
    validate_image_binding(binding, repo_spec=spec, require_qualified=True)
    _require(config.get("task_environment") == pin and config.get("codex_environment_mode") == MODE,
        "exact separate-image Codex environment configuration required")
    proof = verify_task_environment(ROOT, pin, expected_scenario_id=spec.scenario_id, expected_task_ids=spec.task_ids)
    _require(proof["image_content_id"] == spec.image_content_id == binding.parent_solver_image_content_id
        and proof["solver_lock_sha256"] == spec.solver_lock_sha256 == binding.parent_solver_lock_sha256
        and set(proof["core"]["tasks"]) == set(spec.task_ids), "canonical formal parent environment changed")
    agent_image = study.backend.agent_runtime.image
    require_admitted_codex_image(agent_image, binding=binding, repo_spec=spec)
    formal_image = admit_probe_solver_image(output / "codex-formal-parent-admission", lock_path=ROOT / spec.solver_lock_path)
    _require(type(formal_image) is TrustedContainerImageAdmission and formal_image.image_content_id == spec.image_content_id
        and formal_image.image_reference == proof["image_reference"] and formal_image is not agent_image,
        "original fixed formal image must be freshly admitted separately")
    core = proof["core"]; initial_config = canonical(config)
    from agent_memory_lab.execution.new_five_native_build import scope_from_core
    native_scope = scope_from_core(core, formal_image_content_id=formal_image.image_content_id,
        agent_image_content_id=agent_image.image_content_id)
    if native_scope is not None:
        study.backend.new_five_native_build_scope = native_scope
    from agent_memory_lab.execution.new_five_matplotlib_artifacts import scope_from_core as artifact_scope_from_core
    artifact_scope = artifact_scope_from_core(core, formal_image_content_id=formal_image.image_content_id,
        agent_image_content_id=agent_image.image_content_id)
    if artifact_scope is not None:
        study.backend.matplotlib_diagnostic_artifact_scope = artifact_scope
    from agent_memory_lab.execution.new_five_pytest_cache import scope_from_core as cache_scope_from_core
    cache_scope = cache_scope_from_core(core, formal_image_content_id=formal_image.image_content_id,
        agent_image_content_id=agent_image.image_content_id)
    if cache_scope is not None:
        study.backend.pytest_cache_execution_scope = cache_scope
    public_link_scope = None
    if "public_repository_links" in core:
        from agent_memory_lab.execution.new_five_public_links import scope_from_core as link_scope_from_core
        public_link_scope = link_scope_from_core(core)
        study.backend.public_repository_link_scope = public_link_scope
    archives = {"parent-environment.json": (ROOT / pin["path"]).read_bytes(),
        "parent-solver.lock.json": (ROOT / spec.solver_lock_path).read_bytes(),
        "codex-solver.lock.json": (ROOT / binding.solver_lock_path).read_bytes()}
    archive = output / "codex-task-environment"; archive.mkdir(exist_ok=False)
    for name, raw in archives.items(): (archive / name).write_bytes(raw)
    record = {"schema": SCHEMA, "mode": MODE, "repo_spec": spec.metadata(), "codex_image_binding": binding.metadata(),
        "config_sha256": initial_config, "parent_environment": pin, "task_ids": list(spec.task_ids),
        "agent_image": _observation(agent_image), "formal_image": _observation(formal_image),
        "formal_image_unchanged": True, "separate_image_admissions": True, "formal_catalog_uses_parent_image": True,
        "resources": core["resources"], "network_none": True,
        "qualification_scope": "Original fixed formal environment remains pinned; fresh Codex overlay smoke/native qualification is separate."}
    _write_json(output / "codex-task-environment-admission.json", record)
    record_sha = file_sha(output / "codex-task-environment-admission.json")
    virtual = output / "codex-task-environment-store"
    def loader(path, task_id):
        _require(Path(path) == virtual / spec.scenario_id and task_id in spec.task_ids, "Codex environment assignment differs")
        projection = load_probe_task(ROOT / core["scenario_root"], task_id)
        _require(probe_task_content_sha256(projection) == core["tasks"][task_id]["projection_sha256"], "public task projection changed")
        return projection
    def builder(catalog, scenario_id, projection):
        _require(study.backend.agent_runtime.image is agent_image, "Codex agent image changed")
        return _build_catalog(catalog, scenario_id, projection, core, formal_image)
    study.backend.scenario_store = virtual; study.backend.scenario_loader = loader
    study.backend.catalog_builder = builder; study.backend.public_solver_hint = PUBLIC_SOLVER_HINT
    def require_frozen():
        validate_image_binding(binding, repo_spec=spec, require_qualified=True)
        _require(canonical(config) == initial_config and study.backend.agent_runtime.image is agent_image
            and getattr(study.backend, "new_five_native_build_scope", None) == native_scope
            and getattr(study.backend, "matplotlib_diagnostic_artifact_scope", None) == artifact_scope
            and getattr(study.backend, "pytest_cache_execution_scope", None) == cache_scope
            and getattr(study.backend, "public_repository_link_scope", None) == public_link_scope
            and study.image_id == binding.image_content_id and study.backend.scenario_store == virtual
            and study.backend.scenario_loader is loader and study.backend.catalog_builder is builder
            and study.backend.public_solver_hint == PUBLIC_SOLVER_HINT
            and file_sha(output / "solver-image.lock.json") == binding.solver_lock_sha256
            and file_sha(output / "codex-task-environment-admission.json") == record_sha
            and verify_task_environment(ROOT, pin, expected_scenario_id=spec.scenario_id, expected_task_ids=spec.task_ids) == proof,
            "Codex two-image environment binding changed")
        for name, raw in archives.items(): _require((archive / name).read_bytes() == raw, "Codex environment archive changed")
        for task_id in spec.task_ids: builder(study.backend.spec.evaluator.catalog, spec.scenario_id, loader(virtual / spec.scenario_id, task_id))
        verify_codex_environment_record(output, config, spec, binding)
    require_frozen()
    return require_frozen
