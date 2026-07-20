"""Assemble only exact archived AI Wiki source plus hash-pinned wheel contents."""

from __future__ import annotations

import argparse
import shutil
import stat
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--archive-root", type=Path, required=True)
    parser.add_argument("--dependency-root", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    arguments = parser.parse_args()

    package_source = arguments.archive_root / "src" / "ai_wiki_toolkit"
    if not package_source.is_dir() or arguments.output_root.exists():
        raise SystemExit("invalid or already assembled AI Wiki source tree")
    shutil.copytree(arguments.dependency_root, arguments.output_root, symlinks=True)
    destination = arguments.output_root / "ai_wiki_toolkit"
    shutil.copytree(package_source, destination, symlinks=True)
    for candidate in arguments.output_root.rglob("*"):
        if stat.S_ISLNK(candidate.lstat().st_mode):
            raise SystemExit("assembled AI Wiki tree contains a symbolic link")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
