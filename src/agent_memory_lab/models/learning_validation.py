"""Shared primitive validation for evaluation-driven learning models."""

from __future__ import annotations


def require_lowercase_sha256(name: str, value: object) -> str:
    """Return one exact lowercase SHA-256 digest or raise a stable error."""

    if (
        type(value) is not str
        or len(value) != 64
        or any(character not in "0123456789abcdef" for character in value)
    ):
        raise ValueError(f"{name} must be a lowercase SHA-256 digest")
    return value


def require_positive_integer(name: str, value: object) -> int:
    """Return one exact positive integer or raise a stable error."""

    if type(value) is not int or value <= 0:
        raise ValueError(f"{name} must be a positive integer")
    return value
