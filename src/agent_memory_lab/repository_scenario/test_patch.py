"""Validate and describe authoritative repository test patches."""

from __future__ import annotations

import re
from pathlib import PurePosixPath


class RepositoryTestPatchError(ValueError):
    """An authoritative repository test patch is unsafe or malformed."""


def is_repository_test_path(path: PurePosixPath) -> bool:
    """Return whether a normalized repository path belongs to test code."""

    return (
        "tests" in path.parts
        or (path.name.startswith("test_") and path.suffix == ".py")
        or path.name == "conftest.py"
    )


def _repository_test_patch_pairs(
    patch_text: str,
) -> tuple[tuple[PurePosixPath, PurePosixPath], ...]:
    raw_headers = re.findall(r"^diff --git ([^\r\n]+)$", patch_text, re.MULTILINE)
    if not raw_headers:
        raise RepositoryTestPatchError("repository test patch has no file targets")
    pairs: list[tuple[PurePosixPath, PurePosixPath]] = []
    for raw_header in raw_headers:
        match = re.fullmatch(r"a/(\S+) b/(\S+)", raw_header)
        if match is None:
            raise RepositoryTestPatchError(
                "repository test patch has an unsupported or quoted file header"
            )
        raw_before, raw_after = match.groups()
        pair = (PurePosixPath(raw_before), PurePosixPath(raw_after))
        for path in pair:
            if path.is_absolute() or ".." in path.parts or "." in path.parts:
                raise RepositoryTestPatchError("repository test patch has an unsafe file path")
            if not is_repository_test_path(path):
                raise RepositoryTestPatchError(
                    "repository test patch may modify only test file paths"
                )
        pairs.append(pair)
    return tuple(pairs)


def repository_test_patch_targets(patch_text: str) -> tuple[PurePosixPath, ...]:
    """Return every normalized test-only path named by an authoritative patch."""
    targets: list[PurePosixPath] = []
    for pair in _repository_test_patch_pairs(patch_text):
        for path in pair:
            if path not in targets:
                targets.append(path)
    return tuple(targets)


def repository_test_patch_result_paths(patch_text: str) -> tuple[PurePosixPath, ...]:
    """Return unique post-patch paths, suitable for selecting executable tests."""
    results: list[PurePosixPath] = []
    for _, path in _repository_test_patch_pairs(patch_text):
        if path not in results:
            results.append(path)
    return tuple(results)
