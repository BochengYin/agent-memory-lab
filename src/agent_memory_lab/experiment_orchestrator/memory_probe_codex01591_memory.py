"""Finite development binding for task-start memory and successful-source capture.

This is a new condition. It does not relax the historical NONE client, inherit
its native hook proof, or establish memory/capture support before qualification.
The solver uses MED/900; source capture uses the existing separate LOW/90 lease.
"""
from __future__ import annotations

from dataclasses import fields
import hashlib

from agent_memory_lab.experiment_orchestrator import memory_probe_codex01591 as none
from agent_memory_lab.model_gateway.profile import (
    ProductionGatewayProfile, production_gateway_profile_content_sha256,
)
from agent_memory_lab.model_gateway.runtime import GatewaySidecarProgram

CLIENT_ID = "codex01591-memory-v2"
PROFILE_ID = "codex-sol61-medium-memory-v2"
CLIENT_MARKER = "// aml-codex01591-memory-v2\n"
IMAGE_ID = "sha256:77a8902d8bcb2264a9b02a4b408eabc3bc9d02b53bf3eb65f5eb93fa29537858"
SOLVER_LOCK_SHA256 = "9731c0500ffae19fb9b9bfe12f88dd319f236f08b667244c5e507924bc7f6a50"
CAPTURE_FORMATS = ("original-card-v1", "transferable-lesson-v2")
_SYMPY_SOURCES = frozenset({"exp-18199", "exp-19487", "exp-21055"})
_SYMPY_TARGETS = frozenset({
    "rel-17377", "rel-18212", "rel-19558", "rel-19484", "rel-21203", "rel-21309", "rel-9384",
})
_SYNTHETIC_SOURCES = frozenset({"numeric-source-v1", "render-source-python-v1"})
_SYNTHETIC_TARGETS = frozenset({
    "numeric-columns-v1", "numeric-counter-v2", "numeric-related-v1", "numeric-related-v2",
    "numeric-unrelated", "render-counter-sql-v2", "render-options-python-v1",
    "render-related-python-v1", "render-related-sql-v2", "render-unrelated",
})


def client_plan_matches(client_id, reader_effort):
    return type(client_id) is str and (client_id, reader_effort) == (CLIENT_ID, "medium")


def _task_allowed(scenario_id, task_id, source):
    if scenario_id == "swe-context-sympy-10":
        return task_id in (_SYMPY_SOURCES if source else _SYMPY_TARGETS)
    if scenario_id == "memory-probe-synthetic-v2":
        return task_id in (_SYNTHETIC_SOURCES if source else _SYNTHETIC_TARGETS)
    return False


def require_memory_client_config(config):
    """Bound the new adapter to the public qualification and sympy development."""
    if (config.get("native_client") != CLIENT_ID or config.get("profile_id") != PROFILE_ID
            or type(config.get("native_client_solver_lock")) is not dict
            or config["native_client_solver_lock"].get("sha256") != SOLVER_LOCK_SHA256
            or config.get("capture_format", "original-card-v1") not in CAPTURE_FORMATS
            or config.get("source_trace", False) is not False
            or any(key in config for key in ("agent_policy", "agent_workflow", "none_prompt_rendering",
                                            "source_package", "task_environment"))
            or (config.get("source_seconds"), config.get("reader_seconds"), config.get("idle_seconds"),
                config.get("evaluation_seconds")) != (900, 900, 800, 120)
            or type(config.get("source_attempts")) is not int or config["source_attempts"] not in (1, 2)
            or type(config.get("cells")) is not list or not config["cells"]):
        raise ValueError("Codex0.159.1 memory binding requires its finite development configuration")
    sources = []
    for row in config["cells"]:
        if type(row) is not dict:
            raise ValueError("invalid memory development cell")
        source = row.get("role") == "source"
        sources.append(source)
        if (not _task_allowed(row.get("scenario_id"), row.get("task_id"), source)
                or (source and (row.get("arm") != "source" or row.get("memory") is not None))
                or (not source and (row.get("role") not in ("target", "retention", "calibration")
                    or row.get("arm") not in ("none", "matched", "mismatched")))
                or "memory_control" in row):
            raise ValueError("memory development cell is outside the finite source/target scope")
    if any(sources) and not all(sources):
        raise ValueError("source formation and target comparisons must be separate")
    if "capture_strategy" in config:
        from agent_memory_lab.experiment_orchestrator.memory_probe_capture_strategy_router import validate_capture_strategy
        strategy = validate_capture_strategy(config["capture_strategy"],
            capture_format=config.get("capture_format", "original-card-v1"))
        if strategy is None or not all(sources) or config["source_attempts"] != 1:
            raise ValueError("explicit source writeback strategy requires one unconditioned source attempt")


def _replace_source(profile, source):
    values = {field.name: getattr(profile, field.name) for field in fields(ProductionGatewayProfile)
              if field.name != "profile_content_sha256"}
    values["sidecar_program"] = GatewaySidecarProgram(
        node_executable=profile.sidecar_program.node_executable,
        server_source=source, server_source_sha256=hashlib.sha256(source.encode()).hexdigest())
    values["profile_content_sha256"] = production_gateway_profile_content_sha256(**values)
    return ProductionGatewayProfile(**values)


def mark_memory_client_profile(profile):
    """Keep the proven four-parameter wire declaration and give this use a new identity."""
    if CLIENT_MARKER in profile.sidecar_program.server_source:
        raise ValueError("memory client profile is already marked")
    marked = none.mark_none_client_profile(profile)
    return _replace_source(marked, CLIENT_MARKER + marked.sidecar_program.server_source)


def bind_memory_client_agent(agent_runtime, profile, *, client_id, success_capture,
                             reader_effort, capture_format="original-card-v1", capture_strategy=None):
    """Bind the exact image and SolMED4 actor; capability remains hook-free."""
    if (not client_plan_matches(client_id, reader_effort) or type(success_capture) is not bool
            or capture_format not in CAPTURE_FORMATS
            or type(profile) is not ProductionGatewayProfile
            or profile.sidecar_program.server_source.count(CLIENT_MARKER) != 1
            or not profile.sidecar_program.server_source.startswith(CLIENT_MARKER)
            or agent_runtime.image.image_content_id != IMAGE_ID):
        raise ValueError("Codex0.159.1 memory image/profile/client declaration differs")
    if capture_strategy is not None:
        from agent_memory_lab.experiment_orchestrator.memory_probe_capture_strategy_router import (
            capture_strategy_descriptor, validate_capture_strategy,
        )
        validate_capture_strategy(capture_strategy, capture_format=capture_format)
        if success_capture is not True:
            raise ValueError("source writeback strategy cannot bind a reader-only client")
    # Reuse only the old exact actor/image/parameter checks. The NONE execution
    # gate is deliberately not reused, and no old hook qualification is asserted.
    base = _replace_source(profile, profile.sidecar_program.server_source[len(CLIENT_MARKER):])
    bound, original = none.bind_none_client_agent(agent_runtime, base,
        client_id=none.CLIENT_ID, success_capture=False, reader_effort=reader_effort)
    metadata = {**original, "client_id": CLIENT_ID, "profile_id": PROFILE_ID,
        "hook_support": "unsupported_no_native_hook_evidence",
        "memory_support": "task_start_gateway_delivery_requires_separate_qualification",
        "capture_support": "successful_source_read_only_lease_requires_separate_qualification",
        "capture_format": capture_format,
        "expected_capture_parameters": {**{p.name: p.value for p in none.CLIENT_PARAMETERS},
                                        "reasoning_effort": "low"},
        "budget_scope": "solver MED/900 per attempt; source capture separate LOW/90 phase",
        "development_only": True, "held_out_admitted": False}
    if capture_strategy is not None:
        metadata["capture_strategy"] = capture_strategy_descriptor(capture_strategy)
    return bound, metadata


def require_memory_client_execution(task, *, source, memory, memory_text, success_capture,
                                    allow_source_memory, delivery, capture_format="original-card-v1",
                                    capture_strategy=None):
    """Reject unsupported use before any workspace or actor is activated."""
    from agent_memory_lab.experiment_orchestrator.memory_probe_memory import SourceValidatedMemory
    from agent_memory_lab.experiment_orchestrator.memory_probe_memory_v2 import TransferableLessonMemory
    from agent_memory_lab.experiment_orchestrator.memory_probe_timing import (
        ProbeReadTiming, ProbeTimingDelivery,
    )
    if (type(source) is not bool or type(success_capture) is not bool
            or capture_format not in CAPTURE_FORMATS
            or allow_source_memory is not False
            or not _task_allowed(task.scenario_id, task.coding_task_id, source)):
        raise ValueError("memory client execution is outside its finite development scope")
    if capture_strategy is not None:
        from agent_memory_lab.experiment_orchestrator.memory_probe_capture_strategy_router import validate_capture_strategy
        validate_capture_strategy(capture_strategy, capture_format=capture_format)
        if source is not True or success_capture is not True:
            raise ValueError("source writeback strategy cannot be used by a target")
    if source:
        if success_capture is not True or memory is not None or memory_text is not None or delivery is not None:
            raise ValueError("source capture cannot consume memory or target delivery")
        return
    if success_capture is not False:
        raise ValueError("read-only target cannot capture a new memory")
    if memory is not None and type(memory) not in (SourceValidatedMemory, TransferableLessonMemory):
        raise ValueError("target needs an admitted v1/v2 card anchor")
    if memory_text is not None and (type(memory_text) is not str or not memory_text.strip()
            or len(memory_text.encode("utf-8")) > 6000):
        raise ValueError("target memory text must be absent or bounded nonempty text")
    if (memory is None) != (memory_text is None):
        raise ValueError("empty selection must expose no card or text")
    if memory is not None and (memory.source_task_id == task.coding_task_id
            or not _task_allowed(task.scenario_id, memory.source_task_id, True)):
        raise ValueError("target cannot consume its own or an undeclared source card")
    if delivery is None:
        if memory is not None:
            raise ValueError("memory target requires explicit task-start delivery")
        return
    if (type(delivery) is not ProbeTimingDelivery or delivery.spec.timing is not ProbeReadTiming.TASK_START
            or delivery.spec.memory_text != memory_text or delivery.prompt_suffix != ""):
        raise ValueError("memory client admits only bounded prompt-neutral task-start delivery")
