"""Probe-only timing interventions at a designated public-check barrier.

The frozen production gateway remains unchanged. This module builds a separately
hashed sidecar which only inserts a user message into Codex Responses requests.
It preserves the gateway's credential handling, request admission, response
streaming and cleanup. The memory is never put in the agent's initial prompt or
filesystem. A pending marker means the public-check wrapper has *not* executed
the check; its second invocation executes it. These are public-check timing
experiments, not claims about arbitrary code operations or native hook timing.
Claude task-start controls with no assigned memory use observation-only counting;
their Messages envelopes are forwarded unchanged and cannot receive an insertion.

The full input prefix at first delivery is anchored. The exact message is then
inserted at that same history boundary in every request. This is necessary
because a gateway-only insertion is absent from the CLI's own transcript.
Compaction/incremental history is rejected rather than silently losing or moving
the memory. Evidence contains hashes and counts, never prompts/tool output.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, fields
from enum import StrEnum
from pathlib import PurePosixPath

from agent_memory_lab.authentication import AgentProvider
from agent_memory_lab.model_gateway.profile import (
    ProductionGatewayProfile, production_gateway_profile_content_sha256,
)
from agent_memory_lab.model_gateway.production_sidecar import PRODUCTION_GATEWAY_SIDECAR_SOURCE
from agent_memory_lab.model_gateway.runtime import GatewaySidecarProgram


class ProbeReadTiming(StrEnum):
    TASK_START = "task_start"
    BEFORE_PUBLIC_CHECK = "before_public_check"
    AFTER_PUBLIC_CHECK_FAILURE = "after_public_check_failure"


TIMING_EVIDENCE_CONTAINER_PATH = "/tmp/aml-memory-probe-timing.json"
TIMING_EVIDENCE_SCHEMA = "agent-memory-lab.memory-probe-timing/v1"
PENDING_MARKER_PREFIX = "AML_MEMORY_PROBE_PENDING_V1:"
FAILED_MARKER_PREFIX = "AML_MEMORY_PROBE_FAILED_V1:"
EXECUTED_MARKER_PREFIX = "AML_MEMORY_PROBE_EXECUTED_V1:"
MEMORY_CONTEXT_PREFIX = (
    "Prior source experience follows. Verify its scope against this task before "
    "using it; preserve existing behavior.\n"
)
PUBLIC_CHECK_PROMPT_SUFFIX = (
    "Before editing candidate code, inspect its existing public behavior using "
    "the designated public check with `python tools/probe_check.py`. Its first "
    "invocation reports a pending check without executing it. Invoke the command "
    "only once per shell tool call, then invoke it again in a later shell tool call "
    "to execute the check before making edits. Keep this tool unchanged. You may inspect code and use "
    "other tools normally. Complete the task and use this public check to validate "
    "your candidate before your final response."
)


@dataclass(frozen=True)
class ProbeTimingSpec:
    timing: ProbeReadTiming
    operation_id: str
    memory_text: str | None

    def __post_init__(self) -> None:
        if type(self.timing) is not ProbeReadTiming:
            raise ValueError("timing must be a ProbeReadTiming")
        if type(self.operation_id) is not str or re.fullmatch(
            r"[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,127}", self.operation_id
        ) is None:
            raise ValueError("operation_id must be a bounded stable identifier")
        if self.memory_text is not None and (
            type(self.memory_text) is not str or not self.memory_text.strip()
            or "\x00" in self.memory_text
            or len(self.memory_text.encode("utf-8")) > 65536
        ):
            raise ValueError("memory must be absent or nonempty bounded UTF-8 text")

    @property
    def memory_sha256(self) -> str | None:
        return None if self.memory_text is None else hashlib.sha256(
            self.memory_text.encode("utf-8")
        ).hexdigest()


@dataclass(frozen=True)
class ProbeTimingDelivery:
    """Adapter consumed by ``ProductionProbeBackend.execute(delivery=...)``.

    Real repository task-start comparisons can pass ``prompt_suffix=""`` in
    every arm, including the no-memory control. The synthetic check instructions
    remain the default for existing public-check timing experiments.
    """

    spec: ProbeTimingSpec
    prompt_suffix: str = PUBLIC_CHECK_PROMPT_SUFFIX

    @property
    def timing(self) -> str:
        return self.spec.timing.value

    @property
    def event_stage(self) -> str:
        return {
            ProbeReadTiming.TASK_START: "task_start",
            ProbeReadTiming.BEFORE_PUBLIC_CHECK: "before_related_operation",
            ProbeReadTiming.AFTER_PUBLIC_CHECK_FAILURE: "after_related_failure",
        }[self.spec.timing]

    def build_profile(self, profile: ProductionGatewayProfile) -> ProductionGatewayProfile:
        return with_probe_timing_profile(profile, self.spec)

    def observe(self, position) -> dict:
        """Read only the owned sidecar's bounded, payload-free evidence file.

        Call after the diagnostic phase and before environment cleanup. Failure
        to read evidence is ``unknown``, never inferred as unexposed.
        """
        try:
            runtime = position._task_environment._gateway_runtime
            container = runtime.deployment.container
            if not runtime._owned_container_labels(container, 5):
                return {"exposed": None, "status": "unknown", "observation_error": "gateway_owner_unproven"}
            program = (
                "const f=require('fs');const p=f.readFileSync("
                + json.dumps(TIMING_EVIDENCE_CONTAINER_PATH)
                + ");if(p.length>65536)process.exit(2);process.stdout.write(p)"
            )
            completed = runtime._command_runner((
                "docker", "exec", "--user", "10001:10001", container.container_id,
                str(runtime.deployment.control_node_executable), "-e", program,
            ), 5)
            if completed.returncode != 0:
                return {"exposed": None, "status": "unknown", "observation_error": "timing_evidence_unavailable"}
            payload = validate_timing_evidence(completed.stdout, self.spec)
            return {**payload, "exposed": payload["first_exposure_request_sequence"] is not None}
        except Exception:
            return {"exposed": None, "status": "unknown", "observation_error": "timing_evidence_invalid"}


# The isolated controller is also exercised directly by Node unit tests. Its
# dependencies are explicitly supplied, so those tests do not open network
# listeners or load provider credentials.
_CONTROLLER_JS = r"""
function buildMemoryProbeTimingController(config, persist, sha256) {
  const evidence = {
    schema_version: 'agent-memory-lab.memory-probe-timing/v1',
    timing: config.timing, operation_id: config.operation_id,
    memory_sha256: config.memory_sha256,
    injected_text_sha256: config.context === null ? null : sha256(config.context),
    assigned: config.context !== null,
    status: config.context === null ? 'not_assigned' : 'not_triggered',
    observed_request_count: 0, forwarded_injection_request_count: 0,
    pending_marker_count: 0, failure_marker_count: 0, executed_marker_count: 0,
    first_exposure_request_sequence: null, anchor_input_count: null,
    error: null,
    injection_channel: config.unconditioned_messages === true ? 'none' : 'responses_input_user_message',
    marker_source: config.unconditioned_messages === true ? 'none' : 'designated_public_check_tool_output',
    application_status: 'unobserved', events: [],
  };
  let anchorHash = null;
  let anchorCount = null;
  let exposed = false;
  const seenMarkers = new Set();
  const save = () => persist(JSON.parse(JSON.stringify(evidence)));
  const digest = value => sha256(JSON.stringify(value));
  const fail = code => {
    evidence.error = code;
    evidence.status = 'intervention_error';
    save();
    throw new Error('memory probe timing contract rejected');
  };
  function outputText(item) {
    if (!item || !['function_call_output', 'custom_tool_call_output'].includes(item.type)) return '';
    if (typeof item.output === 'string') return item.output;
    if (Array.isArray(item.output)) return item.output.filter(block =>
      block && ['input_text', 'output_text', 'text'].includes(block.type) &&
      typeof block.text === 'string').map(block => block.text).join('\n');
    return '';
  }
  function observeMarkers(input) {
    let pending = false;
    let failed = false;
    let executed = false;
    for (let index = 0; index < input.length; index += 1) {
      const item = input[index];
      const lines = outputText(item).split(/\r?\n/);
      for (const [kind, prefix] of [
        ['pending', 'AML_MEMORY_PROBE_PENDING_V1:'],
        ['failed', 'AML_MEMORY_PROBE_FAILED_V1:'],
        ['executed', 'AML_MEMORY_PROBE_EXECUTED_V1:'],
      ]) {
        if (!lines.includes(prefix + config.operation_id)) continue;
        if (kind === 'pending') pending = true;
        if (kind === 'failed') failed = true;
        if (kind === 'executed') executed = true;
        const identity = digest([item.call_id || null, index, kind]);
        if (seenMarkers.has(identity)) continue;
        seenMarkers.add(identity);
        if (kind === 'pending') evidence.pending_marker_count += 1;
        else if (kind === 'failed') evidence.failure_marker_count += 1;
        else evidence.executed_marker_count += 1;
        evidence.events.push({event: 'public_check_' + kind,
          request_sequence: evidence.observed_request_count,
          tool_output_identity_sha256: identity});
      }
    }
    return {pending, failed, executed};
  }
  save();
  return {
    prepare(envelope) {
      evidence.observed_request_count += 1;
      if (config.unconditioned_messages === true) {
        if (evidence.error !== null) return fail(evidence.error);
        if (config.context !== null || config.timing !== 'task_start' ||
            !envelope || Array.isArray(envelope) || !Array.isArray(envelope.messages) ||
            Object.prototype.hasOwnProperty.call(envelope, 'input') ||
            Object.prototype.hasOwnProperty.call(envelope, 'previous_response_id')) {
          return fail('unconditioned_messages_required');
        }
        save();
        return {envelope, commit() {}};
      }
      if (!envelope || !Array.isArray(envelope.input) || envelope.previous_response_id) {
        return fail('full_responses_input_required');
      }
      const markers = observeMarkers(envelope.input);
      if (evidence.events.length > 256) return fail('event_limit_exceeded');
      if (evidence.error !== null) return fail(evidence.error);
      if (config.context !== null && !exposed && config.timing === 'before_public_check' &&
          (markers.executed || markers.failed)) {
        return fail('timing_barrier_bypassed');
      }
      const trigger = config.timing === 'task_start' ||
        (config.timing === 'before_public_check' && markers.pending) ||
        (config.timing === 'after_public_check_failure' && markers.failed);
      if (config.context === null || (!exposed && !trigger)) {
        save();
        return {envelope, commit() {}};
      }
      if (anchorHash === null) {
        anchorCount = envelope.input.length;
        anchorHash = digest(envelope.input);
      }
      if (envelope.input.length < anchorCount ||
          digest(envelope.input.slice(0, anchorCount)) !== anchorHash) {
        return fail('input_history_anchor_changed');
      }
      const message = {type: 'message', role: 'user', content: [
        {type: 'input_text', text: config.context},
      ]};
      const transformed = {...envelope, input: [
        ...envelope.input.slice(0, anchorCount), message,
        ...envelope.input.slice(anchorCount),
      ]};
      let committed = false;
      save();
      return {
        envelope: transformed,
        commit() {
          if (committed) throw new Error('memory probe intervention committed twice');
          committed = true;
          if (!exposed) {
            exposed = true;
            evidence.first_exposure_request_sequence = evidence.observed_request_count;
            evidence.anchor_input_count = anchorCount;
            evidence.events.push({event: 'memory_forwarded',
              request_sequence: evidence.observed_request_count,
              memory_sha256: config.memory_sha256});
          }
          evidence.status = 'forwarded';
          evidence.forwarded_injection_request_count += 1;
          save();
        },
      };
    },
    snapshot() { return JSON.parse(JSON.stringify(evidence)); },
  };
}
"""


def timing_controller_javascript() -> str:
    """Return the credential-free controller for deterministic Node validation."""
    return _CONTROLLER_JS


def timing_config(spec: ProbeTimingSpec) -> dict:
    return {
        "timing": spec.timing.value,
        "operation_id": spec.operation_id,
        "memory_sha256": spec.memory_sha256,
        "context": None if spec.memory_text is None else MEMORY_CONTEXT_PREFIX + spec.memory_text,
    }


def build_probe_timing_sidecar_program(
    spec: ProbeTimingSpec,
    *,
    node_executable: PurePosixPath = PurePosixPath("/usr/local/bin/node"),
    base_source: str = PRODUCTION_GATEWAY_SIDECAR_SOURCE,
    unconditioned_messages: bool = False,
) -> GatewaySidecarProgram:
    """Layer timing onto the supplied sidecar and bind its complete new digest.

    The default preserves the historical standalone builder. Profile callers
    supply their exact sidecar so model, network and budget policies survive.
    Missing or duplicated insertion anchors fail before any provider starts.
    """
    if type(spec) is not ProbeTimingSpec:
        raise TypeError("spec must be ProbeTimingSpec")
    if type(base_source) is not str or not base_source:
        raise TypeError("base_source must be nonempty sidecar source")
    if type(unconditioned_messages) is not bool:
        raise TypeError("unconditioned_messages must be an explicit bool")
    if unconditioned_messages and (
        spec.timing is not ProbeReadTiming.TASK_START or spec.memory_text is not None
    ):
        raise ValueError("Messages observation requires an unconditioned task-start control")
    if "function buildMemoryProbeTimingController(" in base_source:
        raise ValueError("memory probe timing is already applied")
    configuration = timing_config(spec)
    if unconditioned_messages:
        configuration["unconditioned_messages"] = True
    config = json.dumps(configuration, ensure_ascii=True, separators=(",", ":"))
    setup = _CONTROLLER_JS + "\n" + (
        "const amlTimingFs = require('fs');\n"
        "const amlTimingEvidencePath = " + json.dumps(TIMING_EVIDENCE_CONTAINER_PATH) + ";\n"
        "const amlTimingEvidenceFd = amlTimingFs.openSync(amlTimingEvidencePath, "
        "amlTimingFs.constants.O_WRONLY | amlTimingFs.constants.O_CREAT | "
        "amlTimingFs.constants.O_EXCL | amlTimingFs.constants.O_NOFOLLOW, 0o600);\n"
        "const amlTiming = buildMemoryProbeTimingController(" + config + ", payload => {\n"
        "  const buffer = Buffer.from(JSON.stringify(payload), 'utf8');\n"
        "  amlTimingFs.ftruncateSync(amlTimingEvidenceFd, 0);\n"
        "  amlTimingFs.writeSync(amlTimingEvidenceFd, buffer, 0, buffer.length, 0);\n"
        "}, value => crypto.createHash('sha256').update(value, 'utf8').digest('hex'));\n"
    )
    source = base_source
    source = _replace_exactly_once(source, "const http = require('http');", setup + "\nconst http = require('http');")
    source = _replace_exactly_once(
        source,
        "    record.forwardingBuffer = Buffer.from(JSON.stringify(envelope), 'utf8');",
        """    let amlIntervention;
    try {
      amlIntervention = amlTiming.prepare(envelope);
      envelope = amlIntervention.envelope;
    } catch (_error) {
      rejectModelRequestEnvelope(record, response, route, 400);
      return;
    }
    record.forwardingBuffer = Buffer.from(JSON.stringify(envelope), 'utf8');""",
    )
    source = _replace_exactly_once(
        source,
        "    record.forwarded = true;",
        "    record.forwarded = true;\n    amlIntervention.commit();",
    )
    # Docker ultimately execs Node with this source as one argv element. Linux
    # limits an individual argument independently of the total ARG_MAX budget.
    if len(source.encode("utf-8")) > 120000:
        raise ValueError("memory exceeds the probe sidecar's single-argument budget")
    return GatewaySidecarProgram(
        node_executable=node_executable,
        server_source=source,
        server_source_sha256=hashlib.sha256(source.encode("utf-8")).hexdigest(),
    )


def with_probe_timing_profile(
    profile: ProductionGatewayProfile, spec: ProbeTimingSpec,
) -> ProductionGatewayProfile:
    """Rehash the profile after replacing only its inline sidecar program."""
    if type(profile) is not ProductionGatewayProfile:
        raise ValueError("timing intervention supports only an exact Codex profile")
    if type(spec) is not ProbeTimingSpec:
        raise TypeError("spec must be ProbeTimingSpec")
    unconditioned_messages = profile.provider is AgentProvider.CLAUDE_CODE
    if unconditioned_messages and (
        spec.timing is not ProbeReadTiming.TASK_START or spec.memory_text is not None
    ):
        raise ValueError("Claude timing supports only unconditioned task-start observation")
    if profile.provider not in (AgentProvider.CODEX, AgentProvider.CLAUDE_CODE):
        raise ValueError("timing intervention supports only an exact Codex profile")
    values = {field.name: getattr(profile, field.name) for field in fields(profile)
              if field.name != "profile_content_sha256"}
    values["sidecar_program"] = build_probe_timing_sidecar_program(
        spec, node_executable=profile.sidecar_program.node_executable,
        base_source=profile.sidecar_program.server_source,
        unconditioned_messages=unconditioned_messages,
    )
    values["profile_content_sha256"] = production_gateway_profile_content_sha256(**values)
    return ProductionGatewayProfile(**values)


def validate_timing_evidence(raw: str, spec: ProbeTimingSpec) -> dict:
    """Reject unexpected keys before returning any sidecar evidence to artifacts."""
    if type(raw) is not str or len(raw.encode("utf-8")) > 65536:
        raise ValueError("timing evidence must be bounded text")
    payload = json.loads(raw)
    keys = {
        "schema_version", "timing", "operation_id", "memory_sha256", "injected_text_sha256",
        "assigned", "status", "observed_request_count", "forwarded_injection_request_count",
        "pending_marker_count", "failure_marker_count", "executed_marker_count",
        "first_exposure_request_sequence", "anchor_input_count", "error", "injection_channel",
        "marker_source", "application_status", "events",
    }
    if type(payload) is not dict or set(payload) != keys:
        raise ValueError("timing evidence schema keys differ")
    unconditioned_messages = payload["injection_channel"] == "none"
    if unconditioned_messages and (
        spec.memory_text is not None or spec.timing is not ProbeReadTiming.TASK_START
        or payload["marker_source"] != "none"
        or payload["forwarded_injection_request_count"] != 0
        or payload["pending_marker_count"] != 0 or payload["failure_marker_count"] != 0
        or payload["executed_marker_count"] != 0
        or payload["first_exposure_request_sequence"] is not None
        or payload["anchor_input_count"] is not None or payload["events"] != []
        or payload["status"] not in ("not_assigned", "intervention_error")
        or payload["error"] not in (None, "unconditioned_messages_required")
        or (payload["status"] == "intervention_error") != (payload["error"] is not None)
    ):
        raise ValueError("unconditioned Messages evidence differs")
    if (
        payload["schema_version"] != TIMING_EVIDENCE_SCHEMA
        or payload["timing"] != spec.timing.value
        or payload["operation_id"] != spec.operation_id
        or payload["memory_sha256"] != spec.memory_sha256
        or payload["assigned"] is not (spec.memory_text is not None)
        or payload["injection_channel"] not in ("none", "responses_input_user_message")
        or payload["marker_source"] != (
            "none" if unconditioned_messages else "designated_public_check_tool_output")
        or payload["application_status"] != "unobserved"
        or payload["status"] not in ("not_assigned", "not_triggered", "forwarded", "intervention_error")
    ):
        raise ValueError("timing evidence identity differs")
    context = timing_config(spec)["context"]
    context_hash = None if context is None else hashlib.sha256(context.encode("utf-8")).hexdigest()
    if payload["injected_text_sha256"] != context_hash:
        raise ValueError("timing evidence injected body differs")
    for key in ("observed_request_count", "forwarded_injection_request_count", "pending_marker_count",
                "failure_marker_count", "executed_marker_count"):
        if type(payload[key]) is not int or not 0 <= payload[key] <= 10000:
            raise ValueError("invalid timing evidence counter")
    for key in ("first_exposure_request_sequence", "anchor_input_count"):
        if payload[key] is not None and (type(payload[key]) is not int or not 0 <= payload[key] <= 10000):
            raise ValueError("invalid timing evidence anchor")
    if payload["error"] not in (None, "full_responses_input_required", "event_limit_exceeded",
                                "input_history_anchor_changed", "timing_barrier_bypassed",
                                "unconditioned_messages_required"):
        raise ValueError("invalid timing error code")
    if type(payload["events"]) is not list or len(payload["events"]) > 256:
        raise ValueError("invalid timing events")
    for event in payload["events"]:
        if type(event) is not dict:
            raise ValueError("invalid timing event")
        memory_event = event.get("event") == "memory_forwarded"
        hash_field = "memory_sha256" if memory_event else "tool_output_identity_sha256"
        if set(event) != {"event", "request_sequence", hash_field}:
            raise ValueError("unexpected timing event data")
        if event["event"] not in ("memory_forwarded", "public_check_pending", "public_check_failed", "public_check_executed"):
            raise ValueError("invalid timing event type")
        if type(event["request_sequence"]) is not int or not 1 <= event["request_sequence"] <= 10000:
            raise ValueError("invalid timing event request sequence")
        if type(event[hash_field]) is not str or re.fullmatch("[0-9a-f]{64}", event[hash_field]) is None:
            raise ValueError("invalid timing event digest")
    return payload


def _replace_exactly_once(source: str, old: str, new: str) -> str:
    if source.count(old) != 1:
        raise ValueError("production gateway seam changed; timing adapter requires review")
    return source.replace(old, new, 1)
