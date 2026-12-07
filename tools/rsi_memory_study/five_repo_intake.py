"""Publicly select and opaquely import the five additional reset-style repositories.

Selection uses only the allowlisted public columns. Answer patches and selectors
are projected only for exact preregistered IDs inside ``build``; they never leave
the private scenario assets except as hashes and aggregate selector counts.
Neither this module nor its CLI dispatches a solver or calls a model.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import traceback

ROOT = Path(__file__).resolve().parents[2]
SOURCE_REVISION = "5bec275a2095768a53ac804ae4fdf90b1723b8af"
SOURCE_DATASET = "jiayuanz3/SWEContextBench"
TABLE_HASHES = {
    "Experience": "384aa65247255b4b95323d039f701b7ed9198570029c503a881f48ba73dfa7b9",
    "Related": "890aaf0fc82a739e5031232d81e208b82d71798c86d1960725055ffdeaeca2ad",
}
RELATIONSHIP_SHA256 = "4bcbe81657a58ad3349ae97c8ff836ed154d3e30d98de2207b1bc5309843ce93"
PUBLIC_COLUMNS = (
    "repo", "instance_id", "problem_statement", "base_commit", "version",
    "created_at", "environment_setup_commit",
)
REPOSITORIES = {
    "pytest": "pytest-dev/pytest",
    "pylint": "pylint-dev/pylint",
    "scikit-learn": "scikit-learn/scikit-learn",
    "matplotlib": "matplotlib/matplotlib",
    "astropy": "astropy/astropy",
}
# Each entry is (public issue number, API strand). Membership was chosen from
# public requests before environment qualification or any model performance.
PRIMARY = {
    "pytest": ((7236, "skip-state"), (7373, "skip-state"), (7432, "skip-state"),
               (7490, "skip-state"), (7571, "logging-state"), (7672, "logging-state"),
               (8399, "fixture-lifecycle"), (8906, "skip-state"),
               (10051, "logging-state"), (10081, "skip-state")),
    "pylint": ((5859, "configuration-parsing"), (6386, "configuration-parsing"),
               (6506, "configuration-parsing"), (6528, "path-discovery"),
               (6903, "execution-context"), (7080, "path-discovery"),
               (7114, "path-discovery"), (7228, "configuration-parsing"),
               (7277, "execution-context"), (8898, "configuration-parsing")),
    "scikit-learn": ((25102, "transform-output"), (26300, "input-schema"),
                     (25365, "transform-output"), (25500, "transform-output"),
                     (25570, "transform-output"), (25578, "input-schema"),
                     (25747, "transform-output"), (25931, "input-schema"),
                     (25973, "model-selection"), (26323, "transform-output")),
    "matplotlib": ((22835, "mappable-colors"), (22865, "mappable-colors"),
                   (24149, "axes-lifecycle"), (22864, "mappable-colors"),
                   (24627, "axes-lifecycle"), (25079, "mappable-colors"),
                   (25332, "serialization"), (25498, "mappable-colors"),
                   (25352, "serialization"), (26208, "axes-lifecycle")),
    "astropy": ((13453, "table-io"), (13977, "array-protocol"), (14182, "table-io"),
                (14500, "array-protocol"), (14365, "table-io"), (14369, "table-io"),
                (14508, "fits-format"), (15082, "array-protocol"),
                (14598, "fits-format"), (14995, "array-protocol")),
}
# Reserve rank is explicit and immutable; successful replacements are re-sorted
# by the induced official public DAG. Only a recorded qualification failure permits
# replacement, and no model outcome can trigger replacement.
RESERVES = {
    "pytest": ((10356, "skip-state"), (7220, "fixture-lifecycle"),
               (7205, "fixture-lifecycle"), (7521, "fixture-lifecycle"),
               (7982, "fixture-lifecycle"), (8365, "fixture-lifecycle"),
               (5227, "logging-state"), (5413, "fixture-lifecycle")),
    "pylint": ((7993, "configuration-parsing"), (4970, "configuration-parsing"),
               (4604, "path-discovery"), (4551, "path-discovery"),
               (4661, "execution-context")),
    "scikit-learn": ((25232, "transform-output"),
                     (26194, "input-schema"), (15093, "input-schema"),
                     (14629, "model-selection"), (14092, "model-selection"),
                     (14983, "model-selection"), (12471, "transform-output"),
                     (12622, "input-schema"), (13124, "model-selection"),
                     (12682, "transform-output")),
    "matplotlib": ((25311, "serialization"), (23476, "serialization"),
                   (23913, "serialization"), (23687, "axes-lifecycle"),
                   (24870, "axes-lifecycle"), (26466, "axes-lifecycle"),
                   (25479, "mappable-colors"), (22871, "axes-lifecycle"),
                   (24334, "axes-lifecycle"), (26011, "axes-lifecycle")),
    "astropy": ((14309, "table-io"), (14539, "fits-format"),
                (13236, "table-io"), (8872, "array-protocol"),
                (8707, "fits-format"), (6938, "fits-format"),
                (7336, "array-protocol"), (7606, "array-protocol")),
}


def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def encode(value) -> bytes:
    return (json.dumps(value, indent=2, sort_keys=True) + "\n").encode()


def write_new(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as stream:
        stream.write(encode(value))


def _tables(source: Path):
    for name, expected in TABLE_HASHES.items():
        path = source / f"SWEContextBench_{name}.parquet"
        if digest(path.read_bytes()) != expected:
            raise ValueError("official source fingerprint differs")
        yield name, path


def public_rows(source: Path) -> list[dict]:
    """Filter at the Arrow scan, before materializing any repository rows."""
    import pyarrow.parquet as pq
    rows = {}
    for name, path in _tables(source):
        projected = pq.read_table(path, columns=list(PUBLIC_COLUMNS),
                                 filters=[("repo", "in", list(REPOSITORIES.values()))])
        for raw in projected.to_pylist():
            if raw["repo"] not in REPOSITORIES.values():
                raise ValueError("non-allowlisted repository reached projection")
            row = {key: raw[key] for key in PUBLIC_COLUMNS}
            row["version"] = None if row["version"] is None else str(row["version"])
            row["source_table"] = name
            previous = rows.setdefault(row["instance_id"], row)
            if any(previous[key] != row[key] for key in ("repo", "base_commit", "created_at")):
                raise ValueError("duplicate public identity differs")
    return sorted(rows.values(), key=lambda row: (row["repo"], row["created_at"], row["instance_id"]))


def _task(row: dict, *, strand: str, rank: int) -> dict:
    return {**row, "task_id": "seq-" + row["instance_id"].rsplit("-", 1)[1],
            "api_strand": strand, "selection_rank": rank,
            "public_issue_sha256": digest(row["problem_statement"].encode())}


def public_relationships(source: Path, rows: list[dict]) -> list[dict]:
    """Read only public instance IDs, after filtering to the five-repo pool."""
    import pyarrow.parquet as pq
    path = source / "SWEContextBench_Relationship.parquet"
    if digest(path.read_bytes()) != RELATIONSHIP_SHA256:
        raise ValueError("official relationship fingerprint differs")
    identities = [row["instance_id"] for row in rows]
    projected = pq.read_table(path, columns=["experience_instance_id", "related_instance_id"],
                             filters=[("experience_instance_id", "in", identities),
                                      ("related_instance_id", "in", identities)]).to_pylist()
    return [dict(zip(("experience_instance_id", "related_instance_id"), pair))
            for pair in sorted({(row["experience_instance_id"], row["related_instance_id"]) for row in projected})]


def official_dag(tasks: list[dict], rows: list[dict], relationships: list[dict]) -> tuple[list[dict], list[dict], list[dict]]:
    """Preserve only exact official source/related IDs, never same-base aliases.

    Prefer forward-created edges only if an actual relationship cycle must be
    broken, then retain acyclic reverse-time edges. Public equal base revisions
    do not establish equal target contracts or substitute relationship IDs.
    """
    index = {row["instance_id"]: row for row in rows}
    selected = {row["instance_id"]: row for row in tasks}
    candidates = []
    for relation in relationships:
        source = index[relation["experience_instance_id"]]
        target = index[relation["related_instance_id"]]
        a = selected.get(source["instance_id"])
        b = selected.get(target["instance_id"])
        if a is None or b is None or a["instance_id"] == b["instance_id"]:
            continue
        candidates.append({**relation, "source_instance_id": a["instance_id"],
                           "target_instance_id": b["instance_id"],
                           "public_base_alias_used": False,
                           "reverse_created_at": a["created_at"] > b["created_at"]})
    candidates.sort(key=lambda row: (row["reverse_created_at"], row["source_instance_id"], row["target_instance_id"]))
    adjacent = {identity: set() for identity in selected}
    accepted, excluded = [], []
    def reaches(a, b):
        pending, visited = [a], set()
        while pending:
            node = pending.pop()
            if node == b:
                return True
            if node not in visited:
                visited.add(node)
                pending.extend(adjacent[node])
        return False
    for edge in candidates:
        a, b = edge["source_instance_id"], edge["target_instance_id"]
        if reaches(b, a):
            excluded.append({**edge, "reason": "cycle_in_official_relationship_graph"})
        else:
            adjacent[a].add(b)
            accepted.append(edge)
    ordered = []
    pending = set(selected)
    while pending:
        ready = [identity for identity in pending if not any(identity in adjacent[parent] for parent in pending)]
        if not ready:
            raise ValueError("official public relationship graph is cyclic")
        identity = min(ready, key=lambda key: (selected[key]["created_at"], key))
        ordered.append(selected[identity])
        pending.remove(identity)
    return ordered, accepted, excluded


def prepare(source: Path, output: Path) -> dict:
    rows = public_rows(source)
    relationships = public_relationships(source, rows)
    index = {(row["repo"], int(row["instance_id"].rsplit("-", 1)[1])): row for row in rows}
    repos = []
    for repo_id, repo in REPOSITORIES.items():
        groups = []
        seen_bases = set()
        for definitions in (PRIMARY[repo_id], RESERVES[repo_id]):
            group = []
            for rank, (number, strand) in enumerate(definitions, 1):
                row = index[(repo, number)]
                if row["base_commit"] in seen_bases:
                    raise ValueError("primary/reserve public bases are not independent")
                seen_bases.add(row["base_commit"])
                group.append(_task(row, strand=strand, rank=rank))
            groups.append(group)
        selected, edges, excluded_edges = official_dag(groups[0], rows, relationships)
        if len(selected) != 10 or not 2 <= len({row["api_strand"] for row in selected}) <= 3:
            raise ValueError("ten tasks in two or three API strands required")
        repos.append({"repo_id": repo_id, "repo": repo,
                      "scenario_id": f"swe-context-{repo_id}-online10-v1",
                      "public_candidate_count": sum(row["repo"] == repo for row in rows),
                      "selected": selected, "reserves": groups[1],
                      "official_dag_edges": edges, "excluded_cycle_edges": excluded_edges,
                      "problem_statement_utf8_bytes": sum(len(row["problem_statement"].encode()) for row in selected),
                      "largest_problem_statement_utf8_bytes": max(len(row["problem_statement"].encode()) for row in selected)})
    manifest = {
        "schema": "rsi-memory-v1.five-repo-public-intake/v1",
        "source": {"dataset": SOURCE_DATASET, "revision": SOURCE_REVISION,
                   "table_sha256": TABLE_HASHES,
                   "relationship_sha256": RELATIONSHIP_SHA256,
                   "url": f"https://huggingface.co/datasets/{SOURCE_DATASET}/tree/{SOURCE_REVISION}/data"},
        "selection_policy": {
            "basis": "public issue semantics, API transfer strands, version concentration; no model outcomes",
            "task_order": "official experience-to-related DAG first; among currently ready nodes created_at then instance_id",
            "public_projection_columns": list(PUBLIC_COLUMNS),
            "distinct_public_bases": "no shared base_commit among selected/reserve; this does not imply same-base candidates are aliases",
            "duplicate_public_rows": "first official row, Experience before Related; exact public issue hash binds opaque import",
            "replacement": "before first model only; earliest ranked reserve after recorded environment qualification failure; re-sort by official public DAG",
            "after_model_failure": "retain task and outcome; replacement forbidden",
            "regression_sampling": "lexicographically sorted unique official PASS_TO_PASS first 8, or all if fewer",
            "target_sampling": "all official FAIL_TO_PASS; no pruning",
            "evaluation_scope": "official target selectors and fixed sampled regressions; not whole-repository regression",
            "code_and_session_reset": "each task; memory only earlier same-repository self-generated v2 cards",
            "source_relation": "exact official public relationship IDs only; equal base revisions never substitute an ID; API strands are semantic hypotheses, not official edges; no patch/hidden-test matching",
        },
        "models_dispatched": False,
        "selection_revision": 3,
        "private_bodies_exported": False,
        "intake_tool_sha256": digest(Path(__file__).read_bytes()),
        "repositories": repos,
        "public_relationships": relationships,
        "public_identity_index": [{key: row[key] for key in ("repo", "instance_id", "base_commit", "created_at")}
                                  for row in rows],
    }
    write_new(output / "public-intake-manifest.json", manifest)
    write_new(output / "public-candidate-projection.json", rows)
    return manifest


def chosen_tasks(manifest: dict, repo_id: str, replacements: list[dict] | None = None) -> list[dict]:
    repo = next(row for row in manifest["repositories"] if row["repo_id"] == repo_id)
    chosen = {row["instance_id"]: row for row in repo["selected"]}
    reserves = iter(repo["reserves"])
    for entry in replacements or []:
        if set(entry) != {"excluded_instance_id", "reserve_instance_id", "reason", "evidence_path", "evidence_sha256", "before_first_model"}:
            raise ValueError("exact replacement record required")
        if entry["before_first_model"] is not True or entry["reason"] not in {
            "environment_qualification_failure", "opaque_import_qualification_failure"
        }:
            raise ValueError("replacement allowed only for pre-model qualification failure")
        if entry["excluded_instance_id"] not in chosen:
            raise ValueError("replacement source is not currently selected")
        candidate = next(reserves)
        if candidate["instance_id"] != entry["reserve_instance_id"]:
            raise ValueError("replacement must follow preregistered reserve rank")
        evidence = Path(entry["evidence_path"])
        if digest(evidence.read_bytes()) != entry["evidence_sha256"]:
            raise ValueError("replacement qualification evidence differs")
        del chosen[entry["excluded_instance_id"]]
        chosen[candidate["instance_id"]] = candidate
    if not replacements:
        return list(repo["selected"])
    # Reserve replacements can change the induced graph; resolve it from the
    # same public identities using metadata already present in the manifest.
    public_index = {row["instance_id"]: row for row in manifest.get("public_identity_index", [])}
    relevant = [edge for edge in manifest.get("public_relationships", [])
                if edge["experience_instance_id"] in public_index and edge["related_instance_id"] in public_index]
    return official_dag(list(chosen.values()), list(public_index.values()), relevant)[0]


def _opaque_rows(source: Path, tasks: list[dict], *, reference: bool = True) -> dict[str, dict]:
    import pyarrow.parquet as pq
    rows = {}
    for name, path in _tables(source):
        identities = [row["instance_id"] for row in tasks if row["source_table"] == name]
        if not identities:
            continue
        private_columns = ["test_patch", "FAIL_TO_PASS", "PASS_TO_PASS"]
        if reference:
            private_columns.append("patch")
        for row in pq.read_table(path, columns=[*PUBLIC_COLUMNS, *private_columns],
                                 filters=[("instance_id", "in", identities), ("repo", "in", list(REPOSITORIES.values()))]).to_pylist():
            task = next(task for task in tasks if task["instance_id"] == row["instance_id"])
            if any(row[key] != task[key] for key in PUBLIC_COLUMNS if key != "version"):
                continue
            # Old official tables contain duplicate rows. The predeclared
            # public policy chooses the first physical official row, without
            # inspecting answer similarity or selector contents.
            rows.setdefault(row["instance_id"], row)
    if set(rows) != {row["instance_id"] for row in tasks}:
        raise ValueError("opaque source identity mismatch")
    return rows


def target_contract(row: dict, *, repo_id: str, evaluator_definition: dict) -> tuple[str, str]:
    """Return target/full fingerprints without returning any test identifiers."""
    target = {
        "base_commit": row["base_commit"],
        "test_asset_sha256": digest(row["test_patch"].encode()),
        "full_official_target_nodes_sha256": digest(encode(sorted(set(json.loads(row["FAIL_TO_PASS"]))))),
        "evaluator_definition_sha256": digest(encode(evaluator_definition)),
        "candidate_python_path": {"pytest": "src", "matplotlib": "lib"}.get(repo_id, "."),
    }
    target_fingerprint = digest(encode(target))
    full = {"target_contract_sha256": target_fingerprint,
            "sampled_regression_nodes_sha256": digest(encode(sorted(set(json.loads(row["PASS_TO_PASS"])))[:8]))}
    return target_fingerprint, digest(encode(full))


def audit_contracts(*, source: Path, manifest_path: Path, manifest_sha256: str, output: Path,
                    replacements: dict[str, list[dict]] | None = None) -> dict:
    """Check selected/reserve and public-alias duplicates, entirely opaquely."""
    raw = manifest_path.read_bytes()
    if digest(raw) != manifest_sha256:
        raise ValueError("public intake manifest fingerprint differs")
    manifest = json.loads(raw)
    public = public_rows(source)
    rows = _opaque_rows(source, public, reference=False)
    definitions = {
        "runner": "swebench_pytest", "targets": "all official FAIL_TO_PASS",
        "regressions": "sorted unique official PASS_TO_PASS first eight or all if fewer",
        "code_state_policy": "reset", "test_patch_policy": "test-only; pinned original assets",
        "sources": {path: digest((ROOT / path).read_bytes()) for path in (
            "src/agent_memory_lab/implementations/evaluators/pytest_evaluator.py",
            "src/agent_memory_lab/repository_scenario/test_patch.py",
            "tools/rsi_memory_study/task_environment.py")},
    }
    by_repo = {value: key for key, value in REPOSITORIES.items()}
    fingerprints = {identity: target_contract(row, repo_id=by_repo[row["repo"]], evaluator_definition=definitions)
                    for identity, row in rows.items()}
    groups, full_groups = {}, {}
    for identity, (target, full) in fingerprints.items():
        groups.setdefault(target, []).append(identity)
        full_groups.setdefault(full, []).append(identity)
    registered = {task["instance_id"] for repo in manifest["repositories"]
                  for task in [*repo["selected"], *repo["reserves"]]}
    selected = {task["instance_id"] for repo in manifest["repositories"]
                for task in chosen_tasks(manifest, repo["repo_id"], (replacements or {}).get(repo["repo_id"]))}
    target_clusters = [{"public_instance_ids": sorted(identities),
                        "registered_instance_ids": sorted(registered.intersection(identities)),
                        "selected_instance_ids": sorted(selected.intersection(identities)),
                        "regression_sampling_differs": len({fingerprints[identity][1] for identity in identities}) > 1}
                       for identities in groups.values() if len(identities) > 1]
    full_clusters = [sorted(identities) for identities in full_groups.values() if len(identities) > 1]
    alias_checks = []
    for repo in manifest["repositories"]:
        for edge in [*repo.get("official_dag_edges", []), *repo.get("excluded_cycle_edges", [])]:
            if edge["public_base_alias_used"]:
                a, b = edge["experience_instance_id"], edge["related_instance_id"]
                x, y = edge["source_instance_id"], edge["target_instance_id"]
                alias_checks.append({"repo_id": repo["repo_id"],
                                     "official_source_instance_id": a, "official_target_instance_id": b,
                                     "proposed_source_instance_id": x, "proposed_target_instance_id": y,
                                     "source_target_contract_equal": fingerprints[a][0] == fingerprints[x][0],
                                     "target_target_contract_equal": fingerprints[b][0] == fingerprints[y][0],
                                     "source_full_contract_equal": fingerprints[a][1] == fingerprints[x][1],
                                     "target_full_contract_equal": fingerprints[b][1] == fingerprints[y][1]})
    result = {
        "schema": "rsi-memory-v1.five-repo-opaque-target-contract-audit/v1",
        "public_intake_sha256": manifest_sha256, "evaluator_definition": definitions,
        "replacements": replacements or {},
        "public_candidate_count": len(rows), "registered_candidate_count": len(registered),
        "selected_candidate_count": len(selected), "target_duplicate_cluster_count": len(target_clusters),
        "full_contract_duplicate_cluster_count": len(full_clusters),
        "registered_target_duplicate_cluster_count": sum(len(row["registered_instance_ids"]) > 1 for row in target_clusters),
        "selected_target_duplicate_cluster_count": sum(len(row["selected_instance_ids"]) > 1 for row in target_clusters),
        "target_duplicate_clusters": target_clusters, "full_contract_duplicate_clusters": full_clusters,
        "public_alias_contract_checks": alias_checks,
        "private_bodies_or_nodes_exported": False, "reference_patch_projected": False,
        "provider_called": False,
    }
    write_new(output, result)
    return result


def build(*, source: Path, mirror: Path, manifest_path: Path, manifest_sha256: str,
          repo_id: str, destination: Path, output: Path,
          replacements: list[dict] | None = None) -> dict:
    """Generate private assets without exposing the bodies or selector names."""
    from tools.scenario_builders.build_swe_context_sphinx import _git
    from tools.scenario_builders.import_membench_world import build_repository_scenario
    raw_manifest = manifest_path.read_bytes()
    if digest(raw_manifest) != manifest_sha256:
        raise ValueError("public intake manifest fingerprint differs")
    manifest = json.loads(raw_manifest)
    if manifest["source"]["table_sha256"] != TABLE_HASHES or repo_id not in REPOSITORIES:
        raise ValueError("pinned source and repository required")
    repo = next(row for row in manifest["repositories"] if row["repo_id"] == repo_id)
    tasks = chosen_tasks(manifest, repo_id, replacements)
    if destination.exists() or output.exists():
        raise ValueError("new scenario and audit identities required")
    rows = _opaque_rows(source, tasks)
    output.mkdir(parents=True)
    audit = {"schema": "rsi-memory-v1.five-repo-opaque-import/v1", "repo_id": repo_id,
             "scenario_id": repo["scenario_id"], "public_intake_sha256": manifest_sha256,
             "models_dispatched": False, "private_bodies_exported": False,
             "qualification_claimed": False, "replacements": replacements or [], "tasks": [],
             "source_ownership": {"public_issue": "official allowlisted problem_statement",
                                  "public_repository": "official public GitHub base_commit; root-only synthetic snapshots",
                                  "private_tests": "official test_patch and selectors; opaque infrastructure only",
                                  "private_reference": "official patch applied opaquely in isolated checkout; infrastructure only"}}
    with tempfile.TemporaryDirectory(prefix="opaque-import-", dir=output) as temporary:
        world = Path(temporary)
        (world / "repo-mirror").symlink_to(mirror.resolve(), target_is_directory=True)
        checkout = world / "checkout"
        subprocess.run(["git", "clone", "--quiet", "--no-checkout", str(mirror.resolve()), str(checkout)],
                       check=True, capture_output=True, timeout=300)
        tasks, official_edges, excluded_edges = official_dag(
            tasks, manifest.get("public_identity_index", tasks), manifest.get("public_relationships", []))
        task_ids_by_instance = {task["instance_id"]: task["task_id"] for task in tasks}
        pair_map = {task_ids_by_instance[edge["target_instance_id"]]: task_ids_by_instance[edge["source_instance_id"]]
                    for edge in official_edges}
        audit["official_dag_edges"] = official_edges
        audit["excluded_cycle_edges"] = excluded_edges
        steps = []
        for task in tasks:
            row = rows[task["instance_id"]]
            if any(row[key] != task[key] for key in PUBLIC_COLUMNS if key != "version"):
                raise ValueError("public and opaque row identity differs")
            task_id = task["task_id"]
            step_dir = world / "steps" / task_id
            step_dir.mkdir(parents=True)
            public = f"# {row['instance_id']}\n\n## Issue\n\n{row['problem_statement'].strip()}\n"
            (step_dir / "spec.md").write_text(public)
            (step_dir / "test_patch.diff").write_text(row["test_patch"])
            _git(checkout, "checkout", "--force", "--quiet", row["base_commit"])
            _git(checkout, "clean", "-fdq")
            _git(checkout, "apply", "--whitespace=nowarn", "-", input_text=row["patch"])
            changed = sorted(set(_git(checkout, "diff", "--name-only").splitlines()) |
                             set(_git(checkout, "ls-files", "--others", "--exclude-standard").splitlines()))
            if not changed:
                raise ValueError("opaque reference changed no files")
            for name in changed:
                source_file = checkout / name
                if not source_file.is_file():
                    raise ValueError("opaque reference deletion requires pre-model reserve")
                target = world / "gold" / task_id / "repo" / name
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source_file, target)
            target_selectors = json.loads(row["FAIL_TO_PASS"])
            regression_selectors = sorted(set(json.loads(row["PASS_TO_PASS"])))[:8]
            if not target_selectors or not all(isinstance(value, str) for value in [*target_selectors, *regression_selectors]):
                raise ValueError("official selector identity invalid")
            strand = task["api_strand"]
            role = "related" if task_id in pair_map else "experience"
            steps.append({"id": task_id, "role": role, "instance_id": row["instance_id"],
                          "spec": f"steps/{task_id}/spec.md", "test_patch": f"steps/{task_id}/test_patch.diff",
                          "base_commit": row["base_commit"], "version": str(row["version"] or ""),
                          "fail_to_pass": target_selectors, "pass_to_pass_sample": regression_selectors})
            audit["tasks"].append({"task_id": task_id, "instance_id": row["instance_id"],
                "api_strand": strand, "base_commit": row["base_commit"],
                "environment_setup_commit": row["environment_setup_commit"],
                "created_at": row["created_at"], "version": task["version"],
                "problem_statement_utf8_bytes": len(row["problem_statement"].encode()),
                "public_issue_sha256": task["public_issue_sha256"],
                "reference_patch_sha256": digest(row["patch"].encode()),
                "test_patch_sha256": digest(row["test_patch"].encode()),
                "target_selector_count": len(target_selectors),
                "regression_selector_count": len(regression_selectors),
                "official_regression_selector_count": len(json.loads(row["PASS_TO_PASS"]))})
        chain = {"world": repo["scenario_id"], "source": f"SWE-ContextBench {SOURCE_REVISION} (MIT)",
                 "repo_mirror": "repo-mirror", "test_runner": "swebench_pytest", "test_timeout_s": 900,
                 "pair_map": pair_map, "steps": steps}
        (world / "chain.json").write_bytes(encode(chain))
        audit["source_chain_sha256"] = digest(encode(chain))
        build_repository_scenario(world_dir=world, scenario_root=destination, scenario_id=repo["scenario_id"])
    # The shared importer assumes top-level packages. These public repository
    # layouts use src/ and lib/ respectively; evaluator imports must use them.
    if repo_id in {"pytest", "matplotlib"}:
        import yaml
        path = destination / "scenario.yaml"
        scenario = yaml.safe_load(path.read_bytes())
        scenario["candidate_python_path"] = "src" if repo_id == "pytest" else "lib"
        placeholder = destination / "public/repository" / scenario["candidate_python_path"]
        placeholder.mkdir()
        (placeholder / "SCENARIO_SOURCE.md").write_text(
            "This public layout placeholder is not materialized. Each task uses "
            "its hash-pinned upstream repository snapshot.\n")
        path.write_text(yaml.safe_dump(scenario, sort_keys=False, width=100))
    audit["scenario_manifest_sha256"] = digest((destination / "scenario.yaml").read_bytes())
    audit["scenario_path"] = str(destination.resolve())
    audit["public_task_specification_utf8_bytes"] = sum((destination / "public/coding_tasks" / (task["task_id"] + ".md")).stat().st_size for task in audit["tasks"])
    audit["intake_tool_sha256"] = digest(Path(__file__).read_bytes())
    write_new(output / "import-audit.json", audit)
    return audit


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["prepare", "build", "audit-contracts"])
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--pyarrow-site", type=Path)
    parser.add_argument("--mirror", type=Path)
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--manifest-sha256")
    parser.add_argument("--repo-id", choices=REPOSITORIES)
    parser.add_argument("--destination", type=Path)
    parser.add_argument("--replacements", type=Path)
    args = parser.parse_args()
    if args.pyarrow_site:
        sys.path.insert(0, str(args.pyarrow_site.resolve()))
    try:
        if args.command == "prepare":
            result = prepare(args.source, args.output)
            summary = {"status": "prepared", "repositories": [
                {"repo_id": repo["repo_id"], "selected": len(repo["selected"]), "reserves": len(repo["reserves"])}
                for repo in result["repositories"]],
                "manifest_sha256": digest((args.output / "public-intake-manifest.json").read_bytes())}
        elif args.command == "audit-contracts":
            if args.manifest is None or args.manifest_sha256 is None:
                raise ValueError("pinned public manifest required")
            replacements = json.loads(args.replacements.read_bytes()) if args.replacements else None
            if isinstance(replacements, list):
                replacements = {"pytest": replacements}
            result = audit_contracts(source=args.source, manifest_path=args.manifest,
                                     manifest_sha256=args.manifest_sha256, output=args.output,
                                     replacements=replacements)
            summary = {"status": "audited", **{key: result[key] for key in (
                "public_candidate_count", "registered_candidate_count", "selected_candidate_count",
                "target_duplicate_cluster_count", "full_contract_duplicate_cluster_count",
                "registered_target_duplicate_cluster_count", "selected_target_duplicate_cluster_count")},
                "target_duplicate_clusters": result["target_duplicate_clusters"],
                "public_alias_contract_checks": result["public_alias_contract_checks"]}
        else:
            if any(value is None for value in (args.mirror, args.manifest, args.manifest_sha256, args.repo_id, args.destination)):
                raise ValueError("build arguments required")
            result = build(source=args.source, mirror=args.mirror, manifest_path=args.manifest,
                           manifest_sha256=args.manifest_sha256, repo_id=args.repo_id,
                           destination=args.destination, output=args.output,
                           replacements=json.loads(args.replacements.read_bytes()) if args.replacements else None)
            summary = {"status": "built", "repo_id": args.repo_id,
                       "scenario_manifest_sha256": result["scenario_manifest_sha256"], "tasks": result["tasks"]}
    except Exception as error:
        # subprocess exceptions may contain answer/test bodies. Never stringify.
        frames = traceback.extract_tb(error.__traceback__)
        print(json.dumps({"status": "failed", "exception_type": type(error).__name__,
                          "locations": [f"{Path(frame.filename).name}:{frame.lineno}:{frame.name}" for frame in frames]}))
        raise SystemExit(1) from None
    print(json.dumps(summary, sort_keys=True))


if __name__ == "__main__":
    main()
