"""Expected interpreter policy for explicit new-five task environments.

This metadata is not an observation of a running interpreter. Provider-free
public source-path/version smokes and complete baseline/reference qualification
remain independent evidence; the exact image and this map are content-pinned.
"""
from __future__ import annotations

from pathlib import PurePosixPath
import re

from tools.rsi_memory_study.five_repo_inventory import NEW_REPO_IDS

PY39 = {"executable": "/usr/local/bin/python3.9", "python_version": "3.9.23"}
PY38 = {"executable": "/usr/local/bin/python3.8", "python_version": "3.8.20"}
OBSERVATION_SCHEMA = "rsi-memory-v1.five-repo-public-task-smokes/v1"
_HASH = re.compile(r"[a-f0-9]{64}\Z")
MODULES = {"pytest": ("pytest", "_pytest"), "pylint": ("pylint",), "scikit-learn": ("sklearn",),
           "matplotlib": ("matplotlib", "mpl_toolkits"), "astropy": ("astropy",)}


def validate_task_interpreters(value, *, scenario_id, task_ids):
    repositories = [repo for repo in NEW_REPO_IDS if scenario_id == "swe-context-" + repo + "-online10-v1"]
    if (len(repositories) != 1 or type(value) is not dict or set(value) != set(task_ids)
            or not value):
        raise ValueError("exact complete new-five task interpreter map required")
    allowed = (PY39, PY38) if repositories[0] == "pytest" else (PY39,)
    for row in value.values():
        if (type(row) is not dict or set(row) != {"executable", "python_version"}
                or any(type(item) is not str for item in row.values()) or row not in allowed):
            raise ValueError("task interpreter must match the finite pinned public runtime")
    return value


def verify_task_interpreter_observations(document, core, *, image_content_id, read_ref):
    expected = validate_task_interpreters(core["task_interpreters"], scenario_id=core["scenario_id"], task_ids=core["tasks"])
    repo = next(repo for repo in NEW_REPO_IDS if core["scenario_id"] == "swe-context-" + repo + "-online10-v1")
    if (type(document) is not dict or document.get("schema") != OBSERVATION_SCHEMA
            or document.get("repo_id") != repo or document.get("image_content_id") != image_content_id
            or document.get("task_interpreters") != expected or document.get("all_passed") is not True
            or document.get("provider_called") is not False or document.get("private_assets_used") is not False
            or type(document.get("observations")) is not dict or set(document["observations"]) != set(expected)):
        raise ValueError("complete actual public interpreter smoke matrix required")
    receipt_paths = [row.get("owned_run_receipt", {}).get("path") for row in document["observations"].values()
                     if type(row) is dict and type(row.get("owned_run_receipt")) is dict]
    if len(receipt_paths) != len(expected) or len(set(receipt_paths)) != len(expected):
        raise ValueError("each public task needs its own owned interpreter smoke")
    for task_id, policy in expected.items():
        row = document["observations"][task_id]
        minor = "3.8" if policy == PY38 else "3.9"
        prefix = "/opt/probe-python" + minor.replace(".", "") + "/bin/"
        executable = row.get("actual_executable") if type(row) is dict else None
        aliases = {policy["executable"], *(prefix + name for name in ("python", "python3", "python" + minor))}
        if (type(row) is not dict or row.get("status") != "passed"
                or row.get("base_commit") != core["tasks"][task_id]["upstream_revision"]
                or row.get("actual_python_version") != policy["python_version"] or executable not in aliases):
            raise ValueError("actual public task interpreter differs from its exact pinned runtime")
        paths = row.get("candidate_module_paths")
        if type(paths) is not dict or not set(MODULES[repo]) <= set(paths):
            raise ValueError("actual subject-module source path observations are incomplete")
        for path in paths.values():
            if (type(path) is not str or "\\" in path or "\0" in path
                    or not PurePosixPath(path).is_relative_to(PurePosixPath("/workspace"))
                    or ".." in PurePosixPath(path).parts or PurePosixPath(path).as_posix() != path):
                raise ValueError("subject imports must come from the mounted candidate")
        counts = row.get("public_test_counts")
        if (type(counts) is not dict or set(counts) != {"executed", "passed", "failures", "errors", "skipped"}
                or any(type(number) is not int or number < 0 for number in counts.values())
                or counts["executed"] < 1 or counts["passed"] != counts["executed"]
                or any(counts[key] != 0 for key in ("failures", "errors", "skipped"))):
            raise ValueError("public interpreter smoke must execute actual passing cases without skips")
        receipt = read_ref(row.get("owned_run_receipt"))
        if (receipt.get("image_content_id") != image_content_id or receipt.get("network") != "none"
                or receipt.get("read_only") is not True or receipt.get("cleanup_proven") is not True
                or type(receipt.get("exit_code")) is not int or receipt["exit_code"] != 0
                or receipt.get("provider_called") is not False):
            raise ValueError("actual public interpreter smoke has no closed owned image evidence")
        if repo in ("scikit-learn", "matplotlib", "astropy"):
            if (type(row.get("native_input_sha256")) is not str or not _HASH.fullmatch(row["native_input_sha256"])
                    or type(row.get("native_input_match_count")) is not int or not 1 <= row["native_input_match_count"] <= 10):
                raise ValueError("scientific public smoke requires a matching exact native-input fingerprint")
    return document
