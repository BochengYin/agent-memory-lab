from __future__ import annotations

import io
import os
from pathlib import Path

import pytest

from tools.feasibility_checks._support import credential_sandbox
from tools.feasibility_checks._support.credential_sandbox import (
    CredentialSourceChanged,
    CredentialSourceRejected,
    open_credential_material,
)


def write_private_file(path: Path, content: bytes) -> None:
    path.write_bytes(content)
    path.chmod(0o600)


def test_exact_private_credential_can_be_streamed_without_exposing_its_value(
    tmp_path: Path,
) -> None:
    source = tmp_path / "auth.json"
    neighbor = tmp_path / "config.toml"
    secret = b'{"access_token":"synthetic-secret-token-1234567890"}\n'
    write_private_file(source, secret)
    write_private_file(neighbor, b"unrelated = true\n")
    destination = io.BytesIO()
    scalar_destination = io.BytesIO()
    scalar_literal_destination = io.BytesIO()

    with open_credential_material(source) as material:
        material.write_to(destination)
        material.write_json_string_to(scalar_destination, ("access_token",))
        material.write_json_string_literal_to(
            scalar_literal_destination, ("access_token",)
        )

        assert destination.getvalue() == secret
        assert scalar_destination.getvalue() == b"synthetic-secret-token-1234567890"
        assert (
            scalar_literal_destination.getvalue()
            == b'"synthetic-secret-token-1234567890"'
        )
        assert "synthetic-secret-token" not in repr(material)
        assert material.contains_sensitive_value(b"Bearer synthetic-secret-token-1234567890")
        assert not material.contains_sensitive_value(b"safe provider output")

    assert source.read_bytes() == secret
    assert neighbor.read_bytes() == b"unrelated = true\n"


@pytest.mark.parametrize(
    "invalid_source",
    ("symlink", "directory", "fifo", "wide_permissions"),
)
def test_credential_source_must_be_one_private_regular_file(
    tmp_path: Path,
    invalid_source: str,
) -> None:
    private_file = tmp_path / "private.json"
    write_private_file(private_file, b'{"token":"synthetic-secret-token-1234567890"}\n')
    if invalid_source == "symlink":
        source = tmp_path / "credential.json"
        source.symlink_to(private_file)
    elif invalid_source == "directory":
        source = tmp_path / "credential"
        source.mkdir()
    elif invalid_source == "fifo":
        source = tmp_path / "credential.pipe"
        os.mkfifo(source, 0o600)
    else:
        source = private_file
        source.chmod(0o644)

    with pytest.raises(CredentialSourceRejected, match="credential source rejected") as error:
        with open_credential_material(source):
            pass

    assert "synthetic-secret-token" not in str(error.value)


def test_credential_source_size_limit_fails_closed(tmp_path: Path) -> None:
    source = tmp_path / "auth.json"
    write_private_file(source, b"x" * 33)

    with pytest.raises(CredentialSourceRejected, match="credential source rejected"):
        with open_credential_material(source, maximum_bytes=32):
            pass


def test_source_replacement_is_detected_when_the_context_closes(tmp_path: Path) -> None:
    source = tmp_path / "auth.json"
    replacement = tmp_path / "replacement.json"
    write_private_file(source, b'{"token":"synthetic-secret-token-1234567890"}\n')
    write_private_file(replacement, b'{"token":"different-secret-token-0987654321"}\n')

    with pytest.raises(CredentialSourceChanged, match="credential source changed") as error:
        with open_credential_material(source):
            os.replace(replacement, source)

    assert "synthetic-secret-token" not in str(error.value)
    assert "different-secret-token" not in str(error.value)


def test_same_inode_mutation_during_read_is_rejected_before_material_is_yielded(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "auth.json"
    original = b'{"token":"synthetic-secret-token-1234567890"}\n'
    replacement = b'{"token":"different-secret-token-0987654321"}\n'
    assert len(original) == len(replacement)
    write_private_file(source, original)
    real_read = credential_sandbox.os.read
    first_read = True
    body_entered = False

    def mutate_before_read(descriptor: int, size: int) -> bytes:
        nonlocal first_read
        if first_read:
            first_read = False
            source.write_bytes(replacement)
        return real_read(descriptor, size)

    monkeypatch.setattr(credential_sandbox.os, "read", mutate_before_read)

    with pytest.raises(CredentialSourceRejected, match="credential source rejected"):
        with open_credential_material(source):
            body_entered = True

    assert not body_entered


def test_pre_yield_parse_failure_closes_descriptor_and_wipes_content(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "auth.json"
    write_private_file(source, b'{"token":"synthetic-secret-token-1234567890"}\n')
    opened_descriptors: list[int] = []
    captured_content: list[bytearray] = []
    real_open = credential_sandbox.os.open

    def recording_open(path, flags):
        descriptor = real_open(path, flags)
        opened_descriptors.append(descriptor)
        return descriptor

    def fail_sensitive_value_extraction(content: bytearray) -> list[bytearray]:
        captured_content.append(content)
        raise RecursionError("synthetic parser failure")

    monkeypatch.setattr(credential_sandbox.os, "open", recording_open)
    monkeypatch.setattr(
        credential_sandbox,
        "_extract_sensitive_values",
        fail_sensitive_value_extraction,
    )

    with pytest.raises(CredentialSourceRejected, match="credential source rejected"):
        with open_credential_material(source):
            pass

    assert len(opened_descriptors) == 1
    with pytest.raises(OSError):
        credential_sandbox.os.fstat(opened_descriptors[0])
    assert captured_content and set(captured_content[0]) == {0}


def test_sensitive_value_copies_are_wiped_when_encoding_expansion_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "auth.json"
    write_private_file(source, b'{"token":"synthetic-secret-token-1234567890"}\n')
    captured_values: list[bytearray] = []

    def fail_encoding_expansion(values: list[bytearray]) -> list[bytearray]:
        captured_values.extend(values)
        raise MemoryError("synthetic expansion failure")

    monkeypatch.setattr(
        credential_sandbox,
        "_expand_sensitive_encodings",
        fail_encoding_expansion,
    )

    with pytest.raises(CredentialSourceRejected, match="credential source rejected"):
        with open_credential_material(source):
            pass

    assert captured_values
    assert all(set(value) == {0} for value in captured_values)
