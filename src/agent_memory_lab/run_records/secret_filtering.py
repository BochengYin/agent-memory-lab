"""Fail-closed secret filtering for immutable RunRecord envelopes."""

from __future__ import annotations

import codecs
import hashlib
import re
import secrets
import threading
from dataclasses import is_dataclass, replace
from datetime import datetime
from enum import Enum
from pathlib import PurePath
from typing import Protocol, cast

from agent_memory_lab.models.run_record_canonical import persisted_dataclass_fields
from agent_memory_lab.models.run_records import RunRecordEnvelope

RUN_RECORD_SECRET_REDACTION_MARKER = "[REDACTED_SECRET]"
_MAXIMUM_OWNED_SECRET_BYTES = 16 * 1024


class RunRecordSecretFilter(Protocol):
    """Inspect one text value and return a safe value or raise on inspection failure."""

    def filter_text(self, text: str) -> str:
        """Return inspected text with every secret known to this filter removed."""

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

    def filter_text(self, text: str) -> str:
        if type(text) is not str:
            raise TypeError("text must be a string")
        if self._pattern is None:
            return text
        return self._pattern.sub(RUN_RECORD_SECRET_REDACTION_MARKER, text)


class RejectingExactValueRunRecordSecretFilter:
    """Reject records containing any exact value registered by runtime infrastructure.

    Registration is append-only so a credential or gateway identity remains protected
    after rotation. Values are retained only as keyed fingerprints, so the filter does
    not extend the lifetime of materialized credential text. Formal runtime infrastructure
    must register a value before it can become observable to agent or record-producing code.
    """

    def __init__(self, secret_values: tuple[str, ...] = ()) -> None:
        self._lock = threading.Lock()
        self._fingerprint_key = secrets.token_bytes(32)
        self._fingerprints_by_character_length: tuple[tuple[int, frozenset[bytes]], ...] = ()
        self.register_secret_values(secret_values)

    def register_secret_values(self, secret_values: tuple[str, ...]) -> None:
        """Add materialized credentials and gateway identities without replacing history."""

        _require_secret_values(secret_values)
        with self._lock:
            fingerprints = {
                character_length: set(values)
                for character_length, values in self._fingerprints_by_character_length
            }
            for secret_value in secret_values:
                fingerprints.setdefault(len(secret_value), set()).add(
                    self._fingerprint(secret_value)
                )
            self._fingerprints_by_character_length = tuple(
                (character_length, frozenset(values))
                for character_length, values in sorted(fingerprints.items(), reverse=True)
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
            for secret_value, character_length in validated_values:
                fingerprints.setdefault(character_length, set()).add(
                    hashlib.blake2b(
                        secret_value,
                        key=self._fingerprint_key,
                        digest_size=32,
                    ).digest()
                )
            self._fingerprints_by_character_length = tuple(
                (character_length, frozenset(values))
                for character_length, values in sorted(fingerprints.items(), reverse=True)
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

    def _fingerprint(self, value: str) -> bytes:
        return hashlib.blake2b(
            value.encode("utf-8"),
            key=self._fingerprint_key,
            digest_size=32,
        ).digest()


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
