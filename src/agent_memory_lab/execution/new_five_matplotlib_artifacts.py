"""Prospective, finite Matplotlib diagnostic output isolation (not guard permission)."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path, PurePosixPath
import hashlib
import json
import os
import re
import stat

from agent_memory_lab.execution.new_five_native_build import (
    MPL_ARTIFACT_DIRECTORY, MPL_ARTIFACT_TMPFS, NewFiveNativeBuildScope,
)

SCHEMA = "rsi-memory-v1.matplotlib-diagnostic-artifacts/v2"
SCENARIO = "swe-context-matplotlib-online10-v1"
RELATIVE_DIRECTORY = PurePosixPath("result_images")


def matplotlib_diagnostic_artifacts():
    return {"schema": SCHEMA, "repo_id": "matplotlib",
        "directory": MPL_ARTIFACT_DIRECTORY, "tmpfs": MPL_ARTIFACT_TMPFS,
        "phase": "initial_learning_diagnostic_only",
        "lifetime": "one_task_environment;implementation_and_review_share;destroy_on_task_close",
        "capture": "readonly_candidate;no_output_tmpfs",
        "mountpoint": "real_empty_untracked_directory;no_reserved_target_overlap",
        "providers_and_arms": "identical", "guard_policy_unchanged": True}


def validate_policy(value, *, scenario_id):
    expected = matplotlib_diagnostic_artifacts()
    if (type(value) is not dict or scenario_id != SCENARIO or set(value) != set(expected)
            or any(type(value[k]) is not type(v) or value[k] != v for k, v in expected.items())):
        raise ValueError("exact prospective Matplotlib diagnostic artifact policy required")
    return value


@dataclass(frozen=True)
class MatplotlibDiagnosticArtifactScope:
    scenario_id: str
    task_ids: tuple[str, ...]
    repository_revisions: tuple[str, ...]
    formal_image_content_id: str
    agent_image_content_id: str

    def __post_init__(self):
        self._native()

    def _native(self):
        return NewFiveNativeBuildScope("matplotlib", self.scenario_id, self.task_ids,
            self.repository_revisions, self.formal_image_content_id, self.agent_image_content_id)

    def metadata(self):
        native = self._native().metadata()
        native["policy"] = matplotlib_diagnostic_artifacts()
        return native

    def require_image(self, image):
        self._native().require_image(image)

    def require_task(self, task_id):
        self._native().require_task(task_id)

    def require_projected_repository(self, scenario, task_id):
        self._native().require_projected_repository(scenario, task_id)


def scope_from_core(core, *, formal_image_content_id, agent_image_content_id=None):
    value = core.get("matplotlib_diagnostic_artifacts")
    if value is None:
        return None
    validate_policy(value, scenario_id=core["scenario_id"])
    from agent_memory_lab.execution.new_five_native_build import scope_from_core as native_scope
    native = native_scope(core, formal_image_content_id=formal_image_content_id,
        agent_image_content_id=agent_image_content_id)
    if native is None or native.repo_id != "matplotlib":
        raise ValueError("diagnostic artifact policy requires the bound Matplotlib native scope")
    return MatplotlibDiagnosticArtifactScope(native.scenario_id, native.task_ids,
        native.repository_revisions, native.formal_image_content_id, native.agent_image_content_id)


def require_disjoint_targets(targets):
    """Lexical, absolute container targets; never follows or inspects link targets."""
    root = PurePosixPath(MPL_ARTIFACT_DIRECTORY)
    for target in targets:
        if (type(target) is not PurePosixPath or not target.is_absolute()
                or ".." in target.parts or "\0" in str(target)):
            raise ValueError("strict absolute protected container target required")
        if target == root or target in root.parents or root in target.parents:
            raise ValueError("Matplotlib output directory overlaps a protected runtime target")


def binding_targets(bindings):
    from agent_memory_lab.models.execution import HarnessMemoryMountBinding
    from agent_memory_lab.models.memory import MemoryMountTarget
    result = []
    for binding in bindings:
        if type(binding) is not HarnessMemoryMountBinding:
            raise ValueError("exact harness memory mount bindings required")
        if binding.mount_target is MemoryMountTarget.WORKSPACE:
            result.append(PurePosixPath("/workspace") / binding.relative_target)
    return tuple(result)


def _identity(path):
    value = path.lstat()
    if not stat.S_ISDIR(value.st_mode) or stat.S_ISLNK(value.st_mode):
        raise ValueError("Matplotlib output mountpoint must be a real empty directory")
    return value.st_dev, value.st_ino, value.st_mode, value.st_mtime_ns, value.st_ctime_ns


@dataclass(frozen=True)
class DiagnosticArtifactPreparation:
    owner: object
    scope: MatplotlibDiagnosticArtifactScope
    task_id: str
    candidate: Path
    candidate_identity: tuple[int, ...]
    point_identity: tuple[int, ...]
    memory_targets: tuple[PurePosixPath, ...]
    workspace_owner: object
    protected_targets: tuple[PurePosixPath, ...]

    def require(self, *, owner, scope, task_id, candidate, bindings):
        if (self.owner is not owner or self.scope != scope or self.task_id != task_id
                or self.candidate != candidate or self.memory_targets != binding_targets(bindings)):
            raise ValueError("Matplotlib output preparation differs from its exact owner/task/bindings")
        require_disjoint_targets(self.memory_targets)
        from agent_memory_lab.workspace.manager import WorkspaceManager
        workspace = self.workspace_owner
        if (type(workspace) is not WorkspaceManager or workspace.candidate_source != candidate
                or workspace.coding_task_id != task_id
                or workspace.diagnostic_artifact_protected_targets() != self.protected_targets):
            raise ValueError("Matplotlib output reservations changed after preparation")
        require_disjoint_targets(self.protected_targets)
        if _identity(candidate) != self.candidate_identity:
            raise ValueError("Matplotlib candidate identity changed after output preparation")
        point = candidate / RELATIVE_DIRECTORY
        before = _identity(point)
        if before != self.point_identity or any(point.iterdir()) or _identity(point) != before:
            raise ValueError("Matplotlib output mountpoint changed after preparation")


def prepare_mountpoint(*, owner, scope, task_id, candidate, bindings, protected_targets, workspace_owner):
    if type(scope) is not MatplotlibDiagnosticArtifactScope:
        raise ValueError("exact Matplotlib diagnostic artifact scope required")
    scope.require_task(task_id)
    targets = binding_targets(bindings)
    require_disjoint_targets((*targets, *protected_targets))
    candidate = Path(os.path.abspath(candidate))
    _identity(candidate)
    point = candidate / RELATIVE_DIRECTORY
    try:
        point.mkdir(mode=0o755)
    except FileExistsError:
        pass
    before = _identity(point)
    if any(point.iterdir()) or _identity(point) != before:
        raise ValueError("Matplotlib output mountpoint must be a stable real empty directory")
    return DiagnosticArtifactPreparation(owner, scope, task_id, candidate,
        _identity(candidate), before, targets, workspace_owner, protected_targets)


def diagnostic_container_arguments(scope, *, learning_session, initial_environment,
        candidate_read_only, learning_capture):
    if type(scope) is not MatplotlibDiagnosticArtifactScope:
        raise ValueError("exact Matplotlib diagnostic artifact scope required")
    scope.__post_init__()
    flags = (learning_session, initial_environment, candidate_read_only, learning_capture)
    if any(type(flag) is not bool for flag in flags):
        raise ValueError("exact diagnostic phase flags required")
    return (("--tmpfs", MPL_ARTIFACT_TMPFS)
        if learning_session and initial_environment and not candidate_read_only and not learning_capture else ())


def diagnostic_command_observation(arguments, *, learning_session, initial_environment,
        candidate_read_only, learning_capture):
    """Project only finite flags from the actual create command; never store paths/body."""
    if type(arguments) is not tuple or arguments[:2] != ("docker", "create"):
        raise ValueError("actual Docker create arguments required")
    values = lambda flag: [arguments[i + 1] for i, item in enumerate(arguments[:-1]) if item == flag]
    flags = (learning_session, initial_environment, candidate_read_only, learning_capture)
    if any(type(value) is not bool for value in flags):
        raise ValueError("exact diagnostic phase flags required")
    enabled = learning_session and initial_environment and not candidate_read_only and not learning_capture
    mounts, candidate_mounts = [], []
    for value in values("--mount"):
        fields = dict(item.split("=", 1) for item in value.split(",") if "=" in item)
        target = fields.get("dst", fields.get("destination", fields.get("target")))
        if target is None:
            raise ValueError("container mount lacks an explicit target")
        if target == "/workspace" and fields.get("type") == "bind":
            candidate_mounts.append(value)
        else:
            mounts.append(PurePosixPath(target))
    tmpfs = values("--tmpfs")
    require_disjoint_targets((*mounts, *(PurePosixPath(value.split(":", 1)[0])
        for value in tmpfs if value != MPL_ARTIFACT_TMPFS)))
    if (len(candidate_mounts) != 1
            or (",readonly" in candidate_mounts[0]) is not candidate_read_only
            or tmpfs.count(MPL_ARTIFACT_TMPFS) != int(enabled)
            or "--read-only" not in arguments):
        raise ValueError("actual Matplotlib diagnostic output mount differs from its phase policy")
    return {"schema": SCHEMA, "learning_session": learning_session,
        "initial_environment": initial_environment, "candidate_read_only": candidate_read_only,
        "learning_capture": learning_capture, "output_tmpfs_mounted": enabled,
        "tmpfs": MPL_ARTIFACT_TMPFS if enabled else None,
        "protected_mount_targets_disjoint": True}


def validate_observations(value, *, read_ref, formal_image_content_id=None):
    """Recheck finite public create evidence, separate from opaque formal controls."""
    if type(value) is not dict or value.get("schema") != "rsi-memory-v1.matplotlib-diagnostic-artifact-observations/v2":
        raise ValueError("actual prospective diagnostic observation document required")
    validate_policy(value.get("policy"), scenario_id=SCENARIO)
    pins = value.get("source_pins")
    canonical = lambda x: hashlib.sha256(json.dumps(x, sort_keys=True, separators=(",", ":"),
        ensure_ascii=False, allow_nan=False).encode()).hexdigest()
    if (type(pins) is not dict or not pins or value.get("source_count") != len(pins)
            or value.get("source_pins_sha256") != canonical(pins)):
        raise ValueError("actual diagnostic proof source inventory commitment differs")
    for path, digest in pins.items():
        read_ref({"path": path, "sha256": digest})
    for name in ("baseline_metadata", "synthetic_guards", "production_container_probe", "owned_absence"):
        read_ref(value[name])
    images = value.get("images")
    if (type(images) is not dict or set(images) != {"claude-parent", "codex-overlay"}
            or any(type(image) is not str or re.fullmatch("sha256:[a-f0-9]{64}", image) is None for image in images.values())
            or formal_image_content_id is not None and images["claude-parent"] != formal_image_content_id):
        raise ValueError("actual diagnostic image identities differ from the qualified parent")
    cases, cover = value.get("cases"), set()
    if type(cases) is not list or not 8 <= len(cases) <= 32:
        raise ValueError("bounded actual diagnostic/capture cases required")
    for case in cases:
        role, arm = case["provider_image_role"], case["arm_fixture"]
        if role not in ("claude-parent", "codex-overlay") or arm not in ("none", "memory"):
            raise ValueError("both provider images and arms require the same output isolation")
        arguments = json.loads(read_ref(case["command"]))
        if type(arguments) is not list or any(type(x) is not str for x in arguments):
            raise ValueError("actual Docker command evidence must be a JSON string list")
        if sum(item == images[role] or item.endswith("@" + images[role]) for item in arguments) != 1:
            raise ValueError("actual diagnostic command does not use its exact observed provider image")
        actual = diagnostic_command_observation(tuple(arguments), **case["phase"])
        if actual != case["observation"]:
            raise ValueError("recorded diagnostic output observation differs from actual command")
        if actual["initial_environment"] and actual["output_tmpfs_mounted"]:
            cover.add((role, arm, "diagnostic"))
        elif actual["learning_capture"] and actual["candidate_read_only"] and not actual["output_tmpfs_mounted"]:
            cover.add((role, arm, "capture"))
    if cover != {(role, arm, phase) for role in ("claude-parent", "codex-overlay")
            for arm in ("none", "memory") for phase in ("diagnostic", "capture")}:
        raise ValueError("actual both-provider/arm diagnostic and readonly capture coverage incomplete")
    checks = value.get("checks")
    required = ("implementation_review_share_task", "cross_task_isolated", "kernel_64m",
        "noexec", "host_mountpoint_empty", "capture_readonly", "runtime_targets_disjoint",
        "guard_negatives_preserved", "legacy_and_finalization_unchanged", "owned_cleanup_proven")
    if type(checks) is not dict or any(checks.get(key) is not True for key in required):
        raise ValueError("actual diagnostic isolation lifecycle or guard proof incomplete")
    return value
