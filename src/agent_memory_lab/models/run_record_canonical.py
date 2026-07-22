"""Canonical persistence rules for typed RunRecord payload graphs."""

from __future__ import annotations

from dataclasses import Field, dataclass, fields, is_dataclass

from agent_memory_lab.models.immutability import is_canonical_run_record_graph


def persisted_dataclass_fields(value: object) -> tuple[Field[object], ...]:
    """Exclude opaque capability tokens from the persisted evidence form."""

    return tuple(field for field in fields(value) if field.compare)


def is_canonical_persisted_record_graph(value: object) -> bool:
    """Accept canonical graphs whose only non-data members are capabilities."""

    try:
        projected = _project_persisted_graph(value, active=set(), projected={})
        return is_canonical_run_record_graph(projected)
    except Exception:
        return False


@dataclass(frozen=True)
class _PersistedDataclassProjection:
    """A field-name-independent view consumed by the canonical graph validator."""

    values: tuple[object, ...]


def _project_persisted_graph(
    value: object,
    *,
    active: set[int],
    projected: dict[int, _PersistedDataclassProjection],
) -> object:
    if type(value) is tuple:
        return tuple(
            _project_persisted_graph(item, active=active, projected=projected)
            for item in value
        )
    if type(value) is frozenset:
        return frozenset(
            _project_persisted_graph(item, active=active, projected=projected)
            for item in value
        )
    if not is_dataclass(value):
        return value
    parameters = getattr(type(value), "__dataclass_params__", None)
    if parameters is None or not parameters.frozen:
        return value
    identity = id(value)
    if identity in active:
        raise ValueError("persisted record graph cannot contain a dataclass cycle")
    if identity in projected:
        return projected[identity]
    active.add(identity)
    values = tuple(
        _project_persisted_graph(
            getattr(value, field.name),
            active=active,
            projected=projected,
        )
        for field in persisted_dataclass_fields(value)
    )
    active.remove(identity)
    post_init = getattr(value, "__post_init__", None)
    if post_init is not None:
        post_init()
    result = _PersistedDataclassProjection(values)
    projected[identity] = result
    return result
