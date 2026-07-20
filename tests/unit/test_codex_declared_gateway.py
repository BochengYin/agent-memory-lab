from __future__ import annotations

import hashlib

import pytest

from agent_memory_lab.implementations.agents.codex.declared_gateway import (
    CODEX_DECLARED_GATEWAY_INVOCATION_PROFILE_CONTENT_SHA256,
    CODEX_DECLARED_GATEWAY_MODEL_ID,
    CODEX_DECLARED_GATEWAY_MODEL_PROVIDER,
    build_codex_declared_gateway_global_arguments,
    codex_declared_gateway_invocation_profile_canonical_bytes,
    validate_codex_declared_gateway_process_arguments,
)


def test_declared_gateway_arguments_are_one_exact_ordered_profile() -> None:
    arguments = build_codex_declared_gateway_global_arguments("codex-model")

    assert arguments == (
        "--disable",
        "plugins",
        "--disable",
        "remote_plugin",
        "--disable",
        "apps",
        "--config",
        'model_provider="aml_local"',
        "--config",
        'model_providers.aml_local.name="AML Local"',
        "--config",
        ('model_providers.aml_local.base_url="' 'http://codex-model:8080/backend-api/codex"'),
        "--config",
        'model_providers.aml_local.wire_api="responses"',
        "--config",
        "model_providers.aml_local.requires_openai_auth=true",
        "--config",
        "model_providers.aml_local.supports_websockets=false",
        "--config",
        'model_reasoning_effort="high"',
    )
    assert CODEX_DECLARED_GATEWAY_MODEL_ID == "gpt-5.6-sol"
    assert CODEX_DECLARED_GATEWAY_MODEL_PROVIDER == "aml_local"


def test_declared_gateway_profile_hash_binds_the_canonical_argument_template() -> None:
    canonical = codex_declared_gateway_invocation_profile_canonical_bytes()

    assert hashlib.sha256(canonical).hexdigest() == (
        CODEX_DECLARED_GATEWAY_INVOCATION_PROFILE_CONTENT_SHA256
    )
    assert b"{model_gateway_alias}" in canonical
    assert b"gpt-5.6-sol" in canonical
    assert b"model_reasoning_effort" in canonical
    assert b"model_catalog_json" not in canonical
    assert b"chatgpt_base_url" not in canonical


def test_declared_gateway_process_arguments_require_the_exact_model() -> None:
    validate_codex_declared_gateway_process_arguments(
        (
            "/usr/local/bin/codex",
            "--ask-for-approval",
            "never",
            "exec",
            "--model",
            "gpt-5.6-sol",
            "--",
            "prompt",
        )
    )


@pytest.mark.parametrize(
    ("arguments", "message"),
    (
        (
            ("/usr/local/bin/codex", "exec", "--", "prompt"),
            "exactly one --model",
        ),
        (
            (
                "/usr/local/bin/codex",
                "exec",
                "--model",
                "gpt-5.5-codex",
                "--",
                "prompt",
            ),
            "frozen declared gateway model",
        ),
        (
            (
                "/usr/local/bin/codex",
                "exec",
                "--model",
                "gpt-5.6-sol",
                "--model",
                "gpt-5.6-sol",
                "--",
                "prompt",
            ),
            "exactly one --model",
        ),
        (
            (
                "/usr/local/bin/codex",
                "exec",
                "--model=gpt-5.6-sol",
                "--",
                "prompt",
            ),
            "model override",
        ),
        (
            (
                "/usr/local/bin/codex",
                "exec",
                "-mgpt-5.5-codex",
                "--",
                "prompt",
            ),
            "model override",
        ),
        (
            (
                "/usr/local/bin/codex",
                "--config",
                'model_provider="other"',
                "exec",
                "--model",
                "gpt-5.6-sol",
                "--",
                "prompt",
            ),
            "gateway profile override",
        ),
        (
            (
                "/usr/local/bin/codex",
                "-c",
                'model_provider="other"',
                "exec",
                "--model",
                "gpt-5.6-sol",
                "--",
                "prompt",
            ),
            "gateway profile override",
        ),
        (
            (
                "/usr/local/bin/codex",
                '-cmodel_provider="other"',
                "exec",
                "--model",
                "gpt-5.6-sol",
                "--",
                "prompt",
            ),
            "gateway profile override",
        ),
        (
            (
                "/usr/local/bin/codex",
                "--enable",
                "plugins",
                "exec",
                "--model",
                "gpt-5.6-sol",
                "--",
                "prompt",
            ),
            "gateway profile override",
        ),
        (
            (
                "/usr/local/bin/codex",
                "--disable=apps",
                "exec",
                "--model",
                "gpt-5.6-sol",
                "--",
                "prompt",
            ),
            "gateway profile override",
        ),
    ),
)
def test_declared_gateway_process_arguments_reject_overrides(
    arguments: tuple[str, ...],
    message: str,
) -> None:
    with pytest.raises(ValueError, match=message):
        validate_codex_declared_gateway_process_arguments(arguments)


def test_declared_gateway_process_arguments_do_not_parse_the_prompt_as_options() -> None:
    validate_codex_declared_gateway_process_arguments(
        (
            "/usr/local/bin/codex",
            "exec",
            "--model",
            "gpt-5.6-sol",
            "--",
            "--config",
        )
    )


@pytest.mark.parametrize(
    "alias",
    (
        "",
        "UPPER",
        "-leading",
        "trailing-",
        "with_underscore",
        "with.dot",
        "model:8080",
        "model/path",
        "a" * 64,
    ),
)
def test_declared_gateway_alias_is_one_bounded_dns_label(alias: str) -> None:
    with pytest.raises(ValueError, match="model gateway alias"):
        build_codex_declared_gateway_global_arguments(alias)
