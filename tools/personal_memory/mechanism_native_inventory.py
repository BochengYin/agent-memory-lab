"""Public and chronological bank inputs for a fresh Codex mechanism comparison."""

from __future__ import annotations

import json
from dataclasses import asdict
from hashlib import file_digest, sha256
from pathlib import Path

import yaml

from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import (
    read_transferable_memory_card,
)
from tools.memory_rule_search.capture_admission import SourceCaptureEvidence
from tools.rsi_memory_study.multirepo_inventory import (
    CATALOG_PATH,
    CATALOG_SHA256,
    REPO_SPECS,
    SCENARIO_ROOT,
)

_ROOT = Path(__file__).resolve().parents[2]
_ARCHIVE = Path("artifacts/memory-rule-search/full-online-nine-repos-20261124-001")
_PLAN = _ARCHIVE / "plan/plan.json"
_RECEIPT = _ARCHIVE / "native/receipt.json"
_CLOSURE = _ARCHIVE / "report/closure.json"
_EXTENSION = Path(
    "artifacts/rsi-memory-v1/nine-repo-v2-medium-20261116-001/continuation-005/"
    "environment-extension-001.json"
)
_SEALED = {
    _PLAN: "cad8c3509b0ad515eaa7feb73dba9bf643d580c3a9a9d816232b1ff8d10d1c20",
    _RECEIPT: "853b491441427b3fd8cf7d72895ceb23de175a71d2909ac332aeed55923ef2ed",
    _CLOSURE: "804731a60d156a4eda77cc77dd821d90c28a5df0e74cd7b08768a070a8b8e3df",
    _EXTENSION: "3995e29f29941fa7db2755506fec11ff860fff772bd7f5eac130b18ec0ba6731",
}
# Public relations registered before any new solver outcome. They do not
# decide what the incumbent/candidate actually delivers in the new comparison.
_COHORT = (
    ("xarray", "rel-7220", "exp-6461", "where attribute provenance across variables and coordinates"),
    ("sphinx", "rel-9364", "exp-8265", "singleton tuple punctuation in expression rendering"),
    ("pylint", "seq-7080", "seq-6528", "recursive path exclusions versus name filters"),
    ("astropy", "seq-15082", "seq-14995", "missing masks in NDData propagation and reduction"),
)


def _need(condition, reason):
    if not condition:
        raise ValueError(reason)


def _digest(value):
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                            allow_nan=False).encode()).hexdigest()


class _Inputs:
    def __init__(self):
        self.pins = {}

    def _path(self, relative):
        relative = Path(relative)
        path = _ROOT / relative
        _need(not relative.is_absolute() and ".." not in relative.parts
              and path.is_file() and path.resolve() == path,
              f"native inventory requires a regular in-repository file: {relative}")
        return relative, path

    def _pin(self, relative, actual, expected):
        _need((expected is None or expected == actual) and self.pins.get(str(relative), actual) == actual,
              f"native inventory input digest differs: {relative}")
        self.pins[str(relative)] = actual
        return actual

    def read(self, relative, expected=None):
        relative, path = self._path(relative)
        _need(path.stat().st_size <= 16_777_216, f"native inventory metadata is too large: {relative}")
        raw = path.read_bytes()
        self._pin(relative, sha256(raw).hexdigest(), expected)
        return raw

    def hash_file(self, relative, expected):
        relative, path = self._path(relative)
        with path.open("rb") as handle:
            actual = file_digest(handle, "sha256").hexdigest()
        return self._pin(relative, actual, expected)


def _native_path(row, name):
    return _ARCHIVE / "native" / row["repo_id"] / f"{row['position']:02d}-{row['task_id']}" / name


def _coordinate(row):
    return row["repo_id"], row["task_id"], row["position"]


def _load_history(inputs):
    plan, receipt, closure, extension = (json.loads(inputs.read(path, expected))
                                           for path, expected in _SEALED.items())
    _need(plan["provider"] == receipt["provider"] == "codex"
          and receipt["status"] == "completed" and receipt["registered_case"] is None
          and closure["registered_case"] is None and closure["controller_exit"] == 0
          and closure["owned_absence_verified"] is True and closure["docker"]["status"] == "absent"
          and plan["repository_extension_sha256"] == _SEALED[_EXTENSION]
          and receipt["plan_sha256"] == closure["plan_sha256"] == _SEALED[_PLAN]
          and closure["receipt_sha256"] == _SEALED[_RECEIPT], "online source is not independently closed")
    coords = [_coordinate(row) for row in plan["cases"]]
    _need(len(coords) == len(set(coords)) == 81 and coords == [_coordinate(row) for row in receipt["rows"]],
          "archived online schedule and results differ")
    names = set(closure["exact_evaluators"])
    _need(len(names) == len(closure["exact_evaluators"]), "archived cleanup uses duplicate identities")
    specs = {spec.repo_id: asdict(spec) for spec in REPO_SPECS}
    specs.update({spec["repo_id"]: spec for spec in extension["repositories"]})
    return list(zip(plan["cases"], receipt["rows"], strict=True)), specs, names, plan["model"]


def _public_binding(inputs, meta, spec):
    repo, task, position = _coordinate(meta)
    _need(spec["repo_id"] == repo and spec["scenario_id"] == meta["scenario_id"]
          and spec["image_content_id"] == meta["evaluator_image"]
          and spec["task_environment_manifest_sha256"] == meta["task_environment_sha256"],
          "archived target differs from the pinned repository environment")
    directory = Path(SCENARIO_ROOT) / meta["scenario_id"]
    scenario_path = directory / "scenario.yaml"
    scenario = yaml.safe_load(inputs.read(scenario_path, spec["scenario_manifest_sha256"]))
    rows = scenario["coding_tasks"]
    _need(scenario["scenario_id"] == meta["scenario_id"] and scenario["code_state_policy"] == "reset"
          and tuple(row["coding_task_id"] for row in rows) == tuple(spec["task_ids"]),
          "public scenario chronology or reset contract differs")
    row = next(row for row in rows if row["coding_task_id"] == task)
    public_task = directory / f"public/coding_tasks/{task}.md"
    source = row["repository_source"]
    _need(row["position"] == position and directory / row["specification_path"] == public_task
          and source["revision"] == meta["repository_revision"]
          and source["upstream_revision"] == meta["upstream_revision"]
          and source["content_sha256"] == meta["public_bundle_sha256"], "public base or question differs")
    bundle = directory / source["bundle_path"]
    # The registered Git asset is stored privately. Hash its bytes as an opaque
    # base-source input, without inspecting the objects or following other assets.
    _need(source["bundle_path"] == "private/repository_bundles/repository.bundle",
          "native inventory needs the exact registered base-source bundle path")
    question = inputs.read(public_task, meta["task_sha256"]).decode("utf-8")
    inputs.hash_file(bundle, meta["public_bundle_sha256"])
    lock = json.loads(inputs.read(spec["solver_lock_path"], spec["solver_lock_sha256"]))
    _need(lock["image_content_id"] == meta["evaluator_image"], "solver lock differs from target image")
    environment = spec["task_environment_manifest_path"]
    if environment:
        inputs.read(environment, meta["task_environment_sha256"])
    return question, {"public_question_path": str(public_task), "public_bundle_path": str(bundle),
                      "scenario_path": str(scenario_path), "solver_lock_path": spec["solver_lock_path"],
                      "solver_lock_sha256": spec["solver_lock_sha256"], "environment_manifest_path": environment}


def _source_card(inputs, meta, row, binding, closed_names, original_model):
    source = _native_path(row, "result.json")
    source_raw = inputs.read(source)
    _need(json.loads(source_raw) == row, "archived per-task result differs from the sealed online receipt")
    checks, capture, absence, writeback = (row[key] for key in ("checks", "capture_role", "evaluator_absence", "writeback"))
    names = {item["name"] for item in checks["owned_evaluator_cleanup"]}
    _need(row["stop"] is None and checks["target"] is checks["regression"] is True
          and checks["provider_called"] is checks["private_content_exported"] is checks["reference_solution_loaded"] is False
          and checks["repo_id"] == row["repo_id"] and checks["task_id"] == row["task_id"]
          and checks["commitments"]["supplied_candidate_sha256"] == row["candidate_tree_sha256"]
          and checks["lifecycle"] and all(value is True for value in checks["lifecycle"].values())
          and names and len(names) == len(checks["owned_evaluator_cleanup"]) and names <= closed_names
          and absence["status"] == "absent" and absence["exit_code"] == 0 and absence["present_names"] == [],
          "original card source lacks dual-pass and isolated evaluator closure")
    _need(capture["role"] == "capture" and capture["provider"] == "codex" and capture["exit_code"] == 0
          and capture["stop_cause"] is None and capture["completed"] is capture["stdin_submitted"] is True
          and capture["owned_process_group_absent"] is True
          and all(capture[key] == value for key, value in original_model.items())
          and capture["response_sha256"] == writeback["raw_sha256"]
          and capture["response_bytes"] == writeback["raw_bytes"],
          "original card capture provenance differs")
    evidence = SourceCaptureEvidence(
        row["task_id"], row["run_id"], meta["repository_revision"], "first_try_success", True, True,
        cleanup_proven=True, candidate_unchanged=True, capture_completed=True,
        evidence_sha256=_digest({key: row[key] for key in ("checks", "roles", "candidate_tree_sha256",
                                                         "capture_role", "evaluator_absence")}),
    )
    _need(writeback["status"] == "admitted" and writeback["source_task_id"] == row["task_id"]
          and writeback["source_binding_sha256"] == evidence.source_binding_sha256
          and writeback["source_evidence_sha256"] == evidence.evidence_sha256
          and writeback["memory_id"] == evidence.memory_id, "original admission commitment differs")
    path = _native_path(row, "memory-card.json")
    raw = inputs.read(path)
    card = read_transferable_memory_card((_ROOT / path).parent, path.name)
    _need({"source_task_id": card.source_task_id, "source_revision": card.source_revision,
           "memory_id": card.memory_id, "card_sha256": card.content_sha256} == binding
          and card.content_sha256 == writeback["card_sha256"] and card.memory_id == evidence.memory_id
          and card.source_revision == meta["repository_revision"] and card.source_task_id == row["task_id"]
          and card.source_target_passed is card.source_regression_passed is True,
          "archived bank does not contain the exact original admitted card")
    return card, {"source_task_id": row["task_id"], "source_position": row["position"],
                  "source_revision": card.source_revision, "source_run_id": row["run_id"],
                  "source_result_path": str(source), "source_result_sha256": sha256(source_raw).hexdigest(),
                  "card_path": str(path), "card_raw_sha256": sha256(raw).hexdigest(),
                  "card_content_sha256": card.content_sha256, "memory_id": card.memory_id,
                  "writeback": dict(writeback), "capture_completed": True,
                  "source_provider": "codex", "source_model": dict(original_model),
                  "source_dual_pass": True, "owned_closure_verified": True}


def _load():
    inputs = _Inputs()
    history, specs, closed_names, original_model = _load_history(inputs)
    inputs.read(CATALOG_PATH, CATALOG_SHA256)
    cases = []
    for repo, task, related_source, relation in _COHORT:
        rows = [(meta, row) for meta, row in history if meta["repo_id"] == repo]
        meta, target = next((meta, row) for meta, row in rows if meta["task_id"] == task)
        target_path = _native_path(target, "result.json")
        _need(json.loads(inputs.read(target_path)) == target, "archived target bank metadata differs")
        earlier = [(m, r) for m, r in rows if m["position"] < meta["position"]
                   and (r["writeback"] or {}).get("status") == "admitted"]
        bank_meta = target["bank_before"]
        _need([r["task_id"] for _, r in earlier] == [item["source_task_id"] for item in bank_meta]
              and related_source in {item["source_task_id"] for item in bank_meta},
              "registered earlier relation or complete original bank is missing")
        loaded = [_source_card(inputs, m, row, binding, closed_names, original_model)
                  for (m, row), binding in zip(earlier, bank_meta, strict=True)]
        question, public = _public_binding(inputs, meta, specs[repo])
        case = {**meta, "case_id": f"{repo}/codex/{task}", "provider": "codex"}
        cases.append({"meta": case, "question": question, "bank": tuple(card for card, _ in loaded),
                      "provenance": {**public, "original_target_result_path": str(target_path),
                                     "original_target_result_sha256": inputs.pins[str(target_path)],
                                     "cohort_public_relation": {"source_task_id": related_source, "reason": relation},
                                     "original_earlier_bank": [proof for _, proof in loaded],
                                     "historical_target_score_used": False,
                                     "fresh_scoring_required": True}})
    return cases, inputs.pins


def load_cases() -> list[dict]:
    """Read public questions and full original same-repository banks for the four targets."""
    return _load()[0]


def pins() -> dict[str, str]:
    """Return all checked inputs under project-relative paths for a fresh freeze."""
    return _load()[1]
