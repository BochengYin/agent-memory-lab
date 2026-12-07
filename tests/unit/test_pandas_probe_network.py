"""Exercise the exact provider-envelope guard without credentials or providers."""
import hashlib
import json
import shutil
import subprocess
from dataclasses import fields

import pytest

from agent_memory_lab.authentication import AgentProvider
from agent_memory_lab.experiment_orchestrator.pandas_probe_network import (
    NETWORK_SCHEMA, network_guard_javascript, pandas_gateway_profile,
    pandas_offline_cli_arguments, validate_network_evidence,
)
from agent_memory_lab.model_gateway.profile import (
    ProductionGatewayProfile, production_gateway_profile_content_sha256,
)
from agent_memory_lab.model_gateway.production_sidecar import build_production_gateway_sidecar_program
from tests.unit.test_production_docker_runtime import _gateway_profile


def _guard(envelopes, provider="codex"):
    node = shutil.which("node")
    assert node, "Node executes the exact gateway guard"
    harness = """
const input = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const results = input.envelopes.map(envelope => {
  const before = JSON.stringify(envelope);
  const rejected = pandasNetworkEnvelopeRejection(envelope, input.provider);
  return {rejected, unchanged: before === JSON.stringify(envelope)};
});
process.stdout.write(JSON.stringify(results));
"""
    result = subprocess.run([node, "-e", network_guard_javascript() + harness],
                            input=json.dumps({"envelopes": envelopes, "provider": provider}),
                            capture_output=True, text=True, timeout=10, check=True)
    return json.loads(result.stdout)


@pytest.mark.parametrize("tools", [
    [{"type": "web_search"}], [{"type": "web_search_preview"}],
    [{"type": "file_search", "vector_store_ids": ["store"]}],
    [{"type": "mcp", "server_url": "https://example.invalid"}],
    [{"type": "shell", "environment": {"type": "container_auto"}}],
    [{"type": "computer_use_preview"}], [{"type": "unknown_future_tool"}],
    [{"type": "namespace", "name": "functions", "tools": [{"type": "web_search"}]}],
    [{"type": "function", "name": "WebFetch"}],
    [{"type": "function", "name": "functions.web_search"}],
])
def test_codex_rejects_hosted_and_network_tools(tools):
    assert _guard([{"tools": tools}]) == [{"rejected": "nonlocal_tool_disabled", "unchanged": True}]


def test_codex_local_tools_and_url_mentions_are_unmodified():
    envelopes = [{}, {"input": [{"type": "input_text", "text": "Do not fetch https://example.invalid"}]},
                 {"tools": [{"type": "function", "name": "exec_command"},
                            {"type": "custom", "name": "apply_patch"},
                            {"type": "namespace", "name": "functions", "tools": [
                                {"type": "function", "name": "read_file"}]}]}]
    assert _guard(envelopes) == [{"rejected": None, "unchanged": True}] * len(envelopes)


@pytest.mark.parametrize("tool", [
    {"type": "web_search_20250305", "name": "web_search"},
    {"type": "web_fetch_20250910", "name": "web_fetch"},
    {"name": "WebSearch", "input_schema": {}},
    {"name": "WebFetch", "input_schema": {}},
    {"type": "new_hosted_type", "name": "innocent", "input_schema": {}},
])
def test_claude_rejects_hosted_and_web_tools(tool):
    assert _guard([{"tools": [tool]}], "claude_code")[0]["rejected"] == "nonlocal_tool_disabled"


def test_claude_local_tools_work_but_remote_mcp_does_not():
    allowed = {"tools": [{"name": "Bash", "input_schema": {"type": "object"}},
                         {"type": "custom", "name": "Read", "input_schema": {}}]}
    assert _guard([allowed], "claude_code")[0]["rejected"] is None
    assert _guard([{**allowed, "mcp_servers": [{"url": "https://example.invalid"}]}],
                  "claude_code")[0]["rejected"] == "remote_mcp_disabled"


@pytest.mark.parametrize("content", [
    {"type": "input_image", "image_url": "https://example.invalid/image.png"},
    {"type": "image_url", "image_url": {"url": "https://example.invalid/image.png"}},
    {"type": "input_file", "file_url": "https://example.invalid/file.pdf"},
    {"type": "document", "source": {"type": "url", "url": "https://example.invalid/file.pdf"}},
    {"type": "image", "source": {"type": "url", "url": "https://example.invalid/image.png"}},
])
def test_remote_provider_input_fetches_are_rejected(content):
    assert _guard([{"messages": [{"content": [content]}]}], "claude_code")[0]["rejected"] == "remote_input_disabled"


def _production_profile(tmp_path, provider):
    original = _gateway_profile(tmp_path, provider=provider)
    values = {field.name: getattr(original, field.name) for field in fields(original)
              if field.name != "profile_content_sha256"}
    values["sidecar_program"] = build_production_gateway_sidecar_program(
        node_executable=original.sidecar_program.node_executable)
    values["profile_content_sha256"] = production_gateway_profile_content_sha256(**values)
    return ProductionGatewayProfile(**values)


@pytest.mark.parametrize("provider", [AgentProvider.CODEX, AgentProvider.CLAUDE_CODE])
def test_profile_binds_the_real_guard_before_any_forwarding(tmp_path, provider):
    original = _production_profile(tmp_path, provider)
    result = pandas_gateway_profile(original)
    assert result.profile_content_sha256 != original.profile_content_sha256
    assert result.profile_content_sha256 == result.expected_content_sha256()
    assert result.profile_contract_id == "pandas-offline-minimum-v1"
    assert result.attempt_gateway_policy == original.attempt_gateway_policy
    source = result.sidecar_program.server_source
    assert source.index("const pandasNetworkReason =") < source.index("record.forwardingBuffer = Buffer.from(JSON.stringify(envelope)")
    assert hashlib.sha256(source.encode()).hexdigest() == result.sidecar_program.server_source_sha256
    assert "pandasNetworkEnvelopeRejection" not in original.sidecar_program.server_source
    with pytest.raises(ValueError, match="already applied"):
        pandas_gateway_profile(result)
    checked = subprocess.run([shutil.which("node"), "--check"], input=source,
                             text=True, capture_output=True, timeout=10)
    assert checked.returncode == 0, checked.stderr


def test_cli_options_are_explicit_and_unknown_agent_fails():
    assert pandas_offline_cli_arguments("codex") == ("--config", 'web_search="disabled"')
    assert pandas_offline_cli_arguments("claude-code") == (
        "--disallowedTools", "WebSearch,WebFetch", "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}')
    with pytest.raises(ValueError):
        pandas_offline_cli_arguments("other")


def test_evidence_accepts_only_bounded_payload_free_consistent_counts():
    evidence = {"schema_version": NETWORK_SCHEMA, "checked_requests": 3, "allowed_requests": 2,
                "rejected_requests": 1, "rejection_counts": {"nonlocal_tool_disabled": 1},
                "policy": "local-tools-only-no-remote-input"}
    assert validate_network_evidence(json.dumps(evidence)) == evidence
    for changed in ({"checked_requests": 4}, {"checked_requests": True},
                    {"prompt": "not allowed"}, {"rejection_counts": {"arbitrary_content": 1}}):
        with pytest.raises(ValueError):
            validate_network_evidence(json.dumps({**evidence, **changed}))
