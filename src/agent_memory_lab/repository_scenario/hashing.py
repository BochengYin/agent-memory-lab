"""Stable content hashing for immutable RepositoryScenario bundles."""

from __future__ import annotations

import hashlib
from pathlib import Path


def calculate_scenario_content_hash(scenario_root: Path) -> str:
    if scenario_root.is_symlink():
        raise ValueError(f"scenario root cannot be a symlink: {scenario_root}")
    root = scenario_root.resolve()
    if not root.is_dir():
        raise ValueError(f"scenario root is not a directory: {scenario_root}")
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise ValueError(f"scenario bundles cannot contain symlinks: {path.relative_to(root)}")
        if not path.is_file():
            continue
        digest.update(path.relative_to(root).as_posix().encode("utf-8"))
        digest.update(b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()
