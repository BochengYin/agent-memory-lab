"""Recover only SCM-generated Astropy version constants; never rebuild binaries."""
import ast
import argparse
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path

from setuptools_scm import get_version

parser = argparse.ArgumentParser()
parser.add_argument("--cache-root", type=Path, default=Path("/version-cache"))
parser.add_argument("--receipt", type=Path, default=Path("/metadata-receipt/receipt.json"))
args = parser.parse_args()
root = args.cache_root
before = {path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
          for path in root.rglob("*.so")}
rows = []
for directory in sorted(root.iterdir()):
    manifest_path = directory / "native-manifest.json"
    if not directory.is_dir() or not manifest_path.is_file():
        continue
    manifest = json.loads(manifest_path.read_text())
    assert manifest["package"] == "astropy" and directory.name == manifest["base_commit"]
    value = manifest["public_generated_version"]
    from packaging.version import Version
    assert value and value[0].isdigit()
    Version(value)
    output = directory / "astropy/_version.py"
    assert not output.exists()
    os.environ["SETUPTOOLS_SCM_PRETEND_VERSION"] = value
    observed = get_version(root=str(directory), write_to="astropy/_version.py")
    assert observed == value
    raw = output.read_bytes()
    tree = ast.parse(raw)
    # The official generated file is data-only; validate before admitting it.
    assignments = {}
    for node in tree.body:
        assert isinstance(node, ast.Assign)
        literal = ast.literal_eval(node.value)
        for target in node.targets:
            assert isinstance(target, ast.Name)
            assert target.id in {"version", "__version__", "version_tuple", "__version_tuple__"}
            assignments[target.id] = literal
    assert assignments.get("version") == value
    digest = hashlib.sha256(raw).hexdigest()
    manifest["generated_metadata_files"]["astropy/_version.py"] = digest
    manifest["generated_metadata_recovery"] = "official-setuptools_scm-same-public-version-and-native-input-binding"
    manifest_path.write_text(json.dumps(manifest, sort_keys=True, indent=2) + "\n")
    rows.append({"base_commit": manifest["base_commit"], "native_input_sha256": manifest["native_input_sha256"],
                 "public_generated_version": value, "metadata_sha256": digest,
                 "ast_node_types": sorted({type(node).__name__ for node in ast.walk(tree)})})
after = {path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
         for path in root.rglob("*.so")}
assert before == after and len(before) == 170 and len(rows) == 10
receipt = {"schema": "rsi-memory-v1.astropy-generated-version-recovery/v1",
    "setuptools_scm": importlib.metadata.version("setuptools_scm"), "native_files_unchanged": True,
    "native_file_count": len(before), "native_file_sha256s": before, "bases": rows,
    "candidate_python_implementation_copied": False, "gold_or_reference_used": False}
args.receipt.write_text(json.dumps(receipt, sort_keys=True, indent=2) + "\n")
print(json.dumps({"metadata_files": len(rows), "native_files_unchanged": True, "native_file_count": len(before)}))
