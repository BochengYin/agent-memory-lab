"""Agent-specific rendering seam for provider-neutral setup contributions."""

from __future__ import annotations

from abc import ABC, abstractmethod

from agent_memory_lab.models.agent_setup import (
    AgentHookBundle,
    AgentInstructions,
    RenderedAgentHookBundle,
    RenderedAgentInstructions,
    RenderedSkillBundle,
    SkillBundle,
)


class AgentSetupRenderError(ValueError):
    """A provider cannot render a declaration without changing its semantics."""


class AgentSetupRenderer(ABC):
    """Render setup declarations without I/O, credentials, or provider execution."""

    @abstractmethod
    def render_instructions(
        self,
        contribution: AgentInstructions,
    ) -> RenderedAgentInstructions:
        """Resolve one managed instruction block to the provider project source."""

    @abstractmethod
    def render_skill_bundle(
        self,
        contribution: SkillBundle,
    ) -> RenderedSkillBundle:
        """Resolve package-owned skills below the provider's project skill root."""

    @abstractmethod
    def render_hook_bundle(
        self,
        contribution: AgentHookBundle,
    ) -> RenderedAgentHookBundle:
        """Resolve every hook exactly or fail before setup side effects begin."""
