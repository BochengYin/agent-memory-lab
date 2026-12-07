"""Build extensions from one public base or the exact current candidate copy."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from rsi_five_native import native_inputs, fingerprint, generated_version


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--package", choices=("sklearn", "matplotlib", "astropy"), required=True)
    parser.add_argument("--base-commit", required=True)
    parser.add_argument("--public-version")
    parser.add_argument("--generated-version")
    args = parser.parse_args()
    original_inputs = native_inputs(args.source)
    args.output.mkdir(parents=True, exist_ok=False)
    with tempfile.TemporaryDirectory(prefix="new-five-native-build-") as temporary:
        source = Path(temporary) / "source"
        shutil.copytree(args.source, source, ignore=shutil.ignore_patterns(".git", "build", "dist", "__pycache__", "*.so"))
        if args.package == "matplotlib":
            dependencies = Path("/opt/new-five-mpl-build-dependencies")
            if not (dependencies / "dependency-manifest.json").is_file():
                raise RuntimeError("Matplotlib requires its exact public FreeType/Qhull build dependency prefix")
            (source / "build").mkdir()
            for name in ("freetype-2.6.1", "qhull-2020.2"):
                shutil.copytree(dependencies / name, source / "build" / name)
            (source / "mplsetup.cfg").write_text("[libs]\nsystem_freetype = false\nsystem_qhull = false\n")
        version = generated_version(args.public_version, args.base_commit, args.generated_version)
        environment = dict(os.environ, RSI_NATIVE_BUILD_ACTIVE="1", OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1",
            SETUPTOOLS_SCM_PRETEND_VERSION=version, MPLLOCALFREETYPE="0",
            CFLAGS="-I/opt/probe-python39/include/python3.9 " + os.environ.get("CFLAGS", ""),
            LDFLAGS="-L/opt/probe-python39/lib " + os.environ.get("LDFLAGS", ""))
        completed = subprocess.run([sys.executable, "setup.py", "build_ext", "--inplace", "-j", "2"],
            cwd=source, env=environment, timeout=1200)
        if completed.returncode:
            return completed.returncode
        package_root = source / ("lib" if args.package == "matplotlib" else "")
        files = {}
        for path in sorted(package_root.rglob("*.so")):
            if "build" in path.relative_to(package_root).parts:
                continue
            relative = path.relative_to(package_root)
            destination = args.output / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, destination)
            files[relative.as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
        generated = {}
        for relative in ("astropy/version.py", "astropy/_version.py", "matplotlib/_version.py"):
            path = package_root / relative
            if path.is_file() and not (args.source / ("lib" if args.package == "matplotlib" else "") / relative).is_file():
                destination = args.output / relative
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(path, destination)
                generated[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
        if not files:
            raise RuntimeError("native compilation produced no extension modules")
        if native_inputs(args.source) != original_inputs:
            raise RuntimeError("native source changed during compilation")
        manifest = {"schema": "rsi-memory-v1.five-repo-native-cache/v1", "package": args.package,
            "base_commit": args.base_commit, "native_inputs": original_inputs,
            "native_input_sha256": fingerprint(original_inputs), "native_files": files,
            "generated_metadata_files": generated, "native_file_count": len(files),
            "candidate_python_implementation_copied": False, "compiler": "gcc-debian12",
            "python": sys.version.split()[0], "build_exit_code": 0}
        manifest["public_generated_version"] = version
        (args.output / "native-manifest.json").write_text(json.dumps(manifest, sort_keys=True, indent=2) + "\n")
        print(json.dumps({"native_file_count": len(files), "native_input_sha256": fingerprint(original_inputs)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
