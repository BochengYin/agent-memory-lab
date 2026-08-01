from __future__ import annotations

import pytest

from agent_memory_lab.models.learning_validation import (
    require_lowercase_sha256,
    require_positive_integer,
)


class _IntegerSubclass(int):
    pass


def test_learning_validation_returns_exact_validated_primitives() -> None:
    digest = "a" * 64

    assert require_lowercase_sha256("digest", digest) is digest
    assert require_positive_integer("ordinal", 3) == 3


@pytest.mark.parametrize("value", [True, 0, -1, 1.0, "1", _IntegerSubclass(1)])
def test_learning_validation_requires_an_exact_positive_integer(value: object) -> None:
    with pytest.raises(ValueError, match="ordinal must be a positive integer"):
        require_positive_integer("ordinal", value)


@pytest.mark.parametrize(
    "value",
    ["a" * 63, "A" * 64, "g" * 64, b"a" * 64],
)
def test_learning_validation_requires_an_exact_lowercase_sha256(value: object) -> None:
    with pytest.raises(
        ValueError,
        match="digest must be a lowercase SHA-256 digest",
    ):
        require_lowercase_sha256("digest", value)
