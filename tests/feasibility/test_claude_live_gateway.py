from __future__ import annotations

import json

import pytest

from tools.feasibility_checks.container_execution_claude_declared_gateways_refresh.live_gateway import (  # noqa: E501
    CLAUDE_GATEWAY_SCHEMA_VERSION,
    CLAUDE_MODEL_ROUTES,
    CLAUDE_MODEL_UPSTREAM_HOST,
    CLAUDE_OAUTH_AUTHORITY,
    build_claude_gateway_container_create_arguments,
    build_claude_gateway_control_arguments,
    build_claude_gateway_internal_connect_arguments,
    parse_claude_gateway_attempt_evidence,
    parse_claude_gateway_bootstrap_abort_evidence,
    parse_claude_gateway_bootstrap_evidence,
    parse_claude_gateway_observation,
)

IMAGE_ID = "sha256:" + ("a" * 64)


def test_gateway_is_pinned_to_claude_routes_and_never_contains_codex_routes() -> None:
    arguments = build_claude_gateway_container_create_arguments(
        container_name="aml-claude-gateway",
        image_content_id=IMAGE_ID,
        egress_network_name="aml-claude-egress",
    )
    serialized = "\n".join(arguments)

    assert CLAUDE_MODEL_UPSTREAM_HOST == "api.anthropic.com"
    assert CLAUDE_OAUTH_AUTHORITY == "platform.claude.com:443"
    assert CLAUDE_MODEL_ROUTES == (
        "POST /v1/messages",
        "POST /v1/messages?beta=true",
    )
    assert all(route in serialized for route in CLAUDE_MODEL_ROUTES)
    assert "api.anthropic.com" in serialized
    assert "platform.claude.com:443" in serialized
    assert "chatgpt.com" not in serialized
    assert "auth.openai.com" not in serialized
    assert "/backend-api/codex" not in serialized
    assert "--log-driver" in arguments
    assert "none" in arguments
    assert "--cap-drop" in arguments
    assert "ALL" in arguments


def test_gateway_deployment_has_two_distinct_internal_aliases() -> None:
    arguments = build_claude_gateway_internal_connect_arguments(
        internal_network_name="aml-internal",
        gateway_container_name="aml-gateway",
        model_gateway_name="aml-model",
        oauth_gateway_name="aml-oauth",
    )

    assert arguments == (
        "network",
        "connect",
        "--alias",
        "aml-model",
        "--alias",
        "aml-oauth",
        "aml-internal",
        "aml-gateway",
    )

    with pytest.raises(ValueError, match="distinct"):
        build_claude_gateway_internal_connect_arguments(
            internal_network_name="aml-internal",
            gateway_container_name="aml-gateway",
            model_gateway_name="same",
            oauth_gateway_name="same",
        )


def test_bootstrap_abort_deployment_rejects_before_cancel_and_finishes_after_quiescence() -> None:
    arguments = build_claude_gateway_container_create_arguments(
        container_name="aml-claude-gateway",
        image_content_id=IMAGE_ID,
        egress_network_name="aml-claude-egress",
    )
    script = arguments[arguments.index("-e") + 1]
    branch_start = script.index("if (command === 'bootstrap_abort')")
    branch_end = script.index("const attemptId = payload.attempt_id", branch_start)
    abort_branch = script[branch_start:branch_end]

    rejecting = abort_branch.index("grantState = 'BOOTSTRAP_REVOKING';")
    cancel = abort_branch.index("if (context.identity === 'bootstrap') cancelContext(context);")
    quiescent = abort_branch.index("if (active !== 0)")
    revoked = abort_branch.index("grantState = 'NONE';")

    assert rejecting < cancel < quiescent < revoked
    assert "grantState !== 'BOOTSTRAP_REVOKING'" in abort_branch
    assert "const bootstrap = grantState === 'BOOTSTRAP';" in script


@pytest.mark.parametrize(
    ("command", "attempt_id", "timeout"),
    (
        ("bootstrap_open", None, None),
        ("bootstrap_close", None, None),
        ("bootstrap_abort", None, None),
        ("activate", "attempt-1", 7200),
        ("observe", "attempt-1", None),
        ("begin_revoke", "attempt-1", None),
        ("cancel", "attempt-1", None),
        ("seal", "attempt-1", None),
        ("finish_revoke", "attempt-1", None),
    ),
)
def test_control_builder_exposes_only_fixed_lifecycle_commands(
    command: str,
    attempt_id: str | None,
    timeout: int | None,
) -> None:
    arguments = build_claude_gateway_control_arguments(
        gateway_container_name="aml-gateway",
        command=command,
        attempt_id=attempt_id,
        agent_phase_timeout_seconds=timeout,
    )
    payload = json.loads(arguments[-1])

    assert payload["command"] == command
    assert set(payload).issubset({"command", "attempt_id", "agent_phase_timeout_seconds"})


def test_control_builder_rejects_arbitrary_routes_and_cross_phase_fields() -> None:
    with pytest.raises(ValueError, match="unsupported"):
        build_claude_gateway_control_arguments(
            gateway_container_name="aml-gateway",
            command="proxy_anything",
        )
    for bootstrap_command in ("bootstrap_open", "bootstrap_close", "bootstrap_abort"):
        with pytest.raises(ValueError, match="cannot carry"):
            build_claude_gateway_control_arguments(
                gateway_container_name="aml-gateway",
                command=bootstrap_command,
                attempt_id="attempt-1",
            )
    with pytest.raises(ValueError, match="only valid"):
        build_claude_gateway_control_arguments(
            gateway_container_name="aml-gateway",
            command="observe",
            attempt_id="attempt-1",
            agent_phase_timeout_seconds=7200,
        )


def test_parsers_accept_only_exact_bootstrap_observation_and_terminal_shapes() -> None:
    bootstrap = parse_claude_gateway_bootstrap_evidence(
        json.dumps(
            {
                "grant_state": "NONE",
                "subscription_login_oauth_request_count": 1,
                "api_anthropic_denied_count": 0,
                "other_denied_count": 0,
                "active_request_count_at_close": 0,
            }
        )
    )
    observation = parse_claude_gateway_observation(
        json.dumps(
            {
                "attempt_id": "attempt-1",
                "grant_state": "REVOKING",
                "model_active_request_count": 0,
                "oauth_active_request_count": 0,
                "model_cancelled_inflight_request_count": 1,
                "oauth_cancelled_inflight_request_count": 0,
                "model_usage_event_count": 2,
                "model_late_usage_count": 1,
                "oauth_late_usage_count": 0,
                "model_unknown_late_usage_count": 0,
                "oauth_unknown_late_usage_count": 0,
            }
        )
    )
    terminal = parse_claude_gateway_attempt_evidence(_terminal_payload())

    assert bootstrap.subscription_login_oauth_request_count == 1
    assert observation.grant_state == "REVOKING"
    assert terminal.attempt_id == "attempt-1"
    assert terminal.model.provider_request_count == 1
    assert terminal.oauth.provider_request_count == 0
    assert terminal.model.grant_transitions == ("ACTIVE", "REVOKING", "REVOKED")


def test_bootstrap_abort_parser_accepts_distinct_failure_only_evidence() -> None:
    abort = parse_claude_gateway_bootstrap_abort_evidence(
        json.dumps(
            {
                "grant_state": "NONE",
                "grant_transitions": ["BOOTSTRAP", "BOOTSTRAP_REVOKING", "NONE"],
                "cancelled_inflight_request_count": 0,
                "active_request_count_at_abort": 0,
                "subscription_login_oauth_request_count": 1,
                "api_anthropic_denied_count": 1,
                "other_denied_count": 2,
            }
        )
    )

    assert abort.grant_transitions == ("BOOTSTRAP", "BOOTSTRAP_REVOKING", "NONE")
    assert abort.cancelled_inflight_request_count == 0
    assert abort.active_request_count_at_abort == 0
    assert abort.subscription_login_oauth_request_count == 1
    assert abort.api_anthropic_denied_count == 1
    assert abort.other_denied_count == 2


@pytest.mark.parametrize(
    "change",
    (
        {"grant_state": "BOOTSTRAP_REVOKING"},
        {"grant_transitions": ["BOOTSTRAP", "NONE"]},
        {"cancelled_inflight_request_count": False},
        {"active_request_count_at_abort": False},
        {"active_request_count_at_abort": 1},
        {"subscription_login_oauth_request_count": False},
        {"api_anthropic_denied_count": False},
        {"other_denied_count": False},
        {"provider_secret": "must-not-cross"},
    ),
)
def test_bootstrap_abort_parser_rejects_nonterminal_or_nonexact_evidence(
    change: dict[str, object],
) -> None:
    payload: dict[str, object] = {
        "grant_state": "NONE",
        "grant_transitions": ["BOOTSTRAP", "BOOTSTRAP_REVOKING", "NONE"],
        "cancelled_inflight_request_count": 0,
        "active_request_count_at_abort": 0,
        "subscription_login_oauth_request_count": 1,
        "api_anthropic_denied_count": 1,
        "other_denied_count": 0,
    }
    payload.update(change)

    with pytest.raises(ValueError, match="invalid"):
        parse_claude_gateway_bootstrap_abort_evidence(json.dumps(payload))


def test_successful_bootstrap_close_still_requires_one_oauth_request() -> None:
    with pytest.raises(ValueError, match="bootstrap"):
        parse_claude_gateway_bootstrap_evidence(
            json.dumps(
                {
                    "grant_state": "NONE",
                    "subscription_login_oauth_request_count": 0,
                    "api_anthropic_denied_count": 0,
                    "other_denied_count": 0,
                    "active_request_count_at_close": 0,
                }
            )
        )


def test_bootstrap_parser_rejects_boolean_disguised_as_zero_active_count() -> None:
    with pytest.raises(ValueError, match="bootstrap"):
        parse_claude_gateway_bootstrap_evidence(
            json.dumps(
                {
                    "grant_state": "NONE",
                    "subscription_login_oauth_request_count": 1,
                    "api_anthropic_denied_count": 0,
                    "other_denied_count": 0,
                    "active_request_count_at_close": False,
                }
            )
        )


def test_bootstrap_gateway_counts_denied_authorities_without_widening_routes() -> None:
    arguments = build_claude_gateway_container_create_arguments(
        container_name="aml-claude-gateway",
        image_content_id=IMAGE_ID,
        egress_network_name="aml-claude-egress",
    )
    script = arguments[arguments.index("-e") + 1]

    assert "authority === 'api.anthropic.com:443'" in script
    assert "bootstrapApiAnthropicDeniedCount += 1" in script
    assert "bootstrapOtherDeniedCount += 1" in script
    assert "if (request.url !== oauthAuthority)" in script
    assert "const oauthAuthority = 'platform.claude.com:443';" in script
    assert "net.connect(443, 'platform.claude.com'" in script
    assert "net.connect(443, 'api.anthropic.com'" not in script


def test_terminal_parser_rejects_unknown_fields_nonzero_counts_and_unsealed_state() -> None:
    payload = json.loads(_terminal_payload())
    payload["model"]["provider_secret"] = "must-not-cross"
    with pytest.raises(ValueError, match="surface"):
        parse_claude_gateway_attempt_evidence(json.dumps(payload))

    payload = json.loads(_terminal_payload())
    payload["model"]["active_request_count_at_seal"] = 1
    with pytest.raises(ValueError, match="invalid"):
        parse_claude_gateway_attempt_evidence(json.dumps(payload))

    payload = json.loads(_terminal_payload())
    payload["grant_state"] = "REVOKING"
    with pytest.raises(ValueError, match="terminal"):
        parse_claude_gateway_attempt_evidence(json.dumps(payload))


def _terminal_payload() -> str:
    def surface(kind: str, provider_request_count: int) -> dict[str, object]:
        return {
            "gateway_kind": kind,
            "attempt_id": "attempt-1",
            "grant_transitions": ["ACTIVE", "REVOKING", "REVOKED"],
            "provider_request_count": provider_request_count,
            "denied_request_count": 1,
            "active_request_count_at_revoke": 0,
            "cancelled_inflight_request_count": 0,
            "usage_event_count": 2 if kind == "model" else 0,
            "late_usage_count": 0,
            "unknown_late_usage_count": 0,
            "active_request_count_at_seal": 0,
            "streams_drained": True,
            "sealed": True,
        }

    return json.dumps(
        {
            "schema_version": CLAUDE_GATEWAY_SCHEMA_VERSION,
            "attempt_id": "attempt-1",
            "agent_phase_timeout_seconds": 7200,
            "grant_state": "REVOKED",
            "grant_transitions": ["ACTIVE", "REVOKING", "REVOKED"],
            "model": surface("model", 1),
            "oauth": surface("oauth", 0),
        }
    )
