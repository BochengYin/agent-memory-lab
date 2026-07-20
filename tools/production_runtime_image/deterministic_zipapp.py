"""Build one byte-reproducible executable zipapp from an already assembled tree."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import stat
import tempfile
import zipfile
from pathlib import Path

_FIXED_ZIP_TIMESTAMP = (1980, 1, 1, 0, 0, 0)
_SHEBANG = b"#!/usr/bin/env python3\n"
_MAIN = b"from ai_wiki_toolkit.cli import app\napp()\n"


def build_deterministic_zipapp(
    source_root: Path,
    output_path: Path,
    contract_path: Path,
    *,
    source_revision: str,
    source_archive_sha256: str,
    version: str,
) -> str:
    """Create the zipapp and its canonical content contract."""

    if not source_root.is_dir():
        raise ValueError("source_root must be an existing directory")
    if output_path.exists() or contract_path.exists():
        raise ValueError("output paths must not already exist")
    files = _regular_source_files(source_root)
    if Path("ai_wiki_toolkit/cli.py") not in files:
        raise ValueError("source_root does not contain the AI Wiki CLI")
    if Path("__main__.py") in files:
        raise ValueError("source_root must not override the fixed zipapp entrypoint")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=output_path.parent, delete=False) as temporary:
        zip_path = Path(temporary.name)
    try:
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_STORED) as archive:
            _write_member(archive, Path("__main__.py"), _MAIN)
            for relative_path in files:
                _write_member(archive, relative_path, (source_root / relative_path).read_bytes())
        with output_path.open("xb") as output:
            output.write(_SHEBANG)
            output.write(zip_path.read_bytes())
        output_path.chmod(0o555)
    finally:
        zip_path.unlink(missing_ok=True)

    artifact_sha256 = hashlib.sha256(output_path.read_bytes()).hexdigest()
    contract = {
        "allowed_argv_prefixes": [
            ["aiwiki-toolkit", "record-reuse"],
            ["aiwiki-toolkit", "record-reuse-check"],
        ],
        "artifact_path": "/opt/agent-memory-lab/raw-tools/aiwiki-toolkit.pyz",
        "content_sha256": artifact_sha256,
        "public_executable": "aiwiki-toolkit",
        "schema_version": "agent-memory-lab.ai-wiki-tool-contract/v1",
        "source_archive_sha256": source_archive_sha256,
        "source_revision": source_revision,
        "version": version,
    }
    contract_path.write_text(
        json.dumps(contract, allow_nan=False, sort_keys=True, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )
    contract_path.chmod(0o444)
    return artifact_sha256


def _regular_source_files(source_root: Path) -> tuple[Path, ...]:
    files: list[Path] = []
    for candidate in source_root.rglob("*"):
        relative = candidate.relative_to(source_root)
        metadata = candidate.lstat()
        if stat.S_ISLNK(metadata.st_mode):
            raise ValueError(f"source tree contains a symbolic link: {relative}")
        if candidate.is_dir():
            continue
        if not stat.S_ISREG(metadata.st_mode):
            raise ValueError(f"source tree contains a non-regular file: {relative}")
        if candidate.suffix == ".pyc" or "__pycache__" in candidate.parts:
            continue
        files.append(relative)
    return tuple(sorted(files, key=lambda path: path.as_posix().encode("utf-8")))


def _write_member(archive: zipfile.ZipFile, path: Path, content: bytes) -> None:
    member = zipfile.ZipInfo(path.as_posix(), _FIXED_ZIP_TIMESTAMP)
    member.create_system = 3
    member.compress_type = zipfile.ZIP_STORED
    member.external_attr = (stat.S_IFREG | 0o444) << 16
    archive.writestr(member, content)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--contract-output", type=Path, required=True)
    parser.add_argument("--source-revision", required=True)
    parser.add_argument("--source-archive-sha256", required=True)
    parser.add_argument("--version", required=True)
    arguments = parser.parse_args()
    digest = build_deterministic_zipapp(
        arguments.source_root,
        arguments.output,
        arguments.contract_output,
        source_revision=arguments.source_revision,
        source_archive_sha256=arguments.source_archive_sha256,
        version=arguments.version,
    )
    os.write(1, f"{digest}\n".encode("ascii"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
