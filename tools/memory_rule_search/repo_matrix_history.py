"""Read-only, provider-local historical banks for a nine-repository cap pilot.

Cases are chosen before new scoring: earliest proven two-card delivery, then
earliest one-card delivery, then earliest nonempty prior bank, then first task.
Historical outcomes are provenance only, never max_cards=1/2 trial results.
No historical task, private evaluator, native CLI or network is executed.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import stat

from . import repo_history as _history

ROOT = _history.ROOT
STUDY = _history.STUDY
OLD_CLAUDE = "artifacts/rsi-memory-v1/multirepo-medium-target-primary-20261115-003"
OLD_CODEX = "artifacts/rsi-memory-v1/multirepo-codex-medium-target-primary-20261115-001"
OLD_SEAL = OLD_CLAUDE + "/study-final-seal-001/seal.json"
OLD_REPORT = OLD_CLAUDE + "/reporting-004/final-report-001.json"
REPOS = ("xarray", "pandas", "sympy", "sphinx", "pytest", "matplotlib", "pylint", "scikit-learn", "astropy")
PROVIDERS = ("codex", "claude")
SEALED_REFS = {
    **_history.SEALED_REFS,
    OLD_SEAL: "449607926902bdd10820d52187d18e2bc6c4f4d441ba2a2914ecf5ec6ca1fb7b",
    OLD_REPORT: "3b49afa00c878615b821cb8889c9c8793e32ea0baaa7f9ac4d208433c2f39b11",
}
_require = _history._require
_sha = _history._sha
_digest = _history._digest
_relative = _history._relative
_is_hash = _history._is_hash
_one = _history._one


class _Reader:
    """Finite authenticated metadata reads; card contents use semantic pins too."""

    def __init__(self):
        self.pins = dict(SEALED_REFS)
        self.catalogs = []
        self.used = {}

    def catalog(self, mapping):
        _require(type(mapping) is dict, "authenticated reference map required")
        self.catalogs.append(mapping)

    def expected(self, path, *, required=True):
        values = [mapping[path] for mapping in (self.pins, *self.catalogs) if path in mapping]
        _require(not required or values, "unanchored matrix metadata read")
        _require(all(_is_hash(value) for value in values) and len(set(values)) <= 1,
                 "selected matrix reference commitments disagree")
        return values[0] if values else None

    def _bytes(self, path, *, limit):
        relative = _relative(path)
        _require(any(path.startswith(prefix + "/") for prefix in (STUDY, OLD_CLAUDE, OLD_CODEX)),
                 "matrix read outside the three sealed cohorts")
        directory = os.open(ROOT, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            for part in relative.parts[:-1]:
                child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=directory)
                os.close(directory)
                directory = child
            fd = os.open(relative.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
            try:
                before = os.fstat(fd)
                _require(stat.S_ISREG(before.st_mode) and before.st_size <= limit,
                         "bounded ordinary matrix input required")
                raw = bytearray()
                while chunk := os.read(fd, min(65536, limit + 1 - len(raw))):
                    raw.extend(chunk)
                    _require(len(raw) <= limit, "matrix input exceeds bound")
                after = os.fstat(fd)
            finally:
                os.close(fd)
        finally:
            os.close(directory)
        identity = lambda s: (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)
        _require(identity(before) == identity(after), "matrix input changed while reading")
        return bytes(raw)

    def raw(self, path):
        expected = self.expected(path)
        raw = self._bytes(path, limit=64 * 1024 * 1024)
        _require(_sha(raw) == expected, "matrix input SHA differs")
        self.used[path] = expected
        return raw

    def document(self, path):
        return _history._json(self.raw(path))

    def card(self, path, semantic_sha, blob_sha=None):
        # Old4 committed canonical card content via its sealed bank, rather
        # than every blob's serialization. Never invent an old raw blob pin.
        _require(_is_hash(semantic_sha) and (blob_sha is None or _is_hash(blob_sha)), "invalid card commitments")
        expected = self.expected(path, required=False)
        _require(expected is None or blob_sha is None or expected == blob_sha, "card blob commitments disagree")
        raw = self._bytes(path, limit=65536)
        actual = _sha(raw)
        _require((expected is None or actual == expected) and (blob_sha is None or actual == blob_sha),
                 "matrix card raw SHA differs")
        card = _history._card(raw)
        _require(card.content_sha256 == semantic_sha, "matrix card semantic SHA differs")
        self.pins[path] = actual
        self.used[path] = actual
        return card, actual, len(raw), expected is not None or blob_sha is not None

    def unchanged(self):
        for path in tuple(self.used):
            self.raw(path)


def _rank(row):
    if row["historical_delivered_count"] == 2:
        return 0
    if row["historical_delivered_count"] == 1:
        return 1
    return 2 if row["historical_bank_count"] > 0 else 3


def _metadata(row):
    a = row["assignment"]
    return {"repo_id": a["repo_id"], "provider": a["provider"], "task_id": a["task_id"],
        "scenario_id": a["scenario_id"], "cell_id": a["cell_id"], "position": a["position"],
        "historical_selected_count": row["selected_count"], "historical_delivered_count": row["delivered_count"],
        "historical_bank_count": row["bank_count"], "historical_source_epoch": row["source_epoch"],
        "selection_reason": ("two_card_delivery" if row["delivered_count"] == 2 else
            "one_card_delivery" if row["delivered_count"] == 1 else
            "nonempty_prior_bank" if row["bank_count"] else "empty_bank"),
        "historical_two_card_contrast_available": row["delivered_count"] == 2,
        "new_payload_comparison_required": True}


class _Snapshot:
    def __init__(self):
        self.reader = reader = _Reader()
        seal = reader.document(OLD_SEAL)
        old = reader.document(OLD_REPORT)
        report = reader.document(_history.FINAL + "report.json")
        evidence = reader.document(_history.FINAL + "audit-evidence.json")
        receipt = reader.document(_history.FINAL + "receipt.json")
        plan = reader.document(STUDY + "/continuation-007/queue-plan-001.json")
        _require(seal.get("status") == "COMPLETE_REPLAY_AND_PAIRED_INTERPRETATION_SEALED"
                 and old.get("complete_verified") is True, "sealed independent Old4 evidence required")
        reader.catalog({ref["path"]: ref["sha256"] for ref in seal["refs"]})
        _require(reader.expected(OLD_REPORT) == SEALED_REFS[OLD_REPORT], "Old4 seal/report binding differs")
        _require(report.get("status") == receipt.get("status") == _history._VERIFIED
                 and report.get("descriptive_coverage_verified") is True
                 and report.get("primary_started") == 200 and report.get("formal_observed") == 194,
                 "sealed independent New5 evidence required")
        for name in ("report.json", "audit-evidence.json"):
            _require(receipt["outputs"][name] == {"path": _history.FINAL + name,
                "sha256": SEALED_REFS[_history.FINAL + name]}, "New5 receipt binding differs")
        prior = plan["authority"]["protected_prior_refs"]
        _require(_digest(prior) == plan["authority"]["protected_prior_refs_sha256"], "New5 prior commitment differs")
        reader.catalog(prior)
        reader.catalog(report["evidence_refs"])
        self.groups = {(repo, provider): [] for repo in REPOS for provider in PROVIDERS}
        self.outputs = {}
        self.cache = {}
        for provider in PROVIDERS:
            cohort = OLD_CODEX if provider == "codex" else OLD_CLAUDE
            for doc in old["providers"][provider]["repositories"]:
                repo = doc["repo_id"]
                _require(repo in REPOS[:4] and doc["closed_verified"] is True and doc["issues"] == [],
                         "Old4 repository evidence is not independently closed")
                reader.catalog({ref["path"]: ref["sha256"] for ref in doc["refs"].values()})
                epoch = old["source_pins_sha256"]
                self.outputs[(repo, provider, epoch)] = cohort + "/runs/" + repo + "-001"
                for row in doc["rows"]:
                    if row["arm"] != "memory":
                        continue
                    a = {key: row[key] for key in _history._ASSIGNMENT_FIELDS}
                    a.update(provider=provider, repo_id=repo)
                    self.groups[(repo, provider)].append({"assignment": a, "raw": row, "source_epoch": epoch,
                        "selected_count": len(row["selected_prior_sources"]),
                        "delivered_count": len(row["actual_delivered_prior_sources"]),
                        "bank_count": row["bank_size_before"], "old4": True})
        for segment in plan["authority"]["prior_segments"]:
            outputs = segment.get("outputs")
            if outputs is None:
                outputs = [{"provider": "codex", "repo_id": "pytest", "output": segment["output"]}]
            for out in outputs:
                key = (out["repo_id"], out["provider"], segment["source_epoch"])
                _require(key not in self.outputs, "ambiguous historical output/epoch")
                self.outputs[key] = out["output"]
        for job in plan["jobs"]:
            if job["repo_id"] == "qualification":
                continue
            self.outputs[(job["repo_id"], job["provider"], plan["source_pins_sha256"])] = job["output"]
        normalized = evidence["normalized_evidence"]
        records = normalized["old_records"] + normalized["new_records"]
        keys = [(r["assignment"]["provider"], r["assignment"]["repo_id"], r["assignment"]["cell_id"]) for r in records]
        _require(len(records) == len(set(keys)) == 200, "New5 assignment coverage differs")
        for row in records:
            a = row["assignment"]
            if a["arm"] != "memory":
                continue
            _require(a["repo_id"] in REPOS[4:] and a["provider"] in PROVIDERS, "foreign New5 assignment")
            count = len(row["selected_card_ids"])
            self.groups[(a["repo_id"], a["provider"])].append({"assignment": a, "raw": row,
                "source_epoch": row["source_epoch"], "selected_count": count,
                "delivered_count": count if row.get("two_role_delivery_proven") is True else 0,
                "bank_count": len(row["bank_before_card_ids"]), "old4": False})
        for (repo, provider), group in self.groups.items():
            group.sort(key=lambda row: row["assignment"]["position"])
            expected = (2, 3, 10, 16)[REPOS.index(repo)] if repo in REPOS[:4] else 10
            _require(len(group) == expected and all(type(r["assignment"]["position"]) is int for r in group)
                     and [r["assignment"]["position"] for r in group] == list(range(1, expected + 1)),
                     "repository/provider task sequence differs")
            for row in group:
                _require(type(row["bank_count"]) is int and 0 <= row["bank_count"] < row["assignment"]["position"]
                         and 0 <= row["delivered_count"] <= row["selected_count"] <= 2,
                         "invalid historical bank/exposure counts")

    def document(self, path):
        if path not in self.cache:
            self.cache[path] = self.reader.document(path)
        return self.cache[path]

    def source(self, row):
        a, raw = row["assignment"], row["raw"]
        output = self.outputs[(a["repo_id"], a["provider"], row["source_epoch"])]
        cells = self.document(output + "/cells.json")
        cell = _one(cells, lambda x: x.get("cell_id") == a["cell_id"], "unique original source cell required")
        seal = self.document(output + "/sequence-seal.json")
        config = seal["config"]
        _require(seal["source_pins_sha256"] == row["source_epoch"] == _digest(seal["source_pins"])
                 and seal["config_sha256"] == _digest(config) and config["repo_spec"]["repo_id"] == a["repo_id"],
                 "source's original seal identity differs")
        _one(config["assignments"], lambda x: all(x.get(k) == a[k] for k in _history._ASSIGNMENT_FIELDS),
             "source assignment is not in its sealed sequence")
        proof = cell.get("sequence_audit", {})
        _require(all(cell.get(k) == a[k] for k in ("cell_id", "task_id", "scenario_id", "arm", "position"))
                 and a["role"] == "source" and cell.get("source") is True and cell.get("run_id") == raw["run_id"]
                 and all(cell.get(k) is True for k in ("target_pass", "regression_pass", "cleanup_proven", "memory_written", "memory_admitted"))
                 and all(proof.get(k) is True for k in ("proof_valid", "formal_evidence_valid", "target_pass", "regression_pass", "capture_admitted"))
                 and proof.get("issues") == proof.get("capture_issues") == [], "source lacks verified dual-PASS/capture/cleanup")
        if row["old4"]:
            _require(raw.get("proof_valid") is raw.get("formal_evidence_valid") is raw.get("memory_admitted") is True
                     and raw.get("cleanup_proven") is True and raw["target_status"] == raw["regression_status"] == "PASS",
                     "Old4 independent source verdict differs")
            produced = None
        else:
            _require(all(raw.get(k) is True for k in _history._TRUE_FIELDS), "New5 independently verified card admission differs")
            produced = _one(raw["produced_cards"], lambda _: True, "one original source card required")
            _require(produced["source_assignment_key"] == a["provider"] + "/" + a["repo_id"] + "/" + a["cell_id"]
                     and produced["source_epoch"] == row["source_epoch"], "New5 card source binding differs")
        bank = self.document(output + "/bank.json")
        _require(bank.get("arm") == "memory" and bank["repo_spec"]["repo_id"] == a["repo_id"], "source bank belongs to another scope")
        entry = _one(bank["entries"], lambda x: x.get("source_cell_id") == a["cell_id"], "unique original bank entry required")
        _require(all(entry.get(k) == v for k, v in {"source_task_id": a["task_id"], "source_position": a["position"],
            "source_cell_id": a["cell_id"], "source_run_id": raw["run_id"]}.items()), "card bank lineage differs")
        memory_file = _relative(cell["memory_file"])
        _require(cell["memory_file"] == entry["memory_file"] and memory_file.parts ==
                 (cell["stage"], "memories", a["cell_id"] + ".json"), "card is not its original source capture")
        if produced:
            _require(produced["card_id"] == entry["memory_id"] and produced["content_sha256"] == entry["sha256"],
                     "normalized card identity differs from original bank")
        blob_path = output + "/" + memory_file.as_posix()
        card, blob_sha, blob_bytes, old_blob_pin = self.reader.card(blob_path, entry["sha256"],
            produced["body_sha256"] if produced else None)
        if produced:
            _require(produced["body_bytes"] == blob_bytes, "card raw byte length differs")
        semantic_path = output + "/expected-task-semantics.json"
        semantic_sha = seal["expected_task_semantics_sha256"]
        _require(_is_hash(semantic_sha), "sealed source task semantics required")
        self.reader.catalog({semantic_path: semantic_sha})
        revision = self.document(semantic_path)[a["scenario_id"] + "/" + a["task_id"]]["source_revision"]
        _require(card.memory_id == entry["memory_id"] and card.source_task_id == a["task_id"]
                 and card.source_revision == revision, "typed source card identity/revision differs")
        return card, {"memory_id": card.memory_id, "source_task_id": a["task_id"], "source_position": a["position"],
            "source_cell_id": a["cell_id"], "source_run_id": raw["run_id"], "source_epoch": row["source_epoch"],
            "source_revision": revision, "content_sha256": card.content_sha256,
            "blob": {"path": blob_path, "sha256": blob_sha, "bytes": blob_bytes},
            "blob_sha_previously_sealed": old_blob_pin, "semantic_sha_previously_sealed": True,
            "source_record_sha256": _digest(raw), "source_cell_sha256": _digest(cell),
            "verification": {"schema": "source-verification/v1", "card_sha256": card.content_sha256,
                "target_passed": True, "regression_passed": True, "cleanup_proven": True}}


def _group(snapshot, repo, provider):
    _require(type(repo) is str and repo in REPOS and type(provider) is str and provider in PROVIDERS,
             "one of the nine repositories and two providers is required")
    return snapshot.groups[(repo, provider)]


def more_eligible_tasks(repo: str, provider: str) -> tuple[dict, ...]:
    """Offer all sealed tasks, including cases with no selectable earlier card."""
    snapshot = _Snapshot()
    result = tuple(_metadata(row) for row in _group(snapshot, repo, provider))
    snapshot.reader.unchanged()
    return result


def plan_cases() -> tuple[dict, ...]:
    """Choose exactly one deterministic case for each repo/provider group."""
    snapshot = _Snapshot()
    result = []
    for repo in REPOS:
        for provider in PROVIDERS:
            group = _group(snapshot, repo, provider)
            chosen = min((_metadata(row) for row in group), key=lambda row: (_rank(row), row["position"]))
            chosen["selection_reason"] = "first_" + chosen["selection_reason"]
            result.append(chosen)
    snapshot.reader.unchanged()
    return tuple(result)


def load_history(repo: str, provider: str, task: str) -> tuple[tuple[_history.TransferableLessonMemory, ...], dict]:
    """Return an identical eligible bank for both proposed cap arms, plus lineage.

    Every card comes from an earlier admitted MEMORY cell in the same original
    provider/repository sequence. Historical banks, qualifications and proposed
    max1/max2 outcomes are never merged. Card acquisition grants no outbound
    permission. The lineage contains hashes and identities, not card prose.
    """
    snapshot = _Snapshot()
    group = _group(snapshot, repo, provider)
    target = _one(group, lambda row: row["assignment"]["task_id"] == task, "unique sealed target task required")
    position = target["assignment"]["position"]
    sources = [row for row in group if row["assignment"]["position"] < position and row["raw"].get("memory_admitted") is True]
    _require(all(row["assignment"]["scenario_id"] == target["assignment"]["scenario_id"]
        and row["assignment"]["repo_id"] == repo and row["assignment"]["provider"] == provider
        for row in sources), "historical bank crosses provider/repository/scenario sequence")
    acquired = [snapshot.source(row) for row in sources]
    cards = tuple(pair[0] for pair in acquired)
    identities = [card.memory_id for card in cards]
    _require(len(identities) == len(set(identities)) == target["bank_count"], "target's recorded earlier bank differs")
    if not target["old4"]:
        _require(identities == target["raw"]["bank_before_card_ids"], "New5 ordered pre-task bank differs")
    selected = (target["raw"]["selected_prior_sources"] if target["old4"] else target["raw"]["selected_card_ids"])
    selected_ids = [entry["memory_id"] for entry in selected] if target["old4"] else selected
    _require(len(set(selected_ids)) == len(selected_ids) and set(selected_ids) <= set(identities),
             "historical selection includes a foreign/same-task/future card")
    by_id = {card.memory_id: card for card in cards}
    if target["old4"]:
        _require(all(entry["sha256"] == by_id[entry["memory_id"]].content_sha256 for entry in selected),
                 "Old4 historical selected card semantic commitment differs")
    snapshot.reader.unchanged()
    lineage = {"schema": "memory-rule-search.repo-matrix-history/v1", **_metadata(target),
        "bank_count": len(cards), "bank_ids": identities, "cards": [pair[1] for pair in acquired],
        "historical_selected_ids": selected_ids, "identical_bank_for_both_caps": True,
        "validation_scope": "sealed_independent_audit_plus_fresh_source_sha_and_earlier_identity",
        "fresh_historical_replay": False, "historical_outcomes_are_new_cap_results": False,
        "fully_blind": False,
        "card_text_in_lineage": False, "models_called": 0, "network_called": False,
        "external_delivery_authorized": False, "validated_refs": dict(sorted(snapshot.reader.used.items())),
        "limitations": ["Zero/one eligible selections do not create a cap contrast.",
            "Historic SymPy rel-19484 informed v2 design; this pilot is not a blind heldout validation.",
            "Old4 and New5 source/environment epochs remain separate."]}
    return cards, lineage


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", choices=REPOS)
    parser.add_argument("--provider", choices=PROVIDERS)
    parser.add_argument("--task")
    args = parser.parse_args(argv)
    if args.task:
        _require(args.repo is not None and args.provider is not None, "task acquisition requires repo/provider")
        _, result = load_history(args.repo, args.provider, args.task)
    elif args.repo or args.provider:
        _require(args.repo is not None and args.provider is not None, "task listing requires repo/provider")
        result = more_eligible_tasks(args.repo, args.provider)
    else:
        result = plan_cases()
    print(json.dumps(result, ensure_ascii=False, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
