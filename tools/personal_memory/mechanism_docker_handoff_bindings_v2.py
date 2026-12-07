"""Describe the candidate checker route without changing host client instructions."""

from .mechanism_docker_handoff_bindings_v1 import (
    DockerHandoffBindings as _DockerHandoffBindings,
    DockerHandoffTempSession,
)
from .mechanism_environment_bindings import operational_instructions


_EQUIPMENT = "\n\nCommon execution equipment:\n"
_TASK = "\n\nPublic task:\n"
_OLD_LAST = ("These environment and recording instructions apply identically with and without "
             "memory and under both verification protocols.")


def render_runtime_equipment(prompt, environment, public_runtime):
    """Replace the one exact host-only equipment block for prepare and execution."""
    prefix, boundary, public_task = prompt.partition(_TASK)
    legacy = operational_instructions(environment)
    old_block = _EQUIPMENT + legacy
    if not boundary or not prefix.endswith(old_block) or prefix.count(old_block) != 1:
        raise ValueError("the inherited common equipment framing changed")
    host_python = environment["python_path"]
    old_first = ("A configured Python environment is available for real repository checks. "
                 f"Use the absolute interpreter {host_python}; NumPy, pandas and pytest are available. ")
    if not legacy.startswith(old_first) or not legacy.endswith(_OLD_LAST):
        raise ValueError("the inherited common equipment text changed")
    common_safety = legacy[len(old_first):-len(_OLD_LAST)]
    new_first = (
        f"Use the configured host interpreter {host_python} for the local recorder client, "
        "handoff client, and direct shell work. The recorder runs registered checks in the pinned "
        f"local Docker image {public_runtime.image_content_id} ({public_runtime.platform}), using "
        f"{public_runtime.interpreter} (Python {public_runtime.python_version}). "
    )
    new_last = "Candidate runs with and without a historical card share this registered-check runtime."
    return prefix[:-len(legacy)] + new_first + common_safety + new_last + boundary + public_task


class DockerHandoffBindings(_DockerHandoffBindings):
    """Render the exact inherited role prompt with accurate candidate equipment."""

    def role_prompt(self, task, role, memory):
        original = super().role_prompt(task, role, memory)
        return render_runtime_equipment(original, self.environment, self.public_runtime)
