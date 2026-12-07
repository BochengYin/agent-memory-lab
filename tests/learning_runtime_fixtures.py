"""Test access to the optional digest-pinned local learning runtime."""

import pytest

from agent_memory_lab.cli.production_runtime import ProductionRuntimeGate, ProductionRuntimeGateError
from agent_memory_lab.experiment_orchestrator.learning_production_application import (
    load_frozen_learning_runtime,
)


def load_available_learning_runtime():
    try:
        return load_frozen_learning_runtime()
    except ProductionRuntimeGateError as error:
        if (
            error.gate is ProductionRuntimeGate.IMAGE_ADMISSION_FAILED
            and "digest-pinned image is not already local or Docker inspection failed"
            in str(error.__cause__)
        ):
            pytest.skip("requires the digest-pinned local learning runtime images")
        raise
