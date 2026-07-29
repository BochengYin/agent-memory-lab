"""Fail-closed secret filtering for immutable RunRecord envelopes."""

from __future__ import annotations

import codecs
import hashlib
import re
import secrets
import threading
from contextlib import AbstractContextManager, nullcontext
from dataclasses import is_dataclass, replace
from datetime import datetime
from enum import Enum
from pathlib import PurePath
from typing import Protocol, cast

from agent_memory_lab.models.run_record_canonical import persisted_dataclass_fields
from agent_memory_lab.models.run_records import RunRecordEnvelope

RUN_RECORD_SECRET_REDACTION_MARKER = "[REDACTED_SECRET]"
_MAXIMUM_OWNED_SECRET_BYTES = 16 * 1024
_ROLLING_HASH_MODULUS = 1 << 64
_ROLLING_HASH_MASK = _ROLLING_HASH_MODULUS - 1


class RunRecordSecretFilter(Protocol):
    """Inspect one text value and return a safe value or raise on inspection failure."""

    def filter_text(self, text: str) -> str:
        """Return inspected text with every secret known to this filter removed."""

        ...

    def reject_bytes(self, content: bytes) -> None:
        """Reject candidate bytes containing registered secret material."""

        ...

    def reject_bytes_since(self, content: bytes, *, after_generation: int) -> int:
        """Reject secrets added after a prior completed candidate scan."""

        ...

    def candidate_evidence_seal(self) -> AbstractContextManager[None]:
        """Prevent registry generations from changing during one artifact seal."""

        ...


class ExactValueRunRecordSecretFilter:
    """Redact configured exact secret values wherever they occur in RunRecord text."""

    def __init__(self, secret_values: tuple[str, ...]) -> None:
        if type(secret_values) is not tuple or any(
            type(secret) is not str or not secret for secret in secret_values
        ):
            raise ValueError("secret_values must be a tuple of non-empty strings")
        ordered_values = sorted(set(secret_values), key=lambda value: (-len(value), value))
        self._pattern = (
            re.compile("|".join(re.escape(value) for value in ordered_values))
            if ordered_values
            else None
        )
        self._byte_values = tuple(value.encode("utf-8") for value in ordered_values)
        self._candidate_secret_generation = 1 if self._byte_values else 0

    def filter_text(self, text: str) -> str:
        if type(text) is not str:
            raise TypeError("text must be a string")
        if self._pattern is None:
            return text
        return self._pattern.sub(RUN_RECORD_SECRET_REDACTION_MARKER, text)

    def reject_bytes(self, content: bytes) -> None:
        if type(content) is not bytes:
            raise TypeError("content must be bytes")
        if any(secret in content for secret in self._byte_values):
            raise RuntimeError("candidate artifact contains configured secret material")

    def reject_bytes_since(self, content: bytes, *, after_generation: int) -> int:
        if (
            isinstance(after_generation, bool)
            or not isinstance(after_generation, int)
            or not 0 <= after_generation <= self._candidate_secret_generation
        ):
            raise ValueError("after_generation must identify a completed secret scan")
        if after_generation < self._candidate_secret_generation:
            self.reject_bytes(content)
        return self._candidate_secret_generation

    def candidate_evidence_seal(self) -> AbstractContextManager[None]:
        return nullcontext()


class RejectingExactValueRunRecordSecretFilter:
    """Reject records containing any exact value registered by runtime infrastructure.

    Registration is append-only so a credential or gateway identity remains protected
    after rotation. Values are retained only as keyed fingerprints, so the filter does
    not extend the lifetime of materialized credential text. Formal runtime infrastructure
    must register a value before it can become observable to agent or record-producing code.
    """

    def __init__(self, secret_values: tuple[str, ...] = ()) -> None:
        self._lock = threading.RLock()
        self._fingerprint_key = secrets.token_bytes(32)
        self._rolling_base = (
            int.from_bytes(
                hashlib.blake2b(
                    b"candidate-evidence-rolling-base",
                    key=self._fingerprint_key,
                    digest_size=8,
                ).digest(),
                "big",
            )
            | 0x101
        ) & _ROLLING_HASH_MASK
        self._fingerprints_by_character_length: tuple[tuple[int, frozenset[bytes]], ...] = ()
        self._fingerprints_by_byte_length: tuple[tuple[int, frozenset[bytes]], ...] = ()
        self._rolling_fingerprints_by_byte_length: tuple[tuple[int, frozenset[int]], ...] = ()
        self._candidate_secret_generation = 0
        self._byte_fingerprint_batches: tuple[
            tuple[
                int,
                tuple[tuple[int, frozenset[bytes]], ...],
                tuple[tuple[int, frozenset[int]], ...],
            ],
            ...,
        ] = ()
        self.register_secret_values(secret_values)

    def register_secret_values(self, secret_values: tuple[str, ...]) -> None:
        """Add materialized credentials and gateway identities without replacing history."""

        _require_secret_values(secret_values)
        with self._lock:
            fingerprints = {
                character_length: set(values)
                for character_length, values in self._fingerprints_by_character_length
            }
            byte_fingerprints = {
                byte_length: set(values)
                for byte_length, values in self._fingerprints_by_byte_length
            }
            rolling_fingerprints = {
                byte_length: set(values)
                for byte_length, values in self._rolling_fingerprints_by_byte_length
            }
            batch_byte_fingerprints: dict[int, set[bytes]] = {}
            batch_rolling_fingerprints: dict[int, set[int]] = {}
            for secret_value in secret_values:
                fingerprints.setdefault(len(secret_value), set()).add(
                    self._fingerprint(secret_value)
                )
                encoded = secret_value.encode("utf-8")
                byte_fingerprints.setdefault(len(encoded), set()).add(
                    self._fingerprint_bytes(encoded)
                )
                rolling_fingerprints.setdefault(len(encoded), set()).add(
                    self._rolling_hash(encoded)
                )
                batch_byte_fingerprints.setdefault(len(encoded), set()).add(
                    self._fingerprint_bytes(encoded)
                )
                batch_rolling_fingerprints.setdefault(len(encoded), set()).add(
                    self._rolling_hash(encoded)
                )
            self._fingerprints_by_character_length = tuple(
                (character_length, frozenset(values))
                for character_length, values in sorted(fingerprints.items(), reverse=True)
            )
            self._fingerprints_by_byte_length = tuple(
                (byte_length, frozenset(values))
                for byte_length, values in sorted(byte_fingerprints.items(), reverse=True)
            )
            self._rolling_fingerprints_by_byte_length = tuple(
                (byte_length, frozenset(values))
                for byte_length, values in sorted(rolling_fingerprints.items(), reverse=True)
            )
            if batch_byte_fingerprints:
                self._candidate_secret_generation += 1
                self._byte_fingerprint_batches += (
                    (
                        self._candidate_secret_generation,
                        tuple(
                            (byte_length, frozenset(values))
                            for byte_length, values in sorted(
                                batch_byte_fingerprints.items(), reverse=True
                            )
                        ),
                        tuple(
                            (byte_length, frozenset(values))
                            for byte_length, values in sorted(
                                batch_rolling_fingerprints.items(), reverse=True
                            )
                        ),
                    ),
                )

    def register_owned_secret_values(
        self,
        secret_values: tuple[memoryview, ...],
    ) -> None:
        """Fingerprint strict UTF-8 owners without retaining decoded secret strings."""

        if (
            type(secret_values) is not tuple
            or not secret_values
            or any(
                type(value) is not memoryview
                or not value.readonly
                or value.ndim != 1
                or value.itemsize != 1
                or value.format != "B"
                or not value.c_contiguous
                or value.nbytes <= 0
                or value.nbytes > _MAXIMUM_OWNED_SECRET_BYTES
                or 0 in value
                for value in secret_values
            )
        ):
            raise ValueError("owned secret values must be non-empty bounded read-only UTF-8 views")
        validated_values: list[tuple[memoryview, int]] = []
        try:
            for value in secret_values:
                decoded, consumed = codecs.getdecoder("utf-8")(value, "strict")
                if consumed != value.nbytes or not decoded:
                    raise ValueError
                validated_values.append((value, len(decoded)))
                del decoded
        except (TypeError, UnicodeError, ValueError):
            raise ValueError(
                "owned secret values must be non-empty bounded read-only UTF-8 views"
            ) from None
        with self._lock:
            fingerprints = {
                character_length: set(values)
                for character_length, values in self._fingerprints_by_character_length
            }
            byte_fingerprints = {
                byte_length: set(values)
                for byte_length, values in self._fingerprints_by_byte_length
            }
            rolling_fingerprints = {
                byte_length: set(values)
                for byte_length, values in self._rolling_fingerprints_by_byte_length
            }
            batch_byte_fingerprints: dict[int, set[bytes]] = {}
            batch_rolling_fingerprints: dict[int, set[int]] = {}
            for secret_value, character_length in validated_values:
                fingerprints.setdefault(character_length, set()).add(
                    hashlib.blake2b(
                        secret_value,
                        key=self._fingerprint_key,
                        digest_size=32,
                    ).digest()
                )
                byte_fingerprints.setdefault(secret_value.nbytes, set()).add(
                    self._fingerprint_bytes(secret_value)
                )
                rolling_fingerprints.setdefault(secret_value.nbytes, set()).add(
                    self._rolling_hash(secret_value)
                )
                batch_byte_fingerprints.setdefault(secret_value.nbytes, set()).add(
                    self._fingerprint_bytes(secret_value)
                )
                batch_rolling_fingerprints.setdefault(secret_value.nbytes, set()).add(
                    self._rolling_hash(secret_value)
                )
            self._fingerprints_by_character_length = tuple(
                (character_length, frozenset(values))
                for character_length, values in sorted(fingerprints.items(), reverse=True)
            )
            self._fingerprints_by_byte_length = tuple(
                (byte_length, frozenset(values))
                for byte_length, values in sorted(byte_fingerprints.items(), reverse=True)
            )
            self._rolling_fingerprints_by_byte_length = tuple(
                (byte_length, frozenset(values))
                for byte_length, values in sorted(rolling_fingerprints.items(), reverse=True)
            )
            self._candidate_secret_generation += 1
            self._byte_fingerprint_batches += (
                (
                    self._candidate_secret_generation,
                    tuple(
                        (byte_length, frozenset(values))
                        for byte_length, values in sorted(
                            batch_byte_fingerprints.items(), reverse=True
                        )
                    ),
                    tuple(
                        (byte_length, frozenset(values))
                        for byte_length, values in sorted(
                            batch_rolling_fingerprints.items(), reverse=True
                        )
                    ),
                ),
            )

    def credential_secret_registry_capability(self):
        """Issue the only capability accepted by credential registration."""

        from agent_memory_lab.authentication import OwnedSecretRegistryCapability

        return OwnedSecretRegistryCapability._issued_by_run_record_registry(
            self.register_owned_secret_values
        )

    def filter_text(self, text: str) -> str:
        if type(text) is not str:
            raise TypeError("text must be a string")
        with self._lock:
            fingerprints_by_character_length = self._fingerprints_by_character_length
        for character_length, fingerprints in fingerprints_by_character_length:
            if character_length > len(text):
                continue
            for start in range(len(text) - character_length + 1):
                candidate = text[start : start + character_length]
                if self._fingerprint(candidate) in fingerprints:
                    raise RuntimeError("run record contains registered secret material")
        return text

    def reject_bytes(self, content: bytes) -> None:
        self.reject_bytes_since(content, after_generation=0)

    def reject_bytes_since(self, content: bytes, *, after_generation: int) -> int:
        if type(content) is not bytes:
            raise TypeError("content must be bytes")
        with self._lock:
            current_generation = self._candidate_secret_generation
            if (
                isinstance(after_generation, bool)
                or not isinstance(after_generation, int)
                or not 0 <= after_generation <= current_generation
            ):
                raise ValueError("after_generation must identify a completed secret scan")
            if after_generation == 0:
                keyed_batch = self._fingerprints_by_byte_length
                rolling_batch = self._rolling_fingerprints_by_byte_length
            else:
                batches = tuple(
                    batch
                    for batch in self._byte_fingerprint_batches
                    if batch[0] > after_generation
                )
                keyed_by_length: dict[int, set[bytes]] = {}
                rolling_by_length: dict[int, set[int]] = {}
                for _, keyed_fingerprints, rolling_fingerprints in batches:
                    for byte_length, fingerprints in keyed_fingerprints:
                        keyed_by_length.setdefault(byte_length, set()).update(fingerprints)
                    for byte_length, fingerprints in rolling_fingerprints:
                        rolling_by_length.setdefault(byte_length, set()).update(fingerprints)
                keyed_batch = tuple(
                    (byte_length, frozenset(fingerprints))
                    for byte_length, fingerprints in sorted(
                        keyed_by_length.items(), reverse=True
                    )
                )
                rolling_batch = tuple(
                    (byte_length, frozenset(fingerprints))
                    for byte_length, fingerprints in sorted(
                        rolling_by_length.items(), reverse=True
                    )
                )
        if keyed_batch:
            self._reject_bytes_batch(content, keyed_batch, rolling_batch)
        with self._lock:
            if self._candidate_secret_generation != current_generation:
                return self.reject_bytes_since(
                    content,
                    after_generation=current_generation,
                )
            return current_generation

    def candidate_evidence_seal(self) -> AbstractContextManager[None]:
        return self._lock

    def _reject_bytes_batch(
        self,
        content: bytes,
        fingerprints_by_byte_length: tuple[tuple[int, frozenset[bytes]], ...],
        rolling_fingerprints_by_byte_length: tuple[tuple[int, frozenset[int]], ...],
    ) -> None:
        keyed_fingerprints = dict(fingerprints_by_byte_length)
        view = memoryview(content)
        for byte_length, rolling_fingerprints in rolling_fingerprints_by_byte_length:
            if byte_length > len(view):
                continue
            rolling = self._rolling_hash(view[:byte_length])
            if (
                rolling in rolling_fingerprints
                and self._fingerprint_bytes(view[:byte_length]) in keyed_fingerprints[byte_length]
            ):
                raise RuntimeError("candidate artifact contains registered secret material")
            leading_factor = pow(
                self._rolling_base,
                byte_length - 1,
                _ROLLING_HASH_MODULUS,
            )
            for start in range(1, len(view) - byte_length + 1):
                rolling = (
                    (rolling - (view[start - 1] + 1) * leading_factor) * self._rolling_base
                    + view[start + byte_length - 1]
                    + 1
                ) & _ROLLING_HASH_MASK
                if (
                    rolling in rolling_fingerprints
                    and self._fingerprint_bytes(view[start : start + byte_length])
                    in keyed_fingerprints[byte_length]
                ):
                    raise RuntimeError("candidate artifact contains registered secret material")

    def _fingerprint(self, value: str) -> bytes:
        return hashlib.blake2b(
            value.encode("utf-8"),
            key=self._fingerprint_key,
            digest_size=32,
        ).digest()

    def _fingerprint_bytes(self, value: bytes | memoryview) -> bytes:
        return hashlib.blake2b(
            value,
            key=self._fingerprint_key,
            digest_size=32,
        ).digest()

    def _rolling_hash(self, value: bytes | memoryview) -> int:
        result = 0
        for byte in value:
            result = (result * self._rolling_base + byte + 1) & _ROLLING_HASH_MASK
        return result


def _require_secret_values(secret_values: tuple[str, ...]) -> None:
    if type(secret_values) is not tuple or any(
        type(secret) is not str or not secret for secret in secret_values
    ):
        raise ValueError("secret_values must be a tuple of non-empty strings")


def filter_run_record_envelope(
    envelope: RunRecordEnvelope,
    secret_filter: RunRecordSecretFilter,
) -> RunRecordEnvelope:
    """Inspect and redact every text leaf while preserving the canonical typed graph."""

    if type(envelope) is not RunRecordEnvelope:
        raise TypeError("envelope must be a RunRecordEnvelope")
    filtered = _filter_value(envelope, secret_filter)
    if type(filtered) is not RunRecordEnvelope:
        raise TypeError("secret filtering must preserve RunRecordEnvelope")
    return cast(RunRecordEnvelope, filtered)


def _filter_value(value: object, secret_filter: RunRecordSecretFilter) -> object:
    if type(value) is str:
        filtered = secret_filter.filter_text(value)
        if type(filtered) is not str:
            raise TypeError("RunRecordSecretFilter.filter_text must return a string")
        return value if filtered == value else filtered
    if value is None or type(value) in {bool, int, float, datetime}:
        return value
    if isinstance(value, Enum):
        return value
    if isinstance(value, PurePath):
        filtered_path = secret_filter.filter_text(str(value))
        if type(filtered_path) is not str:
            raise TypeError("RunRecordSecretFilter.filter_text must return a string")
        return value if filtered_path == str(value) else type(value)(filtered_path)
    if type(value) is tuple:
        filtered_items = tuple(_filter_value(item, secret_filter) for item in value)
        return (
            value
            if all(
                filtered is original
                for filtered, original in zip(filtered_items, value, strict=True)
            )
            else filtered_items
        )
    if type(value) is frozenset:
        original_items = tuple(value)
        filtered_items = tuple(_filter_value(item, secret_filter) for item in original_items)
        if all(
            filtered is original
            for filtered, original in zip(filtered_items, original_items, strict=True)
        ):
            return value
        return frozenset(filtered_items)
    if is_dataclass(value):
        replacements: dict[str, object] = {}
        for field in persisted_dataclass_fields(value):
            original = getattr(value, field.name)
            filtered = _filter_value(original, secret_filter)
            if filtered is original:
                continue
            if not field.init:
                raise TypeError(f"cannot redact derived RunRecord field {field.name!r}")
            replacements[field.name] = filtered
        return replace(value, **replacements) if replacements else value
    raise TypeError(f"unsupported RunRecord value type: {type(value).__name__}")
