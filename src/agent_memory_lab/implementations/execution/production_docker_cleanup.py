"""Idempotently remove and prove absence of one formal run's Docker resources."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys

_RUN_LABEL = "agent-memory-lab.production-run"
_STABLE_RUN_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:@-]{0,254}\Z")
_SAFE_DOCKER_RESOURCE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,254}\Z")


def _run(docker: str, *arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        (docker, *arguments),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
        timeout=3.0,
        env={
            "HOME": "/nonexistent",
            "LANG": "C",
            "LC_ALL": "C",
            "PATH": os.defpath,
        },
    )


def _identities(docker: str, kind: str, run_id: str) -> tuple[str, ...]:
    arguments = {
        "container": (
            "ps",
            "--all",
            "--quiet",
            "--filter",
            f"label={_RUN_LABEL}={run_id}",
        ),
        "network": (
            "network",
            "ls",
            "--quiet",
            "--filter",
            f"label={_RUN_LABEL}={run_id}",
        ),
        "volume": (
            "volume",
            "ls",
            "--quiet",
            "--filter",
            f"label={_RUN_LABEL}={run_id}",
        ),
    }.get(kind)
    if arguments is None:
        raise ValueError("unsupported Docker resource kind")
    completed = _run(docker, *arguments)
    if completed.returncode != 0 or completed.stderr:
        raise RuntimeError("Docker resource listing failed")
    identities = tuple(completed.stdout.splitlines())
    if any(_SAFE_DOCKER_RESOURCE_ID.fullmatch(value) is None for value in identities):
        raise RuntimeError("Docker resource listing returned an unsafe identity")
    return identities


def main(arguments: list[str] | None = None) -> int:
    values = sys.argv[1:] if arguments is None else arguments
    if len(values) != 2:
        return 2
    docker, run_id = values
    if _STABLE_RUN_ID.fullmatch(run_id) is None:
        return 2
    try:
        containers = _identities(docker, "container", run_id)
        if containers:
            removed = _run(docker, "rm", "--force", *containers)
            if removed.returncode != 0:
                return 1
        networks = _identities(docker, "network", run_id)
        if networks:
            removed = _run(docker, "network", "rm", *networks)
            if removed.returncode != 0:
                return 1
        volumes = _identities(docker, "volume", run_id)
        if volumes:
            removed = _run(docker, "volume", "rm", "--force", *volumes)
            if removed.returncode != 0:
                return 1
        absent = (
            not _identities(docker, "container", run_id)
            and not _identities(docker, "network", run_id)
            and not _identities(docker, "volume", run_id)
        )
    except (OSError, RuntimeError, subprocess.TimeoutExpired):
        return 1
    if not absent:
        return 1
    sys.stdout.write(
        json.dumps(
            {"resource_absent": True, "schema_version": 1},
            sort_keys=True,
            separators=(",", ":"),
        )
        + "\n"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
