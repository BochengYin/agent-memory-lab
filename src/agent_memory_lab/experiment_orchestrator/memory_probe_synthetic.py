"""Read-only integrity helpers for the explicitly synthetic v2 task suite."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import stat

from agent_memory_lab.models.benchmark import RepositoryScenario


class SyntheticProbeIntegrityError(ValueError):
    """A synthetic task's public operation tool differs from its frozen entry."""


def validate_public_check_integrity(
    scenario: RepositoryScenario, candidate_path: Path,
) -> str:
    """Return the unchanged public-check SHA-256 or fail closed.

    Call at task entry and again on the final candidate snapshot. This proves
    final file integrity only, not absence of a transient edit restored earlier.
    It also does not turn process stdout into an adversarially trusted channel.
    """

    if len(scenario.coding_tasks) != 1:
        raise SyntheticProbeIntegrityError("integrity validation requires one projected task")
    task = scenario.coding_tasks[0]
    try:
        inventory = json.loads((scenario.bundle_root / "inventory.json").read_text())
        if (
            inventory["schema_version"] != "memory-probe-synthetic-v2.inventory/v1"
            or inventory["benchmark_origin"] != "synthetic-authored"
            or inventory["swe_benchmark_instance"] is not False
        ):
            raise SyntheticProbeIntegrityError("unexpected synthetic inventory identity")
        matches = [item for item in inventory["tasks"] if item["task_id"] == task.coding_task_id]
        if len(matches) != 1 or task.repository_source is None:
            raise SyntheticProbeIntegrityError("task not covered by the synthetic inventory")
        entry = matches[0]
        if (
            entry["revision"] != task.repository_source.revision
            or inventory["repository_bundle_sha256"] != task.repository_source.content_sha256
        ):
            raise SyntheticProbeIntegrityError("synthetic inventory differs from pinned task repository")
        expected = entry["repository_files"]["tools/probe_check.py"]
        candidate = Path(candidate_path)
        tool_directory = candidate / "tools"
        tool = tool_directory / "probe_check.py"
        for directory in (candidate, tool_directory):
            mode = directory.lstat().st_mode
            if not stat.S_ISDIR(mode) or stat.S_ISLNK(mode):
                raise SyntheticProbeIntegrityError("public-check directory is not an ordinary directory")
        mode = tool.lstat().st_mode
        if not stat.S_ISREG(mode) or stat.S_ISLNK(mode):
            raise SyntheticProbeIntegrityError("public-check tool is not a regular file")
        actual = hashlib.sha256(tool.read_bytes()).hexdigest()
        if actual != expected:
            raise SyntheticProbeIntegrityError("public-check tool changed from the frozen task entry")
        return actual
    except SyntheticProbeIntegrityError:
        raise
    except (OSError, KeyError, TypeError, ValueError) as error:
        raise SyntheticProbeIntegrityError("cannot validate frozen public-check integrity") from error
