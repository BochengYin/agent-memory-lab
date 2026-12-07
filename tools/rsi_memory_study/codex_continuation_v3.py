"""Explicit Codex/Matplotlib suffix checkpoint; historical audit stays external/pinned.

This does not reinterpret an unscored native failure as a formal result and does
not restore a candidate workspace. Only already admitted memory-card bytes move.
The old Codex/Pytest checkpoint implementation remains a separate protocol.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import importlib.util
from pathlib import Path
import re
import sys

from tools.rsi_memory_study import codex_continuation as legacy

ROOT = Path(__file__).resolve().parents[2]
SCHEMA = "rsi-memory-v1.codex-matplotlib-restored-checkpoint/v3"
REPLAY_SCHEMA = "rsi-memory-v1.codex-matplotlib-checkpoint-replay/v3"
ORIGIN = "artifacts/rsi-memory-v1/nine-repo-v2-medium-20261116-001/continuation-004/runs/codex-matplotlib-001"
ORIGIN_EPOCH = "23cf92d47a8228339338927dd38d4efb0f36b39c9ff21ed98350e8110ca22a29"
SOURCE_COUNT = 344
HISTORY = "only_explicit_pinned_restored_checkpoint_v3"
AUTHORIZATION = {"path": "artifacts/rsi-memory-v1/nine-repo-v2-medium-20261116-001/continuation-005/authorization-001.json",
    "sha256": "bcf7bdaf1a65a8606bb524c0bc4713a65630d3cd315c008466774acf9b6151f3"}
_CACHE = {}
canonical, _require = legacy.canonical, legacy._require


def _read(path):
    return legacy._read(path, ROOT)


def _pin(path):
    return legacy._pin(path, ROOT)


def _verify(pin):
    return legacy._verify(pin, ROOT)


def _document(path):
    return legacy._json(_read(path))


def _authorization(ref, stop, absence):
    _require(ref == AUTHORIZATION, "actual prospective-policy user authorization required")
    value = legacy._json(_verify(ref))
    _require(value.get("schema") == "rsi-memory-v1.prospective-diagnostic-artifact-isolation-authorization/v1"
        and value.get("selected_option") == "validate_prospective_diagnostic_artifact_isolation_then_continue77"
        and value.get("implementation_and_validation_authorized") is True
        and value.get("new_native_execution_authorized_only_after_actual_validated_admission") is True
        and value.get("no_started_primary_retry") is value.get("no_old_proof_rebinding") is value.get("guard_unchanged") is True
        and value.get("old_integrity_rejection_not_reclassified_as_cli") is True
        and value.get("both_providers_and_arms_same_policy") is True
        and value.get("only_remaining_unstarted_primary_authorized") == 77
        and value.get("must_protect_started_primary") == 123
        and value.get("only_own_codex_matplotlib_prior_memory_restoration_candidate") == 1
        and value.get("remaining_jobs", {}).get("codex_matplotlib_suffix") == 17
        and value.get("implementation_review_shared_seconds") == 900
        and value.get("postscore_readonly_capture_seconds") == 90
        and value.get("effort") == "medium" and value.get("score_or_budget_or_memory_mechanism_change_authorized") is False,
        "explicit protected123/suffix77/own-Matplotlib-one-card policy authorization required")
    proposal = legacy._json(_verify(value["adopted_proposal"]))
    refs = proposal["read_evidence"]
    _require(stop in refs and absence in refs, "checkpoint stop/absence differs from adopted proposal")
    _verify(stop); _verify(absence)
    plan_path = "artifacts/rsi-memory-v1/nine-repo-v2-medium-20261116-001/continuation-004/queue-plan-002.json"
    plans = [item for item in refs if item["path"] == plan_path]
    _require(len(plans) == 1, "exact original registered plan required")
    _verify(plans[0])
    return {"origin_plan": plans[0]}


def _base(origin_output, *, decision_ref, stop_ref, absence_ref, replay_adapter_ref):
    origin = Path(origin_output).resolve()
    _require(origin == ROOT / ORIGIN, "only the explicitly authorized Codex/Matplotlib origin may be restored")
    auth = _authorization(decision_ref, stop_ref, absence_ref)
    seal, cells, bank = (_document(origin / name) for name in ("sequence-seal.json", "cells.json", "bank.json"))
    rows, config = seal["config"]["assignments"], seal["config"]
    plan = legacy._json(_verify(auth["origin_plan"]))
    job = next(j for j in plan["jobs"] if j["output"] == ORIGIN)
    _require(seal["source_pins_sha256"] == canonical(seal["source_pins"]) == ORIGIN_EPOCH
        and len(seal["source_pins"]) == SOURCE_COUNT and seal["config_sha256"] == canonical(config)
        and config == job["configuration"] and config["repo_spec"]["repo_id"] == "matplotlib"
        and config.get("initial_bank") == [] and config.get("historical_cards_allowed") is False
        and "restored_checkpoint" not in config and "restored_checkpoint_v2" not in config and "restored_checkpoint_v3" not in config
        and len(rows) == 20 and len(cells) == 3 and len(bank["entries"]) == 1,
        "origin source, registered sequence or actual card bank differs")
    _require([c["cell_id"] for c in cells] == [r["cell_id"] for r in rows[:3]]
        and all(c["status"] == "completed" for c in cells[:2])
        and rows[2]["cell_id"] == "p02-memory-seq-22865"
        and rows[3]["cell_id"] == "p02-none-seq-22865"
        and cells[-1]["status"] == "infrastructure_failed" and cells[-1]["cleanup_proven"] is True
        and cells[-1].get("target_pass") is cells[-1].get("regression_pass") is None
        and not cells[-1].get("memory_admitted") and not cells[-1].get("memory_written"),
        "protected started prefix or exact untouched suffix changed")
    files = [origin / name for name in ("sequence-seal.json", "cells.json", "bank.json", "expected-task-semantics.json",
        "scope-extension-manifest.json", "codex-task-environment-admission.json")]
    for row, cell in zip(rows, cells):
        stage = origin / cell["stage"]
        files.extend((stage / "work" / row["cell_id"] / "telemetry.json",
            stage / "selections" / (row["cell_id"] + ".json"),
            stage / "workflow-receipts" / (row["cell_id"] + ".json"),
            stage / "diagnostics" / (row["cell_id"] + ".json")))
        if cell.get("exposed"):
            files.append(stage / "exposures" / (row["cell_id"] + ".txt"))
    by_id, cards = {c["cell_id"]: c for c in cells}, []
    for item in bank["entries"]:
        source = by_id[item["source_cell_id"]]
        proof = source["sequence_audit"]
        _require(source["arm"] == "memory" and source["position"] == 1
            and source["target_pass"] is source["regression_pass"] is source["cleanup_proven"] is True
            and source.get("memory_admitted") is True and source.get("memory_written") is True
            and proof.get("proof_valid") is proof.get("formal_evidence_valid") is proof.get("capture_admitted") is True
            and (item["source_scenario_id"], item["source_task_id"], item["source_position"], item["source_run_id"])
                == (source["scenario_id"], source["task_id"], source["position"], source["run_id"])
            and (source.get("memory_file") is None or source["memory_file"] == item["memory_file"]),
            "restoration requires exact own earlier dualPASS/capture/cleanup source")
        files.append(origin / item["memory_file"])
        cards.append({**item, "origin_card": _pin(origin / item["memory_file"]),
            "restored_memory_file": "restored-memory/" + item["source_cell_id"] + ".json"})
    _require(len({c["source_cell_id"] for c in cards}) == len({c["memory_id"] for c in cards}) == 1)
    _verify(replay_adapter_ref)
    return {"schema": SCHEMA, "provider": "codex", "repo_id": "matplotlib", "origin_output": ORIGIN,
        "authorization": decision_ref, "stop": stop_ref, "owned_absence": absence_ref,
        "replay_adapter": replay_adapter_ref, "origin_source_pins_sha256": ORIGIN_EPOCH,
        "origin_config_sha256": seal["config_sha256"], "origin_source_archive": ORIGIN + "/source-archive",
        "protected_assignments": rows[:3], "assignments": rows[3:], "restored_cards": cards,
        "evidence": [_pin(p) for p in sorted(set(files))]}


def _validate_replay(value, base):
    _require(value.get("schema") == REPLAY_SCHEMA and value.get("proof_valid") is True
        and value.get("issues") == [] and value.get("origin_output") == ORIGIN
        and value.get("source_epoch_sha256") == ORIGIN_EPOCH and value.get("model_calls") == 0
        and value.get("guard_denied_attempts") == {"unselected_scenario_io": 0, "process_or_socket": 0}
        and value.get("historical_dependency_reproduction_complete") is False,
        "fresh archived prefix audit scope differs")
    pins = value["archive_source_pins"]
    _require(len(pins) == value["archive_source_count"] == SOURCE_COUNT and canonical(pins) == ORIGIN_EPOCH)
    archive = ROOT / value["source_archive"]
    _require(value["source_archive"] in (base["origin_source_archive"],
        "artifacts/rsi-memory-v1/nine-repo-v2-medium-20261116-001/continuation-004/source-freeze-001/source-archive"))
    for archived in {archive, ROOT / base["origin_source_archive"]}:
        actual = {p.relative_to(archived).as_posix() for p in archived.rglob("*") if p.is_file()}
        _require(actual == set(pins), "exact archived344 source inventory required")
        for path, digest in pins.items():
            _require(hashlib.sha256(_read(archived / path)).hexdigest() == digest, "historical core source changed")
    _require(type(value["loaded_archived_modules"]) is list and bool(value["loaded_archived_modules"]),
        "actual archived module-origin evidence required")
    for loaded in value["loaded_archived_modules"]:
        path = ROOT / loaded["source"]["path"]
        _require(path.is_relative_to(archive), "checkpoint replay loaded a current core module")
        relative = path.relative_to(archive).as_posix()
        name = loaded["module"]
        expected = ("src/" if name.startswith("agent_memory_lab") else "") + name.replace(".", "/")
        _require(name.startswith(("agent_memory_lab", "tools.rsi_memory_study"))
            and relative in (expected + ".py", expected + "/__init__.py")
            and loaded["source"]["sha256"] == pins.get(relative), "checkpoint core module hash differs")
        _verify(loaded["source"])
    for auxiliary in value["auxiliary_dependencies"]:
        module = auxiliary["module"]
        relative = module.replace(".", "/")
        _require(module in ("tools", "tools.production_runtime_image", "tools.production_runtime_image.admission",
            "tools.production_runtime_image.constants", "tools.production_runtime_image.lock") and
            auxiliary["source"]["path"] in (relative + ".py", relative + "/__init__.py"),
            "only finite current-pinned metadata auxiliaries are permitted")
        _require(auxiliary.get("historical_sha256") is None and
            auxiliary.get("metadata_provenance") == "CURRENT_PINNED_ONLY", "historical auxiliary scope was overstated")
        _verify(auxiliary["source"])
    records = value["records"]
    _require(len(records) == 3 and [r["assignment"] for r in records] == base["protected_assignments"]
        and value["restored_cards"] == base["restored_cards"], "historical record/card identity differs")
    cells = _document(ROOT / ORIGIN / "cells.json")
    for row, cell, record in zip(base["protected_assignments"], cells, records):
        proof = record["proof"]
        _require(record["run_id"] == cell["run_id"] and record.get("cleanup_proven") is True)
        if row["cell_id"] != "p02-memory-seq-22865":
            _require(proof.get("proof_valid") is proof.get("formal_evidence_valid") is True
                and proof.get("target_pass") is cell["target_pass"] and proof.get("regression_pass") is cell["regression_pass"]
                and record.get("saved_non_source_proof_equal") is True, "historical native/formal proof changed")
        else:
            _require(proof.get("proof_valid") is False and proof.get("formal_evidence_valid") is False
                and proof.get("target_pass") is proof.get("regression_pass") is None,
                "administrative admission must not rewrite the failed formal proof")
    admission = value.get("administrative_unknown_admission", {})
    required = {"administrative_admission": True, "cli_exception_applied": False,
        "formal_verdict_preserved_null": True, "reason": "preserved_candidate_output_integrity_rejection",
        "actual_native_exit_codes": [0, 0], "authorization": base["authorization"],
        "stop_failure": base["stop"], "owned_absence": base["owned_absence"],
        "guard_unchanged": True, "framework_bug_claimed": False}
    _require(all(type(admission.get(k)) is type(v) and admission.get(k) == v for k, v in required.items()),
        "candidate integrity rejection must remain unscored and distinct from CLI admission")
    _require(base["replay_adapter"] in value["adapter_dependencies"])
    for ref in (value["adapter_source"], *value["adapter_dependencies"]):
        _verify(ref)
    for ref in value["read_evidence"]:
        _verify(ref)


def _replay(base, *, fresh=False):
    key = canonical(base)
    _verify(base["replay_adapter"])
    if fresh or key not in _CACHE:
        ref = base["replay_adapter"]
        path = ROOT / ref["path"]
        _require(path.is_relative_to(ROOT / "artifacts/rsi-memory-v1") and path.suffix == ".py",
            "explicit ordinary artifact replay adapter required")
        name = "_codex_matplotlib_prefix_v3_" + ref["sha256"]
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
        _CACHE[key] = module.replay_prefix(ROOT / ORIGIN, fresh=True)
    value = _CACHE[key]
    _validate_replay(value, base)
    return value


def build_checkpoint(origin_output, *, decision_ref, stop_ref, absence_ref, replay_adapter_ref):
    base = _base(origin_output, decision_ref=decision_ref, stop_ref=stop_ref,
        absence_ref=absence_ref, replay_adapter_ref=replay_adapter_ref)
    return {**base, "replay_certificate_sha256": canonical(_replay(base, fresh=True))}


def _validate_manifest(value):
    _require(value.get("schema") == SCHEMA)
    base = _base(ROOT / value["origin_output"], decision_ref=value["authorization"], stop_ref=value["stop"],
        absence_ref=value["owned_absence"], replay_adapter_ref=value["replay_adapter"])
    replay = _replay(base)
    _require(value == {**base, "replay_certificate_sha256": canonical(replay)}, "checkpoint inputs or replay changed")
    return replay


@dataclass(frozen=True)
class RestoredCheckpoint:
    pin: dict
    document: dict
    replay: dict

    def metadata(self):
        return {"schema": SCHEMA, "manifest": self.pin,
            "origin_source_pins_sha256": self.document["origin_source_pins_sha256"],
            "origin_config_sha256": self.document["origin_config_sha256"],
            "protected_assignment_count": 3, "remaining_assignment_count": 17,
            "restored_bank_count": 1, "restored_bank_sha256": canonical(self.initial_bank()),
            "replay_adapter": self.document["replay_adapter"]}

    def initial_bank(self):
        return legacy.RestoredCheckpoint.initial_bank(self)

    def require_unchanged(self):
        _require(legacy._json(_verify(self.pin)) == self.document)
        _validate_manifest(self.document)

    def restore(self, output):
        from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import read_transferable_memory_card
        self.require_unchanged()
        bank = []
        for item in self.initial_bank():
            path = Path(output) / item["memory_file"]
            path.parent.mkdir(exist_ok=True)
            with path.open("xb") as stream:
                stream.write(_verify(item["origin_card"]))
            card = read_transferable_memory_card(output, item["memory_file"])
            _require(card.memory_id == item["memory_id"] and card.content_sha256 == item["sha256"]
                and card.source_task_id == item["source_task_id"]
                and card.source_target_passed is card.source_regression_passed is True)
            bank.append({**item, "card": card})
        return bank


def _validate_environment_transition(prior, current, spec):
    from agent_memory_lab.execution.new_five_matplotlib_artifacts import validate_policy, validate_observations
    prior = dict(prior); current = dict(current)
    _require(current["repo_spec"] == spec.metadata(), "current checkpoint RepoSpec differs")
    old_spec, new_spec = prior["repo_spec"], current["repo_spec"]
    mutable = {"solver_lock_path", "solver_lock_sha256", "task_environment_manifest_path", "task_environment_manifest_sha256"}
    _require({k:v for k,v in old_spec.items() if k not in mutable} == {k:v for k,v in new_spec.items() if k not in mutable},
        "prospective environment transition changes task identity, guidance or image bytes")
    old_doc = legacy._json(_verify(prior["task_environment"]))
    new_doc = legacy._json(_verify(current["task_environment"]))
    ignored = {"schema", "qualifications", "qualification_observations", "solver_lock", "task_interpreter_observations",
        "matplotlib_diagnostic_artifacts", "matplotlib_diagnostic_artifact_observations"}
    _require({k:v for k,v in old_doc.items() if k not in ignored} == {k:v for k,v in new_doc.items() if k not in ignored}
        and "matplotlib_diagnostic_artifacts" not in old_doc, "prospective policy changes other environment commitments")
    validate_policy(new_doc["matplotlib_diagnostic_artifacts"], scenario_id=spec.scenario_id)
    validate_observations(legacy._json(_verify(new_doc["matplotlib_diagnostic_artifact_observations"])),
        read_ref=_verify, formal_image_content_id=spec.image_content_id)
    _require(new_doc["solver_lock"] == {"path": spec.solver_lock_path, "sha256": spec.solver_lock_sha256}
        and current["task_environment"] == {"path": spec.task_environment_manifest_path, "sha256": spec.task_environment_manifest_sha256},
        "new environment metadata is not the actual configured parent")
    _verify(new_doc["solver_lock"])
    from tools.rsi_memory_study.codex_multirepo_images import read_image_binding, validate_image_binding
    binding = read_image_binding(current["codex_image_binding"]["solver_lock_path"], data_root=ROOT)
    validate_image_binding(binding, repo_spec=spec, require_qualified=True)
    _require(binding.metadata() == current["codex_image_binding"]
        and current["codex_image_binding"]["image_content_id"] == prior["codex_image_binding"]["image_content_id"],
        "only the same immutable Codex image with fresh prospective qualification is permitted")
    for value in (prior, current):
        for key in ("trial_identity", "scope_extension", "repo_spec", "task_environment", "codex_image_binding"):
            value.pop(key, None)
    _require(current == prior, "continuation changes the execution mechanism, tasks or budgets")


def load_checkpoint(path, sha256, *, spec, base_configuration):
    _require(not spec.qualification and spec.repo_id == "matplotlib" and
        base_configuration.get("schema") == "rsi-memory-v1.codex-multirepo-medium-sequence/v1",
        "v3 checkpoint is exclusive to the authorized Codex/Matplotlib suffix")
    _require(path is not None and type(sha256) is str and re.fullmatch("[a-f0-9]{64}", sha256), "checkpoint path and SHA required together")
    legacy.trial_configuration({}, base_configuration.get("trial_identity"))
    _require(base_configuration.get("trial_identity") is not None, "new qualification trial required")
    pin = _pin(path)
    _require(pin["sha256"] == sha256)
    value = legacy._json(_verify(pin))
    replay = _validate_manifest(value)
    prior = dict(_document(ROOT / ORIGIN / "sequence-seal.json")["config"])
    current = dict(base_configuration)
    _validate_environment_transition(prior, current, spec)
    return RestoredCheckpoint(pin, value, replay)


def apply_configuration(base, checkpoint):
    return {**base, "assignments": checkpoint.document["assignments"], "initial_bank": checkpoint.initial_bank(),
        "restored_checkpoint_v3": checkpoint.metadata(), "historical_cards_allowed": HISTORY,
        "scope": "one authorized append-only suffix; protected original cells are not retried"}


def checkpoint_for_config(config, spec):
    metadata = config.get("restored_checkpoint_v3")
    if metadata is None:
        from tools.rsi_memory_study import codex_continuation_v2 as v2
        return v2.checkpoint_for_config(config, spec)
    _require(config.get("restored_checkpoint") is None and config.get("restored_checkpoint_v2") is None, "checkpoint protocol versions are mutually exclusive")
    from tools.rsi_memory_study.run_multirepo import assignments
    base = dict(config); base.pop("restored_checkpoint_v3")
    base.update(assignments=assignments(spec), initial_bank=[], historical_cards_allowed=False,
        scope="one complete initial sequence per arm; no stable rate or equal-total-cost claim")
    pin = metadata["manifest"]
    checkpoint = load_checkpoint(pin["path"], pin["sha256"], spec=spec, base_configuration=base)
    _require(config == apply_configuration(base, checkpoint), "restored v3 configuration differs")
    return checkpoint


def verify_restored_entry(output, item, checkpoint):
    if not isinstance(checkpoint, RestoredCheckpoint):
        from tools.rsi_memory_study import codex_continuation_v2 as v2
        return v2.verify_restored_entry(output, item, checkpoint)
    expected = next((x for x in checkpoint.initial_bank() if x["source_cell_id"] == item["source_cell_id"]), None)
    _require(item == expected and legacy._read(Path(output) / item["memory_file"], output) == _verify(item["origin_card"]),
        "restored v3 card bytes or provenance changed")


verify_bank_evolution = legacy.verify_bank_evolution
