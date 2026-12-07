"""Explicit Codex/Pylint suffix checkpoint; historical audit stays external/pinned.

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
SCHEMA = "rsi-memory-v1.codex-pylint-restored-checkpoint/v2"
REPLAY_SCHEMA = "rsi-memory-v1.codex-pylint-checkpoint-replay/v2"
ORIGIN = "artifacts/rsi-memory-v1/nine-repo-v2-medium-20261116-001/continuation-003/runs/codex-pylint-001"
ORIGIN_EPOCH = "9e9ce528c2bee1f7a4499a88e0b42d19d050c6e8107acb4b9b3b82ec538710ee"
SOURCE_COUNT = 343
HISTORY = "only_explicit_pinned_restored_checkpoint_v2"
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
    value = legacy._json(_verify(ref))
    _require(value.get("schema") == "nine-repo.safe-cli-unscored-suffix-authorization/v1"
        and value.get("execution_authorized") is True and value.get("retry_started_primary_cells") is False
        and value.get("native_cli_failure_unknown_continue") is True
        and (value.get("provider"), value.get("repo_id")) == ("codex", "pylint")
        and (value.get("protected_assignment_count"), value.get("remaining_assignment_count"),
             value.get("restored_bank_count")) == (9, 11, 4), "explicit Pylint9/11/four-card authorization required")
    refs = value["references"]
    _require(refs["origin_failure_closure"] == stop and refs["origin_owned_absence"] == absence,
        "checkpoint stop/absence differs from actual authorization")
    for pin in refs.values():
        _verify(pin)
    failure = value["failure_disposition"]
    _require(failure["cell_id"] == "p05-none-seq-6903" and failure["T"] is failure["R"] is None
        and failure["formal_evidence_valid"] is failure["original_proof_valid_preserved"] is False
        and failure["retry"] is failure["card_written"] is False, "native UNKNOWN cannot gain a score or retry")
    return value


def _base(origin_output, *, decision_ref, stop_ref, absence_ref, replay_adapter_ref):
    origin = Path(origin_output).resolve()
    _require(origin == ROOT / ORIGIN, "only the explicitly authorized Codex/Pylint origin may be restored")
    auth = _authorization(decision_ref, stop_ref, absence_ref)
    seal, cells, bank = (_document(origin / name) for name in ("sequence-seal.json", "cells.json", "bank.json"))
    rows, config = seal["config"]["assignments"], seal["config"]
    plan = legacy._json(_verify(auth["references"]["origin_plan"]))
    job = next(j for j in plan["jobs"] if j["output"] == ORIGIN)
    _require(seal["source_pins_sha256"] == canonical(seal["source_pins"]) == ORIGIN_EPOCH
        and len(seal["source_pins"]) == SOURCE_COUNT and seal["config_sha256"] == canonical(config)
        and config == job["configuration"] and config["repo_spec"]["repo_id"] == "pylint"
        and config.get("initial_bank") == [] and config.get("historical_cards_allowed") is False
        and "restored_checkpoint" not in config and "restored_checkpoint_v2" not in config
        and len(rows) == 20 and len(cells) == 9 and len(bank["entries"]) == 4,
        "origin source, registered sequence or actual card bank differs")
    _require([c["cell_id"] for c in cells] == [r["cell_id"] for r in rows[:9]]
        and all(c["status"] == "completed" for c in cells[:8])
        and rows[8]["cell_id"] == "p05-none-seq-6903"
        and rows[9]["cell_id"] == "p05-memory-seq-6903"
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
        _require(source["arm"] == "memory" and source["position"] < 5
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
    _require(len({c["source_cell_id"] for c in cards}) == len({c["memory_id"] for c in cards}) == 4)
    _verify(replay_adapter_ref)
    return {"schema": SCHEMA, "provider": "codex", "repo_id": "pylint", "origin_output": ORIGIN,
        "authorization": decision_ref, "stop": stop_ref, "owned_absence": absence_ref,
        "replay_adapter": replay_adapter_ref, "origin_source_pins_sha256": ORIGIN_EPOCH,
        "origin_config_sha256": seal["config_sha256"], "origin_source_archive": ORIGIN + "/source-archive",
        "protected_assignments": rows[:9], "assignments": rows[9:], "restored_cards": cards,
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
        "artifacts/rsi-memory-v1/nine-repo-v2-medium-20261116-001/continuation-003/source-freeze-001/source-archive"))
    for archived in {archive, ROOT / base["origin_source_archive"]}:
        actual = {p.relative_to(archived).as_posix() for p in archived.rglob("*") if p.is_file()}
        _require(actual == set(pins), "exact archived343 source inventory required")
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
    _require(len(records) == 9 and [r["assignment"] for r in records] == base["protected_assignments"]
        and value["restored_cards"] == base["restored_cards"], "historical record/card identity differs")
    cells = _document(ROOT / ORIGIN / "cells.json")
    for row, cell, record in zip(base["protected_assignments"], cells, records):
        proof = record["proof"]
        _require(record["run_id"] == cell["run_id"] and record.get("cleanup_proven") is True)
        if row["cell_id"] != "p05-none-seq-6903":
            _require(proof.get("proof_valid") is proof.get("formal_evidence_valid") is True
                and proof.get("target_pass") is cell["target_pass"] and proof.get("regression_pass") is cell["regression_pass"]
                and record.get("saved_non_source_proof_equal") is True, "historical native/formal proof changed")
        else:
            _require(proof.get("proof_valid") is False and proof.get("formal_evidence_valid") is False
                and proof.get("target_pass") is proof.get("regression_pass") is None,
                "administrative admission must not rewrite the failed formal proof")
    admission = value.get("administrative_unknown_admission", {})
    required = {"cell_id": "p05-none-seq-6903", "eligible": True, "formal_verdict_preserved_null": True,
        "reason": "provider_capacity_native_failure", "native_completion_proven": False,
        "input_integrity_proven": True, "streams_grants_and_independent_cleanup_proven": True,
        "known_blocking_disqualifier_observed": False, "no_retry_or_memory_write": True,
        "actual_native_exit_codes": [0, 1], "stop_failure": base["stop"], "owned_absence": base["owned_absence"]}
    _require(all(type(admission.get(k)) is type(v) and admission.get(k) == v for k, v in required.items()),
        "explicit eligible native-UNKNOWN certificate required")
    _require(admission["authorization"] == legacy._json(_verify(base["authorization"]))["references"]["latest_user_approval"])
    inputs = admission["role_inputs"]
    _require([x["role"] for x in inputs] == ["implementation", "review"])
    for item in inputs:
        _require(item["session_start_input_sha256"] == item["sdk_argument"]["input_sha256"] == item["effective_argument"]["input_sha256"]
            and item["session_start_input_bytes"] == item["sdk_argument"]["input_bytes"] == item["effective_argument"]["input_bytes"])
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
        name = "_codex_pylint_prefix_v2_" + ref["sha256"]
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
            "protected_assignment_count": 9, "remaining_assignment_count": 11,
            "restored_bank_count": 4, "restored_bank_sha256": canonical(self.initial_bank()),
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


def load_checkpoint(path, sha256, *, spec, base_configuration):
    _require(not spec.qualification and spec.repo_id == "pylint" and
        base_configuration.get("schema") == "rsi-memory-v1.codex-multirepo-medium-sequence/v1",
        "v2 checkpoint is exclusive to the authorized Codex/Pylint suffix")
    _require(path is not None and type(sha256) is str and re.fullmatch("[a-f0-9]{64}", sha256), "checkpoint path and SHA required together")
    legacy.trial_configuration({}, base_configuration.get("trial_identity"))
    _require(base_configuration.get("trial_identity") is not None, "new qualification trial required")
    pin = _pin(path)
    _require(pin["sha256"] == sha256)
    value = legacy._json(_verify(pin))
    replay = _validate_manifest(value)
    prior = dict(_document(ROOT / ORIGIN / "sequence-seal.json")["config"])
    current = dict(base_configuration)
    prior.pop("trial_identity", None); current.pop("trial_identity", None)
    _require(current == prior and current["repo_spec"] == spec.metadata(), "continuation changes original execution mechanism or images")
    return RestoredCheckpoint(pin, value, replay)


def apply_configuration(base, checkpoint):
    return {**base, "assignments": checkpoint.document["assignments"], "initial_bank": checkpoint.initial_bank(),
        "restored_checkpoint_v2": checkpoint.metadata(), "historical_cards_allowed": HISTORY,
        "scope": "one authorized append-only suffix; protected original cells are not retried"}


def checkpoint_for_config(config, spec):
    metadata = config.get("restored_checkpoint_v2")
    if metadata is None:
        return legacy.checkpoint_for_config(config, spec)
    _require(config.get("restored_checkpoint") is None, "checkpoint protocol versions are mutually exclusive")
    from tools.rsi_memory_study.run_multirepo import assignments
    base = dict(config); base.pop("restored_checkpoint_v2")
    base.update(assignments=assignments(spec), initial_bank=[], historical_cards_allowed=False,
        scope="one complete initial sequence per arm; no stable rate or equal-total-cost claim")
    pin = metadata["manifest"]
    checkpoint = load_checkpoint(pin["path"], pin["sha256"], spec=spec, base_configuration=base)
    _require(config == apply_configuration(base, checkpoint), "restored v2 configuration differs")
    return checkpoint


def verify_restored_entry(output, item, checkpoint):
    if not isinstance(checkpoint, RestoredCheckpoint):
        return legacy.verify_restored_entry(output, item, checkpoint)
    expected = next((x for x in checkpoint.initial_bank() if x["source_cell_id"] == item["source_cell_id"]), None)
    _require(item == expected and legacy._read(Path(output) / item["memory_file"], output) == _verify(item["origin_card"]),
        "restored v2 card bytes or provenance changed")


verify_bank_evolution = legacy.verify_bank_evolution
