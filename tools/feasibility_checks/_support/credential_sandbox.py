"""Fail-closed access to one explicitly authorized credential file."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import stat
from base64 import b64encode, urlsafe_b64encode
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Iterator
from urllib.parse import quote_from_bytes


class CredentialSourceRejected(RuntimeError):
    """The selected source is not one private, bounded regular file."""


class CredentialSourceChanged(RuntimeError):
    """The selected source changed while isolated material was in use."""


@dataclass(frozen=True)
class _SourceIdentity:
    device: int
    inode: int
    uid: int
    gid: int
    mode: int
    size: int
    modified_ns: int
    changed_ns: int

    @classmethod
    def from_stat(cls, value: os.stat_result) -> _SourceIdentity:
        return cls(
            device=value.st_dev,
            inode=value.st_ino,
            uid=value.st_uid,
            gid=value.st_gid,
            mode=stat.S_IMODE(value.st_mode),
            size=value.st_size,
            modified_ns=value.st_mtime_ns,
            changed_ns=value.st_ctime_ns,
        )


class CredentialMaterial:
    """Redacted, in-memory credential material that can only be streamed."""

    def __init__(self, content: bytearray) -> None:
        self._content = content
        raw_sensitive_values = _extract_sensitive_values(content)
        try:
            self._sensitive_values = _expand_sensitive_encodings(raw_sensitive_values)
        finally:
            for value in raw_sensitive_values:
                value[:] = b"\x00" * len(value)
        self._closed = False

    def __repr__(self) -> str:
        state = "closed" if self._closed else "open"
        return f"CredentialMaterial(<redacted>, state={state})"

    def write_to(self, destination: BinaryIO) -> None:
        """Stream the authorized bytes without returning or logging them."""

        self._require_open()
        _write_bytes(destination, self._content)

    def write_json_string_to(
        self,
        destination: BinaryIO,
        key_path: tuple[str, ...],
    ) -> None:
        """Stream one explicitly selected JSON string without returning it."""

        self._require_open()
        selected = self._select_json_string(key_path)
        encoded = bytearray(selected.encode("utf-8"))
        try:
            _write_bytes(destination, encoded)
        finally:
            encoded[:] = b"\x00" * len(encoded)

    def write_json_string_literal_to(
        self,
        destination: BinaryIO,
        key_path: tuple[str, ...],
    ) -> None:
        """Stream one selected string as an escaped JSON literal."""

        self._require_open()
        selected = self._select_json_string(key_path)
        encoded = bytearray(json.dumps(selected, ensure_ascii=True).encode("ascii"))
        try:
            _write_bytes(destination, encoded)
        finally:
            encoded[:] = b"\x00" * len(encoded)

    def contains_sensitive_value(self, output: bytes) -> bool:
        """Return only whether provider output contains credential-derived material."""

        self._require_open()
        if not isinstance(output, bytes):
            raise TypeError("output must be bytes")
        return any(bytes(value) in output for value in self._sensitive_values)

    def close(self) -> None:
        if self._closed:
            return
        for value in self._sensitive_values:
            value[:] = b"\x00" * len(value)
        self._sensitive_values.clear()
        self._content[:] = b"\x00" * len(self._content)
        self._closed = True

    def _require_open(self) -> None:
        if self._closed:
            raise RuntimeError("credential material is closed")

    def _select_json_string(self, key_path: tuple[str, ...]) -> str:
        if not key_path or any(not isinstance(key, str) or not key for key in key_path):
            raise ValueError("key_path must contain non-empty JSON object keys")
        selected: object
        try:
            selected = json.loads(self._content)
            for key in key_path:
                if not isinstance(selected, dict):
                    raise KeyError
                selected = selected[key]
            if not isinstance(selected, str) or not selected:
                raise KeyError
        except (KeyError, UnicodeDecodeError, json.JSONDecodeError):
            raise CredentialSourceRejected("credential source rejected") from None
        return selected


def _write_bytes(destination: BinaryIO, content: bytearray) -> None:
    remaining = memoryview(content)
    while remaining:
        written = destination.write(remaining)
        if not isinstance(written, int) or written <= 0:
            raise RuntimeError("credential destination rejected streamed bytes")
        remaining = remaining[written:]


def _extract_sensitive_values(content: bytearray) -> list[bytearray]:
    try:
        parsed = json.loads(content)
    except (UnicodeDecodeError, json.JSONDecodeError):
        stripped = bytes(content).strip()
        return [bytearray(stripped)] if len(stripped) >= 16 else []

    values: list[bytearray] = []

    def visit(value: object) -> None:
        if isinstance(value, str):
            encoded = value.encode("utf-8")
            if len(encoded) >= 16:
                values.append(bytearray(encoded))
            return
        if isinstance(value, list):
            for item in value:
                visit(item)
            return
        if isinstance(value, dict):
            for item in value.values():
                visit(item)

    visit(parsed)
    return values


def _expand_sensitive_encodings(values: list[bytearray]) -> list[bytearray]:
    encodings: list[bytearray] = []
    seen: set[bytes] = set()
    for value in values:
        raw = bytes(value)
        candidates = (
            raw,
            quote_from_bytes(raw, safe="").encode("ascii"),
            b64encode(raw),
            b64encode(raw).rstrip(b"="),
            urlsafe_b64encode(raw),
            urlsafe_b64encode(raw).rstrip(b"="),
            raw.hex().encode("ascii"),
            raw.hex().upper().encode("ascii"),
        )
        for candidate in candidates:
            if candidate and candidate not in seen:
                seen.add(candidate)
                encodings.append(bytearray(candidate))
    return encodings


def _open_private_source(path: Path, maximum_bytes: int) -> tuple[int, _SourceIdentity, bytearray]:
    flags = (
        os.O_RDONLY
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )
    try:
        descriptor = os.open(path, flags)
    except OSError:
        raise CredentialSourceRejected("credential source rejected") from None

    content = bytearray()
    try:
        source_stat = os.fstat(descriptor)
        source_identity = _SourceIdentity.from_stat(source_stat)
        if (
            not stat.S_ISREG(source_stat.st_mode)
            or source_stat.st_uid != os.getuid()
            or source_identity.mode & 0o077
            or source_identity.size <= 0
            or source_identity.size > maximum_bytes
        ):
            raise CredentialSourceRejected("credential source rejected")
        while len(content) <= maximum_bytes:
            chunk = os.read(descriptor, min(65536, maximum_bytes + 1 - len(content)))
            if not chunk:
                break
            content.extend(chunk)
        if not content or len(content) > maximum_bytes or len(content) != source_identity.size:
            raise CredentialSourceRejected("credential source rejected")
        if _SourceIdentity.from_stat(os.fstat(descriptor)) != source_identity:
            raise CredentialSourceRejected("credential source rejected")
        return descriptor, source_identity, content
    except BaseException:
        content[:] = b"\x00" * len(content)
        os.close(descriptor)
        raise


def _verify_source_unchanged(
    path: Path,
    baseline: _SourceIdentity,
    key: bytearray,
    expected_mac: bytes,
    maximum_bytes: int,
) -> None:
    descriptor: int | None = None
    content = bytearray()
    try:
        descriptor, current, content = _open_private_source(path, maximum_bytes)
        current_mac = hmac.new(bytes(key), content, hashlib.sha256).digest()
        if current != baseline or not hmac.compare_digest(current_mac, expected_mac):
            raise CredentialSourceChanged("credential source changed")
    except CredentialSourceChanged:
        raise
    except BaseException:
        raise CredentialSourceChanged("credential source changed") from None
    finally:
        if descriptor is not None:
            os.close(descriptor)
        content[:] = b"\x00" * len(content)


@contextmanager
def open_credential_material(
    source_path: Path,
    *,
    maximum_bytes: int = 256 * 1024,
) -> Iterator[CredentialMaterial]:
    """Open one allowlisted source and prove it remains unchanged through use."""

    if (
        isinstance(maximum_bytes, bool)
        or not isinstance(maximum_bytes, int)
        or maximum_bytes <= 0
    ):
        raise ValueError("maximum_bytes must be a positive integer")
    path = Path(source_path)
    descriptor, identity, content = _open_private_source(path, maximum_bytes)
    key = bytearray()
    material: CredentialMaterial | None = None
    try:
        key.extend(os.urandom(32))
        expected_mac = hmac.new(bytes(key), content, hashlib.sha256).digest()
        try:
            material = CredentialMaterial(content)
        except Exception:
            raise CredentialSourceRejected("credential source rejected") from None
        try:
            yield material
        finally:
            _verify_source_unchanged(
                path,
                identity,
                key,
                expected_mac,
                maximum_bytes,
            )
    finally:
        if material is not None:
            material.close()
        else:
            content[:] = b"\x00" * len(content)
        key[:] = b"\x00" * len(key)
        os.close(descriptor)
