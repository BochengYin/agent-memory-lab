"""Finite public task and environment identities for the MEDIUM sequence.

This module starts no process and imports no production runtime. File checks
read scenario metadata, public requests and pinned environment metadata only.
Availability and compatibility of local images still require separate smoke
checks; these definitions do not transfer historical runtime qualification.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCENARIO_ROOT = "benchmarks/coding_agent_memory_continuity/repository_scenarios"
CATALOG_PATH = "benchmarks/coding_agent_memory_continuity/suites/long-v1/evaluator-catalog.yaml"
CATALOG_SHA256 = "eb25f45917745a4c29b0dea0a3b9e6b3b4f1e6055ec87b5f08940d22ee4a6f74"
BASE_LOCK_PATH = "tools/memory_probe_solver_image/solver-image.lock.json"
BASE_LOCK_SHA256 = "0ce39e8ceec2df547f63894791c096221d73a793f9e7b4bdb59fb8b757977f0e"
BASE_IMAGE_ID = "sha256:782cacda4d45d4ec3430a31fecc46bad31421e6a7c33d8439001eb67ef118a41"
PY39_GUIDANCE = (
    "The diagnostic solver image provides Python 3.9 with public test dependencies. "
    "For this historical repository, use python3.9 -m pytest for visible tests. "
    "Do not change production code to work around the default Python 3.11 interpreter."
)
PANDAS_GUIDANCE = (
    "The diagnostic solver image provides Python 3.11 with the pinned pandas native modules "
    "and public test dependencies. From the repository root, use python3 -m pytest for visible tests. "
    "Python implementation code must come from the current mounted repository."
)
XARRAY_GUIDANCE = (
    "The qualified offline task environment supplies the local test dependencies. "
    "From the repository root, use python -m pytest for visible tests. "
    "The environment selects its pinned task interpreter for the mounted candidate. "
    "Inspect and implement the current repository using local tools."
)


@dataclass(frozen=True, slots=True)
class RepoSpec:
    repo_id: str
    scenario_id: str
    task_ids: tuple[str, ...]
    scenario_manifest_sha256: str
    solver_lock_path: str
    solver_lock_sha256: str
    image_content_id: str
    catalog_mode: str
    evaluator_binding_ids: tuple[str, ...]
    guidance: str
    task_environment_manifest_path: str | None = None
    task_environment_manifest_sha256: str | None = None
    qualification: bool = False

    def metadata(self):
        result = asdict(self)
        result["task_ids"] = list(self.task_ids)
        result["evaluator_binding_ids"] = list(self.evaluator_binding_ids)
        result.update(schema="rsi-memory-v1.multirepo-public-spec/v1",
                      guidance_sha256=hashlib.sha256(self.guidance.encode()).hexdigest(),
                      guidance_bytes=len(self.guidance.encode()))
        return result


REPO_SPECS = (
    RepoSpec("sympy", "swe-context-sympy-10", (
        "exp-18199", "exp-19487", "exp-21055", "rel-17377", "rel-18212",
        "rel-19558", "rel-19484", "rel-21203", "rel-21309", "rel-9384"),
        "0971148bff1f058051ced033ece7508ccb0c3014e4a3409228e32b2277b91445",
        BASE_LOCK_PATH, BASE_LOCK_SHA256, BASE_IMAGE_ID, "standard", ("sympy",), PY39_GUIDANCE),
    RepoSpec("sphinx", "swe-context-sphinx-16", (
        "exp-8282", "exp-8627", "exp-10614", "exp-10673", "exp-11510", "exp-7440", "exp-8265", "exp-8548",
        "rel-8127", "rel-8588", "rel-11634", "rel-2849", "rel-11620", "rel-7418", "rel-9364", "rel-6415"),
        "ec52c2738f4f773c25ce02b83803e1d60fd2f4a51b783cbbb8e3bffc6230e7fa",
        "artifacts/rsi-memory-v1/environments/sphinx-multiversion-v1-001/build-003/solver-image.lock.json",
        "f734e6eab941843fb3edbbdd09f166d2ae808567ed71d92a4916f111b5427add",
        "sha256:89e8375133ce947823d477b06daef8d2e31c1aaa5fa45512bdf1cbb1152f6bf4", "standard",
        ("sphinx30", "sphinx33", "sphinx34", "sphinx35", "sphinx40", "sphinx41", "sphinx72"), PY39_GUIDANCE),
    RepoSpec("pandas", "featurebench-pandas-large-3", (
        "large-test-info", "large-test-all-methods", "large-test-describe"),
        "4ff0b583b99ab40b5a6899b9350c307dc53ab747a96cd685727305b099895c63",
        "artifacts/memory-probe-pandas-v1/environment/build-001/solver-image.lock.json",
        "e29bcf0aec26e4e3f32a5686d67483ce214a3ff163acfcb48aab8c0a49157a0f",
        "sha256:b3ba15bf8d13de5b62b4177cf8b2863f5614a63b1a35fdd746d3c3f9f573832e",
        "standard", ("pandas311",), PANDAS_GUIDANCE),
    RepoSpec("xarray", "swe-context-xarray-attrs-2", ("exp-6461", "rel-7220"),
        "9d8fd1c139937837d3b18bf6fd5e5cbe6ce860b08d14e67a065f2f2efc464613",
        "artifacts/rsi-memory-v1/environments/xarray-attrs-v2-001/build-003/solver-image.lock.json",
        "56dca77eda96fa3b47996e5f7c286676a78b518981885e2d3ec4c996314b86ad",
        "sha256:8f91d66b8ed3e8aca0ffd3a17dc5ecf6339f7859e6874b111a12f6038c41e4bb",
        "task-environment", ("sympy",), XARRAY_GUIDANCE,
        "artifacts/rsi-memory-v1/environments/xarray-attrs-v2-001/qualification-002/environment-manifest.json",
        "9f6bdfa899da49ae7d4cd7550575d16e717916049f916dec9a4a183389a06df4"),
)
REPO_IDS = tuple(spec.repo_id for spec in REPO_SPECS)
QUALIFICATION_SPEC = RepoSpec("qualification", "memory-probe-synthetic-v2",
    ("numeric-related-v1", "numeric-columns-v1"),
    "4108e048dfec5fa81de8fb61f7a44ce70a608f744e2629a80861e1bef7b30b68",
    BASE_LOCK_PATH, BASE_LOCK_SHA256, BASE_IMAGE_ID, "synthetic", ("sympy",), PY39_GUIDANCE,
    qualification=True)


def repo_spec(repo_id):
    if type(repo_id) is not str:
        raise ValueError("finite repository ID required")
    for spec in REPO_SPECS:
        if spec.repo_id == repo_id:
            return spec
    from tools.rsi_memory_study.five_repo_inventory import active_specs
    for spec in active_specs():
        if spec.repo_id == repo_id:
            return spec
    raise ValueError("repository is outside the registered four-repo scope")


def qualification_spec():
    return QUALIFICATION_SPEC


def validate_repo_spec(spec):
    from tools.rsi_memory_study.five_repo_inventory import active_specs
    if type(spec) is not RepoSpec or type(spec.qualification) is not bool or not any(spec == value for value in (*REPO_SPECS, QUALIFICATION_SPEC, *active_specs())):
        raise ValueError("exact finite repository specification required")
    return spec


def _read(relative):
    path = ROOT / relative
    if (not path.resolve().is_relative_to(ROOT) or any(p.is_symlink() for p in (path, *path.parents))
            or not path.is_file() or path.stat().st_size > 16777216):
        raise ValueError("bounded ordinary pinned metadata required")
    return path.read_bytes()


def verify_repo_files(spec):
    """Check local public identities; this does not inspect or run an image."""
    import yaml
    validate_repo_spec(spec)
    manifest_path = SCENARIO_ROOT + "/" + spec.scenario_id + "/scenario.yaml"
    manifest_raw, lock_raw, catalog_raw = (_read(p) for p in (manifest_path, spec.solver_lock_path, CATALOG_PATH))
    if (hashlib.sha256(manifest_raw).hexdigest() != spec.scenario_manifest_sha256
            or hashlib.sha256(lock_raw).hexdigest() != spec.solver_lock_sha256
            or hashlib.sha256(catalog_raw).hexdigest() != CATALOG_SHA256):
        raise ValueError("public scenario, solver lock or parent catalog changed")
    manifest, lock, catalog = yaml.safe_load(manifest_raw), json.loads(lock_raw), yaml.safe_load(catalog_raw)
    tasks = manifest["coding_tasks"]
    if (manifest["scenario_id"] != spec.scenario_id or manifest["code_state_policy"] != "reset"
            or lock["image_content_id"] != spec.image_content_id or lock["platform"] != "linux/arm64"
            or (not spec.qualification and tuple(t["coding_task_id"] for t in tasks) != spec.task_ids)
            or not set(spec.task_ids).issubset(t["coding_task_id"] for t in tasks)):
        raise ValueError("task order, code reset or image identity changed")
    selected = {t["coding_task_id"]: t for t in tasks if t["coding_task_id"] in spec.task_ids}
    bindings = catalog["bindings"]
    if spec.catalog_mode == "standard":
        routes = [b for b in bindings if b["scenario_id"] == spec.scenario_id]
        if (set(b["binding_id"] for b in routes) != set(spec.evaluator_binding_ids)
                or any(sum(t["repository_source"]["revision"] in b["repository_revisions"] for b in routes) != 1 for t in selected.values())):
            raise ValueError("task revisions do not have unique original evaluator routes")
    else:
        routes = [b for b in bindings if b["binding_id"] in spec.evaluator_binding_ids]
        if len(routes) != 1:
            raise ValueError("single declared parent route required")
    if spec.task_environment_manifest_path is not None:
        raw = _read(spec.task_environment_manifest_path)
        if hashlib.sha256(raw).hexdigest() != spec.task_environment_manifest_sha256:
            raise ValueError("qualified environment manifest changed")
        environment = json.loads(raw)
        if (environment["scenario_id"] != spec.scenario_id or set(environment["tasks"]) != set(spec.task_ids)
                or environment["solver_lock"] != {"path": spec.solver_lock_path, "sha256": spec.solver_lock_sha256}
                or environment["parent_catalog_sha256"] != CATALOG_SHA256):
            raise ValueError("environment manifest does not bind the finite task/image scope")
        from tools.rsi_memory_study.five_repo_inventory import NEW_REPO_IDS
        if spec.repo_id in NEW_REPO_IDS:
            if spec.repo_id == "pytest":
                from agent_memory_lab.execution.new_five_pytest_cache import validate_pytest_cache_execution
                validate_pytest_cache_execution(environment.get("pytest_cache_execution"), scenario_id=spec.scenario_id)
            from tools.rsi_memory_study.task_interpreters import verify_task_interpreter_observations
            from tools.rsi_memory_study.task_environment import _document, _pin
            if "task_interpreters" not in environment or "task_interpreter_observations" not in environment:
                raise ValueError("new-five requires pinned actual public task interpreter/source-path smokes")
            observations = _document(_pin(ROOT, environment["task_interpreter_observations"]))
            verify_task_interpreter_observations(observations, environment, image_content_id=spec.image_content_id,
                read_ref=lambda pin: _document(_pin(ROOT, pin)))
            from tools.rsi_memory_study.five_repo_qualification import verify_qualification_observations
            verify_qualification_observations(environment, read_ref=lambda pin: _document(_pin(ROOT, pin)))
    public_tasks = {task: hashlib.sha256(_read(SCENARIO_ROOT + "/" + spec.scenario_id + "/public/coding_tasks/" + task + ".md")).hexdigest()
                    for task in spec.task_ids}
    result = {"repo_spec": spec.metadata(), "public_tasks": public_tasks,
            "scenario_manifest": {"path": manifest_path, "sha256": spec.scenario_manifest_sha256},
            "evaluator_catalog": {"path": CATALOG_PATH, "sha256": CATALOG_SHA256},
            "qualification_or_image_availability_claimed": False}
    from tools.rsi_memory_study.five_repo_inventory import configuration_extension
    result.update(configuration_extension())
    return result
