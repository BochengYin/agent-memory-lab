"""Exact Codex invocation profile for the declared model gateway."""

from __future__ import annotations

import hashlib
import json
import re

CODEX_DECLARED_GATEWAY_MODEL_ID = "gpt-5.6-sol"
CODEX_DECLARED_GATEWAY_MODEL_PROVIDER = "aml_local"
_MODEL_GATEWAY_ALIAS = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z")
_MODEL_GATEWAY_ALIAS_TEMPLATE = "{model_gateway_alias}"
_GLOBAL_ARGUMENT_TEMPLATE = (
    "--disable",
    "plugins",
    "--disable",
    "remote_plugin",
    "--disable",
    "apps",
    "--config",
    f'model_provider="{CODEX_DECLARED_GATEWAY_MODEL_PROVIDER}"',
    "--config",
    'model_providers.aml_local.name="AML Local"',
    "--config",
    (
        'model_providers.aml_local.base_url="'
        f"http://{_MODEL_GATEWAY_ALIAS_TEMPLATE}:8080/backend-api/codex"
        '"'
    ),
    "--config",
    'model_providers.aml_local.wire_api="responses"',
    "--config",
    "model_providers.aml_local.requires_openai_auth=true",
    "--config",
    "model_providers.aml_local.supports_websockets=false",
    "--config",
    'model_reasoning_effort="high"',
)
_INVOCATION_PROFILE_CANONICAL_BYTES = json.dumps(
    {
        "global_argument_template": list(_GLOBAL_ARGUMENT_TEMPLATE),
        "model_argument": ["--model", CODEX_DECLARED_GATEWAY_MODEL_ID],
        "reported_model_provider": CODEX_DECLARED_GATEWAY_MODEL_PROVIDER,
        "schema_version": ("agent-memory-lab.codex-declared-gateway-invocation-profile/v1"),
    },
    allow_nan=False,
    ensure_ascii=True,
    separators=(",", ":"),
    sort_keys=True,
).encode("utf-8")
CODEX_DECLARED_GATEWAY_INVOCATION_PROFILE_CONTENT_SHA256 = hashlib.sha256(
    _INVOCATION_PROFILE_CANONICAL_BYTES
).hexdigest()


def build_codex_declared_gateway_global_arguments(
    model_gateway_alias: str,
) -> tuple[str, ...]:
    """Render the immutable global Codex arguments for one safe DNS alias."""

    if (
        type(model_gateway_alias) is not str
        or _MODEL_GATEWAY_ALIAS.fullmatch(model_gateway_alias) is None
    ):
        raise ValueError(
            "model gateway alias must be one lowercase DNS label of at most 63 characters"
        )
    return tuple(
        argument.replace(
            _MODEL_GATEWAY_ALIAS_TEMPLATE,
            model_gateway_alias,
        )
        for argument in _GLOBAL_ARGUMENT_TEMPLATE
    )


def validate_codex_declared_gateway_process_arguments(
    arguments: tuple[str, ...],
) -> None:
    """Reject later CLI options that could override the frozen gateway profile."""

    if (
        type(arguments) is not tuple
        or not arguments
        or any(type(argument) is not str or not argument for argument in arguments)
    ):
        raise ValueError("Codex process arguments must be a non-empty string tuple")
    try:
        prompt_delimiter = arguments.index("--")
    except ValueError:
        prompt_delimiter = len(arguments)
    cli_arguments = arguments[1:prompt_delimiter]
    for argument in cli_arguments:
        if argument.startswith("--model=") or argument.startswith("-m"):
            raise ValueError("Codex process arguments contain a model override")
        if (
            argument in {"--config", "-c", "--enable", "--disable"}
            or argument.startswith("--config=")
            or argument.startswith("-c")
            or argument.startswith("--enable=")
            or argument.startswith("--disable=")
        ):
            raise ValueError("Codex process arguments contain a declared gateway profile override")
    model_positions = tuple(
        index for index, argument in enumerate(cli_arguments) if argument == "--model"
    )
    if len(model_positions) != 1:
        raise ValueError("Codex process arguments must contain exactly one --model option")
    model_position = model_positions[0]
    if (
        model_position + 1 >= len(cli_arguments)
        or cli_arguments[model_position + 1] != CODEX_DECLARED_GATEWAY_MODEL_ID
    ):
        raise ValueError("Codex process arguments must use the frozen declared gateway model")


def codex_declared_gateway_invocation_profile_canonical_bytes() -> bytes:
    """Return the canonical secret-free preimage bound by the runtime lock."""

    return _INVOCATION_PROFILE_CANONICAL_BYTES
