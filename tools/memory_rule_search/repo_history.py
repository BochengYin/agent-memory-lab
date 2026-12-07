"""Acquire the finite, earlier Codex bank for two real public repository tasks.

This is a local, read-only acquisition boundary. It revalidates immutable
independently audited study evidence and the original source metadata/card
bytes. It does not replay an evaluator or historical auditor, call a provider,
or establish that a card is relevant to the new task. No card text is emitted
by the CLI or included in the returned lineage.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import stat

from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import (
    MEMORY_SCHEMA_V2,
    TransferableLessonMemory,
)

ROOT = Path(__file__).resolve().parents[2]
STUDY = "artifacts/rsi-memory-v1/nine-repo-v2-medium-20261116-001"
FINAL = STUDY + "/continuation-007/reporting/final-001/"
SEALED_REFS = {
    FINAL + "report.json": "78e4b811505f641cdbf8c45fa17368b90bea14ac21ed12bff0c57ae88368bcf1",
    FINAL + "audit-evidence.json": "3834a275f0e0dc76e67dca650d0526ec7506c1d5387f9d5795e668cdc4adace1",
    FINAL + "receipt.json": "799553810867553c152b392675998a18a59022f5c7f046b25e0a3dba17f11b60",
    STUDY + "/continuation-007/queue-plan-001.json": "ed22b374dcf88fcb0270e52c38dde5f46e2bb4a65d84eaabfeec2995fbcb2670",
}
_VERIFIED = "MULTI_EPOCH_DESCRIPTIVE_COVERAGE_VERIFIED"
_TARGETS = {("pylint", "seq-6506"): (3, ("seq-5859", "seq-6386")),
            ("astropy", "seq-14365"): (4, ("seq-13453", "seq-13977", "seq-14182"))}
_ORIGINS = {
    ("pylint", "9e9ce528c2bee1f7a4499a88e0b42d19d050c6e8107acb4b9b3b82ec538710ee"):
        STUDY + "/continuation-003/runs/codex-pylint-001",
    ("astropy", "59eb8935967ad4c4a50a42b20630b115c76504fc1c6d9707ddd81a7940377dde"):
        STUDY + "/continuation-006/runs/codex-astropy-001",
    ("astropy", "89b16c9e93d70ef4a36cebbb5b730ac74fb1f40e85b6aa9926b37236b96c826e"):
        STUDY + "/continuation-007/runs/codex-astropy-001",
}
_ASSIGNMENT_FIELDS = ("cell_id", "scenario_id", "task_id", "position", "arm", "role",
                      "repetition", "family", "dataset")
_TRUE_FIELDS = ("started", "proof_valid", "formal_evidence_valid", "target_pass",
                "regression_pass", "cleanup_proven", "capture_proven",
                "capture_cleanup_proven", "memory_written", "memory_admitted")


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _digest(value):
    return _sha(json.dumps(value, sort_keys=True, separators=(",", ":"),
                           ensure_ascii=False, allow_nan=False).encode())


def _is_hash(value):
    return type(value) is str and len(value) == 64 and all(c in "0123456789abcdef" for c in value)


def _relative(value):
    _require(type(value) is str and value and "\\" not in value, "invalid history relative path")
    path = PurePosixPath(value)
    _require(not path.is_absolute() and path.as_posix() == value
             and not any(x in (".", "..") for x in path.parts), "invalid history relative path")
    return path


def _json(raw):
    def pairs(items):
        result = {}
        for key, value in items:
            _require(key not in result, "duplicate history JSON key")
            result[key] = value
        return result
    return json.loads(raw, object_pairs_hook=pairs,
                      parse_constant=lambda _: (_ for _ in ()).throw(ValueError("nonfinite history JSON")))


class _Reader:
    """Read only explicitly authenticated files; reject links and changed bytes."""

    def __init__(self, root, pins):
        self.root = Path(root).resolve(strict=True)
        self.pins = dict(pins)
        self.catalogs = ()
        self.used = {}

    def catalog(self, pins):
        # These complete maps also contain historical source/auxiliary paths.
        # Retain their authenticated metadata without opening or interpreting
        # any unrequested reference (including historical logical identities).
        _require(type(pins) is dict, "history pin map required")
        self.catalogs += (pins,)

    def expected(self, path):
        values = [mapping[path] for mapping in (self.pins, *self.catalogs) if path in mapping]
        _require(values and all(_is_hash(sha) for sha in values), "unanchored history read")
        _require(len(set(values)) == 1, "contradictory selected history references")
        return values[0]

    def add(self, pins):
        _require(type(pins) is dict, "history pin map required")
        for path, sha in pins.items():
            _relative(path)
            _require(path.startswith(STUDY + "/") and _is_hash(sha), "history reference outside sealed study")
            _require(path not in self.pins or self.pins[path] == sha, "contradictory history references")
            self.pins[path] = sha

    def raw(self, relative, *, limit=64 * 1024 * 1024):
        path = _relative(relative)
        _require(relative.startswith(STUDY + "/"), "history read outside sealed study")
        expected = self.expected(relative)
        # dir_fd + O_NOFOLLOW binds every component, including a late replaced
        # parent. A path-based lstat followed by open would not suffice.
        directory = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            for component in path.parts[:-1]:
                child = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
                os.close(directory)
                directory = child
            fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
            try:
                before = os.fstat(fd)
                _require(stat.S_ISREG(before.st_mode) and before.st_size <= limit, "bounded ordinary history file required")
                chunks = []
                total = 0
                while chunk := os.read(fd, min(65536, limit + 1 - total)):
                    chunks.append(chunk)
                    total += len(chunk)
                    _require(total <= limit, "history file exceeds bound")
                after = os.fstat(fd)
            finally:
                os.close(fd)
        finally:
            os.close(directory)
        identity = lambda value: (value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns, value.st_ctime_ns)
        raw = b"".join(chunks)
        _require(identity(before) == identity(after) and _sha(raw) == expected, "history file changed or digest differs")
        self.used[relative] = expected
        return raw

    def document(self, relative):
        return _json(self.raw(relative))

    def unchanged(self):
        for path in tuple(self.used):
            self.raw(path)


def _one(rows, predicate, message):
    selected = [row for row in rows if predicate(row)]
    _require(len(selected) == 1, message)
    return selected[0]


def _earlier_sources(records, repo, task):
    """Reconstruct the MEMORY bank, excluding the target and all future cells."""
    _require((repo, task) in _TARGETS, "only the two approved Codex task identities are supported")
    position, tasks = _TARGETS[(repo, task)]
    target = _one(records, lambda row: all(row["assignment"].get(k) == v for k, v in
        {"provider": "codex", "repo_id": repo, "task_id": task, "arm": "memory"}.items()),
        "unique target MEMORY assignment required")
    _require(type(target["assignment"].get("position")) is int and target["assignment"]["position"] == position,
             "target chronology differs")
    earlier = sorted((row for row in records if row["assignment"].get("provider") == "codex"
        and row["assignment"].get("repo_id") == repo and row["assignment"].get("arm") == "memory"
        and type(row["assignment"].get("position")) is int and row["assignment"]["position"] < position
        and row.get("memory_admitted") is True), key=lambda row: row["assignment"]["position"])
    _require(tuple(row["assignment"]["task_id"] for row in earlier) == tasks, "earlier admitted sources differ")
    identities = []
    for row in earlier:
        a = row["assignment"]
        _require(a.get("role") == "source" and a.get("scenario_id") == "swe-context-" + repo + "-online10-v1"
                 and all(row.get(key) is True for key in _TRUE_FIELDS), "unverified or foreign source card")
        produced = row.get("produced_cards")
        _require(type(produced) is list and len(produced) == 1, "source must have exactly one admitted card")
        card = produced[0]
        _require(card.get("source_assignment_key") == "codex/" + repo + "/" + a["cell_id"]
                 and card.get("source_epoch") == row.get("source_epoch"), "card source assignment differs")
        _require(row.get("bank_before_card_ids") == identities, "source bank is not an ordered earlier-only prefix")
        identities.append(card["card_id"])
    _require(len(set(identities)) == len(identities) and target.get("bank_before_card_ids") == identities,
             "target bank differs from its strictly earlier own-repository bank")
    return target, earlier


def _card(raw):
    document = _json(raw)
    _require(type(document) is dict and set(document) == {"schema", "content_sha256", "card"}
             and document["schema"] == MEMORY_SCHEMA_V2, "invalid historical card wrapper")
    value = dict(document["card"])
    _require(value.pop("schema", None) == MEMORY_SCHEMA_V2, "invalid historical card schema")
    for name in ("concepts", "affected_surfaces", "verification_contexts"):
        _require(type(value.get(name)) is list, "historical card lists required")
        value[name] = tuple(value[name])
    card = TransferableLessonMemory(**value)
    _require(document["content_sha256"] == card.content_sha256, "card semantic digest differs")
    return card


def _source(reader, record):
    a, produced = record["assignment"], record["produced_cards"][0]
    output = _ORIGINS.get((a["repo_id"], record["source_epoch"]))
    _require(output is not None, "source output/epoch is not in the finite acquisition scope")
    cells = reader.document(output + "/cells.json")
    cell = _one(cells, lambda row: row.get("cell_id") == a["cell_id"], "unique original source cell required")
    bank = reader.document(output + "/bank.json")
    entry = _one(bank["entries"], lambda row: row.get("source_cell_id") == a["cell_id"],
                 "unique original admitted bank entry required")
    seal = reader.document(output + "/sequence-seal.json")
    config = seal["config"]
    _require(seal.get("config_sha256") == _digest(config)
             and seal.get("source_pins_sha256") == record["source_epoch"]
             and _digest(seal.get("source_pins")) == record["source_epoch"]
             and config["repo_spec"]["repo_id"] == a["repo_id"], "original seal/config/source identity differs")
    _one(config["assignments"], lambda row: all(row.get(k) == a[k] for k in _ASSIGNMENT_FIELDS),
         "source assignment is not in its original sealed configuration")
    semantic_path = output + "/expected-task-semantics.json"
    reader.add({semantic_path: seal["expected_task_semantics_sha256"]})
    revision = reader.document(semantic_path)[a["scenario_id"] + "/" + a["task_id"]]["source_revision"]
    _require(all(cell.get(k) == a[k] for k in ("cell_id", "scenario_id", "task_id", "arm"))
             and cell.get("source") is True and cell.get("run_id") == record["run_id"]
             and cell.get("status") == "completed"
             and all(cell.get(k) is True for k in ("target_pass", "regression_pass", "cleanup_proven", "memory_written", "memory_admitted")),
             "original source outcome is not dual-PASS/admitted/clean")
    proof = cell.get("sequence_audit", {})
    _require(all(proof.get(k) is True for k in ("proof_valid", "formal_evidence_valid", "target_pass", "regression_pass", "capture_admitted"))
             and proof.get("issues") == proof.get("capture_issues") == [], "original source proof is incomplete")
    _require(entry.get("memory_id") == produced["card_id"] and entry.get("sha256") == produced["content_sha256"]
             and all(entry.get(k) == v for k, v in {"source_cell_id": a["cell_id"], "source_task_id": a["task_id"],
                 "source_position": a["position"], "source_run_id": record["run_id"]}.items()), "original bank lineage differs")
    stage = "stage5-codex-medium-" + a["repo_id"]
    expected_file = stage + "/memories/" + a["cell_id"] + ".json"
    _require(cell.get("stage") == stage and cell.get("memory_file") == entry.get("memory_file") == expected_file,
             "source card must be the original source's own capture")
    telemetry = reader.document(output + "/" + stage + "/work/" + a["cell_id"] + "/telemetry.json")
    selection = reader.document(output + "/" + stage + "/selections/" + a["cell_id"] + ".json")
    _require([x["memory_id"] for x in selection["bank_before"]] == record["bank_before_card_ids"], "source selection bank differs")
    _require(telemetry.get("session_id") == record["session_id"]
             and telemetry.get("provenance", {}).get("source_revision") == revision
             and all(telemetry.get(k) is True for k in ("source", "success_capture", "cleanup_proven", "capture_candidate_unchanged")),
             "source telemetry identity/capture/cleanup differs")
    attempts = telemetry.get("attempts", [])
    _require(len(attempts) == 1 and attempts[0].get("target_passed") is attempts[0].get("regression_passed") is True
             and attempts[0].get("infrastructure_failure") is False, "original authoritative source checks differ")
    capture = telemetry.get("agent_workflow", {}).get("observed_receipt", {}).get("capture", {})
    phases = [p for p in telemetry.get("phases", []) if p.get("stage") == "capture"]
    _require(capture.get("enabled") is capture.get("completed") is True and capture.get("failed") is False
             and len(phases) == 1 and phases[0].get("result") == "LearningOperationCompleted", "successful source capture required")
    ev = phases[0].get("capture_evidence", {})
    _require(all(ev.get(k) is True for k in ("read_only_workspace_lease_activated_before_agent",
        "candidate_write_capability_absent_throughout", "read_only_workspace_lease_closed", "grant_revoked", "process_reaped", "streams_drained"))
        and type(ev.get("candidate_write_attempt_count")) is int and ev["candidate_write_attempt_count"] == 0
        and _is_hash(attempts[0].get("candidate_snapshot_sha256"))
        and ev.get("candidate_tree_before_sha256") == ev.get("candidate_tree_after_sha256") == attempts[0]["candidate_snapshot_sha256"],
        "readonly capture/cleanup evidence differs")
    blob_path = output + "/" + expected_file
    raw = reader.raw(blob_path, limit=65536)
    card = _card(raw)
    _require(card.memory_id == produced["card_id"] and card.source_task_id == a["task_id"]
             and card.source_revision == revision and card.source_outcome == "first_try_success"
             and card.content_sha256 == entry["sha256"] == produced["content_sha256"] == telemetry.get("capture_card", {}).get("content_sha256")
             and _sha(raw) == produced["body_sha256"] and len(raw) == produced["body_bytes"], "card content/blob/source commitment differs")
    return card, {"memory_id": card.memory_id, "source_task_id": a["task_id"], "source_position": a["position"],
        "source_cell_id": a["cell_id"], "source_run_id": record["run_id"], "source_epoch": record["source_epoch"],
        "source_revision": revision, "content_sha256": card.content_sha256,
        "blob": {"path": blob_path, "sha256": _sha(raw), "bytes": len(raw)},
        "source_record_sha256": _digest(record), "source_cell_sha256": _digest(cell),
        "verification": {"schema": "source-verification/v1", "card_sha256": card.content_sha256,
                         "target_passed": True, "regression_passed": True, "cleanup_proven": True}}


def load_history(repo: str, task: str) -> tuple[tuple[TransferableLessonMemory, ...], dict]:
    """Return only Codex's eligible earlier cards and text-free provenance.

    Supported pairs are Pylint/seq-6506 and Astropy/seq-14365. The historical
    evidence is rehashed on every call, including a final stability check.
    Returning cards is acquisition, not permission to send them to a provider.
    """
    _require((repo, task) in _TARGETS, "unsupported real-repository history target")
    reader = _Reader(ROOT, SEALED_REFS)
    report = reader.document(FINAL + "report.json")
    evidence = reader.document(FINAL + "audit-evidence.json")
    receipt = reader.document(FINAL + "receipt.json")
    plan_path = STUDY + "/continuation-007/queue-plan-001.json"
    plan = reader.document(plan_path)
    _require(report.get("status") == receipt.get("status") == _VERIFIED
             and report.get("descriptive_coverage_verified") is True
             and report.get("primary_started") == 200 and report.get("formal_observed") == 194,
             "sealed independently audited final coverage required")
    for name in ("report.json", "audit-evidence.json"):
        _require(receipt.get("outputs", {}).get(name) == {"path": FINAL + name, "sha256": SEALED_REFS[FINAL + name]},
                 "final receipt output binding differs")
    prior = plan["authority"]["protected_prior_refs"]
    _require(_digest(prior) == plan["authority"]["protected_prior_refs_sha256"], "protected prior map commitment differs")
    reader.catalog(prior)
    reader.catalog(report["evidence_refs"])
    normalized = evidence["normalized_evidence"]
    records = normalized["old_records"] + normalized["new_records"]
    keys = [(r["assignment"]["provider"], r["assignment"]["repo_id"], r["assignment"]["cell_id"]) for r in records]
    _require(len(records) == len(set(keys)) == 200, "final primary record universe differs")
    target, earlier = _earlier_sources(records, repo, task)
    acquired = [_source(reader, row) for row in earlier]
    reader.unchanged()
    cards = tuple(item[0] for item in acquired)
    lineage = {"schema": "memory-rule-search.real-repo-history/v1", "provider": "codex", "repo_id": repo,
        "target_task_id": task, "target_position": target["assignment"]["position"],
        "target_cell_id": target["assignment"]["cell_id"], "bank_count": len(cards),
        "bank_ids": [card.memory_id for card in cards], "cards": [item[1] for item in acquired],
        "sealed_refs": [{"path": path, "sha256": sha} for path, sha in SEALED_REFS.items()],
        "validated_refs": dict(sorted(reader.used.items())),
        "validation_scope": "sealed_independent_audit_plus_fresh_source_sha_and_earlier_identity",
        "fresh_historical_replay": False, "models_called": 0, "network_called": False,
        "card_text_in_lineage": False, "external_delivery_authorized": False}
    return cards, lineage


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repo", choices=("pylint", "astropy"))
    parser.add_argument("task", choices=("seq-6506", "seq-14365"))
    args = parser.parse_args(argv)
    _, lineage = load_history(args.repo, args.task)
    print(json.dumps(lineage, ensure_ascii=False, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
