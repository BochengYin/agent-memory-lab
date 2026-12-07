"""Opt-in numerical-library thread defaults and payload-free resource evidence.

This helper changes no existing profile or container limits by itself. A new,
separately frozen goal run may call the request transform after trusted provider
validation. These are inherited library defaults, not a new security boundary:
the agent can override an environment variable in a local command. Cgroup
resource limits remain authoritative, and runtime observation is still needed.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import fields, replace

from agent_memory_lab.models.agent import AgentProcessRequest

RESOURCE_POLICY_ID = "pandas-goal-library-threads-and-reaper-v2"
RESOURCE_SCHEMA = "agent-memory-lab.pandas-goal-resource-observation/v1"
THREAD_ENVIRONMENT = (
    ("OPENBLAS_NUM_THREADS", "1"),
    ("OMP_NUM_THREADS", "1"),
    ("MKL_NUM_THREADS", "1"),
    ("NUMEXPR_NUM_THREADS", "1"),
)
_NUMERIC_FIELDS = frozenset((
    "pids_current", "pids_max", "pids_events_max", "memory_current", "memory_max",
    "memory_events_max", "memory_events_oom", "memory_events_oom_kill",
    "process_count", "thread_count", "zombie_count",
))

# No process names, PIDs, argv, environment, credentials or general filesystem
# content cross this observer. Missing/unreadable values stay null, never zero.
_RESOURCE_PROBE = r'''
import json
from pathlib import Path
root = Path('/sys/fs/cgroup')
def number(path):
    try:
        value = path.read_text()[:128].strip()
        return int(value) if value.isdecimal() else None
    except (OSError, ValueError):
        return None
def event(path, key):
    try:
        for line in path.read_text()[:4096].splitlines():
            parts = line.split()
            if len(parts) == 2 and parts[0] == key:
                return int(parts[1]) if parts[1].isdecimal() else None
    except (OSError, ValueError):
        pass
    return None
result = {
    'schema_version': 'agent-memory-lab.pandas-goal-resource-observation/v1',
    'pids_current': number(root / 'pids.current'),
    'pids_max': number(root / 'pids.max'),
    'pids_events_max': event(root / 'pids.events', 'max'),
    'memory_current': number(root / 'memory.current'),
    'memory_max': number(root / 'memory.max'),
    'memory_events_max': event(root / 'memory.events', 'max'),
    'memory_events_oom': event(root / 'memory.events', 'oom'),
    'memory_events_oom_kill': event(root / 'memory.events', 'oom_kill'),
}
processes = threads = zombies = 0
complete = True
try:
    paths = [path for path in Path('/proc').iterdir() if path.name.isdecimal()]
    if len(paths) > 4096:
        complete = False
    else:
        for path in paths:
            try:
                values = dict(line.split(':', 1) for line in
                              (path / 'status').read_text()[:16384].splitlines() if ':' in line)
                threads += int(values['Threads'].strip())
                zombies += int(values['State'].strip().startswith('Z'))
                processes += 1
            except (OSError, ValueError, KeyError):
                complete = False
except OSError:
    complete = False
result.update(process_count=processes if complete else None,
              thread_count=threads if complete else None,
              zombie_count=zombies if complete else None,
              process_inventory_complete=complete)
print(json.dumps(result, sort_keys=True))
'''


_PID1_REAPER = """import os,time
deadline=time.monotonic()+86400
while time.monotonic()<deadline:
    while True:
        try:
            child,_=os.waitpid(-1,os.WNOHANG)
        except ChildProcessError:
            break
        if child==0:
            break
    time.sleep(0.05)
"""


def goal_pid1_command() -> tuple[str, ...]:
    """Keep Python as protected PID 1 and reap orphan children without a model grant."""
    return ("python", "-c", _PID1_REAPER)


def resource_probe_program() -> str:
    """Exact numeric-only program for offline admission or the owned container."""
    return _RESOURCE_PROBE


def resource_policy_manifest() -> dict:
    body = {"policy_id": RESOURCE_POLICY_ID,
            "environment": dict(THREAD_ENVIRONMENT),
            "scope": "trusted-agent-process-inherited-library-defaults-and-pid1-reaper",
            "agent_container_init_required": False,
            "agent_pid1_reaper_required": True,
            "agent_pid1_command_sha256": hashlib.sha256(
                json.dumps(goal_pid1_command(), separators=(",", ":")).encode()).hexdigest(),
            "container_limits_changed": False,
            "probe_program_sha256": hashlib.sha256(_RESOURCE_PROBE.encode()).hexdigest()}
    content = json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
    return {**body, "content_sha256": hashlib.sha256(content).hexdigest()}


def apply_goal_resource_policy(request: AgentProcessRequest) -> AgentProcessRequest:
    """Explicit future-run hook; argv, working directory and existing env survive."""
    if type(request) is not AgentProcessRequest:
        raise TypeError("resource policy requires an exact AgentProcessRequest")
    limits = dict(THREAD_ENVIRONMENT)
    selected = set()
    for name, value in request.environment:
        if name in limits:
            if value != limits[name] or name in selected:
                raise ValueError("conflicting or duplicate numerical thread setting")
            selected.add(name)
    additions = tuple((name, value) for name, value in THREAD_ENVIRONMENT if name not in selected)
    return replace(request, environment=(*request.environment, *additions))


def validate_resource_evidence(raw: str) -> dict:
    if type(raw) is not str or len(raw.encode("utf-8")) > 4096:
        raise ValueError("bounded resource observation required")
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate resource field")
            result[key] = value
        return result
    value = json.loads(raw, object_pairs_hook=unique)
    if (type(value) is not dict or set(value) != _NUMERIC_FIELDS | {
            "schema_version", "process_inventory_complete"}
            or value["schema_version"] != RESOURCE_SCHEMA):
        raise ValueError("resource observation schema differs")
    if type(value["process_inventory_complete"]) is not bool:
        raise ValueError("resource inventory flag invalid")
    for name in _NUMERIC_FIELDS:
        if value[name] is not None and (type(value[name]) is not int or not 0 <= value[name] < 2**63):
            raise ValueError("resource observation count invalid")
    inventory = (value["process_count"], value["thread_count"], value["zombie_count"])
    if value["process_inventory_complete"]:
        if any(item is None for item in inventory):
            raise ValueError("complete process inventory lacks counts")
        processes, threads, zombies = inventory
        if zombies > processes or threads < processes:
            raise ValueError("resource process counts inconsistent")
    elif any(item is not None for item in inventory):
        raise ValueError("incomplete process inventory must use null counts")
    return value


def observe_goal_resources(position) -> dict:
    """Observe only a run-owned agent container, with fixed five-second commands.

    The sampling Python process itself contributes to instantaneous PID/memory
    counts. Readings are sequential snapshots, not an atomic or peak measurement.
    At the PID ceiling even docker exec may fail, which is explicitly unknown.
    """
    try:
        environment = position._task_environment
        container = environment._agent_container_id
        run_id = environment._production_run_id
        if (type(container) is not str or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", container)
                or type(run_id) is not str or not run_id):
            return {"status": "unknown", "reason": "agent_owner_unproven"}
        runner = environment._gateway_runtime._command_runner
        template = ('{{index .Config.Labels "agent-memory-lab.managed"}}\n'
                    '{{index .Config.Labels "agent-memory-lab.production-run"}}\n'
                    '{{index .Config.Labels "agent-memory-lab.resource-role"}}')
        ownership = runner(("docker", "inspect", "--format", template, container), 5)
        if (ownership.returncode != 0 or ownership.stdout.splitlines() != ["true", run_id, "agent"]):
            return {"status": "unknown", "reason": "agent_owner_unproven"}
        completed = runner(("docker", "exec", "--user", "10001:10001", container,
                            "python", "-c", _RESOURCE_PROBE), 5)
        if completed.returncode != 0:
            return {"status": "unknown", "reason": "resource_probe_unavailable"}
        return {"status": "observed", **validate_resource_evidence(completed.stdout),
                "sampling_includes_observer_process": True,
                "sampling_is_atomic": False}
    except Exception:
        return {"status": "unknown", "reason": "resource_evidence_invalid"}


def resource_incident_evidence(before: dict, after: dict) -> dict:
    """Report observed counter increases; never infer an OOM or zombie leak from PID use."""
    if before.get("status") != "observed" or after.get("status") != "observed":
        return {"status": "unknown", "reason": "resource_pair_unobserved"}
    keys = ("pids_events_max", "memory_events_max", "memory_events_oom", "memory_events_oom_kill")
    deltas = {}
    for name in keys:
        old, new = before.get(name), after.get(name)
        if old is None or new is None:
            deltas[name] = None
        elif type(old) is not int or type(new) is not int or old < 0 or new < old:
            return {"status": "unknown", "reason": "resource_counter_discontinuity"}
        else:
            deltas[name] = new - old
    return {"status": "observed", "counter_deltas": deltas,
            "pids_limit_incident": deltas["pids_events_max"] > 0
                if deltas["pids_events_max"] is not None else None,
            "oom_incident": any(deltas[key] > 0 for key in ("memory_events_oom", "memory_events_oom_kill"))
                if all(deltas[key] is not None for key in ("memory_events_oom", "memory_events_oom_kill")) else None}


def resource_incident(before: dict, after: dict) -> tuple[str, ...]:
    """Controller stop reasons; an empty tuple means no observed incident."""
    evidence = resource_incident_evidence(before, after)
    if evidence["status"] != "observed":
        return ("resource_evidence_unproven",)
    if evidence["pids_limit_incident"] is None or evidence["oom_incident"] is None:
        return ("resource_evidence_unproven",)
    reasons = []
    if evidence["pids_limit_incident"]:
        reasons.append("pids_limit_reached")
    if evidence["oom_incident"]:
        reasons.append("oom_observed")
    return tuple(reasons)


def _resource_marker() -> str:
    return "// pandas-goal-resource-policy:" + resource_policy_manifest()["content_sha256"] + "\n"


def has_goal_resource_policy(profile) -> bool:
    """The trusted process hook admits only the exact hash-bound opt-in marker."""
    from agent_memory_lab.model_gateway.profile import ProductionGatewayProfile
    if type(profile) is not ProductionGatewayProfile:
        return False
    source = profile.sidecar_program.server_source
    return (source.count(_resource_marker()) == 1
            and source.count("// pandas-goal-resource-policy:") == 1
            and "function createPandasGoalBudget(" in source
            and profile.profile_content_sha256 == profile.expected_content_sha256())


def resource_runtime_profile(profile):
    """Bind new-run library defaults plus the PID1 reaper requirement; retain network/model/budget policy."""
    from agent_memory_lab.model_gateway.profile import (
        ProductionGatewayProfile, production_gateway_profile_content_sha256,
    )
    from agent_memory_lab.model_gateway.runtime import GatewaySidecarProgram
    if type(profile) is not ProductionGatewayProfile:
        raise ValueError("resource policy requires an exact gateway profile")
    source = profile.sidecar_program.server_source
    if (profile.profile_contract_id != "pandas-offline-minimum-v1"
            or "function createPandasGoalBudget(" not in source):
        raise ValueError("resource policy requires a Pandas goal profile")
    if "// pandas-goal-resource-policy:" in source:
        raise ValueError("resource policy already present")
    source += "\n" + _resource_marker()
    if len(source.encode("utf-8")) > 120000:
        raise ValueError("resource profile exceeds sidecar argument budget")
    values = {field.name: getattr(profile, field.name) for field in fields(profile)
              if field.name != "profile_content_sha256"}
    values["sidecar_program"] = GatewaySidecarProgram(
        node_executable=profile.sidecar_program.node_executable,
        server_source=source,
        server_source_sha256=hashlib.sha256(source.encode()).hexdigest(),
    )
    values["profile_content_sha256"] = production_gateway_profile_content_sha256(**values)
    return ProductionGatewayProfile(**values)
