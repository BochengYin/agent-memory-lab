"""Pandas diagnostic network policy, separately hashed from frozen profiles.

Docker's internal agent network blocks subprocess egress. This additional guard
blocks provider-hosted browsing/retrieval, which would otherwise execute outside
that network. It allows only local function/custom tools, never remote MCP or
provider-hosted tool types. Permission prompts and Pi hooks are not a sandbox.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import fields

from agent_memory_lab.authentication import AgentProvider
from agent_memory_lab.model_gateway.profile import (
    ProductionGatewayProfile, production_gateway_profile_content_sha256,
)
from agent_memory_lab.model_gateway.runtime import GatewaySidecarProgram

NETWORK_EVIDENCE_PATH = "/tmp/aml-pandas-network-policy.json"
NETWORK_SCHEMA = "agent-memory-lab.pandas-network-policy/v1"


_GUARD_JS = r"""
function pandasNetworkEnvelopeRejection(envelope, provider) {
  const object = value => value !== null && typeof value === 'object' && !Array.isArray(value);
  if (!object(envelope)) return 'invalid_envelope';
  if (!['codex', 'claude_code'].includes(provider)) return 'unsupported_provider';
  if (envelope.mcp_servers !== undefined &&
      (!Array.isArray(envelope.mcp_servers) || envelope.mcp_servers.length !== 0)) {
    return 'remote_mcp_disabled';
  }
  const blockedName = name => typeof name !== 'string' ||
    /(^|[._:/-])(web_?search|web_?fetch|browse|browser|fetch_url)([._:/-]|$)/i.test(name);
  function localTool(tool, depth = 0) {
    if (!object(tool) || depth > 4) return false;
    if (provider === 'claude_code') {
      return (tool.type === undefined || tool.type === 'custom') &&
        !blockedName(tool.name) && object(tool.input_schema);
    }
    if (tool.type === 'namespace') {
      return !blockedName(tool.name) && Array.isArray(tool.tools) &&
        tool.tools.every(value => localTool(value, depth + 1));
    }
    return ['function', 'custom'].includes(tool.type) && !blockedName(tool.name);
  }
  if (envelope.tools !== undefined &&
      (!Array.isArray(envelope.tools) || !envelope.tools.every(tool => localTool(tool)))) {
    return 'nonlocal_tool_disabled';
  }
  // Text may mention URLs; it is not fetched. Explicit URL-backed media and
  // documents are fetched by providers and therefore must be rejected.
  function remoteInput(value, depth = 0) {
    if (depth > 64) return true;
    if (Array.isArray(value)) return value.some(item => remoteInput(item, depth + 1));
    if (!object(value)) return false;
    if (['input_image', 'image_url'].includes(value.type)) {
      const url = typeof value.image_url === 'string' ? value.image_url : value.image_url?.url;
      if (typeof url === 'string' && !url.startsWith('data:')) return true;
    }
    if (value.type === 'input_file' && value.file_url !== undefined) return true;
    if (['image', 'document'].includes(value.type) && value.source?.type === 'url') return true;
    return Object.values(value).some(item => remoteInput(item, depth + 1));
  }
  if (remoteInput(envelope.input) || remoteInput(envelope.messages)) return 'remote_input_disabled';
  return null;
}
"""


def network_guard_javascript() -> str:
    """Pure guard used by the real sidecar and credential-free Node tests."""
    return _GUARD_JS


def _replace_once(source: str, before: str, after: str) -> str:
    if source.count(before) != 1:
        raise ValueError("Pandas network guard source anchor differs")
    return source.replace(before, after, 1)


def pandas_gateway_profile(profile: ProductionGatewayProfile) -> ProductionGatewayProfile:
    """Layer browsing denial onto the supplied probe sidecar, preserving topology.

    Composable with an effort or timing profile transform. Never mutates the
    production source or a previously sealed profile.
    """
    if type(profile) is not ProductionGatewayProfile or profile.provider not in (
        AgentProvider.CODEX, AgentProvider.CLAUDE_CODE,
    ):
        raise ValueError("Pandas isolation requires an exact supported gateway profile")
    source = profile.sidecar_program.server_source
    if "function pandasNetworkEnvelopeRejection(" in source:
        raise ValueError("Pandas network policy already applied")
    setup = _GUARD_JS + "\n" + (
        "const pandasNetworkFs = require('fs');\n"
        "const pandasNetworkEvidence = {schema_version: " + json.dumps(NETWORK_SCHEMA) + ", "
        "checked_requests: 0, allowed_requests: 0, rejected_requests: 0, "
        "rejection_counts: {}, policy: 'local-tools-only-no-remote-input'};\n"
        "const pandasNetworkFd = pandasNetworkFs.openSync(" + json.dumps(NETWORK_EVIDENCE_PATH) + ", "
        "pandasNetworkFs.constants.O_WRONLY | pandasNetworkFs.constants.O_CREAT | "
        "pandasNetworkFs.constants.O_EXCL | pandasNetworkFs.constants.O_NOFOLLOW, 0o600);\n"
        "function savePandasNetworkEvidence() {\n"
        "  const bytes = Buffer.from(JSON.stringify(pandasNetworkEvidence), 'utf8');\n"
        "  pandasNetworkFs.ftruncateSync(pandasNetworkFd, 0);\n"
        "  pandasNetworkFs.writeSync(pandasNetworkFd, bytes, 0, bytes.length, 0);\n"
        "}\n"
        "savePandasNetworkEvidence();\n"
    )
    source = _replace_once(source, "const http = require('http');", setup + "\nconst http = require('http');")
    source = _replace_once(source,
        "    record.forwardingBuffer = Buffer.from(JSON.stringify(envelope), 'utf8');",
        """    const pandasNetworkReason = pandasNetworkEnvelopeRejection(envelope, modelObservationProvider);
    pandasNetworkEvidence.checked_requests += 1;
    if (pandasNetworkReason !== null) {
      pandasNetworkEvidence.rejected_requests += 1;
      pandasNetworkEvidence.rejection_counts[pandasNetworkReason] =
        (pandasNetworkEvidence.rejection_counts[pandasNetworkReason] || 0) + 1;
      savePandasNetworkEvidence();
      rejectModelRequestEnvelope(record, response, route, 403);
      return;
    }
    pandasNetworkEvidence.allowed_requests += 1;
    savePandasNetworkEvidence();
    record.forwardingBuffer = Buffer.from(JSON.stringify(envelope), 'utf8');""",
    )
    if len(source.encode("utf-8")) > 120000:
        raise ValueError("Pandas sidecar exceeds the single-argument budget")
    sidecar = GatewaySidecarProgram(
        node_executable=profile.sidecar_program.node_executable,
        server_source=source,
        server_source_sha256=hashlib.sha256(source.encode("utf-8")).hexdigest(),
    )
    values = {field.name: getattr(profile, field.name) for field in fields(profile)
              if field.name != "profile_content_sha256"}
    values["sidecar_program"] = sidecar
    values["profile_contract_id"] = "pandas-offline-minimum-v1"
    values["profile_content_sha256"] = production_gateway_profile_content_sha256(**values)
    return ProductionGatewayProfile(**values)


def pandas_offline_cli_arguments(agent_id: str) -> tuple[str, ...]:
    """Additional invocation options; Docker and the gateway enforce isolation."""
    if agent_id == "codex":
        return ("--config", 'web_search="disabled"')
    if agent_id == "claude-code":
        return ("--disallowedTools", "WebSearch,WebFetch", "--strict-mcp-config",
                "--mcp-config", '{"mcpServers":{}}')
    raise ValueError("unsupported Pandas probe agent")


def validate_network_evidence(raw: str) -> dict:
    if type(raw) is not str or len(raw.encode("utf-8")) > 16384:
        raise ValueError("bounded network evidence required")
    payload = json.loads(raw)
    if type(payload) is not dict or set(payload) != {
        "schema_version", "checked_requests", "allowed_requests", "rejected_requests",
        "rejection_counts", "policy",
    } or payload["schema_version"] != NETWORK_SCHEMA or payload["policy"] != "local-tools-only-no-remote-input":
        raise ValueError("network evidence schema differs")
    for key in ("checked_requests", "allowed_requests", "rejected_requests"):
        if type(payload[key]) is not int or payload[key] < 0:
            raise ValueError("network evidence count invalid")
    counts = payload["rejection_counts"]
    if type(counts) is not dict or any(key not in {
        "invalid_envelope", "unsupported_provider", "remote_mcp_disabled",
        "nonlocal_tool_disabled", "remote_input_disabled",
    } or type(value) is not int or value <= 0 for key, value in counts.items()):
        raise ValueError("network evidence rejections invalid")
    if (sum(counts.values()) != payload["rejected_requests"] or
            payload["checked_requests"] != payload["allowed_requests"] + payload["rejected_requests"]):
        raise ValueError("network evidence counts inconsistent")
    return payload


def observe_network_policy(position) -> dict:
    """Read bounded counts only, after a phase and before sidecar cleanup."""
    try:
        runtime = position._task_environment._gateway_runtime
        container = runtime.deployment.container
        if not runtime._owned_container_labels(container, 5):
            return {"status": "unknown", "reason": "gateway_owner_unproven"}
        program = ("const p=require('fs').readFileSync(" + json.dumps(NETWORK_EVIDENCE_PATH)
                   + ");if(p.length>16384)process.exit(2);process.stdout.write(p)")
        completed = runtime._command_runner((
            "docker", "exec", "--user", "10001:10001", container.container_id,
            str(runtime.deployment.control_node_executable), "-e", program,
        ), 5)
        if completed.returncode != 0:
            return {"status": "unknown", "reason": "network_evidence_unavailable"}
        return {"status": "observed", **validate_network_evidence(completed.stdout)}
    except Exception:
        return {"status": "unknown", "reason": "network_evidence_invalid"}
