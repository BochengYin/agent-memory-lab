"""Copy an allowlist of runtime dependencies, never the intact Pandas source."""
from __future__ import annotations

import hashlib
import importlib.metadata
import json
from pathlib import Path
import shutil

DEPENDENCIES = {
    "numpy": "2.2.6", "python-dateutil": "2.9.0.post0", "pytz": "2025.2",
    "tzdata": "2025.2", "hypothesis": "6.131.9", "attrs": "26.1.0",
    "sortedcontainers": "2.4.0", "tabulate": "0.9.0",
}


def extract(site: Path, native: Path, output: Path) -> dict:
    if output.exists():
        raise ValueError("extraction output must be new")
    output.mkdir(parents=True)
    files = []

    def copy(source: Path, destination: Path) -> None:
        if source.is_symlink() or not source.is_file():
            raise ValueError(f"runtime input is not a regular file: {source}")
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, destination)
        files.append({"path": str(destination.relative_to(output)),
                      "sha256": hashlib.sha256(destination.read_bytes()).hexdigest()})

    distributions = {d.metadata["Name"].lower(): d for d in importlib.metadata.distributions(path=[str(site)])}
    for name, version in DEPENDENCIES.items():
        distribution = distributions[name]
        if distribution.version != version:
            raise ValueError(f"unexpected dependency version: {name}")
        for relative in distribution.files or ():
            parts = Path(relative).parts
            if ".." in parts or "__pycache__" in parts or str(relative).endswith(".pyc"):
                continue
            if parts[0].lower().startswith("pandas"):
                raise ValueError("third-party dependency unexpectedly contains Pandas")
            copy(site / relative, output / "dependencies" / relative)
    native_count = 0
    for source in sorted(native.rglob("*")):
        if source.is_file() and (source.suffix == ".so" or source.relative_to(native).as_posix() == "_version_meson.py"):
            copy(source, output / "native" / "pandas" / source.relative_to(native))
            native_count += source.suffix == ".so"
    if native_count != 44:
        raise ValueError("Pandas native module count differs from pinned evaluator")
    result = {"schema_version": "memory-probe-pandas-runtime-files/v1",
              "dependencies": DEPENDENCIES, "native_module_count": native_count,
              "files": sorted(files, key=lambda r: r["path"])}
    (output / "extracted-files.json").write_text(json.dumps(result, indent=2) + "\n")
    return result


if __name__ == "__main__":
    extract(Path("/usr/local/lib/python3.11/site-packages"),
            Path("/opt/pandas-runtime/pandas"), Path("/export"))
