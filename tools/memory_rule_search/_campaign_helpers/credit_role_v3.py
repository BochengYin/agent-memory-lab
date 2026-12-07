"""V3 observation-only adapter: preserve credit and all provider error counts.

The original function bytecode, prompt, command, environment, time budget and
owned process runner are reused. Only an invocation-local function namespace
binds an observer around that runner; no original module/global is patched.
The observer consumes this invocation's existing in-memory CLI events, never
historical raw streams, filesystem logs or credentials.
"""

from pathlib import Path
from types import FunctionType

from tools.memory_rule_search import repo_matrix_solvers as frozen


MODEL_SETTINGS = frozen.MODEL_SETTINGS
_OWNED_RUN = frozen._run
_SOURCE_PINS = {
    "repo_matrix_solvers.py": "a581768d383fb9924ddfc96a80de3e5fecdb0f5a03fbdd8e828b63a42473a469",
    "native_eval.py": "c6bfff29bd1369e7121186072f4aa1f7b059fb9c12dbd77880e75ebfc51a4367",
    "repo_eval.py": "27ae7e8ce36463faac4307c0a2a1007bfc66634cecee057c75829b8d1bf48c8c",
}
_CREDIT_MESSAGES = (
    "credit balance is too low", "insufficient credits", "insufficient credit balance",
    "you have run out of credits", "credit balance has been exhausted",
)


def _verify_sources():
    directory = Path(frozen.__file__).parent
    for name, expected in _SOURCE_PINS.items():
        if frozen._sha((directory / name).read_bytes()) != expected:
            raise ValueError("frozen native role dependency changed")


def _bound(function, **overrides):
    """Keep exact code/closure/defaults; override only explicit local callees."""
    namespace = {**function.__globals__, **overrides}
    return FunctionType(function.__code__, namespace, function.__name__,
                        function.__defaults__, function.__closure__)


def run_role(provider, workspace, public_task_text, role, memory_text, seconds):
    _verify_sources()
    observation = {}

    def observed_run(*arguments, **keywords):
        raw = _OWNED_RUN(*arguments, **keywords)
        events, valid = frozen._events(raw["stdout"])
        # Independent of operational timeout/cleanup precedence. Only the
        # frozen parser's CLI-owned error envelopes can confirm exhaustion.
        errors = frozen._terminal_errors(provider, events)
        matches = sum(
            type(message) is str and any(phrase in message.lower() for phrase in _CREDIT_MESSAGES)
            for _, message in errors
        )
        observation.update(credit_observation="confirmed" if matches else
                           "not_observed" if valid else "unknown",
                           credit_terminal_error_count=matches,
                           provider_error_envelope_count=len(errors))
        return raw

    invoke = _bound(frozen._invoke, _run=observed_run)
    role_driver = _bound(frozen.run_role, _invoke=invoke)
    terminal = role_driver(provider, workspace, public_task_text, role, memory_text, seconds)
    if not observation:
        raise ValueError("native role observer did not run")
    terminal.update(observation)
    terminal["local_stop"] = terminal["stop"]
    terminal["original_stop_cause"] = terminal["stop_cause"]
    if observation["credit_observation"] == "confirmed":
        terminal["stop_cause"] = "provider_credit_exhausted"
        terminal["completed"] = False
    _verify_sources()
    return terminal
