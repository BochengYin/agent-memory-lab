"""Position-wide, digest-bound request limits for the Pandas goal calibration.

The production gateway survives diagnostic phase transitions. Its process-wide
counter therefore bounds the whole position, unlike the existing per-phase
attempt ledger. Only validated model inference admissions consume this budget;
OAuth and the local model catalogue retain their separate existing policies.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import fields

from agent_memory_lab.experiment_orchestrator.pandas_probe_policy import (
    PANDAS_PROFILE_ID, pandas_runtime_profile,
)
from agent_memory_lab.model_gateway.profile import (
    ProductionGatewayProfile, production_gateway_profile_content_sha256,
)
from agent_memory_lab.model_gateway.runtime import GatewaySidecarProgram

GOAL_EVIDENCE_PATH = "/tmp/aml-pandas-goal-budget.json"
GOAL_SCHEMA = "agent-memory-lab.pandas-goal-budget/v1"
GOAL_POLICY_ID = "pandas-goal-position-budget-v1"


_BUDGET_JS = r"""
function createPandasGoalBudget(maxRequests, wallMilliseconds, now, persist, schedule, expire) {
  let firstAdmissionAt = null;
  let forwarded = 0;
  let rejected = 0;
  let wallExpired = false;
  let elapsed = 0;
  const rejections = {request_limit_reached: 0, wall_time_limit_reached: 0};
  function snapshot() {
    if (firstAdmissionAt !== null) {
      elapsed = Math.max(elapsed, Math.min(wallMilliseconds,
        Math.max(0, Math.ceil(now() - firstAdmissionAt))));
    }
    return {
      schema_version: 'agent-memory-lab.pandas-goal-budget/v1',
      policy_id: 'pandas-goal-position-budget-v1',
      scope: 'gateway-position-lifetime',
      max_model_requests: maxRequests,
      max_model_wall_seconds: wallMilliseconds / 1000,
      forwarded_model_requests: forwarded,
      remaining_model_requests: maxRequests - forwarded,
      rejected_requests: rejected,
      rejection_counts: {...rejections},
      started: firstAdmissionAt !== null,
      elapsed_model_wall_ms_at_last_write: elapsed,
      request_limit_reached: forwarded >= maxRequests,
      wall_time_limit_reached: wallExpired,
    };
  }
  function expireWallBudget() {
    if (wallExpired || firstAdmissionAt === null) return;
    const remaining = wallMilliseconds - (now() - firstAdmissionAt);
    if (remaining > 0) { schedule(expireWallBudget, remaining); return; }
    wallExpired = true;
    persist(snapshot());
    expire();
  }
  function admit() {
    if (firstAdmissionAt !== null && now() - firstAdmissionAt >= wallMilliseconds) {
      expireWallBudget();
    }
    const reason = wallExpired ? 'wall_time_limit_reached' :
      forwarded >= maxRequests ? 'request_limit_reached' : null;
    if (reason !== null) {
      rejected += 1;
      rejections[reason] += 1;
      persist(snapshot());
      return reason;
    }
    if (firstAdmissionAt === null) {
      firstAdmissionAt = now();
      schedule(expireWallBudget, wallMilliseconds);
    }
    // Persist the reservation synchronously before any upstream request can
    // begin. Persistence errors stop the process; no uncounted call is sent.
    forwarded += 1;
    persist(snapshot());
    return null;
  }
  persist(snapshot());
  return {admit, snapshot};
}
"""


def goal_budget_javascript() -> str:
    """The exact pure budget state machine, also exercised without credentials."""
    return _BUDGET_JS


def _replace_once(source: str, before: str, after: str) -> str:
    if source.count(before) != 1:
        raise ValueError("Pandas goal gateway source anchor differs")
    return source.replace(before, after, 1)


def pandas_goal_runtime_profile(
    profile: ProductionGatewayProfile, *, max_model_requests: int = 120,
    max_model_wall_seconds: int = 3600,
) -> ProductionGatewayProfile:
    """Compose the offline/minimum policy and one cumulative position budget.

    A new position requires a new sidecar. Replacing a crashed sidecar cannot
    resume this calibration: the controller must fail that position closed.
    The controller separately bounds the full experiment wall time, including
    bootstrap and evaluation; this additional timer starts at first inference.
    """
    if type(max_model_requests) is not int or not 1 <= max_model_requests <= 300:
        raise ValueError("Pandas goal request limit must be an integer from 1 to 300")
    if type(max_model_wall_seconds) is not int or not 1 <= max_model_wall_seconds <= 3600:
        raise ValueError("Pandas goal wall limit must be an integer from 1 to 3600")
    if type(profile) is not ProductionGatewayProfile:
        raise ValueError("Pandas goal requires an exact gateway profile")
    if "function createPandasGoalBudget(" in profile.sidecar_program.server_source:
        raise ValueError("Pandas goal budget already applied")
    profile = pandas_runtime_profile(profile)
    source = profile.sidecar_program.server_source
    setup = _BUDGET_JS + "\n" + (
        "const pandasGoalFs = require('fs');\n"
        "const pandasGoalFd = pandasGoalFs.openSync(" + json.dumps(GOAL_EVIDENCE_PATH) + ", "
        "pandasGoalFs.constants.O_WRONLY | pandasGoalFs.constants.O_CREAT | "
        "pandasGoalFs.constants.O_EXCL | pandasGoalFs.constants.O_NOFOLLOW, 0o600);\n"
        "const pandasGoalBudget = createPandasGoalBudget("
        + str(max_model_requests) + ", " + str(max_model_wall_seconds * 1000) + ",\n"
        "  () => performance.now(),\n"
        "  evidence => {\n"
        "    const bytes = Buffer.from(JSON.stringify(evidence), 'utf8');\n"
        "    pandasGoalFs.ftruncateSync(pandasGoalFd, 0);\n"
        "    if (pandasGoalFs.writeSync(pandasGoalFd, bytes, 0, bytes.length, 0) !== bytes.length)\n"
        "      throw new Error('Pandas goal evidence write incomplete');\n"
        "  },\n"
        "  (callback, delay) => { const timer = setTimeout(callback, delay); timer.unref(); },\n"
        "  () => {\n"
        "    for (const record of [...activeRequests.values()]) {\n"
        "      if (record.surface !== 'model' || !record.forwarded || record.finished) continue;\n"
        "      if (record.upstreamRequest !== null) record.upstreamRequest.destroy();\n"
        "      if (record.providerResponse !== null) record.providerResponse.destroy();\n"
        "      if (!record.agentResponse.destroyed) record.agentResponse.destroy();\n"
        "      finishActiveRequest(record, 499, record.responseStarted ? record.responseStatus : null);\n"
        "    }\n"
        "  });\n"
    )
    source = _replace_once(source, "const {performance} = require('perf_hooks');",
                           "const {performance} = require('perf_hooks');\n" + setup)
    source = _replace_once(source,
        "    record.requestObservationBuffer.fill(0);\n    record.requestObservationBuffer = null;\n    record.pending = false;",
        """    const pandasGoalReason = pandasGoalBudget.admit();
    if (pandasGoalReason !== null) {
      // The phase grant remains valid, but its additional position-wide goal
      // grant is exhausted. The separate file records the exact goal reason;
      // do not misreport a per-phase attempt limit or model-runtime mismatch.
      recordDenial(ledger, route, 'grant_not_active', 403, record.startedAt);
      writeHttpDenial(response, 403);
      finishActiveRequest(record, null, null);
      return;
    }
    record.requestObservationBuffer.fill(0);
    record.requestObservationBuffer = null;
    record.pending = false;""")
    if len(source.encode("utf-8")) > 120000:
        raise ValueError("Pandas goal sidecar exceeds the single-argument budget")
    values = {field.name: getattr(profile, field.name) for field in fields(profile)
              if field.name != "profile_content_sha256"}
    values["sidecar_program"] = GatewaySidecarProgram(
        node_executable=profile.sidecar_program.node_executable,
        server_source=source,
        server_source_sha256=hashlib.sha256(source.encode("utf-8")).hexdigest(),
    )
    assert values["profile_contract_id"] == PANDAS_PROFILE_ID
    values["profile_content_sha256"] = production_gateway_profile_content_sha256(**values)
    return ProductionGatewayProfile(**values)


def validate_goal_evidence(raw: str) -> dict:
    """Accept only consistent, payload-free, bounded evidence from the sidecar."""
    if type(raw) is not str or len(raw.encode("utf-8")) > 4096:
        raise ValueError("bounded goal evidence required")
    payload = json.loads(raw)
    if type(payload) is not dict or set(payload) != {
        "schema_version", "policy_id", "scope", "max_model_requests", "max_model_wall_seconds",
        "forwarded_model_requests", "remaining_model_requests", "rejected_requests",
        "rejection_counts", "started", "elapsed_model_wall_ms_at_last_write",
        "request_limit_reached", "wall_time_limit_reached",
    } or payload["schema_version"] != GOAL_SCHEMA or payload["policy_id"] != GOAL_POLICY_ID or payload["scope"] != "gateway-position-lifetime":
        raise ValueError("goal evidence schema differs")
    for key in ("max_model_requests", "max_model_wall_seconds", "forwarded_model_requests",
                "remaining_model_requests", "rejected_requests", "elapsed_model_wall_ms_at_last_write"):
        if type(payload[key]) is not int or payload[key] < 0:
            raise ValueError("goal evidence count invalid")
    for key in ("started", "request_limit_reached", "wall_time_limit_reached"):
        if type(payload[key]) is not bool:
            raise ValueError("goal evidence flag invalid")
    maximum, forwarded = payload["max_model_requests"], payload["forwarded_model_requests"]
    seconds = payload["max_model_wall_seconds"]
    counts = payload["rejection_counts"]
    if type(counts) is not dict or set(counts) != {"request_limit_reached", "wall_time_limit_reached"} or any(
        type(value) is not int or value < 0 for value in counts.values()
    ):
        raise ValueError("goal evidence rejection counts invalid")
    if (not 1 <= maximum <= 300 or not 1 <= seconds <= 3600 or forwarded > maximum
            or payload["remaining_model_requests"] != maximum - forwarded
            or payload["request_limit_reached"] != (forwarded == maximum)
            or payload["started"] != (forwarded > 0)
            or sum(counts.values()) != payload["rejected_requests"]
            or payload["elapsed_model_wall_ms_at_last_write"] > seconds * 1000
            or (not payload["started"] and payload["elapsed_model_wall_ms_at_last_write"] != 0)
            or (counts["request_limit_reached"] and not payload["request_limit_reached"])
            or (counts["wall_time_limit_reached"] and not payload["wall_time_limit_reached"])
            or (payload["wall_time_limit_reached"] and (
                not payload["started"] or payload["elapsed_model_wall_ms_at_last_write"] != seconds * 1000))):
        raise ValueError("goal evidence counts inconsistent")
    return payload


def observe_goal_budget(position) -> dict:
    """Read only validated budget metadata before gateway cleanup."""
    try:
        runtime = position._task_environment._gateway_runtime
        container = runtime.deployment.container
        if not runtime._owned_container_labels(container, 5):
            return {"status": "unknown", "reason": "gateway_owner_unproven"}
        program = ("const p=require('fs').readFileSync(" + json.dumps(GOAL_EVIDENCE_PATH)
                   + ");if(p.length>4096)process.exit(2);process.stdout.write(p)")
        completed = runtime._command_runner((
            "docker", "exec", "--user", "10001:10001", container.container_id,
            str(runtime.deployment.control_node_executable), "-e", program,
        ), 5)
        if completed.returncode != 0:
            return {"status": "unknown", "reason": "goal_evidence_unavailable"}
        return {"status": "observed", **validate_goal_evidence(completed.stdout)}
    except Exception:
        return {"status": "unknown", "reason": "goal_evidence_invalid"}
