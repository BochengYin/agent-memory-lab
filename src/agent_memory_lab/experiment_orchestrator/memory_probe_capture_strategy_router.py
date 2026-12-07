"""Finite additive routing; the original None/v3 capture paths stay intact."""
from __future__ import annotations

from agent_memory_lab.experiment_orchestrator import memory_probe_capture_strategy as v3
from agent_memory_lab.experiment_orchestrator import memory_probe_capture_strategy_bounded as v4


BOUNDED_CAPTURE_STRATEGY_ID = v4.CAPTURE_STRATEGY_ID
CAPTURE_STRATEGY_IDS = (v3.CAPTURE_STRATEGY_ID, BOUNDED_CAPTURE_STRATEGY_ID)


def validate_capture_strategy(value, *, capture_format) -> str | None:
    if type(value) is str and value == BOUNDED_CAPTURE_STRATEGY_ID:
        if type(capture_format) is not str or capture_format != "transferable-lesson-v2":
            raise ValueError("bounded-v4 strategy requires the existing default-v2 capture format")
        return value
    return v3.validate_capture_strategy(value, capture_format=capture_format)


def capture_strategy_descriptor(value) -> dict:
    if validate_capture_strategy(value, capture_format="transferable-lesson-v2") is None:
        raise ValueError("an explicit capture strategy is required for a descriptor")
    if value == BOUNDED_CAPTURE_STRATEGY_ID:
        return v4.capture_strategy_descriptor(value)
    return v3.capture_strategy_descriptor(value)


def capture_prompt_builder(value):
    if validate_capture_strategy(value, capture_format="transferable-lesson-v2") is None:
        raise ValueError("an explicit capture strategy is required for a prompt builder")
    if value == BOUNDED_CAPTURE_STRATEGY_ID:
        return v4.build_bounded_derived_laws_capture_prompt
    return v3.build_derived_laws_capture_prompt
