"""Credential-free offline checks for the Pandas solver image and masked baseline."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import uuid

IMAGE_PROBE = r'''
import hashlib, importlib.metadata, importlib.util, json
from pathlib import Path
import zipfile
native = Path('/opt/probe-pandas-native/pandas')
manifest_path = Path('/opt/probe-pandas-evidence/extracted-files.json')
manifest = json.loads(manifest_path.read_bytes())
bad_hashes = []
for entry in manifest['files']:
    relative = entry['path']
    if relative.startswith('dependencies/'):
        path = Path('/usr/local/lib/python3.11/dist-packages') / relative.removeprefix('dependencies/')
    else:
        path = Path('/opt/probe-pandas-native') / relative.removeprefix('native/')
    if hashlib.sha256(path.read_bytes()).hexdigest() != entry['sha256']:
        bad_hashes.append(relative)
unexpected_sources, archives_with_pandas, third_party_integrations = [], [], []
roots = ['/usr/local/lib/python3.11', '/usr/lib/python3', '/opt', '/root/.cache', '/home']
for root in roots:
    for path in Path(root).rglob('*'):
        if not path.is_file():
            continue
        if 'pandas' in path.parts and path.suffix in ('.py', '.pyc', '.pyo'):
            if path.is_relative_to('/usr/local/lib/python3.11/dist-packages/hypothesis/extra/pandas'):
                third_party_integrations.append(str(path))
            elif path != native / '_version_meson.py':
                unexpected_sources.append(str(path))
        if path.suffix in ('.whl', '.zip', '.pyz') and zipfile.is_zipfile(path):
            with zipfile.ZipFile(path) as z:
                if any('pandas' in Path(name).parts and name.endswith(('.py', '.pyc')) for name in z.namelist()):
                    archives_with_pandas.append(str(path))
result = {
    'no_installed_pandas_module': importlib.util.find_spec('pandas') is None,
    'no_installed_pandas_distribution': not any(d.metadata['Name'].lower() == 'pandas' for d in importlib.metadata.distributions()),
    'native_module_count': len(list(native.rglob('*.so'))),
    'native_python_files': [str(p.relative_to(native)) for p in native.rglob('*.py')],
    'unexpected_pandas_sources': unexpected_sources,
    'archives_with_pandas_python_source': archives_with_pandas,
    'hash_verified_hypothesis_pandas_integration_files': third_party_integrations,
    'extracted_file_count': len(manifest['files']),
    'extracted_file_hash_mismatches': bad_hashes,
    'evaluator_source_roots_absent': all(not Path(p).exists() for p in ('/opt/pandas-source','/opt/pandas-runtime','/opt/pandas-wheelhouse','/authoritative')),
}
print(json.dumps(result))
assert result['no_installed_pandas_module'] and result['no_installed_pandas_distribution']
assert result['native_module_count'] == 44 and result['native_python_files'] == ['_version_meson.py']
assert not unexpected_sources and not archives_with_pandas and not bad_hashes
assert result['evaluator_source_roots_absent']
'''

BASELINE_PROBE = r'''
import json, pandas as pd
group = pd.DataFrame({'a': [1, 1], 'b': [2, 3]}).groupby('a')
result = {'pandas_file': pd.__file__, 'pandas_version': pd.__version__,
          'native_file': pd._libs.lib.__file__, 'series_sum': int(pd.Series([1, 2]).sum()),
          'public_required_methods_absent': {name: not hasattr(group, name) for name in ('size', 'shift', 'nunique')}}
print(json.dumps(result))
assert result['pandas_file'] == '/workspace/pandas/__init__.py'
assert result['series_sum'] == 3
assert all(result['public_required_methods_absent'].values())
'''


def verify(lock_path: Path, candidate: Path, output: Path) -> dict:
    lock = json.loads(lock_path.read_bytes())
    image = lock["image_content_id"]
    observed = subprocess.run(["docker", "image", "inspect", "--format", "{{.Id}}", image],
                              check=True, capture_output=True, text=True, timeout=30).stdout.strip()
    if image != observed:
        raise ValueError("verification image differs from lock")
    output.mkdir(parents=True, exist_ok=False)
    invocations = []

    def run(label: str, args: list[str], mount: bool = False, inspect_as_root: bool = False):
        name = "aml-pandas-offline-verify-" + uuid.uuid4().hex
        command = ["docker", "run", "--rm", "--name", name, "--network=none", "--cap-drop=ALL",
                   "--security-opt=no-new-privileges", "--read-only", "--tmpfs", "/tmp:rw,nosuid,nodev,size=256m"]
        if inspect_as_root:
            command += ["--user", "0:0"]
        if mount:
            command += ["--mount", f"type=bind,source={candidate.resolve()},target=/workspace,readonly"]
        command += ["--entrypoint", "python", image, *args]
        try:
            result = subprocess.run(command, capture_output=True, text=True, timeout=120)
        except subprocess.TimeoutExpired:
            subprocess.run(["docker", "rm", "--force", name], capture_output=True, timeout=30)
            raise
        (output / f"{label}.stdout").write_text(result.stdout)
        (output / f"{label}.stderr").write_text(result.stderr)
        invocations.append({"label": label, "command": command, "returncode": result.returncode})
        result.check_returncode()
        return result.stdout

    contents = json.loads(run("image-contents", ["-c", IMAGE_PROBE], inspect_as_root=True))
    baseline = json.loads(run("public-baseline", ["-c", BASELINE_PROBE], mount=True))
    tests = run("visible-tests", ["-m", "pytest", "pandas/tests/frame/methods/test_pipe.py", "-q",
                                  "-p", "no:cacheprovider", "--junitxml=/tmp/test-data.xml"], mount=True)
    result = {"schema_version": "memory-probe-pandas-offline-environment-verification/v1",
              "solver_lock_sha256": hashlib.sha256(lock_path.read_bytes()).hexdigest(),
              "image_content_id": image, "all_checks_network_none": True,
              "image_contents": contents, "public_baseline": baseline,
              "visible_tests_passed": "6 passed" in tests, "invocations": invocations}
    (output / "verification.json").write_text(json.dumps(result, indent=2) + "\n")
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("lock", "candidate", "output"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    args = parser.parse_args()
    result = verify(args.lock, args.candidate, args.output)
    print(json.dumps({"image_content_id": result["image_content_id"], "visible_tests_passed": result["visible_tests_passed"]}))
