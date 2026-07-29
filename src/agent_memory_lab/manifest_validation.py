"""Shared typed parsing for YAML benchmark manifests."""

from __future__ import annotations

import re
from enum import Enum
from pathlib import Path, PurePosixPath
from typing import Any, NoReturn, TypeVar

import yaml

EnumValue = TypeVar("EnumValue", bound=Enum)
IDENTIFIER_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*\Z")


class ManifestReader:
    """Turn untyped YAML values into validated primitives for typed loaders."""

    def __init__(self, error_type: type[ValueError]) -> None:
        self._error_type = error_type

    def load_mapping(self, path: Path) -> dict[str, Any]:
        if not path.is_file():
            self._raise(f"missing manifest: {path}")
        return self.load_mapping_bytes(path.read_bytes(), name=str(path))

    def load_mapping_bytes(self, encoded: bytes, *, name: str) -> dict[str, Any]:
        """Parse one already-read byte snapshot so callers can bind those exact bytes."""

        if type(encoded) is not bytes:
            self._raise(f"{name} must be supplied as exact bytes")
        try:
            decoded = encoded.decode("utf-8")
            value = yaml.safe_load(decoded)
        except (UnicodeDecodeError, yaml.YAMLError) as error:
            raise self._error_type(f"invalid YAML in {name}") from error
        return self.mapping(value, name)

    def mapping(self, value: Any, name: str) -> dict[str, Any]:
        if not isinstance(value, dict) or not all(isinstance(key, str) for key in value):
            self._raise(f"{name} must be a string-keyed mapping")
        return value

    def required_mapping(self, mapping: dict[str, Any], key: str) -> dict[str, Any]:
        return self.mapping(mapping.get(key), key)

    def required_string(self, mapping: dict[str, Any], key: str) -> str:
        value = mapping.get(key)
        if not isinstance(value, str) or not value.strip():
            self._raise(f"{key} must be a non-empty string")
        return value

    def required_identifier(self, mapping: dict[str, Any], key: str) -> str:
        value = self.required_string(mapping, key)
        if IDENTIFIER_PATTERN.fullmatch(value) is None:
            self._raise(f"{key} must contain only letters, digits, dot, underscore, or hyphen")
        return value

    def required_list(self, mapping: dict[str, Any], key: str) -> list[Any]:
        value = mapping.get(key)
        if not isinstance(value, list):
            self._raise(f"{key} must be a list")
        return value

    def required_positive_int(self, mapping: dict[str, Any], key: str) -> int:
        value = mapping.get(key)
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            self._raise(f"{key} must be a positive integer")
        return value

    def required_schema_version(self, mapping: dict[str, Any]) -> int:
        version = self.required_positive_int(mapping, "schema_version")
        if version != 1:
            self._raise(f"unsupported schema_version: {version}")
        return version

    def required_sha256(self, mapping: dict[str, Any], key: str) -> str:
        value = self.required_string(mapping, key)
        if len(value) != 64 or any(character not in "0123456789abcdef" for character in value):
            self._raise(f"{key} must be a lowercase SHA-256 hex digest")
        return value

    def relative_path(self, value: str, name: str) -> PurePosixPath:
        path = PurePosixPath(value)
        if path.is_absolute() or ".." in path.parts or "." in path.parts:
            self._raise(f"{name} must be a normalized relative path")
        return path

    def absolute_sandbox_path(self, value: str, name: str) -> PurePosixPath:
        path = PurePosixPath(value)
        if not path.is_absolute() or ".." in path.parts:
            self._raise(f"{name} must be a normalized absolute path")
        return path

    def enum_value(self, enum_type: type[EnumValue], value: str, name: str) -> EnumValue:
        try:
            return enum_type(value)
        except ValueError as error:
            allowed = ", ".join(str(member.value) for member in enum_type)
            raise self._error_type(f"{name} must be one of: {allowed}") from error

    def _raise(self, message: str) -> NoReturn:
        raise self._error_type(message)
