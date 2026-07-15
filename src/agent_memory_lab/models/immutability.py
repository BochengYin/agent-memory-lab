"""Shared validation for values retained as immutable protocol evidence."""

from __future__ import annotations

from dataclasses import fields, is_dataclass
from datetime import datetime
from enum import Enum
from math import isfinite
from pathlib import PurePath


def is_deeply_immutable(value: object) -> bool:
    """Return whether a finite frozen-dataclass graph has no mutable containers."""

    try:
        return _validate_graph(
            value,
            active=set(),
            validated=set(),
            allow_bytes=True,
            require_record_frozenset=False,
            revalidate_dataclasses=False,
        )
    except Exception:
        return False


def is_canonical_run_record_graph(value: object) -> bool:
    """Return whether immutable evidence is semantically valid canonical JSON data."""

    try:
        return _validate_graph(
            value,
            active=set(),
            validated=set(),
            allow_bytes=False,
            require_record_frozenset=True,
            revalidate_dataclasses=True,
        )
    except Exception:
        return False


def _validate_graph(
    value: object,
    *,
    active: set[int],
    validated: set[int],
    allow_bytes: bool,
    require_record_frozenset: bool,
    revalidate_dataclasses: bool,
) -> bool:
    if value is None or type(value) in {str, int, bool, datetime}:
        return True
    if type(value) is bytes:
        return allow_bytes
    if type(value) is float:
        return isfinite(value)

    if isinstance(value, PurePath):
        return True
    if isinstance(value, Enum):
        return _validate_graph(
            value.value,
            active=active,
            validated=validated,
            allow_bytes=allow_bytes,
            require_record_frozenset=require_record_frozenset,
            revalidate_dataclasses=revalidate_dataclasses,
        )
    if type(value) is tuple:
        return all(
            _validate_graph(
                item,
                active=active,
                validated=validated,
                allow_bytes=allow_bytes,
                require_record_frozenset=require_record_frozenset,
                revalidate_dataclasses=revalidate_dataclasses,
            )
            for item in value
        )
    if type(value) is frozenset:
        if require_record_frozenset and not _has_canonical_record_order(value):
            return False
        return all(
            _validate_graph(
                item,
                active=active,
                validated=validated,
                allow_bytes=allow_bytes,
                require_record_frozenset=require_record_frozenset,
                revalidate_dataclasses=revalidate_dataclasses,
            )
            for item in value
        )
    if not is_dataclass(value):
        return False
    parameters = getattr(type(value), "__dataclass_params__", None)
    if parameters is None or not parameters.frozen:
        return False
    identity = id(value)
    if identity in active:
        return False
    if identity in validated:
        return True
    active.add(identity)
    valid = all(
        _validate_graph(
            getattr(value, field.name),
            active=active,
            validated=validated,
            allow_bytes=allow_bytes,
            require_record_frozenset=require_record_frozenset,
            revalidate_dataclasses=revalidate_dataclasses,
        )
        for field in fields(value)
    )
    active.remove(identity)
    post_init = getattr(value, "__post_init__", None)
    if valid and revalidate_dataclasses and post_init is not None:
        post_init()
    if valid:
        validated.add(identity)
    return valid


def _has_canonical_record_order(values: frozenset[object]) -> bool:
    sortable_values: list[object] = []
    for value in values:
        sortable = _record_sortable_scalar(value)
        if sortable is _UNSORTABLE:
            return False
        sortable_values.append(sortable)
    try:
        sorted(sortable_values)
    except TypeError:
        return False
    return True


_UNSORTABLE = object()


def _record_sortable_scalar(value: object) -> object:
    if isinstance(value, Enum):
        return _record_sortable_scalar(value.value)
    if isinstance(value, PurePath):
        return str(value)
    if value is None or type(value) in {str, int, bool}:
        return value
    if type(value) is float and isfinite(value):
        return value
    return _UNSORTABLE
