"""Finite opt-in native scratch policy for the three new scientific repositories.

It grants no host execution and no persistent/shared evaluator build cache.
The exact task/environment manifest commits this policy before qualification.
Legacy Docker commands receive no additional mounts or resource overrides.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
import stat

SCIENTIFIC_REPO_IDS = ("scikit-learn", "matplotlib", "astropy")
SCHEMA = "rsi-memory-v1.new-five-native-build-execution/v1"
BUILD_ROOT = "/rsi-native-build"
MPL_ARTIFACT_DIRECTORY = "/workspace/result_images"
MPL_ARTIFACT_TMPFS = MPL_ARTIFACT_DIRECTORY + ":rw,noexec,nosuid,nodev,uid=10001,gid=10001,mode=1777,size=64m"
MPL_ARTIFACT_SUFFIXES = (".eps", ".jpg", ".jpeg", ".pdf", ".pgf", ".png", ".ps", ".raw", ".rgba", ".svg", ".svgz", ".tif", ".tiff", ".webp")
_IMAGE = re.compile(r"sha256:[a-f0-9]{64}\Z")
_REVISION = re.compile(r"[a-f0-9]{40}\Z")
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,159}\Z")


def native_build_execution(repo_id):
    if type(repo_id) is not str or repo_id not in SCIENTIFIC_REPO_IDS:
        raise ValueError("finite new-five scientific repository required")
    value = {"schema": SCHEMA, "repo_id": repo_id, "build_directory": BUILD_ROOT,
        "tmpdir": BUILD_ROOT, "tmpfs_size": "2g", "memory": "2g", "cpus": "2", "pids_limit": 512,
        "cache_scope": "diagnostic_task_only; formal_guard_scratch_destroyed_with_each_container",
        "candidate_native_changes": "recompile_exact_current_inputs_or_actual_quality_failure; no_stale_binary_fallback",
        "formal_seconds_unchanged": 180, "host_execution": False}
    if repo_id == "matplotlib":
        value.update(formal_test_artifact_directory=MPL_ARTIFACT_DIRECTORY,
            formal_test_artifact_tmpfs=MPL_ARTIFACT_TMPFS,
            formal_test_artifact_reset="stage_copy_only; fresh_real_empty_directory; original_snapshot_unchanged",
            formal_test_artifact_suffixes=list(MPL_ARTIFACT_SUFFIXES),
            candidate_readonly_exception="formal_result_images_output_tmpfs_only; no_cross_guard_state")
    return value


def validate_native_build_execution(value, *, scenario_id):
    if type(value) is not dict:
        raise ValueError("exact new-five native build policy required")
    repo_id = value.get("repo_id")
    expected = native_build_execution(repo_id)
    if (scenario_id != "swe-context-" + repo_id + "-online10-v1"
            or set(value) != set(expected)
            or any(type(value[key]) is not type(item) or value[key] != item for key, item in expected.items())):
        raise ValueError("native build policy differs from the finite bounded scientific contract")
    return value


def native_resources(value):
    return {"memory": value["memory"], "tmpfs_size": "64m", "pids_limit": value["pids_limit"]}


@dataclass(frozen=True)
class NewFiveNativeBuildScope:
    repo_id: str
    scenario_id: str
    task_ids: tuple[str, ...]
    repository_revisions: tuple[str, ...]
    formal_image_content_id: str
    agent_image_content_id: str

    def __post_init__(self):
        native_build_execution(self.repo_id)
        if self.scenario_id != "swe-context-" + self.repo_id + "-online10-v1":
            raise ValueError("native build scope requires the exact registered scenario")
        for values, matcher in ((self.task_ids, _ID), (self.repository_revisions, _REVISION)):
            if (type(values) is not tuple or not 1 <= len(values) <= 10 or len(set(values)) != len(values)
                    or any(type(value) is not str or matcher.fullmatch(value) is None for value in values)):
                raise ValueError("native build scope requires bounded exact tasks and revisions")
        if any(type(value) is not str or not _IMAGE.fullmatch(value)
               for value in (self.formal_image_content_id, self.agent_image_content_id)):
            raise ValueError("native build scope requires exact admitted image identities")

    def metadata(self):
        self.__post_init__()
        return {"policy": native_build_execution(self.repo_id), "scenario_id": self.scenario_id,
            "task_ids": list(self.task_ids), "repository_revisions": list(self.repository_revisions),
            "formal_image_content_id": self.formal_image_content_id,
            "agent_image_content_id": self.agent_image_content_id}

    def require_image(self, image, *, formal=False):
        self.__post_init__()
        expected = self.formal_image_content_id if formal else self.agent_image_content_id
        if type(image) is not str or not (image == expected or image.endswith("@" + expected)):
            raise ValueError("native build scope image differs from the admitted task environment")

    def require_task(self, task_id):
        self.__post_init__()
        if type(task_id) is not str or task_id not in self.task_ids:
            raise ValueError("native build scope task differs from the exact finite environment")

    def require_projected_repository(self, scenario, task_id):
        self.require_task(task_id)
        tasks = scenario.coding_tasks
        if (len(tasks) != 1 or tasks[0].coding_task_id != task_id or tasks[0].repository_source is None
                or tasks[0].repository_source.revision not in self.repository_revisions):
            raise ValueError("native build projection differs from its exact bundled repository revision")


def scope_from_core(core, *, formal_image_content_id, agent_image_content_id=None):
    value = core.get("native_build_execution")
    if value is None:
        return None
    validate_native_build_execution(value, scenario_id=core["scenario_id"])
    if core["resources"] != native_resources(value):
        raise ValueError("native build resources differ from the pinned environment policy")
    return NewFiveNativeBuildScope(value["repo_id"], core["scenario_id"], tuple(sorted(core["tasks"])),
        tuple(sorted({row["repository_revision"] for row in core["tasks"].values()})),
        formal_image_content_id, agent_image_content_id or formal_image_content_id)


def native_container_arguments(scope, *, formal=False):
    if type(scope) is not NewFiveNativeBuildScope:
        raise ValueError("exact scoped native build policy required")
    scope.__post_init__()
    if type(formal) is not bool:
        raise ValueError("formal native invocation flag must be bool")
    return ("--cpus", "2", "--tmpfs",
        BUILD_ROOT + ":rw,exec,nosuid,nodev,uid=10001,gid=10001,mode=1777,size=2g",
        "--env", "TMPDIR=" + BUILD_ROOT, "--env", "LOKY_MAX_CPU_COUNT=2",
        "--env", "OPENBLAS_NUM_THREADS=1", "--env", "OMP_NUM_THREADS=1",
        *(("--tmpfs", MPL_ARTIFACT_TMPFS) if formal and scope.repo_id == "matplotlib" else ()))


def require_formal_artifact_mountpoint(candidate):
    """Read only the stage-owned directory; callers create it in their copy."""
    point = Path(candidate) / "result_images"
    try:
        before = point.lstat()
        if not stat.S_ISDIR(before.st_mode) or stat.S_ISLNK(before.st_mode):
            raise ValueError("formal Matplotlib output mountpoint must be a real empty staged directory")
        has_entries = any(point.iterdir())
        after = point.lstat()
        if (has_entries
                or any(getattr(before, key) != getattr(after, key)
                       for key in ("st_dev", "st_ino", "st_mode", "st_mtime_ns", "st_ctime_ns"))):
            raise ValueError("formal Matplotlib output mountpoint must be a real empty staged directory")
    except OSError:
        raise ValueError("formal Matplotlib output mountpoint is unavailable") from None


def formal_native_command_observation(arguments):
    """Prove the actual owned create command has the finite formal policy."""
    def values(flag):
        return [arguments[index + 1] for index, item in enumerate(arguments[:-1]) if item == flag]
    native_mount = BUILD_ROOT + ":rw,exec,nosuid,nodev,uid=10001,gid=10001,mode=1777,size=2g"
    matplotlib = MPL_ARTIFACT_TMPFS in values("--tmpfs")
    if (arguments[:2] != ("docker", "create") or "--read-only" not in arguments
            or values("--network") != ["none"] or values("--memory") != ["2g"]
            or values("--cpus") != ["2"] or values("--pids-limit") != ["512"]
            or values("--tmpfs") != ["/tmp:rw,noexec,nosuid,nodev,size=64m", native_mount, *([MPL_ARTIFACT_TMPFS] if matplotlib else [])]
            or "TMPDIR=" + BUILD_ROOT not in values("--env")
            or len([mount for mount in values("--mount") if "dst=/workspace,readonly" in mount]) != 1):
        raise ValueError("actual formal native-build container policy differs from its finite commitment")
    return formal_native_policy_observation("matplotlib" if matplotlib else None)


def formal_native_policy_observation(repo_id=None):
    value = {"schema": "rsi-memory-v1.new-five-native-build-container/v1", "memory": "2g", "cpus": "2",
        "pids_limit": 512, "exec_tmpfs": BUILD_ROOT + ":rw,exec,nosuid,nodev,uid=10001,gid=10001,mode=1777,size=2g", "tmpdir": BUILD_ROOT,
        "root_readonly": True, "candidate_readonly": True, "network_none": True,
        "general_tmp_noexec": True, "cross_guard_cache": False}
    if repo_id == "matplotlib":
        value.update(formal_test_artifact_tmpfs=MPL_ARTIFACT_TMPFS,
            candidate_readonly_exception="fresh_result_images_tmpfs_only; original_snapshot_readonly",
            test_artifact_cross_guard_cache=False)
    return value
