from __future__ import annotations

from pathlib import PurePosixPath

import pytest

from agent_memory_lab.run_records.candidate_evidence import (
    CandidateEvidenceVerificationError,
    _decode_snapshot,
    _encode_snapshot,
    _tree_sha256,
    _TreeEntry,
)
from agent_memory_lab.run_records.secret_filtering import (
    RejectingExactValueRunRecordSecretFilter,
)


def test_snapshot_decoder_rejects_a_tree_with_an_implicit_parent_directory() -> None:
    entries = (
        _TreeEntry(
            path=PurePosixPath("missing-parent/file.py"),
            kind="file",
            mode=0o444,
            content=b"value = 1\n",
        ),
    )
    encoded = _encode_snapshot(entries, tree_sha256=_tree_sha256(entries))

    with pytest.raises(CandidateEvidenceVerificationError, match="explicit parent"):
        _decode_snapshot(encoded)


def test_candidate_byte_filter_finds_a_multibyte_secret_at_a_nonzero_offset() -> None:
    secret = "synthetic-🔐-credential"
    secret_filter = RejectingExactValueRunRecordSecretFilter((secret,))

    with pytest.raises(RuntimeError, match="registered secret"):
        secret_filter.reject_bytes(b"prefix:" + secret.encode("utf-8") + b":suffix")

    secret_filter.reject_bytes(b"prefix:synthetic-safe-value:suffix")


def test_candidate_byte_filter_rechecks_a_generation_registered_during_scan(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    secret_filter = RejectingExactValueRunRecordSecretFilter(("initial-secret",))
    late_secret = "synthetic-late-rotation-secret"
    original_reject_batch = secret_filter._reject_bytes_batch
    injected = False

    def interleaved_reject_batch(
        content: bytes,
        keyed_fingerprints: tuple[tuple[int, frozenset[bytes]], ...],
        rolling_fingerprints: tuple[tuple[int, frozenset[int]], ...],
    ) -> None:
        nonlocal injected
        if not injected:
            injected = True
            secret_filter.register_secret_values((late_secret,))
        original_reject_batch(content, keyed_fingerprints, rolling_fingerprints)

    monkeypatch.setattr(secret_filter, "_reject_bytes_batch", interleaved_reject_batch)

    with pytest.raises(RuntimeError, match="registered secret"):
        secret_filter.reject_bytes_since(late_secret.encode("utf-8"), after_generation=0)
