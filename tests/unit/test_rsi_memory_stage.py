import copy
import hashlib
import json
from pathlib import Path

import pytest

from agent_memory_lab.models.agent import AgentProcessRequest, AgentProcessResult
from tools.rsi_memory_study.diagnostics import DiagnosticTransport, classify_process_output
from tools.rsi_memory_study.run_stage import (
    cell_agent_wrapper, cell_reservation_seconds, freeze_memory_renders,
    require_frozen_code, require_frozen_memory_renders, validate_config,
)
from tools.rsi_memory_study.source_trace import SourceTraceWrapper
from tests.unit.test_rsi_source_evidence import source as verified_source


def test_source_stage_rejects_memory_and_unbounded_budget():
    config = json.loads(Path("experiment_plans/rsi-memory-v1/source-sphinx-typing-low-001.json").read_text())
    validate_config(config)
    config["reader_seconds"] = 100_000
    with pytest.raises(ValueError):
        validate_config(config)
    config["reader_seconds"] = 450
    config["cells"][0]["memory"] = {"root": "future-target"}
    with pytest.raises(ValueError, match="source may not see"):
        validate_config(config)


def test_model_profile_and_inline_capture_are_explicit_before_runtime_admission():
    config = json.loads(Path("experiment_plans/rsi-memory-v1/source-sphinx-typing-low-001.json").read_text())
    config["profile_id"] = "codex-astra-high"
    validate_config(config)
    config["profile_id"] = "claude-sonnet5-low"
    with pytest.raises(ValueError, match="separate source writer"):
        validate_config(config)
    config["profile_id"] = "unsupported"
    with pytest.raises(ValueError, match="unsupported RSI"):
        validate_config(config)


def test_authored_source_and_pinned_descriptor_are_explicit_opt_ins():
    config = json.loads(Path("experiment_plans/rsi-memory-v1/source-sympy-binary-curriculum-astra-medium-001.json").read_bytes())
    config["declared_edges"] = {"path": "artifacts/rsi-memory-v1/discovery/authored.json", "sha256": "a" * 64}
    validate_config(config)
    for field, value in (("source_package", {"root": "artifacts/rsi-memory-v1/curriculum/source", "seal_sha256": "0" * 64}),
                         ("declared_edges", {"path": "artifacts/rsi-memory-v1/discovery/authored.json", "sha256": "a" * 64})):
        for key, bad in (("extra", True), (next(iter(value)), "../outside")):
            changed = copy.deepcopy(config)
            changed[field] = {**value, key: bad}
            with pytest.raises(ValueError):
                validate_config(changed)
    changed = copy.deepcopy(config)
    changed["cells"][0].update(role="target", arm="none")
    changed["source_trace"] = False
    with pytest.raises(ValueError, match="source-only"):
        validate_config(changed)
    changed = copy.deepcopy(config)
    changed["cells"].append({**changed["cells"][0], "cell_id": "different", "task_id": "other"})
    with pytest.raises(ValueError, match="one exact source"):
        validate_config(changed)


@pytest.mark.parametrize("path", [None, 3, "artifacts/rsi-memory-v1/discovery/../wrong.json",
                                  "artifacts/rsi-memory-v1/discovery//wrong.json",
                                  "artifacts/rsi-memory-v1/discovery/./wrong.json", "/tmp/wrong.json",
                                  "artifacts/rsi-memory-v1/discovery\\wrong.json"])
def test_descriptor_path_fails_closed(path):
    config = json.loads(Path("experiment_plans/rsi-memory-v1/source-sphinx-typing-low-001.json").read_bytes())
    config["declared_edges"] = {"path": path, "sha256": "a" * 64}
    with pytest.raises(ValueError):
        validate_config(config)


def test_pinned_descriptor_hash_is_verified_without_runtime_admission(tmp_path, monkeypatch):
    from tools.rsi_memory_study import run_stage
    monkeypatch.setattr(run_stage, "ROOT", tmp_path)
    path = tmp_path / "artifacts/rsi-memory-v1/discovery/authored.json"
    path.parent.mkdir(parents=True)
    raw = b'{"harness_only": true}\n'
    path.write_bytes(raw)
    config = {"declared_edges": {"path": path.relative_to(tmp_path).as_posix(),
                                 "sha256": hashlib.sha256(raw).hexdigest()}}
    assert run_stage.declared_edges_bytes(config) == raw
    path.write_bytes(b"changed")
    with pytest.raises(ValueError, match="descriptor changed"):
        run_stage.declared_edges_bytes(config)


def test_task_environment_is_explicit_pinned_and_cannot_override_authored_package():
    config = json.loads(Path("experiment_plans/rsi-memory-v1/source-sphinx-typing-low-001.json").read_bytes())
    config["task_environment"] = {"path": "artifacts/rsi-memory-v1/environments/new/manifest.json",
                                  "sha256": "a" * 64}
    validate_config(config)
    config["task_environment"]["path"] = "../unverified.json"
    with pytest.raises(ValueError, match="path or content pin"):
        validate_config(config)
    config = json.loads(Path("experiment_plans/rsi-memory-v1/source-sympy-binary-curriculum-astra-medium-001.json").read_bytes())
    config["task_environment"] = {"path": "artifacts/rsi-memory-v1/environments/new/manifest.json",
                                  "sha256": "a" * 64}
    with pytest.raises(ValueError, match="mutually exclusive"):
        validate_config(config)


def test_explicit_null_memory_retains_plain_none_and_empty_procedure_is_separate():
    config = json.loads(Path("experiment_plans/rsi-memory-v1/target-sympy-sign-abs-astra-low-001.json").read_bytes())
    config["cells"] = [config["cells"][-1]]
    row = config["cells"][0]
    row["memory"] = None
    validate_config(config)
    row["memory_control"] = {"variant_id": "manual-selected-source-v1.empty", "applicability_prefix": True}
    validate_config(config)
    row["memory"] = {"root": "artifacts/rsi-memory-v1/source", "relative_path": "card.json", "sha256": "a" * 64}
    with pytest.raises(ValueError):
        validate_config(config)


def test_new_environment_cannot_use_legacy_missing_helper_seal(verified_source):
    from tools.rsi_memory_study import source_evidence
    root, cell, _, _, _ = verified_source
    request_path, seal_path = root / "request.json", root / "request-seal.json"
    request = json.loads(request_path.read_bytes())
    request["task_environment"] = {"path": "artifacts/rsi-memory-v1/environments/new/manifest.json",
                                   "sha256": "a" * 64}
    request_path.write_text(json.dumps(request))
    seal = json.loads(seal_path.read_bytes())
    seal["request_sha256"] = source_evidence.safe._sha(source_evidence.safe._canonical(request))
    seal.pop("execution_helpers", None)
    seal_path.write_text(json.dumps(seal))
    with pytest.raises(source_evidence.SourceEvidenceError, match="complete helper seal"):
        source_evidence._sealed_stage(root, cell, None)


def test_invalid_authored_qualification_stops_before_study_or_provider(tmp_path, monkeypatch):
    from tools.rsi_memory_study import run_stage
    config = json.loads(Path("experiment_plans/rsi-memory-v1/source-sympy-binary-curriculum-astra-medium-001.json").read_bytes())
    monkeypatch.setattr(run_stage, "ROOT", tmp_path)
    def rejected(config):
        raise ValueError("private rejection detail must not persist")
    monkeypatch.setattr(run_stage, "source_package_proof", rejected)
    monkeypatch.setattr(run_stage, "Study", lambda *a, **kw: pytest.fail("runtime constructed before package admission"))
    path = tmp_path / "request-input.json"
    path.write_text(json.dumps(config))
    terminal = run_stage.run_stage(path)
    assert terminal["status"] == "stopped" and terminal["recorded_cells"] == 0
    assert terminal["exception_type"] == "ValueError"
    output = tmp_path / config["output"]
    assert "private rejection" not in (output / "terminal.json").read_text()
    seal = json.loads((output / "request-seal.json").read_bytes())
    assert set(seal["execution_helpers"]) == {"run_stage.py", "profiles.py", "diagnostics.py",
        "source_evidence.py", "source_trace.py", "mechanisms.py", "equality_curriculum.py"}


def test_source_trace_opt_in_is_bounded_and_default_wrapper_stays_unchanged(tmp_path):
    config = json.loads(Path("experiment_plans/rsi-memory-v1/source-sphinx-typing-low-001.json").read_text())
    row = config["cells"][0]
    validate_config(config)
    assert not isinstance(cell_agent_wrapper(config, row, tmp_path), SourceTraceWrapper)
    config["source_trace"] = False
    validate_config(config)
    assert not isinstance(cell_agent_wrapper(config, row, tmp_path), SourceTraceWrapper)
    config["source_trace"] = True
    config["source_attempts"] = 2
    validate_config(config)
    wrapper = cell_agent_wrapper(config, row, tmp_path)
    assert type(wrapper) is SourceTraceWrapper and wrapper.source_only is True
    assert wrapper.source_task.scenario_id == row["scenario_id"]
    assert wrapper.source_task.coding_task_id == row["task_id"]
    assert wrapper.output == tmp_path / "source-tools" / row["cell_id"]
    assert wrapper.limits["max_diagnostic_phases"] == 2
    assert wrapper.limits["max_total_records"] == 256
    assert wrapper.limits["max_total_tool_file_bytes"] == 2 * 256 * 1024
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("value", [None, 0, 1, "true", [], {}])
def test_source_trace_requires_explicit_bool(value):
    config = json.loads(Path("experiment_plans/rsi-memory-v1/source-sphinx-typing-low-001.json").read_text())
    config["source_trace"] = value
    with pytest.raises(ValueError, match="explicit bool"):
        validate_config(config)


def test_target_stage_cannot_opt_into_source_tool_trace(tmp_path):
    config = json.loads(Path("experiment_plans/rsi-memory-v1/source-sphinx-typing-low-001.json").read_text())
    config["cells"][0].update(role="target", arm="none")
    validate_config(config)
    config["source_trace"] = True
    with pytest.raises(ValueError, match="Codex source-only"):
        validate_config(config)
    with pytest.raises(ValueError, match="source task"):
        cell_agent_wrapper(config, config["cells"][0], tmp_path)


def test_source_wall_reservation_covers_all_attempts_and_whole_evaluation_phases():
    config = {"source_seconds": 900, "reader_seconds": 900, "evaluation_seconds": 900,
              "source_attempts": 3}
    assert cell_reservation_seconds(config, {"role": "source"}) >= 3 * (900 + 900) + 90
    assert cell_reservation_seconds(config, {"role": "target"}) >= 900 + 900


def test_next_cell_rejects_helper_drift_after_sealing(tmp_path, monkeypatch):
    from tools.rsi_memory_study import run_stage
    monkeypatch.setattr(run_stage, "__file__", str(tmp_path / "run_stage.py"))
    path = tmp_path / "diagnostics.py"
    path.write_bytes(b"frozen helper")
    frozen = {"diagnostics.py": path.read_bytes()}
    require_frozen_code(frozen)
    path.write_bytes(b"changed helper")
    with pytest.raises(ValueError, match="changed after sealing"):
        require_frozen_code(frozen)


def _proxy_encode(text):
    return list(range((len(text.encode("utf-8")) + 3) // 4))


def _render_config(evidence_hash="0" * 64):
    return {"variant_id": "successful-diff-v1", "production_allowlist": ["package/core.py"],
            "max_bytes": 6000, "max_tokens": 1024, "source_evidence_sha256": evidence_hash}


def _target_config():
    config = json.loads(Path("experiment_plans/rsi-memory-v1/target-sympy-order-low-001.json").read_text())
    row = next(row for row in config["cells"] if row["arm"] == "matched")
    row["memory"]["render"] = _render_config()
    config["cells"] = [row]
    return config


def test_optional_render_keeps_three_key_memories_valid_and_supports_same_arm_variants():
    config = _target_config()
    original = copy.deepcopy(config["cells"][0])
    original["cell_id"] += "-original"
    del original["memory"]["render"]
    config["cells"].append(original)
    validate_config(config)
    assert config["cells"][0]["arm"] == config["cells"][1]["arm"] == "matched"


@pytest.mark.parametrize("change", ["missing", "extra", "variant", "unbounded_bytes", "bool_tokens",
                                   "test_path", "reference_path", "traversal", "bad_hash", "none"])
def test_render_config_fails_closed_before_runtime(change):
    config = _target_config()
    row = config["cells"][0]
    render = row["memory"]["render"]
    if change == "missing":
        del render["source_evidence_sha256"]
    elif change == "extra":
        render["body"] = "unadmitted writer prose"
    elif change == "variant":
        render["variant_id"] = "arbitrary-writer-body"
    elif change == "unbounded_bytes":
        render["max_bytes"] = 6001
    elif change == "bool_tokens":
        render["max_tokens"] = True
    elif change in ("test_path", "reference_path", "traversal"):
        render["production_allowlist"] = [{"test_path": "tests/test_core.py",
            "reference_path": "private/reference.py", "traversal": "package/../core.py"}[change]]
    elif change == "bad_hash":
        render["source_evidence_sha256"] = "unpinned"
    else:
        row["arm"] = "none"
    with pytest.raises(ValueError):
        validate_config(config)


@pytest.fixture
def render_inputs(verified_source, tmp_path, monkeypatch):
    from tools.rsi_memory_study import run_stage
    from tools.rsi_memory_study.source_evidence import admit_source_memory, build_source_evidence
    root, cell, _, card, _ = verified_source
    monkeypatch.setattr(run_stage, "ROOT", root.parent)
    output = tmp_path / "reader"
    output.mkdir()
    descriptor = (root / "discovery.json").read_bytes()
    (output / "discovery-descriptor.json").write_bytes(descriptor)
    admitted, audit = admit_source_memory(
        root, cell["memory_file"], card.content_sha256,
        target_scenario_id=cell["scenario_id"], target_task_id="rel-222", arm="matched",
        declared_edges_path=output / "discovery-descriptor.json",
    )
    evidence = build_source_evidence(root, cell, production_allowlist=("package/core.py",))
    pin = hashlib.sha256(run_stage.source_safe.canonical_writer_source_evidence_bytes(evidence)).hexdigest()
    provenance = {"root": root.name, "relative_path": cell["memory_file"], "sha256": card.content_sha256}
    common = dict(scenario_id=cell["scenario_id"], task_id="rel-222", family="new-family",
                  role="target", repetition=1, dataset="rsi-development")
    rows = [dict(**common, cell_id="none", arm="none"),
            dict(**common, cell_id="original", arm="matched", memory=copy.deepcopy(provenance)),
            dict(**common, cell_id="diff", arm="matched",
                 memory={**provenance, "render": _render_config(pin)})]
    memories = {name: admitted for name in ("original", "diff")}
    admissions = {name: copy.deepcopy(audit) for name in memories}
    (output / "memory-admissions.json").write_text(json.dumps(admissions))
    helpers = {name: Path(run_stage.__file__).with_name(name).read_bytes()
               for name in ("run_stage.py", "mechanisms.py")}
    for name, raw in helpers.items():
        (output / name).write_bytes(raw)
    return output, rows, memories, admissions, helpers, root


def _freeze_render_inputs(inputs):
    output, rows, memories, admissions, helpers, _ = inputs
    return freeze_memory_renders(output, rows, memories, admissions, encode=_proxy_encode,
                                  helper_bytes=helpers, tokenizer_id="unit-fixed-four-byte-proxy")


def test_three_arm_freeze_separates_card_body_and_evidence_without_mutating_assignments(render_inputs):
    from agent_memory_lab.experiment_orchestrator.memory_probe_memory import render_memory_prompt
    from tools.rsi_memory_study import run_stage
    output, rows, memories, _, helpers, _ = render_inputs
    unchanged = copy.deepcopy(rows)
    frozen = _freeze_render_inputs(render_inputs)
    bodies = require_frozen_memory_renders(output, frozen, rows, encode=_proxy_encode)
    assert rows == unchanged
    assert bodies["none"] is None
    assert bodies["original"] == render_memory_prompt(memories["original"])
    assert "return value / 2" in bodies["diff"] and "return value / 1" not in bodies["diff"]
    assert "MUST_NOT_BE_EXPORTED" not in bodies["diff"]
    index = json.loads(frozen)
    for cell_id, helper, kind in (("original", "run_stage.py", "native_original_card_prompt"),
                                  ("diff", "mechanisms.py", "verified_source_renderer")):
        entry = index["cells"][cell_id]
        manifest = json.loads((output / entry["manifest_path"]).read_bytes())
        assert manifest["source_memory_sha256"] == memories[cell_id].content_sha256
        assert manifest["source_memory_sha256"] != manifest["body_sha256"]
        assert entry["body_sha256"] == entry["body_file_sha256"] == hashlib.sha256(bodies[cell_id].encode()).hexdigest()
        assert manifest["renderer_helper"] == helper and manifest["renderer_kind"] == kind
        assert manifest["renderer_sha256"] == hashlib.sha256(helpers[helper]).hexdigest()
        assert manifest["proxy_tokens"] == len(_proxy_encode(bodies[cell_id]))
    assert "source_evidence_path" not in index["cells"]["original"]
    raw = (output / index["cells"]["diff"]["source_evidence_path"]).read_bytes()
    assert raw == run_stage.source_safe.canonical_writer_source_evidence_bytes(json.loads(raw))
    assert hashlib.sha256(raw).hexdigest() == rows[2]["memory"]["render"]["source_evidence_sha256"]


def test_default_original_uses_native_prompt_without_requiring_render_allowlist(render_inputs, monkeypatch):
    from tools.rsi_memory_study import run_stage
    output, rows, memories, admissions, helpers, _ = render_inputs
    rows[:] = rows[:2]
    del memories["diff"]
    del admissions["diff"]
    (output / "memory-admissions.json").write_text(json.dumps(admissions))
    monkeypatch.setattr(run_stage, "build_source_evidence", lambda *a, **kw: pytest.fail("legacy body re-exported"))
    monkeypatch.setattr(run_stage, "render_memory_variant", lambda *a, **kw: pytest.fail("legacy body rewritten"))
    _freeze_render_inputs(render_inputs)


@pytest.mark.parametrize("change", ["body", "manifest", "index", "evidence", "admissions", "descriptor",
                                   "source_card", "renderer", "tokenizer", "symlink"])
def test_each_cell_rejects_tampered_frozen_render_inputs(render_inputs, change):
    output, rows, _, _, _, source = render_inputs
    frozen = _freeze_render_inputs(render_inputs)
    entry = json.loads(frozen)["cells"]["diff"]
    paths = {"body": output / entry["body_path"], "manifest": output / entry["manifest_path"],
             "index": output / "memory-renders.json", "evidence": output / entry["source_evidence_path"],
             "admissions": output / "memory-admissions.json", "descriptor": output / "discovery-descriptor.json",
             "source_card": source / rows[2]["memory"]["relative_path"], "renderer": output / "mechanisms.py"}
    encode = _proxy_encode
    if change == "tokenizer":
        encode = lambda text: _proxy_encode(text) + [1]
    elif change == "symlink":
        path = paths["body"]
        backup = path.with_suffix(".original")
        path.rename(backup)
        path.symlink_to(backup.name)
    else:
        with paths[change].open("ab") as stream:
            stream.write(b" ")
    with pytest.raises(ValueError):
        require_frozen_memory_renders(output, frozen, rows, encode=encode)


@pytest.mark.parametrize("change", ["evidence_pin", "admission_run", "duplicate_source", "source_card",
                                   "source_card_file"])
def test_render_cannot_replace_admission_or_relabel_source_history(render_inputs, change):
    output, rows, _, admissions, _, root = render_inputs
    if change == "evidence_pin":
        rows[2]["memory"]["render"]["source_evidence_sha256"] = "0" * 64
    elif change == "admission_run":
        admissions["diff"]["source_run_id"] = "invented-run"
    elif change == "source_card":
        admissions["diff"]["source_memory_sha256"] = "0" * 64
    elif change == "source_card_file":
        path = root / rows[1]["memory"]["relative_path"]
        doc = json.loads(path.read_text())
        doc["schema"] = "unadmitted-card-format"
        path.write_text(json.dumps(doc))
    else:
        path = root / "cells.json"
        cells = json.loads(path.read_text())
        path.write_text(json.dumps(cells + cells))
    with pytest.raises(ValueError):
        _freeze_render_inputs(render_inputs)


def test_next_cell_rejects_archived_helper_drift(tmp_path, monkeypatch):
    from tools.rsi_memory_study import run_stage
    helpers = tmp_path / "helpers"
    archive = tmp_path / "archive"
    helpers.mkdir()
    archive.mkdir()
    monkeypatch.setattr(run_stage, "__file__", str(helpers / "run_stage.py"))
    (helpers / "mechanisms.py").write_bytes(b"frozen renderer")
    (archive / "mechanisms.py").write_bytes(b"changed archived renderer")
    with pytest.raises(ValueError, match="archived"):
        require_frozen_code({"mechanisms.py": b"frozen renderer"}, archive_root=archive)


def test_stage_seals_and_delivers_three_verified_variants_without_live_provider(render_inputs, monkeypatch):
    from dataclasses import dataclass
    import time
    from types import SimpleNamespace
    from tools.rsi_memory_study import run_stage
    output, rows, memories, _, _, source = render_inputs
    root = source.parent
    moved = root / "artifacts/rsi-memory-v1/source"
    moved.parent.mkdir(parents=True)
    source.rename(moved)
    descriptor = root / "artifacts/rsi-memory-v1/discovery/task-candidates.json"
    descriptor.parent.mkdir()
    descriptor.write_bytes((output / "discovery-descriptor.json").read_bytes())
    assignments = copy.deepcopy(rows)
    for row in assignments:
        del row["dataset"]
        if "memory" in row:
            row["memory"]["root"] = moved.relative_to(root).as_posix()
    config = dict(schema="rsi-memory-v1.stage-config/v1", stage="stage2-render-integration",
                  output="artifacts/rsi-memory-v1/reader-stage", source_seconds=300,
                  reader_seconds=300, source_attempts=2, evaluation_seconds=120,
                  cells=assignments, purpose="Offline orchestration contract only")
    config_path = root / "target.json"
    config_path.write_text(json.dumps(config))
    profile = SimpleNamespace(profile_content_sha256="1" * 64,
        attempt_gateway_policy=SimpleNamespace(canonical_bytes=b"{}", canonical_sha256="2" * 64))
    resolution = SimpleNamespace(gateway_profile=profile, metadata=lambda: {"offline_test": True})
    monkeypatch.setattr(run_stage, "build_rsi_profile", lambda *a, **kw: resolution)
    implementation = {"offline_test": "implementation-commitment"}
    monkeypatch.setattr(run_stage, "_implementation_manifest", lambda: implementation)
    delivered = []
    stages = []

    @dataclass
    class Plan:
        source_effort: str = "low"
        capture_timeout_seconds: int = 90
        total_wall_seconds: int = 21600

    class OfflineStudy:
        def __init__(self, directory, **kwargs):
            self.output = directory
            self.started = time.monotonic()
            self.encode = _proxy_encode
            self.plan = Plan()
            self.backend = SimpleNamespace(profile=kwargs["profile_transform"](profile))

        def freeze_stage(self, stage, assignments, *, notes):
            stages.append((copy.deepcopy(assignments), notes))
            directory = self.output / stage
            directory.mkdir()
            (directory / "implementation.json").write_text(json.dumps(implementation))
            (directory / "plan.json").write_text(json.dumps({"config": {"assignments": assignments,
                                                                         "notes": notes}}))

        def execute(self, stage, row, *, source, card, body, delivery):
            assert source is False
            assert delivery.spec.memory_text == body
            delivered.append((row["cell_id"], card, body))
            (self.output / "cells.json").write_text(json.dumps([{"cell_id": x[0]} for x in delivered]))
            return {}, None

    monkeypatch.setattr(run_stage, "Study", OfflineStudy)
    terminal = run_stage.run_stage(config_path)
    assert terminal["status"] == "finished" and terminal["completed_cells"] == terminal["recorded_cells"] == 3
    stage_output = root / config["output"]
    index_raw = (stage_output / "memory-renders.json").read_bytes()
    assert stages[0][1]["memory_renders_sha256"] == hashlib.sha256(index_raw).hexdigest()
    assert stages[0][0] == [{**row, "dataset": "rsi-development"} for row in assignments]
    assert delivered[0] == ("none", None, None)
    assert delivered[1][1] == memories["original"]
    assert delivered[1][2] == run_stage.render_memory_prompt(memories["original"])
    assert "return value / 2" in delivered[2][2]
    seal = json.loads((stage_output / "request-seal.json").read_bytes())
    assert seal["execution_helpers"]["mechanisms.py"] == hashlib.sha256(
        (stage_output / "mechanisms.py").read_bytes()).hexdigest()


def test_transport_observer_catches_failure_before_session_parser_without_payload(tmp_path):
    class BrokenTransport:
        model_request_limit_exhausted = False

        def execute_agent_process(self, request):
            raise ValueError("private-value-must-not-persist")

    path = tmp_path / "diagnostics.json"
    observer = DiagnosticTransport(BrokenTransport(), path, [])
    with pytest.raises(ValueError):
        observer.execute_agent_process(AgentProcessRequest(("codex", "--help")))
    assert "private-value" not in path.read_text()
    assert json.loads(path.read_text())["processes"][0]["exception_type"] == "ValueError"


def test_transport_observer_preserves_result_and_releases_only_closed_categories(tmp_path):
    result = AgentProcessResult(1, '{"type":"error","message":"refresh token secret-value"}',
                               "private stderr")

    class Transport:
        model_request_limit_exhausted = True

        def execute_agent_process(self, request):
            return result

    path = tmp_path / "diagnostics.json"
    observer = DiagnosticTransport(Transport(), path, [])
    assert observer.execute_agent_process(AgentProcessRequest(("codex",))) is result
    assert observer.model_request_limit_exhausted
    assert "secret-value" not in path.read_text()
    assert "private stderr" not in path.read_text()
    assert classify_process_output(result.stdout, result.stderr)["failure_categories"] == ["authentication_failed"]


@pytest.mark.parametrize("kind", [[], {}, None, True, 1])
def test_diagnostics_ignores_malformed_event_type_without_raising(kind):
    result = classify_process_output(json.dumps({"type": kind}), "")
    assert result["event_counts"] == {}


def test_observer_write_failure_preserves_result_and_sets_safe_flag(tmp_path, monkeypatch):
    from types import SimpleNamespace
    result = AgentProcessResult(0, '{"type":"turn.completed"}', "")
    delegate = SimpleNamespace(execute_agent_process=lambda request: result)
    observer = DiagnosticTransport(delegate, tmp_path / "diagnostics.json", [])
    # Exercise the actual atomic commit seam, including its safe fallback.
    from tools.rsi_memory_study import diagnostics
    original = diagnostics.os.replace
    monkeypatch.setattr(diagnostics.os, "replace", lambda *args, **kwargs: (_ for _ in ()).throw(
        OSError("private disk error must not persist")))
    assert observer.execute_agent_process(AgentProcessRequest(("codex",))) is result
    assert observer.recording_failed is True
    monkeypatch.setattr(diagnostics.os, "replace", original)
    assert observer.execute_agent_process(AgentProcessRequest(("codex",))) is result
    artifact = (tmp_path / "diagnostics.json").read_text()
    assert json.loads(artifact)["recording_failed"] is True
    assert "private disk error" not in artifact


def test_observer_write_failure_preserves_original_transport_exception(tmp_path, monkeypatch):
    error = ValueError("original private transport error")
    class BrokenTransport:
        def execute_agent_process(self, request):
            raise error
    observer = DiagnosticTransport(BrokenTransport(), tmp_path / "diagnostics.json", [])
    monkeypatch.setattr(observer, "_record", lambda row: (_ for _ in ()).throw(OSError("disk failed")))
    with pytest.raises(ValueError) as raised:
        observer.execute_agent_process(AgentProcessRequest(("codex",)))
    assert raised.value is error
    assert observer.recording_failed is True
