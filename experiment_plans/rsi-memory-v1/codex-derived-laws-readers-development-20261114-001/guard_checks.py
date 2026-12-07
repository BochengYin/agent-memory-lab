"""Bounded offline checks of this finite P only; never import the runtime."""
from contextlib import redirect_stdout
from copy import deepcopy
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
B = ROOT / "artifacts/rsi-memory-v1/codex-derived-laws-readers-development-20261114-001"
spec = importlib.util.spec_from_file_location("derived_reader_guard_subject", HERE / "campaign_stage.py")
subject = importlib.util.module_from_spec(spec)
spec.loader.exec_module(subject)


def load(path):
    return json.loads(Path(path).read_bytes())


def protocol():
    return load(HERE / "protocol.json")


def source_pins(p):
    pins = {ref["path"]: ref["sha256"] for ref in p["source_inputs"].values()}
    pins[p["source_pool"]["path"]] = p["source_pool"]["sha256"]
    card = p["new_card"]
    pins[card["provenance"]["root"] + "/" + card["provenance"]["relative_path"]] = card["metadata"]["raw_sha256"]
    precheck = load(ROOT / p["source_inputs"]["reader_context_precheck"]["path"])
    for label in ("new", "old"):
        ref = precheck["contexts"][label]["manifest"]
        pins[ref["path"]] = ref["sha256"]
        manifest = load(ROOT / ref["path"])
        parent = str(Path(ref["path"]).parent)
        pins.update({parent + "/" + name: sha for name, sha in manifest["files"].items()})
    return pins


class Guards(unittest.TestCase):
    def test_actual_closed_source_and_rebuilt_new_old_caches_are_admitted(self):
        p = protocol()
        subject.require_source_inputs(p, source_pins(p))
        for phase in subject.PHASE_COUNTS:
            subject.require_reader_config(load(HERE / (phase + "-001.json")), phase, p)

    def test_no_null_card_or_source_receipt_can_be_used(self):
        for field in ("source_audit", "source_admission", "source_closure", "reader_context_precheck"):
            p = protocol()
            pins = source_pins(p)
            p["source_inputs"][field] = None
            with self.subTest(field=field), self.assertRaises(ValueError):
                subject.require_source_inputs(p, pins)
        p = protocol()
        pins = source_pins(p)
        p["new_card"] = None
        with self.assertRaises(ValueError):
            subject.require_source_inputs(p, pins)

    def test_quality_source_and_clock_booleans_cannot_be_self_promoted(self):
        p = protocol()
        original = subject.read_ref
        for field in ("accepted", "clock", "wrong_phase"):
            def changed(ref):
                value = original(ref)
                if ref == p["source_inputs"]["source_audit"]:
                    value = deepcopy(value)
                    if field == "accepted": value["accepted"] = False
                    elif field == "clock": value["wall_clock_observation"]["status"] = "unproven"
                    else: value["phase"] = "qualification"
                return value
            with self.subTest(field=field), patch.object(subject, "read_ref", side_effect=changed):
                with self.assertRaises(ValueError):
                    subject.require_source_inputs(p, source_pins(p))

    def test_abstained_cache_is_not_selected_memory(self):
        p = protocol()
        precheck = load(ROOT / p["source_inputs"]["reader_context_precheck"]["path"])
        target = precheck["contexts"]["new"]["manifest"]
        original = subject.read_ref
        def changed(ref):
            value = original(ref)
            if ref == target:
                value = deepcopy(value)
                value["resolved"]["selection_status"] = "abstained"
            return value
        with patch.object(subject, "read_ref", side_effect=changed), self.assertRaises(ValueError):
            subject.require_source_inputs(p, source_pins(p))

    def test_original_900_budget_types_and_no_target_capture_are_enforced(self):
        base = load(HERE / "candidate-001.json")
        changes = ({"reader_seconds": 901}, {"source_attempts": True},
                   {"capture_strategy": "transferable-derived-laws-bounded-v4"},
                   {"capture_format": "transferable-lesson-v2"},
                   {"profile_id": "codex-sol61-low-cli01591"})
        for change in changes:
            with self.subTest(change=change), self.assertRaises(ValueError):
                subject.require_reader_config({**base, **change}, "candidate", protocol())

    def test_conditions_and_original_task_are_finite(self):
        base = load(HERE / "candidate-001.json")
        for damage in ("context", "task", "row_memory", "wrong_phase"):
            config = deepcopy(base)
            phase = "candidate"
            if damage == "context": config["workflow_context"] = {"mode": "none"}
            elif damage == "task": config["cells"][0]["task_id"] = "rel-17377"
            elif damage == "row_memory": config["cells"][0]["memory"] = {}
            else: phase = "old-control"
            with self.subTest(damage=damage), self.assertRaises(ValueError):
                subject.require_reader_config(config, phase, protocol())

    def test_existing_output_or_reservation_prevents_replacement(self):
        with tempfile.TemporaryDirectory(prefix="derived-reader-guards-") as tmp:
            output, record = Path(tmp) / "output", Path(tmp) / "reservation"
            output.mkdir()
            with self.assertRaises(ValueError): subject.require_fresh_output(output, record)
            output.rmdir(); record.mkdir()
            with self.assertRaises(ValueError): subject.require_fresh_output(output, record)

    def test_verify_only_does_not_write_or_spawn(self):
        before = {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for folder in (HERE, B)
                  for p in folder.rglob("*") if p.is_file()}
        cfg = load(HERE / "candidate-001.json")
        output = B / "candidate-001"
        record = B / "launch-records/candidate-001"
        stdout = io.StringIO()
        with patch.object(subject, "verify", return_value=({"phase": "candidate"}, cfg, output, record)), \
             patch.object(subject.subprocess, "Popen", side_effect=AssertionError("actor started")), \
             patch.object(sys, "argv", ["campaign_stage.py", "--preflight", "unused", "--sha256", "unused", "--verify-only"]), \
             redirect_stdout(stdout):
            subject.main()
        result = json.loads(stdout.getvalue())
        self.assertEqual((result["processes_started"], result["files_created"]), (0, 0))
        after = {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for folder in (HERE, B)
                 for p in folder.rglob("*") if p.is_file()}
        self.assertEqual(before, after)


if __name__ == "__main__":
    result = unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(Guards))
    report = {"schema": "rsi-memory-v1.derived-laws-reader-bounded-guard-checks/v1",
              "status": "PASS" if result.wasSuccessful() else "FAIL", "tests_run": result.testsRun,
              "failures": len(result.failures), "errors": len(result.errors),
              "actor_provider_Docker_evaluator_calls": 0,
              "agent_memory_lab_or_rsi_runtime_imported": False,
              "scope": "Finite P guards and actual closed-source/render metadata only. Verify-only wiring uses a stub preflight; full frozen preflight must still be checked after root freeze.",
              "files": {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in HERE.iterdir() if p.is_file()}}
    raw = (json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode()
    path = B / "launcher-guard-checks-001.json"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as stream: stream.write(raw); stream.flush(); os.fsync(stream.fileno())
    print(json.dumps({"path": str(path), "sha256": hashlib.sha256(raw).hexdigest(), "status": report["status"], "tests": result.testsRun}))
    raise SystemExit(0 if result.wasSuccessful() else 1)
