"""Import two pinned public SWE-Context tasks; never print opaque answer assets.

The official patches are copied only into the evaluator's private scenario
assets. Solver inputs retain the public issue and history-free base snapshots.
This is a development pair, not an independent confirmation set.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import sys
import tempfile

from tools.scenario_builders.build_swe_context_sphinx import _git
from tools.scenario_builders.import_membench_world import build_repository_scenario

ROOT = Path(__file__).resolve().parents[2]
SCENARIO = "swe-context-xarray-attrs-2"
TABLE_HASHES = {
    "Experience": "384aa65247255b4b95323d039f701b7ed9198570029c503a881f48ba73dfa7b9",
    "Related": "890aaf0fc82a739e5031232d81e208b82d71798c86d1960725055ffdeaeca2ad",
}
TASKS = (
    ("Experience", "pydata__xarray-6461", "exp-6461", "experience",
     "851dadeb0338403e5021c3fbe80cbc9127ee672d"),
    ("Related", "pydata__xarray-7220", "rel-7220", "related",
     "3aa75c8d00a4a2d4acf10d80f76b937cadb666b7"),
)


def build(source: Path, mirror: Path, output: Path) -> dict:
    import pyarrow.parquet as pq
    destination = ROOT / "benchmarks/coding_agent_memory_continuity/repository_scenarios" / SCENARIO
    if destination.exists() or output.exists():
        raise ValueError("import identities already exist")
    rows = []
    for table_name, identity, task_id, role, revision in TASKS:
        path = source / f"SWEContextBench_{table_name}.parquet"
        if hashlib.sha256(path.read_bytes()).hexdigest() != TABLE_HASHES[table_name]:
            raise ValueError("official table fingerprint differs")
        columns = ["instance_id", "repo", "base_commit", "version", "problem_statement",
                   "patch", "test_patch", "FAIL_TO_PASS", "PASS_TO_PASS"]
        matches = pq.read_table(path, columns=columns,
                                filters=[("instance_id", "=", identity)]).to_pylist()
        if len(matches) != 1:
            raise ValueError("official task is not unique")
        row = matches[0]
        if row["repo"] != "pydata/xarray" or row["base_commit"] != revision:
            raise ValueError("official task identity differs")
        rows.append((row, task_id, role))
    output.mkdir(parents=True)
    audit = {"schema": "rsi-memory-v1.xarray-pair-import/v1", "development_only": True,
             "provider_called": False, "private_bodies_exported": False,
             "scenario_id": SCENARIO, "table_sha256": TABLE_HASHES, "tasks": []}
    with tempfile.TemporaryDirectory(prefix="xarray-import-", dir=output) as temporary:
        world = Path(temporary)
        (world / "repo-mirror").symlink_to(mirror.resolve(), target_is_directory=True)
        checkout = world / "checkout"
        # All objects are local; shallow public base revisions are sufficient.
        import subprocess
        subprocess.run(["git", "clone", "--quiet", "--no-checkout", str(mirror.resolve()), str(checkout)],
                       check=True, capture_output=True, timeout=120)
        steps = []
        for row, task_id, role in rows:
            step_dir = world / "steps" / task_id
            step_dir.mkdir(parents=True)
            public = f"# {row['instance_id']}\n\n## Issue\n\n{row['problem_statement'].strip()}\n"
            (step_dir / "spec.md").write_text(public)
            (step_dir / "test_patch.diff").write_text(row["test_patch"])
            _git(checkout, "checkout", "--force", "--quiet", row["base_commit"])
            _git(checkout, "clean", "-fdq")
            _git(checkout, "apply", "--whitespace=nowarn", "-", input_text=row["patch"])
            changed = _git(checkout, "diff", "--name-only").splitlines()
            if not changed:
                raise ValueError("opaque reference changed no files")
            for name in changed:
                source_file = checkout / name
                if not source_file.is_file():
                    raise ValueError("opaque importer does not support reference deletions")
                target_file = world / "gold" / task_id / "repo" / name
                target_file.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source_file, target_file)
            f2p, p2p = json.loads(row["FAIL_TO_PASS"]), json.loads(row["PASS_TO_PASS"])
            steps.append({"id": task_id, "role": role, "instance_id": row["instance_id"],
                "spec": f"steps/{task_id}/spec.md", "test_patch": f"steps/{task_id}/test_patch.diff",
                "base_commit": row["base_commit"], "version": str(row["version"]),
                "fail_to_pass": f2p, "pass_to_pass_sample": p2p})
            audit["tasks"].append({"task_id": task_id, "instance_id": row["instance_id"],
                "upstream_revision": row["base_commit"], "public_issue_sha256": hashlib.sha256(public.encode()).hexdigest(),
                "reference_patch_sha256": hashlib.sha256(row["patch"].encode()).hexdigest(),
                "test_patch_sha256": hashlib.sha256(row["test_patch"].encode()).hexdigest(),
                "target_selector_count": len(f2p), "regression_selector_count": len(p2p),
                "regression_sampling": "none; full official list"})
        chain = {"world": SCENARIO, "source": "SWE-ContextBench 5bec275a2095768a53ac804ae4fdf90b1723b8af (MIT)",
                 "repo_mirror": "repo-mirror", "test_runner": "swebench_pytest", "test_timeout_s": 120,
                 "pair_map": {"rel-7220": "exp-6461"}, "steps": steps}
        raw = (json.dumps(chain, indent=2, sort_keys=True) + "\n").encode()
        (world / "chain.json").write_bytes(raw)
        audit["chain_sha256"] = hashlib.sha256(raw).hexdigest()
        build_repository_scenario(world_dir=world, scenario_root=destination, scenario_id=SCENARIO)
    audit["scenario_yaml_sha256"] = hashlib.sha256((destination / "scenario.yaml").read_bytes()).hexdigest()
    audit["importer_sha256"] = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    (output / "import.json").write_text(json.dumps(audit, indent=2, sort_keys=True) + "\n")
    return audit


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--mirror", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--pyarrow-site", type=Path)
    args = parser.parse_args()
    if args.pyarrow_site:
        sys.path.insert(0, str(args.pyarrow_site.resolve()))
    try:
        result = build(args.source, args.mirror, args.output)
    except Exception as error:
        # An upstream patch/apply error can contain answer text. Never emit it.
        print(json.dumps({"status": "failed", "exception_type": type(error).__name__}))
        raise SystemExit(1) from None
    print(json.dumps({"status": "imported", "scenario_id": result["scenario_id"],
                      "tasks": result["tasks"]}, sort_keys=True))


if __name__ == "__main__":
    main()
