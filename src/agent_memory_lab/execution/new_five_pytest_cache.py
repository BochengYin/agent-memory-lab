"""Explicit outer-pytest cache compatibility for the finite new Pytest study.

Only the trusted evaluator argv is changed. No inherited pytest environment,
agent diagnostic command, persistent cache, or result classifier is changed.
"""
from __future__ import annotations

from dataclasses import dataclass
import re

SCENARIO_ID = "swe-context-pytest-online10-v1"
SCHEMA = "rsi-memory-v1.new-five-pytest-cache-execution/v1"
CACHE_DIRECTORY = "/tmp/rsi-pytest-cache"
_TASK = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,159}\Z")
_REVISION = re.compile(r"[a-f0-9]{40}\Z")
_IMAGE = re.compile(r"sha256:[a-f0-9]{64}\Z")


def pytest_cache_execution():
    return {"schema": SCHEMA, "scenario_id": SCENARIO_ID, "repo_id": "pytest",
        "plugin": "cacheprovider", "cache_directory": CACHE_DIRECTORY,
        "omit_no_header": True,
        "configuration_scope": "trusted_outer_formal_pytest_argv_only",
        "inherited_environment_override": False, "cross_guard_cache": False,
        "root_readonly": True, "candidate_readonly": True,
        "formal_seconds_unchanged": 180}


def validate_pytest_cache_execution(value, *, scenario_id):
    expected = pytest_cache_execution()
    if (type(value) is not dict or scenario_id != SCENARIO_ID or set(value) != set(expected)
            or any(type(value[k]) is not type(v) or value[k] != v for k, v in expected.items())):
        raise ValueError("exact finite new-Pytest outer cache policy required")
    return value


@dataclass(frozen=True)
class NewFivePytestCacheScope:
    scenario_id: str
    task_revisions: tuple[tuple[str, str], ...]
    formal_image_content_id: str
    agent_image_content_id: str

    def __post_init__(self):
        if (type(self.scenario_id) is not str or self.scenario_id != SCENARIO_ID or type(self.task_revisions) is not tuple
                or not 1 <= len(self.task_revisions) <= 10
                or any(type(p) is not tuple or len(p) != 2 or type(p[0]) is not str
                       or not _TASK.fullmatch(p[0]) or type(p[1]) is not str
                       or not _REVISION.fullmatch(p[1]) for p in self.task_revisions)
                or len({p[0] for p in self.task_revisions}) != len(self.task_revisions)
                or any(type(v) is not str or not _IMAGE.fullmatch(v)
                       for v in (self.formal_image_content_id, self.agent_image_content_id))):
            raise ValueError("exact finite Pytest task/revision/image cache scope required")

    def metadata(self):
        self.__post_init__()
        return {"policy": pytest_cache_execution(),
            "task_revisions": [{"task_id": t, "repository_revision": r} for t, r in self.task_revisions],
            "formal_image_content_id": self.formal_image_content_id,
            "agent_image_content_id": self.agent_image_content_id}

    def require_task(self, task_id):
        self.__post_init__()
        if type(task_id) is not str or task_id not in dict(self.task_revisions):
            raise ValueError("Pytest cache task is outside the exact finite scope")

    def require_image(self, image, *, formal=False):
        self.__post_init__()
        expected = self.formal_image_content_id if formal else self.agent_image_content_id
        if type(image) is not str or not (image == expected or image.endswith("@" + expected)):
            raise ValueError("Pytest cache image differs from its admitted environment")

    def require_revision(self, revision):
        self.__post_init__()
        if type(revision) is not str or revision not in dict(self.task_revisions).values():
            raise ValueError("Pytest cache revision is outside the exact finite scope")

    def require_scenario(self, scenario):
        from agent_memory_lab.models.benchmark import CodeStatePolicy, CodingTask, RepositoryScenario, TaskRepositorySource
        self.__post_init__()
        if (type(scenario) is not RepositoryScenario or scenario.code_state_policy is not CodeStatePolicy.RESET
                or type(scenario.coding_tasks) is not tuple or not scenario.coding_tasks):
            raise ValueError("Pytest cache requires its exact typed reset scenario")
        tasks = scenario.coding_tasks
        expected = dict(self.task_revisions)
        if (any(type(t) is not CodingTask for t in tasks)
                or len({t.coding_task_id for t in tasks}) != len(tasks)
                or any(t.coding_task_id not in expected
                       or type(t.repository_source) is not TaskRepositorySource
                       or t.repository_source.revision != expected[t.coding_task_id] for t in tasks)):
            raise ValueError("Pytest cache task/revision differs from its exact pinned projection")
        projected_id = f"memory-probe-v1-{SCENARIO_ID}-{tasks[0].coding_task_id}" if len(tasks) == 1 else None
        if scenario.scenario_id not in (SCENARIO_ID, projected_id):
            raise ValueError("Pytest cache scenario differs from its exact original/projected identity")


def scope_from_core(core, *, formal_image_content_id, agent_image_content_id=None):
    if "pytest_cache_execution" not in core:
        return None
    validate_pytest_cache_execution(core["pytest_cache_execution"], scenario_id=core["scenario_id"])
    return NewFivePytestCacheScope(core["scenario_id"], tuple(sorted(
        (task, row["repository_revision"]) for task, row in core["tasks"].items())),
        formal_image_content_id, agent_image_content_id or formal_image_content_id)


def outer_pytest_arguments(scope):
    if type(scope) is not NewFivePytestCacheScope:
        raise ValueError("exact finite Pytest cache scope required")
    scope.__post_init__()
    return ("-p", "cacheprovider", "-o", "cache_dir=" + CACHE_DIRECTORY)


def formal_cache_command_observation(arguments, scope):
    """Check only trusted outer argv; never inspect or export test selectors."""
    expected = outer_pytest_arguments(scope)
    image = next((i for i, v in enumerate(arguments)
                  if v == scope.formal_image_content_id or v.endswith("@" + scope.formal_image_content_id)), None)
    if image is None:
        raise ValueError("formal Pytest cache command has the wrong image")
    argv = arguments[image + 1:]
    environments = [arguments[i + 1] for i, v in enumerate(arguments[:image]) if v == "--env"]
    if (arguments[:2] != ("docker", "create") or "--read-only" not in arguments[:image]
            or "--network" not in arguments[:image]
            or arguments[arguments.index("--network") + 1] != "none"
            or "/tmp:rw,noexec,nosuid,nodev,size=64m" not in arguments[:image]
            or argv[:4] != ("python", "-m", "pytest", "-q")
            or argv[4:4 + len(expected)] != expected
            or "--no-header" in argv
            or len([v for v in argv if re.match(r"\s*cache_dir\s*=", v)]) != 1
            or "no:cacheprovider" in argv
            or any(v.startswith(("PYTEST_ADDOPTS=", "PYTEST_PLUGINS=")) for v in environments)
            or len([v for v in environments if v.startswith("PYTEST_DISABLE_PLUGIN_AUTOLOAD=")]) != 1
            or "PYTEST_DISABLE_PLUGIN_AUTOLOAD=1" not in environments
            or not any("dst=/workspace,readonly" in v for v in arguments[:image])):
        raise ValueError("formal Pytest cache command differs from its trusted outer argv policy")
    return {"policy": pytest_cache_execution(), "outer_argv_observed": True,
        "inherited_environment_override": False}
