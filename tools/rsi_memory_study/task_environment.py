"""Pin a diagnostic task environment without editing the formal evaluator catalog.

Qualification is provider-free. Reference content stays inside the trusted
qualifier; this module reads only its hashes and partition verdicts. These are
commitments to trusted harness records, not independent proof of reexecution.
"""
from __future__ import annotations

import argparse
from dataclasses import asdict, replace
import hashlib
import json
from pathlib import Path, PurePosixPath
import re

from agent_memory_lab.experiment_orchestrator.learning_production_application import load_frozen_learning_runtime
from agent_memory_lab.experiment_orchestrator.memory_probe_environment import (
    admit_probe_solver_image, probe_solver_admission_request,
)
from agent_memory_lab.experiment_orchestrator.memory_probe_scenarios import (
    load_probe_task, probe_task_content_sha256,
)
from agent_memory_lab.experiment_orchestrator import memory_probe_writer_evidence as safe
from agent_memory_lab.repository_scenario.validation import load_repository_scenario
from agent_memory_lab.models.evaluation import EvaluationPartition, EvaluationPartitionStatus

RECIPE_SCHEMA = "rsi-memory-v1.task-environment-recipe/v1"
MANIFEST_SCHEMA = "rsi-memory-v1.task-environment/v1"
ADMISSION_SCHEMA = "rsi-memory-v1.task-environment-admission/v1"
PUBLIC_SOLVER_HINT = (
    "The qualified offline task environment supplies the local test dependencies. "
    "From the repository root, use python -m pytest for visible tests. "
    "The environment selects its pinned task interpreter for the mounted candidate. "
    "Inspect and implement the current repository using local tools."
)
_CORE_KEYS = {"scenario_id", "scenario_root", "scenario_yaml_sha256", "solver_lock",
              "parent_catalog_sha256", "parent_binding_id", "resources", "tasks"}
_NATIVE_KEY = "native_build_execution"
_OPTIONAL_CORE_KEYS = {_NATIVE_KEY, "task_interpreters", "task_interpreter_observations", "public_repository_links", "pytest_cache_execution",
    "matplotlib_diagnostic_artifacts", "matplotlib_diagnostic_artifact_observations"}
_HASH = re.compile(r"[a-f0-9]{64}")
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,159}")
_ROOT = Path(__file__).resolve().parents[2]


class TaskEnvironmentError(ValueError):
    pass


def _require(value, reason):
    if not value:
        raise TaskEnvironmentError(reason)


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False).encode()


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _expected_verdicts(kind):
    return {EvaluationPartition.TARGET.value: (EvaluationPartitionStatus.FAIL.value
                if kind == "baseline" else EvaluationPartitionStatus.PASS.value),
            EvaluationPartition.REGRESSION.value: EvaluationPartitionStatus.PASS.value}


def _relative(value):
    _require(type(value) is str and value and "\\" not in value and "\0" not in value,
             "invalid environment path")
    p = PurePosixPath(value)
    _require(not p.is_absolute() and p.as_posix() == value and ".." not in p.parts
             and p.parts and p.parts[0] != ".", "invalid environment path")
    return value


def _read(root, path, limit=safe.MAX_JSON_BYTES):
    return safe._read(root, _relative(path), limit)


def _document(raw):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            _require(key not in result, "duplicate environment JSON field")
            result[key] = value
        return result
    def constant(_):
        raise TaskEnvironmentError("nonfinite environment JSON")
    value = json.loads(raw, object_pairs_hook=unique, parse_constant=constant)
    _require(type(value) is dict, "environment document must be an object")
    return value


def _pin(root, pin):
    _require(type(pin) is dict and set(pin) == {"path", "sha256"}
             and type(pin["sha256"]) is str and _HASH.fullmatch(pin["sha256"]),
             "environment artifact needs an exact path and hash")
    raw = _read(root, pin["path"])
    _require(_sha(raw) == pin["sha256"], "environment artifact content changed")
    return raw


def _catalog():
    return load_frozen_learning_runtime().execution_environment_runtime.construction_spec.evaluator.catalog


def _tree(root, relative):
    directory = safe._path(root, _relative(relative), directory=True)
    files, total = {}, 0
    for path in sorted(directory.rglob("*")):
        _require(not path.is_symlink(), "scenario contains a symlink")
        if path.is_dir():
            continue
        name = path.relative_to(directory).as_posix()
        raw = _read(root, relative + "/" + name, 128 * 1024 * 1024)
        total += len(raw)
        _require(total <= 512 * 1024 * 1024 and len(files) < 4096,
                 "scenario exceeds diagnostic bounds")
        files[name] = _sha(raw)
    _require(bool(files), "scenario is empty")
    return files


def _validate_core(root, core, parent):
    _require(type(core) is dict and _CORE_KEYS <= set(core) <= _CORE_KEYS | _OPTIONAL_CORE_KEYS, "invalid environment core fields")
    _require(type(core["scenario_id"]) is str and _ID.fullmatch(core["scenario_id"]),
             "invalid environment scenario identity")
    _require(core["parent_catalog_sha256"] == parent.content_sha256,
             "environment parent catalog changed")
    if "pytest_cache_execution" in core:
        from agent_memory_lab.execution.new_five_pytest_cache import validate_pytest_cache_execution
        validate_pytest_cache_execution(core["pytest_cache_execution"], scenario_id=core["scenario_id"])
    if "matplotlib_diagnostic_artifacts" in core or "matplotlib_diagnostic_artifact_observations" in core:
        from agent_memory_lab.execution.new_five_matplotlib_artifacts import validate_policy
        validate_policy(core.get("matplotlib_diagnostic_artifacts"), scenario_id=core["scenario_id"])
        _require(core.get("native_build_execution", {}).get("repo_id") == "matplotlib",
            "diagnostic output isolation requires its exact native Matplotlib environment")
        _require("matplotlib_diagnostic_artifact_observations" in core,
            "diagnostic output policy requires actual public creation/lifecycle evidence")
    matches = [r for r in parent.routes if r.binding_id == core["parent_binding_id"]]
    _require(len(matches) == 1, "environment needs exactly one parent route")
    expected_resources = asdict(matches[0].resources)
    if _NATIVE_KEY in core:
        from agent_memory_lab.execution.new_five_native_build import validate_native_build_execution, native_resources
        validate_native_build_execution(core[_NATIVE_KEY], scenario_id=core["scenario_id"])
        expected_resources = native_resources(core[_NATIVE_KEY])
    if "public_repository_links" in core:
        from agent_memory_lab.execution.new_five_public_links import validate_public_link_policy
        validate_public_link_policy(core["public_repository_links"], scenario_id=core["scenario_id"])
    _require(core["resources"] == expected_resources,
             "environment resources differ from the pinned parent route")
    _require(_sha(_read(root, core["scenario_root"] + "/scenario.yaml"))
             == core["scenario_yaml_sha256"], "scenario manifest changed")
    scenario = load_repository_scenario(root / _relative(core["scenario_root"]))
    _require(scenario.scenario_id == core["scenario_id"]
             and scenario.code_state_policy.value == "reset", "environment requires a reset scenario")
    tasks = core["tasks"]
    _require(type(tasks) is dict and 1 <= len(tasks) <= 12
             and set(tasks) == {t.coding_task_id for t in scenario.coding_tasks},
             "environment task set differs from the complete scenario")
    if "task_interpreters" in core:
        from tools.rsi_memory_study.task_interpreters import validate_task_interpreters
        validate_task_interpreters(core["task_interpreters"], scenario_id=core["scenario_id"], task_ids=tasks)
    projections = {}
    for task_id, row in tasks.items():
        _require(type(task_id) is str and _ID.fullmatch(task_id)
                 and type(row) is dict and set(row) == {
                     "projection_sha256", "repository_revision", "upstream_revision"},
                 "invalid environment task commitment")
        task = load_probe_task(root / core["scenario_root"], task_id)
        source = task.coding_tasks[0].repository_source
        _require(source is not None and probe_task_content_sha256(task) == row["projection_sha256"]
                 and source.revision == row["repository_revision"]
                 and source.upstream_revision == row["upstream_revision"],
                 "environment task projection or revision changed")
        projections[task_id] = task
    lock_raw = _pin(root, core["solver_lock"])
    lock = _document(lock_raw)
    request = probe_solver_admission_request(root / core["solver_lock"]["path"])
    _require(lock.get("image_reference") == request.image_reference
             and lock.get("image_content_id", "").startswith("sha256:")
             and _HASH.fullmatch(lock["image_content_id"][7:]), "invalid environment solver lock")
    if "matplotlib_diagnostic_artifacts" in core:
        from agent_memory_lab.execution.new_five_matplotlib_artifacts import validate_observations
        validate_observations(_document(_pin(root, core["matplotlib_diagnostic_artifact_observations"])),
            read_ref=lambda pin: _pin(root, pin), formal_image_content_id=lock["image_content_id"])
    if "task_interpreter_observations" in core:
        from tools.rsi_memory_study.task_interpreters import verify_task_interpreter_observations
        _require("task_interpreters" in core, "public interpreter observations need the complete expected policy")
        observations = _document(_pin(root, core["task_interpreter_observations"]))
        verify_task_interpreter_observations(observations, core, image_content_id=lock["image_content_id"],
            read_ref=lambda pin: _document(_pin(root, pin)))
    return matches[0], projections, lock


def _effective_evaluator_configuration(parent, core):
    if core.get("native_build_execution", {}).get("repo_id") == "matplotlib":
        from agent_memory_lab.execution.new_five_native_build import validate_native_build_execution
        validate_native_build_execution(core["native_build_execution"], scenario_id=core["scenario_id"])
        return _sha(_canonical({"schema": "rsi-memory-v1.finite-matplotlib-evaluator-configuration/v1",
            "parent_configuration_sha256": parent.configuration_sha256,
            "native_build_execution": core["native_build_execution"]}))
    if "pytest_cache_execution" not in core:
        return parent.configuration_sha256
    from agent_memory_lab.execution.new_five_pytest_cache import validate_pytest_cache_execution
    validate_pytest_cache_execution(core["pytest_cache_execution"], scenario_id=core["scenario_id"])
    return _sha(_canonical({"schema": "rsi-memory-v1.finite-pytest-evaluator-configuration/v1",
        "parent_configuration_sha256": parent.configuration_sha256,
        "pytest_cache_execution": core["pytest_cache_execution"]}))


def _commitment(parent, core, task_id, projection, image_id):
    return {"schema": "rsi-memory-v1.task-environment-catalog/v1",
            "core_sha256": _sha(_canonical(core)), "parent_catalog_sha256": parent.content_sha256,
            "task_id": task_id, "projection_sha256": probe_task_content_sha256(projection),
            "evaluator_id": parent.evaluator_id,
            "evaluator_configuration_sha256": _effective_evaluator_configuration(parent, core),
            "image_content_id": image_id, "resources": core["resources"]}


def _build_catalog(parent, original_id, projection, core, image):
    _require(original_id == core["scenario_id"] and parent.content_sha256 == core["parent_catalog_sha256"],
             "environment catalog identity changed")
    task_id = projection.coding_tasks[0].coding_task_id
    row = core["tasks"].get(task_id)
    _require(row is not None and probe_task_content_sha256(projection) == row["projection_sha256"]
             and projection.coding_tasks[0].repository_source.revision == row["repository_revision"],
             "environment catalog projection changed")
    matches = [r for r in parent.routes if r.binding_id == core["parent_binding_id"]]
    expected_resources = asdict(matches[0].resources) if len(matches) == 1 else None
    if _NATIVE_KEY in core:
        from agent_memory_lab.execution.new_five_native_build import validate_native_build_execution, native_resources
        validate_native_build_execution(core[_NATIVE_KEY], scenario_id=core["scenario_id"])
        expected_resources = native_resources(core[_NATIVE_KEY])
    _require(len(matches) == 1 and expected_resources == core["resources"],
             "environment parent route changed")
    commitment = _commitment(parent, core, task_id, projection, image.image_content_id)
    digest = _sha(_canonical(commitment))
    identity = "rsi-task-env-" + digest[:20]
    from agent_memory_lab.models.evaluator_catalog import EvaluatorResourceProfile
    route = replace(matches[0], binding_id=identity, scenario_id=projection.scenario_id,
                    repository_revisions=(row["repository_revision"],), image=image,
                    resources=EvaluatorResourceProfile(**core["resources"]))
    return replace(parent, catalog_id=identity, content_sha256=digest, routes=(route,),
                   configuration_sha256=_effective_evaluator_configuration(parent, core))


def make_recipe(root: Path, *, scenario_id: str, scenario_root: str, solver_lock_path: str,
                parent_binding_id: str | None = None, native_build_execution: dict | None = None,
                task_interpreters: dict | None = None, task_interpreter_observations: dict | None = None,
                public_repository_links: dict | None = None, pytest_cache_execution: dict | None = None,
                matplotlib_diagnostic_artifacts: dict | None = None,
                matplotlib_diagnostic_artifact_observations: dict | None = None) -> dict:
    """Derive all hashes; the caller freezes these bytes before qualification."""
    root = root.resolve()
    parent = _catalog()
    matches = [r for r in parent.routes if r.binding_id == parent_binding_id] if parent_binding_id else [
        r for r in parent.routes if r.scenario_id == "swe-context-sympy-10"][:1]
    _require(len(matches) == 1, "recipe needs one explicit parent route")
    scenario = load_repository_scenario(root / _relative(scenario_root))
    tasks = {}
    for item in scenario.coding_tasks:
        task = load_probe_task(root / scenario_root, item.coding_task_id)
        source = task.coding_tasks[0].repository_source
        _require(source is not None, "environment needs pinned bundled task revisions")
        tasks[item.coding_task_id] = {"projection_sha256": probe_task_content_sha256(task),
                                    "repository_revision": source.revision,
                                    "upstream_revision": source.upstream_revision}
    core = {"scenario_id": scenario_id, "scenario_root": scenario_root,
            "scenario_yaml_sha256": _sha(_read(root, scenario_root + "/scenario.yaml")),
            "solver_lock": {"path": solver_lock_path, "sha256": _sha(_read(root, solver_lock_path))},
            "parent_catalog_sha256": parent.content_sha256,
            "parent_binding_id": matches[0].binding_id,
            "resources": asdict(matches[0].resources), "tasks": tasks}
    if native_build_execution is not None:
        from agent_memory_lab.execution.new_five_native_build import validate_native_build_execution, native_resources
        validate_native_build_execution(native_build_execution, scenario_id=scenario_id)
        core[_NATIVE_KEY] = json.loads(json.dumps(native_build_execution))
        core["resources"] = native_resources(native_build_execution)
    if task_interpreter_observations is not None:
        observations = _document(_pin(root, task_interpreter_observations))
        _require(task_interpreters in (None, observations.get("task_interpreters")),
                 "declared task interpreter policy differs from actual public smoke matrix")
        task_interpreters = observations.get("task_interpreters")
        core["task_interpreter_observations"] = dict(task_interpreter_observations)
    if task_interpreters is not None:
        from tools.rsi_memory_study.task_interpreters import validate_task_interpreters
        validate_task_interpreters(task_interpreters, scenario_id=scenario_id, task_ids=tasks)
        core["task_interpreters"] = json.loads(json.dumps(task_interpreters))
    if public_repository_links is not None:
        from agent_memory_lab.execution.new_five_public_links import validate_public_link_policy
        validate_public_link_policy(public_repository_links, scenario_id=scenario_id)
        core["public_repository_links"] = json.loads(json.dumps(public_repository_links))
    if pytest_cache_execution is not None:
        from agent_memory_lab.execution.new_five_pytest_cache import validate_pytest_cache_execution
        validate_pytest_cache_execution(pytest_cache_execution, scenario_id=scenario_id)
        core["pytest_cache_execution"] = json.loads(json.dumps(pytest_cache_execution))
    if matplotlib_diagnostic_artifacts is not None or matplotlib_diagnostic_artifact_observations is not None:
        core["matplotlib_diagnostic_artifacts"] = matplotlib_diagnostic_artifacts
        core["matplotlib_diagnostic_artifact_observations"] = matplotlib_diagnostic_artifact_observations
    _validate_core(root, core, parent)
    return {"schema": RECIPE_SCHEMA, **core}


def _qualification(root, pin, *, kind, task_id, core, parent, projection, image_id):
    raw = _pin(root, pin)
    result = _document(raw)
    directory = str(PurePosixPath(pin["path"]).parent)
    request_raw = _read(root, directory + "/request.json")
    request = _document(request_raw)
    helper_raw = _read(root, directory + "/qualify.py", safe.MAX_FILE_BYTES)
    expected_catalog = _sha(_canonical(_commitment(parent, core, task_id, projection, image_id)))
    from agent_memory_lab.execution.new_five_native_build import scope_from_core
    native_scope = scope_from_core(core, formal_image_content_id=image_id)
    native_metadata = None if native_scope is None else native_scope.metadata()
    from agent_memory_lab.execution.new_five_pytest_cache import scope_from_core as cache_scope_from_core
    cache_scope = cache_scope_from_core(core, formal_image_content_id=image_id)
    cache_metadata = None if cache_scope is None else cache_scope.metadata()
    interpreter_policy = core.get("task_interpreters", {}).get(task_id)
    link_metadata = None
    if "public_repository_links" in core:
        from agent_memory_lab.execution.new_five_public_links import scope_from_core as link_scope_from_core
        link_metadata = link_scope_from_core(core).metadata()
    _require(request.get("schema") == "rsi-memory-v1.baseline-qualification/v1"
             and request.get("scenario_id") == core["scenario_id"]
             and request.get("task_id") == task_id
             and request.get("projection_sha256") == core["tasks"][task_id]["projection_sha256"]
             and request.get("revision") == core["tasks"][task_id]["repository_revision"]
             and request.get("evaluator_catalog_sha256") == expected_catalog
             and request.get("image_content_id") == image_id
             and request.get("qualification_kind") == kind
             and request.get("qualifier_sha256") == _sha(helper_raw)
             and request.get("provider_called") is False
             and request.get("reference_content_exported") is False,
             "qualification request does not bind this task environment")
    _require(request.get("new_five_native_build_scope") == result.get("new_five_native_build_scope") == native_metadata,
             "qualification native execution policy differs from the pinned environment")
    _require(request.get("pytest_cache_execution_scope") == result.get("pytest_cache_execution_scope") == cache_metadata,
             "qualification Pytest cache execution differs from the pinned environment")
    if cache_scope is not None:
        expected_cache_observation = {"policy": core["pytest_cache_execution"], "outer_argv_observed": True,
            "inherited_environment_override": False}
        _require(result.get("owned_evaluator_cleanup") and all(
            row.get("pytest_cache_execution") == expected_cache_observation
            for row in result["owned_evaluator_cleanup"]),
            "qualification did not observe the outer-only Pytest cache policy on every guard")
    from tools.rsi_memory_study.five_repo_qualification import new_five_scenario
    if new_five_scenario(core["scenario_id"]):
        _require(type(request.get("evaluation_timeout_seconds")) is int and request["evaluation_timeout_seconds"] == 180,
                 "new-five final environment controls require formal180")
    _require(request.get("task_interpreter_policy") == result.get("task_interpreter_policy") == interpreter_policy,
             "qualification interpreter policy differs from the pinned task")
    _require(request.get("public_repository_link_scope") == result.get("public_repository_link_scope") == link_metadata,
             "qualification public-link preservation scope differs from the pinned environment")
    if native_scope is not None:
        from agent_memory_lab.execution.new_five_native_build import formal_native_policy_observation
        _require(result.get("owned_evaluator_cleanup")
                 and all(row.get("native_build_execution") == formal_native_policy_observation(native_scope.repo_id)
                         for row in result["owned_evaluator_cleanup"]),
                 "qualification did not observe the finite native execution policy on every formal guard")
    from tools.rsi_memory_study.five_repo_qualification import qualification_verdicts_valid
    _require(result.get("schema") == "rsi-memory-v1.baseline-result/v1"
             and result.get("scenario_id") == core["scenario_id"] and result.get("task_id") == task_id
             and result.get("request_sha256") == _sha(request_raw)
             and qualification_verdicts_valid(kind, result.get("partition_statuses"), core["scenario_id"])
             and result.get("status") == "completed"
             and result.get("infrastructure_failure_reason") is None
             and result.get("exception_type") is None
             and type(result.get("snapshot_sha256")) is str
             and _HASH.fullmatch(result["snapshot_sha256"])
             and result.get("provider_called") is False
             and result.get("hidden_test_content_exported") is False,
             "qualification did not establish the required partition verdicts")
    flags = ("guard_assets_verified", "evaluator_containers_removed", "evaluator_quiescent",
             "owned_cleanup_proven", "snapshot_unchanged", "all_evaluators_network_none")
    _require(all(result.get(k) is True for k in flags), "qualification lifecycle evidence incomplete")
    owned = result.get("owned_evaluator_cleanup")
    _require(type(owned) is list and owned and all(type(z) is dict and z.get("created") is True
             and z.get("removed") is True and z.get("network_none") is True for z in owned),
             "qualification has no owned evaluator cleanup proof")
    if kind == "reference":
        _require(result.get("qualification_kind") == "reference"
                 and result.get("reference_content_exported") is False
                 and result.get("reference_candidate_removed") is True
                 and not (root / directory / "candidate").exists(),
                 "reference qualification exported or retained its private candidate")
    return {"result_path": pin["path"], "result_sha256": _sha(raw),
            "request_path": directory + "/request.json", "request_sha256": _sha(request_raw),
            "qualifier_path": directory + "/qualify.py", "qualifier_sha256": _sha(helper_raw)}


def verify_task_environment(root: Path, pin: dict, *, expected_scenario_id=None,
                            expected_task_ids=()) -> dict:
    """Return a complete stable proof; expected task subsets never alter it."""
    root = root.resolve()
    try:
        raw = _pin(root, pin)
        document = _document(raw)
        from tools.rsi_memory_study.five_repo_qualification import new_five_scenario, verify_qualification_observations
        is_new_five = new_five_scenario(document.get("scenario_id"))
        expected_keys = _CORE_KEYS | {"schema", "qualifications"} | (_OPTIONAL_CORE_KEYS & set(document))
        if is_new_five:
            expected_keys |= {"qualification_observations"}
        _require(set(document) == expected_keys
                 and document["schema"] == MANIFEST_SCHEMA, "unsupported task environment manifest")
        core = {k: document[k] for k in _CORE_KEYS | (_OPTIONAL_CORE_KEYS & set(document))}
        parent = _catalog()
        _, projections, lock = _validate_core(root, core, parent)
        _require(expected_scenario_id in (None, core["scenario_id"])
                 and type(expected_task_ids) in (tuple, list)
                 and all(type(v) is str for v in expected_task_ids)
                 and set(expected_task_ids).issubset(core["tasks"]),
                 "task environment does not admit the requested assignments")
        qualifications = document["qualifications"]
        _require(type(qualifications) is dict and set(qualifications) == set(core["tasks"]),
                 "environment requires qualifications for every task")
        records = {}
        for task_id in sorted(core["tasks"]):
            row = qualifications[task_id]
            _require(type(row) is dict and set(row) == {"baseline", "reference"},
                     "every task needs baseline and reference qualification")
            records[task_id] = {kind: _qualification(root, row[kind], kind=kind, task_id=task_id,
                core=core, parent=parent, projection=projections[task_id], image_id=lock["image_content_id"])
                for kind in ("baseline", "reference")}
        numeric_proof = None
        if is_new_five:
            numeric_proof = verify_qualification_observations(document, read_ref=lambda pin: _document(_pin(root, pin)))
        files = _tree(root, core["scenario_root"])
        proof = {"schema": ADMISSION_SCHEMA, "manifest_path": pin["path"],
                "manifest_sha256": _sha(raw), "core": core,
                "scenario_id": core["scenario_id"], "scenario_files": files,
                "scenario_tree_sha256": _sha(_canonical(files)),
                "solver_lock_path": core["solver_lock"]["path"],
                "solver_lock_sha256": core["solver_lock"]["sha256"],
                "image_content_id": lock["image_content_id"],
                "image_reference": lock["image_reference"], "qualifications": records,
                "evaluator_id": parent.evaluator_id,
                "evaluator_configuration_sha256": _effective_evaluator_configuration(parent, core),
                "qualification_claim": "content-pinned trusted harness records; not independent reexecution"}
        if numeric_proof is not None:
            proof["qualification_scalar_proof"] = numeric_proof
        return proof
    except TaskEnvironmentError:
        raise
    except Exception:
        raise TaskEnvironmentError("task environment unavailable or invalid") from None


def bind_environment(study, output: Path, config: dict, proof: dict):
    """Freeze harness evidence and bind exact task projections and image routes."""
    root = _ROOT
    pin = config["task_environment"]
    _require("source_package" not in config and verify_task_environment(root, pin) == proof,
             "task environment proof differs before binding")
    config_sha = _sha(_canonical(config))
    core = proof["core"]
    image = study.backend.agent_runtime.image
    from agent_memory_lab.execution.new_five_native_build import scope_from_core
    native_scope = scope_from_core(core, formal_image_content_id=image.image_content_id)
    from agent_memory_lab.execution.new_five_matplotlib_artifacts import scope_from_core as artifact_scope_from_core
    artifact_scope = artifact_scope_from_core(core, formal_image_content_id=image.image_content_id)
    if artifact_scope is not None:
        study.backend.matplotlib_diagnostic_artifact_scope = artifact_scope
    from agent_memory_lab.execution.new_five_pytest_cache import scope_from_core as cache_scope_from_core
    cache_scope = cache_scope_from_core(core, formal_image_content_id=image.image_content_id)
    if cache_scope is not None:
        study.backend.pytest_cache_execution_scope = cache_scope
    public_link_scope = None
    if "public_repository_links" in core:
        from agent_memory_lab.execution.new_five_public_links import scope_from_core as link_scope_from_core
        public_link_scope = link_scope_from_core(core)
        study.backend.public_repository_link_scope = public_link_scope
    if native_scope is not None:
        study.backend.new_five_native_build_scope = native_scope
    _require(image.image_content_id == proof["image_content_id"]
             and image.image_reference == proof["image_reference"]
             and study.image_id == image.image_content_id,
             "study solver image differs from the admitted task environment")
    _require(_read(output.resolve(), "solver-image.lock.json") == _pin(root, core["solver_lock"]),
             "study solver lock differs from the admitted task environment")
    archive = output / "task-environment"
    archive.mkdir()
    frozen = {"environment-manifest.json": _pin(root, pin),
              "solver-image.lock.json": _pin(root, core["solver_lock"])}
    for task_id, kinds in proof["qualifications"].items():
        for kind, row in kinds.items():
            for label in ("result", "request", "qualifier"):
                suffix = ".py" if label == "qualifier" else ".json"
                frozen[f"{task_id}-{kind}-{label}{suffix}"] = _read(root, row[label + "_path"])
    for name, raw in frozen.items():
        (archive / name).write_bytes(raw)
    admission = output / "task-environment-admission.json"
    admission.write_text(json.dumps(proof, sort_keys=True, indent=2, ensure_ascii=False, allow_nan=False) + "\n")
    admission_raw = admission.read_bytes()
    virtual = output / "task-environment-store"

    def loader(path, task_id):
        _require(Path(path) == virtual / core["scenario_id"] and task_id in core["tasks"],
                 "task environment loader assignment differs")
        task = load_probe_task(root / core["scenario_root"], task_id)
        _require(probe_task_content_sha256(task) == core["tasks"][task_id]["projection_sha256"],
                 "task environment projection changed")
        return task

    def builder(catalog, original_id, projection):
        _require(study.backend.agent_runtime.image is image, "task environment solver identity changed")
        return _build_catalog(catalog, original_id, projection, core, image)

    study.backend.scenario_store = virtual
    study.backend.scenario_loader = loader
    study.backend.catalog_builder = builder
    study.backend.public_solver_hint = PUBLIC_SOLVER_HINT

    def require_frozen():
        _require(_sha(_canonical(config)) == config_sha
                 and getattr(study.backend, "new_five_native_build_scope", None) == native_scope
                 and getattr(study.backend, "matplotlib_diagnostic_artifact_scope", None) == artifact_scope
                 and getattr(study.backend, "pytest_cache_execution_scope", None) == cache_scope
                 and getattr(study.backend, "public_repository_link_scope", None) == public_link_scope
                 and study.backend.scenario_store == virtual
                 and study.backend.scenario_loader is loader and study.backend.catalog_builder is builder
                 and study.backend.public_solver_hint == PUBLIC_SOLVER_HINT
                 and study.backend.agent_runtime.image is image and study.image_id == image.image_content_id
                 and _read(output.resolve(), "solver-image.lock.json") == frozen["solver-image.lock.json"]
                 and _read(output.resolve(), "task-environment-admission.json") == admission_raw
                 and verify_task_environment(root, pin) == proof,
                 "task environment admission or runtime binding changed")
        for name, raw in frozen.items():
            _require(_read(archive.resolve(), name) == raw, "archived task environment changed")
        for task_id in core["tasks"]:
            builder(study.backend.spec.evaluator.catalog, core["scenario_id"],
                    loader(virtual / core["scenario_id"], task_id))
    require_frozen()
    return require_frozen, _sha(admission_raw)


def verify_native_build_telemetry(root, spec, telemetry, *, agent_image_content_id):
    """Replay only public execution policy metadata; never read grader bodies."""
    from agent_memory_lab.execution.new_five_native_build import scope_from_core
    if spec.task_environment_manifest_path is None:
        _require(telemetry.get("new_five_native_build_scope") is None
                 and telemetry.get("matplotlib_diagnostic_artifact_scope") is None
                 and telemetry.get("matplotlib_diagnostic_artifact_observations") is None,
                 "native build policy is unavailable outside pinned task environments")
        return None
    pin = {"path": spec.task_environment_manifest_path, "sha256": spec.task_environment_manifest_sha256}
    document = _document(_pin(root, pin))
    core = {k: document[k] for k in _CORE_KEYS | (_OPTIONAL_CORE_KEYS & set(document))}
    scope = scope_from_core(core, formal_image_content_id=spec.image_content_id,
        agent_image_content_id=agent_image_content_id)
    expected = None if scope is None else scope.metadata()
    _require(telemetry.get("new_five_native_build_scope") == expected,
             "actual native build scope differs from the pinned task/image execution policy")
    from agent_memory_lab.execution.new_five_matplotlib_artifacts import scope_from_core as artifact_scope_from_core, SCHEMA
    from agent_memory_lab.execution.new_five_native_build import MPL_ARTIFACT_TMPFS
    artifact = artifact_scope_from_core(core, formal_image_content_id=spec.image_content_id,
        agent_image_content_id=agent_image_content_id)
    _require(telemetry.get("matplotlib_diagnostic_artifact_scope") == (None if artifact is None else artifact.metadata()),
        "actual diagnostic output scope differs from the pinned prospective policy")
    if artifact is not None:
        observations = telemetry.get("matplotlib_diagnostic_artifact_observations")
        _require(type(observations) is list and bool(observations), "actual diagnostic create evidence missing")
        for index, observation in enumerate(observations):
            _require(type(observation) is dict and type(observation.get("learning_capture")) is bool
                and (index != 0 or observation["learning_capture"] is False)
                and observation == {"schema": SCHEMA,
                "learning_session": True, "protected_mount_targets_disjoint": True,
                "initial_environment": index == 0, "candidate_read_only": index != 0,
                "output_tmpfs_mounted": index == 0, "learning_capture": observation["learning_capture"],
                "tmpfs": MPL_ARTIFACT_TMPFS if index == 0 else None},
                "actual diagnostic/capture phase mount evidence differs")
    else:
        _require(telemetry.get("matplotlib_diagnostic_artifact_observations") is None,
            "diagnostic output observations appeared outside their pinned policy")
    return expected


def verify_public_link_telemetry(root, spec, telemetry):
    if spec.task_environment_manifest_path is None:
        expected = None
    else:
        document = _document(_pin(root, {"path": spec.task_environment_manifest_path,
            "sha256": spec.task_environment_manifest_sha256}))
        expected = None
        if "public_repository_links" in document:
            from agent_memory_lab.execution.new_five_public_links import scope_from_core as link_scope_from_core
            core = {key: document[key] for key in _CORE_KEYS | (_OPTIONAL_CORE_KEYS & set(document))}
            expected = link_scope_from_core(core).metadata()
    _require(telemetry.get("public_repository_link_scope") == expected,
             "public-link execution scope differs from its pinned finite environment")
    return expected


def verify_pytest_cache_telemetry(root, spec, telemetry, *, agent_image_content_id):
    from agent_memory_lab.execution.new_five_pytest_cache import scope_from_core
    expected = None
    if spec.task_environment_manifest_path is not None:
        document = _document(_pin(root, {"path": spec.task_environment_manifest_path,
            "sha256": spec.task_environment_manifest_sha256}))
        core = {k: document[k] for k in _CORE_KEYS | (_OPTIONAL_CORE_KEYS & set(document))}
        scope = scope_from_core(core, formal_image_content_id=spec.image_content_id,
            agent_image_content_id=agent_image_content_id)
        expected = None if scope is None else scope.metadata()
    _require(telemetry.get("pytest_cache_execution_scope") == expected,
             "Pytest cache scope differs from its pinned task/revision/image policy")
    return expected


def qualify_environment(root: Path, recipe_pin: dict, output: Path, *, evaluation_timeout_seconds=120) -> Path:
    """Run four opaque offline qualifications, then freeze one complete manifest."""
    from tools.rsi_memory_study.qualify import qualify_task
    root = root.resolve()
    output = output.resolve()
    _require(output.is_relative_to(root) and not output.exists(), "qualification output must be new and local")
    recipe_raw = _pin(root, recipe_pin)
    recipe = _document(recipe_raw)
    expected_keys = _CORE_KEYS | {"schema"} | (_OPTIONAL_CORE_KEYS & set(recipe))
    _require(set(recipe) == expected_keys and recipe["schema"] == RECIPE_SCHEMA,
             "unsupported environment recipe")
    core = {k: recipe[k] for k in _CORE_KEYS | (_OPTIONAL_CORE_KEYS & set(recipe))}
    parent = _catalog()
    _validate_core(root, core, parent)
    output.mkdir(parents=True)
    (output / "environment-recipe.json").write_bytes(recipe_raw)
    image = admit_probe_solver_image(output / "solver-admission", lock_path=root / core["solver_lock"]["path"])
    from agent_memory_lab.execution.new_five_native_build import scope_from_core
    native_scope = scope_from_core(core, formal_image_content_id=image.image_content_id)
    from agent_memory_lab.execution.new_five_pytest_cache import scope_from_core as cache_scope_from_core
    cache_scope = cache_scope_from_core(core, formal_image_content_id=image.image_content_id)
    public_link_scope = None
    if "public_repository_links" in core:
        from agent_memory_lab.execution.new_five_public_links import scope_from_core as link_scope_from_core
        public_link_scope = link_scope_from_core(core)
    def builder(catalog, original_id, projection):
        _require(_pin(root, recipe_pin) == recipe_raw, "environment recipe changed during qualification")
        return _build_catalog(catalog, original_id, projection, core, image)
    qualifications = {}
    for task_id in sorted(core["tasks"]):
        qualifications[task_id] = {}
        for kind in ("baseline", "reference"):
            destination = output / (task_id + "-" + kind)
            result = qualify_task(core["scenario_id"], task_id, destination,
                scenario_root=root / core["scenario_root"], catalog_builder=builder,
                reference_smoke=kind == "reference", evaluation_timeout_seconds=evaluation_timeout_seconds,
                **({"new_five_native_build_scope": native_scope} if native_scope is not None else {}),
                **({"pytest_cache_execution_scope": cache_scope} if cache_scope is not None else {}),
                **({"task_interpreter_policy": core["task_interpreters"][task_id]} if "task_interpreters" in core else {}),
                **({"public_repository_link_scope": public_link_scope} if public_link_scope is not None else {}))
            from tools.rsi_memory_study.five_repo_qualification import qualification_verdicts_valid
            _require(qualification_verdicts_valid(kind, result["partition_statuses"], core["scenario_id"]),
                     "qualification verdict does not admit this environment")
            relative = (destination / "result.json").relative_to(root).as_posix()
            qualifications[task_id][kind] = {"path": relative, "sha256": _sha(_read(root, relative))}
    manifest = {"schema": MANIFEST_SCHEMA, **core, "qualifications": qualifications}
    path = output / "environment-manifest.json"
    path.write_text(json.dumps(manifest, sort_keys=True, indent=2, ensure_ascii=False, allow_nan=False) + "\n")
    verify_task_environment(root, {"path": path.relative_to(root).as_posix(), "sha256": _sha(path.read_bytes())})
    return path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=_ROOT)
    sub = parser.add_subparsers(dest="command", required=True)
    prepare = sub.add_parser("prepare")
    prepare.add_argument("--scenario-id", required=True)
    prepare.add_argument("--scenario-root", required=True)
    prepare.add_argument("--solver-lock", required=True)
    prepare.add_argument("--parent-binding-id")
    prepare.add_argument("--native-build-repo", choices=("scikit-learn", "matplotlib", "astropy"))
    prepare.add_argument("--output", type=Path, required=True)
    run = sub.add_parser("qualify")
    check = sub.add_parser("verify")
    for item in (run, check):
        item.add_argument("--recipe" if item is run else "--manifest", required=True)
        item.add_argument("--sha256", required=True)
    run.add_argument("--output", type=Path, required=True)
    run.add_argument("--evaluation-seconds", type=int, default=120)
    args = parser.parse_args()
    if args.command == "prepare":
        from agent_memory_lab.execution.new_five_native_build import native_build_execution
        _require(not args.output.exists(), "recipe output must be new")
        recipe = make_recipe(args.root, scenario_id=args.scenario_id, scenario_root=args.scenario_root,
                             solver_lock_path=args.solver_lock, parent_binding_id=args.parent_binding_id,
                             native_build_execution=(native_build_execution(args.native_build_repo)
                                                     if args.native_build_repo else None))
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(recipe, sort_keys=True, indent=2, ensure_ascii=False) + "\n")
        result = {"path": str(args.output), "sha256": _sha(args.output.read_bytes())}
    elif args.command == "qualify":
        path = qualify_environment(args.root, {"path": args.recipe, "sha256": args.sha256}, args.output,
                                   evaluation_timeout_seconds=args.evaluation_seconds)
        result = {"path": str(path), "sha256": _sha(path.read_bytes())}
    else:
        result = verify_task_environment(args.root, {"path": args.manifest, "sha256": args.sha256})
    print(json.dumps(result, sort_keys=True), flush=True)


if __name__ == "__main__":
    main()
