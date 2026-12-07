"""One authorized append-only Codex/pytest suffix; no retry or implicit resume.

Historical native/evaluation/capture checks execute the original archived Python
packages in a fresh metadata-only process. Its source check explicitly proves the
historical archive, rather than claiming today's files are the old epoch.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
SCHEMA = "rsi-memory-v1.codex-pytest-restored-checkpoint/v1"
REPLAY_SCHEMA = "rsi-memory-v1.codex-historical-prefix-replay/v1"
ORIGIN = "artifacts/rsi-memory-v1/nine-repo-v2-medium-20261116-001/runs/codex-pytest-005"
OLD_EPOCH = "04a84dbb847aca98eee0736bb21f9c2a954fa910397ae97502fc5dd6146fecc8"
AUTH_SHA = "c3371f8ec66957a8428c91b57425a11b918215c00291bbaed0e269a3b165581a"
PROTECTED = {"path": "artifacts/rsi-memory-v1/nine-repo-v2-medium-20261116-001/continuation-001/root-protected-origin-refs-001.json",
    "sha256": "f293c47d70dc9bbe7e8d78287c3eda65d06934b214bbef2e71fce9c4d686c998"}
STOP_SHA = "878a116ac7cfd9c1fae144d4607cd611c689ffb230ff3240ad64a6ada50768e5"
ABSENCE_SHA = "58d44d304a75aa44fc6f8a2d531906782bec71ada286417d11d55ca6aa0c033a"
AUXILIARY = ("tools/__init__.py", "tools/production_runtime_image/__init__.py",
    "tools/production_runtime_image/admission.py", "tools/production_runtime_image/constants.py",
    "tools/production_runtime_image/lock.py", "tools/production_runtime_image/production-image.lock.json")
_CACHE = {}


def canonical(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()).hexdigest()


def _require(ok, message="invalid append-only checkpoint"):
    if not ok:
        raise ValueError(message)


def _read(path, root=ROOT):
    root = Path(root).resolve()
    path = Path(path)
    path = path if path.is_absolute() else root / path
    _require(path.is_relative_to(root) and ".." not in path.parts
        and not any(p.is_symlink() for p in (path, *path.parents))
        and path.is_file() and path.stat().st_size <= 67108864, "ordinary bounded checkpoint evidence required")
    identity = lambda st: (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
    before = path.stat()
    raw = path.read_bytes()
    _require(identity(path.stat()) == identity(before) and len(raw) == before.st_size, "checkpoint evidence changed while reading")
    return raw


def _json(raw):
    def pairs(items):
        result = {}
        for key, value in items:
            _require(key not in result, "duplicate checkpoint metadata key")
            result[key] = value
        return result
    return json.loads(raw, object_pairs_hook=pairs,
        parse_constant=lambda _: (_ for _ in ()).throw(ValueError("nonfinite checkpoint metadata")))


def _pin(path, root=ROOT):
    path = Path(path)
    path = path if path.is_absolute() else root / path
    raw = _read(path, root)
    return {"path": path.relative_to(root).as_posix(), "sha256": hashlib.sha256(raw).hexdigest()}


def _verify(pin, root=ROOT):
    _require(type(pin) is dict and set(pin) == {"path", "sha256"}
        and type(pin["sha256"]) is str and re.fullmatch("[a-f0-9]{64}", pin["sha256"]), "exact evidence pin required")
    raw = _read(pin["path"], root)
    _require(hashlib.sha256(raw).hexdigest() == pin["sha256"], "pinned continuation evidence changed")
    return raw


def _authorization(ref, stop_ref, absence_ref):
    value = _json(_verify(ref))
    _require(ref["sha256"] == AUTH_SHA and stop_ref["sha256"] == STOP_SHA and absence_ref["sha256"] == ABSENCE_SHA)
    _verify(stop_ref); _verify(absence_ref)
    _require(value.get("schema") == "rsi-memory-v1.append-only-continuation-authorization/v1"
        and value.get("implementation_authorized") is True and value.get("one_bounded_segment") is True
        and value.get("no_started_primary_retries") is True
        and (value.get("primary_completed_retained"), value.get("primary_infrastructure_unknown_retained"),
             value.get("primary_unstarted_to_execute"), value.get("new_fresh_qualification_cells_required")) == (11, 1, 188, 6))
    for pin in value["approved_refs"]:
        _verify(pin)
        def nested(document):
            if type(document) is dict:
                if set(document) >= {"path", "sha256"}:
                    _verify({"path": document["path"], "sha256": document["sha256"]})
                for child in document.values(): nested(child)
            elif type(document) is list:
                for child in document: nested(child)
        if pin["path"].endswith("native005-continuation-proposal-001.json"):
            nested(_json(_verify(pin)))
    stop = _json(_verify(stop_ref))
    for name in ("raw_cells", "failed_cell_telemetry", "execution_closed", "owned_absence"):
        _verify(stop[name])
    protected = _json(_verify(PROTECTED))
    _require(len(protected["protected_refs"]) == 374)
    for path, sha in protected["protected_refs"].items():
        _verify({"path": path, "sha256": sha})


def build_checkpoint(origin_output, *, decision_ref, stop_ref, absence_ref):
    """Build an actual, immutable-input manifest; caller writes it exclusively."""
    origin = Path(origin_output).resolve()
    _require(origin == ROOT / ORIGIN, "only the authorized 005 origin may be restored")
    _authorization(decision_ref, stop_ref, absence_ref)
    seal = _json(_read(origin / "sequence-seal.json"))
    cells = _json(_read(origin / "cells.json"))
    bank = _json(_read(origin / "bank.json"))
    rows = seal["config"]["assignments"]
    _require(seal["source_pins_sha256"] == canonical(seal["source_pins"]) == OLD_EPOCH
        and seal["config_sha256"] == canonical(seal["config"])
        and seal["config"]["repo_spec"]["repo_id"] == "pytest"
        and len(rows) == 20 and len(cells) == 12 and len(bank["entries"]) == 6)
    _require([c["cell_id"] for c in cells] == [r["cell_id"] for r in rows[:12]]
        and all(c["status"] == "completed" for c in cells[:11])
        and cells[-1]["cell_id"] == "p06-none-seq-8399" and cells[-1]["status"] == "infrastructure_failed"
        and cells[-1].get("target_pass") is cells[-1].get("regression_pass") is None
        and cells[-1].get("cleanup_proven") is True, "protected original prefix differs")
    files = [origin / name for name in ("sequence-seal.json", "cells.json", "bank.json", "expected-task-semantics.json",
        "scope-extension-manifest.json", "codex-task-environment-admission.json")]
    files += [origin / "stage5-codex-medium-pytest/plan.json"]
    for cell in cells:
        stage = origin / cell["stage"]
        files += [stage / "work" / cell["cell_id"] / "telemetry.json", stage / "selections" / (cell["cell_id"] + ".json")]
        for path in (stage / "work" / cell["cell_id"] / "probe-binding.json",
                     stage / "workflow-receipts" / (cell["cell_id"] + ".json"),
                     stage / "diagnostics" / (cell["cell_id"] + ".json")):
            if path.is_file():
                files.append(path)
        if cell.get("exposed"):
            files.append(stage / "exposures" / (cell["cell_id"] + ".txt"))
    cards = []
    for item in bank["entries"]:
        ref = _pin(origin / item["memory_file"])
        files.append(ROOT / ref["path"])
        cards.append({**item, "origin_card": ref,
            "restored_memory_file": "restored-memory/" + item["source_cell_id"] + ".json"})
    return {"schema": SCHEMA, "provider": "codex", "repo_id": "pytest", "origin_output": ORIGIN,
        "authorization": decision_ref, "stop": stop_ref, "owned_absence": absence_ref,
        "protected_origin": PROTECTED,
        "origin_source_pins_sha256": OLD_EPOCH, "origin_config_sha256": seal["config_sha256"],
        "origin_source_archive": ORIGIN + "/source-archive",
        "origin_auditor": {"path": ORIGIN + "/source-archive/tools/rsi_memory_study/multirepo_codex_audit.py",
            "sha256": seal["source_pins"]["tools/rsi_memory_study/multirepo_codex_audit.py"]},
        "auxiliary_current_pins": [_pin(ROOT / p) for p in AUXILIARY],
        "protected_assignments": rows[:12], "assignments": rows[12:], "restored_cards": cards,
        "evidence": [_pin(p) for p in sorted(set(files))]}


def _validate_manifest(value):
    _require(type(value) is dict and value.get("schema") == SCHEMA)
    _authorization(value["authorization"], value["stop"], value["owned_absence"])
    rebuilt = build_checkpoint(ROOT / value["origin_output"], decision_ref=value["authorization"],
        stop_ref=value["stop"], absence_ref=value["owned_absence"])
    _require(value == rebuilt, "checkpoint does not exactly describe the retained prefix")
    for pin in value["evidence"]:
        _verify(pin)
    for pin in value["auxiliary_current_pins"]:
        _verify(pin)
    seal = _json(_read(ROOT / ORIGIN / "sequence-seal.json"))
    archive = ROOT / value["origin_source_archive"]
    actual = {p.relative_to(archive).as_posix() for folder, pattern in ((archive / "src", "*.py"),
        (archive / "tools/rsi_memory_study", "*.py")) for p in folder.rglob(pattern)}
    _require(actual == set(seal["source_pins"]), "historical archive inventory differs")
    for relative, sha in seal["source_pins"].items():
        _require(hashlib.sha256(_read(archive / relative)).hexdigest() == sha, "historical source archive changed")
    return seal


def replay_origin(path, sha256, *, fresh=False):
    """Return archived-auditor raw-evidence replay, never a cached saved verdict."""
    pin = _pin(path)
    _require(pin["sha256"] == sha256, "checkpoint SHA differs")
    value = _json(_verify(pin))
    _validate_manifest(value)
    if fresh or sha256 not in _CACHE:
        result = subprocess.run([sys.executable, "-B", str(Path(__file__).resolve()), "--historical-replay",
            str(ROOT), str(ROOT / pin["path"]), sha256], stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120, check=False)
        _require(result.returncode == 0 and not result.stderr and len(result.stdout) <= 2097152,
            "historical archived audit replay failed")
        proof = _json(result.stdout)
        _require(proof.get("schema") == REPLAY_SCHEMA and proof.get("proof_valid") is True)
        _CACHE[sha256] = proof
    for evidence in _CACHE[sha256]["read_evidence"]:
        _verify(evidence)
    _verify(_CACHE[sha256]["adapter_source"])
    return _json(json.dumps(_CACHE[sha256], sort_keys=True).encode())


@dataclass(frozen=True)
class RestoredCheckpoint:
    pin: dict
    document: dict
    replay: dict

    def metadata(self):
        return {"schema": SCHEMA, "manifest": self.pin,
            "origin_source_pins_sha256": self.document["origin_source_pins_sha256"],
            "origin_config_sha256": self.document["origin_config_sha256"],
            "protected_assignment_count": 12, "remaining_assignment_count": 8,
            "restored_bank_count": 6, "restored_bank_sha256": canonical(self.initial_bank())}

    def initial_bank(self):
        return [{**{k: v for k, v in card.items() if k not in ("origin_card", "restored_memory_file")},
                 "memory_file": card["restored_memory_file"], "origin_card": card["origin_card"]}
                for card in self.document["restored_cards"]]

    def require_unchanged(self):
        _require(_json(_verify(self.pin)) == self.document)
        _validate_manifest(self.document)

    def restore(self, output):
        from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import read_transferable_memory_card
        self.require_unchanged()
        output = Path(output)
        bank = []
        for item in self.initial_bank():
            target = output / item["memory_file"]
            target.parent.mkdir(exist_ok=True)
            with target.open("xb") as stream:
                stream.write(_verify(item["origin_card"]))
            card = read_transferable_memory_card(output, item["memory_file"])
            _require(card.memory_id == item["memory_id"] and card.content_sha256 == item["sha256"]
                and card.source_target_passed is card.source_regression_passed is True)
            bank.append({**item, "card": card})
        return bank


def load_checkpoint(path, sha256, *, spec, base_configuration):
    _require(not spec.qualification and spec.repo_id == "pytest"
        and base_configuration.get("schema") == "rsi-memory-v1.codex-multirepo-medium-sequence/v1",
        "checkpoint is exclusive to the authorized Codex/pytest suffix")
    _require(path is not None and type(sha256) is str and re.fullmatch("[a-f0-9]{64}", sha256),
        "checkpoint path and SHA256 must be supplied together")
    _require(base_configuration.get("trial_identity") is not None, "continuation requires a new qualification trial identity")
    trial_configuration({}, base_configuration["trial_identity"])
    pin = _pin(path)
    _require(pin["sha256"] == sha256)
    value = _json(_verify(pin))
    seal = _validate_manifest(value)
    _require(not spec.qualification and spec.repo_id == "pytest"
        and base_configuration["repo_spec"] == seal["config"]["repo_spec"], "only the exact Codex/pytest suffix is authorized")
    prior = dict(seal["config"])
    current = dict(base_configuration)
    current.pop("trial_identity", None)
    _require(current == prior, "continuation changes the original execution mechanism or images")
    return RestoredCheckpoint(pin, value, replay_origin(path, sha256))


def apply_configuration(base, checkpoint):
    value = dict(base)
    value.update(assignments=checkpoint.document["assignments"], initial_bank=checkpoint.initial_bank(),
        restored_checkpoint=checkpoint.metadata(), historical_cards_allowed="only_explicit_pinned_restored_checkpoint",
        scope="one authorized append-only suffix; protected original cells are not retried")
    return value


def checkpoint_for_config(config, spec):
    metadata = config.get("restored_checkpoint")
    if metadata is None:
        return None
    from tools.rsi_memory_study.run_multirepo import assignments
    base = dict(config)
    base.pop("restored_checkpoint")
    base.update(assignments=assignments(spec), initial_bank=[], historical_cards_allowed=False,
        scope="one complete initial sequence per arm; no stable rate or equal-total-cost claim")
    pin = metadata["manifest"]
    checkpoint = load_checkpoint(pin["path"], pin["sha256"], spec=spec, base_configuration=base)
    _require(config == apply_configuration(base, checkpoint), "restored configuration differs from checkpoint")
    return checkpoint


def verify_restored_entry(output, item, checkpoint):
    expected = next((x for x in checkpoint.initial_bank() if x["source_cell_id"] == item["source_cell_id"]), None)
    _require(expected == item, "restored bank entry changed")
    _require(_read(Path(output) / item["memory_file"], output) == _verify(item["origin_card"]), "restored card bytes changed")


def verify_bank_evolution(output, rows, cells, final_bank, checkpoint):
    """Reconstruct every new bank transition from the pinned six-card start."""
    state = checkpoint.initial_bank()
    for row, cell in zip(rows, cells):
        stage = Path(output) / cell["stage"]
        selection = _json(_read(stage / "selections" / (row["cell_id"] + ".json"), output))
        before = list(state) if row["arm"] == "memory" else []
        _require(selection["bank_before"] == before and cell["bank_before_sha256"] == canonical(before)
            and cell["bank_size_before"] == len(before), "restored bank continuity differs")
        if cell.get("memory_admitted") is True:
            _require(row["arm"] == "memory" and cell["sequence_audit"].get("capture_admitted") is True)
            from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import read_transferable_memory_card
            card = read_transferable_memory_card(output, cell["memory_file"])
            state.append({"memory_id": card.memory_id, "sha256": card.content_sha256,
                "source_scenario_id": row["scenario_id"], "source_task_id": row["task_id"],
                "source_position": row["position"], "source_cell_id": row["cell_id"],
                "source_run_id": cell["run_id"], "memory_file": cell["memory_file"]})
        after = list(state) if row["arm"] == "memory" else []
        _require(cell["bank_after_sha256"] == canonical(after) and cell["bank_size_after"] == len(after),
            "restored bank writeback differs")
    _require(final_bank["entries"] == state, "restored final bank differs")


def trial_configuration(config, identity):
    if identity is None:
        return config
    _require(type(identity) is str and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,159}", identity), "finite trial identity required")
    return {**config, "trial_identity": identity}


def _historical_main(root, path, sha256):
    """Fresh-process bootstrap: all imported project code comes from old archive."""
    global ROOT
    ROOT = Path(root).resolve()
    value = _json(_verify({"path": Path(path).relative_to(ROOT).as_posix(), "sha256": sha256}))
    seal = _validate_manifest(value)
    archive = ROOT / value["origin_source_archive"]
    scenario_root = ROOT / "benchmarks/coding_agent_memory_continuity/repository_scenarios"
    allowed = scenario_root / "swe-context-pytest-online10-v1"
    reads = set()
    denied = {"unselected_scenario_io": 0, "process_or_socket": 0}
    def guard(event, args):
        if event in ("socket.connect", "subprocess.Popen", "os.system", "os.exec", "os.posix_spawn", "os.spawn"):
            denied["process_or_socket"] += 1
            raise ValueError("historical replay is metadata only")
        if event in ("open", "os.listdir", "os.scandir") and args and isinstance(args[0], (str, bytes, Path)):
            p = Path(args[0].decode() if isinstance(args[0], bytes) else args[0]).resolve()
            if p.is_relative_to(scenario_root) and not p.is_relative_to(allowed):
                denied["unselected_scenario_io"] += 1
                raise ValueError("unselected scenario access denied")
            if event == "open" and p.is_relative_to(ROOT) and p.is_file():
                reads.add(p)
    sys.addaudithook(guard)
    sys.path[:] = [str(archive / "src"), str(archive), *[p for p in sys.path if p and ("site-packages" in Path(p).parts or not Path(p).resolve().is_relative_to(ROOT))]]
    import importlib.util
    package_spec = importlib.util.spec_from_file_location("tools", ROOT / "tools/__init__.py",
        submodule_search_locations=[str(archive / "tools")])
    package = importlib.util.module_from_spec(package_spec)
    sys.modules["tools"] = package
    package_spec.loader.exec_module(package)
    auxiliary_spec = importlib.util.spec_from_file_location("tools.production_runtime_image",
        ROOT / "tools/production_runtime_image/__init__.py",
        submodule_search_locations=[str(ROOT / "tools/production_runtime_image")])
    auxiliary_package = importlib.util.module_from_spec(auxiliary_spec)
    sys.modules["tools.production_runtime_image"] = auxiliary_package
    auxiliary_spec.loader.exec_module(auxiliary_package)
    from tools.rsi_memory_study import multirepo_codex_audit as old
    from tools.rsi_memory_study import multirepo_inventory as inventory, five_repo_inventory as extension
    # Real metadata data-root injection; source bytes and all parser types stay old.
    modules = ("codex_multirepo_images", "codex_multirepo_environment", "run_sequence", "sequence_audit", "multirepo_audit",
        "task_environment", "task_interpreters", "five_repo_qualification", "evaluation_scalar_audit")
    import importlib
    for name in modules:
        importlib.import_module("tools.rsi_memory_study." + name)
    for name, module in tuple(sys.modules.items()):
        if name.startswith("tools.rsi_memory_study"):
            if hasattr(module, "ROOT"): module.ROOT = ROOT
            if hasattr(module, "_ROOT"): module._ROOT = ROOT
    extension_pin = seal["config"]["scope_extension"]["manifest"]
    extension._active = (extension_pin, extension._document(_verify(extension_pin)))
    spec = inventory.repo_spec("pytest")
    origin = ROOT / ORIGIN
    def historical_checks(output, supplied_spec):
        from tools.rsi_memory_study.sequence_audit import SEMANTIC
        from tools.rsi_memory_study.codex_multirepo_environment import verify_codex_environment_record
        from agent_memory_lab.experiment_orchestrator.memory_probe_codex_medium_sequence_workflow import workflow_selection
        expected_raw = _read(output / "expected-task-semantics.json")
        expected = _json(expected_raw)
        cfg = seal["config"]
        checks = {
            "frozen_config_and_full_task_cover": seal["config_sha256"] == canonical(cfg) and cfg["repo_spec"] == supplied_spec.metadata()
                and old._registered_cover(cfg["assignments"], supplied_spec),
            "public_inventory_exact": seal["inventory"] == inventory.verify_repo_files(supplied_spec),
            "complete_frozen_task_semantics": hashlib.sha256(expected_raw).hexdigest() == seal["expected_task_semantics_sha256"]
                and set(expected) == {spec.scenario_id + "/" + task for task in spec.task_ids}
                and all(type(x.get("source_revision")) is str and bool(x["source_revision"])
                    and set(x.get("fixed_evaluation", {})) == SEMANTIC - {"evaluation_request_context_sha256"} for x in expected.values()),
            "historical_complete_source_inventory": seal["source_pins_sha256"] == OLD_EPOCH,
            "historical_archived_sources_unchanged": _validate_manifest(value) == seal,
            "explicit_pinned_scope_extension": extension.verify_archived_extension(output, cfg),
            "qualified_codex_image_binding": old._binding(seal, supplied_spec).metadata() == cfg["codex_image_binding"],
            "independent_codex_configuration": cfg.get("initial_bank") == [] and cfg.get("historical_cards_allowed") is False
                and cfg.get("schema") == "rsi-memory-v1.codex-multirepo-medium-sequence/v1"
                and cfg.get("profile_id") == "codex-sol61-medium-multirepo-sequence-v1"
                and cfg.get("native_client_id") == "codex01591-medium-sequence-v1"
                and cfg.get("source_effort") == cfg.get("reader_effort") == cfg.get("writer_effort") == "medium"
                and cfg.get("agent_workflow") == workflow_selection() and cfg.get("solver_seconds") == 900
                and cfg.get("evaluation_seconds") == 180 and cfg.get("capture_seconds_separate") == 90
                and cfg.get("formal_attempts") == 1 and cfg.get("max_requests_per_phase") == 300 and cfg.get("max_concurrency") == 4,
        }
        verify_codex_environment_record(output, cfg, supplied_spec, old._binding(seal, supplied_spec))
        return seal, checks
    old._frozen_checks = historical_checks
    cells = _json(_read(origin / "cells.json"))
    records = []
    for row, cell in zip(value["protected_assignments"], cells):
        stage = origin / cell["stage"]
        telemetry = _json(_read(stage / "work" / row["cell_id"] / "telemetry.json"))
        selection = _json(_read(stage / "selections" / (row["cell_id"] + ".json")))
        proof = old.audit_cell(origin, row, cell, telemetry, selection, spec)
        if cell["status"] == "completed":
            saved = cell["sequence_audit"]
            def without_epoch(p):
                p = {**p, "checks": dict(p["checks"])}
                for k in ("complete_source_inventory", "current_and_archived_sources_unchanged",
                    "historical_complete_source_inventory", "historical_archived_sources_unchanged"):
                    p["checks"].pop(k, None)
                return p
            _require(proof["proof_valid"] is True and without_epoch(proof) == without_epoch(saved), "archived native/formal/capture proof differs")
        else:
            _require(not telemetry.get("attempts") and cell.get("cleanup_proven") is True
                and telemetry.get("cleanup_proven") is True and proof["target_pass"] is proof["regression_pass"] is None)
        role_inputs = []
        if proof.get("formal_evidence_valid"):
            receipt = telemetry["agent_workflow"]["observed_receipt"]
            transcripts = telemetry["phases"][0]["workflow_shared_phase"]["transcripts"]
            for role, transcript in zip(receipt["stages"], transcripts):
                pair, native = role["input_pairing"], role["native_process"]
                role_inputs.append({"role": role["role"], "session_start_input_sha256": pair["session_start_input_sha256"],
                    "session_start_input_bytes": pair["session_start_input_bytes"],
                    "sdk_argument": native["native_argument"], "effective_argument": transcript["native_argument"],
                    "native_thread_sha256": native["codex_medium_sequence_native"]["native_thread_sha256"]})
        records.append({"assignment": row, "status": cell["status"], "run_id": cell["run_id"],
            "stage": cell["stage"], "cleanup_proven": cell["cleanup_proven"],
            "session_id": telemetry.get("session_id"),
            "native_thread_sha256s": [role.get("native_process", {}).get("codex_medium_sequence_native", {}).get("native_thread_sha256")
                for role in telemetry.get("agent_workflow", {}).get("observed_receipt", {}).get("stages", [])]
                if proof.get("formal_evidence_valid") else [],
            "memory_admitted": cell.get("memory_admitted") is True, "memory_file": cell.get("memory_file"),
            "telemetry": _pin(stage / "work" / row["cell_id"] / "telemetry.json"),
            "selection_ref": _pin(stage / "selections" / (row["cell_id"] + ".json")),
            "saved_non_source_proof_equal": True if cell["status"] == "completed" else None,
            "role_inputs": role_inputs, "selection": selection, "proof": proof})
    sources = {x["assignment"]["cell_id"]: x for x in records if x["memory_admitted"]}
    _require(old._fresh_sequence_identities([(x["session_id"], tuple(x["native_thread_sha256s"])) for x in records[:11]]))
    _require(records[-1]["session_id"] not in {x["session_id"] for x in records[:11]})
    _require(set(sources) == {x["source_cell_id"] for x in value["restored_cards"]})
    from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import read_transferable_memory_card
    for item in value["restored_cards"]:
        source = sources[item["source_cell_id"]]
        card = read_transferable_memory_card(origin, item["memory_file"])
        _require(source["proof"]["capture_admitted"] is source["proof"]["joint_success"] is True
            and card.memory_id == item["memory_id"] and card.content_sha256 == item["sha256"]
            and card.source_target_passed is card.source_regression_passed is True)
    loaded = []
    auxiliary = []
    for name, module in tuple(sys.modules.items()):
        file = getattr(module, "__file__", None)
        if file and (name.startswith("agent_memory_lab") or name.startswith("tools.rsi_memory_study")):
            _require(Path(file).resolve().is_relative_to(archive), "historical audit imported current project source: " + name)
            loaded.append({"module": name, "source": _pin(Path(file))})
        elif file and name.startswith("tools"):
            ref = _pin(Path(file))
            _require(ref["path"] in AUXILIARY, "unregistered historical auxiliary dependency")
            auxiliary.append({"module": name, "source": ref, "historical_sha256": None,
                "metadata_provenance": "CURRENT_PINNED_ONLY"})
    read_evidence = [_pin(p) for p in sorted(reads)]
    print(json.dumps({"schema": REPLAY_SCHEMA, "proof_valid": True, "source_epoch_sha256": OLD_EPOCH,
        "source_scope": "historical_archive_only_not_current_source_equality", "auditor": value["origin_auditor"],
        "source_check_replacements": {"complete_source_inventory": "historical_complete_source_inventory",
            "current_and_archived_sources_unchanged": "historical_archived_sources_unchanged"},
        "archive_source_pins": seal["source_pins"], "archive_source_count": len(seal["source_pins"]),
        "historical_dependency_reproduction_complete": False, "auxiliary_dependencies": auxiliary,
        "loaded_archived_modules": loaded, "read_evidence": read_evidence,
        "guard_denied_attempts": denied, "adapter_source": _pin(Path(__file__).resolve()),
        "records": records, "restored_cards": value["restored_cards"], "model_calls": 0}, sort_keys=True))


if __name__ == "__main__":
    try:
        _require(len(sys.argv) == 5 and sys.argv[1] == "--historical-replay")
        _historical_main(*sys.argv[2:])
    except Exception as exc:
        # Arbitrary exception messages may contain source paths or evidence data.
        import traceback
        frames = [{"source": Path(f.filename).name, "line": f.lineno, "function": f.name} for f in traceback.extract_tb(exc.__traceback__) if f.filename.endswith(".py")]
        print(json.dumps({"schema": REPLAY_SCHEMA, "proof_valid": False, "failure_type": type(exc).__name__, "frames": frames}), end="")
        raise SystemExit(1)
