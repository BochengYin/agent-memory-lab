from __future__ import annotations

import hashlib
import os
from pathlib import Path

import pytest

import agent_memory_lab._filesystem_safety as filesystem_safety


def test_hash_regular_file_uses_no_follow_and_returns_sha256(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "source.txt"
    source.write_bytes(b"stable bytes\n")
    observed_flags: list[int] = []
    real_open = os.open

    def recording_open(path: Path, flags: int) -> int:
        observed_flags.append(flags)
        return real_open(path, flags)

    monkeypatch.setattr(filesystem_safety.os, "open", recording_open)

    digest = filesystem_safety.hash_regular_file(source)

    assert digest == hashlib.sha256(b"stable bytes\n").hexdigest()
    assert observed_flags
    assert observed_flags[0] & os.O_NOFOLLOW


def test_hash_regular_file_rejects_a_path_replaced_between_inspection_and_open(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "source.txt"
    source.write_bytes(b"original\n")
    original = tmp_path / "original.txt"
    real_open = os.open

    def replacing_open(path: Path, flags: int) -> int:
        source.rename(original)
        source.write_bytes(b"replacement\n")
        return real_open(path, flags)

    monkeypatch.setattr(filesystem_safety.os, "open", replacing_open)

    with pytest.raises(OSError, match="identity changed"):
        filesystem_safety.hash_regular_file(source)


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        (0o000, True),
        (0o400, True),
        (0o440, True),
        (0o444, True),
        (0o200, False),
        (0o600, False),
        (0o644, False),
    ],
)
def test_provisional_readonly_mode_accepts_only_read_bits(mode: int, expected: bool) -> None:
    assert filesystem_safety.is_provisional_readonly_mode(mode) is expected
