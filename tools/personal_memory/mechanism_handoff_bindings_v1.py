"""Candidate-only public-definition handoff at the existing temp-session seam."""

from pathlib import Path
from typing import Callable

from .mechanism_protocol_bindings import _bound
from .mechanism_pytest_temp_bindings_v2 import PytestTempBindings, TempIsolationSession
from .validation_handoff_v1 import (
    HandoffCoordinator,
    HandoffScope,
    HandoffValidationMixin,
    PublicWitnessDefinition,
)


class HandoffTempSession(HandoffValidationMixin, TempIsolationSession):
    """Keep original temp equipment and validation; add scoped public handoff."""


class HandoffBindings(PytestTempBindings):
    """Opt-in binding; the epoch dispatcher keeps incumbents on the old class.

    Operational instructions belong in the prospectively frozen protocol text,
    delivered by the inherited renderer. This binding adds no dynamic prompt.
    """

    def __init__(self, *args, handoff_scope: HandoffScope,
                 handoff_allows: Callable[[PublicWitnessDefinition], bool], **kwargs):
        if type(handoff_scope) is not HandoffScope or not callable(handoff_allows):
            raise ValueError("a typed host handoff scope and egress policy are required")
        super().__init__(*args, **kwargs)
        self.handoff_scope = handoff_scope
        self._handoff_allows = handoff_allows
        self._handoff = None
        self._handoff_finished = False

    def _coordinator_for(self, workspace, role):
        if self._handoff_finished or role not in ("implementation", "review"):
            raise ValueError("handoff roles cannot be resumed or reordered")
        workspace = Path(workspace).resolve(strict=True)
        if role == "implementation":
            if self._handoff is not None:
                raise ValueError("handoff implementation was already registered")

            def allows(definition):
                return (type(definition) is PublicWitnessDefinition
                        and definition.scope == self.handoff_scope
                        and self._handoff_allows(definition) is True)

            self._handoff = HandoffCoordinator(self.handoff_scope, workspace, allows=allows)
        elif self._handoff is None or self._handoff.workspace != workspace:
            raise ValueError("review requires its own implementation workspace lifetime")
        return self._handoff

    def close_handoff(self):
        """Close owned host state, including an implementation-only stopped arm."""
        if self._handoff is not None:
            self._handoff.close()
        self._handoff_finished = True

    def run_role(self, provider, workspace, public_task_text, role, memory_text, seconds):
        try:
            handoff = self._coordinator_for(workspace, role)

            def session_constructor(*args, **kwargs):
                return HandoffTempSession(*args, handoff=handoff, **kwargs)

            run = _bound(PytestTempBindings.run_role, TempIsolationSession=session_constructor)
            return run(self, provider, workspace, public_task_text, role, memory_text, seconds)
        except BaseException:
            self.close_handoff()
            raise
        finally:
            if role == "review":
                self.close_handoff()

    def arm(self, *args, **kwargs):
        try:
            return super().arm(*args, **kwargs)
        finally:
            self.close_handoff()
